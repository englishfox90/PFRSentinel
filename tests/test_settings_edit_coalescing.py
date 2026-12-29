"""Settings edits must not pile work up (issue #191).

On the reporter's Intel N150 a run of stretch / sharpening edits saved the
config 110 times in ten minutes and reprocessed the full 12.6 MP frame 16
times, and each edit rebuilt the weather service. Now: a queued reprocess is
skipped once anything is queued after it, the config is written once after
the last edit (and at shutdown), and the weather service is rebuilt only when
its own settings change.
"""
import types

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QEventLoop, QTimer

from services.config import Config
from ui.controllers.roof_change_debounce import RoofChangeDebounce
from ui.controllers.task_supersession import TaskSupersession
from ui.main_window.settings import _MainWindowSettingsMixin


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _task(reprocess):
    return types.SimpleNamespace(reprocess=reprocess)


# -- reprocess supersession ---------------------------------------------------

def test_only_the_newest_reprocess_runs():
    s = TaskSupersession()
    tasks = [_task(True) for _ in range(4)]
    for t in tasks:
        s.stamp(t)
    assert [s.is_superseded(t) for t in tasks] == [True, True, True, False]


def test_a_live_frame_queued_after_a_reprocess_supersedes_it():
    s = TaskSupersession()
    reprocess, live = _task(True), _task(False)
    s.stamp(reprocess)
    s.stamp(live)
    assert s.is_superseded(reprocess)
    assert not s.is_superseded(live)


def test_live_frames_are_never_skipped():
    s = TaskSupersession()
    frames = [_task(False) for _ in range(3)]
    for f in frames:
        s.stamp(f)
    s.stamp(_task(True))
    assert not any(s.is_superseded(f) for f in frames)


def test_a_reprocess_queued_after_a_live_frame_still_runs():
    s = TaskSupersession()
    live, reprocess = _task(False), _task(True)
    s.stamp(live)
    s.stamp(reprocess)
    assert not s.is_superseded(reprocess)


def test_worker_processes_frames_and_only_the_last_reprocess(qapp):
    from ui.controllers.image_processor import ImageProcessingTask, ImageProcessorWorker
    worker = ImageProcessorWorker()
    ran = []
    worker._process_task = lambda task: ran.append(task.metadata['n'])
    for n, reprocess in enumerate([False, True, True, True, False, True, True]):
        worker.queue_task(ImageProcessingTask(None, {'n': n}, {}, reprocess=reprocess))
    worker._queue.put(None)
    worker.start()
    assert worker.wait(5000)
    assert ran == [0, 4, 6]
    assert worker._queue.unfinished_tasks == 1  # only the stop sentinel, never task_done'd


# -- roof change debounce -----------------------------------------------------

def test_roof_change_needs_two_agreeing_frames():
    d = RoofChangeDebounce()
    assert d.update(True) is False          # first reading confirms silently
    assert d.update(False) is False
    assert d.update(True) is False          # flicker resets
    assert d.update(False) is False
    assert d.update(False) is True          # second Closed in a row
    assert d.confirmed_open is False
    assert d.update(False) is False


# -- weather service rebuild --------------------------------------------------

@pytest.fixture
def weather_window(tmp_path, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("network call"))
    events = []
    monkeypatch.setattr("services.posthog_service.capture_event",
                        lambda name, props=None: events.append(name))
    config = Config(str(tmp_path / "config.json"))
    config.set('weather', {**config.get('weather', {}), 'api_key': 'k',
                           'location': 'Austin, US', 'units': 'metric'})
    win = types.SimpleNamespace(config=config, weather_service=None, watch_controller=None)
    win._init_weather_service = types.MethodType(_MainWindowSettingsMixin._init_weather_service, win)
    win._init_weather_service()
    return win, events


def test_unrelated_edits_keep_the_weather_service_and_its_cache(weather_window):
    win, events = weather_window
    service = win.weather_service
    for _ in range(5):
        win._init_weather_service(from_settings_save=True)
    assert win.weather_service is service
    assert events == []


def test_a_weather_edit_still_rebuilds_it(weather_window):
    win, events = weather_window
    service = win.weather_service
    win.config.set('weather', {**win.config.get('weather'), 'units': 'imperial'})
    win._init_weather_service(from_settings_save=True)
    assert win.weather_service is not service
    assert win.weather_service.units == 'imperial'
    assert events == ['weather_configured']


# -- coalesced config save ----------------------------------------------------

class _Window(_MainWindowSettingsMixin):
    """The mixin without the window. Tests swap ``QTimer`` for one that
    ignores its parent, since this host is not a QObject."""

    def __init__(self, config):
        self.config = config
        self.is_loading_config = False


def _pump(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def test_a_burst_of_edits_writes_the_config_once(qapp, tmp_path, monkeypatch):
    import ui.main_window.settings as settings_mod
    created = []

    class _Timer(QTimer):
        def __init__(self, _parent=None):
            super().__init__()
            created.append(self)
    monkeypatch.setattr(settings_mod, "QTimer", _Timer)

    config = Config(str(tmp_path / "config.json"))
    writes = []
    monkeypatch.setattr(config, "save", lambda: writes.append(1) or True)
    win = _Window(config)
    monkeypatch.setattr(win, "CONFIG_SAVE_DELAY_MS", 50, raising=False)

    for _ in range(20):
        win._schedule_config_save()
    assert writes == []
    _pump(200)
    assert writes == [1]
    assert len(created) == 1


def test_an_explicit_save_flushes_a_pending_one(qapp, tmp_path, monkeypatch):
    import ui.main_window.settings as settings_mod
    monkeypatch.setattr(settings_mod, "QTimer", lambda _p=None: QTimer())
    config = Config(str(tmp_path / "config.json"))
    writes = []
    monkeypatch.setattr(config, "save", lambda: writes.append(1) or True)
    win = _Window(config)
    monkeypatch.setattr(win, "CONFIG_SAVE_DELAY_MS", 50, raising=False)

    win._schedule_config_save()
    win.save_config()                     # shutdown path
    _pump(200)
    assert writes == [1]                  # the pending timer was cancelled
