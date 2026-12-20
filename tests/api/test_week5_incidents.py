import asyncio
import hashlib
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from robolog_sentinel_agent_b import AgentBConclusion, AgentBService, EvidencePack
from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_schemas import CandidateEvent, RawLogEnvelope
from robolog_sentinel_schemas.models import RootCause


async def _tick() -> None:
    while True:
        await asyncio.sleep(0.001)


@asynccontextmanager
async def _client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    ticker = asyncio.create_task(_tick())
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'week5.db'}",
        initialize_database=True,
        embedded_worker=True,
        worker_poll_seconds=0.01,
        worker_batch_size=10,
    )
    try:
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                yield client
    finally:
        ticker.cancel()


def _envelope(
    hardware: str,
    payload: dict[str, Any],
    event_time: datetime,
    *,
    raw_suffix: str = "",
    sequence_no: int = 1,
) -> dict[str, Any]:
    model = {"motor": "AR-M1", "imu": "AR-I1", "camera": "AR-C1"}[hardware]
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    raw_id = f"raw-week5-{hardware}{raw_suffix}"
    return RawLogEnvelope.model_validate(
        {
            "raw_log_id": raw_id,
            "tenant_id": "tenant_demo",
            "robot_id": "robot-week5",
            "component_id": f"robot-week5-{hardware}-01",
            "hardware_type": hardware,
            "vendor": "aurora",
            "model": model,
            "firmware": "1.2.0",
            "event_time": event_time,
            "observed_time": event_time + timedelta(milliseconds=100),
            "sequence_no": sequence_no,
            "content_type": "application/json",
            "payload": payload,
            "correlation_id": "cross-component-1",
            "raw_hash": hashlib.sha256(serialized.encode()).hexdigest(),
        }
    ).model_dump(mode="json")


async def _submit(client: httpx.AsyncClient, payload: dict[str, Any]) -> None:
    accepted = await client.post("/v1/logs", json=payload)
    assert accepted.status_code == 202
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        status = (await client.get(accepted.json()["status_url"])).json()
        if status["status"] in {"succeeded", "failed"}:
            assert status["status"] == "succeeded"
            return
        await asyncio.sleep(0.01)
    raise AssertionError("ingestion did not finish")


def test_cross_component_events_form_one_evidence_backed_incident(tmp_path: Path) -> None:
    async def scenario() -> None:
        start = datetime(2026, 10, 8, 1, 0, tzinfo=UTC)
        async with _client(tmp_path) as client:
            await _submit(
                client,
                _envelope(
                    "motor",
                    {
                        "rpm": 18,
                        "current_a": 12.8,
                        "temperature_c": 65,
                        "status": "STALLED",
                        "error_code": "E_STALL",
                    },
                    start,
                ),
            )
            await _submit(
                client,
                _envelope(
                    "imu",
                    {"accel_x_mps2": 7.2, "gyro_z_rps": 2.3, "status": "VIBRATION"},
                    start + timedelta(seconds=2),
                ),
            )
            await _submit(
                client,
                _envelope(
                    "camera",
                    {"fps": 13, "drop_rate": 0.42, "link_status": "DEGRADED"},
                    start + timedelta(seconds=4),
                ),
            )

            page = await client.get("/v1/incidents", params={"robot_id": "robot-week5"})
            assert page.status_code == 200
            assert len(page.json()["items"]) == 1
            incident = page.json()["items"][0]["incident"]
            assert incident["root_causes"][0]["code"] == "MOTOR_STALL"
            assert len(incident["event_ids"]) == 3
            assert all(
                set(cause["evidence_event_ids"]) <= set(incident["event_ids"])
                for cause in incident["root_causes"]
            )

            evidence = await client.get(f"/v1/incidents/{incident['incident_id']}/evidence")
            assert evidence.status_code == 200
            assert len(evidence.json()["candidate_events"]) == 3
            assert len(evidence.json()["canonical_logs"]) == 3

            notifications = await client.get("/v1/notifications", params={"status": "pending"})
            assert notifications.status_code == 200
            assert notifications.json()["items"][0]["incident_id"] == incident["incident_id"]
            delivered = await client.post(
                f"/v1/incidents/{incident['incident_id']}/notifications/app",
                json={"status": "sent"},
            )
            assert delivered.status_code == 200
            assert delivered.json()["incident"]["notifications"][0]["status"] == "sent"

            feedback = await client.post(
                f"/v1/incidents/{incident['incident_id']}/feedback",
                json={"verdict": "confirmed", "actor_id": "operator-1"},
            )
            assert feedback.status_code == 200
            assert feedback.json()["incident"]["feedback"][0]["verdict"] == "confirmed"
            assert feedback.json()["incident"]["status"] == "investigating"

            metrics = await client.get("/v1/metrics/summary")
            assert metrics.status_code == 200
            assert metrics.json()["accepted_logs"] == 3
            assert metrics.json()["canonical_logs"] == 3
            assert metrics.json()["incidents"] == 1
            assert metrics.json()["parse_success_rate"] == 1

    asyncio.run(scenario())


