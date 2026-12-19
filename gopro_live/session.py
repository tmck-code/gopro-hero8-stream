'BLE session lifecycle helper.'

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from bleak import BleakClient

from .ble import BleakLink
from .camera import GoProCamera
from .console import Console
from .discovery import CameraFinder, connectable


@asynccontextmanager
async def connect_camera(
    name: str | None,
    timeout: float,
    verbose: bool,
    console: Console,
) -> AsyncIterator[GoProCamera]:
    finder = CameraFinder()
    device, adv = await finder.find(name, timeout)
    console.info(f'found {device.name or adv.local_name or device.address} (rssi {adv.rssi}), connecting…')
    if connectable(adv) is False:
        console.warn('camera advertises as non-connectable — put it in pairing mode (Connections → Connect Device)')
    async with BleakClient(device, timeout=timeout) as client:
        link = BleakLink(client, console)
        camera = GoProCamera(link, console)
        await camera.start_notify()
        console.ok('BLE connected')
        yield camera
