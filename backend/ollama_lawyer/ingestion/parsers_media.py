from __future__ import annotations

import asyncio
import io
import os
import re
import socket
import tempfile
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
import trafilatura
from bs4 import BeautifulSoup
from PIL import Image

from ollama_lawyer.ingestion import DocumentParseError, ParsedDocument, ParsedSegment
from ollama_lawyer.services.security import OfflineBlockedError, safe_http_get, validate_public_url

_OCR_ENGINE: Any = None
_WHISPER_MODELS: dict[tuple[str, str], Any] = {}


def _format_ts(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def default_ocr_bytes(image_bytes: bytes) -> str:
    """Runs lightweight CPU-only RapidOCR (ONNX Runtime, 0 VRAM)."""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_ENGINE = RapidOCR()
    try:
        result, _ = _OCR_ENGINE(image_bytes)
    except Exception:
        return ""
    if not result:
        return ""
    lines = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
    return "\n".join(lines)


def default_whisper_transcribe(
    media_path: Path,
    *,
    model_size: str = "small",
    device: str = "cpu",
) -> list[dict[str, Any]]:
    """Transcribes audio/video via faster-whisper (CPU int8 default, graceful fallback from CUDA)."""
    from faster_whisper import WhisperModel

    def _load(dev: str) -> Any:
        key = (model_size, dev)
        if key not in _WHISPER_MODELS:
            compute_type = "int8" if dev == "cpu" else "float16"
            _WHISPER_MODELS[key] = WhisperModel(model_size, device=dev, compute_type=compute_type)
        return _WHISPER_MODELS[key]

    try:
        model = _load(device)
    except Exception:
        if device != "cpu":
            model = _load("cpu")
        else:
            raise

    segments_iter, _ = model.transcribe(str(media_path), beam_size=1, vad_filter=True)
    out: list[dict[str, Any]] = []
    for seg in segments_iter:
        txt = (seg.text or "").strip()
        if txt:
            out.append({"start": float(seg.start), "end": float(seg.end), "text": txt})
    return out


def default_extract_video_keyframes(video_path: Path, max_frames: int = 8) -> list[tuple[float, bytes]]:
    """Extracts first, last, and evenly spaced middle frames using PyAV (no system ffmpeg needed)."""
    import av

    frames_out: list[tuple[float, bytes]] = []
    try:
        with av.open(str(video_path)) as container:
            video_streams = [s for s in container.streams if s.type == "video"]
            if not video_streams:
                return []
            stream = video_streams[0]
            duration = float(container.duration / av.time_base) if container.duration else 0.0
            if duration <= 0 and stream.duration and stream.time_base:
                duration = float(stream.duration * stream.time_base)

            if duration > 0 and max_frames >= 2:
                targets = [0.0]
                if max_frames > 2:
                    step = duration / (max_frames - 1)
                    for i in range(1, max_frames - 1):
                        targets.append(round(i * step, 2))
                targets.append(max(0.0, duration - 0.5))

                for t_sec in targets[:max_frames]:
                    try:
                        container.seek(int(t_sec * av.time_base), any_frame=False, backward=True)
                        for frame in container.decode(video=0):
                            img = frame.to_image()
                            img.thumbnail((1280, 1280))
                            buf = io.BytesIO()
                            img.save(buf, format="JPEG", quality=82)
                            ts = float(frame.pts * stream.time_base) if frame.pts and stream.time_base else t_sec
                            frames_out.append((ts, buf.getvalue()))
                            break
                    except Exception:
                        continue
            else:
                for idx, frame in enumerate(container.decode(video=0)):
                    if idx % 30 == 0:
                        img = frame.to_image()
                        img.thumbnail((1280, 1280))
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=82)
                        frames_out.append((float(idx) / 30.0, buf.getvalue()))
                        if len(frames_out) >= max_frames:
                            break
    except Exception:
        return []
    return frames_out[:max_frames]


def parse_image(
    path: Path,
    *,
    ocr_fn: Callable[[bytes], str] | None = None,
) -> ParsedDocument:
    ocr = ocr_fn or default_ocr_bytes
    try:
        with Image.open(path) as img:
            width, height = img.size
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            img_bytes = buf.getvalue()
    except Exception as exc:
        raise DocumentParseError(f"Не удалось открыть изображение «{path.name}»: {exc}") from exc

    text = (ocr(img_bytes) or "").strip()
    segments = [ParsedSegment(text=text, locator="Изображение (OCR)", metadata={"kind": "image_ocr"})] if text else []
    warnings = [] if text else ["Текст на изображении не распознан (OCR вернул пустой результат)."]
    return ParsedDocument(
        title=path.name,
        segments=segments,
        warnings=warnings,
        metadata={"format": path.suffix.lstrip(".").lower(), "width": width, "height": height, "is_visual": True},
    )


