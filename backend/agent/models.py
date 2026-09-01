"""
Model registry — the single source of truth for every model Ember can use.

Both the backend (agent/graph.py) and the frontend dropdown (via GET /models)
read from here, so the picker can never drift out of sync with what's actually
wired again. Each entry declares the model's *special ability* and the generation
settings that unlock it, so selecting a model genuinely changes behavior.
"""

import os
from typing import Any, Dict, List

DEFAULT_MODEL_KEY = "nemotron"  # fastest + reliable — also the fallback target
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
        "temperature": 0.7,
        "top_p": 0.95,
        "extra_body": {},
        "persona_hint": "Answer briefly and directly.",
    },
}


def model_keys() -> List[str]:
    """All registered model keys, in dropdown order — used to build a
    fallback chain that doesn't assume any one specific model will still be
    alive (NIM model availability has proven to shift within a day)."""
    return list(_REGISTRY.keys())


def list_models() -> List[Dict[str, Any]]:
    """Public metadata for the frontend dropdown (no keys/params leaked)."""
    return [
        {
            "key": key,
            "label": m["label"],
            "ability": m["ability"],
            "description": m["description"],
            "kind": m["kind"],
        }
        for key, m in _REGISTRY.items()
    ]


def get_model(key: str) -> Dict[str, Any]:
    """Resolve a model key to a runnable config (model id + key from the env)."""
    m = _REGISTRY.get(key) or _REGISTRY[DEFAULT_MODEL_KEY]
    return {
        "key": key if key in _REGISTRY else DEFAULT_MODEL_KEY,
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
