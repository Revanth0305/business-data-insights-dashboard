import io
from datetime import datetime, timedelta, timezone
from app.services.postgres_connector import PostgresConnectionError


def test_postgres_connection_success_failure_and_query_flow(client, monkeypatch):
    # Failure path: connection refused should not leak password
    def fake_fail(**kwargs):
        raise PostgresConnectionError("PostgreSQL authentication failed. Verify the username and password.")

    monkeypatch.setattr("app.routers.sources.validate_and_discover_tables", fake_fail)
    fail_resp = client.post(
        "/api/sources/postgres",
        json={
            "name": "Prod DB",
            "host": "db.example.internal",
            "port": 5432,
            "database": "analytics",
            "username": "readonly_user",
            "password": "super_secret_password_999",
            "sslmode": "require",
            "allowed_schemas": ["public"],
            "allowed_tables": [],
        },
    )
    assert fail_resp.status_code == 400
    assert "super_secret_password_999" not in fail_resp.text

    # Success path
    def fake_discover(**kwargs):
        return [
            {"schema_name": "public", "table_name": "sales", "full_name": "public.sales", "table_type": "BASE TABLE"}
        ]

    def fake_inspect(**kwargs):
        return {
            "row_count": 2,
            "column_count": 3,
            "columns_metadata": [
                {"name": "region", "inferred_type": "string", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 2, "sample_values": ["West"], "warnings": []},
                {"name": "revenue", "inferred_type": "float", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 2, "sample_values": [1000.0], "warnings": []},
                {"name": "order_date", "inferred_type": "datetime", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 2, "sample_values": ["2026-01-01"], "warnings": []},
            ],
            "preview_rows": [{"region": "West", "revenue": 1000.0, "order_date": "2026-01-01"}],
            "preparation_notes": ["Connected in read-only transaction mode to 'public.sales'."],
        }

    def fake_exec(**kwargs):
        assert "SELECT" in kwargs["validated_sql"].upper()
        return {
            "columns": ["region", "sum_revenue"],
            "rows": [{"region": "West", "sum_revenue": 1000.0}],
            "row_count": 1,
            "truncated": False,
            "execution_ms": 12,
        }

    monkeypatch.setattr("app.routers.sources.validate_and_discover_tables", fake_discover)
    monkeypatch.setattr("app.routers.sources.discover_table_relationships", lambda **kwargs: [])
    monkeypatch.setattr("app.routers.sources.inspect_postgres_table", fake_inspect)
    monkeypatch.setattr("app.services.nl_query_engine.execute_readonly_sql", fake_exec)

    ok_resp = client.post(
        "/api/sources/postgres",
        json={
            "name": "Prod DB",
            "host": "db.example.internal",
            "port": 5432,
            "database": "analytics",
            "username": "readonly_user",
            "password": "super_secret_password_999",
            "sslmode": "require",
            "allowed_schemas": ["public"],
            "allowed_tables": ["public.sales"],
        },
    )
    assert ok_resp.status_code == 201
    pg_src = ok_resp.json()
    assert "pg_password_encrypted" not in pg_src
    assert pg_src["selected_table"] == "public.sales"

    q_resp = client.post(
        "/api/questions/ask",
        json={"source_id": pg_src["id"], "question": "Show top 5 regions by revenue"},
    )
    assert q_resp.status_code == 200
    q_body = q_resp.json()
    assert q_body["status"] == "answered"
    assert "SELECT" in q_body["generated_sql"]
    assert q_body["rows"][0]["region"] == "West"


def test_job_retry_and_retention_cleanup(client):
    # Create a failed job via malformed JSON
    bad_resp = client.post(
        "/api/sources/upload",
        files={"file": ("broken.json", io.BytesIO(b"{bad"), "application/json")},
    )
    job_id = bad_resp.json()["job"]["id"]
    src_id = bad_resp.json()["source"]["id"]
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "failed"

    # Retry succeeds in re-running attempt 2 (still fails on bad JSON, increments attempt_count)
    retry_resp = client.post(f"/api/jobs/{job_id}/retry")
    assert retry_resp.status_code == 200
    job2 = client.get(f"/api/jobs/{job_id}").json()
    assert job2["attempt_count"] == 2

    # Fix file on disk to verify successful retry recovery on attempt 3
    import app.database as db_mod
    from app.models import DataSource

    with db_mod.SessionLocal() as db:
        src = db.get(DataSource, src_id)
        with open(src.file_path, "w", encoding="utf-8") as f:
            f.write('[{"region": "East", "sales": 100}]')

    retry_ok = client.post(f"/api/jobs/{job_id}/retry")
    assert retry_ok.status_code == 200
    job3 = client.get(f"/api/jobs/{job_id}").json()
    assert job3["status"] == "succeeded"
    assert job3["attempt_count"] == 3

    # Verify expired source cleanup
    with db_mod.SessionLocal() as db:
        src = db.get(DataSource, src_id)
        src.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
        db.commit()

    cleanup_resp = client.post("/api/jobs/cleanup")
    assert cleanup_resp.status_code == 200
    assert cleanup_resp.json()["removed_sources"] == 1


