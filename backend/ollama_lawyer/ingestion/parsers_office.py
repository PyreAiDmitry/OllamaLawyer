from __future__ import annotations

from pathlib import Path

import openpyxl
import xlrd
from pptx import Presentation

from ollama_lawyer.ingestion import DocumentParseError, ParsedDocument, ParsedSegment


def parse_xlsx(path: Path) -> ParsedDocument:
    try:
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
    except Exception as exc:
        raise DocumentParseError(f"Не удалось открыть XLSX «{path.name}»: {exc}") from exc

    segments: list[ParsedSegment] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            batch: list[str] = []
            start_row = 1
            for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                cells = [str(v).strip() for v in row if v is not None and str(v).strip() != ""]
                if not cells:
                    continue
                if not batch:
                    start_row = row_idx
                batch.append(" | ".join(cells))
                if len(batch) >= 25:
                    segments.append(
                        ParsedSegment(
                            text="\n".join(batch),
                            locator=f"Лист «{sheet_name}», строки {start_row}–{row_idx}",
                            metadata={"sheet": sheet_name, "row_start": start_row, "row_end": row_idx},
                        )
                    )
                    batch = []
            if batch:
                segments.append(
                    ParsedSegment(
                        text="\n".join(batch),
                        locator=f"Лист «{sheet_name}», строки {start_row}+",
                        metadata={"sheet": sheet_name, "row_start": start_row},
                    )
                )
    finally:
        wb.close()

    return ParsedDocument(title=path.name, segments=segments, metadata={"format": "xlsx"})


def parse_xls(path: Path) -> ParsedDocument:
    try:
        wb = xlrd.open_workbook(str(path))
    except Exception as exc:
        raise DocumentParseError(f"Не удалось открыть XLS «{path.name}»: {exc}") from exc

    segments: list[ParsedSegment] = []
    for sheet in wb.sheets():
        batch: list[str] = []
        start_row = 1
        for r_idx in range(sheet.nrows):
            row_vals = [str(sheet.cell_value(r_idx, c)).strip() for c in range(sheet.ncols)]
            non_empty = [v for v in row_vals if v]
            if not non_empty:
                continue
            if not batch:
                start_row = r_idx + 1
            batch.append(" | ".join(non_empty))
            if len(batch) >= 25:
                segments.append(
                    ParsedSegment(
                        text="\n".join(batch),
                        locator=f"Лист «{sheet.name}», строки {start_row}–{r_idx + 1}",
                        metadata={"sheet": sheet.name},
                    )
                )
                batch = []
        if batch:
            segments.append(
                ParsedSegment(
                    text="\n".join(batch),
                    locator=f"Лист «{sheet.name}», строки {start_row}+",
                    metadata={"sheet": sheet.name},
                )
            )
    return ParsedDocument(title=path.name, segments=segments, metadata={"format": "xls"})


def parse_pptx(path: Path) -> ParsedDocument:
    try:
        prs = Presentation(str(path))
    except Exception as exc:
        raise DocumentParseError(f"Не удалось открыть PPTX «{path.name}»: {exc}") from exc

    segments: list[ParsedSegment] = []
    for idx, slide in enumerate(prs.slides, start=1):
        parts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                txt = shape.text_frame.text.strip()
                if txt:
                    parts.append(txt)
            if shape.has_table:
                for row in shape.table.rows:
                    row_txt = " | ".join(c.text.strip() for c in row.cells if c.text.strip())
                    if row_txt:
                        parts.append(row_txt)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"[Заметки докладчика]: {notes}")
        if parts:
            segments.append(
                ParsedSegment(
                    text="\n".join(parts),
                    locator=f"Слайд {idx}",
                    metadata={"slide": idx},
                )
            )

    return ParsedDocument(title=path.name, segments=segments, metadata={"format": "pptx"})
