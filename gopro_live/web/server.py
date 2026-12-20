from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from ..errors import CameraUnavailable, GoProError
from .audio import AudioProcessor
from .hls import HlsProxy
from .monitor import MediaMtxMonitor
from .service import Control

logger = logging.getLogger(__name__)

RequestHandler = Callable[[web.Request], Awaitable[web.StreamResponse]]


@web.middleware
async def _api_error_middleware(request: web.Request, handler: RequestHandler) -> web.StreamResponse:
    if not request.path.startswith('/api/'):
        return await handler(request)
    try:
        return await handler(request)
    except CameraUnavailable as exc:
        return web.json_response({'error': str(exc)}, status=503)
    except GoProError as exc:
        return web.json_response({'error': str(exc)}, status=400)
    except TimeoutError:
        return web.json_response({'error': 'timed out waiting for the camera'}, status=504)
    except KeyError as exc:
        message = str(exc.args[0]) if exc.args else 'missing field'
        return web.json_response({'error': message}, status=400)
    except ValueError as exc:
        return web.json_response({'error': str(exc)}, status=400)
    except web.HTTPException as exc:
        message = exc.reason or str(exc)
        if exc.status == 404:
            message = 'not found'
        elif exc.status == 405:
            message = 'method not allowed'
        return web.json_response({'error': message}, status=exc.status)
    except Exception:
        logger.exception('unhandled error in API request %s %s', request.method, request.path)
        return web.json_response({'error': 'internal error'}, status=500)


async def _json_body(request: web.Request, *, empty_ok: bool = False) -> dict[str, Any]:
    raw = await request.read()
    if not raw.strip():
        if empty_ok:
            return {}
        raise ValueError('invalid JSON body')
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError('invalid JSON body') from None
    if not isinstance(data, dict):
        raise ValueError('JSON body must be an object')  # noqa: TRY004
    return data


