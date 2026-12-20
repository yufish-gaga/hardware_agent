"""One pinned BGE replica, bounded to one background inference at a time."""

from __future__ import annotations

import asyncio
import importlib
import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any

MODEL = "BAAI/bge-small-zh-v1.5"
REVISION = "7999e1d"
DIMENSIONS = 512
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："  # noqa: RUF001
INDEX_VERSION = "bge-zh-7999e1d-split1"


def validate_vector(vector: list[float]) -> list[float]:
    if len(vector) != DIMENSIONS or not all(math.isfinite(value) for value in vector):
        raise ValueError("embedding must contain 512 finite values")
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        raise ValueError("zero embedding is invalid")
    return [value / norm for value in vector]


class BGEEmbedding:
    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bge")
        self._model: Any = None
        self._gate = asyncio.Semaphore(1)

    def _encode(self, texts: list[str]) -> list[list[float]]:
        if self._model is None:
            self._model = importlib.import_module("sentence_transformers").SentenceTransformer(
                MODEL, revision=REVISION, device="cpu"
            )
            self._model.max_seq_length = 512
        for value in texts:
            if len(self._model.tokenizer.encode(value, add_special_tokens=True)) > 512:
                raise ValueError("knowledge entry exceeds BGE token limit; split the source entry")
        return [
            validate_vector(list(row))
            for row in self._model.encode(
                texts,
                normalize_embeddings=True,
                batch_size=16,
            ).tolist()
        ]

    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        inputs = [QUERY_INSTRUCTION + value if query else value for value in texts]
        async with self._gate:
            return await asyncio.get_running_loop().run_in_executor(
                self._executor, self._encode, inputs
            )

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
