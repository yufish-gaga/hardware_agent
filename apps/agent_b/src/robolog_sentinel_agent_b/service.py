"""LangGraph Agent B with citation validation and deterministic fallback."""

from __future__ import annotations

import hashlib
import logging
import uuid
from typing import Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from robolog_sentinel_correlation import EventCorrelator
from robolog_sentinel_knowledge.embedding import INDEX_VERSION, MODEL, REVISION
from robolog_sentinel_knowledge.models import KnowledgeDocument, document_applies
from robolog_sentinel_observability import agent_runs, tracer
from robolog_sentinel_schemas import Incident
from robolog_sentinel_schemas.models import DiagnosticAction

from .generator import IncidentGenerator
from .models import AgentBConclusion, EvidencePack

logger = logging.getLogger(__name__)
PROMPT_VERSION = "2.0.0"
ACTION_TEXT = {
    "inspect_drive": "检查驱动通路、机械阻塞和电机连接",
    "inspect_cooling": "检查电机散热、负载和轴承",
    "inspect_imu": "检查 IMU 安装、温度条件与校准记录",
    "inspect_camera": "检查相机链路和处理负载",
    "manual_review": "由操作员复核诊断与处置方案",
}


class AgentBState(TypedDict, total=False):
    evidence: dict[str, Any]
    conclusion: dict[str, Any]
    incident: dict[str, Any]
    error: str
    run_id: str
    incident_id: str


