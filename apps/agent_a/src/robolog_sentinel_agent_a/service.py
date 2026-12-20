"""Durable Agent A graph: document -> validated draft -> human review."""

from __future__ import annotations

import uuid
from typing import Any, Protocol, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from robolog_sentinel_observability import agent_runs, tracer
from robolog_sentinel_operator_sdk import ParserInterpreter, matcher_accepts, run_test_cases
from robolog_sentinel_schemas import ParserSpec

from .generator import ParserSpecGenerator
from .models import AgentAReport, FieldEvidence, GeneratedParserSpec, ReviewDecision, VendorDocument
from .retrieval import DocumentSelection, context_ranges, select_parser_context


class DraftRepository(Protocol):
    async def register_operator(
        self,
        *,
        tenant_id: str,
        spec: ParserSpec,
        review_required: bool = False,
        validation_report: dict[str, Any] | None = None,
    ) -> Any: ...

    async def review_operator(
        self, *, tenant_id: str, parser_id: str, version: str, approved: bool
    ) -> Any: ...


class AgentRunNotFoundError(LookupError):
    pass


class AgentAState(TypedDict, total=False):
    run_id: str
    document: dict[str, Any]
    candidate_spec: dict[str, Any]
    evidence: list[dict[str, Any]]
    validation_errors: list[str]
    repair_attempts: int
    max_repairs: int
    status: str
    test_report: dict[str, Any]
    parser_id: str
    version: str
    decision: dict[str, Any]
    document_hash: str
    context_mode: str
    retrieved_ranges: list[list[int]]


def _evidence_errors(
    document: VendorDocument, spec: ParserSpec, evidence: list[FieldEvidence]
) -> list[str]:
    lines = document.content.splitlines()
    errors: list[str] = []
    cited_fields = {item.field for item in evidence}
    missing = {item.target for item in spec.extractors} - cited_fields
    if missing:
        errors.append(f"extractor fields without evidence: {sorted(missing)}")
    for item in evidence:
        if item.line_end < item.line_start or item.line_end > len(lines):
            errors.append(f"invalid evidence line range for {item.field}")
            continue
        source = "\n".join(lines[item.line_start - 1 : item.line_end])
        if item.quote not in source:
            errors.append(f"evidence quote for {item.field} is not present in its line range")
    return errors


