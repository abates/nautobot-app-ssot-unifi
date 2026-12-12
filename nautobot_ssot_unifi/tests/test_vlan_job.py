"""VLAN opt-ins validate before collection and preserve the disabled path."""

# Repeated synthetic fixture parameters keep each regression independent.
# pylint: disable=duplicate-code

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from django.core.exceptions import ValidationError
from nautobot.ipam.models import Namespace
from nautobot_ssot.jobs.base import DataSource
from nautobot_ssot_unifi.jobs import UnifiDataSource


class VlanJobTests(TestCase):
    """Keep the approved VLAN option disabled unless explicitly selected."""

    def test_disabled_option_does_not_validate_unused_group_input(self):
        job = UnifiDataSource()
        location = SimpleNamespace(location_type=SimpleNamespace(name="Site"))
        with patch.object(DataSource, "run", return_value=None):
            job.run(
                dryrun=True,
                debug=False,
                controller=SimpleNamespace(location=location),
                default_location=None,
                location_type=None,
                namespace=Namespace(name="Global"),
                vlan_groups="unused",
            )
        self.assertIs(job.sync_vlans, False)
        self.assertEqual(job._unifi_vlan_groups, {})  # pylint: disable=protected-access

    def test_non_boolean_option_fails_before_collection(self):
        for value in (None, 0, 1, "false", "true", []):
            with self.subTest(value=value), self.assertRaises(ValidationError) as error:
                UnifiDataSource().run(
                    dryrun=True,
                    debug=False,
                    controller=None,
                    default_location=None,
                    location_type=None,
                    sync_vlans=value,
                )
            self.assertEqual(error.exception.message_dict, {"sync_vlans": ["Must be a boolean."]})
