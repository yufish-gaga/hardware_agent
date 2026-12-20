import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import IngestionJob, RawLogRecord
from robolog_sentinel_control_api.repository import (
    CreateResult,
    IdempotencyConflictError,
    LogRepository,
)
from robolog_sentinel_log_worker.worker import LogWorker


class MemoryLogRepository(LogRepository):
    def __init__(self) -> None:
        self.jobs: dict[str, IngestionJob] = {}
        self.logs: dict[str, RawLogRecord] = {}
        self._lock = asyncio.Lock()

    async def database_ready(self) -> bool:
        return True

    async def create_ingestion(
        self,
        *,
        payload: dict[str, Any],
        idempotency_key: str,
        request_hash: str,
        raw_log_id: str | None,
    ) -> CreateResult:
        async with self._lock:
            for job in self.jobs.values():
                if job.idempotency_key == idempotency_key:
                    if job.request_hash != request_hash:
                        raise IdempotencyConflictError("key reused for different request body")
                    return CreateResult(job=job, created=False)
            now = datetime.now(UTC)
            job = IngestionJob(
                job_id=str(uuid.uuid4()),
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                raw_log_id=raw_log_id,
                request_payload=payload,
                status="pending",
                attempts=0,
                created_at=now,
                updated_at=now,
            )
            self.jobs[job.job_id] = job
            return CreateResult(job=job, created=True)

    async def get_ingestion(self, job_id: str) -> IngestionJob | None:
        return self.jobs.get(job_id)

    async def get_raw_log(self, raw_log_id: str) -> RawLogRecord | None:
        return self.logs.get(raw_log_id)

    async def list_raw_logs(
        self,
        *,
        tenant_id: str | None,
        robot_id: str | None,
        limit: int,
        offset: int,
    ) -> list[RawLogRecord]:
        records = [
            record
            for record in self.logs.values()
            if (tenant_id is None or record.tenant_id == tenant_id)
            and (robot_id is None or record.robot_id == robot_id)
        ]
        return records[offset : offset + limit]

    async def claim_pending(self, **_kwargs: Any) -> IngestionJob | None:
        async with self._lock:
            job = next((item for item in self.jobs.values() if item.status == "pending"), None)
            if job is not None:
                job.status = "processing"
                job.attempts += 1
                job.started_at = datetime.now(UTC)
            return job

    async def finish_success(self, job_id: str, envelope: dict[str, Any], **_kwargs: Any) -> None:
        job = self.jobs[job_id]
        raw_log_id = str(envelope["raw_log_id"])
        existing = self.logs.get(raw_log_id)
        if existing is not None and existing.request_hash != job.request_hash:
            raise IdempotencyConflictError("raw_log_id already identifies a different envelope")
        now = datetime.now(UTC)
        if existing is None:
            self.logs[raw_log_id] = RawLogRecord(
                raw_log_id=raw_log_id,
                ingestion_job_id=job_id,
                request_hash=job.request_hash,
                tenant_id=str(envelope["tenant_id"]),
                robot_id=str(envelope["robot_id"]),
                component_id=str(envelope["component_id"]),
                event_time=envelope["event_time"],
                observed_time=envelope["observed_time"],
                raw_hash=str(envelope["raw_hash"]),
                envelope=envelope,
                created_at=now,
            )
        job.raw_log_id = raw_log_id
        job.status = "succeeded"
        job.completed_at = now
        job.updated_at = now

    async def finish_failure(self, job_id: str, error: dict[str, Any], **_kwargs: Any) -> None:
        job = self.jobs[job_id]
        now = datetime.now(UTC)
        job.status = "failed"
        job.error_payload = error
        job.completed_at = now
        job.updated_at = now

    async def retry_ingestion(self, job_id: str) -> IngestionJob | None:
        job = self.jobs.get(job_id)
        if job is None or job.status not in {"failed", "dead_letter"}:
            return None
        job.status = "pending"
        job.attempts = 0
        job.error_payload = None
        job.started_at = None
        job.completed_at = None
        job.next_retry_at = None
        job.updated_at = datetime.now(UTC)
        return job


class UnreadyMemoryLogRepository(MemoryLogRepository):
    async def database_ready(self) -> bool:
        return False


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'week2.db'}",
        initialize_database=True,
        embedded_worker=True,
        worker_poll_seconds=0.01,
        worker_batch_size=10,
    )


@asynccontextmanager
async def _client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, repository_override=MemoryLogRepository())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def _wait_for_terminal(client: httpx.AsyncClient, status_url: str) -> dict[str, Any]:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        response = await client.get(status_url)
        assert response.status_code == 200
        body = response.json()
        if body["status"] in {"succeeded", "failed"}:
            return body
        await asyncio.sleep(0.01)
    raise AssertionError("ingestion did not reach a terminal state")


