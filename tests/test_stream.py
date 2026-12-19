'Behavior tests for livestream orchestration over camera and host seams.'

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable

import pytest

from gopro_live.console import NullConsole
from gopro_live.errors import GoProError
from gopro_live.models import CameraStatus, LivestreamConfig, LivestreamStatus, WifiNetwork
from gopro_live.protocol import (
    CMD_STATUS_NAMES,
    LENSES,
    RTMP_PORT,
    SCAN_FLAG_ASSOCIATED,
    SCAN_FLAG_CONFIGURED,
    WINDOW_SIZES,
    LivestreamState,
    StatusId,
)
from gopro_live.stream import StreamController, StreamOptions, pick_ssid

IDLE_STATUS = LivestreamStatus(LivestreamState.IDLE)


class FakeCamera:
    'Scriptable StreamCamera implementation recording every interaction.'

    def __init__(
        self,
        statuses: Iterable[LivestreamStatus] = (),
        *,
        default_status: LivestreamStatus = IDLE_STATUS,
    ) -> None:
        self.statuses: deque[LivestreamStatus] = deque(statuses)
        self.default_status = default_status
        self.calls: list[str] = []
        self.livestream_registers: list[bool] = []
        self.shutter_calls: list[bool] = []
        self.shutter_statuses: deque[int] = deque()
        self.shutter_error: Exception | None = None
        self.networks: list[WifiNetwork] = []
        self.scan_calls = 0
        self.connect_calls: list[str] = []
        self.connect_failures = 0
        self.ensure_video_mode_calls = 0
        self.configs: list[LivestreamConfig] = []
        self.await_ready_calls: list[tuple[int, float]] = []
        self.await_ready_error: Exception | None = None
        self.status_values: dict[int, int] = {}
        self.query_calls: list[tuple[int, ...]] = []
        self.keep_alive_calls = 0
        self.snapshot = CameraStatus()
        self.snapshot_calls = 0
        self.release_calls = 0

    async def livestream_status(self, register: bool = False) -> LivestreamStatus:
        self.calls.append('livestream_status')
        self.livestream_registers.append(register)
        if self.statuses:
            return self.statuses.popleft()
        return self.default_status

    async def await_livestream_state(self, wanted: int, timeout: float) -> LivestreamStatus:
        self.calls.append('await_livestream_state')
        self.await_ready_calls.append((int(wanted), timeout))
        if self.await_ready_error is not None:
            raise self.await_ready_error
        return LivestreamStatus(int(wanted), 0)

    async def shutter(self, on: bool) -> int:
        self.calls.append(f'shutter({on})')
        self.shutter_calls.append(on)
        if self.shutter_error is not None:
            raise self.shutter_error
        if self.shutter_statuses:
            return self.shutter_statuses.popleft()
        return 0

    async def release_network(self) -> None:
        self.calls.append('release_network')
        self.release_calls += 1

    async def scan_networks(self) -> list[WifiNetwork]:
        self.calls.append('scan_networks')
        self.scan_calls += 1
        return list(self.networks)

    async def connect_wifi(self, ssid: str) -> None:
        self.calls.append(f'connect_wifi({ssid})')
        self.connect_calls.append(ssid)
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise GoProError(f'join {ssid!r} failed')

    async def ensure_video_mode(self) -> None:
        self.calls.append('ensure_video_mode')
        self.ensure_video_mode_calls += 1

    async def configure_livestream(self, config: LivestreamConfig) -> None:
        self.calls.append('configure_livestream')
        self.configs.append(config)

    async def query_statuses(self, ids: Iterable[int] = ()) -> dict[int, int]:
        requested = tuple(int(ident) for ident in ids)
        self.query_calls.append(requested)
        if not requested:
            return dict(self.status_values)
        return {ident: self.status_values[ident] for ident in requested if ident in self.status_values}

    async def keep_alive(self) -> None:
        self.calls.append('keep_alive')
        self.keep_alive_calls += 1

    async def status_snapshot(self) -> CameraStatus:
        self.calls.append('status_snapshot')
        self.snapshot_calls += 1
        return self.snapshot


