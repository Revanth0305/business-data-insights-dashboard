import re
from pathlib import Path
from typing import Any
import numpy as np
import pandas as pd

from app.config import get_settings
from app.security import decrypt_secret
from app.services.chart_builder import build_chart_config
from app.services.file_ingestion import dataframe_to_json_rows, load_dataframe_from_file
from app.services.nl_query_engine import extract_location_series
from app.services.postgres_connector import _quote_ident, execute_readonly_sql
from app.services.sql_validator import validate_select_sql


def _normalize_points(values: list[float], min_floor: float = 12.0, limit: int = 12) -> list[float]:
    """Scale numeric series into [min_floor, 100] for SVG sparklines and mini-bars."""
    clean = [float(v) for v in values[:limit] if v is not None and not np.isnan(v)]
    if not clean:
        return []
    hi = max(clean)
    lo = min(clean)
    if hi <= 0 and lo <= 0:
        return [min_floor for _ in clean]
    if abs(hi - lo) < 1e-9:
        return [round(max(min_floor, 75.0), 1) for _ in clean]
    return [
        round(min_floor + ((v - lo) / (hi - lo)) * (100.0 - min_floor), 1)
        for v in clean
    ]


def _scan_period_anomalies(
    periods: list[str],
    values: list[float],
    metric_label: str,
) -> list[dict[str, Any]]:
    """Scan all historical consecutive period pairs for notable spikes, drops, and latest movement."""
    insights: list[dict[str, Any]] = []
    if len(periods) < 2 or len(values) < 2:
        return insights

    moves: list[tuple[int, float, float, float]] = []
    for idx in range(1, len(periods)):
        prev_val = float(values[idx - 1])
        curr_val = float(values[idx])
        if abs(prev_val) < 1e-9:
            continue
        delta_pct = round(((curr_val - prev_val) / abs(prev_val)) * 100.0, 1)
        moves.append((idx, delta_pct, prev_val, curr_val))

    if not moves:
        return insights

    peak_idx, peak_pct, peak_prev, peak_curr = max(moves, key=lambda m: abs(m[1]))
    latest_idx, latest_pct, latest_prev, latest_curr = moves[-1]

    if abs(peak_pct) >= 15.0:
        kind = "Spike" if peak_pct >= 0 else "Drop"
        where_label = "Latest" if peak_idx == latest_idx else "Peak Historical"
        insights.append(
            {
                "title": f"{where_label} {kind} ({peak_pct:+.1f}%)",
                "detail": (
                    f"{periods[peak_idx]} {metric_label} moved to {peak_curr:,.2f} "
                    f"vs {peak_prev:,.2f} in {periods[peak_idx - 1]}."
                ),
                "severity": "positive" if peak_pct >= 0 else "warning",
                "suggested_question": f"What were monthly {metric_label} over time?",
            }
        )

    if peak_idx != latest_idx or abs(peak_pct) < 15.0:
        direction = "Up" if latest_pct >= 0 else "Down"
        if abs(latest_pct) >= 5.0 or not insights:
            insights.append(
                {
                    "title": f"Latest Period {direction} ({latest_pct:+.1f}%)",
                    "detail": (
                        f"{periods[latest_idx]} {metric_label} moved to {latest_curr:,.2f} "
                        f"vs {latest_prev:,.2f} in {periods[latest_idx - 1]}."
                    ),
                    "severity": "positive" if latest_pct >= 0 else "warning",
                    "suggested_question": f"What were monthly {metric_label} over time?",
                }
            )

    return insights[:2]


