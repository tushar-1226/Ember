"""
Tests for the hourly cleanup (agent/cleanup.py).

Ember is a long-term memory: chats, projects and workflows must survive any
age, a memory in use must never fade, and a memory that does fade must sit
on the Fading list for FADING_GRACE_DAYS before it is deleted. Orphans
(embeddings, files and chunks whose owner is gone) are removed.

Runs against SQLite. No Postgres, no pgvector, no LLM calls.
"""
import asyncio
import os
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import (
    Base, AmbientEvent, ChatMessage, ChatSession, ProceduralWorkflow, Project, Resurfacing, SemanticFact,
    UploadedFile, WeeklyReflection,
)
import main
import agent.cleanup as cleanup
import agent.memory as memory
from agent.auth import get_current_user
from agent.memory import MemoryStore, FADING_THRESHOLD

U = "cleanup-user"
OTHER = "other-user"
FAILURES = []
NOW = datetime.utcnow()


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        t for name, t in Base.metadata.tables.items() if name not in ("memory_embeddings", "document_chunks")
    ])
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE memory_embeddings (id TEXT PRIMARY KEY, user_id TEXT, memory_type TEXT, "
                          "memory_id TEXT, content TEXT, embedding TEXT, created_at TIMESTAMP)"))
        conn.execute(text("CREATE TABLE document_chunks (id TEXT PRIMARY KEY, user_id TEXT, file_id TEXT, "
                          "session_id TEXT, chunk_index INTEGER, text TEXT, embedding TEXT, created_at TIMESTAMP)"))
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, memory):
        mod.SessionLocal = SessionLocal
    return SessionLocal, engine


def ago(days=0, hours=0):
    return NOW - timedelta(days=days, hours=hours)


def fact(db, id, idle_days, user=U, **kw):
    t = ago(idle_days)
    defaults = dict(timestamp=t, created_at=t, last_accessed=t, strength=1.0, decay_rate=0.05, status="active")
    defaults.update(kw)
    db.add(SemanticFact(id=id, user_id=user, fact=f"fact {id}", category="misc", entity="User", confidence=1.0, **defaults))


def emb(engine, memory_id, kind="semantic", age_days=30):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO memory_embeddings (id, user_id, memory_type, memory_id, content, created_at) "
                          "VALUES (:i, :u, :k, :m, 'x', :c)"),
                     {"i": "e-" + memory_id, "u": U, "k": kind, "m": memory_id, "c": ago(age_days)})


def chunk(engine, id, session_id, age_days):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO document_chunks (id, user_id, file_id, session_id, created_at) "
                          "VALUES (:i, :u, 'f', :s, :c)"), {"i": id, "u": U, "s": session_id, "c": ago(age_days)})


def ids(engine, table, col="id"):
    with engine.begin() as conn:
        return {r[0] for r in conn.execute(text(f"SELECT {col} FROM {table}"))}


def get(SessionLocal, id):
    with SessionLocal() as db:
        f = db.query(SemanticFact).filter(SemanticFact.id == id).first()
        if f:
            db.expunge(f)
        return f


