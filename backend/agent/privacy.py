"""
Privacy controls: what Ember keeps, where it is processed, and what it must
not learn.

Two controls are enforced by the extractor (agent/extractor.py):
  memory_paused   nothing new is learned from chat while it's on; Ember can
                  still use what it already knows.
  blocked_topics  short phrases Ember must never remember. The extractor is
                  told about them, and anything it returns that still
                  mentions one is dropped before storage, so a model that
                  ignores the instruction can't store it anyway.

Forgetting a topic deletes every fact (current and past versions), workflow
and commitment that mentions it, with their embeddings.
"""

import json
import os
import re
from typing import Any, Dict, Iterable, List
from urllib.parse import urlparse

from database import (
    WeeklyReview,
    CalendarFeed,
    SessionLocal,
    ApiKey,
    Decision,
    MeetingBrief,
    WellbeingCheckin,
    ChatMessage,
    ChatSession,
    MemoryEmbedding,
    OpenLoop,
    PrivacySettings,
    ProceduralWorkflow,
    SemanticFact,
    UploadedFile,
    UserConnection,
)

MAX_TOPICS = 50
MAX_TOPIC_LEN = 60


def clean_topics(topics: Iterable[str]) -> List[str]:
    """Trimmed, de-duplicated (case-insensitively), length-capped topics."""
    seen, out = set(), []
    for t in topics:
        t = " ".join(str(t or "").split())[:MAX_TOPIC_LEN]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:MAX_TOPICS]


def get_settings(user_id: str) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.query(PrivacySettings).filter(PrivacySettings.user_id == user_id).first()
        if not row:
            return {"memory_paused": False, "blocked_topics": [], "wellbeing_in_reflection": True,
                    "category_retention": {}}
        try:
            topics = json.loads(row.blocked_topics or "[]")
        except ValueError:
            topics = []
        from agent.expiry import get_retention
        return {
            "memory_paused": bool(row.memory_paused),
            "blocked_topics": clean_topics(topics),
            "wellbeing_in_reflection": row.wellbeing_in_reflection is not False,
            "category_retention": get_retention(db, user_id),
        }


def save_settings(user_id: str, memory_paused=None, blocked_topics=None, wellbeing_in_reflection=None,
                  category_retention=None) -> Dict[str, Any]:
    """Save whichever settings are given. A change to category_retention is
    applied to existing memories at once (agent/expiry.py refresh_policy)."""
    with SessionLocal() as db:
        row = db.query(PrivacySettings).filter(PrivacySettings.user_id == user_id).first()
        if not row:
            row = PrivacySettings(user_id=user_id, memory_paused=False, blocked_topics="[]")
            db.add(row)
        if memory_paused is not None:
            row.memory_paused = bool(memory_paused)
        if blocked_topics is not None:
            row.blocked_topics = json.dumps(clean_topics(blocked_topics))
        if wellbeing_in_reflection is not None:
            row.wellbeing_in_reflection = bool(wellbeing_in_reflection)
        if category_retention is not None:
            from agent.expiry import clean_retention
            row.category_retention = json.dumps(clean_retention(category_retention))
        db.commit()
    if category_retention is not None:
        from agent.expiry import refresh_policy
        refresh_policy(user_id)
    return get_settings(user_id)


def _pattern(topic: str) -> re.Pattern:
    # Whole words, any spacing, any case: "my ex" matches "My  ex" but not "mexico".
    words = [re.escape(w) for w in topic.split()]
    return re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", re.IGNORECASE)


def mentions(text: str, topics: Iterable[str]) -> bool:
    """Whether `text` mentions any of `topics` as whole words."""
    return any(_pattern(t).search(text or "") for t in topics if t.strip())


