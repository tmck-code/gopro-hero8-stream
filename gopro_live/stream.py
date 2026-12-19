'RTMP livestream orchestration over a camera and local host.'

from __future__ import annotations

import asyncio
import time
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


def _error_message(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


class _ProgressRecorder:
    'Synchronous progress state for one stream start; snapshots return copies.'

    def __init__(self) -> None:
        self._seq = 0
        self._running = False
        self._ok: bool | None = None
        self._url: str | None = None
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._current_step: str | None = None
        self._current_message: str | None = None
        self._events: list[dict[str, object]] = []

    @property
    def current_step(self) -> str | None:
        return self._current_step

    def begin(self) -> None:
        self._seq = 0
        self._running = True
        self._ok = None
        self._url = None
        self._started_at = time.time()
        self._finished_at = None
        self._current_step = None
        self._current_message = None
        self._events = []

    def set_url(self, url: str) -> None:
        self._url = url

    def record(self, step: str, level: str, message: str) -> None:
        now = time.time()
        started = self._started_at if self._started_at is not None else now
        elapsed_ms = max(0, int((now - started) * 1000))
        self._seq += 1
        self._events.append({
            'seq': self._seq,
            'at': now,
            'elapsed_ms': elapsed_ms,
            'level': level,
            'step': step,
            'message': message,
        })
        self._current_step = step
        self._current_message = message

    def finish(self, ok: bool) -> None:
        self._running = False
        self._ok = ok
        self._finished_at = time.time()

    def snapshot(self) -> dict[str, object]:
        now = time.time()
        if self._started_at is None:
            elapsed_ms = 0
        elif self._running:
            elapsed_ms = max(0, int((now - self._started_at) * 1000))
        elif self._finished_at is not None:
            elapsed_ms = max(0, int((self._finished_at - self._started_at) * 1000))
        else:
            elapsed_ms = 0
        return {
            'running': self._running,
            'ok': self._ok,
            'url': self._url,
            'started_at': self._started_at,
            'finished_at': self._finished_at,
            'elapsed_ms': elapsed_ms,
            'current_step': self._current_step,
            'current_message': self._current_message,
            'events': [dict(event) for event in self._events],
        }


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
        self._progress = _ProgressRecorder()

    def progress_snapshot(self) -> dict[str, object]:
        'Return a copy of the current or last start progress snapshot.'
        return self._progress.snapshot()

    @staticmethod
    def _options_summary(options: StreamOptions) -> str:
        window = WINDOW_SIZES.get(options.resolution)
        lens = 'auto'
        if options.lens:
            lens = f'{options.lens} ({LENSES.get(options.lens, "?")})'
        parts = [
            f'resolution={options.resolution} (window={window})',
            f'lens={lens}',
            f'encode={str(options.encode).lower()}',
            f'min_bitrate={options.min_bitrate}, max_bitrate={options.max_bitrate}, '
            f'start_bitrate={options.start_bitrate}',
            f'skip_wifi={str(options.skip_wifi).lower()}',
        ]
        if options.ssid:
            parts.append(f'ssid={options.ssid!r}')
        return ', '.join(parts)

    async def start(self, options: StreamOptions) -> str:
        self._progress.begin()
        ok = False
        try:
            url = options.url or f'rtmp://{self.host.ip()}:{RTMP_PORT}/live/gopro'
            self._progress.set_url(url)
            self._progress.record(
                'request',
                'info',
                f'start livestream -> {url}: {self._options_summary(options)}',
            )
            self._progress.record('state', 'info', 'reading livestream state (register=True)')
            status = await self.camera.livestream_status(register=True)
            state = status.state
            if state == LivestreamState.IDLE:
                self._progress.record('state', 'info', f'livestream state: {status.describe()}')
            else:
                self._progress.record(
                    'state',
                    'warn',
                    f'livestream state: {status.describe()} (not idle; reset required)',
                )
                await self._reset_livestream(state)
            if options.skip_wifi:
                self._progress.record('wifi', 'info', 'Wi-Fi join skipped (skip_wifi=true)')
            else:
                await self._join_wifi(options.ssid)
            self._progress.record(
                'video_mode',
                'info',
                'checking video preset group; loading video mode if needed',
            )
            await self.camera.ensure_video_mode()
            self._progress.record('video_mode', 'ok', 'video mode confirmed')
            lens = LENSES[options.lens] if options.lens else None
            config = LivestreamConfig(
                url=url,
                window=WINDOW_SIZES[options.resolution],
                lens=lens,
                encode=options.encode,
                min_bitrate=options.min_bitrate,
                max_bitrate=options.max_bitrate,
                start_bitrate=options.start_bitrate,
            )
            lens_text = options.lens or 'auto'
            self._progress.record(
                'configure',
                'info',
                f'configuring livestream -> {config.url}: window={config.window}, lens={lens_text}, '
                f'encode={str(config.encode).lower()}, min_bitrate={config.min_bitrate}, '
                f'max_bitrate={config.max_bitrate}, start_bitrate={config.start_bitrate}',
            )
            await self.camera.configure_livestream(config)
            self._progress.record('configure', 'ok', f'livestream configured -> {url}')
            await self._await_ready(30)
            self._progress.record('shutter', 'info', 'livestream ready; waiting 2s before shutter on')
            await self.sleep(2)  # the Open GoPro SDK waits 2 s after ready before the shutter
            self._progress.record('shutter', 'info', 'sending shutter on')
            shutter_status = await self.camera.shutter(True)
            if shutter_status != 0:
                raise GoProError(f'shutter on rejected: {CMD_STATUS_NAMES.get(shutter_status, shutter_status)}')
            self._progress.record('shutter', 'ok', f'shutter on accepted (status {shutter_status})')
            self.console.info('shutter on; waiting for the stream to start…')
            try:
                await self._confirm_streaming(url, options.wait, options.encode)
            except TimeoutError:
                self._progress.record(
                    'confirm',
                    'warn',
                    f'no stream confirmed within {options.wait:g}s; turning shutter off',
                )
                await self.camera.shutter(False)
                raise GoProError(
                    f'no stream within {options.wait:g}s (is a listener running on {url}?); shutter off',
                ) from None
            except GoProError:
                await self.camera.shutter(False)
                raise
            self.console.ok(f'streaming to {url}')
            self._progress.record('done', 'ok', f'streaming to {url}')
            ok = True
            return url
        except asyncio.CancelledError:
            self._progress.record(
                self._progress.current_step or 'request',
                'error',
                'livestream start cancelled',
            )
            raise
        except Exception as exc:
            self._progress.record(
                self._progress.current_step or 'request',
                'error',
                _error_message(exc),
            )
            raise
        finally:
            self._progress.finish(ok)

    async def _reset_livestream(self, state: int) -> None:
        if state == LivestreamState.STREAMING:
            self.console.info('camera is already streaming; stopping it first')
            self._progress.record('reset', 'warn', 'camera is already streaming; stopping it first')
            await self.camera.shutter(False)
            self._progress.record('reset', 'info', 'shutter off sent; waiting 2s before releasing Wi-Fi')
            await self.sleep(2)
        reset_message = f'livestream is {LS_NAMES.get(state, state)}, not idle; releasing Wi-Fi to reset it'
        self.console.info(reset_message)
        self._progress.record('reset', 'info', reset_message)
        await self.camera.release_network()
        self._progress.record('reset', 'info', 'Wi-Fi released; waiting for livestream to become idle (up to 15s)')
        attempts = 0
        async with asyncio.timeout(15):
            while True:
                attempts += 1
                status = await self.camera.livestream_status(register=False)
                if status.state == LivestreamState.IDLE:
                    break
                self._progress.record(
                    'reset',
                    'info',
                    f'waiting for idle: livestream state {status.describe()} (poll {attempts})',
                )
                await self.sleep(1)
        self._progress.record('reset', 'ok', f'livestream reset to idle (polls={attempts})')
        self.console.ok('livestream reset to idle')

    async def _join_wifi(self, wanted: str | None, attempts: int = 3) -> None:
        for attempt in range(1, attempts + 1):
            self._progress.record('wifi', 'info', f'scanning for Wi-Fi networks (attempt {attempt}/{attempts})')
            entries = await self.camera.scan_networks()
            self._progress.record('wifi', 'info', f'scan complete: {len(entries)} network(s) found')
            ssid = pick_ssid(entries, wanted, self.console)
            entry = next((item for item in entries if item.ssid == ssid), None)
            if entry is not None:
                detail = (
                    f'configured={str(entry.configured).lower()}, '
                    f'associated={str(entry.associated).lower()}, '
                    f'bars={entry.bars}, mhz={entry.mhz}'
                )
            else:
                detail = 'requested, not in scan results'
            self._progress.record('wifi', 'info', f'picked SSID {ssid!r} ({detail})')
            if any(item.ssid == ssid and item.associated for item in entries):
                self._progress.record('wifi', 'ok', f'camera already associated with {ssid!r}; skipping join')
                self.console.ok(f'camera already associated with {ssid!r}; skipping join')
                return
            self._progress.record(
                'wifi',
                'info',
                f'joining provisioned network {ssid!r} (attempt {attempt}/{attempts})',
            )
            try:
                await self.camera.connect_wifi(ssid)
                self._progress.record('wifi', 'ok', f'camera joined {ssid!r} (attempt {attempt}/{attempts})')
                return
            except GoProError as exc:
                if attempt == attempts:
                    self._progress.record('wifi', 'warn', f'{exc}; giving up after {attempts} attempt(s)')
                    raise
                message = f'{exc}; retrying ({attempt}/{attempts - 1})…'
                self._progress.record('wifi', 'warn', f'{exc}; retrying in 3s ({attempt}/{attempts - 1})')
                self.console.info(message)
                await self.sleep(3)

    async def _await_ready(self, timeout: float) -> None:
        'Wait for the config -> ready transition that follows set-livestream from idle.'
        self._progress.record('ready', 'info', f'waiting up to {timeout:g}s for livestream ready')
        try:
            await self.camera.await_livestream_state(LivestreamState.READY, timeout)
        except TimeoutError:
            self._progress.record(
                'ready',
                'warn',
                f'no ready notification within {timeout:g}s; re-checking livestream status',
            )
            status = await self.camera.livestream_status(register=False)
            if status.state != LivestreamState.READY:
                raise GoProError(
                    f'livestream never became ready ({status.describe()}): is the camera on Wi-Fi?',
                ) from None
            self._progress.record('ready', 'ok', f'livestream ready ({status.describe()})')
            return
        self._progress.record('ready', 'ok', 'livestream ready')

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
        mode = 'local URL, RTMP peer check required' if local else 'remote URL, RTMP peer check not needed'
        self._progress.record('confirm', 'info', f'waiting for stream confirmation (timeout {timeout:g}s, {mode})')
        poll = 0
        async with asyncio.timeout(timeout):
            while True:
                await self.sleep(1)
                poll += 1
                status = await self.camera.livestream_status(register=False)
                if status.is_failed:
                    detail = f'poll {poll}: state={status.state_name}, error={status.error_name}'
                    self._progress.record('confirm', 'info', f'{detail} -> failed')
                    raise GoProError(f'livestream failed: {status.describe()}')
                encoding: int | None = None
                encoding_checked = False
                if status.state != LivestreamState.STREAMING and not encode:
                    encoding = (await self.camera.query_statuses((StatusId.ENCODING,))).get(StatusId.ENCODING)
                    encoding_checked = True
                details = [f'poll={poll}', f'state={status.state_name}']
                if status.error:
                    details.append(f'error={status.error_name}')
                if encoding_checked:
                    details.append(f'encoding={encoding if encoding is not None else "unknown"}')
                if encoding_checked and encoding:
                    details.append('SD-card recording detected')
                    self._progress.record('confirm', 'warn', ', '.join(details))
                    await self.camera.shutter(False)
                    self._progress.record('confirm', 'info', 'shutter off after SD-card recording')
                    raise GoProError('shutter started an SD-card recording, not the livestream; stopped it')
                if local:
                    peers = self.host.rtmp_peers()
                    peers_text = ', '.join(peers) if peers else 'none'
                else:
                    peers = []
                    peers_text = 'not checked (remote URL)'
                details.append(f'peers={peers_text}')
                if status.state == LivestreamState.STREAMING and (peers or not local):
                    via = f' (RTMP connection from {", ".join(peers)})' if peers else ''
                    message = f'livestream state: {status.describe()}{via}'
                    self._progress.record('confirm', 'ok', f'{message}; {", ".join(details)}')
                    self.console.ok(message)
                    return
                self._progress.record('confirm', 'info', ', '.join(details))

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
