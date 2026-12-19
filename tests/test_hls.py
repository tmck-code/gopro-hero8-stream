from __future__ import annotations

import asyncio
import logging
import socket
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import pytest
from aiohttp import ClientConnectionResetError, web
from aiohttp.test_utils import make_mocked_request
from multidict import CIMultiDict

from gopro_live.web import HlsProxy, WebServer
from gopro_live.web.hls import rewrite_cookie, rewrite_location

PLAYLIST = (
    '#EXTM3U\n'
    '#EXT-X-VERSION:3\n'
    '#EXT-X-TARGETDURATION:2\n'
    '#EXTINF:2.0,\n'
    'main_stream.m3u8\n'
)
SEGMENT = b'0123456789' * 10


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
        return {'selected': None, 'adapters': []}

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


class Upstream:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.slow_closed = asyncio.Event()


@asynccontextmanager
async def upstream_server() -> AsyncIterator[tuple[str, Upstream]]:
    upstream = Upstream()

    @web.middleware
    async def record(request: web.Request, handler: Any) -> web.StreamResponse:
        upstream.requests.append(
            {
                'method': request.method,
                'path': request.path,
                'query': request.query_string,
                'cookie': request.headers.get('Cookie'),
                'range': request.headers.get('Range'),
            },
        )
        return await handler(request)

    async def index(request: web.Request) -> web.Response:
        if request.query.get('cookieCheck') != '1' or 'cookieCheck=1' not in (request.headers.get('Cookie') or ''):
            response = web.Response(status=302)
            response.headers['Location'] = '/live/gopro/index.m3u8?cookieCheck=1'
            response.headers.add('Set-Cookie', 'cookieCheck=1; HttpOnly; Secure; SameSite=None; Partitioned')
            return response
        response = web.Response(
            status=200,
            body=PLAYLIST.encode(),
            headers={
                'Content-Type': 'application/vnd.apple.mpegurl',
                'Cache-Control': 'no-cache',
            },
        )
        response.headers.add('Set-Cookie', 'hlsSession=abc123; HttpOnly; Secure; SameSite=None; Partitioned')
        return response

    async def cookies(request: web.Request) -> web.Response:
        response = web.Response(status=200, body=b'ok', headers={'Content-Type': 'text/plain'})
        response.headers.add('Set-Cookie', 'a=1; HttpOnly; Secure; SameSite=None; Partitioned')
        response.headers.add('Set-Cookie', 'b=2; Path=/live/gopro; Secure; SameSite=None; HttpOnly; Max-Age=60')
        return response

    async def segment(request: web.Request) -> web.Response:
        headers = {
            'Accept-Ranges': 'bytes',
            'ETag': '"seg-1"',
            'Last-Modified': 'Wed, 21 Oct 2015 07:28:00 GMT',
            'Cache-Control': 'no-cache',
        }
        if request.method == 'HEAD':
            return web.Response(
                status=200,
                headers={'Content-Type': 'video/mp2t', 'Content-Length': '100', **headers},
            )
        if request.headers.get('Range') == 'bytes=0-9':
            return web.Response(
                status=206,
                body=SEGMENT[:10],
                headers={
                    'Content-Type': 'video/mp2t',
                    'Content-Range': 'bytes 0-9/100',
                    'Content-Length': '10',
                    **headers,
                },
            )
        return web.Response(
            status=200,
            body=SEGMENT,
            headers={'Content-Type': 'video/mp2t', 'Content-Length': '100', **headers},
        )

    async def external_redirect(request: web.Request) -> web.Response:
        return web.Response(status=302, headers={'Location': 'https://example.com/live/x'})

    async def slow(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(status=200, headers={'Content-Type': 'video/mp2t'})
        await response.prepare(request)
        try:
            for _ in range(400):
                await response.write(b'x' * 65536)
                await asyncio.sleep(0.005)
        except (ConnectionResetError, OSError):
            upstream.slow_closed.set()
            return response
        except asyncio.CancelledError:
            upstream.slow_closed.set()
            raise
        return response

    app = web.Application(middlewares=[record])
    app.router.add_get('/live/gopro/index.m3u8', index)
    app.router.add_get('/live/gopro/cookies', cookies)
    app.router.add_get('/live/gopro/segment.ts', segment)
    app.router.add_get('/live/gopro/external', external_redirect)
    app.router.add_get('/live/gopro/slow.ts', slow)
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


def test_rewrite_helpers() -> None:
    assert rewrite_location('/live/gopro/index.m3u8?cookieCheck=1') == '/hls/live/gopro/index.m3u8?cookieCheck=1'
    assert rewrite_location('/hls/live/gopro/index.m3u8') == '/hls/live/gopro/index.m3u8'
    assert rewrite_location('https://example.com/live/x') == 'https://example.com/live/x'
    assert rewrite_location('//cdn.example.com/x') == '//cdn.example.com/x'
    assert rewrite_location('main_stream.m3u8') == 'main_stream.m3u8'
    assert (
        rewrite_cookie('hlsSession=abc; HttpOnly; Secure; SameSite=None; Partitioned')
        == 'hlsSession=abc; HttpOnly; SameSite=Lax'
    )
    assert rewrite_cookie('a=1; Path=/; Secure') == 'a=1; Path=/'
    assert rewrite_cookie('b=2; Path=/live/gopro; HttpOnly') == 'b=2; Path=/hls/live/gopro; HttpOnly'
    assert rewrite_cookie('c=3; SameSite=Strict') == 'c=3; SameSite=Strict'


@pytest.mark.asyncio
async def test_hls_index_redirect_cookie_flow() -> None:
    async with upstream_server() as (upstream_url, upstream):
        async with running_server(hls_upstream=upstream_url) as (_, base, session):
            async with session.get(f'{base}/hls/live/gopro/index.m3u8', allow_redirects=False) as response:
                assert response.status == 302
                assert response.headers['Location'] == '/hls/live/gopro/index.m3u8?cookieCheck=1'
                cookies = response.headers.getall('Set-Cookie')
                assert len(cookies) == 1
                assert cookies[0].startswith('cookieCheck=1')
                assert 'HttpOnly' in cookies[0]
                assert 'SameSite=Lax' in cookies[0]
                assert 'Secure' not in cookies[0]
                assert 'Partitioned' not in cookies[0]
                assert 'SameSite=None' not in cookies[0]
            assert upstream.requests[-1] == {
                'method': 'GET',
                'path': '/live/gopro/index.m3u8',
                'query': '',
                'cookie': None,
                'range': None,
            }

            async with session.get(
                f'{base}/hls/live/gopro/index.m3u8?cookieCheck=1',
                headers={'Cookie': 'cookieCheck=1'},
            ) as response:
                assert response.status == 200
                assert response.headers['Content-Type'] == 'application/vnd.apple.mpegurl'
                assert response.headers['Cache-Control'] == 'no-cache'
                assert await response.text() == PLAYLIST
                cookies = response.headers.getall('Set-Cookie')
                assert len(cookies) == 1
                assert cookies[0].startswith('hlsSession=abc123')
                assert 'HttpOnly' in cookies[0]
                assert 'SameSite=Lax' in cookies[0]
                assert 'Secure' not in cookies[0]
                assert 'Partitioned' not in cookies[0]
                assert 'SameSite=None' not in cookies[0]
            assert upstream.requests[-1] == {
                'method': 'GET',
                'path': '/live/gopro/index.m3u8',
                'query': 'cookieCheck=1',
                'cookie': 'cookieCheck=1',
                'range': None,
            }


@pytest.mark.asyncio
async def test_hls_multiple_set_cookie_and_path_rewrite() -> None:
    async with upstream_server() as (upstream_url, _):
        async with running_server(hls_upstream=upstream_url) as (_, base, session):
            async with session.get(f'{base}/hls/live/gopro/cookies') as response:
                assert response.status == 200
                cookies = response.headers.getall('Set-Cookie')
                assert cookies == [
                    'a=1; HttpOnly; SameSite=Lax',
                    'b=2; Path=/hls/live/gopro; SameSite=Lax; HttpOnly; Max-Age=60',
                ]


@pytest.mark.asyncio
async def test_hls_segment_range_head_and_external_redirect() -> None:
    async with upstream_server() as (upstream_url, upstream):
        async with running_server(hls_upstream=upstream_url) as (_, base, session):
            async with session.get(f'{base}/hls/live/gopro/segment.ts') as response:
                assert response.status == 200
                assert await response.read() == SEGMENT
                assert response.headers['Content-Type'] == 'video/mp2t'
                assert response.headers['Content-Length'] == '100'
                assert response.headers['Accept-Ranges'] == 'bytes'
                assert response.headers['ETag'] == '"seg-1"'
                assert response.headers['Last-Modified'] == 'Wed, 21 Oct 2015 07:28:00 GMT'
                assert response.headers['Cache-Control'] == 'no-cache'

            async with session.get(
                f'{base}/hls/live/gopro/segment.ts',
                headers={'Range': 'bytes=0-9'},
            ) as response:
                assert response.status == 206
                assert await response.read() == SEGMENT[:10]
                assert response.headers['Content-Range'] == 'bytes 0-9/100'
                assert response.headers['Content-Length'] == '10'
            assert upstream.requests[-1]['range'] == 'bytes=0-9'

            async with session.head(f'{base}/hls/live/gopro/segment.ts') as response:
                assert response.status == 200
                assert await response.read() == b''
            assert upstream.requests[-1]['method'] == 'HEAD'

            async with session.get(f'{base}/hls/live/gopro/external', allow_redirects=False) as response:
                assert response.status == 302
                assert response.headers['Location'] == 'https://example.com/live/x'


@pytest.mark.asyncio
async def test_hls_upstream_unreachable_returns_502_json() -> None:
    port = unused_localhost_port()
    async with running_server(hls_upstream=f'http://127.0.0.1:{port}') as (_, base, session):
        async with session.get(f'{base}/hls/live/gopro/index.m3u8') as response:
            assert response.status == 502
            assert response.content_type == 'application/json'
            data = await response.json()
            assert 'error' in data
            assert f'http://127.0.0.1:{port}' in data['error']


@pytest.mark.asyncio
async def test_hls_disabled_without_upstream() -> None:
    async with running_server() as (_, base, session):
        for path in ('/hls/live/gopro/index.m3u8', '/hls/'):
            async with session.get(f'{base}{path}') as response:
                assert response.status == 404


@pytest.mark.asyncio
async def test_hls_respects_auth_token() -> None:
    async with upstream_server() as (upstream_url, _):
        async with running_server(hls_upstream=upstream_url, auth_token='secret') as (_, base, session):
            async with session.get(f'{base}/hls/live/gopro/index.m3u8', allow_redirects=False) as response:
                assert response.status == 401
                assert response.content_type == 'application/json'
                assert await response.json() == {'error': 'unauthorized'}
            async with session.get(
                f'{base}/hls/live/gopro/index.m3u8',
                headers={'Authorization': 'Bearer secret'},
                allow_redirects=False,
            ) as response:
                assert response.status == 302
                assert response.headers['Location'] == '/hls/live/gopro/index.m3u8?cookieCheck=1'


@pytest.mark.asyncio
async def test_web_server_stop_closes_hls_proxy_session() -> None:
    async with upstream_server() as (upstream_url, _):
        server = WebServer(DummyControl(), host='127.0.0.1', port=0, hls_upstream=upstream_url)  # type: ignore[arg-type]
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f'http://127.0.0.1:{server.port}/hls/live/gopro/segment.ts') as response:
                    assert response.status == 200
                    await response.read()
            assert server.hls_proxy is not None
            proxy = server.hls_proxy
            assert proxy._session is not None
            await server.stop()
            assert proxy._session is None
            await server.stop()
            assert proxy._session is None
        finally:
            await server.stop()
    proxy = HlsProxy('http://127.0.0.1:1')
    await proxy.close()
    await proxy.close()


