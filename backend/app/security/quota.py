import hashlib
from datetime import datetime, timezone
from fastapi import HTTPException, Request, status
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.config.settings import settings
from app.db.models import QuotaUsageModel


def get_client_ip(request: Request) -> str:
    """Extract client IP safely (supports Render X-Forwarded-For single hop)."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    return get_remote_address(request) or "unknown"


def _hash_ip(ip: str) -> str:
    """Store SHA-256 prefix of IP in quota_usage instead of raw IP addresses."""
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()[:32]


# In-memory burst limiter (per-minute protection on top of durable DB daily quotas)
limiter = Limiter(
    key_func=get_client_ip,
    enabled=settings.RATE_LIMIT_ENABLED,
)


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _ensure_quota_row(
    db: Session,
    bucket_date: str,
    resource: str,
    scope_type: str,
    scope_key: str,
) -> None:
    """Ensure the daily quota bucket row exists safely under concurrent callers."""
    existing = (
        db.query(QuotaUsageModel.id)
        .filter(
            QuotaUsageModel.bucket_date == bucket_date,
            QuotaUsageModel.resource == resource,
            QuotaUsageModel.scope_type == scope_type,
            QuotaUsageModel.scope_key == scope_key,
        )
        .first()
    )
    if existing is not None:
        return

    nested = db.begin_nested()
    try:
        db.add(
            QuotaUsageModel(
                bucket_date=bucket_date,
                resource=resource,
                scope_type=scope_type,
                scope_key=scope_key,
                count=0,
                updated_at=datetime.utcnow(),
            )
        )
        db.flush()
        nested.commit()
    except IntegrityError:
        nested.rollback()


def _increment_and_check_scope(
    db: Session,
    bucket_date: str,
    resource: str,
    scope_type: str,
    scope_key: str,
    limit: int,
) -> None:
    """
    Atomically increment a quota counter using a conditional UPDATE (WHERE count < limit).
    Eliminates TOCTOU race conditions under concurrent PostgreSQL/SQLite requests.
    """
    if limit <= 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Daily quota for '{resource}' is currently disabled.",
        )

    _ensure_quota_row(db, bucket_date, resource, scope_type, scope_key)

    stmt = (
        update(QuotaUsageModel)
        .where(
            QuotaUsageModel.bucket_date == bucket_date,
            QuotaUsageModel.resource == resource,
            QuotaUsageModel.scope_type == scope_type,
            QuotaUsageModel.scope_key == scope_key,
            QuotaUsageModel.count < limit,
        )
        .values(count=QuotaUsageModel.count + 1, updated_at=datetime.utcnow())
    )
    result = db.execute(stmt)
    if result.rowcount != 1:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Daily {scope_type} quota reached for '{resource}'. "
                "Please try again tomorrow (resets 00:00 UTC)."
            ),
            headers={"Retry-After": "3600"},
        )


def enforce_daily_quota(
    db: Session,
    *,
    resource: str,
    user_id: str,
    client_ip: str,
    user_limit: int,
    ip_limit: int,
    global_limit: int,
) -> None:
    """
    Durable, race-safe DB-backed daily quota enforcement across user, IP (hashed),
    and global scopes. Survives Render restarts, spin-downs, and concurrent requests.
    Checks ALL scopes in one transaction so a denied request rolls back all increments.
    """
    if not settings.RATE_LIMIT_ENABLED:
        return

    bucket_date = _today_utc()
    ip_key = _hash_ip(client_ip)

    try:
        _increment_and_check_scope(db, bucket_date, resource, "global", "all", global_limit)
        _increment_and_check_scope(db, bucket_date, resource, "ip", ip_key, ip_limit)
        _increment_and_check_scope(db, bucket_date, resource, "user", user_id, user_limit)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Quota service temporarily unavailable. Please retry shortly.",
        )
