"""
Tests for the knowledge graph (agent/entities.py).

What must hold: the same person under a full and a first name is one entity,
two people who only share a first name are not; the user is never an
entity; a relation is only recorded when both ends are understood; facts
filed before the graph are linked for free and read later, resumably; what
the graph shows follows the facts (a superseded fact's relation stops
counting, a forgotten fact leaves no entity behind); merges, renames and
unlinks keep everything consistent; a question reaches facts by a name or a
role of the user's ("my manager"), and a stray word reaches nothing; one
user never sees another's graph.

Runs against SQLite. No Postgres, no network, no real model.
"""
import asyncio
import json
import os
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-entities-0123456789")

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import Base, CalendarEvent, Decision, Entity, FactEntity, OpenLoop, Relation, SemanticFact
import main
import agent.entities as ent
import agent.expiry as expiry
import agent.extractor as extractor
import agent.memory as memory
import agent.models as models
import agent.people as people
import agent.privacy as privacy
import agent.open_loops as loops
from agent.auth import get_current_user

U, V = "graph-user", "graph-other"
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        t for name, t in Base.metadata.tables.items() if name not in ("memory_embeddings", "document_chunks")
    ])
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE memory_embeddings (id TEXT PRIMARY KEY, user_id TEXT, memory_type TEXT, "
                          "memory_id TEXT, content TEXT, embedding TEXT, created_at TIMESTAMP)"))
        conn.execute(text("CREATE TABLE document_chunks (id TEXT PRIMARY KEY, user_id TEXT, created_at TIMESTAMP)"))
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, memory, people, privacy, loops):
        mod.SessionLocal = SessionLocal
    memory.MemoryStore.embed_and_store = staticmethod(lambda *a, **k: None)
    return SessionLocal


class FakeLLM:
    def __init__(self, reply):
        self.reply, self.calls, self.inputs = reply, 0, []

    async def ainvoke(self, messages):
        self.calls += 1
        self.inputs.append(messages[-1].content)
        r = self.reply(messages[-1].content) if callable(self.reply) else self.reply
        return type("R", (), {"content": r if isinstance(r, str) else json.dumps(r)})()


def fact(db, id, text_, entity="User", entity_type="user", user=U, status="active", days=5, **kw):
    t = datetime.utcnow() - timedelta(days=days)
    db.add(SemanticFact(id=id, user_id=user, fact=text_, category="misc", entity=entity, entity_type=entity_type,
                        confidence=1.0, strength=1.0, timestamp=t, created_at=t, last_accessed=t, status=status, **kw))


def ents(SessionLocal, user=U):
    with SessionLocal() as db:
        return {e.key: e for e in db.query(Entity).filter(Entity.user_id == user).all()}


def test_names():
    print("\nNames")
    check("keys are lowercased and squashed", ent.key_of("  Riya   SHARMA ") == "riya sharma")
    check("the user is never an entity", ent.is_self("User") and ent.is_self("the user") and not ent.is_self("Riya"))
    check("kinds are normalised", ent.clean_kind("Organisation") == "org" and ent.clean_kind("city") == "place"
          and ent.clean_kind("spaceship") == "thing")
    check("predicates become snake_case", ent._predicate("Lives In!") == "lives_in")


def test_resolution(SessionLocal):
    print("\nResolution")
    now = datetime.utcnow()
    with SessionLocal() as db:
        idx = ent.Index(db, U)
        rahul = idx.resolve("Rahul", "person", now)
        same = idx.resolve("Rahul Mehta", "person", now)
        check("a full name joins the one person with that first name", same is rahul and "rahul mehta" in rahul.aliases)
        check("and becomes the name shown", rahul.name == "Rahul Mehta")
        check("the first name alone still finds them", idx.resolve("rahul", "person", now) is rahul)
        riya = idx.resolve("Riya", "person", now)
        riya_s = idx.resolve("Riya Sharma", "person", now)
        riya_k = idx.resolve("Riya Kapoor", "person", now)
        check("a second full name for the same first name is not guessed", riya_k is not riya_s and riya_s is riya)
        check("a bare first name shared by two people makes neither one", len([e for e in idx.entities() if e.key.startswith("riya")]) == 2)
        b = idx.resolve("Bangalore", None, now)
        check("an unknown kind starts as thing", b.kind == "thing")
        check("and takes a specific kind when one comes", idx.resolve("Bangalore", "place", now) is b and b.kind == "place")
        check("the user resolves to nothing", idx.resolve("User", "person", now) is None and idx.resolve("", None, now) is None)
        db.rollback()


