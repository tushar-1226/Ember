"""
Model registry — the single source of truth for every model Ember can use.

Both the backend (agent/graph.py) and the frontend dropdown (via GET /models)
read from here, so the picker can never drift out of sync with what's actually
wired again. Each entry declares the model's *special ability* and the generation
settings that unlock it, so selecting a model genuinely changes behavior.
"""

import contextvars
import os
import time
from typing import Any, Dict, List

# The chat model a conversation starts on, and the first fallback. Inkling
# since 2026-12-22: nemotron-3-ultra started answering 404 "not found for
# account" that day, after chat (nemotron-3-super) and lite (nemotron-3-nano)
# had already reached end of life. Set DEFAULT_MODEL_KEY in .env to move it.
DEFAULT_MODEL_KEY = os.getenv("DEFAULT_MODEL_KEY", "inkling")
# The model behind Ember's background jobs: memory extraction, contradiction
# checks, consolidation, reflections, resurfacing nudges, follow-up suggestions.
BACKGROUND_MODEL_KEY = os.getenv("BACKGROUND_MODEL_KEY", "inkling")
_NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"

# Ordered — this is also the dropdown order. Each model is tuned for its strength.
_REGISTRY: Dict[str, Dict[str, Any]] = {
    "nemotron": {
        "label": "Ember Reasoning",
        "ability": "Deep reasoning",
        "description": "Powerful thinking model. Best for hard, multi-step problems and careful analysis.",
        "kind": "chat",
        "env_key": "NEMOTRON_API_KEY",
        "env_model": "NEMOTRON_MODEL",
        "default_model": "meta/llama-3.1-70b-instruct",
        "temperature": 0.6,
        "top_p": 0.95,
        # NOTE: "reasoning_budget" (-> thinking_token_budget) 400s on the current
        # NIM vLLM V2 model runner deployment for this model — enable_thinking
        # alone still turns on chain-of-thought without hitting that error.
        "extra_body": {"chat_template_kwargs": {"enable_thinking": True}},
        "persona_hint": "Think step by step and reason carefully before answering.",
    },
    # NOTE: the rest of the old lineup (deepseek/mistral/gemma/nvidia-image/qwen/
    # glm/kimi/indian) pointed at NVIDIA NIM model ids that are now either
    # globally EOL'd or not entitled on this account — verified by direct API
    # calls, not assumption. This account's entitlement turned out to be
    # narrower and less stable than it looked: a first replacement lineup
    # (Meta Llama 3.1 70B/8B) worked for exactly one day before NVIDIA
    # deprecated the entire Llama 3.1/3.3 family in one pass (2026-08-26).
    # Standardizing on the nvidia/nemotron-* family instead — same publisher
    # as the one model that's survived every deprecation wave so far, and the
    # only family confirmed entitled across multiple size tiers on this
    # account. Re-verify with the live NIM catalog before trusting these
    # blindly again; nothing about "currently listed" has proven durable.
    "chat": {
        "label": "Ember Chat",
        "ability": "Fast & balanced",
        "description": "Quick, well-rounded replies for everyday conversation and code.",
        "kind": "chat",
        "env_key": "CHAT_API_KEY",
        "env_model": "CHAT_MODEL",
        "default_model": "nvidia/nemotron-3-super-120b-a12b",
        # NIM returns 410 Gone for this id (checked 2026-12-22). Kept so an old
        # saved choice resolves, but hidden from the dropdown and the fallbacks.
        "retired": True,
        "temperature": 0.7,
        "top_p": 0.95,
        "extra_body": {},
        "persona_hint": "Be warm, natural, and concise. Prioritize correct, well-structured code when asked.",
    },
    "lite": {
        "label": "Ember Lite",
        "ability": "Light & fast",
        "description": "Snappy, low-latency answers for quick questions and everyday chat.",
        "kind": "chat",
        "env_key": "LITE_API_KEY",
        "env_model": "LITE_MODEL",
        "default_model": "nvidia/nemotron-3-nano-30b-a3b",
        # NIM returns 410 Gone for this id (checked 2026-12-22). Kept so an old
        # saved choice resolves, but hidden from the dropdown and the fallbacks.
        "retired": True,
        "temperature": 0.7,
        "top_p": 0.95,
        "extra_body": {},
        "persona_hint": "Answer briefly and directly.",
    },
    # Keys carried over from the rememberance project (2026-12-22). Each one
    # has its own NIM key. All three ids are in the live catalog; inkling
    # answered on first probe, kimi and minimax were queueing (no first byte
    # within 90s) at the time, so they sit last in the fallback chain.
    "inkling": {
        "label": "Ember Inkling",
        "ability": "Compact reasoning",
        "description": "Small thinking model. Reasons before it answers, at low cost.",
        "kind": "chat",
        "env_key": "INKLING_API_KEY",
        "env_model": "INKLING_MODEL",
        "default_model": "thinkingmachines/inkling-2-mini",
        "temperature": 1.0,
        "top_p": 1.0,
        # medium, not high: high took ~5.7 s to the first token in chat.
        "extra_body": {"reasoning_effort": "medium"},
        "persona_hint": "Reason carefully, then answer clearly.",
    },
    # Added 2026-12-24, after NIM's kimi, minimax and glm had sat silent for two
    # days. Measured that day: first byte in 0.65 s, tool calls work, and the
    # free tier's response headers say 100 requests a day and 8,000 tokens a
    # minute per model. So it is the first fallback after the default, and not
    # a background model: extraction runs on every message and would spend the
    # day's quota by lunchtime. Health checks list models instead of chatting.
    "groq": {
        "label": "Ember Groq",
        "ability": "Very fast",
        "description": "OpenAI's open gpt-oss 120B on Groq. Answers in about a second; the free tier allows roughly 100 replies a day.",
        "kind": "chat",
        "provider": "Groq",
        "env_key": "GROQ_API_KEY",
        "env_model": "GROQ_MODEL",
        "default_model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "temperature": 0.7,
        "top_p": 1.0,
        "extra_body": {"reasoning_effort": "medium"},
        "persona_hint": "Be clear and direct.",
        "fallback_priority": 10,
        "health_probe": "list",
    },
    # Added 2026-12-24. gemini-2.5-flash answered (first byte 3.6-7.6 s); the
    # newer flash models were overloaded (503) or silent that day. Google's
    # free tier may use prompts to improve its products, so Gemini is never
    # used as an automatic fallback: it only sees a message the user chose to
    # send to it, and the Privacy Center says so.
    "gemini": {
        "label": "Ember Gemini",
        "ability": "Google Flash",
        "description": "Google's Gemini 2.5 Flash. On Google's free tier, chats may be used to improve Google's products.",
        "kind": "chat",
        "provider": "Google",
        "env_key": "GEMINI_API_KEY",
        "env_model": "GEMINI_MODEL",
        "default_model": "gemini-2.5-flash",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "temperature": 0.7,
        "top_p": 0.95,
        "extra_body": {"reasoning_effort": "low"},
        "persona_hint": "Be clear and helpful.",
        "fallback": False,
        "health_probe": "list",
        "data_note": "Google's free tier may use prompts to improve Google's products.",
    },
    "kimi": {
        "label": "Ember Kimi",
        "ability": "Long-context agent",
        "description": "Large multimodal model for long documents and multi-step work.",
        "kind": "chat",
        "env_key": "KIMI_API_KEY",
        "env_model": "KIMI_MODEL",
        "default_model": "moonshotai/kimi-k3.1-pro",
        "temperature": 0.7,
        "top_p": 0.95,
        "extra_body": {"reasoning_effort": "low"},
        "persona_hint": "Use the full context you are given; be thorough but organized.",
        "fallback": False,
    },
    "minimax": {
        "label": "Ember Flash",
        "ability": "Fast multimodal",
        "description": "Quick multimodal model for everyday chat and images.",
        "kind": "chat",
        "env_key": "MINIMAX_API_KEY",
        "env_model": "MINIMAX_MODEL",
        "default_model": "minimaxai/minimax-m3.1-flash",
        "temperature": 1.0,
        "top_p": 0.95,
        "extra_body": {},
        "persona_hint": "Be quick and natural.",
        "fallback": False,
    },
    # Added 2026-12-22. Listed in the NIM catalog with a valid key, but NIM
    # didn't answer within 150 s when it was added, so like kimi and minimax
    # it can be picked from the dropdown but isn't tried automatically.
    "glm": {
        "label": "Ember GLM",
        "ability": "Agentic & versatile",
        "description": "Fast general model, good at tool use and multi-step tasks.",
        "kind": "chat",
        "env_key": "GLM_API_KEY",
        "env_model": "GLM_MODEL",
        "default_model": "z-ai/glm-5.3-flash",
        "temperature": 0.7,
        "top_p": 0.95,
        "extra_body": {},
        "persona_hint": "Be clear and practical; plan before acting on multi-step tasks.",
        "fallback": False,
    },
}


