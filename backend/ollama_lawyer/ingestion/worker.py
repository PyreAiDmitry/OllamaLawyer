from __future__ import annotations

import asyncio
import functools
import logging
from pathlib import Path
from typing import Any

import numpy as np

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.ingestion import (
    DocumentParseError,
    chunk_document,
    parse_file,
    parse_video_url,
    parse_web_url,
)
from ollama_lawyer.ingestion.parsers_media import default_whisper_transcribe
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.scheduler import MLResourceScheduler

logger = logging.getLogger(__name__)


class IngestionWorker:
    """Single-worker background ingestion & embedding queue cooperating with MLResourceScheduler."""

    def __init__(
        self,
        repo: Repository,
        ollama: OllamaClient,
        scheduler: MLResourceScheduler,
        config: AppConfig,
    ) -> None:
        self.repo = repo
        self.ollama = ollama
        self.scheduler = scheduler
        self.config = config
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._active_reindexing = False

    @property
    def is_reindexing(self) -> bool:
        return self._active_reindexing

    def recover_orphaned_jobs(self) -> int:
        seen: set[str] = set()
        for status in ("processing", "queued"):
            docs = self.repo.list_documents(status=status)
            for doc in docs:
                doc_id = doc["id"]
                if doc_id in seen:
                    continue
                seen.add(doc_id)
                if status == "processing":
                    self.repo.update_document_status(doc_id, "queued", error_message=None)
                self._queue.put_nowait(("doc", doc_id))
        return len(seen)

    def enqueue_document(self, document_id: str) -> None:
        self._queue.put_nowait(("doc", document_id))

    def enqueue_reindex_all(self, embedding_model: str) -> None:
        self._queue.put_nowait(("reindex", embedding_model))

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job_type, payload = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            try:
                if job_type == "doc":
                    await self.process_document(payload)
                elif job_type == "reindex":
                    await self._reindex_all(payload)
            except Exception as exc:
                logger.exception("Unhandled error in ingestion worker (%s %s): %s", job_type, payload, exc)
            finally:
                self._queue.task_done()

    async def process_document(self, document_id: str) -> None:
        doc = self.repo.get_document(document_id)
        if not doc:
            return
        self.repo.update_document_status(document_id, "processing", error_message=None)
        settings = self.repo.get_settings()
        offline_mode = bool(settings.get("offline_mode", False))
        whisper_model = str(settings.get("whisper_model", self.config.whisper_model))
        whisper_device = str(settings.get("whisper_device", self.config.whisper_device))
        embedding_model = str(settings.get("embedding_model", self.config.embedding_model))

        whisper_fn = functools.partial(
            default_whisper_transcribe, model_size=whisper_model, device=whisper_device
        )

        try:
            async with self.scheduler.background_slot():
                source_type = doc["source_type"]
                meta = doc.get("metadata") or {}
                html_mode = str(meta.get("html_mode", "article"))
                video_mode = str(meta.get("video_mode", "transcript"))

                if source_type == "file":
                    orig = doc.get("original_path")
                    if not orig or not Path(orig).exists():
                        raise DocumentParseError("Исходный файл не найден на диске.")
                    parsed = await asyncio.to_thread(
                        parse_file,
                        Path(orig),
                        doc.get("mime_type"),
                        whisper_fn=whisper_fn,
                        max_video_keyframes=self.config.max_video_keyframes,
                        html_mode=html_mode,
                    )
                elif source_type == "web_url":
                    url = doc.get("source_url") or ""
                    parsed = await parse_web_url(
                        url,
                        mode="ad_full" if html_mode == "ad_full" else "article",
                        offline_mode=offline_mode,
                        max_bytes=self.config.max_web_bytes,
                    )
                elif source_type == "video_url":
                    url = doc.get("source_url") or ""
                    parsed = await parse_video_url(
                        url,
                        mode="ad_frames" if video_mode == "ad_frames" else "transcript",
                        offline_mode=offline_mode,
                        max_duration_seconds=self.config.max_video_duration_seconds,
                        max_keyframes=self.config.max_video_keyframes,
                        whisper_fn=whisper_fn,
                    )
                else:
                    raise DocumentParseError(f"Неизвестный тип источника: {source_type}")

                chunks = chunk_document(parsed)
                if not chunks:
                    chunks = [
                        {
                            "chunk_index": 0,
                            "content": f"[Документ «{parsed.title}» не содержит извлечённого текста]",
                            "content_stemmed": "",
                            "locator": "документ",
                            "embedding_blob": None,
                            "embedding_model": None,
                            "embedding_dim": None,
                            "metadata": {"empty": True},
                        }
                    ]

                # Best-effort CPU embeddings via Ollama; fall back cleanly to FTS5 if model not pulled
                embedding_warning: str | None = None
                try:
                    batch_size = 16
                    for i in range(0, len(chunks), batch_size):
                        batch = chunks[i : i + batch_size]
                        vecs = await self.ollama.embed(
                            [c["content"] for c in batch], model=embedding_model
                        )
                        for c, vec in zip(batch, vecs):
                            arr = np.asarray(vec, dtype=np.float32)
                            c["embedding_blob"] = arr.tobytes()
                            c["embedding_model"] = embedding_model
                            c["embedding_dim"] = int(arr.shape[0])
                except Exception as exc:
                    embedding_warning = (
                        f"Векторные эмбеддинги ({embedding_model}) недоступны, используется полнотекстовый поиск FTS5: {exc}"
                    )
                    logger.warning("Embedding fallback for doc %s: %s", document_id, exc)

                self.repo.replace_document_chunks(document_id, chunks)
                all_warnings = list(parsed.warnings)
                if embedding_warning:
                    all_warnings.append(embedding_warning)

                new_meta: dict[str, Any] = {
                    **parsed.metadata,
                    "chunk_count": len(chunks),
                    "warnings": all_warnings,
                    "char_count": sum(len(c["content"]) for c in chunks),
                }
                new_title = parsed.title if source_type in ("web_url", "video_url") and parsed.title else doc["title"]
                self.repo.update_document_status(
                    document_id,
                    "ready",
                    error_message=None,
                    metadata=new_meta,
                    title=new_title,
                )
        except Exception as exc:
            self.repo.update_document_status(
                document_id,
                "error",
                error_message=str(exc),
            )

    async def _reindex_all(self, embedding_model: str) -> None:
        self._active_reindexing = True
        try:
            chunks = self.repo.list_all_chunks_for_reindex()
            batch_size = 16
            for i in range(0, len(chunks), batch_size):
                batch = chunks[i : i + batch_size]
                async with self.scheduler.background_slot():
                    vecs = await self.ollama.embed(
                        [c["content"] for c in batch], model=embedding_model
                    )
                    updates: list[tuple[int, bytes, str, int]] = []
                    for c, vec in zip(batch, vecs):
                        arr = np.asarray(vec, dtype=np.float32)
                        updates.append((c["id"], arr.tobytes(), embedding_model, int(arr.shape[0])))
                    self.repo.update_chunk_embeddings(updates)
        except Exception as exc:
            logger.warning("Reindex failed for %s: %s", embedding_model, exc)
        finally:
            self._active_reindexing = False
