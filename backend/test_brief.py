"""
Tests for the daily brief and the commitment endpoints behind it.

What matters most: "today" must be the user's today, not UTC's; a temporary
fact must count as ending when its window ends (stated or default); and one
user must never see or edit another's commitments. Runs on in-memory SQLite,
with no model calls.
"""
import os
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import Base, OpenLoop, SemanticFact, ChatSession, ChatMessage, AmbientEvent, WeeklyReflection, Decision, WellbeingCheckin
import main
import agent.open_loops as loops
import agent.brief as brief
import agent.people as people
import agent.decisions as decisions
from agent.auth import get_current_user

USER = "brief-user"
OTHER = "someone-else"
FAILURES = []

# 20:00 UTC on 23 Dec is 01:30 on 24 Dec in India (UTC+5:30).
NOW = datetime(2026, 12, 23, 20, 0)
IST = -330  # Date.getTimezoneOffset() in India


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        bind=engine,
        tables=[t.__table__ for t in (OpenLoop, SemanticFact, ChatSession, ChatMessage, AmbientEvent, WeeklyReflection,
                                   Decision, WellbeingCheckin)],
    )
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, loops, brief, people, decisions):
        mod.SessionLocal = SessionLocal
    return SessionLocal


def loop(db, id, due=None, user=USER, status="open", resolved=None, desc=None):
    db.add(OpenLoop(id=id, user_id=user, description=desc or f"task {id}", due_at=due, status=status,
                    stated_at=NOW - timedelta(days=2), resolved_at=resolved))


def fact(db, id, text, durability=None, valid_until=None, learned=None, created=None, **kw):
    db.add(SemanticFact(id=id, user_id=kw.pop("user", USER), fact=text, category="misc", entity="User",
                        confidence=kw.pop("confidence", 1.0), strength=kw.pop("strength", 1.0),
                        durability=durability, valid_until=valid_until,
                        timestamp=learned or NOW - timedelta(days=5), created_at=created or learned or NOW - timedelta(days=5),
                        status=kw.pop("status", "active"), **kw))


