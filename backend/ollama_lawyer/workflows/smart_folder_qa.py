from __future__ import annotations

import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any, AsyncIterator

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.ingestion.worker import IngestionWorker
from ollama_lawyer.services.security import UnsafeArchiveError, validate_zip_members
from ollama_lawyer.workflows.base import SSEEvent, WorkflowRunner


def _sanitize_archive_filename(title: str, orig: Path) -> str:
    raw = Path(title).name or orig.name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw).strip(" .")
    if not cleaned:
        cleaned = orig.name
    if orig.suffix and not cleaned.lower().endswith(orig.suffix.lower()):
        cleaned = f"{cleaned}{orig.suffix}"
    return cleaned[:140]


async def run_smart_folder_qa(
    runner: WorkflowRunner,
    *,
    folder_id: str,
    question: str,
    session_id: str | None = None,
    model_override: str | None = None,
    allow_web_search: bool = True,
    persist_history: bool = True,
    title: str | None = None,
) -> AsyncIterator[SSEEvent]:
    """Mode 6: Q&A and drafting over a Smart Folder (also powers LAN guest Q&A offline-only)."""
    folder = runner.repo.get_folder(folder_id)
    if not folder:
        yield SSEEvent(event="error", data={"message": "Умная папка не найдена."})
        return

    extra_ctx = ""
    extra_sources: list[dict[str, Any]] = []
    if folder.get("notes_markdown", "").strip():
        notes = folder["notes_markdown"].strip()
        extra_ctx = f"Заметки к умной папке «{folder['name']}»:\n{notes[:2000]}"
        extra_sources.append(
            {
                "title": f"Заметки папки «{folder['name']}»",
                "locator": "notes.md",
                "quote": notes[:1400],
                "origin": "local_doc",
                "document_id": None,
                "url": None,
            }
        )

    async for ev in runner.execute_standard_workflow(
        mode="smart_folder_qa",
        user_prompt=question,
        title=title or f"{folder['name']}: {question[:45]}",
        folder_ids=[folder_id],
        session_id=session_id,
        model_override=model_override,
        web_search_enabled=allow_web_search,
        extra_context_text=extra_ctx,
        extra_sources=extra_sources,
        request_payload={"folder_id": folder_id, "question": question},
        persist_history=persist_history,
    ):
        yield ev


def export_smart_folder_package(
    repo: Repository,
    folder_id: str,
    output_path: Path,
) -> Path:
    """Exports a Smart Folder (raw files + notes + template flags + manifest, no embeddings/shares) as .olawpkg.zip."""
    folder = repo.get_folder(folder_id)
    if not folder:
        raise ValueError("Умная папка не найдена.")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    docs = repo.list_documents(folder_id=folder_id)

    manifest_docs: list[dict[str, Any]] = []
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("notes.md", folder.get("notes_markdown") or "")
        for idx, doc in enumerate(docs, start=1):
            arc_name = None
            orig = Path(doc["original_path"]) if doc.get("original_path") else None
            if doc["source_type"] == "file" and orig and orig.exists():
                safe_name = _sanitize_archive_filename(doc["title"], orig)
                arc_name = f"files/{idx:03d}_{safe_name}"
                zf.write(orig, arcname=arc_name)
            manifest_docs.append(
                {
                    "title": doc["title"],
                    "source_type": doc["source_type"],
                    "mime_type": doc["mime_type"],
                    "source_url": doc.get("source_url"),
                    "is_template": bool(doc["is_template"]),
                    "archive_file": arc_name,
                    "metadata": {
                        k: v
                        for k, v in (doc.get("metadata") or {}).items()
                        if k in ("html_mode", "video_mode")
                    },
                }
            )
        manifest = {
            "format_version": 1,
            "name": folder["name"],
            "description": folder["description"],
            "tags": folder["tags"],
            "documents": manifest_docs,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    return output_path


def import_smart_folder_package(
    repo: Repository,
    worker: IngestionWorker,
    config: AppConfig,
    zip_path: Path,
) -> dict[str, Any]:
    """Safely validates (.olawpkg.zip Zip-Slip & streamed size caps), imports folder/files, and enqueues local re-indexing."""
    config.ensure_dirs()
    max_bytes = config.max_zip_uncompressed_mb * 1024 * 1024
    with zipfile.ZipFile(zip_path, "r") as zf:
        validate_zip_members(
            zf,
            max_files=config.max_zip_files,
            max_uncompressed_bytes=max_bytes,
        )
        if "manifest.json" not in zf.namelist():
            raise ValueError("Архив не содержит manifest.json (.olawpkg.zip).")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        notes_md = zf.read("notes.md").decode("utf-8") if "notes.md" in zf.namelist() else ""

        folder = repo.create_folder(
            name=str(manifest.get("name") or "Импортированная папка"),
            description=str(manifest.get("description") or ""),
            tags=[str(t) for t in (manifest.get("tags") or [])],
            notes_markdown=notes_md,
        )

        imported_docs: list[dict[str, Any]] = []
        total_written = 0
        written_files: list[Path] = []
        try:
            for entry in manifest.get("documents") or []:
                arc_file = entry.get("archive_file")
                saved_path: str | None = None
                if arc_file and arc_file in zf.namelist():
                    safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(arc_file).name).strip(" .") or "file.bin"
                    dest = config.files_dir / f"{uuid.uuid4().hex[:12]}_{safe_base}"
                    written_files.append(dest)
                    with zf.open(arc_file, "r") as src_stream, open(dest, "wb") as dst_stream:
                        while True:
                            chunk = src_stream.read(65536)
                            if not chunk:
                                break
                            total_written += len(chunk)
                            if total_written > max_bytes:
                                raise UnsafeArchiveError(
                                    f"Фактический объём распакованного архива превышает лимит {config.max_zip_uncompressed_mb} МБ."
                                )
                            dst_stream.write(chunk)
                    saved_path = str(dest)

                doc = repo.create_document(
                    folder_id=folder["id"],
                    session_id=None,
                    title=str(entry.get("title") or "Документ"),
                    source_type=str(entry.get("source_type") or "file"),
                    mime_type=str(entry.get("mime_type") or "application/octet-stream"),
                    original_path=saved_path,
                    source_url=entry.get("source_url"),
                    is_template=bool(entry.get("is_template", False)),
                    status="queued",
                    metadata=entry.get("metadata") or {},
                )
                worker.enqueue_document(doc["id"])
                imported_docs.append(doc)
        except Exception:
            for f in written_files:
                f.unlink(missing_ok=True)
            repo.delete_folder(folder["id"])
            raise

    return {"folder": folder, "documents": imported_docs}