def topic_matches(user_id: str, topic: str) -> Dict[str, List[Dict[str, Any]]]:
    """Everything stored for this user that mentions `topic`."""
    topic = " ".join((topic or "").split())
    if not topic:
        return {"facts": [], "workflows": [], "commitments": [], "notes": []}
    pat = _pattern(topic)
    with SessionLocal() as db:
        facts = [
            {"id": f.id, "text": f.fact, "status": f.status or "active"}
            for f in db.query(SemanticFact).filter(SemanticFact.user_id == user_id).all()
            if pat.search(f.fact or "") or pat.search(f.entity or "")
        ]
        workflows = [
            {"id": w.id, "text": w.name}
            for w in db.query(ProceduralWorkflow).filter(ProceduralWorkflow.user_id == user_id).all()
            if pat.search(" ".join([w.name or "", w.description or "", " ".join(w.steps or [])]))
        ]
        commitments = [
            {"id": l.id, "text": l.description, "status": l.status}
            for l in db.query(OpenLoop).filter(OpenLoop.user_id == user_id).all()
            if pat.search(l.description or "")
        ]
        notes = [
            {"id": b.id, "text": f"{b.title}: {b.note}"}
            for b in db.query(MeetingBrief).filter(MeetingBrief.user_id == user_id, MeetingBrief.note.isnot(None)).all()
            if pat.search(b.note or "")
        ]
    return {"facts": facts, "workflows": workflows, "commitments": commitments, "notes": notes}


def forget_topic(user_id: str, topic: str) -> Dict[str, int]:
    """Delete everything `topic_matches` finds, with the facts' and workflows'
    embeddings. Chat transcripts are left alone: deleting a chat is a separate,
    explicit action."""
    found = topic_matches(user_id, topic)
    fact_ids = [f["id"] for f in found["facts"]]
    workflow_ids = [w["id"] for w in found["workflows"]]
    loop_ids = [c["id"] for c in found["commitments"]]
    note_ids = [n["id"] for n in found["notes"]]
    from agent.expiry import forget_facts
    with SessionLocal() as db:
        if workflow_ids:
            db.query(MemoryEmbedding).filter(
                MemoryEmbedding.user_id == user_id, MemoryEmbedding.memory_id.in_(workflow_ids)
            ).delete(synchronize_session=False)
        forget_facts(db, user_id, fact_ids)
        if workflow_ids:
            db.query(ProceduralWorkflow).filter(
                ProceduralWorkflow.user_id == user_id, ProceduralWorkflow.id.in_(workflow_ids)
            ).delete(synchronize_session=False)
        if loop_ids:
            db.query(OpenLoop).filter(OpenLoop.user_id == user_id, OpenLoop.id.in_(loop_ids)).delete(
                synchronize_session=False
            )
        if note_ids:
            db.query(MeetingBrief).filter(MeetingBrief.user_id == user_id, MeetingBrief.id.in_(note_ids)).update(
                {MeetingBrief.note: None, MeetingBrief.noted_at: None}, synchronize_session=False
            )
        db.commit()
    return {"facts": len(fact_ids), "workflows": len(workflow_ids), "commitments": len(loop_ids), "notes": len(note_ids)}


def _host(url: str) -> str:
    return urlparse(url).hostname or url


def _where(url: str) -> str:
    host = _host(url)
    return "on this server" if host in {"localhost", "127.0.0.1", "::1"} else host


