from collections import OrderedDict
import csv
import json
import math
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

_DF_CACHE: OrderedDict[tuple[str, int, int, str], tuple[pd.DataFrame, list[dict[str, Any]], list[str]]] = OrderedDict()
_DF_CACHE_MAX = 12

SUPPORTED_EXTENSIONS = {
    ".csv": "csv",
    ".xlsx": "excel",
    ".xls": "excel",
    ".json": "json",
}

_NULL_TOKENS = {"", "na", "n/a", "null", "none", "nan", "-", "--", "nil"}
_FORMATTED_NUM_RE = re.compile(
    r"^\s*\(?\s*[-+]?\s*[$€£₹]?\s*\d{1,3}(?:,\d{3})*(?:\.\d+)?\s*%?\s*\)?\s*$"
    r"|^\s*\(?\s*[-+]?\s*[$€£₹]?\s*\d+(?:\.\d+)?\s*%?\s*\)?\s*$"
)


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


def _try_parse_formatted_numeric(series: pd.Series) -> pd.Series | None:
    """Coerce currency, comma-grouped, percentage, or accounting-negative strings to numeric if >=80% match."""
    non_null = series.dropna()
    if non_null.empty:
        return None
    as_str = non_null.astype(str).str.strip()
    matches = as_str.str.match(_FORMATTED_NUM_RE)
    if matches.sum() < max(1, int(len(as_str) * 0.8)):
        return None

    def _clean_num(val: Any) -> Any:
        if val is None or (not isinstance(val, str) and pd.isna(val)):
            return np.nan
        s = str(val).strip()
        if not s:
            return np.nan
        negative = s.startswith("(") and s.endswith(")")
        if negative:
            s = s[1:-1].strip()
        s = s.replace(",", "").replace("$", "").replace("€", "").replace("£", "").replace("₹", "").replace("%", "").strip()
        try:
            num = float(s)
            return -num if negative else num
        except ValueError:
            return np.nan

    parsed = series.apply(_clean_num)
    if int(parsed.notna().sum()) == 0:
        return None
    return pd.to_numeric(parsed, errors="coerce")


