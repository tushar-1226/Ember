"""
First run: a few questions so Ember isn't a stranger on day one, and the
user's own say over how it talks to them.

A new account has nothing in memory, so every page is empty and the first
chats are generic. The welcome steps ask what to call the user, what they
do, what's on their plate, and how they like replies.

- The name and the reply style are kept as the user wrote them and go into
  every turn's system prompt. The profile the extractor learns is a guess;
  these are instructions, and the user can change them in Settings.
- Work and current focus go through the normal extractor, so they become
  facts and commitments the user can see, correct or delete like any other
  memory, and privacy settings (paused memory, blocked topics) apply to them
  the same way. The extractor needs a model, which can take a minute or
  hang, so it runs in the background: the user moves on at once, and the
  last step shows what was learned as it arrives (GET /onboarding/learned).

Existing users are never sent through it: anyone with a chat or a memory
already counts as onboarded.
"""

import asyncio
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Optional

from database import SessionLocal, User, SemanticFact, ChatSession, OpenLoop

MAX_NAME = 60
MAX_FIELD = 1000
MAX_STYLE = 500

# Extractions still running, by user. Holding the task here also keeps it
# from being garbage-collected mid-run.
_extracting: Dict[str, asyncio.Task] = {}


def is_extracting(user_id: str) -> bool:
    task = _extracting.get(user_id)
    return task is not None and not task.done()


async def wait_for_extraction(user_id: str) -> None:
    task = _extracting.get(user_id)
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)


def session_id_for(user_id: str) -> str:
    """Memories from the welcome steps are filed under this session, so the
    last step can show exactly what was learned from them."""
    return f"onboarding-{user_id}"


def _clip(text: Optional[str], n: int) -> str:
    return (text or "").strip()[:n]


def _one_line(text: Optional[str], n: int) -> str:
    return " ".join((text or "").split())[:n]


def status(user_id: str) -> Dict[str, Any]:
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user:
            # No account row (an old token, a test user): don't route anywhere.
            return {"done": True, "display_name": None, "reply_style": None, "facts": 0}
        facts = (
            db.query(SemanticFact)
            .filter(SemanticFact.user_id == user_id, SemanticFact.status == "active")
            .count()
        )
        has_chats = db.query(ChatSession).filter(ChatSession.user_id == user_id).first() is not None
        return {
            "done": user.onboarded_at is not None or facts > 0 or has_chats,
            "display_name": user.display_name,
            "reply_style": user.reply_style,
            "facts": facts,
        }


def get_profile(user_id: str) -> Dict[str, Optional[str]]:
    with SessionLocal() as db:
        user = db.get(User, user_id)
        return {
            "display_name": user.display_name if user else None,
            "reply_style": user.reply_style if user else None,
        }


def save_profile(
    user_id: str, *, display_name: Optional[str] = None, reply_style: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """None leaves a field as it is; an empty string clears it."""
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user:
            raise LookupError("no such user")
        if display_name is not None:
            user.display_name = _one_line(display_name, MAX_NAME) or None
        if reply_style is not None:
            user.reply_style = _clip(reply_style, MAX_STYLE) or None
        db.commit()
        return {"display_name": user.display_name, "reply_style": user.reply_style}


def mark_done(user_id: str) -> None:
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user and user.onboarded_at is None:
            user.onboarded_at = datetime.utcnow()
            db.commit()


def compose_statement(work: str, focus: str) -> str:
    """The answers as one first-person message, the way the extractor reads chat."""
    parts = []
    if work:
        parts.append(f"About me and my work: {work}")
    if focus:
        parts.append(f"What's on my plate right now: {focus}")
    return "\n".join(parts)


def learned(user_id: str) -> Dict[str, Any]:
    """What the welcome steps added to memory, for the last step to show."""
    sid = session_id_for(user_id)
    with SessionLocal() as db:
        facts = (
            db.query(SemanticFact)
            .filter(SemanticFact.user_id == user_id, SemanticFact.session_id == sid,
                    SemanticFact.status == "active")
            .order_by(SemanticFact.timestamp.asc())
            .all()
        )
        loops = (
            db.query(OpenLoop)
            .filter(OpenLoop.user_id == user_id, OpenLoop.session_id == sid)
            .all()
        )
        return {
            "facts": [{"id": f.id, "fact": f.fact} for f in facts],
            "commitments": [
                {"id": l.id, "description": l.description, "due_hint": l.due_hint} for l in loops
            ],
        }


async def complete(
    user_id: str,
    *,
    display_name: str = "",
    work: str = "",
    focus: str = "",
    reply_style: str = "",
    extract: Optional[Callable[..., Awaitable[None]]] = None,
) -> Dict[str, Any]:
    """Save the answers: name and style as settings, the rest into memory."""
    from agent.memory import MemoryStore
    from agent.privacy import get_settings, mentions

    if extract is None:
        from agent.extractor import extract_memories_background as extract

    name = _one_line(display_name, MAX_NAME)
    work = _clip(work, MAX_FIELD)
    focus = _clip(focus, MAX_FIELD)
    save_profile(user_id, display_name=name, reply_style=reply_style)

    privacy = get_settings(user_id)
    sid = session_id_for(user_id)
    if name and not privacy["memory_paused"] and not mentions(name, privacy["blocked_topics"]):
        MemoryStore.add_semantic(
            f"The user's name is {name}.", "identity", "user",
            user_id=user_id, session_id=sid, durability="stable", entity_type="user",
        )

    statement = compose_statement(work, focus)
    if statement and not is_extracting(user_id):
        # The extractor checks privacy itself and never raises.
        async def _run():
            try:
                # The user is watching the last step fill in: a backup that
                # answers in a second beats a background model that takes 40.
                from agent.models import prefer_backup_for_background
                prefer_backup_for_background()
                await extract(statement, user_id, thread_id=sid)
            except Exception as e:
                print(f"Onboarding extraction failed for {user_id}: {e}")
            finally:
                _extracting.pop(user_id, None)

        _extracting[user_id] = asyncio.get_running_loop().create_task(_run())

    mark_done(user_id)
    return {
        "memory_paused": privacy["memory_paused"],
        "extracting": is_extracting(user_id),
        **learned(user_id),
        **get_profile(user_id),
    }


def prompt_block(user_id: Optional[str]) -> str:
    """The user's own settings, for the system prompt. Empty when there are none."""
    if not user_id:
        return ""
    profile = get_profile(user_id)
    lines = []
    if profile["display_name"]:
        lines.append(
            f"The user's name is {profile['display_name']}. Use it now and then where it fits, not in every reply."
        )
    if profile["reply_style"]:
        lines.append(
            "How the user wants you to reply, in their own words. Follow it unless a request clearly needs "
            "something else; the rules above (such as no emojis) still apply: " + profile["reply_style"]
        )
    if not lines:
        return ""
    return "\n\n--- THE USER'S OWN SETTINGS ---\n" + "\n".join(lines) + "\n--- END SETTINGS ---\n"
