"""Native per-reporter neighbor transactions preserve physical inventory."""

# Private-boundary tests use synthetic fixtures.
# pylint: disable=protected-access,duplicate-code

from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from diffsync.exceptions import ObjectNotCreated, ObjectNotUpdated
from nautobot.dcim.models import (
    Cable,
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
from nautobot.extras.models import (
    ExternalIntegration,
    MetadataType,
    ObjectMetadata,
    Relationship,
    RelationshipAssociation,
    Role,
    Status,
    Tag,
)

from nautobot_ssot_unifi.const import UNIFI_SSOT_TAG
from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot._bindings import _BindingSession
from nautobot_ssot_unifi.ssot._neighbors import _observation, _read_observation
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter, UnifiNautobotAdapter


class NativeNeighborTests(TestCase):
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

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def setUp(self):
        populate_status_choices(apps, None, verbosity=0)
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
        maker = Manufacturer.objects.create(name="synthetic-manufacturer")
        device_type = DeviceType.objects.create(manufacturer=maker, model="synthetic-model")
        platform = Platform.objects.create(name="synthetic-platform")
        location_type = LocationType.objects.create(name="contract-site")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        location = Location.objects.create(name="contract-site", location_type=location_type, status=self.status)
        controller = Controller.objects.create(
            name="contract-controller", location=location, status=self.status, external_integration=self.integration
        )
        self.job.controller = controller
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
        self.interface.type = "1000base-t"
        self.interface.validated_save()
        self.peer_device = Device.objects.create(
            name="peer-device",
            controller_managed_device_group=group,
            device_type=self.device.device_type,
            role=self.device.role,
            location=self.device.location,
            status=self.status,
            platform=self.device.platform,
        )
        self.peer_device.tags.add(self.tag)
        self.peer = Interface.objects.create(
            device=self.peer_device, name="eth1", type="1000base-t", status=self.status
        )
        self.peer.tags.add(self.tag)
        self.bind(self.peer_device, "device-b")
        self.bind(self.peer, '["device-b","ifname","eth1"]')
        content = ContentType.objects.get_for_model(Interface)
        metadata_type = MetadataType.objects.create(name="UniFi neighbor observations", data_type="json")
        metadata_type.content_types.add(content)
        self.relationship = Relationship.objects.create(
            key="unifi_observed_neighbor",
            label="Last-known UniFi neighbors",
            type="symmetric-many-to-many",
            source_type=content,
            destination_type=content,
            source_label="Last-known UniFi neighbors",
            destination_label="Last-known UniFi neighbors",
        )
        self.job.sync_neighbors = True
        self.job._unifi_bindings = _BindingSession(self.integration.pk)
        for device, source_id in ((self.device, "device-a"), (self.peer_device, "device-b")):
            self.job._unifi_bindings.plan("device", "site-a", source_id, {"name": device.name})
        for interface, source_id in (
            (self.interface, '["device-a","ifname","eth0"]'),
            (self.peer, '["device-b","ifname","eth1"]'),
        ):
            self.job._unifi_bindings.plan(
                "interface",
                "site-a",
                source_id,
                {"device_id": interface.device_id, "name": interface.name},
            )

    def source(self, reporters, now=None):
        """Build a complete synthetic report without changing inventory."""
        now = now or self.now
        source = UnifiAdapter(
            job=self.job,
            controller_name="contract-controller",
            default_location_type="contract-site",
            default_location_name="contract-site",
        )
        source.top_level = ("neighbor",)
        self.job._unifi_neighbor_proofs = {}
        for reporter, peers in reporters:
            previous = _read_observation(reporter.pk, self.integration.pk, "site-a")
            document = _observation(
                previous,
                self.integration.pk,
                "site-a",
                {peer.pk: {"lldp"} for peer in peers},
                now,
            )
            self.job._unifi_neighbor_proofs[reporter.pk] = {
                "device": {
                    "state": 1,
                    "last_seen": now.timestamp() - 1,
                    "next_heartbeat_at": now.timestamp() + 10,
                },
                "now": now,
                "site_id": "site-a",
            }
            source.add(source.neighbor(id=reporter.pk, neighbor_observations=document))
        return source

    def sync(self, source):
        """Apply through the native adapter and normal Job retention flags."""
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        source.sync_to(target, flags=UnifiDataSource().diffsync_flags)
        return target

    def test_preview_reciprocal_deduplication_omission_reappearance_and_cable_preservation(
        self,
    ):
        inventory_changed_at = self.interface.last_updated
        source = self.source([(self.interface, [self.peer]), (self.peer, [self.interface])])
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        source.diff_to(target)
        self.assertFalse(RelationshipAssociation.objects.exists())
        self.assertFalse(ObjectMetadata.objects.filter(metadata_type__name="UniFi neighbor observations").exists())
        self.sync(source)
        self.assertEqual(RelationshipAssociation.objects.count(), 1)
        self.assertFalse(Cable.objects.exists())
        other = _read_observation(self.peer.pk, self.integration.pk, "site-a")
        self.sync(self.source([(self.interface, [])], self.now + timedelta(seconds=30)))
        missing = _read_observation(self.interface.pk, self.integration.pk, "site-a")
        self.assertEqual(missing["peers"][0]["presence"], "not-observed")
        self.assertEqual(_read_observation(self.peer.pk, self.integration.pk, "site-a"), other)
        self.sync(self.source([(self.interface, [self.peer])], self.now + timedelta(seconds=60)))
        self.assertEqual(RelationshipAssociation.objects.count(), 1)
        self.assertEqual(
            len(_read_observation(self.interface.pk, self.integration.pk, "site-a")["peers"]),
            1,
        )
        self.interface.refresh_from_db()
        self.assertEqual(self.interface.status_id, self.status.pk)
        self.assertEqual(self.interface.last_updated, inventory_changed_at)

    def test_metadata_failure_rolls_back_new_edges_and_preserves_other_reporters(self):
        source = self.source([(self.interface, [self.peer]), (self.peer, [self.interface])])
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        desired = source.get("neighbor", str(self.interface.pk))
        with patch.object(
            ObjectMetadata,
            "validated_save",
            side_effect=ValidationError("test-only failure"),
        ):
            with self.assertRaises(ObjectNotCreated):
                target.neighbor.create(target, desired.get_identifiers(), desired.get_attrs())
        self.assertFalse(RelationshipAssociation.objects.exists())
        desired = source.get("neighbor", str(self.peer.pk))
        target.neighbor.create(target, desired.get_identifiers(), desired.get_attrs())
        self.assertEqual(RelationshipAssociation.objects.count(), 1)
        self.assertIsNone(_read_observation(self.interface.pk, self.integration.pk, "site-a"))
        self.assertIsNotNone(_read_observation(self.peer.pk, self.integration.pk, "site-a"))

    def test_later_sample_cannot_overwrite_a_changed_observation_baseline(self):

        stale_source = self.source([(self.interface, [])], self.now + timedelta(seconds=60))
        stale_proofs = dict(self.job._unifi_neighbor_proofs)
        stale_target = UnifiNautobotAdapter(job=self.job)
        stale_target.top_level = stale_source.top_level
        stale_target.load()
        # Another sync commits a peer after this run's read-only snapshot.
        self.sync(self.source([(self.interface, [self.peer])], self.now + timedelta(seconds=30)))
        current = _read_observation(self.interface.pk, self.integration.pk, "site-a")
        self.job._unifi_neighbor_proofs = stale_proofs
        desired = stale_source.get("neighbor", str(self.interface.pk))
        existing = stale_target.get_all("neighbor")
        with self.assertRaises((ObjectNotCreated, ObjectNotUpdated)):
            if existing:
                existing[0].update(desired.get_attrs())
            else:
                stale_target.neighbor.create(stale_target, desired.get_identifiers(), desired.get_attrs())
        self.assertEqual(_read_observation(self.interface.pk, self.integration.pk, "site-a"), current)
        self.assertEqual(RelationshipAssociation.objects.count(), 1)

    def test_empty_site_collection_keeps_the_last_observation(self):
        self.sync(self.source([(self.interface, [self.peer])]))
        previous = _read_observation(self.interface.pk, self.integration.pk, "site-a")
        source = UnifiAdapter(
            job=self.job,
            controller_name="contract-controller",
            default_location_type="contract-site",
            default_location_name="contract-site",
        )
        client = SimpleNamespace(get_sites=AsyncMock(return_value=[]), logout=AsyncMock())
        with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
            source.load(host="controller.example", port=443, username="", password=None, verify_cert=True, timeout=1)
        source.top_level = ("neighbor",)
        self.sync(source)
        self.assertEqual(_read_observation(self.interface.pk, self.integration.pk, "site-a"), previous)
        self.assertEqual(RelationshipAssociation.objects.filter(relationship=self.relationship).count(), 1)
        client.logout.assert_awaited_once_with()

    def test_disabled_option_does_not_require_neighbor_schema(self):
        self.job.sync_neighbors = False
        self.relationship.delete()
        source = UnifiAdapter(
            job=self.job,
            controller_name="contract-controller",
            default_location_type="contract-site",
            default_location_name="contract-site",
        )
        client = SimpleNamespace(get_sites=AsyncMock(return_value=[]), logout=AsyncMock())
        with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
            source.load(host="controller.example", port=443, username="", password=None, verify_cert=True, timeout=1)
        self.assertNotIn("neighbor", source.top_level)
        client.logout.assert_awaited_once_with()

    def test_invalid_schema_closes_the_session_before_source_reads(self):
        self.relationship.delete()
        source = UnifiAdapter(
            job=self.job,
            controller_name="contract-controller",
            default_location_type="contract-site",
            default_location_name="contract-site",
        )
        client = SimpleNamespace(get_sites=AsyncMock(return_value=[]), logout=AsyncMock())
        with patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client):
            with self.assertRaises(ValueError):
                source.load(
                    host="controller.example", port=443, username="", password=None, verify_cert=True, timeout=1
                )
        client.get_sites.assert_not_awaited()
        client.logout.assert_awaited_once_with()

    def test_foreign_observation_owner_and_changed_native_parent_block_writes(self):
        source = self.source([(self.interface, [self.peer])])
        metadata = ObjectMetadata(
            metadata_type=MetadataType.objects.get(name="UniFi neighbor observations"),
            assigned_object=self.interface,
            scoped_fields=[],
        )
        foreign = _observation(None, "00000000-0000-0000-0000-000000000002", "site-a", {}, self.now)
        metadata.value = foreign
        metadata.validated_save()
        target = UnifiNautobotAdapter(job=self.job)
        desired = source.get("neighbor", str(self.interface.pk))
        with self.assertRaises(ObjectNotCreated):
            target.neighbor.create(target, desired.get_identifiers(), desired.get_attrs())
        self.assertFalse(RelationshipAssociation.objects.exists())

        metadata.delete()
        self.peer.device = self.device
        self.peer.validated_save()
        with self.assertRaises(ObjectNotCreated):
            target.neighbor.create(target, desired.get_identifiers(), desired.get_attrs())
        self.assertFalse(RelationshipAssociation.objects.exists())

    def test_invalid_relationship_definition_fails_before_source_inventory_changes(
        self,
    ):
        source = self.source([])
        self.job.controller = SimpleNamespace(external_integration=self.integration)
        self.relationship.type = "many-to-many"
        self.relationship.validated_save()
        with self.assertRaises(ValueError):
            async_to_sync(source._prepare_bindings)()
        self.assertFalse(RelationshipAssociation.objects.exists())

    def test_logical_management_binding_cannot_create_neighbors_even_with_ethernet_type(
        self,
    ):
        metadata = ObjectMetadata.objects.get(
            assigned_object_id=self.peer.pk,
            metadata_type__name="UniFi inventory ownership",
        )
        metadata.value = {
            **metadata.value,
            "source_object_id": '["device-b","management","config_network"]',
        }
        metadata.validated_save()
        self.job._unifi_bindings = _BindingSession(self.integration.pk)
        self.job._unifi_bindings.plan("device", "site-a", "device-a", {"name": self.device.name})
        self.job._unifi_bindings.plan("device", "site-a", "device-b", {"name": self.peer.device.name})
        self.job._unifi_bindings.plan(
            "interface",
            "site-a",
            '["device-a","ifname","eth0"]',
            {"device_id": self.device.pk, "name": self.interface.name},
        )
        self.job._unifi_bindings.plan(
            "interface",
            "site-a",
            '["device-b","management","config_network"]',
            {"device_id": self.peer.device_id, "name": self.peer.name},
        )
        source = self.source([(self.interface, [self.peer])])
        target = UnifiNautobotAdapter(job=self.job)
        desired = source.get("neighbor", str(self.interface.pk))
        with self.assertRaises(ObjectNotCreated):
            target.neighbor.create(target, desired.get_identifiers(), desired.get_attrs())
        self.assertFalse(RelationshipAssociation.objects.exists())
        self.assertIsNone(_read_observation(self.interface.pk, self.integration.pk, "site-a"))

    def test_contradictory_device_and_port_lldp_projections_hold_the_reporter(self):
        source = self.source([])
        first = '["device-a","ifname","eth0"]'
        source._neighbor_devices = {
            "site-a": {
                "device-a": {
                    "state": 1,
                    "last_seen": self.now.timestamp() - 1,
                    "next_heartbeat_at": self.now.timestamp() + 10,
                    "uplink": {"type": "wireless"},
                    "lldp_table": [
                        {
                            "local_port_name": "eth0",
                            "is_wired": True,
                            "chassis_id": "unknown",
                            "port_id": "eth1",
                        }
                    ],
                    "port_table": [{"ifname": "eth0", "lldp_table": []}],
                }
            }
        }
        source._neighbor_interfaces = {
            ("site-a", "device-a", first): (
                source.interface(
                    id=self.interface.pk,
                    label="eth0",
                    device__id=self.device.pk,
                    type="1000base-t",
                ),
                {"port_idx": None, "ifname": "eth0"},
            )
        }
        source._collection_completed_at = self.now
        async_to_sync(source._load_neighbors)()
        self.assertEqual(source.get_all("neighbor"), [])
        self.assertTrue(any(row["reason"] == "incomplete-neighbor-evidence" for row in source._held))

    def test_conflicting_local_lldp_index_and_alias_hold_the_reporter(self):
        source = self.source([])
        identity = '["device-a","ifname","eth0"]'
        source._neighbor_devices = {
            "site-a": {
                "device-a": {
                    "state": 1,
                    "last_seen": self.now.timestamp() - 1,
                    "next_heartbeat_at": self.now.timestamp() + 10,
                    "uplink": {"type": "wireless"},
                    "lldp_table": [
                        {
                            "local_port_idx": 2,
                            "local_port_name": "eth0",
                            "is_wired": True,
                            "chassis_id": "unknown",
                            "port_id": "eth1",
                        }
                    ],
                    "port_table": [{"port_idx": 1}],
                }
            }
        }
        source._neighbor_interfaces = {
            ("site-a", "device-a", identity): (
                source.interface(
                    id=self.interface.pk,
                    label="eth0",
                    device__id=self.device.pk,
                    type="1000base-t",
                ),
                {"port_idx": 1, "ifname": "eth0"},
            )
        }
        source._collection_completed_at = self.now
        async_to_sync(source._load_neighbors)()
        self.assertEqual(source.get_all("neighbor"), [])
        self.assertTrue(any(row["reason"] == "incomplete-neighbor-evidence" for row in source._held))

    def test_source_resolves_vendor_mac_only_through_exact_bound_device_and_os_alias(
        self,
    ):
        source = self.source([])
        first, second = '["device-a","ifname","eth0"]', '["device-b","ifname","eth1"]'
        source._neighbor_devices = {
            "site-a": {
                "device-a": {
                    "mac": "02" + ":00" * 4 + ":01",
                    "state": 1,
                    "last_seen": self.now.timestamp() - 1,
                    "next_heartbeat_at": self.now.timestamp() + 10,
                    "uplink": {"type": "wireless"},
                    "port_table": [
                        {
                            "ifname": "eth0",
                            "lldp_table": [
                                {
                                    "lldp_chassis_id": "02" + ":00" * 4 + ":02",
                                    "lldp_port_id": "eth1",
                                }
                            ],
                        }
                    ],
                },
                "device-b": {"mac": "02" + ":00" * 4 + ":02"},
            }
        }
        source._neighbor_interfaces = {
            ("site-a", "device-a", first): (
                source.interface(
                    id=self.interface.pk,
                    label="eth0",
                    device__id=self.device.pk,
                    type="1000base-t",
                ),
                {"port_idx": None, "ifname": "eth0"},
            ),
            ("site-a", "device-b", second): (
                source.interface(
                    id=self.peer.pk,
                    label="eth1",
                    device__id=self.peer.device_id,
                    type="1000base-t",
                ),
                {"port_idx": None, "ifname": "eth1"},
            ),
        }
        source._collection_completed_at = self.now
        async_to_sync(source._load_neighbors)()
        desired = source.get("neighbor", str(self.interface.pk))
        self.assertEqual(
            desired.neighbor_observations["peers"][0]["peer_interface_id"],
            str(self.peer.pk),
        )
        source._neighbor_devices["site-a"]["device-a"]["port_table"][0]["lldp_table"][0]["lldp_port_id"] = "Port 1"
        source._held.clear()
        source.remove(desired)
        async_to_sync(source._load_neighbors)()
        self.assertTrue(
            any(row["source_id"] == first and row["reason"] == "unresolved-endpoint" for row in source._held)
        )

    def test_held_reporter_omission_uses_normal_job_retention_flags(self):
        self.sync(self.source([(self.interface, [self.peer])]))
        before = _read_observation(self.interface.pk, self.integration.pk, "site-a")
        devices = set(Device.objects.values_list("pk", flat=True))
        interfaces = set(Interface.objects.values_list("pk", flat=True))
        source = self.source([])
        source.top_level = ("device", "interface", "neighbor")
        target = UnifiNautobotAdapter(job=self.job)
        target.top_level = source.top_level
        target.load()
        flags = UnifiDataSource().diffsync_flags
        self.assertEqual(source.diff_to(target, flags=flags).summary()["delete"], 0)
        source.sync_to(target, flags=flags)

        self.assertEqual(set(Device.objects.values_list("pk", flat=True)), devices)
        self.assertEqual(set(Interface.objects.values_list("pk", flat=True)), interfaces)
        self.assertEqual(_read_observation(self.interface.pk, self.integration.pk, "site-a"), before)
        self.assertEqual(RelationshipAssociation.objects.count(), 1)
        self.assertFalse(Cable.objects.exists())
