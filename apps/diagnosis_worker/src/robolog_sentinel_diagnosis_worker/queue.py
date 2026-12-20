"""Optional Celery consumer: broker messages carry IDs; PostgreSQL owns all business state."""

from __future__ import annotations

import asyncio
import importlib
import logging
import uuid
from contextlib import AbstractAsyncContextManager
from typing import Any, ClassVar

from sqlalchemy import DateTime, bindparam, create_engine, text
from sqlalchemy.engine import Engine

from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import utc_now
from robolog_sentinel_diagnosis_worker.cli import diagnosis_runtime
from robolog_sentinel_diagnosis_worker.worker import DiagnosisWorker
from robolog_sentinel_knowledge.embedding import BGEEmbedding
from robolog_sentinel_knowledge.indexing import KnowledgeIndexer
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_observability import configure_telemetry

settings = Settings.from_env()
app: Any = importlib.import_module("celery").Celery(
    "robolog", broker=settings.celery_broker_url or "memory://"
)
app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    task_default_queue="robolog.diagnosis",
    task_default_delivery_mode="persistent",
    broker_transport_options={"confirm_publish": True},
    broker_connection_timeout=3,
    task_publish_retry=False,
    broker_connection_retry_on_startup=True,
)
kombu = importlib.import_module("kombu")
app.conf.task_acks_on_failure_or_timeout = False
app.conf.task_queues = (
    kombu.Queue(
        "robolog.diagnosis",
        exchange=kombu.Exchange("robolog.diagnosis", type="direct", durable=True),
        routing_key="diagnosis",
        durable=True,
        queue_arguments={
            "x-dead-letter-exchange": "robolog.dead",
            "x-dead-letter-routing-key": "diagnosis.dead",
        },
    ),
    kombu.Queue(
        "robolog.diagnosis.dead",
        exchange=kombu.Exchange("robolog.dead", type="direct", durable=True),
        routing_key="diagnosis.dead",
        durable=True,
    ),
)
app.conf.task_default_exchange = "robolog.diagnosis"
app.conf.task_default_routing_key = "diagnosis"

_runner: asyncio.Runner | None = None
_context: AbstractAsyncContextManager[tuple[DiagnosisWorker, BGEEmbedding | None]] | None = None
_worker: DiagnosisWorker | None = None
_embedding: BGEEmbedding | None = None


def _runtime() -> tuple[asyncio.Runner, DiagnosisWorker, BGEEmbedding | None]:
    global _runner, _context, _worker, _embedding
    if _runner is None:
        configure_telemetry(
            service_name="robolog-celery-diagnosis",
            endpoint=settings.otel_exporter_otlp_endpoint,
            environment=settings.deployment_environment,
        )
        _runner = asyncio.Runner()
        _context = diagnosis_runtime(settings)
        try:
            _worker, _embedding = _runner.run(_context.__aenter__())
        except BaseException:
            _runner.close()
            _runner = None
            raise
    assert _worker is not None
    return _runner, _worker, _embedding


def consume(job_id: str) -> int:
    # UUID validation happens before any database or model work.
    canonical = str(uuid.UUID(job_id))
    runner, worker, _ = _runtime()
    return runner.run(worker.drain_once(job_id=canonical))


def index_once() -> int:
    runner, worker, embedding = _runtime()
    if embedding is None:
        return 0
    indexer = KnowledgeIndexer(KnowledgeRepository(worker.repository._sessions), embedding)
    return runner.run(indexer.drain_once(worker_id=worker.worker_id + "-index"))


def close_runtime(**kwargs: Any) -> None:
    global _runner, _context, _worker, _embedding
    if _runner is not None:
        try:
            if _context is not None:
                _runner.run(_context.__aexit__(None, None, None))
        finally:
            _runner.close()
            _runner, _context, _worker, _embedding = None, None, None, None


consume_task: Any = app.task(name="robolog.diagnosis.consume")(consume)
index_task: Any = app.task(name="robolog.knowledge.index_once")(index_once)
importlib.import_module("celery.signals").worker_process_shutdown.connect(close_runtime, weak=False)

bootsteps: Any = importlib.import_module("celery.bootsteps")


class ConsumerHeartbeat(bootsteps.StartStopStep):  # type: ignore[misc]
    requires: ClassVar[set[str]] = {
        "celery.worker.components:Timer",
        "celery.worker.components:Pool",
    }

    def __init__(self, parent: Any, **kwargs: Any) -> None:
        super().__init__(parent, **kwargs)
        self.engine: Engine | None = None
        self.timer: Any = None
        self.worker_id = "celery-diagnosis-" + str(uuid.uuid4())
        self.started_at = utc_now()

    def start(self, worker: Any) -> None:
        url = settings.database_url.replace(
            "postgresql+asyncpg://", "postgresql+psycopg://"
        ).replace("sqlite+aiosqlite://", "sqlite://")
        self.engine = create_engine(
            url,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 3} if url.startswith("postgresql") else {"timeout": 3},
        )
        # The parent timer runs while prefork children are idle or busy with a model.
        self.timer = worker.timer.call_repeatedly(5, self.pulse)
        self.pulse()

    def pulse(self) -> None:
        if self.engine is None:
            return
        try:
            with self.engine.begin() as connection:
                if connection.dialect.name == "postgresql":
                    connection.execute(text("SET LOCAL statement_timeout = 3000"))
                connection.execute(
                    text(
                        "INSERT INTO worker_heartbeats (worker_id, started_at, last_seen_at) "
                        "VALUES (:worker_id, :started, :seen) "
                        "ON CONFLICT (worker_id) DO UPDATE SET last_seen_at=excluded.last_seen_at"
                    ).bindparams(
                        bindparam("started", type_=DateTime(timezone=True)),
                        bindparam("seen", type_=DateTime(timezone=True)),
                    ),
                    {"worker_id": self.worker_id, "started": self.started_at, "seen": utc_now()},
                )
        except Exception:
            logging.exception("Celery consumer heartbeat failed")

    def stop(self, worker: Any) -> None:
        if self.timer is not None:
            self.timer.cancel()
        if self.engine is not None:
            self.engine.dispose()
            self.engine = None


app.steps["worker"].add(ConsumerHeartbeat)


class CeleryPublisher:
    def publish(self, job_id: str) -> None:
        canonical = str(uuid.UUID(job_id))
        with app.connection_for_write() as connection:
            app.conf.task_queues[1].bind(connection).declare()
            consume_task.apply_async(args=[canonical], connection=connection)

    def publish_index(self) -> None:
        with app.connection_for_write() as connection:
            app.conf.task_queues[1].bind(connection).declare()
            index_task.apply_async(connection=connection)


def worker_main() -> None:
    if (
        settings.queue_backend != "celery"
        or not settings.celery_broker_url
        or not settings.celery_broker_url.startswith(("amqp://", "amqps://"))
    ):
        raise ValueError("Celery worker requires the celery backend and broker URL")
    app.worker_main(
        [
            "worker",
            "--loglevel=INFO",
            "--concurrency=1",
            "--prefetch-multiplier=1",
            "-Q",
            "robolog.diagnosis",
        ]
    )
