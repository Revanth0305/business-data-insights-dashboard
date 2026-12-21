import React, { useEffect, useState } from "react";
import { Database, RefreshCw, ShieldCheck, Sparkles, Trash2, Upload } from "lucide-react";
import { api } from "../api";
import type { DataSource, DemoDatasetInfo } from "../types";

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
  const [demos, setDemos] = useState<DemoDatasetInfo[]>([]);

  useEffect(() => {
    api.listDemoDatasets().then(setDemos).catch(() => {});
  }, []);

  async function handleLoadDemo(key: string) {
    setBusy(true);
    setFeedback(null);
    try {
      const res = await api.loadDemoDataset(key);
      await onSourcesChanged();
      onSelectSource(res.source.id);
      onJobCreated?.();
    } catch (err) {
      setFeedback({ kind: "error", text: err instanceof Error ? err.message : "Failed to load demo dataset." });
    } finally {
      setBusy(false);
    }
  }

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
        text: `Uploaded '${res.source.name}'. Processing status: ${res.job.status}.`,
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
    <div className="stack">
      {demos.length > 0 && (
        <div className="glass-card card-aurora-teal stack">
          <div className="row" style={{ gap: "0.5rem" }}>
            <Sparkles size={16} color="#22d3ee" />
            <h2 className="card-title" style={{ margin: 0 }}>1-Click Demo Datasets (Instant Tryout)</h2>
          </div>
          <div className="grid-2" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(230px, 1fr))" }}>
            {demos.map((d) => (
              <button
                key={d.key}
                type="button"
                className="source-item"
                style={{ textAlign: "left" }}
                disabled={busy}
                onClick={() => handleLoadDemo(d.key)}
              >
                <strong style={{ fontSize: "0.88rem", color: "#a5f3fc" }}>{d.name}</strong>
                <div className="muted" style={{ fontSize: "0.77rem", marginTop: "0.25rem" }}>
                  {d.description}
                </div>
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="bento-main" style={{ alignItems: "start" }}>
      <div className="glass-card stack">
        <div className="space-between">
          <h2 className="card-title" style={{ fontSize: "1.05rem" }}>Connect or Upload Data Source</h2>
          <div className="pill-tabs" role="group" aria-label="Source input mode">
            <button
              type="button"
              className={`pill-tab ${mode === "upload" ? "active" : ""}`}
              onClick={() => setMode("upload")}
            >
              <Upload size={13} /> Upload File
            </button>
            <button
              type="button"
              className={`pill-tab ${mode === "postgres" ? "active" : ""}`}
              onClick={() => setMode("postgres")}
            >
              <Database size={13} /> PostgreSQL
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
              <label htmlFor="file-upload">Dataset File (CSV, Excel, JSON)</label>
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
                placeholder="e.g., Karnataka Business Leads (493)"
                value={datasetName}
                onChange={(e) => setDatasetName(e.target.value)}
              />
            </div>
            <div className="alert alert-info" style={{ fontSize: "0.8rem" }}>
              Auto-detects delimiters, leading title rows, formatted currencies, dates, and nested JSON. Max 25 MB; retained 30 days.
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              <Upload size={15} /> {busy ? "Uploading..." : "Upload & Open Dashboard"}
            </button>
          </form>
        ) : (
          <form onSubmit={handlePostgresConnect} className="stack">
            <div className="field">
              <label htmlFor="pg-name">Connection Name</label>
              <input
                id="pg-name"
                required
                placeholder="Analytics Warehouse (Read-Only)"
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
            <div className="row muted" style={{ fontSize: "0.78rem" }}>
              <ShieldCheck size={14} color="#34d399" /> Read-only transactions enforced; credentials encrypted at rest.
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              <Database size={15} /> {busy ? "Validating..." : "Validate & Connect"}
            </button>
          </form>
        )}
      </div>

      <div className="glass-card stack">
        <div className="card-title-row" style={{ marginBottom: 0 }}>
          <h2 className="card-title" style={{ fontSize: "1.05rem" }}>
            Connected Datasets ({sources.length})
          </h2>
        </div>

        {sources.length === 0 ? (
          <p className="muted" style={{ margin: 0 }}>
            No sources yet. Upload a file or connect PostgreSQL on the left to get started.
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
                    <strong style={{ fontSize: "0.92rem" }}>{src.name}</strong>
                    <span className={`badge badge-${src.status}`}>{src.status}</span>
                  </div>
                  <div className="muted" style={{ fontSize: "0.78rem", marginTop: "0.25rem" }}>
                    {src.source_type.toUpperCase()}
                    {src.row_count !== null ? ` · ${src.row_count.toLocaleString()} rows` : ""}
                    {src.column_count !== null ? ` · ${src.column_count} cols` : ""}
                    {` · Added ${new Date(src.created_at).toLocaleDateString()}`}
                  </div>
                  {src.error_message && (
                    <div style={{ color: "#fda4af", fontSize: "0.79rem", marginTop: "0.3rem" }}>
                      {src.error_message}
                    </div>
                  )}
                  <div className="row" style={{ marginTop: "0.55rem" }}>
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
    </div>
    </div>
  );
};
