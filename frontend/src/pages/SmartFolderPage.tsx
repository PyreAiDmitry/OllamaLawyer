import React, { useEffect, useRef, useState } from "react";
import {
  Copy,
  Download,
  FileArchive,
  Globe,
  Pencil,
  RefreshCw,
  Send,
  Share2,
  Square,
  Star,
  Trash2,
} from "lucide-react";
import { api, streamSSE } from "../api/client";
import { FileUploader } from "../components/FileUploader";
import { MarkdownWithCitations } from "../components/MarkdownWithCitations";
import type {
  CitationItem,
  DocumentRecord,
  ShareLinkRecord,
  SmartFolder,
  UnverifiedClaim,
} from "../types";

interface Props {
  folderId: string;
  offlineMode: boolean;
  lanIps: string[];
  serverPort: number;
  lanEnabled: boolean;
  onFoldersChanged: () => void;
  onFolderDeleted?: () => void;
  onCitationsUpdate: (citations: CitationItem[], unverified: UnverifiedClaim[], webQueries: string[]) => void;
  activeCitationId: string | null;
  onSelectCitation: (id: string) => void;
}

export const SmartFolderPage: React.FC<Props> = ({
  folderId,
  offlineMode,
  lanIps,
  serverPort,
  lanEnabled,
  onFoldersChanged,
  onFolderDeleted,
  onCitationsUpdate,
  activeCitationId,
  onSelectCitation,
}) => {
  const [folder, setFolder] = useState<SmartFolder | null>(null);
  const [notesDraft, setNotesDraft] = useState("");
  const notesDirtyRef = useRef(false);
  const [savingNotes, setSavingNotes] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);

  // Q&A state
  const [question, setQuestion] = useState("");
  const [qaAnswer, setQaAnswer] = useState("");
  const [qaUnverified, setQaUnverified] = useState<UnverifiedClaim[]>([]);
  const [qaRunning, setQaRunning] = useState(false);
  const [qaWebSearch, setQaWebSearch] = useState(!offlineMode);
  const [qaSessionId, setQaSessionId] = useState<string | null>(null);
  const [qaExporting, setQaExporting] = useState(false);
  const qaSessionRef = useRef<string | null>(null);
  const qaAbortRef = useRef<AbortController | null>(null);

  // Native <dialog> LAN Share modal (Modern Web Guidance)
  const shareDialogRef = useRef<HTMLDialogElement>(null);
  const [shareLevel, setShareLevel] = useState<"read" | "qa">("qa");
  const [shareAllowDl, setShareAllowDl] = useState(false);
  const [selectedLanIp, setSelectedLanIp] = useState(lanIps[0] || "127.0.0.1");
  const [newlyCreatedLink, setNewlyCreatedLink] = useState<ShareLinkRecord | null>(null);
  const importRef = useRef<HTMLInputElement>(null);

  const loadFolder = async (syncNotes = false) => {
    try {
      const data = await api.getFolder(folderId);
      setFolder(data);
      if (syncNotes || !notesDirtyRef.current) {
        setNotesDraft(data.notes_markdown || "");
        notesDirtyRef.current = false;
      }
    } catch (e) {
      setPageError((e as Error).message || "Не удалось загрузить умную папку.");
    }
  };

  useEffect(() => {
    notesDirtyRef.current = false;
    setPageError(null);
    setQaAnswer("");
    setQaUnverified([]);
    setQaSessionId(null);
    qaSessionRef.current = null;
    void loadFolder(true);
  }, [folderId]);

  useEffect(() => {
    if (lanIps.length > 0) setSelectedLanIp(lanIps[0]);
  }, [lanIps]);

  // Poll indexing status without overwriting unsaved notes edits (I2)
  useEffect(() => {
    const docs = folder?.documents || [];
    if (!docs.some((d) => d.status === "queued" || d.status === "processing")) return;
    const t = setInterval(() => void loadFolder(false), 1500);
    return () => clearInterval(t);
  }, [folder]);

  if (!folder) {
    return (
      <div className="surface-card">
        {pageError ? <div className="alert-banner alert-danger">{pageError}</div> : "Загрузка умной папки…"}
      </div>
    );
  }

  const handleUpload = async (files: File[]) => {
    setPageError(null);
    try {
      for (const f of files) {
        await api.uploadToFolder(folderId, f);
      }
      await loadFolder(false);
      onFoldersChanged();
    } catch (e) {
      setPageError((e as Error).message || "Ошибка загрузки файла.");
    }
  };

  const handleSaveNotes = async () => {
    setSavingNotes(true);
    setPageError(null);
    try {
      await api.updateFolder(folderId, { notes_markdown: notesDraft });
      notesDirtyRef.current = false;
      await loadFolder(true);
    } catch (e) {
      setPageError((e as Error).message || "Не удалось сохранить заметки.");
    } finally {
      setSavingNotes(false);
    }
  };

  const handleRenameFolder = async () => {
    const nextName = window.prompt("Новое название умной папки:", folder.name);
    if (!nextName || !nextName.trim() || nextName.trim() === folder.name) return;
    setPageError(null);
    try {
      await api.updateFolder(folderId, { name: nextName.trim() });
      await loadFolder(false);
      onFoldersChanged();
    } catch (e) {
      setPageError((e as Error).message || "Не удалось переименовать папку.");
    }
  };

  const handleDeleteFolder = async () => {
    if (!window.confirm(`Удалить умную папку «${folder.name}» и все загруженные в неё файлы?`)) return;
    setPageError(null);
    try {
      await api.deleteFolder(folderId);
      onFoldersChanged();
      onFolderDeleted?.();
    } catch (e) {
      setPageError((e as Error).message || "Не удалось удалить папку.");
    }
  };

  const handleAskFolder = async () => {
    if (!question.trim()) return;
    const ctrl = new AbortController();
    qaAbortRef.current = ctrl;
    setQaRunning(true);
    setPageError(null);
    setQaAnswer("");
    setQaUnverified([]);
    setQaSessionId(null);
    qaSessionRef.current = null;
    let acc = "";
    try {
      await streamSSE(
        "/api/workflows/smart_folder_qa/run",
        {
          folder_id: folderId,
          prompt: question.trim(),
          web_search_enabled: qaWebSearch && !offlineMode,
        },
        {
          onEvent: (ev, data) => {
            if (ev === "status" && data.session_id) {
              const sid = String(data.session_id);
              qaSessionRef.current = sid;
              setQaSessionId(sid);
            } else if (ev === "token") {
              acc += String(data.text || "");
              setQaAnswer(acc);
            } else if (ev === "verification") {
              setQaUnverified((data.unverified_claims as UnverifiedClaim[]) || []);
              onCitationsUpdate(
                (data.citations as CitationItem[]) || [],
                (data.unverified_claims as UnverifiedClaim[]) || [],
                (data.web_queries as string[]) || []
              );
            } else if (ev === "error") {
              setPageError(String(data.message || "Ошибка при обращении к модели."));
            } else if (ev === "done" && data.session_id) {
              const sid = String(data.session_id);
              qaSessionRef.current = sid;
              setQaSessionId(sid);
              onFoldersChanged();
            }
          },
          onError: (err) => setPageError(err),
        },
        ctrl.signal
      );
    } catch (e) {
      setPageError((e as Error).message || "Не удалось выполнить вопрос по папке.");
    } finally {
      qaAbortRef.current = null;
      setQaRunning(false);
    }
  };

  const handleStopQa = async () => {
    qaAbortRef.current?.abort();
    const sid = qaSessionRef.current || qaSessionId;
    if (sid) {
      try {
        await api.stopSession(sid);
      } catch {
        // ignore
      }
    }
    setQaRunning(false);
  };

  const handleExportQaDocx = async () => {
    const sid = qaSessionRef.current || qaSessionId;
    if (!sid) return;
    setQaExporting(true);
    setPageError(null);
    try {
      await api.exportSessionDocx(sid, "report");
    } catch (e) {
      setPageError((e as Error).message || "Не удалось выгрузить .docx.");
    } finally {
      setQaExporting(false);
    }
  };

  const handleCreateShare = async () => {
    setPageError(null);
    try {
      const link = await api.createShareLink(folderId, {
        access_level: shareLevel,
        allow_file_download: shareAllowDl,
      });
      setNewlyCreatedLink(link);
      await loadFolder(false);
    } catch (e) {
      setPageError((e as Error).message || "Не удалось создать ссылку доступа.");
    }
  };

  const docs: DocumentRecord[] = folder.documents || [];
  const shares: ShareLinkRecord[] = folder.share_links || [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {pageError && <div className="alert-banner alert-danger">{pageError}</div>}

      <div className="surface-card">
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h1 style={{ fontSize: 20 }}>{folder.name}</h1>
            {folder.description && (
              <p style={{ margin: "4px 0 0", color: "var(--text-secondary)", fontSize: 13 }}>{folder.description}</p>
            )}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="btn btn-sm" onClick={() => void handleRenameFolder()}>
              <Pencil size={13} /> Переименовать
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setNewlyCreatedLink(null);
                shareDialogRef.current?.showModal();
              }}
            >
              <Share2 size={14} /> Совместный доступ (LAN)
            </button>
            <a className="btn btn-sm" href={`/api/folders/${folderId}/export`} download>
              <Download size={14} /> Экспорт .olawpkg.zip
            </a>
            <button type="button" className="btn btn-sm" onClick={() => importRef.current?.click()}>
              <FileArchive size={14} /> Импорт пакета
            </button>
            <button type="button" className="btn btn-sm btn-danger" onClick={() => void handleDeleteFolder()}>
              <Trash2 size={13} /> Удалить папку
            </button>
            <input
              ref={importRef}
              type="file"
              accept=".zip"
              style={{ display: "none" }}
              onChange={async (e) => {
                const file = e.target.files?.[0];
                if (!file) return;
                setPageError(null);
                try {
                  await api.importFolderPkg(file);
                  onFoldersChanged();
                } catch (err) {
                  setPageError((err as Error).message || "Ошибка импорта архива .olawpkg.zip.");
                } finally {
                  e.target.value = "";
                }
              }}
            />
          </div>
        </div>

        <div style={{ marginTop: 14 }}>
          <FileUploader
            onUploadFiles={handleUpload}
            onAddUrl={async (url) => {
              setPageError(null);
              try {
                await api.addUrlToFolder(folderId, url);
                await loadFolder(false);
              } catch (e) {
                setPageError((e as Error).message || "Не удалось добавить URL.");
              }
            }}
            onAddVideoUrl={async (url) => {
              setPageError(null);
              try {
                await api.addVideoUrlToFolder(folderId, url);
                await loadFolder(false);
              } catch (e) {
                setPageError((e as Error).message || "Не удалось добавить ссылку на видео.");
              }
            }}
            offlineMode={offlineMode}
          />
        </div>
      </div>

      {/* Documents responsive table */}
      <div className="surface-card">
        <h2 style={{ fontSize: 16, marginBottom: 10 }}>Документы и материалы ({docs.length})</h2>
        {docs.length === 0 ? (
          <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
            Загрузите договоры, PDF, таблицы, презентации, сканы, аудио, видео или добавьте ссылки выше.
          </div>
        ) : (
          <div tabIndex={0} role="region" aria-label="Документы умной папки" className="table-wrapper">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Название</th>
                  <th>Тип</th>
                  <th>Статус</th>
                  <th>Шаблон</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody>
                {docs.map((d) => (
                  <tr key={d.id}>
                    <th>{d.title}</th>
                    <td>{d.source_type}</td>
                    <td>
                      <span
                        className={`badge ${
                          d.status === "ready" ? "badge-ok" : d.status === "error" ? "badge-danger" : "badge-warn"
                        }`}
                      >
                        {d.status}
                      </span>
                      {d.error_message && (
                        <div style={{ fontSize: 11.5, color: "var(--danger)", marginTop: 4 }}>{d.error_message}</div>
                      )}
                    </td>
                    <td>
                      <button
                        type="button"
                        className={`btn btn-sm${d.is_template ? " btn-primary" : ""}`}
                        onClick={async () => {
                          await api.patchDocument(d.id, { is_template: !d.is_template });
                          await loadFolder(false);
                        }}
                        title="Использовать как шаблон в Режиме 2"
                      >
                        <Star size={12} /> {d.is_template ? "Шаблон" : "Обычный"}
                      </button>
                    </td>
                    <td>
                      <div style={{ display: "flex", gap: 6 }}>
                        {d.status === "error" && (
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={async () => {
                              await api.retryDocument(d.id);
                              await loadFolder(false);
                            }}
                          >
                            <RefreshCw size={12} /> Повторить
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn btn-sm btn-ghost"
                          onClick={async () => {
                            await api.deleteDocument(d.id);
                            await loadFolder(false);
                            onFoldersChanged();
                          }}
                          aria-label={`Удалить ${d.title}`}
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Folder Notes */}
      <div className="surface-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
          <h2 style={{ fontSize: 16 }}>Заметки к папке (включаются в контекст и экспорт)</h2>
          <button type="button" className="btn btn-sm btn-primary" disabled={savingNotes} onClick={() => void handleSaveNotes()}>
            {savingNotes ? "Сохраняю…" : "Сохранить заметки"}
          </button>
        </div>
        <textarea
          className="textarea"
          style={{ minHeight: 80 }}
          placeholder="Ключевые реквизиты, договорённости, сроки, контакты…"
          value={notesDraft}
          onChange={(e) => {
            notesDirtyRef.current = true;
            setNotesDraft(e.target.value);
          }}
        />
      </div>

      {/* Direct Q&A over Smart Folder */}
      <div className="surface-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
          <h2 style={{ fontSize: 16 }}>Вопрос или подготовка материала по этой папке</h2>
          <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12.5 }}>
            <input
              type="checkbox"
              checked={qaWebSearch && !offlineMode}
              disabled={offlineMode}
              onChange={(e) => setQaWebSearch(e.target.checked)}
            />
            <Globe size={13} /> Поиск практики в сети
          </label>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <input
            className="input"
            placeholder="Например: какие сроки оплаты и штрафы указаны в документах этой папки?"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !qaRunning) void handleAskFolder();
            }}
          />
          {qaRunning ? (
            <button type="button" className="btn btn-danger" onClick={() => void handleStopQa()}>
              <Square size={14} /> Остановить
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-primary"
              disabled={!question.trim()}
              onClick={() => void handleAskFolder()}
            >
              <Send size={14} /> Спросить
            </button>
          )}
        </div>
        {qaAnswer && (
          <div style={{ marginTop: 14 }}>
            <div style={{ display: "flex", gap: 6, justifyContent: "flex-end", marginBottom: 8 }}>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => navigator.clipboard?.writeText(qaAnswer)}
              >
                <Copy size={13} /> Markdown
              </button>
              {qaSessionId && !qaRunning && (
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={qaExporting}
                  onClick={() => void handleExportQaDocx()}
                >
                  <Download size={13} /> Отчёт .docx
                </button>
              )}
            </div>
            <MarkdownWithCitations
              content={qaAnswer}
              unverifiedClaims={qaUnverified}
              activeCitationId={activeCitationId}
              onSelectCitation={onSelectCitation}
            />
          </div>
        )}
      </div>

      {/* Native <dialog> for LAN sharing (no role="dialog" or aria-modal per Modern Web Guidance) */}
      <dialog ref={shareDialogRef} aria-labelledby="share-dialog-title">
        <h1 id="share-dialog-title" style={{ fontSize: 18, marginBottom: 8 }}>
          Совместный доступ к папке «{folder.name}»
        </h1>
        {!lanEnabled && (
          <div className="alert-banner alert-warn" style={{ marginBottom: 12 }}>
            Доступ в локальной сети (LAN) сейчас выключен в «Настройках». Включите его и перезапустите сервер, чтобы коллеги могли открыть ссылку со своих устройств.
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="grid-2">
            <div className="field-group">
              <label className="field-label">Права коллеги</label>
              <select className="select" value={shareLevel} onChange={(e) => setShareLevel(e.target.value as "read" | "qa")}>
                <option value="read">Только просмотр и чтение</option>
                <option value="qa">Чтение + вопросы к папке (без веб-поиска)</option>
              </select>
            </div>
            <div className="field-group">
              <label className="field-label">Локальный IP этого ПК</label>
              <select className="select" value={selectedLanIp} onChange={(e) => setSelectedLanIp(e.target.value)}>
                {(lanIps.length > 0 ? lanIps : ["127.0.0.1"]).map((ip) => (
                  <option key={ip} value={ip}>
                    {ip}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <label style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 13 }}>
            <input type="checkbox" checked={shareAllowDl} onChange={(e) => setShareAllowDl(e.target.checked)} />
            Разрешить скачивание оригинальных файлов
          </label>

          <button type="button" className="btn btn-primary" onClick={() => void handleCreateShare()}>
            Создать новую ссылку доступа
          </button>

          {newlyCreatedLink?.raw_token && (
            <div className="alert-banner alert-ok" style={{ flexDirection: "column" }}>
              <strong>Ссылка создана (показывается один раз — скопируйте сейчас):</strong>
              <code style={{ wordBreak: "break-all" }}>
                {`http://${selectedLanIp}:${serverPort}/shared/${newlyCreatedLink.raw_token}`}
              </code>
            </div>
          )}

          {shares.length > 0 && (
            <div>
              <div className="field-label" style={{ marginBottom: 6 }}>Активные и прошлые ссылки ({shares.length})</div>
              {shares.map((s) => (
                <div
                  key={s.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    padding: "6px 0",
                    borderBottom: "1px solid var(--border-hairline)",
                    fontSize: 12.5,
                  }}
                >
                  <span>
                    Права: <strong>{s.access_level}</strong> • {s.revoked_at ? "Отозвана" : "Активна"}
                  </span>
                  {!s.revoked_at && (
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={async () => {
                        await api.revokeShareLink(s.id);
                        await loadFolder(false);
                      }}
                    >
                      Отозвать
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <form method="dialog" style={{ marginTop: 16, display: "flex", justifyContent: "flex-end" }}>
          <button type="submit" className="btn">
            Закрыть
          </button>
        </form>
      </dialog>
    </div>
  );
};
