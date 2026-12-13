<div align="right">
  <a href="README.md"><img src="https://img.shields.io/badge/lang-English-blue.svg" alt="English"></a>
  <a href="README.ru.md"><img src="https://img.shields.io/badge/lang-%D0%A0%D1%83%D1%81%D1%81%D0%BA%D0%B8%D0%B9-lightgrey.svg" alt="Русский"></a>
</div>

# NightWatch

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB.svg?logo=python&logoColor=white)](https://www.python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791.svg?logo=postgresql&logoColor=white)](https://github.com/pgvector/pgvector)
[![Redis](https://img.shields.io/badge/Redis-ARQ-DC382D.svg?logo=redis&logoColor=white)](https://redis.io)
[![Ruff](https://img.shields.io/badge/Linter-Ruff-D7FF64.svg?logo=ruff&logoColor=black)](https://docs.astral.sh/ruff/)

Async incident triage backend with a built-in web console and Telegram bot. It indexes runbooks and postmortems, drops duplicate alert bursts in Redis, investigates failures in background ARQ workers, and turns resolved incidents into searchable postmortems.

---

## Screenshots

#### Web Console — Fault Simulator, 20x Alert Storm & Incident Queue
![Web Console](docs/console.png)

#### Root-Cause Diagnosis, Runbook Citation & Correlated Logs
![Incident Diagnosis](docs/investigation.png)

#### Telegram On-Call Alert & Inline Log Lookup
![Telegram Bot](docs/telegram.png)

---

## Architecture

```text
Web Console / Webhook / /chaos/*
   │
   ▼
FastAPI ──► Redis (5m dedup) ──► PostgreSQL + ARQ Queue
                                            │
                                            ▼
                                       ARQ Worker
                      ┌─────────────────────┼─────────────────────┐
                      ▼                     ▼                     ▼
                 Hybrid RAG             MCP Tools           Gemini Flash
              (pgvector + FTS)       (logs & stats)         (JSON report)
                      └─────────────────────┴─────────────────────┘
                                            │
                                            ▼
                           Web Console ◄── PostgreSQL ──► Telegram Bot
```

### How It Works

- **Duplicate alert filtering:** Repeated occurrences of the same error within 5 minutes are skipped via an atomic Redis check (`SET NX EX`), preventing alert storms from flooding the database and LLM queue.
- **Background processing (`202 Accepted`):** Incoming webhooks and runbooks return `202 Accepted` immediately; chunking, embedding, and investigation run asynchronously in ARQ workers.
- **Local Hybrid RAG (zero embedding cost):** Runbooks are embedded on CPU using `sentence-transformers`, combined with PostgreSQL full-text search (RRF), and reranked with a Cross-Encoder (`MIN_RERANK_SCORE = 0.0`).
- **Read-only MCP diagnostics:** Instead of giving the LLM raw SQL access, the agent calls three bounded MCP tools (request logs, service error counts, recent deploys) within a 3-iteration limit, recording an execution trace for the UI.
- **Rate-limited Gemini client:** Outgoing API calls stay within `15 RPM` using a sliding-window limiter. Temporary `429/502/503/504` failures retry with exponential backoff and jitter; `400/401/403` errors fail immediately.
- **Web console & Telegram loop:** Incidents can be triggered via 6 built-in chaos scenarios (including a `20x` storm test), inspected in the browser with AI trace and logs, pushed to Telegram with inline buttons, and converted into a new KB postmortem in one click.

---

## Benchmarks

Measured locally against PostgreSQL 16 (`pgvector/pgvector:pg16`) in Docker Compose.

### Vector Search (`100,000` clustered 384D vectors, `scripts/benchmark_search.py`)

| Index | Build Time | Latency (`p95`) | `Recall@5` | Config |
| :--- | :--- | :--- | :--- | :--- |
| `Seq Scan` (no index) | — | `38.48 ms` | `100.0%` | Exact baseline (`500` clusters) |
| `IVFFlat (lists=100)` | `2.72 s` | `8.24 ms` | `100.0%` | `ivfflat.probes = 10` (~4.7x faster) |
| `HNSW (m=16, ef_construction=64)` | `17.06 s` | `3.02 ms` | `90.0%` | `hnsw.ef_search = 40`, `shm_size: 1gb` (~12.7x faster) |

### Retrieval Quality (`25` queries across `34` runbook chunks, `scripts/evaluate_rag.py`)

| Pipeline | `Recall@3` | `Recall@5` | `MRR` | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Vector only (`Top-5`) | `88.0%` | `92.0%` | `0.870` | Misses exact codes (`SQLSTATE_*`, `NW_*`) |
| Hybrid (`Vector + FTS RRF`) | `92.0%` | `100.0%` | `0.936` | Postgres `GIN` FTS lifts exact tokens into Top-5 |
| Hybrid + Cross-Encoder Rerank | `100.0%` | `100.0%` | `0.980` | `ms-marco-MiniLM-L-6-v2` (`Top-20 -> Top-5`) |

### PostgreSQL Bulk Insert (`50,000` `ServiceLog` rows, `scripts/benchmark_bulk.py`)

| Method | Duration | Speedup |
| :--- | :--- | :--- |
| Single ORM `INSERT` loop (`session.flush()`) | `72.36 s` | `1.0x` |
| Batch Core `INSERT` (`batch_size=1000`) | `1.59 s` | `45.6x` |
| PostgreSQL `COPY` (`asyncpg.copy_records_to_table`) | `0.47 s` | `153.5x` |

---

## Project Layout

```text
.
├── alembic/
│   ├── versions/
│   └── env.py
├── app/
│   ├── api/            # documents, incidents, webhooks, chaos endpoints
│   ├── bot/            # aiogram v3 handlers, formatters, and push notifier
│   ├── mcp_server/     # MCPServer diagnostic tools & resources
│   ├── models/         # SQLAlchemy 2.0 models (Document, DocumentChunk, Incident, ServiceLog)
│   ├── schemas/        # Pydantic v2 contracts
│   ├── services/       # chunker, embeddings, search, llm_client, investigator
│   ├── web/            # static web console served at /
│   ├── worker/         # ARQ WorkerSettings and background tasks
│   ├── config.py
│   ├── database.py
│   └── main.py
├── data/
│   ├── postmortems/    # seed postmortem Markdown files
│   └── runbooks/       # seed runbook Markdown files
├── docs/               # README screenshots
├── scripts/            # seed_runbooks.py, start_demo.ps1, benchmark_*.py, evaluate_rag.py
├── tests/              # offline pytest suite (19 tests, AsyncMock + transaction isolation)
├── docker-compose.yml
├── Dockerfile
└── pyproject.toml
```

---

## Quickstart

### Prerequisites

- Python `3.11+`
- Docker & Docker Compose

### Option A: Full Stack in Docker

```bash
cp .env.example .env
# Set GEMINI_API_KEY (and optionally TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) in .env
docker compose --profile full up -d --build
```

This starts PostgreSQL (`pgvector`), Redis, runs `alembic upgrade head`, seeds `data/`, and launches `api`, `worker`, and `bot`. Open the Web Console at `http://localhost:8000` (Swagger UI at `http://localhost:8000/docs`).

### Option B: Local Development (DB & Redis in Docker)

1. Start PostgreSQL and Redis:
   ```bash
   docker compose up -d
   ```

2. Configure `.env` and install dependencies:
   ```bash
   cp .env.example .env
   ```

   **Windows (PowerShell):**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip install -e ".[dev]"
   ```

   **Linux / macOS:**
   ```bash
   python -m venv .venv
   ./.venv/bin/pip install -e ".[dev]"
   ```

3. On Windows, you can run migrations, seed `data/`, and launch API + ARQ worker (+ Telegram bot if `TELEGRAM_BOT_TOKEN` is set) with one script:
   ```powershell
   .\scripts\start_demo.ps1
   ```

   Or start each step manually (with `.venv` activated):
   ```bash
   alembic upgrade head
   python -m scripts.seed_runbooks

   # Separate terminals:
   uvicorn app.main:app --reload
   arq app.worker.tasks.WorkerSettings
   python -m app.bot.main  # optional
   ```

---

## API & Demo

Interactive OpenAPI docs are available at `http://localhost:8000/docs` (and the Web Console at `http://localhost:8000`). Key endpoints:

- `POST /api/v1/webhooks/incident` — submit an incident alert (`202 Accepted`, 5-minute Redis dedup)
- `POST /api/v1/documents` — upload and index a Markdown runbook/postmortem
- `GET /api/v1/incidents/{id}` — fetch root-cause report, AI trace, and correlated logs
- `POST /api/v1/incidents/{id}/postmortem` — save a resolved report back into the knowledge base
- `POST /chaos/storm/{scenario_key}?count=20` — trigger a 20x alert burst (`ENABLE_CHAOS=True`)

```bash
curl -X POST "http://localhost:8000/chaos/storm/db-pool-exhaustion?count=20"
```

---

## Tests, Linting & Benchmarks

```bash
# Offline test suite (19 tests, no Docker, network, or Gemini quota needed)
pytest -v

# Linter
ruff check .

# Benchmarks (require running Postgres container + migrated schema)
python -m scripts.benchmark_search
python -m scripts.evaluate_rag
python -m scripts.benchmark_bulk
```
