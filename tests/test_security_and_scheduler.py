import asyncio
import io
import socket
import zipfile

import httpx
import pytest
from fastapi import FastAPI

from ollama_lawyer.services.scheduler import MLResourceScheduler
from ollama_lawyer.services.security import (
    LoopbackGuardMiddleware,
    OfflineBlockedError,
    SSRFError,
    UnsafeArchiveError,
    discover_lan_ipv4_addresses,
    generate_share_token,
    hash_share_token,
    safe_http_get,
    sanitize_search_query,
    validate_public_url,
    validate_zip_members,
)


@pytest.mark.asyncio
async def test_loopback_guard_blocks_lan_even_with_spoofed_x_forwarded_for():
    app = FastAPI()
    app.add_middleware(LoopbackGuardMiddleware)

    @app.get("/api/folders")
    def folders():
        return {"ok": True}

    @app.get("/api/shared/tok/info")
    def shared():
        return {"shared": True}

    @app.get("/shared/tok")
    def shared_page():
        return {"page": True}

    lan_transport = httpx.ASGITransport(app=app, client=("192.168.1.50", 51234))
    async with httpx.AsyncClient(transport=lan_transport, base_url="http://test") as lan_client:
        res_spoof = await lan_client.get(
            "/api/folders", headers={"X-Forwarded-For": "127.0.0.1"}
        )
        assert res_spoof.status_code == 403

        res_shared_api = await lan_client.get("/api/shared/tok/info")
        assert res_shared_api.status_code == 200
        assert res_shared_api.json() == {"shared": True}

        res_shared_page = await lan_client.get("/shared/tok")
        assert res_shared_page.status_code == 200

    local_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51235))
    async with httpx.AsyncClient(transport=local_transport, base_url="http://test") as local_client:
        res_local = await local_client.get("/api/folders")
        assert res_local.status_code == 200


@pytest.mark.asyncio
async def test_ssrf_blocks_private_ips_and_redirect_to_loopback():
    with pytest.raises(SSRFError):
        validate_public_url("http://127.0.0.1:11434")
    with pytest.raises(SSRFError):
        validate_public_url("http://169.254.169.254/latest/meta-data")
    with pytest.raises(SSRFError):
        validate_public_url("file:///etc/passwd")
    with pytest.raises(SSRFError):
        validate_public_url("http://[::1]:8000/")

    def fake_resolver(host, port, *args, **kwargs):
        if host == "public.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 80))]
        if host == "internal.local":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 80))]
        raise socket.gaierror("unknown")

    assert validate_public_url("https://public.example/law", resolver=fake_resolver) == "https://public.example/law"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"Location": "http://internal.local/secret"})
        return httpx.Response(200, text="secret")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SSRFError):
            await safe_http_get(
                client,
                "https://public.example/law",
                max_bytes=1024 * 1024,
                resolver=fake_resolver,
            )


def test_sanitize_search_query_strips_russian_pii():
    raw = (
        "ООО Ромашка ИНН 7707083893 ОГРН 1027700132195 СНИЛС 123-456-789 01 "
        "+7 (999) 123-45-67 ivan@mail.ru паспорт 4510 123456 неустойка ст 333 ГК РФ"
    )
    cleaned = sanitize_search_query(raw)
    assert "7707083893" not in cleaned
    assert "1027700132195" not in cleaned
    assert "123-456-789" not in cleaned
    assert "999" not in cleaned
    assert "ivan@mail.ru" not in cleaned
    assert "4510" not in cleaned
    assert "333 ГК РФ" in cleaned
    assert len(cleaned) <= 160


def test_share_token_and_zip_slip_and_bomb_rejected():
    raw, hashed = generate_share_token()
    assert len(raw) >= 32
    assert hash_share_token(raw) == hashed

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", "pwn")
    buf.seek(0)
    with zipfile.ZipFile(buf, "r") as zf:
        with pytest.raises(UnsafeArchiveError):
            validate_zip_members(zf, max_files=10, max_uncompressed_bytes=10_000)

    buf_bomb = io.BytesIO()
    with zipfile.ZipFile(buf_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.txt", "A" * 20_000)
    buf_bomb.seek(0)
    with zipfile.ZipFile(buf_bomb, "r") as zf:
        with pytest.raises(UnsafeArchiveError):
            validate_zip_members(zf, max_files=10, max_uncompressed_bytes=5_000)

    assert isinstance(discover_lan_ipv4_addresses(), list)
    assert issubclass(OfflineBlockedError, Exception)


@pytest.mark.asyncio
async def test_scheduler_pauses_background_when_foreground_requests():
    sched = MLResourceScheduler()
    events: list[str] = []

    async def bg_job(name: str, hold: float):
        async with sched.background_slot():
            events.append(f"bg_start:{name}")
            await asyncio.sleep(hold)
            events.append(f"bg_end:{name}")

    async def fg_job():
        async with sched.foreground_slot():
            events.append("fg_start")
            await asyncio.sleep(0.03)
            events.append("fg_end")

    # Start bg1, then while bg1 runs, queue bg2 AND fg -> fg must preempt bg2
    t_bg1 = asyncio.create_task(bg_job("1", 0.05))
    await asyncio.sleep(0.01)
    t_bg2 = asyncio.create_task(bg_job("2", 0.02))
    t_fg = asyncio.create_task(fg_job())
    await asyncio.gather(t_bg1, t_bg2, t_fg)

    assert events.index("bg_end:1") < events.index("fg_start")
    assert events.index("fg_end") < events.index("bg_start:2")
