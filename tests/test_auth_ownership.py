import time
import json
import hashlib
from unittest.mock import patch, AsyncMock
import jwt
from cryptography.hazmat.primitives.asymmetric import ed25519, ec

from app.config.settings import settings
from app.db.session import SessionLocal
from app.db.models import DatasetModel
from tests.conftest import (
    make_test_jwt,
    TEST_ED25519_PRIVATE_KEY,
    TEST_ISSUER,
    TEST_AUDIENCE,
)


def test_unauthenticated_request_rejected(unauth_client):
    """Unauthenticated requests are rejected with HTTP 401."""
    response = unauth_client.get("/api/v1/datasets")
    assert response.status_code == 401
    assert "authentication credentials required" in response.json()["detail"].lower()


def test_valid_eddsa_jwks_jwt_accepted(unauth_client):
    """Valid signed EdDSA JWT with matching issuer, audience, exp, and sub is accepted."""
    token = make_test_jwt("user_eddsa_789", "eddsa@example.com")
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_forged_eddsa_jwt_rejected(unauth_client):
    """EdDSA JWT signed with an unknown private key is rejected with HTTP 401."""
    attacker_key = ed25519.Ed25519PrivateKey.generate()
    forged = make_test_jwt("attacker_id", private_key=attacker_key)
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {forged}"})
    assert response.status_code == 401


def test_unsupported_algorithm_hs256_rejected(unauth_client):
    """Legacy HS256 tokens are rejected (only EdDSA is permitted)."""
    token = jwt.encode(
        {"sub": "user_hs256", "iss": TEST_ISSUER, "aud": TEST_AUDIENCE, "exp": int(time.time()) + 600},
        "a_secret_key_that_is_at_least_32_bytes_long!!",
        algorithm="HS256",
        headers={"kid": "legacy-kid"},
    )
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "algorithm" in response.json()["detail"].lower()


def test_unsupported_algorithm_es256_rejected(unauth_client):
    """ES256 tokens are rejected under strict EdDSA-only Neon Better Auth verification."""
    ec_priv = ec.generate_private_key(ec.SECP256R1())
    token = jwt.encode(
        {"sub": "user_ec", "iss": TEST_ISSUER, "aud": TEST_AUDIENCE, "exp": int(time.time()) + 600},
        ec_priv,
        algorithm="ES256",
        headers={"kid": "ec-kid"},
    )
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "algorithm" in response.json()["detail"].lower()


def test_expired_jwt_rejected(unauth_client):
    """Expired EdDSA JWT is rejected with HTTP 401."""
    expired = make_test_jwt("user_exp_123", exp=int(time.time()) - 3600)
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {expired}"})
    assert response.status_code == 401
    assert "expired" in response.json()["detail"].lower()


def test_wrong_audience_jwt_rejected(unauth_client):
    """EdDSA JWT with wrong audience is rejected with HTTP 401."""
    token = make_test_jwt("user_wrong_aud", aud="https://wrong-audience.example")
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "invalid audience" in response.json()["detail"].lower()


def test_wrong_issuer_jwt_rejected(unauth_client):
    """EdDSA JWT with wrong issuer is rejected with HTTP 401."""
    token = make_test_jwt("user_wrong_iss", iss="https://forged-issuer.example")
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "invalid issuer" in response.json()["detail"].lower()


def test_missing_sub_claim_rejected(unauth_client):
    """EdDSA JWT missing the 'sub' claim is rejected with HTTP 401."""
    token = make_test_jwt(include_sub=False)
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_missing_kid_header_rejected(unauth_client):
    """EdDSA JWT missing the 'kid' header is rejected with HTTP 401."""
    token = make_test_jwt("user_no_kid", kid="")
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_fail_closed_when_jwks_unconfigured(unauth_client, monkeypatch):
    """Server fails closed (401) when NEON_JWKS_URL is missing."""
    token = make_test_jwt("user_valid")
    monkeypatch.setattr(settings, "NEON_JWKS_URL", "")
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "not fully configured" in response.json()["detail"].lower()


def test_fail_closed_when_issuer_unconfigured(unauth_client, monkeypatch):
    """Server fails closed (401) when NEON_AUTH_ISSUER is missing."""
    token = make_test_jwt("user_valid")
    monkeypatch.setattr(settings, "NEON_AUTH_ISSUER", "")
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "not fully configured" in response.json()["detail"].lower()


