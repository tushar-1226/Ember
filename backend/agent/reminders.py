"""
Reminders: Ember tells the user about their commitments, instead of waiting
to be asked.

Two kinds:

- An exact reminder on one commitment, at a time the user chose: from the
  Commitments page, or by asking in chat ("remind me at 5 to call Neha"),
  which the agent turns into a set_reminder call.
- A morning summary: at the user's chosen hour, in their own time zone, what's
  on their calendar today (agent/calendar_feeds.py), what's due and what's
  overdue. Only on days there is something, and only
  within a few hours of that hour, so a server that was down all morning
  doesn't send "good morning" at 11 at night.

Each becomes a Notification row, shown in the app, and is pushed to every
device the user turned notifications on for (agent/push.py). A sweep runs
every SWEEP_SECONDS. A commitment that's done or dropped is never reminded.
With reminders switched off, due reminders are marked sent without being
sent, so switching back on doesn't release a backlog all at once.

Times are stored as naive UTC like the rest of the database. The browser
reports the user's time zone; until it has, there is no summary (no one
knows when their morning is) and the agent reads times as UTC.
"""

from ids import new_id
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from database import Notification, OpenLoop, ReminderSettings, SessionLocal

SWEEP_SECONDS = float(os.getenv("REMINDER_SWEEP_SECONDS", "30"))
# The morning summary goes out between digest_hour and this many hours later.
DIGEST_WINDOW_HOURS = 3
DIGEST_ITEMS = 3
NOTIFICATIONS_KEPT_DAYS = 60
MAX_TEXT = 300

DEFAULTS = {
    "enabled": True, "digest_enabled": True, "digest_hour": 9, "timezone": None,
    "review_enabled": True, "review_day": 6, "review_hour": 18,
    "brief_lead_minutes": 15, "followup_enabled": True,
}
_KEYS = tuple(DEFAULTS)


# ---- Settings ----

def zone(name: Optional[str]) -> Optional[ZoneInfo]:
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def get_settings(user_id: str) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.query(ReminderSettings).filter(ReminderSettings.user_id == user_id).first()
        if not row:
            return dict(DEFAULTS)
        return {
            "enabled": bool(row.enabled),
            "digest_enabled": bool(row.digest_enabled),
            "digest_hour": row.digest_hour if row.digest_hour is not None else 9,
            "timezone": row.timezone,
            "review_enabled": row.review_enabled is not False,
            "review_day": row.review_day if row.review_day is not None else 6,
            "review_hour": row.review_hour if row.review_hour is not None else 18,
            "brief_lead_minutes": 15 if row.brief_lead_minutes is None else row.brief_lead_minutes,
            "followup_enabled": row.followup_enabled is not False,
        }


def save_settings(user_id: str, **changes: Any) -> Dict[str, Any]:
    """Change some settings; a key left out keeps its value. Raises ValueError
    on a time zone or hour that can't be right."""
    if "timezone" in changes and changes["timezone"] is not None and zone(changes["timezone"]) is None:
        raise ValueError("Unknown time zone.")
    for key, top in (("digest_hour", 23), ("review_hour", 23), ("review_day", 6)):
        if key in changes and changes[key] is not None:
            v = changes[key]
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= top:
                raise ValueError(f"{key} must be 0 to {top}.")
    if changes.get("brief_lead_minutes") is not None:
        from agent.meeting_brief import LEAD_CHOICES
        v = changes["brief_lead_minutes"]
        if isinstance(v, bool) or v not in LEAD_CHOICES:
            raise ValueError("brief_lead_minutes must be one of " + ", ".join(map(str, LEAD_CHOICES)) + ".")
    with SessionLocal() as db:
        row = db.query(ReminderSettings).filter(ReminderSettings.user_id == user_id).first()
        if not row:
            row = ReminderSettings(user_id=user_id, **{k: v for k, v in DEFAULTS.items()})
            db.add(row)
        for key in _KEYS:
            if key in changes and changes[key] is not None:
                setattr(row, key, changes[key])
        if changes.get("digest_hour") is not None or changes.get("timezone") is not None:
            # A new morning hour or a new zone starts fresh: today's summary
            # may still be due under the new setting.
            row.last_digest_on = None
        if any(changes.get(k) is not None for k in ("review_day", "review_hour", "timezone")):
            row.last_review_nudge_on = None
        db.commit()
    return get_settings(user_id)


