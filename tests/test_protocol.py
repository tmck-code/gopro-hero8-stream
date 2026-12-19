'Behavior tests for the GoPro HERO8 BLE wire protocol and codec.'

from __future__ import annotations

import pytest

from gopro_live.errors import GoProError
from gopro_live.models import LivestreamStatus
from gopro_live.protocol import (
    CMD_REQ,
    CMD_RSP,
    CMD_SETTINGS_JSON,
    CMD_STATUS_NAMES,
    FLATMODES,
    GOPRO_MFR_ID,
    GOPRO_SERVICE,
    GROUP_NAMES,
    KEEP_ALIVE,
    LENSES,
    LOAD_VIDEO_GROUP,
    LS_ERRORS,
    LS_FAILED,
    LS_NAMES,
    MAX_PACKET,
    NET_REQ,
    NET_RSP,
    PRESET_GROUP_LIVESTREAM,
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
    RESPONSE_CHARS,
    RESULT_SUCCESS,
    RTMP_PORT,
    SCAN_FLAG_ASSOCIATED,
    SCAN_FLAG_CONFIGURED,
    SET_REQ,
    SET_RSP,
    SHUTTER_OFF,
    SHUTTER_ON,
    SLEEP,
    STATUS_NAMES,
    WINDOW_SIZES,
    CommandAction,
    Feature,
    LivestreamState,
    NetAction,
    ProtoBuilder,
    ProtoMessage,
    ProvisionState,
    QueryAction,
    Reassembler,
    ScanFlags,
    StatusId,
    describe_livestream,
    encode_bytes,
    frame,
    parse_tlv,
    varint,
)


def test_varint_encoding_boundaries() -> None:
    assert varint(0) == b'\x00'
    assert varint(127) == b'\x7f'
    assert varint(128) == b'\x80\x01'
    assert varint(300) == b'\xac\x02'


def test_proto_builder_decode_roundtrip() -> None:
    data = (
        ProtoBuilder()
        .varint(1, 3)
        .varint(1, 300)
        .bytes(2, b'rtmp://host/live')
        .varint(3, 0)
        .build()
    )
    msg = ProtoMessage.decode(data)
    assert msg.int(1) == 3
    assert list(msg.ints(1)) == [3, 300]
    assert msg.text(2) == 'rtmp://host/live'
    assert msg.int(3, -1) == 0
    assert msg.int(99) == -1
    assert msg.int(99, 42) == 42
    assert msg.text(99) == ''
    assert msg.fields[1] == [3, 300]
    assert msg.fields[2] == [b'rtmp://host/live']


def test_ints_supports_unpacked_packed_and_mixed_fields() -> None:
    unpacked = ProtoBuilder().varint(1, 2).varint(1, 4).varint(1, 9).build()
    assert list(ProtoMessage.decode(unpacked).ints(1)) == [2, 4, 9]

    packed_payload = varint(2) + varint(4) + varint(9)
    packed = encode_bytes(1, packed_payload)
    packed_msg = ProtoMessage.decode(packed)
    assert packed_msg.fields[1] == [packed_payload]
    assert list(packed_msg.ints(1)) == [2, 4, 9]

    mixed = ProtoBuilder().varint(1, 1).bytes(1, varint(5) + varint(6)).build()
    assert list(ProtoMessage.decode(mixed).ints(1)) == [1, 5, 6]


@pytest.mark.parametrize('wire', [1, 3, 4, 5])
def test_decode_rejects_unsupported_wire_types(wire: int) -> None:
    with pytest.raises(GoProError, match='unsupported protobuf wire type'):
        ProtoMessage.decode(bytes([(1 << 3) | wire, 0]))


def test_decode_rejects_truncated_varint() -> None:
    with pytest.raises(GoProError, match='truncated varint'):
        ProtoMessage.decode(b'\x08\x80')


@pytest.mark.parametrize('size', [3, 18, 19, 20, 21, 31, 32, 100, 300, 9000])
def test_frame_and_reassembler_roundtrip(size: int) -> None:
    payload = bytes((i * 7) % 256 for i in range(size))
    packets = list(frame(payload))

    assert all(len(packet) <= MAX_PACKET for packet in packets)
    assert packets[0][0] & 0x80 == 0
    if len(packets) > 1:
        assert all(packet[0] == 0x80 for packet in packets[1:])
        assert all(len(packet) == MAX_PACKET for packet in packets[1:-1])

    reassembler = Reassembler()
    result: bytes | None = None
    for packet in packets[:-1]:
        assert reassembler.feed(packet) is None
    result = reassembler.feed(packets[-1])
    assert result == payload


def test_frame_continuation_packets_start_with_0x80() -> None:
    payload = bytes(range(50))
    packets = list(frame(payload))
    assert len(packets) > 1
    assert packets[0][0] & 0x80 == 0
    assert all(packet[0] & 0x80 for packet in packets[1:])
    assert b''.join([packets[0][2:]]) + b''.join(packet[1:] for packet in packets[1:]) == payload


def test_parse_tlv_big_endian_and_skips_zero_length() -> None:
    buf = bytes([70, 1, 87, 10, 0, 2, 1, 3, 96, 2, 0x03, 0xE8])
    assert list(parse_tlv(buf)) == [(70, 87), (2, 3), (96, 1000)]
    assert list(parse_tlv(b'')) == []
    assert list(parse_tlv(bytes([1]))) == []


