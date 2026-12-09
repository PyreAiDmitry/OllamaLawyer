import asyncio
import io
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
from ollama_lawyer.ingestion import ParsedDocument, ParsedSegment, chunk_document, parse_file
from ollama_lawyer.ingestion.parsers_media import parse_html_content, parse_video_url
from ollama_lawyer.ingestion.worker import IngestionWorker
from ollama_lawyer.main import create_app
from ollama_lawyer.rag.retrieval import HybridRetriever
from ollama_lawyer.services.citation_verifier import verify_response
from ollama_lawyer.services.diff_engine import compute_revision_diff
from ollama_lawyer.services.docx_tools import (
    RedlineEdit,
    apply_track_changes_docx,
    generate_from_template_docx,
)
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.scheduler import MLResourceScheduler
from ollama_lawyer.services.security import sanitize_search_query
from ollama_lawyer.services.web_search import WebLegalSearcher
from ollama_lawyer.workflows.base import WorkflowRunner
from ollama_lawyer.workflows.case_analysis import run_revision_diff
from ollama_lawyer.workflows.document_ops import run_document_draft, run_document_review
from ollama_lawyer.workflows.smart_folder_qa import (
    export_smart_folder_package,
    import_smart_folder_package,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REPO_ROOT = Path(__file__).resolve().parent.parent


# C1: Multiple Track Changes edits on the same paragraph must preserve both edits, formatting, & valid comments
def test_c1_multiple_track_changes_same_paragraph_preserve_both_and_comments(tmp_path):
    src = tmp_path / "multi.docx"
    d = docx.Document()
    p = d.add_paragraph()
    r = p.add_run("Срок оплаты 90 дней, а неустойка 3% за каждый день просрочки.")
    r.bold = True
    d.save(str(src))

    edits = [
        RedlineEdit(
            id="E1", anchor_id="P1", target_quote="90 дней", replacement_text="10 рабочих дней",
            comment="Сократить срок оплаты", risk_level="high", legal_basis="ст. 314 ГК РФ",
        ),
        RedlineEdit(
            id="E2", anchor_id="P1", target_quote="3% за каждый день", replacement_text="0,1% за каждый день",
            comment="Снизить неустойку", risk_level="high", legal_basis="ст. 333 ГК РФ",
        ),
    ]
    out = tmp_path / "multi_out.docx"
    stats = apply_track_changes_docx(src, None, edits, out)
    assert stats["applied_inline"] == 2
    assert stats["fallback_summary"] == 0

    with zipfile.ZipFile(out, "r") as zf:
        doc_xml = etree.fromstring(zf.read("word/document.xml"))
        comments_xml = etree.fromstring(zf.read("word/comments.xml"))
        dels = ["".join(el.itertext()) for el in doc_xml.findall(f".//{{{W_NS}}}del")]
        ins = ["".join(el.itertext()) for el in doc_xml.findall(f".//{{{W_NS}}}ins")]
        assert "90 дней" in dels and "3% за каждый день" in dels
        assert "10 рабочих дней" in ins and "0,1% за каждый день" in ins
        range_ids = {el.get(f"{{{W_NS}}}id") for el in doc_xml.findall(f".//{{{W_NS}}}commentRangeStart")}
        comment_ids = {el.get(f"{{{W_NS}}}id") for el in comments_xml.findall(f".//{{{W_NS}}}comment")}
        assert len(range_ids) == 2
        assert range_ids == comment_ids  # zero orphaned comments!
        # Bold run formatting preserved on untouched prefix/suffix or runs
        assert len(doc_xml.findall(f".//{{{W_NS}}}b")) >= 1


# C2: .docx export must NOT crash with KeyError when English built-in styles ("Table Grid", "Heading 1", "List Bullet") are absent
def test_c2_docx_export_handles_missing_english_builtin_styles(tmp_path):
    src = tmp_path / "minimal_styles.docx"
    d = docx.Document()
    d.add_paragraph("Оплата в течение 60 дней.")
    d.save(str(src))

    # Strip "Heading 1", "Heading 2", "Table Grid", "List Bullet" from word/styles.xml (like LibreOffice/Russian Word/1C)
    stripped = tmp_path / "no_en_styles.docx"
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(stripped, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/styles.xml":
                root = etree.fromstring(data)
                for st in list(root.findall(f"{{{W_NS}}}style")):
                    name_el = st.find(f"{{{W_NS}}}name")
                    if name_el is not None and name_el.get(f"{{{W_NS}}}val") in (
                        "heading 1", "heading 2", "Heading 1", "Heading 2", "Table Grid", "List Bullet"
                    ):
                        root.remove(st)
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
            zout.writestr(item, data)

    out_redline = tmp_path / "out_redline.docx"
    stats = apply_track_changes_docx(
        stripped, None,
        [RedlineEdit(id="E1", anchor_id="P1", target_quote="60 дней", replacement_text="10 дней", comment="Срок")],
        out_redline,
    )
    assert stats["applied_inline"] == 1 and out_redline.exists()

    out_tpl = tmp_path / "out_tpl.docx"
    generate_from_template_docx(stripped, {"x": "1"}, "## Заголовок\n- Пункт списка", out_tpl)
    assert out_tpl.exists()


# C3: Ad-hoc file uploaded BEFORE starting Modes 1/3/5A is bound to new session and actually seen by the LLM
@pytest.mark.asyncio
async def test_c3_adhoc_file_uploaded_before_workflow_is_bound_and_retrieved(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    seen_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(404, json={"error": "no embed"})
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            seen_prompts.append(json.dumps(body["messages"], ensure_ascii=False))
            lines = [
                json.dumps({"message": {"content": "Согласно претензии [S1], долг 777000 руб."}, "done": False}),
                json.dumps({"message": {"content": ""}, "done": True}),
            ]
            return httpx.Response(200, content=("\n".join(lines) + "\n").encode("utf-8"))
        return httpx.Response(200, json={"version": "0.6", "models": []})

    app = create_app(
        config=cfg,
        ollama_client=OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler)),
        searcher=WebLegalSearcher(ddg_fn=lambda q, n: []),
    )
    async with app.router.lifespan_context(app):
        t = httpx.ASGITransport(app=app, client=("127.0.0.1", 52001))
        async with httpx.AsyncClient(transport=t, base_url="http://127.0.0.1:8000") as client:
            up = await client.post(
                "/api/workflows/sessions/adhoc-upload",
                files={"file": ("pre_claim.txt", "СЕКРЕТНЫЙ_НОМЕР_9988 по договору поставки.".encode("utf-8"), "text/plain")},
            )
            assert up.status_code == 200
            doc_id = up.json()["id"]
            for _ in range(50):
                d = (await client.get(f"/api/folders/documents/{doc_id}/content")).json()["document"]
                if d["status"] == "ready":
                    break
                await asyncio.sleep(0.05)

            sse = await client.post(
                "/api/workflows/legal_position/run",
                json={
                    "prompt": "Собери позицию по прикреплённому документу",
                    "document_ids": [doc_id],
                    "web_search_enabled": False,
                },
            )
            assert sse.status_code == 200
            assert any("СЕКРЕТНЫЙ_НОМЕР_9988" in p for p in seen_prompts)
            doc_after = (await client.get(f"/api/folders/documents/{doc_id}/content")).json()["document"]
            assert doc_after["session_id"] is not None


# C4: parse_video_url must run blocking yt-dlp/whisper off the asyncio event loop
@pytest.mark.asyncio
async def test_c4_parse_video_url_does_not_block_event_loop(monkeypatch):
    import time
    import ollama_lawyer.ingestion.parsers_media as pm

    def slow_sync(*args, **kwargs):
        time.sleep(0.15)
        return ParsedDocument(title="v", segments=[ParsedSegment(text="ok", locator="[00:00]")])

    monkeypatch.setattr(pm, "_parse_video_url_sync", slow_sync)
    monkeypatch.setattr(pm, "validate_public_url", lambda u, resolver=None: u)

    ticks = 0

    async def ticker():
        nonlocal ticks
        for _ in range(5):
            await asyncio.sleep(0.02)
            ticks += 1

    res, _ = await asyncio.gather(parse_video_url("https://video.example/v1"), ticker())
    assert res.title == "v"
    assert ticks == 5  # Event loop stayed responsive!


# C5: Windows .bat files MUST use CRLF line endings and .gitattributes must enforce *.bat text eol=crlf
def test_c5_windows_bat_scripts_use_crlf_and_gitattributes():
    gitattributes = REPO_ROOT / ".gitattributes"
    assert gitattributes.exists()
    ga_txt = gitattributes.read_text(encoding="utf-8")
    assert "*.bat" in ga_txt and "eol=crlf" in ga_txt

    for bat_name in ("install.bat", "start.bat"):
        raw = (REPO_ROOT / "scripts" / bat_name).read_bytes()
        assert b"\r\n" in raw
        assert raw.replace(b"\r\n", b"").find(b"\n") == -1


# I1: Mode 2B template draft with broken/empty LLM JSON must NOT produce a blank 0-word .docx
@pytest.mark.asyncio
async def test_i1_template_draft_broken_json_still_produces_nonempty_docx(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    tpl_path = cfg.files_dir / "tpl.docx"
    d = docx.Document()
    d.add_paragraph("ДОГОВОР С {{counterparty}}")
    d.save(str(tpl_path))

    folder = repo.create_folder("Шаблоны")
    tpl_doc = repo.create_document(
        folder_id=folder["id"], session_id=None, title="tpl.docx",
        source_type="file", original_path=str(tpl_path), is_template=True, status="ready",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(404)
        lines = [
            json.dumps({"message": {"content": "Проект договора с ООО «Бета».\n```json\n{broken\n```"}, "done": False}),
            json.dumps({"message": {"content": ""}, "done": True}),
        ]
        return httpx.Response(200, content=("\n".join(lines) + "\n").encode("utf-8"))

    ollama = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), WebLegalSearcher(ddg_fn=lambda q, n: []), MLResourceScheduler(), cfg)
    events = [ev async for ev in run_document_draft(runner, instructions="Подготовь договор", template_document_id=tpl_doc["id"], folder_ids=[folder["id"]])]
    out_path = Path([e for e in events if e.event == "structured"][-1].data["generated_docx_path"])
    assert out_path.exists()
    loaded = docx.Document(str(out_path))
    full_text = "\n".join(p.text for p in loaded.paragraphs).strip()
    assert len(full_text) > 10  # Never blank 0-word docx!


# I3: ad_full HTML parser must keep body text on div-based landing pages that have <header> but no <main>/<article>
def test_i3_html_ad_full_preserves_div_landing_body_when_header_present():
    html = (
        "<html><body><header>Навигация</header>"
        "<div class='hero'><h1>Суперкредит 0% без справок!</h1><p>Только сегодня 500 000 руб.</p></div>"
        "<footer>Реклама erid: 2Vtzq999</footer></body></html>"
    ).encode("utf-8")
    parsed = parse_html_content(html, title="Tilda landing", mode="ad_full")
    full = parsed.full_text
    assert "Суперкредит 0%" in full
    assert "erid: 2Vtzq999" in full


# I4: PII sanitizer strips Russian ФИО, street addresses, and monetary sums
def test_i4_pii_sanitizer_strips_fio_address_and_money():
    raw = "Иванов Иван Иванович г. Москва ул. Ленина д. 15 кв. 4 сумма 1 500 000 руб. просрочка ст 395 ГК РФ"
    cleaned = sanitize_search_query(raw)
    assert "Иванов" not in cleaned
    assert "Ленина" not in cleaned
    assert "1 500 000" not in cleaned
    assert "395 ГК РФ" in cleaned


# I5 & I6: Smart folder notes included in standard workflows; doc_review deduplicates colliding LLM edit IDs & reads folder_ids
@pytest.mark.asyncio
async def test_i5_i6_folder_notes_in_standard_workflow_and_unique_doc_review_edit_ids(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    folder = repo.create_folder("Дело с заметками", notes_markdown="КЛЮЧЕВОЙ_ФАКТ_ИЗ_ЗАМЕТОК: срок 14 дней.")
    src_docx = cfg.files_dir / "c.docx"
    d = docx.Document()
    for i in range(10):
        d.add_paragraph(f"Пункт {i + 1}. " + ("Текст раздела договора. " * 15))
    d.save(str(src_docx))
    doc = repo.create_document(folder_id=folder["id"], session_id=None, title="c.docx", source_type="file", original_path=str(src_docx), status="ready")

    seen_bodies: list[str] = []
    call_idx = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(404)
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(json.dumps(body["messages"], ensure_ascii=False))
        call_idx[0] += 1
        # Deliberately emit colliding "id": "E1" in EVERY map-reduce section!
        reply = (
            f"Анализ части {call_idx[0]} [S1].\n```json\n"
            + json.dumps({"edits": [{"id": "E1", "anchor_id": f"P{call_idx[0]}", "target_quote": f"Пункт {call_idx[0]}.", "replacement_text": f"П. {call_idx[0]}.", "comment": "Правка"}]})
            + "\n```"
        )
        lines = [json.dumps({"message": {"content": reply}, "done": False}), json.dumps({"message": {"content": ""}, "done": True})]
        return httpx.Response(200, content=("\n".join(lines) + "\n").encode("utf-8"))

    ollama = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), WebLegalSearcher(ddg_fn=lambda q, n: []), MLResourceScheduler(), cfg)

    events = [ev async for ev in run_document_review(runner, document_id=doc["id"], folder_ids=[folder["id"]], section_char_budget=900)]
    edits = [e for e in events if e.event == "structured"][-1].data["edits"]
    ids = [e["id"] for e in edits]
    assert len(ids) >= 2 and len(ids) == len(set(ids))  # Strictly unique IDs!
    assert any("КЛЮЧЕВОЙ_ФАКТ_ИЗ_ЗАМЕТОК" in b for b in seen_bodies)