def _offered(m: Dict[str, Any]) -> bool:
    """Not retired, and runnable: a model on its own provider (not NIM) needs
    its own key, since the NIM key would only be refused there."""
    if m.get("retired"):
        return False
    return bool(os.getenv(m["env_key"])) if m.get("base_url") else True


def model_keys(fallback_only: bool = False) -> List[str]:
    """Offered model keys, in dropdown order. With fallback_only, just the
    ones a failed reply may fall back to, best first: the chain doesn't assume
    any one model is still alive (NIM availability has shifted within a day),
    but a model that hangs instead of failing, or one whose provider may keep
    the user's data, is marked "fallback": False and left out."""
    keys = [
        k for k, m in _REGISTRY.items()
        if _offered(m) and (not fallback_only or m.get("fallback", True))
    ]
    if fallback_only:
        keys.sort(key=lambda k: _REGISTRY[k].get("fallback_priority", 50))
    return keys


def list_models() -> List[Dict[str, Any]]:
    """Public metadata for the frontend dropdown (no keys/params leaked).
    Retired models are left out; `default` marks the one a new chat starts on;
    `available` is the last health probe (agent/model_health.py): True, False
    for a model that isn't answering, or None when it hasn't been checked."""
    from agent.model_health import status

    return [
        {
            "key": key,
            "label": m["label"],
            "ability": m["ability"],
            "description": m["description"],
            "kind": m["kind"],
            "default": key == DEFAULT_MODEL_KEY,
            "available": status(key),
            "provider": m.get("provider", "NVIDIA NIM"),
        }
        for key, m in _REGISTRY.items()
        if _offered(m)
    ]


