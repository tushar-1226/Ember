"""
Tests for memory expiry (agent/expiry.py).

An expired memory must be gone everywhere: the fact, the versions it
replaced, its embedding, resurfacing nudges about it and any weekly
reflection that could have summarised it, and nothing may use it in the
minutes between its expiry and the sweep. Equally, nothing must expire that
the user didn't ask for: a chat expiry needs the message to ask to forget,
a tool's expiry only touches what it stored, and a category rule never
overrides the user's own choice or a pin.

Runs against SQLite. No Postgres, no pgvector, no LLM calls.
"""
import asyncio
import json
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
    Base, ChatMessage, ChatSession, Decision, OpenLoop, PrivacySettings, ProceduralWorkflow, Resurfacing,
    SemanticFact, WeeklyReflection, CalendarEvent, CalendarFeed, Project, UploadedFile, AmbientEvent,
    active_facts_clause,
)
import main
import agent.brief as brief
import agent.cleanup as cleanup
import agent.decisions as decisions
import agent.expiry as expiry
import agent.extractor as extractor
import agent.memory as memory
import agent.models as models
import agent.open_loops as loops
import agent.people as people
import agent.privacy as privacy
import agent.resurfacing as resurfacing
from agent.auth import get_current_user
from agent.memory import MemoryStore

USER = "expiry-user"
OTHER = "other-user"
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    # Everything but the two pgvector tables, which SQLite can't create;
    # plain stand-ins below are enough for the deletes under test.
    Base.metadata.create_all(bind=engine, tables=[
        t for name, t in Base.metadata.tables.items() if name not in ("memory_embeddings", "document_chunks")
    ])
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE memory_embeddings (id TEXT PRIMARY KEY, user_id TEXT, memory_type TEXT, "
            "memory_id TEXT, content TEXT, embedding TEXT, created_at TIMESTAMP)"
        ))
        conn.execute(text("CREATE TABLE document_chunks (id TEXT PRIMARY KEY, created_at TIMESTAMP)"))
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, memory, privacy, people, decisions, resurfacing, brief, loops, cleanup):
        mod.SessionLocal = SessionLocal
    return SessionLocal, engine


def now():
    return datetime.utcnow()


def fact(db, id, text_, user=USER, category="misc", age_days=3, status="active", **kw):
    t = now() - timedelta(days=age_days)
    kw.setdefault("timestamp", t)
    db.add(SemanticFact(id=id, user_id=user, fact=text_, category=category, entity="User", entity_type="user",
                        confidence=1.0, strength=1.0, created_at=t, last_accessed=t, status=status, **kw))


def embedding(engine, memory_id, user=USER, kind="semantic", age_days=0):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO memory_embeddings (id, user_id, memory_type, memory_id, content, created_at) "
                          "VALUES (:i, :u, :k, :m, 'x', :c)"),
                     {"i": "emb-" + memory_id, "u": user, "k": kind, "m": memory_id,
                      "c": now() - timedelta(days=age_days)})


def embeddings_left(engine):
    with engine.begin() as conn:
        return {r[0] for r in conn.execute(text("SELECT memory_id FROM memory_embeddings"))}


def fact_ids(SessionLocal, user=USER):
    with SessionLocal() as db:
        return {f.id for f in db.query(SemanticFact).filter(SemanticFact.user_id == user).all()}


def get(SessionLocal, id):
    with SessionLocal() as db:
        f = db.query(SemanticFact).filter(SemanticFact.id == id).first()
        if f:
            db.expunge(f)
        return f


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply

    async def ainvoke(self, messages):
        return type("R", (), {"content": json.dumps(self.reply)})()


