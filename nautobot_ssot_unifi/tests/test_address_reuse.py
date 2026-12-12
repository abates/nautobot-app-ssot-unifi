"""Keep source interfaces and assignments when an address repeats."""

import logging
from types import SimpleNamespace
from unittest import TestCase

from asgiref.sync import async_to_sync

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter


class AddressReuseTests(TestCase):
    """Check address reuse without a controller or database."""

    def setUp(self):
        self.adapter = UnifiAdapter(
            job=SimpleNamespace(logger=logging.getLogger(__name__)),
            controller_name="Controller",
            default_location_type="Site",
            default_location_name="Site",
        )

    def assign(self, label, address, mask):
        """Assign a synthetic address to a distinct source interface."""
        interface = self.adapter.interface(
            label=label,
            type="other",
            device__name="device-1",
            device__controller_managed_device_group__name="default",
            device__controller_managed_device_group__controller__name="Controller",
        )
        async_to_sync(self.adapter._assign_ip)(address, mask, interface)  # pylint: disable=protected-access

    def assert_inventory(self):
        """Check the shared address and each interface relationship."""
        self.assertEqual({interface.label for interface in self.adapter.get_all("interface")}, {"port-1", "port-2"})
        self.assertEqual(len(self.adapter.get_all("prefix")), 1)
        self.assertEqual(len(self.adapter.get_all("ip_address")), 1)
        self.assertEqual(
            {assignment.interface__label for assignment in self.adapter.get_all("ip_address_to_interface")},
            {"port-1", "port-2"},
        )

    def test_reused_ipv4_address_keeps_each_interface_and_assignment(self):
        self.assign("port-1", "192.0.2.1", "255.255.255.0")
        self.assign("port-2", "192.0.2.1", "255.255.255.0")
        self.assert_inventory()

    def test_reused_ipv6_address_keeps_each_interface_and_assignment(self):
        self.assign("port-1", "2001:db8::1", "64")
        self.assign("port-2", "2001:db8::1", "64")
        self.assert_inventory()
