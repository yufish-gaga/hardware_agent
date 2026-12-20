"""Message schema version policy.

Messages use semantic ``major.minor`` versions. Consumers accept the same major
version and any minor version not newer than the version they implement.
"""

import re
from typing import Literal

SCHEMA_VERSION: Literal["1.0"] = "1.0"
_VERSION_PATTERN = re.compile(r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)$")


def _parts(version: str) -> tuple[int, int]:
    match = _VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid schema version: {version!r}")
    return int(match["major"]), int(match["minor"])


def is_compatible_schema_version(
    message_version: str, supported_version: str = SCHEMA_VERSION
) -> bool:
    """Return whether a consumer can safely read a message version."""

    message_major, message_minor = _parts(message_version)
    supported_major, supported_minor = _parts(supported_version)
    return message_major == supported_major and message_minor <= supported_minor
