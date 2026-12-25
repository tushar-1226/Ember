from ids import new_id
import os
import json
import uuid
import requests
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta

from sqlalchemy import func, or_, and_
from database import SessionLocal, SemanticFact, ProceduralWorkflow, MemoryEmbedding, DocumentChunk, redis_client, active_facts_clause, active_as_of_clause

from embeddings import EMBED_MODEL, embed  # provider, model and dimension live there


def get_embedding(text: str) -> Optional[List[float]]:
    """Embed text that will be stored and searched (a memory, a document chunk)."""
    return embed(text, "passage")


def get_query_embedding(text: str) -> Optional[List[float]]:
    """Embed a search query."""
    return embed(text, "query")


# How fast a memory's recency fades depends on how long the fact stays true.
# A manager's name or a food allergy is as true at 90 days as at 2; this
# week's ticket is not. The extractor labels each fact with a durability when
# it learns it (DURABILITY_RUBRIC is the instruction it gets). Facts stored
# before that label existed fall back to their category, which is a weaker
# signal: a one-off task is filed under "work" just like a manager's name.
# Half-lives were set from what each label means, not tuned on the retrieval
# eval (tuning on 47 queries would just fit the test set).
STABLE, SLOW, FAST = None, 180.0, 14.0

DURABILITIES = ("stable", "slow", "transient")
DURABILITY_RUBRIC = (
    "durability says how long the fact is likely to stay true without the user saying so again: "
    "\"stable\" for facts that hold for years (identity, family, health conditions, allergies, diet, "
    "lasting preferences, who their manager is); "
    "\"slow\" for facts that hold for months but do change (current project, hobby, goal, routine, "
    "tools they use); "
    "\"transient\" for facts about the next few days or weeks (a task in progress, an upcoming "
    "event, a trip, a deadline, what they are doing this week)."
)
_DURABILITY_HALF_LIFE = {"stable": STABLE, "slow": SLOW, "transient": FAST}

_CATEGORY_HALF_LIFE = {
    "personal": STABLE, "health": STABLE, "preference": STABLE, "environment": STABLE,
    "family": STABLE, "relationship": STABLE, "identity": STABLE,
    "work": SLOW, "hobby": SLOW, "goal": SLOW, "finance": SLOW, "learning": SLOW,
    "opinion": SLOW, "routine": SLOW,
    "plan": FAST, "event": FAST, "task": FAST, "schedule": FAST,
}


def normalize_durability(value: Optional[str]) -> Optional[str]:
    """The extractor's label, or None when it gave something unusable."""
    v = (value or "").strip().lower()
    return v if v in DURABILITIES else None


# --- Validity windows ------------------------------------------------------
# Decaying a transient fact from the day it was learned was the wrong shape:
# "Kabir's wedding is on 18 January" is fully current until 18 January, then
# not at all. So a transient fact gets a window instead: full weight until it
# ends, none after. The end comes from the user's own words (VALIDITY_RUBRIC
# is what the extractor is told); with no usable words, the window is the
# rubric's own horizon for "transient", a few weeks. Set before measuring.
VALIDITY_RUBRIC = (
    "For a transient fact, valid_until_hint is the user's own words for when it stops being true "
    "('next Friday', '18 January', 'this week', 'end of March'); use \"\" when they gave none, and "
    "always \"\" for stable or slow facts."
)

TRANSIENT_DEFAULT_WINDOW_DAYS = 30

# Below this confidence or strength a memory counts as fading: shown for a
# deliberate keep or let-go before the decay sweep prunes it.
FADING_THRESHOLD = 0.3

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}
_MONTHS.update({name[:3]: i for name, i in list(_MONTHS.items())})
_MONTHS["sept"] = 9


def _end_of_month(year: int, month: int) -> datetime:
    first_next = datetime(year + (month == 12), month % 12 + 1, 1)
    return first_next - timedelta(minutes=1)