def local_now(user_id: str, now: Optional[datetime] = None) -> Tuple[datetime, Optional[str]]:
    """The user's wall-clock time (naive) and their zone name, or UTC and None."""
    now = now or datetime.utcnow()
    tz_name = get_settings(user_id)["timezone"]
    tz = zone(tz_name)
    if tz is None:
        return now, None
    return now.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None), tz_name


def to_utc(local: datetime, tz_name: Optional[str]) -> datetime:
    """A naive wall-clock time in the user's zone, as naive UTC."""
    tz = zone(tz_name)
    if tz is None:
        return local
    return local.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def from_utc(dt: datetime, tz_name: Optional[str]) -> datetime:
    tz = zone(tz_name)
    if tz is None:
        return dt
    return dt.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)


def _clock(local: datetime) -> str:
    """'Fri 25 Dec, 17:00'."""
    return local.strftime("%a %d %b, %H:%M")


# ---- Reminders on commitments ----

def set_loop_reminder(loop_id: str, user_id: str, remind_at: Optional[datetime]) -> bool:
    """Set (naive UTC) or clear a commitment's reminder. A new time re-arms
    it, even if an earlier one already went out. False if it isn't theirs."""
    with SessionLocal() as db:
        loop = db.query(OpenLoop).filter(OpenLoop.id == loop_id, OpenLoop.user_id == user_id).first()
        if not loop:
            return False
        loop.remind_at = remind_at
        loop.reminded_at = None
        db.commit()
        return True


def remind_about(
    user_id: str, what: str, remind_at: datetime, session_id: Optional[str] = None, _retry: bool = True
) -> Dict[str, Any]:
    """For the agent: remind the user of `what` at `remind_at` (naive UTC).

    If an open commitment already says the same thing (the extractor may file
    it from the same message), the reminder goes on that one; otherwise a new
    commitment is made. One without a due date is given the reminder's day."""
    from agent.open_loops import _tokens, add_open_loop

    what = " ".join((what or "").split())[:MAX_TEXT]
    if not what:
        raise ValueError("Say what the reminder is for.")
    tz_name = get_settings(user_id)["timezone"]
    local = from_utc(remind_at, tz_name)
    end_of_day = to_utc(local.replace(hour=23, minute=59, second=0, microsecond=0), tz_name)

    with SessionLocal() as db:
        wanted = _tokens(what)
        match = None
        for loop in db.query(OpenLoop).filter(OpenLoop.user_id == user_id, OpenLoop.status == "open").all():
            other = _tokens(loop.description)
            if wanted and other and len(wanted & other) / len(wanted | other) >= 0.6:
                match = loop
                break
        if match is not None:
            match.remind_at = remind_at
            match.reminded_at = None
            if match.due_at is None:
                match.due_at = end_of_day
            db.commit()
            return {"loop_id": match.id, "created": False, "description": match.description}

    loop_id = add_open_loop(what, user_id, session_id=session_id, due_at=end_of_day)
    if loop_id is None:
        if _retry:  # a duplicate appeared in between: put the reminder on it
            return remind_about(user_id, what, remind_at, session_id, _retry=False)
        raise ValueError("Couldn't save that reminder. Try again.")
    set_loop_reminder(loop_id, user_id, remind_at)
    return {"loop_id": loop_id, "created": True, "description": what}


# ---- Notifications ----

def _serialize(n: Notification) -> Dict[str, Any]:
    return {
        "id": n.id,
        "kind": n.kind,
        "title": n.title,
        "body": n.body,
        "url": n.url,
        "loop_id": n.loop_id,
        "created_at": n.created_at.isoformat() + "Z" if n.created_at else None,
        "read": n.read_at is not None,
    }


def add_notification(
    user_id: str, kind: str, title: str, body: str, url: Optional[str] = None, loop_id: Optional[str] = None
) -> Dict[str, Any]:
    with SessionLocal() as db:
        n = Notification(
            id=new_id(), user_id=user_id, kind=kind, title=title[:120], body=body[:MAX_TEXT * 2],
            url=url, loop_id=loop_id, created_at=datetime.utcnow(),
        )
        db.add(n)
        db.commit()
        return _serialize(n)


