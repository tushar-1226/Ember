"""
Tests for Ember as an MCP server (agent/mcp_server.py).

What matters: an MCP key opens the memory and nothing else, and a read-only
one can't change anything; every tool sees only its owner's data; the
protocol answers the way MCP clients expect (version negotiation,
notifications, errors, batches, refusing foreign origins and unknown protocol
versions); and memories stored through MCP go through the normal extraction
(duplicates, privacy pause) and say where they came from.
"""
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-mcp-server-0123456789"
os.environ["MODEL_HEALTH"] = "off"

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import Base, ApiKey, OpenLoop, PrivacySettings, SemanticFact, UserProfile
import main
import agent.credentials as creds
import agent.mcp_server as mcp
import agent.memory as memory
import agent.models as models
import agent.contradiction as contradiction
import agent.open_loops as open_loops
import agent.ratelimit as ratelimit
from agent.auth import get_current_user, verify_token

USER = "mcp-user"
OTHER = "mcp-other"
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    database.SessionLocal = SessionLocal
    for mod in list(sys.modules.values()):
        if getattr(mod, "__name__", "").startswith(("agent.", "main")) and hasattr(mod, "SessionLocal"):
            mod.SessionLocal = SessionLocal
    return SessionLocal


# --- fakes --------------------------------------------------------------------

COUNTS = {}


def fake_hit(key, window):
    COUNTS[key] = COUNTS.get(key, 0) + 1
    return COUNTS[key]


def fake_blocked(key, limit):
    return (COUNTS.get(key, 0) >= limit, 60)


SEARCHES = []


def fake_search(query, user_id, top_k=5, **kw):
    SEARCHES.append((query, user_id, top_k))
    return [{
        "id": "emb-1", "memory_type": "semantic", "memory_id": f"fact-of-{user_id}",
        "content": "user: prefers dark mode (category: preference)", "confidence": 0.9,
        "timestamp": "2026-12-20T10:00:00", "session_id": "s1", "similarity": 0.8, "score": 0.8,
    }]


class FakeReply:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    reply = {}

    async def ainvoke(self, messages, config=None):
        return FakeReply(json.dumps(FakeLLM.reply))


EXTRACTION = {
    "semantic_facts": [
        {"fact": "The user prefers tabs over spaces", "category": "preference", "entity": "user",
         "entity_type": "user", "durability": "stable", "valid_until_hint": ""},
    ],
    "procedural_workflows": [],
    "commitments": [{"description": "Send the design doc to Priya", "due_hint": "Friday"}],
    "user_profile": {"preferred_language": "French", "asking_tone": "terse", "user_style": "robot"},
}


async def no_review(*a, **k):
    return []


async def no_closure(*a, **k):
    return []


# --- helpers ------------------------------------------------------------------

class Rpc:
    def __init__(self, client, key, version="2025-06-18"):
        self.client, self.key, self.version, self.n = client, key, version, 0

    def headers(self, **extra):
        h = {"Authorization": f"Bearer {self.key}", "Accept": "application/json, text/event-stream"}
        if self.version:
            h["MCP-Protocol-Version"] = self.version
        h.update(extra)
        return h

    def raw(self, payload, **headers):
        return self.client.post("/mcp", json=payload, headers=self.headers(**headers))

    def call(self, method, params=None):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        return self.raw(msg).json()

    def tool(self, tool_name, **args):
        return self.call("tools/call", {"name": tool_name, "arguments": args})["result"]


def data_of(result):
    return json.loads(result["content"][0]["text"])


def add_fact(db, user_id, fact, entity="user", entity_type="user", status="active", category="preference"):
    fid = str(uuid.uuid4())
    db.add(SemanticFact(id=fid, user_id=user_id, fact=fact, category=category, entity=entity,
                        entity_type=entity_type, confidence=0.9, status=status,
                        timestamp=datetime.utcnow(), created_at=datetime.utcnow()))
    return fid


