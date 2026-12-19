'High-level GoPro HERO8 camera operations over a BLE Link.'

from __future__ import annotations

import asyncio
import zlib
from collections.abc import Iterable, Iterator

from .ble import Link
from .console import Console
from .errors import GoProError, SettingError
from .models import CameraStatus, LivestreamConfig, LivestreamStatus, WifiNetwork
from .protocol import (
    CMD_REQ,
    CMD_RSP,
    CMD_SETTINGS_JSON,
    CMD_STATUS_NAMES,
    KEEP_ALIVE,
    LOAD_VIDEO_GROUP,
    NET_REQ,
    NET_RSP,
    PRESET_GROUP_VIDEO,
    PRESET_GROUPS,
    PROV_IN_PROGRESS,
    PROV_NAMES,
    PROV_SUCCESS,
    QRY_REQ,
    QRY_RSP,
    QUERY_CAPS,
    QUERY_SETTINGS,
    QUERY_STATUS,
    RESULT_SUCCESS,
    SCANNING_FAILED,
    SCANNING_SUCCESS,
    SET_REQ,
    SET_RSP,
    SHUTTER_OFF,
    SHUTTER_ON,
    SLEEP,
    STATUS_NAMES,
    CommandAction,
    Feature,
    NetAction,
    ProtoBuilder,
    ProtoMessage,
    QueryAction,
    StatusId,
    parse_tlv,
)
from .settings import CATALOG


