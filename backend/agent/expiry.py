"""
Memory expiry: "forget this after a date".

`valid_until` (agent/memory.py) marks a fact that has stopped being true; the
fact stays as history. Expiry is the user asking Ember to forget: at
`expires_at` the sweep deletes the fact, the older versions it replaced,
their embeddings, any resurfacing nudge built from them, and weekly
reflections that could have summarised them.

Who can set an expiry (`expiry_source`):
  user    the memory page; clearing it also stores "user", which keeps a
          category policy from putting one back
  chat    the user asked in chat ("forget this in a month"): the extractor
          gives the words, resolve_forget_after turns them into a date, and
          only when the message itself asks to forget something
  mcp     an AI tool passed `expires` to the MCP remember tool; only applies
          to facts that call newly stored
  policy  the user's per-category retention (privacy settings). It never
          overrides a date the user, chat or a tool set, skips pinned
          facts, and gives facts already past their date POLICY_GRACE before
          they go, so a mis-set policy can still be undone.

A correction (MemoryStore.correct_memory) is the same belief reworded and
keeps the expiry. A contradiction is a new belief: it gets its own, and the
old version still goes on its own date.

The chat transcript a fact came from is not touched, as with every other
forget path: deleting a chat is a separate action.
"""

import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

import database
from database import (
    Decision,
    MemoryEmbedding,
    PrivacySettings,
    Resurfacing,
    SemanticFact,
    WeeklyReflection,
    active_facts_clause,
)

SOURCES = {"user", "chat", "mcp", "policy"}
POLICY_GRACE = timedelta(hours=24)
MAX_AHEAD = timedelta(days=365 * 20)
MAX_RETENTION_DAYS = 3650
MAX_RETENTION_RULES = 30
MAX_CATEGORY_LEN = 40
SWEEP_INTERVAL_SECONDS = 15 * 60

FORGET_RUBRIC = (
    "forget_after_hint is the user's own words for when Ember should forget the fact, and ONLY when "
    "they explicitly ask Ember to forget it or stop remembering it after some time ('forget this after a "
    "month', 'only remember this till Friday', 'ek hafte baad bhool jaana' -> 'ek hafte baad'); "
    "otherwise \"\". A fact that merely stops being true goes in valid_until_hint, not here."
)

# The extractor's forget_after_hint is only trusted when the message itself
# asks to forget something: deleting a memory can't be undone, so a model
# that mislabels "the offer is valid until Friday" must not cost a fact.
FORGET_INTENT = re.compile(
    r"(?<!\w)(forget|forgot|delete|erase|wipe|bhool|bhul|mita|bhula)\w*"
    r"|(?<!\w)yaad\s+(mat|na|nahi)\b"
    r"|(?<!\w)(don'?t|do\s+not|stop)\s+(keep(ing)?|remember(ing)?|stor(e|ing))\b"
    r"|(?<!\w)only\s+remember\b"
    r"|(?<!\w)tak\s+(hi\s+)?yaad\b",
    re.IGNORECASE,
)

_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "couple of": 2, "a couple of": 2,
    "few": 3, "a few": 3, "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "chhe": 6, "che": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10,
}
_UNITS = {
    "day": "d", "days": "d", "din": "d", "dino": "d", "dinon": "d",
    "week": "w", "weeks": "w", "hafta": "w", "hafte": "w", "haftey": "w", "hafton": "w", "wk": "w", "wks": "w",
    "month": "m", "months": "m", "mahina": "m", "mahine": "m", "mahino": "m", "mahinon": "m", "mo": "m",
    "year": "y", "years": "y", "saal": "y", "sal": "y", "yr": "y", "yrs": "y",
}


def _add_months(d: datetime, months: int) -> datetime:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return d.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    return d


