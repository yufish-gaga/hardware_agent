from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from robolog_sentinel_schemas import RawLogEnvelope


@given(sequence_no=st.integers(min_value=0, max_value=2**63 - 1))
def test_non_negative_sequence_numbers_round_trip(sequence_no: int) -> None:
    envelope = RawLogEnvelope(
        raw_log_id=f"raw-{sequence_no}",
        tenant_id="tenant_demo",
        robot_id="robot-001",
        component_id="motor-001",
        hardware_type="motor",
        vendor="aurora",
        model="AR-M1",
        firmware="1.2.0",
        event_time=datetime(2026, 10, 8, tzinfo=UTC),
        observed_time=datetime(2026, 10, 8, tzinfo=UTC),
        sequence_no=sequence_no,
        content_type="application/json",
        payload={"value": sequence_no},
        correlation_id="property-test",
        raw_hash="a" * 64,
    )

    assert RawLogEnvelope.model_validate_json(envelope.model_dump_json()).sequence_no == sequence_no


@given(sequence_no=st.integers(max_value=-1))
def test_negative_sequence_numbers_are_always_rejected(sequence_no: int) -> None:
    try:
        RawLogEnvelope(
            raw_log_id="raw-negative",
            tenant_id="tenant_demo",
            robot_id="robot-001",
            component_id="motor-001",
            hardware_type="motor",
            vendor="aurora",
            model="AR-M1",
            firmware="1.2.0",
            event_time=datetime(2026, 10, 8, tzinfo=UTC),
            observed_time=datetime(2026, 10, 8, tzinfo=UTC),
            sequence_no=sequence_no,
            content_type="application/json",
            payload={"value": 1},
            correlation_id="property-test",
            raw_hash="a" * 64,
        )
    except ValidationError:
        return
    raise AssertionError("negative sequence number was accepted")
