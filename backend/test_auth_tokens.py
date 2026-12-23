"""
Tests for session and purpose tokens.

A session token must expire: one without `exp` would be valid forever, so a
leaked one could never be retired short of rotating AUTH_SECRET. A purpose
token (the Spotify OAuth state) passes through URLs and a third party, so it
must work only for its own job and never as a session. And connecting
Spotify must not put the session token in any URL.
"""
import os
import time
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-token-checks-only-0123456789"
os.environ.setdefault("SPOTIFY_CLIENT_ID", "test-client")

import jwt
from fastapi import HTTPException
from fastapi.testclient import TestClient

import main
from agent.auth import mint_purpose_token, verify_purpose_token, verify_token

SECRET = os.environ["AUTH_SECRET"]
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def session(claims, secret=SECRET):
    return jwt.encode(claims, secret, algorithm="HS256")


def rejected(token):
    try:
        verify_token(token)
        return False
    except HTTPException as e:
        return e.status_code == 401


def run():
    now = int(time.time())
    print("\n1. Session tokens")
    check("a token like the frontend's is accepted", verify_token(session({"sub": "u1", "iat": now, "exp": now + 3600})) == "u1")
    check("a token without exp is refused", rejected(session({"sub": "u1"})))
    check("an expired token is refused", rejected(session({"sub": "u1", "exp": now - 120})))
    check("a token without sub is refused", rejected(session({"exp": now + 3600})))
    check("a token signed with another secret is refused", rejected(session({"sub": "u1", "exp": now + 3600}, "wrong-secret-0123456789-abcdefghij")))
    check("a tampered token is refused", rejected(session({"sub": "u1", "exp": now + 3600})[:-2] + "xx"))
    check("a token with alg none is refused", rejected(jwt.encode({"sub": "u1", "exp": now + 3600}, None, algorithm="none")))

    print("\n2. Purpose tokens")
    state = mint_purpose_token("u1", "spotify_oauth")
    check("works for its purpose", verify_purpose_token(state, "spotify_oauth") == "u1")
    check("never works as a session", rejected(state))
    try:
        verify_purpose_token(state, "something_else")
        wrong = False
    except jwt.PyJWTError:
        wrong = True
    check("not for another purpose", wrong)
    try:
        verify_purpose_token(session({"sub": "u1", "exp": now + 3600}), "spotify_oauth")
        as_state = False
    except jwt.PyJWTError:
        as_state = True
    check("a session token isn't accepted as a state", as_state)
    claims = jwt.decode(state, SECRET, algorithms=["HS256"])
    check("it lasts ten minutes", 590 <= claims["exp"] - claims["iat"] <= 610)
    check("two states for one user differ", mint_purpose_token("u1", "spotify_oauth") != state)

    print("\n3. Connecting Spotify")
    client = TestClient(main.app)
    check("the old token-in-URL endpoint is gone", client.get("/auth/spotify/login?token=x").status_code in (404, 405))
    check("start needs a signed-in user", client.post("/auth/spotify/start").status_code in (401, 403))
    token = session({"sub": "u1", "exp": now + 3600})
    r = client.post("/auth/spotify/start", headers={"Authorization": f"Bearer {token}"})
    url = r.json().get("url", "") if r.status_code == 200 else ""
    q = parse_qs(urlparse(url).query)
    check("start returns Spotify's consent URL", url.startswith("https://accounts.spotify.com/authorize"))
    check("the session token is nowhere in it", token not in url)
    check("its state is a Spotify-only token for this user", verify_purpose_token(q["state"][0], "spotify_oauth") == "u1")
    check("the callback refuses a session token as state",
          client.get(f"/auth/spotify/callback?code=c&state={token}", follow_redirects=False).status_code == 401)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} token check(s) failed.")
        raise SystemExit(1)
    print("All token checks passed.")


if __name__ == "__main__":
    run()
