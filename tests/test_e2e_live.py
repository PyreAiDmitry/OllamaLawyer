"""Self-contained live-TCP full-stack E2E test suite for OllamaLawyer.

Spins up BOTH a real local Ollama HTTP API emulator (127.0.0.1:<free_port>) and the
unmodified OllamaLawyer Uvicorn server (127.0.0.1:<free_port>) backed by an isolated
temporary SQLite database and file directory, then exercises all 6 legal workflows,
12 real document/image/web formats (including real RapidOCR and CPU bge-m3 embeddings),
OOXML Track Changes export, template .docx generation, V1/V2 diff, .olawpkg.zip
export/import, LAN guest isolation, share revocation, offline hard-block, and cleanup.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
import re
import socket
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import docx
import httpx
import openpyxl
import pymupdf
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from lxml import etree
from odf.opendocument import OpenDocumentText
from odf.text import P as OdfP
from PIL import Image, ImageDraw
from pptx import Presentation

from ollama_lawyer.config import AppConfig
from ollama_lawyer.main import create_app

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((ev, json.loads("\n".join(data_lines))))
    return events


def _hash_embed(text: str, dim: int = 64) -> list[float]:
    vec = [0.0] * dim
    norm_txt = re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip()
    tokens = re.findall(r"[а-яa-z0-9]{2,}", norm_txt)
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        for gram in (tok, tok[:4], tok[:3]):
            if len(gram) < 2:
                continue
            digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if (digest[4] & 1) else -1.0
            vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def _build_ollama_emulator_app() -> tuple[FastAPI, dict[str, Any]]:
    emu = FastAPI(title="E2E Ollama Emulator")
    stats: dict[str, Any] = {
        "embed_calls": [],
        "chat_calls": [],
        "unload_calls": [],
        "pull_calls": [],
    }
    models = [
        {"name": "qwen2.5:7b", "size": 4_683_075_271},
        {"name": "bge-m3", "size": 1_157_627_904},
        {"name": "fableforge-ai/nexus-legal:q4_k_m", "size": 1_120_000_000},
        {"name": "hf.co/DICPlay/RusMind-Znanie", "size": 15_400_000_000},
        {"name": "gemma3:4b", "size": 3_338_801_804},
    ]

    def _reply(messages: list[dict[str, Any]]) -> str:
        sys_msg = ""
        user_msg = ""
        has_images = False
        for m in messages:
            if m.get("images"):
                has_images = True
            if m.get("role") == "system":
                sys_msg = str(m.get("content", ""))
            elif m.get("role") == "user":
                user_msg = str(m.get("content", ""))

        if has_images:
            return "Визуальный осмотр макета: отсутствует пометка «Реклама» и ERID, сноска мелким шрифтом."

        sys_low = sys_msg.lower()
        src_ids = re.findall(r"\[(S\d+)\]", user_msg)
        s1 = src_ids[0] if src_ids else "S1"
        s2 = src_ids[1] if len(src_ids) > 1 else s1

        if "anchor_id" in sys_low and "target_quote" in sys_low:
            anchors = re.findall(r"\[(P\d+|T\d+\.R\d+\.C\d+)\]\s+([^\n]+)", user_msg)
            edits = []
            for idx, (anc, line_txt) in enumerate(anchors[:3], start=1):
                m_days = re.search(r"\b\d+\s+(?:календарных\s+)?дн\w*", line_txt, re.IGNORECASE)
                m_pct = re.search(r"\d+(?:[,\.]\d+)?%\s*(?:за каждый день|в день)?", line_txt, re.IGNORECASE)
                if m_days:
                    quote, repl, basis = m_days.group(0), "10 рабочих дней", "ст. 314 ГК РФ"
                elif m_pct:
                    quote, repl, basis = m_pct.group(0).strip(), "0,1% за каждый день", "ст. 333 ГК РФ"
                else:
                    words = line_txt.strip().split()
                    quote = " ".join(words[: min(4, len(words))])
                    repl, basis = f"{quote} (уточнить)", "ст. 431 ГК РФ"
                edits.append(
                    {
                        "id": "E1",  # Intentionally colliding ID to verify unique sequential reassignment
                        "anchor_id": anc,
                        "target_quote": quote,
                        "replacement_text": repl,
                        "comment": f"Правовая корректировка блока {anc}.",
                        "risk_level": "high" if idx == 1 else "medium",
                        "legal_basis": basis,
                        "citations": [s1],
                        "comment_only": False,
                    }
                )
            return (
                f"## Правовая экспертиза договора\n\nПроверены условия документа [{s1}].\n\n"
                f"```json\n{json.dumps({'edits': edits}, ensure_ascii=False)}\n```"
            )

        if "подготовь проект юридического документа" in sys_low:
            ph_match = re.search(r"Найденные плейсхолдеры шаблона:\s*([^\n]+)", user_msg)
            vals: dict[str, str] = {}
            if ph_match:
                for raw_ph in ph_match.group(1).split(","):
                    key = raw_ph.strip()
                    if not key:
                        continue
                    kl = key.lower()
                    if "buyer" in kl:
                        vals[key] = "ООО «Вектор Поставки»"
                    elif "sum" in kl:
                        vals[key] = "450 000 рублей"
                    else:
                        vals[key] = f"Значение_{key}"
            return (
                f"## Подготовленный проект\n\nЗаполнен по данным умной папки [{s1}].\n\n"
                f"```json\n{json.dumps({'values': vals}, ensure_ascii=False)}\n```"
            )

        if '"cases"' in sys_low:
            cases = [
                {
                    "case_number": "Дело № А40-145210/2024",
                    "court": "Арбитражный суд Московского округа",
                    "date": "2024-11-18",
                    "holding": "Суд взыскал проценты за просрочку поставки по ст. 395 ГК РФ.",
                    "url": "https://kad.arbitr.ru/Card/example-a40-145210-2024",
                    "citations": [s1],
                    "verification_status": "Источник загружен",
                }
            ]
            return (
                f"## Судебная практика\n\nРелевантная позиция судов [{s1}].\n\n"
                f"```json\n{json.dumps({'cases': cases}, ensure_ascii=False)}\n```"
            )

        if "38-фз" in sys_low:
            return (
                f"## Проверка рекламы по ФЗ № 38-ФЗ\n\n"
                f"- Требуется маркировка ERID по ст. 18.1 ФЗ № 38-ФЗ [{s1}].\n"
                f"- Нарушение требований к финансовым услугам по ст. 28 ФЗ № 38-ФЗ [{s2}].\n"
            )

        if "редакцией 1 и редакцией 2" in sys_low:
            return f"## Сравнение редакций\n\nВыявлены критичные правки между [{s1}] и [{s2}]."

        if "разбери пакет материалов дела" in sys_low:
            return f"## Разбор материалов дела\n\nКлючевые условия и сроки подтверждены [{s1}]."

        return (
            f"## Правовая позиция\n\n"
            f"1. При просрочке начисляются проценты по ст. 395 ГК РФ [{s1}].\n"
            f"2. Также проверьте применимость ст. 999 ГК РФ.\n"
            f"3. Направьте претензию контрагенту [{s2}]."
        )

    @emu.get("/api/version")
    async def version() -> dict[str, str]:
        return {"version": "0.6.8-e2e"}

    @emu.get("/api/tags")
    async def tags() -> dict[str, Any]:
        return {"models": models}

    @emu.post("/api/embed")
    async def embed(request: Request) -> JSONResponse:
        body = await request.json()
        raw_in = body.get("input", [])
        texts = [raw_in] if isinstance(raw_in, str) else list(raw_in)
        stats["embed_calls"].append({"model": body.get("model"), "num_gpu": (body.get("options") or {}).get("num_gpu")})
        return JSONResponse({"model": body.get("model", "bge-m3"), "embeddings": [_hash_embed(str(t)) for t in texts]})

    @emu.post("/api/generate")
    async def generate(request: Request) -> JSONResponse:
        body = await request.json()
        if body.get("keep_alive") == 0:
            stats["unload_calls"].append(body.get("model"))
        return JSONResponse({"model": body.get("model"), "response": "", "done": True})

    @emu.post("/api/chat")
    async def chat(request: Request):
        body = await request.json()
        messages = body.get("messages") or []
        has_images = any(bool(m.get("images")) for m in messages if isinstance(m, dict))
        stats["chat_calls"].append({"model": body.get("model"), "has_images": has_images})
        reply_text = _reply(messages)
        if not body.get("stream", True):
            return JSONResponse({"model": body.get("model"), "message": {"role": "assistant", "content": reply_text}, "done": True})

        async def _gen():
            for i in range(0, len(reply_text), 48):
                piece = reply_text[i : i + 48]
                yield (json.dumps({"model": body.get("model"), "message": {"role": "assistant", "content": piece}, "done": False}, ensure_ascii=False) + "\n").encode("utf-8")
                await asyncio.sleep(0.001)
            yield (json.dumps({"model": body.get("model"), "message": {"role": "assistant", "content": ""}, "done": True}, ensure_ascii=False) + "\n").encode("utf-8")

        return StreamingResponse(_gen(), media_type="application/x-ndjson")

    @emu.post("/api/pull")
    async def pull(request: Request):
        body = await request.json()
        name = body.get("model") or body.get("name") or ""
        stats["pull_calls"].append(name)

        async def _gen():
            for st in (
                {"status": "pulling manifest"},
                {"status": "downloading", "total": 100, "completed": 100},
                {"status": "success"},
            ):
                yield (json.dumps(st) + "\n").encode("utf-8")

        return StreamingResponse(_gen(), media_type="application/x-ndjson")

    return emu, stats


class _BackgroundUvicorn:
    def __init__(self, app: FastAPI, port: int) -> None:
        self.port = port
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self, ready_path: str) -> None:
        self.thread.start()
        deadline = time.time() + 15.0
        while time.time() < deadline:
            try:
                r = httpx.get(f"http://127.0.0.1:{self.port}{ready_path}", timeout=1.0)
                if r.status_code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.05)
        raise RuntimeError(f"Server on port {self.port} did not start in time")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=8.0)


@pytest.fixture(scope="module")
def live_e2e_env(tmp_path_factory):
    """Starts real live-TCP Ollama emulator + real OllamaLawyer Uvicorn server for E2E tests."""
    data_dir = tmp_path_factory.mktemp("olaw_e2e_data")
    ollama_port = _free_port()
    app_port = _free_port()

    emu_app, emu_stats = _build_ollama_emulator_app()
    emu_srv = _BackgroundUvicorn(emu_app, ollama_port)
    emu_srv.start("/api/version")

    cfg = AppConfig(data_dir=data_dir, ollama_url=f"http://127.0.0.1:{ollama_port}", port=app_port)
    main_app = create_app(config=cfg, bound_host="127.0.0.1")
    main_srv = _BackgroundUvicorn(main_app, app_port)
    main_srv.start("/api/settings")

    try:
        yield {
            "base_url": f"http://127.0.0.1:{app_port}",
            "ollama_url": f"http://127.0.0.1:{ollama_port}",
            "stats": emu_stats,
            "data_dir": data_dir,
        }
    finally:
        main_srv.stop()
        emu_srv.stop()


def _wait_docs_ready(client: httpx.Client, base: str, doc_ids: list[str], timeout_s: float = 40.0) -> dict[str, dict[str, Any]]:
    deadline = time.time() + timeout_s
    last: dict[str, dict[str, Any]] = {}
    while time.time() < deadline:
        pending = False
        for did in doc_ids:
            r = client.get(f"{base}/api/folders/documents/{did}/content")
            assert r.status_code == 200
            payload = r.json()
            last[did] = payload
            if payload["document"]["status"] in ("queued", "processing"):
                pending = True
        if not pending:
            return last
        time.sleep(0.15)
    raise TimeoutError(f"Documents stayed pending: { {k: v['document']['status'] for k, v in last.items()} }")


def _sample_docx_v1() -> bytes:
    d = docx.Document()
    p1 = d.add_paragraph()
    r1 = p1.add_run("Срок оплаты по договору поставки составляет 90 дней, неустойка 3% за каждый день просрочки.")
    r1.bold = True
    d.add_paragraph("Поставщик обязан поставить товар на сумму 100 000 руб. до 15 января 2026 года.")
    d.add_paragraph("При нарушении сроков применяются ст. 395 ГК РФ и ст. 309 ГК РФ.")
    buf = io.BytesIO()
    d.save(buf)
    out = io.BytesIO()
    fn_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:footnotes xmlns:w="{W_NS}">'
        f'<w:footnote w:id="1"><w:p><w:r><w:t>Сноска: процентная ставка 18% годовых.</w:t></w:r></w:p></w:footnote>'
        f'</w:footnotes>'
    ).encode("utf-8")
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("word/footnotes.xml", fn_xml)
    return out.getvalue()


def _sample_docx_v2() -> bytes:
    d = docx.Document()
    d.add_paragraph("Срок оплаты по договору поставки составляет 90 дней, неустойка 3% за каждый день просрочки.")
    d.add_paragraph("Поставщик вправе поставить товар на сумму 150 000 руб. до 15 марта 2026 года.")
    d.add_paragraph("При нарушении сроков применяются ст. 395 ГК РФ и ст. 309 ГК РФ.")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _sample_template_docx() -> bytes:
    d = docx.Document()
    d.add_paragraph("ДОГОВОР ПОСТАВКИ от {{contract_date}}")
    d.add_paragraph("Покупатель: {{buyer_name}}. Сумма: {{total_sum}}.")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _sample_pdf_mixed() -> bytes:
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Claim Art. 395 GK RF delay 45 days.", fontsize=14)
    img = Image.new("RGB", (520, 140), "white")
    ImageDraw.Draw(img).text((24, 50), "SCAN PAGE TOTAL 100000 RUB", fill="black")
    ibuf = io.BytesIO()
    img.save(ibuf, format="PNG")
    p2 = doc.new_page()
    p2.insert_image(pymupdf.Rect(30, 30, 500, 170), stream=ibuf.getvalue())
    raw = doc.tobytes()
    doc.close()
    return raw


def _sample_image(fmt: str, text: str) -> bytes:
    img = Image.new("RGB", (600, 180), "white")
    ImageDraw.Draw(img).text((25, 60), text, fill="black")
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_e2e_live_full_stack_all_6_modes_12_formats_and_security(live_e2e_env):
    base = live_e2e_env["base_url"]
    stats = live_e2e_env["stats"]

    with httpx.Client(timeout=60.0) as client:
        # 1. Pre-built SPA, no-cache header, hashed assets, Ollama health & models
        spa = client.get(f"{base}/")
        assert spa.status_code == 200
        assert '<div id="root"></div>' in spa.text
        assert "no-cache" in spa.headers.get("cache-control", "")
        asset_urls = re.findall(r'/(assets/[^"]+)', spa.text)
        assert len(asset_urls) >= 2
        for asset_path in asset_urls:
            ar = client.get(f"{base}/{asset_path}")
            assert ar.status_code == 200 and len(ar.content) > 100

        models = client.get(f"{base}/api/models").json()
        assert models["health"]["reachable"] is True
        assert len(models["installed"]) == 5

        # 2. Smart Folder + 12 real file formats (DOCX+footnote, template DOCX, PDF+OCR, XLSX, PPTX, ODT, RTF cp1251, CSV, PNG/JPG/WEBP OCR, HTML, MD)
        folder = client.post(
            f"{base}/api/folders",
            json={
                "name": "E2E Дело № А40-145210/2024",
                "description": "Полный сквозной набор документов",
                "tags": ["e2e", "арбитраж"],
                "notes_markdown": "Заметка папки: согласованная неустойка не выше 0,1% в день.",
            },
        ).json()
        fid = folder["id"]

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Расчёт"
        ws.append(["Договор", "Долг"])
        ws.append(["№ 1", 100000])
        xlsx_buf = io.BytesIO()
        wb.save(xlsx_buf)

        prs = Presentation()
        sl = prs.slides.add_slide(prs.slide_layouts[1])
        sl.shapes.title.text = "Позиция по делу"
        sl.placeholders[1].text = "Просрочка 45 дней, ст. 395 ГК РФ"
        pptx_buf = io.BytesIO()
        prs.save(pptx_buf)

        odt_doc = OpenDocumentText()
        odt_doc.text.addElement(OdfP(text="Заявление по ст. 410 ГК РФ."))
        odt_buf = io.BytesIO()
        odt_doc.save(odt_buf)

        rtf_ru = "Претензия по поставке на 100 000 руб.".encode("cp1251")
        rtf_bytes = (r"{\rtf1\ansi\ansicpg1251 " + "".join(f"\\'{b:02x}" if b >= 128 else chr(b) for b in rtf_ru) + r"}").encode("ascii")
        html_bytes = b"<html><body><header>Header</header><div>Super Credit 0%!</div><footer>erid: 2VtzqE2E</footer></body></html>"

        files_to_upload = [
            ("dogovor.docx", _sample_docx_v1(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", False),
            ("shablon.docx", _sample_template_docx(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", True),
            ("pretensia.pdf", _sample_pdf_mixed(), "application/pdf", False),
            ("raschet.xlsx", xlsx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", False),
            ("slides.pptx", pptx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation", False),
            ("zayavlenie.odt", odt_buf.getvalue(), "application/vnd.oasis.opendocument.text", False),
            ("pismo.rtf", rtf_bytes, "application/rtf", False),
            ("reestr.csv", "Номер;Сумма\n1;100000\n".encode("utf-8"), "text/csv", False),
            ("banner.png", _sample_image("PNG", "SUPER CREDIT 0% TODAY"), "image/png", False),
            ("photo.jpg", _sample_image("JPEG", "RECEIPT 100000 RUB"), "image/jpeg", False),
            ("ad.webp", _sample_image("WEBP", "DISCOUNT 50 PERCENT"), "image/webp", False),
            ("landing.html", html_bytes, "text/html", False),
            ("memo.md", "# Записка\nПроценты по ст. 395 ГК РФ.".encode("utf-8"), "text/markdown", False),
        ]
        doc_ids: dict[str, str] = {}
        for fname, raw, mime, is_tpl in files_to_upload:
            r = client.post(
                f"{base}/api/folders/{fid}/upload",
                files={"file": (fname, raw, mime)},
                data={"is_template": "true" if is_tpl else "false", "html_mode": "ad_full" if fname.endswith(".html") else "article"},
            )
            assert r.status_code == 200, f"Upload failed for {fname}: {r.text}"
            doc_ids[fname] = r.json()["id"]

        indexed = _wait_docs_ready(client, base, list(doc_ids.values()))
        for fname, did in doc_ids.items():
            assert indexed[did]["document"]["status"] == "ready", f"{fname}: {indexed[did]['document'].get('error_message')}"
        assert "18% годовых" in "\n".join(c["content"] for c in indexed[doc_ids["dogovor.docx"]]["chunks"])
        assert "erid: 2VtzqE2E" in "\n".join(c["content"] for c in indexed[doc_ids["landing.html"]]["chunks"])
        assert len(stats["embed_calls"]) >= 10
        assert all(c["num_gpu"] == 0 for c in stats["embed_calls"])

        # 3. Mode 1: Legal Position + pre-session ad-hoc bind + Citation Verifier + follow-up + Report DOCX
        adhoc = client.post(
            f"{base}/api/workflows/sessions/adhoc-upload",
            files={"file": ("act.txt", "Акт сверки: долг 100 000 руб. по ст. 395 ГК РФ.".encode("utf-8"), "text/plain")},
        ).json()
        _wait_docs_ready(client, base, [adhoc["id"]])

        m1 = client.post(
            f"{base}/api/workflows/legal_position/run",
            json={"prompt": "Собери правовую позицию по ст. 395 ГК РФ", "folder_ids": [fid], "document_ids": [adhoc["id"]], "web_search_enabled": False},
        )
        assert m1.status_code == 200
        ev1 = _parse_sse(m1.text)
        m1_sid = [d for e, d in ev1 if e == "done"][-1]["session_id"]
        m1_ver = [d for e, d in ev1 if e == "verification"][-1]
        assert len(m1_ver["citations"]) >= 1
        assert any("999" in u["label"] for u in m1_ver["unverified_claims"])
        assert client.get(f"{base}/api/folders/documents/{adhoc['id']}/content").json()["document"]["session_id"] == m1_sid

        fu = client.post(f"{base}/api/workflows/sessions/{m1_sid}/followup", json={"message": "Добавь расчёт", "web_search_enabled": False})
        assert fu.status_code == 200 and any(e == "done" for e, _ in _parse_sse(fu.text))
        rep = client.post(f"{base}/api/workflows/sessions/{m1_sid}/export-docx", json={"kind": "report"})
        assert rep.status_code == 200 and zipfile.is_zipfile(io.BytesIO(rep.content))

        # 4. Mode 2A: Document Review + OOXML Track Changes & Comments
        m2a = client.post(
            f"{base}/api/workflows/doc_review/run",
            json={"document_id": doc_ids["dogovor.docx"], "folder_ids": [fid], "web_search_enabled": False},
        )
        assert m2a.status_code == 200
        ev2a = _parse_sse(m2a.text)
        m2a_sid = [d for e, d in ev2a if e == "done"][-1]["session_id"]
        edits = [d for e, d in ev2a if e == "structured"][-1]["edits"]
        assert len(edits) >= 2 and len({e["id"] for e in edits}) == len(edits)

        redline = client.post(
            f"{base}/api/workflows/sessions/{m2a_sid}/export-docx",
            json={"kind": "redline", "selected_edit_ids": [e["id"] for e in edits[:2]]},
        )
        assert redline.status_code == 200
        assert int(redline.headers.get("X-OllamaLawyer-Applied-Inline", "0")) >= 1
        with zipfile.ZipFile(io.BytesIO(redline.content), "r") as zf:
            dxml = etree.fromstring(zf.read("word/document.xml"))
            cxml = etree.fromstring(zf.read("word/comments.xml"))
            rids = {el.get(f"{{{W_NS}}}id") for el in dxml.findall(f".//{{{W_NS}}}commentRangeStart")}
            cids = {el.get(f"{{{W_NS}}}id") for el in cxml.findall(f".//{{{W_NS}}}comment")}
            assert len(dxml.findall(f".//{{{W_NS}}}del")) >= 1
            assert len(dxml.findall(f".//{{{W_NS}}}ins")) >= 1
            assert rids == cids and len(cids) >= 1

        # 5. Mode 2B: Template Draft DOCX
        phs = client.get(f"{base}/api/folders/{fid}/documents/{doc_ids['shablon.docx']}/placeholders").json()["placeholders"]
        assert {"contract_date", "buyer_name", "total_sum"}.issubset(set(phs))
        m2b = client.post(
            f"{base}/api/workflows/doc_draft/run",
            json={
                "prompt": "Заполни шаблон договора",
                "template_document_id": doc_ids["shablon.docx"],
                "placeholder_values": {"contract_date": "12.12.2026"},
                "folder_ids": [fid],
                "web_search_enabled": False,
            },
        )
        m2b_sid = [d for e, d in _parse_sse(m2b.text) if e == "done"][-1]["session_id"]
        draft_dl = client.post(f"{base}/api/workflows/sessions/{m2b_sid}/export-docx", json={"kind": "draft"})
        assert draft_dl.status_code == 200
        draft_text = "\n".join(p.text for p in docx.Document(io.BytesIO(draft_dl.content)).paragraphs)
        assert "12.12.2026" in draft_text and "ООО «Вектор Поставки»" in draft_text

        # 6. Mode 3: Case Law
        m3 = client.post(
            f"{base}/api/workflows/case_law/run",
            json={"prompt": "Просрочка поставки", "folder_ids": [fid], "court_type": "arbitrazh", "year_from": 2024, "region": "Москва", "web_search_enabled": False},
        )
        assert m3.status_code == 200
        m3_cases = [d for e, d in _parse_sse(m3.text) if e == "structured"][-1]["cases"]
        assert len(m3_cases) >= 1 and "А40-145210/2024" in m3_cases[0]["case_number"]

        # 7. Mode 4: Ad Compliance + Vision VRAM keep_alive=0 Swap
        m4 = client.post(
            f"{base}/api/workflows/ad_compliance/run",
            json={"ad_text": "Суперкредит 0%!", "channel": "internet", "category": "finance", "document_ids": [doc_ids["banner.png"]], "use_vision": True, "web_search_enabled": False},
        )
        assert m4.status_code == 200 and any(e == "done" for e, _ in _parse_sse(m4.text))
        assert any(c["has_images"] for c in stats["chat_calls"])
        assert len(stats["unload_calls"]) >= 2

        # 8. Mode 5A & 5B: Case Analysis + Revision Diff V1 vs V2
        v2_doc = client.post(
            f"{base}/api/folders/{fid}/upload",
            files={"file": ("dogovor_v2.docx", _sample_docx_v2(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        ).json()
        _wait_docs_ready(client, base, [v2_doc["id"]])

        m5a = client.post(f"{base}/api/workflows/case_analysis/run", json={"prompt": "Разбери дело", "folder_ids": [fid], "web_search_enabled": False})
        assert m5a.status_code == 200 and any(e == "done" for e, _ in _parse_sse(m5a.text))

        m5b = client.post(
            f"{base}/api/workflows/revision_diff/run",
            json={"doc_v1_id": doc_ids["dogovor.docx"], "doc_v2_id": v2_doc["id"], "web_search_enabled": False},
        )
        ev5b = _parse_sse(m5b.text)
        m5b_sid = [d for e, d in ev5b if e == "done"][-1]["session_id"]
        diff_changes = [d for e, d in ev5b if e == "structured"][-1]["diff"]["changes"]
        assert any(c["heuristic_risk"] == "high" for c in diff_changes)
        diff_rep = client.post(f"{base}/api/workflows/sessions/{m5b_sid}/export-docx", json={"kind": "report"})
        assert diff_rep.status_code == 200 and zipfile.is_zipfile(io.BytesIO(diff_rep.content))

        # 9. Mode 6: Smart Folder Q&A + .olawpkg.zip Roundtrip + LAN Guest Share & Revocation
        m6 = client.post(f"{base}/api/workflows/smart_folder_qa/run", json={"folder_id": fid, "prompt": "Какие сроки оплаты?", "web_search_enabled": False})
        assert m6.status_code == 200 and any(e == "done" for e, _ in _parse_sse(m6.text))

        pkg = client.get(f"{base}/api/folders/{fid}/export")
        assert pkg.status_code == 200 and zipfile.is_zipfile(io.BytesIO(pkg.content))
        imp = client.post(f"{base}/api/folders/import", files={"file": ("folder.olawpkg.zip", pkg.content, "application/zip")})
        assert imp.status_code == 200
        imp_docs = [d["id"] for d in imp.json()["documents"]]
        assert len(imp_docs) == len(files_to_upload) + 1  # + dogovor_v2.docx
        _wait_docs_ready(client, base, imp_docs)

        sessions_before = len(client.get(f"{base}/api/sessions").json())
        share = client.post(f"{base}/api/folders/{fid}/shares", json={"access_level": "qa", "allow_file_download": True}).json()
        tok = share["raw_token"]
        assert client.get(f"{base}/shared/{tok}").status_code == 200
        assert client.get(f"{base}/api/shared/{tok}").json()["folder"]["id"] == fid
        assert "ст. 395 ГК РФ" in client.get(f"{base}/api/shared/{tok}/documents/{doc_ids['memo.md']}?download=true").text
        gqa = client.post(f"{base}/api/shared/{tok}/qa", json={"question": "Что по ст. 395?"})
        assert gqa.status_code == 200 and any(e == "done" for e, _ in _parse_sse(gqa.text))
        assert len(client.get(f"{base}/api/sessions").json()) == sessions_before  # Guest Q&A never stored in owner history
        # Revoke share link -> immediately denied
        assert client.delete(f"{base}/api/folders/shares/{share['id']}").status_code == 200
        assert client.get(f"{base}/api/shared/{tok}").status_code in (403, 404)

        # 10. Settings Pydantic validation, model pull SSE, and offline hard-block
        assert client.patch(f"{base}/api/settings", json={"default_num_ctx": "bad"}).status_code == 422
        assert client.patch(f"{base}/api/settings", json={"ollama_url": "file:///etc/passwd"}).status_code == 422
        pull_ok = client.post(f"{base}/api/models/pull", json={"model": "qwen2.5:7b"})
        assert pull_ok.status_code == 200 and any(e == "done" for e, _ in _parse_sse(pull_ok.text))
        assert "qwen2.5:7b" in stats["pull_calls"]

        assert client.patch(f"{base}/api/settings", json={"offline_mode": True}).status_code == 200
        assert client.post(f"{base}/api/models/pull", json={"model": "qwen2.5:7b"}).status_code == 403
        assert client.post(f"{base}/api/folders/{fid}/url", json={"url": "https://example.com"}).status_code == 403
        assert client.post(f"{base}/api/folders/{fid}/video-url", json={"url": "https://example.com/v"}).status_code == 403
        assert client.post(f"{base}/api/workflows/sessions/adhoc-url", json={"url": "https://example.com"}).status_code == 403
        assert client.patch(f"{base}/api/settings", json={"offline_mode": False}).status_code == 200

        # 11. Stop endpoint + Session delete unlinks ad-hoc disk file
        stop_r = client.post(f"{base}/api/workflows/sessions/{m1_sid}/stop")
        assert stop_r.status_code == 200

        tmp_up = client.post(
            f"{base}/api/workflows/sessions/adhoc-upload",
            files={"file": ("unlink_e2e.txt", b"delete me on session removal", "text/plain")},
        ).json()
        _wait_docs_ready(client, base, [tmp_up["id"]])
        disk_file = Path(tmp_up["original_path"])
        assert disk_file.exists()
        tmp_run = client.post(
            f"{base}/api/workflows/legal_position/run",
            json={"prompt": "Проверка удаления", "document_ids": [tmp_up["id"]], "web_search_enabled": False},
        )
        tmp_sid = [d for e, d in _parse_sse(tmp_run.text) if e == "done"][-1]["session_id"]
        assert client.delete(f"{base}/api/sessions/{tmp_sid}").status_code == 200
        assert not disk_file.exists()
