from __future__ import annotations

from typing import AsyncIterator

from ollama_lawyer.services.security import sanitize_search_query
from ollama_lawyer.workflows.base import SSEEvent, WorkflowRunner


async def run_legal_position(
    runner: WorkflowRunner,
    *,
    prompt: str,
    folder_ids: list[str] | None = None,
    document_ids: list[str] | None = None,
    session_id: str | None = None,
    model_override: str | None = None,
    web_search_enabled: bool = True,
    title: str | None = None,
) -> AsyncIterator[SSEEvent]:
    """Mode 1: Build a legal position with RF norms, court practice, risks, and counter-arguments."""
    base_q = sanitize_search_query(prompt, max_chars=110)
    queries = [f"{base_q} норма права ГК РФ", f"{base_q} судебная практика ВС РФ"]
    async for ev in runner.execute_standard_workflow(
        mode="legal_position",
        user_prompt=prompt,
        title=title or f"Правовая позиция: {prompt[:50]}",
        folder_ids=folder_ids,
        document_ids=document_ids,
        session_id=session_id,
        model_override=model_override,
        web_search_enabled=web_search_enabled,
        prefer_court_domains=True,
        web_query_hints=queries,
        request_payload={"prompt": prompt, "folder_ids": folder_ids or [], "document_ids": document_ids or []},
    ):
        yield ev
