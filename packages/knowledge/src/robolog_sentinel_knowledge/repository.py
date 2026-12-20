"""Reviewed knowledge and atomic index publication in the existing database."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import (
    and_,
    case,
    cast,
    delete,
    func,
    literal,
    literal_column,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement

from robolog_sentinel_control_api.db import (
    KnowledgeChunkRecord,
    KnowledgeDocumentRecord,
    KnowledgeIndexJob,
    Vector512,
    utc_now,
)
from robolog_sentinel_control_api.repository import LeaseLostError
from robolog_sentinel_schemas import CanonicalLog

from .chunking import split_document
from .embedding import INDEX_VERSION, validate_vector
from .models import KnowledgeChunk, KnowledgeDocument, document_applies
from .search import bm25, tokens


class KnowledgeRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def import_document(self, document: KnowledgeDocument) -> KnowledgeDocumentRecord:
        split_document(document.content)
        serialized = document.model_dump_json()
        doc_id = hashlib.sha256(serialized.encode()).hexdigest()
        async with self.sessions() as session, session.begin():
            existing = await session.get(KnowledgeDocumentRecord, doc_id)
            if existing is not None:
                return existing
            record = KnowledgeDocumentRecord(
                document_id=doc_id,
                tenant_id=document.tenant_id,
                vendor=document.vendor,
                hardware_type=document.hardware_type.value,
                model=document.model,
                content_hash=hashlib.sha256(document.content.encode()).hexdigest(),
                document=document.model_dump(mode="json"),
            )
            session.add(record)
            await session.flush()
            return record

    async def list_documents(self, tenant_id: str) -> list[KnowledgeDocumentRecord]:
        async with self.sessions() as session:
            return list(
                (
                    await session.scalars(
                        select(KnowledgeDocumentRecord)
                        .where(
                            KnowledgeDocumentRecord.tenant_id == tenant_id,
                        )
                        .order_by(KnowledgeDocumentRecord.created_at.desc())
                        .limit(200)
                    )
                ).all()
            )

    async def get_document(self, document_id: str) -> KnowledgeDocumentRecord | None:
        async with self.sessions() as session:
            return await session.get(KnowledgeDocumentRecord, document_id)

    async def index_statuses(self, document_ids: list[str]) -> dict[str, dict[str, object]]:
        if not document_ids:
            return {}
        job = KnowledgeIndexJob
        ranked = (
            select(
                job.document_id,
                job.job_id,
                job.status,
                job.attempts,
                job.error,
                job.created_at,
                job.lease_expires_at,
                func.row_number()
                .over(
                    partition_by=job.document_id,
                    order_by=(job.created_at.desc(), job.job_id.desc()),
                )
                .label("position"),
            )
            .where(job.document_id.in_(document_ids))
            .subquery()
        )
        async with self.sessions() as session:
            rows = (await session.execute(select(ranked).where(ranked.c.position == 1))).mappings()
            return {
                row["document_id"]: {
                    key: value
                    for key, value in row.items()
                    if key not in {"document_id", "position"}
                }
                for row in rows
            }

    async def review(
        self,
        document_id: str,
        *,
        approved: bool,
        actor_id: str,
        index_version: str = INDEX_VERSION,
    ) -> KnowledgeDocumentRecord:
        async with self.sessions() as session, session.begin():
            record = await session.get(KnowledgeDocumentRecord, document_id, with_for_update=True)
            if record is None:
                raise LookupError(document_id)
            record.review_status = "approved" if approved else "rejected"
            record.reviewed_by = actor_id
            record.approved_at = utc_now() if approved else None
            if approved:
                pending = (
                    await session.scalars(
                        select(KnowledgeIndexJob).where(
                            KnowledgeIndexJob.document_id == document_id,
                            KnowledgeIndexJob.index_version == index_version,
                            KnowledgeIndexJob.status.in_(["pending", "running"]),
                        )
                    )
                ).first()
                if pending is None:
                    session.add(
                        KnowledgeIndexJob(
                            job_id=str(uuid.uuid4()),
                            document_id=document_id,
                            index_version=index_version,
                        )
                    )
            await session.flush()
            return record

    async def claim_index(
        self, *, worker_id: str, lease_seconds: float = 300
    ) -> KnowledgeIndexJob | None:
        now = utc_now()
        async with self.sessions() as session, session.begin():
            await session.execute(
                update(KnowledgeIndexJob)
                .where(
                    KnowledgeIndexJob.status == "running",
                    KnowledgeIndexJob.lease_expires_at <= now,
                    KnowledgeIndexJob.attempts >= 3,
                )
                .values(
                    status="failed",
                    error="final index lease expired",
                    locked_by=None,
                    lease_expires_at=None,
                )
            )
            job = (
                await session.scalars(
                    select(KnowledgeIndexJob)
                    .where(
                        KnowledgeIndexJob.attempts < 3,
                        or_(
                            KnowledgeIndexJob.status == "pending",
                            (KnowledgeIndexJob.status == "running")
                            & (KnowledgeIndexJob.lease_expires_at <= now),
                        ),
                    )
                    .order_by(KnowledgeIndexJob.created_at)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            ).first()
            if job is None:
                return None
            job.status = "running"
            job.attempts += 1
            job.locked_by = worker_id
            job.lease_expires_at = now + timedelta(seconds=lease_seconds)
            return job

    async def renew_index(self, claim: KnowledgeIndexJob, *, lease_seconds: float = 300) -> bool:
        now = utc_now()
        async with self.sessions() as session, session.begin():
            result = await session.execute(
                update(KnowledgeIndexJob)
                .where(
                    KnowledgeIndexJob.job_id == claim.job_id,
                    KnowledgeIndexJob.status == "running",
                    KnowledgeIndexJob.locked_by == claim.locked_by,
                    KnowledgeIndexJob.attempts == claim.attempts,
                    KnowledgeIndexJob.lease_expires_at > now,
                )
                .values(lease_expires_at=now + timedelta(seconds=lease_seconds))
                .returning(KnowledgeIndexJob.job_id)
            )
            return result.scalar_one_or_none() is not None

    @staticmethod
    def _require_lease(job: KnowledgeIndexJob, claim: KnowledgeIndexJob) -> None:
        expiry = job.lease_expires_at
        if (
            job.status != "running"
            or job.locked_by != claim.locked_by
            or job.attempts != claim.attempts
            or expiry is None
            or expiry.replace(tzinfo=utc_now().tzinfo) <= utc_now()
        ):
            raise LeaseLostError("index lease lost")

    async def publish_index(
        self,
        claim: KnowledgeIndexJob,
        chunks: list[KnowledgeChunk],
        vectors: list[list[float]],
    ) -> None:
        if not chunks or len(chunks) != len(vectors):
            raise ValueError("invalid index batch")
        normalized = [validate_vector(row) for row in vectors]
        async with self.sessions() as session, session.begin():
            job = await session.get(KnowledgeIndexJob, claim.job_id, with_for_update=True)
            if job is None:
                raise LookupError(claim.job_id)
            self._require_lease(job, claim)
            doc = await session.get(KnowledgeDocumentRecord, job.document_id, with_for_update=True)
            if doc is None or doc.review_status != "approved":
                job.status = "failed"
                job.error = "document is no longer approved"
                return
            await session.execute(
                delete(KnowledgeChunkRecord).where(
                    KnowledgeChunkRecord.document_id == job.document_id,
                    KnowledgeChunkRecord.index_version == job.index_version,
                )
            )
            for chunk, vector in zip(chunks, normalized, strict=True):
                if chunk.document_id != doc.document_id or chunk.index_version != job.index_version:
                    raise ValueError("index identity mismatch")
                session.add(
                    KnowledgeChunkRecord(
                        chunk_id=chunk.chunk_id,
                        document_id=doc.document_id,
                        index_version=job.index_version,
                        chunk=chunk.model_dump(mode="json"),
                        search_tokens=" " + " ".join(tokens(chunk.content)) + " ",
                        embedding=vector,
                    )
                )
            doc.active_index_version = job.index_version
            job.status = "succeeded"
            job.locked_by = None
            job.lease_expires_at = None
            job.error = None

    async def fail_index(self, claim: KnowledgeIndexJob, error: str) -> None:
        async with self.sessions() as session, session.begin():
            job = await session.get(KnowledgeIndexJob, claim.job_id, with_for_update=True)
            if job is None:
                raise LookupError(claim.job_id)
            self._require_lease(job, claim)
            job.status = "failed"
            job.error = error
            job.locked_by = None
            job.lease_expires_at = None

    async def retrieve(
        self,
        *,
        logs: list[CanonicalLog],
        error_codes: set[str],
        vector: list[float] | None,
        top_k: int = 5,
        exclude_incident_ids: set[str] | None = None,
        approved_before: datetime | None = None,
        query_text: str = "",
        vector_search: Literal["exact", "hnsw"] = "exact",
    ) -> list[KnowledgeChunk]:
        if not logs:
            return []
        if not 1 <= top_k <= 20:
            raise ValueError("top_k must be 1..20")
        if len({log.tenant_id for log in logs}) != 1:
            raise ValueError("retrieval cannot span tenants")
        candidate_limit = max(20, top_k * 4)
        async with self.sessions() as session:
            pg = session.get_bind().dialect.name == "postgresql"
            scope_query = select(
                KnowledgeDocumentRecord.document_id,
                KnowledgeDocumentRecord.vendor,
                KnowledgeDocumentRecord.hardware_type,
                KnowledgeDocumentRecord.model,
                KnowledgeDocumentRecord.document["firmware"].label("firmware"),
            ).where(
                KnowledgeDocumentRecord.tenant_id == logs[0].tenant_id,
                KnowledgeDocumentRecord.review_status == "approved",
                KnowledgeDocumentRecord.active_index_version == INDEX_VERSION,
                or_(
                    *(
                        and_(
                            KnowledgeDocumentRecord.vendor == log.vendor,
                            KnowledgeDocumentRecord.hardware_type == log.hardware_type.value,
                            KnowledgeDocumentRecord.model == log.model,
                        )
                        for log in logs
                    )
                ),
            )
            if exclude_incident_ids:
                scope_query = scope_query.where(
                    func.coalesce(
                        KnowledgeDocumentRecord.document["source_incident_id"].as_string(), ""
                    ).not_in(exclude_incident_ids)
                )
            if approved_before is not None:
                scope_query = scope_query.where(
                    KnowledgeDocumentRecord.approved_at <= approved_before
                )
            allowed = []
            for scope_row in (await session.execute(scope_query)).all():
                scope = KnowledgeDocument(
                    tenant_id=logs[0].tenant_id,
                    source="scope",
                    source_version="1",
                    content="scope",
                    vendor=scope_row.vendor,
                    hardware_type=scope_row.hardware_type,
                    model=scope_row.model,
                    firmware=scope_row.firmware,
                )
                if any(document_applies(scope, log) for log in logs):
                    allowed.append(scope_row.document_id)
            if not allowed:
                return []
            conditions = (
                KnowledgeChunkRecord.document_id.in_(allowed),
                KnowledgeChunkRecord.index_version == INDEX_VERSION,
            )
            query = select(KnowledgeChunkRecord).where(*conditions)
            if pg:
                query = query.options(defer(KnowledgeChunkRecord.embedding))
            by_id: dict[str, KnowledgeChunkRecord] = {}
            scores: dict[str, float] = {}
            similarity: dict[str, float] = {}
            if error_codes:
                matches: list[ColumnElement[bool]]
                if pg:
                    codes = KnowledgeChunkRecord.chunk.op("->")(literal_column("'error_codes'"))
                    matches = [codes.bool_op("?")(code) for code in sorted(error_codes)]
                else:
                    values = func.json_each(KnowledgeChunkRecord.chunk["error_codes"]).table_valued(
                        "key", "value"
                    )
                    matches = [
                        select(literal(1))
                        .select_from(values)
                        .where(values.c.value == code)
                        .correlate(KnowledgeChunkRecord)
                        .exists()
                        for code in sorted(error_codes)
                    ]
                match_count: ColumnElement[int] = literal(0)
                for match in matches:
                    match_count = match_count + case((match, 1), else_=0)
                exact = list(
                    (
                        await session.scalars(
                            query.where(or_(*matches))
                            .order_by(match_count.desc(), KnowledgeChunkRecord.chunk_id)
                            .limit(candidate_limit)
                        )
                    ).all()
                )
                for rank, row in enumerate(exact, 1):
                    by_id[row.chunk_id] = row
                    scores[row.chunk_id] = 1 / (60 + rank)
                    similarity[row.chunk_id] = 1
            terms = sorted(set(tokens(query_text)))
            if terms:
                if pg:
                    vocabulary = func.to_tsvector(
                        literal_column("'simple'::regconfig"), KnowledgeChunkRecord.search_tokens
                    )
                    search = func.to_tsquery(
                        literal_column("'simple'::regconfig"), " | ".join(terms)
                    )
                    lexical_query = query.where(vocabulary.bool_op("@@")(search)).order_by(
                        func.ts_rank(vocabulary, search).desc(), KnowledgeChunkRecord.chunk_id
                    )
                else:
                    lexical_query = query.where(
                        or_(
                            *(
                                KnowledgeChunkRecord.search_tokens.contains(
                                    " " + term + " ", autoescape=True
                                )
                                for term in terms
                            )
                        )
                    ).order_by(KnowledgeChunkRecord.chunk_id)
                lexical_rows = list(
                    (await session.scalars(lexical_query.limit(candidate_limit))).all()
                )
                lexical = bm25(query_text, [row.chunk["content"] for row in lexical_rows])
                ordered_lexical = sorted(
                    zip(lexical_rows, lexical, strict=True),
                    key=lambda pair: (-pair[1], pair[0].chunk_id),
                )[:top_k]
                for rank, (row, score) in enumerate(ordered_lexical, 1):
                    if score <= 0:
                        continue
                    by_id[row.chunk_id] = row
                    scores[row.chunk_id] = scores.get(row.chunk_id, 0) + 1 / (60 + rank)
                    similarity[row.chunk_id] = max(
                        similarity.get(row.chunk_id, 0), score / (score + 1)
                    )
            if vector is not None:
                vector = validate_vector(vector)
                if pg:
                    distance = KnowledgeChunkRecord.embedding.op("<=>")(
                        cast(literal(json.dumps(vector)), Vector512())
                    )
                    if vector_search == "hnsw":
                        await session.execute(
                            text("SET LOCAL hnsw.iterative_scan = 'strict_order'")
                        )
                        await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
                    else:
                        await session.execute(text("SET LOCAL enable_indexscan = off"))
                    ordered = (
                        await session.execute(
                            query.add_columns(distance.label("distance"))
                            .order_by(
                                distance,
                                *(
                                    [KnowledgeChunkRecord.chunk_id]
                                    if vector_search == "exact"
                                    else []
                                ),
                            )
                            .limit(top_k)
                        )
                    ).all()
                    if vector_search == "hnsw" and len(ordered) < top_k:
                        available = int(
                            await session.scalar(
                                select(func.count())
                                .select_from(KnowledgeChunkRecord)
                                .where(*conditions)
                            )
                            or 0
                        )
                        if len(ordered) < min(top_k, available):
                            await session.execute(text("SET LOCAL enable_indexscan = off"))
                            ordered = (
                                await session.execute(
                                    query.add_columns(distance.label("distance"))
                                    .order_by(distance, KnowledgeChunkRecord.chunk_id)
                                    .limit(top_k)
                                )
                            ).all()
                    semantic = [(row[0], min(1.0, max(0.0, 1 - float(row[1])))) for row in ordered]
                else:
                    # SQLite has no vector index; stream vectors and keep bounded winners.
                    winners: list[tuple[str, float]] = []
                    stream = await session.stream(
                        select(KnowledgeChunkRecord.chunk_id, KnowledgeChunkRecord.embedding)
                        .where(*conditions)
                        .execution_options(yield_per=100)
                    )
                    async for identifier, stored in stream:
                        relevance = min(
                            1.0,
                            max(
                                0.0,
                                sum(
                                    a * b
                                    for a, b in zip(validate_vector(stored), vector, strict=True)
                                ),
                            ),
                        )
                        winners.append((identifier, relevance))
                        winners.sort(key=lambda item: (-item[1], item[0]))
                        del winners[top_k:]
                    await stream.close()
                    picked = list(
                        (
                            await session.scalars(
                                query.where(
                                    KnowledgeChunkRecord.chunk_id.in_([item[0] for item in winners])
                                )
                            )
                        ).all()
                    )
                    relevance_by_id = dict(winners)
                    semantic = sorted(
                        [(row, relevance_by_id[row.chunk_id]) for row in picked],
                        key=lambda pair: (-pair[1], pair[0].chunk_id),
                    )
                for rank, (row, relevance) in enumerate(semantic, 1):
                    if relevance < 0.4:
                        continue
                    by_id[row.chunk_id] = row
                    scores[row.chunk_id] = scores.get(row.chunk_id, 0) + 1 / (60 + rank)
                    similarity[row.chunk_id] = max(similarity.get(row.chunk_id, 0), relevance)
            ordered_ids = sorted(scores, key=lambda key: (-scores[key], key))[:top_k]
            return [
                KnowledgeChunk.model_validate(by_id[key].chunk).model_copy(
                    update={"relevance": similarity[key]}
                )
                for key in ordered_ids
            ]