@pytest.mark.asyncio
async def test_dashboard_references_live_preview_and_local_hls_js() -> None:
    async with running_server() as (_, base, session):
        async with session.get(f'{base}/') as response:
            assert response.status == 200
            html = await response.text()
        assert 'id="stream-video"' in html
        assert 'id="preview-overlay"' in html
        assert 'id="preview-message"' in html
        assert '<video id="stream-video" muted playsinline autoplay>' in html
        assert 'controls autoplay' not in html
        assert '/static/hls.min.js' in html
        assert html.index('/static/hls.min.js') < html.index('/static/app.js')
        assert 'http://' not in html
        assert 'https://' not in html

        async with session.get(f'{base}/static/hls.min.js') as response:
            assert response.status == 200
            assert 'javascript' in response.headers['Content-Type'].lower()
            js = await response.text()
        assert js.startswith('/*! hls.js v1.7.5')
        assert 'Apache-2.0' in js[:300]
        assert len(js) > 100_000

        async with session.get(f'{base}/static/HLS_JS_LICENSE.txt') as response:
            assert response.status == 200
            license_text = await response.text()
        assert 'Apache' in license_text
        assert '1.7.5' in license_text


class FakeHlsContent:
    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        yield b'segment-chunk'


class FakeHlsUpstream:
    def __init__(self, on_exit: Any) -> None:
        self.status = 200
        self.headers = CIMultiDict({'Content-Type': 'video/mp2t'})
        self.content = FakeHlsContent()
        self.on_exit = on_exit

    async def __aenter__(self) -> FakeHlsUpstream:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        self.on_exit()
        return False


