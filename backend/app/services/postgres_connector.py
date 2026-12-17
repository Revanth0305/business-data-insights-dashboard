import time
from typing import Any
from urllib.parse import quote_plus

from app.security import redact_sensitive


def _import_psycopg():
    try:
        import psycopg
        from psycopg import sql
        from psycopg.rows import dict_row
        return psycopg, sql, dict_row
    except Exception as exc:
        raise PostgresConnectionError(
            f"PostgreSQL driver unavailable in this environment: {exc}"
        ) from exc


class PostgresConnectionError(RuntimeError):
    """Raised when connecting to or querying a PostgreSQL data source fails."""


def build_pg_dsn(host: str, port: int, database: str, username: str, password: str, sslmode: str = "prefer") -> str:
    user_enc = quote_plus(username)
    pass_enc = quote_plus(password)
    db_enc = quote_plus(database)
    return f"postgresql://{user_enc}:{pass_enc}@{host}:{port}/{db_enc}?sslmode={sslmode}"


def format_pg_error(exc: Exception, secrets: list[str] | None = None) -> str:
    raw = redact_sensitive(str(exc), secrets)
    lower = raw.lower()
    if "password authentication failed" in lower or "authentication failed" in lower:
        return "PostgreSQL authentication failed. Verify the username and password."
    if "could not connect to server" in lower or "connection refused" in lower or "failed to resolve" in lower:
        return "Could not reach the PostgreSQL host/port. Check network access, host, and port."
    if "timeout" in lower:
        return "PostgreSQL connection or query timed out. Try narrowing the query or check network connectivity."
    if "permission denied" in lower:
        return "PostgreSQL permission denied for the requested schema or table. Ensure read (SELECT) grants exist."
    if "does not exist" in lower:
        return f"Requested database, schema, or table was not found: {raw}"
    return f"PostgreSQL error: {raw}"


def _open_readonly_connection(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str = "prefer",
    connect_timeout: int = 5,
):
    psycopg, _, dict_row = _import_psycopg()
    try:
        conn = psycopg.connect(
            host=host,
            port=port,
            dbname=database,
            user=username,
            password=password,
            sslmode=sslmode,
            connect_timeout=connect_timeout,
            options="-c default_transaction_read_only=on",
            row_factory=dict_row,
        )
        return conn
    except Exception as exc:
        raise PostgresConnectionError(format_pg_error(exc, [password])) from exc


