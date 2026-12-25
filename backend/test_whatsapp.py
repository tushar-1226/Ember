"""
Tests for Ember on WhatsApp (agent/whatsapp.py).

What must hold: only Meta-signed webhooks are acted on; a number is linked
only with a fresh, single-use code, and guessing is rate-limited; a sender
is found by BSUID or phone, either of which may be missing, and a number
change keeps the link; nothing about the number is stored in the clear; the
agent runs as the user (never as system), on WhatsApp's narrow tool set;
each message is handled once; notifications respect the user's choices and
WhatsApp's 24-hour window; a reply to the after-meeting question becomes
the meeting's note.

Runs against SQLite with a fake Redis and a fake Cloud API. No network.
"""
import asyncio
import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-whatsapp-0123456789"
ENV = {
    "WHATSAPP_TOKEN": "test-token", "WHATSAPP_PHONE_NUMBER_ID": "1111", "WHATSAPP_APP_SECRET": "app-secret",
    "WHATSAPP_VERIFY_TOKEN": "verify-me", "WHATSAPP_BUSINESS_NUMBER": "+1 555 000 1234",
}
os.environ.update(ENV)

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import Base, CalendarEvent, ChannelIdentity, ChannelLinkCode, ChatSession, Decision, MeetingBrief
import main
import tenancy
import agent.whatsapp as wa
import agent.reminders as reminders
import agent.privacy as privacy
import agent.people as people
import agent.decisions as decisions
import agent.memory as memory
from agent.auth import get_current_user

U, V = "wa-user", "wa-other"
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


class FakeRedis:
    def __init__(self):
        self.d = {}

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.d:
            return None
        self.d[k] = str(v)
        return True

    def get(self, k):
        return self.d.get(k)

    def incr(self, k):
        self.d[k] = str(int(self.d.get(k, 0)) + 1)
        return int(self.d[k])

    def expire(self, k, s):
        return True

    def delete(self, k):
        self.d.pop(k, None)


def install():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        t for name, t in Base.metadata.tables.items() if name not in ("memory_embeddings", "document_chunks")
    ])
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE memory_embeddings (id TEXT PRIMARY KEY, user_id TEXT, memory_id TEXT, created_at TIMESTAMP)"))
        conn.execute(text("CREATE TABLE document_chunks (id TEXT PRIMARY KEY, user_id TEXT, created_at TIMESTAMP)"))
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, reminders, privacy, people, decisions, memory):
        mod.SessionLocal = SessionLocal
    database.redis_client = FakeRedis()
    memory.MemoryStore.embed_and_store = staticmethod(lambda *a, **k: None)  # no embedding service
    return SessionLocal, engine


class Outbox:
    """Stands in for the Cloud API and for send_text in handle()."""
    def __init__(self):
        self.posts, self.texts, self.fail = [], [], False

    async def post(self, payload):
        if self.fail:
            raise wa.SendError("WhatsApp API 400 (131047: Re-engagement message)")
        self.posts.append(payload)
        return {"messages": [{"id": f"wamid.out{len(self.posts)}"}]}

    async def send(self, target, body, reply_to=None):
        self.texts.append((target, body))
        return [f"wamid.t{len(self.texts)}"]


def msg_event(text_=None, *, bsuid="IN.1001", phone="919800011122", mid=None, username=None, kind="text", context=None):
    m = {"id": mid or f"wamid.in{os.urandom(4).hex()}", "timestamp": "1767000000", "type": kind}
    if bsuid:
        m["from_user_id"] = bsuid
    if phone:
        m["from"] = phone
    if kind == "text":
        m["text"] = {"body": text_}
    if context:
        m["context"] = {"id": context}
    contact = {"profile": {"name": "Test"}}
    if bsuid:
        contact["user_id"] = bsuid
    if phone:
        contact["wa_id"] = phone
    if username:
        contact["profile"]["username"] = username
    return {"object": "whatsapp_business_account", "entry": [{"id": "waba", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": "15550001234", "phone_number_id": "1111"},
        "contacts": [contact], "messages": [m]}}]}]}


