import asyncio
import time
import uuid

import asyncpg
from sqlalchemy import delete, insert

from app.config import settings
from app.database import async_session_maker
from app.models import ServiceLog

NUM_ROWS = 50_000
BATCH_SIZE = 1_000
_SERVICES = ("billing-api", "auth-service", "payment-worker")
_LEVELS = ("INFO", "WARNING", "ERROR")


def _generate_rows(count: int, run_tag: str) -> list[dict[str, str]]:
    return [
        {
            "request_id": run_tag,
            "service_name": _SERVICES[i % len(_SERVICES)],
            "level": _LEVELS[i % len(_LEVELS)],
            "message": f"Synthetic benchmark log event #{i}",
        }
        for i in range(count)
    ]


async def _cleanup(run_tag: str) -> None:
    async with async_session_maker() as session:
        await session.execute(delete(ServiceLog).where(ServiceLog.request_id == run_tag))
        await session.commit()


async def bench_single_inserts(rows: list[dict[str, str]]) -> float:
    t0 = time.perf_counter()
    async with async_session_maker() as session:
        for row in rows:
            session.add(ServiceLog(**row))
            await session.flush()
        await session.commit()
    return time.perf_counter() - t0


async def bench_batch_inserts(
    rows: list[dict[str, str]],
    batch_size: int = BATCH_SIZE,
) -> float:
    t0 = time.perf_counter()
    async with async_session_maker() as session:
        for start in range(0, len(rows), batch_size):
            batch = rows[start : start+batch_size]
            await session.execute(insert(ServiceLog), batch)
        await session.commit()
    return time.perf_counter() - t0

async def bench_copy_insert(rows: list[dict[str, str]]) -> float:
    t0 = time.perf_counter()
    records = [(r["request_id"], r["service_name"], r["level"], r["message"]) for r in rows]
    dsn = settings.async_database_url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(dsn)
    try:
        await conn.copy_records_to_table(
            "service_logs",
            records=records,
            columns=["request_id", "service_name", "level", "message"],
        )
    finally:
        await conn.close()
    return time.perf_counter() - t0

async def main() -> None:
    run_tag = f"bench-{uuid.uuid4().hex[:8]}"
    rows = _generate_rows(NUM_ROWS, run_tag)
    print(f"Benchmarking bulk insert of {NUM_ROWS:,} ServiceLog rows...\n")

    try:
        t_single = await bench_single_inserts(rows)
        await _cleanup(run_tag)

        t_batch = await bench_batch_inserts(rows, BATCH_SIZE)
        await _cleanup(run_tag)

        t_copy = await bench_copy_insert(rows)
        await _cleanup(run_tag)

        print(f"{'Method':<36} | {'Time (s)':>10} | {'Speedup':>10}")
        print("-" * 62)
        print(f"{'Single INSERT in loop (ORM flush)':<36} | {t_single:>9.2f}s | {'1.0x':>10}")
        print(f"{f'Batch Core INSERT (size={BATCH_SIZE})':<36} | {t_batch:>9.2f}s | {t_single / t_batch:>9.1f}x")
        print(f"{'PostgreSQL COPY (asyncpg)':<36} | {t_copy:>9.2f}s | {t_single / t_copy:>9.1f}x")
    finally:
        await _cleanup(run_tag)


if __name__ == "__main__":
    asyncio.run(main())
