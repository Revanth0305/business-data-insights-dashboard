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


def test_nl_filters_multiseries_share_and_multimetric(client):
    csv_data = (
        "order_date,region,product,revenue,units\n"
        "2026-01-10,West,Laptop,2000,2\n"
        "2026-01-15,East,Monitor,500,5\n"
        "2026-02-10,West,Laptop,3500,3\n"
        "2026-02-15,East,Monitor,600,6\n"
        "2026-02-20,South,Keyboard,300,10\n"
    ).encode("utf-8")
    up = client.post(
        "/api/sources/upload",
        files={"file": ("multi.csv", io.BytesIO(csv_data), "text/csv")},
    )
    assert up.status_code == 201
    source_id = up.json()["source"]["id"]

    # Categorical filter
    in_west = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "What is total revenue in West?"},
    ).json()
    assert in_west["status"] == "answered"
    assert in_west["rows"][0]["sum_revenue"] == 5500.0

    # Exclusion filter + numeric threshold
    excl = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Total revenue excluding South where revenue > 1000"},
    ).json()
    assert excl["status"] == "answered"
    assert excl["rows"][0]["sum_revenue"] == 5500.0

    # Multi-series monthly breakdown
    ms = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Monthly revenue by region"},
    ).json()
    assert ms["status"] == "answered"
    assert "West" in ms["columns"] and "East" in ms["columns"]
    assert ms["chart_config"]["chart_type"] == "line"
    assert len(ms["chart_config"]["series"]) >= 2

    # Share of total
    share = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Share of revenue by region"},
    ).json()
    assert share["status"] == "answered"
    assert "share_pct" in share["columns"]
    assert share["chart_config"]["chart_type"] == "pie"

    # Multi-metric breakdown
    mm = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Show revenue and units by region"},
    ).json()
    assert mm["status"] == "answered"
    assert "sum_revenue" in mm["columns"] and "sum_units" in mm["columns"]


def test_row_level_address_substring_search_493_rows(client):
    lines = ["lead_id,company,address,industry"]
    bangalore_count = 0
    for i in range(1, 494):
        if i % 7 == 0:
            addr = f'"{i} 100 Feet Road, Koramangala, Bangalore 560034"'
            bangalore_count += 1
        elif i % 11 == 0:
            addr = f'"{i} MG Road, Indiranagar, Bangalore 560038"'
            bangalore_count += 1
        else:
            addr = f'"{i} Anna Salai, Chennai 600002"'
        lines.append(f"{i},Lead Corp {i},{addr},Software")

    up = client.post(
        "/api/sources/upload",
        files={"file": ("leads_493.csv", io.BytesIO("\n".join(lines).encode("utf-8")), "text/csv")},
    )
    assert up.status_code == 201
    source_id = up.json()["source"]["id"]

    # Exact user-style phrasing referencing address column + hyphenated location
    q1 = client.post(
        "/api/questions/ask",
        json={
            "source_id": source_id,
            "question": "by reading the address column, locate all the Bangalore-situated leads",
        },
    ).json()
    assert q1["status"] == "answered"
    assert q1["row_count"] == bangalore_count
    assert all("Bangalore" in row["address"] for row in q1["rows"])

    # Without naming the address column explicitly
    q2 = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "locate all Bangalore leads"},
    ).json()
    assert q2["status"] == "answered"
    assert q2["row_count"] == bangalore_count

    # Count query with substring filter
    q3 = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "How many leads in address contain Koramangala?"},
    ).json()
    assert q3["status"] == "answered"
    assert q3["rows"][0]["total_rows"] == len([i for i in range(1, 494) if i % 7 == 0])

    # Zero-match search returns truthful 0-row result instead of clarification
    q4 = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "locate all Mars-situated leads in address"},
    ).json()
    assert q4["status"] == "answered"
    assert q4["row_count"] == 0


def test_multi_location_differentiation_and_overview(client):
    lines = ["lead_id,company,address"]
    cities = [
        "12 MG Road, Bangalore 560001",
        "45 Palace Rd, Mysore 570001",
        "8 Station Rd, Dharwad 580001",
        "22 Karwar Rd, Uttar Kannada 581301",
        "90 Main Rd, Bangalore 560038",
        "14 Temple St, Mysore 570002",
    ]
    for idx, addr in enumerate(cities, start=1):
        lines.append(f'{idx},Company {idx},"{addr}"')

    up = client.post(
        "/api/sources/upload",
        files={"file": ("karnataka_leads.csv", io.BytesIO("\n".join(lines).encode("utf-8")), "text/csv")},
    )
    assert up.status_code == 201
    source_id = up.json()["source"]["id"]

    # 1. Explicit multi-location differentiation (including 0-hit Davangere)
    q_multi = client.post(
        "/api/questions/ask",
        json={
            "source_id": source_id,
            "question": "How many leads are in Bangalore, Mysore, Dharwad, Uttar Kannada, Davangere?",
        },
    ).json()
    assert q_multi["status"] == "answered"
    counts = {r["location"]: r["record_count"] for r in q_multi["rows"]}
    assert counts["Bangalore"] == 2
    assert counts["Mysore"] == 2
    assert counts["Dharwad"] == 1
    assert counts["Uttar Kannada"] == 1
    assert counts["Davangere"] == 0
    assert q_multi["chart_config"]["chart_type"] == "bar"

    # 2. Automatic location extraction from address column
    q_auto = client.post(
        "/api/questions/ask",
        json={"source_id": source_id, "question": "Differentiate leads according to their location"},
    ).json()
    assert q_auto["status"] == "answered"
    assert q_auto["chart_config"]["chart_type"] == "bar"
    auto_locs = {r["location"]: r["record_count"] for r in q_auto["rows"]}
    assert auto_locs["Bangalore"] == 2
    assert auto_locs["Mysore"] == 2

    # 3. Overview endpoint returns real BI chart and breakdown
    ov = client.get(f"/api/sources/{source_id}/overview")
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["total_rows"] == 6
    assert ov_data["completeness_pct"] == 100.0
    assert ov_data["primary_chart"] is not None
    assert len(ov_data["breakdown_items"]) >= 3


