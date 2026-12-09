import json
import zipfile
from pathlib import Path

import docx
import httpx
import pytest
from lxml import etree

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.connection import Database
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.ingestion.chunker import stem_russian_text
from ollama_lawyer.ingestion.worker import IngestionWorker
from ollama_lawyer.rag.retrieval import HybridRetriever
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.scheduler import MLResourceScheduler
from ollama_lawyer.services.security import UnsafeArchiveError
from ollama_lawyer.services.web_search import WebLegalSearcher
from ollama_lawyer.workflows.base import WorkflowRunner
from ollama_lawyer.workflows.case_analysis import run_case_analysis, run_revision_diff
from ollama_lawyer.workflows.document_ops import (
    export_redlined_docx,
    run_document_draft,
    run_document_review,
)
from ollama_lawyer.workflows.smart_folder_qa import (
    export_smart_folder_package,
    import_smart_folder_package,
    run_smart_folder_qa,
)


def _mock_ollama(responses: list[str]):
    idx = [0]
    call_count = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(404, json={"error": "not installed"})
        if request.url.path == "/api/chat":
            call_count[0] += 1
            body = json.loads(request.content.decode("utf-8"))
            text = responses[min(idx[0], len(responses) - 1)]
            idx[0] += 1
            if body.get("stream", True):
                lines = [
                    json.dumps({"message": {"content": text}, "done": False}),
                    json.dumps({"message": {"content": ""}, "done": True}),
                ]
                return httpx.Response(200, content=("\n".join(lines) + "\n").encode("utf-8"))
            return httpx.Response(200, json={"message": {"role": "assistant", "content": text}})
        return httpx.Response(404)

    return OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler)), call_count


@pytest.mark.asyncio
async def test_long_document_review_uses_map_reduce_and_selective_docx_export(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    src_docx = cfg.files_dir / "long_contract.docx"
    d = docx.Document()
    d.add_paragraph("Раздел 1. Оплата производится через 120 дней после подписания акта.")
    # Pad enough text to exceed a small section budget
    for i in range(12):
        d.add_paragraph(f"Пункт 1.{i + 2}. Техническое описание поставки товара партии №{i + 2}. " + ("Подробности поставки. " * 12))
    d.add_paragraph("Раздел 2. Неустойка составляет 3% за каждый день просрочки.")
    d.save(str(src_docx))

    folder = repo.create_folder("Договоры")
    doc = repo.create_document(
        folder_id=folder["id"], session_id=None, title="long_contract.docx",
        source_type="file", original_path=str(src_docx), status="ready"
    )

    sec1_reply = (
        "### Раздел 1\nСрок оплаты 120 дней чрезмерен [S1].\n"
        "```json\n"
        "{\"edits\": [{\"anchor_id\": \"P1\", \"target_quote\": \"через 120 дней\", "
        "\"replacement_text\": \"в течение 10 рабочих дней\", \"comment\": \"Снизить срок оплаты\", "
        "\"risk_level\": \"high\", \"legal_basis\": \"ст. 314 ГК РФ\", \"citations\": [\"S1\"]}]}\n```"
    )
    sec2_reply = (
        "### Раздел 2\nНеустойка 3% в день несоразмерна [S1].\n"
        "```json\n"
        "{\"edits\": [{\"anchor_id\": \"P14\", \"target_quote\": \"3% за каждый день просрочки\", "
        "\"replacement_text\": \"0,1% за каждый день просрочки\", \"comment\": \"Снизить неустойку\", "
        "\"risk_level\": \"high\", \"legal_basis\": \"ст. 333 ГК РФ\", \"citations\": [\"S1\"]}]}\n```"
    )
    ollama, call_count = _mock_ollama([sec1_reply, sec2_reply])
    searcher = WebLegalSearcher(ddg_fn=lambda q, n: [])
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), searcher, MLResourceScheduler(), cfg)

    events = [
        ev
        async for ev in run_document_review(
            runner,
            document_id=doc["id"],
            instructions="Проверь риски заказчика",
            web_search_enabled=False,
            section_char_budget=1800,
        )
    ]
    assert call_count[0] >= 2  # Map-reduce ran multiple passes!
    structured = [e for e in events if e.event == "structured"][-1].data
    edits = structured["edits"]
    assert len(edits) == 2

    session_id = [e for e in events if e.event == "done"][-1].data["session_id"]
    out_docx, stats = export_redlined_docx(
        repo, cfg, session_id=session_id, selected_edit_ids=[edits[0]["id"]]
    )
    assert out_docx.exists()
    assert stats["applied_inline"] == 1
    with zipfile.ZipFile(out_docx, "r") as zf:
        xml = zf.read("word/document.xml").decode("utf-8")
        assert "10 рабочих дней" in xml
        assert "0,1% за каждый день" not in xml


