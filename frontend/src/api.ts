import type {
  AssistantStatus,
  AssistantSuggestionResponse,
  AuthTokenResponse,
  BackgroundJob,
  BackupArtifact,
  DataSource,
  DemoDatasetInfo,
  PreparationRules,
  QuestionRecord,
  SavedReport,
  ScheduledJob,
  SourceOverview,
  UserProfile,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");
const TOKEN_KEY = "insights_auth_token";

export function getStoredToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string | null): void {
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_KEY, token);
    } else {
      window.localStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // ignore storage restriction
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = getStoredToken();
  const headers = new Headers(init?.headers || {});
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const res = await fetch(`${API_BASE}${path}`, { ...init, headers });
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
  authConfig: () => request<{ auth_required: boolean }>("/api/auth/config"),
  register: (payload: { email: string; full_name: string; password: string }) =>
    request<AuthTokenResponse>("/api/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  login: (payload: { email: string; password: string }) =>
    request<AuthTokenResponse>("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  getMe: () => request<UserProfile | null>("/api/auth/me"),

  listSources: () => request<DataSource[]>("/api/sources"),
  listDemoDatasets: () => request<DemoDatasetInfo[]>("/api/sources/demos/catalog"),
  loadDemoDataset: (demoKey: string) =>
    request<{ source: DataSource; job: BackgroundJob }>(`/api/sources/demo/${encodeURIComponent(demoKey)}`, {
      method: "POST",
    }),
  getSource: (id: string) => request<DataSource>(`/api/sources/${id}`),
  getSourceOverview: (
    id: string,
    slice?: { column: string; value: string; mode: "eq" | "contains" } | null
  ) => {
    const qs = slice
      ? `?filter_col=${encodeURIComponent(slice.column)}&filter_val=${encodeURIComponent(slice.value)}&filter_mode=${encodeURIComponent(slice.mode)}`
      : "";
    return request<SourceOverview>(`/api/sources/${id}/overview${qs}`);
  },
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

  assistantStatus: () => request<AssistantStatus>("/api/assistant/status"),
  suggestQuestions: (payload: { source_id: string; target_table?: string | null; prompt?: string }) =>
    request<AssistantSuggestionResponse>("/api/assistant/suggest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  listReports: () => request<SavedReport[]>("/api/reports"),
  createReport: (payload: {
    title: string;
    description?: string;
    question_id: string;
    visibility?: "private" | "shared";
  }) =>
    request<SavedReport>("/api/reports", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  updateReportVisibility: (reportId: string, visibility: "private" | "shared") =>
    request<SavedReport>(`/api/reports/${reportId}/visibility`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visibility }),
    }),
  updateReportPin: (reportId: string, is_pinned: boolean) =>
    request<SavedReport>(`/api/reports/${reportId}/pin`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_pinned }),
    }),
  executiveBriefingUrl: () => `${API_BASE}/api/reports/briefing/export`,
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
