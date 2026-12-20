"""Small, vendor-neutral OpenTelemetry boundary for RoboLog Sentinel."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from opentelemetry import metrics, trace
from opentelemetry.context import attach, detach
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import DEPLOYMENT_ENVIRONMENT, SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, set_span_in_context

if TYPE_CHECKING:
    from fastapi import FastAPI

    from robolog_sentinel_schemas import RawLogEnvelope

_NAME = "robolog-sentinel"
tracer = trace.get_tracer(_NAME)
_meter = metrics.get_meter(_NAME)

ingestion_jobs = _meter.create_counter(
    "robolog.ingestion.jobs", unit="{job}", description="Ingestion jobs accepted by the API"
)
processing_duration = _meter.create_histogram(
    "robolog.processing.duration",
    unit="ms",
    description="End-to-end processing time for one queued log",
)
candidate_events = _meter.create_counter(
    "robolog.candidate.events", unit="{event}", description="Candidate events emitted"
)
incidents = _meter.create_counter(
    "robolog.incidents", unit="{incident}", description="Incidents emitted"
)
agent_runs = _meter.create_counter(
    "robolog.agent.runs", unit="{run}", description="Completed Agent graph runs"
)
model_calls = _meter.create_counter(
    "robolog.model.calls", unit="{call}", description="Model calls with recorded usage"
)
model_tokens = _meter.create_counter(
    "robolog.model.tokens", unit="{token}", description="Model tokens consumed"
)

model_call_identity: ContextVar[str | None] = ContextVar("model_call_identity", default=None)
diagnosis_runs = _meter.create_counter("robolog.diagnosis.runs", unit="{job}")
diagnosis_duration = _meter.create_histogram("robolog.diagnosis.duration", unit="ms")
knowledge_retrievals = _meter.create_counter("robolog.knowledge.retrievals", unit="{query}")
knowledge_duration = _meter.create_histogram("robolog.knowledge.duration", unit="ms")
diagnosis_queue_depth = _meter.create_gauge("robolog.diagnosis.queue.depth", unit="{job}")

_configured = False
_httpx_instrumented = False


def configure_telemetry(
    *, service_name: str, endpoint: str | None, environment: str = "development"
) -> bool:
    """Configure OTLP trace, metric and log export; blank endpoint means explicit no-op."""
    global _configured, _httpx_instrumented
    if not endpoint or _configured:
        return _configured

    from opentelemetry._logs import set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    base = endpoint.rstrip("/")
    resource = Resource.create({SERVICE_NAME: service_name, DEPLOYMENT_ENVIRONMENT: environment})

    trace_provider = TracerProvider(resource=resource)
    trace_provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces"))
    )
    trace.set_tracer_provider(trace_provider)

    metric_reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=f"{base}/v1/metrics"), export_interval_millis=10_000
    )
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[metric_reader]))

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{base}/v1/logs"))
    )
    set_logger_provider(logger_provider)
    logging.getLogger().addHandler(
        LoggingHandler(level=logging.INFO, logger_provider=logger_provider)
    )

    if not _httpx_instrumented:
        HTTPXClientInstrumentor().instrument()
        _httpx_instrumented = True
    _configured = True
    return True


def instrument_fastapi(app: FastAPI, *, enabled: bool) -> None:
    if not enabled:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app,
        excluded_urls="/health/live,/health/ready",
    )


def current_trace_fields() -> dict[str, str]:
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {"trace_id": f"{context.trace_id:032x}", "span_id": f"{context.span_id:016x}"}


@contextmanager
def processing_span(envelope: RawLogEnvelope, job_id: str) -> Iterator[trace.Span]:
    """Continue client/API context stored in the envelope across the task-table boundary."""
    token = None
    if envelope.trace_id and envelope.span_id:
        parent = SpanContext(
            trace_id=int(envelope.trace_id, 16),
            span_id=int(envelope.span_id, 16),
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
        token = attach(set_span_in_context(NonRecordingSpan(parent)))
    try:
        with tracer.start_as_current_span(
            "log_worker.process",
            attributes={
                "robolog.job.id": job_id,
                "robolog.correlation_id": envelope.correlation_id,
                "robolog.tenant_id": envelope.tenant_id,
                "robolog.robot_id": envelope.robot_id,
                "robolog.hardware_type": envelope.hardware_type.value,
            },
        ) as span:
            yield span
    finally:
        if token is not None:
            detach(token)