def one(payload):
    return wa.events(payload)[0]


def run(coro):
    return asyncio.run(coro)


def test_basics():
    print("\nConfiguration, signatures, parsing")
    check("configured with all four settings", wa.configured())
    raw = b'{"object":"whatsapp_business_account"}'
    good = "sha256=" + hmac.new(b"app-secret", raw, hashlib.sha256).hexdigest()
    check("a correct signature passes", wa.verify_signature(raw, good))
    check("a signature over other bytes fails", not wa.verify_signature(raw + b" ", good))
    check("a missing or malformed header fails", not wa.verify_signature(raw, None) and not wa.verify_signature(raw, "md5=x"))
    check("subscription check returns the challenge", wa.verify_subscription("subscribe", "verify-me", "42") == "42")
    check("a wrong verify token is refused", wa.verify_subscription("subscribe", "nope", "42") is None)

    ev = one(msg_event("hi"))
    check("phone and BSUID both read", ev["bsuid"] == "IN.1001" and ev["phone"] == "919800011122")
    ev = one(msg_event("hi", phone=None, username="tushar"))
    check("a username user with no phone is still identified by BSUID",
          ev["bsuid"] == "IN.1001" and ev["phone"] is None and ev["username"] == "tushar")
    other = msg_event("hi")
    other["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "9999"
    check("messages to another business number are ignored", wa.events(other) == [])
    status = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "1111"}, "statuses": [{"id": "x", "status": "read"}]}}]}]}
    check("status updates are not messages", wa.events(status) == [])
    check("a payload for another product is ignored", wa.events({"object": "page", "entry": []}) == [])

    md = "## Plan\n**Call** Neha and see [notes](https://x.y)\n* one\n```\ncode **kept**\n```"
    out = wa.to_whatsapp(md)
    check("markdown becomes WhatsApp formatting",
          out.startswith("*Plan*") and "*Call*" in out and "notes (https://x.y)" in out and "- one" in out
          and "code **kept**" in out)
    parts = wa.split_message("para one. " * 300 + "\n\n" + "para two. " * 300)
    check("long replies split under the limit at a break", len(parts) >= 2 and all(len(p) <= wa.MAX_TEXT for p in parts))
    check("phone masked to the last four digits", wa.mask_phone("919800011122") == "+91 \u2022\u2022\u2022\u2022\u2022 1122")


