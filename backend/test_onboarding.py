"""
Tests for the welcome steps and the user's own settings.

New accounts are sent through the welcome steps; anyone with a chat or a
memory is not. The answers are kept: name and reply style as settings that
reach every turn's prompt, work and focus through the extractor into memory,
all of it filed under one session so the last step can show what was learned.
Privacy holds: with memory paused, or the name on a blocked topic, nothing is
written to memory. Skipping counts as done. The profile can be read, changed
and cleared, and only by its owner.
"""
import asyncio
import os
import uuid

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-onboarding-checks-0123")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import Base, ChatSession, OpenLoop, PrivacySettings, SemanticFact, User
import main
import agent.onboarding as onboarding
import agent.privacy as privacy
import agent.graph as graph
from agent.auth import get_current_user
from agent.memory import MemoryStore

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def run():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        User.__table__, SemanticFact.__table__, ChatSession.__table__,
        OpenLoop.__table__, PrivacySettings.__table__,
    ])
    SessionLocal = sessionmaker(bind=engine)
    database.SessionLocal = main.SessionLocal = onboarding.SessionLocal = privacy.SessionLocal = SessionLocal

    def add_fact(fact, category, entity, user_id, session_id=None, **kw):
        with SessionLocal() as db:
            fid = str(uuid.uuid4())
            db.add(SemanticFact(id=fid, user_id=user_id, fact=fact, category=category,
                                entity=entity, session_id=session_id, status="active", confidence=1.0))
            db.commit()
            return fid

    MemoryStore.add_semantic = staticmethod(add_fact)
    extracted = []

    async def fake_extract(message, user_id, thread_id=None):
        """Stands in for the model: one fact per line, a commitment for 'finish'."""
        extracted.append((message, user_id, thread_id))
        if privacy.get_settings(user_id)["memory_paused"]:
            return
        for line in message.splitlines():
            add_fact(line.split(": ", 1)[1], "about", "user", user_id, session_id=thread_id)
        if "finish" in message:
            with SessionLocal() as db:
                db.add(OpenLoop(id=str(uuid.uuid4()), user_id=user_id, session_id=thread_id,
                                description="finish the thesis draft", due_hint="Friday"))
                db.commit()

    def new_user(email):
        uid = str(uuid.uuid4())
        with SessionLocal() as db:
            db.add(User(id=uid, email=email, password_hash="!no-password"))
            db.commit()
        return uid

    print("\n1. Who sees the welcome steps")
    fresh = new_user("fresh@example.com")
    check("a new account is not done", onboarding.status(fresh)["done"] is False)
    chatter = new_user("chatter@example.com")
    with SessionLocal() as db:
        db.add(ChatSession(id="c1", user_id=chatter, title="hi"))
        db.commit()
    check("someone who has chatted is done", onboarding.status(chatter)["done"] is True)
    rememberer = new_user("mem@example.com")
    add_fact("likes tea", "pref", "user", rememberer)
    check("someone with memories is done", onboarding.status(rememberer)["done"] is True)
    check("an unknown account is never routed", onboarding.status("ghost")["done"] is True)

    print("\n2. Completing the steps")
    slow = {"gate": None}

    async def slow_extract(*a, **k):
        await slow["gate"].wait()  # a model that takes its time
        await fake_extract(*a, **k)

    async def complete_then_learn():
        slow["gate"] = asyncio.Event()
        first = await onboarding.complete(
            fresh, display_name="  Asha   K ", work="I teach physics at a college.",
            focus="I need to finish the thesis draft by Friday.", reply_style="Short and direct. Hinglish is fine.",
            extract=slow_extract,
        )
        busy = onboarding.is_extracting(fresh)
        slow["gate"].set()
        await onboarding.wait_for_extraction(fresh)
        return first, busy, onboarding.is_extracting(fresh)

    first, busy, still = asyncio.run(complete_then_learn())
    check("returns before the model finishes", first["extracting"] is True and busy is True)
    check("only the name is known at first", [f["fact"] for f in first["facts"]] == ["The user's name is Asha K."])
    check("extraction finishes and is no longer reported", still is False)
    result = {**first, **onboarding.learned(fresh)}
    check("name kept on one line", result["display_name"] == "Asha K")
    check("reply style kept", result["reply_style"] == "Short and direct. Hinglish is fine.")
    sid = onboarding.session_id_for(fresh)
    check("extractor got work and focus as one first-person message, in the onboarding session",
          extracted[-1] == ("About me and my work: I teach physics at a college.\n"
                            "What's on my plate right now: I need to finish the thesis draft by Friday.", fresh, sid))
    facts = [f["fact"] for f in result["facts"]]
    check("name stored as a memory", "The user's name is Asha K." in facts)
    check("work and focus stored", "I teach physics at a college." in facts and len(facts) == 3)
    check("commitment returned", [c["description"] for c in result["commitments"]] == ["finish the thesis draft"])
    check("now done", onboarding.status(fresh)["done"] is True)
    check("memory not paused", result["memory_paused"] is False)

    print("\n3. Empty answers write nothing")
    quiet = new_user("quiet@example.com")
    n = len(extracted)
    result = asyncio.run(onboarding.complete(quiet, extract=fake_extract))
    check("no extraction call", len(extracted) == n and result["extracting"] is False)
    check("no memories", result["facts"] == [] and result["commitments"] == [])
    check("still done", onboarding.status(quiet)["done"] is True)

    print("\n4. Privacy holds")
    paused = new_user("paused@example.com")
    privacy.save_settings(paused, memory_paused=True)

    async def complete_and_wait(uid, **kw):
        r = await onboarding.complete(uid, extract=fake_extract, **kw)
        await onboarding.wait_for_extraction(uid)
        return {**r, **onboarding.learned(uid)}

    result = asyncio.run(complete_and_wait(paused, display_name="Ravi", work="I build bridges.", reply_style="Detailed"))
    check("paused: nothing in memory", result["facts"] == [])
    check("paused: reported to the page", result["memory_paused"] is True)
    check("paused: settings still saved (they're not memories)", result["display_name"] == "Ravi")
    blocked = new_user("blocked@example.com")
    privacy.save_settings(blocked, blocked_topics=["meera"])
    result = asyncio.run(complete_and_wait(blocked, display_name="Meera"))
    check("a name on a blocked topic isn't stored as a memory", result["facts"] == [])

    print("\n5. The prompt")
    block = onboarding.prompt_block(fresh)
    check("prompt carries the name", "The user's name is Asha K." in block)
    check("prompt carries the style, under the no-emoji rule", "Short and direct. Hinglish is fine." in block and "no emojis" in block)
    check("no settings, no block", onboarding.prompt_block(quiet) == "" and onboarding.prompt_block(None) == "")
    check("the graph's lookup returns the same", graph._own_settings(fresh) == block)

    print("\n5b. Open commitments reach the prompt")
    import agent.open_loops as open_loops
    open_loops.SessionLocal = SessionLocal
    block = open_loops.prompt_block(fresh)
    check("the onboarding commitment is listed", "finish the thesis draft" in block and '"Friday"' in block)
    check("no commitments, no block", open_loops.prompt_block(quiet) == "")
    check("left out when answering as of a past date",
          graph._open_commitments(fresh, {"configurable": {"as_of": "2026-01-01"}}) == ""
          and graph._open_commitments(fresh, {"configurable": {}}) == block)

    print("\n6. Endpoints")
    current = {"user": new_user("api@example.com")}
    main.app.dependency_overrides[get_current_user] = lambda: current["user"]
    client = TestClient(main.app)
    r = client.get("/onboarding")
    check("GET /onboarding: not done", r.status_code == 200 and r.json()["done"] is False)
    r = client.get("/onboarding/learned")
    check("GET /onboarding/learned", r.status_code == 200 and r.json() == {"extracting": False, "facts": [], "commitments": []})
    r = client.post("/onboarding/skip")
    check("skip marks done", r.status_code == 200 and client.get("/onboarding").json()["done"] is True)
    r = client.put("/me/profile", json={"display_name": "Dev"})
    check("set the name", r.status_code == 200 and r.json() == {"display_name": "Dev", "reply_style": None})
    r = client.put("/me/profile", json={"reply_style": "Bullet points"})
    check("set the style, name untouched", r.json() == {"display_name": "Dev", "reply_style": "Bullet points"})
    r = client.put("/me/profile", json={"display_name": ""})
    check("empty string clears", r.json()["display_name"] is None and r.json()["reply_style"] == "Bullet points")
    check("GET /me/profile", client.get("/me/profile").json()["reply_style"] == "Bullet points")
    r = client.post("/onboarding", json={"work": "x" * 5000})
    check("an answer far too long: 413", r.status_code == 413)
    current["user"] = "ghost"
    check("profile of a missing account: 404", client.put("/me/profile", json={"display_name": "x"}).status_code == 404)
    main.app.dependency_overrides.clear()

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED")
        raise SystemExit(1)
    print("All onboarding checks passed.")


if __name__ == "__main__":
    run()
