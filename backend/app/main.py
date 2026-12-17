from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.database import init_db
from app.routers import assistant, jobs, questions, reports, sources


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    init_db()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Business Data Insights Dashboard API",
        version="0.1.0",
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
            "llm_provider": settings.llm_provider,
            "max_upload_size_mb": settings.max_upload_size_mb,
            "max_result_rows": settings.max_result_rows,
            "file_retention_days": settings.file_retention_days,
        }

    return app


app = create_app()