def test_linking(SessionLocal):
    print("\nLinking")
    box = Outbox()
    code = wa.create_link_code(U)
    check("a code and a wa.me link with the message filled in",
          len(code["code"]) == 8 and code["wa_link"] == f"https://wa.me/15550001234?text=link%20{code['code']}")
    with SessionLocal() as db:
        stored = db.query(ChannelLinkCode).filter(ChannelLinkCode.user_id == U).one()
    check("only the code's hash is stored", stored.code_hash != code["code"] and code["code"] not in stored.code_hash)
    second = wa.create_link_code(U)
    with SessionLocal() as db:
        check("a new code replaces the old one", db.query(ChannelLinkCode).filter(ChannelLinkCode.user_id == U).count() == 1)

    r = run(wa.handle(one(msg_event("hello?", bsuid="IN.9", phone="910000000009")), send=box.send))
    check("an unknown sender is told how to link", r == "unlinked" and "Settings" in box.texts[-1][1])
    n = len(box.texts)
    run(wa.handle(one(msg_event("hello again", bsuid="IN.9", phone="910000000009")), send=box.send))
    check("but only once in a while", len(box.texts) == n)
    r = run(wa.handle(one(msg_event(f"link {code['code']}", bsuid="IN.9")), send=box.send))
    check("the replaced code no longer works", r == "bad code")

    r = run(wa.handle(one(msg_event(f"  Link {second['code'].lower()} ", phone=None, username="tushar")), send=box.send))
    check("linking works by BSUID alone, in any case", r == "linked" and box.texts[-1][1].startswith("Connected."))
    check("the reply went to the BSUID, as `recipient`", box.texts[-1][0] == {"recipient": "IN.1001"})
    with SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).one()
        dump = json.dumps({c.name: str(getattr(row, c.name)) for c in row.__table__.columns})
        session = db.query(ChatSession).filter(ChatSession.id == row.thread_id).first()
        codes_left = db.query(ChannelLinkCode).filter(ChannelLinkCode.user_id == U).count()
    check("nothing is stored in the clear", "IN.1001" not in dump and "919800011122" not in dump)
    check("labelled by username when the number is hidden", row.label == "@tushar")
    check("a WhatsApp chat is made for the conversation", session and session.title == "WhatsApp" and session.user_id == U)
    check("the code is used up", codes_left == 0)
    r = run(wa.handle(one(msg_event(f"link {second['code']}", bsuid="IN.7", phone="917")), send=box.send))
    check("a used code can't link another number", r == "bad code")

    code = wa.create_link_code(V)
    with SessionLocal() as db:
        db.query(ChannelLinkCode).update({ChannelLinkCode.expires_at: datetime.utcnow() - timedelta(minutes=1)})
        db.commit()
    r = run(wa.handle(one(msg_event(f"link {code['code']}", bsuid="IN.2", phone="912")), send=box.send))
    check("an expired code is refused", r == "bad code")
    for i in range(wa.LINK_TRIES_PER_HOUR):
        run(wa.handle(one(msg_event("link AAAAAAAA", bsuid="IN.3", phone="913")), send=box.send))
    r = run(wa.handle(one(msg_event("link BBBBBBBB", bsuid="IN.3", phone="913")), send=box.send))
    check("guessing codes is rate-limited per sender", r == "link rate-limited")

    r = run(wa.handle(one(msg_event("hi", phone="919800011122")), send=box.send))
    with SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).one()
        has_phone = bool(row.phone_hash)
        label = row.label
    check("when Meta later shares the number it is filled in", has_phone and label == "+91 \u2022\u2022\u2022\u2022\u2022 1122")
    with SessionLocal() as db:
        db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).update({ChannelIdentity.bsuid_hash: None})
        db.commit()
    run(wa.handle(one(msg_event("found by phone?", bsuid=None)), send=box.send))
    with SessionLocal() as db:
        check("a sender is also found by phone alone",
              db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).one().last_inbound_at is not None)
    run(wa.handle(one(msg_event("and back", bsuid="IN.1001")), send=box.send))

    code = wa.create_link_code(V)
    run(wa.handle(one(msg_event(f"link {code['code']}")), send=box.send))
    with SessionLocal() as db:
        owners = [r.user_id for r in db.query(ChannelIdentity).all()]
    check("linking a number to another account moves it (one account per number)", owners == [V])
    code = wa.create_link_code(U)
    run(wa.handle(one(msg_event(f"link {code['code']}")), send=box.send))
    with SessionLocal() as db:
        check("and back", [r.user_id for r in db.query(ChannelIdentity).all()] == [U])


