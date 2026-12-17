import csv
import io
import json
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import DataSource, QuestionHistory, SavedReport
from app.schemas import CreateReportRequest, SavedReportOut
from app.security import sanitize_filename

router = APIRouter(prefix="/api/reports", tags=["Reports"])


@router.post("", response_model=SavedReportOut, status_code=status.HTTP_201_CREATED)
def create_report(payload: CreateReportRequest, db: Session = Depends(get_db)):
    question = db.get(QuestionHistory, payload.question_id)
    if not question:
        raise HTTPException(status_code=404, detail="Question result not found.")
    if question.status != "answered":
        raise HTTPException(
            status_code=400,
            detail="Only answered questions with valid results can be saved as reports.",
        )

    source = db.get(DataSource, question.source_id)
    report = SavedReport(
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
def list_reports(db: Session = Depends(get_db)):
    return db.query(SavedReport).order_by(SavedReport.created_at.desc()).all()


@router.get("/{report_id}", response_model=SavedReportOut)
def get_report(report_id: str, db: Session = Depends(get_db)):
    report = db.get(SavedReport, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="Saved report not found.")
    return report


@router.get("/{report_id}/export")
def export_report(
    report_id: str,
    format: str = Query(default="csv", pattern="^(csv|json)$"),
    db: Session = Depends(get_db),
):
    report = db.get(SavedReport, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="Saved report not found.")

    base_name = sanitize_filename(report.title) or "report"
    if format == "json":
        payload = {
            "id": report.id,
            "title": report.title,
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
def delete_report(report_id: str, db: Session = Depends(get_db)):
    report = db.get(SavedReport, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="Saved report not found.")
    db.delete(report)
    db.commit()
