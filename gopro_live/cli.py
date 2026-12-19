'Command line interface for the GoPro live streaming toolkit.'

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
from pathlib import Path
from typing import cast

from .adapters import AdapterController
from .camera import GoProCamera
from .console import Console
from .discovery import CameraFinder
from .errors import GoProError
from .host import Host, LocalHost, MediaMtxHost
from .pairing import PairingController
from .protocol import (
    FLATMODES,
    GROUP_NAMES,
    LENSES,
    PRESET_GROUPS,
    STATUS_NAMES,
    WINDOW_SIZES,
    LivestreamState,
    StatusId,
)
from .session import CameraSupervisor, connect_camera
from .settings import CATALOG
from .stream import StreamController, StreamOptions
from .web import CameraWebService, MediaMtxMonitor, RemoteControl, WebServer

_ACTIVE_LIVESTREAM_STATES = {
    int(LivestreamState.CONFIG),
    int(LivestreamState.READY),
    int(LivestreamState.STREAMING),
    int(LivestreamState.RECONNECTING),
}


def _exc_text(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


def _make_host(args: argparse.Namespace) -> Host:
    'Pick the host implementation from --rtmp-api / $MEDIAMTX_API_URL and --iface.'
    api_url = getattr(args, 'rtmp_api', None) or os.environ.get('MEDIAMTX_API_URL')
    if api_url:
        return MediaMtxHost(api_url, interface=args.iface)
    return LocalHost(args.iface)


async def _do_scan(args: argparse.Namespace, console: Console) -> None:
    cameras = await CameraFinder(getattr(args, 'adapter', None)).scan(args.timeout)
    if not cameras:
        raise GoProError('no GoPro found: is it on, awake, and not connected to the phone app?')
    for cam in cameras:
        console.print(
            f'{cam.address}  name={cam.name!r}  rssi={cam.rssi}  '
            f'connectable={cam.connectable}  pairing_mode={cam.pairing_mode}  mfr={cam.mfr_hex}',
        )


async def _show_mode(cam: GoProCamera, console: Console) -> None:
    'Valid settings depend on the current mode, so say which one we are in.'
    statuses = await cam.query_statuses((StatusId.FLATMODE, StatusId.PRESET_GROUP))
    flat, group = statuses.get(StatusId.FLATMODE, -1), statuses.get(StatusId.PRESET_GROUP, -1)
    console.info(
        f'mode: flatmode {FLATMODES.get(flat, flat)} [{flat}], '
        f'preset group {GROUP_NAMES.get(group, group)} [{group}]',
    )


async def _do_status(cam: GoProCamera, console: Console) -> None:
    for ident, value in (await cam.query_statuses()).items():
        name = STATUS_NAMES.get(ident, str(ident))
        shown = PRESET_GROUPS.get(value, value) if ident == StatusId.PRESET_GROUP else value
        console.print(f'  {name}: {shown}')
    livestream = await cam.livestream_status(register=False)
    console.print(f'  livestream: {livestream.describe()}')


async def _do_sleep(cam: GoProCamera, console: Console) -> None:
    await cam.sleep()
    console.ok('camera going to sleep')


async def _do_settings(cam: GoProCamera, show_all: bool, console: Console) -> None:
    await _show_mode(cam, console)
    ids = () if show_all else tuple(setting.ident for setting in CATALOG.all)
    values = await cam.query_settings(ids)
    known_ids = {setting.ident for setting in CATALOG.all}
    for setting in CATALOG.all:
        if setting.ident in values:
            console.print(
                f'  {setting.alias:<15} {setting.ident:>3}  {setting.name:<24} '
                f'{CATALOG.describe(setting.ident, values[setting.ident])}',
            )
    for ident in sorted(set(values) - known_ids):
        console.print(f'  {"":<15} {ident:>3}  {"":<24} [{values[ident]}]')
    missing = [str(setting.ident) for setting in CATALOG.all if setting.ident not in values]
    if missing and not show_all:
        console.info(f'not reported by the camera (unsupported here): {", ".join(missing)}')


async def _do_get(cam: GoProCamera, key: str, console: Console) -> None:
    ident, _ = CATALOG.resolve(key)
    values = await cam.query_settings((ident,))
    if ident not in values:
        raise GoProError(f'camera did not report {CATALOG.name(ident)} (unsupported in this mode or model?)')
    console.print(f'{CATALOG.name(ident)}: {CATALOG.describe(ident, values[ident])}')


async def _do_set(cam: GoProCamera, key: str, text: str, raw: bool, console: Console) -> None:
    ident, value = CATALOG.option_for(key, text, raw)
    setting = CATALOG.get(ident)
    if setting and value not in setting.options:
        console.info(f'{value} is not in the known HERO8 option table for {setting.alias}; sending anyway')
    await cam.update_setting(ident, value)


async def _do_caps(cam: GoProCamera, keys: list[str], console: Console) -> None:
    await _show_mode(cam, console)
    ids = tuple(CATALOG.resolve(key)[0] for key in keys) if keys else tuple(setting.ident for setting in CATALOG.all)
    capabilities = await cam.capabilities(ids)
    for ident in ids:
        described = [CATALOG.describe(ident, value) for value in capabilities.get(ident, [])]
        options = ', '.join(described) or '(none reported)'
        console.print(f'  {CATALOG.name(ident)}: {options}')


async def _do_dump_json(cam: GoProCamera, out: Path, console: Console) -> None:
    out.write_bytes(await cam.settings_json())
    console.ok(f'wrote camera settings JSON to {out.resolve()}')


def _log_server_urls(host: str, port: int, iface: str | None, console: Console, label: str = 'web control UI') -> None:
    if host in ('0.0.0.0', '::', ''):
        console.ok(f'{label}: http://localhost:{port}')
        try:
            ip = LocalHost(iface).ip()
        except GoProError:
            return
        console.ok(f'{label} (LAN): http://{ip}:{port}')
    else:
        console.ok(f'{label}: http://{host}:{port}')


async def _keep_alive_loop(cam: GoProCamera | CameraSupervisor, console: Console) -> None:
    while True:
        await asyncio.sleep(3)
        if not getattr(cam, 'connected', True):
            continue
        try:
            await cam.keep_alive()
        except (GoProError, TimeoutError) as exc:
            console.warn(f'keep-alive failed: {_exc_text(exc)}')


async def _graceful_stop(cam: GoProCamera | CameraSupervisor, stream: StreamController, console: Console) -> None:
    try:
        snapshot = await cam.status_snapshot()
    except Exception as exc:
        console.warn(f'could not read camera status before shutdown: {_exc_text(exc)}')
        return
    active = snapshot.livestream.state in _ACTIVE_LIVESTREAM_STATES
    encoding = snapshot.encoding not in (0, -1)
    if not active and not encoding:
        return
    console.info('stopping active stream before shutdown…')
    try:
        await stream.stop()
    except Exception as exc:
        console.warn(f'could not stop stream cleanly: {_exc_text(exc)}')


async def _handle_adapter_change(
    controller: AdapterController,
    current_adapter: dict[str, str | None],
    cam: CameraSupervisor,
    console: Console,
) -> None:
    current_adapter['adapter'] = controller.selected
    label = controller.selected or 'system default'
    if cam.ever_connected:
        console.info(f'switching Bluetooth adapter to {label}, reconnecting…')
        await cam.reconnect()
    else:
        console.info(f'switching Bluetooth adapter to {label}; it will be used on pairing')


async def _serve_local(
    args: argparse.Namespace,
    console: Console,
    *,
    host: str,
    port: int,
    serve_ui: bool = True,
    auth_token: str | None = None,
    hls_upstream: str | None = None,
    monitor_url: str | None = None,
) -> None:
    initial_adapter = cast(str | None, getattr(args, 'adapter', None))
    current_adapter: dict[str, str | None] = {'adapter': initial_adapter}
    cam: CameraSupervisor

    async def pair_connect() -> None:
        await cam.connect()

    pairing = PairingController(
        pair_connect,
        lambda: cam.connected,
        ever_connected=lambda: cam.ever_connected,
        describe_adapter=lambda: current_adapter['adapter'],
        console=console,
    )
    async with CameraSupervisor(
        lambda: connect_camera(
            args.name,
            args.timeout,
            args.verbose,
            pairing.console,
            adapter=current_adapter['adapter'],
        ),
        pairing.console,
        connect_on_enter=False,
    ) as cam:
        async def on_adapter_change() -> None:
            await _handle_adapter_change(controller, current_adapter, cam, console)

        controller = AdapterController(initial_adapter, on_change=on_adapter_change)
        stream = StreamController(cam, _make_host(args), console)
        # CameraSupervisor delegates the full camera interface, but CameraWebService
        # is annotated with the concrete GoProCamera type.
        service = CameraWebService(
            cast(GoProCamera, cam),
            stream,
            console=console,
            adapters=controller,
            pairing=pairing,
        )
        monitor = MediaMtxMonitor(monitor_url) if monitor_url else None
        server = WebServer(
            service,
            host=host,
            port=port,
            serve_ui=serve_ui,
            auth_token=auth_token,
            hls_upstream=hls_upstream,
            monitor=monitor,
        )
        await server.start()
        label = 'web control UI' if serve_ui else 'bridge API'
        _log_server_urls(host, server.port, args.iface, console, label)
        keepalive = asyncio.create_task(_keep_alive_loop(cam, console))
        try:
            await asyncio.Event().wait()
        finally:
            keepalive.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keepalive
            if cam.ever_connected:
                await _graceful_stop(cam, stream, console)
            await server.stop()


async def _serve_remote(
    upstream: str,
    host: str,
    port: int,
    iface: str | None,
    console: Console,
    *,
    auth_token: str | None = None,
    hls_upstream: str | None = None,
    monitor_url: str | None = None,
) -> None:
    remote = RemoteControl(upstream, auth_token=auth_token)
    monitor = MediaMtxMonitor(monitor_url) if monitor_url else None
    server = WebServer(remote, host=host, port=port, hls_upstream=hls_upstream, monitor=monitor)
    await server.start()
    console.info(f'proxying camera control to bridge at {upstream}')
    _log_server_urls(host, server.port, iface, console)
    try:
        await asyncio.Event().wait()
    finally:
        await server.stop()


def _bridge_token(args: argparse.Namespace) -> str | None:
    token = getattr(args, 'bridge_token', None) or os.environ.get('CAMERA_BRIDGE_TOKEN')
    return token or None


def _is_loopback_host(host: str) -> bool:
    return host in {'127.0.0.1', '::1', 'localhost', '[::1]'}


async def _cmd_serve(args: argparse.Namespace, console: Console) -> None:
    upstream = args.upstream or os.environ.get('CAMERA_BRIDGE_URL')
    hls_upstream = getattr(args, 'hls_upstream', None) or os.environ.get('HLS_UPSTREAM')
    monitor_url = getattr(args, 'rtmp_api', None) or os.environ.get('MEDIAMTX_API_URL')
    if upstream:
        await _serve_remote(
            upstream,
            args.host,
            args.port,
            args.iface,
            console,
            auth_token=_bridge_token(args),
            hls_upstream=hls_upstream,
            monitor_url=monitor_url,
        )
    else:
        hls_upstream = hls_upstream or 'http://127.0.0.1:8888'
        monitor_url = monitor_url or 'http://127.0.0.1:9997'
        await _serve_local(
            args,
            console,
            host=args.host,
            port=args.port,
            serve_ui=True,
            auth_token=None,
            hls_upstream=hls_upstream,
            monitor_url=monitor_url,
        )


async def _cmd_bridge(args: argparse.Namespace, console: Console) -> None:
    token = _bridge_token(args)
    if token is None and not _is_loopback_host(args.host):
        console.warn(
            f'bridge API is listening on {args.host}:{args.port} without authentication; '
            'set --bridge-token or CAMERA_BRIDGE_TOKEN',
        )
    await _serve_local(
        args,
        console,
        host=args.host,
        port=args.port,
        serve_ui=False,
        auth_token=token,
        hls_upstream=None,
        monitor_url=None,
    )


async def run(args: argparse.Namespace) -> None:
    console = Console(verbose=args.verbose)
    if args.cmd == 'scan':
        await _do_scan(args, console)
        return
    if args.cmd == 'serve':
        await _cmd_serve(args, console)
        return
    if args.cmd == 'bridge':
        await _cmd_bridge(args, console)
        return
    async with connect_camera(
        args.name,
        args.timeout,
        args.verbose,
        console,
        adapter=getattr(args, 'adapter', None),
    ) as cam:
        if args.cmd == 'start':
            options = StreamOptions(
                url=args.url,
                ssid=args.ssid,
                resolution=args.res,
                lens=args.lens,
                encode=args.encode,
                skip_wifi=args.skip_wifi,
                wait=args.wait,
                min_bitrate=args.min_bitrate,
                max_bitrate=args.max_bitrate,
                start_bitrate=args.start_bitrate,
                hold=args.hold,
            )
            stream = StreamController(cam, _make_host(args), console)
            await stream.start(options)
            if args.hold:
                await stream.hold()
        elif args.cmd == 'stop':
            await StreamController(cam, _make_host(args), console).stop()
        elif args.cmd == 'release':
            await StreamController(cam, _make_host(args), console).release()
        elif args.cmd == 'status':
            await _do_status(cam, console)
        elif args.cmd == 'sleep':
            await _do_sleep(cam, console)
        elif args.cmd == 'settings':
            await _do_settings(cam, args.all, console)
        elif args.cmd == 'get':
            await _do_get(cam, args.key, console)
        elif args.cmd == 'set':
            await _do_set(cam, args.key, args.value, args.raw, console)
        elif args.cmd == 'caps':
            await _do_caps(cam, args.keys, console)
        elif args.cmd == 'dump-json':
            await _do_dump_json(cam, args.out, console)
        else:
            raise GoProError(f'unknown command {args.cmd!r}')


def _add_adapter_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        '--adapter',
        default=argparse.SUPPRESS,
        help='Bluetooth adapter name, e.g. hci1 (Linux/BlueZ; default: system default)',
    )


