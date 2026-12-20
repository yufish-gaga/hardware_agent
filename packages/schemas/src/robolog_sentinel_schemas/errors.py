"""Stable, machine-readable error codes used across process boundaries."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ErrorCode(StrEnum):
    INVALID_ENVELOPE = "INVALID_ENVELOPE"
    UNSUPPORTED_SCHEMA_VERSION = "UNSUPPORTED_SCHEMA_VERSION"
    DEVICE_IDENTITY_MISSING = "DEVICE_IDENTITY_MISSING"
    OPERATOR_NOT_FOUND = "OPERATOR_NOT_FOUND"
    OPERATOR_INCOMPATIBLE = "OPERATOR_INCOMPATIBLE"
    PARSE_FAILED = "PARSE_FAILED"
    REQUIRED_FIELD_MISSING = "REQUIRED_FIELD_MISSING"
    INVALID_FIELD_TYPE = "INVALID_FIELD_TYPE"
    VALUE_OUT_OF_RANGE = "VALUE_OUT_OF_RANGE"
    UNKNOWN_ENUM_VALUE = "UNKNOWN_ENUM_VALUE"
    DOCUMENT_NOT_FOUND = "DOCUMENT_NOT_FOUND"
    AGENT_UNAVAILABLE = "AGENT_UNAVAILABLE"
    AGENT_RUN_NOT_FOUND = "AGENT_RUN_NOT_FOUND"
    DUPLICATE_LOG = "DUPLICATE_LOG"
    SEQUENCE_GAP = "SEQUENCE_GAP"
    CLOCK_ROLLBACK = "CLOCK_ROLLBACK"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: ErrorCode
    message: str = Field(min_length=1, max_length=500)
    field: str | None = Field(default=None, max_length=200)
    context: dict[str, Any] = Field(default_factory=dict)
    retryable: bool = False
