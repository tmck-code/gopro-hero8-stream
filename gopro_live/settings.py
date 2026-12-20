'HERO8 setting catalog, option tables and option-label resolution.'

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .errors import GoProError

ON_OFF = {0: 'off', 1: 'on'}
ISO = {8: '100', 7: '200', 2: '400', 4: '800', 1: '1600', 3: '3200', 0: '6400'}
EV = {8: '-2.0', 7: '-1.5', 6: '-1.0', 5: '-0.5', 4: '0.0', 3: '+0.5', 2: '+1.0', 1: '+1.5', 0: '+2.0'}
WHITE_BAL = {
    0: 'auto', 8: '2300K', 9: '2800K', 10: '3200K', 5: '4000K', 11: '4500K', 12: '5000K',
    2: '5500K', 7: '6000K', 3: '6500K', 4: 'native',
}
SHUTTER = {
    0: 'auto', 3: '1/24', 4: '1/25', 5: '1/30', 6: '1/48', 7: '1/50', 8: '1/60', 11: '1/96',
    12: '1/100', 13: '1/120', 16: '1/192', 17: '1/200', 18: '1/240', 25: '1/384', 21: '1/400',
    22: '1/480', 28: '1/800', 23: '1/960', 29: '1/1600', 24: '1/1920', 30: '1/3200', 31: '1/3840',
}
RESOLUTION = {9: '1080', 7: '1440', 4: '2.7K', 6: '2.7K 4:3', 1: '4K', 18: '4K 4:3'}
FPS = {10: '24', 9: '25', 8: '30', 6: '50', 5: '60', 2: '100', 1: '120', 13: '200', 0: '240'}
LENS = {0: 'wide', 3: 'superview', 4: 'linear', 6: 'narrow'}
ANTI_FLICKER = {0: '60Hz', 1: '50Hz'}
HYPERSMOOTH = {0: 'off', 1: 'on', 2: 'high', 3: 'boost'}
STREAM_RES = {17: '480', 12: '720', 9: '1080'}
WINDOW = {
    0: 'default', 1: '240', 2: '240 3:4 subsample', 3: '240 1:2 subsample', 4: '480',
    5: '480 3:4 subsample', 6: '480 1:2 subsample', 7: '720', 8: '720 3:4 subsample', 9: '720 1:2 subsample',
    12: '1080',
}
STREAM_BPS = {n: f'{n // 1000} kbps' for n in (
    250_000, 400_000, 600_000, 700_000, 800_000, 1_000_000, 1_200_000, 1_600_000, 2_000_000,
    2_400_000, 2_500_000, 4_000_000,
)}

EXPOSURE_COLOUR = 'Exposure & colour'
VIDEO = 'Video'
LIVESTREAM = 'Livestream'


@dataclass(frozen=True)
class Setting:
    'A setting id, its CLI alias, option table and UI category.'

    ident: int
    alias: str
    name: str
    options: dict[int, str]
    category: str


SETTINGS = (
    Setting(114, 'protune', 'Protune', ON_OFF, EXPOSURE_COLOUR),
    Setting(8, 'low-light', 'Auto Low Light', ON_OFF, EXPOSURE_COLOUR),
    Setting(13, 'iso-max', 'ISO max (video)', ISO, EXPOSURE_COLOUR),
    Setting(102, 'iso-min', 'ISO min (video)', ISO, EXPOSURE_COLOUR),
    Setting(145, 'shutter', 'Shutter (video)', SHUTTER, EXPOSURE_COLOUR),
    Setting(118, 'ev', 'EV compensation', EV, EXPOSURE_COLOUR),
    Setting(115, 'wb', 'White balance', WHITE_BAL, EXPOSURE_COLOUR),
    Setting(116, 'color', 'Color', {0: 'gopro', 1: 'flat'}, EXPOSURE_COLOUR),
    Setting(117, 'sharpness', 'Sharpness', {0: 'high', 1: 'medium', 2: 'low'}, EXPOSURE_COLOUR),
    Setting(134, 'anti-flicker', 'Anti-flicker', ANTI_FLICKER, EXPOSURE_COLOUR),
    Setting(2, 'resolution', 'Video resolution', RESOLUTION, VIDEO),
    Setting(3, 'fps', 'Video frames per second', FPS, VIDEO),
    Setting(121, 'lens', 'Video lens (FOV)', LENS, VIDEO),
    Setting(135, 'hypersmooth', 'HyperSmooth', HYPERSMOOTH, VIDEO),
    Setting(124, 'bitrate', 'Video bit rate', {0: 'standard', 1: 'high'}, VIDEO),
    Setting(106, 'compression', 'Video compression', {0: 'H.264 + HEVC', 1: 'HEVC'}, VIDEO),
    Setting(41, 'stream-res', 'Livestream resolution', STREAM_RES, LIVESTREAM),
    Setting(42, 'stream-fps', 'Livestream fps', {8: '30'}, LIVESTREAM),
    Setting(44, 'stream-rec-res', 'Livestream record res', {9: '1080'}, LIVESTREAM),
    Setting(45, 'stream-rec-fps', 'Livestream record fps', {8: '30'}, LIVESTREAM),
    Setting(47, 'stream-window', 'Livestream window size', WINDOW, LIVESTREAM),
    Setting(
        65, 'stream-gop', 'Livestream GOP size',
        {0: 'default', 3: '3', 4: '4', 8: '8', 15: '15', 30: '30'}, LIVESTREAM,
    ),
    Setting(66, 'stream-idr', 'Livestream IDR interval', {0: 'default', 1: '1', 2: '2', 4: '4'}, LIVESTREAM),
    Setting(67, 'stream-bitrate', 'Livestream bit rate', STREAM_BPS, LIVESTREAM),
)

