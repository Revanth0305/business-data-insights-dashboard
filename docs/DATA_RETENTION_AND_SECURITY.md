# Data Retention, Privacy, and Security Policy

## 1. Uploaded Files
- **Supported formats**: `.csv`, `.xlsx`, `.xls`, `.json` (validated by both extension and MIME/content inspection).
- **Size limit**: Configurable via `MAX_UPLOAD_SIZE_MB` (default: `25 MB`).
- **Row/Column limits**: Preview capped at `100` rows; query result sets capped at `MAX_RESULT_ROWS` (default: `1000` rows).
- **Filename & Path Safety**: Original filenames are sanitized to alphanumeric, dash, underscore, and dot characters (`Path(...).name`), stored under server-generated UUID prefixes in `STORAGE_DIR/uploads/`. No user-supplied path segments are ever joined without strict containment checks.
- **Cleanup & Transformations**: Missing values, type inference, and nested JSON flattening (`json_normalize`) are recorded in dataset inspection metadata (`preparation_notes`) and surfaced to the user; original uploaded files are never silently overwritten.
- **Deletion & Retention**:
  - Deleting a data source immediately removes the uploaded file from disk and purges its metadata, inspection cache, and associated question history unless exported.
  - Default retention window: `FILE_RETENTION_DAYS=30` (configurable); expired uploads and orphaned temporary artifacts can be purged via the cleanup endpoint/task.

## 2. PostgreSQL Connections & Read-Only Query Safeguards
- **Credential Protection**: Connection passwords/URIs are encrypted at rest using symmetric Fernet encryption derived from `APP_SECRET_KEY` and are never returned in API responses or written to application logs.
- **Read-Only Enforcement**:
  - Connection validation runs `SELECT 1` inside a `READ ONLY` transaction (`BEGIN READ ONLY` / `default_transaction_read_only = on`).
  - Users explicitly choose allowed schemas/tables (`allowed_tables`); queries referencing tables outside the allowlist are rejected.
  - Generated SQL is parsed and validated before execution:
    - Only a single `SELECT` (or `WITH ... SELECT`) statement is permitted.
    - Multi-statement batches, `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE`, `GRANT`, `REVOKE`, `COPY`, `CALL`, `DO`, `EXECUTE`, `VACUUM`, `LOCK`, and `INTO` clauses are rejected.
    - System/catalog schemas (`pg_catalog`, `information_schema`) and dangerous functions (`pg_sleep`, `pg_read_file`, `dblink`, `lo_import`, `lo_export`) are blocked.
  - Every query executes with `SET LOCAL statement_timeout` (default `10000 ms`) and an enforced `LIMIT` (default `1000` rows).

## 3. Question History, Reports, and Optional AI Assistant
- **Question History**: Retained per workspace up to `HISTORY_RETENTION_DAYS=90` (configurable) and deletable on demand.
- **Reports**: Stored privately in the local single-user workspace; exportable as CSV or JSON.
- **Optional AI Assistant**: Disabled unless `LLM_PROVIDER` and API key (`GEMINI_API_KEY` or `OPENAI_API_KEY`) are configured. Only schema metadata and aggregated/bounded query results (never credentials or raw unrestricted table dumps) are shared, and all generated SQL still passes the exact same read-only SQL validator before execution.
