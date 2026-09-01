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
    # nv-embedqa-e5-v5 (1024-dim) reached NIM end-of-life 2026-08-25; its
    # replacement (nemotron-3-embed-1b) is 2048-dim. Old vectors are already
    # unusable without the retired model, so drop+recreate rather than try to
    # convert them.
    "ALTER TABLE memory_embeddings DROP COLUMN IF EXISTS embedding;",
    "ALTER TABLE memory_embeddings ADD COLUMN embedding vector(2048);",
    "ALTER TABLE document_chunks DROP COLUMN IF EXISTS embedding;",
    "ALTER TABLE document_chunks ADD COLUMN embedding vector(2048);",
    # "What Ember is noticing" sidebar: trace an extracted fact/workflow back
    # to the thread that produced it, instead of approximating via timestamps.
    "ALTER TABLE semantic_facts ADD COLUMN IF NOT EXISTS session_id VARCHAR;",
    "ALTER TABLE procedural_workflows ADD COLUMN IF NOT EXISTS session_id VARCHAR;",
    "CREATE INDEX IF NOT EXISTS ix_semantic_facts_session_id ON semantic_facts (session_id);",
    "CREATE INDEX IF NOT EXISTS ix_procedural_workflows_session_id ON procedural_workflows (session_id);",
]

with engine.connect() as conn:
    for cmd in commands:
        try:
            conn.execute(text(cmd))
        except Exception as e:
            print(f"Error: {e}")
    conn.commit()

print("Migration completed.")
