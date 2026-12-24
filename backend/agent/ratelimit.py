"""
Rate limits on sign-in and sign-up, counted in Redis.

Sign-in failures are counted per email: after LOGIN_MAX_FAILURES wrong
passwords in LOGIN_WINDOW seconds, that email is refused until the window
ends. Not per IP: sign-in reaches the backend from the Next.js server, so
every user would share one address. The cost is that anyone can lock an
email out for a while by failing on purpose; the window is short for that
reason. A correct password clears the count.

Sign-ups are counted per client IP (the browser calls /auth/register
directly). Behind a reverse proxy that becomes the proxy's address, so the
deployment must pass the real one through before this means much.

If Redis is unreachable, limits are skipped rather than locking everyone out.
"""

import os
from typing import Tuple

LOGIN_MAX_FAILURES = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
LOGIN_WINDOW = int(os.getenv("LOGIN_WINDOW_SECONDS", "900"))
SIGNUP_MAX = int(os.getenv("SIGNUP_MAX_PER_IP", "10"))
SIGNUP_WINDOW = int(os.getenv("SIGNUP_WINDOW_SECONDS", "3600"))


def _redis():
    from database import redis_client
    return redis_client


def blocked(key: str, limit: int) -> Tuple[bool, int]:
    """(blocked, seconds until the window ends) without counting anything."""
    try:
        r = _redis()
        count = int(r.get(key) or 0)
        if count >= limit:
            return True, max(1, int(r.ttl(key) or 1))
    except Exception as e:
        print(f"Rate limit check skipped (Redis unavailable): {e}")
    return False, 0


def hit(key: str, window: int) -> int:
    """Count one event; the window starts at the first. Returns the count."""
    try:
        r = _redis()
        count = r.incr(key)
        if count == 1:
            r.expire(key, window)
        return int(count)
    except Exception as e:
        print(f"Rate limit count skipped (Redis unavailable): {e}")
        return 0


def clear(key: str) -> None:
    try:
        _redis().delete(key)
    except Exception:
        pass


def login_key(email: str) -> str:
    return f"auth:login-fail:{email}"


def signup_key(ip: str) -> str:
    return f"auth:signup:{ip}"
