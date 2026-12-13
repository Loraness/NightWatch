# Runbook: AsyncIO Event Loop Blocking & Worker Stalls

## Symptoms and Error Signatures
- Health probes (`/health`) time out or return 503 while CPU usage sits at 100% on a single core.
- ARQ worker heartbeat misses or Redis connection timeouts appear alongside synchronous ML inference or heavy parsing tasks.
- Request latencies across unrelated endpoints spike simultaneously.

## Immediate Triage Steps
1. Capture an async stack dump or profile slow endpoints to locate synchronous CPU-bound or blocking I/O calls executing directly on the event loop thread.
2. Confirm that `SentenceTransformer.encode(...)` and `CrossEncoder.predict(...)` are wrapped in `await asyncio.to_thread(...)`.
3. Check for accidental synchronous database drivers (`psycopg2`) or `time.sleep(...)` calls inside `async def` functions.

## Root Cause and Remediation
- Offload synchronous CPU-bound operations (embedding generation, cross-encoder scoring, large JSON/CSV parsing) with `await asyncio.to_thread(...)`.
- Replace `time.sleep(...)` with `await asyncio.sleep(...)` and replace blocking `requests` calls with `httpx.AsyncClient`.
- Move heavy multi-second batch processing out of FastAPI HTTP handlers into ARQ background worker tasks returning `202 Accepted`.
