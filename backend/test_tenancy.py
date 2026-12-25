"""
Tests for UUIDv7 ids (ids.py), the tenant context (tenancy.py) and the
tenancy map of the schema. No database needed; test_rls.py checks the
policies on a real Postgres.
"""
import asyncio
import os
import sys
import time
import uuid

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")

import ids
import tenancy
import database

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


# How each table without a user_id column is tied to a tenant. A new table must
# either carry user_id or be added here with its reason, so tenancy is decided
# when a table is made rather than found missing later.
NOT_BY_USER_ID = {
    "users": "the tenant itself (id)",
    "user_profile": "one row per user, keyed by the user's id",
    "chat_messages": "through chat_sessions.session_id",
    "server_keys": "server-wide secrets (the VAPID key), no tenant",
}


def test_ids():
    print("\nUUIDv7")
    before = time.time_ns() // 1_000_000
    made = [ids.new_id() for _ in range(5000)]
    after = time.time_ns() // 1_000_000
    parsed = [uuid.UUID(m) for m in made]
    check("they are valid UUID strings", all(str(p) == m for p, m in zip(parsed, made)))
    check("version 7", all(p.version == 7 for p in parsed))
    check("RFC 9562 variant", all(p.variant == uuid.RFC_4122 for p in parsed))
    check("no repeats in 5000", len(set(made)) == 5000)
    check("strictly increasing, as strings too", made == sorted(made) and all(a < b for a, b in zip(made, made[1:])))
    first = ids.id_time_ms(made[0])
    check("they carry the time they were made", before <= first <= after + 50)
    check("a uuid4 is not mistaken for one", _raises(lambda: ids.id_time_ms(str(uuid.uuid4()))))


def _raises(fn):
    try:
        fn()
        return False
    except ValueError:
        return True


def test_context():
    print("\nTenant context")
    check("no context: no user, not system", tenancy.current_user() is None and not tenancy.is_system())
    with tenancy.as_user("u1"):
        check("as_user sets it", tenancy.current_user() == "u1")
        with tenancy.as_user("u2"):
            check("and nests", tenancy.current_user() == "u2")
        check("and unwinds", tenancy.current_user() == "u1")
    check("and is gone after", tenancy.current_user() is None)

    async def run():
        seen = {}
        tenancy.set_user("req-user")

        async def child():
            seen["task"] = tenancy.current_user()

        await asyncio.get_running_loop().create_task(child())
        seen["thread"] = await asyncio.to_thread(tenancy.current_user)

        async def loop_body():
            seen["loop_system"] = tenancy.is_system()
            seen["loop_user"] = tenancy.current_user()

        await tenancy.system_task(loop_body())
        seen["after_loop_system"] = tenancy.is_system()
        return seen

    seen = asyncio.run(run())
    check("a task a request starts keeps its user", seen["task"] == "req-user")
    check("so does asyncio.to_thread", seen["thread"] == "req-user")
    check("a system loop is system", seen["loop_system"] is True)
    check("and has no user from where it was started", seen["loop_user"] is None)
    check("and the system flag doesn't leak back", seen["after_loop_system"] is False)
    check("asyncio.run left this thread's context alone", tenancy.current_user() is None)


def test_schema_map():
    print("\nEvery table has a tenant story")
    for t in database.Base.metadata.sorted_tables:
        ok = "user_id" in t.columns or t.name in NOT_BY_USER_ID
        check(f"{t.name}: {'user_id' if 'user_id' in t.columns else NOT_BY_USER_ID.get(t.name, 'NO TENANT COLUMN')}", ok)
    for name in database.RLS_TABLES:
        check(f"RLS table {name} has user_id", "user_id" in database.Base.metadata.tables[name].columns)


if __name__ == "__main__":
    test_ids()
    test_context()
    test_schema_map()
    print(f"\n{'All passed' if not FAILURES else f'{len(FAILURES)} FAILED'}")
    sys.exit(1 if FAILURES else 0)