def test_conversation(SessionLocal):
    print("\nConversation")
    box = Outbox()
    seen = {}

    async def fake_turn(graph, **kw):
        seen.update(kw, user=tenancy.current_user(), system=tenancy.is_system())
        yield {"type": "text", "text": "## Done\n**Saved** that."}
        yield {"type": "done"}
    import agent.turn as turn
    turn.run_turn = fake_turn
    wa.set_graph(object())
    wa._post = box.post

    async def as_system(ev):
        # The webhook runs as system; the turn must not. Real send_text, fake Cloud API.
        tenancy.set_system()
        return await wa.handle(ev)

    with SessionLocal() as db:
        thread = db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).one().thread_id
    r = run(as_system(one(msg_event("My sister's flight lands at 6", mid="wamid.A"))))
    check("a message goes to the agent", r == "replied" and seen["message"] == "My sister's flight lands at 6")
    check("as the user, not as system", seen["user"] == U and seen["system"] is False)
    check("on WhatsApp's channel, in its own chat, with no web search",
          seen["channel"] == "whatsapp" and seen["thread_id"] == thread and seen["enable_web_search"] is False)
    sent = [p for p in box.posts if p.get("type") == "text"][-1]
    check("the reply is sent in WhatsApp formatting", sent["text"]["body"] == "*Done*\n*Saved* that.")
    check("the message is marked read with a typing indicator",
          any(p.get("status") == "read" and p.get("message_id") == "wamid.A" and p.get("typing_indicator") for p in box.posts))
    n = len(box.posts)
    r = run(as_system(one(msg_event("My sister's flight lands at 6", mid="wamid.A"))))
    check("a retried webhook is handled once", r == "duplicate" and len(box.posts) == n)

    run(wa.handle(one(msg_event("help")), send=box.send))
    check("help lists what Ember does here", "remind me" in box.texts[-1][1])
    r = run(wa.handle(one(msg_event(None, kind="image")), send=box.send))
    check("non-text messages get a plain answer", r == "unsupported" and "text messages" in box.texts[-1][1])

    import agent.meeting_brief as mb

    async def fake_brief(user_id, key, now=None, with_summary=True):
        return {"title": "Weekly sync", "time": "10:00", "summary": "Bring the deck.", "last_time": None,
                "people": [{"name": "Rahul", "key": "rahul", "relation": "manager",
                            "open_commitments": [{"id": "l", "description": "Send the deck"}]},
                           {"name": "Riya K", "key": None, "match": "ambiguous", "candidates": ["Riya", "Riya S"]}]}
    mb_next, mb_get = mb.next_key, mb.get_brief
    mb.next_key, mb.get_brief = (lambda user_id, now=None, days=7: "k1"), fake_brief
    run(wa.handle(one(msg_event("brief")), send=box.send))
    t = box.texts[-1][1]
    check("'brief' answers with the next meeting", t.startswith("*Weekly sync* at 10:00") and "manager" in t
          and "send the deck" in t and "Riya K? (could be Riya or Riya S)" in t)
    mb.next_key, mb.get_brief = mb_next, mb_get

    from agent import graph
    names = {t.name for t in graph.resolve_tools({"configurable": {"user_id": U, "channel": "whatsapp"}})}
    check("WhatsApp gets only reminders, decisions and briefs", names == {"set_reminder", "log_decision", "meeting_brief"})
    check("the prompt keeps it to the user's own life", "Ember app can help with the rest" in wa.prompt_line())
    os.environ["WHATSAPP_SCOPE"] = "open"
    check("WHATSAPP_SCOPE=open drops that line", "help with the rest" not in wa.prompt_line())
    os.environ.pop("WHATSAPP_SCOPE")

    out = graph.log_decision.invoke({"decision": "Take the Pune offer", "why": "closer to family", "review_in_days": 14},
                                    config={"configurable": {"user_id": U}})
    with SessionLocal() as db:
        d = db.query(Decision).filter(Decision.user_id == U).first()
    check("log_decision records it in the Decision Journal",
          d and d.title == "Take the Pune offer" and "closer to family" in (d.context or "") and "14 days" in out)

    r = run(wa.handle(one(msg_event("disconnect")), send=box.send))
    with SessionLocal() as db:
        gone = db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).count() == 0
    check("'disconnect' unlinks the number", r == "unlinked by user" and gone)
    code = wa.create_link_code(U)
    run(wa.handle(one(msg_event(f"link {code['code']}")), send=box.send))


def test_number_change(SessionLocal):
    print("\nNumber changes")
    box = Outbox()
    changed = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "1111"}, "messages": [{"id": "wamid.sys1", "type": "system", "system": {
            "type": "user_changed_number", "body": "User changed number", "wa_id": "919700000000",
            "user_id": "IN.2002", "previous_user_id": "IN.1001"}}]}}]}]}
    check("a number change is recognised", run(wa.handle(one(changed), send=box.send)) == "number changed")
    run(wa.handle(one(msg_event("new number here", bsuid="IN.2002", phone="919700000000")), send=box.send))
    with SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).one()
    check("the link follows the new BSUID and number",
          row.bsuid_hash == wa.id_hash("IN.2002") and row.phone_hash == wa.id_hash("919700000000"))
    hidden = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "1111"}, "messages": [{"id": "wamid.sys2", "type": "system", "system": {
            "type": "user_changed_user_id", "body": "User changed from IN.2002 to IN.3003"}}]}}]}]}
    run(wa.handle(one(hidden), send=box.send))
    with SessionLocal() as db:
        row = db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).one()
    check("a BSUID-only change (from the body) is followed, and the old number dropped",
          row.bsuid_hash == wa.id_hash("IN.3003") and row.phone_hash is None)
    run(wa.handle(one(msg_event("hi", bsuid="IN.3003", phone="919700000000")), send=box.send))


