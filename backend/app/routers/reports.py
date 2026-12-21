import csv
import io
import json
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth_deps import ensure_report_access, ensure_source_access, get_current_user_optional
from app.database import get_db
from app.models import DataSource, QuestionHistory, SavedReport, User
from app.schemas import CreateReportRequest, ReportVisibilityUpdate, SavedReportOut
from app.security import sanitize_filename

router = APIRouter(prefix="/api/reports", tags=["Reports"])


@router.post("", response_model=SavedReportOut, status_code=status.HTTP_201_CREATED)
def create_report(
    payload: CreateReportRequest,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    question = db.get(QuestionHistory, payload.question_id)
    if not question:
        raise HTTPException(status_code=404, detail="Question result not found.")
    if question.status != "answered":
        raise HTTPException(
            status_code=400,
            detail="Only answered questions with valid results can be saved as reports.",
        )

    source = ensure_source_access(db.get(DataSource, question.source_id), user)
    report = SavedReport(
        owner_id=user.id if user else None,
        visibility=payload.visibility,
        title=payload.title.strip(),
        description=payload.description,
        source_id=question.source_id,
        source_name=source.name if source else "Deleted Source",
        target_table=question.target_table,
        question_id=question.id,
        question_text=question.question,
        summary=question.summary or "",
        generated_sql=question.generated_sql,
        query_explanation=question.query_explanation,
        columns=question.columns,
        rows=question.rows,
        chart_config=question.chart_config,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


@router.get("", response_model=list[SavedReportOut])
def list_reports(
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    query = db.query(SavedReport)
    if user:
        query = query.filter(
            or_(
                SavedReport.owner_id == user.id,
                SavedReport.visibility == "shared",
                SavedReport.owner_id.is_(None),
            )
        )
    else:
        query = query.filter(or_(SavedReport.owner_id.is_(None), SavedReport.visibility == "shared"))
    return query.order_by(SavedReport.created_at.desc()).all()


@router.get("/{report_id}", response_model=SavedReportOut)
def get_report(
    report_id: str,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    return ensure_report_access(db.get(SavedReport, report_id), user)


@router.patch("/{report_id}/visibility", response_model=SavedReportOut)
def update_report_visibility(
    report_id: str,
    payload: ReportVisibilityUpdate,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    report = ensure_report_access(db.get(SavedReport, report_id), user, require_owner=True)
    report.visibility = payload.visibility
    db.commit()
    db.refresh(report)
    return report


@router.get("/{report_id}/export")
def export_report(
    report_id: str,
    format: str = Query(default="csv", pattern="^(csv|json)$"),
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    report = ensure_report_access(db.get(SavedReport, report_id), user)

    base_name = sanitize_filename(report.title) or "report"
    if format == "json":
        payload = {
            "id": report.id,
            "title": report.title,
            "visibility": report.visibility,
            "description": report.description,
            "source_name": report.source_name,
            "target_table": report.target_table,
            "question": report.question_text,
            "summary": report.summary,
            "generated_sql": report.generated_sql,
            "query_explanation": report.query_explanation,
            "columns": report.columns,
            "rows": report.rows,
            "created_at": report.created_at.isoformat(),
        }
        return Response(
            content=json.dumps(payload, indent=2, ensure_ascii=False),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{base_name}.json"'},
        )

    output = io.StringIO()
    cols = report.columns or (list(report.rows[0].keys()) if report.rows else [])
    writer = csv.DictWriter(output, fieldnames=cols)
    if cols:
        writer.writeheader()
        for row in report.rows:
            writer.writerow({c: row.get(c, "") for c in cols})

    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{base_name}.csv"'},
    )


@router.delete("/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_report(
    report_id: str,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    report = ensure_report_access(db.get(SavedReport, report_id), user, require_owner=True)
    db.delete(report)
    db.commit()
