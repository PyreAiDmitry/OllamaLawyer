import type {
  AppSettingsPayload,
  DocumentRecord,
  ModelsStatusPayload,
  SessionSummary,
  ShareLinkRecord,
  SmartFolder,
  TestOllamaResult,
} from "../types";

export interface SSECallbacks {
  onEvent: (event: string, data: Record<string, unknown>) => void;
  onError?: (err: string) => void;
}

async function jsonRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      msg = err.detail || err.message || msg;
    } catch {
      // keep status text
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

export async function streamSSE(
  url: string,
  body: Record<string, unknown>,
  callbacks: SSECallbacks,
  signal?: AbortSignal
): Promise<void> {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });

  if (!resp.ok || !resp.body) {
    let msg = `Ошибка сервера (${resp.status})`;
    try {
      const err = await resp.json();
      msg = err.detail || msg;
    } catch {
      // ignore
    }
    callbacks.onError?.(msg);
    return;
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const block of blocks) {
        if (!block.trim()) continue;
        let eventName = "message";
        const dataLines: string[] = [];
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLines.push(line.slice(5).trim());
          }
        }
        if (dataLines.length > 0) {
          try {
            const parsed = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;
            callbacks.onEvent(eventName, parsed);
          } catch {
            // skip malformed frame
          }
        }
      }
    }
  } catch (err) {
    if ((err as Error).name !== "AbortError") {
      callbacks.onError?.((err as Error).message || "Соединение прервано");
    }
  }
}

