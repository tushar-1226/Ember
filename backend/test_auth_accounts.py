"""
Tests for sign-up, sign-in and Google sign-in.

Passwords: a long password must not be matched by a different one that
shares its first 72 bytes (bcrypt's limit), old hashes still work and are
upgraded only when that's safe, and an account with no password matches
nothing. Sign-in: a wrong password and an unknown email take about as long,
repeated failures are refused for a while, and the limiter never locks
everyone out if Redis is down. Google: only a confirmed email, only through
an assertion from the Next.js server, never usable as a session.
"""
import os
import time

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-account-checks-0123456789"

import bcrypt
import jwt
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import Base, User
import main
import agent.ratelimit as ratelimit
from agent.auth import NO_PASSWORD, hash_password, needs_rehash, verify_password, verify_token

SECRET = os.environ["AUTH_SECRET"]
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


class FakeRedis:
    def __init__(self):
        self.data, self.expiry, self.down = {}, {}, False

    def _guard(self):
        if self.down:
            raise ConnectionError("redis is down")

    def get(self, k):
        self._guard()
        return self.data.get(k)

    def incr(self, k):
        self._guard()
        self.data[k] = int(self.data.get(k, 0)) + 1
        return self.data[k]

    def expire(self, k, s):
        self.expiry[k] = s

    def ttl(self, k):
        return self.expiry.get(k, -1)

    def delete(self, k):
        self.data.pop(k, None)


