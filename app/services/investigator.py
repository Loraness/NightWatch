import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from google.genai import types
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp_server.server import (
    get_logs_by_request_id,
    get_recent_deployments,
    get_service_error_stats,
    mcp,
)
from app.models import Document, Incident
from app.services.embeddings import EmbeddingService, RerankerService
from app.services.llm_client import GeminiClient
from app.services.search import SearchResult, hybrid_search, rerank_results

logger = logging.getLogger("nightwatch.investigator")

MIN_RERANK_SCORE = 0.0

SYSTEM_INSTRUCTION = (
    "You are NightWatch, a senior on-call SRE diagnosing production backend incidents. "
    "Use the available diagnostic tools to gather real logs, error counts, and recent "
    "deployments before concluding. Never invent logs, metrics, or runbook sections.\n"
    "Language rules:\n"
    "- Write `summary`, `root_cause`, and `remediation_steps` in clear, concise Russian for an "
    "on-call backend engineer, keeping exact technical identifiers (exception names, SQLSTATE codes, "
    "config parameters like pool_size=10, max_overflow=20, file paths, and SQL/CLI commands) in English.\n"
    "- Keep `evidence_logs` as exact verbatim lines quoted from logs or deployment records.\n"
    "Confidence rubric:\n"
    "- Set `confidence` to HIGH only when the root cause is confirmed by BOTH a relevant runbook/postmortem "
    "source AND correlated service logs or deployment history.\n"
    "- Set `confidence` to MEDIUM when evidence is partial (e.g., correlated service logs and traceback exist, "
    "but no matching runbook/postmortem or deployment record was found).\n"
    "- Set `confidence` to LOW when telemetry is sparse or missing (no correlated logs for request_id, "
    "no matching runbook, and no deployment history); do not speculate, and list concrete manual verification steps.\n"
    "Source attribution:\n"
    "- If retrieved runbook or postmortem chunks were used, set `runbook_reference` to "
    "`<Document Title> - <Section>`. If none were retrieved or relevant, set `runbook_reference` to null."
)


class RootCauseReport(BaseModel):
    summary: str
    root_cause: str
    evidence_logs: list[str]
    remediation_steps: list[str]
    runbook_reference: str | None = None
    confidence: Literal["HIGH", "MEDIUM", "LOW"]


_TOOL_REGISTRY: dict[str, Callable[..., Awaitable[str]]] = {
    "get_logs_by_request_id": get_logs_by_request_id,
    "get_service_error_stats": get_service_error_stats,
    "get_recent_deployments": get_recent_deployments,
}


async def _load_gemini_tools() -> types.Tool:
    mcp_tools = await mcp.list_tools()
    declarations = [
        types.FunctionDeclaration(
            name=tool.name,
            description=tool.description or "",
            parameters_json_schema=tool.input_schema,
        )
        for tool in mcp_tools
    ]
    return types.Tool(function_declarations=declarations)


async def _execute_tool_call(name: str, args: dict[str, Any]) -> str:
    tool_fn = _TOOL_REGISTRY.get(name)
    if tool_fn is None:
        return f"Unknown tool '{name}'. Available tools: {', '.join(sorted(_TOOL_REGISTRY))}."
    try:
        return await tool_fn(**args)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Tool '%s' raised %s", name, exc)
        return f"Tool '{name}' failed with error: {exc}"


async def _retrieve_runbook_context(
    session: AsyncSession,
    incident: Incident,
    embedder: EmbeddingService,
    reranker: RerankerService,
) -> list[SearchResult]:
    query_text = f"{incident.service_name} {incident.exception_type} {incident.error_message}"
    vectors = await embedder.embed_texts([query_text])
    if not vectors:
        return []
    candidates = await hybrid_search(
        session=session,
        query_text=query_text,
        query_vector=vectors[0],
        candidate_limit=20,
        limit=20,
    )
    ranked = await rerank_results(
        query_text=query_text,
        candidates=candidates,
        reranker=reranker,
        top_k=3,
    )
    return [chunk for chunk in ranked if chunk.score >= MIN_RERANK_SCORE]


async def _load_document_metadata(
    session: AsyncSession,
    doc_ids: set[uuid.UUID],
) -> dict[uuid.UUID, tuple[str, str]]:
    if not doc_ids:
        return {}
    stmt = select(Document.id, Document.title, Document.source_type).where(Document.id.in_(doc_ids))
    rows = (await session.execute(stmt)).all()
    return {doc_id: (title, source_type) for doc_id, title, source_type in rows}


