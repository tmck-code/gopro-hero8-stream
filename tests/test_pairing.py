'Tests for PairingController and RecordingConsole.'

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from gopro_live.console import Console, NullConsole, RecordingConsole
from gopro_live.pairing import PairingController

EVENT_KEYS = {'seq', 'at', 'elapsed_ms', 'level', 'message'}
LEVELS = {'info', 'ok', 'warn', 'error', 'print', 'tx', 'rx'}


class FakeCameraLink:
    def __init__(self, *, connected: bool = False) -> None:
        self.connected = connected
        self.ever = connected
        self.connect_calls = 0
        self.gate = asyncio.Event()
        self.started = asyncio.Event()
        self.failure: Exception | None = None

    def is_connected(self) -> bool:
        return self.connected

    def ever_connected(self) -> bool:
        return self.ever

    async def connect(self) -> None:
        self.connect_calls += 1
        self.started.set()
        await self.gate.wait()
        if self.failure is not None:
            raise self.failure
        self.connected = True
        self.ever = True


class SpyConsole(NullConsole):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, object]] = []

    def info(self, msg: str) -> None:
        self.calls.append(('info', msg))

    def ok(self, msg: str) -> None:
        self.calls.append(('ok', msg))

    def warn(self, msg: str) -> None:
        self.calls.append(('warn', msg))

    def error(self, msg: str) -> None:
        self.calls.append(('error', msg))

    def print(self, msg: str) -> None:
        self.calls.append(('print', msg))

    def tx(self, uuid: str, payload: bytes) -> None:
        self.calls.append(('tx', (uuid, payload)))

    def rx(self, uuid: str, msg: bytes) -> None:
        self.calls.append(('rx', (uuid, msg)))


async def wait_for(predicate: Callable[[], bool], timeout: float = 1.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError('timed out waiting for condition')
        await asyncio.sleep(0)


def test_idle_snapshot_has_exact_default_shape() -> None:
    async def connect() -> None:
        return None

    controller = PairingController(connect, lambda: False)

    result = controller.snapshot()
    expected = {
        'status': 'idle',
        'running': False,
        'connected': False,
        'ever_connected': False,
        'error': None,
        'started_at': None,
        'finished_at': None,
        'elapsed_ms': 0,
        'events': [],
    }
    assert result == expected


async def test_start_returns_pairing_snapshot_and_success_finishes_connected() -> None:
    fake = FakeCameraLink()
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)

    result = controller.start()
    assert result['status'] == 'pairing'
    assert result['running'] is True
    assert result['connected'] is False
    assert result['ever_connected'] is False
    assert result['error'] is None
    assert isinstance(result['started_at'], float)
    assert result['finished_at'] is None
    assert isinstance(result['elapsed_ms'], int) and result['elapsed_ms'] >= 0
    events = result['events']
    assert [event['level'] for event in events] == ['info', 'info']
    assert [event['message'] for event in events] == [
        'Using Bluetooth adapter: system default',
        'Scanning for a GoPro camera…',
    ]
    assert [event['seq'] for event in events] == [1, 2]

    await wait_for(lambda: fake.connect_calls == 1)
    fake.gate.set()
    await wait_for(lambda: not controller.snapshot()['running'])
    result = controller.snapshot()
    assert result['status'] == 'connected'
    assert result['running'] is False
    assert result['connected'] is True
    assert result['ever_connected'] is True
    assert result['error'] is None
    assert isinstance(result['started_at'], float)
    assert isinstance(result['finished_at'], float)
    assert result['finished_at'] >= result['started_at']
    assert isinstance(result['elapsed_ms'], int) and result['elapsed_ms'] >= 0
    events = result['events']
    assert events
    for event in events:
        assert set(event) == EVENT_KEYS
        assert isinstance(event['at'], float)
        assert isinstance(event['elapsed_ms'], int) and event['elapsed_ms'] >= 0
        assert event['level'] in LEVELS
        assert isinstance(event['message'], str)
    assert [event['seq'] for event in events] == list(range(1, len(events) + 1))
    last = events[-1]
    assert last['level'] == 'ok'
    assert last['message'] == 'Pairing complete'


