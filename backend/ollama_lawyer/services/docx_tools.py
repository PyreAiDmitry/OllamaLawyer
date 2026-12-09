from __future__ import annotations

import copy
import difflib
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import docx
from docx.shared import Pt, RGBColor
from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
COMMENTS_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
COMMENTS_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"


@dataclass
class RedlineEdit:
    id: str
    anchor_id: str = ""
    target_quote: str = ""
    replacement_text: str = ""
    comment: str = ""
    risk_level: str = "medium"
    legal_basis: str = ""
    citations: list[str] = field(default_factory=list)
    comment_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "anchor_id": self.anchor_id,
            "target_quote": self.target_quote,
            "replacement_text": self.replacement_text,
            "comment": self.comment,
            "risk_level": self.risk_level,
            "legal_basis": self.legal_basis,
            "citations": self.citations,
            "comment_only": self.comment_only,
        }


def _w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def _has_style(doc: docx.Document, style_name: str) -> bool:
    try:
        return style_name in doc.styles
    except Exception:
        return False


def _safe_add_heading(doc: docx.Document, text: str, level: int = 1) -> Any:
    style_name = "Title" if level == 0 else f"Heading {level}"
    if _has_style(doc, style_name):
        return doc.add_heading(text, level=level)
    p = doc.add_paragraph()
    r = p.add_run(text)
    r.bold = True
    r.font.size = Pt(16 if level == 0 else 14 if level == 1 else 12.5 if level == 2 else 11.5)
    return p


def _safe_add_bullet(doc: docx.Document, text: str) -> Any:
    if _has_style(doc, "List Bullet"):
        return doc.add_paragraph(text, style="List Bullet")
    return doc.add_paragraph(f"• {text}")


def _safe_set_table_grid(doc: docx.Document, tbl: Any) -> None:
    if _has_style(doc, "Table Grid"):
        tbl.style = "Table Grid"
        return
    # Manual OOXML borders fallback when "Table Grid" is missing (LibreOffice / Russian templates / 1C)
    tbl_pr = tbl._tbl.tblPr
    if tbl_pr is None:
        tbl_pr = etree.SubElement(tbl._tbl, _w("tblPr"))
    borders = etree.SubElement(tbl_pr, _w("tblBorders"))
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = etree.SubElement(borders, _w(edge))
        el.set(_w("val"), "single")
        el.set(_w("sz"), "4")
        el.set(_w("space"), "0")
        el.set(_w("color"), "BFBFBF")


def extract_anchored_blocks(
    docx_path: Path | None,
    plain_text: str | None = None,
) -> list[dict[str, str]]:
    """Extracts numbered blocks ([P1], [T1.R1.C1]) so LLMs anchor redline edits precisely."""
    blocks: list[dict[str, str]] = []
    if docx_path is not None and Path(docx_path).exists() and Path(docx_path).suffix.lower() == ".docx":
        doc = docx.Document(str(docx_path))
        p_idx = 0
        t_idx = 0
        for child in doc.element.body:
            local = etree.QName(child).localname if isinstance(child.tag, str) else ""
            if local == "p":
                txt = "".join(t.text or "" for t in child.findall(f".//{_w('t')}")).strip()
                if txt:
                    p_idx += 1
                    blocks.append({"anchor_id": f"P{p_idx}", "text": txt, "kind": "paragraph"})
            elif local == "tbl":
                t_idx += 1
                for r_i, tr in enumerate(child.findall(_w("tr")), start=1):
                    for c_i, tc in enumerate(tr.findall(_w("tc")), start=1):
                        txt = " ".join(
                            "".join(t.text or "" for t in p.findall(f".//{_w('t')}")).strip()
                            for p in tc.findall(_w("p"))
                        ).strip()
                        if txt:
                            blocks.append(
                                {
                                    "anchor_id": f"T{t_idx}.R{r_i}.C{c_i}",
                                    "text": txt,
                                    "kind": "table_cell",
                                }
                            )
        return blocks

    text = (plain_text or "").strip()
    for idx, para in enumerate(re.split(r"\n{2,}", text), start=1):
        p_clean = para.strip()
        if p_clean:
            blocks.append({"anchor_id": f"P{idx}", "text": p_clean, "kind": "paragraph"})
    return blocks


