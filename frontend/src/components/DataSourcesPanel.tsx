import React, { useState } from "react";
import { Database, RefreshCw, Trash2, Upload } from "lucide-react";
import { api } from "../api";
import type { DataSource } from "../types";

interface Props {
  sources: DataSource[];
  selectedSourceId: string | null;
  onSelectSource: (id: string) => void;
  onSourcesChanged: () => Promise<void>;
  onJobCreated?: () => void;
}

export const DataSourcesPanel: React.FC<Props> = ({
  sources,
  selectedSourceId,
  onSelectSource,
  onSourcesChanged,
  onJobCreated,
}) => {
  const [mode, setMode] = useState<"upload" | "postgres">("upload");
  const [file, setFile] = useState<File | null>(null);
  const [datasetName, setDatasetName] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ kind: "error" | "info"; text: string } | null>(null);

  const [pgName, setPgName] = useState("");
  const [pgHost, setPgHost] = useState("localhost");
  const [pgPort, setPgPort] = useState("5432");
  const [pgDatabase, setPgDatabase] = useState("");
  const [pgUsername, setPgUsername] = useState("");
  const [pgPassword, setPgPassword] = useState("");
  const [pgSslmode, setPgSslmode] = useState("prefer");
  const [pgSchemas, setPgSchemas] = useState("public");

  async function handleUpload(e: React.FormEvent) {
    e.preventDefault();
    if (!file) {
      setFeedback({ kind: "error", text: "Please choose a CSV, Excel (.xlsx/.xls), or JSON file." });
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const res = await api.uploadFile(file, datasetName);
      setFile(null);
      setDatasetName("");
      await onSourcesChanged();
      onSelectSource(res.source.id);
      onJobCreated?.();
      setFeedback({
        kind: "info",
        text: `Uploaded '${res.source.name}'. Job status: ${res.job.status}.`,
      });
    } catch (err) {
      setFeedback({ kind: "error", text: err instanceof Error ? err.message : "Upload failed." });
    } finally {
      setBusy(false);
    }
  }

  async function handlePostgresConnect(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setFeedback(null);
    try {
      const schemas = pgSchemas
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await api.connectPostgres({
        name: pgName.trim(),
        host: pgHost.trim(),
        port: Number(pgPort) || 5432,
        database: pgDatabase.trim(),
        username: pgUsername.trim(),
        password: pgPassword,
        sslmode: pgSslmode,
        allowed_schemas: schemas.length ? schemas : ["public"],
        allowed_tables: [],
      });
      setPgPassword("");
      await onSourcesChanged();
      onSelectSource(created.id);
      setFeedback({
        kind: "info",
        text: `Connected to '${created.name}' in read-only mode (${created.pg_available_tables.length} tables discovered).`,
      });
    } catch (err) {
      setFeedback({ kind: "error", text: err instanceof Error ? err.message : "Connection failed." });
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(e: React.MouseEvent, id: string, name: string) {
    e.stopPropagation();
    if (!window.confirm(`Delete data source '${name}' and its uploaded data?`)) return;
    try {
      await api.deleteSource(id);
      await onSourcesChanged();
    } catch (err) {
      setFeedback({ kind: "error", text: err instanceof Error ? err.message : "Delete failed." });
    }
  }

  async function handleRefresh(e: React.MouseEvent, id: string) {
    e.stopPropagation();
    try {
      await api.refreshSource(id);
      await onSourcesChanged();
      onJobCreated?.();
    } catch (err) {
      setFeedback({ kind: "error", text: err instanceof Error ? err.message : "Refresh failed." });
    }
  }

  return (
    <aside className="stack" aria-label="Data Sources">
      <div className="card stack">
        <div className="space-between">
          <h2 style={{ fontSize: "1.05rem", margin: 0 }}>Add Data Source</h2>
          <div className="row" role="group" aria-label="Source input mode">
            <button
              type="button"
              className={`btn btn-sm ${mode === "upload" ? "btn-primary" : ""}`}
              onClick={() => setMode("upload")}
            >
              <Upload size={14} /> File
            </button>
            <button
              type="button"
              className={`btn btn-sm ${mode === "postgres" ? "btn-primary" : ""}`}
              onClick={() => setMode("postgres")}
            >
              <Database size={14} /> Postgres
            </button>
          </div>
        </div>

        {feedback && (
          <div className={`alert ${feedback.kind === "error" ? "alert-error" : "alert-info"}`} role="status">
            {feedback.text}
          </div>
        )}

        {mode === "upload" ? (
          <form onSubmit={handleUpload} className="stack">
            <div className="field">
              <label htmlFor="file-upload">File (CSV, Excel, JSON)</label>
              <input
                id="file-upload"
                type="file"
                accept=".csv,.xlsx,.xls,.json"
                onChange={(e) => setFile(e.target.files?.[0] || null)}
              />
            </div>
            <div className="field">
              <label htmlFor="dataset-name">Display Name (optional)</label>
              <input
                id="dataset-name"
                type="text"
                placeholder="e.g., Q4 Regional Sales"
                value={datasetName}
                onChange={(e) => setDatasetName(e.target.value)}
              />
            </div>
            <p className="muted" style={{ margin: 0 }}>
              Max 25 MB. Uploaded files are retained for 30 days and removed immediately if deleted.
            </p>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Uploading..." : "Upload & Inspect"}
            </button>
          </form>
        ) : (
          <form onSubmit={handlePostgresConnect} className="stack">
            <div className="field">
              <label htmlFor="pg-name">Connection Name</label>
              <input
                id="pg-name"
                required
                placeholder="Production Analytics (Read-Only)"
                value={pgName}
                onChange={(e) => setPgName(e.target.value)}
              />
            </div>
            <div className="grid-2">
              <div className="field">
                <label htmlFor="pg-host">Host</label>
                <input id="pg-host" required value={pgHost} onChange={(e) => setPgHost(e.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="pg-port">Port</label>
                <input
                  id="pg-port"
                  type="number"
                  required
                  value={pgPort}
                  onChange={(e) => setPgPort(e.target.value)}
                />
              </div>
            </div>
            <div className="field">
              <label htmlFor="pg-db">Database</label>
              <input id="pg-db" required value={pgDatabase} onChange={(e) => setPgDatabase(e.target.value)} />
            </div>
            <div className="grid-2">
              <div className="field">
                <label htmlFor="pg-user">Username</label>
                <input id="pg-user" required value={pgUsername} onChange={(e) => setPgUsername(e.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="pg-pass">Password</label>
                <input
                  id="pg-pass"
                  type="password"
                  value={pgPassword}
                  onChange={(e) => setPgPassword(e.target.value)}
                />
              </div>
            </div>
            <div className="grid-2">
              <div className="field">
                <label htmlFor="pg-schemas">Allowed Schemas</label>
                <input
                  id="pg-schemas"
                  value={pgSchemas}
                  onChange={(e) => setPgSchemas(e.target.value)}
                  placeholder="public"
                />
              </div>
              <div className="field">
                <label htmlFor="pg-ssl">SSL Mode</label>
                <select id="pg-ssl" value={pgSslmode} onChange={(e) => setPgSslmode(e.target.value)}>
                  <option value="prefer">prefer</option>
                  <option value="require">require</option>
                  <option value="disable">disable</option>
                </select>
              </div>
            </div>
            <p className="muted" style={{ margin: 0 }}>
              Connections run strictly in read-only transactions and passwords are encrypted at rest.
            </p>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Validating..." : "Validate & Connect"}
            </button>
          </form>
        )}
      </div>

      <div className="card stack">
        <div className="space-between">
          <h2 style={{ fontSize: "1.05rem", margin: 0 }}>Available Sources ({sources.length})</h2>
        </div>

        {sources.length === 0 ? (
          <p className="muted" style={{ margin: 0 }}>
            No data sources yet. Upload a CSV, Excel, or JSON file, or connect PostgreSQL above.
          </p>
        ) : (
          <div className="stack" role="list">
            {sources.map((src) => {
              const selected = src.id === selectedSourceId;
              return (
                <div
                  key={src.id}
                  role="listitem"
                  tabIndex={0}
                  onClick={() => onSelectSource(src.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onSelectSource(src.id);
                    }
                  }}
                  className={`source-item ${selected ? "selected" : ""}`}
                >
                  <div className="space-between">
                    <strong style={{ fontSize: "0.95rem" }}>{src.name}</strong>
                    <span className={`badge badge-${src.status}`}>{src.status}</span>
                  </div>
                  <div className="muted" style={{ fontSize: "0.8rem", marginTop: "0.25rem" }}>
                    {src.source_type.toUpperCase()}
                    {src.row_count !== null ? ` • ${src.row_count.toLocaleString()} rows` : ""}
                    {src.column_count !== null ? ` • ${src.column_count} cols` : ""}
                  </div>
                  {src.error_message && (
                    <div style={{ color: "var(--danger)", fontSize: "0.8rem", marginTop: "0.3rem" }}>
                      {src.error_message}
                    </div>
                  )}
                  <div className="row" style={{ marginTop: "0.5rem" }}>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={(e) => handleRefresh(e, src.id)}
                      aria-label={`Refresh ${src.name}`}
                    >
                      <RefreshCw size={12} /> Refresh
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={(e) => handleDelete(e, src.id, src.name)}
                      aria-label={`Delete ${src.name}`}
                    >
                      <Trash2 size={12} /> Delete
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </aside>
  );
};
