import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models import BackgroundJob, DataSource, QuestionHistory, SavedReport, ScheduledJob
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

        df, columns_meta, prep_notes = load_dataframe_from_file(
            Path(source.file_path),
            source.source_type,
            rules=source.preparation_rules or None,
        )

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


def get_backups_dir() -> Path:
    settings = get_settings()
    backups_dir = (settings.storage_path.parent / "backups").resolve()
    backups_dir.mkdir(parents=True, exist_ok=True)
    return backups_dir


def execute_workspace_backup_job(job_id: str, db: Session | None = None) -> None:
    """Create a credential-free JSON snapshot of sources metadata, question history, and saved reports."""
    owns_session = db is None
    session = db or SessionLocal()
    try:
        job = session.get(BackgroundJob, job_id)
        if not job:
            return
        job.status = "running"
        job.attempt_count += 1
        job.started_at = _utcnow()
        job.progress_pct = 30
        job.status_message = "Exporting workspace metadata, reports, and history snapshot..."
        session.commit()

        sources = session.query(DataSource).order_by(DataSource.created_at.desc()).all()
        reports = session.query(SavedReport).order_by(SavedReport.created_at.desc()).all()
        questions = session.query(QuestionHistory).order_by(QuestionHistory.created_at.desc()).limit(200).all()

        snapshot = {
            "created_at": _utcnow().isoformat(),
            "sources": [
                {
                    "id": s.id,
                    "name": s.name,
                    "source_type": s.source_type,
                    "status": s.status,
                    "selected_table": s.selected_table,
                    "row_count": s.row_count,
                    "column_count": s.column_count,
                    "columns_metadata": s.columns_metadata,
                    "preparation_notes": s.preparation_notes,
                    "preparation_rules": s.preparation_rules,
                    "created_at": s.created_at.isoformat() if s.created_at else None,
                }
                for s in sources
            ],
            "saved_reports": [
                {
                    "id": r.id,
                    "title": r.title,
                    "source_name": r.source_name,
                    "question_text": r.question_text,
                    "summary": r.summary,
                    "columns": r.columns,
                    "rows": r.rows,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in reports
            ],
            "recent_questions": [
                {
                    "id": q.id,
                    "source_id": q.source_id,
                    "question": q.question,
                    "status": q.status,
                    "summary": q.summary,
                    "row_count": q.row_count,
                    "created_at": q.created_at.isoformat() if q.created_at else None,
                }
                for q in questions
            ],
        }

        stamp = _utcnow().strftime("%Y%m%d_%H%M%S")
        filename = f"backup_{stamp}_{job.id[:8]}.json"
        out_path = get_backups_dir() / filename
        out_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
        size_bytes = out_path.stat().st_size

        job.status = "succeeded"
        job.progress_pct = 100
        job.status_message = f"Saved backup snapshot '{filename}' ({len(sources)} sources, {len(reports)} reports)."
        job.result_payload = {
            "filename": filename,
            "size_bytes": size_bytes,
            "sources_count": len(sources),
            "reports_count": len(reports),
        }
        job.finished_at = _utcnow()
        session.commit()
    except Exception as exc:
        session.rollback()
        job = session.get(BackgroundJob, job_id)
        if job:
            job.status = "failed"
            job.progress_pct = 100
            job.error_message = str(exc)
            job.status_message = "Workspace backup failed."
            job.finished_at = _utcnow()
            session.commit()
    finally:
        if owns_session:
            session.close()


def execute_scheduled_cleanup_job(job_id: str, db: Session | None = None) -> None:
    """Run retention cleanup tracked inside a BackgroundJob."""
    owns_session = db is None
    session = db or SessionLocal()
    try:
        job = session.get(BackgroundJob, job_id)
        if not job:
            return
        job.status = "running"
        job.attempt_count += 1
        job.started_at = _utcnow()
        job.progress_pct = 50
        job.status_message = "Cleaning expired uploads and aged question history..."
        session.commit()

        result = execute_cleanup_expired(db=session)
        job.status = "succeeded"
        job.progress_pct = 100
        job.status_message = (
            f"Cleanup removed {result['removed_sources']} source(s) and {result['removed_history']} history item(s)."
        )
        job.result_payload = result
        job.finished_at = _utcnow()
        session.commit()
    except Exception as exc:
        session.rollback()
        job = session.get(BackgroundJob, job_id)
        if job:
            job.status = "failed"
            job.progress_pct = 100
            job.error_message = str(exc)
            job.finished_at = _utcnow()
            session.commit()
    finally:
        if owns_session:
            session.close()


@celery_app.task(name="app.workers.tasks.ingest_file_task", bind=True)
def ingest_file_task(self, job_id: str) -> None:
    execute_file_ingestion_job(job_id)


@celery_app.task(name="app.workers.tasks.refresh_postgres_task", bind=True)
def refresh_postgres_task(self, job_id: str) -> None:
    execute_postgres_refresh_job(job_id)


@celery_app.task(name="app.workers.tasks.backup_workspace_task", bind=True)
def backup_workspace_task(self, job_id: str) -> None:
    execute_workspace_backup_job(job_id)


@celery_app.task(name="app.workers.tasks.cleanup_expired_task", bind=True)
def cleanup_expired_task(self, job_id: str) -> None:
    execute_scheduled_cleanup_job(job_id)


def dispatch_job(job: BackgroundJob, db: Session, background_tasks: BackgroundTasks | None = None) -> None:
    """Dispatch a background job via Celery when enabled, or via FastAPI BackgroundTasks locally."""
    settings = get_settings()
    if settings.use_celery:
        task_map = {
            "ingest_file": ingest_file_task,
            "refresh_postgres": refresh_postgres_task,
            "backup_workspace": backup_workspace_task,
            "cleanup_expired": cleanup_expired_task,
        }
        task = task_map.get(job.job_type)
        if task is None:
            raise ValueError(f"Unsupported Celery job type: {job.job_type}")
        async_res = task.delay(job.id)
        job.celery_task_id = str(async_res.id)
        db.commit()
        return

    runner_map = {
        "ingest_file": execute_file_ingestion_job,
        "refresh_postgres": execute_postgres_refresh_job,
        "backup_workspace": execute_workspace_backup_job,
        "cleanup_expired": execute_scheduled_cleanup_job,
    }
    runner = runner_map.get(job.job_type, execute_file_ingestion_job)
    if background_tasks is not None:
        background_tasks.add_task(runner, job.id)
    else:
        runner(job.id, db=db)


def trigger_schedule(
    sched: ScheduledJob,
    db: Session,
    background_tasks: BackgroundTasks | None = None,
) -> BackgroundJob:
    """Create and dispatch a BackgroundJob for a ScheduledJob and advance next_run_at."""
    now = _utcnow()
    job_type = sched.job_type
    if job_type == "refresh_source":
        src = db.get(DataSource, sched.source_id) if sched.source_id else None
        if not src:
            raise ValueError("Scheduled source refresh references a missing data source.")
        job_type = "refresh_postgres" if src.source_type == "postgres" else "ingest_file"

    job = BackgroundJob(
        job_type=job_type,
        source_id=sched.source_id,
        status="queued",
        max_attempts=3,
        progress_pct=0,
        status_message=f"Triggered by schedule '{sched.name}'.",
    )
    db.add(job)
    db.flush()

    sched.last_run_at = now
    sched.next_run_at = now + timedelta(minutes=max(5, int(sched.interval_minutes)))
    sched.last_job_id = job.id
    sched.last_status = "queued"
    db.commit()
    db.refresh(job)

    dispatch_job(job, db, background_tasks=background_tasks)
    db.refresh(job)
    sched.last_status = job.status
    db.commit()
    return job


@celery_app.task(name="app.workers.tasks.run_due_schedules_task")
def run_due_schedules_task() -> int:
    """Check and dispatch any enabled ScheduledJob whose next_run_at is due."""
    now = _utcnow()
    count = 0
    with SessionLocal() as db:
        due = (
            db.query(ScheduledJob)
            .filter(ScheduledJob.enabled.is_(True), ScheduledJob.next_run_at <= now)
            .all()
        )
        for sched in due:
            try:
                trigger_schedule(sched, db)
                count += 1
            except Exception:
                sched.last_status = "failed"
                sched.next_run_at = now + timedelta(minutes=max(5, int(sched.interval_minutes)))
                db.commit()
    return count
