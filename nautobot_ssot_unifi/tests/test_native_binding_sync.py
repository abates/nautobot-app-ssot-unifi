"""Normal DiffSync uses native UUID bindings and preserves held inventory."""

# The tests exercise private binding sessions through native synchronization.
# pylint: disable=protected-access

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiounifi.interfaces.connectivity import Connectivity
from aiounifi.models.device import Device as UnifiDevice
from aiounifi.models.site import Site
from asgiref.sync import async_to_sync

from diffsync import Adapter
from diffsync.exceptions import ObjectNotCreated, ObjectNotUpdated
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from nautobot.dcim.models import Controller, ControllerManagedDeviceGroup, Device, Interface, Platform
from nautobot.extras.models import ObjectMetadata, Tag
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Namespace, Prefix

from nautobot_ssot_unifi.const import UNIFI_MAP, UNIFI_SSOT_TAG
from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter, UnifiAdapterMixin, UnifiNautobotAdapter
from nautobot_ssot_unifi.ssot._bindings import _BindingSession, _interface_id
from nautobot_ssot_unifi.ssot.models import DeviceModel
from nautobot_ssot_unifi.tests import test_native_binding_metadata as binding_metadata
from nautobot_ssot_unifi.tests.test_native_binding_metadata import INTEGRATION, OTHER_INTEGRATION


class Snapshot(UnifiAdapterMixin, Adapter):
    """Sync only native devices and interfaces."""

    top_level = ("device", "interface")


