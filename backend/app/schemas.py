from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field


class ColumnInfo(BaseModel):
    name: str
    inferred_type: str  # integer | float | boolean | datetime | string | unsupported
    nullable: bool = True
    missing_count: int = 0
    missing_pct: float = 0.0
    distinct_count: int = 0
    sample_values: list[Any] = Field(default_factory=list)
    top_values: list[Any] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AvailableTableInfo(BaseModel):
    schema_name: str
    table_name: str
    full_name: str
    table_type: str = "BASE TABLE"


class TableRelationship(BaseModel):
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    constraint_name: str | None = None


class DataSourceOut(BaseModel):
    id: str
    owner_id: str | None = None
    name: str
    source_type: Literal["csv", "excel", "json", "postgres"]
    status: Literal["pending", "processing", "ready", "failed"]
    error_message: str | None = None
    original_filename: str | None = None
    file_size_bytes: int | None = None
    pg_host: str | None = None
    pg_port: int | None = None
    pg_database: str | None = None
    pg_username: str | None = None
    pg_sslmode: str | None = None
    pg_allowed_schemas: list[str] = Field(default_factory=list)
    pg_allowed_tables: list[str] = Field(default_factory=list)
    pg_available_tables: list[AvailableTableInfo] = Field(default_factory=list)
    pg_relationships: list[TableRelationship] = Field(default_factory=list)
    selected_table: str | None = None
    row_count: int | None = None
    column_count: int | None = None
    columns_metadata: list[ColumnInfo] = Field(default_factory=list)
    preview_rows: list[dict[str, Any]] = Field(default_factory=list)
    preparation_notes: list[str] = Field(default_factory=list)
    preparation_rules: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None

    model_config = {"from_attributes": True}


class PostgresConnectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(default=5432, ge=1, le=65535)
    database: str = Field(..., min_length=1, max_length=255)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field(default="", max_length=512)
    sslmode: Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] = "prefer"
    allowed_schemas: list[str] = Field(default_factory=lambda: ["public"])
    allowed_tables: list[str] = Field(default_factory=list)


class PostgresAccessUpdateRequest(BaseModel):
    allowed_schemas: list[str] = Field(default_factory=list)
    allowed_tables: list[str] = Field(default_factory=list)
    selected_table: str | None = None


class AskQuestionRequest(BaseModel):
    source_id: str
    question: str = Field(..., min_length=2, max_length=1000)
    target_table: str | None = None
    use_ai_assistant: bool = False


class ChartSeries(BaseModel):
    data_key: str
    label: str


class ChartConfig(BaseModel):
    chart_type: Literal["bar", "line", "area", "pie"]
    title: str
    x_key: str
    x_label: str
    y_label: str
    series: list[ChartSeries]


class QuestionHistoryOut(BaseModel):
    id: str
    source_id: str
    target_table: str | None = None
    question: str
    status: Literal["answered", "clarification_needed", "insufficient_data", "error"]
    clarification_prompt: str | None = None
    summary: str | None = None
    generated_sql: str | None = None
    query_explanation: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    chart_config: ChartConfig | None = None
    lineage: dict[str, Any] | None = None
    ai_assisted: bool = False
    ai_summary: str | None = None
    execution_ms: int | None = None
    error_message: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class CreateReportRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    question_id: str
    visibility: Literal["private", "shared"] = "private"


class ReportVisibilityUpdate(BaseModel):
    visibility: Literal["private", "shared"]


class ReportPinUpdate(BaseModel):
    is_pinned: bool


class SavedReportOut(BaseModel):
    id: str
    owner_id: str | None = None
    visibility: str = "private"
    is_pinned: bool = False
    title: str
    description: str | None = None
    source_id: str | None = None
    source_name: str
    target_table: str | None = None
    question_id: str | None = None
    question_text: str
    summary: str
    generated_sql: str | None = None
    query_explanation: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    chart_config: ChartConfig | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BackgroundJobOut(BaseModel):
    id: str
    job_type: str
    source_id: str | None = None
    status: Literal["queued", "running", "succeeded", "failed"]
    celery_task_id: str | None = None
    attempt_count: int
    max_attempts: int
    progress_pct: int
    status_message: str | None = None
    result_payload: dict[str, Any] | None = None
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None

    model_config = {"from_attributes": True}


class UploadResponse(BaseModel):
    source: DataSourceOut
    job: BackgroundJobOut


class AssistantHelperRequest(BaseModel):
    source_id: str
    target_table: str | None = None
    prompt: str | None = None


class AssistantHelperResponse(BaseModel):
    available: bool
    provider: str
    suggested_questions: list[str] = Field(default_factory=list)
    explanation: str


class BreakdownItem(BaseModel):
    label: str
    count: float
    pct: float


class AutoInsight(BaseModel):
    title: str
    detail: str
    severity: Literal["info", "positive", "warning"] = "info"
    suggested_question: str | None = None


class SourceOverviewOut(BaseModel):
    source_id: str
    total_rows: int
    total_columns: int
    completeness_pct: float
    type_counts: dict[str, int]
    primary_chart: ChartConfig | None = None
    chart_columns: list[str] = Field(default_factory=list)
    chart_rows: list[dict[str, Any]] = Field(default_factory=list)
    chart_caption: str = ""
    breakdown_title: str = ""
    breakdown_column: str | None = None
    breakdown_mode: Literal["eq", "contains"] = "eq"
    breakdown_items: list[BreakdownItem] = Field(default_factory=list)
    auto_insights: list[AutoInsight] = Field(default_factory=list)
    kpi_sparklines: dict[str, list[float]] = Field(default_factory=dict)
    health_bars: list[int] = Field(default_factory=list)
    active_filter: str | None = None


class PreparationRulesRequest(BaseModel):
    drop_columns: list[str] = Field(default_factory=list)
    rename_columns: dict[str, str] = Field(default_factory=dict)
    fill_missing: dict[str, str] = Field(default_factory=dict)
    deduplicate: bool = False


class ScheduledJobCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    job_type: Literal["backup_workspace", "refresh_source", "cleanup_expired"]
    source_id: str | None = None
    interval_minutes: int = Field(default=1440, ge=5, le=43200)
    enabled: bool = True


class ScheduledJobUpdate(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=5, le=43200)


class ScheduledJobOut(BaseModel):
    id: str
    name: str
    job_type: str
    source_id: str | None = None
    interval_minutes: int
    enabled: bool
    last_status: str | None = None
    last_job_id: str | None = None
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BackupArtifactOut(BaseModel):
    filename: str
    size_bytes: int
    created_at: datetime


class UserRegisterRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    full_name: str = Field(..., min_length=1, max_length=160)
    password: str = Field(..., min_length=6, max_length=128)


class UserLoginRequest(BaseModel):
    email: str
    password: str


class UserOut(BaseModel):
    id: str
    email: str
    full_name: str
    role: str
    created_at: datetime

    model_config = {"from_attributes": True}


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut
