"""Preserve native address facts when a port omits its netmask."""

import logging
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiounifi.models.device import Device as SourceDevice
from aiounifi.models.site import Site
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from nautobot.dcim.models import (
    Controller,
    ControllerManagedDeviceGroup,
    Device,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Manufacturer,
    Platform,
)
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import Role, Status, Tag
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Prefix

from nautobot_ssot_unifi.const import UNIFI_MANUFACTURER, UNIFI_SSOT_TAG
from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter, UnifiNautobotAdapter


class IncompleteAddressRetentionTests(TestCase):
    """Run native sync with the job's configured default flags."""

    @staticmethod
    def native_interface(status, tag):
        """Build the existing native device and its managed interface."""
        role, _ = Role.objects.get_or_create(name="Switch")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        maker, _ = Manufacturer.objects.get_or_create(name=UNIFI_MANUFACTURER)
        dtype = DeviceType.objects.create(manufacturer=maker, model="SYNTHETIC")
        platform, _ = Platform.objects.get_or_create(name="Unifi Switch")
        location_type = LocationType.objects.create(name="Site")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        location = Location.objects.create(name="Site", location_type=location_type, status=status)
        controller = Controller.objects.create(name="Controller", location=location, status=status)
        group = ControllerManagedDeviceGroup.objects.create(name="default", controller=controller)
        device = Device.objects.create(
            name="device-1",
            device_type=dtype,
            role=role,
            location=location,
            status=status,
            platform=platform,
            controller_managed_device_group=group,
            serial="synthetic-1",
        )
        interface = Interface.objects.create(
            device=device,
            name="port-1",
            label="port-1",
            type="other",
            status=status,
            _custom_field_data={"unifi_port_id": 1},
        )
        for obj in (location, group, dtype, device, interface):
            obj.tags.add(tag)
        return controller, interface

    def test_missing_netmask_preserves_previous_native_address_and_assignment(self):
        populate_status_choices(apps, None)
        status = Status.objects.get(name="Active")
        tag, _ = Tag.objects.get_or_create(name=UNIFI_SSOT_TAG)
        controller, interface = self.native_interface(status, tag)
        prefix = Prefix.objects.create(prefix="192.0.2.0/24", type="network", status=status)
        address = IPAddress.objects.create(parent=prefix, address="192.0.2.1/24", status=status)
        assignment = IPAddressToInterface.objects.create(ip_address=address, interface=interface)
        for obj in (prefix, address):
            obj.tags.add(tag)
        job = SimpleNamespace(
            controller=controller,
            logger=logging.getLogger(__name__),
            hardware_models={"SYNTHETIC": {"type": "usw", "name": "Switch", "sku": ""}},
        )
        source = UnifiAdapter(
            job=job,
            controller_name="Controller",
            default_location_type="Site",
            default_location_name="Site",
        )
        raw = SourceDevice(
            {
                "model": "SYNTHETIC",
                "type": "usw",
                "name": "device-1",
                "serial": "synthetic-1",
                "config_network": {"type": "dhcp"},
                "port_table": [{"name": "port-1", "port_idx": 1, "ip": "192.0.2.1"}],
            }
        )
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=[Site({"name": "default"})]),
            get_devices=AsyncMock(return_value=[raw]),
        )
        with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
            source.load("controller.example", 443, "reader", secrets.token_hex(8), True, 1)
        self.assertEqual(len(source.get_all("interface")), 1)
        self.assertEqual(source.get_all("ip_address"), [])
        target = UnifiNautobotAdapter(job=job)
        target.load()
        source.sync_to(target, flags=UnifiDataSource().diffsync_flags)
        self.assertTrue(IPAddressToInterface.objects.filter(pk=assignment.pk).exists())
        self.assertTrue(Interface.objects.filter(pk=interface.pk).exists())
        self.assertTrue(address.tags.filter(pk=tag.pk).exists())
        self.assertTrue(prefix.tags.filter(pk=tag.pk).exists())
        self.assertTrue(IPAddress.objects.filter(pk=address.pk, parent=prefix, host="192.0.2.1").exists())
