"""Create the RoboLog Sentinel application schema.

Revision ID: 0001
Revises: None
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
timestamp = sa.DateTime(timezone=True)


def upgrade() -> None:
    # Adopt databases created by pre-Alembic releases without destroying local data.
    if "log_ingestion_jobs" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "log_ingestion_jobs",
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("idempotency_key", sa.String(256), nullable=False, unique=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("raw_log_id", sa.String(128)),
        sa.Column("request_payload", json_type, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error_payload", json_type),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("updated_at", timestamp, nullable=False),
        sa.Column("started_at", timestamp),
        sa.Column("completed_at", timestamp),
    )
    op.create_index(
        "ix_log_ingestion_jobs_status_created",
        "log_ingestion_jobs",
        ["status", "created_at"],
    )
    op.create_table(
        "raw_logs",
        sa.Column("raw_log_id", sa.String(128), primary_key=True),
        sa.Column("ingestion_job_id", sa.String(36), nullable=False, unique=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("robot_id", sa.String(128), nullable=False),
        sa.Column("component_id", sa.String(128), nullable=False),
        sa.Column("event_time", timestamp, nullable=False),
        sa.Column("observed_time", timestamp, nullable=False),
        sa.Column("raw_hash", sa.String(64), nullable=False),
        sa.Column("envelope", json_type, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_index(
        "ix_raw_logs_tenant_robot_event", "raw_logs", ["tenant_id", "robot_id", "event_time"]
    )
    op.create_index("ix_raw_logs_component_event", "raw_logs", ["component_id", "event_time"])
    op.create_table(
        "canonical_logs",
        sa.Column("log_id", sa.String(128), primary_key=True),
        sa.Column("raw_log_id", sa.String(128), nullable=False, unique=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("robot_id", sa.String(128), nullable=False),
        sa.Column("component_id", sa.String(128), nullable=False),
        sa.Column("event_time", timestamp, nullable=False),
        sa.Column("operator_id", sa.String(128), nullable=False),
        sa.Column("operator_version", sa.String(64), nullable=False),
        sa.Column("parse_status", sa.String(20), nullable=False),
        sa.Column("canonical", json_type, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_index(
        "ix_canonical_logs_tenant_robot_event",
        "canonical_logs",
        ["tenant_id", "robot_id", "event_time"],
    )
    op.create_index(
        "ix_canonical_logs_operator", "canonical_logs", ["operator_id", "operator_version"]
    )
    op.create_table(
        "candidate_events",
        sa.Column("event_id", sa.String(128), primary_key=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("robot_id", sa.String(128), nullable=False),
        sa.Column("start_time", timestamp, nullable=False),
        sa.Column("end_time", timestamp, nullable=False),
        sa.Column("dedup_key", sa.String(512), nullable=False),
        sa.Column("candidate", json_type, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_index(
        "ix_candidate_events_tenant_robot_time",
        "candidate_events",
        ["tenant_id", "robot_id", "start_time"],
    )
    op.create_index("ix_candidate_events_dedup", "candidate_events", ["dedup_key", "end_time"])
    op.create_table(
        "incidents",
        sa.Column("incident_id", sa.String(128), primary_key=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("robot_id", sa.String(128), nullable=False),
        sa.Column("start_time", timestamp, nullable=False),
        sa.Column("end_time", timestamp, nullable=False),
        sa.Column("incident", json_type, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("updated_at", timestamp, nullable=False),
    )
    op.create_index(
        "ix_incidents_tenant_robot_time", "incidents", ["tenant_id", "robot_id", "start_time"]
    )
    op.create_table(
        "operator_versions",
        sa.Column("tenant_id", sa.String(128), primary_key=True),
        sa.Column("parser_id", sa.String(128), primary_key=True),
        sa.Column("version", sa.String(64), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("spec", json_type, nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("test_report", json_type, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("activated_at", timestamp),
        sa.UniqueConstraint("tenant_id", "content_hash", name="uq_operator_tenant_content_hash"),
    )
    op.create_index(
        "ix_operator_versions_tenant_status", "operator_versions", ["tenant_id", "status"]
    )
    op.create_table(
        "vendor_documents",
        sa.Column("document_id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("vendor", sa.String(128), nullable=False),
        sa.Column("hardware_type", sa.String(32), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("firmware", sa.String(64), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("sample_payloads", json_type, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_index(
        "ix_vendor_documents_tenant_created", "vendor_documents", ["tenant_id", "created_at"]
    )
    op.create_table(
        "model_usage",
        sa.Column("usage_id", sa.String(36), primary_key=True),
        sa.Column("agent", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(200), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=False),
        sa.Column("pricing_configured", sa.Boolean(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_index("ix_model_usage_agent_created", "model_usage", ["agent", "created_at"])


def downgrade() -> None:
    for table in (
        "model_usage",
        "vendor_documents",
        "operator_versions",
        "incidents",
        "candidate_events",
        "canonical_logs",
        "raw_logs",
        "log_ingestion_jobs",
    ):
        op.drop_table(table)