def run():
    SessionLocal = install_db()

    print("\n1. Commitments are grouped by the user's local day")
    with SessionLocal() as db:
        loop(db, "late", NOW - timedelta(hours=3))
        loop(db, "tonight", NOW + timedelta(hours=2))            # still 23 Dec UTC; 03:30 on 24 Dec IST
        loop(db, "tomorrow-utc", datetime(2026, 12, 24, 10, 0))  # 24 Dec: tomorrow in UTC, today in India
        loop(db, "in-4-days", NOW + timedelta(days=4))
        loop(db, "far", NOW + timedelta(days=30))
        loop(db, "undated", None)
        loop(db, "closed", NOW - timedelta(days=1), status="done", resolved=NOW - timedelta(days=1))
        loop(db, "old-closed", None, status="done", resolved=NOW - timedelta(days=20))
        loop(db, "not-mine", NOW + timedelta(hours=1), user=OTHER)
        db.commit()

    ids = lambda items: [i["id"] for i in items]
    utc = brief.build_brief(USER, now=NOW, tz_offset_minutes=0)["commitments"]
    ist = brief.build_brief(USER, now=NOW, tz_offset_minutes=IST)["commitments"]
    check("overdue is overdue anywhere", ids(utc["overdue"]) == ["late"] and ids(ist["overdue"]) == ["late"])
    check("in UTC, 24 Dec 10:00 is this week", ids(utc["today"]) == ["tonight"] and "tomorrow-utc" in ids(utc["this_week"]))
    check("in India, it is today", ids(ist["today"]) == ["tonight", "tomorrow-utc"])
    check("four days out is this week", "in-4-days" in ids(ist["this_week"]))
    check("a month out counts as later", ist["later_count"] == 1)
    check("undated listed and counted", ids(ist["undated"]) == ["undated"] and ist["undated_count"] == 1)
    check("open count is this user's only", ist["open_count"] == 6)
    check("done this week counts the last 7 days", ist["closed_this_week"] == 1)
    check("loop dates are marked UTC", ist["overdue"][0]["due_at"].endswith("Z"))

    print("\n2. Temporary facts end when their window does")
    with SessionLocal() as db:
        fact(db, "trip", "In Goa until 28 Dec", "transient", valid_until=NOW + timedelta(days=5))
        fact(db, "far-trip", "Course runs till March", "transient", valid_until=NOW + timedelta(days=60))
        fact(db, "over", "Was sick last week", "transient", valid_until=NOW - timedelta(days=1))
        fact(db, "default-window", "Busy with a launch", "transient", learned=NOW - timedelta(days=27))
        fact(db, "name", "Name is Tushar", "stable", learned=NOW - timedelta(days=400))
        fact(db, "fresh", "Started learning Rust", "slow", learned=NOW - timedelta(hours=2))
        fact(db, "weak", "Likes jazz", "slow", confidence=0.2)
        fact(db, "weak-pinned", "Allergic to nuts", "stable", confidence=0.2, pinned=True)
        fact(db, "old-city", "Lives in Pune", "slow", status="superseded", superseded_at=NOW - timedelta(days=1))
        fact(db, "new-city", "Lives in Bengaluru", "slow", supersedes_id="old-city", revision_ack=False,
             learned=NOW - timedelta(hours=30))
        fact(db, "others-trip", "Someone else's trip", "transient", valid_until=NOW + timedelta(days=2), user=OTHER)
        db.commit()

    b = brief.build_brief(USER, now=NOW, tz_offset_minutes=IST)
    soon = ids(b["ending_soon"])
    check("a stated end within a week is ending soon", "trip" in soon)
    check("the 30-day default window counts too", "default-window" in soon)
    check("ends two months out is not ending soon", "far-trip" not in soon)
    check("stable facts never end", "name" not in soon)
    check("someone else's facts stay out", "others-trip" not in soon)
    check("ended yesterday is 'ended recently'", ids(b["ended_recently"]) == ["over"])
    # The default window (learned 27 days ago) ends in 3 days, before the trip's 5.
    check("ending soon is soonest first", soon == ["default-window", "trip"])
    check("learned in the last day", [i["id"] for i in b["learned"]["items"]] == ["fresh"])
    check("fading skips pinned memories", b["review"]["fading"] == 1)
    check("one change awaits review", b["review"]["pending_changes"] == 1)

    print("\n3. Commitment endpoints")
    main.app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(main.app)

    r = client.post("/loops", json={"description": "Send the invoice to Riya", "due_at": "2026-12-25T18:29:00.000Z"})
    created = r.json()
    check("create returns 201", r.status_code == 201)
    with SessionLocal() as db:
        stored = db.query(OpenLoop).filter(OpenLoop.id == created.get("id")).first()
    check("an aware due date is stored as naive UTC", stored and stored.due_at == datetime(2026, 12, 25, 18, 29))
    check("duplicate is refused", client.post("/loops", json={"description": "send the invoice to riya"}).status_code == 409)
    check("empty description is refused", client.post("/loops", json={"description": "  "}).status_code == 400)

    r = client.post("/loops", json={"description": "Call the bank", "due_hint": "tomorrow"})
    check("a due hint is resolved to a date", r.status_code == 201 and r.json()["due_at"] is not None)

    r = client.patch(f"/loops/{created['id']}", json={"due_at": "2027-01-02T18:29:00Z"})
    with SessionLocal() as db:
        snoozed = db.query(OpenLoop).filter(OpenLoop.id == created["id"]).first()
    check("snooze moves the date", r.status_code == 200 and snoozed.due_at == datetime(2027, 1, 2, 18, 29))
    check("snooze counts as seen, so the agent won't raise it", snoozed.last_surfaced_at is not None)
    r = client.patch(f"/loops/{created['id']}", json={"clear_due": True, "description": "Send the invoice"})
    check("clear_due removes the date and rewords", r.json()["due_at"] is None and r.json()["description"] == "Send the invoice")
    check("bad dates are refused", client.patch(f"/loops/{created['id']}", json={"due_at": "next tuesday"}).status_code == 400)

    client.post(f"/loops/{created['id']}/resolve", json={"status": "done"})
    done = ids(client.get("/loops?status=done").json())
    check("done list has it, newest first", done[0] == created["id"] and "closed" in done)
    r = client.patch(f"/loops/{created['id']}", json={"reopen": True})
    check("reopen puts it back", r.json()["status"] == "open" and r.json()["resolved_at"] is None)
    check("unknown status is refused", client.get("/loops?status=maybe").status_code == 400)

    check("another user's loop can't be edited", client.patch("/loops/not-mine", json={"reopen": True}).status_code == 404)
    check("nor listed", "not-mine" not in ids(client.get("/loops").json()))

    r = client.get("/brief?tz=-330")
    check("GET /brief answers", r.status_code == 200 and "commitments" in r.json() and r.json()["review"]["fading"] == 1)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} brief check(s) failed.")
        raise SystemExit(1)
    print("All brief checks passed.")


if __name__ == "__main__":
    run()