def _add_host_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        '--iface',
        default=argparse.SUPPRESS,
        help='network interface for the local IP (default: auto-detect)',
    )
    parser.add_argument(
        '--rtmp-api',
        default=argparse.SUPPRESS,
        help='MediaMTX control API URL for publisher checks and live monitor (default: $MEDIAMTX_API_URL)',
    )
    _add_adapter_option(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', help='substring of the camera BLE name (default: first GoPro found)')
    parser.add_argument('--timeout', type=float, default=15.0, help='BLE scan/connect timeout seconds')
    parser.add_argument('-v', '--verbose', action='store_true', help='print raw BLE messages')
    parser.add_argument('--iface', default=None, help='network interface for the local IP (default: auto-detect)')
    parser.add_argument(
        '--rtmp-api',
        default=None,
        help='MediaMTX control API URL for publisher checks and live monitor (default: $MEDIAMTX_API_URL)',
    )
    parser.add_argument(
        '--adapter',
        default=None,
        help='Bluetooth adapter name, e.g. hci1 (Linux/BlueZ; default: system default)',
    )
    sub = parser.add_subparsers(dest='cmd', required=True)
    scan = sub.add_parser('scan', help='list GoPro cameras advertising nearby')
    _add_adapter_option(scan)
    start = sub.add_parser('start', help='join home Wi-Fi and start RTMP livestream')
    start.add_argument('--url', help='RTMP URL (default rtmp://<host-lan-ip>:1935/live/gopro)')
    start.add_argument('--ssid', help='provisioned SSID to join (default: the one the camera flags configured)')
    start.add_argument('--res', choices=WINDOW_SIZES, default='720', help='stream resolution')
    start.add_argument('--lens', choices=LENSES, help='FOV (omitted by default; HERO8 may not accept it)')
    start.add_argument('--encode', action='store_true', help='also record to SD card')
    start.add_argument('--skip-wifi', action='store_true', help='assume camera is already on the network')
    start.add_argument('--hold', action='store_true', help='stay connected; Ctrl-C stops the stream')
    start.add_argument('--wait', type=float, default=20.0, help='seconds to wait for the stream to start')
    start.add_argument('--min-bitrate', type=int, default=1000, help='kbps')
    start.add_argument('--max-bitrate', type=int, default=4000, help='kbps')
    start.add_argument('--start-bitrate', type=int, default=2000, help='kbps')
    _add_host_options(start)
    sub.add_parser('stop', help='shutter off (end stream)')
    sub.add_parser('release', help='shutter off and drop Wi-Fi (resets livestream to idle)')
    sub.add_parser('status', help='battery, encoding, livestream state')
    sub.add_parser('sleep', help='put the camera to sleep')
    aliases = ', '.join(CATALOG.by_alias)
    settings = sub.add_parser('settings', help='print exposure / low-light / stream settings with labels')
    settings.add_argument(
        '--all',
        action='store_true',
        help='every setting the camera reports, not just the known ones',
    )
    get = sub.add_parser('get', help='read one setting')
    get.add_argument('key', help=f'numeric setting id or alias: {aliases}')
    put = sub.add_parser('set', help='change one setting, check the reply and read it back')
    put.add_argument('key', help=f'numeric setting id or alias: {aliases}')
    put.add_argument('value', help='option label for aliases (on, 3200, +1.0, 1/60, 50hz); raw option value for ids')
    put.add_argument('--raw', action='store_true', help='treat value as the raw option value even for an alias')
    caps = sub.add_parser('caps', help='option values the camera currently accepts (query 0x32)')
    caps.add_argument('keys', nargs='*', help='setting ids or aliases (default: all known settings)')
    dump = sub.add_parser('dump-json', help="save the camera's own gpControl settings JSON (command 0x3B)")
    dump.add_argument('--out', type=Path, default=Path('camera-settings.json'), help='output file')
    serve = sub.add_parser('serve', help='run the web control UI (proxies to a host bridge with --upstream)')
    serve.add_argument('--host', default='0.0.0.0', help='listen address')
    serve.add_argument('--port', type=int, default=8080, help='listen port')
    serve.add_argument(
        '--upstream',
        default=None,
        help='host camera bridge URL (default: $CAMERA_BRIDGE_URL; if set, do not use local BLE)',
    )
    serve.add_argument(
        '--bridge-token',
        default=None,
        help='bridge API bearer token (default: $CAMERA_BRIDGE_TOKEN)',
    )
    serve.add_argument(
        '--hls-upstream',
        default=None,
        help='MediaMTX HLS base URL (default: $HLS_UPSTREAM)',
    )
    _add_host_options(serve)
    bridge = sub.add_parser('bridge', help='run the host-side BLE to HTTP camera bridge')
    bridge.add_argument('--host', default='127.0.0.1', help='listen address')
    bridge.add_argument('--port', type=int, default=8766, help='listen port')
    bridge.add_argument(
        '--bridge-token',
        default=None,
        help='bridge API bearer token (default: $CAMERA_BRIDGE_TOKEN)',
    )
    _add_host_options(bridge)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    console = Console(verbose=args.verbose)
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130
    except TimeoutError:
        console.error('timed out waiting for the camera')
        return 1
    except Exception as exc:  # bleak raises a variety of backend errors
        console.error(f'{type(exc).__name__}: {exc}')
        return 1
    return 0
