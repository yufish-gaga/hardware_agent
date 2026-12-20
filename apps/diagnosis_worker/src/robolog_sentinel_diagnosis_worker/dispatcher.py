"""Durable broker dispatch from PostgreSQL; crashes and broker outages can be replayed."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

from sqlalchemy import or_, select

from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import Database, KnowledgeIndexJob, utc_now
from robolog_sentinel_control_api.repository import LogRepository
from robolog_sentinel_observability import configure_telemetry, diagnosis_queue_depth


class Publisher(Protocol):
    def publish(self, job_id: str) -> None: ...
    def publish_index(self) -> None: ...


class DiagnosisDispatcher:
    def __init__(
        self,
        repository: LogRepository,
        publisher: Publisher,
        *,
        max_attempts: int = 3,
        index_enabled: bool = False,
    ) -> None:
        self.repository = repository
        self.publisher = publisher
        self.max_attempts = max_attempts
        self.index_enabled = index_enabled
        self._last_index = 0.0
        self._last_metrics = 0.0
        self.worker_id = "dispatcher-" + str(uuid.uuid4())
        self._started_at = utc_now()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="broker-publisher")

    async def drain_once(self) -> int:
        if time.monotonic() - self._last_metrics >= 5:
            await self.repository.heartbeat(self.worker_id, started_at=self._started_at)
            counts = await self.repository.diagnosis_queue_summary()
            for status in ("pending", "running", "succeeded", "fallback", "failed"):
                diagnosis_queue_depth.set(counts.get(status, 0), {"status": status})
            self._last_metrics = time.monotonic()
        jobs = await self.repository.claim_diagnosis_dispatches(max_attempts=self.max_attempts)
        for job in jobs:
            try:
                await asyncio.get_running_loop().run_in_executor(
                    self._executor, self.publisher.publish, job.job_id
                )
            except Exception as exc:
                logging.exception("broker publish failed; durable delivery remains retryable")
                await self.repository.record_diagnosis_delivery(
                    job.job_id, error=type(exc).__name__, reservation=job.queue_retry_at
                )
            else:
                await self.repository.record_diagnosis_delivery(
                    job.job_id, reservation=job.queue_retry_at
                )
        if self.index_enabled and time.monotonic() - self._last_index >= 30:
            async with self.repository._sessions() as session:
                pending = await session.scalar(
                    select(KnowledgeIndexJob.job_id)
                    .where(
                        or_(
                            KnowledgeIndexJob.status == "pending",
                            (KnowledgeIndexJob.status == "running")
                            & (KnowledgeIndexJob.lease_expires_at <= utc_now()),
                        )
                    )
                    .limit(1)
                )
            if pending:
                await asyncio.get_running_loop().run_in_executor(
                    self._executor, self.publisher.publish_index
                )
            self._last_index = time.monotonic()
        return len(jobs)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


async def run() -> None:
    settings = Settings.from_env()
    if (
        settings.queue_backend != "celery"
        or not settings.celery_broker_url
        or not settings.celery_broker_url.startswith(("amqp://", "amqps://"))
    ):
        raise ValueError("dispatcher requires the celery backend")
    from .queue import CeleryPublisher

    configure_telemetry(
        service_name="robolog-dispatcher",
        endpoint=settings.otel_exporter_otlp_endpoint,
        environment=settings.deployment_environment,
    )
    database = Database(settings.database_url)
    dispatcher: DiagnosisDispatcher | None = None
    try:
        if settings.initialize_database:
            await database.initialize()
        dispatcher = DiagnosisDispatcher(
            LogRepository(database.sessions),
            CeleryPublisher(),
            max_attempts=settings.worker_max_attempts,
            index_enabled=settings.rag_enabled,
        )
        while True:
            try:
                await dispatcher.drain_once()
            except Exception:
                logging.exception("dispatcher cycle failed")
            await asyncio.sleep(1)
    finally:
        if dispatcher is not None:
            dispatcher.close()
        await database.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
