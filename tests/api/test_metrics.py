import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from robolog_sentinel_control_api.db import CanonicalLogRecord, Database, IngestionJob
from robolog_sentinel_control_api.repository import LogRepository


async def _tick() -> None:
    while True:
        await asyncio.sleep(0.001)


def test_parse_success_rate_excludes_partial_parses_and_pending_jobs(tmp_path: Path) -> None:
    async def scenario() -> None:
        ticker = asyncio.create_task(_tick())
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'metrics.db'}")
        await database.initialize()
        now = datetime.now(UTC)
        async with database.sessions() as session:
            session.add_all(
                [
                    IngestionJob(
                        job_id="job-success",
                        idempotency_key="success",
                        request_hash="a" * 64,
                        request_payload={},
                        status="succeeded",
                        created_at=now,
                        completed_at=now + timedelta(seconds=1),
                    ),
                    IngestionJob(
                        job_id="job-partial",
                        idempotency_key="partial",
                        request_hash="b" * 64,
                        request_payload={},
                        status="succeeded",
                        created_at=now,
                        completed_at=now + timedelta(seconds=1),
                    ),
                    IngestionJob(
                        job_id="job-pending",
                        idempotency_key="pending",
                        request_hash="c" * 64,
                        request_payload={},
                        status="pending",
                        created_at=now,
                    ),
                ]
            )
            for suffix, parse_status in (("success", "success"), ("partial", "partial")):
                session.add(
                    CanonicalLogRecord(
                        log_id=f"log-{suffix}",
                        raw_log_id=f"raw-{suffix}",
                        tenant_id="tenant_demo",
                        robot_id="robot-1",
                        component_id="motor-1",
                        event_time=now,
                        operator_id="operator-1",
                        operator_version="1.0.0",
                        parse_status=parse_status,
                        canonical={},
                    )
                )
            await session.commit()

        metrics = await LogRepository(database.sessions).metrics_summary()

        assert metrics["accepted_logs"] == 3
        assert metrics["canonical_logs"] == 2
        assert metrics["parse_success_rate"] == 0.5
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())
