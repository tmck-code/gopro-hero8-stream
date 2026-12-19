'Tests for BleakLink disconnect handling and CameraSupervisor reconnect lifecycle.'

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest
from bleak.exc import BleakError

from gopro_live.ble import BleakLink
from gopro_live.console import NullConsole
from gopro_live.errors import CameraUnavailable
from gopro_live.models import CameraStatus, LivestreamConfig, LivestreamStatus, WifiNetwork
from gopro_live.protocol import CMD_REQ, CMD_RSP, frame
from gopro_live.session import CameraSupervisor


class RecordingConsole(NullConsole):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[tuple[str, str]] = []

    def info(self, msg: str) -> None:
        self.lines.append(('info', msg))

    def ok(self, msg: str) -> None:
        self.lines.append(('ok', msg))

    def warn(self, msg: str) -> None:
        self.lines.append(('warn', msg))

    def error(self, msg: str) -> None:
        self.lines.append(('error', msg))

    def print(self, msg: str) -> None:
        self.lines.append(('print', msg))

    def by_level(self, level: str) -> list[str]:
        return [msg for kind, msg in self.lines if kind == level]


class LinkConsole(NullConsole):
    def __init__(self) -> None:
        super().__init__()
        self.tx_lines: list[tuple[str, bytes]] = []
        self.rx_lines: list[tuple[str, bytes]] = []

    def tx(self, uuid: str, payload: bytes) -> None:
        self.tx_lines.append((uuid, payload))

    def rx(self, uuid: str, msg: bytes) -> None:
        self.rx_lines.append((uuid, msg))


class FakeBleakClient:
    def __init__(
        self,
        connected: bool = True,
        *,
        write_error: BaseException | None = None,
        notify_error: BaseException | None = None,
    ) -> None:
        self.is_connected = connected
        self.write_error = write_error
        self.notify_error = notify_error
        self.notifications: list[tuple[str, Callable[[Any, bytearray], None]]] = []
        self.writes: list[tuple[str, bytes, bool]] = []

    async def start_notify(self, uuid: str, handler: Callable[[Any, bytearray], None]) -> None:
        if self.notify_error is not None:
            raise self.notify_error
        self.notifications.append((uuid, handler))

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        if self.write_error is not None:
            raise self.write_error
        self.writes.append((uuid, bytes(data), response))