class FakeHost:
    'Scriptable Host implementation with optional changing peer lists.'

    def __init__(
        self,
        ip: str = '192.168.1.50',
        peers: Iterable[str] = (),
        *,
        peer_sequences: Iterable[Iterable[str]] | None = None,
        ip_error: bool = False,
    ) -> None:
        self._ip = ip
        self.peers = list(peers)
        self.peer_sequences: deque[list[str]] | None = (
            deque([list(sequence) for sequence in peer_sequences]) if peer_sequences is not None else None
        )
        self.ip_error = ip_error
        self.ip_calls = 0
        self.peer_calls = 0

    def ip(self) -> str:
        self.ip_calls += 1
        if self.ip_error:
            raise GoProError('no local IP')
        return self._ip

    def rtmp_peers(self) -> list[str]:
        self.peer_calls += 1
        if self.peer_sequences:
            if len(self.peer_sequences) > 1:
                return self.peer_sequences.popleft()
            return list(self.peer_sequences[0])
        return list(self.peers)


class FakeSleep:
    'Records requested delays and optionally scales them to real waits.'

    def __init__(self, scale: float = 0.0) -> None:
        self.delays: list[float] = []
        self.scale = scale

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        if self.scale:
            await asyncio.sleep(delay * self.scale)
        else:
            await asyncio.sleep(0)


def make_controller(
    camera: FakeCamera,
    *,
    host: FakeHost | None = None,
    sleep: FakeSleep | None = None,
) -> tuple[StreamController, FakeHost, FakeSleep]:
    actual_host = host if host is not None else FakeHost(peers=['192.168.1.99'])
    actual_sleep = sleep if sleep is not None else FakeSleep()
    controller = StreamController(camera, actual_host, NullConsole(), sleep=actual_sleep)
    return controller, actual_host, actual_sleep


@pytest.mark.asyncio
async def test_start_happy_path_resolves_url_configures_and_confirms_streaming() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    camera.networks = [WifiNetwork('HomeWiFi', 4, 5180, SCAN_FLAG_CONFIGURED)]
    host = FakeHost(peers=['192.168.1.99'])
    sleep = FakeSleep()
    controller = StreamController(camera, host, NullConsole(), sleep=sleep)
    options = StreamOptions(
        resolution='1080',
        lens='linear',
        encode=True,
        min_bitrate=1500,
        max_bitrate=5000,
        start_bitrate=2500,
    )

    url = await controller.start(options)

    assert url == f'rtmp://192.168.1.50:{RTMP_PORT}/live/gopro'
    assert camera.livestream_registers == [True, False]
    assert camera.scan_calls == 1
    assert camera.connect_calls == ['HomeWiFi']
    assert camera.ensure_video_mode_calls == 1
    assert camera.configs == [
        LivestreamConfig(
            url=url,
            window=WINDOW_SIZES['1080'],
            lens=LENSES['linear'],
            encode=True,
            min_bitrate=1500,
            max_bitrate=5000,
            start_bitrate=2500,
        ),
    ]
    assert camera.await_ready_calls == [(int(LivestreamState.READY), 30)]
    assert camera.shutter_calls == [True]
    assert camera.release_calls == 0
    assert camera.query_calls == []
    assert sleep.delays == [2, 1]
    assert host.peer_calls >= 1


@pytest.mark.asyncio
async def test_start_resets_streaming_livestream_before_configuring() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.STREAMING),
            LivestreamStatus(LivestreamState.CONFIG),
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)
    url = 'rtmp://stream.example.com/live/gopro'

    assert await controller.start(StreamOptions(skip_wifi=True, url=url)) == url

    assert camera.release_calls == 1
    assert camera.shutter_calls == [False, True]
    assert sleep.delays == [2, 1, 2, 1]
    assert camera.scan_calls == 0
    assert camera.configs[0].url == url
    assert camera.configs[0].window == WINDOW_SIZES['720']
    assert camera.configs[0].lens is None
    assert (
        camera.configs[0].min_bitrate,
        camera.configs[0].max_bitrate,
        camera.configs[0].start_bitrate,
    ) == (1000, 4000, 2000)


