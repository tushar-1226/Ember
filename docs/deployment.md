# Deploying Ember

This page explains what Ember is made of, how each part is configured, and what any hosting setup has to provide. It doesn't prescribe one AWS design. Section 9 describes two that fit, and section 11 lists the decisions that are still open.

Ember has not been deployed to production yet. Today it runs on one development machine. There are no Dockerfiles or infrastructure files in the repo; those still need to be written.

---

## 1. What Ember is

Ember is a personal memory assistant. A user chats with it on the web, from a terminal or VS Code, from other AI tools over MCP, or on WhatsApp. Ember picks out facts, commitments and decisions, stores them per user in Postgres with vector embeddings, and uses them in later answers. It also sends reminders, a morning summary, meeting briefs and a weekly review. Those come from background loops running inside the backend process.

```mermaid
flowchart LR
  B[Browser] -->|HTTPS| FE[Next.js frontend :3000]
  B -->|HTTPS, SSE| BE
  FE -->|server-side: login, Google sign-in| BE[FastAPI backend :8080]
  CLI[ember CLI / VS Code] -->|WebSocket /agent/ws| BE
  AI[Other AI tools] -->|HTTPS /mcp| BE
  META[Meta WhatsApp Cloud API] -->|webhook /webhooks/whatsapp| BE
  CAL[Calendar apps] -->|GET /calendar/feed/*.ics| BE
  BE --> PG[(Postgres 16 + pgvector)]
  BE --> RD[(Redis)]
  BE --> OL[Ollama: embeddings]
  BE -->|HTTPS out| EXT[LLM APIs, SMTP, Web Push, Meta Graph API, iCal URLs, Serper]
```

---

## 2. Components

| Component | What it is | Runs as | Notes |
|---|---|---|---|
| Frontend | Next.js 16 (App Router), next-auth 5 beta | `pnpm build` then `pnpm start` (Node 22 or 24, pnpm 10 or 11), port 3000 | Mostly a client app. Its server side handles sign-in and Google OAuth. |
| Backend | FastAPI + LangGraph, Python 3.12 | `uvicorn main:app --host 0.0.0.0 --port 8080` from `backend/` | Long-running. Holds background loops, SSE streams and WebSockets. |
| Database | PostgreSQL 16 with the `pgvector` extension | Managed or self-hosted | Holds all user data, the vectors, and LangGraph's conversation checkpoints. |
| Cache | Redis 6 or newer | Managed or self-hosted | Used for rate limits, short-term chat buffers and WhatsApp message de-duplication. Losing it loses nothing permanent. |
| Embeddings | Ollama serving `qwen3-embedding:0.6b` (1024 dimensions) | A container next to the backend | CPU is fine for this model at low volume. See section 7 for alternatives. |
| LLMs | Hosted APIs: NVIDIA NIM, Groq, Gemini and others | External | Nothing to host. These only need API keys. |

---

## 3. Constraints any setup must respect

These decide most of the architecture. Please read them before choosing services.

1. **Exactly one backend instance.** The backend runs background loops in-process:
   - reminders and meeting briefs every 30 seconds;
   - memory expiry every 15 minutes;
   - cleanup, resurfacing and the weekly reflection hourly;
   - calendar sync every 30 minutes.

   It also keeps per-process state:
   - the CLI tool bridge over WebSocket;
   - per-user locks for WhatsApp;
   - a model-health cache.

   Sending reminders is safe with two copies, because each send is claimed in the database first. Other jobs could run twice. Run one container with one uvicorn worker, and scale it up, not out. Splitting the loops into a separate worker is possible later, but it isn't done.

2. **Not serverless.** Lambda, Vercel functions and Cloudflare Workers won't work: the loops need a process that stays up, and chat answers stream for up to about two minutes. The backend needs a container or VM that runs all the time (ECS or Fargate, EC2, App Runner with min=max=1 and no scale-to-zero, and so on).

3. **Long-lived connections.**
   - `POST /chat/stream` is Server-Sent Events. A reply can take up to `LLM_TIMEOUT` (120 s) and may pause for up to `LLM_SILENCE_TIMEOUT` (30 s) between chunks.
   - `/agent/ws` is a WebSocket that can stay open for hours.
   - Any load balancer or proxy needs an idle timeout of at least 300 s and must not buffer responses. The ALB default of 60 s is too short.

