"""Freed heap handed back to the OS after each frame (issue #191).

The processing worker also drops its finished task at once: it used to keep
the last frame alive until the next one arrived.
"""
import sys
import threading
import weakref

import pytest

from services import heap_release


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
