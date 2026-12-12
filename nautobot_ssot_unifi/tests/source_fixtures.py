"""Load synthetic device records without opening a network session."""

import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiounifi.models.site import Site


def load_devices(adapter, devices):
    """Load records through the source adapter with a synthetic client."""
    client = SimpleNamespace(
        get_sites=AsyncMock(return_value=[Site({"name": "default"})]),
        get_devices=AsyncMock(return_value=list(devices)),
    )
    with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
        adapter.load(
            host="controller.example",
            port=443,
            username="reader",
            password=secrets.token_hex(8),
            verify_cert=True,
            timeout=1,
        )
