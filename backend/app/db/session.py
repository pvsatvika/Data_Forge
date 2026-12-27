import time
from typing import Callable, Optional, TypeVar
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError, DBAPIError
from sqlalchemy.orm import sessionmaker, declarative_base
from app.config.settings import settings

T = TypeVar("T")


def normalize_database_url(raw_url: str) -> str:
    """
    Normalize PostgreSQL URLs to use psycopg (v3) driver while preserving
    all SSL and channel-binding query parameters unchanged.
    """
    if not raw_url:
        return "sqlite:///./data/storage/data_forge.db"
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+psycopg://", 1)
    if raw_url.startswith("postgresql://") and "+psycopg" not in raw_url and "+psycopg2" not in raw_url:
        return raw_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return raw_url


def build_engine(raw_url: str, *, pooled: bool = True) -> Engine:
    db_url = normalize_database_url(raw_url)
    if db_url.startswith("sqlite"):
        return create_engine(
            db_url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=True,
        )

    connect_args = {
        "connect_timeout": settings.DB_CONNECT_TIMEOUT_SECONDS,
    }
    # Disable psycopg3 automatic prepared statements on PgBouncer transaction poolers
    if pooled:
        connect_args["prepare_threshold"] = None

    engine_kwargs = {
        "pool_pre_ping": True,
        "pool_recycle": settings.DB_POOL_RECYCLE_SECONDS,
        "connect_args": connect_args,
    }
    if pooled:
        engine_kwargs["pool_size"] = settings.DB_POOL_SIZE
        engine_kwargs["max_overflow"] = settings.DB_MAX_OVERFLOW

    return create_engine(db_url, **engine_kwargs)


def create_direct_engine(override_url: Optional[str] = None) -> Engine:
    """Create an unpooled direct engine for DDL / Alembic migrations."""
    target_url = override_url or settings.DIRECT_DATABASE_URL or settings.DATABASE_URL
    return build_engine(target_url, pooled=False)


def is_quota_or_payment_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in ("quota", "payment required", "402", "exceeded", "disk full", "storage limit"))


def run_with_db_retry(fn: Callable[[], T], max_attempts: Optional[int] = None, base_delay: float = 0.5) -> T:
    """
    Bounded retry helper for transient database wake-up / connection errors (e.g. Neon scale-to-zero).
    Never retries quota exhaustion or authentication errors.
    """
    attempts = max_attempts if max_attempts is not None else max(1, settings.DB_STARTUP_MAX_RETRIES)
    last_exc: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except (OperationalError, DBAPIError) as exc:
            if is_quota_or_payment_error(exc):
                raise
            last_exc = exc
            if attempt >= attempts:
                break
            time.sleep(base_delay * (2 ** (attempt - 1)))
    assert last_exc is not None
    raise last_exc


engine = build_engine(settings.DATABASE_URL, pooled=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database_connection(target_engine: Optional[Engine] = None) -> bool:
    eng = target_engine or engine
    with eng.connect() as conn:
        conn.execute(text("SELECT 1"))
    return True
