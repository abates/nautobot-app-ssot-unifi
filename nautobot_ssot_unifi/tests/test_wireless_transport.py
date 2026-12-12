"""Configured wireless transport exposes only approved facts."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from nautobot_ssot_unifi.unifi.client import Client


class WirelessTransportTests(IsolatedAsyncioTestCase):
    """Exercise wireless GET requests with synthetic response data."""

    async def test_wireless_channel_is_get_only_and_drops_passphrases_on_receipt(self):
        client = Client(host="controller.example", username="reader", password=None)
        client.logged_in = True
        requests = []
        facts = {
            "_id": "wlan-a",
            "name": "Synthetic SSID",
            "enabled": True,
            "hide_ssid": False,
            "security": "wpapsk",
            "wpa_mode": "wpa2",
            "wpa3_support": True,
            "wpa3_transition": True,
            "wpa3_enhanced_192": False,
            "networkconf_id": "net-a",
            "ap_group_mode": "all",
        }

        async def response(request):
            requests.append((request.method, request.path, request.data))
            secrets = {
                "x_passphrase": "synthetic-secret",
                "x_iapp_key": "synthetic-secret",
                "private_preshared_keys": [{"password": "synthetic-secret"}],
                "radius_profile_id": "discard",
            }
            return {"data": [{**facts, **secrets}]}

        try:
            with patch.object(client.api, "request", response):
                rows = await client._get_wireless_configuration()
            self.assertEqual(requests, [("get", "/rest/wlanconf", None)])
            self.assertEqual(rows, [facts])
            self.assertNotIn("synthetic-secret", repr(rows))
        finally:
            await client.logout()