SETTINGS_BY_ID = {s.ident: s for s in SETTINGS}
SETTINGS_BY_ALIAS = {s.alias: s for s in SETTINGS}


def _norm(label: str) -> str:
    text = re.sub(r'[\s+]', '', label.lower())
    return re.sub(r'(?:kbps|k|hz)$', '', text)


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


class SettingCatalog:
    'Lookup and label matching for the known HERO8 settings.'

    def __init__(self, settings: Iterable[Setting] = SETTINGS) -> None:
        self._all = tuple(settings)
        self._by_id = {s.ident: s for s in self._all}
        self._by_alias = {s.alias: s for s in self._all}

    @property
    def all(self) -> tuple[Setting, ...]:
        return self._all

    @property
    def by_id(self) -> dict[int, Setting]:
        return dict(self._by_id)

    @property
    def by_alias(self) -> dict[str, Setting]:
        return dict(self._by_alias)

    def get(self, ident: int) -> Setting | None:
        return self._by_id.get(ident)

    def resolve(self, key: str) -> tuple[int, Setting | None]:
        'A numeric setting id or one of the known aliases.'
        if key.isdigit():
            ident = int(key)
            return ident, self._by_id.get(ident)
        setting = self._by_alias.get(key.lower())
        if setting is None:
            raise GoProError(
                f'unknown setting {key!r}; use a numeric id or one of: {", ".join(self._by_alias)}',
            )
        return setting.ident, setting

    def option_for(self, key: str, text: str, raw: bool) -> tuple[int, int]:
        '''
        Resolve (setting id, option value). Aliases take option labels ('on', '3200', '+1.0',
        '1/60', '50hz'), matched case/space-insensitively and numerically; numeric setting ids
        and raw mode take the camera's raw option value, since e.g. EV option 2 means +1.0.
        '''
        ident, setting = self.resolve(key)
        if raw or key.isdigit() or setting is None:
            if not text.isdigit():
                raise GoProError(f'{self.name(ident)} takes a raw integer option value here, got {text!r}')
            return ident, int(text)
        want, number = _norm(text), _number(text)
        for value, label in setting.options.items():
            if _norm(label) == want or (number is not None and _number(label) == number):
                return ident, value
        labels = ', '.join(setting.options.values())
        raise GoProError(
            f'{setting.alias}: no option {text!r}; choose from: {labels} (or pass --raw with an option value)',
        )

    def name(self, ident: int) -> str:
        setting = self._by_id.get(ident)
        return f'{setting.alias} ({ident})' if setting else f'setting {ident}'

    def describe(self, ident: int, value: int) -> str:
        label = self.label(ident, value)
        return f'{label} [{value}]' if label else f'[{value}]'

    def label(self, ident: int, value: int) -> str | None:
        setting = self._by_id.get(ident)
        return setting.options.get(value) if setting else None

    def options(self, setting: Setting) -> list[tuple[int, str]]:
        return list(setting.options.items())


CATALOG = SettingCatalog(SETTINGS)
