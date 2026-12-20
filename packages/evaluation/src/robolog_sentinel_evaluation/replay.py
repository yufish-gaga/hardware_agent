# ruff: noqa: E501, RUF001
"""Run the trusted data plane against a labeled, deterministic replay dataset."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from robolog_sentinel_correlation import EventCorrelator
from robolog_sentinel_detectors import DetectorEngine
from robolog_sentinel_operator_sdk import ParserInterpreter, builtin_parser_specs, matcher_accepts
from robolog_sentinel_schemas import CandidateEvent, ParseStatus, RawLogEnvelope

_EXPECTED_EVENT = {
    "motor_stall": "motor_stall",
    "motor_overheat": "motor_overheat",
    "imu_drift": "imu_drift",
    "imu_impact": "imu_impact",
    "camera_frame_drop": "camera_frame_drop",
    "cross_component_failure": "motor_stall",
}
_KEY_FIELDS = {
    "rpm",
    "current_a",
    "temperature_c",
    "status",
    "error_code",
    "accel_x_mps2",
    "accel_y_mps2",
    "accel_z_mps2",
    "gyro_z_rps",
    "drift_bias",
    "fps",
    "drop_rate",
    "link_status",
}


class ReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EnvironmentInfo(ReportModel):
    python: str
    platform: str
    machine: str
    cpu_count: int
    memory_bytes: int | None
    git_commit: str


class LatencyMetrics(ReportModel):
    p50_ms: float = Field(ge=0)
    p95_ms: float = Field(ge=0)
    p99_ms: float = Field(ge=0)


class ParserMetrics(ReportModel):
    total_records: int
    unique_records: int
    successful_records: int
    failed_records: int
    success_rate: float
    key_fields_total: int
    key_fields_correct: int
    key_field_accuracy: float
    failure_samples: list[dict[str, Any]]


class PipelineMetrics(ReportModel):
    elapsed_seconds: float
    throughput_logs_per_second: float
    processing_latency: LatencyMetrics
    candidate_event_count: int


class DetectorMetrics(ReportModel):
    expected_incidents: int
    predicted_incidents: int
    true_positives: int
    false_positives: int
    false_negatives: int
    true_negative_windows: int
    precision: float
    recall: float
    f1: float
    false_positive_samples: list[dict[str, Any]]
    false_negative_label_ids: list[str]


class CorrelationMetrics(ReportModel):
    candidate_events_before_dedup: int
    candidate_events_after_dedup: int
    dedup_reduction_rate: float
    cross_component_windows: int
    windows_merged_to_one_incident: int
    duplicate_incident_count: int
    merge_success_rate: float


class AgentBMetrics(ReportModel):
    evaluated_evidence_packs: int
    schema_success_rate: float
    evidence_reference_validity: float
    root_cause_top1_accuracy: float
    root_cause_top3_accuracy: float
    model_calls: int
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: float
    mode: str


class EvaluationReport(ReportModel):
    report_version: str = "1.1"
    run_id: str
    created_at: datetime
    dataset: dict[str, Any]
    dataset_sha256: str
    environment: EnvironmentInfo
    parser: ParserMetrics
    pipeline: PipelineMetrics
    detector: DetectorMetrics
    correlation: CorrelationMetrics
    agent_b: AgentBMetrics


class DatasetLabel(ReportModel):
    label_id: str
    scenario: str
    tenant_id: str
    vendor: str
    robot_id: str
    fault_start: datetime
    fault_end: datetime
    root_cause: str
    root_component_id: str
    expected_severity: str
    evidence_raw_log_ids: list[str]


def load_jsonl(path: Path) -> list[RawLogEnvelope]:
    return [
        RawLogEnvelope.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, int(len(ordered) * fraction + 0.999999) - 1)
    return ordered[min(index, len(ordered) - 1)]


def _memory_bytes() -> int | None:
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, OSError, ValueError):
        return None


def _git_commit() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return "unavailable"
    return result.stdout.strip() or "unavailable"


def _source_attributes(envelope: RawLogEnvelope) -> dict[str, Any]:
    if isinstance(envelope.payload, dict):
        return {key: value for key, value in envelope.payload.items() if key in _KEY_FIELDS}
    values: dict[str, Any] = {}
    for token in envelope.payload.split("|"):
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        if key in _KEY_FIELDS:
            values[key] = value
    return values


def _field_equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool):
        return actual is expected or str(actual).lower() == str(expected).lower()
    if isinstance(actual, int | float) and not isinstance(expected, bool):
        try:
            return float(actual) == float(expected)
        except (TypeError, ValueError):
            return False
    return str(actual) == str(expected)


def _label_for_event(
    event: CandidateEvent, labels_by_robot: dict[str, list[DatasetLabel]]
) -> DatasetLabel | None:
    return next(
        (
            label
            for label in labels_by_robot.get(event.robot_id, [])
            if label.fault_start <= event.start_time <= label.fault_end
        ),
        None,
    )


def _rates(true_positives: int, false_positives: int, false_negatives: int) -> tuple[float, ...]:
    precision = (
        true_positives / (true_positives + false_positives)
        if true_positives + false_positives
        else 0.0
    )
    recall = (
        true_positives / (true_positives + false_negatives)
        if true_positives + false_negatives
        else 0.0
    )
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def evaluate_replay(
    envelopes: list[RawLogEnvelope],
    labels_data: list[dict[str, Any]],
    manifest: dict[str, Any],
    *,
    dataset_sha256: str = "unavailable",
) -> EvaluationReport:
    labels = [DatasetLabel.model_validate(item) for item in labels_data]
    labels_by_robot: dict[str, list[DatasetLabel]] = defaultdict(list)
    for label in labels:
        labels_by_robot[label.robot_id].append(label)

    interpreter = ParserInterpreter()
    detector = DetectorEngine()
    correlator = EventCorrelator()
    specs = builtin_parser_specs()
    seen_raw_ids: set[str] = set()
    successful = 0
    failed = 0
    fields_total = 0
    fields_correct = 0
    candidate_count = 0
    latencies: list[float] = []
    failures: list[dict[str, Any]] = []
    matched_labels: set[str] = set()
    labels_with_any_event: set[str] = set()
    representative_events: dict[str, dict[tuple[str, str], CandidateEvent]] = defaultdict(dict)
    labeled_events: dict[str, list[CandidateEvent]] = defaultdict(list)
    false_groups: dict[str, datetime] = {}
    false_group_count = 0
    false_samples: list[dict[str, Any]] = []
    normal_robots: set[str] = set()
    normal_robots_with_events: set[str] = set()

    started = time.perf_counter()
    for envelope in envelopes:
        if envelope.raw_log_id in seen_raw_ids:
            continue
        seen_raw_ids.add(envelope.raw_log_id)
        scenario = str(envelope.transport_metadata.get("scenario", ""))
        if scenario == "normal":
            normal_robots.add(envelope.robot_id)
        record_started = time.perf_counter()
        spec = next((item for item in specs if matcher_accepts(item, envelope)), None)
        if spec is None:
            failed += 1
            if len(failures) < 10:
                failures.append(
                    {"raw_log_id": envelope.raw_log_id, "reason": "no compatible ParserSpec"}
                )
            latencies.append((time.perf_counter() - record_started) * 1_000)
            continue
        canonical = interpreter.parse(spec, envelope)
        if canonical.parse_status == ParseStatus.SUCCESS:
            successful += 1
        else:
            failed += 1
            if len(failures) < 10:
                failures.append(
                    {
                        "raw_log_id": envelope.raw_log_id,
                        "errors": [item.model_dump(mode="json") for item in canonical.parse_errors],
                    }
                )
        for field, expected in _source_attributes(envelope).items():
            fields_total += 1
            fields_correct += _field_equal(canonical.attributes.get(field), expected)

        events = detector.detect(canonical)
        candidate_count += len(events)
        if scenario == "normal" and events:
            normal_robots_with_events.add(envelope.robot_id)
        for event in events:
            event_label = _label_for_event(event, labels_by_robot)
            if event_label is not None:
                labels_with_any_event.add(event_label.label_id)
                labeled_events[event_label.label_id].append(event)
                representative_events[event_label.label_id].setdefault(
                    (event.event_type, event.component_ids[0]), event
                )
                if event.event_type == _EXPECTED_EVENT.get(event_label.scenario):
                    matched_labels.add(event_label.label_id)
                continue
            previous = false_groups.get(event.dedup_key)
            if previous is None or (event.start_time - previous).total_seconds() > 30:
                false_group_count += 1
                if len(false_samples) < 10:
                    false_samples.append(
                        {
                            "event_id": event.event_id,
                            "event_type": event.event_type,
                            "robot_id": event.robot_id,
                            "start_time": event.start_time.isoformat(),
                        }
                    )
            false_groups[event.dedup_key] = event.end_time
        latencies.append((time.perf_counter() - record_started) * 1_000)

    elapsed = time.perf_counter() - started
    false_positive_groups = false_group_count
    true_positives = len(matched_labels)
    false_negatives = len(labels) - true_positives
    predicted_incidents = len(labels_with_any_event) + false_positive_groups
    false_positives = predicted_incidents - true_positives
    precision, recall, f1 = _rates(true_positives, false_positives, false_negatives)

    cross_labels = [item for item in labels if item.scenario == "cross_component_failure"]
    events_before_dedup = sum(len(items) for items in labeled_events.values())
    deduplicated_events = {
        label_id: correlator.deduplicate(items) for label_id, items in labeled_events.items()
    }
    events_after_dedup = sum(len(items) for items in deduplicated_events.values())
    merged_cross = 0
    duplicate_incidents = 0
    for label in cross_labels:
        clusters = correlator.cluster(list(representative_events[label.label_id].values()))
        merged_cross += len(clusters) == 1
        duplicate_incidents += max(0, len(clusters) - 1)

    valid_references = 0
    total_references = 0
    root_top1 = 0
    root_top3 = 0
    valid_incidents = 0
    for label in labels:
        events = list(representative_events[label.label_id].values())
        if not events:
            continue
        incident = correlator.build_incident(events)
        valid_incidents += 1
        known = set(incident.event_ids)
        references = [
            event_id for cause in incident.root_causes for event_id in cause.evidence_event_ids
        ]
        valid_references += sum(item in known for item in references)
        total_references += len(references)
        root_top1 += incident.root_causes[0].code == label.root_cause
        root_top3 += label.root_cause in {item.code for item in incident.root_causes}

    return EvaluationReport(
        run_id=datetime.now(UTC).strftime("week7-%Y%m%dT%H%M%SZ"),
        created_at=datetime.now(UTC),
        dataset=manifest,
        dataset_sha256=dataset_sha256,
        environment=EnvironmentInfo(
            python=sys.version.split()[0],
            platform=platform.platform(),
            machine=platform.machine(),
            cpu_count=os.cpu_count() or 1,
            memory_bytes=_memory_bytes(),
            git_commit=_git_commit(),
        ),
        parser=ParserMetrics(
            total_records=len(envelopes),
            unique_records=len(seen_raw_ids),
            successful_records=successful,
            failed_records=failed,
            success_rate=successful / len(seen_raw_ids) if seen_raw_ids else 0.0,
            key_fields_total=fields_total,
            key_fields_correct=fields_correct,
            key_field_accuracy=fields_correct / fields_total if fields_total else 0.0,
            failure_samples=failures,
        ),
        pipeline=PipelineMetrics(
            elapsed_seconds=elapsed,
            throughput_logs_per_second=len(seen_raw_ids) / elapsed if elapsed else 0.0,
            processing_latency=LatencyMetrics(
                p50_ms=_percentile(latencies, 0.50),
                p95_ms=_percentile(latencies, 0.95),
                p99_ms=_percentile(latencies, 0.99),
            ),
            candidate_event_count=candidate_count,
        ),
        detector=DetectorMetrics(
            expected_incidents=len(labels),
            predicted_incidents=predicted_incidents,
            true_positives=true_positives,
            false_positives=false_positives,
            false_negatives=false_negatives,
            true_negative_windows=len(normal_robots - normal_robots_with_events),
            precision=precision,
            recall=recall,
            f1=f1,
            false_positive_samples=false_samples,
            false_negative_label_ids=sorted(
                item.label_id for item in labels if item.label_id not in matched_labels
            )[:10],
        ),
        correlation=CorrelationMetrics(
            candidate_events_before_dedup=events_before_dedup,
            candidate_events_after_dedup=events_after_dedup,
            dedup_reduction_rate=(
                1 - events_after_dedup / events_before_dedup if events_before_dedup else 0.0
            ),
            cross_component_windows=len(cross_labels),
            windows_merged_to_one_incident=merged_cross,
            duplicate_incident_count=duplicate_incidents,
            merge_success_rate=merged_cross / len(cross_labels) if cross_labels else 0.0,
        ),
        agent_b=AgentBMetrics(
            evaluated_evidence_packs=valid_incidents,
            schema_success_rate=valid_incidents / len(labels) if labels else 0.0,
            evidence_reference_validity=(
                valid_references / total_references if total_references else 0.0
            ),
            root_cause_top1_accuracy=root_top1 / valid_incidents if valid_incidents else 0.0,
            root_cause_top3_accuracy=root_top3 / valid_incidents if valid_incidents else 0.0,
            model_calls=0,
            input_tokens=0,
            output_tokens=0,
            estimated_cost_usd=0.0,
            mode="deterministic_fallback",
        ),
    )


def _markdown(report: EvaluationReport) -> str:
    pricing = (
        f"${report.agent_b.estimated_cost_usd:.6f}"
        if report.agent_b.model_calls
        else "$0.000000（确定性降级回放，未调用模型）"
    )
    return f"""# Week 7 固定数据集评测

