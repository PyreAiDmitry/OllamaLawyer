from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from ollama_lawyer.api.folders import _save_upload_file
from ollama_lawyer.services.docx_tools import export_report_docx
from ollama_lawyer.services.security import SSRFError, validate_public_url
from ollama_lawyer.workflows.ad_compliance import run_ad_compliance
from ollama_lawyer.workflows.base import SSEEvent
from ollama_lawyer.workflows.case_analysis import run_case_analysis, run_revision_diff
from ollama_lawyer.workflows.case_law import run_case_law
from ollama_lawyer.workflows.document_ops import (
    export_redlined_docx,
    run_document_draft,
    run_document_review,
)
from ollama_lawyer.workflows.legal_position import run_legal_position
from ollama_lawyer.workflows.smart_folder_qa import run_smart_folder_qa

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


class WorkflowRunRequest(BaseModel):
    prompt: str = ""
    title: str | None = None
    folder_ids: list[str] = Field(default_factory=list)
    session_id: str | None = None
    model_override: str | None = None
    web_search_enabled: bool = True

    # Mode 2 (doc_review / doc_draft)
    document_id: str | None = None
    template_document_id: str | None = None
    placeholder_values: dict[str, str] = Field(default_factory=dict)

    # Mode 3 (case_law)
    court_type: str = "any"
    year_from: int | None = None
    region: str = ""

    # Mode 4 (ad_compliance)
    ad_text: str = ""
    channel: str = "internet"
    category: str = "general"
    landing_url: str | None = None
    video_url: str | None = None
    document_ids: list[str] = Field(default_factory=list)
    use_vision: bool = False

    # Mode 5 (revision_diff)
    doc_v1_id: str | None = None
    doc_v2_id: str | None = None

    # Mode 6 (smart_folder_qa)
    folder_id: str | None = None


class FollowupRequest(BaseModel):
    message: str = Field(min_length=1)
    model_override: str | None = None
    web_search_enabled: bool | None = None


class ExportDocxRequest(BaseModel):
    kind: str = "report"  # report | redline | draft
    selected_edit_ids: list[str] | None = None


class AttachUrlRequest(BaseModel):
    url: str
    source_type: str = "web_url"  # web_url | video_url
    html_mode: str = "article"
    video_mode: str = "transcript"


async def _sse_generator(events: AsyncIterator[SSEEvent]) -> AsyncIterator[str]:
    async for ev in events:
        yield ev.format_sse()


