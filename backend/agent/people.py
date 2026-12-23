"""
People: the others in the user's life, as Ember has heard about them.

Facts about someone else carry their name as `entity` and entity_type
"person" (the extractor labels new facts; /people/scan labels older ones in
one model call). Everything here is grouped by that name, case-insensitively,
so "Riya" and "riya" are one person; renaming one name onto another merges
them.

Last mentioned is the later of the newest fact about them and the newest
message of the user's that names them; someone not mentioned for
DRIFTING_DAYS is flagged, since the point of the page is to notice people
drifting out of touch before it happens.
"""

import json
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func

from database import SessionLocal, ChatMessage, ChatSession, MemoryEmbedding, OpenLoop, SemanticFact, active_facts_clause

DRIFTING_DAYS = 60
SELF_NAMES = {"", "user", "the user", "me", "i", "myself", "ember", "assistant", "the assistant"}

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_DAY_MONTH = re.compile(_DAY + r"\s+(?:of\s+)?" + _MONTH, re.IGNORECASE)
_MONTH_DAY = re.compile(_MONTH + r"\s+" + _DAY, re.IGNORECASE)
_BIRTHDAY = re.compile(r"\b(birthday|born|bday)\b", re.IGNORECASE)
_RELATION = re.compile(
    r"\b(?:the user's|user's|my|his|her|their)\s+"
    r"(sister|brother|mother|mom|mum|father|dad|wife|husband|partner|girlfriend|boyfriend|fiancee?|son|daughter|"
    r"cousin|aunt|uncle|grandmother|grandma|grandfather|grandpa|friend|best friend|roommate|flatmate|colleague|"
    r"coworker|co-worker|manager|boss|mentor|teammate|neighbour|neighbor|teacher|doctor|therapist|client|cofounder|co-founder)\b",
    re.IGNORECASE,
)


def key_of(name: Optional[str]) -> str:
    return " ".join((name or "").split()).lower()


def is_self(name: Optional[str]) -> bool:
    return key_of(name) in SELF_NAMES


def _utc(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def birthday_from(text: str) -> Optional[tuple]:
    """(month, day) when `text` states a birthday, else None. Month names only:
    "05/03" is ambiguous between countries, and a wrong birthday is worse than none."""
    if not _BIRTHDAY.search(text or ""):
        return None
    for rx, day_first in ((_DAY_MONTH, True), (_MONTH_DAY, False)):
        m = rx.search(text)
        if m:
            day, mon = (m.group(1), m.group(2)) if day_first else (m.group(2), m.group(1))
            month, d = _MONTHS[mon[:3].lower()], int(day)
            try:
                date(2000, month, d)  # a leap year, so 29 Feb is allowed
            except ValueError:
                return None
            return month, d
    return None


def next_occurrence(month: int, day: int, today: date) -> date:
    for year in (today.year, today.year + 1, today.year + 2):
        try:
            d = date(year, month, day)
        except ValueError:  # 29 Feb outside a leap year
            continue
        if d >= today:
            return d
    return today


def relation_from(texts: List[str]) -> Optional[str]:
    for t in texts:
        m = _RELATION.search(t or "")
        if m:
            return m.group(1).lower()
    return None


def _mention_pattern(name: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in name.split()) + r"(?!\w)", re.IGNORECASE)


def _person_facts(db, user_id: str):
    return (
        db.query(SemanticFact)
        .filter(SemanticFact.user_id == user_id, SemanticFact.entity_type == "person", active_facts_clause())
        .all()
    )


def _last_message_mention(db, user_id: str, name: str):
    """The user's newest message naming this person (SQL narrows, the regex confirms)."""
    pat = _mention_pattern(name)
    like = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = (
        db.query(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.session_id)
        .filter(ChatSession.user_id == user_id, ChatMessage.role == "user", ChatMessage.content.ilike(f"%{like}%", escape="\\"))
        .order_by(ChatMessage.timestamp.desc())
        .limit(20)
        .all()
    )
    return [r for r in rows if pat.search(r.content or "")]


