"""Client observation collection is opt in and requires VLAN synchronization."""

import logging
from types import SimpleNamespace
from unittest import TestCase

from django.core.exceptions import ValidationError
from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter, UnifiNautobotAdapter


class ClientJobScopeTests(TestCase):
    """Verify the maintained Job input and model scope contracts."""

    def test_client_collection_defaults_to_disabled(self):
        self.assertFalse(UnifiDataSource.sync_clients.as_field().initial)
        job = SimpleNamespace(logger=logging.getLogger(__name__))
        source = UnifiAdapter(
            job=job, controller_name="Synthetic", default_location_type="Site", default_location_name="Site"
        )
        target = UnifiNautobotAdapter(job=job)
        for adapter in (source, target):
            self.assertFalse(adapter.sync_clients)
            self.assertNotIn("client_observation", adapter.top_level)
            self.assertNotIn("vm_client_observation", adapter.top_level)
            self.assertNotIn("unresolved_clients", adapter.top_level)

    def test_clients_require_vlan_sync(self):
        with self.assertRaises(ValidationError) as raised:
            UnifiDataSource().run(
                dryrun=True,
                debug=False,
                controller=None,
                default_location=None,
                location_type=None,
                sync_clients=True,
                sync_vlans=False,
            )
        self.assertEqual(
            raised.exception.message_dict,
            {"sync_clients": ["Requires sync_vlans for the network facts clients report."]},
        )

    def test_client_flag_requires_a_boolean(self):
        for value in (1, "true", None, []):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as raised:
                    UnifiDataSource().run(
                        dryrun=True,
                        debug=False,
                        controller=None,
                        default_location=None,
                        location_type=None,
                        sync_clients=value,
                        sync_vlans=False,
                    )
                self.assertEqual(raised.exception.message_dict, {"sync_clients": ["Must be a boolean."]})
