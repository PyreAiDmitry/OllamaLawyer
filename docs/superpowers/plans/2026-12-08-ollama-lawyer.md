# OllamaLawyer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `OllamaLawyer` — an autonomous local legal AI assistant for Windows 11 (32 GB RAM, RTX 2060 Super 8 GB VRAM) powered by Ollama, hybrid SQLite FTS5 + `bge-m3` RAG, multi-format document/media ingestion, anonymized RF legal web search, OOXML `.docx` Track Changes, verifiable inline citations, and LAN-safe Smart Folder sharing.

**Architecture:** Single native Python 3.11+ FastAPI server serving both REST/SSE APIs and a pre-built React + TypeScript + Tailwind SPA (`backend/ollama_lawyer/static/`). All user data, uploads, notes, sessions, FTS5 full-text index, and vector embeddings live locally in `./data/`; heavy ML stages (Ollama GPU LLM, CPU `bge-m3` embeddings, CPU `RapidOCR`, CPU `faster-whisper`) are coordinated by a priority ML scheduler to avoid 8 GB VRAM thrashing.

**Tech Stack:** Python 3.12 (FastAPI, Uvicorn, Pydantic v2, httpx, sqlite3+FTS5, NumPy, snowballstemmer, PyMuPDF, rapidocr-onnxruntime, python-docx, lxml, odfpy, striprtf, openpyxl, xlrd, python-pptx, av/imageio-ffmpeg, faster-whisper, trafilatura, BeautifulSoup4, ddgs, yt-dlp, pytest), Frontend (Vite, React 19, TypeScript, Tailwind CSS v4, Vitest).

