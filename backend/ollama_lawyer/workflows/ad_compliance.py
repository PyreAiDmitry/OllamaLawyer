from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, AsyncIterator

from ollama_lawyer.ingestion.parsers_media import (
    default_extract_video_keyframes,
    parse_video_url,
    parse_web_url,
)
from ollama_lawyer.services.security import OfflineBlockedError, sanitize_search_query
from ollama_lawyer.workflows.base import SSEEvent, WorkflowRunner

_CHANNEL_LABELS: dict[str, str] = {
    "internet": "Интернет / соцсети / Telegram / таргетинг (обязательна маркировка ERID по ст. 18.1 ФЗ-38)",
    "site": "Сайт / лендинг",
    "outdoor": "Наружная реклама / баннер",
    "video": "Видеореклама / ТВ / онлайн-видео (тайминг дисклеймеров)",
    "messaging": "Рассылка (SMS / e-mail / мессенджер — согласие по ст. 18 ФЗ-38)",
}

_CATEGORY_LABELS: dict[str, str] = {
    "general": "Общие товары и услуги",
    "finance": "Финансовые услуги, кредиты, вклады, страхование (ст. 28 ФЗ-38)",
    "medicine": "Медицинские услуги, лекарства, БАДы (ст. 24–25 ФЗ-38)",
    "real_estate": "Недвижимость и долевое строительство ДДУ (ч. 7 ст. 28 ФЗ-38)",
    "alcohol": "Алкогольная продукция (ст. 21 ФЗ-38)",
    "education": "Образовательные услуги и курсы",
}


