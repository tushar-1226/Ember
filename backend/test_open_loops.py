"""
Tests for open loops — commitments tracked until they close.

Two failure modes matter most, and both are covered below: inventing reminders
the user never asked for, and nagging (raising the same thing repeatedly, or
minutes after it was said). Scoring, cooldowns and closure are all checked
without touching Postgres or an LLM.
"""
import asyncio
import os
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

import database
from database import Base, OpenLoop, SemanticFact, ChatMessage, ChatSession, Resurfacing
import main
import agent.open_loops as loops
import agent.resurfacing as resurfacing_mod
from agent.auth import get_current_user

USER = "user-under-test"
FAILURES = []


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
            OpenLoop.__table__, SemanticFact.__table__,
            ChatMessage.__table__, ChatSession.__table__, Resurfacing.__table__,
        ],
    )
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, loops, resurfacing_mod):
        mod.SessionLocal = SessionLocal
    return SessionLocal


def main_test():
    SessionLocal = install_db()
    main.app.dependency_overrides[get_current_user] = lambda: USER
    client = TestClient(main.app)

    # ------------------------------------------------------------------
    print("\n1. Timing words become dates, and ambiguity becomes no date")
    # A Wednesday.
    wed = datetime(2026, 9, 2, 10, 0, 0)
    check("'tomorrow' resolves to the next day",
          loops.resolve_due("tomorrow", wed).date() == (wed + timedelta(days=1)).date())
    check("'friday' resolves forward to Friday",
          loops.resolve_due("Friday", wed).date() == datetime(2026, 9, 4).date())
    check("a weekday said on that same weekday means next week",
          loops.resolve_due("wednesday", wed).date() == datetime(2026, 9, 9).date())
    check("'in 3 days' resolves by offset",
          loops.resolve_due("in 3 days", wed).date() == datetime(2026, 9, 5).date())
    check("'next week' resolves a week out",
          loops.resolve_due("next week", wed).date() == datetime(2026, 9, 9).date())
    check("due dates land at end of day, not the moment it was said",
          loops.resolve_due("today", wed).hour == 23)
    check("vague timing gives no date rather than a guess",
          loops.resolve_due("soon", wed) is None)
    check("no timing gives no date", loops.resolve_due(None, wed) is None)

    # ------------------------------------------------------------------
    print("\n2. Commitments are recorded once, not once per retelling")
    first = loops.add_open_loop("Email Sam about the contract", USER, "t1", "Friday", wed)
    check("a commitment is recorded", bool(first))
    again = loops.add_open_loop("Email Sam about the contract", USER, "t2", "Friday", wed)
    check("restating it doesn't create a second", again is None)
    other = loops.add_open_loop("Finish the pitch deck", USER, "t1", "this week", wed)
    check("a different commitment is recorded", bool(other))
    check("empty commitments are ignored", loops.add_open_loop("   ", USER) is None)
    check("both show up as open", len(client.get("/loops").json()) == 2)

    # ------------------------------------------------------------------
    print("\n3. Urgency drives which one gets raised")
    now = wed + timedelta(days=5)  # past the Friday deadline
    ranked = loops.score_open_loops(USER, now)
    check("the overdue commitment ranks first",
          ranked[0]["description"] == "Email Sam about the contract")
    check("overdue scores above undue", ranked[0]["score"] > ranked[1]["score"])
    listing = client.get("/loops").json()
    check("the API flags it as overdue",
          any(l["overdue"] for l in listing if l["description"].startswith("Email Sam")))

    # ------------------------------------------------------------------
    print("\n4. It doesn't nag")
    check("nothing is raised in the first hours after it was said",
          loops.score_open_loops(USER, wed + timedelta(hours=1)) == [])
    loops.mark_surfaced(first)
    raised = [r["loop_id"] for r in loops.score_open_loops(USER, now)]
    check("a just-raised commitment goes quiet", first not in raised)
    check("the others are still available", other in raised)

    stale = loops.add_open_loop("Sort out the garage", USER, "t1", None, wed - timedelta(days=60))
    check("a long-abandoned commitment stops being raised",
          all(r["loop_id"] != stale for r in loops.score_open_loops(USER, now)))
    check("but it is still listed if the user looks",
          any(l["description"] == "Sort out the garage" for l in client.get("/loops").json()))

    # ------------------------------------------------------------------
    print("\n5. Closing a loop, by hand and by conversation")
    check("resolve works", client.post(f"/loops/{other}/resolve",
                                       json={"status": "done"}).status_code == 200)
    check("it leaves the open list",
          all(l["id"] != other for l in client.get("/loops").json()))
    check("a bad status is rejected", client.post(f"/loops/{first}/resolve",
                                                  json={"status": "maybe"}).status_code == 400)
    check("an unknown loop 404s", client.post("/loops/nope/resolve",
                                              json={"status": "done"}).status_code == 404)

    # Closure detection: the overlap pre-filter must gate the model call.
    calls = []

    class FakeLLM:
        def __init__(self, done):
            self.done = done

        async def ainvoke(self, messages):
            calls.append(messages[-1].content)
            class R:
                pass
            r = R()
            r.content = '{"done": %s}' % self.done
            return r

    import langchain_openai
    real_chat = langchain_openai.ChatOpenAI
    langchain_openai.ChatOpenAI = lambda **kw: FakeLLM("[1]")
    closed = asyncio.run(loops.detect_closure("Just sent that email to Sam about the contract", USER))
    langchain_openai.ChatOpenAI = real_chat
    check("a message reporting completion closes the loop", first in closed)
    check("the closed loop is gone from the open list",
          all(l["id"] != first for l in client.get("/loops").json()))

    # An unrelated message must not even reach the model.
    calls.clear()
    langchain_openai.ChatOpenAI = lambda **kw: FakeLLM("[1]")
    unrelated = asyncio.run(loops.detect_closure("What's the weather like today?", USER))
    langchain_openai.ChatOpenAI = real_chat
    check("an unrelated message closes nothing", unrelated == [])
    check("and never pays for a model call", calls == [])

    # ------------------------------------------------------------------
    print("\n6. A model outage leaves every loop open")
    open_id = loops.add_open_loop("Book the dentist appointment", USER, "t1", None, wed)

    class BrokenLLM:
        async def ainvoke(self, messages):
            raise RuntimeError("NIM unavailable")

    langchain_openai.ChatOpenAI = lambda **kw: BrokenLLM()
    result = asyncio.run(loops.detect_closure("Booked the dentist appointment today", USER))
    langchain_openai.ChatOpenAI = real_chat
    check("a failing classifier closes nothing", result == [])
    with SessionLocal() as db:
        check("the loop is untouched", db.get(OpenLoop, open_id).status == "open")

    # ------------------------------------------------------------------
    print("\n7. An urgent commitment outranks a nostalgic memory")
    # generate_resurfacing reads the real clock, so anchor these to it rather
    # than to the fixed Wednesday used above.
    real_now = datetime.utcnow()
    with SessionLocal() as db:
        db.add(SemanticFact(
            id="fact-1", user_id=USER, fact="The user loves hiking in the Alps",
            category="personal", entity="User", confidence=0.9, strength=0.9,
            status="active", created_at=real_now - timedelta(days=21),
            timestamp=real_now - timedelta(days=21), last_accessed=real_now - timedelta(days=21),
        ))
        db.commit()

    crafted = {}

    async def fake_loop_msg(description, due_hint, overdue):
        crafted["loop"] = description
        return f"Still planning to {description}?"

    async def fake_mem_msg(fact, category, now_, context):
        crafted["memory"] = fact
        return "Remember the Alps?"

    resurfacing_mod._craft_loop_message = fake_loop_msg
    resurfacing_mod._craft_message = fake_mem_msg

    class FakeRedis:
        def get(self, k):
            return None

        def setex(self, k, ttl, v):
            return None

    resurfacing_mod.redis_client = FakeRedis()

    # An explicitly overdue commitment: said five days ago, due two days ago.
    overdue_id = str(__import__("uuid").uuid4())
    with SessionLocal() as db:
        db.add(OpenLoop(
            id=overdue_id, user_id=USER, session_id="t1",
            description="Call the landlord", due_hint="Friday",
            due_at=real_now - timedelta(days=2), status="open",
            stated_at=real_now - timedelta(days=5),
        ))
        db.commit()
    event = asyncio.run(resurfacing_mod.generate_resurfacing(USER, force=True))
    check("a nudge was produced", event is not None)
    check("it's the commitment, not the memory", event["memory_type"] == "open_loop")
    check("it names the commitment", crafted.get("loop") == "Call the landlord")
    check("the memory was not used", "memory" not in crafted)

    # ------------------------------------------------------------------
    print("\n8. Reacting to a commitment nudge closes it")
    res = resurfacing_mod.react(event["id"], "helpful", USER)
    check("the reaction is recorded", res["status"] == "acted")
    with SessionLocal() as db:
        check("'done' actually closes the loop", db.get(OpenLoop, overdue_id).status == "done")

    dropped_id = loops.add_open_loop("Reorganise the bookshelf", USER, "t1", None, wed)
    with SessionLocal() as db:
        db.add(Resurfacing(
            id="ev-2", user_id=USER, memory_id=dropped_id, memory_type="open_loop",
            message="x", provenance="y", score=0.5, status="pending", created_at=wed,
        ))
        db.commit()
    resurfacing_mod.react("ev-2", "forget", USER)
    with SessionLocal() as db:
        check("'forget' drops it rather than deleting it",
              db.get(OpenLoop, dropped_id).status == "dropped")

    # ------------------------------------------------------------------
    print("\n9. Loops are private to their owner")
    loops.add_open_loop("Someone else's task", "other-user", "t9", None, wed)
    check("another user's loop isn't listed",
          all(l["description"] != "Someone else's task" for l in client.get("/loops").json()))
    with SessionLocal() as db:
        theirs = db.query(OpenLoop).filter(OpenLoop.user_id == "other-user").first()
    check("and can't be resolved",
          client.post(f"/loops/{theirs.id}/resolve", json={"status": "done"}).status_code == 404)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All open loop checks passed.")


if __name__ == "__main__":
    main_test()
