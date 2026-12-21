import React, { useEffect, useState } from "react";
import { RefreshCw, RotateCcw, Trash } from "lucide-react";
import { api } from "../api";
import type { BackgroundJob } from "../types";

interface Props {
  jobs: BackgroundJob[];
  onRefreshJobs: () => Promise<void>;
}

export const JobsPanel: React.FC<Props> = ({ jobs, onRefreshJobs }) => {
  const [cleanupNotice, setCleanupNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    onRefreshJobs();
  }, [onRefreshJobs]);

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
    <div className="glass-card stack">
      <div className="space-between">
        <div>
          <h2 className="card-title" style={{ fontSize: "1.05rem" }}>Background Processing Jobs</h2>
          <p className="muted" style={{ margin: "0.2rem 0 0", fontSize: "0.82rem" }}>
            Tracks file ingestion, PostgreSQL refresh jobs, retries, and retention cleanup.
          </p>
        </div>
        <div className="row">
          <button type="button" className="btn btn-sm" onClick={() => onRefreshJobs()}>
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
  );
};
