from pathlib import Path

import httpx
import pytest

from ollama_lawyer.config import AppConfig
from ollama_lawyer.main import create_app
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.web_search import WebLegalSearcher

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.asyncio
async def test_prebuilt_spa_served_and_shared_route_returns_html_and_launchers_exist(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    app = create_app(
        config=cfg,
        ollama_client=OllamaClient(
            "http://127.0.0.1:11434",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"version": "0.6.5", "models": []})),
        ),
        searcher=WebLegalSearcher(ddg_fn=lambda q, n: []),
    )

    async with app.router.lifespan_context(app):
        local_t = httpx.ASGITransport(app=app, client=("127.0.0.1", 51111))
        lan_t = httpx.ASGITransport(app=app, client=("192.168.1.99", 51112))

        async with httpx.AsyncClient(transport=local_t, base_url="http://127.0.0.1:8000") as local:
            r_root = await local.get("/")
            assert r_root.status_code == 200
            assert '<div id="root"></div>' in r_root.text
            assert "OllamaLawyer" in r_root.text

        async with httpx.AsyncClient(transport=lan_t, base_url="http://192.168.1.10:8000") as lan:
            # Main UI blocked for LAN peers
            assert (await lan.get("/")).status_code == 403
            # Shared guest route serves built SPA HTML
            r_shared = await lan.get("/shared/test-token")
            assert r_shared.status_code == 200
            assert '<div id="root"></div>' in r_shared.text

    # Verify Windows 11 & Linux launchers + README exist and implement exit-code 42 LAN restart loop
    install_bat = REPO_ROOT / "scripts" / "install.bat"
    start_bat = REPO_ROOT / "scripts" / "start.bat"
    start_sh = REPO_ROOT / "scripts" / "start.sh"
    build_sh = REPO_ROOT / "scripts" / "build_frontend.sh"
    readme = REPO_ROOT / "README.md"

    for p in (install_bat, start_bat, start_sh, build_sh, readme):
        assert p.exists(), f"Missing required file: {p}"

    assert "42" in start_bat.read_text(encoding="utf-8")
    assert "OLLAMA_LAWYER_SUPERVISED" in start_bat.read_text(encoding="utf-8")
    assert "42" in start_sh.read_text(encoding="utf-8")
    assert "RTX 2060 Super" in readme.read_text(encoding="utf-8")
    assert "RusMind-Znanie" in readme.read_text(encoding="utf-8")
