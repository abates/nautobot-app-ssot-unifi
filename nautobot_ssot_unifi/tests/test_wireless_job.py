"""Wireless import requires explicit VLAN synchronization."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from django.core.exceptions import ValidationError

from nautobot_ssot_unifi.jobs import UnifiDataSource


class WirelessJobTests(TestCase):
    """Validate wireless inputs before any source request."""

    def test_wireless_requires_vlan_sync(self):
        with patch("nautobot_ssot_unifi.ssot.adapters.Client", side_effect=AssertionError("No source request")):
            with self.assertRaises(ValidationError) as caught:
                UnifiDataSource().run(
                    dryrun=True,
                    debug=False,
                    controller=SimpleNamespace(),
                    default_location=None,
                    location_type=None,
                    sync_wireless=True,
                )
        self.assertIn("sync_wireless", caught.exception.message_dict)

    def test_wireless_rejects_non_boolean_input(self):
        with self.assertRaises(ValidationError) as caught:
            UnifiDataSource().run(
                dryrun=True,
                debug=False,
                controller=SimpleNamespace(),
                default_location=None,
                location_type=None,
                sync_wireless="yes",
            )
        self.assertIn("sync_wireless", caught.exception.message_dict)
