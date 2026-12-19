'GoPro HERO8 BLE wire protocol: UUIDs, actions, protobuf-like codec and framing.'

from __future__ import annotations

import builtins
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from enum import IntEnum, IntFlag
from typing import TYPE_CHECKING, Self

from .errors import GoProError

if TYPE_CHECKING:
    from .models import LivestreamStatus

GOPRO_SERVICE = '0000fea6-0000-1000-8000-00805f9b34fb'
GOPRO_MFR_ID = 0x02F2


def _uuid(short: str) -> str:
    return f'b5f9{short}-aa8d-11e3-9046-0002a5d5c51b'


CMD_REQ = _uuid('0072')
CMD_RSP = _uuid('0073')
SET_REQ = _uuid('0074')
SET_RSP = _uuid('0075')
QRY_REQ = _uuid('0076')
QRY_RSP = _uuid('0077')
NET_REQ = _uuid('0091')
NET_RSP = _uuid('0092')
RESPONSE_CHARS = (CMD_RSP, SET_RSP, QRY_RSP, NET_RSP)

MAX_PACKET = 20
RTMP_PORT = 1935


class Feature(IntEnum):
    NETWORK = 0x02
    COMMAND = 0xF1
    QUERY = 0xF5


class NetAction(IntEnum):
    SCAN_START = 0x02
    SCAN_START_RSP = 0x82
    SCAN_NOTIF = 0x0B
    AP_ENTRIES = 0x03
    AP_ENTRIES_RSP = 0x83
    CONNECT = 0x04
    CONNECT_RSP = 0x84
    PROV_NOTIF = 0x0C


class CommandAction(IntEnum):
    RELEASE_NETWORK = 0x78
    RELEASE_RSP = 0xF8
    SET_LIVESTREAM = 0x79
    SET_LIVESTREAM_RSP = 0xF9
    INTERNAL = 0xFF


class QueryAction(IntEnum):
    GET_LIVESTREAM_STATUS = 0x74
    LIVESTREAM_STATUS_RSP = 0xF4
    LIVESTREAM_STATUS_NOTIF = 0xF5


class ProvisionState(IntEnum):
    UNKNOWN = 0
    NEVER_STARTED = 1
    STARTED = 2
    ABORTED = 3
    CANCELLED = 4
    SUCCESS_NEW_AP = 5
    SUCCESS_OLD_AP = 6
    FAILED_ASSOCIATE = 7
    AUTH_ERROR = 8
    EULA_BLOCKING = 9
    NO_INTERNET = 10
    UNSUPPORTED = 11


PROV_NAMES = {
    0: 'unknown',
    1: 'never started',
    2: 'started',
    3: 'aborted by system',
    4: 'cancelled by user',
    5: 'success (new AP)',
    6: 'success (old AP)',
    7: 'failed to associate',
    8: 'password auth error',
    9: 'EULA blocking',
    10: 'no internet',
    11: 'unsupported type',
}
PROV_SUCCESS = {5, 6}
PROV_IN_PROGRESS = {0, 1, 2}

SCANNING_SUCCESS = 5
SCANNING_FAILED = {3, 4}

SCAN_FLAG_CONFIGURED = 0x02
SCAN_FLAG_ASSOCIATED = 0x08


class ScanFlags(IntFlag):
    CONFIGURED = 0x02
    ASSOCIATED = 0x08


class LivestreamState(IntEnum):
    IDLE = 0
    CONFIG = 1
    READY = 2
    STREAMING = 3
    COMPLETE = 4
    FAILED = 5
    RECONNECTING = 6
    UNAVAILABLE = 7


LS_FAILED = {5, 7}
LS_NAMES = {
    0: 'idle',
    1: 'config',
    2: 'ready',
    3: 'streaming',
    4: 'complete',
    5: 'failed',
    6: 'reconnecting',
    7: 'unavailable',
}
LS_ERRORS = {
    0: 'none',
    1: 'network',
    2: 'create stream (bad URL / server)',
    3: 'out of memory',
    4: 'input stream',
    5: 'no internet',
    6: 'OS network (server closed?)',
    7: 'selected network timeout',
    8: 'SSL handshake',
    9: 'camera blocked',
    10: 'unknown',
    40: 'SD card full',
    41: 'SD card removed',
}

WINDOW_SIZES = {'480': 4, '720': 7, '1080': 12}
LENSES = {'wide': 0, 'superview': 3, 'linear': 4}


class StatusId(IntEnum):
    BATTERY = 70
    BATTERY_BARS = 2
    ENCODING = 10
    BUSY = 8
    WIFI_ENABLED = 17
    AP_MODE = 69
    WIFI_PROVISIONED = 68
    FLATMODE = 89
    PRESET_GROUP = 96
    PRESET_ID = 97


STATUS_NAMES = {
    70: 'battery %',
    2: 'battery bars',
    10: 'encoding',
    8: 'busy',
    17: 'wifi enabled',
    69: 'AP mode',
    68: 'wifi provisioned',
    89: 'flatmode',
    96: 'preset group',
    97: 'preset id',
}

PRESET_GROUP_VIDEO = 1000
PRESET_GROUP_LIVESTREAM = 1006
PRESET_GROUPS = {1000: 'video', 1001: 'photo', 1002: 'timelapse'}
GROUP_NAMES = {**PRESET_GROUPS, 1006: 'livestream'}
FLATMODES = {
    12: 'video',
    13: 'time lapse video',
    15: 'looping',
    17: 'photo',
    18: 'night photo',
    19: 'burst photo',
    20: 'time lapse photo',
    21: 'night lapse photo',
    23: 'livestream',
    24: 'time warp video',
    25: 'live burst',
    26: 'night lapse video',
    27: 'slo-mo',
}

