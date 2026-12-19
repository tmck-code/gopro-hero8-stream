'Behavior tests for GoProCamera over the Link seam.'

from __future__ import annotations

import asyncio
import gzip
import zlib
from collections.abc import Callable, Iterable, Sequence

import pytest

from gopro_live.camera import GoProCamera
from gopro_live.console import NullConsole
from gopro_live.errors import GoProError, SettingError
from gopro_live.models import LivestreamConfig, LivestreamStatus, WifiNetwork
from gopro_live.protocol import (
    CMD_REQ,
    CMD_RSP,
    CMD_SETTINGS_JSON,
    CMD_STATUS_NAMES,
    KEEP_ALIVE,
    LOAD_VIDEO_GROUP,
    NET_REQ,
    NET_RSP,
    PRESET_GROUP_VIDEO,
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
    CommandAction,
    Feature,
    LivestreamState,
    NetAction,
    ProtoBuilder,
    ProtoMessage,
    QueryAction,
    StatusId,
)

ResponseList = Sequence[tuple[str, bytes]]
Responder = Callable[[str, bytes], ResponseList]


class FakeLink:
    'Deterministic Link implementation: writes may enqueue scripted responses.'

    def __init__(self, responder: Responder | None = None) -> None:
        self.writes: list[tuple[str, bytes]] = []
        self.notify_started = False
        self.responder = responder
        self.queues: dict[str, list[bytes]] = {}

    async def start_notify(self) -> None:
        self.notify_started = True

    async def write(self, uuid: str, payload: bytes) -> None:
        self.writes.append((uuid, payload))
        if self.responder is not None:
            for response_uuid, message in self.responder(uuid, payload):
                self.push(response_uuid, message)

    def push(self, uuid: str, message: bytes) -> None:
        self.queues.setdefault(uuid, []).append(message)

    async def wait_for(self, uuid: str, match: Callable[[bytes], bool], timeout: float) -> bytes:
        queue = self.queues.setdefault(uuid, [])
        while queue:
            message = queue.pop(0)
            if match(message):
                return message
        raise TimeoutError(f'timed out waiting for {uuid}')


@pytest.fixture
def fast_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, 'sleep', _sleep)


