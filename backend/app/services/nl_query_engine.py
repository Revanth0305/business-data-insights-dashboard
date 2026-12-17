import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from app.services.chart_builder import build_chart_config
from app.services.file_ingestion import dataframe_to_json_rows, load_dataframe_from_file
from app.services.postgres_connector import PostgresConnectionError, execute_readonly_sql
from app.services.sql_validator import SQLValidationError, validate_select_sql


_WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "twenty-five": 25,
    "fifty": 50,
}


@dataclass
class QueryOutcome:
    status: str  # answered | clarification_needed | insufficient_data | error
    clarification_prompt: str | None = None
    summary: str | None = None
    generated_sql: str | None = None
    query_explanation: str | None = None
    columns: list[str] | None = None
    rows: list[dict[str, Any]] | None = None
    row_count: int = 0
    truncated: bool = False
    chart_config: dict[str, Any] | None = None
    execution_ms: int = 0
    error_message: str | None = None


def _norm_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _plural_variants(token: str) -> set[str]:
    variants = {token}
    if token.endswith("s") and len(token) > 3:
        variants.add(token[:-1])
    else:
        variants.add(f"{token}s")
    if token.endswith("ies") and len(token) > 4:
        variants.add(token[:-3] + "y")
    return variants


def _match_column_mentions(question: str, columns_meta: list[dict[str, Any]]) -> list[dict[str, Any]]:
    q_lower = question.lower()
    q_tokens = set(_norm_tokens(question))
    matches: list[tuple[int, dict[str, Any]]] = []

    for col in columns_meta:
        name = col["name"]
        name_lower = name.lower()
        name_tokens = _norm_tokens(name)
        score = 0
        if re.search(rf"\b{re.escape(name_lower)}\b", q_lower):
            score += 10
        elif name_lower.replace("_", " ") in q_lower:
            score += 9
        else:
            for nt in name_tokens:
                if any(v in q_tokens for v in _plural_variants(nt)):
                    score += 3
        if score > 0:
            matches.append((score, col))

    matches.sort(key=lambda item: (-item[0], item[1]["name"]))
    return [m[1] for m in matches]


def _extract_limit(question: str, default: int = 10) -> int:
    q_lower = question.lower()
    digit_match = re.search(r"\b(?:top|bottom|first|last|limit)\s+(\d+)\b", q_lower)
    if digit_match:
        return max(1, min(100, int(digit_match.group(1))))
    for word, num in _WORD_NUMBERS.items():
        if re.search(rf"\b(?:top|bottom|first|last)\s+{re.escape(word)}\b", q_lower):
            return num
    return default


def _detect_agg_op(question: str) -> str:
    q_lower = question.lower()
    if any(k in q_lower for k in ("average", "avg", "mean")):
        return "avg"
    if any(k in q_lower for k in ("maximum", "max", "highest", "largest value")):
        return "max"
    if any(k in q_lower for k in ("minimum", "min", "lowest value")):
        return "min"
    if any(k in q_lower for k in ("count", "how many", "number of")):
        return "count"
    return "sum"


def _detect_time_grain(question: str) -> str | None:
    q_lower = question.lower()
    if any(k in q_lower for k in ("monthly", "by month", "per month", "each month", "month over month")):
        return "month"
    if any(k in q_lower for k in ("weekly", "by week", "per week", "each week")):
        return "week"
    if any(k in q_lower for k in ("daily", "by day", "per day", "each day")):
        return "day"
    if any(k in q_lower for k in ("yearly", "annual", "by year", "per year", "each year")):
        return "year"
    if any(k in q_lower for k in ("over time", "trend")):
        return "month"
    return None


def _detect_past_window_days(question: str) -> int | None:
    q_lower = question.lower()
    if "past year" in q_lower or "last year" in q_lower or "last 12 months" in q_lower:
        return 365
    m = re.search(r"(?:past|last)\s+(\d+)\s+(day|days|month|months|year|years)", q_lower)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        if unit.startswith("day"):
            return n
        if unit.startswith("month"):
            return n * 30
        if unit.startswith("year"):
            return n * 365
    return None


