import os
import redis
from sqlalchemy import create_engine, event, Column, String, Float, DateTime, JSON, Boolean, Text, Integer, UniqueConstraint
from sqlalchemy.orm import Session, sessionmaker, declarative_base
from sqlalchemy.pool import NullPool
from datetime import datetime
from pgvector.sqlalchemy import Vector

import tenancy
from embeddings import EMBED_DIM

# URLs
POSTGRES_URL = os.environ["POSTGRES_URL"]
REDIS_URL = os.environ["REDIS_URL"]

# SQLAlchemy setup. `engine` is what the app queries through; once init_db has
# set up row-level security, every transaction on it runs as APP_DB_ROLE, a
# role without superuser or BYPASSRLS, so the policies apply to it
# (_set_tenant). Schema changes at startup go through `admin_engine`, as the
# login role.
engine = create_engine(POSTGRES_URL, pool_pre_ping=True)
admin_engine = create_engine(POSTGRES_URL, poolclass=NullPool)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

APP_DB_ROLE = os.getenv("APP_DB_ROLE", "ember_app")
# Tables whose rows belong to one user, guarded by row-level security. Added
# a few at a time, each batch after checking every path that reads or writes
# it runs with a tenant or as system (see tenancy.py).
RLS_TABLES = (
    "semantic_facts", "memory_embeddings", "wellbeing_checkins", "decisions", "meeting_briefs",
    "channel_identities", "channel_link_codes", "entities", "fact_entities", "relations",
)
_rls = {"role": None, "enforced": False, "reason": "not set up yet"}


@event.listens_for(Session, "after_begin")
def _set_tenant(session, transaction, connection):
    """At the start of every transaction: become the app role and tell
    Postgres whose transaction this is (tenancy.py).

    Both are transaction-local (SET LOCAL, set_config(..., true)), so nothing
    a rollback, a pool reset or an earlier user's request did can carry over.
    A session-level SET ROLE on connect is not enough: issued inside the
    connection's first transaction, the pool's rollback-on-return undoes it,
    and every later checkout would run as the login role, which skips RLS."""
    if connection.dialect.name != "postgresql":
        return
    role = _rls["role"]
    sql = "SELECT set_config('ember.user_id', %(u)s, true), set_config('ember.system', %(s)s, true)"
    if role:
        sql = f'SET LOCAL ROLE "{role}"; ' + sql
    connection.exec_driver_sql(
        sql, {"u": tenancy.current_user() or "", "s": "on" if tenancy.is_system() else "off"},
    )


def rls_status() -> dict:
    return {"enforced": _rls["enforced"], "role": _rls["role"], "tables": list(RLS_TABLES), "reason": _rls["reason"]}

# Models
class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    # Google's stable account id ("sub"), once the user signs in with Google.
    google_sub = Column(String, unique=True, index=True, nullable=True)
    # What the user asked to be called, and how they want Ember to reply.
    # Both go into every turn's system prompt (agent/onboarding.py).
    display_name = Column(String, nullable=True)
    reply_style = Column(String, nullable=True)
    # When the user finished or skipped the welcome steps.
    onboarded_at = Column(DateTime, nullable=True)
    # When the password last changed. Sessions issued before it are refused
    # (agent/auth.py), so a reset signs every other device out.
    password_changed_at = Column(DateTime, nullable=True)

