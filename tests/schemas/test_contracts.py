from datetime import timedelta

import pytest
from pydantic import ValidationError

from robolog_sentinel_schemas import (
    CandidateEvent,
    CanonicalLog,
    ErrorCode,
    ErrorDetail,
    Incident,
    ParserSpec,
    RawLogEnvelope,
)


def test_raw_envelope_builds_stable_operator_match_key(
    raw_envelope_data: dict[str, object],
) -> None:
    envelope = RawLogEnvelope.model_validate(raw_envelope_data)

    assert envelope.operator_match_key.model_dump(mode="json") == {
        "tenant_id": "tenant_demo",
        "vendor": "aurora",
        "hardware_type": "motor",
        "model": "AR-M1",
        "firmware": "1.2.0",
    }


def test_raw_envelope_rejects_naive_timestamps(raw_envelope_data: dict[str, object]) -> None:
    raw_envelope_data["event_time"] = raw_envelope_data["event_time"].replace(tzinfo=None)  # type: ignore[union-attr]

    with pytest.raises(ValidationError, match="timestamp must include a timezone"):
        RawLogEnvelope.model_validate(raw_envelope_data)


def test_raw_envelope_rejects_payload_content_type_mismatch(
    raw_envelope_data: dict[str, object],
) -> None:
    raw_envelope_data["payload"] = "rpm=1200"

    with pytest.raises(ValidationError, match="application/json payload must be an object"):
        RawLogEnvelope.model_validate(raw_envelope_data)


def test_canonical_failed_parse_requires_error(raw_envelope_data: dict[str, object]) -> None:
    raw = RawLogEnvelope.model_validate(raw_envelope_data)
    common = {
        "log_id": "log-001",
        **raw.model_dump(),
        "severity": "error",
        "body": "parse failed",
        "operator_id": "aurora-motor",
        "operator_version": "1.0.0",
        "parse_status": "failed",
    }
    for key in ("content_type", "payload", "correlation_id", "transport_metadata"):
        common.pop(key)

    with pytest.raises(ValidationError, match="failed parses must include"):
        CanonicalLog.model_validate(common)

    common["parse_errors"] = [
        ErrorDetail(code=ErrorCode.PARSE_FAILED, message="invalid rpm").model_dump()
    ]
    canonical = CanonicalLog.model_validate(common)
    assert canonical.parse_errors[0].code == ErrorCode.PARSE_FAILED


def test_candidate_event_rejects_reversed_interval(base_time: object) -> None:
    with pytest.raises(ValidationError, match="end_time must not be earlier"):
        CandidateEvent.model_validate(
            {
                "event_id": "event-001",
                "tenant_id": "tenant_demo",
                "robot_id": "robot-001",
                "event_type": "motor_stall",
                "start_time": base_time,
                "end_time": base_time - timedelta(seconds=1),  # type: ignore[operator]
                "component_ids": ["robot-001-motor-01"],
                "severity": "critical",
                "anomaly_score": 0.95,
                "detector_id": "motor-rules",
                "detector_version": "1.0.0",
                "evidence_log_ids": ["log-001"],
                "dedup_key": "robot-001:motor_stall",
                "ttl_seconds": 300,
            }
        )


def test_incident_rejects_evidence_outside_event_cluster(base_time: object) -> None:
    data = {
        "incident_id": "incident-001",
        "tenant_id": "tenant_demo",
        "robot_id": "robot-001",
        "title": "Motor stall",
        "severity": "critical",
        "confidence": 0.93,
        "start_time": base_time,
        "end_time": base_time + timedelta(seconds=10),  # type: ignore[operator]
        "event_ids": ["event-001"],
        "root_causes": [
            {
                "code": "MOTOR_STALL",
                "score": 0.91,
                "component_id": "robot-001-motor-01",
                "explanation": "Low speed and high current",
                "evidence_event_ids": ["event-unknown"],
            }
        ],
        "lineage": {
            "correlation_engine_version": "1.0.0",
            "decision_policy_version": "1.0.0",
        },
    }

    with pytest.raises(ValidationError, match="outside this incident"):
        Incident.model_validate(data)


def test_parser_spec_requires_every_referenced_field_to_be_extracted(
    parser_spec_data: dict[str, object],
) -> None:
    spec = ParserSpec.model_validate(parser_spec_data)
    assert spec.metadata.parser_id == "aurora-motor"

    parser_spec_data["validations"] = [
        {
            "field": "temperature_c",
            "operation": "range",
            "arguments": {"max": 90},
            "error_code": "VALUE_OUT_OF_RANGE",
        }
    ]
    with pytest.raises(ValidationError, match="without extractors"):
        ParserSpec.model_validate(parser_spec_data)


def test_parser_spec_rejects_unsafe_regex_and_incomplete_operations(
    parser_spec_data: dict[str, object],
) -> None:
    parser_spec_data["extractors"] = [
        {
            "target": "rpm",
            "source": "(a+)+$",
            "method": "regex",
            "value_type": "number",
        }
    ]
    with pytest.raises(ValidationError, match="nested quantifiers"):
        ParserSpec.model_validate(parser_spec_data)

    parser_spec_data["extractors"] = [
        {
            "target": "rpm",
            "source": "$.rpm",
            "method": "json_path",
            "value_type": "number",
        }
    ]
    parser_spec_data["transforms"] = [{"field": "rpm", "operation": "scale", "arguments": {}}]
    with pytest.raises(ValidationError, match="numeric factor"):
        ParserSpec.model_validate(parser_spec_data)


def test_contracts_forbid_unknown_fields(raw_envelope_data: dict[str, object]) -> None:
    raw_envelope_data["surprise"] = True
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        RawLogEnvelope.model_validate(raw_envelope_data)
