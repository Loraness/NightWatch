import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.incident import UtcDatetime


class DocumentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    source_type: Literal["runbook", "postmortem"] = "runbook"
    raw_content: str = Field(..., min_length=1)


class DocumentAcceptedResponse(BaseModel):
    document_id: uuid.UUID
    task_id: str | None
    status: str


class DocumentStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    source_type: str
    status: str
    created_at: UtcDatetime


class DocumentListItemResponse(BaseModel):
    id: uuid.UUID
    title: str
    source_type: str
    status: str
    chunk_count: int
    created_at: UtcDatetime


class DocumentChunkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    chunk_index: int
    section_header: str | None
    content: str


class DocumentDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    source_type: str
    status: str
    raw_content: str
    created_at: UtcDatetime
    chunks: list[DocumentChunkResponse] = Field(default_factory=list)