async def test_start_uses_custom_adapter_description() -> None:
    fake = FakeCameraLink()
    controller = PairingController(
        fake.connect,
        fake.is_connected,
        ever_connected=fake.ever_connected,
        describe_adapter=lambda: 'hci0 (usb)',
    )

    result = controller.start()
    messages = [event['message'] for event in result['events']]
    assert messages == [
        'Using Bluetooth adapter: hci0 (usb)',
        'Scanning for a GoPro camera…',
    ]

    fake.gate.set()
    await wait_for(lambda: not controller.snapshot()['running'])


async def test_start_ignored_when_already_connected() -> None:
    fake = FakeCameraLink(connected=True)
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)

    result = controller.start()
    assert result['status'] == 'connected'
    assert result['running'] is False
    assert result['events'] == []
    assert fake.connect_calls == 0


async def test_failure_records_error_and_retry_clears_previous_events() -> None:
    fake = FakeCameraLink()
    fake.failure = RuntimeError('camera not found')
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)

    controller.start()
    await wait_for(lambda: fake.connect_calls == 1)
    fake.gate.set()
    await wait_for(lambda: not controller.snapshot()['running'])
    result = controller.snapshot()
    assert result['status'] == 'error'
    assert result['running'] is False
    assert result['connected'] is False
    assert result['error'] == 'camera not found'
    assert isinstance(result['finished_at'], float)
    events = result['events']
    assert events[-1]['level'] == 'error'
    assert events[-1]['message'] == 'camera not found'

    fake.failure = None
    fake.gate.clear()
    fake.started.clear()
    second = controller.start()
    assert second['status'] == 'pairing'
    assert second['error'] is None
    assert second['finished_at'] is None
    assert [event['message'] for event in second['events']] == [
        'Using Bluetooth adapter: system default',
        'Scanning for a GoPro camera…',
    ]
    assert [event['seq'] for event in second['events']] == [1, 2]
    await wait_for(lambda: fake.connect_calls == 2)
    fake.gate.set()
    await wait_for(lambda: not controller.snapshot()['running'])
    result = controller.snapshot()
    assert result['status'] == 'connected'
    assert result['error'] is None
    events = result['events']
    assert all(event['level'] != 'error' for event in events)
    assert [event['seq'] for event in events] == list(range(1, len(events) + 1))


async def test_failure_with_blank_message_uses_exception_type_name() -> None:
    fake = FakeCameraLink()
    fake.failure = ValueError()
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)

    controller.start()
    await wait_for(lambda: fake.connect_calls == 1)
    fake.gate.set()
    await wait_for(lambda: not controller.snapshot()['running'])
    result = controller.snapshot()
    assert result['status'] == 'error'
    assert result['error'] == 'ValueError'


async def test_cancel_records_warning_and_stops_pairing() -> None:
    fake = FakeCameraLink()
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)
    controller.start()
    await wait_for(lambda: fake.started.is_set())

    result = await controller.cancel()
    assert result['status'] == 'idle'
    assert result['running'] is False
    assert result['connected'] is False
    assert result['error'] is None
    assert isinstance(result['finished_at'], float)
    events = result['events']
    assert events[-1]['level'] == 'warn'
    assert events[-1]['message'] == 'Pairing cancelled'


async def test_cancel_before_task_starts_still_records_warning() -> None:
    fake = FakeCameraLink()
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)
    controller.start()

    result = await controller.cancel()
    assert result['status'] == 'idle'
    assert result['running'] is False
    assert result['connected'] is False
    assert isinstance(result['finished_at'], float)
    warnings = [event for event in result['events'] if event['level'] == 'warn']
    assert [event['message'] for event in warnings] == ['Pairing cancelled']


async def test_cancel_without_active_pairing_leaves_snapshot_unchanged() -> None:
    fake = FakeCameraLink()
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)
    before = controller.snapshot()

    result = await controller.cancel()
    assert result == before


async def test_duplicate_start_while_running_is_ignored() -> None:
    fake = FakeCameraLink()
    controller = PairingController(fake.connect, fake.is_connected, ever_connected=fake.ever_connected)
    first = controller.start()
    await wait_for(lambda: fake.started.is_set())

    result = controller.start()
    assert result['status'] == 'pairing'
    assert result['running'] is True
    assert result['started_at'] == first['started_at']
    assert result['events'] == first['events']
    assert fake.connect_calls == 1

    fake.gate.set()
    await wait_for(lambda: not controller.snapshot()['running'])


