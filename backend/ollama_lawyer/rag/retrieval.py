from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.ingestion.chunker import stem_russian_text
from ollama_lawyer.services.ollama_client import OllamaClient


@dataclass
class RetrievedChunk:
    chunk_id: int
    document_id: str
    document_title: str
    locator: str
    content: str
    score: float
    origin: str = "local_doc"
    url: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class RetrievalResult:
    chunks: list[RetrievedChunk] = field(default_factory=list)
    used_vectors: bool = False
    reindex_required: bool = False


class HybridRetriever:
    """Combines SQLite FTS5 (exact + Russian stemmed) with CPU bge-m3 cosine similarity via RRF."""

    def __init__(self, repo: Repository, ollama: OllamaClient) -> None:
        self.repo = repo
        self.ollama = ollama

    @staticmethod
    def _origin_for_chunk(ch: dict[str, Any]) -> str:
        st = ch.get("source_type", "file")
        if st == "web_url":
            return "web_url"
        if st == "video_url":
            return "video_url"
        return "local_doc"

    async def search(
        self,
        query: str,
        *,
        folder_ids: list[str] | None = None,
        session_id: str | None = None,
        top_k: int = 8,
        embedding_model: str = "bge-m3",
    ) -> RetrievalResult:
        if not query.strip() or (not folder_ids and session_id is None):
            return RetrievalResult()

        query_stemmed = stem_russian_text(query)
        fts_hits = self.repo.search_fts(
            query,
            query_stemmed,
            folder_ids=folder_ids,
            session_id=session_id,
            limit=max(top_k * 3, 24),
        )

        # Check all scoped chunks for vector retrieval and mismatch detection
        all_chunks = self.repo.list_chunks(folder_ids=folder_ids, session_id=session_id)
        if not all_chunks:
            return RetrievalResult()

        query_vec: np.ndarray | None = None
        query_dim: int | None = None
        try:
            embs = await self.ollama.embed([query], model=embedding_model)
            if embs and embs[0]:
                v = np.asarray(embs[0], dtype=np.float32)
                norm = float(np.linalg.norm(v))
                if norm > 0:
                    query_vec = v / norm
                    query_dim = int(v.shape[0])
        except Exception:
            query_vec = None

        vector_ranked: list[tuple[int, float]] = []
        used_vectors = False
        reindex_required = False

        if query_vec is not None and query_dim is not None:
            valid_rows: list[dict[str, Any]] = []
            vectors_list: list[np.ndarray] = []
            for ch in all_chunks:
                blob = ch.get("embedding_blob")
                c_model = ch.get("embedding_model")
                c_dim = ch.get("embedding_dim")
                if not blob or c_model != embedding_model or c_dim != query_dim:
                    reindex_required = True
                    continue
                arr = np.frombuffer(blob, dtype=np.float32)
                if arr.shape[0] != query_dim:
                    reindex_required = True
                    continue
                valid_rows.append(ch)
                vectors_list.append(arr)

            if vectors_list:
                mat = np.vstack(vectors_list)
                norms = np.linalg.norm(mat, axis=1, keepdims=True)
                norms = np.where(norms == 0, 1.0, norms)
                mat_norm = mat / norms
                sims = mat_norm @ query_vec
                order = np.argsort(-sims)[: max(top_k * 3, 24)]
                for idx in order:
                    score = float(sims[int(idx)])
                    if score > 0.05:
                        vector_ranked.append((valid_rows[int(idx)]["id"], score))
                used_vectors = True
        else:
            # Check if chunks lack embeddings for active model
            if any(ch.get("embedding_model") != embedding_model for ch in all_chunks):
                reindex_required = True

        # Reciprocal Rank Fusion (RRF, k=60)
        k = 60.0
        chunk_by_id: dict[int, dict[str, Any]] = {ch["id"]: ch for ch in all_chunks}
        rrf_scores: dict[int, float] = {}

        for rank, ch in enumerate(fts_hits, start=1):
            cid = ch["id"]
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (k + rank)

        for rank, (cid, _) in enumerate(vector_ranked, start=1):
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (k + rank)

        # If neither FTS nor vector matched (e.g. generic prompt "разбери договор"), return top chunks in order
        if not rrf_scores:
            selected = all_chunks[:top_k]
            return RetrievalResult(
                chunks=[
                    RetrievedChunk(
                        chunk_id=ch["id"],
                        document_id=ch["document_id"],
                        document_title=ch["document_title"],
                        locator=ch["locator"],
                        content=ch["content"],
                        score=0.0,
                        origin=self._origin_for_chunk(ch),
                        url=ch.get("source_url"),
                        metadata=ch.get("metadata", {}),
                    )
                    for ch in selected
                ],
                used_vectors=used_vectors,
                reindex_required=reindex_required,
            )

        sorted_ids = sorted(rrf_scores.keys(), key=lambda cid: rrf_scores[cid], reverse=True)[:top_k]
        out_chunks: list[RetrievedChunk] = []
        for cid in sorted_ids:
            ch = chunk_by_id.get(cid)
            if not ch:
                continue
            out_chunks.append(
                RetrievedChunk(
                    chunk_id=cid,
                    document_id=ch["document_id"],
                    document_title=ch["document_title"],
                    locator=ch["locator"],
                    content=ch["content"],
                    score=round(rrf_scores[cid], 6),
                    origin=self._origin_for_chunk(ch),
                    url=ch.get("source_url"),
                    metadata=ch.get("metadata", {}),
                )
            )

        return RetrievalResult(
            chunks=out_chunks,
            used_vectors=used_vectors,
            reindex_required=reindex_required,
        )
