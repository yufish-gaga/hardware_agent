"""Consume Redpanda records and persist parsed results to ClickHouse in batches."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from robolog_sentinel_schemas import RawLogEnvelope

from .clickhouse import ClickHouseClient
from .config import StreamingSettings
from .pipeline import StreamProcessor, _clickhouse_time

logger = logging.getLogger(__name__)


def _headers(record: Any) -> dict[str, str]:
    return {key: value.decode() for key, value in (record.headers or []) if value is not None}


async def run_worker(settings: StreamingSettings | None = None) -> None:
    try:
        from aiokafka import AIOKafkaConsumer  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised by the Compose profile
        raise RuntimeError("install robolog-sentinel[streaming] to run the stream worker") from exc

    config = settings or StreamingSettings.from_env()
    clickhouse = ClickHouseClient(
        url=config.clickhouse_url,
        database=config.clickhouse_database,
        user=config.clickhouse_user,
        password=config.clickhouse_password,
    )
    consumer = AIOKafkaConsumer(
        config.topic,
        bootstrap_servers=config.brokers,
        group_id=config.consumer_group,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    processor = StreamProcessor()
    await consumer.start()
    logger.info("stream worker started topic=%s group=%s", config.topic, config.consumer_group)
    try:
        while True:
            batches = await consumer.getmany(
                timeout_ms=config.poll_timeout_ms,
                max_records=config.batch_size,
            )
            records = [record for partition in batches.values() for record in partition]
            if not records:
                continue
            rows: dict[str, list[dict[str, Any]]] = {
                "raw_logs": [],
                "canonical_logs": [],
                "candidate_events": [],
                "processing_errors": [],
            }
            for record in records:
                headers = _headers(record)
                run_id = headers.get("benchmark_run_id", "live")
                try:
                    envelope = RawLogEnvelope.model_validate_json(record.value)
                    published_at_ms = int(headers.get("published_at_ms", record.timestamp or 0))
                except (ValidationError, ValueError) as exc:
                    rows["processing_errors"].append(
                        {
                            "benchmark_run_id": run_id,
                            "raw_log_id": f"invalid-{record.partition}-{record.offset}",
                            "error_code": type(exc).__name__,
                            "message": str(exc)[:2_000],
                            "failed_at": _clickhouse_time(datetime.now(UTC)),
                        }
                    )
                    continue
                result = processor.process(
                    envelope,
                    benchmark_run_id=run_id,
                    published_at_ms=published_at_ms,
                )
                rows["raw_logs"].append(result.raw)
                if result.canonical is not None:
                    rows["canonical_logs"].append(result.canonical)
                rows["candidate_events"].extend(result.candidates)
                if result.error is not None:
                    rows["processing_errors"].append(result.error)
            for table, table_rows in rows.items():
                await clickhouse.insert(table, table_rows)
            await consumer.commit()
            logger.info("stream batch persisted records=%d", len(records))
    finally:
        await consumer.stop()
        await clickhouse.close()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
