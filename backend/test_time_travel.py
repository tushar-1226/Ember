"""
Tests for time travel — reconstructing what Ember believed on a past date.

This only works because Phase 2 supersedes instead of overwriting: each fact
records when it was learned and when it stopped being true. The checks below
pin the reconstruction itself and the exclusion set that time-travel retrieval
is built on.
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
from database import (
    Base, SemanticFact, ProceduralWorkflow, ChatMessage, ChatSession,
    active_as_of_clause,
)
import main
import agent.memory as memory_mod
from agent.auth import get_current_user

USER = "user-under-test"
FAILURES = []

JAN = datetime(2026, 1, 10, 12, 0)
MAR = datetime(2026, 3, 10, 12, 0)
MAY = datetime(2026, 5, 10, 12, 0)


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        bind=engine,
        tables=[
            SemanticFact.__table__, ProceduralWorkflow.__table__,
            ChatMessage.__table__, ChatSession.__table__,
        ],
    )
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, memory_mod):
        mod.SessionLocal = SessionLocal
    return SessionLocal


def add(SessionLocal, fid, text, created, *, superseded=None, status="active", supersedes=None):
    with SessionLocal() as db:
        db.add(SemanticFact(
            id=fid, user_id=USER, fact=text, category="personal", entity="User",
            confidence=0.9, strength=0.9, status=status, created_at=created,
            timestamp=created, last_accessed=created, superseded_at=superseded,
            supersedes_id=supersedes,
        ))
        db.commit()


def main_test():
    SessionLocal = install_db()
    main.app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(main.app)

    # A belief that changed in March, one held throughout, one learned in May.
    add(SessionLocal, "veg", "The user is vegetarian", JAN, superseded=MAR, status="superseded")
    add(SessionLocal, "fish", "The user eats fish", MAR, supersedes="veg")
    add(SessionLocal, "delhi", "The user lives in Delhi", JAN)
    add(SessionLocal, "guitar", "The user plays guitar", MAY)

    # ------------------------------------------------------------------
    print("\n1. February: the old belief still stands, the later ones don't exist")
    feb = client.get("/memory/as-of?date=2026-02-15").json()
    said = {f["fact"] for f in feb["facts"]}
    check("the superseded belief was held then", "The user is vegetarian" in said)
    check("its replacement had not happened yet", "The user eats fish" not in said)
    check("a fact learned later is absent", "The user plays guitar" not in said)
    check("an unchanged fact is present", "The user lives in Delhi" in said)
    check("the count matches", feb["count"] == 2)
    check("it flags which of those beliefs has since changed",
          [f["fact"] for f in feb["facts"] if f["since_revised"]] == ["The user is vegetarian"])
    check("it reports how many changed since", feb["changed_since"] == 1)
    check("it reports what has been learned since", feb["learned_since"] == 2)

    # ------------------------------------------------------------------
    print("\n2. April: the revision has happened, the May fact still hasn't")
    apr = client.get("/memory/as-of?date=2026-04-01").json()
    said = {f["fact"] for f in apr["facts"]}
    check("the new belief is in place", "The user eats fish" in said)
    check("the old one is gone", "The user is vegetarian" not in said)
    check("nothing has changed since that point", apr["changed_since"] == 0)

    # ------------------------------------------------------------------
    print("\n3. Today: everything current, nothing revised pending")
    today = client.get(f"/memory/as-of?date={datetime.utcnow().date().isoformat()}").json()
    check("all three current beliefs", today["count"] == 3)
    check("matches the live count", today["count"] == today["current_count"])

    # ------------------------------------------------------------------
    print("\n4. The exclusion set drives retrieval, not just the listing")
    with SessionLocal() as db:
        def believed(ts):
            return {
                f.id for f in db.query(SemanticFact)
                .filter(SemanticFact.user_id == USER, active_as_of_clause(ts))
                .all()
            }
        check("February retrieval would see the old belief",
              believed(datetime(2026, 2, 15)) == {"veg", "delhi"})
        check("April retrieval would see the new one",
              believed(datetime(2026, 4, 1)) == {"fish", "delhi"})
        check("today's retrieval sees everything current",
              believed(datetime.utcnow()) == {"fish", "delhi", "guitar"})

    # ------------------------------------------------------------------
    print("\n4b. Workflows learned later don't exist yet in the past")
    with SessionLocal() as db:
        for wid, created in (("wf-jan", JAN), ("wf-may", MAY), ("wf-undated", None)):
            db.add(ProceduralWorkflow(
                id=wid, user_id=USER, name=wid, description="", steps=[],
                confidence=1.0, enabled=True, created_at=created, timestamp=created or JAN,
            ))
        db.commit()
        # created_at defaults to now on insert, so a pre-migration row with no
        # learned date has to be made by clearing it afterwards.
        db.query(ProceduralWorkflow).filter(ProceduralWorkflow.id == "wf-undated").update({"created_at": None})
        db.commit()

        def excluded(ts):
            return set(db.execute(memory_mod._excluded_fact_ids(db, USER, ts)).scalars())
        check("a workflow learned in May is excluded in February", "wf-may" in excluded(datetime(2026, 2, 15)))
        check("one learned in January is not", "wf-jan" not in excluded(datetime(2026, 2, 15)))
        check("one with no learned date counts as known", "wf-undated" not in excluded(datetime(2026, 2, 15)))
        check("the superseded fact is still excluded alongside them",
              {"fish", "guitar", "wf-may"} <= excluded(datetime(2026, 2, 15)))
        check("today, no workflow is excluded",
              not {"wf-jan", "wf-may", "wf-undated"} & excluded(datetime.utcnow()))
        check("live retrieval (no date) excludes no workflow",
              not {"wf-jan", "wf-may", "wf-undated"} & excluded(None))

    # ------------------------------------------------------------------
    print("\n5. Bad input is refused rather than guessed at")
    check("a future date is rejected",
          client.get("/memory/as-of?date=2099-01-01").status_code == 400)
    check("nonsense is rejected", client.get("/memory/as-of?date=banana").status_code == 400)
    check("a missing date is rejected", client.get("/memory/as-of").status_code == 422)
    check("a full ISO timestamp works",
          client.get("/memory/as-of?date=2026-02-15T09:30:00").status_code == 200)

    # ------------------------------------------------------------------
    print("\n6. A bare date means end of day, not midnight")
    add(SessionLocal, "same-day", "Learned late on the 20th",
        datetime(2026, 2, 20, 18, 0))
    said = {f["fact"] for f in client.get("/memory/as-of?date=2026-02-20").json()["facts"]}
    check("a fact learned that evening counts for that day",
          "Learned late on the 20th" in said)

    # ------------------------------------------------------------------
    print("\n7. Another user's past is not readable")
    with SessionLocal() as db:
        db.add(SemanticFact(
            id="theirs", user_id="someone-else", fact="Not yours", category="personal",
            entity="User", confidence=1.0, status="active", created_at=JAN, timestamp=JAN,
        ))
        db.commit()
    check("their facts never appear",
          all(f["fact"] != "Not yours"
              for f in client.get("/memory/as-of?date=2026-02-15").json()["facts"]))

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All time travel checks passed.")


if __name__ == "__main__":
    main_test()
