"""Versioned HTTP routes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Body, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse

from robolog_sentinel_agent_a import AgentAReport, AgentRunNotFoundError, VendorDocument
from robolog_sentinel_agent_a.service import AgentAService
from robolog_sentinel_knowledge.documents import (
    DocumentImporter,
    DocumentRuntimeUnavailable,
    ExtractedDocument,
    decode_file,
)
from robolog_sentinel_knowledge.models import KnowledgeDocument
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_observability import current_trace_fields, ingestion_jobs
from robolog_sentinel_operator_sdk import compare_parsers
from robolog_sentinel_schemas import (
    CandidateEvent,
    CanonicalLog,
    ErrorCode,
    ErrorDetail,
    Incident,
    ParserSpec,
    RawLogEnvelope,
)
from robolog_sentinel_schemas.models import HumanFeedback
from robolog_sentinel_web import DASHBOARD_HTML

from .config import Settings
from .contracts import (
    ActivationRequest,
    AgentApprovalRequest,
    CanonicalLogPage,
    CanonicalLogView,
    DashboardMetrics,
    DiagnosisView,
    DocumentFilePayload,
    ErrorResponse,
    GenerateOperatorRequest,
    HealthResponse,
    IncidentEvidenceView,
    IncidentFeedbackRequest,
    IncidentPage,
    IncidentView,
    IngestionAccepted,
    IngestionPage,
    IngestionView,
    KnowledgeDocumentFileUpload,
    KnowledgeReviewRequest,
    NotificationAcknowledgeRequest,
    NotificationDelivery,
    NotificationPage,
    OperatorList,
    OperatorView,
    PipelineHealth,
    RawLogPage,
    RawLogView,
    ReplayComparisonRequest,
    ReplayComparisonView,
    VendorDocumentFileUpload,
    VendorDocumentUpload,
    VendorDocumentView,
)
from .db import (
    CanonicalLogRecord,
    IncidentRecord,
    IngestionJob,
    OperatorVersion,
    RawLogRecord,
    VendorDocumentRecord,
)
from .repository import (
    IdempotencyConflictError,
    LogRepository,
    OperatorConflictError,
    OperatorNotFoundError,
    OperatorQualityGateError,
    canonical_request_hash,
)

logger = logging.getLogger(__name__)
router = APIRouter()
TenantIdQuery = Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")]


def _repository(request: Request) -> LogRepository:
    return cast(LogRepository, request.app.state.repository)


def _agent_a(request: Request) -> AgentAService | None:
    return cast(AgentAService | None, request.app.state.agent_a)


def _error(code: ErrorCode, message: str, http_status: int) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(status_code=http_status, content=body.model_dump(mode="json"))


def _job_view(job: IngestionJob) -> IngestionView:
    error = ErrorDetail.model_validate(job.error_payload) if job.error_payload else None
    return IngestionView(
        job_id=job.job_id,
        raw_log_id=job.raw_log_id,
        status=job.status,
        attempts=job.attempts,
        error=error,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        next_retry_at=job.next_retry_at,
    )


def _raw_view(record: RawLogRecord) -> RawLogView:
    return RawLogView(
        ingestion_job_id=record.ingestion_job_id,
        envelope=RawLogEnvelope.model_validate(record.envelope),
        stored_at=record.created_at,
    )


def _canonical_view(record: CanonicalLogRecord) -> CanonicalLogView:
    return CanonicalLogView(
        canonical=CanonicalLog.model_validate(record.canonical), stored_at=record.created_at
    )


def _incident_view(record: IncidentRecord) -> IncidentView:
    return IncidentView(
        incident=Incident.model_validate(record.incident),
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _operator_view(operator: OperatorVersion) -> OperatorView:
    return OperatorView(
        tenant_id=operator.tenant_id,
        parser_id=operator.parser_id,
        version=operator.version,
        content_hash=operator.content_hash,
        status=operator.status,
        spec=ParserSpec.model_validate(operator.spec),
        test_report=operator.test_report,
        created_at=operator.created_at,
        activated_at=operator.activated_at,
    )


def _vendor_document_view(document: VendorDocumentRecord) -> VendorDocumentView:
    return VendorDocumentView(
        document_id=document.document_id,
        tenant_id=document.tenant_id,
        filename=document.filename,
        content_hash=document.content_hash,
        vendor=document.vendor,
        hardware_type=document.hardware_type,
        model=document.model,
        firmware=document.firmware,
        content_type=document.content_type,
        created_at=document.created_at,
        source_metadata=document.source_metadata or None,
    )


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard() -> HTMLResponse:
    return HTMLResponse(DASHBOARD_HTML)


@router.get("/health/live", response_model=HealthResponse)
async def liveness(request: Request) -> HealthResponse:
    worker = getattr(request.app.state, "worker", None)
    return HealthResponse(
        status="ok",
        database="unchecked",
        worker="running" if worker is not None and worker.running else "external",
    )


@router.get("/health/ready", response_model=HealthResponse)
async def readiness(request: Request) -> HealthResponse | JSONResponse:
    ready = await _repository(request).database_ready()
    embedded = getattr(request.app.state, "worker", None)
    worker_available = getattr(_repository(request), "worker_available", None)
    consumer_status = getattr(_repository(request), "consumer_status", None)
    external_running = None
    consumers: dict[str, Any] = {}
    if ready:
        try:
            external_running = await worker_available() if worker_available is not None else None
            consumers = await consumer_status() if consumer_status is not None else {}
        except Exception:
            logger.exception("readiness heartbeat query failed")
            ready = False
    body = HealthResponse(
        status="ok" if ready else "unavailable",
        database="ready" if ready else "unavailable",
        diagnosis_worker=consumers.get("diagnosis", {}).get("state", "external"),
        worker=(
            "running"
            if embedded is not None and embedded.running
            else "running"
            if external_running
            else "stale"
            if external_running is False
            else "external"
        ),
    )
    if not ready:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=body.model_dump()
        )
    return body


def _consumer_modes(settings: Settings, consumers: dict[str, Any]) -> dict[str, Any]:
    result = {
        role: dict(consumers.get(role, {"state": "missing", "active_workers": 0}))
        for role in ("log", "diagnosis", "dispatcher", "index")
    }
    if settings.queue_backend == "postgres":
        result["dispatcher"]["state"] = "disabled"
    if not settings.rag_enabled:
        result["index"]["state"] = "disabled"
    elif settings.queue_backend == "celery":
        result["index"] = dict(result["diagnosis"])
    return result


@router.get("/health/pipeline", response_model=PipelineHealth)
async def pipeline_health(request: Request) -> PipelineHealth | JSONResponse:
    settings: Settings = request.app.state.settings
    repository = _repository(request)
    ready = await repository.database_ready()
    snapshot: dict[str, Any] = {}
    if ready:
        try:
            snapshot = await repository.operational_status()
        except Exception:
            logging.exception("pipeline health query failed")
            ready = False
    consumers = _consumer_modes(settings, snapshot.get("consumers", {}))
    required = [value for value in consumers.values() if value["state"] != "disabled"]
    body = PipelineHealth(
        status="unavailable"
        if not ready
        else "ready"
        if all(value["state"] == "running" for value in required)
        else "degraded",
        database="ready" if ready else "unavailable",
        queue_backend=settings.queue_backend,
        rag_enabled=settings.rag_enabled,
        model_configured=bool(
            settings.model_base_url and settings.model_api_key and settings.model_name
        ),
        consumers=consumers,
        queues=snapshot.get("queues", {}),
    )
    if body.status != "ready":
        return JSONResponse(status_code=503, content=body.model_dump(mode="json"))
    return body


@router.get("/v1/metrics/summary", response_model=DashboardMetrics)
async def metrics_summary(request: Request) -> DashboardMetrics:
    settings: Settings = request.app.state.settings
    metrics = await _repository(request).metrics_summary()
    metrics.update(
        consumers=_consumer_modes(settings, metrics.get("consumers", {})),
        model_configured=bool(
            settings.model_base_url and settings.model_api_key and settings.model_name
        ),
        rag_enabled=settings.rag_enabled,
        queue_backend=settings.queue_backend,
    )
    return DashboardMetrics.model_validate(metrics)


@router.post(
    "/v1/logs",
    response_model=IngestionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
async def ingest_log(
    request: Request,
    response: Response,
    payload: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ] = None,
) -> IngestionAccepted | JSONResponse:
    request_hash = canonical_request_hash(payload)
    raw_log_id_value = payload.get("raw_log_id")
    raw_log_id = raw_log_id_value if isinstance(raw_log_id_value, str) else None
    effective_key = idempotency_key or (
        f"raw-log:{raw_log_id}" if raw_log_id is not None else f"content:{request_hash}"
    )
    stored_payload = dict(payload)
    for field, value in current_trace_fields().items():
        if not stored_payload.get(field):
            stored_payload[field] = value
    try:
        result = await _repository(request).create_ingestion(
            payload=stored_payload,
            idempotency_key=effective_key,
            request_hash=request_hash,
            raw_log_id=raw_log_id,
        )
    except IdempotencyConflictError as exc:
        ingestion_jobs.add(1, {"result": "conflict"})
        return _error(ErrorCode.DUPLICATE_LOG, str(exc), status.HTTP_409_CONFLICT)

    ingestion_jobs.add(1, {"result": "accepted" if result.created else "duplicate"})
    worker = getattr(request.app.state, "worker", None)
    if result.created and worker is not None:
        worker.notify()
    status_url = f"/v1/ingestions/{result.job.job_id}"
    response.headers["Location"] = status_url
    response.headers["Retry-After"] = "1"
    return IngestionAccepted(
        job_id=result.job.job_id,
        raw_log_id=result.job.raw_log_id,
        status=result.job.status,
        duplicate=not result.created,
        status_url=status_url,
    )


@router.get(
    "/v1/ingestions/{job_id}",
    response_model=IngestionView,
    responses={404: {"model": ErrorResponse}},
)
async def get_ingestion(request: Request, job_id: str) -> IngestionView | JSONResponse:
    job = await _repository(request).get_ingestion(job_id)
    if job is None:
        return _error(
            ErrorCode.INVALID_ENVELOPE, "ingestion job not found", status.HTTP_404_NOT_FOUND
        )
    return _job_view(job)


@router.get("/v1/ingestions", response_model=IngestionPage)
async def list_ingestions(
    request: Request,
    job_status: Annotated[
        Literal["pending", "processing", "succeeded", "failed", "dead_letter"] | None,
        Query(alias="status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IngestionPage:
    jobs = await _repository(request).list_ingestions(
        job_status=job_status, limit=limit, offset=offset
    )
    return IngestionPage(items=[_job_view(job) for job in jobs], limit=limit, offset=offset)


@router.post(
    "/v1/ingestions/{job_id}/retry",
    response_model=IngestionView,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
async def retry_ingestion(request: Request, job_id: str) -> IngestionView | JSONResponse:
    repository = _repository(request)
    current = await repository.get_ingestion(job_id)
    if current is None:
        return _error(
            ErrorCode.INVALID_ENVELOPE, "ingestion job not found", status.HTTP_404_NOT_FOUND
        )
    job = await repository.retry_ingestion(job_id)
    if job is None:
        return _error(
            ErrorCode.INVALID_ENVELOPE,
            "only failed or dead-letter jobs can be retried",
            status.HTTP_409_CONFLICT,
        )
    worker = getattr(request.app.state, "worker", None)
    if worker is not None:
        worker.notify()
    return _job_view(job)


@router.get(
    "/v1/logs/{raw_log_id}",
    response_model=RawLogView,
    responses={404: {"model": ErrorResponse}},
)
async def get_raw_log(request: Request, raw_log_id: str) -> RawLogView | JSONResponse:
    record = await _repository(request).get_raw_log(raw_log_id)
    if record is None:
        return _error(ErrorCode.INVALID_ENVELOPE, "raw log not found", status.HTTP_404_NOT_FOUND)
    return _raw_view(record)


@router.get("/v1/logs", response_model=RawLogPage)
async def list_raw_logs(
    request: Request,
    tenant_id: Annotated[str | None, Query(max_length=128)] = None,
    robot_id: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RawLogPage:
    records = await _repository(request).list_raw_logs(
        tenant_id=tenant_id, robot_id=robot_id, limit=limit, offset=offset
    )
    return RawLogPage(items=[_raw_view(record) for record in records], limit=limit, offset=offset)


@router.get("/v1/canonical-logs/{log_id}", response_model=CanonicalLogView)
async def get_canonical_log(request: Request, log_id: str) -> CanonicalLogView | JSONResponse:
    record = await _repository(request).get_canonical_log(log_id)
    if record is None:
        return _error(ErrorCode.PARSE_FAILED, "canonical log not found", status.HTTP_404_NOT_FOUND)
    return _canonical_view(record)


@router.get("/v1/canonical-logs", response_model=CanonicalLogPage)
async def list_canonical_logs(
    request: Request,
    tenant_id: Annotated[str | None, Query(max_length=128)] = None,
    robot_id: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CanonicalLogPage:
    records = await _repository(request).list_canonical_logs(
        tenant_id=tenant_id, robot_id=robot_id, limit=limit, offset=offset
    )
    return CanonicalLogPage(
        items=[_canonical_view(record) for record in records], limit=limit, offset=offset
    )


@router.get("/v1/incidents", response_model=IncidentPage)
async def list_incidents(
    request: Request,
    tenant_id: Annotated[str | None, Query(max_length=128)] = None,
    robot_id: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentPage:
    records = await _repository(request).list_incidents(
        tenant_id=tenant_id, robot_id=robot_id, limit=limit, offset=offset
    )
    return IncidentPage(
        items=[_incident_view(record) for record in records], limit=limit, offset=offset
    )


@router.get(
    "/v1/incidents/{incident_id}",
    response_model=IncidentView,
    responses={404: {"model": ErrorResponse}},
)
async def get_incident(request: Request, incident_id: str) -> IncidentView | JSONResponse:
    record = await _repository(request).get_incident(incident_id)
    if record is None:
        return _error(ErrorCode.INVALID_ENVELOPE, "incident not found", status.HTTP_404_NOT_FOUND)
    return _incident_view(record)


@router.get(
    "/v1/incidents/{incident_id}/evidence",
    response_model=IncidentEvidenceView,
    responses={404: {"model": ErrorResponse}},
)
async def get_incident_evidence(
    request: Request, incident_id: str
) -> IncidentEvidenceView | JSONResponse:
    result = await _repository(request).incident_evidence(incident_id)
    if result is None:
        return _error(ErrorCode.INVALID_ENVELOPE, "incident not found", status.HTTP_404_NOT_FOUND)
    record, candidates, logs = result
    return IncidentEvidenceView(
        incident=Incident.model_validate(record.incident),
        candidate_events=[CandidateEvent.model_validate(item.candidate) for item in candidates],
        canonical_logs=[CanonicalLog.model_validate(item.canonical) for item in logs],
    )


@router.post(
    "/v1/incidents/{incident_id}/feedback",
    response_model=IncidentView,
    responses={404: {"model": ErrorResponse}},
)
async def submit_incident_feedback(
    request: Request,
    incident_id: str,
    feedback: IncidentFeedbackRequest,
) -> IncidentView | JSONResponse:
    record = await _repository(request).add_incident_feedback(
        incident_id,
        HumanFeedback(
            verdict=feedback.verdict,
            actor_id=feedback.actor_id,
            submitted_at=datetime.now(UTC),
            corrected_root_cause=feedback.corrected_root_cause,
            note=feedback.note,
        ),
    )
    if record is None:
        return _error(ErrorCode.INVALID_ENVELOPE, "incident not found", status.HTTP_404_NOT_FOUND)
    return _incident_view(record)


@router.get("/v1/notifications", response_model=NotificationPage)
async def list_notifications(
    request: Request,
    tenant_id: Annotated[str | None, Query(max_length=128)] = None,
    notification_status: Annotated[
        Literal["pending", "sent", "failed", "suppressed"] | None,
        Query(alias="status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> NotificationPage:
    deliveries = await _repository(request).list_notifications(
        tenant_id=tenant_id,
        notification_status=notification_status,
        limit=limit,
    )
    return NotificationPage(
        items=[
            NotificationDelivery(
                incident_id=record.incident_id,
                tenant_id=record.tenant_id,
                robot_id=record.robot_id,
                title=incident.title,
                severity=incident.severity.value,
                notification=notification,
            )
            for record, notification in deliveries
            for incident in [Incident.model_validate(record.incident)]
        ]
    )


@router.post(
    "/v1/incidents/{incident_id}/notifications/{channel}",
    response_model=IncidentView,
    responses={404: {"model": ErrorResponse}},
)
async def acknowledge_notification(
    request: Request,
    incident_id: str,
    channel: str,
    acknowledgement: NotificationAcknowledgeRequest,
) -> IncidentView | JSONResponse:
    record = await _repository(request).acknowledge_notification(
        incident_id,
        channel,
        notification_status=acknowledgement.status,
        error=acknowledgement.error,
    )
    if record is None:
        return _error(
            ErrorCode.INVALID_ENVELOPE,
            "incident notification not found",
            status.HTTP_404_NOT_FOUND,
        )
    return _incident_view(record)


@router.post(
    "/v1/operators",
    response_model=OperatorView,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"model": ErrorResponse}},
)
async def register_operator(
    request: Request,
    response: Response,
    spec: ParserSpec,
    tenant_id: TenantIdQuery = "tenant_demo",
) -> OperatorView | JSONResponse:
    try:
        result = await _repository(request).register_operator(tenant_id=tenant_id, spec=spec)
    except OperatorConflictError as exc:
        return _error(ErrorCode.OPERATOR_INCOMPATIBLE, str(exc), status.HTTP_409_CONFLICT)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return _operator_view(result.operator)


@router.get("/v1/operators", response_model=OperatorList)
async def list_operators(
    request: Request,
    tenant_id: TenantIdQuery = "tenant_demo",
    parser_id: Annotated[str | None, Query(max_length=128)] = None,
) -> OperatorList:
    operators = await _repository(request).list_operators(tenant_id=tenant_id, parser_id=parser_id)
    return OperatorList(items=[_operator_view(operator) for operator in operators])


@router.post(
    "/v1/vendor-documents",
    response_model=VendorDocumentView,
    status_code=status.HTTP_201_CREATED,
)
async def upload_vendor_document(
    request: Request, upload: VendorDocumentUpload
) -> VendorDocumentView:
    document = await _repository(request).create_vendor_document(
        tenant_id=upload.tenant_id,
        filename=upload.filename,
        content=upload.content,
        vendor=upload.vendor,
        hardware_type=upload.hardware_type.value,
        model=upload.model,
        firmware=upload.firmware,
        content_type=upload.content_type.value,
        sample_payloads=upload.sample_payloads,
        source_metadata=upload.source_metadata.model_dump(mode="json")
        if upload.source_metadata
        else None,
    )
    return _vendor_document_view(document)


@router.post(
    "/v1/operators/generate",
    response_model=AgentAReport,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        404: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)
async def generate_operator(
    request: Request, generation: GenerateOperatorRequest
) -> AgentAReport | JSONResponse:
    agent = _agent_a(request)
    if agent is None:
        return _error(
            ErrorCode.AGENT_UNAVAILABLE,
            "Agent A requires ROBOLOG_MODEL_BASE_URL, ROBOLOG_MODEL_API_KEY and ROBOLOG_MODEL_NAME",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    record = await _repository(request).get_vendor_document(generation.document_id)
    if record is None:
        return _error(
            ErrorCode.DOCUMENT_NOT_FOUND,
            "vendor document not found",
            status.HTTP_404_NOT_FOUND,
        )
    document = VendorDocument(
        document_id=record.document_id,
        tenant_id=record.tenant_id,
        filename=record.filename,
        content=record.content,
        vendor=record.vendor,
        hardware_type=record.hardware_type,
        model=record.model,
        firmware=record.firmware,
        content_type=record.content_type,
        sample_payloads=record.sample_payloads,
        source_metadata=record.source_metadata or None,
    )
    if not document.sample_payloads:
        return _error(
            ErrorCode.OPERATOR_INCOMPATIBLE,
            "upload at least one independent device sample before generating a ParserSpec",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    try:
        return await agent.start(document)
    except Exception:
        logger.exception("Agent A generation failed")
        return _error(
            ErrorCode.AGENT_UNAVAILABLE,
            "Agent A generation failed; inspect server logs for the underlying model error",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )


@router.get(
    "/v1/operators/{run_id}/report",
    response_model=AgentAReport,
    responses={404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)
async def get_agent_a_report(request: Request, run_id: str) -> AgentAReport | JSONResponse:
    agent = _agent_a(request)
    if agent is None:
        return _error(
            ErrorCode.AGENT_UNAVAILABLE,
            "Agent A is not configured",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    try:
        return await agent.report(run_id)
    except AgentRunNotFoundError as exc:
        return _error(ErrorCode.AGENT_RUN_NOT_FOUND, str(exc), status.HTTP_404_NOT_FOUND)


@router.post(
    "/v1/operators/{run_id}/approve",
    response_model=AgentAReport,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
async def review_agent_a_run(
    request: Request, run_id: str, decision: AgentApprovalRequest
) -> AgentAReport | JSONResponse:
    agent = _agent_a(request)
    if agent is None:
        return _error(
            ErrorCode.AGENT_UNAVAILABLE,
            "Agent A is not configured",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    try:
        return await agent.resume(run_id, decision)
    except AgentRunNotFoundError as exc:
        return _error(ErrorCode.AGENT_RUN_NOT_FOUND, str(exc), status.HTTP_404_NOT_FOUND)
    except (OperatorConflictError, OperatorNotFoundError) as exc:
        return _error(ErrorCode.OPERATOR_INCOMPATIBLE, str(exc), status.HTTP_409_CONFLICT)


@router.get(
    "/v1/operators/{parser_id}/versions/{version}",
    response_model=OperatorView,
    responses={404: {"model": ErrorResponse}},
)
async def get_operator(
    request: Request,
    parser_id: str,
    version: str,
    tenant_id: TenantIdQuery = "tenant_demo",
) -> OperatorView | JSONResponse:
    operator = await _repository(request).get_operator(
        tenant_id=tenant_id, parser_id=parser_id, version=version
    )
    if operator is None:
        return _error(ErrorCode.OPERATOR_NOT_FOUND, "operator not found", status.HTTP_404_NOT_FOUND)
    return _operator_view(operator)


@router.post(
    "/v1/operators/{parser_id}/activate",
    response_model=OperatorView,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
async def activate_operator(
    request: Request,
    parser_id: str,
    activation: ActivationRequest,
    tenant_id: TenantIdQuery = "tenant_demo",
) -> OperatorView | JSONResponse:
    try:
        operator = await _repository(request).activate_operator(
            tenant_id=tenant_id, parser_id=parser_id, version=activation.version
        )
    except OperatorNotFoundError as exc:
        return _error(ErrorCode.OPERATOR_NOT_FOUND, str(exc), status.HTTP_404_NOT_FOUND)
    except OperatorQualityGateError as exc:
        return _error(ErrorCode.OPERATOR_INCOMPATIBLE, str(exc), status.HTTP_409_CONFLICT)
    except OperatorConflictError as exc:
        return _error(ErrorCode.OPERATOR_INCOMPATIBLE, str(exc), status.HTTP_409_CONFLICT)
    return _operator_view(operator)


@router.post(
    "/v1/operators/{parser_id}/rollback",
    response_model=OperatorView,
    responses={409: {"model": ErrorResponse}},
)
async def rollback_operator(
    request: Request,
    parser_id: str,
    tenant_id: TenantIdQuery = "tenant_demo",
) -> OperatorView | JSONResponse:
    try:
        operator = await _repository(request).rollback_operator(
            tenant_id=tenant_id, parser_id=parser_id
        )
    except OperatorNotFoundError as exc:
        return _error(ErrorCode.OPERATOR_NOT_FOUND, str(exc), status.HTTP_409_CONFLICT)
    return _operator_view(operator)


@router.post(
    "/v1/operators/{parser_id}/versions/{candidate_version}/compare",
    response_model=ReplayComparisonView,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
async def compare_operator_versions(
    request: Request,
    parser_id: str,
    candidate_version: str,
    replay: ReplayComparisonRequest,
    tenant_id: TenantIdQuery = "tenant_demo",
) -> ReplayComparisonView | JSONResponse:
    repository = _repository(request)
    baseline = await repository.get_operator(
        tenant_id=tenant_id, parser_id=parser_id, version=replay.baseline_version
    )
    candidate = await repository.get_operator(
        tenant_id=tenant_id, parser_id=parser_id, version=candidate_version
    )
    if baseline is None or candidate is None:
        return _error(
            ErrorCode.OPERATOR_NOT_FOUND,
            "operator version not found",
            status.HTTP_404_NOT_FOUND,
        )
    try:
        comparison = compare_parsers(
            ParserSpec.model_validate(baseline.spec),
            ParserSpec.model_validate(candidate.spec),
            replay.envelopes,
        )
    except ValueError as exc:
        return _error(ErrorCode.OPERATOR_INCOMPATIBLE, str(exc), status.HTTP_409_CONFLICT)
    return ReplayComparisonView(
        parser_id=parser_id,
        baseline_version=replay.baseline_version,
        candidate_version=candidate_version,
        **comparison.__dict__,
    )


@router.get("/v1/incidents/{incident_id}/diagnoses", response_model=list[DiagnosisView])
async def list_diagnoses(request: Request, incident_id: str) -> list[DiagnosisView]:
    records = await _repository(request).list_diagnoses(incident_id)
    return [
        DiagnosisView.model_validate(
            {name: getattr(record, name) for name in DiagnosisView.model_fields}
        )
        for record in records
    ]


def _knowledge(request: Request) -> KnowledgeRepository:

    return KnowledgeRepository(_repository(request)._sessions)


@router.get("/v1/knowledge/documents")
async def knowledge_documents(
    request: Request, tenant_id: str = "tenant_demo"
) -> list[dict[str, Any]]:
    records = await _knowledge(request).list_documents(tenant_id)
    indexes = await _knowledge(request).index_statuses([row.document_id for row in records])
    return [
        {
            "document_id": row.document_id,
            "review_status": row.review_status,
            "active_index_version": row.active_index_version,
            "content_hash": row.content_hash,
            "document": row.document,
            "index_job": indexes.get(row.document_id),
        }
        for row in records
    ]


@router.post("/v1/knowledge/documents", status_code=201)
async def import_knowledge(request: Request, document: KnowledgeDocument) -> dict[str, Any]:
    try:
        record = await _knowledge(request).import_document(document)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"document_id": record.document_id, "review_status": record.review_status}


@router.get("/v1/knowledge/documents/{document_id}")
async def knowledge_document(request: Request, document_id: str) -> dict[str, Any]:
    record = await _knowledge(request).get_document(document_id)
    if record is None:
        raise HTTPException(status_code=404, detail="knowledge document not found")
    return {
        "document_id": record.document_id,
        "review_status": record.review_status,
        "document": record.document,
        "content_hash": record.content_hash,
        "active_index_version": record.active_index_version,
        "index_job": (await _knowledge(request).index_statuses([document_id])).get(document_id),
    }


@router.post("/v1/knowledge/documents/{document_id}/review")
async def review_knowledge(
    request: Request, document_id: str, review: KnowledgeReviewRequest
) -> dict[str, Any]:
    try:
        record = await _knowledge(request).review(
            document_id, approved=review.approved, actor_id=review.actor_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="knowledge document not found") from exc
    return {"document_id": record.document_id, "review_status": record.review_status}


async def _extract_file(request: Request, payload: DocumentFilePayload) -> ExtractedDocument:
    importer: DocumentImporter = request.app.state.document_importer
    try:
        return await importer.extract(
            decode_file(payload.file_base64),
            media_type=payload.media_type,
            use_ocr=payload.use_ocr,
            ocr_language=payload.ocr_language,
        )
    except DocumentRuntimeUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/v1/vendor-documents/file", response_model=VendorDocumentView, status_code=201)
async def upload_vendor_file(
    request: Request, upload: VendorDocumentFileUpload
) -> VendorDocumentView:
    extracted = await _extract_file(request, upload)
    values = upload.model_dump(exclude=set(DocumentFilePayload.model_fields))
    values.update(
        filename=upload.filename, content=extracted.content, source_metadata=extracted.source
    )
    return await upload_vendor_document(request, VendorDocumentUpload.model_validate(values))


@router.post("/v1/knowledge/documents/file", status_code=201)
async def upload_knowledge_file(
    request: Request, upload: KnowledgeDocumentFileUpload
) -> dict[str, Any]:
    extracted = await _extract_file(request, upload)
    values = upload.model_dump(exclude=set(DocumentFilePayload.model_fields))
    values.update(content=extracted.content, source_metadata=extracted.source)
    return await import_knowledge(request, KnowledgeDocument.model_validate(values))


@router.post("/v1/diagnoses/{job_id}/retry", response_model=DiagnosisView, status_code=202)
async def retry_diagnosis(request: Request, job_id: str) -> DiagnosisView:
    try:
        record = await _repository(request).retry_diagnosis(job_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="diagnosis not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DiagnosisView.model_validate(
        {name: getattr(record, name) for name in DiagnosisView.model_fields}
    )
