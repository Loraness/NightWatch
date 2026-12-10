import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from google.genai import errors

from app.services.llm_client import AsyncRateLimiter, GeminiClient


def _make_api_error(code: int) -> errors.APIError:
    return errors.APIError(code, {"error": {"message": f"HTTP {code}"}})


@pytest.mark.asyncio
async def test_sliding_window_rate_limiter_allows_burst_then_waits() -> None:
    limiter = AsyncRateLimiter(requests_per_minute=2, window_seconds=0.25)
    t0 = time.monotonic()
    await limiter.acquire()
    await limiter.acquire()
    burst_elapsed = time.monotonic() - t0

    await limiter.acquire()
    third_elapsed = time.monotonic() - t0

    assert burst_elapsed < 0.1
    assert third_elapsed >= 0.2


@pytest.mark.asyncio
async def test_gemini_retries_on_429_and_503_then_succeeds(mocker) -> None:
    client = GeminiClient(api_key="test-key", rpm_limit=0, max_retries=3)
    client._client.aio.models.generate_content = AsyncMock(side_effect=[_make_api_error(429), _make_api_error(503), SimpleNamespace(text="recovered")])
    mock_sleep = mocker.patch("app.services.llm_client.asyncio.sleep", new_callable=AsyncMock)
    result = await client.generate_text("diagnose incident")
    
    assert result == "recovered" 
    assert client._client.aio.models.generate_content.await_count == 3
    assert mock_sleep.await_count == 2


@pytest.mark.asyncio
async def test_gemini_fails_fast_on_403_without_retry(mocker) -> None:
    client = GeminiClient(api_key="test-key", rpm_limit=0, max_retries=3)
    client._client.aio.models.generate_content = AsyncMock(side_effect=_make_api_error(403))
    mock_sleep = mocker.patch("app.services.llm_client.asyncio.sleep", new_callable=AsyncMock)

    with pytest.raises(errors.APIError) as exc_info:
        await client.generate_text("diagnose incident")
    
    assert exc_info.value.code == 403
    assert client._client.aio.models.generate_content.await_count == 1
    assert mock_sleep.await_count == 0
