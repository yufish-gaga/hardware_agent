from datetime import UTC, datetime, timedelta

from robolog_sentinel_correlation import EventCorrelator
from robolog_sentinel_schemas import CandidateEvent, CanonicalLog


def _event(
    event_id: str,
    event_type: str,
    when: datetime,
    *,
    component: str,
    dedup_key: str,
    score: float = 0.8,
) -> CandidateEvent:
    return CandidateEvent(
        event_id=event_id,
        tenant_id="tenant_demo",
        robot_id="robot-week7",
        event_type=event_type,
        start_time=when,
        end_time=when,
        component_ids=[component],
        severity="critical",
        anomaly_score=score,
        detector_id="rules",
        detector_version="1.0.0",
        evidence_log_ids=[f"log-{event_id}"],
        dedup_key=dedup_key,
        ttl_seconds=30,
    )


def _log(
    log_id: str,
    when: datetime,
    attributes: dict[str, object],
    *,
    firmware: str = "1.0.0",
) -> CanonicalLog:
    return CanonicalLog(
        log_id=log_id,
        raw_log_id=f"raw-{log_id}",
        tenant_id="tenant_demo",
        robot_id="robot-week7",
        component_id="motor-1",
        hardware_type="motor",
        vendor="aurora",
        model="AR-M1",
        firmware=firmware,
        event_time=when,
        observed_time=when,
        sequence_no=1,
        severity="error",
        body="test",
        attributes=attributes,
        raw_hash="a" * 64,
        operator_id="operator",
        operator_version="1.0.0",
        parse_status="success",
    )


def test_ttl_dedup_merges_evidence_without_losing_peak_severity() -> None:
    when = datetime(2026, 10, 9, tzinfo=UTC)
    correlator = EventCorrelator()

    events = correlator.deduplicate(
        [
            _event("one", "motor_stall", when, component="motor-1", dedup_key="stall"),
            _event(
                "two",
                "motor_stall",
                when + timedelta(seconds=2),
                component="motor-1",
                dedup_key="stall",
                score=0.95,
            ),
        ]
    )

    assert len(events) == 1
    assert events[0].event_id == "one"
    assert events[0].anomaly_score == 0.95
    assert events[0].evidence_log_ids == ["log-one", "log-two"]


def test_incident_detects_all_documented_conflict_types() -> None:
    when = datetime(2026, 10, 9, tzinfo=UTC)
    correlator = EventCorrelator()
    effect = _event(
        "effect",
        "camera_frame_drop",
        when,
        component="camera-1",
        dedup_key="camera-drop",
    )
    cause = _event(
        "cause",
        "motor_stall",
        when + timedelta(seconds=5),
        component="motor-1",
        dedup_key="stall",
    )
    logs = [
        _log(
            "one",
            when,
            {
                "status": "RUNNING",
                "commanded_rpm": 0,
                "rpm": 100,
                "measurement_id": "rpm-1",
                "source": "primary",
            },
        ),
        _log(
            "two",
            when,
            {
                "status": "STOPPED",
                "rpm": 200,
                "measurement_id": "rpm-1",
                "source": "backup",
            },
            firmware="1.1.0",
        ),
    ]

    incident = correlator.build_incident([effect, cause], canonical_logs=logs)

    assert {item.conflict_type for item in incident.conflicts} == {
        "state",
        "numeric",
        "temporal",
        "source",
        "version",
    }
    assert incident.notifications[0].status == "pending"
    assert incident.lineage.correlation_engine_version == "1.1.0"
