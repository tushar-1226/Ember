"""
Proactive Resurfacing — the "magic moment" engine.

Ember's whole pitch (see docs/product-plan.md §4) hinges on one experience:
it resurfaces something you forgot you told it, *at the right time*, with visible
provenance — and never feels noisy or creepy. This module is that engine.

For each stored memory we compute a score from five signals:

    emotional_weight  — how much the memory matters (category + keyword heuristic)
    relevance         — similarity to what's been on the user's mind lately (pgvector)
    timing            — does *now* fit? (day-of-week echo of when it was shared)
    staleness         — old enough to feel "remembered", not so fresh it's obvious
    strength          — the memory's own confidence (reinforced ↑, decayed ↓)

The top memory becomes a gently crafted nudge. We hard-gate frequency (≈one per
day) and de-duplicate recent repeats so the moment stays precious.
"""

import os
import uuid
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

import asyncio

from database import (
    SessionLocal,
    SemanticFact,
    ChatMessage,
    ChatSession,
    Resurfacing,
    User,
    redis_client,
    active_facts_clause,
)
from agent.memory import MemoryStore

# How often the background sweep checks for users who are due a nudge. The
# per-user Redis gate (GATE_SECONDS, ~20h) is what actually paces delivery —
# this interval just controls how promptly a nudge is *ready and waiting* in
# Postgres before the user opens the app, instead of being generated lazily
# on their first `/resurfacing/pending` request of the day.
BACKGROUND_SWEEP_SECONDS = int(os.getenv("RESURFACING_SWEEP_SECONDS", "3600"))

# --- Tunables ---------------------------------------------------------------
# At most one proactive nudge per this window (Redis gate), per user. ~20h ≈
# once a day without pinning to a fixed clock time.
def _gate_key(user_id: str) -> str:
    return f"resurfacing:last_shown:{user_id}"

GATE_SECONDS = int(os.getenv("RESURFACING_GATE_SECONDS", str(20 * 3600)))

# Don't resurface the *same* memory again within this many days.
REPEAT_COOLDOWN_DAYS = int(os.getenv("RESURFACING_REPEAT_DAYS", "14"))

# Staleness sweet spot: a memory ~this old feels rediscovered, not just-said.
IDEAL_AGE_DAYS = float(os.getenv("RESURFACING_IDEAL_AGE_DAYS", "21"))

# Below this, a memory is too weak/uncertain to surface confidently.
MIN_CONFIDENCE = float(os.getenv("RESURFACING_MIN_CONFIDENCE", "0.25"))

# A candidate must beat this to be worth interrupting the user.
MIN_SCORE = float(os.getenv("RESURFACING_MIN_SCORE", "0.35"))

# Signal weights (sum to 1.0 before the freshness gate multiplier).
_WEIGHTS = {
    "emotional": 0.30,
    "relevance": 0.25,
    "timing": 0.20,
    "staleness": 0.15,
    "strength": 0.10,
}

# Words that signal a memory carries emotional weight (the ones worth resurfacing).
_EMOTION_WORDS = {
    "anxious", "anxiety", "spiral", "spiraling", "afraid", "fear", "scared",
    "stress", "stressed", "overwhelmed", "burnout", "burned out", "sad", "lonely",
    "alone", "hurt", "angry", "frustrated", "tired", "exhausted", "guilty", "ashamed",
    "excited", "proud", "hopeful", "hope", "dream", "goal", "grateful", "love", "loved",
    "miss", "grief", "regret", "worry", "worried", "nervous", "doubt", "insecure",
    "happy", "joy", "relief", "calm", "peace", "grow", "growth", "change",
}
# Categories that tend to matter for reflection.
_CATEGORY_WEIGHT = {
    "personal": 1.0,
    "emotion": 1.0,
    "emotional": 1.0,
    "goal": 0.9,
    "relationship": 0.9,
    "fear": 1.0,
    "preference": 0.5,
    "environment": 0.3,
}


