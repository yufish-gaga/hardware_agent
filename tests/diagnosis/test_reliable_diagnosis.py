from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from robolog_sentinel_agent_b import AgentBConclusion, AgentBService, EvidencePack
from robolog_sentinel_control_api.db import (
    CandidateEventRecord,
    CanonicalLogRecord,
    Database,
    DetectorStateRecord,
    DiagnosisJob,
    IncidentRecord,
    IngestionJob,
    RawLogRecord,
    utc_now,
)
from robolog_sentinel_control_api.repository import (
    LeaseLostError,
    LogRepository,
    canonical_request_hash,
)
from robolog_sentinel_diagnosis_worker import DiagnosisWorker
from robolog_sentinel_log_worker.worker import LogWorker
from robolog_sentinel_schemas import RawLogEnvelope, payload_sha256
from robolog_sentinel_schemas.models import HumanFeedback, RootCause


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


async def setup_db(tmp_path: Path) -> tuple[Database, LogRepository]:
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}")
    await db.initialize()
    repo = LogRepository(db.sessions)
    await repo.bootstrap_builtin_operators()
    return db, repo


def envelope(data: dict[str, Any], index: int = 1) -> RawLogEnvelope:
    payload = {
        "rpm": 10,
        "current_a": 13,
        "temperature_c": 65,
        "status": "STALLED",
        "error_code": "E_STALL",
    }
    return RawLogEnvelope.model_validate(
        {
            **data,
            "raw_log_id": f"raw-{index}",
            "sequence_no": index,
            "event_time": data["event_time"] + timedelta(seconds=index),
            "observed_time": data["observed_time"] + timedelta(seconds=index),
            "payload": payload,
            "raw_hash": payload_sha256(payload),
        }
    )


async def enqueue(repo: LogRepository, env: RawLogEnvelope, key: str | None = None) -> IngestionJob:
    data = env.model_dump(mode="json")
    return (
        await repo.create_ingestion(
            payload=data,
            idempotency_key=key or env.raw_log_id,
            request_hash=canonical_request_hash(data),
            raw_log_id=env.raw_log_id,
        )
    ).job


class BlockingModel:
    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, pack: EvidencePack) -> AgentBConclusion:
        self.entered.set()
        await self.release.wait()
        event = pack.candidate_events[0]
        return AgentBConclusion(
            title="Model result",
            severity="critical",
            confidence=0.99,
            root_causes=[
                RootCause(
                    code="MOTOR_STALL",
                    score=0.99,
                    component_id=event.component_ids[0],
                    explanation="observed stall",
                    evidence_event_ids=[event.event_id],
                )
            ],
        )


