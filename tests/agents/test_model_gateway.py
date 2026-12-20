from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from robolog_sentinel_model_gateway import ModelGateway, ModelGatewayError


class Response:
    def __init__(self, status_code: int, content: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._content = content or {"ok": True}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://models.example/v1/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("failed", request=request, response=response)

    def json(self) -> dict[str, Any]:
        return {
            "choices": [{"message": {"content": json.dumps(self._content)}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }


class SequenceClient:
    def __init__(self, responses: list[Response | Exception]) -> None:
        self.responses = responses
        self.calls = 0

    async def post(self, *_args: Any, **_kwargs: Any) -> Response:
        item = self.responses[self.calls]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return item


def _gateway(client: SequenceClient, **kwargs: Any) -> ModelGateway:
    async def no_sleep(_delay: float) -> None:
        return None

    return ModelGateway(
        base_url="https://models.example/v1",
        api_key="secret",
        model="test-model",
        client=client,
        sleeper=no_sleep,
        random_fn=lambda: 0.5,
        **kwargs,
    )


def test_gateway_retries_transient_status_and_returns_structured_output() -> None:
    async def scenario() -> None:
        client = SequenceClient([Response(503), Response(200, {"answer": "ok"})])
        result = await _gateway(client).structured_output(
            schema_name="answer",
            schema={"type": "object"},
            messages=[{"role": "user", "content": "test"}],
        )

        assert result.content == {"answer": "ok"}
        assert result.attempts == 2
        assert result.usage["prompt_tokens"] == 3
        assert client.calls == 2

    asyncio.run(scenario())


def test_gateway_does_not_retry_non_retryable_client_error() -> None:
    async def scenario() -> None:
        client = SequenceClient([Response(400)])
        with pytest.raises(ModelGatewayError, match="HTTP 400"):
            await _gateway(client).structured_output(
                schema_name="answer",
                schema={"type": "object"},
                messages=[],
            )
        assert client.calls == 1

    asyncio.run(scenario())


def test_gateway_opens_circuit_after_repeated_transport_failures() -> None:
    async def scenario() -> None:
        request = httpx.Request("POST", "https://models.example")
        client = SequenceClient(
            [
                httpx.ReadTimeout("timeout", request=request),
                httpx.ReadTimeout("timeout", request=request),
            ]
        )
        gateway = _gateway(client, max_attempts=1, circuit_failure_threshold=2)

        with pytest.raises(ModelGatewayError, match="exhausted"):
            await gateway.structured_output(schema_name="a", schema={}, messages=[])
        with pytest.raises(ModelGatewayError, match="exhausted"):
            await gateway.structured_output(schema_name="a", schema={}, messages=[])
        with pytest.raises(ModelGatewayError, match="circuit breaker"):
            await gateway.structured_output(schema_name="a", schema={}, messages=[])

        assert client.calls == 2

    asyncio.run(scenario())
