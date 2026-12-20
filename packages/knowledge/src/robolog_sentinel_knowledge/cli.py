"""Import, review, index and rebuild local Markdown/JSON manifests."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import Database

from .documents import DocumentImporter
from .embedding import BGEEmbedding
from .indexing import KnowledgeIndexer
from .models import KnowledgeDocument
from .repository import KnowledgeRepository


async def run(args: argparse.Namespace) -> None:
    settings = Settings.from_env()
    db = Database(settings.database_url)
    embedding = None
    importer = None
    try:
        if settings.initialize_database:
            await db.initialize()
        repo = KnowledgeRepository(db.sessions)
        if args.command == "import":
            manifest = Path(args.manifest)
            for entry in json.loads(manifest.read_text()):
                if "content_path" in entry:
                    entry["content"] = (manifest.parent / entry.pop("content_path")).read_text()
                record = await repo.import_document(KnowledgeDocument.model_validate(entry))
                print(
                    json.dumps(
                        {"document_id": record.document_id, "review_status": record.review_status}
                    )
                )
        elif args.command == "import-file":
            importer = DocumentImporter()
            extracted = await importer.extract(
                Path(args.file).read_bytes(),
                media_type=args.media_type,
                use_ocr=not args.no_ocr,
                ocr_language=args.ocr_language,
            )
            metadata = json.loads(Path(args.metadata).read_text())
            metadata.update(
                content=extracted.content, source_metadata=extracted.source.model_dump(mode="json")
            )
            record = await repo.import_document(KnowledgeDocument.model_validate(metadata))
            print(
                json.dumps(
                    {"document_id": record.document_id, "review_status": record.review_status}
                )
            )
        elif args.command == "hnsw":
            from sqlalchemy import text

            async with db.engine.connect() as connection:
                if connection.dialect.name != "postgresql":
                    raise ValueError("HNSW requires PostgreSQL with pgvector")
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                await connection.execute(
                    text(
                        "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
                        "ix_knowledge_embedding_hnsw ON knowledge_chunks USING hnsw "
                        "(embedding vector_cosine_ops)"
                    )
                )
                valid = await connection.scalar(
                    text(
                        "SELECT i.indisvalid FROM pg_index i "
                        "JOIN pg_class c ON c.oid=i.indexrelid "
                        "JOIN pg_namespace n ON n.oid=c.relnamespace "
                        "WHERE c.relname='ix_knowledge_embedding_hnsw' "
                        "AND n.nspname=current_schema()"
                    )
                )
                if valid is not True:
                    raise RuntimeError("HNSW index is invalid; remove the failed index and rebuild")
        elif args.command == "review":
            await repo.review(args.document_id, approved=not args.reject, actor_id=args.actor)
        elif args.command == "rebuild":
            for record in await repo.list_documents(args.tenant):
                if record.review_status == "approved":
                    await repo.review(record.document_id, approved=True, actor_id=args.actor)
        if args.command in ("index", "rebuild"):
            embedding = BGEEmbedding()
            indexer = KnowledgeIndexer(repo, embedding)
            while await indexer.drain_once():
                pass
            from sqlalchemy import select

            from robolog_sentinel_control_api.db import KnowledgeIndexJob

            async with db.sessions() as session:
                failures = list(
                    (
                        await session.scalars(
                            select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "failed")
                        )
                    ).all()
                )
            if failures:
                raise RuntimeError(
                    f"{len(failures)} index jobs failed; inspect knowledge_index_jobs"
                )
    finally:
        if importer is not None:
            importer.close()
        if embedding is not None:
            embedding.close()
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("import").add_argument("manifest")
    review = sub.add_parser("review")
    review.add_argument("document_id")
    review.add_argument("--actor", required=True)
    review.add_argument("--reject", action="store_true")
    sub.add_parser("index")
    sub.add_parser("hnsw")
    file_import = sub.add_parser("import-file")
    file_import.add_argument("file")
    file_import.add_argument("metadata")
    file_import.add_argument(
        "--media-type",
        choices=["application/pdf", "text/plain", "text/markdown"],
        default="application/pdf",
    )
    file_import.add_argument("--no-ocr", action="store_true")
    file_import.add_argument(
        "--ocr-language", choices=["eng", "chi_sim+eng"], default="chi_sim+eng"
    )
    rebuild = sub.add_parser("rebuild")
    rebuild.add_argument("--tenant", default="tenant_demo")
    rebuild.add_argument("--actor", required=True)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