class SemanticFact(Base):
    __tablename__ = "semantic_facts"

    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    confidence = Column(Float)
    fact = Column(String)
    category = Column(String)
    entity = Column(String)
    strength = Column(Float, default=1.0)
    last_accessed = Column(DateTime, default=datetime.utcnow)
    decay_rate = Column(Float, default=0.05)
    pinned = Column(Boolean, default=False)
    session_id = Column(String, index=True, nullable=True)  # most recent thread this fact was noticed in
    # `timestamp`/`session_id` above track the *latest* reinforcement — dedup in
    # add_semantic, corrections and garden "keep" all bump them. Provenance needs
    # the moment the fact was first learned, which those overwrite, so it gets
    # its own immutable pair.
    created_at = Column(DateTime, default=datetime.utcnow)
    origin_session_id = Column(String, index=True, nullable=True)
    # --- Belief revision -------------------------------------------------
    # A fact that stops being true is never overwritten or deleted: the new
    # version points back at the old one, and the old one is marked superseded
    # so it drops out of retrieval while staying readable as history.
    #   active     — currently believed
    #   superseded — replaced by the fact whose supersedes_id points here
    status = Column(String, default="active", index=True)
    supersedes_id = Column(String, index=True, nullable=True)
    superseded_at = Column(DateTime, nullable=True)
    # False until the user confirms which version is true (the garden's
    # "this changed" review). Only unacknowledged revisions are surfaced.
    revision_ack = Column(Boolean, default=False)
    # How long the fact is likely to stay true: stable / slow / transient, as
    # labelled by the extractor (agent/memory.py DURABILITY_RUBRIC). Drives
    # recency decay in weighted retrieval. NULL for facts stored before it.
    durability = Column(String, nullable=True)
    # When a transient fact stops being true: resolved from the user's words
    # (valid_until_hint, kept for audit) by agent/memory.py resolve_valid_until.
    valid_until = Column(DateTime, nullable=True)
    valid_until_hint = Column(String, nullable=True)
    # Who or what `entity` is: "user" (the user themself), "person" (someone
    # else, by the name the user uses) or "other". NULL for facts stored
    # before it; /people/scan classifies those once on request.
    entity_type = Column(String, nullable=True, index=True)
    # Set when the fact came from outside Ember's own chat, e.g. "mcp:Cursor"
    # for one an AI tool stored through the MCP server. Origin, so write-once.
    learned_via = Column(String, nullable=True)
    # --- Expiry (agent/expiry.py) ----------------------------------------
    # Unlike valid_until, which only marks a fact as no longer true, expiry
    # deletes it: at expires_at the hourly sweep removes the fact, the older
    # versions it replaced, their embeddings and anything summarised from
    # them. expiry_source says who set it: user, chat, mcp or policy (the
    # user's per-category retention), so a policy change only touches the
    # dates the policy set.
    expires_at = Column(DateTime, nullable=True, index=True)
    expiry_source = Column(String, nullable=True)
    # "Never bring this up on your own": skipped by resurfacing and the daily
    # brief, still used when the user asks about it.
    no_resurface = Column(Boolean, default=False)
    # When Ember last retrieved this fact for an answer or an MCP search.
    # Drives decay (agent/cleanup.py) and nothing else: ranking recency reads
    # last_accessed, which must stay the time it was learned or kept, or a
    # transient fact in use would never leave its validity window.
    last_used_at = Column(DateTime, nullable=True)
    # When the entity pass (agent/entities.py) last read this fact; NULL for
    # facts stored before it, which the backfill picks up.
    graph_at = Column(DateTime, nullable=True)

class Entity(Base):
    """Someone or something the user's memories are about (agent/entities.py):
    a person, place, organisation, project, thing or topic. `key` is the
    normalised name; `aliases` are other keys that mean the same one. The user
    themself is not an entity: a relation whose subject is the user has no
    subject_id."""
    __tablename__ = "entities"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    kind = Column(String, nullable=False, default="thing")
    name = Column(String, nullable=False)
    key = Column(String, nullable=False, index=True)
    aliases = Column(JSON, default=list)
    summary = Column(Text, nullable=True)
    summary_hash = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class FactEntity(Base):
    """A fact mentions an entity. Many to many."""
    __tablename__ = "fact_entities"
    __table_args__ = (UniqueConstraint("fact_id", "entity_id", name="uq_fact_entity"),)
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    fact_id = Column(String, index=True, nullable=False)
    entity_id = Column(String, index=True, nullable=False)