def _summarize(key: str, facts: List[SemanticFact], db, user_id: str, now: datetime) -> Dict[str, Any]:
    names = {}
    for f in facts:
        names[f.entity.strip()] = names.get(f.entity.strip(), 0) + 1
    display = max(names, key=lambda n: (names[n], n != n.lower()))
    texts = [f.fact for f in sorted(facts, key=lambda f: f.created_at or f.timestamp or now, reverse=True)]

    bday = None
    for t in texts:
        md = birthday_from(t)
        if md:
            nxt = next_occurrence(md[0], md[1], now.date())
            bday = {"month": md[0], "day": md[1], "next": nxt.isoformat(), "days_until": (nxt - now.date()).days}
            break

    pat = _mention_pattern(display)
    loops = [
        l for l in db.query(OpenLoop).filter(OpenLoop.user_id == user_id, OpenLoop.status == "open").all()
        if pat.search(l.description or "")
    ]
    mentions = _last_message_mention(db, user_id, display)
    fact_time = max((f.timestamp or f.created_at for f in facts if (f.timestamp or f.created_at)), default=None)
    msg_time = mentions[0].timestamp if mentions else None
    last = max((t for t in (fact_time, msg_time) if t), default=None)
    days_since = (now - last).days if last else None
    return {
        "key": key,
        "name": display,
        "relation": relation_from(texts),
        "fact_count": len(facts),
        "facts_preview": texts[:3],
        "birthday": bday,
        "open_commitments": [{"id": l.id, "description": l.description} for l in loops],
        "last_mentioned": _utc(last),
        "days_since_mentioned": days_since,
        "drifting": days_since is not None and days_since >= DRIFTING_DAYS,
    }


