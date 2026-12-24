"""
Tests for the weekly review.

Weeks run Monday to Sunday in the user's zone. Early in a week the last one
is reviewed if it wasn't. The counts cover exactly that week. Priorities
become commitments due at the end of the next week, aren't duplicated on a
re-save, and are dropped again only if the review made them and they're
still open. Next week's review shows how they turned out; the chat sees this
week's. The streak counts consecutive reviewed weeks. The nudge goes out on
the chosen day and hour, once, and not once the review is done.
"""
import asyncio
import os
import uuid
from datetime import date, datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-review-checks-0123")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import (
    Base, ChatMessage, ChatSession, Decision, Notification, OpenLoop, PrivacySettings, PushSubscription,
    ReminderSettings, SemanticFact, ServerKey, User, WeeklyReflection, WeeklyReview, WellbeingCheckin,
)
import main
import agent.decisions as decisions
import agent.open_loops as open_loops
import agent.privacy as privacy
import agent.push as push
import agent.reflection as reflection
import agent.reminders as reminders
import agent.weekly_review as wr
import agent.wellbeing as wellbeing
from agent.auth import get_current_user

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


IST = "Asia/Kolkata"
NOW = datetime(2026, 12, 23, 6, 0)        # Wednesday, 11:30 in Kolkata
THIS = date(2026, 12, 21)                 # its Monday
LAST = date(2026, 12, 14)


