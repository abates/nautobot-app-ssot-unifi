"""Synthetic source fixture for namespace and address-rule tests."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiounifi.models.device import Device
from aiounifi.models.site import Site

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter


def load_source(namespace=None, address_scope_resolver=None, **tables):
    """Collect a synthetic port table without creating a controller session."""
    raw = {
        "name": "test-device",
        "model": "TEST",
        "type": "uap",
        "serial": "synthetic",
        "config_network": {"type": "dhcp"},
        "port_table": [],
        **tables,
    }
    raw["port_table"] = [
        {"port_idx": index, **port} for index, port in enumerate(tables.get("ethernet_table", []), start=1)
    ]
    adapter = UnifiAdapter(
        job=SimpleNamespace(
            controller=SimpleNamespace(name="Controller"),
            hardware_models={"TEST": {"type": "uap", "name": "TEST", "sku": "TEST"}},
            logger=logging.getLogger(__name__),
        ),
        controller_name="Controller",
        default_location_type="Site",
        default_location_name="Test Site",
        namespace_name=namespace or "Global",
        address_scope_resolver=address_scope_resolver,
    )
    client = SimpleNamespace(
        get_sites=AsyncMock(return_value=[Site({"name": "default"})]),
        get_devices=AsyncMock(return_value=[Device(raw)]),
    )
    with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
        adapter.load(
            host="controller.example", port=443, username="synthetic", password="synthetic", verify_cert=True, timeout=1
        )
    return adapter