def test_parsing():
    print("\nParsing")
    t = datetime(2026, 12, 25, 10, 0)
    check("'30 days'", expiry.parse_expiry("30 days", t) == t + timedelta(days=30))
    check("'in a month' is a calendar month", expiry.parse_expiry("in a month", t) == datetime(2027, 1, 25, 10, 0))
    check("'after 2 weeks'", expiry.parse_expiry("after 2 weeks", t) == t + timedelta(weeks=2))
    check("'ek hafte baad' (Hinglish)", expiry.parse_expiry("ek hafte baad", t) == t + timedelta(weeks=1))
    check("'3 mahine ke baad'", expiry.parse_expiry("3 mahine ke baad", t) == datetime(2027, 3, 25, 10, 0))
    check("'a couple of weeks'", expiry.parse_expiry("a couple of weeks", t) == t + timedelta(weeks=2))
    check("'1 year'", expiry.parse_expiry("1 year", t) == datetime(2027, 12, 25, 10, 0))
    check("31 January + 1 month clamps to the month's end",
          expiry.parse_span("1 month", datetime(2027, 1, 31)) == datetime(2027, 2, 28))
    check("ISO date", expiry.parse_expiry("2027-03-31", t) == datetime(2027, 3, 31))
    check("ISO with offset becomes naive UTC",
          expiry.parse_expiry("2027-03-31T05:30:00+05:30", t) == datetime(2027, 3, 31, 0, 0))
    check("a date in words ('31 March')", expiry.parse_expiry("31 March", t) == datetime(2027, 3, 31, 23, 59))
    check("nonsense is None", expiry.parse_expiry("whenever", t) is None)
    check("zero is None", expiry.parse_expiry("0 days", t) is None)
    check("empty is None", expiry.parse_expiry("  ", t) is None)

    print("\nChat expiry needs the message to ask")
    msg = "My new gate code is 4471, forget it after a month"
    check("forget intent + hint resolves", expiry.resolve_forget_after("after a month", msg, t) == datetime(2027, 1, 25, 10, 0))
    check("Hinglish intent ('bhool jaana')",
          expiry.resolve_forget_after("ek hafte baad", "ye ek hafte baad bhool jaana", t) == t + timedelta(weeks=1))
    check("'yaad mat rakhna' counts as intent",
          expiry.resolve_forget_after("2 din", "2 din se zyada yaad mat rakhna", t) == t + timedelta(days=2))
    check("no intent in the message: no expiry, whatever the model said",
          expiry.resolve_forget_after("Friday", "The offer is valid until Friday", t) is None)
    check("an unresolvable hint: no expiry", expiry.resolve_forget_after("after the exam", "forget it after the exam", t) is None)
    check("a past date: no expiry", expiry.resolve_forget_after("2020-01-01", "forget this on 2020-01-01", t) is None)
    check("empty hint: no expiry", expiry.resolve_forget_after("", msg, t) is None)

    print("\nRetention rules are cleaned")
    rules = expiry.clean_retention({" Health ": "90", "work": 0, "x" * 80: 5, "fin": 99999, "ok": "a", "Health": 7})
    check("keys lowercased, trimmed, first wins; bad days dropped", rules == {"health": 90, "x" * 40: 5})
    check("not a dict gives nothing", expiry.clean_retention(["health"]) == {})


