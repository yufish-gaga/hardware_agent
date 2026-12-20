import asyncio
from pathlib import Path
from typing import Any

import httpx
from langgraph.checkpoint.memory import InMemorySaver

from robolog_sentinel_agent_a import FieldEvidence, GeneratedParserSpec, VendorDocument
from robolog_sentinel_agent_a.service import AgentAService
from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import Database
from robolog_sentinel_control_api.repository import LogRepository

DOCUMENT = """# Nebula Dynamics NB-M7 Motor Telemetry 2.1

- Firmware: `2.1.0`
- Fields: `rpm` is a number measured in rpm.
- Format: pipe-delimited UTF-8 `key=value` tokens.
"""


async def _tick() -> None:
    # This keeps Anaconda's event loop responsive to aiosqlite worker callbacks.
    while True:
        await asyncio.sleep(0.001)


class RepairingGenerator:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def generate(
        self,
        _document: object,
        *,
        previous_spec: dict[str, Any] | None = None,
        validation_errors: list[str] | None = None,
    ) -> GeneratedParserSpec:
        self.calls.append(validation_errors or [])
        spec = {
            "metadata": {
                "parser_id": "generated-nebula-motor",
                "name": "Generated Nebula motor parser",
                "version": "1.0.0",
                "description": "Generated from the reviewed NB-M7 vendor document",
                "author": "Agent A",
            },
            "matchers": [
                {
                    "vendor": "nebula",
                    "hardware_type": "motor",
                    "model_pattern": "^NB-M7$",
                    "firmware": {
                        "min_version": "2.1.0",
                        "max_version_exclusive": "3.0.0",
                    },
                    "content_type": "text/plain",
                }
            ],
            "extractors": [
                {
                    "target": "rpm",
                    "source": r"(?:^|\|)rpm=([^|]*)",
                    "method": "regex",
                    "value_type": "number",
                }
            ],
            "test_cases": [
                {
                    "name": "normal",
                    "input_payload": "kind=MOTOR|rpm=1200",
                    "expected_attributes": {"rpm": 1200.0},
                }
            ],
        }
        if previous_spec is None:
            spec["test_cases"] = []
        return GeneratedParserSpec(
            parser_spec=spec,
            evidence=[
                FieldEvidence(
                    field="rpm",
                    quote="`rpm` is a number measured in rpm",
                    line_start=4,
                    line_end=4,
                )
            ],
        )


def test_vendor_document_generation_repairs_interrupts_and_requires_human_activation(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        ticker = asyncio.create_task(_tick())
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'week4.db'}")
        try:
            await database.initialize()
            repository = LogRepository(database.sessions)
            generator = RepairingGenerator()
            agent = AgentAService(
                generator=generator,
                repository=repository,
                checkpointer=InMemorySaver(),
            )
            app = create_app(
                Settings(initialize_database=False),
                repository_override=repository,
                agent_a_override=agent,
            )
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    uploaded = await client.post(
                        "/v1/vendor-documents",
                        json={
                            "filename": "nebula_motor.md",
                            "content": DOCUMENT,
                            "vendor": "nebula",
                            "hardware_type": "motor",
                            "model": "NB-M7",
                            "firmware": "2.1.0",
                            "content_type": "text/plain",
                            "sample_payloads": ["kind=MOTOR|rpm=1200"],
                        },
                    )
                    assert uploaded.status_code == 201

                    generated = await client.post(
                        "/v1/operators/generate",
                        json={"document_id": uploaded.json()["document_id"]},
                    )
                    assert generated.status_code == 202
                    report = generated.json()
                    assert report["status"] == "review_required"
                    assert report["repair_attempts"] == 1
                    assert report["evidence"][0]["quote"] in DOCUMENT
                    assert len(generator.calls) == 2
                    assert generator.calls[1]

                    operator = await repository.get_operator(
                        tenant_id="tenant_demo",
                        parser_id="generated-nebula-motor",
                        version="1.0.0",
                    )
                    assert operator is not None
                    assert operator.status == "review_required"
                    assert operator.activated_at is None

                    queried = await client.get(f"/v1/operators/{report['run_id']}/report")
                    assert queried.status_code == 200
                    assert queried.json()["status"] == "review_required"

                    approved = await client.post(
                        f"/v1/operators/{report['run_id']}/approve",
                        json={
                            "approved": True,
                            "reviewer_id": "reviewer@example.com",
                            "note": "Evidence and self-tests checked",
                        },
                    )
                    assert approved.status_code == 200
                    assert approved.json()["status"] == "approved"

                    operator = await repository.get_operator(
                        tenant_id="tenant_demo",
                        parser_id="generated-nebula-motor",
                        version="1.0.0",
                    )
                    assert operator is not None
                    assert operator.status == "approved"
                    assert operator.activated_at is None

                    missing = await client.get("/v1/operators/not-a-run/report")
                    assert missing.status_code == 404
                    assert missing.json()["error"]["code"] == "AGENT_RUN_NOT_FOUND"
        finally:
            await database.dispose()
            ticker.cancel()

    asyncio.run(scenario())


class UnsupportedEvidenceGenerator(RepairingGenerator):
    async def generate(
        self,
        document: object,
        *,
        previous_spec: dict[str, Any] | None = None,
        validation_errors: list[str] | None = None,
    ) -> GeneratedParserSpec:
        generated = await super().generate(
            document,
            previous_spec=({} if previous_spec is None else previous_spec),
            validation_errors=validation_errors,
        )
        data = generated.model_dump()
        data["evidence"][0]["quote"] = "invented field definition"
        return GeneratedParserSpec.model_validate(data)


def test_agent_does_not_register_a_spec_with_invented_evidence(tmp_path: Path) -> None:
    async def scenario() -> None:
        ticker = asyncio.create_task(_tick())
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'failed-evidence.db'}")
        try:
            await database.initialize()
            repository = LogRepository(database.sessions)
            agent = AgentAService(
                generator=UnsupportedEvidenceGenerator(),
                repository=repository,
                checkpointer=InMemorySaver(),
            )
            report = await agent.start(
                VendorDocument(
                    document_id="doc-1",
                    tenant_id="tenant_demo",
                    filename="nebula_motor.md",
                    content=DOCUMENT,
                    vendor="nebula",
                    hardware_type="motor",
                    model="NB-M7",
                    firmware="2.1.0",
                    content_type="text/plain",
                    sample_payloads=["kind=MOTOR|rpm=1200"],
                )
            )
            assert report.status == "failed"
            assert report.repair_attempts == 2
            assert "not present" in report.validation_errors[0]
            assert (
                await repository.get_operator(
                    tenant_id="tenant_demo",
                    parser_id="generated-nebula-motor",
                    version="1.0.0",
                )
                is None
            )
        finally:
            await database.dispose()
            ticker.cancel()

    asyncio.run(scenario())
