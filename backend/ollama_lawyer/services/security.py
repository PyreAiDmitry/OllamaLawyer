from __future__ import annotations

import hashlib
import ipaddress
import os
import posixpath
import re
import secrets
import socket
import zipfile
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


class SSRFError(ValueError):
    """Raised when a URL points to a disallowed scheme or private/internal network host."""


class UnsafeArchiveError(ValueError):
    """Raised when a ZIP archive contains path traversal or exceeds safety limits."""


class OfflineBlockedError(RuntimeError):
    """Raised when an outbound network operation is attempted while offline_mode is enabled."""


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_LAN_ALLOWED_PREFIXES = ("/shared/", "/api/shared/", "/assets/")
_LAN_ALLOWED_EXACT = {"/favicon.ico", "/favicon.svg", "/manifest.webmanifest"}


def is_loopback_ip(host: str | None) -> bool:
    if not host:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_lan_guest_path(path: str) -> bool:
    if path in _LAN_ALLOWED_EXACT:
        return True
    return any(path.startswith(prefix) for prefix in _LAN_ALLOWED_PREFIXES)


class LoopbackGuardMiddleware(BaseHTTPMiddleware):
    """Strictly restricts owner routes to loopback TCP peer IP (ignoring X-Forwarded-For)."""

    async def dispatch(self, request: Request, call_next: Callable[..., Any]):
        client_host = request.client.host if request.client else None
        if not is_loopback_ip(client_host) and not is_lan_guest_path(request.url.path):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "Доступ к основному интерфейсу разрешён только локально с этого ПК. Для совместной работы используйте ссылку /shared/<token>."
                },
            )
        return await call_next(request)


def generate_share_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, hash_share_token(raw)


def hash_share_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_forbidden_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str)
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_public_url(
    url: str,
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise SSRFError(f"Запрещённая схема URL: {parsed.scheme!r}")
    if not parsed.hostname:
        raise SSRFError("URL не содержит имени хоста")

    host = parsed.hostname.strip().lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise SSRFError(f"Доступ к локальному адресу запрещён: {host}")

    # Direct IP literal check first
    try:
        if _is_forbidden_ip(host):
            raise SSRFError(f"Доступ к внутреннему IP запрещён: {host}")
        return url.strip()
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SSRFError(f"Не удалось разрешить адрес {host}: {exc}") from exc

    if not infos:
        raise SSRFError(f"Пустой DNS-ответ для {host}")

    for info in infos:
        sockaddr = info[4]
        ip_str = sockaddr[0]
        try:
            if _is_forbidden_ip(ip_str):
                raise SSRFError(f"Хост {host} указывает на внутренний адрес {ip_str}")
        except ValueError as exc:
            raise SSRFError(f"Некорректный IP-адрес {ip_str}") from exc

    return url.strip()


async def safe_http_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int = 5_000_000,
    max_redirects: int = 5,
    headers: dict[str, str] | None = None,
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> tuple[str, int, str, bytes]:
    """Performs an SSRF-safe GET validating every redirect hop and enforcing a byte cap."""
    current_url = validate_public_url(url, resolver=resolver)
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) OllamaLawyer/0.1",
        **(headers or {}),
    }

    for _ in range(max_redirects + 1):
        async with client.stream(
            "GET", current_url, headers=req_headers, follow_redirects=False
        ) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    raise SSRFError("Пустой редирект без заголовка Location")
                next_url = urljoin(current_url, location)
                current_url = validate_public_url(next_url, resolver=resolver)
                continue

            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes(65536):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Размер ответа превышает лимит {max_bytes} байт")
                chunks.append(chunk)
            content_type = resp.headers.get("content-type", "")
            return current_url, resp.status_code, content_type, b"".join(chunks)

    raise SSRFError("Слишком много перенаправлений при загрузке URL")


