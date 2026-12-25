"""
Wellbeing check-ins: a ten-second note on mood, energy, stress and sleep,
once a day, and the patterns in them.

Burnout and low stretches are easy to miss from inside. A daily check-in is
cheap, and a few weeks of them show patterns the user wouldn't otherwise
see: short nights before bad days, or a better mood on days with exercise.
All of that is computed here, with no model call, and stated plainly with the
number of days behind it. A claim needs enough days on both sides to be made.

Check-ins are sensitive, so they stay out of chat. The only model that sees
them is the weekly reflection's, and only while the user allows it (Privacy
Center). This is not medical advice and doesn't pretend to be.
"""

from ids import new_id
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from database import SessionLocal, WellbeingCheckin

MAX_TAGS = 12
MAX_TAG_LEN = 30
MIN_DAYS_PER_SIDE = 3      # days with and without a tag before comparing them
MIN_MOOD_GAP = 0.5         # smallest mood difference worth mentioning
LOW_MOOD = 2               # a mood at or below this counts as low
LOW_RUN_DAYS = 3           # this many low days in a row prompts the support note
SHORT_SLEEP_HOURS = 6.0

MOOD_WORDS = {1: "very low", 2: "low", 3: "okay", 4: "good", 5: "great"}


def parse_day(day: str) -> date:
    return date.fromisoformat(day)


def _scale(v: Optional[int]) -> Optional[int]:
    if v is None:
        return None
    v = int(v)
    if not 1 <= v <= 5:
        raise ValueError("mood, energy and stress are 1 to 5")
    return v


def clean_tags(tags) -> List[str]:
    seen, out = set(), []
    for t in tags or []:
        t = " ".join(str(t).split()).lower()[:MAX_TAG_LEN]
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:MAX_TAGS]


def serialize(c: WellbeingCheckin) -> Dict[str, Any]:
    return {
        "day": c.day,
        "mood": c.mood,
        "energy": c.energy,
        "stress": c.stress,
        "sleep_hours": c.sleep_hours,
        "tags": c.tags or [],
        "note": c.note,
    }


def upsert(user_id: str, day: str, mood=None, energy=None, stress=None, sleep_hours=None, tags=None, note=None) -> Dict[str, Any]:
    """Save the check-in for one local day, replacing that day's if any."""
    d = parse_day(day)  # raises ValueError on a bad date
    if d > date.today() + timedelta(days=1):  # a day of slack for time zones
        raise ValueError("can't check in for a future day")
    if sleep_hours is not None:
        sleep_hours = round(float(sleep_hours), 1)
        if not 0 <= sleep_hours <= 24:
            raise ValueError("sleep_hours is 0 to 24")
    values = dict(
        mood=_scale(mood), energy=_scale(energy), stress=_scale(stress), sleep_hours=sleep_hours,
        tags=clean_tags(tags), note=(note or "").strip()[:1000] or None,
    )
    if all(v in (None, []) for v in values.values()):
        raise ValueError("a check-in needs at least one answer")
    with SessionLocal() as db:
        c = db.query(WellbeingCheckin).filter(WellbeingCheckin.user_id == user_id, WellbeingCheckin.day == d.isoformat()).first()
        if not c:
            c = WellbeingCheckin(id=new_id(), user_id=user_id, day=d.isoformat())
            db.add(c)
        for k, v in values.items():
            setattr(c, k, v)
        c.updated_at = datetime.utcnow()
        db.commit()
        return serialize(c)


def delete(user_id: str, day: str) -> bool:
    with SessionLocal() as db:
        n = db.query(WellbeingCheckin).filter(WellbeingCheckin.user_id == user_id, WellbeingCheckin.day == day).delete()
        db.commit()
        return bool(n)


def list_checkins(user_id: str, today: date, days: int = 30) -> List[Dict[str, Any]]:
    """Check-ins from the last `days` days up to `today`, oldest first."""
    start = (today - timedelta(days=days - 1)).isoformat()
    with SessionLocal() as db:
        rows = (
            db.query(WellbeingCheckin)
            .filter(WellbeingCheckin.user_id == user_id, WellbeingCheckin.day >= start, WellbeingCheckin.day <= today.isoformat())
            .order_by(WellbeingCheckin.day.asc())
            .all()
        )
        return [serialize(c) for c in rows]


def _avg(values: List[float]) -> Optional[float]:
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 1) if values else None


def streak(days: List[str], today: date) -> int:
    """Consecutive days with a check-in, ending today (or yesterday, so the
    streak doesn't read as broken before today's check-in)."""
    have = set(days)
    d = today if today.isoformat() in have else today - timedelta(days=1)
    n = 0
    while d.isoformat() in have:
        n += 1
        d -= timedelta(days=1)
    return n