class Relation(Base):
    """(subject)-[predicate]->(object), read from one fact. When it is true
    comes from that fact: a superseded or expired fact's relation no longer
    holds, and its valid_until ends it."""
    __tablename__ = "relations"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    subject_id = Column(String, index=True, nullable=True)   # None: the user
    predicate = Column(String, nullable=False)
    object_id = Column(String, index=True, nullable=True)    # None: the user
    fact_id = Column(String, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ProceduralWorkflow(Base):
    __tablename__ = "procedural_workflows"

    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    confidence = Column(Float)
    name = Column(String)
    description = Column(String)
    steps = Column(JSON)  # List of strings
    enabled = Column(Boolean, default=True)
    session_id = Column(String, index=True, nullable=True)  # most recent thread this workflow was noticed in
    # Immutable origin, mirroring SemanticFact — see the note there.
    created_at = Column(DateTime, default=datetime.utcnow)
    origin_session_id = Column(String, index=True, nullable=True)

class TokenUsage(Base):
    __tablename__ = "token_usage"

    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    model_key = Column(String, index=True)
    tokens_in = Column(Float)
    tokens_out = Column(Float)

class PrivacySettings(Base):
    """What a user has told Ember not to learn. Enforced by the extractor."""
    __tablename__ = "privacy_settings"
    user_id = Column(String, primary_key=True, index=True)
    # While paused, nothing new is learned from chat; retrieval still works.
    memory_paused = Column(Boolean, default=False)
    # Topics never to remember, as a JSON list of short phrases.
    blocked_topics = Column(Text, default="[]")
    # Whether wellbeing check-ins may go into the weekly reflection (the only
    # place a model ever sees them).
    wellbeing_in_reflection = Column(Boolean, default=True)
    # Per-category retention, a JSON object of category -> days, e.g.
    # {"health": 90}: facts in that category expire that long after they were
    # learned (agent/expiry.py apply_retention).
    category_retention = Column(Text, default="{}")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Decision(Base):
    """A decision written down when it was made, to be looked back on later.

    The point is the review: what was expected next to what happened, so the
    user (and Ember) can learn from it instead of rewriting the past.
    """
    __tablename__ = "decisions"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=False)
    title = Column(String)                     # the decision itself
    context = Column(Text, nullable=True)      # the situation and why
    options = Column(Text, nullable=True)      # what else was on the table
    expected = Column(Text, nullable=True)     # what the user expects to happen
    confidence = Column(Integer, nullable=True)  # 0-100, how sure they were
    review_at = Column(DateTime, nullable=True, index=True)
    status = Column(String, default="open", index=True)  # open | reviewed
    outcome = Column(Text, nullable=True)
    outcome_rating = Column(String, nullable=True)  # better | as_expected | worse
    lesson = Column(Text, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    # Facts written to memory from this decision, so deleting it removes them.
    memory_fact_ids = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class WellbeingCheckin(Base):
    """One short check-in per local day. Kept out of chat context: only the
    weekly reflection uses it, and only while the user allows it."""
    __tablename__ = "wellbeing_checkins"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=False)
    day = Column(String, index=True)           # the user's local date, YYYY-MM-DD
    mood = Column(Integer, nullable=True)      # 1-5
    energy = Column(Integer, nullable=True)    # 1-5
    stress = Column(Integer, nullable=True)    # 1-5
    sleep_hours = Column(Float, nullable=True)
    tags = Column(JSON, default=list)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class UserProfile(Base):
    __tablename__ = "user_profile"

    id = Column(String, primary_key=True, index=True)
    preferred_language = Column(String)
    asking_tone = Column(String)
    user_style = Column(String)
    last_updated = Column(DateTime, default=datetime.utcnow)

class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    project_id = Column(String, index=True, nullable=True)
    title = Column(String, default="New Chat")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class Project(Base):
    __tablename__ = "projects"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    title = Column(String)
    description = Column(String, nullable=True)
    instructions = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id = Column(String, primary_key=True, index=True)
    session_id = Column(String, index=True)
    role = Column(String)
    content = Column(String)
    timestamp = Column(DateTime, default=datetime.utcnow)
    used_memory_ids = Column(JSON, nullable=True)
    # "stopped" when the user stopped the reply partway; None for a full reply.
    status = Column(String, nullable=True)

class WeeklyReflection(Base):
    __tablename__ = "weekly_reflections"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    week_start = Column(DateTime)
    week_end = Column(DateTime)
    summary = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

class UploadedFile(Base):
    __tablename__ = "uploaded_files"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    session_id = Column(String, index=True)
    filename = Column(String)
    file_type = Column(String)
    extracted_text = Column(Text)
    uploaded_at = Column(DateTime, default=datetime.utcnow)

