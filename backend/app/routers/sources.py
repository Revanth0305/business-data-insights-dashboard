from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Response, UploadFile, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth_deps import ensure_source_access, get_current_user_optional
from app.config import get_settings
from app.database import get_db
from app.models import BackgroundJob, DataSource, User
from app.schemas import (
    BackgroundJobOut,
    DataSourceOut,
    PostgresAccessUpdateRequest,
    PostgresConnectRequest,
    PreparationRulesRequest,
    SourceOverviewOut,
    UploadResponse,
)
from app.services.demo_datasets import DEMO_CATALOG, generate_demo_csv
from app.services.overview_builder import build_source_overview
from app.security import (
    decrypt_secret,
    encrypt_secret,
    resolve_safe_upload_path,
    sanitize_filename,
)
from app.services.file_ingestion import (
    FileValidationError,
    dataframe_to_json_rows,
    detect_source_type,
    load_dataframe_from_file,
)
from app.services.postgres_connector import (
    PostgresConnectionError,
    discover_table_relationships,
    inspect_postgres_table,
    validate_and_discover_tables,
)
from app.workers.tasks import dispatch_job

router = APIRouter(prefix="/api/sources", tags=["Data Sources"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@router.get("", response_model=list[DataSourceOut])
def list_sources(
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    query = db.query(DataSource)
    if user:
        query = query.filter(or_(DataSource.owner_id == user.id, DataSource.owner_id.is_(None)))
    else:
        query = query.filter(DataSource.owner_id.is_(None))
    return query.order_by(DataSource.created_at.desc()).all()


@router.get("/{source_id}", response_model=DataSourceOut)
def get_source(
    source_id: str,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    return ensure_source_access(db.get(DataSource, source_id), user)


@router.get("/{source_id}/overview", response_model=SourceOverviewOut)
def get_source_overview(
    source_id: str,
    filter_col: str | None = None,
    filter_val: str | None = None,
    filter_mode: str = "eq",
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    source = ensure_source_access(db.get(DataSource, source_id), user)
    if source.status != "ready":
        raise HTTPException(status_code=400, detail=f"Data source is '{source.status}' and not ready yet.")
    mode_norm = "contains" if filter_mode == "contains" else "eq"
    return build_source_overview(
        source,
        filter_col=filter_col,
        filter_val=filter_val,
        filter_mode=mode_norm,
    )


@router.get("/{source_id}/export-cleaned")
def export_cleaned_dataset(
    source_id: str,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    source = ensure_source_access(db.get(DataSource, source_id), user)
    if source.status != "ready":
        raise HTTPException(status_code=400, detail="Data source is not ready for export.")
    if source.source_type not in ("csv", "excel", "json") or not source.file_path:
        raise HTTPException(
            status_code=400,
            detail="Cleaned dataset CSV export is supported for uploaded file sources. Use Reports for PostgreSQL query exports.",
        )
    try:
        df, _, _ = load_dataframe_from_file(
            Path(source.file_path),
            source.source_type,
            rules=source.preparation_rules or None,
        )
    except FileValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    safe_base = sanitize_filename(source.name) or "dataset"
    csv_bytes = df.to_csv(index=False)
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_base}_cleaned.csv"'},
    )


@router.post("/{source_id}/preparation-rules", response_model=DataSourceOut)
def update_preparation_rules(
    source_id: str,
    payload: PreparationRulesRequest,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    source = ensure_source_access(db.get(DataSource, source_id), user)
    if source.source_type not in ("csv", "excel", "json") or not source.file_path:
        raise HTTPException(
            status_code=400,
            detail="Custom preparation rules are supported for uploaded file sources.",
        )

    rules_dict = payload.model_dump()
    try:
        df, columns_meta, prep_notes = load_dataframe_from_file(
            Path(source.file_path),
            source.source_type,
            rules=rules_dict,
        )
    except FileValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    source.preparation_rules = rules_dict
    source.row_count = int(len(df))
    source.column_count = int(len(df.columns))
    source.columns_metadata = columns_meta
    source.preview_rows = dataframe_to_json_rows(df, limit=settings.preview_row_limit)
    source.preparation_notes = prep_notes
    source.status = "ready"
    db.commit()
    db.refresh(source)
    return source


@router.get("/demos/catalog")
def list_demo_datasets():
    return [{"key": k, **v} for k, v in DEMO_CATALOG.items()]


@router.post("/demo/{demo_key}", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
def load_demo_dataset(
    demo_key: str,
    background_tasks: BackgroundTasks,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    if demo_key not in DEMO_CATALOG:
        raise HTTPException(status_code=404, detail=f"Demo dataset '{demo_key}' not found.")

    settings = get_settings()
    meta = DEMO_CATALOG[demo_key]
    csv_bytes = generate_demo_csv(demo_key)
    safe_name = sanitize_filename(meta["filename"])
    target_path = resolve_safe_upload_path(settings.storage_path, safe_name)
    target_path.write_bytes(csv_bytes)

    expires_at = _utcnow() + timedelta(days=settings.file_retention_days)
    source = DataSource(
        owner_id=user.id if user else None,
        name=meta["name"],
        source_type="csv",
        status="pending",
        original_filename=safe_name,
        file_path=str(target_path),
        file_size_bytes=len(csv_bytes),
        expires_at=expires_at,
    )
    db.add(source)
    db.flush()

    job = BackgroundJob(
        job_type="ingest_file",
        source_id=source.id,
        status="queued",
        max_attempts=3,
        progress_pct=0,
        status_message=f"Queued demo dataset '{meta['name']}' for profiling.",
    )
    db.add(job)
    db.commit()
    db.refresh(source)
    db.refresh(job)

    dispatch_job(job, db, background_tasks=background_tasks)
    db.refresh(source)
    db.refresh(job)
    return UploadResponse(source=source, job=job)


@router.post("/upload", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_file_source(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    raw_filename = file.filename or "upload"

    try:
        source_type = detect_source_type(raw_filename)
    except FileValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    safe_name = sanitize_filename(raw_filename)
    target_path = resolve_safe_upload_path(settings.storage_path, safe_name)

    total_bytes = 0
    max_bytes = settings.max_upload_bytes
    try:
        with target_path.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    out.close()
                    target_path.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds maximum allowed size of {settings.max_upload_size_mb} MB.",
                    )
                out.write(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Failed to store uploaded file: {exc}") from exc

    if total_bytes == 0:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty (0 bytes).")

    display_name = (name or "").strip() or Path(raw_filename).stem or safe_name
    expires_at = _utcnow() + timedelta(days=settings.file_retention_days)

    source = DataSource(
        owner_id=user.id if user else None,
        name=display_name[:200],
        source_type=source_type,
        status="pending",
        original_filename=safe_name,
        file_path=str(target_path),
        file_size_bytes=total_bytes,
        expires_at=expires_at,
    )
    db.add(source)
    db.flush()

    job = BackgroundJob(
        job_type="ingest_file",
        source_id=source.id,
        status="queued",
        max_attempts=3,
        progress_pct=0,
        status_message="Queued for file validation and profiling.",
    )
    db.add(job)
    db.commit()
    db.refresh(source)
    db.refresh(job)

    dispatch_job(job, db, background_tasks=background_tasks)
    db.refresh(source)
    db.refresh(job)
    return UploadResponse(source=source, job=job)


@router.post("/postgres", response_model=DataSourceOut, status_code=status.HTTP_201_CREATED)
def connect_postgres_source(
    payload: PostgresConnectRequest,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    try:
        available_tables = validate_and_discover_tables(
            host=payload.host,
            port=payload.port,
            database=payload.database,
            username=payload.username,
            password=payload.password,
            sslmode=payload.sslmode,
            allowed_schemas=payload.allowed_schemas,
        )
    except PostgresConnectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    relationships = discover_table_relationships(
        host=payload.host,
        port=payload.port,
        database=payload.database,
        username=payload.username,
        password=payload.password,
        sslmode=payload.sslmode,
        allowed_schemas=payload.allowed_schemas,
    )

    available_names = {t["full_name"] for t in available_tables}
    if payload.allowed_tables:
        allowed_tables = [t for t in payload.allowed_tables if t in available_names]
    else:
        allowed_tables = [t["full_name"] for t in available_tables[:50]]

    selected_table = allowed_tables[0] if allowed_tables else None
    inspection = {
        "row_count": None,
        "column_count": None,
        "columns_metadata": [],
        "preview_rows": [],
        "preparation_notes": [
            "Connected in read-only transaction mode.",
            "Select an allowed table to inspect columns and preview rows." if not selected_table else "",
        ],
    }

    if selected_table:
        try:
            inspection = inspect_postgres_table(
                host=payload.host,
                port=payload.port,
                database=payload.database,
                username=payload.username,
                password=payload.password,
                sslmode=payload.sslmode,
                full_table_name=selected_table,
                preview_limit=settings.preview_row_limit,
                query_timeout_ms=settings.query_timeout_ms,
            )
        except PostgresConnectionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    source = DataSource(
        owner_id=user.id if user else None,
        name=payload.name.strip(),
        source_type="postgres",
        status="ready",
        pg_host=payload.host,
        pg_port=payload.port,
        pg_database=payload.database,
        pg_username=payload.username,
        pg_password_encrypted=encrypt_secret(payload.password, settings.app_secret_key),
        pg_sslmode=payload.sslmode,
        pg_allowed_schemas=payload.allowed_schemas,
        pg_allowed_tables=allowed_tables,
        pg_available_tables=available_tables,
        pg_relationships=relationships,
        selected_table=selected_table,
        row_count=inspection["row_count"],
        column_count=inspection["column_count"],
        columns_metadata=inspection["columns_metadata"],
        preview_rows=inspection["preview_rows"],
        preparation_notes=[n for n in inspection["preparation_notes"] if n],
    )
    db.add(source)
    db.commit()
    db.refresh(source)
    return source


@router.patch("/{source_id}/postgres-access", response_model=DataSourceOut)
def update_postgres_access(
    source_id: str,
    payload: PostgresAccessUpdateRequest,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    source = ensure_source_access(db.get(DataSource, source_id), user)
    if source.source_type != "postgres":
        raise HTTPException(status_code=404, detail="PostgreSQL data source not found.")

    password = decrypt_secret(source.pg_password_encrypted or "", settings.app_secret_key)
    try:
        available_tables = validate_and_discover_tables(
            host=source.pg_host or "",
            port=source.pg_port or 5432,
            database=source.pg_database or "",
            username=source.pg_username or "",
            password=password,
            sslmode=source.pg_sslmode or "prefer",
            allowed_schemas=payload.allowed_schemas,
        )
    except PostgresConnectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    available_names = {t["full_name"] for t in available_tables}
    new_allowed = [t for t in payload.allowed_tables if t in available_names] if payload.allowed_tables else source.pg_allowed_tables
    if payload.allowed_tables == []:
        new_allowed = []

    selected = payload.selected_table or source.selected_table
    if selected and selected not in new_allowed:
        if selected in available_names and payload.selected_table:
            new_allowed = list(dict.fromkeys([*new_allowed, selected]))
        else:
            selected = new_allowed[0] if new_allowed else None

    source.pg_allowed_schemas = payload.allowed_schemas
    source.pg_allowed_tables = new_allowed
    source.pg_available_tables = available_tables
    source.pg_relationships = discover_table_relationships(
        host=source.pg_host or "",
        port=source.pg_port or 5432,
        database=source.pg_database or "",
        username=source.pg_username or "",
        password=password,
        sslmode=source.pg_sslmode or "prefer",
        allowed_schemas=payload.allowed_schemas,
    )
    source.selected_table = selected

    if selected:
        try:
            inspection = inspect_postgres_table(
                host=source.pg_host or "",
                port=source.pg_port or 5432,
                database=source.pg_database or "",
                username=source.pg_username or "",
                password=password,
                sslmode=source.pg_sslmode or "prefer",
                full_table_name=selected,
                preview_limit=settings.preview_row_limit,
                query_timeout_ms=settings.query_timeout_ms,
            )
            source.row_count = inspection["row_count"]
            source.column_count = inspection["column_count"]
            source.columns_metadata = inspection["columns_metadata"]
            source.preview_rows = inspection["preview_rows"]
            source.preparation_notes = inspection["preparation_notes"]
        except PostgresConnectionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        source.row_count = None
        source.column_count = None
        source.columns_metadata = []
        source.preview_rows = []
        source.preparation_notes = ["No table currently selected."]

    db.commit()
    db.refresh(source)
    return source


@router.post("/{source_id}/refresh", response_model=BackgroundJobOut, status_code=status.HTTP_202_ACCEPTED)
def refresh_source(
    source_id: str,
    background_tasks: BackgroundTasks,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    source = ensure_source_access(db.get(DataSource, source_id), user)

    job_type = "refresh_postgres" if source.source_type == "postgres" else "ingest_file"
    job = BackgroundJob(
        job_type=job_type,
        source_id=source.id,
        status="queued",
        max_attempts=3,
        progress_pct=0,
        status_message=f"Queued {job_type} job.",
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    dispatch_job(job, db, background_tasks=background_tasks)
    db.refresh(job)
    return job


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_source(
    source_id: str,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    source = ensure_source_access(db.get(DataSource, source_id), user)
    if source.file_path:
        fp = Path(source.file_path)
        if fp.exists():
            fp.unlink(missing_ok=True)
    db.delete(source)
    db.commit()
