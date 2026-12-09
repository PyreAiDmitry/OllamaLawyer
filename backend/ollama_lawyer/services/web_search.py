from __future__ import annotations

import asyncio
import socket
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from ollama_lawyer.ingestion.parsers_media import parse_html_content
from ollama_lawyer.services.security import (
    OfflineBlockedError,
    SSRFError,
    safe_http_get,
    sanitize_search_query,
)

RF_LEGAL_DOMAINS = (
    "vsrf.ru",
    "pravo.gov.ru",
    "sudact.ru",
    "fas.gov.ru",
    "consultant.ru",
    "garant.ru",
    "legalacts.ru",
)

RF_COURT_DOMAINS = (
    "sudact.ru",
    "vsrf.ru",
    "kad.arbitr.ru",
    "consultant.ru",
    "garant.ru",
)

_CAPTCHA_HINTS = (
    "captcha",
    "капча",
    "подтвердите, что вы не робот",
    "access denied",
    "cloudflare",
    "ddos-guard",
    "showcaptcha",
)


@dataclass
class WebSearchResult:
    title: str
    url: str
    snippet: str
    full_text: str
    fetched_ok: bool
    blocked_reason: str | None
    domain: str


def _default_ddg_search(query: str, max_results: int = 6) -> list[dict[str, Any]]:
    from ddgs import DDGS

    with DDGS() as ddgs:
        rows = list(ddgs.text(query, region="ru-ru", max_results=max_results))
    return rows


class WebLegalSearcher:
    """Two-stage anonymized RF legal web search with CAPTCHA-honest degradation."""

    def __init__(
        self,
        *,
        searxng_url: str | None = None,
        ddg_fn: Callable[[str, int], list[dict[str, Any]]] | None = None,
        http_client: httpx.AsyncClient | None = None,
        resolver: Callable[..., Any] = socket.getaddrinfo,
        max_web_bytes: int = 5_000_000,
    ) -> None:
        self.searxng_url = (searxng_url or "").strip().rstrip("/")
        self.ddg_fn = ddg_fn or _default_ddg_search
        self.http_client = http_client
        self.resolver = resolver
        self.max_web_bytes = max_web_bytes

    async def _search_searxng(self, query: str, max_results: int) -> list[dict[str, Any]]:
        url = f"{self.searxng_url}/search"
        params = {"q": query, "format": "json", "language": "ru-RU"}
        if self.http_client is not None:
            resp = await self.http_client.get(url, params=params, timeout=15.0)
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()
        out: list[dict[str, Any]] = []
        for item in (data.get("results") or [])[:max_results]:
            out.append(
                {
                    "title": item.get("title", ""),
                    "href": item.get("url", ""),
                    "body": item.get("content", ""),
                }
            )
        return out

    async def _execute_query(self, query: str, max_results: int) -> list[dict[str, Any]]:
        if self.searxng_url:
            try:
                rows = await self._search_searxng(query, max_results)
                if rows:
                    return rows
            except Exception:
                pass
        try:
            return await asyncio.to_thread(self.ddg_fn, query, max_results)
        except Exception:
            return []

    async def _fetch_page(self, url: str) -> tuple[str, bool, str | None]:
        try:
            if self.http_client is not None:
                final_url, status_code, ctype, raw = await safe_http_get(
                    self.http_client,
                    url,
                    max_bytes=self.max_web_bytes,
                    resolver=self.resolver,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=8.0, read=15.0, write=10.0, pool=8.0)
                ) as client:
                    final_url, status_code, ctype, raw = await safe_http_get(
                        client,
                        url,
                        max_bytes=self.max_web_bytes,
                        resolver=self.resolver,
                    )
        except SSRFError:
            return "", False, "Заблокирован небезопасный адрес (SSRF)"
        except Exception:
            return "", False, "Портал не ответил или ограничил автоматическую загрузку"

        if status_code in (401, 403, 429, 451) or status_code >= 500:
            return "", False, f"Портал ограничил автоматическую загрузку (HTTP {status_code})"

        sample = raw[:4096].decode("utf-8", errors="ignore").lower()
        if any(h in sample for h in _CAPTCHA_HINTS) and len(raw) < 35_000:
            return "", False, "Портал ограничил автоматическую загрузку (требуется проверка/капча)"

        if "html" in ctype.lower() or b"<html" in raw[:512].lower():
            parsed = parse_html_content(raw, title=final_url, url=final_url, mode="article")
            text = parsed.full_text.strip()
            if len(text) >= 60:
                return text[:8000], True, None
            return "", False, "Портал вернул страницу без доступного полного текста"

        text = raw.decode("utf-8", errors="ignore").strip()
        return text[:8000], bool(text), None if text else "Пустой ответ сервера"

    async def search_legal(
        self,
        queries: list[str],
        *,
        offline_mode: bool = False,
        prefer_court_domains: bool = False,
        max_results: int = 6,
    ) -> tuple[list[WebSearchResult], list[str]]:
        if offline_mode:
            raise OfflineBlockedError(
                "Режим «Только офлайн» включён: поиск в интернете заблокирован."
            )

        sanitized_base = [sanitize_search_query(q) for q in queries if q and q.strip()]
        sanitized_base = [q for q in dict.fromkeys(sanitized_base) if q]
        if not sanitized_base:
            return [], []

        domains = RF_COURT_DOMAINS if prefer_court_domains else RF_LEGAL_DOMAINS
        domain_filter = " OR ".join(f"site:{d}" for d in domains[:4])

        executed_queries: list[str] = []
        raw_hits: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        for base_q in sanitized_base[:3]:
            # Stage 1: targeted RF legal domains
            targeted_q = f"{base_q} ({domain_filter})"
            executed_queries.append(targeted_q)
            hits = await self._execute_query(targeted_q, max_results)

            # Stage 2: broad Russian legal fallback if targeted search is empty
            if not hits:
                broad_q = f"{base_q} судебная практика закон РФ" if prefer_court_domains else f"{base_q} законодательство РФ"
                broad_q = sanitize_search_query(broad_q, max_chars=180)
                executed_queries.append(broad_q)
                hits = await self._execute_query(broad_q, max_results)

            for h in hits:
                href = (h.get("href") or h.get("url") or "").strip()
                if not href or href in seen_urls:
                    continue
                seen_urls.add(href)
                raw_hits.append(h)
                if len(raw_hits) >= max_results:
                    break
            if len(raw_hits) >= max_results:
                break

        results: list[WebSearchResult] = []
        for h in raw_hits[:max_results]:
            href = (h.get("href") or h.get("url") or "").strip()
            title = (h.get("title") or href).strip()
            snippet = (h.get("body") or h.get("snippet") or "").strip()
            domain = urlparse(href).netloc.lower()
            full_text, fetched_ok, blocked_reason = await self._fetch_page(href)
            results.append(
                WebSearchResult(
                    title=title,
                    url=href,
                    snippet=snippet,
                    full_text=full_text,
                    fetched_ok=fetched_ok,
                    blocked_reason=blocked_reason,
                    domain=domain,
                )
            )

        return results, executed_queries
