"""Load synthetic hardware records without a controller or database."""

import logging
import secrets
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from aiounifi.models.device import Device
from aiounifi.models.site import Site

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter


class HardwareTests(TestCase):
    """Check hardware categories and optional source fields."""

    def setUp(self):
        self.job = SimpleNamespace(
            controller=SimpleNamespace(name="Controller"),
            logger=logging.getLogger(__name__),
            hardware_models={},
        )
        self.adapter = UnifiAdapter(
            job=self.job,
            controller_name="Controller",
            default_location_type="Site",
            default_location_name="Site",
        )

    @staticmethod
    def device(category="usw", **fields):
        """Build a synthetic device with no source identifiers."""
        return Device(
            {
                "model": "SYNTHETIC",
                "type": category,
                "name": "device-1",
                "serial": "synthetic-1",
                "port_table": [],
                "config_network": {"type": "dhcp"},
                **fields,
            }
        )

    def load(self, *devices):
        """Replace network access with synthetic records."""
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=[Site({"name": "default"})]),
            get_devices=AsyncMock(return_value=list(devices)),
        )
        with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
            self.adapter.load(
                host="controller.example",
                port=443,
                username="reader",
                password=secrets.token_hex(8),
                verify_cert=True,
                timeout=1,
            )

    def test_missing_catalog_models_use_source_categories(self):
        categories = [("uap", "Access-Point"), ("usw", "Switch"), ("udm", "Firewall"), ("umbb", "Modem")]
        self.load(
            *[
                self.device(category, model=f"SYNTHETIC-{index}", name=f"device-{index}")
                for index, (category, _) in enumerate(categories)
            ]
        )
        self.assertEqual([device.role__name for device in self.adapter.get_all("device")], [r for _, r in categories])
        self.assertEqual([model.part_number for model in self.adapter.get_all("device_type")], [""] * 4)

    def test_catalog_keeps_part_number_and_switch_variant(self):
        self.job.hardware_models = {
            "SYNTHETIC": {"type": "usw", "sku": "SYNTHETIC-SKU", "name": "Synthetic Lite Switch"}
        }
        self.load(self.device())
        self.assertEqual(self.adapter.get_all("device")[0].platform__name, "Unifi Switch Lite")
        self.assertEqual(self.adapter.get_all("device_type")[0].part_number, "SYNTHETIC-SKU")

    def test_partial_catalog_uses_source_category(self):
        self.job.hardware_models = {"SYNTHETIC": {}}
        self.load(self.device())
        self.assertEqual(self.adapter.get_all("device")[0].role__name, "Switch")

    def test_missing_port_table_is_empty(self):
        self.job.hardware_models = {"SYNTHETIC": {"type": "usw", "name": "Switch", "sku": "SYNTHETIC-SKU"}}
        device = self.device()
        del device.raw["port_table"]
        self.load(device)
        self.assertEqual(len(self.adapter.get_all("device")), 1)
        self.assertEqual(self.adapter.get_all("interface"), [])

    def test_optional_media_and_copper_types(self):
        self.job.hardware_models = {"SYNTHETIC": {"type": "usw", "name": "Switch", "sku": "SYNTHETIC-SKU"}}
        media = [None, 2500, "", "unknown", "GE", "2P5GE", "10GE", "SFP"]
        ports = [{"name": f"port-{index}", "port_idx": index, "media": value} for index, value in enumerate(media)]
        ports.append({"name": "port-8", "port_idx": 8})
        self.load(self.device(port_table=ports))
        self.assertEqual(
            [interface.type for interface in self.adapter.get_all("interface")],
            ["other", "other", "other", "other", "1000base-t", "2.5gbase-t", "10gbase-t", "1000base-x-sfp", "other"],
        )

    def test_incomplete_addresses_keep_interfaces(self):
        self.job.hardware_models = {"SYNTHETIC": {"type": "usw", "name": "Switch", "sku": "SYNTHETIC-SKU"}}
        addresses = [
            {"ip": "192.0.2.1"},
            {"ip": "192.0.2.2", "netmask": ""},
            {"ip": "", "netmask": "255.255.255.0"},
            {"ip": None, "netmask": "255.255.255.0"},
            {"ip": "192.0.2.3", "netmask": None},
            {"ip": "192.0.2.4", "netmask": "255.255.255.0"},
        ]
        self.load(
            self.device(
                port_table=[
                    {"name": f"port-{index}", "port_idx": index, **address} for index, address in enumerate(addresses)
                ]
            )
        )
        self.assertEqual(len(self.adapter.get_all("interface")), 6)
        self.assertEqual([address.host for address in self.adapter.get_all("ip_address")], ["192.0.2.4"])
        self.assertEqual(len(self.adapter.get_all("ip_address_to_interface")), 1)
