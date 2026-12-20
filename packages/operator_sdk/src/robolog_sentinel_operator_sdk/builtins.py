"""Reviewed ParserSpecs bundled for the two demo vendors."""

from __future__ import annotations

from typing import Any

from robolog_sentinel_schemas import ParserSpec

_FIELDS: dict[str, str] = {
    "rpm": "number",
    "current_a": "number",
    "temperature_c": "number",
    "status": "string",
    "error_code": "string",
    "accel_x_mps2": "number",
    "accel_y_mps2": "number",
    "accel_z_mps2": "number",
    "gyro_z_rps": "number",
    "drift_bias": "number",
    "fps": "number",
    "drop_rate": "number",
    "link_status": "string",
}


def _metadata(vendor: str) -> dict[str, Any]:
    return {
        "parser_id": f"builtin-{vendor}",
        "name": f"Built-in {vendor.title()} telemetry parser",
        "version": "1.0.0",
        "description": f"Reviewed Week 3 parser for {vendor} demo hardware",
        "author": "RoboLog Sentinel",
    }


def _matchers(vendor: str) -> list[dict[str, Any]]:
    prefix, suffix, firmware, maximum, content_type = (
        ("AR", "1", "1.2.0", "2.0.0", "application/json")
        if vendor == "aurora"
        else ("NB", "7", "2.1.0", "3.0.0", "text/plain")
    )
    models = {"motor": "M", "imu": "I", "camera": "C"}
    return [
        {
            "vendor": vendor,
            "hardware_type": hardware,
            "model_pattern": f"^{prefix}-{letter}{suffix}$",
            "firmware": {"min_version": firmware, "max_version_exclusive": maximum},
            "content_type": content_type,
        }
        for hardware, letter in models.items()
    ]


def _aurora() -> ParserSpec:
    return ParserSpec.model_validate(
        {
            "metadata": _metadata("aurora"),
            "matchers": _matchers("aurora"),
            "extractors": [
                {
                    "target": field,
                    "source": f"$.{field}",
                    "method": "json_path",
                    "value_type": value_type,
                    "required": False,
                }
                for field, value_type in _FIELDS.items()
            ],
            "test_cases": [
                {
                    "name": "motor_normal",
                    "input_payload": {"rpm": 1200, "status": "RUNNING"},
                    "expected_attributes": {"rpm": 1200.0, "status": "RUNNING"},
                }
            ],
            "compatibility": {"retain_unknown_fields": True},
        }
    )


def _nebula() -> ParserSpec:
    return ParserSpec.model_validate(
        {
            "metadata": _metadata("nebula"),
            "matchers": _matchers("nebula"),
            "extractors": [
                {
                    "target": field,
                    "source": rf"(?:^|\|){field}=([^|]*)",
                    "method": "regex",
                    "value_type": value_type,
                    "required": False,
                }
                for field, value_type in _FIELDS.items()
            ],
            "test_cases": [
                {
                    "name": "motor_normal",
                    "input_payload": "kind=MOTOR|rpm=1200|status=RUNNING",
                    "expected_attributes": {"rpm": 1200.0, "status": "RUNNING"},
                }
            ],
            "compatibility": {"retain_unknown_fields": True},
        }
    )


def builtin_parser_specs() -> list[ParserSpec]:
    return [_aurora(), _nebula()]
