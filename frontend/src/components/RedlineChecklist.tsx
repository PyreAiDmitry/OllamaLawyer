import React, { useEffect, useState } from "react";
import { Download } from "lucide-react";
import type { RedlineEditItem } from "../types";

interface Props {
  edits: RedlineEditItem[];
  exporting: boolean;
  onExportDocx: (selectedEditIds: string[]) => void;
}

export const RedlineChecklist: React.FC<Props> = ({ edits, exporting, onExportDocx }) => {
  const [selected, setSelected] = useState<Set<string>>(() => new Set(edits.map((e) => e.id)));

  useEffect(() => {
    setSelected(new Set(edits.map((e) => e.id)));
  }, [edits]);

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  if (edits.length === 0) return null;

  const riskBadgeClass = (level: string) => {
    if (level === "high") return "badge badge-danger";
    if (level === "medium") return "badge badge-warn";
    return "badge badge-muted";
  };

  return (
    <div className="surface-card" style={{ marginTop: 14 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap", marginBottom: 12 }}>
        <div>
          <h3 style={{ fontSize: 15 }}>Предложенные правки для Word (Track Changes)</h3>
          <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
            Снимите галочки с ненужных правок перед выгрузкой файла .docx
          </div>
        </div>
        <button
          type="button"
          className="btn btn-primary"
          disabled={exporting || selected.size === 0}
          onClick={() => onExportDocx(Array.from(selected))}
        >
          <Download size={15} />
          {exporting ? "Формирую .docx…" : `Скачать .docx с правками (${selected.size})`}
        </button>
      </div>

      <div tabIndex={0} role="region" aria-label="Список предлагаемых правок" className="table-wrapper">
        <table className="data-table">
          <thead>
            <tr>
              <th style={{ width: 38 }}>Вкл</th>
              <th>Пункт / Риск</th>
              <th>Исходный фрагмент</th>
              <th>Предлагаемая редакция</th>
              <th>Обоснование</th>
            </tr>
          </thead>
          <tbody>
            {edits.map((e) => (
              <tr key={e.id}>
                <td>
                  <input
                    type="checkbox"
                    checked={selected.has(e.id)}
                    onChange={() => toggle(e.id)}
                    aria-label={`Включить правку ${e.id}`}
                  />
                </td>
                <td>
                  <div style={{ fontFamily: "var(--font-mono)", fontSize: 12 }}>{e.anchor_id || e.id}</div>
                  <span className={riskBadgeClass(e.risk_level)} style={{ marginTop: 4 }}>
                    {e.risk_level}
                  </span>
                </td>
                <td style={{ color: "var(--danger)" }}>{e.target_quote || "—"}</td>
                <td style={{ color: "var(--ok)", fontWeight: 500 }}>
                  {e.comment_only ? "(Только комментарий на полях)" : e.replacement_text || "—"}
                </td>
                <td>
                  <div>{e.comment}</div>
                  {e.legal_basis && (
                    <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 4 }}>
                      Основание: {e.legal_basis}
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};