# I7: Month-word Russian date shifts flagged as non-low risk; chunk overlap does not create spurious V1/V2 diffs
def test_i7_month_word_date_shift_and_overlap_free_diff():
    diff = compute_revision_diff("Срок исполнения до 15 января 2026 года.", "Срок исполнения до 15 марта 2026 года.")
    assert diff["changes"][0]["heuristic_risk"] in ("high", "medium")
    assert any("дат" in r.lower() or "срок" in r.lower() for r in diff["changes"][0]["risk_reasons"])

    # Verify chunker records overlap_prefix_len so reconstructing text produces exact original without duplicate overlap tails
    long_text = "\n".join(f"Строка {i}: подробное условие договора поставки оборудования." for i in range(40))
    doc = ParsedDocument(title="t.txt", segments=[ParsedSegment(text=long_text, locator="стр. 1")])
    chunks = chunk_document(doc, max_chars=400, overlap_chars=80)
    assert len(chunks) >= 3
    assert any(c["metadata"].get("overlap_prefix_len", 0) > 0 for c in chunks[1:])


# I8: Citation Verifier rejects incidental contract numbers ("Договор № 333") and recognizes full Federal Law citations
def test_i8_citation_verifier_rejects_incidental_number_and_parses_federal_law():
    sources = [
        {
            "id": "S1",
            "title": "Договор № 333",
            "locator": "п. 1",
            "origin": "local_doc",
            "quote": "Договор № 333 от 01.01.2026: ответственность сторон по ст. 395 ГК РФ.",
        },
        {
            "id": "S2",
            "title": "ФЗ № 38-ФЗ «О рекламе»",
            "locator": "ст. 18.1 ФЗ № 38-ФЗ",
            "origin": "builtin_reference",
            "quote": "Статья 18.1 ФЗ № 38-ФЗ «О рекламе»: маркировка интернет-рекламы ERID.",
        },
    ]
    text = (
        "Начислить проценты по ст. 395 ГК РФ [S1] и снизить по ст. 333 ГК РФ [S1]. "
        "Маркировка требуется по ч. 1 ст. 18.1 Федерального закона от 13.03.2006 № 38-ФЗ [S2]."
    )
    report = verify_response(text, sources)
    assert any("333" in u["label"] for u in report.unverified_claims)
    assert not any("395" in u["label"] for u in report.unverified_claims)
    assert not any("18.1" in u["label"] for u in report.unverified_claims)


