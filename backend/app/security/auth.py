from dataclasses import dataclass
from typing import Dict, Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from jwt import PyJWKClient

from app.config.settings import settings

security = HTTPBearer(auto_error=False)

ALLOWED_ALGORITHMS = ["EdDSA"]


@dataclass
class AuthenticatedUser:
    id: str
    email: Optional[str] = None
    name: Optional[str] = None


_jwks_clients: Dict[str, PyJWKClient] = {}


def get_jwks_client(jwks_url: str) -> PyJWKClient:
    """Return a cached PyJWKClient for the configured Neon Auth JWKS URL."""
    cleaned = jwks_url.strip()
    if cleaned not in _jwks_clients:
        _jwks_clients[cleaned] = PyJWKClient(cleaned, cache_keys=True, lifespan=300)
    return _jwks_clients[cleaned]


def clear_jwks_client_cache() -> None:
    """Clear cached JWKS clients (useful in tests or config reload)."""
    _jwks_clients.clear()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> AuthenticatedUser:
    """
    FastAPI dependency enforcing strict Neon Managed Better Auth JWT verification.

    Fail-closed guarantees:
    - Rejects missing/malformed Bearer credentials with HTTP 401.
    - Rejects requests with HTTP 401 if NEON_JWKS_URL, NEON_AUTH_ISSUER, or
      NEON_AUTH_AUDIENCE is unconfigured.
    - Verifies EdDSA signature against the configured JWKS endpoint.
    - Strictly validates exp, iss, aud, and non-empty sub claims.
    - Never logs tokens, secrets, or internal configuration values.
    """
    if (
        not credentials
        or not credentials.credentials
        or credentials.scheme.lower() != "bearer"
    ):
        raise _unauthorized("Authentication credentials required.")

    jwks_url = (settings.NEON_JWKS_URL or "").strip()
    expected_issuer = (settings.NEON_AUTH_ISSUER or "").strip()
    expected_audience = (settings.NEON_AUTH_AUDIENCE or "").strip()

    if not jwks_url or not expected_issuer or not expected_audience:
        raise _unauthorized(
            "Authentication service is not fully configured on the server."
        )

    token = credentials.credentials.strip()
    if not token:
        raise _unauthorized("Authentication credentials required.")

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise _unauthorized("Invalid authorization token header.")

    alg = header.get("alg")
    if alg not in ALLOWED_ALGORITHMS:
        raise _unauthorized("Unsupported authorization token algorithm.")

    if not header.get("kid"):
        raise _unauthorized("Authorization token missing key identifier.")

    try:
        jwks_client = get_jwks_client(jwks_url)
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=ALLOWED_ALGORITHMS,
            audience=expected_audience,
            issuer=expected_issuer,
            options={
                "require": ["exp", "sub", "iss", "aud"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iss": True,
                "verify_aud": True,
            },
        )
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Access token has expired. Please sign in again.")
    except jwt.InvalidAudienceError:
        raise _unauthorized("Invalid authorization token: invalid audience.")
    except jwt.InvalidIssuerError:
        raise _unauthorized("Invalid authorization token: invalid issuer.")
    except jwt.MissingRequiredClaimError:
        raise _unauthorized("Invalid authorization token: missing required claim.")
    except jwt.PyJWTError:
        raise _unauthorized("Invalid authorization token.")
    except Exception:
        raise _unauthorized("Unable to verify authorization token.")

    user_id = payload.get("sub")
    if not user_id or not str(user_id).strip():
        raise _unauthorized("Invalid authorization token: missing subject claim.")

    return AuthenticatedUser(
        id=str(user_id).strip(),
        email=payload.get("email"),
        name=payload.get("name"),
    )