async def notify(
    user_id: str, kind: str, title: str, body: str, url: Optional[str] = None,
    loop_id: Optional[str] = None, send=None, *, brief_key: Optional[str] = None, whatsapp=None,
) -> Dict[str, Any]:
    """Record a notification, push it to the user's devices, and send it to
    their WhatsApp if they linked it (agent/whatsapp.py). `brief_key` ties an
    after-meeting question to its meeting, so a reply on WhatsApp becomes
    the note."""
    if send is None:
        from agent.push import send_to_user as send
    note = add_notification(user_id, kind, title, body, url, loop_id)
    note["pushed"] = await send(
        user_id,
        {"id": note["id"], "title": title, "body": body, "url": url or "/commitments", "tag": loop_id or note["id"]},
        "high" if kind == "reminder" else "normal",
    )
    if whatsapp is None:
        from agent.whatsapp import deliver as whatsapp
    try:
        note["whatsapp"] = await whatsapp(user_id, kind, title, body, url, brief_key=brief_key)
    except Exception as e:
        print(f"WhatsApp delivery skipped: {type(e).__name__}")
        note["whatsapp"] = "failed"
    return note


def list_notifications(user_id: str, limit: int = 30) -> Dict[str, Any]:
    with SessionLocal() as db:
        q = db.query(Notification).filter(Notification.user_id == user_id)
        unread = q.filter(Notification.read_at.is_(None)).count()
        items = q.order_by(Notification.created_at.desc()).limit(limit).all()
        return {"items": [_serialize(n) for n in items], "unread": unread}


def mark_read(user_id: str, ids: Optional[List[str]] = None) -> int:
    """Mark these notifications read, or all of them when ids is None."""
    with SessionLocal() as db:
        q = db.query(Notification).filter(Notification.user_id == user_id, Notification.read_at.is_(None))
        if ids is not None:
            q = q.filter(Notification.id.in_(ids))
        n = q.update({Notification.read_at: datetime.utcnow()}, synchronize_session=False)
        db.commit()
        return n


# ---- The sweep ----

def _due_loops(now: datetime) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        loops = (
            db.query(OpenLoop)
            .filter(
                OpenLoop.status == "open",
                OpenLoop.remind_at.isnot(None),
                OpenLoop.remind_at <= now,
                OpenLoop.reminded_at.is_(None),
            )
            .order_by(OpenLoop.remind_at.asc())
            .limit(500)
            .all()
        )
        return [{"id": l.id, "user_id": l.user_id, "description": l.description, "remind_at": l.remind_at} for l in loops]


def _claim(loop_id: str, remind_at: datetime, now: datetime) -> bool:
    """Mark one reminder sent, unless something else did or it was moved in
    the meantime. Only the caller that flips it sends it."""
    with SessionLocal() as db:
        n = (
            db.query(OpenLoop)
            .filter(OpenLoop.id == loop_id, OpenLoop.reminded_at.is_(None), OpenLoop.remind_at == remind_at)
            .update({OpenLoop.reminded_at: now}, synchronize_session=False)
        )
        db.commit()
        return n == 1


def digest_text(user_id: str, end_of_today_utc: datetime, now: datetime) -> Optional[Tuple[str, str]]:
    """The morning summary's title and body, or None when nothing is due."""
    with SessionLocal() as db:
        loops = (
            db.query(OpenLoop)
            .filter(
                OpenLoop.user_id == user_id,
                OpenLoop.status == "open",
                OpenLoop.due_at.isnot(None),
                OpenLoop.due_at <= end_of_today_utc,
            )
            .order_by(OpenLoop.due_at.asc())
            .all()
        )
        items = [(l.description, l.due_at < now) for l in loops]
    if not items:
        return None
    overdue = sum(1 for _, late in items if late)
    today = len(items) - overdue
    parts = []
    if today:
        parts.append(f"{today} due today")
    if overdue:
        parts.append(f"{overdue} overdue")
    title = "Commitments: " + ", ".join(parts)
    names = [d for d, _ in items[:DIGEST_ITEMS]]
    body = "; ".join(names)
    if len(items) > DIGEST_ITEMS:
        body += f"; and {len(items) - DIGEST_ITEMS} more"
    return title, body


