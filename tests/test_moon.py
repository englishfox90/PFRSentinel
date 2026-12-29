"""
Tests for services/moon.py — moon phase, illumination, rise/set, moon_is_up.
"""
from datetime import datetime, timezone

import pytest

import services.moon as moon


class _FakeConfig:
    """Minimal stand-in for services.config.Config with a fixed 'weather' block."""

    def __init__(self, weather=None):
        self._weather = weather or {}

    def get(self, key, default=None):
        if key == 'weather':
            return self._weather
        return default


def _patch_utc_now(monkeypatch, *when):
    monkeypatch.setattr(moon, '_utc_now', lambda: datetime(*when, tzinfo=timezone.utc))


def _without_altitude(monkeypatch):
    """Force the rise/set fallback: the Moon's position could not be computed."""
    monkeypatch.setattr(moon, '_altitude_azimuth',
                        lambda lat, lon, now: {'altitude_deg': None, 'azimuth_deg': None})


def _patch_moon_rise_set(monkeypatch, rise, set_):
    monkeypatch.setattr(moon, 'moonrise', lambda observer, date_: rise)
    monkeypatch.setattr(moon, 'moonset', lambda observer, date_: set_)


# ---------------------------------------------------------------------------
# parse_coordinate
# ---------------------------------------------------------------------------

def test_parse_coordinate_decimal():
    assert moon.parse_coordinate('31.55') == 31.55
    assert moon.parse_coordinate('-100.46') == -100.46


def test_parse_coordinate_dms_with_hemisphere():
    lat = moon.parse_coordinate('31 32 51 N')
    assert round(lat, 3) == round(31 + 32 / 60 + 51 / 3600, 3)

    lon = moon.parse_coordinate('100 27 25 W')
    assert lon < 0
    assert round(lon, 3) == round(-(100 + 27 / 60 + 25 / 3600), 3)


def test_parse_coordinate_invalid_returns_none():
    assert moon.parse_coordinate('') is None
    assert moon.parse_coordinate('not-a-coordinate') is None


# ---------------------------------------------------------------------------
# get_configured_location
# ---------------------------------------------------------------------------

def test_get_configured_location_returns_coords(monkeypatch):
    monkeypatch.setattr(moon, 'Config', lambda: _FakeConfig(
        {'latitude': '51.5', 'longitude': '-0.1', 'location': 'London'}))
    lat, lon, name = moon.get_configured_location()
    assert lat == 51.5
    assert lon == -0.1
    assert name == 'London'


def test_get_configured_location_missing_coords_returns_none(monkeypatch):
    monkeypatch.setattr(moon, 'Config', lambda: _FakeConfig({}))
    lat, lon, name = moon.get_configured_location()
    assert (lat, lon, name) == (None, None, None)


# ---------------------------------------------------------------------------
# compute_moon_context — phase classification
# ---------------------------------------------------------------------------

def test_compute_moon_context_no_location_omits_rise_set(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (None, None, None))
    result = moon.compute_moon_context()
    assert result['available'] is True
    assert 'moonrise' not in result
    assert 'moon_is_up' not in result


def test_compute_moon_context_full_moon_classification(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (None, None, None))
    monkeypatch.setattr(moon, 'moon_phase', lambda today: 14.0)
    result = moon.compute_moon_context()
    assert result['phase_name'] == 'full_moon'
    assert result['illumination_pct'] == 100.0
    assert result['is_bright_moon'] is True


def test_compute_moon_context_new_moon_classification(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (None, None, None))
    monkeypatch.setattr(moon, 'moon_phase', lambda today: 0.0)
    result = moon.compute_moon_context()
    assert result['phase_name'] == 'new_moon'
    assert result['illumination_pct'] == 0.0
    assert result['is_bright_moon'] is False


# ---------------------------------------------------------------------------
# compute_moon_context — moon_is_up
# ---------------------------------------------------------------------------

_WINDOW = dict(rise=datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc),
               set_=datetime(2026, 1, 15, 14, 0, tzinfo=timezone.utc))


def test_moon_is_up_true_within_window(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (51.5, -0.1, 'London'))
    _patch_moon_rise_set(monkeypatch, **_WINDOW)
    _without_altitude(monkeypatch)
    _patch_utc_now(monkeypatch, 2026, 1, 15, 12, 0)
    assert moon.compute_moon_context()['moon_is_up'] is True


def test_moon_is_up_false_outside_window(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (51.5, -0.1, 'London'))
    _patch_moon_rise_set(monkeypatch, **_WINDOW)
    _without_altitude(monkeypatch)
    _patch_utc_now(monkeypatch, 2026, 1, 15, 18, 0)
    assert moon.compute_moon_context()['moon_is_up'] is False


