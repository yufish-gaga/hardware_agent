from copy import deepcopy

import pytest

from robolog_sentinel_operator_sdk import (
    ParserInterpreter,
    builtin_parser_specs,
    compare_parsers,
    matcher_accepts,
    run_test_cases,
)
from robolog_sentinel_schemas import ErrorCode, ParserSpec, RawLogEnvelope


def test_builtins_parse_both_vendor_formats() -> None:
    aurora, nebula = builtin_parser_specs()
    interpreter = ParserInterpreter()

    aurora_output = interpreter.parse_payload(
        aurora, {"rpm": 1200, "status": "RUNNING", "new_vendor_field": 7}
    )
    nebula_output = interpreter.parse_payload(
        nebula, "kind=MOTOR|rpm=1199.5|status=RUNNING|new_vendor_field=7"
    )

    assert aurora_output.attributes["rpm"] == 1200.0
    assert aurora_output.attributes["new_vendor_field"] == 7
    assert nebula_output.attributes["rpm"] == 1199.5
    assert nebula_output.attributes["new_vendor_field"] == "7"
    assert run_test_cases(aurora)["failed"] == 0
    assert run_test_cases(nebula)["failed"] == 0


def test_interpreter_applies_whitelisted_transforms_and_validations(
    parser_spec_data: dict[str, object],
) -> None:
    data = deepcopy(parser_spec_data)
    data["extractors"] = [
        {
            "target": "rpm",
            "source": "$.rpm",
            "method": "json_path",
            "value_type": "number",
        },
        {
            "target": "status",
            "source": "$.status",
            "method": "json_path",
            "value_type": "string",
        },
        {
            "target": "enabled",
            "source": "$.enabled",
            "method": "json_path",
            "value_type": "boolean",
        },
    ]
    data["transforms"] = [
        {"field": "rpm", "operation": "scale", "arguments": {"factor": 2}},
        {"field": "rpm", "operation": "offset", "arguments": {"value": 5}},
        {"field": "status", "operation": "lowercase"},
        {
            "field": "status",
            "operation": "enum_map",
            "arguments": {"mapping": {"running": "ok"}},
        },
    ]
    data["validations"] = [
        {
            "field": "rpm",
            "operation": "range",
            "arguments": {"min": 0, "max": 100},
            "error_code": "VALUE_OUT_OF_RANGE",
        },
        {
            "field": "status",
            "operation": "enum",
            "arguments": {"values": ["ok"]},
            "error_code": "UNKNOWN_ENUM_VALUE",
        },
        {
            "field": "status",
            "operation": "regex",
            "arguments": {"pattern": "ok"},
            "error_code": "PARSE_FAILED",
        },
        {
            "field": "enabled",
            "operation": "required",
            "arguments": {},
            "error_code": "REQUIRED_FIELD_MISSING",
        },
    ]
    data["event_rules"] = []
    data["test_cases"] = [
        {
            "name": "normal",
            "input_payload": {"rpm": 10, "status": "RUNNING", "enabled": "true"},
            "expected_attributes": {"rpm": 25, "status": "ok", "enabled": True},
        }
    ]
    spec = ParserSpec.model_validate(data)

    good = ParserInterpreter().parse_payload(
        spec, {"rpm": 10, "status": "RUNNING", "enabled": "yes"}
    )
    bad = ParserInterpreter().parse_payload(
        spec, {"rpm": 80, "status": "UNKNOWN", "enabled": "maybe"}
    )

    assert good.attributes == {"rpm": 25.0, "status": "ok", "enabled": True}
    assert good.errors == []
    assert {error.code for error in bad.errors} >= {
        ErrorCode.VALUE_OUT_OF_RANGE,
        ErrorCode.INVALID_FIELD_TYPE,
    }
    assert run_test_cases(spec)["passed"] == 1


def test_interpreter_reports_limits_missing_fields_and_bad_types(
    parser_spec_data: dict[str, object],
) -> None:
    data = deepcopy(parser_spec_data)
    data["framing"] = {"max_bytes": 3}
    limited = ParserSpec.model_validate(data)
    output = ParserInterpreter().parse_payload(limited, {"rpm": 1})
    assert output.errors[0].code == ErrorCode.PARSE_FAILED

    data.pop("framing")
    data["test_cases"] = [
        {
            "name": "broken_expectation",
            "input_payload": {},
            "expected_attributes": {"rpm": 1},
            "expected_error_codes": [],
        }
    ]
    spec = ParserSpec.model_validate(data)
    output = ParserInterpreter().parse_payload(spec, {})
    assert output.errors[0].code == ErrorCode.REQUIRED_FIELD_MISSING
    assert run_test_cases(spec)["failed"] == 1

    data["extractors"] = [
        {
            "target": "rpm",
            "source": "$.rpm",
            "method": "json_path",
            "value_type": "integer",
        }
    ]
    data["validations"] = []
    data["event_rules"] = []
    integer_spec = ParserSpec.model_validate(data)
    non_integer = ParserInterpreter().parse_payload(integer_spec, {"rpm": 1.5})
    assert non_integer.errors[0].code == ErrorCode.INVALID_FIELD_TYPE


def test_match_parse_and_replay_comparison(
    parser_spec_data: dict[str, object], raw_envelope_data: dict[str, object]
) -> None:
    baseline = ParserSpec.model_validate(parser_spec_data)
    candidate_data = deepcopy(parser_spec_data)
    candidate_data["metadata"]["version"] = "1.1.0"  # type: ignore[index]
    candidate_data["transforms"] = [
        {"field": "rpm", "operation": "scale", "arguments": {"factor": 0.5}}
    ]
    candidate_data["test_cases"] = [
        {
            "name": "normal",
            "input_payload": {"rpm": 1200},
            "expected_attributes": {"rpm": 600},
        }
    ]
    candidate = ParserSpec.model_validate(candidate_data)
    envelope = RawLogEnvelope.model_validate(raw_envelope_data)

    assert matcher_accepts(baseline, envelope)
    canonical = ParserInterpreter().parse(baseline, envelope)
    comparison = compare_parsers(baseline, candidate, [envelope])

    assert canonical.operator_version == "1.0.0"
    assert canonical.attributes["rpm"] == 1200.0
    assert comparison.changed_outputs == 1
    assert comparison.changed_log_ids == ["raw-001"]

    incompatible = envelope.model_copy(update={"firmware": "3.0.0"})
    assert not matcher_accepts(baseline, incompatible)
    prerelease = envelope.model_copy(update={"firmware": "1.2.0-beta.1"})
    assert not matcher_accepts(baseline, prerelease)
    with pytest.raises(ValueError, match="incompatible"):
        ParserInterpreter().parse(baseline, incompatible)

    large_spec = baseline.model_copy(
        update={"framing": baseline.framing.model_copy(update={"max_bytes": 100_000})}
    )
    large_envelope = envelope.model_copy(update={"payload": {"rpm": 1200, "padding": "x" * 20_000}})
    truncated = ParserInterpreter().parse(large_spec, large_envelope)
    assert len(truncated.body) == 16_384
    assert truncated.parse_status.value == "partial"
