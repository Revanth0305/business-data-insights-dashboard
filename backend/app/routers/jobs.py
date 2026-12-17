from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import BackgroundJob
from app.schemas import BackgroundJobOut
from app.workers.tasks import dispatch_job, execute_cleanup_expired

router = APIRouter(prefix="/api/jobs", tags=["Background Jobs"])


@router.get("", response_model=list[BackgroundJobOut])
def list_jobs(db: Session = Depends(get_db)):
    return db.query(BackgroundJob).order_by(BackgroundJob.created_at.desc()).limit(100).all()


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


@router.post("/cleanup")
def trigger_retention_cleanup(db: Session = Depends(get_db)):
    result = execute_cleanup_expired(db=db)
    return {"status": "completed", **result}
