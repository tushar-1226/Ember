"""
Regression test for GET /memory/facts/{id}/source — the provenance click-through.

The bug this pins down: `semantic_facts.timestamp` / `session_id` track the most
recent *reinforcement* (extractor dedup, corrections, and the garden's "keep" all
bump them), so anchoring a citation on them lands in whatever conversation
happened to mention the fact last. Provenance must follow `created_at` /
`origin_session_id` instead.

Runs against SQLite — no Postgres or pgvector needed.
"""
import os
import uuid
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import Base, SemanticFact, ProceduralWorkflow, ChatMessage, ChatSession
import main
from agent.auth import get_current_user

USER = "user-under-test"
ORIGIN_THREAD = "thread-origin"
LATER_THREAD = "thread-later"


def _make_db():
    # StaticPool: every Session must share the one in-memory connection,
    # otherwise each gets its own empty database.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    # Only the tables this route touches — the rest carry pgvector columns
    # SQLite can't represent.
    Base.metadata.create_all(
        bind=engine,
        tables=[
            SemanticFact.__table__,
            ProceduralWorkflow.__table__,
            ChatMessage.__table__,
            ChatSession.__table__,
        ],
    )
    return sessionmaker(bind=engine)


def _seed(SessionLocal):
    t0 = datetime(2026, 3, 1, 9, 0, 0)
    with SessionLocal() as db:
        db.add(ChatSession(id=ORIGIN_THREAD, user_id=USER, title="Planning the move"))
        db.add(ChatSession(id=LATER_THREAD, user_id=USER, title="Unrelated chat"))

        # The conversation the fact was actually learned in.
        for i, (role, content) in enumerate([
            ("user", "Some earlier small talk."),
            ("user", "I'm moving to Berlin in June."),
            ("assistant", "Berlin in June — noted."),
            ("user", "Anyway, unrelated question about taxes."),
        ]):
            db.add(ChatMessage(
                id=f"origin-{i}", session_id=ORIGIN_THREAD, role=role,
                content=content, timestamp=t0 + timedelta(minutes=i),
            ))

        # A much later thread that merely re-mentions it.
        db.add(ChatMessage(
            id="later-0", session_id=LATER_THREAD, role="user",
            content="Reminder that I moved to Berlin.",
            timestamp=t0 + timedelta(days=90),
        ))

        # The fact: learned just after message index 1, but since reinforced —
        # timestamp and session_id both now point at the later thread.
        db.add(SemanticFact(
            id="fact-1", user_id=USER, fact="The user is moving to Berlin in June",
            category="personal", entity="User", confidence=0.9,
            created_at=t0 + timedelta(minutes=1, seconds=30),
            origin_session_id=ORIGIN_THREAD,
            timestamp=t0 + timedelta(days=90),
            session_id=LATER_THREAD,
        ))

        # A fact with no provenance at all (pre-dates the feature).
        db.add(SemanticFact(
            id="fact-orphan", user_id=USER, fact="The user likes strong coffee",
            category="preference", entity="User", confidence=1.0,
            created_at=t0, origin_session_id=None, timestamp=t0, session_id=None,
        ))

        # Someone else's fact — must never resolve for our user.
        db.add(SemanticFact(
            id="fact-other", user_id="someone-else", fact="Not yours",
            category="personal", entity="User", confidence=1.0,
            created_at=t0, origin_session_id=ORIGIN_THREAD, timestamp=t0,
        ))
        db.commit()


def main_test():
    SessionLocal = _make_db()
    _seed(SessionLocal)

    main.SessionLocal = SessionLocal
    database.SessionLocal = SessionLocal
    main.app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(main.app)

    failures = []

    def check(label, cond):
        print(("  PASS  " if cond else "  FAIL  ") + label)
        if not cond:
            failures.append(label)

    print("\n1. A reinforced fact cites where it was LEARNED, not last mentioned")
    r = client.get("/memory/facts/fact-1/source")
    check("200 OK", r.status_code == 200)
    body = r.json()
    check("cites the origin thread", body["session_id"] == ORIGIN_THREAD)
    check("titled from the origin thread", body["session_title"] == "Planning the move")
    check("timestamp is first-learned, not last-reinforced",
          body["timestamp"].startswith("2026-03-01"))
    check("last_reinforced still reported", body["last_reinforced"].startswith("2026-05-30"))
    ids = [m["id"] for m in body["messages"]]
    check(f"window centers on the originating message (got {ids})",
          ids == ["origin-0", "origin-1", "origin-2"])
    anchors = [m["id"] for m in body["messages"] if m["is_anchor"]]
    check(f"anchor is the message that stated it (got {anchors})", anchors == ["origin-1"])
    check("no message from the later thread leaked",
          all(not i.startswith("later") for i in ids))

    print("\n2. A memory with no recorded origin degrades instead of 404ing")
    r = client.get("/memory/facts/fact-orphan/source")
    check("200 OK", r.status_code == 200)
    check("empty window", r.json()["messages"] == [])
    check("content still returned", r.json()["content"] == "The user likes strong coffee")

    print("\n3. Another user's memory is not readable")
    check("404", client.get("/memory/facts/fact-other/source").status_code == 404)

    print("\n4. Unknown id is a clean 404")
    check("404", client.get(f"/memory/facts/{uuid.uuid4()}/source").status_code == 404)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        raise SystemExit(1)
    print("All provenance source checks passed.")


if __name__ == "__main__":
    main_test()
