'Tests for structured progress reporting during StreamController.start().'

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable

import pytest

from gopro_live.console import NullConsole
from gopro_live.errors import GoProError
from gopro_live.models import CameraStatus, LivestreamConfig, LivestreamStatus, WifiNetwork
from gopro_live.protocol import (
    SCAN_FLAG_CONFIGURED,
    LivestreamState,
    ScanFlags,
    StatusId,
)
from gopro_live.stream import StreamController, StreamOptions

IDLE = LivestreamStatus(LivestreamState.IDLE)
STREAMING = LivestreamStatus(LivestreamState.STREAMING)
READY = LivestreamStatus(LivestreamState.READY)
CONFIG = LivestreamStatus(LivestreamState.CONFIG)

EVENT_KEYS = {'seq', 'at', 'elapsed_ms', 'level', 'step', 'message'}
LEVELS = {'info', 'ok', 'warn', 'error'}


class FakeCamera:
    def __init__(
        self,
        statuses: Iterable[LivestreamStatus] = (),
        *,
        default_status: LivestreamStatus = IDLE,
    ) -> None:
        self.statuses: deque[LivestreamStatus] = deque(statuses)
        self.default_status = default_status
        self.shutter_calls: list[bool] = []
        self.shutter_statuses: deque[int] = deque()
        self.networks: list[WifiNetwork] = []
        self.connect_calls: list[str] = []
        self.connect_failures = 0
        self.ensure_video_mode_calls = 0
        self.configs: list[LivestreamConfig] = []
        self.await_ready_error: Exception | None = None
        self.status_values: dict[int, int] = {}

    async def livestream_status(self, register: bool = False) -> LivestreamStatus:
        if self.statuses:
            return self.statuses.popleft()
        return self.default_status

    async def await_livestream_state(self, wanted: int, timeout: float) -> LivestreamStatus:
        if self.await_ready_error is not None:
            raise self.await_ready_error
        return LivestreamStatus(int(wanted), 0)

    async def shutter(self, on: bool) -> int:
        self.shutter_calls.append(on)
        if self.shutter_statuses:
            return self.shutter_statuses.popleft()
        return 0

    async def release_network(self) -> None:
        return None

    async def scan_networks(self) -> list[WifiNetwork]:
        return list(self.networks)

    async def connect_wifi(self, ssid: str) -> None:
        self.connect_calls.append(ssid)
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise GoProError(f'join {ssid!r} failed')

    async def ensure_video_mode(self) -> None:
        self.ensure_video_mode_calls += 1

    async def configure_livestream(self, config: LivestreamConfig) -> None:
        self.configs.append(config)

    async def query_statuses(self, ids: Iterable[int] = ()) -> dict[int, int]:
        requested = tuple(int(ident) for ident in ids)
        if not requested:
            return dict(self.status_values)
        return {ident: self.status_values[ident] for ident in requested if ident in self.status_values}

    async def keep_alive(self) -> None:
        return None

    async def status_snapshot(self) -> CameraStatus:
        return CameraStatus()


class FakeHost:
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

    def ip(self) -> str:
        if self.ip_error:
            raise GoProError('no local IP')
        return self._ip

    def rtmp_peers(self) -> list[str]:
        if self.peer_sequences:
            if len(self.peer_sequences) > 1:
                return self.peer_sequences.popleft()
            return list(self.peer_sequences[0])
        return list(self.peers)


class FakeSleep:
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
    return StreamController(camera, actual_host, NullConsole(), sleep=actual_sleep), actual_host, actual_sleep


def test_progress_snapshot_default_shape_before_start() -> None:
    controller, _, _ = make_controller(FakeCamera())

    assert controller.progress_snapshot() == {
        'running': False,
        'ok': None,
        'url': None,
        'started_at': None,
        'finished_at': None,
        'elapsed_ms': 0,
        'current_step': None,
        'current_message': None,
        'events': [],
    }


