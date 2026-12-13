import json
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from google.genai import types

from app.api.webhooks import get_arq_pool
from app.bot.formatters import build_incident_keyboard, format_incident_card
from app.bot.notifier import notify_incident_resolved
from app.database import get_db
from app.main import app
from app.models import Document, DocumentChunk, Incident
from app.services.investigator import RootCauseReport, investigate_incident_with_trace
from app.services.search import SearchResult


def test_build_incident_keyboard_omits_chaos_and_handles_closed_state() -> None:
    inc_id = uuid.uuid4()

    open_markup = build_incident_keyboard(inc_id, "req-123", is_closed=False)
    assert open_markup is not None
    open_callbacks = [btn.callback_data for row in open_markup.inline_keyboard for btn in row]
    assert open_callbacks == [f"logs:{inc_id}", f"close:{inc_id}"]
    assert all(not (cb or "").startswith("chaos:") for cb in open_callbacks)

    closed_with_logs = build_incident_keyboard(inc_id, "req-123", is_closed=True)
    assert closed_with_logs is not None
    assert [btn.callback_data for row in closed_with_logs.inline_keyboard for btn in row] == [
        f"logs:{inc_id}"
    ]

    assert build_incident_keyboard(inc_id, None, is_closed=True) is None


def test_format_incident_card_includes_runbook_and_escapes_html(sample_incident: Incident) -> None:
    sample_incident.status = "RESOLVED"
    sample_incident.ai_report = {
        "summary": "Пул исчерпан <checkout>",
        "root_cause": "Missing async with",
        "runbook_reference": "Fixing QueuePool <v2>",
        "remediation_steps": ["Use async with async_session_maker()"],
        "confidence": "HIGH",
    }

    card = format_incident_card(sample_incident)
    assert "<b>Источник (БЗ):</b> <code>Fixing QueuePool &lt;v2&gt;</code>" in card
    assert "<b>Сводка (уверенность: Высокая):</b> Пул исчерпан &lt;checkout&gt;" in card
    assert len(card) <= 4000


