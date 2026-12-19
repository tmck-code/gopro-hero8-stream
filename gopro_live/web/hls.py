from __future__ import annotations

import logging

from aiohttp import ClientConnectionResetError, ClientError, ClientSession, ClientTimeout, web

logger = logging.getLogger(__name__)

_CLIENT_WRITE_ERRORS = (
    ClientConnectionResetError,
    ConnectionResetError,
    BrokenPipeError,
    ClientError,
    OSError,
)

_PASS_RESPONSE_HEADERS = (
    'Content-Type',
    'Cache-Control',
    'Content-Length',
    'Content-Range',
    'Accept-Ranges',
    'ETag',
    'Last-Modified',
)

_PASS_REQUEST_HEADERS = (
    'Range',
    'Cookie',
    'If-None-Match',
    'If-Modified-Since',
)


def rewrite_location(location: str) -> str:
    'Map same-origin upstream paths under /hls while leaving external URLs alone'
    if not location.startswith('/') or location.startswith('//'):
        return location
    if location == '/hls' or location.startswith('/hls/'):
        return location
    return f'/hls{location}'


def rewrite_cookie(cookie: str) -> str:
    'Make upstream cookies usable over plain LAN HTTP under the /hls path'
    parts = [part.strip() for part in cookie.split(';') if part.strip()]
    if not parts:
        return cookie
    out = [parts[0]]
    for attr in parts[1:]:
        name, _, value = attr.partition('=')
        key = name.strip().lower()
        if key in ('secure', 'partitioned'):
            continue
        if key == 'samesite':
            if value.strip().lower() == 'none':
                out.append('SameSite=Lax')
            else:
                out.append(attr)
            continue
        if key == 'path':
            path = value.strip()
            if path.startswith('/') and path != '/' and not path.startswith('/hls'):
                out.append(f'{name.strip()}=/hls{path}')
            else:
                out.append(f'{name.strip()}={path}')
            continue
        out.append(attr)
    return '; '.join(out)


class HlsProxy:
    'Same-origin reverse proxy for the upstream HLS playlist and segments'

    def __init__(self, upstream: str, *, timeout: float = 15.0) -> None:
        self.base_url = upstream.rstrip('/')
        self.timeout = timeout
        self._session: ClientSession | None = None

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None and not session.closed:
            await session.close()

    def _get_session(self) -> ClientSession:
        if self._session is None or self._session.closed:
            self._session = ClientSession(timeout=ClientTimeout(total=self.timeout))
        return self._session

    async def handle(self, request: web.Request, tail: str) -> web.StreamResponse:
        url = f'{self.base_url}/{tail}'
        if request.query_string:
            url = f'{url}?{request.query_string}'
        headers = {
            name: request.headers[name]
            for name in _PASS_REQUEST_HEADERS
            if name in request.headers
        }
        try:
            upstream = await self._get_session().request(
                request.method,
                url,
                headers=headers,
                allow_redirects=False,
            )
        except (ClientError, TimeoutError, OSError) as exc:
            return web.json_response(
                {'error': f'HLS upstream unreachable at {self.base_url}: {exc}'},
                status=502,
            )
        async with upstream:
            response = web.StreamResponse(status=upstream.status)
            for name in _PASS_RESPONSE_HEADERS:
                for value in upstream.headers.getall(name, []):
                    response.headers.add(name, value)
            location = upstream.headers.get('Location')
            if location is not None:
                response.headers['Location'] = rewrite_location(location)
            for cookie in upstream.headers.getall('Set-Cookie', []):
                response.headers.add('Set-Cookie', rewrite_cookie(cookie))
            try:
                await response.prepare(request)
            except _CLIENT_WRITE_ERRORS as exc:
                logger.debug('HLS client disconnected before response for %s: %s', url, exc)
                return response
            if request.method != 'HEAD':
                try:
                    async for chunk in upstream.content.iter_chunked(65536):
                        await response.write(chunk)
                except _CLIENT_WRITE_ERRORS as exc:
                    logger.debug('HLS stream ended early for %s: %s', url, exc)
                    return response
            try:
                await response.write_eof()
            except _CLIENT_WRITE_ERRORS as exc:
                logger.debug('HLS client disconnected at end of %s: %s', url, exc)
            return response
