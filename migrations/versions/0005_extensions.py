"""PDF provenance and durable broker delivery fields."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns("vendor_documents")}
    if "source_metadata" not in columns:
        op.add_column(
            "vendor_documents",
            sa.Column(
                "source_metadata",
                sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
                nullable=False,
                server_default="{}",
            ),
        )
    columns = {col["name"] for col in inspector.get_columns("diagnosis_jobs")}
    for name, column_type in (
        ("queue_retry_at", sa.DateTime(timezone=True)),
        ("queue_dispatched_at", sa.DateTime(timezone=True)),
        ("queue_error", sa.Text()),
    ):
        if name not in columns:
            op.add_column("diagnosis_jobs", sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    for name in ("queue_error", "queue_dispatched_at", "queue_retry_at"):
        op.drop_column("diagnosis_jobs", name)
    op.drop_column("vendor_documents", "source_metadata")
