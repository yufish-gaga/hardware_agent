"""Separate Python process for model diagnosis and incremental knowledge indexing."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from robolog_sentinel_agent_b import AgentBService, OpenAICompatibleIncidentGenerator
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import Database
from robolog_sentinel_control_api.repository import LogRepository
from robolog_sentinel_knowledge.embedding import BGEEmbedding
from robolog_sentinel_knowledge.indexing import KnowledgeIndexer
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_knowledge.reranking import BGEReranker
from robolog_sentinel_knowledge.retrieval import KnowledgeRetriever
from robolog_sentinel_model_gateway import ModelGateway
from robolog_sentinel_observability import configure_telemetry

from .worker import DiagnosisWorker


async def _run() -> None:
    settings = Settings.from_env()
    if settings.queue_backend == "celery":
        raise ValueError("Use the Celery worker entry point with the celery backend")
    configure_telemetry(
        service_name="robolog-diagnosis-worker",
        endpoint=settings.otel_exporter_otlp_endpoint,
        environment=settings.deployment_environment,
    )
    async with diagnosis_runtime(settings) as (worker, embedding):
        knowledge = KnowledgeRepository(worker.repository._sessions)

        async def index_loop() -> None:
            assert embedding is not None
            indexer = KnowledgeIndexer(knowledge, embedding)
            while True:
                try:
                    await indexer.drain_once(worker_id=worker.worker_id + "-index")
                except Exception:
                    logging.exception("incremental index failed")
                await asyncio.sleep(1)

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(worker.run_forever())
            if embedding is not None:
                tasks.create_task(index_loop())


@asynccontextmanager
async def diagnosis_runtime(
    settings: Settings,
) -> AsyncIterator[tuple[DiagnosisWorker, BGEEmbedding | None]]:
    database = Database(settings.database_url)
    gateway = None
    embedding = None
    reranker = None
    try:
        if settings.initialize_database:
            await database.initialize()
        repository = LogRepository(database.sessions)
        agent = AgentBService()
        if settings.model_base_url and settings.model_api_key and settings.model_name:
            gateway = ModelGateway(
                base_url=settings.model_base_url,
                api_key=settings.model_api_key,
                model=settings.model_name,
                timeout_seconds=settings.model_timeout_seconds,
                max_attempts=settings.model_max_attempts,
                max_concurrency=settings.model_max_concurrency,
                retry_base_seconds=settings.model_retry_base_seconds,
                circuit_failure_threshold=settings.model_circuit_failure_threshold,
                circuit_cooldown_seconds=settings.model_circuit_cooldown_seconds,
            )
            agent = AgentBService(
                OpenAICompatibleIncidentGenerator(
                    base_url=gateway.base_url,
                    api_key=gateway.api_key,
                    model=gateway.model,
                    gateway=gateway,
                    usage_recorder=repository.record_model_usage,
                    input_cost_per_million=settings.model_input_cost_per_million,
                    output_cost_per_million=settings.model_output_cost_per_million,
                ),
                model_name=gateway.model,
            )
        knowledge = KnowledgeRepository(database.sessions)
        if settings.rag_enabled:
            embedding = BGEEmbedding()
            if settings.reranker_enabled:
                reranker = BGEReranker()
        worker = DiagnosisWorker(
            repository,
            agent_b=agent,
            retriever=KnowledgeRetriever(
                knowledge, embedding, reranker=reranker, vector_search=settings.vector_search
            )
            if settings.rag_enabled
            else None,
            poll_seconds=settings.worker_poll_seconds,
            max_attempts=settings.worker_max_attempts,
            worker_id="celery-task-" + str(uuid.uuid4())
            if settings.queue_backend == "celery"
            else None,
        )
        yield worker, embedding
    finally:
        if gateway is not None:
            await gateway.close()
        if embedding is not None:
            embedding.close()
        if reranker is not None:
            reranker.close()
        await database.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_run())


if __name__ == "__main__":
    main()
