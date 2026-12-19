'Bluetooth adapter enumeration and selection.'

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

_ADAPTER_PATH = re.compile(r'^/org/bluez/hci(\d+)$')
_OBJECT_MANAGER_IFACE = 'org.freedesktop.DBus.ObjectManager'
_ADAPTER_IFACE = 'org.bluez.Adapter1'


@dataclass(frozen=True)
class AdapterInfo:
    'A Bluetooth adapter discovered through BlueZ.'

    name: str
    address: str | None = None
    alias: str | None = None
    powered: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'address': self.address,
            'alias': self.alias,
            'powered': self.powered,
        }


def adapter_kwargs(adapter: str | None) -> dict[str, Any]:
    'Bleak keyword arguments selecting a BlueZ adapter.'
    if not adapter:
        return {}
    return {'bluez': {'adapter': adapter}}


def _unwrap(value: Any) -> Any:
    'Unwrap a dbus_fast Variant while accepting plain values.'
    return getattr(value, 'value', value)


def _adapters_from_objects(objects: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> list[AdapterInfo]:
    'Extract adapters from BlueZ GetManagedObjects output, sorted by hci index.'
    found: list[tuple[int, AdapterInfo]] = []
    for path, interfaces in objects.items():
        match = _ADAPTER_PATH.match(path)
        if match is None:
            continue
        props = interfaces.get(_ADAPTER_IFACE)
        if not isinstance(props, Mapping):
            continue
        address = _unwrap(props.get('Address'))
        alias = _unwrap(props.get('Alias'))
        powered = _unwrap(props.get('Powered'))
        found.append(
            (
                int(match.group(1)),
                AdapterInfo(
                    name=path.rsplit('/', 1)[-1],
                    address=None if address is None else str(address),
                    alias=None if alias is None else str(alias),
                    powered=None if powered is None else bool(powered),
                ),
            )
        )
    found.sort(key=lambda item: item[0])
    return [info for _, info in found]


async def _fetch_managed_objects() -> dict[str, dict[str, dict[str, Any]]]:
    'Query BlueZ for all managed objects over the system D-Bus.'
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        introspection = await bus.introspect('org.bluez', '/')
        proxy = bus.get_proxy_object('org.bluez', '/', introspection)
        manager: Any = proxy.get_interface(_OBJECT_MANAGER_IFACE)
        objects = await manager.call_get_managed_objects()
        return dict(objects)
    finally:
        bus.disconnect()


async def list_adapters() -> list[AdapterInfo]:
    'List BlueZ adapters, returning an empty list on any D-Bus or import error.'
    try:
        return _adapters_from_objects(await _fetch_managed_objects())
    except Exception as exc:
        log.debug('Bluetooth adapter enumeration failed: %s', exc)
        return []


class AdapterController:
    'Holds the selected Bluetooth adapter and reports available adapters.'

    def __init__(
        self,
        selected: str | None = None,
        *,
        lister: Callable[[], Awaitable[list[AdapterInfo]]] = list_adapters,
        on_change: Callable[[], Awaitable[None] | None] | None = None,
    ) -> None:
        self.selected = selected
        self._lister = lister
        self._on_change = on_change

    async def _list(self) -> list[AdapterInfo]:
        try:
            return await self._lister()
        except Exception as exc:
            log.debug('Bluetooth adapter listing failed: %s', exc)
            return []

    async def snapshot(self) -> dict[str, Any]:
        adapters = await self._list()
        return {
            'selected': self.selected,
            'adapters': [adapter.to_dict() for adapter in adapters],
        }

    async def select(self, adapter: str | None) -> dict[str, Any]:
        name = None if adapter is None else adapter.strip() or None
        if name is not None:
            adapters = await self._list()
            if not any(info.name == name for info in adapters):
                raise ValueError(f'unknown Bluetooth adapter: {name}')
        if name != self.selected:
            self.selected = name
            if self._on_change is not None:
                result = self._on_change()
                if inspect.isawaitable(result):
                    await result
        return await self.snapshot()
