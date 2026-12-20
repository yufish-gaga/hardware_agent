"""Validated Agent A boundary models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from robolog_sentinel_knowledge.documents import DocumentSource
from robolog_sentinel_schemas import HardwareType, ParserSpec
from robolog_sentinel_schemas.models import PayloadContentType


class AgentModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VendorDocument(AgentModel):
    document_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=200_000)
    vendor: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    hardware_type: HardwareType
    model: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    firmware: str = Field(pattern=r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
    content_type: PayloadContentType
    sample_payloads: list[str | dict[str, Any]] = Field(default_factory=list, max_length=20)
    source_metadata: DocumentSource | None = None


class FieldEvidence(AgentModel):
    field: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    quote: str = Field(min_length=1, max_length=1_000)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class GeneratedParserSpec(AgentModel):
    parser_spec: dict[str, Any]
    evidence: list[FieldEvidence] = Field(min_length=1)


class ReviewDecision(AgentModel):
    approved: bool
    reviewer_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:@-]+$")
    note: str | None = Field(default=None, max_length=2_000)


class AgentAReport(AgentModel):
    run_id: str
    document_id: str
    status: Literal["generating", "repairing", "failed", "review_required", "approved", "rejected"]
    parser_spec: ParserSpec | None = None
    evidence: list[FieldEvidence] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)
    repair_attempts: int = Field(ge=0)
    test_report: dict[str, Any] | None = None
    decision: ReviewDecision | None = None
    prompt_version: str = "2.0.0"
    document_hash: str | None = None
    source_metadata: DocumentSource | None = None
    context_mode: Literal["full_text", "retrieved"] = "full_text"
    retrieved_ranges: list[list[int]] = Field(default_factory=list)
