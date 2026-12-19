'BLE session lifecycle helper and resilient camera supervisor.'

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager, suppress
from types import TracebackType
from typing import Any, Self

from bleak import BleakClient

from .adapters import adapter_kwargs
from .ble import BleakLink
from .camera import GoProCamera
from .console import Console
from .discovery import CameraFinder, connectable
from .errors import CameraUnavailable
from .models import CameraStatus, LivestreamConfig, LivestreamStatus, WifiNetwork
from .protocol import STATUS_NAMES

_DISCONNECTED_MESSAGE = 'camera disconnected; reconnecting…'
_NOT_CONNECTED_MESSAGE = 'no camera connected; pair a GoPro from the web UI'
_CLOSED_MESSAGE = 'camera supervisor is closed'
_IN_PROGRESS_MESSAGE = 'camera connection already in progress'


def _brief_error(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


@asynccontextmanager
async def connect_camera(
    name: str | None,
    timeout: float,
    verbose: bool,
    console: Console,
    *,
    adapter: str | None = None,
) -> AsyncIterator[GoProCamera]:
    finder = CameraFinder(adapter)
    device, adv = await finder.find(name, timeout)
    console.info(f'found {device.name or adv.local_name or device.address} (rssi {adv.rssi}), connecting…')
    if connectable(adv) is False:
        console.warn('camera advertises as non-connectable — put it in pairing mode (Connections → Connect Device)')
    disconnected = asyncio.Event()
    async with BleakClient(
        device,
        timeout=timeout,
        disconnected_callback=lambda _: disconnected.set(),
        **adapter_kwargs(adapter),
    ) as client:
        link = BleakLink(client, console, disconnected=disconnected)
        camera = GoProCamera(link, console)
        await camera.start_notify()
        console.ok('BLE connected')
        yield camera


class CameraSupervisor:
    'Holds the active camera connection and reconnects in the background after a BLE drop.'

    def __init__(
        self,
        factory: Callable[[], AbstractAsyncContextManager[GoProCamera]],
        console: Console,
        *,
        retry_delay: float = 2.0,
        connect_on_enter: bool = True,
    ) -> None:
        self._factory = factory
        self.console = console
        self._retry_delay = retry_delay
        self._connect_on_enter = connect_on_enter
        self._camera: GoProCamera | None = None
        self._stack: AsyncExitStack | None = None
        self._lock = asyncio.Lock()
        self._reconnect_task: asyncio.Task[None] | None = None
        self._immediate_reconnect = False
        self._connecting = False
        self._ever_connected = False
        self._closed = False
        self._outage_logged = False

    @property
    def connected(self) -> bool:
        return self._camera is not None

    @property
    def ever_connected(self) -> bool:
        return self._ever_connected

    async def __aenter__(self) -> Self:
        if self._connect_on_enter:
            await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        async with self._lock:
            self._closed = True
            task, self._reconnect_task = self._reconnect_task, None
            stack, self._stack = self._stack, None
            self._camera = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        if stack is not None:
            with suppress(Exception):
                await stack.aclose()

    async def connect(self) -> None:
        'Make one explicit connection attempt; never schedules a background reconnect.'
        async with self._lock:
            if self._closed:
                raise CameraUnavailable(_CLOSED_MESSAGE)
            if self._camera is not None:
                return
            if (self._reconnect_task is not None and not self._reconnect_task.done()) or self._connecting:
                raise CameraUnavailable(_IN_PROGRESS_MESSAGE)
            self._connecting = True
        installed = False
        try:
            camera, stack = await self._open_connection()
            try:
                async with self._lock:
                    if self._closed:
                        raise CameraUnavailable(_CLOSED_MESSAGE)
                    if self._camera is not None:
                        raise CameraUnavailable(_IN_PROGRESS_MESSAGE)
                    self._camera = camera
                    self._stack = stack
                    self._ever_connected = True
                    self._outage_logged = False
                    installed = True
            finally:
                if not installed:
                    with suppress(Exception):
                        await stack.aclose()
        finally:
            self._connecting = False

    async def reconnect(self) -> None:
        'Drop the current connection and reconnect immediately, e.g. after an adapter change.'
        async with self._lock:
            if self._closed or not self._ever_connected:
                return
            task, self._reconnect_task = self._reconnect_task, None
            stack, self._stack = self._stack, None
            self._camera = None
            self._immediate_reconnect = True
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        if stack is not None:
            with suppress(Exception):
                await stack.aclose()
        async with self._lock:
            if self._closed:
                return
            self._outage_logged = False
            self._spawn_reconnect_locked()

    async def _open_connection(self) -> tuple[GoProCamera, AsyncExitStack]:
        stack = AsyncExitStack()
        try:
            camera = await stack.enter_async_context(self._factory())
        except BaseException:
            with suppress(asyncio.CancelledError, Exception):
                await stack.aclose()
            raise
        return camera, stack

    def _spawn_reconnect_locked(self) -> None:
        if self._closed:
            return
        if self._reconnect_task is not None and not self._reconnect_task.done():
            return
        immediate = self._immediate_reconnect
        self._immediate_reconnect = False
        self._reconnect_task = asyncio.create_task(self._reconnect_loop(immediate=immediate))

    async def _reconnect_loop(self, *, immediate: bool = False) -> None:
        try:
            first = immediate
            while not self._closed:
                if not first:
                    await asyncio.sleep(self._retry_delay)
                first = False
                if self._closed:
                    return
                try:
                    camera, stack = await self._open_connection()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if self._closed:
                        return
                    self.console.warn(f'BLE reconnect failed: {_brief_error(exc)}; retrying…')
                    continue
                transferred = False
                try:
                    async with self._lock:
                        if not self._closed and self._camera is None:
                            self._camera = camera
                            self._stack = stack
                            self._ever_connected = True
                            self._outage_logged = False
                            transferred = True
                    if transferred:
                        self.console.ok('BLE reconnected')
                    return
                finally:
                    if not transferred:
                        with suppress(Exception):
                            await stack.aclose()
        finally:
            if self._reconnect_task is asyncio.current_task():
                self._reconnect_task = None

    async def _ensure_reconnect_running(self) -> None:
        async with self._lock:
            self._spawn_reconnect_locked()

    async def _handle_disconnect(self, failed: GoProCamera) -> None:
        stack: AsyncExitStack | None = None
        async with self._lock:
            if self._camera is not failed:
                if self._camera is None:
                    self._spawn_reconnect_locked()
                return
            self._camera = None
            stack, self._stack = self._stack, None
            if not self._outage_logged:
                self._outage_logged = True
                self.console.warn('BLE connection lost; reconnecting…')
            self._spawn_reconnect_locked()
        if stack is not None:
            with suppress(Exception):
                await stack.aclose()

    async def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        camera = self._camera
        if camera is None:
            if not self._ever_connected:
                raise CameraUnavailable(_NOT_CONNECTED_MESSAGE)
            await self._ensure_reconnect_running()
            raise CameraUnavailable(_DISCONNECTED_MESSAGE)
        try:
            return await getattr(camera, method)(*args, **kwargs)
        except CameraUnavailable as exc:
            await self._handle_disconnect(camera)
            raise CameraUnavailable(_DISCONNECTED_MESSAGE) from exc

    async def scan_networks(self) -> list[WifiNetwork]:
        return await self._call('scan_networks')

    async def connect_wifi(self, ssid: str) -> None:
        await self._call('connect_wifi', ssid)

    async def livestream_status(self, register: bool = False) -> LivestreamStatus:
        return await self._call('livestream_status', register)

    async def await_livestream_state(self, wanted: int, timeout: float) -> LivestreamStatus:
        return await self._call('await_livestream_state', wanted, timeout)

    async def release_network(self) -> None:
        await self._call('release_network')

    async def configure_livestream(self, config: LivestreamConfig) -> None:
        await self._call('configure_livestream', config)

    async def ensure_video_mode(self) -> None:
        await self._call('ensure_video_mode')

    async def shutter(self, on: bool) -> int:
        return await self._call('shutter', on)

    async def keep_alive(self) -> None:
        await self._call('keep_alive')

    async def sleep(self) -> None:
        await self._call('sleep')

    async def query_statuses(self, ids: Iterable[int] = tuple(STATUS_NAMES)) -> dict[int, int]:
        return await self._call('query_statuses', ids)

    async def query_settings(self, ids: Iterable[int] = ()) -> dict[int, int]:
        return await self._call('query_settings', ids)

    async def set_setting(self, ident: int, value: int) -> int:
        return await self._call('set_setting', ident, value)

    async def update_setting(self, ident: int, value: int) -> int:
        return await self._call('update_setting', ident, value)

    async def capabilities(self, ids: Iterable[int]) -> dict[int, list[int]]:
        return await self._call('capabilities', ids)

    async def status_snapshot(self) -> CameraStatus:
        return await self._call('status_snapshot')

    async def settings_json(self) -> bytes:
        return await self._call('settings_json')
