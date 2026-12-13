# Postmortem: Billing API QueuePool Outage (v2.18.4)

## Incident Summary
On 2026-11-25 at 02:14 UTC, `billing-api` experienced a 14-minute checkout degradation immediately following deployment `v2.18.4`. Checkout requests failed with `sqlalchemy.exc.TimeoutError: QueuePool limit of size 10 overflow 20 reached` while waiting 30 seconds for free connections.

## Timeline
- **02:14 UTC:** Deployment `v2.18.4` rolled out changes to `StatementTimeout` and `asyncpg` pool tuning.
- **02:16 UTC:** Alerting detected `QueuePool checkedout=30/30` warnings across all checkout workers.
- **02:21 UTC:** On-call SRE verified via `pg_stat_activity` that 28 sessions were stuck `idle in transaction` waiting on external payment webhook verification.
- **02:28 UTC:** Rollback to `v2.18.3` completed and checkout latency returned to baseline.

## Root Cause
`create_invoice` held an open `AsyncSession` across an external HTTP call to the tax provider, combined with raised `StatementTimeout` in `v2.18.4`. Under moderate load, all 30 pooled connections (`pool_size=10`, `max_overflow=20`) remained checked out simultaneously.

## Action Items
- Move external tax/payment HTTP calls outside `async with async_session_maker()` blocks.
- Keep `pool_pre_ping=True` enabled and enforce strict `statement_timeout = 5000ms` on OLTP checkout queries.
- Add automated chaos validation in staging for `db-pool-exhaustion` before promoting billing releases.
