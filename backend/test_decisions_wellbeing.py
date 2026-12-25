"""
Tests for the decision journal and wellbeing check-ins.

Decisions: what goes into memory goes in only with consent and never against
a blocked topic, and deleting a decision takes its memories with it. Reviews
feed calibration. Check-ins: one per day, validated, and every pattern Ember
states needs enough days behind it. Check-ins reach the weekly reflection
only while the user allows it; export and account deletion cover both
tables. In-memory SQLite, fake model.
"""
import asyncio
import json
import os
import uuid
from datetime import date, datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import (
    Base, AmbientEvent, ApiKey, ChatMessage, ChatSession, CliAuthRequest, Decision, DocumentChunk, FlowerSettings,
    OpenLoop, PrivacySettings, ProceduralWorkflow, Project, Resurfacing, SemanticFact, TokenUsage, UploadedFile, MeetingBrief, ChannelIdentity, ChannelLinkCode, Entity, FactEntity, Relation,
    User, UserConnection, UserProfile, WeeklyReflection, WellbeingCheckin,
    ReminderSettings, Notification, PushSubscription, WeeklyReview, CalendarFeed, CalendarEvent, CalendarExport,
    PasswordReset,
)
import main
import agent.brief as brief
import agent.decisions as decisions
import agent.memory as memory
import agent.models as models
import agent.open_loops as loops
import agent.people as people
import agent.privacy as privacy
import agent.reflection as reflection
import agent.wellbeing as wellbeing
from agent.auth import get_current_user

USER = "journal-user"
OTHER = "journal-other"
TODAY = date(2026, 12, 23)
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


import agent.reminders as reminders_mod
import agent.push as push_mod
import agent.weekly_review as review_mod
import agent.calendar_feeds as calendar_mod


def install_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    tables = [AmbientEvent, ApiKey, ChatMessage, ChatSession, CliAuthRequest, Decision, FlowerSettings, OpenLoop,
              PrivacySettings, ProceduralWorkflow, Project, Resurfacing, SemanticFact, TokenUsage, UploadedFile, MeetingBrief, ChannelIdentity, ChannelLinkCode, Entity, FactEntity, Relation,
              User, UserConnection, UserProfile, WeeklyReflection, WellbeingCheckin,
              ReminderSettings, Notification, PushSubscription, WeeklyReview,
              CalendarFeed, CalendarEvent, CalendarExport, PasswordReset]
    Base.metadata.create_all(bind=engine, tables=[t.__table__ for t in tables])
    with engine.begin() as conn:  # pgvector tables, without the vector type SQLite lacks
        for t in ("memory_embeddings", "document_chunks"):
            conn.execute(text(f"CREATE TABLE {t} (id TEXT PRIMARY KEY, user_id TEXT, memory_type TEXT, memory_id TEXT, "
                              "content TEXT, embedding TEXT, created_at TIMESTAMP, session_id TEXT, file_id TEXT, "
                              "chunk_index INTEGER, text TEXT)"))
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, loops, brief, people, privacy, memory, decisions, wellbeing, reflection,
                reminders_mod, push_mod, review_mod, calendar_mod):
        mod.SessionLocal = SessionLocal
    return SessionLocal, engine


