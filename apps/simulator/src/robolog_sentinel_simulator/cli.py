"""Command-line entry point for dataset generation."""

import argparse
from collections.abc import Sequence
from pathlib import Path

from .generator import generate_dataset


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="robolog-sim")
    subparsers = parser.add_subparsers(dest="command", required=True)
    generate = subparsers.add_parser("generate", help="generate a deterministic dataset")
    generate.add_argument("--config", required=True, type=Path)
    generate.add_argument("--output", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "generate":
        dataset = generate_dataset(args.config, args.output)
        print(
            "generated "
            f"{dataset.manifest['raw_log_count']} logs and "
            f"{dataset.manifest['label_count']} labels in {args.output}"
        )


if __name__ == "__main__":
    main()
