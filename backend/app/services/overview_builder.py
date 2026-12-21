from pathlib import Path
from typing import Any
import pandas as pd

from app.services.chart_builder import build_chart_config
from app.services.file_ingestion import dataframe_to_json_rows, load_dataframe_from_file
from app.services.nl_query_engine import extract_location_series


def build_source_overview(source) -> dict[str, Any]:
    """Compute real BI overview KPIs, primary chart, breakdown, and statistical auto-insights."""
    cols_meta = source.columns_metadata or []
    total_rows = int(source.row_count or 0)
    total_columns = int(source.column_count or len(cols_meta))

    if total_rows > 0 and total_columns > 0 and cols_meta:
        total_cells = total_rows * total_columns
        missing_cells = sum(int(c.get("missing_count") or 0) for c in cols_meta)
        completeness_pct = round(max(0.0, min(100.0, ((total_cells - missing_cells) / total_cells) * 100.0)), 1)
    else:
        completeness_pct = 100.0 if total_rows > 0 else 0.0

    type_counts = {"numeric": 0, "datetime": 0, "text": 0, "boolean": 0, "other": 0}
    for c in cols_meta:
        t = c.get("inferred_type", "string")
        if t in ("integer", "float"):
            type_counts["numeric"] += 1
        elif t == "datetime":
            type_counts["datetime"] += 1
        elif t == "string":
            type_counts["text"] += 1
        elif t == "boolean":
            type_counts["boolean"] += 1
        else:
            type_counts["other"] += 1

    primary_chart = None
    chart_columns: list[str] = []
    chart_rows: list[dict[str, Any]] = []
    chart_caption = ""
    breakdown_title = "Category Distribution"
    breakdown_column: str | None = None
    breakdown_mode: str = "eq"
    breakdown_items: list[dict[str, Any]] = []
    auto_insights: list[dict[str, Any]] = []

    df: pd.DataFrame | None = None
    if source.source_type in ("csv", "excel", "json") and source.file_path:
        try:
            df, _, _ = load_dataframe_from_file(
                Path(source.file_path),
                source.source_type,
                rules=getattr(source, "preparation_rules", None),
            )
        except Exception:
            df = None
    elif source.preview_rows:
        df = pd.DataFrame(source.preview_rows)

    if df is not None and not df.empty:
        numeric_cols = [c["name"] for c in cols_meta if c.get("inferred_type") in ("integer", "float") and c["name"] in df.columns]
        date_cols = [c["name"] for c in cols_meta if c.get("inferred_type") == "datetime" and c["name"] in df.columns]
        text_cols = [c["name"] for c in cols_meta if c.get("inferred_type") in ("string", "boolean") and c["name"] in df.columns]

        # 1. Primary BI Chart
        if date_cols and numeric_cols:
            d_col, m_col = date_cols[0], numeric_cols[0]
            work = df[[d_col, m_col]].copy()
            work[d_col] = pd.to_datetime(work[d_col], errors="coerce")
            work[m_col] = pd.to_numeric(work[m_col], errors="coerce")
            work = work.dropna()
            if not work.empty:
                work["period"] = work[d_col].dt.to_period("M").astype(str)
                grouped = work.groupby("period")[m_col].sum().round(2).reset_index().sort_values("period").tail(24)
                if len(grouped) >= 2:
                    chart_columns = ["period", m_col]
                    chart_rows = dataframe_to_json_rows(grouped)
                    primary_chart = build_chart_config(
                        f"Monthly {m_col}",
                        chart_columns,
                        chart_rows,
                        x_col="period",
                        y_cols=[m_col],
                        preferred_type="area",
                    )
                    chart_caption = f"Auto-generated monthly trend of {m_col} from '{d_col}'."

                    # Trend spike/drop Auto-Insight
                    prev_val = float(grouped.iloc[-2][m_col])
                    last_val = float(grouped.iloc[-1][m_col])
                    if prev_val != 0:
                        delta_pct = round(((last_val - prev_val) / abs(prev_val)) * 100.0, 1)
                        direction = "up" if delta_pct >= 0 else "down"
                        auto_insights.append(
                            {
                                "title": f"Latest Period {direction.title()} ({delta_pct:+.1f}%)",
                                "detail": f"{grouped.iloc[-1]['period']} {m_col} moved to {last_val:,.2f} vs {prev_val:,.2f} in {grouped.iloc[-2]['period']}.",
                                "severity": "positive" if delta_pct >= 0 else "warning",
                                "suggested_question": f"What were monthly {m_col} over time?",
                            }
                        )

        if primary_chart is None and text_cols:
            low_card = [c for c in text_cols if 2 <= df[c].dropna().nunique() <= 25]
            addr_cols = [c for c in text_cols if any(k in c.lower() for k in ("address", "location", "city", "area"))]
            if low_card:
                c_col = low_card[0]
                if numeric_cols:
                    m_col = numeric_cols[0]
                    work = df[[c_col, m_col]].dropna().copy()
                    work[m_col] = pd.to_numeric(work[m_col], errors="coerce")
                    grouped = work.groupby(c_col)[m_col].sum().round(2).reset_index(name=m_col).sort_values(m_col, ascending=False).head(10)
                    y_name = m_col
                    title = f"Top {c_col} by {m_col}"
                else:
                    grouped = df[c_col].dropna().astype(str).value_counts().head(10).reset_index()
                    grouped.columns = [c_col, "record_count"]
                    y_name = "record_count"
                    title = f"Records by {c_col}"
                if len(grouped) >= 2:
                    chart_columns = list(grouped.columns)
                    chart_rows = dataframe_to_json_rows(grouped)
                    primary_chart = build_chart_config(title, chart_columns, chart_rows, x_col=c_col, y_cols=[y_name], preferred_type="bar")
                    chart_caption = f"Top {len(chart_rows)} groups from '{c_col}'."
            elif addr_cols:
                a_col = addr_cols[0]
                extracted = extract_location_series(df[a_col]).dropna()
                if not extracted.empty:
                    vc = extracted.value_counts().head(10).reset_index()
                    vc.columns = ["location", "record_count"]
                    if len(vc) >= 2:
                        chart_columns = ["location", "record_count"]
                        chart_rows = dataframe_to_json_rows(vc)
                        primary_chart = build_chart_config(
                            f"Top Locations from {a_col}",
                            chart_columns,
                            chart_rows,
                            x_col="location",
                            y_cols=["record_count"],
                            preferred_type="bar",
                        )
                        chart_caption = f"Auto-extracted city/location distribution from '{a_col}'."

        # 2. Horizontal breakdown bars (top 6 categories or extracted locations)
        if text_cols:
            low_card = [c for c in text_cols if 2 <= df[c].dropna().nunique() <= 30]
            addr_cols = [c for c in text_cols if any(k in c.lower() for k in ("address", "location", "city", "area"))]
            if low_card:
                c_col = low_card[0]
                breakdown_column = c_col
                breakdown_mode = "eq"
                if numeric_cols:
                    m_col = numeric_cols[0]
                    s = df.groupby(c_col)[m_col].sum().sort_values(ascending=False)
                    total_v = float(s.sum()) or 1.0
                    breakdown_title = f"{m_col} by {c_col}"
                    breakdown_items = [
                        {"label": str(k), "count": round(float(v), 2), "pct": round((float(v) / total_v) * 100.0, 1)}
                        for k, v in s.head(6).items()
                    ]
                else:
                    vc = df[c_col].dropna().astype(str).value_counts()
                    total_v = float(vc.sum()) or 1.0
                    breakdown_title = f"Records by {c_col}"
                    breakdown_items = [
                        {"label": str(k), "count": int(v), "pct": round((float(v) / total_v) * 100.0, 1)}
                        for k, v in vc.head(6).items()
                    ]
            elif addr_cols:
                a_col = addr_cols[0]
                breakdown_column = a_col
                breakdown_mode = "contains"
                extracted = extract_location_series(df[a_col]).dropna()
                if not extracted.empty:
                    vc = extracted.value_counts()
                    total_v = float(vc.sum()) or 1.0
                    breakdown_title = f"Top Locations ({a_col})"
                    breakdown_items = [
                        {"label": str(k), "count": int(v), "pct": round((float(v) / total_v) * 100.0, 1)}
                        for k, v in vc.head(6).items()
                    ]

        # 3. Concentration / Pareto Auto-Insight
        if len(breakdown_items) >= 2:
            top2_pct = round(sum(float(i["pct"]) for i in breakdown_items[:2]), 1)
            top2_names = " & ".join(str(i["label"]) for i in breakdown_items[:2])
            if top2_pct >= 45.0:
                auto_insights.append(
                    {
                        "title": f"Top-Heavy Concentration ({top2_pct}%)",
                        "detail": f"{top2_names} drive {top2_pct}% of {breakdown_title.lower()}.",
                        "severity": "info",
                        "suggested_question": (
                            f"Differentiate records according to their location in {breakdown_column}"
                            if breakdown_mode == "contains" and breakdown_column
                            else f"Share of {numeric_cols[0]} by {breakdown_column}"
                            if numeric_cols and breakdown_column
                            else None
                        ),
                    }
                )

        # 4. Outlier Detection (IQR) on primary numeric column
        if numeric_cols and len(df) >= 8:
            m_col = numeric_cols[0]
            s = pd.to_numeric(df[m_col], errors="coerce").dropna()
            if len(s) >= 8:
                q1, q3 = float(s.quantile(0.25)), float(s.quantile(0.75))
                iqr = q3 - q1
                if iqr > 0:
                    upper = q3 + 1.5 * iqr
                    outliers = s[s > upper]
                    if len(outliers) > 0:
                        auto_insights.append(
                            {
                                "title": f"{len(outliers)} High-Value Outlier(s)",
                                "detail": f"'{m_col}' has {len(outliers)} record(s) above {upper:,.2f} (max {float(s.max()):,.2f}).",
                                "severity": "warning",
                                "suggested_question": f"Show records where {m_col} > {int(upper)}",
                            }
                        )

        # 5. Data Quality / Duplicates Auto-Insight
        dup_count = int(df.duplicated().sum())
        high_null_cols = [c["name"] for c in cols_meta if float(c.get("missing_pct") or 0) >= 10.0]
        if dup_count > 0 or high_null_cols:
            parts = []
            if dup_count > 0:
                parts.append(f"{dup_count} duplicate row(s)")
            if high_null_cols:
                parts.append(f"high missingness in {', '.join(high_null_cols[:3])}")
            auto_insights.append(
                {
                    "title": "Data Hygiene Opportunity",
                    "detail": f"Detected {' and '.join(parts)}. Use Custom Cleanup Rules in Data Inspector.",
                    "severity": "warning",
                    "suggested_question": None,
                }
            )
        elif completeness_pct == 100.0 and len(auto_insights) < 3:
            auto_insights.append(
                {
                    "title": "100% Complete Dataset",
                    "detail": f"All {total_rows:,} rows across {total_columns} columns have zero missing values.",
                    "severity": "positive",
                    "suggested_question": None,
                }
            )

    return {
        "source_id": source.id,
        "total_rows": total_rows,
        "total_columns": total_columns,
        "completeness_pct": completeness_pct,
        "type_counts": type_counts,
        "primary_chart": primary_chart,
        "chart_columns": chart_columns,
        "chart_rows": chart_rows,
        "chart_caption": chart_caption,
        "breakdown_title": breakdown_title,
        "breakdown_column": breakdown_column,
        "breakdown_mode": breakdown_mode,
        "breakdown_items": breakdown_items,
        "auto_insights": auto_insights[:4],
    }
