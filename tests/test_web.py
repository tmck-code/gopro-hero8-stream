from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import pytest

from gopro_live.adapters import AdapterController, AdapterInfo
from gopro_live.errors import CameraUnavailable, GoProError
from gopro_live.settings import CATALOG, SettingCatalog
from gopro_live.stream import StreamOptions
from gopro_live.web import CameraWebService, WebServer


class FakeSnapshot:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def to_dict(self) -> dict[str, Any]:
        return dict(self.payload)


class FakeCamera:
    def __init__(
        self,
        snapshot: dict[str, Any] | None = None,
        values: dict[int, int] | None = None,
        caps: dict[int, list[int]] | None = None,
    ) -> None:
        self.snapshot = snapshot if snapshot is not None else {'battery': 80}
        self.values = dict(values or {})
        self.caps = dict(caps or {})
        self.updated: list[tuple[int, int]] = []
        self.sleep_calls = 0
        self.capability_queries: list[tuple[int, ...]] = []
        self.query_delay = 0.0
        self.active = 0
        self.max_active = 0

    async def status_snapshot(self) -> FakeSnapshot:
        return FakeSnapshot(self.snapshot)

    async def query_settings(self, ids: tuple[int, ...] = ()) -> dict[int, int]:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.query_delay:
                await asyncio.sleep(self.query_delay)
            return {ident: self.values[ident] for ident in ids if ident in self.values}
        finally:
            self.active -= 1

    async def update_setting(self, ident: int, value: int) -> int:
        self.updated.append((ident, value))
        self.values[ident] = value
        return value

    async def capabilities(self, ids: tuple[int, ...]) -> dict[int, list[int]]:
        self.capability_queries.append(tuple(ids))
        return {ident: self.caps[ident] for ident in ids if ident in self.caps}

    async def sleep(self) -> None:
        self.sleep_calls += 1


class FakeStream:
    def __init__(self, camera: FakeCamera) -> None:
        self.camera = camera
        self.started: list[StreamOptions] = []
        self.stopped = 0
        self.released = 0
        self.url = 'rtmp://127.0.0.1:1935/live/gopro'
        self.progress: dict[str, Any] = {
            'running': False,
            'ok': None,
            'url': None,
            'started_at': None,
            'finished_at': None,
            'elapsed_ms': 0,
            'current_step': None,
            'current_message': None,
            'events': [],
        }

    async def start(self, options: StreamOptions) -> str:
        self.started.append(options)
        return self.url

    def progress_snapshot(self) -> dict[str, Any]:
        return dict(self.progress)

    async def stop(self) -> FakeSnapshot:
        self.stopped += 1
        return FakeSnapshot(self.camera.snapshot)

    async def release(self) -> None:
        self.released += 1


def make_service(
    values: dict[int, int] | None = None,
    snapshot: dict[str, Any] | None = None,
    catalog: SettingCatalog = CATALOG,
) -> tuple[CameraWebService, FakeCamera, FakeStream]:
    camera = FakeCamera(snapshot=snapshot, values=values)
    stream = FakeStream(camera)
    service = CameraWebService(camera, stream, catalog=catalog)  # type: ignore[arg-type]
    return service, camera, stream


@pytest.mark.asyncio
async def test_service_settings_shape_and_missing() -> None:
    service, _, _ = make_service(values={114: 1, 3: 8})
    result = await service.settings()
    settings = result['settings']
    assert [item['key'] for item in settings] == ['protune', 'fps']
    protune = settings[0]
    assert protune == {
        'key': 'protune',
        'id': 114,
        'name': 'Protune',
        'category': 'Exposure & colour',
        'value': 1,
        'label': 'on',
        'options': [{'value': 0, 'label': 'off'}, {'value': 1, 'label': 'on'}],
    }
    fps = settings[1]
    assert fps['value'] == 8
    assert fps['label'] == '30'
    assert {'value': 8, 'label': '30'} in fps['options']
    missing = result['missing']
    missing_keys = {item['key'] for item in missing}
    assert 'protune' not in missing_keys
    assert 'fps' not in missing_keys
    assert 'low-light' in missing_keys
    assert len(missing) == len(CATALOG.all) - 2
    assert missing[0] == {
        'key': 'low-light',
        'id': 8,
        'name': 'Auto Low Light',
        'category': 'Exposure & colour',
    }


@pytest.mark.asyncio
async def test_service_settings_includes_unknown_current_value_option() -> None:
    service, _, _ = make_service(values={114: 9})
    result = await service.settings()
    protune = result['settings'][0]
    assert protune['value'] == 9
    assert protune['label'] == '9'
    assert {'value': 9, 'label': '9'} in protune['options']


@pytest.mark.asyncio
async def test_service_state_and_status() -> None:
    snapshot = {'battery': 77, 'livestream': {'state_name': 'idle'}}
    service, _, _ = make_service(values={114: 0}, snapshot=snapshot)
    assert await service.status() == {'camera': snapshot}
    state = await service.state()
    assert state['camera'] == snapshot
    assert state['settings'][0]['key'] == 'protune'
    assert state['missing']


@pytest.mark.asyncio
async def test_service_set_setting_by_label() -> None:
    service, camera, _ = make_service(values={114: 0})
    result = await service.set_setting('protune', 'on')
    assert camera.updated == [(114, 1)]
    assert result['setting']['key'] == 'protune'
    assert result['setting']['value'] == 1
    assert result['setting']['label'] == 'on'
    assert result['setting']['options'][1] == {'value': 1, 'label': 'on'}


@pytest.mark.asyncio
async def test_service_set_setting_raw_and_numeric_key() -> None:
    service, camera, _ = make_service(values={118: 4})
    result = await service.set_setting('ev', '2', raw=True)
    assert camera.updated == [(118, 2)]
    assert result['setting']['label'] == '+1.0'
    await service.set_setting('118', '5')
    assert camera.updated[-1] == (118, 5)


@pytest.mark.asyncio
async def test_service_set_setting_unknown_option_and_numeric_id() -> None:
    service, camera, _ = make_service(values={114: 0})
    result = await service.set_setting('protune', 5, raw=True)
    assert camera.updated == [(114, 5)]
    assert result['setting']['value'] == 5
    assert result['setting']['label'] == '5'
    assert {'value': 5, 'label': '5'} in result['setting']['options']

    result = await service.set_setting('999', 4)
    assert camera.updated[-1] == (999, 4)
    assert result['setting']['key'] == '999'
    assert result['setting']['name'] == 'setting 999'
    assert result['setting']['value'] == 4