def test_false_positive_feedback_closes_incident_and_suppresses_pending_notice(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        async with _client(tmp_path) as client:
            await _submit(
                client,
                _envelope(
                    "motor",
                    {
                        "rpm": 10,
                        "current_a": 13,
                        "temperature_c": 65,
                        "status": "STALLED",
                        "error_code": "E_STALL",
                    },
                    datetime(2026, 10, 9, 1, 0, tzinfo=UTC),
                ),
            )
            incident = (await client.get("/v1/incidents")).json()["items"][0]["incident"]
            feedback = await client.post(
                f"/v1/incidents/{incident['incident_id']}/feedback",
                json={"verdict": "false_positive", "actor_id": "operator-1"},
            )

            assert feedback.status_code == 200
            updated = feedback.json()["incident"]
            assert updated["status"] == "closed"
            assert updated["notifications"][0]["status"] == "suppressed"
            pending = await client.get("/v1/notifications", params={"status": "pending"})
            assert pending.json()["items"] == []

    asyncio.run(scenario())


def test_notification_delivery_failure_is_persisted_and_queryable(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _client(tmp_path) as client:
            await _submit(
                client,
                _envelope(
                    "motor",
                    {
                        "rpm": 10,
                        "current_a": 13,
                        "temperature_c": 65,
                        "status": "STALLED",
                        "error_code": "E_STALL",
                    },
                    datetime(2026, 10, 9, 1, 30, tzinfo=UTC),
                ),
            )
            incident = (await client.get("/v1/incidents")).json()["items"][0]["incident"]

            failed = await client.post(
                f"/v1/incidents/{incident['incident_id']}/notifications/app",
                json={"status": "failed", "error": "injected upstream 503"},
            )

            assert failed.status_code == 200
            notification = failed.json()["incident"]["notifications"][0]
            assert notification["status"] == "failed"
            assert notification["error"] == "injected upstream 503"
            assert (await client.get("/v1/notifications?status=pending")).json()["items"] == []
            failed_page = await client.get("/v1/notifications?status=failed")
            assert failed_page.json()["items"][0]["incident_id"] == incident["incident_id"]

    asyncio.run(scenario())


def test_online_candidate_dedup_uses_event_ttl_beyond_correlation_window(tmp_path: Path) -> None:
    async def scenario() -> None:
        start = datetime(2026, 10, 9, 2, 0, tzinfo=UTC)
        payload = {
            "rpm": 10,
            "current_a": 13,
            "temperature_c": 65,
            "status": "STALLED",
            "error_code": "E_STALL",
        }
        async with _client(tmp_path) as client:
            await _submit(client, _envelope("motor", payload, start, raw_suffix="-1"))
            await _submit(
                client,
                _envelope(
                    "motor",
                    payload,
                    start + timedelta(seconds=60),
                    raw_suffix="-2",
                    sequence_no=2,
                ),
            )

            incident = (await client.get("/v1/incidents")).json()["items"][0]["incident"]
            evidence = await client.get(f"/v1/incidents/{incident['incident_id']}/evidence")
            body = evidence.json()
            assert len(body["candidate_events"]) == 1
            assert len(body["candidate_events"][0]["evidence_log_ids"]) == 2
            assert len(body["canonical_logs"]) == 2

    asyncio.run(scenario())


class InventingGenerator:
    async def generate(self, _evidence: EvidencePack) -> AgentBConclusion:
        return AgentBConclusion(
            title="Invented conclusion",
            severity="critical",
            confidence=1,
            root_causes=[
                RootCause(
                    code="INVENTED",
                    score=1,
                    component_id="motor-1",
                    explanation="Unsupported by the evidence pack",
                    evidence_event_ids=["evt-not-present"],
                )
            ],
        )


def test_agent_b_rejects_invented_citations_and_falls_back() -> None:
    async def scenario() -> None:
        when = datetime(2026, 10, 8, 1, 0, tzinfo=UTC)
        event = CandidateEvent(
            event_id="evt-real",
            tenant_id="tenant_demo",
            robot_id="robot-1",
            event_type="motor_stall",
            start_time=when,
            end_time=when,
            component_ids=["motor-1"],
            severity="critical",
            anomaly_score=0.99,
            detector_id="rules",
            detector_version="1.0.0",
            evidence_log_ids=["log-real"],
            dedup_key="tenant_demo:robot-1:motor-1:motor_stall",
            ttl_seconds=300,
        )
        incident = await AgentBService(InventingGenerator(), model_name="test-model").analyze(
            EvidencePack(candidate_events=[event])
        )
        assert incident.root_causes[0].code == "MOTOR_STALL"
        assert incident.root_causes[0].evidence_event_ids == ["evt-real"]
        assert incident.lineage.model_name is None

    asyncio.run(scenario())