def encode_tlv(pairs: Iterable[tuple[int, int]]) -> bytes:
    out = bytearray()
    for ident, value in pairs:
        width = max(1, (value.bit_length() + 7) // 8)
        out += bytes([ident, width]) + value.to_bytes(width, 'big')
    return bytes(out)


def proto_rsp(feature: Feature, action: int, body: bytes = b'') -> bytes:
    return bytes([feature, action]) + body


def qry_proto_rsp(action: QueryAction, body: bytes = b'') -> bytes:
    return proto_rsp(Feature.QUERY, action, body)


def cmd_proto_rsp(action: CommandAction, body: bytes = b'') -> bytes:
    return proto_rsp(Feature.COMMAND, action, body)


def net_proto_rsp(action: NetAction, body: bytes = b'') -> bytes:
    return proto_rsp(Feature.NETWORK, action, body)


def livestream_body(state: int, error: int = 0) -> bytes:
    return ProtoBuilder().varint(1, state).varint(2, error).build()


def tlv_reply(query: int, pairs: Iterable[tuple[int, int]], status: int = 0) -> bytes:
    return bytes([query, status]) + encode_tlv(pairs)


@pytest.mark.asyncio
async def test_start_notify_delegates_to_link() -> None:
    link = FakeLink()
    camera = GoProCamera(link, NullConsole())
    await camera.start_notify()
    assert link.notify_started


@pytest.mark.asyncio
async def test_livestream_status_parses_state_and_error() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload[:2] == bytes([Feature.QUERY, QueryAction.GET_LIVESTREAM_STATUS]):
            return [(QRY_RSP, qry_proto_rsp(QueryAction.LIVESTREAM_STATUS_RSP, livestream_body(3, 2)))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    status = await camera.livestream_status()
    assert status == LivestreamStatus(3, 2)
    assert status.state_name == 'streaming'
    assert status.error_name == 'create stream (bad URL / server)'
    assert status.is_streaming
    assert not status.is_failed
    assert status.describe() == 'streaming, error: create stream (bad URL / server)'
    assert link.writes == [(QRY_REQ, bytes([Feature.QUERY, QueryAction.GET_LIVESTREAM_STATUS]))]

    await camera.livestream_status(register=True)
    assert len(link.writes) == 2
    register_payload = link.writes[1][1]
    assert register_payload[:2] == bytes([Feature.QUERY, QueryAction.GET_LIVESTREAM_STATUS])
    assert list(ProtoMessage.decode(register_payload[2:]).ints(1)) == [1, 2]


@pytest.mark.asyncio
async def test_await_livestream_state_skips_nonmatching_and_returns_wanted() -> None:
    link = FakeLink()
    link.push(QRY_RSP, qry_proto_rsp(QueryAction.GET_LIVESTREAM_STATUS, b''))
    link.push(QRY_RSP, qry_proto_rsp(QueryAction.LIVESTREAM_STATUS_NOTIF, livestream_body(1)))
    link.push(QRY_RSP, qry_proto_rsp(QueryAction.LIVESTREAM_STATUS_RSP, livestream_body(3)))
    camera = GoProCamera(link, NullConsole())

    status = await camera.await_livestream_state(LivestreamState.STREAMING, 1.0)
    assert status == LivestreamStatus(3, 0)
    assert link.writes == []


@pytest.mark.asyncio
async def test_await_livestream_state_raises_on_failed_states() -> None:
    cases = [
        (LivestreamState.FAILED, 3, 'livestream failed: failed, error: out of memory'),
        (LivestreamState.UNAVAILABLE, 40, 'livestream failed: unavailable, error: SD card full'),
    ]
    for state, error, expected in cases:
        link = FakeLink()
        link.push(QRY_RSP, qry_proto_rsp(QueryAction.LIVESTREAM_STATUS_NOTIF, livestream_body(state, error)))
        camera = GoProCamera(link, NullConsole())
        with pytest.raises(GoProError) as excinfo:
            await camera.await_livestream_state(LivestreamState.STREAMING, 1.0)
        assert str(excinfo.value) == expected


@pytest.mark.asyncio
async def test_configure_livestream_encodes_fields_and_waits_for_response() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == CMD_REQ and payload[:2] == bytes([Feature.COMMAND, CommandAction.SET_LIVESTREAM]):
            body = ProtoBuilder().varint(1, RESULT_SUCCESS).build()
            return [(CMD_RSP, cmd_proto_rsp(CommandAction.SET_LIVESTREAM_RSP, body))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    config = LivestreamConfig(
        url='rtmp://192.168.1.50:1935/live/gopro',
        window=12,
        lens=4,
        encode=True,
        min_bitrate=1000,
        max_bitrate=4000,
        start_bitrate=2000,
    )
    await camera.configure_livestream(config)

    uuid, payload = link.writes[0]
    assert uuid == CMD_REQ
    assert payload[:2] == bytes([Feature.COMMAND, CommandAction.SET_LIVESTREAM])
    message = ProtoMessage.decode(payload[2:])
    assert message.text(1) == config.url
    assert message.int(2) == 1
    assert message.int(3) == 12
    assert message.int(7) == 1000
    assert message.int(8) == 4000
    assert message.int(9) == 2000
    assert message.int(10) == 4


@pytest.mark.asyncio
async def test_configure_livestream_omits_absent_lens_and_reports_rejection() -> None:
    responses = [cmd_proto_rsp(CommandAction.SET_LIVESTREAM_RSP, ProtoBuilder().varint(1, RESULT_SUCCESS).build())]

    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == CMD_REQ and payload[:2] == bytes([Feature.COMMAND, CommandAction.SET_LIVESTREAM]):
            return [(CMD_RSP, responses.pop(0))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    config = LivestreamConfig(
        url='rtmp://host/live',
        window=7,
        lens=None,
        encode=False,
        min_bitrate=1000,
        max_bitrate=4000,
        start_bitrate=2000,
    )
    await camera.configure_livestream(config)
    message = ProtoMessage.decode(link.writes[0][1][2:])
    assert 10 not in message.fields
    assert message.int(2) == 0
    assert message.int(3) == 7

    responses.append(cmd_proto_rsp(CommandAction.SET_LIVESTREAM_RSP, ProtoBuilder().varint(1, 0).build()))
    with pytest.raises(GoProError, match='set livestream mode rejected'):
        await camera.configure_livestream(config)


@pytest.mark.asyncio
async def test_query_settings_falls_back_when_batch_is_rejected() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid != QRY_REQ or payload[0] != QUERY_SETTINGS:
            return []
        ids = tuple(payload[1:])
        if len(ids) > 1:
            return [(QRY_RSP, bytes([QUERY_SETTINGS, 1]))]
        if ids == (10,):
            return [(QRY_RSP, tlv_reply(QUERY_SETTINGS, [(10, 5)]))]
        if ids == (20,):
            return [(QRY_RSP, bytes([QUERY_SETTINGS, 2]))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    assert await camera.query_settings((10, 20, 30)) == {10: 5}
    assert [payload for uuid, payload in link.writes] == [
        bytes([QUERY_SETTINGS, 10, 20, 30]),
        bytes([QUERY_SETTINGS, 10]),
        bytes([QUERY_SETTINGS, 20]),
        bytes([QUERY_SETTINGS, 30]),
    ]
    assert all(uuid == QRY_REQ for uuid, _ in link.writes)


@pytest.mark.asyncio
async def test_query_settings_falls_back_when_batch_times_out_and_single_rejection_raises() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid != QRY_REQ or payload[0] != QUERY_SETTINGS:
            return []
        ids = tuple(payload[1:])
        if len(ids) > 1:
            return []
        if ids == (42,):
            return [(QRY_RSP, tlv_reply(QUERY_SETTINGS, [(42, 9)]))]
        if ids == (7,):
            return [(QRY_RSP, bytes([QUERY_SETTINGS, 1]))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    assert await camera.query_settings((42, 43)) == {42: 9}
    with pytest.raises(GoProError, match='rejected'):
        await camera.query_settings((7,))


@pytest.mark.asyncio
async def test_update_setting_success_reads_back_value(fast_sleep: None) -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == SET_REQ and payload == bytes([118, 1, 2]):
            return [(SET_RSP, bytes([118, 0]))]
        if uuid == QRY_REQ and payload == bytes([QUERY_SETTINGS, 118]):
            return [(QRY_RSP, tlv_reply(QUERY_SETTINGS, [(118, 2)]))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    assert await camera.update_setting(118, 2) == 2
    assert link.writes == [
        (SET_REQ, bytes([118, 1, 2])),
        (QRY_REQ, bytes([QUERY_SETTINGS, 118])),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(('status', 'phrase'), [(1, 'error'), (2, 'invalid parameter')])
async def test_update_setting_reports_camera_rejection(status: int, phrase: str) -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == SET_REQ:
            return [(SET_RSP, bytes([118, status]))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    with pytest.raises(SettingError) as excinfo:
        await camera.update_setting(118, 2)
    message = str(excinfo.value)
    assert 'camera rejected ev (118) = +1.0 [2]' in message
    assert phrase in message
    assert CMD_STATUS_NAMES[status] == phrase
    assert len(link.writes) == 1


@pytest.mark.asyncio
async def test_update_setting_mismatch_raises_setting_error(fast_sleep: None) -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == SET_REQ:
            return [(SET_RSP, bytes([118, 0]))]
        if uuid == QRY_REQ:
            return [(QRY_RSP, tlv_reply(QUERY_SETTINGS, [(118, 3)]))]
        return []

    camera = GoProCamera(FakeLink(responder), NullConsole())
    with pytest.raises(SettingError) as excinfo:
        await camera.update_setting(118, 2)
    message = str(excinfo.value)
    assert 'reads back' in message
    assert '+0.5 [3]' in message
    assert '+1.0 [2]' in message


@pytest.mark.asyncio
async def test_update_setting_missing_readback_raises_setting_error(fast_sleep: None) -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == SET_REQ:
            return [(SET_RSP, bytes([118, 0]))]
        if uuid == QRY_REQ:
            return [(QRY_RSP, bytes([QUERY_SETTINGS, 0]))]
        return []

    camera = GoProCamera(FakeLink(responder), NullConsole())
    with pytest.raises(SettingError) as excinfo:
        await camera.update_setting(118, 2)
    assert str(excinfo.value) == 'could not read ev (118) back'


@pytest.mark.asyncio
async def test_update_setting_timeout_raises_gopro_error() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    with pytest.raises(GoProError) as excinfo:
        await camera.update_setting(118, 2)
    assert type(excinfo.value) is GoProError
    assert str(excinfo.value) == 'no reply to set ev (118) (unknown setting id?)'
    assert link.writes == [(SET_REQ, bytes([118, 1, 2]))]


@pytest.mark.asyncio
async def test_set_setting_encodes_width_and_returns_status() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == SET_REQ:
            return [(SET_RSP, bytes([payload[0], 2]))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    assert await camera.set_setting(65, 12) == 2
    assert await camera.set_setting(65, 0x01020304) == 2
    assert link.writes == [
        (SET_REQ, bytes([65, 1, 12])),
        (SET_REQ, bytes([65, 4, 1, 2, 3, 4])),
    ]


@pytest.mark.asyncio
async def test_status_snapshot_maps_fields_and_livestream() -> None:
    values = {
        StatusId.BATTERY: 87,
        StatusId.BATTERY_BARS: 3,
        StatusId.ENCODING: 0,
        StatusId.BUSY: 1,
        StatusId.WIFI_ENABLED: 1,
        StatusId.AP_MODE: 0,
        StatusId.WIFI_PROVISIONED: 1,
        StatusId.FLATMODE: 12,
        StatusId.PRESET_GROUP: 1000,
        StatusId.PRESET_ID: 5,
    }

    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload[:2] == bytes([Feature.QUERY, QueryAction.GET_LIVESTREAM_STATUS]):
            return [(QRY_RSP, qry_proto_rsp(QueryAction.LIVESTREAM_STATUS_RSP, livestream_body(3)))]
        if uuid == QRY_REQ and payload[0] == QUERY_STATUS:
            return [(QRY_RSP, bytes([QUERY_STATUS, 0]) + encode_tlv(values.items()))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    snapshot = await camera.status_snapshot()

    assert snapshot.battery == 87
    assert snapshot.battery_bars == 3
    assert snapshot.encoding == 0
    assert snapshot.busy == 1
    assert snapshot.wifi_enabled == 1
    assert snapshot.ap_mode == 0
    assert snapshot.wifi_provisioned == 1
    assert snapshot.flatmode == 12
    assert snapshot.preset_group == 1000
    assert snapshot.preset_id == 5
    assert snapshot.flatmode_name == 'video'
    assert snapshot.preset_group_name == 'video'
    assert snapshot.livestream == LivestreamStatus(3, 0)

    data = snapshot.to_dict()
    assert set(data) == {
        'battery',
        'battery_bars',
        'encoding',
        'busy',
        'wifi_enabled',
        'ap_mode',
        'wifi_provisioned',
        'flatmode',
        'flatmode_name',
        'preset_group',
        'preset_group_name',
        'preset_id',
        'livestream',
    }
    livestream_dict = snapshot.livestream.to_dict()
    assert set(livestream_dict) == {
        'state',
        'state_name',
        'error',
        'error_name',
        'description',
        'streaming',
        'failed',
    }
    assert data['livestream'] == livestream_dict

    status_write = link.writes[0]
    assert status_write[0] == QRY_REQ
    assert status_write[1][0] == QUERY_STATUS
    assert set(status_write[1][1:]) == {int(status) for status in StatusId}


@pytest.mark.asyncio
async def test_status_snapshot_tolerates_missing_ids() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload[:2] == bytes([Feature.QUERY, QueryAction.GET_LIVESTREAM_STATUS]):
            return [(QRY_RSP, qry_proto_rsp(QueryAction.LIVESTREAM_STATUS_RSP, livestream_body(0)))]
        if uuid == QRY_REQ and payload[0] == QUERY_STATUS:
            pairs = [(int(StatusId.BATTERY), 50), (int(StatusId.PRESET_GROUP), 1001)]
            return [(QRY_RSP, bytes([QUERY_STATUS, 0]) + encode_tlv(pairs))]
        return []

    camera = GoProCamera(FakeLink(responder), NullConsole())
    snapshot = await camera.status_snapshot()
    assert snapshot.battery == 50
    assert snapshot.battery_bars == -1
    assert snapshot.encoding == -1
    assert snapshot.busy == -1
    assert snapshot.flatmode_name is None
    assert snapshot.preset_group == 1001
    assert snapshot.preset_group_name == 'photo'
    assert snapshot.livestream == LivestreamStatus(0, 0)


@pytest.mark.asyncio
async def test_ensure_video_mode_noop_when_already_video_group() -> None:
    group_query = bytes([QUERY_STATUS, int(StatusId.PRESET_GROUP)])

    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload == group_query:
            pairs = [(int(StatusId.PRESET_GROUP), PRESET_GROUP_VIDEO)]
            return [(QRY_RSP, bytes([QUERY_STATUS, 0]) + encode_tlv(pairs))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    await camera.ensure_video_mode()
    assert link.writes == [(QRY_REQ, group_query)]


@pytest.mark.asyncio
async def test_ensure_video_mode_loads_video_group_and_rechecks() -> None:
    groups = [1001, PRESET_GROUP_VIDEO]
    group_query = bytes([QUERY_STATUS, int(StatusId.PRESET_GROUP)])

    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload == group_query:
            pairs = [(int(StatusId.PRESET_GROUP), groups.pop(0))]
            return [(QRY_RSP, bytes([QUERY_STATUS, 0]) + encode_tlv(pairs))]
        if uuid == CMD_REQ and payload == LOAD_VIDEO_GROUP:
            return [(CMD_RSP, bytes([LOAD_VIDEO_GROUP[0], 0]))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    await camera.ensure_video_mode()
    assert groups == []
    assert link.writes == [
        (QRY_REQ, group_query),
        (CMD_REQ, LOAD_VIDEO_GROUP),
        (QRY_REQ, group_query),
    ]


@pytest.mark.asyncio
async def test_ensure_video_mode_reports_load_rejection_and_failed_switch() -> None:
    group_query = bytes([QUERY_STATUS, int(StatusId.PRESET_GROUP)])

    def rejecting(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload == group_query:
            pairs = [(int(StatusId.PRESET_GROUP), 1001)]
            return [(QRY_RSP, bytes([QUERY_STATUS, 0]) + encode_tlv(pairs))]
        if uuid == CMD_REQ and payload == LOAD_VIDEO_GROUP:
            return [(CMD_RSP, bytes([LOAD_VIDEO_GROUP[0], 1]))]
        return []

    camera = GoProCamera(FakeLink(rejecting), NullConsole())
    with pytest.raises(GoProError, match='load video preset group rejected: error'):
        await camera.ensure_video_mode()

    def stuck(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload == group_query:
            pairs = [(int(StatusId.PRESET_GROUP), 1001)]
            return [(QRY_RSP, bytes([QUERY_STATUS, 0]) + encode_tlv(pairs))]
        if uuid == CMD_REQ and payload == LOAD_VIDEO_GROUP:
            return [(CMD_RSP, bytes([LOAD_VIDEO_GROUP[0], 0]))]
        return []

    camera = GoProCamera(FakeLink(stuck), NullConsole())
    with pytest.raises(GoProError, match='did not switch to video mode') as excinfo:
        await camera.ensure_video_mode()
    assert 'preset group 1001' in str(excinfo.value)


@pytest.mark.asyncio
async def test_scan_networks_decodes_protobuf_entries() -> None:
    home = (
        ProtoBuilder()
        .bytes(1, b'HomeNet')
        .varint(2, 4)
        .varint(4, 5180)
        .varint(5, 0x02 | 0x08)
        .build()
    )
    cafe = ProtoBuilder().bytes(1, b'Cafe').varint(2, 2).varint(4, 2412).varint(5, 0).build()
    start_payload = bytes([Feature.NETWORK, NetAction.SCAN_START])
    entries_payload = bytes([Feature.NETWORK, NetAction.AP_ENTRIES])

    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == NET_REQ and payload == start_payload:
            start_rsp = ProtoBuilder().varint(1, RESULT_SUCCESS).varint(2, 0).build()
            notif = (
                ProtoBuilder()
                .varint(1, SCANNING_SUCCESS)
                .varint(2, 7)
                .varint(3, 2)
                .varint(4, 1)
                .build()
            )
            return [
                (NET_RSP, net_proto_rsp(NetAction.SCAN_START_RSP, start_rsp)),
                (NET_RSP, net_proto_rsp(NetAction.SCAN_NOTIF, notif)),
            ]
        if uuid == NET_REQ and payload[:2] == entries_payload:
            body = (
                ProtoBuilder()
                .varint(1, RESULT_SUCCESS)
                .bytes(3, home)
                .bytes(3, cafe)
                .build()
            )
            return [(NET_RSP, net_proto_rsp(NetAction.AP_ENTRIES_RSP, body))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    networks = await camera.scan_networks()
    assert networks == [WifiNetwork('HomeNet', 4, 5180, 10), WifiNetwork('Cafe', 2, 2412, 0)]
    assert networks[0].associated and networks[0].configured
    assert not networks[1].associated and not networks[1].configured

    assert link.writes[0] == (NET_REQ, start_payload)
    assert link.writes[1][0] == NET_REQ
    assert link.writes[1][1][:2] == entries_payload
    request = ProtoMessage.decode(link.writes[1][1][2:])
    assert (request.int(1), request.int(2), request.int(3)) == (0, 2, 7)


@pytest.mark.asyncio
async def test_scan_networks_reports_start_and_scan_failures() -> None:
    start_payload = bytes([Feature.NETWORK, NetAction.SCAN_START])

    def start_rejected(uuid: str, payload: bytes) -> ResponseList:
        if uuid == NET_REQ and payload == start_payload:
            body = ProtoBuilder().varint(1, 0).varint(2, 0).build()
            return [(NET_RSP, net_proto_rsp(NetAction.SCAN_START_RSP, body))]
        return []

    camera = GoProCamera(FakeLink(start_rejected), NullConsole())
    with pytest.raises(GoProError, match='start scan rejected'):
        await camera.scan_networks()

    def notif_failed(uuid: str, payload: bytes) -> ResponseList:
        if uuid == NET_REQ and payload == start_payload:
            start_body = ProtoBuilder().varint(1, RESULT_SUCCESS).varint(2, 0).build()
            notif_body = ProtoBuilder().varint(1, 3).varint(2, 0).build()
            return [
                (NET_RSP, net_proto_rsp(NetAction.SCAN_START_RSP, start_body)),
                (NET_RSP, net_proto_rsp(NetAction.SCAN_NOTIF, notif_body)),
            ]
        return []

    camera = GoProCamera(FakeLink(notif_failed), NullConsole())
    with pytest.raises(GoProError, match='scan failed, state 3'):
        await camera.scan_networks()
    assert 3 in SCANNING_FAILED


@pytest.mark.asyncio
async def test_capabilities_groups_ids_and_handles_empty_or_timeout() -> None:
    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload[0] == QUERY_CAPS:
            pairs = [(2, 1), (2, 4), (2, 9), (3, 8)]
            return [(QRY_RSP, tlv_reply(QUERY_CAPS, pairs))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    assert await camera.capabilities((2, 3)) == {2: [1, 4, 9], 3: [8]}
    assert link.writes == [(QRY_REQ, bytes([QUERY_CAPS, 2, 3]))]

    def empty(uuid: str, payload: bytes) -> ResponseList:
        if uuid == QRY_REQ and payload[0] == QUERY_CAPS:
            return [(QRY_RSP, bytes([QUERY_CAPS, 0]))]
        return []

    camera = GoProCamera(FakeLink(empty), NullConsole())
    with pytest.raises(GoProError, match='no capabilities'):
        await camera.capabilities((2,))

    def timeout(uuid: str, payload: bytes) -> ResponseList:
        return []

    camera = GoProCamera(FakeLink(timeout), NullConsole())
    with pytest.raises(GoProError, match='no reply to the capabilities query'):
        await camera.capabilities((2,))


@pytest.mark.asyncio
@pytest.mark.parametrize('compress', [zlib.compress, gzip.compress])
async def test_settings_json_decompresses_zlib_and_gzip(compress: Callable[[bytes], bytes]) -> None:
    raw = b'{"settings": []}'

    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == CMD_REQ and payload == bytes([CMD_SETTINGS_JSON]):
            return [(CMD_RSP, bytes([CMD_SETTINGS_JSON, 0]) + compress(raw))]
        return []

    camera = GoProCamera(FakeLink(responder), NullConsole())
    assert await camera.settings_json() == raw


@pytest.mark.asyncio
async def test_command_helpers_use_expected_payloads_and_uuids() -> None:
    release_payload = bytes([Feature.COMMAND, CommandAction.RELEASE_NETWORK])

    def responder(uuid: str, payload: bytes) -> ResponseList:
        if uuid == SET_REQ and payload == KEEP_ALIVE:
            return [(SET_RSP, bytes([KEEP_ALIVE[0], 1]))]
        if uuid == CMD_REQ and payload == SLEEP:
            return [(CMD_RSP, bytes([SLEEP[0], 0]))]
        if uuid == CMD_REQ and payload == release_payload:
            body = ProtoBuilder().varint(1, RESULT_SUCCESS).build()
            return [(CMD_RSP, cmd_proto_rsp(CommandAction.RELEASE_RSP, body))]
        if uuid == CMD_REQ and payload in (SHUTTER_ON, SHUTTER_OFF):
            return [(CMD_RSP, bytes([payload[0], 0]))]
        return []

    link = FakeLink(responder)
    camera = GoProCamera(link, NullConsole())
    await camera.keep_alive()
    await camera.sleep()
    await camera.release_network()
    assert await camera.shutter(True) == 0
    assert await camera.shutter(False) == 0
    assert link.writes == [
        (SET_REQ, KEEP_ALIVE),
        (CMD_REQ, SLEEP),
        (CMD_REQ, release_payload),
        (CMD_REQ, SHUTTER_ON),
        (CMD_REQ, SHUTTER_OFF),
    ]
