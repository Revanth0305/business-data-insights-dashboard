import React, { useCallback, useEffect, useState } from "react";
import { Archive, CalendarClock, Play, Plus, RefreshCw, RotateCcw, Trash, Trash2 } from "lucide-react";
import { api } from "../api";
import type { BackgroundJob, BackupArtifact, DataSource, ScheduledJob } from "../types";

interface Props {
  jobs: BackgroundJob[];
  sources?: DataSource[];
  onRefreshJobs: () => Promise<void>;
}

export const JobsPanel: React.FC<Props> = ({ jobs, sources = [], onRefreshJobs }) => {
  const [schedules, setSchedules] = useState<ScheduledJob[]>([]);
  const [backups, setBackups] = useState<BackupArtifact[]>([]);
  const [schedName, setSchedName] = useState("Daily Workspace Backup");
  const [schedType, setSchedType] = useState<"backup_workspace" | "refresh_source" | "cleanup_expired">(
    "backup_workspace"
  );
  const [schedSourceId, setSchedSourceId] = useState<string>("");
  const [schedInterval, setSchedInterval] = useState("1440");
  const [busy, setBusy] = useState(false);
  const [cleanupNotice, setCleanupNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadExtras = useCallback(async () => {
    try {
      const [sList, bList] = await Promise.all([api.listSchedules(), api.listBackups()]);
      setSchedules(sList);
      setBackups(bList);
    } catch {
      // handled cleanly
    }
  }, []);

  useEffect(() => {
    onRefreshJobs();
    loadExtras();
  }, [onRefreshJobs, loadExtras]);

  async function handleCreateSchedule(e: React.FormEvent) {
    e.preventDefault();
    if (!schedName.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await api.createSchedule({
        name: schedName.trim(),
        job_type: schedType,
        source_id: schedType === "refresh_source" ? schedSourceId || sources[0]?.id || null : null,
        interval_minutes: Math.max(5, Number(schedInterval) || 1440),
        enabled: true,
      });
      await loadExtras();
      setCleanupNotice(`Created schedule '${schedName.trim()}'.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create schedule.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRunSchedule(id: string) {
    setError(null);
    try {
      await api.runScheduleNow(id);
      await onRefreshJobs();
      await loadExtras();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to run schedule.");
    }
  }

  async function handleToggleSchedule(s: ScheduledJob) {
    setError(null);
    try {
      await api.updateSchedule(s.id, { enabled: !s.enabled });
      await loadExtras();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update schedule.");
    }
  }

  async function handleDeleteSchedule(id: string) {
    setError(null);
    try {
      await api.deleteSchedule(id);
      await loadExtras();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete schedule.");
    }
  }

  async function handleRetry(jobId: string) {
    setError(null);
    try {
      await api.retryJob(jobId);
      await onRefreshJobs();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Retry failed.");
    }
  }

  async function handleCleanup() {
    setError(null);
    try {
      const res = await api.runCleanup();
      setCleanupNotice(
        `Retention cleanup completed: removed ${res.removed_sources} expired source(s) and ${res.removed_history} aged history record(s).`
      );
      await onRefreshJobs();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cleanup failed.");
    }
  }

  return (
    <div className="stack">
      {/* Schedules & Workspace Backups */}
      <div className="bento-main" style={{ alignItems: "start" }}>
        <div className="glass-card stack">
          <div className="space-between">
            <div className="row" style={{ gap: "0.5rem" }}>
              <CalendarClock size={18} color="#818cf8" />
              <h2 className="card-title" style={{ margin: 0 }}>
                Scheduled Backups & Refreshes ({schedules.length})
              </h2>
            </div>
          </div>

          <form onSubmit={handleCreateSchedule} className="stack" style={{ gap: "0.6rem" }}>
            <div className="grid-2">
              <div className="field">
                <label htmlFor="sched-name">Schedule Name</label>
                <input
                  id="sched-name"
                  required
                  value={schedName}
                  onChange={(e) => setSchedName(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="sched-type">Job Type</label>
                <select
                  id="sched-type"
                  value={schedType}
                  onChange={(e) =>
                    setSchedType(e.target.value as "backup_workspace" | "refresh_source" | "cleanup_expired")
                  }
                >
                  <option value="backup_workspace">Workspace Backup Snapshot</option>
                  <option value="refresh_source">Refresh Data Source</option>
                  <option value="cleanup_expired">Retention Cleanup</option>
                </select>
              </div>
            </div>
            <div className="grid-2">
              <div className="field">
                <label htmlFor="sched-interval">Interval (minutes)</label>
                <select
                  id="sched-interval"
                  value={schedInterval}
                  onChange={(e) => setSchedInterval(e.target.value)}
                >
                  <option value="60">Every Hour (60m)</option>
                  <option value="360">Every 6 Hours (360m)</option>
                  <option value="1440">Daily (1440m)</option>
                  <option value="10080">Weekly (10080m)</option>
                </select>
              </div>
              {schedType === "refresh_source" && (
                <div className="field">
                  <label htmlFor="sched-source">Target Source</label>
                  <select
                    id="sched-source"
                    value={schedSourceId || sources[0]?.id || ""}
                    onChange={(e) => setSchedSourceId(e.target.value)}
                  >
                    {sources.map((s) => (
                      <option key={s.id} value={s.id}>{s.name}</option>
                    ))}
                  </select>
                </div>
              )}
            </div>
            <button type="submit" className="btn btn-primary btn-sm" disabled={busy} style={{ alignSelf: "flex-start" }}>
              <Plus size={14} /> Add Schedule
            </button>
          </form>

          {schedules.length > 0 && (
            <div className="stack">
              {schedules.map((s) => (
                <div key={s.id} className="source-item" style={{ cursor: "default" }}>
                  <div className="space-between">
                    <div>
                      <strong>{s.name}</strong>{" "}
                      <span className="muted" style={{ fontSize: "0.78rem" }}>
                        ({s.job_type} · every {s.interval_minutes}m)
                      </span>
                    </div>
                    <div className="row">
                      <span className={`badge ${s.enabled ? "badge-ready" : "badge-queued"}`}>
                        {s.enabled ? "Enabled" : "Paused"}
                      </span>
                      <button type="button" className="btn btn-sm" onClick={() => handleRunSchedule(s.id)}>
                        <Play size={12} /> Run Now
                      </button>
                      <button type="button" className="btn btn-sm" onClick={() => handleToggleSchedule(s)}>
                        {s.enabled ? "Pause" : "Enable"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        onClick={() => handleDeleteSchedule(s.id)}
                        aria-label={`Delete schedule ${s.name}`}
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>
                  </div>
                  <div className="muted" style={{ fontSize: "0.77rem", marginTop: "0.25rem" }}>
                    Last run: {s.last_run_at ? new Date(s.last_run_at).toLocaleString() : "Never"} · Next:{" "}
                    {s.next_run_at ? new Date(s.next_run_at).toLocaleString() : "—"}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Backup Snapshots */}
        <div className="glass-card stack">
          <div className="row" style={{ gap: "0.5rem" }}>
            <Archive size={18} color="#22d3ee" />
            <h2 className="card-title" style={{ margin: 0 }}>
              Backup Snapshots ({backups.length})
            </h2>
          </div>
          {backups.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>
              No backup snapshots yet. Create a Workspace Backup schedule and click "Run Now" to generate a credential-free JSON snapshot.
            </p>
          ) : (
            <div className="stack">
              {backups.map((b) => (
                <div key={b.filename} className="source-item" style={{ cursor: "default" }}>
                  <div className="space-between">
                    <div>
                      <strong style={{ fontSize: "0.84rem" }}>{b.filename}</strong>
                      <div className="muted" style={{ fontSize: "0.76rem" }}>
                        {(b.size_bytes / 1024).toFixed(1)} KB · {new Date(b.created_at).toLocaleString()}
                      </div>
                    </div>
                    <a className="btn btn-sm" href={api.backupDownloadUrl(b.filename)} download>
                      Download JSON
                    </a>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Background Job Queue */}
      <div className="glass-card stack">
        <div className="space-between">
          <div>
            <h2 className="card-title" style={{ fontSize: "1.05rem" }}>Background Job History ({jobs.length})</h2>
            <p className="muted" style={{ margin: "0.2rem 0 0", fontSize: "0.82rem" }}>
              Tracks file ingestion, PostgreSQL refresh, backup snapshots, retries, and retention cleanup.
            </p>
          </div>
          <div className="row">
            <button type="button" className="btn btn-sm" onClick={() => { onRefreshJobs(); loadExtras(); }}>
              <RefreshCw size={14} /> Refresh Status
            </button>
            <button type="button" className="btn btn-sm" onClick={handleCleanup}>
              <Trash size={14} /> Run Retention Cleanup
            </button>
          </div>
        </div>

        {cleanupNotice && <div className="alert alert-info">{cleanupNotice}</div>}
        {error && <div className="alert alert-error">{error}</div>}

        {jobs.length === 0 ? (
          <p className="muted">No background jobs recorded yet.</p>
        ) : (
          <div className="stack">
            {jobs.map((job) => (
              <div key={job.id} className="source-item" style={{ cursor: "default" }}>
                <div className="space-between">
                  <div>
                    <strong>{job.job_type}</strong>{" "}
                    <span className="muted" style={{ fontSize: "0.78rem" }}>
                      ID: <code>{job.id.slice(0, 8)}</code> · Attempts: {job.attempt_count}/{job.max_attempts}
                    </span>
                  </div>
                  <div className="row">
                    <span className={`badge badge-${job.status}`}>{job.status}</span>
                    {job.status === "failed" && job.attempt_count < job.max_attempts && (
                      <button type="button" className="btn btn-sm" onClick={() => handleRetry(job.id)}>
                        <RotateCcw size={13} /> Retry
                      </button>
                    )}
                  </div>
                </div>
                <div className="progress-track" style={{ margin: "0.55rem 0" }}>
                  <div className="progress-fill" style={{ width: `${job.progress_pct}%` }} />
                </div>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  {job.status_message || "—"} · Created {new Date(job.created_at).toLocaleString()}
                </div>
                {job.error_message && (
                  <div style={{ color: "#fda4af", fontSize: "0.82rem", marginTop: "0.3rem" }}>
                    Error: {job.error_message}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