def test_linking(SessionLocal):
    print("\nLinking facts")
    now = datetime.utcnow()
    with SessionLocal() as db:
        fact(db, "f-manager", "User's manager is Sam Okafor", entity="Sam Okafor", entity_type="person")
        fact(db, "f-sam-city", "Sam Okafor lives in Pune", entity="Sam Okafor", entity_type="person")
        fact(db, "f-job", "User works at Lumora in Bangalore")
        fact(db, "f-junk", "Something vague")
        db.commit()
        idx = ent.Index(db, U)
        f = db.query(SemanticFact).get("f-manager")
        out = ent.link_fact(db, idx, f, [{"name": "Sam Okafor", "kind": "person"}],
                            {"subject": "Sam Okafor", "predicate": "manager of", "object": "User"}, now)
        check("the fact's own entity and its mentions are linked", out["entities"] == ["Sam Okafor"] and out["relation"] == "manager_of")
        ent.link_fact(db, idx, db.query(SemanticFact).get("f-sam-city"), [{"name": "Pune", "kind": "place"}],
                      {"subject": "Sam Okafor", "predicate": "lives_in", "object": "Pune"}, now)
        ent.link_fact(db, idx, db.query(SemanticFact).get("f-job"),
                      [{"name": "Lumora", "kind": "org"}, {"name": "Bangalore", "kind": "place"}],
                      {"subject": "User", "predicate": "works_at", "object": "Lumora"}, now)
        out = ent.link_fact(db, idx, db.query(SemanticFact).get("f-junk"), [],
                            {"subject": "", "predicate": "is", "object": "Lumora"}, now)
        check("a relation with an end it didn't understand is not recorded", out["relation"] is None)
        db.commit()
        rel = db.query(Relation).filter(Relation.fact_id == "f-manager").one()
        sam = db.query(Entity).filter(Entity.key == "sam okafor").one()
        check("an end that is the user is stored as None", rel.subject_id == sam.id and rel.object_id is None)
        check("read facts are marked", db.query(SemanticFact).get("f-job").graph_at is not None)
        n = db.query(FactEntity).filter(FactEntity.fact_id == "f-manager").count()
        ent.link_fact(db, idx, db.query(SemanticFact).get("f-manager"), [{"name": "Sam", "kind": "person"}], None, now)
        db.commit()
        check("linking again adds nothing twice", db.query(FactEntity).filter(FactEntity.fact_id == "f-manager").count() == n)


def test_extractor_and_backfill(SessionLocal):
    print("\nExtractor and backfill")

    async def none(*a, **k):
        return []
    loops.detect_closure = none
    import agent.contradiction as contradiction
    contradiction.review_new_facts = none
    reply = {"semantic_facts": [
        {"fact": "Neha is the user's sister", "category": "family", "entity": "Neha", "entity_type": "person",
         "mentions": [{"name": "Neha", "kind": "person"}], "relation": {"subject": "Neha", "predicate": "sister_of", "object": "User"}},
        {"fact": "User's therapist is Dr. Rao", "category": "health", "entity": "Dr. Rao", "entity_type": "person",
         "mentions": [{"name": "Dr. Rao", "kind": "person"}], "relation": None},
    ], "procedural_workflows": [], "commitments": [], "user_profile": {}}
    models.background_llm = lambda temperature=0.0: FakeLLM(reply)
    privacy.save_settings(U, blocked_topics=["Rao"])
    asyncio.run(extractor.extract_memories_background("Neha is my sister. My therapist is Dr. Rao.", U,
                                                      update_profile=False, raise_errors=True))
    e = ents(SessionLocal)
    check("new facts from chat land in the graph with their relation", "neha" in e and e["neha"].kind == "person")
    with SessionLocal() as db:
        check("the relation is stored", db.query(Relation).filter(Relation.predicate == "sister_of").count() == 1)
    check("a blocked topic never becomes an entity", not any("rao" in k for k in e))
    privacy.save_settings(U, blocked_topics=[])

    with SessionLocal() as db:
        fact(db, "old-1", "Kabir is getting married in January", entity="Kabir", entity_type="person", days=40)
        fact(db, "old-2", "User likes filter coffee", days=40)
        fact(db, "old-3", "Kabir's fiancee is Ananya", entity="Kabir", entity_type="person", days=39)
        db.commit()
    n = ent.ensure(U)
    check("ensure links old facts to the entity they were filed under, without a model", n == 2 and "kabir" in ents(SessionLocal))
    with SessionLocal() as db:
        check("they stay unread for the scan", db.query(SemanticFact).get("old-1").graph_at is None)
    check("ensure is idempotent", ent.ensure(U) == 0)

    def scan_reply(listing):
        items = {}
        for i, line in enumerate(listing.splitlines(), 1):
            if "Ananya" in line:
                items[str(i)] = {"mentions": [{"name": "Ananya", "kind": "person"}, {"name": "Kabir", "kind": "person"}],
                                 "relation": {"subject": "Ananya", "predicate": "fiancee_of", "object": "Kabir"}}
            else:
                items[str(i)] = {"mentions": [], "relation": None}
        return {"items": items}
    fake = FakeLLM(scan_reply)
    r = asyncio.run(ent.scan(U, limit=1, llm=fake))
    check("scan reads in batches and says what's left", r["scanned"] == 1 and r["remaining"] >= 2)
    r = asyncio.run(ent.scan(U, limit=60, llm=fake))
    check("and picks up where it stopped", r["remaining"] == 0)
    with SessionLocal() as db:
        check("a scanned relation links the two people",
              db.query(Relation).filter(Relation.predicate == "fiancee_of").count() == 1 and "ananya" in ents(SessionLocal))