# Backups for background jobs, tried in order when the background model fails
# or doesn't answer in time: "registry_key:model_id", comma separated; empty
# turns them off. Groq's free tier allows 100 requests a day per model, and
# each model has its own quota, so these two don't spend the chat fallback's
# (gpt-oss-120b). Measured 2026-12-24 on an extraction prompt: both answered
# in about a second; inkling took 42 s. qwen caught a commitment gpt-oss-20b
# missed, so it goes first.
BACKGROUND_BACKUPS = os.getenv("BACKGROUND_BACKUPS", "groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-20b")
_BACKGROUND_TIMEOUT = float(os.getenv("BACKGROUND_LLM_TIMEOUT", "60"))
_BACKUP_TIMEOUT = float(os.getenv("BACKGROUND_BACKUP_TIMEOUT", "30"))
# How long a model that just failed a background job is tried last instead of
# first, so one that hangs costs one timeout every few minutes, not every call.
_BACKGROUND_COOLDOWN = float(os.getenv("BACKGROUND_COOLDOWN", "300"))

_bg_failed_until: Dict[str, float] = {}
_bg_prefer_backup = contextvars.ContextVar("ember_bg_prefer_backup", default=False)


def background_backups() -> List[Dict[str, Any]]:
    """The backups that can run: offered, keyed, and allowed to receive a
    message the user didn't send to them (a "fallback": False model, such as
    Gemini on Google's free tier, never is)."""
    out = []
    for item in BACKGROUND_BACKUPS.split(","):
        key, _, model = item.strip().partition(":")
        m = _REGISTRY.get(key)
        if not model or not m or not _offered(m) or m.get("fallback") is False:
            continue
        spec = get_model(key)
        if not spec["api_key"]:
            continue
        out.append({**spec, "model": model.strip()})
    return out


def prefer_backup_for_background() -> None:
    """For the rest of the current task, try the backups before the background
    model. For jobs someone is waiting on (onboarding), where 1 s beats 40 s.
    Tasks started from here inherit it; the caller's own context does not."""
    _bg_prefer_backup.set(True)


