import io
import json
from pathlib import Path
import openpyxl


def test_csv_upload_inspection_and_delete(client):
    csv_data = (
        "order_date,region,product,revenue\n"
        "2026-01-15,West,Widget A,1200.50\n"
        "2026-02-10,East,Widget B,850.00\n"
        "2026-02-20,West,,\n"
    ).encode("utf-8")

    resp = client.post(
        "/api/sources/upload",
        files={"file": ("../../sales_2026.csv", io.BytesIO(csv_data), "text/csv")},
        data={"name": "Sales 2026"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["source"]["status"] == "pending"
    assert body["job"]["status"] == "queued"

    src = client.get(f"/api/sources/{body['source']['id']}").json()
    job = client.get(f"/api/jobs/{body['job']['id']}").json()

    assert src["name"] == "Sales 2026"
    assert src["source_type"] == "csv"
    assert src["status"] == "ready"
    assert src["row_count"] == 3
    assert src["column_count"] == 4
    assert job["status"] == "succeeded"
    # Verify filename sanitization prevented path traversal
    assert ".." not in (src["original_filename"] or "")

    col_map = {c["name"]: c for c in src["columns_metadata"]}
    assert col_map["order_date"]["inferred_type"] == "datetime"
    assert col_map["revenue"]["inferred_type"] == "float"
    assert col_map["revenue"]["missing_count"] == 1

    # Delete removes source
    del_resp = client.delete(f"/api/sources/{src['id']}")
    assert del_resp.status_code == 204
    assert client.get(f"/api/sources/{src['id']}").status_code == 404


def test_excel_and_nested_json_uploads(client):
    # Excel upload
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["region", "units", "revenue"])
    ws.append(["North", 10, 500])
    ws.append(["South", 20, 1100])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    xlsx_resp = client.post(
        "/api/sources/upload",
        files={
            "file": (
                "quarterly.xlsx",
                buf,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert xlsx_resp.status_code == 201
    xlsx_src = client.get(f"/api/sources/{xlsx_resp.json()['source']['id']}").json()
    assert xlsx_src["status"] == "ready"
    assert xlsx_src["row_count"] == 2

    # Nested JSON upload
    nested_payload = [
        {"id": 1, "customer": {"region": "EMEA", "tier": "Enterprise"}, "amount": 400},
        {"id": 2, "customer": {"region": "NA", "tier": "SMB"}, "amount": 250},
    ]
    json_resp = client.post(
        "/api/sources/upload",
        files={"file": ("orders.json", io.BytesIO(json.dumps(nested_payload).encode()), "application/json")},
    )
    assert json_resp.status_code == 201
    src = client.get(f"/api/sources/{json_resp.json()['source']['id']}").json()
    assert src["status"] == "ready"
    col_names = [c["name"] for c in src["columns_metadata"]]
    assert "customer.region" in col_names
    assert any("Flattened nested JSON" in n for n in src["preparation_notes"])


def test_invalid_empty_and_oversized_files(client):
    # Unsupported extension
    bad_ext = client.post(
        "/api/sources/upload",
        files={"file": ("script.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
    )
    assert bad_ext.status_code == 400
    assert "Unsupported file format" in bad_ext.json()["detail"]

    # Empty file
    empty_resp = client.post(
        "/api/sources/upload",
        files={"file": ("empty.csv", io.BytesIO(b""), "text/csv")},
    )
    assert empty_resp.status_code == 400

    # Oversized (> 1 MB in test fixture)
    oversized = b"a,b\n" + (b"1,2\n" * 400_000)
    big_resp = client.post(
        "/api/sources/upload",
        files={"file": ("huge.csv", io.BytesIO(oversized), "text/csv")},
    )
    assert big_resp.status_code == 413

    # Malformed JSON triggers failed job & failed source state with clear explanation
    bad_json = client.post(
        "/api/sources/upload",
        files={"file": ("broken.json", io.BytesIO(b"{not valid json"), "application/json")},
    )
    assert bad_json.status_code == 201
    body = bad_json.json()
    src = client.get(f"/api/sources/{body['source']['id']}").json()
    job = client.get(f"/api/jobs/{body['job']['id']}").json()
    assert src["status"] == "failed"
    assert job["status"] == "failed"
    assert "Invalid JSON syntax" in (job["error_message"] or "")


def test_messy_csv_currency_headers_and_semicolon_delimiters(client):
    messy_csv = (
        "Quarterly Business Export;;;\n"
        ";;;\n"
        "order_date;region;revenue;notes\n"
        "2026-01-10; West ;$1,200.50;N/A\n"
        "2026-01-15;East;($200.00);Refund\n"
        "2026-02-10;West;$800.00;-\n"
    ).encode("utf-8-sig")

    resp = client.post(
        "/api/sources/upload",
        files={"file": ("messy_export.csv", io.BytesIO(messy_csv), "text/csv")},
    )
    assert resp.status_code == 201
    src = client.get(f"/api/sources/{resp.json()['source']['id']}").json()
    assert src["status"] == "ready"
    assert src["row_count"] == 3
    col_map = {c["name"]: c for c in src["columns_metadata"]}
    assert col_map["revenue"]["inferred_type"] == "float"
    assert col_map["order_date"]["inferred_type"] == "datetime"
    assert col_map["notes"]["missing_count"] == 2
    assert "West" in col_map["region"]["top_values"]
    assert any("Detected ';'" in n for n in src["preparation_notes"])
    assert any("Parsed formatted numbers/currency" in n for n in src["preparation_notes"])

    # Verify numeric query works seamlessly on parsed currency column
    q = client.post(
        "/api/questions/ask",
        json={"source_id": src["id"], "question": "What is total revenue in West?"},
    )
    assert q.status_code == 200
    assert q.json()["status"] == "answered"
    assert q.json()["rows"][0]["sum_revenue"] == 2000.5

    # Verify cleaned dataset CSV export returns normalized headers & numeric values
    cleaned_csv = client.get(f"/api/sources/{src['id']}/export-cleaned")
    assert cleaned_csv.status_code == 200
    assert "order_date,region,revenue,notes" in cleaned_csv.text
    assert "1200.5" in cleaned_csv.text
    assert "-200.0" in cleaned_csv.text


def test_custom_preparation_rules_and_cleaned_export(client):
    raw_csv = (
        "addr,region,revenue,noise\n"
        "\"12 MG Rd, Bangalore\",West,500,x\n"
        "\"12 MG Rd, Bangalore\",West,500,x\n"
        "\"45 Palace Rd, Mysore\",,300,y\n"
    ).encode("utf-8")

    up = client.post(
        "/api/sources/upload",
        files={"file": ("leads_raw.csv", io.BytesIO(raw_csv), "text/csv")},
    )
    assert up.status_code == 201
    src_id = up.json()["source"]["id"]

    # Reject dropping all columns
    bad_rules = client.post(
        f"/api/sources/{src_id}/preparation-rules",
        json={"drop_columns": ["addr", "region", "revenue", "noise"], "rename_columns": {}, "fill_missing": {}, "deduplicate": False},
    )
    assert bad_rules.status_code == 400

    # Apply valid non-destructive rules
    ok_rules = client.post(
        f"/api/sources/{src_id}/preparation-rules",
        json={
            "drop_columns": ["noise"],
            "rename_columns": {"addr": "address"},
            "fill_missing": {"region": "Unknown"},
            "deduplicate": True,
        },
    )
    assert ok_rules.status_code == 200
    updated = ok_rules.json()
    assert updated["row_count"] == 2
    assert updated["column_count"] == 3
    col_names = [c["name"] for c in updated["columns_metadata"]]
    assert col_names == ["address", "region", "revenue"]
    assert any("Renamed column(s)" in n for n in updated["preparation_notes"])
    assert any("Removed 1 duplicate" in n for n in updated["preparation_notes"])

    # Query works against renamed column
    q = client.post(
        "/api/questions/ask",
        json={"source_id": src_id, "question": "Locate all Bangalore rows in address"},
    )
    assert q.status_code == 200
    assert q.json()["row_count"] == 1

    # Exported cleaned CSV reflects all custom rules
    cleaned = client.get(f"/api/sources/{src_id}/export-cleaned")
    assert cleaned.status_code == 200
    assert "address,region,revenue" in cleaned.text
    assert "Unknown" in cleaned.text
    assert "noise" not in cleaned.text