class NativeBindingSyncTests(binding_metadata.BindingMetadataFixture, TestCase):
    """Verify identity and ownership through normal native sync callbacks."""

    def setUp(self):
        self.prepare_binding_fixture()
        platform = Platform.objects.create(name="Synthetic binding platform")
        controller = Controller.objects.create(name="Synthetic controller", location=self.location, status=self.status)
        group = ControllerManagedDeviceGroup.objects.create(name="default", controller=controller)
        self.device.platform = platform
        self.device.controller_managed_device_group = group
        self.device.validated_save()
        tag, _ = Tag.objects.get_or_create(name=UNIFI_SSOT_TAG)
        self.device.tags.add(tag)
        self.interface.tags.add(tag)
        self.controller = controller
        self.job = SimpleNamespace(controller=controller, hardware_models={}, logger=logging.getLogger(__name__))

    def attrs(self, name):
        """Build native device attributes without using editable values as identity."""
        return {
            "name": name,
            "device_type__model": self.device.device_type.model,
            "role__name": self.role.name,
            "location__name": self.location.name,
            "platform__name": self.device.platform.name,
            "serial": "synthetic",
            "controller_managed_device_group__name": "default",
            "controller_managed_device_group__controller__name": "Synthetic controller",
        }

    def session(self):
        """Bind both native endpoints and prepare a read-only synchronization preview."""
        self.bind(self.device, "device-a")
        self.bind(self.interface, _interface_id("device-a", port_idx=1))
        session = _BindingSession(INTEGRATION)
        session.plan("device", "site-a", "device-a", {"name": self.device.name})
        session.plan(
            "interface", "site-a", _interface_id("device-a", port_idx=1), {"device_id": self.device.pk, "name": "eth0"}
        )
        self.job._unifi_bindings = session
        return session

    def target(self):
        """Load a normal native target adapter for this integration."""
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = Snapshot.top_level
        target.load()
        return target

    def test_normal_sync_renames_the_same_native_uuids(self):
        self.session()
        source = Snapshot()
        self.assertEqual(source.device._identifiers, ("id",))
        self.assertEqual(source.interface._identifiers, ("id",))
        source.add(source.device(id=self.device.pk, **self.attrs("Renamed synthetic device")))
        source.add(
            source.interface(id=self.interface.pk, device__id=self.device.pk, label="Renamed port", type="other")
        )
        target = self.target()
        flags = UnifiDataSource().diffsync_flags
        self.assertEqual(source.diff_to(target, flags=flags).summary()["create"], 0)
        self.device.refresh_from_db()
        self.assertEqual(self.device.name, "Synthetic binding device")
        source.sync_to(target, flags=flags)
        self.device.refresh_from_db()
        self.interface.refresh_from_db()
        self.assertEqual(self.device.name, "Renamed synthetic device")
        self.assertEqual(self.interface.label, "Renamed port")
        self.assertEqual(Interface.objects.filter(device=self.device).count(), 1)
        self.assertFalse(source.diff_to(target, flags=flags).has_diffs())

    def test_normal_sync_retains_bound_inventory_omitted_from_source(self):
        self.session()
        target = self.target()
        Snapshot().sync_to(target, flags=UnifiDataSource().diffsync_flags)
        self.assertTrue(Device.objects.filter(pk=self.device.pk).exists())
        self.assertTrue(Interface.objects.filter(pk=self.interface.pk).exists())
        self.assertEqual(ObjectMetadata.objects.filter(metadata_type=self.metadata_type).count(), 2)

    def test_normal_create_rolls_back_inventory_when_binding_save_fails(self):
        self.job._unifi_bindings = session = _BindingSession(INTEGRATION)
        target_id = session.plan("device", "site-a", "device-new", {"name": "New synthetic device"})
        target = UnifiNautobotAdapter(job=self.job)
        with patch.object(ObjectMetadata, "validated_save", side_effect=ValidationError("Synthetic failure")):
            with self.assertRaises(ValidationError):
                DeviceModel.create(target, {"id": target_id}, self.attrs("New synthetic device"))
        self.assertFalse(Device.objects.filter(pk=target_id).exists())
        result = DeviceModel.create(target, {"id": target_id}, self.attrs("New synthetic device"))
        self.assertEqual(result.pk, target_id)
        self.assertTrue(ObjectMetadata.objects.filter(assigned_object_id=target_id).exists())

    def test_normal_update_rejects_a_changed_owner_after_preview(self):
        self.session()
        target = self.target()
        binding = ObjectMetadata.objects.get(assigned_object_id=self.device.pk)
        binding.value = {**binding.value, "integration_id": OTHER_INTEGRATION}
        binding.validated_save()
        with self.assertRaises(ObjectNotUpdated):
            target.get("device", str(self.device.pk)).update({"name": "Unsafe rename"})
        self.device.refresh_from_db()
        self.assertEqual(self.device.name, "Synthetic binding device")

    def test_collision_after_preview_is_not_adopted(self):
        session = _BindingSession(INTEGRATION)
        target_id = session.plan("device", "site-a", "device-new", {"name": "New synthetic device"})
        self.job._unifi_bindings = session
        existing = self.device_record("New synthetic device")
        with self.assertRaises(ObjectNotCreated):
            DeviceModel.create(UnifiNautobotAdapter(job=self.job), {"id": target_id}, self.attrs(existing.name))
        self.assertFalse(Device.objects.filter(pk=target_id).exists())
        self.assertFalse(existing.tags.filter(name=UNIFI_SSOT_TAG).exists())

    def test_normal_collection_and_sync_use_exact_bindings_after_renames(self):
        self.session()
        self.location.location_type.content_types.add(ContentType.objects.get_for_model(Controller))
        self.controller.external_integration = self.integration
        self.controller.validated_save()
        source = UnifiAdapter(
            job=self.job,
            controller_name=self.controller.name,
            default_location_name=self.location.name,
            default_location_type=self.location.location_type.name,
        )
        raw = {
            "_id": "device-a",
            "name": "Renamed collected device",
            "type": "uap",
            "model": self.device.device_type.model,
            "serial": "synthetic",
            "config_network": {"type": "dhcp"},
            "port_table": [{"name": "Renamed collected port", "port_idx": 1, "media": "GE"}],
        }
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=[Site({"_id": "site-a", "name": "default"})]),
            get_devices=AsyncMock(return_value=[UnifiDevice(raw)]),
            logout=AsyncMock(),
        )
        with (
            patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client),
            patch.dict(UNIFI_MAP, {"uap": {"platform": self.device.platform.name, "role": self.role.name}}),
        ):
            source.load(host="controller.example", port=443, username="", password=None, verify_cert=True, timeout=1)
        source.top_level = Snapshot.top_level
        self.assertEqual(source.get_all("device")[0].id, self.device.pk)
        self.assertEqual(source.get_all("interface")[0].id, self.interface.pk)
        target = self.target()
        source.sync_to(target, flags=UnifiDataSource().diffsync_flags)
        self.device.refresh_from_db()
        self.interface.refresh_from_db()
        self.assertEqual(self.device.name, "Renamed collected device")
        self.assertEqual(self.interface.label, "Renamed collected port")
        self.assertEqual(Device.objects.filter(pk=self.device.pk).count(), 1)

    def test_two_site_http_collection_keeps_exact_site_and_device_keys(self):
        self.controller.external_integration_id = self.integration.pk
        self.controller.save()
        source = UnifiAdapter(
            job=self.job,
            controller_name=self.controller.name,
            default_location_name=self.location.name,
            default_location_type=self.location.location_type.name,
        )
        paths = []

        async def http_request(_connectivity, _method, url, *_args, **_kwargs):
            path = url.split("controller.example:443", 1)[-1]
            if path.endswith("/self/sites"):
                data = [
                    {"_id": "site-b", "name": "workshop"},
                    {"_id": "site-a", "name": "default"},
                ]
            elif path.endswith("/stat/device"):
                paths.append(path)
                site = "workshop" if "/s/workshop/" in path else "default"
                data = [
                    {
                        "_id": "device-" + site,
                        "mac": "synthetic-" + site,
                        "name": "Synthetic " + site,
                        "type": "uap",
                        "model": "TEST",
                        "serial": "synthetic",
                        "config_network": {"type": "dhcp"},
                        "port_table": [{"name": "Port 1", "port_idx": 1, "media": "GE"}],
                    }
                ]
            elif path.endswith(("/stat/sta", "/login")) or path in ("", "/"):
                data = []
            else:
                raise AssertionError("Unexpected synthetic HTTP request")
            response = SimpleNamespace(status=200, content_type="application/json", headers={})
            return response, json.dumps({"meta": {"rc": "ok"}, "data": data}).encode()

        try:
            with patch.object(Connectivity, "_request", http_request):
                source.load(
                    host="controller.example", port=443, username="", password=None, verify_cert=True, timeout=1
                )
        finally:
            if hasattr(source, "client"):
                async_to_sync(source.client.logout)()
        self.assertEqual(
            paths,
            [
                "/proxy/network/api/s/workshop/stat/device",
                "/proxy/network/api/s/default/stat/device",
            ],
        )
        documents = self.job._unifi_bindings.documents
        device_keys = sorted(
            (row["integration_id"], row["site_id"], row["source_object_id"])
            for (kind, _target), row in documents.items()
            if kind == "device"
        )
        self.assertEqual(
            device_keys,
            [
                (INTEGRATION, "site-a", "device-default"),
                (INTEGRATION, "site-b", "device-workshop"),
            ],
        )
        self.assertEqual(len(source.get_all("device")), 2)
        self.assertEqual(len(source.get_all("interface")), 2)
        self.assertEqual(
            {row.location_type__name for row in source.get_all("site")}, {self.location.location_type.name}
        )

    def test_normal_job_sync_preserves_a_newer_primary_without_source_management_evidence(self):
        self.session()
        namespace, _ = Namespace.objects.get_or_create(name="Global")
        parent = Prefix.objects.create(namespace=namespace, prefix="203.0.113.0/24", type="network", status=self.status)
        previous = IPAddress.objects.create(parent=parent, address="203.0.113.10/24", status=self.status)
        current = IPAddress.objects.create(parent=parent, address="203.0.113.20/24", status=self.status)
        tag = Tag.objects.get(name=UNIFI_SSOT_TAG)
        parent.tags.add(tag)
        for address in (previous, current):
            address.tags.add(tag)
            IPAddressToInterface.objects.create(ip_address=address, interface=self.interface)
        self.device.primary_ip4 = previous
        self.device.validated_save()
        self.location.location_type.content_types.add(ContentType.objects.get_for_model(Controller))
        self.controller.external_integration = self.integration
        self.controller.validated_save()
        source = UnifiAdapter(
            job=self.job,
            controller_name=self.controller.name,
            default_location_name=self.location.name,
            default_location_type=self.location.location_type.name,
        )
        raw = {
            "_id": "device-a",
            "name": "Renamed without management evidence",
            "type": "uap",
            "model": self.device.device_type.model,
            "serial": "synthetic",
            "port_table": [],
        }
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=[Site({"_id": "site-a", "name": "default"})]),
            get_devices=AsyncMock(return_value=[UnifiDevice(raw)]),
            logout=AsyncMock(),
        )
        with (
            patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client),
            patch.dict(UNIFI_MAP, {"uap": {"platform": self.device.platform.name, "role": self.role.name}}),
        ):
            source.load(host="controller.example", port=443, username="", password=None, verify_cert=True, timeout=1)
        source.top_level = Snapshot.top_level
        self.assertEqual(source.get("device", str(self.device.pk)).primary_ip4__host, previous.host)
        Device.objects.filter(pk=self.device.pk).update(primary_ip4=current)
        target = self.target()
        job = UnifiDataSource()
        job.source_adapter = source
        job.target_adapter = target
        job.execute_sync()

        self.device.refresh_from_db()
        self.assertEqual(self.device.name, "Renamed without management evidence")
        self.assertEqual(self.device.primary_ip4_id, current.pk)
        self.assertEqual(source.get("device", str(self.device.pk)).primary_ip4__host, current.host)
        self.assertTrue(Interface.objects.filter(pk=self.interface.pk).exists())
        self.assertFalse(source.diff_to(target, flags=job.diffsync_flags).has_diffs())
