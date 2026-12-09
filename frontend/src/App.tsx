import React, { useEffect, useState } from "react";
import { BookOpen, Menu } from "lucide-react";
import { api } from "./api/client";
import { CitationPanel } from "./components/CitationPanel";
import { ActiveNav, Sidebar } from "./components/Sidebar";
import { SettingsPage } from "./pages/SettingsPage";
import { SharedFolderView } from "./pages/SharedFolderView";
import { SmartFolderPage } from "./pages/SmartFolderPage";
import { WorkflowWorkspace, WorkspaceModeTab } from "./pages/WorkflowWorkspace";
import type {
  AppSettingsPayload,
  CitationItem,
  ModelsStatusPayload,
  SessionSummary,
  SmartFolder,
  UnverifiedClaim,
} from "./types";

function mapSessionModeToTab(mode: string): WorkspaceModeTab {
  if (mode === "doc_review" || mode === "doc_draft") return "documents";
  if (mode === "case_law") return "case_law";
  if (mode === "ad_compliance") return "ad_compliance";
  if (mode === "case_analysis" || mode === "revision_diff") return "case_analysis";
  return "legal_position";
}

export const App: React.FC = () => {
  // Detect isolated LAN guest path /shared/<token>
  const sharedMatch = window.location.pathname.match(/^\/shared\/([^/]+)/);
  if (sharedMatch) {
    return <SharedFolderView token={decodeURIComponent(sharedMatch[1])} />;
  }

  const [activeNav, setActiveNav] = useState<ActiveNav>({ kind: "mode", mode: "legal_position" });
  const [folders, setFolders] = useState<SmartFolder[]>([]);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [loadedSession, setLoadedSession] = useState<SessionSummary | null>(null);
  const [settingsPayload, setSettingsPayload] = useState<AppSettingsPayload | null>(null);
  const [modelsStatus, setModelsStatus] = useState<ModelsStatusPayload | null>(null);

  // Synchronized right-hand Citation Panel state
  const [citations, setCitations] = useState<CitationItem[]>([]);
  const [unverifiedClaims, setUnverifiedClaims] = useState<UnverifiedClaim[]>([]);
  const [webQueries, setWebQueries] = useState<string[]>([]);
  const [activeCitationId, setActiveCitationId] = useState<string | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [mobileCiteOpen, setMobileCiteOpen] = useState(false);
  const [previewDoc, setPreviewDoc] = useState<{ title: string; chunks: Array<{ locator: string; content: string }> } | null>(null);

  const refreshAll = async () => {
    try {
      const [f, s, st, m] = await Promise.all([
        api.listFolders(),
        api.listSessions(),
        api.getSettings(),
        api.getModels(),
      ]);
      setFolders(f);
      setSessions(s);
      setSettingsPayload(st);
      setModelsStatus(m);
    } catch {
      // keep existing state on transient error
    }
  };

  useEffect(() => {
    void refreshAll();
  }, []);

  const handleSelectNav = async (nav: ActiveNav) => {
    setActiveNav(nav);
    if (nav.kind === "session") {
      try {
        const full = await api.getSession(nav.sessionId);
        setLoadedSession(full);
      } catch {
        setLoadedSession(null);
      }
    } else {
      setLoadedSession(null);
    }
  };

  const handleCreateFolder = async () => {
    const name = window.prompt("Название новой умной папки:", "Новое дело");
    if (!name || !name.trim()) return;
    const created = await api.createFolder({ name: name.trim() });
    await refreshAll();
    setActiveNav({ kind: "folder", folderId: created.id });
  };

  const handleOpenDocumentPreview = async (docId: string) => {
    try {
      const res = await api.getDocumentContent(docId);
      setPreviewDoc({ title: res.document.title, chunks: res.chunks });
    } catch {
      // ignore
    }
  };

  const showRightPanel = activeNav.kind !== "settings";
  const offlineMode = Boolean(settingsPayload?.settings.offline_mode);
  const defaultModel = settingsPayload?.settings.default_model || "qwen2.5:7b";
  const installedModels = (modelsStatus?.installed || []).map((m) => m.name);

  return (
    <div className={`app-shell${showRightPanel ? "" : " no-right-panel"}`}>
      <Sidebar
        activeNav={activeNav}
        onSelectNav={(nav) => void handleSelectNav(nav)}
        folders={folders}
        sessions={sessions}
        modelsStatus={modelsStatus}
        activeModelName={defaultModel}
        offlineMode={offlineMode}
        onCreateFolder={() => void handleCreateFolder()}
        onDeleteSession={async (id) => {
          await api.deleteSession(id);
          if (activeNav.kind === "session" && activeNav.sessionId === id) {
            setActiveNav({ kind: "mode", mode: "legal_position" });
            setLoadedSession(null);
          }
          await refreshAll();
        }}
        mobileOpen={mobileNavOpen}
        onCloseMobile={() => setMobileNavOpen(false)}
      />

      <main className="workspace-main">
        <header className="workspace-topbar">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => setMobileNavOpen(true)}
              aria-label="Открыть меню"
            >
              <Menu size={16} />
            </button>
            <span style={{ fontSize: 13, color: "var(--text-secondary)" }}>
              Личный локальный ИИ помощник-юрист • Право РФ • Данные хранятся только на вашем ПК
            </span>
          </div>
          {showRightPanel && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setMobileCiteOpen((v) => !v)}
            >
              <BookOpen size={14} /> Источники ({citations.length})
            </button>
          )}
        </header>

        <div className="workspace-body">
          {previewDoc && (
            <div className="surface-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                <strong>Просмотр документа: {previewDoc.title}</strong>
                <button type="button" className="btn btn-sm" onClick={() => setPreviewDoc(null)}>
                  Закрыть
                </button>
              </div>
              <div style={{ maxHeight: 280, overflowY: "auto", fontSize: 13 }}>
                {previewDoc.chunks.map((c, i) => (
                  <div key={i} style={{ marginBottom: 10 }}>
                    <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{c.locator}</div>
                    <div style={{ whiteSpace: "pre-wrap" }}>{c.content}</div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {activeNav.kind === "mode" && (
            <WorkflowWorkspace
              modeTab={activeNav.mode}
              existingSession={null}
              folders={folders}
              offlineMode={offlineMode}
              installedModels={installedModels}
              defaultModel={defaultModel}
              onSessionUpdated={() => void refreshAll()}
              onCitationsUpdate={(c, u, q) => {
                setCitations(c);
                setUnverifiedClaims(u);
                setWebQueries(q);
              }}
              activeCitationId={activeCitationId}
              onSelectCitation={setActiveCitationId}
            />
          )}

          {activeNav.kind === "session" && loadedSession && (
            <WorkflowWorkspace
              modeTab={mapSessionModeToTab(loadedSession.mode)}
              existingSession={loadedSession}
              folders={folders}
              offlineMode={offlineMode}
              installedModels={installedModels}
              defaultModel={defaultModel}
              onSessionUpdated={() => void refreshAll()}
              onCitationsUpdate={(c, u, q) => {
                setCitations(c);
                setUnverifiedClaims(u);
                setWebQueries(q);
              }}
              activeCitationId={activeCitationId}
              onSelectCitation={setActiveCitationId}
            />
          )}

          {activeNav.kind === "folder" && (
            <SmartFolderPage
              folderId={activeNav.folderId}
              offlineMode={offlineMode}
              lanIps={settingsPayload?.lan_ips || []}
              serverPort={settingsPayload?.port || 8000}
              lanEnabled={Boolean(settingsPayload?.settings.lan_enabled)}
              onFoldersChanged={() => void refreshAll()}
              onFolderDeleted={() => {
                setActiveNav({ kind: "mode", mode: "legal_position" });
                void refreshAll();
              }}
              onCitationsUpdate={(c, u, q) => {
                setCitations(c);
                setUnverifiedClaims(u);
                setWebQueries(q);
              }}
              activeCitationId={activeCitationId}
              onSelectCitation={setActiveCitationId}
            />
          )}

          {activeNav.kind === "settings" && (
            <SettingsPage
              settingsPayload={settingsPayload}
              modelsStatus={modelsStatus}
              onRefresh={refreshAll}
            />
          )}
        </div>
      </main>

      {showRightPanel && (
        <CitationPanel
          citations={citations}
          unverifiedClaims={unverifiedClaims}
          webQueries={webQueries}
          activeCitationId={activeCitationId}
          onSelectCitation={setActiveCitationId}
          onOpenDocument={(id) => void handleOpenDocumentPreview(id)}
          mobileOpen={mobileCiteOpen}
          onCloseMobile={() => setMobileCiteOpen(false)}
        />
      )}
    </div>
  );
};
