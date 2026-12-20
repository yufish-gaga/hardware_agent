"""Generate reproducible logs and human-auditable scenario labels."""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from robolog_sentinel_schemas import HardwareType, RawLogEnvelope, Severity, payload_sha256

from .config import ScenarioName, SimulationConfig

_VENDOR_DEVICE = {
    "aurora": {
        HardwareType.MOTOR: ("AR-M1", "1.2.0"),
        HardwareType.IMU: ("AR-I1", "1.2.0"),
        HardwareType.CAMERA: ("AR-C1", "1.2.0"),
    },
    "nebula": {
        HardwareType.MOTOR: ("NB-M7", "2.1.0"),
        HardwareType.IMU: ("NB-I7", "2.1.0"),
        HardwareType.CAMERA: ("NB-C7", "2.1.0"),
    },
}

_ROOT_CAUSE = {
    ScenarioName.MOTOR_STALL: ("MOTOR_STALL", Severity.CRITICAL, HardwareType.MOTOR),
    ScenarioName.MOTOR_OVERHEAT: ("MOTOR_OVERHEAT", Severity.ERROR, HardwareType.MOTOR),
    ScenarioName.IMU_DRIFT: ("IMU_DRIFT", Severity.WARN, HardwareType.IMU),
    ScenarioName.IMU_IMPACT: ("IMU_IMPACT", Severity.ERROR, HardwareType.IMU),
    ScenarioName.CAMERA_FRAME_DROP: (
        "CAMERA_FRAME_DROP",
        Severity.ERROR,
        HardwareType.CAMERA,
    ),
    ScenarioName.CROSS_COMPONENT_FAILURE: (
        "MOTOR_STALL",
        Severity.CRITICAL,
        HardwareType.MOTOR,
    ),
}

_FAULT_WINDOW = {
    ScenarioName.MOTOR_STALL: (0.25, 0.85),
    ScenarioName.MOTOR_OVERHEAT: (0.25, 0.80),
    ScenarioName.IMU_DRIFT: (0.25, 0.80),
    ScenarioName.IMU_IMPACT: (0.45, 0.55),
    ScenarioName.CAMERA_FRAME_DROP: (0.25, 0.80),
    ScenarioName.CROSS_COMPONENT_FAILURE: (0.25, 0.85),
}


@dataclass(frozen=True)
class Dataset:
    envelopes: list[RawLogEnvelope]
    labels: list[dict[str, Any]]
    manifest: dict[str, Any]


def _jitter(rng: random.Random, magnitude: float) -> float:
    return rng.uniform(-magnitude, magnitude)


def _active(progress: float, start: float = 0.25, end: float = 0.80) -> bool:
    return start <= progress <= end