def resolve_valid_until(hint: Optional[str], stated_at: datetime) -> Optional[datetime]:
    """When a transient fact stops being true, from the user's own words.

    Tries open_loops.resolve_due first ("Friday", "this week", "in 3 days"),
    then absolute dates ("18 January", "Jan 18", "on the 18th of January"),
    months ("March", "end of March", "next month"). A date that has already
    passed when stated means next year. None when unsure: a wrong end date
    would hide a current fact, which is worse than the default window.
    """
    import re
    from agent.open_loops import resolve_due

    if not hint or not hint.strip():
        return None
    due = resolve_due(hint, stated_at)
    if due:
        return due
    h = re.sub(r"\b(on|by|until|till|the|of|around|before)\b", " ", hint.strip().lower())
    h = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", h)
    h = re.sub(r"[,.]", " ", " ".join(h.split())).strip()
    h = " ".join(h.split())

    if h == "next month":
        y, m = (stated_at.year + 1, 1) if stated_at.month == 12 else (stated_at.year, stated_at.month + 1)
        return _end_of_month(y, m)

    def roll(d: datetime) -> datetime:
        # "18 January" said in December means the coming one.
        return d.replace(year=d.year + 1) if d < stated_at - timedelta(days=1) else d

    m = re.fullmatch(r"(\d{1,2}) ([a-z]+)(?: (\d{4}))?", h) or None
    if m and m.group(2) in _MONTHS:
        day, month, year = int(m.group(1)), _MONTHS[m.group(2)], m.group(3)
    else:
        m = re.fullmatch(r"([a-z]+) (\d{1,2})(?: (\d{4}))?", h)
        if m and m.group(1) in _MONTHS:
            month, day, year = _MONTHS[m.group(1)], int(m.group(2)), m.group(3)
        else:
            m = re.fullmatch(r"(?:end )?(?:in )?([a-z]+)(?: (\d{4}))?", h)
            if m and m.group(1) in _MONTHS:
                month, year = _MONTHS[m.group(1)], m.group(2)
                end = _end_of_month(int(year) if year else stated_at.year, month)
                return end if year else roll(end)
            return None
    try:
        d = datetime(int(year) if year else stated_at.year, month, day, 23, 59)
    except ValueError:
        return None
    return d if year else roll(d)


def recency_weight(category: Optional[str], days_since: float, mode: str = "durability",
                   durability: Optional[str] = None, valid_until: Optional[datetime] = None,
                   now: Optional[datetime] = None) -> float:
    """Recency in [0, 1] for the weighted ranker.

    mode="validity": a transient fact counts fully inside its validity window
    (until valid_until, or TRANSIENT_DEFAULT_WINDOW_DAYS when it has none) and
    not at all after; other facts decay as in "durability".
    mode="durability": exponential decay with the half-life of the fact's
    durability label, or of its category when it has no label.
    mode="category": the category's half-life only, ignoring the label.
    mode="flat": the original 1/(1 + days/14) for every memory.
    The other modes are kept so the eval can compare them.
    """
    if mode == "flat":
        return 1.0 / (1.0 + days_since / 14.0)
    if mode == "validity":
        if valid_until is not None:
            return 1.0 if (now or datetime.utcnow()) <= valid_until else 0.0
        if normalize_durability(durability) == "transient":
            return 1.0 if days_since <= TRANSIENT_DEFAULT_WINDOW_DAYS else 0.0
        mode = "durability"
    label = normalize_durability(durability) if mode == "durability" else None
    if label:
        half_life = _DURABILITY_HALF_LIFE[label]
    else:
        half_life = _CATEGORY_HALF_LIFE.get((category or "").strip().lower(), SLOW)
    if half_life is None:
        return 1.0
    return 0.5 ** (days_since / half_life)


# --- Query decomposition --------------------------------------------------
# One embedding of "what should you keep in mind when suggesting recipes for
# me?" lands near cooking memories, not near the diet and allergy facts the
# answer actually depends on. Splitting the message into one short search per
# needed fact, then fusing the result lists, reaches facts that the single
# embedding misses. The prompt was written once, before measuring, and not
# tuned on the eval.
# Any NIM chat model; DECOMPOSE_API_KEY lets it use its own key (and rate
# limit) instead of sharing NEMOTRON_API_KEY's with the chat model.
DECOMPOSE_MODEL = os.getenv("DECOMPOSE_MODEL", "thinkingmachines/inkling-2-mini")
DECOMPOSE_PROMPT = (
    "You help a personal assistant search its memory of the user. Given the user's message, "
    "list the separate facts about the user that the assistant would need to look up to answer "
    "it well, as short search queries of 3 to 8 words, at most 4. If the message needs only one "
    "fact, return a single query. Write the queries in English, whatever language the message is in. "
    "Reply with ONLY a JSON array of strings."
)
MAX_SUBQUERIES = 4
RRF_K = 60  # the usual reciprocal-rank-fusion constant


