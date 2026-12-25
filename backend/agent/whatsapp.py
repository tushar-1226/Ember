"""
Ember on WhatsApp, through Meta's official WhatsApp Cloud API.

Scope. Meta's WhatsApp Business terms do not allow general-purpose AI
assistants except in a few markets (not India), so here Ember is a task
assistant for the user's own life: remembering what they tell it, answering
from their memories, reminders, commitments, decisions and meeting briefs.
The agent gets only those tools (agent/graph.py WHATSAPP_TOOL_NAMES) and a
prompt that declines anything else in one sentence and points to the app.
WHATSAPP_SCOPE=open drops that instruction, for a market or a policy that
allows it; it is the deployer's call and risk. Unofficial WhatsApp Web
libraries are never used: they break WhatsApp's terms and get numbers banned.

Linking. The user asks for a code in Settings and sends "link <code>" to
Ember's number (a wa.me link fills it in). The code is single use, expires
in LINK_CODE_MINUTES, and only its hash is stored; guesses are rate-limited
per sender.

Who sent a message. Since April 2026 a WhatsApp user is identified by a
business-scoped user ID (BSUID, `from_user_id`), and the phone number
(`from`) is only present when Meta can share it. Both are kept, encrypted
for sending and as keyed hashes for lookup, and either finds the account.
A number change arrives as a system message carrying the old and new BSUID,
and the link follows it.

Replying. Webhooks are verified with the app secret (X-Hub-Signature-256),
answered at once, and processed in the background, one message at a time
per user, each message id handled once. A text goes through the same turn
as the web chat (agent/turn.py), into a chat of its own, so memory, the
extractor and the user's privacy settings all apply. Replies are converted
to WhatsApp formatting and split under the 4096-character limit.

Notifications. Reminders, the morning summary, meeting briefs and the
after-meeting question also go to WhatsApp when the user has linked it and
left that kind on. Inside the 24-hour window after the user's last message
they go as text; outside it only an approved template may be sent
(WHATSAPP_TEMPLATE), and without one they stay in the app. The after-meeting
question asks the user to reply to it: a reply to that message becomes the
meeting's note.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import database
from database import ChannelIdentity, ChannelLinkCode
from ids import new_id

LINK_CODE_MINUTES = 15
LINK_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I
LINK_CODE_LEN = 8
LINK_TRIES_PER_HOUR = 10
UNLINKED_REPLY_EVERY = 6 * 3600
WINDOW = timedelta(hours=24)
WINDOW_MARGIN = timedelta(minutes=5)
MAX_TEXT = 4000
MAX_INBOUND = 4000
MAX_BODY = 1024 * 1024
DEDUPE_SECONDS = 2 * 86400
FOLLOWUP_REPLY_SECONDS = 2 * 86400
SEND_TIMEOUT = 15

HELP_TEXT = (
    "Ember keeps track of your life here. Tell it things to remember, ask what it knows, or say:\n"
    "- \"remind me at 6 to call Neha\"\n"
    "- \"I decided to take the Pune offer\"\n"
    "- \"brief\" for your next meeting\n"
    "- \"disconnect\" to unlink this number"
)


# ---- Configuration ------------------------------------------------------------

def config() -> Dict[str, Any]:
    return {
        "token": os.getenv("WHATSAPP_TOKEN", ""),
        "phone_number_id": os.getenv("WHATSAPP_PHONE_NUMBER_ID", ""),
        "app_secret": os.getenv("WHATSAPP_APP_SECRET", ""),
        "verify_token": os.getenv("WHATSAPP_VERIFY_TOKEN", ""),
        "number": re.sub(r"\D", "", os.getenv("WHATSAPP_BUSINESS_NUMBER", "")),
        "api_base": os.getenv("WHATSAPP_API_BASE", "https://graph.facebook.com").rstrip("/"),
        "version": os.getenv("WHATSAPP_GRAPH_VERSION", "v27.0"),
        "template": os.getenv("WHATSAPP_TEMPLATE", ""),
        "template_lang": os.getenv("WHATSAPP_TEMPLATE_LANG", "en"),
        "scope": os.getenv("WHATSAPP_SCOPE", "tasks").lower(),
        "frontend_url": os.getenv("FRONTEND_URL", "").rstrip("/"),
    }


def configured() -> bool:
    c = config()
    return bool(c["token"] and c["phone_number_id"] and c["app_secret"] and c["verify_token"])


def prompt_line() -> str:
    style = (
        "You are replying on WhatsApp. Keep it short: a few plain sentences, no headings or tables; "
        "WhatsApp shows *bold* and _italic_ only. "
    )
    if config()["scope"] == "open":
        return style
    return style + (
        "Here you help only with the user's own life as Ember knows it: remembering what they tell you, "
        "answering from their memories, reminders and commitments (set_reminder), decisions they have made "
        "(log_decision) and their meetings (meeting_brief). If they ask for anything else, such as general "
        "knowledge, writing, coding, translation or research, say in one sentence that on WhatsApp Ember looks "
        "after their memory, reminders, decisions and meetings, and that the Ember app can help with the rest. "
    )


# ---- Hashing, encryption, masking ---------------------------------------------

def _key(purpose: bytes) -> bytes:
    from agent.auth import get_auth_secret
    return hashlib.sha256(purpose + get_auth_secret().encode()).digest()


def id_hash(value: str) -> str:
    return hmac.new(_key(b"ember-channel-ids:"), value.strip().encode(), hashlib.sha256).hexdigest()[:40]


def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(_key(b"ember-channels:")))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except Exception:
        return None  # the server key changed: the user has to link again


def mask_phone(phone: Optional[str]) -> Optional[str]:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 6:
        return None
    cc = digits[:-10] if len(digits) > 10 else ""
    return (f"+{cc} " if cc else "") + "\u2022" * 5 + " " + digits[-4:]


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


# ---- Formatting ---------------------------------------------------------------

def to_whatsapp(text: str) -> str:
    """Markdown from the model to WhatsApp's own formatting."""
    out = []
    in_code = False
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if line.strip().startswith("```"):
            in_code = not in_code
            out.append("```")
            continue
        if in_code:
            out.append(line)
            continue
        m = re.match(r"^\s{0,3}#{1,6}\s+(.*)$", line)
        if m:
            line = f"*{m.group(1).strip().strip('*')}*"
        line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
        line = re.sub(r"__(.+?)__", r"_\1_", line)
        line = re.sub(r"~~(.+?)~~", r"~\1~", line)
        line = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r"\1 \2", line)
        line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", line)
        line = re.sub(r"^(\s*)[*+]\s+", r"\1- ", line)
        out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def split_message(text: str, limit: int = MAX_TEXT) -> List[str]:
    """Pieces under WhatsApp's limit, broken at paragraphs, then lines, then words."""
    text = text.strip()
    parts: List[str] = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        parts.append(text)
    return parts


