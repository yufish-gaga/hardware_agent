"""Source-traceable retrieval and optional rules/LLM/RAG ablation on held-out queries."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import platform
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from robolog_sentinel_agent_b import AgentBService, EvidencePack, OpenAICompatibleIncidentGenerator
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import Database
from robolog_sentinel_correlation import EventCorrelator
from robolog_sentinel_detectors import DetectorEngine
from robolog_sentinel_knowledge.embedding import INDEX_VERSION, MODEL, REVISION, BGEEmbedding
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_knowledge.reranking import RERANKER_MODEL, RERANKER_REVISION, BGEReranker
from robolog_sentinel_knowledge.retrieval import KnowledgeRetriever
from robolog_sentinel_model_gateway import ModelGateway
from robolog_sentinel_operator_sdk import ParserInterpreter, builtin_parser_specs, matcher_accepts
from robolog_sentinel_schemas import CanonicalLog, RawLogEnvelope, payload_sha256


def case_pack(case: dict[str, Any]) -> EvidencePack:
    hardware = case["hardware_type"]
    payload = case["payload"]
    wire: str | dict[str, Any] = payload
    if case["vendor"] == "nebula":
        wire = "|".join(f"{key}={value}" for key, value in payload.items())
    now = datetime(2026, 10, 12, tzinfo=UTC)
    env = RawLogEnvelope(
        raw_log_id=f"raw-{case['case_id']}",
        tenant_id="tenant_demo",
        robot_id=f"robot-{case['case_id']}",
        component_id=f"component-{case['case_id']}",
        hardware_type=hardware,
        vendor=case["vendor"],
        model=case["model"],
        firmware=case["firmware"],
        event_time=now,
        observed_time=now,
        sequence_no=1,
        content_type="text/plain" if isinstance(wire, str) else "application/json",
        payload=wire,
        raw_hash=payload_sha256(wire),
        correlation_id=f"eval-{case['case_id']}",
    )
    spec = next((spec for spec in builtin_parser_specs() if matcher_accepts(spec, env)), None)
    if spec is not None:
        log = ParserInterpreter().parse(spec, env)
    else:
        # Retrieval-only negative case: identity is unsupported by the parser registry.
        log = CanonicalLog(
            log_id=f"log-{case['case_id']}",
            raw_log_id=env.raw_log_id,
            tenant_id=env.tenant_id,
            robot_id=env.robot_id,
            component_id=env.component_id,
            hardware_type=hardware,
            vendor=env.vendor,
            model=env.model,
            firmware=env.firmware,
            event_time=now,
            observed_time=now,
            sequence_no=1,
            severity="error",
            body="unsupported identity",
            attributes=payload,
            raw_hash=env.raw_hash,
            operator_id="eval-fixture",
            operator_version="1.0.0",
            parse_status="success",
        )
    events = DetectorEngine().detect(log)
    return EvidencePack(
        candidate_events=events, canonical_logs=[log], exclude_incident_ids=[case["case_id"]]
    )


async def evaluate(args: argparse.Namespace) -> dict[str, Any]:
    settings = Settings.from_env()
    db = Database(settings.database_url)
    gateway = None
    embedding = None if args.exact_only else BGEEmbedding()
    reranker = BGEReranker() if args.reranker else None
    usage: list[dict[str, Any]] = []

    async def record_usage(**values: Any) -> None:
        usage.append(values)

    try:
        if args.ablation:
            if not (settings.model_base_url and settings.model_api_key and settings.model_name):
                raise ValueError("ablation requires the existing model configuration")
            gateway = ModelGateway(
                base_url=settings.model_base_url,
                api_key=settings.model_api_key,
                model=settings.model_name,
                timeout_seconds=settings.model_timeout_seconds,
            )
        generator = (
            OpenAICompatibleIncidentGenerator(
                base_url=gateway.base_url,
                api_key=gateway.api_key,
                model=gateway.model,
                gateway=gateway,
                usage_recorder=record_usage,
                input_cost_per_million=settings.model_input_cost_per_million,
                output_cost_per_million=settings.model_output_cost_per_million,
            )
            if gateway
            else None
        )
        agent = AgentBService(generator, model_name=gateway.model if gateway else None)
        knowledge = KnowledgeRepository(db.sessions)
        retriever = KnowledgeRetriever(
            knowledge, embedding, reranker=reranker, vector_search=args.vector_search
        )
        results = []
        cases_path = Path(args.cases)
        for case in json.loads(cases_path.read_text()):
            if case.get("split") != "holdout":
                raise ValueError("evaluation accepts only held-out cases")
            pack = case_pack(case)
            started = time.perf_counter()
            augmented = await retriever.augment(pack)
            retrieved = [(chunk.source, chunk.start_line) for chunk in augmented.knowledge_chunks]
            expected = {tuple(item) for item in case["expected_chunks"]}
            hits = expected & set(retrieved)
            ranks = [rank for rank, key in enumerate(retrieved, 1) if key in expected]
            rule = EventCorrelator().build_incident(
                pack.candidate_events, canonical_logs=pack.canonical_logs
            )
            result: dict[str, Any] = {
                "case_id": case["case_id"],
                "family": case["family"],
                "expected_chunks": case["expected_chunks"],
                "retrieved_chunks": retrieved,
                "recall_at_5": len(hits) / len(expected) if expected else None,
                "reciprocal_rank": 1 / min(ranks) if ranks else 0,
                "no_answer_correct": not retrieved if not expected else None,
                "retrieval_reason": augmented.retrieval_reason,
                "retrieval_ms": (time.perf_counter() - started) * 1000,
                "rules": {"top1_correct": rule.root_causes[0].code == case["expected_root_cause"]},
            }
            if gateway:
                for name, evidence in [("llm", pack), ("rag", augmented)]:
                    call_started = time.perf_counter()
                    incident = await agent.analyze(evidence)
                    result[name] = {
                        "top1_correct": incident.root_causes[0].code == case["expected_root_cause"],
                        "top3_correct": case["expected_root_cause"]
                        in [cause.code for cause in incident.root_causes[:3]],
                        "status": incident.diagnosis_status,
                        "citations": len(incident.knowledge_refs),
                        "latency_ms": (time.perf_counter() - call_started) * 1000,
                    }
            results.append(result)
        positive = [row for row in results if row["recall_at_5"] is not None]
        documents = await knowledge.list_documents("tenant_demo")
        return {
            "created_at": datetime.now(UTC).isoformat(),
            "python": platform.python_version(),
            "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
            "embedding": {
                "model": MODEL,
                "revision": REVISION,
                "index_version": INDEX_VERSION,
                "mode": "exact-only" if args.exact_only else "hybrid",
            },
            "vector_search": args.vector_search,
            "reranker": {"model": RERANKER_MODEL, "revision": RERANKER_REVISION}
            if reranker
            else None,
            "prompt_version": "2.0.0",
            "model": gateway.model if gateway else None,
            "ablation": "completed"
            if gateway
            else "not run; pass --ablation with model configuration",
            "knowledge": [
                {
                    "document_id": row.document_id,
                    "content_hash": row.content_hash,
                    "review_status": row.review_status,
                    "active_index": row.active_index_version,
                }
                for row in documents
            ],
            "recall_at_5": sum(row["recall_at_5"] for row in positive) / len(positive)
            if positive
            else 0,
            "mrr": sum(row["reciprocal_rank"] for row in positive) / len(positive)
            if positive
            else 0,
            "cases": results,
            "usage": usage,
            "limitations": (
                "Small synthetic demo holdout; scores do not establish real hardware accuracy."
            ),
        }
    finally:
        if gateway:
            await gateway.close()
        if embedding:
            embedding.close()
        if reranker:
            reranker.close()
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--exact-only", action="store_true")
    parser.add_argument("--ablation", action="store_true")
    parser.add_argument("--reranker", action="store_true")
    parser.add_argument("--vector-search", choices=["exact", "hnsw"], default="exact")
    args = parser.parse_args()
    result = asyncio.run(evaluate(args))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