class AgentBService:
    """Run model reasoning off the hot path and fail closed to rules."""

    def __init__(
        self,
        generator: IncidentGenerator | None = None,
        *,
        model_name: str | None = None,
        correlator: EventCorrelator | None = None,
    ) -> None:
        self._generator = generator
        self._model_name = model_name
        self._correlator = correlator or EventCorrelator()
        self._graph = self._build_graph()

    def _build_graph(self) -> CompiledStateGraph[Any, Any]:
        builder = StateGraph(AgentBState)
        builder.add_node("analyze", self._analyze)
        builder.add_node("validate", self._validate)
        builder.add_node("model_incident", self._model_incident)
        builder.add_node("fallback", self._fallback)
        builder.add_edge(START, "analyze")
        builder.add_conditional_edges(
            "analyze", self._after_analyze, {"validate": "validate", "fallback": "fallback"}
        )
        builder.add_conditional_edges(
            "validate",
            self._after_validate,
            {"model_incident": "model_incident", "fallback": "fallback"},
        )
        builder.add_edge("model_incident", END)
        builder.add_edge("fallback", END)
        return builder.compile()

    async def _analyze(self, state: AgentBState) -> AgentBState:
        if self._generator is None:
            return {"error": "model is not configured"}
        try:
            conclusion = await self._generator.generate(
                EvidencePack.model_validate(state["evidence"])
            )
        except Exception as exc:
            return {"error": f"model generation failed: {type(exc).__name__}"}
        return {"conclusion": conclusion.model_dump(mode="json"), "error": ""}

    @staticmethod
    async def _after_analyze(state: AgentBState) -> str:
        return "fallback" if state.get("error") else "validate"

    @staticmethod
    async def _validate(state: AgentBState) -> AgentBState:
        pack = EvidencePack.model_validate(state["evidence"])
        conclusion = AgentBConclusion.model_validate(state["conclusion"])
        known_events = {item.event_id: item for item in pack.candidate_events}
        known_evidence = set(known_events) | {item.log_id for item in pack.canonical_logs}
        if any(
            not set(cause.evidence_event_ids) <= set(known_events)
            or cause.component_id
            not in {
                component_id
                for event_id in cause.evidence_event_ids
                for component_id in known_events[event_id].component_ids
            }
            for cause in conclusion.root_causes
        ) or any(
            not set(conflict.evidence_ids) <= known_evidence for conflict in conclusion.conflicts
        ):
            return {"error": "model conclusion cites evidence outside the Evidence Pack"}
        chunks = {item.chunk_id: item for item in pack.knowledge_chunks}
        for citation in conclusion.knowledge_citations:
            chunk = chunks.get(citation.chunk_id)
            if chunk is None:
                return {"error": "unknown knowledge citation"}
            scope = KnowledgeDocument(
                tenant_id=chunk.tenant_id,
                source=chunk.source,
                source_version=chunk.source_version,
                content=chunk.content,
                vendor=chunk.vendor,
                hardware_type=chunk.hardware_type,
                model=chunk.model,
                firmware=chunk.firmware,
            )
            if (
                citation.content_hash != chunk.content_hash
                or hashlib.sha256(chunk.content.encode()).hexdigest() != chunk.content_hash
                or citation.quote not in chunk.content
                or not any(document_applies(scope, log) for log in pack.canonical_logs)
                or chunk.source_incident_id in pack.exclude_incident_ids
                or (pack.knowledge_cutoff is not None and chunk.approved_at > pack.knowledge_cutoff)
                or (chunk.embedding_model, chunk.embedding_revision, chunk.index_version)
                != (MODEL, REVISION, INDEX_VERSION)
            ):
                return {"error": "invalid knowledge content, version or applicability"}
        return {"error": ""}

    @staticmethod
    async def _after_validate(state: AgentBState) -> str:
        return "fallback" if state.get("error") else "model_incident"

    async def _model_incident(self, state: AgentBState) -> AgentBState:
        pack = EvidencePack.model_validate(state["evidence"])
        conclusion = AgentBConclusion.model_validate(state["conclusion"])
        base = self._correlator.build_incident(
            pack.candidate_events,
            incident_id=state.get("incident_id") or None,
            prompt_version=PROMPT_VERSION,
            model_name=self._model_name,
            graph_run_id=state["run_id"],
            canonical_logs=pack.canonical_logs,
        )
        chunks = {item.chunk_id: item for item in pack.knowledge_chunks}
        references = [
            chunks[cite.chunk_id].reference(cite.quote) for cite in conclusion.knowledge_citations
        ]
        coverage = len(
            {eid for cause in conclusion.root_causes for eid in cause.evidence_event_ids}
        ) / len(pack.candidate_events)
        knowledge_score = (
            (
                sum(chunks[cite.chunk_id].relevance for cite in conclusion.knowledge_citations)
                / len(references)
            )
            if references
            else 0
        )
        # Policy score is an uncalibrated ranking, never a probability of correctness.
        score = max(
            0.0,
            min(1.0, 0.65 * coverage + 0.35 * knowledge_score - 0.15 * len(conclusion.conflicts)),
        )
        components = {
            component for event in pack.candidate_events for component in event.component_ids
        }
        actions = []
        review = bool(conclusion.recommended_actions) or score < 0.65
        for proposal in conclusion.structured_actions:
            if proposal.code not in ACTION_TEXT or (
                proposal.component_id is not None and proposal.component_id not in components
            ):
                review = True
                continue
            actions.append(DiagnosticAction.model_validate(proposal.model_dump()))
        if not actions:
            actions = [DiagnosticAction(code="manual_review")]
            review = True
        incident = base.model_copy(
            update={
                "title": conclusion.title,
                "severity": conclusion.severity,
                "confidence": score,
                "decision_score": score,
                "model_confidence": conclusion.confidence,
                "root_causes": conclusion.root_causes,
                "conflicts": conclusion.conflicts,
                "recommended_actions": [ACTION_TEXT[action.code] for action in actions],
                "structured_actions": actions,
                "review_required": review,
                "knowledge_refs": references,
                "diagnosis_status": "succeeded",
                "retrieval_reason": pack.retrieval_reason
                or (None if references else "no cited applicable knowledge"),
                "lineage": base.lineage.model_copy(update={"decision_policy_version": "2.0.0"}),
            }
        )
        return {"incident": incident.model_dump(mode="json")}

    async def _fallback(self, state: AgentBState) -> AgentBState:
        pack = EvidencePack.model_validate(state["evidence"])
        incident = self._correlator.build_incident(
            pack.candidate_events,
            incident_id=state.get("incident_id") or None,
            graph_run_id=state["run_id"],
            canonical_logs=pack.canonical_logs,
        )
        incident = incident.model_copy(
            update={
                "diagnosis_status": "fallback",
                "fallback_reason": state.get("error"),
                "retrieval_reason": pack.retrieval_reason or "no applicable knowledge",
            }
        )
        return {"incident": incident.model_dump(mode="json")}

    async def analyze(
        self,
        evidence: EvidencePack,
        *,
        incident_id: str | None = None,
    ) -> Incident:
        run_id = str(uuid.uuid4())
        with tracer.start_as_current_span(
            "agent_b.graph",
            attributes={
                "robolog.agent.run_id": run_id,
                "robolog.agent.candidate_event.count": len(evidence.candidate_events),
                "gen_ai.system": "openai-compatible" if self._generator else "none",
            },
        ) as span:
            result = cast(
                AgentBState,
                await self._graph.ainvoke(
                    {
                        "run_id": run_id,
                        "incident_id": incident_id or "",
                        "evidence": evidence.model_dump(mode="json"),
                    }
                ),
            )
            outcome = "fallback" if result.get("error") else "model"
            if outcome == "fallback" and self._generator is not None:
                logger.warning(
                    "Agent B model result rejected; using deterministic fallback: %s",
                    result.get("error", "unknown error"),
                    extra={"run_id": run_id},
                )
            span.set_attribute("robolog.agent.outcome", outcome)
            reason = str(result.get("error", "none")).split(":", 1)[0]
            agent_runs.add(1, {"agent": "agent_b", "outcome": outcome, "reason": reason})
        return Incident.model_validate(result["incident"])
