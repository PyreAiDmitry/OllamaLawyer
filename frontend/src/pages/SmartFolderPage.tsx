import React, { useEffect, useRef, useState } from "react";
import {
  Download,
  FileArchive,
  RefreshCw,
  Send,
  Share2,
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
  onCitationsUpdate,
  activeCitationId,
  onSelectCitation,
}) => {
  const [folder, setFolder] = useState<SmartFolder | null>(null);
  const [notesDraft, setNotesDraft] = useState("");
  const [savingNotes, setSavingNotes] = useState(false);

  // Q&A state
  const [question, setQuestion] = useState("");
  const [qaAnswer, setQaAnswer] = useState("");
  const [qaUnverified, setQaUnverified] = useState<UnverifiedClaim[]>([]);
  const [qaRunning, setQaRunning] = useState(false);

  // Native <dialog> LAN Share modal (Modern Web Guidance)
  const shareDialogRef = useRef<HTMLDialogElement>(null);
  const [shareLevel, setShareLevel] = useState<"read" | "qa">("qa");
  const [shareAllowDl, setShareAllowDl] = useState(false);
  const [selectedLanIp, setSelectedLanIp] = useState(lanIps[0] || "127.0.0.1");
  const [newlyCreatedLink, setNewlyCreatedLink] = useState<ShareLinkRecord | null>(null);
  const importRef = useRef<HTMLInputElement>(null);

  const loadFolder = async () => {
    const data = await api.getFolder(folderId);
    setFolder(data);
    setNotesDraft(data.notes_markdown || "");
  };

  useEffect(() => {
    void loadFolder();
  }, [folderId]);

  useEffect(() => {
    if (lanIps.length > 0) setSelectedLanIp(lanIps[0]);
  }, [lanIps]);

  // Poll indexing status if any document is queued/processing
  useEffect(() => {
    const docs = folder?.documents || [];
    if (!docs.some((d) => d.status === "queued" || d.status === "processing")) return;
    const t = setInterval(() => void loadFolder(), 1500);
    return () => clearInterval(t);
  }, [folder]);

  if (!folder) {
    return <div className="surface-card">Загрузка умной папки…</div>;
  }

  const handleUpload = async (files: File[]) => {
    for (const f of files) {
      await api.uploadToFolder(folderId, f);
    }
    await loadFolder();
    onFoldersChanged();
  };

  const handleSaveNotes = async () => {
    setSavingNotes(true);
    try {
      await api.updateFolder(folderId, { notes_markdown: notesDraft });
      await loadFolder();
    } finally {
      setSavingNotes(false);
    }
  };

  const handleAskFolder = async () => {
    if (!question.trim()) return;
    setQaRunning(true);
    setQaAnswer("");
    let acc = "";
    await streamSSE(
      "/api/workflows/smart_folder_qa/run",
      {
        folder_id: folderId,
        prompt: question.trim(),
        web_search_enabled: !offlineMode,
      },
      {
        onEvent: (ev, data) => {
          if (ev === "token") {
            acc += String(data.text || "");
            setQaAnswer(acc);
          } else if (ev === "verification") {
            setQaUnverified((data.unverified_claims as UnverifiedClaim[]) || []);
            onCitationsUpdate(
              (data.citations as CitationItem[]) || [],
              (data.unverified_claims as UnverifiedClaim[]) || [],
              (data.web_queries as string[]) || []
            );
          }
        },
      }
    );
    setQaRunning(false);
  };

  const handleCreateShare = async () => {
    const link = await api.createShareLink(folderId, {
      access_level: shareLevel,
      allow_file_download: shareAllowDl,
    });
    setNewlyCreatedLink(link);
    await loadFolder();
  };

  const docs: DocumentRecord[] = folder.documents || [];
  const shares: ShareLinkRecord[] = folder.share_links || [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="surface-card">
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h1 style={{ fontSize: 20 }}>{folder.name}</h1>
            {folder.description && (
              <p style={{ margin: "4px 0 0", color: "var(--text-secondary)", fontSize: 13 }}>{folder.description}</p>
            )}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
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
            <input
              ref={importRef}
              type="file"
              accept=".zip"
              style={{ display: "none" }}
              onChange={async (e) => {
                const file = e.target.files?.[0];
                if (!file) return;
                await api.importFolderPkg(file);
                onFoldersChanged();
                e.target.value = "";
              }}
            />
          </div>
        </div>

        <div style={{ marginTop: 14 }}>
          <FileUploader
            onUploadFiles={handleUpload}
            onAddUrl={async (url) => {
              await api.addUrlToFolder(folderId, url);
              await loadFolder();
            }}
            onAddVideoUrl={async (url) => {
              await api.addVideoUrlToFolder(folderId, url);
              await loadFolder();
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
                          await loadFolder();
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
                              await loadFolder();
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
                            await loadFolder();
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
          onChange={(e) => setNotesDraft(e.target.value)}
        />
      </div>

      {/* Direct Q&A over Smart Folder */}
      <div className="surface-card">
        <h2 style={{ fontSize: 16, marginBottom: 10 }}>Вопрос или подготовка материала по этой папке</h2>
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
          <button
            type="button"
            className="btn btn-primary"
            disabled={qaRunning || !question.trim()}
            onClick={() => void handleAskFolder()}
          >
            <Send size={14} /> {qaRunning ? "Думаю…" : "Спросить"}
          </button>
        </div>
        {qaAnswer && (
          <div style={{ marginTop: 14 }}>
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
                        await loadFolder();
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