def _make_run_element(
    text: str,
    *,
    deleted: bool = False,
    rpr_template: etree._Element | None = None,
) -> etree._Element:
    r = etree.Element(_w("r"))
    if rpr_template is not None:
        r.append(copy.deepcopy(rpr_template))
    t_tag = _w("delText") if deleted else _w("t")
    t = etree.SubElement(r, t_tag)
    if text.startswith(" ") or text.endswith(" ") or "  " in text:
        t.set(f"{{{XML_NS}}}space", "preserve")
    t.text = text
    return r


def _paragraph_text_and_first_rpr(p_el: etree._Element) -> tuple[str, etree._Element | None]:
    parts: list[str] = []
    first_rpr: etree._Element | None = None
    for child in p_el:
        local = etree.QName(child).localname if isinstance(child.tag, str) else ""
        if local == "del":
            continue
        if local == "r" and first_rpr is None:
            rpr = child.find(_w("rPr"))
            if rpr is not None:
                first_rpr = copy.deepcopy(rpr)
        for t in child.findall(f".//{_w('t')}"):
            if t.text:
                parts.append(t.text)
    return "".join(parts), first_rpr


def _locate_edit_span(full_text: str, edit: RedlineEdit) -> tuple[int, int] | None:
    quote = (edit.target_quote or "").strip()
    if quote:
        idx = full_text.find(quote)
        if idx == -1:
            idx = full_text.lower().find(quote.lower())
        if idx != -1:
            return idx, idx + len(quote)
        ratio = difflib.SequenceMatcher(None, full_text.lower(), quote.lower()).ratio()
        if ratio >= 0.55:
            return 0, len(full_text)
        return None
    if edit.comment_only:
        return 0, len(full_text)
    return None


def _apply_edits_batch_to_paragraph_xml(
    p_el: etree._Element,
    edit_entries: list[tuple[RedlineEdit, int | None]],
    *,
    rev_id_counter: list[int],
    author: str,
    iso_date: str,
) -> tuple[list[tuple[RedlineEdit, int | None]], list[RedlineEdit]]:
    """Applies multiple non-overlapping Track Changes & comments to a single w:p in ONE pass.

    Preserves <w:pPr>, sample <w:rPr> formatting, and any pre-existing counterparty <w:del> nodes.
    Returns (applied_entries, unapplied_edits) so callers never register orphaned comment IDs.
    """
    full_text, rpr_tpl = _paragraph_text_and_first_rpr(p_el)
    if not full_text.strip():
        return [], [e for e, _ in edit_entries]

    located: list[tuple[int, int, RedlineEdit, int | None]] = []
    unapplied: list[RedlineEdit] = []
    for edit, cid in edit_entries:
        span = _locate_edit_span(full_text, edit)
        if span is None:
            unapplied.append(edit)
        else:
            located.append((span[0], span[1], edit, cid))

    if not located:
        return [], unapplied

    # Sort by start offset and accept non-overlapping spans; overlapping ones go cleanly to fallback table
    located.sort(key=lambda item: (item[0], item[1]))
    accepted: list[tuple[int, int, RedlineEdit, int | None]] = []
    last_end = 0
    for start, end, edit, cid in located:
        if start < last_end:
            unapplied.append(edit)
            continue
        accepted.append((start, end, edit, cid))
        last_end = end

    # Preserve <w:pPr> and any pre-existing counterparty <w:del> elements at end/start
    ppr = p_el.find(_w("pPr"))
    existing_dels = [copy.deepcopy(c) for c in p_el if isinstance(c.tag, str) and etree.QName(c).localname == "del"]

    for child in list(p_el):
        if child is not ppr:
            p_el.remove(child)

    for prev_del in existing_dels:
        p_el.append(prev_del)

    cursor = 0
    for start, end, edit, cid in accepted:
        if start > cursor:
            p_el.append(_make_run_element(full_text[cursor:start], rpr_template=rpr_tpl))

        matched = full_text[start:end]
        if cid is not None:
            crs = etree.Element(_w("commentRangeStart"))
            crs.set(_w("id"), str(cid))
            p_el.append(crs)

        if edit.comment_only or not edit.replacement_text:
            p_el.append(_make_run_element(matched, rpr_template=rpr_tpl))
        else:
            del_id = rev_id_counter[0]
            rev_id_counter[0] += 1
            ins_id = rev_id_counter[0]
            rev_id_counter[0] += 1

            del_el = etree.Element(_w("del"))
            del_el.set(_w("id"), str(del_id))
            del_el.set(_w("author"), author)
            del_el.set(_w("date"), iso_date)
            del_el.append(_make_run_element(matched, deleted=True, rpr_template=rpr_tpl))
            p_el.append(del_el)

            ins_el = etree.Element(_w("ins"))
            ins_el.set(_w("id"), str(ins_id))
            ins_el.set(_w("author"), author)
            ins_el.set(_w("date"), iso_date)
            ins_el.append(_make_run_element(edit.replacement_text, deleted=False, rpr_template=rpr_tpl))
            p_el.append(ins_el)

        if cid is not None:
            cre = etree.Element(_w("commentRangeEnd"))
            cre.set(_w("id"), str(cid))
            p_el.append(cre)
            ref_r = etree.Element(_w("r"))
            ref_el = etree.SubElement(ref_r, _w("commentReference"))
            ref_el.set(_w("id"), str(cid))
            p_el.append(ref_r)

        cursor = end

    if cursor < len(full_text):
        p_el.append(_make_run_element(full_text[cursor:], rpr_template=rpr_tpl))

    return [(e, cid) for _, _, e, cid in accepted], unapplied


