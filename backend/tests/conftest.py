import os
from pathlib import Path
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "test_app.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("APP_DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("STORAGE_DIR", str(uploads_dir))
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-12345")
    monkeypatch.setenv("USE_CELERY", "false")
    monkeypatch.setenv("MAX_UPLOAD_SIZE_MB", "1")
    monkeypatch.setenv("LLM_PROVIDER", "none")

    from app.config import get_settings
    get_settings.cache_clear()

    # Rebind database engine/session to isolated tmp SQLite DB
    import app.database as db_mod
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    test_engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False}, future=True)
    db_mod.engine = test_engine
    db_mod.SessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)

    import app.workers.tasks as tasks_mod
    tasks_mod.SessionLocal = db_mod.SessionLocal

    from app.main import create_app
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client

    get_settings.cache_clear()