def test_pg8000_fallback_adapter_enforces_readonly(monkeypatch):
    from app.services import postgres_connector as pc

    executed_sqls: list[str] = []

    class FakePg8000Cursor:
        def __init__(self):
            self.description = []
            self._rows = []

        def execute(self, sql_str, params=None):
            executed_sqls.append(sql_str)
            if "SELECT 1 AS ok" in sql_str:
                self.description = [("ok",)]
                self._rows = [(1,)]
            elif "information_schema.tables" in sql_str:
                self.description = [("table_schema",), ("table_name",), ("table_type",)]
                self._rows = [("public", "orders", "BASE TABLE")]
            elif "_insights_subq" in sql_str:
                self.description = [("region",), ("total",)]
                self._rows = [("West", 420.0)]
            else:
                self.description = []
                self._rows = []

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return self._rows

        def close(self):
            pass

    class FakePg8000Conn:
        def cursor(self):
            return FakePg8000Cursor()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    import pg8000.dbapi

    monkeypatch.setattr(pc, "_try_import_psycopg", lambda: (None, None))
    monkeypatch.setattr(pg8000.dbapi, "connect", lambda **kwargs: FakePg8000Conn())

    tables = pc.validate_and_discover_tables("db.local", 5432, "app", "ro_user", "pw", "disable", ["public"])
    assert tables == [{"schema_name": "public", "table_name": "orders", "full_name": "public.orders", "table_type": "BASE TABLE"}]
    assert any("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY" in s for s in executed_sqls)

    res = pc.execute_readonly_sql("db.local", 5432, "app", "ro_user", "pw", "disable", "SELECT region, total FROM public.orders")
    assert res["rows"] == [{"region": "West", "total": 420.0}]
    assert any("SET TRANSACTION READ ONLY" in s for s in executed_sqls)