def test_store_and_read(SessionLocal, engine):
    print("\nStoring and reading")
    stub_embed = lambda memory_id, memory_type, content, user_id=None: embedding(engine, memory_id, user_id)
    MemoryStore.embed_and_store = staticmethod(stub_embed)

    soon = now() + timedelta(days=7)
    fid = MemoryStore.add_semantic("Gate code is 4471", "home", "User", USER, expires_at=soon, expiry_source="chat")
    f = get(SessionLocal, fid)
    check("a new fact keeps the expiry it was given", f.expires_at == soon and f.expiry_source == "chat")

    sooner = now() + timedelta(days=2)
    again = MemoryStore.add_semantic("Gate code is 4471", "home", "User", USER, expires_at=sooner, expiry_source="chat")
    check("a duplicate returns None", again is None)
    check("asked again to forget sooner: the sooner date wins", get(SessionLocal, fid).expires_at == sooner)
    MemoryStore.add_semantic("Gate code is 4471", "home", "User", USER, expires_at=now() + timedelta(days=30), expiry_source="chat")
    check("a later date doesn't push it back", get(SessionLocal, fid).expires_at == sooner)

    with SessionLocal() as db:
        db.add(PrivacySettings(user_id=USER, category_retention=json.dumps({"health": 30})))
        db.commit()
    hid = MemoryStore.add_semantic("User has a knee injury", "Health", "User", USER)
    h = get(SessionLocal, hid)
    check("a new fact in a category with a rule gets the policy expiry",
          h.expiry_source == "policy" and abs((h.expires_at - (now() + timedelta(days=30))).total_seconds()) < 5)
    oid = MemoryStore.add_semantic("User likes tea", "preference", "User", USER)
    check("other categories get none", get(SessionLocal, oid).expires_at is None)

    with SessionLocal() as db:
        fact(db, "gone", "Expired a minute ago", expires_at=now() - timedelta(minutes=1), expiry_source="user")
        db.commit()
        active = {f.id for f in db.query(SemanticFact).filter(active_facts_clause()).all()}
    check("an expired fact is not active, even before the sweep", "gone" not in active and fid in active)
    check("get_semantic leaves it out", "gone" not in {m["id"] for m in MemoryStore.get_semantic(USER)})
    row = next(m for m in MemoryStore.get_semantic(USER) if m["id"] == fid)
    check("get_semantic reports expiry fields",
          row["expires_at"] == sooner.isoformat() and row["expiry_source"] == "chat" and row["no_resurface"] is False)
    with SessionLocal() as db:
        excluded = {r[0] for r in db.execute(memory._excluded_fact_ids(db, USER))}
    check("vector search excludes it too", "gone" in excluded and fid not in excluded)

    with SessionLocal() as db:
        fact(db, "kept-expiry", "Moving to Pune in March", expires_at=now() + timedelta(days=60), expiry_source="user",
             no_resurface=True)
        db.commit()
    revised = MemoryStore.correct_memory("kept-expiry", "Moving to Pune in April", USER)
    r = get(SessionLocal, revised)
    check("a correction keeps the expiry and the no-resurface choice",
          r.expiry_source == "user" and r.expires_at == get(SessionLocal, "kept-expiry").expires_at and r.no_resurface)


def test_set_and_clear(SessionLocal):
    print("\nSetting and clearing")
    with SessionLocal() as db:
        fact(db, "s1", "User's locker number is 12")
        fact(db, "s-old", "Old version", status="superseded")
        fact(db, "s-theirs", "Someone else's", user=OTHER)
        fact(db, "s-health", "User sees a physio", category="health", age_days=1)
        db.commit()
    when = now() + timedelta(days=10)
    out = expiry.set_expiry(USER, "s1", when, "user")
    check("set on a current fact", out and out["expires_at"] == when.isoformat() and out["expiry_source"] == "user")
    check("not on a superseded version", expiry.set_expiry(USER, "s-old", when) is None)
    check("not on another user's fact", expiry.set_expiry(USER, "s-theirs", when) is None)
    check("not on a missing fact", expiry.set_expiry(USER, "nope", when) is None)

    out = expiry.set_expiry(USER, "s1", None, "user")
    check("cleared by the user: no date, and the choice is remembered", out["expires_at"] is None and out["expiry_source"] == "user")

    expiry.refresh_policy(USER)
    h = get(SessionLocal, "s-health")
    check("refresh_policy applies the rule to existing facts", h.expiry_source == "policy" and h.expires_at)
    expiry.set_expiry(USER, "s-health", None, "user")
    expiry.refresh_policy(USER)
    check("a rule never re-adds an expiry the user cleared", get(SessionLocal, "s-health").expires_at is None)
    expiry.set_expiry(USER, "s-health", None, "mcp")
    check("cleared by a tool: handed back to the policy", get(SessionLocal, "s-health").expiry_source == "policy")

    out = expiry.set_no_resurface(USER, "s1", True)
    check("no_resurface can be set", out["no_resurface"] is True and get(SessionLocal, "s1").no_resurface)
    check("no_resurface not on another user's fact", expiry.set_no_resurface(USER, "s-theirs", True) is None)

    with SessionLocal() as db:
        fact(db, "e1", "Soon", expires_at=now() + timedelta(days=3), expiry_source="user")
        fact(db, "e2", "Later", expires_at=now() + timedelta(days=50), expiry_source="user")
        fact(db, "e3", "Theirs", user=OTHER, expires_at=now() + timedelta(days=1), expiry_source="user")
        db.commit()
    soon = expiry.expiring(USER, 30)
    ids = [e["id"] for e in soon]
    check("expiring lists only this user's, within the window, soonest first",
          "e1" in ids and "e2" not in ids and "e3" not in ids and ids == sorted(ids, key=lambda i: next(
              e["expires_at"] for e in soon if e["id"] == i)))


