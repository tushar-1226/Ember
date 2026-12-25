# Ember Backend

The backend of the Ember AI conversational agent, built with **FastAPI** and **LangGraph**. It features a supervisor agent architecture, persistent memory with time-decay mechanisms, and project-scoped sessions.

## Key Features

- **Supervisor Agent Architecture**: Utilizes LangGraph to structure the agent into a supervisor that orchestrates specialized AI models and tasks (`graph.py`, `flower.py`).
- **Memory Management**: Features time-decay and resurfacing mechanisms to ensure the agent remembers relevant context without getting overwhelmed by stale data (`cleanup.py`, `resurfacing.py`).
- **Project-Scoped Sessions**: Database models designed to support project-centric workspaces, keeping memory and context isolated per project.
- **Persistent Storage**: Utilizes PostgreSQL with `pgvector` for long-term semantic and episodic memory, and Redis for a short-term "sensory buffer".
- **Multi-Model Routing**: Powered by NVIDIA NIM and OpenAI-compatible endpoints to dynamically route tasks to the best model (e.g., DeepSeek, Mistral, FLUX).
- **Document Intelligence (RAG)**: Built-in support for parsing and embedding PDFs, CSVs, and Excel files.

## Installation & Setup

1. Copy the example environment file and fill in your API keys:
   ```bash
   cp .env.example .env
   ```
2. From the repository root, start the stack:
   ```bash
   nix develop
   ```

This starts PostgreSQL (with pgvector), Redis, the FastAPI server on `http://127.0.0.1:8080` and the frontend. The Python virtualenv is created and kept in sync with `requirements.txt` automatically. Use `emberctl logs backend` to follow the server log and `emberctl restart backend` to restart it. See the [root README](../README.md#running-ember-with-nix) for details.

## Tenancy and row-level security

A tenant is one user. Tables of a user's own data carry a `user_id`, and the ones listed in `database.RLS_TABLES` are also guarded by Postgres row-level security: each transaction runs as the role `APP_DB_ROLE` (default `ember_app`, with no superuser and no BYPASSRLS) and with the signed-in user's id. A query then sees and changes only that user's rows, even if it forgets its `user_id` filter. Background loops and operator scripts run as "system" and see every user (`tenancy.py`).

At startup `init_db` creates the role when the login role is allowed to, and sets up the grants and policies. In production, either let the login role create it, or create it yourself (`CREATE ROLE ember_app NOLOGIN NOSUPERUSER NOBYPASSRLS`) and grant it to the login role. If the role can't be used, the app still runs, but the log says `row-level security NOT enforced` and why. `python test_rls.py` checks the policies against a throwaway database.

New row ids are UUIDv7 (`ids.py`). Ids made earlier keep their old format.

## Memory expiry

A memory can be given a date on which Ember forgets it (`agent/expiry.py`). On that date it is deleted for good, along with:
- the older versions it replaced;
- its embedding;
- resurfacing nudges about it;
- weekly reflections that could have summarised it.

The chat it came from is kept. There are four ways a date gets set:
- by the user on the Memory page;
- in chat ("forget this in a month"), but only when the message itself asks to forget;
- by an AI tool through the MCP `remember` tool's `expires` argument, on what that call stored;
- by a per-category rule in Privacy (`category_retention`). A rule skips pinned memories and dates the user set or cleared. Memories already past a new rule's limit get 24 hours before they go.

A sweep runs every 15 minutes. Expired facts are excluded from every read right away, so nothing uses them while they wait for it.

`no_resurface` keeps a memory out of resurfacing and the daily brief. Ember still uses it in answers.

`python test_expiry.py` checks all of the above on SQLite.

## What Ember deletes on its own

Very little. Here is what the hourly cleanup (`agent/cleanup.py`) does:
- **Kept until the user deletes them:** chats, projects and workflows.
- **Unused facts fade.** A fact loses strength for every day it goes unused. It counts as used when an answer or an MCP search retrieves it, when the user says it again, or when the user keeps it from the Fading list.
- **A faded fact goes after 14 days on the Fading list.** It is deleted only after it has been on that list for 14 days with no use, together with the older versions it replaced. Pinned facts never decay, and neither do past versions.
- **Orphans are removed:** embeddings, files and document chunks whose owner is gone.
- **Short-lived records are removed:** resurfacing nudges after 30 days, ambient events after 7.

`python test_cleanup.py` checks this.

## Project Structure
- `agent/`: Contains the LangGraph implementation, including the supervisor architecture and memory lifecycle scripts (decay/resurfacing).
- `database.py`: PostgreSQL and Redis connection setup and schema models.
- `main.py`: The FastAPI application entry point, routing, and API definitions.
