"""Check the approved optional firmware contract without a controller."""

# Tests intentionally inspect the connector's existing private model contract.
# pylint: disable=protected-access

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter


class FirmwareContractTests(TestCase):
    """Enable firmware only when the existing Job option is true."""

    def source(self, enabled=False):
        """Build the source graph with a synthetic Job."""
        return UnifiAdapter(
            job=SimpleNamespace(sync_firmware=enabled),
            controller_name="Synthetic controller",
            default_location_type="Site",
            default_location_name="Synthetic site",
        )

    def test_firmware_option_is_disabled_by_default(self):
        variables = UnifiDataSource._get_vars()
        self.assertIn("sync_firmware", variables)
        self.assertIs(variables["sync_firmware"].as_field().initial, False)

    def test_opt_in_adds_version_fields_and_dependency_order(self):
        source = self.source(True)
        self.assertEqual(source.top_level[0], "software_version")
        self.assertIn("software_version__version", source.device._attributes)
        self.assertIn("unifi_ownership", source.device._attributes)

    def test_default_graph_excludes_firmware(self):
        source = self.source()
        self.assertNotIn("software_version", source.top_level)
        self.assertNotIn("software_version__version", source.device._attributes)

    def test_non_boolean_firmware_option_is_rejected(self):
        location_type = SimpleNamespace(name="Site")
        location = SimpleNamespace(name="Synthetic site", location_type=location_type)
        controller = SimpleNamespace(name="Synthetic controller", location=location)
        job = UnifiDataSource()
        with patch("nautobot_ssot_unifi.jobs.DataSource.run"):
            with self.assertRaisesRegex(ValueError, "boolean"):
                job.run(
                    dryrun=True,
                    debug=False,
                    controller=controller,
                    default_location=location,
                    location_type=location_type,
                    namespace=SimpleNamespace(name="Global"),
                    sync_firmware="true",
                )
