import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any

import httpx

from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_schemas import RawLogEnvelope


async def _tick() -> None:
    # This keeps Anaconda's event loop responsive to aiosqlite worker callbacks.
    while True:
        await asyncio.sleep(0.001)


@asynccontextmanager
async def _client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    ticker = asyncio.create_task(_tick())
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'week3.db'}",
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


async def _wait(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        body = (await client.get(url)).json()
        if body["status"] in {"succeeded", "failed"}:
            return body
        await asyncio.sleep(0.01)
    raise AssertionError("ingestion did not finish")


def test_worker_uses_active_builtin_parser_and_persists_canonical_log(
    tmp_path: Path, raw_envelope_data: dict[str, object]
) -> None:
    async def scenario() -> None:
        async with _client(tmp_path) as client:
            payload = RawLogEnvelope.model_validate(raw_envelope_data).model_dump(mode="json")
            accepted = await client.post("/v1/logs", json=payload)
            completed = await _wait(client, accepted.json()["status_url"])

            assert completed["status"] == "succeeded"
            page = await client.get("/v1/canonical-logs", params={"tenant_id": "tenant_demo"})
            assert page.status_code == 200
            canonical = page.json()["items"][0]["canonical"]
            assert canonical["attributes"]["rpm"] == 1200.0
            assert canonical["operator_id"] == "builtin-aurora"
            detail = await client.get(f"/v1/canonical-logs/{canonical['log_id']}")
            assert detail.status_code == 200
            assert (await client.get("/v1/canonical-logs/missing")).status_code == 404

    asyncio.run(scenario())


def test_operator_api_compares_activates_and_rolls_back(
    tmp_path: Path, raw_envelope_data: dict[str, object]
) -> None:
    async def scenario() -> None:
        async with _client(tmp_path) as client:
            listed = await client.get("/v1/operators")
            assert listed.status_code == 200
            assert len(listed.json()["items"]) == 2

            current = await client.get("/v1/operators/builtin-aurora/versions/1.0.0")
            candidate = deepcopy(current.json()["spec"])
            candidate["metadata"]["version"] = "1.1.0"
            candidate["metadata"]["description"] = "Week 3 replay candidate"
            candidate["transforms"] = [
                {"field": "rpm", "operation": "scale", "arguments": {"factor": 0.5}}
            ]
            candidate["test_cases"] = [
                {
                    "name": "motor_normal",
                    "input_payload": {"rpm": 1200, "status": "RUNNING"},
                    "expected_attributes": {"rpm": 600.0, "status": "RUNNING"},
                }
            ]
            registered = await client.post("/v1/operators", json=candidate)
            duplicate = await client.post("/v1/operators", json=candidate)
            assert registered.status_code == 201
            assert duplicate.status_code == 200
            assert registered.json()["test_report"]["failed"] == 0

            envelope = RawLogEnvelope.model_validate(raw_envelope_data).model_dump(mode="json")
            compared = await client.post(
                "/v1/operators/builtin-aurora/versions/1.1.0/compare",
                json={"baseline_version": "1.0.0", "envelopes": [envelope]},
            )
            assert compared.status_code == 200
            assert compared.json()["changed_outputs"] == 1

            activated = await client.post(
                "/v1/operators/builtin-aurora/activate", json={"version": "1.1.0"}
            )
            assert activated.status_code == 200
            assert activated.json()["status"] == "active"
            rolled_back = await client.post("/v1/operators/builtin-aurora/rollback")
            assert rolled_back.status_code == 200
            assert rolled_back.json()["version"] == "1.0.0"

            missing = await client.get("/v1/operators/missing/versions/1.0.0")
            assert missing.status_code == 404
            no_previous = await client.post("/v1/operators/builtin-nebula/rollback")
            assert no_previous.status_code == 409

    asyncio.run(scenario())