- 运行：`{report.run_id}`
- 数据集：`{report.dataset.get("dataset_version", "unknown")}` / `{report.parser.total_records}` 条输入 / `{report.parser.unique_records}` 条去重记录
- 环境：{report.environment.cpu_count} CPU，Python {report.environment.python}，{report.environment.platform}
- Git Commit：`{report.environment.git_commit}`

| 指标 | 实测值 |
|---|---:|
| 回放吞吐 | {report.pipeline.throughput_logs_per_second:.2f} logs/s |
| 非 LLM 处理 P95 | {report.pipeline.processing_latency.p95_ms:.3f} ms |
| 解析成功率 | {report.parser.success_rate:.2%} |
| 关键字段准确率 | {report.parser.key_field_accuracy:.2%} |
| 检测 Precision / Recall / F1 | {report.detector.precision:.3f} / {report.detector.recall:.3f} / {report.detector.f1:.3f} |
| 候选事件去重前 / 后 | {report.correlation.candidate_events_before_dedup} / {report.correlation.candidate_events_after_dedup}（减少 {report.correlation.dedup_reduction_rate:.2%}） |
| 跨部件窗口合并率 | {report.correlation.merge_success_rate:.2%} |
| Agent B 证据引用有效率 | {report.agent_b.evidence_reference_validity:.2%} |
| Agent B 根因 Top-1 / Top-3 | {report.agent_b.root_cause_top1_accuracy:.2%} / {report.agent_b.root_cause_top3_accuracy:.2%} |
| 模型调用 / Token / 成本 | {report.agent_b.model_calls} / {report.agent_b.input_tokens + report.agent_b.output_tokens} / {pricing} |

混淆矩阵：TP={report.detector.true_positives}，FP={report.detector.false_positives}，
FN={report.detector.false_negatives}，TN={report.detector.true_negative_windows}。

> 吞吐与延迟是本机内存中的确定性 ParserSpec + Detector 回放结果，
> 不等同于 HTTP/PostgreSQL 端到端压测。
"""


def write_report_bundle(report: EvaluationReport, output_root: Path) -> Path:
    run_dir = output_root / report.run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    payload = report.model_dump(mode="json")
    (run_dir / "eval-summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / "eval-summary.md").write_text(_markdown(report), encoding="utf-8")
    parts = {
        "parser_eval.json": payload["parser"],
        "pipeline_benchmark.json": payload["pipeline"],
        "detector_eval.json": payload["detector"],
        "correlation_eval.json": payload["correlation"],
        "agent_b_eval.json": payload["agent_b"],
    }
    for name, content in parts.items():
        (run_dir / name).write_text(
            json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return run_dir


def dataset_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
