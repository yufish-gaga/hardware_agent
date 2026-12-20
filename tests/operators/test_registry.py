import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from robolog_sentinel_control_api.db import Database
from robolog_sentinel_control_api.repository import (
    LogRepository,
    OperatorConflictError,
    OperatorNotFoundError,
    OperatorQualityGateError,
)
from robolog_sentinel_schemas import ParserSpec, RawLogEnvelope


async def _tick() -> None:
    # This keeps Anaconda's event loop responsive to aiosqlite worker callbacks.
    while True:
        await asyncio.sleep(0.001)


def test_registry_activation_resolution_and_rollback(
    tmp_path: Path,
    parser_spec_data: dict[str, object],
    raw_envelope_data: dict[str, object],
) -> None:
    async def scenario() -> None:
        ticker = asyncio.create_task(_tick())
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'registry.db'}")
        await database.initialize()
        repository = LogRepository(database.sessions)
        await repository.bootstrap_builtin_operators()

        builtins = await repository.list_operators(tenant_id="tenant_demo")
        assert len(builtins) == 2
        assert {item.status for item in builtins} == {"active"}
        resolved = await repository.resolve_active_operator(
            RawLogEnvelope.model_validate(raw_envelope_data)
        )
        assert resolved.metadata.parser_id == "builtin-aurora"
        await database.dispose()

        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'lifecycle.db'}")
        await database.initialize()
        repository = LogRepository(database.sessions)
        v1 = ParserSpec.model_validate(parser_spec_data)
        created = await repository.register_operator(tenant_id="tenant_demo", spec=v1)
        duplicate = await repository.register_operator(tenant_id="tenant_demo", spec=v1)
        assert created.created is True
        assert duplicate.created is False
        await repository.activate_operator(
            tenant_id="tenant_demo", parser_id="aurora-motor", version="1.0.0"
        )

        overlapping_data = deepcopy(parser_spec_data)
        overlapping_data["metadata"]["parser_id"] = "another-aurora-motor"  # type: ignore[index]
        overlapping = ParserSpec.model_validate(overlapping_data)
        await repository.register_operator(tenant_id="tenant_demo", spec=overlapping)
        with pytest.raises(OperatorConflictError, match="overlaps"):
            await repository.activate_operator(
                tenant_id="tenant_demo", parser_id="another-aurora-motor", version="1.0.0"
            )

        v2_data = deepcopy(parser_spec_data)
        v2_data["metadata"]["version"] = "1.1.0"  # type: ignore[index]
        v2_data["metadata"]["description"] = "updated mapping"  # type: ignore[index]
        v2 = ParserSpec.model_validate(v2_data)
        await repository.register_operator(tenant_id="tenant_demo", spec=v2)
        await repository.activate_operator(
            tenant_id="tenant_demo", parser_id="aurora-motor", version="1.1.0"
        )
        rolled_back = await repository.rollback_operator(
            tenant_id="tenant_demo", parser_id="aurora-motor"
        )
        assert rolled_back.version == "1.0.0"
        assert rolled_back.status == "active"

        changed_v1 = deepcopy(parser_spec_data)
        changed_v1["metadata"]["description"] = "mutated immutable version"  # type: ignore[index]
        with pytest.raises(OperatorConflictError, match="immutable"):
            await repository.register_operator(
                tenant_id="tenant_demo", spec=ParserSpec.model_validate(changed_v1)
            )
        with pytest.raises(OperatorNotFoundError, match="previous"):
            await repository.rollback_operator(tenant_id="tenant_demo", parser_id="builtin-nebula")
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())


def test_registry_rejects_failed_parser_self_tests(
    tmp_path: Path, parser_spec_data: dict[str, object]
) -> None:
    async def scenario() -> None:
        ticker = asyncio.create_task(_tick())
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'quality.db'}")
        await database.initialize()
        repository = LogRepository(database.sessions)
        data = deepcopy(parser_spec_data)
        data["metadata"]["parser_id"] = "bad-parser"  # type: ignore[index]
        data["test_cases"][0]["expected_attributes"] = {"rpm": 999}  # type: ignore[index]
        spec = ParserSpec.model_validate(data)
        await repository.register_operator(tenant_id="tenant_demo", spec=spec)

        with pytest.raises(OperatorQualityGateError, match="self-tests"):
            await repository.activate_operator(
                tenant_id="tenant_demo", parser_id="bad-parser", version="1.0.0"
            )
        with pytest.raises(OperatorNotFoundError, match="no active"):
            await repository.resolve_active_operator(
                RawLogEnvelope.model_validate(
                    {
                        "raw_log_id": "missing-operator",
                        "tenant_id": "another-tenant",
                        "robot_id": "robot-1",
                        "component_id": "motor-1",
                        "hardware_type": "motor",
                        "vendor": "aurora",
                        "model": "AR-M1",
                        "firmware": "1.2.0",
                        "event_time": "2026-10-08T01:00:00Z",
                        "observed_time": "2026-10-08T01:00:01Z",
                        "sequence_no": 1,
                        "content_type": "application/json",
                        "payload": {"rpm": 1},
                        "correlation_id": "corr-1",
                        "raw_hash": "a" * 64,
                    }
                )
            )
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())


def test_registry_requires_agent_drafts_to_be_reviewed(
    tmp_path: Path, parser_spec_data: dict[str, object]
) -> None:
    async def scenario() -> None:
        ticker = asyncio.create_task(_tick())
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'approval.db'}")
        await database.initialize()
        repository = LogRepository(database.sessions)
        spec = ParserSpec.model_validate(parser_spec_data)
        await repository.register_operator(tenant_id="tenant_demo", spec=spec, review_required=True)

        with pytest.raises(OperatorQualityGateError, match="approved"):
            await repository.activate_operator(
                tenant_id="tenant_demo", parser_id="aurora-motor", version="1.0.0"
            )

        await repository.review_operator(
            tenant_id="tenant_demo",
            parser_id="aurora-motor",
            version="1.0.0",
            approved=True,
        )
        activated = await repository.activate_operator(
            tenant_id="tenant_demo", parser_id="aurora-motor", version="1.0.0"
        )
        assert activated.status == "active"
        await database.dispose()
        ticker.cancel()

    asyncio.run(scenario())
