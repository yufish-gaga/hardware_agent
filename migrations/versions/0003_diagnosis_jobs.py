"""Durable diagnosis jobs and incident revision fences."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("incidents")}
    for name in ("evidence_version", "feedback_version"):
        if name not in columns:
            op.add_column(
                "incidents", sa.Column(name, sa.Integer(), nullable=False, server_default="0")
            )
    if "diagnosis_jobs" in sa.inspect(op.get_bind()).get_table_names():
        return
    jt = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.create_table(
        "diagnosis_jobs",
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("incident_id", sa.String(128), nullable=False),
        sa.Column("evidence_version", sa.Integer(), nullable=False),
        sa.Column("feedback_version", sa.Integer(), nullable=False),
        sa.Column("evidence", jt, nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.Column("trace_context", jt, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("locked_by", sa.String(128)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("next_retry_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("incident_id", "evidence_version", name="uq_diagnosis_evidence"),
    )
    op.create_index("ix_diagnosis_status_created", "diagnosis_jobs", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("diagnosis_jobs")
    op.drop_column("incidents", "feedback_version")
    op.drop_column("incidents", "evidence_version")