class WebServer:
    'Local aiohttp server exposing the camera control API and static dashboard'

    def __init__(
        self,
        control: Control,
        host: str = '0.0.0.0',
        port: int = 8080,
        static_dir: Path | None = None,
        *,
        serve_ui: bool = True,
        auth_token: str | None = None,
        hls_upstream: str | None = None,
        monitor: MediaMtxMonitor | None = None,
    ) -> None:
        self.control = control
        self.host = host
        self.port = port
        self.static_dir = Path(static_dir) if static_dir is not None else Path(__file__).parent / 'static'
        self.serve_ui = serve_ui
        self.auth_token = auth_token
        self.hls_proxy: HlsProxy | None = HlsProxy(hls_upstream) if hls_upstream else None
        self.monitor = monitor
        rtmp_url = os.environ.get('MEDIAMTX_RTMP_URL', 'rtmp://127.0.0.1:1935') if serve_ui else None
        self.audio_processor: AudioProcessor | None = AudioProcessor(rtmp_url) if serve_ui else None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._control_closed = False
        self._hls_closed = False
        self._monitor_closed = False
        self._audio_closed = False

    @staticmethod
    def _unauthorized() -> web.Response:
        return web.json_response({'error': 'unauthorized'}, status=401)

    def _authorized(self, request: web.Request) -> bool:
        if not self.auth_token:
            return True
        header = request.headers.get('Authorization')
        if not header or not header.strip():
            return False
        parts = header.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != 'bearer':
            return False
        provided = parts[1].strip()
        if not provided:
            return False
        return secrets.compare_digest(provided.encode(), self.auth_token.encode())

    def _auth_middleware(self) -> Any:
        @web.middleware
        async def middleware(request: web.Request, handler: RequestHandler) -> web.StreamResponse:
            if not self._authorized(request):
                return self._unauthorized()
            return await handler(request)

        return middleware

    @property
    def urls(self) -> list[str]:
        if self._runner is None:
            return []
        urls = []
        for host, port in self._runner.addresses:
            display = '127.0.0.1' if host in ('0.0.0.0', '::', '') else host
            if ':' in display:
                display = f'[{display}]'
            urls.append(f'http://{display}:{port}')
        return urls

    def create_app(self) -> web.Application:
        middlewares: list[Any] = [_api_error_middleware]
        if self.auth_token:
            middlewares.insert(0, self._auth_middleware())
        app = web.Application(middlewares=middlewares)
        if self.serve_ui:
            app.router.add_get('/', self._index)
        app.router.add_get('/api/health', self._health)
        app.router.add_get('/api/monitor', self._monitor_stats)
        app.router.add_get('/api/state', self._state)
        app.router.add_get('/api/status', self._status)
        app.router.add_get('/api/settings', self._settings)
        app.router.add_get('/api/capabilities', self._capabilities)
        app.router.add_get('/api/adapters', self._adapters)
        app.router.add_post('/api/adapter', self._set_adapter)
        app.router.add_get('/api/pairing', self._pairing)
        app.router.add_post('/api/pairing/start', self._start_pairing)
        app.router.add_post('/api/pairing/cancel', self._cancel_pairing)
        app.router.add_post('/api/settings/{key}', self._set_setting)
        app.router.add_put('/api/settings/{key}', self._set_setting)
        app.router.add_post('/api/stream/start', self._start_stream)
        app.router.add_get('/api/stream/progress', self._stream_progress)
        app.router.add_post('/api/stream/stop', self._stop_stream)
        app.router.add_post('/api/stream/release', self._release)
        app.router.add_post('/api/camera/sleep', self._sleep)
        app.router.add_get('/api/audio-processing', self._audio_processing)
        app.router.add_post('/api/audio-processing', self._configure_audio_processing)
        if self.hls_proxy is not None:
            app.router.add_get('/hls/{tail:.*}', self._hls)
        if self.serve_ui:
            app.router.add_static('/static/', self.static_dir, name='static')
        return app

    async def start(self) -> None:
        if self._runner is not None:
            return
        runner = web.AppRunner(self.create_app())
        await runner.setup()
        try:
            site = web.TCPSite(runner, self.host, self.port)
            await site.start()
        except Exception:
            await runner.cleanup()
            raise
        self._runner = runner
        self._site = site
        if runner.addresses:
            self.port = runner.addresses[0][1]

    async def stop(self) -> None:
        runner, self._runner = self._runner, None
        self._site = None
        if runner is not None:
            await runner.cleanup()
        if not self._control_closed:
            closer = getattr(self.control, 'close', None)
            if callable(closer):
                result = closer()
                if inspect.isawaitable(result):
                    await result
            self._control_closed = True
        if not self._hls_closed and self.hls_proxy is not None:
            await self.hls_proxy.close()
            self._hls_closed = True
        if not self._monitor_closed and self.monitor is not None:
            closer = getattr(self.monitor, 'close', None)
            if callable(closer):
                result = closer()
                if inspect.isawaitable(result):
                    await result
            self._monitor_closed = True
        if not self._audio_closed and self.audio_processor is not None:
            await self.audio_processor.close()
            self._audio_closed = True

    async def run(self) -> None:
        await self.start()
        try:
            await asyncio.Event().wait()
        finally:
            await self.stop()

    async def _index(self, request: web.Request) -> web.FileResponse:
        path = self.static_dir / 'index.html'
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def _hls(self, request: web.Request) -> web.StreamResponse:
        if self.hls_proxy is None:
            raise web.HTTPNotFound()
        return await self.hls_proxy.handle(request, request.match_info.get('tail', ''))

    async def _health(self, request: web.Request) -> web.Response:
        return web.json_response({'ok': True})

    async def _audio_processing(self, request: web.Request) -> web.Response:
        if self.audio_processor is None:
            return web.json_response({
                'available': False,
                'denoise': 0,
                'rumble_hz': 0,
                'rumble_amount': 50,
                'enabled': False,
                'running': False,
            })
        return web.json_response(self.audio_processor.snapshot())

    async def _configure_audio_processing(self, request: web.Request) -> web.Response:
        if self.audio_processor is None:
            raise GoProError('server-side audio processing is not available')
        body = await _json_body(request)
        current = self.audio_processor.snapshot()
        try:
            denoise = int(body.get('denoise', current['denoise']))
            rumble_hz = int(body.get('rumble_hz', current['rumble_hz']))
            rumble_amount = int(body.get('rumble_amount', current['rumble_amount']))
        except (TypeError, ValueError):
            raise ValueError('denoise, rumble_hz and rumble_amount must be integers') from None
        return web.json_response(
            await self.audio_processor.configure(denoise, rumble_hz, rumble_amount),
        )

    async def _monitor_stats(self, request: web.Request) -> web.Response:
        if self.monitor is None:
            return web.json_response(
                {
                    'available': False,
                    'online': False,
                    'error': 'monitor not configured',
                    'tracks': [],
                    'readers': 0,
                    'inbound_bps': None,
                    'outbound_bps': None,
                },
            )
        return web.json_response(await self.monitor.stats())

    async def _state(self, request: web.Request) -> web.Response:
        return web.json_response(await self.control.state())

    async def _status(self, request: web.Request) -> web.Response:
        return web.json_response(await self.control.status())

    async def _settings(self, request: web.Request) -> web.Response:
        return web.json_response(await self.control.settings())

    async def _capabilities(self, request: web.Request) -> web.Response:
        keys_param = request.query.get('keys')
        keys = None if keys_param is None else [part.strip() for part in keys_param.split(',') if part.strip()]
        return web.json_response(await self.control.capabilities(keys))

    async def _adapters(self, request: web.Request) -> web.Response:
        return web.json_response(await self.control.adapters())

    async def _set_adapter(self, request: web.Request) -> web.Response:
        body = await _json_body(request, empty_ok=True)
        adapter = body.get('adapter')
        if adapter is not None and not isinstance(adapter, str):
            raise ValueError('adapter must be a string or null')  # noqa: TRY004
        return web.json_response(await self.control.set_adapter(adapter))

    async def _pairing(self, request: web.Request) -> web.Response:
        return web.json_response(await self.control.pairing())

    async def _start_pairing(self, request: web.Request) -> web.Response:
        await _json_body(request, empty_ok=True)
        return web.json_response(await self.control.start_pairing())

    async def _cancel_pairing(self, request: web.Request) -> web.Response:
        await _json_body(request, empty_ok=True)
        return web.json_response(await self.control.cancel_pairing())

    async def _set_setting(self, request: web.Request) -> web.Response:
        body = await _json_body(request)
        if 'value' not in body:
            raise ValueError('missing value')
        raw = body.get('raw', False)
        if not isinstance(raw, bool):
            raise ValueError('raw must be true or false')  # noqa: TRY004
        result = await self.control.set_setting(request.match_info['key'], body['value'], raw)
        return web.json_response(result)

    async def _start_stream(self, request: web.Request) -> web.Response:
        body = await _json_body(request, empty_ok=True)
        return web.json_response(await self.control.start_stream(body))

    async def _stream_progress(self, request: web.Request) -> web.Response:
        return web.json_response(await self.control.stream_progress())

    async def _stop_stream(self, request: web.Request) -> web.Response:
        return web.json_response(await self.control.stop_stream())

    async def _release(self, request: web.Request) -> web.Response:
        await self.control.release()
        return web.json_response({'ok': True})

    async def _sleep(self, request: web.Request) -> web.Response:
        await self.control.sleep()
        return web.json_response({'ok': True})
