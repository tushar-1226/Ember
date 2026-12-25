"""
Ember as an MCP server: the user's memory, for the other AI tools they use.

Claude Code, Cursor, VS Code, Claude Desktop and anything else that speaks the
Model Context Protocol can connect to POST /mcp and search what Ember knows,
look up a person or a commitment, read the calendar, and (with a read-write
key) store, correct or forget a memory. The memory stays one memory: a fact
Cursor stores is one Ember's own chat uses the next minute, and the other way
round.

Transport is MCP's Streamable HTTP, stateless: every request is a single
JSON-RPC message (or, under the 2025-03-26 revision, a batch) answered with
application/json. The server never starts a conversation of its own, so there
is no SSE stream, no session id, and GET returns 405, all of which the spec
allows. Only tools are offered; no resources, prompts or sampling.

Auth is a bearer API key made in Settings > Connectors. Those keys carry an
"mcp" or "mcp_read" scope that the rest of the API refuses
(agent/credentials.py), since a key pasted into another program's config file
should open the memory and nothing else. A full-access key (the CLI's) works
here too.
"""

import asyncio
import json
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Request
from fastapi.responses import JSONResponse, Response

# Newest first. A client asking for one of these gets it; any other gets the
# newest, and decides for itself whether it can speak that.
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST_VERSION = SUPPORTED_VERSIONS[0]
SERVER_INFO = {"name": "ember", "title": "Ember", "version": "1.0.0"}
UNSUPPORTED_PROTOCOL_VERSION = -32022

MAX_BODY_BYTES = 256 * 1024
# Generous for an assistant that searches before most replies; there to stop
# a runaway loop, not normal use.
CALLS_PER_WINDOW = int(os.getenv("MCP_CALLS_PER_10_MIN", "600"))
CALLS_WINDOW = 600
REMEMBERS_PER_HOUR = int(os.getenv("MCP_REMEMBERS_PER_HOUR", "60"))
MAX_REMEMBER_CHARS = 4000

INSTRUCTIONS = (
    "Ember is the user's personal memory: what they have told it about themselves, the people in "
    "their life, their preferences, plans, commitments and calendar. "
    "Call search_memory before answering anything that depends on who the user is or what they "
    "want, and get_profile once at the start of a conversation for the essentials. "
    "Call remember when the user states a lasting fact about themselves, a preference, a decision "
    "or a commitment, or asks you to remember something; write it as a plain statement about the "
    "user. Never store secrets such as passwords, API keys or card numbers. "
    "When something the user says contradicts a memory, use correct_memory rather than storing a "
    "second, conflicting one."
)


class Caller:
    def __init__(self, user_id: str, scope: Optional[str], label: Optional[str]):
        self.user_id = user_id
        self.scope = scope
        self.label = label

    @property
    def can_write(self) -> bool:
        return self.scope != "mcp_read"

    @property
    def source(self) -> str:
        return f"mcp:{self.label or 'AI tool'}"


class ToolError(Exception):
    """A tool call that failed in a way the model should read and act on."""


# --- argument checks ---------------------------------------------------------

def _text(args: dict, name: str, max_len: int, required: bool = True) -> Optional[str]:
    value = args.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ToolError(f"'{name}' is required.")
        return None
    if not isinstance(value, str):
        raise ToolError(f"'{name}' must be a string.")
    value = value.strip()
    if len(value) > max_len:
        raise ToolError(f"'{name}' is too long ({len(value)} characters; the limit is {max_len}).")
    return value


