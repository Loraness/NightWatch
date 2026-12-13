import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Incident, ServiceLog
from app.schemas.incident import (
    IncidentDetailResponse,
    IncidentListCounts,
    IncidentListResponse,
    IncidentStatusResponse,
    ServiceLogResponse,
)

router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    status_filter: Literal["open", "closed", "all"] = Query(default="open", alias="status"),
    limit: int = Query(default=30, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
) -> IncidentListResponse:
    counts_stmt = select(Incident.status, func.count(Incident.id)).group_by(Incident.status)
    count_rows = (await session.execute(counts_stmt)).all()
    raw_counts = {str(row_status): int(row_count) for row_status, row_count in count_rows}

    queued = raw_counts.get("QUEUED", 0)
    investigating = raw_counts.get("INVESTIGATING", 0)
    resolved = raw_counts.get("RESOLVED", 0)
    closed = raw_counts.get("CLOSED", 0)
    failed = raw_counts.get("FAILED", 0)
    total = sum(raw_counts.values())
    open_count = total - closed

    stmt = select(Incident)
    if status_filter == "open":
        stmt = stmt.where(Incident.status != "CLOSED")
    elif status_filter == "closed":
        stmt = stmt.where(Incident.status == "CLOSED")

    stmt = stmt.order_by(Incident.created_at.desc()).limit(limit)
    incidents = (await session.execute(stmt)).scalars().all()

    return IncidentListResponse(
        items=[IncidentStatusResponse.model_validate(inc) for inc in incidents],
        counts=IncidentListCounts(
            open=open_count,
            queued=queued,
            investigating=investigating,
            resolved=resolved,
            closed=closed,
            failed=failed,
            total=total,
        ),
    )


@router.get("/{incident_id}", response_model=IncidentDetailResponse)
async def get_incident_detail(
    incident_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
) -> IncidentDetailResponse:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")

    logs: list[ServiceLog] = []
    if incident.request_id:
        logs_stmt = (
            select(ServiceLog)
            .where(ServiceLog.request_id == incident.request_id)
            .order_by(ServiceLog.created_at.asc(), ServiceLog.id.asc())
            .limit(100)
        )
        logs = list((await session.execute(logs_stmt)).scalars().all())

    return IncidentDetailResponse(
        id=incident.id,
        fingerprint=incident.fingerprint,
        service_name=incident.service_name,
        request_id=incident.request_id,
        exception_type=incident.exception_type,
        error_message=incident.error_message,
        traceback_text=incident.traceback_text,
        status=incident.status,
        ai_report=incident.ai_report,
        created_at=incident.created_at,
        logs=[ServiceLogResponse.model_validate(entry) for entry in logs],
    )


@router.post("/{incident_id}/close", response_model=IncidentStatusResponse)
async def close_incident(
    incident_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
) -> IncidentStatusResponse:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")

    if incident.status != "CLOSED":
        incident.status = "CLOSED"
        await session.commit()
        await session.refresh(incident)

    return IncidentStatusResponse.model_validate(incident)