def test_postgres_multitable_fk_join_and_celery_dispatch(client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.sources.validate_and_discover_tables",
        lambda **kwargs: [
            {"schema_name": "public", "table_name": "orders", "full_name": "public.orders", "table_type": "BASE TABLE"},
            {"schema_name": "public", "table_name": "customers", "full_name": "public.customers", "table_type": "BASE TABLE"},
        ],
    )
    monkeypatch.setattr(
        "app.routers.sources.discover_table_relationships",
        lambda **kwargs: [
            {
                "constraint_name": "fk_orders_customer",
                "from_table": "public.orders",
                "from_column": "customer_id",
                "to_table": "public.customers",
                "to_column": "id",
            }
        ],
    )
    monkeypatch.setattr(
        "app.routers.sources.inspect_postgres_table",
        lambda **kwargs: {
            "row_count": 10,
            "column_count": 3,
            "columns_metadata": [
                {"name": "id", "inferred_type": "integer", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 10, "sample_values": [1], "top_values": [], "warnings": []},
                {"name": "customer_id", "inferred_type": "integer", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 5, "sample_values": [1], "top_values": [], "warnings": []},
                {"name": "revenue", "inferred_type": "float", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 10, "sample_values": [500.0], "top_values": [], "warnings": []},
            ],
            "preview_rows": [{"id": 1, "customer_id": 1, "revenue": 500.0}],
            "preparation_notes": ["Connected in read-only mode."],
        },
    )
    monkeypatch.setattr(
        "app.services.nl_query_engine.inspect_postgres_table_columns",
        lambda **kwargs: [
            {"name": "id", "inferred_type": "integer", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 0, "sample_values": [], "top_values": [], "warnings": []},
            {"name": "city", "inferred_type": "string", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 0, "sample_values": [], "top_values": [], "warnings": []},
        ],
    )

    captured_sqls: list[str] = []

    def fake_exec(**kwargs):
        captured_sqls.append(kwargs["validated_sql"])
        if "UNION ALL" in kwargs["validated_sql"]:
            return {
                "columns": ["location", "record_count"],
                "rows": [{"location": "Bangalore", "record_count": 4}, {"location": "Mysore", "record_count": 2}],
                "row_count": 2,
                "truncated": False,
                "execution_ms": 8,
            }
        return {
            "columns": ["city", "sum_revenue"],
            "rows": [{"city": "Bangalore", "sum_revenue": 2500.0}, {"city": "Mysore", "sum_revenue": 1200.0}],
            "row_count": 2,
            "truncated": False,
            "execution_ms": 11,
        }

    monkeypatch.setattr("app.services.nl_query_engine.execute_readonly_sql", fake_exec)

    pg_resp = client.post(
        "/api/sources/postgres",
        json={
            "name": "Orders Warehouse",
            "host": "db.internal",
            "port": 5432,
            "database": "bi",
            "username": "ro",
            "password": "secret",
            "sslmode": "prefer",
            "allowed_schemas": ["public"],
            "allowed_tables": ["public.orders", "public.customers"],
        },
    )
    assert pg_resp.status_code == 201
    pg_src = pg_resp.json()
    assert len(pg_src["pg_relationships"]) == 1

    # Question referencing 'city' from joined public.customers table
    join_q = client.post(
        "/api/questions/ask",
        json={"source_id": pg_src["id"], "question": "Show top 5 city by revenue"},
    )
    assert join_q.status_code == 200
    body = join_q.json()
    assert body["status"] == "answered"
    assert 'INNER JOIN "public"."customers" AS t1' in body["generated_sql"]
    assert body["chart_config"]["chart_type"] == "bar"

    # Multi-location UNION ALL query on PostgreSQL
    loc_q = client.post(
        "/api/questions/ask",
        json={"source_id": pg_src["id"], "question": "How many rows in Bangalore, Mysore in city?"},
    )
    assert loc_q.status_code == 200
    assert loc_q.json()["status"] == "answered"
    assert "UNION ALL" in loc_q.json()["generated_sql"]

    # Verify Celery tasks registration and dispatch path
    from app.workers.celery_app import celery_app
    from app.workers import tasks as tasks_mod

    assert "app.workers.tasks.ingest_file_task" in celery_app.tasks
    assert "app.workers.tasks.refresh_postgres_task" in celery_app.tasks

    class DummyAsyncResult:
        id = "celery-task-xyz"

    monkeypatch.setenv("USE_CELERY", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    monkeypatch.setattr(tasks_mod.refresh_postgres_task, "delay", lambda job_id: DummyAsyncResult())

    ref_resp = client.post(f"/api/sources/{pg_src['id']}/refresh")
    assert ref_resp.status_code == 202
    assert ref_resp.json()["celery_task_id"] == "celery-task-xyz"
    get_settings.cache_clear()


def test_scheduled_backup_and_due_runner(client):
    # Create a workspace backup schedule
    sched_resp = client.post(
        "/api/jobs/schedules",
        json={"name": "Nightly Backup", "job_type": "backup_workspace", "interval_minutes": 60, "enabled": True},
    )
    assert sched_resp.status_code == 201
    sched_id = sched_resp.json()["id"]

    # Trigger immediately
    run_resp = client.post(f"/api/jobs/schedules/{sched_id}/run")
    assert run_resp.status_code == 202
    job = client.get(f"/api/jobs/{run_resp.json()['id']}").json()
    assert job["status"] == "succeeded"

    # Backup artifact appears and downloads cleanly
    backups = client.get("/api/jobs/backups").json()
    assert len(backups) >= 1
    fname = backups[0]["filename"]
    dl = client.get(f"/api/jobs/backups/{fname}")
    assert dl.status_code == 200
    snap = dl.json()
    assert "sources" in snap and "saved_reports" in snap
    assert "pg_password_encrypted" not in dl.text

    # Pause & delete schedule
    patch_resp = client.patch(f"/api/jobs/schedules/{sched_id}", json={"enabled": False})
    assert patch_resp.status_code == 200
    assert patch_resp.json()["enabled"] is False
    assert client.delete(f"/api/jobs/schedules/{sched_id}").status_code == 204


def test_postgres_sql_overview_and_unreachable_fallback(client, monkeypatch):
    from app.services.postgres_connector import PostgresConnectionError

    monkeypatch.setattr(
        "app.routers.sources.validate_and_discover_tables",
        lambda **kwargs: [
            {"schema_name": "public", "table_name": "metrics", "full_name": "public.metrics", "table_type": "BASE TABLE"},
        ],
    )
    monkeypatch.setattr("app.routers.sources.discover_table_relationships", lambda **kwargs: [])
    monkeypatch.setattr(
        "app.routers.sources.inspect_postgres_table",
        lambda **kwargs: {
            "row_count": 5000,
            "column_count": 3,
            "columns_metadata": [
                {"name": "recorded_at", "inferred_type": "datetime", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 4, "sample_values": ["2026-01-01"], "top_values": [], "warnings": []},
                {"name": "region", "inferred_type": "string", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 2, "sample_values": ["West"], "top_values": [], "warnings": []},
                {"name": "amount", "inferred_type": "float", "nullable": False, "missing_count": 0, "missing_pct": 0.0, "distinct_count": 50, "sample_values": [100.0], "top_values": [], "warnings": []},
            ],
            "preview_rows": [{"recorded_at": "2026-01-01", "region": "West", "amount": 100.0}],
            "preparation_notes": ["Connected in read-only mode."],
        },
    )

    pg_resp = client.post(
        "/api/sources/postgres",
        json={
            "name": "Metrics PG",
            "host": "db.internal",
            "port": 5432,
            "database": "bi",
            "username": "ro",
            "password": "secret",
            "sslmode": "prefer",
            "allowed_schemas": ["public"],
            "allowed_tables": ["public.metrics"],
        },
    )
    assert pg_resp.status_code == 201
    pg_id = pg_resp.json()["id"]

    def fake_pg_overview_sql(**kwargs):
        sql = kwargs["validated_sql"]
        if "nn_0" in sql:
            return {"rows": [{"total_rows": 5000, "nn_0": 5000, "nn_1": 5000, "nn_2": 5000}], "columns": ["total_rows"], "row_count": 1, "truncated": False, "execution_ms": 4}
        if "DATE_TRUNC" in sql:
            return {
                "rows": [
                    {"period": "2026-01", "amount": 1000.0, "_cnt": 1200},
                    {"period": "2026-02", "amount": 2500.0, "_cnt": 1300},
                    {"period": "2026-03", "amount": 2400.0, "_cnt": 1250},
                ],
                "columns": ["period", "amount", "_cnt"],
                "row_count": 3,
                "truncated": False,
                "execution_ms": 5,
            }
        if "PERCENTILE_CONT" in sql:
            return {"rows": [{"q1": 50.0, "q3": 150.0, "min_v": -300.0, "max_v": 900.0}], "columns": ["q1", "q3", "min_v", "max_v"], "row_count": 1, "truncated": False, "execution_ms": 4}
        if "hi_cnt" in sql:
            return {"rows": [{"hi_cnt": 3, "lo_cnt": 1}], "columns": ["hi_cnt", "lo_cnt"], "row_count": 1, "truncated": False, "execution_ms": 4}
        return {"rows": [{"label": "West", "val": 3800.0}, {"label": "East", "val": 2100.0}], "columns": ["label", "val"], "row_count": 2, "truncated": False, "execution_ms": 4}

    monkeypatch.setattr("app.services.overview_builder.execute_readonly_sql", fake_pg_overview_sql)

    ov_resp = client.get(f"/api/sources/{pg_id}/overview")
    assert ov_resp.status_code == 200
    ov = ov_resp.json()
    assert ov["total_rows"] == 5000
    titles = [i["title"] for i in ov["auto_insights"]]
    assert any("Outlier(s) in amount" in t for t in titles)
    assert any("Spike" in t for t in titles)

    # Unreachable PostgreSQL gracefully falls back to preview_rows
    def failing_pg_sql(**kwargs):
        raise PostgresConnectionError("Host unreachable")

    monkeypatch.setattr("app.services.overview_builder.execute_readonly_sql", failing_pg_sql)
    fb_resp = client.get(f"/api/sources/{pg_id}/overview")
    assert fb_resp.status_code == 200
    assert fb_resp.json()["total_rows"] == 5000
    assert any("Preview-Sample" in i["title"] for i in fb_resp.json()["auto_insights"])