class MemoryEmbedding(Base):
    """Vector embeddings for semantic/procedural memories, enabling similarity search."""
    __tablename__ = "memory_embeddings"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    memory_type = Column(String, index=True)  # "semantic" or "procedural"
    memory_id = Column(String, index=True)     # FK to semantic_facts or procedural_workflows
    content = Column(Text)                     # The text that was embedded
    embedding = Column(Vector(EMBED_DIM))      # sized by embeddings.py
    created_at = Column(DateTime, default=datetime.utcnow)

class DocumentChunk(Base):
    """Chunked document segments with vector embeddings for RAG retrieval."""
    __tablename__ = "document_chunks"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    file_id = Column(String, index=True)
    session_id = Column(String, index=True)
    chunk_index = Column(Integer)
    text = Column(Text)
    embedding = Column(Vector(EMBED_DIM))      # sized by embeddings.py
    created_at = Column(DateTime, default=datetime.utcnow)

class Resurfacing(Base):
    """
    A proactively surfaced memory — the "I remembered this…" moment.

    The scoring engine (agent/resurfacing.py) picks the right memory at the right
    time and records it here so the same page load shows a stable nudge, repeats
    are de-duplicated, and the user's reaction can reinforce or release the source
    memory (feeding the strength/decay pipeline).
    """
    __tablename__ = "resurfacing_events"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    memory_id = Column(String, index=True)     # FK to the source memory
    memory_type = Column(String)               # "semantic" | "procedural"
    message = Column(Text)                      # the crafted nudge shown to the user
    provenance = Column(String)                 # human-readable source, e.g. "from our conversation on May 3rd"
    score = Column(Float)                       # engine score at surfacing time
    status = Column(String, default="pending", index=True)  # pending | acted | dismissed | forgotten
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    reacted_at = Column(DateTime, nullable=True)

class OpenLoop(Base):
    """A commitment the user made out loud — "I'll email Sam Friday".

    Distinct from a semantic fact: a fact is something that is true and stays
    true, while a commitment is something that is *pending* and wants closing.
    They decay differently, they surface for opposite reasons (a fact is worth
    resurfacing once it's gone quiet; a commitment is worth raising precisely
    because it hasn't), so they don't share a table or a scorer.
    """
    __tablename__ = "open_loops"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    session_id = Column(String, index=True, nullable=True)  # where it was said
    description = Column(String)
    due_hint = Column(String, nullable=True)   # the user's own words: "Friday", "this week"
    due_at = Column(DateTime, nullable=True)   # resolved from due_hint when unambiguous
    status = Column(String, default="open", index=True)  # open | done | dropped
    stated_at = Column(DateTime, default=datetime.utcnow, index=True)
    resolved_at = Column(DateTime, nullable=True)
    # When we last raised it, so a nudge doesn't repeat every session.
    last_surfaced_at = Column(DateTime, nullable=True)
    # An exact reminder the user asked for (naive UTC), and when it went out.
    remind_at = Column(DateTime, nullable=True, index=True)
    reminded_at = Column(DateTime, nullable=True)


class ReminderSettings(Base):
    """How and when a user is reminded (agent/reminders.py). One row per user,
    made the first time the browser reports its time zone or the user changes
    a setting. Without a time zone there is no morning, so no summary; exact
    reminders still go out."""
    __tablename__ = "reminder_settings"
    user_id = Column(String, primary_key=True)
    enabled = Column(Boolean, default=True)          # master switch
    digest_enabled = Column(Boolean, default=True)   # the morning summary
    digest_hour = Column(Integer, default=9)         # local hour, 0-23
    timezone = Column(String, nullable=True)         # IANA, from the browser
    last_digest_on = Column(String, nullable=True)   # local YYYY-MM-DD of the last summary
    # The weekly review nudge (agent/weekly_review.py): day 0 Monday .. 6 Sunday.
    review_enabled = Column(Boolean, default=True)
    review_day = Column(Integer, default=6)
    review_hour = Column(Integer, default=18)
    last_review_nudge_on = Column(String, nullable=True)  # the reviewed week's Monday
    # Meeting briefs (agent/meeting_brief.py): minutes before a meeting, 0 = off;
    # and whether to ask "how did it go?" afterwards.
    brief_lead_minutes = Column(Integer, default=15)
    followup_enabled = Column(Boolean, default=True)