async def test_controller_records_console_logs_emitted_by_connect() -> None:
    fake = FakeCameraLink()
    started = asyncio.Event()
    controller: PairingController

    async def connect() -> None:
        controller.console.info('found GoPro (rssi -40), connecting…')
        controller.console.warn('pairing mode advised')
        started.set()
        await fake.gate.wait()
        fake.connected = True
        fake.ever = True
        controller.console.ok('BLE connected')

    controller = PairingController(connect, fake.is_connected, ever_connected=fake.ever_connected)
    controller.start()
    await wait_for(started.is_set)
    fake.gate.set()
    await wait_for(lambda: not controller.snapshot()['running'])

    result = controller.snapshot()
    events = result['events']
    assert [(event['level'], event['message']) for event in events] == [
        ('info', 'Using Bluetooth adapter: system default'),
        ('info', 'Scanning for a GoPro camera…'),
        ('info', 'found GoPro (rssi -40), connecting…'),
        ('warn', 'pairing mode advised'),
        ('ok', 'BLE connected'),
        ('ok', 'Pairing complete'),
    ]
    assert [event['seq'] for event in events] == list(range(1, len(events) + 1))


def test_recording_console_forwards_raw_events_and_delegates_to_base() -> None:
    base = SpyConsole()
    recorded: list[tuple[str, str]] = []
    console = RecordingConsole(base, lambda level, message: recorded.append((level, message)))
    assert console.verbose is False

    uuid = '12345678-1234-1234-1234-123456789abc'
    console.info('found camera')
    console.ok('BLE connected')
    console.warn('slow')
    console.error('boom')
    console.print('plain')
    console.tx(uuid, bytes([0xAA, 0xBB]))
    console.rx(uuid, bytes([0x01]))

    assert recorded == [
        ('info', 'found camera'),
        ('ok', 'BLE connected'),
        ('warn', 'slow'),
        ('error', 'boom'),
        ('print', 'plain'),
    ]
    assert base.calls == [
        ('info', 'found camera'),
        ('ok', 'BLE connected'),
        ('warn', 'slow'),
        ('error', 'boom'),
        ('print', 'plain'),
        ('tx', (uuid, bytes([0xAA, 0xBB]))),
        ('rx', (uuid, bytes([0x01]))),
    ]

    base.verbose = True
    assert console.verbose is True
    console.tx(uuid, bytes([0xAA, 0xBB]))
    console.rx(uuid, bytes([0x01]))
    assert recorded[-2:] == [
        ('tx', '5678 aa bb'),
        ('rx', '5678 01'),
    ]


def test_recording_console_suppresses_callback_errors() -> None:
    base = SpyConsole()

    def fail(level: str, message: str) -> None:
        raise RuntimeError('sink broke')

    console = RecordingConsole(base, fail)
    console.info('hello')
    assert base.calls == [('info', 'hello')]


def test_recording_console_records_messages_without_console_formatting(
    capsys: pytest.CaptureFixture[str],
) -> None:
    base = Console(verbose=True, color=True)
    recorded: list[tuple[str, str]] = []
    console = RecordingConsole(base, lambda level, message: recorded.append((level, message)))

    uuid = '12345678-1234-1234-1234-123456789abc'
    console.info('plain info')
    console.ok('plain ok')
    console.warn('plain warn')
    console.error('plain error')
    console.print('plain print')
    console.tx(uuid, bytes([0xAA]))
    console.rx(uuid, bytes([0xBB]))

    assert recorded == [
        ('info', 'plain info'),
        ('ok', 'plain ok'),
        ('warn', 'plain warn'),
        ('error', 'plain error'),
        ('print', 'plain print'),
        ('tx', '5678 aa'),
        ('rx', '5678 bb'),
    ]
    assert all('\x1b' not in message for _, message in recorded)
    captured = capsys.readouterr()
    assert '\x1b[2m' in captured.out
    assert '\x1b[32m' in captured.out
    assert '\x1b[33m' in captured.out
    assert '\x1b[31m' in captured.err