def _metrics(
    hardware: HardwareType,
    scenario: ScenarioName,
    progress: float,
    rng: random.Random,
) -> dict[str, Any]:
    if hardware == HardwareType.MOTOR:
        values: dict[str, Any] = {
            "rpm": round(1200 + _jitter(rng, 12), 2),
            "current_a": round(2.5 + _jitter(rng, 0.08), 3),
            "temperature_c": round(44 + _jitter(rng, 0.4), 2),
            "status": "RUNNING",
            "error_code": "OK",
        }
        if scenario in {ScenarioName.MOTOR_STALL, ScenarioName.CROSS_COMPONENT_FAILURE} and _active(
            progress, 0.25, 0.85
        ):
            values.update(
                rpm=round(20 + _jitter(rng, 4), 2),
                current_a=round(12.5 + _jitter(rng, 0.3), 3),
                temperature_c=round(58 + progress * 22 + _jitter(rng, 0.5), 2),
                status="STALLED",
                error_code="E_STALL",
            )
        if scenario == ScenarioName.MOTOR_OVERHEAT and _active(progress):
            values.update(
                temperature_c=round(86 + progress * 15 + _jitter(rng, 0.5), 2),
                status="DERATED",
                error_code="E_OVERHEAT",
            )
        return values

    if hardware == HardwareType.IMU:
        values = {
            "accel_x_mps2": round(_jitter(rng, 0.04), 4),
            "accel_y_mps2": round(_jitter(rng, 0.04), 4),
            "accel_z_mps2": round(9.81 + _jitter(rng, 0.04), 4),
            "gyro_z_rps": round(_jitter(rng, 0.02), 4),
            "drift_bias": round(_jitter(rng, 0.01), 4),
            "status": "OK",
        }
        if scenario == ScenarioName.IMU_DRIFT and _active(progress):
            values.update(drift_bias=round(0.45 + progress * 0.8, 4), status="DRIFT")
        if scenario == ScenarioName.IMU_IMPACT and _active(progress, 0.45, 0.55):
            values.update(
                accel_x_mps2=round(16 + _jitter(rng, 0.8), 4),
                gyro_z_rps=round(5 + _jitter(rng, 0.3), 4),
                status="IMPACT",
            )
        if scenario == ScenarioName.CROSS_COMPONENT_FAILURE and _active(progress, 0.38, 0.75):
            values.update(
                accel_x_mps2=round(7 + _jitter(rng, 0.5), 4),
                gyro_z_rps=round(2.2 + _jitter(rng, 0.2), 4),
                status="VIBRATION",
            )
        return values

    values = {
        "fps": round(30 + _jitter(rng, 0.3), 2),
        "drop_rate": round(max(0, 0.01 + _jitter(rng, 0.004)), 4),
        "temperature_c": round(40 + _jitter(rng, 0.3), 2),
        "link_status": "UP",
    }
    if scenario == ScenarioName.CAMERA_FRAME_DROP and _active(progress):
        values.update(fps=round(8 + _jitter(rng, 1), 2), drop_rate=0.68, link_status="DEGRADED")
    if scenario == ScenarioName.CROSS_COMPONENT_FAILURE and _active(progress, 0.55, 0.85):
        values.update(fps=round(14 + _jitter(rng, 1), 2), drop_rate=0.42, link_status="DEGRADED")
    return values


def _payload(
    vendor: str,
    hardware: HardwareType,
    event_time: datetime,
    sequence_no: int,
    metrics: dict[str, Any],
) -> tuple[str, str | dict[str, Any]]:
    if vendor == "aurora":
        return "application/json", {
            "timestamp": event_time.isoformat(),
            "sequence": sequence_no,
            "device_type": hardware.value,
            **metrics,
        }
    parts = [
        f"ts={event_time.isoformat()}",
        f"seq={sequence_no}",
        f"kind={hardware.value.upper()}",
        *(f"{key}={value}" for key, value in metrics.items()),
    ]
    return "text/plain", "|".join(parts)


def _stable_id(*parts: object) -> str:
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:24]
    return f"raw-{digest}"


