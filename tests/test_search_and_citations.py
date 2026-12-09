import socket

import httpx
import pytest

from ollama_lawyer.services.citation_verifier import verify_response
from ollama_lawyer.services.legal_references import get_builtin_references
from ollama_lawyer.services.security import OfflineBlockedError
from ollama_lawyer.services.web_search import WebLegalSearcher


@pytest.mark.asyncio
async def test_web_search_sanitizes_pii_and_degrades_on_captcha():
    seen_queries: list[str] = []

    def fake_ddg(query: str, max_results: int):
        seen_queries.append(query)
        return [
            {
                "title": "Постановление АС МО по делу А40-12345/2024",
                "href": "https://sudact.ru/arbitral/doc/abc123/",
                "body": "Суд снизил неустойку по ст. 333 ГК РФ ввиду несоразмерности.",
            }
        ]

    def fake_resolver(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]

    def http_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="<html>Captcha required</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_handler)) as client:
        searcher = WebLegalSearcher(ddg_fn=fake_ddg, http_client=client, resolver=fake_resolver)
        results, executed = await searcher.search_legal(
            ["ООО Ромашка ИНН 7707083893 +7 999 111-22-33 снижение неустойки ст 333 ГК РФ"],
            offline_mode=False,
            prefer_court_domains=True,
            max_results=4,
        )

    assert len(executed) >= 1
    assert all("7707083893" not in q and "999" not in q for q in executed)
    assert len(results) == 1
    assert results[0].fetched_ok is False
    assert "ограничил" in (results[0].blocked_reason or "").lower()
    assert "333 ГК РФ" in results[0].snippet
    assert results[0].url == "https://sudact.ru/arbitral/doc/abc123/"


@pytest.mark.asyncio
async def test_web_search_falls_back_to_broad_query_and_blocks_offline():
    calls: list[str] = []

    def fake_ddg(query: str, max_results: int):
        calls.append(query)
        if "site:" in query:
            return []  # Simulate stage-1 empty
        return [
            {
                "title": "ГК РФ Статья 395",
                "href": "https://pravo.gov.ru/gk395",
                "body": "Ответственность за неисполнение денежного обязательства.",
            }
        ]

    def fake_resolver(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]

    def http_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<html><body><article><p>Статья 395 ГК РФ: проценты за пользование чужими денежными средствами.</p></article></body></html>",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_handler)) as client:
        searcher = WebLegalSearcher(ddg_fn=fake_ddg, http_client=client, resolver=fake_resolver)
        results, executed = await searcher.search_legal(["ст 395 ГК РФ проценты"], offline_mode=False)
        assert len(calls) >= 2
        assert len(results) == 1 and results[0].fetched_ok is True

        with pytest.raises(OfflineBlockedError):
            await searcher.search_legal(["ст 395 ГК РФ"], offline_mode=True)


def test_builtin_references_have_builtin_origin():
    refs = get_builtin_references("ad_compliance", category="finance")
    assert len(refs) >= 2
    assert all(r["origin"] == "builtin_reference" for r in refs)
    assert any("18.1" in r["quote"] or "ERID" in r["quote"] for r in refs)
    assert any("28" in r["quote"] or "ПСК" in r["quote"] for r in refs)


def test_citation_verifier_normalizes_statutes_and_flags_hallucinated_refs():
    sources = [
        {
            "id": "S1",
            "title": "ГК РФ",
            "locator": "Статья 395",
            "origin": "web_search",
            "quote": "Статья 395 Гражданского кодекса РФ: ответственность за неисполнение денежного обязательства",
            "url": "https://pravo.gov.ru/gk395",
        }
    ]
    text = (
        "Взыскать проценты по ст. 395 ГК РФ [S1]. "
        "Также применить ст. 333 ГК РФ и дело А40-99999/2025 [S99]."
    )
    report = verify_response(text, sources)
    assert len(report.citations) == 1
    assert report.citations[0].quote == sources[0]["quote"]  # verbatim preserved
    assert report.citations[0].verified is True
    assert any("S99" in u["label"] for u in report.unverified_claims)
    assert any("333" in u["label"] for u in report.unverified_claims)
    assert any("А40-99999/2025" in u["label"] for u in report.unverified_claims)
    assert not any("395" in u["label"] for u in report.unverified_claims)