@pytest.mark.asyncio
async def test_start_resets_ready_livestream_without_shutter_off() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.READY),
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)
    url = 'rtmp://stream.example.com/live/gopro'

    assert await controller.start(StreamOptions(skip_wifi=True, url=url)) == url

    assert camera.shutter_calls == [True]
    assert camera.release_calls == 1
    assert sleep.delays == [2, 1]
    assert camera.scan_calls == 0


@pytest.mark.asyncio
async def test_start_joins_wifi_with_retries() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    camera.networks = [WifiNetwork('HomeWiFi', 3, 5180, SCAN_FLAG_CONFIGURED)]
    camera.connect_failures = 2
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)
    url = 'rtmp://stream.example.com/live/gopro'

    assert await controller.start(StreamOptions(url=url)) == url

    assert camera.scan_calls == 3
    assert camera.connect_calls == ['HomeWiFi', 'HomeWiFi', 'HomeWiFi']
    assert sleep.delays == [3, 3, 2, 1]


@pytest.mark.asyncio
async def test_start_raises_after_wifi_join_retries_exhausted() -> None:
    camera = FakeCamera([LivestreamStatus(LivestreamState.IDLE)])
    camera.networks = [WifiNetwork('HomeWiFi', 3, 5180, SCAN_FLAG_CONFIGURED)]
    camera.connect_failures = 5
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)

    with pytest.raises(GoProError, match='join'):
        await controller.start(StreamOptions(url='rtmp://stream.example.com/live/gopro'))

    assert camera.connect_calls == ['HomeWiFi', 'HomeWiFi', 'HomeWiFi']
    assert sleep.delays == [3, 3]
    assert camera.ensure_video_mode_calls == 0
    assert camera.configs == []


@pytest.mark.asyncio
async def test_start_skips_wifi_join_when_already_associated() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    flags = SCAN_FLAG_CONFIGURED | SCAN_FLAG_ASSOCIATED
    camera.networks = [WifiNetwork('HomeWiFi', 5, 5180, flags)]
    controller, _, _ = make_controller(camera)

    await controller.start(StreamOptions(url='rtmp://stream.example.com/live/gopro'))

    assert camera.scan_calls == 1
    assert camera.connect_calls == []


def test_pick_ssid_prefers_wanted_then_associated_then_bars() -> None:
    entries = [
        WifiNetwork('Cafe', 5, 5180, 0),
        WifiNetwork('Home2', 2, 5180, SCAN_FLAG_CONFIGURED),
        WifiNetwork('Home1', 2, 2412, SCAN_FLAG_CONFIGURED | SCAN_FLAG_ASSOCIATED),
        WifiNetwork('Home0', 1, 2412, SCAN_FLAG_CONFIGURED | SCAN_FLAG_ASSOCIATED),
    ]
    assert pick_ssid(entries, 'Explicit', NullConsole()) == 'Explicit'
    assert pick_ssid([], 'Explicit', NullConsole()) == 'Explicit'
    assert pick_ssid(entries, None, NullConsole()) == 'Home1'

    no_associated = [
        WifiNetwork('Low', 2, 5180, SCAN_FLAG_CONFIGURED),
        WifiNetwork('High', 4, 2412, SCAN_FLAG_CONFIGURED),
        WifiNetwork('Open', 5, 2412, 0),
    ]
    assert pick_ssid(no_associated, None, NullConsole()) == 'High'


def test_pick_ssid_raises_when_no_configured_network() -> None:
    entries = [WifiNetwork('Cafe', 5, 5180, 0)]
    with pytest.raises(GoProError, match='no provisioned network in range') as excinfo:
        pick_ssid(entries, None, NullConsole())
    assert '--ssid' in str(excinfo.value)


@pytest.mark.asyncio
async def test_start_detects_sd_card_recording_and_turns_shutter_off() -> None:
    camera = FakeCamera(
        [LivestreamStatus(LivestreamState.IDLE)],
        default_status=LivestreamStatus(LivestreamState.IDLE),
    )
    camera.status_values = {int(StatusId.ENCODING): 1}
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)

    with pytest.raises(GoProError, match='SD-card recording'):
        await controller.start(
            StreamOptions(skip_wifi=True, url='rtmp://stream.example.com/live/gopro'),
        )

    assert camera.shutter_calls[0] is True
    assert False in camera.shutter_calls[1:]
    assert all(call is False for call in camera.shutter_calls[1:])
    assert camera.query_calls == [(int(StatusId.ENCODING),)]
    assert sleep.delays == [2, 1]


