"""
Belief revision — noticing when something the user told us stopped being true.

Ember's extractor appends facts. Without this, "I'm vegetarian" and "I eat fish
now" both sit in memory as equally-true statements, and retrieval picks whichever
happens to embed closer to the question. Silently overwriting the old one is no
better: it destroys the fact that the user *changed*, which is often the most
interesting thing memory can know about a person.

So a contradicting fact supersedes its predecessor instead. The old row stays,
marked `superseded`, out of retrieval but readable as history — giving each
belief a timeline and each change a moment the user can confirm or reject.

Cost discipline: extraction already runs on every message, so this must not add
an LLM call per message. A vector-similarity pre-filter runs first and, in the
common case where nothing looks related, the classifier is never invoked.
"""

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from database import SessionLocal, SemanticFact
from agent.memory import MemoryStore

# Only facts this close to the new one are worth classifying. Below it, the two
# statements are about different things and an LLM call is wasted money.
SIMILARITY_FLOOR = 0.72

# Candidates to consider per new fact — a belief realistically contradicts one
# or two prior statements, not ten.
MAX_CANDIDATES = 3

_CLASSIFIER_SYSTEM = (
    "You compare two statements about the same person and decide how the NEW one "
    "relates to the OLD one. Answer with exactly one relation:\n"
    '- "contradicts": both cannot be true of the person at the same time. The new '
    "statement replaces the old one (their situation, preference, or circumstance changed).\n"
    '- "refines": the new statement adds detail to the old one, or narrows it, but '
    "the old one is still true.\n"
    '- "unrelated": they concern different things, or can both simply be true at once.\n'
    "Be conservative: choose \"contradicts\" only when holding both would be a real "
    "inconsistency. Differences of wording, extra detail, or two separate preferences "
    'are NOT contradictions.\n'
    'Output ONLY a JSON object, no markdown: {"relation": "contradicts|refines|unrelated"}'
)


def _classifier():
    """The cheapest registered chat model — this is a one-token decision."""
    from agent.models import get_model

    spec = get_model("lite")
    return ChatOpenAI(
        model=spec["model"],
        api_key=spec["api_key"],
        base_url=spec["base_url"],
        temperature=0.0,
    )


async def _classify(old_fact: str, new_fact: str) -> str:
    """Relation of `new_fact` to `old_fact`. Returns "unrelated" on any failure.

    Failing open matters: NIM model availability has repeatedly changed within a
    day in this project. A classifier outage must leave memory exactly as it
    would have been without this feature, never drop or merge a fact.
    """
    try:
        response = await _classifier().ainvoke([
            SystemMessage(content=_CLASSIFIER_SYSTEM),
            HumanMessage(content=f"OLD: {old_fact}\nNEW: {new_fact}"),
        ])
        raw = (response.content or "").strip()
        if raw.startswith("```json"):
            raw = raw[7:]
        if raw.startswith("```"):
            raw = raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        relation = json.loads(raw.strip()).get("relation", "unrelated")
        return relation if relation in {"contradicts", "refines", "unrelated"} else "unrelated"
    except Exception as e:
        print(f"⚠️  Contradiction classification failed (treating as unrelated): {e}")
        return "unrelated"


def _candidates(fact_id: str, fact_text: str, entity: Optional[str], user_id: str) -> List[Dict[str, Any]]:
    """Prior active facts similar enough to be worth classifying against."""
    try:
        hits = MemoryStore.search_memories(fact_text, user_id=user_id, top_k=MAX_CANDIDATES + 3)
    except Exception as e:
        print(f"⚠️  Contradiction pre-filter failed: {e}")
        return []

    ids = [
        h["memory_id"]
        for h in hits
        if h["memory_type"] == "semantic"
        and h["memory_id"] != fact_id
        and h.get("similarity", 0.0) >= SIMILARITY_FLOOR
    ]
    if not ids:
        return []

    with SessionLocal() as db:
        rows = (
            db.query(SemanticFact)
            .filter(
                SemanticFact.id.in_(ids),
                SemanticFact.user_id == user_id,
                SemanticFact.status != "superseded",
            )
            .all()
        )
        # A belief only contradicts another belief about the same subject.
        if entity:
            rows = [r for r in rows if (r.entity or "").lower() == entity.lower()]
        return [{"id": r.id, "fact": r.fact} for r in rows][:MAX_CANDIDATES]


async def review_new_fact(
    fact_id: str, fact_text: str, entity: Optional[str], user_id: str
) -> Optional[Dict[str, str]]:
    """Check one newly-stored fact against what Ember already believes.

    On a contradiction the older fact is marked superseded and the new one
    records what it replaced. Returns the pairing, or None if nothing conflicts.
    """
    candidates = _candidates(fact_id, fact_text, entity, user_id)
    if not candidates:
        return None

    for candidate in candidates:
        if await _classify(candidate["fact"], fact_text) != "contradicts":
            continue

        with SessionLocal() as db:
            old = db.query(SemanticFact).filter(
                SemanticFact.id == candidate["id"], SemanticFact.user_id == user_id
            ).first()
            new = db.query(SemanticFact).filter(
                SemanticFact.id == fact_id, SemanticFact.user_id == user_id
            ).first()
            # Both were read a moment ago, but the extractor runs concurrently
            # with the user's own edits — re-check rather than assume.
            if not old or not new or old.status == "superseded":
                return None

            old.status = "superseded"
            old.superseded_at = datetime.utcnow()
            new.supersedes_id = old.id
            new.revision_ack = False
            db.commit()
            print(f"  Belief revised: '{old.fact}' -> '{new.fact}'")
            return {"superseded_id": old.id, "superseded_fact": old.fact, "new_id": fact_id}

    return None


async def review_new_facts(new_facts: List[Dict[str, str]], user_id: str) -> List[Dict[str, str]]:
    """`review_new_fact` across everything one message produced."""
    revisions = []
    for f in new_facts:
        try:
            revision = await review_new_fact(f["id"], f["fact"], f.get("entity"), user_id)
            if revision:
                revisions.append(revision)
        except Exception as e:
            print(f"⚠️  Belief revision check failed for {f.get('id')}: {e}")
    return revisions
