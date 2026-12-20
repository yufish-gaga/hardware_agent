from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from robolog_sentinel_control_api.db import Database, IngestionJob
from robolog_sentinel_control_api.repository import LeaseLostError, LogRepository
from robolog_sentinel_event_worker import EventPipeline
from robolog_sentinel_schemas import CanonicalLog


async def _tick() -> None:
    while True:
        await asyncio.sleep(0.001)


async def _repository(
    tmp_path: Path,
) -> tuple[Database, LogRepository, asyncio.Task[None]]:
    ticker = asyncio.create_task(_tick())
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'reliability.db'}")
    await database.initialize()
    return database, LogRepository(database.sessions), ticker


async def _create_job(repository: LogRepository, suffix: str = "one") -> IngestionJob:
    result = await repository.create_ingestion(
        payload={"raw_log_id": f"raw-{suffix}"},
        idempotency_key=f"key-{suffix}",
        request_hash=suffix.ljust(64, "a")[:64],
        raw_log_id=f"raw-{suffix}",
    )
    return result.job


def test_retryable_jobs_back_off_then_dead_letter_and_can_be_replayed(tmp_path: Path) -> None:
    async def scenario() -> None:
        database, repository, ticker = await _repository(tmp_path)
        job = await _create_job(repository)
        first = await repository.claim_pending(
            worker_id="worker-a", lease_seconds=30, max_attempts=2
        )
        assert first is not None and first.attempts == 1

        error = {"code": "INTERNAL_ERROR", "message": "temporary", "retryable": True}
        await repository.finish_failure(job.job_id, error, max_attempts=2, retry_base_seconds=0)
        pending = await repository.get_ingestion(job.job_id)
        assert pending is not None and pending.status == "pending"
        assert pending.next_retry_at is not None

        second = await repository.claim_pending(
            worker_id="worker-b", lease_seconds=30, max_attempts=2
        )
        assert second is not None and second.attempts == 2
        await repository.finish_failure(job.job_id, error, max_attempts=2, retry_base_seconds=0)
        dead = await repository.get_ingestion(job.job_id)
        assert dead is not None and dead.status == "dead_letter"
        assert dead.completed_at is not None

        replayed = await repository.retry_ingestion(job.job_id)
        assert replayed is not None
        assert replayed.status == "pending"
        assert replayed.attempts == 0
        assert replayed.error_payload is None
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())


def test_expired_processing_lease_is_reclaimed_by_another_worker(tmp_path: Path) -> None:
    async def scenario() -> None:
        database, repository, ticker = await _repository(tmp_path)
        job = await _create_job(repository, "lease")
        claimed = await repository.claim_pending(
            worker_id="worker-a", lease_seconds=30, max_attempts=3
        )
        assert claimed is not None
        original_lease = claimed.lease_expires_at
        assert await repository.renew_lease(job.job_id, worker_id="worker-a", lease_seconds=60)
        renewed = await repository.get_ingestion(job.job_id)
        assert renewed is not None and renewed.lease_expires_at is not None
        assert original_lease is not None
        stored_lease = renewed.lease_expires_at
        if stored_lease.tzinfo is None:
            stored_lease = stored_lease.replace(tzinfo=UTC)
        assert stored_lease > original_lease
        async with database.sessions() as session, session.begin():
            stored = await session.get(IngestionJob, job.job_id)
            assert stored is not None
            stored.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)

        reclaimed = await repository.claim_pending(
            worker_id="worker-b", lease_seconds=30, max_attempts=3
        )
        assert reclaimed is not None
        assert reclaimed.job_id == job.job_id
        assert reclaimed.locked_by == "worker-b"
        assert reclaimed.attempts == 2
        with pytest.raises(LeaseLostError):
            await repository.finish_success(
                job.job_id,
                {"raw_log_id": "raw-lease"},
                worker_id="worker-a",
            )
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())


def test_event_lock_serializes_processing_for_one_robot(tmp_path: Path) -> None:
    async def scenario() -> None:
        database, repository, ticker = await _repository(tmp_path)
        entered = asyncio.Event()

        async def contender() -> None:
            async with repository.event_lock(tenant_id="tenant_demo", robot_id="robot-1"):
                entered.set()

        async with repository.event_lock(tenant_id="tenant_demo", robot_id="robot-1"):
            task = asyncio.create_task(contender())
            await asyncio.sleep(0)
            assert not entered.is_set()
        await task
        assert entered.is_set()
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())


def _canonical(index: int, rpm: float) -> CanonicalLog:
    when = datetime(2026, 10, 10, tzinfo=UTC) + timedelta(seconds=index)
    return CanonicalLog(
        log_id=f"log-state-{index}",
        raw_log_id=f"raw-state-{index}",
        tenant_id="tenant_demo",
        robot_id="robot-state",
        component_id="motor-state",
        hardware_type="motor",
        vendor="aurora",
        model="AR-M1",
        firmware="1.2.0",
        event_time=when,
        observed_time=when,
        sequence_no=index,
        severity="info",
        body="state test",
        attributes={"rpm": rpm, "status": "RUNNING", "error_code": "OK"},
        raw_hash="a" * 64,
        operator_id="builtin-aurora-motor",
        operator_version="1.0.0",
        parse_status="success",
    )


def test_detector_baseline_continues_across_worker_instances(tmp_path: Path) -> None:
    async def scenario() -> None:
        database, repository, ticker = await _repository(tmp_path)
        first_worker = EventPipeline(repository)
        for index in range(1, 6):
            assert (await first_worker.process(_canonical(index, 1200))).candidate_events == []

        second_worker = EventPipeline(repository)
        result = await second_worker.process(_canonical(6, 1800))

        assert any(item.event_type == "statistical_anomaly" for item in result.candidate_events)
        stored = await repository.load_detector_state(
            tenant_id="tenant_demo", robot_id="robot-state"
        )
        assert stored is not None and stored["version"] == 1
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())


def test_worker_heartbeat_is_queryable(tmp_path: Path) -> None:
    async def scenario() -> None:
        database, repository, ticker = await _repository(tmp_path)
        await repository.heartbeat("worker-test", started_at=datetime.now(UTC))
        assert await repository.worker_available(max_age_seconds=30)
        metrics: dict[str, Any] = await repository.metrics_summary()
        assert metrics["worker_last_seen_at"] is not None
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())
