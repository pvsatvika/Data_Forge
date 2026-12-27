import logging
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from sqlalchemy.exc import OperationalError

from app.config.settings import settings
from app.api.router import api_router
from app.db.session import engine, Base, run_with_db_retry, is_quota_or_payment_error
from app.db import models  # noqa: F401  Ensure all ORM models register with Base
from app.security.quota import limiter

logger = logging.getLogger(__name__)


def _cors_headers_for_request(request: Request) -> dict:
    """Attach CORS headers only for explicitly trusted origins (critical for 500/429/503 responses)."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    allowed = {o.strip().rstrip("/") for o in settings.CORS_ORIGINS}
    if origin and origin in allowed:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }
    return {}


def _init_database_tables() -> None:
    """Ensure schema tables exist with bounded retry for Neon scale-to-zero cold starts."""
    run_with_db_retry(lambda: Base.metadata.create_all(bind=engine))


_init_database_tables()

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description=(
        "AI-powered deterministic data profiling, cleaning, validation, "
        "information-loss estimation, and rollback platform."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
)

# Attach in-memory burst rate limiter state
app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    headers = {"Retry-After": "60", **_cors_headers_for_request(request)}
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests. Please wait briefly and try again."},
        headers=headers,
    )


@app.exception_handler(OperationalError)
async def db_operational_error_handler(request: Request, exc: OperationalError):
    headers = _cors_headers_for_request(request)
    if is_quota_or_payment_error(exc):
        return JSONResponse(
            status_code=503,
            content={"detail": "Database quota temporarily reached. Please try again later."},
            headers=headers,
        )
    return JSONResponse(
        status_code=503,
        content={"detail": "Database is waking up or temporarily unavailable. Please retry shortly."},
        headers=headers,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error(
        "Unhandled server exception: method=%s path=%s error_type=%s",
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "An unexpected internal server error occurred."},
        headers=_cors_headers_for_request(request),
    )


# CORS middleware configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

# Mount API router under /api/v1 prefix
app.include_router(api_router, prefix="/api/v1")


@app.get("/")
async def root():
    return {
        "project": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs": "/docs",
        "health": "/api/v1/health",
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.HOST, port=settings.PORT, reload=settings.DEBUG)