def _ordinal(n: int) -> str:
    suffix = "th" if 11 <= (n % 100) <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _provenance_str(ts: Optional[datetime]) -> str:
    if not ts:
        return "from something you shared earlier"
    return f"from our conversation on {ts.strftime('%B')} {_ordinal(ts.day)}"


def _time_of_day(now: datetime) -> str:
    h = now.hour
    if h < 5:
        return "late night"
    if h < 12:
        return "morning"
    if h < 17:
        return "afternoon"
    if h < 21:
        return "evening"
    return "night"


def _emotional_weight(fact: str, category: Optional[str]) -> float:
    cat_w = _CATEGORY_WEIGHT.get((category or "").strip().lower(), 0.4)
    text = (fact or "").lower()
    hits = sum(1 for w in _EMOTION_WORDS if w in text)
    kw_w = min(1.0, 0.3 + 0.35 * hits)  # 0 hits → 0.3, 2+ hits → ~1.0
    return max(cat_w, kw_w)


def _staleness(age_days: float) -> float:
    """Gaussian bump peaking at IDEAL_AGE_DAYS — recent *and* ancient both fade."""
    sigma = IDEAL_AGE_DAYS  # wide, forgiving curve
    return 2.718281828 ** (-((age_days - IDEAL_AGE_DAYS) ** 2) / (2 * sigma * sigma))


def _freshness_gate(age_days: float) -> float:
    """Suppress memories the user basically just said — that's not a 'remember when'."""
    if age_days < 1:
        return 0.1
    if age_days < 3:
        return 0.5
    return 1.0


def _recent_context(user_id: str, limit: int = 12) -> str:
    """What's been on the user's mind lately — for the relevance signal."""
    with SessionLocal() as db:
        rows = (
            db.query(ChatMessage)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .filter(ChatMessage.role.in_(["user", "system_summary"]), ChatSession.user_id == user_id)
            .order_by(ChatMessage.timestamp.desc())
            .limit(limit)
            .all()
        )
    # Oldest→newest, trimmed.
    return " ".join(r.content[:200] for r in reversed(rows) if r.content).strip()


def _recently_surfaced_ids(user_id: str) -> set:
    cutoff = datetime.utcnow() - timedelta(days=REPEAT_COOLDOWN_DAYS)
    with SessionLocal() as db:
        rows = (
            db.query(Resurfacing.memory_id)
            .filter(Resurfacing.created_at >= cutoff, Resurfacing.user_id == user_id)
            .all()
        )
    return {r[0] for r in rows}


def _score_candidates(context: str, now: datetime, user_id: str) -> List[Dict[str, Any]]:
    """Score every eligible semantic memory owned by this user; return sorted best-first."""
    skip_ids = _recently_surfaced_ids(user_id)

    # Relevance via existing pgvector path: rank of the memory in a similarity
    # search over recent context. Degrades gracefully if the embedder is down.
    relevance_by_id: Dict[str, float] = {}
    if context:
        try:
            hits = MemoryStore.search_memories(context, user_id=user_id, top_k=20)
            for rank, h in enumerate(hits):
                # 1.0 for the closest match, easing down to ~0.5.
                relevance_by_id[h["memory_id"]] = 1.0 - 0.5 * (rank / max(1, len(hits)))
        except Exception as e:
            print(f"⚠️  Resurfacing relevance lookup failed: {e}")

    scored: List[Dict[str, Any]] = []
    with SessionLocal() as db:
        facts = (
            db.query(SemanticFact)
            .filter(
                (SemanticFact.confidence == None) | (SemanticFact.confidence >= MIN_CONFIDENCE),  # noqa: E711
                SemanticFact.user_id == user_id,
                # "Remember when you said X?" about a belief the user has since
                # corrected is the worst failure this feature has.
                active_facts_clause(),
            )
            .all()
        )
        for f in facts:
            if f.id in skip_ids:
                continue
            ts = f.timestamp or now
            age_days = max(0.0, (now - ts).total_seconds() / 86400.0)

            strength = min(1.0, max(0.0, f.confidence if f.confidence is not None else 1.0))
            emotional = _emotional_weight(f.fact, f.category)
            relevance = relevance_by_id.get(f.id, 0.45)  # neutral if not in the top matches
            timing = 1.0 if ts.weekday() == now.weekday() else 0.6
            staleness = _staleness(age_days)

            base = (
                _WEIGHTS["emotional"] * emotional
                + _WEIGHTS["relevance"] * relevance
                + _WEIGHTS["timing"] * timing
                + _WEIGHTS["staleness"] * staleness
                + _WEIGHTS["strength"] * strength
            )
            score = round(base * _freshness_gate(age_days), 4)

            scored.append({
                "memory_id": f.id,
                "memory_type": "semantic",
                "fact": f.fact,
                "category": f.category,
                "timestamp": ts,
                "score": score,
                "signals": {
                    "emotional": round(emotional, 3),
                    "relevance": round(relevance, 3),
                    "timing": round(timing, 3),
                    "staleness": round(staleness, 3),
                    "strength": round(strength, 3),
                },
            })

    scored.sort(key=lambda c: c["score"], reverse=True)
    return scored


