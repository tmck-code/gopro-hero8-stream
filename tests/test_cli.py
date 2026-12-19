'Tests for CLI Bluetooth adapter parsing, scan forwarding, and local serve wiring.'

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from gopro_live import cli
from gopro_live.cli import build_parser
from gopro_live.console import NullConsole
from gopro_live.pairing import PairingController
from gopro_live.session import CameraSupervisor


class SpyConsole(NullConsole):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def info(self, msg: str) -> None:
        self.messages.append(msg)


async def wait_for(predicate: Callable[[], bool], timeout: float = 1.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError('timed out waiting for condition')
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    'argv',
    [
        ['--adapter', 'hci1', 'scan'],
        ['scan', '--adapter', 'hci1'],
        ['--adapter', 'hci1', 'start'],
        ['start', '--adapter', 'hci1'],
        ['--adapter', 'hci1', 'serve'],
        ['serve', '--adapter', 'hci1'],
        ['--adapter', 'hci1', 'bridge'],
        ['bridge', '--adapter', 'hci1'],
    ],
)
def test_adapter_option_parsed_before_and_after_subcommand(argv: list[str]) -> None:
    args = build_parser().parse_args(argv)
    assert args.adapter == 'hci1'


@pytest.mark.parametrize('argv', [['scan'], ['start'], ['serve'], ['bridge']])
def test_adapter_option_defaults_to_none(argv: list[str]) -> None:
    args = build_parser().parse_args(argv)
    assert getattr(args, 'adapter', None) is None


async def test_do_scan_forwards_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []
    printed: list[str] = []

    class FakeFinder:
        def __init__(self, adapter: str | None = None) -> None:
            seen.append(adapter)

        async def scan(self, timeout: float) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    address='AA:BB:CC:DD:EE:FF',
                    name='GoPro 1234',
                    rssi=-50,
                    connectable=True,
                    pairing_mode=False,
                    mfr_hex='0000',
                )
            ]

    class RecordingConsole(NullConsole):
        def print(self, msg: str) -> None:
            printed.append(msg)

    monkeypatch.setattr(cli, 'CameraFinder', FakeFinder)
    args = build_parser().parse_args(['scan', '--adapter', 'hci1'])
    await cli._do_scan(args, RecordingConsole())
    assert seen == ['hci1']
    assert len(printed) == 1
    assert 'GoPro 1234' in printed[0]


