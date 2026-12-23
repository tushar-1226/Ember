"""
Model registry — the single source of truth for every model Ember can use.

Both the backend (agent/graph.py) and the frontend dropdown (via GET /models)
read from here, so the picker can never drift out of sync with what's actually
wired again. Each entry declares the model's *special ability* and the generation
settings that unlock it, so selecting a model genuinely changes behavior.
"""

import os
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


def background_llm(temperature: float = 0.0):
    """A ChatOpenAI for background jobs, on BACKGROUND_MODEL_KEY.

    Every background job builds its model here, so a retired NIM model is one
    .env change, not a hunt through the codebase. Reasoning models are run at
    low effort: these are short, structured tasks, and they run on every message.
    """
    from langchain_openai import ChatOpenAI

    spec = get_model(BACKGROUND_MODEL_KEY)
    extra = dict(spec.get("extra_body") or {})
    if "reasoning_effort" in extra:
        extra["reasoning_effort"] = "low"
    return ChatOpenAI(
        model=spec["model"],
        api_key=spec["api_key"],
        base_url=spec["base_url"],
        temperature=temperature,
        timeout=float(os.getenv("BACKGROUND_LLM_TIMEOUT", "60")),
        max_retries=2,
        extra_body=extra,
    )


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
