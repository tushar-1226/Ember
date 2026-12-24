"""
Tests for the background model's backups.

Background jobs (memory extraction, contradiction checks, people, follow-ups)
run on BACKGROUND_MODEL_KEY. When it fails or times out, the same call goes to
the next backup, and a model that just failed is tried last for a while, so a
hung model costs one timeout every few minutes rather than one per call. A
model whose provider may keep the user's data (Gemini on the free tier) is
never a backup. Onboarding tries the backups first, since someone is waiting.
The Privacy Center names the backups. No network: ChatOpenAI is faked.
"""
import asyncio
import os
import time
import uuid

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-background-checks-0123")
os.environ["GROQ_API_KEY"] = "test-groq-key"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ.setdefault("NEMOTRON_API_KEY", "test-nim-key")

import langchain_openai
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import agent.models as models
import agent.model_health as model_health

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


# model id -> exception to raise, or None to answer
BEHAVIOUR = {}
CALLS = []
BUILT = []


class FakeChatOpenAI:
    def __init__(self, model, max_retries=2, timeout=None, base_url=None, **kw):
        self.model = model
        BUILT.append({"model": model, "max_retries": max_retries, "timeout": timeout, "base_url": base_url})

    def _answer(self):
        CALLS.append(self.model)
        err = BEHAVIOUR.get(self.model)
        if err:
            raise err
        return AIMessage(content=f"answer from {self.model}")

    async def ainvoke(self, input, config=None, **kw):
        return self._answer()

    def invoke(self, input, config=None, **kw):
        return self._answer()


langchain_openai.ChatOpenAI = FakeChatOpenAI

PRIMARY = models.get_model(models.BACKGROUND_MODEL_KEY)["model"]
QWEN = "qwen/qwen3.8-27b"
OSS = "openai/gpt-oss-20b"


def reset():
    BEHAVIOUR.clear()
    CALLS.clear()
    BUILT.clear()
    models._bg_failed_until.clear()
    model_health._status.clear()


def ask(temperature=0.0):
    return asyncio.run(models.background_llm(temperature).ainvoke([HumanMessage(content="hi")]))


