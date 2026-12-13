import time
import uuid
from dataclasses import dataclass

from arq.connections import ArqRedis
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.webhooks import get_arq_pool, ingest_incident_alert
from app.database import get_db
from app.models import ServiceLog
from app.schemas.incident import (
    ChaosScenarioInfo,
    ChaosStormResponse,
    DedupResetResponse,
    IncidentWebhookPayload,
    IncidentWebhookResponse,
)

router = APIRouter(prefix="/chaos", tags=["chaos"])


@dataclass(frozen=True)
class ChaosScenario:
    title: str
    short_description: str
    category: str
    service_name: str
    exception_type: str
    error_message: str
    traceback_text: str
    log_entries: tuple[tuple[str, str], ...]


CHAOS_SCENARIOS: dict[str, ChaosScenario] = {
    "db-pool-exhaustion": ChaosScenario(
        title="DB Pool Exhaustion",
        short_description="Exhausts SQLAlchemy QueuePool (10+20) during checkout burst and triggers TimeoutError.",
        category="database",
        service_name="billing-api",
        exception_type="TimeoutError",
        error_message="QueuePool limit of size 10 overflow 20 reached, connection timed out, timeout 30.00",
        traceback_text=(
            'Traceback (most recent call last):\n'
            '  File "/app/billing/routes.py", line 84, in create_invoice\n'
            '    async with async_session_maker() as session:\n'
            '  File "/app/billing/repository.py", line 41, in lock_account\n'
            '    result = await session.execute(stmt)\n'
            'sqlalchemy.exc.TimeoutError: QueuePool limit of size 10 overflow 20 reached'
        ),
        log_entries=(
            ("INFO", "Incoming checkout request received for tenant_id=4821"),
            ("WARNING", "SQLAlchemy QueuePool checkedout=30/30, waiting for free connection"),
            ("ERROR", "TimeoutError: QueuePool limit of size 10 overflow 20 reached after 30.0s"),
        ),
    ),
    "external-api-429": ChaosScenario(
        title="Upstream 429 Quota",
        short_description="Simulates upstream Gemini RPM quota exhaustion with failed retry attempts.",
        category="external-api",
        service_name="auth-service",
        exception_type="APIError",
        error_message="HTTP 429 RESOURCE_EXHAUSTED: Gemini upstream RPM quota exceeded",
        traceback_text=(
            'Traceback (most recent call last):\n'
            '  File "/app/auth/risk_scorer.py", line 112, in score_login\n'
            '    resp = await llm_client.generate_content(prompt)\n'
            'google.genai.errors.APIError: 429 RESOURCE_EXHAUSTED'
        ),
        log_entries=(
            ("INFO", "Scoring suspicious login burst from ASN-19402"),
            ("WARNING", "Upstream Gemini API returned 429; retry attempt 1/3 failed"),
            ("ERROR", "APIError 429 RESOURCE_EXHAUSTED: all retry attempts exhausted"),
        ),
    ),
    "redis-oom": ChaosScenario(
        title="Redis OOM",
        short_description="Simulates Redis maxmemory saturation caused by cache keys written without TTL.",
        category="cache",
        service_name="payment-worker",
        exception_type="ResponseError",
        error_message="OOM command not allowed when used memory > 'maxmemory'",
        traceback_text=(
            'Traceback (most recent call last):\n'
            '  File "/app/payments/dedup.py", line 29, in mark_processed\n'
            '    await redis.set(key, "1")\n'
            'redis.exceptions.ResponseError: OOM command not allowed when used memory > maxmemory'
        ),
        log_entries=(
            ("INFO", "Processing settlement batch_id=99104 with 250 items"),
            ("WARNING", "Redis used_memory=511.9MB approaching maxmemory=512MB, keys without TTL detected"),
            ("ERROR", "ResponseError: OOM command not allowed when used memory > 'maxmemory'"),
        ),
    ),
    "pg-deadlock": ChaosScenario(
        title="PostgreSQL Deadlock",
        short_description="Simulates concurrent multi-SKU FOR UPDATE lock ordering deadlock (SQLSTATE 40P01).",
        category="database",
        service_name="orders-service",
        exception_type="DBAPIError",
        error_message="DeadlockDetectedError (SQLSTATE 40P01): deadlock detected while updating inventory_locks",
        traceback_text=(
            'Traceback (most recent call last):\n'
            '  File "/app/orders/checkout.py", line 118, in confirm_order\n'
            '    await reserve_stock(session, order.items)\n'
            '  File "/app/orders/inventory.py", line 63, in reserve_stock\n'
            '    await session.execute(stmt)\n'
            'asyncpg.exceptions.DeadlockDetectedError: deadlock detected (SQLSTATE 40P01)'
        ),
        log_entries=(
            ("INFO", "Reserving multi-SKU order batch for sku_ids=[88412, 88409]"),
            ("WARNING", "Concurrent transaction blocked on SELECT ... FOR UPDATE for sku_id=88412"),
            ("ERROR", "DBAPIError SQLSTATE 40P01: deadlock detected while updating inventory_locks"),
        ),
    ),
}