def run():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[User.__table__])
    SessionLocal = sessionmaker(bind=engine)
    database.SessionLocal = main.SessionLocal = SessionLocal
    redis = FakeRedis()
    database.redis_client = redis
    client = TestClient(main.app)
    login = lambda e, p: client.post("/auth/login", json={"email": e, "password": p})

    print("\n1. Passwords")
    long_pw = "L" * 80 + "-tail-one"
    h = hash_password(long_pw)
    check("new hashes are pre-hashed", h.startswith("bcrypt-sha256$"))
    check("a long password verifies", verify_password(long_pw, h))
    check("one sharing its first 72 bytes doesn't", not verify_password("L" * 80 + "-tail-TWO", h))
    legacy = bcrypt.hashpw(b"old-password-1", bcrypt.gensalt()).decode()
    check("an old-style hash still verifies", verify_password("old-password-1", legacy))
    check("and is upgraded when the password is short enough to be sure", needs_rehash("old-password-1", legacy))
    check("but not past 72 bytes, where it can't be sure", not needs_rehash(long_pw, legacy))
    check("a new hash is never upgraded", not needs_rehash(long_pw, h))
    check("a Google-only account matches no password", not verify_password("anything-at-all", NO_PASSWORD))
    check("a malformed hash matches nothing", not verify_password("x", "$2b$garbage"))

    print("\n2. Sign-up")
    check("a long password is accepted", client.post("/auth/register", json={"email": "a@example.com", "password": long_pw}).status_code == 201)
    check("past 256 characters is refused", client.post("/auth/register", json={"email": "b@example.com", "password": "x" * 257}).status_code == 400)
    check("signed in with the long password", login("a@example.com", long_pw).status_code == 200)
    check("not with a different one sharing 72 bytes", login("a@example.com", "L" * 80 + "-tail-TWO").status_code == 401)
    with SessionLocal() as db:
        db.add(User(id="u-legacy", email="legacy@example.com", password_hash=legacy))
        db.commit()
    check("an old account signs in", login("legacy@example.com", "old-password-1").status_code == 200)
    with SessionLocal() as db:
        check("and its hash is upgraded", db.get(User, "u-legacy").password_hash.startswith("bcrypt-sha256$"))
    check("and still signs in after", login("legacy@example.com", "old-password-1").status_code == 200)

    redis.data.clear()
    codes = [client.post("/auth/register", json={"email": f"s{i}@example.com", "password": "password-123"}).status_code
             for i in range(ratelimit.SIGNUP_MAX + 1)]
    check("sign-ups from one address are capped", codes[:-1] == [201] * ratelimit.SIGNUP_MAX and codes[-1] == 429)
    redis.data.clear()

    print("\n3. Sign-in: timing and limits")
    def median_ms(e, p, n=5):
        xs = []
        for _ in range(n):
            t = time.perf_counter()
            login(e, p)
            xs.append((time.perf_counter() - t) * 1000)
        redis.data.clear()
        return sorted(xs)[n // 2]
    wrong, unknown = median_ms("a@example.com", "wrong-pass-1"), median_ms("nobody@example.com", "wrong-pass-1")
    check(f"unknown email takes about as long as a wrong password ({unknown:.0f} vs {wrong:.0f} ms)", unknown > wrong * 0.5)

    codes = [login("a@example.com", f"guess-{i}").status_code for i in range(ratelimit.LOGIN_MAX_FAILURES)]
    r = login("a@example.com", "guess-x")
    check("wrong passwords are refused until the limit", codes == [401] * ratelimit.LOGIN_MAX_FAILURES)
    check("then the email is blocked, saying for how long", r.status_code == 429 and r.headers.get("retry-after") == str(ratelimit.LOGIN_WINDOW))
    check("even the right password waits", login("a@example.com", long_pw).status_code == 429)
    check("other accounts aren't affected", login("legacy@example.com", "old-password-1").status_code == 200)
    redis.delete(ratelimit.login_key("a@example.com"))  # the window ends
    login("a@example.com", "guess-y")
    check("a correct password clears the count", login("a@example.com", long_pw).status_code == 200
          and ratelimit.login_key("a@example.com") not in redis.data)
    redis.down = True
    check("with Redis down, sign-in still works", login("a@example.com", long_pw).status_code == 200)
    check("and wrong passwords are still refused", login("a@example.com", "nope-nope-1").status_code == 401)
    redis.down = False

    print("\n4. Google")
    now = int(time.time())
    def assertion(sub="g-123", email="new@example.com", verified=True, typ="oauth_google", life=120, secret=SECRET):
        return jwt.encode({"sub": sub, "email": email, "email_verified": verified, "typ": typ,
                           "iat": now, "exp": now + life}, secret, algorithm="HS256")
    g = lambda a: client.post("/auth/oauth/google", json={"assertion": a})

    r = g(assertion())
    check("a new Google user gets an account", r.status_code == 200 and r.json()["created"] is True)
    new_id = r.json()["id"]
    check("the same Google account comes back to it", g(assertion()).json()["id"] == new_id)
    check("even after changing its email at Google", g(assertion(email="renamed@example.com")).json()["id"] == new_id)
    check("that account has no password", login("new@example.com", "anything-1").status_code == 401)

    r = g(assertion(sub="g-legacy", email="Legacy@Example.com"))
    check("a confirmed email joins the existing account", r.json()["id"] == "u-legacy" and r.json()["created"] is False)
    check("which keeps its password", login("legacy@example.com", "old-password-1").status_code == 200)
    check("but another Google account can't take it over", g(assertion(sub="g-intruder", email="legacy@example.com")).status_code == 409)

    check("an unconfirmed email is refused", g(assertion(sub="g-9", email="x@example.com", verified=False)).status_code == 403)
    check("a session token is no assertion", g(jwt.encode({"sub": "g-1", "exp": now + 60}, SECRET, algorithm="HS256")).status_code == 401)
    check("another purpose's token is no assertion", g(assertion(typ="spotify_oauth")).status_code == 401)
    check("a long-lived assertion is refused", g(assertion(life=3600)).status_code == 401)
    check("one not signed by this server is refused", g(assertion(secret="someone-else-secret-0123456789abcdef")).status_code == 401)
    check("an expired one is refused", g(jwt.encode({"sub": "g-123", "email": "new@example.com", "email_verified": True,
                                                    "typ": "oauth_google", "iat": now - 600, "exp": now - 400}, SECRET, algorithm="HS256")).status_code == 401)
    try:
        verify_token(assertion())
        as_session = True
    except HTTPException:
        as_session = False
    check("and an assertion never works as a session", not as_session)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} account check(s) failed.")
        raise SystemExit(1)
    print("All account checks passed.")


if __name__ == "__main__":
    run()
