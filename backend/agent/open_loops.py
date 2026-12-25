"""
Open loops — commitments the user made, tracked until they close.

Ember already remembers what is *true* about someone. This tracks what is
*pending*: "I'll email Sam Friday", "I want to finish the deck this week". It is
the difference between an assistant that is pleasant to revisit and one that is
useful on a Tuesday.

Deliberately not part of the semantic memory pipeline. A fact earns a nudge once
it has gone quiet for a while (see resurfacing._score_candidates: a Gaussian
staleness bump peaking around three weeks, and a freshness gate that suppresses
anything said in the last day). A commitment is the mirror image — it matters
most right after it is made and more with every day it stays open. Running both
through one scorer would mean tuning a curve against itself.
"""

from ids import new_id
import os
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from database import SessionLocal, OpenLoop

# A commitment that has been open this long without closing is almost certainly
# abandoned rather than pending; stop raising it.
STALE_AFTER_DAYS = float(os.getenv("LOOPS_STALE_AFTER_DAYS", "45"))

# Don't raise the same commitment more often than this.
REPEAT_COOLDOWN_DAYS = float(os.getenv("LOOPS_REPEAT_DAYS", "3"))

# Give the user a beat before reminding them of something they just said.
MIN_AGE_HOURS = float(os.getenv("LOOPS_MIN_AGE_HOURS", "12"))

# A loop must beat this to be worth interrupting for.
MIN_SCORE = float(os.getenv("LOOPS_MIN_SCORE", "0.45"))

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}


def resolve_due(due_hint: Optional[str], stated_at: datetime) -> Optional[datetime]:
    """Turn the user's own words into a date, or None when they're ambiguous.

    Deliberately conservative and dependency-free: a wrong due date produces a
    confidently mistimed nudge, which is worse than no due date at all (a loop
    with no date still surfaces, just on the gentler age curve).
    """
    if not due_hint:
        return None
    h = due_hint.strip().lower()
    # End of day, so "due today" doesn't read as overdue all afternoon.
    end_of = lambda d: d.replace(hour=23, minute=59, second=0, microsecond=0)

    if h in {"today", "tonight", "this evening", "end of day", "eod"}:
        return end_of(stated_at)
    if h in {"tomorrow", "tmrw"}:
        return end_of(stated_at + timedelta(days=1))
    if h in {"this week", "end of week", "eow", "by the weekend"}:
        return end_of(stated_at + timedelta(days=(6 - stated_at.weekday()) % 7))
    if h in {"next week"}:
        return end_of(stated_at + timedelta(days=7))
    if h in {"this month", "end of month", "eom"}:
        nxt = (stated_at.replace(day=28) + timedelta(days=4)).replace(day=1)
        return end_of(nxt - timedelta(days=1))

    m = re.fullmatch(r"in (\d+) (day|days|week|weeks)", h)
    if m:
        n = int(m.group(1))
        return end_of(stated_at + timedelta(days=n * (7 if m.group(2).startswith("week") else 1)))

    for name, idx in _WEEKDAYS.items():
        # "friday", "on friday", "by friday", "next friday"
        if re.fullmatch(rf"(on |by |next )?{name}", h):
            ahead = (idx - stated_at.weekday()) % 7
            if ahead == 0 or h.startswith("next "):
                ahead += 7  # "friday" said on a Friday means the next one
            return end_of(stated_at + timedelta(days=ahead))

    return None


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())


# Filler that carries no signal about *which* commitment is being discussed.
# Without this, a single shared "the" is enough to clear the closure filter and
# put an unrelated message in front of the model — or worse, past it.
_STOPWORDS = {
    "the", "and", "but", "for", "not", "you", "your", "our", "his", "her", "its",
    "was", "were", "are", "have", "has", "had", "will", "would", "can", "could",
    "should", "this", "that", "these", "those", "there", "here", "what", "when",
    "who", "why", "how", "with", "from", "about", "into", "over", "than", "then",
    "them", "they", "some", "any", "all", "just", "like", "get", "got", "one",
    "out", "now", "today", "tomorrow", "yesterday", "week", "day", "time",
    "need", "want", "going", "gonna", "really", "very", "much", "more",
}


def _tokens(text: str) -> set:
    return {w for w in _norm(text).split() if len(w) > 2 and w not in _STOPWORDS}


