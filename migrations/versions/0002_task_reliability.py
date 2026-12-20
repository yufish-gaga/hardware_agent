"""Add task leases, detector state and worker heartbeats.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {item["name"] for item in inspector.get_columns("log_ingestion_jobs")}
    additions = (
        ("locked_by", sa.String(128)),
        ("lease_expires_at", sa.DateTime(timezone=True)),
        ("next_retry_at", sa.DateTime(timezone=True)),
    )
    for name, column_type in additions:
        if name not in columns:
            op.add_column("log_ingestion_jobs", sa.Column(name, column_type, nullable=True))

    tables = set(inspector.get_table_names())
    if "detector_states" not in tables:
        op.create_table(
            "detector_states",
            sa.Column("tenant_id", sa.String(128), primary_key=True),
            sa.Column("robot_id", sa.String(128), primary_key=True),
            sa.Column("state", json_type, nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    if "worker_heartbeats" not in tables:
        op.create_table(
            "worker_heartbeats",
            sa.Column("worker_id", sa.String(128), primary_key=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
    op.drop_table("detector_states")
    op.drop_column("log_ingestion_jobs", "next_retry_at")
    op.drop_column("log_ingestion_jobs", "lease_expires_at")
    op.drop_column("log_ingestion_jobs", "locked_by")
