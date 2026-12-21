from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth_deps import ensure_source_access, get_current_user_optional
from app.config import get_settings
from app.database import get_db
from app.models import DataSource, QuestionHistory, User
from app.schemas import AskQuestionRequest, QuestionHistoryOut
from app.security import decrypt_secret
from app.services.ai_assistant import summarize_computed_result
from app.services.nl_query_engine import answer_question_for_source
from app.services.postgres_connector import PostgresConnectionError, inspect_postgres_table

router = APIRouter(prefix="/api/questions", tags=["Questions & Queries"])


@router.post("/ask", response_model=QuestionHistoryOut)
def ask_question(
    payload: AskQuestionRequest,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    source = ensure_source_access(db.get(DataSource, payload.source_id), user)

    decrypted_pw: str | None = None
    target_table = payload.target_table or source.selected_table

    if source.source_type == "postgres":
        decrypted_pw = decrypt_secret(source.pg_password_encrypted or "", settings.app_secret_key)
        if target_table and target_table in (source.pg_allowed_tables or []) and target_table != source.selected_table:
            try:
                inspection = inspect_postgres_table(
                    host=source.pg_host or "",
                    port=source.pg_port or 5432,
                    database=source.pg_database or "",
                    username=source.pg_username or "",
                    password=decrypted_pw,
                    sslmode=source.pg_sslmode or "prefer",
                    full_table_name=target_table,
                    preview_limit=settings.preview_row_limit,
                    query_timeout_ms=settings.query_timeout_ms,
                )
                source.selected_table = target_table
                source.row_count = inspection["row_count"]
                source.column_count = inspection["column_count"]
                source.columns_metadata = inspection["columns_metadata"]
                source.preview_rows = inspection["preview_rows"]
                source.preparation_notes = inspection["preparation_notes"]
                db.commit()
                db.refresh(source)
            except PostgresConnectionError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    outcome = answer_question_for_source(
        source=source,
        question=payload.question,
        target_table=target_table,
        decrypted_pg_password=decrypted_pw,
        max_rows=settings.max_result_rows,
        query_timeout_ms=settings.query_timeout_ms,
        use_ai_assistant=payload.use_ai_assistant,
    )

    ai_summary = None
    ai_assisted = False
    if payload.use_ai_assistant and outcome.status == "answered" and outcome.rows:
        ai_summary = summarize_computed_result(
            question=payload.question,
            computed_summary=outcome.summary or "",
            columns=outcome.columns or [],
            rows=outcome.rows or [],
        )
        ai_assisted = ai_summary is not None

    lineage_info = {
        "source_name": source.name,
        "source_type": source.source_type,
        "target_table": target_table if source.source_type == "postgres" else None,
        "engine": "PostgreSQL Read-Only" if source.source_type == "postgres" else "Pandas Verified",
        "rows_scanned": int(source.row_count or 0),
        "rows_returned": int(outcome.row_count or 0),
        "filters_applied": getattr(outcome, "applied_filters", []) or [],
        "prep_rules_applied": [
            k for k, v in (source.preparation_rules or {}).items()
            if v
        ],
        "execution_ms": outcome.execution_ms,
    }

    record = QuestionHistory(
        source_id=source.id,
        target_table=target_table if source.source_type == "postgres" else None,
        question=payload.question.strip(),
        status=outcome.status,
        clarification_prompt=outcome.clarification_prompt,
        summary=outcome.summary,
        generated_sql=outcome.generated_sql,
        query_explanation=outcome.query_explanation,
        columns=outcome.columns or [],
        rows=outcome.rows or [],
        row_count=outcome.row_count,
        truncated=outcome.truncated,
        chart_config=outcome.chart_config,
        lineage=lineage_info,
        ai_assisted=ai_assisted,
        ai_summary=ai_summary,
        execution_ms=outcome.execution_ms,
        error_message=outcome.error_message,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


@router.get("", response_model=list[QuestionHistoryOut])
def list_question_history(
    source_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    query = db.query(QuestionHistory).join(DataSource, QuestionHistory.source_id == DataSource.id)
    if user:
        query = query.filter(or_(DataSource.owner_id == user.id, DataSource.owner_id.is_(None)))
    else:
        query = query.filter(DataSource.owner_id.is_(None))
    if source_id:
        query = query.filter(QuestionHistory.source_id == source_id)
    return query.order_by(QuestionHistory.created_at.desc()).limit(limit).all()


@router.delete("/{question_id}", status_code=204)
def delete_question(
    question_id: str,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    item = db.get(QuestionHistory, question_id)
    if not item:
        raise HTTPException(status_code=404, detail="Question history record not found.")
    ensure_source_access(db.get(DataSource, item.source_id), user)
    db.delete(item)
    db.commit()
