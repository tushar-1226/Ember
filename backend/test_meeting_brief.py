"""
Tests for meeting briefs (agent/meeting_brief.py) and the calendar data
they need (agent/calendar_feeds.py).

What must hold: an occurrence keeps its key across syncs; attendee emails
are never stored, and the user is never listed as their own attendee; a
name that fits two people is shown as a question, never guessed; a brief
leaves out what the user asked Ember to keep quiet; the summary is cached
while its facts are unchanged and the brief works without a model; a brief
and an after-meeting question go out at most once each, only for meetings
with someone Ember knows, and only as the user's settings allow; notes are
covered by forget-topic, export and account deletion.

Runs against SQLite. No Postgres, no network, no real model.
"""
import asyncio
import json
import os
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-meeting-briefs-0123"

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import (
    Base, CalendarEvent, CalendarFeed, Decision, MeetingBrief, Notification, OpenLoop, ReminderSettings,
    SemanticFact, User,
)
import main
import agent.calendar_feeds as cf
import agent.extractor as extractor
import agent.meeting_brief as mb
import agent.models as models
import agent.people as people
import agent.privacy as privacy
import agent.reminders as reminders
from agent.auth import get_current_user

U = "brief-user"
OTHER = "other-user"
FAILURES = []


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
        conn.execute(text("CREATE TABLE document_chunks (id TEXT PRIMARY KEY, user_id TEXT, created_at TIMESTAMP)"))
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, cf, people, privacy, reminders):
        mod.SessionLocal = SessionLocal
    return SessionLocal


ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VEVENT
UID:sync@test
DTSTART:20270104T100000Z
DTEND:20270104T103000Z
RRULE:FREQ=WEEKLY;COUNT=3
SUMMARY:Weekly sync
ORGANIZER;CN=Me Myself:mailto:me@example.com
ATTENDEE;CN=Rahul Mehta;PARTSTAT=ACCEPTED:mailto:Rahul.Mehta@example.com
ATTENDEE;CN=Board Room;CUTYPE=ROOM:mailto:room@example.com
ATTENDEE;CN=Sam Declined;PARTSTAT=DECLINED:mailto:sam@example.com
ATTENDEE:mailto:priya.shah@example.com
ATTENDEE;CN=me@example.com:mailto:me@example.com
END:VEVENT
BEGIN:VEVENT
UID:sync@test
RECURRENCE-ID:20270111T100000Z
DTSTART:20270111T150000Z
DTEND:20270111T153000Z
SUMMARY:Weekly sync (moved)
END:VEVENT
END:VCALENDAR
"""


def fact(db, id, text_, entity, user=U, days=3, **kw):
    t = datetime.utcnow() - timedelta(days=days)
    db.add(SemanticFact(id=id, user_id=user, fact=text_, category="people", entity=entity, entity_type="person",
                        confidence=1.0, strength=1.0, timestamp=t, created_at=t, last_accessed=t, status="active", **kw))


def event(db, id, key, title, starts, minutes=30, attendees=None, uid=None, user=U):
    db.add(CalendarEvent(id=id, user_id=user, feed_id="feed", title=title, starts_at=starts,
                         ends_at=starts + timedelta(minutes=minutes), all_day=False, occurrence_key=key,
                         uid=uid, attendees=attendees))


class FakeLLM:
    def __init__(self, reply="You promised Rahul the deck; ask about his trip.", fail=False):
        self.reply, self.fail, self.calls, self.inputs = reply, fail, 0, []

    async def ainvoke(self, messages):
        self.calls += 1
        self.inputs.append(messages[-1].content)
        if self.fail:
            raise RuntimeError("model down")
        return type("R", (), {"content": self.reply})()


def use_llm(fake):
    models.background_llm = lambda temperature=0.0: fake
    return fake


def test_calendar_parse(SessionLocal):
    print("\nCalendar: keys and attendees")
    now = datetime(2027, 1, 1)
    _, events = cf.parse(ICS, "UTC", now)
    check("three occurrences, one of them moved", len(events) == 3 and events[1]["title"] == "Weekly sync (moved)")
    first = events[0]
    names = [a["name"] for a in first["attendees"]]
    check("attendee names from CN, or the email's local part", "Rahul Mehta" in names and "Priya Shah" in names)
    check("rooms and people who declined are left out", "Board Room" not in names and "Sam Declined" not in names)
    check("an email address never reaches the stored data",
          "@" not in json.dumps(first["attendees"]) and all(len(a["email_hash"]) == 32 for a in first["attendees"]))
    check("the same email hashes the same whatever its case",
          cf.email_hash("Rahul.Mehta@example.com") == cf.email_hash("rahul.mehta@EXAMPLE.com"))
    check("the moved occurrence keeps its original start for its key",
          events[1]["original_start"] == datetime(2027, 1, 11, 10, 0) and events[1]["starts_at"] == datetime(2027, 1, 11, 15, 0))

    with SessionLocal() as db:
        db.add(User(id=U, email="me@example.com", password_hash="x"))
        db.add(CalendarFeed(id="feed-x", user_id=U, label="Work", url_encrypted="x"))
        cf._store_events(db, U, "feed-x", events)
        db.commit()
        rows = db.query(CalendarEvent).filter(CalendarEvent.feed_id == "feed-x").order_by(CalendarEvent.starts_at).all()
        keys1 = [r.occurrence_key for r in rows]
        stored = [a["name"] for a in rows[0].attendees]
        uid = rows[0].uid
    check("the user is never their own attendee (by email, under any name)", "Me Myself" not in stored and len(stored) == 2)
    check("the series UID is kept", uid == "sync@test")
    _, again = cf.parse(ICS, "UTC", now + timedelta(hours=1))
    with SessionLocal() as db:
        cf._store_events(db, U, "feed-x", again)
        db.commit()
        keys2 = [r.occurrence_key for r in db.query(CalendarEvent).filter(CalendarEvent.feed_id == "feed-x")
                 .order_by(CalendarEvent.starts_at).all()]
    check("occurrence keys survive a resync, though row ids don't", keys1 == keys2 and len(set(keys1)) == 3)
    check("another feed gives other keys", cf.occurrence_key("feed-y", "sync@test", datetime(2027, 1, 4, 10)) not in keys1)
    with SessionLocal() as db:
        db.query(CalendarEvent).filter(CalendarEvent.feed_id == "feed-x").delete()
        db.commit()


def test_matching():
    print("\nMatching attendees to people")
    index = {
        "rahul": {"name": "Rahul", "facts": []},
        "riya": {"name": "Riya", "facts": []},
        "riya sharma": {"name": "Riya Sharma", "facts": []},
        "kabir": {"name": "Kabir", "facts": []},
        "mom": {"name": "Mom", "facts": []},
    }
    att = lambda *n: [{"name": x, "email_hash": ""} for x in n]
    m = mb.match_people("Planning", att("Rahul Mehta"), index)
    check("a first name that is one person's name matches", m[0]["key"] == "rahul" and m[0]["match"] == "first_name")
    m = mb.match_people("Planning", att("Riya Sharma"), index)
    check("a full name match wins over a shared first name", m[0]["key"] == "riya sharma" and m[0]["match"] == "name")
    m = mb.match_people("Planning", att("Riya Kapoor"), index)
    check("a first name two people share is never guessed",
          m[0]["key"] is None and m[0]["match"] == "ambiguous" and sorted(m[0]["candidates"]) == ["Riya", "Riya Sharma"])
    m = mb.match_people("Coffee with Kabir", [], index)
    check("a name in the title matches", [x["key"] for x in m] == ["kabir"] and m[0]["match"] == "title")
    m = mb.match_people("Riya catch-up", [], index)
    check("but not a first name two people share", all(x["key"] not in ("riya sharma",) for x in m)
          and [x["key"] for x in m] == ["riya"])
    m = mb.match_people("Call with Rahul", att("Rahul Mehta"), index)
    check("one person matched by attendee and title is listed once", [x["key"] for x in m] == ["rahul"])
    m = mb.match_people("Standup", att("Zed Unknown"), index)
    check("an unknown attendee is listed by name only", m == [{"attendee": "Zed Unknown", "key": None, "match": None, "candidates": []}])
    m = mb.match_people("Mommy and me class", [], index)
    check("whole words only ('Mommy' is not 'Mom')", m == [])


def test_build_and_summary(SessionLocal):
    print("\nThe brief")
    now = datetime.utcnow()
    with SessionLocal() as db:
        fact(db, "r1", "Rahul is the user's manager", "Rahul")
        fact(db, "r2", "Rahul is travelling to Goa next week", "Rahul", days=1)
        fact(db, "r3", "Rahul's divorce is hard on him", "Rahul", no_resurface=True)
        fact(db, "r4", "Rahul's birthday is on " + (now + timedelta(days=5)).strftime("%d %B"), "Rahul")
        fact(db, "x1", "Rahul is someone else's", "Rahul", user=OTHER)
        db.add(OpenLoop(id="l1", user_id=U, description="Send Rahul the Q1 deck", status="open", stated_at=now))
        db.add(OpenLoop(id="l2", user_id=U, description="Send Rahul the old deck", status="done", stated_at=now))
        db.add(Decision(id="d1", user_id=U, title="Whether to ask Rahul for a promotion", status="open", memory_fact_ids=[]))
        event(db, "e1", "k-now", "Weekly sync", now + timedelta(minutes=10),
              attendees=[{"name": "Rahul Mehta", "email_hash": "h1"}, {"name": "Zed Unknown", "email_hash": "h2"}],
              uid="sync@test")
        db.add(MeetingBrief(id="b-old", user_id=U, occurrence_key="k-old", series_uid="sync@test", title="Weekly sync",
                            starts_at=now - timedelta(days=7), note="Rahul wants the budget numbers by Friday"))
        db.add(MeetingBrief(id="b-older", user_id=U, occurrence_key="k-older", series_uid="sync@test", title="Weekly sync",
                            starts_at=now - timedelta(days=14), note="Older note"))
        db.add(MeetingBrief(id="b-otheruser", user_id=OTHER, occurrence_key="k-x", series_uid="sync@test", title="Weekly sync",
                            starts_at=now - timedelta(days=1), note="Not yours"))
        db.commit()

    b = mb.build(U, "k-now", now)
    rahul = next(p for p in b["people"] if p.get("key") == "rahul")
    check("the known attendee is matched, the unknown one listed", [p["name"] for p in b["people"]] == ["Rahul", "Zed Unknown"])
    check("relation comes through", rahul["relation"] == "manager")
    check("newest facts first", rahul["facts"][0].startswith("Rahul is travelling"))
    check("a fact the user asked to keep quiet is left out", not any("divorce" in f for f in rahul["facts"]))
    check("only this user's facts", not any("someone else" in f for f in rahul["facts"]))
    check("open commitments naming them, not done ones",
          [c["description"] for c in rahul["open_commitments"]] == ["Send Rahul the Q1 deck"])
    check("open decisions naming them", [d["title"] for d in rahul["decisions"]] == ["Whether to ask Rahul for a promotion"])
    check("a birthday within two weeks", rahul["birthday"] and rahul["birthday"]["days_until"] == 5)
    check("the note from the last time this series met (the latest, and only this user's)",
          b["last_time"] and b["last_time"]["note"] == "Rahul wants the budget numbers by Friday")
    check("not ended yet", b["ended"] is False)
    check("worth sending", mb.meaningful(b))
    check("unknown key gives None", mb.build(U, "nope", now) is None)
    check("another user's key gives None", mb.build(OTHER, "k-now", now) is None)

    with SessionLocal() as db:
        event(db, "e-title", "k-title", "Weekly sync", now + timedelta(days=7), uid="different-uid")
        event(db, "e-lunch", "k-lunch", "Lunch", now + timedelta(hours=2))
        db.commit()
    check("a past note is also found by the same title in another series",
          mb.build(U, "k-title", now)["last_time"]["note"].startswith("Rahul wants"))
    check("a meeting with nobody Ember knows isn't worth sending", not mb.meaningful(mb.build(U, "k-lunch", now)))

    text_ = mb.notes_text(b)
    check("notes for the model hold the facts and leave out the quiet one",
          "travelling to Goa" in text_ and "divorce" not in text_ and "Zed Unknown: nothing known yet" in text_)

    fake = use_llm(FakeLLM())
    full = asyncio.run(mb.get_brief(U, "k-now", now))
    check("the summary comes from the model", full["summary"] == fake.reply and fake.calls == 1)
    asyncio.run(mb.get_brief(U, "k-now", now))
    check("and is cached while the facts are unchanged", fake.calls == 1)
    with SessionLocal() as db:
        fact(db, "r5", "Rahul just got promoted", "Rahul", days=0)
        db.commit()
    asyncio.run(mb.get_brief(U, "k-now", now))
    check("a new fact means a new summary", fake.calls == 2)
    lunch = asyncio.run(mb.get_brief(U, "k-lunch", now))
    check("no model call for a meeting with nothing to say", fake.calls == 2 and lunch["summary"] is None)
    use_llm(FakeLLM(fail=True))
    with SessionLocal() as db:
        fact(db, "r6", "Rahul likes filter coffee", "Rahul", days=0)
        db.commit()
    down = asyncio.run(mb.get_brief(U, "k-now", now))
    check("with the model down the brief still works, without a summary", down["summary"] is None and down["people"])
    use_llm(FakeLLM())

    check("next_key finds the next meeting", mb.next_key(U, now) == "k-now")
    check("next_key is per user", mb.next_key(OTHER, now) is None)


def test_notes_and_endpoints(SessionLocal):
    print("\nNotes and endpoints")
    captured = []

    async def fake_extract(text_, user_id, **kw):
        captured.append((text_, user_id, kw))
        return {}
    extractor.extract_memories_background = fake_extract
    client = TestClient(main.app)
    main.app.dependency_overrides[get_current_user] = lambda: U

    r = client.get("/calendar/briefs/k-now")
    check("GET brief", r.status_code == 200 and r.json()["title"] == "Weekly sync" and r.json()["summary"])
    check("GET brief without the summary", client.get("/calendar/briefs/k-now?summary=false").json()["summary"] is None)
    check("unknown key is 404", client.get("/calendar/briefs/nope").status_code == 404)
    check("GET next brief", client.get("/calendar/briefs/next").json()["key"] == "k-now")

    r = client.put("/calendar/briefs/k-now/note", json={"note": "Rahul agreed to the new timeline"})
    check("PUT note", r.status_code == 200 and r.json()["note"] == "Rahul agreed to the new timeline")
    check("the note goes to the memory extractor, with the meeting and people named",
          captured and "Weekly sync" in captured[-1][0] and "Rahul" in captured[-1][0]
          and "agreed to the new timeline" in captured[-1][0] and captured[-1][1] == U
          and captured[-1][2].get("update_profile") is False)
    check("and shows on the brief", client.get("/calendar/briefs/k-now?summary=false").json()["note"].startswith("Rahul agreed"))
    n = len(captured)
    r = client.put("/calendar/briefs/k-now/note", json={"note": "  "})
    check("an empty note clears it, and nothing is extracted", r.json()["note"] is None and len(captured) == n)
    check("a note on an unknown key is 404", client.put("/calendar/briefs/nope/note", json={"note": "x"}).status_code == 404)
    client.put("/calendar/briefs/k-now/note", json={"note": "Rahul agreed to the new timeline"})

    main.app.dependency_overrides[get_current_user] = lambda: OTHER
    check("another user can't read it", client.get("/calendar/briefs/k-now").status_code == 404)
    check("or write a note on it", client.put("/calendar/briefs/k-now/note", json={"note": "x"}).status_code == 404)

    main.app.dependency_overrides[get_current_user] = lambda: U
    r = client.put("/reminders/settings", json={"brief_lead_minutes": 30, "followup_enabled": False})
    check("brief settings save", r.status_code == 200 and r.json()["brief_lead_minutes"] == 30 and r.json()["followup_enabled"] is False)
    check("a lead outside the choices is refused", client.put("/reminders/settings", json={"brief_lead_minutes": 7}).status_code == 400)
    client.put("/reminders/settings", json={"brief_lead_minutes": 15, "followup_enabled": True})

    agenda = client.get("/calendar/agenda?days=8").json()
    ev = next((e for e in agenda["events"] if e["title"] == "Weekly sync"), None)
    check("agenda events carry their brief key and attendee names",
          ev and ev["key"] in ("k-now", "k-title") and isinstance(ev["attendees"], list))

    m = privacy.topic_matches(U, "timeline")
    check("forget-topic preview finds meeting notes", len(m["notes"]) == 1)
    check("privacy summary counts notes", client.get("/privacy").json()["counts"]["meeting_notes"] >= 1)
    export = json.loads(client.get("/export/data").content)
    check("export includes meeting notes", any(n["note"] == "Rahul agreed to the new timeline" for n in export["meeting_notes"]))
    r = privacy.forget_topic(U, "timeline")
    check("forgetting the topic clears the note", r["notes"] == 1 and mb.build(U, "k-now")["note"] is None)
    main.app.dependency_overrides.clear()


def test_sweep(SessionLocal):
    print("\nSending")
    pushed = []

    async def send(user_id, payload, urgency):
        pushed.append((user_id, payload))
        return 0
    use_llm(FakeLLM("Ask Rahul about Goa."))
    now = datetime.utcnow()
    with SessionLocal() as db:
        db.query(CalendarEvent).delete()
        db.query(Notification).delete()
        event(db, "s1", "s-soon", "Weekly sync", now + timedelta(minutes=12),
              attendees=[{"name": "Rahul", "email_hash": ""}], uid="sync@test")
        event(db, "s2", "s-later", "Rahul 1:1", now + timedelta(minutes=50))
        event(db, "s3", "s-nobody", "Lunch", now + timedelta(minutes=5))
        event(db, "s4", "s-done", "Coffee with Rahul", now - timedelta(minutes=40), minutes=30)
        event(db, "s5", "s-long-ago", "Coffee with Rahul", now - timedelta(hours=6), minutes=30)
        event(db, "s6", "s-noted", "Rahul review", now - timedelta(minutes=45), minutes=30)
        db.add(MeetingBrief(id="b-noted", user_id=U, occurrence_key="s-noted", title="Rahul review", note="Went fine"))
        db.commit()

    r = asyncio.run(reminders.sweep_once(now, send=send))
    titles = [p["title"] for _, p in pushed]
    check("a brief goes out for a meeting within the lead time with someone Ember knows",
          any(t.startswith("In 12 min: Weekly sync") for t in titles))
    brief_push = next(p for _, p in pushed if p["title"].startswith("In 12 min"))
    check("its body is the summary, and it links to the brief",
          brief_push["body"] == "Ask Rahul about Goa." and brief_push["url"] == "/today?brief=s-soon")
    check("not for one beyond the lead time", not any("Rahul 1:1" in t for t in titles))
    check("not for a meeting with nobody Ember knows", not any("Lunch" in t for t in titles))
    check("a follow-up after a meeting that just ended", "How did Coffee with Rahul go?" in titles)
    check("not hours later", sum(t == "How did Coffee with Rahul go?" for t in titles) == 1)
    check("not when the user already wrote a note", not any("Rahul review" in t for t in titles))
    check("counts", r.get("briefs") == 1 and r.get("followups") == 1)
    with SessionLocal() as db:
        kinds = sorted(n.kind for n in db.query(Notification).filter(Notification.user_id == U).all())
    check("both are in-app notifications too", kinds == ["brief", "followup"])

    pushed.clear()
    asyncio.run(reminders.sweep_once(now + timedelta(seconds=30), send=send))
    check("nothing is sent twice", pushed == [])

    asyncio.run(reminders.sweep_once(now + timedelta(minutes=36), send=send))
    check("the later one goes when its time comes", any(p["title"].startswith("In 14 min: Rahul 1:1") for _, p in pushed))

    pushed.clear()
    with SessionLocal() as db:
        event(db, "s7", "s-off", "Rahul again", now + timedelta(minutes=10))
        event(db, "s8", "s-off-done", "Rahul once more", now - timedelta(minutes=10), minutes=5)
        db.commit()
    reminders.save_settings(U, brief_lead_minutes=0, followup_enabled=False)
    asyncio.run(reminders.sweep_once(now, send=send))
    check("lead 0 and follow-ups off send nothing", pushed == [])
    reminders.save_settings(U, brief_lead_minutes=15, followup_enabled=True, enabled=False)
    asyncio.run(reminders.sweep_once(now, send=send))
    check("with reminders switched off nothing is sent", pushed == [])
    reminders.save_settings(U, enabled=True)
    use_llm(FakeLLM(fail=True))
    asyncio.run(reminders.sweep_once(now, send=send))
    p = next((p for _, p in pushed if "Rahul again" in p["title"]), None)
    check("with the model down the brief still goes, with a plain body", p and p["body"].startswith("With Rahul"))


def test_account_and_tools(SessionLocal):
    print("\nAccount, MCP and chat")
    from agent import mcp_server
    use_llm(FakeLLM())
    caller = mcp_server.Caller(U, "mcp_read", "Claude")
    out = asyncio.run(mcp_server._get_meeting_brief(caller, {}))
    check("MCP get_meeting_brief defaults to the next meeting", out["brief"] and "event_id" not in out["brief"])
    out = asyncio.run(mcp_server._get_meeting_brief(mcp_server.Caller(OTHER, "mcp_read", "x"), {}))
    check("with no meeting it says so", out["brief"] is None and "No meeting" in out["note"])
    try:
        asyncio.run(mcp_server._get_meeting_brief(caller, {"meeting": "nope"}))
        check("an unknown key is a tool error", False)
    except mcp_server.ToolError:
        check("an unknown key is a tool error", True)
    check("get_meeting_brief is read-only", next(t for t in mcp_server.TOOLS if t["name"] == "get_meeting_brief")["annotations"]["readOnlyHint"])

    from agent import graph
    names = lambda cfg: {t.name for t in graph.resolve_tools({"configurable": cfg})}
    check("chat has the meeting_brief tool", "meeting_brief" in names({"user_id": U}))
    check("but not when answering as of a past date", "meeting_brief" not in names({"user_id": U, "as_of": datetime(2026, 1, 1)}))
    reply = asyncio.run(graph.meeting_brief.ainvoke({}, config={"configurable": {"user_id": U}}))
    check("the chat tool returns the next meeting's brief as notes (Lunch, with nobody known)",
          reply.startswith("Meeting: Lunch") and "no one Ember knows" in reply)

    client = TestClient(main.app)
    main.app.dependency_overrides[get_current_user] = lambda: U
    client.delete("/users/me")
    with SessionLocal() as db:
        left = db.query(MeetingBrief).filter(MeetingBrief.user_id == U).count()
    check("deleting the account deletes its briefs and notes", left == 0)
    main.app.dependency_overrides.clear()


if __name__ == "__main__":
    SessionLocal = install_db()
    test_calendar_parse(SessionLocal)
    test_matching()
    test_build_and_summary(SessionLocal)
    test_notes_and_endpoints(SessionLocal)
    test_sweep(SessionLocal)
    test_account_and_tools(SessionLocal)
    print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'ALL PASSED'}")
    raise SystemExit(1 if FAILURES else 0)
