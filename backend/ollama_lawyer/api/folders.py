from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ollama_lawyer.services.docx_tools import extract_template_placeholders
from ollama_lawyer.services.security import (
    OfflineBlockedError,
    SSRFError,
    UnsafeArchiveError,
    generate_share_token,
    validate_public_url,
)
from ollama_lawyer.workflows.smart_folder_qa import (
    export_smart_folder_package,
    import_smart_folder_package,
)

router = APIRouter(prefix="/api/folders", tags=["folders"])


class FolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    notes_markdown: str = ""


class FolderUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    notes_markdown: str | None = None


class UrlAddRequest(BaseModel):
    url: str
    title: str | None = None
    html_mode: str = "article"


class VideoUrlAddRequest(BaseModel):
    url: str
    title: str | None = None
    video_mode: str = "transcript"


class DocumentPatchRequest(BaseModel):
    is_template: bool | None = None
    title: str | None = None


class MoveDocumentRequest(BaseModel):
    target_folder_id: str


class ShareCreateRequest(BaseModel):
    access_level: str = "read"  # read | qa
    allow_file_download: bool = False
    expires_at: str | None = None


def _save_upload_file(upload: UploadFile, dest_dir: Path, max_mb: int) -> tuple[Path, str]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(upload.filename or "document.bin").name
    target = dest_dir / f"{uuid.uuid4().hex[:12]}_{safe_name}"
    max_bytes = max_mb * 1024 * 1024
    total = 0
    with open(target, "wb") as out:
        while True:
            chunk = upload.file.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                out.close()
                target.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail=f"Файл превышает лимит {max_mb} МБ.")
            out.write(chunk)
    return target, safe_name


@router.get("")
def list_folders(request: Request) -> list[dict[str, Any]]:
    return request.app.state.repo.list_folders()


@router.post("")
def create_folder(body: FolderCreate, request: Request) -> dict[str, Any]:
    return request.app.state.repo.create_folder(
        name=body.name.strip(),
        description=body.description,
        tags=body.tags,
        notes_markdown=body.notes_markdown,
    )


