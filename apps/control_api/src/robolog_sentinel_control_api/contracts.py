"""HTTP response contracts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from robolog_sentinel_agent_a import AgentAReport, ReviewDecision
from robolog_sentinel_knowledge.documents import DocumentSource
from robolog_sentinel_knowledge.models import KnowledgeDocument
from robolog_sentinel_schemas import (
    CandidateEvent,
    CanonicalLog,
    ErrorDetail,
    Incident,
    ParserSpec,
    RawLogEnvelope,
)
from robolog_sentinel_schemas.models import HardwareType, NotificationRecord, PayloadContentType


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IngestionStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"


class IngestionAccepted(ApiModel):
    job_id: str
    raw_log_id: str | None = None
    status: IngestionStatus
    duplicate: bool
    status_url: str


class IngestionView(ApiModel):
    job_id: str
    raw_log_id: str | None = None
    status: IngestionStatus
    attempts: int = Field(ge=0)
    error: ErrorDetail | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    next_retry_at: datetime | None = None


class IngestionPage(ApiModel):
    items: list[IngestionView]
    limit: int
    offset: int


class RawLogView(ApiModel):
    ingestion_job_id: str
    envelope: RawLogEnvelope
    stored_at: datetime


class RawLogPage(ApiModel):
    items: list[RawLogView]
    limit: int
    offset: int


class CanonicalLogView(ApiModel):
    canonical: CanonicalLog
    stored_at: datetime


class CanonicalLogPage(ApiModel):
    items: list[CanonicalLogView]
    limit: int
    offset: int


class IncidentView(ApiModel):
    incident: Incident
    created_at: datetime
    updated_at: datetime


class IncidentPage(ApiModel):
    items: list[IncidentView]
    limit: int
    offset: int


class IncidentEvidenceView(ApiModel):
    incident: Incident
    candidate_events: list[CandidateEvent]
    canonical_logs: list[CanonicalLog]


class IncidentFeedbackRequest(ApiModel):
    verdict: Literal["confirmed", "false_positive", "root_cause_corrected"]
    actor_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    corrected_root_cause: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$"
    )
    note: str | None = Field(default=None, max_length=2_000)

    @model_validator(mode="after")
    def corrected_verdict_has_root_cause(self) -> IncidentFeedbackRequest:
        if (self.verdict == "root_cause_corrected") != (self.corrected_root_cause is not None):
            raise ValueError(
                "corrected_root_cause is required only when verdict is root_cause_corrected"
            )
        return self


class NotificationDelivery(ApiModel):
    incident_id: str
    tenant_id: str
    robot_id: str
    title: str
    severity: str
    notification: NotificationRecord


class NotificationPage(ApiModel):
    items: list[NotificationDelivery]


class NotificationAcknowledgeRequest(ApiModel):
    status: Literal["sent", "failed"]
    error: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def failed_delivery_has_error(self) -> NotificationAcknowledgeRequest:
        if self.status == "failed" and not self.error:
            raise ValueError("failed notification acknowledgement requires error")
        if self.status == "sent" and self.error is not None:
            raise ValueError("sent notification acknowledgement cannot include error")
        return self


class OperatorView(ApiModel):
    tenant_id: str
    parser_id: str
    version: str
    content_hash: str
    status: str
    spec: ParserSpec
    test_report: dict[str, Any]
    created_at: datetime
    activated_at: datetime | None = None


class OperatorList(ApiModel):
    items: list[OperatorView]


class VendorDocumentUpload(ApiModel):
    tenant_id: str = Field(
        default="tenant_demo", min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$"
    )
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=200_000)
    vendor: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    hardware_type: HardwareType
    model: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    firmware: str = Field(pattern=r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
    content_type: PayloadContentType
    sample_payloads: list[str | dict[str, Any]] = Field(default_factory=list, max_length=20)
    source_metadata: DocumentSource | None = None


class VendorDocumentView(ApiModel):
    document_id: str
    tenant_id: str
    filename: str
    content_hash: str
    vendor: str
    hardware_type: HardwareType
    model: str
    firmware: str
    content_type: PayloadContentType
    source_metadata: DocumentSource | None = None
    created_at: datetime


class GenerateOperatorRequest(ApiModel):
    document_id: str = Field(min_length=1, max_length=128)


class AgentApprovalRequest(ReviewDecision):
    pass


AgentAReportView = AgentAReport


class ActivationRequest(ApiModel):
    version: str = Field(pattern=r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


class ReplayComparisonRequest(ApiModel):
    baseline_version: str
    envelopes: list[RawLogEnvelope] = Field(min_length=1, max_length=10_000)


class ReplayComparisonView(ApiModel):
    parser_id: str
    baseline_version: str
    candidate_version: str
    total: int
    baseline_successes: int
    candidate_successes: int
    changed_outputs: int
    changed_log_ids: list[str]


class ErrorResponse(ApiModel):
    error: ErrorDetail


class HealthResponse(ApiModel):
    status: str
    database: str
    worker: str
    diagnosis_worker: str = "external"


class LatencySummary(ApiModel):
    p50_ms: float = Field(ge=0)
    p95_ms: float = Field(ge=0)
    p99_ms: float = Field(ge=0)


class ModelUsageSummary(ApiModel):
    calls: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0)
    pricing_configured: bool


class ConsumerStatus(ApiModel):
    state: Literal["running", "stale", "missing", "disabled"]
    last_seen_at: datetime | None = None
    active_workers: int = Field(default=0, ge=0)


class QueueSummary(ApiModel):
    counts: dict[str, int] = Field(default_factory=dict)
    oldest_pending_age_seconds: float = Field(default=0, ge=0)


class PipelineHealth(ApiModel):
    status: Literal["ready", "degraded", "unavailable"]
    database: str
    queue_backend: Literal["postgres", "celery"]
    rag_enabled: bool
    model_configured: bool
    consumers: dict[str, ConsumerStatus] = Field(default_factory=dict)
    queues: dict[str, QueueSummary] = Field(default_factory=dict)


class DashboardMetrics(ApiModel):
    consumers: dict[str, ConsumerStatus] = Field(default_factory=dict)
    model_configured: bool = False
    rag_enabled: bool = False
    queue_backend: Literal["postgres", "celery"] = "postgres"
    knowledge_index_jobs: dict[str, int] = Field(default_factory=dict)
    knowledge_index_oldest_pending_age_seconds: float = Field(default=0, ge=0)
    accepted_logs: int = Field(ge=0)
    pending_jobs: int = Field(ge=0)
    processing_jobs: int = Field(ge=0)
    succeeded_jobs: int = Field(ge=0)
    failed_jobs: int = Field(ge=0)
    dead_letter_jobs: int = Field(ge=0)
    retrying_jobs: int = Field(ge=0)
    oldest_pending_age_seconds: float = Field(ge=0)
    worker_last_seen_at: datetime | None = None
    diagnosis_jobs: dict[str, int] = Field(default_factory=dict)
    diagnosis_oldest_pending_age_seconds: float = Field(default=0, ge=0)
    canonical_logs: int = Field(ge=0)
    candidate_events: int = Field(ge=0)
    incidents: int = Field(ge=0)
    parse_success_rate: float = Field(ge=0, le=1)
    throughput_logs_per_second: float = Field(ge=0)
    latency: LatencySummary
    model_usage: ModelUsageSummary


JsonObject = dict[str, Any]


class DiagnosisView(ApiModel):
    job_id: str
    incident_id: str
    evidence_version: int
    evidence_hash: str
    status: Literal["pending", "running", "succeeded", "fallback", "failed"]
    queue_dispatched_at: datetime | None = None
    queue_error: str | None = None
    attempts: int
    error: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class KnowledgeReviewRequest(ApiModel):
    approved: bool
    actor_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")


class DocumentFilePayload(ApiModel):
    filename: str = Field(min_length=1, max_length=255)
    file_base64: str = Field(min_length=1, max_length=14_000_000)
    media_type: Literal["application/pdf", "text/plain", "text/markdown"] = "application/pdf"
    use_ocr: bool = True
    ocr_language: Literal["eng", "chi_sim+eng"] = "chi_sim+eng"


class VendorDocumentFileUpload(VendorDocumentUpload, DocumentFilePayload):
    content: str = Field(default="", max_length=200_000)


class KnowledgeDocumentFileUpload(KnowledgeDocument, DocumentFilePayload):
    content: str = Field(default="", max_length=200_000)