def parse_audio(
    path: Path,
    *,
    whisper_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
) -> ParsedDocument:
    transcribe = whisper_fn or default_whisper_transcribe
    try:
        raw_segments = transcribe(path)
    except Exception as exc:
        raise DocumentParseError(f"Ошибка транскрибации аудио «{path.name}»: {exc}") from exc

    segments: list[ParsedSegment] = []
    for seg in raw_segments:
        txt = str(seg.get("text", "")).strip()
        if not txt:
            continue
        start = float(seg.get("start", 0.0))
        end = float(seg.get("end", start))
        locator = f"[{_format_ts(start)}–{_format_ts(end)}]"
        segments.append(
            ParsedSegment(
                text=txt,
                locator=locator,
                metadata={"kind": "audio_transcript", "start": start, "end": end},
            )
        )
    return ParsedDocument(title=path.name, segments=segments, metadata={"format": path.suffix.lstrip(".").lower()})


def parse_video(
    path: Path,
    *,
    whisper_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    ocr_fn: Callable[[bytes], str] | None = None,
    frame_extractor_fn: Callable[[Path, int], list[tuple[float, bytes]]] | None = None,
    max_keyframes: int = 8,
) -> ParsedDocument:
    transcribe = whisper_fn or default_whisper_transcribe
    ocr = ocr_fn or default_ocr_bytes
    extract_frames = frame_extractor_fn or default_extract_video_keyframes

    segments: list[ParsedSegment] = []
    warnings: list[str] = []

    try:
        audio_segs = transcribe(path)
        for seg in audio_segs:
            txt = str(seg.get("text", "")).strip()
            if not txt:
                continue
            start = float(seg.get("start", 0.0))
            end = float(seg.get("end", start))
            segments.append(
                ParsedSegment(
                    text=txt,
                    locator=f"Аудио [{_format_ts(start)}–{_format_ts(end)}]",
                    metadata={"kind": "video_audio", "start": start, "end": end},
                )
            )
    except Exception as exc:
        warnings.append(f"Не удалось транскрибировать аудиодорожку: {exc}")

    keyframe_bytes_count = 0
    try:
        frames = extract_frames(path, max_keyframes)[:max_keyframes]
        for idx, (ts, fbytes) in enumerate(frames, start=1):
            keyframe_bytes_count += 1
            ocr_text = (ocr(fbytes) or "").strip()
            if ocr_text:
                segments.append(
                    ParsedSegment(
                        text=ocr_text,
                        locator=f"Кадр {idx} ({_format_ts(ts)})",
                        metadata={"kind": "video_frame", "timestamp": ts, "frame_index": idx},
                    )
                )
    except Exception as exc:
        warnings.append(f"Не удалось извлечь ключевые кадры видео: {exc}")

    return ParsedDocument(
        title=path.name,
        segments=segments,
        warnings=warnings,
        metadata={
            "format": path.suffix.lstrip(".").lower(),
            "keyframes_checked": keyframe_bytes_count,
            "is_visual": True,
        },
    )