class AgentAService:
    def __init__(
        self,
        *,
        generator: ParserSpecGenerator,
        repository: DraftRepository,
        checkpointer: BaseCheckpointSaver[Any],
        max_repairs: int = 2,
    ) -> None:
        self._generator = generator
        self._repository = repository
        self._max_repairs = max_repairs
        self._graph = self._build_graph(checkpointer)

    def _build_graph(self, checkpointer: BaseCheckpointSaver[Any]) -> CompiledStateGraph[Any, Any]:
        builder = StateGraph(AgentAState)
        builder.add_node("generate", self._generate)
        builder.add_node("validate", self._validate)
        builder.add_node("repair", self._repair)
        builder.add_node("mark_failed", cast(Any, self._mark_failed))
        builder.add_node("register_draft", self._register_draft)
        builder.add_node("human_review", self._human_review)
        builder.add_edge(START, "generate")
        builder.add_edge("generate", "validate")
        builder.add_conditional_edges(
            "validate",
            self._after_validation,
            {
                "register_draft": "register_draft",
                "repair": "repair",
                "failed": "mark_failed",
            },
        )
        builder.add_edge("repair", "validate")
        builder.add_edge("mark_failed", END)
        builder.add_edge("register_draft", "human_review")
        builder.add_edge("human_review", END)
        return builder.compile(checkpointer=checkpointer)

    async def _generate(self, state: AgentAState) -> AgentAState:
        document = VendorDocument.model_validate(state["document"])
        generated = await self._generator.generate(document)
        selection = await select_parser_context(document)
        return self._generated_update(generated, status="generating", selection=selection)

    async def _repair(self, state: AgentAState) -> AgentAState:
        document = VendorDocument.model_validate(state["document"])
        generated = await self._generator.generate(
            document,
            previous_spec=state.get("candidate_spec"),
            validation_errors=state.get("validation_errors", []),
        )
        selection = await select_parser_context(
            document,
            previous_spec=state.get("candidate_spec"),
            validation_errors=state.get("validation_errors", []),
        )
        update = self._generated_update(generated, status="repairing", selection=selection)
        update["repair_attempts"] = state.get("repair_attempts", 0) + 1
        return update

    @staticmethod
    def _generated_update(
        generated: GeneratedParserSpec, *, status: str, selection: DocumentSelection
    ) -> AgentAState:
        return {
            "document_hash": selection.content_hash,
            "context_mode": selection.mode,
            "retrieved_ranges": context_ranges(selection),
            "candidate_spec": generated.parser_spec,
            "evidence": [item.model_dump(mode="json") for item in generated.evidence],
            "validation_errors": [],
            "status": status,
        }

    async def _validate(self, state: AgentAState) -> AgentAState:
        errors: list[str] = []
        try:
            spec = ParserSpec.model_validate(state["candidate_spec"])
        except ValidationError as exc:
            errors.extend(
                f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in exc.errors()
            )
            return {"validation_errors": errors, "status": "repairing"}

        document = VendorDocument.model_validate(state["document"])
        evidence = [FieldEvidence.model_validate(item) for item in state.get("evidence", [])]
        errors.extend(_evidence_errors(document, spec, evidence))
        if not matcher_accepts(spec, document):
            errors.append("ParserSpec matchers do not accept the uploaded document device identity")
        ranges = state.get("retrieved_ranges", [])
        for item in evidence:
            if ranges and not any(
                start <= item.line_start <= item.line_end <= end for start, end in ranges
            ):
                errors.append(f"evidence for {item.field} cites an omitted document range")
        report = run_test_cases(spec)
        sample_results = []
        for index, payload in enumerate(document.sample_payloads):
            parsed = ParserInterpreter().parse_payload(spec, payload)
            sample_results.append(
                {"index": index, "errors": [item.model_dump(mode="json") for item in parsed.errors]}
            )
            if parsed.errors:
                errors.append(
                    f"uploaded sample {index} failed: "
                    + "; ".join(item.message for item in parsed.errors)
                )
        report["uploaded_samples"] = {
            "total": len(sample_results),
            "failed": sum(bool(item["errors"]) for item in sample_results),
            "results": sample_results,
        }
        report["document_hash"] = state.get("document_hash")
        if int(report["failed"]) > 0:
            errors.append(f"ParserSpec self-tests failed: {report['failed']}")
        if errors:
            return {"validation_errors": errors, "test_report": report, "status": "repairing"}
        return {
            "candidate_spec": spec.model_dump(mode="json"),
            "validation_errors": [],
            "test_report": report,
            "status": "generating",
        }

    @staticmethod
    async def _after_validation(state: AgentAState) -> str:
        if not state.get("validation_errors"):
            return "register_draft"
        if state.get("repair_attempts", 0) < state.get("max_repairs", 2):
            return "repair"
        return "failed"

    async def _mark_failed(self, _state: AgentAState) -> AgentAState:
        return {"status": "failed"}

    async def _register_draft(self, state: AgentAState) -> AgentAState:
        document = VendorDocument.model_validate(state["document"])
        spec = ParserSpec.model_validate(state["candidate_spec"])
        await self._repository.register_operator(
            tenant_id=document.tenant_id,
            spec=spec,
            review_required=True,
            validation_report=state["test_report"],
        )
        return {
            "parser_id": spec.metadata.parser_id,
            "version": spec.metadata.version,
            "status": "review_required",
        }

    async def _human_review(self, state: AgentAState) -> AgentAState:
        decision_data = interrupt(
            {
                "action": "review_parser_spec",
                "parser_id": state["parser_id"],
                "version": state["version"],
                "parser_spec": state["candidate_spec"],
                "evidence": state.get("evidence", []),
                "test_report": state.get("test_report"),
            }
        )
        decision = ReviewDecision.model_validate(decision_data)
        document = VendorDocument.model_validate(state["document"])
        await self._repository.review_operator(
            tenant_id=document.tenant_id,
            parser_id=state["parser_id"],
            version=state["version"],
            approved=decision.approved,
        )
        return {
            "decision": decision.model_dump(mode="json"),
            "status": "approved" if decision.approved else "rejected",
        }

    async def start(self, document: VendorDocument, *, run_id: str | None = None) -> AgentAReport:
        if not document.sample_payloads:
            raise ValueError(
                "at least one independent uploaded sample is required before generation"
            )
        effective_run_id = run_id or str(uuid.uuid4())
        config = self._config(effective_run_id)
        with tracer.start_as_current_span(
            "agent_a.graph.start",
            attributes={
                "robolog.agent.run_id": effective_run_id,
                "robolog.document.id": document.document_id,
            },
        ) as span:
            await self._graph.ainvoke(
                {
                    "run_id": effective_run_id,
                    "document": document.model_dump(mode="json"),
                    "repair_attempts": 0,
                    "max_repairs": self._max_repairs,
                    "status": "generating",
                },
                config,
            )
            report = await self.report(effective_run_id)
            span.set_attribute("robolog.agent.outcome", report.status)
            agent_runs.add(1, {"agent": "agent_a", "outcome": report.status})
            return report

    async def resume(self, run_id: str, decision: ReviewDecision) -> AgentAReport:
        with tracer.start_as_current_span(
            "agent_a.graph.resume", attributes={"robolog.agent.run_id": run_id}
        ) as span:
            await self._require_state(run_id)
            await self._graph.ainvoke(
                Command(resume=decision.model_dump(mode="json")), self._config(run_id)
            )
            report = await self.report(run_id)
            span.set_attribute("robolog.agent.outcome", report.status)
            agent_runs.add(1, {"agent": "agent_a", "outcome": report.status})
            return report

    async def report(self, run_id: str) -> AgentAReport:
        values = await self._require_state(run_id)
        document = VendorDocument.model_validate(values["document"])
        candidate = values.get("candidate_spec")
        return AgentAReport(
            run_id=run_id,
            document_id=document.document_id,
            document_hash=values.get("document_hash"),
            source_metadata=document.source_metadata,
            context_mode=cast(Any, values.get("context_mode", "full_text")),
            retrieved_ranges=values.get("retrieved_ranges", []),
            status=cast(Any, values.get("status", "failed")),
            parser_spec=ParserSpec.model_validate(candidate)
            if candidate and not values.get("validation_errors")
            else None,
            evidence=[FieldEvidence.model_validate(item) for item in values.get("evidence", [])],
            validation_errors=values.get("validation_errors", []),
            repair_attempts=values.get("repair_attempts", 0),
            test_report=values.get("test_report"),
            decision=(
                ReviewDecision.model_validate(values["decision"])
                if values.get("decision")
                else None
            ),
        )

    async def _require_state(self, run_id: str) -> AgentAState:
        snapshot = await self._graph.aget_state(self._config(run_id))
        values = cast(AgentAState, snapshot.values)
        if values.get("run_id") != run_id:
            raise AgentRunNotFoundError(f"Agent A run {run_id!r} was not found")
        return values

    @staticmethod
    def _config(run_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": run_id}}
