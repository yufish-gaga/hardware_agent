"""CLI for the fixed Week 6 replay."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from .replay import dataset_digest, evaluate_replay, load_jsonl, write_report_bundle


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="robolog-eval")
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--labels", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", default=Path("evals/reports"), type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    report = evaluate_replay(
        load_jsonl(args.dataset),
        json.loads(args.labels.read_text(encoding="utf-8")),
        json.loads(args.manifest.read_text(encoding="utf-8")),
        dataset_sha256=dataset_digest(args.dataset),
    )
    destination = write_report_bundle(report, args.output)
    print(f"evaluation report written to {destination}")
    print(
        f"throughput={report.pipeline.throughput_logs_per_second:.2f} logs/s "
        f"parse={report.parser.success_rate:.2%} f1={report.detector.f1:.3f}"
    )


if __name__ == "__main__":
    main()