class WeeklyReview(Base):
    """The user's own weekly review: what went well, what to change, and the
    few things that matter next week. One per user per local week, keyed by
    that week's Monday (YYYY-MM-DD)."""
    __tablename__ = "weekly_reviews"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    week_start = Column(String, index=True, nullable=False)
    went_well = Column(Text, nullable=True)
    to_change = Column(Text, nullable=True)
    # [{"text": ..., "loop_id": ... or None}], at most three
    intentions = Column(JSON, default=list)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Notification(Base):
    """Something Ember told the user: shown in the app, and pushed to their
    devices if they turned that on."""
    __tablename__ = "notifications"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    kind = Column(String)                  # reminder | digest | test
    title = Column(String)
    body = Column(String)
    url = Column(String, nullable=True)    # where a click goes, in the app
    loop_id = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    read_at = Column(DateTime, nullable=True)


class PushSubscription(Base):
    """A browser that agreed to receive Ember's notifications (Web Push).
    The endpoint is the browser vendor's push service; p256dh and auth are the
    browser's keys, which encrypt each message so that service can't read it."""
    __tablename__ = "push_subscriptions"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    endpoint = Column(String, unique=True, nullable=False)
    p256dh = Column(String, nullable=False)
    auth = Column(String, nullable=False)
    label = Column(String, nullable=True)  # "Chrome on Linux", from the browser
    created_at = Column(DateTime, default=datetime.utcnow)
    last_sent_at = Column(DateTime, nullable=True)


class CalendarFeed(Base):
    """A calendar the user subscribed Ember to, by its secret iCal link
    (agent/calendar_feeds.py). The link is a password to the calendar, so it
    is stored encrypted with a key derived from AUTH_SECRET."""
    __tablename__ = "calendar_feeds"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    label = Column(String)
    host = Column(String)                  # shown in place of the link
    url_encrypted = Column(Text, nullable=False)
    enabled = Column(Boolean, default=True)
    last_synced_at = Column(DateTime, nullable=True)
    last_error = Column(String, nullable=True)
    event_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class CalendarEvent(Base):
    """One occurrence of an event from a feed, inside the window Ember keeps
    (a week back, two months ahead). Rebuilt on every sync, so `id` changes;
    `occurrence_key` doesn't, and is what a meeting brief hangs on. Only what
    Ember uses is kept: no descriptions, and of attendees only their names and
    a keyed hash of their email (agent/calendar_feeds.py)."""
    __tablename__ = "calendar_events"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    feed_id = Column(String, index=True, nullable=False)
    title = Column(String)
    location = Column(String, nullable=True)
    # Timed events: naive UTC. All-day events: the local date at 00:00, and
    # all_day set, since a date has no time zone.
    starts_at = Column(DateTime, index=True)
    ends_at = Column(DateTime)
    all_day = Column(Boolean, default=False)
    uid = Column(String, nullable=True)                     # the iCal UID: one per series
    occurrence_key = Column(String, nullable=True, index=True)
    # [{"name": "Rahul Mehta", "email_hash": "..."}], the user themself left out
    attendees = Column(JSON, nullable=True)


