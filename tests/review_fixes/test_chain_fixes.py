from __future__ import annotations

import asyncio
import copy
import random
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import create_engine, event, select, text

from robolog_sentinel_agent_a.models import FieldEvidence, GeneratedParserSpec, VendorDocument
from robolog_sentinel_agent_a.service import AgentAService
from robolog_sentinel_agent_b import AgentBService, EvidencePack
from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import (
    Base,
    Database,
    DiagnosisJob,
    IncidentRecord,
    KnowledgeChunkRecord,
    KnowledgeDocumentRecord,
    KnowledgeIndexJob,
    WorkerHeartbeatRecord,
    utc_now,
)
from robolog_sentinel_control_api.repository import LogRepository, OperatorConflictError
from robolog_sentinel_detectors import DetectorEngine
from robolog_sentinel_knowledge.embedding import INDEX_VERSION, validate_vector
from robolog_sentinel_knowledge.indexing import KnowledgeIndexer
from robolog_sentinel_knowledge.models import KnowledgeChunk, KnowledgeDocument
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_operator_sdk import ParserInterpreter, builtin_parser_specs, matcher_accepts
from robolog_sentinel_schemas import ParserSpec, RawLogEnvelope, payload_sha256


@asynccontextmanager
async def database(tmp_path: Path) -> AsyncIterator[Database]:
    async def tick() -> None:
        while True:
            await asyncio.sleep(0.001)

    ticker = asyncio.create_task(tick())
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'fixes.db'}")
    await db.initialize()
    try:
        yield db
    finally:
        await db.dispose()
        ticker.cancel()
        with suppress(asyncio.CancelledError):
            await ticker


def spec(data: dict[str, Any], parser: str, version: str, model: str) -> ParserSpec:
    value = copy.deepcopy(data)
    value["metadata"].update(parser_id=parser, version=version)
    value["matchers"][0]["model_pattern"] = "^" + model + "$"
    return ParserSpec.model_validate(value)


def pack(data: dict[str, Any]) -> EvidencePack:
    payload = {
        "rpm": 10,
        "current_a": 13,
        "temperature_c": 65,
        "status": "STALLED",
        "error_code": "E_STALL",
    }
    env = RawLogEnvelope.model_validate(
        {**data, "payload": payload, "raw_hash": payload_sha256(payload)}
    )
    selected = next(value for value in builtin_parser_specs() if matcher_accepts(value, env))
    log = ParserInterpreter().parse(selected, env)
    return EvidencePack(candidate_events=DetectorEngine().detect(log), canonical_logs=[log])


def document(content: str = "# E_STALL\n电机堵转检查机械阻塞。") -> KnowledgeDocument:
    return KnowledgeDocument(
        source="review/manual",
        source_version="1",
        content=content,
        vendor="aurora",
        hardware_type="motor",
        model="AR-M1",
        firmware={"min_version": "1.2.0", "max_version_exclusive": "2.0.0"},
    )


class Embedding:
    def __init__(self, vector: list[float] | None = None) -> None:
        self.vector = vector or [1.0, *([0.0] * 511)]

    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        return [self.vector for _ in texts]


