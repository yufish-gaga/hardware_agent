"""Optional single-replica cross-encoder, independent of the log processing loop."""

from __future__ import annotations

import asyncio
import importlib
import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .models import KnowledgeChunk

RERANKER_MODEL = "BAAI/bge-reranker-base"
RERANKER_REVISION = "2cfc18c"


class BGEReranker:
    def __init__(self) -> None:
        self._model: Any = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reranker")
        self._gate = asyncio.Semaphore(1)

    def _score(self, query: str, contents: list[str]) -> list[float]:
        if self._model is None:
            self._model = importlib.import_module("sentence_transformers").CrossEncoder(
                RERANKER_MODEL, revision=RERANKER_REVISION, device="cpu", max_length=512
            )
        values = [
            float(value)
            for value in self._model.predict(
                [(query, content) for content in contents], batch_size=8, show_progress_bar=False
            )
        ]
        if len(values) != len(contents) or any(
            not math.isfinite(value) or not 0 <= value <= 1 for value in values
        ):
            raise ValueError("reranker returned invalid normalized scores")
        return values

    async def rerank(self, query: str, chunks: list[KnowledgeChunk]) -> list[KnowledgeChunk]:
        if not chunks:
            return []
        async with self._gate:
            values = await asyncio.get_running_loop().run_in_executor(
                self._executor, self._score, query, [chunk.content for chunk in chunks]
            )
        ranked = [
            chunk.model_copy(
                update={
                    "rerank_score": score,
                    "reranker_model": RERANKER_MODEL,
                    "reranker_revision": RERANKER_REVISION,
                }
            )
            for chunk, score in zip(chunks, values, strict=True)
        ]
        return sorted(ranked, key=lambda chunk: (-(chunk.rerank_score or 0), chunk.chunk_id))

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
