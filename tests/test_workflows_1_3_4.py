import json
import socket

import httpx
import pytest

from ollama_lawyer.config import AppConfig
from ollama_lawyer.db.connection import Database
from ollama_lawyer.db.repositories import Repository
from ollama_lawyer.ingestion.chunker import stem_russian_text
from ollama_lawyer.rag.retrieval import HybridRetriever
from ollama_lawyer.services.ollama_client import OllamaClient
from ollama_lawyer.services.scheduler import MLResourceScheduler
from ollama_lawyer.services.web_search import WebLegalSearcher
from ollama_lawyer.workflows.ad_compliance import run_ad_compliance
from ollama_lawyer.workflows.base import WorkflowRunner
from ollama_lawyer.workflows.case_law import run_case_law
from ollama_lawyer.workflows.legal_position import run_legal_position


def _make_mock_ollama(responses: list[str]):
    """Returns an OllamaClient whose /api/chat streams responses in order and /api/embed returns 404 (FTS5 fallback)."""
    idx = [0]
    seen_messages: list[list[dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(404, json={"error": "not installed"})
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"done": True})
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            seen_messages.append(body.get("messages", []))
            text = responses[min(idx[0], len(responses) - 1)]
            idx[0] += 1
            if body.get("stream", True):
                lines = [
                    json.dumps({"message": {"content": text[: len(text) // 2]}, "done": False}),
                    json.dumps({"message": {"content": text[len(text) // 2 :]}, "done": False}),
                    json.dumps({"message": {"content": ""}, "done": True}),
                ]
                return httpx.Response(200, content=("\n".join(lines) + "\n").encode("utf-8"))
            return httpx.Response(200, json={"message": {"role": "assistant", "content": text}})
        return httpx.Response(404)

    return OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler)), seen_messages


@pytest.mark.asyncio
async def test_legal_position_streams_and_handles_broken_small_model_json(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    folder = repo.create_folder("Спор по поставке")
    doc = repo.create_document(folder_id=folder["id"], session_id=None, title="dogovor.docx", source_type="file", status="ready")
    chunk_txt = "Пункт 5.1: При просрочке оплаты Покупатель уплачивает проценты по ст. 395 ГК РФ."
    repo.replace_document_chunks(
        doc["id"],
        [{
            "chunk_index": 0, "content": chunk_txt, "content_stemmed": stem_russian_text(chunk_txt),
            "locator": "п. 5.1", "embedding_blob": None, "embedding_model": None, "embedding_dim": None, "metadata": {}
        }],
    )

    # Small model emits valid [S1], uncited ст. 333 ГК РФ, nonexistent [S99], and malformed ```json block
    model_reply = (
        "## Правовая позиция\n"
        "Покупатель обязан уплатить проценты по ст. 395 ГК РФ [S1].\n"
        "Дополнительно можно сослаться на ст. 333 ГК РФ и [S99].\n"
        "```json\n{\"risks\": [broken json\n```"
    )
    ollama, _ = _make_mock_ollama([model_reply])
    searcher = WebLegalSearcher(ddg_fn=lambda q, n: [])
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), searcher, MLResourceScheduler(), cfg)

    events = []
    async for ev in run_legal_position(
        runner,
        prompt="Собери правовую позицию по просрочке оплаты",
        folder_ids=[folder["id"]],
        web_search_enabled=False,
    ):
        events.append(ev)

    ev_names = [e.event for e in events]
    assert "status" in ev_names
    assert "token" in ev_names
    assert "verification" in ev_names
    assert "done" in ev_names
    assert "error" not in ev_names

    done_ev = [e for e in events if e.event == "done"][-1]
    session_id = done_ev.data["session_id"]
    msgs = repo.list_messages(session_id)
    assistant_msg = [m for m in msgs if m["role"] == "assistant"][-1]
    assert assistant_msg["citations"][0]["quote"] == chunk_txt  # verbatim quote
    unv = assistant_msg["verification"]["unverified_claims"]
    assert any("333" in u["label"] for u in unv)
    assert any("S99" in u["label"] for u in unv)


@pytest.mark.asyncio
async def test_case_law_workflow_applies_filters_and_emits_case_cards(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    seen_queries: list[str] = []

    def fake_ddg(q: str, n: int):
        seen_queries.append(q)
        return [
            {
                "title": "Постановление АС МО от 15.05.2025 по делу А40-55555/2024",
                "href": "https://sudact.ru/arbitral/doc/55555/",
                "body": "Арбитражный суд взыскал долг по договору поставки и проценты по ст. 395 ГК РФ.",
            }
        ]

    def fake_resolver(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]

    def http_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Captcha")

    model_reply = (
        "### Подборка практики\n"
        "По делу А40-55555/2024 суд взыскал проценты по ст. 395 ГК РФ [S1].\n"
        "```json\n"
        "{\"cases\": [{\"case_number\": \"А40-55555/2024\", \"court\": \"АС МО\", \"date\": \"15.05.2025\", "
        "\"holding\": \"Взысканы проценты по ст. 395 ГК РФ\", \"url\": \"https://sudact.ru/arbitral/doc/55555/\", \"citations\": [\"S1\"]}]}\n"
        "```"
    )
    ollama, _ = _make_mock_ollama([model_reply])

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_handler)) as http_client:
        searcher = WebLegalSearcher(ddg_fn=fake_ddg, http_client=http_client, resolver=fake_resolver)
        runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), searcher, MLResourceScheduler(), cfg)
        events = []
        async for ev in run_case_law(
            runner,
            prompt="Взыскание процентов по договору поставки",
            court_type="arbitrazh",
            year_from=2024,
            web_search_enabled=True,
        ):
            events.append(ev)

    assert any("арбитраж" in q.lower() or "2024" in q for q in seen_queries)
    structured_evs = [e for e in events if e.event == "structured"]
    assert len(structured_evs) == 1
    assert structured_evs[0].data["cases"][0]["case_number"] == "А40-55555/2024"


@pytest.mark.asyncio
async def test_ad_compliance_uses_builtin_38fz_and_offline_does_not_flag_builtin(tmp_path):
    cfg = AppConfig(data_dir=tmp_path, offline_mode=True)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)
    repo.update_settings({"offline_mode": True})

    model_reply = (
        "## Проверка рекламы\n"
        "1. Отсутствует маркировка ERID и пометка «Реклама» — нарушение ст. 18.1 ФЗ-38 [S3].\n"
        "2. Не указана полная стоимость кредита (ПСК) — нарушение ст. 28 ФЗ-38 [S5].\n"
        "### Рекомендуемая редакция\n"
        "Реклама. Банк Тест. ПСК 20%–35%. Оценивайте свои финансовые возможности и риски. erid: <токен ОРД>."
    )
    ollama, _ = _make_mock_ollama([model_reply])
    searcher = WebLegalSearcher(ddg_fn=lambda q, n: [])
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), searcher, MLResourceScheduler(), cfg)

    events = []
    async for ev in run_ad_compliance(
        runner,
        ad_text="Лучший кредит под 0% всем за 1 минуту!",
        channel="internet",
        category="finance",
        web_search_enabled=True,  # Must gracefully skip web search in offline_mode!
    ):
        events.append(ev)

    ver_ev = [e for e in events if e.event == "verification"][-1]
    citations = ver_ev.data["citations"]
    assert any(c["origin"] == "builtin_reference" for c in citations)
    unv = ver_ev.data["unverified_claims"]
    assert not any("18.1" in u["label"] for u in unv)
    assert not any("28" in u["label"] for u in unv)