def run():
    SessionLocal, engine = install_db()

    def fake_add_semantic(fact, category, entity, user_id, **kw):
        fid = str(uuid.uuid4())
        with SessionLocal() as db:
            db.add(SemanticFact(id=fid, user_id=user_id, fact=fact, category=category, entity=entity,
                                entity_type=kw.get("entity_type"), durability=kw.get("durability"), status="active"))
            db.commit()
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO memory_embeddings (id, user_id, memory_id) VALUES (:i, :u, :m)"),
                         {"i": "e-" + fid, "u": user_id, "m": fid})
        return fid
    memory.MemoryStore.add_semantic = staticmethod(fake_add_semantic)

    main.app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(main.app)

    print("\n1. Decisions and memory")
    r = client.post("/decisions", json={
        "title": "Take the Bengaluru offer", "context": "better team, more growth", "expected": "learn faster",
        "confidence": 85, "review_at": "2026-12-20T00:00:00Z",
    })
    d1 = r.json()
    check("create returns 201", r.status_code == 201)
    with SessionLocal() as db:
        facts = [f.fact for f in db.query(SemanticFact).filter(SemanticFact.user_id == USER).all()]
    check("the decision goes into memory, with why", facts == ["User decided to take the Bengaluru offer because better team, more growth"])
    check("it says so", d1["remembered"] is True)

    r = client.post("/decisions", json={"title": "Skip the reunion", "remember": False, "confidence": 40,
                                         "review_at": "2027-06-01T00:00:00Z"})
    check("without consent nothing is remembered", r.json()["remembered"] is False)
    privacy.save_settings(USER, blocked_topics=["salary"])
    r = client.post("/decisions", json={"title": "Ask for a salary review", "confidence": 60})
    check("a blocked topic is never remembered, even from a decision", r.json()["remembered"] is False)
    d3 = r.json()
    check("an empty title is refused", client.post("/decisions", json={"title": "  "}).status_code == 400)

    listing = client.get("/decisions").json()["decisions"]
    check("due ones come first", listing[0]["id"] == d1["id"] and listing[0]["due"])
    check("status=due filters", [d["id"] for d in client.get("/decisions?status=due").json()["decisions"]] == [d1["id"]])
    check("bad status refused", client.get("/decisions?status=later").status_code == 400)
    check("the brief lists decisions due", [d["id"] for d in brief.build_brief(USER)["decisions_due"]] == [d1["id"]])

    check("a bad rating is refused", client.post(f"/decisions/{d1['id']}/review", json={"rating": "meh"}).status_code == 400)
    r = client.post(f"/decisions/{d1['id']}/review", json={
        "outcome": "Team was great, commute was not", "rating": "as_expected", "lesson": "Visit the office before saying yes",
    })
    check("review closes it", r.json()["status"] == "reviewed" and not r.json()["due"])
    with SessionLocal() as db:
        lesson = [f for f in db.query(SemanticFact).filter(SemanticFact.category == "lesson").all()]
    check("the lesson goes into memory", len(lesson) == 1 and "Visit the office" in lesson[0].fact and lesson[0].durability == "stable")
    client.post(f"/decisions/{d3['id']}/review", json={"rating": "worse"})

    cal = client.get("/decisions").json()["calibration"]
    bands = {b["band"]: b for b in cal["bands"]}
    check("calibration counts reviewed decisions", cal["reviewed"] == 2 and cal["outcomes"]["worse"] == 1)
    check("by confidence band", bands["very"]["went_well"] == 1 and bands["fairly"]["went_well"] == 0)

    r = client.patch(f"/decisions/{d3['id']}", json={"review_at": "2027-01-10T00:00:00Z", "context": "after appraisal"})
    check("edit moves the review date", r.json()["review_at"].startswith("2027-01-10") and r.json()["context"] == "after appraisal")

    check("delete removes it", client.delete(f"/decisions/{d1['id']}").status_code == 200)
    with SessionLocal() as db:
        left = db.query(SemanticFact).filter(SemanticFact.user_id == USER).count()
    with engine.begin() as conn:
        emb = conn.execute(text("SELECT COUNT(*) FROM memory_embeddings")).scalar()
    check("and the memories written from it, embeddings too", left == 0 and emb == 0)

    main.app.dependency_overrides[get_current_user] = lambda: OTHER
    check("another user can't review it", client.post(f"/decisions/{d3['id']}/review", json={"rating": "better"}).status_code == 404)
    check("or delete it", client.delete(f"/decisions/{d3['id']}").status_code == 404)
    main.app.dependency_overrides[get_current_user] = lambda: USER

    print("\n2. Check-ins")
    put = lambda **kw: client.put("/wellbeing/checkin", json=kw)
    check("mood is 1 to 5", put(day="2026-12-23", mood=6).status_code == 400)
    check("sleep is 0 to 24", put(day="2026-12-23", sleep_hours=30).status_code == 400)
    check("an empty check-in is refused", put(day="2026-12-23").status_code == 400)
    check("a bad date is refused", put(day="23/12/2026", mood=3).status_code == 400)
    check("a far future day is refused", put(day="2030-01-01", mood=3).status_code == 400)
    put(day="2026-12-23", mood=2, tags=["Work", "work", " late night "])
    r = put(day="2026-12-23", mood=3, energy=4, tags=["Work", "work"])
    with SessionLocal() as db:
        n = db.query(WellbeingCheckin).filter(WellbeingCheckin.day == "2026-12-23").count()
    check("one check-in per day, the latest wins", n == 1 and r.json()["mood"] == 3 and r.json()["tags"] == ["work"])

    # Three weeks of data with planted patterns.
    with SessionLocal() as db:
        db.query(WellbeingCheckin).delete()
        for i in range(21):
            d = TODAY - timedelta(days=i)
            exercise = i % 3 == 0
            sleep = 5.0 if i in (0, 1, 2) or i % 4 == 0 else 7.5
            mood = 4 if exercise else 3
            if i < 7:
                mood -= 1  # a worse week
            if i < 3:
                mood = 1   # three very low days to end on
            db.add(WellbeingCheckin(id=str(uuid.uuid4()), user_id=USER, day=d.isoformat(), mood=mood, energy=3,
                                    sleep_hours=sleep, tags=["exercise"] if exercise else ["work"]))
        db.add(WellbeingCheckin(id="other", user_id=OTHER, day=TODAY.isoformat(), mood=5))
        db.commit()

    ov = client.get(f"/wellbeing?today={TODAY.isoformat()}&days=14").json()
    ins = ov["insights"]
    texts = " ".join(n["text"] for n in ins["notes"])
    check("the list is the asked window, this user's only", len(ov["checkins"]) == 14 and all(c["day"] >= "2026-12-10" for c in ov["checkins"]))
    check("streak counts back from today", ins["streak"] == 21)
    check("a mood drop week on week is named", any(n["kind"] == "trend" and "down" in n["text"] for n in ins["notes"]))
    check("short nights are counted", any(n["kind"] == "sleep" for n in ins["notes"]))
    check("sleep against mood, with the days behind it", any(n["kind"] == "sleep_mood" and "days)" in n["text"] for n in ins["notes"]))
    check("the exercise pattern is found", '"exercise"' in texts)
    check("three very low days prompt the support note", ins["support"] and ins["low_run"] == 3)
    check("the brief knows today's check-in and the streak",
          brief.build_brief(USER, now=datetime(2026, 12, 23, 12))["wellbeing"] == {"checked_in_today": True, "streak": 21})

    few = wellbeing.insights([{"day": "2026-12-23", "mood": 5, "energy": None, "stress": None, "sleep_hours": 8, "tags": ["exercise"], "note": None}], TODAY)
    check("one day is not a pattern", few["notes"] == [] and not few["support"])
    check("yesterday keeps a streak alive", wellbeing.streak(["2026-12-22", "2026-12-21"], TODAY) == 2)

    print("\n3. The weekly reflection")
    class FakeLLM:
        prompts = []
        async def ainvoke(self, prompt):
            FakeLLM.prompts.append(prompt if isinstance(prompt, str) else prompt[-1].content)
            return type("R", (), {"content": "A steady week."})()
    models.background_llm = lambda temperature=0.0: FakeLLM()
    asyncio.run(reflection.generate_weekly_reflection(USER))
    check("check-ins reach the reflection while allowed", "CHECK-INS" in FakeLLM.prompts[-1] and "Averages:" in FakeLLM.prompts[-1])
    check("decisions too", "Ask for a salary review" in FakeLLM.prompts[-1])
    client.put("/privacy/settings", json={"wellbeing_in_reflection": False})
    asyncio.run(reflection.generate_weekly_reflection(USER))
    check("and stay out once the user says no", "CHECK-INS" not in FakeLLM.prompts[-1])
    check("the overview reports the setting", client.get("/wellbeing").json()["in_reflection"] is False)

    print("\n4. Export and account deletion")
    export = json.loads(client.get("/export/data").content)
    check("export includes decisions, check-ins and commitments",
          len(export["decisions"]) == 2 and len(export["wellbeing_checkins"]) == 21 and "commitments" in export)
    check("export includes reminder settings and notifications",
          "reminder_settings" in export and isinstance(export.get("notifications"), list))
    check("export includes weekly reviews", isinstance(export.get("weekly_reviews"), list))
    check("export names calendars without their secret links",
          export.get("calendars") == {"feeds": [], "commitments_feed_on": False})
    client.put("/review", json={"week": review_mod.monday_of(review_mod.local_today(USER)).isoformat(),
                                "went_well": "A note"})
    check("Privacy Center counts weekly reviews", client.get("/privacy").json()["counts"]["reviews"] == 1)
    check("deleting a check-in", client.delete("/wellbeing/checkin/2026-12-23").status_code == 200
          and client.delete("/wellbeing/checkin/2026-12-23").status_code == 404)
    client.delete("/users/me")
    with SessionLocal() as db:
        leftovers = {t.__name__: db.query(t).filter(getattr(t, "user_id") == USER).count()
                     for t in (Decision, WellbeingCheckin, PrivacySettings, WeeklyReflection,
                               WeeklyReview, Notification, PushSubscription, CalendarFeed, CalendarEvent)}
        others = db.query(WellbeingCheckin).filter(WellbeingCheckin.user_id == OTHER).count()
    check("account deletion leaves nothing behind", all(v == 0 for v in leftovers.values()))
    check("and touches no one else", others == 1)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} decision/wellbeing check(s) failed.")
        raise SystemExit(1)
    print("All decision and wellbeing checks passed.")


if __name__ == "__main__":
    run()
