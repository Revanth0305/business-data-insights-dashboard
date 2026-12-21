import React, { useState } from "react";
import { Download, FileText, Trash2 } from "lucide-react";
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
    <div className="bento-main" style={{ alignItems: "start" }}>
      <div className="glass-card stack">
        <div className="card-title-row" style={{ marginBottom: 0 }}>
          <h2 className="card-title">Saved Reports ({reports.length})</h2>
        </div>

        {reports.length === 0 ? (
          <p className="muted" style={{ margin: 0 }}>
            No saved reports yet. Ask a question from the Dashboard and save any result as a report.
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
                  <div className="row" style={{ gap: "0.45rem" }}>
                    <FileText size={15} color="#818cf8" />
                    <strong style={{ fontSize: "0.9rem" }}>{rep.title}</strong>
                  </div>
                  <div className="row" onClick={(e) => e.stopPropagation()}>
                    <a className="btn btn-sm" href={api.reportExportUrl(rep.id, "csv")} download>
                      <Download size={13} /> CSV
                    </a>
                    <a className="btn btn-sm" href={api.reportExportUrl(rep.id, "json")} download>
                      <Download size={13} /> JSON
                    </a>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() => handleDelete(rep.id, rep.title)}
                      aria-label={`Delete ${rep.title}`}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>
                <div className="muted" style={{ fontSize: "0.78rem", marginTop: "0.3rem" }}>
                  {rep.source_name}
                  {rep.target_table ? ` (${rep.target_table})` : ""} · {new Date(rep.created_at).toLocaleString()}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {active && (
        <div className="glass-card stack">
          <div className="space-between">
            <div>
              <h3 className="card-title" style={{ fontSize: "1.05rem" }}>{active.title}</h3>
              <p className="muted" style={{ margin: "0.2rem 0 0", fontSize: "0.8rem" }}>
                "{active.question_text}" · {active.source_name}
              </p>
            </div>
            <div className="row">
              <a className="btn btn-sm" href={api.reportExportUrl(active.id, "csv")} download>
                <Download size={13} /> Export CSV
              </a>
              <a className="btn btn-sm" href={api.reportExportUrl(active.id, "json")} download>
                <Download size={13} /> Export JSON
              </a>
            </div>
          </div>

          {active.description && <p className="muted" style={{ margin: 0 }}>{active.description}</p>}
          <div className="alert alert-info">
            <strong>Summary:</strong> {active.summary}
          </div>
          {active.generated_sql && <pre className="sql-box">{active.generated_sql}</pre>}
          <ChartRenderer config={active.chart_config} rows={active.rows} sourceLabel={active.source_name} />
          {active.rows.length > 0 && (
            <div className="table-scroll" style={{ maxHeight: 320 }}>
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