class FakeHlsSession:
    def __init__(self, response: FakeHlsUpstream) -> None:
        self.response = response

    async def request(self, *args: Any, **kwargs: Any) -> FakeHlsUpstream:
        return self.response


class FailingStreamResponse:
    stage = 'prepare'

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.headers = CIMultiDict()

    async def prepare(self, request: Any) -> None:
        if self.stage == 'prepare':
            raise ClientConnectionResetError('Cannot write to closing transport')

    async def write(self, chunk: bytes) -> None:
        if self.stage == 'write':
            raise ClientConnectionResetError('Cannot write to closing transport')

    async def write_eof(self) -> None:
        if self.stage == 'write_eof':
            raise ClientConnectionResetError('Cannot write to closing transport')


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['prepare', 'write', 'write_eof'])
async def test_hls_proxy_handles_client_abort_at_each_write_stage(
    stage: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    proxy = HlsProxy('http://upstream.test')
    request = make_mocked_request('GET', '/hls/live/gopro/segment.ts')
    closed = {'value': False}

    def mark_closed() -> None:
        closed['value'] = True

    upstream = FakeHlsUpstream(mark_closed)
    monkeypatch.setattr(proxy, '_get_session', lambda: FakeHlsSession(upstream))
    FailingStreamResponse.stage = stage
    monkeypatch.setattr(web, 'StreamResponse', FailingStreamResponse)
    try:
        with caplog.at_level(logging.DEBUG, logger='gopro_live.web.hls'):
            result = await proxy.handle(request, 'live/gopro/segment.ts')
    finally:
        await proxy.close()
    assert isinstance(result, FailingStreamResponse)
    assert closed['value'] is True
    hls_records = [record for record in caplog.records if record.name == 'gopro_live.web.hls']
    assert hls_records
    assert all(record.levelno == logging.DEBUG for record in hls_records)


@pytest.mark.asyncio
async def test_hls_proxy_aborted_socket_closes_upstream_without_error_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    async with upstream_server() as (upstream_url, upstream):
        async with running_server(hls_upstream=upstream_url) as (_, base, session):
            port = int(base.rsplit(':', 1)[1])
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            writer.write(
                b'GET /hls/live/gopro/slow.ts HTTP/1.1\r\n'
                b'Host: 127.0.0.1\r\n'
                b'Connection: close\r\n\r\n',
            )
            await writer.drain()
            head = await asyncio.wait_for(reader.read(4096), timeout=5)
            assert head.startswith(b'HTTP/1.1 200')
            sock = writer.get_extra_info('socket')
            if sock is not None:
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                except OSError:
                    pass
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            await asyncio.wait_for(upstream.slow_closed.wait(), timeout=10)
            async with session.get(f'{base}/api/health') as response:
                assert response.status == 200
    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not errors, [(record.name, record.getMessage()) for record in errors]