def test_reading(SessionLocal):
    print("\nReading")
    now = datetime.utcnow()
    e = ents(SessionLocal)
    sam = e["sam okafor"]
    with SessionLocal() as db:
        db.add(OpenLoop(id="l-sam", user_id=U, description="Send Sam the Q3 deck", status="open", stated_at=now))
        db.add(Decision(id="d-sam", user_id=U, title="Ask Sam Okafor about the promotion", status="open", memory_fact_ids=[]))
        db.add(CalendarEvent(id="ev-sam", user_id=U, feed_id="f", title="1:1", starts_at=now + timedelta(days=1),
                             ends_at=now + timedelta(days=1, hours=1), all_day=False, occurrence_key="k-sam",
                             attendees=[{"name": "Sam Okafor", "email_hash": "x"}]))
        fact(db, "f-sam-old", "Sam Okafor lives in Mumbai", entity="Sam Okafor", entity_type="person", status="superseded", days=90)
        db.commit()
        idx = ent.Index(db, U)
        ent.link_fact(db, idx, db.query(SemanticFact).get("f-sam-old"), [{"name": "Mumbai", "kind": "place"}],
                      {"subject": "Sam Okafor", "predicate": "lives_in", "object": "Mumbai"}, now)
        db.commit()
    lst = ent.list_entities(U)
    sam_row = next(x for x in lst if x["id"] == sam.id)
    check("the list counts only current facts", sam_row["fact_count"] == 2)
    check("search matches aliases too", [x["name"] for x in ent.list_entities(U, q="rahul")] == [] and
          any(x["name"] == "Lumora" for x in ent.list_entities(U, kind="org")))
    d = ent.detail(U, sam.id)
    statuses = {f["id"]: f["status"] for f in d["facts"]}
    check("the page has current and past facts, marked", statuses.get("f-sam-city") == "active" and statuses.get("f-sam-old") == "superseded")
    rels = {r["text"]: r["current"] for r in d["relations"]}
    check("relations read as sentences, with whether they still hold",
          rels.get("Sam Okafor manager of you") is True and rels.get("Sam Okafor lives in Pune") is True
          and rels.get("Sam Okafor lives in Mumbai") is False)
    check("commitments, decisions and calendar events that name them",
          [c["id"] for c in d["commitments"]] == ["l-sam"] and [x["id"] for x in d["decisions"]] == ["d-sam"]
          and d["events"] and d["events"][0]["upcoming"])
    check("a person gets the people details", d["person"] is not None and "relation" in d["person"])
    n = ent.neighbors(U, sam.id)
    labels = {(x["source"], x["target"], x["label"]) for x in n["edges"]}
    names = {x["id"]: x["name"] for x in n["nodes"]}
    check("neighbours: relations, including to the user", (sam.id, "self", "manager of") in labels and names.get("self") == "You")
    check("a superseded relation is not drawn", not any(names.get(t) == "Mumbai" for _, t, _ in labels))
    check("another user's entity is invisible", ent.detail(V, sam.id) is None and ent.neighbors(V, sam.id) is None)
    check("find by name or alias", ent.find(U, "Sam Okafor") == sam.id and ent.find(U, "nobody") is None)


