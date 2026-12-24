"""
Sending email, over SMTP.

Configured from the environment:

  SMTP_HOST      the provider's server, e.g. smtp.gmail.com
  SMTP_PORT      587 (STARTTLS, the default), or 465 with SMTP_SECURITY=ssl
  SMTP_USER      the login, often the full address
  SMTP_PASSWORD  for Gmail, an App Password, not the account password
  SMTP_FROM      the sender shown, e.g. "Ember <you@gmail.com>"; defaults to SMTP_USER
  SMTP_SECURITY  starttls (default), ssl, or none (only for a local test server)

Without SMTP_HOST, nothing is sent. On a local setup (FRONTEND_URL on
localhost) the message is printed to the backend's log instead, so the flow
can be tried without a mail account; anywhere else it's only noted that
email isn't set up. The password is never logged.
"""

import asyncio
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from typing import Optional
from urllib.parse import urlparse

SMTP_TIMEOUT = float(os.getenv("SMTP_TIMEOUT", "20"))


def configured() -> bool:
    return bool(os.getenv("SMTP_HOST", "").strip())


def is_local() -> bool:
    host = urlparse(os.getenv("FRONTEND_URL", "http://localhost:3000")).hostname or ""
    return host in {"localhost", "127.0.0.1", "::1"}


def _sender() -> str:
    raw = os.getenv("SMTP_FROM", "").strip() or os.getenv("SMTP_USER", "").strip()
    name, addr = parseaddr(raw)
    return formataddr((name or "Ember", addr)) if addr else ""


def _build(to: str, subject: str, text: str, html: Optional[str]) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = _sender()
    msg["To"] = to
    msg["Subject"] = subject
    domain = parseaddr(msg["From"])[1].split("@")[-1] or "ember.local"
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def _send_sync(msg: EmailMessage) -> None:
    host = os.getenv("SMTP_HOST", "").strip()
    security = os.getenv("SMTP_SECURITY", "starttls").strip().lower()
    port = int(os.getenv("SMTP_PORT", "465" if security == "ssl" else "587"))
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    context = ssl.create_default_context()
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
    try:
        server.ehlo()
        if security == "starttls":
            server.starttls(context=context)
            server.ehlo()
        if user:
            server.login(user, password)
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass


async def send(to: str, subject: str, text: str, html: Optional[str] = None) -> bool:
    """Send one email. Returns whether it went out. Never raises."""
    if not configured():
        if is_local():
            print(f"\n[dev email, SMTP not set up] To: {to}\nSubject: {subject}\n\n{text}\n[end of email]\n")
        else:
            print("Email not sent: SMTP_HOST isn't set.")
        return False
    msg = _build(to, subject, text, html)
    if not msg["From"]:
        print("Email not sent: set SMTP_FROM or SMTP_USER.")
        return False
    try:
        await asyncio.get_running_loop().run_in_executor(None, _send_sync, msg)
        return True
    except Exception as e:
        # The provider's reply can be useful; it never contains the password.
        print(f"Email to one recipient failed: {type(e).__name__}: {str(e)[:200]}")
        return False
