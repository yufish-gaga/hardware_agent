"""Trusted processing shared by the stream worker and its correctness checks."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from robolog_sentinel_detectors import DetectorEngine
from robolog_sentinel_operator_sdk import ParserInterpreter, builtin_parser_specs, matcher_accepts
from robolog_sentinel_schemas import RawLogEnvelope


def partition_key(envelope: RawLogEnvelope) -> bytes:
    """Keep one robot ordered while allowing different robots to spread across partitions."""

    return f"{envelope.tenant_id}:{envelope.robot_id}".encode()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _canonical_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_json(payload).encode()).hexdigest()


def _clickhouse_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


@dataclass(frozen=True)
class ProcessedEnvelope:
    raw: dict[str, Any]
    canonical: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, Any] | None = None


class StreamProcessor:
    """Run the same built-in ParserSpecs and detector used by the stable replay path."""

    def __init__(self, detector: DetectorEngine | None = None) -> None:
        self._interpreter = ParserInterpreter()
        self._detector = detector or DetectorEngine()
        self._specs = builtin_parser_specs()

    def process(
        self,
        envelope: RawLogEnvelope,
        *,
        benchmark_run_id: str = "live",
        published_at_ms: int | None = None,
    ) -> ProcessedEnvelope:
        now = datetime.now(UTC)
        envelope_payload = envelope.model_dump(mode="json")
        raw = {
            "benchmark_run_id": benchmark_run_id,
            "raw_log_id": envelope.raw_log_id,
            "tenant_id": envelope.tenant_id,
            "robot_id": envelope.robot_id,
            "component_id": envelope.component_id,
            "event_time": _clickhouse_time(envelope.event_time),
            "envelope": _json(envelope_payload),
            "ingested_at": _clickhouse_time(now),
        }
        spec = next((item for item in self._specs if matcher_accepts(item, envelope)), None)
        if spec is None:
            return ProcessedEnvelope(
                raw=raw,
                error=self._error(
                    benchmark_run_id,
                    envelope.raw_log_id,
                    "OPERATOR_NOT_FOUND",
                    "no compatible built-in ParserSpec",
                    now,
                ),
            )

        try:
            canonical = self._interpreter.parse(spec, envelope)
            canonical_payload = canonical.model_dump(mode="json")
            latency_ms = (
                max(0.0, time.time() * 1_000 - published_at_ms)
                if published_at_ms is not None
                else 0.0
            )
            canonical_row = {
                "benchmark_run_id": benchmark_run_id,
                "log_id": canonical.log_id,
                "raw_log_id": canonical.raw_log_id,
                "tenant_id": canonical.tenant_id,
                "robot_id": canonical.robot_id,
                "component_id": canonical.component_id,
                "event_time": _clickhouse_time(canonical.event_time),
                "operator_id": canonical.operator_id,
                "operator_version": canonical.operator_version,
                "parse_status": canonical.parse_status.value,
                "canonical": _json(canonical_payload),
                "canonical_hash": _canonical_hash(canonical_payload),
                "processing_latency_ms": latency_ms,
                "processed_at": _clickhouse_time(now),
            }
            candidates = [
                {
                    "benchmark_run_id": benchmark_run_id,
                    "event_id": event.event_id,
                    "raw_log_id": envelope.raw_log_id,
                    "tenant_id": event.tenant_id,
                    "robot_id": event.robot_id,
                    "event_type": event.event_type,
                    "start_time": _clickhouse_time(event.start_time),
                    "end_time": _clickhouse_time(event.end_time),
                    "candidate": _json(event.model_dump(mode="json")),
                    "processed_at": _clickhouse_time(now),
                }
                for event in self._detector.detect(canonical)
            ]
            return ProcessedEnvelope(raw=raw, canonical=canonical_row, candidates=candidates)
        except Exception as exc:
            return ProcessedEnvelope(
                raw=raw,
                error=self._error(
                    benchmark_run_id,
                    envelope.raw_log_id,
                    type(exc).__name__,
                    str(exc),
                    now,
                ),
            )

    @staticmethod
    def _error(
        benchmark_run_id: str,
        raw_log_id: str,
        code: str,
        message: str,
        now: datetime,
    ) -> dict[str, Any]:
        return {
            "benchmark_run_id": benchmark_run_id,
            "raw_log_id": raw_log_id,
            "error_code": code[:128],
            "message": message[:2_000],
            "failed_at": _clickhouse_time(now),
        }
