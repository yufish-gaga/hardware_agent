"""Verify the running Docker stack against a real OpenAI-compatible model."""

# ruff: noqa: RUF001

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from robolog_sentinel_schemas import payload_sha256


def _wait_for_worker(client: httpx.Client, timeout_seconds: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    latest: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get("/health/pipeline")
        if response.status_code == 200:
            latest = response.json()
            if latest.get("status") == "ready":
                return latest
        time.sleep(0.5)
    raise RuntimeError(f"pipeline consumers did not become ready: {latest}")


def _wait_for_job(client: httpx.Client, status_url: str, timeout_seconds: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        response = client.get(status_url)
        response.raise_for_status()
        body = response.json()
        if body["status"] in {"succeeded", "failed", "dead_letter"}:
            if body["status"] != "succeeded":
                raise RuntimeError(f"ingestion failed: {body}")
            return body
        time.sleep(0.25)
    raise RuntimeError(f"ingestion timed out: {status_url}")


def _wait_for_diagnosis(
    client: httpx.Client, robot_id: str, timeout_seconds: float = 360
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        response = client.get("/v1/incidents", params={"robot_id": robot_id})
        response.raise_for_status()
        items = response.json()["items"]
        if items:
            incident = items[0]["incident"]
            if incident.get("diagnosis_status") in {"succeeded", "fallback", "failed"}:
                return incident
        time.sleep(0.25)
    raise RuntimeError(f"diagnosis timed out for {robot_id}")


def _submit_log(
    client: httpx.Client,
    *,
    suffix: str,
    robot_id: str,
    vendor: str,
    model: str,
    payload: str | dict[str, Any],
    content_type: str,
    hardware_type: str = "motor",
) -> dict[str, Any]:
    timestamp = datetime.now(UTC).isoformat()
    body = {
        "schema_version": "1.0",
        "raw_log_id": f"raw-real-e2e-{suffix}",
        "tenant_id": "tenant_demo",
        "robot_id": robot_id,
        "component_id": f"{robot_id}-{hardware_type}-01",
        "hardware_type": hardware_type,
        "vendor": vendor,
        "model": model,
        "firmware": "1.0.0" if vendor != "aurora" else "1.2.0",
        "event_time": timestamp,
        "observed_time": timestamp,
        "sequence_no": 1,
        "content_type": content_type,
        "payload": payload,
        "correlation_id": f"corr-real-e2e-{suffix}",
        "raw_hash": payload_sha256(payload),
    }
    response = client.post(
        "/v1/logs",
        headers={"Idempotency-Key": f"real-e2e-{suffix}"},
        json=body,
    )
    response.raise_for_status()
    return _wait_for_job(client, response.json()["status_url"], 120)


def _require_model_diagnosis(incident: dict[str, Any], expected: str) -> None:
    if incident.get("diagnosis_status") != "succeeded" or not incident["lineage"].get("model_name"):
        raise RuntimeError("Agent B fell back instead of completing a real-model diagnosis")
    if not incident.get("root_causes") or incident["root_causes"][0]["code"] != expected:
        raise RuntimeError(f"Agent B did not identify the labeled root cause {expected}")


def _verify_parser_output(
    client: httpx.Client, robot_id: str, spec: dict[str, Any]
) -> dict[str, Any]:
    response = client.get("/v1/canonical-logs", params={"robot_id": robot_id})
    response.raise_for_status()
    items = response.json()["items"]
    if len(items) != 1:
        raise RuntimeError("the generated parser did not persist exactly one canonical log")
    log = items[0]["canonical"]
    if (
        log["operator_id"] != spec["metadata"]["parser_id"]
        or log["operator_version"] != spec["metadata"]["version"]
        or log["parse_status"] != "success"
        or log["attributes"].get("rpm") != 875
        or log["attributes"].get("status") != "RUNNING"
    ):
        raise RuntimeError("the activated parser did not correctly parse the held-out sample")
    return log


def _verify_feedback_rag(
    client: httpx.Client, incident: dict[str, Any], run_id: str
) -> dict[str, Any]:
    incident_id = incident["incident_id"]
    feedback = client.post(
        f"/v1/incidents/{incident_id}/feedback",
        json={
            "verdict": "root_cause_corrected",
            "actor_id": "real-e2e-reviewer",
            "corrected_root_cause": "MOTOR_STALL",
            "note": (
                "人工审核的演示案例 E_STALL：电机低转速且高电流，检查机械阻塞与驱动路径；"
                "禁止自动操作设备。"
            ),
        },
    )
    feedback.raise_for_status()
    response = client.get("/v1/knowledge/documents")
    response.raise_for_status()
    docs = [
        row for row in response.json() if row["document"].get("source_incident_id") == incident_id
    ]
    if not docs:
        raise RuntimeError("feedback did not create pending knowledge")
    for row in docs:
        if row["review_status"] != "pending":
            raise RuntimeError("feedback knowledge bypassed pending review")
        review = client.post(
            f"/v1/knowledge/documents/{row['document_id']}/review",
            json={"approved": True, "actor_id": "real-e2e-reviewer"},
        )
        review.raise_for_status()
    deadline = time.monotonic() + 360
    indexed: dict[str, Any] = {}
    while time.monotonic() < deadline:
        for row in docs:
            current = client.get(f"/v1/knowledge/documents/{row['document_id']}")
            current.raise_for_status()
            state = current.json()
            index_job = state.get("index_job") or {}
            if index_job.get("status") == "failed":
                raise RuntimeError(f"knowledge indexing failed: {state['index_job'].get('error')}")
            if state.get("active_index_version") and index_job.get("status") == "succeeded":
                indexed[row["document_id"]] = state
        if len(indexed) == len(docs):
            break
        time.sleep(1)
    if len(indexed) != len(docs):
        raise RuntimeError("reviewed feedback knowledge was not indexed")
    robot = f"robot-rag-feedback-{run_id}"
    _submit_log(
        client,
        suffix=f"rag-feedback-{run_id}",
        robot_id=robot,
        vendor="aurora",
        model="AR-M1",
        payload={
            "rpm": 10,
            "current_a": 13,
            "temperature_c": 65,
            "status": "STALLED",
            "error_code": "E_STALL",
        },
        content_type="application/json",
    )
    independent = _wait_for_diagnosis(client, robot, 360)
    _require_model_diagnosis(independent, "MOTOR_STALL")
    references = independent.get("knowledge_refs", [])
    cited = [item for item in references if item["document_id"] in indexed]
    if not cited:
        raise RuntimeError("real model did not cite the reviewed feedback knowledge")
    if independent["incident_id"] == incident_id:
        raise RuntimeError("RAG verification reused its source incident")
    return {
        "source_incident_id": incident_id,
        "target_incident_id": independent["incident_id"],
        "reviewed_document_ids": list(indexed),
        "knowledge_refs": cited,
        "diagnosis_status": independent["diagnosis_status"],
        "model_name": independent["lineage"]["model_name"],
        "expected_root_cause": "MOTOR_STALL",
        "predicted_root_cause": independent["root_causes"][0]["code"],
    }


def verify(base_url: str, output_root: Path, *, rag: bool = False) -> Path:
    run_id = str(time.time_ns())
    robot_id = f"robot-real-e2e-{run_id}"
    vendor = f"verifyvendor{run_id}"
    started = time.perf_counter()
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=90) as client:
        pipeline = client.get("/health/pipeline")
        if pipeline.status_code not in {200, 503}:
            pipeline.raise_for_status()
        capabilities = pipeline.json()
        if not capabilities.get("model_configured"):
            raise RuntimeError(
                "configure ROBOLOG_MODEL_BASE_URL/API_KEY/NAME before real-model verification"
            )
        if rag and not capabilities.get("rag_enabled"):
            raise RuntimeError(
                "real RAG verification requires ROBOLOG_RAG_ENABLED=true and the rag extra"
            )
        health = _wait_for_worker(client, 60)
        usage_before = client.get("/v1/metrics/summary").json()["model_usage"]

        incident_started = time.perf_counter()
        incident_job = _submit_log(
            client,
            suffix=f"incident-{run_id}",
            robot_id=robot_id,
            vendor="aurora",
            model="AR-M1",
            payload={
                "rpm": 0,
                "current_a": 18.5,
                "temperature_c": 90,
                "status": "STALLED",
                "error_code": "E_STALL",
            },
            content_type="application/json",
        )
        incidents = client.get("/v1/incidents", params={"robot_id": robot_id}).json()["items"]
        if not incidents:
            raise RuntimeError("Agent B verification did not create an incident")
        incident = _wait_for_diagnosis(client, robot_id)
        _require_model_diagnosis(incident, "MOTOR_STALL")
        evaluations = [
            {
                "case": "motor_stall",
                "expected": "MOTOR_STALL",
                "predicted": incident["root_causes"][0]["code"],
                "model_name": incident["lineage"]["model_name"],
                "latency_ms": (time.perf_counter() - incident_started) * 1_000,
            }
        ]
        extra_cases = [
            (
                "motor_overheat",
                "motor",
                "AR-M1",
                {
                    "rpm": 1200,
                    "current_a": 3.0,
                    "temperature_c": 96,
                    "status": "RUNNING",
                    "error_code": "E_OVERHEAT",
                },
                "MOTOR_OVERHEAT",
            ),
            (
                "camera_frame_drop",
                "camera",
                "AR-C1",
                {"fps": 8, "drop_rate": 0.65, "link_status": "DEGRADED"},
                "CAMERA_FRAME_DROP",
            ),
        ]
        for case_name, hardware, case_model, case_payload, expected in extra_cases:
            case_robot = f"robot-{case_name}-{run_id}"
            case_started = time.perf_counter()
            _submit_log(
                client,
                suffix=f"{case_name}-{run_id}",
                robot_id=case_robot,
                vendor="aurora",
                model=case_model,
                payload=case_payload,
                content_type="application/json",
                hardware_type=hardware,
            )
            case_incidents = client.get("/v1/incidents", params={"robot_id": case_robot}).json()[
                "items"
            ]
            if not case_incidents:
                raise RuntimeError(f"{case_name} did not create an incident")
            case_incident = _wait_for_diagnosis(client, case_robot)
            _require_model_diagnosis(case_incident, expected)
            evaluations.append(
                {
                    "case": case_name,
                    "expected": expected,
                    "predicted": case_incident["root_causes"][0]["code"],
                    "model_name": case_incident["lineage"].get("model_name"),
                    "latency_ms": (time.perf_counter() - case_started) * 1_000,
                }
            )
        document = client.post(
            "/v1/vendor-documents",
            json={
                "tenant_id": "tenant_demo",
                "filename": f"real-e2e-{run_id}.md",
                "content": (
                    "Payload is pipe-delimited text.\n"
                    "rpm is a numeric motor speed and appears as rpm=<number>.\n"
                    "status is a string and appears as status=<value>."
                ),
                "vendor": vendor,
                "hardware_type": "motor",
                "model": "VM-1",
                "firmware": "1.0.0",
                "content_type": "text/plain",
                "sample_payloads": ["rpm=1200|status=RUNNING"],
            },
        )
        document.raise_for_status()
        generated = client.post(
            "/v1/operators/generate", json={"document_id": document.json()["document_id"]}
        )
        generated.raise_for_status()
        generation = generated.json()
        if generation["status"] != "review_required" or generation["validation_errors"]:
            raise RuntimeError(f"Agent A did not produce a reviewable parser: {generation}")
        samples = generation.get("test_report", {}).get("uploaded_samples", {})
        if samples.get("total", 0) < 1 or samples.get("failed", 1) != 0:
            raise RuntimeError("Agent A did not validate the independent uploaded device sample")
        approved = client.post(
            f"/v1/operators/{generation['run_id']}/approve",
            json={"approved": True, "reviewer_id": "local-e2e", "note": "automated e2e"},
        )
        approved.raise_for_status()
        if approved.json()["status"] != "approved":
            raise RuntimeError(f"Agent A approval failed: {approved.json()}")
        spec = generation["parser_spec"]
        activated = client.post(
            f"/v1/operators/{spec['metadata']['parser_id']}/activate",
            json={"version": spec["metadata"]["version"]},
        )
        activated.raise_for_status()
        parser_robot = f"robot-parser-{run_id}"
        parser_job = _submit_log(
            client,
            suffix=f"parser-{run_id}",
            robot_id=parser_robot,
            vendor=vendor,
            model="VM-1",
            payload="rpm=875|status=RUNNING",
            content_type="text/plain",
        )
        parser_log = _verify_parser_output(client, parser_robot, spec)
        rag_result = _verify_feedback_rag(client, incident, run_id) if rag else None
        usage_after = client.get("/v1/metrics/summary").json()["model_usage"]

    report = {
        "run_id": run_id,
        "base_url": base_url,
        "duration_ms": (time.perf_counter() - started) * 1_000,
        "health": health,
        "capabilities": capabilities,
        "feedback_rag": rag_result,
        "agent_b": {
            "job": incident_job,
            "incident_id": incident["incident_id"],
            "model_name": incident["lineage"]["model_name"],
            "root_cause": incident["root_causes"][0]["code"],
            "evaluation": {
                "cases": evaluations,
                "top1_accuracy": sum(item["predicted"] == item["expected"] for item in evaluations)
                / len(evaluations),
                "fallback_rate": sum(item["model_name"] is None for item in evaluations)
                / len(evaluations),
                "p95_latency_ms": sorted(item["latency_ms"] for item in evaluations)[
                    max(0, int(len(evaluations) * 0.95 + 0.999999) - 1)
                ],
            },
        },
        "agent_a": {
            "run_id": generation["run_id"],
            "parser_id": spec["metadata"]["parser_id"],
            "version": spec["metadata"]["version"],
            "job": parser_job,
            "held_out_canonical_log": parser_log,
            "uploaded_samples": generation.get("test_report", {}).get("uploaded_samples"),
        },
        "model_usage_delta": {
            key: usage_after[key] - usage_before[key]
            for key in ("calls", "input_tokens", "output_tokens", "estimated_cost_usd")
        },
    }
    output_root.mkdir(parents=True, exist_ok=True)
    output_path = output_root / f"real-model-e2e-{run_id}.json"
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--output", type=Path, default=Path("evals/reports"))
    parser.add_argument(
        "--rag",
        action="store_true",
        help="also verify feedback/review/index/independent real-model knowledge citations",
    )
    args = parser.parse_args()
    try:
        path = verify(args.base_url, args.output, rag=args.rag)
    except Exception as exc:
        args.output.mkdir(parents=True, exist_ok=True)
        failure = args.output / f"real-model-e2e-failed-{time.time_ns()}.json"
        failure.write_text(
            json.dumps(
                {
                    "status": "failed",
                    "rag_requested": args.rag,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        print(f"real-model E2E failed; evidence: {failure}")
        raise SystemExit(1) from exc
    print(f"real-model E2E passed: {path}")


if __name__ == "__main__":
    main()
