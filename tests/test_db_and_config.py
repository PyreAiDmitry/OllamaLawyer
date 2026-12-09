from datetime import datetime, timedelta, timezone

import pytest

from ollama_lawyer.config import AppConfig, MODEL_PRESETS
from ollama_lawyer.db.connection import Database
from ollama_lawyer.db.repositories import Repository


def test_config_presets_match_spec():
    cfg = AppConfig()
    assert cfg.default_num_ctx == 8192
    assert cfg.ollama_timeout_seconds == 300
    assert cfg.sse_heartbeat_seconds == 10
    assert cfg.embedding_model == "bge-m3"
    assert cfg.default_model == "qwen2.5:7b"
    assert cfg.vision_model == "gemma3:4b"
    assert cfg.whisper_model == "small"
    assert cfg.whisper_device == "cpu"
    assert cfg.max_video_keyframes == 8
    assert cfg.lan_enabled is False
    assert cfg.offline_mode is False
    assert "fast_8gb" in MODEL_PRESETS
    assert MODEL_PRESETS["deep_rusmind_26b"]["model"] == "hf.co/DICPlay/RusMind-Znanie"
    assert MODEL_PRESETS["nexus_legal"]["model"] == "fableforge-ai/nexus-legal:q4_k_m"


def test_db_schema_wal_fts5_and_nullable_attachments(tmp_path):
    db = Database(tmp_path / "app.db")
    db.init_schema()
    assert db.check_wal_mode() is True

    repo = Repository(db)
    folder = repo.create_folder(
        "Дело №1", "Описание", ["договор", "поставка"], notes_markdown="# Заметки"
    )
    assert folder["notes_markdown"] == "# Заметки"
    assert folder["tags"] == ["договор", "поставка"]

    session = repo.create_session(
        mode="legal_position", title="Спор", folder_ids=[folder["id"]]
    )
    adhoc = repo.create_document(
        folder_id=None,
        session_id=session["id"],
        title="иск.pdf",
        source_type="file",
        mime_type="application/pdf",
    )
    assert adhoc["folder_id"] is None
    assert adhoc["session_id"] == session["id"]
    assert adhoc["status"] == "queued"

    repo.replace_document_chunks(
        adhoc["id"],
        [
            {
                "chunk_index": 0,
                "content": "ст. 395 ГК РФ дело А40-12345/2024",
                "content_stemmed": "ст 395 гк рф дел а40-12345/2024",
                "locator": "стр. 1",
                "embedding_blob": None,
                "embedding_model": None,
                "embedding_dim": None,
                "metadata": {"page": 1},
            }
        ],
    )
    hits = repo.search_fts("А40-12345/2024", "а40-12345/2024", session_id=session["id"])
    assert len(hits) == 1
    assert hits[0]["locator"] == "стр. 1"

    # Moving ad-hoc document into folder moves both document and chunks
    moved = repo.move_document_to_folder(adhoc["id"], folder["id"])
    assert moved["folder_id"] == folder["id"]
    assert moved["session_id"] is None
    folder_hits = repo.search_fts("395", "395", folder_ids=[folder["id"]])
    assert len(folder_hits) == 1


def test_deleting_folder_cleans_docs_and_shares_but_preserves_session_citation_snapshots(tmp_path):
    db = Database(tmp_path / "app.db")
    db.init_schema()
    repo = Repository(db)

    folder = repo.create_folder("Папка", "")
    doc = repo.create_document(
        folder_id=folder["id"],
        session_id=None,
        title="dogovor.docx",
        source_type="file",
    )
    repo.create_share_link(
        folder["id"],
        token_hash="abc123",
        access_level="read",
        allow_file_download=False,
    )
    session = repo.create_session(
        mode="smart_folder_qa", title="Q", folder_ids=[folder["id"]]
    )
    repo.add_message(
        session["id"],
        role="assistant",
        content_markdown="Ответ [S1]",
        citations=[{"id": "S1", "document_id": doc["id"], "quote": "Цитата"}],
    )

    repo.delete_folder(folder["id"])

    assert repo.get_folder(folder["id"]) is None
    assert repo.get_document(doc["id"]) is None
    assert repo.get_share_link_by_hash("abc123") is None
    msgs = repo.list_messages(session["id"])
    assert len(msgs) == 1
    assert msgs[0]["citations"][0]["quote"] == "Цитата"


def test_mismatched_embeddings_count_and_settings_and_share_expiration(tmp_path):
    db = Database(tmp_path / "app.db")
    db.init_schema()
    repo = Repository(db)

    folder = repo.create_folder("Папка 2", "")
    doc = repo.create_document(
        folder_id=folder["id"], session_id=None, title="a.txt", source_type="file"
    )
    repo.replace_document_chunks(
        doc["id"],
        [
            {
                "chunk_index": 0,
                "content": "текст",
                "content_stemmed": "текст",
                "locator": "абз. 1",
                "embedding_blob": b"\x00" * 16,
                "embedding_model": "old-embed",
                "embedding_dim": 4,
                "metadata": {},
            }
        ],
    )
    assert repo.count_mismatched_embeddings("bge-m3", 1024) == 1
    assert repo.count_mismatched_embeddings("old-embed", 4) == 0

    settings = repo.update_settings({"offline_mode": True, "default_num_ctx": 4096})
    assert settings["offline_mode"] is True
    assert settings["default_num_ctx"] == 4096

    expired_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    link = repo.create_share_link(
        folder["id"],
        token_hash="expired_hash",
        access_level="qa",
        allow_file_download=True,
        expires_at=expired_at,
    )
    assert repo.get_active_share_link_by_hash("expired_hash") is None
    repo.revoke_share_link(link["id"])
    assert repo.get_share_link_by_hash("expired_hash")["revoked_at"] is not None
