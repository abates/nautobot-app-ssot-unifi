"""Binding fixtures must recreate statuses removed by a retained database flush."""

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from nautobot.dcim.models import Device, Interface, Location
from nautobot.extras.models import Status

from nautobot_ssot_unifi.tests.test_native_binding_metadata import BindingMetadataFixture


class BindingFixtureLifecycleTests(BindingMetadataFixture, TestCase):
    """Start without migration status data, as a repeated keepdb run can do."""

    def test_fixture_restores_active_status_and_native_content_types(self):
        Status.objects.filter(name="Active").delete()
        self.assertFalse(Status.objects.filter(name="Active").exists())

        self.prepare_binding_fixture()

        self.assertEqual(self.status.name, "Active")
        self.assertEqual(self.device.status_id, self.status.pk)
        self.assertEqual(self.interface.status_id, self.status.pk)
        for model in (Device, Interface, Location):
            with self.subTest(model=model.__name__):
                self.assertTrue(
                    self.status.content_types.filter(pk=ContentType.objects.get_for_model(model).pk).exists()
                )
        self.device.validated_save()
        self.interface.validated_save()
