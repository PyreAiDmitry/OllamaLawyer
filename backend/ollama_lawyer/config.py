from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from urllib.parse import urlparse

from pydantic import BaseModel, Field


def normalize_ollama_url(raw: str) -> str:
    """Validates and normalizes an Ollama server URL (http/https or bare host:port)."""
    trimmed = (raw or "").strip()
    if not trimmed:
        raise ValueError("URL сервера Ollama не может быть пустым.")
    if any(ch.isspace() for ch in trimmed):
        raise ValueError("URL сервера Ollama не должен содержать пробелы.")
    if "://" not in trimmed:
        trimmed = f"http://{trimmed}"
    parsed = urlparse(trimmed)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError("Разрешены только корректные URL со схемой http:// или https://.")
    return trimmed.rstrip("/")


MODEL_PRESETS: dict[str, dict[str, Any]] = {
    "fast_8gb": {
        "id": "fast_8gb",
        "label": "Быстрый (GPU 8 ГБ — рекомендуется для РФ)",
        "model": "qwen2.5:7b",
        "num_ctx": 8192,
        "vram_estimate_gb": 5.2,
        "ram_estimate_gb": 2.0,
        "description": "Помещается целиком в 8 ГБ VRAM RTX 2060 Super, уверенно работает с российским правом и цитатами.",
    },
    "qwen3_8gb": {
        "id": "qwen3_8gb",
        "label": "Сбалансированный (GPU 8 ГБ — Qwen3 8B)",
        "model": "qwen3:8b",
        "num_ctx": 8192,
        "vram_estimate_gb": 5.6,
        "ram_estimate_gb": 2.0,
        "description": "Сильное рассуждение на русском языке в пределах 8 ГБ видеопамяти.",
    },
    "nexus_legal": {
        "id": "nexus_legal",
        "label": "Сверхбыстрый (GPU 8 ГБ — NEXUS-Legal 1.5B)",
        "model": "fableforge-ai/nexus-legal:q4_k_m",
        "num_ctx": 8192,
        "vram_estimate_gb": 1.2,
        "ram_estimate_gb": 1.0,
        "description": "Компактная юридическая модель (1.5B), мгновенные ответы; лучше для черновой проверки и международных контрактов.",
    },
    "deep_rusmind_26b": {
        "id": "deep_rusmind_26b",
        "label": "Глубокий анализ (32 ГБ ОЗУ + GPU — RusMind-Znanie 26B MoE)",
        "model": "hf.co/DICPlay/RusMind-Znanie",
        "num_ctx": 8192,
        "vram_estimate_gb": 7.0,
        "ram_estimate_gb": 14.0,
        "description": "Смесь экспертов (~26B / 4B активных), сильная русскоязычная база знаний; гибридная выгрузка GPU+RAM (только для личного некоммерческого использования).",
    },
}


class AppConfig(BaseModel):
    data_dir: Path = Field(
        default_factory=lambda: Path(os.environ.get("OLLAMA_LAWYER_DATA_DIR", "data"))
    )
    ollama_url: str = Field(
        default_factory=lambda: normalize_ollama_url(
            os.environ.get("OLLAMA_LAWYER_OLLAMA_URL")
            or os.environ.get("OLLAMA_HOST")
            or "http://127.0.0.1:11434"
        )
    )
    host: str = "127.0.0.1"
    port: int = Field(
        default_factory=lambda: int(os.environ.get("OLLAMA_LAWYER_PORT", "8000"))
    )

    # Hardware defaults tuned for Windows 11 + 32 GB RAM + RTX 2060 Super 8 GB VRAM
    active_preset: str = "fast_8gb"
    default_model: str = "qwen2.5:7b"
    embedding_model: str = "bge-m3"
    vision_model: str = "gemma3:4b"
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    default_num_ctx: int = 8192
    ollama_timeout_seconds: int = 300
    sse_heartbeat_seconds: int = 10

    # Privacy & network toggles
    offline_mode: bool = False
    lan_enabled: bool = False
    searxng_url: str = ""

    # Safety & resource caps
    max_upload_mb: int = 150
    max_web_bytes: int = 5_000_000
    max_video_duration_seconds: int = 3600
    max_video_keyframes: int = 8
    max_zip_uncompressed_mb: int = 500
    max_zip_files: int = 500

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

    def default_settings_dict(self) -> dict[str, Any]:
        return {
            "active_preset": self.active_preset,
            "default_model": self.default_model,
            "embedding_model": self.embedding_model,
            "vision_model": self.vision_model,
            "whisper_model": self.whisper_model,
            "whisper_device": self.whisper_device,
            "default_num_ctx": self.default_num_ctx,
            "offline_mode": self.offline_mode,
            "lan_enabled": self.lan_enabled,
            "ollama_url": self.ollama_url,
            "searxng_url": self.searxng_url,
        }