@pytest.mark.asyncio
async def test_service_set_setting_validation_errors() -> None:
    service, camera, _ = make_service(values={114: 0})
    with pytest.raises(GoProError):
        await service.set_setting('not-a-setting', 1)
    with pytest.raises(GoProError):
        await service.set_setting('protune', 'maybe')
    with pytest.raises(ValueError):
        await service.set_setting('protune', True)
    with pytest.raises(ValueError):
        await service.set_setting('protune', 1.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        await service.set_setting('999', 'abc')
    with pytest.raises(ValueError):
        await service.set_setting('', 1)
    assert camera.updated == []


@pytest.mark.asyncio
async def test_service_start_stream_defaults() -> None:
    snapshot = {'battery': 60}
    service, camera, stream = make_service(snapshot=snapshot)
    result = await service.start_stream({})
    assert result == {'url': stream.url, 'camera': snapshot}
    assert len(stream.started) == 1
    options = stream.started[0]
    assert options == StreamOptions()
    assert options.resolution == '720'
    assert options.min_bitrate == 500
    assert options.max_bitrate == 2000
    assert options.start_bitrate == 1500
    assert camera.snapshot == snapshot


@pytest.mark.asyncio
async def test_service_start_stream_full_payload_parsing() -> None:
    service, _, stream = make_service()
    await service.start_stream(
        {
            'url': 'rtmp://example:1935/live/x',
            'ssid': 'home',
            'resolution': '1080',
            'lens': 'linear',
            'encode': True,
            'skip_wifi': True,
            'wait': '12.5',
            'min_bitrate': '500',
            'max_bitrate': 3000,
            'start_bitrate': 1500.0,
            'hold': True,
        },
    )
    options = stream.started[0]
    assert options == StreamOptions(
        url='rtmp://example:1935/live/x',
        ssid='home',
        resolution='1080',
        lens='linear',
        encode=True,
        skip_wifi=True,
        wait=12.5,
        min_bitrate=500,
        max_bitrate=3000,
        start_bitrate=1500,
        hold=True,
    )


@pytest.mark.asyncio
async def test_service_start_stream_validation() -> None:
    service, _, stream = make_service()
    invalid_payloads: list[dict[str, Any]] = [
        {'resolution': '4k'},
        {'lens': 'fisheye'},
        {'unknown': 1},
        {'encode': 'yes'},
        {'min_bitrate': True},
        {'max_bitrate': -1},
        {'wait': 0},
        {'url': 5},
    ]
    for payload in invalid_payloads:
        with pytest.raises(ValueError):
            await service.start_stream(payload)
    assert stream.started == []


@pytest.mark.asyncio
async def test_service_stop_release_sleep() -> None:
    snapshot = {'battery': 55}
    service, camera, stream = make_service(snapshot=snapshot)
    assert await service.stop_stream() == {'camera': snapshot}
    assert stream.stopped == 1
    await service.release()
    assert stream.released == 1
    await service.sleep()
    assert camera.sleep_calls == 1


@pytest.mark.asyncio
async def test_service_capabilities() -> None:
    camera = FakeCamera(caps={114: [0, 1], 47: [4, 7, 12]})
    service = CameraWebService(camera, FakeStream(camera))  # type: ignore[arg-type]
    result = await service.capabilities(['protune', '47'])
    assert camera.capability_queries == [(114, 47)]
    assert result == {
        'protune': [{'value': 0, 'label': 'off [0]'}, {'value': 1, 'label': 'on [1]'}],
        'stream-window': [
            {'value': 4, 'label': '480 [4]'},
            {'value': 7, 'label': '720 [7]'},
            {'value': 12, 'label': '1080 [12]'},
        ],
    }
    everything = await service.capabilities()
    assert set(everything) == {setting.alias for setting in CATALOG.all}


@pytest.mark.asyncio
async def test_service_serializes_operations() -> None:
    service, camera, _ = make_service(values={114: 0})
    camera.query_delay = 0.02
    await asyncio.gather(service.status(), service.settings(), service.status())
    assert camera.max_active == 1


@pytest.mark.asyncio
async def test_service_adapters_snapshot_and_selection() -> None:
    adapters = [
        AdapterInfo(name='hci0', address='00:1A:7D:DA:71:13', alias='hci0', powered=True),
        AdapterInfo(name='hci1', address='00:1A:7D:DA:71:14', alias='hci1', powered=False),
    ]
    adapter_payload = [
        {'name': 'hci0', 'address': '00:1A:7D:DA:71:13', 'alias': 'hci0', 'powered': True},
        {'name': 'hci1', 'address': '00:1A:7D:DA:71:14', 'alias': 'hci1', 'powered': False},
    ]
    changes: list[None] = []

    async def lister() -> list[AdapterInfo]:
        return list(adapters)

    async def on_change() -> None:
        changes.append(None)

    controller = AdapterController('hci0', lister=lister, on_change=on_change)
    camera = FakeCamera()
    service = CameraWebService(camera, FakeStream(camera), adapters=controller)  # type: ignore[arg-type]
    assert await service.adapters() == {'selected': 'hci0', 'adapters': adapter_payload}
    assert changes == []
    assert await service.set_adapter('hci1') == {'selected': 'hci1', 'adapters': adapter_payload}
    assert changes == [None]
    assert await service.set_adapter('hci1') == {'selected': 'hci1', 'adapters': adapter_payload}
    assert changes == [None]
    assert await service.set_adapter(None) == {'selected': None, 'adapters': adapter_payload}
    assert changes == [None, None]
    with pytest.raises(ValueError, match='^unknown Bluetooth adapter: hci9$'):
        await service.set_adapter('hci9')
    assert changes == [None, None]


@pytest.mark.asyncio
async def test_service_adapters_do_not_wait_for_camera_lock() -> None:
    async def lister() -> list[AdapterInfo]:
        return [AdapterInfo(name='hci0')]

    controller = AdapterController(lister=lister)
    camera = FakeCamera()
    service = CameraWebService(camera, FakeStream(camera), adapters=controller)  # type: ignore[arg-type]
    expected = {'name': 'hci0', 'address': None, 'alias': None, 'powered': None}
    async with service._lock:
        assert await asyncio.wait_for(service.adapters(), timeout=1.0) == {
            'selected': None,
            'adapters': [expected],
        }
        assert await asyncio.wait_for(service.set_adapter('hci0'), timeout=1.0) == {
            'selected': 'hci0',
            'adapters': [expected],
        }


@pytest.mark.asyncio
async def test_service_default_adapter_controller() -> None:
    camera = FakeCamera()
    service = CameraWebService(camera, FakeStream(camera))  # type: ignore[arg-type]
    snapshot = await asyncio.wait_for(service.adapters(), timeout=5.0)
    assert snapshot['selected'] is None
    assert isinstance(snapshot['adapters'], list)
    for adapter in snapshot['adapters']:
        assert set(adapter) == {'name', 'address', 'alias', 'powered'}
    selected = await asyncio.wait_for(service.set_adapter(None), timeout=5.0)
    assert selected['selected'] is None
    assert isinstance(selected['adapters'], list)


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


class FakePairingController:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.snapshot_result: dict[str, Any] = pairing_snapshot()
        self.start_result: dict[str, Any] = pairing_snapshot(status='pairing', running=True)
        self.cancel_result: dict[str, Any] = pairing_snapshot(error='Pairing cancelled')

    def snapshot(self) -> dict[str, Any]:
        self.calls.append(('snapshot',))
        return self.snapshot_result

    def start(self) -> dict[str, Any]:
        self.calls.append(('start',))
        return self.start_result

    async def cancel(self) -> dict[str, Any]:
        self.calls.append(('cancel',))
        return self.cancel_result


@pytest.mark.asyncio
async def test_service_pairing_delegates_to_controller() -> None:
    pairing = FakePairingController()
    camera = FakeCamera()
    service = CameraWebService(camera, FakeStream(camera), pairing=pairing)  # type: ignore[arg-type]
    assert await service.pairing() == pairing.snapshot_result
    assert await service.start_pairing() == pairing.start_result
    assert await service.cancel_pairing() == pairing.cancel_result
    assert pairing.calls == [('snapshot',), ('start',), ('cancel',)]


@pytest.mark.asyncio
async def test_service_pairing_does_not_wait_for_camera_lock() -> None:
    pairing = FakePairingController()
    camera = FakeCamera()
    service = CameraWebService(camera, FakeStream(camera), pairing=pairing)  # type: ignore[arg-type]
    async with service._lock:
        assert await asyncio.wait_for(service.pairing(), timeout=1.0) == pairing.snapshot_result
        assert await asyncio.wait_for(service.start_pairing(), timeout=1.0) == pairing.start_result
        assert await asyncio.wait_for(service.cancel_pairing(), timeout=1.0) == pairing.cancel_result


@pytest.mark.asyncio
async def test_service_unconfigured_pairing_returns_idle_snapshot_and_errors() -> None:
    service, _, _ = make_service()
    first = await service.pairing()
    assert first == pairing_snapshot()
    first['events'].append({'seq': 1})
    assert await service.pairing() == pairing_snapshot()
    with pytest.raises(GoProError, match='^pairing is not configured$'):
        await service.start_pairing()
    with pytest.raises(GoProError, match='^pairing is not configured$'):
        await service.cancel_pairing()


class FakeControl:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.errors: dict[str, BaseException] = {}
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
            'running': False,
            'ok': None,
            'url': None,
            'started_at': None,
            'finished_at': None,
            'elapsed_ms': 0,
            'current_step': None,
            'current_message': None,
            'events': [],
        }

    def _check(self, method: str) -> None:
        error = self.errors.get(method)
        if error is not None:
            raise error

    async def state(self) -> dict[str, Any]:
        self.calls.append(('state',))
        self._check('state')
        return self.state_result

    async def status(self) -> dict[str, Any]:
        self.calls.append(('status',))
        self._check('status')
        return self.status_result

    async def settings(self) -> dict[str, Any]:
        self.calls.append(('settings',))
        return self.settings_result

    async def set_setting(self, key: str, value: int | str, raw: bool = False) -> dict[str, Any]:
        self.calls.append(('set_setting', key, value, raw))
        self._check('set_setting')
        return self.set_result

    async def start_stream(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(('start_stream', payload))
        self._check('start_stream')
        return self.start_result

    async def stream_progress(self) -> dict[str, Any]:
        self.calls.append(('stream_progress',))
        self._check('stream_progress')
        return self.progress_result

    async def stop_stream(self) -> dict[str, Any]:
        self.calls.append(('stop_stream',))
        self._check('stop_stream')
        return self.stop_result

    async def release(self) -> None:
        self.calls.append(('release',))
        self._check('release')

    async def sleep(self) -> None:
        self.calls.append(('sleep',))
        self._check('sleep')

    async def capabilities(self, keys: list[str] | None = None) -> dict[str, Any]:
        self.calls.append(('capabilities', keys))
        return self.capabilities_result

    async def adapters(self) -> dict[str, Any]:
        self.calls.append(('adapters',))
        self._check('adapters')
        return self.adapters_result

    async def set_adapter(self, adapter: str | None) -> dict[str, Any]:
        self.calls.append(('set_adapter', adapter))
        self._check('set_adapter')
        return self.set_adapter_result

    async def pairing(self) -> dict[str, Any]:
        self.calls.append(('pairing',))
        self._check('pairing')
        return self.pairing_result

    async def start_pairing(self) -> dict[str, Any]:
        self.calls.append(('start_pairing',))
        self._check('start_pairing')
        return self.start_pairing_result

    async def cancel_pairing(self) -> dict[str, Any]:
        self.calls.append(('cancel_pairing',))
        self._check('cancel_pairing')
        return self.cancel_pairing_result


@asynccontextmanager
async def running_server(
    control: FakeControl,
    **kwargs: Any,
) -> AsyncIterator[tuple[WebServer, str, aiohttp.ClientSession]]:
    server = WebServer(control, host='127.0.0.1', port=0, **kwargs)  # type: ignore[arg-type]
    await server.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield server, f'http://127.0.0.1:{server.port}', session
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_index_and_static_assets() -> None:
    control = FakeControl()
    async with running_server(control) as (server, base, session):
        assert server.port > 0
        assert server.urls == [base]
        async with session.get(f'{base}/') as response:
            assert response.status == 200
            assert response.content_type == 'text/html'
            html = await response.text()
        assert 'GoPro Live' in html
        assert '/static/app.js' in html
        assert '/static/style.css' in html
        assert '/static/avatar.svg' in html
        assert 'http://' not in html

        async with session.get(f'{base}/static/avatar.svg') as response:
            assert response.status == 200
            assert 'svg' in response.content_type
            avatar = await response.text()
        assert '<svg' in avatar
        assert 'circle' in avatar

        async with session.get(f'{base}/static/app.js') as response:
            assert response.status == 200
            js = await response.text()
        assert '/api/settings/' in js
        assert '/api/state' in js

        async with session.get(f'{base}/static/style.css') as response:
            assert response.status == 200
            css = await response.text()
        assert '.pill' in css
        assert 'http' not in css


@pytest.mark.asyncio
async def test_get_api_routes() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/api/state') as response:
            assert response.status == 200
            assert await response.json() == control.state_result
        async with session.get(f'{base}/api/status') as response:
            assert response.status == 200
            assert await response.json() == control.status_result
        async with session.get(f'{base}/api/settings') as response:
            assert response.status == 200
            assert await response.json() == control.settings_result
        async with session.get(f'{base}/api/capabilities') as response:
            assert response.status == 200
            assert await response.json() == control.capabilities_result
        async with session.get(f'{base}/api/capabilities', params={'keys': 'protune, fps'}) as response:
            assert response.status == 200
        async with session.get(f'{base}/api/capabilities', params={'keys': ''}) as response:
            assert response.status == 200
        capabilities_calls = [call for call in control.calls if call[0] == 'capabilities']
        assert capabilities_calls == [
            ('capabilities', None),
            ('capabilities', ['protune', 'fps']),
            ('capabilities', []),
        ]


@pytest.mark.asyncio
async def test_set_setting_post_and_put() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.post(f'{base}/api/settings/protune', json={'value': 'on'}) as response:
            assert response.status == 200
            assert await response.json() == control.set_result
        async with session.put(
            f'{base}/api/settings/protune',
            json={'value': 1, 'raw': True},
        ) as response:
            assert response.status == 200
        assert control.calls == [
            ('set_setting', 'protune', 'on', False),
            ('set_setting', 'protune', 1, True),
        ]


@pytest.mark.asyncio
async def test_set_setting_bad_requests() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.post(
            f'{base}/api/settings/protune',
            data='not json',
            headers={'Content-Type': 'application/json'},
        ) as response:
            assert response.status == 400
            assert 'error' in await response.json()
        async with session.post(f'{base}/api/settings/protune', json={'raw': True}) as response:
            assert response.status == 400
            assert 'error' in await response.json()
        async with session.post(
            f'{base}/api/settings/protune',
            json={'value': 1, 'raw': 'yes'},
        ) as response:
            assert response.status == 400
        async with session.post(f'{base}/api/settings/protune', json=[1, 2]) as response:
            assert response.status == 400
    assert control.calls == []


@pytest.mark.asyncio
async def test_api_error_mapping() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        control.errors['set_setting'] = GoProError('camera rejected setting')
        async with session.post(f'{base}/api/settings/protune', json={'value': 1}) as response:
            assert response.status == 400
            assert response.content_type == 'application/json'
            assert await response.json() == {'error': 'camera rejected setting'}

        control.errors['set_setting'] = TimeoutError()
        async with session.post(f'{base}/api/settings/protune', json={'value': 1}) as response:
            assert response.status == 504
            assert await response.json() == {'error': 'timed out waiting for the camera'}

        control.errors['state'] = ValueError('bad value')
        async with session.get(f'{base}/api/state') as response:
            assert response.status == 400
            assert await response.json() == {'error': 'bad value'}

        control.errors['state'] = KeyError('field')
        async with session.get(f'{base}/api/state') as response:
            assert response.status == 400
            assert await response.json() == {'error': 'field'}

        control.errors['state'] = RuntimeError('boom')
        async with session.get(f'{base}/api/state') as response:
            assert response.status == 500
            assert response.content_type == 'application/json'
            assert await response.json() == {'error': 'internal error'}


@pytest.mark.asyncio
async def test_stream_and_camera_routes() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.post(f'{base}/api/stream/start', json={'resolution': '1080', 'encode': True}) as response:
            assert response.status == 200
            assert await response.json() == control.start_result
        async with session.post(f'{base}/api/stream/stop') as response:
            assert response.status == 200
            assert await response.json() == control.stop_result
        async with session.post(f'{base}/api/stream/release') as response:
            assert response.status == 200
            assert await response.json() == {'ok': True}
        async with session.post(f'{base}/api/camera/sleep') as response:
            assert response.status == 200
            assert await response.json() == {'ok': True}
        async with session.post(f'{base}/api/stream/start') as response:
            assert response.status == 200
        async with session.post(
            f'{base}/api/stream/start',
            data='{broken',
            headers={'Content-Type': 'application/json'},
        ) as response:
            assert response.status == 400
            assert 'error' in await response.json()
    assert control.calls == [
        ('start_stream', {'resolution': '1080', 'encode': True}),
        ('stop_stream',),
        ('release',),
        ('sleep',),
        ('start_stream', {}),
    ]


@pytest.mark.asyncio
async def test_stream_error_mapping() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        control.errors['start_stream'] = GoProError('camera is busy')
        async with session.post(f'{base}/api/stream/start', json={}) as response:
            assert response.status == 400
            assert await response.json() == {'error': 'camera is busy'}
        control.errors['stop_stream'] = TimeoutError()
        async with session.post(f'{base}/api/stream/stop') as response:
            assert response.status == 504
            assert await response.json() == {'error': 'timed out waiting for the camera'}
        control.errors['sleep'] = GoProError('sleep rejected')
        async with session.post(f'{base}/api/camera/sleep') as response:
            assert response.status == 400
            assert await response.json() == {'error': 'sleep rejected'}


@pytest.mark.asyncio
async def test_unknown_api_routes_return_json() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/api/does-not-exist') as response:
            assert response.status == 404
            assert response.content_type == 'application/json'
            assert await response.json() == {'error': 'not found'}
        async with session.post(f'{base}/api/status') as response:
            assert response.status == 405
            assert response.content_type == 'application/json'
            assert await response.json() == {'error': 'method not allowed'}


@pytest.mark.asyncio
async def test_health_endpoint_default_server() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/api/health') as response:
            assert response.status == 200
            assert await response.json() == {'ok': True}
    assert control.calls == []


@pytest.mark.asyncio
async def test_auth_token_protects_all_routes() -> None:
    control = FakeControl()
    async with running_server(control, auth_token='s3cret') as (_, base, session):
        bad_headers = [
            {},
            {'Authorization': ''},
            {'Authorization': '   '},
            {'Authorization': 'Bearer wrong'},
            {'Authorization': 'Bearer '},
            {'Authorization': 'Basic s3cret'},
            {'Authorization': 's3cret'},
        ]
        for headers in bad_headers:
            for path in ('/api/status', '/api/health', '/', '/static/app.js'):
                async with session.get(f'{base}{path}', headers=headers) as response:
                    assert response.status == 401
                    assert response.content_type == 'application/json'
                    assert await response.json() == {'error': 'unauthorized'}
        async with session.post(f'{base}/api/stream/release') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}

        good = {'Authorization': 'Bearer s3cret'}
        async with session.get(f'{base}/api/health', headers=good) as response:
            assert response.status == 200
            assert await response.json() == {'ok': True}
        async with session.get(f'{base}/api/status', headers=good) as response:
            assert response.status == 200
            assert await response.json() == control.status_result
        async with session.get(f'{base}/', headers=good) as response:
            assert response.status == 200
            assert 'GoPro Live' in await response.text()
        async with session.get(f'{base}/static/app.js', headers=good) as response:
            assert response.status == 200
        async with session.get(
            f'{base}/api/health',
            headers={'Authorization': '  bearer s3cret  '},
        ) as response:
            assert response.status == 200
    assert control.calls == [('status',)]


