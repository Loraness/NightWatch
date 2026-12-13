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

Асинхронный бэкенд для разбора инцидентов со встроенной веб-консолью и Telegram-ботом. Индексирует runbook-инструкции и постмортемы, отсекает штормы повторяющихся ошибок в Redis, расследует сбои в фоновом воркере ARQ и сохраняет готовые отчёты обратно в базу знаний.

---

## Скриншоты

#### Веб-консоль: симулятор сбоев, шторм ×20 и очередь инцидентов
![Веб-консоль](docs/console.png)

#### Карточка расследования: причина сбоя, источник из БЗ и логи
![Разбор инцидента](docs/investigation.png)

#### Telegram-бот: карточка инцидента и запрос логов по кнопке
![Telegram-бот](docs/telegram.png)

---

## Архитектура

```text
Веб-консоль / Webhook / /chaos/*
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
                             Веб-консоль ◄── PostgreSQL ──► Telegram-бот
```

### Как это устроено

- **Защита от дублей ошибок:** если один и тот же сбой приходит повторно в течение 5 минут, дубликат отсекается в Redis (`SET NX EX`) ещё до записи в БД и постановки в очередь.
- **Фоновая обработка (`202 Accepted`):** API сразу отдаёт `202 Accepted`, а нарезка документации, генерация эмбеддингов и расследование сбоя выполняются в фоне через ARQ-воркер.
- **Локальный поиск без затрат на API:** тексты инструкций кодируются на CPU через `sentence-transformers`, объединяются с полнотекстовым поиском PostgreSQL (RRF) и пересортируются Cross-Encoder-моделью (`MIN_RERANK_SCORE = 0.0`).
- **Безопасная диагностика через MCP:** вместо прямого SQL у модели есть только три read-only инструмента (логи по `request_id`, статистика ошибок, последние деплои) и жёсткий лимит в 3 шага с сохранением трассировки для интерфейса.
- **Контроль лимитов Gemini:** запросы к API ограничиваются до `15 RPM`. Временные сбои (`429/502/503/504`) повторяются с возрастающей задержкой, а ошибки вроде `400/401/403` падают сразу.
- **Веб-консоль и Telegram:** можно запустить 6 встроенных сценариев сбоя (включая шторм `×20`), посмотреть диагноз, X-Ray-трассировку ИИ и логи в браузере, получить пуш-карточку в Telegram и в один клик создать новый постмортем в базе знаний.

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
│   ├── api/            # эндпоинты documents, incidents, webhooks, chaos
│   ├── bot/            # Telegram-бот (хэндлеры, форматтеры, пуш-уведомления)
│   ├── mcp_server/     # MCPServer с диагностическими тулами и ресурсами
│   ├── models/         # модели SQLAlchemy 2.0 (Document, DocumentChunk, Incident, ServiceLog)
│   ├── schemas/        # Pydantic v2 схемы
│   ├── services/       # chunker, embeddings, search, llm_client, investigator
│   ├── web/            # статическая веб-консоль на /
│   ├── worker/         # ARQ WorkerSettings и фоновые задачи
│   ├── config.py
│   ├── database.py
│   └── main.py
├── data/
│   ├── postmortems/    # стартовые постмортемы в Markdown
│   └── runbooks/       # стартовые инструкции (runbooks) в Markdown
├── docs/               # скриншоты для README
├── scripts/            # seed_runbooks.py, start_demo.ps1, benchmark_*.py, evaluate_rag.py
├── tests/              # оффлайн-тесты (19 тестов, AsyncMock + откат транзакций)
├── docker-compose.yml
├── Dockerfile
└── pyproject.toml
```

---

## Быстрый старт

### Требования

- Python `3.11+`
- Docker и Docker Compose

### Вариант А: весь стек в Docker

```bash
cp .env.example .env
# Укажите GEMINI_API_KEY (и при необходимости TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) в .env
docker compose --profile full up -d --build
```

Команда поднимает PostgreSQL (`pgvector`), Redis, применяет `alembic upgrade head`, загружает базу знаний из `data/` и запускает `api`, `worker` и `bot`. Веб-консоль откроется на `http://localhost:8000` (Swagger UI — `http://localhost:8000/docs`).

### Вариант Б: локальный запуск (БД и Redis в Docker)

1. Поднять PostgreSQL и Redis:
   ```bash
   docker compose up -d
   ```

2. Настроить `.env` и установить зависимости:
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

3. На Windows можно накатить миграции, загрузить `data/` и запустить API + ARQ-воркер (+ Telegram-бота при наличии токена) одним скриптом:
   ```powershell
   .\scripts\start_demo.ps1
   ```

   Или выполнить каждый шаг вручную (с активированным `.venv`):
   ```bash
   alembic upgrade head
   python -m scripts.seed_runbooks

   # В отдельных терминалах:
   uvicorn app.main:app --reload
   arq app.worker.tasks.WorkerSettings
   python -m app.bot.main  # опционально
   ```

---

## API и демо

Интерактивная документация OpenAPI доступна на `http://localhost:8000/docs`, а веб-консоль — на `http://localhost:8000`. Основные эндпоинты:

- `POST /api/v1/webhooks/incident` — отправка алерта об инциденте (`202 Accepted`, дедупликация 5 мин)
- `POST /api/v1/documents` — загрузка и индексация runbook/postmortem в базу знаний
- `GET /api/v1/incidents/{id}` — отчёт о первопричине, трассировка ИИ и связанные логи
- `POST /api/v1/incidents/{id}/postmortem` — сохранить разобранный инцидент в базу знаний как постмортем
- `POST /chaos/storm/{scenario_key}?count=20` — тест шторма из 20 одинаковых сбоев (`ENABLE_CHAOS=True`)

```bash
curl -X POST "http://localhost:8000/chaos/storm/db-pool-exhaustion?count=20"
```

---

## Тесты, линтер и бенчмарки

```bash
# Оффлайн-тесты (19 тестов, без Docker, интернета и квоты Gemini)
pytest -v

# Линтер
ruff check .

# Бенчмарки (требуется запущенный контейнер Postgres и применённые миграции)
python -m scripts.benchmark_search
python -m scripts.evaluate_rag
python -m scripts.benchmark_bulk
```
