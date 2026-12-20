"""Versioned domain contracts shared by every RoboLog Sentinel component."""

from .errors import ErrorCode, ErrorDetail
from .models import (
    CandidateEvent,
    CanonicalLog,
    DiagnosticAction,
    HardwareType,
    Incident,
    KnowledgeReference,
    OperatorMatchKey,
    ParserSpec,
    ParseStatus,
    RawLogEnvelope,
    Severity,
    payload_sha256,
)
from .versioning import SCHEMA_VERSION, is_compatible_schema_version

__all__ = [
    "SCHEMA_VERSION",
    "CandidateEvent",
    "CanonicalLog",
    "DiagnosticAction",
    "ErrorCode",
    "ErrorDetail",
    "HardwareType",
    "Incident",
    "KnowledgeReference",
    "OperatorMatchKey",
    "ParseStatus",
    "ParserSpec",
    "RawLogEnvelope",
    "Severity",
    "is_compatible_schema_version",
    "payload_sha256",
]
