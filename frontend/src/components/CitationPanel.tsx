import React from "react";
import { AlertTriangle, BookOpen, CheckCircle2, ExternalLink, FileText, Globe, Search, Video } from "lucide-react";
import type { CitationItem, UnverifiedClaim } from "../types";

interface Props {
  citations: CitationItem[];
  unverifiedClaims: UnverifiedClaim[];
  webQueries: string[];
  activeCitationId: string | null;
  onSelectCitation: (id: string) => void;
  onOpenDocument?: (docId: string) => void;
  mobileOpen?: boolean;
  onCloseMobile?: () => void;
}

const ORIGIN_LABELS: Record<string, string> = {
  local_doc: "Локальный документ",
  web_search: "Интернет-поиск РФ",
  web_url: "Веб-страница",
  video_url: "Видео-ссылка",
  builtin_reference: "Справочный чек-лист РФ",
};

export const CitationPanel: React.FC<Props> = ({
  citations,
  unverifiedClaims,
  webQueries,
  activeCitationId,
  onSelectCitation,
  onOpenDocument,
  mobileOpen = false,
  onCloseMobile,
}) => {
  const iconForOrigin = (origin: string) => {
    if (origin === "web_search" || origin === "web_url") return <Globe size={13} />;
    if (origin === "video_url") return <Video size={13} />;
    if (origin === "builtin_reference") return <BookOpen size={13} />;
    return <FileText size={13} />;
  };

  return (
    <aside className={`citation-panel-aside${mobileOpen ? " mobile-open" : ""}`} aria-label="Источники и цитаты">
      <div className="citation-panel-header">
        <div>
          <h2 style={{ fontSize: 15 }}>Источники и цитаты</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Дословные фрагменты для проверки выводов
          </div>
        </div>
        {onCloseMobile && mobileOpen && (
          <button type="button" className="btn btn-sm btn-ghost" onClick={onCloseMobile}>
            Закрыть
          </button>
        )}
      </div>

      <div className="citation-panel-body">
        {citations.length === 0 ? (
          <div style={{ color: "var(--text-muted)", fontSize: 13, padding: "12px 4px" }}>
            После запуска анализа здесь появятся дословные цитаты, страницы, таймкоды и ссылки на судебные акты рядом с выводами.
          </div>
        ) : (
          citations.map((c) => {
            const isActive = activeCitationId === c.id;
            return (
              <div
                key={c.id}
                className={`citation-card${isActive ? " active" : ""}`}
                onClick={() => onSelectCitation(c.id)}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                  <span className="cite-chip" style={{ margin: 0 }}>
                    {c.id}
                  </span>
                  <span className={`badge ${c.verified && !c.warning ? "badge-ok" : "badge-warn"}`}>
                    {c.verified && !c.warning ? <CheckCircle2 size={12} /> : <AlertTriangle size={12} />}
                    {ORIGIN_LABELS[c.origin] || c.origin}
                  </span>
                </div>

                <div style={{ fontWeight: 600, fontSize: 13, marginTop: 8, display: "flex", alignItems: "center", gap: 5 }}>
                  {iconForOrigin(c.origin)}
                  <span>{c.title}</span>
                </div>
                {c.locator && (
                  <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 2 }}>{c.locator}</div>
                )}

                {c.source_deleted && (
                  <div className="badge badge-danger" style={{ marginTop: 6 }}>
                    Исходный файл удалён (сохранён снимок цитаты)
                  </div>
                )}
                {c.warning && (
                  <div style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 6 }}>{c.warning}</div>
                )}

                <blockquote className="citation-quote">{c.quote}</blockquote>

                <div style={{ display: "flex", gap: 10, marginTop: 8, flexWrap: "wrap" }}>
                  {c.url && (
                    <a
                      href={c.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{ fontSize: 12, display: "inline-flex", alignItems: "center", gap: 4 }}
                      onClick={(e) => e.stopPropagation()}
                    >
                      Открыть источник <ExternalLink size={12} />
                    </a>
                  )}
                  {c.document_id && !c.source_deleted && onOpenDocument && (
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      style={{ padding: "2px 6px", fontSize: 12 }}
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenDocument(c.document_id!);
                      }}
                    >
                      Просмотр документа
                    </button>
                  )}
                </div>
              </div>
            );
          })
        )}

        {unverifiedClaims.length > 0 && (
          <div className="citation-card" style={{ borderColor: "var(--warn)" }}>
            <div style={{ fontWeight: 600, fontSize: 12.5, color: "var(--warn)", display: "flex", alignItems: "center", gap: 5 }}>
              <AlertTriangle size={14} /> Требуют проверки ({unverifiedClaims.length})
            </div>
            <ul style={{ margin: "6px 0 0", paddingLeft: 16, fontSize: 12, color: "var(--text-secondary)" }}>
              {unverifiedClaims.map((u, i) => (
                <li key={i}>
                  <strong>{u.label}</strong>: {u.reason}
                </li>
              ))}
            </ul>
          </div>
        )}

        {webQueries.length > 0 && (
          <details className="citation-card">
            <summary style={{ cursor: "pointer", fontSize: 12.5, fontWeight: 600, display: "flex", alignItems: "center", gap: 6 }}>
              <Search size={13} /> Отправленные поисковые запросы ({webQueries.length})
            </summary>
            <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 6 }}>
              Аудит приватности: запросы обезличены перед отправкой.
            </div>
            <ul style={{ margin: "6px 0 0", paddingLeft: 16, fontSize: 12, fontFamily: "var(--font-mono)" }}>
              {webQueries.map((q, i) => (
                <li key={i} style={{ marginBottom: 4, wordBreak: "break-word" }}>
                  {q}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </aside>
  );
};
