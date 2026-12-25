"""
Meeting briefs: before a meeting, what Ember knows about the people in it;
afterwards, a question about how it went.

Who is in it. Attendee names from the calendar (agent/calendar_feeds.py) and
names in the title ("Call with Rahul") are matched to the people Ember knows
(agent/people.py), whose key is the name the user uses for them:
  name        the attendee's full name is a person's name
  first_name  the attendee's first name is one person's name, or the first
              word of only one person's name
  title       a person's name, or a first name only they have, is in the title
  ambiguous   the first name fits more than one person: shown with "?" and
              the candidates, never guessed
An attendee who matches no one is listed by name only.

What the brief holds, per matched person: relation, when they last came up,
the newest facts (not ones the user asked Ember to keep quiet), open
commitments and open decisions that name them, a birthday within two weeks;
and for the meeting, the user's note from the last time it happened (same
calendar series, or the same title). All of that is gathered without a model.
A background model then writes a two or three sentence summary from it,
cached against a hash of what it was written from, and the brief works
without it if the model can't answer.

When. The reminders sweep (agent/reminders.py) calls `sweep` every 30
seconds: a brief goes out `brief_lead_minutes` before a timed meeting (0 is
off), and "how did it go?" up to FOLLOWUP_WINDOW after it ends, both only
for meetings with someone Ember knows or a past note, and each at most once
per occurrence (claimed on the MeetingBrief row). The user's answer is kept
on the row, shown next time, and goes through the memory extractor like
anything said in chat.
"""

import asyncio
import hashlib
import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.exc import IntegrityError

import database
from database import CalendarEvent, Decision, MeetingBrief, ReminderSettings, SemanticFact
from ids import new_id

LEAD_CHOICES = (0, 5, 10, 15, 30, 60)
MAX_LEAD = max(LEAD_CHOICES)
FOLLOWUP_WINDOW = timedelta(hours=3)
FOLLOWUP_DELAY = timedelta(minutes=2)
FACTS_PER_PERSON = 5
BIRTHDAY_DAYS = 14
MAX_NOTE = 2000
SUMMARY_TIMEOUT = 25

SUMMARY_PROMPT = (
    "You help someone prepare for a meeting that starts soon. From the notes below, write two or three "
    "short sentences addressed to them as 'you': what is worth having in mind, such as something they "
    "promised the other person, a decision involving them, how it went last time, or a personal detail "
    "worth acknowledging. Use only what the notes say and never add anything. Leave out anyone the notes "
    "say nothing about. Plain sentences: no list, "
    "no greeting, no heading. If the notes hold nothing useful, reply with an empty string."
)


# ---- Matching -------------------------------------------------------------

def people_index(db, user_id: str) -> Dict[str, Dict[str, Any]]:
    """Every person Ember knows: key -> {"name": display name, "facts": [...]}."""
    from agent.people import _person_facts, is_self, key_of
    groups: Dict[str, List[SemanticFact]] = {}
    for f in _person_facts(db, user_id):
        if not is_self(f.entity):
            groups.setdefault(key_of(f.entity), []).append(f)
    index = {}
    for key, facts in groups.items():
        counts: Dict[str, int] = {}
        for f in facts:
            counts[f.entity.strip()] = counts.get(f.entity.strip(), 0) + 1
        index[key] = {"name": max(counts, key=lambda n: (counts[n], n != n.lower())), "facts": facts}
    return index