@pytest.mark.asyncio
async def test_auth_runs_before_api_error_mapping() -> None:
    control = FakeControl()
    control.errors['status'] = GoProError('camera offline')
    async with running_server(control, auth_token='token') as (_, base, session):
        async with session.get(f'{base}/api/status') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        async with session.get(f'{base}/api/status', headers={'Authorization': 'Bearer token'}) as response:
            assert response.status == 400
            assert await response.json() == {'error': 'camera offline'}


@pytest.mark.asyncio
async def test_serve_ui_false_registers_api_only() -> None:
    control = FakeControl()
    async with running_server(control, serve_ui=False) as (_, base, session):
        async with session.get(f'{base}/api/health') as response:
            assert response.status == 200
            assert await response.json() == {'ok': True}
        async with session.get(f'{base}/api/status') as response:
            assert response.status == 200
            assert await response.json() == control.status_result
        for path in ('/', '/static/app.js', '/static/style.css'):
            async with session.get(f'{base}{path}') as response:
                assert response.status == 404
    assert control.calls == [('status',)]


@pytest.mark.asyncio
async def test_serve_ui_false_with_auth_still_protects_api() -> None:
    control = FakeControl()
    async with running_server(control, serve_ui=False, auth_token='token') as (_, base, session):
        async with session.get(f'{base}/api/health') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        async with session.get(f'{base}/') as response:
            assert response.status == 401
        good = {'Authorization': 'Bearer token'}
        async with session.get(f'{base}/api/health', headers=good) as response:
            assert response.status == 200
        async with session.get(f'{base}/', headers=good) as response:
            assert response.status == 404
        async with session.get(f'{base}/static/app.js', headers=good) as response:
            assert response.status == 404


