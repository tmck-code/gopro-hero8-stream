'RTMP livestream orchestration over a camera and local host.'

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from .console import Console
from .errors import GoProError
from .host import Host
from .models import CameraStatus, LivestreamConfig, LivestreamStatus, WifiNetwork
from .protocol import (
    CMD_STATUS_NAMES,
    LENSES,
    LS_NAMES,
    RTMP_PORT,
    SCAN_FLAG_ASSOCIATED,
    SCAN_FLAG_CONFIGURED,
    WINDOW_SIZES,
    LivestreamState,
    StatusId,
)


@dataclass
class StreamOptions:
    'Options for starting a livestream.'

    url: str | None = None
    ssid: str | None = None
    resolution: str = '720'
    lens: str | None = None
    encode: bool = False
    skip_wifi: bool = False
    wait: float = 20.0
    min_bitrate: int = 1000
    max_bitrate: int = 4000
    start_bitrate: int = 2000
    hold: bool = False


class StreamCamera(Protocol):
    'Camera operations needed by the livestream controller.'

    async def livestream_status(self, register: bool = False) -> LivestreamStatus: ...

    async def await_livestream_state(self, wanted: int, timeout: float) -> LivestreamStatus: ...

    async def shutter(self, on: bool) -> int: ...

    async def release_network(self) -> None: ...

    async def scan_networks(self) -> list[WifiNetwork]: ...

    async def connect_wifi(self, ssid: str) -> None: ...

    async def ensure_video_mode(self) -> None: ...

    async def configure_livestream(self, config: LivestreamConfig) -> None: ...

    async def query_statuses(self, ids: Iterable[int] = ...) -> dict[int, int]: ...

    async def keep_alive(self) -> None: ...

    async def status_snapshot(self) -> CameraStatus: ...


def pick_ssid(entries: list[WifiNetwork], wanted: str | None, console: Console) -> str:
    'Choose the Wi-Fi network to join, logging what the camera sees.'
    for entry in entries:
        marks = ''.join([
            ' [associated]' if entry.flags & SCAN_FLAG_ASSOCIATED else '',
            ' [configured]' if entry.flags & SCAN_FLAG_CONFIGURED else '',
        ])
        console.info(f'  {entry.ssid!r} {entry.bars} bars {entry.mhz} MHz flags=0x{entry.flags:02x}{marks}')
    if wanted:
        return wanted
    configured = [entry for entry in entries if entry.configured]
    if not configured:
        raise GoProError(
            'camera has no provisioned network in range; pass --ssid (password provisioning not supported)',
        )
    configured.sort(key=lambda entry: (not entry.associated, -entry.bars))
    return configured[0].ssid


