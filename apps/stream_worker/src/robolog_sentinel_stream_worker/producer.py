"""Publish a deterministic replay dataset to Redpanda."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from robolog_sentinel_schemas import RawLogEnvelope

from .config import StreamingSettings
from .pipeline import partition_key


@dataclass(frozen=True)
class ProduceResult:
    records: int
    elapsed_seconds: float

    @property
    def throughput_logs_per_second(self) -> float:
        return self.records / self.elapsed_seconds if self.elapsed_seconds else 0.0


async def publish(
    envelopes: list[RawLogEnvelope],
    *,
    benchmark_run_id: str,
    settings: StreamingSettings | None = None,
) -> ProduceResult:
    try:
        from aiokafka import AIOKafkaProducer  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised by the Compose profile
        raise RuntimeError("install robolog-sentinel[streaming] to publish a replay") from exc

    config = settings or StreamingSettings.from_env()
    producer = AIOKafkaProducer(
        bootstrap_servers=config.brokers,
        acks="all",
        compression_type="gzip",
    )
    unique = list({item.raw_log_id: item for item in envelopes}.values())
    started = time.perf_counter()
    await producer.start()
    try:
        pending = []
        for envelope in unique:
            pending.append(
                producer.send_and_wait(
                    config.topic,
                    envelope.model_dump_json().encode(),
                    key=partition_key(envelope),
                    headers=[
                        ("benchmark_run_id", benchmark_run_id.encode()),
                        ("published_at_ms", str(int(time.time() * 1_000)).encode()),
                    ],
                )
            )
            if len(pending) >= config.batch_size:
                await asyncio.gather(*pending)
                pending.clear()
        if pending:
            await asyncio.gather(*pending)
        await producer.flush()
    finally:
        await producer.stop()
    return ProduceResult(records=len(unique), elapsed_seconds=time.perf_counter() - started)