def test_policy(SessionLocal):
    print("\nCategory retention")
    U = "policy-user"
    with SessionLocal() as db:
        fact(db, "p-old", "Old health note", user=U, category="health", age_days=100)
        fact(db, "p-new", "New health note", user=U, category="Health", age_days=2)
        fact(db, "p-pin", "Pinned health note", user=U, category="health", age_days=100, pinned=True)
        fact(db, "p-user", "User-dated health note", user=U, category="health", age_days=100,
             expires_at=now() + timedelta(days=400), expiry_source="user")
        fact(db, "p-work", "Work note", user=U, category="work", age_days=100)
        db.commit()

    preview = expiry.retention_preview(U, "health", 30)
    check("preview counts what the rule covers (not pinned, not user-dated)", preview["covered"] == 2)
    check("preview counts what is already overdue", preview["overdue"] == 1 and preview["grace_hours"] == 24)

    privacy.save_settings(U, category_retention={"Health": 30})
    check("the rule is saved, normalised", privacy.get_settings(U)["category_retention"] == {"health": 30})
    old, new = get(SessionLocal, "p-old"), get(SessionLocal, "p-new")
    check("an overdue fact gets the 24-hour grace, not an instant delete",
          old.expiry_source == "policy" and abs((old.expires_at - (now() + timedelta(hours=24))).total_seconds()) < 5)
    check("a recent fact expires 30 days after it was learned",
          abs((new.expires_at - (new.created_at + timedelta(days=30))).total_seconds()) < 1)
    check("pinned facts are exempt", get(SessionLocal, "p-pin").expires_at is None)
    check("a user's own date is kept", get(SessionLocal, "p-user").expiry_source == "user")
    check("other categories are untouched", get(SessionLocal, "p-work").expires_at is None)

    first = get(SessionLocal, "p-old").expires_at
    privacy.save_settings(U, category_retention={"health": 30})
    check("saving the same rule again doesn't push the date back", get(SessionLocal, "p-old").expires_at == first)

    client = TestClient(main.app)
    main.app.dependency_overrides[get_current_user] = lambda: U
    client.post("/memory/facts/p-new/pin", json={"pinned": True})
    check("pinning clears a policy expiry", get(SessionLocal, "p-new").expires_at is None)
    client.post("/memory/facts/p-new/pin", json={"pinned": False})
    check("unpinning brings it back", get(SessionLocal, "p-new").expiry_source == "policy")

    privacy.save_settings(U, category_retention={})
    check("removing the rule clears the dates it set",
          get(SessionLocal, "p-old").expires_at is None and get(SessionLocal, "p-new").expires_at is None)
    check("but not the user's own", get(SessionLocal, "p-user").expires_at is not None)


