import io
import socket

import docx
import httpx
import openpyxl
import pymupdf
import pytest
from lxml import etree
from odf.opendocument import OpenDocumentText
from odf.text import P as OdfP
from PIL import Image
from pptx import Presentation

from ollama_lawyer.ingestion import (
    DocumentParseError,
    ParsedDocument,
    ParsedSegment,
    chunk_document,
    parse_file,
    parse_video_url,
    parse_web_url,
    stem_russian_text,
)
from ollama_lawyer.services.security import OfflineBlockedError


def test_pdf_mixed_text_and_scanned_page_triggers_per_page_ocr(tmp_path):
    pdf_path = tmp_path / "mixed.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Договор поставки № 15 от 10.01.2026")
    # Page 2: raster image only (no text layer)
    p2 = doc.new_page()
    img = Image.new("RGB", (200, 80), color=(255, 255, 255))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    p2.insert_image(pymupdf.Rect(20, 20, 220, 100), stream=img_buf.getvalue())
    doc.save(str(pdf_path))
    doc.close()

    ocr_calls: list[int] = []

    def stub_ocr(img_bytes: bytes) -> str:
        ocr_calls.append(len(img_bytes))
        return "Распознанный текст со скана страницы 2"

    parsed = parse_file(pdf_path, ocr_fn=stub_ocr)
    assert len(ocr_calls) == 1  # Fired ONLY for page 2, never page 1
    assert any("стр. 1" in s.locator and "15" in s.text for s in parsed.segments)
    assert any("стр. 2" in s.locator and "скана страницы 2" in s.text for s in parsed.segments)


def test_encrypted_pdf_raises_clear_russian_error(tmp_path):
    pdf_path = tmp_path / "secret.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Конфиденциально")
    doc.save(
        str(pdf_path),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner",
        user_pw="user123",
    )
    doc.close()

    with pytest.raises(DocumentParseError) as exc_info:
        parse_file(pdf_path)
    assert "парол" in str(exc_info.value).lower()


def test_docx_extracts_paragraphs_tables_and_flags_existing_track_changes(tmp_path):
    docx_path = tmp_path / "contract.docx"
    d = docx.Document()
    p = d.add_paragraph("Раздел 1. Предмет договора.")
    # Inject real w:del and w:ins elements into XML to simulate counterparty revisions
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    del_el = etree.SubElement(p._p, f"{{{w_ns}}}del", {f"{{{w_ns}}}id": "1", f"{{{w_ns}}}author": "Контрагент"})
    del_r = etree.SubElement(del_el, f"{{{w_ns}}}r")
    del_t = etree.SubElement(del_r, f"{{{w_ns}}}delText")
    del_t.text = " 30 дней"
    ins_el = etree.SubElement(p._p, f"{{{w_ns}}}ins", {f"{{{w_ns}}}id": "2", f"{{{w_ns}}}author": "Контрагент"})
    ins_r = etree.SubElement(ins_el, f"{{{w_ns}}}r")
    ins_t = etree.SubElement(ins_r, f"{{{w_ns}}}t")
    ins_t.text = " 5 дней"

    tbl = d.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "Сумма"
    tbl.cell(0, 1).text = "100 000 руб."
    d.save(str(docx_path))

    parsed = parse_file(docx_path)
    joined = "\n".join(s.text for s in parsed.segments)
    assert "5 дней" in joined
    assert "100 000 руб." in joined
    assert parsed.metadata.get("has_existing_revisions") is True
    assert len(parsed.metadata.get("existing_revisions", [])) >= 2


def test_cp1251_rtf_and_txt_and_odt_and_md_and_csv(tmp_path):
    # RTF with Windows-1251 hex escapes for "Привет мир"
    rtf_bytes = (
        r"{\rtf1\ansi\ansicpg1251\deff0 "
        + "".join(f"\\'{b:02x}" for b in "Договор аренды помещения".encode("cp1251"))
        + "}"
    ).encode("ascii")
    rtf_path = tmp_path / "lease.rtf"
    rtf_path.write_bytes(rtf_bytes)
    p_rtf = parse_file(rtf_path)
    assert "Договор аренды помещения" in "\n".join(s.text for s in p_rtf.segments)

    # TXT in cp1251
    txt_path = tmp_path / "notice.txt"
    txt_path.write_bytes("Претензия о возврате денежных средств".encode("cp1251"))
    p_txt = parse_file(txt_path)
    assert "Претензия о возврате" in "\n".join(s.text for s in p_txt.segments)

    # ODT
    odt_path = tmp_path / "claim.odt"
    odt_doc = OpenDocumentText()
    odt_doc.text.addElement(OdfP(text="Исковое заявление о взыскании неустойки"))
    odt_doc.save(str(odt_path))
    p_odt = parse_file(odt_path)
    assert "Исковое заявление" in "\n".join(s.text for s in p_odt.segments)

    # MD & CSV
    md_path = tmp_path / "memo.md"
    md_path.write_text("# Позиция\nСтатья 395 ГК РФ применима.", encoding="utf-8")
    p_md = parse_file(md_path)
    assert "Статья 395 ГК РФ" in "\n".join(s.text for s in p_md.segments)

    csv_path = tmp_path / "payments.csv"
    csv_path.write_bytes("Дата;Сумма\n01.02.2026;50000\n".encode("cp1251"))
    p_csv = parse_file(csv_path)
    assert "50000" in "\n".join(s.text for s in p_csv.segments)


