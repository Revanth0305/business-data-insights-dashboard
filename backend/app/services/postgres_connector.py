import ssl
import time
from typing import Any
from urllib.parse import quote_plus

from app.security import redact_sensitive


class PostgresConnectionError(RuntimeError):
    """Raised when connecting to or querying a PostgreSQL data source fails."""


class _Pg8000DictCursor:
    """Adapter presenting pg8000 DBAPI cursor rows as dictionaries matching psycopg dict_row."""

    def __init__(self, inner_cursor):
        self._cur = inner_cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._cur.close()

    def execute(self, query: str, params: tuple[Any, ...] | list[Any] | None = None):
        if params is None:
            self._cur.execute(query)
        else:
            # pg8000 dbapi uses %s placeholders and natively accepts lists/tuples
            self._cur.execute(query, tuple(params))
        return self

    def fetchone(self) -> dict[str, Any] | None:
        row = self._cur.fetchone()
        if row is None:
            return None
        cols = [d[0] for d in (self._cur.description or [])]
        return {cols[i]: row[i] for i in range(len(cols))}

    def fetchall(self) -> list[dict[str, Any]]:
        rows = self._cur.fetchall()
        cols = [d[0] for d in (self._cur.description or [])]
        return [{cols[i]: row[i] for i in range(len(cols))} for row in rows]


class _Pg8000ConnectionWrapper:
    """Adapter wrapping pg8000.dbapi connection to match psycopg context-manager semantics."""

    def __init__(self, raw_conn):
        self._conn = raw_conn
        self.driver = "pg8000"

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            try:
                self._conn.rollback()
            except Exception:
                pass
        else:
            try:
                self._conn.commit()
            except Exception:
                pass

    def cursor(self):
        return _Pg8000DictCursor(self._conn.cursor())

    def close(self):
        self._conn.close()


def _quote_ident(*parts: str) -> str:
    return ".".join(f'"{p.replace(chr(34), chr(34) * 2)}"' for p in parts if p)


def _try_import_psycopg():
    try:
        import psycopg
        from psycopg.rows import dict_row
        return psycopg, dict_row
    except Exception:
        return None, None