def test_fail_closed_when_audience_unconfigured(unauth_client, monkeypatch):
    """Server fails closed (401) when NEON_AUTH_AUDIENCE is missing."""
    token = make_test_jwt("user_valid")
    monkeypatch.setattr(settings, "NEON_AUTH_AUDIENCE", "")
    response = unauth_client.get("/api/v1/datasets", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "not fully configured" in response.json()["detail"].lower()


def test_unowned_dataset_rejected_no_auto_adoption(user_a_client):
    """
    Unowned datasets (empty/missing owner_id) are strictly rejected with HTTP 404
    and NEVER automatically adopted in any authenticated environment.
    """
    from datetime import datetime
    ds_id = "ds_unowned_test_001"
    db = SessionLocal()
    try:
        existing = db.query(DatasetModel).filter(DatasetModel.id == ds_id).first()
        if not existing:
            db.add(
                DatasetModel(
                    id=ds_id,
                    owner_id="",
                    original_filename="unowned.csv",
                    file_type=".csv",
                    file_size=10,
                    sha256=hashlib.sha256(b"a,b\n1,2\n").hexdigest(),
                    storage_path=f"datasets/{ds_id}/original/unowned.csv",
                    upload_timestamp=datetime.utcnow(),
                    status="uploaded",
                    profile_status="pending",
                    current_version=0,
                )
            )
            db.commit()
    finally:
        db.close()

    resp = user_a_client.get(f"/api/v1/datasets/{ds_id}")
    assert resp.status_code == 404

    db = SessionLocal()
    try:
        refreshed = db.query(DatasetModel).filter(DatasetModel.id == ds_id).first()
        assert refreshed is not None
        assert refreshed.owner_id == ""  # Never adopted by User A
    finally:
        db.close()


def test_user_a_creates_and_accesses_dataset(user_a_client):
    """Authenticated User A can upload and access their own dataset."""
    csv_content = b"col1,col2\nval1,val2\n"
    upload_resp = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("usera_data.csv", csv_content, "text/csv")},
    )
    assert upload_resp.status_code == 201
    dataset_data = upload_resp.json()
    dataset_id = dataset_data["id"]
    assert dataset_data["owner_id"] == "user_a_111"

    get_resp = user_a_client.get(f"/api/v1/datasets/{dataset_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == dataset_id
    assert get_resp.json()["owner_id"] == "user_a_111"


def test_user_b_cannot_access_user_a_dataset(user_a_client, user_b_client):
    """User B cannot fetch metadata for User A's dataset."""
    upload_resp = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("usera_private.csv", b"id,name\n1,Alpha\n", "text/csv")},
    )
    assert upload_resp.status_code == 201
    ds_id = upload_resp.json()["id"]

    user_b_resp = user_b_client.get(f"/api/v1/datasets/{ds_id}")
    assert user_b_resp.status_code == 404
    assert "not found" in user_b_resp.json()["detail"].lower()


def test_dataset_listing_isolation(user_a_client, user_b_client):
    """User B's dataset does not appear in User A's dataset list."""
    upload_b = user_b_client.post(
        "/api/v1/upload",
        files={"file": ("userb_private.csv", b"x,y\n10,20\n", "text/csv")},
    )
    assert upload_b.status_code == 201
    ds_b_id = upload_b.json()["id"]

    list_a = user_a_client.get("/api/v1/datasets")
    assert list_a.status_code == 200
    assert ds_b_id not in [d["id"] for d in list_a.json()]


