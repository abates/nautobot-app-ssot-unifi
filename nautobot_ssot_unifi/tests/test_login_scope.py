"""Authentication must not collect client activity."""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from nautobot_ssot_unifi.unifi.client import Client


class LoginScopeTests(IsolatedAsyncioTestCase):
    """Exercise login through the public site collection method."""

    def setUp(self):
        self.sites = [SimpleNamespace(name="default")]
        self.client = SimpleNamespace(
            logged_in=False,
            api=SimpleNamespace(
                login=AsyncMock(),
                sites=SimpleNamespace(update=AsyncMock(), values=Mock(return_value=self.sites)),
                clients=SimpleNamespace(update=AsyncMock()),
            ),
        )

    async def test_site_discovery_does_not_collect_client_activity(self):
        self.assertIs(await Client.get_sites(self.client), self.sites)
        self.client.api.login.assert_awaited_once_with()
        self.client.api.sites.update.assert_awaited_once_with()
        self.client.api.clients.update.assert_not_awaited()
        self.assertTrue(self.client.logged_in)

    async def test_site_discovery_does_not_require_client_read_access(self):
        self.client.api.clients.update.side_effect = PermissionError("Client collection is not permitted.")
        self.assertIs(await Client.get_sites(self.client), self.sites)
        self.client.api.clients.update.assert_not_awaited()

    async def test_repeated_reads_reuse_authentication(self):
        await Client.get_sites(self.client)
        await Client.get_sites(self.client)
        self.client.api.login.assert_awaited_once_with()
        self.assertEqual(self.client.api.sites.update.await_count, 2)
        self.client.api.clients.update.assert_not_awaited()

    async def test_failed_authentication_stops_collection(self):
        self.client.api.login.side_effect = PermissionError("Authentication failed.")
        with self.assertRaises(PermissionError):
            await Client.get_sites(self.client)
        self.assertFalse(self.client.logged_in)
        self.client.api.sites.update.assert_not_awaited()
        self.client.api.clients.update.assert_not_awaited()