def _build_ssl_context(sslmode: str) -> ssl.SSLContext | None:
    mode = (sslmode or "prefer").lower()
    if mode == "disable":
        return None
    if mode in ("verify-ca", "verify-full"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = mode == "verify-full"
        return ctx
    # allow / prefer / require without CA verification
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def build_pg_dsn(host: str, port: int, database: str, username: str, password: str, sslmode: str = "prefer") -> str:
    user_enc = quote_plus(username)
    pass_enc = quote_plus(password)
    db_enc = quote_plus(database)
    return f"postgresql://{user_enc}:{pass_enc}@{host}:{port}/{db_enc}?sslmode={sslmode}"


def format_pg_error(exc: Exception, secrets: list[str] | None = None) -> str:
    raw = redact_sensitive(str(exc), secrets)
    lower = raw.lower()
    if "password authentication failed" in lower or "authentication failed" in lower or "28p01" in lower:
        return "PostgreSQL authentication failed. Verify the username and password."
    if "could not connect to server" in lower or "connection refused" in lower or "failed to resolve" in lower or "winerror 10061" in lower or "getaddrinfo" in lower:
        return "Could not reach the PostgreSQL host/port. Check network access, host, and port."
    if "timeout" in lower or "timed out" in lower:
        return "PostgreSQL connection or query timed out. Try narrowing the query or check network connectivity."
    if "permission denied" in lower or "42501" in lower:
        return "PostgreSQL permission denied for the requested schema or table. Ensure read (SELECT) grants exist."
    if "does not exist" in lower:
        return f"Requested database, schema, or table was not found: {raw}"
    return f"PostgreSQL error: {raw}"


def _open_pg8000_connection(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str = "prefer",
    connect_timeout: int = 5,
):
    import pg8000.dbapi

    mode = (sslmode or "prefer").lower()
    ssl_ctx = _build_ssl_context(mode)
    try:
        raw = pg8000.dbapi.connect(
            host=host,
            port=int(port),
            database=database,
            user=username,
            password=password,
            timeout=connect_timeout,
            ssl_context=ssl_ctx,
        )
    except Exception as ssl_exc:
        if mode in ("prefer", "allow") and ssl_ctx is not None:
            raw = pg8000.dbapi.connect(
                host=host,
                port=int(port),
                database=database,
                user=username,
                password=password,
                timeout=connect_timeout,
                ssl_context=None,
            )
        else:
            raise ssl_exc

    cur = raw.cursor()
    cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
    cur.close()
    raw.commit()
    return _Pg8000ConnectionWrapper(raw)


def _open_readonly_connection(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str = "prefer",
    connect_timeout: int = 5,
):
    psycopg, dict_row = _try_import_psycopg()
    if psycopg is not None:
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

    # Pure-Python pg8000 fallback (used when psycopg binary DLL is unavailable/blocked)
    try:
        return _open_pg8000_connection(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            sslmode=sslmode,
            connect_timeout=connect_timeout,
        )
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
                    placeholders = ", ".join(["%s"] * len(schemas_filter))
                    cur.execute(
                        f"""
                        SELECT table_schema, table_name, table_type
                        FROM information_schema.tables
                        WHERE table_schema IN ({placeholders})
                          AND table_schema NOT IN ('pg_catalog', 'information_schema')
                        ORDER BY table_schema, table_name
                        LIMIT 200
                        """,
                        tuple(schemas_filter),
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


def discover_table_relationships(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str = "prefer",
    allowed_schemas: list[str] | None = None,
) -> list[dict[str, str]]:
    """Discover foreign-key relationships across readable PostgreSQL tables for safe join suggestions."""
    conn = None
    try:
        conn = _open_readonly_connection(host, port, database, username, password, sslmode)
        with conn:
            with conn.cursor() as cur:
                schemas_filter = [s for s in (allowed_schemas or []) if s]
                if schemas_filter:
                    placeholders = ", ".join(["%s"] * len(schemas_filter))
                    cur.execute(
                        f"""
                        SELECT
                            tc.constraint_name,
                            tc.table_schema AS from_schema,
                            tc.table_name AS from_table,
                            kcu.column_name AS from_column,
                            ccu.table_schema AS to_schema,
                            ccu.table_name AS to_table,
                            ccu.column_name AS to_column
                        FROM information_schema.table_constraints AS tc
                        JOIN information_schema.key_column_usage AS kcu
                          ON tc.constraint_name = kcu.constraint_name
                         AND tc.table_schema = kcu.table_schema
                        JOIN information_schema.constraint_column_usage AS ccu
                          ON ccu.constraint_name = tc.constraint_name
                         AND ccu.constraint_schema = tc.table_schema
                        WHERE tc.constraint_type = 'FOREIGN KEY'
                          AND tc.table_schema IN ({placeholders})
                        ORDER BY from_schema, from_table, from_column
                        LIMIT 200
                        """,
                        tuple(schemas_filter),
                    )
                else:
                    cur.execute(
                        """
                        SELECT
                            tc.constraint_name,
                            tc.table_schema AS from_schema,
                            tc.table_name AS from_table,
                            kcu.column_name AS from_column,
                            ccu.table_schema AS to_schema,
                            ccu.table_name AS to_table,
                            ccu.column_name AS to_column
                        FROM information_schema.table_constraints AS tc
                        JOIN information_schema.key_column_usage AS kcu
                          ON tc.constraint_name = kcu.constraint_name
                         AND tc.table_schema = kcu.table_schema
                        JOIN information_schema.constraint_column_usage AS ccu
                          ON ccu.constraint_name = tc.constraint_name
                         AND ccu.constraint_schema = tc.table_schema
                        WHERE tc.constraint_type = 'FOREIGN KEY'
                          AND tc.table_schema NOT IN ('pg_catalog', 'information_schema')
                        ORDER BY from_schema, from_table, from_column
                        LIMIT 200
                        """
                    )
                rows = cur.fetchall()
        return [
            {
                "constraint_name": r["constraint_name"],
                "from_table": f"{r['from_schema']}.{r['from_table']}",
                "from_column": r["from_column"],
                "to_table": f"{r['to_schema']}.{r['to_table']}",
                "to_column": r["to_column"],
            }
            for r in rows
        ]
    except Exception:
        # Non-fatal if user lacks constraint introspection grants or connection is unavailable
        return []
    finally:
        if conn is not None:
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
    if "." in full_table_name:
        schema_name, table_name = full_table_name.split(".", 1)
    else:
        schema_name, table_name = "public", full_table_name

    conn = _open_readonly_connection(host, port, database, username, password, sslmode)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {int(query_timeout_ms)}")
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

                ident = _quote_ident(schema_name, table_name)
                cur.execute(f"SELECT COUNT(*) AS cnt FROM {ident}")
                row_count = int(cur.fetchone()["cnt"])

                cur.execute(f"SELECT * FROM {ident} LIMIT %s", (int(preview_limit),))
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
                    "top_values": [],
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


def inspect_postgres_table_columns(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    sslmode: str,
    full_table_name: str,
) -> list[dict[str, Any]]:
    """Lightweight column metadata lookup for a permitted PostgreSQL table (used for FK joins)."""
    if "." in full_table_name:
        schema_name, table_name = full_table_name.split(".", 1)
    else:
        schema_name, table_name = "public", full_table_name
    conn = _open_readonly_connection(host, port, database, username, password, sslmode)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s
                    ORDER BY ordinal_position
                    """,
                    (schema_name, table_name),
                )
                rows = cur.fetchall()
        return [
            {
                "name": r["column_name"],
                "inferred_type": _map_pg_type(r["data_type"]),
                "nullable": r["is_nullable"] == "YES",
                "missing_count": 0,
                "missing_pct": 0.0,
                "distinct_count": 0,
                "sample_values": [],
                "top_values": [],
                "warnings": [],
            }
            for r in rows
        ]
    except Exception:
        return []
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
    params: tuple[Any, ...] | list[Any] | None = None,
) -> dict[str, Any]:
    """Execute a pre-validated SELECT query in a strict READ ONLY transaction."""
    conn = _open_readonly_connection(host, port, database, username, password, sslmode)
    started = time.perf_counter()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(f"SET LOCAL statement_timeout = {int(query_timeout_ms)}")
                wrapped = f"SELECT * FROM ({validated_sql}) AS _insights_subq LIMIT %s"
                exec_params = tuple([*(params or ()), int(max_rows) + 1])
                cur.execute(wrapped, exec_params)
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