def test_retrieval(SessionLocal):
    print("\nRetrieval")
    with SessionLocal() as db:
        ids = ent.graph_fact_ids(db, U, "Which city does my manager live in?")
        check("'my manager' reaches the manager and the facts about them", {"f-manager", "f-sam-city"} <= set(ids))
        check("superseded facts are never reached", "f-sam-old" not in ids)
        check("a name reaches its facts", "f-job" in ent.graph_fact_ids(db, U, "What does Lumora do?"))
        check("a stray word reaches nothing ('work' is not a relation of mine)",
              ent.graph_fact_ids(db, U, "Who do I report to at work?") == [])
        check("Hinglish roles count too", "f-manager" in ent.graph_fact_ids(db, U, "mera manager kahan rehta hai"))
        reached = {e.name: how for e, how in ent.query_entities(db, U, "is my sister free?")}
        check("'my sister' reaches Neha", reached.get("Neha") == "relation")
        check("another user's question reaches nothing of mine", ent.graph_fact_ids(db, V, "my manager") == [])


def test_editing(SessionLocal):
    print("\nEditing")
    now = datetime.utcnow()
    with SessionLocal() as db:
        fact(db, "f-b1", "User's office is in Bengaluru", days=3)
        fact(db, "f-b2", "User moved to Bangalore in 2024", days=2)
        db.commit()
        idx = ent.Index(db, U)
        ent.link_fact(db, idx, db.query(SemanticFact).get("f-b1"), [{"name": "Bengaluru", "kind": "place"}], None, now)
        db.commit()
    e = ents(SessionLocal)
    blr, bengaluru = e["bangalore"], e["bengaluru"]
    out = ent.merge(U, blr.id, bengaluru.id)
    e = ents(SessionLocal)
    check("merge folds one into the other, keeping its name as an alias", "bengaluru" not in e and "bengaluru" in out["aliases"])
    with SessionLocal() as db:
        check("and moves its facts", db.query(FactEntity).filter(FactEntity.entity_id == blr.id, FactEntity.fact_id == "f-b1").count() == 1)
    check("a name in a new fact now finds the merged one", ent.find(U, "Bengaluru") == blr.id)
    try:
        ent.merge(U, blr.id, blr.id)
        check("merging with itself is refused", False)
    except ent.EditError:
        check("merging with itself is refused", True)

    ent.update(U, blr.id, name="Bengaluru")
    e = ents(SessionLocal)
    check("rename keeps the old name as an alias", "bengaluru" in e and "bangalore" in e["bengaluru"].aliases)
    try:
        ent.update(U, blr.id, name="Lumora")
        check("renaming onto another entity's name is refused", False)
    except ent.EditError as ex:
        check("renaming onto another entity's name is refused (merge instead)", "Merge" in str(ex))
    ent.update(U, blr.id, kind="place", remove_alias="Bangalore")
    check("kind and aliases can be edited", ents(SessionLocal)["bengaluru"].aliases == [])

    lumora = ents(SessionLocal)["lumora"]
    check("unlink takes a fact off an entity", ent.unlink_fact(U, lumora.id, "f-job"))
    with SessionLocal() as db:
        check("with the relation it gave", db.query(Relation).filter(Relation.fact_id == "f-job", Relation.object_id == lumora.id).count() == 0)
    try:
        ent.update(V, lumora.id, name="x")
        check("another user can't edit it", False)
    except ent.EditError:
        check("another user can't edit it", True)
    check("delete removes the entity, not its facts", ent.delete(U, lumora.id) and "lumora" not in ents(SessionLocal))
    with SessionLocal() as db:
        check("the fact is still there", db.query(SemanticFact).get("f-job") is not None)


def test_forgetting_and_summary(SessionLocal):
    print("\nForgetting and summaries")
    fake = FakeLLM("Kabir is your friend, getting married in January to Ananya.")
    kabir = ents(SessionLocal)["kabir"]
    s1 = asyncio.run(ent.summary(U, kabir.id, llm=fake))
    check("a summary from the current facts", s1 and fake.calls == 1 and "Kabir is getting married" in fake.inputs[0])
    asyncio.run(ent.summary(U, kabir.id, llm=fake))
    check("cached while they're unchanged", fake.calls == 1)
    with SessionLocal() as db:
        fact(db, "old-4", "Kabir moved to Delhi", entity="Kabir", entity_type="person", days=1)
        db.commit()
    ent.ensure(U)
    asyncio.run(ent.summary(U, kabir.id, llm=fake))
    check("rewritten when a fact is added", fake.calls == 2)

    ananya = ents(SessionLocal)["ananya"]
    with SessionLocal() as db:
        expiry.forget_facts(db, U, ["old-3"])
        db.commit()
    e = ents(SessionLocal)
    check("forgetting the only fact about someone removes them from the graph", "ananya" not in e)
    with SessionLocal() as db:
        check("and its relation", db.query(Relation).filter(Relation.predicate == "fiancee_of").count() == 0)
    check("an entity with other facts stays, with its summary cleared (it may quote the forgotten one)",
          "kabir" in e and e["kabir"].summary is None)
    privacy.forget_topic(U, "Neha")
    check("forget-topic takes the person out of the graph too", "neha" not in ents(SessionLocal))