def _scan_numeric_iqr_outliers(df: pd.DataFrame, numeric_cols: list[str]) -> list[dict[str, Any]]:
    """Detect both upper (> Q3 + 1.5*IQR) and lower (< Q1 - 1.5*IQR) outliers across numeric columns."""
    candidates: list[tuple[float, dict[str, Any]]] = []
    for m_col in numeric_cols[:8]:
        s = pd.to_numeric(df[m_col], errors="coerce").dropna()
        if len(s) < 8:
            continue
        q1, q3 = float(s.quantile(0.25)), float(s.quantile(0.75))
        iqr = q3 - q1
        if iqr <= 0:
            continue
        lower = q1 - 1.5 * iqr
        upper = q3 + 1.5 * iqr
        high_out = s[s > upper]
        low_out = s[s < lower]
        total_out = len(high_out) + len(low_out)
        if total_out == 0:
            continue

        max_dev = 0.0
        if len(high_out) > 0:
            max_dev = max(max_dev, float((high_out.max() - upper) / iqr))
        if len(low_out) > 0:
            max_dev = max(max_dev, float((lower - low_out.min()) / iqr))

        parts = []
        if len(high_out) > 0:
            parts.append(f"{len(high_out)} high (> {upper:,.2f}, max {float(s.max()):,.2f})")
        if len(low_out) > 0:
            parts.append(f"{len(low_out)} low (< {lower:,.2f}, min {float(s.min()):,.2f})")

        suggested = (
            f"Show records where {m_col} > {int(upper)}"
            if len(high_out) >= len(low_out)
            else f"Show records where {m_col} < {int(lower)}"
        )
        score = total_out + max_dev
        candidates.append(
            (
                score,
                {
                    "title": f"{total_out} Outlier(s) in {m_col}",
                    "detail": f"IQR anomaly scan on '{m_col}': {'; '.join(parts)}.",
                    "severity": "warning",
                    "suggested_question": suggested,
                },
            )
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [c[1] for c in candidates[:2]]


def _build_pareto_insight(
    breakdown_items: list[dict[str, Any]],
    breakdown_title: str,
    breakdown_column: str | None,
    breakdown_mode: str,
    numeric_cols: list[str],
) -> dict[str, Any] | None:
    if len(breakdown_items) < 2:
        return None
    top2_pct = round(sum(float(i["pct"]) for i in breakdown_items[:2]), 1)
    top2_names = " & ".join(str(i["label"]) for i in breakdown_items[:2])
    if top2_pct < 45.0:
        return None
    suggested = (
        f"Differentiate records according to their location in {breakdown_column}"
        if breakdown_mode == "contains" and breakdown_column
        else f"Share of {numeric_cols[0]} by {breakdown_column}"
        if numeric_cols and breakdown_column
        else None
    )
    return {
        "title": f"Top-Heavy Concentration ({top2_pct}%)",
        "detail": f"{top2_names} drive {top2_pct}% of {breakdown_title.lower()}.",
        "severity": "info",
        "suggested_question": suggested,
    }


def _compute_real_sparklines(
    df: pd.DataFrame,
    cols_meta: list[dict[str, Any]],
    numeric_cols: list[str],
    record_series: list[float],
    activity_series: list[float],
    breakdown_items: list[dict[str, Any]],
) -> tuple[dict[str, list[float]], list[int]]:
    col_fill_pcts: list[float] = []
    for c in list(df.columns)[:12]:
        pct = round(float(df[c].notna().mean()) * 100.0, 1) if len(df) > 0 else 0.0
        col_fill_pcts.append(pct)

    rec_pts = _normalize_points(record_series, min_floor=16.0, limit=10)
    if not rec_pts and breakdown_items:
        rec_pts = _normalize_points([float(i["count"]) for i in breakdown_items], min_floor=16.0, limit=10)
    if not rec_pts and numeric_cols and len(df) >= 4:
        s = pd.to_numeric(df[numeric_cols[0]], errors="coerce").dropna()
        if len(s) >= 4:
            hist, _ = np.histogram(s, bins=min(8, max(4, len(s) // 4)))
            rec_pts = _normalize_points([float(x) for x in hist], min_floor=16.0, limit=10)

    act_pts = _normalize_points(activity_series, min_floor=14.0, limit=10)
    if not act_pts and numeric_cols and len(df) >= 4:
        s = pd.to_numeric(df[numeric_cols[0]], errors="coerce").dropna()
        if len(s) >= 4:
            q_vals = [float(s.quantile(q)) for q in np.linspace(0.1, 0.9, 8)]
            act_pts = _normalize_points(q_vals, min_floor=14.0, limit=10)

    col_pts = _normalize_points([c if c > 0 else 10.0 for c in col_fill_pcts], min_floor=20.0, limit=10)
    distinct_pts = _normalize_points(
        [float(c.get("distinct_count") or 1) for c in cols_meta[:10]],
        min_floor=18.0,
        limit=10,
    )

    health_bars: list[int] = []
    if numeric_cols and len(df) >= 6:
        s = pd.to_numeric(df[numeric_cols[0]], errors="coerce").dropna()
        if len(s) >= 6:
            hist, _ = np.histogram(s, bins=12)
            health_bars = [int(round(v)) for v in _normalize_points([float(x) for x in hist], min_floor=10.0, limit=12)]
    if not health_bars and col_fill_pcts:
        health_bars = [max(8, min(100, int(round(p)))) for p in col_fill_pcts[:12]]

    return (
        {
            "records": rec_pts,
            "columns": distinct_pts or col_pts,
            "completeness": col_pts,
            "activity": act_pts or rec_pts,
        },
        health_bars,
    )


def _build_postgres_sql_overview(
    source,
    cols_meta: list[dict[str, Any]],
    type_counts: dict[str, int],
    filter_col: str | None,
    filter_val: str | None,
    filter_mode: str,
) -> dict[str, Any] | None:
    """Compute full-table KPIs, charts, trends, and two-sided IQR outliers using safe read-only SQL."""
    settings = get_settings()
    if not (
        source.pg_host
        and source.pg_database
        and source.pg_username
        and source.pg_password_encrypted
        and source.selected_table
    ):
        return None

    table_full = source.selected_table
    schema_name, tbl_name = table_full.split(".", 1) if "." in table_full else ("public", table_full)
    table_ident = _quote_ident(schema_name, tbl_name)
    allowed_tables = list(dict.fromkeys([*(source.pg_allowed_tables or []), table_full]))

    password = decrypt_secret(source.pg_password_encrypted, settings.app_secret_key)
    valid_col_names = {c["name"] for c in cols_meta}

    where_sql = ""
    where_params: list[Any] = []
    active_filter_label: str | None = None
    if filter_col and filter_val is not None and filter_col in valid_col_names:
        f_ident = _quote_ident(filter_col)
        if filter_mode == "contains":
            where_sql = f"WHERE CAST({f_ident} AS TEXT) ILIKE %s"
            where_params = [f"%{filter_val.strip()}%"]
        else:
            where_sql = f"WHERE LOWER(TRIM(CAST({f_ident} AS TEXT))) = LOWER(TRIM(%s))"
            where_params = [filter_val.strip()]
        active_filter_label = f"{filter_col} = {filter_val.strip()}"

    def _run_sql(sql: str, params: list[Any] | None = None, max_rows: int = 200) -> dict[str, Any]:
        validate_select_sql(sql, allowed_tables=allowed_tables)
        return execute_readonly_sql(
            host=source.pg_host,
            port=source.pg_port or 5432,
            database=source.pg_database,
            username=source.pg_username,
            password=password,
            sslmode=source.pg_sslmode or "prefer",
            validated_sql=sql,
            max_rows=max_rows,
            query_timeout_ms=settings.query_timeout_ms,
            params=params,
        )

    try:
        # 1. Exact row count & per-column fill completeness across the full table/slice
        profiled_cols = cols_meta[:12]
        nn_exprs = ", ".join(f"COUNT({_quote_ident(c['name'])}) AS nn_{idx}" for idx, c in enumerate(profiled_cols))
        kpi_sql = f"SELECT COUNT(*) AS total_rows{', ' + nn_exprs if nn_exprs else ''} FROM {table_ident} {where_sql}".strip()
        kpi_res = _run_sql(kpi_sql, where_params, max_rows=1)
        kpi_row = kpi_res["rows"][0] if kpi_res["rows"] else {"total_rows": 0}
        total_rows = int(kpi_row.get("total_rows") or 0)
        total_columns = int(source.column_count or len(cols_meta))

        col_fill_pcts: list[float] = []
        if total_rows > 0 and profiled_cols:
            for idx in range(len(profiled_cols)):
                nn = int(kpi_row.get(f"nn_{idx}") or 0)
                col_fill_pcts.append(round((nn / total_rows) * 100.0, 1))
            completeness_pct = round(sum(col_fill_pcts) / len(col_fill_pcts), 1)
        else:
            completeness_pct = 100.0 if total_rows > 0 else 0.0

        numeric_cols = [c["name"] for c in cols_meta if c.get("inferred_type") in ("integer", "float")]
        date_cols = [c["name"] for c in cols_meta if c.get("inferred_type") == "datetime"]
        text_cols = [c["name"] for c in cols_meta if c.get("inferred_type") in ("string", "boolean")]

        primary_chart = None
        chart_columns: list[str] = []
        chart_rows: list[dict[str, Any]] = []
        chart_caption = ""
        auto_insights: list[dict[str, Any]] = []
        record_series: list[float] = []
        activity_series: list[float] = []

        # 2. Full-table trend scan & primary chart
        if date_cols and numeric_cols and total_rows > 0:
            d_col, m_col = date_cols[0], numeric_cols[0]
            d_id, m_id = _quote_ident(d_col), _quote_ident(m_col)
            not_null_clause = f"{where_sql} AND {d_id} IS NOT NULL AND {m_id} IS NOT NULL" if where_sql else f"WHERE {d_id} IS NOT NULL AND {m_id} IS NOT NULL"
            trend_sql = (
                f"SELECT TO_CHAR(DATE_TRUNC('month', {d_id}), 'YYYY-MM') AS period, "
                f"ROUND(CAST(SUM({m_id}) AS NUMERIC), 2) AS {m_id}, COUNT(*) AS _cnt "
                f"FROM {table_ident} {not_null_clause} GROUP BY 1 ORDER BY 1 ASC"
            )
            trend_res = _run_sql(trend_sql, where_params, max_rows=120)
            t_rows = trend_res["rows"]
            if len(t_rows) >= 2:
                periods = [str(r["period"]) for r in t_rows]
                vals = [float(r[m_col] or 0) for r in t_rows]
                record_series = [float(r["_cnt"] or 0) for r in t_rows]
                activity_series = vals
                display_rows = [{"period": str(r["period"]), m_col: float(r[m_col] or 0)} for r in t_rows[-24:]]
                chart_columns = ["period", m_col]
                chart_rows = display_rows
                primary_chart = build_chart_config(
                    f"Monthly {m_col}",
                    chart_columns,
                    chart_rows,
                    x_col="period",
                    y_cols=[m_col],
                    preferred_type="area",
                )
                chart_caption = f"Full-table SQL monthly trend of {m_col} from '{d_col}' ({len(t_rows)} periods)."
                auto_insights.extend(_scan_period_anomalies(periods, vals, m_col))

        # 3. Full-table categorical breakdown (pivot to secondary dimension when sliced on primary)
        breakdown_title = "Category Distribution"
        breakdown_column: str | None = None
        breakdown_mode = "eq"
        breakdown_items: list[dict[str, Any]] = []

        cat_candidates = [c for c in text_cols if c != filter_col] if filter_col and len(text_cols) > 1 else text_cols
        if cat_candidates and total_rows > 0:
            c_col = cat_candidates[0]
            c_id = _quote_ident(c_col)
            breakdown_column = c_col
            if numeric_cols:
                m_col = numeric_cols[0]
                m_id = _quote_ident(m_col)
                bd_sql = (
                    f"SELECT COALESCE(CAST({c_id} AS TEXT), '(Missing)') AS label, "
                    f"ROUND(CAST(SUM({m_id}) AS NUMERIC), 2) AS val "
                    f"FROM {table_ident} {where_sql} GROUP BY 1 ORDER BY 2 DESC"
                ).strip()
                breakdown_title = f"{m_col} by {c_col}"
            else:
                bd_sql = (
                    f"SELECT COALESCE(CAST({c_id} AS TEXT), '(Missing)') AS label, "
                    f"COUNT(*) AS val "
                    f"FROM {table_ident} {where_sql} GROUP BY 1 ORDER BY 2 DESC"
                ).strip()
                breakdown_title = f"Records by {c_col}"

            bd_res = _run_sql(bd_sql, where_params, max_rows=20)
            bd_rows = bd_res["rows"]
            total_bd = sum(float(r.get("val") or 0) for r in bd_rows) or 1.0
            breakdown_items = [
                {
                    "label": str(r["label"]),
                    "count": round(float(r["val"] or 0), 2),
                    "pct": round((float(r["val"] or 0) / total_bd) * 100.0, 1),
                }
                for r in bd_rows[:6]
            ]
            if primary_chart is None and len(bd_rows) >= 2:
                y_name = numeric_cols[0] if numeric_cols else "record_count"
                chart_columns = [c_col, y_name]
                chart_rows = [{c_col: str(r["label"]), y_name: round(float(r["val"] or 0), 2)} for r in bd_rows[:10]]
                primary_chart = build_chart_config(
                    f"Top {c_col} by {y_name}" if numeric_cols else f"Records by {c_col}",
                    chart_columns,
                    chart_rows,
                    x_col=c_col,
                    y_cols=[y_name],
                    preferred_type="bar",
                )
                chart_caption = f"Full-table SQL top {len(chart_rows)} groups from '{c_col}'."
                record_series = [float(r["val"] or 0) for r in bd_rows[:10]]

            pareto = _build_pareto_insight(breakdown_items, breakdown_title, breakdown_column, breakdown_mode, numeric_cols)
            if pareto:
                auto_insights.append(pareto)

        # 4. Full-table two-sided IQR outlier scan across up to 4 numeric columns
        if numeric_cols and total_rows >= 8:
            outlier_candidates: list[tuple[int, dict[str, Any]]] = []
            for m_col in numeric_cols[:4]:
                m_id = _quote_ident(m_col)
                q_sql = (
                    f"SELECT "
                    f"PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY {m_id}) AS q1, "
                    f"PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY {m_id}) AS q3, "
                    f"MIN({m_id}) AS min_v, MAX({m_id}) AS max_v "
                    f"FROM {table_ident} {where_sql}"
                ).strip()
                q_res = _run_sql(q_sql, where_params, max_rows=1)
                if not q_res["rows"]:
                    continue
                qr = q_res["rows"][0]
                if qr.get("q1") is None or qr.get("q3") is None:
                    continue
                q1, q3 = float(qr["q1"]), float(qr["q3"])
                iqr = q3 - q1
                if iqr <= 0:
                    continue
                lower = q1 - 1.5 * iqr
                upper = q3 + 1.5 * iqr
                cnt_sql = (
                    f"SELECT "
                    f"SUM(CASE WHEN {m_id} > %s THEN 1 ELSE 0 END) AS hi_cnt, "
                    f"SUM(CASE WHEN {m_id} < %s THEN 1 ELSE 0 END) AS lo_cnt "
                    f"FROM {table_ident} {where_sql}"
                ).strip()
                cnt_res = _run_sql(cnt_sql, [upper, lower, *where_params], max_rows=1)
                cr = cnt_res["rows"][0] if cnt_res["rows"] else {}
                hi_cnt = int(cr.get("hi_cnt") or 0)
                lo_cnt = int(cr.get("lo_cnt") or 0)
                tot_out = hi_cnt + lo_cnt
                if tot_out == 0:
                    continue
                parts = []
                if hi_cnt > 0:
                    parts.append(f"{hi_cnt} high (> {upper:,.2f}, max {float(qr['max_v']):,.2f})")
                if lo_cnt > 0:
                    parts.append(f"{lo_cnt} low (< {lower:,.2f}, min {float(qr['min_v']):,.2f})")
                outlier_candidates.append(
                    (
                        tot_out,
                        {
                            "title": f"{tot_out} Outlier(s) in {m_col}",
                            "detail": f"Full-table PostgreSQL IQR scan on '{m_col}': {'; '.join(parts)}.",
                            "severity": "warning",
                            "suggested_question": (
                                f"Show records where {m_col} > {int(upper)}"
                                if hi_cnt >= lo_cnt
                                else f"Show records where {m_col} < {int(lower)}"
                            ),
                        },
                    )
                )
            outlier_candidates.sort(key=lambda x: x[0], reverse=True)
            for _, ins in outlier_candidates[:2]:
                auto_insights.append(ins)

        low_fill_cols = [profiled_cols[idx]["name"] for idx, pct in enumerate(col_fill_pcts) if pct <= 90.0]
        if low_fill_cols:
            auto_insights.append(
                {
                    "title": "Missing Value Check",
                    "detail": f"Columns with >10% nulls in full table: {', '.join(low_fill_cols[:3])}.",
                    "severity": "warning",
                    "suggested_question": None,
                }
            )
        elif completeness_pct == 100.0 and total_rows > 0 and len(auto_insights) < 4:
            auto_insights.append(
                {
                    "title": "100% Complete Table Slice" if active_filter_label else "100% Complete Table",
                    "detail": f"All {total_rows:,} rows across {total_columns} columns have zero missing values.",
                    "severity": "positive",
                    "suggested_question": None,
                }
            )

        rec_pts = _normalize_points(record_series or [float(i["count"]) for i in breakdown_items], min_floor=16.0, limit=10)
        act_pts = _normalize_points(activity_series or record_series, min_floor=14.0, limit=10)
        col_pts = _normalize_points(col_fill_pcts, min_floor=20.0, limit=10)
        health_bars = [max(8, min(100, int(round(p)))) for p in col_fill_pcts[:12]]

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
            "kpi_sparklines": {
                "records": rec_pts,
                "columns": col_pts,
                "completeness": col_pts,
                "activity": act_pts or rec_pts,
            },
            "health_bars": health_bars,
            "active_filter": active_filter_label,
        }
    except Exception:
        return None


def build_source_overview(
    source,
    filter_col: str | None = None,
    filter_val: str | None = None,
    filter_mode: str = "eq",
) -> dict[str, Any]:
    """Compute real BI overview KPIs, sparklines, charts, cross-filtered breakdowns, and full anomaly insights."""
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

    # Attempt full-table safe read-only SQL overview for PostgreSQL sources first
    if source.source_type == "postgres":
        pg_overview = _build_postgres_sql_overview(
            source,
            cols_meta=cols_meta,
            type_counts=type_counts,
            filter_col=filter_col,
            filter_val=filter_val,
            filter_mode=filter_mode,
        )
        if pg_overview is not None:
            return pg_overview

    primary_chart = None
    chart_columns: list[str] = []
    chart_rows: list[dict[str, Any]] = []
    chart_caption = ""
    breakdown_title = "Category Distribution"
    breakdown_column: str | None = None
    breakdown_mode: str = "eq"
    breakdown_items: list[dict[str, Any]] = []
    auto_insights: list[dict[str, Any]] = []
    active_filter_label: str | None = None
    kpi_sparklines: dict[str, list[float]] = {}
    health_bars: list[int] = []

    df: pd.DataFrame | None = None
    using_pg_preview_fallback = False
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
        using_pg_preview_fallback = source.source_type == "postgres"

    if df is not None:
        # Apply cross-filter slice if requested
        if filter_col and filter_val is not None and filter_col in df.columns:
            needle = filter_val.strip()
            if filter_mode == "contains":
                mask = df[filter_col].fillna("").astype(str).str.contains(re.escape(needle), case=False, regex=True)
            else:
                mask = df[filter_col].fillna("").astype(str).str.strip().str.lower() == needle.lower()
            df = df[mask].copy()
            active_filter_label = f"{filter_col} = {needle}"

            # Live filtered KPIs from the slice
            total_rows = int(len(df))
            total_columns = int(len(df.columns))
            if total_rows > 0 and total_columns > 0:
                total_cells = total_rows * total_columns
                missing_cells = int(df.isna().sum().sum())
                completeness_pct = round(max(0.0, min(100.0, ((total_cells - missing_cells) / total_cells) * 100.0)), 1)
            else:
                completeness_pct = 0.0

        if not df.empty:
            numeric_cols = [
                c["name"]
                for c in cols_meta
                if c.get("inferred_type") in ("integer", "float") and c["name"] in df.columns
            ]
            date_cols = [
                c["name"]
                for c in cols_meta
                if c.get("inferred_type") == "datetime" and c["name"] in df.columns
            ]
            text_cols = [
                c["name"]
                for c in cols_meta
                if c.get("inferred_type") in ("string", "boolean") and c["name"] in df.columns
            ]

            record_series: list[float] = []
            activity_series: list[float] = []

            # 1. Primary BI Chart & Full Historical Trend Anomalies
            if date_cols and numeric_cols:
                d_col, m_col = date_cols[0], numeric_cols[0]
                work = df[[d_col, m_col]].copy()
                work[d_col] = pd.to_datetime(work[d_col], errors="coerce")
                work[m_col] = pd.to_numeric(work[m_col], errors="coerce")
                work = work.dropna()
                if not work.empty:
                    work["period"] = work[d_col].dt.to_period("M").astype(str)
                    grouped = (
                        work.groupby("period")[m_col]
                        .agg(val="sum", cnt="count")
                        .round(2)
                        .reset_index()
                        .sort_values("period")
                    )
                    if len(grouped) >= 2:
                        periods = grouped["period"].astype(str).tolist()
                        vals = [float(v) for v in grouped["val"].tolist()]
                        record_series = [float(v) for v in grouped["cnt"].tolist()]
                        activity_series = vals

                        tail_df = grouped.tail(24)[["period", "val"]].rename(columns={"val": m_col})
                        chart_columns = ["period", m_col]
                        chart_rows = dataframe_to_json_rows(tail_df)
                        primary_chart = build_chart_config(
                            f"Monthly {m_col}",
                            chart_columns,
                            chart_rows,
                            x_col="period",
                            y_cols=[m_col],
                            preferred_type="area",
                        )
                        chart_caption = f"Monthly trend of {m_col} from '{d_col}' ({len(periods)} periods scanned)."
                        auto_insights.extend(_scan_period_anomalies(periods, vals, m_col))

            if primary_chart is None and text_cols:
                cat_pool = [c for c in text_cols if c != filter_col] if active_filter_label and len(text_cols) > 1 else text_cols
                low_card = [c for c in cat_pool if 2 <= df[c].dropna().nunique() <= 25]
                addr_cols = [c for c in cat_pool if any(k in c.lower() for k in ("address", "location", "city", "area"))]
                if low_card:
                    c_col = low_card[0]
                    if numeric_cols:
                        m_col = numeric_cols[0]
                        work = df[[c_col, m_col]].dropna().copy()
                        work[m_col] = pd.to_numeric(work[m_col], errors="coerce")
                        grouped = (
                            work.groupby(c_col)[m_col]
                            .sum()
                            .round(2)
                            .reset_index(name=m_col)
                            .sort_values(m_col, ascending=False)
                            .head(10)
                        )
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
                        primary_chart = build_chart_config(
                            title, chart_columns, chart_rows, x_col=c_col, y_cols=[y_name], preferred_type="bar"
                        )
                        chart_caption = f"Top {len(chart_rows)} groups from '{c_col}'."
                        record_series = [float(r[y_name]) for r in chart_rows]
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
                            record_series = [float(r["record_count"]) for r in chart_rows]

            # 2. Horizontal Breakdown Bars (pivot to secondary category when sliced on primary)
            if text_cols:
                bd_pool = [c for c in text_cols if c != filter_col] if active_filter_label and len(text_cols) > 1 else text_cols
                low_card = [c for c in bd_pool if 2 <= df[c].dropna().nunique() <= 30]
                addr_cols = [c for c in bd_pool if any(k in c.lower() for k in ("address", "location", "city", "area"))]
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

            # 3. Pareto Concentration Auto-Insight
            pareto = _build_pareto_insight(breakdown_items, breakdown_title, breakdown_column, breakdown_mode, numeric_cols)
            if pareto:
                auto_insights.append(pareto)

            # 4. Two-Sided IQR Outlier Detection Across All Numeric Columns
            auto_insights.extend(_scan_numeric_iqr_outliers(df, numeric_cols))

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
            elif using_pg_preview_fallback and len(auto_insights) < 4:
                auto_insights.append(
                    {
                        "title": "Preview-Sample Insights",
                        "detail": "Live PostgreSQL host was unreachable; showing insights over cached preview rows.",
                        "severity": "info",
                        "suggested_question": None,
                    }
                )
            elif completeness_pct == 100.0 and len(auto_insights) < 4:
                auto_insights.append(
                    {
                        "title": "100% Complete Slice" if active_filter_label else "100% Complete Dataset",
                        "detail": f"All {total_rows:,} rows across {total_columns} columns have zero missing values.",
                        "severity": "positive",
                        "suggested_question": None,
                    }
                )

            kpi_sparklines, health_bars = _compute_real_sparklines(
                df,
                cols_meta=cols_meta,
                numeric_cols=numeric_cols,
                record_series=record_series,
                activity_series=activity_series,
                breakdown_items=breakdown_items,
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
        "kpi_sparklines": kpi_sparklines,
        "health_bars": health_bars,
        "active_filter": active_filter_label,
    }
