from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from typing import Any, AsyncIterator, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ollama_lawyer.config import MODEL_PRESETS, normalize_ollama_url
from ollama_lawyer.services.ollama_client import OllamaClient, OllamaConnectionError
from ollama_lawyer.services.security import OfflineBlockedError, discover_lan_ipv4_addresses

router = APIRouter(tags=["settings_and_models"])


def _validate_http_url(value: str | None, *, allow_empty: bool = False) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed:
        if allow_empty:
            return ""
        raise ValueError("URL не может быть пустым.")
    parsed = urlparse(trimmed)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Разрешены только корректные URL со схемой http:// или https://.")
    return trimmed.rstrip("/")


class SettingsPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_preset: str | None = Field(default=None, min_length=1, max_length=64)
    default_model: str | None = Field(default=None, min_length=1, max_length=200)
    embedding_model: str | None = Field(default=None, min_length=1, max_length=200)
    vision_model: str | None = Field(default=None, min_length=1, max_length=200)
    whisper_model: str | None = Field(default=None, min_length=1, max_length=64)
    whisper_device: Literal["cpu", "cuda", "auto"] | None = None
    default_num_ctx: int | None = Field(default=None, ge=1024, le=131072)
    offline_mode: bool | None = None
    lan_enabled: bool | None = None
    ollama_url: str | None = None
    searxng_url: str | None = None

    @field_validator("ollama_url")
    @classmethod
    def _check_ollama_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return normalize_ollama_url(v)

    @field_validator("searxng_url")
    @classmethod
    def _check_searxng_url(cls, v: str | None) -> str | None:
        return _validate_http_url(v, allow_empty=True)


class TestOllamaRequest(BaseModel):
    ollama_url: str

    @field_validator("ollama_url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        return normalize_ollama_url(v)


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
def patch_settings(body: SettingsPatchRequest, request: Request) -> dict[str, Any]:
    repo = request.app.state.repo
    patch = body.model_dump(exclude_none=True)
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


@router.post("/api/settings/test-ollama")
async def test_ollama_connection(body: TestOllamaRequest) -> dict[str, Any]:
    """Tests connectivity and available models on a local or remote Ollama URL without restarting."""
    probe = OllamaClient(base_url=body.ollama_url, timeout_seconds=15)
    t0 = time.perf_counter()
    health = await probe.health()
    latency_ms = int((time.perf_counter() - t0) * 1000)
    installed: list[dict[str, Any]] = []
    if health["reachable"]:
        try:
            installed = await probe.list_models()
        except OllamaConnectionError:
            installed = []
    return {
        "reachable": health["reachable"],
        "version": health["version"],
        "error": health["error"],
        "latency_ms": latency_ms,
        "ollama_url": body.ollama_url,
        "installed": installed,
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
    """Gracefully stops Uvicorn so lifespan & SQLite WAL flush before exiting with code 42 for supervisor rebind."""
    if os.environ.get("OLLAMA_LAWYER_SUPERVISED") == "1":
        request.app.state.restart_requested = True
        server = getattr(request.app.state, "uvicorn_server", None)

        async def _graceful_shutdown() -> None:
            await asyncio.sleep(0.25)
            if server is not None:
                server.should_exit = True
            else:
                os.kill(os.getpid(), signal.SIGTERM)

        asyncio.create_task(_graceful_shutdown())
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
        "ollama_url": ollama.base_url,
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
