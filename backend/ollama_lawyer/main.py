from __future__ import annotations

import argparse
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from ollama_lawyer.api import folders, sessions, settings_models, shared, workflows
from ollama_lawyer.config import AppConfig, normalize_ollama_url
from ollama_lawyer.db.connection import Database
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.ingestion.worker import IngestionWorker
from ollama_lawyer.rag.retrieval import HybridRetriever
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.scheduler import MLResourceScheduler
from ollama_lawyer.services.security import LoopbackGuardMiddleware
from ollama_lawyer.services.web_search import WebLegalSearcher
from ollama_lawyer.workflows.base import WorkflowRunner

STATIC_DIR = Path(__file__).resolve().parent / "static"


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OllamaLawyer — автономный ИИ помощник-юрист")
    parser.add_argument(
        "--ollama-url",
        dest="ollama_url",
        default=None,
        help="URL сервера Ollama (например: http://127.0.0.1:11434 или https://....trycloudflare.com)",
    )
    parser.add_argument("--host", default=None, help="Хост прослушивания (по умолчанию 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Порт сервера (по умолчанию 8000)")
    parser.add_argument("--data-dir", dest="data_dir", default=None, help="Каталог данных SQLite и файлов")
    return parser.parse_args(argv)


def create_app(
    *,
    config: AppConfig | None = None,
    ollama_client: OllamaClient | None = None,
    searcher: WebLegalSearcher | None = None,
    bound_host: str = "127.0.0.1",
    ollama_url_override: str | None = None,
) -> FastAPI:
    cfg = config or AppConfig()
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)
    if ollama_url_override:
        repo.update_settings({"ollama_url": normalize_ollama_url(ollama_url_override)})
    settings = repo.get_settings()

    ollama = ollama_client or OllamaClient(
        base_url=str(settings.get("ollama_url", cfg.ollama_url)),
        timeout_seconds=cfg.ollama_timeout_seconds,
    )
    web_searcher = searcher or WebLegalSearcher(
        searxng_url=str(settings.get("searxng_url", "")),
        max_web_bytes=cfg.max_web_bytes,
    )
    scheduler = MLResourceScheduler()
    retriever = HybridRetriever(repo, ollama)
    worker = IngestionWorker(repo, ollama, scheduler, cfg)
    runner = WorkflowRunner(repo, ollama, retriever, web_searcher, scheduler, cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        worker.recover_orphaned_jobs()
        await worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app = FastAPI(title="OllamaLawyer", version="0.1.0", lifespan=lifespan)
    app.state.config = cfg
    app.state.db = db
    app.state.repo = repo
    app.state.ollama = ollama
    app.state.searcher = web_searcher
    app.state.scheduler = scheduler
    app.state.retriever = retriever
    app.state.worker = worker
    app.state.runner = runner
    app.state.bound_host = bound_host
    app.state.restart_requested = False
    app.state.uvicorn_server = None

    # Strictly enforce loopback-only access for owner APIs & UI when LAN mode is active
    app.add_middleware(LoopbackGuardMiddleware)

    app.include_router(folders.router)
    app.include_router(workflows.router)
    app.include_router(sessions.router)
    app.include_router(settings_models.router)
    app.include_router(shared.router)

    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    def _serve_spa_index():
        index_file = STATIC_DIR / "index.html"
        if index_file.exists():
            return FileResponse(
                str(index_file),
                media_type="text/html",
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
        return HTMLResponse(
            "<!doctype html><html lang='ru'><body><h1>OllamaLawyer</h1>"
            "<p>Фронтенд ещё не собран. Запустите scripts/build_frontend.sh.</p></body></html>"
        )

    @app.get("/", include_in_schema=False)
    def root_spa():
        return _serve_spa_index()

    @app.get("/shared/{token:path}", include_in_schema=False)
    def shared_spa(token: str):
        return _serve_spa_index()

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        fav = STATIC_DIR / "favicon.ico"
        if fav.exists():
            return FileResponse(str(fav))
        return HTMLResponse("", status_code=204)

    return app


def main(argv: list[str] | None = None) -> None:
    import sys

    args = parse_cli_args(argv)
    cfg_kwargs: dict[str, object] = {}
    if args.data_dir:
        cfg_kwargs["data_dir"] = Path(args.data_dir)
    if args.port:
        cfg_kwargs["port"] = args.port
    if args.host:
        cfg_kwargs["host"] = args.host
    cfg = AppConfig(**cfg_kwargs)
    cfg.ensure_dirs()

    explicit_ollama = args.ollama_url or os.environ.get("OLLAMA_LAWYER_OLLAMA_URL")
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)
    if explicit_ollama:
        repo.update_settings({"ollama_url": normalize_ollama_url(explicit_ollama)})
    settings = repo.get_settings()
    bind_host = args.host or ("0.0.0.0" if settings.get("lan_enabled") else cfg.host)
    app = create_app(config=cfg, bound_host=bind_host, ollama_url_override=explicit_ollama)
    print(
        f"OllamaLawyer запущен на http://{bind_host}:{cfg.port} "
        f"(LAN={'ВКЛ' if bind_host == '0.0.0.0' else 'ВЫКЛ'}, Ollama={app.state.ollama.base_url})"
    )
    server = uvicorn.Server(uvicorn.Config(app, host=bind_host, port=cfg.port, log_level="info"))
    app.state.uvicorn_server = server
    server.run()
    if app.state.restart_requested:
        sys.exit(42)


if __name__ == "__main__":
    main()