async def test_successful_start_records_ordered_fine_grained_progress() -> None:
    camera = FakeCamera([IDLE, STREAMING])
    camera.networks = [WifiNetwork('HomeWiFi', 4, 5180, SCAN_FLAG_CONFIGURED)]
    host = FakeHost(peers=['192.168.1.99'])
    controller, _, _ = make_controller(camera, host=host)
    url = 'rtmp://stream.example.com/live/gopro'
    options = StreamOptions(
        url=url,
        resolution='1080',
        lens='linear',
        encode=True,
        min_bitrate=1500,
        max_bitrate=5000,
        start_bitrate=2500,
    )

    result = await controller.start(options)
    assert result == url

    snapshot = controller.progress_snapshot()
    assert snapshot['running'] is False
    assert snapshot['ok'] is True
    assert snapshot['url'] == url
    assert isinstance(snapshot['started_at'], float)
    assert isinstance(snapshot['finished_at'], float)
    assert snapshot['finished_at'] >= snapshot['started_at']
    assert isinstance(snapshot['elapsed_ms'], int)
    assert snapshot['elapsed_ms'] >= 0
    assert snapshot['current_step'] == 'done'
    assert snapshot['current_message'] == f'streaming to {url}'

    events = snapshot['events']
    assert isinstance(events, list) and events
    assert [event['seq'] for event in events] == list(range(1, len(events) + 1))
    for event in events:
        assert set(event) == EVENT_KEYS
        assert isinstance(event['at'], float)
        assert isinstance(event['elapsed_ms'], int) and event['elapsed_ms'] >= 0
        assert event['level'] in LEVELS
        assert event['step'] and event['message']

    steps = [str(event['step']) for event in events]
    order = ['request', 'state', 'wifi', 'video_mode', 'configure', 'ready', 'shutter', 'confirm', 'done']
    positions = [steps.index(step) for step in order]
    assert positions == sorted(positions)
    assert events[0]['step'] == 'request'
    assert events[-1]['step'] == 'done'
    assert events[-1]['level'] == 'ok'
    assert events[-1]['message'] == f'streaming to {url}'

    request_message = str(events[0]['message'])
    for token in (
        url,
        'resolution=1080',
        'window=12',
        'lens=linear',
        'encode=true',
        'min_bitrate=1500',
        'max_bitrate=5000',
        'start_bitrate=2500',
        'skip_wifi=false',
    ):
        assert token in request_message

    wifi_messages = ' | '.join(str(event['message']) for event in events if event['step'] == 'wifi')
    for token in (
        'scanning for Wi-Fi networks',
        'scan complete',
        'picked SSID',
        'configured=true',
        'associated=false',
        'joining provisioned network',
        'camera joined',
    ):
        assert token in wifi_messages

    assert any(event['step'] == 'video_mode' and event['level'] == 'ok' for event in events)
    configure_messages = [str(event['message']) for event in events if event['step'] == 'configure']
    assert any(
        'window=12' in message and 'lens=linear' in message and 'encode=true' in message
        for message in configure_messages
    )
    assert any('configured' in message for message in configure_messages)
    assert any(event['step'] == 'ready' and event['level'] == 'ok' for event in events)
    shutter_messages = [str(event['message']) for event in events if event['step'] == 'shutter']
    assert any('2s' in message for message in shutter_messages)
    assert any('shutter on accepted' in message for message in shutter_messages)
    confirm_messages = [str(event['message']) for event in events if event['step'] == 'confirm']
    assert any('state=streaming' in message and 'peers=not checked' in message for message in confirm_messages)
    assert any(event['step'] == 'confirm' and event['level'] == 'ok' for event in events)


async def test_progress_snapshot_returns_copy_and_survives_completion() -> None:
    camera = FakeCamera([IDLE, STREAMING])
    controller, _, _ = make_controller(camera)
    url = 'rtmp://stream.example.com/live/gopro'
    await controller.start(StreamOptions(url=url, skip_wifi=True))

    first = controller.progress_snapshot()
    events = first['events']
    assert isinstance(events, list) and events
    original_count = len(events)
    events[0]['message'] = 'tampered'
    events.append({'seq': 999, 'at': 0.0, 'elapsed_ms': 0, 'level': 'info', 'step': 'x', 'message': 'x'})

    second = controller.progress_snapshot()
    assert len(second['events']) == original_count
    assert second['events'][0]['message'] != 'tampered'
    assert second['running'] is False
    assert second['ok'] is True
    assert second['current_step'] == 'done'


async def test_confirm_loop_records_every_tick_with_encoding_and_peers() -> None:
    camera = FakeCamera([IDLE, READY, STREAMING])
    camera.status_values = {int(StatusId.ENCODING): 0}
    host = FakeHost(peer_sequences=[[], ['192.168.1.99']])
    controller, _, _ = make_controller(camera, host=host)

    await controller.start(StreamOptions(skip_wifi=True, wait=5))

    events = controller.progress_snapshot()['events']
    assert isinstance(events, list)
    assert any(event['step'] == 'wifi' and 'skipped' in str(event['message']) for event in events)
    confirm_events = [event for event in events if event['step'] == 'confirm']
    ticks = [event for event in confirm_events if 'poll=' in str(event['message'])]
    assert len(ticks) == 2

    first_tick = ticks[0]['message']
    assert 'state=ready' in str(first_tick)
    assert 'encoding=0' in str(first_tick)
    assert 'peers=none' in str(first_tick)
    assert ticks[0]['level'] == 'info'

    second_tick = ticks[1]['message']
    assert 'state=streaming' in str(second_tick)
    assert 'peers=192.168.1.99' in str(second_tick)
    assert 'RTMP connection from 192.168.1.99' in str(second_tick)
    assert ticks[1]['level'] == 'ok'


