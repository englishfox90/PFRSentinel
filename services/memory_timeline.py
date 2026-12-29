"""
Recent memory history for the diagnostics bundle (issue #191).

The resource monitor logs a line every few minutes and only when memory moved,
which misses what a frame does: a 3552 px frame takes the process up by
several hundred MB for a few seconds. These rings keep the recent picture in
memory so the Logs page's diagnostics export carries it at once, with no
waiting for telemetry:

* ``frame_memory`` — one row per processed frame: private memory before it,
  the highest reading while it was processed (sampled every 50 ms by one
  daemon thread that sleeps between frames), after it, and after the heap
  release. A few hundred bytes a frame, newest 200 kept.
* ``resource_timeline`` — every resource-monitor sample (every 5 minutes and at
  capture start / stop), newest 576 kept (48 h).

"Private" is the platform's figure from ``performance.get_process_memory``:
commit charge on Windows, phys_footprint (Activity Monitor) on macOS, RssAnon
+ swap on Linux.
"""
from __future__ import annotations

import csv
import io
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime
from typing import Callable, Dict, List, Optional

FRAME_ROWS = 200
TIMELINE_ROWS = 576
PEAK_INTERVAL_S = 0.05

FRAME_FIELDS = ('finished_at', 'seconds', 'private_before_mb', 'private_peak_mb',
                'private_after_mb', 'private_released_mb', 'working_set_after_mb', 'samples')
TIMELINE_FIELDS = ('taken_at', 'reason', 'private_mb', 'working_set_mb',
                   'peak_working_set_mb', 'cpu_percent', 'threads')


def _read_private() -> Optional[float]:
    from .performance import get_process_memory
    info = get_process_memory() or {}
    value = info.get('private_mb', -1)
    return float(value) if value is not None and value >= 0 else None


def _read_working_set() -> Optional[float]:
    from .performance import get_process_memory
    value = (get_process_memory() or {}).get('working_set_mb', -1)
    return float(value) if value is not None and value >= 0 else None


def _mb(value) -> Optional[float]:
    return None if value is None else round(float(value), 1)


class FrameMemoryTracker:
    """Private memory around each processed frame; thread-safe."""

    def __init__(self, read_private: Callable[[], Optional[float]] = _read_private,
                 read_working_set: Callable[[], Optional[float]] = _read_working_set,
                 interval_s: float = PEAK_INTERVAL_S, maxlen: int = FRAME_ROWS,
                 now: Callable[[], datetime] = datetime.now, clock: Callable[[], float] = time.monotonic):
        self._read = read_private
        self._read_ws = read_working_set
        self._interval = interval_s
        self._now = now
        self._clock = clock
        self._rows: deque = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._active = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._peak: Optional[float] = None
        self._samples = 0

    # -- the sampler ------------------------------------------------------

    def _ensure_sampler(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._sample_loop, name='FrameMemoryPeak', daemon=True)
            self._thread.start()

    def _sample_loop(self) -> None:
        while True:
            self._active.wait()
            while self._active.is_set():
                self._observe()
                time.sleep(self._interval)

    def _observe(self) -> None:
        try:
            value = self._read()
        except Exception:
            value = None
        if value is None:
            return
        with self._lock:
            self._samples += 1
            if self._peak is None or value > self._peak:
                self._peak = value

    # -- one frame --------------------------------------------------------

    @contextmanager
    def track(self):
        """Wrap one frame's processing. Never raises on its own account."""
        started = self._clock()
        before = None
        try:
            before = self._read()
            with self._lock:
                self._peak, self._samples = before, 0
            self._active.set()
            self._ensure_sampler()
        except Exception:
            pass
        try:
            yield
        finally:
            self._active.clear()
            self._finish(before, self._clock() - started)

    def _finish(self, before, seconds) -> None:
        try:
            after = self._read()
            working_set = self._read_ws()
        except Exception:
            after = working_set = None
        with self._lock:
            peak = max(v for v in (self._peak, before, after) if v is not None) \
                if any(v is not None for v in (self._peak, before, after)) else None
            self._rows.append({
                'finished_at': self._now().isoformat(timespec='seconds'),
                'seconds': round(seconds, 2),
                'private_before_mb': _mb(before),
                'private_peak_mb': _mb(peak),
                'private_after_mb': _mb(after),
                'private_released_mb': None,
                'working_set_after_mb': _mb(working_set),
                'samples': self._samples,
            })

    def after_release(self) -> None:
        """Record private memory once the worker has released the freed heap."""
        try:
            value = self._read()
        except Exception:
            return
        with self._lock:
            if self._rows:
                self._rows[-1]['private_released_mb'] = _mb(value)

    def rows(self) -> List[Dict]:
        with self._lock:
            return [dict(r) for r in self._rows]


