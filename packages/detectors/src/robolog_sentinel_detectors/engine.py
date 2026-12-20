"""Week 5 rule, EWMA and robust Z-score detectors."""

from __future__ import annotations

import hashlib
import math
import statistics
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from robolog_sentinel_schemas import CandidateEvent, CanonicalLog, Severity
from robolog_sentinel_schemas.models import RuleHit


def robust_z_score(value: float, history: list[float]) -> float:
    """Return a median absolute deviation based Z-score."""

    if not history:
        return 0.0
    median = statistics.median(history)
    deviation = statistics.median(abs(item - median) for item in history)
    if deviation == 0:
        return 0.0 if value == median else math.copysign(math.inf, value - median)
    return 0.6745 * (value - median) / deviation


@dataclass
class EWMA:
    """Small online EWMA baseline with an exponentially weighted variance."""

    alpha: float = 0.25
    mean: float | None = None
    variance: float = 0.0
    count: int = 0

    def score(self, value: float) -> float:
        if self.mean is None:
            return 0.0
        standard_deviation = math.sqrt(max(self.variance, 1e-12))
        return abs(value - self.mean) / standard_deviation

    def update(self, value: float) -> None:
        if self.mean is None:
            self.mean = value
            self.count = 1
            return
        difference = value - self.mean
        self.mean += self.alpha * difference
        self.variance = (1 - self.alpha) * (self.variance + self.alpha * difference * difference)
        self.count += 1


@dataclass(frozen=True)
class _Rule:
    rule_id: str
    event_type: str
    field: str
    operation: str
    threshold: Any
    severity: Severity
    score: float
    description: str


_RULES = (
    _Rule(
        "motor-stall-status",
        "motor_stall",
        "status",
        "in",
        {"STALLED"},
        Severity.CRITICAL,
        0.99,
        "Motor reports a stalled state",
    ),
    _Rule(
        "motor-stall-code",
        "motor_stall",
        "error_code",
        "in",
        {"E_STALL"},
        Severity.CRITICAL,
        0.99,
        "Motor reports a stall error",
    ),
    _Rule(
        "motor-overheat",
        "motor_overheat",
        "temperature_c",
        "gte",
        85.0,
        Severity.ERROR,
        0.95,
        "Motor temperature exceeds 85 C",
    ),
    _Rule(
        "imu-drift",
        "imu_drift",
        "drift_bias",
        "gte",
        0.4,
        Severity.WARN,
        0.90,
        "IMU drift bias exceeds the allowed range",
    ),
    _Rule(
        "imu-impact",
        "imu_impact",
        "status",
        "in",
        {"IMPACT"},
        Severity.ERROR,
        0.96,
        "IMU reports an impact",
    ),
    _Rule(
        "imu-vibration",
        "abnormal_vibration",
        "status",
        "in",
        {"VIBRATION"},
        Severity.ERROR,
        0.93,
        "IMU reports abnormal vibration",
    ),
    _Rule(
        "camera-drop-rate",
        "camera_frame_drop",
        "drop_rate",
        "gte",
        0.2,
        Severity.ERROR,
        0.94,
        "Camera frame drop rate exceeds 20 percent",
    ),
    _Rule(
        "camera-low-fps",
        "camera_frame_drop",
        "fps",
        "lt",
        20.0,
        Severity.ERROR,
        0.90,
        "Camera frame rate is below 20 fps",
    ),
)

_NUMERIC_FIELDS = (
    "rpm",
    "current_a",
    "temperature_c",
    "accel_x_mps2",
    "gyro_z_rps",
    "drift_bias",
    "fps",
    "drop_rate",
)

_SEVERITY_RANK = {item: index for index, item in enumerate(Severity)}


