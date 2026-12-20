"""Core Pydantic contracts for RoboLog Sentinel."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .errors import ErrorDetail
from .versioning import SCHEMA_VERSION

Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$"
    ),
]
SemVer = Annotated[
    str,
    StringConstraints(pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$"),
]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]


def payload_sha256(payload: str | dict[str, Any]) -> str:
    """Hash payloads with the stable representation shared by producers and workers."""

    serialized = (
        payload
        if isinstance(payload, str)
        else json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    )
    return hashlib.sha256(serialized.encode()).hexdigest()


def _validate_safe_regex(value: str) -> str:
    re.compile(value)
    forbidden = ("(?=", "(?!", "(?<=", "(?<!", "(?P", "(?#")
    if any(token in value for token in forbidden) or re.search(r"\\[1-9]", value):
        raise ValueError("regex uses a forbidden advanced construct")
    if re.search(r"\([^)]*[+*][^)]*\)[+*{]", value) or re.search(r"\([^)]*\|[^)]*\)[+*{]", value):
        raise ValueError("regex contains nested quantifiers")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, use_enum_values=False)


class HardwareType(StrEnum):
    MOTOR = "motor"
    IMU = "imu"
    CAMERA = "camera"


class Severity(StrEnum):
    TRACE = "trace"
    DEBUG = "debug"
    INFO = "info"
    WARN = "warn"
    ERROR = "error"
    CRITICAL = "critical"


class PayloadContentType(StrEnum):
    JSON = "application/json"
    TEXT = "text/plain"


class ParseStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"


class IncidentStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    CLOSED = "closed"


class OperatorMatchKey(StrictModel):
    """Exact device identity used to select a compatible ParserSpec."""

    tenant_id: Identifier
    vendor: Identifier
    hardware_type: HardwareType
    model: Identifier
    firmware: Identifier


class RawLogEnvelope(StrictModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    raw_log_id: Identifier
    tenant_id: Identifier
    robot_id: Identifier
    component_id: Identifier
    hardware_type: HardwareType
    vendor: Identifier
    model: Identifier
    firmware: Identifier
    event_time: datetime
    observed_time: datetime
    sequence_no: int = Field(ge=0)
    content_type: PayloadContentType
    payload: str | dict[str, Any]
    correlation_id: Identifier
    trace_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    span_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{16}$")
    raw_object_uri: str | None = Field(default=None, max_length=2048)
    raw_hash: Sha256
    transport_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_time", "observed_time")
    @classmethod
    def timestamps_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def payload_matches_content_type(self) -> RawLogEnvelope:
        if self.content_type == PayloadContentType.JSON and not isinstance(self.payload, dict):
            raise ValueError("application/json payload must be an object")
        if self.content_type == PayloadContentType.TEXT and not isinstance(self.payload, str):
            raise ValueError("text/plain payload must be a string")
        return self

    @property
    def operator_match_key(self) -> OperatorMatchKey:
        return OperatorMatchKey(
            tenant_id=self.tenant_id,
            vendor=self.vendor,
            hardware_type=self.hardware_type,
            model=self.model,
            firmware=self.firmware,
        )


class CanonicalLog(StrictModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    log_id: Identifier
    raw_log_id: Identifier
    tenant_id: Identifier
    robot_id: Identifier
    component_id: Identifier
    hardware_type: HardwareType
    vendor: Identifier
    model: Identifier
    firmware: Identifier
    event_time: datetime
    observed_time: datetime
    sequence_no: int = Field(ge=0)
    severity: Severity
    body: str = Field(min_length=1, max_length=16_384)
    attributes: dict[str, Any] = Field(default_factory=dict)
    trace_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    span_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{16}$")
    raw_object_uri: str | None = Field(default=None, max_length=2048)
    raw_hash: Sha256
    operator_id: Identifier
    operator_version: SemVer
    parse_status: ParseStatus
    parse_errors: list[ErrorDetail] = Field(default_factory=list)

    @field_validator("event_time", "observed_time")
    @classmethod
    def timestamps_must_be_timezone_aware(cls, value: datetime) -> datetime:
        return RawLogEnvelope.timestamps_must_be_timezone_aware(value)

    @model_validator(mode="after")
    def parse_error_consistency(self) -> CanonicalLog:
        if self.parse_status == ParseStatus.SUCCESS and self.parse_errors:
            raise ValueError("successful parses cannot contain parse_errors")
        if self.parse_status == ParseStatus.FAILED and not self.parse_errors:
            raise ValueError("failed parses must include at least one parse error")
        return self


class RuleHit(StrictModel):
    rule_id: Identifier
    rule_version: SemVer
    description: str = Field(min_length=1, max_length=500)
    score: Confidence
    observed_value: Any | None = None
    threshold: Any | None = None


class CandidateEvent(StrictModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    event_id: Identifier
    tenant_id: Identifier
    robot_id: Identifier
    event_type: Identifier
    start_time: datetime
    end_time: datetime
    component_ids: list[Identifier] = Field(min_length=1)
    severity: Severity
    anomaly_score: Confidence
    detector_id: Identifier
    detector_version: SemVer
    rule_hits: list[RuleHit] = Field(default_factory=list)
    evidence_log_ids: list[Identifier] = Field(min_length=1)
    dedup_key: Identifier
    ttl_seconds: int = Field(gt=0, le=604_800)
    attributes: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_interval(self) -> CandidateEvent:
        if self.end_time < self.start_time:
            raise ValueError("end_time must not be earlier than start_time")
        return self


class RootCause(StrictModel):
    code: Identifier
    score: Confidence
    component_id: Identifier
    explanation: str = Field(min_length=1, max_length=1_000)
    evidence_event_ids: list[Identifier] = Field(min_length=1)


class EvidenceEdge(StrictModel):
    source_event_id: Identifier
    target_event_id: Identifier
    relation: Literal["temporal", "topology", "shared_code", "causal_rule"]
    weight: Confidence


class Conflict(StrictModel):
    conflict_type: Literal["state", "numeric", "temporal", "source", "version"]
    description: str = Field(min_length=1, max_length=1_000)
    evidence_ids: list[Identifier] = Field(min_length=1)


class NotificationRecord(StrictModel):
    channel: Identifier
    status: Literal["pending", "sent", "failed", "suppressed"]
    attempted_at: datetime | None = None
    error: str | None = Field(default=None, max_length=500)


class HumanFeedback(StrictModel):
    verdict: Literal["confirmed", "false_positive", "root_cause_corrected"]
    actor_id: Identifier
    submitted_at: datetime
    corrected_root_cause: Identifier | None = None
    note: str | None = Field(default=None, max_length=2_000)

    @model_validator(mode="after")
    def corrected_verdict_has_root_cause(self) -> HumanFeedback:
        # Keep pre-Week-7 stored corrections readable; the API requires the structured code.
        if self.verdict != "root_cause_corrected" and self.corrected_root_cause is not None:
            raise ValueError("corrected_root_cause is only valid for root_cause_corrected")
        return self


class DecisionLineage(StrictModel):
    correlation_engine_version: SemVer
    decision_policy_version: SemVer
    prompt_version: SemVer | None = None
    model_name: str | None = Field(default=None, max_length=200)
    graph_run_id: Identifier | None = None


class KnowledgeReference(StrictModel):
    chunk_id: Identifier
    document_id: Identifier
    content_hash: Sha256
    source: str = Field(min_length=1, max_length=500)
    source_version: str = Field(min_length=1, max_length=128)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    source_page: int | None = Field(default=None, ge=1)
    quote: str = Field(min_length=1, max_length=1000)


class DiagnosticAction(StrictModel):
    code: Literal[
        "inspect_drive", "inspect_cooling", "inspect_imu", "inspect_camera", "manual_review"
    ]
    component_id: Identifier | None = None


class Incident(StrictModel):
    schema_version: Literal["1.0", "1.1", "1.2"] = "1.2"
    incident_id: Identifier
    tenant_id: Identifier
    robot_id: Identifier
    title: str = Field(min_length=1, max_length=300)
    status: IncidentStatus = IncidentStatus.OPEN
    severity: Severity
    confidence: Confidence
    start_time: datetime
    end_time: datetime
    event_ids: list[Identifier] = Field(min_length=1)
    root_causes: list[RootCause] = Field(min_length=1)
    evidence_edges: list[EvidenceEdge] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    notifications: list[NotificationRecord] = Field(default_factory=list)
    feedback: list[HumanFeedback] = Field(default_factory=list)
    lineage: DecisionLineage
    diagnosis_status: Literal["pending", "running", "succeeded", "fallback", "failed"] = "pending"
    model_confidence: Confidence | None = None
    decision_score: Confidence | None = None
    knowledge_refs: list[KnowledgeReference] = Field(default_factory=list)
    structured_actions: list[DiagnosticAction] = Field(default_factory=list)
    review_required: bool = False
    fallback_reason: str | None = Field(default=None, max_length=1000)
    retrieval_reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def valid_interval_and_evidence(self) -> Incident:
        if self.end_time < self.start_time:
            raise ValueError("end_time must not be earlier than start_time")
        known_events = set(self.event_ids)
        referenced = {
            event_id for cause in self.root_causes for event_id in cause.evidence_event_ids
        }
        if not referenced <= known_events:
            raise ValueError("root cause references an event outside this incident")
        return self


class ParserMetadata(StrictModel):
    parser_id: Identifier
    name: str = Field(min_length=1, max_length=200)
    version: SemVer
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    description: str = Field(min_length=1, max_length=1_000)
    author: str = Field(min_length=1, max_length=200)


class FirmwareCompatibility(StrictModel):
    min_version: SemVer
    max_version_exclusive: SemVer | None = None


class ParserMatcher(StrictModel):
    vendor: Identifier
    hardware_type: HardwareType
    model_pattern: str = Field(min_length=1, max_length=200)
    firmware: FirmwareCompatibility
    content_type: PayloadContentType

    @field_validator("model_pattern")
    @classmethod
    def validate_regex(cls, value: str) -> str:
        return _validate_safe_regex(value)


class FramingSpec(StrictModel):
    mode: Literal["single", "line"] = "single"
    encoding: Literal["utf-8"] = "utf-8"
    max_bytes: int = Field(default=65_536, gt=0, le=1_048_576)


class ExtractorSpec(StrictModel):
    target: Identifier
    source: str = Field(min_length=1, max_length=500)
    method: Literal["json_path", "regex", "literal"]
    value_type: Literal["string", "integer", "number", "boolean", "datetime"]
    required: bool = True
    default: Any | None = None

    @model_validator(mode="after")
    def validate_source(self) -> ExtractorSpec:
        if self.method == "regex":
            _validate_safe_regex(self.source)
        if (
            self.method == "json_path"
            and re.fullmatch(r"\$\.[A-Za-z_][A-Za-z0-9_.-]*", self.source) is None
        ):
            raise ValueError("json_path must be a simple dotted object path")
        return self


class TransformSpec(StrictModel):
    field: Identifier
    operation: Literal["scale", "offset", "lowercase", "uppercase", "enum_map"]
    arguments: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_arguments(self) -> TransformSpec:
        if self.operation == "scale" and not isinstance(self.arguments.get("factor"), int | float):
            raise ValueError("scale requires a numeric factor")
        if self.operation == "offset" and not isinstance(self.arguments.get("value"), int | float):
            raise ValueError("offset requires a numeric value")
        if self.operation == "enum_map" and not isinstance(self.arguments.get("mapping"), dict):
            raise ValueError("enum_map requires a mapping object")
        return self


class ValidationSpec(StrictModel):
    field: Identifier
    operation: Literal["range", "enum", "regex", "required"]
    arguments: dict[str, Any] = Field(default_factory=dict)
    error_code: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_arguments(self) -> ValidationSpec:
        if self.operation == "range":
            minimum = self.arguments.get("min")
            maximum = self.arguments.get("max")
            if minimum is None and maximum is None:
                raise ValueError("range requires min or max")
            if minimum is not None and not isinstance(minimum, int | float):
                raise ValueError("range min must be numeric")
            if maximum is not None and not isinstance(maximum, int | float):
                raise ValueError("range max must be numeric")
            if minimum is not None and maximum is not None and minimum > maximum:
                raise ValueError("range min must not exceed max")
        elif self.operation == "enum":
            values = self.arguments.get("values")
            if not isinstance(values, list) or not values:
                raise ValueError("enum requires a non-empty values list")
        elif self.operation == "regex":
            pattern = self.arguments.get("pattern")
            if not isinstance(pattern, str):
                raise ValueError("regex validation requires a pattern")
            _validate_safe_regex(pattern)
        return self


class EventRuleSpec(StrictModel):
    rule_id: Identifier
    event_type: Identifier
    field: Identifier
    operation: Literal["gt", "gte", "lt", "lte", "eq", "in"]
    threshold: Any
    severity: Severity
    message: str = Field(min_length=1, max_length=500)


class ParserTestCase(StrictModel):
    name: Identifier
    input_payload: str | dict[str, Any]
    expected_attributes: dict[str, Any] = Field(default_factory=dict)
    expected_error_codes: list[str] = Field(default_factory=list)


class ParserSpec(StrictModel):
    metadata: ParserMetadata
    matchers: list[ParserMatcher] = Field(min_length=1)
    framing: FramingSpec = Field(default_factory=FramingSpec)
    extractors: list[ExtractorSpec] = Field(min_length=1)
    transforms: list[TransformSpec] = Field(default_factory=list)
    validations: list[ValidationSpec] = Field(default_factory=list)
    event_rules: list[EventRuleSpec] = Field(default_factory=list)
    test_cases: list[ParserTestCase] = Field(min_length=1)
    compatibility: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def referenced_fields_are_extracted(self) -> ParserSpec:
        fields = {extractor.target for extractor in self.extractors}
        referenced = (
            {item.field for item in self.transforms}
            | {item.field for item in self.validations}
            | {item.field for item in self.event_rules}
        )
        missing = referenced - fields
        if missing:
            raise ValueError(f"spec references fields without extractors: {sorted(missing)}")
        return self
