from __future__ import annotations

import asyncio
from dataclasses import fields
from typing import Any, Protocol

from ..adapters import AdapterController
from ..camera import GoProCamera
from ..console import Console, NullConsole
from ..errors import GoProError
from ..pairing import PairingController
from ..protocol import LENSES, WINDOW_SIZES
from ..settings import CATALOG, Setting, SettingCatalog
from ..stream import StreamController, StreamOptions


class Control(Protocol):
    'Operations exposed by the web control surface'

    async def state(self) -> dict[str, Any]: ...

    async def status(self) -> dict[str, Any]: ...

    async def settings(self) -> dict[str, Any]: ...

    async def set_setting(self, key: str, value: int | str, raw: bool = False) -> dict[str, Any]: ...

    async def start_stream(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def stream_progress(self) -> dict[str, Any]: ...

    async def stop_stream(self) -> dict[str, Any]: ...

    async def release(self) -> None: ...

    async def sleep(self) -> None: ...

    async def capabilities(self, keys: list[str] | None = None) -> dict[str, Any]: ...

    async def adapters(self) -> dict[str, Any]: ...

    async def set_adapter(self, adapter: str | None) -> dict[str, Any]: ...

    async def pairing(self) -> dict[str, Any]: ...

    async def start_pairing(self) -> dict[str, Any]: ...

    async def cancel_pairing(self) -> dict[str, Any]: ...


_STREAM_OPTION_KEYS = frozenset(field.name for field in fields(StreamOptions))


class CameraWebService:
    'Serializes BLE access for the web UI and shapes camera data for JSON responses'

    def __init__(
        self,
        camera: GoProCamera,
        stream: StreamController,
        catalog: SettingCatalog = CATALOG,
        console: Console | None = None,
        adapters: AdapterController | None = None,
        pairing: PairingController | None = None,
    ) -> None:
        self.camera = camera
        self.stream = stream
        self.catalog = catalog
        self.console: Console = console if console is not None else NullConsole()
        self._adapters = adapters if adapters is not None else AdapterController(None)
        self._pairing = pairing
        self._lock = asyncio.Lock()

    async def status(self) -> dict[str, Any]:
        async with self._lock:
            snapshot = await self.camera.status_snapshot()
            return {'camera': snapshot.to_dict()}

    async def settings(self) -> dict[str, Any]:
        async with self._lock:
            return await self._settings_locked()

    async def _settings_locked(self) -> dict[str, Any]:
        ids = tuple(setting.ident for setting in self.catalog.all)
        values = await self.camera.query_settings(ids)
        settings = [
            self._setting_payload(setting, values[setting.ident])
            for setting in self.catalog.all
            if setting.ident in values
        ]
        missing = [
            {
                'key': setting.alias,
                'id': setting.ident,
                'name': setting.name,
                'category': setting.category,
            }
            for setting in self.catalog.all
            if setting.ident not in values
        ]
        return {'settings': settings, 'missing': missing}

    async def state(self) -> dict[str, Any]:
        async with self._lock:
            snapshot = await self.camera.status_snapshot()
            settings = await self._settings_locked()
            return {
                'camera': snapshot.to_dict(),
                'settings': settings['settings'],
                'missing': settings['missing'],
            }

    async def set_setting(self, key: str, value: int | str, raw: bool = False) -> dict[str, Any]:
        if not isinstance(key, str) or not key.strip():
            raise ValueError('setting key is required')
        async with self._lock:
            ident, setting = self.catalog.resolve(key)
            if isinstance(value, bool):
                raise ValueError('value must be an option label or an integer option value')  # noqa: TRY004
            if isinstance(value, int):
                resolved = value
            elif isinstance(value, str):
                text = value.strip()
                if raw or key.isdigit() or setting is None:
                    try:
                        resolved = int(text)
                    except ValueError:
                        raise ValueError(f'{key!r} takes an integer option value, got {value!r}') from None
                else:
                    _, resolved = self.catalog.option_for(key, text, False)
            else:
                raise ValueError('value must be an option label or an integer option value')  # noqa: TRY004
            if setting is not None and resolved not in setting.options:
                self.console.info(
                    f'{resolved} is not in the known HERO8 option table for {setting.alias}; sending anyway',
                )
            readback = await self.camera.update_setting(ident, resolved)
            payload = (
                self._setting_payload(setting, readback)
                if setting is not None
                else self._unknown_payload(ident, readback)
            )
            return {'setting': payload}

    async def start_stream(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError('payload must be a JSON object')  # noqa: TRY004
        unknown = sorted(set(payload) - _STREAM_OPTION_KEYS)
        if unknown:
            raise ValueError(f'unknown stream option(s): {", ".join(unknown)}')
        resolution = payload.get('resolution', '720')
        if isinstance(resolution, (str, int)) and not isinstance(resolution, bool):
            resolution = str(resolution)
        if not isinstance(resolution, str) or resolution not in WINDOW_SIZES:
            raise ValueError(f'resolution must be one of: {", ".join(WINDOW_SIZES)}')
        lens = self._optional_text(payload, 'lens')
        if lens is not None and lens not in LENSES:
            raise ValueError(f'lens must be one of: {", ".join(LENSES)}')
        options = StreamOptions(
            url=self._optional_text(payload, 'url'),
            ssid=self._optional_text(payload, 'ssid'),
            resolution=resolution,
            lens=lens,
            encode=self._bool(payload, 'encode', False),
            skip_wifi=self._bool(payload, 'skip_wifi', False),
            wait=self._float(payload, 'wait', 20.0, minimum=0.001),
            min_bitrate=self._int(payload, 'min_bitrate', 1000, minimum=0),
            max_bitrate=self._int(payload, 'max_bitrate', 4000, minimum=0),
            start_bitrate=self._int(payload, 'start_bitrate', 2000, minimum=0),
            hold=self._bool(payload, 'hold', False),
        )
        async with self._lock:
            url = await self.stream.start(options)
            snapshot = await self.camera.status_snapshot()
            return {'url': url, 'camera': snapshot.to_dict()}

    async def stream_progress(self) -> dict[str, Any]:
        return self.stream.progress_snapshot()

    async def stop_stream(self) -> dict[str, Any]:
        async with self._lock:
            snapshot = await self.stream.stop()
            return {'camera': snapshot.to_dict()}

    async def release(self) -> None:
        async with self._lock:
            await self.stream.release()

    async def sleep(self) -> None:
        async with self._lock:
            await self.camera.sleep()

    async def adapters(self) -> dict[str, Any]:
        return await self._adapters.snapshot()

    async def set_adapter(self, adapter: str | None) -> dict[str, Any]:
        return await self._adapters.select(adapter)

    async def pairing(self) -> dict[str, Any]:
        if self._pairing is not None:
            return self._pairing.snapshot()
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
        if self._pairing is None:
            raise GoProError('pairing is not configured')
        return self._pairing.start()

    async def cancel_pairing(self) -> dict[str, Any]:
        if self._pairing is None:
            raise GoProError('pairing is not configured')
        return await self._pairing.cancel()

    async def capabilities(self, keys: list[str] | None = None) -> dict[str, Any]:
        async with self._lock:
            if keys is None:
                targets = [(setting.alias, setting.ident) for setting in self.catalog.all]
            else:
                targets = []
                for key in keys:
                    ident, setting = self.catalog.resolve(key)
                    targets.append((setting.alias if setting is not None else str(ident), ident))
            caps = await self.camera.capabilities(tuple(ident for _, ident in targets))
            return {
                name: [
                    {'value': value, 'label': self.catalog.describe(ident, value)}
                    for value in caps.get(ident, [])
                ]
                for name, ident in targets
            }

    def _setting_payload(self, setting: Setting, value: int) -> dict[str, Any]:
        options = [{'value': v, 'label': label} for v, label in setting.options.items()]
        if value not in setting.options:
            options.append({'value': value, 'label': str(value)})
        label = self.catalog.label(setting.ident, value) or str(value)
        return {
            'key': setting.alias,
            'id': setting.ident,
            'name': setting.name,
            'category': setting.category,
            'value': value,
            'label': label,
            'options': options,
        }

    def _unknown_payload(self, ident: int, value: int) -> dict[str, Any]:
        label = self.catalog.label(ident, value) or str(value)
        return {
            'key': str(ident),
            'id': ident,
            'name': self.catalog.name(ident),
            'category': 'Other',
            'value': value,
            'label': label,
            'options': [{'value': value, 'label': label}],
        }

    @staticmethod
    def _optional_text(payload: dict[str, Any], key: str) -> str | None:
        value = payload.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f'{key} must be a string')  # noqa: TRY004
        value = value.strip()
        return value or None

    @staticmethod
    def _bool(payload: dict[str, Any], key: str, default: bool) -> bool:
        value = payload.get(key, default)
        if not isinstance(value, bool):
            raise ValueError(f'{key} must be true or false')  # noqa: TRY004
        return value

    @staticmethod
    def _int(payload: dict[str, Any], key: str, default: int, minimum: int | None = None) -> int:
        value = payload.get(key, default)
        if isinstance(value, bool):
            raise ValueError(f'{key} must be an integer')  # noqa: TRY004
        if isinstance(value, str):
            try:
                value = int(value.strip())
            except ValueError:
                raise ValueError(f'{key} must be an integer') from None
        elif isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, int):
            raise ValueError(f'{key} must be an integer')  # noqa: TRY004
        if minimum is not None and value < minimum:
            raise ValueError(f'{key} must be at least {minimum}')
        return value

    @staticmethod
    def _float(payload: dict[str, Any], key: str, default: float, minimum: float | None = None) -> float:
        value = payload.get(key, default)
        if isinstance(value, bool):
            raise ValueError(f'{key} must be a number')  # noqa: TRY004
        if isinstance(value, str):
            try:
                value = float(value.strip())
            except ValueError:
                raise ValueError(f'{key} must be a number') from None
        if not isinstance(value, (int, float)):
            raise ValueError(f'{key} must be a number')  # noqa: TRY004
        value = float(value)
        if minimum is not None and value < minimum:
            raise ValueError(f'{key} must be at least {minimum}')
        return value