4. **The schema is created at startup.** There is no Alembic. On every start `init_db()` does all of the following:
   - runs `CREATE EXTENSION IF NOT EXISTS vector`;
   - creates missing tables and adds new columns (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`);
   - resizes vector columns if the embedding size changed;
   - sets up row-level security.

   LangGraph also creates its checkpoint tables at startup. So the backend's database login needs DDL rights on its database (it should own it). A deploy that adds columns just needs a restart.

5. **Row-level security.** Each transaction switches to a non-superuser role (`APP_DB_ROLE`, default `ember_app`) with `SET LOCAL ROLE`. Postgres policies then hide other users' rows on the most sensitive tables. On a managed database the login user is not a real superuser, so one manual `GRANT` may be needed (section 6). If row-level security can't be enabled, the app still runs, but logs `row-level security NOT enforced`. **Treat that log line as a failed deploy.**

6. **`AUTH_SECRET` is shared, and it is also an encryption key.**
   - The frontend and backend must have the same value: the backend signs and verifies the session JWTs (HS256).
   - Keys derived from the same secret encrypt stored calendar iCal links and WhatsApp numbers.
   - So rotating it logs everyone out, and users have to re-add calendar feeds and re-link WhatsApp.
   - Generate it with `openssl rand -base64 48` and keep it in a secrets manager.

7. **`NEXT_PUBLIC_API_URL` is fixed at build time.** Next.js bakes it into the client bundle. Build the frontend once per environment, with the backend's public URL set.

8. **Ember Code runs shell commands on the server.** The web version of Ember Code gives the model a per-chat workspace under `EMBER_WORKSPACE_ROOT` and a `run_command` tool. Those commands run inside the backend container. A public deployment needs this isolated (its own sandbox container per session) or turned off on the web. **This must be decided before opening sign-ups to strangers.** The CLI and VS Code versions run tools on the user's own machine, so they are not affected.

9. **Disk.** Uploaded files and their chunks live in Postgres. The only local disk use is the Ember Code workspaces. Mount a volume there, or accept losing them on redeploy.

---

## 4. Backend configuration

The backend reads environment variables (and `backend/.env` if present; real environment variables take precedence). Defaults are in brackets.

### Required

| Variable | Example | Purpose |
|---|---|---|
| `POSTGRES_URL` | `postgresql://ember:PASS@db.example:5432/ember?sslmode=require` | One plain `postgresql://` URL, used both by SQLAlchemy (psycopg2) and by LangGraph's psycopg3 pool. |
| `REDIS_URL` | `rediss://:PASS@cache.example:6379/0` | Use `rediss://` for TLS (ElastiCache with in-transit encryption). |
| `AUTH_SECRET` | 48+ random bytes, base64 | Must match the frontend. See constraint 6. |
| `ALLOWED_ORIGINS` | `https://app.example.com` | CORS. A comma-separated list of the frontend's origins. [`http://localhost:3000,http://localhost:3001`] |
| `PUBLIC_API_URL` | `https://api.example.com` | The backend's public URL. Used in calendar feed links, MCP setup snippets and similar. |
| `FRONTEND_URL` | `https://app.example.com` | Used in password-reset links and in links inside WhatsApp messages. |
| `BACKEND_URL` | `https://api.example.com` | Used only for the Spotify OAuth callback. Same value as `PUBLIC_API_URL`. |

### Models (at least one provider key)

Chat and background models are defined in `backend/agent/models.py`. Each model reads its key from the variable named in its `env_key`.

| Variable | Purpose |
|---|---|
| `DEFAULT_MODEL_KEY` [`inkling`] | The model for chat replies and WhatsApp. |
| `BACKGROUND_MODEL_KEY` [`inkling`] | The model that extracts memories after every message. |
| `BACKGROUND_BACKUPS` [`groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-20b`] | Fallbacks when the background model is slow or down. |
| `INKLING_API_KEY`, `NEMOTRON_API_KEY` / `NVIDIA_API_KEY`, `CHAT_API_KEY`, `LITE_API_KEY` | NVIDIA NIM keys (`https://integrate.api.nvidia.com/v1`). |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `KIMI_API_KEY`, `MINIMAX_API_KEY`, `GLM_API_KEY` | Other providers in the registry. A model whose key is missing is hidden. |
| `DECOMPOSE_API_KEY`, `DECOMPOSE_MODEL` | An optional separate key for query splitting during retrieval. |
| `SERPER_API_KEY` | Optional. Turns on web search in chat. |
| `NVIDIA_MODEL`, `FLUX_API_KEY`, `IMAGE_MODEL` | Optional. Image generation. |
| `MODEL_HEALTH` [`on`] | Probes which models answer at startup and every 10 minutes. |

### Embeddings

| Variable | Purpose |
|---|---|
| `EMBED_PROVIDER` [`ollama`] | `ollama` or `nim`. |
| `OLLAMA_URL` [`http://127.0.0.1:11434`] | Where Ollama listens. Pull the model first: `ollama pull qwen3-embedding:0.6b`. |
| `EMBED_MODEL`, `EMBED_DIM` | Override the model and its dimension. Changing either means running `python reembed.py` (section 7). |

### Features (optional; each one is off or degraded without its settings)

| Feature | Variables | Without them |
|---|---|---|
| Password reset by email | `SMTP_HOST`, `SMTP_PORT` [587], `SMTP_SECURITY` [`starttls`, or `ssl` for 465], `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | "Forgot password" can't send mail. On AWS, SES SMTP credentials work. |
| Web push notifications | `VAPID_SUBJECT` (a `mailto:` contact), optionally `VAPID_PRIVATE_KEY` (PEM) | The key pair is generated on first use and stored in the database, so nothing is required. Changing the key drops every subscription. |
| WhatsApp | `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_BUSINESS_NUMBER`; optional `WHATSAPP_TEMPLATE`, `WHATSAPP_TEMPLATE_LANG`, `WHATSAPP_GRAPH_VERSION` [`v27.0`], `WHATSAPP_SCOPE` [`tasks`] | Feature hidden, and the webhook returns 404. Setup steps are in `backend/README.md`. |
| Spotify (ambient "flower") | `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Integration unavailable. |
| Ember Code workspaces | `EMBER_WORKSPACE_ROOT` [`<repo>/workspaces`] | Defaults to a folder in the repo. See constraint 8. |

### Tuning (defaults are fine)

| Area | Variables and defaults |
|---|---|
| Model timeouts | `LLM_TIMEOUT` 120, `LLM_SILENCE_TIMEOUT` 30, `BACKGROUND_LLM_TIMEOUT` 60, `EMBED_TIMEOUT` 30 |
| Loop intervals | `REMINDER_SWEEP_SECONDS` 30, `CALENDAR_SYNC_MINUTES` 30, `REFLECTION_SWEEP_SECONDS` 3600, `RESURFACING_SWEEP_SECONDS` 3600 |
| Abuse limits | `SIGNUP_MAX_PER_IP` 10/hour, `LOGIN_MAX_FAILURES` 5 per 15 min, `PASSWORD_RESET_PER_EMAIL` 3, `PASSWORD_RESET_PER_IP` 10, `MCP_CALLS_PER_10_MIN` 600, `MCP_REMEMBERS_PER_HOUR` 60 |
| Database role | `APP_DB_ROLE` [`ember_app`] |

### Behind a load balancer

Sign-up and password-reset limits count by client IP (`request.client.host`). Behind an ALB or other proxy, start uvicorn with `--proxy-headers` and set `FORWARDED_ALLOW_IPS` to the proxy's address range. Without that, every user shares the proxy's IP, and the sign-up limit (10 per hour) is hit by everyone together.

### Health check

`GET /models` needs no login and returns 200 when the app is up. A lighter dedicated `/health` route doesn't exist yet and would be worth adding.

### Database connections

Each backend process opens up to about 35 connections: SQLAlchemy uses 5 plus 10 overflow, and the LangGraph pool up to 20. Size the database's `max_connections` for that, plus your own tools.

---

## 5. Frontend configuration

| Variable | When | Purpose |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | **Build time** | The backend's public URL, e.g. `https://api.example.com`. Used by the browser and by the server-side sign-in code. |
| `AUTH_SECRET` | Runtime | Must equal the backend's. |
| `AUTH_GOOGLE_ID`, `AUTH_GOOGLE_SECRET` | Runtime | Google sign-in. In Google Cloud Console, add the redirect URI `https://app.example.com/api/auth/callback/google`. |
| `AUTH_URL` | Runtime | The frontend's public URL, e.g. `https://app.example.com`. next-auth 5 needs this outside Vercel. |
| `AUTH_TRUST_HOST` | Runtime | Set to `true` behind a proxy or load balancer. Without it, next-auth 5 rejects the host. |

Commands, run from `frontend/`:

```
pnpm install --frozen-lockfile
NEXT_PUBLIC_API_URL=https://api.example.com pnpm build
pnpm start          # listens on 3000
```

Where to host it:
- The frontend can run anywhere that runs Node: a container next to the backend, Amplify Hosting, or Vercel.
- It has no database of its own.
- It needs to reach the backend's public URL from both the user's browser and its own server side.

---

## 6. Database setup (e.g. RDS for PostgreSQL 16)

1. Create a database and a login user that owns it, for example `ember`.

2. pgvector is supported on RDS. `init_db()` runs `CREATE EXTENSION IF NOT EXISTS vector` itself, which RDS allows for the master user. If the backend logs in as a different user, run it once as the master user:

   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   ```

3. Row-level security role. On first start `init_db()` creates `ember_app` when the login user has `CREATEROLE`. Then check the backend log:
   - **`row-level security on: ... (as role ember_app)`**: done.
   - **`... NOT enforced: <login> can't SET ROLE ember_app`**: the login user isn't a member of the role (common on RDS, whose master user is not a true superuser). Run this as the master user, then restart the backend:

     ```sql
     GRANT ember_app TO ember;   -- "ember" = the backend's login user
     ```

   - **`... role ember_app doesn't exist and <login> can't create it`**: run this, then the `GRANT` above:

     ```sql
     CREATE ROLE ember_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
     ```

4. Backups. Turn on automated snapshots and point-in-time recovery. This database holds users' memories and is the only state that matters.

5. Moving the current data. Use `pg_dump` from the development database (Postgres 16 on port 5433) and `pg_restore` into the new one. Restart the backend afterwards so that `init_db()` re-applies grants and policies.

---

## 7. Embeddings

Every memory is stored with a 1024-dimension vector from `qwen3-embedding:0.6b`, and every search embeds the query with the same model. The options are:

1. **Ollama next to the backend (current setup).** Run the `ollama/ollama` container on the same host or ECS task, on port 11434, and keep it private. Pull the model at startup. It uses about 1 to 2 GB of RAM, and CPU is enough.
2. **A hosted provider.** `EMBED_PROVIDER=nim` uses NVIDIA's `nemotron-3.5-embed-1b`, which has 2048 dimensions. After switching, run `python reembed.py` once so that old memories are re-embedded; until then, search misses them. A Bedrock or Cloudflare Workers AI provider would need a small code change. (Workers AI hosts the same `qwen3-embedding-0.6b` model.)

Whichever you choose, keep it fixed. Changing the model always means a re-embed.

---

## 8. Network

**Public HTTPS endpoints** (beyond the normal app routes):

| Path | Who calls it |
|---|---|
| `POST /chat/stream` (SSE) | The browser |
| `GET /agent/ws` (WebSocket upgrade) | The CLI and the VS Code extension |
| `POST /mcp` | Other AI tools (Claude, Cursor, VS Code) using an Ember MCP key |
| `GET /calendar/feed/{token}.ics` | Calendar apps subscribed to a user's commitments |
| `GET`, `POST /webhooks/whatsapp` | Meta. It must be public HTTPS with a valid certificate. |
| `/auth/spotify/callback` | Spotify OAuth |

**Outbound HTTPS** the backend must be able to reach:
- LLM providers (`integrate.api.nvidia.com`, `api.groq.com`, `generativelanguage.googleapis.com`, and others in the registry);
- Serper;
- the SMTP server;
- browser push services (FCM, Mozilla, Apple);
- `graph.facebook.com`;
- users' iCal URLs on any public host. The calendar fetcher refuses private IP addresses, which protects against SSRF.

**Private:** Postgres, Redis and Ollama should accept connections only from the backend.

**Timeouts and buffering.** On the load balancer and any reverse proxy, set the idle timeout to at least 300 s, allow WebSocket upgrades, and turn off response buffering on `/chat/stream`.

---

## 9. Two shapes that fit

These are suggestions. Pick, mix, or replace them.

### A. One EC2 instance with Docker Compose (simplest, cheapest)

On one instance, roughly 2 vCPU and 4 to 8 GB RAM, for example a `t3.large` or `t4g.large`, run Docker Compose with these containers:

| Container | Role |
|---|---|
| `caddy` | HTTPS via Let's Encrypt, routing `app.` to the frontend and `api.` to the backend |
| `frontend` | Next.js on port 3000 |
| `backend` | uvicorn, one worker, on port 8080 |
| `postgres` | `pgvector/pgvector:pg16`, with its data on an EBS volume |
| `redis` | Redis |
| `ollama` | Ollama, with a volume for the model |

- **Good:** everything in one place, one bill, and the same layout as development. WebSockets and SSE just work through Caddy.
- **Watch:** you own the database backups (EBS snapshots plus `pg_dump` to S3), and a reboot is downtime.

### B. Managed services

| Piece | Service |
|---|---|
| Backend | ECS on Fargate, one task (desired count 1, no autoscaling), behind an ALB with a 300 s idle timeout and an ACM certificate |
| Embeddings | Ollama as a second container in the same task, reached over `localhost:11434`, or the hosted option in section 7 |
| Database | RDS PostgreSQL 16 with pgvector, Multi-AZ if the budget allows |
| Cache | ElastiCache for Redis (or Valkey) |
| Frontend | A second ECS service, Amplify Hosting, or Vercel |
| Secrets | AWS Secrets Manager or SSM Parameter Store, injected as environment variables |
| Workspaces | EFS mounted at `EMBER_WORKSPACE_ROOT`, if Ember Code on the web stays on |
| Mail | SES (SMTP credentials) for password-reset email |

- **Good:** managed backups, patching and certificates.
- **Watch:**
  - It costs more.
  - The ALB timeout and the `--proxy-headers` setting are easy to miss.
  - Deploys must stop the old task before starting the new one (minimum healthy 0%, maximum 100%). Otherwise two backends run at once and both run the loops.

---

## 10. First deploy checklist

1. Generate `AUTH_SECRET` and store it once, used by both services.
2. Create the database (section 6) and Redis; start Ollama and pull the model (or choose a hosted provider).
3. Set the backend's environment (section 4) and start it. In the log, check for:
   - `row-level security on: semantic_facts, memory_embeddings, wellbeing_checkins, decisions, meeting_briefs, channel_identities, channel_link_codes (as role ember_app)`;
   - no tracebacks;
   - `GET https://api.example.com/models` returning 200.
4. Build the frontend with `NEXT_PUBLIC_API_URL`, then start it with `AUTH_SECRET`, `AUTH_URL` and `AUTH_TRUST_HOST=true`.
5. Smoke test:
   - sign up, sign in, forgot password (the email arrives);
   - send a chat message and see a memory appear on the Memory page;
   - turn on notifications and send a test notification.
6. Optional pieces:
   - Google sign-in: redirect URI;
   - WhatsApp: webhook URL `https://api.example.com/webhooks/whatsapp` and the steps in `backend/README.md`;
   - Spotify.
7. Before inviting anyone: decide on Ember Code's server sandbox (constraint 8), and make sure database backups run.

---

## 11. Open questions for whoever sets this up

- Shape A or B, and which region? Users are mainly in India, so `ap-south-1` (Mumbai) seems natural.
- Ollama in AWS, or a hosted embedding API (which means a one-off re-embed)?
- Where should the frontend live: AWS, or Vercel?
- Ember Code on the web: isolate it per session, or turn it off for the public deployment?
- How should a deploy work with a single backend instance (accepting about 30 seconds of downtime)? Should the background loops later move to their own worker so the API can scale?
- Container images: Dockerfiles for the backend and frontend still need writing. The backend needs Python 3.12 and `pip install -r backend/requirements.txt`; the frontend needs Node 22 or 24 and pnpm.