def _digest_candidates() -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        rows = (
            db.query(ReminderSettings)
            .filter(
                ReminderSettings.enabled.is_(True),
                ReminderSettings.digest_enabled.is_(True),
                ReminderSettings.timezone.isnot(None),
            )
            .all()
        )
        return [
            {"user_id": r.user_id, "timezone": r.timezone, "hour": r.digest_hour or 0, "last": r.last_digest_on}
            for r in rows
        ]


def _claim_digest(user_id: str, day: str, last: Optional[str]) -> bool:
    with SessionLocal() as db:
        q = db.query(ReminderSettings).filter(ReminderSettings.user_id == user_id)
        q = q.filter(ReminderSettings.last_digest_on.is_(None)) if last is None else q.filter(ReminderSettings.last_digest_on == last)
        n = q.update({ReminderSettings.last_digest_on: day}, synchronize_session=False)
        db.commit()
        return n == 1


async def sweep_once(now: Optional[datetime] = None, send=None) -> Dict[str, int]:
    """Send every reminder that's due and every morning summary whose hour has
    come. Safe to run from more than one worker: each is claimed first."""
    now = now or datetime.utcnow()
    sent = {"reminders": 0, "digests": 0, "skipped": 0}

    enabled_cache: Dict[str, bool] = {}
    for loop in _due_loops(now):
        uid = loop["user_id"]
        if not uid:
            continue
        if uid not in enabled_cache:
            enabled_cache[uid] = get_settings(uid)["enabled"]
        if not _claim(loop["id"], loop["remind_at"], now):
            continue
        if not enabled_cache[uid]:
            sent["skipped"] += 1
            continue
        late = now - loop["remind_at"] > timedelta(hours=1)
        title = "Reminder"
        if late:
            tz_name = get_settings(uid)["timezone"]
            title = f"Reminder, from {_clock(from_utc(loop['remind_at'], tz_name))}"
        await notify(uid, "reminder", title, loop["description"], "/commitments", loop["id"], send=send)
        sent["reminders"] += 1

    for c in _digest_candidates():
        tz = zone(c["timezone"])
        if tz is None:
            continue
        local = now.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)
        day = local.strftime("%Y-%m-%d")
        if c["last"] == day or not (c["hour"] <= local.hour < c["hour"] + DIGEST_WINDOW_HOURS):
            continue
        if not _claim_digest(c["user_id"], day, c["last"]):
            continue
        end_of_today = to_utc(local.replace(hour=23, minute=59, second=59, microsecond=0), c["timezone"])
        text = digest_text(c["user_id"], end_of_today, now)
        try:
            from agent.calendar_feeds import today_line
            cal = today_line(c["user_id"], now)
        except Exception:
            cal = None  # the summary still helps without the calendar
        if cal:
            events = f"{cal[0]} {'event' if cal[0] == 1 else 'events'}"
            title = f"Today: {events}" + (", " + text[0].removeprefix("Commitments: ") if text else "")
            body = cal[1] + (f". Commitments: {text[1]}" if text else "")
            await notify(c["user_id"], "digest", title, body, "/today", send=send)
            sent["digests"] += 1
        elif text:
            await notify(c["user_id"], "digest", text[0], text[1], "/commitments", send=send)
            sent["digests"] += 1

    sent["reviews"] = await _review_nudges(now, send)
    try:
        from agent.meeting_brief import sweep as brief_sweep
        sent.update(await brief_sweep(now, send))
    except Exception as e:
        print(f"Meeting brief sweep failed: {type(e).__name__}: {e}")
    return sent


REVIEW_NUDGE_TITLE = "Weekly review"
REVIEW_NUDGE_BODY = "Ten minutes to close out the week: what got done, what's still open, and what matters next."


def _review_candidates() -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        rows = (
            db.query(ReminderSettings)
            .filter(
                ReminderSettings.enabled.is_(True),
                ReminderSettings.review_enabled.isnot(False),
                ReminderSettings.timezone.isnot(None),
            )
            .all()
        )
        return [
            {
                "user_id": r.user_id, "timezone": r.timezone,
                "day": 6 if r.review_day is None else r.review_day,
                "hour": 18 if r.review_hour is None else r.review_hour,
                "last": r.last_review_nudge_on,
            }
            for r in rows
        ]


