import React, { useEffect, useState } from "react";
import { Download, FileText, Lock, Send } from "lucide-react";
import { streamSSE } from "../api/client";
import { CitationPanel } from "../components/CitationPanel";
import { MarkdownWithCitations } from "../components/MarkdownWithCitations";
import type { CitationItem, DocumentRecord, UnverifiedClaim } from "../types";

interface Props {
  token: string;
}

interface SharedPayload {
  folder: {
    id: string;
    name: string;
    description: string;
    tags: string[];
    notes_markdown: string;
  };
  documents: DocumentRecord[];
  access_level: "read" | "qa";
  allow_file_download: boolean;
  expires_at: string | null;
}

export const SharedFolderView: React.FC<Props> = ({ token }) => {
  const [data, setData] = useState<SharedPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [qaError, setQaError] = useState<string | null>(null);
  const [selectedDocText, setSelectedDocText] = useState<{ title: string; chunks: Array<{ locator: string; content: string }> } | null>(null);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [citations, setCitations] = useState<CitationItem[]>([]);
  const [unverified, setUnverified] = useState<UnverifiedClaim[]>([]);
  const [activeCite, setActiveCite] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);

  useEffect(() => {
    fetch(`/api/shared/${encodeURIComponent(token)}`)
      .then(async (resp) => {
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || "Ссылка недоступна");
        }
        return (await resp.json()) as SharedPayload;
      })
      .then(setData)
      .catch((e) => setError((e as Error).message));
  }, [token]);

  const openDocument = async (docId: string) => {
    const resp = await fetch(`/api/shared/${encodeURIComponent(token)}/documents/${docId}`);
    if (resp.ok) {
      const payload = await resp.json();
      setSelectedDocText({ title: payload.title, chunks: payload.chunks || [] });
    }
  };

  const askGuest = async () => {
    if (!question.trim()) return;
    setAsking(true);
    setQaError(null);
    setAnswer("");
    let acc = "";
    try {
      await streamSSE(
        `/api/shared/${encodeURIComponent(token)}/qa`,
        { question: question.trim() },
        {
          onEvent: (ev, d) => {
            if (ev === "token") {
              acc += String(d.text || "");
              setAnswer(acc);
            } else if (ev === "verification") {
              setCitations((d.citations as CitationItem[]) || []);
              setUnverified((d.unverified_claims as UnverifiedClaim[]) || []);
            } else if (ev === "error") {
              setQaError(String(d.message || "Не удалось получить ответ."));
            }
          },
          onError: (e) => setQaError(e),
        }
      );
    } catch (e) {
      setQaError((e as Error).message || "Не удалось выполнить запрос.");
    } finally {
      setAsking(false);
    }
  };

  if (error) {
    return (
      <div style={{ maxWidth: 640, margin: "60px auto", padding: 20 }}>
        <div className="alert-banner alert-danger">{error}</div>
      </div>
    );
  }

  if (!data) {
    return <div style={{ padding: 32 }}>Загрузка общей умной папки…</div>;
  }

  return (
    <div className="shared-shell">
      <main style={{ padding: "22px 28px", display: "flex", flexDirection: "column", gap: 16 }}>
        <div className="alert-banner alert-ok">
          <Lock size={15} />
          <span>
            <strong>Гостевой доступ к умной папке (LAN)</strong> — отображается только эта папка, веб-поиск отключён, переписка не сохраняется на ПК владельца.
          </span>
        </div>

        <div className="surface-card">
          <h1 style={{ fontSize: 22 }}>{data.folder.name}</h1>
          {data.folder.description && (
            <p style={{ margin: "6px 0 0", color: "var(--text-secondary)" }}>{data.folder.description}</p>
          )}
          {data.folder.notes_markdown && (
            <div style={{ marginTop: 12, paddingTop: 12, borderTop: "1px solid var(--border-hairline)" }}>
              <div className="field-label" style={{ marginBottom: 4 }}>Заметки папки</div>
              <div style={{ whiteSpace: "pre-wrap", fontSize: 13 }}>{data.folder.notes_markdown}</div>
            </div>
          )}
        </div>

        <div className="surface-card">
          <h2 style={{ fontSize: 16, marginBottom: 10 }}>Документы ({data.documents.length})</h2>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {data.documents.map((d) => (
              <div
                key={d.id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  padding: "8px 10px",
                  border: "1px solid var(--border-hairline)",
                  borderRadius: "var(--radius-sm)",
                }}
              >
                <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                  <FileText size={14} /> {d.title}
                </span>
                <div style={{ display: "flex", gap: 8 }}>
                  <button type="button" className="btn btn-sm" onClick={() => void openDocument(d.id)}>
                    Читать текст
                  </button>
                  {data.allow_file_download && (
                    <a
                      className="btn btn-sm"
                      href={`/api/shared/${encodeURIComponent(token)}/documents/${d.id}?download=true`}
                    >
                      <Download size={13} /> Скачать
                    </a>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>

        {selectedDocText && (
          <div className="surface-card">
            <h3 style={{ fontSize: 15, marginBottom: 8 }}>{selectedDocText.title}</h3>
            {selectedDocText.chunks.map((c, i) => (
              <div key={i} style={{ marginBottom: 10 }}>
                <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{c.locator}</div>
                <div style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>{c.content}</div>
              </div>
            ))}
          </div>
        )}

        {data.access_level === "qa" && (
          <div className="surface-card">
            <h2 style={{ fontSize: 16, marginBottom: 10 }}>Задать вопрос по документам этой папки</h2>
            <div style={{ display: "flex", gap: 8 }}>
              <input
                className="input"
                placeholder="Ваш вопрос по материалам папки…"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !asking) void askGuest();
                }}
              />
              <button
                type="button"
                className="btn btn-primary"
                disabled={asking || !question.trim()}
                onClick={() => void askGuest()}
              >
                <Send size={14} /> {asking ? "Ищу…" : "Спросить"}
              </button>
            </div>
            {qaError && (
              <div className="alert-banner alert-danger" style={{ marginTop: 10 }}>
                {qaError}
              </div>
            )}
            {answer && (
              <div style={{ marginTop: 14 }}>
                <MarkdownWithCitations
                  content={answer}
                  unverifiedClaims={unverified}
                  activeCitationId={activeCite}
                  onSelectCitation={setActiveCite}
                />
              </div>
            )}
          </div>
        )}
      </main>

      <CitationPanel
        citations={citations}
        unverifiedClaims={unverified}
        webQueries={[]}
        activeCitationId={activeCite}
        onSelectCitation={setActiveCite}
      />
    </div>
  );
};
