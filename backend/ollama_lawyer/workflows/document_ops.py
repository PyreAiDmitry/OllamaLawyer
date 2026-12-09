from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, AsyncIterator

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.services.citation_verifier import verify_response
from ollama_lawyer.services.docx_tools import (
    RedlineEdit,
    apply_track_changes_docx,
    extract_anchored_blocks,
    extract_template_placeholders,
    generate_from_template_docx,
)
from ollama_lawyer.services.legal_references import get_builtin_references
from ollama_lawyer.workflows.base import SSEEvent, WorkflowRunner
from ollama_lawyer.workflows.prompts import MODE_SYSTEM_PROMPTS, parse_resilient_structured_output


def _group_blocks_for_map_reduce(blocks: list[dict[str, str]], char_budget: int) -> list[list[dict[str, str]]]:
    groups: list[list[dict[str, str]]] = []
    cur: list[dict[str, str]] = []
    cur_len = 0
    for b in blocks:
        line_len = len(b["anchor_id"]) + len(b["text"]) + 6
        if cur and cur_len + line_len > char_budget:
            groups.append(cur)
            cur = []
            cur_len = 0
        cur.append(b)
        cur_len += line_len
    if cur:
        groups.append(cur)
    return groups


async def run_document_review(
    runner: WorkflowRunner,
    *,
    document_id: str,
    instructions: str = "Проверь договор на ошибки, противоречия, нечёткие формулировки и риски.",
    folder_ids: list[str] | None = None,
    session_id: str | None = None,
    model_override: str | None = None,
    web_search_enabled: bool = False,
    section_char_budget: int | None = None,
    title: str | None = None,
) -> AsyncIterator[SSEEvent]:
    """Mode 2A: Section-by-section map-reduce contract review producing anchored RedlineEdits."""
    doc = runner.repo.get_document(document_id)
    if not doc:
        yield SSEEvent(event="error", data={"message": "Документ для проверки не найден."})
        return

    settings = runner.repo.get_settings()
    offline_mode = bool(settings.get("offline_mode", False))
    model_name = model_override or str(settings.get("default_model", runner.config.default_model))
    embedding_model = str(settings.get("embedding_model", runner.config.embedding_model))
    num_ctx = int(settings.get("default_num_ctx", runner.config.default_num_ctx))
    # Reserve half of num_ctx for prompt/sources/output (~3 chars per Russian token)
    budget = section_char_budget or max(3000, int(num_ctx * 1.3))

    orig_path = Path(doc["original_path"]) if doc.get("original_path") else None
    doc_chunks = runner.repo.list_chunks(document_id=document_id)
    plain_fallback = "\n\n".join(c["content"] for c in doc_chunks)
    blocks = extract_anchored_blocks(orig_path, plain_fallback)
    if not blocks:
        yield SSEEvent(event="error", data={"message": "Не удалось извлечь текст документа для проверки."})
        return

    active_folder_ids = folder_ids if folder_ids is not None else ([doc["folder_id"]] if doc.get("folder_id") else [])
    sess = (
        runner.repo.get_session(session_id)
        if session_id and runner.repo.get_session(session_id)
        else runner.repo.create_session(
            mode="doc_review",
            title=title or f"Проверка: {doc['title']}",
            folder_ids=active_folder_ids,
            model_name=model_name,
            web_search_enabled=web_search_enabled and not offline_mode,
        )
    )
    assert sess is not None
    sid = sess["id"]
    runner.repo.add_message(
        sid,
        role="user",
        content_markdown=f"Проверить документ «{doc['title']}»: {instructions}",
        request_payload={"document_id": document_id, "instructions": instructions, "folder_ids": active_folder_ids},
        model_name=model_name,
    )

    cancel_event = runner.register_cancel(sid)
    try:
        from ollama_lawyer.services.security import OfflineBlockedError, sanitize_search_query

        groups = _group_blocks_for_map_reduce(blocks, budget)
        builtin_refs = get_builtin_references("doc_review")
        extra_sources: list[dict[str, Any]] = [
            {
                "title": doc["title"],
                "locator": f"блоки {groups[0][0]['anchor_id']}–{groups[-1][-1]['anchor_id']}",
                "quote": "\n".join(f"[{b['anchor_id']}] {b['text']}" for b in blocks[:8])[:1400],
                "origin": "local_doc",
                "document_id": document_id,
                "url": None,
            }
        ]
        if doc.get("metadata", {}).get("has_existing_revisions"):
            revs = doc["metadata"].get("existing_revisions") or []
            rev_summary = "; ".join(f"{r.get('type')}: «{r.get('text')}»" for r in revs[:10])
            extra_sources.append(
                {
                    "title": f"{doc['title']} — входящие правки контрагента",
                    "locator": "Track Changes исходника",
                    "quote": rev_summary[:1200],
                    "origin": "local_doc",
                    "document_id": document_id,
                    "url": None,
                }
            )

        # Include Smart Folder notes and RAG context from selected folders (I5)
        for fid in active_folder_ids:
            folder = runner.repo.get_folder(fid)
            if folder and (folder.get("notes_markdown") or "").strip():
                extra_sources.append(
                    {
                        "title": f"Заметки папки «{folder['name']}»",
                        "locator": "notes.md",
                        "quote": folder["notes_markdown"].strip()[:1400],
                        "origin": "local_doc",
                        "document_id": None,
                        "url": None,
                    }
                )

        rag_result = None
        if active_folder_ids:
            rag_result = await runner.retriever.search(
                f"{doc['title']} {instructions}",
                folder_ids=active_folder_ids,
                top_k=5,
                embedding_model=embedding_model,
            )

        web_results = []
        executed_queries: list[str] = []
        if web_search_enabled and not offline_mode:
            yield SSEEvent(
                event="status",
                data={"stage": "web_search", "message": "Проверяю актуальные нормы ГК РФ для договора…", "session_id": sid},
            )
            try:
                web_q = sanitize_search_query(f"{doc['title']} {instructions}", max_chars=110)
                web_results, executed_queries = await runner.searcher.search_legal(
                    [f"{web_q} ГК РФ договор"],
                    offline_mode=offline_mode,
                    prefer_court_domains=False,
                    max_results=4,
                )
            except OfflineBlockedError:
                web_results, executed_queries = [], []

        registry = runner.build_source_registry(
            rag_result=rag_result,
            web_results=web_results,
            builtin_refs=builtin_refs,
            extra_sources=extra_sources,
        )
        sources_txt = runner.format_sources_for_prompt(registry)

        all_markdown_parts: list[str] = []
        all_edits: list[dict[str, Any]] = []
        seen_edit_keys: set[tuple[str, str]] = set()
        edit_counter = 0

        for idx, grp in enumerate(groups, start=1):
            if cancel_event.is_set():
                break
            yield SSEEvent(
                event="status",
                data={
                    "stage": "reviewing",
                    "message": f"Проверяю часть {idx} из {len(groups)} документа «{doc['title']}»…",
                    "session_id": sid,
                },
            )
            section_text = "\n".join(f"[{b['anchor_id']}] {b['text']}" for b in grp)
            messages = [
                {"role": "system", "content": MODE_SYSTEM_PROMPTS["doc_review"]},
                {
                    "role": "user",
                    "content": (
                        f"ИНСТРУКЦИЯ ПОЛЬЗОВАТЕЛЯ:\n{instructions}\n\n"
                        f"ФРАГМЕНТ ДОКУМЕНТА (часть {idx}/{len(groups)}):\n{section_text}\n\n"
                        f"СПРАВОЧНЫЕ ИСТОЧНИКИ:\n{sources_txt}"
                    ),
                },
            ]

            part_tokens: list[str] = []
            stream_err = False
            async for ev in runner.stream_llm_with_heartbeats(
                model=model_name, messages=messages, num_ctx=num_ctx, cancel_event=cancel_event
            ):
                if ev.event == "token":
                    part_tokens.append(ev.data["text"])
                elif ev.event == "error":
                    stream_err = True
                yield ev
            if stream_err:
                return

            raw_part = "".join(part_tokens)
            clean_part, parsed_json = parse_resilient_structured_output(raw_part)
            if clean_part:
                all_markdown_parts.append(clean_part)

            for raw_edit in (parsed_json or {}).get("edits") or []:
                if not isinstance(raw_edit, dict):
                    continue
                anchor_str = str(raw_edit.get("anchor_id") or "").strip()
                quote_str = str(raw_edit.get("target_quote") or "").strip()
                dedup_key = (anchor_str.upper(), quote_str.lower())
                if dedup_key in seen_edit_keys:
                    continue
                seen_edit_keys.add(dedup_key)
                edit_counter += 1
                # Always assign strictly unique sequential IDs so map-reduce sections never collide (I6)
                all_edits.append(
                    RedlineEdit(
                        id=f"E{edit_counter}",
                        anchor_id=anchor_str,
                        target_quote=quote_str,
                        replacement_text=str(raw_edit.get("replacement_text") or ""),
                        comment=str(raw_edit.get("comment") or ""),
                        risk_level=str(raw_edit.get("risk_level") or "medium").lower(),
                        legal_basis=str(raw_edit.get("legal_basis") or ""),
                        citations=[str(x) for x in (raw_edit.get("citations") or [])],
                        comment_only=bool(raw_edit.get("comment_only", False)),
                    ).to_dict()
                )

            if idx < len(groups):
                yield SSEEvent(event="token", data={"text": "\n\n"})

        combined_md = "\n\n".join(all_markdown_parts).strip()
        structured = {
            "document_id": document_id,
            "document_title": doc["title"],
            "sections_analyzed": len(groups),
            "edits": all_edits,
            "existing_revisions": doc.get("metadata", {}).get("existing_revisions") or [],
        }
        yield SSEEvent(event="structured", data=structured)

        report = verify_response(combined_md, registry)
        citations_out = [c.to_dict() for c in report.citations] or [
            {
                "id": s["id"], "title": s["title"], "locator": s["locator"], "quote": s["quote"],
                "origin": s["origin"], "document_id": s.get("document_id"), "url": s.get("url"),
                "verified": True, "warning": s.get("warning"), "source_deleted": False,
            }
            for s in registry
        ]
        verification_dict = {
            "citations": citations_out,
            "unverified_claims": report.unverified_claims,
            "grounded_ratio": report.grounded_ratio,
            "web_queries": executed_queries,
            "reindex_required": bool(rag_result and rag_result.reindex_required),
        }
        yield SSEEvent(event="verification", data=verification_dict)

        saved = runner.repo.add_message(
            sid,
            role="assistant",
            content_markdown=combined_md,
            structured_result=structured,
            citations=citations_out,
            verification=verification_dict,
            web_queries=executed_queries,
            model_name=model_name,
        )
        yield SSEEvent(
            event="done",
            data={"session_id": sid, "message_id": saved["id"], "cancelled": cancel_event.is_set()},
        )
    finally:
        runner.clear_cancel(sid)


