"""
The decision journal: decisions written down when they're made, and looked
back on when their review date comes round.

Hindsight rewrites why we chose what we chose. Writing down the reasoning,
the alternatives and the expectation at the time, then comparing it with what
happened, is the cheapest way to get better at deciding. Ember adds two
things: the review comes to the user (the daily brief lists decisions that
are due), and with the user's consent the decision and its lesson go into
memory, so later advice can draw on them.

Calibration compares how sure the user was with how things turned out.
"""

from ids import new_id
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from database import SessionLocal, Decision, MemoryEmbedding, SemanticFact

RATINGS = {"better", "as_expected", "worse"}
MAX_TEXT = 2000


def _utc(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _clip(text: Optional[str], n: int = MAX_TEXT) -> Optional[str]:
    text = (text or "").strip()
    return text[:n] or None


def serialize(d: Decision, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    return {
        "id": d.id,
        "title": d.title,
        "context": d.context,
        "options": d.options,
        "expected": d.expected,
        "confidence": d.confidence,
        "review_at": _utc(d.review_at),
        "due": d.status == "open" and d.review_at is not None and d.review_at <= now,
        "status": d.status,
        "outcome": d.outcome,
        "outcome_rating": d.outcome_rating,
        "lesson": d.lesson,
        "reviewed_at": _utc(d.reviewed_at),
        "created_at": _utc(d.created_at),
        "remembered": bool(d.memory_fact_ids),
    }


def _remember(user_id: str, text: str, category: str, durability: str) -> Optional[str]:
    """Write a fact to memory unless it mentions a topic the user blocked:
    an explicit entry is still subject to "never remember"."""
    from agent.memory import MemoryStore
    from agent.privacy import get_settings, mentions

    if mentions(text, get_settings(user_id)["blocked_topics"]):
        return None
    return MemoryStore.add_semantic(
        text, category, "User", user_id=user_id, durability=durability, entity_type="user"
    )


def create(
    user_id: str,
    title: str,
    context: Optional[str] = None,
    options: Optional[str] = None,
    expected: Optional[str] = None,
    confidence: Optional[int] = None,
    review_at: Optional[datetime] = None,
    remember: bool = True,
) -> Dict[str, Any]:
    title = _clip(title, 300)
    if not title:
        raise ValueError("A decision needs a title.")
    if confidence is not None:
        confidence = max(0, min(100, int(confidence)))
    d = Decision(
        id=new_id(),
        user_id=user_id,
        title=title,
        context=_clip(context),
        options=_clip(options),
        expected=_clip(expected),
        confidence=confidence,
        review_at=review_at,
        status="open",
        memory_fact_ids=[],
        created_at=datetime.utcnow(),
    )
    if remember:
        why = f" because {d.context[:200]}" if d.context else ""
        fact_id = _remember(user_id, f"User decided to {title[0].lower() + title[1:]}{why}", "decision", "slow")
        if fact_id:
            d.memory_fact_ids = [fact_id]
    with SessionLocal() as db:
        db.add(d)
        db.commit()
        return serialize(d)


def list_decisions(user_id: str, status: str = "all", now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """status: all | open | due | reviewed. Due ones first, then newest."""
    now = now or datetime.utcnow()
    with SessionLocal() as db:
        q = db.query(Decision).filter(Decision.user_id == user_id)
        if status in {"open", "due"}:
            q = q.filter(Decision.status == "open")
        elif status == "reviewed":
            q = q.filter(Decision.status == "reviewed")
        rows = [serialize(d, now) for d in q.all()]
    due = sorted((r for r in rows if r["due"]), key=lambda r: r["review_at"])
    if status == "due":
        return due
    rest = sorted((r for r in rows if not r["due"]), key=lambda r: r["created_at"] or "", reverse=True)
    return due + rest


def update(user_id: str, decision_id: str, **fields) -> Optional[Dict[str, Any]]:
    """Edit what was written down, or move the review date."""
    with SessionLocal() as db:
        d = db.query(Decision).filter(Decision.id == decision_id, Decision.user_id == user_id).first()
        if not d:
            return None
        for key in ("context", "options", "expected", "outcome", "lesson"):
            if key in fields and fields[key] is not None:
                setattr(d, key, _clip(fields[key]))
        if fields.get("title"):
            d.title = _clip(fields["title"], 300)
        if "confidence" in fields and fields["confidence"] is not None:
            d.confidence = max(0, min(100, int(fields["confidence"])))
        if "review_at" in fields:
            d.review_at = fields["review_at"]
        db.commit()
        return serialize(d)


def review(
    user_id: str,
    decision_id: str,
    outcome: Optional[str],
    rating: str,
    lesson: Optional[str] = None,
    remember_lesson: bool = True,
) -> Optional[Dict[str, Any]]:
    """Record how it turned out. The lesson, if any, can go into memory."""
    if rating not in RATINGS:
        raise ValueError(f"rating must be one of {sorted(RATINGS)}")
    with SessionLocal() as db:
        d = db.query(Decision).filter(Decision.id == decision_id, Decision.user_id == user_id).first()
        if not d:
            return None
        d.outcome = _clip(outcome)
        d.outcome_rating = rating
        d.lesson = _clip(lesson)
        d.status = "reviewed"
        d.reviewed_at = datetime.utcnow()
        title = d.title
        db.commit()
    if remember_lesson and lesson and lesson.strip():
        fact_id = _remember(user_id, f"Lesson from deciding to {title[0].lower() + title[1:]}: {lesson.strip()[:300]}", "lesson", "stable")
        if fact_id:
            with SessionLocal() as db:
                d = db.query(Decision).filter(Decision.id == decision_id).first()
                d.memory_fact_ids = list(d.memory_fact_ids or []) + [fact_id]
                db.commit()
    with SessionLocal() as db:
        return serialize(db.query(Decision).filter(Decision.id == decision_id).first())


def delete(user_id: str, decision_id: str) -> bool:
    """Delete a decision and the memories that were written from it."""
    with SessionLocal() as db:
        d = db.query(Decision).filter(Decision.id == decision_id, Decision.user_id == user_id).first()
        if not d:
            return False
        ids = list(d.memory_fact_ids or [])
        if ids:
            db.query(MemoryEmbedding).filter(
                MemoryEmbedding.user_id == user_id, MemoryEmbedding.memory_id.in_(ids)
            ).delete(synchronize_session=False)
            db.query(SemanticFact).filter(SemanticFact.user_id == user_id, SemanticFact.id.in_(ids)).delete(
                synchronize_session=False
            )
        db.delete(d)
        db.commit()
        return True


_BANDS = [("unsure", 0, 49, "under 50% sure"), ("fairly", 50, 79, "50-79% sure"), ("very", 80, 100, "80% or more sure")]


def calibration(user_id: str) -> Dict[str, Any]:
    """How reviewed decisions turned out, overall and by how sure the user was."""
    with SessionLocal() as db:
        rows = db.query(Decision).filter(Decision.user_id == user_id, Decision.status == "reviewed").all()
        reviewed = [(d.confidence, d.outcome_rating) for d in rows]
    total = len(reviewed)
    counts = {r: sum(1 for _, x in reviewed if x == r) for r in RATINGS}
    bands = []
    for key, lo, hi, label in _BANDS:
        inside = [r for c, r in reviewed if c is not None and lo <= c <= hi]
        if inside:
            ok = sum(1 for r in inside if r in {"better", "as_expected"})
            bands.append({"band": key, "label": label, "count": len(inside), "went_well": ok})
    return {"reviewed": total, "outcomes": counts, "bands": bands}


def due_for_review(user_id: str, now: Optional[datetime] = None, limit: int = 5) -> List[Dict[str, Any]]:
    return list_decisions(user_id, "due", now)[:limit]
