# Ember / Memory Agent

Ember is a full-stack, proactive AI conversational agent designed to retain long-term context across multiple sessions. Unlike traditional stateless chatbots, Ember "remembers." It features a persistent semantic and episodic memory system that dynamically consolidates short-term context from a sensory buffer into long-term vector embeddings.

The agent can autonomously recall past interactions, proactively nudge you with context ("I remembered this..."), and seamlessly route tasks to specialized AI models.

## Key Features

- **Supervisor Agent Architecture**: A robust LangGraph-based backend orchestrating specialized AI tasks and dynamic routing.
- **Project-Centric Workspace**: Fully scoped chat sessions with dynamic frontend routing for managing separate projects.
- **Interactive Memory Dashboard**: A visual Canvas-based workspace with `react-force-graph-2d` for real-time knowledge map visualization.
- **Memory Decay & Resurfacing**: An advanced memory lifecycle system that naturally decays old information while autonomously scoring and surfacing relevant past memories.
- **Persistent Memory System**: Utilizes a Redis "sensory buffer" that dynamically consolidates into long-term episodic and semantic memory using PostgreSQL and `pgvector`.
- **Multi-Model Routing**: Powered by NVIDIA NIM, dynamically utilizing specific models for specific tasks (e.g., DeepSeek for logic, FLUX for image generation, Mistral for fast chat, Gemma, Qwen, GLM, Kimi).
- **Document Intelligence (RAG)**: Upload PDFs, CSVs, and Excel files. The system automatically chunks, embeds, and performs semantic search to answer questions accurately based on your documents.
- **Code Sandboxing**: Built-in tools for the agent to safely read, write, and execute code in isolated workspace environments (Ember Code tools).
- **UI & Animations**: A premium frontend experience featuring Framer Motion for custom entry effects, micro-animations, and dynamic feedback.

## Architecture

- **Frontend**: Next.js (React), TailwindCSS, Framer Motion, React Force Graph
- **Backend**: FastAPI (Python), LangGraph
- **Database**: PostgreSQL (with `pgvector` for embeddings), Redis (for caching and sensory buffer)
- **AI/LLMs**: NVIDIA NIM endpoints (Mistral, DeepSeek, Llama, FLUX, etc.), OpenAI (fallback compatibility)

## Running Ember with Nix

The whole stack runs from one command. [Nix](https://nixos.org/download) provides every tool at a pinned version (Python, Node, pnpm, PostgreSQL with pgvector, Redis), so nothing needs to be installed globally and Docker is not needed.

### Prerequisites

- **Nix** with flakes enabled (`experimental-features = nix-command flakes` in `~/.config/nix/nix.conf`)
- Linux (x86_64 or aarch64)
- NVIDIA NIM API keys (or alternative OpenAI-compatible endpoints)

### 1. Clone and add your keys

```bash
git clone https://github.com/tushar-1226/Ember.git
cd Ember
cp backend/.env.example backend/.env
```

Fill in your API keys in `backend/.env` (e.g. `NEMOTRON_API_KEY`, `FLUX_API_KEY`, `MISTRAL_API_KEY`). `frontend/.env.local` should contain:

```env
NEXT_PUBLIC_API_URL=http://localhost:8080
```

You don't need to set `POSTGRES_URL` or `REDIS_URL`: the Nix shell sets them, and its values take precedence over `.env`.

### 2. Start everything

```bash
nix develop
```

This starts four services, then leaves you in a shell:

| Service  | Address                      |
| -------- | ---------------------------- |
| Postgres | `127.0.0.1:5433`, database `memoryagent`, with `pgvector` |
| Redis    | `127.0.0.1:6379`             |
| Backend  | http://127.0.0.1:8080 (API docs at `/docs`) |
| Frontend | http://localhost:3000        |

Typing `exit` stops all four. The first run takes a few minutes because it installs the Python and Node packages; after that, packages are reinstalled only when `backend/requirements.txt` or `frontend/pnpm-lock.yaml` changes.

### Day-to-day commands

Inside the shell:

```bash
emberctl status              # what is running
emberctl logs backend        # follow a log: postgres, redis, backend, frontend
emberctl restart frontend    # restart one service (or all, with no argument)
emberctl down / emberctl up  # stop or start everything by hand
```

`python`, `pip` and `pytest` use the project's virtualenv, and `psql` and `redis-cli` connect to Ember's own database and Redis without any flags.

- A second terminal running `nix develop` reuses the services that are already running. They stop when the first terminal exits.
- `nix develop --command <cmd>` does not start the services, so one-off commands stay fast. Run `emberctl up` and `emberctl down` yourself if the command needs them.
- `EMBER_NO_AUTOSTART=1 nix develop` opens the shell with the tools only.

### Where things live

The Nix setup is `flake.nix` plus `nix/backend.nix` and `nix/frontend.nix`. All local state lives in `.dev/` (gitignored): the database cluster, the Redis dump, the Python virtualenv, logs and pid files. Delete `.dev/` to start again from an empty database.

## Security Note

Make sure you **never commit your `.env` files** containing real API keys to version control. The repository is pre-configured with a `.gitignore` to prevent this, but always be mindful of where your credentials are stored.

## Contributing

Contributions are welcome! Feel free to open an issue or submit a pull request if you'd like to improve the memory algorithms, add new tool capabilities, or refine the UI.