def _claim_review_nudge(user_id: str, week: str, last: Optional[str]) -> bool:
    with SessionLocal() as db:
        q = db.query(ReminderSettings).filter(ReminderSettings.user_id == user_id)
        q = (q.filter(ReminderSettings.last_review_nudge_on.is_(None)) if last is None
             else q.filter(ReminderSettings.last_review_nudge_on == last))
        n = q.update({ReminderSettings.last_review_nudge_on: week}, synchronize_session=False)
        db.commit()
        return n == 1


async def _review_nudges(now: datetime, send=None) -> int:
    """On the user's review day, within a few hours of their hour, once per
    week, and only if that week's review isn't done yet."""
    from agent.weekly_review import is_completed, week_to_review

    count = 0
    for c in _review_candidates():
        tz = zone(c["timezone"])
        if tz is None:
            continue
        local = now.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)
        if local.weekday() != c["day"] or not (c["hour"] <= local.hour < c["hour"] + DIGEST_WINDOW_HOURS):
            continue
        week = week_to_review(c["user_id"], local.date()).isoformat()
        if c["last"] == week or is_completed(c["user_id"], week):
            continue
        if not _claim_review_nudge(c["user_id"], week, c["last"]):
            continue
        await notify(c["user_id"], "review", REVIEW_NUDGE_TITLE, REVIEW_NUDGE_BODY, "/review", send=send)
        count += 1
    return count


def _prune(now: datetime) -> None:
    with SessionLocal() as db:
        db.query(Notification).filter(
            Notification.created_at < now - timedelta(days=NOTIFICATIONS_KEPT_DAYS)
        ).delete(synchronize_session=False)
        db.commit()


async def reminders_background_task() -> None:
    """Started from main.py's lifespan."""
    pruned_on = None
    while True:
        try:
            now = datetime.utcnow()
            await sweep_once(now)
            if pruned_on != now.date():
                _prune(now)
                pruned_on = now.date()
        except Exception as e:
            print(f"Reminder sweep failed: {type(e).__name__}: {e}")
        await asyncio.sleep(SWEEP_SECONDS)


# ---- For the agent ----

def parse_local(when: str) -> datetime:
    """'2026-12-25T17:00' (a 'Z' or offset is honoured) as a naive time."""
    when = (when or "").strip().replace(" ", "T", 1)
    dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    return dt


def set_reminder_for(user_id: str, what: str, when: str, session_id: Optional[str] = None,
                     now: Optional[datetime] = None) -> str:
    """The agent's set_reminder tool, minus the plumbing. Returns the text the
    model reads back."""
    from agent.push import has_devices

    now = now or datetime.utcnow()
    try:
        parsed = parse_local(when)
    except ValueError:
        return "Couldn't read that time. Use the local date and time as YYYY-MM-DDTHH:MM."
    tz_name = get_settings(user_id)["timezone"]
    if parsed.tzinfo is not None:
        at = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        at = to_utc(parsed, tz_name)
    if at < now - timedelta(minutes=1):
        return "That time has already passed. Ask the user for a time in the future."
    if at > now + timedelta(days=366 * 2):
        return "That's more than two years away. Ask the user for a nearer time."
    try:
        result = remind_about(user_id, what, at, session_id)
    except ValueError as e:
        return str(e)
    local = from_utc(at, tz_name)
    zone_note = f" ({tz_name})" if tz_name else " (UTC; the user's time zone isn't known yet)"
    out = f"Reminder set for {_clock(local)}{zone_note}: {result['description']}. It's on the Commitments page."
    settings = get_settings(user_id)
    if not settings["enabled"]:
        out += " Reminders are switched off in Settings, so it won't be sent until they're on; tell the user."
    elif not has_devices(user_id):
        out += (" Notifications aren't turned on for any device, so it will only show inside Ember. "
                "Mention they can turn them on in Settings, under Reminders.")
    return out


def prompt_block(user_id: Optional[str], now: Optional[datetime] = None) -> str:
    """The user's local time, so "remind me at 5" and "tomorrow" mean their 5
    and their tomorrow."""
    if not user_id:
        return ""
    local, tz_name = local_now(user_id, now)
    where = tz_name or "UTC; their time zone isn't known yet"
    return (
        f"\n\nThe user's local time is {local.strftime('%A %d %B %Y, %H:%M')} ({where}). "
        "When they ask to be reminded of something at a time, call set_reminder with that local time; "
        "if they give no time, ask for one rather than guessing.\n"
    )
