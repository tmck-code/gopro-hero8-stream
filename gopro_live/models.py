'Data models returned by the camera and stream layers.'

from __future__ import annotations

from dataclasses import dataclass, field

from .protocol import (
    FLATMODES,
    GROUP_NAMES,
    LS_ERRORS,
    LS_FAILED,
    LS_NAMES,
    SCAN_FLAG_ASSOCIATED,
    SCAN_FLAG_CONFIGURED,
    LivestreamState,
)


@dataclass(frozen=True)
class WifiNetwork:
    'A Wi-Fi network visible to the camera.'

    ssid: str
    bars: int
    mhz: int
    flags: int

    @property
    def associated(self) -> bool:
        return bool(self.flags & SCAN_FLAG_ASSOCIATED)

    @property
    def configured(self) -> bool:
        return bool(self.flags & SCAN_FLAG_CONFIGURED)


@dataclass(frozen=True)
class LivestreamStatus:
    'Camera livestream state and error code.'

    state: int
    error: int = 0

    @property
    def state_enum(self) -> LivestreamState | None:
        try:
            return LivestreamState(self.state)
        except ValueError:
            return None

    @property
    def is_failed(self) -> bool:
        return self.state in LS_FAILED

    @property
    def is_streaming(self) -> bool:
        return self.state == LivestreamState.STREAMING

    @property
    def state_name(self) -> str:
        return LS_NAMES.get(self.state, str(self.state))

    @property
    def error_name(self) -> str:
        return LS_ERRORS.get(self.error, str(self.error))

    def describe(self) -> str:
        if self.error == 0:
            return self.state_name
        return f'{self.state_name}, error: {self.error_name}'

    def to_dict(self) -> dict[str, object]:
        return {
            'state': self.state,
            'state_name': self.state_name,
            'error': self.error,
            'error_name': self.error_name,
            'description': self.describe(),
            'streaming': self.is_streaming,
            'failed': self.is_failed,
        }


@dataclass(frozen=True)
class LivestreamConfig:
    'Parameters sent to the camera to configure an RTMP livestream.'

    url: str
    window: int
    lens: int | None
    encode: bool
    min_bitrate: int
    max_bitrate: int
    start_bitrate: int


@dataclass(frozen=True)
class CameraStatus:
    'A snapshot of camera status fields plus livestream state.'

    battery: int = -1
    battery_bars: int = -1
    encoding: int = -1
    busy: int = -1
    wifi_enabled: int = -1
    ap_mode: int = -1
    wifi_provisioned: int = -1
    flatmode: int = -1
    preset_id: int = -1
    preset_group: int = -1
    livestream: LivestreamStatus = field(default_factory=lambda: LivestreamStatus(0))

    @property
    def flatmode_name(self) -> str | None:
        return FLATMODES.get(self.flatmode)

    @property
    def preset_group_name(self) -> str | None:
        return GROUP_NAMES.get(self.preset_group)

    def to_dict(self) -> dict[str, object]:
        return {
            'battery': self.battery,
            'battery_bars': self.battery_bars,
            'encoding': self.encoding,
            'busy': self.busy,
            'wifi_enabled': self.wifi_enabled,
            'ap_mode': self.ap_mode,
            'wifi_provisioned': self.wifi_provisioned,
            'flatmode': self.flatmode,
            'flatmode_name': self.flatmode_name,
            'preset_group': self.preset_group,
            'preset_group_name': self.preset_group_name,
            'preset_id': self.preset_id,
            'livestream': self.livestream.to_dict(),
        }
