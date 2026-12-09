import zipfile

import docx
from lxml import etree

from ollama_lawyer.services.diff_engine import compute_revision_diff
from ollama_lawyer.services.docx_tools import (
    RedlineEdit,
    apply_track_changes_docx,
    export_report_docx,
    extract_anchored_blocks,
    extract_template_placeholders,
    generate_from_template_docx,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def test_track_changes_inserts_real_ooxml_del_ins_comments_in_paragraphs_and_tables(tmp_path):
    src = tmp_path / "src.docx"
    d = docx.Document()
    d.add_paragraph("Оплата производится в течение 90 дней с момента подписания акта.")
    d.add_paragraph("Споры рассматриваются в суде по месту нахождения Исполнителя.")
    tbl = d.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Условие"
    tbl.cell(0, 1).text = "Значение"
    tbl.cell(1, 0).text = "Неустойка"
    tbl.cell(1, 1).text = "2% за каждый день просрочки"
    d.save(str(src))

    blocks = extract_anchored_blocks(src, None)
    assert any(b["anchor_id"] == "P1" for b in blocks)
    assert any(b["anchor_id"] == "T1.R2.C2" for b in blocks)

    edits = [
        RedlineEdit(
            id="e1",
            anchor_id="P1",
            target_quote="в течение 90 дней",
            replacement_text="в течение 10 рабочих дней",
            comment="Чрезмерно длительный срок оплаты; снижаем риск кассового разрыва.",
            risk_level="high",
            legal_basis="ст. 314 ГК РФ",
            citations=["S1"],
        ),
        RedlineEdit(
            id="e2",
            anchor_id="T1.R2.C2",
            target_quote="2% за каждый день просрочки",
            replacement_text="0,1% за каждый день просрочки, но не более 10% суммы",
            comment="Чрезмерная неустойка (730% годовых).",
            risk_level="high",
            legal_basis="ст. 333 ГК РФ",
            citations=["S1"],
        ),
        RedlineEdit(
            id="e3",
            anchor_id="P2",
            target_quote="Споры рассматриваются",
            replacement_text="",
            comment="Рекомендуется добавить обязательный претензионный порядок (30 дней).",
            risk_level="medium",
            legal_basis="ч. 5 ст. 4 АПК РФ",
            citations=["S1"],
            comment_only=True,
        ),
        RedlineEdit(
            id="e4",
            anchor_id="P999",
            target_quote="Несуществующая фраза договора",
            replacement_text="Новая фраза",
            comment="Проверка отката в сводную таблицу.",
            risk_level="low",
            legal_basis="",
            citations=[],
        ),
    ]

    out = tmp_path / "redlined.docx"
    stats = apply_track_changes_docx(src, None, edits, out)
    assert stats["applied_inline"] == 3
    assert stats["fallback_summary"] == 1
    assert out.exists()

    with zipfile.ZipFile(out, "r") as zf:
        names = set(zf.namelist())
        assert "word/comments.xml" in names
        doc_xml = etree.fromstring(zf.read("word/document.xml"))
        comments_xml = etree.fromstring(zf.read("word/comments.xml"))
        ct_xml = zf.read("[Content_Types].xml").decode("utf-8")
        rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")

        assert len(doc_xml.findall(f".//{{{W_NS}}}del")) >= 2
        assert len(doc_xml.findall(f".//{{{W_NS}}}ins")) >= 2
        assert len(doc_xml.findall(f".//{{{W_NS}}}commentRangeStart")) >= 3
        assert len(comments_xml.findall(f".//{{{W_NS}}}comment")) >= 3
        assert "comments.xml" in ct_xml
        assert "comments.xml" in rels_xml


def test_template_placeholder_fill_handles_split_word_runs_preserving_styles(tmp_path):
    tpl = tmp_path / "template.docx"
    d = docx.Document()
    p = d.add_paragraph()
    r1 = p.add_run("Заказчик: {{cli")
    r1.bold = True
    p.add_run("ent_")
    p.add_run("name}}, дата: [contract_date]")
    tbl = d.add_table(rows=1, cols=1)
    tbl.cell(0, 0).text = "Сумма: {{amount}}"
    d.save(str(tpl))

    placeholders = extract_template_placeholders(tpl)
    assert "client_name" in placeholders
    assert "contract_date" in placeholders
    assert "amount" in placeholders

    out = tmp_path / "filled.docx"
    generate_from_template_docx(
        tpl,
        values={"client_name": "ООО Вектор", "contract_date": "10.12.2026", "amount": "150 000 руб."},
        body_markdown=None,
        output_path=out,
    )
    loaded = docx.Document(str(out))
    assert "ООО Вектор" in loaded.paragraphs[0].text
    assert "10.12.2026" in loaded.paragraphs[0].text
    assert "150 000 руб." in loaded.tables[0].cell(0, 0).text


def test_export_report_docx_creates_valid_docx_with_citations(tmp_path):
    out = tmp_path / "report.docx"
    export_report_docx(
        title="Правовая позиция по спору",
        markdown_body="## Вывод\n- Требовать возврат средств [S1].\n\nОсновной текст анализа.",
        citations=[{"id": "S1", "title": "ГК РФ", "locator": "ст. 395", "quote": "Проценты за пользование...", "url": "https://pravo.gov.ru"}],
        output_path=out,
    )
    assert out.exists()
    loaded = docx.Document(str(out))
    full = "\n".join(p.text for p in loaded.paragraphs)
    assert "Правовая позиция по спору" in full
    assert "Требовать возврат средств" in full


def test_diff_engine_detects_subtle_hidden_legal_changes():
    v1 = (
        "1. Общие положения.\n\n"
        "2. Поставщик вправе задержать поставку на 5 дней. Штраф не превышает 1% (100 000 руб.)."
    )
    v2 = (
        "1. Общие положения.\n\n"
        "2. Поставщик обязан поставить товар за 3 дня. Штраф превышает 5% (500 000 руб.)."
    )
    diff = compute_revision_diff(v1, v2)
    assert diff["summary"]["changed_blocks"] == 1
    assert diff["summary"]["high_risk_changes"] >= 1
    high_changes = [c for c in diff["changes"] if c["heuristic_risk"] == "high"]
    assert len(high_changes) == 1
    reasons = " ".join(high_changes[0]["risk_reasons"]).lower()
    assert "модальност" in reasons
    assert "отрицани" in reasons
    assert "числ" in reasons or "сумм" in reasons
