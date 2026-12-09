import React, { useState } from "react";
import { AlertTriangle } from "lucide-react";
import type { RevisionDiffPayload } from "../types";

interface Props {
  docV1Title: string;
  docV2Title: string;
  diff: RevisionDiffPayload;
}

export const DiffViewer: React.FC<Props> = ({ docV1Title, docV2Title, diff }) => {
  const [viewMode, setViewMode] = useState<"side" | "unified">("side");

  return (
    <div className="surface-card" style={{ marginTop: 14 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap", marginBottom: 12 }}>
        <div>
          <h3 style={{ fontSize: 15 }}>Сравнение редакций: {docV1Title} → {docV2Title}</h3>
          <div style={{ display: "flex", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
            <span className="badge badge-danger">Критичных: {diff.summary.high_risk_changes}</span>
            <span className="badge badge-warn">Средних: {diff.summary.medium_risk_changes}</span>
            <span className="badge badge-muted">Всего изменено блоков: {diff.summary.changed_blocks}</span>
          </div>
        </div>
        <div className="tabs-bar">
          <button
            type="button"
            className={`tab-btn${viewMode === "side" ? " active" : ""}`}
            onClick={() => setViewMode("side")}
          >
            Рядом
          </button>
          <button
            type="button"
            className={`tab-btn${viewMode === "unified" ? " active" : ""}`}
            onClick={() => setViewMode("unified")}
          >
            Единый вид
          </button>
        </div>
      </div>

      {diff.warnings.map((w, i) => (
        <div key={i} className="alert-banner alert-warn" style={{ marginBottom: 10 }}>
          <AlertTriangle size={15} />
          <span>{w}</span>
        </div>
      ))}

      {diff.changes.length === 0 ? (
        <div style={{ color: "var(--ok)", fontSize: 13 }}>Отличий между редакциями не обнаружено.</div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          {diff.changes.map((ch) => (
            <div
              key={ch.id}
              style={{
                border: `1px solid ${ch.heuristic_risk === "high" ? "var(--danger)" : "var(--border-hairline)"}`,
                borderRadius: "var(--radius-sm)",
                padding: 12,
                background: "var(--bg-canvas)",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
                <span style={{ fontFamily: "var(--font-mono)", fontSize: 12, fontWeight: 600 }}>
                  {ch.id} • {ch.change_type}
                </span>
                <span className={`badge ${ch.heuristic_risk === "high" ? "badge-danger" : ch.heuristic_risk === "medium" ? "badge-warn" : "badge-muted"}`}>
                  Риск: {ch.heuristic_risk}
                </span>
              </div>

              {ch.risk_reasons.length > 0 && (
                <div style={{ fontSize: 12, color: ch.heuristic_risk === "high" ? "var(--danger)" : "var(--text-secondary)", marginBottom: 8 }}>
                  {ch.risk_reasons.join(" • ")}
                </div>
              )}

              {viewMode === "side" ? (
                <div className="diff-grid">
                  <div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)", marginBottom: 4 }}>
                      Было ({docV1Title})
                    </div>
                    <div style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>
                      {ch.old_text || <em style={{ color: "var(--text-muted)" }}>(отсутствовало)</em>}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)", marginBottom: 4 }}>
                      Стало ({docV2Title})
                    </div>
                    <div style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>
                      {ch.new_text || <em style={{ color: "var(--text-muted)" }}>(удалено)</em>}
                    </div>
                  </div>
                </div>
              ) : (
                <div style={{ fontSize: 13, lineHeight: 1.65, whiteSpace: "pre-wrap" }}>
                  {ch.word_diff.map((tok, i) => {
                    if (tok.op === "delete") return <span key={i} className="diff-del">{tok.text}</span>;
                    if (tok.op === "insert") return <span key={i} className="diff-ins">{tok.text}</span>;
                    return <React.Fragment key={i}>{tok.text}</React.Fragment>;
                  })}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
