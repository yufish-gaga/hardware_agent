"""Keep complete Markdown fault entries and their original line numbers."""

from __future__ import annotations

import re
from dataclasses import dataclass

SPLIT_VERSION = "1.1.0"
ERROR_PATTERN = re.compile(r"\b(?:E_[A-Z0-9_]+|ERR_[A-Z0-9_]+|0x[0-9A-Fa-f]+)\b")


@dataclass(frozen=True)
class TextChunk:
    content: str
    start_line: int
    end_line: int
    error_codes: list[str]


def split_document(content: str, *, max_chars: int = 450) -> list[TextChunk]:
    if max_chars < 1:
        raise ValueError("chunk limit must be positive")
    lines = content.splitlines()
    blocks: list[tuple[int, list[str]]] = []
    start = 1
    block: list[str] = []
    for number, line in enumerate(lines, 1):
        if re.match(r"^#{1,6}\s", line) and block:
            blocks.append((start, block))
            start, block = number, []
        block.append(line)
    if block:
        blocks.append((start, block))
    result: list[TextChunk] = []
    for first, values in blocks:
        text = "\n".join(values)
        if not text.strip():
            continue
        groups = [(first, values)]
        if len(text) > max_chars:
            if ERROR_PATTERN.search(values[0]):
                raise ValueError(
                    f"fault entry at line {first} exceeds {max_chars} characters; add headings"
                )
            groups = []
            current: list[str] = []
            current_start = first
            size = 0
            for offset, line in enumerate(values):
                if len(line) > max_chars:
                    raise ValueError(
                        f"entry at line {first + offset} exceeds {max_chars} characters; "
                        "wrap the source line"
                    )
                if current and size + len(line) + 1 > max_chars:
                    groups.append((current_start, current))
                    current, current_start, size = [], first + offset, 0
                current.append(line)
                size += len(line) + 1
            if current:
                groups.append((current_start, current))
        for begin, group in groups:
            value = "\n".join(group)
            if value.strip():
                result.append(
                    TextChunk(
                        value,
                        begin,
                        begin + len(group) - 1,
                        sorted(set(ERROR_PATTERN.findall(value))),
                    )
                )
    if not result:
        raise ValueError("knowledge document has no content")
    return result
