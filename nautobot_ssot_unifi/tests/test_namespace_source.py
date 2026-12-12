"""Synthetic source fixture for namespace and address-rule tests."""

import logging
from types import SimpleNamespace

from aiounifi.models.device import Device

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter
from nautobot_ssot_unifi.tests.source_fixtures import load_devices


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
    load_devices(adapter, [Device(raw)])
    return adapter
