import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from robolog_sentinel_schemas import RawLogEnvelope
from robolog_sentinel_simulator.cli import main
from robolog_sentinel_simulator.config import SimulationConfig
from robolog_sentinel_simulator.generator import generate_dataset, simulate

CONFIG_PATH = Path("datasets/configs/week1.json")


def _load_config() -> SimulationConfig:
    return SimulationConfig.model_validate_json(CONFIG_PATH.read_text(encoding="utf-8"))


def _stable_digest(records: list[RawLogEnvelope]) -> str:
    data = "\n".join(record.model_dump_json(exclude_none=True) for record in records)
    return hashlib.sha256(data.encode()).hexdigest()


def test_week1_dataset_is_reproducible() -> None:
    first = simulate(_load_config())
    second = simulate(_load_config())

    assert _stable_digest(first.envelopes) == _stable_digest(second.envelopes)
    assert first.labels == second.labels


def test_week1_dataset_covers_vendors_hardware_and_scenarios() -> None:
    dataset = simulate(_load_config())

    assert {item.vendor for item in dataset.envelopes} == {"aurora", "nebula"}
    assert {item.hardware_type.value for item in dataset.envelopes} == {
        "motor",
        "imu",
        "camera",
    }
    assert set(dataset.manifest["scenarios"]) == {
        "normal",
        "motor_stall",
        "motor_overheat",
        "imu_drift",
        "imu_impact",
        "camera_frame_drop",
        "cross_component_failure",
    }
    assert {label["root_cause"] for label in dataset.labels} == {
        "MOTOR_STALL",
        "MOTOR_OVERHEAT",
        "IMU_DRIFT",
        "IMU_IMPACT",
        "CAMERA_FRAME_DROP",
    }


def test_every_generated_record_round_trips_through_envelope_schema() -> None:
    dataset = simulate(_load_config())

    for record in dataset.envelopes:
        reparsed = RawLogEnvelope.model_validate_json(record.model_dump_json())
        assert reparsed == record


def test_transport_anomalies_are_present() -> None:
    dataset = simulate(_load_config())
    ids = [item.raw_log_id for item in dataset.envelopes]

    assert any(count > 1 for count in Counter(ids).values())
    assert any(item.transport_metadata["burst"] for item in dataset.envelopes)
    assert any(item.transport_metadata["catch_up"] for item in dataset.envelopes)
    assert any(
        current.event_time > following.event_time
        for current, following in zip(dataset.envelopes, dataset.envelopes[1:], strict=False)
    )


def test_labels_have_traceable_fault_windows_and_evidence() -> None:
    dataset = simulate(_load_config())
    record_ids = {item.raw_log_id for item in dataset.envelopes}

    assert dataset.labels
    for label in dataset.labels:
        assert label["fault_start"] < label["fault_end"]
        assert label["expected_severity"] in {"warn", "error", "critical"}
        assert label["evidence_raw_log_ids"]
        assert set(label["evidence_raw_log_ids"]) <= record_ids


def test_generate_dataset_writes_replay_artifacts(tmp_path: Path) -> None:
    dataset = generate_dataset(CONFIG_PATH, tmp_path)

    raw_lines = (tmp_path / "raw_logs.jsonl").read_text(encoding="utf-8").splitlines()
    labels = json.loads((tmp_path / "labels.json").read_text(encoding="utf-8"))
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert len(raw_lines) == dataset.manifest["raw_log_count"]
    assert len(labels) == dataset.manifest["label_count"]
    assert manifest["dataset_version"] == "1.0.0"


def test_cli_generates_dataset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["generate", "--config", str(CONFIG_PATH), "--output", str(tmp_path)])

    assert (tmp_path / "raw_logs.jsonl").exists()
    assert "generated 522 logs and 12 labels" in capsys.readouterr().out
