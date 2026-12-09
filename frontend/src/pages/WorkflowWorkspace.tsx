import React, { useEffect, useRef, useState } from "react";
import {
  Copy,
  Download,
  ExternalLink,
  FolderPlus,
  Globe,
  Play,
  Send,
  Square,
  Sparkles,
} from "lucide-react";
import { api, streamSSE } from "../api/client";
import { DiffViewer } from "../components/DiffViewer";
import { FileUploader } from "../components/FileUploader";
import { MarkdownWithCitations } from "../components/MarkdownWithCitations";
import { RedlineChecklist } from "../components/RedlineChecklist";
import type {
  CitationItem,
  DocumentRecord,
  RedlineEditItem,
  RevisionDiffPayload,
  SessionMessage,
  SessionSummary,
  SmartFolder,
  UnverifiedClaim,
} from "../types";

export type WorkspaceModeTab =
  | "legal_position"
  | "documents"
  | "case_law"
  | "ad_compliance"
  | "case_analysis";

interface Props {
  modeTab: WorkspaceModeTab;
  existingSession?: SessionSummary | null;
  folders: SmartFolder[];
  offlineMode: boolean;
  installedModels: string[];
  defaultModel: string;
  onSessionUpdated: () => void;
  onCitationsUpdate: (citations: CitationItem[], unverified: UnverifiedClaim[], webQueries: string[]) => void;
  activeCitationId: string | null;
  onSelectCitation: (id: string) => void;
}

const MODE_META: Record<WorkspaceModeTab, { title: string; subtitle: string; placeholder: string }> = {
  legal_position: {
    title: "Сбор правовой позиции",
    subtitle: "Нормы права РФ, релевантная судебная практика, оценка рисков и аргументы по спору или сделке.",
    placeholder: "Опишите обстоятельства спора или сделки (например: поставщик просрочил поставку на 45 дней, в договоре неустойка 0,1%…)",
  },
  documents: {
    title: "Проверка и подготовка документа",
    subtitle: "Правовая экспертиза с выгрузкой правок в .docx (Track Changes) или подготовка документа по шаблону из умной папки.",
    placeholder: "Укажите ваши требования, интересы стороны или факты для заполнения шаблона…",
  },
  case_law: {
    title: "Подбор судебной практики",
    subtitle: "Поиск судебных актов РФ со сходными обстоятельствами, ключевые выводы судов и прямые ссылки.",
    placeholder: "Опишите фабулу дела или спорный вопрос для подбора судебных решений…",
  },
  ad_compliance: {
    title: "Проверка рекламных материалов",
    subtitle: "Оценка текстов, баннеров, лендингов, аудио и видео до публикации по ФЗ № 38-ФЗ «О рекламе» и практике ФАС.",
    placeholder: "Вставьте рекламный текст, слоган или описание акции для проверки…",
  },
  case_analysis: {
    title: "Разбор материалов дела и сравнение редакций",
    subtitle: "Извлечение условий, сроков, рисков и обязательств либо поиск скрытых изменений между Редакцией 1 и Редакцией 2.",
    placeholder: "Что важно проверить в материалах дела или на чём сфокусироваться для переговоров…",
  },
};

