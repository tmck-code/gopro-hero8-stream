from __future__ import annotations

import asyncio
import socket
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from gopro_live.errors import CameraUnavailable, GoProError
from gopro_live.web import RemoteControl, WebServer


def pairing_snapshot(**overrides: Any) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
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
    snapshot.update(overrides)
    return snapshot


class FakeControl:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.errors: dict[str, BaseException] = {}
        self.delays: dict[str, float] = {}
        self.state_result: dict[str, Any] = {'camera': {'battery': 70}, 'settings': [], 'missing': []}
        self.status_result: dict[str, Any] = {'camera': {'battery': 70}}
        self.settings_result: dict[str, Any] = {'settings': [], 'missing': []}
        self.set_result: dict[str, Any] = {'setting': {'key': 'protune', 'value': 1}}
        self.start_result: dict[str, Any] = {'url': 'rtmp://local/live', 'camera': {'battery': 70}}
        self.stop_result: dict[str, Any] = {'camera': {'battery': 70}}
        self.capabilities_result: dict[str, Any] = {'protune': []}
        self.adapters_result: dict[str, Any] = {'selected': None, 'adapters': []}
        self.set_adapter_result: dict[str, Any] = {'selected': 'hci1', 'adapters': []}
        self.pairing_result: dict[str, Any] = pairing_snapshot()
        self.start_pairing_result: dict[str, Any] = pairing_snapshot(status='pairing', running=True)
        self.cancel_pairing_result: dict[str, Any] = pairing_snapshot()
        self.progress_result: dict[str, Any] = {
            'running': True,
            'ok': None,
            'url': None,
            'started_at': 1.0,
            'finished_at': None,
            'elapsed_ms': 500,
            'current_step': 'ready',
            'current_message': 'Waiting for livestream ready',
            'events': [],
        }

    async def _run(self, method: str) -> None:
        delay = self.delays.get(method)
        if delay:
            await asyncio.sleep(delay)
        error = self.errors.get(method)
        if error is not None:
            raise error

    async def state(self) -> dict[str, Any]:
        self.calls.append(('state',))
        await self._run('state')
        return self.state_result

    async def status(self) -> dict[str, Any]:
        self.calls.append(('status',))
        await self._run('status')
        return self.status_result

    async def settings(self) -> dict[str, Any]:
        self.calls.append(('settings',))
        await self._run('settings')
        return self.settings_result

    async def set_setting(self, key: str, value: int | str, raw: bool = False) -> dict[str, Any]:
        self.calls.append(('set_setting', key, value, raw))
        await self._run('set_setting')
        return self.set_result

    async def start_stream(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(('start_stream', payload))
        await self._run('start_stream')
        return self.start_result

    async def stream_progress(self) -> dict[str, Any]:
        self.calls.append(('stream_progress',))
        await self._run('stream_progress')
        return self.progress_result

    async def stop_stream(self) -> dict[str, Any]:
        self.calls.append(('stop_stream',))
        await self._run('stop_stream')
        return self.stop_result

    async def release(self) -> None:
        self.calls.append(('release',))
        await self._run('release')

    async def sleep(self) -> None:
        self.calls.append(('sleep',))
        await self._run('sleep')

    async def capabilities(self, keys: list[str] | None = None) -> dict[str, Any]:
        self.calls.append(('capabilities', keys))
        await self._run('capabilities')
        return self.capabilities_result

    async def adapters(self) -> dict[str, Any]:
        self.calls.append(('adapters',))
        await self._run('adapters')
        return self.adapters_result

    async def set_adapter(self, adapter: str | None) -> dict[str, Any]:
        self.calls.append(('set_adapter', adapter))
        await self._run('set_adapter')
        return self.set_adapter_result

    async def pairing(self) -> dict[str, Any]:
        self.calls.append(('pairing',))
        await self._run('pairing')
        return self.pairing_result

    async def start_pairing(self) -> dict[str, Any]:
        self.calls.append(('start_pairing',))
        await self._run('start_pairing')
        return self.start_pairing_result

    async def cancel_pairing(self) -> dict[str, Any]:
        self.calls.append(('cancel_pairing',))
        await self._run('cancel_pairing')
        return self.cancel_pairing_result


class FakeClosableControl(FakeControl):
    def __init__(self) -> None:
        super().__init__()
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1


async def start_server(control: Any, **kwargs: Any) -> WebServer:
    server = WebServer(control, host='127.0.0.1', port=0, **kwargs)
    await server.start()
    return server


def base_url(server: WebServer) -> str:
    return f'http://127.0.0.1:{server.port}'


@pytest.mark.asyncio
async def test_remote_round_trip_through_server() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream) + '/')
    downstream = await start_server(remote)
    try:
        assert remote.base_url == base_url(upstream)
        async with aiohttp.ClientSession() as session:
            async with session.get(f'{base_url(downstream)}/api/state') as response:
                assert response.status == 200
                assert await response.json() == upstream_control.state_result
            async with session.get(f'{base_url(downstream)}/api/status') as response:
                assert await response.json() == upstream_control.status_result
            async with session.get(f'{base_url(downstream)}/api/settings') as response:
                assert await response.json() == upstream_control.settings_result
            async with session.get(
                f'{base_url(downstream)}/api/capabilities',
                params={'keys': 'protune,fps'},
            ) as response:
                assert await response.json() == upstream_control.capabilities_result
            async with session.get(f'{base_url(downstream)}/api/capabilities') as response:
                assert await response.json() == upstream_control.capabilities_result
            async with session.post(
                f'{base_url(downstream)}/api/settings/stream%20window%2Fx',
                json={'value': 'on', 'raw': True},
            ) as response:
                assert await response.json() == upstream_control.set_result
            async with session.post(
                f'{base_url(downstream)}/api/stream/start',
                json={'resolution': '1080'},
            ) as response:
                assert await response.json() == upstream_control.start_result
            async with session.post(f'{base_url(downstream)}/api/stream/stop') as response:
                assert await response.json() == upstream_control.stop_result
            async with session.post(f'{base_url(downstream)}/api/stream/release') as response:
                assert response.status == 200
                assert await response.json() == {'ok': True}
            async with session.post(f'{base_url(downstream)}/api/camera/sleep') as response:
                assert response.status == 200
                assert await response.json() == {'ok': True}
            async with session.get(f'{base_url(downstream)}/api/pairing') as response:
                assert response.status == 200
                assert await response.json() == upstream_control.pairing_result
            async with session.post(f'{base_url(downstream)}/api/pairing/start', json={}) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.start_pairing_result
            async with session.post(f'{base_url(downstream)}/api/pairing/cancel') as response:
                assert response.status == 200
                assert await response.json() == upstream_control.cancel_pairing_result

        assert upstream_control.calls == [
            ('state',),
            ('status',),
            ('settings',),
            ('capabilities', ['protune', 'fps']),
            ('capabilities', None),
            ('set_setting', 'stream window/x', 'on', True),
            ('start_stream', {'resolution': '1080'}),
            ('stop_stream',),
            ('release',),
            ('sleep',),
            ('pairing',),
            ('start_pairing',),
            ('cancel_pairing',),
        ]
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_direct_methods_and_argument_encoding() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    try:
        assert await remote.state() == upstream_control.state_result
        assert await remote.status() == upstream_control.status_result
        assert await remote.settings() == upstream_control.settings_result
        assert await remote.set_setting('protune', 1, raw=True) == upstream_control.set_result
        assert await remote.set_setting('a/b c', 'on') == upstream_control.set_result
        assert await remote.start_stream({}) == upstream_control.start_result
        assert await remote.stop_stream() == upstream_control.stop_result
        assert await remote.release() is None
        assert await remote.sleep() is None
        assert await remote.capabilities(['protune']) == upstream_control.capabilities_result
        assert await remote.capabilities([]) == upstream_control.capabilities_result
        assert await remote.pairing() == upstream_control.pairing_result
        assert await remote.start_pairing() == upstream_control.start_pairing_result
        assert await remote.cancel_pairing() == upstream_control.cancel_pairing_result
        assert upstream_control.calls == [
            ('state',),
            ('status',),
            ('settings',),
            ('set_setting', 'protune', 1, True),
            ('set_setting', 'a/b c', 'on', False),
            ('start_stream', {}),
            ('stop_stream',),
            ('release',),
            ('sleep',),
            ('capabilities', ['protune']),
            ('capabilities', []),
            ('pairing',),
            ('start_pairing',),
            ('cancel_pairing',),
        ]
    finally:
        await remote.close()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_maps_upstream_error_to_gopro_error() -> None:
    upstream_control = FakeControl()
    upstream_control.errors['set_setting'] = GoProError('camera rejected protune')
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    try:
        with pytest.raises(GoProError, match='^camera rejected protune$'):
            await remote.set_setting('protune', 1)
        upstream_control.errors['start_stream'] = TimeoutError()
        with pytest.raises(GoProError, match='^timed out waiting for the camera$'):
            await remote.start_stream({})
    finally:
        await remote.close()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_unreachable_bridge_raises_gopro_error() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    remote = RemoteControl(f'http://127.0.0.1:{port}')
    try:
        with pytest.raises(GoProError, match='camera bridge unreachable at') as excinfo:
            await remote.state()
        assert f'http://127.0.0.1:{port}' in str(excinfo.value)
    finally:
        await remote.close()


