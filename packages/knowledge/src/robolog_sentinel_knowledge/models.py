"""Versioned, device-scoped knowledge contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from robolog_sentinel_operator_sdk.interpreter import firmware_version_key
from robolog_sentinel_schemas import CanonicalLog
from robolog_sentinel_schemas.models import (
    FirmwareCompatibility,
    HardwareType,
    Identifier,
    KnowledgeReference,
    Sha256,
    StrictModel,
)

from .documents import DocumentSource


class KnowledgeDocument(StrictModel):
    tenant_id: Identifier = "tenant_demo"
    source: str = Field(min_length=1, max_length=500)
    source_version: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=200_000)
    vendor: Identifier
    hardware_type: HardwareType
    model: Identifier
    firmware: FirmwareCompatibility
    source_incident_id: Identifier | None = None
    source_feedback: dict[str, str | None] | None = None
    source_metadata: DocumentSource | None = None

    @model_validator(mode="after")
    def valid_firmware_range(self) -> KnowledgeDocument:
        maximum = self.firmware.max_version_exclusive
        if maximum is not None and firmware_version_key(maximum) <= firmware_version_key(
            self.firmware.min_version
        ):
            raise ValueError("firmware range must be nonempty")
        return self


class KnowledgeChunk(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    chunk_id: Identifier
    document_id: Identifier
    tenant_id: Identifier
    content: str = Field(min_length=1, max_length=2000)
    content_hash: Sha256
    source: str = Field(min_length=1, max_length=500)
    source_version: str = Field(min_length=1, max_length=128)
    vendor: Identifier
    hardware_type: HardwareType
    model: Identifier
    firmware: FirmwareCompatibility
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    split_version: str = "1.0.0"
    rerank_score: float | None = Field(default=None, ge=0, le=1)
    reranker_model: str | None = None
    reranker_revision: str | None = None
    index_version: str
    embedding_model: str
    embedding_revision: str
    error_codes: list[str] = Field(default_factory=list)
    relevance: float = Field(default=0, ge=0, le=1)
    source_incident_id: Identifier | None = None
    source_page: int | None = Field(default=None, ge=1)
    approved_at: datetime

    @model_validator(mode="after")
    def ordered_lines(self) -> KnowledgeChunk:
        if self.end_line < self.start_line:
            raise ValueError("knowledge line range is reversed")
        return self

    def reference(self, quote: str) -> KnowledgeReference:
        return KnowledgeReference(
            chunk_id=self.chunk_id,
            document_id=self.document_id,
            content_hash=self.content_hash,
            source=self.source,
            source_version=self.source_version,
            start_line=self.start_line,
            end_line=self.end_line,
            quote=quote,
            source_page=self.source_page,
        )


def document_applies(doc: KnowledgeDocument, log: CanonicalLog) -> bool:
    return (
        doc.tenant_id == log.tenant_id
        and doc.vendor == log.vendor
        and doc.model == log.model
        and doc.hardware_type == log.hardware_type
        and firmware_version_key(log.firmware) >= firmware_version_key(doc.firmware.min_version)
        and (
            doc.firmware.max_version_exclusive is None
            or firmware_version_key(log.firmware)
            < firmware_version_key(doc.firmware.max_version_exclusive)
        )
    )