def test_moon_is_up_crosses_midnight(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (51.5, -0.1, 'London'))
    # Sets in the morning, rises again late: after the rise it is up.
    _patch_moon_rise_set(
        monkeypatch,
        rise=datetime(2026, 1, 15, 22, 0, tzinfo=timezone.utc),
        set_=datetime(2026, 1, 15, 6, 0, tzinfo=timezone.utc),
    )
    _without_altitude(monkeypatch)
    _patch_utc_now(monkeypatch, 2026, 1, 15, 23, 0)
    assert moon.compute_moon_context()['moon_is_up'] is True


def test_moon_is_up_follows_the_altitude_when_it_is_known(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (51.5, -0.1, 'London'))
    _patch_moon_rise_set(monkeypatch, **_WINDOW)
    _patch_utc_now(monkeypatch, 2026, 1, 15, 18, 0)        # outside the patched window
    monkeypatch.setattr(moon, '_altitude_azimuth',
                        lambda lat, lon, now: {'altitude_deg': 12.3, 'azimuth_deg': 100.0})
    assert moon.compute_moon_context()['moon_is_up'] is True
    monkeypatch.setattr(moon, '_altitude_azimuth',
                        lambda lat, lon, now: {'altitude_deg': -4.0, 'azimuth_deg': 100.0})
    assert moon.compute_moon_context()['moon_is_up'] is False


# A UTC-7 site on the evening of 2026-11-29: the Moon rose at 05:41 UTC on
# the 30th (22:41 local). Rise and set were looked up for the local date and
# compared in UTC, so it read "down" until local midnight, then "up".
_WEST_SITE = (32.9, -105.5, 'west of Greenwich')


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("utc, expected", [
    ((2026, 11, 30, 5, 0), False),     # 22:00 local, before moonrise
    ((2026, 11, 30, 6, 30), True),     # 23:30 local: up, and it must say so
    ((2026, 11, 30, 7, 5), True),      # 00:05 local
    ((2026, 11, 30, 10, 0), True),     # 03:00 local
    ((2026, 11, 30, 20, 0), False),    # 13:00 local, after moonset
])
def test_moon_is_up_does_not_wait_for_local_midnight(monkeypatch, utc, expected, fallback):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: _WEST_SITE)
    _patch_utc_now(monkeypatch, *utc)
    if fallback:
        _without_altitude(monkeypatch)
    assert moon.compute_moon_context()['moon_is_up'] is expected


def test_illumination_does_not_step_at_midnight(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (None, None, None))
    _patch_utc_now(monkeypatch, 2026, 11, 29, 23, 59)
    before = moon.compute_moon_context()['illumination_pct']
    _patch_utc_now(monkeypatch, 2026, 11, 30, 0, 1)
    after = moon.compute_moon_context()['illumination_pct']
    assert abs(after - before) < 0.5


def test_phase_is_continuous_across_new_moon(monkeypatch):
    monkeypatch.setattr(moon, 'get_configured_location', lambda: (None, None, None))
    phases = iter([27.5, 0.6])                              # today, tomorrow
    monkeypatch.setattr(moon, 'moon_phase', lambda day: next(phases))
    _patch_utc_now(monkeypatch, 2026, 1, 15, 12, 0)
    assert moon.compute_moon_context()['phase_value'] == pytest.approx(0.05, abs=0.01)


def test_parse_coordinate_is_the_shared_parser():
    """moon.parse_coordinate is a shim over services.coordinates; the two used
    to be separate implementations that could drift."""
    import services.coordinates as coordinates
    assert moon._parse_coordinate is coordinates.parse_coordinate
    # The shim keeps the old lenient range so a longitude still parses.
    assert moon.parse_coordinate('100 27 25 W') == coordinates.parse_coordinate('100 27 25 W', True)


def test_get_configured_location_reads_dms_with_the_right_ranges(monkeypatch):
    monkeypatch.setattr(moon, 'Config',
                        lambda: _FakeConfig({'latitude': '31 19 49 N', 'longitude': '100 27 25 W'}))
    lat, lon, _ = moon.get_configured_location()
    assert round(lat, 4) == 31.3303
    assert round(lon, 4) == -100.4569


def test_get_configured_location_rejects_a_latitude_beyond_90(monkeypatch):
    monkeypatch.setattr(moon, 'Config',
                        lambda: _FakeConfig({'latitude': '100 0 0', 'longitude': '-100.46'}))
    assert moon.get_configured_location() == (None, None, None)
