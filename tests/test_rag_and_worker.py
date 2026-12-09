import asyncio
import json

import httpx
import numpy as np
import pytest

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.connection import Database
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.ingestion.chunker import stem_russian_text
from ollama_lawyer.ingestion.worker import IngestionWorker
from ollama_lawyer.rag.retrieval import HybridRetriever
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.scheduler import MLResourceScheduler


def _vec_bytes(vals: list[float]) -> bytes:
    return np.asarray(vals, dtype=np.float32).tobytes()


@pytest.mark.asyncio
async def test_hybrid_search_exact_case_and_morphology_with_strict_isolation(tmp_path):
    db = Database(tmp_path / "app.db")
    db.init_schema()
    repo = Repository(db)

    f1 = repo.create_folder("Дело 1")
    f2 = repo.create_folder("Секретное дело 2")
    d1 = repo.create_document(folder_id=f1["id"], session_id=None, title="supply.docx", source_type="file", status="ready")
    d2 = repo.create_document(folder_id=f2["id"], session_id=None, title="secret.docx", source_type="file", status="ready")

    c1_text = "Взыскание неустойки по договору поставки А40-98765/2025 и ст. 395 ГК РФ"
    c2_text = "Секретный документ другого дела о неустойке А40-98765/2025"
    repo.replace_document_chunks(
        d1["id"],
        [{
            "chunk_index": 0,
            "content": c1_text,
            "content_stemmed": stem_russian_text(c1_text),
            "locator": "п. 4.1",
            "embedding_blob": _vec_bytes([0.9, 0.1, 0.0]),
            "embedding_model": "bge-m3",
            "embedding_dim": 3,
            "metadata": {},
        }],
    )
    repo.replace_document_chunks(
        d2["id"],
        [{
            "chunk_index": 0,
            "content": c2_text,
            "content_stemmed": stem_russian_text(c2_text),
            "locator": "п. 1.1",
            "embedding_blob": _vec_bytes([1.0, 0.0, 0.0]),
            "embedding_model": "bge-m3",
            "embedding_dim": 3,
            "metadata": {},
        }],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [[0.95, 0.05, 0.0]]})

    ollama = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    retriever = HybridRetriever(repo, ollama)
    res = await retriever.search("неустойка А40-98765/2025", folder_ids=[f1["id"]], embedding_model="bge-m3")

    assert res.used_vectors is True
    assert res.reindex_required is False
    assert len(res.chunks) == 1
    assert res.chunks[0].document_id == d1["id"]
    assert res.chunks[0].locator == "п. 4.1"


@pytest.mark.asyncio
async def test_embedding_dim_mismatch_falls_back_to_fts5_without_crash(tmp_path):
    db = Database(tmp_path / "app.db")
    db.init_schema()
    repo = Repository(db)

    f1 = repo.create_folder("Папка")
    d1 = repo.create_document(folder_id=f1["id"], session_id=None, title="law.md", source_type="file", status="ready")
    txt = "Обязательство подлежит исполнению надлежащим образом ст. 309 ГК РФ"
    repo.replace_document_chunks(
        d1["id"],
        [{
            "chunk_index": 0,
            "content": txt,
            "content_stemmed": stem_russian_text(txt),
            "locator": "стр. 2",
            "embedding_blob": _vec_bytes([0.5, 0.5]),  # old dim=2, old model
            "embedding_model": "nomic-embed-text",
            "embedding_dim": 2,
            "metadata": {},
        }],
    )

    # New bge-m3 returns dim=4 vector
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3, 0.4]]})

    ollama = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    retriever = HybridRetriever(repo, ollama)
    res = await retriever.search("ст. 309 ГК РФ", folder_ids=[f1["id"]], embedding_model="bge-m3")

    assert res.reindex_required is True
    assert res.used_vectors is False
    assert len(res.chunks) == 1
    assert res.chunks[0].document_id == d1["id"]


@pytest.mark.asyncio
async def test_worker_crash_recovery_and_error_isolation(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    f1 = repo.create_folder("Дело")
    valid_file = cfg.files_dir / "valid.md"
    valid_file.write_text("# Претензия\nТребуем возврат 50000 руб. по ст. 395 ГК РФ.", encoding="utf-8")

    # doc_1 orphaned in "processing" after abrupt close; doc_2 points to missing file
    doc_1 = repo.create_document(
        folder_id=f1["id"], session_id=None, title="valid.md", source_type="file",
        original_path=str(valid_file), status="processing"
    )
    doc_2 = repo.create_document(
        folder_id=f1["id"], session_id=None, title="missing.pdf", source_type="file",
        original_path=str(cfg.files_dir / "does_not_exist.pdf"), status="queued"
    )

    # Simulate Ollama embedding failure (e.g. bge-m3 not pulled yet) -> ingestion STILL succeeds via FTS5!
    def fail_embed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not found"})

    ollama = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(fail_embed))
    scheduler = MLResourceScheduler()
    worker = IngestionWorker(repo, ollama, scheduler, cfg)

    recovered = worker.recover_orphaned_jobs()
    assert recovered == 2

    await worker.start()
    try:
        for _ in range(50):
            d1_now = repo.get_document(doc_1["id"])
            d2_now = repo.get_document(doc_2["id"])
            if d1_now["status"] in ("ready", "error") and d2_now["status"] in ("ready", "error"):
                break
            await asyncio.sleep(0.05)
    finally:
        await worker.stop()

    d1_final = repo.get_document(doc_1["id"])
    d2_final = repo.get_document(doc_2["id"])
    assert d1_final["status"] == "ready"
    assert len(repo.list_chunks(document_id=doc_1["id"])) >= 1
    assert d2_final["status"] == "error"
    assert d2_final["error_message"]