def _build_initial_prompt(
    incident: Incident,
    runbook_chunks: list[SearchResult],
    doc_metadata: dict[uuid.UUID, tuple[str, str]] | None = None,
) -> str:
    meta = doc_metadata or {}
    if runbook_chunks:
        blocks: list[str] = []
        for idx, chunk in enumerate(runbook_chunks, start=1):
            doc_title, source_type = meta.get(chunk.document_id, ("Knowledge Base", "runbook"))
            section = chunk.section_header or "General"
            blocks.append(
                f"[Source #{idx} | {source_type}: {doc_title} | Section: {section}]\n{chunk.content}"
            )
        rag_block = "\n\n".join(blocks)
    else:
        rag_block = "No relevant runbook or postmortem chunks found."

    return (
        f"Incident ID: {incident.id}\n"
        f"Service: {incident.service_name}\n"
        f"Request ID: {incident.request_id or 'N/A'}\n"
        f"Exception: {incident.exception_type}\n"
        f"Message: {incident.error_message}\n"
        f"Traceback:\n{incident.traceback_text}\n\n"
        f"Retrieved Knowledge Base Context:\n{rag_block}\n\n"
        "Investigate this incident. Call diagnostic tools to inspect live logs, error stats, "
        "and recent deployments before producing the final Russian RootCauseReport."
    )


async def investigate_incident_with_trace(
    session: AsyncSession,
    incident: Incident,
    llm_client: GeminiClient,
    embedder: EmbeddingService,
    reranker: RerankerService,
    max_iterations: int = 3,
) -> tuple[RootCauseReport, dict[str, Any]]:
    started_at = time.perf_counter()
    runbook_chunks = await _retrieve_runbook_context(session, incident, embedder, reranker)
    doc_metadata = await _load_document_metadata(
        session,
        {chunk.document_id for chunk in runbook_chunks},
    )
    prompt = _build_initial_prompt(incident, runbook_chunks, doc_metadata)
    gemini_tools = await _load_gemini_tools()

    rag_trace: list[dict[str, Any]] = []
    for chunk in runbook_chunks:
        doc_title, source_type = doc_metadata.get(chunk.document_id, ("Knowledge Base", "runbook"))
        rag_trace.append(
            {
                "chunk_id": str(chunk.chunk_id),
                "document_id": str(chunk.document_id),
                "document_title": doc_title,
                "source_type": source_type,
                "section_header": chunk.section_header or "General",
                "score": round(float(chunk.score), 4),
                "content": chunk.content,
                "preview": chunk.content[:320],
            }
        )
    mcp_trace: list[dict[str, Any]] = []

    contents: list[types.Content] = [
        types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    ]
    tool_config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        tools=[gemini_tools],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    final_config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        response_mime_type="application/json",
        response_schema=RootCauseReport,
    )

    iterations_used = 0
    for step in range(1, max_iterations + 1):
        response = await llm_client.generate_content(contents=contents, config=tool_config)
        if not response.function_calls:
            break
        iterations_used = step
        if response.candidates and response.candidates[0].content:
            contents.append(response.candidates[0].content)

        tool_parts: list[types.Part] = []
        for call in response.function_calls:
            tool_name = call.name or ""
            tool_args = dict(call.args or {})
            result_text = await _execute_tool_call(tool_name, tool_args)
            mcp_trace.append(
                {
                    "step": step,
                    "tool": tool_name,
                    "args": tool_args,
                    "result": result_text[:800],
                }
            )
            tool_parts.append(
                types.Part.from_function_response(
                    name=tool_name,
                    response={"result": result_text},
                )
            )
        contents.append(types.Content(role="user", parts=tool_parts))

    contents.append(
        types.Content(
            role="user",
            parts=[
                types.Part.from_text(
                    text="Produce the final RootCauseReport JSON strictly from the evidence above."
                )
            ],
        )
    )

    final_response = await llm_client.generate_content(contents=contents, config=final_config)
    report = RootCauseReport.model_validate_json(final_response.text or "{}")
    duration_ms = round((time.perf_counter() - started_at) * 1000.0, 1)
    trace: dict[str, Any] = {
        "duration_ms": duration_ms,
        "iterations": iterations_used,
        "tool_call_count": len(mcp_trace),
        "rag_chunks": rag_trace,
        "mcp_calls": mcp_trace,
    }
    return report, trace


async def investigate_incident(
    session: AsyncSession,
    incident: Incident,
    llm_client: GeminiClient,
    embedder: EmbeddingService,
    reranker: RerankerService,
    max_iterations: int = 3,
) -> RootCauseReport:
    report, _ = await investigate_incident_with_trace(
        session=session,
        incident=incident,
        llm_client=llm_client,
        embedder=embedder,
        reranker=reranker,
        max_iterations=max_iterations,
    )
    return report