def processing() -> List[Dict[str, str]]:
    """Where a message's content goes, described from the live configuration."""
    import embeddings
    from agent.models import BACKGROUND_MODEL_KEY, DEFAULT_MODEL_KEY, get_model

    chat = get_model(DEFAULT_MODEL_KEY)
    background = get_model(BACKGROUND_MODEL_KEY)
    out = [
        {
            "what": "Replies",
            "detail": f"Your message and the memories relevant to it go to {chat['model']} at {_host(chat['base_url'])}.",
        },
        {
            "what": "Learning",
            "detail": (
                f"After each message, {background['model']} at {_host(background['base_url'])} reads it to pick out "
                "facts, commitments and changes."
            ),
        },
    ]
    from agent import whatsapp
    if whatsapp.configured():
        out.append({
            "what": "WhatsApp",
            "detail": (
                "If you link WhatsApp, what you send Ember there, and what it sends back, passes through Meta's "
                "WhatsApp Cloud API. Your number is stored encrypted."
            ),
        })
    from agent.models import background_backups

    backups = background_backups()
    if backups:
        where = ", ".join(f"{b['model']} at {_host(b['base_url'])}" for b in backups)
        out.append({
            "what": "Learning backup",
            "detail": (
                f"If that model fails or takes too long, the same job goes to {where}. "
                "Your answers on the welcome screen go there first, so what Ember learned shows up while you wait."
            ),
        })
    from agent.models import _REGISTRY, model_keys

    fallbacks = [k for k in model_keys(fallback_only=True) if k != DEFAULT_MODEL_KEY]
    if fallbacks:
        where = ", ".join(f"{get_model(k)['model']} at {_host(get_model(k)['base_url'])}" for k in fallbacks)
        out.append({
            "what": "Fallbacks",
            "detail": f"If the chosen model doesn't answer, the same message goes to the next one that does: {where}.",
        })
    for k in model_keys():
        note = _REGISTRY[k].get("data_note")
        if note:
            out.append({
                "what": _REGISTRY[k]["label"],
                "detail": f"Only used when you pick it. {note}",
            })
    if embeddings.EMBED_PROVIDER == "ollama":
        where = _where(embeddings.OLLAMA_URL)
        out.append({
            "what": "Search",
            "detail": f"Memories are turned into search vectors by {embeddings.EMBED_MODEL}, {where}.",
        })
    else:
        out.append({
            "what": "Search",
            "detail": f"Memories are turned into search vectors by {embeddings.EMBED_MODEL} at {_host(embeddings.NIM_BASE_URL)}.",
        })
    out.append({
        "what": "Calendar",
        "detail": (
            "Only calendars you add. Ember fetches them every 30 minutes and keeps each event's title, place and "
            "time, from a week back to two months ahead. The next seven days go to the chat model with your message."
        ),
    })
    out.append({
        "what": "Notifications",
        "detail": (
            "Off until you turn them on for a device. Reminders then travel through that browser's push "
            "service (Google's for Chrome, Mozilla's for Firefox), encrypted so the service can't read them."
        ),
    })
    if os.getenv("SERPER_API_KEY"):
        out.append({
            "what": "Web search",
            "detail": "When web search is on, the search query Ember writes is sent to Serper (Google results).",
        })
    out.append({
        "what": "Wellbeing",
        "detail": "Check-ins never go into chats. If you allow it, a weekly summary of them goes into your weekly reflection.",
    })
    out.append({
        "what": "Storage",
        "detail": "Chats, memories and files are stored in this Ember server's own database.",
    })
    return out


def summary(user_id: str) -> Dict[str, Any]:
    """What is stored for this user, how it is processed, and their settings."""
    with SessionLocal() as db:
        facts = db.query(SemanticFact).filter(SemanticFact.user_id == user_id)
        sessions = db.query(ChatSession.id).filter(ChatSession.user_id == user_id)
        oldest = (
            db.query(SemanticFact.created_at)
            .filter(SemanticFact.user_id == user_id, SemanticFact.created_at.isnot(None))
            .order_by(SemanticFact.created_at.asc())
            .first()
        )
        counts = {
            "facts": facts.filter(SemanticFact.status != "superseded").count(),
            "past_versions": facts.filter(SemanticFact.status == "superseded").count(),
            "people": len({
                (e or "").strip().lower()
                for (e,) in db.query(SemanticFact.entity)
                .filter(SemanticFact.user_id == user_id, SemanticFact.entity_type == "person")
                .all()
            }),
            "workflows": db.query(ProceduralWorkflow).filter(ProceduralWorkflow.user_id == user_id).count(),
            "commitments": db.query(OpenLoop).filter(OpenLoop.user_id == user_id).count(),
            "decisions": db.query(Decision).filter(Decision.user_id == user_id).count(),
            "checkins": db.query(WellbeingCheckin).filter(WellbeingCheckin.user_id == user_id).count(),
            "reviews": db.query(WeeklyReview).filter(WeeklyReview.user_id == user_id).count(),
            "calendars": db.query(CalendarFeed).filter(CalendarFeed.user_id == user_id).count(),
            "meeting_notes": db.query(MeetingBrief).filter(
                MeetingBrief.user_id == user_id, MeetingBrief.note.isnot(None)
            ).count(),
            "chats": sessions.count(),
            "messages": db.query(ChatMessage).filter(ChatMessage.session_id.in_(sessions.subquery().select())).count(),
            "files": db.query(UploadedFile).filter(UploadedFile.user_id == user_id).count(),
            "integrations": db.query(UserConnection).filter(UserConnection.user_id == user_id).count(),
            "api_keys": db.query(ApiKey).filter(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None)).count(),
        }
    return {
        "counts": counts,
        "oldest_memory": oldest[0].isoformat() + "Z" if oldest else None,
        "processing": processing(),
        "settings": get_settings(user_id),
    }
