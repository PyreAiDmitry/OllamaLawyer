import React from "react";
import {
  Briefcase,
  FileCheck2,
  FolderKanban,
  Gavel,
  History,
  Megaphone,
  Plus,
  Scale,
  Settings,
  Trash2,
} from "lucide-react";
import type { ModelsStatusPayload, SessionSummary, SmartFolder } from "../types";

export type ActiveNav =
  | { kind: "mode"; mode: "legal_position" | "documents" | "case_law" | "ad_compliance" | "case_analysis" }
  | { kind: "folder"; folderId: string }
  | { kind: "session"; sessionId: string }
  | { kind: "settings" };

interface Props {
  activeNav: ActiveNav;
  onSelectNav: (nav: ActiveNav) => void;
  folders: SmartFolder[];
  sessions: SessionSummary[];
  modelsStatus: ModelsStatusPayload | null;
  activeModelName: string;
  offlineMode: boolean;
  onCreateFolder: () => void;
  onDeleteSession: (id: string) => void;
  mobileOpen?: boolean;
  onCloseMobile?: () => void;
}

const MODES = [
  { id: "legal_position" as const, label: "Правовая позиция", icon: Scale },
  { id: "documents" as const, label: "Документы и правки", icon: FileCheck2 },
  { id: "case_law" as const, label: "Судебная практика", icon: Gavel },
  { id: "ad_compliance" as const, label: "Проверка рекламы", icon: Megaphone },
  { id: "case_analysis" as const, label: "Разбор дела и сравнение", icon: Briefcase },
];

export const Sidebar: React.FC<Props> = ({
  activeNav,
  onSelectNav,
  folders,
  sessions,
  modelsStatus,
  activeModelName,
  offlineMode,
  onCreateFolder,
  onDeleteSession,
  mobileOpen = false,
  onCloseMobile,
}) => {
  const select = (nav: ActiveNav) => {
    onSelectNav(nav);
    onCloseMobile?.();
  };

  return (
    <nav className={`sidebar-nav${mobileOpen ? " mobile-open" : ""}`} aria-label="Основная навигация">
      <div className="sidebar-header">
        <div className="brand-title">
          <div className="brand-mark">
            <Scale size={17} />
          </div>
          <div>
            <div className="brand-name">OllamaLawyer</div>
            <div className="brand-sub">Локальный ИИ-юрист РФ</div>
          </div>
        </div>
        {onCloseMobile && mobileOpen && (
          <button type="button" className="btn btn-sm btn-ghost" onClick={onCloseMobile}>
            ✕
          </button>
        )}
      </div>

      <div className="sidebar-scroll">
        <div>
          <div className="nav-section-label">Правовые сценарии</div>
          <ul className="nav-list">
            {MODES.map((m) => {
              const Icon = m.icon;
              const isActive = activeNav.kind === "mode" && activeNav.mode === m.id;
              return (
                <li key={m.id}>
                  <button
                    type="button"
                    className={`nav-item-btn${isActive ? " active" : ""}`}
                    onClick={() => select({ kind: "mode", mode: m.id })}
                  >
                    <Icon size={16} />
                    <span className="nav-item-text">{m.label}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>

        <div>
          <div className="nav-section-label">
            <span>Умные папки</span>
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              style={{ padding: "2px 6px" }}
              onClick={onCreateFolder}
              title="Создать умную папку"
            >
              <Plus size={14} />
            </button>
          </div>
          <ul className="nav-list">
            {folders.length === 0 ? (
              <li style={{ fontSize: 12, color: "var(--text-muted)", padding: "4px 10px" }}>
                Папок пока нет — нажмите «+»
              </li>
            ) : (
              folders.map((f) => {
                const isActive = activeNav.kind === "folder" && activeNav.folderId === f.id;
                return (
                  <li key={f.id}>
                    <button
                      type="button"
                      className={`nav-item-btn${isActive ? " active" : ""}`}
                      onClick={() => select({ kind: "folder", folderId: f.id })}
                    >
                      <FolderKanban size={15} />
                      <span className="nav-item-text">{f.name}</span>
                      <span className="badge badge-muted" style={{ fontSize: 10.5, padding: "0 6px" }}>
                        {f.doc_count ?? 0}
                      </span>
                    </button>
                  </li>
                );
              })
            )}
          </ul>
        </div>

        <div>
          <div className="nav-section-label">
            <span>История разборов</span>
            <History size={13} />
          </div>
          <ul className="nav-list">
            {sessions.slice(0, 15).map((s) => {
              const isActive = activeNav.kind === "session" && activeNav.sessionId === s.id;
              return (
                <li key={s.id} style={{ display: "flex", alignItems: "center", gap: 2 }}>
                  <button
                    type="button"
                    className={`nav-item-btn${isActive ? " active" : ""}`}
                    style={{ flex: 1, minWidth: 0 }}
                    onClick={() => select({ kind: "session", sessionId: s.id })}
                    title={s.title}
                  >
                    <span className="nav-item-text" style={{ fontSize: 12.5 }}>
                      {s.title}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    style={{ padding: 4 }}
                    onClick={() => onDeleteSession(s.id)}
                    aria-label={`Удалить сессию ${s.title}`}
                  >
                    <Trash2 size={12} />
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      </div>

      <div className="sidebar-footer">
        <div className="status-row">
          <span>
            <span
              className={`status-dot ${
                modelsStatus === null ? "" : modelsStatus.health.reachable ? "ok" : "err"
              }`}
            />
            {modelsStatus === null
              ? "Ollama: проверка…"
              : `Ollama ${modelsStatus.health.reachable ? `v${modelsStatus.health.version || "ok"}` : "недоступна"}`}
          </span>
          {offlineMode && <span className="badge badge-warn">Офлайн</span>}
        </div>
        {(modelsStatus?.ollama_url || modelsStatus?.health.url) && (
          <div
            style={{
              fontSize: 11,
              color: "var(--text-muted)",
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
            title={modelsStatus?.ollama_url || modelsStatus?.health.url || ""}
          >
            Сервер:{" "}
            <code>
              {(modelsStatus?.ollama_url || modelsStatus?.health.url || "").replace(/^https?:\/\//, "")}
            </code>
          </div>
        )}
        <div style={{ fontSize: 11.5, color: "var(--text-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          Модель: <strong>{activeModelName}</strong>
        </div>
        <button
          type="button"
          className={`nav-item-btn${activeNav.kind === "settings" ? " active" : ""}`}
          style={{ padding: "7px 8px" }}
          onClick={() => select({ kind: "settings" })}
        >
          <Settings size={15} />
          <span>Настройки и модели</span>
        </button>
      </div>
    </nav>
  );
};
