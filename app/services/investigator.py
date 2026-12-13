import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from google.genai import types
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp_server.server import (
    get_logs_by_request_id,
    get_recent_deployments,
    get_service_error_stats,
    mcp,
)
from app.models import Incident
from app.services.embeddings import EmbeddingService, RerankerService
from app.services.llm_client import GeminiClient
from app.services.search import SearchResult, hybrid_search, rerank_results

logger = logging.getLogger("nightwatch.investigator")

SYSTEM_INSTRUCTION = (
    "You are NightWatch, a senior on-call SRE diagnosing production backend incidents. "
    "Use the available diagnostic tools to gather real logs, error counts, and recent "
    "deployments before concluding. Never invent logs, metrics, or runbook sections. "
    "If no runbook chunks were found, set runbook_reference to null and rely on live "
    "evidence. If evidence is incomplete, set confidence to LOW and list concrete manual "
    "verification steps."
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
    return await rerank_results(
        query_text=query_text,
        candidates=candidates,
        reranker=reranker,
        top_k=3,
    )


def _build_initial_prompt(
    incident: Incident,
    runbook_chunks: list[SearchResult],
) -> str:
    if runbook_chunks:
        rag_block = "\n\n".join(
            f"[Runbook chunk #{idx} | section={chunk.section_header or 'General'}]\n{chunk.content}"
            for idx, chunk in enumerate(runbook_chunks, start=1)
        )
    else:
        rag_block = "No relevant runbook chunks found."

    return (
        f"Incident ID: {incident.id}\n"
        f"Service: {incident.service_name}\n"
        f"Request ID: {incident.request_id or 'N/A'}\n"
        f"Exception: {incident.exception_type}\n"
        f"Message: {incident.error_message}\n"
        f"Traceback:\n{incident.traceback_text}\n\n"
        f"Retrieved Runbook Context:\n{rag_block}\n\n"
        "Investigate this incident. Call diagnostic tools if you need live logs, error stats, "
        "or recent deployments."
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
    prompt = _build_initial_prompt(incident, runbook_chunks)
    gemini_tools = await _load_gemini_tools()

    rag_trace = [
        {
            "chunk_id": str(chunk.chunk_id),
            "section_header": chunk.section_header or "General",
            "score": round(float(chunk.score), 4),
            "preview": chunk.content[:320],
        }
        for chunk in runbook_chunks
    ]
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
