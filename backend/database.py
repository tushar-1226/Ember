import os
import redis
from sqlalchemy import create_engine, Column, String, Float, DateTime, JSON, Boolean, Text, Integer
from sqlalchemy.orm import sessionmaker, declarative_base
from datetime import datetime
from pgvector.sqlalchemy import Vector

# URLs
POSTGRES_URL = os.environ["POSTGRES_URL"]
REDIS_URL = os.environ["REDIS_URL"]

# SQLAlchemy setup
engine = create_engine(POSTGRES_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# Models
class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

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
    embedding = Column(Vector(2048))           # nvidia/nemotron-3-embed-1b dimension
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
    embedding = Column(Vector(2048))           # nvidia/nemotron-3-embed-1b dimension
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

from sqlalchemy import or_ as _or


def active_facts_clause():
    """The "currently believed" predicate for SemanticFact queries.

    Superseded facts stay in the table as history but must never reach
    retrieval, resurfacing, or reflection — asserting a belief the user has
    already corrected is worse than having no memory of it at all. NULL counts
    as active so rows written before this column existed still work.
    """
    return _or(SemanticFact.status.is_(None), SemanticFact.status == "active")


# Initialize Redis client
redis_client = redis.Redis.from_url(REDIS_URL, decode_responses=True)

from sqlalchemy import text

def init_db():
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