def run():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[t.__table__ for t in (
        User, OpenLoop, ReminderSettings, Notification, PushSubscription, ServerKey, WeeklyReview,
        WeeklyReflection, Decision, WellbeingCheckin, ChatSession, ChatMessage, SemanticFact, PrivacySettings,
    )])
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, open_loops, reminders, push, wr, decisions, reflection, privacy, wellbeing):
        mod.SessionLocal = SessionLocal

    def new_user(tz=IST):
        uid = f"u-{uuid.uuid4().hex[:8]}"
        with SessionLocal() as db:
            db.add(User(id=uid, email=f"{uid}@example.com", password_hash="x"))
            db.commit()
        if tz:
            reminders.save_settings(uid, timezone=tz)
        return uid

    def add(row):
        with SessionLocal() as db:
            db.add(row)
            db.commit()

    def loop(uid, text, **kw):
        lid = str(uuid.uuid4())
        add(OpenLoop(id=lid, user_id=uid, description=text, status=kw.pop("status", "open"), **kw))
        return lid

    def loop_status(lid):
        with SessionLocal() as db:
            return db.query(OpenLoop).get(lid).status if lid else None

    print("1. Weeks")
    a = new_user()
    check("Monday of a Wednesday", wr.monday_of(date(2026, 12, 23)) == THIS)
    check("any day names its week", wr.parse_week("2026-12-27") == THIS)
    check("label", wr.week_label(THIS) == "21 to 27 Dec 2026")
    check("label across months", wr.week_label(date(2026, 12, 28)) == "28 Dec 2026 to 3 Jan 2027")
    check("midweek: this week", wr.week_to_review(a, date(2026, 12, 23)) == THIS)
    check("Monday, last week not reviewed: last week", wr.week_to_review(a, date(2026, 12, 21)) == LAST)
    wr.save_review(a, LAST, complete=True, now=NOW)
    check("Monday, last week reviewed: this week", wr.week_to_review(a, date(2026, 12, 21)) == THIS)
    start, end = wr.bounds(a, THIS)
    check("week starts Monday 00:00 in Kolkata (Sunday 18:30 UTC)", start == datetime(2026, 12, 20, 18, 30))
    check("and ends seven days later", end == datetime(2026, 12, 27, 18, 30))

    print("2. What happened")
    b = new_user()
    inside, before = datetime(2026, 12, 22, 9, 0), datetime(2026, 12, 20, 12, 0)  # 20 Dec 12:00 UTC is last week in IST
    loop(b, "Ship the release notes", status="done", stated_at=before, resolved_at=inside)
    loop(b, "Old thing done last week", status="done", stated_at=before, resolved_at=before)
    loop(b, "Abandoned idea here", status="dropped", stated_at=inside, resolved_at=inside)
    loop(b, "Late tax filing", stated_at=before, due_at=datetime(2026, 12, 22, 0, 0))
    loop(b, "Someday project here", stated_at=inside)
    add(Decision(id="d1", user_id=b, title="Switch teams", created_at=inside))
    add(Decision(id="d2", user_id=b, title="Old one", created_at=before - timedelta(days=60), reviewed_at=inside,
                 status="reviewed"))
    add(WellbeingCheckin(id="w1", user_id=b, day="2026-12-21", mood=4, energy=3, stress=2, sleep_hours=7.0))
    add(WellbeingCheckin(id="w2", user_id=b, day="2026-12-22", mood=2, energy=3, stress=4, sleep_hours=6.0))
    add(WellbeingCheckin(id="w3", user_id=b, day="2026-12-15", mood=5, energy=5, stress=1, sleep_hours=8.0))
    add(ChatSession(id="s1", user_id=b, title="x"))
    add(ChatSession(id="s2", user_id=b, title="y"))
    for i, (sid, t) in enumerate([("s1", inside), ("s1", inside), ("s2", inside), ("s2", before)]):
        add(ChatMessage(id=f"m{i}", session_id=sid, role="user", content="hi", timestamp=t))
    add(ChatMessage(id="m9", session_id="s1", role="assistant", content="hello", timestamp=inside))
    add(SemanticFact(id="f1", user_id=b, fact="Likes tea", created_at=inside, status="active"))
    add(SemanticFact(id="f2", user_id=b, fact="Old fact", created_at=before, status="active"))
    add(SemanticFact(id="f3", user_id=b, fact="Replaced", created_at=inside, status="superseded"))
    s = wr.stats(b, THIS, NOW)
    c = s["commitments"]
    check("done this week only", c["done"] == 1 and c["done_items"] == ["Ship the release notes"])
    check("dropped and added", c["dropped"] == 1 and c["added"] == 2)
    check("open and overdue now", c["open"] == 2 and c["overdue"] == 1)
    check("decisions made and looked back", s["decisions"] == {"made": 1, "looked_back": 1})
    check("chats: the user's messages and conversations", s["chats"] == {"messages": 3, "conversations": 2})
    check("new memories, not replaced ones", s["memories"] == 1)
    check("check-in averages", s["wellbeing"]["checkins"] == 2 and s["wellbeing"]["mood"] == 3.0
          and s["wellbeing"]["sleep_hours"] == 6.5)
    check("and last week's to compare", s["wellbeing_before"]["mood"] == 5.0)

    print("3. Priorities")
    p = new_user()
    plans = [{"text": "Finish the grant draft", "commit": True},
             {"text": "Sleep by eleven", "commit": False},
             {"text": "finish the grant draft", "commit": True},
             {"text": "Call mum", "commit": True},
             {"text": "Fourth thing too many", "commit": True}]
    draft = wr.save_review(p, THIS, went_well="  Shipped it.  ", to_change="Fewer meetings", now=NOW, intentions=plans)
    with SessionLocal() as db:
        check("while drafting, priorities don't become commitments",
              db.query(OpenLoop).filter_by(user_id=p).count() == 0 and draft["intentions"][0]["commit"] is True)
    r = wr.save_review(p, THIS, intentions=plans, complete=True, now=NOW)
    check("notes trimmed", r["went_well"] == "Shipped it." and r["to_change"] == "Fewer meetings")
    texts = [i["text"] for i in r["intentions"]]
    check("at most three, duplicates removed", texts == ["Finish the grant draft", "Sleep by eleven", "Call mum"])
    grant = r["intentions"][0]["loop_id"]
    check("a priority marked commit becomes a commitment", grant is not None and r["intentions"][1]["loop_id"] is None)
    with SessionLocal() as db:
        due = db.query(OpenLoop).get(grant).due_at
    check("due at the end of next week, local", due == datetime(2027, 1, 3, 18, 29))
    r2 = wr.save_review(p, THIS, intentions=[{"text": "Finish the grant draft"}, {"text": "Call mum"},
                                             {"text": "Sleep by eleven", "commit": False}], now=NOW)
    with SessionLocal() as db:
        n = db.query(OpenLoop).filter_by(user_id=p).count()
    check("saving again makes no duplicates", n == 2 and r2["intentions"][0]["loop_id"] == grant)
    check("notes kept when not sent", r2["went_well"] == "Shipped it.")
    mum = r2["intentions"][1]["loop_id"]
    open_loops.resolve(mum, "done", p)
    wr.save_review(p, THIS, intentions=[{"text": "Sleep by eleven", "commit": False}], now=NOW)
    check("removing a priority drops the commitment it made", loop_status(grant) == "dropped")
    check("but never one already done", loop_status(mum) == "done")
    existing = open_loops.add_open_loop("Book the dentist appointment", p)
    r3 = wr.save_review(p, THIS, intentions=[{"text": "book the dentist appointment"}], now=NOW)
    check("follows an existing commitment instead of duplicating", r3["intentions"][0]["loop_id"] == existing)
    wr.save_review(p, THIS, intentions=[], now=NOW)
    check("and leaves it alone when removed", loop_status(existing) == "open")
    r4 = wr.save_review(p, THIS, intentions=[{"text": "Write the essay"}], now=NOW)
    essay = r4["intentions"][0]["loop_id"]
    wr.save_review(p, THIS, intentions=[{"text": "Write the essay", "commit": False}], now=NOW)
    check("unticking commit drops what it made", loop_status(essay) == "dropped")
    r5 = wr.save_review(p, THIS, complete=False, intentions=[{"text": "Reopened draft"}], now=NOW)
    check("reopened: not complete, and new priorities wait again",
          r5["completed_at"] is None and r5["intentions"][0]["loop_id"] is None)
    old = date(2026, 11, 2)
    r6 = wr.save_review(p, old, intentions=[{"text": "Late plan for an old week"}], complete=True, now=NOW)
    with SessionLocal() as db:
        late_due = db.query(OpenLoop).get(r6["intentions"][0]["loop_id"]).due_at
    check("an old week's priority is due at the end of the current week, not in the past",
          late_due == datetime(2026, 12, 27, 18, 29))

    print("4. Next week, the streak, the reflection")
    q = new_user()
    plan = wr.save_review(q, LAST, intentions=[{"text": "Run three times"}, {"text": "Read a book", "commit": False}],
                          complete=True, now=NOW)
    open_loops.resolve(plan["intentions"][0]["loop_id"], "done", q)
    ov = wr.overview(q, now=NOW)
    check("reviews this week by default", ov["week"]["start"] == "2026-12-21" and ov["week"]["is_current"])
    check("no next week from the current one", ov["week"]["next"] is None and ov["week"]["previous"] == "2026-12-14")
    li = ov["last_week_intentions"]
    check("last week's priorities with how they went",
          [(i["text"], i["status"]) for i in li] == [("Run three times", "done"), ("Read a book", None)])
    check("streak counts last week while this one is in progress", ov["streak"] == 1)
    wr.save_review(q, THIS, complete=True, now=NOW)
    wr.save_review(q, date(2026, 12, 7), complete=True, now=NOW)
    wr.save_review(q, date(2026, 11, 23), complete=True, now=NOW)
    check("consecutive weeks only", wr.streak(q, date(2026, 12, 23)) == 3)
    check("history newest first", [h["week_start"] for h in wr.overview(q, now=NOW)["history"]][:2]
          == ["2026-12-21", "2026-12-14"])
    add(WeeklyReflection(id="r1", user_id=q, week_start=NOW, week_end=NOW, summary="A full week.",
                         created_at=datetime(2026, 12, 22, 10, 0)))
    add(WeeklyReflection(id="r2", user_id=q, week_start=NOW, week_end=NOW, summary="Older.",
                         created_at=datetime(2026, 12, 10, 10, 0)))
    check("the week's own reflection", wr.reflection_for(q, THIS)["summary"] == "A full week.")
    check("not another week's", wr.reflection_for(q, date(2026, 11, 30)) is None)
    future = wr.overview(q, date(2027, 1, 4), now=NOW)
    check("a future week falls back to this one", future["week"]["start"] == "2026-12-21")
    past = wr.overview(q, date(2026, 11, 2), now=NOW)
    check("an old week doesn't list today's open items", past["to_clear"] == [] and past["decisions_due"] == [])

    print("5. Prompt")
    real_now = datetime.utcnow()
    week_now = wr.monday_of(wr.local_today(q, real_now))
    z = new_user()
    check("nothing without a review", wr.prompt_block(z, real_now) == "")
    zp = wr.save_review(z, week_now - timedelta(days=7), intentions=[{"text": "Draft the proposal"},
                                                                     {"text": "Walk daily", "commit": False}],
                        complete=True)
    open_loops.resolve(zp["intentions"][0]["loop_id"], "done", z)
    block = wr.prompt_block(z, real_now)
    check("this week's priorities, done marked", "This week:\n  - Draft the proposal (done)\n  - Walk daily" in block)
    check("no next week before this one is reviewed", "Next week" not in block)
    wr.save_review(z, week_now, intentions=[{"text": "Plan the offsite", "commit": False}], complete=True)
    check("next week's once reviewed", "Next week:\n  - Plan the offsite" in wr.prompt_block(z, real_now))
    import agent.graph as graph
    check("in the chat prompt", "Draft the proposal" in graph._weekly_priorities(z, {"configurable": {}}))
    check("not when answering as of a past date",
          graph._weekly_priorities(z, {"configurable": {"as_of": "2026-01-01"}}) == "")

    print("6. The nudge")
    sent = []

    async def fake_send(uid, payload, urgency="normal"):
        sent.append((uid, payload))
        return 0

    n = new_user()
    sunday_6pm = reminders.to_utc(datetime(2026, 12, 27, 18, 10), IST)
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 26, 18, 10), IST), send=fake_send))
    check("not on another day", not [x for x in sent if x[0] == n])
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 27, 17, 50), IST), send=fake_send))
    check("not before the hour", not [x for x in sent if x[0] == n])
    asyncio.run(reminders.sweep_once(sunday_6pm, send=fake_send))
    mine = [x[1] for x in sent if x[0] == n]
    check("Sunday at six", len(mine) == 1 and mine[0]["title"] == "Weekly review" and mine[0]["url"] == "/review")
    asyncio.run(reminders.sweep_once(sunday_6pm + timedelta(minutes=30), send=fake_send))
    check("once", len([x for x in sent if x[0] == n]) == 1)
    done_user = new_user()
    wr.save_review(done_user, THIS, complete=True, now=NOW)
    asyncio.run(reminders.sweep_once(sunday_6pm, send=fake_send))
    check("not when the week is already reviewed", not [x for x in sent if x[0] == done_user])
    m = new_user()
    reminders.save_settings(m, review_day=0, review_hour=9)
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 28, 9, 15), IST), send=fake_send))
    with SessionLocal() as db:
        nudged = db.query(ReminderSettings).get(m).last_review_nudge_on
    check("a Monday nudge is for the week just ended", nudged == "2026-12-21")
    off = new_user()
    reminders.save_settings(off, review_enabled=False)
    asyncio.run(reminders.sweep_once(sunday_6pm + timedelta(hours=1), send=fake_send))
    check("off means off", not [x for x in sent if x[0] == off])
    for bad in ({"review_day": 7}, {"review_hour": 24}, {"review_day": True}):
        try:
            reminders.save_settings(off, **bad)
            ok = False
        except ValueError:
            ok = True
        check(f"rejects {bad}", ok)

    print("7. Endpoints")
    me = {"id": new_user()}
    main.app.dependency_overrides[get_current_user] = lambda: me["id"]
    client = TestClient(main.app)
    try:
        r = client.get("/review")
        check("overview", r.status_code == 200 and r.json()["week"]["is_current"] and r.json()["review"] is None)
        check("bad week is a 400", client.get("/review?week=soon").status_code == 400)
        this_week = r.json()["week"]["start"]
        nxt = (date.fromisoformat(this_week) + timedelta(days=7)).isoformat()
        check("can't review a week that hasn't started", client.put("/review", json={"week": nxt}).status_code == 400)
        check("long notes are a 413",
              client.put("/review", json={"week": this_week, "went_well": "x" * 5000}).status_code == 413)
        r = client.put("/review", json={"week": this_week, "went_well": "Good week",
                                        "intentions": [{"text": "Fix the bike"}], "complete": True})
        body = r.json()
        check("saved and returned with progress", r.status_code == 200 and body["review"]["went_well"] == "Good week"
              and body["review"]["intentions"][0]["status"] == "open" and body["review"]["completed_at"])
        check("streak", body["streak"] == 1)
        last = (date.fromisoformat(this_week) - timedelta(days=7)).isoformat()
        check("reflection only for the current week",
              client.post("/review/reflection", json={"week": last}).status_code == 400)

        seen = {}

        class FakeLLM:
            async def ainvoke(self, prompt):
                seen["prompt"] = prompt
                seen["backup_first"] = models._bg_prefer_backup.get()
                return type("R", (), {"content": "A quiet, steady week."})()

        import agent.models as models
        open_loops.resolve(body["review"]["intentions"][0]["loop_id"], "done", me["id"])
        real_bg = models.background_llm
        models.background_llm = lambda temperature=0.0: FakeLLM()
        add(ChatSession(id="s-me", user_id=me["id"], title="t"))
        add(ChatMessage(id="m-me", session_id="s-me", role="user", content="Fixed the bike today",
                        timestamp=datetime.utcnow()))
        r = client.post("/review/reflection", json={"week": this_week})
        models.background_llm = real_bg
        check("writes the reflection", r.status_code == 200 and r.json()["reflection_written"]
              and r.json()["reflection"]["summary"] == "A quiet, steady week.")
        check("the reflection sees what got done", "Fix the bike (done)" in seen.get("prompt", ""))
        check("and runs on the fast backup first, since the user is waiting", seen.get("backup_first") is True)
        other = new_user()
        wr.save_review(other, wr.monday_of(wr.local_today(other)), went_well="private")
        check("only the caller's own review", client.get("/review").json()["review"]["went_well"] == "Good week")
        r = client.put("/reminders/settings", json={"review_day": 4, "review_hour": 17})
        check("nudge settings saved", r.json()["review_day"] == 4 and r.json()["review_hour"] == 17)
    finally:
        main.app.dependency_overrides.clear()


if __name__ == "__main__":
    run()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All weekly review checks passed.")
