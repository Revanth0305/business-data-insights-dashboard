from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.auth_deps import get_current_user_optional
from app.database import get_db
from app.models import BackgroundJob, DataSource, ScheduledJob, User
from app.schemas import (
    BackgroundJobOut,
    BackupArtifactOut,
    ScheduledJobCreate,
    ScheduledJobOut,
    ScheduledJobUpdate,
)
from app.security import sanitize_filename
from app.workers.tasks import (
    dispatch_job,
    execute_cleanup_expired,
    get_backups_dir,
    trigger_schedule,
)

router = APIRouter(prefix="/api/jobs", tags=["Background Jobs & Schedules"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@router.get("", response_model=list[BackgroundJobOut])
def list_jobs(
    _user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    return db.query(BackgroundJob).order_by(BackgroundJob.created_at.desc()).limit(100).all()


@router.get("/schedules", response_model=list[ScheduledJobOut])
def list_schedules(
    _user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    return db.query(ScheduledJob).order_by(ScheduledJob.created_at.desc()).all()


@router.post("/schedules", response_model=ScheduledJobOut, status_code=status.HTTP_201_CREATED)
def create_schedule(
    payload: ScheduledJobCreate,
    _user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    if payload.job_type == "refresh_source":
        if not payload.source_id or not db.get(DataSource, payload.source_id):
            raise HTTPException(status_code=400, detail="Valid source_id is required for refresh_source schedules.")

    now = _utcnow()
    sched = ScheduledJob(
        name=payload.name.strip(),
        job_type=payload.job_type,
        source_id=payload.source_id,
        interval_minutes=payload.interval_minutes,
        enabled=payload.enabled,
        next_run_at=now + timedelta(minutes=payload.interval_minutes),
    )
    db.add(sched)
    db.commit()
    db.refresh(sched)
    return sched


@router.patch("/schedules/{schedule_id}", response_model=ScheduledJobOut)
def update_schedule(schedule_id: str, payload: ScheduledJobUpdate, db: Session = Depends(get_db)):
    sched = db.get(ScheduledJob, schedule_id)
    if not sched:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    if payload.enabled is not None:
        sched.enabled = payload.enabled
    if payload.interval_minutes is not None:
        sched.interval_minutes = payload.interval_minutes
        sched.next_run_at = _utcnow() + timedelta(minutes=payload.interval_minutes)
    db.commit()
    db.refresh(sched)
    return sched


@router.post("/schedules/{schedule_id}/run", response_model=BackgroundJobOut, status_code=status.HTTP_202_ACCEPTED)
def run_schedule_now(
    schedule_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    sched = db.get(ScheduledJob, schedule_id)
    if not sched:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    try:
        return trigger_schedule(sched, db, background_tasks=background_tasks)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_schedule(schedule_id: str, db: Session = Depends(get_db)):
    sched = db.get(ScheduledJob, schedule_id)
    if not sched:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    db.delete(sched)
    db.commit()


@router.get("/backups", response_model=list[BackupArtifactOut])
def list_backups(_user: User | None = Depends(get_current_user_optional)):
    bdir = get_backups_dir()
    items: list[BackupArtifactOut] = []
    for path in sorted(bdir.glob("backup_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        stat = path.stat()
        items.append(
            BackupArtifactOut(
                filename=path.name,
                size_bytes=stat.st_size,
                created_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
            )
        )
    return items


@router.get("/backups/{filename}")
def download_backup(filename: str, _user: User | None = Depends(get_current_user_optional)):
    safe = sanitize_filename(filename)
    bdir = get_backups_dir()
    target = (bdir / safe).resolve()
    if bdir not in target.parents or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Backup snapshot not found.")
    return Response(
        content=target.read_text(encoding="utf-8"),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{safe}"'},
    )


@router.post("/cleanup")
def trigger_retention_cleanup(db: Session = Depends(get_db)):
    result = execute_cleanup_expired(db=db)
    return {"status": "completed", **result}


@router.get("/{job_id}", response_model=BackgroundJobOut)
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(BackgroundJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Background job not found.")
    return job


@router.post("/{job_id}/retry", response_model=BackgroundJobOut)
def retry_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    job = db.get(BackgroundJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Background job not found.")
    if job.status != "failed":
        raise HTTPException(
            status_code=400,
            detail=f"Only failed jobs can be retried (current status: '{job.status}').",
        )
    if job.attempt_count >= job.max_attempts:
        raise HTTPException(
            status_code=409,
            detail=f"Maximum retry attempts ({job.max_attempts}) reached for this job.",
        )

    job.status = "queued"
    job.progress_pct = 0
    job.error_message = None
    job.finished_at = None
    job.status_message = f"Retry queued (attempt {job.attempt_count + 1} of {job.max_attempts})."
    db.commit()
    db.refresh(job)

    dispatch_job(job, db, background_tasks=background_tasks)
    db.refresh(job)
    return job
