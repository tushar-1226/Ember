"""
Tests for People and the Privacy Center.

Privacy first: while memory is paused nothing is learned, and nothing that
mentions a blocked topic is stored even when the model returns it anyway.
Forgetting a topic must remove every trace (past versions and embeddings
too) and touch no one else's data. Then People: one person per name whatever
the casing, never the user themself, with relation, birthday, commitments
and last mention worked out correctly. In-memory SQLite, fake model.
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
    Base, ApiKey, ChatMessage, ChatSession, OpenLoop, PrivacySettings, ProceduralWorkflow,
    SemanticFact, UploadedFile, UserConnection, UserProfile, AmbientEvent, WeeklyReflection, Decision, WellbeingCheckin,
    WeeklyReview, CalendarFeed, CalendarEvent, CalendarExport, PasswordReset, Resurfacing, MeetingBrief, Entity, FactEntity, Relation,
)
import main
import agent.brief as brief
import agent.extractor as extractor
import agent.memory as memory
import agent.models as models
import agent.open_loops as loops
import agent.people as people
import agent.privacy as privacy
import agent.decisions as decisions
from agent.auth import get_current_user

USER = "privacy-user"
OTHER = "other-user"
NOW = datetime(2026, 12, 23, 12, 0)
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[t.__table__ for t in (
        ApiKey, ChatMessage, ChatSession, OpenLoop, PrivacySettings, ProceduralWorkflow, SemanticFact,
        UploadedFile, UserConnection, UserProfile, AmbientEvent, WeeklyReflection, Decision, WellbeingCheckin,
        WeeklyReview, CalendarFeed, CalendarEvent, CalendarExport, PasswordReset, Resurfacing, MeetingBrief, Entity, FactEntity, Relation,
    )])
    # pgvector's column type doesn't exist in SQLite; a plain table is enough
    # for the deletes under test.
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE memory_embeddings (id TEXT PRIMARY KEY, user_id TEXT, memory_type TEXT, "
            "memory_id TEXT, content TEXT, embedding TEXT, created_at TIMESTAMP)"
        ))
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, loops, brief, people, privacy, memory, decisions):
        mod.SessionLocal = SessionLocal
    return SessionLocal, engine


def fact(db, id, text, entity="User", entity_type="user", user=USER, learned=None, status="active", **kw):
    db.add(SemanticFact(id=id, user_id=user, fact=text, category="misc", entity=entity, entity_type=entity_type,
                        confidence=1.0, strength=1.0, timestamp=learned or NOW - timedelta(days=3),
                        created_at=learned or NOW - timedelta(days=3), status=status, **kw))


def embedding(engine, memory_id, user=USER):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO memory_embeddings (id, user_id, memory_type, memory_id, content) "
                          "VALUES (:i, :u, 'semantic', :m, 'x')"), {"i": "emb-" + memory_id, "u": user, "m": memory_id})


def embeddings_left(engine):
    with engine.begin() as conn:
        return {r[0] for r in conn.execute(text("SELECT memory_id FROM memory_embeddings"))}


class FakeLLM:
    """Stands in for the background model: returns a canned reply, counts calls."""
    def __init__(self, reply):
        self.reply, self.calls, self.prompts, self.inputs = reply, 0, [], []

    async def ainvoke(self, messages):
        self.calls += 1
        self.prompts.append(messages[0].content)
        self.inputs.append(messages[-1].content)
        return type("R", (), {"content": json.dumps(self.reply)})()


def run():
    SessionLocal, engine = install_db()
    stored = []  # add_semantic calls, captured instead of embedding
    memory.MemoryStore.add_semantic = staticmethod(lambda *a, **k: stored.append((a, k)) or f"f{len(stored)}")
    memory.MemoryStore.add_procedural = staticmethod(lambda *a, **k: None)

    async def no_closure(*a, **k):
        return []
    loops.detect_closure = no_closure
    # Contradiction checks need pgvector; they have their own tests.
    import agent.contradiction as contradiction
    contradiction.review_new_facts = no_closure

    def use_llm(reply):
        fake = FakeLLM(reply)
        models.background_llm = lambda temperature=0.0: fake
        return fake

    extraction = {
        "semantic_facts": [
            {"fact": "User had therapy on Monday", "category": "health", "entity": "User", "entity_type": "user"},
            {"fact": "Riya is the user's sister", "category": "family", "entity": "Riya", "entity_type": "person"},
            {"fact": "User lives in Mexico City", "category": "home", "entity": "User", "entity_type": "USER"},
            {"fact": "Pune office opened", "category": "work", "entity": "Pune", "entity_type": "place"},
        ],
        "procedural_workflows": [],
        "commitments": [{"description": "Book the next therapy session", "due_hint": ""}],
        "user_profile": {},
    }

    print("\n1. The extractor honours privacy settings")
    privacy.save_settings(USER, memory_paused=True)
    fake = use_llm(extraction)
    asyncio.run(extractor.extract_memories_background("I had therapy Monday", USER, "s1"))
    check("paused: the model isn't even asked", fake.calls == 0 and not stored)

    privacy.save_settings(USER, memory_paused=False, blocked_topics=["therapy", "  Therapy ", "my ex"])
    check("topics are trimmed and de-duplicated", privacy.get_settings(USER)["blocked_topics"] == ["therapy", "my ex"])
    fake = use_llm(extraction)
    asyncio.run(extractor.extract_memories_background("I had therapy Monday", USER, "s1"))
    kept = [a[0] for a, k in stored]
    check("the model is told the blocked topics", "therapy; my ex" in fake.prompts[0])
    check("a blocked fact the model returned anyway is dropped", "User had therapy on Monday" not in kept)
    check("other facts are kept", "Riya is the user's sister" in kept and "User lives in Mexico City" in kept)
    with SessionLocal() as db:
        loop_texts = [l.description for l in db.query(OpenLoop).all()]
    check("a blocked commitment is dropped", "Book the next therapy session" not in loop_texts)
    types = {a[0]: k.get("entity_type") for a, k in stored}
    check("entity types are stored, case-insensitively", types["Riya is the user's sister"] == "person"
          and types["User lives in Mexico City"] == "user")
    check("an unknown entity type is stored as unknown", types["Pune office opened"] is None)
    check("'my ex' doesn't match 'Mexico'", not privacy.mentions("User lives in Mexico City", ["my ex"]))
    check("but matches across spacing and case", privacy.mentions("Talked to MY   EX today", ["my ex"]))
    privacy.save_settings(USER, blocked_topics=[])

    print("\n2. Forgetting a topic removes every trace, and only this user's")
    with SessionLocal() as db:
        fact(db, "t-old", "User started therapy in May", status="superseded")
        fact(db, "t-new", "User does therapy weekly", supersedes_id="t-old")
        fact(db, "keep", "User likes chess")
        fact(db, "t-other", "Other user does therapy", user=OTHER)
        db.add(ProceduralWorkflow(id="w1", user_id=USER, name="Before therapy", description="prep", steps=["journal"]))
        db.add(OpenLoop(id="l1", user_id=USER, description="Pay the therapy bill", status="open", stated_at=NOW))
        db.commit()
    for mid in ("t-old", "t-new", "keep", "w1", "t-other"):
        embedding(engine, mid, OTHER if mid == "t-other" else USER)

    main.app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(main.app)
    preview = client.get("/privacy/topic?q=therapy").json()
    check("preview finds past versions too", {f["id"] for f in preview["facts"]} == {"t-old", "t-new"})
    check("preview finds workflows and commitments", len(preview["workflows"]) == 1 and len(preview["commitments"]) == 1)
    r = client.post("/privacy/forget-topic", json={"topic": "therapy"}).json()
    check("forget reports what it deleted", r == {"facts": 2, "workflows": 1, "commitments": 1, "notes": 0})
    with SessionLocal() as db:
        left = {f.id for f in db.query(SemanticFact).all()}
    check("the facts are gone", not ({"t-old", "t-new"} & left) and "keep" in left)
    check("their embeddings are gone", embeddings_left(engine) >= {"keep"} and not ({"t-old", "t-new", "w1"} & embeddings_left(engine)))
    check("another user's matching data is untouched", "t-other" in left and "t-other" in embeddings_left(engine))
    check("an empty topic is refused", client.post("/privacy/forget-topic", json={"topic": " "}).status_code == 400)

    r = client.put("/privacy/settings", json={"memory_paused": True})
    check("settings save over HTTP", r.json()["memory_paused"] is True)
    client.put("/privacy/settings", json={"memory_paused": False})
    s = client.get("/privacy").json()
    check("summary counts this user's facts only", s["counts"]["facts"] == 1 and s["counts"]["past_versions"] == 0)
    check("summary says where data is processed", any(p["what"] == "Replies" for p in s["processing"]))

    print("\n3. People")
    with SessionLocal() as db:
        fact(db, "p1", "Riya is the user's sister", "Riya", "person", learned=NOW - timedelta(days=90))
        fact(db, "p2", "Riya's birthday is on 27th December", "riya", "person", learned=NOW - timedelta(days=80))
        fact(db, "p3", "Arjun is the user's manager", "Arjun", "person", learned=NOW - timedelta(days=2))
        fact(db, "p4", "Mom loves gardening", "Mom", "person", learned=NOW - timedelta(days=100))
        fact(db, "p5", "Mom's birthday is March 3", "Mom", "person", learned=NOW - timedelta(days=100))
        fact(db, "p-old", "Arjun was the user's teammate", "Arjun", "person", status="superseded")
        fact(db, "pune", "Pune is rainy", "Pune", "other")
        fact(db, "self", "User is tall", "User", "person")  # mislabelled self stays out
        fact(db, "p-other", "Riya is someone else's friend", "Riya", "person", user=OTHER)
        db.add(ChatSession(id="c1", user_id=USER, title="t"))
        db.add(ChatSession(id="c2", user_id=OTHER, title="t"))
        db.add(ChatMessage(id="m1", session_id="c1", role="user", content="Called Riya today, she sounds well.",
                           timestamp=NOW - timedelta(days=1)))
        db.add(ChatMessage(id="m2", session_id="c1", role="user", content="Mom_s garden? Riyadh trip planned",
                           timestamp=NOW - timedelta(hours=1)))
        db.add(ChatMessage(id="m3", session_id="c2", role="user", content="Riya!", timestamp=NOW))
        db.add(OpenLoop(id="l2", user_id=USER, description="Buy a gift for Riya", status="open", stated_at=NOW))
        db.commit()

    found = {p["key"]: p for p in people.list_people(USER, NOW)}
    check("one person per name, whatever the casing", set(found) == {"riya", "arjun", "mom"})
    riya = found["riya"]
    check("display name keeps the user's casing", riya["name"] == "Riya")
    check("relation is read from the facts", riya["relation"] == "sister" and found["arjun"]["relation"] == "manager")
    check("past versions don't count", found["arjun"]["fact_count"] == 1)
    check("birthday and days until it", riya["birthday"] and riya["birthday"]["days_until"] == 4)
    check("birthday wraps to next year", found["mom"]["birthday"]["next"] == "2027-03-03")
    check("commitments naming them are linked", [c["id"] for c in riya["open_commitments"]] == ["l2"])
    check("last mention comes from chat, whole words only", riya["last_mentioned"].startswith("2026-12-22"))
    check("not mentioned in months is drifting", found["mom"]["drifting"] and not riya["drifting"])
    check("most recently mentioned first", list(found)[0] in {"arjun", "riya"} and list(found)[-1] == "mom")

    detail = client.get("/people/riya").json()
    check("detail lists facts and a mention snippet", len(detail["facts"]) == 2 and "Called Riya" in detail["mentions"][0]["text"])
    check("someone else's person is not found", client.get("/people/nobody").status_code == 404)

    bdays = brief.build_brief(USER, now=NOW)["birthdays"]
    check("the brief shows birthdays this week", [b["name"] for b in bdays] == ["Riya"] and bdays[0]["days_until"] == 4)

    client.patch("/people/mom", json={"name": "Riya"})
    check("renaming onto a known name merges", people.person_detail(USER, "riya", NOW)["fact_count"] == 4)
    client.patch("/people/riya", json={"name": "Mom"})
    embedding(engine, "p4")
    r = client.delete("/people/mom").json()
    with SessionLocal() as db:
        left = {f.id for f in db.query(SemanticFact).all()}
    check("forgetting a person deletes their facts and embeddings",
          r["deleted"] == 4 and not ({"p1", "p2", "p4", "p5"} & left) and "p4" not in embeddings_left(engine))
    check("and only theirs", "p3" in left and "p-other" in left)

    print("\n4. Labelling older memories")
    with SessionLocal() as db:
        for i, (ent, txt) in enumerate([("Kabir", "Kabir is getting married"), ("Notion", "Uses Notion daily"),
                                        ("user", "User likes tea"), ("kabir", "Kabir lives in Goa")]):
            fact(db, f"u{i}", txt, ent, None)
        db.commit()
    check("unlabelled entities are listed once per name", len(people.unclassified(USER)) == 4)
    fake = use_llm({"labels": {"1": "person", "2": "other", "3": "person"}})
    counts = asyncio.run(people.classify_unclassified(USER))
    asked = fake.inputs[0].splitlines()
    check("self names are labelled without asking", counts["user"] == 1 and not any(l.startswith("3. user") or ". user (" in l for l in asked))
    check("one model call for the lot", fake.calls == 1 and len(asked) == 3)
    with SessionLocal() as db:
        kinds = {f.id: f.entity_type for f in db.query(SemanticFact).filter(SemanticFact.id.like("u%")).all()}
    check("people and things are labelled", kinds["u1"] == "other" and kinds["u2"] == "user")
    check("both spellings of Kabir become one person",
          kinds["u0"] == kinds["u3"] == "person" and people.person_detail(USER, "kabir", NOW)["fact_count"] == 2)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} people/privacy check(s) failed.")
        raise SystemExit(1)
    print("All people and privacy checks passed.")


if __name__ == "__main__":
    run()
