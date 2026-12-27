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
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests. Please wait briefly and try again."},
        headers={"Retry-After": "60"},
    )


@app.exception_handler(OperationalError)
async def db_operational_error_handler(request: Request, exc: OperationalError):
    if is_quota_or_payment_error(exc):
        return JSONResponse(
            status_code=503,
            content={"detail": "Database quota temporarily reached. Please try again later."},
        )
    return JSONResponse(
        status_code=503,
        content={"detail": "Database is waking up or temporarily unavailable. Please retry shortly."},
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