def decompose_query(query: str) -> List[str]:
    """Sub-queries for `query`, or [] if the model is unavailable or replies badly
    (the caller then searches with the original query alone)."""
    try:
        resp = requests.post(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            headers={"Authorization": "Bearer " + (os.getenv("DECOMPOSE_API_KEY") or os.getenv("INKLING_API_KEY")
                                                   or os.getenv("NEMOTRON_API_KEY", ""))},
            json={
                "model": DECOMPOSE_MODEL,
                "messages": [
                    {"role": "system", "content": DECOMPOSE_PROMPT},
                    {"role": "user", "content": query},
                ],
                "temperature": 0,
                "max_tokens": 800,
                # Reasoning roughly doubles the latency for a task this small.
                **({"chat_template_kwargs": {"enable_thinking": False}}
                   if "nemotron" in DECOMPOSE_MODEL else {"reasoning_effort": "low"}),
            },
            timeout=float(os.getenv("DECOMPOSE_TIMEOUT", "15")),
        )
        resp.raise_for_status()
        text = (resp.json()["choices"][0]["message"].get("content") or "").strip()
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        subs = json.loads(text)
        if not isinstance(subs, list):
            return []
        return [s.strip() for s in subs if isinstance(s, str) and s.strip()][:MAX_SUBQUERIES]
    except Exception as e:
        print(f"  Query decomposition failed, searching with the message alone: {e}")
        return []


def _excluded_fact_ids(db, user_id: str, as_of: Optional[datetime] = None):
    """Subquery of fact ids that must not be retrieved.

    Vector search runs over `memory_embeddings`, which has no notion of belief
    status or time, so the exclusion has to be applied at query time. Embeddings
    for superseded facts are deliberately left in place — if the user restores
    the older version, it becomes retrievable again with no re-embedding, and
    time-travel retrieval needs them intact.

    With `as_of`, the exclusion becomes "not believed on that date" instead of
    "not believed now" — which is what lets Ember answer as its past self.
    Procedural workflows carry no revision columns, so they are never excluded
    for being replaced; but one learned after `as_of` didn't exist yet, so it
    is excluded then (a NULL created_at counts as known, as for facts).
    """
    q = db.query(SemanticFact.id).filter(SemanticFact.user_id == user_id)
    if as_of is None:
        # Not active_facts_clause: a fact with no status row is still
        # retrievable, so exclude only what is superseded or past its expiry.
        return q.filter(or_(
            SemanticFact.status == "superseded",
            and_(SemanticFact.expires_at.isnot(None), SemanticFact.expires_at <= datetime.utcnow()),
        )).subquery().select()
    q = q.filter(~active_as_of_clause(as_of))
    later_workflows = db.query(ProceduralWorkflow.id).filter(
        ProceduralWorkflow.user_id == user_id,
        ProceduralWorkflow.created_at.isnot(None),
        ProceduralWorkflow.created_at > as_of,
    )
    return q.union(later_workflows).subquery().select()