def test_conflicting_rollback_is_atomic(
    tmp_path: Path, parser_spec_data: dict[str, Any], raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = LogRepository(db.sessions)
            for candidate in [
                spec(parser_spec_data, "parser-a", "1.0.0", "AR-M1"),
                spec(parser_spec_data, "parser-a", "2.0.0", "AR-M2"),
                spec(parser_spec_data, "parser-b", "1.0.0", "AR-M1"),
            ]:
                await repo.register_operator(tenant_id="tenant_demo", spec=candidate)
                await repo.activate_operator(
                    tenant_id="tenant_demo",
                    parser_id=candidate.metadata.parser_id,
                    version=candidate.metadata.version,
                )
            with pytest.raises(OperatorConflictError):
                await repo.rollback_operator(tenant_id="tenant_demo", parser_id="parser-a")
            assert (
                await repo.get_operator(
                    tenant_id="tenant_demo", parser_id="parser-a", version="2.0.0"
                )
            ).status == "active"
            selected = await repo.resolve_active_operator(
                RawLogEnvelope.model_validate(raw_envelope_data)
            )
            assert selected.metadata.parser_id == "parser-b"

    asyncio.run(scenario())


def test_prerelease_and_concurrent_activations_keep_one_match(
    tmp_path: Path, parser_spec_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = LogRepository(db.sessions)
            for parser in ["rc-a", "rc-b"]:
                value = spec(parser_spec_data, parser, "1.0.0", "AR-M1").model_dump(mode="json")
                value["matchers"][0]["firmware"] = {
                    "min_version": "1.2.0-rc.1",
                    "max_version_exclusive": "1.2.0",
                }
                await repo.register_operator(
                    tenant_id="tenant_rc", spec=ParserSpec.model_validate(value)
                )
            results = await asyncio.gather(
                *(
                    repo.activate_operator(tenant_id="tenant_rc", parser_id=parser, version="1.0.0")
                    for parser in ["rc-a", "rc-b"]
                ),
                return_exceptions=True,
            )
            assert sum(isinstance(result, OperatorConflictError) for result in results) == 1
            active = [
                row
                for row in await repo.list_operators(tenant_id="tenant_rc")
                if row.status == "active"
            ]
            assert len(active) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("invalid", ["identity", "sample", "none"])
def test_agent_a_independently_validates_and_persists_samples(
    tmp_path: Path, parser_spec_data: dict[str, Any], invalid: str
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = LogRepository(db.sessions)
            value = spec(parser_spec_data, "generated", "1.0.0", "AR-M1").model_dump(mode="json")
            if invalid == "identity":
                value["matchers"][0]["vendor"] = "wrong_vendor"
            if invalid == "sample":
                value["extractors"][0]["source"] = "$.speed"
                value["test_cases"][0]["input_payload"] = {"speed": 1200}

            class Generator:
                async def generate(self, doc: VendorDocument, **kwargs: Any) -> GeneratedParserSpec:
                    return GeneratedParserSpec(
                        parser_spec=value,
                        evidence=[
                            FieldEvidence(
                                field="rpm", quote="rpm is numeric", line_start=1, line_end=1
                            )
                        ],
                    )

            doc = VendorDocument(
                document_id="vendor",
                tenant_id="tenant_demo",
                filename="manual.md",
                content="rpm is numeric",
                vendor="aurora",
                hardware_type="motor",
                model="AR-M1",
                firmware="1.2.0",
                content_type="application/json",
                sample_payloads=[{"rpm": 1200}],
            )
            report = await AgentAService(
                generator=Generator(), repository=repo, checkpointer=InMemorySaver(), max_repairs=0
            ).start(doc)
            if invalid == "none":
                assert report.status == "review_required"
                record = await repo.get_operator(
                    tenant_id="tenant_demo", parser_id="generated", version="1.0.0"
                )
                assert record.test_report["uploaded_samples"] == {
                    "total": 1,
                    "failed": 0,
                    "results": [{"index": 0, "errors": []}],
                }
                assert record.test_report["document_hash"] == report.document_hash
            else:
                assert report.status == "failed"
                assert (
                    await repo.get_operator(
                        tenant_id="tenant_demo", parser_id="generated", version="1.0.0"
                    )
                    is None
                )
                assert any(
                    ("device identity" if invalid == "identity" else "uploaded sample") in error
                    for error in report.validation_errors
                )

    asyncio.run(scenario())


def test_cosine_rounding_cannot_break_rule_fallback(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = KnowledgeRepository(db.sessions)
            doc = await repo.import_document(document())
            await repo.review(doc.document_id, approved=True, actor_id="reviewer")
            vector = validate_vector([random.Random(i).uniform(-1, 1) for i in range(512)])
            await KnowledgeIndexer(repo, Embedding(vector)).drain_once()
            evidence = pack(raw_envelope_data)
            chunks = await repo.retrieve(
                logs=evidence.canonical_logs, error_codes=set(), vector=vector
            )
            assert chunks and 0 <= chunks[0].relevance <= 1
            KnowledgeChunk.model_validate(chunks[0].model_dump())
            incident = await AgentBService().analyze(
                evidence.model_copy(update={"knowledge_chunks": chunks})
            )
            assert incident.diagnosis_status == "fallback"

    asyncio.run(scenario())


def test_retrieval_hydrates_bounded_candidates_and_no_document_bodies(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = KnowledgeRepository(db.sessions)
            doc = await repo.import_document(
                document("".join(f"# Section {i}\n电机堵转检查机械阻塞。\n" for i in range(120)))
            )
            await repo.review(doc.document_id, approved=True, actor_id="reviewer")
            await KnowledgeIndexer(repo, Embedding()).drain_once()
            loads = {"documents": 0, "chunks": 0}

            def doc_loaded(*args: Any) -> None:
                loads["documents"] += 1

            def chunk_loaded(*args: Any) -> None:
                loads["chunks"] += 1

            event.listen(KnowledgeDocumentRecord, "load", doc_loaded)
            event.listen(KnowledgeChunkRecord, "load", chunk_loaded)
            try:
                found = await repo.retrieve(
                    logs=pack(raw_envelope_data).canonical_logs,
                    error_codes=set(),
                    vector=None,
                    query_text="电机堵转",
                )
                assert len(found) == 5 and loads["documents"] == 0 and loads["chunks"] <= 20
            finally:
                event.remove(KnowledgeDocumentRecord, "load", doc_loaded)
                event.remove(KnowledgeChunkRecord, "load", chunk_loaded)

    asyncio.run(scenario())


def test_incident_list_queries_current_diagnoses_in_one_batch(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            now = utc_now()
            async with db.sessions() as session, session.begin():
                for i in range(20):
                    session.add(
                        IncidentRecord(
                            incident_id=f"inc-{i}",
                            tenant_id="tenant_demo",
                            robot_id="robot",
                            start_time=now,
                            end_time=now,
                            evidence_version=2,
                            incident={"diagnosis_status": "pending"},
                        )
                    )
                    for version in [1, 2]:
                        session.add(
                            DiagnosisJob(
                                job_id=f"job-{i}-{version}",
                                incident_id=f"inc-{i}",
                                evidence_version=version,
                                evidence={},
                                evidence_hash="a" * 64,
                                status="fallback" if version == 1 else "succeeded",
                            )
                        )
            queries = []

            def query(
                conn: Any,
                cursor: Any,
                statement: str,
                parameters: Any,
                context: Any,
                executemany: bool,
            ) -> None:
                if statement.lstrip().upper().startswith("SELECT"):
                    queries.append(statement)

            event.listen(db.engine.sync_engine, "before_cursor_execute", query)
            try:
                rows = await LogRepository(db.sessions).list_incidents(
                    tenant_id="tenant_demo", robot_id=None, limit=50, offset=0
                )
                assert len(rows) == 20 and len(queries) == 2
                assert all(row.incident["diagnosis_status"] == "succeeded" for row in rows)
            finally:
                event.remove(db.engine.sync_engine, "before_cursor_execute", query)

    asyncio.run(scenario())


def test_pipeline_health_backlog_and_latest_index_failure(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = LogRepository(db.sessions)
            knowledge = KnowledgeRepository(db.sessions)
            doc = await knowledge.import_document(document())
            async with db.sessions() as session, session.begin():
                session.add_all(
                    [
                        KnowledgeIndexJob(
                            job_id="old",
                            document_id=doc.document_id,
                            index_version=INDEX_VERSION,
                            status="pending",
                            created_at=utc_now() - timedelta(seconds=600),
                        ),
                        KnowledgeIndexJob(
                            job_id="latest",
                            document_id=doc.document_id,
                            index_version=INDEX_VERSION,
                            status="failed",
                            error="<img src=x onerror=alert(1)>",
                            attempts=1,
                            created_at=utc_now(),
                        ),
                    ]
                )
            app = create_app(Settings(initialize_database=False), repository_override=repo)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    assert (await client.get("/health/ready")).status_code == 200
                    assert (await client.get("/health/pipeline")).status_code == 503
                    for name in ["worker-test", "diagnosis-test"]:
                        await repo.heartbeat(name, started_at=utc_now())
                    response = await client.get("/health/pipeline")
                    assert response.status_code == 200
                    assert response.json()["consumers"]["dispatcher"]["state"] == "disabled"
                    assert response.json()["queues"]["index"]["oldest_pending_age_seconds"] >= 599
                    row = (await client.get("/v1/knowledge/documents")).json()[0]
                    assert (
                        row["index_job"]["status"] == "failed"
                        and "<img" in row["index_job"]["error"]
                    )
                    metrics = (await client.get("/v1/metrics/summary")).json()
                    assert metrics["knowledge_index_jobs"]["failed"] == 1
                    async with db.sessions() as session, session.begin():
                        heartbeat = await session.get(WorkerHeartbeatRecord, "diagnosis-test")
                        heartbeat.last_seen_at = utc_now() - timedelta(seconds=90)
                    stale = await client.get("/health/pipeline")
                    assert (
                        stale.status_code == 503
                        and stale.json()["consumers"]["diagnosis"]["state"] == "stale"
                    )

    asyncio.run(scenario())


def test_celery_parent_has_idle_heartbeat_and_cleans_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from robolog_sentinel_diagnosis_worker import queue

    engine = create_engine(f"sqlite:///{tmp_path / 'celery.db'}")
    Base.metadata.create_all(engine)
    engine.dispose()
    monkeypatch.setattr(
        queue, "settings", Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'celery.db'}")
    )
    cancelled = []
    timer = SimpleNamespace(
        call_repeatedly=lambda *args: SimpleNamespace(cancel=lambda: cancelled.append(True))
    )
    pulse = queue.ConsumerHeartbeat(None)
    pulse.start(SimpleNamespace(timer=timer))
    with pulse.engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM worker_heartbeats")) == 1
    pulse.pulse()
    pulse.stop(None)
    assert cancelled == [True] and pulse.engine is None


def test_migration_backfills_scopes_and_terms_without_reembedding(tmp_path: Path) -> None:
    import hashlib

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import MetaData, Table, inspect

    from robolog_sentinel_knowledge.embedding import MODEL, REVISION
    from robolog_sentinel_knowledge.search import tokens

    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    original = document()
    now = utc_now()
    chunk = KnowledgeChunk(
        chunk_id="old-chunk",
        document_id="old-doc",
        tenant_id="tenant_demo",
        content=original.content,
        content_hash=hashlib.sha256(original.content.encode()).hexdigest(),
        source=original.source,
        source_version=original.source_version,
        vendor=original.vendor,
        hardware_type=original.hardware_type,
        model=original.model,
        firmware=original.firmware,
        start_line=1,
        end_line=2,
        error_codes=["E_STALL"],
        index_version=INDEX_VERSION,
        embedding_model=MODEL,
        embedding_revision=REVISION,
        approved_at=now,
    )
    with engine.connect() as connection:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0005")
        metadata = MetaData()
        docs = Table("knowledge_documents", metadata, autoload_with=connection)
        chunks = Table("knowledge_chunks", metadata, autoload_with=connection)
        vector = [1.0, *([0.0] * 511)]
        connection.execute(
            docs.insert().values(
                document_id="old-doc",
                tenant_id="tenant_demo",
                content_hash=hashlib.sha256(original.content.encode()).hexdigest(),
                document=original.model_dump(mode="json"),
                review_status="approved",
                reviewed_by="reviewer",
                approved_at=now,
                active_index_version=INDEX_VERSION,
                created_at=now,
            )
        )
        connection.execute(
            chunks.insert().values(
                chunk_id="old-chunk",
                document_id="old-doc",
                index_version=INDEX_VERSION,
                chunk=chunk.model_dump(mode="json"),
                embedding=vector,
            )
        )
        connection.commit()
        command.upgrade(cfg, "head")
        connection.commit()
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0006"
        assert connection.execute(
            text("SELECT vendor, hardware_type, model FROM knowledge_documents")
        ).one() == ("aurora", "motor", "AR-M1")
        assert (
            connection.scalar(text("SELECT search_tokens FROM knowledge_chunks"))
            == " " + " ".join(tokens(original.content)) + " "
        )
        refreshed = Table("knowledge_chunks", MetaData(), autoload_with=connection)
        assert connection.scalar(select(refreshed.c.embedding)) == vector
        assert "ix_knowledge_scope" in {
            item["name"] for item in inspect(connection).get_indexes("knowledge_documents")
        }
    engine.dispose()


def test_agent_a_requires_real_samples_before_calling_generator(
    tmp_path: Path, parser_spec_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:

            class Generator:
                async def generate(
                    self, document: VendorDocument, **kwargs: Any
                ) -> GeneratedParserSpec:
                    pytest.fail("must not spend model calls without independent samples")

            agent = AgentAService(
                generator=Generator(),
                repository=LogRepository(db.sessions),
                checkpointer=InMemorySaver(),
            )
            doc = VendorDocument(
                document_id="no-samples",
                tenant_id="tenant_demo",
                filename="manual.md",
                content="rpm is numeric",
                vendor="aurora",
                hardware_type="motor",
                model="AR-M1",
                firmware="1.2.0",
                content_type="application/json",
            )
            with pytest.raises(ValueError, match="independent uploaded sample"):
                await agent.start(doc)

    asyncio.run(scenario())


def test_regex_wildcards_are_not_mistaken_for_literal_models(
    tmp_path: Path, parser_spec_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = LogRepository(db.sessions)
            for parser, pattern in [("wild", "^AR.M1$"), ("literal", "^ARXM1$")]:
                data = copy.deepcopy(parser_spec_data)
                data["metadata"]["parser_id"] = parser
                data["matchers"][0]["model_pattern"] = pattern
                await repo.register_operator(
                    tenant_id="regex", spec=ParserSpec.model_validate(data)
                )
            await repo.activate_operator(tenant_id="regex", parser_id="wild", version="1.0.0")
            with pytest.raises(OperatorConflictError):
                await repo.activate_operator(
                    tenant_id="regex", parser_id="literal", version="1.0.0"
                )
            for parser, pattern in [("dot-a", r"^AR\.M1$"), ("dot-b", r"^AR\.M2$")]:
                data = copy.deepcopy(parser_spec_data)
                data["metadata"]["parser_id"] = parser
                data["matchers"][0]["model_pattern"] = pattern
                await repo.register_operator(
                    tenant_id="escaped", spec=ParserSpec.model_validate(data)
                )
                await repo.activate_operator(tenant_id="escaped", parser_id=parser, version="1.0.0")

    asyncio.run(scenario())


def test_celery_pipeline_requires_dispatcher_and_reports_database_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        async with database(tmp_path) as db:
            repo = LogRepository(db.sessions)
            settings = Settings(
                initialize_database=False,
                queue_backend="celery",
                celery_broker_url="memory://",
                rag_enabled=True,
            )
            app = create_app(settings, repository_override=repo)
            for worker in ["worker-test", "celery-diagnosis-test"]:
                await repo.heartbeat(worker, started_at=utc_now())
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    assert (await client.get("/health/pipeline")).status_code == 503
                    await repo.heartbeat("dispatcher-test", started_at=utc_now())
                    ready = await client.get("/health/pipeline")
                    assert ready.status_code == 200
                    assert ready.json()["consumers"]["index"]["state"] == "running"

                    async def unavailable() -> bool:
                        return False

                    monkeypatch.setattr(repo, "database_ready", unavailable)

                    async def unusable_heartbeat() -> Any:
                        raise AssertionError("database is already known to be unavailable")

                    monkeypatch.setattr(repo, "worker_available", unusable_heartbeat)
                    monkeypatch.setattr(repo, "consumer_status", unusable_heartbeat)
                    outage = await client.get("/health/pipeline")
                    assert outage.status_code == 503 and outage.json()["status"] == "unavailable"
                    assert (await client.get("/health/ready")).status_code == 503

    asyncio.run(scenario())
