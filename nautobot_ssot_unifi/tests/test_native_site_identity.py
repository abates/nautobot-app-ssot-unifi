"""Site aliases preserve native UUIDs through normal collection and sync."""

# Reuse transaction-scoped fixtures; keep each native collection regression readable.
# pylint: disable=protected-access,duplicate-code

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiounifi.models.device import Device as UnifiDevice
from aiounifi.models.site import Site
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from nautobot.dcim.models import Controller, Device, Interface, Location
from nautobot.extras.models import ExternalIntegration, MetadataType, ObjectMetadata, Role

from nautobot_ssot_unifi.const import UNIFI_MAP
from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot._bindings import _interface_id
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter
from nautobot_ssot_unifi.tests import test_native_binding_metadata as binding_fixture
from nautobot_ssot_unifi.tests import test_native_binding_sync as fixtures
from nautobot_ssot_unifi.tests.test_site_identity import CURRENT, LEGACY, SECOND


class NativeSiteIdentityTests(binding_fixture.BindingMetadataFixture, TestCase):
    """Keep ownership and native inventory across Network 11 site upgrades."""

    controller: Controller
    device: Device
    interface: Interface
    integration: ExternalIntegration
    job: SimpleNamespace
    location: Location
    metadata_type: MetadataType
    role: Role

    target = fixtures.NativeBindingSyncTests.target

    def setUp(self):
        fixtures.NativeBindingSyncTests.setUp(self)
        self.collected_client = None
        self.location.location_type.content_types.add(ContentType.objects.get_for_model(Controller))
        self.controller.external_integration = self.integration
        self.controller.validated_save()
        for target, source in (
            (self.device, "device-a"),
            (self.interface, _interface_id("device-a", port_idx=1)),
        ):
            metadata = self.bind(target, source)
            metadata.value = {**metadata.value, "site_id": LEGACY}
            metadata.validated_save()

    def source(self, sites=None):
        """Collect synthetic controller reports with the normal source adapter."""
        source = UnifiAdapter(
            job=self.job,
            controller_name=self.controller.name,
            default_location_name=self.location.name,
            default_location_type=self.location.location_type.name,
        )
        raw = {
            "_id": "device-a",
            "name": "Upgraded synthetic device",
            "type": "uap",
            "model": self.device.device_type.model,
            "serial": "synthetic",
            "config_network": {"type": "dhcp"},
            "port_table": [{"name": "Upgraded synthetic port", "port_idx": 1, "media": "GE"}],
        }
        if sites is None:
            sites = [Site({"_id": CURRENT, "legacy_id": LEGACY, "name": "default"})]
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=sites),
            get_devices=AsyncMock(return_value=[UnifiDevice(raw)]),
            logout=AsyncMock(),
            session=SimpleNamespace(closed=True),
        )
        self.collected_client = client
        with (
            patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client),
            patch.dict(UNIFI_MAP, {"uap": {"platform": self.device.platform.name, "role": self.role.name}}),
        ):
            source.load(host="controller.example", port=443, username="", password=None, verify_cert=True, timeout=1)
        source.top_level = fixtures.Snapshot.top_level
        return source

    def test_normal_collection_and_sync_keep_native_uuids_and_legacy_ownership(self):
        metadata_ids = set(ObjectMetadata.objects.filter(metadata_type=self.metadata_type).values_list("pk", flat=True))
        source = self.source()
        self.assertEqual([model.id for model in source.get_all("device")], [self.device.pk])
        self.assertEqual([model.id for model in source.get_all("interface")], [self.interface.pk])
        target = self.target()
        flags = UnifiDataSource().diffsync_flags
        self.assertEqual(source.diff_to(target, flags=flags).summary()["create"], 0)
        source.sync_to(target, flags=flags)
        self.device.refresh_from_db()
        self.interface.refresh_from_db()
        self.assertEqual(self.device.name, "Upgraded synthetic device")
        self.assertEqual(self.interface.label, "Upgraded synthetic port")
        metadata = ObjectMetadata.objects.filter(metadata_type=self.metadata_type)
        self.assertEqual(set(metadata.values_list("pk", flat=True)), metadata_ids)
        self.assertEqual({item.value["site_id"] for item in metadata}, {LEGACY})
        self.assertFalse(source.diff_to(target, flags=flags).has_diffs())

    def test_repeated_upgrade_reports_keep_the_same_binding_records(self):
        original = set(ObjectMetadata.objects.filter(metadata_type=self.metadata_type).values_list("pk", flat=True))
        for _ in range(2):
            source = self.source()
            self.assertEqual([model.id for model in source.get_all("device")], [self.device.pk])
            source.sync_to(self.target(), flags=UnifiDataSource().diffsync_flags)
        self.assertEqual(
            set(ObjectMetadata.objects.filter(metadata_type=self.metadata_type).values_list("pk", flat=True)), original
        )

    def test_conflicting_aliases_stop_before_device_collection_or_native_writes(self):
        sites = [
            Site({"_id": CURRENT, "legacy_id": LEGACY, "name": "default"}),
            Site({"_id": SECOND, "legacy_id": LEGACY, "name": "synthetic-second"}),
        ]
        with (
            patch.object(ObjectMetadata, "validated_save", side_effect=AssertionError("Unexpected native write.")),
            self.assertRaises(ValidationError),
        ):
            self.source(sites=sites)
        self.collected_client.get_devices.assert_not_awaited()
        self.assertEqual(self.job._unifi_bindings.documents, {})
        self.device.refresh_from_db()
        self.interface.refresh_from_db()
        self.assertEqual(self.device.name, "Synthetic binding device")
        self.assertEqual(self.interface.label, "Port 1")
