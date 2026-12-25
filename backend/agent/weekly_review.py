"""
The weekly review: a short ritual to close out a week and point the next one.

A week runs Monday to Sunday in the user's own time zone (agent/reminders.py
keeps it; UTC until the browser reports one) and is keyed by its Monday. The
review page shows, for that week:

- what happened, counted, not summarized: commitments done, dropped and
  added, decisions made and looked back on, check-ins, chats, new memories;
- how last week's priorities turned out, through the commitments they became;
- the written reflection for the week, if there is one (agent/reflection.py);
- what's still open and needs a decision: overdue and undated commitments,
  and decisions due for a look-back;
- the user's own notes (what went well, what to change) and up to three
  priorities for the next week. A priority can become a commitment due at
  the end of that week, and is then followed through it.

Completing a review counts toward a streak of consecutive weeks. The review
for the week before is the plan for this one, and goes into the chat's
system prompt as "this week's priorities". The notes stay the user's own:
they're never mined for memory.

Early in a week (Monday or Tuesday) the week to review is the last one, if
it wasn't reviewed; otherwise it's the current one.
"""

from ids import new_id
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from database import (
    ChatMessage, ChatSession, Decision, OpenLoop, SemanticFact, SessionLocal, WeeklyReflection, WeeklyReview,
    WellbeingCheckin,
)

MAX_INTENTIONS = 3
MAX_INTENTION = 200
MAX_NOTE = 4000
HISTORY = 12


# ---- Weeks ----

def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def parse_week(value: str) -> date:
    """A week's key, or any day in it, as that week's Monday."""
    return monday_of(date.fromisoformat(value))


def _tz(user_id: str) -> Optional[str]:
    from agent.reminders import get_settings
    try:
        return get_settings(user_id)["timezone"]
    except Exception:
        return None


def local_today(user_id: str, now: Optional[datetime] = None) -> date:
    from agent.reminders import from_utc
    return from_utc(now or datetime.utcnow(), _tz(user_id)).date()


def bounds(user_id: str, week: date) -> Tuple[datetime, datetime]:
    """The week as naive UTC: [Monday 00:00 local, next Monday 00:00 local)."""
    from agent.reminders import to_utc
    tz = _tz(user_id)
    start = datetime(week.year, week.month, week.day)
    return to_utc(start, tz), to_utc(start + timedelta(days=7), tz)


def is_completed(user_id: str, week: str) -> bool:
    with SessionLocal() as db:
        return (
            db.query(WeeklyReview)
            .filter(WeeklyReview.user_id == user_id, WeeklyReview.week_start == week,
                    WeeklyReview.completed_at.isnot(None))
            .count() > 0
        )


def week_to_review(user_id: str, today: date) -> date:
    this_week = monday_of(today)
    last_week = this_week - timedelta(days=7)
    if today.weekday() <= 1 and not is_completed(user_id, last_week.isoformat()):
        return last_week
    return this_week


def week_label(week: date) -> str:
    end = week + timedelta(days=6)
    if week.month == end.month:
        return f"{week.day} to {end.day} {end.strftime('%b %Y')}"
    if week.year == end.year:
        return f"{week.day} {week.strftime('%b')} to {end.day} {end.strftime('%b %Y')}"
    return f"{week.day} {week.strftime('%b %Y')} to {end.day} {end.strftime('%b %Y')}"


# ---- What happened ----

def _avg(values: List[Optional[float]]) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def _wellbeing(db, user_id: str, week: date) -> Dict[str, Any]:
    days = [(week + timedelta(days=i)).isoformat() for i in range(7)]
    rows = db.query(WellbeingCheckin).filter(
        WellbeingCheckin.user_id == user_id, WellbeingCheckin.day.in_(days)
    ).all()
    return {
        "checkins": len(rows),
        "mood": _avg([r.mood for r in rows]),
        "energy": _avg([r.energy for r in rows]),
        "stress": _avg([r.stress for r in rows]),
        "sleep_hours": _avg([r.sleep_hours for r in rows]),
    }