class StreamController:
    'Owns the start/stop/release lifecycle and stream health polling.'

    def __init__(
        self,
        camera: StreamCamera,
        host: Host,
        console: Console,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.camera = camera
        self.host = host
        self.console = console
        self.sleep = sleep

    async def start(self, options: StreamOptions) -> str:
        url = options.url or f'rtmp://{self.host.ip()}:{RTMP_PORT}/live/gopro'
        state = (await self.camera.livestream_status(register=True)).state
        if state != LivestreamState.IDLE:
            await self._reset_livestream(state)
        if not options.skip_wifi:
            await self._join_wifi(options.ssid)
        await self.camera.ensure_video_mode()
        lens = LENSES[options.lens] if options.lens else None
        await self.camera.configure_livestream(
            LivestreamConfig(
                url=url,
                window=WINDOW_SIZES[options.resolution],
                lens=lens,
                encode=options.encode,
                min_bitrate=options.min_bitrate,
                max_bitrate=options.max_bitrate,
                start_bitrate=options.start_bitrate,
            ),
        )
        await self._await_ready(30)
        await self.sleep(2)  # the Open GoPro SDK waits 2 s after ready before the shutter
        status = await self.camera.shutter(True)
        if status != 0:
            raise GoProError(f'shutter on rejected: {CMD_STATUS_NAMES.get(status, status)}')
        self.console.info('shutter on; waiting for the stream to start…')
        try:
            await self._confirm_streaming(url, options.wait, options.encode)
        except TimeoutError:
            await self.camera.shutter(False)
            raise GoProError(
                f'no stream within {options.wait:g}s (is a listener running on {url}?); shutter off',
            ) from None
        except GoProError:
            await self.camera.shutter(False)
            raise
        self.console.ok(f'streaming to {url}')
        return url

    async def _reset_livestream(self, state: int) -> None:
        if state == LivestreamState.STREAMING:
            self.console.info('camera is already streaming; stopping it first')
            await self.camera.shutter(False)
            await self.sleep(2)
        self.console.info(f'livestream is {LS_NAMES.get(state, state)}, not idle; releasing Wi-Fi to reset it')
        await self.camera.release_network()
        async with asyncio.timeout(15):
            while (await self.camera.livestream_status(register=False)).state != LivestreamState.IDLE:
                await self.sleep(1)
        self.console.ok('livestream reset to idle')

    async def _join_wifi(self, wanted: str | None, attempts: int = 3) -> None:
        for attempt in range(1, attempts + 1):
            entries = await self.camera.scan_networks()
            ssid = pick_ssid(entries, wanted, self.console)
            if any(entry.ssid == ssid and entry.associated for entry in entries):
                self.console.ok(f'camera already associated with {ssid!r}; skipping join')
                return
            try:
                await self.camera.connect_wifi(ssid)
                return
            except GoProError as exc:
                if attempt == attempts:
                    raise
                self.console.info(f'{exc}; retrying ({attempt}/{attempts - 1})…')
                await self.sleep(3)

    async def _await_ready(self, timeout: float) -> None:
        'Wait for the config -> ready transition that follows set-livestream from idle.'
        try:
            await self.camera.await_livestream_state(LivestreamState.READY, timeout)
        except TimeoutError:
            status = await self.camera.livestream_status(register=False)
            if status.state != LivestreamState.READY:
                raise GoProError(
                    f'livestream never became ready ({status.describe()}): is the camera on Wi-Fi?',
                ) from None

    def _url_is_local(self, url: str) -> bool:
        try:
            ip = self.host.ip()
        except GoProError:
            return False
        return f'//{ip}:' in url

    async def _confirm_streaming(self, url: str, timeout: float, encode: bool) -> None:
        '''
        Poll until the camera reports streaming and, for a local URL, its RTMP connection reaches our
        listener. HERO8 reports encoding 0 while live streaming, so encoding 1 means the shutter started
        an ordinary SD-card recording instead.
        '''
        local = self._url_is_local(url)
        async with asyncio.timeout(timeout):
            while True:
                await self.sleep(1)
                status = await self.camera.livestream_status(register=False)
                if status.is_failed:
                    raise GoProError(f'livestream failed: {status.describe()}')
                if (
                    status.state != LivestreamState.STREAMING
                    and not encode
                    and (await self.camera.query_statuses((StatusId.ENCODING,))).get(StatusId.ENCODING)
                ):
                    await self.camera.shutter(False)
                    raise GoProError('shutter started an SD-card recording, not the livestream; stopped it')
                peers = self.host.rtmp_peers() if local else []
                if status.state == LivestreamState.STREAMING and (peers or not local):
                    via = f' (RTMP connection from {", ".join(peers)})' if peers else ''
                    self.console.ok(f'livestream state: {status.describe()}{via}')
                    return

    async def stop(self) -> CameraStatus:
        status = await self.camera.shutter(False)
        snapshot = await self.camera.status_snapshot()
        self.console.info(f'livestream state: {snapshot.livestream.describe()}, encoding {snapshot.encoding}')
        if status not in (0, 2) or snapshot.encoding not in (0, -1):
            raise GoProError(f'camera still encoding (shutter off status {status})')
        self.console.ok('stopped')
        return snapshot

    async def release(self) -> None:
        try:
            await self.camera.shutter(False)
        except (GoProError, TimeoutError):
            pass
        await self.camera.release_network()
        self.console.ok('camera released Wi-Fi network (livestream reset to idle)')

    async def status(self) -> CameraStatus:
        return await self.camera.status_snapshot()

    async def hold(self) -> None:
        self.console.info('holding BLE connection with keep-alives; Ctrl-C to stop the stream')
        try:
            while True:
                await self.sleep(3)
                await self.camera.keep_alive()
        except asyncio.CancelledError:
            await self.camera.shutter(False)
            self.console.ok('stream stopped')
            raise
