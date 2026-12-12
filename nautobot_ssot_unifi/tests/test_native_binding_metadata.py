"""Native binding transactions preserve exact identities and reject stale ownership."""

# These tests exercise the private binding contract inside rolled-back transactions.
# pylint: disable=protected-access

from unittest.mock import patch
from uuid import UUID

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase
from nautobot.dcim.models import Device, DeviceType, Interface, Location, LocationType, Manufacturer
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import ExternalIntegration, MetadataType, ObjectMetadata, Role, Status

from nautobot_ssot_unifi.ssot._bindings import _BindingHold, _BindingIndex, _BindingSession, _interface_id
from nautobot_ssot_unifi.ssot._ownership import _claim_available

INTEGRATION = "00000000-0000-0000-0000-000000000001"
OTHER_INTEGRATION = "00000000-0000-0000-0000-000000000002"


class BindingMetadataFixture:
    """Build synthetic native inventory for binding tests."""

    integration: ExternalIntegration
    metadata_type: MetadataType
    status: Status
    device_type: DeviceType
    role: Role
    location: Location
    device: Device
    interface: Interface

    def prepare_binding_fixture(self):
        """Create synthetic metadata and inventory for one test transaction."""
        self.integration = ExternalIntegration.objects.create(id=INTEGRATION, name="Synthetic binding integration")
        self.metadata_type = MetadataType.objects.create(name="UniFi inventory ownership", data_type="json")
        self.metadata_type.content_types.set(
            [ContentType.objects.get_for_model(Device), ContentType.objects.get_for_model(Interface)]
        )
        populate_status_choices(apps, None)
        self.status = Status.objects.get(name="Active")
        manufacturer = Manufacturer.objects.create(name="Synthetic binding manufacturer")
        self.device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Synthetic binding model")
        self.role = Role.objects.create(name="Synthetic binding role")
        self.role.content_types.add(ContentType.objects.get_for_model(Device))
        location_type = LocationType.objects.create(name="Synthetic binding site")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        self.location = Location.objects.create(
            name="Synthetic binding site", location_type=location_type, status=self.status
        )
        self.device = self.device_record("Synthetic binding device")
        self.interface = Interface.objects.create(
            device=self.device, name="eth0", label="Port 1", type="other", status=self.status
        )

    def device_record(self, name):
        """Create a synthetic native device for one transaction."""
        return Device.objects.create(
            name=name, device_type=self.device_type, role=self.role, location=self.location, status=self.status
        )

    def bind(self, target, source_id, integration=INTEGRATION):
        """Attach an exact source identity to a native inventory object."""
        metadata = ObjectMetadata(metadata_type=self.metadata_type, assigned_object=target, scoped_fields=[])
        metadata.value = {
            "schema_version": 1,
            "integration_id": integration,
            "site_id": "site-a",
            "source_object_id": source_id,
            "field_paths": [],
        }
        metadata.validated_save()
        return metadata


class NativeBindingMetadataTests(BindingMetadataFixture, TestCase):
    """Verify real metadata in rolled-back transactions."""

    def setUp(self):
        self.prepare_binding_fixture()

    def test_native_renames_preserve_source_resolution(self):
        self.bind(self.device, "device-a")
        source_id = _interface_id("device-a", port_idx=1)
        self.bind(self.interface, source_id)
        self.device.name = "Renamed synthetic device"
        self.device.validated_save()
        self.interface.label = "Renamed synthetic port"
        self.interface.validated_save()
        index = _BindingIndex.from_orm()
        self.assertEqual(index.resolve("device", INTEGRATION, "site-a", "device-a"), self.device.pk)
        self.assertEqual(index.resolve("interface", INTEGRATION, "site-a", source_id), self.interface.pk)

    def test_duplicate_source_mapping_is_held(self):
        other = self.device_record("Other synthetic device")
        self.bind(self.device, "device-a")
        self.bind(other, "device-a")
        with self.assertRaises(_BindingHold) as error:
            _BindingIndex.from_orm().resolve("device", INTEGRATION, "site-a", "device-a")
        self.assertEqual(error.exception.reason, "ambiguous-binding")

    def test_unbound_matching_name_is_not_adopted(self):
        session = _BindingSession(INTEGRATION)
        with self.assertRaises(_BindingHold) as error:
            session.plan("device", "site-a", "device-a", {"name": self.device.name})
        self.assertEqual(error.exception.reason, "identity-conflict")
        self.assertFalse(ObjectMetadata.objects.filter(assigned_object_id=self.device.pk).exists())

    def test_changed_owner_after_preview_is_rejected(self):
        metadata = self.bind(self.device, "device-a")
        session = _BindingSession(INTEGRATION)
        session.plan("device", "site-a", "device-a", {"name": self.device.name})
        metadata.value = {**metadata.value, "integration_id": OTHER_INTEGRATION}
        metadata.validated_save()
        with self.assertRaises(_BindingHold) as error:
            session.check("device", self.device.pk)
        self.assertEqual(error.exception.reason, "foreign-owner")

    def test_create_and_metadata_roll_back_together(self):
        session = _BindingSession(INTEGRATION)
        target_id = session.plan("device", "site-a", "device-new", {"name": "New synthetic device"})

        def create():
            return Device.objects.create(
                id=target_id,
                name="New synthetic device",
                device_type=self.device_type,
                role=self.role,
                location=self.location,
                status=self.status,
            )

        with self.assertRaises(ValidationError):
            with transaction.atomic():
                session.lock()
                with patch.object(ObjectMetadata, "validated_save", side_effect=ValidationError("Synthetic failure")):
                    session.admit("device", target_id, create)
        self.assertFalse(Device.objects.filter(pk=target_id).exists())
        self.assertFalse(ObjectMetadata.objects.filter(assigned_object_id=target_id).exists())

    def test_admission_records_the_planned_uuid(self):
        session = _BindingSession(INTEGRATION)
        target_id = session.plan("device", "site-a", "device-new", {"name": "New synthetic device"})
        with transaction.atomic():
            session.lock()
            created = session.admit(
                "device",
                target_id,
                lambda: Device.objects.create(
                    id=target_id,
                    name="New synthetic device",
                    device_type=self.device_type,
                    role=self.role,
                    location=self.location,
                    status=self.status,
                ),
            )
        self.assertEqual(created.pk, target_id)
        self.assertEqual(_BindingIndex.from_orm().resolve("device", INTEGRATION, "site-a", "device-new"), target_id)
        self.assertEqual(ObjectMetadata.objects.get(assigned_object_id=target_id).value["field_paths"], [])

    def test_parent_identity_must_match_device_binding(self):
        self.bind(self.device, "device-a")
        source_id = _interface_id("other-device", port_idx=1)
        self.bind(self.interface, source_id)
        session = _BindingSession(INTEGRATION)
        session.plan("device", "site-a", "device-a", {"name": self.device.name})
        session.plan("interface", "site-a", source_id, {"device_id": self.device.pk, "name": self.interface.name})
        with self.assertRaises(_BindingHold) as error:
            session.check_parent(self.interface.pk, self.device.pk)
        self.assertEqual(error.exception.reason, "identity-conflict")

    def test_field_claims_reject_foreign_ownership(self):
        metadata = self.bind(self.device, "device-a", integration=OTHER_INTEGRATION)
        metadata.value = {**metadata.value, "field_paths": ["software_version"]}
        metadata.validated_save()
        with self.assertRaises(_BindingHold) as error:
            _claim_available(self.device.pk, UUID(INTEGRATION))
        self.assertEqual(error.exception.reason, "foreign-owner")
