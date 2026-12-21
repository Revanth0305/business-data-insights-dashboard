from collections.abc import Generator
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base declarative class for application metadata models."""


def _make_engine(database_url: str):
    connect_args = {}
    if database_url.startswith("sqlite"):
        db_part = database_url.replace("sqlite:///", "", 1)
        if db_part and db_part != ":memory:":
            Path(db_part).parent.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False}
    return create_engine(database_url, connect_args=connect_args, future=True)


settings = get_settings()
engine = _make_engine(settings.app_database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db() -> None:
    """Create application tables if they do not exist and apply additive column migrations."""
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)
    if "data_sources" in inspector.get_table_names():
        existing_cols = {col["name"] for col in inspector.get_columns("data_sources")}
        col_type = "JSON" if engine.dialect.name == "postgresql" else "TEXT"
        if "pg_relationships" not in existing_cols:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE data_sources ADD COLUMN pg_relationships {col_type} DEFAULT '[]'"))
        if "preparation_rules" not in existing_cols:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE data_sources ADD COLUMN preparation_rules {col_type} DEFAULT '{{}}'"))
        if "owner_id" not in existing_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE data_sources ADD COLUMN owner_id VARCHAR(36)"))
    if "saved_reports" in inspector.get_table_names():
        rep_cols = {col["name"] for col in inspector.get_columns("saved_reports")}
        if "owner_id" not in rep_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE saved_reports ADD COLUMN owner_id VARCHAR(36)"))
        if "visibility" not in rep_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE saved_reports ADD COLUMN visibility VARCHAR(32) DEFAULT 'private'"))
        if "is_pinned" not in rep_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE saved_reports ADD COLUMN is_pinned BOOLEAN DEFAULT 0"))
    if "question_history" in inspector.get_table_names():
        q_cols = {col["name"] for col in inspector.get_columns("question_history")}
        if "lineage" not in q_cols:
            col_type = "JSON" if engine.dialect.name == "postgresql" else "TEXT"
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE question_history ADD COLUMN lineage {col_type}"))


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
