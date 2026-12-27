"""Initial application schema (public schema only; never modifies neon_auth)

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-27
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(table_name: str) -> bool:
    inspector = inspect(op.get_bind())
    return table_name in inspector.get_table_names()


def upgrade() -> None:
    if not _has_table("datasets"):
        op.create_table(
            "datasets",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("owner_id", sa.String(255), nullable=False),
            sa.Column("original_filename", sa.String(255), nullable=False),
            sa.Column("file_type", sa.String(10), nullable=False),
            sa.Column("file_size", sa.Integer(), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("storage_path", sa.String(512), nullable=False),
            sa.Column("upload_timestamp", sa.DateTime(), nullable=False),
            sa.Column("status", sa.String(50), nullable=False, server_default="uploaded"),
            sa.Column("profile_status", sa.String(50), nullable=False, server_default="pending"),
            sa.Column("row_count", sa.Integer(), nullable=True),
            sa.Column("column_count", sa.Integer(), nullable=True),
            sa.Column("duplicate_row_count", sa.Integer(), nullable=True),
            sa.Column("duplicate_row_percentage", sa.Float(), nullable=True),
            sa.Column("current_version", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("profile_json", sa.Text(), nullable=True),
        )
        op.create_index("ix_datasets_id", "datasets", ["id"])
        op.create_index("ix_datasets_owner_id", "datasets", ["owner_id"])

    if not _has_table("analyses"):
        op.create_table(
            "analyses",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("dataset_id", sa.String(64), nullable=False),
            sa.Column("model_used", sa.String(100), nullable=False),
            sa.Column("analyzed_at", sa.DateTime(), nullable=False),
            sa.Column("result_json", sa.Text(), nullable=False),
        )
        op.create_index("ix_analyses_id", "analyses", ["id"])
        op.create_index("ix_analyses_dataset_id", "analyses", ["dataset_id"])

    if not _has_table("plans"):
        op.create_table(
            "plans",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("dataset_id", sa.String(64), nullable=False),
            sa.Column("analysis_id", sa.String(64), nullable=True),
            sa.Column("status", sa.String(50), nullable=False, server_default="draft"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("executed_at", sa.DateTime(), nullable=True),
            sa.Column("estimated_loss_score", sa.Float(), nullable=True),
            sa.Column("rows_affected", sa.Integer(), nullable=True),
            sa.Column("cells_changed", sa.Integer(), nullable=True),
            sa.Column("rows_removed", sa.Integer(), nullable=True),
            sa.Column("values_nullified", sa.Integer(), nullable=True),
            sa.Column("plan_json", sa.Text(), nullable=False),
            sa.Column("preview_json", sa.Text(), nullable=True),
        )
        op.create_index("ix_plans_id", "plans", ["id"])
        op.create_index("ix_plans_dataset_id", "plans", ["dataset_id"])
        op.create_index("ix_plans_analysis_id", "plans", ["analysis_id"])

    if not _has_table("versions"):
        op.create_table(
            "versions",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("dataset_id", sa.String(64), nullable=False),
            sa.Column("version_number", sa.Integer(), nullable=False),
            sa.Column("parent_version_id", sa.String(64), nullable=True),
            sa.Column("file_path", sa.String(512), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("row_count", sa.Integer(), nullable=False),
            sa.Column("column_count", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("pipeline_id", sa.String(64), nullable=True),
            sa.Column("status", sa.String(50), nullable=False, server_default="active"),
        )
        op.create_index("ix_versions_id", "versions", ["id"])
        op.create_index("ix_versions_dataset_id", "versions", ["dataset_id"])

    if not _has_table("change_logs"):
        op.create_table(
            "change_logs",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("dataset_id", sa.String(64), nullable=False),
            sa.Column("version_id", sa.String(64), nullable=False),
            sa.Column("plan_id", sa.String(64), nullable=False),
            sa.Column("row_identifier", sa.Integer(), nullable=False),
            sa.Column("column_name", sa.String(255), nullable=False),
            sa.Column("old_value", sa.Text(), nullable=True),
            sa.Column("new_value", sa.Text(), nullable=True),
            sa.Column("operation", sa.String(100), nullable=False),
            sa.Column("timestamp", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_change_logs_id", "change_logs", ["id"])
        op.create_index("ix_change_logs_dataset_id", "change_logs", ["dataset_id"])
        op.create_index("ix_change_logs_version_id", "change_logs", ["version_id"])
        op.create_index("ix_change_logs_plan_id", "change_logs", ["plan_id"])

    if not _has_table("validations"):
        op.create_table(
            "validations",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("dataset_id", sa.String(64), nullable=False),
            sa.Column("version_id", sa.String(64), nullable=True),
            sa.Column("plan_id", sa.String(64), nullable=False),
            sa.Column("overall_status", sa.String(20), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("result_json", sa.Text(), nullable=False),
        )
        op.create_index("ix_validations_id", "validations", ["id"])
        op.create_index("ix_validations_dataset_id", "validations", ["dataset_id"])
        op.create_index("ix_validations_version_id", "validations", ["version_id"])
        op.create_index("ix_validations_plan_id", "validations", ["plan_id"])

    if not _has_table("rollback_events"):
        op.create_table(
            "rollback_events",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("dataset_id", sa.String(64), nullable=False),
            sa.Column("from_version", sa.Integer(), nullable=False),
            sa.Column("to_version", sa.Integer(), nullable=False),
            sa.Column("timestamp", sa.DateTime(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
        )
        op.create_index("ix_rollback_events_id", "rollback_events", ["id"])
        op.create_index("ix_rollback_events_dataset_id", "rollback_events", ["dataset_id"])

    if not _has_table("quota_usage"):
        op.create_table(
            "quota_usage",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("bucket_date", sa.String(10), nullable=False),
            sa.Column("resource", sa.String(32), nullable=False),
            sa.Column("scope_type", sa.String(16), nullable=False),
            sa.Column("scope_key", sa.String(255), nullable=False),
            sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "bucket_date",
                "resource",
                "scope_type",
                "scope_key",
                name="uq_quota_usage_bucket",
            ),
        )
        op.create_index("ix_quota_usage_bucket_date", "quota_usage", ["bucket_date"])
        op.create_index("ix_quota_usage_resource", "quota_usage", ["resource"])


def downgrade() -> None:
    for table_name in (
        "quota_usage",
        "rollback_events",
        "validations",
        "change_logs",
        "versions",
        "plans",
        "analyses",
        "datasets",
    ):
        if _has_table(table_name):
            op.drop_table(table_name)