@router.post("/{mode}/run")
async def run_workflow(mode: str, body: WorkflowRunRequest, request: Request):
    runner = request.app.state.runner

    if mode == "legal_position":
        stream = run_legal_position(
            runner,
            prompt=body.prompt,
            folder_ids=body.folder_ids,
            document_ids=body.document_ids,
            session_id=body.session_id,
            model_override=body.model_override,
            web_search_enabled=body.web_search_enabled,
            title=body.title,
        )
    elif mode == "doc_review":
        if not body.document_id:
            raise HTTPException(status_code=400, detail="Укажите document_id для проверки документа.")
        stream = run_document_review(
            runner,
            document_id=body.document_id,
            instructions=body.prompt or "Проверь договор на ошибки, противоречия и риски.",
            folder_ids=body.folder_ids,
            session_id=body.session_id,
            model_override=body.model_override,
            web_search_enabled=body.web_search_enabled,
            title=body.title,
        )
    elif mode == "doc_draft":
        stream = run_document_draft(
            runner,
            instructions=body.prompt or "Подготовь документ по выбранному шаблону.",
            template_document_id=body.template_document_id,
            placeholder_values=body.placeholder_values,
            folder_ids=body.folder_ids,
            document_ids=body.document_ids,
            session_id=body.session_id,
            model_override=body.model_override,
            web_search_enabled=body.web_search_enabled,
            title=body.title,
        )
    elif mode == "case_law":
        stream = run_case_law(
            runner,
            prompt=body.prompt,
            folder_ids=body.folder_ids,
            document_ids=body.document_ids,
            session_id=body.session_id,
            court_type=body.court_type,
            year_from=body.year_from,
            region=body.region,
            model_override=body.model_override,
            web_search_enabled=body.web_search_enabled,
            title=body.title,
        )
    elif mode == "ad_compliance":
        stream = run_ad_compliance(
            runner,
            ad_text=body.ad_text or body.prompt,
            channel=body.channel,
            category=body.category,
            landing_url=body.landing_url,
            video_url=body.video_url,
            document_ids=body.document_ids,
            folder_ids=body.folder_ids,
            session_id=body.session_id,
            use_vision=body.use_vision,
            model_override=body.model_override,
            web_search_enabled=body.web_search_enabled,
            title=body.title,
        )
    elif mode == "case_analysis":
        stream = run_case_analysis(
            runner,
            prompt=body.prompt or "Разбери материалы дела: ключевые условия, сроки, риски и шаги для переговоров.",
            folder_ids=body.folder_ids,
            document_ids=body.document_ids,
            session_id=body.session_id,
            model_override=body.model_override,
            web_search_enabled=body.web_search_enabled,
            title=body.title,
        )
    elif mode == "revision_diff":
        if not body.doc_v1_id or not body.doc_v2_id:
            raise HTTPException(status_code=400, detail="Укажите doc_v1_id и doc_v2_id для сравнения редакций.")
        stream = run_revision_diff(
            runner,
            doc_v1_id=body.doc_v1_id,
            doc_v2_id=body.doc_v2_id,
            focus_instructions=body.prompt or "Выяви скрытые и критичные изменения между редакциями.",
            session_id=body.session_id,
            model_override=body.model_override,
            web_search_enabled=body.web_search_enabled,
            title=body.title,
        )
    elif mode == "smart_folder_qa":
        target_fid = body.folder_id or (body.folder_ids[0] if body.folder_ids else None)
        if not target_fid:
            raise HTTPException(status_code=400, detail="Выберите умную папку для вопроса.")
        stream = run_smart_folder_qa(
            runner,
            folder_id=target_fid,
            question=body.prompt,
            session_id=body.session_id,
            model_override=body.model_override,
            allow_web_search=body.web_search_enabled,
            persist_history=True,
            title=body.title,
        )
    else:
        raise HTTPException(status_code=400, detail=f"Неизвестный режим работы: {mode}")

    return StreamingResponse(
        _sse_generator(stream),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/sessions/{session_id}/followup")
async def run_followup(session_id: str, body: FollowupRequest, request: Request):
    runner = request.app.state.runner
    stream = runner.run_followup(
        session_id,
        body.message,
        model_override=body.model_override,
        web_search_enabled=body.web_search_enabled,
    )
    return StreamingResponse(
        _sse_generator(stream),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/sessions/{session_id}/stop")
def stop_session_generation(session_id: str, request: Request) -> dict[str, Any]:
    cancelled = request.app.state.runner.cancel_session(session_id)
    return {"session_id": session_id, "cancelled": cancelled}


@router.post("/sessions/adhoc-upload")
def upload_standalone_adhoc(
    request: Request,
    file: UploadFile = File(...),
    session_id: str | None = Form(None),
    html_mode: str = Form("article"),
) -> dict[str, Any]:
    """Uploads an ad-hoc file optionally bound to a session (or temporary draft session)."""
    repo = request.app.state.repo
    cfg = request.app.state.config
    worker = request.app.state.worker
    if session_id and not repo.get_session(session_id):
        raise HTTPException(status_code=404, detail="Сессия не найдена.")
    saved_path, safe_name = _save_upload_file(file, cfg.files_dir, cfg.max_upload_mb)
    doc = repo.create_document(
        folder_id=None,
        session_id=session_id,
        title=safe_name,
        source_type="file",
        mime_type=file.content_type or "application/octet-stream",
        original_path=str(saved_path),
        status="queued",
        metadata={"html_mode": html_mode},
    )
    worker.enqueue_document(doc["id"])
    return doc


@router.post("/sessions/adhoc-url")
def attach_standalone_adhoc_url(body: AttachUrlRequest, request: Request) -> dict[str, Any]:
    """Attaches a web or video URL before a session is started; bound to the new session on workflow run."""
    repo = request.app.state.repo
    worker = request.app.state.worker
    if repo.get_settings().get("offline_mode"):
        raise HTTPException(status_code=403, detail="Режим «Только офлайн» включён.")
    try:
        clean_url = validate_public_url(body.url)
    except SSRFError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    doc = repo.create_document(
        folder_id=None,
        session_id=None,
        title=clean_url,
        source_type=body.source_type if body.source_type in ("web_url", "video_url") else "web_url",
        mime_type="text/html" if body.source_type == "web_url" else "video/url",
        source_url=clean_url,
        status="queued",
        metadata={"html_mode": body.html_mode, "video_mode": body.video_mode},
    )
    worker.enqueue_document(doc["id"])
    return doc


@router.post("/sessions/{session_id}/attach")
def attach_file_to_session(
    session_id: str,
    request: Request,
    file: UploadFile = File(...),
    html_mode: str = Form("article"),
) -> dict[str, Any]:
    repo = request.app.state.repo
    cfg = request.app.state.config
    worker = request.app.state.worker
    if not repo.get_session(session_id):
        raise HTTPException(status_code=404, detail="Сессия не найдена.")
    saved_path, safe_name = _save_upload_file(file, cfg.files_dir, cfg.max_upload_mb)
    doc = repo.create_document(
        folder_id=None,
        session_id=session_id,
        title=safe_name,
        source_type="file",
        mime_type=file.content_type or "application/octet-stream",
        original_path=str(saved_path),
        status="queued",
        metadata={"html_mode": html_mode},
    )
    worker.enqueue_document(doc["id"])
    return doc


@router.post("/sessions/{session_id}/attach-url")
def attach_url_to_session(session_id: str, body: AttachUrlRequest, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    worker = request.app.state.worker
    if not repo.get_session(session_id):
        raise HTTPException(status_code=404, detail="Сессия не найдена.")
    if repo.get_settings().get("offline_mode"):
        raise HTTPException(status_code=403, detail="Режим «Только офлайн» включён.")
    try:
        clean_url = validate_public_url(body.url)
    except SSRFError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    doc = repo.create_document(
        folder_id=None,
        session_id=session_id,
        title=clean_url,
        source_type=body.source_type if body.source_type in ("web_url", "video_url") else "web_url",
        mime_type="text/html" if body.source_type == "web_url" else "video/url",
        source_url=clean_url,
        status="queued",
        metadata={"html_mode": body.html_mode, "video_mode": body.video_mode},
    )
    worker.enqueue_document(doc["id"])
    return doc


@router.post("/sessions/{session_id}/export-docx")
def export_session_docx(session_id: str, body: ExportDocxRequest, request: Request):
    repo = request.app.state.repo
    cfg = request.app.state.config
    sess = repo.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Сессия не найдена.")

    if body.kind == "redline":
        try:
            out_path, stats = export_redlined_docx(
                repo, cfg, session_id=session_id, selected_edit_ids=body.selected_edit_ids
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return FileResponse(
            path=str(out_path),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename=f"pravki_{session_id[:8]}.docx",
            headers={
                "X-OllamaLawyer-Applied-Inline": str(stats["applied_inline"]),
                "X-OllamaLawyer-Fallback-Summary": str(stats["fallback_summary"]),
            },
        )

    msgs = repo.list_messages(session_id)
    assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
    if not assistant_msgs:
        raise HTTPException(status_code=400, detail="В сессии ещё нет ответа для экспорта.")
    last_msg = assistant_msgs[-1]

    if body.kind == "draft":
        sr = last_msg.get("structured_result") or {}
        gen_path = sr.get("generated_docx_path")
        if gen_path and Path(gen_path).exists():
            return FileResponse(
                path=gen_path,
                media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                filename=Path(gen_path).name,
            )

    extra_tables: list[dict[str, Any]] = []
    sr = last_msg.get("structured_result") or {}
    if "diff" in sr and sr["diff"].get("changes"):
        extra_tables.append(
            {
                "title": "Сравнение редакций (выявленные изменения)",
                "headers": ["ID", "Риск", "Было (Ред. 1)", "Стало (Ред. 2)", "Причины риска"],
                "rows": [
                    [
                        c.get("id", ""),
                        c.get("heuristic_risk", ""),
                        c.get("old_text", ""),
                        c.get("new_text", ""),
                        "; ".join(c.get("risk_reasons") or []),
                    ]
                    for c in sr["diff"]["changes"]
                ],
            }
        )

    out_path = cfg.exports_dir / f"report_{session_id[:8]}_{uuid.uuid4().hex[:6]}.docx"
    export_report_docx(
        title=sess["title"],
        markdown_body=last_msg["content_markdown"],
        citations=last_msg.get("citations") or [],
        output_path=out_path,
        extra_tables=extra_tables,
    )
    return FileResponse(
        path=str(out_path),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=f"otchet_{session_id[:8]}.docx",
    )