def test_valid_log_is_accepted_processed_and_queryable(
    settings: Settings, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with _client(settings) as client:
            live = await client.get("/health/live")
            ready = await client.get("/health/ready")
            missing = await client.get("/v1/ingestions/missing-job")
            assert live.json()["worker"] == "running"
            assert ready.status_code == 200
            assert ready.json()["database"] == "ready"
            assert missing.status_code == 404

            response = await client.post("/v1/logs", json=_json_payload(raw_envelope_data))

            assert response.status_code == 202
            assert response.headers["location"].startswith("/v1/ingestions/")
            accepted = response.json()
            completed = await _wait_for_terminal(client, accepted["status_url"])
            assert completed["status"] == "succeeded"
            assert completed["attempts"] == 1

            stored = await client.get("/v1/logs/raw-001")
            assert stored.status_code == 200
            assert stored.json()["envelope"]["robot_id"] == "robot-001"

            page = await client.get("/v1/logs", params={"tenant_id": "tenant_demo"})
            assert page.status_code == 200
            assert len(page.json()["items"]) == 1

    asyncio.run(scenario())


def test_repeating_same_request_is_idempotent(
    settings: Settings, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with _client(settings) as client:
            payload = _json_payload(raw_envelope_data)
            headers = {"Idempotency-Key": "request-1"}
            first = await client.post("/v1/logs", json=payload, headers=headers)
            second = await client.post("/v1/logs", json=payload, headers=headers)

            assert first.status_code == second.status_code == 202
            assert first.json()["job_id"] == second.json()["job_id"]
            assert first.json()["duplicate"] is False
            assert second.json()["duplicate"] is True
            await _wait_for_terminal(client, first.json()["status_url"])
            assert len((await client.get("/v1/logs")).json()["items"]) == 1

    asyncio.run(scenario())


def test_reusing_idempotency_key_for_different_payload_conflicts(
    settings: Settings, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with _client(settings) as client:
            payload = _json_payload(raw_envelope_data)
            headers = {"Idempotency-Key": "request-2"}
            first = await client.post("/v1/logs", json=payload, headers=headers)
            payload["sequence_no"] = 2
            second = await client.post("/v1/logs", json=payload, headers=headers)

            assert first.status_code == 202
            assert second.status_code == 409
            assert second.json()["error"]["code"] == "DUPLICATE_LOG"

    asyncio.run(scenario())


def test_different_request_cannot_overwrite_existing_raw_log_id(
    settings: Settings, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with _client(settings) as client:
            payload = _json_payload(raw_envelope_data)
            first = await client.post(
                "/v1/logs", json=payload, headers={"Idempotency-Key": "first-request"}
            )
            assert (await _wait_for_terminal(client, first.json()["status_url"]))[
                "status"
            ] == "succeeded"

            payload["sequence_no"] = 2
            second = await client.post(
                "/v1/logs", json=payload, headers={"Idempotency-Key": "second-request"}
            )
            completed = await _wait_for_terminal(client, second.json()["status_url"])

            assert completed["status"] == "failed"
            assert completed["error"]["code"] == "DUPLICATE_LOG"
            assert len((await client.get("/v1/logs")).json()["items"]) == 1

    asyncio.run(scenario())


def test_invalid_envelope_has_queryable_failure_reason(settings: Settings) -> None:
    async def scenario() -> None:
        async with _client(settings) as client:
            response = await client.post(
                "/v1/logs",
                json={"raw_log_id": "bad-001", "sequence_no": -1},
            )

            assert response.status_code == 202
            completed = await _wait_for_terminal(client, response.json()["status_url"])
            assert completed["status"] == "failed"
            assert completed["error"]["code"] == "INVALID_ENVELOPE"
            assert completed["error"]["context"]["validation_errors"]
            assert (await client.get("/v1/logs/bad-001")).status_code == 404

    asyncio.run(scenario())


def test_payload_hash_mismatch_is_rejected_and_can_be_manually_replayed(
    settings: Settings, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        async with _client(settings) as client:
            payload = _json_payload(raw_envelope_data)
            payload["raw_hash"] = "0" * 64
            accepted = await client.post("/v1/logs", json=payload)
            failed = await _wait_for_terminal(client, accepted.json()["status_url"])

            assert failed["status"] == "failed"
            assert failed["error"]["code"] == "INVALID_ENVELOPE"
            assert "raw_hash" in failed["error"]["message"]

            replay = await client.post(f"/v1/ingestions/{failed['job_id']}/retry")
            assert replay.status_code == 200
            assert replay.json()["attempts"] == 0

    asyncio.run(scenario())


def test_non_object_request_uses_uniform_error_contract(settings: Settings) -> None:
    async def scenario() -> None:
        async with _client(settings) as client:
            response = await client.post("/v1/logs", json=["not", "an", "object"])

            assert response.status_code == 422
            assert response.json()["error"]["code"] == "INVALID_ENVELOPE"

    asyncio.run(scenario())


def test_worker_rejects_invalid_runtime_settings() -> None:
    repository = MemoryLogRepository()
    with pytest.raises(ValueError, match="poll_seconds"):
        LogWorker(repository, poll_seconds=0)
    with pytest.raises(ValueError, match="batch_size"):
        LogWorker(repository, batch_size=0)
    assert asyncio.run(LogWorker(repository).drain_once()) == 0


def test_readiness_reports_database_failure(settings: Settings) -> None:
    async def scenario() -> None:
        app = create_app(settings, repository_override=UnreadyMemoryLogRepository())
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/health/ready")
                assert response.status_code == 503
                assert response.json()["database"] == "unavailable"

    asyncio.run(scenario())


def _json_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value.isoformat() if hasattr(value, "isoformat") else value
        for key, value in payload.items()
    }
