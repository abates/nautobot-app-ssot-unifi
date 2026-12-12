"""Real native DiffSync/ORM namespace and primary-ordering regressions."""

# Test framework variables and the deferred queue are private by design.
# pylint: disable=protected-access

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import structlog

from aiounifi.models.device import Device as UnifiDevice
from aiounifi.models.site import Site
from diffsync import Adapter
from diffsync.enum import DiffSyncFlags
from diffsync.exceptions import ObjectNotCreated, ObjectNotUpdated
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.contrib.auth import get_user_model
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
)
from nautobot.extras.models import JobResult, Role, Status, Tag
from nautobot.extras.management import populate_status_choices
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Namespace, Prefix

from nautobot_ssot_unifi.const import UNIFI_SSOT_TAG
from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapterMixin, UnifiNautobotAdapter
from nautobot_ssot_unifi.ssot.models import IPAddressModel, IPAddressToInterfaceModel, PrefixModel


class Snapshot(UnifiAdapterMixin, Adapter):
    """Sync native IPAM and device records in dependency order."""

    top_level = ("prefix", "ip_address", "device", "interface", "ip_address_to_interface")


class NativeNamespaceTests(TestCase):
    """Check namespace isolation and ownership with transactional native records."""

    def setUp(self):
        populate_status_choices(apps, None)
        self.tag, _ = Tag.objects.get_or_create(name=UNIFI_SSOT_TAG)
        self.status = Status.objects.get(name="Active")
        self.a = Namespace.objects.create(name="contract-a")
        self.b = Namespace.objects.create(name="contract-b")
        self.job = SimpleNamespace(namespace=self.a, logger=logging.getLogger(__name__))

    def test_scoped_parent_update_preserves_address_identity(self):
        addresses = []
        for namespace in (self.a, self.b):
            adapter = UnifiNautobotAdapter(job=self.job)
            PrefixModel.create(
                adapter, {"namespace__name": namespace.name, "network": "192.0.2.0", "prefix_length": 24}, {}
            )
            model = IPAddressModel.create(
                adapter,
                {"parent__namespace__name": namespace.name, "host": "192.0.2.10"},
                {"mask_length": 24, "parent__network": "192.0.2.0", "parent__prefix_length": 24},
            )
            obj = IPAddress.objects.get(parent__namespace=namespace, host="192.0.2.10")
            model.pk = obj.pk  # Native target loading supplies this on later runs.
            addresses.append(obj.pk)
            Prefix.objects.create(namespace=namespace, prefix="192.0.2.0/25", type="network", status=self.status)
            model.update({"mask_length": 25, "parent__prefix_length": 25})
            obj.refresh_from_db()
            self.assertEqual(
                (obj.mask_length, obj.parent.prefix_length, obj.parent.namespace_id), (25, 25, namespace.pk)
            )
        self.assertNotEqual(addresses[0], addresses[1])

    def fixture(self):
        """Create a tagged device and its existing primary assignment."""
        role = Role.objects.create(name="contract-role")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        maker = Manufacturer.objects.create(name="contract-maker")
        dtype = DeviceType.objects.create(manufacturer=maker, model="contract-model")
        platform = Platform.objects.create(name="contract-platform")
        ltype = LocationType.objects.create(name="contract-site")
        ltype.content_types.add(ContentType.objects.get_for_model(Device))
        location = Location.objects.create(name="contract-site", location_type=ltype, status=self.status)
        controller = Controller.objects.create(name="contract-controller", location=location, status=self.status)
        group = ControllerManagedDeviceGroup.objects.create(name="default", controller=controller)
        device = Device.objects.create(
            name="contract-device",
            device_type=dtype,
            role=role,
            location=location,
            status=self.status,
            platform=platform,
            controller_managed_device_group=group,
        )
        device.tags.add(self.tag)
        interface = Interface.objects.create(device=device, name="eth0", label="eth0", type="other", status=self.status)
        interface.tags.add(self.tag)
        old = self.address(self.a, "203.0.113.0/24", "203.0.113.1/24")
        IPAddressToInterface.objects.create(ip_address=old, interface=interface)
        device.primary_ip4 = old
        device.validated_save()
        # Same desired hosts already exist elsewhere, but are not assigned.
        self.address(self.b, "192.0.2.0/24", "192.0.2.10/24")
        self.address(self.b, "2001:db8::/64", "2001:db8::10/64")
        return device, interface

    def address(self, namespace, prefix, address):
        """Create a tagged prefix and address within a namespace."""
        parent = Prefix.objects.create(namespace=namespace, prefix=prefix, type="network", status=self.status)
        parent.tags.add(self.tag)
        obj = IPAddress.objects.create(parent=parent, address=address, status=self.status)
        obj.tags.add(self.tag)
        return obj

    def source(self, namespace=None, device_name="contract-device"):
        """Build a synthetic native source snapshot."""
        namespace = namespace or self.a
        source = Snapshot()
        device = source.device(
            name=device_name,
            controller_managed_device_group__name="default",
            controller_managed_device_group__controller__name="contract-controller",
            device_type__model="contract-model",
            role__name="contract-role",
            location__name="contract-site",
            serial="",
            platform__name="contract-platform",
            primary_ip4__host="192.0.2.10",
            primary_ip4__parent__namespace__name=namespace.name,
            primary_ip6__host="2001:db8::10",
            primary_ip6__parent__namespace__name=namespace.name,
        )
        source.add(device)
        interface = source.interface(
            label="eth0",
            type="other",
            unifi_port_id=1,
            **{f"device__{key}": value for key, value in device.get_identifiers().items()},
        )
        source.add(interface)
        for host, network, mask in (("192.0.2.10", "192.0.2.0", 24), ("2001:db8::10", "2001:db8::", 64)):
            source.add(source.prefix(namespace__name=namespace.name, network=network, prefix_length=mask))
            source.add(
                source.ip_address(
                    host=host,
                    parent__namespace__name=namespace.name,
                    mask_length=mask,
                    parent__network=network,
                    parent__prefix_length=mask,
                )
            )
            source.add(
                source.ip_address_to_interface(
                    ip_address__host=host,
                    ip_address__parent__namespace__name=namespace.name,
                    **{f"interface__{key}": value for key, value in interface.get_identifiers().items()},
                )
            )
        return source

    def sync(self, source, flags=DiffSyncFlags.SKIP_UNMATCHED_DST):
        """Run native synchronization against the transactional inventory."""
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = Snapshot.top_level
        target.load()
        source.sync_to(target, flags=flags)

    def test_existing_device_primary_waits_for_assignments_and_repeat_is_stable(self):
        device, interface = self.fixture()
        source = self.source()
        self.sync(source)
        device.refresh_from_db()
        for ip in (device.primary_ip4, device.primary_ip6):
            self.assertEqual(ip.parent.namespace_id, self.a.pk)
            self.assertTrue(IPAddressToInterface.objects.filter(ip_address=ip, interface=interface).exists())
        before = (
            device.primary_ip4_id,
            device.primary_ip6_id,
            set(IPAddressToInterface.objects.values_list("pk", flat=True)),
        )
        self.sync(source)
        device.refresh_from_db()
        self.assertEqual(
            before,
            (
                device.primary_ip4_id,
                device.primary_ip6_id,
                set(IPAddressToInterface.objects.values_list("pk", flat=True)),
            ),
        )
        # Host text does not change: only the namespace changes.
        self.sync(self.source(self.b))
        device.refresh_from_db()
        self.assertEqual(device.primary_ip4.parent.namespace_id, self.b.pk)
        self.assertEqual(device.primary_ip6.parent.namespace_id, self.b.pk)

    def test_clear_families_independently(self):
        device, _ = self.fixture()
        source = self.source()
        self.sync(source)
        desired = source.get_all("device")[0]
        desired.primary_ip4__host = None
        desired.primary_ip4__parent__namespace__name = None
        self.sync(source)
        device.refresh_from_db()
        self.assertIsNone(device.primary_ip4_id)
        self.assertIsNotNone(device.primary_ip6_id)
        desired.primary_ip4__host = "192.0.2.10"
        desired.primary_ip4__parent__namespace__name = self.a.name
        desired.primary_ip6__host = None
        desired.primary_ip6__parent__namespace__name = None
        self.sync(source)
        device.refresh_from_db()
        self.assertIsNotNone(device.primary_ip4_id)
        self.assertIsNone(device.primary_ip6_id)

    def test_assignment_failure_keeps_old_primary_and_surfaces_native_validation(self):
        device, _ = self.fixture()
        old = device.primary_ip4_id
        with patch.object(
            IPAddressToInterfaceModel, "create", side_effect=ObjectNotCreated("synthetic assignment failure")
        ):
            with self.assertRaises(ValidationError):
                self.sync(self.source(), DiffSyncFlags.SKIP_UNMATCHED_DST | DiffSyncFlags.CONTINUE_ON_FAILURE)
        device.refresh_from_db()
        self.assertEqual(device.primary_ip4_id, old)
        self.assertIsNone(device.primary_ip6_id)

    def _source_ipv4_with_existing_assignment(self):
        """Report the prior assignment so this test isolates admission from retention."""
        source = self.source()
        desired = source.get_all("device")[0]
        desired.primary_ip6__host = None
        desired.primary_ip6__parent__namespace__name = None
        for kind, field, value in (
            ("ip_address_to_interface", "ip_address__host", "2001:db8::10"),
            ("ip_address", "host", "2001:db8::10"),
            ("prefix", "network", "2001:db8::"),
        ):
            for model in list(source.get_all(kind)):
                if getattr(model, field) == value:
                    source.remove(model)
        source.add(source.prefix(namespace__name=self.a.name, network="203.0.113.0", prefix_length=24))
        source.add(
            source.ip_address(
                parent__namespace__name=self.a.name,
                host="203.0.113.1",
                mask_length=24,
                parent__network="203.0.113.0",
                parent__prefix_length=24,
            )
        )
        source.add(
            source.ip_address_to_interface(
                ip_address__parent__namespace__name=self.a.name,
                ip_address__host="203.0.113.1",
                **{
                    f"interface__{key}": value
                    for key, value in source.get_all("interface")[0].get_identifiers().items()
                },
            )
        )
        return source

    def _assert_normal_sync_preserves_foreign_endpoint(self, endpoint, flags):
        """Exercise admission before assignment creation, without mocking native writes."""
        device, interface = self.fixture()
        address = self.address(self.a, "192.0.2.0/24", "192.0.2.10/24")
        foreign = address if endpoint == "address" else interface
        foreign.tags.remove(self.tag)
        before = type(foreign).objects.values().get(pk=foreign.pk)
        assignments = set(IPAddressToInterface.objects.values_list("pk", flat=True))
        primaries = (device.primary_ip4_id, device.primary_ip6_id)
        source = self._source_ipv4_with_existing_assignment()
        failure = None
        try:
            self.sync(source, flags=flags)
        except (ObjectNotCreated, ObjectNotUpdated, ValidationError) as error:
            failure = error
        foreign.refresh_from_db()
        device.refresh_from_db()
        self.assertFalse(foreign.tags.filter(name=UNIFI_SSOT_TAG).exists())
        self.assertEqual(before, type(foreign).objects.values().get(pk=foreign.pk))
        self.assertEqual(assignments, set(IPAddressToInterface.objects.values_list("pk", flat=True)))
        self.assertEqual(primaries, (device.primary_ip4_id, device.primary_ip6_id))
        self.assertFalse(IPAddressToInterface.objects.filter(ip_address=address, interface=interface).exists())
        self.assertIsNotNone(failure, "Native sync must report the ownership rejection")

    def test_normal_sync_does_not_adopt_or_assign_foreign_address(self):
        self._assert_normal_sync_preserves_foreign_endpoint("address", DiffSyncFlags.NONE)

    def test_normal_sync_does_not_adopt_or_assign_foreign_interface(self):
        self._assert_normal_sync_preserves_foreign_endpoint("interface", DiffSyncFlags.NONE)

    def test_continued_sync_does_not_adopt_or_assign_foreign_address(self):
        self._assert_normal_sync_preserves_foreign_endpoint("address", DiffSyncFlags.CONTINUE_ON_FAILURE)

    def test_continued_sync_does_not_adopt_or_assign_foreign_interface(self):
        self._assert_normal_sync_preserves_foreign_endpoint("interface", DiffSyncFlags.CONTINUE_ON_FAILURE)

    def test_deferred_primary_rejects_foreign_address_even_if_already_assigned(self):
        device, interface = self.fixture()
        old_primary = device.primary_ip4_id
        foreign = self.address(self.a, "192.0.2.0/24", "192.0.2.10/24")
        foreign.tags.remove(self.tag)
        IPAddressToInterface.objects.create(ip_address=foreign, interface=interface)
        adapter = UnifiNautobotAdapter(job=self.job)
        adapter._primary_ips = [
            {
                "device": self.source().get_all("device")[0].get_identifiers(),
                "primary_ip4": {"host": "192.0.2.10", "parent__namespace__name": self.a.name},
            }
        ]
        with self.assertRaises(ObjectNotUpdated):
            adapter.sync_complete(source=None, adapter=None)
        device.refresh_from_db()
        self.assertEqual(device.primary_ip4_id, old_primary)

    def test_assignment_create_rejects_foreign_interface(self):
        _, interface = self.fixture()
        address = IPAddress.objects.get(host="203.0.113.1")
        interface.tags.remove(self.tag)
        link = self.source().get_all("ip_address_to_interface")[0]
        link.ip_address__host = "203.0.113.1"
        IPAddressToInterface.objects.filter(ip_address=address, interface=interface).delete()
        with self.assertRaises(ObjectNotCreated):
            IPAddressToInterfaceModel.create(UnifiNautobotAdapter(job=self.job), link.get_identifiers(), {})
        self.assertFalse(IPAddressToInterface.objects.filter(ip_address=address, interface=interface).exists())

    def test_assignment_create_rejects_foreign_address(self):
        _, interface = self.fixture()
        address = IPAddress.objects.get(host="203.0.113.1")
        address.tags.remove(self.tag)
        IPAddressToInterface.objects.filter(ip_address=address, interface=interface).delete()
        link = self.source().get_all("ip_address_to_interface")[0]
        link.ip_address__host = "203.0.113.1"
        with self.assertRaises(ObjectNotCreated):
            IPAddressToInterfaceModel.create(UnifiNautobotAdapter(job=self.job), link.get_identifiers(), {})
        self.assertFalse(IPAddressToInterface.objects.filter(ip_address=address, interface=interface).exists())

    def test_assignment_queryset_requires_both_owned_endpoints(self):
        _, interface = self.fixture()
        address = IPAddress.objects.get(host="203.0.113.1")
        self.assertEqual(IPAddressToInterfaceModel.get_queryset().count(), 1)
        address.tags.remove(self.tag)
        self.assertEqual(IPAddressToInterfaceModel.get_queryset().count(), 0)
        address.tags.add(self.tag)
        interface.tags.remove(self.tag)
        self.assertEqual(IPAddressToInterfaceModel.get_queryset().count(), 0)

    def test_deferred_primary_rejects_foreign_device(self):
        device, _ = self.fixture()
        old_primary = device.primary_ip4_id
        device.tags.remove(self.tag)
        adapter = UnifiNautobotAdapter(job=self.job)
        adapter._primary_ips = [{"device": {"name": device.name}, "primary_ip4": None}]
        with self.assertRaises(ObjectNotUpdated):
            adapter.sync_complete(source=None, adapter=None)
        device.refresh_from_db()
        self.assertEqual(device.primary_ip4_id, old_primary)

    def test_new_device_receives_primaries_after_native_assignment_creation(self):
        self.fixture()
        self.sync(self.source(device_name="contract-new-device"))
        device = Device.objects.get(name="contract-new-device")
        for ip in (device.primary_ip4, device.primary_ip6):
            self.assertEqual(ip.parent.namespace_id, self.a.pk)
            self.assertTrue(IPAddressToInterface.objects.filter(ip_address=ip, interface__device=device).exists())

    def test_native_job_mapping_failures_and_dryrun_leave_inventory_unchanged(self):
        device, _ = self.fixture()
        user = get_user_model().objects.create_user(username="contract-user")
        controller = SimpleNamespace(
            name="contract-controller",
            location=device.location,
            external_integration=SimpleNamespace(
                remote_url="https://controller.invalid",
                verify_ssl=True,
                timeout=1,
                secrets_group=SimpleNamespace(get_secret_value=lambda **kwargs: "synthetic-test-only"),
            ),
        )

        async def sites():
            return [Site({"name": "default"})]

        async def devices():
            return [
                UnifiDevice(
                    {
                        "name": "contract-device",
                        "model": "U7LT",
                        "type": "uap",
                        "serial": "synthetic",
                        "port_table": [],
                        "config_network": {"type": "static", "ip": "192.0.2.10", "netmask": "24"},
                    }
                )
            ]

        models = (Device, Interface, Prefix, IPAddress, IPAddressToInterface)
        before = [list(model.objects.order_by("pk").values()) for model in models]
        unmatched = [{"prefixes": ["198.51.100.0/24"], "namespace_id": str(self.a.pk)}]
        valid = [{"prefixes": ["192.0.2.0/24"], "namespace_id": str(self.a.pk)}]
        ambiguous = valid + [{"prefixes": ["192.0.2.0/25"], "namespace_id": str(self.b.pk)}]
        config = structlog.get_config()
        try:
            for rules in ([], unmatched, ambiguous, valid):
                with self.subTest(rules=rules):
                    job = UnifiDataSource()
                    job.job_result = JobResult.objects.create(name="contract-unifi", user=user)
                    with (
                        patch(
                            "nautobot_ssot_unifi.ssot.adapters.Client",
                            return_value=SimpleNamespace(
                                get_sites=AsyncMock(side_effect=sites),
                                get_devices=AsyncMock(side_effect=devices),
                            ),
                        ),
                        patch("nautobot_ssot_unifi.jobs.fqdn_to_ip", return_value="192.0.2.1"),
                    ):
                        kwargs = {
                            "dryrun": rules == valid,
                            "debug": False,
                            "controller": controller,
                            "default_location": None,
                            "location_type": None,
                            "namespace": self.a,
                            "address_scopes": rules,
                        }
                        if rules == valid:
                            job.run(**kwargs)
                        else:
                            with self.assertRaises(ValueError):
                                job.run(**kwargs)
                    self.assertEqual(before, [list(model.objects.order_by("pk").values()) for model in models])
        finally:
            structlog.configure(**config)