**Spec:** [2026-12-08-ollama-lawyer-design.md](file:///home/antigravity/PyreAiDmitry/OllamaLawyer/docs/superpowers/specs/2026-12-08-ollama-lawyer-design.md)

## Global Constraints

- **Target OS & Hardware:** Windows 11 primary target (32 GB RAM, NVIDIA RTX 2060 Super 8 GB VRAM); must also run and pass full automated tests on Linux.
- **Zero-friction Windows 11 install:** End users require only Ollama + Python 3.11+; frontend assets are pre-built into `backend/ollama_lawyer/static/` (no Node.js required at runtime) and media decoding uses Python wheels (`av` / `imageio-ffmpeg`, no manual `ffmpeg` install).
- **Jurisdiction & Language:** Russian Federation law, Russian UI copy and Russian legal outputs by default.
- **Privacy & Security:** Uploaded files, notes, and chat history never leave the PC; outbound web queries are anonymized and sanitized of PII; `offline_mode=true` hard-blocks all outbound HTTP/yt-dlp/Ollama pull calls; when `lan_enabled=true`, non-loopback IPs (ignoring `X-Forwarded-For`) receive HTTP 403 on all owner routes and can access only `/shared/<token>` and `/api/shared/<token>/*` (with web search permanently disabled for guests).
- **VRAM Discipline:** Embeddings (`bge-m3`) always run with `num_gpu: 0` (CPU); Vision switches call `keep_alive: 0` unload before/after; foreground LLM requests pause background ingestion/embedding jobs; Ollama timeout is 300s with 10s SSE keepalive heartbeats and user cancellation (`Stop`).
- **Citation Fidelity:** Right-panel quotes always display verbatim retrieved source chunks (never LLM-paraphrased text); all `[S#]` references and Russian statute/case citations are post-verified and ungrounded items are visibly tagged `Требует проверки`.
- **No CAPTCHA bypass:** Never attempt to bypass CAPTCHAs or anti-bot blocks on court portals; degrade honestly to search snippet + direct URL.

## Review Focus

1. **Small-model broken JSON & hallucinated citations:** 1.5B–8B local models returning malformed JSON, invalid `[S99]`, or uncited `ст. 333 ГК РФ` must fall back cleanly to Markdown parsing without crashing SSE and trigger `Требует проверки` badges (tested in Task 6 & Task 8).
2. **LAN isolation bypass attempt:** Non-loopback client sending `X-Forwarded-For: 127.0.0.1` to `/api/folders` or `/api/settings` while LAN mode is enabled must still receive HTTP 403, while valid `/api/shared/{token}/qa` succeeds strictly offline (tested in Task 2 & Task 10).
3. **Mixed scanned/text PDFs, encrypted PDFs, and Windows-1251 RTF/TXT:** Per-page OCR must fire only on image-only PDF pages; encrypted PDFs must mark `status="error"` with a Russian message without halting the queue; `cp1251` Russian files must decode cleanly without mojibake (tested in Task 4).
4. **Complex `.docx` tables, existing counterparty Track Changes, and subtle contract edits:** Parser must surface incoming revisions; Track Changes exporter must edit inside `w:tbl` cells and report unanchored edits in a fallback summary table; V1/V2 diff must flag subtle numeric, date, `не`, and `вправе`→`обязан` changes as high-risk (tested in Task 4 & Task 7).
5. **Embedding model switch & abrupt Windows crash mid-indexing:** Mismatched `embedding_dim` chunks must skip vector scoring cleanly without NumPy errors (falling back to FTS5 and setting `reindex_required=true`), and startup recovery must re-queue jobs left in `queued`/`processing` (tested in Task 5).

---

## File Structure Overview

- `pyproject.toml` — Python package metadata, pinned runtime & dev dependencies, pytest configuration.
- `backend/ollama_lawyer/config.py` — `AppConfig`, hardware presets (`fast_8gb`, `nexus_legal`, `deep_rusmind_26b`), limits (file/page/video/zip caps).
- `backend/ollama_lawyer/db/connection.py` — SQLite WAL connection manager & schema/FTS5 initialization.
- `backend/ollama_lawyer/db/repositories.py` — CRUD repositories for folders, documents, chunks, sessions, messages, share links, settings.
- `backend/ollama_lawyer/services/security.py` — Loopback middleware, share token hashing, redirect-safe SSRF validator, PII query sanitizer, Zip-Slip guard.
- `backend/ollama_lawyer/services/scheduler.py` — Priority ML resource scheduler (`foreground_slot` pauses `background_slot`).
- `backend/ollama_lawyer/services/ollama_client.py` — Async Ollama HTTP client (tags, pull stream, chat stream w/ cancel, CPU embed, Vision swap).
- `backend/ollama_lawyer/ingestion/parsers_text.py` — PDF, DOCX, DOC/PPT, ODT, RTF, MD/TXT/CSV parsers.
- `backend/ollama_lawyer/ingestion/parsers_office.py` — XLSX, XLS, PPTX parsers.
- `backend/ollama_lawyer/ingestion/parsers_media.py` — Image OCR, Audio/Video Whisper + keyframes, HTML (article vs full ad), Video URL (`yt-dlp`).
- `backend/ollama_lawyer/ingestion/chunker.py` — Legal structure-aware chunker + Russian Snowball stemmer.
- `backend/ollama_lawyer/ingestion/worker.py` — Background ingestion & embedding queue with startup crash recovery.
- `backend/ollama_lawyer/rag/retrieval.py` — Hybrid FTS5 + `bge-m3` RRF retrieval with strict folder/session isolation and dimension-mismatch fallback.
- `backend/ollama_lawyer/services/web_search.py` — Two-stage RF legal web search (`ddgs` / SearXNG), offline guard, CAPTCHA-safe degradation, audit log.
- `backend/ollama_lawyer/services/legal_references.py` — Curated built-in RF checklists (`origin="builtin_reference"`).
- `backend/ollama_lawyer/services/citation_verifier.py` — Verbatim quote attachment, `[S#]` & Russian statute/case verification.
- `backend/ollama_lawyer/services/docx_tools.py` — OOXML Track Changes (`w:del`/`w:ins` + `word/comments.xml`), template filling, report export.
- `backend/ollama_lawyer/services/diff_engine.py` — Deterministic cross-format V1 vs V2 diff + hidden-change heuristics.
- `backend/ollama_lawyer/workflows/{base,prompts,legal_position,document_ops,case_law,ad_compliance,case_analysis,smart_folder_qa}.py` — All 6 legal workflows, SSE streaming, `.olawpkg.zip` package export/import.
- `backend/ollama_lawyer/api/{folders,workflows,sessions,settings_models,shared}.py` & `main.py` — FastAPI routes, lifespan, static SPA serving.
- `frontend/` — Vite + React 19 + TypeScript + Tailwind v4 SPA built into `backend/ollama_lawyer/static/`.
- `scripts/{install.bat,start.bat,start.sh,build_frontend.sh}` & `README.md` — Launchers and Russian documentation.

---

### Task 1: Project Scaffold, Configuration & SQLite/FTS5 Database Layer

**Files:**
- Create: `pyproject.toml`
- Create: `backend/ollama_lawyer/__init__.py`
- Create: `backend/ollama_lawyer/config.py`
- Create: `backend/ollama_lawyer/db/__init__.py`
- Create: `backend/ollama_lawyer/db/connection.py`
- Create: `backend/ollama_lawyer/db/repositories.py`
- Test: `tests/test_db_and_config.py`

**Interfaces:**
- Consumes: Python stdlib (`sqlite3`, `pathlib`, `json`, `uuid`, `datetime`), `pydantic>=2.9`.
- Produces:
  - `AppConfig` & `MODEL_PRESETS` (`fast_8gb`, `nexus_legal`, `deep_rusmind_26b`) in `config.py`.
  - `Database(db_path: Path)` with `init_schema()`, `connect()`, `check_wal_mode() -> bool` in `db/connection.py`.
  - `Repository(db: Database)` with typed methods:
    - Folders: `create_folder`, `get_folder`, `list_folders`, `update_folder` (incl. `notes_markdown`), `delete_folder`.
    - Documents: `create_document(folder_id: str | None, session_id: str | None, ...)`, `get_document`, `list_documents(folder_id=..., session_id=...)`, `update_document_status`, `move_document_to_folder`, `delete_document`.
    - Chunks: `replace_document_chunks(document_id, chunks)`, `list_chunks(folder_ids=..., session_id=...)`, `search_fts(query_raw, query_stemmed, folder_ids=..., session_id=..., limit=20)`, `count_mismatched_embeddings(expected_model, expected_dim) -> int`.
    - Sessions & Messages: `create_session`, `get_session`, `list_sessions(mode=..., folder_id=...)`, `update_session_title`, `delete_session`, `add_message`, `list_messages(session_id)`.
    - Share links: `create_share_link`, `get_share_link_by_hash`, `list_share_links(folder_id)`, `revoke_share_link`.
    - Settings: `get_settings() -> dict`, `update_settings(patch: dict) -> dict`.

- [ ] **Step 1: Create `pyproject.toml` and install Python test/runtime environment**

Create `pyproject.toml` declaring Python `>=3.11`, package path `backend`, runtime dependencies (`fastapi`, `uvicorn[standard]`, `pydantic`, `httpx`, `numpy`, `snowballstemmer`, `pymupdf`, `rapidocr-onnxruntime`, `python-docx`, `lxml`, `odfpy`, `striprtf`, `openpyxl`, `xlrd`, `python-pptx`, `pillow`, `imageio-ffmpeg`, `av`, `faster-whisper`, `trafilatura`, `beautifulsoup4`, `ddgs`, `yt-dlp`, `python-multipart`, `chardet`), and dev dependencies (`pytest`, `pytest-asyncio`). Install in a local `.venv` via `uv` or `pip`.

- [ ] **Step 2: Write the failing test in `tests/test_db_and_config.py`**

```python
def test_config_presets_match_spec():
    cfg = AppConfig()
    assert cfg.default_num_ctx == 8192
    assert cfg.ollama_timeout_seconds == 300
    assert cfg.embedding_model == "bge-m3"
    assert "fast_8gb" in MODEL_PRESETS
    assert MODEL_PRESETS["deep_rusmind_26b"]["model"] == "hf.co/DICPlay/RusMind-Znanie"
    assert MODEL_PRESETS["nexus_legal"]["model"] == "fableforge-ai/nexus-legal:q4_k_m"

def test_db_schema_wal_fts5_and_nullable_attachments(tmp_path):
    db = Database(tmp_path / "app.db")
    db.init_schema()
    assert db.check_wal_mode() is True
    repo = Repository(db)
    folder = repo.create_folder("Дело №1", "Описание", ["договор"], notes_markdown="# Заметки")
    session = repo.create_session(mode="legal_position", title="Спор", folder_ids=[folder["id"]])
    # Ad-hoc session document with folder_id=None
    adhoc = repo.create_document(folder_id=None, session_id=session["id"], title="иск.pdf", source_type="file")
    assert adhoc["folder_id"] is None and adhoc["session_id"] == session["id"]
    repo.replace_document_chunks(adhoc["id"], [{
        "chunk_index": 0, "content": "ст. 395 ГК РФ дело А40-12345/2024",
        "content_stemmed": "ст 395 гк рф дел а40-12345/2024", "locator": "стр. 1",
        "embedding_blob": None, "embedding_model": None, "embedding_dim": None, "metadata_json": "{}"
    }])
    hits = repo.search_fts("А40-12345/2024", "а40-12345/2024", session_id=session["id"])
    assert len(hits) == 1 and hits[0]["locator"] == "стр. 1"

def test_deleting_folder_cleans_docs_and_shares_but_preserves_session_citation_snapshots(tmp_path):
    db = Database(tmp_path / "app.db")
    db.init_schema()
    repo = Repository(db)
    folder = repo.create_folder("Папка", "")
    doc = repo.create_document(folder_id=folder["id"], session_id=None, title="dogovor.docx", source_type="file")
    link = repo.create_share_link(folder["id"], token_hash="abc123", access_level="read", allow_file_download=False)
    session = repo.create_session(mode="smart_folder_qa", title="Q", folder_ids=[folder["id"]])
    repo.add_message(session["id"], role="assistant", content_markdown="Ответ [S1]", citations=[{"id": "S1", "document_id": doc["id"], "quote": "Цитата"}])
    repo.delete_folder(folder["id"])
    assert repo.get_folder(folder["id"]) is None
    assert repo.get_document(doc["id"]) is None
    assert repo.get_share_link_by_hash("abc123") is None
    msgs = repo.list_messages(session["id"])
    assert len(msgs) == 1 and msgs[0]["citations"][0]["quote"] == "Цитата"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_db_and_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ollama_lawyer'`

- [ ] **Step 4: Implement `config.py`, `db/connection.py`, and `db/repositories.py`**

Implement `AppConfig` (with spec defaults: `data_dir`, `default_num_ctx=8192`, `ollama_timeout_seconds=300`, `sse_heartbeat_seconds=10`, `max_upload_mb=150`, `max_web_bytes=5_000_000`, `max_video_duration_seconds=3600`, `max_video_keyframes=8`, `max_zip_uncompressed_mb=500`, `max_zip_files=500`, `default_model="qwen2.5:7b"`, `embedding_model="bge-m3"`, `vision_model="gemma3:4b"`, `whisper_model="small"`, `whisper_device="cpu"`, `lan_enabled=False`, `offline_mode=False`), `Database` with SQLite WAL + foreign keys + all 8 tables from spec Section 6 + synchronized `chunks_fts` FTS5 table, and `Repository` with atomic transactions and cascade deletes that leave `messages.citations_json` intact.

- [ ] **Step 5: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_db_and_config.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml backend/ollama_lawyer/__init__.py backend/ollama_lawyer/config.py backend/ollama_lawyer/db/ tests/test_db_and_config.py
git commit -m "feat: add project scaffold, hardware presets, and SQLite/FTS5 repository"
```

---

### Task 2: Security, Privacy & ML Resource Scheduler

**Files:**
- Create: `backend/ollama_lawyer/services/__init__.py`
- Create: `backend/ollama_lawyer/services/security.py`
- Create: `backend/ollama_lawyer/services/scheduler.py`
- Test: `tests/test_security_and_scheduler.py`

**Interfaces:**
- Consumes: `fastapi` (`Request`, `Response`), `starlette.middleware.base`, `ipaddress`, `socket`, `hashlib`, `secrets`, `zipfile`, `asyncio`.
- Produces:
  - `LoopbackGuardMiddleware` in `services/security.py`: allows non-loopback `request.client.host` (strictly ignoring `X-Forwarded-For`) ONLY on `/shared/{path}`, `/api/shared/{path}`, `/assets/{path}`, `/favicon.ico`; returns HTTP 403 JSON on all other routes.
  - `generate_share_token() -> tuple[str, str]` (`raw_token`, `sha256_hex`) and `hash_share_token(raw: str) -> str`.
  - `validate_public_url(url: str, resolver=socket.getaddrinfo) -> str`: rejects non-http/https schemes and any resolved private/loopback/link-local/reserved IP (IPv4 & IPv6); helper `safe_http_get(client, url, max_bytes, max_redirects=5)` validating every redirect hop.
  - `sanitize_search_query(query: str) -> str`: strips INN (10/12 digits), OGRN (13/15 digits), SNILS, Russian phone numbers, emails, card/passport numbers, and truncates to max 160 chars.
  - `validate_zip_members(zf: zipfile.ZipFile, max_files: int, max_uncompressed_bytes: int) -> None`: rejects Zip-Slip (`..`, absolute paths, drive letters) and zip bombs.
  - `discover_lan_ipv4_addresses() -> list[str]`: returns non-loopback private LAN IPv4 addresses sorted with Wi-Fi/Ethernet preferred over virtual adapters.
  - `MLResourceScheduler` in `services/scheduler.py`: async context managers `foreground_slot()` (sets active foreground flag, acquires ML mutex with priority) and `background_slot()` (yields/waits whenever foreground requests are active or waiting, ensuring zero concurrent heavy ML work).

- [ ] **Step 1: Write the failing tests in `tests/test_security_and_scheduler.py`**

Include Review Focus #2 test:
```python
def test_loopback_guard_blocks_lan_even_with_spoofed_x_forwarded_for():
    app = FastAPI()
    app.add_middleware(LoopbackGuardMiddleware)
    @app.get("/api/folders")
    def folders(): return {"ok": True}
    @app.get("/api/shared/tok/info")
    def shared(): return {"shared": True}
    # Simulate non-loopback client.host="192.168.1.50" with spoofed header
    # Assert GET /api/folders with X-Forwarded-For: 127.0.0.1 -> 403
    # Assert GET /api/shared/tok/info from 192.168.1.50 -> 200
    # Assert GET /api/folders from 127.0.0.1 -> 200

def test_ssrf_blocks_private_ips_and_redirect_to_loopback():
    # Assert validate_public_url("http://127.0.0.1:11434") raises SSRFError
    # Assert validate_public_url("http://169.254.169.254/latest") raises SSRFError
    # Assert validate_public_url("file:///etc/passwd") raises SSRFError
    # Assert redirect from public IP -> 127.0.0.1 raises SSRFError

def test_sanitize_search_query_strips_russian_pii():
    cleaned = sanitize_search_query("ООО Ромашка ИНН 7707083893 ОГРН 1027700132195 +7 (999) 123-45-67 ivan@mail.ru неустойка ст 333 ГК РФ")
    assert "7707083893" not in cleaned
    assert "1027700132195" not in cleaned
    assert "999" not in cleaned and "ivan@mail.ru" not in cleaned
    assert "333 ГК РФ" in cleaned

def test_zip_slip_and_bomb_rejected(tmp_path):
    # Create zip with "../evil.txt" -> assert raises UnsafeArchiveError

@pytest.mark.asyncio
async def test_scheduler_pauses_background_when_foreground_requests():
    # Foreground request preempts waiting background job and blocks concurrent overlap
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_security_and_scheduler.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `services/security.py` and `services/scheduler.py`**

Implement all interfaces cleanly with custom exceptions (`SSRFError`, `UnsafeArchiveError`, `OfflineBlockedError`).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_security_and_scheduler.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/services/ tests/test_security_and_scheduler.py
git commit -m "feat: add LAN loopback guard, SSRF/PII/zip security, and ML priority scheduler"
```

---

### Task 3: Ollama Client & Hardware-Aware Model Management

**Files:**
- Create: `backend/ollama_lawyer/services/ollama_client.py`
- Test: `tests/test_ollama_client.py`

**Interfaces:**
- Consumes: `httpx.AsyncClient`, `AppConfig`, `OfflineBlockedError`.
- Produces:
  - `OllamaClient(base_url: str, timeout_seconds: int = 300, transport=None)`:
    - `health() -> dict` (`{"reachable": bool, "version": str | None, "error": str | None}`)
    - `list_models() -> list[dict]` (calls `GET /api/tags`)
    - `pull_model(model: str, offline_mode: bool = False) -> AsyncIterator[dict]` (hard-blocks with `OfflineBlockedError` when `offline_mode=True`; streams `POST /api/pull` NDJSON progress)
    - `unload_model(model: str) -> None` (calls `POST /api/generate` with `keep_alive: 0`, `prompt: ""`)
    - `embed(texts: list[str], model: str = "bge-m3") -> list[list[float]]` (calls `POST /api/embed` with `options: {"num_gpu": 0}` to keep 8 GB VRAM free)
    - `chat_stream(model: str, messages: list[dict], num_ctx: int = 8192, temperature: float = 0.2, cancel_event: asyncio.Event | None = None) -> AsyncIterator[str]`
    - `chat_complete(...) -> str`
    - `analyze_images(vision_model: str, prompt: str, image_bytes_list: list[bytes], active_chat_model: str | None = None) -> str`: unloads `active_chat_model` via `keep_alive: 0`, runs multimodal `/api/chat` with base64 images, and unloads `vision_model` via `keep_alive: 0` in `finally`.

- [ ] **Step 1: Write the failing test in `tests/test_ollama_client.py`**

```python
@pytest.mark.asyncio
async def test_embed_forces_cpu_num_gpu_zero():
    # Mock httpx.MockTransport inspecting JSON body of POST /api/embed
    # Assert payload["options"]["num_gpu"] == 0 and returns float vectors

@pytest.mark.asyncio
async def test_vision_swap_unloads_chat_before_and_vision_after():
    # Track sequence of POST calls to /api/generate (keep_alive=0) and /api/chat
    # Assert unload(chat_model) -> chat(vision_model, images=...) -> unload(vision_model)

@pytest.mark.asyncio
async def test_pull_blocked_in_offline_mode():
    # Assert OfflineBlockedError raised before any HTTP call

@pytest.mark.asyncio
async def test_chat_stream_respects_cancel_event():
    # Stream 5 chunks, set cancel_event after 2nd chunk -> assert stream terminates cleanly
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_ollama_client.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `services/ollama_client.py`**

Implement async `OllamaClient` with proper `httpx.Timeout(connect=10.0, read=timeout_seconds, write=30.0, pool=10.0)` and graceful error messages in Russian when Ollama is not running (`http://localhost:11434` unreachable).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_ollama_client.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/services/ollama_client.py tests/test_ollama_client.py
git commit -m "feat: add async Ollama client with CPU embeddings and VRAM-safe vision swap"
```

---

### Task 4: Multi-Format Document, Office & Media Parsers + Legal Chunker

**Files:**
- Create: `backend/ollama_lawyer/ingestion/__init__.py`
- Create: `backend/ollama_lawyer/ingestion/parsers_text.py`
- Create: `backend/ollama_lawyer/ingestion/parsers_office.py`
- Create: `backend/ollama_lawyer/ingestion/parsers_media.py`
- Create: `backend/ollama_lawyer/ingestion/chunker.py`
- Test: `tests/test_ingestion_parsers.py`

**Interfaces:**
- Consumes: `services/security.py` (`validate_public_url`, `safe_http_get`), `services/ollama_client.py` (optional Vision), `AppConfig`.
- Produces:
  - `ParsedSegment(text: str, locator: str, metadata: dict)` and `ParsedDocument(title: str, segments: list[ParsedSegment], warnings: list[str], metadata: dict)`.
  - `parse_file(path: Path, mime_type: str | None = None, ocr_fn=..., whisper_fn=...) -> ParsedDocument`: dispatches all 19 file formats (`PDF`, `DOC`, `DOCX`, `MD`, `TXT`, `CSV`, `ODT`, `RTF`, `XLS`, `XLSX`, `PPT`, `PPTX`, `JPEG`, `PNG`, `WEBP`, `MP3`, `OGG`, `AAC`, `MP4`, `MOV`, `HTML`).
  - `parse_web_url(url: str, mode: Literal["article", "ad_full"] = "article", offline_mode: bool = False, http_client=None) -> ParsedDocument`: uses `trafilatura` for `"article"` and full BeautifulSoup DOM (including `<header>`, `<footer>`, banners, ERID/ИНН text, `<img alt>`) for `"ad_full"`.
  - `parse_video_url(url: str, mode: Literal["transcript", "ad_frames"] = "transcript", offline_mode: bool = False, whisper_fn=..., ocr_fn=...) -> ParsedDocument`: uses `yt-dlp` (`noplaylist=True`, SSRF-checked URL); `"transcript"` prefers subtitles → audio-only; `"ad_frames"` downloads `<=480p` video, transcribes audio + extracts up to 8 keyframes (first, last, up to 6 scene/interval frames) for OCR, deletes temp media in `finally`.
  - `chunk_document(parsed: ParsedDocument, max_chars: int = 1400, overlap_chars: int = 180) -> list[dict]`: preserves legal headings (`Статья`, `Раздел`, `Глава`, `п. X.Y`), page/sheet/slide/timestamp locators, and computes `content_stemmed` using `snowballstemmer.stemmer("russian")`.

- [ ] **Step 1: Write the failing tests in `tests/test_ingestion_parsers.py`**

Include Review Focus #3 and #4 parser tests:
```python
def test_pdf_mixed_text_and_scanned_page_triggers_per_page_ocr(tmp_path):
    # Build 2-page PDF with PyMuPDF: page 1 selectable text, page 2 embedded raster image only
    # Pass stub ocr_fn -> assert ocr_fn called ONLY for page 2, locators "стр. 1" & "стр. 2"

def test_encrypted_pdf_raises_clear_russian_error(tmp_path):
    # Create password-protected PDF -> assert DocumentParseError with Russian message "защищён паролем"

def test_docx_extracts_paragraphs_tables_and_flags_existing_track_changes(tmp_path):
    # Create .docx containing table + w:ins / w:del elements
    # Assert effective text extracted AND metadata["has_existing_revisions"] is True with revision summaries

def test_cp1251_rtf_and_txt_and_odt_and_md_and_csv(tmp_path):
    # Assert clean Cyrillic text with zero mojibake across RTF (cp1251 escapes), TXT (cp1251), ODT, MD, CSV

def test_office_xlsx_xls_pptx_preserve_sheet_and_slide_locators(tmp_path):
    # Generate real XLSX (2 sheets), PPTX (2 slides + speaker notes) -> assert locators "Лист ..." and "Слайд 1/2"

def test_doc_and_ppt_fallback_warning_when_office_missing(tmp_path, monkeypatch):
    # Simulate missing LibreOffice & COM -> assert fallback extraction returns warning in ParsedDocument.warnings

def test_html_ad_full_mode_preserves_footer_erid_and_banner_alt():
    # HTML with <article>, <footer>Реклама. ООО «Тест» ИНН 123 erid: 2Vtzq...</footer>, <img alt="Скидка 50%">
    # Assert mode="ad_full" keeps footer ERID & img alt while mode="article" focuses on main content

def test_video_and_audio_parsers_cap_keyframes_and_preserve_timestamps(tmp_path):
    # Mock whisper_fn returning timestamped segments + mock frame extractor returning 12 frames
    # Assert locators contain "[00:00–00:15]" and keyframes capped at <= 8

def test_legal_chunker_preserves_article_headings_and_russian_stemming():
    # Input Russian contract with Раздел 1 / п. 1.1 / ст. 395 ГК РФ -> assert locators + stemmed forms
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_ingestion_parsers.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `parsers_text.py`, `parsers_office.py`, `parsers_media.py`, and `chunker.py`**

Implement lazy loading for `rapidocr-onnxruntime` and `faster-whisper` (default `small`, CPU `int8`, auto-fallback if CUDA DLLs absent), Windows COM fallback behind `sys.platform == "win32"` with `CoInitialize` + timeout + LibreOffice preference, `av` frame extraction capped at `max_video_keyframes=8` (first + last + evenly spaced middle frames), and `yt-dlp` temp-dir cleanup in `finally`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_ingestion_parsers.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/ingestion/parsers_text.py backend/ollama_lawyer/ingestion/parsers_office.py backend/ollama_lawyer/ingestion/parsers_media.py backend/ollama_lawyer/ingestion/chunker.py backend/ollama_lawyer/ingestion/__init__.py tests/test_ingestion_parsers.py
git commit -m "feat: add multi-format parsers (docs, office, OCR, audio/video, HTML, yt-dlp) and legal chunker"
```

---

### Task 5: Hybrid RAG Retrieval & Background Ingestion Worker

**Files:**
- Create: `backend/ollama_lawyer/rag/__init__.py`
- Create: `backend/ollama_lawyer/rag/retrieval.py`
- Create: `backend/ollama_lawyer/ingestion/worker.py`
- Test: `tests/test_rag_and_worker.py`

**Interfaces:**
- Consumes: `db/repositories.py` (`Repository`), `services/ollama_client.py` (`OllamaClient`), `services/scheduler.py` (`MLResourceScheduler`), `ingestion/parsers_*.py`, `ingestion/chunker.py`.
- Produces:
  - `RetrievedChunk(chunk_id, document_id, document_title, locator, content, score, origin, url, metadata)` and `RetrievalResult(chunks: list[RetrievedChunk], used_vectors: bool, reindex_required: bool)` in `rag/retrieval.py`.
  - `HybridRetriever(repo: Repository, ollama: OllamaClient)`:
    - `async search(query: str, folder_ids: list[str] | None = None, session_id: str | None = None, top_k: int = 8, embedding_model: str = "bge-m3") -> RetrievalResult`: combines SQLite FTS5 (`content` + `content_stemmed`) with cosine similarity over matching-dimension embeddings via RRF (`k=60`); strictly restricts to requested `folder_ids` and/or `session_id`; safely skips mismatched `embedding_model`/`embedding_dim` without crashing and sets `reindex_required=True`.
  - `IngestionWorker(repo: Repository, ollama: OllamaClient, scheduler: MLResourceScheduler, config: AppConfig)` in `ingestion/worker.py`:
    - `recover_orphaned_jobs() -> int` (resets `queued`/`processing` documents on startup and enqueues them)
    - `enqueue_document(document_id: str) -> None`
    - `enqueue_reindex_all(embedding_model: str) -> None`
    - `start()` / `stop()` background asyncio task processing one job at a time inside `scheduler.background_slot()`.

- [ ] **Step 1: Write the failing tests in `tests/test_rag_and_worker.py`**

Include Review Focus #5 tests:
```python
@pytest.mark.asyncio
async def test_hybrid_search_exact_case_and_morphology_with_strict_isolation(tmp_path):
    # Index doc A in folder_1 ("неустойка по договору поставки А40-98765/2025 ст. 395 ГК РФ")
    # Index doc B in folder_2 ("секретный документ другого дела")
    # Search in folder_1 for "неустойки А40-98765/2025" -> returns ONLY doc A, never doc B

@pytest.mark.asyncio
async def test_embedding_dim_mismatch_falls_back_to_fts5_without_crash(tmp_path):
    # Store chunks with old embedding_model="nomic-embed-text" dim=768
    # Search with embedding_model="bge-m3" dim=1024 -> succeeds via FTS5 and sets result.reindex_required is True

@pytest.mark.asyncio
async def test_worker_crash_recovery_and_error_isolation(tmp_path):
    # Seed doc_1 stuck in "processing" (valid .md file) and doc_2 in "queued" (corrupt/missing file)
    # Call recover_orphaned_jobs() and run worker -> doc_1 becomes "ready" with chunks, doc_2 becomes "error" with message
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_rag_and_worker.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `rag/retrieval.py` and `ingestion/worker.py`**

Ensure NumPy cosine similarity groups by `embedding_dim` and filters `embedding_model == active_embedding_model`; if Ollama embedding call fails (e.g. `bge-m3` not pulled yet), log warning and fall back cleanly to FTS5 without failing document ingestion (`status="ready"`, `embedding_blob=None`).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_rag_and_worker.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/rag/ backend/ollama_lawyer/ingestion/worker.py tests/test_rag_and_worker.py
git commit -m "feat: add hybrid FTS5+bge-m3 RRF retriever and crash-recoverable ingestion worker"
```

---

### Task 6: Web Legal Search, Built-in RF Checklists & Citation Verifier

**Files:**
- Create: `backend/ollama_lawyer/services/web_search.py`
- Create: `backend/ollama_lawyer/services/legal_references.py`
- Create: `backend/ollama_lawyer/services/citation_verifier.py`
- Test: `tests/test_search_and_citations.py`

**Interfaces:**
- Consumes: `services/security.py` (`sanitize_search_query`, `safe_http_get`, `OfflineBlockedError`), `ingestion/parsers_media.py` (`parse_web_url`).
- Produces:
  - `WebSearchResult(title, url, snippet, full_text, fetched_ok, blocked_reason, domain)` and `WebLegalSearcher(searxng_url: str | None = None, ddg_fn=None, http_client=None)`:
    - `async search_legal(queries: list[str], offline_mode: bool = False, prefer_court_domains: bool = False, max_results: int = 6) -> tuple[list[WebSearchResult], list[str]]` (returns results + exact executed sanitized queries for audit trail; stage 1 targets RF legal domains `vsrf.ru`, `pravo.gov.ru`, `sudact.ru`, `fas.gov.ru`, `consultant.ru`, `garant.ru`, `legalacts.ru`; stage 2 falls back to broad Russian legal query when stage 1 is empty; HTTP 403/429/CAPTCHA pages degrade honestly to snippet-only with `fetched_ok=False` and `blocked_reason="Портал ограничил автоматическую загрузку"`).
  - `get_builtin_references(mode: str, category: str | None = None) -> list[dict]` in `services/legal_references.py`: curated RF statutory checklists (`ФЗ № 38-ФЗ «О рекламе»` ст. 5, 7, 18.1 ERID, 24, 28, 436-ФЗ; `ГК РФ` существенные условия договоров, ст. 333, 395, сроки исковой давности; `ЗоЗПП`) tagged with `origin="builtin_reference"`.
  - `CitationItem(id, title, locator, quote, origin, document_id, url, verified, warning)` and `VerificationReport(citations: list[CitationItem], unverified_claims: list[dict], grounded_ratio: float)` in `services/citation_verifier.py`:
    - `verify_response(markdown_text: str, source_registry: list[dict]) -> VerificationReport`: ensures `quote` is ALWAYS verbatim from `source_registry`; flags invalid `[S99]`; detects Russian statute references (`ст. 395 ГК РФ`, `ч. 1 ст. 5 ФЗ-38`, etc.) and case numbers (`А40-12345/2024`, `№ 2-123/2025`) with abbreviation normalization (`ст.` ↔ `Статья`, `ГК РФ` ↔ `Гражданский кодекс`) and flags any mention unsupported by the cited sources or lacking `[S#]` as `Требует проверки`.

- [ ] **Step 1: Write the failing tests in `tests/test_search_and_citations.py`**

Include Review Focus #1 citation verification tests:
```python
@pytest.mark.asyncio
async def test_web_search_sanitizes_pii_and_degrades_on_captcha():
    # Mock ddg_fn returning sudact.ru result + mock http returning 403 CAPTCHA page
    # Assert executed query stripped INN/phone AND result has fetched_ok=False, snippet preserved, URL clickable

@pytest.mark.asyncio
async def test_web_search_hard_blocked_in_offline_mode():
    # Assert offline_mode=True raises OfflineBlockedError and calls zero network functions

def test_citation_verifier_normalizes_statutes_and_flags_hallucinated_refs():
    sources = [{
        "id": "S1", "title": "ГК РФ", "locator": "Статья 395", "origin": "web_search",
        "quote": "Статья 395 Гражданского кодекса РФ: ответственность за неисполнение денежного обязательства",
        "url": "https://pravo.gov.ru/gk395"
    }]
    text = "Взыскать проценты по ст. 395 ГК РФ [S1]. Также применить ст. 333 ГК РФ и дело А40-99999/2025 [S99]."
    report = verify_response(text, sources)
    assert report.citations[0].quote == sources[0]["quote"]  # verbatim
    assert any("S99" in u["label"] for u in report.unverified_claims)
    assert any("333" in u["label"] for u in report.unverified_claims)
    assert not any("395" in u["label"] for u in report.unverified_claims)  # normalized match succeeded!
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_search_and_citations.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `web_search.py`, `legal_references.py`, and `citation_verifier.py`**

Implement two-stage search fallback, SearXNG JSON endpoint support (`/search?format=json`), curated Russian checklists with explicit disclaimer labels, and regex + normalized matching in `citation_verifier.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_search_and_citations.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/services/web_search.py backend/ollama_lawyer/services/legal_references.py backend/ollama_lawyer/services/citation_verifier.py tests/test_search_and_citations.py
git commit -m "feat: add sanitized RF legal web search, builtin checklists, and citation verifier"
```

---

### Task 7: OOXML `.docx` Track Changes Engine, Template Generator & Revision Diff Engine

**Files:**
- Create: `backend/ollama_lawyer/services/docx_tools.py`
- Create: `backend/ollama_lawyer/services/diff_engine.py`
- Test: `tests/test_docx_and_diff.py`

**Interfaces:**
- Consumes: `python-docx`, `lxml.etree`, `difflib`, `ingestion/parsers_text.py`.
- Produces:
  - `RedlineEdit(id, anchor_id, target_quote, replacement_text, comment, risk_level, legal_basis, citations, comment_only=False)` in `services/docx_tools.py`.
  - `extract_anchored_blocks(docx_path: Path | None, plain_text: str | None) -> list[dict]`: produces numbered block IDs (`[P1]`, `[P2]`, `[T1.R1.C1]`) for exact LLM anchoring.
  - `apply_track_changes_docx(source_docx: Path | None, fallback_text: str | None, edits: list[RedlineEdit], output_path: Path, author: str = "OllamaLawyer") -> dict`: inserts real OOXML `<w:del>` / `<w:ins>` and Word margin comments (`word/comments.xml` + `<w:commentRangeStart>`/`End` + `<w:commentReference>` + `[Content_Types].xml` & `word/_rels/document.xml.rels`) in both paragraphs and table cells (`w:tbl`); supports `comment_only=True` for missing clauses; places any unanchored edits into an appended summary table and returns `{"applied_inline": int, "fallback_summary": int, "warnings": list[str]}`.
  - `extract_template_placeholders(docx_path: Path) -> list[str]` (`{{var}}` and `[var]`) and `generate_from_template_docx(template_path: Path | None, values: dict[str, str], body_markdown: str | None, output_path: Path) -> Path`: preserves original Word layout when filling `.docx` placeholders (handling split XML runs!), or builds a clean styled Russian legal `.docx` from structured Markdown when adapting a non-placeholder/non-`.docx` sample.
  - `export_report_docx(title: str, markdown_body: str, citations: list[dict], output_path: Path, extra_tables: list[dict] | None = None) -> Path`: universal `.docx` report export for all 6 modes.
  - `compute_revision_diff(text_v1: str, text_v2: str, ocr_warning: bool = False) -> dict` in `services/diff_engine.py`: deterministic paragraph & word diff producing `changes: list[dict]` (`change_type`, `old_text`, `new_text`, `word_diff`, `heuristic_risk`, `risk_reasons`) explicitly flagging changed numbers/amounts/dates/percentages, inserted/removed `не`/`без`, and modal swaps (`вправе`↔`обязан`, `может`↔`должен`).

- [ ] **Step 1: Write the failing tests in `tests/test_docx_and_diff.py`**

Include Review Focus #4 tests:
```python
def test_track_changes_inserts_real_ooxml_del_ins_comments_in_paragraphs_and_tables(tmp_path):
    # Create .docx with paragraph [P1] and 2x2 table [T1.R1.C1]
    # Apply 3 edits: inline paragraph edit, table cell edit, comment-only finding, plus 1 unmatchable quote
    # Open output .docx as zip -> verify word/document.xml has w:del, w:ins, w:commentRangeStart
    # Verify word/comments.xml exists and is registered in [Content_Types].xml and document.xml.rels
    # Verify result["applied_inline"] == 3 and result["fallback_summary"] == 1

def test_template_placeholder_fill_handles_split_word_runs_preserving_styles(tmp_path):
    # Create .docx where "{{client_name}}" is split across 3 Word runs ("{{cli", "ent_", "name}}")
    # Fill {"client_name": "ООО Вектор"} -> assert output preserves font/table & contains "ООО Вектор"

def test_diff_engine_detects_subtle_hidden_legal_changes():
    v1 = "Поставщик вправе задержать поставку на 5 дней. Штраф не превышает 1% (100 000 руб.)."
    v2 = "Поставщик обязан поставить товар за 3 дня. Штраф превышает 5% (500 000 руб.)."
    diff = compute_revision_diff(v1, v2)
    assert any(c["heuristic_risk"] == "high" for c in diff["changes"])
    reasons = " ".join(r for c in diff["changes"] for r in c["risk_reasons"])
    assert "модальност" in reasons.lower() or "отрицани" in reasons.lower() or "числ" in reasons.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_docx_and_diff.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `services/docx_tools.py` and `services/diff_engine.py`**

Pay strict attention to valid OOXML structure so Microsoft Word on Windows 11 opens generated `.docx` files without any repair dialog (valid `w:id` integers, ISO-8601 `w:date`, proper relationship `Target="comments.xml"` and `ContentType` override).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_docx_and_diff.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/services/docx_tools.py backend/ollama_lawyer/services/diff_engine.py tests/test_docx_and_diff.py
git commit -m "feat: add OOXML .docx Track Changes, template generator, and revision diff engine"
```

---

### Task 8: Workflow Orchestrator & Modes 1, 3, 4 (Legal Position, Case Law, Ad Compliance)

**Files:**
- Create: `backend/ollama_lawyer/workflows/__init__.py`
- Create: `backend/ollama_lawyer/workflows/prompts.py`
- Create: `backend/ollama_lawyer/workflows/base.py`
- Create: `backend/ollama_lawyer/workflows/legal_position.py`
- Create: `backend/ollama_lawyer/workflows/case_law.py`
- Create: `backend/ollama_lawyer/workflows/ad_compliance.py`
- Test: `tests/test_workflows_1_3_4.py`

**Interfaces:**
- Consumes: `db/repositories.py`, `services/ollama_client.py`, `services/scheduler.py`, `rag/retrieval.py`, `services/web_search.py`, `services/legal_references.py`, `services/citation_verifier.py`, `ingestion/parsers_media.py`.
- Produces:
  - `SSEEvent(event: Literal["status", "token", "structured", "verification", "heartbeat", "done", "error"], data: dict)` in `workflows/base.py`.
  - `parse_resilient_structured_output(raw_text: str) -> tuple[str, dict | None]` in `workflows/prompts.py`: extracts JSON block if present (even inside fenced markdown or trailing prose), otherwise falls back cleanly to Markdown without raising.
  - `WorkflowRunner` in `workflows/base.py`: orchestrates `scheduler.foreground_slot()`, SSE keepalive heartbeat every `config.sse_heartbeat_seconds`, anonymized web query generation, source numbering `[S1]`..`[Sn]`, multi-turn follow-up chat (`run_followup(session_id, user_message, ...)`), `CitationVerifier` final patch event, and persistence to `messages`.
  - `run_legal_position(...) -> AsyncIterator[SSEEvent]` (Mode 1).
  - `run_case_law(...) -> AsyncIterator[SSEEvent]` (Mode 3, with optional `court_type` & `year_from` filters, standardized case cards).
  - `run_ad_compliance(...) -> AsyncIterator[SSEEvent]` (Mode 4, accepting `channel`, `category`, ad text, image/audio/video attachments, `ad_full` URL fetch, `ad_frames` video URL fetch, optional Vision analysis, `builtin_reference` 38-ФЗ checklists + ФАС web search).

- [ ] **Step 1: Write the failing tests in `tests/test_workflows_1_3_4.py`**

Include Review Focus #1 resilient-parsing test:
```python
@pytest.mark.asyncio
async def test_legal_position_streams_and_handles_broken_small_model_json(tmp_path):
    # Mock Ollama streaming plain Russian markdown with a broken ```json {bad``` block and "[S1]" + uncited "ст. 333 ГК РФ"
    # Assert SSE yields status -> tokens -> verification -> done WITHOUT error
    # Assert message persisted in DB with verbatim S1 quote and unverified warning for ст. 333

@pytest.mark.asyncio
async def test_case_law_workflow_applies_filters_and_emits_case_cards(tmp_path):
    # Mock web_search returning court case + local smart folder ruling
    # Assert executed sanitized web queries include court/period context and structured cards emitted

@pytest.mark.asyncio
async def test_ad_compliance_uses_builtin_38fz_and_full_html_and_vision_optional(tmp_path):
    # Run Mode 4 in offline_mode=True with ad text + channel="internet" + category="finance"
    # Assert builtin_reference sources for 38-ФЗ / ст. 18.1 ERID appear in citations and are NOT falsely flagged unverified

@pytest.mark.asyncio
async def test_followup_turn_preserves_session_history_and_sources(tmp_path):
    # Run initial Mode 1 turn, then call run_followup("Объясни риск 1 подробнее")
    # Assert second assistant message saved in same session and Ollama received conversation history
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_workflows_1_3_4.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `prompts.py`, `base.py`, `legal_position.py`, `case_law.py`, and `ad_compliance.py`**

Ensure all prompts enforce Russian language, `[S#]` inline citation discipline, explicit disclaimer when relying on general model knowledge, and anonymized query generation before web search.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_workflows_1_3_4.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/workflows/ tests/test_workflows_1_3_4.py
git commit -m "feat: add SSE workflow runner and Modes 1, 3, 4 (position, case law, ad compliance)"
```

---

### Task 9: Modes 2, 5, 6 Workflows (Doc Review/Draft, Case Analysis/Diff, Smart Folder Q&A & `.olawpkg.zip`)

**Files:**
- Create: `backend/ollama_lawyer/workflows/document_ops.py`
- Create: `backend/ollama_lawyer/workflows/case_analysis.py`
- Create: `backend/ollama_lawyer/workflows/smart_folder_qa.py`
- Test: `tests/test_workflows_2_5_6.py`

**Interfaces:**
- Consumes: `workflows/base.py`, `services/docx_tools.py`, `services/diff_engine.py`, `services/security.py` (`validate_zip_members`), `rag/retrieval.py`, `ingestion/worker.py`.
- Produces:
  - `run_document_review(...) -> AsyncIterator[SSEEvent]` in `document_ops.py`: splits long documents into sequential anchored sections (`[P#]`/`[T#]`) for map-reduce analysis so no risky clause is skipped on 8 GB VRAM; emits structured `edits: list[RedlineEdit]` for user checkbox approval before calling `export_redlined_docx(session_id, selected_edit_ids) -> Path`.
  - `run_document_draft(...) -> AsyncIterator[SSEEvent]` in `document_ops.py`: loads selected template (`is_template=True` or uploaded) from Smart Folder + RAG facts from folder, supports both `{{placeholder}}` exact-layout fill and adaptive `.docx` generation, saves output `.docx` artifact path in structured result.
  - `run_case_analysis(...) -> AsyncIterator[SSEEvent]` & `run_revision_diff(doc_v1_id, doc_v2_id, ...) -> AsyncIterator[SSEEvent]` in `case_analysis.py`: cross-format V1 vs V2 diff via `diff_engine.compute_revision_diff` + LLM semantic risk classification + downloadable `.docx` comparison report.
  - `run_smart_folder_qa(..., allow_web_search: bool = True, persist_history: bool = True) -> AsyncIterator[SSEEvent]` in `smart_folder_qa.py` (used by both Owner Mode 6 and Guest LAN `/api/shared/{token}/qa` with `allow_web_search=False, persist_history=False`).
  - `export_smart_folder_package(repo, folder_id, output_path) -> Path` & `import_smart_folder_package(repo, worker, zip_path) -> dict` in `smart_folder_qa.py`: `.olawpkg.zip` manifest (`manifest.json` + `notes.md` + `files/*`), validated with `validate_zip_members`, triggering local ingestion on import.

- [ ] **Step 1: Write the failing tests in `tests/test_workflows_2_5_6.py`**

```python
@pytest.mark.asyncio
async def test_long_document_review_uses_map_reduce_and_selective_docx_export(tmp_path):
    # Create multi-section .docx exceeding single-pass char budget
    # Mock Ollama returning 2 anchored RedlineEdits -> export with ONLY edit #1 selected
    # Assert generated .docx contains edit #1 Track Changes and NOT edit #2

@pytest.mark.asyncio
async def test_template_draft_fills_docx_from_smart_folder_facts(tmp_path):
    # Smart folder with template.docx ("Договор с {{counterparty}}") + fact note
    # Assert generated .docx exists and contains substituted counterparty name

@pytest.mark.asyncio
async def test_revision_diff_workflow_compares_cross_format_and_flags_hidden_changes(tmp_path):
    # V1 (.docx) vs V2 (.txt simulating OCR'd PDF) with hidden penalty change
    # Assert structured result includes visual diff hunks + high-risk classification

@pytest.mark.asyncio
async def test_olawpkg_export_import_roundtrip_and_zip_slip_rejection(tmp_path):
    # Export folder with doc + template flag + notes_markdown -> import into fresh folder -> verify files/notes/template preserved & queued
    # Attempt import of malicious zip with "../pwn.txt" -> assert UnsafeArchiveError
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_workflows_2_5_6.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `document_ops.py`, `case_analysis.py`, and `smart_folder_qa.py`**

Ensure long-document section chunk budget respects active `num_ctx` (reserving half of `num_ctx` for system prompt + output), and `.olawpkg.zip` never exports embeddings or share links.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_workflows_2_5_6.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/workflows/document_ops.py backend/ollama_lawyer/workflows/case_analysis.py backend/ollama_lawyer/workflows/smart_folder_qa.py tests/test_workflows_2_5_6.py
git commit -m "feat: add Modes 2, 5, 6 workflows (doc review/draft, case diff, smart folder Q&A & .olawpkg.zip)"
```

---

### Task 10: FastAPI HTTP/SSE API, LAN Guest Endpoints & App Entrypoint

**Files:**
- Create: `backend/ollama_lawyer/api/__init__.py`
- Create: `backend/ollama_lawyer/api/folders.py`
- Create: `backend/ollama_lawyer/api/workflows.py`
- Create: `backend/ollama_lawyer/api/sessions.py`
- Create: `backend/ollama_lawyer/api/settings_models.py`
- Create: `backend/ollama_lawyer/api/shared.py`
- Create: `backend/ollama_lawyer/main.py`
- Test: `tests/test_api_integration.py`

**Interfaces:**
- Consumes: all `db/`, `services/`, `ingestion/`, `rag/`, `workflows/` modules.
- Produces:
  - `create_app(config: AppConfig | None = None, ollama_client: OllamaClient | None = None, searcher: WebLegalSearcher | None = None) -> FastAPI` in `main.py` (with lifespan initializing DB, running `worker.recover_orphaned_jobs()`, starting worker, and mounting `backend/ollama_lawyer/static/` SPA fallback).
  - Owner API routes (strictly loopback-only via `LoopbackGuardMiddleware`):
    - `/api/folders` (CRUD, notes, `POST /upload`, `POST /url`, `POST /video-url`, `POST /documents/{id}/retry`, `PATCH /documents/{id}` for `is_template`, `GET /{folder_id}/documents/{id}/placeholders`, `DELETE /documents/{id}`, `POST /documents/{id}/move`, `GET /{id}/export`, `POST /import`, `POST /{id}/shares` with optional `expires_at`, `DELETE /shares/{id}`, `POST /reindex`)
    - `/api/workflows/{mode}/run` (SSE), `/api/workflows/sessions/{id}/followup` (SSE), `/api/workflows/sessions/{id}/stop`, `/api/workflows/sessions/{id}/attach` (ad-hoc upload/URL/video), `/api/workflows/sessions/{id}/export-docx` (redlines with `selected_edit_ids`, draft, or universal report)
    - `/api/sessions` (list/filter/get/rename/delete; `GET /api/sessions/{id}` annotates historical citations whose `document_id` was removed with `source_deleted: true`)
    - `/api/settings` (GET/PATCH, `POST /restart` returning exit code 42 when supervisor should rebind LAN/loopback, `GET /lan-ips`), `/api/models` (status, list, presets, `POST /pull` SSE)
  - Guest LAN routes (allowed from non-loopback IPs; enforce `revoked_at is None` and `expires_at is None or expires_at > utcnow`):
    - `GET /api/shared/{token}` (folder metadata, notes, ready documents list, `access_level`, `allow_file_download`)
    - `GET /api/shared/{token}/documents/{doc_id}` (extracted text or file download if `allow_file_download=True`)
    - `POST /api/shared/{token}/qa` (SSE, requires `access_level == "qa"`, hardcodes `allow_web_search=False, persist_history=False`).

- [ ] **Step 1: Write the failing tests in `tests/test_api_integration.py`**

Include Review Focus #2 API-level enforcement:
```python
@pytest.mark.asyncio
async def test_owner_crud_upload_workflow_sse_and_docx_download(tmp_path):
    # Boot create_app with mocked OllamaClient & WebLegalSearcher via httpx.ASGITransport
    # Create folder -> upload .md -> wait ready -> run Mode 1 SSE -> run followup -> download .docx report (valid zip/OOXML)

@pytest.mark.asyncio
async def test_shared_link_isolation_and_loopback_enforcement(tmp_path):
    # Create folder + share link (access_level="qa", allow_file_download=False)
    # Call GET /api/folders from simulated LAN client ("192.168.1.44") with X-Forwarded-For: 127.0.0.1 -> HTTP 403
    # Call GET /api/shared/{raw_token} from "192.168.1.44" -> HTTP 200 (sees only that folder)
    # Call POST /api/shared/{raw_token}/qa from "192.168.1.44" -> HTTP 200 SSE, searcher called 0 times, owner sessions count unchanged
    # Revoke link -> GET /api/shared/{raw_token} -> HTTP 404

@pytest.mark.asyncio
async def test_adhoc_attachment_isolated_then_saved_to_smart_folder(tmp_path):
    # Attach file to session -> verify not visible in folder_1 -> POST move to folder_1 -> verify visible & searchable in folder_1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_api_integration.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `api/*.py` and `main.py`**

Include explicit CLI runner (`python -m ollama_lawyer.main`) reading `lan_enabled` from `app_settings` to choose `127.0.0.1` vs `0.0.0.0` host binding, and clean `exit(42)` signal on `/api/settings/restart` so `start.bat`/`start.sh` supervisor seamlessly restarts when LAN toggle changes.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_api_integration.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/ollama_lawyer/api/ backend/ollama_lawyer/main.py tests/test_api_integration.py
git commit -m "feat: add FastAPI REST/SSE endpoints, LAN guest routes, and app entrypoint"
```

---

### Task 11: React + TypeScript Legal Workspace Frontend (Pre-Built into `backend/ollama_lawyer/static/`)

> **Skill Note for Implementer:** Before writing HTML/CSS/React UI code in this task, invoke `modern-web-guidance` and `web-app-development` skills to ensure clean modern web practices and polished visual craft.

**Files:**
- Create: `frontend/package.json`, `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/index.html`
- Create: `frontend/src/types/index.ts`, `frontend/src/api/client.ts`
- Create: `frontend/src/components/Sidebar.tsx`
- Create: `frontend/src/components/CitationPanel.tsx`
- Create: `frontend/src/components/FileUploader.tsx`
- Create: `frontend/src/components/MarkdownWithCitations.tsx`
- Create: `frontend/src/components/DiffViewer.tsx`
- Create: `frontend/src/components/RedlineChecklist.tsx`
- Create: `frontend/src/pages/WorkflowWorkspace.tsx`
- Create: `frontend/src/pages/SmartFolderPage.tsx`
- Create: `frontend/src/pages/SettingsPage.tsx`
- Create: `frontend/src/pages/SharedFolderView.tsx`
- Create: `frontend/src/App.tsx`, `frontend/src/main.tsx`, `frontend/src/index.css`
- Test: `frontend/src/__tests__/components.test.tsx`

**Interfaces:**
- Consumes: Backend REST & SSE endpoints from Task 10 (`/api/folders`, `/api/workflows`, `/api/sessions`, `/api/settings`, `/api/models`, `/api/shared/{token}`).
- Produces: Production SPA bundle in `backend/ollama_lawyer/static/` served directly by FastAPI (so Windows 11 end-users need zero Node.js installation).

- [ ] **Step 1: Scaffold Vite + React 19 + TypeScript + Tailwind CSS v4 + Vitest project in `frontend/`**

Configure `vite.config.ts` with `build.outDir = "../backend/ollama_lawyer/static"`, `emptyOutDir: true`, and dev proxy `/api` → `http://127.0.0.1:8000`.

- [ ] **Step 2: Write failing frontend component tests in `frontend/src/__tests__/components.test.tsx`**

Test:
1. `MarkdownWithCitations` renders clickable `[S1]` badges, triggers `onSelectCitation("S1")`, and renders a visible warning badge for unverified claims (`Требует проверки`).
2. `CitationPanel` displays verbatim source quotes, locators, external links, and collapsible audited web queries list.
3. `RedlineChecklist` lets users toggle proposed edits and passes only selected edit IDs to `onExportDocx(selectedIds)`.
4. `DiffViewer` renders both side-by-side and unified views highlighting high-risk hidden changes.
5. `SharedFolderView` hides owner navigation/settings and renders guest read-only / offline Q&A banner.

- [ ] **Step 3: Run frontend tests to verify they fail**

Run: `npm --prefix frontend test -- --run`
Expected: FAIL with missing component modules

- [ ] **Step 4: Implement Russian legal workspace UI (all 6 modes, synchronized Citation Panel, Settings, Shared Folder View)**

Build a crisp, calm, high-trust Russian legal workspace (light & dark themes, 3-column responsive layout: left navigation for 6 modes + Smart Folders + History + Ollama status; center task workspace with ad-hoc drag&drop + URL/video input, streaming SSE + `Остановить` button, multi-turn follow-up box, Mode 2 redline checkboxes + `.docx` Track Changes download, Mode 4 channel/category selectors, Mode 5 two sub-tabs + `DiffViewer`, Mode 6 Smart Folder manager + notes + templates + LAN share link modal + `.olawpkg.zip` export/import; synchronized right `CitationPanel` always next to conclusions).

- [ ] **Step 5: Run typecheck, unit tests, and production build into `backend/ollama_lawyer/static/`**

Run: `npm --prefix frontend run typecheck && npm --prefix frontend test -- --run && npm --prefix frontend run build`
Expected: Zero TS errors, all Vitest tests PASS, `backend/ollama_lawyer/static/index.html` generated.

- [ ] **Step 6: Commit**

```bash
git add frontend/ backend/ollama_lawyer/static/
git commit -m "feat: add React/TypeScript legal workspace UI with citations panel and guest shared view"
```

---

### Task 12: Windows 11 Launchers, Russian Documentation & End-to-End Verification

**Files:**
- Create: `scripts/install.bat`
- Create: `scripts/start.bat`
- Create: `scripts/start.sh`
- Create: `scripts/build_frontend.sh`
- Create: `README.md`
- Test: `tests/test_e2e_smoke.py`

**Interfaces:**
- Consumes: `backend/ollama_lawyer/main.py` and pre-built `backend/ollama_lawyer/static/`.
- Produces: Turnkey Windows 11 setup/launch workflow (`install.bat`, `start.bat` with exit-code-42 supervisor restart loop for seamless LAN toggling and auto-opening `http://127.0.0.1:8000`) + Linux launcher (`start.sh`) + Russian `README.md` documenting installation, RTX 2060 Super 8 GB + 32 GB RAM model selection (`qwen2.5:7b`, `fableforge-ai/nexus-legal:q4_k_m`, `hf.co/DICPlay/RusMind-Znanie`, `bge-m3`, `gemma3:4b`), LAN sharing safety, and troubleshooting.

- [ ] **Step 1: Write end-to-end smoke test in `tests/test_e2e_smoke.py`**

```python
def test_prebuilt_spa_served_and_shared_route_returns_html(tmp_path):
    # Boot FastAPI create_app -> GET / returns 200 HTML containing built app root
    # GET /shared/some-token from simulated LAN IP returns 200 SPA HTML
    # GET / from simulated LAN IP returns 403
    # Assert scripts/install.bat, scripts/start.bat, scripts/start.sh exist and reference exit code 42 restart loop
```

- [ ] **Step 2: Run smoke test to verify it fails before launchers are added**

Run: `.venv/bin/pytest tests/test_e2e_smoke.py -v`
Expected: FAIL on missing launcher scripts

- [ ] **Step 3: Create `scripts/install.bat`, `scripts/start.bat`, `scripts/start.sh`, `scripts/build_frontend.sh`, and `README.md`**

Ensure `install.bat` checks `python --version` (>=3.11) and `ollama --version`, creates `.venv`, installs the package cleanly without requiring Node.js or ffmpeg, and optionally prompts to pull `qwen2.5:7b` and `bge-m3`. Ensure `start.bat` runs `.venv\Scripts\python.exe -m ollama_lawyer.main`, opens `http://127.0.0.1:8000` on first launch, and restarts automatically if exit code is `42` (LAN bind toggle).

- [ ] **Step 4: Run full verification suite (backend + frontend + live server check)**

Run:
1. `.venv/bin/pytest -v` (all unit, integration, and E2E smoke tests PASS)
2. `npm --prefix frontend run typecheck && npm --prefix frontend test -- --run` (PASS)
3. Start real FastAPI server in background, verify HTTP 200 on `/`, `/api/settings`, `/api/folders`, and inspect live rendered UI.

- [ ] **Step 5: Commit**

```bash
git add scripts/ README.md tests/test_e2e_smoke.py
git commit -m "feat: add Windows 11 installers, LAN-restarting launchers, README, and E2E smoke tests"
```
