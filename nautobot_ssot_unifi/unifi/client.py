"""The unifi client definition for SSoT."""

from typing import Iterable, TYPE_CHECKING
import logging

import aiohttp

from aiounifi.controller import Controller as UnifiController
from aiounifi.models.configuration import Configuration as UnifiConfiguration
from aiounifi.models.api import ApiRequest
from aiounifi.models.device import Device, DeviceListRequest

if TYPE_CHECKING:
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
            self.logged_in = True
        return await method(self, *args, **kwargs)

    return wrapper


class Client:
    """Unifi API client."""

    def __init__(
        self, host: str, username: str, password, port=443, verify_cert=True, timeout=30
    ):  # pylint:disable=too-many-arguments,too-many-positional-arguments
        """Create a new Unfi API client.

        Args:
            host (str): The Unifi cloud controller to connect to.
            username (str): Username for logged in sessions.
            password (str): Password for logged in sessions.
            port (int, optional): The port to connect to the cloud key. Defaults to 443.
            verify_cert (bool, optional): Whether or not to perform TLS verification on the
                certificate. Defaults to True.
            timeout (int, optional): The timeout (in seconds) for requests. Defaults to 30.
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
            site="default",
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
    async def get_devices(self) -> Iterable["Device"]:
        """Get an iterable of devices for the current site."""
        # The event cache retains devices that are absent from later responses.
        response = await self.api.request(DeviceListRequest.create())
        return [Device(raw) for raw in response["data"]]

    @require_login
    async def _get_wireless_configuration(self):
        """GET only `/rest/wlanconf`; keep listed SSID facts and drop passphrases on receipt.

        The response also carries pre-shared keys and RADIUS secrets. Nothing but the
        projection below leaves this method, so no secret reaches a cache, log or diff.
        """
        fields = {
            "_id",
            "name",
            "enabled",
            "hide_ssid",
            "security",
            "wpa_mode",
            "wpa3_support",
            "wpa3_transition",
            "wpa3_enhanced_192",
            "networkconf_id",
            "ap_group_mode",
        }
        response = await self.api.request(ApiRequest(method="get", path="/rest/wlanconf"))
        rows = response.get("data")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Invalid UniFi wireless channel.")
        return [{key: row[key] for key in fields if key in row} for row in rows]

    @require_login
    async def _get_vlan_configuration(self):
        """GET only; discard unrelated/credential-bearing configuration fields."""
        projections = []
        for path, fields in (
            ("/rest/networkconf", {"_id", "name", "purpose", "vlan", "vlan_enabled"}),
            (
                "/rest/portconf",
                {
                    "_id",
                    "native_networkconf_id",
                    "tagged_vlan_mgmt",
                    "excluded_networkconf_ids",
                    "forward",
                    "tagged_networkconf_ids",
                },
            ),
        ):
            response = await self.api.request(ApiRequest(method="get", path=path))
            rows = response.get("data")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("Invalid UniFi VLAN configuration channel.")
            projections.append([{key: row[key] for key in fields if key in row} for row in rows])
        return tuple(projections)
