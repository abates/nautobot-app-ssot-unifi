"""Verify that the adapter routes requests by the UniFi site name."""

import logging
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from aiounifi.models.site import Site

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter


class SiteRoutingTests(TestCase):
    """Verify legacy and Network 11 site responses."""

    def test_selects_each_site_by_name(self):
        """Site ID format does not affect the route for a device request."""
        sites = [
            Site({"name": "default", "_id": "0123456789abcdef01234567"}),
            Site(
                {
                    "name": "j123456",
                    "desc": "Workshop",
                    "_id": "11111111-1111-4111-8111-111111111111",
                    "legacy_id": "123456789abcdef012345678",
                }
            ),
        ]

        selected = []

        async def update_devices():
            selected.append(client.current_site)

        client = SimpleNamespace(
            current_site="default",
            get_sites=AsyncMock(return_value=sites),
            update_devices=update_devices,
            get_devices=AsyncMock(return_value=[]),
        )

        job = SimpleNamespace(controller=SimpleNamespace(name="Controller"), logger=logging.getLogger(__name__))
        adapter = UnifiAdapter(
            job=job,  # type: ignore
            controller=SimpleNamespace(name="Controller"),  # type: ignore
            default_location_type="Site",
            default_location_name="Home",
        )

        with patch("nautobot_ssot_unifi.ssot.adapters.Client.from_controller", return_value=client):
            adapter.load()
        self.assertEqual(selected, ["default", "j123456"])