def test_demo_catalog_auto_insights_lineage_and_briefing(client) -> None:
    # 1. Demo catalog lists 3 curated datasets
    catalog_resp = client.get("/api/sources/demos/catalog")
    assert catalog_resp.status_code == 200
    catalog = catalog_resp.json()
    keys = {item["key"] for item in catalog}
    assert {"karnataka_leads", "saas_revenue", "ecommerce_orders"}.issubset(keys)

    # 2. 1-click load demo dataset (background task completes within TestClient request)
    load_resp = client.post("/api/sources/demo/karnataka_leads")
    assert load_resp.status_code == 201
    demo_id = load_resp.json()["source"]["id"]
    src_resp = client.get(f"/api/sources/{demo_id}")
    assert src_resp.status_code == 200
    assert src_resp.json()["status"] == "ready"
    assert src_resp.json()["row_count"] == 120

    # 3. Overview returns deterministic auto_insights + cross-filter breakdown metadata
    ov_resp = client.get(f"/api/sources/{demo_id}/overview")
    assert ov_resp.status_code == 200
    ov = ov_resp.json()
    assert ov["breakdown_column"] is not None
    assert ov["breakdown_mode"] in ("eq", "contains")
    assert isinstance(ov["auto_insights"], list)
    assert len(ov["auto_insights"]) >= 1

    # 4. Ask a question -> verifiable Show Your Math lineage badge is populated
    ask_resp = client.post(
        "/api/questions/ask",
        json={"source_id": demo_id, "question": "locate all Bangalore leads"},
    )
    assert ask_resp.status_code == 200
    q = ask_resp.json()
    assert q["lineage"] is not None
    assert q["lineage"]["rows_scanned"] == 120
    assert q["lineage"]["rows_returned"] >= 1
    assert q["lineage"]["engine"]

    # 5. Save report, pin to Executive Board, and export HTML briefing
    save_resp = client.post(
        "/api/reports",
        json={"question_id": q["id"], "title": "Bangalore Leads Q4 Check"},
    )
    assert save_resp.status_code == 201
    report_id = save_resp.json()["id"]
    assert save_resp.json()["is_pinned"] is False

    pin_resp = client.patch(
        f"/api/reports/{report_id}/pin",
        json={"is_pinned": True},
    )
    assert pin_resp.status_code == 200
    assert pin_resp.json()["is_pinned"] is True

    briefing_resp = client.get("/api/reports/briefing/export")
    assert briefing_resp.status_code == 200
    assert "text/html" in briefing_resp.headers.get("content-type", "")
    assert "Bangalore Leads Q4 Check" in briefing_resp.text


def test_sliced_overview_sparklines_and_full_anomaly_detection(client) -> None:
    # 1. Cross-filtered overview on demo dataset updates KPIs & returns real sparklines/health_bars
    load_resp = client.post("/api/sources/demo/karnataka_leads")
    assert load_resp.status_code == 201
    demo_id = load_resp.json()["source"]["id"]

    full_ov = client.get(f"/api/sources/{demo_id}/overview").json()
    assert full_ov["total_rows"] == 120
    assert len(full_ov["health_bars"]) >= 6
    assert len(full_ov["kpi_sparklines"].get("records", [])) >= 2

    sliced_ov = client.get(
        f"/api/sources/{demo_id}/overview",
        params={"filter_col": "address", "filter_val": "Bangalore", "filter_mode": "contains"},
    )
    assert sliced_ov.status_code == 200
    sdata = sliced_ov.json()
    assert sdata["total_rows"] == 60
    assert "Bangalore" in (sdata["active_filter"] or "")

    # 2. Historical spike (not latest month) + two-sided IQR outliers on 2nd numeric column
    anomaly_csv = "\n".join([
        "tx_date,segment,revenue,margin",
        "2026-01-10,Core,100,20",
        "2026-02-10,Core,350,21",
        "2026-03-10,Core,340,22",
        "2026-04-10,Core,345,20",
        "2026-05-10,Core,342,19",
        "2026-06-10,Core,348,21",
        "2026-07-10,Core,346,20",
        "2026-08-10,Core,349,-450",
        "2026-09-10,Core,351,980",
        "2026-10-10,Core,350,22",
    ]).encode("utf-8")
    up = client.post(
        "/api/sources/upload",
        files={"file": ("anomalies.csv", io.BytesIO(anomaly_csv), "text/csv")},
    )
    assert up.status_code == 201
    anom_id = up.json()["source"]["id"]

    aov = client.get(f"/api/sources/{anom_id}/overview")
    assert aov.status_code == 200
    titles = [i["title"] for i in aov.json()["auto_insights"]]
    details = " ".join(i["detail"] for i in aov.json()["auto_insights"])
    assert any("Peak Historical Spike" in t for t in titles)
    assert any("Outlier(s) in margin" in t for t in titles)
    assert "1 high" in details and "1 low" in details
