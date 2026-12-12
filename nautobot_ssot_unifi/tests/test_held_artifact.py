"""Protected held output includes only approved identities and stable codes."""

import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nautobot.ipam.models import Namespace
from nautobot_ssot.jobs.base import DataSource

from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot._held import _held_report


class HeldArtifactTests(TestCase):
    """Verify held artifact behavior."""

    def test_network_graph_holds_use_closed_inventory_codes_and_discard_extra_data(self):
        source = SimpleNamespace(
            _held=[
                {
                    "kind": "network_prefix",
                    "source_id": "network-a",
                    "reason": "invalid-network",
                    "raw": "synthetic-secret",
                },
                {"kind": "ip_address_range", "source_id": "network-a:dhcp4", "reason": "invalid-dhcp-range"},
            ]
        )
        try:
            report = _held_report(source)
        except ValueError:
            self.fail("Native network graph hold codes were rejected")
        self.assertEqual(
            report,
            {
                "schema_version": 1,
                "held": [
                    {"kind": "network_prefix", "source_id": "network-a", "reason": "invalid-network"},
                    {"kind": "ip_address_range", "source_id": "network-a:dhcp4", "reason": "invalid-dhcp-range"},
                ],
            },
        )

    def test_client_ip_holds_discard_observation_and_configuration_details(self):
        source = SimpleNamespace(
            _held=[
                {
                    "kind": "client-ip",
                    "source_id": "00000000-0000-4000-8000-000000000004",
                    "reason": "invalid-network",
                    "site_id": "synthetic-site",
                    "client_mac": "discard",
                    "raw": {"password": "synthetic-secret"},
                }
            ]
        )
        report = _held_report(source)
        self.assertEqual(
            report,
            {
                "schema_version": 1,
                "held": [
                    {
                        "kind": "client-ip",
                        "source_id": "00000000-0000-4000-8000-000000000004",
                        "reason": "invalid-network",
                    }
                ],
            },
        )
        self.assertNotIn("synthetic-secret", json.dumps(report))

    def test_job_publishes_closed_held_projection_without_source_configuration(self):
        job = UnifiDataSource()
        job.create_file = Mock()
        job.source_adapter = SimpleNamespace(
            _held=[
                {
                    "kind": "device",
                    "site_id": "site-a",
                    "source_id": "device-a",
                    "reason": "identity-conflict",
                    "password": "synthetic-secret-never-output",
                },
                {
                    "kind": "neighbor",
                    "site_id": "site-a",
                    "source_id": '["device-a","port_idx",1]',
                    "reason": "incomplete-neighbor-evidence",
                },
            ]
        )
        job.sync_firmware = True
        job.sync_neighbors = True
        controller = SimpleNamespace(location=SimpleNamespace(location_type=object()))
        with patch.object(DataSource, "run"):
            job.run(
                True,
                False,
                controller,
                None,
                None,
                namespace=Namespace(name="Global"),
            )
        self.assertTrue(job.create_file.called, "The native Job must publish its held artifact.")
        name, content = job.create_file.call_args.args
        self.assertEqual(name, "unifi-held.json")
        self.assertEqual(
            json.loads(content),
            {
                "schema_version": 1,
                "held": [
                    {"kind": "firmware", "source_id": "device-a", "reason": "identity-conflict"},
                    {"kind": "neighbor", "source_id": "device-a", "reason": "identity-conflict"},
                    {
                        "kind": "neighbor",
                        "source_id": '["device-a","port_idx",1]',
                        "reason": "incomplete-neighbor-evidence",
                    },
                ],
            },
        )
        self.assertNotIn("synthetic-secret", content)
        self.assertNotIn("site-a", content)

    def test_invalid_reason_and_secret_shaped_identity_fail_closed(self):

        for source_id, reason in (
            ("password=synthetic-secret", "missing-platform"),
            ("device-a", "arbitrary-source-error"),
            ("a" * 64, "missing-platform"),
        ):
            source = SimpleNamespace(_held=[{"kind": "firmware", "source_id": source_id, "reason": reason}])
            with self.subTest(source_id=source_id), self.assertRaises(ValueError) as error:
                _held_report(source)
            self.assertNotIn("synthetic-secret", str(error.exception))

    def test_disabled_extensions_do_not_project_binding_holds_as_authoritative_data(self):

        source = SimpleNamespace(_held=[{"kind": "device", "source_id": "device-a", "reason": "missing-binding"}])
        self.assertEqual(_held_report(source), {"schema_version": 1, "held": []})