@pytest.mark.asyncio
async def test_adapter_routes() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/api/adapters') as response:
            assert response.status == 200
            assert await response.json() == control.adapters_result
        async with session.post(f'{base}/api/adapter', json={'adapter': 'hci1'}) as response:
            assert response.status == 200
            assert await response.json() == control.set_adapter_result
        async with session.post(f'{base}/api/adapter', json={'adapter': None}) as response:
            assert response.status == 200
            assert await response.json() == control.set_adapter_result
        async with session.post(f'{base}/api/adapter', json={}) as response:
            assert response.status == 200
            assert await response.json() == control.set_adapter_result
        async with session.post(f'{base}/api/adapter') as response:
            assert response.status == 200
            assert await response.json() == control.set_adapter_result
    assert control.calls == [
        ('adapters',),
        ('set_adapter', 'hci1'),
        ('set_adapter', None),
        ('set_adapter', None),
        ('set_adapter', None),
    ]


@pytest.mark.asyncio
async def test_adapter_route_rejects_non_string() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        for payload in (
            {'adapter': 1},
            {'adapter': ['hci0']},
            {'adapter': {'name': 'hci0'}},
            {'adapter': True},
        ):
            async with session.post(f'{base}/api/adapter', json=payload) as response:
                assert response.status == 400
                assert await response.json() == {'error': 'adapter must be a string or null'}
        async with session.post(
            f'{base}/api/adapter',
            data='{broken',
            headers={'Content-Type': 'application/json'},
        ) as response:
            assert response.status == 400
            assert 'error' in await response.json()
    assert control.calls == []


