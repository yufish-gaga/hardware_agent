import asyncio
import logging
from types import SimpleNamespace
from typing import Any, cast

from robolog_sentinel_agent_b import AgentBService, EvidencePack
from robolog_sentinel_log_worker.worker import LogWorker
from robolog_sentinel_schemas import CandidateEvent


class TimeoutGenerator:
    async def generate(self, _evidence: EvidencePack) -> Any:
        raise TimeoutError("injected model timeout")


class DatabaseTimeoutRepository:
    registry_enabled = False

    def __init__(self, payload: dict[str, Any]) -> None:
        self.job = SimpleNamespace(job_id="job-db-timeout", request_payload=payload)
        self.claimed = False
        self.failure: dict[str, Any] | None = None

    async def claim_pending(self, **_kwargs: Any) -> Any | None:
        if self.claimed:
            return None
        self.claimed = True
        return self.job

    async def finish_success(self, _job_id: str, _envelope: dict[str, Any], **_kwargs: Any) -> None:
        raise TimeoutError("injected database write timeout")

    async def finish_failure(self, _job_id: str, error: dict[str, Any], **_kwargs: Any) -> None:
        self.failure = error


def _event() -> CandidateEvent:
    from datetime import UTC, datetime

    when = datetime(2026, 10, 9, 9, 0, tzinfo=UTC)
    return CandidateEvent(
        event_id="evt-model-timeout",
        tenant_id="tenant_demo",
        robot_id="robot-fault",
        event_type="motor_stall",
        start_time=when,
        end_time=when,
        component_ids=["robot-fault-motor-01"],
        severity="critical",
        anomaly_score=0.95,
        detector_id="hard-rule-detector",
        detector_version="1.0.0",
        evidence_log_ids=["log-model-timeout"],
        dedup_key="robot-fault:motor_stall",
        ttl_seconds=300,
    )


def test_model_timeout_falls_back_to_deterministic_incident(caplog: Any) -> None:
    async def scenario() -> None:
        with caplog.at_level(logging.WARNING):
            incident = await AgentBService(
                TimeoutGenerator(), model_name="unavailable-model"
            ).analyze(EvidencePack(candidate_events=[_event()]))

        assert incident.event_ids == ["evt-model-timeout"]
        assert incident.root_causes[0].evidence_event_ids == ["evt-model-timeout"]
        assert incident.lineage.model_name is None
        assert "TimeoutError" in caplog.text

    asyncio.run(scenario())


def test_database_timeout_becomes_queryable_retryable_job_failure(
    raw_envelope_data: dict[str, Any],
) -> None:
    async def scenario() -> None:
        repository = DatabaseTimeoutRepository(raw_envelope_data)
        worker = LogWorker(cast(Any, repository), batch_size=1)

        assert await worker.drain_once() == 1
        assert repository.failure is not None
        assert repository.failure["code"] == "INTERNAL_ERROR"
        assert repository.failure["retryable"] is True
        assert "TimeoutError" in repository.failure["message"]

    asyncio.run(scenario())
