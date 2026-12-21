import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from app.services.ai_assistant import generate_file_query_plan_with_llm, generate_postgres_sql_with_llm
from app.services.chart_builder import build_chart_config
from app.services.file_ingestion import dataframe_to_json_rows, load_dataframe_from_file
from app.services.postgres_connector import (
    PostgresConnectionError,
    execute_readonly_sql,
    inspect_postgres_table_columns,
)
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
class FilterCondition:
    column: str
    op: str  # eq | neq | gt | gte | lt | lte | between | year | gte_date | lte_date
    value: Any
    value2: Any = None
    label: str = ""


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
    applied_filters: list[str] = field(default_factory=list)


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
                if len(nt) >= 3 and any(v in q_tokens for v in _plural_variants(nt)):
                    score += 3
        if score > 0:
            matches.append((score, col))

    matches.sort(key=lambda item: (-item[0], item[1]["name"]))
    return [m[1] for m in matches]


def _exact_column_mentions(question: str, columns_meta: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Match only columns explicitly named in the question (avoids 'leads' colliding with 'lead_id')."""
    q_lower = question.lower()
    matched: list[dict[str, Any]] = []
    for col in columns_meta:
        name_lower = col["name"].lower()
        variants = _plural_variants(name_lower)
        if any(re.search(rf"\b{re.escape(v)}\b", q_lower) for v in variants) or (
            "_" in name_lower and name_lower.replace("_", " ") in q_lower
        ):
            matched.append(col)
    return matched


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
    if "median" in q_lower:
        return "median"
    if any(k in q_lower for k in ("maximum", "max", "highest value", "largest value")):
        return "max"
    if any(k in q_lower for k in ("minimum", "min", "lowest value", "smallest value")):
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
    return any(
        k in q_lower
        for k in (
            "largest increase",
            "biggest increase",
            "fastest growth",
            "most growth",
            "highest growth",
            "largest growth",
            "largest drop",
            "biggest decrease",
        )
    )


def _is_ranking_question(question: str) -> bool:
    q_lower = question.lower()
    return bool(re.search(r"\b(top|bottom|highest|lowest|best|worst|most|least)\b", q_lower))


def _is_share_question(question: str) -> bool:
    q_lower = question.lower()
    return any(k in q_lower for k in ("share", "percentage", "percent", "% of", "proportion", "split by"))


def _is_record_list_question(question: str) -> bool:
    q_lower = question.lower()
    return bool(
        re.search(
            r"\b(?:list|show|display|find|get|locate|search|pull|extract|fetch|filter|give|return)\b",
            q_lower,
        )
        and re.search(
            r"\b(?:all|rows|records|entries|items|orders|transactions|details|leads|contacts|companies|accounts|clients|customers|vendors|people|matches|ones|from|where|containing|with|in)\b",
            q_lower,
        )
    )


_SEARCH_STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "to", "in", "for", "from", "on", "at", "by", "with", "as",
    "is", "are", "was", "were", "be", "been", "this", "that", "these", "those", "all", "any", "every",
    "each", "which", "who", "what", "where", "when", "how", "many", "much", "show", "list", "find",
    "get", "locate", "search", "pull", "extract", "fetch", "filter", "display", "give", "return",
    "read", "reading", "check", "checking", "scan", "scanning", "look", "looking", "column", "columns",
    "field", "fields", "row", "rows", "record", "records", "entry", "entries", "data", "dataset",
    "table", "file", "lead", "leads", "contact", "contacts", "company", "companies", "customer",
    "customers", "client", "clients", "item", "items", "order", "orders", "detail", "details",
    "located", "situated", "based", "living", "staying", "present", "available", "matching", "match",
    "contains", "contain", "containing", "includes", "include", "including", "having", "has", "have",
    "per", "complete", "entire", "full", "only", "just", "please", "can", "you", "need", "want",
    "out", "up", "into", "over", "under", "above", "below", "between", "past", "last", "top", "bottom",
    "total", "sum", "average", "avg", "mean", "count", "share", "percent", "percentage", "monthly",
    "weekly", "daily", "yearly", "increase", "growth", "revenue", "sales", "amount", "price", "units",
    "differentiate", "according", "their", "location", "locations", "city", "cities", "place", "places",
    "compare", "versus", "vs", "there", "example", "like", "such", "say", "know", "breakdown", "group",
}


def _extract_multi_search_terms(question: str, col_names_lower: set[str]) -> list[str]:
    """
    Extract multiple named terms/locations when user asks to compare or count several places,
    e.g., 'how many leads in Bangalore, Mysore, Dharwad, Uttar Kannada and Davangere'.
    """
    found: list[str] = []
    seen: set[str] = set()

    def _add_term(raw: str) -> None:
        cleaned = _clean_search_term(raw)
        # Strip leading prepositions/articles/connectors
        cleaned = re.sub(
            r"^(?:in|from|at|for|of|between|are|is|like|such as|e\.?g\.?|the|and|or)\s+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        cleaned = re.sub(
            r"^(?:in|from|at|for|the)\s+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        low = cleaned.lower()
        if len(cleaned) < 2 or low in seen or low in _SEARCH_STOPWORDS or low in col_names_lower:
            return
        if len(cleaned.split()) > 3:
            return
        if re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
            return
        seen.add(low)
        found.append(cleaned)

    # Split segments by commas / 'and' / 'vs' / '/' when listing multiple locations
    # Look at fragments with at least one comma or ' and ' between short capitalized/place tokens
    for m in re.finditer(
        r"([A-Za-z][A-Za-z\s-]{1,40}(?:\s*(?:,|\band\b|\bvs\b|/)\s*[A-Za-z][A-Za-z\s-]{1,40})+)",
        question,
    ):
        chunk = m.group(1)
        parts = re.split(r"\s*(?:,|\band\b|\bvs\b|/)\s*", chunk)
        for p in parts:
            _add_term(p)

    # Also grab capitalized multi-word or single proper nouns (skipping sentence-start stopwords)
    for m in re.finditer(r"\b([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2})\b", question):
        _add_term(m.group(1))

    return found


def extract_location_series(series: pd.Series) -> pd.Series:
    """Extract city/place segment from free-form address strings while stripping postal codes."""
    country_skip = {"india", "usa", "united states", "uk", "united kingdom", "canada", "australia"}

    def _parse_addr(val: Any) -> str | None:
        if val is None or (isinstance(val, float) and pd.isna(val)):
            return None
        s = str(val).strip()
        if not s:
            return None
        # Strip 5-6 digit pin/zip codes
        s_no_pin = re.sub(r"\b\d{5,6}\b", "", s).strip(" ,.-")
        parts = [p.strip(" .-") for p in s_no_pin.split(",") if p.strip(" .-")]
        while len(parts) > 1 and parts[-1].lower() in country_skip:
            parts.pop()
        if len(parts) >= 2:
            candidate = parts[-1]
        else:
            candidate = s_no_pin
        candidate = re.sub(r"^\d+\s+", "", candidate).strip()
        return candidate or None

    return series.apply(_parse_addr)


def _clean_search_term(raw: str) -> str:
    term = raw.strip().strip(".,;:!?\"'()")
    term = re.sub(r"-(?:situated|based|located|owned|focused|related|specific)$", "", term, flags=re.IGNORECASE)
    return term.strip()


def _extract_candidate_search_terms(question: str, col_names_lower: set[str]) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        cleaned = _clean_search_term(term)
        low = cleaned.lower()
        if len(cleaned) < 2 or low in seen or low in _SEARCH_STOPWORDS or low in col_names_lower:
            return
        if re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
            return
        seen.add(low)
        candidates.append(cleaned)

    # 1. Explicit quoted strings
    for m in re.finditer(r"['\"]([^'\"]{2,60})['\"]", question):
        _add(m.group(1))

    # 2. Explicit "<col> contains/includes/has/matching <term>"
    for m in re.finditer(
        r"\b(?:contains?|containing|includes?|including|matching|like|has)\s+([A-Za-z0-9][A-Za-z0-9 ._-]{1,40}?)(?:\s+(?:in|from|and|or|where|order|limit)\b|[.,?!]|$)",
        question,
        flags=re.IGNORECASE,
    ):
        _add(m.group(1))

    # 3. Hyphenated descriptors like "Bangalore-situated", "India-based"
    for m in re.finditer(
        r"\b([A-Za-z0-9][A-Za-z0-9 ]{1,30}?)-(?:situated|based|located|owned|focused|related|specific)\b",
        question,
        flags=re.IGNORECASE,
    ):
        _add(m.group(1))

    # 4. Capitalized multi-word or single proper nouns (skipping sentence start common words)
    for m in re.finditer(r"\b([A-Z][A-Za-z0-9]+(?:\s+[A-Z][A-Za-z0-9]+){0,2})\b", question):
        _add(m.group(1))

    # 5. Any remaining non-stopword content tokens (for lowercase queries like "locate bangalore leads")
    for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{1,35}", question):
        _add(tok)

    candidates.sort(key=lambda s: (-len(s.split()), -len(s)))
    return candidates


def _format_num(val: Any) -> str:
    if isinstance(val, int):
        return f"{val:,}"
    if isinstance(val, float):
        return f"{val:,.2f}"
    return str(val)


def _extract_filters(
    question: str,
    columns_meta: list[dict[str, Any]],
    df: pd.DataFrame | None = None,
) -> list[FilterCondition]:
    """Extract safe categorical, numeric threshold, and explicit date filters from natural language."""
    filters: list[FilterCondition] = []
    q_lower = question.lower()
    used_cols: set[str] = set()

    # 1. Categorical value matches against known distinct values (skip values equal to column names)
    col_names_lower = {c["name"].lower() for c in columns_meta}
    for col in columns_meta:
        if col["inferred_type"] not in ("string", "boolean"):
            continue
        c_name = col["name"]
        candidate_vals: list[str] = []
        if df is not None and c_name in df.columns:
            nunique = int(df[c_name].dropna().nunique())
            if 0 < nunique <= 100:
                candidate_vals = [str(v).strip() for v in df[c_name].dropna().unique().tolist() if str(v).strip()]
        else:
            raw_vals = col.get("top_values") or col.get("sample_values") or []
            candidate_vals = [str(v).strip() for v in raw_vals if v is not None and str(v).strip()]

        # Match longest values first to avoid partial collisions
        candidate_vals.sort(key=len, reverse=True)
        for val in candidate_vals:
            v_lower = val.lower()
            if len(v_lower) < 2 or v_lower in col_names_lower:
                continue
            # Check exclusion ("excluding West", "without West", "not West", "except West")
            excl_pat = rf"\b(?:excluding|exclude|without|except|not)\s+['\"]?{re.escape(v_lower)}['\"]?\b"
            incl_pat = rf"\b(?:(?:in|for|from|where\s+{re.escape(c_name.lower())}\s*(?:is|=)|is|=)\s+)['\"]?{re.escape(v_lower)}['\"]?\b"
            if re.search(excl_pat, q_lower):
                filters.append(FilterCondition(column=c_name, op="neq", value=val, label=f"{c_name} != '{val}'"))
                used_cols.add(c_name)
                break
            elif re.search(incl_pat, q_lower):
                filters.append(FilterCondition(column=c_name, op="eq", value=val, label=f"{c_name} = '{val}'"))
                used_cols.add(c_name)
                break

    # 2. Numeric threshold filters (e.g. "revenue > 1000", "above 500", "between 100 and 500")
    numeric_cols = [c for c in columns_meta if c["inferred_type"] in ("integer", "float")]
    for col in numeric_cols:
        c_name = col["name"]
        c_esc = re.escape(c_name.lower())
        c_space = re.escape(c_name.lower().replace("_", " "))
        col_pat = rf"(?:{c_esc}|{c_space})"

        between_m = re.search(rf"\b{col_pat}\s+between\s+(-?\d+(?:\.\d+)?)\s+and\s+(-?\d+(?:\.\d+)?)\b", q_lower)
        if between_m:
            v1, v2 = float(between_m.group(1)), float(between_m.group(2))
            lo, hi = min(v1, v2), max(v1, v2)
            filters.append(FilterCondition(column=c_name, op="between", value=lo, value2=hi, label=f"{c_name} BETWEEN {lo} AND {hi}"))
            continue

        comp_m = re.search(
            rf"\b{col_pat}\s*(>=|<=|>|<|above|over|greater than|more than|at least|under|below|less than|at most)\s*[$€£₹]?\s*(-?\d+(?:,\d{{3}})*(?:\.\d+)?)\b",
            q_lower,
        )
        if comp_m:
            op_raw, num_str = comp_m.group(1), comp_m.group(2).replace(",", "")
            num_val = float(num_str)
            op_map = {
                ">": "gt",
                "above": "gt",
                "over": "gt",
                "greater than": "gt",
                "more than": "gt",
                ">=": "gte",
                "at least": "gte",
                "<": "lt",
                "under": "lt",
                "below": "lt",
                "less than": "lt",
                "<=": "lte",
                "at most": "lte",
            }
            op = op_map[op_raw]
            sym = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
            filters.append(FilterCondition(column=c_name, op=op, value=num_val, label=f"{c_name} {sym} {num_val}"))

    # Fallback numeric filter if there is 1 numeric column and question says "above 500" / "over 1000" without column name
    if not any(f.op in ("gt", "gte", "lt", "lte", "between") for f in filters) and len(numeric_cols) == 1:
        c_name = numeric_cols[0]["name"]
        comp_m = re.search(
            r"\b(above|over|greater than|more than|under|below|less than)\s+[$€£₹]?(\d+(?:,\d{3})*(?:\.\d+)?)\b",
            q_lower,
        )
        if comp_m:
            op_raw, num_str = comp_m.group(1), comp_m.group(2).replace(",", "")
            num_val = float(num_str)
            op = "gt" if op_raw in ("above", "over", "greater than", "more than") else "lt"
            sym = ">" if op == "gt" else "<"
            filters.append(FilterCondition(column=c_name, op=op, value=num_val, label=f"{c_name} {sym} {num_val}"))

    # 3. Year / explicit date filters
    date_cols = [c for c in columns_meta if c["inferred_type"] == "datetime"]
    if date_cols:
        d_name = date_cols[0]["name"]
        year_m = re.search(r"\b(?:in|for|year)\s+(20\d{2}|19\d{2})\b", q_lower)
        if year_m:
            yr = int(year_m.group(1))
            filters.append(FilterCondition(column=d_name, op="year", value=yr, label=f"YEAR({d_name}) = {yr}"))
        since_m = re.search(r"\b(?:since|after|from)\s+(\d{4}-\d{2}-\d{2})\b", q_lower)
        if since_m:
            filters.append(FilterCondition(column=d_name, op="gte_date", value=since_m.group(1), label=f"{d_name} >= {since_m.group(1)}"))
        before_m = re.search(r"\b(?:before|until)\s+(\d{4}-\d{2}-\d{2})\b", q_lower)
        if before_m:
            filters.append(FilterCondition(column=d_name, op="lte_date", value=before_m.group(1), label=f"{d_name} <= {before_m.group(1)}"))

    # 4. Substring / free-text search across high-cardinality or explicitly named text columns
    if not any(f.op in ("eq", "neq", "contains", "any_contains") for f in filters):
        text_cols = [c for c in columns_meta if c["inferred_type"] in ("string", "unsupported")]
        mentioned_text_cols = [c["name"] for c in _exact_column_mentions(question, text_cols)]
        probe_cols = mentioned_text_cols if mentioned_text_cols else [c["name"] for c in text_cols]
        candidates = _extract_candidate_search_terms(question, col_names_lower)

        if df is not None and probe_cols and candidates:
            for term in candidates:
                pattern = re.escape(term)
                matched_cols = [
                    cname
                    for cname in probe_cols
                    if cname in df.columns
                    and df[cname].dropna().astype(str).str.contains(pattern, case=False, regex=True).any()
                ]
                if matched_cols:
                    if len(matched_cols) == 1:
                        col0 = matched_cols[0]
                        filters.append(
                            FilterCondition(
                                column=col0,
                                op="contains",
                                value=term,
                                label=f"{col0} CONTAINS '{term}'",
                            )
                        )
                    else:
                        joined = "|".join(matched_cols)
                        filters.append(
                            FilterCondition(
                                column=joined,
                                op="any_contains",
                                value=term,
                                label=f"({', '.join(matched_cols)}) CONTAINS '{term}'",
                            )
                        )
                    break
        elif df is None and probe_cols and candidates:
            explicit_m = re.search(
                r"\b(?:contains?|containing|includes?|including|matching|like)\s+['\"]?([A-Za-z0-9][A-Za-z0-9 ._-]{1,40})['\"]?",
                question,
                flags=re.IGNORECASE,
            )
            hyphen_m = re.search(
                r"\b([A-Za-z0-9][A-Za-z0-9 ]{1,30}?)-(?:situated|based|located|owned|focused|related|specific)\b",
                question,
                flags=re.IGNORECASE,
            )
            chosen_term = (
                _clean_search_term(explicit_m.group(1))
                if explicit_m
                else (_clean_search_term(hyphen_m.group(1)) if hyphen_m else (candidates[0] if mentioned_text_cols else ""))
            )
            if chosen_term and len(chosen_term) >= 2:
                target_col = mentioned_text_cols[0] if mentioned_text_cols else probe_cols[0]
                filters.append(
                    FilterCondition(
                        column=target_col,
                        op="contains",
                        value=chosen_term,
                        label=f"{target_col} ILIKE '%{chosen_term}%'",
                    )
                )

    return filters


def _select_metrics_and_dimension(
    question: str,
    columns_meta: list[dict[str, Any]],
    filtered_cols: set[str],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """Identify numeric metrics, primary categorical dimension, and date column."""
    matched = _match_column_mentions(question, columns_meta)
    numeric_cols = [c for c in columns_meta if c["inferred_type"] in ("integer", "float")]
    date_cols = [c for c in columns_meta if c["inferred_type"] == "datetime"]
    dim_cols = [c for c in columns_meta if c["inferred_type"] in ("string", "boolean")]

    matched_numeric = [c for c in matched if c["inferred_type"] in ("integer", "float")]
    matched_date = [c for c in matched if c["inferred_type"] == "datetime"]
    matched_dim = [c for c in matched if c["inferred_type"] in ("string", "boolean")]

    # Prefer a dimension that wasn't strictly used as an equality filter unless explicitly grouped by
    dim = None
    for cand in matched_dim:
        if cand["name"] not in filtered_cols or re.search(rf"\b(?:by|per|each|across)\s+{re.escape(cand['name'].lower())}", question.lower()):
            dim = cand
            break
    if dim is None and matched_dim:
        dim = matched_dim[0]

    date_col = matched_date[0] if matched_date else (date_cols[0] if len(date_cols) == 1 else None)
    q_lower = question.lower()

    metrics = list(matched_numeric)
    if not metrics and numeric_cols:
        synonym_groups = [
            ("revenue", "sales", "amount", "total", "price", "income", "value"),
            ("profit", "margin", "earnings"),
            ("quantity", "qty", "units", "volume"),
        ]
        for group in synonym_groups:
            if any(word in q_lower for word in group):
                for nc in numeric_cols:
                    if any(word in nc["name"].lower() for word in group):
                        metrics.append(nc)
                        break
            if metrics:
                break

    if not metrics and len(numeric_cols) == 1:
        metrics = [numeric_cols[0]]

    if dim is None and len(dim_cols) == 1 and dim_cols[0]["name"] not in filtered_cols:
        dim = dim_cols[0]

    if _detect_time_grain(question) and len(date_cols) > 1 and not matched_date:
        names = ", ".join(c["name"] for c in date_cols)
        return [], None, None, f"Multiple date columns are available ({names}). Please mention which date column to use."

    return metrics, dim, date_col, None


def _check_unanswerable_topic(question: str, columns_meta: list[dict[str, Any]]) -> str | None:
    q_tokens = set(_norm_tokens(question))
    col_names_text = " ".join(c["name"].lower() for c in columns_meta)
    domain_concepts = {
        "churn": ("churn", "retained", "retention", "cancel", "cancelled"),
        "profit": ("profit", "margin", "cost", "cogs"),
        "discount": ("discount", "coupon", "promo"),
        "customer": ("customer", "client", "user", "account", "buyer"),
        "region": ("region", "country", "state", "city", "territory", "market", "address", "location", "area", "zone"),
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


def _sql_literal(val: Any) -> str:
    if isinstance(val, (int, float)):
        return str(val)
    escaped = str(val).replace("'", "''")
    return f"'{escaped}'"


def _apply_df_filters(df: pd.DataFrame, filters: list[FilterCondition]) -> pd.DataFrame:
    work = df.copy()
    for f in filters:
        if f.op == "any_contains":
            cols = [c for c in f.column.split("|") if c in work.columns]
            if not cols:
                continue
            pat = re.escape(str(f.value))
            mask = pd.Series(False, index=work.index)
            for col in cols:
                mask = mask | work[col].fillna("").astype(str).str.contains(pat, case=False, regex=True)
            work = work[mask]
            continue
        if f.column not in work.columns:
            continue
        col_s = work[f.column]
        if f.op == "eq":
            work = work[col_s.astype(str).str.strip().str.lower() == str(f.value).lower()]
        elif f.op == "neq":
            work = work[col_s.astype(str).str.strip().str.lower() != str(f.value).lower()]
        elif f.op == "contains":
            pat = re.escape(str(f.value))
            work = work[col_s.fillna("").astype(str).str.contains(pat, case=False, regex=True)]
        elif f.op == "gt":
            work = work[pd.to_numeric(col_s, errors="coerce") > float(f.value)]
        elif f.op == "gte":
            work = work[pd.to_numeric(col_s, errors="coerce") >= float(f.value)]
        elif f.op == "lt":
            work = work[pd.to_numeric(col_s, errors="coerce") < float(f.value)]
        elif f.op == "lte":
            work = work[pd.to_numeric(col_s, errors="coerce") <= float(f.value)]
        elif f.op == "between":
            num_s = pd.to_numeric(col_s, errors="coerce")
            work = work[(num_s >= float(f.value)) & (num_s <= float(f.value2))]
        elif f.op == "year":
            dt_s = pd.to_datetime(col_s, errors="coerce")
            work = work[dt_s.dt.year == int(f.value)]
        elif f.op == "gte_date":
            dt_s = pd.to_datetime(col_s, errors="coerce")
            work = work[dt_s >= pd.Timestamp(str(f.value))]
        elif f.op == "lte_date":
            dt_s = pd.to_datetime(col_s, errors="coerce")
            work = work[dt_s <= pd.Timestamp(str(f.value))]
    return work


def _filters_to_pg_where(
    filters: list[FilterCondition],
    extra_clauses: list[str] | None = None,
    col_prefix_map: dict[str, str] | None = None,
) -> str:
    clauses = list(extra_clauses or [])
    prefix_map = col_prefix_map or {}

    def _qcol(name: str) -> str:
        pref = prefix_map.get(name, "")
        q = _quote_pg_col(name)
        return f"{pref}.{q}" if pref else q

    for f in filters:
        if f.op == "any_contains":
            cols = [c for c in f.column.split("|") if c]
            if cols:
                like_lit = _sql_literal(f"%{f.value}%")
                or_parts = [f"LOWER(COALESCE({_qcol(c)}::text, '')) LIKE LOWER({like_lit})" for c in cols]
                clauses.append("(" + " OR ".join(or_parts) + ")")
            continue
        c_q = _qcol(f.column)
        if f.op == "eq":
            clauses.append(f"LOWER(TRIM({c_q}::text)) = LOWER({_sql_literal(f.value)})")
        elif f.op == "neq":
            clauses.append(f"LOWER(TRIM({c_q}::text)) <> LOWER({_sql_literal(f.value)})")
        elif f.op == "contains":
            clauses.append(f"LOWER(COALESCE({c_q}::text, '')) LIKE LOWER({_sql_literal(f'%{f.value}%')})")
        elif f.op == "gt":
            clauses.append(f"{c_q} > {float(f.value)}")
        elif f.op == "gte":
            clauses.append(f"{c_q} >= {float(f.value)}")
        elif f.op == "lt":
            clauses.append(f"{c_q} < {float(f.value)}")
        elif f.op == "lte":
            clauses.append(f"{c_q} <= {float(f.value)}")
        elif f.op == "between":
            clauses.append(f"{c_q} BETWEEN {float(f.value)} AND {float(f.value2)}")
        elif f.op == "year":
            clauses.append(f"EXTRACT(YEAR FROM {c_q}) = {int(f.value)}")
        elif f.op == "gte_date":
            clauses.append(f"{c_q} >= {_sql_literal(f.value)}::date")
        elif f.op == "lte_date":
            clauses.append(f"{c_q} <= {_sql_literal(f.value)}::date")
    return ("WHERE " + " AND ".join(clauses)) if clauses else ""


def _build_clarification_message(columns_meta: list[dict[str, Any]], detail: str) -> str:
    numeric = [c["name"] for c in columns_meta if c["inferred_type"] in ("integer", "float")]
    dims = [c["name"] for c in columns_meta if c["inferred_type"] in ("string", "boolean")]
    dates = [c["name"] for c in columns_meta if c["inferred_type"] == "datetime"]
    hints: list[str] = []
    if dims and numeric:
        hints.append(f"'Top 10 {dims[0]} by {numeric[0]}'")
        hints.append(f"'Share of {numeric[0]} by {dims[0]}'")
    if dates and numeric:
        hints.append(f"'Monthly {numeric[0]} over time'")
    if not hints and numeric:
        hints.append(f"'Total and average {numeric[0]}'")
    hint_text = (" Try: " + ", ".join(hints) + ".") if hints else ""
    return f"{detail}{hint_text}"


def _execute_structured_df_plan(
    question: str,
    plan: dict[str, Any],
    df: pd.DataFrame,
    columns_meta: list[dict[str, Any]],
    max_rows: int,
    started: float,
) -> QueryOutcome | None:
    """Validate and execute a structured JSON query plan generated by the optional LLM helper."""
    valid_cols = {c["name"] for c in columns_meta}
    plan_filters: list[FilterCondition] = []
    for raw_f in plan.get("filters") or []:
        if not isinstance(raw_f, dict):
            continue
        col = str(raw_f.get("column") or "")
        op = str(raw_f.get("op") or "")
        val = raw_f.get("value")
        if col in valid_cols and op in ("contains", "eq", "neq", "gt", "gte", "lt", "lte") and val is not None:
            plan_filters.append(FilterCondition(column=col, op=op, value=val, label=f"{col} {op} '{val}'"))

    work = _apply_df_filters(df, plan_filters) if plan_filters else df.copy()
    group_by = plan.get("group_by")
    metric_col = plan.get("metric")
    agg = str(plan.get("agg") or "count").lower()
    if agg not in ("sum", "avg", "count", "min", "max"):
        agg = "count"
    limit_n = max(1, min(int(plan.get("limit") or 25), max_rows))
    ascending = str(plan.get("sort") or "desc").lower() == "asc"
    filter_labels = [f.label for f in plan_filters]

    if group_by and group_by in valid_cols:
        work[group_by] = work[group_by].fillna("(Missing)")
        if agg == "count" or not metric_col or metric_col not in valid_cols:
            res = work.groupby(group_by, dropna=False).size().reset_index(name="record_count")
            y_col = "record_count"
        else:
            fn_map = {"sum": "sum", "avg": "mean", "min": "min", "max": "max"}
            y_col = f"{agg}_{metric_col}"
            work[metric_col] = pd.to_numeric(work[metric_col], errors="coerce")
            res = work.groupby(group_by, dropna=False)[metric_col].agg(fn_map[agg]).round(2).reset_index(name=y_col)
        res = res.sort_values(y_col, ascending=ascending).head(limit_n)
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        chart = build_chart_config(question, cols, rows, x_col=group_by, y_cols=[y_col], preferred_type="bar")
        return QueryOutcome(
            status="answered",
            summary=f"AI-assisted plan returned {len(rows)} grouped row(s) by '{group_by}'.",
            generated_sql=f"-- AI Structured Plan\nGROUP BY {group_by} ({agg.upper()}) LIMIT {limit_n}",
            query_explanation="Executed validated structured JSON query plan from optional AI assistant.",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            chart_config=chart,
            applied_filters=filter_labels,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    res = work.head(limit_n)
    rows = dataframe_to_json_rows(res)
    cols = list(res.columns)
    return QueryOutcome(
        status="answered",
        summary=f"AI-assisted plan matched {len(work):,} row(s) (showing {len(rows)}).",
        generated_sql=f"-- AI Structured Plan\nSELECT * LIMIT {limit_n}",
        query_explanation="Executed validated structured filter plan from optional AI assistant.",
        columns=cols,
        rows=rows,
        row_count=len(rows),
        chart_config=None,
        applied_filters=filter_labels,
        execution_ms=int((time.perf_counter() - started) * 1000),
    )


def _run_dataframe_query(
    question: str,
    df: pd.DataFrame,
    columns_meta: list[dict[str, Any]],
    max_rows: int,
    use_ai_assistant: bool = False,
) -> QueryOutcome:
    started = time.perf_counter()
    missing_reason = _check_unanswerable_topic(question, columns_meta)
    if missing_reason:
        return QueryOutcome(status="insufficient_data", summary=missing_reason)

    filters = _extract_filters(question, columns_meta, df=df)
    filter_labels = [f.label for f in filters]
    filtered_cols = {f.column for f in filters if f.op in ("eq", "neq", "contains")}
    work_df = _apply_df_filters(df, filters) if filters else df

    filter_note = f" (Filtered: {', '.join(filter_labels)})" if filter_labels else ""
    sql_where = ("WHERE " + " AND ".join(filter_labels)) if filter_labels else ""

    if not filters and _is_record_list_question(question):
        col_names_lower = {c["name"].lower() for c in columns_meta}
        search_terms = _extract_candidate_search_terms(question, col_names_lower)
        if search_terms:
            text_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("string", "unsupported")]
            mentioned = [c["name"] for c in _exact_column_mentions(question, [c for c in columns_meta if c["inferred_type"] in ("string", "unsupported")])]
            searched_cols = ", ".join(mentioned or text_cols[:5])
            return QueryOutcome(
                status="answered",
                summary=f"Searched {searched_cols or 'text columns'} for '{search_terms[0]}' and found 0 matching records out of {len(df):,}.",
                generated_sql=f"-- Pandas Analysis Plan\nSELECT * WHERE {searched_cols or 'text'} CONTAINS '{search_terms[0]}'",
                query_explanation=f"Checked {len(df):,} rows for '{search_terms[0]}'; 0 rows matched.",
                columns=list(df.columns),
                rows=[],
                row_count=0,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )

    if work_df.empty and filters:
        return QueryOutcome(
            status="answered",
            summary=f"No matching rows found after applying filter(s): {', '.join(filter_labels)}.",
            generated_sql=f"-- Pandas Analysis Plan\nSELECT * {sql_where}",
            query_explanation=f"Applied filter(s) {', '.join(filter_labels)}; 0 rows matched.",
            columns=list(df.columns),
            rows=[],
            row_count=0,
            applied_filters=filter_labels,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    metrics, dim, date_col, clarification = _select_metrics_and_dimension(question, columns_meta, filtered_cols)
    if clarification:
        return QueryOutcome(status="clarification_needed", clarification_prompt=clarification)

    metric = metrics[0] if metrics else None
    q_lower = question.lower()
    agg_op = _detect_agg_op(question)
    time_grain = _detect_time_grain(question)
    past_days = _detect_past_window_days(question)
    numeric_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("integer", "float")]
    dim_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("string", "boolean")]

    # 0A. Multi-location / multi-keyword differentiation (e.g., "how many leads in Bangalore, Mysore, Davangere")
    col_names_lower = {c["name"].lower() for c in columns_meta}
    multi_terms = _extract_multi_search_terms(question, col_names_lower)
    if len(multi_terms) >= 2 and not time_grain and not _is_growth_question(question):
        text_cols = [c["name"] for c in columns_meta if c["inferred_type"] in ("string", "unsupported")]
        mentioned_text = [c["name"] for c in _exact_column_mentions(question, [c for c in columns_meta if c["inferred_type"] in ("string", "unsupported")])]
        probe_cols = mentioned_text or text_cols
        if probe_cols:
            # Verify at least one term actually exists in the dataset
            any_hit = False
            loc_rows: list[dict[str, Any]] = []
            for term in multi_terms[:15]:
                pat = re.escape(term)
                mask = pd.Series(False, index=df.index)
                for cname in probe_cols:
                    if cname in df.columns:
                        mask = mask | df[cname].fillna("").astype(str).str.contains(pat, case=False, regex=True)
                matched_df = df[mask]
                cnt = int(len(matched_df))
                if cnt > 0:
                    any_hit = True
                row_item: dict[str, Any] = {"location": term, "record_count": cnt}
                if metric and metric["name"] in df.columns and agg_op != "count":
                    m_name = metric["name"]
                    s = pd.to_numeric(matched_df[m_name], errors="coerce").dropna()
                    row_item[f"sum_{m_name}"] = round(float(s.sum()), 2) if not s.empty else 0.0
                loc_rows.append(row_item)

            if any_hit:
                total_matched = sum(r["record_count"] for r in loc_rows) or 1
                for r in loc_rows:
                    r["share_pct"] = round((r["record_count"] / total_matched) * 100.0, 2)
                loc_rows.sort(key=lambda r: r["record_count"], reverse=True)
                cols = list(loc_rows[0].keys())
                chart = build_chart_config(
                    question,
                    cols,
                    loc_rows,
                    x_col="location",
                    y_cols=["record_count"],
                    preferred_type="bar",
                )
                top_summary = ", ".join(f"{r['location']}: {r['record_count']}" for r in loc_rows[:5])
                searched_label = ", ".join(probe_cols[:3])
                return QueryOutcome(
                    status="answered",
                    summary=f"Differentiated {len(loc_rows)} named locations across {searched_label} ({len(df):,} total rows): {top_summary}.",
                    generated_sql=f"-- Pandas Multi-Location Plan\nSEARCH ({searched_label}) FOR [{', '.join(multi_terms[:10])}]\nGROUP BY matched_location ORDER BY record_count DESC",
                    query_explanation=f"Searched {searched_label} case-insensitively for each named location and computed row counts and shares.",
                    columns=cols,
                    rows=loc_rows,
                    row_count=len(loc_rows),
                    chart_config=chart,
                    execution_ms=int((time.perf_counter() - started) * 1000),
                )

    # 0B. Automatic location extraction from high-cardinality address/location columns
    wants_location_diff = bool(
        re.search(r"\b(?:differentiate|group|breakdown|split|categorize|count|how many|compare)\b", q_lower)
        and re.search(r"\b(?:location|locations|city|cities|place|places|area|areas|address)\b", q_lower)
    )
    if wants_location_diff and not time_grain and not filters:
        addr_candidates = [
            c for c in columns_meta
            if c["inferred_type"] in ("string", "unsupported")
            and any(k in c["name"].lower() for k in ("address", "location", "city", "area", "place"))
        ]
        target_addr = addr_candidates[0]["name"] if addr_candidates else (dim["name"] if dim else None)
        if target_addr and target_addr in work_df.columns:
            nunique = int(work_df[target_addr].dropna().nunique())
            if nunique > max(15, int(len(work_df) * 0.35)) or "address" in target_addr.lower():
                extracted = extract_location_series(work_df[target_addr]).dropna()
                if not extracted.empty:
                    vc = extracted.value_counts().head(15)
                    total_ext = int(len(extracted)) or 1
                    loc_rows = [
                        {
                            "location": str(loc),
                            "record_count": int(cnt),
                            "share_pct": round((int(cnt) / total_ext) * 100.0, 2),
                        }
                        for loc, cnt in vc.items()
                    ]
                    cols = ["location", "record_count", "share_pct"]
                    chart = build_chart_config(
                        question,
                        cols,
                        loc_rows,
                        x_col="location",
                        y_cols=["record_count"],
                        preferred_type="bar",
                    )
                    top_str = ", ".join(f"{r['location']} ({r['record_count']})" for r in loc_rows[:4])
                    return QueryOutcome(
                        status="answered",
                        summary=f"Extracted {len(loc_rows)} top locations from '{target_addr}' across {total_ext:,} rows: {top_str}.",
                        generated_sql=f"-- Pandas Location Extraction Plan\nEXTRACT_CITY({target_addr}) AS location\nGROUP BY location ORDER BY record_count DESC LIMIT 15",
                        query_explanation=f"Extracted city/place segments from comma-separated '{target_addr}' values (stripping postal codes) and grouped counts.",
                        columns=cols,
                        rows=loc_rows,
                        row_count=len(loc_rows),
                        chart_config=chart,
                        execution_ms=int((time.perf_counter() - started) * 1000),
                    )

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
        work = work_df[[d_name, c_name, m_name]].dropna().copy()
        work["_period"] = pd.to_datetime(work[d_name]).dt.to_period("M").astype(str)
        periods = sorted(work["_period"].unique())
        if len(periods) < 2:
            return QueryOutcome(
                status="insufficient_data",
                summary=f"At least two time periods in '{d_name}' are required to measure increase; found only {len(periods)}.",
            )
        prev_period, latest_period = periods[-2], periods[-1]
        grouped = (
            work[work["_period"].isin([prev_period, latest_period])]
            .groupby([c_name, "_period"])[m_name]
            .sum()
            .unstack(fill_value=0)
        )
        if prev_period not in grouped.columns:
            grouped[prev_period] = 0
        if latest_period not in grouped.columns:
            grouped[latest_period] = 0
        grouped["increase"] = (grouped[latest_period] - grouped[prev_period]).round(2)
        descending = "drop" not in q_lower and "decrease" not in q_lower
        res = (
            grouped.reset_index()
            .rename(columns={prev_period: f"period_{prev_period}", latest_period: f"period_{latest_period}"})
            .sort_values("increase", ascending=not descending)
            .head(max_rows)
        )
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        top_row = rows[0] if rows else None
        summary = (
            f"Comparing {latest_period} vs {prev_period} for {m_name} by {c_name}{filter_note}: "
            f"'{top_row[c_name]}' had the {'largest increase' if descending else 'largest decrease'} of {_format_num(top_row['increase'])}."
            if top_row
            else "No comparable periods found."
        )
        chart = build_chart_config(question, cols, rows, x_col=c_name, y_cols=["increase"], preferred_type="bar")
        return QueryOutcome(
            status="answered",
            summary=summary,
            generated_sql=f"-- Pandas Analysis Plan\n{sql_where}\nGROUP BY {c_name}, MONTH({d_name})\nCOMPARE {latest_period} - {prev_period} ON SUM({m_name})\nORDER BY increase {'DESC' if descending else 'ASC'}".strip(),
            query_explanation=f"Grouped '{m_name}' by '{c_name}' and compared the two latest months ({prev_period} vs {latest_period}).{filter_note}",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            chart_config=chart,
            applied_filters=filter_labels,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    # 2. Time series trend (including multi-series "monthly sales by region")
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
        work = work_df.copy()
        work[d_name] = pd.to_datetime(work[d_name], errors="coerce")
        work = work.dropna(subset=[d_name])
        if work.empty:
            return QueryOutcome(status="insufficient_data", summary=f"Column '{d_name}' contains no valid dates.")

        window_note = ""
        if past_days is not None:
            max_dt = work[d_name].max()
            cutoff = max_dt - pd.Timedelta(days=past_days)
            work = work[work[d_name] >= cutoff]
            window_note = f" Filtered to {cutoff.date().isoformat()} through {max_dt.date().isoformat()}."

        freq_map = {"day": "D", "week": "W", "month": "M", "year": "Y"}
        work["period"] = work[d_name].dt.to_period(freq_map[time_grain]).astype(str)

        # Multi-series time breakdown if user explicitly asked "... by <dim>" or "... per <dim>"
        multi_series_dim = dim if (dim is not None and re.search(rf"\b(?:by|per|across|for each)\s+{re.escape(dim['name'].lower())}", q_lower)) else None
        if multi_series_dim is None and dim is not None and dim["name"] not in filtered_cols and re.search(r"\bby\s+[a-z0-9_]+\b", q_lower) and not re.search(r"\bby\s+(?:month|week|day|year)\b", q_lower):
            multi_series_dim = dim

        fn_map = {"sum": "sum", "avg": "mean", "median": "median", "min": "min", "max": "max"}
        if multi_series_dim is not None:
            c_name = multi_series_dim["name"]
            work[c_name] = work[c_name].fillna("(Missing)")
            if agg_op == "count" or metric is None:
                grouped = work.groupby(["period", c_name]).size().unstack(fill_value=0)
                plan_agg = "COUNT(*)"
            else:
                m_name = metric["name"]
                grouped = work.groupby(["period", c_name])[m_name].agg(fn_map[agg_op]).unstack(fill_value=0).round(2)
                plan_agg = f"{agg_op.upper()}({m_name})"

            # Keep top 6 series by total for clean chart & table
            top_series = grouped.sum().sort_values(ascending=False).head(6).index.tolist()
            grouped = grouped[top_series].sort_index()
            res = grouped.reset_index()
            res.columns = [str(c) for c in res.columns]
            truncated = len(res) > max_rows
            res = res.head(max_rows)
            rows = dataframe_to_json_rows(res)
            cols = list(res.columns)
            series_cols = [c for c in cols if c != "period"]
            chart = build_chart_config(question, cols, rows, x_col="period", y_cols=series_cols, preferred_type="line")
            summary = f"Computed {time_grain}ly {plan_agg} across {len(series_cols)} {c_name} series over {len(rows)} {time_grain}(s){filter_note}.{window_note}"
            return QueryOutcome(
                status="answered",
                summary=summary.strip(),
                generated_sql=f"-- Pandas Analysis Plan\nSELECT DATE_TRUNC('{time_grain}', {d_name}) AS period, {c_name}, {plan_agg}\n{sql_where}\nGROUP BY period, {c_name} ORDER BY period ASC".strip(),
                query_explanation=f"Grouped {plan_agg} by {time_grain} and pivoted top {len(series_cols)} '{c_name}' categories.{filter_note}{window_note}",
                columns=cols,
                rows=rows,
                row_count=len(rows),
                truncated=truncated,
                chart_config=chart,
                applied_filters=filter_labels,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )

        if agg_op == "count" or metric is None:
            res = work.groupby("period").size().reset_index(name="record_count").sort_values("period")
            y_col = "record_count"
            plan_agg = "COUNT(*)"
        else:
            m_name = metric["name"]
            y_col = f"{agg_op}_{m_name}"
            res = work.groupby("period")[m_name].agg(fn_map[agg_op]).round(2).reset_index(name=y_col).sort_values("period")
            plan_agg = f"{agg_op.upper()}({m_name})"

        truncated = len(res) > max_rows
        res = res.head(max_rows)
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        total_msg = ""
        if rows:
            total_val = sum(r[y_col] for r in rows if isinstance(r.get(y_col), (int, float)))
            peak = max(rows, key=lambda r: r.get(y_col) or 0)
            total_msg = f"Across {len(rows)} {time_grain}(s){filter_note}, {y_col} totaled {_format_num(total_val)} with a peak in {peak['period']} ({_format_num(peak[y_col])})."
        chart = build_chart_config(question, cols, rows, x_col="period", y_cols=[y_col], preferred_type="line")
        return QueryOutcome(
            status="answered",
            summary=f"{total_msg}{window_note}".strip(),
            generated_sql=f"-- Pandas Analysis Plan\nSELECT DATE_TRUNC('{time_grain}', {d_name}) AS period, {plan_agg} AS {y_col}\n{sql_where}\nGROUP BY period ORDER BY period ASC".strip(),
            query_explanation=f"Aggregated {plan_agg} grouped by {time_grain} using '{d_name}'.{filter_note}{window_note}",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            chart_config=chart,
            applied_filters=filter_labels,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    # 3. Share-of-total, Top/Bottom N, Multi-metric, or Categorical Breakdown
    is_rank = _is_ranking_question(question)
    is_share = _is_share_question(question)
    has_group_phrase = bool(re.search(r"\b(?:by|per|each|across|compare)\b", q_lower))
    if is_rank or is_share or (has_group_phrase and dim is not None and not _is_record_list_question(question)):
        if dim is None:
            if len(dim_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which category column would you like to group by? Available: {', '.join(dim_cols)}.",
                )
            return QueryOutcome(status="insufficient_data", summary="No categorical text column was found to group or rank by.")

        if agg_op != "count" and not metrics:
            if len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which numeric column should results be ranked or aggregated by? Available: {', '.join(numeric_cols)}.",
                )
            agg_op = "count"

        c_name = dim["name"]
        limit_n = _extract_limit(question, default=10 if is_rank else min(25, max_rows))
        ascending = any(w in q_lower for w in ("bottom", "lowest", "worst", "least"))
        fn_map = {"sum": "sum", "avg": "mean", "median": "median", "min": "min", "max": "max"}

        work = work_df.copy()
        work[c_name] = work[c_name].fillna("(Missing)")

        if agg_op == "count" or not metrics:
            y_col = "record_count"
            res = work.groupby(c_name, dropna=False).size().reset_index(name=y_col)
            y_cols = [y_col]
            plan_agg = "COUNT(*)"
        elif len(metrics) > 1 and not is_share:
            # Multi-metric breakdown (e.g. "revenue and units by region")
            agg_dict = {m["name"]: fn_map[agg_op] for m in metrics[:3]}
            res = work.groupby(c_name, dropna=False).agg(agg_dict).round(2).reset_index()
            rename_map = {m["name"]: f"{agg_op}_{m['name']}" for m in metrics[:3]}
            res = res.rename(columns=rename_map)
            y_cols = list(rename_map.values())
            y_col = y_cols[0]
            plan_agg = ", ".join(f"{agg_op.upper()}({m['name']})" for m in metrics[:3])
        else:
            m_name = metrics[0]["name"]
            y_col = f"{agg_op}_{m_name}"
            res = work.groupby(c_name, dropna=False)[m_name].agg(fn_map[agg_op]).round(2).reset_index(name=y_col)
            y_cols = [y_col]
            plan_agg = f"{agg_op.upper()}({m_name})"

        res = res.sort_values(y_col, ascending=ascending)
        if is_share:
            total = float(res[y_col].sum()) or 1.0
            res["share_pct"] = ((res[y_col] / total) * 100.0).round(2)

        res = res.head(min(limit_n, max_rows))
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        leader = rows[0] if rows else None

        if is_share and leader:
            summary = (
                f"Share breakdown of {y_col} by {c_name}{filter_note}: "
                f"'{leader[c_name]}' leads with {leader.get('share_pct', 0)}% ({_format_num(leader[y_col])})."
            )
            chart = build_chart_config(
                question,
                cols,
                rows,
                x_col=c_name,
                y_cols=["share_pct"],
                preferred_type="pie" if len(rows) <= 8 else "bar",
            )
        else:
            summary = (
                f"Showing {len(rows)} {c_name} group(s) ordered by {y_col} ({'ascending' if ascending else 'descending'}){filter_note}. "
                f"Top entry: {leader[c_name]} ({_format_num(leader[y_col])})."
                if leader
                else "No matching records found."
            )
            chart = build_chart_config(question, cols, rows, x_col=c_name, y_cols=y_cols, preferred_type="bar")

        return QueryOutcome(
            status="answered",
            summary=summary,
            generated_sql=f"-- Pandas Analysis Plan\nSELECT {c_name}, {plan_agg}\n{sql_where}\nGROUP BY {c_name} ORDER BY {y_col} {'ASC' if ascending else 'DESC'} LIMIT {limit_n}".strip(),
            query_explanation=f"Grouped records by '{c_name}', computed {plan_agg}, and returned {len(rows)} row(s).{filter_note}",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            chart_config=chart,
            applied_filters=filter_labels,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    # 4. Show / list filtered records directly
    if _is_record_list_question(question) or (filters and not any(k in q_lower for k in ("total", "sum", "average", "avg", "mean", "how many", "count", "min", "max", "summary"))):
        default_limit = max_rows if re.search(r"\ball\b", q_lower) else 25
        limit_n = _extract_limit(question, default=default_limit)
        res = work_df.copy()
        if date_col and date_col["name"] in res.columns:
            res = res.sort_values(date_col["name"], ascending=False)
        elif metric and metric["name"] in res.columns:
            res = res.sort_values(metric["name"], ascending=False)
        total_matches = len(res)
        capped = min(limit_n, max_rows)
        truncated = total_matches > capped
        res = res.head(capped)
        rows = dataframe_to_json_rows(res)
        cols = list(res.columns)
        trunc_note = f" (showing first {len(rows)})" if truncated else ""
        return QueryOutcome(
            status="answered",
            summary=f"Found {total_matches:,} matching record(s) out of {len(df):,} total{filter_note}{trunc_note}.",
            generated_sql=f"-- Pandas Analysis Plan\nSELECT * {sql_where} LIMIT {capped}".strip(),
            query_explanation=f"Filtered {len(df):,} total rows and returned {len(rows)} matching record(s).{filter_note}",
            columns=cols,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            chart_config=None,
            applied_filters=filter_labels,
            execution_ms=int((time.perf_counter() - started) * 1000),
        )

    # 5. Overall metric summary / count / total (supports multiple metrics & filters!)
    if any(k in q_lower for k in ("total", "sum", "average", "avg", "mean", "median", "how many", "count", "min", "max", "summary", "overview")) or (filters and metric is not None):
        if agg_op == "count" or (metric is None and not numeric_cols):
            row = {"total_rows": int(len(work_df))}
            return QueryOutcome(
                status="answered",
                summary=f"Found {len(work_df):,} matching row(s) and {len(work_df.columns)} columns{filter_note}.",
                generated_sql=f"-- Pandas Analysis Plan\nSELECT COUNT(*) AS total_rows {sql_where}".strip(),
                query_explanation=f"Counted matching non-empty rows.{filter_note}",
                columns=["total_rows"],
                rows=[row],
                row_count=1,
                chart_config=None,
                applied_filters=filter_labels,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )

        if (metric is None and len(numeric_cols) > 1) or "summary" in q_lower or "overview" in q_lower:
            summary_rows = []
            target_cols = [m["name"] for m in metrics] if metrics else numeric_cols[:8]
            for col in target_cols:
                s = pd.to_numeric(work_df[col], errors="coerce").dropna()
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
                summary=f"Computed summary statistics across {len(summary_rows)} numeric column(s) ({len(work_df):,} rows{filter_note}).",
                generated_sql=f"-- Pandas Analysis Plan\nCOMPUTE SUM, AVG, MIN, MAX {sql_where}".strip(),
                query_explanation=f"Summarized numeric columns.{filter_note}",
                columns=["metric", "sum", "average", "min", "max"],
                rows=summary_rows,
                row_count=len(summary_rows),
                chart_config=None,
                applied_filters=filter_labels,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )

        if len(metrics) >= 1:
            row_out: dict[str, Any] = {}
            parts: list[str] = []
            for m in metrics[:4]:
                m_name = m["name"]
                s = pd.to_numeric(work_df[m_name], errors="coerce").dropna()
                val_map = {
                    "sum": float(s.sum()) if not s.empty else 0.0,
                    "avg": float(s.mean()) if not s.empty else 0.0,
                    "median": float(s.median()) if not s.empty else 0.0,
                    "min": float(s.min()) if not s.empty else 0.0,
                    "max": float(s.max()) if not s.empty else 0.0,
                }
                col_out = f"{agg_op}_{m_name}"
                val = round(val_map[agg_op], 2)
                row_out[col_out] = val
                parts.append(f"{col_out} = {_format_num(val)}")
            select_cols = ", ".join(f"{agg_op.upper()}({m['name']})" for m in metrics[:4])
            metric_names = ", ".join(m["name"] for m in metrics[:4])
            return QueryOutcome(
                status="answered",
                summary=f"Computed across {len(work_df):,} row(s){filter_note}: {', '.join(parts)}.",
                generated_sql=f"-- Pandas Analysis Plan\nSELECT {select_cols} {sql_where}".strip(),
                query_explanation=f"Computed {agg_op.upper()} on {metric_names}.{filter_note}",
                columns=list(row_out.keys()),
                rows=[row_out],
                row_count=1,
                chart_config=None,
                applied_filters=filter_labels,
                execution_ms=int((time.perf_counter() - started) * 1000),
            )

    # 6. Optional AI structured plan fallback, then clarification fallback
    if use_ai_assistant:
        llm_plan = generate_file_query_plan_with_llm(question, columns_meta)
        if llm_plan:
            outcome = _execute_structured_df_plan(question, llm_plan, df, columns_meta, max_rows, started)
            if outcome:
                return outcome

    col_names = ", ".join(c["name"] for c in columns_meta[:10])
    return QueryOutcome(
        status="clarification_needed",
        clarification_prompt=_build_clarification_message(
            columns_meta,
            f"I need a bit more detail to answer that accurately. Available columns: {col_names}.",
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
    use_ai_assistant: bool = False,
    relationships: list[dict[str, Any]] | None = None,
) -> QueryOutcome:
    # Check if an allowed FK-related table provides columns mentioned in the question
    effective_cols_meta = [{**c, "_alias": "t0", "_table": table_name} for c in columns_meta]
    base_col_names = {c["name"] for c in columns_meta}
    joined_rel: dict[str, str] | None = None

    if relationships:
        candidate_links: list[dict[str, str]] = []
        for rel in relationships:
            if rel.get("from_table") == table_name and rel.get("to_table") in allowed_tables:
                candidate_links.append(
                    {
                        "join_table": rel["to_table"],
                        "left_col": rel["from_column"],
                        "right_col": rel["to_column"],
                    }
                )
            elif rel.get("to_table") == table_name and rel.get("from_table") in allowed_tables:
                candidate_links.append(
                    {
                        "join_table": rel["from_table"],
                        "left_col": rel["to_column"],
                        "right_col": rel["from_column"],
                    }
                )

        q_low = question.lower()
        for link in candidate_links:
            rel_cols = inspect_postgres_table_columns(
                host=pg_conn_params["host"],
                port=pg_conn_params["port"],
                database=pg_conn_params["database"],
                username=pg_conn_params["username"],
                password=pg_conn_params["password"],
                sslmode=pg_conn_params.get("sslmode", "prefer"),
                full_table_name=link["join_table"],
            )
            rel_only_cols = [c for c in rel_cols if c["name"] not in base_col_names]
            rel_matches = _match_column_mentions(question, rel_only_cols)
            rel_table_bare = link["join_table"].split(".")[-1].lower()
            if rel_matches or (rel_table_bare in q_low and rel_only_cols):
                joined_rel = link
                for rc in rel_only_cols:
                    effective_cols_meta.append({**rc, "_alias": "t1", "_table": link["join_table"]})
                break

    missing_reason = _check_unanswerable_topic(question, effective_cols_meta)
    if missing_reason:
        return QueryOutcome(status="insufficient_data", summary=missing_reason)

    filters = _extract_filters(question, effective_cols_meta, df=None)
    filter_labels = [f.label for f in filters]
    filtered_cols = {f.column for f in filters if f.op in ("eq", "neq", "contains")}
    filter_note = f" (Filtered: {', '.join(filter_labels)})" if filter_labels else ""

    metrics, dim, date_col, clarification = _select_metrics_and_dimension(question, effective_cols_meta, filtered_cols)
    if clarification:
        return QueryOutcome(status="clarification_needed", clarification_prompt=clarification)

    # Activate JOIN clause only when at least one selected field/filter comes from t1
    uses_join = False
    if joined_rel is not None:
        selected_names = (
            [m["name"] for m in metrics]
            + ([dim["name"]] if dim else [])
            + ([date_col["name"]] if date_col else [])
            + [f.column for f in filters]
        )
        t1_names = {c["name"] for c in effective_cols_meta if c.get("_alias") == "t1"}
        uses_join = any(name in t1_names for name in selected_names)

    col_prefix_map: dict[str, str] = {}
    if uses_join and joined_rel is not None:
        for c in effective_cols_meta:
            col_prefix_map[c["name"]] = c.get("_alias", "t0")
        from_clause = (
            f"{_quote_pg_table(table_name)} AS t0 "
            f"INNER JOIN {_quote_pg_table(joined_rel['join_table'])} AS t1 "
            f"ON t0.{_quote_pg_col(joined_rel['left_col'])} = t1.{_quote_pg_col(joined_rel['right_col'])}"
        )
        join_note = f" Joined with '{joined_rel['join_table']}' on {joined_rel['left_col']} = {joined_rel['right_col']}."
    else:
        from_clause = _quote_pg_table(table_name)
        join_note = ""

    def _qref(col_name: str) -> str:
        pref = col_prefix_map.get(col_name, "")
        q = _quote_pg_col(col_name)
        return f"{pref}.{q}" if pref else q

    metric = metrics[0] if metrics else None
    q_lower = question.lower()
    agg_op = _detect_agg_op(question)
    if agg_op == "median":
        agg_op = "avg"  # standard portable aggregate in PostgreSQL
    time_grain = _detect_time_grain(question)
    past_days = _detect_past_window_days(question)
    numeric_cols = [c["name"] for c in effective_cols_meta if c["inferred_type"] in ("integer", "float")]
    dim_cols = [c["name"] for c in effective_cols_meta if c["inferred_type"] in ("string", "boolean")]

    generated_sql: str | None = None
    explanation: str = ""
    preferred_chart: str | None = None
    x_col: str | None = None
    y_cols: list[str] | None = None

    # 0A. Multi-location / multi-keyword comparison on PostgreSQL text columns
    col_names_lower = {c["name"].lower() for c in effective_cols_meta}
    multi_terms = _extract_multi_search_terms(question, col_names_lower)
    if len(multi_terms) >= 2 and not time_grain and not _is_growth_question(question):
        text_cols = [c["name"] for c in effective_cols_meta if c["inferred_type"] in ("string", "unsupported")]
        mentioned_text = [
            c["name"]
            for c in _match_column_mentions(
                question, [c for c in effective_cols_meta if c["inferred_type"] in ("string", "unsupported")]
            )
        ]
        probe_cols = mentioned_text or text_cols[:3]
        if probe_cols:
            branches: list[str] = []
            for term in multi_terms[:10]:
                like_lit = _sql_literal(f"%{term}%")
                or_cond = " OR ".join(
                    f"LOWER(COALESCE({_qref(cname)}::text, '')) LIKE LOWER({like_lit})" for cname in probe_cols
                )
                branches.append(
                    f"SELECT {_sql_literal(term)} AS location, COUNT(*) AS record_count FROM {from_clause} WHERE ({or_cond})"
                )
            union_sql = " UNION ALL ".join(branches)
            generated_sql = f"SELECT location, record_count FROM ({union_sql}) AS _loc_counts ORDER BY record_count DESC"
            explanation = f"Counted matching rows in '{table_name}' across {', '.join(probe_cols)} for {len(branches)} named location(s).{join_note}"
            preferred_chart = "bar"
            x_col = "location"
            y_cols = ["record_count"]

    if generated_sql is not None:
        pass
    elif _is_growth_question(question):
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
        d_q = _qref(date_col["name"])
        c_q = _qref(dim["name"])
        m_q = _qref(metric["name"])
        where_sql = _filters_to_pg_where(filters, [f"{d_q} IS NOT NULL", f"{c_q} IS NOT NULL"], col_prefix_map)
        order_dir = "ASC" if ("drop" in q_lower or "decrease" in q_lower) else "DESC"
        generated_sql = (
            f"WITH monthly AS (\n"
            f"  SELECT {c_q} AS category, DATE_TRUNC('month', {d_q})::date AS month_period, SUM({m_q}) AS metric_total\n"
            f"  FROM {from_clause}\n"
            f"  {where_sql}\n"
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
        explanation = f"Compared the two most recent months of '{metric['name']}' across '{dim['name']}'.{filter_note}{join_note}"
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

        d_q = _qref(date_col["name"])
        extra_w = [f"{d_q} IS NOT NULL"]
        if past_days is not None:
            extra_w.append(f"{d_q} >= (SELECT MAX({d_q}) - INTERVAL '{int(past_days)} days' FROM {from_clause})")
        where_sql = _filters_to_pg_where(filters, extra_w, col_prefix_map)

        if agg_op == "count" or metric is None:
            y_alias = "record_count"
            agg_expr = "COUNT(*)"
        else:
            m_q = _qref(metric["name"])
            sql_fn = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}[agg_op]
            y_alias = f"{agg_op}_{metric['name']}"
            agg_expr = f"ROUND({sql_fn}({m_q})::numeric, 2)"

        generated_sql = (
            f"SELECT TO_CHAR(DATE_TRUNC('{time_grain}', {d_q}), 'YYYY-MM-DD') AS period, {agg_expr} AS {_quote_pg_col(y_alias)}\n"
            f"FROM {from_clause}\n"
            f"{where_sql}\n"
            f"GROUP BY DATE_TRUNC('{time_grain}', {d_q})\n"
            f"ORDER BY DATE_TRUNC('{time_grain}', {d_q}) ASC\n"
            f"LIMIT {min(500, max_rows)}"
        )
        explanation = f"Aggregated {agg_expr} grouped by {time_grain} using '{date_col['name']}'.{filter_note}{join_note}"
        preferred_chart = "line"
        x_col = "period"
        y_cols = [y_alias]

    elif _is_ranking_question(question) or _is_share_question(question) or (re.search(r"\b(?:by|per|each|across|compare)\b", q_lower) and dim is not None and not _is_record_list_question(question)):
        if dim is None:
            if len(dim_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which column should results be grouped by? Available: {', '.join(dim_cols)}.",
                )
            return QueryOutcome(status="insufficient_data", summary="No categorical column found to group by.")
        if agg_op != "count" and not metrics:
            if len(numeric_cols) > 1:
                return QueryOutcome(
                    status="clarification_needed",
                    clarification_prompt=f"Which numeric metric should results be ranked by? Available: {', '.join(numeric_cols)}.",
                )
            agg_op = "count"

        c_q = _qref(dim["name"])
        limit_n = _extract_limit(question, default=10 if _is_ranking_question(question) else min(25, max_rows))
        order_dir = "ASC" if any(w in q_lower for w in ("bottom", "lowest", "worst", "least")) else "DESC"
        where_sql = _filters_to_pg_where(filters, None, col_prefix_map)

        if agg_op == "count" or not metrics:
            y_alias = "record_count"
            agg_expr = "COUNT(*)"
        else:
            m_q = _qref(metrics[0]["name"])
            sql_fn = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}[agg_op]
            y_alias = f"{agg_op}_{metrics[0]['name']}"
            agg_expr = f"ROUND({sql_fn}({m_q})::numeric, 2)"

        if _is_share_question(question):
            generated_sql = (
                f"WITH grouped AS (\n"
                f"  SELECT COALESCE({c_q}::text, '(Missing)') AS {_quote_pg_col(dim['name'])}, {agg_expr} AS {_quote_pg_col(y_alias)}\n"
                f"  FROM {from_clause}\n"
                f"  {where_sql}\n"
                f"  GROUP BY 1\n"
                f")\n"
                f"SELECT {_quote_pg_col(dim['name'])}, {_quote_pg_col(y_alias)}, "
                f"ROUND((({_quote_pg_col(y_alias)} / NULLIF(SUM({_quote_pg_col(y_alias)}) OVER (), 0)) * 100)::numeric, 2) AS share_pct\n"
                f"FROM grouped ORDER BY 2 {order_dir} LIMIT {min(limit_n, max_rows)}"
            )
            preferred_chart = "pie"
            y_cols = ["share_pct"]
        else:
            generated_sql = (
                f"SELECT COALESCE({c_q}::text, '(Missing)') AS {_quote_pg_col(dim['name'])}, {agg_expr} AS {_quote_pg_col(y_alias)}\n"
                f"FROM {from_clause}\n"
                f"{where_sql}\n"
                f"GROUP BY 1\n"
                f"ORDER BY 2 {order_dir}\n"
                f"LIMIT {min(limit_n, max_rows)}"
            )
            preferred_chart = "bar"
            y_cols = [y_alias]

        explanation = f"Grouped '{table_name}' by '{dim['name']}', calculated {agg_expr}, and returned {limit_n} row(s).{filter_note}{join_note}"
        x_col = dim["name"]

    elif _is_record_list_question(question):
        default_limit = max_rows if re.search(r"\ball\b", q_lower) else 25
        limit_n = _extract_limit(question, default=default_limit)
        where_sql = _filters_to_pg_where(filters, None, col_prefix_map)
        select_prefix = "t0.*" if uses_join else "*"
        generated_sql = f"SELECT {select_prefix} FROM {from_clause} {where_sql} LIMIT {min(limit_n, max_rows)}".strip()
        explanation = f"Listed up to {limit_n} matching rows from '{table_name}'.{filter_note}{join_note}"

    elif any(k in q_lower for k in ("total", "sum", "average", "avg", "mean", "how many", "count", "min", "max", "summary", "overview")) or (filters and metric is not None):
        where_sql = _filters_to_pg_where(filters, None, col_prefix_map)
        if agg_op == "count" or metric is None:
            generated_sql = f"SELECT COUNT(*) AS total_rows FROM {from_clause} {where_sql}".strip()
            explanation = f"Counted matching rows in '{table_name}'.{filter_note}{join_note}"
        else:
            m_q = _qref(metric["name"])
            sql_fn = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}[agg_op]
            y_alias = f"{agg_op}_{metric['name']}"
            generated_sql = f"SELECT ROUND({sql_fn}({m_q})::numeric, 2) AS {_quote_pg_col(y_alias)} FROM {from_clause} {where_sql}".strip()
            explanation = f"Calculated {sql_fn} of '{metric['name']}' in '{table_name}'.{filter_note}{join_note}"

    else:
        # Optional LLM fallback for complex free-form Postgres questions (still strictly validated below)
        if use_ai_assistant:
            llm_sql = generate_postgres_sql_with_llm(question, table_name, effective_cols_meta)
            if llm_sql:
                generated_sql = llm_sql
                explanation = f"AI-generated SQL query for '{table_name}', validated against read-only allowlist."

        if not generated_sql:
            col_names = ", ".join(c["name"] for c in effective_cols_meta[:10])
            return QueryOutcome(
                status="clarification_needed",
                clarification_prompt=_build_clarification_message(
                    effective_cols_meta,
                    f"I need more detail to write a safe SQL query for '{table_name}'. Available columns: {col_names}.",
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
        summary = f"The query ran safely and returned 0 matching rows{filter_note}."
    elif len(rows) == 1 and len(cols) == 1:
        summary = f"Result for {cols[0]}{filter_note}: {_format_num(rows[0][cols[0]])}."
    else:
        summary = f"Returned {len(rows)} row(s) from '{table_name}' in {exec_res['execution_ms']} ms{filter_note}."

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
        applied_filters=filter_labels,
        execution_ms=exec_res["execution_ms"],
    )


def answer_question_for_source(
    source,
    question: str,
    target_table: str | None,
    decrypted_pg_password: str | None,
    max_rows: int,
    query_timeout_ms: int,
    use_ai_assistant: bool = False,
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
        df, _, _ = load_dataframe_from_file(
            Path(source.file_path),
            source.source_type,
            rules=getattr(source, "preparation_rules", None),
        )
        return _run_dataframe_query(
            question,
            df,
            source.columns_metadata or [],
            max_rows,
            use_ai_assistant=use_ai_assistant,
        )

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
            use_ai_assistant=use_ai_assistant,
            relationships=source.pg_relationships or [],
        )

    return QueryOutcome(status="error", error_message=f"Unsupported source type '{source.source_type}'.")
