import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import Incident


class FakeDedupRedis:
    """In-memory async Redis stub implementing atomic SET NX and ARQ enqueue_job."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self.enqueue_job = AsyncMock(return_value=SimpleNamespace(job_id="job-test-1"))

    async def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        if nx and key in self._store:
            return None
        self._store[key] = value
        return True


@pytest.fixture
def fake_redis() -> FakeDedupRedis:
    return FakeDedupRedis()


@pytest.fixture
def sample_incident() -> Incident:
    return Incident(
        id=uuid.uuid4(),
        fingerprint="fp-sample-001",
        service_name="billing-api",
        request_id="req-test-42",
        exception_type="TimeoutError",
        error_message="QueuePool limit of size 10 overflow 20 reached",
        traceback_text='File "/app/billing/routes.py", line 84, in create_invoice',
        status="INVESTIGATING",
    )