@pytest.mark.asyncio
async def test_adapter_route_unknown_adapter_returns_400() -> None:
    control = FakeControl()
    control.errors['set_adapter'] = ValueError('unknown Bluetooth adapter: hci9')
    async with running_server(control) as (_, base, session):
        async with session.post(f'{base}/api/adapter', json={'adapter': 'hci9'}) as response:
            assert response.status == 400
            assert await response.json() == {'error': 'unknown Bluetooth adapter: hci9'}
    assert control.calls == [('set_adapter', 'hci9')]


@pytest.mark.asyncio
async def test_adapter_routes_require_auth() -> None:
    control = FakeControl()
    async with running_server(control, auth_token='token') as (_, base, session):
        async with session.get(f'{base}/api/adapters') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        async with session.post(f'{base}/api/adapter', json={'adapter': 'hci0'}) as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        good = {'Authorization': 'Bearer token'}
        async with session.get(f'{base}/api/adapters', headers=good) as response:
            assert response.status == 200
            assert await response.json() == control.adapters_result
        async with session.post(f'{base}/api/adapter', json={'adapter': 'hci0'}, headers=good) as response:
            assert response.status == 200
            assert await response.json() == control.set_adapter_result
    assert control.calls == [('adapters',), ('set_adapter', 'hci0')]


@pytest.mark.asyncio
async def test_pairing_routes() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/api/pairing') as response:
            assert response.status == 200
            assert await response.json() == control.pairing_result
        for path, result in (
            ('/api/pairing/start', control.start_pairing_result),
            ('/api/pairing/cancel', control.cancel_pairing_result),
        ):
            async with session.post(f'{base}{path}', json={}) as response:
                assert response.status == 200
                assert await response.json() == result
            async with session.post(f'{base}{path}') as response:
                assert response.status == 200
                assert await response.json() == result
    assert control.calls == [
        ('pairing',),
        ('start_pairing',),
        ('start_pairing',),
        ('cancel_pairing',),
        ('cancel_pairing',),
    ]