def test_enum_members_and_mappings() -> None:
    assert Feature.NETWORK == 0x02
    assert Feature.COMMAND == 0xF1
    assert Feature.QUERY == 0xF5

    assert NetAction.SCAN_START == 0x02
    assert NetAction.SCAN_START_RSP == 0x82
    assert NetAction.SCAN_NOTIF == 0x0B
    assert NetAction.AP_ENTRIES == 0x03
    assert NetAction.AP_ENTRIES_RSP == 0x83
    assert NetAction.CONNECT == 0x04
    assert NetAction.CONNECT_RSP == 0x84
    assert NetAction.PROV_NOTIF == 0x0C

    assert CommandAction.RELEASE_NETWORK == 0x78
    assert CommandAction.RELEASE_RSP == 0xF8
    assert CommandAction.SET_LIVESTREAM == 0x79
    assert CommandAction.SET_LIVESTREAM_RSP == 0xF9
    assert CommandAction.INTERNAL == 0xFF

    assert QueryAction.GET_LIVESTREAM_STATUS == 0x74
    assert QueryAction.LIVESTREAM_STATUS_RSP == 0xF4
    assert QueryAction.LIVESTREAM_STATUS_NOTIF == 0xF5


def test_provision_states_and_sets() -> None:
    assert [state.value for state in ProvisionState] == list(range(12))
    assert ProvisionState.UNKNOWN == 0
    assert ProvisionState.UNSUPPORTED == 11
    assert set(PROV_NAMES) == set(range(12))
    assert PROV_NAMES[5] == 'success (new AP)'
    assert PROV_SUCCESS == {5, 6}
    assert PROV_IN_PROGRESS == {0, 1, 2}
    assert 5 in PROV_SUCCESS
    assert 1 in PROV_IN_PROGRESS


def test_livestream_states_errors_and_scan_flags() -> None:
    assert [state.value for state in LivestreamState] == list(range(8))
    assert LivestreamState.RECONNECTING == 6
    assert LivestreamState.UNAVAILABLE == 7
    assert LS_FAILED == {5, 7}
    assert LS_NAMES[0] == 'idle'
    assert LS_NAMES[3] == 'streaming'
    assert LS_ERRORS[0] == 'none'
    assert LS_ERRORS[40] == 'SD card full'
    assert LS_ERRORS[41] == 'SD card removed'
    assert set(range(11)) | {40, 41} <= set(LS_ERRORS)

    assert ScanFlags.CONFIGURED == SCAN_FLAG_CONFIGURED == 0x02
    assert ScanFlags.ASSOCIATED == SCAN_FLAG_ASSOCIATED == 0x08
    assert (ScanFlags.CONFIGURED | ScanFlags.ASSOCIATED) == 0x0A


def test_status_ids_and_preset_mappings() -> None:
    assert StatusId.BATTERY == 70
    assert StatusId.BATTERY_BARS == 2
    assert StatusId.ENCODING == 10
    assert StatusId.BUSY == 8
    assert StatusId.WIFI_ENABLED == 17
    assert StatusId.AP_MODE == 69
    assert StatusId.WIFI_PROVISIONED == 68
    assert StatusId.FLATMODE == 89
    assert StatusId.PRESET_GROUP == 96
    assert StatusId.PRESET_ID == 97
    assert set(STATUS_NAMES) == {int(status) for status in StatusId}
    assert STATUS_NAMES[70] == 'battery %'

    assert PRESET_GROUP_VIDEO == 1000
    assert PRESET_GROUP_LIVESTREAM == 1006
    assert PRESET_GROUPS[1000] == 'video'
    assert GROUP_NAMES[1006] == 'livestream'
    assert FLATMODES[12] == 'video'
    assert FLATMODES[23] == 'livestream'


def test_constants_and_tlv_payloads() -> None:
    assert GOPRO_SERVICE == '0000fea6-0000-1000-8000-00805f9b34fb'
    assert GOPRO_MFR_ID == 0x02F2
    assert RTMP_PORT == 1935
    assert MAX_PACKET == 20
    assert RESPONSE_CHARS == (CMD_RSP, SET_RSP, QRY_RSP, NET_RSP)
    assert len({CMD_REQ, CMD_RSP, SET_REQ, SET_RSP, QRY_REQ, QRY_RSP, NET_REQ, NET_RSP}) == 8
    assert WINDOW_SIZES == {'480': 4, '720': 7, '1080': 12}
    assert LENSES == {'wide': 0, 'superview': 3, 'linear': 4}

    assert SHUTTER_ON == bytes([0x01, 0x01, 0x01])
    assert SHUTTER_OFF == bytes([0x01, 0x01, 0x00])
    assert SLEEP == bytes([0x05])
    assert LOAD_VIDEO_GROUP == bytes([0x3E, 0x02, 0x03, 0xE8])
    assert KEEP_ALIVE == bytes([0x5B, 0x01, 0x42])
    assert (QUERY_STATUS, QUERY_SETTINGS, QUERY_CAPS, CMD_SETTINGS_JSON) == (0x13, 0x12, 0x32, 0x3B)
    assert CMD_STATUS_NAMES == {0: 'success', 1: 'error', 2: 'invalid parameter'}
    assert RESULT_SUCCESS == 1


def test_describe_livestream_accepts_message_dict_and_model() -> None:
    message = ProtoMessage.decode(ProtoBuilder().varint(1, 3).varint(2, 2).build())
    assert describe_livestream(message) == 'streaming, error: create stream (bad URL / server)'
    assert describe_livestream({1: [0], 2: [0]}) == 'idle'
    assert describe_livestream({1: [5], 2: [40]}) == 'failed, error: SD card full'
    assert describe_livestream({1: [99], 2: [0]}) == '99'
    assert describe_livestream({1: [5], 2: [99]}) == 'failed, error: 99'
    assert describe_livestream(LivestreamStatus(2, 0)) == 'ready'
    assert describe_livestream(LivestreamStatus(5, 8)) == 'failed, error: SSL handshake'
