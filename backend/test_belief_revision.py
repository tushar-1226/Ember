"""
Tests for belief revision — contradictions supersede instead of overwriting.

The failure this guards against is a superseded belief leaking back into
retrieval, resurfacing, or the dashboard: Ember confidently asserting something
the user already corrected. Every read path that feeds the agent is checked.

Runs against SQLite. No Postgres, no pgvector, no LLM calls (the classifier and
the vector pre-filter are both stubbed).
"""
import asyncio
import os
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import (
    Base, SemanticFact, ProceduralWorkflow, ChatMessage, ChatSession, Resurfacing,
)
import main
import agent.memory as memory_mod
import agent.resurfacing as resurfacing_mod
import agent.contradiction as contradiction_mod
from agent.memory import MemoryStore
from agent.auth import get_current_user

USER = "user-under-test"

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        bind=engine,
        tables=[
            SemanticFact.__table__, ProceduralWorkflow.__table__,
            ChatMessage.__table__, ChatSession.__table__, Resurfacing.__table__,
        ],
    )
    SessionLocal = sessionmaker(bind=engine)
    # Each module imported SessionLocal by name, so redirect them all.
    for mod in (database, main, memory_mod, resurfacing_mod, contradiction_mod):
        mod.SessionLocal = SessionLocal
    return SessionLocal


def add_fact(SessionLocal, fact_id, text, *, status="active", entity="User",
             supersedes=None, ack=False, user=USER, confidence=0.9):
    with SessionLocal() as db:
        now = datetime.utcnow()
        db.add(SemanticFact(
            id=fact_id, user_id=user, fact=text, category="preference", entity=entity,
            confidence=confidence, strength=0.9, status=status, supersedes_id=supersedes,
            revision_ack=ack, created_at=now, timestamp=now, last_accessed=now,
            superseded_at=now if status == "superseded" else None,
        ))
        db.commit()