class MemoryStore:
    # ------------------------------------------------------------------------
    # SENSORY BUFFER (Redis)
    # ------------------------------------------------------------------------
    @staticmethod
    def add_to_sensory_buffer(session_id: str, data: dict, ttl_seconds: int = 3600):
        """Stores short-term sensory data in Redis with a TTL."""
        key = f"sensory:{session_id}"
        # Append to a Redis list
        redis_client.rpush(key, json.dumps(data))
        redis_client.expire(key, ttl_seconds)

    @staticmethod
    def get_sensory_buffer(session_id: str) -> List[dict]:
        """Retrieves short-term sensory data from Redis."""
        key = f"sensory:{session_id}"
        items = redis_client.lrange(key, 0, -1)
        return [json.loads(item) for item in items]

    # ------------------------------------------------------------------------
    # EMBEDDING HELPERS
    # ------------------------------------------------------------------------
    @staticmethod
    def embed_and_store(memory_id: str, memory_type: str, content: str, user_id: Optional[str] = None) -> None:
        """Embed a memory and store its vector in the database."""
        embedding = get_embedding(content)
        if embedding is None:
            print(f"  Skipping embedding for {memory_type}:{memory_id} — API unavailable")
            return

        with SessionLocal() as db:
            emb = MemoryEmbedding(
                id=new_id(),
                user_id=user_id,
                memory_type=memory_type,
                memory_id=memory_id,
                content=content,
                embedding=embedding,
                created_at=datetime.utcnow(),
            )
            db.add(emb)
            db.commit()
            print(f" Embedded {memory_type} memory: {content[:60]}...")

    # ------------------------------------------------------------------------
    # SEMANTIC MEMORY (Postgres)
    # ------------------------------------------------------------------------
    @staticmethod
    def get_semantic(user_id: str) -> List[Dict[str, Any]]:
        with SessionLocal() as db:
            facts = (
                db.query(SemanticFact)
                .filter(SemanticFact.user_id == user_id, active_facts_clause())
                .all()
            )
            return [
                {
                    "id": f.id,
                    "timestamp": f.timestamp.isoformat() if f.timestamp else None,
                    "confidence": f.confidence,
                    "fact": f.fact,
                    "category": f.category,
                    "entity": f.entity,
                    "pinned": bool(f.pinned),
                    "durability": f.durability,
                    "valid_until": f.valid_until.isoformat() if f.valid_until else None,
                    "valid_until_hint": f.valid_until_hint,
                    "session_id": f.session_id,
                    "entity_type": f.entity_type,
                    "learned_via": f.learned_via,
                    "expires_at": f.expires_at.isoformat() if f.expires_at else None,
                    "expiry_source": f.expiry_source,
                    "no_resurface": bool(f.no_resurface),
                }
                for f in facts
            ]

    @staticmethod
    def add_semantic(fact: str, category: str, entity: str, user_id: str, confidence: float = 1.0, session_id: Optional[str] = None, durability: Optional[str] = None, valid_until_hint: Optional[str] = None, entity_type: Optional[str] = None, learned_via: Optional[str] = None, expires_at: Optional[datetime] = None, expiry_source: Optional[str] = None) -> Optional[str]:
        """Store a semantic fact. Returns the new fact's id, or None when the
        fact was a duplicate and merely reinforced an existing row — callers use
        that to tell "newly learned" from "heard again".

        `expires_at`/`expiry_source` come from a user asking to forget it later
        (agent/expiry.py). Without them a new fact gets the user's retention
        rule for its category, if there is one."""
        durability = normalize_durability(durability)
        valid_until_hint = (valid_until_hint or "").strip() or None
        if durability != "transient":
            valid_until_hint = None  # only a transient fact has an end
        valid_until = resolve_valid_until(valid_until_hint, datetime.utcnow())
        with SessionLocal() as db:
            # Dedup: the extractor runs on every message, so the same fact
            # ("The user's name is Tushar") is re-derived constantly. If we
            # already know it, just refresh its recency and skip re-embedding.
            # Scoped to this user so two people stating the same fact don't collide.
            existing = db.query(SemanticFact).filter(
                func.lower(SemanticFact.fact) == fact.strip().lower(),
                SemanticFact.entity == entity,
                SemanticFact.user_id == user_id,
            ).first()
            if existing:
                existing.timestamp = datetime.utcnow()
                existing.confidence = max(existing.confidence or 0.0, confidence)
                if session_id:
                    existing.session_id = session_id
                    # Origin is write-once: re-deriving a fact in a later thread
                    # reinforces it, it doesn't change where it was learned.
                    # Only fill in when we never recorded one.
                    if not existing.origin_session_id:
                        existing.origin_session_id = session_id
                if not existing.created_at:
                    existing.created_at = existing.timestamp
                if durability and not existing.durability:
                    existing.durability = durability
                if valid_until and not existing.valid_until:
                    existing.valid_until = valid_until
                    existing.valid_until_hint = valid_until_hint
                if entity_type and not existing.entity_type:
                    existing.entity_type = entity_type
                # Asked again to forget it: the sooner date wins, since that is
                # what the user wants gone by.
                if expires_at and (existing.expires_at is None or expires_at < existing.expires_at):
                    existing.expires_at = expires_at
                    existing.expiry_source = expiry_source
                db.commit()
                return None

            fact_id = new_id()
            now = datetime.utcnow()
            if not expires_at:
                from agent.expiry import get_retention, policy_expiry
                expires_at = policy_expiry(category, now, get_retention(db, user_id), now)
                expiry_source = "policy" if expires_at else None
            new_fact = SemanticFact(
                id=fact_id,
                user_id=user_id,
                fact=fact,
                category=category,
                entity=entity,
                entity_type=entity_type,
                learned_via=(learned_via or "")[:160] or None,
                durability=durability,
                valid_until=valid_until,
                valid_until_hint=valid_until_hint,
                confidence=confidence,
                timestamp=now,
                session_id=session_id,
                created_at=now,
                origin_session_id=session_id,
                expires_at=expires_at,
                expiry_source=expiry_source,
            )
            db.add(new_fact)
            db.commit()

        # Embed asynchronously (fire-and-forget in background)
        MemoryStore.embed_and_store(fact_id, "semantic", f"{entity}: {fact} (category: {category})", user_id=user_id)
        return fact_id

    @staticmethod
    def mark_used(user_id: str, memory_ids) -> None:
        """Record that these memories were just used for an answer, which keeps
        them from decaying (agent/cleanup.py). Best-effort: never at the cost
        of the answer."""
        ids = [i for i in dict.fromkeys(memory_ids or []) if i]
        if not ids or not user_id:
            return
        try:
            with SessionLocal() as db:
                db.query(SemanticFact).filter(
                    SemanticFact.user_id == user_id, SemanticFact.id.in_(ids)
                ).update({SemanticFact.last_used_at: datetime.utcnow()}, synchronize_session=False)
                db.commit()
        except Exception as e:
            print(f"  Couldn't record memory use: {type(e).__name__}")

    # ------------------------------------------------------------------------
    # PROCEDURAL MEMORY (Postgres)
    # ------------------------------------------------------------------------
    @staticmethod
    def get_procedural(user_id: str) -> List[Dict[str, Any]]:
        with SessionLocal() as db:
            workflows = db.query(ProceduralWorkflow).filter(ProceduralWorkflow.user_id == user_id).all()
            return [
                {
                    "id": w.id,
                    "timestamp": w.timestamp.isoformat() if w.timestamp else None,
                    "confidence": w.confidence,
                    "name": w.name,
                    "description": w.description,
                    "steps": w.steps,
                    "enabled": w.enabled
                }
                for w in workflows
            ]

    @staticmethod
    def add_procedural(name: str, description: str, steps: List[str], user_id: str, confidence: float = 1.0, session_id: Optional[str] = None) -> None:
        workflow_id = new_id()
        with SessionLocal() as db:
            now = datetime.utcnow()
            new_workflow = ProceduralWorkflow(
                id=workflow_id,
                user_id=user_id,
                name=name,
                description=description,
                steps=steps,
                confidence=confidence,
                timestamp=now,
                enabled=True,
                session_id=session_id,
                created_at=now,
                origin_session_id=session_id,
            )
            db.add(new_workflow)
            db.commit()

        # Embed the workflow
        steps_text = " → ".join(steps) if steps else ""
        MemoryStore.embed_and_store(workflow_id, "procedural", f"{name}: {description}. Steps: {steps_text}", user_id=user_id)

    # ------------------------------------------------------------------------
    # MEMORY SEARCH (Vector Similarity via pgvector)
    # ------------------------------------------------------------------------
    @staticmethod
    def search_memories(
        query: str, user_id: str, top_k: int = 5, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        """Search memories by semantic similarity using pgvector cosine distance, scoped to this user.

        Pass `as_of` to search the belief set as it stood on a past date rather
        than the current one.
        """
        query_emb = get_query_embedding(query)
        if query_emb is None:
            return []

        results = []
        with SessionLocal() as db:
            # Use pgvector cosine distance operator <=>
            distance_col = MemoryEmbedding.embedding.cosine_distance(query_emb).label("distance")
            rows = (
                db.query(MemoryEmbedding, distance_col)
                .filter(
                    MemoryEmbedding.user_id == user_id,
                    # Filter *before* the limit, otherwise a superseded fact
                    # would eat one of the top_k slots and silently shrink the
                    # result set instead of being replaced.
                    ~MemoryEmbedding.memory_id.in_(_excluded_fact_ids(db, user_id, as_of)),
                )
                .order_by(distance_col)
                .limit(top_k)
                .all()
            )

            for row, distance in rows:
                # Fetch the source memory for confidence + provenance info.
                # `session_id` rides along so a provenance chip can link back to
                # the conversation the memory was actually learned in — it costs
                # nothing here, we already have the source row loaded.
                confidence = 1.0
                timestamp = None
                session_id = None
                if row.memory_type == "semantic":
                    source = db.query(SemanticFact).filter(SemanticFact.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence or 1.0
                        timestamp = source.timestamp
                        session_id = source.session_id
                elif row.memory_type == "procedural":
                    source = db.query(ProceduralWorkflow).filter(ProceduralWorkflow.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence or 1.0
                        timestamp = source.timestamp
                        session_id = source.session_id

                results.append({
                    "id": row.id,
                    "memory_type": row.memory_type,
                    "memory_id": row.memory_id,
                    "content": row.content,
                    "confidence": confidence,
                    "timestamp": timestamp.isoformat() if timestamp else None,
                    "session_id": session_id,
                    "similarity": round(max(0.0, 1.0 - min(float(distance), 1.0)), 4),
                })

        return results

    @staticmethod
    def search_memories_multi(
        query: str, user_id: str, top_k: int = 5, as_of: Optional[datetime] = None,
        decompose=None,
    ) -> List[Dict[str, Any]]:
        """Search with the message and with each fact it needs, then fuse.

        The original message is always one of the searches, so a single-fact
        question loses nothing; each sub-query adds its own ranked list, and
        reciprocal rank fusion (sum of 1 / (RRF_K + rank)) merges them, which
        favours memories that rank well in several lists without needing their
        distances to be comparable. `decompose` is injectable for the eval.
        """
        subs = (decompose or decompose_query)(query)
        searches = [query] + [s for s in subs if s.lower() != query.strip().lower()]
        depth = max(top_k, 10)
        fused: Dict[str, float] = {}
        first_seen: Dict[str, Dict[str, Any]] = {}
        for q in searches:
            for rank, hit in enumerate(MemoryStore.search_memories(q, user_id=user_id, top_k=depth, as_of=as_of), 1):
                key = hit["memory_id"]
                fused[key] = fused.get(key, 0.0) + 1.0 / (RRF_K + rank)
                first_seen.setdefault(key, hit)
        ranked = sorted(fused, key=fused.get, reverse=True)[:top_k]
        return [{**first_seen[k], "fused_score": round(fused[k], 5), "subqueries": searches[1:]} for k in ranked]

    @staticmethod
    def search_memories_weighted(query: str, user_id: str, top_k: int = 5, pool_size: int = 20, recency: str = "validity",
                                 as_of: Optional[datetime] = None, graph: bool = False) -> List[Dict[str, Any]]:
        """Same candidate pool as `search_memories`, but re-ranked by a
        combined signal (similarity + confidence + recency) instead of raw
        vector distance alone — the consolidation/decay-aware alternative
        the Memory Lab compares against the naive ordering.

        recency picks the decay (see recency_weight): "validity" (default)
        gives a transient fact full weight until its validity window ends;
        "durability" decays it from the day it was learned; "category" uses
        the fact's category; "flat" is the original single curve. Validity is
        the default because, on the retrieval eval (2026-12-22), it was the
        only one at or above plain vector search on every metric, on both the
        main and the held-out set. Durability lost because an upcoming event
        or ongoing recovery stays fully relevant until it ends.

        This is what the agent retrieves with. With `as_of` it searches the
        beliefs held on that date, and judges recency and validity windows as
        of that date too. Results carry the same fields as `search_memories`
        (timestamp, session_id for provenance chips) plus the score."""
        query_emb = get_query_embedding(query)
        if query_emb is None:
            return []

        now = as_of or datetime.utcnow()
        candidates = []
        with SessionLocal() as db:
            distance_col = MemoryEmbedding.embedding.cosine_distance(query_emb).label("distance")
            rows = (
                db.query(MemoryEmbedding, distance_col)
                .filter(
                    MemoryEmbedding.user_id == user_id,
                    ~MemoryEmbedding.memory_id.in_(_excluded_fact_ids(db, user_id, as_of)),
                )
                .order_by(distance_col)
                .limit(pool_size)
                .all()
            )

            # The knowledge graph (agent/entities.py): facts the question
            # reaches through an entity it names or a relation like "my
            # manager" join the pool, scored like the rest plus GRAPH_BONUS.
            # Not for time travel: the graph only knows the present.
            graph_ids: set = set()
            if graph and as_of is None:
                from agent.entities import GRAPH_BONUS, graph_fact_ids
                graph_ids = set(graph_fact_ids(db, user_id, query))
                missing = graph_ids - {r.memory_id for r, _ in rows}
                if missing:
                    rows = list(rows) + (
                        db.query(MemoryEmbedding, distance_col)
                        .filter(
                            MemoryEmbedding.user_id == user_id,
                            MemoryEmbedding.memory_id.in_(list(missing)),
                            ~MemoryEmbedding.memory_id.in_(_excluded_fact_ids(db, user_id, as_of)),
                        )
                        .all()
                    )

            for row, distance in rows:
                confidence = 1.0
                last_touched = None
                category = None  # procedural workflows have neither: slow default
                durability = None
                valid_until = None
                timestamp = None
                session_id = None
                if row.memory_type == "semantic":
                    source = db.query(SemanticFact).filter(SemanticFact.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence if source.confidence is not None else 1.0
                        last_touched = source.last_accessed or source.timestamp
                        timestamp = source.timestamp
                        session_id = source.session_id
                        category = source.category
                        durability = source.durability
                        valid_until = source.valid_until
                elif row.memory_type == "procedural":
                    source = db.query(ProceduralWorkflow).filter(ProceduralWorkflow.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence if source.confidence is not None else 1.0
                        last_touched = source.timestamp
                        timestamp = source.timestamp
                        session_id = source.session_id

                # Cosine distance is 0 (identical) to ~2 (opposite); clamp to
                # keep the similarity term in [0, 1] for a stable blend.
                similarity = max(0.0, 1.0 - min(float(distance), 1.0))
                days_since = max(0.0, (now - last_touched).total_seconds() / 86400.0) if last_touched else 30.0
                recency_score = recency_weight(category, days_since, recency, durability, valid_until, now)

                weighted_score = 0.6 * similarity + 0.3 * max(0.0, min(1.0, confidence)) + 0.1 * recency_score
                if row.memory_id in graph_ids:
                    weighted_score += GRAPH_BONUS

                candidates.append({
                    "id": row.id,
                    "memory_type": row.memory_type,
                    "memory_id": row.memory_id,
                    "content": row.content,
                    "confidence": confidence,
                    "timestamp": timestamp.isoformat() if timestamp else None,
                    "session_id": session_id,
                    "similarity": round(similarity, 4),
                    "score": round(weighted_score, 4),
                })

        candidates.sort(key=lambda c: c["score"], reverse=True)
        return candidates[:top_k]

    # ------------------------------------------------------------------------
    # DOCUMENT CHUNK SEARCH (Vector Similarity for uploaded files)
    # ------------------------------------------------------------------------
    @staticmethod
    def search_document_chunks(query: str, session_id: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Search document chunks by semantic similarity, scoped to a session.

        Not scoped by user_id: a session_id is only ever handed to the caller who
        owns that chat session (verified at the route level), so this stays
        session-scoped like the rest of the chat pipeline.
        """
        if not query or not query.strip():
            with SessionLocal() as db:
                rows = db.query(DocumentChunk).filter(
                    DocumentChunk.session_id == session_id
                ).order_by(DocumentChunk.chunk_index).limit(top_k).all()
                return [
                    {"file_id": r.file_id, "chunk_index": r.chunk_index, "text": r.text}
                    for r in rows
                ]

        query_emb = get_query_embedding(query)
        if query_emb is None:
            return []

        with SessionLocal() as db:
            rows = db.query(DocumentChunk).filter(
                DocumentChunk.session_id == session_id
            ).order_by(
                DocumentChunk.embedding.cosine_distance(query_emb)
            ).limit(top_k).all()

            return [
                {"file_id": r.file_id, "chunk_index": r.chunk_index, "text": r.text}
                for r in rows
            ]

    # ------------------------------------------------------------------------
    # MEMORY CORRECTION
    # ------------------------------------------------------------------------
    @staticmethod
    def correct_memory(memory_id: str, correction: str, user_id: str) -> Optional[str]:
        """Apply a user correction to a memory they own.

        A correction is a belief change like any other, so a semantic fact is
        *versioned*, not edited: the corrected text becomes a new active row
        superseding the original, and the original stays as history. Returns the
        id the memory now lives under — which for a semantic fact is a NEW id,
        so callers holding the old one must update it. Returns None if the
        memory doesn't exist or belongs to someone else.
        """
        with SessionLocal() as db:
            # Try semantic fact first
            fact = db.query(SemanticFact).filter(
                SemanticFact.id == memory_id, SemanticFact.user_id == user_id
            ).first()
            if fact:
                # Correcting a version that has already been superseded would
                # fork the timeline: two active facts claiming the same
                # predecessor, and a history walk that has to pick a branch
                # arbitrarily. Only the current version is correctable.
                if fact.status == "superseded":
                    print(f" Semantic fact {memory_id} is superseded; correct the current version instead.")
                    return None

                now = datetime.utcnow()
                revised_id = new_id()
                # Carry the lifecycle state across: correcting the wording of a
                # pinned memory shouldn't quietly unpin it, and the belief still
                # originated in whatever conversation first taught it.
                revised = SemanticFact(
                    id=revised_id,
                    user_id=user_id,
                    fact=correction,
                    category=fact.category,
                    entity=fact.entity,
                    confidence=0.9,  # User-corrected confidence
                    strength=fact.strength,
                    decay_rate=fact.decay_rate,
                    pinned=fact.pinned,
                    last_accessed=now,
                    timestamp=now,
                    created_at=now,
                    session_id=fact.session_id,
                    origin_session_id=fact.origin_session_id,
                    status="active",
                    supersedes_id=fact.id,
                    # The user made this change themselves — there's nothing to
                    # ask them to confirm, so it never enters the review queue.
                    revision_ack=True,
                    # Same belief, reworded: it goes when the original would have.
                    expires_at=fact.expires_at,
                    expiry_source=fact.expiry_source,
                    no_resurface=fact.no_resurface,
                )
                entity, category = fact.entity, fact.category
                fact.status = "superseded"
                fact.superseded_at = now
                db.add(revised)
                db.commit()
                # The old row's embedding is deliberately left in place: it is
                # excluded from retrieval while superseded, and restoring that
                # version costs nothing.
                MemoryStore.embed_and_store(revised_id, "semantic", f"{entity}: {correction} (category: {category})", user_id=user_id)
                print(f" Semantic fact {memory_id} corrected -> {revised_id}.")
                return revised_id

            # Try procedural workflow
            workflow = db.query(ProceduralWorkflow).filter(
                ProceduralWorkflow.id == memory_id, ProceduralWorkflow.user_id == user_id
            ).first()
            if workflow:
                workflow.description = correction
                workflow.confidence = 0.9
                workflow.timestamp = datetime.utcnow()
                db.commit()
                emb = db.query(MemoryEmbedding).filter(MemoryEmbedding.memory_id == memory_id).first()
                if emb:
                    db.delete(emb)
                    db.commit()
                steps_text = " → ".join(workflow.steps) if workflow.steps else ""
                MemoryStore.embed_and_store(memory_id, "procedural", f"{workflow.name}: {correction}. Steps: {steps_text}", user_id=user_id)
                # Procedural workflows carry no revision columns, so these are
                # still corrected in place — they keep their id.
                print(f" Procedural workflow {memory_id} corrected.")
                return memory_id

            print(f" Memory {memory_id} not found (or not owned by this user) for correction.")
            return None
