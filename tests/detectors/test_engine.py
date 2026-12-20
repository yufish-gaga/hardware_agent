import math
from datetime import UTC, datetime, timedelta

from robolog_sentinel_detectors import DetectorEngine, robust_z_score
from robolog_sentinel_schemas import CanonicalLog


def _log(
    index: int,
    rpm: float,
    *,
    tenant_id: str = "tenant_demo",
    robot_id: str = "robot-1",
) -> CanonicalLog:
    event_time = datetime(2026, 10, 8, 1, 0, tzinfo=UTC) + timedelta(seconds=index)
    return CanonicalLog(
        log_id=f"log-{index}",
        raw_log_id=f"raw-{index}",
        tenant_id=tenant_id,
        robot_id=robot_id,
        component_id="motor-1",
        hardware_type="motor",
        vendor="aurora",
        model="AR-M1",
        firmware="1.2.0",
        event_time=event_time,
        observed_time=event_time + timedelta(milliseconds=100),
        sequence_no=index,
        severity="info",
        body=f'{{"rpm": {rpm}}}',
        attributes={"rpm": rpm, "status": "RUNNING", "error_code": "OK"},
        raw_hash="a" * 64,
        operator_id="builtin-aurora",
        operator_version="1.0.0",
        parse_status="success",
    )


def test_flat_baseline_outlier_is_detected_by_both_statistical_baselines() -> None:
    detector = DetectorEngine(history_size=10, min_samples=3)
    for index in range(1, 4):
        assert detector.detect(_log(index, 1200)) == []

    events = detector.detect(_log(4, 1800))

    anomaly = next(item for item in events if item.event_type == "statistical_anomaly")
    assert anomaly.evidence_log_ids == ["log-4"]
    assert anomaly.rule_hits[0].rule_id == "stat-rpm"
    assert math.isinf(robust_z_score(1800, [1200, 1200, 1200]))


def test_detector_state_is_isolated_by_tenant_and_robot() -> None:
    detector = DetectorEngine(history_size=10, min_samples=3)
    for index in range(1, 4):
        detector.detect(_log(index, 1200, tenant_id="tenant-a", robot_id="robot-a"))

    events = detector.detect(_log(10, 1800, tenant_id="tenant-b", robot_id="robot-b"))

    assert events == []