def stats(user_id: str, week: date, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    start, end = bounds(user_id, week)
    with SessionLocal() as db:
        loops = db.query(OpenLoop).filter(OpenLoop.user_id == user_id)
        in_week = lambda col: (col >= start) & (col < end)
        done = loops.filter(OpenLoop.status == "done", in_week(OpenLoop.resolved_at)).all()
        commitments = {
            "done": len(done),
            "done_items": [l.description for l in sorted(done, key=lambda l: l.resolved_at)][:8],
            "dropped": loops.filter(OpenLoop.status == "dropped", in_week(OpenLoop.resolved_at)).count(),
            "added": loops.filter(in_week(OpenLoop.stated_at)).count(),
            "open": loops.filter(OpenLoop.status == "open").count(),
            "overdue": loops.filter(OpenLoop.status == "open", OpenLoop.due_at.isnot(None), OpenLoop.due_at < now).count(),
        }
        decisions = db.query(Decision).filter(Decision.user_id == user_id)
        session_ids = db.query(ChatSession.id).filter(ChatSession.user_id == user_id).subquery().select()
        said = db.query(ChatMessage).filter(
            ChatMessage.session_id.in_(session_ids), ChatMessage.role == "user", in_week(ChatMessage.timestamp)
        )
        out = {
            "commitments": commitments,
            "decisions": {
                "made": decisions.filter(in_week(Decision.created_at)).count(),
                "looked_back": decisions.filter(in_week(Decision.reviewed_at)).count(),
            },
            "chats": {
                "messages": said.count(),
                "conversations": said.with_entities(ChatMessage.session_id).distinct().count(),
            },
            "memories": db.query(SemanticFact).filter(
                SemanticFact.user_id == user_id, SemanticFact.status != "superseded", in_week(SemanticFact.created_at)
            ).count(),
            "wellbeing": _wellbeing(db, user_id, week),
            "wellbeing_before": _wellbeing(db, user_id, week - timedelta(days=7)),
        }
    return out


# ---- The review itself ----

def _serialize(r: WeeklyReview) -> Dict[str, Any]:
    return {
        "week_start": r.week_start,
        "went_well": r.went_well or "",
        "to_change": r.to_change or "",
        "intentions": list(r.intentions or []),
        "completed_at": r.completed_at.isoformat() + "Z" if r.completed_at else None,
        "updated_at": r.updated_at.isoformat() + "Z" if r.updated_at else None,
    }


def get_review(user_id: str, week: date) -> Optional[Dict[str, Any]]:
    with SessionLocal() as db:
        r = db.query(WeeklyReview).filter(
            WeeklyReview.user_id == user_id, WeeklyReview.week_start == week.isoformat()
        ).first()
        return _serialize(r) if r else None


def _loop_states(user_id: str, ids: List[str]) -> Dict[str, Dict[str, Any]]:
    if not ids:
        return {}
    from agent.open_loops import _serialize as serialize_loop
    with SessionLocal() as db:
        rows = db.query(OpenLoop).filter(OpenLoop.user_id == user_id, OpenLoop.id.in_(ids)).all()
        return {l.id: serialize_loop(l) for l in rows}


def with_progress(user_id: str, intentions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each priority with the state of the commitment it became, if any."""
    states = _loop_states(user_id, [i["loop_id"] for i in intentions if i.get("loop_id")])
    out = []
    for i in intentions:
        loop = states.get(i.get("loop_id") or "")
        out.append({**i, "status": loop["status"] if loop else None, "loop": loop})
    return out


def _end_of_week_utc(user_id: str, week: date) -> datetime:
    from agent.reminders import to_utc
    sunday = week + timedelta(days=6)
    return to_utc(datetime(sunday.year, sunday.month, sunday.day, 23, 59), _tz(user_id))


def _clean_intentions(raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for item in raw or []:
        text = " ".join(str((item or {}).get("text") or "").split())[:MAX_INTENTION]
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({"text": text, "commit": bool((item or {}).get("commit", True))})
        if len(out) == MAX_INTENTIONS:
            break
    return out


def _drop_if_open(user_id: str, loop_id: str) -> None:
    """Drop a commitment a review made, unless the user already closed it."""
    with SessionLocal() as db:
        loop = db.query(OpenLoop).filter(OpenLoop.id == loop_id, OpenLoop.user_id == user_id).first()
        if loop and loop.status == "open":
            loop.status = "dropped"
            loop.resolved_at = datetime.utcnow()
            db.commit()


def _apply_intentions(
    user_id: str, key: str, week: date, old: List[Dict[str, Any]], wanted: List[Dict[str, Any]], now: datetime,
    materialize: bool = True,
) -> List[Dict[str, Any]]:
    """The new priorities, each {text, commit, loop_id, created}. `created`
    marks a commitment this review made, the only kind it may drop again.
    Until `materialize` (the review is finished), new ones are kept as drafts:
    the page saves as the user types, and half-typed priorities shouldn't
    become commitments."""
    from agent.open_loops import _tokens, add_open_loop, list_open

    by_text = {i["text"].lower(): i for i in old}
    due = max(
        _end_of_week_utc(user_id, week + timedelta(days=7)),
        _end_of_week_utc(user_id, monday_of(local_today(user_id, now))),
    )
    out = []
    for w in wanted:
        prev = by_text.get(w["text"].lower()) or {}
        loop_id, created = None, False
        if w["commit"]:
            if prev.get("loop_id"):
                loop_id, created = prev["loop_id"], bool(prev.get("created"))
            elif materialize:
                loop_id = add_open_loop(w["text"], user_id, session_id=f"review-{key}", due_at=due)
                created = loop_id is not None
                if loop_id is None:
                    # Already an open commitment like it: follow that one.
                    tokens = _tokens(w["text"])
                    for l in list_open(user_id):
                        other = _tokens(l["description"])
                        if tokens and other and len(tokens & other) / len(tokens | other) >= 0.6:
                            loop_id = l["id"]
                            break
        elif prev.get("loop_id") and prev.get("created"):
            _drop_if_open(user_id, prev["loop_id"])
        out.append({"text": w["text"], "commit": w["commit"], "loop_id": loop_id, "created": created})
    kept = {i["text"].lower() for i in out}
    for o in old:
        if o["text"].lower() not in kept and o.get("loop_id") and o.get("created"):
            _drop_if_open(user_id, o["loop_id"])
    return out


def save_review(
    user_id: str,
    week: date,
    went_well: Optional[str] = None,
    to_change: Optional[str] = None,
    intentions: Optional[List[Dict[str, Any]]] = None,
    complete: Optional[bool] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Save some of a review; a field left as None keeps its value.

    Priorities are matched to the saved ones by text. Once the review is
    finished, one with commit set becomes a commitment due at the end of the
    next week (or of this week, if the reviewed week is long past); one that's
    removed, or no longer meant as a commitment, drops its commitment if
    that's still open."""
    now = now or datetime.utcnow()
    key = week.isoformat()
    new_intentions = None
    if intentions is not None:
        # Worked out before the review's own session opens: the commitments
        # these make or drop are written in sessions of their own.
        current = get_review(user_id, week)
        old = [i for i in (current["intentions"] if current else [])]
        finished = complete is True or (complete is None and bool(current and current["completed_at"]))
        new_intentions = _apply_intentions(
            user_id, key, week, old, _clean_intentions(intentions), now, materialize=finished
        )
    with SessionLocal() as db:
        r = db.query(WeeklyReview).filter(WeeklyReview.user_id == user_id, WeeklyReview.week_start == key).first()
        if r is None:
            r = WeeklyReview(id=new_id(), user_id=user_id, week_start=key, intentions=[], created_at=now)
            db.add(r)
        if went_well is not None:
            r.went_well = went_well.strip()[:MAX_NOTE] or None
        if to_change is not None:
            r.to_change = to_change.strip()[:MAX_NOTE] or None
        if new_intentions is not None:
            r.intentions = new_intentions
        if complete is True and r.completed_at is None:
            r.completed_at = now
        elif complete is False:
            r.completed_at = None
        r.updated_at = now
        try:
            db.commit()
        except Exception:
            # Two saves raced to make the week's row: save onto the winner's.
            db.rollback()
            r = db.query(WeeklyReview).filter(WeeklyReview.user_id == user_id, WeeklyReview.week_start == key).first()
            if r is None:
                raise
            if went_well is not None:
                r.went_well = went_well.strip()[:MAX_NOTE] or None
            if to_change is not None:
                r.to_change = to_change.strip()[:MAX_NOTE] or None
            if new_intentions is not None:
                r.intentions = new_intentions
            if complete is True and r.completed_at is None:
                r.completed_at = now
            r.updated_at = now
            db.commit()
        return _serialize(r)


def streak(user_id: str, today: date) -> int:
    """Consecutive reviewed weeks, ending with this week or the last one (a
    week still in progress doesn't break it)."""
    with SessionLocal() as db:
        done = {
            row[0] for row in db.query(WeeklyReview.week_start).filter(
                WeeklyReview.user_id == user_id, WeeklyReview.completed_at.isnot(None)
            ).all()
        }
    week = monday_of(today)
    if week.isoformat() not in done:
        week -= timedelta(days=7)
    n = 0
    while week.isoformat() in done:
        n += 1
        week -= timedelta(days=7)
    return n


def history(user_id: str, limit: int = HISTORY) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        rows = (
            db.query(WeeklyReview)
            .filter(WeeklyReview.user_id == user_id)
            .order_by(WeeklyReview.week_start.desc())
            .limit(limit)
            .all()
        )
        return [
            {"week_start": r.week_start, "label": week_label(date.fromisoformat(r.week_start)),
             "completed": r.completed_at is not None, "intentions": len(r.intentions or [])}
            for r in rows
        ]


def reflection_for(user_id: str, week: date) -> Optional[Dict[str, Any]]:
    """The written reflection made during this week (or within two days after)."""
    start, end = bounds(user_id, week)
    with SessionLocal() as db:
        r = (
            db.query(WeeklyReflection)
            .filter(WeeklyReflection.user_id == user_id, WeeklyReflection.created_at >= start,
                    WeeklyReflection.created_at < end + timedelta(days=2))
            .order_by(WeeklyReflection.created_at.desc())
            .first()
        )
        return {"summary": r.summary, "created_at": r.created_at.isoformat() + "Z"} if r else None


def to_clear(user_id: str, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Open commitments that need a decision: overdue ones, then undated ones."""
    from agent.open_loops import list_open
    now = now or datetime.utcnow()
    loops = list_open(user_id)
    overdue = [l for l in loops if l["overdue"]]
    undated = [l for l in loops if not l["due_at"]]
    return (overdue + undated)[:20]


def _coming_up(user_id: str, week: date, this_week: date) -> List[Dict[str, Any]]:
    """The calendar for the week after the reviewed one, while it's still
    ahead: what the priorities have to fit around."""
    nxt = week + timedelta(days=7)
    if nxt < this_week:
        return []
    try:
        from agent.calendar_feeds import events_between
        return events_between(user_id, nxt, nxt + timedelta(days=7))[:40]
    except Exception:
        return []


def overview(user_id: str, week: Optional[date] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    from agent.decisions import due_for_review

    now = now or datetime.utcnow()
    today = local_today(user_id, now)
    week = week or week_to_review(user_id, today)
    this_week = monday_of(today)
    if week > this_week:
        week = this_week
    review = get_review(user_id, week)
    if review:
        review["intentions"] = with_progress(user_id, review["intentions"])
    previous = get_review(user_id, week - timedelta(days=7))
    return {
        "week": {
            "start": week.isoformat(),
            "end": (week + timedelta(days=6)).isoformat(),
            "label": week_label(week),
            "is_current": week == this_week,
            "previous": (week - timedelta(days=7)).isoformat(),
            "next": (week + timedelta(days=7)).isoformat() if week < this_week else None,
        },
        "timezone": _tz(user_id),
        "stats": stats(user_id, week, now),
        "review": review,
        "last_week_intentions": with_progress(user_id, previous["intentions"]) if previous else [],
        "reflection": reflection_for(user_id, week),
        "to_clear": to_clear(user_id, now) if week >= this_week - timedelta(days=7) else [],
        "decisions_due": due_for_review(user_id, now) if week >= this_week - timedelta(days=7) else [],
        "coming_up": _coming_up(user_id, week, this_week),
        "streak": streak(user_id, today),
        "history": history(user_id),
    }


# ---- For the chat ----

def prompt_block(user_id: Optional[str], now: Optional[datetime] = None) -> str:
    """This week's priorities (set in last week's review), and next week's if
    this week's review is already done. Empty when there are none."""
    if not user_id:
        return ""
    today = local_today(user_id, now)
    this_week = monday_of(today)
    sections = []
    planned = get_review(user_id, this_week - timedelta(days=7))
    if planned and planned["intentions"]:
        items = with_progress(user_id, planned["intentions"])
        lines = [f"  - {i['text']}" + (" (done)" if i["status"] == "done" else "") for i in items]
        sections.append("This week:\n" + "\n".join(lines))
    current = get_review(user_id, this_week)
    if current and current["completed_at"] and current["intentions"]:
        sections.append("Next week:\n" + "\n".join(f"  - {i['text']}" for i in current["intentions"]))
    if not sections:
        return ""
    return (
        "\n\n--- THE USER'S PRIORITIES, FROM THEIR WEEKLY REVIEW ---\n"
        + "\n".join(sections)
        + "\n--- END PRIORITIES ---\n"
        "They chose these themselves. Keep them in mind when it helps, for instance when they're deciding "
        "what to do next; don't recite them unprompted.\n"
    )