def test_office_xlsx_and_pptx_preserve_sheet_and_slide_locators(tmp_path):
    xlsx_path = tmp_path / "schedule.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "График платежей"
    ws1.append(["Этап", "Сумма"])
    ws1.append(["Аванс", 250000])
    ws2 = wb.create_sheet("Штрафы")
    ws2.append(["Пункт", "Процент"])
    ws2.append(["п. 5.2", "0.5%"])
    wb.save(str(xlsx_path))

    p_xlsx = parse_file(xlsx_path)
    assert any("График платежей" in s.locator and "250000" in s.text for s in p_xlsx.segments)
    assert any("Штрафы" in s.locator and "0.5%" in s.text for s in p_xlsx.segments)

    pptx_path = tmp_path / "deck.pptx"
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "Условия рекламной акции"
    s1.notes_slide.notes_text_frame.text = "Важно добавить erid в описании"
    prs.save(str(pptx_path))

    p_pptx = parse_file(pptx_path)
    assert any("Слайд 1" in s.locator and "рекламной акции" in s.text for s in p_pptx.segments)
    assert any("erid" in s.text for s in p_pptx.segments)


def test_doc_and_ppt_fallback_warning_when_office_missing(tmp_path, monkeypatch):
    import ollama_lawyer.ingestion.parsers_text as pt

    monkeypatch.setattr(pt, "_find_soffice", lambda: None)
    monkeypatch.setattr(pt, "_convert_via_windows_com", lambda path, ext: None)

    doc_path = tmp_path / "legacy.doc"
    doc_path.write_bytes(b"\xd0\xcf\x11\xe0" + "Договор подряда старого формата".encode("utf-16-le"))
    parsed = parse_file(doc_path)
    assert len(parsed.warnings) >= 1
    assert "Договор подряда" in "\n".join(s.text for s in parsed.segments)


@pytest.mark.asyncio
async def test_html_ad_full_mode_preserves_footer_erid_and_banner_alt():
    html = """<!doctype html><html lang="ru"><head><title>Акция банка</title></head><body>
    <header><span>Реклама</span></header>
    <main><article><h1>Кредит под 0% всем!</h1><p>Оформите заявку за 2 минуты онлайн без справок.</p>
    <img src="/banner.png" alt="Скидка 50% и лучший кредит №1"></article></main>
    <footer><p>Реклама. ПАО «ТестБанк», ИНН 7701234567, erid: 2VtzqX12345. ПСК 24,5%–39,9%.</p></footer>
    </body></html>"""

    def fake_resolver(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        parsed_ad = await parse_web_url(
            "https://promo.example/offer",
            mode="ad_full",
            http_client=client,
            resolver=fake_resolver,
        )
        ad_text = "\n".join(s.text for s in parsed_ad.segments)
        assert "erid: 2VtzqX12345" in ad_text
        assert "лучший кредит №1" in ad_text
        assert "ПСК 24,5%" in ad_text

        with pytest.raises(OfflineBlockedError):
            await parse_web_url("https://promo.example/offer", offline_mode=True)


def test_image_audio_video_parsers_cap_keyframes_and_preserve_timestamps(tmp_path):
    # Image OCR
    img_path = tmp_path / "banner.png"
    Image.new("RGB", (100, 50), color=(255, 255, 255)).save(img_path)
    p_img = parse_file(img_path, ocr_fn=lambda b: "Реклама. erid: ABC123")
    assert any("erid: ABC123" in s.text for s in p_img.segments)

    # Audio with mocked whisper
    audio_path = tmp_path / "call.mp3"
    audio_path.write_bytes(b"ID3fake")

    def fake_whisper(path):
        return [
            {"start": 0.0, "end": 15.0, "text": "Мы согласовали поставку до 1 мая."},
            {"start": 15.0, "end": 32.0, "text": "Неустойка составит 0.1% в день."},
        ]

    p_aud = parse_file(audio_path, whisper_fn=fake_whisper)
    assert any("[00:00–00:15]" in s.locator for s in p_aud.segments)
    assert any("[00:15–00:32]" in s.locator for s in p_aud.segments)

    # Video with 12 frames -> must cap to <= 8
    video_path = tmp_path / "spot.mp4"
    video_path.write_bytes(b"fake_mp4")
    fake_frames = [(float(i * 3), f"frame_{i}".encode()) for i in range(12)]
    p_vid = parse_file(
        video_path,
        whisper_fn=fake_whisper,
        ocr_fn=lambda b: f"Текст {b.decode()}",
        frame_extractor_fn=lambda p, max_frames: fake_frames[:max_frames],
        max_video_keyframes=8,
    )
    frame_segments = [s for s in p_vid.segments if s.metadata.get("kind") == "video_frame"]
    assert len(frame_segments) <= 8
    assert any("frame_0" in s.text for s in frame_segments)


@pytest.mark.asyncio
async def test_video_url_offline_blocked():
    with pytest.raises(OfflineBlockedError):
        await parse_video_url("https://youtube.com/watch?v=dQw4w9WgXcQ", offline_mode=True)


def test_legal_chunker_preserves_article_headings_and_russian_stemming():
    doc = ParsedDocument(
        title="Договор.docx",
        segments=[
            ParsedSegment(
                text=(
                    "Раздел 1. Предмет договора\n"
                    "п. 1.1 Поставщик обязуется передать товар покупателю.\n\n"
                    "Раздел 2. Ответственность сторон\n"
                    "п. 2.1 При просрочке начисляются проценты по ст. 395 ГК РФ."
                ),
                locator="стр. 1",
                metadata={},
            )
        ],
        warnings=[],
        metadata={},
    )
    chunks = chunk_document(doc, max_chars=140, overlap_chars=20)
    assert len(chunks) >= 2
    assert any("Раздел 2" in c["locator"] or "п. 2.1" in c["locator"] for c in chunks)
    assert "неустойк" in stem_russian_text("неустойки и неустойкой")