# I9: Renamed document in .olawpkg.zip preserves original file extension on re-import
def test_i9_olawpkg_preserves_extension_for_renamed_docs(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    src_md = cfg.files_dir / "orig.md"
    src_md.write_text("# Заметка\nТекст договора", encoding="utf-8")
    folder = repo.create_folder("Папка")
    repo.create_document(
        folder_id=folder["id"], session_id=None, title="Мой договор без расширения",
        source_type="file", original_path=str(src_md), status="ready",
    )

    pkg = cfg.exports_dir / "renamed.olawpkg.zip"
    export_smart_folder_package(repo, folder["id"], pkg)

    ollama = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    worker = IngestionWorker(repo, ollama, MLResourceScheduler(), cfg)
    imported = import_smart_folder_package(repo, worker, cfg, pkg)
    imp_doc = imported["documents"][0]
    assert Path(imp_doc["original_path"]).suffix == ".md"


# I12: Session deletion cleans ad-hoc disk files; PATCH /api/settings validates types and bounds
@pytest.mark.asyncio
async def test_i12_session_delete_unlinks_adhoc_file_and_settings_validation(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    app = create_app(
        config=cfg,
        ollama_client=OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"version": "0.6", "models": []}))),
        searcher=WebLegalSearcher(ddg_fn=lambda q, n: []),
    )
    async with app.router.lifespan_context(app):
        t = httpx.ASGITransport(app=app, client=("127.0.0.1", 52002))
        async with httpx.AsyncClient(transport=t, base_url="http://127.0.0.1:8000") as client:
            bad = await client.patch("/api/settings", json={"default_num_ctx": "not-an-int"})
            assert bad.status_code == 422
            bad_url = await client.patch("/api/settings", json={"ollama_url": "file:///etc/passwd"})
            assert bad_url.status_code == 422

            # Create session + attach ad-hoc file -> delete session -> verify disk file removed
            sess = app.state.repo.create_session(mode="legal_position", title="Tmp")
            att = await client.post(
                f"/api/workflows/sessions/{sess['id']}/attach",
                files={"file": ("temp.txt", b"hello", "text/plain")},
            )
            disk_path = Path(att.json()["original_path"])
            assert disk_path.exists()
            assert (await client.delete(f"/api/sessions/{sess['id']}")).status_code == 200
            assert not disk_path.exists()


