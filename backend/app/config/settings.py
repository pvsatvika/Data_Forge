import json
import os
from pathlib import Path
from typing import List, Set
from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent


def _load_explicit_env_file() -> str:
    """
    Explicitly load the configured environment file (ENV_FILE, defaulting to '.env').
    Real process/production environment variables ALWAYS take precedence (override=False).
    """
    env_file_setting = os.getenv("ENV_FILE", ".env").strip() or ".env"
    candidate = Path(env_file_setting)
    if not candidate.is_absolute():
        # Check relative to current working directory first, then backend directory
        cwd_path = Path.cwd() / candidate
        backend_path = BACKEND_DIR / candidate
        resolved = cwd_path if cwd_path.exists() else backend_path
    else:
        resolved = candidate

    if resolved.exists() and resolved.is_file():
        load_dotenv(dotenv_path=resolved, override=False)
        return str(resolved)
    return env_file_setting


LOADED_ENV_FILE = _load_explicit_env_file()


def parse_cors_origins() -> List[str]:
    raw = os.getenv("CORS_ORIGINS", "")
    default_origins = [
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "https://data-forge-phi-six.vercel.app",
    ]
    if not raw:
        return default_origins

    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                cleaned = [str(item).strip().rstrip("/") for item in parsed if str(item).strip()]
                return cleaned if cleaned else default_origins
        except Exception:
            pass

    items = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    return items if items else default_origins


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,  # Already explicitly loaded above with override=False
        extra="ignore",
    )

    PROJECT_NAME: str = Field(default="Data Forge API")
    VERSION: str = Field(default="0.1.0")
    ENVIRONMENT: str = Field(default="development")
    DEBUG: bool = Field(default=False)
    ENV_FILE: str = Field(default=os.getenv("ENV_FILE", ".env"))

    # Groq AI settings (backend only)
    GROQ_API_KEY: str = Field(default="")
    GROQ_MODEL: str = Field(default="openai/gpt-oss-120b")

    # Neon Managed Better Auth settings (fail closed if missing)
    NEON_AUTH_URL: str = Field(default="")
    NEON_JWKS_URL: str = Field(default="")
    NEON_AUTH_ISSUER: str = Field(default="")
    NEON_AUTH_AUDIENCE: str = Field(default="")

    # Private S3-Compatible Object Storage settings (Neon Object Storage via Boto3)
    STORAGE_MODE: str = Field(default="local")  # "local" | "s3"
    AWS_ENDPOINT_URL_S3: str = Field(default="")
    AWS_ACCESS_KEY_ID: str = Field(default="")
    AWS_SECRET_ACCESS_KEY: str = Field(default="")
    AWS_REGION: str = Field(default="us-east-2")
    S3_BUCKET_NAME: str = Field(default="data-forge-datasets")

    # Server & Database settings
    HOST: str = Field(default="0.0.0.0")
    PORT: int = Field(default=8000)
    DATABASE_URL: str = Field(default="sqlite:///./data/storage/data_forge.db")
    DIRECT_DATABASE_URL: str = Field(default="")

    # Database connection resilience
    DB_POOL_SIZE: int = Field(default=5)
    DB_MAX_OVERFLOW: int = Field(default=5)
    DB_POOL_RECYCLE_SECONDS: int = Field(default=300)
    DB_CONNECT_TIMEOUT_SECONDS: int = Field(default=15)
    DB_STARTUP_MAX_RETRIES: int = Field(default=3)

    # Storage paths (used in local mode & tests)
    BASE_DIR: Path = BACKEND_DIR
    STORAGE_DIR: Path = BACKEND_DIR / "data" / "storage"
    UPLOAD_DIR: Path = BACKEND_DIR / "data" / "uploads"

    # File upload limits (preserved at 25 MB)
    MAX_UPLOAD_SIZE_MB: int = Field(default=25)
    ALLOWED_EXTENSIONS: Set[str] = Field(default_factory=lambda: {".csv", ".xlsx"})

    # Durable daily quota controls (protects free-tier Groq 100 RPD & Neon 5 GB quotas)
    RATE_LIMIT_ENABLED: bool = Field(default=True)
    GROQ_USER_DAILY_LIMIT: int = Field(default=15)
    GROQ_IP_DAILY_LIMIT: int = Field(default=20)
    GROQ_GLOBAL_DAILY_LIMIT: int = Field(default=85)
    UPLOAD_USER_DAILY_LIMIT: int = Field(default=25)
    UPLOAD_IP_DAILY_LIMIT: int = Field(default=40)
    UPLOAD_GLOBAL_DAILY_LIMIT: int = Field(default=150)
    DOWNLOAD_USER_DAILY_LIMIT: int = Field(default=60)
    DOWNLOAD_IP_DAILY_LIMIT: int = Field(default=100)
    DOWNLOAD_GLOBAL_DAILY_LIMIT: int = Field(default=400)

    # CORS
    CORS_ORIGINS: List[str] = Field(default_factory=parse_cors_origins)


settings = Settings()

# Ensure local storage directories exist
settings.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
