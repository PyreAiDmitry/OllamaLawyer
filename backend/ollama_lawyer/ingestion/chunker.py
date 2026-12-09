from __future__ import annotations

import re
from typing import Any

import snowballstemmer

from ollama_lawyer.ingestion import ParsedDocument

_RU_STEMMER = snowballstemmer.stemmer("russian")

_HEADING_RE = re.compile(
    r"^(?:Раздел|Глава|Статья|Ст\.|ПРИЛОЖЕНИЕ|§|Пункт|п\.)\s*[0-9IVX]+(?:[\.\-][0-9]+)*[^\n]{0,120}$",
    re.IGNORECASE,
)


def stem_russian_text(text: str) -> str:
    tokens = re.findall(r"[0-9A-Za-zА-Яа-яЁё][0-9A-Za-zА-Яа-яЁё\-/\.]{0,60}", text.lower())
    stemmed: list[str] = []
    for tok in tokens:
        t = tok.strip("./-")
        if not t:
            continue
        if re.search(r"[а-яё]", t) and not re.search(r"[\d/\-]", t):
            stemmed.append(_RU_STEMMER.stemWord(t))
        else:
            stemmed.append(t)
    return " ".join(stemmed)


def _split_segment_preserving_headings(
    text: str,
    base_locator: str,
    max_chars: int,
    overlap_chars: int,
) -> list[tuple[str, str]]:
    lines = text.splitlines()
    blocks: list[tuple[str, str]] = []
    current_heading = ""
    current_buf: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current_buf, current_len
        body = "\n".join(current_buf).strip()
        if not body:
            current_buf = []
            current_len = 0
            return
        loc = f"{base_locator}, {current_heading}" if current_heading and current_heading not in base_locator else base_locator
        blocks.append((body, loc))
        if overlap_chars > 0 and len(body) > overlap_chars:
            tail = body[-overlap_chars:].strip()
            current_buf = [tail]
            current_len = len(tail)
        else:
            current_buf = []
            current_len = 0

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if current_buf:
                current_buf.append("")
            continue

        if _HEADING_RE.match(stripped):
            # Flush previous section before advancing heading
            if current_buf and any(x.strip() for x in current_buf):
                body = "\n".join(current_buf).strip()
                loc = f"{base_locator}, {current_heading}" if current_heading and current_heading not in base_locator else base_locator
                blocks.append((body, loc))
                current_buf = []
                current_len = 0
            current_heading = stripped[:70]

        if current_len + len(stripped) + 1 > max_chars and current_buf:
            flush()

        # Hard-split single huge lines if needed
        if len(stripped) > max_chars:
            pos = 0
            step = max(200, max_chars - overlap_chars)
            while pos < len(stripped):
                part = stripped[pos : pos + max_chars]
                loc = f"{base_locator}, {current_heading}" if current_heading and current_heading not in base_locator else base_locator
                blocks.append((part, loc))
                pos += step
            continue

        current_buf.append(stripped)
        current_len += len(stripped) + 1

    if current_buf and any(x.strip() for x in current_buf):
        body = "\n".join(current_buf).strip()
        loc = f"{base_locator}, {current_heading}" if current_heading and current_heading not in base_locator else base_locator
        blocks.append((body, loc))

    return blocks


def chunk_document(
    parsed: ParsedDocument,
    *,
    max_chars: int = 1400,
    overlap_chars: int = 180,
) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    chunk_index = 0
    for seg in parsed.segments:
        if not seg.text.strip():
            continue
        pieces = _split_segment_preserving_headings(
            seg.text, seg.locator or "фрагмент", max_chars=max_chars, overlap_chars=overlap_chars
        )
        for text_piece, locator in pieces:
            chunks.append(
                {
                    "chunk_index": chunk_index,
                    "content": text_piece,
                    "content_stemmed": stem_russian_text(text_piece),
                    "locator": locator,
                    "embedding_blob": None,
                    "embedding_model": None,
                    "embedding_dim": None,
                    "metadata": {**seg.metadata, "title": parsed.title},
                }
            )
            chunk_index += 1
    return chunks
