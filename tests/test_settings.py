'Behavior tests for the HERO8 setting catalog and option resolution.'

from __future__ import annotations

import pytest

from gopro_live.errors import GoProError
from gopro_live.settings import (
    CATALOG,
    SETTINGS,
    SETTINGS_BY_ALIAS,
    SETTINGS_BY_ID,
)


def test_catalog_exposes_all_settings_and_lookup_maps() -> None:
    assert CATALOG.all == tuple(SETTINGS)
    assert len(CATALOG.all) > 0
    assert CATALOG.by_id == {setting.ident: setting for setting in SETTINGS}
    assert CATALOG.by_alias == {setting.alias: setting for setting in SETTINGS}
    assert SETTINGS_BY_ID == CATALOG.by_id
    assert SETTINGS_BY_ALIAS == CATALOG.by_alias

    ids = [setting.ident for setting in CATALOG.all]
    aliases = [setting.alias for setting in CATALOG.all]
    assert len(ids) == len(set(ids))
    assert len(aliases) == len(set(aliases))

    ev_lookup = CATALOG.get(118)
    assert ev_lookup is not None
    assert ev_lookup.alias == 'ev'
    assert CATALOG.get(9999) is None


def test_resolve_alias_case_insensitive_and_numeric() -> None:
    ident, setting = CATALOG.resolve('ev')
    assert ident == 118
    assert setting is not None
    assert setting.alias == 'ev'

    assert CATALOG.resolve('EV')[0] == 118

    ident, setting = CATALOG.resolve('118')
    assert ident == 118
    assert setting is not None
    assert setting.alias == 'ev'

    ident, setting = CATALOG.resolve('9999')
    assert ident == 9999
    assert setting is None


def test_resolve_unknown_alias_raises_with_allowed_aliases() -> None:
    with pytest.raises(GoProError, match='unknown setting') as excinfo:
        CATALOG.resolve('not-a-setting')
    message = str(excinfo.value)
    assert 'ev' in message
    assert 'stream-bitrate' in message


@pytest.mark.parametrize(
    ('key', 'text', 'expected'),
    [
        ('protune', 'on', (114, 1)),
        ('protune', 'OFF', (114, 0)),
        ('ev', '0.0', (118, 4)),
        ('ev', '+1.0', (118, 2)),
        ('ev', '-2.0', (118, 8)),
        ('ev', '1', (118, 2)),
        ('shutter', '1/60', (145, 8)),
        ('shutter', '1/100', (145, 12)),
        ('wb', '3200K', (115, 10)),
        ('wb', '3200', (115, 10)),
        ('wb', '3200 k', (115, 10)),
        ('anti-flicker', '50hz', (134, 1)),
        ('anti-flicker', '60 Hz', (134, 0)),
        ('iso-max', '1600', (13, 1)),
        ('fps', '30', (3, 8)),
        ('stream-bitrate', '1000', (67, 1_000_000)),
        ('stream-bitrate', '1000 kbps', (67, 1_000_000)),
        ('stream-bitrate', '1000k', (67, 1_000_000)),
        ('stream-window', '1080', (47, 12)),
        ('stream-window', '720', (47, 7)),
        ('resolution', '4k', (2, 1)),
        ('resolution', '1080', (2, 9)),
        ('hypersmooth', 'boost', (135, 3)),
    ],
)
def test_option_for_matches_alias_labels(key: str, text: str, expected: tuple[int, int]) -> None:
    assert CATALOG.option_for(key, text, False) == expected


def test_option_for_numeric_key_and_raw_values() -> None:
    assert CATALOG.option_for('118', '2', False) == (118, 2)
    assert CATALOG.option_for('118', '2', True) == (118, 2)
    assert CATALOG.option_for('ev', '2', True) == (118, 2)
    assert CATALOG.option_for('119', '7', True) == (119, 7)

    with pytest.raises(GoProError, match='raw integer'):
        CATALOG.option_for('ev', 'on', True)
    with pytest.raises(GoProError, match='raw integer'):
        CATALOG.option_for('118', '+1.0', False)


def test_option_for_rejects_unknown_labels() -> None:
    with pytest.raises(GoProError, match='no option') as excinfo:
        CATALOG.option_for('protune', 'maybe', False)
    message = str(excinfo.value)
    assert 'off, on' in message
    assert '--raw' in message

    with pytest.raises(GoProError, match='unknown setting'):
        CATALOG.option_for('nope', '1', False)


def test_name_describe_label_and_options() -> None:
    assert CATALOG.name(118) == 'ev (118)'
    assert CATALOG.name(999) == 'setting 999'

    assert CATALOG.describe(118, 2) == '+1.0 [2]'
    assert CATALOG.describe(118, 99) == '[99]'
    assert CATALOG.describe(999, 1) == '[1]'

    assert CATALOG.label(118, 2) == '+1.0'
    assert CATALOG.label(118, 99) is None
    assert CATALOG.label(999, 1) is None

    ev_setting = CATALOG.get(118)
    assert ev_setting is not None
    options = CATALOG.options(ev_setting)
    assert options == list(ev_setting.options.items())
    assert (2, '+1.0') in options


def test_stream_bitrate_labels_are_kept() -> None:
    assert CATALOG.label(67, 250_000) == '250 kbps'
    assert CATALOG.label(67, 1_000_000) == '1000 kbps'
    assert CATALOG.label(67, 4_000_000) == '4000 kbps'


def test_window_option_includes_1080_and_keeps_existing_values() -> None:
    setting = CATALOG.get(47)
    assert setting is not None
    assert setting.options[12] == '1080'
    for value in range(10):
        assert value in setting.options

    assert CATALOG.option_for('stream-window', '1080', False) == (47, 12)
    assert CATALOG.describe(47, 12) == '1080 [12]'


def test_settings_cover_required_categories() -> None:
    categories = {setting.category for setting in CATALOG.all}
    assert categories == {'Exposure & colour', 'Video', 'Livestream'}

    expected = {
        'Exposure & colour': {
            'protune',
            'low-light',
            'iso-max',
            'iso-min',
            'shutter',
            'ev',
            'wb',
            'color',
            'sharpness',
            'anti-flicker',
        },
        'Video': {'resolution', 'fps', 'lens', 'hypersmooth', 'bitrate', 'compression'},
        'Livestream': {
            'stream-res',
            'stream-fps',
            'stream-rec-res',
            'stream-rec-fps',
            'stream-window',
            'stream-gop',
            'stream-idr',
            'stream-bitrate',
        },
    }
    for category, aliases in expected.items():
        assert {setting.alias for setting in CATALOG.all if setting.category == category} == aliases