def _int(args: dict, name: str, default: int, lo: int, hi: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise ToolError(f"'{name}' must be a whole number.")
    return max(lo, min(hi, int(value)))


def _choice(args: dict, name: str, options: Tuple[str, ...], default: Optional[str] = None) -> str:
    value = args.get(name, default)
    if value not in options:
        raise ToolError(f"'{name}' must be one of: {', '.join(options)}.")
    return value


def _utc_text(value: Optional[str]) -> Optional[str]:
    """Stored timestamps come back naive; mark them as the UTC they are."""
    if value and not value.endswith("Z") and "+" not in value[10:]:
        return value + "Z"
    return value


# --- tools ---------------------------------------------------------------------

def _search_memory(caller: Caller, args: dict) -> dict:
    from agent.memory import MemoryStore
    query = _text(args, "query", 500)
    limit = _int(args, "limit", 8, 1, 20)
    found = MemoryStore.search_memories_weighted(query, user_id=caller.user_id, top_k=limit)
    MemoryStore.mark_used(caller.user_id, [m["memory_id"] for m in found if m["memory_type"] == "semantic"])
    return {
        "memories": [
            {
                "id": m["memory_id"],
                "type": m["memory_type"],
                "content": m["content"],
                "confidence": round(m["confidence"], 2) if m.get("confidence") is not None else None,
                "last_confirmed": _utc_text(m.get("timestamp")),
            }
            for m in found
        ],
        "note": None if found else "Nothing in Ember's memory matches that.",
    }


def _get_profile(caller: Caller, args: dict) -> dict:
    from sqlalchemy import func, or_
    from database import SessionLocal, SemanticFact, User, active_facts_clause
    from agent.people import SELF_NAMES
    from agent.reminders import local_now
    from agent.open_loops import list_open

    with SessionLocal() as db:
        user = db.query(User).filter(User.id == caller.user_id).first()
        facts = (
            db.query(SemanticFact)
            .filter(
                SemanticFact.user_id == caller.user_id,
                active_facts_clause(),
                or_(SemanticFact.entity_type == "user", func.lower(SemanticFact.entity).in_(SELF_NAMES)),
            )
            .order_by(SemanticFact.pinned.desc().nullslast(), SemanticFact.confidence.desc().nullslast(),
                      SemanticFact.timestamp.desc().nullslast())
            .limit(60)
            .all()
        )
        about = [{"id": f.id, "fact": f.fact, "category": f.category} for f in facts]
        name = getattr(user, "display_name", None) if user else None

    local, tz_name = local_now(caller.user_id)
    return {
        "name": name,
        "local_time": local.strftime("%A %d %B %Y, %H:%M"),
        "timezone": tz_name,
        "about": about,
        "open_commitments": len(list_open(caller.user_id)),
    }


def _get_person(caller: Caller, args: dict) -> dict:
    from agent.people import list_people, person_detail, key_of
    name = _text(args, "name", 120, required=False)
    if not name:
        people = list_people(caller.user_id)
        return {
            "people": [
                {"name": p["name"], "relation": p["relation"], "facts": p["fact_count"],
                 "last_mentioned": p["last_mentioned"]}
                for p in people[:100]
            ]
        }

    detail = person_detail(caller.user_id, name)
    if detail is None:
        wanted = key_of(name)
        matches = [p for p in list_people(caller.user_id) if wanted in p["key"] or p["key"] in wanted]
        if len(matches) == 1:
            detail = person_detail(caller.user_id, matches[0]["key"])
        elif matches:
            raise ToolError(f"More than one person matches '{name}': "
                            + ", ".join(p["name"] for p in matches[:10]) + ". Ask again with the full name.")
    if detail is None:
        raise ToolError(f"Ember doesn't know anyone called '{name}'. Call get_person without a name to list everyone it knows.")
    # Leaves out the chat excerpts person_detail also returns: this key opens
    # the memory, not the user's conversations.
    return {
        "name": detail["name"],
        "relation": detail["relation"],
        "birthday": detail["birthday"],
        "last_mentioned": detail["last_mentioned"],
        "facts": [{"id": f["id"], "fact": f["fact"], "learned": f["learned"]} for f in detail["facts"][:80]],
        "open_commitments": detail["open_commitments"],
    }


def _list_commitments(caller: Caller, args: dict) -> dict:
    from agent.open_loops import list_loops
    status = _choice(args, "status", ("open", "done", "dropped", "closed"), "open")
    limit = _int(args, "limit", 30, 1, 100)
    loops = list_loops(caller.user_id, status=status, limit=limit)
    return {
        "commitments": [
            {k: l[k] for k in ("id", "description", "status", "due_at", "due_hint", "overdue", "stated_at", "resolved_at")}
            for l in loops
        ]
    }


def _get_agenda(caller: Caller, args: dict) -> dict:
    from agent.calendar_feeds import agenda
    days = _int(args, "days", 7, 1, 31)
    result = agenda(caller.user_id, days=days)
    out = {"today": result["today"], "timezone": result["timezone"], "events": result["events"]}
    if not result["feeds"]:
        out["note"] = "The user hasn't connected a calendar to Ember."
    return out


def _get_entity(caller: Caller, args: dict) -> dict:
    from agent import entities
    name = _text(args, "name", 80)
    entity_id = entities.find(caller.user_id, name)
    if not entity_id:
        matches = entities.list_entities(caller.user_id, name)[:5]
        if len(matches) == 1:
            entity_id = matches[0]["id"]
        else:
            return {"entity": None, "candidates": [m["name"] for m in matches],
                    "note": "No entity has exactly that name." + (" Try one of the candidates." if matches else "")}
    d = entities.detail(caller.user_id, entity_id)
    return {"entity": {
        "name": d["name"], "kind": d["kind"], "aliases": d["aliases"], "summary": d["summary"],
        "facts": [f["fact"] for f in d["facts"] if f["status"] == "active"],
        "relations": [r["text"] for r in d["relations"] if r["current"]],
        "open_commitments": [c["description"] for c in d["commitments"]],
        "decisions": [x["title"] for x in d["decisions"]],
        "upcoming_events": [{"title": e["title"], "starts_at": e["starts_at"]} for e in d["events"] if e["upcoming"]],
    }}


async def _get_meeting_brief(caller: Caller, args: dict) -> dict:
    from agent import meeting_brief
    key = args.get("meeting")
    if key not in (None, "", "next"):
        key = _text(args, "meeting", 64)
    else:
        key = meeting_brief.next_key(caller.user_id)
        if not key:
            return {"brief": None, "note": "No meeting on the user's calendar in the coming week."}
    brief = await meeting_brief.get_brief(caller.user_id, key)
    if brief is None:
        raise ToolError("No meeting has that key. Call get_agenda for the keys.")
    brief.pop("event_id", None)
    return {"brief": brief}


async def _remember(caller: Caller, args: dict) -> dict:
    from agent import ratelimit
    from agent.extractor import extract_memories_background
    text = _text(args, "text", MAX_REMEMBER_CHARS)
    expires_at = None
    if args.get("expires") not in (None, ""):
        from agent.expiry import check_future, parse_expiry
        raw = args["expires"]
        if not isinstance(raw, str) or len(raw) > 60:
            raise ToolError("expires must be a short string, like '2027-03-31' or '30 days'.")
        expires_at = parse_expiry(raw)
        if expires_at is None:
            raise ToolError("Couldn't read expires. Use a date like '2027-03-31' or a span like '30 days'.")
        problem = check_future(expires_at)
        if problem:
            raise ToolError(problem)
    if ratelimit.hit(f"mcp:remember:{caller.user_id}", 3600) > REMEMBERS_PER_HOUR:
        raise ToolError("Too many memories stored in the last hour. Try again later.")

    async def run():
        # Someone is waiting on this one: a backup that answers in a second
        # beats a background model that takes forty (agent/models.py).
        from agent.models import prefer_backup_for_background
        prefer_backup_for_background()
        return await extract_memories_background(
            text, caller.user_id, thread_id=None, learned_via=caller.source,
            update_profile=False, raise_errors=True,
        )

    try:
        stored = await asyncio.get_running_loop().create_task(run())
    except Exception as e:
        print(f"MCP remember failed: {type(e).__name__}: {str(e)[:120]}")
        raise ToolError("Ember couldn't process that just now. Try again in a minute.")
    if stored.get("paused"):
        raise ToolError("The user has paused memory in Ember's privacy settings, so nothing was stored.")

    facts = stored["facts"]
    if expires_at:
        # Only what this call newly stored: a fact the user already had is
        # theirs, and a tool's expiry shouldn't put it on a clock.
        from agent.expiry import set_expiry
        for f in facts:
            if f["new"] and set_expiry(caller.user_id, f["id"], expires_at, "mcp"):
                f["expires_at"] = expires_at.isoformat()
    out = {
        "stored": [
            {"id": f["id"], "fact": f["fact"], "about": f["entity"],
             **({"expires_at": f["expires_at"]} if f.get("expires_at") else {})}
            for f in facts if f["new"]
        ],
        "already_known": [{"fact": f["fact"], "about": f["entity"]} for f in facts if not f["new"]],
        "commitments": [c for c in stored["commitments"] if c["id"]],
        "procedures": stored["workflows"],
        "closed_commitments": stored.get("closed", []),
    }
    if not any(out[k] for k in ("stored", "already_known", "commitments", "procedures", "closed_commitments")):
        out["note"] = ("Nothing in that text was a lasting fact, preference or commitment, or it touched a "
                       "topic the user has asked Ember never to remember. Nothing was stored.")
    return out


def _correct_memory(caller: Caller, args: dict) -> dict:
    from agent.memory import MemoryStore
    memory_id = _text(args, "memory_id", 80)
    correction = _text(args, "correction", 1000)
    corrected_id = MemoryStore.correct_memory(memory_id, correction, caller.user_id)
    if not corrected_id:
        raise ToolError("No current memory has that id. It may have been corrected already; "
                        "search_memory again for its latest version.")
    return {"id": corrected_id, "content": correction,
            "note": "The old version is kept as history and no longer used."}


def _forget_memory(caller: Caller, args: dict) -> dict:
    from database import SessionLocal, SemanticFact
    from agent.expiry import forget_facts
    memory_id = _text(args, "memory_id", 80)
    with SessionLocal() as db:
        fact = (
            db.query(SemanticFact)
            .filter(SemanticFact.id == memory_id, SemanticFact.user_id == caller.user_id)
            .first()
        )
        if fact is None:
            raise ToolError("No memory has that id.")
        content = fact.fact
        forget_facts(db, caller.user_id, [memory_id])
        db.commit()
    return {"forgotten": memory_id, "content": content}


def _update_commitment(caller: Caller, args: dict) -> dict:
    from agent.open_loops import resolve, update_loop
    loop_id = _text(args, "commitment_id", 80)
    status = _choice(args, "status", ("done", "dropped", "open"))
    if status == "open":
        ok = update_loop(loop_id, caller.user_id, status="open") is not None
    else:
        ok = resolve(loop_id, status, caller.user_id)
    if not ok:
        raise ToolError("No commitment has that id. Call list_commitments to see them.")
    return {"id": loop_id, "status": status}


_READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "search_memory",
        "title": "Search memory",
        "description": (
            "Search everything Ember remembers about the user (facts, preferences, people, plans, "
            "how they like things done) by meaning. Use it before answering anything that depends "
            "on the user. Returns the best matches with ids, confidence and when each was last confirmed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for, in plain words.", "maxLength": 500},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
            },
            "required": ["query"],
        },
        "annotations": _READ,
        "handler": _search_memory,
    },
    {
        "name": "get_profile",
        "title": "Get the user's profile",
        "description": (
            "The essentials about the user: name, local time and time zone, and the facts Ember holds "
            "about them, most certain first. Call it once at the start of a conversation."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": _READ,
        "handler": _get_profile,
    },
    {
        "name": "get_person",
        "title": "Look up a person",
        "description": (
            "Everything Ember knows about someone in the user's life: relation, birthday, facts and "
            "open commitments involving them. Without a name, lists everyone Ember knows."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "The person's name, as the user calls them.", "maxLength": 120}},
        },
        "annotations": _READ,
        "handler": _get_person,
    },
    {
        "name": "list_commitments",
        "title": "List commitments",
        "description": "Things the user said they would do, with due dates. Open ones by default, most urgent first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["open", "done", "dropped", "closed"], "default": "open"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
            },
        },
        "annotations": _READ,
        "handler": _list_commitments,
    },
    {
        "name": "get_agenda",
        "title": "Get the calendar",
        "description": "Events on the calendars the user connected to Ember, from today for the given number of days, in their local time.",
        "inputSchema": {
            "type": "object",
            "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 31, "default": 7}},
        },
        "annotations": _READ,
        "handler": _get_agenda,
    },
    {
        "name": "get_meeting_brief",
        "title": "Brief for a meeting",
        "description": (
            "Before a meeting: who is in it and what Ember knows about them (relation, recent facts, open "
            "commitments and decisions that name them, when they last came up), the user's note from the "
            "last time it happened, and a short summary. Defaults to the next meeting; pass a key from "
            "get_agenda for another. A name the calendar can't pin to one person is listed with its candidates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"meeting": {"type": "string", "maxLength": 64, "description": "An event key from get_agenda, or 'next'.", "default": "next"}},
        },
        "annotations": _READ,
        "handler": _get_meeting_brief,
    },
    {
        "name": "get_entity",
        "title": "Look up someone or something",
        "description": (
            "Everything Ember knows about one person, place, organisation, project, thing or topic in the "
            "user's life: current facts, how it relates to others and to the user, open commitments, decisions "
            "and upcoming events that mention it. Pass the name the user uses."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "maxLength": 80, "description": "e.g. 'Riya', 'Lumora', 'Bangalore'"}},
            "required": ["name"],
        },
        "annotations": _READ,
        "handler": _get_entity,
    },
    {
        "name": "remember",
        "title": "Remember",
        "description": (
            "Store something worth knowing later: a fact about the user, a preference, a decision, a "
            "commitment ('I'll send the report on Friday') or a way they like things done. Write it as "
            "a plain statement. Ember extracts the lasting parts, skips duplicates and checks for "
            "contradictions with what it already knows. Never pass secrets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "What to remember, in plain words.", "maxLength": MAX_REMEMBER_CHARS},
                "expires": {
                    "type": "string", "maxLength": 60,
                    "description": ("Only if the user asked for it: when Ember should forget what this stores, as a "
                                    "date ('2027-03-31') or a span ('30 days', '3 months'). Ember then deletes it."),
                },
            },
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": _remember,
        "write": True,
    },
    {
        "name": "correct_memory",
        "title": "Correct a memory",
        "description": (
            "Replace a memory that is wrong or out of date with the corrected statement. The memory "
            "gets a new id; the old version is kept as history. Use the id from search_memory."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string"},
                "correction": {"type": "string", "description": "The corrected statement, in full.", "maxLength": 1000},
            },
            "required": ["memory_id", "correction"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "handler": _correct_memory,
        "write": True,
    },
    {
        "name": "forget_memory",
        "title": "Forget a memory",
        "description": "Delete a memory for good. Only when the user asks for it to be forgotten.",
        "inputSchema": {
            "type": "object",
            "properties": {"memory_id": {"type": "string"}},
            "required": ["memory_id"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
        "handler": _forget_memory,
        "write": True,
    },
    {
        "name": "update_commitment",
        "title": "Update a commitment",
        "description": "Mark a commitment done or dropped, or reopen it. Use the id from list_commitments.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "commitment_id": {"type": "string"},
                "status": {"type": "string", "enum": ["done", "dropped", "open"]},
            },
            "required": ["commitment_id", "status"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": _update_commitment,
        "write": True,
    },
]
_BY_NAME = {t["name"]: t for t in TOOLS}


def tools_for(caller: Caller, version: str) -> List[Dict[str, Any]]:
    out = []
    for t in TOOLS:
        if t.get("write") and not caller.can_write:
            continue
        spec = {k: t[k] for k in ("name", "description", "inputSchema")}
        if version >= "2025-06-18":
            spec["title"] = t["title"]
        spec["annotations"] = dict(t["annotations"], title=t["title"])
        out.append(spec)
    return out


async def call_tool(caller: Caller, name: str, args: dict, version: str) -> dict:
    tool = _BY_NAME[name]
    started = time.monotonic()
    try:
        if tool.get("write") and not caller.can_write:
            raise ToolError("This connection to Ember is read-only, so it can't change memories. "
                            "The user can make a read-write connection in Ember's settings.")
        handler = tool["handler"]
        if asyncio.iscoroutinefunction(handler):
            data = await handler(caller, args)
        else:
            # Database and embedding calls block; keep them off the event loop.
            data = await asyncio.to_thread(handler, caller, args)
        result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str)}]}
        if version >= "2025-06-18":
            result["structuredContent"] = data
        is_error = False
    except ToolError as e:
        result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        is_error = True
    except Exception as e:
        print(f"MCP tool {name} crashed: {type(e).__name__}: {str(e)[:160]}")
        result = {"content": [{"type": "text", "text": "Ember hit an internal error. Try again."}], "isError": True}
        is_error = True
    took = int((time.monotonic() - started) * 1000)
    print(f"MCP {name} via {caller.label or 'key'}: {'error' if is_error else 'ok'} in {took} ms")
    return result


