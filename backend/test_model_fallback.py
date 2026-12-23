"""
Tests for model health and the chat fallback.

A model that goes silent must not hold the reply hostage: a timed-out call
falls back to another model and marks the silent one down, the next turn
skips it without waiting, the reply says which model answered, and the
dropdown can tell which models are down. No network: the models are fakes.
"""
import os
import time

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["MODEL_HEALTH"] = "off"  # no background probes during the test

import httpx
from langchain_core.messages import AIMessage, HumanMessage

import agent.graph as graph
import agent.model_health as health
import agent.models as models
from agent.memory import MemoryStore

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


calls = []


class FakeLLM:
    def __init__(self, model):
        self.model = model

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        calls.append(self.model)
        if self.model == "silent-model":
            raise httpx.ReadTimeout("The read operation timed out")
        if self.model == "broken-model":
            raise RuntimeError("410 Gone")
        if self.model == "spent-model":
            raise RuntimeError("Error code: 429 - rate limit reached for requests per day")
        return AIMessage(content=f"hello from {self.model}")


def run():
    # Point the registry at fakes: glm is silent, kimi errors, inkling answers.
    real_get = models.get_model

    def fake_get(key):
        spec = dict(real_get(key))
        spec["model"] = {"glm": "silent-model", "kimi": "broken-model"}.get(spec["key"], spec["key"])
        return spec

    models.get_model = fake_get
    graph._build_llm = lambda spec: FakeLLM(spec["model"])
    MemoryStore.search_memories_weighted = staticmethod(lambda *a, **k: [])
    state = {"messages": [HumanMessage(content="hi")]}

    def turn(model_key):
        calls.clear()
        return graph.call_model(state, {"configurable": {"model_key": model_key, "user_id": "u1", "thread_id": "t1"}})["messages"][-1]

    print("\n1. A silent model falls back, and is remembered as down")
    reply = turn("glm")
    note = reply.response_metadata.get("model_fallback")
    check("the reply comes from the default model", reply.content == f"hello from {models.DEFAULT_MODEL_KEY}")
    check("it says which model was asked and which answered",
          note and note["requested"] == "glm" and note["used"] == calls[-1] and note["requested_label"] == "Ember GLM")
    check("the default model is tried first", calls[1] == models.DEFAULT_MODEL_KEY)
    check("the silent model is marked down", health.is_down("glm"))

    print("\n2. The next turn doesn't wait for it again")
    reply = turn("glm")
    check("the silent model isn't called at all", "silent-model" not in calls)
    check("and the reply still says what happened", reply.response_metadata.get("model_fallback", {}).get("requested") == "glm")

    print("\n3. A model that answers gets no note")
    reply = turn(models.DEFAULT_MODEL_KEY)
    check("no fallback note", "model_fallback" not in reply.response_metadata)

    print("\n4. Errors other than silence fall back without marking the model down")
    health._status.pop("kimi", None)
    reply = turn("kimi")
    check("an error still falls back", reply.response_metadata.get("model_fallback", {}).get("requested") == "kimi")
    check("but isn't mistaken for a hang", health.status("kimi") is None)

    print("\n5. Down models go last in the fallback order")
    health.record(models.DEFAULT_MODEL_KEY, False, error="probe failed")
    turn("kimi")
    others = [c for c in calls[1:]]
    check("a down default is tried after the healthy ones", others and others[0] != models.DEFAULT_MODEL_KEY)
    health._status.pop(models.DEFAULT_MODEL_KEY)

    print("\n6. Health results expire")
    health.record("minimax", True, 1.2)
    check("a fresh ok is reported", health.status("minimax") is True)
    health._status["minimax"]["checked_at"] = time.time() - health.TTL - 1
    check("an old one is unknown", health.status("minimax") is None)
    health.record("glm", False, error="x")
    health._status["glm"]["checked_at"] = time.time() - health.TTL / 2 - 1
    check("failures expire twice as fast, so a recovered model comes back", health.status("glm") is None)

    print("\n7. The dropdown sees it")
    health.record("glm", False, error="silent")
    listed = {m["key"]: m for m in models.list_models()}
    check("down models say so", listed["glm"]["available"] is False)
    check("unchecked ones are unknown, not down", listed["nemotron"]["available"] in (None, True))
    check("retired models stay hidden", "chat" not in listed and "lite" not in listed)

    print("\n8. Other providers")
    import asyncio
    os.environ.pop("GEMINI_API_KEY", None)
    os.environ["GROQ_API_KEY"] = "test-groq-key"
    models.get_model = real_get
    keys = models.model_keys()
    chain = models.model_keys(fallback_only=True)
    check("a provider with a key is offered", "groq" in keys)
    check("one without a key is hidden", "gemini" not in keys)
    check("and a saved choice of it runs on the default", models.get_model("gemini")["key"] == models.DEFAULT_MODEL_KEY)
    spec = models.get_model("groq")
    check("Groq runs on Groq, with its own key", spec["base_url"].startswith("https://api.groq.com") and spec["api_key"] == "test-groq-key")
    check("Groq is the first fallback after the default",
          [k for k in chain if k != models.DEFAULT_MODEL_KEY][0] == "groq")
    os.environ["GEMINI_API_KEY"] = "test-gemini-key"
    check("Gemini is offered once it has a key", "gemini" in models.model_keys())
    check("but never as an automatic fallback", "gemini" not in models.model_keys(fallback_only=True))
    check("the dropdown names each provider",
          {m["key"]: m["provider"] for m in models.list_models()}.get("groq") == "Groq")

    # Free-tier models are checked by listing, which spends no quota.
    real_client = httpx.AsyncClient
    seen = []
    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "openai/gpt-oss-120b"}, {"id": "models/gemini-2.5-flash"}]})
    httpx.AsyncClient = lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    health._status.clear()
    asyncio.run(health._probe("groq"))
    asyncio.run(health._probe("gemini"))
    check("listing finds the model, with or without a models/ prefix", health.status("groq") is True and health.status("gemini") is True)
    check("and no chat request is made", all(u.endswith("/models") for u in seen))
    os.environ["GROQ_MODEL"] = "openai/retired-model"
    asyncio.run(health._probe("groq"))
    check("a model the provider stopped offering is down", health.status("groq") is False)
    os.environ.pop("GROQ_MODEL")
    httpx.AsyncClient = real_client

    print("\n9. A spent quota")
    models.get_model = lambda key: {**real_get(key), "model": "spent-model"} if real_get(key)["key"] == "groq" else fake_get(key)
    health._status.clear()
    reply = turn("groq")
    check("falls back", reply.response_metadata.get("model_fallback", {}).get("requested") == "groq")
    check("and is skipped until the next check", health.is_down("groq"))
    calls.clear()
    turn("groq")
    check("so the next turn doesn't spend a request on it", "spent-model" not in calls)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} fallback check(s) failed.")
        raise SystemExit(1)
    print("All model fallback checks passed.")


if __name__ == "__main__":
    run()