@pytest.mark.asyncio
async def test_start_times_out_without_stream_and_turns_shutter_off() -> None:
    camera = FakeCamera(
        [LivestreamStatus(LivestreamState.IDLE)],
        default_status=LivestreamStatus(LivestreamState.READY),
    )
    camera.status_values = {int(StatusId.ENCODING): 0}
    sleep = FakeSleep(scale=0.01)
    controller, _, _ = make_controller(camera, sleep=sleep)
    options = StreamOptions(skip_wifi=True, url='rtmp://stream.example.com/live/gopro', wait=0.05)

    with pytest.raises(GoProError) as excinfo:
        await controller.start(options)

    message = str(excinfo.value)
    assert 'no stream within 0.05s' in message
    assert 'is a listener running on rtmp://stream.example.com/live/gopro?' in message
    assert 'shutter off' in message
    assert camera.shutter_calls == [True, False]
    assert sleep.delays[0] == 2
    assert all(delay == 1 for delay in sleep.delays[1:])


@pytest.mark.asyncio
async def test_start_confirm_raises_when_livestream_fails_and_turns_shutter_off() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.FAILED, 2),
        ],
    )
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)

    with pytest.raises(GoProError, match='livestream failed: failed, error: create stream'):
        await controller.start(StreamOptions(skip_wifi=True, url='rtmp://stream.example.com/live/gopro'))

    assert camera.shutter_calls == [True, False]


@pytest.mark.asyncio
async def test_start_shutter_on_rejection_raises() -> None:
    camera = FakeCamera([LivestreamStatus(LivestreamState.IDLE)])
    camera.shutter_statuses.append(1)
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)

    with pytest.raises(GoProError) as excinfo:
        await controller.start(
            StreamOptions(skip_wifi=True, url='rtmp://stream.example.com/live/gopro'),
        )

    assert str(excinfo.value) == f'shutter on rejected: {CMD_STATUS_NAMES[1]}'
    assert camera.shutter_calls == [True]
    assert sleep.delays == [2]


@pytest.mark.asyncio
async def test_start_ready_timeout_rechecks_status_and_proceeds_when_ready() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.READY),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    camera.await_ready_error = TimeoutError('no ready notification')
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)
    url = 'rtmp://stream.example.com/live/gopro'

    assert await controller.start(StreamOptions(skip_wifi=True, url=url)) == url

    assert camera.livestream_registers == [True, False, False]
    assert camera.shutter_calls == [True]


@pytest.mark.asyncio
async def test_start_ready_timeout_raises_when_still_not_ready() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.CONFIG),
        ],
    )
    camera.await_ready_error = TimeoutError('no ready notification')
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)

    with pytest.raises(GoProError, match='livestream never became ready') as excinfo:
        await controller.start(StreamOptions(skip_wifi=True, url='rtmp://stream.example.com/live/gopro'))

    assert 'is the camera on Wi-Fi?' in str(excinfo.value)
    assert camera.shutter_calls == []


@pytest.mark.asyncio
async def test_start_remote_url_skips_rtmp_peer_check() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    host = FakeHost(ip_error=True, peers=[])
    controller, _, _ = make_controller(camera, host=host)
    url = 'rtmp://stream.example.com/live/gopro'

    assert await controller.start(StreamOptions(skip_wifi=True, url=url)) == url

    assert host.peer_calls == 0
    assert host.ip_calls == 1
    assert camera.shutter_calls == [True]


