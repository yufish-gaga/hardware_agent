"""Environment settings for the opt-in streaming experiment."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class StreamingSettings:
    brokers: str = "redpanda:9092"
    topic: str = "robolog.raw.v1"
    consumer_group: str = "robolog-stream-worker-v1"
    clickhouse_url: str = "http://clickhouse:8123"
    clickhouse_database: str = "robolog_stream"
    clickhouse_user: str = "robolog"
    clickhouse_password: str = "robolog"
    batch_size: int = 500
    poll_timeout_ms: int = 1_000

    @classmethod
    def from_env(cls) -> StreamingSettings:
        settings = cls(
            brokers=os.getenv("ROBOLOG_REDPANDA_BROKERS", cls.brokers),
            topic=os.getenv("ROBOLOG_STREAM_TOPIC", cls.topic),
            consumer_group=os.getenv("ROBOLOG_STREAM_CONSUMER_GROUP", cls.consumer_group),
            clickhouse_url=os.getenv("ROBOLOG_CLICKHOUSE_URL", cls.clickhouse_url),
            clickhouse_database=os.getenv("ROBOLOG_CLICKHOUSE_DATABASE", cls.clickhouse_database),
            clickhouse_user=os.getenv("ROBOLOG_CLICKHOUSE_USER", cls.clickhouse_user),
            clickhouse_password=os.getenv("ROBOLOG_CLICKHOUSE_PASSWORD", cls.clickhouse_password),
            batch_size=int(os.getenv("ROBOLOG_STREAM_BATCH_SIZE", str(cls.batch_size))),
            poll_timeout_ms=int(
                os.getenv("ROBOLOG_STREAM_POLL_TIMEOUT_MS", str(cls.poll_timeout_ms))
            ),
        )
        if settings.batch_size <= 0 or settings.poll_timeout_ms <= 0:
            raise ValueError("stream batch size and poll timeout must be positive")
        return settings
