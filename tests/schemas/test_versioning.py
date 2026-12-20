import pytest

from robolog_sentinel_schemas import is_compatible_schema_version


@pytest.mark.parametrize(
    ("message", "supported", "expected"),
    [
        ("1.0", "1.0", True),
        ("1.0", "1.2", True),
        ("1.2", "1.0", False),
        ("2.0", "1.9", False),
    ],
)
def test_schema_version_compatibility(message: str, supported: str, expected: bool) -> None:
    assert is_compatible_schema_version(message, supported) is expected


@pytest.mark.parametrize("version", ["1", "v1.0", "1.0.0", "01.0", ""])
def test_invalid_schema_versions_are_rejected(version: str) -> None:
    with pytest.raises(ValueError, match="invalid schema version"):
        is_compatible_schema_version(version)
