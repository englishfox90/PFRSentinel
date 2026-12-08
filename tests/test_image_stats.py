"""Frame statistics from one histogram, the uint16 high byte through a view,
and freed heap returned after each frame (issue #191 memory profile).

``calculate_image_stats`` ran np.std / np.percentile over every value of a
3552 px RGB frame: a ~300 MB float64 temporary and ~1 s per frame. The
histogram path must give the same numbers numpy gives.
"""
import sys
import threading
import weakref

import numpy as np
import pytest

from services import heap_release
from services.camera.camera_utils import calculate_image_stats, debayer_raw_image, high_byte
from services.image_stats import _direct_stats


def _frames():
    rng = np.random.default_rng(7)
    yield (rng.random((61, 47, 3)) * 255).astype(np.uint8)
    yield rng.normal(20, 6, (80, 90, 3)).clip(0, 255).astype(np.uint8)     # dark sky
    yield np.full((10, 10, 3), 200, dtype=np.uint8)                        # flat
    yield np.array([[7]], dtype=np.uint8)                                  # one pixel
    yield (rng.random((40, 33, 3)) * 4095).astype(np.uint16)               # 12-bit
    yield (rng.random((25, 25)) * 65535).astype(np.uint16)                 # full range
    yield np.zeros((4, 6, 3), dtype=np.uint16)


@pytest.mark.parametrize('frame', list(_frames()), ids=lambda f: f'{f.dtype}{f.shape}')
def test_histogram_stats_equal_numpys(frame):
    got, want = calculate_image_stats(frame), _direct_stats(frame)
    assert got.keys() == want.keys()
    for key in want:
        assert got[key] == pytest.approx(want[key], rel=1e-12, abs=1e-9), key
    assert isinstance(got['min'], int) and isinstance(got['max'], int)


def test_non_integer_frames_keep_the_direct_path():
    frame = np.linspace(0, 1, 300, dtype=np.float32).reshape(10, 10, 3)
    assert calculate_image_stats(frame) == _direct_stats(frame)


def test_stats_on_a_non_contiguous_view():
    frame = (np.random.default_rng(3).random((50, 60, 3)) * 255).astype(np.uint8)
    view = frame[::2, 1::3]
    assert calculate_image_stats(view)['p95'] == pytest.approx(np.percentile(view, 95))


def test_stats_allocate_no_frame_sized_temporary():
    import tracemalloc
    frame = (np.random.default_rng(1).random((600, 600, 3)) * 255).astype(np.uint8)
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        calculate_image_stats(frame)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < frame.nbytes / 4          # numpy's path peaked at 8x the frame


# --------------------------------------------------------------------------- #
#  uint16 -> uint8 high byte                                                   #
# --------------------------------------------------------------------------- #

def test_high_byte_equals_shift_and_cast():
    rgb16 = (np.random.default_rng(5).random((31, 17, 3)) * 65535).astype(np.uint16)
    got = high_byte(rgb16)
    assert got.dtype == np.uint8 and got.flags.c_contiguous
    np.testing.assert_array_equal(got, (rgb16 >> 8).astype(np.uint8))


def test_high_byte_writes_into_dst():
    rgb16 = (np.random.default_rng(6).random((9, 8, 3)) * 65535).astype(np.uint16)
    dst = np.empty((9, 8, 3), dtype=np.uint8)
    assert high_byte(rgb16, dst) is dst
    np.testing.assert_array_equal(dst, (rgb16 >> 8).astype(np.uint8))


@pytest.mark.parametrize('make', [
    lambda a: a.astype('>u2'),                     # big-endian
    lambda a: a[:, ::2],                           # not contiguous
], ids=['big-endian', 'strided'])
def test_high_byte_falls_back_where_the_view_would_be_wrong(make):
    rgb16 = (np.random.default_rng(8).random((12, 10, 3)) * 65535).astype(np.uint16)
    odd = make(rgb16)
    np.testing.assert_array_equal(high_byte(odd), (odd >> 8).astype(np.uint8))


def test_raw16_debayer_unchanged():
    import cv2
    raw = (np.random.default_rng(9).random((16, 20)) * 4095 * 16).astype(np.uint16)
    rgb8, rgb16 = debayer_raw_image(raw.tobytes(), 20, 16, 'RGGB', bit_depth=16, return_raw16=True)
    want16 = cv2.cvtColor(raw, cv2.COLOR_BayerRG2RGB)
    np.testing.assert_array_equal(rgb16, want16)
    np.testing.assert_array_equal(rgb8, (want16 >> 8).astype(np.uint8))


# --------------------------------------------------------------------------- #
#  Freed heap returned to the OS                                               #
# --------------------------------------------------------------------------- #

@pytest.fixture
def fresh_release(monkeypatch):
    monkeypatch.setattr(heap_release, '_release', None)


@pytest.mark.skipif(not (sys.platform.startswith('linux') or sys.platform == 'darwin'),
                    reason="no allocator release on Windows")
def test_release_runs_on_linux_and_macos(fresh_release):
    assert heap_release.release_free_heap() is True
    assert heap_release.release_free_heap() is True


def test_release_is_a_no_op_where_unsupported(fresh_release, monkeypatch):
    monkeypatch.setattr(heap_release, '_resolve', lambda: None)
    assert heap_release.release_free_heap() is False
    assert heap_release._release is False


def test_a_failing_release_never_raises_and_is_not_retried(fresh_release, monkeypatch):
    calls = []

    def missing():
        calls.append(1)
        raise AttributeError("malloc_trim")          # musl libc
    monkeypatch.setattr(heap_release, '_resolve', missing)
    assert heap_release.release_free_heap() is False
    assert heap_release.release_free_heap() is False
    assert calls == [1]


@pytest.fixture
def qapp():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class _Frame:
    """Stands in for the frame a task owns; weak-referenceable."""


def test_worker_drops_the_finished_task_before_waiting_for_the_next(qapp, monkeypatch):
    import ui.controllers.image_processor as ip
    worker = ip.ImageProcessorWorker()
    frame = _Frame()
    alive_at_release = []
    released = threading.Event()
    ref = weakref.ref(frame)

    def on_release():
        alive_at_release.append(ref() is not None)
        released.set()
        return True
    monkeypatch.setattr(ip, 'release_free_heap', on_release)
    worker._process_task = lambda task: None
    worker.queue_task(ip.ImageProcessingTask(frame, {}, {}))
    del frame
    worker.start()
    try:
        assert released.wait(5)
        assert alive_at_release == [False]
    finally:
        worker.stop()
        assert worker.wait(5000)