def parse_html_content(
    raw_bytes: bytes,
    *,
    title: str = "Веб-страница",
    url: str | None = None,
    mode: Literal["article", "ad_full"] | str = "article",
) -> ParsedDocument:
    from ollama_lawyer.ingestion.parsers_text import decode_text_bytes

    html_text = decode_text_bytes(raw_bytes)
    soup = BeautifulSoup(html_text, "html.parser")
    page_title = (soup.title.string.strip() if soup.title and soup.title.string else "") or title

    segments: list[ParsedSegment] = []
    if mode == "ad_full":
        # Preserve header, main/body, footer (ERID, INN, disclaimers), and image alt attributes
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()

        alt_texts = [
            img.get("alt", "").strip()
            for img in soup.find_all("img")
            if img.get("alt") and img.get("alt", "").strip()
        ]

        header_els = soup.select("header")
        header_texts = [el.get_text(" ", strip=True) for el in header_els if el.get_text(" ", strip=True)]
        footer_els = soup.select("footer")
        footer_texts = [el.get_text(" ", strip=True) for el in footer_els if el.get_text(" ", strip=True)]
        main_els = soup.select("main, article")
        main_texts = [el.get_text(" ", strip=True) for el in main_els if el.get_text(" ", strip=True)]

        if header_texts:
            segments.append(
                ParsedSegment(
                    text="\n".join(header_texts),
                    locator="Шапка страницы",
                    metadata={"url": url, "section": "Шапка страницы"},
                )
            )
        if main_texts:
            segments.append(
                ParsedSegment(
                    text="\n".join(main_texts),
                    locator="Основной контент",
                    metadata={"url": url, "section": "Основной контент"},
                )
            )
        else:
            # Div-based landing pages (Tilda, Bitrix, etc.) often have <header>/<footer> without <main>/<article>
            for el in header_els + footer_els:
                el.decompose()
            body_root = soup.body or soup
            body_text = body_root.get_text("\n", strip=True)
            if body_text:
                segments.append(
                    ParsedSegment(
                        text=body_text,
                        locator="Основной контент",
                        metadata={"url": url, "section": "Основной контент"},
                    )
                )
        if footer_texts:
            segments.append(
                ParsedSegment(
                    text="\n".join(footer_texts),
                    locator="Подвал и реквизиты",
                    metadata={"url": url, "section": "Подвал и реквизиты"},
                )
            )

        if alt_texts:
            segments.append(
                ParsedSegment(
                    text="\n".join(f"Изображение/баннер: {a}" for a in dict.fromkeys(alt_texts)),
                    locator="Тексты изображений (alt)",
                    metadata={"url": url, "section": "img_alt"},
                )
            )
    else:
        extracted = trafilatura.extract(html_text, include_tables=True, include_links=False) or ""
        if not extracted.strip():
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            extracted = soup.get_text("\n", strip=True)
        if extracted.strip():
            for idx, para in enumerate(re.split(r"\n{2,}", extracted.strip()), start=1):
                if para.strip():
                    segments.append(
                        ParsedSegment(text=para.strip(), locator=f"фрагмент {idx}", metadata={"url": url})
                    )

    return ParsedDocument(
        title=page_title,
        segments=segments,
        metadata={"format": "html", "url": url, "html_mode": mode},
    )


async def parse_web_url(
    url: str,
    *,
    mode: Literal["article", "ad_full"] = "article",
    offline_mode: bool = False,
    max_bytes: int = 5_000_000,
    http_client: httpx.AsyncClient | None = None,
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> ParsedDocument:
    if offline_mode:
        raise OfflineBlockedError("Режим «Только офлайн» включён: загрузка веб-страниц заблокирована.")

    if http_client is not None:
        final_url, status_code, _, data = await safe_http_get(
            http_client, url, max_bytes=max_bytes, resolver=resolver
        )
    else:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)) as client:
            final_url, status_code, _, data = await safe_http_get(
                client, url, max_bytes=max_bytes, resolver=resolver
            )

    if status_code >= 400:
        raise DocumentParseError(f"Сайт вернул HTTP {status_code} при загрузке {final_url}")

    return parse_html_content(data, title=final_url, url=final_url, mode=mode)


def _parse_vtt_subtitles(vtt_text: str) -> list[ParsedSegment]:
    segments: list[ParsedSegment] = []
    pattern = re.compile(
        r"(\d{2}:\d{2}:\d{2}[\.,]\d{3}|\d{2}:\d{2}[\.,]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[\.,]\d{3}|\d{2}:\d{2}[\.,]\d{3}).*?\n(.*?)(?=\n\n|\Z)",
        re.DOTALL,
    )
    for m in pattern.finditer(vtt_text):
        start_s = m.group(1).split(".")[0].split(",")[0]
        end_s = m.group(2).split(".")[0].split(",")[0]
        body = re.sub(r"<[^>]+>", "", m.group(3)).strip()
        body = re.sub(r"\s+", " ", body)
        if body:
            segments.append(
                ParsedSegment(
                    text=body,
                    locator=f"[{start_s}–{end_s}]",
                    metadata={"kind": "video_subtitle"},
                )
            )
    return segments