def simulate(config: SimulationConfig) -> Dataset:
    """Generate a deterministic dataset for a validated configuration."""

    rng = random.Random(config.seed)
    envelopes: list[RawLogEnvelope] = []
    labels: list[dict[str, Any]] = []
    sequence: dict[tuple[str, str, HardwareType], int] = {}
    scenario_offset = timedelta(0)

    for scenario_index, scenario_config in enumerate(config.scenarios):
        scenario_start = config.start_time + scenario_offset
        scenario_duration = timedelta(seconds=scenario_config.duration_seconds)
        scenario_offset += scenario_duration + timedelta(seconds=2)
        scenario_ids: dict[tuple[str, str], list[str]] = {}

        steps = scenario_config.duration_seconds * scenario_config.rate_per_second
        for vendor in config.vendors:
            for robot_index in range(config.robots_per_vendor):
                robot_id = f"robot-{vendor}-{robot_index + 1:02d}"
                scenario_ids[(vendor, robot_id)] = []
                for step in range(steps):
                    progress = step / max(steps - 1, 1)
                    event_time = scenario_start + timedelta(
                        seconds=step / scenario_config.rate_per_second
                    )
                    burst = progress < config.transport.burst_fraction
                    repetitions = config.transport.burst_multiplier if burst else 1

                    for burst_index in range(repetitions):
                        for hardware in HardwareType:
                            key = (vendor, robot_id, hardware)
                            sequence[key] = sequence.get(key, 0) + 1
                            sequence_no = sequence[key]
                            metrics = _metrics(hardware, scenario_config.name, progress, rng)
                            content_type, payload = _payload(
                                vendor, hardware, event_time, sequence_no, metrics
                            )
                            raw_log_id = _stable_id(
                                config.seed,
                                scenario_index,
                                vendor,
                                robot_id,
                                hardware,
                                step,
                                burst_index,
                            )
                            catch_up = rng.random() < config.transport.catch_up_fraction
                            observed_time = event_time + timedelta(milliseconds=100)
                            if catch_up:
                                observed_time += timedelta(
                                    seconds=config.transport.catch_up_delay_seconds
                                )
                            model, firmware = _VENDOR_DEVICE[vendor][hardware]
                            envelope = RawLogEnvelope(
                                raw_log_id=raw_log_id,
                                tenant_id=config.tenant_id,
                                robot_id=robot_id,
                                component_id=f"{robot_id}-{hardware.value}-01",
                                hardware_type=hardware,
                                vendor=vendor,
                                model=model,
                                firmware=firmware,
                                event_time=event_time,
                                observed_time=observed_time,
                                sequence_no=sequence_no,
                                content_type=content_type,
                                payload=payload,
                                correlation_id=f"scenario-{scenario_index:02d}-{robot_id}",
                                raw_object_uri=(
                                    f"file://datasets/raw_logs/{scenario_config.name.value}.jsonl"
                                ),
                                raw_hash=payload_sha256(payload),
                                transport_metadata={
                                    "scenario": scenario_config.name.value,
                                    "burst": burst,
                                    "catch_up": catch_up,
                                },
                            )
                            envelopes.append(envelope)
                            fault_window = _FAULT_WINDOW.get(scenario_config.name)
                            if fault_window is not None and _active(progress, *fault_window):
                                scenario_ids[(vendor, robot_id)].append(raw_log_id)

        if scenario_config.name != ScenarioName.NORMAL:
            root_code, severity, root_hardware = _ROOT_CAUSE[scenario_config.name]
            fault_start, fault_end = _FAULT_WINDOW[scenario_config.name]
            for (vendor, robot_id), evidence_ids in scenario_ids.items():
                labels.append(
                    {
                        "label_id": f"label-{scenario_index:02d}-{robot_id}",
                        "scenario": scenario_config.name.value,
                        "tenant_id": config.tenant_id,
                        "vendor": vendor,
                        "robot_id": robot_id,
                        "fault_start": (
                            scenario_start + scenario_duration * fault_start
                        ).isoformat(),
                        "fault_end": (scenario_start + scenario_duration * fault_end).isoformat(),
                        "root_cause": root_code,
                        "root_component_id": f"{robot_id}-{root_hardware.value}-01",
                        "expected_severity": severity.value,
                        "evidence_raw_log_ids": sorted(set(evidence_ids)),
                    }
                )

    duplicate_count = int(len(envelopes) * config.transport.duplicate_fraction)
    duplicates = [envelopes[index] for index in rng.sample(range(len(envelopes)), duplicate_count)]
    envelopes.extend(duplicates)

    swap_count = int(len(envelopes) * config.transport.out_of_order_fraction)
    for left in rng.sample(range(max(len(envelopes) - 1, 1)), swap_count):
        right = min(left + rng.randint(1, min(5, len(envelopes) - left - 1)), len(envelopes) - 1)
        envelopes[left], envelopes[right] = envelopes[right], envelopes[left]

    manifest = {
        "dataset_version": config.dataset_version,
        "generated_at": datetime.now(UTC).isoformat(),
        "seed": config.seed,
        "scenario_count": len(config.scenarios),
        "scenarios": [item.name.value for item in config.scenarios],
        "vendors": config.vendors,
        "hardware_types": [item.value for item in HardwareType],
        "raw_log_count": len(envelopes),
        "unique_raw_log_count": len({item.raw_log_id for item in envelopes}),
        "label_count": len(labels),
        "transport": config.transport.model_dump(mode="json"),
    }
    return Dataset(envelopes=envelopes, labels=labels, manifest=manifest)


def generate_dataset(config_path: Path, output_dir: Path) -> Dataset:
    """Load a JSON config, generate records, and persist JSONL/JSON artifacts."""

    config = SimulationConfig.model_validate_json(config_path.read_text(encoding="utf-8"))
    dataset = simulate(config)
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_lines = "\n".join(item.model_dump_json(exclude_none=True) for item in dataset.envelopes)
    (output_dir / "raw_logs.jsonl").write_text(raw_lines + "\n", encoding="utf-8")
    (output_dir / "labels.json").write_text(
        json.dumps(dataset.labels, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "manifest.json").write_text(
        json.dumps(dataset.manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return dataset