# TLV commands are written WITHOUT a length byte: frame() adds the packet header.
SHUTTER_ON = bytes([0x01, 0x01, 0x01])
SHUTTER_OFF = bytes([0x01, 0x01, 0x00])
SLEEP = bytes([0x05])
LOAD_VIDEO_GROUP = bytes([0x3E, 0x02, 0x03, 0xE8])
KEEP_ALIVE = bytes([0x5B, 0x01, 0x42])
QUERY_STATUS = 0x13
QUERY_SETTINGS = 0x12
QUERY_CAPS = 0x32
CMD_SETTINGS_JSON = 0x3B
CMD_STATUS_NAMES = {0: 'success', 1: 'error', 2: 'invalid parameter'}
RESULT_SUCCESS = 1


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if not n:
            out.append(byte)
            return bytes(out)
        out.append(byte | 0x80)


def encode_varint(field: int, value: int) -> bytes:
    return varint(field << 3) + varint(value)


def encode_bytes(field: int, value: bytes) -> bytes:
    return varint((field << 3) | 2) + varint(len(value)) + value


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        if pos >= len(buf):
            raise GoProError(f'truncated varint in {buf.hex()}')
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


@dataclass(frozen=True)
class ProtoMessage:
    'Decoded protobuf message: {field: [values]} with varints and length-delimited fields.'

    fields: dict[int, list[int | bytes]]

    @classmethod
    def decode(cls, data: bytes) -> ProtoMessage:
        fields: dict[int, list[int | bytes]] = defaultdict(list)
        pos = 0
        while pos < len(data):
            key, pos = _read_varint(data, pos)
            field, wire = key >> 3, key & 7
            if wire == 0:
                value, pos = _read_varint(data, pos)
                fields[field].append(value)
                continue
            if wire != 2:
                raise GoProError(f'unsupported protobuf wire type {wire} in {data.hex()}')
            length, pos = _read_varint(data, pos)
            fields[field].append(bytes(data[pos:pos + length]))
            pos += length
        return cls(dict(fields))

    def int(self, field: builtins.int, default: builtins.int = -1) -> builtins.int:
        for value in self.fields.get(field, []):
            if isinstance(value, int):
                return value
        return default

    def ints(self, field: builtins.int) -> Iterator[builtins.int]:
        'Repeated enum fields may arrive packed (bytes) or unpacked (ints).'
        for value in self.fields.get(field, []):
            if isinstance(value, int):
                yield value
                continue
            pos = 0
            while pos < len(value):
                item, pos = _read_varint(value, pos)
                yield item

    def text(self, field: builtins.int) -> str:
        for value in self.fields.get(field, []):
            if isinstance(value, bytes):
                return value.decode(errors='replace')
        return ''


class ProtoBuilder:
    'Fluent builder for GoPro protobuf-like payloads.'

    def __init__(self) -> None:
        self._buf = bytearray()

    def varint(self, field: int, value: int) -> Self:
        self._buf += encode_varint(field, value)
        return self

    def bytes(self, field: builtins.int, value: builtins.bytes) -> Self:
        self._buf += encode_bytes(field, value)
        return self

    def build(self) -> builtins.bytes:
        return bytes(self._buf)


def frame(payload: bytes) -> Iterator[bytes]:
    'Split a message into GoPro BLE packets (length header + continuation packets).'
    n = len(payload)
    if n < 32:
        header = bytes([n])
    elif n < 8192:
        header = bytes([0x20 | (n >> 8), n & 0xFF])
    else:
        header = bytes([0x40, n >> 8, n & 0xFF])
    first = MAX_PACKET - len(header)
    yield header + payload[:first]
    for i in range(first, n, MAX_PACKET - 1):
        yield bytes([0x80]) + payload[i:i + MAX_PACKET - 1]


class Reassembler:
    'Rebuild full messages from GoPro BLE notification packets.'

    def __init__(self) -> None:
        self.buf = bytearray()
        self.want = 0

    def feed(self, packet: bytes) -> bytes | None:
        head = packet[0]
        if head & 0x80:
            self.buf += packet[1:]
            return self._complete()
        kind = (head >> 5) & 0x03
        if kind == 0:
            self.want, body = head & 0x1F, packet[1:]
        elif kind == 1:
            self.want, body = ((head & 0x1F) << 8) | packet[1], packet[2:]
        else:
            self.want, body = (packet[1] << 8) | packet[2], packet[3:]
        self.buf = bytearray(body)
        return self._complete()

    def _complete(self) -> bytes | None:
        if len(self.buf) < self.want:
            return None
        msg = bytes(self.buf[:self.want])
        self.buf = bytearray()
        return msg


def parse_tlv(buf: bytes) -> Iterator[tuple[int, int]]:
    pos = 0
    while pos + 2 <= len(buf):
        ident, length = buf[pos], buf[pos + 1]
        if length:  # length 0 means the camera does not support this status
            yield ident, int.from_bytes(buf[pos + 2:pos + 2 + length], 'big')
        pos += 2 + length


def describe_livestream(value: ProtoMessage | LivestreamStatus | dict[int, list[int | bytes]]) -> str:
    'Describe a livestream status from a decoded message, field map or status model.'
    if isinstance(value, dict):
        state = -1
        for item in value.get(1, []):
            if isinstance(item, int):
                state = item
                break
        error = 0
        for item in value.get(2, []):
            if isinstance(item, int):
                error = item
                break
    elif isinstance(value, ProtoMessage):
        state, error = value.int(1), value.int(2, 0)
    else:
        return value.describe()
    text = LS_NAMES.get(state, str(state))
    return text if error == 0 else f'{text}, error: {LS_ERRORS.get(error, error)}'
