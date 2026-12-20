"""Reproducible fixed-dataset evaluation for RoboLog Sentinel."""

from .replay import (
    EvaluationReport,
    dataset_digest,
    evaluate_replay,
    load_jsonl,
    write_report_bundle,
)

__all__ = [
    "EvaluationReport",
    "dataset_digest",
    "evaluate_replay",
    "load_jsonl",
    "write_report_bundle",
]
