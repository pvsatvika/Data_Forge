import sys
import time
import tempfile
import os
from pathlib import Path

import pytest
import jwt
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi.testclient import TestClient

# Force completely isolated temporary SQLite DB and local storage BEFORE importing app
_TEST_TMP_DIR = Path(tempfile.mkdtemp(prefix="data_forge_pytest_"))
os.environ["ENVIRONMENT"] = "testing"
os.environ["DATABASE_URL"] = f"sqlite:///{(_TEST_TMP_DIR / 'test.db').as_posix()}"
os.environ["DIRECT_DATABASE_URL"] = ""
os.environ["STORAGE_MODE"] = "local"
os.environ["NEON_JWKS_URL"] = "https://test-auth.neon.test/neondb/auth/.well-known/jwks.json"
os.environ["NEON_AUTH_ISSUER"] = "https://test-auth.neon.test"
os.environ["NEON_AUTH_AUDIENCE"] = "https://test-auth.neon.test"
os.environ["GROQ_API_KEY"] = ""
os.environ["RATE_LIMIT_ENABLED"] = "true"

# Add backend directory to sys.path
backend_path = Path(__file__).resolve().parent.parent / "backend"
if str(backend_path) not in sys.path:
    sys.path.insert(0, str(backend_path))

from app.config.settings import settings
import app.security.auth as auth_module
from app.security.quota import limiter
from app.storage.service import storage_service
from app.main import app

TEST_ED25519_PRIVATE_KEY = ed25519.Ed25519PrivateKey.generate()
TEST_ED25519_PUBLIC_KEY = TEST_ED25519_PRIVATE_KEY.public_key()
TEST_KID = "test-ed25519-kid-1"
TEST_ISSUER = "https://test-auth.neon.test"
TEST_AUDIENCE = "https://test-auth.neon.test"
TEST_JWKS_URL = "https://test-auth.neon.test/neondb/auth/.well-known/jwks.json"


class MockPyJWK:
    def __init__(self, key):
        self.key = key


@pytest.fixture(autouse=True)
def configure_test_auth_and_storage(monkeypatch):
    """
    Configure isolated EdDSA JWKS verification, local temp storage, and clean rate-limiter
    buckets for every test. Never touches Neon, Supabase, or production resources.
    """
    monkeypatch.setattr(settings, "NEON_JWKS_URL", TEST_JWKS_URL)
    monkeypatch.setattr(settings, "NEON_AUTH_ISSUER", TEST_ISSUER)
    monkeypatch.setattr(settings, "NEON_AUTH_AUDIENCE", TEST_AUDIENCE)
    monkeypatch.setattr(settings, "STORAGE_MODE", "local")
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "GROQ_USER_DAILY_LIMIT", 1000)
    monkeypatch.setattr(settings, "GROQ_IP_DAILY_LIMIT", 1000)
    monkeypatch.setattr(settings, "GROQ_GLOBAL_DAILY_LIMIT", 5000)
    monkeypatch.setattr(settings, "UPLOAD_USER_DAILY_LIMIT", 1000)
    monkeypatch.setattr(settings, "UPLOAD_IP_DAILY_LIMIT", 1000)
    monkeypatch.setattr(settings, "UPLOAD_GLOBAL_DAILY_LIMIT", 5000)
    monkeypatch.setattr(settings, "DOWNLOAD_USER_DAILY_LIMIT", 1000)
    monkeypatch.setattr(settings, "DOWNLOAD_IP_DAILY_LIMIT", 1000)
    monkeypatch.setattr(settings, "DOWNLOAD_GLOBAL_DAILY_LIMIT", 5000)

    monkeypatch.setattr(storage_service, "mode", "local")
    monkeypatch.setattr(storage_service, "local_dir", _TEST_TMP_DIR / "storage")

    auth_module.clear_jwks_client_cache()
    jwks_client = auth_module.get_jwks_client(TEST_JWKS_URL)
    monkeypatch.setattr(jwks_client, "get_signing_key_from_jwt", lambda _t: MockPyJWK(TEST_ED25519_PUBLIC_KEY))

    # Disable slowapi in-memory burst counter across unrelated unit tests (explicitly tested in test_neon_migration.py)
    monkeypatch.setattr(limiter, "enabled", False)
    yield


def make_test_jwt(
    user_id: str = "user_default_123",
    email: str = "default@example.com",
    private_key=None,
    iss: str = TEST_ISSUER,
    aud: str = TEST_AUDIENCE,
    exp: int = None,
    kid: str = TEST_KID,
    include_sub: bool = True,
) -> str:
    signing_key = private_key if private_key is not None else TEST_ED25519_PRIVATE_KEY
    payload = {
        "email": email,
        "iss": iss,
        "aud": aud,
        "exp": exp if exp is not None else int(time.time()) + 900,
    }
    if include_sub:
        payload["sub"] = user_id
    headers = {"kid": kid} if kid else {}
    return jwt.encode(payload, signing_key, algorithm="EdDSA", headers=headers)


@pytest.fixture
def client():
    """Authenticated default test user client."""
    token = make_test_jwt("user_default_123", "default@example.com")
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as c:
        yield c


@pytest.fixture
def unauth_client():
    """Unauthenticated client without Authorization header."""
    with TestClient(app) as c:
        yield c


@pytest.fixture
def user_a_client():
    """Authenticated client for User A."""
    token = make_test_jwt("user_a_111", "usera@example.com")
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as c:
        yield c


@pytest.fixture
def user_b_client():
    """Authenticated client for User B."""
    token = make_test_jwt("user_b_222", "userb@example.com")
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as c:
        yield c
