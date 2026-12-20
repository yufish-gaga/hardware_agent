"""Offline or incremental indexing with atomic activation."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from contextlib import suppress
from typing import Protocol

from robolog_sentinel_control_api.db import KnowledgeIndexJob, utc_now
from robolog_sentinel_control_api.repository import LeaseLostError, LogRepository

from .chunking import SPLIT_VERSION, split_document
from .embedding import INDEX_VERSION, MODEL, REVISION
from .models import KnowledgeChunk, KnowledgeDocument
from .repository import KnowledgeRepository


class Embedder(Protocol):
    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]: ...


class KnowledgeIndexer:
    def __init__(self, repository: KnowledgeRepository, embedding: Embedder) -> None:
        self.repository = repository
        self.embedding = embedding
        self._last_heartbeat = 0.0
        self._started_at = utc_now()

    async def _renew(self, claim: KnowledgeIndexJob) -> None:
        while True:
            await asyncio.sleep(10)
            try:
                if not await self.repository.renew_index(claim):
                    return
                await LogRepository(self.repository.sessions).heartbeat(
                    "index-" + str(claim.locked_by), started_at=self._started_at
                )
            except Exception:
                logging.exception("index lease renewal failed")

    async def drain_once(self, *, worker_id: str = "offline-indexer") -> int:
        if time.monotonic() - self._last_heartbeat >= 5:
            await LogRepository(self.repository.sessions).heartbeat(
                "index-" + worker_id, started_at=self._started_at
            )
            self._last_heartbeat = time.monotonic()
        claim = await self.repository.claim_index(worker_id=worker_id)
        if claim is None:
            return 0
        renewer = asyncio.create_task(self._renew(claim))
        try:
            if claim.index_version != INDEX_VERSION:
                raise ValueError(
                    "unsupported index space; rebuild using the pinned embedding version"
                )
            record = await self.repository.get_document(claim.document_id)
            if record is None or record.approved_at is None or record.review_status != "approved":
                raise ValueError("document is not approved")
            doc = KnowledgeDocument.model_validate(record.document)
            parts = split_document(doc.content)
            chunks = [
                KnowledgeChunk(
                    chunk_id=hashlib.sha256(
                        f"{claim.document_id}:{INDEX_VERSION}:{part.start_line}".encode()
                    ).hexdigest(),
                    document_id=claim.document_id,
                    tenant_id=doc.tenant_id,
                    content=part.content,
                    content_hash=hashlib.sha256(part.content.encode()).hexdigest(),
                    source=doc.source,
                    source_version=doc.source_version,
                    vendor=doc.vendor,
                    hardware_type=doc.hardware_type,
                    model=doc.model,
                    firmware=doc.firmware,
                    start_line=part.start_line,
                    end_line=part.end_line,
                    error_codes=part.error_codes,
                    index_version=INDEX_VERSION,
                    split_version=SPLIT_VERSION,
                    embedding_model=MODEL,
                    embedding_revision=REVISION,
                    source_incident_id=doc.source_incident_id,
                    source_page=next(
                        (
                            page.page
                            for page in doc.source_metadata.pages
                            if page.line_start <= part.start_line <= page.line_end
                        ),
                        None,
                    )
                    if doc.source_metadata
                    else None,
                    approved_at=record.approved_at,
                )
                for part in parts
            ]
            vectors = await self.embedding.encode([part.content for part in parts])
            await self.repository.publish_index(claim, chunks, vectors)
        except LeaseLostError:
            return 1
        except Exception as exc:
            try:
                await self.repository.fail_index(claim, f"{type(exc).__name__}: {exc}"[:1000])
            except LeaseLostError:
                pass
        finally:
            renewer.cancel()
            with suppress(asyncio.CancelledError):
                await renewer
        return 1