def test_dataset_specific_endpoints_reject_cross_user_access(user_a_client, user_b_client):
    """All dataset-specific and related-resource endpoints reject cross-user access."""
    upload_resp = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("usera_ops.csv", b"id,value\n1,100\n2,200\n", "text/csv")},
    )
    assert upload_resp.status_code == 201
    ds_id = upload_resp.json()["id"]

    mock_ai_json = json.dumps({
        "dataset_summary": "Summary",
        "recommendations": [{"column": "id", "operation": "trim_whitespace", "reason": "Clean", "confidence": 0.9, "risk": "low"}],
    })
    with patch("app.api.routes.dataset.GroqClient.is_configured", return_value=True):
        with patch("app.api.routes.dataset.GroqClient.analyze_profile", new_callable=AsyncMock) as mock_analyze:
            mock_analyze.return_value = mock_ai_json
            assert user_a_client.post(f"/api/v1/analyze/{ds_id}").status_code == 200

    plan_resp = user_a_client.post(
        f"/api/v1/plan/{ds_id}",
        json={"selected_transformations": [{"column": "id", "operation": "trim_whitespace", "reason": "Clean", "confidence": 0.9, "risk": "low"}]},
    )
    assert plan_resp.status_code == 201
    plan_id = plan_resp.json()["plan_id"]

    assert user_b_client.get(f"/api/v1/profile/{ds_id}").status_code == 404
    assert user_b_client.post(f"/api/v1/analyze/{ds_id}").status_code == 404
    assert user_b_client.get(f"/api/v1/analyze/{ds_id}").status_code == 404
    assert user_b_client.post(f"/api/v1/plan/{ds_id}").status_code == 404
    assert user_b_client.get(f"/api/v1/plan/{ds_id}").status_code == 404
    assert user_b_client.post(f"/api/v1/plan/{plan_id}/approve").status_code == 404
    assert user_b_client.post(f"/api/v1/plan/{plan_id}/reject").status_code == 404
    assert user_b_client.post(f"/api/v1/preview/{ds_id}").status_code == 404
    assert user_b_client.post(f"/api/v1/execute/{ds_id}").status_code == 404
    assert user_b_client.get(f"/api/v1/validation/{ds_id}").status_code == 404
    assert user_b_client.get(f"/api/v1/history/{ds_id}").status_code == 404
    assert user_b_client.post(f"/api/v1/rollback/{ds_id}", json={"target_version": 0}).status_code == 404
    assert user_b_client.post(f"/api/v1/history/{ds_id}/clear").status_code == 404
    assert user_b_client.get(f"/api/v1/download/{ds_id}").status_code == 404


def test_download_security_and_auth(user_a_client, user_b_client, unauth_client):
    """Download endpoint enforces authentication, expiry, and ownership checks."""
    csv_content = b"col1,col2\n100,abc\n200,xyz\n"
    upload = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("test_dl.csv", csv_content, "text/csv")},
    )
    assert upload.status_code == 201
    ds_id = upload.json()["id"]

    assert unauth_client.get(f"/api/v1/download/{ds_id}").status_code == 401
    assert unauth_client.get(
        f"/api/v1/download/{ds_id}",
        headers={"Authorization": "Bearer invalid_token_xyz"},
    ).status_code == 401

    expired_token = make_test_jwt("user_a_111", exp=int(time.time()) - 3600)
    assert unauth_client.get(
        f"/api/v1/download/{ds_id}",
        headers={"Authorization": f"Bearer {expired_token}"},
    ).status_code == 401

    res_v0 = user_a_client.get(f"/api/v1/download/{ds_id}")
    assert res_v0.status_code == 200
    assert res_v0.content == csv_content

    mock_ai_json = json.dumps({
        "dataset_summary": "Summary",
        "recommendations": [{"column": "col2", "operation": "normalize_email", "reason": "Trim", "confidence": 0.9, "risk": "low"}],
    })
    with patch("app.api.routes.dataset.GroqClient.is_configured", return_value=True):
        with patch("app.api.routes.dataset.GroqClient.analyze_profile", new_callable=AsyncMock) as mock_analyze:
            mock_analyze.return_value = mock_ai_json
            user_a_client.post(f"/api/v1/analyze/{ds_id}")

    plan_resp = user_a_client.post(
        f"/api/v1/plan/{ds_id}",
        json={"selected_transformations": [{"column": "col2", "operation": "normalize_email", "reason": "Trim", "confidence": 0.9, "risk": "low"}]},
    )
    assert plan_resp.status_code == 201
    plan_id = plan_resp.json()["plan_id"]
    user_a_client.post(f"/api/v1/preview/{ds_id}")
    assert user_a_client.post(f"/api/v1/plan/{plan_id}/approve").status_code == 200
    exec_res = user_a_client.post(f"/api/v1/execute/{ds_id}")
    assert exec_res.status_code == 200
    assert exec_res.json()["version_number"] == 1

    res_v1 = user_a_client.get(f"/api/v1/download/{ds_id}")
    assert res_v1.status_code == 200
    assert b"col1,col2" in res_v1.content

    assert user_a_client.get(f"/api/v1/download/{ds_id}?version=0").content == csv_content
    assert user_a_client.get(f"/api/v1/download/{ds_id}?version=1").status_code == 200
    assert user_b_client.get(f"/api/v1/download/{ds_id}").status_code == 404
