<div align="right">
  <a href="README.md"><img src="https://img.shields.io/badge/lang-English-lightgrey.svg" alt="English"></a>
  <a href="README.ru.md"><img src="https://img.shields.io/badge/lang-%D0%A0%D1%83%D1%81%D1%81%D0%BA%D0%B8%D0%B9-blue.svg" alt="Русский"></a>
</div>

# NightWatch

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB.svg?logo=python&logoColor=white)](https://www.python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791.svg?logo=postgresql&logoColor=white)](https://github.com/pgvector/pgvector)
[![Redis](https://img.shields.io/badge/Redis-ARQ-DC382D.svg?logo=redis&logoColor=white)](https://redis.io)
[![Ruff](https://img.shields.io/badge/Linter-Ruff-D7FF64.svg?logo=ruff&logoColor=black)](https://docs.astral.sh/ruff/)

Асинхронный бэкенд для разбора инцидентов: индексирует инструкции (runbooks), отсекает повторяющиеся ошибки в Redis, проводит расследование в фоновом воркере ARQ и отправляет отчёт о причине сбоя в Telegram.

---

## Архитектура

```text
POST /webhooks/incident (или /chaos/*)
   │
   ▼
FastAPI ──► Redis (дедуп 5 мин) ──► PostgreSQL + Очередь ARQ
                                               │
                                               ▼
                                           ARQ Worker
                       ┌───────────────────────┼───────────────────────┐
                       ▼                       ▼                       ▼
                  Hybrid RAG               MCP Tools              Gemini Flash
               (pgvector + FTS)       (логи и статистика)         (JSON-отчёт)
                       └───────────────────────┴───────────────────────┘
                                               │
                                               ▼
                                         Telegram-бот
```

### Как это устроено

- **Защита от дублей ошибок:** если один и тот же сбой приходит повторно в течение 5 минут, дубликат отсекается в Redis (`SET NX EX`) ещё до записи в БД и постановки в очередь.
- **Фоновая обработка (`202 Accepted`):** API сразу отдаёт `202 Accepted`, а нарезка документации, генерация эмбеддингов и расследование сбоя выполняются в фоне через ARQ-воркер.
- **Локальный поиск без затрат на API:** тексты инструкций кодируются на CPU через `sentence-transformers`, объединяются с полнотекстовым поиском PostgreSQL (RRF) и пересортируются Cross-Encoder-моделью.
- **Безопасная диагностика через MCP:** вместо прямого SQL у модели есть только три read-only инструмента (логи по `request_id`, статистика ошибок, последние деплои) и жёсткий лимит в 3 шага.
- **Контроль лимитов Gemini:** запросы к API ограничиваются до `15 RPM`. Временные сбои (`429/502/503/504`) повторяются с возрастающей задержкой, а ошибки вроде `400/401/403` падают сразу.
- **Уведомления в Telegram:** дежурный получает карточку инцидента с кнопками: посмотреть логи по `request_id`, запустить тестовый сбой или закрыть инцидент.

---

## Реальные замеры

Все бенчмарки выполнены локально на PostgreSQL 16 (`pgvector/pgvector:pg16`) в Docker Compose.

### Векторный поиск (`100 000` кластеризованных 384D-векторов, `scripts/benchmark_search.py`)

| Индекс | Время построения | Задержка (`p95`) | `Recall@5` | Параметры |
| :--- | :--- | :--- | :--- | :--- |
| `Seq Scan` (без индекса) | — | `38.48 ms` | `100.0%` | Точный базовый прогон (`500` кластеров) |
| `IVFFlat (lists=100)` | `2.72 s` | `8.24 ms` | `100.0%` | `ivfflat.probes = 10` (ускорение ~4.7x) |
| `HNSW (m=16, ef_construction=64)` | `17.06 s` | `3.02 ms` | `90.0%` | `hnsw.ef_search = 40`, `shm_size: 1gb` (ускорение ~12.7x) |

### Качество поиска RAG (`25` запросов по `34` чанкам runbook, `scripts/evaluate_rag.py`)

| Режим поиска | `Recall@3` | `Recall@5` | `MRR` | Заметки |
| :--- | :--- | :--- | :--- | :--- |
| Только векторный поиск (`Top-5`) | `88.0%` | `92.0%` | `0.870` | Теряет точные коды (`SQLSTATE_*`, `NW_*`) |
| Гибридный (`Vector + FTS RRF`) | `92.0%` | `100.0%` | `0.936` | Postgres `GIN` FTS поднимает точные токены в Top-5 |
| Гибридный + Cross-Encoder Rerank | `100.0%` | `100.0%` | `0.980` | `ms-marco-MiniLM-L-6-v2` (`Top-20 -> Top-5`) |

### Массовая вставка в PostgreSQL (`50 000` строк `ServiceLog`, `scripts/benchmark_bulk.py`)

| Способ | Время | Ускорение |
| :--- | :--- | :--- |
| Одиночный ORM `INSERT` в цикле (`session.flush()`) | `72.36 s` | `1.0x` |
| Батчевый Core `INSERT` (`batch_size=1000`) | `1.59 s` | `45.6x` |
| Протокол PostgreSQL `COPY` (`asyncpg.copy_records_to_table`) | `0.47 s` | `153.5x` |

---

## Структура проекта

```text
.
├── alembic/
│   ├── versions/
│   └── env.py
├── app/
│   ├── api/            # эндпоинты documents, webhooks, chaos
│   ├── bot/            # Telegram-бот на aiogram v3
│   ├── mcp_server/     # MCPServer с диагностическими тулами и ресурсами
│   ├── models/         # модели SQLAlchemy 2.0 (Document, DocumentChunk, Incident, ServiceLog)
│   ├── schemas/        # Pydantic v2 схемы
│   ├── services/       # chunker, embeddings, search, llm_client, investigator
│   ├── worker/         # ARQ WorkerSettings и фоновые задачи
│   ├── config.py
│   ├── database.py
│   └── main.py
├── scripts/            # benchmark_search.py, evaluate_rag.py, benchmark_bulk.py
├── tests/              # оффлайн-тесты (pytest-asyncio + AsyncMock + откат транзакций)
├── docker-compose.yml
└── pyproject.toml
```

---

## Быстрый старт

### Требования

- Python `3.11+`
- Docker и Docker Compose

### 1. Поднять PostgreSQL (`pgvector`) и Redis

```bash
docker compose up -d
```

### 2. Настроить окружение и установить зависимости

```bash
cp .env.example .env
```

Значения `POSTGRES_*` и `REDIS_URL` по умолчанию в `.env.example` уже совпадают с `docker-compose.yml`. Для живых расследований LLM укажите `GEMINI_API_KEY`, а для запуска бота — `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID`.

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

### 3. Применить миграции

```bash
alembic upgrade head
```

### 4. Запустить сервисы

Запустите процессы в отдельных терминалах (с активированным `.venv`):

```bash
# FastAPI сервер (Swagger UI: http://localhost:8000/docs)
uvicorn app.main:app --reload

# Фоновый воркер ARQ
arq app.worker.tasks.WorkerSettings

# Опционально: Telegram-бот (нужен TELEGRAM_BOT_TOKEN)
python -m app.bot.main

# Опционально: отдельный MCP-сервер (транспорт stdio)
python -m app.mcp_server.server
```

---

## Эндпоинты и демо-стенд

При `ENABLE_CHAOS=True` (включено по умолчанию в `.env.example`) эндпоинты `/chaos/*` записывают реалистичные логи `ServiceLog` со сквозным `X-Request-ID` и прогоняют инцидент через дедупликацию в Redis и воркер ARQ:

| Метод | Эндпоинт | Назначение |
| :--- | :--- | :--- |
| `POST` | `/api/v1/documents` | Загрузка runbook/postmortem (`202 Accepted`, нарезка и эмбеддинги в ARQ) |
| `GET` | `/api/v1/documents/{id}/status` | Статус индексации документа (`PENDING` / `PROCESSING` / `READY` / `FAILED`) |
| `POST` | `/api/v1/webhooks/incident` | Вебхук инцидента (`202 Accepted`, дедупликация на `300s`) |
| `POST` | `/chaos/db-pool-exhaustion` | Симуляция исчерпания пула соединений SQLAlchemy `QueuePool` |
| `POST` | `/chaos/external-api-429` | Симуляция ошибки внешнего API `429 RESOURCE_EXHAUSTED` |
| `POST` | `/chaos/redis-oom` | Симуляция переполнения памяти Redis (`maxmemory` OOM) |

Пример запуска:

```bash
# 1. Загрузить инструкцию (runbook)
curl -X POST http://localhost:8000/api/v1/documents \
  -H "Content-Type: application/json" \
  -d '{"title": "DB Pool Runbook", "source_type": "runbook", "raw_content": "## QueuePool Exhaustion\nAlways use async with async_session_maker()."}'

# 2. Запустить демо-сбой
curl -X POST http://localhost:8000/chaos/db-pool-exhaustion
```

---

## Тесты, линтер и бенчмарки

```bash
# Оффлайн-тесты (без Docker, интернета и квоты Gemini)
pytest -v

# Линтер
ruff check .

# Бенчмарки (требуется запущенный контейнер Postgres и применённые миграции)
python -m scripts.benchmark_search
python -m scripts.evaluate_rag
python -m scripts.benchmark_bulk
```
