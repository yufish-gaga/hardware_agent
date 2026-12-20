from __future__ import annotations

import argparse
import asyncio
import json
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import pytest

from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_knowledge import cli
from robolog_sentinel_log_worker.worker import LogWorker
from robolog_sentinel_schemas import payload_sha256


async def ticker() -> None:
    while True:
        await asyncio.sleep(0.001)


def doc_data() -> dict[str, Any]:
    return {
        "source": "fixture/manual.md",
        "source_version": "1",
        "content": "# E_STALL\nInspect drive path.",
        "vendor": "aurora",
        "hardware_type": "motor",
        "model": "AR-M1",
        "firmware": {"min_version": "1.2.0", "max_version_exclusive": "2.0.0"},
    }


def test_knowledge_api_review_and_feedback_lineage(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        tick = asyncio.create_task(ticker())
        app = create_app(Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'api.db'}"))
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    response = await client.post("/v1/knowledge/documents", json=doc_data())
                    assert response.status_code == 201
                    doc_id = response.json()["document_id"]
                    detail = await client.get(f"/v1/knowledge/documents/{doc_id}")
                    assert detail.json()["document"]["source"] == "fixture/manual.md"
                    assert (await client.get("/v1/knowledge/documents/missing")).status_code == 404
                    reviewed = await client.post(
                        f"/v1/knowledge/documents/{doc_id}/review",
                        json={"approved": True, "actor_id": "operator"},
                    )
                    assert reviewed.json()["review_status"] == "approved"
                    assert (
                        await client.post(
                            "/v1/knowledge/documents/missing/review",
                            json={"approved": True, "actor_id": "operator"},
                        )
                    ).status_code == 404
                    assert (
                        await client.post(
                            "/v1/knowledge/documents",
                            json={
                                **doc_data(),
                                "firmware": {
                                    "min_version": "2.0.0",
                                    "max_version_exclusive": "1.0.0",
                                },
                            },
                        )
                    ).status_code == 422
                    payload = {
                        "rpm": 10,
                        "current_a": 13,
                        "temperature_c": 65,
                        "status": "STALLED",
                        "error_code": "E_STALL",
                    }
                    from robolog_sentinel_schemas import RawLogEnvelope

                    env = RawLogEnvelope.model_validate(
                        {
                            **raw_envelope_data,
                            "payload": payload,
                            "raw_hash": payload_sha256(payload),
                        }
                    )
                    accepted = await client.post("/v1/logs", json=env.model_dump(mode="json"))
                    assert accepted.status_code == 202
                    await LogWorker(app.state.repository, batch_size=1).drain_once()
                    incident = (await client.get("/v1/incidents")).json()["items"][0]["incident"]
                    diagnoses = await client.get(
                        f"/v1/incidents/{incident['incident_id']}/diagnoses"
                    )
                    assert diagnoses.json()[0]["status"] == "pending"
                    response = await client.post(
                        f"/v1/incidents/{incident['incident_id']}/feedback",
                        json={
                            "verdict": "root_cause_corrected",
                            "actor_id": "operator",
                            "corrected_root_cause": "MECHANICAL_OBSTRUCTION",
                            "note": "Observed obstruction; inspect path.",
                        },
                    )
                    assert response.status_code == 200
                    docs = (await client.get("/v1/knowledge/documents")).json()
                    case = next(
                        row
                        for row in docs
                        if row["document"]["source_incident_id"] == incident["incident_id"]
                    )
                    assert (
                        case["review_status"] == "pending" and case["active_index_version"] is None
                    )
                    assert case["document"]["source_feedback"]["actor_id"] == "operator"
                    metrics = (await client.get("/v1/metrics/summary")).json()
                    assert metrics["diagnosis_jobs"]["pending"] == 1
        finally:
            tick.cancel()
            with suppress(asyncio.CancelledError):
                await tick

    asyncio.run(scenario())


class FixtureEmbedding:
    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        return [[1.0, *([0.0] * 511)] for _ in texts]

    def close(self) -> None:
        pass


def test_knowledge_cli_import_review_index_and_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ROBOLOG_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("ROBOLOG_INITIALIZE_DATABASE", "true")
    monkeypatch.setattr(cli, "BGEEmbedding", FixtureEmbedding)
    manifest = tmp_path / "manifest.json"
    content = tmp_path / "manual.md"
    content.write_text("# E_STALL\nInspect drive path.")
    entry = doc_data()
    entry.pop("content")
    entry["content_path"] = "manual.md"
    manifest.write_text(json.dumps([entry]))

    async def scenario() -> None:
        tick = asyncio.create_task(ticker())
        try:
            await cli.run(argparse.Namespace(command="import", manifest=str(manifest)))
            from robolog_sentinel_control_api.db import Database
            from robolog_sentinel_knowledge.repository import KnowledgeRepository

            db = Database(f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}")
            repo = KnowledgeRepository(db.sessions)
            docs = await repo.list_documents("tenant_demo")
            assert len(docs) == 1
            doc_id = docs[0].document_id
            await cli.run(
                argparse.Namespace(
                    command="review", document_id=doc_id, reject=False, actor="operator"
                )
            )
            await cli.run(argparse.Namespace(command="index"))
            record = await repo.get_document(doc_id)
            assert record is not None and record.active_index_version
            await cli.run(
                argparse.Namespace(command="rebuild", tenant="tenant_demo", actor="operator")
            )
            await cli.run(
                argparse.Namespace(
                    command="review", document_id=doc_id, reject=True, actor="operator"
                )
            )
            assert (await repo.get_document(doc_id)).review_status == "rejected"  # type: ignore[union-attr]
            await db.dispose()
        finally:
            tick.cancel()
            with suppress(asyncio.CancelledError):
                await tick

    asyncio.run(scenario())
