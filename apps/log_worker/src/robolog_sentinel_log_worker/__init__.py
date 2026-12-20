"""Deterministic task-table consumer for raw log ingestion."""

from .worker import LogWorker

__all__ = ["LogWorker"]
