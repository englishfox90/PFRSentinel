"""``memory_timeline`` — the memory history the diagnostics export carries at
once (issue #191): per-frame private memory before / peak / after / after the
heap release, the resource monitor's samples, and the bundle's memory files."""
import csv
import io
import json
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest

from services import memory_timeline as mt


class _Memory:
    """A private-memory reading the test moves by hand."""

    def __init__(self, value=500.0):
        self.value = value

    def __call__(self):
        return self.value


def _tracker(memory, **kw):
    return mt.FrameMemoryTracker(read_private=memory, read_working_set=lambda: 400.0,
                                 interval_s=0.005, **kw)


def test_a_frame_records_before_peak_after_and_release():
    memory = _Memory(500.0)
    tracker = _tracker(memory)
    with tracker.track():
        memory.value = 1300.0          # the transient the sampler has to catch
        time.sleep(0.1)
        memory.value = 700.0
    memory.value = 520.0
    tracker.after_release()
    row = tracker.rows()[-1]
    assert (row['private_before_mb'], row['private_peak_mb'], row['private_after_mb'],
            row['private_released_mb'], row['working_set_after_mb']) == (500.0, 1300.0, 700.0, 520.0, 400.0)
    assert row['samples'] > 0 and row['seconds'] >= 0.1


def test_the_sampler_sleeps_between_frames():
    memory = _Memory()
    calls = []

    def counting():
        calls.append(1)
        return memory()
    tracker = mt.FrameMemoryTracker(read_private=counting, read_working_set=lambda: None,
                                    interval_s=0.005)
    with tracker.track():
        time.sleep(0.05)
    settled = len(calls)
    time.sleep(0.1)
    assert len(calls) <= settled + 1


def test_a_failing_frame_is_still_recorded_and_the_error_kept():
    tracker = _tracker(_Memory())
    with pytest.raises(ValueError):
        with tracker.track():
            raise ValueError('frame failed')
    assert len(tracker.rows()) == 1


def test_an_unreadable_counter_never_breaks_the_frame():
    def broken():
        raise OSError('no counters')
    tracker = mt.FrameMemoryTracker(read_private=broken, read_working_set=broken, interval_s=0.005)
    ran = []
    with tracker.track():
        ran.append(True)
    tracker.after_release()
    row = tracker.rows()[-1]
    assert ran and row['private_peak_mb'] is None and row['private_before_mb'] is None


def test_only_the_newest_frames_are_kept():
    tracker = _tracker(_Memory(), maxlen=3)
    for _ in range(5):
        with tracker.track():
            pass
    assert len(tracker.rows()) == 3


def test_timeline_keeps_compact_samples_and_drops_unknown_counters():
    timeline = mt.ResourceTimeline(maxlen=2)
    for private in (900.0, -1.0, 950.0):
        timeline.add(SimpleNamespace(taken_at='t', reason=None, private_mb=private, working_set_mb=800.04,
                                     peak_working_set_mb=1500.0, cpu_percent=None, threads=12,
                                     gauges={'big': 'never copied'}))
    rows = timeline.rows()
    assert [r['private_mb'] for r in rows] == [None, 950.0]
    assert rows[-1]['working_set_mb'] == 800.0 and 'gauges' not in rows[-1]


def test_csv_has_the_header_and_blanks_for_unknowns():
    text = mt.to_csv([{'finished_at': 'a', 'private_peak_mb': None}], mt.FRAME_FIELDS)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert tuple(rows[0].keys()) == mt.FRAME_FIELDS and rows[0]['private_peak_mb'] == ''


def test_frame_summary_lift_and_kept():
    rows = [{'private_before_mb': 500, 'private_peak_mb': 1300, 'private_released_mb': 520, 'seconds': 3},
            {'private_before_mb': 520, 'private_peak_mb': 1100, 'private_released_mb': 530, 'seconds': 2},
            {'private_before_mb': 530, 'private_peak_mb': None, 'private_released_mb': None, 'seconds': 4}]
    s = mt.frame_summary(rows)
    assert s['frames'] == 3 and s['peak_private_mb'] == 1300 and s['max_lift_mb'] == 800
    assert s['median_kept_after_release_mb'] in (10, 20) and s['median_seconds'] == 3
    assert mt.frame_summary([])['peak_private_mb'] is None


def test_report_files_reach_the_bundle(tmp_path, monkeypatch):
    from services.diagnostics_bundle import build_bundle
    tracker = _tracker(_Memory(600.0))
    with tracker.track():
        pass
    monkeypatch.setattr(mt, 'frame_memory', tracker)
    work = tmp_path / 'work'
    work.mkdir()
    files = mt.memory_report_files(str(work))
    assert set(files) == {'memory/frames.csv', 'memory/samples.csv', 'memory/now.json'}
    logs = tmp_path / 'logs'
    logs.mkdir()
    dest = build_bundle(tmp_path / 'b.zip', config_data={}, log_dir=logs, summary={}, extra_files=files)
    with zipfile.ZipFile(dest) as zf:
        now = json.loads(zf.read('memory/now.json'))
        frames = zf.read('memory/frames.csv').decode()
    assert now['frames']['frames'] == 1 and 'process_now' in now and 'error' not in now
    assert frames.splitlines()[0].startswith('finished_at,seconds')


def test_worker_records_every_frame(monkeypatch):
    from PySide6 import QtWidgets
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    import ui.controllers.image_processor as ip
    tracker = _tracker(_Memory(450.0))
    monkeypatch.setattr(ip, 'frame_memory', tracker)
    done = threading.Event()
    monkeypatch.setattr(ip, 'release_free_heap', lambda: done.set() or True)
    worker = ip.ImageProcessorWorker()
    worker._process_task = lambda task: None
    worker.queue_task(ip.ImageProcessingTask(None, {}, {}))
    worker.start()
    try:
        assert done.wait(5)
        deadline = time.time() + 2
        while time.time() < deadline and not (tracker.rows() and tracker.rows()[-1]['private_released_mb']):
            time.sleep(0.01)
    finally:
        worker.stop()
        assert worker.wait(5000)
    assert tracker.rows()[-1]['private_released_mb'] == 450.0