async def test_keep_alive_loop_skips_disconnected_supervisor(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    keep_alive_calls = 0

    class FakeSupervisor:
        connected = False

        async def keep_alive(self) -> None:
            nonlocal keep_alive_calls
            keep_alive_calls += 1

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(cli.asyncio, 'sleep', fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await cli._keep_alive_loop(FakeSupervisor(), NullConsole())
    assert keep_alive_calls == 0
    assert sleeps == [3, 3]


async def test_keep_alive_loop_calls_keep_alive_when_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps = 0
    keep_alive_calls = 0

    class FakeSupervisor:
        connected = True

        async def keep_alive(self) -> None:
            nonlocal keep_alive_calls
            keep_alive_calls += 1

    async def fake_sleep(seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps > 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(cli.asyncio, 'sleep', fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await cli._keep_alive_loop(FakeSupervisor(), NullConsole())
    assert keep_alive_calls == 2


async def test_adapter_change_before_pairing_updates_selection_without_reconnect() -> None:
    class FakeController:
        def __init__(self, selected: str | None) -> None:
            self.selected = selected

    class FakeSupervisor:
        def __init__(self) -> None:
            self.ever_connected = False
            self.reconnect_calls = 0

        async def reconnect(self) -> None:
            self.reconnect_calls += 1

    current: dict[str, str | None] = {'adapter': None}
    cam = FakeSupervisor()
    console = SpyConsole()

    await cli._handle_adapter_change(FakeController('hci1'), current, cam, console)

    assert current == {'adapter': 'hci1'}
    assert cam.reconnect_calls == 0
    assert console.messages == ['switching Bluetooth adapter to hci1; it will be used on pairing']

    await cli._handle_adapter_change(FakeController(None), current, cam, console)

    assert current == {'adapter': None}
    assert cam.reconnect_calls == 0
    assert console.messages[-1] == 'switching Bluetooth adapter to system default; it will be used on pairing'


async def test_adapter_change_after_pairing_reconnects() -> None:
    class FakeController:
        def __init__(self, selected: str | None) -> None:
            self.selected = selected

    class FakeSupervisor:
        def __init__(self) -> None:
            self.ever_connected = True
            self.reconnect_calls = 0

        async def reconnect(self) -> None:
            self.reconnect_calls += 1

    current: dict[str, str | None] = {'adapter': 'hci0'}
    cam = FakeSupervisor()
    console = SpyConsole()

    await cli._handle_adapter_change(FakeController('hci1'), current, cam, console)

    assert current == {'adapter': 'hci1'}
    assert cam.reconnect_calls == 1
    assert console.messages == ['switching Bluetooth adapter to hci1, reconnecting…']


async def test_serve_local_wires_supervisor_and_pairing_without_camera(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()
    connect_attempts: list[tuple[str | None, object]] = []
    supervisor_kwargs: list[dict[str, object]] = []
    captured: dict[str, object] = {}

    class FakeCamera:
        async def status_snapshot(self) -> SimpleNamespace:
            return SimpleNamespace(livestream=SimpleNamespace(state=0), encoding=0)

        async def keep_alive(self) -> None:
            return None

    @contextlib.asynccontextmanager
    async def fake_connect_camera(
        name: str | None,
        timeout: float,
        verbose: bool,
        console: object,
        *,
        adapter: str | None = None,
    ) -> object:
        connect_attempts.append((adapter, console))
        yield FakeCamera()

    class RecordingSupervisor(CameraSupervisor):
        def __init__(self, *args: object, **kwargs: object) -> None:
            supervisor_kwargs.append(dict(kwargs))
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    class FakeStreamController:
        def __init__(self, cam: object, host: object, console: object) -> None:
            captured['stream_cam'] = cam

    class FakeService:
        def __init__(
            self,
            camera: object,
            stream: object,
            *,
            catalog: object = None,
            console: object = None,
            adapters: object = None,
            pairing: object = None,
        ) -> None:
            captured['camera'] = camera
            captured['console'] = console
            captured['adapters'] = adapters
            captured['pairing'] = pairing

    class FakeServer:
        def __init__(
            self,
            service: object,
            *,
            host: str,
            port: int,
            serve_ui: bool = True,
            auth_token: str | None = None,
            hls_upstream: str | None = None,
            monitor: object = None,
        ) -> None:
            self.service = service
            self.port = port
            self.monitor = monitor

        async def start(self) -> None:
            started.set()

        async def stop(self) -> None:
            stopped.set()

    monkeypatch.setattr(cli, 'CameraSupervisor', RecordingSupervisor)
    monkeypatch.setattr(cli, 'connect_camera', fake_connect_camera)
    monkeypatch.setattr(cli, 'StreamController', FakeStreamController)
    monkeypatch.setattr(cli, 'CameraWebService', FakeService)
    monkeypatch.setattr(cli, 'WebServer', FakeServer)

    base_console = NullConsole()
    args = SimpleNamespace(adapter='hci1', iface=None, name=None, timeout=1.0, verbose=False, rtmp_api=None)
    serve_task = asyncio.create_task(
        cli._serve_local(args, base_console, host='127.0.0.1', port=8766, serve_ui=True),
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=1.0)
        assert supervisor_kwargs == [{'connect_on_enter': False}]
        supervisor = captured['camera']
        assert isinstance(supervisor, CameraSupervisor)
        pairing = captured['pairing']
        assert isinstance(pairing, PairingController)
        assert supervisor.console is pairing.console
        assert captured['console'] is base_console
        assert captured['adapters'] is not None
        assert pairing.snapshot()['status'] == 'idle'
        assert pairing.snapshot()['connected'] is False
        assert pairing.snapshot()['ever_connected'] is False
        assert connect_attempts == []

        result = pairing.start()
        assert result['status'] == 'pairing'
        assert result['events'][0]['message'] == 'Using Bluetooth adapter: hci1'
        await wait_for(lambda: not pairing.snapshot()['running'])
        assert connect_attempts[0][0] == 'hci1'
        assert connect_attempts[0][1] is pairing.console
        assert pairing.snapshot()['connected'] is True
        assert pairing.snapshot()['ever_connected'] is True
    finally:
        serve_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serve_task
    assert stopped.is_set()
