"""Verify retention of destination inventory omitted from a source collection."""

from unittest import TestCase

from diffsync import Adapter, DiffSyncModel
from diffsync.enum import DiffSyncFlags

from nautobot_ssot_unifi.jobs import UnifiDataSource


class InventoryItem(DiffSyncModel):
    """Synthetic inventory item used to exercise DiffSync operations."""

    _modelname = "item"
    _identifiers = ("name",)
    _attributes = ("description",)

    name: str
    description: str = ""


class InventoryAdapter(Adapter):
    """In-memory inventory with no controller or database access."""

    item = InventoryItem
    top_level = ["item"]


class InventoryRetentionTests(TestCase):
    """Keep missing destination objects while allowing creates and updates."""

    def test_missing_source_objects_are_not_deleted(self):
        job = UnifiDataSource()
        self.assertTrue(job.diffsync_flags & DiffSyncFlags.SKIP_UNMATCHED_DST)
        self.assertFalse(job.diffsync_flags & DiffSyncFlags.SKIP_UNMATCHED_SRC)
        self.assertTrue(job.diffsync_flags & DiffSyncFlags.CONTINUE_ON_FAILURE)
        self.assertTrue(job.diffsync_flags & DiffSyncFlags.LOG_UNCHANGED_RECORDS)

    def test_sync_retains_missing_items_and_applies_creates_and_updates(self):
        source = InventoryAdapter()
        target = InventoryAdapter()
        source.add(InventoryItem(name="new-item", description="New inventory"))
        source.add(InventoryItem(name="shared-item", description="Current inventory"))
        target.add(InventoryItem(name="shared-item", description="Previous inventory"))
        target.add(InventoryItem(name="missing-item", description="Last known inventory"))
        flags = UnifiDataSource().diffsync_flags

        source.sync_to(target, flags=flags)

        self.assertIn("missing-item", [item.name for item in target.get_all("item")])
        self.assertEqual(target.get("item", "missing-item").description, "Last known inventory")
        self.assertEqual(target.get("item", "new-item").description, "New inventory")
        self.assertEqual(target.get("item", "shared-item").description, "Current inventory")
        self.assertEqual(len(target.get_all("item")), 3)
        self.assertFalse(source.diff_to(target, flags=flags).has_diffs())

    def test_empty_source_retains_all_destination_items(self):
        source = InventoryAdapter()
        target = InventoryAdapter()
        target.add(InventoryItem(name="missing-item", description="Last known inventory"))

        source.sync_to(target, flags=UnifiDataSource().diffsync_flags)

        self.assertIn("missing-item", [item.name for item in target.get_all("item")])
        self.assertEqual(target.get("item", "missing-item").description, "Last known inventory")
