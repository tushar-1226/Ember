"""
Text embeddings for memory search and document RAG.

One place decides which model turns text into vectors, and how long those
vectors are. database.py sizes its pgvector columns from EMBED_DIM, so the
schema and the model can't drift apart.

Providers (EMBED_PROVIDER in backend/.env):
  ollama  (default) a local model served by Ollama. No API key, and no
          dependency on a hosted model being retired: NVIDIA NIM ended two
          embedding models under Ember within three months (nv-embedqa-e5-v5
          on 2026-08-25, nemotron-3-embed-1b on 2026-11-23).
  nim     NVIDIA NIM's hosted embeddings, keyed by NEMOTRON_API_KEY.

Changing the model or its dimension makes every stored vector meaningless.
init_db() resizes the columns when EMBED_DIM changes; then run
`python reembed.py` to rebuild the vectors from the stored text.
"""

import os
from typing import List, Optional

import requests

EMBED_PROVIDER = os.getenv("EMBED_PROVIDER", "ollama").strip().lower()

_DEFAULTS = {
    # Multilingual, so Hinglish memories and queries land near each other.
    "ollama": {"model": "qwen3-embedding:0.6b", "dim": 1024},
    "nim": {"model": "nvidia/nemotron-3.5-embed-1b", "dim": 2048},
}
if EMBED_PROVIDER not in _DEFAULTS:
    raise RuntimeError(f"EMBED_PROVIDER must be one of {sorted(_DEFAULTS)}, got {EMBED_PROVIDER!r}")

EMBED_MODEL = os.getenv("EMBED_MODEL", _DEFAULTS[EMBED_PROVIDER]["model"])
EMBED_DIM = int(os.getenv("EMBED_DIM", _DEFAULTS[EMBED_PROVIDER]["dim"]))

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"

# Qwen3-Embedding is trained with an instruction on the query side only;
# stored passages are embedded as-is.
_QUERY_INSTRUCTION = (
    "Instruct: Given a question or message from a user, retrieve the memories "
    "about that user that help answer it\nQuery: "
)

_MAX_CHARS = 1500
_TIMEOUT = float(os.getenv("EMBED_TIMEOUT", "30"))


def _ollama(text: str, input_type: str) -> List[float]:
    if input_type == "query" and EMBED_MODEL.startswith("qwen3-embedding"):
        text = _QUERY_INSTRUCTION + text
    resp = requests.post(
        f"{OLLAMA_URL}/api/embed",
        json={"model": EMBED_MODEL, "input": text, "truncate": True},
        timeout=_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()["embeddings"][0]


def _nim(text: str, input_type: str) -> List[float]:
    resp = requests.post(
        f"{NIM_BASE_URL}/embeddings",
        headers={"Authorization": f"Bearer {os.getenv('NEMOTRON_API_KEY', '')}"},
        json={
            "model": EMBED_MODEL,
            "input": [text],
            "input_type": input_type,
            "encoding_format": "float",
            "truncate": "END",
        },
        timeout=_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()["data"][0]["embedding"]


def embed(text: str, input_type: str = "passage") -> Optional[List[float]]:
    """Embed one text. input_type is "passage" for stored text, "query" for a search.

    Returns None on failure (the caller skips the vector), and logs why.
    """
    if not text or not text.strip():
        return None
    try:
        fn = _ollama if EMBED_PROVIDER == "ollama" else _nim
        vec = fn(text[:_MAX_CHARS], input_type)
    except requests.exceptions.RequestException as e:
        details = e.response.text[:300] if e.response is not None else str(e)
        print(f"  Embedding error ({EMBED_PROVIDER}:{EMBED_MODEL}): {details}")
        return None
    except (KeyError, IndexError, ValueError) as e:
        print(f"  Embedding error ({EMBED_PROVIDER}:{EMBED_MODEL}): unexpected response: {e}")
        return None
    if len(vec) != EMBED_DIM:
        print(f"  Embedding error: {EMBED_MODEL} returned {len(vec)} dims, EMBED_DIM is {EMBED_DIM}")
        return None
    return vec
