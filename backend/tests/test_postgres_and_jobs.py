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