def _parse_video_url_sync(
    safe_url: str,
    *,
    mode: Literal["transcript", "ad_frames"] = "transcript",
    max_duration_seconds: int = 3600,
    max_keyframes: int = 8,
    max_filesize_bytes: int = 150 * 1024 * 1024,
    whisper_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    ocr_fn: Callable[[bytes], str] | None = None,
    frame_extractor_fn: Callable[[Path, int], list[tuple[float, bytes]]] | None = None,
) -> ParsedDocument:
    import yt_dlp

    with tempfile.TemporaryDirectory(prefix="olaw_yt_") as td:
        tmp_dir = Path(td)
        base_opts: dict[str, Any] = {
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "max_filesize": max_filesize_bytes,
            "outtmpl": str(tmp_dir / "media.%(ext)s"),
        }

        with yt_dlp.YoutubeDL(base_opts) as ydl:
            info = ydl.extract_info(safe_url, download=False)
            duration = info.get("duration") or 0
            if duration and duration > max_duration_seconds:
                raise DocumentParseError(
                    f"Длительность видео ({duration} сек) превышает лимит {max_duration_seconds} сек."
                )
            video_title = info.get("title") or safe_url

        # Mode "transcript": prefer existing subtitles before downloading audio
        if mode == "transcript":
            sub_opts = {
                **base_opts,
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": ["ru", "en"],
                "subtitlesformat": "vtt",
            }
            try:
                with yt_dlp.YoutubeDL(sub_opts) as ydl:
                    ydl.download([safe_url])
                vtt_files = sorted(tmp_dir.glob("*.vtt"))
                if vtt_files:
                    segs = _parse_vtt_subtitles(vtt_files[0].read_text(encoding="utf-8", errors="ignore"))
                    if segs:
                        return ParsedDocument(
                            title=video_title,
                            segments=segs,
                            metadata={"format": "video_url", "url": safe_url, "source": "subtitles"},
                        )
            except Exception:
                pass

            # Fallback to audio-only download + local Whisper
            audio_opts = {**base_opts, "format": "bestaudio/best"}
            with yt_dlp.YoutubeDL(audio_opts) as ydl:
                ydl.download([safe_url])
            downloaded = [p for p in tmp_dir.iterdir() if p.is_file() and not p.name.endswith(".vtt")]
            if not downloaded:
                raise DocumentParseError("Не удалось скачать аудиодорожку видео.")
            parsed = parse_audio(downloaded[0], whisper_fn=whisper_fn)
            parsed.title = video_title
            parsed.metadata["url"] = safe_url
            parsed.metadata["format"] = "video_url"
            return parsed

        # Mode "ad_frames": download <=480p video for BOTH audio transcript and <=8 keyframe OCR
        vid_opts = {**base_opts, "format": "best[height<=480]/best"}
        with yt_dlp.YoutubeDL(vid_opts) as ydl:
            ydl.download([safe_url])
        downloaded = [p for p in tmp_dir.iterdir() if p.is_file()]
        if not downloaded:
            raise DocumentParseError("Не удалось скачать видео для анализа рекламы.")
        parsed = parse_video(
            downloaded[0],
            whisper_fn=whisper_fn,
            ocr_fn=ocr_fn,
            frame_extractor_fn=frame_extractor_fn,
            max_keyframes=max_keyframes,
        )
        parsed.title = video_title
        parsed.metadata["url"] = safe_url
        parsed.metadata["format"] = "video_url"
        return parsed


async def parse_video_url(
    url: str,
    *,
    mode: Literal["transcript", "ad_frames"] = "transcript",
    offline_mode: bool = False,
    max_duration_seconds: int = 3600,
    max_keyframes: int = 8,
    max_filesize_bytes: int = 150 * 1024 * 1024,
    whisper_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    ocr_fn: Callable[[bytes], str] | None = None,
    frame_extractor_fn: Callable[[Path, int], list[tuple[float, bytes]]] | None = None,
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> ParsedDocument:
    if offline_mode:
        raise OfflineBlockedError("Режим «Только офлайн» включён: загрузка видео по ссылкам заблокирована.")

    safe_url = validate_public_url(url, resolver=resolver)
    return await asyncio.to_thread(
        _parse_video_url_sync,
        safe_url,
        mode=mode,
        max_duration_seconds=max_duration_seconds,
        max_keyframes=max_keyframes,
        max_filesize_bytes=max_filesize_bytes,
        whisper_fn=whisper_fn,
        ocr_fn=ocr_fn,
        frame_extractor_fn=frame_extractor_fn,
    )