class MeetingBrief(Base):
    """What Ember knows about one meeting occurrence (agent/meeting_brief.py):
    the cached summary, whether the brief and the after-meeting question went
    out, and the user's own note afterwards. Keyed by the event's stable
    occurrence_key, since calendar rows are rebuilt on every sync."""
    __tablename__ = "meeting_briefs"
    __table_args__ = (UniqueConstraint("user_id", "occurrence_key", name="uq_meeting_brief_occurrence"),)
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    occurrence_key = Column(String, nullable=False, index=True)
    series_uid = Column(String, nullable=True, index=True)
    title = Column(String)
    starts_at = Column(DateTime)
    ends_at = Column(DateTime)
    summary = Column(Text, nullable=True)
    summary_hash = Column(String, nullable=True)   # of the facts the summary was written from
    notified_at = Column(DateTime, nullable=True)
    followup_sent_at = Column(DateTime, nullable=True)
    note = Column(Text, nullable=True)
    noted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ChannelIdentity(Base):
    """A messaging account linked to an Ember user (agent/whatsapp.py). On
    WhatsApp a person is known by their business-scoped user ID (BSUID) and,
    when Meta shares it, their phone number; each is stored encrypted for
    sending and as a keyed hash for finding the account on an inbound message.
    One per user per channel."""
    __tablename__ = "channel_identities"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    channel = Column(String, nullable=False, default="whatsapp")
    bsuid_hash = Column(String, nullable=True, index=True)
    phone_hash = Column(String, nullable=True, index=True)
    bsuid_encrypted = Column(Text, nullable=True)
    phone_encrypted = Column(Text, nullable=True)
    label = Column(String, nullable=True)            # "+91 ••••• 4471", never the full number
    thread_id = Column(String, nullable=False)       # the chat this channel's messages go to
    reminders_enabled = Column(Boolean, default=True)
    briefs_enabled = Column(Boolean, default=True)
    last_inbound_at = Column(DateTime, nullable=True)  # opens WhatsApp's 24-hour reply window
    created_at = Column(DateTime, default=datetime.utcnow)


class ChannelLinkCode(Base):
    """A one-time code the user sends from WhatsApp to link it. Only its hash is kept."""
    __tablename__ = "channel_link_codes"
    code_hash = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    channel = Column(String, nullable=False, default="whatsapp")
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class CalendarExport(Base):
    """The secret link to the user's own feed of commitments, for their
    calendar app. Only the token's SHA-256 is kept."""
    __tablename__ = "calendar_exports"
    user_id = Column(String, primary_key=True)
    token_hash = Column(String, unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class PasswordReset(Base):
    """A password reset link that was emailed (agent/password_reset.py).
    Only the token's SHA-256 is kept. Single use, short-lived, and a newer
    request retires the older ones."""
    __tablename__ = "password_resets"
    id = Column(String, primary_key=True)
    user_id = Column(String, index=True, nullable=False)
    token_hash = Column(String, unique=True, index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)


class ServerKey(Base):
    """Keys the server makes for itself on first use (the Web Push VAPID pair),
    so they survive restarts without a manual step. An env var wins over a row."""
    __tablename__ = "server_keys"
    name = Column(String, primary_key=True)
    value = Column(Text, nullable=False)


class UserConnection(Base):
    __tablename__ = "user_connections"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    provider = Column(String, index=True)
    access_token = Column(String)
    refresh_token = Column(String)
    status = Column(String, default="connected")
    last_synced = Column(DateTime, default=datetime.utcnow)

class AmbientEvent(Base):
    __tablename__ = "ambient_events"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    provider = Column(String, index=True)
    event_summary = Column(String)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

class FlowerSettings(Base):
    __tablename__ = "flower_settings"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=True)
    allow_notifications = Column(Boolean, default=True)
    morning_window = Column(Boolean, default=True)
    afternoon_window = Column(Boolean, default=False)
    evening_window = Column(Boolean, default=True)
    delivery_method = Column(String, default="desktop")


class ApiKey(Base):
    """A long-lived credential for a headless client (the CLI, the editor
    extension). The browser has cookies and a short-lived Auth.js JWT; a
    terminal has neither, so it gets one of these instead.

    Only the SHA-256 of the key is stored — a leaked database can't be replayed
    against the API. SHA-256 rather than bcrypt because the key is 256 bits of
    machine-generated entropy with nothing to brute-force, and this is checked
    on every single request, where bcrypt's cost is the whole point of bcrypt.
    """
    __tablename__ = "api_keys"
    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, index=True, nullable=False)
    key_hash = Column(String, unique=True, index=True, nullable=False)
    # First few characters of the key, kept so a user can tell their keys apart
    # in a list without the server ever being able to show the key again.
    prefix = Column(String, nullable=False)
    label = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    # NULL: full access, like the browser (the CLI, the editor extension).
    # "mcp" / "mcp_read": only the MCP server, with or without its write tools;
    # the rest of the API refuses them (agent/credentials.py).
    scope = Column(String, nullable=True)


