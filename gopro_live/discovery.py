'BLE discovery and advertisement interpretation for GoPro cameras.'

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .adapters import adapter_kwargs
from .errors import CameraNotFound
from .protocol import GOPRO_MFR_ID, GOPRO_SERVICE


def is_gopro(adv: AdvertisementData) -> bool:
    return GOPRO_SERVICE in adv.service_uuids or GOPRO_MFR_ID in adv.manufacturer_data


def connectable(adv: AdvertisementData) -> bool | None:
    'macOS reports kCBAdvDataIsConnectable in the raw advertisement dict.'
    raw = adv.platform_data[1] if len(adv.platform_data) > 1 else None
    getter = getattr(raw, 'get', None)
    value = getter('kCBAdvDataIsConnectable') if callable(getter) else None
    return None if value is None else bool(value)


def pairing_mode(adv: AdvertisementData) -> bool | None:
    'Open GoPro advert byte 1 bit 2 is "peripheral pairing state".'
    data = adv.manufacturer_data.get(GOPRO_MFR_ID)
    return bool(data[1] & 0x04) if data and len(data) > 1 else None


@dataclass(frozen=True)
class CameraAdvertisement:
    'A discovered GoPro advertisement and its interpreted fields.'

    device: BLEDevice
    advertisement: AdvertisementData
    name: str
    address: str
    rssi: int
    connectable: bool | None
    pairing_mode: bool | None
    mfr_hex: str


class CameraFinder:
    'Discovers GoPro cameras and waits for a matching one to advertise.'

    def __init__(self, adapter: str | None = None) -> None:
        self.adapter = adapter

    async def scan(self, timeout: float) -> list[CameraAdvertisement]:
        devices = await BleakScanner.discover(
            timeout=timeout,
            return_adv=True,
            **adapter_kwargs(self.adapter),
        )
        found: list[CameraAdvertisement] = []
        for device, adv in devices.values():
            if not is_gopro(adv):
                continue
            found.append(
                CameraAdvertisement(
                    device=device,
                    advertisement=adv,
                    name=device.name or adv.local_name or '',
                    address=device.address,
                    rssi=adv.rssi,
                    connectable=connectable(adv),
                    pairing_mode=pairing_mode(adv),
                    mfr_hex=adv.manufacturer_data.get(GOPRO_MFR_ID, b'').hex(),
                ),
            )
        return found

    async def find(self, name: str | None, timeout: float) -> tuple[BLEDevice, AdvertisementData]:
        def match(dev: BLEDevice, adv: AdvertisementData) -> bool:
            if not is_gopro(adv):
                return False
            return name is None or name.lower() in (dev.name or adv.local_name or '').lower()

        found: asyncio.Future[tuple[BLEDevice, AdvertisementData]] = asyncio.get_running_loop().create_future()

        def on_adv(dev: BLEDevice, adv: AdvertisementData) -> None:
            if match(dev, adv) and not found.done():
                found.set_result((dev, adv))

        async with BleakScanner(on_adv, **adapter_kwargs(self.adapter)):
            try:
                return await asyncio.wait_for(found, timeout)
            except TimeoutError:
                raise CameraNotFound(
                    'no GoPro found: is it on, awake, and not connected to the phone app?',
                ) from None