def run():
    SessionLocal, engine = install_db()

    print("\nDecay math")
    f = SemanticFact(timestamp=ago(10), created_at=ago(10), decay_rate=0.05)
    s, prune = cleanup.decay_state(f, NOW)
    check("10 idle days at 0.05/day -> strength 0.5, kept", abs(s - 0.5) < 1e-3 and not prune)
    f = SemanticFact(timestamp=ago(40), created_at=ago(40), last_used_at=ago(1), decay_rate=0.05)
    check("a recent use counts, whatever the age", cleanup.decay_state(f, NOW)[0] > 0.9)
    f = SemanticFact(timestamp=ago(27), created_at=ago(27), decay_rate=0.05)
    check("27 idle days: fading but not yet deleted", cleanup.decay_state(f, NOW) == (0.0, False))
    f = SemanticFact(timestamp=ago(28, 1), created_at=ago(28, 1), decay_rate=0.05)
    check("28 idle days (14 to fade + 14 on the list): deleted", cleanup.decay_state(f, NOW)[1])
    f = SemanticFact(timestamp=ago(28, 1), created_at=ago(28, 1), decay_rate=None)
    check("no decay_rate uses the default", cleanup.decay_state(f, NOW)[1])

    with SessionLocal() as db:
        fact(db, "fresh", 2)
        fact(db, "fading", 20)                                   # strength 0.0, on the Fading list
        fact(db, "used", 60, last_used_at=ago(3))                # old but retrieved 3 days ago
        fact(db, "stale", 30)                                    # past the grace: goes
        fact(db, "stale-v1", 90, status="superseded")            # its history: goes with it
        db.query(SemanticFact).filter(SemanticFact.id == "stale").first()
        fact(db, "pinned", 300, pinned=True, strength=0.7)
        fact(db, "history", 300, status="superseded")            # history of nothing in particular: kept
        fact(db, "theirs-stale", 30, user=OTHER)
        db.add(Resurfacing(id="nudge-stale", user_id=U, memory_id="stale", memory_type="semantic", message="m",
                           created_at=ago(2)))
        db.add(WeeklyReflection(id="refl", user_id=U, week_start=ago(40), week_end=ago(33), summary="s",
                                created_at=ago(33)))
        db.commit()
        db.query(SemanticFact).filter(SemanticFact.id == "stale").update({SemanticFact.supersedes_id: "stale-v1"})
        db.commit()
    for m in ("fresh", "stale", "stale-v1"):
        emb(engine, m)

    # Everything a user keeps: none of it may be touched however old.
    with SessionLocal() as db:
        db.add(Project(id="proj", user_id=U, title="Old project", created_at=ago(200), updated_at=ago(200)))
        db.add(ChatSession(id="chat-old", user_id=U, title="Old chat", created_at=ago(200), updated_at=ago(200)))
        db.add(ChatMessage(id="msg-old", session_id="chat-old", role="user", content="hi", timestamp=ago(200)))
        db.add(ProceduralWorkflow(id="wf-old", user_id=U, name="Deploy", description="d", steps=["a"],
                                  confidence=1.0, timestamp=ago(200), enabled=True))
        db.add(UploadedFile(id="file-kept", user_id=U, session_id="chat-old", filename="a.pdf", uploaded_at=ago(200)))
        db.add(UploadedFile(id="file-orphan", user_id=U, session_id="chat-gone", filename="b.pdf", uploaded_at=ago(3)))
        db.add(UploadedFile(id="file-new", user_id=U, session_id="chat-not-yet", filename="c.pdf", uploaded_at=ago(hours=2)))
        db.add(Resurfacing(id="nudge-20", user_id=U, memory_id="fresh", memory_type="semantic", message="m", created_at=ago(20)))
        db.add(Resurfacing(id="nudge-40", user_id=U, memory_id="fresh", memory_type="semantic", message="m", created_at=ago(40)))
        db.add(AmbientEvent(id="amb-old", timestamp=ago(8)))
        db.add(AmbientEvent(id="amb-new", timestamp=ago(1)))
        db.commit()
    emb(engine, "wf-old", kind="procedural", age_days=200)
    emb(engine, "gone-fact", age_days=30)
    emb(engine, "gone-wf", kind="procedural", age_days=30)
    emb(engine, "gone-new", age_days=1)
    chunk(engine, "chunk-kept", "chat-old", 200)
    chunk(engine, "chunk-orphan", "chat-gone", 3)
    chunk(engine, "chunk-new", "chat-not-yet", 0)

    before = {f: get(SessionLocal, f).last_accessed for f in ("fresh", "fading")}
    result = cleanup.run_once(NOW)
    print("  run:", result)

    print("\nMemories")
    left = ids(engine, "semantic_facts")
    check("a fresh fact stays at near full strength", "fresh" in left and get(SessionLocal, "fresh").strength > 0.85)
    check("a fading fact stays, with strength under the Fading threshold",
          "fading" in left and get(SessionLocal, "fading").strength < FADING_THRESHOLD)
    check("an old fact in use doesn't fade", get(SessionLocal, "used").strength > 0.8)
    check("a fact past the Fading grace is deleted, with the versions it replaced",
          not ({"stale", "stale-v1"} & left))
    check("so is another user's (the sweep is for everyone)", "theirs-stale" not in left)
    check("pinned facts never decay", get(SessionLocal, "pinned").strength == 0.7)
    check("superseded history never decays", "history" in left and get(SessionLocal, "history").strength == 1.0)
    check("cleanup no longer rewrites last_accessed (ranking reads it)",
          all(get(SessionLocal, f).last_accessed == before[f] for f in before))
    check("pruned count", result["pruned"] == 3)
    check("a pruned fact's nudge goes", "nudge-stale" not in ids(engine, "resurfacing_events"))
    check("weekly reflections stay when a fact merely fades", "refl" in ids(engine, "weekly_reflections"))

    print("\nWhat the user keeps")
    check("old projects stay", "proj" in ids(engine, "projects"))
    check("old chats stay", "chat-old" in ids(engine, "chat_sessions"))
    check("old messages stay", "msg-old" in ids(engine, "chat_messages"))
    check("old workflows stay", "wf-old" in ids(engine, "procedural_workflows"))

    print("\nOrphans and short-lived records")
    e = ids(engine, "memory_embeddings", "memory_id")
    check("live embeddings stay, however old", {"fresh", "wf-old"} <= e)
    check("old orphan embeddings go (deleted facts and workflows)", not ({"gone-fact", "gone-wf", "stale", "stale-v1"} & e))
    check("a fresh orphan embedding is left (it may be mid-write)", "gone-new" in e)
    files = ids(engine, "uploaded_files")
    check("files of a saved chat stay", "file-kept" in files)
    check("files of a chat that's gone are deleted after a day", "file-orphan" not in files)
    check("a just-uploaded file waiting for its chat stays", "file-new" in files)
    chunks = ids(engine, "document_chunks")
    check("chunks follow the same rule", chunks == {"chunk-kept", "chunk-new"})
    nudges = ids(engine, "resurfacing_events")
    check("nudges are kept past the 14-day repeat cooldown, dropped after 30", "nudge-20" in nudges and "nudge-40" not in nudges)
    check("ambient events go after 7 days", ids(engine, "ambient_events") == {"amb-new"})

    print("\nRecording use")
    MemoryStore.mark_used(U, ["fading", "theirs-stale", "", None])
    check("mark_used stamps the owner's fact", get(SessionLocal, "fading").last_used_at is not None)
    with SessionLocal() as db:
        fact(db, "theirs", 5, user=OTHER)
        db.commit()
    MemoryStore.mark_used(U, ["theirs"])
    check("but never another user's", get(SessionLocal, "theirs").last_used_at is None)
    cleanup.run_once(datetime.utcnow())
    check("a used fact climbs back off the Fading list", get(SessionLocal, "fading").strength > 0.99)

    from agent import mcp_server
    MemoryStore.search_memories_weighted = staticmethod(lambda q, user_id, top_k=5, **k: [
        {"memory_id": "fresh", "memory_type": "semantic", "content": "x", "confidence": 1.0, "timestamp": None},
        {"memory_id": "wf-old", "memory_type": "procedural", "content": "y", "confidence": 1.0, "timestamp": None},
    ])
    mcp_server._search_memory(mcp_server.Caller(U, "mcp", "Cursor"), {"query": "anything"})
    check("an MCP search counts as use", get(SessionLocal, "fresh").last_used_at is not None)

    print("\nFading list and keep")
    client = TestClient(main.app)
    main.app.dependency_overrides[get_current_user] = lambda: U
    with SessionLocal() as db:
        fact(db, "to-keep", 20)
        db.commit()
    cleanup.run_once(datetime.utcnow())
    fading = {f["id"] for f in client.get("/memory/fading").json()}
    check("a fading fact is on the Fading list", "to-keep" in fading)
    client.post("/memory/facts/to-keep/keep")
    cleanup.run_once(datetime.utcnow())
    check("keep resets its clock for good, not just until the next run", get(SessionLocal, "to-keep").strength > 0.99)
    check("and it leaves the list", "to-keep" not in {f["id"] for f in client.get("/memory/fading").json()})
    main.app.dependency_overrides.clear()

    print("\nThe loop")
    async def one_pass():
        task = asyncio.create_task(cleanup.cleanup_background_task())
        await asyncio.sleep(0.5)
        task.cancel()
    with SessionLocal() as db:
        fact(db, "loop-stale", 40)
        db.commit()
    asyncio.run(one_pass())
    check("the background loop runs a pass", "loop-stale" not in ids(engine, "semantic_facts"))

    print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'ALL PASSED'}")
    raise SystemExit(1 if FAILURES else 0)


if __name__ == "__main__":
    run()