async def test_shutter_rejection_records_error_event_and_finalizes() -> None:
    camera = FakeCamera([IDLE])
    camera.shutter_statuses.append(1)
    controller, _, _ = make_controller(camera)

    with pytest.raises(GoProError, match='shutter on rejected'):
        await controller.start(StreamOptions(url='rtmp://stream.example.com/live/gopro', skip_wifi=True))

    snapshot = controller.progress_snapshot()
    assert snapshot['running'] is False
    assert snapshot['ok'] is False
    assert isinstance(snapshot['finished_at'], float)
    assert snapshot['finished_at'] >= snapshot['started_at']
    events = snapshot['events']
    assert isinstance(events, list) and events
    last = events[-1]
    assert last['level'] == 'error'
    assert last['step'] == 'shutter'
    assert 'shutter on rejected' in str(last['message'])
    assert snapshot['current_step'] == 'shutter'
    assert 'shutter on rejected' in str(snapshot['current_message'])


async def test_confirm_timeout_records_ticks_and_error_and_turns_shutter_off() -> None:
    camera = FakeCamera([IDLE], default_status=READY)
    camera.status_values = {int(StatusId.ENCODING): 0}
    sleep = FakeSleep(scale=0.01)
    controller, _, _ = make_controller(camera, sleep=sleep)

    with pytest.raises(GoProError, match='no stream within'):
        await controller.start(
            StreamOptions(
                url='rtmp://stream.example.com/live/gopro',
                skip_wifi=True,
                wait=0.05,
            ),
        )

    assert camera.shutter_calls == [True, False]
    snapshot = controller.progress_snapshot()
    assert snapshot['running'] is False
    assert snapshot['ok'] is False
    events = snapshot['events']
    assert isinstance(events, list)
    ticks = [
        event
        for event in events
        if event['step'] == 'confirm' and 'poll=' in str(event['message'])
    ]
    assert ticks
    assert all('state=ready' in str(event['message']) for event in ticks)
    assert all('encoding=0' in str(event['message']) for event in ticks)
    assert all('peers=not checked (remote URL)' in str(event['message']) for event in ticks)
    assert any(
        event['step'] == 'confirm' and event['level'] == 'warn' and 'turning shutter off' in str(event['message'])
        for event in events
    )
    last = events[-1]
    assert last['level'] == 'error'
    assert last['step'] == 'confirm'
    assert 'no stream within' in str(last['message'])


async def test_wifi_retries_record_attempts_warnings_and_joined() -> None:
    camera = FakeCamera([IDLE, STREAMING])
    camera.networks = [WifiNetwork('HomeWiFi', 4, 5180, SCAN_FLAG_CONFIGURED)]
    camera.connect_failures = 2
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)

    await controller.start(StreamOptions(url='rtmp://stream.example.com/live/gopro'))

    assert camera.connect_calls == ['HomeWiFi', 'HomeWiFi', 'HomeWiFi']
    assert sleep.delays == [3, 3, 2, 1]
    events = controller.progress_snapshot()['events']
    assert isinstance(events, list)
    wifi_events = [event for event in events if event['step'] == 'wifi']
    messages = [str(event['message']) for event in wifi_events]
    assert any('attempt 1/3' in message for message in messages)
    assert any('attempt 2/3' in message for message in messages)
    assert any('attempt 3/3' in message for message in messages)
    warnings = [event for event in wifi_events if event['level'] == 'warn']
    assert len(warnings) == 2
    assert all('retrying' in str(event['message']) and '3s' in str(event['message']) for event in warnings)
    assert any(event['level'] == 'ok' and 'camera joined' in str(event['message']) for event in wifi_events)


async def test_already_associated_wifi_records_skip_event() -> None:
    camera = FakeCamera([IDLE, STREAMING])
    camera.networks = [WifiNetwork('HomeWiFi', 5, 5180, SCAN_FLAG_CONFIGURED | int(ScanFlags.ASSOCIATED))]
    controller, _, _ = make_controller(camera)

    await controller.start(StreamOptions(url='rtmp://stream.example.com/live/gopro'))

    assert camera.connect_calls == []
    events = controller.progress_snapshot()['events']
    assert isinstance(events, list)
    assert any(
        event['step'] == 'wifi' and event['level'] == 'ok' and 'already associated' in str(event['message'])
        for event in events
    )


