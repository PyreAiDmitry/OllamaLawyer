from __future__ import annotations

import asyncio
import json
import os
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ollama_lawyer.config import MODEL_PRESETS
from ollama_lawyer.services.ollama_client import OllamaConnectionError
from ollama_lawyer.services.security import OfflineBlockedError, discover_lan_ipv4_addresses

router = APIRouter(tags=["settings_and_models"])


class ModelPullRequest(BaseModel):
    model: str


@router.get("/api/settings")
def get_settings(request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    settings = repo.get_settings()
    emb_model = str(settings.get("embedding_model", request.app.state.config.embedding_model))
    mismatched = repo.count_mismatched_embeddings(emb_model)
    return {
        "settings": settings,
        "presets": MODEL_PRESETS,
        "lan_ips": discover_lan_ipv4_addresses(),
        "port": request.app.state.config.port,
        "bound_host": request.app.state.bound_host,
        "reindex_required": mismatched > 0,
        "mismatched_chunks": mismatched,
        "is_reindexing": request.app.state.worker.is_reindexing,
    }


@router.patch("/api/settings")
def patch_settings(patch: dict[str, Any], request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    if "active_preset" in patch and patch["active_preset"] in MODEL_PRESETS:
        preset = MODEL_PRESETS[patch["active_preset"]]
        patch.setdefault("default_model", preset["model"])
        patch.setdefault("default_num_ctx", preset["num_ctx"])

    old = repo.get_settings()
    updated = repo.update_settings(patch)

    # Propagate live URL changes immediately
    if "ollama_url" in patch and patch["ollama_url"]:
        request.app.state.ollama.base_url = str(patch["ollama_url"]).rstrip("/")
    if "searxng_url" in patch:
        request.app.state.searcher.searxng_url = str(patch["searxng_url"] or "").strip().rstrip("/")

    restart_needed = bool(updated.get("lan_enabled")) != (request.app.state.bound_host == "0.0.0.0")
    return {
        "settings": updated,
        "restart_required": restart_needed,
        "lan_changed": bool(old.get("lan_enabled")) != bool(updated.get("lan_enabled")),
    }


@router.get("/api/settings/lan-ips")
def get_lan_ips(request: Request) -> dict[str, Any]:
    return {
        "ips": discover_lan_ipv4_addresses(),
        "port": request.app.state.config.port,
        "lan_enabled": bool(request.app.state.repo.get_settings().get("lan_enabled", False)),
    }


@router.post("/api/settings/restart")
async def request_supervisor_restart(request: Request) -> dict[str, Any]:
    """Signals start.bat / start.sh supervisor (exit code 42) to rebind 127.0.0.1 <-> 0.0.0.0."""
    async def _delayed_exit() -> None:
        await asyncio.sleep(0.4)
        os._exit(42)

    if os.environ.get("OLLAMA_LAWYER_SUPERVISED") == "1":
        asyncio.create_task(_delayed_exit())
        return {"restarting": True, "exit_code": 42}
    return {
        "restarting": False,
        "message": "Перезапустите сервер через start.bat / start.sh, чтобы применить сетевой режим.",
    }


@router.get("/api/models")
async def get_models_status(request: Request) -> dict[str, Any]:
    ollama = request.app.state.ollama
    health = await ollama.health()
    installed: list[dict[str, Any]] = []
    if health["reachable"]:
        try:
            installed = await ollama.list_models()
        except OllamaConnectionError:
            installed = []
    return {
        "health": health,
        "installed": installed,
        "presets": MODEL_PRESETS,
    }


@router.post("/api/models/pull")
async def pull_ollama_model(body: ModelPullRequest, request: Request):
    settings = request.app.state.repo.get_settings()
    offline_mode = bool(settings.get("offline_mode", False))
    if offline_mode:
        raise HTTPException(
            status_code=403,
            detail="Режим «Только офлайн» включён: загрузка моделей Ollama заблокирована.",
        )

    ollama = request.app.state.ollama

    async def _stream() -> AsyncIterator[str]:
        try:
            async for progress in ollama.pull_model(body.model.strip(), offline_mode=offline_mode):
                yield f"event: progress\ndata: {json.dumps(progress, ensure_ascii=False)}\n\n"
            yield f"event: done\ndata: {json.dumps({'model': body.model.strip()}, ensure_ascii=False)}\n\n"
        except (OfflineBlockedError, OllamaConnectionError) as exc:
            yield f"event: error\ndata: {json.dumps({'message': str(exc)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
