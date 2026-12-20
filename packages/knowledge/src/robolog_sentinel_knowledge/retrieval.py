"""Fault queries from events; raw log bodies are never embedded."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Literal, Protocol

from robolog_sentinel_observability import knowledge_duration, knowledge_retrievals, tracer

from .chunking import ERROR_PATTERN
from .indexing import Embedder
from .models import KnowledgeChunk
from .repository import KnowledgeRepository

if TYPE_CHECKING:
    from robolog_sentinel_agent_b import EvidencePack


FAULT_DESCRIPTIONS = {
    "motor_stall": "电机 堵转 机械阻塞 低转速 高电流",
    "motor_overheat": "电机 过热 温度保护 负载 散热 轴承",
    "imu_drift": "惯性传感器 IMU 漂移 校准 温度 安装",
    "imu_impact": "惯性传感器 IMU 冲击 碰撞",
    "abnormal_vibration": "异常振动 驱动路径 安装",
    "camera_frame_drop": "相机 丢帧 帧率 链路 处理负载",
    "clock_rollback": "设备时钟 回退 乱序",
    "sequence_gap": "遥测序号 丢失 补传",
}


class Reranker(Protocol):
    async def rerank(self, query: str, chunks: list[KnowledgeChunk]) -> list[KnowledgeChunk]: ...


class KnowledgeRetriever:
    def __init__(
        self,
        repository: KnowledgeRepository,
        embedding: Embedder | None = None,
        *,
        reranker: Reranker | None = None,
        vector_search: Literal["exact", "hnsw"] = "exact",
    ) -> None:
        self.repository = repository
        self.embedding = embedding
        self.reranker = reranker
        self.vector_search = vector_search

    async def augment(self, evidence: EvidencePack) -> EvidencePack:
        started = time.perf_counter()
        descriptions = [
            f"{item.event_type} {FAULT_DESCRIPTIONS.get(item.event_type, '')} "
            f"{item.component_ids} {item.anomaly_score}"
            for item in evidence.candidate_events
        ]
        codes = {
            match
            for log in evidence.canonical_logs
            for match in ERROR_PATTERN.findall(str(log.attributes.get("error_code", "")))
        }
        query = " ".join([*sorted(codes), *descriptions])[:350]
        vector = None
        reason = None
        if self.embedding is not None:
            try:
                vector = (await self.embedding.encode([query], query=True))[0]
            except Exception as exc:
                reason = (
                    f"embedding unavailable; exact-code + lexical retrieval: {type(exc).__name__}"
                )
        else:
            reason = "embedding disabled; exact-code + lexical retrieval"
        with tracer.start_as_current_span("knowledge.retrieve") as span:
            chunks = await self.repository.retrieve(
                logs=evidence.canonical_logs,
                error_codes=codes,
                vector=vector,
                exclude_incident_ids=set(evidence.exclude_incident_ids),
                approved_before=evidence.knowledge_cutoff,
                query_text=query,
                vector_search=self.vector_search,
                top_k=20 if self.reranker else 5,
            )
            if self.reranker is not None and chunks:
                try:
                    ranked = await self.reranker.rerank(query, chunks)
                    if len(ranked) != len(chunks) or {chunk.chunk_id for chunk in ranked} != {
                        chunk.chunk_id for chunk in chunks
                    }:
                        raise ValueError("reranker changed the candidate identities")
                    chunks = ranked
                except Exception as exc:
                    reason = (
                        reason + "; " if reason else ""
                    ) + f"reranker unavailable: {type(exc).__name__}"
            chunks = chunks[:5]
            knowledge_retrievals.add(
                1, {"outcome": "hit" if chunks else "miss", "mode": "hybrid" if vector else "exact"}
            )
            knowledge_duration.record((time.perf_counter() - started) * 1000)
            span.set_attribute("robolog.knowledge.hits", len(chunks))
            if not chunks:
                reason = (
                    "no applicable knowledge"
                    if reason is None
                    else reason + "; no applicable knowledge"
                )
            return evidence.model_copy(
                update={"knowledge_chunks": chunks, "retrieval_reason": reason}
            )
