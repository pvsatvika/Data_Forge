import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch
import pandas as pd
import pytest
from fastapi import HTTPException

from app.db.models import QuotaUsageModel
from app.db.session import SessionLocal
from app.security.file_validation import neutralize_csv_cell, neutralize_csv_dataframe
from app.security.quota import enforce_daily_quota


def test_csv_formula_injection_neutralized():
    assert neutralize_csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert neutralize_csv_cell("+1+1") == "'+1+1"
    assert neutralize_csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert neutralize_csv_cell("-1+1") == "'-1+1"
    assert neutralize_csv_cell("\t=1+1") == "'\t=1+1"
    assert neutralize_csv_cell("\r=1+1") == "'\r=1+1"
    # Preserve legitimate negative numbers and normal text
    assert neutralize_csv_cell("-42.5") == "-42.5"
    assert neutralize_csv_cell("normal value") == "normal value"

    df = pd.DataFrame({"notes": ["=SUM(1,2)", "safe"], "amt": [-10.5, 20.0]})
    out = neutralize_csv_dataframe(df)
    assert out["notes"].tolist() == ["'=SUM(1,2)", "safe"]
    assert out["amt"].tolist() == [-10.5, 20.0]


def test_cleaned_csv_download_neutralizes_formulas(user_a_client):
    csv_bytes = b"name,note\n Alice ,=1+1\n Bob ,hello\n"
    up = user_a_client.post("/api/v1/upload", files={"file": ("formula.csv", csv_bytes, "text/csv")})
    assert up.status_code == 201
    ds_id = up.json()["id"]

    mock_ai = json.dumps({
        "dataset_summary": "Trim names",
        "recommendations": [{"column": "name", "operation": "trim_whitespace", "reason": "Trim", "confidence": 0.9, "risk": "low"}],
    })
    with patch("app.api.routes.dataset.GroqClient.is_configured", return_value=True):
        with patch("app.api.routes.dataset.GroqClient.analyze_profile", new_callable=AsyncMock, return_value=mock_ai):
            assert user_a_client.post(f"/api/v1/analyze/{ds_id}").status_code == 200

    plan = user_a_client.post(
        f"/api/v1/plan/{ds_id}",
        json={"selected_transformations": [{"column": "name", "operation": "trim_whitespace", "reason": "Trim", "confidence": 0.9, "risk": "low"}]},
    )
    assert plan.status_code == 201
    plan_id = plan.json()["plan_id"]
    assert user_a_client.post(f"/api/v1/preview/{ds_id}").status_code == 200
    assert user_a_client.post(f"/api/v1/plan/{plan_id}/approve").status_code == 200
    assert user_a_client.post(f"/api/v1/execute/{ds_id}").status_code == 200

    dl = user_a_client.get(f"/api/v1/download/{ds_id}?version=1")
    assert dl.status_code == 200
    assert b"'=1+1" in dl.content


def test_fake_xlsx_magic_bytes_rejected(user_a_client):
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("spoofed.xlsx", b"not a real zip or excel file", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res.status_code == 400
    assert "signature" in res.json()["detail"].lower()


def test_binary_csv_null_bytes_rejected(user_a_client):
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("binary.csv", b"col1,col2\n\x00\x01\x02,bad\n", "text/csv")},
    )
    assert res.status_code == 400
    assert "binary" in res.json()["detail"].lower()


def test_concurrent_quota_enforcement_never_exceeds_limit():
    db = SessionLocal()
    try:
        db.query(QuotaUsageModel).delete()
        db.commit()
    finally:
        db.close()

    def attempt(idx):
        s = SessionLocal()
        try:
            enforce_daily_quota(
                s,
                resource="groq_analyze",
                user_id="concurrent_user",
                client_ip=f"10.0.0.{idx}",
                user_limit=3,
                ip_limit=10,
                global_limit=10,
            )
            return "ok"
        except HTTPException as exc:
            return f"http_{exc.status_code}"
        except Exception as exc:
            # SQLite write-lock contention under threads is expected; never allows > limit
            return f"err_{type(exc).__name__}"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(8)))

    ok_count = results.count("ok")
    assert ok_count <= 3
    assert ok_count >= 1


def test_sql_injection_like_dataset_id_safely_rejected(user_a_client):
    res = user_a_client.get("/api/v1/datasets/ds_1' OR '1'='1")
    assert res.status_code == 404


def test_cors_disallows_untrusted_origin(unauth_client):
    res = unauth_client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert res.headers.get("access-control-allow-origin") != "https://evil.example.com"
    assert res.headers.get("access-control-allow-origin") != "*"
