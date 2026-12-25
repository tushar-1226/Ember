"""
Hourly housekeeping. Ember is a long-term memory, so this deletes very
little on its own:

  kept until the user deletes them
      chats and their messages, projects, learned workflows

  memory decay
      A fact's strength falls from 1.0 by its decay_rate for every day it goes
      unused, where used means Ember retrieved it for an answer or an MCP
      search (last_used_at), the user said it again (timestamp), kept it from
      the Fading list or it was corrected (last_accessed). Below
      FADING_THRESHOLD it shows on the Fading list; only after
      FADING_GRACE_DAYS there with no use is it deleted, with the older
      versions it replaced. Pinned facts and superseded versions (history)
      never decay.

  deleted when what they belong to is gone
      embeddings of deleted facts and workflows; files and document chunks of
      chats that were deleted or never saved (temporary chats)

  short-lived by nature
      resurfacing nudges after RESURFACING_KEEP_DAYS (longer than the repeat
      cooldown that reads them), ambient events after AMBIENT_KEEP_DAYS

Forgetting on a date the user chose is agent/expiry.py.
"""

import asyncio
from datetime import datetime, timedelta

from sqlalchemy import and_, exists, or_

import database
from database import (
    AmbientEvent,
    ChatSession,
    DocumentChunk,
    MemoryEmbedding,
    ProceduralWorkflow,
    Resurfacing,
    SemanticFact,
    UploadedFile,
)
from agent.memory import FADING_THRESHOLD

DEFAULT_DECAY_RATE = 0.05
FADING_GRACE_DAYS = 14
ORPHAN_GRACE = timedelta(days=1)    # a file may be uploaded before its chat is saved
EMBEDDING_ORPHAN_GRACE = timedelta(days=7)
RESURFACING_KEEP_DAYS = 30
AMBIENT_KEEP_DAYS = 7
INTERVAL_SECONDS = 3600


def last_used(f: SemanticFact) -> datetime:
    """The latest sign the fact still matters."""
    stamps = [t for t in (f.last_used_at, f.timestamp, f.created_at, f.last_accessed) if t]
    return max(stamps) if stamps else datetime.utcnow()


def decay_state(f: SemanticFact, now: datetime):
    """(strength, prune) for an unpinned, current fact."""
    rate = f.decay_rate if f.decay_rate and f.decay_rate > 0 else DEFAULT_DECAY_RATE
    idle = max(0.0, (now - last_used(f)).total_seconds() / 86400)
    strength = max(0.0, 1.0 - rate * idle)
    fades_after = (1.0 - FADING_THRESHOLD) / rate
    return round(strength, 4), idle >= fades_after + FADING_GRACE_DAYS


def decay(db, now: datetime):
    """Recompute strength for every current, unpinned fact and delete the ones
    that sat on the Fading list for FADING_GRACE_DAYS unused. Returns
    (updated, pruned)."""
    from agent.expiry import forget_facts, with_history
    facts = (
        db.query(SemanticFact)
        .filter(
            SemanticFact.pinned.isnot(True),
            or_(SemanticFact.status.is_(None), SemanticFact.status == "active"),
        )
        .all()
    )
    updated, doomed = 0, {}
    for f in facts:
        strength, prune = decay_state(f, now)
        if prune:
            doomed.setdefault(f.user_id, []).append(f)
        elif f.strength is None or abs((f.strength or 0) - strength) > 1e-4:
            f.strength = strength
            updated += 1
    pruned = 0
    for user_id, items in doomed.items():
        # Weekly reflections stay: fading from disuse isn't asking to forget.
        pruned += forget_facts(db, user_id, with_history(db, user_id, items), summaries=False)
    return updated, pruned


def remove_orphans(db, now: datetime) -> int:
    """Embeddings, files and chunks whose fact, workflow or chat is gone."""
    n = db.query(MemoryEmbedding).filter(
        MemoryEmbedding.created_at < now - EMBEDDING_ORPHAN_GRACE,
        or_(
            and_(MemoryEmbedding.memory_type == "semantic",
                 ~exists().where(SemanticFact.id == MemoryEmbedding.memory_id)),
            and_(MemoryEmbedding.memory_type == "procedural",
                 ~exists().where(ProceduralWorkflow.id == MemoryEmbedding.memory_id)),
        ),
    ).delete(synchronize_session=False)
    n += db.query(DocumentChunk).filter(
        DocumentChunk.created_at < now - ORPHAN_GRACE,
        ~exists().where(ChatSession.id == DocumentChunk.session_id),
    ).delete(synchronize_session=False)
    n += db.query(UploadedFile).filter(
        UploadedFile.uploaded_at < now - ORPHAN_GRACE,
        ~exists().where(ChatSession.id == UploadedFile.session_id),
    ).delete(synchronize_session=False)
    return n


def run_once(now: datetime = None) -> dict:
    now = now or datetime.utcnow()
    with database.SessionLocal() as db:
        updated, pruned = decay(db, now)
        db.flush()
        orphans = remove_orphans(db, now)
        nudges = db.query(Resurfacing).filter(
            Resurfacing.created_at < now - timedelta(days=RESURFACING_KEEP_DAYS)
        ).delete(synchronize_session=False)
        ambient = db.query(AmbientEvent).filter(
            AmbientEvent.timestamp < now - timedelta(days=AMBIENT_KEEP_DAYS)
        ).delete(synchronize_session=False)
        db.commit()
    return {"decayed": updated, "pruned": pruned, "orphans": orphans, "nudges": nudges, "ambient": ambient}


async def cleanup_background_task():
    while True:
        try:
            r = await asyncio.to_thread(run_once)
            if r["pruned"] or r["orphans"] or r["nudges"] or r["ambient"]:
                print(f"[Ember Cleanup] Forgot {r['pruned']} unused memories; removed {r['orphans']} orphaned "
                      f"records, {r['nudges']} old nudges, {r['ambient']} ambient events.")
        except Exception as e:
            print(f"[Ember Cleanup] Error: {type(e).__name__}: {str(e)[:200]}")
        await asyncio.sleep(INTERVAL_SECONDS)
