from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from robolog_sentinel_agent_a.generator import OpenAICompatibleParserSpecGenerator
from robolog_sentinel_agent_a.models import VendorDocument
from robolog_sentinel_agent_b.generator import OpenAICompatibleIncidentGenerator
from robolog_sentinel_agent_b.models import EvidencePack
from robolog_sentinel_model_gateway import ModelGateway
from robolog_sentinel_schemas import CandidateEvent


class FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeClient:
    def __init__(self, response: dict[str, Any]) -> None:
        self._response = response
        self.requests: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *_args: object) -> None:
        pass

    async def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.requests.append((url, kwargs))
        return FakeResponse(self._response)


def _parser_spec() -> dict[str, Any]:
    return {
        "metadata": {
            "parser_id": "generated-motor",
            "name": "Generated motor parser",
            "version": "1.0.0",
            "description": "Generated during adapter verification",
            "author": "Agent A",
        },
        "matchers": [
            {
                "vendor": "verifyvendor",
                "hardware_type": "motor",
                "model_pattern": "^VM-1$",
                "firmware": {"min_version": "1.0.0"},
                "content_type": "text/plain",
            }
        ],
        "extractors": [
            {
                "target": "rpm",
                "source": "rpm=([0-9]+)",
                "method": "regex",
                "value_type": "number",
            }
        ],
        "test_cases": [
            {
                "name": "normal",
                "input_payload": "rpm=1200",
                "expected_attributes": {"rpm": 1200.0},
            }
        ],
    }


def _model_response(content: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": json.dumps(content)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    }


def test_agent_a_generator_sends_strict_schema_and_records_usage(monkeypatch: Any) -> None:
    async def scenario() -> None:
        usage: list[dict[str, Any]] = []

        async def record_usage(**values: Any) -> None:
            usage.append(values)

        client = FakeClient(
            _model_response(
                {
                    "parser_spec": _parser_spec(),
                    "evidence": [
                        {
                            "field": "rpm",
                            "quote": "rpm is numeric",
                            "line_start": 1,
                            "line_end": 1,
                        }
                    ],
                }
            )
        )
        gateway = ModelGateway(
            base_url="https://models.example/v1/",
            api_key="secret",
            model="model-a",
            client=client,
        )
        generator = OpenAICompatibleParserSpecGenerator(
            base_url="https://models.example/v1/",
            api_key="secret",
            model="model-a",
            usage_recorder=record_usage,
            input_cost_per_million=2,
            output_cost_per_million=4,
            gateway=gateway,
        )
        generated = await generator.generate(
            VendorDocument(
                document_id="doc-1",
                tenant_id="tenant_demo",
                filename="motor.md",
                content="rpm is numeric",
                vendor="verifyvendor",
                hardware_type="motor",
                model="VM-1",
                firmware="1.0.0",
                content_type="text/plain",
                sample_payloads=["rpm=1200"],
            )
        )

        assert generated.parser_spec["metadata"]["parser_id"] == "generated-motor"
        url, request = client.requests[0]
        assert url == "https://models.example/v1/chat/completions"
        assert request["headers"]["Authorization"] == "Bearer secret"
        assert request["json"]["response_format"]["json_schema"]["strict"] is True
        assert usage[0]["input_tokens"] == 100
        assert usage[0]["output_tokens"] == 50
        assert usage[0]["estimated_cost_usd"] == 0.0004

    asyncio.run(scenario())


def test_agent_b_generator_validates_structured_conclusion_and_records_usage(
    monkeypatch: Any,
) -> None:
    async def scenario() -> None:
        usage: list[dict[str, Any]] = []

        async def record_usage(**values: Any) -> None:
            usage.append(values)

        conclusion = {
            "title": "Motor stall",
            "severity": "critical",
            "confidence": 0.98,
            "root_causes": [
                {
                    "code": "MOTOR_STALL",
                    "score": 0.98,
                    "component_id": "motor-1",
                    "explanation": "The motor reports a stalled state",
                    "evidence_event_ids": ["event-1"],
                }
            ],
            "conflicts": [],
            "recommended_actions": ["Stop the motor"],
        }
        client = FakeClient(_model_response(conclusion))
        gateway = ModelGateway(
            base_url="https://models.example/v1/",
            api_key="secret",
            model="model-b",
            client=client,
        )
        generator = OpenAICompatibleIncidentGenerator(
            base_url="https://models.example/v1/",
            api_key="secret",
            model="model-b",
            usage_recorder=record_usage,
            input_cost_per_million=2,
            output_cost_per_million=4,
            gateway=gateway,
        )
        when = datetime(2026, 10, 9, tzinfo=UTC)
        result = await generator.generate(
            EvidencePack(
                candidate_events=[
                    CandidateEvent(
                        event_id="event-1",
                        tenant_id="tenant_demo",
                        robot_id="robot-1",
                        event_type="motor_stall",
                        start_time=when,
                        end_time=when,
                        component_ids=["motor-1"],
                        severity="critical",
                        anomaly_score=0.98,
                        detector_id="detector-1",
                        detector_version="1.0.0",
                        evidence_log_ids=["log-1"],
                        dedup_key="robot-1:motor-1:motor_stall",
                        ttl_seconds=300,
                    )
                ]
            )
        )

        assert result.root_causes[0].evidence_event_ids == ["event-1"]
        url, request = client.requests[0]
        assert url == "https://models.example/v1/chat/completions"
        assert request["json"]["response_format"]["json_schema"]["strict"] is True
        assert "event-1" in request["json"]["messages"][1]["content"]
        assert usage[0]["agent"] == "agent_b"
        assert usage[0]["estimated_cost_usd"] == 0.0004

    asyncio.run(scenario())
