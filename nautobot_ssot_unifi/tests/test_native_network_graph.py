"""Configured network subnets and DHCP spans use native owned IPAM records."""

# White-box integration tests exercise private connector extension boundaries.
# pylint: disable=protected-access,duplicate-code

from typing import Any
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from asgiref.sync import async_to_sync
from aiounifi.models.site import Site
from diffsync.enum import DiffSyncFlags
from diffsync.exceptions import ObjectNotCreated
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from nautobot.extras.models import MetadataType, ObjectMetadata
from nautobot.ipam.models import VLAN, VLANGroup, Prefix, IPAddressRange

from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot._bindings import _BindingSession
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter, UnifiNautobotAdapter
from nautobot_ssot_unifi.ssot.address_scopes import AddressScopeResolver
from nautobot_ssot_unifi.tests import test_native_namespaces as fixtures


class NativeNetworkGraphTests(TestCase):
    """Verify the actual native object graph, not a mocked model writer."""

    bind = fixtures.NativeNamespaceTests.bind
    job: Any
    integration: Any
    a: Any
    b: Any
    tag: Any
    status: Any

    def setUp(self):
        fixtures.NativeNamespaceTests.setUp(self)
        self.group = VLANGroup.objects.create(name="site-a")
        metadata = MetadataType.objects.get(name="UniFi inventory ownership")
        metadata.content_types.add(
            *(ContentType.objects.get_for_model(model) for model in (VLAN, Prefix, IPAddressRange))
        )
        self.job.sync_vlans = True
        self.job._unifi_vlan_groups = {"site-a": self.group.pk}

    @staticmethod
    def _network(**changes):
        """The gateway address identifies a configured subnet, not a host lease."""
        return {
            "_id": "lan",
            "name": "Example",
            "purpose": "corporate",
            "vlan": 20,
            "ip_subnet": "192.0.2.1/24",
            "dhcpd_enabled": True,
            "dhcpd_start": "192.0.2.10",
            "dhcpd_stop": "192.0.2.100",
            **changes,
        }

    def _adapter(self, resolver=None):
        """Build the source model registry without collecting VLAN inventory."""
        self.job._unifi_bindings = _BindingSession(self.integration.pk)
        return UnifiAdapter(
            job=self.job,
            controller_name="contract-controller",
            default_location_type="contract-site",
            default_location_name="contract-site",
            namespace_name=self.a.name,
            address_scope_resolver=resolver,
        )

    def _source(self, rows, resolver=None):
        """Build an opt-in snapshot from synthetic network configuration."""
        source = self._adapter(resolver)
        loader = getattr(source, "_load_network_graph", None)
        self.assertTrue(callable(loader), "Configured subnet/DHCP graph loader is missing")
        source.top_level = ("vlan", "network_prefix", "ip_address_range")
        networks = async_to_sync(source._load_vlans)("site-a", rows)
        async_to_sync(loader)("site-a", rows, networks)
        return source

    def test_graph_projection_is_read_only_and_uses_the_supplied_vlan_map(self):
        source = self._adapter()
        vlan_id = uuid4()
        async_to_sync(source._load_network_graph)("site-a", [self._network()], {"lan": vlan_id})
        self.assertEqual(len(source.get_all("network_prefix")), 1)
        self.assertEqual(source.get_all("network_prefix")[0].vlan__id, vlan_id)
        self.assertEqual(len(source.get_all("ip_address_range")), 1)
        self.assertFalse(Prefix.objects.filter(namespace=self.a).exists())
        self.assertFalse(IPAddressRange.objects.exists())
        self.assertFalse(ObjectMetadata.objects.exists())

    def test_graph_projection_does_not_invent_a_missing_vlan_binding(self):
        source = self._adapter()
        async_to_sync(source._load_network_graph)("site-a", [self._network()], {})
        self.assertEqual(source.get_all("network_prefix"), [])
        self.assertEqual(source.get_all("ip_address_range"), [])

    def _sync(self, source, strict=False):
        """Apply through native SSoT and return the target adapter."""
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        flags = UnifiDataSource().diffsync_flags
        if strict:
            flags &= ~DiffSyncFlags.CONTINUE_ON_FAILURE
        source.sync_to(target, flags=flags)
        return target

    def test_configured_subnet_and_pool_are_native_and_repeat_without_changes(self):
        rows = [self._network()]
        self._sync(self._source(rows))
        prefix = Prefix.objects.get(namespace=self.a, network="192.0.2.0", prefix_length=24)
        pool = IPAddressRange.objects.get(parent=prefix)
        self.assertEqual(prefix.vlan.vid, 20)
        self.assertEqual((str(pool.start_host), str(pool.end_host)), ("192.0.2.10", "192.0.2.100"))
        self.assertFalse(pool.count_as_utilized)
        self.assertFalse(pool.is_exclusive)
        original = prefix.pk, pool.pk
        source = self._source(rows)
        target = self._sync(source)
        self.assertEqual(source.diff_to(target).summary()["update"], 0)
        self.assertEqual(
            (Prefix.objects.get(pk=original[0]).pk, IPAddressRange.objects.get(pk=original[1]).pk), original
        )
        self.assertEqual(ObjectMetadata.objects.filter(metadata_type__name="UniFi inventory ownership").count(), 3)

    def test_protected_untagged_corporate_network_links_to_vlan_one(self):
        self._sync(self._source([self._network(vlan=None, vlan_enabled=False, attr_no_delete=True)]))
        self.assertTrue(Prefix.objects.filter(namespace=self.a, network="192.0.2.0", prefix_length=24).exists())
        prefix = Prefix.objects.get(namespace=self.a, network="192.0.2.0", prefix_length=24)
        self.assertEqual(prefix.vlan.vid, 1)
        self.assertEqual(IPAddressRange.objects.get().parent_id, prefix.pk)

    def test_ordinary_untagged_network_does_not_imply_vlan_one(self):
        self._sync(self._source([self._network(vlan=None, vlan_enabled=False)]))
        self.assertFalse(VLAN.objects.exists())
        self.assertFalse(Prefix.objects.filter(namespace=self.a).exists())
        self.assertFalse(IPAddressRange.objects.exists())

    def test_collection_projects_configured_networks_before_native_sync(self):
        self.job.controller = SimpleNamespace(name="contract-controller", external_integration=self.integration)
        source = self._adapter()
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=[Site({"name": "default", "_id": "site-a"})]),
            get_devices=AsyncMock(return_value=[]),
            _get_vlan_configuration=AsyncMock(return_value=([self._network()], [])),
            logout=AsyncMock(),
        )
        with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
            source.load("controller.example", 443, "reader", secrets.token_hex(8), True, 1)
        source.top_level = ("vlan", "network_prefix", "ip_address_range")
        self._sync(source)
        self.assertTrue(Prefix.objects.filter(namespace=self.a, network="192.0.2.0", prefix_length=24).exists())
        prefix = Prefix.objects.get(namespace=self.a, network="192.0.2.0", prefix_length=24)
        self.assertEqual(IPAddressRange.objects.get().parent_id, prefix.pk)
        client.logout.assert_awaited_once()

    def test_existing_unbound_prefix_is_held_instead_of_implicitly_adopted(self):
        existing = Prefix.objects.create(namespace=self.a, prefix="192.0.2.0/24", type="network", status=self.status)
        source = self._source([self._network()])
        self._sync(source)
        existing.refresh_from_db()
        self.assertIsNone(existing.vlan_id)
        self.assertFalse(IPAddressRange.objects.exists())
        self.assertTrue(
            any(row["kind"] == "network_prefix" and row["reason"] == "identity-conflict" for row in source._held)
        )

    def test_reviewed_existing_prefix_binding_preserves_its_uuid(self):
        existing = Prefix.objects.create(namespace=self.a, prefix="192.0.2.0/24", type="network", status=self.status)
        self.bind(existing, f"lan:ipv4:{self.a.pk}:192.0.2.0/24")
        self._sync(self._source([self._network()]))
        existing.refresh_from_db()
        self.assertEqual(Prefix.objects.filter(namespace=self.a).count(), 1)
        self.assertEqual(existing.vlan.vid, 20)
        self.assertEqual(IPAddressRange.objects.get().parent_id, existing.pk)

    def test_configured_prefix_does_not_duplicate_address_derived_prefix_and_namespace_isolated(self):
        Prefix.objects.create(namespace=self.b, prefix="192.0.2.0/24", type="network", status=self.status)
        self._sync(self._source([self._network()]))
        source = self._source([self._network()])
        interface = source.interface(id=uuid4(), label="eth0", device__id=uuid4(), type="other")
        async_to_sync(source._assign_ip)("192.0.2.10", "255.255.255.0", interface)
        self.assertEqual(source.get_all("prefix"), [])
        target = UnifiNautobotAdapter(job=self.job)
        target.load()
        self.assertEqual(target.get_all("prefix"), [])
        self.assertEqual(Prefix.objects.filter(namespace=self.b).count(), 1)
        self.assertIsNone(Prefix.objects.get(namespace=self.b).vlan_id)

    def test_dhcp_endpoint_and_label_update_preserves_range_identity(self):
        self._sync(self._source([self._network()]))
        pool = IPAddressRange.objects.get()
        self._sync(self._source([self._network(name="Renamed", dhcpd_stop="192.0.2.150")]))
        pool.refresh_from_db()
        self.assertEqual(IPAddressRange.objects.count(), 1)
        self.assertEqual(str(pool.end_host), "192.0.2.150")
        self.assertEqual(pool.name, "Renamed DHCP")

    def test_omitted_subnet_or_pool_and_invalid_pool_preserve_last_known_records(self):
        self._sync(self._source([self._network()]))
        prefix = Prefix.objects.get(namespace=self.a, network="192.0.2.0", prefix_length=24)
        pool = IPAddressRange.objects.get(parent=prefix)
        for changes in ({"ip_subnet": None}, {"dhcpd_start": None}, {"dhcpd_stop": "198.51.100.10"}):
            with self.subTest(changes=changes):
                self._sync(self._source([self._network(**changes)]))
                pool.refresh_from_db()
                self.assertEqual(str(pool.end_host), "192.0.2.100")
                self.assertEqual(pool.parent_id, prefix.pk)

    def test_protected_wan_is_not_a_lan_prefix_or_dhcp_pool(self):
        rows = [self._network(purpose="wan", vlan=20, attr_no_delete=True)]
        self._sync(self._source(rows))
        self.assertFalse(Prefix.objects.filter(namespace=self.a).exists())
        self.assertFalse(IPAddressRange.objects.exists())

    def test_changed_cidr_cannot_reparent_a_retained_pool(self):
        self._sync(self._source([self._network()]))
        pool = IPAddressRange.objects.get()
        original_parent = pool.parent_id
        self._sync(self._source([self._network(ip_subnet="192.0.2.1/25")]))
        pool.refresh_from_db()
        self.assertEqual(pool.parent_id, original_parent)
        self.assertFalse(Prefix.objects.filter(namespace=self.a, prefix_length=25).exists())

    def test_new_prefix_cannot_reparent_a_foreign_range(self):
        parent = Prefix.objects.create(namespace=self.a, prefix="192.0.0.0/16", type="network", status=self.status)
        pool = IPAddressRange.objects.create(
            parent=parent, start_host="192.0.2.10", end_host="192.0.2.100", status=self.status
        )
        source = self._source([self._network()])
        self._sync(source)
        pool.refresh_from_db()
        self.assertEqual(pool.parent_id, parent.pk)
        self.assertFalse(Prefix.objects.filter(namespace=self.a, prefix_length=24).exists())
        self.assertTrue(any(row["reason"] == "identity-conflict" for row in source._held))

    def test_write_rechecks_ranges_created_after_preview(self):
        source = self._source([self._network()])
        parent = Prefix.objects.create(namespace=self.a, prefix="192.0.0.0/16", type="network", status=self.status)
        pool = IPAddressRange.objects.create(
            parent=parent, start_host="192.0.2.10", end_host="192.0.2.100", status=self.status
        )
        with self.assertRaises(ObjectNotCreated):
            self._sync(source, strict=True)
        pool.refresh_from_db()
        self.assertEqual(pool.parent_id, parent.pk)
        self.assertFalse(Prefix.objects.filter(namespace=self.a, prefix_length=24).exists())

    def test_native_range_reparenting_is_rolled_back_if_precheck_is_raced(self):
        source = self._source([self._network()])
        parent = Prefix.objects.create(namespace=self.a, prefix="192.0.0.0/16", type="network", status=self.status)
        pool = IPAddressRange.objects.create(
            parent=parent, start_host="192.0.2.10", end_host="192.0.2.100", status=self.status
        )
        with patch("nautobot_ssot_unifi.ssot._ipam._ranges_reparented_by", return_value=IPAddressRange.objects.none()):
            with self.assertRaises(ObjectNotCreated):
                self._sync(source, strict=True)
        pool.refresh_from_db()
        self.assertEqual(pool.parent_id, parent.pk)
        self.assertFalse(Prefix.objects.filter(namespace=self.a, prefix_length=24).exists())

    def test_subnet_requires_complete_unique_namespace_coverage_including_its_interior(self):
        cases = [
            [(self.a, ["192.0.2.0/26", "192.0.2.192/26"]), (self.b, ["192.0.2.64/26", "192.0.2.128/26"])],
            [(self.a, ["192.0.2.0/26", "192.0.2.192/26"])],
            [(self.a, ["192.0.2.0/24"]), (self.b, ["192.0.2.64/26"])],
        ]
        for scopes in cases:
            with self.subTest(scopes=scopes):
                resolver = AddressScopeResolver(
                    [{"namespace_id": str(ns.pk), "prefixes": prefixes} for ns, prefixes in scopes], self.a.name
                )
                source = self._source([self._network(dhcpd_start="192.0.2.80")], resolver)
                self.assertEqual(source.get_all("network_prefix"), [])
                self.assertEqual(source.get_all("ip_address_range"), [])
                self.assertTrue(any(row["reason"] == "invalid-network" for row in source._held))

    def test_one_namespace_may_cover_a_subnet_with_multiple_adjacent_rules(self):
        resolver = AddressScopeResolver(
            [{"namespace_id": str(self.a.pk), "prefixes": ["192.0.2.0/25", "192.0.2.128/25"]}], self.a.name
        )
        self._sync(self._source([self._network()], resolver))
        self.assertEqual(IPAddressRange.objects.get().parent.namespace_id, self.a.pk)

    def test_reviewed_range_binding_does_not_depend_on_a_tag(self):
        self._sync(self._source([self._network()]))
        pool = IPAddressRange.objects.get()
        pool.tags.remove(self.tag)
        self._sync(self._source([self._network(dhcpd_stop="192.0.2.150")]))
        pool.refresh_from_db()
        self.assertEqual(str(pool.end_host), "192.0.2.150")
