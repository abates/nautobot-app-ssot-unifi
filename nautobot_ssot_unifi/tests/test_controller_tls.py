"""Verify certificate identity and TLS settings at the request boundary."""

import secrets
import ssl
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from nautobot_ssot_unifi.jobs import UnifiDataSource
from nautobot_ssot_unifi.ssot.adapters import UnifiAdapter
from nautobot_ssot_unifi.unifi.client import Client


class ControllerHostnameTests(TestCase):
    """Verify that source collection preserves the controller's URL hostname."""

    def test_controller_hostname_port_and_tls_settings_reach_the_adapter(self):
        """Keep DNS names available for TLS identity checking and address resolution."""
        for url, port, verify in (
            ("https://controller.example", 443, True),
            ("https://controller.example:8443", 8443, False),
            ("https://192.0.2.1:8443", 8443, True),
        ):
            with self.subTest(url=url):
                integration = SimpleNamespace(
                    remote_url=url,
                    secrets_group=SimpleNamespace(get_secret_value=Mock(return_value=secrets.token_hex(16))),
                    verify_ssl=verify,
                    timeout=19,
                )
                job = UnifiDataSource()
                job.controller = SimpleNamespace(name="Controller", external_integration=integration)
                job.default_location = SimpleNamespace(name="Site")
                job.default_location_type = SimpleNamespace(name="Site")
                with (
                    patch("nautobot_ssot_unifi.jobs.fqdn_to_ip", return_value="192.0.2.1", create=True),
                    patch.object(UnifiAdapter, "load") as load,
                ):
                    job.load_source_adapter()
                expected_host = "192.0.2.1" if "192.0.2.1" in url else "controller.example"
                self.assertEqual(load.call_args.kwargs["host"], expected_host)
                self.assertEqual(load.call_args.kwargs["port"], port)
                self.assertIs(load.call_args.kwargs["verify_cert"], verify)
                self.assertEqual(load.call_args.kwargs["timeout"], 19)


class ControllerRequestTLSTests(IsolatedAsyncioTestCase):
    """Verify the TLS value passed by aiounifi to aiohttp."""

    async def request_tls_setting(self, client):
        """Capture the real SDK request's SSL argument without opening a socket."""

        class Response:  # pylint: disable=too-few-public-methods
            """Minimal successful HTTP response."""

            status = 200
            content_type = "application/json"

            async def read(self):
                """Return an empty synthetic response body."""
                return b"{}"

        class Exchange:
            """Implement aiohttp's asynchronous request context."""

            async def __aenter__(self):
                """Open the synthetic response."""
                return Response()

            async def __aexit__(self, *exc):
                """Close the response without suppressing exceptions."""
                return False

        with patch.object(client.config.session, "request", return_value=Exchange()) as request:
            # Exercise the SDK layer that supplies per-request TLS settings.
            await client.api.connectivity._request(  # pylint: disable=protected-access
                "get", "https://controller.example/api/self/sites"
            )
        return request.call_args.kwargs["ssl"]

    async def test_default_verification_reaches_each_http_request(self):
        """Require certificate and hostname validation when verification is enabled."""
        client = Client(host="controller.example", username="reader", password=secrets.token_hex(16))
        try:
            context = await self.request_tls_setting(client)
            self.assertIsInstance(context, ssl.SSLContext)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
        finally:
            await client.logout()

    async def test_explicit_disabled_verification_reaches_each_http_request(self):
        """Honor the integration's existing disabled-verification option."""
        client = Client(host="controller.example", username="reader", password=secrets.token_hex(16), verify_cert=False)
        try:
            self.assertIs(await self.request_tls_setting(client), False)
        finally:
            await client.logout()
