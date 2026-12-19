'BLE link seam: real bleak implementation and protocol shared with test fakes.'

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Protocol

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic

from .console import Console
from .protocol import RESPONSE_CHARS, Reassembler, frame


class Link(Protocol):
    'Minimal async BLE link used by the camera layer.'

    async def start_notify(self) -> None: ...

    async def write(self, uuid: str, payload: bytes) -> None: ...

    async def wait_for(self, uuid: str, match: Callable[[bytes], bool], timeout: float) -> bytes: ...


class BleakLink:
    'Bleak-backed Link with per-characteristic reassembly and notification queues.'

    def __init__(self, client: BleakClient, console: Console) -> None:
        self.client = client
        self.console = console
        self.queues: dict[str, asyncio.Queue[bytes]] = {u: asyncio.Queue() for u in RESPONSE_CHARS}
        self.assemblers = {u: Reassembler() for u in RESPONSE_CHARS}

    async def start_notify(self) -> None:
        for uuid in RESPONSE_CHARS:
            await self.client.start_notify(uuid, self._make_handler(uuid))

    def _make_handler(self, uuid: str) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
        def handler(_: BleakGATTCharacteristic, data: bytearray) -> None:
            msg = self.assemblers[uuid].feed(bytes(data))
            if msg is None:
                return
            self.console.rx(uuid, msg)
            self.queues[uuid].put_nowait(msg)

        return handler

    async def write(self, uuid: str, payload: bytes) -> None:
        self.console.tx(uuid, payload)
        for packet in frame(payload):
            await self.client.write_gatt_char(uuid, packet, response=True)

    async def wait_for(self, uuid: str, match: Callable[[bytes], bool], timeout: float) -> bytes:
        'Return the next message on uuid that satisfies match, discarding others.'
        queue = self.queues[uuid]
        async with asyncio.timeout(timeout):
            while True:
                msg = await queue.get()
                if match(msg):
                    return msg
