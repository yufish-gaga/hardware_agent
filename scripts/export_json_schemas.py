"""Export reviewable JSON Schema files for all cross-component contracts."""

import json
from pathlib import Path

from robolog_sentinel_agent_a.models import AgentAReport, GeneratedParserSpec
from robolog_sentinel_agent_b.models import AgentBConclusion, EvidencePack
from robolog_sentinel_control_api.contracts import (
    DashboardMetrics,
    KnowledgeDocumentFileUpload,
    PipelineHealth,
    VendorDocumentFileUpload,
)
from robolog_sentinel_knowledge.models import KnowledgeChunk, KnowledgeDocument
from robolog_sentinel_schemas import (
    CandidateEvent,
    CanonicalLog,
    Incident,
    ParserSpec,
    RawLogEnvelope,
)


def main() -> None:
    output = Path("docs/contracts/json-schema")
    output.mkdir(parents=True, exist_ok=True)
    for model in (
        RawLogEnvelope,
        CanonicalLog,
        CandidateEvent,
        Incident,
        ParserSpec,
        AgentAReport,
        GeneratedParserSpec,
        VendorDocumentFileUpload,
        KnowledgeDocumentFileUpload,
        EvidencePack,
        AgentBConclusion,
        KnowledgeDocument,
        KnowledgeChunk,
        DashboardMetrics,
        PipelineHealth,
    ):
        path = output / f"{model.__name__}.schema.json"
        path.write_text(
            json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
