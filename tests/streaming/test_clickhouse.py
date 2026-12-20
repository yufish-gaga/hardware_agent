import asyncio
from typing import Any

import pytest

from robolog_sentinel_stream_worker.clickhouse import ClickHouseClient


class FakeResponse:
    def __init__(self, data: list[dict[str, Any]] | None = None) -> None:
        self._data = data or []

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict[str, Any]:
        return {"data": self._data}


class FakeHttpClient:
    def __init__(self, **_kwargs: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def post(self, path: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"path": path, **kwargs})
        data = [{"records": 1}] if kwargs.get("content") == b"SELECT 1" else []
        return FakeResponse(data)

    async def aclose(self) -> None:
        self.closed = True


def test_clickhouse_adapter_validates_tables_and_encodes_json(monkeypatch: Any) -> None:
    async def scenario() -> None:
        fake = FakeHttpClient()
        monkeypatch.setattr(
            "robolog_sentinel_stream_worker.clickhouse.httpx.AsyncClient",
            lambda **_kwargs: fake,
        )
        client = ClickHouseClient(
            url="http://clickhouse:8123/",
            database="robolog_stream",
            user="robolog",
            password="secret",
        )

        await client.insert("raw_logs", [])
        assert fake.calls == []
        with pytest.raises(ValueError, match="unsupported"):
            await client.insert("unknown", [{"id": 1}])

        await client.insert("raw_logs", [{"raw_log_id": "raw-1", "value": "温度"}])
        insert = fake.calls[0]
        assert insert["path"] == "/"
        assert insert["params"]["query"] == "INSERT INTO raw_logs FORMAT JSONEachRow"
        assert "温度" in insert["content"].decode()

        rows = await client.query("SELECT 1")
        assert rows == [{"records": 1}]
        assert fake.calls[1]["params"]["default_format"] == "JSON"

        await client.close()
        assert fake.closed

    asyncio.run(scenario())
