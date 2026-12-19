'Tests for BLE adapter selection through discovery and camera connection.'

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from gopro_live import discovery, session
from gopro_live.console import NullConsole
from gopro_live.discovery import CameraFinder
from gopro_live.protocol import GOPRO_MFR_ID, GOPRO_SERVICE
from gopro_live.session import connect_camera


class FakeDevice:
    def __init__(self, name: str = 'GoPro 1234', address: str = 'AA:BB:CC:DD:EE:FF') -> None:
        self.name = name
        self.address = address


class FakeAdvertisement:
    def __init__(self, name: str = 'GoPro 1234') -> None:
        self.local_name = name
        self.service_uuids = [GOPRO_SERVICE]
        self.manufacturer_data = {GOPRO_MFR_ID: bytes([0, 0])}
        self.rssi = -50
        self.platform_data: list[Any] = []


async def test_camera_finder_scan_threads_adapter_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    device = FakeDevice()
    advertisement = FakeAdvertisement()

    class FakeScanner:
        @staticmethod
        async def discover(*args: Any, **kwargs: Any) -> dict[str, tuple[Any, Any]]:
            calls.append((args, kwargs))
            return {device.address: (device, advertisement)}

    monkeypatch.setattr(discovery, 'BleakScanner', FakeScanner)

    found = await CameraFinder().scan(1.5)
    assert [item.name for item in found] == ['GoPro 1234']
    assert calls == [((), {'timeout': 1.5, 'return_adv': True})]

    calls.clear()
    found = await CameraFinder('hci1').scan(2.0)
    assert [item.name for item in found] == ['GoPro 1234']
    assert calls == [((), {'timeout': 2.0, 'return_adv': True, 'bluez': {'adapter': 'hci1'}})]


async def test_camera_finder_find_threads_adapter_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    device = FakeDevice()
    advertisement = FakeAdvertisement()

    class FakeScanner:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls.append((args, kwargs))
            self._callback: Callable[[Any, Any], None] = args[0]

        async def __aenter__(self) -> FakeScanner:
            self._callback(device, advertisement)
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

    monkeypatch.setattr(discovery, 'BleakScanner', FakeScanner)

    found_device, found_adv = await CameraFinder().find('gopro', 1.0)
    assert found_device is device
    assert found_adv is advertisement
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert len(args) == 1 and callable(args[0])
    assert kwargs == {}

    calls.clear()
    found_device, found_adv = await CameraFinder('hci1').find('gopro', 1.0)
    assert found_device is device
    assert found_adv is advertisement
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert len(args) == 1 and callable(args[0])
    assert kwargs == {'bluez': {'adapter': 'hci1'}}


class FakeBleakClient:
    instances: list[FakeBleakClient] = []

    def __init__(self, device: Any, **kwargs: Any) -> None:
        self.device = device
        self.kwargs = kwargs
        self.is_connected = True
        self.notifications: list[str] = []
        FakeBleakClient.instances.append(self)

    async def __aenter__(self) -> FakeBleakClient:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def start_notify(self, uuid: str, handler: Callable[[Any, bytearray], None]) -> None:
        self.notifications.append(uuid)

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        pass


class FakeFinder:
    instances: list[FakeFinder] = []

    def __init__(self, adapter: str | None = None) -> None:
        self.adapter = adapter
        self.device = FakeDevice()
        self.advertisement = FakeAdvertisement()
        FakeFinder.instances.append(self)

    async def find(self, name: str | None, timeout: float) -> tuple[Any, Any]:
        return self.device, self.advertisement


def _install_connect_fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeFinder.instances.clear()
    FakeBleakClient.instances.clear()
    monkeypatch.setattr(session, 'CameraFinder', FakeFinder)
    monkeypatch.setattr(session, 'BleakClient', FakeBleakClient)


async def test_connect_camera_passes_adapter_to_finder_and_client(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_connect_fakes(monkeypatch)

    async with connect_camera('cam', 3.0, False, NullConsole(), adapter='hci1'):
        pass

    finder = FakeFinder.instances[0]
    client = FakeBleakClient.instances[0]
    assert finder.adapter == 'hci1'
    assert client.device is finder.device
    assert client.kwargs['timeout'] == 3.0
    assert client.kwargs['bluez'] == {'adapter': 'hci1'}
    assert 'adapter' not in client.kwargs
    assert callable(client.kwargs['disconnected_callback'])
    assert client.notifications


async def test_connect_camera_without_adapter_omits_bluez_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_connect_fakes(monkeypatch)

    async with connect_camera(None, 1.0, False, NullConsole()):
        pass

    finder = FakeFinder.instances[0]
    client = FakeBleakClient.instances[0]
    assert finder.adapter is None
    assert client.kwargs['timeout'] == 1.0
    assert 'bluez' not in client.kwargs
    assert 'adapter' not in client.kwargs
    assert client.notifications
