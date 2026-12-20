"""Standalone task-table worker process."""

from __future__ import annotations

import asyncio
import logging

from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import Database
from robolog_sentinel_control_api.repository import LogRepository
from robolog_sentinel_observability import configure_telemetry

from .worker import LogWorker


async def _run() -> None:
    settings = Settings.from_env()
    configure_telemetry(
        service_name="robolog-worker",
        endpoint=settings.otel_exporter_otlp_endpoint,
        environment=settings.deployment_environment,
    )
    database = Database(settings.database_url)
    if settings.initialize_database:
        await database.initialize()
    repository = LogRepository(database.sessions)
    await repository.bootstrap_builtin_operators()
    worker = LogWorker(
        repository,
        poll_seconds=settings.worker_poll_seconds,
        batch_size=settings.worker_batch_size,
        lease_seconds=settings.worker_lease_seconds,
        max_attempts=settings.worker_max_attempts,
        retry_base_seconds=settings.worker_retry_base_seconds,
        heartbeat_seconds=settings.worker_heartbeat_seconds,
    )
    try:
        await worker.run_forever()
    finally:
        await database.dispose()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(_run())


if __name__ == "__main__":
    main()