def export_redlined_docx(
    repo: Repository,
    config: AppConfig,
    *,
    session_id: str,
    selected_edit_ids: list[str] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Generates a .docx with OOXML Track Changes for the user-selected subset of proposed edits."""
    msgs = repo.list_messages(session_id)
    review_msg = None
    for m in reversed(msgs):
        sr = m.get("structured_result") or {}
        if "edits" in sr and sr.get("document_id"):
            review_msg = m
            break
    if not review_msg:
        raise ValueError("В сессии не найдены предложенные правки для экспорта в .docx.")

    sr = review_msg["structured_result"]
    doc = repo.get_document(sr["document_id"])
    raw_edits = sr.get("edits") or []
    if selected_edit_ids is not None:
        allow = set(selected_edit_ids)
        raw_edits = [e for e in raw_edits if e.get("id") in allow]

    edits = [
        RedlineEdit(
            id=str(e.get("id", "")),
            anchor_id=str(e.get("anchor_id", "")),
            target_quote=str(e.get("target_quote", "")),
            replacement_text=str(e.get("replacement_text", "")),
            comment=str(e.get("comment", "")),
            risk_level=str(e.get("risk_level", "medium")),
            legal_basis=str(e.get("legal_basis", "")),
            citations=[str(x) for x in (e.get("citations") or [])],
            comment_only=bool(e.get("comment_only", False)),
        )
        for e in raw_edits
    ]

    orig_path = Path(doc["original_path"]) if doc and doc.get("original_path") else None
    fallback_text = "\n\n".join(c["content"] for c in repo.list_chunks(document_id=sr["document_id"])) if doc else ""
    out_path = config.exports_dir / f"redline_{session_id[:8]}_{uuid.uuid4().hex[:6]}.docx"
    stats = apply_track_changes_docx(orig_path, fallback_text, edits, out_path)
    return out_path, stats


async def run_document_draft(
    runner: WorkflowRunner,
    *,
    instructions: str,
    template_document_id: str | None = None,
    placeholder_values: dict[str, str] | None = None,
    folder_ids: list[str] | None = None,
    document_ids: list[str] | None = None,
    session_id: str | None = None,
    model_override: str | None = None,
    web_search_enabled: bool = False,
    title: str | None = None,
) -> AsyncIterator[SSEEvent]:
    """Mode 2B: Draft a new .docx from a Smart Folder template (placeholder fill or adaptive sample)."""
    tpl_doc = runner.repo.get_document(template_document_id) if template_document_id else None
    tpl_path = Path(tpl_doc["original_path"]) if tpl_doc and tpl_doc.get("original_path") else None
    placeholders: list[str] = []
    tpl_text = ""

    if tpl_doc:
        if tpl_path and tpl_path.exists() and tpl_path.suffix.lower() == ".docx":
            placeholders = extract_template_placeholders(tpl_path)
        tpl_chunks = runner.repo.list_chunks(document_id=tpl_doc["id"])
        tpl_text = "\n\n".join(c["content"] for c in tpl_chunks)[:4000]

    extra_ctx_parts: list[str] = []
    if tpl_doc:
        extra_ctx_parts.append(f"Выбранный шаблон: {tpl_doc['title']}")
    if placeholders:
        extra_ctx_parts.append(f"Найденные плейсхолдеры шаблона: {', '.join(placeholders)}")
    if placeholder_values:
        extra_ctx_parts.append(f"Значения, уже заданные пользователем: {placeholder_values}")
    if tpl_text:
        extra_ctx_parts.append(f"Текст шаблона/образца:\n{tpl_text}")

    extra_sources: list[dict[str, Any]] = []
    if tpl_doc and tpl_text:
        extra_sources.append(
            {
                "title": f"Шаблон: {tpl_doc['title']}",
                "locator": "шаблон документа",
                "quote": tpl_text[:1400],
                "origin": "local_doc",
                "document_id": tpl_doc["id"],
                "url": None,
            }
        )

    out_path = runner.config.exports_dir / f"draft_{uuid.uuid4().hex[:10]}.docx"
    generated_holder: dict[str, Any] = {}

    def _postprocess(structured: dict[str, Any] | None, registry: list[dict[str, Any]]) -> dict[str, Any]:
        llm_values = dict((structured or {}).get("values") or {})
        merged_values = {**llm_values, **{k: v for k, v in (placeholder_values or {}).items() if v}}
        generated_holder["merged_values"] = merged_values
        return {
            "template_document_id": template_document_id,
            "placeholders": placeholders,
            "values": merged_values,
            "generated_docx_path": str(out_path),
            "generated_docx_name": out_path.name,
        }

    collected_md: list[str] = []
    async for ev in runner.execute_standard_workflow(
        mode="doc_draft",
        user_prompt=instructions,
        title=title or f"Подготовка документа: {(tpl_doc['title'] if tpl_doc else instructions[:40])}",
        folder_ids=folder_ids or ([tpl_doc["folder_id"]] if tpl_doc and tpl_doc.get("folder_id") else []),
        document_ids=document_ids,
        session_id=session_id,
        model_override=model_override,
        web_search_enabled=web_search_enabled,
        extra_context_text="\n\n".join(extra_ctx_parts),
        extra_sources=extra_sources,
        request_payload={
            "instructions": instructions,
            "template_document_id": template_document_id,
            "placeholder_values": placeholder_values or {},
            "document_ids": document_ids or [],
        },
        structured_postprocess=_postprocess,
    ):
        if ev.event == "token":
            collected_md.append(ev.data["text"])
        if ev.event == "structured":
            clean_body, _ = parse_resilient_structured_output("".join(collected_md))
            merged = generated_holder.get("merged_values") or {}
            if tpl_path and tpl_path.exists() and tpl_path.suffix.lower() == ".docx" and placeholders:
                # If LLM returned broken/empty JSON values, include clean_body alongside template so .docx is never blank (I1)
                generate_from_template_docx(tpl_path, merged, clean_body if not merged else None, out_path)
            else:
                generate_from_template_docx(None, merged, clean_body, out_path)
        yield ev

    # If the model emitted no JSON block (non-placeholder adaptive draft), still create the .docx
    if not out_path.exists() and collected_md:
        clean_body, _ = parse_resilient_structured_output("".join(collected_md))
        if tpl_path and tpl_path.exists() and tpl_path.suffix.lower() == ".docx" and placeholders:
            generate_from_template_docx(tpl_path, placeholder_values or {}, clean_body, out_path)
        else:
            generate_from_template_docx(None, placeholder_values or {}, clean_body, out_path)