class GoProCamera:
    'One camera session: requests, responses and HERO8 protocol behaviour.'

    def __init__(self, link: Link, console: Console) -> None:
        self.link = link
        self.console = console

    async def start_notify(self) -> None:
        await self.link.start_notify()

    async def _write(self, uuid: str, payload: bytes) -> None:
        await self.link.write(uuid, payload)

    async def _wait_proto(
        self,
        uuid: str,
        feature: int,
        actions: set[int],
        timeout: float,
    ) -> tuple[int, ProtoMessage]:
        def match(msg: bytes) -> bool:
            return len(msg) >= 2 and msg[0] == feature and msg[1] in actions

        msg = await self.link.wait_for(uuid, match, timeout)
        return msg[1], ProtoMessage.decode(msg[2:])

    async def _command(self, payload: bytes, timeout: float = 5.0, uuid: str = CMD_REQ) -> int:
        'Send a TLV command (cmd id, params...) and return its status byte (0 = success).'
        rsp = {CMD_REQ: CMD_RSP, SET_REQ: SET_RSP}[uuid]
        await self._write(uuid, payload)
        msg = await self.link.wait_for(rsp, lambda m: len(m) >= 2 and m[0] == payload[0], timeout)
        return msg[1]

    async def _must(self, payload: bytes, what: str) -> None:
        status = await self._command(payload)
        if status != 0:
            raise GoProError(f'{what} rejected: {CMD_STATUS_NAMES.get(status, status)}')

    async def scan_networks(self) -> list[WifiNetwork]:
        self.console.info('camera scanning for Wi-Fi networks…')
        await self._write(NET_REQ, bytes([Feature.NETWORK, NetAction.SCAN_START]))
        while True:
            action, fields = await self._wait_proto(
                NET_RSP,
                Feature.NETWORK,
                {NetAction.SCAN_START_RSP, NetAction.SCAN_NOTIF},
                30,
            )
            state = fields.int(2 if action == NetAction.SCAN_START_RSP else 1)
            if action == NetAction.SCAN_START_RSP and fields.int(1) != RESULT_SUCCESS:
                raise GoProError(f'start scan rejected: {fields.fields}')
            if state in SCANNING_FAILED:
                raise GoProError(f'scan failed, state {state}')
            if action == NetAction.SCAN_NOTIF and state == SCANNING_SUCCESS:
                break
        scan_id, total = fields.int(2), fields.int(3, 0)
        self.console.info(f'{total} networks found, {fields.int(4, 0)} provisioned on camera')
        if total <= 0:
            return []
        req = ProtoBuilder().varint(1, 0).varint(2, total).varint(3, scan_id).build()
        await self._write(NET_REQ, bytes([Feature.NETWORK, NetAction.AP_ENTRIES]) + req)
        _, fields = await self._wait_proto(NET_RSP, Feature.NETWORK, {NetAction.AP_ENTRIES_RSP}, 10)
        if fields.int(1) != RESULT_SUCCESS:
            raise GoProError(f'get AP entries failed: {fields.fields}')
        return list(self._entries(fields))

    @staticmethod
    def _entries(fields: ProtoMessage) -> Iterator[WifiNetwork]:
        for raw in fields.fields.get(3, []):
            if not isinstance(raw, bytes):
                continue
            entry = ProtoMessage.decode(raw)
            yield WifiNetwork(entry.text(1), entry.int(2, 0), entry.int(4, 0), entry.int(5, 0))

    async def connect_wifi(self, ssid: str) -> None:
        self.console.info(f'asking camera to join provisioned network {ssid!r}…')
        body = ProtoBuilder().bytes(1, ssid.encode()).build()
        await self._write(NET_REQ, bytes([Feature.NETWORK, NetAction.CONNECT]) + body)
        _, fields = await self._wait_proto(NET_RSP, Feature.NETWORK, {NetAction.CONNECT_RSP}, 10)
        if fields.int(1) != RESULT_SUCCESS:
            raise GoProError(f'connect request rejected: {fields.fields}')
        state, timeout = fields.int(2), max(fields.int(3, 30), 30)
        while state not in PROV_SUCCESS:
            if state not in PROV_IN_PROGRESS:
                raise GoProError(f'Wi-Fi join failed: {PROV_NAMES.get(state, state)}')
            _, fields = await self._wait_proto(NET_RSP, Feature.NETWORK, {NetAction.PROV_NOTIF}, timeout)
            state = fields.int(1)
        self.console.ok(f'camera joined {ssid!r} ({PROV_NAMES[state]})')

    async def livestream_status(self, register: bool = False) -> LivestreamStatus:
        body = ProtoBuilder().varint(1, 1).varint(1, 2).build() if register else b''
        await self._write(QRY_REQ, bytes([Feature.QUERY, QueryAction.GET_LIVESTREAM_STATUS]) + body)
        _, fields = await self._wait_proto(QRY_RSP, Feature.QUERY, {QueryAction.LIVESTREAM_STATUS_RSP}, 10)
        return self._livestream_status(fields)

    @staticmethod
    def _livestream_status(fields: ProtoMessage) -> LivestreamStatus:
        return LivestreamStatus(fields.int(1), fields.int(2, 0))

    async def await_livestream_state(self, wanted: int, timeout: float) -> LivestreamStatus:
        async with asyncio.timeout(timeout):
            while True:
                _, fields = await self._wait_proto(
                    QRY_RSP,
                    Feature.QUERY,
                    {QueryAction.LIVESTREAM_STATUS_NOTIF, QueryAction.LIVESTREAM_STATUS_RSP},
                    timeout,
                )
                status = self._livestream_status(fields)
                self.console.info(f'livestream state: {status.describe()}')
                if status.state == wanted:
                    return status
                if status.is_failed:
                    raise GoProError(f'livestream failed: {status.describe()}')

    async def release_network(self) -> None:
        await self._write(CMD_REQ, bytes([Feature.COMMAND, CommandAction.RELEASE_NETWORK]))
        _, fields = await self._wait_proto(CMD_RSP, Feature.COMMAND, {CommandAction.RELEASE_RSP}, 10)
        if fields.int(1) != RESULT_SUCCESS:
            raise GoProError(f'release network rejected: {fields.fields}')

    async def configure_livestream(self, config: LivestreamConfig) -> None:
        builder = (
            ProtoBuilder()
            .bytes(1, config.url.encode())
            .varint(2, int(config.encode))
            .varint(3, config.window)
            .varint(7, config.min_bitrate)
            .varint(8, config.max_bitrate)
            .varint(9, config.start_bitrate)
        )
        if config.lens is not None:
            builder.varint(10, config.lens)
        await self._write(CMD_REQ, bytes([Feature.COMMAND, CommandAction.SET_LIVESTREAM]) + builder.build())
        _, fields = await self._wait_proto(CMD_RSP, Feature.COMMAND, {CommandAction.SET_LIVESTREAM_RSP}, 10)
        if fields.int(1) != RESULT_SUCCESS:
            raise GoProError(f'set livestream mode rejected: {fields.fields}')
        self.console.ok(f'livestream configured -> {config.url}')

    async def query_statuses(self, ids: Iterable[int] = tuple(STATUS_NAMES)) -> dict[int, int]:
        ids_tuple = tuple(ids)
        await self._write(QRY_REQ, bytes([QUERY_STATUS, *ids_tuple]))
        msg = await self.link.wait_for(QRY_RSP, lambda m: len(m) >= 2 and m[0] == QUERY_STATUS, 5)
        if msg[1] != 0:
            raise GoProError(f'status query failed: {msg.hex(" ")}')
        return dict(parse_tlv(msg[2:]))

    async def status_snapshot(self) -> CameraStatus:
        values = await self.query_statuses()
        livestream = await self.livestream_status(register=False)
        return CameraStatus(
            battery=values.get(StatusId.BATTERY, -1),
            battery_bars=values.get(StatusId.BATTERY_BARS, -1),
            encoding=values.get(StatusId.ENCODING, -1),
            busy=values.get(StatusId.BUSY, -1),
            wifi_enabled=values.get(StatusId.WIFI_ENABLED, -1),
            ap_mode=values.get(StatusId.AP_MODE, -1),
            wifi_provisioned=values.get(StatusId.WIFI_PROVISIONED, -1),
            flatmode=values.get(StatusId.FLATMODE, -1),
            preset_id=values.get(StatusId.PRESET_ID, -1),
            preset_group=values.get(StatusId.PRESET_GROUP, -1),
            livestream=livestream,
        )

    async def ensure_video_mode(self) -> None:
        'HERO8 only live streams from the video preset group; in photo mode the shutter just takes a photo.'
        group = (await self.query_statuses((StatusId.PRESET_GROUP,))).get(StatusId.PRESET_GROUP)
        if group == PRESET_GROUP_VIDEO:
            return
        self.console.info(f'camera is in {PRESET_GROUPS.get(group or -1, group)} mode; loading video preset group')
        await self._must(LOAD_VIDEO_GROUP, 'load video preset group')
        group = (await self.query_statuses((StatusId.PRESET_GROUP,))).get(StatusId.PRESET_GROUP)
        if group != PRESET_GROUP_VIDEO:
            raise GoProError(f'camera did not switch to video mode (preset group {group})')
        self.console.ok('video mode')

    async def shutter(self, on: bool) -> int:
        return await self._command(SHUTTER_ON if on else SHUTTER_OFF)

    async def keep_alive(self) -> None:
        await self._command(KEEP_ALIVE, uuid=SET_REQ)

    async def sleep(self) -> None:
        await self._must(SLEEP, 'sleep')

    async def query_tlv(self, query: int, ids: Iterable[int], timeout: float = 5.0) -> list[tuple[int, int]]:
        'Send a TLV query (no ids = all) and return its (id, value) pairs; length-0 ids are dropped.'
        ids_tuple = tuple(ids)
        await self._write(QRY_REQ, bytes([query, *ids_tuple]))
        msg = await self.link.wait_for(QRY_RSP, lambda m: len(m) >= 2 and m[0] == query, timeout)
        if msg[1] != 0:
            raise GoProError(
                f'query 0x{query:02x} {list(ids_tuple)} rejected: {CMD_STATUS_NAMES.get(msg[1], msg[1])}',
            )
        return list(parse_tlv(msg[2:]))

    async def query_settings(self, ids: Iterable[int] = ()) -> dict[int, int]:
        'Current setting values; if the batch is rejected, retry id by id and skip the failures.'
        ids_tuple = tuple(ids)
        try:
            return dict(await self.query_tlv(QUERY_SETTINGS, ids_tuple))
        except (GoProError, TimeoutError) as exc:
            if len(ids_tuple) <= 1:
                raise
            self.console.info(f'batch settings query failed ({exc or "timeout"}); querying one at a time')
        values: dict[int, int] = {}
        for ident in ids_tuple:
            try:
                values.update(await self.query_tlv(QUERY_SETTINGS, (ident,), timeout=3.0))
            except (GoProError, TimeoutError):
                continue
        return values

    async def capabilities(self, ids: Iterable[int]) -> dict[int, list[int]]:
        ids_tuple = tuple(ids)
        try:
            pairs = await self.query_tlv(QUERY_CAPS, ids_tuple)
        except TimeoutError:
            raise GoProError(
                'no reply to the capabilities query (this model/firmware may not implement 0x32)',
            ) from None
        if not pairs:
            raise GoProError(
                'camera returned no capabilities (this model/firmware may not implement query 0x32)',
            )
        caps: dict[int, list[int]] = {}
        for ident, value in pairs:
            caps.setdefault(ident, []).append(value)
        return caps

    async def set_setting(self, ident: int, value: int) -> int:
        'Write a setting on 0074 and return the status byte from 0075 (0 = success).'
        width = 1 if value < 0x100 else 4
        payload = bytes([ident, width]) + value.to_bytes(width, 'big')
        return await self._command(payload, uuid=SET_REQ)

    async def update_setting(self, ident: int, value: int) -> int:
        'Write a setting, check the status and read it back to confirm what the camera accepted.'
        try:
            status = await self.set_setting(ident, value)
        except TimeoutError:
            raise GoProError(f'no reply to set {CATALOG.name(ident)} (unknown setting id?)') from None
        if status != 0:
            raise SettingError(
                f'camera rejected {CATALOG.name(ident)} = {CATALOG.describe(ident, value)}: '
                f'{CMD_STATUS_NAMES.get(status, status)} (not valid in the current mode? try: caps)',
            )
        self.console.ok(f'camera accepted {CATALOG.name(ident)} = {CATALOG.describe(ident, value)}')
        await asyncio.sleep(0.5)
        got = (await self.query_settings((ident,))).get(ident)
        if got is None:
            raise SettingError(f'could not read {CATALOG.name(ident)} back')
        self.console.print(f'{CATALOG.name(ident)}: {CATALOG.describe(ident, got)}')
        if got != value:
            raise SettingError(
                f'camera accepted the write but reads back {CATALOG.describe(ident, got)}, '
                f'not {CATALOG.describe(ident, value)}',
            )
        return got

    async def settings_json(self) -> bytes:
        await self._write(CMD_REQ, bytes([CMD_SETTINGS_JSON]))
        msg = await self.link.wait_for(CMD_RSP, lambda m: len(m) >= 2 and m[0] == CMD_SETTINGS_JSON, 30)
        if msg[1] != 0:
            raise GoProError(f'settings JSON request rejected: {CMD_STATUS_NAMES.get(msg[1], msg[1])}')
        return zlib.decompress(msg[2:], wbits=zlib.MAX_WBITS | 32)  # | 32: accept gzip or zlib headers
