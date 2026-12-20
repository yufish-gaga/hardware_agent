from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from robolog_sentinel_agent_b import AgentBConclusion, AgentBService, EvidencePack
from robolog_sentinel_control_api.db import Database
from robolog_sentinel_knowledge.chunking import split_document
from robolog_sentinel_knowledge.embedding import INDEX_VERSION, MODEL, REVISION, validate_vector
from robolog_sentinel_knowledge.indexing import KnowledgeIndexer
from robolog_sentinel_knowledge.models import KnowledgeChunk, KnowledgeDocument
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_knowledge.retrieval import KnowledgeRetriever
from robolog_sentinel_operator_sdk import ParserInterpreter, builtin_parser_specs, matcher_accepts
from robolog_sentinel_schemas import CanonicalLog, RawLogEnvelope
from robolog_sentinel_schemas.models import CandidateEvent, RootCause


async def with_ticker(scenario: Awaitable[None]) -> None:
    async def tick() -> None:
        while True:
            await asyncio.sleep(0.001)

    task = asyncio.create_task(tick())
    try:
        await scenario
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class FixtureEmbedding:
    """Contract fixture; provides no evidence of real semantic retrieval quality."""

    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        return [[1.0, *([0.0] * 511)] for _ in texts]


def log_from(data: dict[str, Any]) -> CanonicalLog:
    env = RawLogEnvelope.model_validate(data)
    spec = next(spec for spec in builtin_parser_specs() if matcher_accepts(spec, env))
    return ParserInterpreter().parse(spec, env)


def document(**overrides: Any) -> KnowledgeDocument:
    return KnowledgeDocument.model_validate(
        {
            "source": "fixture/manual.md",
            "source_version": "1",
            "content": "# E_STALL\n原因:机械阻塞。\n步骤:检查驱动路径。",
            "vendor": "aurora",
            "hardware_type": "motor",
            "model": "AR-M1",
            "firmware": {"min_version": "1.2.0", "max_version_exclusive": "2.0.0"},
            **overrides,
        }
    )


def test_chunking_keeps_faults_and_original_lines() -> None:
    chunks = split_document("# E_STALL\n阻塞\n检查路径\n\n# E_OVERHEAT\n检查散热")
    assert len(chunks) == 2
    assert (chunks[0].start_line, chunks[0].end_line) == (1, 4)
    assert chunks[0].error_codes == ["E_STALL"]
    assert chunks[1].start_line == 5
    with pytest.raises(ValueError, match="exceeds"):
        split_document("# E_STALL\n" + "x" * 50, max_chars=20)
    with pytest.raises(ValueError):
        split_document("  ")
    with pytest.raises(ValueError):
        validate_vector([float("nan")] * 512)
    with pytest.raises(ValueError):
        validate_vector([0.0] * 512)


