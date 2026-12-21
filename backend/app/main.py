import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.database import init_db
from app.routers import assistant, auth, jobs, questions, reports, sources
from app.workers.tasks import run_due_schedules_task


async def _local_scheduler_loop() -> None:
    """Periodically check due ScheduledJob entries when running without Celery Beat."""
    while True:
        await asyncio.sleep(60)
        with suppress(Exception):
            await asyncio.to_thread(run_due_schedules_task)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    init_db()
    scheduler_task = None
    if not settings.use_celery and settings.app_env != "test":
        scheduler_task = asyncio.create_task(_local_scheduler_loop())
    try:
        yield
    finally:
        if scheduler_task is not None:
            scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await scheduler_task


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Business Data Insights Dashboard API",
        version="0.2.0",
        description="Upload files or connect read-only PostgreSQL databases to inspect data, ask natural-language questions safely, chart results, and export reports.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth.router)
    app.include_router(sources.router)
    app.include_router(questions.router)
    app.include_router(reports.router)
    app.include_router(jobs.router)
    app.include_router(assistant.router)

    @app.get("/api/health", tags=["System"])
    def health_check():
        return {
            "status": "ok",
            "use_celery": settings.use_celery,
            "auth_required": settings.auth_required,
            "llm_provider": settings.llm_provider,
            "max_upload_size_mb": settings.max_upload_size_mb,
            "max_result_rows": settings.max_result_rows,
            "file_retention_days": settings.file_retention_days,
        }

    return app


app = create_app()