class CliAuthRequest(Base):
    """One in-flight `ember login`.

    The CLI can't receive a browser redirect, so it starts a request here, tells
    the user to approve it in a browser they're already signed into, and polls.
    The device code is the CLI's secret and is stored hashed; the user code is
    the short string the human actually sees and confirms.
    """
    __tablename__ = "cli_auth_requests"
    id = Column(String, primary_key=True, index=True)
    device_code_hash = Column(String, unique=True, index=True, nullable=False)
    user_code = Column(String, unique=True, index=True, nullable=False)
    # pending -> approved -> claimed, or denied, or simply expired.
    status = Column(String, default="pending", nullable=False)
    user_id = Column(String, index=True, nullable=True)
    label = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    last_polled_at = Column(DateTime, nullable=True)


from sqlalchemy import or_ as _or, and_ as _and


def active_as_of_clause(as_of):
    """The "was believed on this date" predicate for SemanticFact queries.

    Because revisions supersede rather than overwrite, the belief set at any
    past moment can be reconstructed: a fact counts if it had been learned by
    then and had not yet been replaced.

    Two honest limits. Facts the user hard-deleted are gone and cannot be
    recovered, so a reconstruction is "what Ember still has a record of
    believing", not a perfect snapshot. And a rolled-back revision (keep_old)
    clears the original's superseded_at, so both versions can appear active for
    the window between the change and the rollback.
    """
    return _and(
        _or(SemanticFact.created_at.is_(None), SemanticFact.created_at <= as_of),
        _or(SemanticFact.superseded_at.is_(None), SemanticFact.superseded_at > as_of),
    )


def active_facts_clause():
    """The "currently believed" predicate for SemanticFact queries.

    Superseded facts stay in the table as history but must never reach
    retrieval, resurfacing, or reflection — asserting a belief the user has
    already corrected is worse than having no memory of it at all. NULL counts
    as active so rows written before this column existed still work.

    A fact past its expiry is not active either: the sweep (agent/expiry.py)
    deletes it within minutes, and nothing may use it in between.
    """
    return _and(
        _or(SemanticFact.status.is_(None), SemanticFact.status == "active"),
        _or(SemanticFact.expires_at.is_(None), SemanticFact.expires_at > datetime.utcnow()),
    )


# Initialize Redis client
redis_client = redis.Redis.from_url(REDIS_URL, decode_responses=True)

from sqlalchemy import text

def init_db():
    with admin_engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(bind=admin_engine)
    _add_new_columns()
    _match_embedding_dim()
    setup_rls()


_POLICY = (
    "current_setting('ember.system', true) = 'on' "
    "OR user_id = current_setting('ember.user_id', true)"
)