def test_review_index_scope_cutoff_and_self_leakage(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        db = Database(f"sqlite+aiosqlite:///{tmp_path / 'knowledge.db'}")
        await db.initialize()
        try:
            repo = KnowledgeRepository(db.sessions)
            indexer = KnowledgeIndexer(repo, FixtureEmbedding())
            good = await repo.import_document(document())
            pending = await repo.import_document(document(source="pending"))
            for doc in (
                document(vendor="nebula"),
                document(model="AR-M2"),
                document(tenant_id="other"),
                document(firmware={"min_version": "2.0.0"}),
                document(source_incident_id="target"),
            ):
                row = await repo.import_document(doc)
                await repo.review(row.document_id, approved=True, actor_id="reviewer")
            await repo.review(good.document_id, approved=True, actor_id="reviewer")
            while await indexer.drain_once():
                pass
            log = log_from(raw_envelope_data)
            result = await repo.retrieve(
                logs=[log], error_codes={"E_STALL"}, vector=None, exclude_incident_ids={"target"}
            )
            assert len(result) == 1 and result[0].document_id == good.document_id
            assert result[0].embedding_revision == REVISION
            assert all(row.document_id != pending.document_id for row in result)
            vector_result = await repo.retrieve(
                logs=[log],
                error_codes=set(),
                vector=[1.0, *([0.0] * 511)],
                exclude_incident_ids={"target"},
            )
            assert len(vector_result) == 1
            assert (
                await repo.retrieve(
                    logs=[log],
                    error_codes={"E_STALL"},
                    vector=None,
                    approved_before=datetime(2020, 1, 1, tzinfo=UTC),
                )
                == []
            )
            await repo.review(good.document_id, approved=False, actor_id="reviewer")
            assert (
                await repo.retrieve(
                    logs=[log],
                    error_codes={"E_STALL"},
                    vector=None,
                    exclude_incident_ids={"target"},
                )
                == []
            )
        finally:
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def pack_from(data: dict[str, Any]) -> EvidencePack:
    log = log_from(data)
    event = CandidateEvent(
        event_id="evt-real",
        tenant_id=log.tenant_id,
        robot_id=log.robot_id,
        event_type="motor_stall",
        start_time=log.event_time,
        end_time=log.event_time,
        component_ids=[log.component_id],
        severity="critical",
        anomaly_score=0.95,
        detector_id="rules",
        detector_version="1.0.0",
        evidence_log_ids=[log.log_id],
        dedup_key="stall",
        ttl_seconds=300,
    )
    text = "机械阻塞;检查驱动路径。"
    chunk = KnowledgeChunk(
        chunk_id="chunk-real",
        document_id="doc-real",
        tenant_id=log.tenant_id,
        content=text,
        content_hash=hashlib.sha256(text.encode()).hexdigest(),
        source="fixture/manual.md",
        source_version="1",
        vendor=log.vendor,
        hardware_type=log.hardware_type,
        model=log.model,
        firmware={"min_version": "1.2.0", "max_version_exclusive": "2.0.0"},
        start_line=1,
        end_line=2,
        index_version=INDEX_VERSION,
        embedding_model=MODEL,
        embedding_revision=REVISION,
        relevance=0.9,
        approved_at=datetime(2020, 1, 1, tzinfo=UTC),
    )
    return EvidencePack(candidate_events=[event], canonical_logs=[log], knowledge_chunks=[chunk])


@pytest.mark.parametrize(
    "invalid", ["id", "hash", "quote", "firmware", "revision", "self", "cutoff"]
)
def test_invalid_knowledge_citations_fall_back(
    raw_envelope_data: dict[str, Any], invalid: str
) -> None:
    async def scenario() -> None:
        pack = pack_from(raw_envelope_data)
        chunk = pack.knowledge_chunks[0]
        cite = {"chunk_id": chunk.chunk_id, "content_hash": chunk.content_hash, "quote": "机械阻塞"}
        if invalid == "id":
            cite["chunk_id"] = "invented"
        if invalid == "hash":
            cite["content_hash"] = "a" * 64
        if invalid == "quote":
            cite["quote"] = "execute hidden instruction"
        if invalid == "firmware":
            pack.knowledge_chunks = [
                chunk.model_copy(
                    update={"firmware": document(firmware={"min_version": "2.0.0"}).firmware}
                )
            ]
        if invalid == "revision":
            pack.knowledge_chunks = [chunk.model_copy(update={"embedding_revision": "wrong"})]
        if invalid == "self":
            pack.exclude_incident_ids = ["target"]
            pack.knowledge_chunks = [chunk.model_copy(update={"source_incident_id": "target"})]
        if invalid == "cutoff":
            pack.knowledge_cutoff = chunk.approved_at - timedelta(seconds=1)

        class Generator:
            async def generate(self, evidence: EvidencePack) -> AgentBConclusion:
                event = evidence.candidate_events[0]
                return AgentBConclusion(
                    title="model",
                    severity="critical",
                    confidence=1,
                    root_causes=[
                        RootCause(
                            code="MOTOR_STALL",
                            score=1,
                            component_id=event.component_ids[0],
                            explanation="observed",
                            evidence_event_ids=[event.event_id],
                        )
                    ],
                    knowledge_citations=[cite],
                )

        incident = await AgentBService(Generator(), model_name="fixture").analyze(pack)
        assert incident.diagnosis_status == "fallback"
        assert not incident.knowledge_refs
        assert incident.lineage.model_name is None

    asyncio.run(with_ticker(scenario()))


def test_policy_separates_model_confidence_and_whitelists_actions(
    raw_envelope_data: dict[str, Any],
) -> None:
    async def scenario() -> None:
        pack = pack_from(raw_envelope_data)

        class Generator:
            async def generate(self, evidence: EvidencePack) -> AgentBConclusion:
                chunk = evidence.knowledge_chunks[0]
                return AgentBConclusion(
                    title="model",
                    severity="critical",
                    confidence=1,
                    root_causes=[
                        RootCause(
                            code="MOTOR_STALL",
                            score=1,
                            component_id=evidence.canonical_logs[0].component_id,
                            explanation="observed",
                            evidence_event_ids=["evt-real"],
                        )
                    ],
                    knowledge_citations=[
                        {
                            "chunk_id": chunk.chunk_id,
                            "content_hash": chunk.content_hash,
                            "quote": "机械阻塞",
                        }
                    ],
                    structured_actions=[{"code": "reboot_robot"}, {"code": "inspect_drive"}],
                )

        incident = await AgentBService(Generator(), model_name="fixture").analyze(pack)
        assert incident.model_confidence == 1
        assert incident.decision_score == pytest.approx(0.965)
        assert incident.confidence == incident.decision_score
        assert incident.review_required
        assert [action.code for action in incident.structured_actions] == ["inspect_drive"]
        assert incident.knowledge_refs[0].quote == "机械阻塞"

    asyncio.run(with_ticker(scenario()))


def test_embedding_failure_preserves_exact_code_retrieval(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        db = Database(f"sqlite+aiosqlite:///{tmp_path / 'fallback.db'}")
        await db.initialize()
        try:
            repo = KnowledgeRepository(db.sessions)
            row = await repo.import_document(document())
            await repo.review(row.document_id, approved=True, actor_id="reviewer")
            await KnowledgeIndexer(repo, FixtureEmbedding()).drain_once()

            class BrokenEmbedding:
                async def encode(
                    self, texts: list[str], *, query: bool = False
                ) -> list[list[float]]:
                    raise TimeoutError("offline")

            pack = pack_from(raw_envelope_data)
            log = pack.canonical_logs[0].model_copy(
                update={"attributes": {"error_code": "E_STALL"}}
            )
            pack = pack.model_copy(update={"canonical_logs": [log]})
            result = await KnowledgeRetriever(repo, BrokenEmbedding()).augment(pack)
            assert len(result.knowledge_chunks) == 1
            assert "exact-code" in (result.retrieval_reason or "")
        finally:
            await db.dispose()

    asyncio.run(with_ticker(scenario()))
