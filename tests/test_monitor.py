from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from gopro_live.web import MediaMtxMonitor, WebServer


class DummyControl:
    async def state(self) -> dict[str, Any]:
        return {'camera': {}}

    async def status(self) -> dict[str, Any]:
        return {'camera': {}}

    async def settings(self) -> dict[str, Any]:
        return {'settings': [], 'missing': []}

    async def set_setting(self, key: str, value: int | str, raw: bool = False) -> dict[str, Any]:
        return {'setting': {}}

    async def start_stream(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {'url': '', 'camera': {}}

    async def stream_progress(self) -> dict[str, Any]:
        return {'running': False, 'ok': None, 'events': []}

    async def stop_stream(self) -> dict[str, Any]:
        return {'camera': {}}

    async def release(self) -> None:
        return None

    async def sleep(self) -> None:
        return None

    async def capabilities(self, keys: list[str] | None = None) -> dict[str, Any]:
        return {}

    async def adapters(self) -> dict[str, Any]:
        return {'selected': None, 'adapters': []}

    async def set_adapter(self, adapter: str | None) -> dict[str, Any]:
        return {'selected': adapter, 'adapters': []}

    async def pairing(self) -> dict[str, Any]:
        return {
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

    async def start_pairing(self) -> dict[str, Any]:
        return await self.pairing()

    async def cancel_pairing(self) -> dict[str, Any]:
        return await self.pairing()


class FakeMonitor:
    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        self.payload = payload or {
            'available': True,
            'online': True,
            'path': 'live/gopro',
            'source': 'rtmpConn',
            'readers': 1,
            'tracks': [],
            'inbound_bytes': 100,
            'outbound_bytes': 200,
            'inbound_bps': 400.0,
            'outbound_bps': 800.0,
            'inbound_frames_in_error': 0,
        }
        self.calls = 0
        self.close_calls = 0

    async def stats(self) -> dict[str, Any]:
        self.calls += 1
        return self.payload

    async def close(self) -> None:
        self.close_calls += 1


class Upstream:
    def __init__(self) -> None:
        self.data: Any = {
            'name': 'live/gopro',
            'available': True,
            'online': True,
            'source': {'type': 'rtmpConn', 'id': 'abc'},
            'tracks2': [
                {'codec': 'H264', 'codecProps': {'width': 640, 'height': 360, 'profile': 'High', 'level': '3'}},
                {'codec': 'MPEG-4 Audio', 'codecProps': {'sampleRate': 48000, 'channelCount': 1}},
            ],
            'readerCount': 2,
            'inboundBytes': 1000,
            'outboundBytes': 500,
            'inboundFramesInError': 3,
        }
        self.status = 200
        self.raw_body: bytes | None = None
        self.delay = 0.0
        self.raw_paths: list[str] = []


@asynccontextmanager
async def monitor_upstream() -> AsyncIterator[tuple[str, Upstream]]:
    upstream = Upstream()

    async def get_path(request: web.Request) -> web.Response:
        upstream.raw_paths.append(request.raw_path)
        if upstream.delay:
            await asyncio.sleep(upstream.delay)
        if upstream.raw_body is not None:
            return web.Response(status=upstream.status, body=upstream.raw_body, content_type='application/json')
        if upstream.status != 200:
            return web.Response(status=upstream.status, text='error')
        return web.json_response(upstream.data)

    app = web.Application()
    app.router.add_get('/v3/paths/get/{tail:.*}', get_path)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = runner.addresses[0][1]
    try:
        yield f'http://127.0.0.1:{port}', upstream
    finally:
        await runner.cleanup()


@asynccontextmanager
async def running_server(**kwargs: Any) -> AsyncIterator[tuple[WebServer, str, aiohttp.ClientSession]]:
    server = WebServer(DummyControl(), host='127.0.0.1', port=0, **kwargs)  # type: ignore[arg-type]
    await server.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield server, f'http://127.0.0.1:{server.port}', session
    finally:
        await server.stop()


def unused_localhost_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.mark.asyncio
async def test_monitor_maps_stats_and_computes_rates() -> None:
    async with monitor_upstream() as (base, upstream):
        now = [10.0]
        monitor = MediaMtxMonitor(api_url=base, path='live/gopro', clock=lambda: now[0])
        try:
            first = await monitor.stats()
            assert first == {
                'available': True,
                'online': True,
                'path': 'live/gopro',
                'source': 'rtmpConn',
                'readers': 2,
                'tracks': [
                    {
                        'codec': 'H264',
                        'kind': 'video',
                        'width': 640,
                        'height': 360,
                        'profile': 'High',
                        'sample_rate': None,
                        'channels': None,
                    },
                    {
                        'codec': 'MPEG-4 Audio',
                        'kind': 'audio',
                        'width': None,
                        'height': None,
                        'profile': None,
                        'sample_rate': 48000,
                        'channels': 1,
                    },
                ],
                'inbound_bytes': 1000,
                'outbound_bytes': 500,
                'inbound_bps': None,
                'outbound_bps': None,
                'inbound_frames_in_error': 3,
            }
            assert upstream.raw_paths == ['/v3/paths/get/live/gopro']

            upstream.data['inboundBytes'] = 2000
            upstream.data['outboundBytes'] = 1500
            upstream.data['readerCount'] = 4
            now[0] = 12.0
            second = await monitor.stats()
            assert second['readers'] == 4
            assert second['inbound_bytes'] == 2000
            assert second['outbound_bytes'] == 1500
            assert second['inbound_bps'] == 4000.0
            assert second['outbound_bps'] == 4000.0
        finally:
            await monitor.close()

        encoded = MediaMtxMonitor(api_url=base, path='live/cam one')
        try:
            await encoded.stats()
            assert upstream.raw_paths[-1] == '/v3/paths/get/live/cam%20one'
        finally:
            await encoded.close()


@pytest.mark.asyncio
async def test_monitor_rate_resets_offline_negative_and_zero_dt() -> None:
    async with monitor_upstream() as (base, upstream):
        now = [10.0]
        monitor = MediaMtxMonitor(api_url=base, clock=lambda: now[0])
        try:
            upstream.data['inboundBytes'] = 1000
            upstream.data['outboundBytes'] = 1000
            first = await monitor.stats()
            assert first['inbound_bps'] is None
            assert first['outbound_bps'] is None

            upstream.data['online'] = False
            now[0] = 11.0
            offline = await monitor.stats()
            assert offline['available'] is True
            assert offline['online'] is False
            assert offline['inbound_bps'] is None
            assert offline['outbound_bps'] is None

            upstream.data['online'] = True
            upstream.data['inboundBytes'] = 1000
            upstream.data['outboundBytes'] = 1000
            now[0] = 12.0
            after_offline = await monitor.stats()
            assert after_offline['inbound_bps'] is None
            assert after_offline['outbound_bps'] is None

            upstream.data['inboundBytes'] = 500
            upstream.data['outboundBytes'] = 1000
            now[0] = 13.0
            negative = await monitor.stats()
            assert negative['inbound_bps'] is None
            assert negative['outbound_bps'] == 0.0

            upstream.data['inboundBytes'] = 1500
            upstream.data['outboundBytes'] = 1250
            now[0] = 14.0
            recovered = await monitor.stats()
            assert recovered['inbound_bps'] == 8000.0
            assert recovered['outbound_bps'] == 2000.0

            upstream.data['inboundBytes'] = 2000
            now[0] = 14.0
            zero_dt = await monitor.stats()
            assert zero_dt['inbound_bps'] is None
            assert zero_dt['outbound_bps'] is None

            upstream.data['inboundBytes'] = 2500
            upstream.data['outboundBytes'] = 1250
            now[0] = 15.0
            after_zero_dt = await monitor.stats()
            assert after_zero_dt['inbound_bps'] == 4000.0
            assert after_zero_dt['outbound_bps'] == 0.0
        finally:
            await monitor.close()


@pytest.mark.asyncio
async def test_monitor_returns_error_shape_on_failures() -> None:
    async with monitor_upstream() as (base, upstream):
        monitor = MediaMtxMonitor(api_url=base, timeout=0.05)
        try:
            upstream.status = 500
            failed = await monitor.stats()
            assert failed == {
                'available': False,
                'online': False,
                'error': 'HTTP 500',
                'tracks': [],
                'readers': 0,
                'inbound_bps': None,
                'outbound_bps': None,
            }

            upstream.status = 200
            upstream.raw_body = b'not json'
            invalid = await monitor.stats()
            assert invalid['available'] is False
            assert invalid['error'] == 'invalid JSON'
            assert invalid['tracks'] == []
            assert invalid['readers'] == 0
            assert invalid['inbound_bps'] is None

            upstream.raw_body = b'[1, 2, 3]'
            non_object = await monitor.stats()
            assert non_object['available'] is False
            assert non_object['error'] == 'invalid response'

            upstream.raw_body = None
            upstream.delay = 0.3
            timed_out = await monitor.stats()
            assert timed_out['available'] is False
            assert timed_out['error']
            assert timed_out['online'] is False
        finally:
            await monitor.close()

    port = unused_localhost_port()
    unreachable = MediaMtxMonitor(api_url=f'http://127.0.0.1:{port}')
    try:
        failed = await unreachable.stats()
        assert failed['available'] is False
        assert failed['error']
        assert failed['tracks'] == []
        assert failed['readers'] == 0
        assert failed['inbound_bps'] is None
        assert failed['outbound_bps'] is None
    finally:
        await unreachable.close()
        await unreachable.close()


@pytest.mark.asyncio
async def test_monitor_close_is_idempotent_and_reusable() -> None:
    async with monitor_upstream() as (base, _):
        monitor = MediaMtxMonitor(api_url=base)
        await monitor.close()
        await monitor.close()
        result = await monitor.stats()
        assert result['available'] is True
        session = monitor._session
        assert session is not None
        await monitor.close()
        assert monitor._session is None
        assert session.closed
        await monitor.close()


@pytest.mark.asyncio
async def test_api_monitor_with_fake_monitor_and_close_on_stop() -> None:
    monitor = FakeMonitor()
    server = WebServer(DummyControl(), host='127.0.0.1', port=0, monitor=monitor)  # type: ignore[arg-type]
    await server.start()
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f'http://127.0.0.1:{server.port}/api/monitor') as response:
                assert response.status == 200
                assert await response.json() == monitor.payload
        assert monitor.calls == 1
        assert monitor.close_calls == 0
    finally:
        await server.stop()
        await server.stop()
    assert monitor.close_calls == 1


@pytest.mark.asyncio
async def test_api_monitor_disabled_when_not_configured() -> None:
    async with running_server() as (_, base, session):
        async with session.get(f'{base}/api/monitor') as response:
            assert response.status == 200
            data = await response.json()
        assert data['available'] is False
        assert data['online'] is False
        assert data['error'] == 'monitor not configured'
        assert data['tracks'] == []
        assert data['readers'] == 0
        assert data['inbound_bps'] is None
        assert data['outbound_bps'] is None


@pytest.mark.asyncio
async def test_api_pairing_route_uses_dummy_control_snapshot() -> None:
    async with running_server() as (_, base, session):
        async with session.get(f'{base}/api/pairing') as response:
            assert response.status == 200
            payload = await response.json()
        assert payload['status'] == 'idle'
        assert payload['running'] is False
        assert payload['connected'] is False
        assert payload['events'] == []


@pytest.mark.asyncio
async def test_api_monitor_respects_auth() -> None:
    monitor = FakeMonitor()
    async with running_server(monitor=monitor, auth_token='secret') as (_, base, session):
        async with session.get(f'{base}/api/monitor') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        async with session.get(
            f'{base}/api/monitor',
            headers={'Authorization': 'Bearer secret'},
        ) as response:
            assert response.status == 200
            assert await response.json() == monitor.payload
    assert monitor.calls == 1


@pytest.mark.asyncio
async def test_api_monitor_closes_mediamtx_session_on_stop() -> None:
    async with monitor_upstream() as (base, _):
        monitor = MediaMtxMonitor(api_url=base)
        server = WebServer(DummyControl(), host='127.0.0.1', port=0, monitor=monitor)  # type: ignore[arg-type]
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f'http://127.0.0.1:{server.port}/api/monitor') as response:
                    assert response.status == 200
                    data = await response.json()
            assert data['available'] is True
            session_obj = monitor._session
            assert session_obj is not None
            await server.stop()
            assert monitor._session is None
            assert session_obj.closed
            await server.stop()
        finally:
            await server.stop()