@pytest.mark.asyncio
async def test_pairing_post_routes_reject_invalid_json() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        for path in ('/api/pairing/start', '/api/pairing/cancel'):
            async with session.post(
                f'{base}{path}',
                data='{broken',
                headers={'Content-Type': 'application/json'},
            ) as response:
                assert response.status == 400
                assert await response.json() == {'error': 'invalid JSON body'}
    assert control.calls == []


@pytest.mark.asyncio
async def test_pairing_route_unconfigured_returns_400() -> None:
    control = FakeControl()
    control.errors['start_pairing'] = GoProError('pairing is not configured')
    async with running_server(control) as (_, base, session):
        async with session.post(f'{base}/api/pairing/start', json={}) as response:
            assert response.status == 400
            assert await response.json() == {'error': 'pairing is not configured'}
    assert control.calls == [('start_pairing',)]


@pytest.mark.asyncio
async def test_pairing_routes_require_auth() -> None:
    control = FakeControl()
    async with running_server(control, auth_token='token') as (_, base, session):
        async with session.get(f'{base}/api/pairing') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        for path in ('/api/pairing/start', '/api/pairing/cancel'):
            async with session.post(f'{base}{path}', json={}) as response:
                assert response.status == 401
                assert await response.json() == {'error': 'unauthorized'}
        good = {'Authorization': 'Bearer token'}
        async with session.get(f'{base}/api/pairing', headers=good) as response:
            assert response.status == 200
            assert await response.json() == control.pairing_result
        async with session.post(f'{base}/api/pairing/start', json={}, headers=good) as response:
            assert response.status == 200
            assert await response.json() == control.start_pairing_result
        async with session.post(f'{base}/api/pairing/cancel', json={}, headers=good) as response:
            assert response.status == 200
            assert await response.json() == control.cancel_pairing_result
    assert control.calls == [('pairing',), ('start_pairing',), ('cancel_pairing',)]


@pytest.mark.asyncio
async def test_dashboard_host_bridge_adapter_ui() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/') as response:
            html = await response.text()
        assert 'id="adapter-select"' in html
        assert 'for="adapter-select"' in html
        assert 'Automatic (system default)' in html
        assert 'id="adapter-note"' in html
        assert 'class="host-bridge"' in html
        assert 'id="host-bridge-title"' in html
        assert '>Host bridge</h3>' in html

        async with session.get(f'{base}/static/app.js') as response:
            js = await response.text()
        for needle in (
            '/api/adapters',
            '/api/adapter',
            'adapter-select',
            'adapter-note',
            'adapterOptionLabel',
            'Automatic (system default)',
            '(off)',
            'adapter.powered === false',
            'renderAdapters',
            'loadAdapters',
            'handleAdapterChange',
            'adapterSelect.addEventListener(\'change\'',
            'state.adapters',
        ):
            assert needle in js

        async with session.get(f'{base}/static/style.css') as response:
            css = await response.text()
        for needle in (
            '.host-bridge',
            '.host-bridge-title',
            '.adapter-note',
            '.adapter-note.error',
        ):
            assert needle in css


@pytest.mark.asyncio
async def test_dashboard_theme_controls_and_icon_buttons() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/') as response:
            assert response.status == 200
            html = await response.text()
        assert 'gopro-theme' in html
        assert 'prefers-color-scheme' in html
        assert 'data-theme=' in html
        assert 'id="theme-cycle-button"' in html
        assert 'data-theme-cycle' in html
        assert 'data-theme-option' not in html
        assert 'aria-label="Color theme: System; switch to Light"' in html
        assert 'title="Color theme: System; switch to Light"' in html
        buttons = re.findall(r'<button\b[^>]*>', html)
        assert len(buttons) >= 9
        for tag in buttons:
            assert 'aria-label=' in tag
            assert 'title=' in tag
        for required_id in (
            'start-button',
            'stop-button',
            'release-button',
            'sleep-button',
            'copy-url-button',
        ):
            assert f'id="{required_id}"' in html
        assert 'id="settings-search"' in html
        assert 'id="monitor-shell"' in html
        assert 'id="preview-badge"' in html
        assert 'id="stage-status"' in html
        assert 'id="connection-pill"' in html
        assert 'id="livestream-camera-settings"' in html
        assert '<h3 id="livestream-settings-title" class="livestream-settings-title">Livestream</h3>' in html
        assert 'monitor-hud' not in html
        assert 'id="livestream-pill"' not in html
        assert 'id="start-form"' in html
        assert 'id="stream-options-button"' not in html
        assert 'id="stream-options-close"' not in html
        assert html.index('id="settings-drawer"') < html.index('id="start-form"')

        async with session.get(f'{base}/static/style.css') as response:
            css = await response.text()
        assert '@font-face' in css
        assert '/static/fonts/barlow-latin-400-normal.woff2' in css
        assert "data-theme='light'" in css
        async with session.get(f'{base}/static/fonts/barlow-latin-400-normal.woff2') as response:
            assert response.status == 200
            assert len(await response.read()) > 1000
        async with session.get(f'{base}/static/fonts/OFL-Barlow.txt') as response:
            assert response.status == 200
            assert 'SIL OPEN FONT LICENSE' in await response.text()


@pytest.mark.asyncio
async def test_dashboard_live_audio_monitor_and_telemetry() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/') as response:
            html = await response.text()
        for required_id in (
            'audio-popover',
            'stats-popover',
            'audio-panel-button',
            'stats-panel-button',
            'audio-panel',
            'audio-state',
            'audio-meter',
            'audio-bar',
            'audio-threshold-marker',
            'audio-dbfs',
            'sound-limit',
            'sound-limit-value',
            'audio-toggle-button',
            'video-rotation',
            'pip-button',
            'fullscreen-button',
            'telemetry-strip',
            'metric-latency',
            'metric-playback',
            'metric-ingest',
            'metric-viewers',
            'metric-video',
            'metric-fps',
            'metric-buffer',
            'metric-drops',
            'metric-source',
        ):
            assert f'id="{required_id}"' in html
        assert 'id="sound-limit" type="range" min="-60" max="0" step="1" value="-12"' in html
        assert 'id="video-rotation"' in html
        assert 'value="90"' in html and 'value="270"' in html
        assert 'role="meter"' in html
        assert 'aria-live="polite"' in html
        icon_ids = (
            'i-volume-x',
            'i-volume-2',
            'i-clock',
            'i-download',
            'i-upload',
            'i-eye',
            'i-video',
            'i-gauge',
            'i-layers',
        )
        for icon_id in icon_ids:
            assert f'id="{icon_id}"' in html

        async with session.get(f'{base}/static/app.js') as response:
            js = await response.text()
        for needle in (
            '/api/monitor',
            'AudioContext',
            'createMediaElementSource',
            'createAnalyser',
            'gopro-sound-limit-db',
            'is-sound',
            'requestVideoFrameCallback',
            'bandwidthEstimate',
            'hls.latency',
            'videoWidth',
            'droppedVideoFrames',
            'inbound_bps',
            'readers',
            'Sound above limit',
        ):
            assert needle in js


