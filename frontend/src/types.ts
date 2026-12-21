export type SourceType = "csv" | "excel" | "json" | "postgres";
export type SourceStatus = "pending" | "processing" | "ready" | "failed";

export interface ColumnInfo {
  name: string;
  inferred_type: string;
  nullable: boolean;
  missing_count: number;
  missing_pct: number;
  distinct_count: number;
  sample_values: unknown[];
  top_values?: unknown[];
  warnings: string[];
}

export interface AvailableTableInfo {
  schema_name: string;
  table_name: string;
  full_name: string;
  table_type: string;
}

export interface TableRelationship {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  constraint_name?: string | null;
}

export interface PreparationRules {
  drop_columns: string[];
  rename_columns: Record<string, string>;
  fill_missing: Record<string, string>;
  deduplicate: boolean;
}

export interface DataSource {
  id: string;
  name: string;
  source_type: SourceType;
  status: SourceStatus;
  error_message: string | null;
  original_filename: string | null;
  file_size_bytes: number | null;
  pg_host: string | null;
  pg_port: number | null;
  pg_database: string | null;
  pg_username: string | null;
  pg_sslmode: string | null;
  pg_allowed_schemas: string[];
  pg_allowed_tables: string[];
  pg_available_tables: AvailableTableInfo[];
  pg_relationships?: TableRelationship[];
  selected_table: string | null;
  row_count: number | null;
  column_count: number | null;
  columns_metadata: ColumnInfo[];
  preview_rows: Record<string, unknown>[];
  preparation_notes: string[];
  preparation_rules?: PreparationRules;
  created_at: string;
  updated_at: string;
  expires_at: string | null;
}

export interface ChartSeries {
  data_key: string;
  label: string;
}

export interface ChartConfig {
  chart_type: "bar" | "line" | "area" | "pie";
  title: string;
  x_key: string;
  x_label: string;
  y_label: string;
  series: ChartSeries[];
}

export interface QueryLineage {
  source_name: string;
  source_type: string;
  target_table?: string | null;
  engine: string;
  rows_scanned: number;
  rows_returned: number;
  filters_applied: string[];
  prep_rules_applied: string[];
  execution_ms?: number | null;
}

export interface QuestionRecord {
  id: string;
  source_id: string;
  target_table: string | null;
  question: string;
  status: "answered" | "clarification_needed" | "insufficient_data" | "error";
  clarification_prompt: string | null;
  summary: string | null;
  generated_sql: string | null;
  query_explanation: string | null;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  truncated: boolean;
  chart_config: ChartConfig | null;
  lineage?: QueryLineage | null;
  ai_assisted: boolean;
  ai_summary: string | null;
  execution_ms: number | null;
  error_message: string | null;
  created_at: string;
}

export interface SavedReport {
  id: string;
  owner_id?: string | null;
  visibility: "private" | "shared";
  is_pinned: boolean;
  title: string;
  description: string | null;
  source_id: string | null;
  source_name: string;
  target_table: string | null;
  question_id: string | null;
  question_text: string;
  summary: string;
  generated_sql: string | null;
  query_explanation: string | null;
  columns: string[];
  rows: Record<string, unknown>[];
  chart_config: ChartConfig | null;
  created_at: string;
  updated_at: string;
}

export interface BackgroundJob {
  id: string;
  job_type: string;
  source_id: string | null;
  status: "queued" | "running" | "succeeded" | "failed";
  celery_task_id: string | null;
  attempt_count: number;
  max_attempts: number;
  progress_pct: number;
  status_message: string | null;
  result_payload: Record<string, unknown> | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AssistantSuggestionResponse {
  available: boolean;
  provider: string;
  suggested_questions: string[];
  explanation: string;
}

export interface BreakdownItem {
  label: string;
  count: number;
  pct: number;
}

export interface AutoInsight {
  title: string;
  detail: string;
  severity: "info" | "positive" | "warning";
  suggested_question?: string | null;
}

export interface DemoDatasetInfo {
  key: string;
  name: string;
  filename: string;
  description: string;
}

export interface SourceOverview {
  source_id: string;
  total_rows: number;
  total_columns: number;
  completeness_pct: number;
  type_counts: {
    numeric: number;
    datetime: number;
    text: number;
    boolean: number;
    other: number;
  };
  primary_chart: ChartConfig | null;
  chart_columns: string[];
  chart_rows: Record<string, unknown>[];
  chart_caption: string;
  breakdown_title: string;
  breakdown_column?: string | null;
  breakdown_mode?: "eq" | "contains";
  breakdown_items: BreakdownItem[];
  auto_insights: AutoInsight[];
  kpi_sparklines?: Record<string, number[]>;
  health_bars?: number[];
  active_filter?: string | null;
}

export interface ScheduledJob {
  id: string;
  name: string;
  job_type: "backup_workspace" | "refresh_source" | "cleanup_expired";
  source_id: string | null;
  interval_minutes: number;
  enabled: boolean;
  last_status: string | null;
  last_job_id: string | null;
  last_run_at: string | null;
  next_run_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface BackupArtifact {
  filename: string;
  size_bytes: number;
  created_at: string;
}

export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  role: string;
  created_at: string;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  user: UserProfile;
}

export interface AssistantStatus {
  available: boolean;
  provider: string;
  model: string;
}
