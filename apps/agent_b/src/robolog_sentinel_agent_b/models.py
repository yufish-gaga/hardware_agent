"""Validated Agent B input and model-output boundaries."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from robolog_sentinel_knowledge.models import KnowledgeChunk
from robolog_sentinel_schemas import CandidateEvent, CanonicalLog, Severity
from robolog_sentinel_schemas.models import Conflict, Identifier, RootCause, Sha256


class AgentBModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidencePack(AgentBModel):
    candidate_events: list[CandidateEvent] = Field(min_length=1, max_length=200)
    canonical_logs: list[CanonicalLog] = Field(default_factory=list, max_length=200)
    knowledge_chunks: list[KnowledgeChunk] = Field(default_factory=list, max_length=20)
    retrieval_reason: str | None = None
    exclude_incident_ids: list[str] = Field(default_factory=list)
    knowledge_cutoff: datetime | None = None

    @model_validator(mode="after")
    def same_scope(self) -> EvidencePack:
        scope = {(event.tenant_id, event.robot_id) for event in self.candidate_events}
        if len(scope) != 1 or any(
            (log.tenant_id, log.robot_id) not in scope for log in self.canonical_logs
        ):
            raise ValueError("evidence must belong to one tenant and robot")
        return self


class KnowledgeCitation(AgentBModel):
    chunk_id: Identifier
    content_hash: Sha256
    quote: str = Field(min_length=1, max_length=1000)


class ActionProposal(AgentBModel):
    code: Identifier
    component_id: Identifier | None = None


class AgentBConclusion(AgentBModel):
    title: str = Field(min_length=1, max_length=300)
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    root_causes: list[RootCause] = Field(min_length=1, max_length=3)
    conflicts: list[Conflict] = Field(default_factory=list)
    knowledge_citations: list[KnowledgeCitation] = Field(default_factory=list, max_length=20)
    structured_actions: list[ActionProposal] = Field(default_factory=list, max_length=10)
    recommended_actions: list[str] = Field(default_factory=list, max_length=10)