# --- JSON-RPC ------------------------------------------------------------------

def _error(msg_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


async def handle_message(msg: Any, caller: Caller, header_version: Optional[str]) -> Optional[dict]:
    """One JSON-RPC message in, its response out (None for a notification)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request.")
    method = msg.get("method")
    if method is None:
        return None  # a response to a request this server never sends
    is_request = "id" in msg
    msg_id = msg.get("id")
    if not isinstance(method, str):
        return _error(msg_id, -32600, "Invalid request.") if is_request else None
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return _error(msg_id, -32602, "params must be an object.") if is_request else None
    if not is_request:
        return None  # notifications/initialized, cancelled, ...: nothing to do

    version = header_version or LATEST_VERSION
    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in SUPPORTED_VERSIONS else LATEST_VERSION
        info = dict(SERVER_INFO) if version >= "2025-06-18" else {"name": SERVER_INFO["name"], "version": SERVER_INFO["version"]}
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": info,
            "instructions": INSTRUCTIONS,
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tools_for(caller, version)}}
    if method == "tools/call":
        name = params.get("name")
        if name not in _BY_NAME:
            return _error(msg_id, -32602, f"Unknown tool: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(msg_id, -32602, "arguments must be an object.")
        return {"jsonrpc": "2.0", "id": msg_id, "result": await call_tool(caller, name, args, version)}
    return _error(msg_id, -32601, f"Method not found: {method}")


# --- HTTP ----------------------------------------------------------------------

def _allowed_origins() -> set:
    raw = os.getenv("ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:3001")
    return {o.strip() for o in raw.split(",") if o.strip()}


def _unauthorized(message: str) -> JSONResponse:
    return JSONResponse(
        _error(None, -32001, message), status_code=401,
        headers={"WWW-Authenticate": 'Bearer realm="ember", error="invalid_token"'},
    )


def authenticate(authorization: Optional[str]) -> Optional[Caller]:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    token = authorization[7:].strip()
    from agent.auth import API_KEY_PREFIX, verify_token
    if token.startswith(API_KEY_PREFIX):
        from agent.credentials import lookup_key
        found = lookup_key(token)
        if not found:
            return None
        return Caller(found["user_id"], found["scope"], found["label"])
    try:
        return Caller(verify_token(token), None, "Ember web")
    except Exception:
        return None


async def handle_http(request: Request) -> Response:
    # A web page can't reach this with the user's credentials (they're a
    # bearer key, not a cookie), but refusing foreign origins also stops DNS
    # rebinding against a server on localhost, as the spec asks.
    origin = request.headers.get("origin")
    if origin and origin not in _allowed_origins():
        return JSONResponse(_error(None, -32600, "Origin not allowed."), status_code=403)

    caller = await asyncio.to_thread(authenticate, request.headers.get("authorization"))
    if caller is None:
        return _unauthorized("Missing or invalid Ember key. Make one in Ember: Settings > Connectors.")
    import tenancy
    tenancy.set_user(caller.user_id)  # every query from here on is this user's (tenancy.py)

    header_version = request.headers.get("mcp-protocol-version")
    if header_version and header_version not in SUPPORTED_VERSIONS:
        # -32022 with the versions this server speaks: how a client probing
        # with a newer revision (2026-07-28's server/discover) learns to fall
        # back to the initialize handshake rather than give up.
        err = _error(None, UNSUPPORTED_PROTOCOL_VERSION, f"Unsupported protocol version: {header_version}")
        err["error"]["data"] = {"supported": list(SUPPORTED_VERSIONS), "requested": header_version}
        return JSONResponse(err, status_code=400)

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return JSONResponse(_error(None, -32600, "Request too large."), status_code=413)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(_error(None, -32700, "Parse error."), status_code=400)

    from agent import ratelimit
    messages = payload if isinstance(payload, list) else [payload]
    if not messages or len(messages) > 20:
        return JSONResponse(_error(None, -32600, "Invalid request."), status_code=400)
    calls = sum(1 for m in messages if isinstance(m, dict) and m.get("method") == "tools/call")
    if calls:
        key = f"mcp:calls:{caller.user_id}"
        blocked, wait = ratelimit.blocked(key, CALLS_PER_WINDOW)
        if blocked:
            return JSONResponse(_error(None, -32000, "Too many requests to Ember. Slow down."),
                                status_code=429, headers={"Retry-After": str(wait)})
        for _ in range(calls):
            ratelimit.hit(key, CALLS_WINDOW)

    responses = [r for r in [await handle_message(m, caller, header_version) for m in messages] if r is not None]
    if not responses:
        return Response(status_code=202)
    return JSONResponse(responses if isinstance(payload, list) else responses[0])
