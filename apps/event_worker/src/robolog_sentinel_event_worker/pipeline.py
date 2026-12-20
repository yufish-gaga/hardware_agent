"""Build the evidence chain after a log has been standardized."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from robolog_sentinel_correlation import EventCorrelator
from robolog_sentinel_detectors import DetectorEngine
from robolog_sentinel_observability import tracer
from robolog_sentinel_schemas import CandidateEvent, CanonicalLog, Incident


class EventRepository(Protocol):
    async def load_detector_state(
        self, *, tenant_id: str, robot_id: str
    ) -> dict[str, object] | None: ...

    async def save_detector_state(
        self, *, tenant_id: str, robot_id: str, state: dict[str, object]
    ) -> None: ...

    async def candidate_events_in_window(
        self,
        *,
        tenant_id: str,
        robot_id: str,
        start_time: datetime,
        end_time: datetime,
        window_seconds: int = 30,
    ) -> list[CandidateEvent]: ...

    async def find_incident_id(
        self,
        *,
        tenant_id: str,
        robot_id: str,
        start_time: datetime,
        end_time: datetime,
        window_seconds: int = 30,
    ) -> str | None: ...

    async def canonical_logs_by_ids(self, log_ids: set[str]) -> list[CanonicalLog]: ...


@dataclass(frozen=True)
class DetectionResult:
    candidate_events: list[CandidateEvent]
    incident: Incident | None


class EventPipeline:
    def __init__(
        self,
        repository: EventRepository,
        *,
        detector: DetectorEngine | None = None,
        correlator: EventCorrelator | None = None,
    ) -> None:
        self._repository = repository
        self._detector = detector or DetectorEngine()
        self._correlator = correlator or EventCorrelator()

    async def process(self, log: CanonicalLog) -> DetectionResult:
        with tracer.start_as_current_span(
            "event_pipeline.detect",
            attributes={"robolog.log.id": log.log_id, "robolog.robot_id": log.robot_id},
        ) as span:
            load_state = getattr(self._repository, "load_detector_state", None)
            save_state = getattr(self._repository, "save_detector_state", None)
            if load_state is not None and save_state is not None:
                state = await load_state(tenant_id=log.tenant_id, robot_id=log.robot_id)
                self._detector.restore_scope(log.tenant_id, log.robot_id, state)
            current = self._detector.detect(log)
            if load_state is not None and save_state is not None:
                await save_state(
                    tenant_id=log.tenant_id,
                    robot_id=log.robot_id,
                    state=self._detector.snapshot_scope(log.tenant_id, log.robot_id),
                )
            span.set_attribute("robolog.candidate_event.count", len(current))
        if not current:
            return DetectionResult([], None)
        start_time = min(item.start_time for item in current)
        end_time = max(item.end_time for item in current)
        lookup_seconds = max(
            int(self._correlator.window.total_seconds()),
            max(item.ttl_seconds for item in current),
        )
        with tracer.start_as_current_span("event_pipeline.correlate") as span:
            existing = await self._repository.candidate_events_in_window(
                tenant_id=log.tenant_id,
                robot_id=log.robot_id,
                start_time=start_time,
                end_time=end_time,
                window_seconds=lookup_seconds,
            )
            by_id = {item.event_id: item for item in [*existing, *current]}
            current_keys = {item.dedup_key for item in current}
            clusters = self._correlator.cluster(self._correlator.deduplicate(list(by_id.values())))
            cluster = next(
                items for items in clusters if current_keys & {item.dedup_key for item in items}
            )
            span.set_attribute("robolog.event_cluster.size", len(cluster))
        cluster_start = min(item.start_time for item in cluster)
        cluster_end = max(item.end_time for item in cluster)
        incident_id = await self._repository.find_incident_id(
            tenant_id=log.tenant_id,
            robot_id=log.robot_id,
            start_time=cluster_start,
            end_time=cluster_end,
            window_seconds=int(self._correlator.window.total_seconds()),
        )
        log_ids = {log_id for item in cluster for log_id in item.evidence_log_ids}
        canonical_logs = await self._repository.canonical_logs_by_ids(log_ids - {log.log_id})
        canonical_logs.append(log)
        with tracer.start_as_current_span("event_pipeline.rules"):
            incident = self._correlator.build_incident(
                cluster, incident_id=incident_id, canonical_logs=canonical_logs
            )
        return DetectionResult(cluster, incident)