async def _craft_message(fact: str, category: Optional[str], now: datetime, context: str) -> str:
    """Turn the winning memory into a warm, well-timed nudge (LLM, with fallback)."""
    fallback = f'A while back you mentioned this: "{fact}". Want to sit with it for a moment?'
    try:
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import SystemMessage, HumanMessage

        llm = ChatOpenAI(
            model=os.getenv("NEMOTRON_MODEL", "nvidia/nemotron-3-ultra-550b-a55b"),
            api_key=os.getenv("NEMOTRON_API_KEY"),
            base_url="https://integrate.api.nvidia.com/v1",
            temperature=0.6,
        )
        sys = SystemMessage(content=(
            "You are Ember, a warm, quiet reflection companion. Write ONE short message "
            "(max 45 words) that gently resurfaces a memory the user shared, at a fitting "
            "moment. Be specific and human, never clinical or creepy. End by inviting a small "
            "reflection or a light action. Do NOT state the date (the UI shows it separately). "
            "Do not invent anything beyond the given memory. Never use emojis or emoticons. "
            "Return only the message text."
        ))
        human = HumanMessage(content=(
            f"It is currently {_time_of_day(now)} on a {now.strftime('%A')}. "
            f"Memory to resurface [category: {category or 'general'}]: \"{fact}\". "
            f"Lately the user has been thinking about: {context[:400] or 'nothing in particular'}."
        ))
        resp = await llm.ainvoke([sys, human])
        text = (resp.content or "").strip().strip('"')
        return text or fallback
    except Exception as e:
        print(f"  Resurfacing message craft failed, using fallback: {e}")
        return fallback


async def _craft_loop_message(description: str, due_hint: Optional[str], overdue: bool) -> str:
    """A commitment nudge. Plainer than a memory nudge on purpose — this is a
    reminder, not a reflection, and warmth here reads as nagging."""
    fallback = (
        f"You mentioned you'd {description[0].lower() + description[1:]}"
        if description else "You had something you meant to get to"
    )
    fallback += " — still on the list?"
    try:
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import SystemMessage, HumanMessage

        llm = ChatOpenAI(
            model=os.getenv("NEMOTRON_MODEL", "nvidia/nemotron-3-ultra-550b-a55b"),
            api_key=os.getenv("NEMOTRON_API_KEY"),
            base_url="https://integrate.api.nvidia.com/v1",
            temperature=0.4,
        )
        sys = SystemMessage(content=(
            "You are Ember. The user told you about something they meant to do. Write ONE short "
            "message (max 30 words) checking in on it. Be plain and matter-of-fact — this is a "
            "reminder, not a reflection. Never scold, never guilt-trip, never assume they failed. "
            "Leave room for 'I dropped it, that's fine'. Never use emojis. Return only the message."
        ))
        human = HumanMessage(content=(
            f"They said they would: \"{description}\". "
            + (f"Timing they gave: {due_hint}. " if due_hint else "They gave no deadline. ")
            + ("It is now past that. " if overdue else "")
        ))
        resp = await llm.ainvoke([sys, human])
        return (resp.content or "").strip().strip('"') or fallback
    except Exception as e:
        print(f"  Loop message craft failed, using fallback: {e}")
        return fallback


