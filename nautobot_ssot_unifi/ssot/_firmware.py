"""Validate the firmware version reported by a UniFi device."""

from nautobot.core.constants import CHARFIELD_MAX_LENGTH


class _FirmwareHold(ValueError):
    """Classify unavailable firmware evidence without exposing its value."""

    def __init__(self, reason):
        if reason not in {"missing-version", "missing-platform"}:
            raise ValueError("Invalid firmware hold classification.")
        self.reason = reason
        super().__init__(reason)


def _version(value):
    if not isinstance(value, str):
        raise _FirmwareHold("missing-version")
    version = value.strip()
    if (
        not version
        or len(version) > CHARFIELD_MAX_LENGTH
        or any(ord(char) < 32 or ord(char) == 127 for char in version)
    ):
        raise _FirmwareHold("missing-version")
    return version