def parse_span(text: str, now: datetime) -> Optional[datetime]:
    """`now` plus a span in plain words: '30 days', 'in a month', 'after 2 weeks',
    'ek hafte baad', '3 mahine'. None when it isn't one."""
    h = " ".join((text or "").lower().replace("-", " ").split())
    h = re.sub(r"^(in|after|for|within)\s+", "", h)
    h = re.sub(r"\s+(ke baad|baad|me|mein|from now|later)$", "", h)
    m = re.fullmatch(r"(\d{1,4}|[a-z]+(?: of)?|a couple of|a few)\s+([a-z]+)", h) or re.fullmatch(r"()([a-z]+)", h)
    if not m:
        return None
    count_word, unit_word = m.group(1), m.group(2)
    unit = _UNITS.get(unit_word)
    if not unit:
        return None
    if not count_word:
        n = 1  # "a week" said as "week" alone, e.g. "hafte baad"
    elif count_word.isdigit():
        n = int(count_word)
    else:
        n = _NUMBERS.get(count_word)
        if n is None:
            return None
    if n <= 0:
        return None
    try:
        if unit == "d":
            return now + timedelta(days=n)
        if unit == "w":
            return now + timedelta(weeks=n)
        if unit == "m":
            return _add_months(now, n)
        return _add_months(now, 12 * n)
    except OverflowError:
        return None


def _naive_utc(d: datetime) -> datetime:
    if d.tzinfo is not None:
        from datetime import timezone
        d = d.astimezone(timezone.utc).replace(tzinfo=None)
    return d