def test_notifications(SessionLocal):
    print("\nNotifications")
    box = Outbox()
    wa._post = box.post
    now = datetime.utcnow()

    def set_inbound(t):
        with SessionLocal() as db:
            db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).update({ChannelIdentity.last_inbound_at: t})
            db.commit()

    set_inbound(now - timedelta(hours=1))
    r = run(wa.deliver(U, "reminder", "Reminder", "Call Neha"))
    check("inside the 24-hour window a reminder goes as text", r == "sent" and box.posts[-1]["text"]["body"] == "*Reminder*\nCall Neha")
    check("to the phone number when known", box.posts[-1].get("to") == "919700000000" and "recipient" not in box.posts[-1])
    set_inbound(now - timedelta(hours=25))
    check("outside it, with no template, it stays in the app", run(wa.deliver(U, "reminder", "Reminder", "Call Neha")) == "window closed")
    os.environ["WHATSAPP_TEMPLATE"] = "ember_reminder"
    r = run(wa.deliver(U, "reminder", "Reminder", "Call Neha"))
    p = box.posts[-1]
    check("with a template it goes as the approved template",
          r == "sent template" and p["type"] == "template" and p["template"]["name"] == "ember_reminder"
          and [x["text"] for x in p["template"]["components"][0]["parameters"]] == ["Reminder", "Call Neha"])
    os.environ.pop("WHATSAPP_TEMPLATE")
    set_inbound(now - timedelta(hours=1))
    wa.update_prefs(U, reminders_enabled=False)
    check("reminders can be kept off WhatsApp", run(wa.deliver(U, "digest", "Today", "x")) == "off")
    check("briefs are a separate choice", run(wa.deliver(U, "brief", "In 10 min: sync", "x")) == "sent")
    wa.update_prefs(U, reminders_enabled=True, briefs_enabled=False)
    check("and can be off too", run(wa.deliver(U, "followup", "How did it go?", "x")) == "off")
    wa.update_prefs(U, briefs_enabled=True)
    check("a user without WhatsApp is skipped", run(wa.deliver(V, "reminder", "R", "x")) == "not linked")
    box.fail = True
    check("a Cloud API error never raises", run(wa.deliver(U, "reminder", "R", "x")) == "failed")
    box.fail = False

    pushed, delivered = [], []

    async def push(user_id, payload, urgency):
        pushed.append(payload)
        return 1

    async def deliver(user_id, kind, title, body, url, brief_key=None):
        delivered.append((kind, title, brief_key))
        return "sent"
    note = run(reminders.notify(U, "followup", "How did sync go?", "Anything?", "/today?brief=k1", send=push,
                                brief_key="k1", whatsapp=deliver))
    check("notify sends to the app, push and WhatsApp, with the meeting's key",
          pushed and delivered == [("followup", "How did sync go?", "k1")] and note["whatsapp"] == "sent")
    run(reminders.notify(U, "reminder", "Reminder", "x", "/commitments", "loop-1", send=push, whatsapp=deliver))
    check("the older positional call (loop id sixth) still works", pushed[-1]["tag"] == "loop-1")

    print("\nAfter-meeting replies")
    with SessionLocal() as db:
        db.add(CalendarEvent(id="ev", user_id=U, feed_id="f", title="Weekly sync", starts_at=now - timedelta(hours=1),
                             ends_at=now - timedelta(minutes=30), all_day=False, occurrence_key="k-sync"))
        db.commit()
    r = run(wa.deliver(U, "followup", "How did Weekly sync go?", "Anything worth remembering?", "/today?brief=k-sync",
                       brief_key="k-sync"))
    out_id = f"wamid.out{len(box.posts)}"
    check("the question asks for a reply", r == "sent" and "Reply to this message" in box.posts[-1]["text"]["body"])
    captured = []

    async def fake_extract(text_, user_id, **kw):
        captured.append(text_)
        return {}
    import agent.extractor as extractor
    extractor.extract_memories_background = fake_extract
    r = run(wa.handle(one(msg_event("Rahul approved the budget", phone="919700000000", bsuid="IN.3003", context=out_id)),
                      send=box.send))
    with SessionLocal() as db:
        note = db.query(MeetingBrief).filter(MeetingBrief.occurrence_key == "k-sync").one().note
    check("a reply to it becomes the meeting's note", r == "note" and note == "Rahul approved the budget")
    check("and is learned from", captured and "Weekly sync" in captured[-1] and "approved the budget" in captured[-1])
    check("the user is told where it went", "Saved as your note for Weekly sync" in box.texts[-1][1])
    r = run(wa.handle(one(msg_event("unrelated", phone="919700000000", bsuid="IN.3003", context="wamid.other")), send=box.send))
    check("a reply to any other message is a normal message", r == "replied")