# ---- The Cloud API ------------------------------------------------------------

class SendError(Exception):
    pass


async def _post(payload: Dict[str, Any]) -> Dict[str, Any]:
    import httpx
    c = config()
    url = f"{c['api_base']}/{c['version']}/{c['phone_number_id']}/messages"
    async with httpx.AsyncClient(timeout=SEND_TIMEOUT) as client:
        r = await client.post(url, json=payload, headers={"Authorization": f"Bearer {c['token']}"})
    if r.status_code >= 400:
        try:
            err = r.json().get("error", {})
            detail = f"{err.get('code')}: {str(err.get('message', ''))[:160]}"
        except Exception:
            detail = str(r.status_code)
        raise SendError(f"WhatsApp API {r.status_code} ({detail})")
    try:
        return r.json()
    except ValueError:
        return {}


def _target(identity: ChannelIdentity) -> Optional[Dict[str, str]]:
    """Where to send: the phone number when known, else the BSUID (`recipient`)."""
    phone = decrypt(identity.phone_encrypted)
    if phone:
        return {"to": phone}
    bsuid = decrypt(identity.bsuid_encrypted)
    return {"recipient": bsuid} if bsuid else None


async def send_text(target: Dict[str, str], text: str, reply_to: Optional[str] = None) -> List[str]:
    """Send a text (split if long). Returns the message ids."""
    ids = []
    for i, part in enumerate(split_message(to_whatsapp(text)) or [""]):
        payload: Dict[str, Any] = {
            "messaging_product": "whatsapp", "recipient_type": "individual", **target,
            "type": "text", "text": {"body": part, "preview_url": False},
        }
        if reply_to and i == 0:
            payload["context"] = {"message_id": reply_to}
        data = await _post(payload)
        ids.extend(m.get("id") for m in data.get("messages", []) if m.get("id"))
    return ids


