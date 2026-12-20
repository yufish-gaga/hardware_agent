"""Small resilient gateway for OpenAI-compatible structured model calls."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from opentelemetry import metrics

_meter = metrics.get_meter("robolog-sentinel.model-gateway")
_request_duration = _meter.create_histogram(
    "robolog.model.request.duration", unit="ms", description="Structured model request latency"
)
_request_attempts = _meter.create_counter(
    "robolog.model.request.attempts", unit="{attempt}", description="Model HTTP attempts"
)
_request_failures = _meter.create_counter(
    "robolog.model.request.failures", unit="{failure}", description="Model request failures"
)


class ModelGatewayError(RuntimeError):
    """Raised after a model request is rejected or exhausts safe retries."""


@dataclass(frozen=True)
class StructuredModelResponse:
    content: dict[str, Any]
    usage: dict[str, Any]
    attempts: int
    latency_ms: float


class ModelGateway:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        max_concurrency: int = 4,
        retry_base_seconds: float = 0.25,
        circuit_failure_threshold: int = 5,
        circuit_cooldown_seconds: float = 30.0,
        client: Any | None = None,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random_fn: Callable[[], float] = random.random,
    ) -> None:
        if max_attempts <= 0 or max_concurrency <= 0 or circuit_failure_threshold <= 0:
            raise ValueError("model gateway counts must be positive")
        if timeout_seconds <= 0 or retry_base_seconds < 0 or circuit_cooldown_seconds <= 0:
            raise ValueError("model gateway durations are invalid")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self._max_attempts = max_attempts
        self._retry_base_seconds = retry_base_seconds
        self._failure_threshold = circuit_failure_threshold
        self._cooldown_seconds = circuit_cooldown_seconds
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._sleeper = sleeper
        self._random = random_fn
        self._consecutive_failures = 0
        self._circuit_opened_at: float | None = None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def structured_output(
        self,
        *,
        schema_name: str,
        schema: dict[str, Any],
        messages: list[dict[str, str]],
    ) -> StructuredModelResponse:
        self._ensure_circuit_available()
        started = time.perf_counter()
        async with self._semaphore:
            for attempt in range(1, self._max_attempts + 1):
                try:
                    _request_attempts.add(1, {"model": self.model})
                    response = await self._client.post(
                        f"{self.base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                        json={
                            "model": self.model,
                            "temperature": 0,
                            "response_format": {
                                "type": "json_schema",
                                "json_schema": {
                                    "name": schema_name,
                                    "strict": True,
                                    "schema": schema,
                                },
                            },
                            "messages": messages,
                        },
                    )
                    status_code = int(getattr(response, "status_code", 200))
                    if status_code in {408, 429} or status_code >= 500:
                        raise _RetryableStatus(status_code)
                    response.raise_for_status()
                    payload = response.json()
                    content = payload["choices"][0]["message"]["content"]
                    parsed = json.loads(content) if isinstance(content, str) else content
                    if not isinstance(parsed, dict):
                        raise ModelGatewayError("model structured output must be a JSON object")
                    self._record_success()
                    _request_duration.record(
                        (time.perf_counter() - started) * 1_000,
                        {"model": self.model, "outcome": "success"},
                    )
                    usage = payload.get("usage")
                    return StructuredModelResponse(
                        content=parsed,
                        usage=usage if isinstance(usage, dict) else {},
                        attempts=attempt,
                        latency_ms=(time.perf_counter() - started) * 1_000,
                    )
                except (httpx.TransportError, _RetryableStatus) as exc:
                    self._record_failure()
                    _request_failures.add(1, {"model": self.model, "reason": type(exc).__name__})
                    if attempt >= self._max_attempts:
                        _request_duration.record(
                            (time.perf_counter() - started) * 1_000,
                            {"model": self.model, "outcome": "failed"},
                        )
                        raise ModelGatewayError(
                            f"model request exhausted {attempt} attempts: {type(exc).__name__}"
                        ) from exc
                    delay = self._retry_base_seconds * (2 ** (attempt - 1))
                    await self._sleeper(delay * (0.5 + self._random()))
                except httpx.HTTPStatusError as exc:
                    self._record_failure()
                    _request_failures.add(1, {"model": self.model, "reason": "client_status"})
                    raise ModelGatewayError(
                        f"model request was rejected with HTTP {exc.response.status_code}"
                    ) from exc
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    self._record_failure()
                    _request_failures.add(1, {"model": self.model, "reason": "invalid_response"})
                    raise ModelGatewayError("model returned an invalid response envelope") from exc
        raise AssertionError("model retry loop exited unexpectedly")

    def _ensure_circuit_available(self) -> None:
        if self._circuit_opened_at is None:
            return
        if time.monotonic() - self._circuit_opened_at >= self._cooldown_seconds:
            self._circuit_opened_at = None
            self._consecutive_failures = 0
            return
        raise ModelGatewayError("model circuit breaker is open")

    def _record_success(self) -> None:
        self._consecutive_failures = 0
        self._circuit_opened_at = None

    def _record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._failure_threshold:
            self._circuit_opened_at = time.monotonic()


class _RetryableStatus(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"retryable model HTTP status {status_code}")
