"""Reviewed knowledge, versioned pgvector chunks, index jobs and call identity."""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.types import UserDefinedType

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


class Vector512(UserDefinedType[list[float]]):
    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "VECTOR(512)"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    jt = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    tables = set(sa.inspect(bind).get_table_names())
    if "knowledge_documents" not in tables:
        op.create_table(
            "knowledge_documents",
            sa.Column("document_id", sa.String(128), primary_key=True),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("content_hash", sa.String(64), nullable=False),
            sa.Column("document", jt, nullable=False),
            sa.Column("review_status", sa.String(20), nullable=False),
            sa.Column("reviewed_by", sa.String(128)),
            sa.Column("approved_at", sa.DateTime(timezone=True)),
            sa.Column("active_index_version", sa.String(128)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_knowledge_tenant_review", "knowledge_documents", ["tenant_id", "review_status"]
        )
    if "knowledge_chunks" not in tables:
        op.create_table(
            "knowledge_chunks",
            sa.Column("chunk_id", sa.String(128), primary_key=True),
            sa.Column("document_id", sa.String(128), nullable=False),
            sa.Column("index_version", sa.String(128), nullable=False),
            sa.Column("chunk", jt, nullable=False),
            sa.Column(
                "embedding", sa.JSON().with_variant(Vector512(), "postgresql"), nullable=False
            ),
        )
        op.create_index(
            "ix_knowledge_chunk_document_index",
            "knowledge_chunks",
            ["document_id", "index_version"],
        )
    if "knowledge_index_jobs" not in tables:
        op.create_table(
            "knowledge_index_jobs",
            sa.Column("job_id", sa.String(36), primary_key=True),
            sa.Column("document_id", sa.String(128), nullable=False),
            sa.Column("index_version", sa.String(128), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
            sa.Column("locked_by", sa.String(128)),
            sa.Column("error", sa.Text()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_index_status_created", "knowledge_index_jobs", ["status", "created_at"])
    columns = {c["name"] for c in sa.inspect(bind).get_columns("model_usage")}
    if "call_identity" not in columns:
        op.add_column("model_usage", sa.Column("call_identity", sa.String(200)))


def downgrade() -> None:
    op.drop_column("model_usage", "call_identity")
    for table in ("knowledge_index_jobs", "knowledge_chunks", "knowledge_documents"):
        op.drop_table(table)
    # Keep vector extension: other tables may depend on it.