async def run_ad_compliance(
    runner: WorkflowRunner,
    *,
    ad_text: str = "",
    channel: str = "internet",
    category: str = "general",
    landing_url: str | None = None,
    video_url: str | None = None,
    document_ids: list[str] | None = None,
    folder_ids: list[str] | None = None,
    session_id: str | None = None,
    use_vision: bool = False,
    model_override: str | None = None,
    web_search_enabled: bool = True,
    title: str | None = None,
) -> AsyncIterator[SSEEvent]:
    """Mode 4: Check ad creative (text, full HTML landing, images, audio, video frames) against 38-ФЗ & ФАС."""
    settings = runner.repo.get_settings()
    offline_mode = bool(settings.get("offline_mode", False))
    vision_model = str(settings.get("vision_model", runner.config.vision_model))
    active_model = model_override or str(settings.get("default_model", runner.config.default_model))

    extra_sources: list[dict[str, Any]] = []
    material_parts: list[str] = []
    if ad_text.strip():
        material_parts.append(f"Текст креатива:\n{ad_text.strip()}")
        extra_sources.append(
            {
                "title": "Проверяемый рекламный текст",
                "locator": "Текст пользователя",
                "quote": ad_text.strip()[:1400],
                "origin": "local_doc",
                "document_id": None,
                "url": None,
            }
        )

    # Full HTML landing page fetch (preserving header, footer, ERID, INN, img alt)
    if landing_url and landing_url.strip():
        if offline_mode:
            yield SSEEvent(
                event="status",
                data={"stage": "ad_fetch", "message": "Офлайн-режим: загрузка URL лендинга пропущена."},
            )
        else:
            yield SSEEvent(event="status", data={"stage": "ad_fetch", "message": "Анализирую полную страницу лендинга (шапка, подвал, ERID)…"})
            try:
                parsed_web = await parse_web_url(
                    landing_url.strip(),
                    mode="ad_full",
                    offline_mode=offline_mode,
                    max_bytes=runner.config.max_web_bytes,
                )
                for seg in parsed_web.segments[:6]:
                    extra_sources.append(
                        {
                            "title": parsed_web.title,
                            "locator": seg.locator,
                            "quote": seg.text[:1400],
                            "origin": "web_url",
                            "document_id": None,
                            "url": landing_url.strip(),
                        }
                    )
                material_parts.append(f"Содержимое лендинга ({landing_url.strip()}):\n{parsed_web.full_text[:3000]}")
            except Exception as exc:
                material_parts.append(f"Не удалось загрузить лендинг {landing_url}: {exc}")

    # Video URL in ad_frames mode (<=480p video -> audio transcript + <=8 keyframes OCR)
    if video_url and video_url.strip() and not offline_mode:
        yield SSEEvent(event="status", data={"stage": "ad_video", "message": "Извлекаю аудиодорожку и ключевые кадры видеорекламы…"})
        try:
            parsed_vid = await parse_video_url(
                video_url.strip(),
                mode="ad_frames",
                offline_mode=offline_mode,
                max_duration_seconds=runner.config.max_video_duration_seconds,
                max_keyframes=runner.config.max_video_keyframes,
            )
            for seg in parsed_vid.segments[:8]:
                extra_sources.append(
                    {
                        "title": parsed_vid.title,
                        "locator": seg.locator,
                        "quote": seg.text[:1200],
                        "origin": "video_url",
                        "document_id": None,
                        "url": video_url.strip(),
                    }
                )
            material_parts.append(f"Видеореклама ({video_url.strip()}):\n{parsed_vid.full_text[:2500]}")
        except Exception as exc:
            material_parts.append(f"Не удалось обработать видео {video_url}: {exc}")

    # Optional Vision inspection on attached image/video documents (with strict VRAM keep_alive=0 swap!)
    if document_ids:
        image_bytes_batch: list[bytes] = []
        for did in document_ids:
            doc = runner.repo.get_document(did)
            if not doc:
                continue
            chunks = runner.repo.list_chunks(document_id=did)
            for ch in chunks[:6]:
                extra_sources.append(
                    {
                        "title": doc["title"],
                        "locator": ch["locator"],
                        "quote": ch["content"][:1200],
                        "origin": "local_doc",
                        "document_id": did,
                        "url": doc.get("source_url"),
                    }
                )
            orig = Path(doc["original_path"]) if doc.get("original_path") else None
            if use_vision and orig and orig.exists():
                ext = orig.suffix.lower()
                if ext in (".jpg", ".jpeg", ".png", ".webp"):
                    image_bytes_batch.append(orig.read_bytes())
                elif ext in (".mp4", ".mov"):
                    frames = await asyncio.to_thread(
                        default_extract_video_keyframes,
                        orig,
                        min(4, runner.config.max_video_keyframes),
                    )
                    image_bytes_batch.extend(fb for _, fb in frames)

        if use_vision and image_bytes_batch:
            yield SSEEvent(
                event="status",
                data={"stage": "vision", "message": f"Проверяю визуальные элементы и мелкий шрифт ({vision_model})…"},
            )
            try:
                async with runner.scheduler.foreground_slot():
                    vision_notes = await runner.ollama.analyze_images(
                        vision_model=vision_model,
                        prompt=(
                            "Опиши визуальные элементы этого рекламного материала для юридической проверки по ФЗ-38 «О рекламе»: "
                            "есть ли пометка «Реклама», ERID, реквизиты рекламодателя, возрастной знак, нечитаемо мелкий шрифт, "
                            "обещания вроде «лучший», «№1», «0%», медицинские или финансовые предупреждения и какую долю площади они занимают."
                        ),
                        image_bytes_list=image_bytes_batch[: runner.config.max_video_keyframes],
                        active_chat_model=active_model,
                    )
                if vision_notes.strip():
                    extra_sources.append(
                        {
                            "title": f"Визуальный осмотр ({vision_model})",
                            "locator": "Анализ макета / кадров",
                            "quote": vision_notes.strip()[:1400],
                            "origin": "local_doc",
                            "document_id": None,
                            "url": None,
                        }
                    )
                    material_parts.append(f"Результат визуального анализа:\n{vision_notes.strip()}")
            except Exception as exc:
                material_parts.append(f"Визуальная модель ({vision_model}) недоступна, проверка выполнена по OCR: {exc}")

    channel_desc = _CHANNEL_LABELS.get(channel, channel)
    cat_desc = _CATEGORY_LABELS.get(category, category)
    extra_ctx = (
        f"Канал размещения: {channel_desc}\n"
        f"Категория рекламы: {cat_desc}\n\n"
        + "\n\n".join(material_parts)
    )

    fas_q = sanitize_search_query(f"практика ФАС реклама {category} {ad_text[:60]} ФЗ 38", max_chars=120)
    prompt = f"Проверь рекламный материал ({cat_desc}, канал: {channel}) на соответствие ФЗ № 38-ФЗ «О рекламе» и подготовь рекомендации по корректировке."

    async for ev in runner.execute_standard_workflow(
        mode="ad_compliance",
        user_prompt=prompt,
        title=title or f"Проверка рекламы ({category})",
        folder_ids=folder_ids,
        document_ids=document_ids,
        session_id=session_id,
        model_override=model_override,
        web_search_enabled=web_search_enabled,
        prefer_court_domains=False,
        web_query_hints=[fas_q, f"ФАС России нарушения рекламы {category} ст 5 ст 18.1"],
        builtin_category=category,
        extra_context_text=extra_ctx,
        extra_sources=extra_sources,
        request_payload={
            "ad_text": ad_text,
            "channel": channel,
            "category": category,
            "landing_url": landing_url,
            "video_url": video_url,
            "document_ids": document_ids or [],
        },
    ):
        yield ev
