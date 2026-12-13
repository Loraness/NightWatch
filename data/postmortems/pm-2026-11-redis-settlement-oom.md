# Postmortem: Payment Worker Redis OOM Incident (v1.9.2)

## Incident Summary
On 2026-11-25 at 01:50 UTC, `payment-worker` settlement batches began failing with `redis.exceptions.ResponseError: OOM command not allowed when used memory > 'maxmemory'` shortly after release `v1.9.2`.

## Timeline
- **01:50 UTC:** Release `v1.9.2` switched cache batching to Redis pipelines.
- **01:58 UTC:** Redis memory reached `512MB` (`maxmemory`), rejecting new `SET` operations while read commands remained operational.
- **02:07 UTC:** SRE scanned key prefixes and identified thousands of settlement idempotency keys created with `TTL = -1`.

## Root Cause
The refactored pipeline helper omitted the `ex=86400` expiration argument on `redis.set(key, "1")`, causing unbounded key growth until `maxmemory` was exhausted.

## Action Items
- Restore `ex=86400` on all settlement deduplication keys and add a unit test asserting non-negative TTL.
- Purge orphaned keys via `SCAN` + non-blocking `UNLINK` instead of `DEL`.
- Separate ephemeral cache Redis instances from ARQ broker Redis to prevent cache saturation from stalling background queues.