def _is_growth_question(question: str) -> bool:
    q_lower = question.lower()
    return any(k in q_lower for k in ("largest increase", "biggest increase", "fastest growth", "most growth", "highest growth", "largest growth", "largest drop", "biggest decrease"))


def _is_ranking_question(question: str) -> bool:
    q_lower = question.lower()
    return bool(re.search(r"\b(top|bottom|highest|lowest|best|worst)\b", q_lower))


def _format_num(val: Any) -> str:
    if isinstance(val, int):
        return f"{val:,}"
    if isinstance(val, float):
        return f"{val:,.2f}"
    return str(val)


def _select_metric_and_dimension(
    question: str,
    columns_meta: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """
    Identify metric (numeric), dimension (string/categorical), and date columns from question + schema.
    Returns (metric_col, dim_col, date_col, clarification_reason).
    """
    matched = _match_column_mentions(question, columns_meta)
    numeric_cols = [c for c in columns_meta if c["inferred_type"] in ("integer", "float")]
    date_cols = [c for c in columns_meta if c["inferred_type"] == "datetime"]
    dim_cols = [c for c in columns_meta if c["inferred_type"] in ("string", "boolean")]

    matched_numeric = [c for c in matched if c["inferred_type"] in ("integer", "float")]
    matched_date = [c for c in matched if c["inferred_type"] == "datetime"]
    matched_dim = [c for c in matched if c["inferred_type"] in ("string", "boolean")]

    metric = matched_numeric[0] if matched_numeric else None
    dim = matched_dim[0] if matched_dim else None
    date_col = matched_date[0] if matched_date else (date_cols[0] if len(date_cols) == 1 else None)

    q_lower = question.lower()

    # Handle synonyms like "sales" -> revenue/amount/sales, "products" -> product/item
    if metric is None and numeric_cols:
        synonym_groups = [
            ("revenue", "sales", "amount", "total", "price", "income", "value"),
            ("profit", "margin", "earnings"),
            ("quantity", "qty", "units", "volume", "count"),
        ]
        for group in synonym_groups:
            if any(word in q_lower for word in group):
                for nc in numeric_cols:
                    if any(word in nc["name"].lower() for word in group):
                        metric = nc
                        break
            if metric:
                break

    if metric is None and len(numeric_cols) == 1:
        metric = numeric_cols[0]

    if dim is None and len(dim_cols) == 1:
        dim = dim_cols[0]

    # Check ambiguity: e.g., user asked "top 10" or "largest increase" with multiple candidate columns
    if _detect_time_grain(question) and len(date_cols) > 1 and not matched_date:
        names = ", ".join(c["name"] for c in date_cols)
        return None, None, None, f"Multiple date columns are available ({names}). Please mention which date column to use."

    return metric, dim, date_col, None


def _check_unanswerable_topic(question: str, columns_meta: list[dict[str, Any]]) -> str | None:
    """Detect common business concepts absent from the dataset so we never hallucinate."""
    q_tokens = set(_norm_tokens(question))
    col_names_text = " ".join(c["name"].lower() for c in columns_meta)
    domain_concepts = {
        "churn": ("churn", "retained", "retention", "cancel", "cancelled"),
        "profit": ("profit", "margin", "cost", "cogs"),
        "discount": ("discount", "coupon", "promo"),
        "customer": ("customer", "client", "user", "account", "buyer"),
        "region": ("region", "country", "state", "city", "territory", "market"),
        "product": ("product", "item", "sku", "category", "merchandise"),
    }
    for concept, keywords in domain_concepts.items():
        if concept in q_tokens and not any(k in col_names_text for k in keywords):
            available = ", ".join(c["name"] for c in columns_meta)
            return (
                f"This dataset does not contain a '{concept}' column or equivalent field. "
                f"Available columns are: {available}."
            )
    return None


def _quote_pg_table(full_name: str) -> str:
    if "." in full_name:
        schema, table = full_name.split(".", 1)
        return f'"{schema}"."{table}"'
    return f'"{full_name}"'


def _quote_pg_col(col: str) -> str:
    escaped = col.replace('"', '""')
    return f'"{escaped}"'


def _run_dataframe_query(
    question: str,
    df: pd.DataFrame,
    columns_meta: list[dict[str, Any]],
    max_rows: int,
) -> QueryOutcome:
    started = time.perf_counter()
    missing_reason = _check_unanswerable_topic(question, columns_meta)
    if missing_reason:
        return QueryOutcome(status="insufficient_data", summary=missing_reason)

    metric, dim, date_col, clarification = _select_metric_and_dimension(question, columns_meta)
    if clarification:
        return QueryOutcome(status="clarification_needed", clarification_prompt=clarification)

    q_lower = question.lower()
    agg_op = _detect_agg_op(question)
    time_grain = _detect_time_grain(question)
    past_days = _detect_past_window_days(question)
    numeric_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("integer", "float")]
    dim_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("string", "boolean")]

    # 1. Growth / largest increase by category over time
    if _is_growth_question(question):
        if not date_col or not dim or not metric:
            if not dim and len(dim_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which category column should growth be compared across? Available categories: {', '.join(dim_cols)}.",
                )
            if not metric and len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which numeric metric should increase be measured on? Available metrics: {', '.join(numeric_cols)}.",
                )
            return QueryOutcome(
                status="insufficient_data",
                summary="Measuring an increase over time requires a date column, a category column, and a numeric metric.",
            )

        d_name, c_name, m_name = date_col["name"], dim["name"], metric["name"]
        work = df[[d_name, c_name, m_name]].dropna().copy()
        work["_period"] = pd.to_datetime(work[d_name]).dt.to_period("M").astype(str)
        periods = sorted(work["_period"].unique())
        if len(periods) < 2:
            return QueryOutcome(
                status="insufficient_data",
                summary=f"At least two time periods in '{d_name}' are required to measure increase; found only {len(periods)}.",
            )
        prev_period, latest_period = periods[-2], periods[-1]
        grouped = work[work["_period"].isin([prev_period, latest_period])].groupby([c_name, "_period"])[m_name].sum().unstack(fill_value=0)
        if prev_period not in grouped.columns:
            grouped[prev_period] = 0
        if latest_period not in grouped.columns:
            grouped[latest_period] = 0
        grouped["increase"] = grouped[latest_period] - grouped[prev_period]
        descending = "drop" not in q_lower and "decrease" not in q_lower
        res = grouped.reset_index().rename(columns={prev_period: f"period_{prev_period}", latest_period: f"period_{latest_period}"})
        res = res.sort_values("increase", ascending=not descending).head(max_rows)
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        top_row = rows[0] if rows else None
        summary = (
            f"Comparing {latest_period} vs {prev_period} for {m_name} by {c_name}: "
            f"'{top_row[c_name]}' had the {'largest increase' if descending else 'largest decrease'} of {_format_num(top_row['increase'])}."
            if top_row
            else "No comparable periods found."
        )
        chart = build_chart_config(question, cols, rows, x_col=c_name, y_cols=["increase"], preferred_type="bar")
        return QueryOutcome(
            status="answered",
            summary=summary,
            generated_sql=f"-- Pandas Analysis Plan\nGROUP BY {c_name}, MONTH({d_name})\nCOMPARE {latest_period} - {prev_period} ON SUM({m_name})\nORDER BY increase {'DESC' if descending else 'ASC'}",
            query_explanation=f"Grouped '{m_name}' by '{c_name}' and compared the two latest months ({prev_period} vs {latest_period}).",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            chart_config=chart,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    # 2. Time series trend
    if time_grain:
        if not date_col:
            return QueryOutcome(
                status="insufficient_data",
                summary="This dataset has no recognized date/timestamp column for time-series analysis.",
            )
        if agg_op != "count" and not metric:
            if len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which metric should be plotted over time? Available numeric columns: {', '.join(numeric_cols)}.",
                )
            agg_op = "count"

        d_name = date_col["name"]
        work = df.copy()
        work[d_name] = pd.to_datetime(work[d_name], errors="coerce")
        work = work.dropna(subset=[d_name])
        if work.empty:
            return QueryOutcome(status="insufficient_data", summary=f"Column '{d_name}' contains no valid dates.")

        filter_note = ""
        if past_days is not None:
            max_dt = work[d_name].max()
            cutoff = max_dt - pd.Timedelta(days=past_days)
            work = work[work[d_name] >= cutoff]
            filter_note = f" Filtered to {cutoff.date().isoformat()} through {max_dt.date().isoformat()}."

        freq_map = {"day": "D", "week": "W", "month": "M", "year": "Y"}
        work["period"] = work[d_name].dt.to_period(freq_map[time_grain]).astype(str)

        if agg_op == "count" or metric is None:
            res = work.groupby("period").size().reset_index(name="record_count").sort_values("period")
            y_col = "record_count"
            plan_agg = "COUNT(*)"
        else:
            m_name = metric["name"]
            fn_map = {"sum": "sum", "avg": "mean", "min": "min", "max": "max"}
            y_col = f"{agg_op}_{m_name}"
            res = work.groupby("period")[m_name].agg(fn_map[agg_op]).reset_index(name=y_col).sort_values("period")
            plan_agg = f"{agg_op.upper()}({m_name})"

        truncated = len(res) > max_rows
        res = res.head(max_rows)
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        total_msg = ""
        if rows:
            total_val = sum(r[y_col] for r in rows if isinstance(r.get(y_col), (int, float)))
            peak = max(rows, key=lambda r: r.get(y_col) or 0)
            total_msg = f"Across {len(rows)} {time_grain}(s), {y_col} totaled {_format_num(total_val)} with a peak in {peak['period']} ({_format_num(peak[y_col])})."
        chart = build_chart_config(question, cols, rows, x_col="period", y_cols=[y_col], preferred_type="line")
        return QueryOutcome(
            status="answered",
            summary=f"{total_msg}{filter_note}".strip(),
            generated_sql=f"-- Pandas Analysis Plan\nSELECT DATE_TRUNC('{time_grain}', {d_name}) AS period, {plan_agg} AS {y_col}\nGROUP BY period ORDER BY period ASC",
            query_explanation=f"Aggregated {plan_agg} grouped by {time_grain} using '{d_name}'.{filter_note}",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            chart_config=chart,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    # 3. Top/Bottom N or categorical breakdown
    is_rank = _is_ranking_question(question)
    has_by = bool(re.search(r"\bby\b|\bper\b|\beach\b", q_lower))
    if is_rank or (has_by and dim is not None):
        if dim is None:
            if len(dim_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which category column would you like to group by? Available: {', '.join(dim_cols)}.",
                )
            return QueryOutcome(
                status="insufficient_data",
                summary="No categorical text column was found to group or rank by.",
            )
        if agg_op != "count" and metric is None:
            if len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which numeric column should results be ranked or aggregated by? Available: {', '.join(numeric_cols)}.",
                )
            agg_op = "count"

        c_name = dim["name"]
        limit_n = _extract_limit(question, default=10 if is_rank else min(25, max_rows))
        ascending = any(w in q_lower for w in ("bottom", "lowest", "worst"))

        if agg_op == "count" or metric is None:
            y_col = "record_count"
            res = df.groupby(c_name, dropna=False).size().reset_index(name=y_col)
            plan_agg = "COUNT(*)"
        else:
            m_name = metric["name"]
            fn_map = {"sum": "sum", "avg": "mean", "min": "min", "max": "max"}
            y_col = f"{agg_op}_{m_name}"
            res = df.groupby(c_name, dropna=False)[m_name].agg(fn_map[agg_op]).reset_index(name=y_col)
            plan_agg = f"{agg_op.upper()}({m_name})"

        res[c_name] = res[c_name].fillna("(Missing)")
        res = res.sort_values(y_col, ascending=ascending).head(min(limit_n, max_rows))
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        leader = rows[0] if rows else None
        summary = (
            f"Showing {len(rows)} {c_name} group(s) ordered by {y_col} ({'ascending' if ascending else 'descending'}). "
            f"Top entry: {leader[c_name]} ({_format_num(leader[y_col])})."
            if leader
            else "No matching records found."
        )
        chart = build_chart_config(question, cols, rows, x_col=c_name, y_cols=[y_col], preferred_type="bar")
        return QueryOutcome(
            status="answered",
            summary=summary,
            generated_sql=f"-- Pandas Analysis Plan\nSELECT {c_name}, {plan_agg} AS {y_col}\nGROUP BY {c_name} ORDER BY {y_col} {'ASC' if ascending else 'DESC'} LIMIT {limit_n}",
            query_explanation=f"Grouped records by '{c_name}', computed {plan_agg}, and returned the {'lowest' if ascending else 'top'} {len(rows)}.",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            chart_config=chart,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    # 4. Overall metric summary / count / total
    if any(k in q_lower for k in ("total", "sum", "average", "avg", "mean", "how many", "count", "min", "max", "summary", "overview")):
        if agg_op == "count" or (metric is None and not numeric_cols):
            row = {"total_rows": int(len(df))}
            return QueryOutcome(
                status="answered",
                summary=f"The dataset contains {len(df):,} rows and {len(df.columns)} columns.",
                generated_sql="-- Pandas Analysis Plan\nSELECT COUNT(*) AS total_rows",
                query_explanation="Counted total non-empty rows in the uploaded dataset.",
                columns=["total_rows"],
                rows=[row],
                row_count=1,
                chart_config=None,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )
        if metric is None and len(numeric_cols) > 1:
            summary_rows = []
            for col in numeric_cols[:8]:
                s = pd.to_numeric(df[col], errors="coerce").dropna()
                summary_rows.append(
                    {
                        "metric": col,
                        "sum": round(float(s.sum()), 2) if not s.empty else 0.0,
                        "average": round(float(s.mean()), 2) if not s.empty else 0.0,
                        "min": round(float(s.min()), 2) if not s.empty else 0.0,
                        "max": round(float(s.max()), 2) if not s.empty else 0.0,
                    }
                )
            return QueryOutcome(
                status="answered",
                summary=f"Computed aggregate statistics across {len(summary_rows)} numeric columns ({len(df):,} total rows).",
                generated_sql="-- Pandas Analysis Plan\nCOMPUTE SUM, AVG, MIN, MAX FOR NUMERIC COLUMNS",
                query_explanation="Summarized all numeric columns because no single metric was named.",
                columns=["metric", "sum", "average", "min", "max"],
                rows=summary_rows,
                row_count=len(summary_rows),
                chart_config=None,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )
        if metric is not None:
            m_name = metric["name"]
            s = pd.to_numeric(df[m_name], errors="coerce").dropna()
            val_map = {
                "sum": float(s.sum()) if not s.empty else 0.0,
                "avg": float(s.mean()) if not s.empty else 0.0,
                "min": float(s.min()) if not s.empty else 0.0,
                "max": float(s.max()) if not s.empty else 0.0,
            }
            col_out = f"{agg_op}_{m_name}"
            val = round(val_map[agg_op], 4)
            return QueryOutcome(
                status="answered",
                summary=f"The {agg_op} of {m_name} across {len(s):,} non-missing values is {_format_num(val)}.",
                generated_sql=f"-- Pandas Analysis Plan\nSELECT {agg_op.upper()}({m_name}) AS {col_out}",
                query_explanation=f"Computed {agg_op.upper()} on '{m_name}'.",
                columns=[col_out],
                rows=[{col_out: val}],
                row_count=1,
                chart_config=None,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )

    # 5. Unrecognized / ambiguous question fallback -> ask for clarification with schema hints
    col_names = ", ".join(c["name"] for c in columns_meta[:10])
    return QueryOutcome(
        status="clarification_needed",
        clarification_prompt=(
            f"I need a bit more detail to answer that accurately. Available columns are: {col_names}. "
            "Try asking something like 'Show the top 10 <category> by <metric>' or 'What is monthly <metric> over time?'."
        ),
    )


def _run_postgres_query(
    question: str,
    table_name: str,
    columns_meta: list[dict[str, Any]],
    pg_conn_params: dict[str, Any],
    allowed_tables: list[str],
    allowed_schemas: list[str],
    max_rows: int,
    query_timeout_ms: int,
) -> QueryOutcome:
    missing_reason = _check_unanswerable_topic(question, columns_meta)
    if missing_reason:
        return QueryOutcome(status="insufficient_data", summary=missing_reason)

    metric, dim, date_col, clarification = _select_metric_and_dimension(question, columns_meta)
    if clarification:
        return QueryOutcome(status="clarification_needed", clarification_prompt=clarification)

    q_lower = question.lower()
    agg_op = _detect_agg_op(question)
    time_grain = _detect_time_grain(question)
    past_days = _detect_past_window_days(question)
    numeric_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("integer", "float")]
    dim_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("string", "boolean")]

    table_ident = _quote_pg_table(table_name)
    generated_sql: str | None = None
    explanation: str = ""
    preferred_chart: str | None = None
    x_col: str | None = None
    y_cols: list[str] | None = None

    if _is_growth_question(question):
        if not date_col or not dim or not metric:
            if not dim and len(dim_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which category column should growth be compared across? Available: {', '.join(dim_cols)}.",
                )
            if not metric and len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which metric should increase be measured on? Available: {', '.join(numeric_cols)}.",
                )
            return QueryOutcome(
                status="insufficient_data",
                summary="Measuring an increase over time requires a date column, a category column, and a numeric metric.",
            )
        d_q = _quote_pg_col(date_col["name"])
        c_q = _quote_pg_col(dim["name"])
        m_q = _quote_pg_col(metric["name"])
        order_dir = "ASC" if ("drop" in q_lower or "decrease" in q_lower) else "DESC"
        generated_sql = (
            f"WITH monthly AS (\n"
            f"  SELECT {c_q} AS category, DATE_TRUNC('month', {d_q})::date AS month_period, SUM({m_q}) AS metric_total\n"
            f"  FROM {table_ident}\n"
            f"  WHERE {d_q} IS NOT NULL AND {c_q} IS NOT NULL\n"
            f"  GROUP BY 1, 2\n"
            f"), latest_periods AS (\n"
            f"  SELECT DISTINCT month_period FROM monthly ORDER BY month_period DESC LIMIT 2\n"
            f"), pivoted AS (\n"
            f"  SELECT category,\n"
            f"    SUM(CASE WHEN month_period = (SELECT MIN(month_period) FROM latest_periods) THEN metric_total ELSE 0 END) AS previous_period,\n"
            f"    SUM(CASE WHEN month_period = (SELECT MAX(month_period) FROM latest_periods) THEN metric_total ELSE 0 END) AS latest_period\n"
            f"  FROM monthly GROUP BY category\n"
            f")\n"
            f"SELECT category, previous_period, latest_period, (latest_period - previous_period) AS increase\n"
            f"FROM pivoted ORDER BY increase {order_dir} LIMIT 50"
        )
        explanation = f"Compared the two most recent months of '{metric['name']}' across '{dim['name']}'."
        preferred_chart = "bar"
        x_col = "category"
        y_cols = ["increase"]

    elif time_grain:
        if not date_col:
            return QueryOutcome(
                status="insufficient_data",
                summary=f"Table '{table_name}' has no date/timestamp column for time-series analysis.",
            )
        if agg_op != "count" and not metric:
            if len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which metric should be plotted over time? Available: {', '.join(numeric_cols)}.",
                )
            agg_op = "count"

        d_q = _quote_pg_col(date_col["name"])
        where_clause = f"WHERE {d_q} IS NOT NULL"
        if past_days is not None:
            where_clause += f" AND {d_q} >= (SELECT MAX({d_q}) - INTERVAL '{int(past_days)} days' FROM {table_ident})"

        if agg_op == "count" or metric is None:
            y_alias = "record_count"
            agg_expr = "COUNT(*)"
        else:
            m_q = _quote_pg_col(metric["name"])
            sql_fn = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}[agg_op]
            y_alias = f"{agg_op}_{metric['name']}"
            agg_expr = f"ROUND({sql_fn}({m_q})::numeric, 2)"

        generated_sql = (
            f"SELECT TO_CHAR(DATE_TRUNC('{time_grain}', {d_q}), 'YYYY-MM-DD') AS period, {agg_expr} AS {_quote_pg_col(y_alias)}\n"
            f"FROM {table_ident}\n"
            f"{where_clause}\n"
            f"GROUP BY DATE_TRUNC('{time_grain}', {d_q})\n"
            f"ORDER BY DATE_TRUNC('{time_grain}', {d_q}) ASC\n"
            f"LIMIT {min(500, max_rows)}"
        )
        explanation = f"Aggregated {agg_expr} grouped by {time_grain} using '{date_col['name']}'."
        preferred_chart = "line"
        x_col = "period"
        y_cols = [y_alias]

    elif _is_ranking_question(question) or (re.search(r"\bby\b|\bper\b|\beach\b", q_lower) and dim is not None):
        if dim is None:
            if len(dim_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which column should results be grouped by? Available: {', '.join(dim_cols)}.",
                )
            return QueryOutcome(status="insufficient_data", summary="No categorical column found to group by.")
        if agg_op != "count" and metric is None:
            if len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which numeric metric should results be ranked by? Available: {', '.join(numeric_cols)}.",
                )
            agg_op = "count"

        c_q = _quote_pg_col(dim["name"])
        limit_n = _extract_limit(question, default=10 if _is_ranking_question(question) else min(25, max_rows))
        order_dir = "ASC" if any(w in q_lower for w in ("bottom", "lowest", "worst")) else "DESC"

        if agg_op == "count" or metric is None:
            y_alias = "record_count"
            agg_expr = "COUNT(*)"
        else:
            m_q = _quote_pg_col(metric["name"])
            sql_fn = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}[agg_op]
            y_alias = f"{agg_op}_{metric['name']}"
            agg_expr = f"ROUND({sql_fn}({m_q})::numeric, 2)"

        generated_sql = (
            f"SELECT COALESCE({c_q}::text, '(Missing)') AS {_quote_pg_col(dim['name'])}, {agg_expr} AS {_quote_pg_col(y_alias)}\n"
            f"FROM {table_ident}\n"
            f"GROUP BY 1\n"
            f"ORDER BY 2 {order_dir}\n"
            f"LIMIT {min(limit_n, max_rows)}"
        )
        explanation = f"Grouped '{table_name}' by '{dim['name']}', calculated {agg_expr}, and returned {limit_n} row(s)."
        preferred_chart = "bar"
        x_col = dim["name"]
        y_cols = [y_alias]

    elif any(k in q_lower for k in ("total", "sum", "average", "avg", "mean", "how many", "count", "min", "max", "summary", "overview")):
        if agg_op == "count" or metric is None:
            generated_sql = f"SELECT COUNT(*) AS total_rows FROM {table_ident}"
            explanation = f"Counted rows in '{table_name}'."
        else:
            m_q = _quote_pg_col(metric["name"])
            sql_fn = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}[agg_op]
            y_alias = f"{agg_op}_{metric['name']}"
            generated_sql = f"SELECT ROUND({sql_fn}({m_q})::numeric, 2) AS {_quote_pg_col(y_alias)} FROM {table_ident}"
            explanation = f"Calculated {sql_fn} of '{metric['name']}' in '{table_name}'."
    else:
        col_names = ", ".join(c["name"] for c in columns_meta[:10])
        return QueryOutcome(
            status="clarification_needed",
            clarification_prompt=(
                f"I need more specificity to write a safe SQL query for '{table_name}'. "
                f"Available columns: {col_names}. Try 'Show top 10 <category> by <metric>' or 'What were monthly <metric>?'."
            ),
        )

    try:
        validated = validate_select_sql(generated_sql, allowed_tables=allowed_tables, allowed_schemas=allowed_schemas)
        exec_res = execute_readonly_sql(
            host=pg_conn_params["host"],
            port=pg_conn_params["port"],
            database=pg_conn_params["database"],
            username=pg_conn_params["username"],
            password=pg_conn_params["password"],
            sslmode=pg_conn_params.get("sslmode", "prefer"),
            validated_sql=validated,
            max_rows=max_rows,
            query_timeout_ms=query_timeout_ms,
        )
    except SQLValidationError as exc:
        return QueryOutcome(status="error", generated_sql=generated_sql, error_message=str(exc))
    except PostgresConnectionError as exc:
        return QueryOutcome(status="error", generated_sql=generated_sql, error_message=str(exc))

    rows = exec_res["rows"]
    cols = exec_res["columns"]
    # Convert numeric strings from Postgres ROUND(::numeric) into floats for charting
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, str):
                try:
                    if re.fullmatch(r"-?\d+(\.\d+)?", v):
                        r[k] = float(v) if "." in v else int(v)
                except ValueError:
                    pass

    chart = build_chart_config(question, cols, rows, x_col=x_col, y_cols=y_cols, preferred_type=preferred_chart)
    if not rows:
        summary = "The query ran safely and returned 0 matching rows."
    elif len(rows) == 1 and len(cols) == 1:
        summary = f"Result for {cols[0]}: {_format_num(rows[0][cols[0]])}."
    else:
        summary = f"Returned {len(rows)} row(s) from '{table_name}' in {exec_res['execution_ms']} ms."

    return QueryOutcome(
        status="answered",
        summary=summary,
        generated_sql=validated,
        query_explanation=explanation,
        columns=cols,
        rows=rows,
        row_count=exec_res["row_count"],
        truncated=exec_res["truncated"],
        chart_config=chart,
        execution_ms=exec_res["execution_ms"],
    )


