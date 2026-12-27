from logging.config import fileConfig
import sys
from pathlib import Path
from alembic import context

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config.settings import settings
from app.db.session import Base, create_direct_engine, normalize_database_url
from app.db import models  # noqa: F401  Ensure all SQLAlchemy models are registered

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Strictly manage only application tables in the default/public schema.
# NEVER touch neon_auth or any provider-managed schema.
MANAGED_TABLES = {
    "datasets",
    "analyses",
    "plans",
    "versions",
    "change_logs",
    "validations",
    "rollback_events",
    "quota_usage",
}


def include_object(object_, name, type_, reflected, compare_to):
    if type_ == "schema" and name == "neon_auth":
        return False
    if type_ == "table":
        schema = getattr(object_, "schema", None)
        if schema == "neon_auth":
            return False
        if reflected and name not in MANAGED_TABLES:
            return False
    return True


def run_migrations_offline() -> None:
    url = normalize_database_url(settings.DIRECT_DATABASE_URL or settings.DATABASE_URL)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Always use the direct (unpooled) connection string for DDL/migrations.
    connectable = create_direct_engine()
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                include_object=include_object,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
