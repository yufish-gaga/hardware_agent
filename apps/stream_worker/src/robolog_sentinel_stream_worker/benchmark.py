# ruff: noqa: E501, RUF001
"""Compare the stable in-memory replay with the opt-in streaming experiment."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from robolog_sentinel_evaluation import evaluate_replay
from robolog_sentinel_schemas import RawLogEnvelope

from .clickhouse import ClickHouseClient
from .config import StreamingSettings
from .pipeline import StreamProcessor
from .producer import ProduceResult, publish


class ReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PipelineResult(ReportModel):
    records: int = Field(ge=0)
    successful_records: int = Field(ge=0)
    candidate_events: int = Field(ge=0)
    elapsed_seconds: float = Field(ge=0)
    throughput_logs_per_second: float = Field(ge=0)
    p95_ms: float = Field(ge=0)
    canonical_digest: str


class ComparisonMetrics(ReportModel):
    record_count_matches: bool
    successful_count_matches: bool
    candidate_count_matches: bool
    canonical_output_matches: bool

    @property
    def equivalent(self) -> bool:
        return all(
            (
                self.record_count_matches,
                self.successful_count_matches,
                self.candidate_count_matches,
                self.canonical_output_matches,
            )
        )


class Week9Report(ReportModel):
    report_version: str = "1.0"
    run_id: str
    created_at: datetime
    dataset_sha256: str
    baseline: PipelineResult
    streaming: PipelineResult
    comparison: ComparisonMetrics
    producer: dict[str, float | int]


def _aggregate_digest(hashes: list[str]) -> str:
    return hashlib.sha256("".join(sorted(hashes)).encode()).hexdigest()


def _stream_result_ready(
    *,
    expected_records: int,
    expected_candidates: int,
    raw_records: int,
    canonical_records: int,
    error_records: int,
    candidate_events: int,
) -> bool:
    return (
        raw_records >= expected_records
        and canonical_records + error_records >= expected_records
        and candidate_events >= expected_candidates
    )


def expected_stream_result(envelopes: list[RawLogEnvelope]) -> PipelineResult:
    """Build the correctness oracle with the exact code used by the stream worker."""

    processor = StreamProcessor()
    seen: set[str] = set()
    hashes: list[str] = []
    successes = 0
    candidates = 0
    started = time.perf_counter()
    for envelope in envelopes:
        if envelope.raw_log_id in seen:
            continue
        seen.add(envelope.raw_log_id)
        result = processor.process(envelope, benchmark_run_id="expected")
        if result.canonical is not None:
            hashes.append(str(result.canonical["canonical_hash"]))
            successes += result.canonical["parse_status"] == "success"
        candidates += len(result.candidates)
    elapsed = time.perf_counter() - started
    return PipelineResult(
        records=len(seen),
        successful_records=successes,
        candidate_events=candidates,
        elapsed_seconds=elapsed,
        throughput_logs_per_second=len(seen) / elapsed if elapsed else 0.0,
        p95_ms=0.0,
        canonical_digest=_aggregate_digest(hashes),
    )


def build_report(
    *,
    run_id: str,
    dataset_sha256: str,
    baseline: PipelineResult,
    streaming: PipelineResult,
    producer: ProduceResult,
) -> Week9Report:
    return Week9Report(
        run_id=run_id,
        created_at=datetime.now(UTC),
        dataset_sha256=dataset_sha256,
        baseline=baseline,
        streaming=streaming,
        comparison=ComparisonMetrics(
            record_count_matches=baseline.records == streaming.records,
            successful_count_matches=(baseline.successful_records == streaming.successful_records),
            candidate_count_matches=baseline.candidate_events == streaming.candidate_events,
            canonical_output_matches=baseline.canonical_digest == streaming.canonical_digest,
        ),
        producer={
            "records": producer.records,
            "elapsed_seconds": producer.elapsed_seconds,
            "throughput_logs_per_second": producer.throughput_logs_per_second,
        },
    )


def _markdown(report: Week9Report) -> str:
    equivalent = "通过" if report.comparison.equivalent else "失败"
    return f"""# Week 9 Redpanda + ClickHouse 对比实验

- 运行：`{report.run_id}`
- 数据集 SHA-256：`{report.dataset_sha256}`
- 正确性门禁：**{equivalent}**

| 指标 | 简单版（内存回放） | 流式实验版（Redpanda → ClickHouse） |
|---|---:|---:|
| 去重记录数 | {report.baseline.records} | {report.streaming.records} |
| 成功解析数 | {report.baseline.successful_records} | {report.streaming.successful_records} |
| 候选事件数 | {report.baseline.candidate_events} | {report.streaming.candidate_events} |
| 吞吐 | {report.baseline.throughput_logs_per_second:.2f} logs/s | {report.streaming.throughput_logs_per_second:.2f} logs/s |
| P95 | {report.baseline.p95_ms:.3f} ms | {report.streaming.p95_ms:.3f} ms |

