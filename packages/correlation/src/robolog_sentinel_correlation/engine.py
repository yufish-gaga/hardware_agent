"""Explainable event deduplication, correlation and conflict analysis."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from itertools import combinations

from robolog_sentinel_schemas import CandidateEvent, CanonicalLog, Incident, Severity
from robolog_sentinel_schemas.models import (
    Conflict,
    DecisionLineage,
    EvidenceEdge,
    NotificationRecord,
    RootCause,
)

_SEVERITY_RANK = {item: index for index, item in enumerate(Severity)}
_ROOT_CAUSES = {
    "motor_stall": ("MOTOR_STALL", "A stalled drive motor is the earliest high-confidence cause"),
    "motor_overheat": ("MOTOR_OVERHEAT", "Motor temperature exceeded the safe operating range"),
    "imu_drift": ("IMU_DRIFT", "The IMU drift baseline moved outside the allowed range"),
    "imu_impact": ("IMU_IMPACT", "The IMU measured a sudden impact"),
    "abnormal_vibration": ("ABNORMAL_VIBRATION", "The IMU measured abnormal vibration"),
    "camera_frame_drop": ("CAMERA_FRAME_DROP", "The camera stream degraded and dropped frames"),
    "sequence_gap": ("TELEMETRY_GAP", "The device telemetry sequence contains a gap"),
    "clock_rollback": ("DEVICE_CLOCK_ROLLBACK", "The device clock moved backwards"),
    "statistical_anomaly": ("STATISTICAL_ANOMALY", "A metric departed from its recent baseline"),
}
_ACTIONS = {
    "MOTOR_STALL": ["Immediately reduce motor power", "Inspect the drive path for obstruction"],
    "MOTOR_OVERHEAT": ["Reduce motor load", "Inspect motor cooling and bearings"],
    "IMU_DRIFT": ["Recalibrate the IMU", "Inspect mounting and thermal conditions"],
    "IMU_IMPACT": ["Stop the robot and inspect for collision damage"],
    "ABNORMAL_VIBRATION": ["Reduce speed and inspect the drivetrain"],
    "CAMERA_FRAME_DROP": ["Inspect the camera link and processing load"],
}
_ROOT_CAUSE_PRIORITY = {
    "MOTOR_STALL": 0,
    "MOTOR_OVERHEAT": 0,
    "IMU_DRIFT": 0,
    "IMU_IMPACT": 0,
    "ABNORMAL_VIBRATION": 0,
    "CAMERA_FRAME_DROP": 0,
    "TELEMETRY_GAP": 10,
    "DEVICE_CLOCK_ROLLBACK": 10,
    "STATISTICAL_ANOMALY": 20,
}
_CAUSAL_EFFECTS = {
    "motor_stall": {"abnormal_vibration", "camera_frame_drop"},
    "motor_overheat": {"camera_frame_drop"},
    "imu_impact": {"camera_frame_drop"},
}
_STATE_CONFLICTS = {
    frozenset(("RUNNING", "STOPPED")),
    frozenset(("ONLINE", "OFFLINE")),
    frozenset(("ENABLED", "DISABLED")),
}


class EventCorrelator:
    def __init__(self, *, window_seconds: int = 30) -> None:
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self.window = timedelta(seconds=window_seconds)

    def cluster(self, events: list[CandidateEvent]) -> list[list[CandidateEvent]]:
        """Group events for one robot when adjacent event times fit the window."""

        clusters: list[list[CandidateEvent]] = []
        for event in sorted(events, key=lambda item: (item.start_time, item.event_id)):
            if not clusters:
                clusters.append([event])
                continue
            previous = clusters[-1]
            same_robot = (
                previous[0].tenant_id == event.tenant_id and previous[0].robot_id == event.robot_id
            )
            if (
                same_robot
                and event.start_time <= max(item.end_time for item in previous) + self.window
            ):
                previous.append(event)
            else:
                clusters.append([event])
        return clusters

    def deduplicate(self, events: list[CandidateEvent]) -> list[CandidateEvent]:
        """Merge repeated detector output with the same key inside its declared TTL."""

        merged: list[CandidateEvent] = []
        latest_by_key: dict[tuple[str, str, str], int] = {}
        for event in sorted(events, key=lambda item: (item.start_time, item.event_id)):
            key = (event.tenant_id, event.robot_id, event.dedup_key)
            previous_index = latest_by_key.get(key)
            if previous_index is None:
                latest_by_key[key] = len(merged)
                merged.append(event)
                continue
            previous = merged[previous_index]
            if event.start_time > previous.end_time + timedelta(seconds=previous.ttl_seconds):
                latest_by_key[key] = len(merged)
                merged.append(event)
                continue
            rule_hits = {
                (item.rule_id, item.rule_version): item
                for item in [*previous.rule_hits, *event.rule_hits]
            }
            merged[previous_index] = previous.model_copy(
                update={
                    "end_time": max(previous.end_time, event.end_time),
                    "component_ids": list(
                        dict.fromkeys([*previous.component_ids, *event.component_ids])
                    ),
                    "severity": max(
                        (previous.severity, event.severity), key=_SEVERITY_RANK.__getitem__
                    ),
                    "anomaly_score": max(previous.anomaly_score, event.anomaly_score),
                    "rule_hits": list(rule_hits.values()),
                    "evidence_log_ids": list(
                        dict.fromkeys([*previous.evidence_log_ids, *event.evidence_log_ids])
                    ),
                    "ttl_seconds": max(previous.ttl_seconds, event.ttl_seconds),
                    "attributes": {**previous.attributes, **event.attributes},
                }
            )
        return sorted(merged, key=lambda item: (item.start_time, item.event_id))

    def build_incident(
        self,
        events: list[CandidateEvent],
        *,
        incident_id: str | None = None,
        prompt_version: str | None = None,
        model_name: str | None = None,
        graph_run_id: str | None = None,
        canonical_logs: list[CanonicalLog] | None = None,
    ) -> Incident:
        if not events:
            raise ValueError("an incident requires at least one candidate event")
        tenant_id = events[0].tenant_id
        robot_id = events[0].robot_id
        if any(item.tenant_id != tenant_id or item.robot_id != robot_id for item in events):
            raise ValueError("all correlated events must belong to the same tenant and robot")
        ordered = self.deduplicate(events)
        causes = self._root_causes(ordered)
        top_cause = causes[0]
        severity = max((item.severity for item in ordered), key=_SEVERITY_RANK.__getitem__)
        effective_id = incident_id or self._incident_id(tenant_id, robot_id, ordered[0].event_id)
        return Incident(
            incident_id=effective_id,
            tenant_id=tenant_id,
            robot_id=robot_id,
            title=self._title(
                top_cause.code, len({c for item in ordered for c in item.component_ids})
            ),
            severity=severity,
            confidence=top_cause.score,
            start_time=min(item.start_time for item in ordered),
            end_time=max(item.end_time for item in ordered),
            event_ids=[item.event_id for item in ordered],
            root_causes=causes,
            evidence_edges=self._edges(ordered),
            conflicts=self._conflicts(ordered, canonical_logs or []),
            recommended_actions=_ACTIONS.get(
                top_cause.code, ["Inspect the cited telemetry evidence"]
            ),
            notifications=[
                NotificationRecord(
                    channel="app",
                    status=(
                        "pending"
                        if _SEVERITY_RANK[severity] >= _SEVERITY_RANK[Severity.ERROR]
                        else "suppressed"
                    ),
                )
            ],
            lineage=DecisionLineage(
                correlation_engine_version="1.1.0",
                decision_policy_version="1.1.0",
                prompt_version=prompt_version,
                model_name=model_name,
                graph_run_id=graph_run_id,
            ),
        )

    @staticmethod
    def _root_causes(events: list[CandidateEvent]) -> list[RootCause]:
        causes: dict[str, RootCause] = {}
        for event in events:
            code, explanation = _ROOT_CAUSES.get(
                event.event_type,
                (event.event_type.upper(), "The detector reported an evidence-backed anomaly"),
            )
            existing = causes.get(code)
            evidence_ids = (
                [*existing.evidence_event_ids, event.event_id] if existing else [event.event_id]
            )
            score = max(existing.score if existing else 0.0, event.anomaly_score)
            candidate = RootCause(
                code=code,
                score=score,
                component_id=event.component_ids[0],
                explanation=explanation,
                evidence_event_ids=evidence_ids,
            )
            causes[code] = candidate
        return sorted(
            causes.values(),
            key=lambda item: (_ROOT_CAUSE_PRIORITY.get(item.code, 5), -item.score),
        )[:3]

    @staticmethod
    def _edges(events: list[CandidateEvent]) -> list[EvidenceEdge]:
        edges: list[EvidenceEdge] = []
        for left, right in combinations(events, 2):
            different_components = set(left.component_ids).isdisjoint(right.component_ids)
            causal = right.event_type in _CAUSAL_EFFECTS.get(left.event_type, set())
            edges.append(
                EvidenceEdge(
                    source_event_id=left.event_id,
                    target_event_id=right.event_id,
                    relation=(
                        "causal_rule"
                        if causal
                        else "topology"
                        if different_components
                        else "temporal"
                    ),
                    weight=0.95 if causal else 0.9 if different_components else 0.8,
                )
            )
        return edges

    @staticmethod
    def _conflicts(events: list[CandidateEvent], logs: list[CanonicalLog]) -> list[Conflict]:
        conflicts: list[Conflict] = []
        by_component: dict[str, list[CanonicalLog]] = {}
        for log in sorted(logs, key=lambda item: (item.event_time, item.log_id)):
            by_component.setdefault(log.component_id, []).append(log)

        for component_logs in by_component.values():
            for left, right in combinations(component_logs, 2):
                if abs((right.event_time - left.event_time).total_seconds()) > 1:
                    continue
                left_state = str(
                    left.attributes.get("status", left.attributes.get("state", ""))
                ).upper()
                right_state = str(
                    right.attributes.get("status", right.attributes.get("state", ""))
                ).upper()
                if frozenset((left_state, right_state)) in _STATE_CONFLICTS:
                    conflicts.append(
                        Conflict(
                            conflict_type="state",
                            description=(
                                "Component reports mutually exclusive states "
                                f"{left_state} and {right_state}"
                            ),
                            evidence_ids=[left.log_id, right.log_id],
                        )
                    )

        for log in logs:
            attributes = log.attributes
            for target, measured in (("commanded_rpm", "rpm"), ("target_rpm", "rpm")):
                if isinstance(attributes.get(target), int | float) and isinstance(
                    attributes.get(measured), int | float
                ):
                    if (
                        abs(float(attributes[target])) <= 1
                        and abs(float(attributes[measured])) >= 50
                    ):
                        conflicts.append(
                            Conflict(
                                conflict_type="numeric",
                                description=(
                                    f"{target} is zero while measured {measured} remains non-zero"
                                ),
                                evidence_ids=[log.log_id],
                            )
                        )

        by_measurement: dict[str, list[CanonicalLog]] = {}
        for log in logs:
            measurement_id = log.attributes.get("measurement_id")
            source = log.attributes.get("source", log.attributes.get("sensor_role"))
            if measurement_id is not None and source is not None:
                by_measurement.setdefault(str(measurement_id), []).append(log)
        for measurement_logs in by_measurement.values():
            for left, right in combinations(measurement_logs, 2):
                common = set(left.attributes) & set(right.attributes)
                divergent = next(
                    (
                        key
                        for key in common
                        if isinstance(left.attributes[key], int | float)
                        and isinstance(right.attributes[key], int | float)
                        and abs(float(left.attributes[key]) - float(right.attributes[key]))
                        > max(
                            abs(float(left.attributes[key])), abs(float(right.attributes[key])), 1.0
                        )
                        * 0.2
                    ),
                    None,
                )
                if divergent is not None:
                    conflicts.append(
                        Conflict(
                            conflict_type="source",
                            description=f"Sources disagree by more than 20% for {divergent}",
                            evidence_ids=[left.log_id, right.log_id],
                        )
                    )

        for component_logs in by_component.values():
            versions = {
                (item.firmware, item.operator_id, item.operator_version) for item in component_logs
            }
            if len(versions) > 1:
                conflicts.append(
                    Conflict(
                        conflict_type="version",
                        description=(
                            "The same component was decoded with inconsistent firmware "
                            "or operator versions"
                        ),
                        evidence_ids=[item.log_id for item in component_logs],
                    )
                )

        for cause in events:
            for effect in events:
                if (
                    effect.event_type in _CAUSAL_EFFECTS.get(cause.event_type, set())
                    and effect.end_time + timedelta(seconds=2) < cause.start_time
                ):
                    conflicts.append(
                        Conflict(
                            conflict_type="temporal",
                            description="A downstream effect predates its expected cause",
                            evidence_ids=[effect.event_id, cause.event_id],
                        )
                    )

        unique: dict[tuple[str, tuple[str, ...]], Conflict] = {}
        for conflict in conflicts:
            unique[(conflict.conflict_type, tuple(conflict.evidence_ids))] = conflict
        return list(unique.values())

    @staticmethod
    def _title(code: str, component_count: int) -> str:
        label = code.replace("_", " ").title()
        return f"{label} with cross-component effects" if component_count > 1 else label

    @staticmethod
    def _incident_id(tenant_id: str, robot_id: str, first_event_id: str) -> str:
        digest = hashlib.sha256(f"{tenant_id}|{robot_id}|{first_event_id}".encode()).hexdigest()
        return f"inc-{digest[:24]}"
