import uuid
from typing import Literal

from arq.connections import ArqRedis
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.webhooks import get_arq_pool
from app.database import get_db
from app.models import Document, Incident, ServiceLog
from app.schemas.document import DocumentAcceptedResponse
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


@router.post(
    "/{incident_id}/postmortem",
    response_model=DocumentAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_incident_postmortem(
    incident_id: uuid.UUID,
    session: AsyncSession = Depends(get_db),
    arq_pool: ArqRedis = Depends(get_arq_pool),
) -> DocumentAcceptedResponse:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")

    if not isinstance(incident.ai_report, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incident has no completed AI report yet",
        )

    logs: list[ServiceLog] = []
    if incident.request_id:
        logs_stmt = (
            select(ServiceLog)
            .where(ServiceLog.request_id == incident.request_id)
            .order_by(ServiceLog.created_at.asc(), ServiceLog.id.asc())
            .limit(20)
        )
        logs = list((await session.execute(logs_stmt)).scalars().all())

    report = incident.ai_report
    summary = str(report.get("summary") or incident.error_message)
    root_cause = str(report.get("root_cause") or "Pending root cause confirmation.")
    confidence = str(report.get("confidence") or "UNKNOWN")
    steps = report.get("remediation_steps") or []
    evidence = report.get("evidence_logs") or []

    log_lines = [
        f"- `[{entry.created_at:%Y-%m-%d %H:%M:%S} UTC]` **{entry.level}** `{entry.service_name}`: {entry.message}"
        for entry in logs
    ]
    if not log_lines and evidence:
        log_lines = [f"- `{line}`" for line in evidence]
    if not log_lines:
        log_lines = ["- No correlated service logs were captured."]

    step_lines = [f"{idx}. {step}" for idx, step in enumerate(steps, start=1)] or [
        "1. Review service configuration and upstream dependencies."
    ]

    title = f"Postmortem: {incident.service_name} ({incident.exception_type}) [{str(incident.id)[:8]}]"
    markdown = "\n".join(
        [
            f"# {title}",
            "",
            "## Incident Overview",
            f"- **Incident ID:** `{incident.id}`",
            f"- **Service:** `{incident.service_name}`",
            f"- **Exception:** `{incident.exception_type}`",
            f"- **Request ID:** `{incident.request_id or 'N/A'}`",
            f"- **Confidence:** `{confidence}`",
            f"- **Summary:** {summary}",
            "",
            "## Root Cause Analysis",
            root_cause,
            "",
            "## Correlated Logs & Evidence",
            *log_lines,
            "",
            "## Remediation & Action Items",
            *step_lines,
            "",
        ]
    )

    doc = Document(
        title=title,
        source_type="postmortem",
        raw_content=markdown,
        status="PENDING",
    )
    session.add(doc)
    await session.commit()

    job = await arq_pool.enqueue_job("ingest_document_task", str(doc.id))
    return DocumentAcceptedResponse(
        document_id=doc.id,
        task_id=job.job_id if job else None,
        status=doc.status,
    )