@pytest.mark.asyncio
async def test_dashboard_audio_denoise_spectrum_and_band_limit() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/') as response:
            html = await response.text()
        for required_id in (
            'audio-panel',
            'audio-band-badge',
            'spectrum-wrap',
            'spectrum-canvas',
            'audio-denoise',
            'denoise-amount',
            'denoise-value',
            'denoise-hint',
            'audio-rumble',
            'rumble-cutoff',
            'rumble-cutoff-value',
            'audio-rumble-amount',
            'rumble-amount',
            'rumble-amount-value',
            'sound-band',
            'sound-band-custom',
            'sound-band-low',
            'sound-band-high',
        ):
            assert f'id="{required_id}"' in html
        assert 'id="denoise-amount" type="range" min="0" max="100" step="1" value="0"' in html
        assert 'id="rumble-cutoff" type="range" min="0" max="300" step="10" value="0"' in html
        assert 'aria-describedby="denoise-hint"' in html
        for option in ('full', 'low', 'mid', 'high', 'custom'):
            assert f'value="{option}"' in html
        assert 'id="sound-band-low" type="number" min="20" max="20000"' in html
        assert 'id="sound-band-high" type="number" min="20" max="20000"' in html
        for icon_id in ('i-wave', 'i-filter'):
            assert f'id="{icon_id}"' in html

        async with session.get(f'{base}/static/denoise-worklet.js') as response:
            assert response.status == 200
            worklet = await response.text()
        assert "registerProcessor('gopro-denoise'" in worklet
        assert 'AudioWorkletProcessor' in worklet
        assert "name: 'amount'" in worklet

        async with session.get(f'{base}/static/app.js') as response:
            assert response.status == 200
            js = await response.text()
        for needle in (
            'audio-processing',
            'syncAudioProcessing',
            'scheduleAudioProcessingSync',
            'previewHlsUrl',
            'PROCESSED_HLS_URL',
            'rumbleHz',
            'gopro-rumble-hz',
            'gopro-sound-band',
            'gopro-sound-band-low',
            'gopro-sound-band-high',
            'getFloatFrequencyData',
            'computeBandLevelDb',
            'spectrum-canvas',
            'frequencyToX',
            'is-band-limited',
        ):
            assert needle in js


@pytest.mark.asyncio
async def test_camera_unavailable_maps_to_503_and_auth_runs_first() -> None:
    message = 'camera disconnected; reconnecting…'
    control = FakeControl()
    control.errors['status'] = CameraUnavailable(message)
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/api/status') as response:
            assert response.status == 503
            assert response.content_type == 'application/json'
            assert await response.json() == {'error': message}

    control = FakeControl()
    control.errors['status'] = CameraUnavailable(message)
    async with running_server(control, auth_token='secret') as (_, base, session):
        async with session.get(f'{base}/api/status') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        async with session.get(
            f'{base}/api/status',
            headers={'Authorization': 'Bearer secret'},
        ) as response:
            assert response.status == 503
            assert await response.json() == {'error': message}


@pytest.mark.asyncio
async def test_service_stream_progress_does_not_wait_for_ble_lock() -> None:
    service, _, stream = make_service()
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocking_start(options: StreamOptions) -> str:
        stream.started.append(options)
        started.set()
        await release.wait()
        return stream.url

    stream.start = blocking_start  # type: ignore[method-assign]
    progress_payload = {
        'running': True,
        'ok': None,
        'url': None,
        'started_at': 100.0,
        'finished_at': None,
        'elapsed_ms': 1200,
        'current_step': 'wifi',
        'current_message': 'Joining Wi-Fi',
        'events': [{'seq': 1, 'at': 100.0, 'elapsed_ms': 0, 'level': 'info', 'step': 'start', 'message': 'Starting'}],
    }
    stream.progress = progress_payload
    start_task = asyncio.create_task(service.start_stream({}))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        progress = await asyncio.wait_for(service.stream_progress(), timeout=0.5)
        assert progress == progress_payload
        assert not start_task.done()
    finally:
        release.set()
        result = await start_task
    assert result['url'] == stream.url


@pytest.mark.asyncio
async def test_stream_progress_route_and_auth() -> None:
    control = FakeControl()
    control.progress_result = {
        'running': True,
        'ok': None,
        'url': None,
        'started_at': 100.0,
        'finished_at': None,
        'elapsed_ms': 700,
        'current_step': 'configure',
        'current_message': 'Configuring livestream',
        'events': [
            {'seq': 1, 'at': 100.0, 'elapsed_ms': 0, 'level': 'info', 'step': 'start', 'message': 'Starting'},
        ],
    }
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/api/stream/progress') as response:
            assert response.status == 200
            assert await response.json() == control.progress_result

    control = FakeControl()
    control.progress_result = {'running': False, 'ok': True, 'events': []}
    async with running_server(control, auth_token='secret') as (_, base, session):
        async with session.get(f'{base}/api/stream/progress') as response:
            assert response.status == 401
            assert await response.json() == {'error': 'unauthorized'}
        async with session.get(
            f'{base}/api/stream/progress',
            headers={'Authorization': 'Bearer secret'},
        ) as response:
            assert response.status == 200
            assert await response.json() == control.progress_result