# I13: parse_docx extracts footnotes and w:sdt content controls
def test_i13_parse_docx_extracts_footnotes_and_sdt(tmp_path):
    p = tmp_path / "sdt_fn.docx"
    d = docx.Document()
    d.add_paragraph("Основной текст.")
    # Inject a w:sdt content control into body
    sdt = etree.SubElement(d.element.body, f"{{{W_NS}}}sdt")
    sdt_content = etree.SubElement(sdt, f"{{{W_NS}}}sdtContent")
    sdt_p = etree.SubElement(sdt_content, f"{{{W_NS}}}p")
    sdt_r = etree.SubElement(sdt_p, f"{{{W_NS}}}r")
    sdt_t = etree.SubElement(sdt_r, f"{{{W_NS}}}t")
    sdt_t.text = "Текст из элемента управления SDT"
    d.save(str(p))

    # Inject word/footnotes.xml into the zip
    with_fn = tmp_path / "with_fn.docx"
    footnotes_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:footnotes xmlns:w="{W_NS}">'
        f'<w:footnote w:id="1"><w:p><w:r><w:t>Сноска: процентная ставка 18% годовых.</w:t></w:r></w:p></w:footnote>'
        f'</w:footnotes>'
    ).encode("utf-8")
    with zipfile.ZipFile(p, "r") as zin, zipfile.ZipFile(with_fn, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("word/footnotes.xml", footnotes_xml)

    parsed = parse_file(with_fn)
    full = parsed.full_text
    assert "Текст из элемента управления SDT" in full
    assert "процентная ставка 18% годовых" in full
