"""Check source adapter constructor argument forwarding."""

from types import SimpleNamespace
from unittest import TestCase

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter


class AdapterConstructorTests(TestCase):
    """Keep the existing DiffSync name and source debug options."""

    def make_adapter(self, *args, **kwargs):
        """Create a source adapter without a database or controller."""
        return UnifiAdapter(
            *args,
            job=SimpleNamespace(),
            controller_name="Controller",
            default_location_type="Site",
            default_location_name="Main",
            **kwargs,
        )

    def test_keyword_name_and_debug_enabled(self):
        adapter = self.make_adapter(name="synthetic-source", debug=True)

        self.assertEqual(adapter.name, "synthetic-source")
        self.assertTrue(adapter.debug)

    def test_keyword_name_and_debug_disabled(self):
        adapter = self.make_adapter(name="synthetic-source", debug=False)

        self.assertEqual(adapter.name, "synthetic-source")
        self.assertFalse(adapter.debug)

    def test_positional_name(self):
        adapter = self.make_adapter("synthetic-source")

        self.assertEqual(adapter.name, "synthetic-source")
        self.assertFalse(adapter.debug)

    def test_default_debug_disabled(self):
        adapter = self.make_adapter()

        self.assertFalse(adapter.debug)
