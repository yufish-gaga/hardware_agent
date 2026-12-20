from datetime import UTC, datetime
from pathlib import Path

from robolog_sentinel_simulator import SimulationConfig, simulate
from robolog_sentinel_stream_worker import (
    PipelineResult,
    StreamProcessor,
    build_report,
    partition_key,
    write_report,
)
from robolog_sentinel_stream_worker.benchmark import _stream_result_ready, expected_stream_result
from robolog_sentinel_stream_worker.producer import ProduceResult


def _dataset():
    return simulate(
        SimulationConfig.model_validate(
            {
                "dataset_version": "1.1.0",
                "seed": 20261009,
                "start_time": datetime(2026, 10, 9, tzinfo=UTC),
                "vendors": ["aurora", "nebula"],
                "robots_per_vendor": 1,
                "scenarios": [
                    {"name": "normal", "duration_seconds": 6, "rate_per_second": 2},
                    {"name": "motor_stall", "duration_seconds": 6, "rate_per_second": 2},
                ],
            }
        )
    )


def test_stream_processor_reuses_parser_and_detector() -> None:
    dataset = _dataset()
    processor = StreamProcessor()
    results = [processor.process(item, benchmark_run_id="test") for item in dataset.envelopes]

    assert all(result.canonical is not None for result in results)
    assert all(
        result.canonical["parse_status"] == "success" for result in results if result.canonical
    )
    assert any(result.candidates for result in results)
    assert all(result.raw["benchmark_run_id"] == "test" for result in results)
    assert partition_key(dataset.envelopes[0]).decode().startswith("tenant_demo:")


def test_expected_stream_result_deduplicates_replayed_raw_logs() -> None:
    dataset = _dataset()
    result = expected_stream_result([dataset.envelopes[0], *dataset.envelopes])

    assert result.records == len({item.raw_log_id for item in dataset.envelopes})
    assert result.successful_records == result.records
    assert len(result.canonical_digest) == 64


def test_comparison_is_a_correctness_gate_and_writes_report(tmp_path: Path) -> None:
    baseline = PipelineResult(
        records=2,
        successful_records=2,
        candidate_events=1,
        elapsed_seconds=0.1,
        throughput_logs_per_second=20,
        p95_ms=1,
        canonical_digest="abc",
    )
    report = build_report(
        run_id="week9-test",
        dataset_sha256="a" * 64,
        baseline=baseline,
        streaming=baseline.model_copy(),
        producer=ProduceResult(records=2, elapsed_seconds=0.05),
    )

    assert report.comparison.equivalent
    output = write_report(report, tmp_path)
    assert (output / "week9-comparison.json").is_file()
    assert (output / "week9-comparison.md").is_file()

    changed = baseline.model_copy(update={"canonical_digest": "different"})
    failed = build_report(
        run_id="week9-failed",
        dataset_sha256="a" * 64,
        baseline=baseline,
        streaming=changed,
        producer=ProduceResult(records=2, elapsed_seconds=0.05),
    )
    assert not failed.comparison.equivalent


def test_stream_result_waits_for_all_output_tables() -> None:
    progress = {
        "expected_records": 2,
        "expected_candidates": 1,
        "raw_records": 2,
        "canonical_records": 0,
        "error_records": 0,
        "candidate_events": 0,
    }
    assert not _stream_result_ready(**progress)
    progress.update(canonical_records=2)
    assert not _stream_result_ready(**progress)
    progress.update(candidate_events=1)
    assert _stream_result_ready(**progress)
