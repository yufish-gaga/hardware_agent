"""Measure identical HTTP-visible milestones on an isolated running stack."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from robolog_sentinel_operator_sdk import ParserInterpreter, builtin_parser_specs, matcher_accepts
from robolog_sentinel_schemas import RawLogEnvelope


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return (
        ordered[min(len(ordered) - 1, max(0, int(len(ordered) * fraction + 0.999999) - 1))]
        if ordered
        else 0
    )


async def benchmark(args: argparse.Namespace) -> dict[str, Any]:
    path = Path(args.dataset)
    rows = [json.loads(line) for line in path.read_text().splitlines()[: args.limit]]
    run_id = args.run_id or uuid.uuid4().hex[:12]
    gate = asyncio.Semaphore(args.concurrency)
    interpreter = ParserInterpreter()
    specs = builtin_parser_specs()
    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30) as client:
        metrics_before = (await client.get("/v1/metrics/summary")).json()

        async def submit(index: int, payload: dict[str, Any]) -> None:
            async with gate:
                env = RawLogEnvelope.model_validate(
                    {
                        **payload,
                        "raw_log_id": f"bench-{run_id}-{index}",
                        "robot_id": f"bench-{run_id}-{payload['robot_id']}",
                        "component_id": f"bench-{run_id}-{payload['component_id']}",
                    }
                )
                spec = next(spec for spec in specs if matcher_accepts(spec, env))
                canonical = interpreter.parse(spec, env)
                started = time.perf_counter()
                response = await client.post("/v1/logs", json=env.model_dump(mode="json"))
                response.raise_for_status()
                accepted = time.perf_counter()
                sample: dict[str, Any] = {"index": index, "accept_ms": (accepted - started) * 1000}
                deadline = started + args.timeout
                while time.perf_counter() < deadline:
                    result = await client.get(
                        f"/v1/canonical-logs/{quote(canonical.log_id, safe='')}"
                    )
                    if result.status_code == 200:
                        sample.setdefault(
                            "canonical_visible_ms", (time.perf_counter() - started) * 1000
                        )
                    jobs = await client.get(response.json()["status_url"])
                    status = jobs.json()["status"]
                    if status in ("failed", "dead_letter"):
                        sample["error"] = jobs.json().get("error")
                        break
                    incidents = (
                        await client.get("/v1/incidents", params={"robot_id": env.robot_id})
                    ).json()["items"]
                    for item in incidents:
                        incident = item["incident"]
                        evidence = (
                            await client.get(
                                f"/v1/incidents/{quote(incident['incident_id'], safe='')}/evidence"
                            )
                        ).json()
                        if canonical.log_id not in {
                            log["log_id"] for log in evidence["canonical_logs"]
                        }:
                            continue
                        sample.setdefault("rule_visible_ms", (time.perf_counter() - started) * 1000)
                        diagnosis = incident.get("diagnosis_status")
                        if diagnosis in ("succeeded", "fallback", "failed") or (
                            diagnosis is None and status == "succeeded"
                        ):
                            sample.setdefault(
                                "diagnosis_complete_ms", (time.perf_counter() - started) * 1000
                            )
                    if status == "succeeded" and (
                        "diagnosis_complete_ms" in sample or not incidents
                    ):
                        break
                    await asyncio.sleep(args.poll)
                else:
                    sample["error"] = "milestone timeout"
                results.append(sample)

        started = time.perf_counter()
        await asyncio.gather(*(submit(i, row) for i, row in enumerate(rows)))
        elapsed = time.perf_counter() - started
        metrics_after = (await client.get("/v1/metrics/summary")).json()
    summaries = {}
    for name in ("accept_ms", "canonical_visible_ms", "rule_visible_ms", "diagnosis_complete_ms"):
        values = [row[name] for row in results if name in row]
        summaries[name] = {
            "count": len(values),
            "p50": percentile(values, 0.5),
            "p95": percentile(values, 0.95),
            "p99": percentile(values, 0.99),
        }
    return {
        "run_id": run_id,
        "dataset_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "limit": args.limit,
        "concurrency": args.concurrency,
        "poll_seconds": args.poll,
        "elapsed_seconds": elapsed,
        "completed_samples_per_second": len(results) / elapsed,
        "milestones": summaries,
        "metrics_before": metrics_before,
        "metrics_after": metrics_after,
        "samples": sorted(results, key=lambda row: row["index"]),
        "environment_note": args.environment_note,
        "limitations": (
            "HTTP observation includes polling delay/load. Use identical clean databases, "
            "resources and model configuration. No CPU/RSS measurement is inferred."
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--poll", type=float, default=0.1)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--run-id")
    parser.add_argument("--environment-note", required=True)
    args = parser.parse_args()
    if min(args.limit, args.concurrency, args.poll, args.timeout) <= 0:
        parser.error("limits and durations must be positive")
    result = asyncio.run(benchmark(args))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
