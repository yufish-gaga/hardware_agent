"""Environment-backed application settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from math import isfinite
from typing import Literal


def _as_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str = "postgresql+asyncpg://robolog:robolog@postgres:5432/robolog"
    initialize_database: bool = True
    embedded_worker: bool = False
    worker_poll_seconds: float = 0.25
    worker_batch_size: int = 20
    worker_lease_seconds: float = 30.0
    worker_max_attempts: int = 3
    worker_retry_base_seconds: float = 1.0
    worker_heartbeat_seconds: float = 5.0
    model_base_url: str | None = None
    model_api_key: str | None = None
    model_name: str | None = None
    model_input_cost_per_million: float = 0.0
    model_output_cost_per_million: float = 0.0
    model_timeout_seconds: float = 60.0
    model_max_attempts: int = 3
    model_max_concurrency: int = 4
    model_retry_base_seconds: float = 0.25
    model_circuit_failure_threshold: int = 5
    model_circuit_cooldown_seconds: float = 30.0
    otel_exporter_otlp_endpoint: str | None = None
    deployment_environment: str = "development"
    rag_enabled: bool = False
    reranker_enabled: bool = False
    vector_search: Literal["exact", "hnsw"] = "exact"
    queue_backend: Literal["postgres", "celery"] = "postgres"
    celery_broker_url: str | None = None

    def __post_init__(self) -> None:
        if self.vector_search not in {"exact", "hnsw"}:
            raise ValueError("ROBOLOG_VECTOR_SEARCH must be exact or hnsw")
        if self.queue_backend not in {"postgres", "celery"}:
            raise ValueError("ROBOLOG_QUEUE_BACKEND must be postgres or celery")
        if self.queue_backend == "celery" and not self.celery_broker_url:
            raise ValueError("Celery backend requires ROBOLOG_CELERY_BROKER_URL")
        if self.celery_broker_url and not self.celery_broker_url.startswith(
            ("amqp://", "amqps://", "memory://")
        ):
            raise ValueError("broker URL must use amqp:// or amqps:// (memory:// only for tests)")
        model_fields = ("model_base_url", "model_api_key", "model_name")
        for field in model_fields:
            value = getattr(self, field)
            if value is not None:
                object.__setattr__(self, field, value.strip() or None)
        configured = [getattr(self, field) is not None for field in model_fields]
        if any(configured) and not all(configured):
            raise ValueError(
                "ROBOLOG_MODEL_BASE_URL, ROBOLOG_MODEL_API_KEY and ROBOLOG_MODEL_NAME "
                "must be configured together"
            )
        if self.model_base_url and not self.model_base_url.startswith(("http://", "https://")):
            raise ValueError("ROBOLOG_MODEL_BASE_URL must use http:// or https://")
        if not isfinite(self.worker_poll_seconds) or self.worker_poll_seconds <= 0:
            raise ValueError("ROBOLOG_WORKER_POLL_SECONDS must be positive and finite")
        if self.worker_batch_size <= 0:
            raise ValueError("ROBOLOG_WORKER_BATCH_SIZE must be positive")
        durations = (
            ("ROBOLOG_WORKER_LEASE_SECONDS", self.worker_lease_seconds),
            ("ROBOLOG_WORKER_RETRY_BASE_SECONDS", self.worker_retry_base_seconds),
            ("ROBOLOG_WORKER_HEARTBEAT_SECONDS", self.worker_heartbeat_seconds),
        )
        for name, value in durations:
            if not isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be positive and finite")
        if self.worker_max_attempts <= 0:
            raise ValueError("ROBOLOG_WORKER_MAX_ATTEMPTS must be positive")
        prices = (self.model_input_cost_per_million, self.model_output_cost_per_million)
        if any(not isfinite(value) or value < 0 for value in prices):
            raise ValueError("model token prices must be non-negative and finite")
        model_durations = (
            self.model_timeout_seconds,
            self.model_circuit_cooldown_seconds,
        )
        if any(not isfinite(value) or value <= 0 for value in model_durations):
            raise ValueError("model timeout and circuit cooldown must be positive and finite")
        if not isfinite(self.model_retry_base_seconds) or self.model_retry_base_seconds < 0:
            raise ValueError("model retry base must be non-negative and finite")
        if (
            min(
                self.model_max_attempts,
                self.model_max_concurrency,
                self.model_circuit_failure_threshold,
            )
            <= 0
        ):
            raise ValueError("model gateway counts must be positive")

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            queue_backend=os.getenv("ROBOLOG_QUEUE_BACKEND", "postgres"),  # type: ignore[arg-type]
            celery_broker_url=os.getenv("ROBOLOG_CELERY_BROKER_URL") or None,
            vector_search=os.getenv("ROBOLOG_VECTOR_SEARCH", "exact"),  # type: ignore[arg-type]
            reranker_enabled=_as_bool(os.getenv("ROBOLOG_RERANKER_ENABLED", "false")),
            rag_enabled=_as_bool(os.getenv("ROBOLOG_RAG_ENABLED", "false")),
            database_url=os.getenv("ROBOLOG_DATABASE_URL", cls.database_url),
            initialize_database=_as_bool(os.getenv("ROBOLOG_INITIALIZE_DATABASE", "true")),
            embedded_worker=_as_bool(os.getenv("ROBOLOG_EMBEDDED_WORKER", "false")),
            worker_poll_seconds=float(os.getenv("ROBOLOG_WORKER_POLL_SECONDS", "0.25")),
            worker_batch_size=int(os.getenv("ROBOLOG_WORKER_BATCH_SIZE", "20")),
            worker_lease_seconds=float(os.getenv("ROBOLOG_WORKER_LEASE_SECONDS", "30")),
            worker_max_attempts=int(os.getenv("ROBOLOG_WORKER_MAX_ATTEMPTS", "3")),
            worker_retry_base_seconds=float(os.getenv("ROBOLOG_WORKER_RETRY_BASE_SECONDS", "1")),
            worker_heartbeat_seconds=float(os.getenv("ROBOLOG_WORKER_HEARTBEAT_SECONDS", "5")),
            model_base_url=os.getenv("ROBOLOG_MODEL_BASE_URL"),
            model_api_key=os.getenv("ROBOLOG_MODEL_API_KEY"),
            model_name=os.getenv("ROBOLOG_MODEL_NAME"),
            model_input_cost_per_million=float(
                os.getenv("ROBOLOG_MODEL_INPUT_COST_PER_MILLION", "0")
            ),
            model_output_cost_per_million=float(
                os.getenv("ROBOLOG_MODEL_OUTPUT_COST_PER_MILLION", "0")
            ),
            model_timeout_seconds=float(os.getenv("ROBOLOG_MODEL_TIMEOUT_SECONDS", "60")),
            model_max_attempts=int(os.getenv("ROBOLOG_MODEL_MAX_ATTEMPTS", "3")),
            model_max_concurrency=int(os.getenv("ROBOLOG_MODEL_MAX_CONCURRENCY", "4")),
            model_retry_base_seconds=float(os.getenv("ROBOLOG_MODEL_RETRY_BASE_SECONDS", "0.25")),
            model_circuit_failure_threshold=int(
                os.getenv("ROBOLOG_MODEL_CIRCUIT_FAILURE_THRESHOLD", "5")
            ),
            model_circuit_cooldown_seconds=float(
                os.getenv("ROBOLOG_MODEL_CIRCUIT_COOLDOWN_SECONDS", "30")
            ),
            otel_exporter_otlp_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"),
            deployment_environment=os.getenv("ROBOLOG_DEPLOYMENT_ENVIRONMENT", "development"),
        )
