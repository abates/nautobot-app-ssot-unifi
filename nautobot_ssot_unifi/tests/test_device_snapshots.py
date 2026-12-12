"""Check device snapshots without a live controller."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from aiounifi.models.device import Device, DeviceListRequest

from nautobot_ssot_unifi.unifi.client import Client


class DeviceSnapshotTests(IsolatedAsyncioTestCase):
    """Exercise source reads with the real aiounifi event cache."""

    async def asyncSetUp(self):
        self.client = Client(host="controller.example", username="reader", password=uuid4().hex)
        self.client.logged_in = True

    async def asyncTearDown(self):
        await self.client.logout()

    async def test_site_switch_returns_only_current_devices(self):
        first = {"mac": "synthetic-device-a", "name": "Switch A"}
        second = {"mac": "synthetic-device-b", "name": "Switch B"}
        with patch.object(
            self.client.api, "request", AsyncMock(side_effect=[{"data": [first]}, {"data": [second]}])
        ) as request:
            self.client.current_site = "site-a"
            first_snapshot = list(await self.client.get_devices())
            self.client.current_site = "site-b"
            second_snapshot = list(await self.client.get_devices())

        self.assertEqual([device.name for device in first_snapshot], ["Switch A"])
        self.assertEqual([device.name for device in second_snapshot], ["Switch B"])
        self.assertIsInstance(second_snapshot[0], Device)
        self.assertEqual(request.await_count, 2)
        for call in request.await_args_list:
            self.assertEqual(call.args, (DeviceListRequest.create(),))

    async def test_empty_response_removes_previous_devices(self):
        device = {"mac": "synthetic-device-a", "name": "Switch A"}
        with patch.object(self.client.api, "request", AsyncMock(side_effect=[{"data": [device]}, {"data": []}])):
            first_snapshot = list(await self.client.get_devices())
            second_snapshot = list(await self.client.get_devices())

        self.assertEqual([item.name for item in first_snapshot], ["Switch A"])
        self.assertEqual(second_snapshot, [])

    async def test_event_cache_does_not_enter_snapshot(self):
        self.client.api.devices.process_raw([{"mac": "synthetic-cached-device", "name": "Cached Switch"}])
        with patch.object(self.client.api, "request", AsyncMock(return_value={"data": []})):
            snapshot = list(await self.client.get_devices())

        self.assertEqual(snapshot, [])
        self.assertEqual([device.name for device in self.client.api.devices.values()], ["Cached Switch"])

    async def test_request_failure_reaches_caller(self):
        error = RuntimeError("device read failed")
        with patch.object(self.client.api, "request", AsyncMock(side_effect=error)):
            with self.assertRaises(RuntimeError) as raised:
                await self.client.get_devices()

        self.assertIs(raised.exception, error)