def answer_question_for_source(
    source,
    question: str,
    target_table: str | None,
    decrypted_pg_password: str | None,
    max_rows: int,
    query_timeout_ms: int,
) -> QueryOutcome:
    """Route a natural-language question to either a file dataset or a validated PostgreSQL table."""
    if source.status != "ready":
        return QueryOutcome(
            status="error",
            error_message=f"Data source '{source.name}' is currently '{source.status}' and not ready for queries.",
        )

    if source.source_type in ("csv", "excel", "json"):
        if not source.file_path:
            return QueryOutcome(status="error", error_message="Source file path is missing.")
        df, _, _ = load_dataframe_from_file(Path(source.file_path), source.source_type)
        return _run_dataframe_query(question, df, source.columns_metadata or [], max_rows)

    if source.source_type == "postgres":
        chosen_table = target_table or source.selected_table
        if not chosen_table:
            return QueryOutcome(
                status="clarification_needed",
                clarification_prompt="Please select an allowed PostgreSQL table before asking a question.",
            )
        allowed_tables = source.pg_allowed_tables or []
        if chosen_table not in allowed_tables:
            return QueryOutcome(
                status="error",
                error_message=f"Table '{chosen_table}' is not enabled in this source's allowed tables.",
            )
        return _run_postgres_query(
            question=question,
            table_name=chosen_table,
            columns_meta=source.columns_metadata or [],
            pg_conn_params={
                "host": source.pg_host,
                "port": source.pg_port,
                "database": source.pg_database,
                "username": source.pg_username,
                "password": decrypted_pg_password or "",
                "sslmode": source.pg_sslmode or "prefer",
            },
            allowed_tables=allowed_tables,
            allowed_schemas=source.pg_allowed_schemas or [],
            max_rows=max_rows,
            query_timeout_ms=query_timeout_ms,
        )

    return QueryOutcome(status="error", error_message=f"Unsupported source type '{source.source_type}'.")