async def generate_resurfacing(user_id: str, force: bool = False) -> Optional[Dict[str, Any]]:
    """
    Produce (and persist) the next proactive nudge for this user, or None if
    nothing fits or the frequency gate is closed. `force=True` bypasses the gate
    (for testing / manual).
    """
    now = datetime.utcnow()

    if not force and redis_client.get(_gate_key(user_id)):
        return None

    context = _recent_context(user_id)
    candidates = _score_candidates(context, now, user_id)
    best_memory = candidates[0] if candidates and candidates[0]["score"] >= MIN_SCORE else None

    # Open commitments compete for the same slot. They're scored on their own
    # curve (agent/open_loops.py) because urgency and nostalgia pull opposite
    # ways, so the two scores aren't strictly comparable — an unfinished thing
    # the user actually asked to be reminded of wins ties on purpose.
    from agent import open_loops as loops_engine

    loops = loops_engine.score_open_loops(user_id, now)
    best_loop = loops[0] if loops and loops[0]["score"] >= loops_engine.MIN_SCORE else None

    # An overdue commitment takes the slot outright rather than competing on
    # points. The two scores aren't on one scale, and a deadline the user set
    # themselves has already passed — "remember when you loved the Alps" is the
    # wrong thing to say to someone who meant to call their landlord on Friday.
    loop_overdue = bool(best_loop and best_loop["due_at"] and best_loop["due_at"] < now)

    if best_loop and (loop_overdue or not best_memory or best_loop["score"] >= best_memory["score"]):
        overdue = loop_overdue
        message = await _craft_loop_message(
            best_loop["description"], best_loop["due_hint"], overdue
        )
        event = Resurfacing(
            id=str(uuid.uuid4()),
            user_id=user_id,
            memory_id=best_loop["loop_id"],
            memory_type="open_loop",
            message=message,
            provenance=(
                f"you said {best_loop['due_hint']}" if best_loop["due_hint"]
                else _provenance_str(best_loop["stated_at"])
            ),
            score=best_loop["score"],
            status="pending",
            created_at=now,
        )
        with SessionLocal() as db:
            db.add(event)
            db.commit()
            # commit() expires the instance; reload inside the session or every
            # attribute read below is a lazy load on a detached object.
            db.refresh(event)
        loops_engine.mark_surfaced(best_loop["loop_id"])
        redis_client.setex(_gate_key(user_id), GATE_SECONDS, event.id)
        return _serialize(event, signals=best_loop["signals"])

    if not best_memory:
        return None

    top = best_memory
    provenance = _provenance_str(top["timestamp"])
    message = await _craft_message(top["fact"], top["category"], now, context)

    event = Resurfacing(
        id=str(uuid.uuid4()),
        user_id=user_id,
        memory_id=top["memory_id"],
        memory_type=top["memory_type"],
        message=message,
        provenance=provenance,
        score=top["score"],
        status="pending",
        created_at=now,
    )
    with SessionLocal() as db:
        db.add(event)
        db.commit()
        db.refresh(event)

    # Close the gate so we don't nudge this user again too soon.
    redis_client.setex(_gate_key(user_id), GATE_SECONDS, event.id)

    return _serialize(event, signals=top["signals"])


