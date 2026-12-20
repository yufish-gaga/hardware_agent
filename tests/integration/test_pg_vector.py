"""Real PostgreSQL tests; use a dedicated database, each run owns a random schema."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import timedelta
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from robolog_sentinel_control_api.db import (
    Database,
    DiagnosisJob,
    IngestionJob,
    utc_now,
)
from robolog_sentinel_control_api.repository import (
    LeaseLostError,
    LogRepository,
    OperatorConflictError,
    canonical_request_hash,
)
from robolog_sentinel_diagnosis_worker import DiagnosisWorker
from robolog_sentinel_knowledge.indexing import KnowledgeIndexer
from robolog_sentinel_knowledge.models import KnowledgeDocument
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_log_worker.worker import LogWorker
from robolog_sentinel_operator_sdk import ParserInterpreter, builtin_parser_specs, matcher_accepts
from robolog_sentinel_schemas import RawLogEnvelope, payload_sha256

PG_URL = os.getenv("ROBOLOG_PG_TEST_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="ROBOLOG_PG_TEST_URL not configured")


class FixtureEmbedding:
    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        return [[1.0, *([0.0] * 511)] for _ in texts]


def test_migrations_vector_and_recovery(raw_envelope_data: dict[str, Any]) -> None:
    assert PG_URL is not None
    schema = "test_rag_" + uuid.uuid4().hex
    sync = create_engine(PG_URL.replace("postgresql+asyncpg://", "postgresql+psycopg://"))
    try:
        with sync.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        with sync.connect() as conn:
            conn.execute(text(f"SET search_path TO {schema}, public"))
            conn.commit()
            cfg = Config("alembic.ini")
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0002")
            command.upgrade(cfg, "head")
            conn.commit()
            assert conn.scalar(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))
            assert (
                conn.scalar(
                    text(
                        "SELECT data_type FROM information_schema.columns "
                        "WHERE table_schema=:schema AND table_name='knowledge_chunks' "
                        "AND column_name='embedding'"
                    ),
                    {"schema": schema},
                )
                == "USER-DEFINED"
            )

        async def scenario() -> None:
            db = Database(PG_URL)
            await db.dispose()
            db.engine = create_async_engine(
                PG_URL, connect_args={"server_settings": {"search_path": f"{schema},public"}}
            )
            db.sessions = async_sessionmaker(db.engine, expire_on_commit=False)
            try:
                repo = LogRepository(db.sessions)
                await repo.bootstrap_builtin_operators()
                # Separate repositories cannot share the in-process activation lock.
                # These concurrent sessions exercise the PostgreSQL transaction lock.
                peers = [LogRepository(db.sessions), LogRepository(db.sessions)]
                candidates = []
                for index, peer in enumerate(peers):
                    base = builtin_parser_specs()[0]
                    candidate = base.model_copy(
                        update={
                            "metadata": base.metadata.model_copy(
                                update={"parser_id": f"pg-concurrent-{index}"}
                            )
                        }
                    )
                    candidates.append(candidate)
                    await peer.register_operator(tenant_id="tenant_concurrent", spec=candidate)
                barrier = asyncio.Event()

                async def activate(index: int) -> Any:
                    await barrier.wait()
                    return await peers[index].activate_operator(
                        tenant_id="tenant_concurrent",
                        parser_id=candidates[index].metadata.parser_id,
                        version=candidates[index].metadata.version,
                    )

                tasks = [asyncio.create_task(activate(index)) for index in range(2)]
                barrier.set()
                outcomes = await asyncio.gather(*tasks, return_exceptions=True)
                assert sum(isinstance(outcome, OperatorConflictError) for outcome in outcomes) == 1
                assert (
                    sum(
                        row.status == "active"
                        for row in await repo.list_operators(tenant_id="tenant_concurrent")
                    )
                    == 1
                )
                payload = {
                    "rpm": 10,
                    "current_a": 13,
                    "temperature_c": 65,
                    "status": "STALLED",
                    "error_code": "E_STALL",
                }
                env = RawLogEnvelope.model_validate(
                    {**raw_envelope_data, "payload": payload, "raw_hash": payload_sha256(payload)}
                )
                data = env.model_dump(mode="json")
                job = (
                    await repo.create_ingestion(
                        payload=data,
                        idempotency_key="pg-job",
                        request_hash=canonical_request_hash(data),
                        raw_log_id=env.raw_log_id,
                    )
                ).job
                async with repo.event_lock(tenant_id=env.tenant_id, robot_id=env.robot_id):
                    async with db.sessions() as session:
                        name = json.dumps([env.tenant_id, env.robot_id], separators=(",", ":"))
                        assert not await session.scalar(
                            text("SELECT pg_try_advisory_lock(hashtextextended(:name, 0))"),
                            {"name": name},
                        )
                await LogWorker(repo, batch_size=1).drain_once()
                assert (await repo.get_ingestion(job.job_id)).status == "succeeded"  # type: ignore[union-attr]
                old = await repo.claim_diagnosis(worker_id="diagnosis-same")
                assert old is not None
                async with db.sessions() as session, session.begin():
                    record = await session.get(DiagnosisJob, old.job_id)
                    assert record is not None
                    record.lease_expires_at = utc_now() - timedelta(seconds=1)
                new = await repo.claim_diagnosis(worker_id="diagnosis-same")
                assert new is not None and new.attempts == 2
                with pytest.raises(LeaseLostError):
                    await repo.fail_diagnosis(
                        old.job_id, worker_id="diagnosis-same", generation=old.attempts, error="old"
                    )
                async with db.sessions() as session, session.begin():
                    record = await session.get(DiagnosisJob, old.job_id)
                    assert record is not None
                    record.lease_expires_at = utc_now() - timedelta(seconds=1)
                assert await DiagnosisWorker(repo).drain_once() == 1
                knowledge = KnowledgeRepository(db.sessions)
                doc = await knowledge.import_document(
                    KnowledgeDocument(
                        source="pg-test",
                        source_version="1",
                        content="# E_STALL\nInspect obstruction.",
                        vendor="aurora",
                        hardware_type="motor",
                        model="AR-M1",
                        firmware={"min_version": "1.2.0", "max_version_exclusive": "2.0.0"},
                    )
                )
                await knowledge.review(doc.document_id, approved=True, actor_id="reviewer")
                await KnowledgeIndexer(knowledge, FixtureEmbedding()).drain_once()
                spec = next(spec for spec in builtin_parser_specs() if matcher_accepts(spec, env))
                log = ParserInterpreter().parse(spec, env)
                found = await knowledge.retrieve(
                    logs=[log], error_codes=set(), vector=[1.0, *([0.0] * 511)]
                )
                assert len(found) == 1 and found[0].document_id == doc.document_id
                lexical = await knowledge.retrieve(
                    logs=[log],
                    error_codes={"E_STALL"},
                    vector=None,
                    query_text="Inspect obstruction",
                )
                assert lexical and lexical[0].document_id == doc.document_id
                assert not await knowledge.retrieve(
                    logs=[log.model_copy(update={"firmware": "2.0.0"})],
                    error_codes={"E_STALL"},
                    vector=[1.0, *([0.0] * 511)],
                )
                async with db.engine.begin() as connection:
                    await connection.execute(
                        text(
                            "CREATE INDEX ix_pg_test_hnsw "
                            "ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)"
                        )
                    )
                statements: list[str] = []

                def record_sql(
                    conn: Any,
                    cursor: Any,
                    statement: str,
                    parameters: Any,
                    context: Any,
                    executemany: bool,
                ) -> None:
                    statements.append(statement)

                event.listen(db.engine.sync_engine, "before_cursor_execute", record_sql)
                try:
                    await knowledge.retrieve(
                        logs=[log],
                        error_codes=set(),
                        vector=[1.0, *([0.0] * 511)],
                        vector_search="exact",
                    )
                    assert any(
                        "SET LOCAL enable_indexscan = off" in statement for statement in statements
                    )
                finally:
                    event.remove(db.engine.sync_engine, "before_cursor_execute", record_sql)
                approximate = await knowledge.retrieve(
                    logs=[log],
                    error_codes=set(),
                    vector=[1.0, *([0.0] * 511)],
                    vector_search="hnsw",
                )
                assert [chunk.chunk_id for chunk in approximate] == [
                    chunk.chunk_id for chunk in found
                ]
                assert not await knowledge.retrieve(
                    logs=[log.model_copy(update={"firmware": "2.0.0"})],
                    error_codes=set(),
                    vector=[1.0, *([0.0] * 511)],
                    vector_search="hnsw",
                )
                async with db.sessions() as session:
                    assert await session.scalar(select(IngestionJob.status)) == "succeeded"
            finally:
                await db.dispose()

        asyncio.run(scenario())
    finally:
        with sync.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        sync.dispose()
