"""Exercise transport logging with synthetic credentials and response bodies."""

import json
import logging
import secrets
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from nautobot_ssot_unifi.unifi.client import Client


class TransportLoggingTests(IsolatedAsyncioTestCase):
    """Verify payload suppression without disabling other diagnostics."""

    async def test_transport_debug_does_not_record_credentials_or_response_bodies(self):
        """Drive aiounifi's real request logger with a mocked HTTP response."""
        credential = secrets.token_hex(16)
        body = json.dumps({"data": [{"passphrase": credential}]}).encode()

        class Response:  # pylint: disable=too-few-public-methods
            """Synthetic response whose representation includes a cookie."""

            status = 200
            content_type = "application/json"

            async def read(self):
                """Return the synthetic payload."""
                return body

            def __repr__(self):
                """Expose a synthetic session value in the response representation."""
                return f"<Response Set-Cookie: session={credential}>"

        class Exchange:
            """Supply aiohttp's asynchronous context-manager protocol."""

            async def __aenter__(self):
                """Open the synthetic response."""
                return Response()

            async def __aexit__(self, *exc):
                """Close the response without suppressing failures."""
                return False

        client = Client(host="controller.example", username="reader", password=credential)
        transport = logging.getLogger("aiounifi.interfaces.connectivity")
        previous_level = transport.level
        transport.setLevel(logging.DEBUG)
        try:
            with (
                self.assertLogs("aiounifi", level=logging.DEBUG) as captured,
                patch.object(client.config.session, "request", return_value=Exchange()),
            ):
                # Exercise the SDK's payload logger before the response is parsed.
                _response, received = await client.api.connectivity._request(  # pylint: disable=protected-access
                    "post", "https://controller.example/api/login", {"password": credential}
                )
                transport.warning("Connection requires attention")
            self.assertEqual(received, body)
            self.assertEqual(
                captured.output,
                ["WARNING:aiounifi.interfaces.connectivity:Connection requires attention"],
            )
        finally:
            transport.setLevel(previous_level)
            await client.logout()

    async def test_other_loggers_and_transport_diagnostics_remain_available(self):
        """Preserve unrelated debug records and higher-level transport records."""
        transport = logging.getLogger("aiounifi.interfaces.connectivity")
        with self.assertLogs("aiounifi", level=logging.DEBUG) as captured:
            logging.getLogger("aiounifi.controller").debug("Controller discovery")
            transport.info("Connection established")
            transport.warning("Connection warning")
            transport.error("Connection failure")
        self.assertEqual(len(captured.records), 4)
        self.assertEqual(
            [record.levelno for record in captured.records],
            [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR],
        )
