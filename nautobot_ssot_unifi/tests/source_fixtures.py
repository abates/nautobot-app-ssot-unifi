"""Load synthetic device records without opening a network session."""

import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiounifi.models.site import Site

from nautobot_ssot_unifi.ssot._bindings import _BindingIndex, _BindingSession


def load_devices(adapter, devices):
    """Load records through the source adapter with a synthetic client."""
    for index, device in enumerate(devices):
        device.raw.setdefault("_id", f"device-{index}")
    integration_id = "00000000-0000-0000-0000-000000000001"
    adapter.job.controller.external_integration = SimpleNamespace(pk=integration_id)
    session = _BindingSession(integration_id, index=_BindingIndex([]))
    model = SimpleNamespace(objects=SimpleNamespace(filter=lambda **kwargs: SimpleNamespace(exists=lambda: False)))
    client = SimpleNamespace(
        get_sites=AsyncMock(return_value=[Site({"_id": "site-a", "name": "default"})]),
        get_devices=AsyncMock(return_value=list(devices)),
        logout=AsyncMock(),
    )
    with (
        patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client),
        patch("nautobot_ssot_unifi.ssot.adapters._BindingSession", return_value=session),
        patch.object(session, "_model", return_value=model),
    ):
        adapter.load(
            host="controller.example",
            port=443,
            username="reader",
            password=secrets.token_hex(8),
            verify_cert=True,
            timeout=1,
        )


def synthetic_device(**fields):
    """Build a source record with synthetic identity and DHCP addressing."""
    return {
        "name": "test-device",
        "model": "TEST",
        "type": "uap",
        "serial": "synthetic",
        "config_network": {"type": "dhcp"},
        **fields,
    }