# Regex patterns for Russian PII stripping in outbound web search queries
_PII_PATTERNS: list[re.Pattern[str]] = [
    # Emails
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    # Russian phone numbers (+7 / 8 ...)
    re.compile(r"(?<!\d)(?:\+7|8)[\s\-\(\)]*\d{3}[\s\-\(\)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"),
    # SNILS (XXX-XXX-XXX XX)
    re.compile(r"\b(?:СНИЛС\s*[:№]?\s*)?\d{3}[\s\-]\d{3}[\s\-]\d{3}[\s\-]\d{2}\b", re.IGNORECASE),
    # Bank card numbers (16 digits)
    re.compile(r"\b(?:\d{4}[\s\-]?){3}\d{4}\b"),
    # Passport series & number (паспорт 4510 123456)
    re.compile(r"\bпаспорт[а-я]*\s*(?:сери[яи]\s*)?\d{2}\s?\d{2}\s*(?:№\s*)?\d{6}\b", re.IGNORECASE),
    # OGRN / OGRNIP (13 or 15 digits)
    re.compile(r"\b(?:ОГРНИП|ОГРН)\s*[:№]?\s*\d{13,15}\b", re.IGNORECASE),
    re.compile(r"(?<!\d)\d{13,15}(?!\d)"),
    # INN (10 or 12 digits)
    re.compile(r"\bИНН\s*[:№]?\s*\d{10,12}\b", re.IGNORECASE),
    re.compile(r"(?<!\d)\d{10,12}(?!\d)"),
    # Legal entity names with quotes (ООО «Ромашка», АО "Вектор")
    re.compile(r'\b(?:ООО|ОАО|ЗАО|ПАО|АО|ИП)\s+[«"„][^»"“]{1,80}[»"“]', re.IGNORECASE),
    re.compile(r"\b(?:ООО|ОАО|ЗАО|ПАО|АО|ИП)\s+[А-ЯЁA-Z][А-Яа-яЁёA-Za-z0-9\-\.]{1,40}(?:\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.)?"),
    # Monetary sums (1 500 000 руб., 50000 ₽, 10 тыс. руб., $500)
    re.compile(r"\b\d{1,3}(?:[\s\u00a0]\d{3})*(?:[.,]\d+)?\s*(?:тыс\.?\s*|млн\.?\s*|млрд\.?\s*)?(?:руб(?:лей|ля|\.)?|₽|USD|EUR|долл\.?)", re.IGNORECASE),
    # Russian street/city/house/apartment addresses
    re.compile(
        r"(?:\bг\.\s*[А-ЯЁ][а-яё\-]+\s*,?\s*)?(?:\b(?:ул\.|улица|пр-т|проспект|пер\.|переулок|ш\.|шоссе|б-р|бульвар|наб\.)\s*[А-ЯЁа-яё0-9\-\s]{2,40})(?:,?\s*д\.\s*\d+[а-яА-Я0-9/\-]*)?(?:,?\s*(?:корп\.|к\.|стр\.)\s*\d+)?(?:,?\s*кв\.\s*\d+)?",
        re.IGNORECASE,
    ),
    # 3-word Cyrillic ФИО (Иванов Иван Иванович) & surname + initials (Иванов И.И.)
    re.compile(r"\b[А-ЯЁ][а-яё]{2,25}\s+[А-ЯЁ][а-яё]{2,20}\s+[А-ЯЁ][а-яё]{4,25}(?:ич|на|ович|евич|овна|евна)\b"),
    re.compile(r"\b[А-ЯЁ][а-яё]{2,25}\s+[А-ЯЁ]\.\s*[А-ЯЁ]\."),
]


def sanitize_search_query(query: str, max_chars: int = 160) -> str:
    cleaned = query
    for pattern in _PII_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rsplit(" ", 1)[0].strip() or cleaned[:max_chars]
    return cleaned


def validate_zip_members(
    zf: zipfile.ZipFile,
    *,
    max_files: int = 500,
    max_uncompressed_bytes: int = 500 * 1024 * 1024,
) -> None:
    infos = zf.infolist()
    if len(infos) > max_files:
        raise UnsafeArchiveError(f"Архив содержит слишком много файлов ({len(infos)} > {max_files})")
    total_size = 0
    for info in infos:
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise UnsafeArchiveError(f"Недопустимый абсолютный путь в архиве: {info.filename}")
        norm = posixpath.normpath(name)
        if norm == ".." or norm.startswith("../") or "/../" in f"/{norm}/":
            raise UnsafeArchiveError(f"Обнаружен выход за пределы каталога (Zip-Slip): {info.filename}")
        total_size += max(0, info.file_size)
        if total_size > max_uncompressed_bytes:
            raise UnsafeArchiveError(
                f"Распакованный размер архива превышает лимит ({max_uncompressed_bytes} байт)"
            )


def discover_lan_ipv4_addresses() -> list[str]:
    """Returns candidate LAN IPv4 addresses sorted with physical adapters prioritized."""
    candidates: list[tuple[int, str]] = []
    seen: set[str] = set()

    # Primary outbound-interface probe (does not transmit any packet)
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            primary_ip = sock.getsockname()[0]
            if primary_ip and not is_loopback_ip(primary_ip):
                candidates.append((0, primary_ip))
                seen.add(primary_ip)
        finally:
            sock.close()
    except OSError:
        pass

    # Enumerate interfaces via psutil if available (installed as dependency)
    try:
        import psutil

        virtual_hints = ("wsl", "hyper-v", "vethernet", "docker", "vmnet", "vbox", "tun", "tap", "tailscale", "wg")
        for iface_name, addrs in psutil.net_if_addrs().items():
            lower_name = iface_name.lower()
            is_virtual = any(h in lower_name for h in virtual_hints)
            for addr in addrs:
                if addr.family != socket.AF_INET:
                    continue
                ip = addr.address
                if not ip or ip in seen or is_loopback_ip(ip) or ip.startswith("169.254."):
                    continue
                seen.add(ip)
                priority = 2 if is_virtual else 1
                candidates.append((priority, ip))
    except Exception:
        pass

    candidates.sort(key=lambda item: (item[0], item[1]))
    return [ip for _, ip in candidates]
