"""Transactional persistence boundary shared by the API and worker."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from opentelemetry.propagate import inject
from sqlalchemy import Select, and_, case, func, or_, select, text, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.attributes import set_committed_value

from robolog_sentinel_observability import model_call_identity, model_calls, model_tokens
from robolog_sentinel_operator_sdk import builtin_parser_specs, matcher_accepts, run_test_cases
from robolog_sentinel_operator_sdk.interpreter import firmware_version_key
from robolog_sentinel_schemas import (
    CandidateEvent,
    CanonicalLog,
    Incident,
    ParserSpec,
    RawLogEnvelope,
)
from robolog_sentinel_schemas.models import HumanFeedback, IncidentStatus, NotificationRecord

from .db import (
    CandidateEventRecord,
    CanonicalLogRecord,
    DetectorStateRecord,
    DiagnosisJob,
    IncidentRecord,
    IngestionJob,
    KnowledgeDocumentRecord,
    KnowledgeIndexJob,
    ModelUsageRecord,
    OperatorVersion,
    RawLogRecord,
    VendorDocumentRecord,
    WorkerHeartbeatRecord,
    utc_now,
)


class IdempotencyConflictError(Exception):
    pass


class OperatorConflictError(Exception):
    pass


class OperatorNotFoundError(Exception):
    pass


class OperatorQualityGateError(Exception):
    pass


class LeaseLostError(RuntimeError):
    pass


def canonical_request_hash(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(serialized.encode()).hexdigest()


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, int(len(ordered) * fraction + 0.999999) - 1)
    return ordered[min(index, len(ordered) - 1)]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=utc_now().tzinfo)


@dataclass(frozen=True)
class CreateResult:
    job: IngestionJob
    created: bool


@dataclass(frozen=True)
class OperatorCreateResult:
    operator: OperatorVersion
    created: bool


def _literal_pattern(pattern: str) -> str | None:
    if not pattern.startswith("^") or not pattern.endswith("$"):
        return None
    value = pattern[1:-1]
    if re.fullmatch(r"(?:[A-Za-z0-9_:-]|\\\.)+", value):
        return value.replace(r"\.", ".")
    return None


def _specs_may_overlap(left: ParserSpec, right: ParserSpec) -> bool:
    for first in left.matchers:
        for second in right.matchers:
            first_literal = _literal_pattern(first.model_pattern)
            second_literal = _literal_pattern(second.model_pattern)
            if first_literal is not None:
                model_overlap = re.fullmatch(second.model_pattern, first_literal) is not None
            elif second_literal is not None:
                model_overlap = re.fullmatch(first.model_pattern, second_literal) is not None
            else:
                # Arbitrary regex languages are not safely proven disjoint here.
                model_overlap = True
            first_max = first.firmware.max_version_exclusive
            second_max = second.firmware.max_version_exclusive
            firmware_overlap = (
                first_max is None
                or firmware_version_key(first_max)
                > firmware_version_key(second.firmware.min_version)
            ) and (
                second_max is None
                or firmware_version_key(second_max)
                > firmware_version_key(first.firmware.min_version)
            )
            if (
                first.vendor == second.vendor
                and first.hardware_type == second.hardware_type
                and first.content_type == second.content_type
                and model_overlap
                and firmware_overlap
            ):
                return True
    return False


class LogRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._active_session: ContextVar[AsyncSession | None] = ContextVar(
            "log_processing_session", default=None
        )
        self.registry_enabled = True
        self._local_event_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._local_operator_locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def _operator_transaction(self, tenant_id: str) -> AsyncIterator[AsyncSession]:
        lock = self._local_operator_locks.setdefault(tenant_id, asyncio.Lock())
        async with lock, self._transaction() as session:
            if session.get_bind().dialect.name == "postgresql":
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {"key": json.dumps(["operator-switch", tenant_id])},
                )
            yield session

    @staticmethod
    async def _check_operator_overlap(
        session: AsyncSession, tenant_id: str, spec: ParserSpec
    ) -> None:
        others = await session.scalars(
            select(OperatorVersion).where(
                OperatorVersion.tenant_id == tenant_id,
                OperatorVersion.status == "active",
                OperatorVersion.parser_id != spec.metadata.parser_id,
            )
        )
        if any(_specs_may_overlap(spec, ParserSpec.model_validate(row.spec)) for row in others):
            raise OperatorConflictError(
                "another active ParserSpec overlaps this operator's matchers"
            )

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        active = self._active_session.get()
        if active is not None:
            yield active
        else:
            async with self._sessions() as session:
                yield session

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        active = self._active_session.get()
        if active is not None:
            yield active
        else:
            async with self._sessions() as session, session.begin():
                yield session

    @asynccontextmanager
    async def processing_transaction(
        self,
        *,
        job_id: str,
        worker_id: str,
        generation: int,
        tenant_id: str,
        robot_id: str,
    ) -> AsyncIterator[None]:
        # The transaction lock and all deterministic writes use the same connection.
        async with self._sessions() as session, session.begin():
            token = self._active_session.set(session)
            try:
                async with self.event_lock(tenant_id=tenant_id, robot_id=robot_id):
                    job = await session.get(IngestionJob, job_id, with_for_update=True)
                    if job is None:
                        raise LookupError(job_id)
                    self._require_job_lease(job, worker_id, generation)
                    yield
            finally:
                self._active_session.reset(token)

    async def database_ready(self) -> bool:
        try:
            async with self._session() as session:
                await session.execute(text("SELECT 1"))
        except Exception:
            return False
        return True

    @staticmethod
    async def _consumer_status(session: AsyncSession) -> dict[str, Any]:
        now = utc_now()
        role = case(
            (WorkerHeartbeatRecord.worker_id.like("worker%"), "log"),
            (
                or_(
                    WorkerHeartbeatRecord.worker_id.like("diagnosis%"),
                    WorkerHeartbeatRecord.worker_id.like("celery-diagnosis%"),
                ),
                "diagnosis",
            ),
            (WorkerHeartbeatRecord.worker_id.like("dispatcher%"), "dispatcher"),
            (WorkerHeartbeatRecord.worker_id.like("index%"), "index"),
            else_="other",
        )
        rows = await session.execute(
            select(
                role,
                func.max(WorkerHeartbeatRecord.last_seen_at),
                func.sum(
                    case(
                        (WorkerHeartbeatRecord.last_seen_at >= now - timedelta(seconds=30), 1),
                        else_=0,
                    )
                ),
            )
            .where(role != "other")
            .group_by(role)
        )
        status: dict[str, Any] = {
            name: {"state": "missing", "last_seen_at": None, "active_workers": 0}
            for name in ("log", "diagnosis", "dispatcher", "index")
        }
        for name, last, count in rows:
            status[str(name)] = {
                "state": "running" if count else "stale",
                "last_seen_at": last,
                "active_workers": int(cast(int, count or 0)),
            }
        return status

    async def consumer_status(self) -> dict[str, Any]:
        if not hasattr(self, "_sessions"):
            return {}
        async with self._session() as session:
            return await self._consumer_status(session)

    async def operational_status(self) -> dict[str, Any]:
        async with self._session() as session:
            consumers = await self._consumer_status(session)
            queues = {}
            for name, model, waiting in (
                ("ingestion", IngestionJob, {"pending", "processing"}),
                ("diagnosis", DiagnosisJob, {"pending", "running"}),
                ("index", KnowledgeIndexJob, {"pending", "running"}),
            ):
                rows = list(
                    await session.execute(
                        select(model.status, func.count(), func.min(model.created_at)).group_by(
                            model.status
                        )
                    )
                )
                oldest = min(
                    (
                        _aware(created)
                        for status, _, created in rows
                        if status in waiting and created
                    ),
                    default=None,
                )
                queues[name] = {
                    "counts": {status: int(count) for status, count, _ in rows},
                    "oldest_pending_age_seconds": max(0.0, (utc_now() - oldest).total_seconds())
                    if oldest
                    else 0.0,
                }
            return {"consumers": consumers, "queues": queues}

    async def record_model_usage(
        self,
        *,
        agent: str,
        model_name: str,
        input_tokens: int,
        output_tokens: int,
        estimated_cost_usd: float,
        pricing_configured: bool,
    ) -> None:
        safe_input_tokens = max(0, input_tokens)
        safe_output_tokens = max(0, output_tokens)
        record = ModelUsageRecord(
            usage_id=str(uuid.uuid4()),
            call_identity=model_call_identity.get(),
            agent=agent,
            model_name=model_name,
            input_tokens=safe_input_tokens,
            output_tokens=safe_output_tokens,
            estimated_cost_usd=max(0.0, estimated_cost_usd),
            pricing_configured=pricing_configured,
        )
        async with self._session() as session:
            session.add(record)
            await session.commit()
        model_calls.add(1, {"agent": agent})
        model_tokens.add(safe_input_tokens, {"agent": agent, "type": "input"})
        model_tokens.add(safe_output_tokens, {"agent": agent, "type": "output"})

    async def metrics_summary(self) -> dict[str, Any]:
        async with self._session() as session:
            status_rows = await session.execute(
                select(IngestionJob.status, func.count()).group_by(IngestionJob.status)
            )
            statuses = {str(name): int(count) for name, count in status_rows}
            job_rows = await session.execute(
                select(
                    IngestionJob.created_at,
                    IngestionJob.completed_at,
                ).where(IngestionJob.completed_at.is_not(None))
            )
            terminal_jobs = list(job_rows)
            canonical_logs = int(
                (
                    await session.execute(select(func.count()).select_from(CanonicalLogRecord))
                ).scalar()
                or 0
            )
            successful_parses = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(CanonicalLogRecord)
                        .where(CanonicalLogRecord.parse_status == "success")
                    )
                ).scalar()
                or 0
            )
            candidate_events = int(
                (
                    await session.execute(select(func.count()).select_from(CandidateEventRecord))
                ).scalar()
                or 0
            )
            incidents = int(
                (await session.execute(select(func.count()).select_from(IncidentRecord))).scalar()
                or 0
            )
            usage_rows = list((await session.execute(select(ModelUsageRecord))).scalars())
            oldest_pending = (
                await session.execute(
                    select(func.min(IngestionJob.created_at)).where(
                        IngestionJob.status.in_(("pending", "processing"))
                    )
                )
            ).scalar_one_or_none()
            diagnosis_rows = await session.execute(
                select(DiagnosisJob.status, func.count()).group_by(DiagnosisJob.status)
            )
            diagnosis_statuses = {str(name): int(count) for name, count in diagnosis_rows}
            oldest_diagnosis = await session.scalar(
                select(func.min(DiagnosisJob.created_at)).where(
                    DiagnosisJob.status.in_(["pending", "running"])
                )
            )
            consumers = await self._consumer_status(session)
            latest_heartbeat = consumers["log"]["last_seen_at"]
            index_rows = list(
                await session.execute(
                    select(
                        KnowledgeIndexJob.status,
                        func.count(),
                        func.min(KnowledgeIndexJob.created_at),
                    ).group_by(KnowledgeIndexJob.status)
                )
            )
            oldest_index = min(
                (
                    _aware(created)
                    for state, _, created in index_rows
                    if state in {"pending", "running"} and created
                ),
                default=None,
            )

        accepted = sum(statuses.values())
        now = utc_now()
        latencies = [
            max(0.0, (completed - created).total_seconds() * 1_000)
            for created, completed in terminal_jobs
            if completed is not None
        ]
        if terminal_jobs:
            started = min(created for created, _completed in terminal_jobs)
            finished = max(
                completed for _created, completed in terminal_jobs if completed is not None
            )
            elapsed = max((finished - started).total_seconds(), 1e-9)
            throughput = len(terminal_jobs) / elapsed
        else:
            throughput = 0.0
        return {
            "consumers": consumers,
            "knowledge_index_jobs": {state: int(count) for state, count, _ in index_rows},
            "knowledge_index_oldest_pending_age_seconds": max(
                0.0, (now - oldest_index).total_seconds()
            )
            if oldest_index
            else 0.0,
            "diagnosis_jobs": diagnosis_statuses,
            "diagnosis_oldest_pending_age_seconds": max(
                0.0, (now - _aware(oldest_diagnosis)).total_seconds()
            )
            if oldest_diagnosis
            else 0.0,
            "accepted_logs": accepted,
            "pending_jobs": statuses.get("pending", 0),
            "processing_jobs": statuses.get("processing", 0),
            "succeeded_jobs": statuses.get("succeeded", 0),
            "failed_jobs": statuses.get("failed", 0),
            "dead_letter_jobs": statuses.get("dead_letter", 0),
            "retrying_jobs": int(await self._count_retrying_jobs()),
            "oldest_pending_age_seconds": (
                max(0.0, (now - _aware(oldest_pending)).total_seconds()) if oldest_pending else 0.0
            ),
            "worker_last_seen_at": latest_heartbeat,
            "canonical_logs": canonical_logs,
            "candidate_events": candidate_events,
            "incidents": incidents,
            "parse_success_rate": (
                successful_parses / len(terminal_jobs) if terminal_jobs else 0.0
            ),
            "throughput_logs_per_second": throughput,
            "latency": {
                "p50_ms": _percentile(latencies, 0.50),
                "p95_ms": _percentile(latencies, 0.95),
                "p99_ms": _percentile(latencies, 0.99),
            },
            "model_usage": {
                "calls": len(usage_rows),
                "input_tokens": sum(item.input_tokens for item in usage_rows),
                "output_tokens": sum(item.output_tokens for item in usage_rows),
                "estimated_cost_usd": sum(item.estimated_cost_usd for item in usage_rows),
                "pricing_configured": bool(usage_rows)
                and all(item.pricing_configured for item in usage_rows),
            },
        }

    async def _count_retrying_jobs(self) -> int:
        async with self._session() as session:
            return int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(IngestionJob)
                        .where(
                            IngestionJob.status == "pending",
                            IngestionJob.attempts > 0,
                        )
                    )
                ).scalar()
                or 0
            )

    async def bootstrap_builtin_operators(self, tenant_id: str = "tenant_demo") -> None:
        """Idempotently install and activate the reviewed demo parsers."""

        for spec in builtin_parser_specs():
            try:
                await self.register_operator(tenant_id=tenant_id, spec=spec)
            except OperatorConflictError:
                pass
            operators = await self.list_operators(
                tenant_id=tenant_id, parser_id=spec.metadata.parser_id
            )
            if not any(item.status == "active" for item in operators):
                await self.activate_operator(
                    tenant_id=tenant_id,
                    parser_id=spec.metadata.parser_id,
                    version=spec.metadata.version,
                )

    async def create_ingestion(
        self,
        *,
        payload: dict[str, Any],
        idempotency_key: str,
        request_hash: str,
        raw_log_id: str | None,
    ) -> CreateResult:
        async with self._session() as session:
            existing = await self._get_by_idempotency_key(session, idempotency_key)
            if existing is not None:
                return self._existing_result(existing, request_hash)

            job = IngestionJob(
                job_id=str(uuid.uuid4()),
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                raw_log_id=raw_log_id,
                request_payload=payload,
            )
            session.add(job)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                existing = await self._get_by_idempotency_key(session, idempotency_key)
                if existing is None:
                    raise
                return self._existing_result(existing, request_hash)
            await session.refresh(job)
            return CreateResult(job=job, created=True)

    @staticmethod
    def _existing_result(existing: IngestionJob, request_hash: str) -> CreateResult:
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                "the idempotency key has already been used with a different request body"
            )
        return CreateResult(job=existing, created=False)

    @staticmethod
    async def _get_by_idempotency_key(session: AsyncSession, key: str) -> IngestionJob | None:
        result = await session.execute(
            select(IngestionJob).where(IngestionJob.idempotency_key == key)
        )
        return result.scalar_one_or_none()

    async def get_ingestion(self, job_id: str) -> IngestionJob | None:
        async with self._session() as session:
            return await session.get(IngestionJob, job_id)

    async def list_ingestions(
        self, *, job_status: str | None, limit: int, offset: int
    ) -> list[IngestionJob]:
        query: Select[tuple[IngestionJob]] = select(IngestionJob)
        if job_status is not None:
            query = query.where(IngestionJob.status == job_status)
        query = query.order_by(IngestionJob.created_at.desc()).limit(limit).offset(offset)
        async with self._session() as session:
            return cast(list[IngestionJob], list((await session.execute(query)).scalars()))

    async def get_raw_log(self, raw_log_id: str) -> RawLogRecord | None:
        async with self._session() as session:
            return await session.get(RawLogRecord, raw_log_id)

    async def get_canonical_log(self, log_id: str) -> CanonicalLogRecord | None:
        async with self._session() as session:
            return await session.get(CanonicalLogRecord, log_id)

    async def canonical_logs_by_ids(self, log_ids: set[str]) -> list[CanonicalLog]:
        if not log_ids:
            return []
        async with self._session() as session:
            result = await session.execute(
                select(CanonicalLogRecord).where(CanonicalLogRecord.log_id.in_(log_ids))
            )
            return [CanonicalLog.model_validate(item.canonical) for item in result.scalars()]

    async def list_canonical_logs(
        self,
        *,
        tenant_id: str | None,
        robot_id: str | None,
        limit: int,
        offset: int,
    ) -> list[CanonicalLogRecord]:
        query: Select[tuple[CanonicalLogRecord]] = select(CanonicalLogRecord)
        if tenant_id is not None:
            query = query.where(CanonicalLogRecord.tenant_id == tenant_id)
        if robot_id is not None:
            query = query.where(CanonicalLogRecord.robot_id == robot_id)
        query = query.order_by(CanonicalLogRecord.event_time.desc()).limit(limit).offset(offset)
        async with self._session() as session:
            result = await session.execute(query)
            return cast(list[CanonicalLogRecord], list(result.scalars()))

    async def list_raw_logs(
        self,
        *,
        tenant_id: str | None,
        robot_id: str | None,
        limit: int,
        offset: int,
    ) -> list[RawLogRecord]:
        query: Select[tuple[RawLogRecord]] = select(RawLogRecord)
        if tenant_id is not None:
            query = query.where(RawLogRecord.tenant_id == tenant_id)
        if robot_id is not None:
            query = query.where(RawLogRecord.robot_id == robot_id)
        query = query.order_by(RawLogRecord.event_time.desc()).limit(limit).offset(offset)
        async with self._session() as session:
            result = await session.execute(query)
            return cast(list[RawLogRecord], list(result.scalars()))

    async def claim_pending(
        self,
        *,
        worker_id: str = "worker",
        lease_seconds: float = 30.0,
        max_attempts: int = 3,
    ) -> IngestionJob | None:
        now = utc_now()
        async with self._transaction() as session:
            await session.execute(
                update(IngestionJob)
                .where(
                    IngestionJob.status == "processing",
                    IngestionJob.lease_expires_at.is_not(None),
                    IngestionJob.lease_expires_at <= now,
                    IngestionJob.attempts >= max_attempts,
                )
                .values(
                    status="dead_letter",
                    locked_by=None,
                    lease_expires_at=None,
                    error_payload={
                        "code": "INTERNAL_ERROR",
                        "message": "worker lease expired after the final processing attempt",
                        "retryable": True,
                        "context": {},
                    },
                    completed_at=now,
                    updated_at=now,
                )
            )
            result = await session.execute(
                select(IngestionJob)
                .where(
                    IngestionJob.attempts < max_attempts,
                    or_(
                        and_(
                            IngestionJob.status == "pending",
                            or_(
                                IngestionJob.next_retry_at.is_(None),
                                IngestionJob.next_retry_at <= now,
                            ),
                        ),
                        and_(
                            IngestionJob.status == "processing",
                            IngestionJob.lease_expires_at.is_not(None),
                            IngestionJob.lease_expires_at <= now,
                        ),
                    ),
                )
                .order_by(IngestionJob.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            job = result.scalar_one_or_none()
            if job is None:
                return None
            job.status = "processing"
            job.attempts += 1
            job.locked_by = worker_id
            job.lease_expires_at = now + timedelta(seconds=lease_seconds)
            job.next_retry_at = None
            job.started_at = now
            job.updated_at = now
            return job

    async def renew_lease(
        self, job_id: str, *, worker_id: str, lease_seconds: float, generation: int | None = None
    ) -> bool:
        if not hasattr(self, "_sessions"):
            return True
        now = utc_now()
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                update(IngestionJob)
                .where(
                    IngestionJob.job_id == job_id,
                    IngestionJob.status == "processing",
                    IngestionJob.locked_by == worker_id,
                    IngestionJob.lease_expires_at > now,
                    *([IngestionJob.attempts == generation] if generation is not None else []),
                )
                .values(
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    updated_at=now,
                )
                .returning(IngestionJob.job_id)
            )
            return result.scalar_one_or_none() is not None

    async def heartbeat(self, worker_id: str, *, started_at: datetime) -> None:
        if not hasattr(self, "_sessions"):
            return
        now = utc_now()
        async with self._transaction() as session:
            record = await session.get(WorkerHeartbeatRecord, worker_id)
            if record is None:
                session.add(
                    WorkerHeartbeatRecord(
                        worker_id=worker_id,
                        started_at=started_at,
                        last_seen_at=now,
                    )
                )
            else:
                record.last_seen_at = now

    async def worker_available(self, *, max_age_seconds: float = 30.0) -> bool:
        if not hasattr(self, "_sessions"):
            return False
        threshold = utc_now() - timedelta(seconds=max_age_seconds)
        async with self._session() as session:
            latest = (
                await session.execute(
                    select(func.max(WorkerHeartbeatRecord.last_seen_at)).where(
                        WorkerHeartbeatRecord.worker_id.like("worker%")
                    )
                )
            ).scalar_one_or_none()
            return latest is not None and _aware(latest) >= threshold

    @asynccontextmanager
    async def event_lock(self, *, tenant_id: str, robot_id: str) -> AsyncIterator[None]:
        key = (tenant_id, robot_id)
        if not hasattr(self, "_sessions"):
            locks = getattr(self, "_local_event_locks", None)
            if locks is None:
                locks = {}
                self._local_event_locks = locks
            async with locks.setdefault(key, asyncio.Lock()):
                yield
            return
        async with self._transaction() as session:
            if session.get_bind().dialect.name == "postgresql":
                lock_name = json.dumps([tenant_id, robot_id], separators=(",", ":"))
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_name, 0))"),
                    {"lock_name": lock_name},
                )
                yield
            else:
                lock = self._local_event_locks.setdefault(key, asyncio.Lock())
                async with lock:
                    yield

    async def load_detector_state(self, *, tenant_id: str, robot_id: str) -> dict[str, Any] | None:
        if not hasattr(self, "_sessions"):
            return None
        async with self._session() as session:
            record = await session.get(
                DetectorStateRecord,
                {"tenant_id": tenant_id, "robot_id": robot_id},
            )
            return dict(record.state) if record is not None else None

    async def save_detector_state(
        self, *, tenant_id: str, robot_id: str, state: dict[str, Any]
    ) -> None:
        if not hasattr(self, "_sessions"):
            return
        key = {"tenant_id": tenant_id, "robot_id": robot_id}
        async with self._transaction() as session:
            record = await session.get(DetectorStateRecord, key, with_for_update=True)
            if record is None:
                session.add(DetectorStateRecord(**key, state=state))
            else:
                record.state = state
                record.updated_at = utc_now()

    async def finish_success(
        self, job_id: str, envelope: dict[str, Any], *, worker_id: str | None = None
    ) -> None:
        async with self._transaction() as session:
            job = await session.get(IngestionJob, job_id, with_for_update=True)
            if job is None:
                raise LookupError(f"unknown ingestion job {job_id}")
            self._require_job_lease(job, worker_id)
            await self._persist_success(session, job, envelope)

    async def finish_processed(
        self,
        job_id: str,
        envelope: dict[str, Any],
        canonical: CanonicalLog,
        candidate_events: list[CandidateEvent] | None = None,
        incident: Incident | None = None,
        *,
        worker_id: str | None = None,
    ) -> None:
        """Atomically store the complete evidence chain and expose terminal success."""

        async with self._transaction() as session:
            job = await session.get(IngestionJob, job_id, with_for_update=True)
            if job is None:
                raise LookupError(f"unknown ingestion job {job_id}")
            self._require_job_lease(job, worker_id)
            await self._persist_success(
                session,
                job,
                envelope,
                canonical,
                candidate_events=candidate_events,
                incident=incident,
            )

    @staticmethod
    def _require_job_lease(
        job: IngestionJob, worker_id: str | None, generation: int | None = None
    ) -> None:
        if worker_id is None:
            return
        if (
            job.status != "processing"
            or job.locked_by != worker_id
            or (generation is not None and job.attempts != generation)
            or job.lease_expires_at is None
            or _aware(job.lease_expires_at) <= utc_now()
        ):
            raise LeaseLostError(f"worker {worker_id!r} no longer owns job {job.job_id!r}")

    async def _persist_success(
        self,
        session: AsyncSession,
        job: IngestionJob,
        envelope: dict[str, Any],
        canonical: CanonicalLog | None = None,
        candidate_events: list[CandidateEvent] | None = None,
        incident: Incident | None = None,
    ) -> None:
        raw_log_id = str(envelope["raw_log_id"])
        existing = await session.get(RawLogRecord, raw_log_id)
        if existing is not None and existing.request_hash != job.request_hash:
            raise IdempotencyConflictError(
                f"raw_log_id {raw_log_id!r} already identifies a different envelope"
            )
        if existing is None:
            event_time = envelope["event_time"]
            observed_time = envelope["observed_time"]
            if not isinstance(event_time, datetime) or not isinstance(observed_time, datetime):
                raise TypeError("validated envelope timestamps must be datetime instances")
            stored_envelope = dict(envelope)
            stored_envelope["event_time"] = event_time.isoformat()
            stored_envelope["observed_time"] = observed_time.isoformat()
            session.add(
                RawLogRecord(
                    raw_log_id=raw_log_id,
                    ingestion_job_id=job.job_id,
                    request_hash=job.request_hash,
                    tenant_id=str(envelope["tenant_id"]),
                    robot_id=str(envelope["robot_id"]),
                    component_id=str(envelope["component_id"]),
                    event_time=event_time,
                    observed_time=observed_time,
                    raw_hash=str(envelope["raw_hash"]),
                    envelope=stored_envelope,
                )
            )
        if canonical is not None:
            stored_canonical = await session.get(CanonicalLogRecord, canonical.log_id)
            if stored_canonical is None:
                session.add(
                    CanonicalLogRecord(
                        log_id=canonical.log_id,
                        raw_log_id=canonical.raw_log_id,
                        tenant_id=canonical.tenant_id,
                        robot_id=canonical.robot_id,
                        component_id=canonical.component_id,
                        event_time=canonical.event_time,
                        operator_id=canonical.operator_id,
                        operator_version=canonical.operator_version,
                        parse_status=canonical.parse_status.value,
                        canonical=canonical.model_dump(mode="json"),
                    )
                )
        for candidate in candidate_events or []:
            stored_candidate = await session.get(CandidateEventRecord, candidate.event_id)
            if stored_candidate is None:
                session.add(
                    CandidateEventRecord(
                        event_id=candidate.event_id,
                        tenant_id=candidate.tenant_id,
                        robot_id=candidate.robot_id,
                        start_time=candidate.start_time,
                        end_time=candidate.end_time,
                        dedup_key=candidate.dedup_key,
                        candidate=candidate.model_dump(mode="json"),
                    )
                )
            else:
                stored_candidate.start_time = candidate.start_time
                stored_candidate.end_time = candidate.end_time
                stored_candidate.dedup_key = candidate.dedup_key
                stored_candidate.candidate = candidate.model_dump(mode="json")
        if incident is not None:
            stored_incident = await session.get(
                IncidentRecord, incident.incident_id, with_for_update=True
            )
            incident_data = incident.model_dump(mode="json")
            if stored_incident is None:
                stored_incident = IncidentRecord(
                    incident_id=incident.incident_id,
                    tenant_id=incident.tenant_id,
                    robot_id=incident.robot_id,
                    start_time=incident.start_time,
                    end_time=incident.end_time,
                    incident=incident_data,
                    evidence_version=1,
                    feedback_version=0,
                )
                session.add(stored_incident)
            else:
                previous = Incident.model_validate(stored_incident.incident)
                incident_data["notifications"] = [
                    item.model_dump(mode="json") for item in previous.notifications
                ]
                incident_data["feedback"] = [
                    item.model_dump(mode="json") for item in previous.feedback
                ]
                incident_data["status"] = previous.status.value
                if previous.feedback:
                    for name in (
                        "title",
                        "root_causes",
                        "confidence",
                        "recommended_actions",
                        "lineage",
                        "model_confidence",
                        "decision_score",
                        "knowledge_refs",
                        "structured_actions",
                        "review_required",
                    ):
                        if name in stored_incident.incident:
                            incident_data[name] = stored_incident.incident[name]
                stored_incident.evidence_version += 1
                stored_incident.start_time = incident.start_time
                stored_incident.end_time = incident.end_time
                stored_incident.incident = incident_data
                stored_incident.updated_at = utc_now()
            await session.flush()
            await self._enqueue_diagnosis(session, stored_incident)
        job.raw_log_id = raw_log_id
        job.status = "succeeded"
        job.locked_by = None
        job.lease_expires_at = None
        job.next_retry_at = None
        job.error_payload = None
        job.completed_at = utc_now()
        job.updated_at = utc_now()

    async def _enqueue_diagnosis(self, session: AsyncSession, record: IncidentRecord) -> None:
        incident = Incident.model_validate(record.incident)
        candidates = list(
            (
                await session.scalars(
                    select(CandidateEventRecord).where(
                        CandidateEventRecord.event_id.in_(incident.event_ids)
                    )
                )
            ).all()
        )
        log_ids = {log_id for item in candidates for log_id in item.candidate["evidence_log_ids"]}
        logs = list(
            (
                await session.scalars(
                    select(CanonicalLogRecord).where(CanonicalLogRecord.log_id.in_(log_ids))
                )
            ).all()
        )
        evidence = {
            "exclude_incident_ids": [record.incident_id],
            "candidate_events": [item.candidate for item in candidates],
            "canonical_logs": [item.canonical for item in logs],
        }
        # Coalesce waiting requests, but never mutate a running model's snapshot.
        await session.execute(
            update(DiagnosisJob)
            .where(DiagnosisJob.incident_id == record.incident_id, DiagnosisJob.status == "pending")
            .values(status="fallback", error="superseded evidence", completed_at=utc_now())
        )
        carrier: dict[str, str] = {}
        inject(carrier)
        session.add(
            DiagnosisJob(
                job_id=str(uuid.uuid4()),
                incident_id=record.incident_id,
                evidence_version=record.evidence_version,
                feedback_version=record.feedback_version,
                evidence=evidence,
                evidence_hash=canonical_request_hash(evidence),
                trace_context=carrier,
            )
        )

    async def claim_diagnosis_dispatches(
        self,
        *,
        limit: int = 20,
        max_attempts: int = 3,
        delivery_timeout: float = 60,
    ) -> list[DiagnosisJob]:
        now = utc_now()
        async with self._transaction() as session:
            await session.execute(
                update(DiagnosisJob)
                .where(
                    DiagnosisJob.status == "running",
                    DiagnosisJob.lease_expires_at <= now,
                    DiagnosisJob.attempts >= max_attempts,
                )
                .values(
                    status="failed",
                    error="final lease expired",
                    completed_at=now,
                    locked_by=None,
                    lease_expires_at=None,
                )
            )
            jobs = list(
                (
                    await session.scalars(
                        select(DiagnosisJob)
                        .where(
                            DiagnosisJob.attempts < max_attempts,
                            or_(
                                and_(
                                    DiagnosisJob.status == "pending",
                                    or_(
                                        DiagnosisJob.next_retry_at.is_(None),
                                        DiagnosisJob.next_retry_at <= now,
                                    ),
                                ),
                                and_(
                                    DiagnosisJob.status == "running",
                                    DiagnosisJob.lease_expires_at <= now,
                                ),
                            ),
                            or_(
                                DiagnosisJob.queue_retry_at.is_(None),
                                DiagnosisJob.queue_retry_at <= now,
                            ),
                        )
                        .order_by(DiagnosisJob.created_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            for job in jobs:
                # Reserve delivery, commit, then contact the broker without a DB lock.
                job.queue_retry_at = now + timedelta(seconds=delivery_timeout)
            return jobs

    async def record_diagnosis_delivery(
        self, job_id: str, *, error: str | None = None, reservation: datetime | None = None
    ) -> None:
        async with self._transaction() as session:
            values: dict[str, Any] = {"queue_error": error}
            if error is None:
                values["queue_dispatched_at"] = utc_now()
            await session.execute(
                update(DiagnosisJob)
                .where(
                    DiagnosisJob.job_id == job_id,
                    *(
                        [DiagnosisJob.queue_retry_at == reservation]
                        if reservation is not None
                        else []
                    ),
                )
                .values(**values)
            )

    async def retry_diagnosis(self, job_id: str) -> DiagnosisJob:
        async with self._transaction() as session:
            job = await session.get(DiagnosisJob, job_id, with_for_update=True)
            if job is None:
                raise LookupError(job_id)
            record = await session.get(IncidentRecord, job.incident_id, with_for_update=True)
            if record is None:
                raise LookupError(job.incident_id)
            incident = Incident.model_validate(record.incident)
            if (
                job.status not in {"failed", "fallback"}
                or record.evidence_version != job.evidence_version
                or incident.feedback
                or incident.status == IncidentStatus.CLOSED
            ):
                raise ValueError(
                    "only the current failed/fallback diagnosis "
                    "without human feedback can be retried"
                )
            # A new UUID/revision prevents old deliveries from acquiring reset generations.
            record.evidence_version += 1
            record.updated_at = utc_now()
            await self._enqueue_diagnosis(session, record)
            await session.flush()
            created = await session.scalar(
                select(DiagnosisJob).where(
                    DiagnosisJob.incident_id == record.incident_id,
                    DiagnosisJob.evidence_version == record.evidence_version,
                )
            )
            assert created is not None
            return created

    async def diagnosis_queue_summary(self) -> dict[str, int]:
        async with self._session() as session:
            rows = await session.execute(
                select(DiagnosisJob.status, func.count()).group_by(DiagnosisJob.status)
            )
            return {str(status): int(count) for status, count in rows}

    @staticmethod
    async def _diagnosis_view(session: AsyncSession, record: IncidentRecord) -> None:
        await LogRepository._diagnosis_views(session, [record])

    @staticmethod
    async def _diagnosis_views(session: AsyncSession, records: list[IncidentRecord]) -> None:
        if not records:
            return
        rows = await session.execute(
            select(
                DiagnosisJob.incident_id, DiagnosisJob.evidence_version, DiagnosisJob.status
            ).where(
                tuple_(DiagnosisJob.incident_id, DiagnosisJob.evidence_version).in_(
                    [(record.incident_id, record.evidence_version) for record in records]
                ),
            )
        )
        statuses = {(identifier, version): status for identifier, version, status in rows}
        for record in records:
            status = statuses.get((record.incident_id, record.evidence_version))
            if status is not None:
                set_committed_value(
                    record, "incident", {**record.incident, "diagnosis_status": status}
                )

    async def list_diagnoses(self, incident_id: str) -> list[DiagnosisJob]:
        async with self._session() as session:
            return list(
                (
                    await session.scalars(
                        select(DiagnosisJob)
                        .where(DiagnosisJob.incident_id == incident_id)
                        .order_by(DiagnosisJob.evidence_version.desc())
                    )
                ).all()
            )

    async def claim_diagnosis(
        self,
        *,
        worker_id: str,
        lease_seconds: float = 90,
        max_attempts: int = 3,
        job_id: str | None = None,
    ) -> DiagnosisJob | None:
        now = utc_now()
        async with self._transaction() as session:
            await session.execute(
                update(DiagnosisJob)
                .where(
                    DiagnosisJob.status == "running",
                    DiagnosisJob.lease_expires_at <= now,
                    DiagnosisJob.attempts >= max_attempts,
                )
                .values(
                    status="failed",
                    error="final lease expired",
                    completed_at=now,
                    locked_by=None,
                    lease_expires_at=None,
                )
            )
            job = (
                await session.scalars(
                    select(DiagnosisJob)
                    .where(
                        DiagnosisJob.attempts < max_attempts,
                        *([DiagnosisJob.job_id == job_id] if job_id is not None else []),
                        or_(
                            and_(
                                DiagnosisJob.status == "pending",
                                or_(
                                    DiagnosisJob.next_retry_at.is_(None),
                                    DiagnosisJob.next_retry_at <= now,
                                ),
                            ),
                            and_(
                                DiagnosisJob.status == "running",
                                DiagnosisJob.lease_expires_at <= now,
                            ),
                        ),
                    )
                    .order_by(DiagnosisJob.created_at)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            ).first()
            if job is None:
                return None
            job.status = "running"
            job.attempts += 1
            job.locked_by = worker_id
            job.lease_expires_at = now + timedelta(seconds=lease_seconds)
            job.next_retry_at = None
            return job

    async def renew_diagnosis(
        self, job_id: str, *, worker_id: str, generation: int, lease_seconds: float
    ) -> bool:
        now = utc_now()
        async with self._transaction() as session:
            result = await session.execute(
                update(DiagnosisJob)
                .where(
                    DiagnosisJob.job_id == job_id,
                    DiagnosisJob.status == "running",
                    DiagnosisJob.locked_by == worker_id,
                    DiagnosisJob.attempts == generation,
                    DiagnosisJob.lease_expires_at > now,
                )
                .values(lease_expires_at=now + timedelta(seconds=lease_seconds))
                .returning(DiagnosisJob.job_id)
            )
            return result.scalar_one_or_none() is not None

    @staticmethod
    def _require_diagnosis_lease(job: DiagnosisJob, worker_id: str, generation: int) -> None:
        if (
            job.status != "running"
            or job.locked_by != worker_id
            or job.attempts != generation
            or job.lease_expires_at is None
            or _aware(job.lease_expires_at) <= utc_now()
        ):
            raise LeaseLostError(f"diagnosis lease lost: {job.job_id}")

    async def finish_diagnosis(
        self, job_id: str, incident: Incident, *, worker_id: str, generation: int
    ) -> bool:
        async with self._transaction() as session:
            job = await session.get(DiagnosisJob, job_id, with_for_update=True)
            if job is None:
                raise LookupError(job_id)
            self._require_diagnosis_lease(job, worker_id, generation)
            record = await session.get(IncidentRecord, job.incident_id, with_for_update=True)
            assert record is not None
            previous = Incident.model_validate(record.incident)
            fresh = (
                record.evidence_version == job.evidence_version
                and record.feedback_version == job.feedback_version
                and not previous.feedback
                and previous.status != IncidentStatus.CLOSED
            )
            data = incident.model_dump(mode="json")
            outcome = "succeeded" if incident.lineage.model_name else "fallback"
            if fresh:
                for name in ("status", "notifications", "feedback"):
                    data[name] = record.incident[name]
                data["diagnosis_status"] = outcome
                written = await session.execute(
                    update(IncidentRecord)
                    .where(
                        IncidentRecord.incident_id == job.incident_id,
                        IncidentRecord.evidence_version == job.evidence_version,
                        IncidentRecord.feedback_version == job.feedback_version,
                        IncidentRecord.updated_at == record.updated_at,
                    )
                    .values(incident=data, updated_at=utc_now())
                    .execution_options(synchronize_session=False)
                    .returning(IncidentRecord.incident_id)
                )
                fresh = written.scalar_one_or_none() is not None
            terminal = await session.execute(
                update(DiagnosisJob)
                .where(
                    DiagnosisJob.job_id == job_id,
                    DiagnosisJob.status == "running",
                    DiagnosisJob.locked_by == worker_id,
                    DiagnosisJob.attempts == generation,
                    DiagnosisJob.lease_expires_at > utc_now(),
                )
                .values(
                    status=outcome if fresh else "fallback",
                    error=incident.fallback_reason
                    if fresh
                    else "stale evidence or human feedback; result discarded",
                    locked_by=None,
                    lease_expires_at=None,
                    completed_at=utc_now(),
                )
                .execution_options(synchronize_session=False)
                .returning(DiagnosisJob.job_id)
            )
            if terminal.scalar_one_or_none() is None:
                raise LeaseLostError(f"diagnosis lease lost before commit: {job_id}")
            return fresh

    async def fail_diagnosis(
        self,
        job_id: str,
        *,
        worker_id: str,
        generation: int,
        error: str,
        max_attempts: int = 3,
        retry_base_seconds: float = 1,
    ) -> None:
        async with self._transaction() as session:
            job = await session.get(DiagnosisJob, job_id, with_for_update=True)
            if job is None:
                raise LookupError(job_id)
            self._require_diagnosis_lease(job, worker_id, generation)
            job.error = error
            job.locked_by = None
            job.lease_expires_at = None
            if job.attempts >= max_attempts:
                job.status = "failed"
                job.completed_at = utc_now()
            else:
                job.status = "pending"
                job.next_retry_at = utc_now() + timedelta(
                    seconds=retry_base_seconds * 2 ** (job.attempts - 1)
                )

    async def candidate_events_in_window(
        self,
        *,
        tenant_id: str,
        robot_id: str,
        start_time: datetime,
        end_time: datetime,
        window_seconds: int = 30,
    ) -> list[CandidateEvent]:
        margin = timedelta(seconds=window_seconds)
        query = (
            select(CandidateEventRecord)
            .where(
                CandidateEventRecord.tenant_id == tenant_id,
                CandidateEventRecord.robot_id == robot_id,
                CandidateEventRecord.start_time <= end_time + margin,
                CandidateEventRecord.end_time >= start_time - margin,
            )
            .order_by(CandidateEventRecord.start_time)
        )
        async with self._session() as session:
            result = await session.execute(query)
            return [CandidateEvent.model_validate(item.candidate) for item in result.scalars()]

    async def find_incident_id(
        self,
        *,
        tenant_id: str,
        robot_id: str,
        start_time: datetime,
        end_time: datetime,
        window_seconds: int = 30,
    ) -> str | None:
        margin = timedelta(seconds=window_seconds)
        query = (
            select(IncidentRecord.incident_id)
            .where(
                IncidentRecord.tenant_id == tenant_id,
                IncidentRecord.robot_id == robot_id,
                IncidentRecord.start_time <= end_time + margin,
                IncidentRecord.end_time >= start_time - margin,
            )
            .order_by(IncidentRecord.start_time)
            .limit(1)
        )
        async with self._session() as session:
            return (await session.execute(query)).scalar_one_or_none()

    async def get_incident(self, incident_id: str) -> IncidentRecord | None:
        async with self._session() as session:
            record = await session.get(IncidentRecord, incident_id)
            if record is not None:
                await self._diagnosis_view(session, record)
            return record

    async def list_incidents(
        self,
        *,
        tenant_id: str | None,
        robot_id: str | None,
        limit: int,
        offset: int,
    ) -> list[IncidentRecord]:
        query: Select[tuple[IncidentRecord]] = select(IncidentRecord)
        if tenant_id is not None:
            query = query.where(IncidentRecord.tenant_id == tenant_id)
        if robot_id is not None:
            query = query.where(IncidentRecord.robot_id == robot_id)
        query = query.order_by(IncidentRecord.start_time.desc()).limit(limit).offset(offset)
        async with self._session() as session:
            result = await session.execute(query)
            records = cast(list[IncidentRecord], list(result.scalars()))
            await self._diagnosis_views(session, records)
            return records

    async def incident_evidence(
        self, incident_id: str
    ) -> tuple[IncidentRecord, list[CandidateEventRecord], list[CanonicalLogRecord]] | None:
        async with self._session() as session:
            record = await session.get(IncidentRecord, incident_id)
            if record is None:
                return None
            incident = Incident.model_validate(record.incident)
            candidates_result = await session.execute(
                select(CandidateEventRecord).where(
                    CandidateEventRecord.event_id.in_(incident.event_ids)
                )
            )
            candidates = list(candidates_result.scalars())
            log_ids = {
                log_id
                for item in candidates
                for log_id in CandidateEvent.model_validate(item.candidate).evidence_log_ids
            }
            logs_result = await session.execute(
                select(CanonicalLogRecord).where(CanonicalLogRecord.log_id.in_(log_ids))
            )
            await self._diagnosis_view(session, record)
            return record, candidates, list(logs_result.scalars())

    async def add_incident_feedback(
        self, incident_id: str, feedback: HumanFeedback
    ) -> IncidentRecord | None:
        async with self._transaction() as session:
            record = await session.get(IncidentRecord, incident_id, with_for_update=True)
            if record is None:
                return None
            incident = Incident.model_validate(record.incident)
            status = (
                IncidentStatus.CLOSED
                if feedback.verdict == "false_positive"
                else IncidentStatus.INVESTIGATING
            )
            notifications = [
                item.model_copy(update={"status": "suppressed"})
                if feedback.verdict == "false_positive" and item.status == "pending"
                else item
                for item in incident.notifications
            ]
            updated = incident.model_copy(
                update={
                    "status": status,
                    "notifications": notifications,
                    "feedback": [*incident.feedback, feedback],
                }
            )
            record.incident = updated.model_dump(mode="json")
            record.feedback_version += 1
            if feedback.verdict == "root_cause_corrected":
                await self._feedback_knowledge(session, record, feedback)
            record.updated_at = utc_now()
            await session.flush()
            return record

    @staticmethod
    async def _feedback_knowledge(
        session: AsyncSession, record: IncidentRecord, feedback: HumanFeedback
    ) -> None:
        from robolog_sentinel_knowledge.models import KnowledgeDocument

        logs = list(
            (
                await session.scalars(
                    select(CanonicalLogRecord).where(
                        CanonicalLogRecord.tenant_id == record.tenant_id,
                        CanonicalLogRecord.robot_id == record.robot_id,
                        CanonicalLogRecord.event_time >= record.start_time,
                        CanonicalLogRecord.event_time <= record.end_time,
                    )
                )
            ).all()
        )
        devices = {
            (log.vendor, log.hardware_type, log.model, log.firmware)
            for row in logs
            for log in [CanonicalLog.model_validate(row.canonical)]
        }
        for vendor, hardware, model, firmware in sorted(devices):
            parts = firmware.split("-", 1)[0].split(".")
            maximum = f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
            content = f"# 审核候选案例: {feedback.corrected_root_cause}\n\n" + (
                feedback.note or "需要审核人补充故障机理和排障步骤。"
            )
            doc = KnowledgeDocument(
                tenant_id=record.tenant_id,
                source=f"incident:{record.incident_id}",
                source_version=str(record.feedback_version),
                content=content,
                vendor=vendor,
                hardware_type=hardware,
                model=model,
                firmware={"min_version": firmware, "max_version_exclusive": maximum},
                source_incident_id=record.incident_id,
                source_feedback={
                    "actor_id": feedback.actor_id,
                    "corrected_root_cause": feedback.corrected_root_cause,
                    "submitted_at": feedback.submitted_at.isoformat(),
                },
            )
            doc_id = hashlib.sha256(doc.model_dump_json().encode()).hexdigest()
            session.add(
                KnowledgeDocumentRecord(
                    document_id=doc_id,
                    tenant_id=record.tenant_id,
                    vendor=doc.vendor,
                    hardware_type=doc.hardware_type.value,
                    model=doc.model,
                    content_hash=hashlib.sha256(content.encode()).hexdigest(),
                    document=doc.model_dump(mode="json"),
                    review_status="pending",
                )
            )

    async def list_notifications(
        self,
        *,
        tenant_id: str | None,
        notification_status: str | None,
        limit: int,
    ) -> list[tuple[IncidentRecord, NotificationRecord]]:
        query: Select[tuple[IncidentRecord]] = select(IncidentRecord)
        if tenant_id is not None:
            query = query.where(IncidentRecord.tenant_id == tenant_id)
        query = query.order_by(IncidentRecord.updated_at.desc())
        async with self._session() as session:
            records = cast(list[IncidentRecord], list((await session.execute(query)).scalars()))
        deliveries = [
            (record, notification)
            for record in records
            for notification in Incident.model_validate(record.incident).notifications
            if notification_status is None or notification.status == notification_status
        ]
        return deliveries[:limit]

    async def acknowledge_notification(
        self,
        incident_id: str,
        channel: str,
        *,
        notification_status: str,
        error: str | None,
    ) -> IncidentRecord | None:
        async with self._transaction() as session:
            record = await session.get(IncidentRecord, incident_id, with_for_update=True)
            if record is None:
                return None
            incident = Incident.model_validate(record.incident)
            matching = next(
                (item for item in incident.notifications if item.channel == channel), None
            )
            if matching is None or matching.status == "suppressed":
                return None
            notifications = [
                item.model_copy(
                    update={
                        "status": notification_status,
                        "attempted_at": utc_now(),
                        "error": error,
                    }
                )
                if item.channel == channel
                else item
                for item in incident.notifications
            ]
            record.incident = incident.model_copy(
                update={"notifications": notifications}
            ).model_dump(mode="json")
            record.updated_at = utc_now()
            await session.flush()
            return record

    async def finish_failure(
        self,
        job_id: str,
        error: dict[str, Any],
        *,
        max_attempts: int = 3,
        retry_base_seconds: float = 1.0,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> None:
        async with self._transaction() as session:
            job = await session.get(IngestionJob, job_id, with_for_update=True)
            if job is None:
                return
            self._require_job_lease(job, worker_id, generation)
            retryable = bool(error.get("retryable"))
            exhausted = job.attempts >= max_attempts
            job.status = (
                "pending"
                if retryable and not exhausted
                else "dead_letter"
                if retryable
                else "failed"
            )
            job.error_payload = error
            now = utc_now()
            job.locked_by = None
            job.lease_expires_at = None
            job.next_retry_at = (
                now + timedelta(seconds=retry_base_seconds * (2 ** max(job.attempts - 1, 0)))
                if retryable and not exhausted
                else None
            )
            job.completed_at = None if job.status == "pending" else now
            job.updated_at = now

    async def retry_ingestion(self, job_id: str) -> IngestionJob | None:
        async with self._transaction() as session:
            job = await session.get(IngestionJob, job_id, with_for_update=True)
            if job is None or job.status not in {"failed", "dead_letter"}:
                return None
            job.status = "pending"
            job.attempts = 0
            job.error_payload = None
            job.locked_by = None
            job.lease_expires_at = None
            job.next_retry_at = None
            job.started_at = None
            job.completed_at = None
            job.updated_at = utc_now()
            await session.flush()
            return job

    async def register_operator(
        self,
        *,
        tenant_id: str,
        spec: ParserSpec,
        review_required: bool = False,
        validation_report: dict[str, Any] | None = None,
    ) -> OperatorCreateResult:
        serialized = spec.model_dump(mode="json")
        content_hash = canonical_request_hash(serialized)
        report = run_test_cases(spec)
        if validation_report is not None:
            report["uploaded_samples"] = validation_report["uploaded_samples"]
            report["document_hash"] = validation_report.get("document_hash")
        key = {
            "tenant_id": tenant_id,
            "parser_id": spec.metadata.parser_id,
            "version": spec.metadata.version,
        }
        async with self._session() as session:
            existing = await session.get(OperatorVersion, key)
            if existing is not None:
                if existing.content_hash != content_hash:
                    raise OperatorConflictError("operator versions are immutable")
                return OperatorCreateResult(existing, False)
            operator = OperatorVersion(
                **key,
                content_hash=content_hash,
                spec=serialized,
                status="review_required" if review_required else "approved",
                test_report=report,
            )
            session.add(operator)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise OperatorConflictError(
                    "the same ParserSpec content is already registered"
                ) from exc
            await session.refresh(operator)
            return OperatorCreateResult(operator, True)

    async def get_operator(
        self, *, tenant_id: str, parser_id: str, version: str
    ) -> OperatorVersion | None:
        async with self._session() as session:
            return await session.get(
                OperatorVersion,
                {"tenant_id": tenant_id, "parser_id": parser_id, "version": version},
            )

    async def list_operators(
        self, *, tenant_id: str, parser_id: str | None = None
    ) -> list[OperatorVersion]:
        query = select(OperatorVersion).where(OperatorVersion.tenant_id == tenant_id)
        if parser_id is not None:
            query = query.where(OperatorVersion.parser_id == parser_id)
        query = query.order_by(OperatorVersion.parser_id, OperatorVersion.created_at.desc())
        async with self._session() as session:
            result = await session.execute(query)
            return cast(list[OperatorVersion], list(result.scalars()))

    async def create_vendor_document(
        self,
        *,
        tenant_id: str,
        filename: str,
        content: str,
        vendor: str,
        hardware_type: str,
        model: str,
        firmware: str,
        content_type: str,
        sample_payloads: list[Any],
        source_metadata: dict[str, Any] | None = None,
    ) -> VendorDocumentRecord:
        document = VendorDocumentRecord(
            document_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            filename=filename,
            content_hash=hashlib.sha256(content.encode()).hexdigest(),
            content=content,
            vendor=vendor,
            hardware_type=hardware_type,
            model=model,
            firmware=firmware,
            content_type=content_type,
            sample_payloads=sample_payloads,
            source_metadata=source_metadata or {},
        )
        async with self._session() as session:
            session.add(document)
            await session.commit()
            await session.refresh(document)
            return document

    async def get_vendor_document(self, document_id: str) -> VendorDocumentRecord | None:
        async with self._session() as session:
            return await session.get(VendorDocumentRecord, document_id)

    async def review_operator(
        self,
        *,
        tenant_id: str,
        parser_id: str,
        version: str,
        approved: bool,
    ) -> OperatorVersion:
        async with self._transaction() as session:
            operator = await session.get(
                OperatorVersion,
                {"tenant_id": tenant_id, "parser_id": parser_id, "version": version},
                with_for_update=True,
            )
            if operator is None:
                raise OperatorNotFoundError("operator version not found")
            if operator.status != "review_required":
                raise OperatorConflictError("operator is not awaiting review")
            operator.status = "approved" if approved else "rejected"
            await session.flush()
            return operator

    async def activate_operator(
        self, *, tenant_id: str, parser_id: str, version: str
    ) -> OperatorVersion:
        async with self._operator_transaction(tenant_id) as session:
            operator = await session.get(
                OperatorVersion,
                {"tenant_id": tenant_id, "parser_id": parser_id, "version": version},
                with_for_update=True,
            )
            if operator is None:
                raise OperatorNotFoundError("operator version not found")
            if operator.status in {"review_required", "rejected"}:
                raise OperatorQualityGateError("operator must be approved before activation")
            if int(operator.test_report.get("failed", 1)) != 0:
                raise OperatorQualityGateError("ParserSpec self-tests must pass before activation")
            candidate_spec = ParserSpec.model_validate(operator.spec)
            await self._check_operator_overlap(session, tenant_id, candidate_spec)
            await session.execute(
                update(OperatorVersion)
                .where(
                    OperatorVersion.tenant_id == tenant_id,
                    OperatorVersion.parser_id == parser_id,
                    OperatorVersion.status == "active",
                    OperatorVersion.version != version,
                )
                .values(status="deprecated")
            )
            operator.status = "active"
            operator.activated_at = utc_now()
            await session.flush()
            return operator

    async def rollback_operator(self, *, tenant_id: str, parser_id: str) -> OperatorVersion:
        async with self._operator_transaction(tenant_id) as session:
            result = await session.execute(
                select(OperatorVersion)
                .where(
                    OperatorVersion.tenant_id == tenant_id,
                    OperatorVersion.parser_id == parser_id,
                )
                .order_by(OperatorVersion.activated_at.desc().nullslast())
                .with_for_update()
            )
            versions = list(result.scalars())
            active = next((item for item in versions if item.status == "active"), None)
            previous = next(
                (item for item in versions if item.status == "deprecated" and item.activated_at),
                None,
            )
            if active is None or previous is None:
                raise OperatorNotFoundError("no previous active operator version is available")
            await self._check_operator_overlap(
                session, tenant_id, ParserSpec.model_validate(previous.spec)
            )
            active.status = "rolled_back"
            previous.status = "active"
            previous.activated_at = utc_now()
            await session.flush()
            return previous

    async def resolve_active_operator(self, envelope: RawLogEnvelope) -> ParserSpec:
        async with self._session() as session:
            result = await session.execute(
                select(OperatorVersion).where(
                    OperatorVersion.tenant_id == envelope.tenant_id,
                    OperatorVersion.status == "active",
                )
            )
            matches = [
                ParserSpec.model_validate(item.spec)
                for item in result.scalars()
                if matcher_accepts(ParserSpec.model_validate(item.spec), envelope)
            ]
        if not matches:
            raise OperatorNotFoundError("no active ParserSpec matches the exact device identity")
        if len(matches) > 1:
            raise OperatorConflictError("multiple active ParserSpecs match the device identity")
        return matches[0]
