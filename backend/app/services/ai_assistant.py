import json
import re
from typing import Any
import httpx

from app.config import get_settings


def _deterministic_suggestions(columns_meta: list[dict[str, Any]]) -> list[str]:
    numeric = [c["name"] for c in columns_meta if c.get("inferred_type") in ("integer", "float")]
    dates = [c["name"] for c in columns_meta if c.get("inferred_type") == "datetime"]
    dims = [c for c in columns_meta if c.get("inferred_type") in ("string", "boolean")]

    suggestions: list[str] = []
    if dates and numeric:
        suggestions.append(f"What were monthly {numeric[0]} over the past year?")
    if dims and numeric:
        d_name = dims[0]["name"]
        suggestions.append(f"Show the top 10 {d_name} by {numeric[0]}.")
        suggestions.append(f"What is the share of {numeric[0]} by {d_name}?")
        sample_vals = dims[0].get("top_values") or dims[0].get("sample_values") or []
        if sample_vals:
            suggestions.append(f"What is total {numeric[0]} in {sample_vals[0]}?")
    if dates and dims and numeric:
        suggestions.append(f"Monthly {numeric[0]} by {dims[0]['name']}.")
        suggestions.append(f"Which {dims[0]['name']} had the largest increase in {numeric[0]}?")
    if numeric and not suggestions:
        suggestions.append(f"What is the total and average {numeric[0]}?")
    if not suggestions:
        suggestions.append("How many rows are in this dataset?")
    return suggestions[:5]


def _call_llm(prompt_text: str) -> tuple[bool, str, str]:
    settings = get_settings()
    provider = (settings.llm_provider or "none").lower()

    if provider == "gemini" and settings.gemini_api_key:
        model = settings.llm_model or "gemini-2.0-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={settings.gemini_api_key}"
        payload = {"contents": [{"parts": [{"text": prompt_text}]}]}
        try:
            resp = httpx.post(url, json=payload, timeout=12.0)
            resp.raise_for_status()
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return True, "gemini", text.strip()
        except Exception as exc:
            return False, "gemini", f"Gemini assistant unavailable: {exc}"

    if provider == "openai" and settings.openai_api_key:
        model = settings.llm_model or "gpt-4o-mini"
        url = "https://api.openai.com/v1/chat/completions"
        headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
        payload = {
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": "You are a data analyst assistant. Only reference columns and computed numbers provided in the prompt. Never invent values.",
                },
                {"role": "user", "content": prompt_text},
            ],
            "temperature": 0.1,
        }
        try:
            resp = httpx.post(url, headers=headers, json=payload, timeout=12.0)
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            return True, "openai", text.strip()
        except Exception as exc:
            return False, "openai", f"OpenAI assistant unavailable: {exc}"

    return False, "none", ""


def assist_with_schema(source_name: str, columns_meta: list[dict[str, Any]], user_prompt: str | None = None) -> dict[str, Any]:
    """Help users understand columns and formulate grounded questions."""
    suggestions = _deterministic_suggestions(columns_meta)
    col_summary = ", ".join(f"{c['name']} ({c['inferred_type']})" for c in columns_meta[:25])

    settings = get_settings()
    if settings.llm_provider in ("gemini", "openai"):
        prompt = (
            f"Dataset: {source_name}\nColumns: {col_summary}\n"
            f"User request: {user_prompt or 'Explain what these columns mean and suggest 3 grounded analytical questions.'}\n"
            "Keep the answer concise and grounded strictly in the listed columns."
        )
        ok, provider, text = _call_llm(prompt)
        if ok:
            return {
                "available": True,
                "provider": provider,
                "suggested_questions": suggestions,
                "explanation": text,
            }

    explanation = (
        f"Dataset '{source_name}' has {len(columns_meta)} column(s): {col_summary}. "
        "Suggested questions below are generated directly from detected numeric, category, and date columns."
    )
    return {
        "available": False,
        "provider": "deterministic",
        "suggested_questions": suggestions,
        "explanation": explanation,
    }


def summarize_computed_result(question: str, computed_summary: str, columns: list[str], rows: list[dict[str, Any]]) -> str | None:
    """Optionally enrich a computed result with a plain-language AI explanation grounded in returned rows."""
    settings = get_settings()
    if settings.llm_provider not in ("gemini", "openai"):
        return None
    sample_json = json.dumps(rows[:10], ensure_ascii=False)
    prompt = (
        f"Question: {question}\n"
        f"Computed summary: {computed_summary}\n"
        f"Columns: {columns}\n"
        f"Top rows (JSON): {sample_json}\n"
        "Provide a 2-sentence plain-language takeaway strictly grounded in these computed rows. Do not invent numbers."
    )
    ok, _, text = _call_llm(prompt)
    return text if ok else None


def generate_postgres_sql_with_llm(
    question: str,
    table_name: str,
    columns_meta: list[dict[str, Any]],
) -> str | None:
    """
    When an LLM provider is configured, generate a single read-only PostgreSQL SELECT query
    for questions the deterministic parser could not resolve. Caller MUST pass result through validate_select_sql.
    """
    settings = get_settings()
    if settings.llm_provider not in ("gemini", "openai"):
        return None

    col_lines = []
    for c in columns_meta[:30]:
        vals = c.get("top_values") or c.get("sample_values") or []
        hint = f" e.g. {vals[:3]}" if vals else ""
        col_lines.append(f"- {c['name']} ({c['inferred_type']}){hint}")

    prompt = (
        f"Write a single PostgreSQL SELECT query to answer this question using ONLY table {table_name}.\n"
        f"Columns:\n" + "\n".join(col_lines) + "\n"
        f"Question: {question}\n"
        "Rules: Output ONLY raw SQL (no markdown fences). Single SELECT or WITH...SELECT only. Include a LIMIT <= 500."
    )
    ok, _, text = _call_llm(prompt)
    if not ok or not text:
        return None
    cleaned = re.sub(r"^```(?:sql)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE | re.MULTILINE).strip()
    return cleaned or None


def get_assistant_status() -> dict[str, Any]:
    settings = get_settings()
    provider = (settings.llm_provider or "none").lower()
    if provider == "gemini" and settings.gemini_api_key:
        return {"available": True, "provider": "gemini", "model": settings.llm_model or "gemini-2.0-flash"}
    if provider == "openai" and settings.openai_api_key:
        return {"available": True, "provider": "openai", "model": settings.llm_model or "gpt-4o-mini"}
    return {"available": False, "provider": "deterministic", "model": "rule-based"}


def generate_file_query_plan_with_llm(
    question: str,
    columns_meta: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """
    When an LLM provider is configured, generate a safe structured JSON query plan
    for Pandas execution (never arbitrary code).
    """
    settings = get_settings()
    if settings.llm_provider not in ("gemini", "openai"):
        return None

    col_lines = []
    for c in columns_meta[:30]:
        vals = c.get("top_values") or c.get("sample_values") or []
        col_lines.append(f"- {c['name']} ({c['inferred_type']}) e.g. {vals[:3]}")

    prompt = (
        "Return ONLY valid JSON (no markdown) describing a safe tabular query plan for this schema:\n"
        + "\n".join(col_lines)
        + f"\nQuestion: {question}\n"
        'Schema: {"filters":[{"column":"col","op":"contains|eq|neq|gt|lt","value":"val"}],'
        '"group_by":"col_or_null","metric":"numeric_col_or_null","agg":"sum|avg|count|min|max",'
        '"sort":"desc|asc","limit":25}'
    )
    ok, _, text = _call_llm(prompt)
    if not ok or not text:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE | re.MULTILINE).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None