流式吞吐包含消息传输、处理及 ClickHouse 数据可查询前的等待；流式 P95 是消息发布到 Worker
完成解析/检测的延迟，不含 ClickHouse 插入确认。简单版数字只包含本机 ParserSpec + Detector，
二者用于展示组件开销与扩展路径，不作为同等部署条件下的性能胜负结论。
"""


def write_report(report: Week9Report, output_root: Path) -> Path:
    destination = output_root / report.run_id
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "week9-comparison.json").write_text(
        json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (destination / "week9-comparison.md").write_text(_markdown(report), encoding="utf-8")
    return destination


async def run_benchmark(
    envelopes: list[RawLogEnvelope],
    labels: list[dict[str, Any]],
    manifest: dict[str, Any],
    *,
    dataset_sha256: str,
    timeout_seconds: float,
    settings: StreamingSettings | None = None,
) -> Week9Report:
    config = settings or StreamingSettings.from_env()
    run_id = datetime.now(UTC).strftime("week9-%Y%m%dT%H%M%S%fZ")
    if re.fullmatch(r"[A-Za-z0-9_.:-]+", run_id) is None:
        raise ValueError("unsafe benchmark run id")

    stable = evaluate_replay(
        envelopes,
        labels,
        manifest,
        dataset_sha256=dataset_sha256,
    )
    expected = expected_stream_result(envelopes)
    baseline = PipelineResult(
        records=stable.parser.unique_records,
        successful_records=stable.parser.successful_records,
        candidate_events=stable.pipeline.candidate_event_count,
        elapsed_seconds=stable.pipeline.elapsed_seconds,
        throughput_logs_per_second=stable.pipeline.throughput_logs_per_second,
        p95_ms=stable.pipeline.processing_latency.p95_ms,
        canonical_digest=expected.canonical_digest,
    )
    client = ClickHouseClient(
        url=config.clickhouse_url,
        database=config.clickhouse_database,
        user=config.clickhouse_user,
        password=config.clickhouse_password,
    )
    started = time.perf_counter()
    try:
        producer = await publish(
            envelopes,
            benchmark_run_id=run_id,
            settings=config,
        )
        deadline = time.monotonic() + timeout_seconds
        while True:
            summary = await client.query(
                f"SELECT count() AS records FROM raw_logs FINAL WHERE benchmark_run_id = '{run_id}'"
            )
            canonical_progress = await client.query(
                "SELECT count() AS records FROM canonical_logs FINAL "
                f"WHERE benchmark_run_id = '{run_id}'"
            )
            error_progress = await client.query(
                "SELECT count() AS records FROM processing_errors FINAL "
                f"WHERE benchmark_run_id = '{run_id}'"
            )
            event_progress = await client.query(
                "SELECT count() AS records FROM candidate_events FINAL "
                f"WHERE benchmark_run_id = '{run_id}'"
            )
            if _stream_result_ready(
                expected_records=expected.records,
                expected_candidates=expected.candidate_events,
                raw_records=int(summary[0]["records"]),
                canonical_records=int(canonical_progress[0]["records"]),
                error_records=int(error_progress[0]["records"]),
                candidate_events=int(event_progress[0]["records"]),
            ):
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"stream replay did not finish within {timeout_seconds:g} seconds"
                )
            await asyncio.sleep(0.25)

        rows = await client.query(
            "SELECT "
            "countIf(parse_status = 'success') AS successful_records, "
            "quantileExact(0.95)(processing_latency_ms) AS p95_ms, "
            "lower(hex(SHA256(arrayStringConcat(arraySort(groupArray(canonical_hash)))))) "
            "AS canonical_digest "
            "FROM canonical_logs FINAL "
            f"WHERE benchmark_run_id = '{run_id}'"
        )
        events = await client.query(
            "SELECT count() AS candidate_events "
            "FROM candidate_events FINAL "
            f"WHERE benchmark_run_id = '{run_id}'"
        )
    finally:
        await client.close()
    elapsed = time.perf_counter() - started
    row = rows[0]
    streaming = PipelineResult(
        records=int(summary[0]["records"]),
        successful_records=int(row["successful_records"]),
        candidate_events=int(events[0]["candidate_events"]),
        elapsed_seconds=elapsed,
        throughput_logs_per_second=(int(summary[0]["records"]) / elapsed if elapsed else 0.0),
        p95_ms=float(row["p95_ms"]),
        canonical_digest=str(row["canonical_digest"]),
    )
    return build_report(
        run_id=run_id,
        dataset_sha256=dataset_sha256,
        baseline=baseline,
        streaming=streaming,
        producer=producer,
    )
