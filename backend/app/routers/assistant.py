from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth_deps import ensure_source_access, get_current_user_optional
from app.database import get_db
from app.models import DataSource, User
from app.schemas import AssistantHelperRequest, AssistantHelperResponse
from app.services.ai_assistant import assist_with_schema, get_assistant_status

router = APIRouter(prefix="/api/assistant", tags=["Optional AI Assistant"])


@router.get("/status")
def assistant_status():
    return get_assistant_status()


@router.post("/suggest", response_model=AssistantHelperResponse)
def suggest_questions(
    payload: AssistantHelperRequest,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    source = ensure_source_access(db.get(DataSource, payload.source_id), user)
    if source.status != "ready":
        raise HTTPException(status_code=400, detail="Data source must be ready before asking the assistant.")

    result = assist_with_schema(
        source_name=f"{source.name}" + (f" ({payload.target_table})" if payload.target_table else ""),
        columns_meta=source.columns_metadata or [],
        user_prompt=payload.prompt,
    )
    return AssistantHelperResponse(**result)
