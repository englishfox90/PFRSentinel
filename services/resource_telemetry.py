"""
Memory and CPU figures for PostHog, so a leak shows up without a log bundle.

Issue #191 reached us as a Discord screenshot: PostHog, where every install
reports, held no memory or CPU figure at all. This module turns the resource
monitor's samples into a compact, anonymous property dict:

* ``resources_sampled`` — sent ``FIRST_AFTER_S`` after start, then every
  ``INTERVAL_S`` while the app runs, so a slow climb draws a curve per install.
* ``memory_growth_detected`` — once per growth warning from the monitor
  (itself rate-limited to about one an hour for a genuine leak).
* the same properties ride on ``capture_stopped`` and ``app_shutdown``.

The properties carry process counters, uptime, frame processing times, the
machine's RAM and core count — no paths, names or settings text.

Pure and clock-injectable: the caller (``ResourceMonitorController``) owns
the cadence and does the sending.
"""
import os
import platform
import sys
import threading
import time
from typing import Callable, Optional

FIRST_AFTER_S = 1800            # a crash in the first half hour has its own event
INTERVAL_S = 3 * 3600           # eight points a day per install

_MB = 1024 * 1024


_system_ram_mb: Optional[float] = None


def system_memory_mb() -> Optional[float]:
    """Physical RAM of the machine in MB, or None. Read once: it cannot
    change, and on Windows each read used to define a ctypes Structure,
    which ctypes.POINTER() keeps forever up to Python 3.13."""
    global _system_ram_mb
    if _system_ram_mb is None:
        _system_ram_mb = _read_system_memory_mb()
    return _system_ram_mb


def _read_system_memory_mb() -> Optional[float]:
    try:
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(status)
            kernel32 = ctypes.WinDLL('kernel32')
            kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
            kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
            if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.ullTotalPhys / _MB
            return None
        return os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / _MB
    except (ValueError, OSError, AttributeError, ImportError):
        return None


def os_properties() -> dict:
    """OS name, release, build and CPU architecture — what tells a Windows 11
    25H2 mini PC from a Mac when a memory report comes in."""
    props = {'platform': sys.platform}
    try:
        props['os_release'] = platform.release()          # '11', '24.1.0', '6.8.0-…'
        props['os_build'] = platform.version()            # '10.0.26200', Darwin kernel text
        props['arch'] = platform.machine()                # 'AMD64', 'arm64', 'x86_64'
        if sys.platform == 'darwin':
            props['macos_version'] = platform.mac_ver()[0]  # '15.2'
    except Exception:
        pass
    return {k: v for k, v in props.items() if v}


def _rounded(value, digits=0):
    if value is None or (isinstance(value, (int, float)) and value < 0):
        return None
    return round(float(value), digits) if digits else int(round(float(value)))


class ResourceTelemetry:
    """Tracks peaks and frame times between events; builds the properties."""

    def __init__(self, *, first_after_s: float = FIRST_AFTER_S,
                 interval_s: float = INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic,
                 system_ram_mb: Callable[[], Optional[float]] = system_memory_mb,
                 cpu_count: Optional[int] = None):
        self._clock = clock
        self._started = clock()
        self._first_after_s = float(first_after_s)
        self._interval_s = float(interval_s)
        self._ram_mb = system_ram_mb()
        self._cpu_count = int(cpu_count or os.cpu_count() or 1)
        self._os = os_properties()

        self._lock = threading.Lock()
        self._last_sent: Optional[float] = None
        self._last_sent_private: Optional[float] = None
        self._peak_private = -1.0
        self._frame_times: list = []

    def record_frame_time(self, seconds: float) -> None:
        """One processed frame's wall time (the processor's ``processing_time``)."""
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            return
        if seconds < 0:
            return
        with self._lock:
            self._frame_times.append(seconds)
            # Bounded: a 2 s interval over three hours is ~5400 floats at most,
            # but a misconfigured caller must not grow this without limit.
            if len(self._frame_times) > 20000:
                del self._frame_times[:10000]

    def observe(self, sample) -> None:
        """Every monitor sample, so the peak covers the whole interval."""
        if sample is not None and sample.private_mb > self._peak_private:
            self._peak_private = sample.private_mb

    def periodic_due(self) -> bool:
        now = self._clock()
        if self._last_sent is None:
            return now - self._started >= self._first_after_s
        return now - self._last_sent >= self._interval_s

    def build(self, sample, extra: Optional[dict] = None) -> dict:
        """Properties for one event; starts a new interval (peak, frame times)."""
        now = self._clock()
        with self._lock:
            times = self._frame_times
            self._frame_times = []
        props = {
            'uptime_h': round((now - self._started) / 3600.0, 2),
            'system_ram_mb': _rounded(self._ram_mb),
            'cpu_count': self._cpu_count,
            **self._os,
        }
        if sample is not None:
            private = sample.private_mb
            props.update({
                'private_mb': _rounded(private),
                'working_set_mb': _rounded(sample.working_set_mb),
                'peak_working_set_mb': _rounded(sample.peak_working_set_mb),
                'peak_private_mb': _rounded(max(self._peak_private, private)),
                'cpu_percent': _rounded(sample.cpu_percent, 1),
                'threads': sample.threads,
            })
            if (self._last_sent is not None and self._last_sent_private is not None
                    and private >= 0 and now > self._last_sent):
                hours = (now - self._last_sent) / 3600.0
                props['private_change_mb'] = int(round(private - self._last_sent_private))
                props['private_mb_per_h'] = round((private - self._last_sent_private) / hours, 1)
            for key, value in (sample.gauges or {}).items():
                if isinstance(value, (int, float)):
                    props[f'gauge_{key}'] = round(float(value), 1)
            self._last_sent_private = private if private >= 0 else None
        if times:
            ordered = sorted(times)
            props.update({
                'frames_in_interval': len(ordered),
                'frame_proc_mean_s': round(sum(ordered) / len(ordered), 2),
                'frame_proc_p95_s': round(ordered[min(len(ordered) - 1,
                                                      int(0.95 * len(ordered)))], 2),
                'frame_proc_max_s': round(ordered[-1], 2),
            })
        if extra:
            props.update({k: v for k, v in extra.items() if v is not None})
        self._last_sent = now
        self._peak_private = sample.private_mb if sample is not None else -1.0
        return {k: v for k, v in props.items() if v is not None}
