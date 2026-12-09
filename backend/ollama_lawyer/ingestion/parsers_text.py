from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

import chardet
import docx
import pymupdf
from lxml import etree
from odf import teletype
from odf.opendocument import load as odf_load
from odf.table import Table as OdfTable
from odf.table import TableCell as OdfTableCell
from odf.table import TableRow as OdfTableRow
from odf.text import H as OdfH
from odf.text import P as OdfP
from striprtf.striprtf import rtf_to_text

from ollama_lawyer.ingestion import DocumentParseError, ParsedDocument, ParsedSegment
from ollama_lawyer.ingestion.parsers_media import default_ocr_bytes

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def decode_text_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    detected = chardet.detect(raw)
    enc = (detected.get("encoding") or "").lower()
    if enc in ("windows-1251", "cp1251", "koi8-r", "ibm866", "maccyrillic"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    # Prefer Windows-1251 fallback for Russian documents
    try:
        return raw.decode("cp1251")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def parse_pdf(
    path: Path,
    *,
    ocr_fn: Callable[[bytes], str] | None = None,
) -> ParsedDocument:
    ocr = ocr_fn or default_ocr_bytes
    warnings: list[str] = []
    segments: list[ParsedSegment] = []
    ocr_pages = 0

    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:
        raise DocumentParseError(f"Не удалось открыть PDF «{path.name}»: {exc}") from exc

    try:
        if doc.needs_pass:
            raise DocumentParseError(
                f"Файл PDF «{path.name}» защищён паролем. Снимите защиту перед загрузкой."
            )

        total_pages = len(doc)
        for idx in range(total_pages):
            page = doc[idx]
            page_num = idx + 1
            text = (page.get_text("text") or "").strip()
            used_ocr = False
            if len(text) < 20:
                # Image-only or scanned page -> per-page OCR fallback
                pix = page.get_pixmap(dpi=180)
                ocr_text = (ocr(pix.tobytes("png")) or "").strip()
                if ocr_text:
                    text = ocr_text
                    used_ocr = True
                    ocr_pages += 1
            if text:
                segments.append(
                    ParsedSegment(
                        text=text,
                        locator=f"стр. {page_num}",
                        metadata={"page": page_num, "ocr": used_ocr},
                    )
                )
    finally:
        doc.close()

    if ocr_pages > 0:
        warnings.append(f"Для {ocr_pages} отсканированных страниц выполнено локальное распознавание (OCR).")

    return ParsedDocument(
        title=path.name,
        segments=segments,
        warnings=warnings,
        metadata={"format": "pdf", "ocr_pages": ocr_pages},
    )


def _extract_docx_paragraph_effective_and_revisions(
    p_el: etree._Element,
) -> tuple[str, list[dict[str, str]]]:
    """Reads effective text (including w:ins, excluding w:del) and records counterparty Track Changes."""
    revisions: list[dict[str, str]] = []
    parts: list[str] = []

    def walk(node: etree._Element, inside_del: bool = False) -> None:
        tag = etree.QName(node).localname if isinstance(node.tag, str) else ""
        if tag == "del":
            del_text = "".join(node.itertext()).strip()
            if del_text:
                revisions.append(
                    {
                        "type": "deletion",
                        "author": node.get(f"{{{W_NS}}}author", ""),
                        "text": del_text,
                    }
                )
            return
        if tag == "ins":
            ins_text = "".join(node.itertext()).strip()
            if ins_text:
                revisions.append(
                    {
                        "type": "insertion",
                        "author": node.get(f"{{{W_NS}}}author", ""),
                        "text": ins_text,
                    }
                )
            for child in node:
                walk(child, inside_del=False)
            return
        if tag == "t" and not inside_del and node.text:
            parts.append(node.text)
            return
        if tag == "tab" and not inside_del:
            parts.append("\t")
            return
        if tag == "br" and not inside_del:
            parts.append("\n")
            return
        for child in node:
            walk(child, inside_del=inside_del)

    walk(p_el)
    return "".join(parts).strip(), revisions


def parse_docx(path: Path) -> ParsedDocument:
    import zipfile

    try:
        doc = docx.Document(str(path))
    except Exception as exc:
        raise DocumentParseError(f"Не удалось открыть DOCX «{path.name}»: {exc}") from exc

    segments: list[ParsedSegment] = []
    warnings: list[str] = []
    existing_revisions: list[dict[str, str]] = []

    p_idx = 0
    t_idx = 0
    sdt_idx = 0

    def _walk_container(container: etree._Element, *, inside_sdt: bool = False) -> None:
        nonlocal p_idx, t_idx, sdt_idx
        for child in container:
            local = etree.QName(child).localname if isinstance(child.tag, str) else ""
            if local == "p":
                text, revs = _extract_docx_paragraph_effective_and_revisions(child)
                existing_revisions.extend(revs)
                if text:
                    if inside_sdt:
                        sdt_idx += 1
                        segments.append(
                            ParsedSegment(
                                text=text,
                                locator=f"поле формы {sdt_idx}",
                                metadata={"kind": "sdt_paragraph"},
                            )
                        )
                    else:
                        p_idx += 1
                        segments.append(
                            ParsedSegment(
                                text=text,
                                locator=f"абз. [P{p_idx}]",
                                metadata={"anchor_id": f"P{p_idx}", "kind": "paragraph"},
                            )
                        )
            elif local == "tbl":
                t_idx += 1
                rows_text: list[str] = []
                for tr in child.findall(f"{{{W_NS}}}tr"):
                    cells_out: list[str] = []
                    for tc in tr.findall(f"{{{W_NS}}}tc"):
                        cell_parts: list[str] = []
                        for cp in tc.findall(f".//{{{W_NS}}}p"):
                            ct, crevs = _extract_docx_paragraph_effective_and_revisions(cp)
                            existing_revisions.extend(crevs)
                            if ct:
                                cell_parts.append(ct)
                        cells_out.append(" ".join(cell_parts).strip())
                    if any(cells_out):
                        rows_text.append(" | ".join(cells_out))
                if rows_text:
                    segments.append(
                        ParsedSegment(
                            text="\n".join(rows_text),
                            locator=f"Таблица {t_idx}",
                            metadata={"anchor_id": f"T{t_idx}", "kind": "table"},
                        )
                    )
            elif local == "sdt":
                sdt_content = child.find(f"{{{W_NS}}}sdtContent")
                if sdt_content is not None:
                    _walk_container(sdt_content, inside_sdt=True)

    _walk_container(doc.element.body, inside_sdt=False)

    # Extract footnotes and endnotes directly from OOXML parts (legal caveats/rates often live there)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            for part_name, tag_name, label_prefix in (
                ("word/footnotes.xml", "footnote", "Сноска"),
                ("word/endnotes.xml", "endnote", "Концевая сноска"),
            ):
                if part_name not in names:
                    continue
                root = etree.fromstring(zf.read(part_name))
                for note_el in root.findall(f"{{{W_NS}}}{tag_name}"):
                    note_type = note_el.get(f"{{{W_NS}}}type", "")
                    if note_type in ("separator", "continuationSeparator", "continuationNotice"):
                        continue
                    fid = note_el.get(f"{{{W_NS}}}id", "")
                    try:
                        if fid and int(fid) <= 0:
                            continue
                    except ValueError:
                        pass
                    note_parts: list[str] = []
                    for np in note_el.findall(f".//{{{W_NS}}}p"):
                        nt, nrevs = _extract_docx_paragraph_effective_and_revisions(np)
                        existing_revisions.extend(nrevs)
                        if nt:
                            note_parts.append(nt)
                    note_text = "\n".join(note_parts).strip()
                    if note_text:
                        segments.append(
                            ParsedSegment(
                                text=note_text,
                                locator=f"{label_prefix} {fid}".strip(),
                                metadata={"kind": tag_name, "note_id": fid},
                            )
                        )
    except Exception:
        pass

    has_revs = len(existing_revisions) > 0
    if has_revs:
        warnings.append(
            f"Документ содержит {len(existing_revisions)} входящих исправлений в режиме рецензирования (Track Changes)."
        )

    return ParsedDocument(
        title=path.name,
        segments=segments,
        warnings=warnings,
        metadata={
            "format": "docx",
            "has_existing_revisions": has_revs,
            "existing_revisions": existing_revisions[:100],
        },
    )


