"""Source-owned synchronization refuses implicit adoption of unrelated inventory."""

# White-box regressions intentionally exercise private connector boundaries.
# Repeated fixture arrangements keep each regression independently readable.
# pylint: disable=protected-access,duplicate-code

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

from diffsync import Adapter
from diffsync.exceptions import ObjectNotCreated
from django.test import TestCase as DjangoTestCase
from nautobot.dcim.models import DeviceType, Manufacturer

from nautobot_ssot.contrib import NautobotModel

from nautobot_ssot_unifi.const import UNIFI_SSOT_TAG
from nautobot_ssot_unifi.ssot.models import DeviceTypeModel, Tag


class InventoryOwnershipTests(TestCase):
    """Verify inventory ownership behavior."""

    def test_untagged_inventory_is_not_adopted(self):
        existing = SimpleNamespace(pk=UUID("00000000-0000-0000-0000-000000000001"), tags=Mock())
        existing.tags.filter.return_value.exists.return_value = False
        with (
            patch.object(DeviceTypeModel._model.objects, "get", return_value=existing),
            patch.object(Tag.objects, "get", return_value=object()),
        ):
            with self.assertRaises(ObjectNotCreated):
                DeviceTypeModel.create(None, {"manufacturer__name": "Ubiquiti Networks", "model": "USW-Test"}, {})
        existing.tags.add.assert_not_called()

    def test_owned_inventory_keeps_its_adapter(self):
        existing = SimpleNamespace(pk=UUID("00000000-0000-0000-0000-000000000001"), tags=Mock())
        existing.tags.filter.return_value.exists.return_value = True
        adapter = Adapter()
        with (
            patch.object(DeviceTypeModel._model.objects, "get", return_value=existing),
            patch.object(Tag.objects, "get", return_value=object()),
        ):
            result = DeviceTypeModel.create(
                adapter, {"manufacturer__name": "Ubiquiti Networks", "model": "USW-Test"}, {"part_number": "Test"}
            )
        self.assertEqual(result.pk, existing.pk)
        self.assertIs(result.adapter, adapter)
        self.assertEqual(result.part_number, "Test")
        existing.tags.add.assert_not_called()

    def test_new_inventory_receives_the_ownership_tag(self):
        created = SimpleNamespace(tags=Mock())
        result = object()
        tag = object()
        with (
            patch.object(
                DeviceTypeModel._model.objects, "get", side_effect=[DeviceTypeModel._model.DoesNotExist, created]
            ),
            patch.object(NautobotModel, "create", return_value=result),
            patch.object(Tag.objects, "get", return_value=tag),
        ):
            self.assertIs(DeviceTypeModel.create(None, {"model": "USW-Test"}, {}), result)
        created.tags.add.assert_called_once_with(tag)


class NativeInventoryOwnershipTests(DjangoTestCase):
    """Verify the adoption boundary with native objects inside rolled-back transactions."""

    def setUp(self):
        self.manufacturer = Manufacturer.objects.create(name="Synthetic UniFi manufacturer")
        self.device_type = DeviceType.objects.create(manufacturer=self.manufacturer, model="Synthetic switch")
        self.tag, _ = Tag.objects.get_or_create(name=UNIFI_SSOT_TAG)
        self.ids = {"manufacturer__name": self.manufacturer.name, "model": self.device_type.model}

    def test_foreign_inventory_stays_unchanged(self):
        with self.assertRaises(ObjectNotCreated):
            DeviceTypeModel.create(Adapter(), self.ids, {"part_number": "Replacement"})
        self.device_type.refresh_from_db()
        self.assertEqual(self.device_type.part_number, "")
        self.assertFalse(self.device_type.tags.filter(name=UNIFI_SSOT_TAG).exists())
        self.assertEqual(DeviceType.objects.filter(manufacturer=self.manufacturer).count(), 1)

    def test_owned_inventory_keeps_its_native_uuid(self):
        self.device_type.tags.add(self.tag)
        adapter = Adapter()
        result = DeviceTypeModel.create(adapter, self.ids, {"part_number": "Synthetic part"})
        self.assertEqual(result.pk, self.device_type.pk)
        self.assertIs(result.adapter, adapter)
        self.assertTrue(self.device_type.tags.filter(name=UNIFI_SSOT_TAG).exists())