@pytest.mark.asyncio
async def test_followup_turn_preserves_session_history_and_sources(tmp_path):
    cfg = AppConfig(data_dir=tmp_path)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    repo = Repository(db, cfg)

    ollama, seen_messages = _make_mock_ollama([
        "Первичный анализ позиции по спору.",
        "Подробное пояснение по риску 1 с учётом предыдущего ответа.",
    ])
    searcher = WebLegalSearcher(ddg_fn=lambda q, n: [])
    runner = WorkflowRunner(repo, ollama, HybridRetriever(repo, ollama), searcher, MLResourceScheduler(), cfg)

    first_events = [
        ev async for ev in run_legal_position(runner, prompt="Арендодатель поднял аренду на 50%", web_search_enabled=False)
    ]
    session_id = [e for e in first_events if e.event == "done"][-1].data["session_id"]

    followup_events = [
        ev async for ev in runner.run_followup(session_id, "Объясни риск 1 подробнее", web_search_enabled=False)
    ]
    assert any(e.event == "done" for e in followup_events)
    msgs = repo.list_messages(session_id)
    assert len(msgs) == 4  # user1, assistant1, user2, assistant2
    # Second Ollama call received prior conversation turns
    assert len(seen_messages) == 2
    assert any("Первичный анализ" in m.get("content", "") for m in seen_messages[1])
