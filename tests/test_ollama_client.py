import asyncio
import json

import httpx
import pytest

from ollama_lawyer.services.ollama_client import OllamaClient, OllamaConnectionError
from ollama_lawyer.services.security import OfflineBlockedError


@pytest.mark.asyncio
async def test_embed_forces_cpu_num_gpu_zero():
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]})

    client = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    vectors = await client.embed(["текст 1", "текст 2"], model="bge-m3")
    assert len(vectors) == 2
    assert captured[0]["model"] == "bge-m3"
    assert captured[0]["options"]["num_gpu"] == 0


@pytest.mark.asyncio
async def test_vision_swap_unloads_chat_before_and_vision_after():
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append((request.url.path, body))
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "На баннере мелкий шрифт"}})
        return httpx.Response(404)

    client = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    out = await client.analyze_images(
        vision_model="gemma3:4b",
        prompt="Проверь рекламу",
        image_bytes_list=[b"\x89PNG\r\n\x1a\nfake"],
        active_chat_model="qwen2.5:7b",
    )
    assert "мелкий шрифт" in out
    assert len(calls) == 3
    assert calls[0] == ("/api/generate", {"model": "qwen2.5:7b", "prompt": "", "keep_alive": 0, "stream": False})
    assert calls[1][0] == "/api/chat"
    assert calls[1][1]["model"] == "gemma3:4b"
    assert len(calls[1][1]["messages"][0]["images"]) == 1
    assert calls[2] == ("/api/generate", {"model": "gemma3:4b", "prompt": "", "keep_alive": 0, "stream": False})


@pytest.mark.asyncio
async def test_pull_blocked_in_offline_mode():
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"status": "success"})

    client = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    with pytest.raises(OfflineBlockedError):
        async for _ in client.pull_model("qwen2.5:7b", offline_mode=True):
            pass
    assert called is False


@pytest.mark.asyncio
async def test_chat_stream_respects_cancel_event_and_health_and_tags():
    ndjson_lines = [
        json.dumps({"message": {"content": "Часть 1 "}, "done": False}),
        json.dumps({"message": {"content": "Часть 2 "}, "done": False}),
        json.dumps({"message": {"content": "Часть 3 "}, "done": False}),
        json.dumps({"message": {"content": "Часть 4 "}, "done": False}),
        json.dumps({"message": {"content": ""}, "done": True}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.6.2"})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b", "size": 4_700_000_000}]})
        if request.url.path == "/api/chat":
            return httpx.Response(200, content=("\n".join(ndjson_lines) + "\n").encode("utf-8"))
        return httpx.Response(404)

    client = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    h = await client.health()
    assert h["reachable"] is True and h["version"] == "0.6.2"
    models = await client.list_models()
    assert models[0]["name"] == "qwen2.5:7b"

    cancel_event = asyncio.Event()
    received: list[str] = []
    async for chunk in client.chat_stream(
        model="qwen2.5:7b",
        messages=[{"role": "user", "content": "Привет"}],
        cancel_event=cancel_event,
    ):
        received.append(chunk)
        if len(received) == 2:
            cancel_event.set()
    assert received == ["Часть 1 ", "Часть 2 "]

    # Unreachable Ollama returns Russian diagnostic
    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    bad_client = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(failing_handler))
    bad_h = await bad_client.health()
    assert bad_h["reachable"] is False
    assert "Ollama" in (bad_h["error"] or "")
    with pytest.raises(OllamaConnectionError):
        await bad_client.chat_complete(model="qwen2.5:7b", messages=[{"role": "user", "content": "test"}])