@pytest.mark.asyncio
async def test_template_draft_fills_docx_from_smart_folder_facts(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    tpl_path = cfg.files_dir / "tpl.docx"
    d = docx.Document()
    d.add_paragraph("ДОГОВОР ОКАЗАНИЯ УСЛУГ")
    d.add_paragraph("Заказчик: {{counterparty}}, стоимость услуг: {{price}}.")
    d.save(str(tpl_path))

    folder = repo.create_folder("Шаблоны и реквизиты")
    tpl_doc = repo.create_document(
        folder_id=folder["id"], session_id=None, title="tpl.docx",
        source_type="file", original_path=str(tpl_path), is_template=True, status="ready"
    )
    fact_doc = repo.create_document(
        folder_id=folder["id"], session_id=None, title="card.txt",
        source_type="file", status="ready"
    )
    fact_text = "Контрагент: ООО «Альфа», согласованная цена: 300 000 руб."
    repo.replace_document_chunks(
        fact_doc["id"],
        [{
            "chunk_index": 0, "content": fact_text, "content_stemmed": stem_russian_text(fact_text),
            "locator": "блок 1", "embedding_blob": None, "embedding_model": None, "embedding_dim": None, "metadata": {}
        }],
    )

    reply = (
        "Подготовил договор по шаблону на основе карточки контрагента [S1].\n"
        "```json\n{\"values\": {\"counterparty\": \"ООО «Альфа»\", \"price\": \"300 000 руб.\"}}\n```"
    )
    ollama, _ = _mock_ollama([reply])
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), WebLegalSearcher(ddg_fn=lambda q, n: []), MLResourceScheduler(), cfg)

    events = [
        ev
        async for ev in run_document_draft(
            runner,
            template_document_id=tpl_doc["id"],
            instructions="Подготовь договор для ООО Альфа",
            folder_ids=[folder["id"]],
            web_search_enabled=False,
        )
    ]
    structured = [e for e in events if e.event == "structured"][-1].data
    out_path = Path(structured["generated_docx_path"])
    assert out_path.exists()
    loaded = docx.Document(str(out_path))
    full = "\n".join(p.text for p in loaded.paragraphs)
    assert "ООО «Альфа»" in full
    assert "300 000 руб." in full