def run():
    print("1. Defaults")
    names = [b["model"] for b in models.background_backups()]
    check("backups are qwen then gpt-oss-20b on Groq", names == [QWEN, OSS])
    check("backups use Groq's endpoint", all("groq.com" in b["base_url"] for b in models.background_backups()))

    print("2. Primary answers")
    reset()
    r = ask()
    check("primary's answer is returned", r.content == f"answer from {PRIMARY}")
    check("backups are not called", CALLS == [PRIMARY])
    check("primary has no client retries when backups exist", BUILT[0]["max_retries"] == 0)
    check("backups have a shorter timeout", BUILT[1]["timeout"] < BUILT[0]["timeout"])

    print("3. Primary times out")
    reset()
    BEHAVIOUR[PRIMARY] = TimeoutError("no first byte")
    r = ask()
    check("the first backup answers", r.content == f"answer from {QWEN}")
    check("primary was tried first", CALLS == [PRIMARY, QWEN])
    CALLS.clear()
    r = ask()
    check("next call skips the resting primary", CALLS == [QWEN])
    check("still answered", r.content == f"answer from {QWEN}")

    print("4. Cooldown ends")
    for k in list(models._bg_failed_until):
        models._bg_failed_until[k] = time.time() - 1
    BEHAVIOUR.clear()
    CALLS.clear()
    ask()
    check("primary is tried first again", CALLS == [PRIMARY])
    check("a success clears its record", not any(k.endswith(PRIMARY) for k in models._bg_failed_until))

    print("5. Primary and first backup fail")
    reset()
    BEHAVIOUR[PRIMARY] = RuntimeError("404 Function not found")
    BEHAVIOUR[QWEN] = RuntimeError("429 rate limited")
    r = ask()
    check("the second backup answers", r.content == f"answer from {OSS}")
    check("in order", CALLS == [PRIMARY, QWEN, OSS])

    print("6. Every model fails")
    reset()
    for m in (PRIMARY, QWEN, OSS):
        BEHAVIOUR[m] = RuntimeError(f"{m} down")
    try:
        ask()
        raised = None
    except RuntimeError as e:
        raised = str(e)
    check("the last error is raised", raised == f"{OSS} down")
    check("all three were tried", CALLS == [PRIMARY, QWEN, OSS])
    CALLS.clear()
    try:
        ask()
    except RuntimeError:
        pass
    check("all resting: still tries every model, in order", CALLS == [PRIMARY, QWEN, OSS])

    print("7. Sync invoke")
    reset()
    BEHAVIOUR[PRIMARY] = TimeoutError()
    r = models.background_llm().invoke("prompt")
    check("sync call falls back too", r.content == f"answer from {QWEN}" and CALLS == [PRIMARY, QWEN])

    print("8. The chat's health probe doesn't decide")
    reset()
    model_health.record(models.BACKGROUND_MODEL_KEY, False, error="no first byte in 20 s")
    ask()
    check("a slow first byte in chat doesn't send background jobs to the backups", CALLS == [PRIMARY])

    print("9. Onboarding prefers the backup")
    reset()

    async def in_task():
        models.prefer_backup_for_background()
        await models.background_llm().ainvoke("x")

    async def outer():
        await asyncio.get_running_loop().create_task(in_task())
        first = list(CALLS)
        CALLS.clear()
        await models.background_llm().ainvoke("y")
        return first, list(CALLS)

    first, after = asyncio.run(outer())
    check("inside the task, the backup goes first", first == [QWEN])
    check("the caller's own calls are unaffected", after == [PRIMARY])

    print("10. Privacy limits on backups")
    saved = models.BACKGROUND_BACKUPS
    models.BACKGROUND_BACKUPS = "gemini:gemini-2.5-flash,groq:openai/gpt-oss-20b,nosuch:model"
    check("Gemini is never a backup, unknown keys are ignored",
          [b["model"] for b in models.background_backups()] == [OSS])
    models.BACKGROUND_BACKUPS = ""
    reset()
    check("empty setting turns backups off", models.background_backups() == [])
    BEHAVIOUR[PRIMARY] = TimeoutError("slow")
    try:
        ask()
        raised = False
    except TimeoutError:
        raised = True
    check("without backups the primary's error is raised", raised and CALLS == [PRIMARY])
    check("without backups the client keeps its retries", BUILT[0]["max_retries"] == 2)
    models.BACKGROUND_BACKUPS = saved
    groq_key = os.environ.pop("GROQ_API_KEY")
    check("no Groq key, no Groq backups", models.background_backups() == [])
    os.environ["GROQ_API_KEY"] = groq_key

    print("11. Privacy Center")
    import agent.privacy as privacy

    rows = {p["what"]: p["detail"] for p in privacy.processing()}
    check("names the backups", "Learning backup" in rows and QWEN in rows["Learning backup"] and OSS in rows["Learning backup"])
    check("says welcome answers go there first", "welcome screen" in rows.get("Learning backup", ""))

    print("12. Onboarding's extraction runs with the backup first")
    from database import Base, ChatSession, OpenLoop, PrivacySettings, SemanticFact, User
    import database
    import main
    import agent.onboarding as onboarding

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        User.__table__, SemanticFact.__table__, ChatSession.__table__,
        OpenLoop.__table__, PrivacySettings.__table__,
    ])
    SessionLocal = sessionmaker(bind=engine)
    database.SessionLocal = main.SessionLocal = onboarding.SessionLocal = privacy.SessionLocal = SessionLocal
    uid = str(uuid.uuid4())
    with SessionLocal() as db:
        db.add(User(id=uid, email="bg@example.com", password_hash="x"))
        db.commit()

    async def extract(message, user_id, thread_id=None):
        await models.background_llm().ainvoke(message)

    async def onboard():
        await onboarding.complete(uid, work="I teach physics.", extract=extract)
        await onboarding.wait_for_extraction(uid)
        during = list(CALLS)
        CALLS.clear()
        await models.background_llm().ainvoke("later")
        return during, list(CALLS)

    reset()
    during, later = asyncio.run(onboard())
    check("onboarding extraction went to the backup first", during == [QWEN])
    check("the request's own context still starts with the primary", later == [PRIMARY])


if __name__ == "__main__":
    run()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED")
        raise SystemExit(1)
    print("All background model checks passed.")
