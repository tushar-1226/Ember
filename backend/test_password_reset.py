"""
Tests for forgot password.

The request answers the same for any address and sends nothing for one
without an account; the email goes out in the background. The link carries
the token in its fragment, and only the token's hash is stored. A link works
once, until it expires, and a newer request retires it. A reset changes the
password, clears the sign-in lockout, sends a notice, and refuses every
session issued before it. Requests are limited per address and per network.
SMTP is driven through a fake server: STARTTLS or SSL, login, and a message
with text and HTML parts.
"""
import asyncio
import os
import time
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-password-reset-0123"
os.environ["FRONTEND_URL"] = "http://localhost:3000"
for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_SECURITY"):
    os.environ.pop(k, None)

import jwt
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import Base, PasswordReset, User
import main
import agent.auth as auth
import agent.mailer as mailer
import agent.password_reset as pr
import agent.ratelimit as ratelimit

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def run():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[User.__table__, PasswordReset.__table__])
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, pr):
        mod.SessionLocal = SessionLocal

    # Redis stand-in, so the limits can be seen working.
    counts = {}
    ratelimit.blocked = lambda key, limit: (counts.get(key, 0) >= limit, 60)
    ratelimit.hit = lambda key, window: counts.__setitem__(key, counts.get(key, 0) + 1) or counts[key]
    cleared = []
    ratelimit.clear = lambda key: cleared.append(key) or counts.pop(key, None)

    sent = []

    async def fake_send(to, subject, text, html=None):
        sent.append({"to": to, "subject": subject, "text": text, "html": html})
        return True

    mailer.send = fake_send

    def add_user(email, password="old-password-1"):
        with SessionLocal() as db:
            uid = f"u-{len(email)}-{int(time.time() * 1000) % 100000}"
            db.add(User(id=uid, email=email, password_hash=auth.hash_password(password)))
            db.commit()
            return uid

    async def settle():
        for _ in range(50):
            if not pr._tasks:
                return
            await asyncio.sleep(0.01)

    def link_token(mail):
        line = next(l for l in mail["text"].splitlines() if "/reset-password" in l)
        return line.strip(), line.split("#token=")[1].strip()

    print("1. Asking for a link")
    check("masks an address", pr.mask("tushar@gmail.com") == "t****r@gmail.com" and pr.mask("ab@x.io") == "a*@x.io")
    uid = add_user("asha@example.com")

    async def ask(email, ip="1.2.3.4"):
        await pr.request(email, ip)
        await settle()

    asyncio.run(ask("nobody@example.com"))
    with SessionLocal() as db:
        check("no account: nothing sent, nothing stored", sent == [] and db.query(PasswordReset).count() == 0)
    asyncio.run(ask("  Asha@Example.com "))
    check("an account: one email, to it", len(sent) == 1 and sent[0]["to"] == "asha@example.com"
          and sent[0]["subject"] == "Reset your Ember password")
    link, token = link_token(sent[0])
    check("the link goes to the reset page with the token in the fragment",
          link.startswith("http://localhost:3000/reset-password#token=") and len(token) > 30)
    check("the HTML part has the same link", link in sent[0]["html"])
    with SessionLocal() as db:
        row = db.query(PasswordReset).first()
    check("only the token's hash is stored", row.token_hash != token and token not in row.token_hash)
    check("it expires in half an hour", abs((row.expires_at - row.created_at) - timedelta(minutes=30)) < timedelta(seconds=1))

    async def slow_send(to, subject, text, html=None):
        await asyncio.sleep(0.5)
        sent.append({"to": to, "subject": subject, "text": text, "html": html})
        return True

    mailer.send = slow_send

    async def timed():
        t = time.monotonic()
        await pr.request("asha@example.com", "5.6.7.8")
        took = time.monotonic() - t
        await settle()
        await asyncio.sleep(0.6)
        return took

    took = asyncio.run(timed())
    check("answers before the email is sent", took < 0.2)
    mailer.send = fake_send
    newest = link_token(sent[-1])[1]
    check("a newer link retires the older one", pr.check(token) == {"valid": False}
          and pr.check(newest) == {"valid": True, "email": "a**a@example.com"})

    print("2. Limits")
    counts.clear()
    before = len(sent)
    for _ in range(5):
        asyncio.run(ask("asha@example.com", ip=f"9.9.9.{_}"))
    check("three emails an hour per address", len(sent) - before == 3)
    counts.clear()
    for i in range(12):
        asyncio.run(ask(f"user{i}@example.com", ip="7.7.7.7"))
    check("ten requests an hour per network", counts.get("rl:pwreset-ip:7.7.7.7") == 10)
    counts.clear()

    print("3. Resetting")
    asyncio.run(ask("asha@example.com"))
    token = link_token(sent[-1])[1]
    client = TestClient(main.app)
    old_session = jwt.encode({"sub": uid, "iat": int(time.time()) - 60, "exp": int(time.time()) + 3600},
                             os.environ["AUTH_SECRET"], algorithm="HS256")
    no_iat = jwt.encode({"sub": uid, "exp": int(time.time()) + 3600}, os.environ["AUTH_SECRET"], algorithm="HS256")
    check("a session works before the reset", auth.verify_token(old_session) == uid)
    r = client.post("/auth/password/reset", json={"token": token, "password": "short"})
    check("a short password is refused", r.status_code == 400 and "8 characters" in r.json()["detail"])
    check("and the link still works after that", pr.check(token)["valid"])
    check("the check endpoint says so", client.post("/auth/password/check", json={"token": token}).json()["valid"])
    sent.clear()
    r = client.post("/auth/password/reset", json={"token": token, "password": "brand-new-pass-2"})
    check("reset", r.status_code == 200 and r.json()["status"] == "changed")
    asyncio.run(settle())
    login = lambda pw: client.post("/auth/login", json={"email": "asha@example.com", "password": pw}).status_code
    check("the new password signs in", login("brand-new-pass-2") == 200)
    check("the old one doesn't", login("old-password-1") == 401)
    check("the sign-in lockout for the address is cleared", any("asha@example.com" in k for k in cleared))
    check("a link works only once", client.post("/auth/password/reset",
          json={"token": token, "password": "another-pass-3"}).status_code == 400)
    check("an unknown link fails", client.post("/auth/password/reset",
          json={"token": "made-up", "password": "another-pass-3"}).status_code == 400)

    print("4. Other devices are signed out")
    def refused(tok):
        try:
            auth.verify_token(tok)
            return False
        except HTTPException as e:
            return e.status_code == 401
    check("a session from before the reset is refused", refused(old_session))
    check("so is one with no issue time", refused(no_iat))
    fresh = jwt.encode({"sub": uid, "iat": int(time.time()) + 1, "exp": int(time.time()) + 3600},
                       os.environ["AUTH_SECRET"], algorithm="HS256")
    check("a session from after it works", auth.verify_token(fresh) == uid)
    other = add_user("ravi@example.com")
    ravi = jwt.encode({"sub": other, "iat": 1000, "exp": int(time.time()) + 3600}, os.environ["AUTH_SECRET"], algorithm="HS256")
    check("someone who never reset is unaffected", auth.verify_token(ravi) == other)

    print("5. The notice")
    notice = [m for m in sent if m["subject"] == "Your Ember password was changed"]
    check("a notice goes to the address", len(notice) == 1 and notice[0]["to"] == "asha@example.com"
          and "Trusted devices" in notice[0]["text"])

    print("6. Expiry")
    asyncio.run(ask("ravi@example.com"))
    t2 = link_token(sent[-1])[1]
    later = datetime.utcnow() + timedelta(minutes=31)
    check("an expired link fails", pr.check(t2, later) == {"valid": False} and pr.reset(t2, "whatever-pass-9", later) is None)

    print("7. Endpoint answers")
    r1 = client.post("/auth/password/forgot", json={"email": "nobody-at-all@example.com"})
    r2 = client.post("/auth/password/forgot", json={"email": "ravi@example.com"})
    check("the same answer for any address", r1.status_code == r2.status_code == 200 and r1.json() == r2.json())
    check("a malformed address is a 400", client.post("/auth/password/forgot", json={"email": "nope"}).status_code == 400)

    print("8. SMTP")
    import smtplib
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            calls.append(("connect", type(self).__name__, host, port))
        def ehlo(self): calls.append(("ehlo",))
        def starttls(self, context=None): calls.append(("starttls",))
        def login(self, user, password): calls.append(("login", user, password == "app-password"))
        def send_message(self, msg): calls.append(("send", msg))
        def quit(self): calls.append(("quit",))

    class FakeSMTPSSL(FakeSMTP):
        pass

    real = (smtplib.SMTP, smtplib.SMTP_SSL)
    smtplib.SMTP, smtplib.SMTP_SSL = FakeSMTP, FakeSMTPSSL
    import importlib
    importlib.reload(mailer)
    try:
        check("not set up: not sent", asyncio.run(mailer.send("a@b.co", "s", "t")) is False)
        os.environ.update({"SMTP_HOST": "smtp.example.com", "SMTP_USER": "me@example.com",
                           "SMTP_PASSWORD": "app-password", "SMTP_FROM": "Ember <me@example.com>"})
        ok = asyncio.run(mailer.send("asha@example.com", "Reset your Ember password", "plain", "<p>html</p>"))
        names = [c[0] for c in calls]
        check("sent over STARTTLS on 587, logged in", ok and calls[0][1:] == ("FakeSMTP", "smtp.example.com", 587)
              and names.index("starttls") < names.index("login") < names.index("send")
              and ("login", "me@example.com", True) in calls)
        msg = next(c[1] for c in calls if c[0] == "send")
        check("headers", msg["From"] == "Ember <me@example.com>" and msg["To"] == "asha@example.com"
              and msg["Subject"] == "Reset your Ember password" and msg["Message-ID"].endswith("@example.com>"))
        kinds = [p.get_content_type() for p in msg.iter_parts()]
        check("text and HTML parts", kinds == ["text/plain", "text/html"])
        calls.clear()
        os.environ.update({"SMTP_SECURITY": "ssl"})
        asyncio.run(mailer.send("asha@example.com", "s", "t"))
        check("SSL on 465", calls[0][1:] == ("FakeSMTPSSL", "smtp.example.com", 465)
              and ("starttls",) not in calls)

        class Broken(FakeSMTP):
            def login(self, user, password):
                raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

        smtplib.SMTP_SSL = Broken
        check("a provider error is reported, not raised", asyncio.run(mailer.send("a@b.co", "s", "t")) is False)
    finally:
        smtplib.SMTP, smtplib.SMTP_SSL = real
        for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_SECURITY"):
            os.environ.pop(k, None)


if __name__ == "__main__":
    run()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All password reset checks passed.")