def test_transaction_failure_rolls_back_state_and_evidence(
    tmp_path: Path,
    raw_envelope_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        db, repo = await setup_db(tmp_path)
        try:
            job = await enqueue(repo, envelope(raw_envelope_data))
            original = repo._persist_success

            async def crash(*args: Any, **kwargs: Any) -> None:
                await original(*args, **kwargs)
                raise RuntimeError("crash before commit")

            monkeypatch.setattr(repo, "_persist_success", crash)
            worker = LogWorker(repo, batch_size=1, retry_base_seconds=0.001)
            await worker.drain_once()
            async with db.sessions() as session:
                for table in (
                    DetectorStateRecord,
                    RawLogRecord,
                    CanonicalLogRecord,
                    CandidateEventRecord,
                    IncidentRecord,
                    DiagnosisJob,
                ):
                    assert await session.scalar(select(func.count()).select_from(table)) == 0
            monkeypatch.setattr(repo, "_persist_success", original)
            await asyncio.sleep(0.01)
            assert await worker.drain_once() == 1
            result = await repo.get_ingestion(job.job_id)
            assert result is not None and result.status == "succeeded"
            async with db.sessions() as session:
                assert (
                    await session.scalar(select(func.count()).select_from(DetectorStateRecord)) == 1
                )
                assert await session.scalar(select(func.count()).select_from(DiagnosisJob)) == 1
        finally:
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_same_worker_reclaim_fences_old_generation(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        db, repo = await setup_db(tmp_path)
        try:
            job = await enqueue(repo, envelope(raw_envelope_data))
            first = await repo.claim_pending(worker_id="worker-same")
            assert first is not None
            async with db.sessions() as session, session.begin():
                row = await session.get(IngestionJob, job.job_id)
                assert row is not None
                row.lease_expires_at = utc_now() - timedelta(seconds=1)
            second = await repo.claim_pending(worker_id="worker-same")
            assert second is not None and second.attempts == 2
            with pytest.raises(LeaseLostError):
                async with repo.processing_transaction(
                    job_id=job.job_id,
                    worker_id="worker-same",
                    generation=first.attempts,
                    tenant_id="tenant_demo",
                    robot_id="robot-001",
                ):
                    pytest.fail("old generation entered processing")
            assert not await repo.renew_lease(
                job.job_id, worker_id="worker-same", generation=first.attempts, lease_seconds=30
            )
        finally:
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_slow_model_allows_logs_and_stale_result_is_discarded(
    tmp_path: Path,
    raw_envelope_data: dict[str, Any],
) -> None:
    async def scenario() -> None:
        db, repo = await setup_db(tmp_path)
        model = BlockingModel()
        diagnosis = DiagnosisWorker(repo, agent_b=AgentBService(model, model_name="test"))
        task = None
        try:
            worker = LogWorker(repo, batch_size=1)
            first_job = await enqueue(repo, envelope(raw_envelope_data))
            await worker.drain_once()
            assert (await repo.get_ingestion(first_job.job_id)).status == "succeeded"  # type: ignore[union-attr]
            task = asyncio.create_task(diagnosis.drain_once())
            await asyncio.wait_for(model.entered.wait(), 2)
            second_job = await enqueue(repo, envelope(raw_envelope_data, 2))
            await asyncio.wait_for(worker.drain_once(), 2)
            assert (await repo.get_ingestion(second_job.job_id)).status == "succeeded"  # type: ignore[union-attr]
            model.release.set()
            await task
            incident = (
                await repo.list_incidents(tenant_id=None, robot_id=None, limit=10, offset=0)
            )[0]
            assert incident.incident["title"] != "Model result"
            jobs = await repo.list_diagnoses(incident.incident_id)
            assert jobs[0].status == "pending" and jobs[1].status == "fallback"
            assert "stale" in (jobs[1].error or "")
            assert await diagnosis.drain_once() == 1
            current = await repo.get_incident(incident.incident_id)
            assert current is not None and current.incident["diagnosis_status"] == "succeeded"
        finally:
            model.release.set()
            if task is not None:
                await task
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_feedback_prevents_pending_model_overwrite(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        db, repo = await setup_db(tmp_path)
        model = BlockingModel()
        task = None
        try:
            await enqueue(repo, envelope(raw_envelope_data))
            await LogWorker(repo, batch_size=1).drain_once()
            incident = (
                await repo.list_incidents(tenant_id=None, robot_id=None, limit=1, offset=0)
            )[0]
            task = asyncio.create_task(
                DiagnosisWorker(repo, agent_b=AgentBService(model, model_name="test")).drain_once()
            )
            await asyncio.wait_for(model.entered.wait(), 2)
            await repo.add_incident_feedback(
                incident.incident_id,
                HumanFeedback(
                    verdict="false_positive", actor_id="operator", submitted_at=utc_now()
                ),
            )
            model.release.set()
            await task
            current = await repo.get_incident(incident.incident_id)
            assert current is not None and current.incident["status"] == "closed"
            assert current.incident["notifications"][0]["status"] == "suppressed"
            assert current.incident["title"] != "Model result"
        finally:
            model.release.set()
            if task is not None:
                await task
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_duplicate_and_out_of_order_preserve_detector_semantics(
    tmp_path: Path,
    raw_envelope_data: dict[str, Any],
) -> None:
    async def scenario() -> None:
        db, repo = await setup_db(tmp_path)
        try:
            worker = LogWorker(repo, batch_size=1)
            env = envelope(raw_envelope_data, 2)
            await enqueue(repo, env)
            await worker.drain_once()
            state = await repo.load_detector_state(tenant_id=env.tenant_id, robot_id=env.robot_id)
            await enqueue(repo, env, key="duplicate-key")
            await worker.drain_once()
            assert (
                await repo.load_detector_state(tenant_id=env.tenant_id, robot_id=env.robot_id)
                == state
            )
            await enqueue(repo, envelope(raw_envelope_data, 1))
            await worker.drain_once()
            async with db.sessions() as session:
                rows = list((await session.scalars(select(CandidateEventRecord))).all())
                assert any(row.candidate["event_type"] == "clock_rollback" for row in rows)
                jobs = list((await session.scalars(select(DiagnosisJob))).all())
                assert sum(row.status == "pending" for row in jobs) == 1
        finally:
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_result_write_uses_database_version_predicate(
    tmp_path: Path,
    raw_envelope_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        from sqlalchemy.ext.asyncio import AsyncSession
        from sqlalchemy.sql.dml import Update

        db, repo = await setup_db(tmp_path)
        entered = asyncio.Event()
        release = asyncio.Event()
        task = None
        original = AsyncSession.execute

        async def execute(session: AsyncSession, statement: Any, *args: Any, **kwargs: Any) -> Any:
            if (
                asyncio.current_task() is task
                and isinstance(statement, Update)
                and statement.table.name == "incidents"
            ):
                entered.set()
                await release.wait()
            return await original(session, statement, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "execute", execute)
        try:
            worker = LogWorker(repo, batch_size=1)
            await enqueue(repo, envelope(raw_envelope_data))
            await worker.drain_once()
            task = asyncio.create_task(DiagnosisWorker(repo).drain_once())
            await asyncio.wait_for(entered.wait(), 2)
            await enqueue(repo, envelope(raw_envelope_data, 2))
            await worker.drain_once()
            release.set()
            await task
            incident = (
                await repo.list_incidents(tenant_id=None, robot_id=None, limit=1, offset=0)
            )[0]
            jobs = await repo.list_diagnoses(incident.incident_id)
            assert jobs[0].status == "pending"
            assert jobs[1].status == "fallback" and "stale" in (jobs[1].error or "")
            evidence = await repo.incident_evidence(incident.incident_id)
            assert evidence is not None and len(evidence[2]) == 2
        finally:
            release.set()
            if task is not None:
                await task
            await db.dispose()

    asyncio.run(with_ticker(scenario()))
