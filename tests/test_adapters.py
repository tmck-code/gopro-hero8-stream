from __future__ import annotations

from typing import Any

import pytest

from gopro_live import adapters
from gopro_live.adapters import (
    AdapterController,
    AdapterInfo,
    _adapters_from_objects,
    adapter_kwargs,
    list_adapters,
)


class Variant:
    def __init__(self, value: Any) -> None:
        self.value = value


def adapter_object(
    address: str | None = 'AA:BB:CC:DD:EE:00',
    alias: str | None = 'hci',
    powered: bool | None = True,
) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if address is not None:
        props['Address'] = Variant(address)
    if alias is not None:
        props['Alias'] = Variant(alias)
    if powered is not None:
        props['Powered'] = Variant(powered)
    return {'org.bluez.Adapter1': props}


def test_adapter_kwargs() -> None:
    assert adapter_kwargs('hci1') == {'bluez': {'adapter': 'hci1'}}
    assert adapter_kwargs(None) == {}
    assert adapter_kwargs('') == {}


def test_adapter_info_to_dict() -> None:
    info = AdapterInfo(name='hci0', address='AA:BB', alias='primary', powered=True)
    assert info.to_dict() == {'name': 'hci0', 'address': 'AA:BB', 'alias': 'primary', 'powered': True}
    assert AdapterInfo(name='hci1').to_dict() == {
        'name': 'hci1',
        'address': None,
        'alias': None,
        'powered': None,
    }


def test_adapters_from_objects_filters_paths_and_sorts_numerically() -> None:
    objects = {
        '/org/bluez/hci10': adapter_object(alias='ten', address='10:00:00:00:00:00'),
        '/org/bluez/hci2': adapter_object(alias='two', address='02:00:00:00:00:00', powered=False),
        '/org/bluez/hci0': adapter_object(alias='zero', address='00:00:00:00:00:00'),
        '/org/bluez/hci1': adapter_object(alias='one', address='01:00:00:00:00:00'),
        '/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF': adapter_object(),
        '/org/bluez/hci0/service0001': adapter_object(),
        '/org/bluez/hci0/dev_AA/service0001': adapter_object(),
        '/org/bluez': adapter_object(),
        '/org/bluez/hciX': adapter_object(),
        '/other/hci3': adapter_object(),
        '/org/bluez/hci0/dev_AA/char0001': {'org.bluez.GattCharacteristic1': {}},
    }

    result = _adapters_from_objects(objects)

    assert [info.name for info in result] == ['hci0', 'hci1', 'hci2', 'hci10']
    by_name = {info.name: info for info in result}
    assert by_name['hci0'] == AdapterInfo('hci0', '00:00:00:00:00:00', 'zero', True)
    assert by_name['hci2'] == AdapterInfo('hci2', '02:00:00:00:00:00', 'two', False)
    assert by_name['hci10'].alias == 'ten'


def test_adapters_from_objects_unwraps_variants_and_defaults_missing_props() -> None:
    objects = {
        '/org/bluez/hci3': adapter_object(address=None, alias=None, powered=None),
        '/org/bluez/hci4': {'org.bluez.Adapter1': {'Address': Variant('AA'), 'Alias': 'plain', 'Powered': False}},
        '/org/bluez/hci5': {'org.bluez.Device1': {'Address': Variant('BB')}},
    }

    result = _adapters_from_objects(objects)

    assert result == [
        AdapterInfo('hci3', None, None, None),
        AdapterInfo('hci4', 'AA', 'plain', False),
    ]


async def test_list_adapters_returns_empty_on_fetch_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom() -> dict[str, Any]:
        raise RuntimeError('no system bus')

    monkeypatch.setattr(adapters, '_fetch_managed_objects', boom)

    assert await list_adapters() == []


async def test_list_adapters_uses_fetched_objects(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch() -> dict[str, Any]:
        return {'/org/bluez/hci0': adapter_object(alias='zero')}

    monkeypatch.setattr(adapters, '_fetch_managed_objects', fake_fetch)

    result = await list_adapters()

    assert [info.name for info in result] == ['hci0']
    assert result[0].alias == 'zero'


class Lister:
    def __init__(self, adapters: list[AdapterInfo] | None = None, error: Exception | None = None) -> None:
        self.adapters = list(adapters or [])
        self.error = error
        self.calls = 0

    async def __call__(self) -> list[AdapterInfo]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.adapters)


