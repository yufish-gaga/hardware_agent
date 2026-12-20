"""Durable model consumer; never holds a robot lock during model or retrieval I/O."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import suppress
from typing import Protocol

from opentelemetry.propagate import extract

from robolog_sentinel_agent_b import AgentBService, EvidencePack
from robolog_sentinel_control_api.db import DiagnosisJob, utc_now
from robolog_sentinel_control_api.repository import (
    LeaseLostError,
    LogRepository,
    canonical_request_hash,
)
from robolog_sentinel_observability import (
    diagnosis_duration,
    diagnosis_queue_depth,
    diagnosis_runs,
    model_call_identity,
    tracer,
)

logger = logging.getLogger(__name__)


class KnowledgeRetriever(Protocol):
    async def augment(self, evidence: EvidencePack) -> EvidencePack: ...


class DiagnosisWorker:
    def __init__(
        self,
        repository: LogRepository,
        *,
        agent_b: AgentBService | None = None,
        retriever: KnowledgeRetriever | None = None,
        poll_seconds: float = 0.25,
        lease_seconds: float = 90,
        max_attempts: int = 3,
        worker_id: str | None = None,
    ) -> None:
        if min(poll_seconds, lease_seconds, max_attempts) <= 0:
            raise ValueError("diagnosis worker durations and attempts must be positive")
        self.repository = repository
        self.agent_b = agent_b or AgentBService()
        self.retriever = retriever
        self.poll_seconds = poll_seconds
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.worker_id = worker_id or f"diagnosis-{uuid.uuid4()}"
        self._task: asyncio.Task[None] | None = None
        self._started_at = utc_now()
        self._last_heartbeat = 0.0

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run_forever())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def run_forever(self) -> None:
        while True:
            try:
                if time.monotonic() - self._last_heartbeat >= 5:
                    await self.repository.heartbeat(self.worker_id, started_at=self._started_at)
                    counts = await self.repository.diagnosis_queue_summary()
                    for status in ("pending", "running", "succeeded", "fallback", "failed"):
                        diagnosis_queue_depth.set(counts.get(status, 0), {"status": status})
                    self._last_heartbeat = time.monotonic()
                processed = await self.drain_once()
            except Exception:
                logger.exception("diagnosis poll failed")
                processed = 0
            if not processed:
                await asyncio.sleep(self.poll_seconds)

    async def _renew(self, job: DiagnosisJob) -> None:
        while True:
            await asyncio.sleep(min(5.0, max(0.1, self.lease_seconds / 3)))
            try:
                renewed = await self.repository.renew_diagnosis(
                    job.job_id,
                    worker_id=self.worker_id,
                    generation=job.attempts,
                    lease_seconds=self.lease_seconds,
                )
                await self.repository.heartbeat(self.worker_id, started_at=self._started_at)
                if not renewed:
                    return
            except Exception:
                logger.exception("diagnosis lease renewal failed")

    async def drain_once(self, *, job_id: str | None = None) -> int:
        job = await self.repository.claim_diagnosis(
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
            max_attempts=self.max_attempts,
            job_id=job_id,
        )
        if job is None:
            return 0
        renewer = asyncio.create_task(self._renew(job))
        identity = model_call_identity.set(f"{job.job_id}:{job.attempts}")
        started = time.perf_counter()
        outcome = "failed"
        try:
            with tracer.start_as_current_span(
                "diagnosis.process",
                context=extract(job.trace_context),
                attributes={
                    "robolog.diagnosis.job_id": job.job_id,
                    "robolog.evidence.version": job.evidence_version,
                },
            ):
                if canonical_request_hash(job.evidence) != job.evidence_hash:
                    raise ValueError("diagnosis evidence hash mismatch")
                pack = EvidencePack.model_validate(job.evidence)
                if self.retriever is not None:
                    try:
                        pack = await self.retriever.augment(pack)
                    except Exception as exc:
                        logger.exception("knowledge retrieval failed; using event evidence")
                        pack = pack.model_copy(
                            update={
                                "retrieval_reason": f"retrieval unavailable: {type(exc).__name__}"
                            }
                        )
                else:
                    pack = pack.model_copy(
                        update={"retrieval_reason": "knowledge retrieval disabled"}
                    )
                incident = await self.agent_b.analyze(pack, incident_id=job.incident_id)
                fresh = await self.repository.finish_diagnosis(
                    job.job_id,
                    incident,
                    worker_id=self.worker_id,
                    generation=job.attempts,
                )
                outcome = incident.diagnosis_status if fresh else "stale"
        except LeaseLostError:
            outcome = "lease_lost"
            logger.warning("discarding expired diagnosis %s", job.job_id)
        except Exception as exc:
            logger.exception("diagnosis failed")
            try:
                await self.repository.fail_diagnosis(
                    job.job_id,
                    worker_id=self.worker_id,
                    generation=job.attempts,
                    error=type(exc).__name__,
                    max_attempts=self.max_attempts,
                )
            except LeaseLostError:
                logger.warning("discarding expired diagnosis failure %s", job.job_id)
        finally:
            model_call_identity.reset(identity)
            diagnosis_runs.add(1, {"outcome": outcome})
            diagnosis_duration.record((time.perf_counter() - started) * 1000, {"outcome": outcome})
            renewer.cancel()
            with suppress(asyncio.CancelledError):
                await renewer
        return 1