async def send_template(target: Dict[str, str], params: List[str]) -> List[str]:
    c = config()
    payload = {
        "messaging_product": "whatsapp", "recipient_type": "individual", **target, "type": "template",
        "template": {
            "name": c["template"], "language": {"code": c["template_lang"]},
            "components": [{"type": "body", "parameters": [
                {"type": "text", "text": " ".join(p.split())[:900] or "-"} for p in params
            ]}],
        },
    }
    data = await _post(payload)
    return [m.get("id") for m in data.get("messages", []) if m.get("id")]


async def mark_read(message_id: str, typing: bool = True) -> None:
    """Blue ticks, and the typing dots until the reply (or 25 seconds)."""
    payload: Dict[str, Any] = {"messaging_product": "whatsapp", "status": "read", "message_id": message_id}
    if typing:
        payload["typing_indicator"] = {"type": "text"}
    try:
        await _post(payload)
    except Exception as e:
        print(f"WhatsApp mark-read failed: {e}")


# ---- Linking ------------------------------------------------------------------

def create_link_code(user_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    code = "".join(secrets.choice(LINK_CODE_ALPHABET) for _ in range(LINK_CODE_LEN))
    with database.SessionLocal() as db:
        db.query(ChannelLinkCode).filter(ChannelLinkCode.user_id == user_id).delete(synchronize_session=False)
        db.add(ChannelLinkCode(code_hash=_code_hash(code), user_id=user_id, channel="whatsapp",
                               expires_at=now + timedelta(minutes=LINK_CODE_MINUTES), created_at=now))
        db.commit()
    number = config()["number"]
    text = f"link {code}"
    return {
        "code": code,
        "message": text,
        "wa_link": f"https://wa.me/{number}?text={text.replace(' ', '%20')}" if number else None,
        "expires_at": (now + timedelta(minutes=LINK_CODE_MINUTES)).isoformat() + "Z",
    }


def _consume_code(db, code: str, now: datetime) -> Optional[str]:
    row = db.query(ChannelLinkCode).filter(ChannelLinkCode.code_hash == _code_hash(code)).first()
    if not row:
        return None
    user_id, expired = row.user_id, row.expires_at < now
    db.delete(row)
    return None if expired else user_id


def _find(db, bsuid: Optional[str], phone: Optional[str]) -> Optional[ChannelIdentity]:
    if bsuid:
        row = db.query(ChannelIdentity).filter(ChannelIdentity.bsuid_hash == id_hash(bsuid)).first()
        if row:
            return row
    if phone:
        return db.query(ChannelIdentity).filter(ChannelIdentity.phone_hash == id_hash(phone)).first()
    return None


def _set_ids(row: ChannelIdentity, bsuid: Optional[str], phone: Optional[str], username: Optional[str]) -> None:
    if bsuid:
        row.bsuid_hash, row.bsuid_encrypted = id_hash(bsuid), encrypt(bsuid)
    if phone:
        row.phone_hash, row.phone_encrypted = id_hash(phone), encrypt(phone)
    row.label = mask_phone(decrypt(row.phone_encrypted)) or (f"@{username}" if username else row.label) or "WhatsApp"


def _link(db, user_id: str, bsuid: Optional[str], phone: Optional[str], username: Optional[str],
          now: datetime) -> ChannelIdentity:
    """Link this WhatsApp account to `user_id`, replacing the user's previous
    link and moving this account off any other user it was linked to."""
    existing = _find(db, bsuid, phone)
    if existing:
        db.delete(existing)
    db.query(ChannelIdentity).filter(
        ChannelIdentity.user_id == user_id, ChannelIdentity.channel == "whatsapp"
    ).delete(synchronize_session=False)
    db.flush()
    from database import ChatSession
    thread_id = new_id()
    db.add(ChatSession(id=thread_id, user_id=user_id, title="WhatsApp", created_at=now, updated_at=now))
    row = ChannelIdentity(id=new_id(), user_id=user_id, channel="whatsapp", thread_id=thread_id,
                          last_inbound_at=now, created_at=now)
    _set_ids(row, bsuid, phone, username)
    db.add(row)
    return row


def status(user_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    c = config()
    with database.SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(
            ChannelIdentity.user_id == user_id, ChannelIdentity.channel == "whatsapp"
        ).first()
        linked = None
        if row:
            linked = {
                "label": row.label,
                "linked_at": row.created_at.isoformat() + "Z" if row.created_at else None,
                "reminders_enabled": row.reminders_enabled is not False,
                "briefs_enabled": row.briefs_enabled is not False,
                "window_open": _window_open(row, now),
                "thread_id": row.thread_id,
            }
    return {
        "configured": configured(),
        "number": ("+" + c["number"]) if c["number"] else None,
        "templates": bool(c["template"]),
        "scope": "open" if c["scope"] == "open" else "tasks",
        "linked": linked,
    }


def update_prefs(user_id: str, reminders_enabled: Optional[bool] = None,
                 briefs_enabled: Optional[bool] = None) -> bool:
    with database.SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(
            ChannelIdentity.user_id == user_id, ChannelIdentity.channel == "whatsapp"
        ).first()
        if not row:
            return False
        if reminders_enabled is not None:
            row.reminders_enabled = bool(reminders_enabled)
        if briefs_enabled is not None:
            row.briefs_enabled = bool(briefs_enabled)
        db.commit()
        return True


def unlink(user_id: str) -> bool:
    with database.SessionLocal() as db:
        n = db.query(ChannelIdentity).filter(
            ChannelIdentity.user_id == user_id, ChannelIdentity.channel == "whatsapp"
        ).delete(synchronize_session=False)
        db.query(ChannelLinkCode).filter(ChannelLinkCode.user_id == user_id).delete(synchronize_session=False)
        db.commit()
        return n > 0


def _window_open(row: ChannelIdentity, now: datetime) -> bool:
    return bool(row.last_inbound_at and now - row.last_inbound_at < WINDOW - WINDOW_MARGIN)


# ---- Webhook ------------------------------------------------------------------

def verify_signature(raw: bytes, header: Optional[str]) -> bool:
    secret = config()["app_secret"]
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:].strip().lower())


