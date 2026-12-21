import csv
import html
import io
import json
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth_deps import ensure_report_access, ensure_source_access, get_current_user_optional
from app.database import get_db
from app.models import DataSource, QuestionHistory, SavedReport, User
from app.schemas import CreateReportRequest, ReportPinUpdate, ReportVisibilityUpdate, SavedReportOut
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


@router.get("/briefing/export")
def export_executive_briefing(
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Export pinned (or all visible) reports as a styled printable HTML Executive Briefing."""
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

    all_reports = query.order_by(SavedReport.created_at.desc()).all()
    pinned = [r for r in all_reports if r.is_pinned]
    chosen = pinned or all_reports

    cards_html = []
    for rep in chosen[:12]:
        cols = rep.columns or []
        head_html = "".join(f"<th>{html.escape(str(c))}</th>" for c in cols)
        rows_html = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(r.get(c, '—')))}</td>" for c in cols) + "</tr>"
            for r in (rep.rows or [])[:25]
        )
        cards_html.append(
            f"""
            <section class="report-card">
              <div class="meta">{html.escape(rep.source_name)} · {html.escape(rep.visibility.upper())}</div>
              <h2>{html.escape(rep.title)}</h2>
              <p class="question">Question: {html.escape(rep.question_text)}</p>
              <div class="summary">{html.escape(rep.summary)}</div>
              {f'<table><thead><tr>{head_html}</tr></thead><tbody>{rows_html}</tbody></table>' if cols else ''}
            </section>
            """
        )

    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Executive Data Insights Briefing</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0b1020; color: #f8fafc; margin: 0; padding: 32px; }}
    .wrap {{ max-width: 980px; margin: 0 auto; }}
    h1 {{ margin: 0 0 6px; font-size: 26px; }}
    .sub {{ color: #94a3b8; margin-bottom: 24px; font-size: 14px; }}
    .report-card {{ background: #111936; border: 1px solid rgba(148,163,184,0.2); border-radius: 14px; padding: 20px; margin-bottom: 20px; page-break-inside: avoid; }}
    .meta {{ font-size: 12px; color: #818cf8; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; }}
    h2 {{ margin: 6px 0; font-size: 19px; }}
    .question {{ color: #cbd5e1; font-size: 13px; margin: 0 0 12px; }}
    .summary {{ background: rgba(59,130,246,0.14); border: 1px solid rgba(96,165,250,0.3); padding: 10px 14px; border-radius: 10px; margin-bottom: 14px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
    th, td {{ border-bottom: 1px solid rgba(148,163,184,0.15); padding: 7px 10px; text-align: left; }}
    th {{ color: #cbd5e1; background: rgba(15,23,42,0.8); }}
    @media print {{ body {{ background: #ffffff; color: #0f172a; }} .report-card {{ background: #ffffff; border-color: #cbd5e1; }} .summary {{ background: #eff6ff; color: #1e3a8a; }} }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Executive Business Data Briefing</h1>
    <div class="sub">{len(chosen)} report(s) included ({'Pinned Executive Board' if pinned else 'All Saved Reports'}) · Print or Save as PDF</div>
    {''.join(cards_html) or '<p>No saved reports available yet.</p>'}
  </div>
</body>
</html>"""
    return Response(
        content=doc,
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="executive_briefing.html"'},
    )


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


@router.patch("/{report_id}/pin", response_model=SavedReportOut)
def update_report_pin(
    report_id: str,
    payload: ReportPinUpdate,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    report = ensure_report_access(db.get(SavedReport, report_id), user)
    report.is_pinned = payload.is_pinned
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