def get_pending(user_id: str) -> Optional[Dict[str, Any]]:
    """The current un-reacted nudge for this user, if any (stable across page loads)."""
    with SessionLocal() as db:
        event = (
            db.query(Resurfacing)
            .filter(Resurfacing.status == "pending", Resurfacing.user_id == user_id)
            .order_by(Resurfacing.created_at.desc())
            .first()
        )
        return _serialize(event) if event else None


def react(event_id: str, reaction: str, user_id: str) -> Dict[str, Any]:
    """
    Record the user's response and let it feed the strength/decay pipeline:

        helpful  → the memory landed: reinforce it (confidence ↑, recency refreshed)
        not_now  → fine, just dismiss the nudge (memory untouched)
        forget   → release it: drop confidence so decay prunes it soon
    """
    reaction = (reaction or "").strip().lower()
    status = {"helpful": "acted", "not_now": "dismissed", "forget": "forgotten"}.get(
        reaction, "dismissed"
    )
    with SessionLocal() as db:
        event = db.query(Resurfacing).filter(
            Resurfacing.id == event_id, Resurfacing.user_id == user_id
        ).first()
        if not event:
            return {"status": "not_found"}
        event.status = status
        event.reacted_at = datetime.utcnow()

        if event.memory_type == "open_loop":
            # For a commitment the reactions mean something different: it is
            # finished, still pending, or abandoned.
            from agent.open_loops import resolve as resolve_loop
            if reaction == "helpful":
                resolve_loop(event.memory_id, "done", user_id)
            elif reaction == "forget":
                resolve_loop(event.memory_id, "dropped", user_id)
            # "not_now" leaves it open — the cooldown keeps it quiet for a while.
        elif event.memory_type == "semantic":
            fact = db.query(SemanticFact).filter(
                SemanticFact.id == event.memory_id, SemanticFact.user_id == user_id
            ).first()
            if fact:
                if reaction == "helpful":
                    fact.confidence = min(1.0, (fact.confidence or 0.5) + 0.15)
                    fact.timestamp = datetime.utcnow()  # reinforcement resets the decay clock
                elif reaction == "forget":
                    fact.confidence = (fact.confidence or 0.5) * 0.3
        db.commit()
    return {"status": status}


async def resurfacing_background_task():
    """Pre-generate nudges for active users so one is already waiting in
    Postgres by the time they open the app, instead of only ever being
    materialized on-demand from `GET /resurfacing/pending`. Mirrors the
    while-True/try-except/sleep shape used by `agent/flower.py` and
    `agent/cleanup.py`'s background loops.
    """
    while True:
        try:
            cutoff = datetime.utcnow() - timedelta(days=14)
            with SessionLocal() as db:
                # Only bother users who've actually used the app recently —
                # no point spending an LLM call nudging a dormant account.
                user_ids = [
                    row[0] for row in db.query(ChatSession.user_id)
                    .filter(ChatSession.updated_at >= cutoff, ChatSession.user_id.isnot(None))
                    .distinct()
                    .all()
                ]
            for user_id in user_ids:
                try:
                    # force=False respects the existing once-a-day Redis gate,
                    # so this is a no-op for anyone already nudged today.
                    await generate_resurfacing(user_id, force=False)
                except Exception as e:
                    print(f"[Ember Resurfacing] Failed for user {user_id}: {e}")
        except Exception as e:
            print(f"[Ember Resurfacing] Background sweep error: {e}")

        await asyncio.sleep(BACKGROUND_SWEEP_SECONDS)


def _serialize(event: "Resurfacing", signals: Optional[dict] = None) -> Dict[str, Any]:
    return {
        "id": event.id,
        "memory_id": event.memory_id,
        "memory_type": event.memory_type,
        "message": event.message,
        "provenance": event.provenance,
        "score": event.score,
        "status": event.status,
        "created_at": event.created_at.isoformat() if event.created_at else None,
        "signals": signals,
    }
