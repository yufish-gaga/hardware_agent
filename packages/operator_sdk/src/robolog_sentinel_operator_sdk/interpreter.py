"""Small, deterministic whitelist interpreter for ParserSpec."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from robolog_sentinel_schemas import (
    CanonicalLog,
    ErrorCode,
    ErrorDetail,
    ParserSpec,
    ParseStatus,
    RawLogEnvelope,
    Severity,
)
from robolog_sentinel_schemas.models import HardwareType, PayloadContentType

VersionKey = tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]


def firmware_version_key(value: str) -> VersionKey:
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?", value)
    if match is None:
        raise ValueError(f"invalid semantic version: {value}")
    major, minor, patch, prerelease = match.groups()
    identifiers = (
        tuple((0, int(item)) if item.isdigit() else (1, item) for item in prerelease.split("."))
        if prerelease
        else ()
    )
    return int(major), int(minor), int(patch), int(prerelease is None), identifiers


class DeviceIdentity(Protocol):
    vendor: str
    hardware_type: HardwareType
    model: str
    firmware: str
    content_type: PayloadContentType


def matcher_accepts(spec: ParserSpec, envelope: DeviceIdentity) -> bool:
    """Return whether any matcher in *spec* accepts the exact envelope identity."""

    firmware = firmware_version_key(envelope.firmware)
    for matcher in spec.matchers:
        maximum = matcher.firmware.max_version_exclusive
        if (
            matcher.vendor == envelope.vendor
            and matcher.hardware_type == envelope.hardware_type
            and matcher.content_type == envelope.content_type
            and re.fullmatch(matcher.model_pattern, envelope.model) is not None
            and firmware >= firmware_version_key(matcher.firmware.min_version)
            and (maximum is None or firmware < firmware_version_key(maximum))
        ):
            return True
    return False


@dataclass(frozen=True)
class ParserOutput:
    attributes: dict[str, Any]
    errors: list[ErrorDetail]


@dataclass(frozen=True)
class ReplayComparison:
    total: int
    baseline_successes: int
    candidate_successes: int
    changed_outputs: int
    changed_log_ids: list[str]


class ParserInterpreter:
    """Interpret the operations explicitly allowed by the ParserSpec schema."""

    def parse_payload(self, spec: ParserSpec, payload: str | dict[str, Any]) -> ParserOutput:
        encoded = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        if len(encoded.encode(spec.framing.encoding)) > spec.framing.max_bytes:
            return ParserOutput(
                {},
                [
                    ErrorDetail(
                        code=ErrorCode.PARSE_FAILED,
                        message="payload exceeds ParserSpec framing limit",
                        context={"max_bytes": spec.framing.max_bytes},
                    )
                ],
            )

        attributes = self._unknown_attributes(spec, payload)
        errors: list[ErrorDetail] = []
        for extractor in spec.extractors:
            try:
                raw = self._extract(payload, extractor.method, extractor.source)
                attributes[extractor.target] = self._convert(raw, extractor.value_type)
            except (KeyError, ValueError, TypeError) as exc:
                if extractor.default is not None:
                    try:
                        attributes[extractor.target] = self._convert(
                            extractor.default, extractor.value_type
                        )
                        continue
                    except (ValueError, TypeError):
                        pass
                if extractor.required:
                    errors.append(
                        ErrorDetail(
                            code=(
                                ErrorCode.REQUIRED_FIELD_MISSING
                                if isinstance(exc, KeyError)
                                else ErrorCode.INVALID_FIELD_TYPE
                            ),
                            message=f"could not extract {extractor.target}: {exc}",
                            field=extractor.target,
                        )
                    )

        for transform in spec.transforms:
            if transform.field not in attributes:
                continue
            try:
                attributes[transform.field] = self._transform(
                    attributes[transform.field], transform.operation, transform.arguments
                )
            except (KeyError, ValueError, TypeError) as exc:
                errors.append(
                    ErrorDetail(
                        code=ErrorCode.INVALID_FIELD_TYPE,
                        message=f"transform failed: {exc}",
                        field=transform.field,
                    )
                )

        for validation in spec.validations:
            try:
                message = self._validation_error(
                    attributes.get(validation.field),
                    validation.field in attributes,
                    validation.operation,
                    validation.arguments,
                )
            except (TypeError, ValueError) as exc:
                errors.append(
                    ErrorDetail(
                        code=ErrorCode.INVALID_FIELD_TYPE,
                        message=f"validation failed: {exc}",
                        field=validation.field,
                    )
                )
                continue
            if message is not None:
                try:
                    code = ErrorCode(validation.error_code)
                except ValueError:
                    code = ErrorCode.PARSE_FAILED
                errors.append(ErrorDetail(code=code, message=message, field=validation.field))
        return ParserOutput(attributes, errors)

    def parse(self, spec: ParserSpec, envelope: RawLogEnvelope) -> CanonicalLog:
        if not matcher_accepts(spec, envelope):
            raise ValueError("ParserSpec is incompatible with the log identity")
        output = self.parse_payload(spec, envelope.payload)
        body = (
            envelope.payload
            if isinstance(envelope.payload, str)
            else json.dumps(envelope.payload, sort_keys=True, ensure_ascii=False)
        )
        errors = list(output.errors)
        if len(body) > 16_384:
            body = body[:16_384]
            errors.append(
                ErrorDetail(
                    code=ErrorCode.PARSE_FAILED,
                    message="canonical body was truncated to 16384 characters",
                )
            )
        if not errors:
            parse_status = ParseStatus.SUCCESS
        elif output.attributes:
            parse_status = ParseStatus.PARTIAL
        else:
            parse_status = ParseStatus.FAILED
        severity_value = output.attributes.get("severity", Severity.INFO)
        try:
            severity = Severity(str(severity_value).lower())
        except ValueError:
            severity = Severity.INFO
        identity = f"{envelope.raw_log_id}|{spec.metadata.parser_id}|{spec.metadata.version}"
        log_id = f"log-{hashlib.sha256(identity.encode()).hexdigest()[:24]}"
        return CanonicalLog(
            log_id=log_id,
            raw_log_id=envelope.raw_log_id,
            tenant_id=envelope.tenant_id,
            robot_id=envelope.robot_id,
            component_id=envelope.component_id,
            hardware_type=envelope.hardware_type,
            vendor=envelope.vendor,
            model=envelope.model,
            firmware=envelope.firmware,
            event_time=envelope.event_time,
            observed_time=envelope.observed_time,
            sequence_no=envelope.sequence_no,
            severity=severity,
            body=body,
            attributes=output.attributes,
            trace_id=envelope.trace_id,
            span_id=envelope.span_id,
            raw_object_uri=envelope.raw_object_uri,
            raw_hash=envelope.raw_hash,
            operator_id=spec.metadata.parser_id,
            operator_version=spec.metadata.version,
            parse_status=parse_status,
            parse_errors=errors,
        )

    @staticmethod
    def _unknown_attributes(spec: ParserSpec, payload: str | dict[str, Any]) -> dict[str, Any]:
        if not spec.compatibility.get("retain_unknown_fields", False):
            return {}
        if isinstance(payload, dict):
            return dict(payload)
        result: dict[str, Any] = {}
        for token in payload.split("|"):
            if "=" in token:
                key, value = token.split("=", 1)
                result[key] = value
        return result

    @staticmethod
    def _extract(payload: str | dict[str, Any], method: str, source: str) -> Any:
        if method == "literal":
            return source
        if method == "json_path":
            if not isinstance(payload, dict) or not re.fullmatch(
                r"\$\.[A-Za-z_][A-Za-z0-9_.-]*", source
            ):
                raise ValueError("unsupported JSON path")
            value: Any = payload
            for part in source[2:].split("."):
                if not isinstance(value, dict) or part not in value:
                    raise KeyError(source)
                value = value[part]
            return value
        if method == "regex":
            if not isinstance(payload, str):
                raise ValueError("regex extraction requires text payload")
            match = re.search(source, payload)
            if match is None:
                raise KeyError(source)
            return match.group(1) if match.lastindex else match.group(0)
        raise ValueError(f"unsupported extractor method {method}")

    @staticmethod
    def _convert(value: Any, value_type: str) -> Any:
        if value_type == "string":
            if isinstance(value, (dict, list)):
                raise TypeError("object cannot be converted to string")
            return str(value)
        if value_type == "integer":
            if isinstance(value, bool):
                raise TypeError("boolean is not an integer")
            if isinstance(value, int):
                return value
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError("number is not an integer")
                return int(value)
            if re.fullmatch(r"[+-]?\d+", str(value)) is None:
                raise ValueError("expected an integer")
            return int(value)
        if value_type == "number":
            if isinstance(value, bool):
                raise TypeError("boolean is not a number")
            converted = float(value)
            if not math.isfinite(converted):
                raise ValueError("number must be finite")
            return converted
        if value_type == "boolean":
            if isinstance(value, bool):
                return value
            normalized = str(value).lower()
            if normalized in {"true", "1", "yes"}:
                return True
            if normalized in {"false", "0", "no"}:
                return False
            raise ValueError("expected a boolean")
        if value_type == "datetime":
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("datetime must include a timezone")
            return parsed
        raise ValueError(f"unsupported value type {value_type}")

    @staticmethod
    def _transform(value: Any, operation: str, arguments: dict[str, Any]) -> Any:
        if operation == "scale":
            return float(value) * float(arguments["factor"])
        if operation == "offset":
            return float(value) + float(arguments["value"])
        if operation == "lowercase":
            return str(value).lower()
        if operation == "uppercase":
            return str(value).upper()
        if operation == "enum_map":
            mapping = arguments["mapping"]
            if not isinstance(mapping, dict) or str(value) not in mapping:
                raise ValueError(f"no enum mapping for {value!r}")
            return mapping[str(value)]
        raise ValueError(f"unsupported transform {operation}")

    @staticmethod
    def _validation_error(
        value: Any,
        present: bool,
        operation: str,
        arguments: dict[str, Any],
    ) -> str | None:
        if operation == "required":
            return None if present and value is not None else "required value is missing"
        if not present:
            return None
        if operation == "range":
            minimum = arguments.get("min")
            maximum = arguments.get("max")
            if (minimum is not None and value < minimum) or (
                maximum is not None and value > maximum
            ):
                return f"value {value!r} is outside the allowed range"
            return None
        if operation == "enum":
            return None if value in arguments.get("values", []) else f"unknown enum value {value!r}"
        if operation == "regex":
            pattern = arguments.get("pattern")
            if not isinstance(pattern, str):
                return "validation regex is missing"
            return None if re.fullmatch(pattern, str(value)) else "value does not match regex"
        return f"unsupported validation {operation}"


def run_test_cases(spec: ParserSpec) -> dict[str, Any]:
    interpreter = ParserInterpreter()
    failures: list[dict[str, Any]] = []
    for case in spec.test_cases:
        output = interpreter.parse_payload(spec, case.input_payload)
        actual_codes = [error.code.value for error in output.errors]
        expected_attributes = case.expected_attributes
        attributes_differ = any(
            output.attributes.get(key) != value for key, value in expected_attributes.items()
        )
        if attributes_differ or actual_codes != case.expected_error_codes:
            failures.append(
                {
                    "name": case.name,
                    "expected_attributes": expected_attributes,
                    "actual_attributes": output.attributes,
                    "expected_error_codes": case.expected_error_codes,
                    "actual_error_codes": actual_codes,
                }
            )
    return {
        "passed": len(spec.test_cases) - len(failures),
        "failed": len(failures),
        "failures": failures,
    }


def compare_parsers(
    baseline: ParserSpec, candidate: ParserSpec, envelopes: list[RawLogEnvelope]
) -> ReplayComparison:
    interpreter = ParserInterpreter()
    changed: list[str] = []
    baseline_successes = 0
    candidate_successes = 0
    for envelope in envelopes:
        old = interpreter.parse(baseline, envelope)
        new = interpreter.parse(candidate, envelope)
        baseline_successes += old.parse_status == ParseStatus.SUCCESS
        candidate_successes += new.parse_status == ParseStatus.SUCCESS
        if old.attributes != new.attributes or old.parse_errors != new.parse_errors:
            changed.append(envelope.raw_log_id)
    return ReplayComparison(
        total=len(envelopes),
        baseline_successes=baseline_successes,
        candidate_successes=candidate_successes,
        changed_outputs=len(changed),
        changed_log_ids=changed,
    )
