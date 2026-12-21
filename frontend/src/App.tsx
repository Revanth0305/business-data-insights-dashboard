import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BarChart3,
  Cpu,
  Database,
  FileSearch,
  FileText,
  LayoutGrid,
  LogIn,
  LogOut,
  RefreshCw,
  Search,
  ShieldCheck,
  Upload,
} from "lucide-react";
import { api, getStoredToken, setStoredToken } from "./api";
import { AuthModal } from "./components/AuthModal";
import { DataSourcesPanel } from "./components/DataSourcesPanel";
import { ExecutiveBoardPanel } from "./components/ExecutiveBoardPanel";
import { InspectAndAskPanel } from "./components/InspectAndAskPanel";
import { JobsPanel } from "./components/JobsPanel";
import { ReportsPanel } from "./components/ReportsPanel";
import type {
  AssistantStatus,
  BackgroundJob,
  DataSource,
  SavedReport,
  SourceOverview,
  UserProfile,
} from "./types";

type NavSection = "dashboard" | "board" | "sources" | "inspector" | "reports" | "jobs";

export const App: React.FC = () => {
  const [section, setSection] = useState<NavSection>("dashboard");
  const [sources, setSources] = useState<DataSource[]>([]);
  const [selectedSourceId, setSelectedSourceId] = useState<string | null>(null);
  const [overview, setOverview] = useState<SourceOverview | null>(null);
  const [reports, setReports] = useState<SavedReport[]>([]);
  const [jobs, setJobs] = useState<BackgroundJob[]>([]);
  const [sourceFilter, setSourceFilter] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);

  const [authRequired, setAuthRequired] = useState(false);
  const [currentUser, setCurrentUser] = useState<UserProfile | null>(null);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [assistantStatus, setAssistantStatus] = useState<AssistantStatus | null>(null);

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
      // handled above
    }
  }, []);

  const loadJobs = useCallback(async () => {
    try {
      setJobs(await api.listJobs());
    } catch {
      // handled above
    }
  }, []);

  const loadAll = useCallback(async () => {
    await Promise.all([loadSources(), loadReports(), loadJobs()]);
  }, [loadSources, loadReports, loadJobs]);

  useEffect(() => {
    api
      .authConfig()
      .then((cfg) => {
        setAuthRequired(cfg.auth_required);
        if (getStoredToken()) {
          return api.getMe().then((u) => {
            setCurrentUser(u);
            if (cfg.auth_required && !u) setAuthModalOpen(true);
          });
        }
        if (cfg.auth_required) setAuthModalOpen(true);
      })
      .catch(() => {});

    api.assistantStatus().then(setAssistantStatus).catch(() => {});
    loadAll();
  }, [loadAll]);

  const selectedSource = sources.find((s) => s.id === selectedSourceId) || null;

  useEffect(() => {
    if (!selectedSource || selectedSource.status !== "ready") {
      setOverview(null);
      return;
    }
    api
      .getSourceOverview(selectedSource.id)
      .then(setOverview)
      .catch(() => setOverview(null));
  }, [selectedSource?.id, selectedSource?.status, selectedSource?.updated_at]);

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

  const activeJobCount = jobs.filter((j) => j.status === "queued" || j.status === "running").length;
  const pinnedCount = reports.filter((r) => r.is_pinned).length;
  const hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  const filteredSources = sources.filter((s) =>
    s.name.toLowerCase().includes(sourceFilter.trim().toLowerCase())
  );

  async function handleQuickRefresh() {
    if (!selectedSource) return;
    await api.refreshSource(selectedSource.id);
    await loadSources();
    await loadJobs();
  }

  function handleLogout() {
    setStoredToken(null);
    setCurrentUser(null);
    if (authRequired) {
      setAuthModalOpen(true);
    }
    loadAll();
  }

  return (
    <div className="shell">
      <AuthModal
        open={authModalOpen}
        required={authRequired && !currentUser}
        onClose={() => setAuthModalOpen(false)}
        onAuthenticated={(u) => {
          setCurrentUser(u);
          loadAll();
        }}
      />

      {/* Left Navigation Rail */}
      <aside className="sidebar" aria-label="Workspace Navigation">
        <div className="brand-row">
          <div className="brand-mark">
            <div className="brand-icon">BI</div>
            <div>
              <div className="brand-title">InsightPulse</div>
              <div className="brand-sub">Business Data Dashboard</div>
            </div>
          </div>
          <span className="badge badge-queued">{currentUser ? "Team" : "Local"}</span>
        </div>

        <div className="sidebar-search">
          <Search size={14} className="sidebar-search-icon" />
          <input
            aria-label="Filter datasets"
            placeholder="Search datasets..."
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value)}
          />
        </div>

        <nav className="nav-group" aria-label="Overview sections">
          <div className="nav-section-label">Overview</div>
          <button
            type="button"
            className={`nav-item ${section === "dashboard" ? "active" : ""}`}
            onClick={() => setSection("dashboard")}
          >
            <span className="nav-item-left"><BarChart3 size={16} /> Dashboard & Ask</span>
          </button>
          <button
            type="button"
            className={`nav-item ${section === "board" ? "active" : ""}`}
            onClick={() => setSection("board")}
          >
            <span className="nav-item-left"><LayoutGrid size={16} /> Executive Board</span>
            <span className="nav-count">{pinnedCount}</span>
          </button>
          <button
            type="button"
            className={`nav-item ${section === "sources" ? "active" : ""}`}
            onClick={() => setSection("sources")}
          >
            <span className="nav-item-left"><Database size={16} /> Data Sources</span>
            <span className="nav-count">{sources.length}</span>
          </button>
          <button
            type="button"
            className={`nav-item ${section === "inspector" ? "active" : ""}`}
            onClick={() => setSection("inspector")}
          >
            <span className="nav-item-left"><FileSearch size={16} /> Data Inspector</span>
          </button>
        </nav>

        <nav className="nav-group" aria-label="Workspace sections">
          <div className="nav-section-label">Workspace</div>
          <button
            type="button"
            className={`nav-item ${section === "reports" ? "active" : ""}`}
            onClick={() => setSection("reports")}
          >
            <span className="nav-item-left"><FileText size={16} /> Saved Reports</span>
            <span className="nav-count">{reports.length}</span>
          </button>
          <button
            type="button"
            className={`nav-item ${section === "jobs" ? "active" : ""}`}
            onClick={() => setSection("jobs")}
          >
            <span className="nav-item-left"><Activity size={16} /> Background Jobs</span>
            <span className="nav-count">{activeJobCount > 0 ? activeJobCount : jobs.length}</span>
          </button>
        </nav>

        {filteredSources.length > 0 && (
          <div className="nav-group">
            <div className="nav-section-label">Datasets</div>
            <div className="sidebar-sources-mini">
              {filteredSources.map((src) => (
                <button
                  key={src.id}
                  type="button"
                  className={`mini-source-btn ${src.id === selectedSourceId ? "active" : ""}`}
                  onClick={() => {
                    setSelectedSourceId(src.id);
                    if (section === "sources" || section === "reports" || section === "jobs") {
                      setSection("dashboard");
                    }
                  }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {src.name}
                  </span>
                  <span style={{ fontSize: "0.7rem", color: "#94a3b8" }}>
                    {src.source_type.toUpperCase()}
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="sidebar-footer">
          <div className="space-between">
            <strong style={{ fontSize: "0.8rem" }}>
              {currentUser ? currentUser.full_name : selectedSource ? selectedSource.name : "Local Workspace"}
            </strong>
            <ShieldCheck size={14} color="#34d399" />
          </div>
          <span className="muted" style={{ fontSize: "0.73rem" }}>
            {currentUser
              ? currentUser.email
              : selectedSource
              ? `${selectedSource.source_type.toUpperCase()} · ${selectedSource.row_count ?? 0} rows`
              : "Upload CSV, Excel, JSON or Postgres"}
          </span>
          <div className="row" style={{ marginTop: "0.25rem" }}>
            {currentUser ? (
              <button type="button" className="btn btn-sm" onClick={handleLogout} style={{ width: "100%" }}>
                <LogOut size={12} /> Sign Out
              </button>
            ) : (
              <button type="button" className="btn btn-sm" onClick={() => setAuthModalOpen(true)} style={{ width: "100%" }}>
                <LogIn size={12} /> Account / Team Login
              </button>
            )}
          </div>
        </div>
      </aside>

      {/* Main Workspace */}
      <main className="workspace">
        <header className="topbar">
          <div>
            <h1 className="topbar-title">
              {section === "dashboard" &&
                (selectedSource
                  ? `${greeting}${currentUser ? `, ${currentUser.full_name.split(" ")[0]}` : ""} · ${selectedSource.name}`
                  : `${greeting} · Business Data Insights`)}
              {section === "board" && "Pinned Executive Board"}
              {section === "sources" && "Data Sources & Connections"}
              {section === "inspector" && (selectedSource ? `Inspector · ${selectedSource.name}` : "Dataset Inspector")}
              {section === "reports" && "Saved Reports & Exports"}
              {section === "jobs" && "Background Processing Jobs"}
            </h1>
            <p className="topbar-sub">
              {selectedSource
                ? `${selectedSource.source_type.toUpperCase()} source · ${(selectedSource.row_count ?? 0).toLocaleString()} rows · ${selectedSource.column_count ?? 0} columns`
                : "Bring in business files or read-only PostgreSQL tables to inspect, query safely, and visualize."}
            </p>
          </div>

          <div className="topbar-actions">
            {assistantStatus && (
              <span
                className={`badge ${assistantStatus.available ? "badge-ready" : "badge-queued"}`}
                title={`Query engine: ${assistantStatus.provider} (${assistantStatus.model})`}
              >
                <Cpu size={12} /> {assistantStatus.available ? `AI: ${assistantStatus.provider}` : "Local Engine"}
              </span>
            )}
            {sources.length > 0 && (
              <select
                aria-label="Active dataset"
                className="select-inline"
                value={selectedSourceId || ""}
                onChange={(e) => setSelectedSourceId(e.target.value)}
              >
                {sources.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name} ({s.source_type.toUpperCase()})
                  </option>
                ))}
              </select>
            )}
            <button type="button" className="btn" onClick={() => setSection("sources")}>
              <Upload size={14} /> Add Source
            </button>
            {selectedSource && (
              <button type="button" className="btn" onClick={handleQuickRefresh} aria-label="Refresh active source">
                <RefreshCw size={14} /> Refresh
              </button>
            )}
          </div>
        </header>

        {loadError && (
          <div className="alert alert-error" role="alert">
            Backend connection error: {loadError}
          </div>
        )}

        {(section === "dashboard" || section === "inspector") && (
          <InspectAndAskPanel
            source={selectedSource}
            overview={overview}
            mode={section}
            reportsCount={reports.length}
            onSourceUpdated={loadSources}
            onReportSaved={loadReports}
            onGoToSources={() => setSection("sources")}
            onSelectSource={(id) => {
              setSelectedSourceId(id);
              setSection("dashboard");
            }}
          />
        )}

        {section === "board" && (
          <ExecutiveBoardPanel
            reports={reports}
            onReportsChanged={loadReports}
            onGoToReports={() => setSection("reports")}
          />
        )}

        {section === "sources" && (
          <DataSourcesPanel
            sources={sources}
            selectedSourceId={selectedSourceId}
            onSelectSource={(id) => {
              setSelectedSourceId(id);
              setSection("dashboard");
            }}
            onSourcesChanged={loadSources}
            onJobCreated={loadJobs}
          />
        )}

        {section === "reports" && (
          <ReportsPanel reports={reports} onReportsChanged={loadReports} />
        )}

        {section === "jobs" && <JobsPanel jobs={jobs} sources={sources} onRefreshJobs={loadJobs} />}
      </main>
    </div>
  );
};