async def test_wifi_exhaustion_records_warning_and_error_without_later_steps() -> None:
    camera = FakeCamera([IDLE])
    camera.networks = [WifiNetwork('HomeWiFi', 4, 5180, SCAN_FLAG_CONFIGURED)]
    camera.connect_failures = 3
    controller, _, _ = make_controller(camera)

    with pytest.raises(GoProError, match='join'):
        await controller.start(StreamOptions(url='rtmp://stream.example.com/live/gopro'))

    assert camera.ensure_video_mode_calls == 0
    assert camera.configs == []
    snapshot = controller.progress_snapshot()
    assert snapshot['running'] is False
    assert snapshot['ok'] is False
    events = snapshot['events']
    assert isinstance(events, list)
    assert not any(event['step'] == 'video_mode' for event in events)
    wifi_events = [event for event in events if event['step'] == 'wifi']
    assert any(event['level'] == 'warn' and 'giving up' in str(event['message']) for event in wifi_events)
    last = events[-1]
    assert last['level'] == 'error'
    assert last['step'] == 'wifi'
    assert 'join' in str(last['message'])


async def test_reset_path_records_steps_and_idle_polls() -> None:
    camera = FakeCamera([STREAMING, CONFIG, IDLE, STREAMING])
    sleep = FakeSleep()
    controller, _, _ = make_controller(camera, sleep=sleep)
    url = 'rtmp://stream.example.com/live/gopro'

    await controller.start(StreamOptions(url=url, skip_wifi=True))

    assert camera.shutter_calls == [False, True]
    assert sleep.delays == [2, 1, 2, 1]
    events = controller.progress_snapshot()['events']
    assert isinstance(events, list)
    state_warnings = [
        event for event in events if event['step'] == 'state' and event['level'] == 'warn'
    ]
    assert len(state_warnings) == 1
    assert 'streaming' in str(state_warnings[0]['message'])
    assert 'not idle' in str(state_warnings[0]['message'])

    reset_events = [event for event in events if event['step'] == 'reset']
    messages = [str(event['message']) for event in reset_events]
    assert any('already streaming' in message and 'stopping' in message for message in messages)
    assert any('shutter off' in message and '2s' in message for message in messages)
    assert any('releasing Wi-Fi' in message for message in messages)
    assert any('waiting for idle' in message and 'poll 1' in message for message in messages)
    assert any(event['level'] == 'ok' and 'reset to idle' in str(event['message']) for event in reset_events)


async def test_ready_timeout_fallback_records_warning_and_ready() -> None:
    camera = FakeCamera([IDLE, READY, STREAMING])
    camera.await_ready_error = TimeoutError('no ready notification')
    controller, _, _ = make_controller(camera)

    await controller.start(StreamOptions(url='rtmp://stream.example.com/live/gopro', skip_wifi=True))

    events = controller.progress_snapshot()['events']
    assert isinstance(events, list)
    ready_events = [event for event in events if event['step'] == 'ready']
    assert any(
        event['level'] == 'warn' and 're-checking livestream status' in str(event['message'])
        for event in ready_events
    )
    assert any(
        event['level'] == 'ok' and 'livestream ready' in str(event['message'])
        for event in ready_events
    )


async def test_second_start_resets_previous_progress() -> None:
    camera = FakeCamera([IDLE])
    camera.shutter_statuses.append(1)
    controller, _, _ = make_controller(camera)
    url = 'rtmp://stream.example.com/live/gopro'

    with pytest.raises(GoProError, match='shutter on rejected'):
        await controller.start(StreamOptions(url=url, skip_wifi=True))
    assert controller.progress_snapshot()['ok'] is False

    camera.statuses.extend([IDLE, STREAMING])
    camera.shutter_statuses.clear()
    await controller.start(StreamOptions(url=url, skip_wifi=True))

    snapshot = controller.progress_snapshot()
    assert snapshot['running'] is False
    assert snapshot['ok'] is True
    events = snapshot['events']
    assert isinstance(events, list) and events
    assert events[0]['step'] == 'request'
    assert events[0]['seq'] == 1
    assert events[-1]['step'] == 'done'
    assert all(event['level'] != 'error' for event in events)
    assert [event['seq'] for event in events] == list(range(1, len(events) + 1))
