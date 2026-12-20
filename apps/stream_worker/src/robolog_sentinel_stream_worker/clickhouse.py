"""Small ClickHouse HTTP adapter; no database client is needed for this experiment."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

import httpx

_TABLES = {"raw_logs", "canonical_logs", "candidate_events", "processing_errors"}


class ClickHouseClient:
    def __init__(
        self,
        *,
        url: str,
        database: str,
        user: str,
        password: str,
        timeout_seconds: float = 30,
    ) -> None:
        self._database = database
        self._client = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            auth=(user, password),
            timeout=timeout_seconds,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def insert(self, table: str, rows: Iterable[dict[str, Any]]) -> None:
        if table not in _TABLES:
            raise ValueError(f"unsupported ClickHouse table: {table}")
        payload = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
        if not payload:
            return
        response = await self._client.post(
            "/",
            params={
                "database": self._database,
                "query": f"INSERT INTO {table} FORMAT JSONEachRow",
            },
            content=payload.encode(),
            headers={"content-type": "application/x-ndjson"},
        )
        response.raise_for_status()

    async def query(self, sql: str) -> list[dict[str, Any]]:
        response = await self._client.post(
            "/",
            params={"database": self._database, "default_format": "JSON"},
            content=sql.encode(),
        )
        response.raise_for_status()
        return list(response.json()["data"])