def validate_and_discover_tables(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str = "prefer",
    allowed_schemas: list[str] | None = None,
) -> list[dict[str, str]]:
    """Verify read-only connectivity and list readable tables/views."""
    conn = _open_readonly_connection(host, port, database, username, password, sslmode)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                cur.fetchone()
                schemas_filter = [s for s in (allowed_schemas or []) if s]
                if schemas_filter:
                    cur.execute(
                        """
                        SELECT table_schema, table_name, table_type
                        FROM information_schema.tables
                        WHERE table_schema = ANY(%s)
                          AND table_schema NOT IN ('pg_catalog', 'information_schema')
                        ORDER BY table_schema, table_name
                        LIMIT 200
                        """,
                        (schemas_filter,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT table_schema, table_name, table_type
                        FROM information_schema.tables
                        WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
                        ORDER BY table_schema, table_name
                        LIMIT 200
                        """
                    )
                rows = cur.fetchall()
        return [
            {
                "schema_name": r["table_schema"],
                "table_name": r["table_name"],
                "full_name": f"{r['table_schema']}.{r['table_name']}",
                "table_type": r["table_type"],
            }
            for r in rows
        ]
    except PostgresConnectionError:
        raise
    except Exception as exc:
        raise PostgresConnectionError(format_pg_error(exc, [password])) from exc
    finally:
        conn.close()


def _map_pg_type(data_type: str) -> str:
    dt = (data_type or "").lower()
    if any(k in dt for k in ("int", "serial")):
        return "integer"
    if any(k in dt for k in ("numeric", "decimal", "real", "double", "float")):
        return "float"
    if "bool" in dt:
        return "boolean"
    if any(k in dt for k in ("timestamp", "date", "time")):
        return "datetime"
    if any(k in dt for k in ("json", "array", "bytea")):
        return "unsupported"
    return "string"


def _serialize_pg_val(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (int, float, bool, str)):
        return val
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def inspect_postgres_table(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str,
    full_table_name: str,
    preview_limit: int = 50,
    query_timeout_ms: int = 10000,
) -> dict[str, Any]:
    """Inspect columns, row count, and sample rows for a permitted PostgreSQL table."""
    _, sql, _ = _import_psycopg()
    if "." in full_table_name:
        schema_name, table_name = full_table_name.split(".", 1)
    else:
        schema_name, table_name = "public", full_table_name

    conn = _open_readonly_connection(host, port, database, username, password, sslmode)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(int(query_timeout_ms))))
                cur.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s
                    ORDER BY ordinal_position
                    """,
                    (schema_name, table_name),
                )
                col_rows = cur.fetchall()
                if not col_rows:
                    raise PostgresConnectionError(
                        f"Table '{schema_name}.{table_name}' has no accessible columns or does not exist."
                    )

                ident = sql.Identifier(schema_name, table_name)
                cur.execute(sql.SQL("SELECT COUNT(*) AS cnt FROM {}").format(ident))
                row_count = int(cur.fetchone()["cnt"])

                cur.execute(sql.SQL("SELECT * FROM {} LIMIT %s").format(ident), (preview_limit,))
                raw_preview = cur.fetchall()

        preview_rows = [{str(k): _serialize_pg_val(v) for k, v in r.items()} for r in raw_preview]
        columns_metadata: list[dict[str, Any]] = []
        for col in col_rows:
            cname = col["column_name"]
            inferred = _map_pg_type(col["data_type"])
            warnings: list[str] = []
            if inferred == "unsupported":
                warnings.append(f"PostgreSQL type '{col['data_type']}' will be displayed as text.")
            samples = [r.get(cname) for r in preview_rows if r.get(cname) is not None][:3]
            columns_metadata.append(
                {
                    "name": cname,
                    "inferred_type": inferred,
                    "nullable": col["is_nullable"] == "YES",
                    "missing_count": 0,
                    "missing_pct": 0.0,
                    "distinct_count": len({str(r.get(cname)) for r in preview_rows if r.get(cname) is not None}),
                    "sample_values": samples,
                    "warnings": warnings,
                }
            )

        return {
            "row_count": row_count,
            "column_count": len(columns_metadata),
            "columns_metadata": columns_metadata,
            "preview_rows": preview_rows,
            "preparation_notes": [
                f"Connected in read-only transaction mode to '{schema_name}.{table_name}'.",
                f"Preview shows up to {preview_limit} rows; queries enforce a {query_timeout_ms} ms timeout.",
            ],
        }
    except PostgresConnectionError:
        raise
    except Exception as exc:
        raise PostgresConnectionError(format_pg_error(exc, [password])) from exc
    finally:
        conn.close()


def execute_readonly_sql(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str,
    validated_sql: str,
    max_rows: int = 1000,
    query_timeout_ms: int = 10000,
) -> dict[str, Any]:
    """Execute a pre-validated SELECT query in a strict READ ONLY transaction."""
    _, sql, _ = _import_psycopg()
    conn = _open_readonly_connection(host, port, database, username, password, sslmode)
    started = time.perf_counter()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(int(query_timeout_ms))))
                wrapped = f"SELECT * FROM ({validated_sql}) AS _insights_subq LIMIT %s"
                cur.execute(wrapped, (max_rows + 1,))
                fetched = cur.fetchall()
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        truncated = len(fetched) > max_rows
        rows_slice = fetched[:max_rows]
        columns = list(rows_slice[0].keys()) if rows_slice else []
        serialized_rows = [{str(k): _serialize_pg_val(v) for k, v in r.items()} for r in rows_slice]
        return {
            "columns": columns,
            "rows": serialized_rows,
            "row_count": len(serialized_rows),
            "truncated": truncated,
            "execution_ms": elapsed_ms,
        }
    except PostgresConnectionError:
        raise
    except Exception as exc:
        raise PostgresConnectionError(format_pg_error(exc, [password])) from exc
    finally:
        conn.close()