def add_open_loop(
    description: str,
    user_id: str,
    session_id: Optional[str] = None,
    due_hint: Optional[str] = None,
    stated_at: Optional[datetime] = None,
    due_at: Optional[datetime] = None,
) -> Optional[str]:
    """Record a commitment. Returns its id, or None if it duplicates one that's
    already open (the extractor sees the same message shape repeatedly).

    `due_at` is an exact due date (naive UTC), as when the user picks one on the
    Commitments page; otherwise it is read from `due_hint`."""
    description = (description or "").strip()
    if not description:
        return None

    now = stated_at or datetime.utcnow()
    with SessionLocal() as db:
        existing = (
            db.query(OpenLoop)
            .filter(OpenLoop.user_id == user_id, OpenLoop.status == "open")
            .all()
        )
        new_tokens = _tokens(description)
        for e in existing:
            other = _tokens(e.description)
            if not new_tokens or not other:
                continue
            overlap = len(new_tokens & other) / len(new_tokens | other)
            if overlap >= 0.6:
                return None  # same commitment, restated

        loop_id = new_id()
        db.add(OpenLoop(
            id=loop_id,
            user_id=user_id,
            session_id=session_id,
            description=description,
            due_hint=due_hint,
            due_at=due_at or resolve_due(due_hint, now),
            status="open",
            stated_at=now,
        ))
        db.commit()
        return loop_id


def list_open(user_id: str) -> List[Dict[str, Any]]:
    """Everything still outstanding, most urgent first."""
    with SessionLocal() as db:
        loops = (
            db.query(OpenLoop)
            .filter(OpenLoop.user_id == user_id, OpenLoop.status == "open")
            .all()
        )
        now = datetime.utcnow()
        serialized = [_serialize(l, now) for l in loops]
    # Dated ones first, soonest first; undated fall to the back by age.
    serialized.sort(key=lambda l: (l["due_at"] is None, l["due_at"] or l["stated_at"]))
    return serialized


PROMPT_LOOPS = 8


def prompt_block(user_id: Optional[str], now: Optional[datetime] = None) -> str:
    """The user's open commitments, for the system prompt.

    Without this the model can't answer "what's due this week?" or connect a
    message to a promise the user made: commitments aren't facts, so memory
    retrieval never finds them. Kept short (soonest first) and framed so the
    model raises them when relevant rather than reciting them."""
    if not user_id:
        return ""
    now = now or datetime.utcnow()
    loops = list_open(user_id)[:PROMPT_LOOPS]
    if not loops:
        return ""
    from agent.reminders import from_utc, get_settings
    try:
        tz_name = get_settings(user_id)["timezone"]
    except Exception:
        tz_name = None  # the list still helps without the user's zone
    lines = []
    for l in loops:
        when = ""
        if l["due_at"]:
            due = datetime.fromisoformat(l["due_at"].rstrip("Z"))
            when = f" (due {due.strftime('%a %d %b %Y')}{', overdue' if l['overdue'] else ''})"
        elif l["due_hint"]:
            when = f' (they said "{l["due_hint"]}")'
        if l.get("remind_at") and not l.get("reminded_at"):
            at = from_utc(datetime.fromisoformat(l["remind_at"].rstrip("Z")), tz_name)
            when += f" [reminder set for {at.strftime('%a %d %b %H:%M')}{'' if tz_name else ' UTC'}]"
        lines.append(f"  - {l['description']}{when}")
    return (
        f"\n\n--- THE USER'S OPEN COMMITMENTS (today is {now.strftime('%a %d %b %Y')}, UTC) ---\n"
        + "\n".join(lines)
        + "\n--- END COMMITMENTS ---\n"
        "These are things the user said they would do. Use them when they bear on the conversation "
        "or when asked; don't list them unprompted.\n"
    )


LIST_STATUSES = {"open", "done", "dropped", "closed"}