def list_people(user_id: str, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    now = now or datetime.utcnow()
    with SessionLocal() as db:
        groups: Dict[str, List[SemanticFact]] = {}
        for f in _person_facts(db, user_id):
            if is_self(f.entity):
                continue
            groups.setdefault(key_of(f.entity), []).append(f)
        people = [_summarize(k, fs, db, user_id, now) for k, fs in groups.items()]
    people.sort(key=lambda p: p["last_mentioned"] or "", reverse=True)
    return people


def person_detail(user_id: str, key: str, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    now = now or datetime.utcnow()
    key = key_of(key)
    with SessionLocal() as db:
        facts = [f for f in _person_facts(db, user_id) if key_of(f.entity) == key]
        if not facts:
            return None
        out = _summarize(key, facts, db, user_id, now)
        out["facts"] = [
            {
                "id": f.id,
                "fact": f.fact,
                "category": f.category,
                "learned": _utc(f.created_at or f.timestamp),
                "session_id": f.session_id,
                "pinned": bool(f.pinned),
            }
            for f in sorted(facts, key=lambda f: f.created_at or f.timestamp or now, reverse=True)
        ]
        pat = _mention_pattern(out["name"])
        snippets = []
        for m in _last_message_mention(db, user_id, out["name"])[:5]:
            hit = pat.search(m.content)
            start = max(0, hit.start() - 80)
            end = min(len(m.content), hit.end() + 80)
            snippets.append({
                "session_id": m.session_id,
                "timestamp": _utc(m.timestamp),
                "text": ("…" if start else "") + m.content[start:end] + ("…" if end < len(m.content) else ""),
            })
        out["mentions"] = snippets
        return out


def rename(user_id: str, key: str, new_name: str) -> int:
    """Rename a person on every fact about them; renaming onto an existing
    name merges the two. Returns the number of facts changed."""
    new_name = " ".join((new_name or "").split())
    if not new_name or is_self(new_name):
        return 0
    key = key_of(key)
    with SessionLocal() as db:
        facts = [
            f for f in db.query(SemanticFact).filter(
                SemanticFact.user_id == user_id, SemanticFact.entity_type == "person"
            ).all()
            if key_of(f.entity) == key
        ]
        for f in facts:
            f.entity = new_name
        db.commit()
        return len(facts)


def forget(user_id: str, key: str) -> int:
    """Delete every fact about this person (current and past versions) and
    their embeddings. Returns how many facts were deleted."""
    key = key_of(key)
    with SessionLocal() as db:
        ids = [
            f.id for f in db.query(SemanticFact).filter(
                SemanticFact.user_id == user_id, SemanticFact.entity_type == "person"
            ).all()
            if key_of(f.entity) == key
        ]
        if ids:
            db.query(MemoryEmbedding).filter(
                MemoryEmbedding.user_id == user_id, MemoryEmbedding.memory_id.in_(ids)
            ).delete(synchronize_session=False)
            db.query(SemanticFact).filter(SemanticFact.user_id == user_id, SemanticFact.id.in_(ids)).delete(
                synchronize_session=False
            )
            db.commit()
        return len(ids)


def upcoming_birthdays(user_id: str, now: Optional[datetime] = None, days: int = 7) -> List[Dict[str, Any]]:
    """Birthdays in the next `days` days, soonest first (for the daily brief)."""
    now = now or datetime.utcnow()
    out = []
    for p in list_people(user_id, now):
        b = p["birthday"]
        if b and b["days_until"] <= days:
            out.append({"key": p["key"], "name": p["name"], "date": b["next"], "days_until": b["days_until"]})
    return sorted(out, key=lambda b: b["days_until"])


# --- Classifying entities stored before entity_type existed ----------------

_CLASSIFY_SYSTEM = (
    "You sort the subjects of a person's memories. For each numbered name, with an example of what was "
    "remembered about it, decide whether it is: the user themself (\"user\"), another specific person the "
    "user knows, named the way the user refers to them, like 'Riya' or 'Mom' (\"person\"), or anything "
    "else, like a place, project, pet, company or tool (\"other\"). "
    'Output ONLY a JSON object, no markdown: {"labels": {"<number>": "user|person|other"}}'
)


def unclassified(user_id: str) -> List[Dict[str, str]]:
    """Distinct entities on facts with no entity_type yet, with an example fact each."""
    with SessionLocal() as db:
        rows = (
            db.query(SemanticFact.entity, func.min(SemanticFact.fact))
            .filter(SemanticFact.user_id == user_id, SemanticFact.entity_type.is_(None))
            .group_by(SemanticFact.entity)
            .all()
        )
    return [{"name": (e or "").strip(), "example": ex or ""} for e, ex in rows]


def _set_type(db, user_id: str, name: str, kind: str) -> int:
    rows = db.query(SemanticFact).filter(
        SemanticFact.user_id == user_id, SemanticFact.entity_type.is_(None)
    ).all()
    n = 0
    for f in rows:
        if key_of(f.entity) == key_of(name):
            f.entity_type = kind
            n += 1
    return n


async def classify_unclassified(user_id: str, limit: int = 150) -> Dict[str, int]:
    """Label older facts' entities with one model call. Names that are
    obviously the user are labelled without asking."""
    todo = unclassified(user_id)
    counts = {"user": 0, "person": 0, "other": 0}
    with SessionLocal() as db:
        for item in todo:
            if is_self(item["name"]):
                counts["user"] += _set_type(db, user_id, item["name"], "user")
        db.commit()
    ask = [i for i in todo if not is_self(i["name"])][:limit]
    if not ask:
        return counts

    from langchain_core.messages import HumanMessage, SystemMessage
    from agent.models import background_llm

    listing = "\n".join(f'{n + 1}. {i["name"]} (e.g. "{i["example"][:140]}")' for n, i in enumerate(ask))
    resp = await background_llm(temperature=0.0).ainvoke(
        [SystemMessage(content=_CLASSIFY_SYSTEM), HumanMessage(content=listing)]
    )
    raw = (resp.content or "").strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    labels = json.loads(raw).get("labels", {})
    with SessionLocal() as db:
        for n, item in enumerate(ask, 1):
            kind = str(labels.get(str(n), "")).lower()
            if kind in counts:
                counts[kind] += _set_type(db, user_id, item["name"], kind)
        db.commit()
    return counts
