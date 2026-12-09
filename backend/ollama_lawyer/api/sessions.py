from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


class SessionRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)


@router.get("")
def list_sessions(
    request: Request,
    mode: str | None = None,
    folder_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    return request.app.state.repo.list_sessions(mode=mode, folder_id=folder_id, limit=limit)


@router.get("/{session_id}")
def get_session_detail(session_id: str, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    sess = repo.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Сессия не найдена.")
    return {
        **sess,
        "messages": repo.list_messages(session_id, annotate_deleted_sources=True),
        "documents": repo.list_documents(session_id=session_id),
    }


@router.patch("/{session_id}")
def rename_session(session_id: str, body: SessionRenameRequest, request: Request) -> dict[str, Any]:
    updated = request.app.state.repo.update_session_title(session_id, body.title.strip())
    if not updated:
        raise HTTPException(status_code=404, detail="Сессия не найдена.")
    return updated


@router.delete("/{session_id}")
def delete_session(session_id: str, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    session_docs = repo.list_documents(session_id=session_id)
    ok = repo.delete_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Сессия не найдена.")
    for doc in session_docs:
        orig = doc.get("original_path")
        if orig and doc.get("folder_id") is None:
            Path(orig).unlink(missing_ok=True)
    return {"deleted": True, "id": session_id}
