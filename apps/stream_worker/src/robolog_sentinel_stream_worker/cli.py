"""CLI for the Week 9 streaming comparison."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

from robolog_sentinel_evaluation import dataset_digest, load_jsonl

from .benchmark import run_benchmark, write_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="robolog-stream-eval")
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--labels", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", default=Path("evals/reports"), type=Path)
    parser.add_argument("--timeout-seconds", default=180.0, type=float)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.timeout_seconds <= 0:
        raise SystemExit("--timeout-seconds must be positive")
    report = asyncio.run(
        run_benchmark(
            load_jsonl(args.dataset),
            json.loads(args.labels.read_text(encoding="utf-8")),
            json.loads(args.manifest.read_text(encoding="utf-8")),
            dataset_sha256=dataset_digest(args.dataset),
            timeout_seconds=args.timeout_seconds,
        )
    )
    destination = write_report(report, args.output)
    if not report.comparison.equivalent:
        raise SystemExit(f"streaming output differs from baseline; report: {destination}")
    print(f"Week 9 comparison report written to {destination}")


if __name__ == "__main__":
    main()
