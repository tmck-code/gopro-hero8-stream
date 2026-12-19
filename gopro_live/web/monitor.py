from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _int_or(value: Any, default: int = 0) -> int:
    number = _as_int(value)
    return default if number is None else number


def _map_track(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    codec_raw = entry.get('codec')
    codec = str(codec_raw) if codec_raw is not None else ''
    props = entry.get('codecProps')
    if not isinstance(props, dict):
        props = {}
    lower = codec.lower()
    if 'audio' in lower or lower.startswith(('aac', 'opus', 'mp3', 'vorbis')):
        kind = 'audio'
    elif 'video' in lower or lower.startswith(('h264', 'h265', 'hevc', 'av1', 'vp8', 'vp9')):
        kind = 'video'
    else:
        kind = 'other'
    profile = props.get('profile')
    return {
        'codec': codec,
        'kind': kind,
        'width': _as_int(props.get('width')),
        'height': _as_int(props.get('height')),
        'profile': str(profile) if profile is not None else None,
        'sample_rate': _as_int(props.get('sampleRate')),
        'channels': _as_int(props.get('channelCount')),
    }


class MediaMtxMonitor:
    'Reads MediaMTX path stats and derives live ingest/egress bitrates'

    def __init__(
        self,
        api_url: str = 'http://127.0.0.1:9997',
        path: str = 'live/gopro',
        *,
        timeout: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.api_url = api_url.rstrip('/')
        self.path = path.strip('/')
        self.timeout = timeout
        self._clock = clock
        self._endpoint = f'{self.api_url}/v3/paths/get/{quote(self.path, safe="/")}'
        self._session: ClientSession | None = None
        self._prev_time: float | None = None
        self._prev_in: int | None = None
        self._prev_out: int | None = None

    async def close(self) -> None:
        session, self._session = self._session, None
        self._reset_rates()
        if session is not None and not session.closed:
            await session.close()

    def _get_session(self) -> ClientSession:
        if self._session is None or self._session.closed:
            self._session = ClientSession(timeout=ClientTimeout(total=self.timeout))
        return self._session

    def _reset_rates(self) -> None:
        self._prev_time = None
        self._prev_in = None
        self._prev_out = None

    @staticmethod
    def _error(message: str) -> dict[str, Any]:
        return {
            'available': False,
            'online': False,
            'error': message,
            'tracks': [],
            'readers': 0,
            'inbound_bps': None,
            'outbound_bps': None,
        }

    async def stats(self) -> dict[str, Any]:
        try:
            async with self._get_session().get(self._endpoint) as response:
                if response.status != 200:
                    self._reset_rates()
                    return self._error(f'HTTP {response.status}')
                try:
                    data = await response.json(content_type=None)
                except ValueError:
                    self._reset_rates()
                    return self._error('invalid JSON')
        except (ClientError, TimeoutError, OSError) as exc:
            self._reset_rates()
            return self._error(str(exc) or type(exc).__name__)
        if not isinstance(data, dict):
            self._reset_rates()
            return self._error('invalid response')
        return self._map(data)

    def _map(self, data: dict[str, Any]) -> dict[str, Any]:
        online = bool(data.get('online'))
        source = data.get('source')
        source_type = source.get('type') if isinstance(source, dict) else None
        inbound = _int_or(data.get('inboundBytes', data.get('bytesReceived')))
        outbound = _int_or(data.get('outboundBytes', data.get('bytesSent')))
        now = self._clock()
        inbound_bps: float | None = None
        outbound_bps: float | None = None
        if online and self._prev_time is not None and self._prev_in is not None and self._prev_out is not None:
            dt = now - self._prev_time
            if dt > 0:
                if inbound >= self._prev_in:
                    inbound_bps = float((inbound - self._prev_in) * 8 / dt)
                if outbound >= self._prev_out:
                    outbound_bps = float((outbound - self._prev_out) * 8 / dt)
        if online:
            self._prev_time = now
            self._prev_in = inbound
            self._prev_out = outbound
        else:
            self._reset_rates()
        tracks: list[dict[str, Any]] = []
        raw_tracks = data.get('tracks2')
        if isinstance(raw_tracks, list):
            for entry in raw_tracks:
                mapped = _map_track(entry)
                if mapped is not None:
                    tracks.append(mapped)
        return {
            'available': True,
            'online': online,
            'path': self.path,
            'source': source_type,
            'readers': _int_or(data.get('readerCount')),
            'tracks': tracks,
            'inbound_bytes': inbound,
            'outbound_bytes': outbound,
            'inbound_bps': inbound_bps,
            'outbound_bps': outbound_bps,
            'inbound_frames_in_error': _int_or(data.get('inboundFramesInError')),
        }