async def trigger_chaos_scenario(
    scenario_key: str,
    request_id: str,
    session: AsyncSession,
    redis: ArqRedis,
) -> IncidentWebhookResponse:
    scenario = CHAOS_SCENARIOS[scenario_key]
    service_logs = [
        ServiceLog(
            request_id=request_id,
            service_name=scenario.service_name,
            level=level,
            message=message,
        )
        for level, message in scenario.log_entries
    ]
    session.add_all(service_logs)
    await session.commit()
    payload = IncidentWebhookPayload(
        service_name=scenario.service_name,
        request_id=request_id,
        exception_type=scenario.exception_type,
        error_message=scenario.error_message,
        traceback_text=scenario.traceback_text,
    )
    return await ingest_incident_alert(payload=payload, session=session, redis=redis)


@router.get("/scenarios", response_model=list[ChaosScenarioInfo])
async def list_chaos_scenarios() -> list[ChaosScenarioInfo]:
    return [
        ChaosScenarioInfo(
            key=key,
            title=scenario.title,
            short_description=scenario.short_description,
            category=scenario.category,
            service_name=scenario.service_name,
            exception_type=scenario.exception_type,
        )
        for key, scenario in CHAOS_SCENARIOS.items()
    ]


@router.post("/storm/{scenario_key}", response_model=ChaosStormResponse)
async def chaos_storm(
    scenario_key: str,
    count: int = Query(default=20, ge=1, le=50),
    session: AsyncSession = Depends(get_db),
    redis: ArqRedis = Depends(get_arq_pool),
) -> ChaosStormResponse:
    scenario = CHAOS_SCENARIOS.get(scenario_key)
    if scenario is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown chaos scenario")

    started_at = time.perf_counter()
    storm_id = uuid.uuid4().hex[:8]
    request_ids = [f"storm-{storm_id}-{idx:02d}" for idx in range(1, count + 1)]

    # Persist correlated service logs before dispatching alerts so error stats reflect the full storm.
    log_rows: list[ServiceLog] = []
    for idx, req_id in enumerate(request_ids):
        if idx == 0:
            entries = scenario.log_entries
        else:
            entries = (("ERROR", f"Storm event #{idx + 1}: {scenario.error_message}"),)
        for level, message in entries:
            log_rows.append(
                ServiceLog(
                    request_id=req_id,
                    service_name=scenario.service_name,
                    level=level,
                    message=message,
                )
            )
    session.add_all(log_rows)
    await session.commit()

    queued = 0
    deduplicated = 0
    first_incident_id: uuid.UUID | None = None
    fingerprint = ""

    for req_id in request_ids:
        payload = IncidentWebhookPayload(
            service_name=scenario.service_name,
            request_id=req_id,
            exception_type=scenario.exception_type,
            error_message=scenario.error_message,
            traceback_text=scenario.traceback_text,
        )
        res = await ingest_incident_alert(payload=payload, session=session, redis=redis)
        fingerprint = res.fingerprint
        if res.status == "queued":
            queued += 1
            if first_incident_id is None:
                first_incident_id = res.incident_id
        else:
            deduplicated += 1

    elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
    return ChaosStormResponse(
        scenario=scenario_key,
        service_name=scenario.service_name,
        total_sent=count,
        queued=queued,
        deduplicated=deduplicated,
        incident_id=first_incident_id,
        fingerprint=fingerprint,
        elapsed_ms=elapsed_ms,
    )


@router.post("/reset-dedup", response_model=DedupResetResponse)
async def reset_chaos_dedup(
    redis: ArqRedis = Depends(get_arq_pool),
) -> DedupResetResponse:
    keys = [key async for key in redis.scan_iter(match="dedup:incident:*")]
    cleared = 0
    if keys:
        cleared = int(await redis.delete(*keys))
    return DedupResetResponse(cleared=cleared)


@router.post(
    "/db-pool-exhaustion",
    response_model=IncidentWebhookResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def chaos_db_pool_exhaustion(
    request: Request,
    session: AsyncSession = Depends(get_db),
    redis: ArqRedis = Depends(get_arq_pool),
) -> IncidentWebhookResponse:
    req_id = getattr(request.state, "request_id", "chaos-db-pool")
    return await trigger_chaos_scenario("db-pool-exhaustion", req_id, session, redis)


@router.post(
    "/external-api-429",
    response_model=IncidentWebhookResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def chaos_external_api_429(
    request: Request,
    session: AsyncSession = Depends(get_db),
    redis: ArqRedis = Depends(get_arq_pool),
) -> IncidentWebhookResponse:
    req_id = getattr(request.state, "request_id", "chaos-api-429")
    return await trigger_chaos_scenario("external-api-429", req_id, session, redis)


@router.post(
    "/redis-oom",
    response_model=IncidentWebhookResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def chaos_redis_oom(
    request: Request,
    session: AsyncSession = Depends(get_db),
    redis: ArqRedis = Depends(get_arq_pool),
) -> IncidentWebhookResponse:
    req_id = getattr(request.state, "request_id", "chaos-redis-oom")
    return await trigger_chaos_scenario("redis-oom", req_id, session, redis)


@router.post(
    "/pg-deadlock",
    response_model=IncidentWebhookResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def chaos_pg_deadlock(
    request: Request,
    session: AsyncSession = Depends(get_db),
    redis: ArqRedis = Depends(get_arq_pool),
) -> IncidentWebhookResponse:
    req_id = getattr(request.state, "request_id", "chaos-pg-deadlock")
    return await trigger_chaos_scenario("pg-deadlock", req_id, session, redis)