@pytest.mark.asyncio
async def test_notify_incident_resolved_handles_unconfigured_success_and_error(
    sample_incident: Incident,
) -> None:
    sample_incident.status = "RESOLVED"

    with (
        patch("app.bot.notifier.settings.TELEGRAM_BOT_TOKEN", None),
        patch("app.bot.notifier.settings.TELEGRAM_CHAT_ID", None),
    ):
        assert await notify_incident_resolved(sample_incident) is False

    fake_bot = SimpleNamespace(
        send_message=AsyncMock(),
        session=SimpleNamespace(close=AsyncMock()),
    )
    with (
        patch("app.bot.notifier.settings.TELEGRAM_BOT_TOKEN", "test-token"),
        patch("app.bot.notifier.settings.TELEGRAM_CHAT_ID", "123456"),
        patch("app.bot.notifier.Bot", return_value=fake_bot),
    ):
        assert await notify_incident_resolved(sample_incident) is True
        fake_bot.send_message.assert_awaited_once()
        fake_bot.session.close.assert_awaited_once()

    failing_bot = SimpleNamespace(
        send_message=AsyncMock(side_effect=RuntimeError("network down")),
        session=SimpleNamespace(close=AsyncMock()),
    )
    with (
        patch("app.bot.notifier.settings.TELEGRAM_BOT_TOKEN", "test-token"),
        patch("app.bot.notifier.settings.TELEGRAM_CHAT_ID", "123456"),
        patch("app.bot.notifier.Bot", return_value=failing_bot),
    ):
        assert await notify_incident_resolved(sample_incident) is False
        failing_bot.session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_investigate_incident_with_trace_filters_negative_scores_and_captures_metadata(
    sample_incident: Incident,
) -> None:
    doc_id = uuid.uuid4()
    positive_chunk_id = uuid.uuid4()
    negative_chunk_id = uuid.uuid4()

    rag_positive = SearchResult(
        chunk_id=positive_chunk_id,
        document_id=doc_id,
        section_header="Root Cause and Remediation",
        content="[Section: Root Cause and Remediation]\nUse async with async_session_maker().",
        score=0.91234,
    )
    rag_negative = SearchResult(
        chunk_id=negative_chunk_id,
        document_id=doc_id,
        section_header="Unrelated Section",
        content="Irrelevant chunk.",
        score=-2.8394,
    )
    report_payload = {
        "summary": "Пул соединений БД исчерпан",
        "root_cause": "Сессия не закрывалась через async with",
        "evidence_logs": ["v2.18.4 | feat(db): tune StatementTimeout"],
        "remediation_steps": ["Использовать async with async_session_maker()"],
        "runbook_reference": "Postgres Runbook - Root Cause and Remediation",
        "confidence": "HIGH",
    }
    tool_call_resp = SimpleNamespace(
        function_calls=[
            SimpleNamespace(name="get_recent_deployments", args={"service_name": "billing-api"})
        ],
        candidates=[
            SimpleNamespace(
                content=types.Content(role="model", parts=[types.Part.from_text(text="call")])
            )
        ],
        text=None,
    )
    stop_loop_resp = SimpleNamespace(
        function_calls=[],
        candidates=[],
        text="Gathered deployment evidence.",
    )
    final_resp = SimpleNamespace(
        function_calls=[],
        candidates=[],
        text=json.dumps(report_payload),
    )

    fake_llm = SimpleNamespace(
        generate_content=AsyncMock(side_effect=[tool_call_resp, stop_loop_resp, final_resp])
    )
    fake_embedder = SimpleNamespace(embed_texts=AsyncMock(return_value=[[0.1] * 384]))
    fake_reranker = SimpleNamespace()

    doc_meta_result = MagicMock()
    doc_meta_result.all.return_value = [(doc_id, "Postgres Runbook", "runbook")]
    fake_session = MagicMock()
    fake_session.execute = AsyncMock(return_value=doc_meta_result)

    with (
        patch(
            "app.services.investigator.hybrid_search",
            new=AsyncMock(return_value=[rag_positive, rag_negative]),
        ),
        patch(
            "app.services.investigator.rerank_results",
            new=AsyncMock(return_value=[rag_positive, rag_negative]),
        ),
    ):
        report, trace = await investigate_incident_with_trace(
            session=fake_session,
            incident=sample_incident,
            llm_client=fake_llm,
            embedder=fake_embedder,
            reranker=fake_reranker,
            max_iterations=3,
        )

    assert isinstance(report, RootCauseReport)
    assert trace["iterations"] == 1
    assert trace["tool_call_count"] == 1
    assert trace["duration_ms"] >= 0
    assert len(trace["rag_chunks"]) == 1
    assert trace["rag_chunks"][0]["chunk_id"] == str(positive_chunk_id)
    assert trace["rag_chunks"][0]["document_id"] == str(doc_id)
    assert trace["rag_chunks"][0]["document_title"] == "Postgres Runbook"
    assert trace["rag_chunks"][0]["source_type"] == "runbook"
    assert trace["rag_chunks"][0]["score"] == pytest.approx(0.9123)
    assert len(trace["mcp_calls"]) == 1
    assert trace["mcp_calls"][0]["tool"] == "get_recent_deployments"
    assert "v2.18.4" in trace["mcp_calls"][0]["result"]


@pytest.mark.asyncio
async def test_web_console_assets_and_system_endpoints() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        index_res = await client.get("/")
        css_res = await client.get("/static/styles.css")
        js_res = await client.get("/static/app.js")
        status_res = await client.get("/api/v1/system/status")
        scenarios_res = await client.get("/chaos/scenarios")

    assert index_res.status_code == 200
    assert "NightWatch" in index_res.text
    assert css_res.status_code == 200
    assert js_res.status_code == 200
    assert status_res.status_code == 200
    assert "chaos_enabled" in status_res.json()
    assert scenarios_res.status_code == 200
    keys = {item["key"] for item in scenarios_res.json()}
    assert {
        "db-pool-exhaustion",
        "external-api-429",
        "redis-oom",
        "pg-deadlock",
        "webhook-read-timeout",
        "unknown-gateway-502",
    } <= keys


@pytest.mark.asyncio
async def test_chaos_storm_deduplicates_flood_to_single_incident(fake_redis) -> None:
    fake_session = MagicMock()
    fake_session.commit = AsyncMock()

    def _add_with_id(obj: object) -> None:
        if isinstance(obj, Incident) and obj.id is None:
            obj.id = uuid.uuid4()

    fake_session.add.side_effect = _add_with_id

    async def _override_db():
        yield fake_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_arq_pool] = lambda: fake_redis

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post("/chaos/storm/pg-deadlock?count=5")
    finally:
        app.dependency_overrides.clear()

    assert res.status_code == 200
    body = res.json()
    assert body["scenario"] == "pg-deadlock"
    assert body["service_name"] == "orders-service"
    assert body["total_sent"] == 5
    assert body["queued"] == 1
    assert body["deduplicated"] == 4
    assert body["incident_id"] is not None
    fake_redis.enqueue_job.assert_awaited_once()


