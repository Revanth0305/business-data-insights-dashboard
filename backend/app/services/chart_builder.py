from typing import Any


def build_chart_config(
    question: str,
    columns: list[str],
    rows: list[dict[str, Any]],
    x_col: str | None = None,
    y_cols: list[str] | None = None,
    preferred_type: str | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
) -> dict[str, Any] | None:
    """
    Build a chart configuration only when the tabular result supports a meaningful visualization.
    Returns None for empty results, single scalar rows, or datasets without numeric values.
    """
    if not rows or len(rows) < 2 or len(columns) < 2:
        return None
    if len(rows) > 60:
        return None

    chosen_x = x_col if x_col in columns else columns[0]
    candidate_y = y_cols or [c for c in columns if c != chosen_x]

    numeric_y: list[str] = []
    for col in candidate_y:
        if col == chosen_x or col not in columns:
            continue
        vals = [r.get(col) for r in rows if r.get(col) is not None]
        if vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            numeric_y.append(col)

    if not numeric_y:
        return None

    selected_series = numeric_y[:3]
    chart_type = preferred_type or "bar"
    if chart_type == "pie" and (len(rows) > 8 or len(selected_series) != 1):
        chart_type = "bar"

    return {
        "chart_type": chart_type,
        "title": question.strip().rstrip("?") or "Analysis Chart",
        "x_key": chosen_x,
        "x_label": x_label or chosen_x.replace("_", " ").title(),
        "y_label": y_label or selected_series[0].replace("_", " ").title(),
        "series": [{"data_key": col, "label": col.replace("_", " ").title()} for col in selected_series],
    }
