from __future__ import annotations

from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from ollama_lawyer.services.security import hash_share_token
from ollama_lawyer.workflows.base import SSEEvent
from ollama_lawyer.workflows.smart_folder_qa import run_smart_folder_qa

router = APIRouter(prefix="/api/shared", tags=["shared_guest"])


class GuestQaRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


def _resolve_active_link(request: Request, raw_token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    repo = request.app.state.repo
    link = repo.get_active_share_link_by_hash(hash_share_token(raw_token))
    if not link:
        raise HTTPException(status_code=404, detail="Ссылка доступа недействительна, отозвана или истекла.")
    folder = repo.get_folder(link["folder_id"])
    if not folder:
        raise HTTPException(status_code=404, detail="Общая папка не найдена.")
    return link, folder


@router.get("/{token}")
def get_shared_folder(token: str, request: Request) -> dict[str, Any]:
    link, folder = _resolve_active_link(request, token)
    docs = [
        {
            "id": d["id"],
            "title": d["title"],
            "source_type": d["source_type"],
            "mime_type": d["mime_type"],
            "source_url": d.get("source_url"),
            "is_template": d["is_template"],
            "status": d["status"],
            "created_at": d["created_at"],
        }
        for d in request.app.state.repo.list_documents(folder_id=folder["id"])
        if d["status"] == "ready"
    ]
    return {
        "folder": {
            "id": folder["id"],
            "name": folder["name"],
            "description": folder["description"],
            "tags": folder["tags"],
            "notes_markdown": folder["notes_markdown"],
        },
        "documents": docs,
        "access_level": link["access_level"],
        "allow_file_download": link["allow_file_download"],
        "expires_at": link["expires_at"],
    }


@router.get("/{token}/documents/{document_id}")
def get_shared_document(token: str, document_id: str, request: Request, download: bool = False):
    link, folder = _resolve_active_link(request, token)
    repo = request.app.state.repo
    doc = repo.get_document(document_id)
    if not doc or doc.get("folder_id") != folder["id"]:
        raise HTTPException(status_code=404, detail="Документ не найден в общей папке.")

    if download:
        if not link["allow_file_download"]:
            raise HTTPException(status_code=403, detail="Скачивание оригинальных файлов запрещено для этой ссылки.")
        orig = Path(doc["original_path"]) if doc.get("original_path") else None
        if not orig or not orig.exists():
            raise HTTPException(status_code=404, detail="Оригинальный файл недоступен.")
        return FileResponse(path=str(orig), filename=doc["title"])

    chunks = repo.list_chunks(document_id=document_id)
    return {
        "id": doc["id"],
        "title": doc["title"],
        "source_type": doc["source_type"],
        "source_url": doc.get("source_url"),
        "chunks": [{"locator": c["locator"], "content": c["content"]} for c in chunks],
    }


@router.post("/{token}/qa")
async def guest_shared_folder_qa(token: str, body: GuestQaRequest, request: Request):
    link, folder = _resolve_active_link(request, token)
    if link["access_level"] != "qa":
        raise HTTPException(status_code=403, detail="Для этой ссылки разрешён только просмотр без вопросов к ИИ.")

    runner = request.app.state.runner

    async def _sse() -> AsyncIterator[str]:
        # Hardcode allow_web_search=False & persist_history=False for strict LAN guest isolation
        async for ev in run_smart_folder_qa(
            runner,
            folder_id=folder["id"],
            question=body.question,
            allow_web_search=False,
            persist_history=False,
        ):
            yield ev.format_sse()

    return StreamingResponse(
        _sse(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
