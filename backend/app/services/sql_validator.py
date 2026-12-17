import re
import sqlparse
from sqlparse.sql import Identifier, IdentifierList, Parenthesis, Token, Where
from sqlparse.tokens import DML, Keyword, Name, Punctuation


class SQLValidationError(ValueError):
    """Raised when a generated or submitted SQL query violates read-only safety rules."""


_FORBIDDEN_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "MERGE",
    "DROP",
    "ALTER",
    "CREATE",
    "TRUNCATE",
    "GRANT",
    "REVOKE",
    "COPY",
    "CALL",
    "DO",
    "EXECUTE",
    "EXEC",
    "VACUUM",
    "ANALYZE",
    "REINDEX",
    "CLUSTER",
    "LOCK",
    "SET",
    "RESET",
    "SHOW",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT",
    "PREPARE",
    "DEALLOCATE",
    "LISTEN",
    "NOTIFY",
    "UNLISTEN",
    "INTO",
    "REPLACE",
    "UPSERT",
}

_FORBIDDEN_FUNCTIONS = {
    "pg_sleep",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "dblink",
    "dblink_exec",
    "lo_import",
    "lo_export",
    "query_to_xml",
}

_FORBIDDEN_SCHEMAS = {"pg_catalog", "information_schema", "pg_toast"}
_FORBIDDEN_PATTERN = re.compile(r"\bfor\s+(update|share|no\s+key\s+update|key\s+share)\b", re.IGNORECASE)


def _strip_quotes(ident: str) -> str:
    return ident.strip().strip('"').strip("'")


def _extract_cte_names(tokens: list[Token]) -> set[str]:
    ctes: set[str] = set()
    in_with = False
    for tok in tokens:
        if tok.is_whitespace:
            continue
        upper = tok.value.upper()
        if tok.match(Keyword.CTE, "WITH") or (tok.is_keyword and upper == "WITH"):
            in_with = True
            continue
        if in_with:
            if tok.ttype is DML and upper == "SELECT":
                break
            if isinstance(tok, Identifier):
                name = tok.get_real_name()
                if name:
                    ctes.add(_strip_quotes(name).lower())
            elif isinstance(tok, IdentifierList):
                for sub in tok.get_identifiers():
                    name = sub.get_real_name() if isinstance(sub, Identifier) else str(sub)
                    if name:
                        ctes.add(_strip_quotes(name).lower())
    return ctes


def _extract_table_refs(token_list) -> list[str]:
    refs: list[str] = []
    expect_table = False

    def _collect_identifier(ident: Identifier) -> None:
        # Avoid treating subqueries "(SELECT ...)" as table names
        if any(isinstance(sub, Parenthesis) for sub in ident.tokens):
            for sub in ident.tokens:
                if isinstance(sub, Parenthesis):
                    refs.extend(_extract_table_refs(sub))
            return
        parts = [
            _strip_quotes(t.value)
            for t in ident.tokens
            if t.ttype in (Name, None) and not t.is_whitespace and t.value not in (".",)
            and t.ttype is not Punctuation
        ]
        # More reliable: split before alias using get_parent_name + get_real_name
        parent = ident.get_parent_name()
        real = ident.get_real_name()
        if real:
            full = f"{_strip_quotes(parent)}.{_strip_quotes(real)}" if parent else _strip_quotes(real)
            refs.append(full)
        elif parts:
            refs.append(".".join(parts[:2]))

    for tok in token_list.tokens:
        if tok.is_whitespace:
            continue
        if isinstance(tok, Parenthesis):
            refs.extend(_extract_table_refs(tok))
            expect_table = False
            continue
        if isinstance(tok, Where):
            refs.extend(_extract_table_refs(tok))
            expect_table = False
            continue

        upper = tok.value.upper()
        if tok.is_keyword and (upper == "FROM" or "JOIN" in upper):
            expect_table = True
            continue

        if expect_table:
            if isinstance(tok, Identifier):
                _collect_identifier(tok)
            elif isinstance(tok, IdentifierList):
                for sub in tok.get_identifiers():
                    if isinstance(sub, Identifier):
                        _collect_identifier(sub)
            expect_table = False
    return refs