HCI0 = AdapterInfo('hci0', '00:00:00:00:00:00', 'zero', True)
HCI1 = AdapterInfo('hci1', '01:00:00:00:00:00', 'one', True)


async def test_controller_snapshot_shape_and_hot_plug() -> None:
    lister = Lister([HCI0])
    controller = AdapterController('hci0', lister=lister)

    first = await controller.snapshot()
    assert first == {
        'selected': 'hci0',
        'adapters': [
            {'name': 'hci0', 'address': '00:00:00:00:00:00', 'alias': 'zero', 'powered': True},
        ],
    }

    lister.adapters.append(HCI1)
    second = await controller.snapshot()

    assert [item['name'] for item in second['adapters']] == ['hci0', 'hci1']
    assert lister.calls == 2


async def test_controller_snapshot_treats_lister_error_as_empty() -> None:
    lister = Lister(error=RuntimeError('dbus down'))
    controller = AdapterController('hci0', lister=lister)

    assert await controller.snapshot() == {'selected': 'hci0', 'adapters': []}


async def test_controller_select_valid_updates_and_calls_async_on_change() -> None:
    lister = Lister([HCI0, HCI1])
    changes: list[str | None] = []

    async def on_change() -> None:
        changes.append(controller.selected)

    controller = AdapterController('hci0', lister=lister, on_change=on_change)

    result = await controller.select('hci1')

    assert controller.selected == 'hci1'
    assert changes == ['hci1']
    assert result['selected'] == 'hci1'
    assert [item['name'] for item in result['adapters']] == ['hci0', 'hci1']


async def test_controller_select_valid_calls_sync_on_change() -> None:
    changes: list[str | None] = []

    def on_change() -> None:
        changes.append(controller.selected)

    controller = AdapterController(lister=Lister([HCI0]), on_change=on_change)

    await controller.select('hci0')

    assert controller.selected == 'hci0'
    assert changes == ['hci0']


async def test_controller_select_same_value_does_not_call_on_change() -> None:
    changes: list[int] = []

    def on_change() -> None:
        changes.append(1)

    controller = AdapterController('hci0', lister=Lister([HCI0]), on_change=on_change)

    result = await controller.select('hci0')

    assert result['selected'] == 'hci0'
    assert changes == []


async def test_controller_select_normalizes_blank_to_none() -> None:
    changes: list[str | None] = []

    def on_change() -> None:
        changes.append(controller.selected)

    controller = AdapterController('hci0', lister=Lister([HCI0]), on_change=on_change)

    result = await controller.select('   ')

    assert controller.selected is None
    assert result['selected'] is None
    assert changes == [None]


async def test_controller_select_none_from_none_is_noop() -> None:
    changes: list[int] = []

    def on_change() -> None:
        changes.append(1)

    controller = AdapterController(lister=Lister(), on_change=on_change)

    result = await controller.select(None)

    assert controller.selected is None
    assert result == {'selected': None, 'adapters': []}
    assert changes == []


async def test_controller_select_unknown_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    changes: list[int] = []

    def on_change() -> None:
        changes.append(1)

    controller = AdapterController('hci0', lister=Lister([HCI0]), on_change=on_change)

    with pytest.raises(ValueError, match='unknown Bluetooth adapter: hci9'):
        await controller.select('hci9')

    assert controller.selected == 'hci0'
    assert changes == []


async def test_controller_rejects_unknown_when_empty_or_erroring_lister() -> None:
    empty = AdapterController(lister=Lister())
    with pytest.raises(ValueError, match='unknown Bluetooth adapter: hci0'):
        await empty.select('hci0')

    broken = AdapterController(lister=Lister(error=RuntimeError('dbus down')))
    with pytest.raises(ValueError, match='unknown Bluetooth adapter: hci0'):
        await broken.select('hci0')


async def test_controller_select_none_works_with_empty_lister() -> None:
    controller = AdapterController('hci0', lister=Lister())

    result = await controller.select(None)

    assert controller.selected is None
    assert result == {'selected': None, 'adapters': []}


async def test_controller_select_strips_surrounding_whitespace() -> None:
    lister = Lister([HCI0])
    controller = AdapterController(lister=lister)

    result = await controller.select(' hci0 ')

    assert controller.selected == 'hci0'
    assert result['selected'] == 'hci0'
