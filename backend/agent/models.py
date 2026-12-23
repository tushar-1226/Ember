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


def model_keys(fallback_only: bool = False) -> List[str]:
    """Registered model keys, in dropdown order. With fallback_only, just the
    ones a failed reply may fall back to: the chain doesn't assume any one
    model is still alive (NIM availability has shifted within a day), but a
    model that hangs instead of failing would hold every fallback for
    LLM_TIMEOUT, so those are marked "fallback": False and left out."""
    return [
        k for k, m in _REGISTRY.items()
        if not m.get("retired") and (not fallback_only or m.get("fallback", True))
    ]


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
        }
        for key, m in _REGISTRY.items()
        if not m.get("retired")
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
    if key not in _REGISTRY or _REGISTRY[key].get("retired"):
        key = DEFAULT_MODEL_KEY
    m = _REGISTRY[key]
    return {
        "key": key,
        "model": os.getenv(m["env_model"], m["default_model"]),
        "api_key": os.getenv(m["env_key"]) or os.getenv("NEMOTRON_API_KEY"),
        "base_url": _NIM_BASE_URL,
        "temperature": m["temperature"],
        "top_p": m["top_p"],
        "extra_body": m["extra_body"],
        "persona_hint": m["persona_hint"],
        "kind": m["kind"],
        "label": m["label"],
    }