def test_sweep(SessionLocal, engine):
    print("\nThe sweep")
    t = now()
    with SessionLocal() as db:
        # v1 <- v2 <- v3 (current, expired). v0 is a "both are true" belief v1 links to.
        fact(db, "v0", "Both-true belief", age_days=20)
        fact(db, "v1", "Lives in Delhi", status="superseded", supersedes_id="v0", age_days=10)
        fact(db, "v2", "Lives in Noida", status="superseded", supersedes_id="v1", age_days=6)
        fact(db, "v3", "Lives in Gurgaon", supersedes_id="v2", age_days=2, timestamp=t - timedelta(days=1),
             expires_at=t - timedelta(minutes=5), expiry_source="user")
        fact(db, "lone", "Superseded but expired on its own", status="superseded", age_days=40,
             expires_at=t - timedelta(minutes=1), expiry_source="policy")
        fact(db, "lone-next", "The newer version of lone", supersedes_id="lone", age_days=1)
        fact(db, "future", "Not yet", expires_at=t + timedelta(days=1), expiry_source="user")
        fact(db, "plain", "No expiry at all", age_days=30)
        fact(db, "theirs", "Other user's, expired", user=OTHER, expires_at=t - timedelta(minutes=1), expiry_source="user")
        db.add(Resurfacing(id="r1", user_id=USER, memory_id="v3", memory_type="semantic", message="Remember Gurgaon?"))
        db.add(Resurfacing(id="r2", user_id=USER, memory_id="plain", memory_type="semantic", message="Remember?"))
        db.add(Decision(id="d1", user_id=USER, title="Move", memory_fact_ids=["v3", "plain"], status="open"))
        # Reflections: one whose week saw v3, one long before any of the chain.
        db.add(WeeklyReflection(id="w-hit", user_id=USER, week_start=t - timedelta(days=7), week_end=t, summary="Moved to Gurgaon",
                                created_at=t - timedelta(hours=1)))
        db.add(WeeklyReflection(id="w-old", user_id=USER, week_start=t - timedelta(days=90), week_end=t - timedelta(days=83),
                                summary="Old week", created_at=t - timedelta(days=83)))
        db.commit()
    for mid in ("v0", "v1", "v2", "v3", "lone", "lone-next", "future", "plain"):
        embedding(engine, mid)
    embedding(engine, "theirs", OTHER)

    count = expiry.sweep()
    left = fact_ids(SessionLocal)
    check("the expired fact and every version it replaced are gone", not ({"v1", "v2", "v3"} & left))
    check("the walk stops at a belief that is active again", "v0" in left)
    check("a superseded version with its own expiry goes alone", "lone" not in left and "lone-next" in left)
    check("the newer version no longer points at a deleted one", get(SessionLocal, "lone-next").supersedes_id is None)
    check("unexpired facts stay", {"future", "plain"} <= left)
    check("another user's expired fact goes too (the sweep is for everyone)", "theirs" not in fact_ids(SessionLocal, OTHER))
    check("an expired fact from earlier in this run went too", "gone" not in left)
    check("count covers every deleted row", count == 6)
    emb = embeddings_left(engine)
    check("their embeddings are gone", not ({"v1", "v2", "v3", "lone", "theirs"} & emb))
    check("other embeddings stay", {"v0", "lone-next", "future", "plain"} <= emb)
    with SessionLocal() as db:
        nudges = {r.id for r in db.query(Resurfacing).all()}
        d = db.query(Decision).filter(Decision.id == "d1").first()
        refl = {r.id for r in db.query(WeeklyReflection).all()}
    check("a resurfacing nudge about it is gone, others stay", nudges == {"r2"})
    check("the decision no longer links to it", d.memory_fact_ids == ["plain"])
    check("a reflection that could have summarised it is gone", "w-hit" not in refl)
    check("a reflection from before it existed stays", "w-old" in refl)
    check("a second sweep finds nothing", expiry.sweep() == 0)


def test_no_resurface(SessionLocal):
    print("\nNever resurface")
    U = "quiet-user"
    t = now()
    with SessionLocal() as db:
        for i, quiet in enumerate((True, False)):
            fact(db, f"q{i}", f"User's grandmother passed away {i}", user=U, category="family", age_days=21,
                 no_resurface=quiet, durability="transient", valid_until=t + timedelta(days=2))
        db.commit()
    ids = {c["memory_id"] for c in resurfacing._score_candidates("", t, U)}
    check("resurfacing skips it", "q0" not in ids and "q1" in ids)
    b = brief.build_brief(U, t)
    soon = {i["id"] for i in b["ending_soon"]}
    check("the daily brief's ending-soon list skips it", "q0" not in soon and "q1" in soon)