def _inject_comments_part_into_docx(
    docx_path: Path,
    comments_data: list[dict[str, Any]],
    author: str,
    iso_date: str,
) -> None:
    if not comments_data:
        return

    with tempfile.TemporaryDirectory(prefix="olaw_ooxml_") as td:
        tmp_zip = Path(td) / "out.docx"
        with zipfile.ZipFile(docx_path, "r") as zin:
            existing_comments_xml = zin.read("word/comments.xml") if "word/comments.xml" in zin.namelist() else None
            ct_bytes = zin.read("[Content_Types].xml")
            rels_bytes = zin.read("word/_rels/document.xml.rels")

            if existing_comments_xml:
                comments_root = etree.fromstring(existing_comments_xml)
            else:
                comments_root = etree.Element(_w("comments"), nsmap={"w": W_NS})

            for c in comments_data:
                c_el = etree.SubElement(comments_root, _w("comment"))
                c_el.set(_w("id"), str(c["id"]))
                c_el.set(_w("author"), author)
                c_el.set(_w("date"), iso_date)
                c_el.set(_w("initials"), "OL")
                p = etree.SubElement(c_el, _w("p"))
                p.append(_make_run_element(c["text"]))

            ct_root = etree.fromstring(ct_bytes)
            has_override = any(
                el.get("PartName") == "/word/comments.xml" for el in ct_root.findall(f"{{{CT_NS}}}Override")
            )
            if not has_override:
                ov = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
                ov.set("PartName", "/word/comments.xml")
                ov.set("ContentType", COMMENTS_CONTENT_TYPE)

            rels_root = etree.fromstring(rels_bytes)
            has_rel = any(
                el.get("Type") == COMMENTS_REL_TYPE for el in rels_root.findall(f"{{{REL_NS}}}Relationship")
            )
            if not has_rel:
                existing_rids = {el.get("Id", "") for el in rels_root.findall(f"{{{REL_NS}}}Relationship")}
                rid_num = 1
                while f"rId{rid_num}" in existing_rids:
                    rid_num += 1
                rel = etree.SubElement(rels_root, f"{{{REL_NS}}}Relationship")
                rel.set("Id", f"rId{rid_num}")
                rel.set("Type", COMMENTS_REL_TYPE)
                rel.set("Target", "comments.xml")

            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    if item.filename in ("word/comments.xml", "[Content_Types].xml", "word/_rels/document.xml.rels"):
                        continue
                    zout.writestr(item, zin.read(item.filename))
                zout.writestr(
                    "word/comments.xml",
                    etree.tostring(comments_root, xml_declaration=True, encoding="UTF-8", standalone="yes"),
                )
                zout.writestr(
                    "[Content_Types].xml",
                    etree.tostring(ct_root, xml_declaration=True, encoding="UTF-8", standalone="yes"),
                )
                zout.writestr(
                    "word/_rels/document.xml.rels",
                    etree.tostring(rels_root, xml_declaration=True, encoding="UTF-8", standalone="yes"),
                )

        shutil.copy2(tmp_zip, docx_path)


