import React from "react";
import { AlertTriangle } from "lucide-react";
import type { UnverifiedClaim } from "../types";

interface Props {
  content: string;
  unverifiedClaims?: UnverifiedClaim[];
  activeCitationId: string | null;
  onSelectCitation: (id: string) => void;
}

function renderInlineText(
  text: string,
  activeCitationId: string | null,
  onSelectCitation: (id: string) => void,
  keyPrefix: string
): React.ReactNode[] {
  // Tokenize **bold** and single/grouped [S1] / [S1, S2] citation tags safely without dangerouslySetInnerHTML
  const tokens = text.split(/(\[S\d+(?:\s*,\s*S\d+)*\]|\*\*[^*]+\*\*)/g);
  return tokens.map((tok, idx) => {
    const citeGroupMatch = tok.match(/^\[(S\d+(?:\s*,\s*S\d+)*)\]$/);
    if (citeGroupMatch) {
      const ids = citeGroupMatch[1].split(/\s*,\s*/);
      return (
        <React.Fragment key={`${keyPrefix}-${idx}`}>
          {ids.map((id, cIdx) => {
            const isActive = activeCitationId === id;
            return (
              <button
                key={`${keyPrefix}-${idx}-${cIdx}`}
                type="button"
                className={`cite-chip${isActive ? " active" : ""}`}
                onClick={() => onSelectCitation(id)}
                aria-label={`Источник ${id}`}
              >
                {id}
              </button>
            );
          })}
        </React.Fragment>
      );
    }
    if (tok.startsWith("**") && tok.endsWith("**") && tok.length > 4) {
      const inner = tok.slice(2, -2);
      if (/\[S\d+/.test(inner)) {
        return (
          <strong key={`${keyPrefix}-${idx}`}>
            {renderInlineText(inner, activeCitationId, onSelectCitation, `${keyPrefix}-${idx}-b`)}
          </strong>
        );
      }
      return <strong key={`${keyPrefix}-${idx}`}>{inner}</strong>;
    }
    return <React.Fragment key={`${keyPrefix}-${idx}`}>{tok}</React.Fragment>;
  });
}

export const MarkdownWithCitations: React.FC<Props> = ({
  content,
  unverifiedClaims = [],
  activeCitationId,
  onSelectCitation,
}) => {
  const lines = content.split("\n");
  const blocks: React.ReactNode[] = [];
  let listItems: string[] = [];

  const flushList = (keyIdx: number) => {
    if (listItems.length === 0) return;
    blocks.push(
      <ul key={`ul-${keyIdx}`}>
        {listItems.map((item, liIdx) => (
          <li key={`li-${keyIdx}-${liIdx}`}>
            {renderInlineText(item, activeCitationId, onSelectCitation, `li-${keyIdx}-${liIdx}`)}
          </li>
        ))}
      </ul>
    );
    listItems = [];
  };

  lines.forEach((line, idx) => {
    const trimmed = line.trim();
    if (!trimmed) {
      flushList(idx);
      return;
    }
    if (trimmed.startsWith("- ") || trimmed.startsWith("* ")) {
      listItems.push(trimmed.slice(2));
      return;
    }
    flushList(idx);

    if (trimmed.startsWith("### ")) {
      blocks.push(
        <h3 key={`h3-${idx}`}>
          {renderInlineText(trimmed.slice(4), activeCitationId, onSelectCitation, `h3-${idx}`)}
        </h3>
      );
    } else if (trimmed.startsWith("## ")) {
      blocks.push(
        <h2 key={`h2-${idx}`}>
          {renderInlineText(trimmed.slice(3), activeCitationId, onSelectCitation, `h2-${idx}`)}
        </h2>
      );
    } else if (trimmed.startsWith("# ")) {
      blocks.push(
        <h1 key={`h1-${idx}`}>
          {renderInlineText(trimmed.slice(2), activeCitationId, onSelectCitation, `h1-${idx}`)}
        </h1>
      );
    } else {
      blocks.push(
        <p key={`p-${idx}`}>
          {renderInlineText(trimmed, activeCitationId, onSelectCitation, `p-${idx}`)}
        </p>
      );
    }
  });
  flushList(lines.length);

  return (
    <div className="legal-prose">
      {blocks}
      {unverifiedClaims.length > 0 && (
        <div className="alert-banner alert-warn" style={{ marginTop: 14 }}>
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>Требует проверки ({unverifiedClaims.length}):</strong>
            <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
              {unverifiedClaims.map((u, idx) => (
                <li key={`${u.label}-${idx}`}>
                  <code>{u.label}</code> — {u.reason}
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </div>
  );
};