def test_endpoints(SessionLocal, engine):
    print("\nEndpoints")
    U = "api-user"
    with SessionLocal() as db:
        fact(db, "a1", "User's flight is on Friday", user=U)
        fact(db, "a2", "Someone else's", user=OTHER)
        fact(db, "a3", "To delete", user=U)
        db.add(Resurfacing(id="ra3", user_id=U, memory_id="a3", memory_type="semantic", message="Remember?"))
        db.commit()
    embedding(engine, "a3", U)
    client = TestClient(main.app)
    main.app.dependency_overrides[get_current_user] = lambda: U

    r = client.put("/memory/facts/a1/expiry", json={"expires_at": "30 days"})
    check("PUT expiry with a span", r.status_code == 200 and r.json()["expiry_source"] == "user")
    future = (now() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    r = client.put("/memory/facts/a1/expiry", json={"expires_at": future})
    check("PUT expiry with an ISO timestamp", r.status_code == 200 and r.json()["expires_at"].startswith(future[:16]))
    check("a past date is refused", client.put("/memory/facts/a1/expiry", json={"expires_at": "2020-01-01"}).status_code == 400)
    check("nonsense is refused", client.put("/memory/facts/a1/expiry", json={"expires_at": "someday"}).status_code == 400)
    check("too far ahead is refused", client.put("/memory/facts/a1/expiry", json={"expires_at": "2090-01-01"}).status_code == 400)
    check("another user's fact is 404", client.put("/memory/facts/a2/expiry", json={"expires_at": "30 days"}).status_code == 404)
    listed = client.get("/memory/expiring?days=30").json()
    check("GET expiring lists it", [e["id"] for e in listed] == ["a1"])
    facts = {f["id"]: f for f in client.get("/memory/facts").json()}
    check("GET facts carries expiry fields", facts["a1"]["expires_at"] and "no_resurface" in facts["a1"])
    r = client.put("/memory/facts/a1/expiry", json={"expires_at": None})
    check("null clears it", r.status_code == 200 and r.json()["expires_at"] is None)

    r = client.put("/memory/facts/a1/resurface", json={"no_resurface": True})
    check("PUT resurface", r.status_code == 200 and r.json()["no_resurface"] is True)
    check("PUT resurface on another user's fact is 404",
          client.put("/memory/facts/a2/resurface", json={"no_resurface": True}).status_code == 404)

    r = client.put("/privacy/settings", json={"category_retention": {"Travel": 14}})
    check("privacy settings save retention", r.status_code == 200 and r.json()["category_retention"] == {"travel": 14})
    check("privacy summary still loads", client.get("/privacy").status_code == 200)
    r = client.get("/privacy/retention-preview?category=misc&days=1")
    # a1's expiry was cleared by the user above, so a rule leaves it alone.
    check("retention preview skips what the user decided", r.status_code == 200 and r.json()["covered"] == 1 and r.json()["overdue"] == 1)
    check("retention preview validates days", client.get("/privacy/retention-preview?category=misc&days=0").status_code == 400)

    r = client.delete("/memory/facts/a3")
    with SessionLocal() as db:
        nudge = db.query(Resurfacing).filter(Resurfacing.id == "ra3").first()
    check("deleting a memory also removes its nudge and embedding",
          r.status_code == 200 and nudge is None and "a3" not in embeddings_left(engine))
    check("deleting another user's memory is 404", client.delete("/memory/facts/a2").status_code == 404)
    main.app.dependency_overrides.clear()


def test_extractor_and_mcp(SessionLocal, engine):
    print("\nChat and MCP")
    U = "chat-user"

    async def none(*a, **k):
        return []
    loops.detect_closure = none
    import agent.contradiction as contradiction
    contradiction.review_new_facts = none
    MemoryStore.add_procedural = staticmethod(lambda *a, **k: None)

    reply = {"semantic_facts": [
        {"fact": "User's hotel room is 512", "category": "travel", "entity": "User", "entity_type": "user",
         "durability": "transient", "valid_until_hint": "", "forget_after_hint": "in a week"},
    ], "procedural_workflows": [], "commitments": [], "user_profile": {}}
    models.background_llm = lambda temperature=0.0: FakeLLM(reply)
    stored = asyncio.run(extractor.extract_memories_background(
        "My hotel room is 512, forget it in a week", U, update_profile=False, raise_errors=True))
    f = get(SessionLocal, stored["facts"][0]["id"])
    check("a chat request to forget sets a chat expiry",
          f.expiry_source == "chat" and abs((f.expires_at - (now() + timedelta(weeks=1))).total_seconds()) < 10)

    reply["semantic_facts"][0].update(fact="User's locker is 7", forget_after_hint="Friday")
    stored = asyncio.run(extractor.extract_memories_background(
        "My locker is 7 and the gym deal is valid until Friday", U, update_profile=False, raise_errors=True))
    check("a hint without a request to forget is ignored", get(SessionLocal, stored["facts"][0]["id"]).expires_at is None)

    from agent import mcp_server
    caller = mcp_server.Caller(U, "mcp", "Cursor")
    import agent.ratelimit as ratelimit
    ratelimit.hit = lambda key, window: 1

    async def fake_extract(text_, user_id, **kw):
        new = MemoryStore.add_semantic("User prefers aisle seats", "travel", "User", user_id)
        return {"facts": [
            {"id": new, "fact": "User prefers aisle seats", "entity": "User", "new": True},
            {"id": None, "fact": "User's locker is 7", "entity": "User", "new": False},
        ], "commitments": [], "workflows": [], "closed": [], "paused": False}
    extractor.extract_memories_background = fake_extract

    out = asyncio.run(mcp_server._remember(caller, {"text": "aisle seats", "expires": "3 months"}))
    new = out["stored"][0]
    check("MCP remember with expires dates what it newly stored",
          new.get("expires_at") and get(SessionLocal, new["id"]).expiry_source == "mcp")
    locker = next(m for m in MemoryStore.get_semantic(U) if m["fact"] == "User's locker is 7")
    check("but not a fact the user already had", locker["expires_at"] is None)
    for bad, why in (("2020-01-01", "past"), ("soonish", "unreadable"), (42, "not a string")):
        try:
            asyncio.run(mcp_server._remember(caller, {"text": "x", "expires": bad}))
            check(f"MCP refuses a {why} expires", False)
        except mcp_server.ToolError:
            check(f"MCP refuses a {why} expires", True)
    schema = next(t for t in mcp_server.TOOLS if t["name"] == "remember")["inputSchema"]
    check("the remember schema documents expires", "expires" in schema["properties"] and schema["required"] == ["text"])


def test_cleanup_keeps_live_embeddings(SessionLocal, engine):
    print("\nCleanup keeps live embeddings")
    with SessionLocal() as db:
        fact(db, "c-live", "Old but alive", age_days=60, pinned=True)
        db.commit()
    embedding(engine, "c-live", age_days=60)
    embedding(engine, "c-orphan", age_days=60)
    embedding(engine, "c-orphan-new", age_days=1)
    embedding(engine, "c-wf-orphan", kind="procedural", age_days=60)

    async def one_pass():
        task = asyncio.create_task(cleanup.cleanup_background_task())
        await asyncio.sleep(0.3)
        task.cancel()
    asyncio.run(one_pass())
    emb = embeddings_left(engine)
    check("a live fact's old embedding is kept", "c-live" in emb)
    check("an old orphan is deleted", "c-orphan" not in emb and "c-wf-orphan" not in emb)
    check("a fresh orphan is left (it may be mid-write)", "c-orphan-new" in emb)


if __name__ == "__main__":
    SessionLocal, engine = install_db()
    test_parsing()
    test_store_and_read(SessionLocal, engine)
    test_set_and_clear(SessionLocal)
    test_policy(SessionLocal)
    test_sweep(SessionLocal, engine)
    test_no_resurface(SessionLocal)
    test_endpoints(SessionLocal, engine)
    test_extractor_and_mcp(SessionLocal, engine)
    test_cleanup_keeps_live_embeddings(SessionLocal, engine)
    print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'ALL PASSED'}")
    raise SystemExit(1 if FAILURES else 0)
