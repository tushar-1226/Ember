"""
Weekly Reflection — the digest that shows off consolidation across a whole
week instead of a single message (see docs/product-plan.md §5, "The Weekly
Reflection synthesizes consolidated patterns across sessions, not single
messages"). Mirrors agent/consolidation.py's `_generate_summary` pattern for
the LLM call, and agent/cleanup.py's while-True/try-except/sleep shape for
the background loop.
"""

from ids import new_id
import os
import uuid
import asyncio
from datetime import datetime, timedelta
from typing import Optional, Dict, Any

from database import SessionLocal, User, SemanticFact, ChatMessage, ChatSession, Decision, OpenLoop, WeeklyReflection, active_facts_clause

REFLECTION_SWEEP_SECONDS = int(os.getenv("REFLECTION_SWEEP_SECONDS", "3600"))
REFLECTION_PERIOD_DAYS = 7


def _serialize(r: "WeeklyReflection") -> Dict[str, Any]:
    return {
        "id": r.id,
        "week_start": r.week_start.isoformat() if r.week_start else None,
        "week_end": r.week_end.isoformat() if r.week_end else None,
        "summary": r.summary,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


async def _summarize_week(facts_text: str, messages_text: str, wellbeing_text: str = "", decisions_text: str = "",
                          done_text: str = "") -> Optional[str]:
    """Synthesize a week's worth of facts + conversation into a short,
    warm reflection. Returns None (not an error string) on failure so the
    caller can skip persisting a broken/empty reflection."""
    try:
        from agent.models import background_llm

        llm = background_llm(temperature=0.4)
        prompt = (
            "You are Ember, a warm, quiet reflection companion. Below are facts you've "
            "learned about the user this week and snippets of what they said. Write a "
            "short reflection (3-5 sentences) noticing patterns across the week — what "
            "they kept circling back to, what seemed to matter, anything worth naming. "
            "Be specific and human, never clinical. Do not invent anything beyond what's "
            "given. Never use emojis.\n\n"
            f"--- FACTS LEARNED THIS WEEK ---\n{facts_text or '(none)'}\n\n"
            f"--- THINGS THEY SAID THIS WEEK ---\n{messages_text or '(none)'}\n"
        )
        if decisions_text:
            prompt += f"\n--- DECISIONS THEY MADE OR LOOKED BACK ON ---\n{decisions_text}\n"
        if done_text:
            prompt += f"\n--- COMMITMENTS THEY FINISHED OR LET GO OF ---\n{done_text}\n"
        if wellbeing_text:
            prompt += (
                "\n--- THEIR DAILY CHECK-INS (mood, energy, stress 1-5; sleep in hours) ---\n"
                f"{wellbeing_text}\n"
                "Mention how the week felt only if it adds something, gently, and never diagnose.\n"
            )
        response = await llm.ainvoke(prompt)
        summary = response.content.strip()
        return summary or None
    except Exception as e:
        print(f"  Weekly reflection summarization failed: {e}")
        return None


async def generate_weekly_reflection(user_id: str) -> Optional[Dict[str, Any]]:
    """Build and persist this user's reflection for the trailing 7 days.
    Returns None (no row written) if there isn't enough material yet."""
    now = datetime.utcnow()
    week_start = now - timedelta(days=REFLECTION_PERIOD_DAYS)

    with SessionLocal() as db:
        facts = (
            db.query(SemanticFact)
            .filter(
                SemanticFact.user_id == user_id,
                SemanticFact.timestamp >= week_start,
                active_facts_clause(),
            )
            .order_by(SemanticFact.timestamp.asc())
            .all()
        )
        session_ids = [
            row[0] for row in db.query(ChatSession.id).filter(ChatSession.user_id == user_id).all()
        ]
        messages = []
        if session_ids:
            messages = (
                db.query(ChatMessage)
                .filter(
                    ChatMessage.session_id.in_(session_ids),
                    ChatMessage.role == "user",
                    ChatMessage.timestamp >= week_start,
                )
                .order_by(ChatMessage.timestamp.asc())
                .limit(50)
                .all()
            )

    from agent.privacy import get_settings
    from agent.wellbeing import reflection_text
    wellbeing_text = (
        reflection_text(user_id, now.date()) if get_settings(user_id)["wellbeing_in_reflection"] else ""
    )
    with SessionLocal() as db:
        decisions = (
            db.query(Decision)
            .filter(
                Decision.user_id == user_id,
                (Decision.created_at >= week_start) | (Decision.reviewed_at >= week_start),
            )
            .all()
        )
        decisions_text = "\n".join(
            f"- {d.title}" + (f" (looked back: {d.outcome_rating}; lesson: {d.lesson})" if d.reviewed_at and d.reviewed_at >= week_start else "")
            for d in decisions
        )

    with SessionLocal() as db:
        closed = (
            db.query(OpenLoop)
            .filter(OpenLoop.user_id == user_id, OpenLoop.status.in_(["done", "dropped"]),
                    OpenLoop.resolved_at >= week_start)
            .order_by(OpenLoop.resolved_at.asc())
            .limit(30)
            .all()
        )
        done_text = "\n".join(f"- {l.description} ({'done' if l.status == 'done' else 'let go'})" for l in closed)

    if not facts and not messages and not wellbeing_text and not decisions_text and not done_text:
        return None

    facts_text = "\n".join(f"- {f.fact}" for f in facts)
    messages_text = "\n".join(f"- {m.content[:200]}" for m in messages)

    summary = await _summarize_week(facts_text, messages_text, wellbeing_text, decisions_text, done_text)
    if not summary:
        return None

    reflection = WeeklyReflection(
        id=new_id(),
        user_id=user_id,
        week_start=week_start,
        week_end=now,
        summary=summary,
        created_at=now,
    )
    with SessionLocal() as db:
        db.add(reflection)
        db.commit()
        return _serialize(reflection)


def get_latest(user_id: str) -> Optional[Dict[str, Any]]:
    with SessionLocal() as db:
        r = (
            db.query(WeeklyReflection)
            .filter(WeeklyReflection.user_id == user_id)
            .order_by(WeeklyReflection.created_at.desc())
            .first()
        )
        return _serialize(r) if r else None


async def weekly_reflection_background_task():
    """Once an hour, generate a fresh reflection for any user whose most
    recent one (if any) is more than a week old."""
    while True:
        try:
            cutoff = datetime.utcnow() - timedelta(days=REFLECTION_PERIOD_DAYS)
            with SessionLocal() as db:
                user_ids = [row[0] for row in db.query(User.id).all()]
                due_user_ids = []
                for user_id in user_ids:
                    latest = (
                        db.query(WeeklyReflection)
                        .filter(WeeklyReflection.user_id == user_id)
                        .order_by(WeeklyReflection.created_at.desc())
                        .first()
                    )
                    if not latest or (latest.created_at and latest.created_at < cutoff):
                        due_user_ids.append(user_id)

            for user_id in due_user_ids:
                try:
                    await generate_weekly_reflection(user_id)
                except Exception as e:
                    print(f"[Ember Reflection] Failed for user {user_id}: {e}")
        except Exception as e:
            print(f"[Ember Reflection] Background sweep error: {e}")

        await asyncio.sleep(REFLECTION_SWEEP_SECONDS)
