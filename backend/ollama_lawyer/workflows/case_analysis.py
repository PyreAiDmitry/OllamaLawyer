from __future__ import annotations

from typing import Any, AsyncIterator

from ollama_lawyer.services.diff_engine import compute_revision_diff
from ollama_lawyer.services.security import sanitize_search_query
from ollama_lawyer.workflows.base import SSEEvent, WorkflowRunner


def _reconstruct_without_overlap(chunks: list[dict[str, Any]]) -> str:
    """Rebuilds full document text from chunks while stripping overlap prefixes so V1/V2 diffs stay exact."""
    parts: list[str] = []
    for idx, ch in enumerate(chunks):
        content = str(ch.get("content") or "")
        ov = int((ch.get("metadata") or {}).get("overlap_prefix_len") or 0)
        if idx > 0 and ov > 0 and ov < len(content):
            content = content[ov:].lstrip("\n")
        if content:
            parts.append(content)
    return "\n\n".join(parts)


async def run_case_analysis(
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
    """Mode 5A: Synthesize key terms, obligations, deadlines, risks, and negotiation takeaways."""
    base_q = sanitize_search_query(prompt, max_chars=110)
    async for ev in runner.execute_standard_workflow(
        mode="case_analysis",
        user_prompt=prompt,
        title=title or f"Разбор дела: {prompt[:45]}",
        folder_ids=folder_ids,
        document_ids=document_ids,
        session_id=session_id,
        model_override=model_override,
        web_search_enabled=web_search_enabled,
        web_query_hints=[f"{base_q} риски обязательства ГК РФ"],
        request_payload={"prompt": prompt, "folder_ids": folder_ids or [], "document_ids": document_ids or []},
    ):
        yield ev


async def run_revision_diff(
    runner: WorkflowRunner,
    *,
    doc_v1_id: str,
    doc_v2_id: str,
    focus_instructions: str = "Выяви все скрытые и критичные изменения между редакциями и подготовь аргументы для переговоров.",
    session_id: str | None = None,
    model_override: str | None = None,
    web_search_enabled: bool = False,
    title: str | None = None,
) -> AsyncIterator[SSEEvent]:
    """Mode 5B: Cross-format deterministic V1 vs V2 diff + LLM legal risk classification."""
    doc1 = runner.repo.get_document(doc_v1_id)
    doc2 = runner.repo.get_document(doc_v2_id)
    if not doc1 or not doc2:
        yield SSEEvent(event="error", data={"message": "Не найдена одна из сравниваемых редакций документа."})
        return

    chunks1 = runner.repo.list_chunks(document_id=doc_v1_id)
    chunks2 = runner.repo.list_chunks(document_id=doc_v2_id)
    text1 = _reconstruct_without_overlap(chunks1)
    text2 = _reconstruct_without_overlap(chunks2)

    ocr_warn = bool((doc1.get("metadata") or {}).get("ocr_pages")) or bool(
        (doc2.get("metadata") or {}).get("ocr_pages")
    )
    diff_data = compute_revision_diff(text1, text2, ocr_warning=ocr_warn)

    # Summarize changes for LLM semantic classification
    diff_lines: list[str] = []
    for ch in diff_data["changes"][:30]:
        diff_lines.append(
            f"[{ch['id']} | эвристика={ch['heuristic_risk'].upper()} | {ch['change_type']}]\n"
            f"БЫЛО: {ch['old_text'][:400]}\n"
            f"СТАЛО: {ch['new_text'][:400]}\n"
            f"Триггеры: {', '.join(ch['risk_reasons'])}"
        )
    diff_context = "\n\n".join(diff_lines) or "Тексты обеих редакций идентичны."

    extra_sources: list[dict[str, Any]] = [
        {
            "title": f"Редакция 1: {doc1['title']}",
            "locator": "исходная редакция",
            "quote": text1[:1400],
            "origin": "local_doc",
            "document_id": doc_v1_id,
            "url": None,
        },
        {
            "title": f"Редакция 2: {doc2['title']}",
            "locator": "новая редакция",
            "quote": text2[:1400],
            "origin": "local_doc",
            "document_id": doc_v2_id,
            "url": None,
        },
    ]

    def _attach_diff(structured: dict[str, Any] | None, registry: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            **(structured or {}),
            "doc_v1": {"id": doc1["id"], "title": doc1["title"]},
            "doc_v2": {"id": doc2["id"], "title": doc2["title"]},
            "diff": diff_data,
        }

    async for ev in runner.execute_standard_workflow(
        mode="revision_diff",
        user_prompt=focus_instructions,
        title=title or f"Сравнение: {doc1['title']} vs {doc2['title']}",
        folder_ids=[],
        session_id=session_id,
        model_override=model_override,
        web_search_enabled=web_search_enabled,
        extra_context_text=f"РЕЗУЛЬТАТЫ ДЕТЕМИНИРОВАННОГО СРАВНЕНИЯ РЕДАКЦИЙ:\n{diff_context}",
        extra_sources=extra_sources,
        request_payload={"doc_v1_id": doc_v1_id, "doc_v2_id": doc_v2_id, "focus": focus_instructions},
        structured_postprocess=_attach_diff,
    ):
        yield ev
