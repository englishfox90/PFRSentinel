"""
The last few judged frames' measurements, for a client with limits of its own.

``imaging_ok`` already carries hysteresis: ``bad_frames`` bad frames in a row
to pause, ``good_frames`` good ones to resume. A client that sets its own
limits on the measurements (the NINA plugin's "FWHM rise %", "Max cloud %")
had only the latest frame to compare, so one soft frame paused a sequence
that Sentinel itself would have ridden out (2026-11-29: a +33 % FWHM reading
paused NINA and read OK fifteen seconds later). ``/conditions`` now hands
over the same run of frames and the two counts, so the client can ask "has
my limit been crossed for as many frames as Sentinel would need?".

Measurements only — no verdict per frame. Oldest first, newest last.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from typing import List

# The settings clamp bad_frames / good_frames to 20 (settings.read_settings).
MAX_FRAMES = 20


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def frame_entry(record: dict, at: datetime) -> dict:
    """One frame's measurements, read off the record ``feed`` publishes."""
    stars = record.get('stars') or {}
    fwhm = record.get('fwhm') or {}
    return {
        'at': _iso(at),
        'roof_state': (record.get('roof') or {}).get('state'),
        'cloud_cover_pct': record.get('cloud_cover_pct'),
        'star_ratio': stars.get('ratio'),
        'star_change_pct': stars.get('change_pct'),
        'fwhm_px': fwhm.get('px'),
        'fwhm_arcsec': fwhm.get('arcsec'),
        'fwhm_change_pct': fwhm.get('change_pct'),
    }


class RecentFrames:
    """Not thread-safe on its own: the feed calls it under its lock."""

    def __init__(self) -> None:
        self._frames: deque = deque(maxlen=MAX_FRAMES)

    def add(self, record: dict, at: datetime) -> None:
        self._frames.append(frame_entry(record, at))

    def payload(self, count: int) -> List[dict]:
        """The newest ``count`` frames, oldest first."""
        count = max(1, min(MAX_FRAMES, int(count)))
        return [dict(frame) for frame in list(self._frames)[-count:]]

    def clear(self) -> None:
        self._frames.clear()