def _promote_detected_header(df: pd.DataFrame) -> tuple[pd.DataFrame, str | None]:
    """
    Detect when leading banner/title/blank rows pushed the real header row down
    (common in Excel reports and exported CSVs) and promote the real header row.
    """
    cols = [str(c) for c in df.columns]
    unnamed_count = sum(1 for c in cols if c.startswith("Unnamed:") or c.strip() == "")
    if len(cols) == 0 or unnamed_count <= max(1, len(cols) // 2):
        return df, None

    best_idx: int | None = None
    best_score = -1
    scan_limit = min(10, len(df))
    for idx in range(scan_limit):
        row_vals = df.iloc[idx].tolist()
        non_empty = [str(v).strip() for v in row_vals if v is not None and not (isinstance(v, float) and math.isnan(v)) and str(v).strip()]
        # Prefer rows with multiple distinct text labels
        str_labels = [v for v in non_empty if not _FORMATTED_NUM_RE.match(v)]
        if len(non_empty) >= 2 and len(str_labels) >= max(2, len(non_empty) // 2):
            score = len(non_empty) * 2 + len(set(non_empty))
            if score > best_score:
                best_score = score
                best_idx = idx

    if best_idx is None:
        return df, None

    new_headers = [
        str(v).strip() if v is not None and not (isinstance(v, float) and math.isnan(v)) and str(v).strip() else f"column_{i + 1}"
        for i, v in enumerate(df.iloc[best_idx].tolist())
    ]
    trimmed = df.iloc[best_idx + 1 :].copy().reset_index(drop=True)
    trimmed.columns = new_headers
    return trimmed, f"Detected table header on row {best_idx + 2} (skipped {best_idx + 1} leading title/blank row(s))."


def _normalize_and_profile(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    working, header_note = _promote_detected_header(df.copy())
    if header_note:
        notes.append(header_note)

    # Normalize column names cleanly while disclosing any changes
    original_cols = [str(c) for c in working.columns]
    cleaned_cols: list[str] = []
    seen: dict[str, int] = {}
    renamed = False
    for idx, raw_col in enumerate(original_cols):
        name = raw_col.strip().lstrip("\ufeff") or f"column_{idx + 1}"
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

    # Trim whitespace & standardize placeholder missing tokens in object/string columns
    cleaned_text_cols = 0
    for col in working.columns:
        if working[col].dtype == object:
            has_nested = working[col].apply(lambda v: isinstance(v, (list, dict))).any()
            if not has_nested:
                orig = working[col]

                def _clean_cell(v: Any) -> Any:
                    if not isinstance(v, str):
                        return v
                    s = v.strip()
                    if s.lower() in _NULL_TOKENS:
                        return np.nan
                    return s

                cleaned_col = orig.apply(_clean_cell)
                if not cleaned_col.equals(orig):
                    cleaned_text_cols += 1
                    working[col] = cleaned_col
    if cleaned_text_cols > 0:
        notes.append(
            f"Trimmed whitespace and standardized placeholder missing tokens (e.g. N/A, -) in {cleaned_text_cols} column(s)."
        )

    # Re-check empty rows after null token normalization
    extra_empty = int(working.isna().all(axis=1).sum())
    if extra_empty > 0:
        working = working.dropna(how="all").reset_index(drop=True)
        notes.append(f"Excluded {extra_empty} row(s) containing only missing placeholders.")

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
            # Try formatted currency/comma numeric coercion first, then dates
            coerced_num = _try_parse_formatted_numeric(series)
            if coerced_num is not None:
                non_null_orig = int(series.notna().sum())
                non_null_num = int(coerced_num.notna().sum())
                working[col] = coerced_num
                series = working[col]
                non_null_clean = series.dropna()
                if not non_null_clean.empty and (non_null_clean % 1 == 0).all():
                    inferred = "integer"
                else:
                    inferred = "float"
                notes.append(f"Parsed formatted numbers/currency in column '{col}' as {inferred} values.")
                if non_null_orig > non_null_num:
                    warnings.append(f"{non_null_orig - non_null_num} non-numeric value(s) treated as missing.")
            elif _looks_like_date_col(col, series):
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
        top_values: list[Any] = []
        if inferred in ("string", "boolean") and distinct_count > 0 and distinct_count <= 50:
            top_values = [_to_json_scalar(v) for v in non_null.value_counts().head(25).index.tolist()]

        columns_meta.append(
            {
                "name": col,
                "inferred_type": inferred,
                "nullable": missing_count > 0,
                "missing_count": missing_count,
                "missing_pct": missing_pct,
                "distinct_count": distinct_count,
                "sample_values": samples,
                "top_values": top_values,
                "warnings": warnings,
            }
        )

    return working, columns_meta, notes


def _read_csv_smart(file_path: Path) -> tuple[pd.DataFrame, list[str]]:
    notes: list[str] = []
    encoding = "utf-8-sig"
    try:
        raw_sample = file_path.read_text(encoding="utf-8-sig")[:8192]
    except UnicodeDecodeError:
        encoding = "latin-1"
        raw_sample = file_path.read_text(encoding="latin-1")[:8192]
        notes.append("Decoded CSV using Latin-1 fallback encoding.")

    sep = ","
    try:
        dialect = csv.Sniffer().sniff(raw_sample, delimiters=",;\t|")
        if dialect.delimiter in (",", ";", "\t", "|"):
            sep = dialect.delimiter
    except csv.Error:
        sep = ","

    df = pd.read_csv(file_path, encoding=encoding, sep=sep)
    if sep != ",":
        sep_label = "tab" if sep == "\t" else sep
        notes.append(f"Detected '{sep_label}' delimiter in CSV file.")
    return df, notes


def _read_excel_smart(file_path: Path) -> tuple[pd.DataFrame, list[str]]:
    notes: list[str] = []
    xls = pd.ExcelFile(file_path, engine="openpyxl")
    for idx, sheet in enumerate(xls.sheet_names):
        df = xls.parse(sheet)
        if not df.empty and len(df.columns) > 0:
            if idx > 0 or len(xls.sheet_names) > 1:
                notes.append(f"Loaded Excel sheet '{sheet}' ({idx + 1} of {len(xls.sheet_names)}).")
            return df, notes
    return pd.DataFrame(), notes


def _apply_preparation_rules(
    df: pd.DataFrame,
    rules: dict[str, Any] | None,
) -> tuple[pd.DataFrame, list[str]]:
    """Apply non-destructive user-configured cleanup rules and return transparent disclosure notes."""
    if not rules:
        return df, []

    work = df.copy()
    notes: list[str] = []

    drop_cols = [c for c in (rules.get("drop_columns") or []) if c in work.columns]
    if drop_cols:
        if len(drop_cols) >= len(work.columns):
            raise FileValidationError("Cannot drop all columns from the dataset; keep at least one column.")
        work = work.drop(columns=drop_cols)
        notes.append(f"Excluded column(s) per custom rule: {', '.join(drop_cols)}.")

    rename_map = {
        str(k): str(v).strip()
        for k, v in (rules.get("rename_columns") or {}).items()
        if str(k) in work.columns and str(v).strip() and str(k) != str(v).strip()
    }
    if rename_map:
        work = work.rename(columns=rename_map)
        pairs = ", ".join(f"{k} → {v}" for k, v in rename_map.items())
        notes.append(f"Renamed column(s) per custom rule: {pairs}.")

    fill_map = {
        str(k): v
        for k, v in (rules.get("fill_missing") or {}).items()
        if str(k) in work.columns and v is not None and str(v) != ""
    }
    for col_name, fill_val in fill_map.items():
        missing_before = int(work[col_name].isna().sum())
        if missing_before > 0:
            if pd.api.types.is_numeric_dtype(work[col_name]):
                try:
                    cast_val: Any = float(fill_val)
                    work[col_name] = work[col_name].fillna(cast_val)
                except ValueError:
                    work[col_name] = work[col_name].astype(object).fillna(str(fill_val))
            else:
                work[col_name] = work[col_name].fillna(str(fill_val))
            notes.append(f"Filled {missing_before} missing value(s) in '{col_name}' with '{fill_val}'.")

    if rules.get("deduplicate"):
        before_rows = len(work)
        work = work.drop_duplicates().reset_index(drop=True)
        removed = before_rows - len(work)
        notes.append(f"Removed {removed} duplicate row(s) per custom deduplication rule.")

    return work, notes


def load_dataframe_from_file(
    file_path: Path,
    source_type: str,
    rules: dict[str, Any] | None = None,
) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    """Load and validate CSV, Excel, or JSON file into a normalized DataFrame with profiling metadata."""
    if not file_path.exists():
        raise FileValidationError("Uploaded file could not be found on disk.")
    stat = file_path.stat()
    if stat.st_size == 0:
        raise FileValidationError("Uploaded file is empty (0 bytes).")

    cache_key = (
        str(file_path.resolve()),
        int(stat.st_mtime_ns),
        int(stat.st_size),
        json.dumps(rules or {}, sort_keys=True),
    )
    if cache_key in _DF_CACHE:
        _DF_CACHE.move_to_end(cache_key)
        c_df, c_meta, c_notes = _DF_CACHE[cache_key]
        return c_df.copy(), list(c_meta), list(c_notes)

    extra_notes: list[str] = []

    try:
        if source_type == "csv":
            df, csv_notes = _read_csv_smart(file_path)
            extra_notes.extend(csv_notes)
        elif source_type == "excel":
            df, xl_notes = _read_excel_smart(file_path)
            extra_notes.extend(xl_notes)
        elif source_type == "json":
            with file_path.open("r", encoding="utf-8-sig") as fh:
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

    if rules:
        df, rule_notes = _apply_preparation_rules(df, rules)
        extra_notes.extend(rule_notes)

    normalized_df, columns_meta, profile_notes = _normalize_and_profile(df)
    if normalized_df.empty:
        raise FileValidationError("Dataset contains only blank rows after removing empty lines.")

    all_notes = extra_notes + profile_notes
    _DF_CACHE[cache_key] = (normalized_df.copy(), list(columns_meta), list(all_notes))
    if len(_DF_CACHE) > _DF_CACHE_MAX:
        _DF_CACHE.popitem(last=False)

    return normalized_df, columns_meta, all_notes
