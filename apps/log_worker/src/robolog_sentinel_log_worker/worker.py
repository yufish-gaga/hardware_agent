"""Validate queued envelopes and persist them exactly once."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime

from opentelemetry.trace import Status, StatusCode
from pydantic import ValidationError

from robolog_sentinel_control_api.repository import (
    IdempotencyConflictError,
    LeaseLostError,
    LogRepository,
    OperatorConflictError,
    OperatorNotFoundError,
)
from robolog_sentinel_event_worker import EventPipeline
from robolog_sentinel_observability import (
    candidate_events,
    incidents,
    processing_duration,
    processing_span,
)
from robolog_sentinel_operator_sdk import ParserInterpreter
from robolog_sentinel_schemas import ErrorCode, ErrorDetail, RawLogEnvelope, payload_sha256

logger = logging.getLogger(__name__)


class LogWorker:
    def __init__(
        self,
        repository: LogRepository,
        *,
        poll_seconds: float = 0.25,
        batch_size: int = 20,
        lease_seconds: float = 30.0,
        max_attempts: int = 3,
        retry_base_seconds: float = 1.0,
        heartbeat_seconds: float = 5.0,
        worker_id: str | None = None,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        if lease_seconds <= 0 or retry_base_seconds <= 0 or heartbeat_seconds <= 0:
            raise ValueError("worker durations must be positive")
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        self._repository = repository
        self._poll_seconds = poll_seconds
        self._batch_size = batch_size
        self._lease_seconds = lease_seconds
        self._max_attempts = max_attempts
        self._retry_base_seconds = retry_base_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._worker_id = worker_id or f"worker-{uuid.uuid4()}"
        self._started_at = datetime.now(UTC)
        self._last_heartbeat = 0.0
        self._wake_up = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._interpreter = ParserInterpreter()
        self._event_pipeline = EventPipeline(repository)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self.run_forever(), name="robolog-log-worker")

    async def stop(self) -> None:
        self._stop.set()
        self._wake_up.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def notify(self) -> None:
        self._wake_up.set()

    async def run_forever(self) -> None:
        logger.info("log worker started")
        while not self._stop.is_set():
            await self._heartbeat_if_due()
            try:
                processed = await self.drain_once()
            except Exception:
                logger.exception("worker polling cycle failed")
                processed = 0
            if processed == 0:
                self._wake_up.clear()
                try:
                    await asyncio.wait_for(self._wake_up.wait(), timeout=self._poll_seconds)
                except TimeoutError:
                    pass

    async def drain_once(self) -> int:
        processed = 0
        for _ in range(self._batch_size):
            job = await self._repository.claim_pending(
                worker_id=self._worker_id,
                lease_seconds=self._lease_seconds,
                max_attempts=self._max_attempts,
            )
            if job is None:
                break
            renewer = asyncio.create_task(
                self._renew_lease(job.job_id, getattr(job, "attempts", 1)),
                name=f"renew-lease-{job.job_id}",
            )
            try:
                await self._process(job.job_id, job.request_payload, getattr(job, "attempts", 1))
            finally:
                renewer.cancel()
                with suppress(asyncio.CancelledError):
                    await renewer
            processed += 1
        return processed

    async def _renew_lease(self, job_id: str, generation: int) -> None:
        renew = getattr(self._repository, "renew_lease", None)
        if renew is None:
            return
        interval = max(0.1, self._lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            try:
                renewed = await renew(
                    job_id,
                    worker_id=self._worker_id,
                    lease_seconds=self._lease_seconds,
                    generation=generation,
                )
            except Exception:
                logger.exception("could not renew ingestion lease", extra={"job_id": job_id})
                continue
            await self._heartbeat_if_due()
            if not renewed:
                logger.warning(
                    "worker lost ingestion lease",
                    extra={"job_id": job_id, "worker_id": self._worker_id},
                )
                return

    async def _heartbeat_if_due(self) -> None:
        heartbeat = getattr(self._repository, "heartbeat", None)
        now = time.monotonic()
        if heartbeat is None or now - self._last_heartbeat < self._heartbeat_seconds:
            return
        try:
            await heartbeat(self._worker_id, started_at=self._started_at)
            self._last_heartbeat = now
        except Exception:
            logger.exception(
                "could not persist worker heartbeat", extra={"worker_id": self._worker_id}
            )

    @asynccontextmanager
    async def _event_lock(
        self, envelope: RawLogEnvelope, job_id: str, generation: int
    ) -> AsyncIterator[None]:
        transaction = getattr(self._repository, "processing_transaction", None)
        if transaction is not None and hasattr(self._repository, "_sessions"):
            async with transaction(
                job_id=job_id,
                worker_id=self._worker_id,
                generation=generation,
                tenant_id=envelope.tenant_id,
                robot_id=envelope.robot_id,
            ):
                yield
            return
        lock = getattr(self._repository, "event_lock", None)
        if lock is None:
            yield
            return
        async with lock(tenant_id=envelope.tenant_id, robot_id=envelope.robot_id):
            yield

    async def _finish_failure(self, job_id: str, detail: ErrorDetail, generation: int) -> None:
        try:
            await self._repository.finish_failure(
                job_id,
                detail.model_dump(mode="json"),
                max_attempts=self._max_attempts,
                retry_base_seconds=self._retry_base_seconds,
                worker_id=self._worker_id,
                generation=generation,
            )
        except LeaseLostError:
            logger.warning(
                "discarding stale failure after lease loss",
                extra={"job_id": job_id, "worker_id": self._worker_id},
            )
        except Exception:
            logger.exception("could not persist ingestion failure", extra={"job_id": job_id})

    async def _process(self, job_id: str, payload: dict[str, object], generation: int = 1) -> None:
        started = time.perf_counter()
        result = "failed"
        error_code = "none"
        try:
            envelope = RawLogEnvelope.model_validate(payload)
        except ValidationError as exc:
            detail = ErrorDetail(
                code=ErrorCode.INVALID_ENVELOPE,
                message="raw log envelope validation failed",
                context={"validation_errors": exc.errors(include_input=False)},
            )
            await self._finish_failure(job_id, detail, generation)
            error_code = detail.code.value
            processing_duration.record(
                (time.perf_counter() - started) * 1_000,
                {"result": result, "error_code": error_code},
            )
            return

        if envelope.raw_hash != payload_sha256(envelope.payload):
            detail = ErrorDetail(
                code=ErrorCode.INVALID_ENVELOPE,
                message="raw_hash does not match the canonical payload SHA-256",
            )
            await self._finish_failure(job_id, detail, generation)
            processing_duration.record(
                (time.perf_counter() - started) * 1_000,
                {"result": result, "error_code": detail.code.value},
            )
            return

        with processing_span(envelope, job_id) as span:
            try:
                async with self._event_lock(envelope, job_id, generation):
                    if hasattr(self._repository, "_sessions"):
                        existing = await self._repository.get_raw_log(envelope.raw_log_id)
                        if existing is not None:
                            await self._repository.finish_success(
                                job_id, envelope.model_dump(), worker_id=self._worker_id
                            )
                            span.set_attribute("robolog.result", "succeeded")
                            processing_duration.record(
                                (time.perf_counter() - started) * 1_000,
                                {
                                    "result": "succeeded",
                                    "error_code": "none",
                                    "hardware_type": envelope.hardware_type.value,
                                },
                            )
                            return
                    canonical = None
                    if getattr(self._repository, "registry_enabled", False):
                        spec = await self._repository.resolve_active_operator(envelope)
                        canonical = self._interpreter.parse(spec, envelope)
                        span.set_attribute("robolog.operator.id", spec.metadata.parser_id)
                        span.set_attribute("robolog.operator.version", spec.metadata.version)
                    if canonical is not None:
                        detection = await self._event_pipeline.process(canonical)
                        await self._repository.finish_processed(
                            job_id,
                            envelope.model_dump(),
                            canonical,
                            detection.candidate_events,
                            detection.incident,
                            worker_id=self._worker_id,
                        )
                        candidate_events.add(len(detection.candidate_events))
                        if detection.incident is not None:
                            incidents.add(1, {"severity": detection.incident.severity.value})
                    else:
                        await self._repository.finish_success(
                            job_id, envelope.model_dump(), worker_id=self._worker_id
                        )
                result = "succeeded"
            except LeaseLostError:
                logger.warning(
                    "discarding stale ingestion result after lease loss",
                    extra={"job_id": job_id, "worker_id": self._worker_id},
                )
                error_code = "LEASE_LOST"
            except OperatorNotFoundError as exc:
                detail = ErrorDetail(code=ErrorCode.OPERATOR_NOT_FOUND, message=str(exc))
                error_code = detail.code.value
                await self._finish_failure(job_id, detail, generation)
            except OperatorConflictError as exc:
                detail = ErrorDetail(code=ErrorCode.OPERATOR_INCOMPATIBLE, message=str(exc))
                error_code = detail.code.value
                await self._finish_failure(job_id, detail, generation)
            except ValueError as exc:
                detail = ErrorDetail(code=ErrorCode.OPERATOR_INCOMPATIBLE, message=str(exc))
                error_code = detail.code.value
                await self._finish_failure(job_id, detail, generation)
            except IdempotencyConflictError as exc:
                detail = ErrorDetail(code=ErrorCode.DUPLICATE_LOG, message=str(exc))
                error_code = detail.code.value
                await self._finish_failure(job_id, detail, generation)
            except Exception as exc:
                logger.exception("unexpected ingestion failure", extra={"job_id": job_id})
                detail = ErrorDetail(
                    code=ErrorCode.INTERNAL_ERROR,
                    message=f"unexpected persistence failure: {type(exc).__name__}",
                    retryable=True,
                )
                error_code = detail.code.value
                await self._finish_failure(job_id, detail, generation)
            span.set_attribute("robolog.result", result)
            if error_code != "none":
                span.set_attribute("error.type", error_code)
                span.set_status(Status(StatusCode.ERROR, error_code))
        processing_duration.record(
            (time.perf_counter() - started) * 1_000,
            {
                "result": result,
                "error_code": error_code,
                "hardware_type": envelope.hardware_type.value,
            },
        )
