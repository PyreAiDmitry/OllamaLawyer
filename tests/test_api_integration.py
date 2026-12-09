import asyncio
import io
import json
import zipfile

import docx
import httpx
import pytest

from ollama_lawyer.config import AppConfig
from ollama_lawyer.main import create_app
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.web_search import WebLegalSearcher


def _mock_ollama(reply_text: str = "Правовая позиция: применить ст. 395 ГК РФ [S1]."):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.6.5"})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b", "size": 4_500_000_000}]})
        if request.url.path == "/api/embed":
            return httpx.Response(404, json={"error": "not pulled"})
        if request.url.path == "/api/chat":
            lines = [
                json.dumps({"message": {"content": reply_text}, "done": False}),
                json.dumps({"message": {"content": ""}, "done": True}),
            ]
            return httpx.Response(200, content=("\n".join(lines) + "\n").encode("utf-8"))
        return httpx.Response(404)

    return OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = "message"
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        ev_name = cur_event
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            events.append((ev_name, json.loads("\n".join(data_lines))))
    return events


@pytest.mark.asyncio
async def test_owner_crud_upload_workflow_sse_and_docx_download(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    app = create_app(
        config=cfg,
        ollama_client=_mock_ollama(),
        searcher=WebLegalSearcher(ddg_fn=lambda q, n: []),
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50001))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            # Create Smart Folder
            f_resp = await client.post("/api/folders", json={"name": "Дело по поставке", "notes_markdown": "Заметка 1"})
            assert f_resp.status_code == 200
            folder_id = f_resp.json()["id"]

            # Upload .md file
            up = await client.post(
                f"/api/folders/{folder_id}/upload",
                files={"file": ("claim.md", "Претензия по ст. 395 ГК РФ на 100 000 руб.".encode("utf-8"), "text/markdown")},
            )
            assert up.status_code == 200
            doc_id = up.json()["id"]

            # Wait for background worker to finish indexing
            for _ in range(50):
                d_res = await client.get(f"/api/folders/{folder_id}/documents")
                docs = d_res.json()
                if docs and docs[0]["status"] == "ready":
                    break
                await asyncio.sleep(0.05)
            assert docs[0]["status"] == "ready"

            # Upload a .docx template and inspect extracted placeholders
            buf = io.BytesIO()
            d = docx.Document()
            d.add_paragraph("Договор с {{buyer_name}} на сумму {{total_sum}}")
            d.save(buf)
            tpl_up = await client.post(
                f"/api/folders/{folder_id}/upload",
                files={"file": ("tpl.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
                data={"is_template": "true"},
            )
            tpl_id = tpl_up.json()["id"]
            ph_res = await client.get(f"/api/folders/{folder_id}/documents/{tpl_id}/placeholders")
            assert ph_res.status_code == 200
            assert "buyer_name" in ph_res.json()["placeholders"]

            # Run Mode 1 SSE workflow
            sse_res = await client.post(
                "/api/workflows/legal_position/run",
                json={"prompt": "Собери позицию по ст. 395 ГК РФ", "folder_ids": [folder_id], "web_search_enabled": False},
            )
            assert sse_res.status_code == 200
            events = _parse_sse(sse_res.text)
            done_payload = [d for ev, d in events if ev == "done"][-1]
            session_id = done_payload["session_id"]

            # Follow-up turn
            fu_res = await client.post(
                f"/api/workflows/sessions/{session_id}/followup",
                json={"message": "Уточни расчёт процентов", "web_search_enabled": False},
            )
            assert fu_res.status_code == 200
            assert any(ev == "done" for ev, _ in _parse_sse(fu_res.text))

            # Download .docx report
            dl = await client.post(f"/api/workflows/sessions/{session_id}/export-docx", json={"kind": "report"})
            assert dl.status_code == 200
            assert zipfile.is_zipfile(io.BytesIO(dl.content))

            # Delete original document -> GET /api/sessions/{id} annotates citation as source_deleted
            del_r = await client.delete(f"/api/folders/documents/{doc_id}")
            assert del_r.status_code == 200
            sess_r = await client.get(f"/api/sessions/{session_id}")
            assert sess_r.status_code == 200
            msgs = sess_r.json()["messages"]
            cited_docs = [c for m in msgs for c in m["citations"] if c.get("document_id") == doc_id]
            assert cited_docs and cited_docs[0].get("source_deleted") is True


@pytest.mark.asyncio
async def test_shared_link_isolation_and_loopback_enforcement(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    search_calls = [0]

    def counting_ddg(q, n):
        search_calls[0] += 1
        return []

    app = create_app(
        config=cfg,
        ollama_client=_mock_ollama("Ответ по расшаренной папке [S1]."),
        searcher=WebLegalSearcher(ddg_fn=counting_ddg),
    )

    async with app.router.lifespan_context(app):
        local_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50002))
        lan_transport = httpx.ASGITransport(app=app, client=("192.168.1.44", 50003))

        async with httpx.AsyncClient(transport=local_transport, base_url="http://127.0.0.1:8000") as owner:
            f1 = (await owner.post("/api/folders", json={"name": "Общая папка", "notes_markdown": "Общая заметка"})).json()
            await owner.post("/api/folders", json={"name": "Личная секретная папка"})
            await owner.post(
                f"/api/folders/{f1['id']}/upload",
                files={"file": ("shared.txt", "Факт по общему договору поставки.".encode("utf-8"), "text/plain")},
            )
            for _ in range(50):
                docs = (await owner.get(f"/api/folders/{f1['id']}/documents")).json()
                if docs and docs[0]["status"] == "ready":
                    break
                await asyncio.sleep(0.05)

            share_resp = await owner.post(
                f"/api/folders/{f1['id']}/shares",
                json={"access_level": "qa", "allow_file_download": False},
            )
            assert share_resp.status_code == 200
            raw_token = share_resp.json()["raw_token"]
            link_id = share_resp.json()["id"]

        async with httpx.AsyncClient(transport=lan_transport, base_url="http://192.168.1.10:8000") as guest:
            # Spoofed X-Forwarded-For MUST still receive HTTP 403 on owner routes
            r_spoof = await guest.get("/api/folders", headers={"X-Forwarded-For": "127.0.0.1"})
            assert r_spoof.status_code == 403
            r_settings = await guest.get("/api/settings")
            assert r_settings.status_code == 403

            # Valid guest route succeeds and exposes ONLY the shared folder
            r_info = await guest.get(f"/api/shared/{raw_token}")
            assert r_info.status_code == 200
            assert r_info.json()["folder"]["name"] == "Общая папка"

            # Guest Q&A works strictly offline without polluting owner sessions
            r_qa = await guest.post(f"/api/shared/{raw_token}/qa", json={"question": "Что в договоре?"})
            assert r_qa.status_code == 200
            assert any(ev == "done" for ev, _ in _parse_sse(r_qa.text))
            assert search_calls[0] == 0

        async with httpx.AsyncClient(transport=local_transport, base_url="http://127.0.0.1:8000") as owner:
            assert len((await owner.get("/api/sessions")).json()) == 0
            # Revoke share link
            assert (await owner.delete(f"/api/folders/shares/{link_id}")).status_code == 200

        async with httpx.AsyncClient(transport=lan_transport, base_url="http://192.168.1.10:8000") as guest:
            assert (await guest.get(f"/api/shared/{raw_token}")).status_code == 404


@pytest.mark.asyncio
async def test_adhoc_attachment_isolated_then_saved_to_smart_folder(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    app = create_app(
        config=cfg,
        ollama_client=_mock_ollama(),
        searcher=WebLegalSearcher(ddg_fn=lambda q, n: []),
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50004))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            f1 = (await client.post("/api/folders", json={"name": "Архив"})).json()
            # Create session via workflow run
            sse = await client.post(
                "/api/workflows/legal_position/run",
                json={"prompt": "Первичный вопрос", "folder_ids": [], "web_search_enabled": False},
            )
            sess_id = [d for ev, d in _parse_sse(sse.text) if ev == "done"][-1]["session_id"]

            # Attach ad-hoc file to session
            att = await client.post(
                f"/api/workflows/sessions/{sess_id}/attach",
                files={"file": ("adhoc.txt", "Секретное вложение задачи".encode("utf-8"), "text/plain")},
            )
            assert att.status_code == 200
            doc_id = att.json()["id"]
            assert att.json()["folder_id"] is None
            assert att.json()["session_id"] == sess_id

            # Not in folder f1 yet
            assert len((await client.get(f"/api/folders/{f1['id']}/documents")).json()) == 0

            # Move ad-hoc attachment into Smart Folder f1
            mv = await client.post(f"/api/folders/documents/{doc_id}/move", json={"target_folder_id": f1["id"]})
            assert mv.status_code == 200
            assert mv.json()["folder_id"] == f1["id"]
            assert len((await client.get(f"/api/folders/{f1['id']}/documents")).json()) == 1
