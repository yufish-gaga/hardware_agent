import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_observability import current_trace_fields, processing_span, tracer
from robolog_sentinel_schemas import RawLogEnvelope

ROOT = Path(__file__).resolve().parents[2]

_exporter = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(_exporter))
trace.set_tracer_provider(_provider)


def test_trace_fields_and_task_parent_are_propagated(
    raw_envelope_data: dict[str, object],
) -> None:
    _exporter.clear()
    with tracer.start_as_current_span("api.accept") as parent:
        fields = current_trace_fields()
        parent_context = parent.get_span_context()

    assert fields == {
        "trace_id": f"{parent_context.trace_id:032x}",
        "span_id": f"{parent_context.span_id:016x}",
    }
    envelope = RawLogEnvelope.model_validate({**raw_envelope_data, **fields})
    with processing_span(envelope, "job-week10"):
        pass

    spans = {item.name: item for item in _exporter.get_finished_spans()}
    worker = spans["log_worker.process"]
    assert worker.context.trace_id == parent_context.trace_id
    assert worker.parent is not None
    assert worker.parent.span_id == parent_context.span_id
    assert worker.attributes["robolog.correlation_id"] == envelope.correlation_id


def test_api_persists_active_trace_context(raw_envelope_data: dict[str, object]) -> None:
    class CaptureRepository:
        payload: dict[str, Any]

        async def create_ingestion(self, **values: Any) -> SimpleNamespace:
            self.payload = values["payload"]
            job = SimpleNamespace(
                job_id="job-week10",
                raw_log_id=self.payload["raw_log_id"],
                status="pending",
            )
            return SimpleNamespace(job=job, created=True)

    async def scenario() -> None:
        repository = CaptureRepository()
        app = create_app(
            Settings(initialize_database=False),
            repository_override=repository,  # type: ignore[arg-type]
        )
        payload = RawLogEnvelope.model_validate(raw_envelope_data).model_dump(mode="json")
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                with tracer.start_as_current_span("client.submit") as parent:
                    response = await client.post("/v1/logs", json=payload)
                    assert parent.get_span_context().is_valid
        assert response.status_code == 202
        assert len(repository.payload["trace_id"]) == 32
        assert len(repository.payload["span_id"]) == 16

        envelope = RawLogEnvelope.model_validate(repository.payload)
        with processing_span(envelope, "job-api-propagation"):
            pass
        worker = next(
            item
            for item in reversed(_exporter.get_finished_spans())
            if item.name == "log_worker.process"
        )
        assert worker.context.trace_id == int(repository.payload["trace_id"], 16)
        assert worker.parent is not None
        assert worker.parent.span_id == int(repository.payload["span_id"], 16)

    asyncio.run(scenario())


def test_collector_dashboard_and_slo_rules_are_versioned() -> None:
    collector = (ROOT / "infra/observability/otel-collector.yaml").read_text()
    for signal in ("traces:", "metrics:", "logs:"):
        assert signal in collector
    for backend in ("prometheus", "otlphttp/tempo", "otlphttp/loki"):
        assert backend in collector

    datasources = (
        ROOT / "infra/observability/grafana/provisioning/datasources/datasources.yaml"
    ).read_text()
    assert all(name in datasources for name in ("Prometheus", "Tempo", "Loki"))

    dashboard_path = ROOT / "infra/observability/grafana/dashboards/robolog-overview.json"
    dashboard = json.loads(dashboard_path.read_text())
    assert dashboard["uid"] == "robolog-otel-overview"
    assert {panel["type"] for panel in dashboard["panels"]} >= {
        "stat",
        "timeseries",
        "logs",
        "table",
    }

    alerts = (ROOT / "infra/observability/alerts.yaml").read_text()
    assert alerts.count("- alert:") == 3
    assert "robolog_processing_duration_milliseconds_bucket" in alerts

    prometheus_queries = " ".join(
        target.get("expr", "")
        for panel in dashboard["panels"]
        if panel["datasource"]["type"] == "prometheus"
        for target in panel["targets"]
    )
    assert all(
        high_cardinality_label not in prometheus_queries
        for high_cardinality_label in ("tenant_id", "robot_id", "correlation_id", "job_id")
    )