class ResourceTimeline:
    """The resource monitor's samples, compact; thread-safe."""

    def __init__(self, maxlen: int = TIMELINE_ROWS):
        self._rows: deque = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def add(self, sample) -> None:
        row = {f: getattr(sample, f, None) for f in TIMELINE_FIELDS}
        for key in ('private_mb', 'working_set_mb', 'peak_working_set_mb', 'cpu_percent'):
            value = row.get(key)
            row[key] = None if value is None or value < 0 else round(float(value), 1)
        with self._lock:
            self._rows.append(row)

    def rows(self) -> List[Dict]:
        with self._lock:
            return [dict(r) for r in self._rows]


def to_csv(rows: List[Dict], fields) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(fields), extrasaction='ignore', lineterminator='\n')
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ('' if row.get(k) is None else row.get(k)) for k in fields})
    return out.getvalue()


def frame_summary(rows: List[Dict]) -> Dict:
    """Headline numbers over the frames kept: how far a frame lifts memory
    above where it started, and how much is still held afterwards."""
    lifts = [r['private_peak_mb'] - r['private_before_mb'] for r in rows
             if r.get('private_peak_mb') is not None and r.get('private_before_mb') is not None]
    kept = [r['private_released_mb'] - r['private_before_mb'] for r in rows
            if r.get('private_released_mb') is not None and r.get('private_before_mb') is not None]
    peaks = [r['private_peak_mb'] for r in rows if r.get('private_peak_mb') is not None]

    def median(values):
        values = sorted(values)
        return round(values[len(values) // 2], 1) if values else None

    return {
        'frames': len(rows),
        'peak_private_mb': max(peaks) if peaks else None,
        'median_lift_mb': median(lifts),
        'max_lift_mb': round(max(lifts), 1) if lifts else None,
        'median_kept_after_release_mb': median(kept),
        'median_seconds': median([r['seconds'] for r in rows if r.get('seconds') is not None]),
    }


frame_memory = FrameMemoryTracker()
resource_timeline = ResourceTimeline()


def memory_report_files(work_dir: str) -> Dict[str, str]:
    """Write the memory report into ``work_dir``; ``{arcname: path}`` for
    ``build_bundle``. Never raises: a failure is written into now.json."""
    import json
    import os
    import sys

    files = {}
    now: Dict = {}
    try:
        from .performance import get_process_memory
        from .resource_telemetry import os_properties, system_memory_mb
        frames = frame_memory.rows()
        now = {
            'process_now': get_process_memory(),
            'system_ram_mb': _mb(system_memory_mb()),
            'os': os_properties(),
            'frames': frame_summary(frames),
            'openblas_threads': os.environ.get('OPENBLAS_NUM_THREADS'),
        }
        if sys.platform == 'darwin':
            from .macos_malloc_env import status_line
            now['macos_malloc'] = status_line()
        for name, rows, fields in (('frames.csv', frames, FRAME_FIELDS),
                                   ('samples.csv', resource_timeline.rows(), TIMELINE_FIELDS)):
            path = os.path.join(work_dir, name)
            with open(path, 'w', encoding='utf-8', newline='') as fh:
                fh.write(to_csv(rows, fields))
            files[f'memory/{name}'] = path
    except Exception as e:
        # The type only: a message can carry the temp path, and so the user name.
        now['error'] = type(e).__name__
    path = os.path.join(work_dir, 'now.json')
    try:
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(now, fh, indent=2, default=str)
        files['memory/now.json'] = path
    except OSError:
        pass
    return files
