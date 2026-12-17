from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import DataSource
from app.schemas import AssistantHelperRequest, AssistantHelperResponse
from app.services.ai_assistant import assist_with_schema

router = APIRouter(prefix="/api/assistant", tags=["Optional AI Assistant"])


@router.post("/suggest", response_model=AssistantHelperResponse)
def suggest_questions(payload: AssistantHelperRequest, db: Session = Depends(get_db)):
    source = db.get(DataSource, payload.source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Data source not found.")
    if source.status != "ready":
        raise HTTPException(status_code=400, detail="Data source must be ready before asking the assistant.")

    result = assist_with_schema(
        source_name=f"{source.name}" + (f" ({payload.target_table})" if payload.target_table else ""),
        columns_meta=source.columns_metadata or [],
        user_prompt=payload.prompt,
    )
    return AssistantHelperResponse(**result)
