import hashlib
from pathlib import Path

from robolog_sentinel_simulator.config import SimulationConfig
from robolog_sentinel_simulator.generator import simulate


def test_week1_golden_dataset_contract() -> None:
    config = SimulationConfig.model_validate_json(
        Path("datasets/configs/week1.json").read_text(encoding="utf-8")
    )
    dataset = simulate(config)
    payload = "\n".join(
        item.model_dump_json(exclude_none=True) for item in dataset.envelopes
    ).encode()

    assert dataset.manifest["raw_log_count"] == 522
    assert dataset.manifest["unique_raw_log_count"] == 498
    assert dataset.manifest["label_count"] == 12
    assert hashlib.sha256(payload).hexdigest() == (
        "39207c64f7e03e61b90e991595545063ab016b273d0c625516d4d693521a09d8"
    )
