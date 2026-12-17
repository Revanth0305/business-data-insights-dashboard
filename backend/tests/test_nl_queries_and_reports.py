import io


def _upload_sample_sales(client) -> str:
    csv_data = (
        "order_date,region,product,revenue\n"
        "2026-01-10,West,Laptop,2000\n"
        "2026-01-15,East,Monitor,500\n"
        "2026-02-10,West,Laptop,3500\n"
        "2026-02-15,East,Monitor,600\n"
        "2026-02-20,South,Keyboard,300\n"
        "2026-03-05,West,Mouse,150\n"
    ).encode("utf-8")
    resp = client.post(
        "/api/sources/upload",
        files={"file": ("sales.csv", io.BytesIO(csv_data), "text/csv")},
    )
    assert resp.status_code == 201
    return resp.json()["source"]["id"]


def test_nl_questions_monthly_growth_top_missing_and_ambiguous(client):
    source_id = _upload_sample_sales(client)

    # 1. Monthly trend
    monthly = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "What were monthly sales over the past year?"},
    )
    assert monthly.status_code == 200
    m_body = monthly.json()
    assert m_body["status"] == "answered"
    assert m_body["row_count"] == 3
    assert m_body["chart_config"]["chart_type"] == "line"

    # 2. Largest increase
    growth = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Which region had the largest increase?"},
    )
    assert growth.status_code == 200
    g_body = growth.json()
    assert g_body["status"] == "answered"
    assert g_body["chart_config"]["chart_type"] == "bar"

    # 3. Top ten products by revenue
    top_q = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Show the top ten products by revenue."},
    )
    assert top_q.status_code == 200
    t_body = top_q.json()
    assert t_body["status"] == "answered"
    assert t_body["rows"][0]["product"] == "Laptop"
    assert t_body["rows"][0]["sum_revenue"] == 5500.0

    # 4. Insufficient data when topic is missing
    missing_q = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "What is the customer churn rate?"},
    )
    assert missing_q.status_code == 200
    assert missing_q.json()["status"] == "insufficient_data"

    # 5. Ambiguous question asks for clarification
    ambig_q = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Tell me something interesting"},
    )
    assert ambig_q.status_code == 200
    assert ambig_q.json()["status"] == "clarification_needed"
    assert ambig_q.json()["clarification_prompt"]

    # 6. Save & export report (CSV + JSON)
    rep_resp = client.post(
        "/api/reports",
        json={"title": "Top Products Report", "description": "Q1 snapshot", "question_id": t_body["id"]},
    )
    assert rep_resp.status_code == 201
    rep_id = rep_resp.json()["id"]

    csv_export = client.get(f"/api/reports/{rep_id}/export?format=csv")
    assert csv_export.status_code == 200
    assert "Laptop" in csv_export.text

    json_export = client.get(f"/api/reports/{rep_id}/export?format=json")
    assert json_export.status_code == 200
    assert json_export.json()["title"] == "Top Products Report"