class FakeCamera:
    def __init__(self, name: str = 'camera') -> None:
        self.name = name
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.fail: BaseException | None = None
        self.fail_method: str | None = None
        self.behavior: Callable[[str], Awaitable[None]] | None = None

    async def _record(self, method: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((method, args, kwargs))
        if self.behavior is not None:
            await self.behavior(method)
        if self.fail is not None and (self.fail_method is None or self.fail_method == method):
            raise self.fail

    async def scan_networks(self) -> list[WifiNetwork]:
        await self._record('scan_networks')
        return [WifiNetwork('home', 3, 5180, 0x02)]

    async def connect_wifi(self, ssid: str) -> None:
        await self._record('connect_wifi', ssid)

    async def livestream_status(self, register: bool = False) -> LivestreamStatus:
        await self._record('livestream_status', register)
        return LivestreamStatus(0)

    async def await_livestream_state(self, wanted: int, timeout: float) -> LivestreamStatus:
        await self._record('await_livestream_state', wanted, timeout)
        return LivestreamStatus(wanted)

    async def release_network(self) -> None:
        await self._record('release_network')

    async def configure_livestream(self, config: LivestreamConfig) -> None:
        await self._record('configure_livestream', config)

    async def ensure_video_mode(self) -> None:
        await self._record('ensure_video_mode')

    async def shutter(self, on: bool) -> int:
        await self._record('shutter', on)
        return 0

    async def keep_alive(self) -> None:
        await self._record('keep_alive')

    async def sleep(self) -> None:
        await self._record('sleep')

    async def query_statuses(self, ids: tuple[int, ...] = (70,)) -> dict[int, int]:
        await self._record('query_statuses', ids)
        return {70: 90}

    async def query_settings(self, ids: tuple[int, ...] = ()) -> dict[int, int]:
        await self._record('query_settings', ids)
        return {114: 1}

    async def set_setting(self, ident: int, value: int) -> int:
        await self._record('set_setting', ident, value)
        return 0

    async def update_setting(self, ident: int, value: int) -> int:
        await self._record('update_setting', ident, value)
        return value

    async def capabilities(self, ids: tuple[int, ...]) -> dict[int, list[int]]:
        await self._record('capabilities', ids)
        return {114: [0, 1]}

    async def status_snapshot(self) -> CameraStatus:
        await self._record('status_snapshot')
        return CameraStatus(battery=90, livestream=LivestreamStatus(0))

    async def settings_json(self) -> bytes:
        await self._record('settings_json')
        return b'{}'


class FakeConnection:
    def __init__(self, camera: FakeCamera, events: list[tuple[str, str]]) -> None:
        self.camera = camera
        self.events = events
        self.exited = False

    async def __aenter__(self) -> FakeCamera:
        self.events.append(('enter', self.camera.name))
        return self.camera

    async def __aexit__(self, *exc: object) -> bool:
        self.exited = True
        self.events.append(('exit', self.camera.name))
        return False


Outcome = FakeCamera | BaseException | Callable[[], AbstractAsyncContextManager[FakeCamera]]


class FakeFactory:
    def __init__(self, outcomes: list[Outcome], events: list[tuple[str, str]]) -> None:
        self.outcomes = outcomes
        self.events = events
        self.calls = 0
        self.connections: list[FakeConnection] = []

    def __call__(self) -> AbstractAsyncContextManager[FakeCamera]:
        index = min(self.calls, len(self.outcomes) - 1)
        self.calls += 1
        outcome = self.outcomes[index]
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome()
        connection = FakeConnection(outcome, self.events)
        self.connections.append(connection)
        return connection


async def _wait_until(predicate: Callable[[], bool], timeout: float = 1.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError('condition was not met in time')
        await asyncio.sleep(0.001)


async def test_supervisor_initial_connect_and_delegates_all_methods() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    camera = FakeCamera('one')
    factory = FakeFactory([camera], events)
    config = LivestreamConfig('rtmp://example/live', 7, None, False, 1000, 4000, 2000)

    async with CameraSupervisor(factory, console, retry_delay=0.01) as supervisor:
        assert factory.calls == 1
        assert events == [('enter', 'one')]

        assert await supervisor.scan_networks() == [WifiNetwork('home', 3, 5180, 0x02)]
        await supervisor.connect_wifi('home')
        assert await supervisor.livestream_status(register=True) == LivestreamStatus(0)
        assert (await supervisor.await_livestream_state(2, 5.0)).state == 2
        await supervisor.release_network()
        await supervisor.configure_livestream(config)
        await supervisor.ensure_video_mode()
        assert await supervisor.shutter(True) == 0
        await supervisor.keep_alive()
        await supervisor.sleep()
        assert await supervisor.query_statuses((70,)) == {70: 90}
        assert await supervisor.query_statuses() == {70: 90}
        assert await supervisor.query_settings((114,)) == {114: 1}
        assert await supervisor.query_settings() == {114: 1}
        assert await supervisor.set_setting(114, 1) == 0
        assert await supervisor.update_setting(114, 1) == 1
        assert await supervisor.capabilities((114,)) == {114: [0, 1]}
        assert (await supervisor.status_snapshot()).battery == 90
        assert await supervisor.settings_json() == b'{}'

    assert events == [('enter', 'one'), ('exit', 'one')]
    assert factory.connections[0].exited
    called = [name for name, _, _ in camera.calls]
    assert called == [
        'scan_networks',
        'connect_wifi',
        'livestream_status',
        'await_livestream_state',
        'release_network',
        'configure_livestream',
        'ensure_video_mode',
        'shutter',
        'keep_alive',
        'sleep',
        'query_statuses',
        'query_statuses',
        'query_settings',
        'query_settings',
        'set_setting',
        'update_setting',
        'capabilities',
        'status_snapshot',
        'settings_json',
    ]
    assert ('livestream_status', (True,), {}) in camera.calls
    assert ('configure_livestream', (config,), {}) in camera.calls


async def test_disconnect_drops_camera_schedules_reconnect_and_fails_fast() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    first.fail = CameraUnavailable('link lost')
    first.fail_method = 'status_snapshot'
    second = FakeCamera('two')
    factory = FakeFactory([first, second], events)

    async with CameraSupervisor(factory, console, retry_delay=0.05) as supervisor:
        with pytest.raises(CameraUnavailable) as excinfo:
            await supervisor.status_snapshot()
        assert str(excinfo.value) == 'camera disconnected; reconnecting…'
        assert factory.connections[0].exited
        assert console.by_level('warn') == ['BLE connection lost; reconnecting…']
        reconnect_task = supervisor._reconnect_task
        assert reconnect_task is not None and not reconnect_task.done()

        with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
            await supervisor.livestream_status()
        assert factory.calls == 1
        assert supervisor._reconnect_task is reconnect_task
        assert console.by_level('warn') == ['BLE connection lost; reconnecting…']

        await _wait_until(lambda: supervisor._camera is second)
        assert factory.calls == 2
        assert factory.connections[1].exited is False
        assert console.by_level('ok') == ['BLE reconnected']
        assert (await supervisor.status_snapshot()).battery == 90
        assert any(call[0] == 'status_snapshot' for call in second.calls)

    assert factory.connections[1].exited
    assert supervisor._reconnect_task is None
    assert supervisor._camera is None


async def test_reconnect_factory_failures_retry_until_success() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    first.fail = CameraUnavailable('link lost')
    first.fail_method = 'status_snapshot'
    second = FakeCamera('two')
    factory = FakeFactory([first, OSError('no camera'), RuntimeError('still offline'), second], events)

    async with CameraSupervisor(factory, console, retry_delay=0.005) as supervisor:
        with pytest.raises(CameraUnavailable):
            await supervisor.status_snapshot()
        await _wait_until(lambda: supervisor._camera is second)
        assert factory.calls == 4
        warnings = console.by_level('warn')
        assert warnings == [
            'BLE connection lost; reconnecting…',
            'BLE reconnect failed: no camera; retrying…',
            'BLE reconnect failed: still offline; retrying…',
        ]
        assert console.by_level('ok') == ['BLE reconnected']
        assert (await supervisor.status_snapshot()).battery == 90


async def test_exit_cancels_reconnect_and_is_idempotent() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    first.fail = CameraUnavailable('link lost')
    first.fail_method = 'status_snapshot'
    factory = FakeFactory([first], events)
    supervisor = CameraSupervisor(factory, console, retry_delay=10.0)
    await supervisor.__aenter__()
    with pytest.raises(CameraUnavailable):
        await supervisor.status_snapshot()
    reconnect_task = supervisor._reconnect_task
    assert reconnect_task is not None and not reconnect_task.done()

    await supervisor.__aexit__(None, None, None)
    assert reconnect_task.done()
    assert supervisor._reconnect_task is None
    assert factory.connections[0].exited

    calls = factory.calls
    with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
        await supervisor.status_snapshot()
    assert factory.calls == calls
    assert supervisor._reconnect_task is None
    await supervisor.__aexit__(None, None, None)


async def test_exit_cancels_inflight_reconnect_attempt() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    first.fail = CameraUnavailable('link lost')
    first.fail_method = 'status_snapshot'
    entered = asyncio.Event()

    class SlowConnection:
        async def __aenter__(self) -> FakeCamera:
            entered.set()
            await asyncio.Future()
            raise AssertionError('unreachable')

        async def __aexit__(self, *exc: object) -> bool:
            return False

    factory = FakeFactory([first, lambda: SlowConnection()], events)
    supervisor = CameraSupervisor(factory, console, retry_delay=0.001)
    await supervisor.__aenter__()
    with pytest.raises(CameraUnavailable):
        await supervisor.status_snapshot()
    await asyncio.wait_for(entered.wait(), 1.0)
    reconnect_task = supervisor._reconnect_task
    assert reconnect_task is not None

    await supervisor.__aexit__(None, None, None)
    assert reconnect_task.cancelled()
    assert supervisor._reconnect_task is None
    assert supervisor._camera is None


async def test_concurrent_disconnect_errors_do_not_duplicate_reconnect() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    second = FakeCamera('two')
    arrived = 0
    both_arrived = asyncio.Event()
    release = asyncio.Event()

    async def behavior(method: str) -> None:
        nonlocal arrived
        if method != 'status_snapshot':
            return
        arrived += 1
        if arrived == 2:
            both_arrived.set()
        await release.wait()
        raise CameraUnavailable('link lost')

    first.behavior = behavior
    factory = FakeFactory([first, second], events)

    async with CameraSupervisor(factory, console, retry_delay=0.05) as supervisor:
        one = asyncio.create_task(supervisor.status_snapshot())
        two = asyncio.create_task(supervisor.status_snapshot())
        await asyncio.wait_for(both_arrived.wait(), 1.0)
        release.set()
        results = await asyncio.gather(one, two, return_exceptions=True)
        assert all(isinstance(result, CameraUnavailable) for result in results)
        assert all(str(result) == 'camera disconnected; reconnecting…' for result in results)
        assert factory.connections[0].exited
        assert console.by_level('warn') == ['BLE connection lost; reconnecting…']
        assert factory.calls == 1
        assert supervisor._reconnect_task is not None

        await _wait_until(lambda: supervisor._camera is second)
        assert factory.calls == 2
        assert console.by_level('ok') == ['BLE reconnected']
        assert (await supervisor.status_snapshot()).battery == 90

    assert factory.connections[1].exited


async def test_reconnect_closes_old_connection_and_uses_new_camera() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    second = FakeCamera('two')
    factory = FakeFactory([first, second], events)

    async with CameraSupervisor(factory, console, retry_delay=10.0) as supervisor:
        assert (await supervisor.status_snapshot()).battery == 90
        await supervisor.reconnect()
        await _wait_until(lambda: supervisor._camera is second)
        assert events == [('enter', 'one'), ('exit', 'one'), ('enter', 'two')]
        assert factory.connections[0].exited
        assert factory.connections[1].exited is False
        assert factory.calls == 2
        assert console.by_level('warn') == []
        assert console.by_level('ok') == ['BLE reconnected']

        calls_before = len(first.calls)
        assert (await supervisor.status_snapshot()).battery == 90
        assert len(first.calls) == calls_before
        assert any(call[0] == 'status_snapshot' for call in second.calls)
        assert supervisor.ever_connected is True

    assert factory.connections[1].exited
    assert supervisor._camera is None
    assert supervisor._reconnect_task is None


async def test_reconnect_retries_and_logs_failures() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    second = FakeCamera('two')
    factory = FakeFactory([first, OSError('no adapter'), RuntimeError('still offline'), second], events)

    async with CameraSupervisor(factory, console, retry_delay=0.005) as supervisor:
        await supervisor.reconnect()
        await _wait_until(lambda: supervisor._camera is second)
        assert factory.calls == 4
        assert console.by_level('warn') == [
            'BLE reconnect failed: no adapter; retrying…',
            'BLE reconnect failed: still offline; retrying…',
        ]
        assert console.by_level('ok') == ['BLE reconnected']
        assert (await supervisor.status_snapshot()).battery == 90

    assert factory.connections[0].exited
    assert factory.connections[1].exited


async def test_reconnect_when_closed_is_noop() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    factory = FakeFactory([first], events)
    supervisor = CameraSupervisor(factory, console, retry_delay=0.01)
    await supervisor.__aenter__()
    await supervisor.__aexit__(None, None, None)

    calls = factory.calls
    tasks_before = asyncio.all_tasks()
    await supervisor.reconnect()
    assert factory.calls == calls
    assert supervisor._camera is None
    assert supervisor._stack is None
    assert supervisor._reconnect_task is None
    assert asyncio.all_tasks() == tasks_before


async def test_reconnect_without_current_camera_supersedes_pending_retry() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    first.fail = CameraUnavailable('link lost')
    first.fail_method = 'status_snapshot'
    second = FakeCamera('two')
    factory = FakeFactory([first, second], events)

    async with CameraSupervisor(factory, console, retry_delay=10.0) as supervisor:
        with pytest.raises(CameraUnavailable):
            await supervisor.status_snapshot()
        assert supervisor._camera is None
        pending = supervisor._reconnect_task
        assert pending is not None and not pending.done()

        await supervisor.reconnect()
        await _wait_until(lambda: supervisor._camera is second)
        assert pending.done()
        assert factory.calls == 2
        await _wait_until(lambda: supervisor._reconnect_task is None)
        assert (await supervisor.status_snapshot()).battery == 90

    assert factory.connections[1].exited


async def test_reconnect_supersedes_inflight_reconnect_attempt_without_duplicates() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    first.fail = CameraUnavailable('link lost')
    first.fail_method = 'status_snapshot'
    second = FakeCamera('two')
    entered = asyncio.Event()

    class SlowConnection:
        async def __aenter__(self) -> FakeCamera:
            entered.set()
            await asyncio.Future()
            raise AssertionError('unreachable')

        async def __aexit__(self, *exc: object) -> bool:
            return False

    factory = FakeFactory([first, lambda: SlowConnection(), second], events)
    async with CameraSupervisor(factory, console, retry_delay=0.001) as supervisor:
        with pytest.raises(CameraUnavailable):
            await supervisor.status_snapshot()
        await asyncio.wait_for(entered.wait(), 1.0)
        inflight = supervisor._reconnect_task
        assert inflight is not None

        await supervisor.reconnect()
        assert inflight.done()
        await _wait_until(lambda: supervisor._camera is second)
        assert factory.calls == 3
        assert len(factory.connections) == 2
        assert (await supervisor.status_snapshot()).battery == 90
        assert console.by_level('ok') == ['BLE reconnected']
        assert supervisor._reconnect_task is None

    assert factory.connections[0].exited
    assert factory.connections[1].exited


class GatedConnection:
    def __init__(self, camera: FakeCamera, entered: asyncio.Event, gate: asyncio.Event) -> None:
        self.camera = camera
        self.entered = entered
        self.gate = gate
        self.exited = False

    async def __aenter__(self) -> FakeCamera:
        self.entered.set()
        await self.gate.wait()
        return self.camera

    async def __aexit__(self, *exc: object) -> bool:
        self.exited = True
        return False


async def test_enter_without_connect_on_enter_skips_connection() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    factory = FakeFactory([FakeCamera('one')], events)
    supervisor = CameraSupervisor(factory, console, retry_delay=0.01, connect_on_enter=False)
    tasks_before = asyncio.all_tasks()

    async with supervisor:
        assert supervisor.connected is False
        assert supervisor.ever_connected is False
        assert factory.calls == 0
        assert supervisor._camera is None
        assert supervisor._stack is None
        assert supervisor._reconnect_task is None
        assert asyncio.all_tasks() == tasks_before

    assert supervisor._closed is True
    assert supervisor.connected is False
    assert supervisor.ever_connected is False
    assert factory.calls == 0
    assert supervisor._reconnect_task is None
    assert events == []


async def test_explicit_connect_installs_camera_and_repeated_connect_is_noop() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    camera = FakeCamera('one')
    factory = FakeFactory([camera], events)

    async with CameraSupervisor(factory, console, connect_on_enter=False) as supervisor:
        assert supervisor.connected is False
        await supervisor.connect()
        assert supervisor.connected is True
        assert supervisor.ever_connected is True
        assert factory.calls == 1
        assert supervisor._reconnect_task is None
        assert (await supervisor.status_snapshot()).battery == 90
        assert ('status_snapshot', (), {}) in camera.calls

        await supervisor.connect()
        assert factory.calls == 1
        assert supervisor.connected is True
        assert factory.connections[0].exited is False
        assert events == [('enter', 'one')]

    assert factory.connections[0].exited


async def test_explicit_connect_failure_raises_and_retry_succeeds() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    camera = FakeCamera('one')
    factory = FakeFactory([OSError('no camera'), camera], events)

    async with CameraSupervisor(factory, console, retry_delay=0.01, connect_on_enter=False) as supervisor:
        with pytest.raises(OSError, match='no camera'):
            await supervisor.connect()
        assert supervisor.connected is False
        assert supervisor.ever_connected is False
        assert factory.calls == 1
        assert factory.connections == []
        assert supervisor._reconnect_task is None

        tasks_before = asyncio.all_tasks()
        await asyncio.sleep(0.03)
        assert factory.calls == 1
        assert supervisor._reconnect_task is None
        assert asyncio.all_tasks() == tasks_before

        await supervisor.connect()
        assert supervisor.connected is True
        assert supervisor.ever_connected is True
        assert factory.calls == 2
        assert factory.connections[0].exited is False
        assert (await supervisor.status_snapshot()).battery == 90

    assert factory.connections[0].exited


async def test_cancelled_explicit_connect_closes_opened_stack() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    camera = FakeCamera('one')
    lock_ref: list[asyncio.Lock] = []

    class LockHoldingConnection(FakeConnection):
        def __init__(self, cam: FakeCamera) -> None:
            super().__init__(cam, events)
            self.locked = asyncio.Event()

        async def __aenter__(self) -> FakeCamera:
            result = await super().__aenter__()
            await lock_ref[0].acquire()
            self.locked.set()
            return result

    connections: list[LockHoldingConnection] = []

    def make() -> LockHoldingConnection:
        connection = LockHoldingConnection(camera)
        connections.append(connection)
        return connection

    factory = FakeFactory([make, camera], events)
    supervisor = CameraSupervisor(factory, console, connect_on_enter=False)
    lock_ref.append(supervisor._lock)

    async with supervisor:
        task = asyncio.create_task(supervisor.connect())
        await _wait_until(lambda: bool(connections))
        await asyncio.wait_for(connections[0].locked.wait(), 1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        supervisor._lock.release()

        assert connections[0].exited
        assert supervisor.connected is False
        assert supervisor.ever_connected is False
        assert supervisor._camera is None
        assert supervisor._stack is None
        assert supervisor._connecting is False

        await supervisor.connect()
        assert supervisor.connected is True
        assert supervisor.ever_connected is True
        assert factory.calls == 2

    assert factory.connections[0].exited


async def test_connect_after_close_raises_camera_unavailable() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    factory = FakeFactory([FakeCamera('one')], events)
    supervisor = CameraSupervisor(factory, console, connect_on_enter=False)

    async with supervisor:
        pass

    with pytest.raises(CameraUnavailable, match='camera supervisor is closed'):
        await supervisor.connect()
    assert factory.calls == 0
    assert supervisor.connected is False
    assert supervisor.ever_connected is False


async def test_exit_during_explicit_connect_discards_opened_connection() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    camera = FakeCamera('one')
    entered = asyncio.Event()
    gate = asyncio.Event()
    made: list[GatedConnection] = []

    def make() -> GatedConnection:
        connection = GatedConnection(camera, entered, gate)
        made.append(connection)
        return connection

    factory = FakeFactory([make], events)
    supervisor = CameraSupervisor(factory, console, connect_on_enter=False)
    await supervisor.__aenter__()
    task = asyncio.create_task(supervisor.connect())
    await asyncio.wait_for(entered.wait(), 1.0)

    await supervisor.__aexit__(None, None, None)
    assert supervisor._closed is True
    gate.set()

    with pytest.raises(CameraUnavailable, match='camera supervisor is closed'):
        await task
    assert made[0].exited
    assert supervisor.connected is False
    assert supervisor.ever_connected is False
    assert supervisor._camera is None
    assert supervisor._stack is None
    assert supervisor._connecting is False


async def test_concurrent_explicit_connect_raises_in_progress() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    camera = FakeCamera('one')
    entered = asyncio.Event()
    gate = asyncio.Event()
    made: list[GatedConnection] = []

    def make() -> GatedConnection:
        connection = GatedConnection(camera, entered, gate)
        made.append(connection)
        return connection

    factory = FakeFactory([make], events)
    async with CameraSupervisor(factory, console, connect_on_enter=False) as supervisor:
        first = asyncio.create_task(supervisor.connect())
        await asyncio.wait_for(entered.wait(), 1.0)
        with pytest.raises(CameraUnavailable, match='camera connection already in progress'):
            await supervisor.connect()
        assert factory.calls == 1

        gate.set()
        await first
        assert supervisor.connected is True
        assert supervisor.ever_connected is True
        assert supervisor._connecting is False

    assert made[0].exited


async def test_connect_while_reconnect_task_pending_raises_in_progress() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    first = FakeCamera('one')
    first.fail = CameraUnavailable('link lost')
    first.fail_method = 'status_snapshot'
    second = FakeCamera('two')
    factory = FakeFactory([first, second], events)

    async with CameraSupervisor(factory, console, retry_delay=10.0) as supervisor:
        with pytest.raises(CameraUnavailable):
            await supervisor.status_snapshot()
        pending = supervisor._reconnect_task
        assert pending is not None and not pending.done()

        with pytest.raises(CameraUnavailable, match='camera connection already in progress'):
            await supervisor.connect()
        assert factory.calls == 1
        assert supervisor.connected is False
        assert supervisor.ever_connected is True

    assert pending.done()
    assert supervisor._reconnect_task is None


async def test_call_before_pairing_raises_not_connected_without_reconnect() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    factory = FakeFactory([FakeCamera('one')], events)

    async with CameraSupervisor(factory, console, retry_delay=0.005, connect_on_enter=False) as supervisor:
        with pytest.raises(CameraUnavailable) as excinfo:
            await supervisor.status_snapshot()
        assert str(excinfo.value) == 'no camera connected; pair a GoPro from the web UI'
        assert supervisor._reconnect_task is None
        assert factory.calls == 0
        assert supervisor.connected is False
        assert supervisor.ever_connected is False

        await asyncio.sleep(0.02)
        assert factory.calls == 0
        assert supervisor._reconnect_task is None
        assert events == []


async def test_reconnect_before_pairing_is_noop() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    factory = FakeFactory([FakeCamera('one')], events)
    supervisor = CameraSupervisor(factory, console, retry_delay=0.001, connect_on_enter=False)
    tasks_before = asyncio.all_tasks()

    async with supervisor:
        await supervisor.reconnect()
        assert factory.calls == 0
        assert supervisor._reconnect_task is None
        assert asyncio.all_tasks() == tasks_before
        await asyncio.sleep(0.01)
        assert factory.calls == 0
        assert supervisor._reconnect_task is None
        assert supervisor.ever_connected is False
        assert supervisor.connected is False


async def test_reconnect_loop_success_sets_ever_connected() -> None:
    events: list[tuple[str, str]] = []
    console = RecordingConsole()
    camera = FakeCamera('one')
    factory = FakeFactory([camera], events)

    async with CameraSupervisor(factory, console, retry_delay=0.001, connect_on_enter=False) as supervisor:
        assert supervisor.ever_connected is False
        async with supervisor._lock:
            supervisor._spawn_reconnect_locked()
        await _wait_until(lambda: supervisor.connected and supervisor._reconnect_task is None)
        assert supervisor.ever_connected is True
        assert (await supervisor.status_snapshot()).battery == 90

    assert factory.connections[0].exited


async def test_bleak_link_rejects_disconnected_event_and_flag() -> None:
    console = LinkConsole()
    client = FakeBleakClient(connected=False)
    link = BleakLink(client, console)  # type: ignore[arg-type]
    with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
        await link.start_notify()
    with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
        await link.write(CMD_REQ, b'\x01')
    with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
        await link.wait_for(CMD_RSP, lambda _: True, 1.0)
    assert client.notifications == []
    assert client.writes == []
    assert console.tx_lines == []

    event = asyncio.Event()
    event.set()
    connected_client = FakeBleakClient(connected=True)
    event_link = BleakLink(connected_client, console, disconnected=event)  # type: ignore[arg-type]
    with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
        await event_link.write(CMD_REQ, b'\x01')
    assert connected_client.writes == []


async def test_bleak_link_notify_write_errors_are_wrapped() -> None:
    console = LinkConsole()
    notify_error = BleakError('gatt services missing')
    client = FakeBleakClient(notify_error=notify_error)
    link = BleakLink(client, console)  # type: ignore[arg-type]
    with pytest.raises(CameraUnavailable, match='camera disconnected: gatt services missing') as excinfo:
        await link.start_notify()
    assert excinfo.value.__cause__ is notify_error

    for error in (BleakError('write failed'), OSError('io error')):
        write_client = FakeBleakClient(write_error=error)
        write_link = BleakLink(write_client, console)  # type: ignore[arg-type]
        with pytest.raises(CameraUnavailable, match='camera disconnected:') as write_info:
            await write_link.write(CMD_REQ, b'\x01')
        assert write_info.value.__cause__ is error


async def test_bleak_link_write_frames_and_notifications_reassemble() -> None:
    console = LinkConsole()
    client = FakeBleakClient(connected=True)
    link = BleakLink(client, console)  # type: ignore[arg-type]
    payload = bytes(range(30))
    await link.write(CMD_REQ, payload)
    assert console.tx_lines == [(CMD_REQ, payload)]
    assert len(client.writes) == 2
    assert all(uuid == CMD_REQ and response for uuid, _, response in client.writes)
    assert all(len(data) <= 20 for _, data, _ in client.writes)

    await link.start_notify()
    handlers = dict(client.notifications)
    assert set(handlers) == set(link.queues)
    notification = b'hello camera response with more than twenty bytes'
    for packet in frame(notification):
        handlers[CMD_RSP](None, bytearray(packet))
    assert console.rx_lines == [(CMD_RSP, notification)]
    assert await link.wait_for(CMD_RSP, lambda msg: msg == notification, 0.5) == notification


async def test_bleak_link_wait_for_discards_other_messages_and_times_out() -> None:
    console = LinkConsole()
    client = FakeBleakClient(connected=True)
    link = BleakLink(client, console)  # type: ignore[arg-type]
    queue = link.queues[CMD_RSP]
    queue.put_nowait(b'no')
    queue.put_nowait(b'also no')
    queue.put_nowait(b'yes')
    assert await link.wait_for(CMD_RSP, lambda msg: msg == b'yes', 1.0) == b'yes'
    assert queue.empty()

    with pytest.raises(TimeoutError):
        await link.wait_for(CMD_RSP, lambda _: True, 0.02)

    queue.put_nowait(b'after timeout')
    assert await link.wait_for(CMD_RSP, lambda _: True, 0.5) == b'after timeout'


async def test_bleak_link_wait_for_disconnect_event_and_cancellation_cleanup() -> None:
    console = LinkConsole()
    event = asyncio.Event()
    client = FakeBleakClient(connected=True)
    link = BleakLink(client, console, disconnected=event)  # type: ignore[arg-type]

    task = asyncio.create_task(link.wait_for(CMD_RSP, lambda _: True, 2.0))
    await asyncio.sleep(0)
    event.set()
    with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
        await asyncio.wait_for(task, 0.5)

    event.clear()
    before = asyncio.all_tasks()
    cancel_task = asyncio.create_task(link.wait_for(CMD_RSP, lambda _: True, 2.0))
    await asyncio.sleep(0)
    cancel_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancel_task
    assert asyncio.all_tasks() == before


async def test_bleak_link_wait_for_client_disconnect_without_event() -> None:
    console = LinkConsole()
    client = FakeBleakClient(connected=True)
    link = BleakLink(client, console)  # type: ignore[arg-type]
    task = asyncio.create_task(link.wait_for(CMD_RSP, lambda _: True, 2.0))
    await asyncio.sleep(0)
    client.is_connected = False
    with pytest.raises(CameraUnavailable, match='camera disconnected; reconnecting…'):
        await asyncio.wait_for(task, 0.5)
