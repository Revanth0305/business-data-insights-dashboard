from datetime import datetime, timezone
from pathlib import Path
from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models import BackgroundJob, DataSource, QuestionHistory
from app.security import decrypt_secret
from app.services.file_ingestion import (
    FileValidationError,
    dataframe_to_json_rows,
    load_dataframe_from_file,
)
from app.services.postgres_connector import (
    PostgresConnectionError,
    discover_table_relationships,
    inspect_postgres_table,
    validate_and_discover_tables,
)
from app.workers.celery_app import celery_app


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def execute_file_ingestion_job(job_id: str, db: Session | None = None) -> None:
    """Parse an uploaded file, compute profiling/preview metadata, and update job & source states."""
    owns_session = db is None
    session = db or SessionLocal()
    settings = get_settings()

    try:
        job = session.get(BackgroundJob, job_id)
        if not job:
            return
        source = session.get(DataSource, job.source_id) if job.source_id else None
        if not source:
            job.status = "failed"
            job.error_message = "Associated data source no longer exists."
            job.finished_at = _utcnow()
            session.commit()
            return

        job.status = "running"
        job.attempt_count += 1
        job.started_at = _utcnow()
        job.progress_pct = 25
        job.status_message = f"Reading and validating {source.source_type.upper()} file..."
        source.status = "processing"
        source.error_message = None
        session.commit()

        if not source.file_path:
            raise FileValidationError("No uploaded file path recorded for this source.")

        df, columns_meta, prep_notes = load_dataframe_from_file(Path(source.file_path), source.source_type)

        job.progress_pct = 80
        job.status_message = "Generating dataset preview and column statistics..."
        session.commit()

        source.row_count = int(len(df))
        source.column_count = int(len(df.columns))
        source.columns_metadata = columns_meta
        source.preview_rows = dataframe_to_json_rows(df, limit=settings.preview_row_limit)
        source.preparation_notes = prep_notes
        source.status = "ready"
        source.error_message = None

        job.status = "succeeded"
        job.progress_pct = 100
        job.status_message = f"Processed {source.row_count} rows and {source.column_count} columns."
        job.error_message = None
        job.result_payload = {
            "source_id": source.id,
            "row_count": source.row_count,
            "column_count": source.column_count,
        }
        job.finished_at = _utcnow()
        session.commit()

    except FileValidationError as exc:
        session.rollback()
        job = session.get(BackgroundJob, job_id)
        if job:
            source = session.get(DataSource, job.source_id) if job.source_id else None
            if source:
                source.status = "failed"
                source.error_message = str(exc)
            job.status = "failed"
            job.progress_pct = 100
            job.error_message = str(exc)
            job.status_message = "File validation failed."
            job.finished_at = _utcnow()
            session.commit()
    except Exception as exc:
        session.rollback()
        job = session.get(BackgroundJob, job_id)
        if job:
            source = session.get(DataSource, job.source_id) if job.source_id else None
            if source:
                source.status = "failed"
                source.error_message = f"Unexpected processing failure: {exc}"
            job.status = "failed"
            job.progress_pct = 100
            job.error_message = f"Unexpected processing failure: {exc}"
            job.status_message = "Job failed."
            job.finished_at = _utcnow()
            session.commit()
    finally:
        if owns_session:
            session.close()