export const WorkflowWorkspace: React.FC<Props> = ({
  modeTab,
  existingSession,
  folders,
  offlineMode,
  installedModels,
  defaultModel,
  onSessionUpdated,
  onCitationsUpdate,
  activeCitationId,
  onSelectCitation,
}) => {
  const [subTab, setSubTab] = useState<"primary" | "secondary">("primary");
  const [prompt, setPrompt] = useState("");
  const [selectedFolderIds, setSelectedFolderIds] = useState<string[]>([]);
  const [webSearchEnabled, setWebSearchEnabled] = useState(!offlineMode);
  const [modelOverride, setModelOverride] = useState("");

  // Ad-hoc uploaded files in this workspace
  const [adhocDocs, setAdhocDocs] = useState<DocumentRecord[]>([]);
  const [folderDocs, setFolderDocs] = useState<DocumentRecord[]>([]);

  // Mode 2 specific state
  const [reviewDocId, setReviewDocId] = useState("");
  const [templateDocId, setTemplateDocId] = useState("");
  const [placeholders, setPlaceholders] = useState<string[]>([]);
  const [placeholderValues, setPlaceholderValues] = useState<Record<string, string>>({});

  // Mode 3 specific state
  const [courtType, setCourtType] = useState("any");
  const [yearFrom, setYearFrom] = useState("");
  const [region, setRegion] = useState("");

  // Mode 4 specific state
  const [adChannel, setAdChannel] = useState("internet");
  const [adCategory, setAdCategory] = useState("general");
  const [landingUrl, setLandingUrl] = useState("");
  const [videoUrl, setVideoUrl] = useState("");
  const [useVision, setUseVision] = useState(false);

  // Mode 5 diff specific state
  const [docV1Id, setDocV1Id] = useState("");
  const [docV2Id, setDocV2Id] = useState("");

  // Active session & streaming state
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<SessionMessage[]>([]);
  const [streamingText, setStreamingText] = useState("");
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [followupInput, setFollowupInput] = useState("");
  const [exporting, setExporting] = useState(false);
  const [moveTargetFolder, setMoveTargetFolder] = useState("");
  const abortRef = useRef<AbortController | null>(null);
  const liveSessionIdRef = useRef<string | null>(null);

  // Load existing session when clicked in history
  useEffect(() => {
    if (existingSession) {
      setSessionId(existingSession.id);
      liveSessionIdRef.current = existingSession.id;
      setSubTab(
        existingSession.mode === "doc_draft" || existingSession.mode === "revision_diff"
          ? "secondary"
          : "primary"
      );
      setMessages(existingSession.messages || []);
      setAdhocDocs(existingSession.documents || []);
      setSelectedFolderIds(existingSession.folder_ids || []);
      const lastAssistant = [...(existingSession.messages || [])].reverse().find((m) => m.role === "assistant");
      if (lastAssistant) {
        onCitationsUpdate(
          lastAssistant.citations || [],
          lastAssistant.verification?.unverified_claims || [],
          lastAssistant.web_queries || lastAssistant.verification?.web_queries || []
        );
      } else {
        onCitationsUpdate([], [], []);
      }
    } else {
      setSessionId(null);
      liveSessionIdRef.current = null;
      setMessages([]);
      setStreamingText("");
      setErrorMsg(null);
      setSubTab("primary");
      onCitationsUpdate([], [], []);
    }
  }, [existingSession?.id, modeTab]);

  // Load documents from all smart folders for pickers (review, templates, V1/V2 diff)
  useEffect(() => {
    let active = true;
    const loadDocs = async () => {
      const all: DocumentRecord[] = [];
      for (const f of folders.slice(0, 12)) {
        try {
          const full = await api.getFolder(f.id);
          all.push(...(full.documents || []));
        } catch {
          // ignore
        }
      }
      if (active) setFolderDocs(all);
    };
    void loadDocs();
    return () => {
      active = false;
    };
  }, [folders]);

  // Poll queued/processing ad-hoc docs until ready
  useEffect(() => {
    const pending = adhocDocs.some((d) => d.status === "queued" || d.status === "processing");
    if (!pending) return;
    const timer = setInterval(async () => {
      const updated = await Promise.all(
        adhocDocs.map(async (d) => {
          try {
            const res = await api.getDocumentContent(d.id);
            return res.document;
          } catch {
            return d;
          }
        })
      );
      setAdhocDocs(updated);
    }, 1200);
    return () => clearInterval(timer);
  }, [adhocDocs]);

  // Extract template placeholders automatically when templateDocId changes
  useEffect(() => {
    if (!templateDocId) {
      setPlaceholders([]);
      setPlaceholderValues({});
      return;
    }
    let active = true;
    api
      .getPlaceholders("any", templateDocId)
      .then((res) => {
        if (!active) return;
        setPlaceholders(res.placeholders || []);
        const init: Record<string, string> = {};
        for (const p of res.placeholders || []) init[p] = "";
        setPlaceholderValues(init);
      })
      .catch(() => {
        if (active) setPlaceholders([]);
      });
    return () => {
      active = false;
    };
  }, [templateDocId]);

  const allAvailableDocs = [...adhocDocs, ...folderDocs];
  const templateDocs = allAvailableDocs.filter((d) => d.is_template || d.title.toLowerCase().endsWith(".docx"));

  const handleUploadAdhoc = async (files: File[]) => {
    const created: DocumentRecord[] = [];
    for (const file of files) {
      const doc = await api.uploadAdhoc(file, sessionId, modeTab === "ad_compliance" ? "ad_full" : "article");
      created.push(doc);
    }
    setAdhocDocs((prev) => [...created, ...prev]);
    if (modeTab === "documents" && subTab === "primary" && !reviewDocId && created[0]) {
      setReviewDocId(created[0].id);
    }
    if (modeTab === "case_analysis" && subTab === "secondary") {
      if (!docV1Id && created[0]) setDocV1Id(created[0].id);
      if (!docV2Id && created[1]) setDocV2Id(created[1].id);
      else if (docV1Id && !docV2Id && created[0]) setDocV2Id(created[0].id);
    }
  };

  const resolveBackendMode = (): string => {
    if (modeTab === "documents") return subTab === "primary" ? "doc_review" : "doc_draft";
    if (modeTab === "case_analysis") return subTab === "primary" ? "case_analysis" : "revision_diff";
    return modeTab;
  };

  const executeRun = async (isFollowup = false) => {
    setErrorMsg(null);
    const backendMode = resolveBackendMode();
    if (!isFollowup && backendMode === "doc_review" && !reviewDocId) {
      setErrorMsg("Загрузите или выберите документ для проверки.");
      return;
    }
    if (!isFollowup && backendMode === "revision_diff" && (!docV1Id || !docV2Id)) {
      setErrorMsg("Выберите обе редакции документа (V1 и V2) для сравнения.");
      return;
    }
    if (!isFollowup && !prompt.trim() && backendMode !== "doc_review" && backendMode !== "revision_diff" && backendMode !== "ad_compliance") {
      setErrorMsg("Опишите задачу или вопрос.");
      return;
    }

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setRunning(true);
    setStreamingText("");
    setStatusMessage("Подготовка запроса…");

    let liveText = "";
    let latestStructured: Record<string, unknown> | null = null;
    let latestVerification: SessionMessage["verification"] = null;
    let resolvedSessionId = sessionId;

    const url = isFollowup && sessionId
      ? `/api/workflows/sessions/${sessionId}/followup`
      : `/api/workflows/${backendMode}/run`;

    const payload: Record<string, unknown> = isFollowup
      ? {
          message: followupInput.trim(),
          model_override: modelOverride || null,
          web_search_enabled: webSearchEnabled && !offlineMode,
        }
      : {
          prompt: prompt.trim(),
          folder_ids: selectedFolderIds,
          session_id: sessionId,
          model_override: modelOverride || null,
          web_search_enabled: webSearchEnabled && !offlineMode,
          document_id: reviewDocId || null,
          template_document_id: templateDocId || null,
          placeholder_values: placeholderValues,
          court_type: courtType,
          year_from: yearFrom ? Number(yearFrom) : null,
          region,
          ad_text: prompt.trim(),
          channel: adChannel,
          category: adCategory,
          landing_url: landingUrl.trim() || null,
          video_url: videoUrl.trim() || null,
          document_ids: adhocDocs.map((d) => d.id),
          use_vision: useVision,
          doc_v1_id: docV1Id || null,
          doc_v2_id: docV2Id || null,
        };

    const userText = isFollowup ? followupInput.trim() : prompt.trim() || "Запуск анализа";
    if (isFollowup) setFollowupInput("");
    setMessages((prev) => [
      ...prev,
      {
        id: `tmp-u-${Date.now()}`,
        session_id: resolvedSessionId || "tmp",
        role: "user",
        content_markdown: userText,
        citations: [],
        created_at: new Date().toISOString(),
      },
    ]);

    await streamSSE(
      url,
      payload,
      {
        onEvent: (event, data) => {
          if (event === "status") {
            setStatusMessage(String(data.message || ""));
            if (data.session_id) {
              resolvedSessionId = String(data.session_id);
              liveSessionIdRef.current = resolvedSessionId;
              setSessionId(resolvedSessionId);
            }
          } else if (event === "token") {
            liveText += String(data.text || "");
            setStreamingText(liveText);
          } else if (event === "structured") {
            latestStructured = data;
          } else if (event === "verification") {
            latestVerification = data as unknown as SessionMessage["verification"];
            onCitationsUpdate(
              (data.citations as CitationItem[]) || [],
              (data.unverified_claims as UnverifiedClaim[]) || [],
              (data.web_queries as string[]) || []
            );
          } else if (event === "error") {
            setErrorMsg(String(data.message || "Ошибка выполнения"));
          } else if (event === "done") {
            if (data.session_id) {
              resolvedSessionId = String(data.session_id);
              liveSessionIdRef.current = resolvedSessionId;
              setSessionId(resolvedSessionId);
            }
          }
        },
        onError: (err) => setErrorMsg(err),
      },
      ctrl.signal
    );

    setRunning(false);
    setStatusMessage(null);
    abortRef.current = null;

    if (resolvedSessionId) {
      try {
        const fresh = await api.getSession(resolvedSessionId);
        setMessages(fresh.messages || []);
        setStreamingText("");
        onSessionUpdated();
      } catch {
        if (liveText) {
          setMessages((prev) => [
            ...prev,
            {
              id: `tmp-a-${Date.now()}`,
              session_id: resolvedSessionId || "tmp",
              role: "assistant",
              content_markdown: liveText,
              structured_result: latestStructured,
              citations: latestVerification?.citations || [],
              verification: latestVerification,
              created_at: new Date().toISOString(),
            },
          ]);
          setStreamingText("");
        }
      }
    }
  };

  const handleStop = async () => {
    abortRef.current?.abort();
    const targetSid = liveSessionIdRef.current || sessionId;
    if (targetSid) {
      try {
        await api.stopSession(targetSid);
      } catch {
        // ignore
      }
    }
    setRunning(false);
    setStatusMessage("Генерация остановлена.");
  };

  const handleExport = async (kind: "report" | "redline" | "draft", selectedEditIds?: string[]) => {
    if (!sessionId) return;
    setExporting(true);
    try {
      await api.exportSessionDocx(sessionId, kind, selectedEditIds);
    } catch (e) {
      setErrorMsg((e as Error).message);
    } finally {
      setExporting(false);
    }
  };

  const handleSaveAdhocToFolder = async (docId: string) => {
    const target = moveTargetFolder || folders[0]?.id;
    if (!target) return;
    await api.moveDocument(docId, target);
    setAdhocDocs((prev) => prev.filter((d) => d.id !== docId));
    onSessionUpdated();
  };

  const toggleFolder = (fid: string) => {
    setSelectedFolderIds((prev) =>
      prev.includes(fid) ? prev.filter((x) => x !== fid) : [...prev, fid]
    );
  };

  const meta = MODE_META[modeTab];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="surface-card">
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h1 style={{ fontSize: 20 }}>{meta.title}</h1>
            <p style={{ margin: "4px 0 0", color: "var(--text-secondary)", fontSize: 13 }}>{meta.subtitle}</p>
          </div>
          {(modeTab === "documents" || modeTab === "case_analysis") && (
            <div className="tabs-bar">
              <button
                type="button"
                className={`tab-btn${subTab === "primary" ? " active" : ""}`}
                onClick={() => setSubTab("primary")}
              >
                {modeTab === "documents" ? "Проверить документ" : "Разбор дела"}
              </button>
              <button
                type="button"
                className={`tab-btn${subTab === "secondary" ? " active" : ""}`}
                onClick={() => setSubTab("secondary")}
              >
                {modeTab === "documents" ? "Подготовить по шаблону" : "Сравнить редакции (V1/V2)"}
              </button>
            </div>
          )}
        </div>

        {/* Mode-specific controls */}
        <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 14 }}>
          {modeTab === "documents" && subTab === "primary" && (
            <div className="field-group">
              <label className="field-label" htmlFor="review-doc-select">
                Документ для проверки и внесения правок (.docx / .pdf / .odt / .rtf / .md)
              </label>
              <select
                id="review-doc-select"
                className="select"
                value={reviewDocId}
                onChange={(e) => setReviewDocId(e.target.value)}
              >
                <option value="">— Выберите загруженный документ —</option>
                {allAvailableDocs.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.title} ({d.status})
                  </option>
                ))}
              </select>
            </div>
          )}

          {modeTab === "documents" && subTab === "secondary" && (
            <>
              <div className="field-group">
                <label className="field-label" htmlFor="template-doc-select">
                  Шаблон или образец документа из умной папки
                </label>
                <select
                  id="template-doc-select"
                  className="select"
                  value={templateDocId}
                  onChange={(e) => setTemplateDocId(e.target.value)}
                >
                  <option value="">— Без шаблона (создать с нуля) —</option>
                  {templateDocs.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.is_template ? "★ " : ""}{d.title}
                    </option>
                  ))}
                </select>
              </div>
              {placeholders.length > 0 && (
                <div className="grid-2">
                  {placeholders.map((ph) => (
                    <div key={ph} className="field-group">
                      <label className="field-label">{`{{${ph}}}`}</label>
                      <input
                        className="input"
                        placeholder="Оставьте пустым — ИИ заполнит из папки"
                        value={placeholderValues[ph] || ""}
                        onChange={(e) => setPlaceholderValues((prev) => ({ ...prev, [ph]: e.target.value }))}
                      />
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {modeTab === "case_law" && (
            <div className="grid-3">
              <div className="field-group">
                <label className="field-label">Тип суда</label>
                <select className="select" value={courtType} onChange={(e) => setCourtType(e.target.value)}>
                  <option value="any">Любые суды РФ</option>
                  <option value="arbitrazh">Арбитражные суды (АС)</option>
                  <option value="general">Суды общей юрисдикции (СОЮ)</option>
                  <option value="supreme">Верховный Суд РФ (ВС РФ)</option>
                </select>
              </div>
              <div className="field-group">
                <label className="field-label">Год от</label>
                <input
                  type="number"
                  className="input"
                  placeholder="например, 2023"
                  value={yearFrom}
                  onChange={(e) => setYearFrom(e.target.value)}
                />
              </div>
              <div className="field-group">
                <label className="field-label">Регион / округ</label>
                <input
                  className="input"
                  placeholder="Москва, СПб, Московский округ…"
                  value={region}
                  onChange={(e) => setRegion(e.target.value)}
                />
              </div>
            </div>
          )}

          {modeTab === "ad_compliance" && (
            <>
              <div className="grid-2">
                <div className="field-group">
                  <label className="field-label">Канал размещения</label>
                  <select className="select" value={adChannel} onChange={(e) => setAdChannel(e.target.value)}>
                    <option value="internet">Интернет / Telegram / соцсети (ERID)</option>
                    <option value="site">Сайт / лендинг</option>
                    <option value="outdoor">Наружная реклама / баннер</option>
                    <option value="video">Видеореклама / ТВ / онлайн-ролик</option>
                    <option value="messaging">Рассылка (SMS / e-mail / мессенджер)</option>
                  </select>
                </div>
                <div className="field-group">
                  <label className="field-label">Категория товара / услуги</label>
                  <select className="select" value={adCategory} onChange={(e) => setAdCategory(e.target.value)}>
                    <option value="general">Общая</option>
                    <option value="finance">Финансы / кредиты / вклады (ст. 28)</option>
                    <option value="medicine">Медицина / лекарства / БАД (ст. 24–25)</option>
                    <option value="real_estate">Недвижимость / ДДУ</option>
                    <option value="education">Образование и курсы</option>
                    <option value="alcohol">Алкоголь (ст. 21)</option>
                  </select>
                </div>
              </div>
              <div className="grid-2">
                <input
                  type="url"
                  className="input"
                  placeholder="URL лендинга (проверит шапку, подвал, ERID, alt)…"
                  value={landingUrl}
                  disabled={offlineMode}
                  onChange={(e) => setLandingUrl(e.target.value)}
                />
                <input
                  type="url"
                  className="input"
                  placeholder="Ссылка на рекламное видео (аудио + до 8 кадров)…"
                  value={videoUrl}
                  disabled={offlineMode}
                  onChange={(e) => setVideoUrl(e.target.value)}
                />
              </div>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                <input type="checkbox" checked={useVision} onChange={(e) => setUseVision(e.target.checked)} />
                Подключить локальную Vision-модель для осмотра макета/шрифтов (временно выгрузит чат-модель из 8 ГБ VRAM)
              </label>
            </>
          )}

          {modeTab === "case_analysis" && subTab === "secondary" && (
            <div className="grid-2">
              <div className="field-group">
                <label className="field-label">Редакция 1 (исходная)</label>
                <select className="select" value={docV1Id} onChange={(e) => setDocV1Id(e.target.value)}>
                  <option value="">— Выберите Редакцию 1 —</option>
                  {allAvailableDocs.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.title} ({d.status})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label className="field-label">Редакция 2 (новая / от контрагента)</label>
                <select className="select" value={docV2Id} onChange={(e) => setDocV2Id(e.target.value)}>
                  <option value="">— Выберите Редакцию 2 —</option>
                  {allAvailableDocs.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.title} ({d.status})
                    </option>
                  ))}
                </select>
              </div>
            </div>
          )}

          {/* Ad-hoc uploader */}
          <FileUploader
            onUploadFiles={handleUploadAdhoc}
            onAddUrl={async (url) => {
              const doc = await api.attachAdhocUrl(
                url,
                "web_url",
                liveSessionIdRef.current || sessionId,
                modeTab === "ad_compliance" ? "ad_full" : "article"
              );
              setAdhocDocs((prev) => [doc, ...prev]);
            }}
            onAddVideoUrl={async (url) => {
              const doc = await api.attachAdhocUrl(
                url,
                "video_url",
                liveSessionIdRef.current || sessionId,
                "article",
                modeTab === "ad_compliance" ? "ad_frames" : "transcript"
              );
              setAdhocDocs((prev) => [doc, ...prev]);
            }}
            compact
            offlineMode={offlineMode}
          />

          {adhocDocs.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: "var(--text-secondary)" }}>
                Прикреплённые файлы задачи (изолированы от других папок):
              </div>
              {adhocDocs.map((d) => (
                <div
                  key={d.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "6px 10px",
                    borderRadius: "var(--radius-sm)",
                    background: "var(--bg-subtle)",
                    fontSize: 12.5,
                  }}
                >
                  <span>
                    {d.title}{" "}
                    <span className={`badge ${d.status === "ready" ? "badge-ok" : d.status === "error" ? "badge-danger" : "badge-warn"}`}>
                      {d.status}
                    </span>
                  </span>
                  {folders.length > 0 && (
                    <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                      <select
                        className="select"
                        style={{ padding: "3px 6px", fontSize: 12, width: "auto" }}
                        value={moveTargetFolder || folders[0].id}
                        onChange={(e) => setMoveTargetFolder(e.target.value)}
                      >
                        {folders.map((f) => (
                          <option key={f.id} value={f.id}>
                            {f.name}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleSaveAdhocToFolder(d.id)}
                      >
                        <FolderPlus size={13} /> В папку
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Smart folder context selector */}
          {folders.length > 0 && (
            <div className="field-group">
              <div className="field-label">Подключить умные папки как базу знаний:</div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {folders.map((f) => {
                  const active = selectedFolderIds.includes(f.id);
                  return (
                    <button
                      key={f.id}
                      type="button"
                      className={`btn btn-sm${active ? " btn-primary" : ""}`}
                      onClick={() => toggleFolder(f.id)}
                    >
                      {f.name} ({f.doc_count ?? 0})
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* Main prompt box */}
          <div className="field-group">
            <label className="field-label" htmlFor="workflow-prompt">
              Описание задачи / инструкции
            </label>
            <textarea
              id="workflow-prompt"
              className="textarea"
              placeholder={meta.placeholder}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
            />
          </div>

          {/* Action bar */}
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={webSearchEnabled && !offlineMode}
                  disabled={offlineMode}
                  onChange={(e) => setWebSearchEnabled(e.target.checked)}
                />
                <Globe size={14} /> Поиск практики в интернете (обезличенно)
              </label>

              <select
                className="select"
                style={{ width: "auto", padding: "5px 10px", fontSize: 12.5 }}
                value={modelOverride}
                onChange={(e) => setModelOverride(e.target.value)}
                aria-label="Выбор модели Ollama"
              >
                <option value="">По умолчанию ({defaultModel})</option>
                {installedModels.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>

            <div style={{ display: "flex", gap: 8 }}>
              {running ? (
                <button type="button" className="btn btn-danger" onClick={() => void handleStop()}>
                  <Square size={14} /> Остановить генерацию
                </button>
              ) : (
                <button type="button" className="btn btn-primary" onClick={() => void executeRun(false)}>
                  <Play size={14} /> Запустить анализ
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      {statusMessage && (
        <div className="alert-banner alert-ok">
          <Sparkles size={15} />
          <span>{statusMessage}</span>
        </div>
      )}
      {errorMsg && <div className="alert-banner alert-danger">{errorMsg}</div>}

      {/* Conversation thread (structured results + multi-turn follow-ups) */}
      {messages.map((msg) => {
        const sr = msg.structured_result || null;
        const edits = (sr?.edits as RedlineEditItem[] | undefined) || [];
        const diffData = sr?.diff as RevisionDiffPayload | undefined;
        const docV1 = sr?.doc_v1 as { title: string } | undefined;
        const docV2 = sr?.doc_v2 as { title: string } | undefined;
        const generatedDocxName = sr?.generated_docx_name as string | undefined;
        const caseCards =
          (sr?.cases as Array<{
            case_number?: string;
            court?: string;
            date?: string;
            holding?: string;
            url?: string;
            citations?: string[];
            verification_status?: string;
          }> | undefined) || [];

        return (
          <div
            key={msg.id}
            className="surface-card"
            style={{
              background: msg.role === "user" ? "var(--bg-subtle)" : "var(--bg-surface)",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8, gap: 8 }}>
              <span className="badge badge-muted">
                {msg.role === "user" ? "Ваш запрос" : `OllamaLawyer${msg.model_name ? ` • ${msg.model_name}` : ""}`}
              </span>
              {msg.role === "assistant" && (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => navigator.clipboard?.writeText(msg.content_markdown)}
                  >
                    <Copy size={13} /> Markdown
                  </button>
                  {generatedDocxName && (
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      disabled={exporting}
                      onClick={() => void handleExport("draft")}
                    >
                      <Download size={13} /> Скачать готовый .docx
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={exporting}
                    onClick={() => void handleExport("report")}
                  >
                    <Download size={13} /> Отчёт .docx
                  </button>
                </div>
              )}
            </div>

            <MarkdownWithCitations
              content={msg.content_markdown}
              unverifiedClaims={msg.verification?.unverified_claims || []}
              activeCitationId={activeCitationId}
              onSelectCitation={(id) => {
                onCitationsUpdate(
                  msg.citations || [],
                  msg.verification?.unverified_claims || [],
                  msg.web_queries || msg.verification?.web_queries || []
                );
                onSelectCitation(id);
              }}
            />

            {caseCards.length > 0 && (
              <div style={{ marginTop: 14, display: "flex", flexDirection: "column", gap: 10 }}>
                <h3 style={{ fontSize: 15 }}>Подобранные судебные акты ({caseCards.length})</h3>
                {caseCards.map((c, idx) => (
                  <div
                    key={`${msg.id}-case-${idx}`}
                    style={{
                      padding: "12px 14px",
                      border: "1px solid var(--border-hairline)",
                      borderRadius: "var(--radius-sm)",
                      background: "var(--bg-canvas)",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                      <strong>{c.case_number || `Дело №${idx + 1}`}</strong>
                      {c.verification_status && (
                        <span
                          className={`badge ${
                            c.verification_status.includes("фрагмент") ? "badge-warn" : "badge-ok"
                          }`}
                        >
                          {c.verification_status}
                        </span>
                      )}
                    </div>
                    {(c.court || c.date) && (
                      <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 3 }}>
                        {[c.court, c.date].filter(Boolean).join(" • ")}
                      </div>
                    )}
                    {c.holding && (
                      <p style={{ margin: "6px 0 0", fontSize: 13, color: "var(--text-secondary)" }}>
                        {c.holding}
                      </p>
                    )}
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
                      {(c.citations || []).map((cid) => (
                        <button
                          key={cid}
                          type="button"
                          className={`cite-chip${activeCitationId === cid ? " active" : ""}`}
                          onClick={() => {
                            onCitationsUpdate(
                              msg.citations || [],
                              msg.verification?.unverified_claims || [],
                              msg.web_queries || msg.verification?.web_queries || []
                            );
                            onSelectCitation(cid);
                          }}
                        >
                          [{cid}]
                        </button>
                      ))}
                      {c.url && (
                        <a
                          href={c.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12.5 }}
                        >
                          <ExternalLink size={12} /> Открыть судебный акт
                        </a>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {edits.length > 0 && (
              <RedlineChecklist
                edits={edits}
                exporting={exporting}
                onExportDocx={(ids) => void handleExport("redline", ids)}
              />
            )}

            {diffData && (
              <DiffViewer
                docV1Title={docV1?.title || "Редакция 1"}
                docV2Title={docV2?.title || "Редакция 2"}
                diff={diffData}
              />
            )}
          </div>
        );
      })}

      {streamingText && (
        <div className="surface-card">
          <div style={{ marginBottom: 8 }}>
            <span className="badge badge-ok">Генерация ответа…</span>
          </div>
          <MarkdownWithCitations
            content={streamingText}
            activeCitationId={activeCitationId}
            onSelectCitation={onSelectCitation}
          />
        </div>
      )}

      {/* Multi-turn follow-up input */}
      {sessionId && !running && (
        <div className="surface-card" style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <input
            className="input"
            placeholder="Задайте уточняющий вопрос в этой же ветке (например: «смягчи формулировку в пункте 2»)…"
            value={followupInput}
            onChange={(e) => setFollowupInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && followupInput.trim()) {
                e.preventDefault();
                void executeRun(true);
              }
            }}
          />
          <button
            type="button"
            className="btn btn-primary"
            disabled={!followupInput.trim()}
            onClick={() => void executeRun(true)}
          >
            <Send size={14} /> Уточнить
          </button>
        </div>
      )}
    </div>
  );
};