class BackgroundModel:
    """The background model with its backups behind it.

    Background jobs only call invoke/ainvoke with a list of messages or a
    prompt, so this offers those two. The first model that answers wins;
    each one that fails is tried last for _BACKGROUND_COOLDOWN seconds. If
    every model fails, the last error is raised, as a single model's would be.
    """

    def __init__(self, temperature: float = 0.0):
        self.temperature = temperature

    def _links(self) -> List[Any]:
        from langchain_openai import ChatOpenAI

        primary = get_model(BACKGROUND_MODEL_KEY)
        backups = background_backups()
        links = []
        for spec, timeout in [(primary, _BACKGROUND_TIMEOUT)] + [(b, _BACKUP_TIMEOUT) for b in backups]:
            extra = dict(spec.get("extra_body") or {})
            if "reasoning_effort" in extra:
                extra["reasoning_effort"] = "low"
            name = f"{spec['key']}:{spec['model']}"
            llm = ChatOpenAI(
                model=spec["model"],
                api_key=spec["api_key"],
                base_url=spec["base_url"],
                temperature=self.temperature,
                timeout=timeout,
                # With backups, a failure moves on at once; the client's own
                # retries used to turn one hung call into three timeouts.
                max_retries=0 if backups else 2,
                extra_body=extra,
            )
            links.append((name, llm))
        if _bg_prefer_backup.get() and len(links) > 1:
            links = links[1:] + links[:1]

        # Only a background job's own failure rests a model, not the chat's
        # health probe: that one times the first byte (20 s), and inkling,
        # which takes ~40 s to reason but then answers, fails it. Following
        # the probe would send every background job to the backups and spend
        # their daily quota by mid-morning.
        def resting(item) -> bool:
            return _bg_failed_until.get(item[0], 0) > time.time()

        # Stable sort: models that recently failed go last, still in order.
        return sorted(links, key=resting)

    def _failed(self, name: str, error: BaseException, more: bool) -> None:
        _bg_failed_until[name] = time.time() + _BACKGROUND_COOLDOWN
        then = "trying the next model" if more else "no model left"
        print(f"Background model {name} failed ({type(error).__name__}); {then}.")

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        links = self._links()
        for i, (name, llm) in enumerate(links):
            try:
                result = await (llm.ainvoke(input, config, **kwargs) if config is not None else llm.ainvoke(input, **kwargs))
            except Exception as e:
                self._failed(name, e, i + 1 < len(links))
                if i + 1 == len(links):
                    raise
                continue
            _bg_failed_until.pop(name, None)
            return result

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        links = self._links()
        for i, (name, llm) in enumerate(links):
            try:
                result = llm.invoke(input, config, **kwargs) if config is not None else llm.invoke(input, **kwargs)
            except Exception as e:
                self._failed(name, e, i + 1 < len(links))
                if i + 1 == len(links):
                    raise
                continue
            _bg_failed_until.pop(name, None)
            return result


def background_llm(temperature: float = 0.0) -> BackgroundModel:
    """The model for background jobs: BACKGROUND_MODEL_KEY, then the backups.

    Every background job builds its model here, so a retired NIM model is one
    .env change, not a hunt through the codebase. Reasoning models are run at
    low effort: these are short, structured tasks, and they run on every message.
    """
    return BackgroundModel(temperature)


def get_model(key: str) -> Dict[str, Any]:
    """Resolve a model key to a runnable config (model id + key from the env)."""
    # An unknown or retired key (say, a choice saved in the browser before the
    # model was retired) runs on the default instead of failing.
    if key not in _REGISTRY or not _offered(_REGISTRY[key]):
        key = DEFAULT_MODEL_KEY
    m = _REGISTRY[key]
    return {
        "key": key,
        "model": os.getenv(m["env_model"], m["default_model"]),
        # NIM models may share the Nemotron key; other providers need their own.
        "api_key": os.getenv(m["env_key"]) or ("" if m.get("base_url") else os.getenv("NEMOTRON_API_KEY")),
        "base_url": m.get("base_url", _NIM_BASE_URL),
        "provider": m.get("provider", "NVIDIA NIM"),
        "health_probe": m.get("health_probe", "chat"),
        "temperature": m["temperature"],
        "top_p": m["top_p"],
        "extra_body": m["extra_body"],
        "persona_hint": m["persona_hint"],
        "kind": m["kind"],
        "label": m["label"],
    }
