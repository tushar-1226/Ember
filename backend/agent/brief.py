"""
The daily brief: what is worth a look today, in one response.

Everything here already exists somewhere in Ember (commitments, validity
windows, belief revisions, fading memories, the weekly reflection, the
integrations feed); the brief is the one place that puts the day's share of
each in front of the user, so they don't have to visit six screens to find out
nothing needs them.

It is assembled from the database alone, with no model call, so it loads in
one round trip. The resurfaced memory, which does need a model, is fetched
separately by the page.
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import or_

from database import (
    SessionLocal,
    AmbientEvent,
    ChatSession,
    OpenLoop,
    SemanticFact,
    WeeklyReflection,
    active_facts_clause,
)
from agent.memory import FADING_THRESHOLD, TRANSIENT_DEFAULT_WINDOW_DAYS
from agent.open_loops import _serialize as serialize_loop
from agent.people import upcoming_birthdays
from agent.decisions import due_for_review
from database import WellbeingCheckin

# How far ahead "coming up" looks, and how far back "just ended" and "learned" look.
WEEK_DAYS = 7
ENDED_RECENTLY_DAYS = 3
LEARNED_HOURS = 24
FEED_HOURS = 48


def _utc(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _window_end(f: SemanticFact) -> Optional[datetime]:
    """When a transient fact stops being true: its stated end, else the
    default window from when it was learned (as the ranker assumes)."""
    if f.valid_until:
        return f.valid_until
    learned = f.timestamp or f.created_at
    return learned + timedelta(days=TRANSIENT_DEFAULT_WINDOW_DAYS) if learned else None


def build_brief(user_id: str, now: Optional[datetime] = None, tz_offset_minutes: int = 0) -> Dict[str, Any]:
    """The brief for `user_id`. `tz_offset_minutes` is the browser's
    Date.getTimezoneOffset() (UTC minus local, so India is -330): "today" ends
    at the user's local midnight, not UTC's."""
    now = now or datetime.utcnow()
    offset = timedelta(minutes=tz_offset_minutes)
    local_now = now - offset
    end_of_today = local_now.replace(hour=23, minute=59, second=59, microsecond=0) + offset
    end_of_week = end_of_today + timedelta(days=WEEK_DAYS - 1)

    with SessionLocal() as db:
        # --- Commitments ---------------------------------------------------
        open_loops = db.query(OpenLoop).filter(OpenLoop.user_id == user_id, OpenLoop.status == "open").all()
        overdue: List[OpenLoop] = []
        today: List[OpenLoop] = []
        this_week: List[OpenLoop] = []
        undated: List[OpenLoop] = []
        later = 0
        for loop in open_loops:
            if loop.due_at is None:
                undated.append(loop)
            elif loop.due_at < now:
                overdue.append(loop)
            elif loop.due_at <= end_of_today:
                today.append(loop)
            elif loop.due_at <= end_of_week:
                this_week.append(loop)
            else:
                later += 1
        by_due = lambda l: l.due_at
        overdue.sort(key=by_due)
        today.sort(key=by_due)
        this_week.sort(key=by_due)
        undated.sort(key=lambda l: l.stated_at or now)
        closed_this_week = (
            db.query(OpenLoop)
            .filter(
                OpenLoop.user_id == user_id,
                OpenLoop.status == "done",
                OpenLoop.resolved_at >= now - timedelta(days=WEEK_DAYS),
            )
            .count()
        )

        # --- Facts ---------------------------------------------------------
        facts = db.query(SemanticFact).filter(SemanticFact.user_id == user_id, active_facts_clause()).all()
        ending_soon, ended_recently = [], []
        for f in facts:
            if f.durability != "transient" or f.no_resurface:
                continue
            end = _window_end(f)
            if not end:
                continue
            item = {"id": f.id, "fact": f.fact, "ends_at": _utc(end), "hint": f.valid_until_hint, "stated": bool(f.valid_until)}
            if now <= end <= now + timedelta(days=WEEK_DAYS):
                ending_soon.append(item)
            elif now - timedelta(days=ENDED_RECENTLY_DAYS) <= end < now:
                ended_recently.append(item)
        ending_soon.sort(key=lambda i: i["ends_at"])
        ended_recently.sort(key=lambda i: i["ends_at"], reverse=True)

        since = now - timedelta(hours=LEARNED_HOURS)
        learned = sorted(
            (f for f in facts if (f.created_at or f.timestamp or datetime.min) >= since),
            key=lambda f: f.created_at or f.timestamp,
            reverse=True,
        )

        fading = sum(
            1
            for f in facts
            if not f.pinned
            and ((f.confidence is not None and f.confidence < FADING_THRESHOLD)
                 or (f.strength is not None and f.strength < FADING_THRESHOLD))
        )
        pending_changes = (
            db.query(SemanticFact)
            .filter(
                SemanticFact.user_id == user_id,
                SemanticFact.supersedes_id.isnot(None),
                or_(SemanticFact.revision_ack.is_(None), SemanticFact.revision_ack.is_(False)),
            )
            .count()
        )

        # --- Everything else ---------------------------------------------------
        reflection = (
            db.query(WeeklyReflection)
            .filter(WeeklyReflection.user_id == user_id)
            .order_by(WeeklyReflection.created_at.desc())
            .first()
        )
        feed = (
            db.query(AmbientEvent)
            .filter(AmbientEvent.user_id == user_id, AmbientEvent.timestamp >= now - timedelta(hours=FEED_HOURS))
            .order_by(AmbientEvent.timestamp.desc())
            .limit(5)
            .all()
        )
        last_chat = (
            db.query(ChatSession)
            .filter(ChatSession.user_id == user_id, ChatSession.project_id.is_(None))
            .order_by(ChatSession.updated_at.desc())
            .first()
        )

        # Judged on the user's local date, so a birthday is "today" on their today.
        birthdays = upcoming_birthdays(user_id, local_now, days=WEEK_DAYS)
        from agent.wellbeing import streak
        checkin_days = [
            d for (d,) in db.query(WellbeingCheckin.day)
            .filter(WellbeingCheckin.user_id == user_id, WellbeingCheckin.day >= (local_now.date() - timedelta(days=60)).isoformat())
            .all()
        ]

        return {
            "generated_at": _utc(now),
            "birthdays": birthdays,
            "decisions_due": due_for_review(user_id, now),
            "wellbeing": {
                "checked_in_today": local_now.date().isoformat() in checkin_days,
                "streak": streak(checkin_days, local_now.date()),
            },
            "local_date": local_now.date().isoformat(),
            "commitments": {
                "overdue": [serialize_loop(l, now) for l in overdue],
                "today": [serialize_loop(l, now) for l in today],
                "this_week": [serialize_loop(l, now) for l in this_week],
                "undated": [serialize_loop(l, now) for l in undated[:5]],
                "undated_count": len(undated),
                "later_count": later,
                "open_count": len(open_loops),
                "closed_this_week": closed_this_week,
            },
            "ending_soon": ending_soon,
            "ended_recently": ended_recently,
            "learned": {
                "count": len(learned),
                "items": [{"id": f.id, "fact": f.fact, "created_at": _utc(f.created_at or f.timestamp)} for f in learned[:5]],
            },
            "review": {"pending_changes": pending_changes, "fading": fading},
            "reflection": (
                {"summary": reflection.summary, "created_at": _utc(reflection.created_at)} if reflection else None
            ),
            "feed": [
                {"id": e.id, "provider": e.provider, "summary": e.event_summary, "timestamp": _utc(e.timestamp)}
                for e in feed
            ],
            "last_chat": (
                {"id": last_chat.id, "title": last_chat.title, "updated_at": _utc(last_chat.updated_at)}
                if last_chat
                else None
            ),
        }