def match_people(title: str, attendees: List[Dict[str, str]], index: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Who in this meeting Ember knows. See the module docstring for the rules."""
    from agent.people import _mention_pattern, key_of
    by_first: Dict[str, List[str]] = {}
    for k in index:
        by_first.setdefault(k.split()[0], []).append(k)

    out: List[Dict[str, Any]] = []
    taken = set()
    for a in attendees or []:
        name = a.get("name") or ""
        k = key_of(name)
        if not k:
            continue
        if k in index:
            hit = {"attendee": name, "key": k, "match": "name", "candidates": []}
        else:
            cands = sorted(set(by_first.get(k.split()[0], [])))
            if len(cands) == 1:
                hit = {"attendee": name, "key": cands[0], "match": "first_name", "candidates": []}
            elif cands:
                hit = {"attendee": name, "key": None, "match": "ambiguous",
                       "candidates": [index[c]["name"] for c in cands]}
            else:
                hit = {"attendee": name, "key": None, "match": None, "candidates": []}
        if hit["key"] and hit["key"] in taken:
            continue
        if hit["key"]:
            taken.add(hit["key"])
        out.append(hit)

    for k, p in index.items():
        if k in taken:
            continue
        first = k.split()[0]
        named = _mention_pattern(p["name"]).search(title or "")
        by_first_name = (len(first) >= 3 and len(by_first.get(first, [])) == 1
                         and _mention_pattern(first).search(title or ""))
        if named or by_first_name:
            out.append({"attendee": None, "key": k, "match": "title", "candidates": []})
            taken.add(k)
    return out


# ---- Building -------------------------------------------------------------

def _utc(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _event(db, user_id: str, key: str) -> Optional[CalendarEvent]:
    return (
        db.query(CalendarEvent)
        .filter(CalendarEvent.user_id == user_id, CalendarEvent.occurrence_key == key)
        .first()
    )


def _row(db, user_id: str, key: str) -> Optional[MeetingBrief]:
    return db.query(MeetingBrief).filter(MeetingBrief.user_id == user_id, MeetingBrief.occurrence_key == key).first()


def _ensure_row(db, user_id: str, key: str, ev: Optional[CalendarEvent]) -> MeetingBrief:
    """The MeetingBrief row for this occurrence, made if missing. Commits."""
    row = _row(db, user_id, key)
    if row:
        if ev:
            row.title, row.starts_at, row.ends_at = ev.title, ev.starts_at, ev.ends_at
            row.series_uid = ev.uid or row.series_uid
        db.commit()
        return row
    row = MeetingBrief(
        id=new_id(), user_id=user_id, occurrence_key=key,
        series_uid=ev.uid if ev else None, title=ev.title if ev else None,
        starts_at=ev.starts_at if ev else None, ends_at=ev.ends_at if ev else None,
        created_at=datetime.utcnow(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # made by another worker a moment ago
        row = _row(db, user_id, key)
    return row


def _last_note(db, user_id: str, key: str, uid: Optional[str], title: Optional[str],
               before: Optional[datetime]) -> Optional[Dict[str, Any]]:
    """The user's note from the last time this meeting happened."""
    q = db.query(MeetingBrief).filter(
        MeetingBrief.user_id == user_id,
        MeetingBrief.occurrence_key != key,
        MeetingBrief.note.isnot(None),
    )
    if before:
        q = q.filter(MeetingBrief.starts_at < before)
    rows = q.order_by(MeetingBrief.starts_at.desc()).limit(50).all()
    t = (title or "").strip().lower()
    for r in rows:
        if (uid and r.series_uid == uid) or (t and (r.title or "").strip().lower() == t):
            return {"date": _utc(r.starts_at), "note": r.note}
    return None


def _decisions_for(db, user_id: str, name: str) -> List[Dict[str, str]]:
    from agent.people import _mention_pattern
    pat = _mention_pattern(name)
    rows = db.query(Decision).filter(Decision.user_id == user_id, Decision.status == "open").all()
    return [{"id": d.id, "title": d.title} for d in rows if pat.search(f"{d.title} {d.context or ''}")][:3]


def build(user_id: str, key: str, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The brief for one occurrence, without the model's summary. None when
    neither the calendar nor a past brief knows the key."""
    from agent.people import _summarize
    from agent.reminders import from_utc, get_settings

    now = now or datetime.utcnow()
    tz_name = get_settings(user_id).get("timezone")
    with database.SessionLocal() as db:
        ev = _event(db, user_id, key)
        row = _row(db, user_id, key)
        if not ev and not row:
            return None
        title = ev.title if ev else row.title
        starts = ev.starts_at if ev else row.starts_at
        ends = ev.ends_at if ev else row.ends_at
        all_day = bool(ev.all_day) if ev else False
        uid = ev.uid if ev else row.series_uid
        index = people_index(db, user_id)
        matches = match_people(title or "", (ev.attendees if ev else None) or [], index)

        people = []
        for m in matches:
            entry: Dict[str, Any] = {
                "name": m["attendee"], "key": m["key"], "match": m["match"], "candidates": m["candidates"],
            }
            if m["key"]:
                p = index[m["key"]]
                s = _summarize(m["key"], p["facts"], db, user_id, now)
                facts = sorted(
                    (f for f in p["facts"] if not f.no_resurface),
                    key=lambda f: f.created_at or f.timestamp or now, reverse=True,
                )
                entry.update({
                    "name": s["name"],
                    "relation": s["relation"],
                    "last_mentioned": s["last_mentioned"],
                    "days_since_mentioned": s["days_since_mentioned"],
                    "facts": [f.fact for f in facts[:FACTS_PER_PERSON]],
                    "open_commitments": s["open_commitments"][:5],
                    "decisions": _decisions_for(db, user_id, s["name"]),
                    "birthday": s["birthday"] if s["birthday"] and s["birthday"]["days_until"] <= BIRTHDAY_DAYS else None,
                })
            people.append(entry)

        local_start = None if starts is None else (starts if all_day else from_utc(starts, tz_name))
        local_end = None if ends is None else (ends if all_day else from_utc(ends, tz_name))
        return {
            "key": key,
            "event_id": ev.id if ev else None,
            "title": title,
            "location": ev.location if ev else None,
            "all_day": all_day,
            "starts_at": _utc(starts),
            "ends_at": _utc(ends),
            "start_local": local_start.isoformat() if local_start else None,
            "end_local": local_end.isoformat() if local_end else None,
            "time": None if all_day or not local_start else local_start.strftime("%H:%M"),
            "ended": bool(ends and ends <= now),
            "people": people,
            "last_time": _last_note(db, user_id, key, uid, title, starts),
            "note": row.note if row else None,
            "noted_at": _utc(row.noted_at) if row and row.noted_at else None,
        }


def meaningful(brief: Dict[str, Any]) -> bool:
    """Worth interrupting the user for: someone Ember knows, or a past note."""
    return any(p.get("key") for p in brief["people"]) or bool(brief.get("last_time"))


def _source(brief: Dict[str, Any]) -> str:
    keep = {
        "title": brief["title"],
        "people": [{k: p.get(k) for k in ("name", "relation", "facts", "open_commitments", "decisions", "birthday",
                                           "days_since_mentioned")} for p in brief["people"] if p.get("key")],
        "last_time": brief.get("last_time"),
    }
    return json.dumps(keep, sort_keys=True, default=str)


def notes_text(brief: Dict[str, Any]) -> str:
    """The brief as plain notes: for the model, the agent and MCP."""
    lines = [f"Meeting: {brief['title']}" + (f" at {brief['time']}" if brief.get("time") else "")]
    if brief.get("location"):
        lines.append(f"Where: {brief['location']}")
    for p in brief["people"]:
        if not p.get("key"):
            if p.get("match") == "ambiguous":
                lines.append(f"- {p['name']}: could be {' or '.join(p['candidates'])}, not sure which")
            elif p.get("name"):
                lines.append(f"- {p['name']}: nothing known yet")
            continue
        head = p["name"] + (f" (the user's {p['relation']})" if p.get("relation") else "")
        lines.append(f"- {head}")
        if p.get("days_since_mentioned") is not None:
            lines.append(f"  last came up {p['days_since_mentioned']} days ago")
        for f in p.get("facts", []):
            lines.append(f"  fact: {f}")
        for c in p.get("open_commitments", []):
            lines.append(f"  open commitment: {c['description']}")
        for d in p.get("decisions", []):
            lines.append(f"  open decision: {d['title']}")
        if p.get("birthday"):
            lines.append(f"  birthday in {p['birthday']['days_until']} days")
    if not brief["people"]:
        lines.append("No attendees are listed, and no one Ember knows is named in the title.")
    if brief.get("last_time"):
        lines.append(f"Last time this meeting happened, the user noted: {brief['last_time']['note']}")
    return "\n".join(lines)


async def summarize(brief: Dict[str, Any]) -> Optional[str]:
    """Two or three sentences from the brief, or None (nothing to say, or no model)."""
    if not meaningful(brief):
        return None
    from langchain_core.messages import HumanMessage, SystemMessage
    from agent.models import background_llm
    try:
        resp = await asyncio.wait_for(
            background_llm(temperature=0.2).ainvoke(
                [SystemMessage(content=SUMMARY_PROMPT), HumanMessage(content=notes_text(brief))]
            ),
            SUMMARY_TIMEOUT,
        )
    except Exception as e:
        print(f"  Meeting brief summary failed: {type(e).__name__}")
        return None
    text = " ".join(str(resp.content or "").split()).strip().strip('"')
    return text[:600] or None


async def get_brief(user_id: str, key: str, now: Optional[datetime] = None, with_summary: bool = True) -> Optional[Dict[str, Any]]:
    """The brief with its summary, reusing the cached one while the facts behind it are unchanged."""
    brief = build(user_id, key, now)
    if brief is None:
        return None
    brief["summary"] = None
    if not with_summary or not meaningful(brief):
        return brief
    digest = hashlib.sha256(_source(brief).encode()).hexdigest()[:32]
    with database.SessionLocal() as db:
        row = _row(db, user_id, key)
        if row and row.summary_hash == digest:
            brief["summary"] = row.summary
            return brief
    summary = await summarize(brief)
    brief["summary"] = summary
    if summary:
        with database.SessionLocal() as db:
            row = _ensure_row(db, user_id, key, _event(db, user_id, key))
            row.summary, row.summary_hash = summary, digest
            db.commit()
    return brief


def next_key(user_id: str, now: Optional[datetime] = None, days: int = 7) -> Optional[str]:
    """The next timed meeting, or the one under way."""
    now = now or datetime.utcnow()
    with database.SessionLocal() as db:
        ev = (
            db.query(CalendarEvent)
            .filter(
                CalendarEvent.user_id == user_id,
                CalendarEvent.all_day.is_(False),
                CalendarEvent.ends_at > now,
                CalendarEvent.starts_at <= now + timedelta(days=days),
                CalendarEvent.occurrence_key.isnot(None),
            )
            .order_by(CalendarEvent.starts_at.asc())
            .first()
        )
        return ev.occurrence_key if ev else None


def save_note(user_id: str, key: str, note: str) -> Optional[Dict[str, Any]]:
    """Keep the user's note on this occurrence (empty clears it). None if the key is unknown."""
    note = (note or "").strip()[:MAX_NOTE]
    with database.SessionLocal() as db:
        ev = _event(db, user_id, key)
        if not ev and not _row(db, user_id, key):
            return None
        row = _ensure_row(db, user_id, key, ev)
        row.note = note or None
        row.noted_at = datetime.utcnow() if note else None
        db.commit()
        return {"key": key, "title": row.title, "starts_at": row.starts_at, "note": row.note,
                "noted_at": _utc(row.noted_at) if row.noted_at else None}


def note_for_memory(title: Optional[str], names: List[str], starts_at: Optional[datetime], note: str) -> str:
    """How a meeting note is put to the memory extractor."""
    who = f" with {', '.join(names)}" if names else ""
    when = f" on {starts_at.strftime('%d %B %Y')}" if starts_at else ""
    return f"Notes from my meeting \"{title or 'a meeting'}\"{who}{when}: {note}"


# ---- Sending --------------------------------------------------------------

def _settings_for(user_ids) -> Dict[str, Dict[str, Any]]:
    out = {}
    with database.SessionLocal() as db:
        for r in db.query(ReminderSettings).filter(ReminderSettings.user_id.in_(list(user_ids))).all():
            out[r.user_id] = {
                "enabled": r.enabled is not False,
                "lead": 15 if r.brief_lead_minutes is None else r.brief_lead_minutes,
                "followup": r.followup_enabled is not False,
                "timezone": r.timezone,
            }
    return out


DEFAULT_SETTINGS = {"enabled": True, "lead": 15, "followup": True, "timezone": None}


def _claim(user_id: str, key: str, field: str, now: datetime) -> bool:
    """Mark this occurrence's brief or follow-up sent; only the caller that flips it sends."""
    col = getattr(MeetingBrief, field)
    with database.SessionLocal() as db:
        _ensure_row(db, user_id, key, _event(db, user_id, key))
        n = (
            db.query(MeetingBrief)
            .filter(MeetingBrief.user_id == user_id, MeetingBrief.occurrence_key == key, col.is_(None))
            .update({col: now}, synchronize_session=False)
        )
        db.commit()
        return n == 1


def _already(user_id: str, key: str, field: str) -> bool:
    with database.SessionLocal() as db:
        row = _row(db, user_id, key)
        return bool(row and getattr(row, field))


def fallback_body(brief: Dict[str, Any]) -> str:
    known = [p for p in brief["people"] if p.get("key")]
    parts = []
    if known:
        names = ", ".join(p["name"] + (f" ({p['relation']})" if p.get("relation") else "") for p in known[:3])
        parts.append(f"With {names}.")
        loops = sum(len(p.get("open_commitments", [])) for p in known)
        if loops:
            parts.append(f"{loops} open {'commitment' if loops == 1 else 'commitments'}.")
    if brief.get("last_time"):
        parts.append(f"Last time: {brief['last_time']['note'][:120]}")
    return " ".join(parts) or "Open the brief to see what Ember knows."


async def sweep(now: Optional[datetime] = None, send=None) -> Dict[str, int]:
    """Send due briefs and after-meeting questions. Runs as system."""
    from agent.reminders import notify
    now = now or datetime.utcnow()
    sent = {"briefs": 0, "followups": 0}
    with database.SessionLocal() as db:
        upcoming = [
            (e.user_id, e.occurrence_key, e.starts_at)
            for e in db.query(CalendarEvent).filter(
                CalendarEvent.all_day.is_(False),
                CalendarEvent.occurrence_key.isnot(None),
                CalendarEvent.starts_at > now,
                CalendarEvent.starts_at <= now + timedelta(minutes=MAX_LEAD),
            ).all()
        ]
        ended = [
            (e.user_id, e.occurrence_key, e.title)
            for e in db.query(CalendarEvent).filter(
                CalendarEvent.all_day.is_(False),
                CalendarEvent.occurrence_key.isnot(None),
                CalendarEvent.ends_at <= now - FOLLOWUP_DELAY,
                CalendarEvent.ends_at > now - FOLLOWUP_WINDOW,
            ).all()
        ]
    settings = _settings_for({u for u, _, _ in upcoming} | {u for u, _, _ in ended})

    for user_id, key, starts in upcoming:
        s = settings.get(user_id, DEFAULT_SETTINGS)
        if not s["enabled"] or not s["lead"] or starts - now > timedelta(minutes=s["lead"]):
            continue
        if _already(user_id, key, "notified_at"):
            continue
        brief = build(user_id, key, now)
        if not brief or not meaningful(brief) or not _claim(user_id, key, "notified_at", now):
            continue
        full = await get_brief(user_id, key, now)
        body = (full or brief).get("summary") or fallback_body(brief)
        minutes = max(1, round((starts - now).total_seconds() / 60))
        await notify(user_id, "brief", f"In {minutes} min: {brief['title']}"[:120], body, f"/today?brief={key}", send=send)
        sent["briefs"] += 1

    for user_id, key, title in ended:
        s = settings.get(user_id, DEFAULT_SETTINGS)
        if not s["enabled"] or not s["followup"] or _already(user_id, key, "followup_sent_at"):
            continue
        brief = build(user_id, key, now)
        if not brief or brief.get("note") or not meaningful(brief):
            continue
        if not _claim(user_id, key, "followup_sent_at", now):
            continue
        await notify(user_id, "followup", f"How did {title} go?"[:120],
                     "Anything worth remembering? Add a note and Ember will keep it.",
                     f"/today?brief={key}", send=send, brief_key=key)
        sent["followups"] += 1
    return sent
