"""
Forgot password: a reset link by email.

1. The user gives their email. The answer is the same whether or not an
   account exists, and the email is sent in the background, so neither the
   reply nor its timing says which addresses have accounts. Requests are
   limited per network and per address.
2. For an account, a random token is emailed as a link to the reset page,
   in the URL's fragment (#token=...), which browsers send to no server and
   put in no Referer header. Only its SHA-256 is stored. It works once, for
   TOKEN_MINUTES, and a newer request retires older ones.
3. The new password replaces the old one, and password_changed_at moves to
   now: every session issued before it is refused (agent/auth.py), so other
   devices are signed out. A notice goes to the address afterwards. Terminal
   and editor keys (Settings, Trusted devices) keep working; the notice says
   where to revoke them.

An account made with Google has no password; a reset gives it one, which is
fine, since only the owner of the address gets the link.
"""

from ids import new_id
import asyncio
import hashlib
import os
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from database import PasswordReset, SessionLocal, User

TOKEN_MINUTES = int(os.getenv("PASSWORD_RESET_MINUTES", "30"))
PER_EMAIL_PER_HOUR = int(os.getenv("PASSWORD_RESET_PER_EMAIL", "3"))
PER_IP_PER_HOUR = int(os.getenv("PASSWORD_RESET_PER_IP", "10"))

_tasks: set = set()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _frontend() -> str:
    return os.getenv("FRONTEND_URL", "http://localhost:3000").rstrip("/")


def mask(email: str) -> str:
    """'tushar@gmail.com' -> 't****r@gmail.com', enough to recognise it."""
    local, _, domain = email.partition("@")
    if len(local) <= 2:
        shown = local[:1] + "*"
    else:
        shown = local[0] + "*" * (len(local) - 2) + local[-1]
    return f"{shown}@{domain}"


def create_token(user_id: str, now: Optional[datetime] = None) -> str:
    """A fresh reset token; any unused older ones stop working."""
    now = now or datetime.utcnow()
    token = secrets.token_urlsafe(32)
    with SessionLocal() as db:
        db.query(PasswordReset).filter(
            PasswordReset.user_id == user_id, PasswordReset.used_at.is_(None)
        ).update({PasswordReset.used_at: now}, synchronize_session=False)
        db.add(PasswordReset(
            id=new_id(), user_id=user_id, token_hash=_hash(token),
            created_at=now, expires_at=now + timedelta(minutes=TOKEN_MINUTES),
        ))
        db.commit()
    return token


def _lookup(db, token: str, now: datetime):
    if not token or len(token) > 200:
        return None
    row = db.query(PasswordReset).filter(PasswordReset.token_hash == _hash(token)).first()
    if not row or row.used_at is not None or row.expires_at < now:
        return None
    return row


def check(token: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Whether a link still works, and whose account it's for (masked)."""
    now = now or datetime.utcnow()
    with SessionLocal() as db:
        row = _lookup(db, token, now)
        user = db.query(User).filter(User.id == row.user_id).first() if row else None
        if not user:
            return {"valid": False}
        return {"valid": True, "email": mask(user.email)}


def reset(token: str, new_password: str, now: Optional[datetime] = None) -> Optional[str]:
    """Set the new password if the link still works. Returns the account's
    email, or None for a link that's used, expired or unknown."""
    from agent.auth import hash_password

    now = now or datetime.utcnow()
    with SessionLocal() as db:
        row = _lookup(db, token, now)
        if not row:
            return None
        user = db.query(User).filter(User.id == row.user_id).first()
        if not user:
            return None
        # Claim the token first, so two submits of the same link can't both win.
        n = (
            db.query(PasswordReset)
            .filter(PasswordReset.id == row.id, PasswordReset.used_at.is_(None))
            .update({PasswordReset.used_at: now}, synchronize_session=False)
        )
        if n != 1:
            db.rollback()
            return None
        user.password_hash = hash_password(new_password)
        user.password_changed_at = now.replace(microsecond=0)
        db.query(PasswordReset).filter(
            PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None)
        ).update({PasswordReset.used_at: now}, synchronize_session=False)
        db.commit()
        email, uid = user.email, user.id
    from agent.auth import forget_password_change
    forget_password_change(uid)
    return email


# ---- Email ----

def _reset_email(email: str, link: str) -> tuple:
    text = (
        f"Someone asked to reset the password for the Ember account {email}.\n\n"
        f"If it was you, open this link within {TOKEN_MINUTES} minutes to choose a new password:\n\n"
        f"{link}\n\n"
        "If it wasn't you, ignore this email. Your password stays the same.\n"
    )
    html = (
        '<div style="font-family:system-ui,sans-serif;font-size:15px;line-height:1.6;color:#111;max-width:520px">'
        f"<p>Someone asked to reset the password for the Ember account <b>{email}</b>.</p>"
        f"<p>If it was you, open this link within {TOKEN_MINUTES} minutes to choose a new password:</p>"
        f'<p><a href="{link}" style="display:inline-block;padding:10px 18px;background:#111;color:#fff;'
        'border-radius:8px;text-decoration:none">Choose a new password</a></p>'
        f'<p style="font-size:13px;color:#555;word-break:break-all">{link}</p>'
        "<p>If it wasn't you, ignore this email. Your password stays the same.</p></div>"
    )
    return text, html


def _changed_email(email: str, when: datetime) -> tuple:
    stamp = when.strftime("%d %b %Y, %H:%M UTC")
    text = (
        f"The password for the Ember account {email} was changed on {stamp}, "
        "and other devices were signed out.\n\n"
        "If this was you, there's nothing to do.\n\n"
        "If it wasn't, reset your password again now from the sign-in page, and check "
        "Settings, Trusted devices, for terminals or editors you don't recognise.\n"
    )
    return text, None


def _background(coro) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _send_reset(email: str, user_id: str) -> None:
    from agent.mailer import send
    token = create_token(user_id)
    link = f"{_frontend()}/reset-password#token={token}"
    text, html = _reset_email(email, link)
    await send(email, "Reset your Ember password", text, html)


async def request(email: str, ip: str) -> None:
    """Start a reset for this address, if it has an account. Returns at once
    either way; the email goes out in the background."""
    from agent import ratelimit

    email = (email or "").strip().lower()
    ip_key, email_key = f"rl:pwreset-ip:{ip}", f"rl:pwreset-email:{hashlib.sha256(email.encode()).hexdigest()}"
    if ratelimit.blocked(ip_key, PER_IP_PER_HOUR)[0] or ratelimit.blocked(email_key, PER_EMAIL_PER_HOUR)[0]:
        return
    ratelimit.hit(ip_key, 3600)
    ratelimit.hit(email_key, 3600)
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).first()
        user_id = user.id if user else None
    if user_id:
        _background(_send_reset(email, user_id))


async def notify_changed(email: str, now: Optional[datetime] = None) -> None:
    from agent.mailer import send
    text, html = _changed_email(email, now or datetime.utcnow())
    _background(send(email, "Your Ember password was changed", text, html))
