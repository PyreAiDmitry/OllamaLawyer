from __future__ import annotations

import httpx
import pytest

from ollama_lawyer.config import AppConfig, normalize_ollama_url
from ollama_lawyer.db.connection import Database
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.main import create_app, parse_cli_args
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.web_search import WebLegalSearcher
from ollama_lawyer.workflows.prompts import parse_resilient_structured_output


def test_normalize_ollama_url_and_cli_args():
    assert normalize_ollama_url("https://example.trycloudflare.com/") == "https://example.trycloudflare.com"
    assert normalize_ollama_url("192.168.1.10:11434/") == "http://192.168.1.10:11434"
    with pytest.raises(ValueError):
        normalize_ollama_url("file:///etc/passwd")

    args = parse_cli_args(["--ollama-url", "https://remote.example/", "--port", "8085"])
    assert args.ollama_url == "https://remote.example/"
    assert args.port == 8085


def test_parse_resilient_structured_output_strips_think_blocks():
    raw = "<think>Внутренние рассуждения модели.</think>\n## Ответ\nПрименяется ст. 395 ГК РФ [S1]."
    clean, structured = parse_resilient_structured_output(raw)
    assert "<think>" not in clean
    assert "Внутренние рассуждения" not in clean
    assert "ст. 395 ГК РФ" in clean
    assert structured is None


@pytest.mark.asyncio
async def test_test_ollama_endpoint_and_live_url_switch(tmp_path, monkeypatch):
    cfg = AppConfig(data_dir=tmp_path)
    seen_urls: list[str] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.21"})
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "qwen3:8b", "capabilities": ["completion", "thinking"]}]},
            )
        return httpx.Response(404)

    # Patch OllamaClient._make_client for test_ollama_connection so no real internet needed in unit test
    orig_make = OllamaClient._make_client

    def fake_make(self: OllamaClient, read_timeout: float | None = None) -> httpx.AsyncClient:
        if "remote-test.example" in self.base_url:
            return httpx.AsyncClient(base_url=self.base_url, transport=httpx.MockTransport(mock_handler))
        return orig_make(self, read_timeout=read_timeout)

    monkeypatch.setattr(OllamaClient, "_make_client", fake_make)

    app = create_app(
        config=cfg,
        ollama_client=OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(mock_handler)),
        searcher=WebLegalSearcher(ddg_fn=lambda q, n: []),
    )
    async with app.router.lifespan_context(app):
        t = httpx.ASGITransport(app=app, client=("127.0.0.1", 53001))
        async with httpx.AsyncClient(transport=t, base_url="http://127.0.0.1:8000") as client:
            # Invalid scheme rejected with 422
            bad = await client.post("/api/settings/test-ollama", json={"ollama_url": "file:///etc/passwd"})
            assert bad.status_code == 422

            # Valid remote HTTPS URL tested live (trailing slash normalized)
            ok = await client.post(
                "/api/settings/test-ollama",
                json={"ollama_url": "https://remote-test.example/"},
            )
            assert ok.status_code == 200
            data = ok.json()
            assert data["reachable"] is True
            assert data["version"] == "0.40.21"
            assert data["ollama_url"] == "https://remote-test.example"
            assert data["installed"][0]["name"] == "qwen3:8b"
            assert isinstance(data["latency_ms"], int)

            # Live PATCH /api/settings immediately switches app.state.ollama.base_url
            patched = await client.patch("/api/settings", json={"ollama_url": "https://remote-test.example/"})
            assert patched.status_code == 200
            assert app.state.ollama.base_url == "https://remote-test.example"


def test_explicit_startup_ollama_url_overrides_saved_db_setting(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)
    repo.update_settings({"ollama_url": "http://127.0.0.1:11434"})

    app = create_app(config=cfg, ollama_url_override="https://override.trycloudflare.com/")
    assert app.state.ollama.base_url == "https://override.trycloudflare.com"
    assert app.state.repo.get_settings()["ollama_url"] == "https://override.trycloudflare.com"


def test_parse_resilient_structured_output_handles_qwen3_array_and_markdown_fence():
    raw = (
        "```markdown\n"
        "# Правовая экспертиза\n\n"
        "- Риск по ст. 333 ГК РФ [S1].\n"
        "```\n\n"
        "```json\n"
        "[\n"
        '  {"anchor_id": "P4", "target_quote": "3% в день", "replacement_text": "0,1% в день", "comment": "Снизить",},\n'
        "]\n"
        "```"
    )
    clean, structured = parse_resilient_structured_output(raw)
    assert not clean.startswith("```markdown")
    assert clean.startswith("# Правовая экспертиза")
    assert structured is not None
    assert "edits" in structured and len(structured["edits"]) == 1
    assert structured["edits"][0]["anchor_id"] == "P4"

    cases_raw = (
        "## Практика\n"
        "```json\n"
        '[{"case_number": "А40-123/2025", "court": "АС г. Москвы", "holding": "Снижена неустойка"}]\n'
        "```"
    )
    clean_c, struct_c = parse_resilient_structured_output(cases_raw)
    assert "## Практика" in clean_c
    assert struct_c is not None and len(struct_c["cases"]) == 1


@pytest.mark.asyncio
async def test_analyze_images_streams_ndjson_with_thinking_chunks():
    seen_stream_flags: list[bool] = []
    ndjson = "\n".join(
        [
            '{"message": {"role": "assistant", "thinking": "Inspecting footer..."}, "done": false}',
            '{"message": {"role": "assistant", "content": "На баннере мелкий шрифт "}, "done": false}',
            '{"message": {"role": "assistant", "content": "и отсутствует ERID."}, "done": false}',
            '{"message": {"role": "assistant", "content": ""}, "done": true}',
        ]
    ) + "\n"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        if request.url.path == "/api/chat":
            import json as _json

            seen_stream_flags.append(bool(_json.loads(request.content).get("stream")))
            return httpx.Response(200, content=ndjson.encode("utf-8"))
        return httpx.Response(404)

    client = OllamaClient("https://remote.example", transport=httpx.MockTransport(handler))
    res = await client.analyze_images(
        vision_model="qwen3.5:9b",
        prompt="Проверь баннер",
        image_bytes_list=[b"\x89PNG\r\n\x1a\nfake"],
        active_chat_model="qwen3:8b",
    )
    assert seen_stream_flags == [True]
    assert "мелкий шрифт" in res and "ERID" in res


def test_citation_verifier_handles_grouped_bracket_citations():
    from ollama_lawyer.services.citation_verifier import verify_response

    registry = [
        {"id": "S1", "title": "Договор", "locator": "п. 3.1", "quote": "Неустойка 3% по ст. 333 ГК РФ", "origin": "local_doc"},
        {"id": "S2", "title": "ГК РФ", "locator": "ст. 309", "quote": "Обязательства исполняются по ст. 309 ГК РФ", "origin": "builtin_reference"},
    ]
    report = verify_response("Применяются ст. 333 ГК РФ и ст. 309 ГК РФ [S1, S2].", registry)
    assert [c.id for c in report.citations] == ["S1", "S2"]
    assert report.unverified_claims == []
