"""Check source session cleanup without a live controller."""

# Repeated synthetic fixture parameters keep each regression independent.
# pylint: disable=duplicate-code

import asyncio
import logging
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from aiounifi.models.site import Site

from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter
from nautobot_ssot_unifi.unifi.client import Client


class SessionCleanupTests(TestCase):
    """Close the real HTTP session after successful and failed source reads."""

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

    def tearDown(self):
        if hasattr(self.adapter, "client") and not self.adapter.client.session.closed:
            asyncio.run(self.adapter.client.logout())

    def load(self):
        """Run the synchronous source loader with synthetic connection data."""
        with patch.object(self.adapter, "_prepare_bindings", AsyncMock()):
            self.adapter.load(
                host="controller.example",
                port=443,
                username="reader",
                password=uuid4().hex,
                verify_cert=True,
                timeout=1,
            )

    def test_session_closes_after_success(self):
        with patch.object(
            Client, "get_sites", AsyncMock(return_value=[Site({"_id": "synthetic-site", "name": "default"})])
        ), patch.object(Client, "get_devices", AsyncMock(return_value=[])):
            self.load()

        self.assertEqual(self.adapter.get("site", "Main").location_type__name, "Site")
        self.assertTrue(self.adapter.client.session.closed)

    def test_session_closes_without_sites(self):
        with patch.object(Client, "get_sites", AsyncMock(return_value=[])):
            self.load()

        self.assertTrue(self.adapter.client.session.closed)

    def test_session_closes_when_site_read_fails(self):
        error = RuntimeError("site read failed")
        with patch.object(Client, "get_sites", AsyncMock(side_effect=error)):
            with self.assertRaises(RuntimeError) as raised:
                self.load()

        self.assertIs(raised.exception, error)
        self.assertTrue(self.adapter.client.session.closed)

    def test_session_closes_when_device_read_fails(self):
        error = RuntimeError("device read failed")
        with patch.object(
            Client, "get_sites", AsyncMock(return_value=[Site({"_id": "synthetic-site", "name": "default"})])
        ), patch.object(Client, "get_devices", AsyncMock(side_effect=error)):
            with self.assertRaises(RuntimeError) as raised:
                self.load()

        self.assertIs(raised.exception, error)
        self.assertTrue(self.adapter.client.session.closed)

    def test_session_closes_when_initial_log_fails(self):
        error = RuntimeError("log failed")
        with patch.object(self.adapter, "_info", AsyncMock(side_effect=error)):
            with self.assertRaises(RuntimeError) as raised:
                self.load()

        self.assertIs(raised.exception, error)
        self.assertTrue(self.adapter.client.session.closed)
