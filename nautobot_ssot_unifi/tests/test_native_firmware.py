"""Firmware uses native versions and claims without owning shared catalog facts."""

# Private-boundary tests use synthetic fixtures.
# pylint: disable=protected-access,duplicate-code

import logging
from secrets import token_hex
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import structlog
from aiounifi.models.device import Device as UnifiDevice
from aiounifi.models.site import Site
from asgiref.sync import async_to_sync
from diffsync.exceptions import ObjectNotUpdated
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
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
    SoftwareImageFile,
    SoftwareVersion,
)
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import ExternalIntegration, JobResult, MetadataType, ObjectMetadata, Role, Status, Tag
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Namespace, Prefix

from nautobot_ssot_unifi.const import UNIFI_MANUFACTURER, UNIFI_MAP, UNIFI_SSOT_TAG
from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot import models
from nautobot_ssot_unifi.ssot._bindings import _BindingSession
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter, UnifiNautobotAdapter


class NativeFirmwareTests(TestCase):
    """Apply the feature through real native adapters and ORM records."""

    def bind(self, target, source_id, site_id="site-a"):
        """Attach a synthetic source identity to a native fixture."""
        metadata = ObjectMetadata(
            metadata_type=MetadataType.objects.get(name="UniFi inventory ownership"),
            assigned_object=target,
            scoped_fields=[],
        )
        metadata.value = {
            "schema_version": 1,
            "integration_id": str(self.integration.pk),
            "site_id": site_id,
            "source_object_id": source_id,
            "field_paths": [],
        }
        metadata.validated_save()
        return metadata

    def setUp(self):
        populate_status_choices(apps, None)
        self.tag, _ = Tag.objects.get_or_create(name=UNIFI_SSOT_TAG)
        self.status = Status.objects.get(name="Active")
        self.integration = ExternalIntegration.objects.create(name="synthetic-integration")
        ownership = MetadataType.objects.create(name="UniFi inventory ownership", data_type="json")
        ownership.content_types.set(
            [
                ContentType.objects.get_for_model(Device),
                ContentType.objects.get_for_model(Interface),
            ]
        )
        self.job = SimpleNamespace(logger=logging.getLogger(__name__))
        role = Role.objects.create(name="synthetic-role")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        maker, _ = Manufacturer.objects.get_or_create(name=UNIFI_MANUFACTURER)
        device_type = DeviceType.objects.create(manufacturer=maker, model="synthetic-model")
        platform = Platform.objects.create(name="synthetic-platform")
        location_type = LocationType.objects.create(name="contract-site")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        location = Location.objects.create(name="contract-site", location_type=location_type, status=self.status)
        controller = Controller.objects.create(name="contract-controller", location=location, status=self.status)
        group = ControllerManagedDeviceGroup.objects.create(name="default", controller=controller)
        self.device = Device.objects.create(
            name="synthetic-device",
            device_type=device_type,
            role=role,
            location=location,
            status=self.status,
            platform=platform,
            controller_managed_device_group=group,
        )
        for record in (location, device_type, group):
            record.tags.add(self.tag)
        self.device.tags.add(self.tag)
        self.interface = Interface.objects.create(
            device=self.device,
            name="eth0",
            label="eth0",
            type="1000base-t",
            status=self.status,
        )
        self.interface.tags.add(self.tag)
        self.bind(self.device, "device-a")
        self.bind(self.interface, '["device-a","ifname","eth0"]')
        self.job._unifi_bindings = _BindingSession(self.integration.pk)
        self.job.sync_firmware = True

    def source(self, version):
        """Build a firmware source graph from synthetic reported evidence."""
        self.job._unifi_bindings = _BindingSession(self.integration.pk)
        session = self.job._unifi_bindings
        target_id = session.plan("device", "site-a", "device-a", {"name": self.device.name})
        source = UnifiAdapter(
            job=self.job,
            controller_name="contract-controller",
            default_location_type="contract-site",
            default_location_name="contract-site",
        )
        source.top_level = ("software_version", "device")
        device = source.device(
            id=target_id,
            name=self.device.name,
            device_type__model=self.device.device_type.model,
            role__name=self.device.role.name,
            location__name=self.device.location.name,
            serial="",
            platform__name=self.device.platform.name,
            controller_managed_device_group__name="default",
            controller_managed_device_group__controller__name="contract-controller",
        )
        async_to_sync(source._load_firmware)(device, "site-a", "device-a", version)
        source.add(device)
        return source

    def sync(self, source):
        """Apply native model changes with the normal Job flags."""
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        source.sync_to(target, flags=UnifiDataSource().diffsync_flags)
        self.device.refresh_from_db()
        return target

    def test_curated_shared_version_is_reused_without_images_or_catalog_changes(self):
        shared = SoftwareVersion.objects.create(
            platform=self.device.platform,
            version="7.2.34",
            alias="Reviewed release",
            long_term_support=True,
            status=self.status,
        )
        source = self.source(" 7.2.34 ")
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        source.diff_to(target)
        self.device.refresh_from_db()
        self.assertIsNone(self.device.software_version_id, "Preview must not assign firmware")
        self.sync(source)
        self.assertEqual(self.device.software_version_id, shared.pk)
        shared.refresh_from_db()
        self.assertEqual((shared.alias, shared.long_term_support), ("Reviewed release", True))
        self.assertEqual(SoftwareVersion.objects.count(), 1)
        self.assertFalse(SoftwareImageFile.objects.exists())
        ownership = ObjectMetadata.objects.get(
            assigned_object_id=self.device.pk,
            metadata_type__name="UniFi inventory ownership",
        )
        self.assertEqual(ownership.value["field_paths"], ["software_version"])
        self.assertEqual(
            self.sync(self.source("7.2.34")).diff_from(self.source("7.2.34")).summary()["update"],
            0,
        )

    def test_missing_version_and_disabled_extension_preserve_firmware(self):
        shared = SoftwareVersion.objects.create(platform=self.device.platform, version="7.2.34", status=self.status)
        self.device.software_version = shared
        self.device.validated_save()
        source = self.source(None)
        self.assertEqual(source._held[0]["reason"], "missing-version")
        self.sync(source)
        self.assertEqual(self.device.software_version_id, shared.pk)
        self.job.sync_firmware = False
        target = UnifiNautobotAdapter(job=self.job)
        self.assertNotIn("software_version", target.top_level)
        self.assertNotIn("software_version__version", target.device._attributes)
        self.assertNotIn("unifi_ownership", target.device._attributes)

    def test_foreign_claim_holds_firmware_and_does_not_create_a_version(self):
        metadata_type = MetadataType.objects.create(name="Synthetic other ownership", data_type="json")
        metadata_type.content_types.set(
            ObjectMetadata.objects.get(assigned_object_id=self.device.pk).metadata_type.content_types.all()
        )
        metadata = ObjectMetadata(metadata_type=metadata_type, assigned_object=self.device, scoped_fields=[])
        metadata.value = {
            "schema_version": 1,
            "integration_id": "00000000-0000-0000-0000-000000000002",
            "field_paths": ["software_version"],
        }
        metadata.validated_save()
        source = self.source("7.2.34")
        self.assertEqual(source._held[0]["reason"], "foreign-owner")
        self.sync(source)
        self.assertIsNone(self.device.software_version_id)
        self.assertFalse(SoftwareVersion.objects.exists())
        self.assertEqual(metadata.value["field_paths"], ["software_version"])

    def test_new_version_is_active_and_device_claim_rolls_back_on_metadata_failure(
        self,
    ):
        source = self.source("7.2.35")
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        desired_version = source.get_all("software_version")[0]
        version_model = models.SoftwareVersionModel.create(target, desired_version.get_identifiers(), {})
        shared = SoftwareVersion.objects.get(pk=version_model.pk)
        self.assertEqual(shared.status.name, "Active")
        desired = source.get_all("device")[0]
        existing = target.get("device", str(self.device.pk))
        with patch.object(
            ObjectMetadata,
            "validated_save",
            side_effect=ValidationError("test-only claim failure"),
        ):
            with self.assertRaises(ObjectNotUpdated):
                existing.update(
                    {
                        "software_version__platform__name": desired.software_version__platform__name,
                        "software_version__version": desired.software_version__version,
                        "unifi_ownership": desired.unifi_ownership,
                    }
                )
        self.device.refresh_from_db()
        self.assertIsNone(self.device.software_version_id)
        ownership = ObjectMetadata.objects.get(
            assigned_object_id=self.device.pk,
            metadata_type__name="UniFi inventory ownership",
        )
        self.assertEqual(ownership.value["field_paths"], [])
        self.assertFalse(SoftwareImageFile.objects.exists())

    def test_missing_platform_is_held_without_creating_a_software_dependency(self):
        source = self.source(None)
        source._held.clear()
        device = source.get_all("device")[0]
        device.platform__name = "not-an-existing-platform"
        async_to_sync(source._load_firmware)(device, "site-a", "device-a", "7.2.35")
        self.assertEqual(source._held[0]["reason"], "missing-platform")
        self.assertEqual(source.get_all("software_version"), [])
        self.assertFalse(SoftwareVersion.objects.exists())

    def test_missing_firmware_evidence_preserves_a_newer_native_assignment(self):
        source = self.source(None)
        shared = SoftwareVersion.objects.create(platform=self.device.platform, version="7.3.0", status=self.status)
        self.device.software_version = shared
        self.device.validated_save()
        source.get_all("device")[0].name = "independent-rename"
        self.sync(source)
        self.assertEqual(self.device.software_version_id, shared.pk)
        self.assertEqual(self.device.name, "independent-rename")

    def test_new_device_and_firmware_claim_are_admitted_together(self):
        source = self.source("7.3.0")
        desired = source.get_all("device")[0]
        desired.id = self.job._unifi_bindings.plan("device", "site-a", "new-device", {"name": "new-device"})
        desired.name = "new-device"
        desired.primary_ip4__host = None
        desired.primary_ip4__parent__namespace__name = None
        async_to_sync(source._load_firmware)(desired, "site-a", "new-device", "7.3.0")
        target = UnifiNautobotAdapter(job=self.job)
        models.SoftwareVersionModel.create(target, source.get_all("software_version")[0].get_identifiers(), {})
        result = target.device.create(target, desired.get_identifiers(), desired.get_attrs())
        native = result.get_from_db()
        self.assertEqual(native.software_version.version, "7.3.0")
        claim = ObjectMetadata.objects.get(
            assigned_object_id=native.pk,
            metadata_type__name="UniFi inventory ownership",
        )
        self.assertEqual(claim.value["source_object_id"], "new-device")
        self.assertEqual(claim.value["field_paths"], ["software_version"])

    def test_held_source_omission_uses_normal_job_retention_flags(self):
        shared = SoftwareVersion.objects.create(platform=self.device.platform, version="7.2.34", status=self.status)
        self.device.software_version = shared
        self.device.validated_save()
        source = self.source(None)
        source.remove(source.get_all("device")[0])
        before_claim = ObjectMetadata.objects.get(
            assigned_object_id=self.device.pk,
            metadata_type__name="UniFi inventory ownership",
        ).value
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        flags = UnifiDataSource().diffsync_flags
        self.assertEqual(source.diff_to(target, flags=flags).summary()["delete"], 0)
        source.sync_to(target, flags=flags)

        self.device.refresh_from_db()
        self.assertEqual(self.device.software_version_id, shared.pk)
        self.assertTrue(SoftwareVersion.objects.filter(pk=shared.pk).exists())
        self.assertEqual(
            ObjectMetadata.objects.get(
                assigned_object_id=self.device.pk,
                metadata_type__name="UniFi inventory ownership",
            ).value,
            before_claim,
        )

    def run_job(self, version, **scenario):
        """Run the normal Job with a synthetic controller and real native adapters."""
        user, _ = get_user_model().objects.get_or_create(username="synthetic-firmware-user")
        job = UnifiDataSource()
        job.job_result = JobResult.objects.create(name="synthetic-firmware-job", user=user)
        namespace, _ = Namespace.objects.get_or_create(name="Global")
        controller = SimpleNamespace(
            name="contract-controller",
            location=self.device.location,
            external_integration=SimpleNamespace(
                pk=self.integration.pk,
                remote_url="https://controller.example",
                verify_ssl=True,
                timeout=1,
                secrets_group=SimpleNamespace(get_secret_value=lambda **_kwargs: token_hex(8)),
            ),
        )
        raw = {
            "_id": "device-a",
            "name": scenario.get("device_name") or self.device.name,
            "model": self.device.device_type.model,
            "type": "uap",
            "serial": "",
            "port_table": [],
            "version": version,
        }
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=[Site({"_id": "site-a", "name": "default"})]),
            get_devices=AsyncMock(return_value=[UnifiDevice(raw)] if scenario.get("include_device", True) else []),
            logout=AsyncMock(),
        )
        original_load = UnifiDataSource.load_target_adapter

        def load_target(instance):
            if scenario.get("before_target") is not None:
                scenario["before_target"]()
            original_load(instance)

        configuration = structlog.get_config()
        try:
            with (
                patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client),
                patch("nautobot_ssot_unifi.jobs.fqdn_to_ip", return_value="192.0.2.1"),
                patch.dict(UNIFI_MAP, {"uap": {"platform": self.device.platform.name, "role": self.device.role.name}}),
                patch.object(UnifiDataSource, "load_target_adapter", load_target),
            ):
                options = (
                    {} if scenario.get("enabled", True) is None else {"sync_firmware": scenario.get("enabled", True)}
                )
                job.run(
                    dryrun=scenario.get("dryrun", False),
                    debug=False,
                    controller=controller,
                    default_location=None,
                    location_type=None,
                    namespace=namespace,
                    **options,
                )
        finally:
            structlog.configure(**configuration)
        self.device.refresh_from_db()
        self.assertFalse(job.sync.logs.filter(status__in=["failure", "error"]).exists())
        return job

    def test_normal_job_preview_and_apply_use_native_firmware(self):
        self.run_job("7.4.0", dryrun=True)
        self.assertFalse(SoftwareVersion.objects.exists())
        self.assertIsNone(self.device.software_version_id)
        self.run_job("7.4.0")
        self.assertEqual(self.device.software_version.version, "7.4.0")
        self.assertEqual(SoftwareVersion.objects.count(), 1)
        self.assertFalse(SoftwareImageFile.objects.exists())
        claim = ObjectMetadata.objects.get(
            assigned_object_id=self.device.pk, metadata_type__name="UniFi inventory ownership"
        )
        self.assertEqual(claim.value["field_paths"], ["software_version"])
        self.assertTrue(Interface.objects.filter(pk=self.interface.pk).exists())

    def test_normal_job_holds_missing_evidence_and_keeps_a_newer_native_version(self):
        shared = SoftwareVersion.objects.create(platform=self.device.platform, version="7.4.0", status=self.status)

        def change_native():
            Device.objects.filter(pk=self.device.pk).update(software_version=shared)

        job = self.run_job(None, device_name="Renamed synthetic device", before_target=change_native)
        self.assertEqual(self.device.name, "Renamed synthetic device")
        self.assertEqual(self.device.software_version_id, shared.pk)
        self.assertEqual(job.source_adapter._held[0]["reason"], "missing-version")
        self.assertEqual(SoftwareVersion.objects.count(), 1)

    def test_normal_job_retains_firmware_and_inventory_when_source_omits_device(self):
        shared = SoftwareVersion.objects.create(platform=self.device.platform, version="7.4.0", status=self.status)
        self.device.software_version = shared
        self.device.validated_save()
        claim = ObjectMetadata.objects.get(
            assigned_object_id=self.device.pk, metadata_type__name="UniFi inventory ownership"
        ).value
        job = self.run_job(None, include_device=False)
        self.assertEqual(job.sync.summary["delete"], 0)
        self.assertEqual(self.device.software_version_id, shared.pk)
        self.assertTrue(Interface.objects.filter(pk=self.interface.pk).exists())
        self.assertEqual(
            ObjectMetadata.objects.get(
                assigned_object_id=self.device.pk, metadata_type__name="UniFi inventory ownership"
            ).value,
            claim,
        )

    def test_normal_job_default_keeps_firmware_out_of_sync(self):
        shared = SoftwareVersion.objects.create(platform=self.device.platform, version="7.4.0", status=self.status)
        self.device.software_version = shared
        self.device.validated_save()
        job = self.run_job("7.5.0", enabled=None, device_name="Renamed without firmware")

        self.assertEqual(self.device.name, "Renamed without firmware")
        self.assertEqual(self.device.software_version_id, shared.pk)
        self.assertNotIn("software_version", job.source_adapter.top_level)
        self.assertEqual(SoftwareVersion.objects.count(), 1)

    def test_changed_version_supplies_both_platform_scoped_lookup_fields(self):
        previous = SoftwareVersion.objects.create(platform=self.device.platform, version="7.4.0", status=self.status)
        self.device.software_version = previous
        self.device.validated_save()
        self.sync(self.source("7.5.0"))

        self.assertEqual(self.device.software_version.version, "7.5.0")
        self.assertEqual(self.device.software_version.platform_id, self.device.platform_id)
        self.assertEqual(SoftwareVersion.objects.count(), 2)

    def test_foreign_field_claim_added_after_preview_blocks_assignment(self):
        source = self.source("7.5.0")
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        version = source.get_all("software_version")[0]
        models.SoftwareVersionModel.create(target, version.get_identifiers(), {})
        metadata_type = MetadataType.objects.create(name="Synthetic other ownership", data_type="json")
        metadata_type.content_types.add(ContentType.objects.get_for_model(Device))
        metadata = ObjectMetadata(metadata_type=metadata_type, assigned_object=self.device, scoped_fields=[])
        metadata.value = {
            "schema_version": 1,
            "integration_id": "00000000-0000-0000-0000-000000000002",
            "field_paths": ["software_version"],
        }
        metadata.validated_save()
        desired = source.get_all("device")[0]
        with self.assertRaises(ObjectNotUpdated):
            target.get("device", str(self.device.pk)).update(
                {
                    "software_version__version": desired.software_version__version,
                    "unifi_ownership": desired.unifi_ownership,
                }
            )

        self.device.refresh_from_db()
        self.assertIsNone(self.device.software_version_id)
        claim = ObjectMetadata.objects.get(
            assigned_object_id=self.device.pk, metadata_type__name="UniFi inventory ownership"
        )
        self.assertEqual(claim.value["field_paths"], [])

    def test_normal_firmware_job_keeps_a_newer_primary_without_source_ip_evidence(self):
        namespace, _ = Namespace.objects.get_or_create(name="Global")
        parent = Prefix.objects.create(namespace=namespace, prefix="203.0.113.0/24", type="network", status=self.status)
        parent.tags.add(self.tag)
        previous = IPAddress.objects.create(parent=parent, address="203.0.113.10/24", status=self.status)
        current = IPAddress.objects.create(parent=parent, address="203.0.113.20/24", status=self.status)
        for address in (previous, current):
            address.tags.add(self.tag)
            IPAddressToInterface.objects.create(ip_address=address, interface=self.interface)
        self.device.primary_ip4 = previous
        self.device.validated_save()

        def change_native():
            Device.objects.filter(pk=self.device.pk).update(primary_ip4=current)

        self.run_job("7.5.0", before_target=change_native)
        self.assertEqual(self.device.software_version.version, "7.5.0")
        self.assertEqual(self.device.primary_ip4_id, current.pk)