def list_loops(user_id: str, status: str = "open", limit: int = 200) -> List[Dict[str, Any]]:
    """Commitments by status. "open" is list_open's order; "done", "dropped"
    and "closed" (either) come most recently closed first."""
    if status == "open":
        return list_open(user_id)[:limit]
    wanted = ["done", "dropped"] if status == "closed" else [status]
    with SessionLocal() as db:
        loops = (
            db.query(OpenLoop)
            .filter(OpenLoop.user_id == user_id, OpenLoop.status.in_(wanted))
            .order_by(OpenLoop.resolved_at.desc())
            .limit(limit)
            .all()
        )
        now = datetime.utcnow()
        return [_serialize(l, now) for l in loops]


_UNSET = object()


def update_loop(
    loop_id: str,
    user_id: str,
    description: Optional[str] = None,
    due_at: Any = _UNSET,
    due_hint: Any = _UNSET,
    status: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Edit a commitment: reword it, move or clear its due date, or reopen it.

    Moving the due date counts as the user having just seen it, so the agent
    doesn't raise a commitment the user has deliberately pushed back. Returns
    the updated loop, or None if it isn't this user's.
    """
    with SessionLocal() as db:
        loop = db.query(OpenLoop).filter(OpenLoop.id == loop_id, OpenLoop.user_id == user_id).first()
        if not loop:
            return None
        now = datetime.utcnow()
        if description is not None and description.strip():
            loop.description = description.strip()
        if due_at is not _UNSET:
            loop.due_at = due_at
            loop.last_surfaced_at = now
            if due_hint is _UNSET:
                loop.due_hint = None  # the old words no longer describe the date
        if due_hint is not _UNSET:
            loop.due_hint = due_hint
        if status == "open" and loop.status != "open":
            loop.status = "open"
            loop.resolved_at = None
        db.commit()
        return _serialize(loop, now)


def resolve(loop_id: str, status: str, user_id: str) -> bool:
    """Close a loop. `status` is "done" or "dropped"."""
    if status not in {"done", "dropped"}:
        return False
    with SessionLocal() as db:
        loop = (
            db.query(OpenLoop)
            .filter(OpenLoop.id == loop_id, OpenLoop.user_id == user_id)
            .first()
        )
        if not loop:
            return False
        loop.status = status
        loop.resolved_at = datetime.utcnow()
        db.commit()
        return True


def _urgency(loop: OpenLoop, now: datetime) -> float:
    """How much this wants raising *right now*, from its due date."""
    if not loop.due_at:
        return 0.4  # undated: worth mentioning, never urgent
    days_left = (loop.due_at - now).total_seconds() / 86400.0
    if days_left < 0:
        # Overdue and climbing, but capped — a month-late loop isn't ten times
        # more urgent than a day-late one, it's just as unfinished.
        return min(1.0, 0.85 + 0.05 * min(3.0, -days_left))
    if days_left <= 1:
        return 0.9
    if days_left <= 3:
        return 0.7
    if days_left <= 7:
        return 0.55
    return 0.45


def _age_pressure(age_days: float) -> float:
    """An undated commitment gets slowly louder, then gives up."""
    if age_days >= STALE_AFTER_DAYS:
        return 0.0
    return min(1.0, age_days / 14.0)


def score_open_loops(user_id: str, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Rank this user's open commitments by how much each wants raising."""
    now = now or datetime.utcnow()
    scored: List[Dict[str, Any]] = []

    with SessionLocal() as db:
        loops = (
            db.query(OpenLoop)
            .filter(OpenLoop.user_id == user_id, OpenLoop.status == "open")
            .all()
        )
        for loop in loops:
            stated = loop.stated_at or now
            age_days = max(0.0, (now - stated).total_seconds() / 86400.0)

            # Abandoned, or said so recently that raising it is nagging.
            if age_days >= STALE_AFTER_DAYS:
                continue
            if age_days * 24.0 < MIN_AGE_HOURS:
                continue
            if loop.last_surfaced_at:
                since = (now - loop.last_surfaced_at).total_seconds() / 86400.0
                if since < REPEAT_COOLDOWN_DAYS:
                    continue

            urgency = _urgency(loop, now)
            pressure = _age_pressure(age_days)
            score = round(0.75 * urgency + 0.25 * pressure, 4)

            scored.append({
                "loop_id": loop.id,
                "description": loop.description,
                "due_hint": loop.due_hint,
                "due_at": loop.due_at,
                "stated_at": stated,
                "score": score,
                "signals": {"urgency": round(urgency, 3), "age_pressure": round(pressure, 3)},
            })

    scored.sort(key=lambda c: c["score"], reverse=True)
    return scored


def mark_surfaced(loop_id: str) -> None:
    with SessionLocal() as db:
        loop = db.query(OpenLoop).filter(OpenLoop.id == loop_id).first()
        if loop:
            loop.last_surfaced_at = datetime.utcnow()
            db.commit()


# --- Closure detection ------------------------------------------------------
# Overlap a message must share with a commitment before it's worth asking a
# model whether it closes it. Same discipline as agent/contradiction.py: the
# cheap filter runs on every message, the expensive one almost never does.
CLOSURE_OVERLAP_FLOOR = float(os.getenv("LOOPS_CLOSURE_OVERLAP", "0.25"))

_CLOSURE_SYSTEM = (
    "A person listed things they said they would do. Given their latest message, "
    "decide which of those things — if any — the message says is now DONE.\n"
    "Only count something as done if the message actually reports completing it. "
    "Mentioning it, planning it, rescheduling it, or saying they are about to do it "
    "does NOT count. When in doubt, leave it out.\n"
    'Output ONLY a JSON object, no markdown: {"done": [<numbers of completed items>]}'
)


async def detect_closure(message: str, user_id: str) -> List[str]:
    """Close any open loops the user's message reports finishing.

    Returns the ids that were closed. Fails silently: a missed closure leaves a
    loop open (the user can close it by hand), while a false positive would tell
    someone they'd done something they hadn't.
    """
    text = (message or "").strip()
    if not text:
        return []

    msg_tokens = _tokens(text)
    if not msg_tokens:
        return []

    candidates = []
    with SessionLocal() as db:
        loops = (
            db.query(OpenLoop)
            .filter(OpenLoop.user_id == user_id, OpenLoop.status == "open")
            .all()
        )
        for loop in loops:
            loop_tokens = _tokens(loop.description)
            if not loop_tokens:
                continue
            # Share of the commitment's own words that show up in the message —
            # asymmetric on purpose, since a long message shouldn't dilute it.
            if len(msg_tokens & loop_tokens) / len(loop_tokens) >= CLOSURE_OVERLAP_FLOOR:
                candidates.append({"id": loop.id, "description": loop.description})

    if not candidates:
        return []

    listing = "\n".join(f"{i + 1}. {c['description']}" for i, c in enumerate(candidates))
    try:
        import json

        from langchain_core.messages import HumanMessage, SystemMessage
        from agent.models import background_llm

        llm = background_llm(temperature=0.0)
        resp = await llm.ainvoke([
            SystemMessage(content=_CLOSURE_SYSTEM),
            HumanMessage(content=f"Things they said they would do:\n{listing}\n\nLatest message: {text}"),
        ])
        raw = (resp.content or "").strip()
        if raw.startswith("```json"):
            raw = raw[7:]
        if raw.startswith("```"):
            raw = raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        done_indexes = json.loads(raw.strip()).get("done", [])
    except Exception as e:
        print(f"⚠️  Loop closure detection failed (leaving loops open): {e}")
        return []

    closed = []
    for idx in done_indexes:
        if not isinstance(idx, int) or not (1 <= idx <= len(candidates)):
            continue
        loop_id = candidates[idx - 1]["id"]
        if resolve(loop_id, "done", user_id):
            closed.append(loop_id)
            print(f"  Open loop closed: {candidates[idx - 1]['description']}")
    return closed


def _utc(dt: Optional[datetime]) -> Optional[str]:
    """Naive UTC datetimes out as ISO with a Z, so a browser doesn't read
    them as local time."""
    return dt.isoformat() + "Z" if dt else None


def _serialize(loop: OpenLoop, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    return {
        "id": loop.id,
        "description": loop.description,
        "due_hint": loop.due_hint,
        "due_at": _utc(loop.due_at),
        "overdue": bool(loop.due_at and loop.due_at < now and loop.status == "open"),
        "status": loop.status,
        "stated_at": _utc(loop.stated_at),
        "session_id": loop.session_id,
        "resolved_at": _utc(loop.resolved_at),
        "remind_at": _utc(getattr(loop, "remind_at", None)),
        "reminded_at": _utc(getattr(loop, "reminded_at", None)),
    }