def parse_odt(path: Path) -> ParsedDocument:
    try:
        odt_doc = odf_load(str(path))
    except Exception as exc:
        raise DocumentParseError(f"Не удалось открыть ODT «{path.name}»: {exc}") from exc

    segments: list[ParsedSegment] = []
    idx = 0
    for elem in odt_doc.text.childNodes:
        qname = getattr(elem, "qname", None)
        local = qname[1] if isinstance(qname, tuple) and len(qname) == 2 else ""
        if local in ("p", "h"):
            txt = teletype.extractText(elem).strip()
            if txt:
                idx += 1
                segments.append(ParsedSegment(text=txt, locator=f"абз. {idx}"))
        elif local == "table":
            rows_txt: list[str] = []
            for row in elem.getElementsByType(OdfTableRow):
                cells = [teletype.extractText(c).strip() for c in row.getElementsByType(OdfTableCell)]
                if any(cells):
                    rows_txt.append(" | ".join(cells))
            if rows_txt:
                idx += 1
                segments.append(ParsedSegment(text="\n".join(rows_txt), locator=f"Таблица {idx}"))

    return ParsedDocument(title=path.name, segments=segments, metadata={"format": "odt"})


def parse_rtf(path: Path) -> ParsedDocument:
    raw = path.read_bytes()
    # RTF header is ASCII with \'xx hex escapes; decode as latin1 so striprtf sees raw escapes
    rtf_str = raw.decode("latin1", errors="ignore")
    try:
        text = rtf_to_text(rtf_str, encoding="cp1251", errors="ignore").strip()
    except Exception as exc:
        raise DocumentParseError(f"Не удалось разобрать RTF «{path.name}»: {exc}") from exc

    segments = [
        ParsedSegment(text=p.strip(), locator=f"абз. {i}")
        for i, p in enumerate(re.split(r"\n{2,}", text), start=1)
        if p.strip()
    ]
    return ParsedDocument(title=path.name, segments=segments, metadata={"format": "rtf"})