def validate_select_sql(
    sql_text: str,
    allowed_tables: list[str],
    allowed_schemas: list[str] | None = None,
) -> str:
    """
    Validate that SQL is a single read-only SELECT statement targeting only allowed tables.
    Returns normalized SQL without trailing semicolons, or raises SQLValidationError.
    """
    if not sql_text or not sql_text.strip():
        raise SQLValidationError("Generated SQL query is empty.")

    stripped = sqlparse.format(sql_text, strip_comments=True).strip()
    if not stripped:
        raise SQLValidationError("SQL query contains only comments.")

    if _FORBIDDEN_PATTERN.search(stripped):
        raise SQLValidationError("Row-locking clauses (FOR UPDATE / FOR SHARE) are not allowed.")

    parsed = [stmt for stmt in sqlparse.parse(stripped) if stmt.tokens and str(stmt).strip() not in ("", ";")]
    if len(parsed) != 1:
        raise SQLValidationError("Only a single SQL SELECT statement is allowed.")

    stmt = parsed[0]
    cleaned = str(stmt).strip().rstrip(";").strip()
    if ";" in cleaned:
        raise SQLValidationError("Multiple SQL statements are not permitted.")

    first_meaningful = next((t for t in stmt.tokens if not t.is_whitespace), None)
    if first_meaningful is None:
        raise SQLValidationError("SQL statement is empty.")
    first_upper = first_meaningful.value.upper()
    if first_upper not in ("SELECT", "WITH") or stmt.get_type() != "SELECT":
        raise SQLValidationError("Only read-only SELECT queries are allowed; data or schema modifications are blocked.")

    # Inspect every flattened token for forbidden keywords/functions/schemas
    for tok in stmt.flatten():
        if tok.is_whitespace:
            continue
        val_upper = tok.value.upper()
        val_lower = tok.value.lower()
        if tok.is_keyword and val_upper in _FORBIDDEN_KEYWORDS:
            raise SQLValidationError(f"Disallowed SQL keyword '{val_upper}' detected.")
        if val_lower in _FORBIDDEN_FUNCTIONS:
            raise SQLValidationError(f"Disallowed PostgreSQL function '{val_lower}' detected.")
        if val_lower in _FORBIDDEN_SCHEMAS:
            raise SQLValidationError(f"Access to system schema '{val_lower}' is blocked.")

    if not allowed_tables:
        raise SQLValidationError("No tables are currently enabled for this PostgreSQL data source.")

    allowed_norm = {_strip_quotes(t).lower() for t in allowed_tables}
    allowed_bare_map: dict[str, set[str]] = {}
    for full in allowed_norm:
        bare = full.split(".")[-1]
        allowed_bare_map.setdefault(bare, set()).add(full)

    allowed_schema_norm = {_strip_quotes(s).lower() for s in (allowed_schemas or []) if s}

    cte_names = _extract_cte_names(stmt.tokens)
    table_refs = _extract_table_refs(stmt)
    if not table_refs:
        raise SQLValidationError("Query must reference an allowed table in a FROM clause.")

    for ref in table_refs:
        ref_lower = ref.lower()
        if "." not in ref_lower and ref_lower in cte_names:
            continue
        if "." in ref_lower:
            schema_part, _ = ref_lower.split(".", 1)
            if schema_part in _FORBIDDEN_SCHEMAS:
                raise SQLValidationError(f"Access to system schema '{schema_part}' is blocked.")
            if allowed_schema_norm and schema_part not in allowed_schema_norm:
                raise SQLValidationError(f"Schema '{schema_part}' is outside the allowed schema list.")
            if ref_lower not in allowed_norm:
                raise SQLValidationError(f"Table '{ref}' is not in the allowed tables list.")
        else:
            if ref_lower not in allowed_bare_map:
                raise SQLValidationError(f"Table '{ref}' is not in the allowed tables list.")

    return cleaned
