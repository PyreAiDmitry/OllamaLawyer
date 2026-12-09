from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, AsyncIterator, Literal

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.rag.retrieval import HybridRetriever, RetrievalResult
from ollama_lawyer.services.citation_verifier import verify_response
from ollama_lawyer.services.legal_references import get_builtin_references
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.scheduler import MLResourceScheduler
from ollama_lawyer.services.security import OfflineBlockedError, sanitize_search_query
from ollama_lawyer.services.web_search import WebLegalSearcher, WebSearchResult
from ollama_lawyer.workflows.prompts import MODE_SYSTEM_PROMPTS, parse_resilient_structured_output


@dataclass
class SSEEvent:
    event: Literal["status", "token", "structured", "verification", "heartbeat", "done", "error"]
    data: dict[str, Any]

    def format_sse(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False)
        return f"event: {self.event}\ndata: {payload}\n\n"


class WorkflowRunner:
    """Shared orchestrator for all 6 legal workflows, SSE heartbeats, Stop cancellation, and follow-ups."""

    def __init__(
        self,
        repo: Repository,
        ollama: OllamaClient,
        retriever: HybridRetriever,
        searcher: WebLegalSearcher,
        scheduler: MLResourceScheduler,
        config: AppConfig,
    ) -> None:
        self.repo = repo
        self.ollama = ollama
        self.retriever = retriever
        self.searcher = searcher
        self.scheduler = scheduler
        self.config = config
        self._cancel_events: dict[str, asyncio.Event] = {}

    def register_cancel(self, session_id: str) -> asyncio.Event:
        ev = asyncio.Event()
        self._cancel_events[session_id] = ev
        return ev

    def cancel_session(self, session_id: str) -> bool:
        ev = self._cancel_events.get(session_id)
        if ev is not None:
            ev.set()
            return True
        return False

    def clear_cancel(self, session_id: str) -> None:
        self._cancel_events.pop(session_id, None)

    def build_source_registry(
        self,
        *,
        rag_result: RetrievalResult | None = None,
        web_results: list[WebSearchResult] | None = None,
        builtin_refs: list[dict[str, Any]] | None = None,
        extra_sources: list[dict[str, Any]] | None = None,
        post_rag_sources: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        registry: list[dict[str, Any]] = []
        idx = 1

        for extra in extra_sources or []:
            registry.append({"id": f"S{idx}", **extra})
            idx += 1

        if rag_result:
            for ch in rag_result.chunks:
                registry.append(
                    {
                        "id": f"S{idx}",
                        "title": ch.document_title,
                        "locator": ch.locator,
                        "quote": ch.content,
                        "origin": ch.origin,
                        "document_id": ch.document_id,
                        "url": ch.url,
                    }
                )
                idx += 1

        for post_src in post_rag_sources or []:
            registry.append({"id": f"S{idx}", **post_src})
            idx += 1

        for wr in web_results or []:
            quote_text = wr.full_text[:1400] if wr.fetched_ok and wr.full_text else wr.snippet
            warning = (
                "Только фрагмент из выдачи — полный текст закрыт порталом"
                if not wr.fetched_ok
                else None
            )
            registry.append(
                {
                    "id": f"S{idx}",
                    "title": wr.title,
                    "locator": f"{wr.domain} ({'полный текст' if wr.fetched_ok else 'фрагмент выдачи'})",
                    "quote": quote_text,
                    "origin": "web_search",
                    "document_id": None,
                    "url": wr.url,
                    "warning": warning,
                }
            )
            idx += 1

        for ref in builtin_refs or []:
            registry.append(
                {
                    "id": f"S{idx}",
                    "title": ref["title"],
                    "locator": ref["locator"],
                    "quote": ref["quote"],
                    "origin": "builtin_reference",
                    "document_id": None,
                    "url": ref.get("url"),
                    "warning": "Справочный чек-лист РФ — проверьте актуальную редакцию",
                }
            )
            idx += 1

        return registry

    @staticmethod
    def format_sources_for_prompt(registry: list[dict[str, Any]], max_chars_per_source: int = 1300) -> str:
        if not registry:
            return "(Внешние и локальные источники не найдены — опирайся на общие знания и явно отмечай это.)"
        parts: list[str] = []
        for src in registry:
            header = f"[{src['id']}] {src['title']} | {src['locator']}"
            if src.get("url"):
                header += f" | {src['url']}"
            body = str(src.get("quote", ""))[:max_chars_per_source]
            parts.append(f"{header}\n{body}")
        return "\n\n---\n\n".join(parts)

    async def stream_llm_with_heartbeats(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        num_ctx: int,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[SSEEvent]:
        """Streams Ollama tokens while emitting periodic SSE heartbeats for slow 26B MoE prompts."""
        queue: asyncio.Queue[SSEEvent | None] = asyncio.Queue()

        async def _producer() -> None:
            try:
                async with self.scheduler.foreground_slot():
                    async for token in self.ollama.chat_stream(
                        model=model,
                        messages=messages,
                        num_ctx=num_ctx,
                        cancel_event=cancel_event,
                    ):
                        await queue.put(SSEEvent(event="token", data={"text": token}))
            except Exception as exc:
                await queue.put(SSEEvent(event="error", data={"message": str(exc)}))
            finally:
                await queue.put(None)

        producer_task = asyncio.create_task(_producer())
        heartbeat_sec = max(1, int(self.config.sse_heartbeat_seconds))
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=float(heartbeat_sec))
                except asyncio.TimeoutError:
                    yield SSEEvent(event="heartbeat", data={"status": "generating"})
                    continue
                if ev is None:
                    break
                yield ev
        finally:
            if not producer_task.done():
                cancel_event.set()
                producer_task.cancel()
                try:
                    await producer_task
                except asyncio.CancelledError:
                    pass

    async def execute_standard_workflow(
        self,
        *,
        mode: str,
        user_prompt: str,
        title: str | None = None,
        folder_ids: list[str] | None = None,
        document_ids: list[str] | None = None,
        session_id: str | None = None,
        model_override: str | None = None,
        web_search_enabled: bool = True,
        prefer_court_domains: bool = False,
        web_query_hints: list[str] | None = None,
        builtin_category: str | None = None,
        extra_context_text: str = "",
        extra_sources: list[dict[str, Any]] | None = None,
        request_payload: dict[str, Any] | None = None,
        persist_history: bool = True,
        structured_postprocess: Any = None,
    ) -> AsyncIterator[SSEEvent]:
        settings = self.repo.get_settings()
        offline_mode = bool(settings.get("offline_mode", False))
        model_name = model_override or str(settings.get("default_model", self.config.default_model))
        embedding_model = str(settings.get("embedding_model", self.config.embedding_model))
        num_ctx = int(settings.get("default_num_ctx", self.config.default_num_ctx))

        if persist_history:
            if session_id and self.repo.get_session(session_id):
                sess = self.repo.get_session(session_id)
                assert sess is not None
                active_folder_ids = folder_ids if folder_ids is not None else sess["folder_ids"]
            else:
                sess = self.repo.create_session(
                    mode=mode,
                    title=(title or user_prompt[:70].strip() or mode),
                    folder_ids=folder_ids or [],
                    model_name=model_name,
                    web_search_enabled=web_search_enabled and not offline_mode,
                )
                session_id = sess["id"]
                active_folder_ids = sess["folder_ids"]
            if document_ids:
                self.repo.attach_documents_to_session(document_ids, session_id)
            self.repo.add_message(
                session_id,
                role="user",
                content_markdown=user_prompt,
                request_payload=request_payload or {},
                model_name=model_name,
            )
        else:
            session_id = session_id or "ephemeral"
            active_folder_ids = folder_ids or []

        cancel_event = self.register_cancel(session_id)
        try:
            # Step 1: Local RAG retrieval
            rag_result = RetrievalResult()
            if active_folder_ids or (persist_history and session_id):
                yield SSEEvent(
                    event="status",
                    data={
                        "stage": "rag",
                        "message": "Ищу в документах и умных папках…",
                        "session_id": session_id,
                    },
                )
                rag_result = await self.retriever.search(
                    user_prompt,
                    folder_ids=active_folder_ids or None,
                    session_id=session_id if persist_history else None,
                    top_k=8,
                    embedding_model=embedding_model,
                )

            # Build post-RAG supplementary sources: explicitly attached docs not yet in RAG + Smart Folder notes
            effective_extra_sources: list[dict[str, Any]] = list(extra_sources or [])
            post_rag_sources: list[dict[str, Any]] = []
            seen_extra_keys = {
                (s.get("document_id"), s.get("title"), s.get("locator"))
                for s in effective_extra_sources
            }

            retrieved_doc_ids = {ch.document_id for ch in rag_result.chunks}
            for did in document_ids or []:
                if did in retrieved_doc_ids:
                    continue
                doc = self.repo.get_document(did)
                if not doc:
                    continue
                for ch in self.repo.list_chunks(document_id=did)[:4]:
                    key = (did, doc["title"], ch["locator"])
                    if key not in seen_extra_keys:
                        seen_extra_keys.add(key)
                        post_rag_sources.append(
                            {
                                "title": doc["title"],
                                "locator": ch["locator"],
                                "quote": ch["content"][:1400],
                                "origin": "local_doc",
                                "document_id": did,
                                "url": doc.get("source_url"),
                            }
                        )

            for fid in active_folder_ids:
                folder = self.repo.get_folder(fid)
                if folder and (folder.get("notes_markdown") or "").strip():
                    note_title = f"Заметки папки «{folder['name']}»"
                    key = (None, note_title, "notes.md")
                    if key not in seen_extra_keys:
                        seen_extra_keys.add(key)
                        post_rag_sources.append(
                            {
                                "title": note_title,
                                "locator": "notes.md",
                                "quote": folder["notes_markdown"].strip()[:1400],
                                "origin": "local_doc",
                                "document_id": None,
                                "url": None,
                            }
                        )

            # Step 2: Optional anonymized RF legal web search
            web_results: list[WebSearchResult] = []
            executed_queries: list[str] = []
            if web_search_enabled and not offline_mode:
                yield SSEEvent(
                    event="status",
                    data={
                        "stage": "web_search",
                        "message": "Ищу актуальные нормы и судебную практику в сети…",
                        "session_id": session_id,
                    },
                )
                raw_queries = web_query_hints or [sanitize_search_query(user_prompt, max_chars=120)]
                try:
                    web_results, executed_queries = await self.searcher.search_legal(
                        raw_queries,
                        offline_mode=offline_mode,
                        prefer_court_domains=prefer_court_domains,
                        max_results=6,
                    )
                except OfflineBlockedError:
                    web_results, executed_queries = [], []

            # Step 3: Built-in RF reference checklists
            builtin_refs = get_builtin_references(mode, category=builtin_category)

            # Step 4: Assemble source registry
            registry = self.build_source_registry(
                rag_result=rag_result,
                web_results=web_results,
                builtin_refs=builtin_refs,
                extra_sources=effective_extra_sources,
                post_rag_sources=post_rag_sources,
            )
            sources_prompt = self.format_sources_for_prompt(registry)

            # Step 5: Build messages (including prior turns for multi-turn follow-up)
            system_prompt = MODE_SYSTEM_PROMPTS.get(mode, MODE_SYSTEM_PROMPTS["smart_folder_qa"])
            messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
            if persist_history:
                prior = self.repo.list_messages(session_id)
                # Exclude the just-added user message at the end; include up to 6 prior turns
                for m in prior[:-1][-6:]:
                    messages.append({"role": m["role"], "content": m["content_markdown"][:2500]})

            user_block = f"ЗАДАЧА ПОЛЬЗОВАТЕЛЯ:\n{user_prompt}\n"
            if extra_context_text:
                user_block += f"\nДОПОЛНИТЕЛЬНЫЙ КОНТЕКСТ:\n{extra_context_text}\n"
            user_block += f"\nДОСТУПНЫЕ ИСТОЧНИКИ (цитируй через [S1], [S2]...):\n{sources_prompt}"
            messages.append({"role": "user", "content": user_block})

            yield SSEEvent(
                event="status",
                data={
                    "stage": "generating",
                    "message": f"Формирую правовой ответ ({model_name})…",
                    "session_id": session_id,
                    "reindex_required": rag_result.reindex_required,
                },
            )

            collected_tokens: list[str] = []
            stream_errored = False
            async for ev in self.stream_llm_with_heartbeats(
                model=model_name,
                messages=messages,
                num_ctx=num_ctx,
                cancel_event=cancel_event,
            ):
                if ev.event == "token":
                    collected_tokens.append(ev.data["text"])
                elif ev.event == "error":
                    stream_errored = True
                yield ev

            if stream_errored:
                return

            raw_output = "".join(collected_tokens)
            clean_md, structured = parse_resilient_structured_output(raw_output)
            if structured_postprocess is not None:
                structured = structured_postprocess(structured, registry)

            if structured is not None:
                yield SSEEvent(event="structured", data=structured)

            yield SSEEvent(event="status", data={"stage": "verifying", "message": "Проверяю цитаты и ссылки на нормы…"})
            report = verify_response(clean_md, registry)

            # Also expose all retrieved sources if the model forgot to emit any [S#] tag
            citations_out = [c.to_dict() for c in report.citations]
            if not citations_out and registry:
                citations_out = [
                    {
                        "id": s["id"],
                        "title": s["title"],
                        "locator": s["locator"],
                        "quote": s["quote"],
                        "origin": s["origin"],
                        "document_id": s.get("document_id"),
                        "url": s.get("url"),
                        "verified": False,
                        "warning": s.get("warning") or "Источник был найден, но модель не проставила ссылку [S#]",
                        "source_deleted": False,
                    }
                    for s in registry
                ]

            verification_dict = {
                "citations": citations_out,
                "unverified_claims": report.unverified_claims,
                "grounded_ratio": report.grounded_ratio,
                "web_queries": executed_queries,
                "reindex_required": rag_result.reindex_required,
            }
            yield SSEEvent(event="verification", data=verification_dict)

            msg_id = None
            if persist_history:
                saved = self.repo.add_message(
                    session_id,
                    role="assistant",
                    content_markdown=clean_md,
                    structured_result=structured,
                    citations=citations_out,
                    verification=verification_dict,
                    web_queries=executed_queries,
                    model_name=model_name,
                )
                msg_id = saved["id"]

            yield SSEEvent(
                event="done",
                data={
                    "session_id": session_id,
                    "message_id": msg_id,
                    "cancelled": cancel_event.is_set(),
                    "model_name": model_name,
                },
            )
        finally:
            self.clear_cancel(session_id)

    async def run_followup(
        self,
        session_id: str,
        user_message: str,
        *,
        model_override: str | None = None,
        web_search_enabled: bool | None = None,
    ) -> AsyncIterator[SSEEvent]:
        sess = self.repo.get_session(session_id)
        if not sess:
            yield SSEEvent(event="error", data={"message": "Сессия не найдена."})
            return
        use_web = sess["web_search_enabled"] if web_search_enabled is None else web_search_enabled
        async for ev in self.execute_standard_workflow(
            mode=sess["mode"],
            user_prompt=user_message,
            folder_ids=sess["folder_ids"],
            session_id=session_id,
            model_override=model_override or sess["model_name"] or None,
            web_search_enabled=use_web,
            prefer_court_domains=(sess["mode"] in ("case_law", "legal_position")),
        ):
            yield ev