@pytest.mark.asyncio
async def test_remote_timeout_propagates_as_timeout_error() -> None:
    upstream_control = FakeControl()
    upstream_control.delays['state'] = 0.4
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream), timeout=0.05)
    try:
        with pytest.raises(TimeoutError):
            await remote.state()
    finally:
        await remote.close()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_close_is_idempotent() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    try:
        assert remote._session is None
        await remote.state()
        session = remote._session
        assert session is not None
        assert not session.closed
        await remote.close()
        assert remote._session is None
        assert session.closed
        await remote.close()
        assert remote._session is None
    finally:
        await remote.close()
        await upstream.stop()


@pytest.mark.asyncio
async def test_web_server_stop_closes_control() -> None:
    control = FakeClosableControl()
    server = await start_server(control)
    async with (
        aiohttp.ClientSession() as session,
        session.get(f'{base_url(server)}/api/status') as response,
    ):
        assert response.status == 200
    await server.stop()
    await server.stop()
    assert control.close_calls == 1


@pytest.mark.asyncio
async def test_web_server_stop_closes_remote_control_session() -> None:
    upstream = await start_server(FakeControl())
    remote = RemoteControl(base_url(upstream))
    downstream = await start_server(remote)
    try:
        await remote.state()
        session = remote._session
        assert session is not None
        await downstream.stop()
        assert remote._session is None
        assert session.closed
        await downstream.stop()
        await remote.close()
    finally:
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_sends_bearer_token_to_authenticated_server() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control, auth_token='bridge-token')
    remote = RemoteControl(base_url(upstream), auth_token='bridge-token')
    downstream = await start_server(remote)
    try:
        assert remote._headers == {'Authorization': 'Bearer bridge-token'}
        async with (
            aiohttp.ClientSession() as session,
            session.get(f'{base_url(downstream)}/api/status') as response,
        ):
            assert response.status == 200
            assert await response.json() == upstream_control.status_result
        assert await remote.set_setting('protune', 1) == upstream_control.set_result
        assert await remote.capabilities(['protune']) == upstream_control.capabilities_result
        assert upstream_control.calls == [
            ('status',),
            ('set_setting', 'protune', 1, False),
            ('capabilities', ['protune']),
        ]
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_without_token_against_authenticated_server() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control, auth_token='right-token')
    remote = RemoteControl(base_url(upstream))
    wrong = RemoteControl(base_url(upstream), auth_token='wrong-token')
    try:
        assert remote._headers == {}
        assert wrong._headers == {'Authorization': 'Bearer wrong-token'}
        for client in (remote, wrong):
            with pytest.raises(GoProError, match='^unauthorized$'):
                await client.state()
        assert upstream_control.calls == []
    finally:
        await remote.close()
        await wrong.close()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_maps_upstream_503_to_camera_unavailable() -> None:
    upstream_control = FakeControl()
    upstream_control.errors['status'] = CameraUnavailable('camera disconnected; reconnecting…')
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    downstream = await start_server(remote)
    try:
        with pytest.raises(CameraUnavailable, match='^camera disconnected; reconnecting…$'):
            await remote.status()
        async with (
            aiohttp.ClientSession() as session,
            session.get(f'{base_url(downstream)}/api/status') as response,
        ):
            assert response.status == 503
            assert await response.json() == {'error': 'camera disconnected; reconnecting…'}
        upstream_control.errors['status'] = GoProError('camera rejected request')
        with pytest.raises(GoProError) as excinfo:
            await remote.status()
        assert not isinstance(excinfo.value, CameraUnavailable)
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_forwards_stream_progress() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    downstream = await start_server(remote)
    try:
        assert await remote.stream_progress() == upstream_control.progress_result
        async with (
            aiohttp.ClientSession() as session,
            session.get(f'{base_url(downstream)}/api/stream/progress') as response,
        ):
            assert response.status == 200
            assert await response.json() == upstream_control.progress_result
        assert upstream_control.calls == [('stream_progress',), ('stream_progress',)]
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_forwards_adapter_routes() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    downstream = await start_server(remote)
    try:
        assert await remote.adapters() == upstream_control.adapters_result
        assert await remote.set_adapter('hci1') == upstream_control.set_adapter_result
        assert await remote.set_adapter(None) == upstream_control.set_adapter_result
        async with aiohttp.ClientSession() as session:
            async with session.get(f'{base_url(downstream)}/api/adapters') as response:
                assert response.status == 200
                assert await response.json() == upstream_control.adapters_result
            async with session.post(f'{base_url(downstream)}/api/adapter', json={'adapter': 'hci1'}) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.set_adapter_result
            async with session.post(f'{base_url(downstream)}/api/adapter', json={'adapter': None}) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.set_adapter_result
        assert upstream_control.calls == [
            ('adapters',),
            ('set_adapter', 'hci1'),
            ('set_adapter', None),
            ('adapters',),
            ('set_adapter', 'hci1'),
            ('set_adapter', None),
        ]
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_adapter_errors_map_to_gopro_error_and_400() -> None:
    upstream_control = FakeControl()
    upstream_control.errors['set_adapter'] = ValueError('unknown Bluetooth adapter: hci9')
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    downstream = await start_server(remote)
    try:
        with pytest.raises(GoProError, match='^unknown Bluetooth adapter: hci9$'):
            await remote.set_adapter('hci9')
        async with aiohttp.ClientSession() as session:
            async with session.post(f'{base_url(downstream)}/api/adapter', json={'adapter': 'hci9'}) as response:
                assert response.status == 400
                assert await response.json() == {'error': 'unknown Bluetooth adapter: hci9'}
        upstream_control.errors['adapters'] = CameraUnavailable('camera disconnected; reconnecting…')
        with pytest.raises(CameraUnavailable, match='^camera disconnected; reconnecting…$'):
            await remote.adapters()
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_adapter_endpoints_forward_bearer_token() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control, auth_token='bridge-token')
    remote = RemoteControl(base_url(upstream), auth_token='bridge-token')
    downstream = await start_server(remote, auth_token='ui-token')
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f'{base_url(downstream)}/api/adapters') as response:
                assert response.status == 401
                assert await response.json() == {'error': 'unauthorized'}
            async with session.post(f'{base_url(downstream)}/api/adapter', json={'adapter': 'hci1'}) as response:
                assert response.status == 401
                assert await response.json() == {'error': 'unauthorized'}
            headers = {'Authorization': 'Bearer ui-token'}
            async with session.get(f'{base_url(downstream)}/api/adapters', headers=headers) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.adapters_result
            async with session.post(
                f'{base_url(downstream)}/api/adapter',
                json={'adapter': 'hci0'},
                headers=headers,
            ) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.set_adapter_result
        assert upstream_control.calls == [('adapters',), ('set_adapter', 'hci0')]
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_pairing_requests_encode_paths_and_bodies() -> None:
    seen: list[tuple[str, str, str]] = []

    async def handler(request: web.Request) -> web.Response:
        seen.append((request.method, request.path, await request.text()))
        return web.json_response(pairing_snapshot())

    app = web.Application()
    app.router.add_route('*', '/{tail:.*}', handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = runner.addresses[0][1]
    remote = RemoteControl(f'http://127.0.0.1:{port}')
    try:
        assert await remote.pairing() == pairing_snapshot()
        assert await remote.start_pairing() == pairing_snapshot()
        assert await remote.cancel_pairing() == pairing_snapshot()
    finally:
        await remote.close()
        await runner.cleanup()
    assert seen == [
        ('GET', '/api/pairing', ''),
        ('POST', '/api/pairing/start', '{}'),
        ('POST', '/api/pairing/cancel', '{}'),
    ]


@pytest.mark.asyncio
async def test_remote_forwards_pairing_routes() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    downstream = await start_server(remote)
    try:
        assert await remote.pairing() == upstream_control.pairing_result
        assert await remote.start_pairing() == upstream_control.start_pairing_result
        assert await remote.cancel_pairing() == upstream_control.cancel_pairing_result
        async with aiohttp.ClientSession() as session:
            async with session.get(f'{base_url(downstream)}/api/pairing') as response:
                assert response.status == 200
                assert await response.json() == upstream_control.pairing_result
            async with session.post(f'{base_url(downstream)}/api/pairing/start', json={}) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.start_pairing_result
            async with session.post(f'{base_url(downstream)}/api/pairing/cancel') as response:
                assert response.status == 200
                assert await response.json() == upstream_control.cancel_pairing_result
        assert upstream_control.calls == [
            ('pairing',),
            ('start_pairing',),
            ('cancel_pairing',),
            ('pairing',),
            ('start_pairing',),
            ('cancel_pairing',),
        ]
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_pairing_errors_map_to_gopro_error_and_400() -> None:
    upstream_control = FakeControl()
    upstream_control.errors['start_pairing'] = GoProError('pairing is not configured')
    upstream = await start_server(upstream_control)
    remote = RemoteControl(base_url(upstream))
    downstream = await start_server(remote)
    try:
        with pytest.raises(GoProError, match='^pairing is not configured$'):
            await remote.start_pairing()
        async with aiohttp.ClientSession() as session:
            async with session.post(f'{base_url(downstream)}/api/pairing/start', json={}) as response:
                assert response.status == 400
                assert await response.json() == {'error': 'pairing is not configured'}
        upstream_control.errors['cancel_pairing'] = CameraUnavailable('camera disconnected; reconnecting…')
        with pytest.raises(CameraUnavailable, match='^camera disconnected; reconnecting…$'):
            await remote.cancel_pairing()
        async with aiohttp.ClientSession() as session:
            async with session.post(f'{base_url(downstream)}/api/pairing/cancel') as response:
                assert response.status == 503
                assert await response.json() == {'error': 'camera disconnected; reconnecting…'}
    finally:
        await downstream.stop()
        await upstream.stop()


@pytest.mark.asyncio
async def test_remote_pairing_endpoints_forward_bearer_token() -> None:
    upstream_control = FakeControl()
    upstream = await start_server(upstream_control, auth_token='bridge-token')
    remote = RemoteControl(base_url(upstream), auth_token='bridge-token')
    downstream = await start_server(remote, auth_token='ui-token')
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f'{base_url(downstream)}/api/pairing') as response:
                assert response.status == 401
                assert await response.json() == {'error': 'unauthorized'}
            async with session.post(f'{base_url(downstream)}/api/pairing/start', json={}) as response:
                assert response.status == 401
                assert await response.json() == {'error': 'unauthorized'}
            headers = {'Authorization': 'Bearer ui-token'}
            async with session.get(f'{base_url(downstream)}/api/pairing', headers=headers) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.pairing_result
            async with session.post(
                f'{base_url(downstream)}/api/pairing/start',
                json={},
                headers=headers,
            ) as response:
                assert response.status == 200
                assert await response.json() == upstream_control.start_pairing_result
        assert upstream_control.calls == [('pairing',), ('start_pairing',)]
    finally:
        await downstream.stop()
        await upstream.stop()
