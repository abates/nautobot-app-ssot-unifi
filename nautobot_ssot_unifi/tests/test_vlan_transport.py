"""VLAN collection uses GET and suppresses SDK payload logs before projection."""

import json
import logging
import secrets
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from nautobot_ssot_unifi.unifi.client import Client


class VlanTransportTests(IsolatedAsyncioTestCase):
    """Exercise the actual SDK request path without contacting a controller."""

    async def test_vlan_gets_suppress_payload_logs_and_project_only_inventory(self):
        marker = secrets.token_hex(16)
        facts = {
            "_id": "network-a",
            "name": "A",
            "vlan": 10,
            "purpose": "corporate",
            "attr_no_delete": True,
            "ip_subnet": "192.0.2.1/24",
            "dhcpd_enabled": True,
            "dhcpd_start": "192.0.2.10",
            "dhcpd_stop": "192.0.2.100",
        }
        body = json.dumps({"data": [{**facts, "passphrase": marker}]}).encode()

        class Response:  # pylint: disable=too-few-public-methods
            """Return synthetic configuration at the HTTP boundary."""

            status = 200
            content_type = "application/json"

            async def read(self):
                """Return bytes for the SDK parser."""
                return body

        class Exchange:
            """Provide the session response context manager."""

            async def __aenter__(self):
                """Open the synthetic response."""
                return Response()

            async def __aexit__(self, *exc):
                """Close the response."""
                return False

        client = Client(host="controller.example", username="synthetic", password=marker)
        client.logged_in = True
        transport = logging.getLogger("aiounifi.interfaces.connectivity")
        previous = transport.level
        transport.setLevel(logging.DEBUG)
        try:
            with self.assertLogs("aiounifi", level=logging.DEBUG) as captured, patch.object(
                client.session, "request", return_value=Exchange()
            ) as request:
                networks, profiles = await client._get_vlan_configuration()  # pylint: disable=protected-access
                transport.warning("Synthetic request completed")
            self.assertEqual(request.call_count, 2)
            self.assertTrue(all(call.args[0].lower() == "get" for call in request.call_args_list))
            urls = [call.args[1] for call in request.call_args_list]
            self.assertTrue(urls[0].endswith("/rest/networkconf"))
            self.assertTrue(urls[1].endswith("/rest/portconf"))
            self.assertEqual(networks, [facts])
            self.assertEqual(profiles, [{"_id": "network-a"}])
            self.assertNotIn(marker, repr((networks, profiles, captured.output)))
        finally:
            transport.setLevel(previous)
            await client.logout()

    async def test_malformed_configuration_does_not_become_an_empty_report(self):
        client = Client(host="controller.example", username="synthetic", password=secrets.token_hex(16))
        client.logged_in = True
        try:
            for data in (None, {}, [None]):
                with self.subTest(data=data), patch.object(
                    client.api, "request", AsyncMock(return_value={"data": data})
                ):
                    with self.assertRaisesRegex(ValueError, "VLAN configuration"):
                        await client._get_vlan_configuration()  # pylint: disable=protected-access
        finally:
            await client.logout()
