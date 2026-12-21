import type {
  AssistantSuggestionResponse,
  BackgroundJob,
  BackupArtifact,
  DataSource,
  PreparationRules,
  QuestionRecord,
  SavedReport,
  ScheduledJob,
  SourceOverview,
} from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, init);
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") {
        message = data.detail;
      }
    } catch {
      // keep fallback message
    }
    throw new Error(message);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return res.json() as Promise<T>;
}

export const api = {
  listSources: () => request<DataSource[]>("/api/sources"),
  getSource: (id: string) => request<DataSource>(`/api/sources/${id}`),
  getSourceOverview: (id: string) => request<SourceOverview>(`/api/sources/${id}/overview`),
  exportCleanedSourceUrl: (id: string) => `${API_BASE}/api/sources/${id}/export-cleaned`,
  updatePreparationRules: (id: string, rules: PreparationRules) =>
    request<DataSource>(`/api/sources/${id}/preparation-rules`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(rules),
    }),

  uploadFile: (file: File, name?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (name && name.trim()) {
      form.append("name", name.trim());
    }
    return request<{ source: DataSource; job: BackgroundJob }>("/api/sources/upload", {
      method: "POST",
      body: form,
    });
  },

  connectPostgres: (payload: {
    name: string;
    host: string;
    port: number;
    database: string;
    username: string;
    password: string;
    sslmode: string;
    allowed_schemas: string[];
    allowed_tables: string[];
  }) =>
    request<DataSource>("/api/sources/postgres", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  updatePostgresAccess: (
    sourceId: string,
    payload: { allowed_schemas: string[]; allowed_tables: string[]; selected_table?: string | null }
  ) =>
    request<DataSource>(`/api/sources/${sourceId}/postgres-access`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  refreshSource: (sourceId: string) =>
    request<BackgroundJob>(`/api/sources/${sourceId}/refresh`, { method: "POST" }),

  deleteSource: (sourceId: string) =>
    request<void>(`/api/sources/${sourceId}`, { method: "DELETE" }),

  askQuestion: (payload: {
    source_id: string;
    question: string;
    target_table?: string | null;
    use_ai_assistant?: boolean;
  }) =>
    request<QuestionRecord>("/api/questions/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  listQuestions: (sourceId?: string) =>
    request<QuestionRecord[]>(
      sourceId ? `/api/questions?source_id=${encodeURIComponent(sourceId)}` : "/api/questions"
    ),

  suggestQuestions: (payload: { source_id: string; target_table?: string | null; prompt?: string }) =>
    request<AssistantSuggestionResponse>("/api/assistant/suggest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  listReports: () => request<SavedReport[]>("/api/reports"),
  createReport: (payload: { title: string; description?: string; question_id: string }) =>
    request<SavedReport>("/api/reports", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  deleteReport: (reportId: string) =>
    request<void>(`/api/reports/${reportId}`, { method: "DELETE" }),
  reportExportUrl: (reportId: string, format: "csv" | "json") =>
    `${API_BASE}/api/reports/${reportId}/export?format=${format}`,

  listJobs: () => request<BackgroundJob[]>("/api/jobs"),
  getJob: (jobId: string) => request<BackgroundJob>(`/api/jobs/${jobId}`),
  retryJob: (jobId: string) => request<BackgroundJob>(`/api/jobs/${jobId}/retry`, { method: "POST" }),
  runCleanup: () => request<{ status: string; removed_sources: number; removed_history: number }>("/api/jobs/cleanup", { method: "POST" }),

  listSchedules: () => request<ScheduledJob[]>("/api/jobs/schedules"),
  createSchedule: (payload: {
    name: string;
    job_type: "backup_workspace" | "refresh_source" | "cleanup_expired";
    source_id?: string | null;
    interval_minutes: number;
    enabled?: boolean;
  }) =>
    request<ScheduledJob>("/api/jobs/schedules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  updateSchedule: (id: string, payload: { enabled?: boolean; interval_minutes?: number }) =>
    request<ScheduledJob>(`/api/jobs/schedules/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  runScheduleNow: (id: string) => request<BackgroundJob>(`/api/jobs/schedules/${id}/run`, { method: "POST" }),
  deleteSchedule: (id: string) => request<void>(`/api/jobs/schedules/${id}`, { method: "DELETE" }),
  listBackups: () => request<BackupArtifact[]>("/api/jobs/backups"),
  backupDownloadUrl: (filename: string) => `${API_BASE}/api/jobs/backups/${encodeURIComponent(filename)}`,
};
