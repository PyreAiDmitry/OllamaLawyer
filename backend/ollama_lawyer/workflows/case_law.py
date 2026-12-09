from __future__ import annotations

from typing import Any, AsyncIterator

from ollama_lawyer.services.security import sanitize_search_query
from ollama_lawyer.workflows.base import SSEEvent, WorkflowRunner

_COURT_LABELS: dict[str, str] = {
    "arbitrazh": "арбитражный суд АС",
    "general": "суд общей юрисдикции СОЮ",
    "supreme": "Верховный Суд ВС РФ",
    "any": "судебная практика",
}


async def run_case_law(
    runner: WorkflowRunner,
    *,
    prompt: str,
    folder_ids: list[str] | None = None,
    document_ids: list[str] | None = None,
    session_id: str | None = None,
    court_type: str = "any",
    year_from: int | None = None,
    region: str = "",
    model_override: str | None = None,
    web_search_enabled: bool = True,
    title: str | None = None,
) -> AsyncIterator[SSEEvent]:
    """Mode 3: Search similar court cases (local + online RF portals) and extract holdings & links."""
    base_q = sanitize_search_query(prompt, max_chars=100)
    court_kw = _COURT_LABELS.get(court_type, "судебная практика")
    filter_bits = [court_kw]
    if year_from:
        filter_bits.append(str(year_from))
    if region.strip():
        filter_bits.append(sanitize_search_query(region, max_chars=40))

    queries = [
        f"{base_q} {' '.join(filter_bits)}",
        f"{base_q} постановление определение суд РФ",
    ]
    filter_summary = (
        f"Фильтры подбора практики: суд={court_type}, период от={year_from or 'любой'}, "
        f"регион={region or 'любой'}."
    )

    def _enrich_cases(structured: dict[str, Any] | None, registry: list[dict[str, Any]]) -> dict[str, Any]:
        cases = list((structured or {}).get("cases") or [])
        if not cases:
            # Synthesize standardized cards directly from retrieved web/local court sources
            for src in registry:
                if src.get("origin") in ("web_search", "local_doc"):
                    cases.append(
                        {
                            "case_number": src["title"][:90],
                            "court": src["locator"],
                            "date": "",
                            "holding": src["quote"][:280],
                            "url": src.get("url") or "",
                            "citations": [src["id"]],
                            "verification_status": (
                                "Только фрагмент из выдачи"
                                if src.get("warning")
                                else "Источник загружен"
                            ),
                        }
                    )
        return {"cases": cases, "filters": {"court_type": court_type, "year_from": year_from, "region": region}}

    async for ev in runner.execute_standard_workflow(
        mode="case_law",
        user_prompt=prompt,
        title=title or f"Судебная практика: {prompt[:50]}",
        folder_ids=folder_ids,
        document_ids=document_ids,
        session_id=session_id,
        model_override=model_override,
        web_search_enabled=web_search_enabled,
        prefer_court_domains=True,
        web_query_hints=queries,
        extra_context_text=filter_summary,
        request_payload={
            "prompt": prompt,
            "court_type": court_type,
            "year_from": year_from,
            "region": region,
            "document_ids": document_ids or [],
        },
        structured_postprocess=_enrich_cases,
    ):
        yield ev
