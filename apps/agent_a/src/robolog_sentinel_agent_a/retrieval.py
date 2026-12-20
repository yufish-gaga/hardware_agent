"""Select bounded parser documentation while retaining original source line ranges."""

from __future__ import annotations

import asyncio
import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from robolog_sentinel_knowledge.search import bm25

from .models import VendorDocument

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="parser-context")

FULL_TEXT_LIMIT = 6000
CONTEXT_LIMIT = 16000
CHUNK_LIMIT = 1800


@dataclass(frozen=True)
class DocumentExcerpt:
    content: str
    line_start: int
    line_end: int


@dataclass(frozen=True)
class DocumentSelection:
    mode: Literal["full_text", "retrieved"]
    content_hash: str
    excerpts: list[DocumentExcerpt]


def parser_context(
    document: VendorDocument,
    *,
    previous_spec: dict[str, Any] | None = None,
    validation_errors: list[str] | None = None,
) -> DocumentSelection:
    lines = document.content.splitlines()
    content_hash = hashlib.sha256(document.content.encode()).hexdigest()
    if len(document.content) <= FULL_TEXT_LIMIT:
        return DocumentSelection(
            "full_text", content_hash, [DocumentExcerpt(document.content, 1, len(lines))]
        )
    chunks: list[DocumentExcerpt] = []
    block: list[str] = []
    size = 0
    start = 1
    for number, line in enumerate(lines, 1):
        if len(line) > CHUNK_LIMIT:
            raise ValueError(
                f"document line {number} exceeds the parser context limit; wrap the source line"
            )
        if block and (size + len(line) + 1 > CHUNK_LIMIT or re.match(r"^#{1,6}\s", line)):
            chunks.append(DocumentExcerpt("\n".join(block), start, number - 1))
            block, size, start = [], 0, number
        block.append(line)
        size += len(line) + 1
    if block:
        chunks.append(DocumentExcerpt("\n".join(block), start, len(lines)))
    terms = [
        document.vendor,
        document.model,
        document.firmware,
        "field firmware format timestamp sequence unit enum 字段 固件 格式 单位 错误码",
    ]
    for sample in document.sample_payloads:
        terms.extend(
            sample.keys() if isinstance(sample, dict) else re.findall(r"([A-Za-z_]\w*)\s*=", sample)
        )
    if previous_spec is not None:
        terms.extend(item.get("target", "") for item in previous_spec.get("extractors", []))
    terms.extend((validation_errors or [])[:20])
    scores = bm25(" ".join(terms), [chunk.content for chunk in chunks])
    ranked = sorted(
        range(len(chunks)), key=lambda index: (-scores[index], chunks[index].line_start)
    )
    selected = {0}
    used = len(chunks[0].content)
    for index in ranked:
        if index in selected or scores[index] <= 0:
            continue
        if used + len(chunks[index].content) > CONTEXT_LIMIT:
            continue
        selected.add(index)
        used += len(chunks[index].content)
    return DocumentSelection(
        "retrieved", content_hash, [chunks[index] for index in sorted(selected)]
    )


def context_payload(selection: DocumentSelection) -> dict[str, Any]:
    return {
        "mode": selection.mode,
        "content_hash": selection.content_hash,
        "excerpts": [
            {"line_start": item.line_start, "line_end": item.line_end, "content": item.content}
            for item in selection.excerpts
        ],
    }


def context_ranges(selection: DocumentSelection) -> list[list[int]]:
    return [[item.line_start, item.line_end] for item in selection.excerpts]


async def select_parser_context(
    document: VendorDocument,
    *,
    previous_spec: dict[str, Any] | None = None,
    validation_errors: list[str] | None = None,
) -> DocumentSelection:
    if len(document.content) <= FULL_TEXT_LIMIT:
        return parser_context(
            document, previous_spec=previous_spec, validation_errors=validation_errors
        )

    return await asyncio.get_running_loop().run_in_executor(
        _executor,
        partial(
            parser_context,
            document,
            previous_spec=previous_spec,
            validation_errors=validation_errors,
        ),
    )
