"""Indexable device scopes and bounded lexical retrieval for existing knowledge."""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tokens(content: str) -> str:
    values = re.findall(r"[a-z0-9_]+", content.lower())
    for phrase in re.findall(r"[\u4e00-\u9fff]+", content):
        values.extend(phrase[i : i + 2] for i in range(len(phrase) - 1))
        if len(phrase) == 1:
            values.append(phrase)
    return " " + " ".join(values) + " "


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("knowledge_documents")}
    for name in ("vendor", "hardware_type", "model"):
        if name not in columns:
            op.add_column(
                "knowledge_documents",
                sa.Column(name, sa.String(128), nullable=False, server_default=""),
            )
    if "search_tokens" not in {
        column["name"] for column in inspector.get_columns("knowledge_chunks")
    }:
        op.add_column(
            "knowledge_chunks",
            sa.Column("search_tokens", sa.Text(), nullable=False, server_default=""),
        )
    metadata = sa.MetaData()
    docs = sa.Table("knowledge_documents", metadata, autoload_with=bind)
    chunks = sa.Table("knowledge_chunks", metadata, autoload_with=bind)
    for table, key in ((docs, "document_id"), (chunks, "chunk_id")):
        cursor = ""
        payload = "document" if table is docs else "chunk"
        while (
            rows := bind.execute(
                sa.select(table.c[key], table.c[payload])
                .where(table.c[key] > cursor)
                .order_by(table.c[key])
                .limit(500)
            )
            .mappings()
            .all()
        ):
            for row in rows:
                if table is docs:
                    values = {
                        name: row["document"][name] for name in ("vendor", "hardware_type", "model")
                    }
                else:
                    values = {"search_tokens": _tokens(row["chunk"]["content"])}
                bind.execute(table.update().where(table.c[key] == row[key]).values(**values))
            cursor = rows[-1][key]
    if "ix_knowledge_scope" not in {
        index["name"] for index in inspector.get_indexes("knowledge_documents")
    }:
        op.create_index(
            "ix_knowledge_scope",
            "knowledge_documents",
            [
                "tenant_id",
                "review_status",
                "active_index_version",
                "vendor",
                "hardware_type",
                "model",
            ],
        )
    if bind.dialect.name == "postgresql":
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_knowledge_terms_gin ON knowledge_chunks "
            "USING gin (to_tsvector('simple'::regconfig, search_tokens))"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_knowledge_codes_gin ON knowledge_chunks "
            "USING gin ((chunk -> 'error_codes'))"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_index("ix_knowledge_terms_gin", table_name="knowledge_chunks")
        op.drop_index("ix_knowledge_codes_gin", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_scope", table_name="knowledge_documents")
    op.drop_column("knowledge_chunks", "search_tokens")
    for name in ("model", "hardware_type", "vendor"):
        op.drop_column("knowledge_documents", name)
