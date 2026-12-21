from celery import Celery
from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "business_insights",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "run-due-schedules-every-5m": {
            "task": "app.workers.tasks.run_due_schedules_task",
            "schedule": 300.0,
        }
    },
)