@router.get("/{folder_id}")
def get_folder(folder_id: str, request: Request) -> dict[str, Any]:
    folder = request.app.state.repo.get_folder(folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")
    folder["documents"] = request.app.state.repo.list_documents(folder_id=folder_id)
    folder["share_links"] = request.app.state.repo.list_share_links(folder_id)
    return folder


@router.patch("/{folder_id}")
def update_folder(folder_id: str, body: FolderUpdate, request: Request) -> dict[str, Any]:
    updated = request.app.state.repo.update_folder(
        folder_id,
        name=body.name,
        description=body.description,
        tags=body.tags,
        notes_markdown=body.notes_markdown,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")
    return updated


@router.delete("/{folder_id}")
def delete_folder(folder_id: str, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    docs = repo.list_documents(folder_id=folder_id)
    for d in docs:
        if d.get("original_path"):
            Path(d["original_path"]).unlink(missing_ok=True)
    ok = repo.delete_folder(folder_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")
    return {"deleted": True, "id": folder_id}


@router.get("/{folder_id}/documents")
def list_folder_documents(folder_id: str, request: Request) -> list[dict[str, Any]]:
    return request.app.state.repo.list_documents(folder_id=folder_id)


@router.post("/{folder_id}/upload")
def upload_document(
    folder_id: str,
    request: Request,
    file: UploadFile = File(...),
    is_template: bool = Form(False),
    html_mode: str = Form("article"),
) -> dict[str, Any]:
    repo = request.app.state.repo
    cfg = request.app.state.config
    worker = request.app.state.worker
    if not repo.get_folder(folder_id):
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")

    saved_path, safe_name = _save_upload_file(file, cfg.files_dir, cfg.max_upload_mb)
    doc = repo.create_document(
        folder_id=folder_id,
        session_id=None,
        title=safe_name,
        source_type="file",
        mime_type=file.content_type or "application/octet-stream",
        original_path=str(saved_path),
        is_template=is_template,
        status="queued",
        metadata={"html_mode": html_mode},
    )
    worker.enqueue_document(doc["id"])
    return doc


@router.post("/{folder_id}/url")
def add_web_url(folder_id: str, body: UrlAddRequest, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    worker = request.app.state.worker
    if not repo.get_folder(folder_id):
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")
    if repo.get_settings().get("offline_mode"):
        raise HTTPException(status_code=403, detail="Режим «Только офлайн» включён: добавление URL заблокировано.")
    try:
        clean_url = validate_public_url(body.url)
    except SSRFError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    doc = repo.create_document(
        folder_id=folder_id,
        session_id=None,
        title=body.title or clean_url,
        source_type="web_url",
        mime_type="text/html",
        source_url=clean_url,
        status="queued",
        metadata={"html_mode": body.html_mode},
    )
    worker.enqueue_document(doc["id"])
    return doc


@router.post("/{folder_id}/video-url")
def add_video_url(folder_id: str, body: VideoUrlAddRequest, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    worker = request.app.state.worker
    if not repo.get_folder(folder_id):
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")
    if repo.get_settings().get("offline_mode"):
        raise HTTPException(status_code=403, detail="Режим «Только офлайн» включён: добавление видео-ссылок заблокировано.")
    try:
        clean_url = validate_public_url(body.url)
    except SSRFError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    doc = repo.create_document(
        folder_id=folder_id,
        session_id=None,
        title=body.title or clean_url,
        source_type="video_url",
        mime_type="video/url",
        source_url=clean_url,
        status="queued",
        metadata={"video_mode": body.video_mode},
    )
    worker.enqueue_document(doc["id"])
    return doc


@router.get("/{folder_id}/documents/{document_id}/placeholders")
def get_template_placeholders(folder_id: str, document_id: str, request: Request) -> dict[str, Any]:
    doc = request.app.state.repo.get_document(document_id)
    if not doc or (folder_id != "any" and doc.get("folder_id") != folder_id):
        raise HTTPException(status_code=404, detail="Документ-шаблон не найден.")
    orig = Path(doc["original_path"]) if doc.get("original_path") else None
    placeholders: list[str] = []
    if orig and orig.exists() and orig.suffix.lower() == ".docx":
        placeholders = extract_template_placeholders(orig)
    return {"document_id": document_id, "title": doc["title"], "placeholders": placeholders}


@router.get("/documents/{document_id}/content")
def get_document_extracted_content(document_id: str, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    doc = repo.get_document(document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Документ не найден.")
    chunks = repo.list_chunks(document_id=document_id)
    return {
        "document": doc,
        "chunks": [{"id": c["id"], "locator": c["locator"], "content": c["content"]} for c in chunks],
    }


@router.patch("/documents/{document_id}")
def patch_document(document_id: str, body: DocumentPatchRequest, request: Request) -> dict[str, Any]:
    updated = request.app.state.repo.update_document_flags(
        document_id, is_template=body.is_template, title=body.title
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Документ не найден.")
    return updated


@router.post("/documents/{document_id}/retry")
def retry_document(document_id: str, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    worker = request.app.state.worker
    doc = repo.get_document(document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Документ не найден.")
    updated = repo.update_document_status(document_id, "queued", error_message=None)
    worker.enqueue_document(document_id)
    return updated or doc


@router.post("/documents/{document_id}/move")
def move_document(document_id: str, body: MoveDocumentRequest, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    if not repo.get_folder(body.target_folder_id):
        raise HTTPException(status_code=404, detail="Целевая умная папка не найдена.")
    moved = repo.move_document_to_folder(document_id, body.target_folder_id)
    if not moved:
        raise HTTPException(status_code=404, detail="Документ не найден.")
    return moved


@router.delete("/documents/{document_id}")
def delete_document(document_id: str, request: Request) -> dict[str, Any]:
    removed = request.app.state.repo.delete_document(document_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Документ не найден.")
    if removed.get("original_path"):
        Path(removed["original_path"]).unlink(missing_ok=True)
    return {"deleted": True, "id": document_id}


@router.get("/{folder_id}/export")
def export_folder_pkg(folder_id: str, request: Request):
    repo = request.app.state.repo
    cfg = request.app.state.config
    folder = repo.get_folder(folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")
    out_path = cfg.exports_dir / f"folder_{folder_id[:8]}_{uuid.uuid4().hex[:6]}.olawpkg.zip"
    export_smart_folder_package(repo, folder_id, out_path)
    return FileResponse(
        path=str(out_path),
        media_type="application/zip",
        filename=f"{folder['name'][:40]}.olawpkg.zip",
    )


@router.post("/import")
def import_folder_pkg(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    repo = request.app.state.repo
    worker = request.app.state.worker
    cfg = request.app.state.config
    saved, _ = _save_upload_file(file, cfg.exports_dir, cfg.max_upload_mb)
    try:
        return import_smart_folder_package(repo, worker, cfg, saved)
    except (UnsafeArchiveError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        saved.unlink(missing_ok=True)


@router.post("/{folder_id}/shares")
def create_share(folder_id: str, body: ShareCreateRequest, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    if not repo.get_folder(folder_id):
        raise HTTPException(status_code=404, detail="Умная папка не найдена.")
    if body.access_level not in ("read", "qa"):
        raise HTTPException(status_code=400, detail="access_level должен быть 'read' или 'qa'.")
    raw_token, token_hash = generate_share_token()
    link = repo.create_share_link(
        folder_id,
        token_hash=token_hash,
        access_level=body.access_level,
        allow_file_download=body.allow_file_download,
        expires_at=body.expires_at,
    )
    # Raw token is returned ONCE upon creation (never stored in plaintext)
    return {**link, "raw_token": raw_token, "share_path": f"/shared/{raw_token}"}


@router.delete("/shares/{link_id}")
def revoke_share(link_id: str, request: Request) -> dict[str, Any]:
    ok = request.app.state.repo.revoke_share_link(link_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Ссылка доступа не найдена или уже отозвана.")
    return {"revoked": True, "id": link_id}


@router.post("/reindex")
def trigger_reindex(request: Request) -> dict[str, Any]:
    settings = request.app.state.repo.get_settings()
    emb_model = str(settings.get("embedding_model", request.app.state.config.embedding_model))
    request.app.state.worker.enqueue_reindex_all(emb_model)
    return {"queued": True, "embedding_model": emb_model}
