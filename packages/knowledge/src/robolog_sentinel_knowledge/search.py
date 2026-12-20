"""Deterministic lexical retrieval for Chinese prose and protocol field names."""

from __future__ import annotations

import math
import re
from collections import Counter


def tokens(text: str) -> list[str]:
    result = re.findall(r"[a-z0-9_]+", text.lower())
    for phrase in re.findall(r"[\u4e00-\u9fff]+", text):
        result.extend(phrase[index : index + 2] for index in range(len(phrase) - 1))
        if len(phrase) == 1:
            result.append(phrase)
    return result


def bm25(query: str, documents: list[str]) -> list[float]:
    counts = [Counter(tokens(document)) for document in documents]
    if not counts:
        return []
    lengths = [sum(count.values()) for count in counts]
    average = sum(lengths) / len(lengths) or 1
    terms = set(tokens(query))
    frequency = {term: sum(term in count for count in counts) for term in terms}
    result = []
    for count, length in zip(counts, lengths, strict=True):
        score = 0.0
        for term in terms:
            tf = count[term]
            if not tf:
                continue
            idf = math.log(1 + (len(counts) - frequency[term] + 0.5) / (frequency[term] + 0.5))
            score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * length / average))
        result.append(score)
    return result
