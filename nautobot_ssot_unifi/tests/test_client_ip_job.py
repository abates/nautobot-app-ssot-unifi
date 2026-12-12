"""Client IPv4 import validates its explicit opt-in before collection."""

from unittest import TestCase
from unittest.mock import patch

from django.core.exceptions import ValidationError
from nautobot_ssot_unifi.jobs import UnifiDataSource


class ClientIPJobTests(TestCase):
    """Reject unavailable prerequisites before constructing a source client."""

    def test_client_ip_requires_client_observation_and_vlan_sync(self):
        with patch(
            "nautobot_ssot_unifi.ssot.adapters.Client", side_effect=AssertionError("No source connection permitted")
        ):
            with self.assertRaises(ValidationError) as error:
                UnifiDataSource().run(
                    dryrun=True,
                    debug=False,
                    controller=None,
                    default_location=None,
                    location_type=None,
                    sync_client_ips=True,
                    sync_vlans=True,
                )
        self.assertEqual(error.exception.message_dict, {"sync_client_ips": ["Requires sync_clients and sync_vlans."]})

    def test_non_boolean_option_fails_before_collection(self):
        for value in (None, 0, 1, "false", "true", []):
            with self.subTest(value=value), self.assertRaises(ValidationError) as error:
                UnifiDataSource().run(
                    dryrun=True,
                    debug=False,
                    controller=None,
                    default_location=None,
                    location_type=None,
                    sync_client_ips=value,
                )
            self.assertEqual(error.exception.message_dict, {"sync_client_ips": ["Must be a boolean."]})