export const api = {
  // Smart folders
  listFolders: () => jsonRequest<SmartFolder[]>("/api/folders"),
  createFolder: (payload: { name: string; description?: string; tags?: string[]; notes_markdown?: string }) =>
    jsonRequest<SmartFolder>("/api/folders", { method: "POST", body: JSON.stringify(payload) }),
  getFolder: (id: string) => jsonRequest<SmartFolder>(`/api/folders/${id}`),
  updateFolder: (id: string, payload: Partial<Pick<SmartFolder, "name" | "description" | "tags" | "notes_markdown">>) =>
    jsonRequest<SmartFolder>(`/api/folders/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteFolder: (id: string) => jsonRequest<{ deleted: boolean }>(`/api/folders/${id}`, { method: "DELETE" }),

  uploadToFolder: async (folderId: string, file: File, isTemplate = false, htmlMode = "article"): Promise<DocumentRecord> => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("is_template", String(isTemplate));
    fd.append("html_mode", htmlMode);
    const resp = await fetch(`/api/folders/${folderId}/upload`, { method: "POST", body: fd });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Ошибка загрузки (${resp.status})`);
    }
    return (await resp.json()) as DocumentRecord;
  },

  uploadAdhoc: async (file: File, sessionId?: string | null, htmlMode = "article"): Promise<DocumentRecord> => {
    const fd = new FormData();
    fd.append("file", file);
    if (sessionId) fd.append("session_id", sessionId);
    fd.append("html_mode", htmlMode);
    const resp = await fetch("/api/workflows/sessions/adhoc-upload", { method: "POST", body: fd });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Ошибка загрузки (${resp.status})`);
    }
    return (await resp.json()) as DocumentRecord;
  },

  attachAdhocUrl: (
    url: string,
    sourceType: "web_url" | "video_url" = "web_url",
    sessionId?: string | null,
    htmlMode = "article",
    videoMode = "transcript"
  ) =>
    jsonRequest<DocumentRecord>(
      sessionId ? `/api/workflows/sessions/${sessionId}/attach-url` : "/api/workflows/sessions/adhoc-url",
      {
        method: "POST",
        body: JSON.stringify({
          url,
          source_type: sourceType,
          html_mode: htmlMode,
          video_mode: videoMode,
        }),
      }
    ),

  addUrlToFolder: (folderId: string, url: string, htmlMode = "article") =>
    jsonRequest<DocumentRecord>(`/api/folders/${folderId}/url`, {
      method: "POST",
      body: JSON.stringify({ url, html_mode: htmlMode }),
    }),

  addVideoUrlToFolder: (folderId: string, url: string, videoMode = "transcript") =>
    jsonRequest<DocumentRecord>(`/api/folders/${folderId}/video-url`, {
      method: "POST",
      body: JSON.stringify({ url, video_mode: videoMode }),
    }),

  patchDocument: (docId: string, payload: { is_template?: boolean; title?: string }) =>
    jsonRequest<DocumentRecord>(`/api/folders/documents/${docId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  retryDocument: (docId: string) =>
    jsonRequest<DocumentRecord>(`/api/folders/documents/${docId}/retry`, { method: "POST" }),

  moveDocument: (docId: string, targetFolderId: string) =>
    jsonRequest<DocumentRecord>(`/api/folders/documents/${docId}/move`, {
      method: "POST",
      body: JSON.stringify({ target_folder_id: targetFolderId }),
    }),

  deleteDocument: (docId: string) =>
    jsonRequest<{ deleted: boolean }>(`/api/folders/documents/${docId}`, { method: "DELETE" }),

  getPlaceholders: (folderId: string, docId: string) =>
    jsonRequest<{ document_id: string; title: string; placeholders: string[] }>(
      `/api/folders/${folderId || "any"}/documents/${docId}/placeholders`
    ),

  getDocumentContent: (docId: string) =>
    jsonRequest<{ document: DocumentRecord; chunks: Array<{ id: number; locator: string; content: string }> }>(
      `/api/folders/documents/${docId}/content`
    ),

  importFolderPkg: async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch("/api/folders/import", { method: "POST", body: fd });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Ошибка импорта (${resp.status})`);
    }
    return resp.json();
  },

  createShareLink: (folderId: string, payload: { access_level: "read" | "qa"; allow_file_download: boolean; expires_at?: string | null }) =>
    jsonRequest<ShareLinkRecord>(`/api/folders/${folderId}/shares`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  revokeShareLink: (linkId: string) =>
    jsonRequest<{ revoked: boolean }>(`/api/folders/shares/${linkId}`, { method: "DELETE" }),

  triggerReindex: () => jsonRequest<{ queued: boolean; embedding_model: string }>("/api/folders/reindex", { method: "POST" }),

  // Sessions & workflows
  listSessions: (mode?: string) =>
    jsonRequest<SessionSummary[]>(mode ? `/api/sessions?mode=${encodeURIComponent(mode)}` : "/api/sessions"),
  getSession: (id: string) => jsonRequest<SessionSummary>(`/api/sessions/${id}`),
  renameSession: (id: string, title: string) =>
    jsonRequest<SessionSummary>(`/api/sessions/${id}`, { method: "PATCH", body: JSON.stringify({ title }) }),
  deleteSession: (id: string) => jsonRequest<{ deleted: boolean }>(`/api/sessions/${id}`, { method: "DELETE" }),
  stopSession: (id: string) => jsonRequest<{ cancelled: boolean }>(`/api/workflows/sessions/${id}/stop`, { method: "POST" }),

  exportSessionDocx: async (sessionId: string, kind: "report" | "redline" | "draft", selectedEditIds?: string[]) => {
    const resp = await fetch(`/api/workflows/sessions/${sessionId}/export-docx`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, selected_edit_ids: selectedEditIds }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Ошибка экспорта (${resp.status})`);
    }
    const blob = await resp.blob();
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = `${kind}_${sessionId.slice(0, 8)}.docx`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(dlUrl);
  },

  // Settings & models
  getSettings: () => jsonRequest<AppSettingsPayload>("/api/settings"),
  patchSettings: (patch: Record<string, unknown>) =>
    jsonRequest<{ settings: AppSettingsPayload["settings"]; restart_required: boolean }>("/api/settings", {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  restartServer: () => jsonRequest<{ restarting: boolean; message?: string }>("/api/settings/restart", { method: "POST" }),
  testOllama: (ollamaUrl: string) =>
    jsonRequest<TestOllamaResult>("/api/settings/test-ollama", {
      method: "POST",
      body: JSON.stringify({ ollama_url: ollamaUrl }),
    }),
  getModels: () => jsonRequest<ModelsStatusPayload>("/api/models"),
};