def main_test():
    SessionLocal = install_db()
    ratelimit.hit, ratelimit.blocked = fake_hit, fake_blocked
    memory.MemoryStore.search_memories_weighted = staticmethod(fake_search)
    memory.get_embedding = lambda text: None
    models.background_llm = lambda **kw: FakeLLM()
    contradiction.review_new_facts = no_review
    open_loops.detect_closure = no_closure

    as_user = {"who": USER}
    main.app.dependency_overrides[get_current_user] = lambda: as_user["who"]
    client = TestClient(main.app)

    print("\nKeys")
    r = client.post("/auth/keys/mcp", json={"label": "  Cursor  "})
    check("a signed-in user can make an MCP key", r.status_code == 201)
    made = r.json()
    full_key = made["key"]
    check("it is a read-write MCP key named as asked", made["scope"] == "mcp" and made["label"] == "Cursor")
    check("and comes with the server address", made["url"].endswith("/mcp"))
    read_key = client.post("/auth/keys/mcp", json={"label": "Claude Desktop", "read_only": True}).json()["key"]
    check("a read-only one can be made too", True)
    check("a nameless one is refused", client.post("/auth/keys/mcp", json={"label": "   "}).status_code == 400)
    with SessionLocal() as db:
        stored = db.query(ApiKey).filter(ApiKey.user_id == USER).all()
        check("only hashes are stored", all(full_key not in (k.key_hash, k.prefix) for k in stored))
        check("with their scopes", sorted(k.scope for k in stored) == ["mcp", "mcp_read"])
    listed = client.get("/auth/keys").json()
    check("the key list says which keys are MCP keys", sorted(k["scope"] for k in listed) == ["mcp", "mcp_read"])

    print("\nAn MCP key opens the memory and nothing else")
    try:
        verify_token(full_key)
        refused = False
    except HTTPException as e:
        refused = e.status_code == 401
    check("the rest of the API refuses an MCP key", refused)
    check("verify_key does not accept it", creds.verify_key(full_key) is None)
    cli_key = creds.issue_key(USER, label="ember-cli")
    check("a full-access CLI key still works on the API", verify_token(cli_key) == USER)

    as_user["who"] = OTHER
    other_key = client.post("/auth/keys/mcp", json={"label": "Other's Cursor"}).json()["key"]
    as_user["who"] = USER

    print("\nTransport")
    rpc = Rpc(client, full_key)
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    check("no key: 401", r.status_code == 401)
    check("with a WWW-Authenticate header", r.headers.get("www-authenticate", "").startswith("Bearer"))
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                    headers={"Authorization": "Bearer emb_sk_not-a-real-key"})
    check("a wrong key: 401", r.status_code == 401)
    check("the CLI's full key works here too", Rpc(client, cli_key).call("ping") == {"jsonrpc": "2.0", "id": 1, "result": {}})
    check("GET is 405 (no server stream)", client.get("/mcp", headers=rpc.headers()).status_code == 405)
    r = rpc.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, Origin="https://evil.example")
    check("a foreign Origin is refused", r.status_code == 403)
    r = rpc.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, Origin="http://localhost:3000")
    check("Ember's own origin is fine", r.status_code == 200)
    r = rpc.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, **{"MCP-Protocol-Version": "1999-01-01"})
    check("an unknown MCP-Protocol-Version is a 400", r.status_code == 400)
    check("naming the versions it does speak", r.json()["error"]["code"] == -32022
          and "2025-11-25" in r.json()["error"]["data"]["supported"])
    r = client.post("/mcp", content=b"{not json", headers=rpc.headers(**{"Content-Type": "application/json"}))
    check("bad JSON is a parse error", r.status_code == 400 and r.json()["error"]["code"] == -32700)

    print("\nLifecycle")
    init = Rpc(client, full_key, version=None).call("initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
    res = init["result"]
    check("initialize agrees on a version the client asked for", res["protocolVersion"] == "2025-06-18")
    check("offers tools", "tools" in res["capabilities"])
    check("names itself", res["serverInfo"]["name"] == "ember")
    check("and tells the model how to use it", "search_memory" in res["instructions"])
    newer = Rpc(client, full_key, version=None).call("initialize", {"protocolVersion": "2099-01-01", "capabilities": {}})
    check("an unknown version gets the newest supported", newer["result"]["protocolVersion"] == mcp.LATEST_VERSION)
    r = rpc.raw({"jsonrpc": "2.0", "method": "notifications/initialized"})
    check("a notification gets 202 and no body", r.status_code == 202 and not r.content)
    check("an unknown method is -32601", rpc.call("resources/list")["error"]["code"] == -32601)
    batch = rpc.raw([{"jsonrpc": "2.0", "id": "a", "method": "ping"},
                     {"jsonrpc": "2.0", "method": "notifications/initialized"},
                     {"jsonrpc": "2.0", "id": "b", "method": "ping"}]).json()
    check("a batch is answered in order, notifications skipped", [m["id"] for m in batch] == ["a", "b"])

    print("\nTools")
    names = [t["name"] for t in rpc.call("tools/list")["result"]["tools"]]
    check("a read-write key sees all eleven tools", len(names) == 11 and "remember" in names and "get_entity" in names)
    read_rpc = Rpc(client, read_key)
    read_names = [t["name"] for t in read_rpc.call("tools/list")["result"]["tools"]]
    check("a read-only key sees only the read tools",
          set(read_names) == {"search_memory", "get_profile", "get_person", "list_commitments", "get_agenda", "get_meeting_brief", "get_entity"})
    tools = {t["name"]: t for t in rpc.call("tools/list")["result"]["tools"]}
    check("tools carry annotations", tools["forget_memory"]["annotations"]["destructiveHint"] is True
          and tools["search_memory"]["annotations"]["readOnlyHint"] is True)
    check("an unknown tool is -32602", rpc.call("tools/call", {"name": "nope", "arguments": {}})["error"]["code"] == -32602)

    res = rpc.tool("search_memory", query="editor preferences", limit=3)
    check("search runs for the key's owner", SEARCHES[-1] == ("editor preferences", USER, 3))
    check("and returns memory ids", data_of(res)["memories"][0]["id"] == f"fact-of-{USER}")
    check("as structured content on 2025-06-18", res.get("structuredContent", {}).get("memories"))
    old = Rpc(client, full_key, version="2025-03-26").tool("search_memory", query="x")
    check("but not on 2025-03-26", "structuredContent" not in old)
    res = rpc.tool("search_memory", query="")
    check("a missing query is a tool error the model can read", res.get("isError") and "query" in res["content"][0]["text"])
    res = rpc.tool("search_memory", query="x", limit="lots")
    check("a wrong argument type is a tool error", res.get("isError") is True)
    Rpc(client, other_key).tool("search_memory", query="anything")
    check("another user's key searches only their memory", SEARCHES[-1][1] == OTHER)

    with SessionLocal() as db:
        mine = add_fact(db, USER, "The user's name is Asha")
        add_fact(db, USER, "The user used to live in Pune", status="superseded")
        add_fact(db, USER, "Priya is the user's manager", entity="Priya", entity_type="person", category="relationship")
        add_fact(db, USER, "Priya Sharma likes chess", entity="Priya Sharma", entity_type="person", category="relationship")
        add_fact(db, USER, "Rahul is the user's brother", entity="Rahul", entity_type="person", category="relationship")
        theirs = add_fact(db, OTHER, "The user's name is Vikram")
        add_fact(db, OTHER, "Zoya is the user's sister", entity="Zoya", entity_type="person", category="relationship")
        db.commit()

    profile = data_of(rpc.tool("get_profile"))
    facts = [f["fact"] for f in profile["about"]]
    check("the profile has the user's own facts", "The user's name is Asha" in facts)
    check("not a corrected one", "The user used to live in Pune" not in facts)
    check("not facts about other people", not any("Priya" in f for f in facts))
    check("not another user's", "The user's name is Vikram" not in facts)
    check("and says what time it is for them", profile["local_time"])

    people = data_of(rpc.tool("get_person"))["people"]
    check("without a name, get_person lists people", {p["name"] for p in people} == {"Priya", "Priya Sharma", "Rahul"})
    rahul = data_of(rpc.tool("get_person", name="rahul"))
    check("a person by name, any case", rahul["name"] == "Rahul" and rahul["facts"][0]["fact"] == "Rahul is the user's brother")
    check("without chat excerpts", "mentions" not in rahul)
    res = rpc.tool("get_person", name="Pri")
    check("an ambiguous name asks which one", res.get("isError") and "Priya Sharma" in res["content"][0]["text"])
    res = rpc.tool("get_person", name="Zoya")
    check("another user's person is unknown", res.get("isError") is True)

    with SessionLocal() as db:
        db.add(OpenLoop(id="loop-mine", user_id=USER, description="Renew the passport", status="open",
                        stated_at=datetime.utcnow(), due_at=datetime.utcnow() + timedelta(days=3)))
        db.add(OpenLoop(id="loop-theirs", user_id=OTHER, description="File taxes", status="open", stated_at=datetime.utcnow()))
        db.commit()
    loops = data_of(rpc.tool("list_commitments"))["commitments"]
    check("commitments are the user's own", [l["id"] for l in loops] == ["loop-mine"])
    res = rpc.tool("list_commitments", status="someday")
    check("an unknown status is a tool error", res.get("isError") is True)
    res = rpc.tool("update_commitment", commitment_id="loop-theirs", status="done")
    check("another user's commitment can't be closed", res.get("isError") is True)
    res = read_rpc.tool("update_commitment", commitment_id="loop-mine", status="done")
    check("a read-only key can't close one either", res.get("isError") and "read-only" in res["content"][0]["text"])
    res = rpc.tool("update_commitment", commitment_id="loop-mine", status="done")
    check("the user's own can", data_of(res)["status"] == "done")
    check("and is now done", data_of(rpc.tool("list_commitments", status="done"))["commitments"][0]["id"] == "loop-mine")
    rpc.tool("update_commitment", commitment_id="loop-mine", status="open")
    check("and can be reopened", data_of(rpc.tool("list_commitments"))["commitments"][0]["id"] == "loop-mine")

    agenda = data_of(rpc.tool("get_agenda", days=3))
    check("with no calendar, the agenda says so", agenda["events"] == [] and "calendar" in agenda.get("note", ""))

    print("\nRemember")
    FakeLLM.reply = EXTRACTION
    res = read_rpc.tool("remember", text="I prefer tabs")
    check("a read-only key can't store", res.get("isError") is True)
    res = rpc.tool("remember", text="x" * (mcp.MAX_REMEMBER_CHARS + 1))
    check("too long a text is refused", res.get("isError") and "too long" in res["content"][0]["text"])
    out = data_of(rpc.tool("remember", text="I prefer tabs over spaces. I'll send the design doc to Priya on Friday."))
    check("a fact is stored", [f["fact"] for f in out["stored"]] == ["The user prefers tabs over spaces"])
    check("a commitment is recorded", out["commitments"] and out["commitments"][0]["due_hint"] == "Friday")
    with SessionLocal() as db:
        row = db.query(SemanticFact).filter(SemanticFact.id == out["stored"][0]["id"]).first()
        check("it says it came from Cursor over MCP", row.learned_via == "mcp:Cursor")
        check("for its owner", row.user_id == USER)
        check("the user's profile is not rewritten from a tool's text",
              db.query(UserProfile).filter(UserProfile.id == USER).first() is None)
    source = client.get(f"/memory/facts/{out['stored'][0]['id']}/source").json()
    check("the memory's source says so too", source["learned_via"] == "mcp:Cursor")
    semantic = client.get("/memory/semantic").json()
    check("and the memory page", any(f["learned_via"] == "mcp:Cursor" for f in semantic))
    again = data_of(rpc.tool("remember", text="I prefer tabs over spaces."))
    check("a repeat is already known, not stored twice", again["stored"] == [] and len(again["already_known"]) == 1)

    FakeLLM.reply = {"semantic_facts": [], "procedural_workflows": [], "commitments": [],
                     "user_profile": {"preferred_language": "", "asking_tone": "", "user_style": ""}}
    nothing = data_of(rpc.tool("remember", text="hmm ok"))
    check("nothing worth keeping says so", "Nothing" in nothing.get("note", ""))

    FakeLLM.reply = "not json at all"
    res = rpc.tool("remember", text="I like green tea")
    check("a failed extraction is a readable tool error", res.get("isError") and "couldn't" in res["content"][0]["text"])

    with SessionLocal() as db:
        db.add(PrivacySettings(user_id=USER, memory_paused=True, blocked_topics="[]"))
        db.commit()
    FakeLLM.reply = EXTRACTION
    res = rpc.tool("remember", text="I prefer tabs over spaces")
    check("with memory paused nothing is stored", res.get("isError") and "paused" in res["content"][0]["text"])
    with SessionLocal() as db:
        db.query(PrivacySettings).delete()
        db.commit()

    print("\nCorrect and forget")
    res = rpc.tool("correct_memory", memory_id=theirs, correction="The user's name is Bob")
    check("another user's memory can't be corrected", res.get("isError") is True)
    fixed = data_of(rpc.tool("correct_memory", memory_id=mine, correction="The user's name is Asha Rao"))
    with SessionLocal() as db:
        old_row = db.query(SemanticFact).filter(SemanticFact.id == mine).first()
        new_row = db.query(SemanticFact).filter(SemanticFact.id == fixed["id"]).first()
        check("a correction makes a new version", new_row.fact == "The user's name is Asha Rao" and old_row.status == "superseded")
    res = rpc.tool("correct_memory", memory_id=mine, correction="again")
    check("the old version can't be corrected again", res.get("isError") is True)
    res = rpc.tool("forget_memory", memory_id=theirs)
    check("another user's memory can't be forgotten", res.get("isError") is True)
    res = read_rpc.tool("forget_memory", memory_id=fixed["id"])
    check("a read-only key can't forget", res.get("isError") is True)
    res = rpc.tool("forget_memory", memory_id=fixed["id"])
    with SessionLocal() as db:
        gone = db.query(SemanticFact).filter(SemanticFact.id == fixed["id"]).first() is None
        kept = db.query(SemanticFact).filter(SemanticFact.id == theirs).first() is not None
    check("the user's own is forgotten", not res.get("isError") and gone)
    check("and the other user's is untouched", kept)

    print("\nLimits and revoking")
    saved = mcp.CALLS_PER_WINDOW
    mcp.CALLS_PER_WINDOW = COUNTS.get(f"mcp:calls:{USER}", 0)
    r = rpc.raw({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_profile", "arguments": {}}})
    check("past the call limit: 429 with Retry-After", r.status_code == 429 and r.headers.get("retry-after"))
    check("pings still answer", rpc.call("ping").get("result") == {})
    mcp.CALLS_PER_WINDOW = saved

    key_id = next(k["id"] for k in client.get("/auth/keys").json() if k["label"] == "Cursor")
    check("removing a connection works", client.delete(f"/auth/keys/{key_id}").status_code == 200)
    r = rpc.raw({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    check("and the key stops working at once", r.status_code == 401)

    client.delete("/users/me")
    with SessionLocal() as db:
        check("deleting the account removes its MCP keys", db.query(ApiKey).filter(ApiKey.user_id == USER).count() == 0)

    print(f"\n{'All passed' if not FAILURES else f'{len(FAILURES)} FAILED'}")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main_test()
