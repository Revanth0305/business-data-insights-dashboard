import React, { useEffect, useState } from "react";
import { BookmarkPlus, CheckCircle2, Code2, Download, Filter, Send, SlidersHorizontal, Sparkles, X } from "lucide-react";
import { api } from "../api";
import type {
  AssistantSuggestionResponse,
  BreakdownItem,
  DataSource,
  DemoDatasetInfo,
  QuestionRecord,
  SourceOverview,
} from "../types";
import { ChartRenderer } from "./ChartRenderer";

interface Props {
  source: DataSource | null;
  overview: SourceOverview | null;
  mode: "dashboard" | "inspector";
  reportsCount: number;
  onSourceUpdated: () => Promise<void>;
  onReportSaved: () => Promise<void>;
  onGoToSources: () => void;
  onSelectSource?: (id: string) => void;
}

const BREAKDOWN_GRADIENTS = [
  "linear-gradient(90deg, #6366f1, #818cf8)",
  "linear-gradient(90deg, #06b6d4, #22d3ee)",
  "linear-gradient(90deg, #10b981, #34d399)",
  "linear-gradient(90deg, #f59e0b, #fbbf24)",
  "linear-gradient(90deg, #ec4899, #fb7185)",
  "linear-gradient(90deg, #8b5cf6, #c084fc)",
];

function buildQuickQuestions(source: DataSource): string[] {
  const cols = source.columns_metadata || [];
  const numeric = cols.filter((c) => c.inferred_type === "integer" || c.inferred_type === "float");
  const dates = cols.filter((c) => c.inferred_type === "datetime");
  const dims = cols.filter((c) => c.inferred_type === "string" || c.inferred_type === "boolean");

  const out: string[] = [];
  if (dates.length > 0 && numeric.length > 0) {
    out.push(`What were monthly ${numeric[0].name} over time?`);
  }
  if (dates.length > 0 && dims.length > 0 && numeric.length > 0) {
    out.push(`Monthly ${numeric[0].name} by ${dims[0].name}`);
  }
  if (dims.length > 0 && numeric.length > 0) {
    out.push(`Show top 10 ${dims[0].name} by ${numeric[0].name}`);
    out.push(`Share of ${numeric[0].name} by ${dims[0].name}`);
  }
  const addrCol = dims.find((d) => /address|location|city|area/i.test(d.name));
  if (addrCol) {
    out.push(`Differentiate records according to their location in ${addrCol.name}`);
    const sample = String(addrCol.sample_values?.[0] || "");
    const token = sample.split(/[,\s]+/).find((w) => w.length >= 4 && /^[A-Za-z]+$/.test(w));
    if (token) {
      out.push(`Locate all records where ${addrCol.name} contains ${token}`);
    }
  } else if (dims.length > 0) {
    const highCard = dims.find((d) => d.distinct_count > 10) || dims[0];
    const sample = String(highCard.sample_values?.[0] || "");
    const token = sample.split(/[,\s]+/).find((w) => w.length >= 4 && /^[A-Za-z]+$/.test(w));
    if (token) {
      out.push(`Locate all records where ${highCard.name} contains ${token}`);
    }
    if (!numeric.length) {
      out.push(`Count records by ${dims[0].name}`);
    }
  } else if (numeric.length > 0) {
    out.push(`Summary of ${numeric[0].name}`);
  }
  return Array.from(new Set(out)).slice(0, 5);
}

function toSparkPoints(values: number[] | undefined, fallback: string): string {
  if (!values || values.length < 2) return fallback;
  const pts = values.slice(0, 12);
  const w = 70;
  const h = 22;
  return pts
    .map((v, idx) => {
      const x = Math.round(2 + (idx / Math.max(1, pts.length - 1)) * w);
      const clamped = Math.max(5, Math.min(100, v));
      const y = Math.round(25 - ((clamped - 5) / 95) * h);
      return `${x},${y}`;
    })
    .join(" ");
}

const Sparkline: React.FC<{ color: string; points: string }> = ({ color, points }) => (
  <svg width="74" height="28" viewBox="0 0 74 28" aria-hidden="true">
    <polyline
      fill="none"
      stroke={color}
      strokeWidth="2.2"
      strokeLinecap="round"
      strokeLinejoin="round"
      points={points}
    />
  </svg>
);

const ReadinessDonut: React.FC<{ pct: number }> = ({ pct }) => {
  const clamped = Math.max(0, Math.min(100, pct));
  const r = 42;
  const circ = 2 * Math.PI * r;
  const offset = circ - (clamped / 100) * circ;
  return (
    <svg width="112" height="112" viewBox="0 0 112 112" role="img" aria-label={`Data completeness ${clamped}%`}>
      <defs>
        <linearGradient id="donutGrad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#22d3ee" />
          <stop offset="100%" stopColor="#818cf8" />
        </linearGradient>
      </defs>
      <circle cx="56" cy="56" r={r} fill="none" stroke="rgba(148,163,184,0.14)" strokeWidth="10" />
      <circle
        cx="56"
        cy="56"
        r={r}
        fill="none"
        stroke="url(#donutGrad)"
        strokeWidth="10"
        strokeLinecap="round"
        strokeDasharray={circ}
        strokeDashoffset={offset}
        transform="rotate(-90 56 56)"
      />
      <text x="56" y="53" textAnchor="middle" fill="#f8fafc" fontSize="18" fontWeight="700">
        {clamped}%
      </text>
      <text x="56" y="70" textAnchor="middle" fill="#94a3b8" fontSize="10">
        Complete
      </text>
    </svg>
  );
};

