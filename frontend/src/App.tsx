import React, { useCallback, useEffect, useState } from "react";
import { Activity, BarChart3, FileText } from "lucide-react";
import { api } from "./api";
import { DataSourcesPanel } from "./components/DataSourcesPanel";
import { InspectAndAskPanel } from "./components/InspectAndAskPanel";
import { JobsPanel } from "./components/JobsPanel";
import { ReportsPanel } from "./components/ReportsPanel";
import type { BackgroundJob, DataSource, SavedReport } from "./types";

type Tab = "explore" | "reports" | "jobs";

export const App: React.FC = () => {
  const [tab, setTab] = useState<Tab>("explore");
  const [sources, setSources] = useState<DataSource[]>([]);
  const [selectedSourceId, setSelectedSourceId] = useState<string | null>(null);
  const [reports, setReports] = useState<SavedReport[]>([]);
  const [jobs, setJobs] = useState<BackgroundJob[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  const loadSources = useCallback(async () => {
    try {
      const data = await api.listSources();
      setSources(data);
      setSelectedSourceId((prev) =>
        prev && data.some((s) => s.id === prev) ? prev : data[0]?.id ?? null
      );
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Unable to connect to backend API.");
    }
  }, []);

  const loadReports = useCallback(async () => {
    try {
      setReports(await api.listReports());
    } catch {
      // handled by loadSources error banner if API is unreachable
    }
  }, []);

  const loadJobs = useCallback(async () => {
    try {
      setJobs(await api.listJobs());
    } catch {
      // handled above
    }
  }, []);

  useEffect(() => {
    loadSources();
    loadReports();
    loadJobs();
  }, [loadSources, loadReports, loadJobs]);

  // Poll while any job or source is still queued/processing
  useEffect(() => {
    const hasPending =
      jobs.some((j) => j.status === "queued" || j.status === "running") ||
      sources.some((s) => s.status === "pending" || s.status === "processing");
    if (!hasPending) return;
    const timer = window.setInterval(() => {
      loadJobs();
      loadSources();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [jobs, sources, loadJobs, loadSources]);

  const selectedSource = sources.find((s) => s.id === selectedSourceId) || null;
  const activeJobCount = jobs.filter((j) => j.status === "queued" || j.status === "running").length;

  return (
    <div className="app-shell">
      <header className="top-header">
        <div className="brand">
          <h1>Business Data Insights Dashboard</h1>
          <p>Upload files or connect read-only PostgreSQL to inspect data, query safely, and export reports</p>
        </div>
        <nav className="nav-tabs" aria-label="Dashboard sections">
          <button
            type="button"
            className={`nav-tab ${tab === "explore" ? "active" : ""}`}
            onClick={() => setTab("explore")}
          >
            <BarChart3 size={16} /> Inspect & Ask
          </button>
          <button
            type="button"
            className={`nav-tab ${tab === "reports" ? "active" : ""}`}
            onClick={() => setTab("reports")}
          >
            <FileText size={16} /> Saved Reports ({reports.length})
          </button>
          <button
            type="button"
            className={`nav-tab ${tab === "jobs" ? "active" : ""}`}
            onClick={() => setTab("jobs")}
          >
            <Activity size={16} /> Jobs {activeJobCount > 0 ? `(${activeJobCount} active)` : `(${jobs.length})`}
          </button>
        </nav>
      </header>

      <main className="main-layout">
        <DataSourcesPanel
          sources={sources}
          selectedSourceId={selectedSourceId}
          onSelectSource={(id) => {
            setSelectedSourceId(id);
            setTab("explore");
          }}
          onSourcesChanged={loadSources}
          onJobCreated={loadJobs}
        />

        <div className="stack">
          {loadError && (
            <div className="alert alert-error" role="alert">
              Backend connection error: {loadError}
            </div>
          )}

          {tab === "explore" && (
            <InspectAndAskPanel
              source={selectedSource}
              onSourceUpdated={loadSources}
              onReportSaved={loadReports}
            />
          )}

          {tab === "reports" && (
            <ReportsPanel reports={reports} onReportsChanged={loadReports} />
          )}

          {tab === "jobs" && <JobsPanel jobs={jobs} onRefreshJobs={loadJobs} />}
        </div>
      </main>
    </div>
  );
};
