from __future__ import annotations

from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout

from ..errors import CameraUnavailable, GoProError

_UNSET = object()


class RemoteControl:
    'Control adapter that forwards operations to a host-side camera bridge over HTTP'

    def __init__(self, base_url: str, *, timeout: float = 120.0, auth_token: str | None = None) -> None:
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self._headers: dict[str, str] = {}
        if auth_token:
            self._headers['Authorization'] = f'Bearer {auth_token}'
        self._session: ClientSession | None = None

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None and not session.closed:
            await session.close()

    def _get_session(self) -> ClientSession:
        if self._session is None or self._session.closed:
            self._session = ClientSession(timeout=ClientTimeout(total=self.timeout))
        return self._session

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = _UNSET,
        params: dict[str, str] | None = None,
        parse_json: bool = True,
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if self._headers:
            kwargs['headers'] = self._headers
        if json_body is not _UNSET:
            kwargs['json'] = json_body
        if params is not None:
            kwargs['params'] = params
        try:
            async with self._get_session().request(method, f'{self.base_url}{path}', **kwargs) as response:
                if response.status < 200 or response.status >= 300:
                    message = await self._error_message(response)
                    if response.status == 503:
                        raise CameraUnavailable(message)
                    raise GoProError(message)
                if not parse_json:
                    return None
                if response.status == 204:
                    return None
                return await response.json(content_type=None)
        except TimeoutError:
            raise
        except (ClientError, OSError) as exc:
            raise GoProError(f'camera bridge unreachable at {self.base_url}: {exc}') from exc

    @staticmethod
    async def _error_message(response: Any) -> str:
        try:
            data = await response.json(content_type=None)
        except ValueError:
            data = None
        if isinstance(data, dict) and 'error' in data:
            return str(data['error'])
        return f'camera bridge returned HTTP {response.status}'

    async def state(self) -> dict[str, Any]:
        return await self._request('GET', '/api/state')

    async def status(self) -> dict[str, Any]:
        return await self._request('GET', '/api/status')

    async def settings(self) -> dict[str, Any]:
        return await self._request('GET', '/api/settings')

    async def set_setting(self, key: str, value: int | str, raw: bool = False) -> dict[str, Any]:
        encoded = quote(key, safe='')
        return await self._request(
            'POST',
            f'/api/settings/{encoded}',
            json_body={'value': value, 'raw': raw},
        )

    async def start_stream(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request('POST', '/api/stream/start', json_body=payload or {})

    async def stream_progress(self) -> dict[str, Any]:
        return await self._request('GET', '/api/stream/progress')

    async def stop_stream(self) -> dict[str, Any]:
        return await self._request('POST', '/api/stream/stop', json_body={})

    async def release(self) -> None:
        await self._request('POST', '/api/stream/release', json_body={}, parse_json=False)

    async def sleep(self) -> None:
        await self._request('POST', '/api/camera/sleep', json_body={}, parse_json=False)

    async def capabilities(self, keys: list[str] | None = None) -> dict[str, Any]:
        params = None if keys is None else {'keys': ','.join(keys)}
        return await self._request('GET', '/api/capabilities', params=params)

    async def adapters(self) -> dict[str, Any]:
        return await self._request('GET', '/api/adapters')

    async def set_adapter(self, adapter: str | None) -> dict[str, Any]:
        return await self._request('POST', '/api/adapter', json_body={'adapter': adapter})

    async def pairing(self) -> dict[str, Any]:
        return await self._request('GET', '/api/pairing')

    async def start_pairing(self) -> dict[str, Any]:
        return await self._request('POST', '/api/pairing/start', json_body={})

    async def cancel_pairing(self) -> dict[str, Any]:
        return await self._request('POST', '/api/pairing/cancel', json_body={})