def execute_postgres_refresh_job(job_id: str, db: Session | None = None) -> None:
    """Refresh available tables and inspect the selected table on a PostgreSQL source."""
    owns_session = db is None
    session = db or SessionLocal()
    settings = get_settings()

    try:
        job = session.get(BackgroundJob, job_id)
        if not job:
            return
        source = session.get(DataSource, job.source_id) if job.source_id else None
        if not source:
            job.status = "failed"
            job.error_message = "Associated PostgreSQL source no longer exists."
            job.finished_at = _utcnow()
            session.commit()
            return

        job.status = "running"
        job.attempt_count += 1
        job.started_at = _utcnow()
        job.progress_pct = 25
        job.status_message = "Connecting to PostgreSQL in read-only mode..."
        source.status = "processing"
        session.commit()

        password = decrypt_secret(source.pg_password_encrypted or "", settings.app_secret_key)
        tables = validate_and_discover_tables(
            host=source.pg_host or "",
            port=source.pg_port or 5432,
            database=source.pg_database or "",
            username=source.pg_username or "",
            password=password,
            sslmode=source.pg_sslmode or "prefer",
            allowed_schemas=source.pg_allowed_schemas or [],
        )
        source.pg_available_tables = tables
        source.pg_relationships = discover_table_relationships(
            host=source.pg_host or "",
            port=source.pg_port or 5432,
            database=source.pg_database or "",
            username=source.pg_username or "",
            password=password,
            sslmode=source.pg_sslmode or "prefer",
            allowed_schemas=source.pg_allowed_schemas or [],
        )

        if source.selected_table and source.selected_table in (source.pg_allowed_tables or []):
            job.progress_pct = 70
            job.status_message = f"Inspecting table {source.selected_table}..."
            session.commit()
            inspection = inspect_postgres_table(
                host=source.pg_host or "",
                port=source.pg_port or 5432,
                database=source.pg_database or "",
                username=source.pg_username or "",
                password=password,
                sslmode=source.pg_sslmode or "prefer",
                full_table_name=source.selected_table,
                preview_limit=settings.preview_row_limit,
                query_timeout_ms=settings.query_timeout_ms,
            )
            source.row_count = inspection["row_count"]
            source.column_count = inspection["column_count"]
            source.columns_metadata = inspection["columns_metadata"]
            source.preview_rows = inspection["preview_rows"]
            source.preparation_notes = inspection["preparation_notes"]

        source.status = "ready"
        source.error_message = None
        job.status = "succeeded"
        job.progress_pct = 100
        job.status_message = f"Discovered {len(tables)} readable table(s)."
        job.error_message = None
        job.result_payload = {"available_tables": len(tables), "selected_table": source.selected_table}
        job.finished_at = _utcnow()
        session.commit()

    except PostgresConnectionError as exc:
        session.rollback()
        job = session.get(BackgroundJob, job_id)
        if job:
            source = session.get(DataSource, job.source_id) if job.source_id else None
            if source:
                source.status = "failed"
                source.error_message = str(exc)
            job.status = "failed"
            job.progress_pct = 100
            job.error_message = str(exc)
            job.status_message = "PostgreSQL refresh failed."
            job.finished_at = _utcnow()
            session.commit()
    except Exception as exc:
        session.rollback()
        job = session.get(BackgroundJob, job_id)
        if job:
            job.status = "failed"
            job.progress_pct = 100
            job.error_message = str(exc)
            job.status_message = "Job failed."
            job.finished_at = _utcnow()
            session.commit()
    finally:
        if owns_session:
            session.close()


def execute_cleanup_expired(db: Session | None = None) -> dict[str, int]:
    """Delete expired uploaded files and aged question history according to retention policy."""
    owns_session = db is None
    session = db or SessionLocal()
    settings = get_settings()
    now = _utcnow()
    removed_sources = 0
    removed_history = 0
    try:
        expired_sources = (
            session.query(DataSource)
            .filter(DataSource.expires_at.isnot(None), DataSource.expires_at < now)
            .all()
        )
        for src in expired_sources:
            if src.file_path:
                fp = Path(src.file_path)
                if fp.exists():
                    fp.unlink(missing_ok=True)
            session.delete(src)
            removed_sources += 1

        from datetime import timedelta

        history_cutoff = now - timedelta(days=settings.history_retention_days)
        removed_history = (
            session.query(QuestionHistory)
            .filter(QuestionHistory.created_at < history_cutoff)
            .delete()
        )
        session.commit()
        return {"removed_sources": removed_sources, "removed_history": int(removed_history)}
    finally:
        if owns_session:
            session.close()


@celery_app.task(name="app.workers.tasks.ingest_file_task", bind=True)
def ingest_file_task(self, job_id: str) -> None:
    execute_file_ingestion_job(job_id)


@celery_app.task(name="app.workers.tasks.refresh_postgres_task", bind=True)
def refresh_postgres_task(self, job_id: str) -> None:
    execute_postgres_refresh_job(job_id)


def dispatch_job(job: BackgroundJob, db: Session, background_tasks: BackgroundTasks | None = None) -> None:
    """Dispatch a background job via Celery when enabled, or via FastAPI BackgroundTasks locally."""
    settings = get_settings()
    if settings.use_celery:
        if job.job_type == "ingest_file":
            async_res = ingest_file_task.delay(job.id)
        elif job.job_type == "refresh_postgres":
            async_res = refresh_postgres_task.delay(job.id)
        else:
            raise ValueError(f"Unsupported Celery job type: {job.job_type}")
        job.celery_task_id = str(async_res.id)
        db.commit()
        return

    runner = execute_file_ingestion_job if job.job_type == "ingest_file" else execute_postgres_refresh_job
    if background_tasks is not None:
        background_tasks.add_task(runner, job.id)
    else:
        runner(job.id, db=db)