def test_endpoints(SessionLocal):
    print("\nEndpoints")
    client = TestClient(main.app)
    main.app.dependency_overrides[get_current_user] = lambda: U
    s = client.get("/channels/whatsapp").json()
    check("status: configured, linked, masked label, window",
          s["configured"] and s["linked"]["label"] == "+91 \u2022\u2022\u2022\u2022\u2022 0000" and s["number"] == "+15550001234")
    r = client.put("/channels/whatsapp", json={"briefs_enabled": False})
    check("prefs save", r.status_code == 200 and r.json()["linked"]["briefs_enabled"] is False)
    r = client.post("/channels/whatsapp/link")
    check("a link code", r.status_code == 200 and r.json()["code"])
    check("export lists the link (label only)", json.loads(client.get("/export/data").content)["whatsapp"]["linked"].startswith("+91"))
    check("privacy says where WhatsApp messages go", any(p["what"] == "WhatsApp" for p in client.get("/privacy").json()["processing"]))

    check("webhook verification answers Meta's challenge",
          client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "777"}).text == "777")
    check("a wrong verify token is 403",
          client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "x", "hub.challenge": "1"}).status_code == 403)
    body = json.dumps(msg_event("hello", bsuid="IN.555", phone="915")).encode()
    check("an unsigned webhook is 401", client.post("/webhooks/whatsapp", content=body).status_code == 401)
    sig = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    r = client.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": sig})
    check("a signed webhook is accepted at once", r.status_code == 200 and r.json() == {"ok": True})

    r = client.delete("/channels/whatsapp")
    check("unlink", r.status_code == 200 and r.json()["linked"] is None)
    check("prefs without a link is 404", client.put("/channels/whatsapp", json={"briefs_enabled": True}).status_code == 404)
    for k in ENV:
        os.environ.pop(k)
    check("without configuration, no link codes", client.post("/channels/whatsapp/link").status_code == 503)
    check("and the webhook isn't there", client.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": sig}).status_code == 404)
    check("delivery says so", run(wa.deliver(U, "reminder", "R", "x")) == "not configured")
    os.environ.update(ENV)

    code = wa.create_link_code(U)
    run(wa.handle(one(msg_event(f"link {code['code']}")), send=Outbox().send))
    client.delete("/users/me")
    with SessionLocal() as db:
        left = db.query(ChannelIdentity).filter(ChannelIdentity.user_id == U).count()
    check("deleting the account removes the link", left == 0)
    main.app.dependency_overrides.clear()


if __name__ == "__main__":
    SessionLocal, engine = install()
    test_basics()
    test_linking(SessionLocal)
    test_conversation(SessionLocal)
    test_number_change(SessionLocal)
    test_notifications(SessionLocal)
    test_endpoints(SessionLocal)
    print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'ALL PASSED'}")
    raise SystemExit(1 if FAILURES else 0)
