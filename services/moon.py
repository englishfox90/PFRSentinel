"""Moon phase / visibility via astral.

The single source of truth for moon context, used both when building calibration
JSON (training data) and at inference time (ml_service), so the sky model is fed
the same moon features it was trained on. Lives in services/ so services can use
it without importing up into ui/controllers.
"""
from datetime import datetime, timedelta, timezone

from services.logger import app_logger
from services.config import Config
from services.coordinates import parse_coordinate as _parse_coordinate

try:
    from astral import LocationInfo
    from astral.moon import phase as moon_phase, moonrise, moonset
    ASTRAL_AVAILABLE = True
except ImportError:
    ASTRAL_AVAILABLE = False

_PHASE_CYCLE = 28.0


def parse_coordinate(value):
    """Kept for existing callers: the one parser is
    ``services.coordinates.parse_coordinate``. Accepts the longitude range so
    either field can be handed to it, as before."""
    return _parse_coordinate(value, is_longitude=True)


def get_configured_location():
    """Return (latitude, longitude, name) from weather config, or (None, None, None).

    Accepts decimal or DMS coordinates (the settings UI allows either)."""
    try:
        config = Config()
        weather_config = config.get('weather', {})

        lat = _parse_coordinate(weather_config.get('latitude', ''), is_longitude=False)
        lon = _parse_coordinate(weather_config.get('longitude', ''), is_longitude=True)
        location_name = weather_config.get('location', 'Observatory')

        if lat is not None and lon is not None:
            return lat, lon, location_name

        return None, None, None
    except Exception as e:
        app_logger.debug(f"Could not get location from config: {e}")
        return None, None, None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _altitude_azimuth(lat, lon, now_utc) -> dict:
    try:
        from services.moon_position import moon_position
        pos = moon_position(lat, lon, now_utc)
        return {'altitude_deg': round(pos['altitude_deg'], 1),
                'azimuth_deg': round(pos['azimuth_deg'], 1)}
    except Exception as e:
        app_logger.debug(f"Moon altitude calculation failed: {e}")
        return {'altitude_deg': None, 'azimuth_deg': None}


def _phase_at(now_utc) -> float:
    """astral's phase is per UTC date; read between today's and tomorrow's so
    illumination moves through the night instead of stepping once a day."""
    today = now_utc.date()
    start = moon_phase(today)
    end = moon_phase(today + timedelta(days=1))
    if end < start:          # the cycle wraps at new moon
        end += _PHASE_CYCLE
    day_fraction = (now_utc - datetime(today.year, today.month, today.day,
                                       tzinfo=timezone.utc)).total_seconds() / 86400.0
    return (start + (end - start) * day_fraction) % _PHASE_CYCLE


def _rise_set(observer, day):
    events = []
    for kind, finder in (('rise', moonrise), ('set', moonset)):
        try:
            when = finder(observer, day)
        except ValueError:
            when = None
        events.append((kind, when))
    return dict(events)


def _up_from_rise_set(observer, now_utc):
    """Whether the last rise or set before ``now_utc`` was a rise.

    Yesterday's and tomorrow's events are looked at too: a Moon that rose
    before 00:00 UTC is still up after it, and astral files an event under
    the UTC date it falls on.
    """
    last = None
    for offset in (-1, 0, 1):
        for kind, when in _rise_set(observer, now_utc.date() + timedelta(days=offset)).items():
            if when is not None and when <= now_utc and (last is None or when > last[1]):
                last = (kind, when)
    return None if last is None else last[0] == 'rise'


def compute_moon_context():
    """Moon phase, illumination, rise/set, and whether it's currently up.

    Returns a dict with: available, phase_value, phase_name, illumination_pct,
    is_bright_moon, and (when a location is configured) moonrise/moonset/moon_is_up
    plus altitude_deg / azimuth_deg (``services.moon_position``, the all-sky
    overlay's Moon; None when it could not be computed).

    Everything is worked out from one UTC instant. Rise and set used to be
    looked up for the *local* date and compared in UTC, so at a site west of
    Greenwich the evening was tested against a window that had already
    closed: the Moon read "down" until local midnight and then jumped to
    "up" (2026-11-29, UTC-7: rose 22:41, reported up at 00:03).
    """
    if not ASTRAL_AVAILABLE:
        return {'available': False, 'reason': 'astral not installed'}

    try:
        now_utc = _utc_now()
        today = now_utc.date()

        # Moon phase 0-27.99 (0=new, ~14=full)
        phase_value = _phase_at(now_utc)
        # Approximate illumination: full (phase=14) = 100%, new (phase=0) = 0%
        illumination = (1 - abs(phase_value - 14) / 14) * 100

        if phase_value < 1:
            phase_name = 'new_moon'
        elif phase_value < 7:
            phase_name = 'waxing_crescent'
        elif phase_value < 8:
            phase_name = 'first_quarter'
        elif phase_value < 14:
            phase_name = 'waxing_gibbous'
        elif phase_value < 15:
            phase_name = 'full_moon'
        elif phase_value < 21:
            phase_name = 'waning_gibbous'
        elif phase_value < 22:
            phase_name = 'last_quarter'
        else:
            phase_name = 'waning_crescent'

        result = {
            'available': True,
            'phase_value': round(phase_value, 2),
            'phase_name': phase_name,
            'illumination_pct': round(illumination, 1),
            'is_bright_moon': illumination > 50,
        }

        lat, lon, location_name = get_configured_location()
        if lat is not None and lon is not None:
            try:
                loc = LocationInfo(name=location_name, region="", timezone="UTC",
                                   latitude=lat, longitude=lon)
                events = _rise_set(loc.observer, today)
                result['moonrise'] = events['rise'].isoformat() if events['rise'] else None
                result['moonset'] = events['set'].isoformat() if events['set'] else None

                result.update(_altitude_azimuth(lat, lon, now_utc))
                # The altitude is the overlay's own Moon and needs no rise/set
                # bookkeeping; the events are the fallback when it fails.
                if result['altitude_deg'] is not None:
                    result['moon_is_up'] = result['altitude_deg'] > 0.0
                else:
                    result['moon_is_up'] = _up_from_rise_set(loc.observer, now_utc)
            except Exception as e:
                app_logger.debug(f"Could not get moonrise/moonset: {e}")

        return result

    except Exception as e:
        app_logger.debug(f"Moon context calculation failed: {e}")
        return {'available': False, 'reason': str(e)}
