"""Client address collection stays explicit and uses the existing GET projection."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
import secrets

from nautobot_ssot_unifi.unifi.client import Client


class ClientIPTransportTests(IsolatedAsyncioTestCase):
    """Collect the IP field only for the explicit assignment option."""

    async def test_ip_projection_is_optional_and_drops_unrelated_configuration(self):
        marker = secrets.token_hex(16)
        client = Client(host="controller.example", username="reader", password=marker)
        client.logged_in = True
        row = {
            "_id": "client-a",
            "mac": "02:00:00:00:10:01",
            "network_id": "network-a",
            "ip": "192.0.2.10",
            "hostname": "discard",
            "passphrase": marker,
        }
        request = AsyncMock(return_value={"data": [row]})
        try:
            with patch.object(client.api, "request", request):
                without_ip = await client._get_client_configuration()  # pylint: disable=protected-access
                with_ip = await client._get_client_configuration(include_ip=True)  # pylint: disable=protected-access
            self.assertNotIn("ip", without_ip[0])
            self.assertEqual(with_ip, [{**without_ip[0], "ip": "192.0.2.10"}])
            self.assertNotIn("hostname", with_ip[0])
            self.assertNotIn(marker, repr((without_ip, with_ip)))
            self.assertEqual(request.call_count, 2)
            for call in request.call_args_list:
                self.assertEqual(
                    (call.args[0].method, call.args[0].path, call.args[0].data), ("get", "/stat/sta", None)
                )
        finally:
            await client.logout()
