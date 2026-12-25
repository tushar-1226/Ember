"""
Row-level security on a real Postgres (database.setup_rls, tenancy.py).

Makes a throwaway database on the dev cluster (POSTGRES_URL's server, which
must let the login role create databases and roles), runs init_db against it,
and checks that the app's connections really are the unprivileged role, that a
user sees and changes only their own rows even when a query forgets its
user_id filter, that no context means no rows, that system sees everything,
and that the same holds through the API with a real sign-in. Drops the
database afterwards.

Run inside `nix develop` with Postgres up (emberctl up).
"""
import asyncio
import os
import sys
import time
import uuid
from datetime import date, datetime

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ADMIN_URL = os.environ.get("POSTGRES_URL")
if not ADMIN_URL:
    sys.exit("POSTGRES_URL is not set; run inside `nix develop`.")
TEST_DB = "ember_rls_test"
url = make_url(ADMIN_URL)
os.environ["POSTGRES_URL"] = url.set(database=TEST_DB).render_as_string(hide_password=False)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-rls-checks-0123456789"
os.environ["MODEL_HEALTH"] = "off"

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def recreate_db():
    server = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with server.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
        c.execute(text(f"CREATE DATABASE {TEST_DB}"))
    server.dispose()


def drop_db():
    import database
    database.engine.dispose()
    database.admin_engine.dispose()
    server = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with server.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
    server.dispose()


def fails(fn):
    try:
        fn()
        return False
    except Exception:
        return True


A, B = "rls-user-a", "rls-user-b"