def parse_expiry(value: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """An expiry from what a person or tool wrote: an ISO date or timestamp
    ('2027-03-31', '2027-03-31T18:30:00+05:30'), a span ('30 days',
    '3 months') or a date in words ('31 March', 'next month'). None when
    unreadable; the caller decides whether the result is acceptable."""
    now = now or datetime.utcnow()
    v = (value or "").strip()
    if not v:
        return None
    try:
        return _naive_utc(datetime.fromisoformat(v.replace("Z", "+00:00")))
    except ValueError:
        pass
    span = parse_span(v, now)
    if span:
        return span
    from agent.memory import resolve_valid_until
    return resolve_valid_until(v, now)


def resolve_forget_after(hint: Optional[str], message: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """The expiry for a fact the extractor tagged with forget_after_hint, or
    None. Needs the message to ask to forget something, and a date that
    resolves cleanly into the future."""
    if not hint or not hint.strip() or not FORGET_INTENT.search(message or ""):
        return None
    now = now or datetime.utcnow()
    when = parse_expiry(hint, now)
    if not when or when <= now or when - now > MAX_AHEAD:
        return None
    return when


def check_future(when: datetime, now: Optional[datetime] = None) -> Optional[str]:
    """Why `when` can't be an expiry, or None if it can."""
    now = now or datetime.utcnow()
    if when <= now:
        return "The expiry must be in the future."
    if when - now > MAX_AHEAD:
        return "The expiry can be at most 20 years away."
    return None


# --- Category retention ---------------------------------------------------

def _category_key(category: Optional[str]) -> str:
    return " ".join((category or "").lower().split())[:MAX_CATEGORY_LEN]


def clean_retention(rules: Any) -> Dict[str, int]:
    """category -> days, with keys normalised and days in 1..MAX_RETENTION_DAYS."""
    out: Dict[str, int] = {}
    if not isinstance(rules, dict):
        return out
    for k, v in rules.items():
        key = _category_key(str(k))
        try:
            days = int(v)
        except (TypeError, ValueError):
            continue
        if key and 1 <= days <= MAX_RETENTION_DAYS and key not in out:
            out[key] = days
        if len(out) >= MAX_RETENTION_RULES:
            break
    return out


def get_retention(db, user_id: str) -> Dict[str, int]:
    row = db.query(PrivacySettings).filter(PrivacySettings.user_id == user_id).first()
    if not row or not row.category_retention:
        return {}
    try:
        return clean_retention(json.loads(row.category_retention))
    except ValueError:
        return {}


def policy_expiry(category: Optional[str], learned_at: Optional[datetime], rules: Dict[str, int],
                  now: datetime) -> Optional[datetime]:
    """When the retention rule for `category` says a fact learned at
    `learned_at` goes, never sooner than POLICY_GRACE from now."""
    days = rules.get(_category_key(category))
    if not days:
        return None
    return max((learned_at or now) + timedelta(days=days), now + POLICY_GRACE)


def _apply_policy(fact: SemanticFact, rules: Dict[str, int], now: datetime) -> Optional[str]:
    """Bring one fact's policy expiry in line with `rules`. Returns "set",
    "cleared" or None. Dates set by the user, chat or a tool are left alone."""
    if fact.expiry_source not in (None, "policy"):
        return None
    target = None if fact.pinned else policy_expiry(fact.category, fact.created_at or fact.timestamp, rules, now)
    if target:
        if fact.expiry_source == "policy" and fact.expires_at and fact.expires_at <= target <= fact.expires_at + POLICY_GRACE:
            return None  # already set; re-saving the same rule doesn't push it back
        fact.expires_at, fact.expiry_source = target, "policy"
        return "set"
    if fact.expiry_source == "policy":
        fact.expires_at, fact.expiry_source = None, None
        return "cleared"
    return None


def refresh_policy(user_id: str, fact_ids: Optional[Iterable[str]] = None,
                   now: Optional[datetime] = None) -> Dict[str, int]:
    """Re-apply the user's retention rules, to some facts or all of them."""
    now = now or datetime.utcnow()
    counts = {"set": 0, "cleared": 0}
    with database.SessionLocal() as db:
        rules = get_retention(db, user_id)
        q = db.query(SemanticFact).filter(SemanticFact.user_id == user_id)
        if fact_ids is not None:
            ids = list(fact_ids)
            if not ids:
                return counts
            q = q.filter(SemanticFact.id.in_(ids))
        for f in q.all():
            result = _apply_policy(f, rules, now)
            if result:
                counts[result] += 1
        db.commit()
    return counts


def retention_preview(user_id: str, category: str, days: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """What a rule would do before it is saved: how many current memories it
    covers, and how many of those are already older than `days` (forgotten
    once POLICY_GRACE runs out)."""
    now = now or datetime.utcnow()
    key = _category_key(category)
    covered = overdue = 0
    with database.SessionLocal() as db:
        for f in db.query(SemanticFact).filter(SemanticFact.user_id == user_id, active_facts_clause()).all():
            if _category_key(f.category) != key or f.pinned or f.expiry_source not in (None, "policy"):
                continue
            covered += 1
            if (f.created_at or f.timestamp or now) + timedelta(days=days) <= now + POLICY_GRACE:
                overdue += 1
    return {"covered": covered, "overdue": overdue, "grace_hours": int(POLICY_GRACE.total_seconds() // 3600)}


# --- Setting and clearing -------------------------------------------------

def _owned_active(db, user_id: str, fact_id: str) -> Optional[SemanticFact]:
    return (
        db.query(SemanticFact)
        .filter(SemanticFact.id == fact_id, SemanticFact.user_id == user_id, active_facts_clause())
        .first()
    )


def describe(f: SemanticFact) -> Dict[str, Any]:
    return {
        "id": f.id,
        "expires_at": f.expires_at.isoformat() if f.expires_at else None,
        "expiry_source": f.expiry_source,
        "no_resurface": bool(f.no_resurface),
    }


def set_expiry(user_id: str, fact_id: str, when: Optional[datetime], source: str = "user",
               now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Give a current fact an expiry, or clear it with `when=None`. None if
    the user has no current fact with that id. Clearing by the user is
    remembered (source stays "user") so a retention rule won't re-add one;
    clearing by anyone else hands the fact back to the policy."""
    assert source in SOURCES
    now = now or datetime.utcnow()
    with database.SessionLocal() as db:
        fact = _owned_active(db, user_id, fact_id)
        if not fact:
            return None
        if when is None:
            fact.expires_at = None
            fact.expiry_source = "user" if source == "user" else None
            if fact.expiry_source is None:
                _apply_policy(fact, get_retention(db, user_id), now)
        else:
            fact.expires_at, fact.expiry_source = when, source
        db.commit()
        return describe(fact)


def set_no_resurface(user_id: str, fact_id: str, value: bool) -> Optional[Dict[str, Any]]:
    with database.SessionLocal() as db:
        fact = _owned_active(db, user_id, fact_id)
        if not fact:
            return None
        fact.no_resurface = bool(value)
        db.commit()
        return describe(fact)


def expiring(user_id: str, days: int = 30, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Current facts that will be forgotten within `days`, soonest first."""
    now = now or datetime.utcnow()
    with database.SessionLocal() as db:
        rows = (
            db.query(SemanticFact)
            .filter(
                SemanticFact.user_id == user_id,
                active_facts_clause(),
                SemanticFact.expires_at.isnot(None),
                SemanticFact.expires_at <= now + timedelta(days=days),
            )
            .order_by(SemanticFact.expires_at.asc())
            .all()
        )
        return [
            {**describe(f), "fact": f.fact, "category": f.category, "entity": f.entity}
            for f in rows
        ]


# --- Forgetting -----------------------------------------------------------

def with_history(db, user_id: str, facts: Iterable[SemanticFact]) -> List[str]:
    """The ids of `facts` plus every older version each one replaced. A walk
    stops at a version that is active again (the "both are true" choice),
    since that is a belief of its own."""
    ids: List[str] = []
    seen = set()
    for f in facts:
        cur: Optional[SemanticFact] = f
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            ids.append(cur.id)
            if not cur.supersedes_id:
                break
            prev = (
                db.query(SemanticFact)
                .filter(SemanticFact.id == cur.supersedes_id, SemanticFact.user_id == user_id)
                .first()
            )
            cur = prev if prev is not None and prev.status == "superseded" else None
    return ids


def forget_facts(db, user_id: str, ids: Iterable[str], summaries: bool = True) -> int:
    """Delete these facts of one user and everything derived from them: their
    embeddings, resurfacing nudges about them, weekly reflections whose week
    they were part of (unless `summaries=False`, for decay, where nobody asked
    to forget), links from decisions and newer versions. The caller commits.
    Returns how many facts were deleted."""
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return 0
    facts = db.query(SemanticFact).filter(SemanticFact.user_id == user_id, SemanticFact.id.in_(ids)).all()
    if not facts:
        return 0
    found = [f.id for f in facts]

    db.query(MemoryEmbedding).filter(
        MemoryEmbedding.user_id == user_id, MemoryEmbedding.memory_id.in_(found)
    ).delete(synchronize_session=False)
    db.query(Resurfacing).filter(
        Resurfacing.user_id == user_id, Resurfacing.memory_id.in_(found)
    ).delete(synchronize_session=False)
    db.query(SemanticFact).filter(
        SemanticFact.user_id == user_id, SemanticFact.supersedes_id.in_(found)
    ).update({SemanticFact.supersedes_id: None}, synchronize_session=False)

    gone = set(found)
    for d in db.query(Decision).filter(Decision.user_id == user_id).all():
        linked = list(d.memory_fact_ids or [])
        if gone.intersection(linked):
            d.memory_fact_ids = [i for i in linked if i not in gone]

    # A reflection covers facts touched between its week_start and when it
    # was written; a fact was touched somewhere between created_at and its
    # latest reinforcement (timestamp). Any overlap, and it may mention it.
    spans = [
        (f.created_at or f.timestamp, f.timestamp or f.created_at)
        for f in facts if (f.created_at or f.timestamp)
    ] if summaries else []
    for r in (db.query(WeeklyReflection).filter(WeeklyReflection.user_id == user_id).all() if spans else []):
        start, end = r.week_start, r.created_at
        if start is None or end is None:
            continue
        if any(lo <= end and hi >= start for lo, hi in spans):
            db.delete(r)

    from agent.entities import forget_links
    forget_links(db, user_id, found)

    db.query(SemanticFact).filter(
        SemanticFact.user_id == user_id, SemanticFact.id.in_(found)
    ).delete(synchronize_session=False)
    return len(found)


def sweep(now: Optional[datetime] = None) -> int:
    """Forget every fact past its expiry, for all users. Run as system."""
    now = now or datetime.utcnow()
    total = 0
    with database.SessionLocal() as db:
        expired = db.query(SemanticFact).filter(
            SemanticFact.expires_at.isnot(None), SemanticFact.expires_at <= now
        ).all()
        by_user: Dict[str, List[SemanticFact]] = {}
        for f in expired:
            by_user.setdefault(f.user_id, []).append(f)
        for user_id, facts in by_user.items():
            total += forget_facts(db, user_id, with_history(db, user_id, facts))
        db.commit()
    return total


async def expiry_background_task():
    """Forget expired memories every SWEEP_INTERVAL_SECONDS."""
    import asyncio
    while True:
        try:
            count = await asyncio.to_thread(sweep)
            if count:
                print(f"[Ember Expiry] Forgot {count} expired memories.")
        except Exception as e:
            print(f"[Ember Expiry] Error: {type(e).__name__}: {str(e)[:200]}")
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
