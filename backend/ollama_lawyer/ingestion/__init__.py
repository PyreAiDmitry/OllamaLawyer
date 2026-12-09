from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


class DocumentParseError(ValueError):
    """Raised when a document cannot be decoded or parsed safely."""


@dataclass
class ParsedSegment:
    text: str
    locator: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    title: str
    segments: list[ParsedSegment] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def full_text(self) -> str:
        return "\n\n".join(s.text for s in self.segments if s.text.strip())


from ollama_lawyer.ingestion.chunker import chunk_document, stem_russian_text
from ollama_lawyer.ingestion.parsers_media import (
    parse_audio,
    parse_html_content,
    parse_image,
    parse_video,
    parse_video_url,
    parse_web_url,
)
from ollama_lawyer.ingestion.parsers_office import parse_pptx, parse_xls, parse_xlsx
from ollama_lawyer.ingestion.parsers_text import (
    parse_doc,
    parse_docx,
    parse_odt,
    parse_pdf,
    parse_plain_text,
    parse_ppt,
    parse_rtf,
)

SUPPORTED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".md", ".txt", ".csv", ".odt", ".rtf",
    ".xls", ".xlsx", ".ppt", ".pptx",
    ".jpg", ".jpeg", ".png", ".webp",
    ".mp3", ".ogg", ".aac",
    ".mp4", ".mov",
    ".html", ".htm",
}


def parse_file(
    path: Path,
    mime_type: str | None = None,
    *,
    ocr_fn: Callable[[bytes], str] | None = None,
    whisper_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    frame_extractor_fn: Callable[[Path, int], list[tuple[float, bytes]]] | None = None,
    max_video_keyframes: int = 8,
    html_mode: str = "article",
) -> ParsedDocument:
    path = Path(path)
    ext = path.suffix.lower()

    if ext == ".pdf":
        return parse_pdf(path, ocr_fn=ocr_fn)
    if ext == ".docx":
        return parse_docx(path)
    if ext == ".doc":
        return parse_doc(path)
    if ext == ".odt":
        return parse_odt(path)
    if ext == ".rtf":
        return parse_rtf(path)
    if ext in (".md", ".txt", ".csv"):
        return parse_plain_text(path)
    if ext == ".xlsx":
        return parse_xlsx(path)
    if ext == ".xls":
        return parse_xls(path)
    if ext == ".pptx":
        return parse_pptx(path)
    if ext == ".ppt":
        return parse_ppt(path)
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        return parse_image(path, ocr_fn=ocr_fn)
    if ext in (".mp3", ".ogg", ".aac"):
        return parse_audio(path, whisper_fn=whisper_fn)
    if ext in (".mp4", ".mov"):
        return parse_video(
            path,
            whisper_fn=whisper_fn,
            ocr_fn=ocr_fn,
            frame_extractor_fn=frame_extractor_fn,
            max_keyframes=max_video_keyframes,
        )
    if ext in (".html", ".htm"):
        raw = path.read_bytes()
        return parse_html_content(raw, title=path.name, mode=html_mode)

    raise DocumentParseError(f"Неподдерживаемый формат файла: {ext or mime_type or path.name}")


__all__ = [
    "DocumentParseError",
    "ParsedDocument",
    "ParsedSegment",
    "SUPPORTED_EXTENSIONS",
    "chunk_document",
    "parse_file",
    "parse_video_url",
    "parse_web_url",
    "stem_russian_text",
]
