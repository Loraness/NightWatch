# Runbook: PostgreSQL QueuePool Exhaustion & Connection Timeouts

## Symptoms and Error Signatures
- Exception: `sqlalchemy.exc.TimeoutError: QueuePool limit of size 10 overflow 20 reached, connection timed out, timeout 30.00`
- Logs show `SQLAlchemy QueuePool checkedout=30/30, waiting for free connection` under elevated checkout traffic.
- API latency spikes above 30 seconds before returning HTTP 500 responses.

## Immediate Triage Steps
1. Inspect active and idle-in-transaction database sessions using `pg_stat_activity`:
   `SELECT state, wait_event_type, count(*) FROM pg_stat_activity GROUP BY 1, 2;`
2. Check recent deployments on `billing-api` (for example `v2.18.4` asyncpg pool and `StatementTimeout` changes) to see if pool sizing or lock hold times regressed.
3. Verify no long-running unindexed queries or external HTTP calls are executed while holding an open `AsyncSession`.

## Root Cause and Remediation
- Ensure every database session is acquired via `async with async_session_maker() as session:` or FastAPI `Depends(get_db)` so `__aexit__` always returns connections to the pool even on exceptions.
- Never call external network APIs inside an open SQL transaction; fetch/commit DB state before or after remote calls.
- Enable `pool_pre_ping=True` on `create_async_engine` and consider deploying PgBouncer in transaction pooling mode if worker concurrency exceeds `max_connections`.
- If a recent pool configuration release (`v2.18.4`) triggered the regression, roll back the pool settings or restore `pool_size=10`, `max_overflow=20` with bounded `statement_timeout`.

## Post-Fix Verification
- Monitor checked-out connections in `pg_stat_activity` for 10 minutes after deployment to ensure `idle in transaction` count stays near zero.
- Confirm p99 checkout endpoint latency drops back below 250 ms and `QueuePool` wait timeouts stop appearing in `service_logs`.