def _format_comment_text(edit: RedlineEdit) -> str:
    parts = []
    if edit.risk_level:
        parts.append(f"[Риск: {edit.risk_level.upper()}]")
    if edit.comment:
        parts.append(edit.comment)
    if edit.legal_basis:
        parts.append(f"Основание: {edit.legal_basis}")
    if edit.citations:
        parts.append(f"Источники: {', '.join(edit.citations)}")
    return " ".join(parts).strip()


def apply_track_changes_docx(
    source_docx: Path | None,
    fallback_text: str | None,
    edits: list[RedlineEdit],
    output_path: Path,
    author: str = "OllamaLawyer",
) -> dict[str, Any]:
    """Creates a .docx with real OOXML Track Changes (w:del/w:ins) and Word comments."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    iso_date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if source_docx is not None and Path(source_docx).exists() and Path(source_docx).suffix.lower() == ".docx":
        doc = docx.Document(str(source_docx))
    else:
        doc = docx.Document()
        for para in re.split(r"\n{2,}", (fallback_text or "").strip()):
            if para.strip():
                doc.add_paragraph(para.strip())

    # Index paragraphs and table cells
    anchor_map: dict[str, list[etree._Element]] = {}
    all_p_elements: list[etree._Element] = []
    p_idx = 0
    t_idx = 0
    for child in doc.element.body:
        local = etree.QName(child).localname if isinstance(child.tag, str) else ""
        if local == "p":
            txt = "".join(t.text or "" for t in child.findall(f".//{_w('t')}")).strip()
            if txt:
                p_idx += 1
                anchor_map[f"P{p_idx}"] = [child]
                all_p_elements.append(child)
        elif local == "tbl":
            t_idx += 1
            for r_i, tr in enumerate(child.findall(_w("tr")), start=1):
                for c_i, tc in enumerate(tr.findall(_w("tc")), start=1):
                    ps = tc.findall(_w("p"))
                    if ps:
                        anchor_map[f"T{t_idx}.R{r_i}.C{c_i}"] = ps
                        all_p_elements.extend(ps)

    existing_ids = [
        int(v)
        for v in doc.element.xpath(".//@w:id")
        if str(v).isdigit()
    ]
    next_id = max(existing_ids, default=100) + 1
    rev_counter = [next_id]
    comment_counter = next_id + 1000

    # Group matched edits per target w:p element so multiple edits on one paragraph apply in a single clean pass
    grouped_by_p: dict[int, tuple[etree._Element, list[tuple[RedlineEdit, int | None]]]] = {}
    comment_text_by_id: dict[int, str] = {}
    unmatched: list[RedlineEdit] = []

    for edit in edits:
        ctext = _format_comment_text(edit)
        cid: int | None = None
        if ctext:
            cid = comment_counter
            comment_counter += 1
            comment_text_by_id[cid] = ctext

        target_p: etree._Element | None = None
        norm_anchor = (edit.anchor_id or "").strip().strip("[]")
        if norm_anchor and norm_anchor in anchor_map:
            for cand_p in anchor_map[norm_anchor]:
                p_txt, _ = _paragraph_text_and_first_rpr(cand_p)
                if _locate_edit_span(p_txt, edit) is not None:
                    target_p = cand_p
                    break

        if target_p is None and edit.target_quote:
            q_low = edit.target_quote.strip().lower()
            for cand_p in all_p_elements:
                p_txt, _ = _paragraph_text_and_first_rpr(cand_p)
                if q_low and q_low in p_txt.lower():
                    target_p = cand_p
                    break

        if target_p is not None:
            pid = id(target_p)
            if pid not in grouped_by_p:
                grouped_by_p[pid] = (target_p, [])
            grouped_by_p[pid][1].append((edit, cid))
        else:
            unmatched.append(edit)

    applied_inline = 0
    comments_data: list[dict[str, Any]] = []

    for p_el, entries in grouped_by_p.values():
        applied_entries, failed_entries = _apply_edits_batch_to_paragraph_xml(
            p_el,
            entries,
            rev_id_counter=rev_counter,
            author=author,
            iso_date=iso_date,
        )
        applied_inline += len(applied_entries)
        unmatched.extend(failed_entries)
        for _, cid in applied_entries:
            if cid is not None and cid in comment_text_by_id:
                comments_data.append({"id": cid, "text": comment_text_by_id[cid]})

    if edits:
        doc.add_page_break()
        _safe_add_heading(doc, "Сводная таблица замечаний и правок (OllamaLawyer)", level=1)
        if unmatched:
            warn_p = doc.add_paragraph(
                f"Внимание: {len(unmatched)} правк(и) не удалось однозначно привязать к тексту абзацев — они вынесены в таблицу ниже."
            )
            if warn_p.runs:
                warn_p.runs[0].bold = True

        tbl = doc.add_table(rows=1, cols=5)
        _safe_set_table_grid(doc, tbl)
        headers = ["Пункт / Статус", "Риск", "Исходный фрагмент", "Предлагаемая редакция", "Обоснование"]
        for i, h in enumerate(headers):
            tbl.rows[0].cells[i].text = h
        unmatched_ids = {e.id for e in unmatched}
        for e in edits:
            row = tbl.add_row().cells
            status_tag = "В таблице (не привязано)" if e.id in unmatched_ids else "Внесено в текст"
            row[0].text = f"{e.anchor_id or '—'}\n({status_tag})"
            row[1].text = e.risk_level
            row[2].text = e.target_quote
            row[3].text = "(Только комментарий)" if e.comment_only else e.replacement_text
            row[4].text = " ".join(x for x in [e.comment, e.legal_basis, ", ".join(e.citations)] if x)

    doc.save(str(output_path))
    _inject_comments_part_into_docx(output_path, comments_data, author=author, iso_date=iso_date)

    warnings: list[str] = []
    if unmatched:
        warnings.append(
            f"{len(unmatched)} правк(и) не удалось сопоставить с абзацами — они добавлены в сводную таблицу в конце документа."
        )

    return {
        "applied_inline": applied_inline,
        "fallback_summary": len(unmatched),
        "warnings": warnings,
        "output_path": str(output_path),
    }


_PLACEHOLDER_CURLY_RE = re.compile(r"\{\{\s*([A-Za-zА-Яа-яЁё0-9_\-\. ]+?)\s*\}\}")
_PLACEHOLDER_BRACKET_RE = re.compile(r"\[\s*([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9_\- ]{1,40})\s*\]")


def _extract_placeholders_from_text(text: str) -> list[str]:
    found: list[str] = []
    for pat in (_PLACEHOLDER_CURLY_RE, _PLACEHOLDER_BRACKET_RE):
        for m in pat.finditer(text):
            name = m.group(1).strip()
            if re.match(r"^[SPT]\d+(?:\.R\d+\.C\d+)?$", name):
                continue
            if name not in found:
                found.append(name)
    return found


def extract_template_placeholders(docx_path: Path) -> list[str]:
    doc = docx.Document(str(docx_path))
    found: list[str] = []
    for p in doc.paragraphs:
        for name in _extract_placeholders_from_text(p.text):
            if name not in found:
                found.append(name)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    for name in _extract_placeholders_from_text(p.text):
                        if name not in found:
                            found.append(name)
    return found


def _replace_placeholders_in_paragraph(p: Any, values: dict[str, str]) -> None:
    full_text = "".join(r.text for r in p.runs)
    if not full_text:
        return

    new_text = full_text
    for key, val in values.items():
        new_text = re.sub(r"\{\{\s*" + re.escape(key) + r"\s*\}\}", lambda _: str(val), new_text)
        new_text = re.sub(r"\[\s*" + re.escape(key) + r"\s*\]", lambda _: str(val), new_text)

    if new_text == full_text:
        return

    if p.runs:
        p.runs[0].text = new_text
        for r in p.runs[1:]:
            r.text = ""
    else:
        p.text = new_text


def _append_markdown_to_doc(doc: docx.Document, markdown_body: str) -> None:
    for line in markdown_body.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("### "):
            _safe_add_heading(doc, s[4:].strip(), level=3)
        elif s.startswith("## "):
            _safe_add_heading(doc, s[3:].strip(), level=2)
        elif s.startswith("# "):
            _safe_add_heading(doc, s[2:].strip(), level=1)
        elif s.startswith("- ") or s.startswith("* "):
            _safe_add_bullet(doc, s[2:].strip())
        else:
            p = doc.add_paragraph()
            parts = re.split(r"(\*\*[^*]+\*\*)", s)
            for part in parts:
                if part.startswith("**") and part.endswith("**") and len(part) > 4:
                    run = p.add_run(part[2:-2])
                    run.bold = True
                elif part:
                    p.add_run(part)


def generate_from_template_docx(
    template_path: Path | None,
    values: dict[str, str],
    body_markdown: str | None,
    output_path: Path,
) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if (
        template_path is not None
        and Path(template_path).exists()
        and Path(template_path).suffix.lower() == ".docx"
    ):
        doc = docx.Document(str(template_path))
        if values:
            for p in doc.paragraphs:
                _replace_placeholders_in_paragraph(p, values)
            for tbl in doc.tables:
                for row in tbl.rows:
                    for cell in row.cells:
                        for p in cell.paragraphs:
                            _replace_placeholders_in_paragraph(p, values)
        if body_markdown and body_markdown.strip():
            doc.add_page_break()
            _safe_add_heading(doc, "Дополнительные положения и комментарии", level=2)
            _append_markdown_to_doc(doc, body_markdown)
        doc.save(str(output_path))
        return output_path

    doc = docx.Document()
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(12)
    if body_markdown and body_markdown.strip():
        _append_markdown_to_doc(doc, body_markdown)
    elif values:
        _safe_add_heading(doc, "Подготовленный документ", level=1)
        for k, v in values.items():
            doc.add_paragraph(f"{k}: {v}")
    doc.save(str(output_path))
    return output_path


def export_report_docx(
    title: str,
    markdown_body: str,
    citations: list[dict[str, Any]],
    output_path: Path,
    extra_tables: list[dict[str, Any]] | None = None,
) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    doc = docx.Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)

    h = _safe_add_heading(doc, title, level=0)
    if h.runs:
        h.runs[0].font.color.rgb = RGBColor(0x1E, 0x29, 0x3B)

    meta_p = doc.add_paragraph(
        f"Сформировано OllamaLawyer • {datetime.now().strftime('%d.%m.%Y %H:%M')} • Носит справочно-аналитический характер"
    )
    if meta_p.runs:
        meta_p.runs[0].italic = True
        meta_p.runs[0].font.size = Pt(9)

    _append_markdown_to_doc(doc, markdown_body)

    for tbl_spec in extra_tables or []:
        tbl_title = tbl_spec.get("title")
        headers = tbl_spec.get("headers") or []
        rows = tbl_spec.get("rows") or []
        if tbl_title:
            _safe_add_heading(doc, str(tbl_title), level=2)
        if headers:
            t = doc.add_table(rows=1, cols=len(headers))
            _safe_set_table_grid(doc, t)
            for i, col in enumerate(headers):
                t.rows[0].cells[i].text = str(col)
            for r in rows:
                rc = t.add_row().cells
                for i in range(min(len(headers), len(r))):
                    rc[i].text = str(r[i])

    if citations:
        _safe_add_heading(doc, "Источники и цитаты", level=1)
        ct = doc.add_table(rows=1, cols=4)
        _safe_set_table_grid(doc, ct)
        for i, label in enumerate(["ID", "Источник и локатор", "Цитата", "Ссылка / статус"]):
            ct.rows[0].cells[i].text = label
        for c in citations:
            rc = ct.add_row().cells
            rc[0].text = str(c.get("id", ""))
            rc[1].text = f"{c.get('title', '')}\n{c.get('locator', '')}".strip()
            rc[2].text = str(c.get("quote", ""))[:600]
            rc[3].text = str(c.get("url") or c.get("origin") or "")

    doc.save(str(output_path))
    return output_path
