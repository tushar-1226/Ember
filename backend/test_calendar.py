"""
Tests for calendars by iCal link, both ways.

In: only https links to public addresses are fetched, redirects included,
within a size limit; the link is stored encrypted; repeating events are
expanded, cancelled ones skipped, times put in the user's zone and all-day
events kept as dates. A failed sync keeps the last good events. Events reach
Today's agenda, the morning summary, the weekly review and the chat.

Out: the commitments feed is valid iCalendar, carries due dates and
reminders, works only with the current token, and stops when turned off.
"""
import asyncio
import os
import uuid
from datetime import date, datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["AUTH_SECRET"] = "test-secret-for-calendar-checks-0123"

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import (
    ChatMessage, ChatSession, Decision, SemanticFact, WeeklyReflection, WellbeingCheckin,
    Base, CalendarEvent, CalendarExport, CalendarFeed, Notification, OpenLoop, PushSubscription, ReminderSettings,
    ServerKey, User, WeeklyReview,
)
import main
import agent.calendar_feeds as cf
import agent.open_loops as open_loops
import agent.push as push
import agent.reminders as reminders
import agent.weekly_review as wr
from agent.auth import get_current_user

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def raises(fn, *a, **k):
    try:
        r = fn(*a, **k)
        if asyncio.iscoroutine(r):
            asyncio.run(r)
        return None
    except cf.FeedError as e:
        return str(e)


