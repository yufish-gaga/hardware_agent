"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from robolog_sentinel_agent_a.generator import OpenAICompatibleParserSpecGenerator
from robolog_sentinel_agent_a.service import AgentAService
from robolog_sentinel_agent_b import AgentBService, OpenAICompatibleIncidentGenerator
from robolog_sentinel_diagnosis_worker import DiagnosisWorker
from robolog_sentinel_knowledge.documents import DocumentImporter
from robolog_sentinel_log_worker.worker import LogWorker
from robolog_sentinel_model_gateway import ModelGateway
from robolog_sentinel_observability import configure_telemetry, instrument_fastapi
from robolog_sentinel_schemas import ErrorCode, ErrorDetail

from .config import Settings
from .contracts import ErrorResponse
from .db import Database
from .repository import LogRepository
from .routes import router


def create_app(
    settings: Settings | None = None,
    *,
    repository_override: LogRepository | None = None,
    agent_a_override: AgentAService | None = None,
    agent_b_override: AgentBService | None = None,
) -> FastAPI:
    resolved = settings or Settings.from_env()
    configure_telemetry(
        service_name="robolog-api",
        endpoint=resolved.otel_exporter_otlp_endpoint,
        environment=resolved.deployment_environment,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database: Database | None = None
        checkpointer_context: object | None = None
        model_gateway: ModelGateway | None = None
        if repository_override is None:
            database = Database(resolved.database_url)
            if resolved.initialize_database:
                await database.initialize()
            repository = LogRepository(database.sessions)
            await repository.bootstrap_builtin_operators()
            app.state.database = database
        else:
            repository = repository_override
        app.state.repository = repository
        if resolved.model_base_url and resolved.model_api_key and resolved.model_name:
            model_gateway = ModelGateway(
                base_url=resolved.model_base_url,
                api_key=resolved.model_api_key,
                model=resolved.model_name,
                timeout_seconds=resolved.model_timeout_seconds,
                max_attempts=resolved.model_max_attempts,
                max_concurrency=resolved.model_max_concurrency,
                retry_base_seconds=resolved.model_retry_base_seconds,
                circuit_failure_threshold=resolved.model_circuit_failure_threshold,
                circuit_cooldown_seconds=resolved.model_circuit_cooldown_seconds,
            )
        if agent_a_override is not None:
            app.state.agent_a = agent_a_override
        elif model_gateway is not None:
            generator = OpenAICompatibleParserSpecGenerator(
                base_url=model_gateway.base_url,
                api_key=model_gateway.api_key,
                model=model_gateway.model,
                usage_recorder=repository.record_model_usage,
                input_cost_per_million=resolved.model_input_cost_per_million,
                output_cost_per_million=resolved.model_output_cost_per_million,
                gateway=model_gateway,
            )
            checkpointer: BaseCheckpointSaver[Any]
            if resolved.database_url.startswith("postgresql"):
                checkpoint_url = resolved.database_url.replace(
                    "postgresql+asyncpg://", "postgresql://"
                )
                checkpoint_manager = AsyncPostgresSaver.from_conn_string(checkpoint_url)
                checkpointer_context = checkpoint_manager
                checkpointer = await checkpoint_manager.__aenter__()
                await checkpointer.setup()
            else:
                checkpointer = InMemorySaver()
            app.state.agent_a = AgentAService(
                generator=generator,
                repository=repository,
                checkpointer=checkpointer,
            )
        else:
            app.state.agent_a = None
        if agent_b_override is not None:
            agent_b = agent_b_override
        elif model_gateway is not None:
            agent_b = AgentBService(
                OpenAICompatibleIncidentGenerator(
                    base_url=model_gateway.base_url,
                    api_key=model_gateway.api_key,
                    model=model_gateway.model,
                    usage_recorder=repository.record_model_usage,
                    input_cost_per_million=resolved.model_input_cost_per_million,
                    output_cost_per_million=resolved.model_output_cost_per_million,
                    gateway=model_gateway,
                ),
                model_name=model_gateway.model,
            )
        else:
            agent_b = AgentBService()
        app.state.agent_b = agent_b
        diagnosis_worker: DiagnosisWorker | None = None
        worker: LogWorker | None = None
        if resolved.embedded_worker:
            worker = LogWorker(
                repository,
                poll_seconds=resolved.worker_poll_seconds,
                batch_size=resolved.worker_batch_size,
                lease_seconds=resolved.worker_lease_seconds,
                max_attempts=resolved.worker_max_attempts,
                retry_base_seconds=resolved.worker_retry_base_seconds,
                heartbeat_seconds=resolved.worker_heartbeat_seconds,
            )
            app.state.worker = worker
            await worker.start()
            if hasattr(repository, "_sessions") and resolved.queue_backend == "postgres":
                diagnosis_worker = DiagnosisWorker(repository, agent_b=agent_b)
                app.state.diagnosis_worker = diagnosis_worker
                await diagnosis_worker.start()
        try:
            yield
        finally:
            app.state.document_importer.close()
            if worker is not None:
                await worker.stop()
            if diagnosis_worker is not None:
                await diagnosis_worker.stop()
            if database is not None:
                await database.dispose()
            if checkpointer_context is not None:
                await checkpointer_context.__aexit__(None, None, None)  # type: ignore[attr-defined]
            if model_gateway is not None:
                await model_gateway.close()

    app = FastAPI(
        title="RoboLog Sentinel Control API",
        version="0.10.0",
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, error: RequestValidationError
    ) -> JSONResponse:
        detail = ErrorDetail(
            code=ErrorCode.INVALID_ENVELOPE,
            message="request does not match the API contract",
            context={
                "validation_errors": jsonable_encoder(
                    [
                        {key: value for key, value in item.items() if key != "input"}
                        for item in error.errors()
                    ],
                    custom_encoder={Exception: str},
                )
            },
        )
        body = ErrorResponse(error=detail)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=body.model_dump(mode="json"),
        )

    app.state.document_importer = DocumentImporter()
    app.state.settings = resolved
    app.include_router(router)
    instrument_fastapi(app, enabled=bool(resolved.otel_exporter_otlp_endpoint))
    return app


app = create_app()
