import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
url = os.getenv("POSTGRES_URL")
engine = create_engine(url)

commands = [
    "ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS project_id VARCHAR;",
    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    # Tenancy: every table that can return user-specific data needs a user_id
    # column so routes can filter by owner instead of returning everyone's data.
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE procedural_workflows ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE token_usage ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE memory_embeddings ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE resurfacing_events ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE user_connections ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE ambient_events ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "ALTER TABLE flower_settings ADD COLUMN IF NOT EXISTS user_id VARCHAR;",
    "CREATE INDEX IF NOT EXISTS ix_semantic_facts_user_id ON semantic_facts (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_procedural_workflows_user_id ON procedural_workflows (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_token_usage_user_id ON token_usage (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_uploaded_files_user_id ON uploaded_files (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_memory_embeddings_user_id ON memory_embeddings (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_document_chunks_user_id ON document_chunks (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_resurfacing_events_user_id ON resurfacing_events (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_user_connections_user_id ON user_connections (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_ambient_events_user_id ON ambient_events (user_id);",
    "CREATE INDEX IF NOT EXISTS ix_flower_settings_user_id ON flower_settings (user_id);",
    # Garden pin/edit/forget controls: protects a memory from the decay sweep.
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS pinned BOOLEAN DEFAULT FALSE;",
    # Provenance chips: which memories were used to answer a given chat message.
    "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS used_memory_ids JSON;",
    # The embedding columns' size follows the embedding model: database.init_db()
    # resizes them when EMBED_DIM changes, and reembed.py rebuilds the vectors.
    # (A fixed drop+add here used to wipe every vector on each run.)
    # "What Ember is noticing" sidebar: trace an extracted fact/workflow back
    # to the thread that produced it, instead of approximating via timestamps.
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS session_id VARCHAR;",
    "ALTER TABLE procedural_workflows ADD COLUMN IF NOT EXISTS session_id VARCHAR;",
    "CREATE INDEX IF NOT EXISTS ix_semantic_facts_session_id ON semantic_facts (session_id);",
    "CREATE INDEX IF NOT EXISTS ix_procedural_workflows_session_id ON procedural_workflows (session_id);",
    # Provenance click-through ("why do you know this?") needs the moment a
    # memory was FIRST learned. `timestamp`/`session_id` can't serve that: they
    # are bumped every time the fact is re-derived, corrected, or kept. Backfill
    # from the existing values — the best approximation available for old rows.
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS created_at TIMESTAMP;",
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS origin_session_id VARCHAR;",
    "UPDATE semantic_facts SET created_at = timestamp WHERE created_at IS NULL;",
    "UPDATE semantic_facts SET origin_session_id = session_id WHERE origin_session_id IS NULL;",
    "ALTER TABLE procedural_workflows ADD COLUMN IF NOT EXISTS created_at TIMESTAMP;",
    "ALTER TABLE procedural_workflows ADD COLUMN IF NOT EXISTS origin_session_id VARCHAR;",
    "UPDATE procedural_workflows SET created_at = timestamp WHERE created_at IS NULL;",
    "UPDATE procedural_workflows SET origin_session_id = session_id WHERE origin_session_id IS NULL;",
    "CREATE INDEX IF NOT EXISTS ix_semantic_facts_origin_session_id ON semantic_facts (origin_session_id);",
    "CREATE INDEX IF NOT EXISTS ix_procedural_workflows_origin_session_id ON procedural_workflows (origin_session_id);",
    # Belief revision: a changed fact supersedes the old one instead of
    # overwriting it, so the user keeps a timeline of what they believed when.
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS status VARCHAR DEFAULT 'active';",
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS supersedes_id VARCHAR;",
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS superseded_at TIMESTAMP;",
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS revision_ack BOOLEAN DEFAULT FALSE;",
    "UPDATE semantic_facts SET status = 'active' WHERE status IS NULL;",
    "UPDATE semantic_facts SET revision_ack = FALSE WHERE revision_ack IS NULL;",
    "CREATE INDEX IF NOT EXISTS ix_semantic_facts_status ON semantic_facts (status);",
    "CREATE INDEX IF NOT EXISTS ix_semantic_facts_supersedes_id ON semantic_facts (supersedes_id);",
    # Durability label for recency decay (also added by database.init_db()).
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS durability VARCHAR;",
    # Validity window for transient facts (also added by database.init_db()).
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS valid_until TIMESTAMP;",
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS valid_until_hint VARCHAR;",
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS entity_type VARCHAR;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub VARCHAR;",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_google_sub ON users (google_sub);",
    # A reply the user stopped partway (also added by database.init_db()).
    "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS status VARCHAR;",
    # Name, reply style and welcome-steps flag (also added by database.init_db()).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name VARCHAR;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS reply_style VARCHAR;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarded_at TIMESTAMP;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMP;",
    "ALTER TABLE open_loops ADD COLUMN IF NOT EXISTS remind_at TIMESTAMP;",
    "ALTER TABLE open_loops ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMP;",
    "CREATE INDEX IF NOT EXISTS ix_open_loops_remind_at ON open_loops (remind_at);",
    # Weekly review nudge and one review per user per week (also in database.init_db()).
    "ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS review_enabled BOOLEAN DEFAULT TRUE;",
    "ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS review_day INTEGER DEFAULT 6;",
    "ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS review_hour INTEGER DEFAULT 18;",
    "ALTER TABLE reminder_settings ADD COLUMN IF NOT EXISTS last_review_nudge_on VARCHAR;",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_weekly_reviews_user_week ON weekly_reviews (user_id, week_start);",
]

with engine.connect() as conn:
    for cmd in commands:
        try:
            conn.execute(text(cmd))
        except Exception as e:
            print(f"Error: {e}")
    conn.commit()

print("Migration completed.")
