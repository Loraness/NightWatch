import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.genai import types

from app.api.webhooks import ingest_incident_alert
from app.bot.handlers import handle_close_incident
from app.models import Incident
from app.schemas.incident import IncidentWebhookPayload
from app.services.chunker import chunk_markdown
from app.services.investigator import RootCauseReport, investigate_incident
from app.services.search import SearchResult, reciprocal_rank_fusion


def test_chunk_markdown_preserves_headers_and_validates_overlap() -> None:
    markdown = "# Redis OOM\n" + ("memory limit exceeded " * 40)
    chunks = chunk_markdown(markdown, chunk_size=120, chunk_overlap=30)

    assert len(chunks) > 1
    assert all(chunk.section_header == "Redis OOM" for chunk in chunks)
    assert all(chunk.content.startswith("[Section: Redis OOM]\n") for chunk in chunks)

    with pytest.raises(ValueError):
        chunk_markdown(markdown, chunk_size=100, chunk_overlap=100)


def test_reciprocal_rank_fusion_combines_ranks_and_keeps_fts_only_chunks() -> None:
    doc_id = uuid.uuid4()
    id_vec_only = uuid.uuid4()
    id_both = uuid.uuid4()
    id_fts_only = uuid.uuid4()

    vec_results = [
        SearchResult(id_vec_only, doc_id, "H1", "vec only", 0.92),
        SearchResult(id_both, doc_id, "H2", "both lists", 0.85),
    ]
    fts_results = [
        SearchResult(id_both, doc_id, "H2", "both lists", 0.70),
        SearchResult(id_fts_only, doc_id, "H3", "fts only", 0.50),
    ]

    fused = reciprocal_rank_fusion(vec_results, fts_results, k=60, limit=5)

    assert [item.chunk_id for item in fused] == [id_both, id_vec_only, id_fts_only]
    assert fused[0].score == pytest.approx(1.0 / 62 + 1.0 / 61)


@pytest.mark.asyncio
async def test_webhook_deduplication_ignores_duplicate_storm(fake_redis) -> None:
    payload = IncidentWebhookPayload(
        service_name="billing-api",
        request_id="req-storm-1",
        exception_type="TimeoutError",
        error_message="QueuePool limit reached",
        traceback_text='File "/app/billing/repo.py", line 41, in query',
    )
    fake_session = MagicMock()
    fake_session.commit = AsyncMock()

    first = await ingest_incident_alert(payload, fake_session, fake_redis)
    second = await ingest_incident_alert(payload, fake_session, fake_redis)

    assert first.status == "queued"
    assert second.status == "duplicate_ignored"
    assert first.fingerprint == second.fingerprint
    fake_redis.enqueue_job.assert_awaited_once()
    fake_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_investigator_enforces_max_iterations_and_parses_report(
    sample_incident: Incident,
) -> None:
    report_payload = {
        "summary": "DB connection pool exhausted in billing-api",
        "root_cause": "Unclosed AsyncSession in create_invoice",
        "evidence_logs": ["v2.18.4 | feat(db): tune StatementTimeout and asyncpg pool settings"],
        "remediation_steps": ["Wrap session access in async with async_session_maker()"],
        "runbook_reference": None,
        "confidence": "HIGH",
    }
    tool_call_resp = SimpleNamespace(
        function_calls=[
            SimpleNamespace(name="get_recent_deployments", args={"service_name": "billing-api"})
        ],
        candidates=[
            SimpleNamespace(
                content=types.Content(role="model", parts=[types.Part.from_text(text="tool")])
            )
        ],
        text=None,
    )
    final_resp = SimpleNamespace(
        function_calls=[],
        candidates=[],
        text=json.dumps(report_payload),
    )

    fake_llm = SimpleNamespace(
        generate_content=AsyncMock(
            side_effect=[tool_call_resp, tool_call_resp, tool_call_resp, final_resp]
        )
    )
    fake_embedder = SimpleNamespace(embed_texts=AsyncMock(return_value=[[0.1] * 384]))
    fake_reranker = SimpleNamespace(score_pairs=AsyncMock(return_value=[]))

    with patch("app.services.investigator.hybrid_search", new=AsyncMock(return_value=[])):
        report = await investigate_incident(
            session=MagicMock(),
            incident=sample_incident,
            llm_client=fake_llm,
            embedder=fake_embedder,
            reranker=fake_reranker,
            max_iterations=3,
        )

    assert isinstance(report, RootCauseReport)
    assert report.confidence == "HIGH"
    assert report.runbook_reference is None
    assert fake_llm.generate_content.await_count == 4
    assert fake_llm.generate_content.call_args.kwargs["config"].tools is None


@pytest.mark.asyncio
async def test_bot_close_incident_updates_status_and_keyboard(
    sample_incident: Incident,
) -> None:
    sample_incident.status = "RESOLVED"

    fake_session = MagicMock()
    fake_session.get = AsyncMock(return_value=sample_incident)
    fake_session.commit = AsyncMock()
    fake_cm = MagicMock()
    fake_cm.__aenter__ = AsyncMock(return_value=fake_session)
    fake_cm.__aexit__ = AsyncMock(return_value=None)

    fake_msg = SimpleNamespace(edit_text=AsyncMock())
    fake_cb = SimpleNamespace(
        data=f"close:{sample_incident.id}",
        message=fake_msg,
        answer=AsyncMock(),
    )

    with patch("app.bot.handlers.async_session_maker", return_value=fake_cm):
        await handle_close_incident(fake_cb)

    assert sample_incident.status == "CLOSED"
    fake_session.commit.assert_awaited_once()
    fake_msg.edit_text.assert_awaited_once()
    fake_cb.answer.assert_awaited_once_with("Incident closed!")
