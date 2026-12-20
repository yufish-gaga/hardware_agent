import pytest

from robolog_sentinel_control_api.config import Settings


def test_blank_model_settings_are_normalized_to_disabled() -> None:
    settings = Settings(model_base_url=" ", model_api_key="", model_name=None)

    assert settings.model_base_url is None
    assert settings.model_api_key is None
    assert settings.model_name is None


def test_partial_model_settings_fail_fast() -> None:
    with pytest.raises(ValueError, match="must be configured together"):
        Settings(
            model_base_url="https://models.example/v1",
            model_api_key="secret",
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"model_base_url": "models.example/v1", "model_api_key": "key", "model_name": "m"},
            "http",
        ),
        ({"worker_poll_seconds": 0}, "POLL_SECONDS"),
        ({"worker_poll_seconds": float("nan")}, "POLL_SECONDS"),
        ({"worker_batch_size": 0}, "BATCH_SIZE"),
        ({"worker_lease_seconds": 0}, "LEASE_SECONDS"),
        ({"worker_max_attempts": 0}, "MAX_ATTEMPTS"),
        ({"model_input_cost_per_million": -1}, "token prices"),
        ({"model_output_cost_per_million": float("inf")}, "token prices"),
        ({"model_timeout_seconds": 0}, "timeout"),
        ({"model_max_attempts": 0}, "gateway counts"),
        ({"model_retry_base_seconds": -1}, "retry base"),
    ],
)
def test_invalid_runtime_settings_are_rejected(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Settings(**kwargs)  # type: ignore[arg-type]
