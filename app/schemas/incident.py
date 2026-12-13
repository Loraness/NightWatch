import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_ensure_utc)]


class IncidentWebhookPayload(BaseModel):
    service_name: str = Field(..., min_length=1, max_length=100)
    request_id: str | None = Field(default=None, max_length=64)
    exception_type: str = Field(..., min_length=1, max_length=255)
    error_message: str = Field(..., min_length=1)
    traceback_text: str = Field(..., min_length=1)


class IncidentWebhookResponse(BaseModel):
    status: Literal["queued", "duplicate_ignored"]
    fingerprint: str
    incident_id: uuid.UUID | None = None
    task_id: str | None = None


class IncidentStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fingerprint: str
    service_name: str
    request_id: str | None = None
    exception_type: str
    error_message: str
    status: str
    ai_report: dict | None
    created_at: UtcDatetime


class ServiceLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    request_id: str
    service_name: str
    level: str
    message: str
    created_at: UtcDatetime


class IncidentDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fingerprint: str
    service_name: str
    request_id: str | None
    exception_type: str
    error_message: str
    traceback_text: str
    status: str
    ai_report: dict | None
    created_at: UtcDatetime
    logs: list[ServiceLogResponse] = Field(default_factory=list)


class IncidentListCounts(BaseModel):
    open: int
    queued: int
    investigating: int
    resolved: int
    closed: int
    failed: int
    total: int


class IncidentListResponse(BaseModel):
    items: list[IncidentStatusResponse]
    counts: IncidentListCounts


class ChaosScenarioInfo(BaseModel):
    key: str
    title: str
    short_description: str
    category: str
    service_name: str
    exception_type: str


class ChaosStormResponse(BaseModel):
    scenario: str
    service_name: str
    total_sent: int
    queued: int
    deduplicated: int
    incident_id: uuid.UUID | None = None
    fingerprint: str
    elapsed_ms: float


class DedupResetResponse(BaseModel):
    cleared: int
