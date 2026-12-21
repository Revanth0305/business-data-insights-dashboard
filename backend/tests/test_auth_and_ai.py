import io


def test_auth_isolation_and_shared_reports(client, monkeypatch):
    # Enable strict auth mode for this test
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    from app.config import get_settings
    get_settings.cache_clear()

    # Unauthenticated request is rejected with 401
    assert client.get("/api/sources").status_code == 401

    # Register Alice
    reg_a = client.post(
        "/api/auth/register",
        json={"email": "alice@example.com", "full_name": "Alice", "password": "password123"},
    )
    assert reg_a.status_code == 201
    hdr_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}

    # Register Bob
    reg_b = client.post(
        "/api/auth/register",
        json={"email": "bob@example.com", "full_name": "Bob", "password": "password123"},
    )
    assert reg_b.status_code == 201
    hdr_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

    # Alice uploads a CSV and saves a private report
    csv_data = b"region,revenue\nWest,1000\nEast,500\n"
    up = client.post(
        "/api/sources/upload",
        headers=hdr_a,
        files={"file": ("alice.csv", io.BytesIO(csv_data), "text/csv")},
    )
    assert up.status_code == 201
    src_id = up.json()["source"]["id"]

    # Bob cannot read Alice's private source
    assert client.get(f"/api/sources/{src_id}", headers=hdr_b).status_code == 403
    assert len(client.get("/api/sources", headers=hdr_b).json()) == 0

    q = client.post(
        "/api/questions/ask",
        headers=hdr_a,
        json={"source_id": src_id, "question": "Show top 5 region by revenue"},
    ).json()
    rep = client.post(
        "/api/reports",
        headers=hdr_a,
        json={"title": "Alice Private Report", "question_id": q["id"], "visibility": "private"},
    )
    assert rep.status_code == 201
    rep_id = rep.json()["id"]

    # Bob cannot see Alice's private report
    assert client.get(f"/api/reports/{rep_id}", headers=hdr_b).status_code == 403

    # Alice shares the report with the team
    share = client.patch(
        f"/api/reports/{rep_id}/visibility",
        headers=hdr_a,
        json={"visibility": "shared"},
    )
    assert share.status_code == 200
    assert share.json()["visibility"] == "shared"

    # Now Bob can view and export the shared report, but still cannot delete it
    assert client.get(f"/api/reports/{rep_id}", headers=hdr_b).status_code == 200
    assert client.delete(f"/api/reports/{rep_id}", headers=hdr_b).status_code == 403
    get_settings.cache_clear()


def test_ai_status_and_structured_file_plan_fallback(client, monkeypatch):
    status_resp = client.get("/api/assistant/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["available"] is False

    csv_data = b"region,segment,revenue\nWest,Enterprise,1200\nEast,SMB,400\nWest,SMB,300\n"
    up = client.post(
        "/api/sources/upload",
        files={"file": ("ai_test.csv", io.BytesIO(csv_data), "text/csv")},
    )
    src_id = up.json()["source"]["id"]

    # Mock LLM structured query plan for an unrecognized phrasing
    monkeypatch.setattr(
        "app.services.nl_query_engine.generate_file_query_plan_with_llm",
        lambda q, cols: {
            "filters": [{"column": "region", "op": "eq", "value": "West"}],
            "group_by": "segment",
            "metric": "revenue",
            "agg": "sum",
            "sort": "desc",
            "limit": 10,
        },
    )

    q = client.post(
        "/api/questions/ask",
        json={
            "source_id": src_id,
            "question": "Slice western territory performance",
            "use_ai_assistant": True,
        },
    )
    assert q.status_code == 200
    body = q.json()
    assert body["status"] == "answered"
    assert "AI Structured Plan" in body["generated_sql"]
    assert body["rows"][0]["segment"] == "Enterprise"
    assert body["rows"][0]["sum_revenue"] == 1200.0
