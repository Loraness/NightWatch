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

Async incident triage backend that ingests operational runbooks, filters duplicate error bursts in Redis, investigates failures in background ARQ workers, and sends root-cause reports to Telegram.

---

## Architecture

```text
POST /webhooks/incident (or /chaos/*)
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
                                      Telegram Bot
```

### How It Works

- **Duplicate alert filtering:** Repeated occurrences of the same error within 5 minutes are skipped via an atomic Redis check (`SET NX EX`), preventing alert storms from flooding the database and LLM queue.
- **Background processing (`202 Accepted`):** Incoming webhooks and runbooks return `202 Accepted` immediately; chunking, embedding, and investigation run asynchronously in ARQ workers.
- **Local Hybrid RAG (zero embedding cost):** Runbooks are embedded on CPU using `sentence-transformers`, combined with PostgreSQL full-text search (RRF), and reranked with a Cross-Encoder.
- **Read-only MCP diagnostics:** Instead of giving the LLM raw SQL access, the agent calls three bounded MCP tools (request logs, service error counts, recent deploys) within a 3-iteration limit.
- **Rate-limited Gemini client:** Outgoing API calls stay within `15 RPM` using a sliding-window limiter. Temporary `429/502/503/504` failures retry with exponential backoff and jitter; `400/401/403` errors fail immediately.
- **Telegram notifications:** On-call alerts include inline buttons to fetch logs by `request_id`, trigger a test failure, or close the incident.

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
│   ├── api/            # documents, webhooks, chaos endpoints
│   ├── bot/            # aiogram v3 handlers and formatters
│   ├── mcp_server/     # MCPServer diagnostic tools & resources
│   ├── models/         # SQLAlchemy 2.0 models (Document, DocumentChunk, Incident, ServiceLog)
│   ├── schemas/        # Pydantic v2 contracts
│   ├── services/       # chunker, embeddings, search, llm_client, investigator
│   ├── worker/         # ARQ WorkerSettings and background tasks
│   ├── config.py
│   ├── database.py
│   └── main.py
├── scripts/            # benchmark_search.py, evaluate_rag.py, benchmark_bulk.py
├── tests/              # offline pytest suite (AsyncMock + transaction isolation)
├── docker-compose.yml
└── pyproject.toml
```

---

## Quickstart

### Prerequisites

- Python `3.11+`
- Docker & Docker Compose

### 1. Start PostgreSQL (`pgvector`) and Redis

```bash
docker compose up -d
```

### 2. Configure environment and install dependencies

```bash
cp .env.example .env
```

Default `POSTGRES_*` and `REDIS_URL` values in `.env.example` match `docker-compose.yml`. Set `GEMINI_API_KEY` for live LLM investigations and `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` if running the bot.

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

### 3. Apply database migrations

```bash
alembic upgrade head
```

### 4. Run services

Run each process in its own terminal (with `.venv` activated):

```bash
# FastAPI server (Swagger UI: http://localhost:8000/docs)
uvicorn app.main:app --reload

# ARQ background worker
arq app.worker.tasks.WorkerSettings

# Optional: Telegram bot (requires TELEGRAM_BOT_TOKEN)
python -m app.bot.main

# Optional: standalone MCP server (stdio transport)
python -m app.mcp_server.server
```

---

## API & Demo Endpoints

When `ENABLE_CHAOS=True` (default in `.env.example`), `/chaos/*` endpoints write realistic `ServiceLog` entries with a shared `X-Request-ID` and push the incident through Redis deduplication and ARQ:

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/v1/documents` | Ingest a runbook/postmortem (`202 Accepted`, chunks + embeds in ARQ) |
| `GET` | `/api/v1/documents/{id}/status` | Poll document indexing status (`PENDING` / `PROCESSING` / `READY` / `FAILED`) |
| `POST` | `/api/v1/webhooks/incident` | Submit an incident alert (`202 Accepted`, deduplicated for `300s`) |
| `POST` | `/chaos/db-pool-exhaustion` | Simulate SQLAlchemy `QueuePool` exhaustion |
| `POST` | `/chaos/external-api-429` | Simulate upstream `429 RESOURCE_EXHAUSTED` failure |
| `POST` | `/chaos/redis-oom` | Simulate Redis `maxmemory` OOM error |

Example flow:

```bash
# 1. Index a runbook
curl -X POST http://localhost:8000/api/v1/documents \
  -H "Content-Type: application/json" \
  -d '{"title": "DB Pool Runbook", "source_type": "runbook", "raw_content": "## QueuePool Exhaustion\nAlways use async with async_session_maker()."}'

# 2. Trigger a chaos scenario
curl -X POST http://localhost:8000/chaos/db-pool-exhaustion
```

---

## Tests, Linting & Benchmarks

```bash
# Offline test suite (no Docker, network, or Gemini quota needed)
pytest -v

# Linter
ruff check .

# Benchmarks (require running Postgres container + migrated schema)
python -m scripts.benchmark_search
python -m scripts.evaluate_rag
python -m scripts.benchmark_bulk
```
