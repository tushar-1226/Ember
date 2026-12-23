"""
Tests for headless sign-in — how `ember login` gets a credential onto a machine
that has no browser and no cookie jar.

The things that matter here are the ones that would be quietly catastrophic:
a key recoverable from a database dump, a device code that can be replayed for
a second key, a pending code that a second confirmation can re-point at someone
else, and revocation that doesn't actually revoke.
"""
import os
import time
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-cli-auth-0123456789")

import jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import Base, ApiKey, CliAuthRequest
import main
import agent.credentials as creds
from agent.auth import get_current_user, verify_token

USER = "user-under-test"
OTHER = "someone-else"
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def poll(client, device_code):
    """Poll the way a well-behaved client does — the server rate-limits anyone
    who ignores the interval it advertised, so tests have to honor it too."""
    time.sleep(1.05)
    return client.post("/auth/cli/poll", json={"device_code": device_code}).json()


def install_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    # Account deletion reaches every table, so this test needs all of them.
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, creds):
        mod.SessionLocal = SessionLocal
    return SessionLocal


def main_test():
    SessionLocal = install_db()
    as_user = {"who": USER}
    main.app.dependency_overrides[get_current_user] = lambda: as_user["who"]
    client = TestClient(main.app)

    # ------------------------------------------------------------------
    print("\n1. A key is readable exactly once, and never again")
    key = creds.issue_key(USER, label="ember-cli on test-box")
    check("the key is returned in plaintext to its owner", key.startswith("emb_sk_"))
    check("and it identifies the user", creds.verify_key(key) == USER)

    with SessionLocal() as db:
        stored = db.query(ApiKey).filter(ApiKey.user_id == USER).one()
    check("only a hash is stored — a database dump can't be replayed",
          key not in (stored.key_hash, stored.prefix) and len(stored.key_hash) == 64)
    check("enough of it is kept to tell keys apart in a list",
          key.startswith(stored.prefix) and len(stored.prefix) < len(key))
    check("the label says which machine is signed in", stored.label == "ember-cli on test-box")

    listed = client.get("/auth/keys").json()
    check("listing a user's machines shows the key's prefix", listed[0]["prefix"] == stored.prefix)
    check("and never the key itself",
          all(key not in str(v) for v in listed[0].values()))

    # ------------------------------------------------------------------
    print("\n2. A key is a credential everywhere a JWT is")
    check("verify_token accepts an API key", verify_token(key) == USER)
    jwt_token = jwt.encode({"sub": USER, "exp": int(time.time()) + 3600}, os.environ["AUTH_SECRET"], algorithm="HS256")
    check("and still accepts a browser JWT", verify_token(jwt_token) == USER)

    from fastapi import HTTPException
    def rejects(token):
        try:
            verify_token(token)
            return False
        except HTTPException as e:
            return e.status_code == 401
    check("a made-up key is rejected", rejects("emb_sk_not-a-real-key"))
    check("a garbage token is rejected", rejects("garbage"))

    # ------------------------------------------------------------------
    print("\n3. Revoking signs that machine out")
    key_id = listed[0]["id"]
    check("revoking reports success", client.delete(f"/auth/keys/{key_id}").status_code == 200)
    check("the revoked key stops authenticating", creds.verify_key(key) is None)
    check("and drops off the list", client.get("/auth/keys").json() == [])

    as_user["who"] = OTHER
    others_key = creds.issue_key(OTHER)
    others_id = client.get("/auth/keys").json()[0]["id"]
    as_user["who"] = USER
    check("one user can't revoke another's machine",
          client.delete(f"/auth/keys/{others_id}").status_code == 404)
    check("which leaves it working", creds.verify_key(others_key) == OTHER)

    # ------------------------------------------------------------------
    print("\n4. The device flow hands the key to the CLI that asked for it")
    started = client.post("/auth/cli/start", json={"label": "ember-cli on test-box"}).json()
    check("start needs no credential — nobody is signed in yet", "device_code" in started)
    check("the human gets a short code", len(started["user_code"]) == 9)
    check("the code avoids characters people misread",
          not set(started["user_code"]) & set("O0I1L5S"))
    check("and a URL with it already filled in",
          started["user_code"] in started["verification_url_complete"])

    device = started["device_code"]
    check("polling before approval yields nothing",
          poll(client, device)["status"] == "pending")
    check("a client that ignores the interval is told to slow down",
          client.post("/auth/cli/poll", json={"device_code": device}).json()["status"] == "slow_down")

    described = client.get("/auth/cli/request", params={"code": started["user_code"]}).json()
    check("the browser can see what's asking", described["label"] == "ember-cli on test-box")
    check("an unknown code isn't confirmable",
          client.get("/auth/cli/request", params={"code": "ZZZZ-ZZZZ"}).status_code == 404)

    resolved = client.post("/auth/cli/resolve", json={"user_code": started["user_code"].lower().replace("-", "")})
    check("the code can be typed back in any shape", resolved.json()["status"] == "approved")

    claimed = poll(client, device)
    check("the CLI receives a key", claimed["status"] == "approved" and claimed["api_key"].startswith("emb_sk_"))
    check("issued to whoever confirmed in the browser", creds.verify_key(claimed["api_key"]) == USER)
    check("carrying the label it asked under",
          client.get("/auth/keys").json()[0]["label"] == "ember-cli on test-box")

    # ------------------------------------------------------------------
    print("\n5. A device code is good for one key, once")
    replay = poll(client, device)
    check("replaying the poll yields no second key", replay.get("api_key") is None)
    check("and reports the request as spent", replay["status"] == "expired")
    check("exactly one key exists from that login", len(client.get("/auth/keys").json()) == 1)

    with SessionLocal() as db:
        spent = db.query(CliAuthRequest).filter(CliAuthRequest.user_code == started["user_code"]).one()
    check("the spent request is marked, not left reusable", spent.status == "claimed")
    check("and never held the key itself", not hasattr(spent, "api_key"))

    # ------------------------------------------------------------------
    print("\n6. Denying, expiry, and second confirmations")
    denied = client.post("/auth/cli/start", json={}).json()
    client.post("/auth/cli/resolve", json={"user_code": denied["user_code"], "approve": False})
    result = poll(client, denied["device_code"])
    check("a denied login gets no key", result["status"] == "denied" and "api_key" not in result)

    stale = client.post("/auth/cli/start", json={}).json()
    with SessionLocal() as db:
        row = db.query(CliAuthRequest).filter(CliAuthRequest.user_code == stale["user_code"]).one()
        row.expires_at = datetime.utcnow() - timedelta(seconds=1)
        db.commit()
    check("an expired code can no longer be confirmed",
          client.post("/auth/cli/resolve", json={"user_code": stale["user_code"]}).status_code == 404)
    check("and polling it reports expiry",
          poll(client, stale["device_code"])["status"] == "expired")

    contested = client.post("/auth/cli/start", json={}).json()
    client.post("/auth/cli/resolve", json={"user_code": contested["user_code"]})
    as_user["who"] = OTHER
    second = client.post("/auth/cli/resolve", json={"user_code": contested["user_code"]}).json()
    as_user["who"] = USER
    check("a second confirmation can't re-point an approved code", second["status"] == "approved")
    got = poll(client, contested["device_code"])
    check("the key still goes to whoever confirmed first",
          creds.verify_key(got["api_key"]) == USER)

    unknown = poll(client, "never-issued")
    check("a device code nobody issued gets nothing", unknown["status"] == "unknown")

    # ------------------------------------------------------------------
    print("\n7. Deleting an account takes its credentials with it")
    # A key outliving its user would keep resolving to a user_id that no longer
    # exists — an account that's gone from every screen but still has a way in.
    doomed = creds.issue_key(OTHER)
    as_user["who"] = OTHER
    client.delete("/users/me")
    as_user["who"] = USER
    check("its keys stop working", creds.verify_key(doomed) is None)
    with SessionLocal() as db:
        check("and leave no rows behind",
              db.query(ApiKey).filter(ApiKey.user_id == OTHER).count() == 0)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All CLI auth checks passed.")


if __name__ == "__main__":
    main_test()
