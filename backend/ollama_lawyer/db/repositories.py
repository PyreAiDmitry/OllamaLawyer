from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.connection import Database


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _escape_fts_tokens(text: str) -> list[str]:
    # Extract alphanumeric / legal-identifier tokens (preserving Cyrillic, Latin, digits, hyphens, slashes)
    raw_tokens = re.findall(r"[0-9A-Za-zА-Яа-яЁё][0-9A-Za-zА-Яа-яЁё\-/\.]{0,60}", text)
    cleaned: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        t = tok.strip("./-")
        if not t or len(t) < 2 and not t.isdigit():
            continue
        low = t.lower()
        if low in seen:
            continue
        seen.add(low)
        # Double-quote every token so hyphens/slashes/dots in "А40-12345/2024" never trigger FTS5 syntax errors
        escaped = t.replace('"', '""')
        cleaned.append(f'"{escaped}"')
    return cleaned


class Repository:
    """Typed CRUD & FTS5 query layer over SQLite."""

    def __init__(self, db: Database, config: AppConfig | None = None) -> None:
        self.db = db
        self.config = config or AppConfig()

    # ── Smart Folders ──────────────────────────────────────────────────────────

    @staticmethod
    def _folder_row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "notes_markdown": row["notes_markdown"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_folder(
        self,
        name: str,
        description: str = "",
        tags: list[str] | None = None,
        notes_markdown: str = "",
    ) -> dict[str, Any]:
        folder_id = str(uuid.uuid4())
        now = utcnow_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO smart_folders (id, name, description, tags_json, notes_markdown, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (folder_id, name, description, json.dumps(tags or [], ensure_ascii=False), notes_markdown, now, now),
            )
            row = conn.execute("SELECT * FROM smart_folders WHERE id = ?", (folder_id,)).fetchone()
        return self._folder_row(row)

    def get_folder(self, folder_id: str) -> dict[str, Any] | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM smart_folders WHERE id = ?", (folder_id,)).fetchone()
        return self._folder_row(row) if row else None

    def list_folders(self) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT sf.*,
                       (SELECT COUNT(*) FROM documents d WHERE d.folder_id = sf.id) AS doc_count
                FROM smart_folders sf
                ORDER BY sf.updated_at DESC
                """
            ).fetchall()
        result = []
        for r in rows:
            item = self._folder_row(r)
            item["doc_count"] = r["doc_count"]
            result.append(item)
        return result

    def update_folder(
        self,
        folder_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        notes_markdown: str | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get_folder(folder_id)
        if not existing:
            return None
        new_name = name if name is not None else existing["name"]
        new_desc = description if description is not None else existing["description"]
        new_tags = tags if tags is not None else existing["tags"]
        new_notes = notes_markdown if notes_markdown is not None else existing["notes_markdown"]
        now = utcnow_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE smart_folders
                SET name = ?, description = ?, tags_json = ?, notes_markdown = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_name, new_desc, json.dumps(new_tags, ensure_ascii=False), new_notes, now, folder_id),
            )
            row = conn.execute("SELECT * FROM smart_folders WHERE id = ?", (folder_id,)).fetchone()
        return self._folder_row(row)

    def delete_folder(self, folder_id: str) -> bool:
        with self.db.transaction() as conn:
            cur = conn.execute("DELETE FROM smart_folders WHERE id = ?", (folder_id,))
        return cur.rowcount > 0

    # ── Documents ──────────────────────────────────────────────────────────────

    @staticmethod
    def _doc_row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "folder_id": row["folder_id"],
            "session_id": row["session_id"],
            "title": row["title"],
            "source_type": row["source_type"],
            "mime_type": row["mime_type"],
            "original_path": row["original_path"],
            "source_url": row["source_url"],
            "is_template": bool(row["is_template"]),
            "status": row["status"],
            "error_message": row["error_message"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
            "created_at": row["created_at"],
        }

    def create_document(
        self,
        *,
        folder_id: str | None,
        session_id: str | None,
        title: str,
        source_type: str,
        mime_type: str = "application/octet-stream",
        original_path: str | None = None,
        source_url: str | None = None,
        is_template: bool = False,
        status: str = "queued",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        doc_id = str(uuid.uuid4())
        now = utcnow_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO documents (
                    id, folder_id, session_id, title, source_type, mime_type,
                    original_path, source_url, is_template, status, error_message, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    doc_id,
                    folder_id,
                    session_id,
                    title,
                    source_type,
                    mime_type,
                    original_path,
                    source_url,
                    1 if is_template else 0,
                    status,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    now,
                ),
            )
            if folder_id:
                conn.execute("UPDATE smart_folders SET updated_at = ? WHERE id = ?", (now, folder_id))
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return self._doc_row(row)

    def get_document(self, document_id: str) -> dict[str, Any] | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        return self._doc_row(row) if row else None

    def list_documents(
        self,
        *,
        folder_id: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if folder_id is not None:
            clauses.append("folder_id = ?")
            params.append(folder_id)
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"SELECT * FROM documents {where} ORDER BY created_at DESC",
                params,
            ).fetchall()
        return [self._doc_row(r) for r in rows]

    def update_document_status(
        self,
        document_id: str,
        status: str,
        *,
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
        title: str | None = None,
    ) -> dict[str, Any] | None:
        doc = self.get_document(document_id)
        if not doc:
            return None
        merged_meta = {**doc["metadata"], **(metadata or {})}
        new_title = title if title is not None else doc["title"]
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE documents
                SET status = ?, error_message = ?, metadata_json = ?, title = ?
                WHERE id = ?
                """,
                (status, error_message, json.dumps(merged_meta, ensure_ascii=False), new_title, document_id),
            )
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        return self._doc_row(row)

    def update_document_flags(
        self,
        document_id: str,
        *,
        is_template: bool | None = None,
        title: str | None = None,
    ) -> dict[str, Any] | None:
        doc = self.get_document(document_id)
        if not doc:
            return None
        tpl = (1 if is_template else 0) if is_template is not None else (1 if doc["is_template"] else 0)
        new_title = title if title is not None else doc["title"]
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE documents SET is_template = ?, title = ? WHERE id = ?",
                (tpl, new_title, document_id),
            )
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        return self._doc_row(row)

    def move_document_to_folder(self, document_id: str, target_folder_id: str) -> dict[str, Any] | None:
        now = utcnow_iso()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE documents SET folder_id = ?, session_id = NULL WHERE id = ?",
                (target_folder_id, document_id),
            )
            conn.execute(
                "UPDATE document_chunks SET folder_id = ?, session_id = NULL WHERE document_id = ?",
                (target_folder_id, document_id),
            )
            conn.execute("UPDATE smart_folders SET updated_at = ? WHERE id = ?", (now, target_folder_id))
            updated = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        return self._doc_row(updated)

    def attach_documents_to_session(self, document_ids: list[str], session_id: str) -> int:
        """Binds unattached ad-hoc documents (folder_id IS NULL AND session_id IS NULL) and their chunks to a session."""
        if not document_ids or not session_id:
            return 0
        placeholders = ",".join("?" for _ in document_ids)
        with self.db.transaction() as conn:
            cur = conn.execute(
                f"""
                UPDATE documents
                SET session_id = ?
                WHERE id IN ({placeholders}) AND folder_id IS NULL AND session_id IS NULL
                """,
                [session_id, *document_ids],
            )
            conn.execute(
                f"""
                UPDATE document_chunks
                SET session_id = ?
                WHERE document_id IN ({placeholders}) AND folder_id IS NULL AND session_id IS NULL
                """,
                [session_id, *document_ids],
            )
        return int(cur.rowcount)

    def delete_document(self, document_id: str) -> dict[str, Any] | None:
        doc = self.get_document(document_id)
        if not doc:
            return None
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        return doc

    def existing_document_ids(self, doc_ids: list[str]) -> set[str]:
        if not doc_ids:
            return set()
        placeholders = ",".join("?" for _ in doc_ids)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"SELECT id FROM documents WHERE id IN ({placeholders})",
                doc_ids,
            ).fetchall()
        return {r["id"] for r in rows}

    # ── Chunks & FTS5 ──────────────────────────────────────────────────────────

    def replace_document_chunks(self, document_id: str, chunks: list[dict[str, Any]]) -> int:
        doc = self.get_document(document_id)
        if not doc:
            raise ValueError(f"Document {document_id} not found")
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM document_chunks WHERE document_id = ?", (document_id,))
            for idx, ch in enumerate(chunks):
                meta = ch.get("metadata")
                meta_json = ch.get("metadata_json") if meta is None else json.dumps(meta, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO document_chunks (
                        document_id, folder_id, session_id, chunk_index, content,
                        content_stemmed, locator, embedding_blob, embedding_model, embedding_dim, metadata_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        document_id,
                        doc["folder_id"],
                        doc["session_id"],
                        ch.get("chunk_index", idx),
                        ch["content"],
                        ch.get("content_stemmed", ""),
                        ch.get("locator", ""),
                        ch.get("embedding_blob"),
                        ch.get("embedding_model"),
                        ch.get("embedding_dim"),
                        meta_json or "{}",
                    ),
                )
        return len(chunks)

    def update_chunk_embeddings(
        self,
        updates: list[tuple[int, bytes, str, int]],
    ) -> None:
        if not updates:
            return
        with self.db.transaction() as conn:
            conn.executemany(
                """
                UPDATE document_chunks
                SET embedding_blob = ?, embedding_model = ?, embedding_dim = ?
                WHERE id = ?
                """,
                [(blob, model, dim, cid) for (cid, blob, model, dim) in updates],
            )

    @staticmethod
    def _chunk_row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "document_id": row["document_id"],
            "document_title": row["document_title"] if "document_title" in row.keys() else "",
            "source_type": row["source_type"] if "source_type" in row.keys() else "file",
            "source_url": row["source_url"] if "source_url" in row.keys() else None,
            "folder_id": row["folder_id"],
            "session_id": row["session_id"],
            "chunk_index": row["chunk_index"],
            "content": row["content"],
            "content_stemmed": row["content_stemmed"],
            "locator": row["locator"],
            "embedding_blob": row["embedding_blob"],
            "embedding_model": row["embedding_model"],
            "embedding_dim": row["embedding_dim"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
        }

    def list_chunks(
        self,
        *,
        document_id: str | None = None,
        folder_ids: list[str] | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if document_id is not None:
            clauses.append("c.document_id = ?")
            params.append(document_id)
        scope_clauses: list[str] = []
        if folder_ids:
            ph = ",".join("?" for _ in folder_ids)
            scope_clauses.append(f"c.folder_id IN ({ph})")
            params.extend(folder_ids)
        if session_id is not None:
            scope_clauses.append("c.session_id = ?")
            params.append(session_id)
        if scope_clauses:
            clauses.append(f"({' OR '.join(scope_clauses)})")
        elif document_id is None:
            return []

        where = f"WHERE {' AND '.join(clauses)}"
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT c.*, d.title AS document_title, d.source_type, d.source_url
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                {where}
                ORDER BY c.document_id, c.chunk_index
                """,
                params,
            ).fetchall()
        return [self._chunk_row(r) for r in rows]

    def list_all_chunks_for_reindex(self) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT c.*, d.title AS document_title, d.source_type, d.source_url
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                ORDER BY c.id
                """
            ).fetchall()
        return [self._chunk_row(r) for r in rows]

    def search_fts(
        self,
        query_raw: str,
        query_stemmed: str,
        *,
        folder_ids: list[str] | None = None,
        session_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        raw_toks = _escape_fts_tokens(query_raw)
        stem_toks = _escape_fts_tokens(query_stemmed)
        parts: list[str] = []
        if raw_toks:
            parts.append(" OR ".join(f"content:{t}" for t in raw_toks[:12]))
        if stem_toks:
            parts.append(" OR ".join(f"content_stemmed:{t}" for t in stem_toks[:12]))
        if not parts:
            return []
        fts_expr = " OR ".join(f"({p})" for p in parts)

        scope_clauses: list[str] = []
        params: list[Any] = [fts_expr]
        if folder_ids:
            ph = ",".join("?" for _ in folder_ids)
            scope_clauses.append(f"c.folder_id IN ({ph})")
            params.extend(folder_ids)
        if session_id is not None:
            scope_clauses.append("c.session_id = ?")
            params.append(session_id)
        if not scope_clauses:
            return []

        params.append(limit)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT c.*, d.title AS document_title, d.source_type, d.source_url,
                       bm25(chunks_fts) AS fts_rank
                FROM chunks_fts
                JOIN document_chunks c ON c.id = chunks_fts.rowid
                JOIN documents d ON d.id = c.document_id
                WHERE chunks_fts MATCH ?
                  AND ({' OR '.join(scope_clauses)})
                ORDER BY fts_rank ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            item = self._chunk_row(r)
            item["fts_rank"] = float(r["fts_rank"])
            results.append(item)
        return results

    def count_mismatched_embeddings(
        self,
        expected_model: str,
        expected_dim: int | None = None,
        *,
        folder_ids: list[str] | None = None,
        session_id: str | None = None,
    ) -> int:
        scope_clauses: list[str] = []
        params: list[Any] = []
        if folder_ids:
            ph = ",".join("?" for _ in folder_ids)
            scope_clauses.append(f"folder_id IN ({ph})")
            params.extend(folder_ids)
        if session_id is not None:
            scope_clauses.append("session_id = ?")
            params.append(session_id)

        mismatch_clause = "(embedding_blob IS NULL OR embedding_model IS NULL OR embedding_model != ?"
        params.append(expected_model)
        if expected_dim is not None:
            mismatch_clause += " OR embedding_dim IS NULL OR embedding_dim != ?"
            params.append(expected_dim)
        mismatch_clause += ")"

        where = mismatch_clause
        if scope_clauses:
            where = f"({' OR '.join(scope_clauses)}) AND {mismatch_clause}"
        with self.db.transaction() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM document_chunks WHERE {where}",
                params,
            ).fetchone()
        return int(row["cnt"]) if row else 0

    # ── Sessions & Messages ────────────────────────────────────────────────────

    @staticmethod
    def _session_row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "mode": row["mode"],
            "title": row["title"],
            "folder_ids": json.loads(row["folder_ids_json"] or "[]"),
            "model_name": row["model_name"],
            "web_search_enabled": bool(row["web_search_enabled"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_session(
        self,
        *,
        mode: str,
        title: str,
        folder_ids: list[str] | None = None,
        model_name: str = "",
        web_search_enabled: bool = True,
    ) -> dict[str, Any]:
        session_id = str(uuid.uuid4())
        now = utcnow_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sessions (id, mode, title, folder_ids_json, model_name, web_search_enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    mode,
                    title,
                    json.dumps(folder_ids or [], ensure_ascii=False),
                    model_name,
                    1 if web_search_enabled else 0,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return self._session_row(row)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return self._session_row(row) if row else None

    def list_sessions(
        self,
        *,
        mode: str | None = None,
        folder_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if mode:
            clauses.append("mode = ?")
            params.append(mode)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"SELECT * FROM sessions {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        sessions = [self._session_row(r) for r in rows]
        if folder_id:
            sessions = [s for s in sessions if folder_id in s["folder_ids"]]
        return sessions

    def update_session_title(self, session_id: str, title: str) -> dict[str, Any] | None:
        now = utcnow_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (title, now, session_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return self._session_row(row)

    def delete_session(self, session_id: str) -> bool:
        with self.db.transaction() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return cur.rowcount > 0

    @staticmethod
    def _message_row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "role": row["role"],
            "content_markdown": row["content_markdown"],
            "request_payload": json.loads(row["request_payload_json"] or "{}"),
            "structured_result": json.loads(row["structured_result_json"]) if row["structured_result_json"] else None,
            "citations": json.loads(row["citations_json"] or "[]"),
            "verification": json.loads(row["verification_json"]) if row["verification_json"] else None,
            "web_queries": json.loads(row["web_queries_json"] or "[]"),
            "model_name": row["model_name"],
            "created_at": row["created_at"],
        }

    def add_message(
        self,
        session_id: str,
        *,
        role: str,
        content_markdown: str,
        request_payload: dict[str, Any] | None = None,
        structured_result: dict[str, Any] | None = None,
        citations: list[dict[str, Any]] | None = None,
        verification: dict[str, Any] | None = None,
        web_queries: list[str] | None = None,
        model_name: str = "",
    ) -> dict[str, Any]:
        msg_id = str(uuid.uuid4())
        now = utcnow_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO messages (
                    id, session_id, role, content_markdown, request_payload_json,
                    structured_result_json, citations_json, verification_json, web_queries_json, model_name, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    session_id,
                    role,
                    content_markdown,
                    json.dumps(request_payload or {}, ensure_ascii=False),
                    json.dumps(structured_result, ensure_ascii=False) if structured_result is not None else None,
                    json.dumps(citations or [], ensure_ascii=False),
                    json.dumps(verification, ensure_ascii=False) if verification is not None else None,
                    json.dumps(web_queries or [], ensure_ascii=False),
                    model_name,
                    now,
                ),
            )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        return self._message_row(row)

    def list_messages(self, session_id: str, annotate_deleted_sources: bool = False) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
                (session_id,),
            ).fetchall()
        messages = [self._message_row(r) for r in rows]
        if annotate_deleted_sources and messages:
            referenced_ids: list[str] = []
            for m in messages:
                for c in m["citations"]:
                    did = c.get("document_id")
                    if did:
                        referenced_ids.append(did)
            existing = self.existing_document_ids(list(set(referenced_ids)))
            for m in messages:
                for c in m["citations"]:
                    did = c.get("document_id")
                    if did and did not in existing:
                        c["source_deleted"] = True
        return messages

    # ── Share Links ────────────────────────────────────────────────────────────

    @staticmethod
    def _share_row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "folder_id": row["folder_id"],
            "token_hash": row["token_hash"],
            "access_level": row["access_level"],
            "allow_file_download": bool(row["allow_file_download"]),
            "expires_at": row["expires_at"],
            "revoked_at": row["revoked_at"],
            "created_at": row["created_at"],
        }

    def create_share_link(
        self,
        folder_id: str,
        *,
        token_hash: str,
        access_level: str = "read",
        allow_file_download: bool = False,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        link_id = str(uuid.uuid4())
        now = utcnow_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO share_links (id, folder_id, token_hash, access_level, allow_file_download, expires_at, revoked_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (link_id, folder_id, token_hash, access_level, 1 if allow_file_download else 0, expires_at, now),
            )
            row = conn.execute("SELECT * FROM share_links WHERE id = ?", (link_id,)).fetchone()
        return self._share_row(row)

    def get_share_link_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM share_links WHERE token_hash = ?", (token_hash,)).fetchone()
        return self._share_row(row) if row else None

    def get_active_share_link_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        link = self.get_share_link_by_hash(token_hash)
        if not link or link["revoked_at"] is not None:
            return None
        if link["expires_at"]:
            try:
                exp = datetime.fromisoformat(link["expires_at"])
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if exp <= datetime.now(timezone.utc):
                    return None
            except ValueError:
                return None
        return link

    def list_share_links(self, folder_id: str) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM share_links WHERE folder_id = ? ORDER BY created_at DESC",
                (folder_id,),
            ).fetchall()
        return [self._share_row(r) for r in rows]

    def revoke_share_link(self, link_id: str) -> bool:
        now = utcnow_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE share_links SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (now, link_id),
            )
        return cur.rowcount > 0

    # ── Settings ───────────────────────────────────────────────────────────────

    def get_settings(self) -> dict[str, Any]:
        defaults = self.config.default_settings_dict()
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
        for r in rows:
            defaults[r["key"]] = json.loads(r["value_json"])
        return defaults

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = set(self.config.default_settings_dict().keys())
        with self.db.transaction() as conn:
            for k, v in patch.items():
                if k not in allowed:
                    continue
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value_json) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                    """,
                    (k, json.dumps(v, ensure_ascii=False)),
                )
        return self.get_settings()
