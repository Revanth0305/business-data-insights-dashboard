import React, { useEffect, useState } from "react";
import { BookmarkPlus, Send, Sparkles } from "lucide-react";
import { api } from "../api";
import type { AssistantSuggestionResponse, DataSource, QuestionRecord } from "../types";
import { ChartRenderer } from "./ChartRenderer";

interface Props {
  source: DataSource | null;
  onSourceUpdated: () => Promise<void>;
  onReportSaved: () => Promise<void>;
}

export const InspectAndAskPanel: React.FC<Props> = ({ source, onSourceUpdated, onReportSaved }) => {
  const [question, setQuestion] = useState("");
  const [useAi, setUseAi] = useState(false);
  const [asking, setAsking] = useState(false);
  const [history, setHistory] = useState<QuestionRecord[]>([]);
  const [activeResult, setActiveResult] = useState<QuestionRecord | null>(null);
  const [suggestions, setSuggestions] = useState<AssistantSuggestionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showSchema, setShowSchema] = useState(true);
  const [showSql, setShowSql] = useState(true);

  const [saveTitle, setSaveTitle] = useState("");
  const [saveDesc, setSaveDesc] = useState("");
  const [savingReport, setSavingReport] = useState(false);
  const [saveNotice, setSaveNotice] = useState<string | null>(null);

  useEffect(() => {
    setActiveResult(null);
    setSuggestions(null);
    setError(null);
    setSaveNotice(null);
    if (!source) {
      setHistory([]);
      return;
    }
    api.listQuestions(source.id).then((items) => {
      setHistory(items);
      if (items.length > 0) setActiveResult(items[0]);
    }).catch(() => {});
  }, [source?.id]);

  if (!source) {
    return (
      <div className="card">
        <h2>Inspect & Ask Questions</h2>
        <p className="muted">Select or upload a data source on the left to inspect its schema, preview rows, and ask questions.</p>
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

  async function handleAsk(e: React.FormEvent) {
    e.preventDefault();
    if (!source || !question.trim()) return;
    setAsking(true);
    setError(null);
    setSaveNotice(null);
    try {
      const res = await api.askQuestion({
        source_id: source.id,
        question: question.trim(),
        target_table: source.source_type === "postgres" ? source.selected_table : null,
        use_ai_assistant: useAi,
      });
      setActiveResult(res);
      setHistory((prev) => [res, ...prev]);
      setSaveTitle(question.trim().slice(0, 80));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to answer question.");
    } finally {
      setAsking(false);
    }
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
      });
      setSaveNotice("Report saved! View or export it in the Saved Reports tab.");
      setSaveDesc("");
      await onReportSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save report.");
    } finally {
      setSavingReport(false);
    }
  }

  return (
    <div className="stack">
      {/* Inspection Header */}
      <section className="card stack" aria-label="Dataset inspection">
        <div className="space-between">
          <div>
            <h2 style={{ margin: 0 }}>{source.name}</h2>
            <span className="muted">
              Type: <strong>{source.source_type.toUpperCase()}</strong>
              {source.row_count !== null ? ` • ${source.row_count.toLocaleString()} rows` : ""}
              {source.column_count !== null ? ` • ${source.column_count} columns` : ""}
              {source.selected_table ? ` • Active table: ${source.selected_table}` : ""}
            </span>
          </div>
          <button type="button" className="btn btn-sm" onClick={() => setShowSchema((s) => !s)}>
            {showSchema ? "Hide Schema & Preview" : "Show Schema & Preview"}
          </button>
        </div>

        {source.status !== "ready" && (
          <div className={`alert ${source.status === "failed" ? "alert-error" : "alert-info"}`}>
            Source status: <strong>{source.status}</strong>.{" "}
            {source.error_message || "Wait for background processing to complete before querying."}
          </div>
        )}

        {source.source_type === "postgres" && source.pg_available_tables.length > 0 && (
          <div className="field" style={{ maxWidth: 420 }}>
            <label htmlFor="pg-table-select">Select PostgreSQL Table (Read-Only)</label>
            <select
              id="pg-table-select"
              value={source.selected_table || ""}
              onChange={(e) => handleTableChange(e.target.value)}
            >
              <option value="" disabled>
                Choose a table...
              </option>
              {source.pg_available_tables.map((t) => (
                <option key={t.full_name} value={t.full_name}>
                  {t.full_name} ({t.table_type})
                </option>
              ))}
            </select>
          </div>
        )}

        {source.preparation_notes.length > 0 && (
          <div className="alert alert-info">
            <strong>Preparation & Transparency Notes:</strong>
            <ul style={{ margin: "0.35rem 0 0 1.2rem", padding: 0 }}>
              {source.preparation_notes.map((note, idx) => (
                <li key={idx}>{note}</li>
              ))}
            </ul>
          </div>
        )}

        {showSchema && source.columns_metadata.length > 0 && (
          <div className="stack">
            <h3 style={{ margin: 0, fontSize: "0.98rem" }}>Columns & Quality Checks</h3>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Column</th>
                    <th>Inferred Type</th>
                    <th>Missing</th>
                    <th>Distinct</th>
                    <th>Sample Values</th>
                    <th>Notes / Warnings</th>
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
                      <td style={{ color: col.warnings.length ? "var(--warning)" : "var(--text-muted)" }}>
                        {col.warnings.join(" ") || "OK"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {source.preview_rows.length > 0 && (
              <div className="stack">
                <h3 style={{ margin: 0, fontSize: "0.98rem" }}>
                  Data Preview (first {source.preview_rows.length} rows)
                </h3>
                <div className="table-scroll" style={{ maxHeight: 260 }}>
                  <table className="data-table">
                    <thead>
                      <tr>
                        {Object.keys(source.preview_rows[0]).map((col) => (
                          <th key={col}>{col}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {source.preview_rows.slice(0, 15).map((r, idx) => (
                        <tr key={idx}>
                          {Object.keys(source.preview_rows[0]).map((col) => (
                            <td key={col}>{r[col] === null || r[col] === undefined ? "—" : String(r[col])}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        )}
      </section>

      {/* Ask Question Box */}
      <section className="card stack" aria-label="Ask a question">
        <div className="space-between">
          <h3 style={{ margin: 0 }}>Ask a Question in Everyday Language</h3>
          <button
            type="button"
            className="btn btn-sm"
            onClick={handleGetSuggestions}
            disabled={source.status !== "ready"}
          >
            <Sparkles size={14} /> Suggest Questions
          </button>
        </div>

        {suggestions && (
          <div className="alert alert-info stack">
            <div>
              <strong>Assistant ({suggestions.provider}):</strong> {suggestions.explanation}
            </div>
            <div className="row">
              {suggestions.suggested_questions.map((q) => (
                <button key={q} type="button" className="chip" onClick={() => setQuestion(q)}>
                  {q}
                </button>
              ))}
            </div>
          </div>
        )}

        <form onSubmit={handleAsk} className="stack">
          <div className="field">
            <label htmlFor="nl-question">Your Question</label>
            <textarea
              id="nl-question"
              rows={2}
              placeholder="e.g., What were monthly sales over the past year? or Show the top 10 products by revenue."
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              disabled={source.status !== "ready"}
            />
          </div>
          <div className="space-between">
            <label className="row" style={{ fontSize: "0.88rem", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={useAi}
                onChange={(e) => setUseAi(e.target.checked)}
              />
              Add optional AI plain-language takeaway (if configured)
            </label>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={asking || source.status !== "ready" || !question.trim()}
            >
              <Send size={15} /> {asking ? "Analyzing..." : "Run Safe Analysis"}
            </button>
          </div>
        </form>

        {error && (
          <div className="alert alert-error" role="alert">
            {error}
          </div>
        )}
      </section>

      {/* Active Result */}
      {activeResult && (
        <section className="card stack" aria-label="Analysis Result">
          <div className="space-between">
            <div>
              <span className={`badge badge-${activeResult.status}`}>{activeResult.status.replace("_", " ")}</span>
              {activeResult.execution_ms !== null && (
                <span className="muted" style={{ marginLeft: "0.6rem" }}>
                  {activeResult.execution_ms} ms • {activeResult.row_count} row(s)
                  {activeResult.truncated ? " (capped at limit)" : ""}
                </span>
              )}
            </div>
            {activeResult.generated_sql && (
              <button type="button" className="btn btn-sm" onClick={() => setShowSql((s) => !s)}>
                {showSql ? "Hide Query / Plan" : "Show Query / Plan"}
              </button>
            )}
          </div>

          {activeResult.clarification_prompt && (
            <div className="alert alert-warning">{activeResult.clarification_prompt}</div>
          )}

          {activeResult.error_message && (
            <div className="alert alert-error">{activeResult.error_message}</div>
          )}

          {activeResult.summary && (
            <div className="alert alert-info">
              <strong>Computed Result Summary:</strong> {activeResult.summary}
            </div>
          )}

          {activeResult.ai_summary && (
            <div className="alert alert-warning">
              <strong>[AI Explanation — grounded in computed rows]:</strong> {activeResult.ai_summary}
            </div>
          )}

          {showSql && activeResult.generated_sql && (
            <div className="stack">
              {activeResult.query_explanation && (
                <p className="muted" style={{ margin: 0 }}>{activeResult.query_explanation}</p>
              )}
              <pre className="sql-box">{activeResult.generated_sql}</pre>
            </div>
          )}

          <ChartRenderer
            config={activeResult.chart_config}
            rows={activeResult.rows}
            sourceLabel={source.selected_table ? `${source.name} (${source.selected_table})` : source.name}
          />

          {activeResult.rows.length > 0 && (
            <div className="table-scroll" style={{ maxHeight: 340 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    {activeResult.columns.map((c) => (
                      <th key={c}>{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {activeResult.rows.map((row, idx) => (
                    <tr key={idx}>
                      {activeResult.columns.map((c) => (
                        <td key={c}>{row[c] === null || row[c] === undefined ? "—" : String(row[c])}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {activeResult.status === "answered" && (
            <form onSubmit={handleSaveReport} className="card stack" style={{ background: "var(--surface-alt)" }}>
              <strong style={{ fontSize: "0.95rem" }}>Save as Report</strong>
              <div className="grid-2">
                <div className="field">
                  <label htmlFor="report-title">Report Title</label>
                  <input
                    id="report-title"
                    required
                    value={saveTitle}
                    onChange={(e) => setSaveTitle(e.target.value)}
                    placeholder="Monthly Sales Report"
                  />
                </div>
                <div className="field">
                  <label htmlFor="report-desc">Notes (optional)</label>
                  <input
                    id="report-desc"
                    value={saveDesc}
                    onChange={(e) => setSaveDesc(e.target.value)}
                    placeholder="Context or takeaway"
                  />
                </div>
              </div>
              <div className="row">
                <button type="submit" className="btn btn-primary btn-sm" disabled={savingReport}>
                  <BookmarkPlus size={14} /> {savingReport ? "Saving..." : "Save Report"}
                </button>
                {saveNotice && <span style={{ color: "var(--success)", fontSize: "0.88rem" }}>{saveNotice}</span>}
              </div>
            </form>
          )}
        </section>
      )}

      {/* Question History */}
      {history.length > 0 && (
        <section className="card stack" aria-label="Question History">
          <h3 style={{ margin: 0 }}>Recent Questions ({history.length})</h3>
          <div className="stack">
            {history.slice(0, 10).map((item) => (
              <button
                key={item.id}
                type="button"
                className="source-item"
                style={{ textAlign: "left" }}
                onClick={() => setActiveResult(item)}
              >
                <div className="space-between">
                  <strong>{item.question}</strong>
                  <span className={`badge badge-${item.status}`}>{item.status}</span>
                </div>
                <div className="muted" style={{ fontSize: "0.82rem" }}>
                  {item.summary || item.clarification_prompt || item.error_message}
                </div>
              </button>
            ))}
          </div>
        </section>
      )}
    </div>
  );
};