IST = "Asia/Kolkata"
NOW = datetime(2026, 12, 24, 4, 0)  # Thursday 09:30 in Kolkata

ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
X-WR-CALNAME:Work
BEGIN:VTIMEZONE
TZID:Asia/Kolkata
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0530
TZOFFSETTO:+0530
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:standup@test
DTSTART;TZID=Asia/Kolkata:20261221T100000
DTEND;TZID=Asia/Kolkata:20261221T101500
RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR
EXDATE;TZID=Asia/Kolkata:20261225T100000
SUMMARY:Standup
LOCATION:Room 4
END:VEVENT
BEGIN:VEVENT
UID:holiday@test
DTSTART;VALUE=DATE:20261225
DTEND;VALUE=DATE:20261226
SUMMARY:Christmas
END:VEVENT
BEGIN:VEVENT
UID:ny@test
DTSTART:20261224T150000Z
DTEND:20261224T160000Z
SUMMARY:Call with New York\\, Sam
END:VEVENT
BEGIN:VEVENT
UID:gym@test
DTSTART:20261224T070000
DURATION:PT1H
SUMMARY:Gym
END:VEVENT
BEGIN:VEVENT
UID:cancelled@test
DTSTART:20261224T120000Z
DTEND:20261224T130000Z
STATUS:CANCELLED
SUMMARY:Cancelled meeting
END:VEVENT
BEGIN:VEVENT
UID:far@test
DTSTART:20270601T120000Z
DTEND:20270601T130000Z
SUMMARY:Far away
END:VEVENT
BEGIN:VEVENT
UID:nextweek@test
DTSTART:20261229T053000Z
DTEND:20261229T063000Z
SUMMARY:Board meeting
END:VEVENT
END:VCALENDAR
"""


def run():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[t.__table__ for t in (
        User, OpenLoop, ReminderSettings, Notification, PushSubscription, ServerKey, WeeklyReview,
        CalendarFeed, CalendarEvent, CalendarExport,
        ChatMessage, ChatSession, Decision, SemanticFact, WeeklyReflection, WellbeingCheckin,
    )])
    SessionLocal = sessionmaker(bind=engine)
    import agent.decisions as decisions
    import agent.reflection as reflection
    for mod in (database, main, open_loops, reminders, push, wr, cf, decisions, reflection):
        mod.SessionLocal = SessionLocal

    def new_user(tz=IST):
        uid = f"u-{uuid.uuid4().hex[:8]}"
        with SessionLocal() as db:
            db.add(User(id=uid, email=f"{uid}@example.com", password_hash="x"))
            db.commit()
        if tz:
            reminders.save_settings(uid, timezone=tz)
        return uid

    print("1. Links")
    check("webcal becomes https", cf.normalize_url(" webcal://cal.example.com/a.ics ") == "https://cal.example.com/a.ics")
    check("http refused", raises(cf.normalize_url, "http://cal.example.com/a.ics") is not None)
    check("not a URL refused", raises(cf.normalize_url, "my calendar") is not None)
    check("credentials in the link refused", raises(cf.normalize_url, "https://u:p@cal.example.com/a.ics") is not None)
    check("very long refused", raises(cf.normalize_url, "https://cal.example.com/" + "a" * 2100) is not None)
    for ip, ok in [("8.8.8.8", True), ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.1.5", False),
                   ("169.254.169.254", False), ("::1", False), ("::ffff:127.0.0.1", False), ("100.64.0.1", False),
                   ("2001:4860:4860::8888", True)]:
        check(f"{ip} {'public' if ok else 'refused'}", cf._public(ip) == ok)
    check("a name resolving to this machine is refused", raises(cf._check_host, "localhost", 443) is not None)

    print("2. Fetching")
    routes = {}
    real_client = httpx.AsyncClient

    def handler(request):
        fn = routes.get(str(request.url))
        return fn(request) if fn else httpx.Response(404)

    class MockClient(real_client):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **k)

    private_hosts = {"internal.example"}

    async def fake_check(host, port):
        if host in private_hosts:
            raise cf.FeedError("That address isn't on the public internet, so Ember won't fetch it.")

    httpx.AsyncClient = MockClient
    real_check = cf._check_host
    cf._check_host = fake_check
    try:
        routes["https://cal.example.com/ok.ics"] = lambda r: httpx.Response(200, content=ICS)
        check("fetches", asyncio.run(cf.fetch("https://cal.example.com/ok.ics")) == ICS)
        routes["https://cal.example.com/moved.ics"] = lambda r: httpx.Response(302, headers={"location": "/ok.ics"})
        check("follows a relative redirect", asyncio.run(cf.fetch("https://cal.example.com/moved.ics")) == ICS)
        routes["https://cal.example.com/to-http"] = lambda r: httpx.Response(302, headers={"location": "http://cal.example.com/ok.ics"})
        check("refuses a redirect to http", "isn't https" in (raises(cf.fetch, "https://cal.example.com/to-http") or ""))
        routes["https://cal.example.com/to-internal"] = lambda r: httpx.Response(
            302, headers={"location": "https://internal.example/secret"})
        check("refuses a redirect to a private address",
              "public internet" in (raises(cf.fetch, "https://cal.example.com/to-internal") or ""))
        routes["https://cal.example.com/loop"] = lambda r: httpx.Response(302, headers={"location": "/loop"})
        check("stops after a few redirects", "too many" in (raises(cf.fetch, "https://cal.example.com/loop") or ""))
        check("a 404 says the link was refused", "refused the link" in (raises(cf.fetch, "https://cal.example.com/nope") or ""))
        routes["https://cal.example.com/huge"] = lambda r: httpx.Response(200, content=b"x" * (cf.MAX_BYTES + 10))
        check("too large refused", "too large" in (raises(cf.fetch, "https://cal.example.com/huge") or ""))
        routes["https://cal.example.com/500"] = lambda r: httpx.Response(500)
        check("a server error says it'll retry", "try again later" in (raises(cf.fetch, "https://cal.example.com/500") or ""))
    finally:
        httpx.AsyncClient = real_client
        cf._check_host = real_check

    print("3. The link at rest")
    secret_url = "https://calendar.example.com/private-abc123/basic.ics"
    token = cf.encrypt(secret_url)
    check("encrypted", "abc123" not in token and cf.decrypt(token) == secret_url)
    os.environ["AUTH_SECRET"] = "a-different-secret-after-rotation-0123"
    check("a rotated secret says to re-add", "add it again" in (raises(cf.decrypt, token) or ""))
    os.environ["AUTH_SECRET"] = "test-secret-for-calendar-checks-0123"

    print("4. Reading the file")
    name, events = cf.parse(ICS, IST, NOW)
    titles = [e["title"] for e in events]
    check("the calendar's own name", name == "Work")
    check("cancelled and far-off events left out", "Cancelled meeting" not in titles and "Far away" not in titles)
    standups = [e for e in events if e["title"] == "Standup"]
    days = {e["starts_at"].date() for e in standups}
    check("repeating event expanded", len(standups) >= 30)
    check("an excluded date stays excluded", date(2026, 12, 25) not in days)
    first = next(e for e in standups if e["starts_at"].date() == date(2026, 12, 24))
    check("zoned time stored in UTC (10:00 Kolkata is 04:30 UTC)", first["starts_at"] == datetime(2026, 12, 24, 4, 30))
    xmas = next(e for e in events if e["title"] == "Christmas")
    check("all-day kept as the date", xmas["all_day"] and xmas["starts_at"] == datetime(2026, 12, 25)
          and xmas["ends_at"] == datetime(2026, 12, 26))
    gym = next(e for e in events if e["title"] == "Gym")
    check("floating time read in the user's zone", gym["starts_at"] == datetime(2026, 12, 24, 1, 30))
    check("duration honoured", gym["ends_at"] - gym["starts_at"] == timedelta(hours=1))
    check("escaped comma read back", "Call with New York, Sam" in titles)
    check("not a calendar refused", "didn't return a calendar" in (raises(cf.parse, b"<html>login</html>", IST, NOW) or ""))

    print("5. Feeds")
    a = new_user()
    fetched = []

    async def fake_fetch(url):
        fetched.append(url)
        if "broken" in url:
            raise cf.FeedError("The calendar refused the link.")
        return ICS

    real_fetch = cf.fetch
    cf.fetch = fake_fetch
    feed = asyncio.run(cf.add_feed(a, "webcal://calendar.example.com/private-abc123/basic.ics", now=NOW))
    check("added, named from the calendar", feed["label"] == "Work" and feed["host"] == "calendar.example.com")
    check("fetched over https", fetched[-1].startswith("https://"))
    with SessionLocal() as db:
        row = db.query(CalendarFeed).filter_by(id=feed["id"]).first()
        count = db.query(CalendarEvent).filter_by(feed_id=feed["id"]).count()
    check("the link isn't stored readable", "abc123" not in row.url_encrypted)
    check("events stored", count == feed["event_count"] and count > 30)
    check("the same link twice refused",
          "already added" in (raises(cf.add_feed, a, "https://calendar.example.com/private-abc123/basic.ics") or ""))
    check("a link that fails isn't added", raises(cf.add_feed, a, "https://calendar.example.com/broken.ics") is not None
          and len(cf.list_feeds(a)) == 1)

    print("6. Agenda")
    ag = cf.agenda(a, 1, NOW)
    today = [(e["time"], e["title"]) for e in ag["events"]]
    check("today in local time, in order",
          today == [("07:00", "Gym"), ("10:00", "Standup"), ("20:30", "Call with New York, Sam")])
    check("place kept", ag["events"][1]["location"] == "Room 4" and ag["events"][1]["calendar"] == "Work")
    tomorrow = cf.events_between(a, date(2026, 12, 25), date(2026, 12, 26))
    check("all-day on its date, no standup on the excluded day", [e["title"] for e in tomorrow] == ["Christmas"])
    b = new_user(tz="America/New_York")
    with SessionLocal() as db:
        db.add(CalendarFeed(id="fb", user_id=b, label="x", host="h", url_encrypted=cf.encrypt("https://h/x.ics"),
                            last_synced_at=NOW))
        db.add(CalendarEvent(id="eb", user_id=b, feed_id="fb", title="Holiday", all_day=True,
                             starts_at=datetime(2026, 12, 25), ends_at=datetime(2026, 12, 26)))
        db.commit()
    check("an all-day date is the same date in any zone",
          [e["title"] for e in cf.events_between(b, date(2026, 12, 25), date(2026, 12, 26))] == ["Holiday"]
          and cf.events_between(b, date(2026, 12, 24), date(2026, 12, 25)) == [])
    check("someone else sees none of it", cf.events_between(new_user(), date(2026, 12, 24), date(2026, 12, 26)) == [])

    print("7. Syncing")
    with SessionLocal() as db:
        db.query(CalendarFeed).filter_by(id=feed["id"]).update({"url_encrypted": cf.encrypt("https://calendar.example.com/broken.ics")})
        db.commit()
    s = asyncio.run(cf.sync_feed(feed["id"], now=NOW))
    check("a failed sync is recorded", s["last_error"] and "refused" in s["last_error"])
    check("and the last good events are kept", s["event_count"] == feed["event_count"]
          and len(cf.agenda(a, 1, NOW)["events"]) == 3)
    with SessionLocal() as db:
        db.query(CalendarFeed).filter_by(id=feed["id"]).update({"url_encrypted": cf.encrypt("https://calendar.example.com/ok.ics")})
        db.commit()
    s = asyncio.run(cf.sync_feed(feed["id"], now=NOW))
    check("a good sync clears the error", s["last_error"] is None)
    check("someone else can't sync it", asyncio.run(cf.sync_feed(feed["id"], user_id=b)) is None)
    n = asyncio.run(cf.sync_due(NOW + timedelta(minutes=5)))
    check("not synced again too soon", n == 0)
    n = asyncio.run(cf.sync_due(NOW + timedelta(minutes=cf.SYNC_MINUTES + 1)))
    check("synced once it's due", n >= 1)

    print("8. Chat, summary, review")
    block = cf.prompt_block(a, NOW)
    check("chat sees the week, local times", "Thursday 24 December:" in block and "10:00 Standup (Room 4)" in block
          and "all day Christmas" in block and "Asia/Kolkata" in block)
    check("says it can't change events", "can't add or change events" in block)
    later = cf.prompt_block(a, datetime(2026, 12, 24, 16, 0))  # 21:30 local
    check("events already over today are left out", "Gym" not in later.split("Friday")[0])
    check("nothing without calendars", cf.prompt_block(new_user(), NOW) == "")
    import agent.graph as graph
    check("in the chat prompt", "Standup" in graph._calendar(a, {"configurable": {}}))
    check("not when answering as of a past date", graph._calendar(a, {"configurable": {"as_of": "2026-01-01"}}) == "")

    sent = []

    async def fake_send(uid, payload, urgency="normal"):
        sent.append((uid, payload))
        return 0

    reminders.save_settings(a, digest_hour=9)
    open_loops.add_open_loop("Send the invoice", a, due_at=datetime(2026, 12, 24, 18, 0))
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 24, 9, 5), IST), send=fake_send))
    mine = [p for u, p in sent if u == a and p["title"].startswith("Today")]
    check("morning summary leads with the calendar",
          mine and mine[0]["title"] == "Today: 3 events, 1 due today"
          and mine[0]["body"].startswith("07:00 Gym; 10:00 Standup (Room 4)")
          and mine[0]["body"].endswith("Commitments: Send the invoice") and mine[0]["url"] == "/today")
    c = new_user()
    reminders.save_settings(c, digest_hour=9)
    with SessionLocal() as db:
        db.add(CalendarFeed(id="fc", user_id=c, label="x", host="h", url_encrypted=cf.encrypt("https://h/c.ics"),
                            last_synced_at=NOW))
        db.add(CalendarEvent(id="ec", user_id=c, feed_id="fc", title="Dentist", all_day=False,
                             starts_at=datetime(2026, 12, 24, 6, 0), ends_at=datetime(2026, 12, 24, 7, 0)))
        db.commit()
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 24, 9, 10), IST), send=fake_send))
    only = [p for u, p in sent if u == c]
    check("a calendar-only day still gets a summary", only and only[0]["title"] == "Today: 1 event"
          and only[0]["body"] == "11:30 Dentist")
    ov = wr.overview(a, now=NOW)
    up = [(e["day"], e["time"], e["title"]) for e in ov["coming_up"]]
    check("the review shows next week's calendar", up[0] == ("2026-12-28", "10:00", "Standup")
          and ("2026-12-29", "11:00", "Board meeting") in up and all(d >= "2026-12-28" for d, _, _ in up))

    print("9. The commitments feed")
    import icalendar
    d = new_user()
    due = open_loops.add_open_loop("Renew passport, with photos; urgent", d, due_at=datetime(2026, 12, 30, 18, 29))
    rem = open_loops.add_open_loop("Call the bank about the card replacement and the old statements", d)
    reminders.set_loop_reminder(rem, d, datetime(2026, 12, 26, 4, 0))
    done = open_loops.add_open_loop("Already finished thing", d, due_at=datetime(2026, 12, 28))
    open_loops.resolve(done, "done", d)
    text = cf.build_ics(d, NOW)
    cal = icalendar.Calendar.from_ical(text.encode())
    evs = {str(e.get("SUMMARY")): e for e in cal.walk("VEVENT")}
    check("valid iCalendar", cal.get("X-WR-CALNAME") == "Ember commitments")
    check("due date as an all-day event on the local day",
          evs.get("Due: Renew passport, with photos; urgent") is not None
          and evs["Due: Renew passport, with photos; urgent"].get("DTSTART").dt == date(2026, 12, 30))
    r_ev = evs.get("Reminder: Call the bank about the card replacement and the old statements")
    check("reminder as a timed event with an alarm", r_ev is not None
          and r_ev.get("DTSTART").dt.replace(tzinfo=None) == datetime(2026, 12, 26, 4, 0)
          and len(r_ev.walk("VALARM")) == 1)
    check("done ones left out", not any("Already finished" in k for k in evs))
    check("long lines folded", all(len(line.encode()) <= 75 for line in text.split("\r\n")))

    me = {"id": d}
    main.app.dependency_overrides[get_current_user] = lambda: me["id"]
    client = TestClient(main.app)
    try:
        r = client.post("/calendar/export")
        url = r.json()["url"]
        path = url.split("testserver")[1]
        check("a secret link", r.status_code == 200 and path.startswith("/calendar/feed/") and path.endswith(".ics"))
        main.app.dependency_overrides.clear()
        r = client.get(path)
        check("served without signing in, as a calendar", r.status_code == 200
              and r.headers["content-type"].startswith("text/calendar") and "Renew passport" in r.text)
        check("a wrong token is a 404", client.get("/calendar/feed/not-the-token.ics").status_code == 404)
        main.app.dependency_overrides[get_current_user] = lambda: me["id"]
        new_path = client.post("/calendar/export").json()["url"].split("testserver")[1]
        check("a new link retires the old one", client.get(path).status_code == 404 and client.get(new_path).status_code == 200)
        client.delete("/calendar/export")
        check("turned off, the link stops", client.get(new_path).status_code == 404)

        print("10. Endpoints")
        me["id"] = new_user()
        r = client.post("/calendar/feeds", json={"url": "http://cal.example.com/x.ics"})
        check("a bad link is a 400 with a reason", r.status_code == 400 and "https://" in r.json()["detail"])
        r = client.post("/calendar/feeds", json={"url": "https://cal.example.com/team.ics", "label": "Team"})
        check("add", r.status_code == 201 and r.json()["label"] == "Team")
        fid = r.json()["id"]
        r = client.get("/calendar")
        check("listed, without the link", r.json()["feeds"][0]["id"] == fid and "url" not in r.json()["feeds"][0]
              and r.json()["export_enabled"] is False)
        check("agenda", client.get("/calendar/agenda?days=7").status_code == 200)
        check("someone else's feed can't be removed", client.delete(f"/calendar/feeds/{feed['id']}").status_code == 404)
        check("or synced", client.post(f"/calendar/feeds/{feed['id']}/sync").status_code == 404)
        check("remove mine", client.delete(f"/calendar/feeds/{fid}").status_code == 200)
        with SessionLocal() as db:
            left = db.query(CalendarEvent).filter_by(feed_id=fid).count()
        check("and its events go with it", left == 0)
    finally:
        main.app.dependency_overrides.clear()
        cf.fetch = real_fetch


if __name__ == "__main__":
    run()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All calendar checks passed.")