export const InspectAndAskPanel: React.FC<Props> = ({
  source,
  overview,
  mode,
  reportsCount,
  onSourceUpdated,
  onReportSaved,
  onGoToSources,
  onSelectSource,
}) => {
  const [question, setQuestion] = useState("");
  const [useAi, setUseAi] = useState(false);
  const [asking, setAsking] = useState(false);
  const [history, setHistory] = useState<QuestionRecord[]>([]);
  const [activeResult, setActiveResult] = useState<QuestionRecord | null>(null);
  const [suggestions, setSuggestions] = useState<AssistantSuggestionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showSql, setShowSql] = useState(false);
  const [showLineage, setShowLineage] = useState(false);
  const [activeSlice, setActiveSlice] = useState<{ column: string; value: string; mode: "eq" | "contains" } | null>(null);
  const [slicedOverview, setSlicedOverview] = useState<SourceOverview | null>(null);
  const [demos, setDemos] = useState<DemoDatasetInfo[]>([]);
  const [loadingDemo, setLoadingDemo] = useState(false);

  const [saveTitle, setSaveTitle] = useState("");
  const [saveDesc, setSaveDesc] = useState("");
  const [saveVisibility, setSaveVisibility] = useState<"private" | "shared">("private");
  const [savingReport, setSavingReport] = useState(false);
  const [saveNotice, setSaveNotice] = useState<string | null>(null);

  // Custom preparation rules state (Data Inspector)
  const [dropCols, setDropCols] = useState<string[]>([]);
  const [renameFrom, setRenameFrom] = useState("");
  const [renameTo, setRenameTo] = useState("");
  const [fillCol, setFillCol] = useState("");
  const [fillVal, setFillVal] = useState("");
  const [deduplicate, setDeduplicate] = useState(false);
  const [savingRules, setSavingRules] = useState(false);

  // Quick structured filter builder (Ask & Query Assistant)
  const [showFilterBuilder, setShowFilterBuilder] = useState(false);
  const [filterCol, setFilterCol] = useState("");
  const [filterOp, setFilterOp] = useState("contains");
  const [filterVal, setFilterVal] = useState("");

  useEffect(() => {
    setActiveResult(null);
    setSuggestions(null);
    setError(null);
    setSaveNotice(null);
    setActiveSlice(null);
    setSlicedOverview(null);
    setShowLineage(false);
    if (!source) {
      api.listDemoDatasets().then(setDemos).catch(() => {});
      setHistory([]);
      return;
    }
    const rules = source.preparation_rules;
    setDropCols(rules?.drop_columns || []);
    setDeduplicate(Boolean(rules?.deduplicate));
    const firstCol = source.columns_metadata[0]?.name || "";
    setRenameFrom(firstCol);
    setFillCol(firstCol);
    setFilterCol(firstCol);
    api
      .listQuestions(source.id)
      .then((items) => {
        setHistory(items);
        if (items.length > 0) setActiveResult(items[0]);
      })
      .catch(() => {});
  }, [source?.id]);

  async function handleQuickDemo(key: string) {
    setLoadingDemo(true);
    try {
      const res = await api.loadDemoDataset(key);
      await onSourceUpdated();
      onSelectSource?.(res.source.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load demo dataset.");
    } finally {
      setLoadingDemo(false);
    }
  }

  if (!source) {
    return (
      <div className="glass-card card-aurora-indigo stack" style={{ padding: "2rem", alignItems: "flex-start" }}>
        <h2 className="card-title" style={{ fontSize: "1.2rem" }}>Welcome to InsightPulse</h2>
        <p className="muted" style={{ margin: 0 }}>
          Upload a CSV, Excel, or JSON file, connect read-only PostgreSQL, or try a built-in demo dataset in one click:
        </p>
        <div className="row">
          <button type="button" className="btn btn-primary" onClick={onGoToSources}>
            Upload File or Connect Postgres
          </button>
        </div>
        {demos.length > 0 && (
          <div className="grid-2" style={{ width: "100%", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", marginTop: "0.4rem" }}>
            {demos.map((d) => (
              <button
                key={d.key}
                type="button"
                className="source-item"
                style={{ textAlign: "left" }}
                disabled={loadingDemo}
                onClick={() => handleQuickDemo(d.key)}
              >
                <strong style={{ fontSize: "0.88rem", color: "#a5f3fc" }}>{d.name}</strong>
                <div className="muted" style={{ fontSize: "0.76rem", marginTop: "0.2rem" }}>
                  {d.description}
                </div>
              </button>
            ))}
          </div>
        )}
      </div>
    );
  }

  async function handleTableChange(tableName: string) {
    if (!source) return;
    setError(null);
    try {
      const updatedAllowed = Array.from(new Set([...source.pg_allowed_tables, tableName]));
      await api.updatePostgresAccess(source.id, {
        allowed_schemas: source.pg_allowed_schemas,
        allowed_tables: updatedAllowed,
        selected_table: tableName,
      });
      await onSourceUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to switch PostgreSQL table.");
    }
  }

  async function runQueryText(qText: string) {
    if (!source || !qText.trim()) return;
    setAsking(true);
    setError(null);
    setSaveNotice(null);
    try {
      const res = await api.askQuestion({
        source_id: source.id,
        question: qText.trim(),
        target_table: source.source_type === "postgres" ? source.selected_table : null,
        use_ai_assistant: useAi,
      });
      setActiveResult(res);
      setHistory((prev) => [res, ...prev]);
      setSaveTitle(qText.trim().slice(0, 80));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to answer question.");
    } finally {
      setAsking(false);
    }
  }

  async function handleAsk(e: React.FormEvent) {
    e.preventDefault();
    await runQueryText(question);
  }

  async function handleSliceSelect(value: string, sourceKind: "chart" | "breakdown" = "breakdown") {
    if (!source) return;
    if (activeSlice && activeSlice.value === value) {
      setActiveSlice(null);
      setSlicedOverview(null);
      setActiveResult(null);
      return;
    }

    const activeOv = (activeSlice && slicedOverview) ? slicedOverview : overview;
    const realColNames = new Set(source.columns_metadata.map((c) => c.name));

    let targetCol =
      activeOv?.breakdown_column ||
      source.columns_metadata.find((c) => c.inferred_type === "string")?.name ||
      "";
    let targetMode: "eq" | "contains" =
      activeOv?.breakdown_mode || (/address|location/i.test(targetCol) ? "contains" : "eq");

    const candidateCol =
      sourceKind === "chart"
        ? displayChart?.x_key
        : activeResult?.status === "answered" && activeResult.rows.length >= 2 && activeResult.columns.length >= 2
        ? activeResult.columns[0]
        : undefined;

    if (candidateCol) {
      if (candidateCol === "period") {
        const periodQuestion = `Show records in ${value}`;
        setQuestion(periodQuestion);
        await runQueryText(periodQuestion);
        return;
      }
      if (candidateCol === "location") {
        targetCol =
          source.columns_metadata.find((c) => /address|location|city|area/i.test(c.name))?.name || targetCol;
        targetMode = "contains";
      } else if (realColNames.has(candidateCol)) {
        targetCol = candidateCol;
        targetMode = /address|location/i.test(candidateCol) ? "contains" : "eq";
      }
    }

    if (!targetCol || !realColNames.has(targetCol)) {
      const fallbackQuestion = `Show records matching "${value}"`;
      setQuestion(fallbackQuestion);
      await runQueryText(fallbackQuestion);
      return;
    }

    const nextSlice = { column: targetCol, value, mode: targetMode };
    setActiveSlice(nextSlice);
    const sliceQuestion =
      targetMode === "contains"
        ? `Locate all records where ${targetCol} contains "${value}"`
        : `Show all records where ${targetCol} is "${value}"`;
    setQuestion(sliceQuestion);

    await Promise.all([
      api.getSourceOverview(source.id, nextSlice).then(setSlicedOverview).catch(() => setSlicedOverview(null)),
      runQueryText(sliceQuestion),
    ]);
  }

  async function handleGetSuggestions() {
    if (!source) return;
    try {
      const res = await api.suggestQuestions({
        source_id: source.id,
        target_table: source.selected_table,
      });
      setSuggestions(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load suggestions.");
    }
  }

  async function handleSaveReport(e: React.FormEvent) {
    e.preventDefault();
    if (!activeResult || !saveTitle.trim()) return;
    setSavingReport(true);
    setSaveNotice(null);
    try {
      await api.createReport({
        title: saveTitle.trim(),
        description: saveDesc.trim() || undefined,
        question_id: activeResult.id,
        visibility: saveVisibility,
      });
      setSaveNotice("Saved to Reports!");
      setSaveDesc("");
      await onReportSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save report.");
    } finally {
      setSavingReport(false);
    }
  }

  function exportCsvRows(cols: string[], rows: Record<string, unknown>[], filename: string) {
    const esc = (v: unknown) => {
      const s = v === null || v === undefined ? "" : String(v);
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const csv = [cols.map(esc).join(","), ...rows.map((r) => cols.map((c) => esc(r[c])).join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function handleToggleAllowedTable(fullName: string) {
    if (!source) return;
    setError(null);
    const current = source.pg_allowed_tables || [];
    const next = current.includes(fullName)
      ? current.filter((t) => t !== fullName)
      : [...current, fullName];
    try {
      await api.updatePostgresAccess(source.id, {
        allowed_schemas: source.pg_allowed_schemas,
        allowed_tables: next,
        selected_table: source.selected_table && next.includes(source.selected_table) ? source.selected_table : next[0] || null,
      });
      await onSourceUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update allowed tables.");
    }
  }

  async function handleApplyPrepRules(reset = false) {
    if (!source) return;
    setSavingRules(true);
    setError(null);
    try {
      const existingRename = reset ? {} : { ...(source.preparation_rules?.rename_columns || {}) };
      if (!reset && renameFrom && renameTo.trim() && renameFrom !== renameTo.trim()) {
        existingRename[renameFrom] = renameTo.trim();
      }
      const existingFill = reset ? {} : { ...(source.preparation_rules?.fill_missing || {}) };
      if (!reset && fillCol && fillVal.trim()) {
        existingFill[fillCol] = fillVal.trim();
      }
      await api.updatePreparationRules(
        source.id,
        reset
          ? { drop_columns: [], rename_columns: {}, fill_missing: {}, deduplicate: false }
          : {
              drop_columns: dropCols,
              rename_columns: existingRename,
              fill_missing: existingFill,
              deduplicate,
            }
      );
      if (reset) {
        setDropCols([]);
        setDeduplicate(false);
      }
      setRenameTo("");
      setFillVal("");
      await onSourceUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to apply cleanup rules.");
    } finally {
      setSavingRules(false);
    }
  }

  function appendStructuredFilter() {
    if (!filterCol || !filterVal.trim()) return;
    const val = filterVal.trim();
    const clause =
      filterOp === "contains"
        ? `${filterCol} contains "${val}"`
        : filterOp === "eq"
        ? `where ${filterCol} is "${val}"`
        : filterOp === "neq"
        ? `excluding "${val}"`
        : filterOp === "gt"
        ? `where ${filterCol} > ${val}`
        : `where ${filterCol} < ${val}`;
    setQuestion((prev) => (prev.trim() ? `${prev.trim()} ${clause}` : `Show all records where ${clause}`));
    setFilterVal("");
  }

  // Dedicated Inspector View
  if (mode === "inspector") {
    const rels = source.pg_relationships || [];
    return (
      <div className="stack">
        {source.source_type === "postgres" && source.pg_available_tables.length > 0 && (
          <div className="glass-card stack">
            <div className="grid-2">
              <div className="field">
                <label htmlFor="pg-table-select">Active PostgreSQL Table (Read-Only)</label>
                <select
                  id="pg-table-select"
                  value={source.selected_table || ""}
                  onChange={(e) => handleTableChange(e.target.value)}
                >
                  <option value="" disabled>Choose a table...</option>
                  {source.pg_available_tables.map((t) => (
                    <option key={t.full_name} value={t.full_name}>
                      {t.full_name} ({t.table_type})
                    </option>
                  ))}
                </select>
              </div>
              <div className="stack" style={{ gap: "0.35rem" }}>
                <span style={{ fontSize: "0.82rem", fontWeight: 600, color: "var(--text-secondary)" }}>
                  Allowed Tables ({source.pg_allowed_tables.length} enabled for queries & joins)
                </span>
                <div className="row" style={{ maxHeight: 110, overflowY: "auto" }}>
                  {source.pg_available_tables.map((t) => {
                    const checked = source.pg_allowed_tables.includes(t.full_name);
                    return (
                      <label
                        key={t.full_name}
                        className="chip"
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: "0.35rem",
                          opacity: checked ? 1 : 0.65,
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => handleToggleAllowedTable(t.full_name)}
                        />
                        {t.full_name}
                      </label>
                    );
                  })}
                </div>
              </div>
            </div>

            {rels.length > 0 && (
              <div className="stack" style={{ gap: "0.4rem" }}>
                <span style={{ fontSize: "0.82rem", fontWeight: 600, color: "var(--text-secondary)" }}>
                  Discovered Foreign-Key Relationships (Auto-Join Enabled)
                </span>
                <div className="row">
                  {rels.map((r, idx) => {
                    const bothAllowed =
                      source.pg_allowed_tables.includes(r.from_table) &&
                      source.pg_allowed_tables.includes(r.to_table);
                    return (
                      <span
                        key={idx}
                        className={`badge ${bothAllowed ? "badge-ready" : "badge-queued"}`}
                      >
                        {r.from_table}.{r.from_column} → {r.to_table}.{r.to_column}
                        {bothAllowed ? " (Join Ready)" : " (Enable both tables)"}
                      </span>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {source.preparation_notes.length > 0 && (
          <div className="glass-card alert alert-info">
            <strong>Preparation & Transparency Notes:</strong>
            <ul style={{ margin: "0.35rem 0 0 1.2rem", padding: 0 }}>
              {source.preparation_notes.map((n, i) => (
                <li key={i}>{n}</li>
              ))}
            </ul>
          </div>
        )}

        {source.source_type !== "postgres" && source.status === "ready" && (
          <div className="glass-card stack">
            <div className="space-between">
              <div className="row" style={{ gap: "0.5rem" }}>
                <SlidersHorizontal size={16} color="#818cf8" />
                <h2 className="card-title" style={{ margin: 0 }}>
                  Custom Cleanup & Preparation Rules (Non-Destructive)
                </h2>
              </div>
              <div className="row">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={savingRules}
                  onClick={() => handleApplyPrepRules(true)}
                >
                  Reset All Rules
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={savingRules}
                  onClick={() => handleApplyPrepRules(false)}
                >
                  {savingRules ? "Applying..." : "Apply Rules"}
                </button>
              </div>
            </div>

            {error && <div className="alert alert-error">{error}</div>}

            <div className="grid-2">
              <div className="field">
                <label htmlFor="rename-from">Rename Column</label>
                <div className="row" style={{ flexWrap: "nowrap" }}>
                  <select
                    id="rename-from"
                    value={renameFrom}
                    onChange={(e) => setRenameFrom(e.target.value)}
                    style={{ flex: 1 }}
                  >
                    {source.columns_metadata.map((c) => (
                      <option key={c.name} value={c.name}>{c.name}</option>
                    ))}
                  </select>
                  <input
                    aria-label="New column name"
                    placeholder="New name..."
                    value={renameTo}
                    onChange={(e) => setRenameTo(e.target.value)}
                    style={{ flex: 1 }}
                  />
                </div>
              </div>

              <div className="field">
                <label htmlFor="fill-col">Fill Missing Values</label>
                <div className="row" style={{ flexWrap: "nowrap" }}>
                  <select
                    id="fill-col"
                    value={fillCol}
                    onChange={(e) => setFillCol(e.target.value)}
                    style={{ flex: 1 }}
                  >
                    {source.columns_metadata.map((c) => (
                      <option key={c.name} value={c.name}>{c.name}</option>
                    ))}
                  </select>
                  <input
                    aria-label="Fill missing value with"
                    placeholder="Default value..."
                    value={fillVal}
                    onChange={(e) => setFillVal(e.target.value)}
                    style={{ flex: 1 }}
                  />
                </div>
              </div>
            </div>

            <div className="space-between">
              <label className="row muted" style={{ fontSize: "0.82rem", cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={deduplicate}
                  onChange={(e) => setDeduplicate(e.target.checked)}
                />
                Remove exact duplicate rows
              </label>
              <div className="row">
                <span className="muted" style={{ fontSize: "0.78rem" }}>Drop columns:</span>
                {source.columns_metadata.slice(0, 8).map((c) => {
                  const dropped = dropCols.includes(c.name);
                  return (
                    <label key={c.name} className="chip" style={{ display: "inline-flex", alignItems: "center", gap: "0.3rem" }}>
                      <input
                        type="checkbox"
                        checked={dropped}
                        onChange={() =>
                          setDropCols((prev) =>
                            prev.includes(c.name) ? prev.filter((x) => x !== c.name) : [...prev, c.name]
                          )
                        }
                      />
                      {c.name}
                    </label>
                  );
                })}
              </div>
            </div>
          </div>
        )}

        <div className="glass-card stack">
          <div className="space-between">
            <h2 className="card-title" style={{ margin: 0 }}>
              Schema & Data Quality Profile ({source.columns_metadata.length} columns)
            </h2>
            {source.status === "ready" && source.source_type !== "postgres" && (
              <a
                className="btn btn-primary btn-sm"
                href={api.exportCleanedSourceUrl(source.id)}
                download
              >
                <Download size={13} /> Download Cleaned Dataset (CSV)
              </a>
            )}
          </div>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Column</th>
                  <th>Type</th>
                  <th>Missing</th>
                  <th>Distinct</th>
                  <th>Sample Values</th>
                  <th>Warnings</th>
                </tr>
              </thead>
              <tbody>
                {source.columns_metadata.map((col) => (
                  <tr key={col.name}>
                    <td><strong>{col.name}</strong></td>
                    <td><code>{col.inferred_type}</code></td>
                    <td>{col.missing_count} ({col.missing_pct}%)</td>
                    <td>{col.distinct_count}</td>
                    <td>{col.sample_values.map((v) => String(v)).join(", ") || "—"}</td>
                    <td style={{ color: col.warnings.length ? "#fde68a" : "#94a3b8" }}>
                      {col.warnings.join(" ") || "OK"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {source.preview_rows.length > 0 && (
          <div className="glass-card stack">
            <h2 className="card-title">Dataset Preview (first {source.preview_rows.length} rows)</h2>
            <div className="table-scroll" style={{ maxHeight: 360 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    {Object.keys(source.preview_rows[0]).map((c) => (
                      <th key={c}>{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {source.preview_rows.map((r, idx) => (
                    <tr key={idx}>
                      {Object.keys(source.preview_rows[0]).map((c) => (
                        <td key={c}>{r[c] === null || r[c] === undefined ? "—" : String(r[c])}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    );
  }

  const displayOverview = activeSlice && slicedOverview ? slicedOverview : overview;

  // Decide Primary Chart: active query chart if available, otherwise real BI Overview chart
  const usingQueryChart = Boolean(activeResult?.chart_config && activeResult.rows.length >= 2);
  const displayChart = usingQueryChart ? activeResult!.chart_config : displayOverview?.primary_chart ?? null;
  const displayChartRows = usingQueryChart ? activeResult!.rows : displayOverview?.chart_rows ?? [];

  // Decide Breakdown Bars: from query if it has label + numeric/share, else overview breakdown
  let breakdownTitle = displayOverview?.breakdown_title || "Category Breakdown";
  let breakdownItems: BreakdownItem[] = displayOverview?.breakdown_items || [];
  if (
    activeResult?.status === "answered" &&
    activeResult.rows.length >= 2 &&
    activeResult.columns.length >= 2
  ) {
    const labelCol = activeResult.columns[0];
    const pctCol = activeResult.columns.find((c) => c === "share_pct");
    const numCol =
      pctCol ||
      activeResult.columns.find((c) =>
        activeResult.rows.some((r) => typeof r[c] === "number")
      );
    if (numCol) {
      const vals = activeResult.rows.slice(0, 6).map((r) => ({
        label: String(r[labelCol] ?? "—"),
        val: Number(r[numCol] ?? 0),
      }));
      const maxVal = Math.max(...vals.map((v) => Math.abs(v.val)), 1);
      const totalVal = vals.reduce((acc, v) => acc + Math.max(0, v.val), 0) || 1;
      breakdownTitle = `Query Breakdown (${labelCol})`;
      breakdownItems = vals.map((v) => ({
        label: v.label,
        count: v.val,
        pct: pctCol ? v.val : Math.round(((Math.max(0, v.val) / (totalVal || maxVal)) * 100) * 10) / 10,
      }));
    }
  }

  // Decide Table Rows: active query rows if answered, else preview rows
  const tableCols =
    activeResult?.status === "answered" && activeResult.columns.length > 0
      ? activeResult.columns
      : source.preview_rows[0]
      ? Object.keys(source.preview_rows[0])
      : [];
  const tableRows =
    activeResult?.status === "answered" && activeResult.rows.length > 0
      ? activeResult.rows
      : source.preview_rows.slice(0, 15);
  const tableTitle =
    activeResult?.status === "answered"
      ? `Query Results (${activeResult.row_count}${activeResult.truncated ? "+" : ""})`
      : `Dataset Preview (${Math.min(15, source.preview_rows.length)} of ${source.row_count ?? "?"})`;

  const displayTotalRows = displayOverview?.total_rows ?? source.row_count ?? 0;
  const displayTotalCols = displayOverview?.total_columns ?? source.column_count ?? source.columns_metadata.length;
  const completeness = displayOverview?.completeness_pct ?? 100;
  const typeCounts = displayOverview?.type_counts ?? { numeric: 0, datetime: 0, text: 0, boolean: 0, other: 0 };
  const totalCols = Math.max(1, displayTotalCols || 1);
  const spark = displayOverview?.kpi_sparklines || {};
  const healthBars =
    displayOverview?.health_bars && displayOverview.health_bars.length > 0
      ? displayOverview.health_bars
      : [Math.max(15, Math.round(completeness))];

  return (
    <div className="stack">
      {source.status !== "ready" && (
        <div className={`alert ${source.status === "failed" ? "alert-error" : "alert-info"}`}>
          Source status: <strong>{source.status}</strong>.{" "}
          {source.error_message || "Wait for background processing to finish before querying."}
        </div>
      )}

      {/* 4-Card KPI Strip */}
      <section className="kpi-grid" aria-label="Dataset Key Metrics">
        <div className="kpi-card" style={{ ["--kpi-accent" as string]: "#34d399" }}>
          <div className="kpi-top">
            <span>{activeSlice ? "Sliced Records" : "Total Records"}</span>
            <span className="kpi-pill">{activeSlice ? "SLICED" : source.source_type.toUpperCase()}</span>
          </div>
          <div className="kpi-value-row">
            <span className="kpi-value">{displayTotalRows.toLocaleString()}</span>
            <Sparkline color="#34d399" points={toSparkPoints(spark.records, "2,22 16,18 28,20 42,11 56,14 72,5")} />
          </div>
        </div>

        <div className="kpi-card" style={{ ["--kpi-accent" as string]: "#818cf8" }}>
          <div className="kpi-top">
            <span>Active Columns</span>
            <span className="muted" style={{ fontSize: "0.74rem" }}>
              {typeCounts.numeric} num · {typeCounts.text} text
            </span>
          </div>
          <div className="kpi-value-row">
            <span className="kpi-value">{displayTotalCols}</span>
            <Sparkline color="#818cf8" points={toSparkPoints(spark.columns, "2,20 18,22 32,14 48,16 60,9 72,7")} />
          </div>
        </div>

        <div className="kpi-card" style={{ ["--kpi-accent" as string]: "#22d3ee" }}>
          <div className="kpi-top">
            <span>{activeSlice ? "Slice Completeness" : "Data Completeness"}</span>
            <span className="kpi-pill" style={{ background: "rgba(34,211,238,0.14)", color: "#67e8f9" }}>
              {completeness >= 95 ? "Healthy" : "Has Nulls"}
            </span>
          </div>
          <div className="kpi-value-row">
            <span className="kpi-value">{completeness}%</span>
            <Sparkline color="#22d3ee" points={toSparkPoints(spark.completeness, "2,24 18,17 34,19 50,10 62,11 72,4")} />
          </div>
        </div>

        <div className="kpi-card" style={{ ["--kpi-accent" as string]: "#fbbf24" }}>
          <div className="kpi-top">
            <span>{activeResult ? "Last Query Rows" : "Saved Reports"}</span>
            <span className="muted" style={{ fontSize: "0.74rem" }}>
              {activeResult?.execution_ms !== null && activeResult?.execution_ms !== undefined
                ? `${activeResult.execution_ms} ms`
                : `${reportsCount} saved`}
            </span>
          </div>
          <div className="kpi-value-row">
            <span className="kpi-value">
              {activeResult ? activeResult.row_count.toLocaleString() : reportsCount}
            </span>
            <Sparkline color="#fbbf24" points={toSparkPoints(spark.activity, "2,18 16,22 30,13 44,18 58,8 72,10")} />
          </div>
        </div>
      </section>

      {/* Active Slice & Auto-Insights Radar */}
      {activeSlice && (
        <div className="row">
          <button
            type="button"
            className="slice-pill"
            onClick={() => {
              setActiveSlice(null);
              setSlicedOverview(null);
              setActiveResult(null);
            }}
          >
            Active Slice: {activeSlice.column} = "{activeSlice.value}" <X size={13} />
          </button>
        </div>
      )}

      {displayOverview?.auto_insights && displayOverview.auto_insights.length > 0 && (
        <section className="insight-strip" aria-label="Auto-Insights Radar">
          {displayOverview.auto_insights.map((ins, idx) => (
            <button
              key={idx}
              type="button"
              className={`insight-card ${ins.severity}`}
              onClick={() => {
                if (ins.suggested_question) {
                  setQuestion(ins.suggested_question);
                  runQueryText(ins.suggested_question);
                }
              }}
            >
              <div className="space-between">
                <strong style={{ fontSize: "0.82rem", color: "#e2e8f0" }}>{ins.title}</strong>
                {ins.suggested_question && (
                  <span style={{ fontSize: "0.7rem", color: "#818cf8", fontWeight: 600 }}>Explore →</span>
                )}
              </div>
              <div className="muted" style={{ fontSize: "0.76rem", marginTop: "0.2rem" }}>
                {ins.detail}
              </div>
            </button>
          ))}
        </section>
      )}

      {/* Main 2-Column Bento Row: Primary BI Chart + Data Readiness Ring */}
      <section className="bento-main">
        <div className="glass-card card-aurora-indigo stack">
          {displayChart ? (
            <ChartRenderer
              config={displayChart}
              rows={displayChartRows}
              sourceLabel={source.selected_table ? `${source.name} (${source.selected_table})` : source.name}
              badgeLabel={usingQueryChart ? "Query Visual" : "Auto BI Overview"}
              activeSliceValue={activeSlice?.value ?? null}
              onSliceSelect={(val) => handleSliceSelect(val, "chart")}
            />
          ) : (
            <div className="stack" style={{ padding: "1.5rem 0.5rem" }}>
              <h3 className="card-title">Visual BI Overview</h3>
              <p className="muted" style={{ margin: 0 }}>
                Ask a grouping, trend, or multi-location question below (e.g.,{" "}
                <em>"Differentiate leads according to their location"</em> or{" "}
                <em>"How many leads in Bangalore, Mysore, Davangere?"</em>) to render an interactive bar or line chart here.
              </p>
            </div>
          )}
          {!usingQueryChart && displayOverview?.chart_caption && (
            <span className="muted" style={{ fontSize: "0.78rem" }}>{displayOverview.chart_caption}</span>
          )}
        </div>

        <div className="glass-card card-aurora-teal stack">
          <div className="card-title-row" style={{ marginBottom: 0 }}>
            <h3 className="card-title">Dataset Health</h3>
            <span className={`badge badge-${source.status}`}>{source.status}</span>
          </div>

          <div className="row" style={{ justifyContent: "space-between", flexWrap: "nowrap" }}>
            <ReadinessDonut pct={completeness} />
            <div className="stack" style={{ flex: 1, gap: "0.55rem" }}>
              {[
                { label: "Text / Categorical", val: typeCounts.text, color: "#818cf8" },
                { label: "Numeric Metrics", val: typeCounts.numeric, color: "#22d3ee" },
                { label: "Date / Time", val: typeCounts.datetime, color: "#34d399" },
              ].map((item) => (
                <div key={item.label} className="breakdown-item">
                  <div className="breakdown-meta" style={{ fontSize: "0.78rem" }}>
                    <span className="muted">{item.label}</span>
                    <strong>{item.val}</strong>
                  </div>
                  <div className="breakdown-track">
                    <div
                      className="breakdown-fill"
                      style={{
                        width: `${Math.min(100, Math.round((item.val / totalCols) * 100))}%`,
                        background: item.color,
                      }}
                    />
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="mini-bars" aria-label="Live dataset distribution bars">
            {healthBars.map((h, i) => (
              <div
                key={i}
                className="mini-bar"
                style={{ height: `${Math.max(8, Math.min(100, h))}%` }}
                title={`Bucket ${i + 1}: ${h}%`}
              />
            ))}
          </div>

          {source.preparation_notes.length > 0 && (
            <div className="alert alert-info" style={{ fontSize: "0.78rem", padding: "0.55rem 0.75rem" }}>
              <strong>Auto-cleaning applied:</strong> {source.preparation_notes[0]}
              {source.preparation_notes.length > 1 ? ` (+${source.preparation_notes.length - 1} more in Inspector)` : ""}
            </div>
          )}
        </div>
      </section>

      {/* Bottom 3-Column Bento Row: Results Table + Breakdown Bars + Ask Question */}
      <section className="bento-bottom">
        {/* Column 1: Results / Preview Table */}
        <div className="glass-card stack">
          <div className="space-between">
            <h3 className="card-title" style={{ margin: 0 }}>{tableTitle}</h3>
            <div className="row" style={{ gap: "0.4rem" }}>
              {activeResult?.lineage && (
                <button
                  type="button"
                  className="badge badge-ready"
                  style={{ cursor: "pointer" }}
                  onClick={() => setShowLineage((v) => !v)}
                  title="Inspect verified data lineage"
                >
                  <CheckCircle2 size={12} /> Verified · {activeResult.lineage.rows_scanned.toLocaleString()} rows
                </button>
              )}
              {tableRows.length > 0 && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() =>
                    exportCsvRows(tableCols, tableRows, `${source.name.replace(/\s+/g, "_")}_results.csv`)
                  }
                >
                  <Download size={13} /> CSV
                </button>
              )}
            </div>
          </div>

          {showLineage && activeResult?.lineage && (
            <div className="alert alert-info" style={{ fontSize: "0.78rem", padding: "0.55rem 0.75rem" }}>
              <strong>Data Lineage ("Show Your Math"):</strong> Engine: <code>{activeResult.lineage.engine}</code> ·
              Source: <strong>{activeResult.lineage.source_name}</strong> · Scanned:{" "}
              {activeResult.lineage.rows_scanned.toLocaleString()} → Returned:{" "}
              {activeResult.lineage.rows_returned.toLocaleString()} · Filters:{" "}
              {activeResult.lineage.filters_applied.length ? activeResult.lineage.filters_applied.join(", ") : "None"} ·
              Prep Rules:{" "}
              {activeResult.lineage.prep_rules_applied.length ? activeResult.lineage.prep_rules_applied.join(", ") : "Auto-clean only"}
            </div>
          )}

          {activeResult?.summary && (
            <div className="alert alert-info" style={{ fontSize: "0.82rem", padding: "0.55rem 0.75rem" }}>
              {activeResult.summary}
            </div>
          )}

          {tableRows.length > 0 ? (
            <div className="table-scroll" style={{ maxHeight: 280 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    {tableCols.map((c) => (
                      <th key={c}>{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {tableRows.slice(0, 100).map((row, idx) => (
                    <tr key={idx}>
                      {tableCols.map((c) => (
                        <td key={c} title={row[c] === null || row[c] === undefined ? "" : String(row[c])}>
                          {row[c] === null || row[c] === undefined ? "—" : String(row[c])}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted" style={{ margin: 0 }}>No rows to display.</p>
          )}

          {activeResult?.status === "answered" && (
            <form onSubmit={handleSaveReport} className="row" style={{ gap: "0.45rem" }}>
              <input
                aria-label="Report Title"
                required
                value={saveTitle}
                onChange={(e) => setSaveTitle(e.target.value)}
                placeholder="Save result as report title..."
                className="select-inline"
                style={{ flex: 1, minWidth: 140, padding: "0.38rem 0.65rem" }}
              />
              <select
                aria-label="Report visibility"
                className="select-inline"
                value={saveVisibility}
                onChange={(e) => setSaveVisibility(e.target.value as "private" | "shared")}
                style={{ padding: "0.35rem 0.5rem", fontSize: "0.78rem" }}
              >
                <option value="private">Private</option>
                <option value="shared">Shared</option>
              </select>
              <button type="submit" className="btn btn-primary btn-sm" disabled={savingReport}>
                <BookmarkPlus size={13} /> {savingReport ? "Saving..." : "Save"}
              </button>
              {saveNotice && <span style={{ color: "#6ee7b7", fontSize: "0.78rem" }}>{saveNotice}</span>}
            </form>
          )}
        </div>

        {/* Column 2: Horizontal Category / Location Breakdown */}
        <div className="glass-card stack">
          <div className="card-title-row" style={{ marginBottom: 0 }}>
            <h3 className="card-title">{breakdownTitle}</h3>
            <span className="muted" style={{ fontSize: "0.72rem" }}>Click row to slice</span>
          </div>

          {breakdownItems.length > 0 ? (
            <div className="breakdown-list">
              {breakdownItems.map((item, idx) => (
                <div
                  key={item.label}
                  role="button"
                  tabIndex={0}
                  onClick={() => handleSliceSelect(item.label)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      handleSliceSelect(item.label);
                    }
                  }}
                  className={`breakdown-item clickable ${activeSlice?.value === item.label ? "active" : ""}`}
                >
                  <div className="breakdown-meta">
                    <span style={{ color: "#e2e8f0", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: "65%" }}>
                      {item.label}
                    </span>
                    <span className="muted" style={{ fontSize: "0.78rem" }}>
                      <strong>{item.count.toLocaleString()}</strong> ({item.pct}%)
                    </span>
                  </div>
                  <div className="breakdown-track">
                    <div
                      className="breakdown-fill"
                      style={{
                        width: `${Math.min(100, Math.max(4, item.pct))}%`,
                        background: BREAKDOWN_GRADIENTS[idx % BREAKDOWN_GRADIENTS.length],
                      }}
                    />
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <p className="muted" style={{ margin: 0 }}>
              Upload a dataset with categorical or address columns to see distribution bars automatically.
            </p>
          )}
        </div>

        {/* Column 3: Ask & Query Assistant */}
        <div className="glass-card card-aurora-violet stack">
          <div className="space-between">
            <h3 className="card-title" style={{ margin: 0 }}>Ask & Query Assistant</h3>
            <div className="row" style={{ gap: "0.35rem" }}>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setShowFilterBuilder((v) => !v)}
                disabled={source.status !== "ready"}
              >
                <Filter size={13} /> Filter
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleGetSuggestions}
                disabled={source.status !== "ready"}
              >
                <Sparkles size={13} /> Ideas
              </button>
              {activeResult?.generated_sql && (
                <button type="button" className="btn btn-sm" onClick={() => setShowSql((s) => !s)}>
                  <Code2 size={13} /> {showSql ? "Hide Plan" : "SQL/Plan"}
                </button>
              )}
            </div>
          </div>

          {showFilterBuilder && source.columns_metadata.length > 0 && (
            <div className="row" style={{ padding: "0.5rem", borderRadius: 10, background: "rgba(9,14,28,0.65)", border: "1px solid var(--border)" }}>
              <select
                aria-label="Filter column"
                className="select-inline"
                value={filterCol}
                onChange={(e) => setFilterCol(e.target.value)}
                style={{ padding: "0.32rem 0.5rem", fontSize: "0.78rem" }}
              >
                {source.columns_metadata.map((c) => (
                  <option key={c.name} value={c.name}>{c.name}</option>
                ))}
              </select>
              <select
                aria-label="Filter operator"
                className="select-inline"
                value={filterOp}
                onChange={(e) => setFilterOp(e.target.value)}
                style={{ padding: "0.32rem 0.5rem", fontSize: "0.78rem" }}
              >
                <option value="contains">contains</option>
                <option value="eq">equals</option>
                <option value="neq">excludes</option>
                <option value="gt">&gt;</option>
                <option value="lt">&lt;</option>
              </select>
              <input
                aria-label="Filter value"
                placeholder="Value..."
                value={filterVal}
                onChange={(e) => setFilterVal(e.target.value)}
                className="select-inline"
                style={{ flex: 1, minWidth: 90, padding: "0.32rem 0.5rem", fontSize: "0.78rem" }}
              />
              <button type="button" className="btn btn-sm" onClick={appendStructuredFilter}>
                Add
              </button>
            </div>
          )}

          <form onSubmit={handleAsk} className="stack" style={{ gap: "0.6rem" }}>
            <div className="field">
              <label htmlFor="nl-question" style={{ fontSize: "0.78rem" }}>
                Ask in everyday language
              </label>
              <textarea
                id="nl-question"
                rows={2}
                placeholder="e.g., How many leads in Bangalore, Mysore, Davangere? or Locate all Bangalore leads in address"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                disabled={source.status !== "ready"}
              />
            </div>

            <div className="space-between">
              <label className="row muted" style={{ fontSize: "0.78rem", cursor: "pointer" }}>
                <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} />
                Optional AI summary
              </label>
              <button
                type="submit"
                className="btn btn-primary btn-sm"
                disabled={asking || source.status !== "ready" || !question.trim()}
              >
                <Send size={13} /> {asking ? "Running..." : "Analyze"}
              </button>
            </div>
          </form>

          {error && <div className="alert alert-error">{error}</div>}

          {activeResult?.clarification_prompt && (
            <div className="alert alert-warning stack" style={{ gap: "0.45rem" }}>
              <div style={{ fontSize: "0.82rem" }}>{activeResult.clarification_prompt}</div>
              <div className="row">
                {buildQuickQuestions(source).map((q) => (
                  <button key={q} type="button" className="chip" onClick={() => setQuestion(q)}>
                    {q}
                  </button>
                ))}
              </div>
            </div>
          )}

          {activeResult?.error_message && <div className="alert alert-error">{activeResult.error_message}</div>}

          {activeResult?.ai_summary && (
            <div className="alert alert-warning" style={{ fontSize: "0.8rem" }}>
              <strong>[AI Takeaway]:</strong> {activeResult.ai_summary}
            </div>
          )}

          {showSql && activeResult?.generated_sql && (
            <div className="stack" style={{ gap: "0.35rem" }}>
              {activeResult.query_explanation && (
                <span className="muted" style={{ fontSize: "0.77rem" }}>{activeResult.query_explanation}</span>
              )}
              <pre className="sql-box">{activeResult.generated_sql}</pre>
            </div>
          )}

          {suggestions && (
            <div className="alert alert-info" style={{ fontSize: "0.79rem", padding: "0.55rem 0.7rem" }}>
              <strong>{suggestions.provider}:</strong> {suggestions.explanation}
            </div>
          )}

          <div className="row">
            {(suggestions?.suggested_questions || buildQuickQuestions(source)).map((q) => (
              <button key={q} type="button" className="chip" onClick={() => setQuestion(q)}>
                {q}
              </button>
            ))}
          </div>

          {history.length > 0 && (
            <div className="stack" style={{ gap: "0.3rem" }}>
              <span className="muted" style={{ fontSize: "0.75rem" }}>Recent Questions</span>
              <div className="row">
                {history.slice(0, 4).map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="btn btn-sm"
                    style={{ maxWidth: "100%", overflow: "hidden", textOverflow: "ellipsis" }}
                    onClick={() => setActiveResult(item)}
                  >
                    <span className={`badge badge-${item.status}`} style={{ padding: "0 0.35rem", fontSize: "0.68rem" }}>
                      {item.row_count}
                    </span>
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 180 }}>
                      {item.question}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </section>
    </div>
  );
};