@pytest.mark.asyncio
async def test_incidents_list_close_and_utc_serialization(sample_incident: Incident) -> None:
    sample_incident.status = "RESOLVED"
    # Simulate naive UTC timestamp returned by PostgreSQL TIMESTAMP WITHOUT TIME ZONE.
    sample_incident.created_at = datetime(2026, 12, 13, 16, 0, 0)

    counts_result = MagicMock()
    counts_result.all.return_value = [("RESOLVED", 1), ("CLOSED", 2)]

    items_scalars = MagicMock()
    items_scalars.all.return_value = [sample_incident]
    items_result = MagicMock()
    items_result.scalars.return_value = items_scalars

    fake_session = MagicMock()
    fake_session.execute = AsyncMock(side_effect=[counts_result, items_result])
    fake_session.get = AsyncMock(return_value=sample_incident)
    fake_session.commit = AsyncMock()
    fake_session.refresh = AsyncMock()

    async def _override_db():
        yield fake_session

    app.dependency_overrides[get_db] = _override_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            list_res = await client.get("/api/v1/incidents?status=open")
            close_res = await client.post(f"/api/v1/incidents/{sample_incident.id}/close")
    finally:
        app.dependency_overrides.clear()

    assert list_res.status_code == 200
    list_data = list_res.json()
    assert list_data["counts"]["open"] == 1
    assert list_data["counts"]["closed"] == 2
    assert len(list_data["items"]) == 1
    created_at_str = list_data["items"][0]["created_at"]
    assert created_at_str.endswith("Z") or created_at_str.endswith("+00:00")

    assert close_res.status_code == 200
    assert close_res.json()["status"] == "CLOSED"


@pytest.mark.asyncio
async def test_document_detail_delete_and_auto_postmortem(
    sample_incident: Incident,
    fake_redis,
) -> None:
    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    doc = Document(
        id=doc_id,
        title="Postgres Pool Runbook",
        source_type="runbook",
        raw_content="# Postgres Pool Runbook\n\n## Symptoms\nTimeoutError",
        status="READY",
        created_at=datetime(2026, 12, 13, 16, 0, 0),
    )
    chunk = DocumentChunk(
        id=chunk_id,
        document_id=doc_id,
        chunk_index=0,
        section_header="Symptoms",
        content="[Section: Symptoms]\nTimeoutError",
    )

    chunks_scalars = MagicMock()
    chunks_scalars.all.return_value = [chunk]
    chunks_result = MagicMock()
    chunks_result.scalars.return_value = chunks_scalars

    logs_scalars = MagicMock()
    logs_scalars.all.return_value = []
    logs_result = MagicMock()
    logs_result.scalars.return_value = logs_scalars

    sample_incident.status = "RESOLVED"
    sample_incident.ai_report = {
        "summary": "Исчерпан пул соединений БД",
        "root_cause": "Сессия удерживалась во время внешнего запроса",
        "evidence_logs": ["TimeoutError: QueuePool limit reached"],
        "remediation_steps": ["Закрывать сессию до внешнего HTTP-вызова"],
        "confidence": "HIGH",
    }

    fake_session = MagicMock()
    fake_session.get = AsyncMock(side_effect=[doc, doc, sample_incident])
    fake_session.execute = AsyncMock(side_effect=[chunks_result, logs_result])
    fake_session.delete = AsyncMock()
    fake_session.commit = AsyncMock()

    def _assign_doc_id(obj: object) -> None:
        if isinstance(obj, Document) and obj.id is None:
            obj.id = uuid.uuid4()

    fake_session.add.side_effect = _assign_doc_id

    async def _override_db():
        yield fake_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_arq_pool] = lambda: fake_redis

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            detail_res = await client.get(f"/api/v1/documents/{doc_id}")
            delete_res = await client.delete(f"/api/v1/documents/{doc_id}")
            pm_res = await client.post(f"/api/v1/incidents/{sample_incident.id}/postmortem")
    finally:
        app.dependency_overrides.clear()

    assert detail_res.status_code == 200
    detail_data = detail_res.json()
    assert detail_data["title"] == "Postgres Pool Runbook"
    assert len(detail_data["chunks"]) == 1
    assert detail_data["chunks"][0]["id"] == str(chunk_id)

    assert delete_res.status_code == 204
    fake_session.delete.assert_awaited_once_with(doc)

    assert pm_res.status_code == 202
    pm_data = pm_res.json()
    assert pm_data["status"] == "PENDING"
    fake_redis.enqueue_job.assert_awaited_once()
