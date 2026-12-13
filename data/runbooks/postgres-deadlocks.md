# Runbook: PostgreSQL Deadlocks (SQLSTATE 40P01)

## Symptoms and Error Signatures
- Exception: `DeadlockDetectedError` / `DBAPIError` with `SQLSTATE 40P01: deadlock detected while updating inventory_locks`.
- Occurs when two concurrent transactions acquire row-level `SELECT ... FOR UPDATE` locks on overlapping `sku_id` rows in opposite orders.
- Commonly surfaces after batch parallelization releases such as `orders-service` `v4.2.1`.

## Immediate Triage Steps
1. Check `pg_locks` and `pg_stat_activity` for blocked `FOR UPDATE` queries on `inventory_locks`.
2. Inspect recent `orders-service` deployments (`v4.2.1` parallel batching and `v4.2.0` pessimistic row locking) via `get_recent_deployments`.
3. Correlate the failing `request_id` logs to identify the conflicting SKU IDs in the batch.

## Root Cause and Remediation
- Sort all locked primary keys deterministically (e.g., `sorted(item.sku_id for item in items)`) before issuing `SELECT ... FOR UPDATE` so every worker acquires locks in the exact same ascending order.
- Add a bounded transaction retry loop (up to 3 attempts with randomized jitter backoff) specifically for `SQLSTATE 40P01` serialization/deadlock errors.
- Keep pessimistic lock scopes as short as possible and move read-only validation before opening the locking transaction.

## Monitoring & Prevention
- Alert when `deadlocks` counter in `pg_stat_database` increases by more than 2 per minute on `orders-service`.
- Add integration concurrency tests reserving overlapping SKU sets in reversed order to catch lock-order regressions in CI.