def main_test():
    # Grab the real classifier entry point before the stubs go in — test 7
    # exercises its error handling and must not run against a stub.
    real_classify = contradiction_mod._classify

    SessionLocal = install_db()
    main.app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(main.app)

    # ------------------------------------------------------------------
    print("\n1. A contradicting fact supersedes the old one instead of overwriting")
    add_fact(SessionLocal, "old-1", "The user is vegetarian")
    add_fact(SessionLocal, "new-1", "The user eats fish now")

    # Stub the two expensive halves: vector pre-filter and LLM classifier.
    contradiction_mod.MemoryStore.search_memories = staticmethod(
        lambda query, user_id, top_k=5: [
            {"memory_id": "old-1", "memory_type": "semantic", "similarity": 0.88}
        ]
    )

    async def says_contradicts(old, new):
        return "contradicts"
    contradiction_mod._classify = says_contradicts

    result = asyncio.run(contradiction_mod.review_new_fact(
        "new-1", "The user eats fish now", "User", USER
    ))
    check("a revision was recorded", result is not None)
    with SessionLocal() as db:
        old = db.get(SemanticFact, "old-1")
        new = db.get(SemanticFact, "new-1")
        check("old fact marked superseded", old.status == "superseded")
        check("old fact still exists (not deleted)", old.fact == "The user is vegetarian")
        check("supersede time recorded", old.superseded_at is not None)
        check("new fact links back to it", new.supersedes_id == "old-1")
        check("new fact stays active", new.status == "active")
        check("revision awaits confirmation", not new.revision_ack)

    # ------------------------------------------------------------------
    print("\n2. A superseded belief is gone from every path that feeds the agent")
    check("get_semantic excludes it",
          all(m["fact"] != "The user is vegetarian" for m in MemoryStore.get_semantic(USER)))
    scored = resurfacing_mod._score_candidates("", datetime.utcnow(), USER)
    check("resurfacing will not nudge with it",
          all(c["fact"] != "The user is vegetarian" for c in scored))
    check("resurfacing still considers the current belief",
          any(c["fact"] == "The user eats fish now" for c in scored))
    facts = client.get("/memory/facts").json()
    check("dashboard listing excludes it",
          all(f["fact"] != "The user is vegetarian" for f in facts))
    check("dashboard listing keeps the current belief",
          any(f["fact"] == "The user eats fish now" for f in facts))
    check("graph excludes it",
          all(n["label"] != "The user is vegetarian"
              for n in client.get("/memory/graph").json()["nodes"]))
    stats = client.get("/memory/stats").json()
    check("stats count only current beliefs", stats["semantic_count"] == 1)
    check("stats report the revision separately", stats["revised_count"] == 1)

    # ------------------------------------------------------------------
    print("\n3. History is still readable on request")
    full = client.get("/memory/facts?include_superseded=true").json()
    check("explicit opt-in returns both versions", len(full) == 2)
    hist = client.get("/memory/facts/old-1/history").json()
    check("history returns the chain oldest-first",
          [h["fact"] for h in hist] == ["The user is vegetarian", "The user eats fish now"])
    check("history is identical from either end",
          [h["fact"] for h in client.get("/memory/facts/new-1/history").json()]
          == [h["fact"] for h in hist])

    pending = client.get("/memory/revisions").json()
    check("the change is queued for review", len(pending) == 1)
    check("review shows what it replaced",
          pending[0]["previous"]["fact"] == "The user is vegetarian")
    check("review shows the new belief",
          pending[0]["current"]["fact"] == "The user eats fish now")

    # ------------------------------------------------------------------
    print("\n4. keep_new confirms the change and clears the review")
    r = client.post("/memory/facts/new-1/resolve", json={"choice": "keep_new"})
    check("200 OK", r.status_code == 200)
    check("review queue is empty", client.get("/memory/revisions").json() == [])
    with SessionLocal() as db:
        check("old stays superseded", db.get(SemanticFact, "old-1").status == "superseded")

    # ------------------------------------------------------------------
    print("\n5. keep_old rolls the belief back when Ember got it backwards")
    add_fact(SessionLocal, "old-2", "The user lives in Delhi", status="superseded")
    add_fact(SessionLocal, "new-2", "The user lives in Berlin", supersedes="old-2")
    r = client.post("/memory/facts/new-2/resolve", json={"choice": "keep_old"})
    check("200 OK", r.status_code == 200)
    with SessionLocal() as db:
        check("the older belief is active again", db.get(SemanticFact, "old-2").status == "active")
        check("the wrong one is now superseded", db.get(SemanticFact, "new-2").status == "superseded")
    live = [f["fact"] for f in client.get("/memory/facts").json()]
    check("retrieval reflects the rollback",
          "The user lives in Delhi" in live and "The user lives in Berlin" not in live)
    check("rollback does not loop the history walk",
          len(client.get("/memory/facts/old-2/history").json()) == 2)
    check("review queue stays empty", client.get("/memory/revisions").json() == [])

    # ------------------------------------------------------------------
    print("\n6. both keeps the two versions live")
    add_fact(SessionLocal, "old-3", "The user drinks coffee", status="superseded")
    add_fact(SessionLocal, "new-3", "The user drinks tea", supersedes="old-3")
    check("200 OK", client.post("/memory/facts/new-3/resolve",
                                json={"choice": "both"}).status_code == 200)
    live = [f["fact"] for f in client.get("/memory/facts").json()]
    check("both beliefs retrievable",
          "The user drinks coffee" in live and "The user drinks tea" in live)

    # ------------------------------------------------------------------
    print("\n7. A classifier outage leaves memory exactly as it was")
    add_fact(SessionLocal, "old-4", "The user works at Acme")
    add_fact(SessionLocal, "new-4", "The user works at Globex")
    contradiction_mod.MemoryStore.search_memories = staticmethod(
        lambda query, user_id, top_k=5: [
            {"memory_id": "old-4", "memory_type": "semantic", "similarity": 0.9}
        ]
    )

    async def blows_up(old, new):
        raise RuntimeError("NIM model unavailable")
    original_classifier = contradiction_mod._classifier
    contradiction_mod._classifier = blows_up  # any failure inside _classify

    check("a failing classifier reports 'unrelated'",
          asyncio.run(real_classify("a", "b")) == "unrelated")
    contradiction_mod._classifier = original_classifier

    async def says_unrelated(old, new):
        return "unrelated"
    contradiction_mod._classify = says_unrelated
    check("nothing is superseded when relations are unclear",
          asyncio.run(contradiction_mod.review_new_fact(
              "new-4", "The user works at Globex", "User", USER)) is None)
    with SessionLocal() as db:
        check("both facts remain active", db.get(SemanticFact, "old-4").status == "active")

    # ------------------------------------------------------------------
    print("\n8. Only same-subject beliefs are compared")
    add_fact(SessionLocal, "proj-1", "The project uses Postgres", entity="Project")
    add_fact(SessionLocal, "user-1", "The user uses Postgres", entity="User")
    contradiction_mod.MemoryStore.search_memories = staticmethod(
        lambda query, user_id, top_k=5: [
            {"memory_id": "proj-1", "memory_type": "semantic", "similarity": 0.95}
        ]
    )
    contradiction_mod._classify = says_contradicts
    check("a fact about the project can't supersede one about the user",
          asyncio.run(contradiction_mod.review_new_fact(
              "user-1", "The user uses Postgres", "User", USER)) is None)

    # ------------------------------------------------------------------
    print("\n9. Another user's memories are untouchable")
    add_fact(SessionLocal, "other-1", "Not yours", user="someone-else")
    check("resolve 404s", client.post("/memory/facts/other-1/resolve",
                                     json={"choice": "keep_new"}).status_code == 404)
    check("history 404s", client.get("/memory/facts/other-1/history").status_code == 404)
    check("bad choice rejected", client.post("/memory/facts/new-3/resolve",
                                            json={"choice": "nonsense"}).status_code == 400)

    # ------------------------------------------------------------------
    print("\n10. A user's own correction is versioned, not an overwrite")
    # Embedding would call out to NIM; the belief bookkeeping is what matters here.
    memory_mod.MemoryStore.embed_and_store = staticmethod(lambda *a, **k: None)
    add_fact(SessionLocal, "edit-1", "The user's dog is called Rex")
    with SessionLocal() as db:
        f = db.get(SemanticFact, "edit-1")
        f.pinned = True
        f.origin_session_id = "thread-xyz"
        db.commit()

    new_id = MemoryStore.correct_memory("edit-1", "The user's dog is called Max", USER)
    check("a new id is returned", bool(new_id) and new_id != "edit-1")
    with SessionLocal() as db:
        old_row = db.get(SemanticFact, "edit-1")
        new_row = db.get(SemanticFact, new_id)
        check("the original text survives", old_row.fact == "The user's dog is called Rex")
        check("the original is superseded", old_row.status == "superseded")
        check("the correction is active", new_row.status == "active")
        check("the correction links back", new_row.supersedes_id == "edit-1")
        check("pinned state carries over", bool(new_row.pinned))
        check("provenance carries over", new_row.origin_session_id == "thread-xyz")
        check("confidence marked user-corrected", new_row.confidence == 0.9)

    live = [f["fact"] for f in client.get("/memory/facts").json()]
    check("only the corrected version is live",
          "The user's dog is called Max" in live and "The user's dog is called Rex" not in live)
    check("the edit shows up as a timeline",
          [h["fact"] for h in client.get(f"/memory/facts/{new_id}/history").json()]
          == ["The user's dog is called Rex", "The user's dog is called Max"])
    check("the user is not asked to confirm their own edit",
          all(r["current"]["id"] != new_id for r in client.get("/memory/revisions").json()))

    check("a superseded version can't be corrected — that would fork the timeline",
          client.post("/memory/edit-1/correct", json={"correction": "x"}).status_code == 404)
    r = client.post(f"/memory/{new_id}/correct", json={"correction": "The dog is called Maxwell"})
    check("the route hands back the new id",
          r.status_code == 200 and r.json()["id"] not in {new_id, "edit-1"})
    check("corrections chain into one timeline",
          [h["fact"] for h in client.get(f"/memory/facts/edit-1/history").json()] == [
              "The user's dog is called Rex",
              "The user's dog is called Max",
              "The dog is called Maxwell",
          ])
    check("correcting a missing memory 404s",
          client.post("/memory/no-such-id/correct", json={"correction": "x"}).status_code == 404)
    check("another user's memory can't be corrected",
          MemoryStore.correct_memory("other-1", "hijacked", USER) is None)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All belief revision checks passed.")


if __name__ == "__main__":
    main_test()
