import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from robolog_sentinel_control_api.routes import dashboard
from robolog_sentinel_evaluation import evaluate_replay, write_report_bundle
from robolog_sentinel_schemas import RawLogEnvelope
from robolog_sentinel_simulator import SimulationConfig, simulate


def _dataset() -> tuple[list[RawLogEnvelope], list[dict[str, Any]], dict[str, Any]]:
    config = SimulationConfig.model_validate(
        {
            "dataset_version": "1.1.0",
            "seed": 20261009,
            "start_time": datetime(2026, 10, 9, 1, 0, tzinfo=UTC),
            "vendors": ["aurora", "nebula"],
            "robots_per_vendor": 1,
            "scenarios": [
                {"name": name, "duration_seconds": 6, "rate_per_second": 2}
                for name in [
                    "normal",
                    "motor_stall",
                    "motor_overheat",
                    "imu_drift",
                    "imu_impact",
                    "camera_frame_drop",
                    "cross_component_failure",
                ]
            ],
        }
    )
    dataset = simulate(config)
    return dataset.envelopes, dataset.labels, dataset.manifest


def test_fixed_replay_reports_real_parser_detector_and_cost_metrics(tmp_path: Path) -> None:
    envelopes, labels, manifest = _dataset()
    report = evaluate_replay(envelopes, labels, manifest, dataset_sha256="a" * 64)

    assert report.parser.success_rate == 1
    assert report.parser.key_field_accuracy == 1
    assert report.detector.recall >= 0.85
    assert report.correlation.candidate_events_after_dedup < (
        report.correlation.candidate_events_before_dedup
    )
    assert report.correlation.dedup_reduction_rate > 0
    assert report.correlation.merge_success_rate == 1
    assert report.agent_b.evidence_reference_validity == 1
    assert report.agent_b.root_cause_top1_accuracy == 1
    assert report.agent_b.root_cause_top3_accuracy == 1
    assert report.agent_b.model_calls == 0
    assert report.agent_b.estimated_cost_usd == 0

    output = write_report_bundle(report, tmp_path)
    assert (output / "eval-summary.md").is_file()
    assert (output / "parser_eval.json").is_file()
    assert (output / "detector_eval.json").is_file()


def test_dashboard_exposes_metrics_and_evidence_controls() -> None:
    async def scenario() -> None:
        page = await dashboard()
        assert page.status_code == 200
        assert b"RoboLog Sentinel" in page.body
        assert b"/v1/metrics/summary" in page.body
        assert b"/v1/notifications?status=pending" in page.body
        assert b"/evidence" in page.body

    asyncio.run(scenario())