def verify_subscription(mode: Optional[str], token: Optional[str], challenge: Optional[str]) -> Optional[str]:
    expected = config()["verify_token"]
    if mode == "subscribe" and expected and token and hmac.compare_digest(token, expected) and challenge:
        return challenge
    return None


GRAPH = None  # set by main.py once the agent graph is compiled
_locks: Dict[str, asyncio.Lock] = {}


def set_graph(graph) -> None:
    global GRAPH
    GRAPH = graph


def _first_time(message_id: str) -> bool:
    """True the first time this message id is seen (Meta retries webhooks)."""
    if not message_id:
        return True
    try:
        return bool(database.redis_client.set(f"wa:msg:{message_id}", 1, nx=True, ex=DEDUPE_SECONDS))
    except Exception:
        return True


def _remember_followup(message_ids: List[str], brief_key: str) -> None:
    try:
        for mid in message_ids:
            database.redis_client.set(f"wa:followup:{mid}", brief_key, ex=FOLLOWUP_REPLY_SECONDS)
    except Exception:
        pass


def _followup_for(context_id: Optional[str]) -> Optional[str]:
    if not context_id:
        return None
    try:
        return database.redis_client.get(f"wa:followup:{context_id}")
    except Exception:
        return None


def events(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The inbound messages in a webhook payload, each with its sender's ids.
    Status updates and other businesses' numbers are skipped."""
    phone_number_id = config()["phone_number_id"]
    out = []
    if payload.get("object") != "whatsapp_business_account":
        return out
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            meta = value.get("metadata") or {}
            if phone_number_id and str(meta.get("phone_number_id", "")) != phone_number_id:
                continue
            contacts = value.get("contacts") or []
            for msg in value.get("messages") or []:
                contact = next(
                    (c for c in contacts if (c.get("user_id") and c.get("user_id") == msg.get("from_user_id"))
                     or (c.get("wa_id") and c.get("wa_id") == msg.get("from"))),
                    contacts[0] if len(contacts) == 1 else {},
                )
                out.append({
                    "message": msg,
                    "bsuid": msg.get("from_user_id") or contact.get("user_id"),
                    "phone": msg.get("from") or contact.get("wa_id"),
                    "username": (contact.get("profile") or {}).get("username"),
                })
    return out


def text_of(msg: Dict[str, Any]) -> Optional[str]:
    t = msg.get("type")
    if t == "text":
        return (msg.get("text") or {}).get("body")
    if t == "button":
        return (msg.get("button") or {}).get("text")
    if t == "interactive":
        inter = msg.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return reply.get("title")
    return None


async def handle(event: Dict[str, Any], send=None) -> Optional[str]:
    """Process one inbound message. Runs as system to find the sender; the
    turn itself runs as the user. Returns what happened, for logs and tests."""
    send = send or send_text
    msg, bsuid, phone = event["message"], event["bsuid"], event["phone"]
    now = datetime.utcnow()
    if not _first_time(msg.get("id", "")):
        return "duplicate"

    if msg.get("type") == "system":
        return _number_change(msg)

    target = {"to": phone} if phone else ({"recipient": bsuid} if bsuid else None)
    if not target:
        return "no sender"
    text = (text_of(msg) or "").strip()

    from agent import ratelimit
    sender = id_hash(bsuid or phone)
    with database.SessionLocal() as db:
        # A link code works from any number, linked or not: linking again
        # moves the number to the account the code came from.
        m = re.fullmatch(r"(?i)\s*link\s+([A-Z0-9]{%d})\s*" % LINK_CODE_LEN, text)
        if m:
            if ratelimit.hit(f"wa:link:{sender}", 3600) > LINK_TRIES_PER_HOUR:
                return "link rate-limited"
            user_id = _consume_code(db, m.group(1).upper(), now)
            if not user_id:
                db.commit()
                await send(target, "That code didn't work. It may have expired: get a new one in Ember's settings.")
                return "bad code"
            _link(db, user_id, bsuid, phone, event.get("username"), now)
            db.commit()
            await send(target, "Connected. " + HELP_TEXT)
            return "linked"
        row = _find(db, bsuid, phone)
        if row is None:
            if ratelimit.hit(f"wa:unlinked:{sender}", UNLINKED_REPLY_EVERY) == 1:
                await send(target, "Hi, this is Ember. To use it here, open Settings in Ember, choose WhatsApp, "
                                   "and send the code it gives you.")
            return "unlinked"
        # Known sender: fill in an id Meta didn't share before, open the window.
        _set_ids(row, bsuid if not row.bsuid_hash else None, phone if not row.phone_hash else None, event.get("username"))
        row.last_inbound_at = now
        user_id, thread_id = row.user_id, row.thread_id
        db.commit()

    lock = _locks.setdefault(user_id, asyncio.Lock())
    import tenancy
    task = tenancy.user_task(user_id, _reply(user_id, thread_id, msg, text, target, send, lock))
    return await task


async def _reply(user_id: str, thread_id: str, msg: Dict[str, Any], text: str, target: Dict[str, str],
                 send, lock: asyncio.Lock) -> str:
    async with lock:
        if config()["token"]:
            await mark_read(msg.get("id", ""))
        if not text:
            await send(target, "Ember reads text messages here for now. Type what you'd like it to remember or do.")
            return "unsupported"
        text = text[:MAX_INBOUND]
        low = text.lower().strip(" .!?")
        if low in {"help", "menu", "start"}:
            await send(target, HELP_TEXT)
            return "help"
        if low in {"disconnect", "unlink"}:
            unlink(user_id)
            await send(target, "Disconnected. Ember won't message this number again. Link it again any time from Settings.")
            return "unlinked by user"
        if low in {"brief", "next meeting", "meeting brief"}:
            from agent import meeting_brief
            key = meeting_brief.next_key(user_id)
            brief = await meeting_brief.get_brief(user_id, key) if key else None
            await send(target, brief_text(brief) if brief else "No meeting on your calendar in the coming week.")
            return "brief"
        key = _followup_for((msg.get("context") or {}).get("id"))
        if key:
            return await _save_followup(user_id, key, text, target, send)
        return await _agent_reply(user_id, thread_id, text, target, send)


async def _save_followup(user_id: str, key: str, text: str, target: Dict[str, str], send) -> str:
    from agent import meeting_brief
    from agent.extractor import extract_memories_background
    saved = meeting_brief.save_note(user_id, key, text)
    if not saved:
        return await _agent_reply(user_id, None, text, target, send)
    brief = meeting_brief.build(user_id, key)
    names = [p["name"] for p in (brief or {}).get("people", []) if p.get("name")]
    asyncio.create_task(extract_memories_background(
        meeting_brief.note_for_memory(saved["title"], names, saved["starts_at"], saved["note"]),
        user_id, update_profile=False,
    ))
    await send(target, f"Saved as your note for {saved['title'] or 'that meeting'}. Ember will show it next time.")
    return "note"


async def _agent_reply(user_id: str, thread_id: Optional[str], text: str, target: Dict[str, str], send) -> str:
    from agent.models import DEFAULT_MODEL_KEY
    from agent.turn import run_turn
    if GRAPH is None or not thread_id:
        await send(target, "Ember is starting up. Try again in a minute.")
        return "no graph"
    reply, failed = [], None
    try:
        async for ev in run_turn(GRAPH, user_id=user_id, message=text, thread_id=thread_id,
                                 model_key=DEFAULT_MODEL_KEY, enable_web_search=False, channel="whatsapp"):
            if ev["type"] == "text":
                reply.append(ev["text"])
            elif ev["type"] == "error":
                failed = ev.get("message")
    except Exception as e:
        print(f"WhatsApp turn failed: {type(e).__name__}: {e}")
        failed = "error"
    answer = "".join(reply).strip()
    if not answer:
        answer = "Ember couldn't answer just now. Try again in a minute."
    await send(target, answer)
    return "replied" if not failed else "replied after error"


def brief_text(brief: Dict[str, Any]) -> str:
    lines = [f"*{brief['title']}*" + (f" at {brief['time']}" if brief.get("time") else "")]
    if brief.get("summary"):
        lines.append(brief["summary"])
    for p in brief["people"]:
        if p.get("key"):
            bits = [p["name"] + (f" ({p['relation']})" if p.get("relation") else "")]
            bits += [f"you said you'd {c['description'][0].lower() + c['description'][1:]}" for c in p.get("open_commitments", [])[:2]]
            lines.append("- " + "; ".join(bits))
        elif p.get("match") == "ambiguous":
            lines.append(f"- {p['name']}? (could be {' or '.join(p['candidates'])})")
    if brief.get("last_time"):
        lines.append(f"Last time: {brief['last_time']['note']}")
    return "\n".join(lines)


def _number_change(msg: Dict[str, Any]) -> str:
    """Follow a WhatsApp number change to the user's new BSUID and number."""
    system = msg.get("system") or {}
    old, new, phone = system.get("previous_user_id"), system.get("user_id"), system.get("wa_id")
    if not old:
        m = re.search(r"from\s+(\S+)\s+to\s+(\S+)", system.get("body") or "")
        if m:
            old, new = m.group(1), m.group(2)
    if not old or not new:
        return "system ignored"
    with database.SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(ChannelIdentity.bsuid_hash == id_hash(old)).first()
        if not row:
            return "system unknown user"
        row.bsuid_hash, row.bsuid_encrypted = id_hash(new), encrypt(new)
        if phone:
            row.phone_hash, row.phone_encrypted = id_hash(phone), encrypt(phone)
        elif system.get("type") == "user_changed_user_id":
            row.phone_hash = row.phone_encrypted = None  # the old number is no longer theirs
        row.label = mask_phone(decrypt(row.phone_encrypted)) or row.label
        db.commit()
    return "number changed"


async def process_payload(payload: Dict[str, Any]) -> List[Optional[str]]:
    """Every message in one webhook, in order. Runs as system."""
    results = []
    for ev in events(payload):
        try:
            results.append(await handle(ev))
        except Exception as e:
            print(f"WhatsApp message failed: {type(e).__name__}: {str(e)[:200]}")
            results.append("failed")
    return results


# ---- Notifications ------------------------------------------------------------

REMINDER_KINDS = {"reminder", "digest", "review", "test"}
BRIEF_KINDS = {"brief", "followup"}


async def deliver(user_id: str, kind: str, title: str, body: str, url: Optional[str] = None,
                  brief_key: Optional[str] = None, now: Optional[datetime] = None) -> str:
    """Send a notification to the user's WhatsApp, if linked and wanted.
    Never raises: the notification is already in the app."""
    if not configured():
        return "not configured"
    now = now or datetime.utcnow()
    with database.SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(
            ChannelIdentity.user_id == user_id, ChannelIdentity.channel == "whatsapp"
        ).first()
        if not row:
            return "not linked"
        if (kind in REMINDER_KINDS and row.reminders_enabled is False) or (kind in BRIEF_KINDS and row.briefs_enabled is False):
            return "off"
        target, window = _target(row), _window_open(row, now)
    if not target:
        return "no address"
    c = config()
    try:
        if window:
            text = f"*{title}*\n{body}"
            if kind == "followup":
                text += "\nReply to this message with a note and Ember will keep it."
            elif url and c["frontend_url"] and kind != "test":
                text += f"\n{c['frontend_url']}{url}"
            ids = await send_text(target, text)
        elif c["template"]:
            ids = await send_template(target, [title, body])
        else:
            return "window closed"
    except Exception as e:
        print(f"WhatsApp delivery failed: {e}")
        return "failed"
    if kind == "followup" and brief_key:
        _remember_followup(ids, brief_key)
    return "sent" if window else "sent template"