@pytest.mark.asyncio
async def test_revision_diff_workflow_compares_cross_format_and_flags_hidden_changes(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    folder = repo.create_folder("Переговоры")
    d1 = repo.create_document(folder_id=folder["id"], session_id=None, title="v1.docx", source_type="file", status="ready")
    d2 = repo.create_document(
        folder_id=folder["id"], session_id=None, title="v2_scan.pdf",
        source_type="file", status="ready", metadata={"ocr_pages": 1}
    )
    repo.replace_document_chunks(d1["id"], [{
        "chunk_index": 0, "content": "Исполнитель вправе перенести срок. Неустойка не превышает 1%.",
        "content_stemmed": "исполнител вправ перенест срок неустойк не превыша 1",
        "locator": "п. 1", "embedding_blob": None, "embedding_model": None, "embedding_dim": None, "metadata": {}
    }])
    repo.replace_document_chunks(d2["id"], [{
        "chunk_index": 0, "content": "Исполнитель обязан соблюсти срок. Неустойка превышает 5%.",
        "content_stemmed": "исполнител обяза соблюст срок неустойк превыша 5",
        "locator": "стр. 1", "embedding_blob": None, "embedding_model": None, "embedding_dim": None, "metadata": {}
    }])

    ollama, _ = _mock_ollama(["## Критичные изменения\nКонтрагент скрыто увеличил неустойку с 1% до 5% [S1] [S2]."])
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), WebLegalSearcher(ddg_fn=lambda q, n: []), MLResourceScheduler(), cfg)

    events = [ev async for ev in run_revision_diff(runner, doc_v1_id=d1["id"], doc_v2_id=d2["id"])]
    structured = [e for e in events if e.event == "structured"][-1].data
    assert structured["diff"]["summary"]["high_risk_changes"] >= 1
    assert len(structured["diff"]["warnings"]) >= 1  # OCR warning surfaced!


@pytest.mark.asyncio
async def test_olawpkg_export_import_roundtrip_and_zip_slip_rejection_and_guest_qa(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    src_file = cfg.files_dir / "memo.md"
    src_file.write_text("# Записка\nОбязательство по ст. 309 ГК РФ.", encoding="utf-8")
    folder = repo.create_folder("База по аренде", "Описание", ["аренда"], notes_markdown="## Важное\nПроверить залог.")
    doc = repo.create_document(
        folder_id=folder["id"], session_id=None, title="memo.md",
        source_type="file", original_path=str(src_file), is_template=True, status="ready"
    )
    repo.replace_document_chunks(doc["id"], [{
        "chunk_index": 0, "content": "Обязательство по ст. 309 ГК РФ.",
        "content_stemmed": stem_russian_text("Обязательство по ст. 309 ГК РФ."),
        "locator": "блок 1", "embedding_blob": None, "embedding_model": None, "embedding_dim": None, "metadata": {}
    }])

    # Test guest Q&A mode (no web search, no history persisted in owner DB)
    ollama, _ = _mock_ollama(["Согласно документу, применяется ст. 309 ГК РФ [S1]."])
    search_calls = [0]

    def counting_ddg(q, n):
        search_calls[0] += 1
        return []

    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), WebLegalSearcher(ddg_fn=counting_ddg), MLResourceScheduler(), cfg)
    qa_events = [
        ev
        async for ev in run_smart_folder_qa(
            runner, folder_id=folder["id"], question="Какая статья указана?", allow_web_search=False, persist_history=False
        )
    ]
    assert any(e.event == "done" for e in qa_events)
    assert search_calls[0] == 0
    assert len(repo.list_sessions()) == 0

    # Export .olawpkg.zip and re-import
    pkg_path = cfg.exports_dir / "rent.olawpkg.zip"
    export_smart_folder_package(repo, folder["id"], pkg_path)
    assert pkg_path.exists()

    worker = IngestionWorker(repo, ollama, MLResourceScheduler(), cfg)
    imported = import_smart_folder_package(repo, worker, cfg, pkg_path)
    assert imported["folder"]["notes_markdown"] == "## Важное\nПроверить залог."
    imp_docs = repo.list_documents(folder_id=imported["folder"]["id"])
    assert len(imp_docs) == 1
    assert imp_docs[0]["is_template"] is True
    assert imp_docs[0]["status"] == "queued"

    # Malicious Zip-Slip package rejected
    evil_zip = tmp_path / "evil.olawpkg.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"name": "Evil", "documents": []}))
        zf.writestr("../pwn.txt", "boom")
    with pytest.raises(UnsafeArchiveError):
        import_smart_folder_package(repo, worker, cfg, evil_zip)
