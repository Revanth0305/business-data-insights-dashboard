import React, { useState } from "react";
import { Download, Trash2 } from "lucide-react";
import { api } from "../api";
import type { SavedReport } from "../types";
import { ChartRenderer } from "./ChartRenderer";

interface Props {
  reports: SavedReport[];
  onReportsChanged: () => Promise<void>;
}

export const ReportsPanel: React.FC<Props> = ({ reports, onReportsChanged }) => {
  const [selectedId, setSelectedId] = useState<string | null>(reports[0]?.id ?? null);
  const active = reports.find((r) => r.id === selectedId) || reports[0] || null;

  async function handleDelete(id: string, title: string) {
    if (!window.confirm(`Delete saved report '${title}'?`)) return;
    await api.deleteReport(id);
    if (selectedId === id) setSelectedId(null);
    await onReportsChanged();
  }

  return (
    <div className="stack">
      <div className="card stack">
        <h2 style={{ margin: 0 }}>Saved Reports ({reports.length})</h2>
        {reports.length === 0 ? (
          <p className="muted" style={{ margin: 0 }}>
            No saved reports yet. Ask a question in "Inspect & Ask" and click "Save Report".
          </p>
        ) : (
          <div className="stack">
            {reports.map((rep) => (
              <div
                key={rep.id}
                tabIndex={0}
                role="button"
                onClick={() => setSelectedId(rep.id)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    setSelectedId(rep.id);
                  }
                }}
                className={`source-item ${active?.id === rep.id ? "selected" : ""}`}
              >
                <div className="space-between">
                  <strong>{rep.title}</strong>
                  <div className="row" onClick={(e) => e.stopPropagation()}>
                    <a
                      className="btn btn-sm"
                      href={api.reportExportUrl(rep.id, "csv")}
                      download
                    >
                      <Download size={13} /> CSV
                    </a>
                    <a
                      className="btn btn-sm"
                      href={api.reportExportUrl(rep.id, "json")}
                      download
                    >
                      <Download size={13} /> JSON
                    </a>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() => handleDelete(rep.id, rep.title)}
                    >
                      <Trash2 size={13} /> Delete
                    </button>
                  </div>
                </div>
                <div className="muted" style={{ fontSize: "0.84rem", marginTop: "0.25rem" }}>
                  Source: {rep.source_name}
                  {rep.target_table ? ` (${rep.target_table})` : ""} • Saved{" "}
                  {new Date(rep.created_at).toLocaleString()}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {active && (
        <div className="card stack">
          <div className="space-between">
            <div>
              <h3 style={{ margin: 0 }}>{active.title}</h3>
              <p className="muted" style={{ margin: "0.2rem 0 0" }}>
                Question: "{active.question_text}" • Source: {active.source_name}
              </p>
            </div>
          </div>
          {active.description && <p style={{ margin: 0 }}>{active.description}</p>}
          <div className="alert alert-info">
            <strong>Summary:</strong> {active.summary}
          </div>
          {active.generated_sql && <pre className="sql-box">{active.generated_sql}</pre>}
          <ChartRenderer
            config={active.chart_config}
            rows={active.rows}
            sourceLabel={active.source_name}
          />
          {active.rows.length > 0 && (
            <div className="table-scroll" style={{ maxHeight: 340 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    {active.columns.map((c) => (
                      <th key={c}>{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {active.rows.map((row, idx) => (
                    <tr key={idx}>
                      {active.columns.map((c) => (
                        <td key={c}>{row[c] === null || row[c] === undefined ? "—" : String(row[c])}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
