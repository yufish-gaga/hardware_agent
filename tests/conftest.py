from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from robolog_sentinel_schemas import payload_sha256


@pytest.fixture
def base_time() -> datetime:
    return datetime(2026, 10, 8, 1, 0, tzinfo=UTC)


@pytest.fixture
def raw_envelope_data(base_time: datetime) -> dict[str, Any]:
    payload = {"rpm": 1200, "current_a": 2.5}
    return {
        "raw_log_id": "raw-001",
        "tenant_id": "tenant_demo",
        "robot_id": "robot-001",
        "component_id": "robot-001-motor-01",
        "hardware_type": "motor",
        "vendor": "aurora",
        "model": "AR-M1",
        "firmware": "1.2.0",
        "event_time": base_time,
        "observed_time": base_time + timedelta(milliseconds=100),
        "sequence_no": 1,
        "content_type": "application/json",
        "payload": payload,
        "correlation_id": "corr-001",
        "raw_hash": payload_sha256(payload),
    }


@pytest.fixture
def parser_spec_data() -> dict[str, Any]:
    return {
        "metadata": {
            "parser_id": "aurora-motor",
            "name": "Aurora motor parser",
            "version": "1.0.0",
            "description": "Parse Aurora AR-M1 JSON telemetry",
            "author": "RoboLog Sentinel",
        },
        "matchers": [
            {
                "vendor": "aurora",
                "hardware_type": "motor",
                "model_pattern": "^AR-M1$",
                "firmware": {"min_version": "1.2.0", "max_version_exclusive": "2.0.0"},
                "content_type": "application/json",
            }
        ],
        "extractors": [
            {
                "target": "rpm",
                "source": "$.rpm",
                "method": "json_path",
                "value_type": "number",
            }
        ],
        "validations": [
            {
                "field": "rpm",
                "operation": "range",
                "arguments": {"min": 0, "max": 4000},
                "error_code": "VALUE_OUT_OF_RANGE",
            }
        ],
        "event_rules": [
            {
                "rule_id": "low-rpm",
                "event_type": "motor_stall",
                "field": "rpm",
                "operation": "lt",
                "threshold": 50,
                "severity": "critical",
                "message": "Motor speed indicates a stall",
            }
        ],
        "test_cases": [
            {
                "name": "normal",
                "input_payload": {"rpm": 1200},
                "expected_attributes": {"rpm": 1200},
            }
        ],
    }
