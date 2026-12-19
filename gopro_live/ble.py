'BLE link seam: real bleak implementation and protocol shared with test fakes.'

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from typing import Protocol

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakError

from .console import Console
from .errors import CameraUnavailable
from .protocol import RESPONSE_CHARS, Reassembler, frame

_DISCONNECT_POLL = 0.05
_DISCONNECTED_MESSAGE = 'camera disconnected; reconnecting…'


class Link(Protocol):
    'Minimal async BLE link used by the camera layer.'

    async def start_notify(self) -> None: ...

    async def write(self, uuid: str, payload: bytes) -> None: ...

    async def wait_for(self, uuid: str, match: Callable[[bytes], bool], timeout: float) -> bytes: ...


class BleakLink:
    'Bleak-backed Link with per-characteristic reassembly and notification queues.'

    def __init__(
        self,
        client: BleakClient,
        console: Console,
        disconnected: asyncio.Event | None = None,
    ) -> None:
        self.client = client
        self.console = console
        self.disconnected = disconnected
        self.queues: dict[str, asyncio.Queue[bytes]] = {u: asyncio.Queue() for u in RESPONSE_CHARS}
        self.assemblers = {u: Reassembler() for u in RESPONSE_CHARS}

    def _ensure_connected(self) -> None:
        if (self.disconnected is not None and self.disconnected.is_set()) or not self.client.is_connected:
            raise CameraUnavailable(_DISCONNECTED_MESSAGE)

    async def start_notify(self) -> None:
        self._ensure_connected()
        for uuid in RESPONSE_CHARS:
            try:
                await self.client.start_notify(uuid, self._make_handler(uuid))
            except (BleakError, OSError) as exc:
                raise CameraUnavailable(f'camera disconnected: {exc}') from exc

    def _make_handler(self, uuid: str) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
        def handler(_: BleakGATTCharacteristic, data: bytearray) -> None:
            msg = self.assemblers[uuid].feed(bytes(data))
            if msg is None:
                return
            self.console.rx(uuid, msg)
            self.queues[uuid].put_nowait(msg)

        return handler

    async def write(self, uuid: str, payload: bytes) -> None:
        self._ensure_connected()
        self.console.tx(uuid, payload)
        for packet in frame(payload):
            try:
                await self.client.write_gatt_char(uuid, packet, response=True)
            except (BleakError, OSError) as exc:
                raise CameraUnavailable(f'camera disconnected: {exc}') from exc

    async def wait_for(self, uuid: str, match: Callable[[bytes], bool], timeout: float) -> bytes:
        'Return the next message on uuid that satisfies match, discarding others.'
        queue = self.queues[uuid]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        get_task = asyncio.create_task(queue.get())
        disconnected_task: asyncio.Task[bool] | None = None
        if self.disconnected is not None:
            disconnected_task = asyncio.create_task(self.disconnected.wait())
        wait_tasks: set[asyncio.Task[object]] = {get_task}
        if disconnected_task is not None:
            wait_tasks.add(disconnected_task)
        try:
            while True:
                self._ensure_connected()
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError
                done, _ = await asyncio.wait(
                    wait_tasks,
                    timeout=min(remaining, _DISCONNECT_POLL),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if disconnected_task is not None and disconnected_task in done and disconnected_task.result():
                    raise CameraUnavailable(_DISCONNECTED_MESSAGE)
                self._ensure_connected()
                if get_task in done:
                    msg = get_task.result()
                    if match(msg):
                        return msg
                    get_task = asyncio.create_task(queue.get())
                    wait_tasks = {get_task}
                    if disconnected_task is not None:
                        wait_tasks.add(disconnected_task)
        finally:
            for task in (get_task, disconnected_task):
                if task is not None and not task.done():
                    task.cancel()
                if task is not None:
                    with suppress(asyncio.CancelledError):
                        await task
