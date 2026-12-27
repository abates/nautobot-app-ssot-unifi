"""The unifi client definition for SSoT."""

from collections.abc import Iterable
import logging
from typing import TYPE_CHECKING, Self, cast
from urllib.parse import urlparse

import aiohttp
from aiounifi.controller import Controller as UnifiController
from aiounifi.models.configuration import Configuration as UnifiConfiguration
from asgiref.sync import sync_to_async
from nautobot.dcim.models import Controller
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import ExternalIntegration, SecretsGroup

if TYPE_CHECKING:
    from aiounifi.models.device import Device
    from aiounifi.models.site import Site


def _drop_transport_debug(record):
    """Suppress raw login, session-cookie, and response payload debug records."""
    return record.levelno > logging.DEBUG


logging.getLogger("aiounifi.interfaces.connectivity").addFilter(_drop_transport_debug)


def require_login(method):
    """Decorator that ensures a session is logged in.

    This decorator will make sure that the session is logged in prior
    to continuing the method call.

    Args:
        method (callable): The method that requires a valid authenticated
            session.
    """

    async def wrapper(self, *args, **kwargs):
        if not self.logged_in:
            await self.api.login()
            await self.api.clients.update()
            self.logged_in = True
        return await method(self, *args, **kwargs)

    return wrapper


class Client:
    """Unifi API client."""

    @classmethod
    async def from_controller(cls, controller: Controller, site_id="default") -> Self:
        """Initialize a unifi client based on the external integration of a Nautobot controller."""
        controller = (
            await Controller.objects.prefetch_related("external_integration")
            .prefetch_related("external_integration__secrets_group")
            .aget(id=controller.id)
        )

        external_integration: ExternalIntegration = cast(ExternalIntegration, controller.external_integration)
        url = urlparse(external_integration.remote_url)
        if url.hostname is None:
            raise ValueError("External integration URL does not include a hostname")

        secrets_group: SecretsGroup = cast(SecretsGroup, external_integration.secrets_group)
        username = await sync_to_async(secrets_group.get_secret_value)(
            access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP, secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME
        )
        password = await sync_to_async(secrets_group.get_secret_value)(
            access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP, secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD
        )
        url_port = url.port
        if url_port is None:
            if url.scheme == "http":
                url_port = 80
            elif url.scheme == "https":
                url_port = 443
            else:
                raise ValueError(f"Unknown scheme for controller external integration URL: {url.scheme}")

        return cls(
            host=url.hostname,
            port=url_port,
            username=username,
            password=password,
            verify_cert=external_integration.verify_ssl,
            timeout=external_integration.timeout,
            site_id=site_id,
        )

    def __init__(self, host: str, username: str, password, port=443, verify_cert=True, timeout=30, site_id="default"):  # pylint:disable=too-many-arguments,too-many-positional-arguments
        """Create a new Unfi API client.

        Args:
            host (str): The Unifi cloud controller to connect to.
            username (str): Username for logged in sessions.
            password (str): Password for logged in sessions.
            port (int, optional): The port to connect to the cloud key. Defaults to 443.
            verify_cert (bool, optional): Whether or not to perform TLS verification on the
                certificate. Defaults to True.
            timeout (int, optional): The timeout (in seconds) for requests. Defaults to 30.
            site_id (str, optional): The UniFi site name. Defaults to "default".
        """
        self.session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(verify_ssl=verify_cert),
            cookie_jar=aiohttp.CookieJar(unsafe=True),
            timeout=aiohttp.ClientTimeout(total=timeout),
        )
        self.config = UnifiConfiguration(
            self.session,
            host=host,
            username=username,
            password=password,
            port=port,
            site=site_id,
        )
        self.api = UnifiController(self.config)
        self.logged_in = False

    async def logout(self):
        """Terminate the session."""
        await self.session.close()

    @property
    def current_site(self):
        """Get the site name from the current config.

        The site is set for all operations on the Unifi controller. Calls
        to any method will use the currently configured site. This property
        will return whatever the currently selected site is.

        Returns:
            str: The name of the site from the current configuration.
        """
        return self.config.site

    @current_site.setter
    def current_site(self, site: str):
        self.config.site = site

    @require_login
    async def get_sites(self) -> Iterable["Site"]:
        """Get an iterable of devices for the current site."""
        await self.api.sites.update()
        return self.api.sites.values()

    @require_login
    async def update_devices(self):
        """Update the local api cache devices.

        Useful if the site has changed.
        """
        await self.api.devices.update()

    @require_login
    async def get_devices(self) -> Iterable["Device"]:
        """Get an iterable of devices for the current site."""
        return self.api.devices.values()
