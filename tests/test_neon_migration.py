import json
from unittest.mock import AsyncMock, patch
import pytest
from sqlalchemy.exc import OperationalError

from app.config.settings import settings
from app.db.session import normalize_database_url, run_with_db_retry, SessionLocal
from app.db.models import QuotaUsageModel
from app.security.quota import limiter
from app.ai.client import GroqClientError


def test_normalize_database_url_preserves_ssl_and_channel_binding():
    raw = "postgresql://user:pass@ep-x-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    norm = normalize_database_url(raw)
    assert norm.startswith("postgresql+psycopg://")
    assert "sslmode=require" in norm
    assert "channel_binding=require" in norm

    legacy = "postgres://user:pass@host/neondb?sslmode=require"
    assert normalize_database_url(legacy).startswith("postgresql+psycopg://")


def test_db_retry_recovers_from_transient_operational_error():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        return "ok"

    assert run_with_db_retry(flaky, max_attempts=3, base_delay=0.01) == "ok"
    assert calls["n"] == 3


def test_db_retry_does_not_retry_quota_error():
    calls = {"n": 0}

    def quota_fail():
        calls["n"] += 1
        raise OperationalError("SELECT 1", {}, Exception("402 quota exceeded"))

    with pytest.raises(OperationalError):
        run_with_db_retry(quota_fail, max_attempts=3, base_delay=0.01)
    assert calls["n"] == 1


def test_durable_daily_quota_enforced_per_user_and_global(user_a_client, user_b_client, monkeypatch):
    # Clear any prior quota rows for isolation
    db = SessionLocal()
    try:
        db.query(QuotaUsageModel).delete()
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(settings, "UPLOAD_USER_DAILY_LIMIT", 1)
    monkeypatch.setattr(settings, "UPLOAD_IP_DAILY_LIMIT", 10)
    monkeypatch.setattr(settings, "UPLOAD_GLOBAL_DAILY_LIMIT", 2)

    # User A first upload succeeds
    r1 = user_a_client.post("/api/v1/upload", files={"file": ("a1.csv", b"a,b\n1,2\n", "text/csv")})
    assert r1.status_code == 201

    # User A second upload blocked by durable user daily quota (429)
    r2 = user_a_client.post("/api/v1/upload", files={"file": ("a2.csv", b"a,b\n1,2\n", "text/csv")})
    assert r2.status_code == 429
    assert "user quota" in r2.json()["detail"].lower()

    # User B first upload succeeds (hits global cap of 2)
    r3 = user_b_client.post("/api/v1/upload", files={"file": ("b1.csv", b"a,b\n1,2\n", "text/csv")})
    assert r3.status_code == 201

    # User B fails global cap even if user limit raised
    monkeypatch.setattr(settings, "UPLOAD_USER_DAILY_LIMIT", 5)
    r4 = user_b_client.post("/api/v1/upload", files={"file": ("b2.csv", b"a,b\n1,2\n", "text/csv")})
    assert r4.status_code == 429
    assert "global quota" in r4.json()["detail"].lower()


def test_groq_rate_limit_returns_429(user_a_client):
    db = SessionLocal()
    try:
        db.query(QuotaUsageModel).delete()
        db.commit()
    finally:
        db.close()

    up = user_a_client.post("/api/v1/upload", files={"file": ("rl.csv", b"a,b\n1,2\n", "text/csv")})
    assert up.status_code == 201
    ds_id = up.json()["id"]

    with patch("app.api.routes.dataset.GroqClient.is_configured", return_value=True):
        with patch(
            "app.api.routes.dataset.GroqClient.analyze_profile",
            new_callable=AsyncMock,
            side_effect=GroqClientError("Groq API rate limit exceeded. Please retry shortly."),
        ):
            res = user_a_client.post(f"/api/v1/analyze/{ds_id}")
    assert res.status_code == 429
    assert "rate limit" in res.json()["detail"].lower()


def test_upload_exceeding_max_size_rejected(user_a_client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 0)
    res = user_a_client.post("/api/v1/upload", files={"file": ("big.csv", b"a,b\n1,2\n", "text/csv")})
    assert res.status_code == 413


def test_download_sanitizes_content_disposition_quotes(user_a_client):
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ('weird"name.csv', b"a,b\n1,2\n", "text/csv")},
    )
    assert res.status_code == 201
    ds_id = res.json()["id"]

    dl = user_a_client.get(f"/api/v1/download/{ds_id}")
    assert dl.status_code == 200
    cd = dl.headers.get("content-disposition", "")
    assert "filename=" in cd
    assert "\r" not in cd and "\n" not in cd


def test_environment_isolation_no_supabase_settings_present():
    for removed in (
        "SUPABASE_URL",
        "SUPABASE_JWT_SECRET",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SUPABASE_AUDIENCE",
        "SUPABASE_STORAGE_BUCKET",
    ):
        assert not hasattr(settings, removed), f"Obsolete setting still present: {removed}"


def test_slowapi_burst_limit_returns_429(user_a_client, monkeypatch):
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    db = SessionLocal()
    try:
        db.query(QuotaUsageModel).delete()
        db.commit()
    finally:
        db.close()

    statuses = []
    for i in range(12):
        r = user_a_client.post(
            "/api/v1/upload",
            files={"file": (f"burst_{i}.csv", b"a,b\n1,2\n", "text/csv")},
        )
        statuses.append(r.status_code)
    assert 429 in statuses
