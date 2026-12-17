import json
import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

SUPPORTED_EXTENSIONS = {
    ".csv": "csv",
    ".xlsx": "excel",
    ".xls": "excel",
    ".json": "json",
}


class FileValidationError(ValueError):
    """Raised when an uploaded file fails format, size, or parsing checks."""


def detect_source_type(filename: str) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS.keys()))
        raise FileValidationError(f"Unsupported file format '{ext or 'none'}'. Supported formats: {supported}.")
    return SUPPORTED_EXTENSIONS[ext]


def _to_json_scalar(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        if math.isnan(float(value)) or math.isinf(float(value)):
            return None
        return float(value)
    if isinstance(value, (pd.Timestamp, datetime, date)):
        if pd.isna(value):
            return None
        return value.isoformat()
    if pd.isna(value) if not isinstance(value, (list, dict)) else False:
        return None
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def dataframe_to_json_rows(df: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    subset = df.head(limit) if limit is not None else df
    records: list[dict[str, Any]] = []
    for row in subset.to_dict(orient="records"):
        records.append({str(k): _to_json_scalar(v) for k, v in row.items()})
    return records


def _looks_like_date_col(col_name: str, series: pd.Series) -> bool:
    name_lower = col_name.lower()
    date_hints = ("date", "time", "created", "updated", "month", "day", "timestamp", "_at")
    if any(hint in name_lower for hint in date_hints):
        return True
    sample = series.dropna().astype(str).head(10)
    if sample.empty:
        return False
    iso_matches = sample.str.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}").sum()
    return iso_matches >= max(1, len(sample) // 2)


def _normalize_and_profile(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    working = df.copy()

    # Normalize column names cleanly while disclosing any changes
    original_cols = [str(c) for c in working.columns]
    cleaned_cols: list[str] = []
    seen: dict[str, int] = {}
    renamed = False
    for idx, raw_col in enumerate(original_cols):
        name = raw_col.strip() or f"column_{idx + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
            renamed = True
        else:
            seen[name] = 0
        if name != raw_col:
            renamed = True
        cleaned_cols.append(name)
    if renamed:
        working.columns = cleaned_cols
        notes.append("Trimmed whitespace or disambiguated duplicate column headers.")
    else:
        working.columns = cleaned_cols

    # Drop completely empty rows if any, and disclose it
    empty_row_count = int(working.isna().all(axis=1).sum())
    if empty_row_count > 0:
        working = working.dropna(how="all").reset_index(drop=True)
        notes.append(f"Excluded {empty_row_count} completely blank row(s) during inspection.")

    columns_meta: list[dict[str, Any]] = []
    total_rows = len(working)

    for col in working.columns:
        series = working[col]
        warnings: list[str] = []

        # Handle unhashable nested lists/dicts remaining inside cells
        has_nested = series.apply(lambda v: isinstance(v, (list, dict))).any()
        if has_nested:
            working[col] = series.apply(
                lambda v: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v
            )
            series = working[col]
            inferred = "unsupported"
            warnings.append("Contains nested objects or arrays; serialized as text for display.")
            notes.append(f"Column '{col}' contained nested structures and was serialized as JSON text.")
        elif pd.api.types.is_bool_dtype(series):
            inferred = "boolean"
        elif pd.api.types.is_integer_dtype(series):
            inferred = "integer"
        elif pd.api.types.is_float_dtype(series):
            inferred = "float"
        elif pd.api.types.is_datetime64_any_dtype(series):
            inferred = "datetime"
        else:
            # Try safe date inference for date-like string columns
            if _looks_like_date_col(col, series):
                parsed_dates = pd.to_datetime(series, errors="coerce", format="mixed")
                non_null_orig = int(series.notna().sum())
                non_null_parsed = int(parsed_dates.notna().sum())
                if non_null_orig > 0 and non_null_parsed >= max(1, int(non_null_orig * 0.8)):
                    working[col] = parsed_dates
                    series = working[col]
                    inferred = "datetime"
                    invalid_dates = non_null_orig - non_null_parsed
                    notes.append(f"Parsed column '{col}' as dates for time-based analysis.")
                    if invalid_dates > 0:
                        warnings.append(f"{invalid_dates} value(s) could not be parsed as dates and were treated as missing.")
                else:
                    inferred = "string"
            else:
                inferred = "string"

        missing_count = int(series.isna().sum())
        missing_pct = round((missing_count / total_rows) * 100.0, 2) if total_rows > 0 else 0.0
        if missing_count > 0:
            warnings.append(f"{missing_count} missing value(s) ({missing_pct}%).")

        non_null = series.dropna()
        distinct_count = int(non_null.nunique()) if not non_null.empty else 0
        samples = [_to_json_scalar(v) for v in non_null.head(3).tolist()]

        columns_meta.append(
            {
                "name": col,
                "inferred_type": inferred,
                "nullable": missing_count > 0,
                "missing_count": missing_count,
                "missing_pct": missing_pct,
                "distinct_count": distinct_count,
                "sample_values": samples,
                "warnings": warnings,
            }
        )

    return working, columns_meta, notes


def load_dataframe_from_file(file_path: Path, source_type: str) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    """Load and validate CSV, Excel, or JSON file into a normalized DataFrame with profiling metadata."""
    if not file_path.exists():
        raise FileValidationError("Uploaded file could not be found on disk.")
    if file_path.stat().st_size == 0:
        raise FileValidationError("Uploaded file is empty (0 bytes).")

    extra_notes: list[str] = []

    try:
        if source_type == "csv":
            try:
                df = pd.read_csv(file_path, encoding="utf-8")
            except UnicodeDecodeError:
                df = pd.read_csv(file_path, encoding="latin-1")
                extra_notes.append("Decoded CSV using Latin-1 fallback encoding.")
        elif source_type == "excel":
            df = pd.read_excel(file_path, engine="openpyxl")
        elif source_type == "json":
            with file_path.open("r", encoding="utf-8") as fh:
                payload = json.load(fh)
            if isinstance(payload, list):
                if not payload:
                    raise FileValidationError("JSON array is empty; at least one record is required.")
                if all(isinstance(item, dict) for item in payload):
                    has_nested_dict = any(
                        isinstance(val, dict) for item in payload for val in item.values()
                    )
                    if has_nested_dict:
                        df = pd.json_normalize(payload, sep=".")
                        extra_notes.append(
                            "Flattened nested JSON objects into dot-separated columns (e.g., parent.field)."
                        )
                    else:
                        df = pd.DataFrame(payload)
                else:
                    df = pd.DataFrame({"value": payload})
                    extra_notes.append("Wrapped primitive JSON array into a single 'value' column.")
            elif isinstance(payload, dict):
                list_keys = [k for k, v in payload.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
                if len(list_keys) == 1:
                    key = list_keys[0]
                    df = pd.json_normalize(payload[key], sep=".")
                    extra_notes.append(f"Extracted records from top-level JSON key '{key}' and flattened nested objects.")
                else:
                    df = pd.json_normalize([payload], sep=".")
                    extra_notes.append("Loaded single JSON object as a 1-row table.")
            else:
                raise FileValidationError("JSON root must be an object or an array of objects.")
        else:
            raise FileValidationError(f"Unsupported file source type: {source_type}")
    except FileValidationError:
        raise
    except pd.errors.EmptyDataError as exc:
        raise FileValidationError("File contains no readable columns or rows.") from exc
    except pd.errors.ParserError as exc:
        raise FileValidationError(f"Malformed tabular data: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise FileValidationError(f"Invalid JSON syntax at line {exc.lineno}, column {exc.colno}.") from exc
    except Exception as exc:
        raise FileValidationError(f"Unable to parse file: {exc}") from exc

    if df.empty or len(df.columns) == 0:
        raise FileValidationError("Parsed dataset has no rows or columns.")

    normalized_df, columns_meta, profile_notes = _normalize_and_profile(df)
    if normalized_df.empty:
        raise FileValidationError("Dataset contains only blank rows after removing empty lines.")

    return normalized_df, columns_meta, extra_notes + profile_notes