@pytest.mark.asyncio
async def test_dashboard_fullscreen_player_drawer_collapsed_panels_and_progress() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/') as response:
            html = await response.text()
        for required_id in (
            'settings-drawer',
            'settings-backdrop',
            'settings-toggle-button',
            'settings-close-button',
            'audio-panel-toggle',
            'audio-body',
            'stats-panel',
            'stats-toggle-button',
            'stream-progress',
            'progress-title',
            'progress-step',
            'progress-elapsed',
            'progress-bar',
            'progress-log',
            'progress-retry-button',
            'progress-close-button',
            'progress-hide-button',
            'progress-open-button',
        ):
            assert f'id="{required_id}"' in html
        assert 'id="settings-drawer" class="settings-drawer"' in html
        assert 'aria-hidden="true" inert' in html
        assert 'id="audio-body" class="audio-body" hidden' in html
        assert 'id="telemetry-strip" class="telemetry-strip" aria-label="Live telemetry" hidden' in html
        assert '<video id="stream-video" muted playsinline autoplay>' in html
        assert 'controls' not in html.split('<video id="stream-video"', 1)[1].split('>', 1)[0]
        assert 'preview-play-button' not in html
        assert 'id="progress-step" class="progress-step" role="status" aria-live="polite"' in html

        async with session.get(f'{base}/static/app.js') as response:
            js = await response.text()
        for needle in (
            '/api/stream/progress',
            'setSettingsDrawer',
            'setAudioExpanded',
            'setStatsExpanded',
            'applyVideoRotation',
            'handleVideoRotationChange',
            'gopro-video-rotation',
            'runStreamStart',
            'startStreamFromUi',
            'renderProgressPanel',
            'beginStreamProgress',
            'finishStreamProgress',
            'settings-open',
            'state.categoryOpen.get(category) === true',
            'settings-backdrop',
            'trapDrawerFocus',
            'requestFullscreen',
            'requestPictureInPicture',
            'lowLatencyMode: true',
            'maxLiveSyncPlaybackRate: 1.5',
            'updatePlayButton',
            'pictureInPictureEnabled',
            'renderLivestreamCameraSettings',
            'LIVESTREAM_CAMERA_KEYS',
            "setting.category !== 'Livestream'",
            'stream-fps',
            'stream-gop',
            'stream-idr',
        ):
            assert needle in js
        assert 'playbackRate' not in js
        assert 'video.controls = true' not in js

        async with session.get(f'{base}/static/style.css') as response:
            css = await response.text()
        for needle in (
            'height: 100dvh',
            'position: fixed',
            'translateX(100%)',
            '.settings-open .settings-drawer',
            '.preview-overlay',
            '.progress-panel',
            '.dock-popover',
            '.settings-grid',
            'grid-template-columns: repeat(2, minmax(0, 1fr))',
        ):
            assert needle in css


@pytest.mark.asyncio
async def test_dashboard_audio_hpf_raw_analyser_and_calibration_ui() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/') as response:
            html = await response.text()
        for required_id in (
            'audio-calibrate-button',
            'audio-calibrate-label',
            'audio-calibration-result',
            'i-target',
        ):
            assert f'id="{required_id}"' in html
        assert 'id="audio-calibrate-button" class="calibrate-btn" type="button"' in html
        assert 'aria-label="Calibrate background noise floor (2.5 s)"' in html
        assert 'Server denoise' in html
        assert 'Rumble cut' in html
        assert 'aria-describedby="denoise-hint"' in html

        async with session.get(f'{base}/static/app.js') as response:
            js = await response.text()
        for needle in (
            'createBiquadFilter',
            "'highpass'",
            'highpass.frequency',
            'rawAnalyser',
            'rawGain',
            'rawData',
            'rawFreqData',
            'audio-calibrate-button',
            'gopro-noise-calibration',
            'computeCalibration',
            'computeCalibrationBandShares',
            'medianValue',
            'percentileValue',
            'gateAmountFromThreshold',
            'sampleCalibrationFrame',
            'applyCalibrationResult',
            'handleCalibrationClick',
            'cancelCalibration',
            'gopro-sound-band',
            'gopro-sound-limit-db',
        ):
            assert needle in js

        async with session.get(f'{base}/static/style.css') as response:
            css = await response.text()
        assert '.calibrate-btn' in css
        assert '.audio-calibration-result' in css
        assert '.audio-calibration-row' in css


@pytest.mark.asyncio
async def test_dashboard_pair_onboarding_ui() -> None:
    control = FakeControl()
    async with running_server(control) as (_, base, session):
        async with session.get(f'{base}/') as response:
            html = await response.text()
        for required_id in (
            'pair-screen',
            'pair-title',
            'pair-adapter-select',
            'pair-adapter-note',
            'pair-status',
            'pair-log',
            'pair-hint',
            'pair-button',
            'pair-cancel-button',
        ):
            assert f'id="{required_id}"' in html
        assert '<section id="pair-screen" class="pair-screen" hidden aria-labelledby="pair-title">' in html
        assert 'for="pair-adapter-select"' in html
        assert 'Automatic (system default)' in html
        assert 'id="pair-status" class="pair-status" role="status" aria-live="polite"' in html
        assert 'id="pair-log" class="pair-log" aria-label="Pairing progress"' in html
        assert '<ol class="pair-steps">' in html
        assert 'Connections' in html
        assert 'Connect Device' in html
        assert 'phone' in html
        assert 'id="pair-button" class="btn btn-primary pair-button" type="button"' in html
        assert 'aria-label="Pair camera"' in html
        assert 'title="Pair camera"' in html
        assert 'id="pair-cancel-button" class="btn pair-cancel-button" type="button"' in html
        assert 'aria-label="Cancel pairing"' in html
        assert 'title="Cancel pairing"' in html
        for tag in re.findall(r'<button\b[^>]*>', html):
            assert 'aria-label=' in tag
            assert 'title=' in tag
        assert 'http://' not in html

        async with session.get(f'{base}/static/app.js') as response:
            assert response.status == 200
            js = await response.text()
        for needle in (
            '/api/pairing',
            '/api/pairing/start',
            '/api/pairing/cancel',
            'pair-screen',
            'pair-button',
            'pair-cancel-button',
            'pair-log',
            'pair-adapter-select',
            'loadPairing',
            'pollPairing',
            'renderPairing',
            'renderPairLog',
            'setPairScreen',
            'handleStartPairing',
            'handleCancelPairing',
            'ever_connected',
            'pairAdapterSelect.addEventListener(\'change\'',
            'state.pairing',
        ):
            assert needle in js

        async with session.get(f'{base}/static/style.css') as response:
            assert response.status == 200
            css = await response.text()
        for needle in (
            '.pair-screen',
            '.pair-card',
            '.pair-log',
            '.pair-log-line',
            '.pair-log-error',
            '.pair-status',
            '.pair-actions',
            '@media (max-width: 760px)',
            '@media (max-width: 560px)',
        ):
            assert needle in css
        assert 'http' not in css
