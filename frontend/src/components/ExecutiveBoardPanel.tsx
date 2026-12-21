import React from "react";
import { Download, LayoutGrid, PinOff, Printer } from "lucide-react";
import { api } from "../api";
import type { SavedReport } from "../types";
import { ChartRenderer } from "./ChartRenderer";

interface Props {
  reports: SavedReport[];
  onReportsChanged: () => Promise<void>;
  onGoToReports: () => void;
}

export const ExecutiveBoardPanel: React.FC<Props> = ({
  reports,
  onReportsChanged,
  onGoToReports,
}) => {
  const pinned = reports.filter((r) => r.is_pinned);

  async function handleUnpin(rep: SavedReport) {
    await api.updateReportPin(rep.id, false);
    await onReportsChanged();
  }

  return (
    <div className="stack">
      <div className="glass-card card-aurora-indigo space-between">
        <div>
          <div className="row" style={{ gap: "0.5rem" }}>
            <LayoutGrid size={18} color="#818cf8" />
            <h2 className="card-title" style={{ margin: 0, fontSize: "1.08rem" }}>
              Pinned Executive Board ({pinned.length})
            </h2>
          </div>
          <p className="muted" style={{ margin: "0.2rem 0 0", fontSize: "0.82rem" }}>
            Combine your key Saved Reports into one multi-chart view and export a formatted HTML/PDF executive briefing.
          </p>
        </div>

        <div className="row">
          <a
            className="btn btn-primary btn-sm"
            href={api.executiveBriefingUrl()}
            target="_blank"
            rel="noreferrer"
          >
            <Download size={14} /> Export Executive Briefing (HTML / PDF)
          </a>
          <button type="button" className="btn btn-sm" onClick={() => window.print()}>
            <Printer size={14} /> Print View
          </button>
        </div>
      </div>

      {pinned.length === 0 ? (
        <div className="glass-card stack" style={{ padding: "1.8rem", alignItems: "flex-start" }}>
          <h3 className="card-title">No Pinned Reports Yet</h3>
          <p className="muted" style={{ margin: 0 }}>
            Open <strong>Saved Reports</strong> and click <strong>Pin to Board</strong> on your most important charts and insights to arrange them here.
          </p>
          <button type="button" className="btn btn-primary btn-sm" onClick={onGoToReports}>
            Browse Saved Reports
          </button>
        </div>
      ) : (
        <div className="grid-2" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(420px, 1fr))", gap: "1rem" }}>
          {pinned.map((rep) => (
            <div key={rep.id} className="glass-card stack">
              <div className="space-between">
                <div>
                  <strong style={{ fontSize: "0.98rem" }}>{rep.title}</strong>
                  <div className="muted" style={{ fontSize: "0.77rem" }}>
                    {rep.source_name} · "{rep.question_text}"
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => handleUnpin(rep)}
                  title="Unpin from Executive Board"
                >
                  <PinOff size={13} /> Unpin
                </button>
              </div>
              <div className="alert alert-info" style={{ fontSize: "0.82rem", padding: "0.55rem 0.75rem" }}>
                {rep.summary}
              </div>
              <ChartRenderer config={rep.chart_config} rows={rep.rows} height={240} />
              {rep.rows.length > 0 && (
                <div className="table-scroll" style={{ maxHeight: 200 }}>
                  <table className="data-table">
                    <thead>
                      <tr>
                        {rep.columns.map((c) => (
                          <th key={c}>{c}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {rep.rows.slice(0, 8).map((row, idx) => (
                        <tr key={idx}>
                          {rep.columns.map((c) => (
                            <td key={c}>{row[c] === null || row[c] === undefined ? "—" : String(row[c])}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