class DetectorEngine:
    """Detect one candidate per event type while retaining exact log evidence."""

    def __init__(self, *, history_size: int = 30, min_samples: int = 5) -> None:
        if history_size < 3 or min_samples < 3 or min_samples > history_size:
            raise ValueError("detector history must contain at least three samples")
        self._history_size = history_size
        self._min_samples = min_samples
        self._history: dict[tuple[str, str, str, str], deque[float]] = defaultdict(
            lambda: deque(maxlen=self._history_size)
        )
        self._ewma: dict[tuple[str, str, str, str], EWMA] = defaultdict(EWMA)
        self._last_sequence: dict[tuple[str, str, str], int] = {}
        self._last_time: dict[tuple[str, str, str], datetime] = {}

    def detect(self, log: CanonicalLog) -> list[CandidateEvent]:
        hits: dict[str, list[RuleHit]] = defaultdict(list)
        metadata: dict[str, tuple[Severity, float]] = {}
        for rule in _RULES:
            value = log.attributes.get(rule.field)
            if value is not None and self._matches(value, rule.operation, rule.threshold):
                hits[rule.event_type].append(
                    RuleHit(
                        rule_id=rule.rule_id,
                        rule_version="1.0.0",
                        description=rule.description,
                        score=rule.score,
                        observed_value=value,
                        threshold=(
                            sorted(rule.threshold)
                            if isinstance(rule.threshold, set)
                            else rule.threshold
                        ),
                    )
                )
                previous = metadata.get(rule.event_type)
                if previous is None or _SEVERITY_RANK[rule.severity] > _SEVERITY_RANK[previous[0]]:
                    metadata[rule.event_type] = (rule.severity, rule.score)

        self._detect_quality(log, hits, metadata)
        self._detect_statistics(log, hits, metadata)
        return [
            self._event(log, event_type, rule_hits, *metadata[event_type])
            for event_type, rule_hits in hits.items()
        ]

    def snapshot_scope(self, tenant_id: str, robot_id: str) -> dict[str, Any]:
        """Serialize one robot's online baseline so another worker can continue it."""

        return {
            "version": 1,
            "history": [
                {"component_id": key[2], "field": key[3], "values": list(values)}
                for key, values in self._history.items()
                if key[:2] == (tenant_id, robot_id)
            ],
            "ewma": [
                {
                    "component_id": key[2],
                    "field": key[3],
                    "alpha": value.alpha,
                    "mean": value.mean,
                    "variance": value.variance,
                    "count": value.count,
                }
                for key, value in self._ewma.items()
                if key[:2] == (tenant_id, robot_id)
            ],
            "quality": [
                {
                    "component_id": key[2],
                    "sequence_no": sequence,
                    "event_time": self._last_time[key].isoformat()
                    if key in self._last_time
                    else None,
                }
                for key, sequence in self._last_sequence.items()
                if key[:2] == (tenant_id, robot_id)
            ],
        }

    def restore_scope(self, tenant_id: str, robot_id: str, state: dict[str, Any] | None) -> None:
        """Replace one robot's local baseline with the persisted authoritative state."""

        prefix = (tenant_id, robot_id)
        for history_key in [item for item in self._history if item[:2] == prefix]:
            del self._history[history_key]
        for ewma_key in [item for item in self._ewma if item[:2] == prefix]:
            del self._ewma[ewma_key]
        for sequence_key in [item for item in self._last_sequence if item[:2] == prefix]:
            del self._last_sequence[sequence_key]
        for time_key in [item for item in self._last_time if item[:2] == prefix]:
            del self._last_time[time_key]
        if not state:
            return
        if state.get("version") != 1:
            raise ValueError("unsupported detector state version")
        for item in state.get("history", []):
            numeric_key = (tenant_id, robot_id, str(item["component_id"]), str(item["field"]))
            self._history[numeric_key].extend(float(value) for value in item.get("values", []))
        for item in state.get("ewma", []):
            numeric_key = (tenant_id, robot_id, str(item["component_id"]), str(item["field"]))
            self._ewma[numeric_key] = EWMA(
                alpha=float(item.get("alpha", 0.25)),
                mean=float(item["mean"]) if item.get("mean") is not None else None,
                variance=float(item.get("variance", 0.0)),
                count=int(item.get("count", 0)),
            )
        for item in state.get("quality", []):
            quality_key = (tenant_id, robot_id, str(item["component_id"]))
            self._last_sequence[quality_key] = int(item["sequence_no"])
            event_time = item.get("event_time")
            if event_time:
                self._last_time[quality_key] = datetime.fromisoformat(str(event_time))

    def _detect_quality(
        self,
        log: CanonicalLog,
        hits: dict[str, list[RuleHit]],
        metadata: dict[str, tuple[Severity, float]],
    ) -> None:
        component_key = (log.tenant_id, log.robot_id, log.component_id)
        previous_sequence = self._last_sequence.get(component_key)
        if previous_sequence is not None and log.sequence_no > previous_sequence + 1:
            hits["sequence_gap"].append(
                RuleHit(
                    rule_id="sequence-gap",
                    rule_version="1.0.0",
                    description="Device sequence number skipped one or more records",
                    score=0.8,
                    observed_value=log.sequence_no,
                    threshold=previous_sequence + 1,
                )
            )
            metadata["sequence_gap"] = (Severity.WARN, 0.8)
        previous_time = self._last_time.get(component_key)
        if previous_time is not None and log.event_time < previous_time:
            hits["clock_rollback"].append(
                RuleHit(
                    rule_id="clock-rollback",
                    rule_version="1.0.0",
                    description="Device event time moved backwards",
                    score=0.8,
                    observed_value=log.event_time.isoformat(),
                    threshold=str(previous_time),
                )
            )
            metadata["clock_rollback"] = (Severity.WARN, 0.8)
        self._last_sequence[component_key] = max(log.sequence_no, previous_sequence or 0)
        if previous_time is None or log.event_time > previous_time:
            self._last_time[component_key] = log.event_time

    def _detect_statistics(
        self,
        log: CanonicalLog,
        hits: dict[str, list[RuleHit]],
        metadata: dict[str, tuple[Severity, float]],
    ) -> None:
        for field in _NUMERIC_FIELDS:
            raw_value = log.attributes.get(field)
            if isinstance(raw_value, bool) or not isinstance(raw_value, int | float):
                continue
            value = float(raw_value)
            key = (log.tenant_id, log.robot_id, log.component_id, field)
            history = self._history[key]
            baseline = self._ewma[key]
            if len(history) >= self._min_samples:
                robust_score = abs(robust_z_score(value, list(history)))
                ewma_score = baseline.score(value)
                if robust_score >= 3.5 and ewma_score >= 3.0:
                    score = min(0.99, max(robust_score / 8, ewma_score / 8))
                    hits["statistical_anomaly"].append(
                        RuleHit(
                            rule_id=f"stat-{field}",
                            rule_version="1.0.0",
                            description=f"{field} deviates from both robust and EWMA baselines",
                            score=score,
                            observed_value=value,
                            threshold={"robust_z": 3.5, "ewma_z": 3.0},
                        )
                    )
                    metadata["statistical_anomaly"] = (Severity.WARN, score)
            history.append(value)
            baseline.update(value)

    @staticmethod
    def _matches(value: Any, operation: str, threshold: Any) -> bool:
        if operation == "in":
            return value in threshold
        try:
            numeric = float(value)
            expected = float(threshold)
        except (TypeError, ValueError):
            return False
        return numeric >= expected if operation == "gte" else numeric < expected

    @staticmethod
    def _event(
        log: CanonicalLog,
        event_type: str,
        rule_hits: list[RuleHit],
        severity: Severity,
        score: float,
    ) -> CandidateEvent:
        identity = f"{log.log_id}|{event_type}"
        event_id = f"evt-{hashlib.sha256(identity.encode()).hexdigest()[:24]}"
        return CandidateEvent(
            event_id=event_id,
            tenant_id=log.tenant_id,
            robot_id=log.robot_id,
            event_type=event_type,
            start_time=log.event_time,
            end_time=log.event_time,
            component_ids=[log.component_id],
            severity=severity,
            anomaly_score=score,
            detector_id="builtin-detectors",
            detector_version="1.0.0",
            rule_hits=rule_hits,
            evidence_log_ids=[log.log_id],
            dedup_key=f"{log.tenant_id}:{log.robot_id}:{log.component_id}:{event_type}",
            ttl_seconds=300,
            attributes={"operator_id": log.operator_id, "operator_version": log.operator_version},
        )