def setup_rls(tables=RLS_TABLES, role: str = APP_DB_ROLE) -> dict:
    """Create the app role if it can, grant it the tables, and put the tenant
    policy on `tables`. Idempotent; runs at every start.

    Enforced only when the app's connections can become a role that has
    neither superuser nor BYPASSRLS: Postgres never applies policies to those.
    Otherwise the app still runs, the policies sit unused, and the reason is
    logged and kept in rls_status()."""
    with admin_engine.begin() as conn:
        me = conn.execute(text(
            "SELECT current_user, rolsuper, rolcreaterole FROM pg_roles WHERE rolname = current_user"
        )).first()
        exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
        if not exists and (me.rolsuper or me.rolcreaterole):
            conn.execute(text(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE'))
            exists = True
        if exists:
            bad = conn.execute(text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
            member = conn.execute(text("SELECT pg_has_role(current_user, :r, 'MEMBER')"), {"r": role}).scalar()
            if not member and me.rolsuper:
                member = True  # a superuser can SET ROLE to anyone
            if exists and not bad:
                conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
                conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"'))
                conn.execute(text(f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{role}"'))
                # Tables made later by this login role (LangGraph's, new models)
                conn.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{role}"'))
                conn.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO "{role}"'))
        else:
            bad, member = True, False

        for table in tables:
            conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
            # FORCE: the policy binds the table's owner too, for deployments
            # where the app logs in as the owner rather than switching role.
            conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
            conn.execute(text(f"DROP POLICY IF EXISTS ember_tenant ON {table}"))
            conn.execute(text(f"CREATE POLICY ember_tenant ON {table} USING ({_POLICY}) WITH CHECK ({_POLICY})"))

    if exists and not bad and member:
        _rls.update(role=role, enforced=True, reason="ok")
        print(f"[init_db] row-level security on: {', '.join(tables)} (as role {role})")
    else:
        why = (f"role {role} doesn't exist and {me.current_user} can't create it" if not exists
               else f"role {role} is a superuser or has BYPASSRLS" if bad
               else f"{me.current_user} can't SET ROLE {role}")
        _rls.update(role=None, enforced=False, reason=why)
        print(f"[init_db] WARNING: row-level security NOT enforced: {why}")
    return rls_status()


def _add_new_columns():
    """Columns added after their table existed; create_all() won't add them."""
    with admin_engine.begin() as conn:
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS durability VARCHAR"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS valid_until TIMESTAMP"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS valid_until_hint VARCHAR"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS entity_type VARCHAR"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS learned_via VARCHAR"))
        conn.execute(text("ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS scope VARCHAR"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS expires_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS expiry_source VARCHAR"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS no_resurface BOOLEAN DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS graph_at TIMESTAMP"))
        # The user as a relation's object is NULL; tables made before that allowed it need the change.
        conn.execute(text("ALTER TABLE relations ALTER COLUMN object_id DROP NOT NULL"))
        conn.execute(text("ALTER TABLE calendar_events ADD COLUMN IF NOT EXISTS uid VARCHAR"))
        conn.execute(text("ALTER TABLE calendar_events ADD COLUMN IF NOT EXISTS occurrence_key VARCHAR"))
        conn.execute(text("ALTER TABLE calendar_events ADD COLUMN IF NOT EXISTS attendees JSON"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_calendar_events_occurrence_key ON calendar_events (occurrence_key)"))
        conn.execute(text("ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS brief_lead_minutes INTEGER DEFAULT 15"))
        conn.execute(text("ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS followup_enabled BOOLEAN DEFAULT TRUE"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_semantic_facts_expires_at ON semantic_facts (expires_at)"))
        conn.execute(text("ALTER TABLE privacy_settings ADD COLUMN IF NOT EXISTS category_retention TEXT DEFAULT '{}'"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub VARCHAR"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_google_sub ON users (google_sub)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_semantic_facts_entity_type ON semantic_facts (entity_type)"))
        conn.execute(text("ALTER TABLE privacy_settings ADD COLUMN IF NOT EXISTS wellbeing_in_reflection BOOLEAN DEFAULT TRUE"))
        conn.execute(text("ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS status VARCHAR"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name VARCHAR"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS reply_style VARCHAR"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarded_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE open_loops ADD COLUMN IF NOT EXISTS remind_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE open_loops ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMP"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_open_loops_remind_at ON open_loops (remind_at)"))
        conn.execute(text("ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS review_enabled BOOLEAN DEFAULT TRUE"))
        conn.execute(text("ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS review_day INTEGER DEFAULT 6"))
        conn.execute(text("ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS review_hour INTEGER DEFAULT 18"))
        conn.execute(text("ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS last_review_nudge_on VARCHAR"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_weekly_reviews_user_week ON weekly_reviews (user_id, week_start)"))


# Tables holding a vector column sized by EMBED_DIM.
_VECTOR_TABLES = ("memory_embeddings", "document_chunks")


def _match_embedding_dim():
    """Resize the vector columns when the embedding model's dimension changed.

    create_all() never alters an existing column, so after a model switch the
    old size would make every insert fail. Vectors from another model can't be
    compared with the new model's anyway, so the column is dropped and
    recreated empty; `python reembed.py` rebuilds it from the stored text.
    """
    with admin_engine.begin() as conn:
        for table in _VECTOR_TABLES:
            current = conn.execute(text(
                "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
                "WHERE a.attrelid = to_regclass(:t) AND a.attname = 'embedding' AND NOT a.attisdropped"
            ), {"t": table}).scalar()
            wanted = f"vector({EMBED_DIM})"
            if current == wanted:
                continue
            conn.execute(text(f"ALTER TABLE {table} DROP COLUMN IF EXISTS embedding"))
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN embedding {wanted}"))
            print(f"[init_db] {table}.embedding: {current or 'missing'} -> {wanted}; run `python reembed.py` to rebuild vectors")

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