def parse_plain_text(path: Path) -> ParsedDocument:
    raw = path.read_bytes()
    text = decode_text_bytes(raw)
    ext = path.suffix.lower()

    if ext == ".csv":
        segments: list[ParsedSegment] = []
        sample = text[:2048]
        dialect_delim = ";" if sample.count(";") >= sample.count(",") else ","
        reader = csv.reader(io.StringIO(text), delimiter=dialect_delim)
        batch: list[str] = []
        start_row = 1
        for row_idx, row in enumerate(reader, start=1):
            line = " | ".join(cell.strip() for cell in row)
            if line.strip():
                batch.append(line)
            if len(batch) >= 25:
                segments.append(
                    ParsedSegment(text="\n".join(batch), locator=f"строки {start_row}–{row_idx}")
                )
                batch = []
                start_row = row_idx + 1
        if batch:
            segments.append(ParsedSegment(text="\n".join(batch), locator=f"строки {start_row}+"))
        return ParsedDocument(title=path.name, segments=segments, metadata={"format": "csv"})

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    segments = [ParsedSegment(text=p, locator=f"блок {i}") for i, p in enumerate(paragraphs, start=1)]
    return ParsedDocument(title=path.name, segments=segments, metadata={"format": ext.lstrip(".")})


def _find_soffice() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def _convert_via_libreoffice(path: Path, target_ext: str, out_dir: Path) -> Path | None:
    soffice = _find_soffice()
    if not soffice:
        return None
    try:
        subprocess.run(
            [soffice, "--headless", "--convert-to", target_ext, "--outdir", str(out_dir), str(path)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        converted = out_dir / f"{path.stem}.{target_ext}"
        return converted if converted.exists() else None
    except Exception:
        return None


def _convert_via_windows_com(path: Path, target_ext: str) -> Path | None:
    if sys.platform != "win32":
        return None
    out_dir = Path(tempfile.mkdtemp(prefix="olaw_com_"))
    out_file = out_dir / f"{path.stem}.{target_ext}"
    script = (
        "import sys, pythoncom, win32com.client\n"
        "src, dst, ext = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "pythoncom.CoInitialize()\n"
        "app = None\n"
        "try:\n"
        "    if ext == 'docx':\n"
        "        app = win32com.client.DispatchEx('Word.Application')\n"
        "        app.Visible = False\n"
        "        app.DisplayAlerts = 0\n"
        "        doc = app.Documents.Open(src, ReadOnly=True, ConfirmConversions=False)\n"
        "        doc.SaveAs2(dst, FileFormat=16)\n"
        "        doc.Close(False)\n"
        "    elif ext == 'pptx':\n"
        "        app = win32com.client.DispatchEx('PowerPoint.Application')\n"
        "        try:\n"
        "            app.DisplayAlerts = 1\n"
        "        except Exception:\n"
        "            pass\n"
        "        pres = app.Presentations.Open(src, ReadOnly=True, WithWindow=False)\n"
        "        pres.SaveAs(dst, 24)\n"
        "        pres.Close()\n"
        "finally:\n"
        "    if app is not None:\n"
        "        try:\n"
        "            app.Quit()\n"
        "        except Exception:\n"
        "            pass\n"
        "    pythoncom.CoUninitialize()\n"
    )
    try:
        subprocess.run(
            [sys.executable, "-c", script, str(path.resolve()), str(out_file), target_ext],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        if out_file.exists():
            return out_file
    except Exception:
        pass
    shutil.rmtree(out_dir, ignore_errors=True)
    return None


def _fallback_binary_text_extract(path: Path) -> str:
    raw = path.read_bytes()
    # Extract readable UTF-16LE (common in OLE Word/PPT) and cp1251/UTF-8 runs
    chunks: list[str] = []
    try:
        utf16_text = raw.decode("utf-16-le", errors="ignore")
        for m in re.findall(r"[А-Яа-яЁёA-Za-z0-9][А-Яа-яЁёA-Za-z0-9\s\.,;:\-\(\)№%«»\"/]{10,}", utf16_text):
            cleaned = re.sub(r"\s+", " ", m).strip()
            if len(cleaned) >= 10:
                chunks.append(cleaned)
    except Exception:
        pass
    if not chunks:
        cp_text = raw.decode("cp1251", errors="ignore")
        for m in re.findall(r"[А-Яа-яЁёA-Za-z0-9][А-Яа-яЁёA-Za-z0-9\s\.,;:\-\(\)№%«»\"/]{12,}", cp_text):
            cleaned = re.sub(r"\s+", " ", m).strip()
            if len(cleaned) >= 12:
                chunks.append(cleaned)
    return "\n\n".join(dict.fromkeys(chunks))


def parse_doc(path: Path) -> ParsedDocument:
    with tempfile.TemporaryDirectory(prefix="olaw_doc_") as td:
        converted = _convert_via_libreoffice(path, "docx", Path(td))
        if converted:
            parsed = parse_docx(converted)
            parsed.title = path.name
            parsed.metadata["converted_from"] = "doc"
            return parsed

    com_converted = _convert_via_windows_com(path, "docx")
    if com_converted:
        try:
            parsed = parse_docx(com_converted)
            parsed.title = path.name
            parsed.metadata["converted_from"] = "doc_com"
            return parsed
        finally:
            shutil.rmtree(com_converted.parent, ignore_errors=True)

    fallback = _fallback_binary_text_extract(path)
    return ParsedDocument(
        title=path.name,
        segments=[ParsedSegment(text=fallback, locator="текст (.doc)")] if fallback else [],
        warnings=[
            "Устаревший бинарный формат .doc: LibreOffice и Microsoft Word не обнаружены, использовано резервное извлечение текста (часть форматирования может отсутствовать)."
        ],
        metadata={"format": "doc", "fallback": True},
    )


def parse_ppt(path: Path) -> ParsedDocument:
    from ollama_lawyer.ingestion.parsers_office import parse_pptx

    with tempfile.TemporaryDirectory(prefix="olaw_ppt_") as td:
        converted = _convert_via_libreoffice(path, "pptx", Path(td))
        if converted:
            parsed = parse_pptx(converted)
            parsed.title = path.name
            parsed.metadata["converted_from"] = "ppt"
            return parsed

    com_converted = _convert_via_windows_com(path, "pptx")
    if com_converted:
        try:
            parsed = parse_pptx(com_converted)
            parsed.title = path.name
            parsed.metadata["converted_from"] = "ppt_com"
            return parsed
        finally:
            shutil.rmtree(com_converted.parent, ignore_errors=True)

    fallback = _fallback_binary_text_extract(path)
    return ParsedDocument(
        title=path.name,
        segments=[ParsedSegment(text=fallback, locator="текст (.ppt)")] if fallback else [],
        warnings=[
            "Устаревший бинарный формат .ppt: LibreOffice и Microsoft PowerPoint не обнаружены, использовано резервное извлечение текста."
        ],
        metadata={"format": "ppt", "fallback": True},
    )
