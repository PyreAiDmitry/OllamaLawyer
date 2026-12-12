from __future__ import annotations

import asyncio
import base64
import json
from typing import Any, AsyncIterator

import httpx

from ollama_lawyer.services.security import OfflineBlockedError


class OllamaConnectionError(RuntimeError):
    """Raised when local Ollama is unreachable or returns an error."""


class OllamaClient:
    """Async Ollama client tuned for RTX 2060 Super 8 GB VRAM + 32 GB RAM."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: int = 300,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def _make_client(self, read_timeout: float | None = None) -> httpx.AsyncClient:
        timeout = httpx.Timeout(
            connect=10.0,
            read=read_timeout if read_timeout is not None else float(self.timeout_seconds),
            write=30.0,
            pool=10.0,
        )
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "timeout": timeout,
            "follow_redirects": True,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    async def health(self) -> dict[str, Any]:
        try:
            async with self._make_client(read_timeout=10.0) as client:
                resp = await client.get("/api/version")
                resp.raise_for_status()
                data = resp.json()
                return {
                    "reachable": True,
                    "version": data.get("version"),
                    "url": self.base_url,
                    "error": None,
                }
        except Exception as exc:
            return {
                "reachable": False,
                "version": None,
                "url": self.base_url,
                "error": f"Не удалось подключиться к Ollama ({self.base_url}): {exc}. Проверьте адрес и доступность сервера.",
            }

    async def list_models(self) -> list[dict[str, Any]]:
        try:
            async with self._make_client(read_timeout=15.0) as client:
                resp = await client.get("/api/tags")
                resp.raise_for_status()
                data = resp.json()
                return list(data.get("models", []))
        except Exception as exc:
            raise OllamaConnectionError(
                f"Ошибка получения списка моделей Ollama ({self.base_url}): {exc}"
            ) from exc

    async def pull_model(
        self, model: str, *, offline_mode: bool = False
    ) -> AsyncIterator[dict[str, Any]]:
        if offline_mode:
            raise OfflineBlockedError(
                "Режим «Только офлайн» включён: загрузка новых моделей Ollama заблокирована."
            )
        try:
            async with self._make_client(read_timeout=600.0) as client:
                async with client.stream(
                    "POST", "/api/pull", json={"model": model, "stream": True}
                ) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            yield json.loads(line)
                        except json.JSONDecodeError:
                            continue
        except OfflineBlockedError:
            raise
        except Exception as exc:
            raise OllamaConnectionError(
                f"Не удалось скачать модель «{model}» через Ollama: {exc}"
            ) from exc

    async def unload_model(self, model: str) -> None:
        if not model:
            return
        try:
            async with self._make_client(read_timeout=30.0) as client:
                resp = await client.post(
                    "/api/generate",
                    json={"model": model, "prompt": "", "keep_alive": 0, "stream": False},
                )
                resp.raise_for_status()
        except Exception:
            # Best-effort VRAM release; do not crash if model was not loaded
            return

    async def embed(
        self, texts: list[str], *, model: str = "bge-m3"
    ) -> list[list[float]]:
        if not texts:
            return []
        try:
            async with self._make_client(read_timeout=120.0) as client:
                resp = await client.post(
                    "/api/embed",
                    json={
                        "model": model,
                        "input": texts,
                        # Keep embeddings strictly in 32 GB CPU RAM so 8 GB VRAM stays free for LLM
                        "options": {"num_gpu": 0},
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                embeddings = data.get("embeddings")
                if not isinstance(embeddings, list):
                    raise OllamaConnectionError("Ollama /api/embed не вернула поле embeddings")
                return embeddings
        except OllamaConnectionError:
            raise
        except Exception as exc:
            raise OllamaConnectionError(
                f"Ошибка вычисления эмбеддингов моделью «{model}»: {exc}"
            ) from exc

    async def chat_stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        num_ctx: int = 8192,
        temperature: float = 0.2,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[str]:
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "options": {
                "num_ctx": num_ctx,
                "temperature": temperature,
            },
        }
        try:
            async with self._make_client() as client:
                async with client.stream("POST", "/api/chat", json=payload) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        if not line.strip():
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        msg = data.get("message") or {}
                        content = msg.get("content") or ""
                        if content:
                            yield content
                        if data.get("done"):
                            break
        except Exception as exc:
            if cancel_event is not None and cancel_event.is_set():
                return
            raise OllamaConnectionError(
                f"Ошибка генерации ответа моделью «{model}» (Ollama {self.base_url}): {exc}"
            ) from exc

    async def chat_complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        num_ctx: int = 8192,
        temperature: float = 0.2,
    ) -> str:
        parts: list[str] = []
        async for chunk in self.chat_stream(
            model=model,
            messages=messages,
            num_ctx=num_ctx,
            temperature=temperature,
        ):
            parts.append(chunk)
        return "".join(parts)

    async def analyze_images(
        self,
        *,
        vision_model: str,
        prompt: str,
        image_bytes_list: list[bytes],
        active_chat_model: str | None = None,
        num_ctx: int = 4096,
    ) -> str:
        if not image_bytes_list:
            return ""
        if active_chat_model and active_chat_model != vision_model:
            await self.unload_model(active_chat_model)

        encoded_images = [base64.b64encode(b).decode("ascii") for b in image_bytes_list]
        payload = {
            "model": vision_model,
            "stream": True,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": encoded_images,
                }
            ],
            "options": {"num_ctx": num_ctx, "temperature": 0.1},
        }
        try:
            parts: list[str] = []
            async with self._make_client() as client:
                async with client.stream("POST", "/api/chat", json=payload) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        msg = data.get("message") or {}
                        content = msg.get("content") or ""
                        if content:
                            parts.append(content)
                        if data.get("done"):
                            break
            return "".join(parts)
        except Exception as exc:
            raise OllamaConnectionError(
                f"Ошибка визуального анализа моделью «{vision_model}»: {exc}"
            ) from exc
        finally:
            await self.unload_model(vision_model)