def insights(checkins: List[Dict[str, Any]], today: date) -> Dict[str, Any]:
    """Patterns in the check-ins, each with the days behind it. `checkins` is
    oldest first and may span up to 90 days."""
    by_day = {c["day"]: c for c in checkins}
    week = [by_day[d] for d in ((today - timedelta(days=i)).isoformat() for i in range(7)) if d in by_day]
    prev = [by_day[d] for d in ((today - timedelta(days=i)).isoformat() for i in range(7, 14)) if d in by_day]

    def summary(rows):
        return {
            "days": len(rows),
            "mood": _avg([r["mood"] for r in rows]),
            "energy": _avg([r["energy"] for r in rows]),
            "stress": _avg([r["stress"] for r in rows]),
            "sleep_hours": _avg([r["sleep_hours"] for r in rows]),
        }

    notes: List[Dict[str, str]] = []
    this_week, last_week = summary(week), summary(prev)
    if this_week["mood"] is not None and last_week["mood"] is not None and this_week["days"] >= 3 and last_week["days"] >= 3:
        diff = round(this_week["mood"] - last_week["mood"], 1)
        if abs(diff) >= MIN_MOOD_GAP:
            notes.append({
                "kind": "trend",
                "text": f"Your mood this week averages {this_week['mood']}, {'up' if diff > 0 else 'down'} from {last_week['mood']} the week before.",
            })

    short = [r for r in week if r["sleep_hours"] is not None and r["sleep_hours"] < SHORT_SLEEP_HOURS]
    if len(short) >= 3:
        notes.append({"kind": "sleep", "text": f"{len(short)} of the last 7 nights were under {SHORT_SLEEP_HOURS:g} hours of sleep."})

    # Sleep against mood, over everything given.
    slept = [r for r in checkins if r["sleep_hours"] is not None and r["mood"] is not None]
    low_sleep = [r["mood"] for r in slept if r["sleep_hours"] < SHORT_SLEEP_HOURS]
    good_sleep = [r["mood"] for r in slept if r["sleep_hours"] >= 7]
    if len(low_sleep) >= MIN_DAYS_PER_SIDE and len(good_sleep) >= MIN_DAYS_PER_SIDE:
        a, b = _avg(low_sleep), _avg(good_sleep)
        if abs(b - a) >= MIN_MOOD_GAP:
            notes.append({
                "kind": "sleep_mood",
                "text": f"After 7+ hours of sleep your mood averages {b}; after under {SHORT_SLEEP_HOURS:g} hours, {a} "
                        f"({len(good_sleep)} and {len(low_sleep)} days).",
            })

    # Each tag against the days without it.
    rated = [r for r in checkins if r["mood"] is not None]
    tag_notes = []
    for tag in sorted({t for r in rated for t in r["tags"]}):
        with_tag = [r["mood"] for r in rated if tag in r["tags"]]
        without = [r["mood"] for r in rated if tag not in r["tags"]]
        if len(with_tag) >= MIN_DAYS_PER_SIDE and len(without) >= MIN_DAYS_PER_SIDE:
            a, b = _avg(with_tag), _avg(without)
            if abs(a - b) >= MIN_MOOD_GAP:
                tag_notes.append((abs(a - b), {
                    "kind": "tag",
                    "text": f"On days tagged \"{tag}\" your mood averages {a}, against {b} on other days "
                            f"({len(with_tag)} and {len(without)} days).",
                }))
    notes += [n for _, n in sorted(tag_notes, key=lambda x: -x[0])[:3]]

    # A run of low days, counted back from the latest check-in.
    run = 0
    for c in reversed(checkins):
        if c["mood"] is not None and c["mood"] <= LOW_MOOD:
            run += 1
        elif c["mood"] is not None:
            break
    support = run >= LOW_RUN_DAYS

    return {
        "this_week": this_week,
        "last_week": last_week,
        "streak": streak(list(by_day), today),
        "notes": notes,
        "low_run": run,
        "support": support,
    }


def overview(user_id: str, today: date, days: int = 30) -> Dict[str, Any]:
    """What the Wellbeing page shows: recent check-ins and their patterns
    (patterns look back 90 days, the list shows `days`)."""
    history = list_checkins(user_id, today, 90)
    start = (today - timedelta(days=days - 1)).isoformat()
    return {
        "today": today.isoformat(),
        "checkins": [c for c in history if c["day"] >= start],
        "insights": insights(history, today),
    }


def reflection_text(user_id: str, today: date) -> str:
    """A plain summary of the last 7 days for the weekly reflection prompt,
    or "" when there are no check-ins."""
    week = list_checkins(user_id, today, 7)
    if not week:
        return ""
    s = insights(week, today)["this_week"]
    parts = [f"{len(week)} check-ins"]
    for key, label in (("mood", "mood"), ("energy", "energy"), ("stress", "stress")):
        if s[key] is not None:
            parts.append(f"{label} {s[key]}/5")
    if s["sleep_hours"] is not None:
        parts.append(f"sleep {s['sleep_hours']}h")
    tags: Dict[str, int] = {}
    for c in week:
        for t in c["tags"]:
            tags[t] = tags.get(t, 0) + 1
    line = "Averages: " + ", ".join(parts) + "."
    if tags:
        line += " Tags: " + ", ".join(f"{t} x{n}" for t, n in sorted(tags.items(), key=lambda x: -x[1])) + "."
    notes = [c["note"] for c in week if c["note"]]
    if notes:
        line += " Notes: " + " | ".join(n[:150] for n in notes[-3:])
    return line