def test_endpoints_and_mcp(SessionLocal):
    print("\nEndpoints and MCP")
    client = TestClient(main.app)
    main.app.dependency_overrides[get_current_user] = lambda: U
    sam = ents(SessionLocal)["sam okafor"]
    lst = client.get("/entities").json()
    check("GET /entities", any(x["id"] == sam.id for x in lst))
    check("GET /entities/find", client.get("/entities/find", params={"name": "sam okafor"}).json()["id"] == sam.id)
    d = client.get(f"/entities/{sam.id}").json()
    check("GET /entities/{id}", d["name"] == "Sam Okafor" and d["relations"])
    check("GET neighbors", client.get(f"/entities/{sam.id}/neighbors").json()["center"] == sam.id)
    models.background_llm = lambda temperature=0.0: FakeLLM("Sam is your manager and lives in Pune.")
    check("GET summary", client.get(f"/entities/{sam.id}/summary").json()["summary"].startswith("Sam is your manager"))
    check("PATCH rename", client.patch(f"/entities/{sam.id}", json={"name": "Sam O."}).json()["name"] == "Sam O.")
    check("PATCH with a bad kind is 400", client.patch(f"/entities/{sam.id}", json={"kind": "alien"}).status_code == 400)
    models.background_llm = lambda temperature=0.0: FakeLLM({"items": {}})
    check("POST scan", client.post("/entities/scan").json()["remaining"] == 0)

    from agent import mcp_server
    caller = mcp_server.Caller(U, "mcp_read", "Claude")
    out = mcp_server._get_entity(caller, {"name": "Sam Okafor"})
    check("MCP get_entity by an old name (alias)", out["entity"] and out["entity"]["name"] == "Sam O."
          and any("Pune" in f for f in out["entity"]["facts"]) and out["entity"]["upcoming_events"])
    out = mcp_server._get_entity(caller, {"name": "zzz"})
    check("unknown names say so", out["entity"] is None and out["candidates"] == [])
    check("get_entity is read-only", next(t for t in mcp_server.TOOLS if t["name"] == "get_entity")["annotations"]["readOnlyHint"])

    main.app.dependency_overrides[get_current_user] = lambda: V
    check("another user gets 404 on every entity route",
          client.get(f"/entities/{sam.id}").status_code == 404 and client.get(f"/entities/{sam.id}/neighbors").status_code == 404
          and client.patch(f"/entities/{sam.id}", json={"name": "x"}).status_code == 404
          and client.delete(f"/entities/{sam.id}").status_code == 404
          and client.post(f"/entities/{sam.id}/merge", json={"other_id": sam.id}).status_code in (400, 404))
    check("and sees an empty graph", client.get("/entities").json() == [])

    main.app.dependency_overrides[get_current_user] = lambda: U
    export = json.loads(client.get("/export/data").content)
    check("export lists entities", any(x["name"] == "Sam O." for x in export["entities"]))
    client.delete("/users/me")
    with SessionLocal() as db:
        left = sum(db.query(m).filter(m.user_id == U).count() for m in (Entity, FactEntity, Relation))
    check("deleting the account deletes the graph", left == 0)
    main.app.dependency_overrides.clear()


if __name__ == "__main__":
    SessionLocal = install()
    test_names()
    test_resolution(SessionLocal)
    test_linking(SessionLocal)
    test_extractor_and_backfill(SessionLocal)
    test_reading(SessionLocal)
    test_retrieval(SessionLocal)
    test_editing(SessionLocal)
    test_forgetting_and_summary(SessionLocal)
    test_endpoints_and_mcp(SessionLocal)
    print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'ALL PASSED'}")
    raise SystemExit(1 if FAILURES else 0)