def main_test():
    recreate_db()
    import database
    import tenancy
    from database import SessionLocal, SemanticFact, MemoryEmbedding, Decision, WellbeingCheckin, User, ApiKey
    from ids import new_id

    database.init_db()
    status = database.rls_status()

    print("\nSetup")
    check("row-level security is enforced", status["enforced"] is True)
    check("on the first batch of tables", set(status["tables"]) == set(database.RLS_TABLES))
    with SessionLocal() as db:
        role = db.execute(text("SELECT current_user")).scalar()
        flags = db.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")).first()
    check("the app's connections are the app role", role == database.APP_DB_ROLE)
    check("which is neither superuser nor BYPASSRLS", flags == (False, False))
    with database.admin_engine.connect() as c:
        policies = c.execute(text(
            "SELECT tablename FROM pg_policies WHERE policyname = 'ember_tenant'")).scalars().all()
        forced = c.execute(text(
            "SELECT relname FROM pg_class WHERE relrowsecurity AND relforcerowsecurity")).scalars().all()
    check("every listed table has the policy", set(policies) == set(database.RLS_TABLES))
    check("and forces it on the owner too", set(database.RLS_TABLES) <= set(forced))
    again = database.setup_rls()
    check("setting it up again is harmless", again["enforced"] is True)

    # The bug this guards against: a session-level SET ROLE undone by the
    # pool's rollback, so only the first transaction on a connection was the
    # app role. Reuse the same pooled connections many times, after commits
    # and rollbacks, and look every time.
    roles = set()
    for i in range(12):
        with SessionLocal() as db:
            roles.add(db.execute(text("SELECT current_user")).scalar())
            if i % 3 == 0:
                db.rollback()
                roles.add(db.execute(text("SELECT current_user")).scalar())
            elif i % 3 == 1:
                db.commit()
                roles.add(db.execute(text("SELECT current_user")).scalar())
    check("every transaction on reused connections is the app role", roles == {database.APP_DB_ROLE})

    def fact(user, text_):
        return SemanticFact(id=new_id(), user_id=user, fact=text_, category="test", entity="user",
                            confidence=0.9, status="active", timestamp=datetime.utcnow(), created_at=datetime.utcnow())

    print("\nSystem sees everyone")
    with tenancy.as_system():
        with SessionLocal() as db:
            fa, fb = fact(A, "A likes tea"), fact(B, "B likes coffee")
            db.add_all([fa, fb, User(id=A, email="a@example.com", password_hash="!"),
                        User(id=B, email="b@example.com", password_hash="!")])
            db.add(Decision(id=new_id(), user_id=B, title="B's decision", created_at=datetime.utcnow()))
            db.add(WellbeingCheckin(id=new_id(), user_id=B, day=date.today().isoformat()))
            db.commit()
            a_id, b_id = fa.id, fb.id
        with SessionLocal() as db:
            check("system reads both users' facts", db.query(SemanticFact).count() == 2)

    print("\nA tenant sees only their own, even without a filter")
    with tenancy.as_user(A):
        with SessionLocal() as db:
            rows = db.query(SemanticFact).all()  # no user_id filter on purpose
            check("an unfiltered query returns only A's facts", [r.id for r in rows] == [a_id])
            check("B's fact by id is not there", db.get(SemanticFact, b_id) is None)
            check("nor B's decision", db.query(Decision).count() == 0)
            check("nor B's check-in", db.query(WellbeingCheckin).count() == 0)
            changed = db.query(SemanticFact).filter(SemanticFact.id == b_id).update({"fact": "hijacked"})
            check("updating B's fact touches nothing", changed == 0)
            deleted = db.query(SemanticFact).filter(SemanticFact.id == b_id).delete()
            check("deleting it touches nothing", deleted == 0)
            db.commit()
            check("tables outside the batch still work", db.query(User).count() == 2)

        def write_for_b():
            with SessionLocal() as db:
                db.add(fact(B, "planted by A"))
                db.commit()
        check("A can't write a row as B", fails(write_for_b))

        def move_to_b():
            with SessionLocal() as db:
                db.query(SemanticFact).filter(SemanticFact.id == a_id).update({"user_id": B})
                db.commit()
        check("nor hand their own row to B", fails(move_to_b))

        with SessionLocal() as db:
            db.add(fact(A, "A's new fact"))
            db.commit()
            check("but can write their own", db.query(SemanticFact).count() == 2)

    with tenancy.as_system():
        with SessionLocal() as db:
            check("B's fact is untouched", db.get(SemanticFact, b_id).fact == "B likes coffee")

    print("\nReused connections keep isolating")
    for i in range(10):
        with tenancy.as_user(B):
            with SessionLocal() as db:
                seen = {r.user_id for r in db.query(SemanticFact).all()}
        if seen != {B}:
            break
    check("ten sessions in a row as B see only B's rows", seen == {B})

    print("\nNo context, no rows")
    with SessionLocal() as db:
        check("an unscoped query sees nothing", db.query(SemanticFact).count() == 0)

    def write_unscoped():
        with SessionLocal() as db:
            db.add(fact(A, "no context"))
            db.commit()
    check("and can't write", fails(write_unscoped))

    print("\nThe context follows tasks and threads")

    async def request_like():
        tenancy.set_user(A)

        async def extract_in_background():
            with SessionLocal() as db:
                db.add(fact(A, "from a background task"))
                db.commit()

        await asyncio.get_running_loop().create_task(extract_in_background())

        def count_in_thread():
            with SessionLocal() as db:
                return db.query(SemanticFact).count()

        return await asyncio.to_thread(count_in_thread)

    check("a task and a thread a request starts act as its user", asyncio.run(request_like()) == 3)

    print("\nThrough the API, with a real sign-in")
    import jwt
    from fastapi.testclient import TestClient
    import main
    client = TestClient(main.app)

    def token(user):
        now = int(time.time())
        return jwt.encode({"sub": user, "iat": now - 5, "exp": now + 300}, os.environ["AUTH_SECRET"], algorithm="HS256")

    ha, hb = {"Authorization": f"Bearer {token(A)}"}, {"Authorization": f"Bearer {token(B)}"}
    facts_a = client.get("/memory/facts", headers=ha).json()
    check("A's memory list is A's", {f["fact"] for f in facts_a} == {"A likes tea", "A's new fact", "from a background task"})
    facts_b = client.get("/memory/facts", headers=hb).json()
    check("B's is B's", [f["fact"] for f in facts_b] == ["B likes coffee"])
    check("A deleting B's fact is a 404", client.delete(f"/memory/facts/{b_id}", headers=ha).status_code == 404)
    check("B's decisions reach B", len(client.get("/decisions", headers=hb).json()["decisions"]) == 1)
    check("and not A", len(client.get("/decisions", headers=ha).json()["decisions"]) == 0)
    r = client.post("/decisions", headers=ha, json={"title": "A decides", "expected": "good things"})
    check("A can make a decision", r.status_code == 201)

    print("\nThrough MCP")
    import agent.credentials as creds
    with tenancy.as_system():
        key = creds.issue_key(A, label="rls test", scope="mcp_read")
    r = client.post("/mcp", headers={"Authorization": f"Bearer {key}"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_profile", "arguments": {}}})
    about = [f["fact"] for f in r.json()["result"]["structuredContent"]["about"]] if r.status_code == 200 else []
    check("an MCP key sees its owner's profile only", "A likes tea" in about and "B likes coffee" not in about)

    print("\nRecorded on rows")
    with tenancy.as_system():
        with SessionLocal() as db:
            newest = db.query(SemanticFact).filter(SemanticFact.fact == "A's new fact").first()
    check("new rows get UUIDv7 ids", uuid.UUID(newest.id).version == 7)


if __name__ == "__main__":
    try:
        main_test()
    finally:
        drop_db()
    print(f"\n{'All passed' if not FAILURES else f'{len(FAILURES)} FAILED'}")
    sys.exit(1 if FAILURES else 0)