@pytest.mark.asyncio
async def test_start_local_url_requires_rtmp_peer() -> None:
    camera = FakeCamera(
        [LivestreamStatus(LivestreamState.IDLE)],
        default_status=LivestreamStatus(LivestreamState.STREAMING),
    )
    host = FakeHost(peers=[])
    sleep = FakeSleep(scale=0.01)
    controller, _, _ = make_controller(camera, host=host, sleep=sleep)

    with pytest.raises(GoProError, match='no stream within'):
        await controller.start(StreamOptions(skip_wifi=True, wait=0.05))

    assert host.peer_calls > 0
    assert camera.shutter_calls == [True, False]


@pytest.mark.asyncio
async def test_start_local_url_succeeds_once_rtmp_peer_connects() -> None:
    camera = FakeCamera(
        [
            LivestreamStatus(LivestreamState.IDLE),
            LivestreamStatus(LivestreamState.STREAMING),
            LivestreamStatus(LivestreamState.STREAMING),
        ],
    )
    host = FakeHost(peer_sequences=[[], ['192.168.1.99']])
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, host=host, sleep=sleep)

    url = await controller.start(StreamOptions(skip_wifi=True))

    assert url == f'rtmp://192.168.1.50:{RTMP_PORT}/live/gopro'
    assert host.peer_calls == 2
    assert camera.shutter_calls == [True]
    assert sleep.delays == [2, 1, 1]


@pytest.mark.asyncio
async def test_stop_turns_shutter_off_and_returns_snapshot() -> None:
    camera = FakeCamera()
    snapshot = CameraStatus(encoding=0, livestream=LivestreamStatus(LivestreamState.IDLE))
    camera.snapshot = snapshot
    controller, _, _ = make_controller(camera)

    assert await controller.stop() is snapshot

    assert camera.shutter_calls == [False]
    assert camera.snapshot_calls == 1


@pytest.mark.asyncio
async def test_stop_accepts_shutter_status_2_and_unknown_encoding() -> None:
    camera = FakeCamera()
    camera.shutter_statuses.append(2)
    camera.snapshot = CameraStatus(encoding=-1, livestream=LivestreamStatus(LivestreamState.IDLE))
    controller, _, _ = make_controller(camera)

    assert await controller.stop() == camera.snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize(('shutter_status', 'encoding'), [(0, 1), (1, 0)])
async def test_stop_raises_when_shutter_rejected_or_still_encoding(
    shutter_status: int,
    encoding: int,
) -> None:
    camera = FakeCamera()
    camera.shutter_statuses.append(shutter_status)
    camera.snapshot = CameraStatus(encoding=encoding, livestream=LivestreamStatus(LivestreamState.STREAMING))
    controller, _, _ = make_controller(camera)

    with pytest.raises(GoProError) as excinfo:
        await controller.stop()

    assert str(excinfo.value) == f'camera still encoding (shutter off status {shutter_status})'


@pytest.mark.asyncio
async def test_status_returns_camera_snapshot() -> None:
    camera = FakeCamera()
    snapshot = CameraStatus(battery=10)
    camera.snapshot = snapshot
    controller, _, _ = make_controller(camera)

    assert await controller.status() is snapshot


@pytest.mark.asyncio
async def test_release_turns_shutter_off_and_releases_network() -> None:
    camera = FakeCamera()
    controller, _, _ = make_controller(camera)

    await controller.release()

    assert camera.shutter_calls == [False]
    assert camera.release_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [GoProError('no reply'), TimeoutError('timeout')])
async def test_release_tolerates_shutter_failure(error: Exception) -> None:
    camera = FakeCamera()
    camera.shutter_error = error
    controller, _, _ = make_controller(camera)

    await controller.release()

    assert camera.shutter_calls == [False]
    assert camera.release_calls == 1


@pytest.mark.asyncio
async def test_hold_sends_keepalives_and_cancellation_stops_shutter() -> None:
    camera = FakeCamera()
    delays: list[float] = []

    async def hold_sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) > 2:
            await asyncio.Event().wait()

    controller = StreamController(camera, FakeHost(), NullConsole(), sleep=hold_sleep)
    task = asyncio.create_task(controller.hold())
    for _ in range(100):
        if camera.keep_alive_calls >= 2:
            break
        await asyncio.sleep(0)

    assert camera.keep_alive_calls == 2
    assert not task.done()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert delays == [3, 3, 3]
    assert camera.shutter_calls == [False]
