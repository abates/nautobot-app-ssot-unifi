"""Check location types for all source site orders."""

import logging
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from aiounifi.models.site import Site

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter


class SiteLocationTypeTests(TestCase):
    """Load synthetic sites through the source adapter."""

    def setUp(self):
        self.adapter = UnifiAdapter(
            job=SimpleNamespace(
                controller=SimpleNamespace(name="Controller"),
                logger=logging.getLogger(__name__),
                _unifi_bindings=SimpleNamespace(site_ids=set),
            ),
            controller_name="Controller",
            default_location_type="Site",
            default_location_name="Main",
        )

    def load_sites(self, site_names):
        """Load site names through a mocked client without an HTTP session."""
        client = SimpleNamespace(
            get_sites=AsyncMock(return_value=[Site({"_id": "site-" + name, "name": name}) for name in site_names]),
            get_devices=AsyncMock(return_value=[]),
            logout=AsyncMock(),
        )
        with (
            patch("nautobot_ssot_unifi.ssot.adapters.Client", return_value=client),
            patch.object(UnifiAdapter, "_prepare_bindings", AsyncMock()),
        ):
            self.adapter.load(
                host="controller.example",
                port=443,
                username="reader",
                password=uuid4().hex,
                verify_cert=True,
                timeout=1,
            )
        self.assertEqual(client.get_devices.await_count, len(site_names))

    def test_non_default_site_without_default(self):
        self.load_sites(["branch-a", "branch-b"])

        self.assertEqual(
            {(site.name, site.location_type__name) for site in self.adapter.get_all("site")},
            {("branch-a", "Site"), ("branch-b", "Site")},
        )

    def test_non_default_site_before_default(self):
        self.load_sites(["branch-a", "default", "branch-b"])

        self.assertEqual(
            {(site.name, site.location_type__name) for site in self.adapter.get_all("site")},
            {("branch-a", "Site"), ("Main", "Site"), ("branch-b", "Site")},
        )

    def test_default_site_before_other_sites(self):
        self.load_sites(["default", "branch-a"])

        self.assertEqual(
            {(site.name, site.location_type__name) for site in self.adapter.get_all("site")},
            {("Main", "Site"), ("branch-a", "Site")},
        )
