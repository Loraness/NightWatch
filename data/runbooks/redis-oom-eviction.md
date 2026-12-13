# Runbook: Redis Out-of-Memory (OOM) & Eviction Failures

## Symptoms and Error Signatures
- Exception: `redis.exceptions.ResponseError: OOM command not allowed when used memory > 'maxmemory'`.
- Logs warn `Redis used_memory=511.9MB approaching maxmemory=512MB, keys without TTL detected`.
- Write commands (`SET`, `LPUSH`, `HSET`) fail immediately in `payment-worker` while read commands continue succeeding.

## Immediate Triage Steps
1. Connect to Redis and inspect memory fragmentation and keyspace expiration stats via `INFO memory` and `MEMORY STATS`.
2. Scan a sample of keys (`redis-cli --bigkeys` or `SCAN`) to locate prefixes written without an expiration (`TTL == -1`), especially dedup or settlement batch keys.
3. Review recent `payment-worker` releases (such as `v1.9.2` cache pipeline batching) that may have dropped the `EX` argument on `redis.set(...)`.

## Root Cause and Remediation
- Enforce an explicit TTL (`ex=...`) on every idempotency, deduplication, and cache key (`await redis.set(key, "1", ex=86400)`).
- Configure an appropriate Redis eviction policy (`volatile-lru` if queue/ARQ keys must never be evicted, or isolate ARQ broker Redis from ephemeral cache Redis).
- Clean up stale unbounded keys in batches using `SCAN` + `UNLINK` (non-blocking deletion) to restore headroom below `maxmemory` without blocking the single-threaded Redis event loop.
