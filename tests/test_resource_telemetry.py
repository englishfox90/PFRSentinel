"""``resource_telemetry`` + its controller wiring (issue #191).

PostHog held no memory or CPU figure when #191 was reported. Now a
``resources_sampled`` goes out half an hour after start and every three hours
after, a ``memory_growth_detected`` with each growth warning, and the same
properties ride on ``capture_stopped`` / ``app_shutdown``. They must be
anonymous numbers, start a new interval on each event, and never break the app.
"""
import pytest

from services.resource_monitor import ResourceMonitor, ResourceReport, ResourceSample
from services.resource_telemetry import FIRST_AFTER_S, INTERVAL_S, ResourceTelemetry, system_memory_mb


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _sample(private=500.0, ws=400.0, peak_ws=900.0, cpu=12.34, gauges=None):
    return ResourceSample('t', 0.0, ws, peak_ws, private, 0, cpu, 20,
                          gauges if gauges is not None else {'processor_queue': 2}, None)


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def telemetry(clock):
    return ResourceTelemetry(clock=clock, system_ram_mb=lambda: 16 * 1024.0, cpu_count=4)


def test_snapshot_due_after_half_an_hour_then_every_three_hours(telemetry, clock):
    assert not telemetry.periodic_due()
    clock.t += FIRST_AFTER_S
    assert telemetry.periodic_due()
    telemetry.build(_sample())
    assert not telemetry.periodic_due()
    clock.t += INTERVAL_S - 1
    assert not telemetry.periodic_due()
    clock.t += 1
    assert telemetry.periodic_due()


def test_properties_are_rounded_anonymous_numbers(telemetry, clock):
    clock.t += 7200
    props = telemetry.build(_sample(), {'capturing': True, 'mode': 'camera', 'skip': None})
    assert props['uptime_h'] == 2.0
    assert props['private_mb'] == 500 and props['working_set_mb'] == 400
    assert props['peak_working_set_mb'] == 900 and props['cpu_percent'] == 12.3
    assert props['system_ram_mb'] == 16384 and props['cpu_count'] == 4
    assert props['gauge_processor_queue'] == 2.0
    assert props['capturing'] is True and 'skip' not in props
    assert all(isinstance(v, (int, float, bool, str)) for v in props.values())


def test_peak_covers_the_interval_and_resets(telemetry):
    for private in (500, 1400, 700):
        telemetry.observe(_sample(private=private))
    assert telemetry.build(_sample(private=700))['peak_private_mb'] == 1400
    assert telemetry.build(_sample(private=650))['peak_private_mb'] == 700


def test_growth_rate_since_the_last_event(telemetry, clock):
    first = telemetry.build(_sample(private=500))
    assert 'private_mb_per_h' not in first
    clock.t += 2 * 3600
    props = telemetry.build(_sample(private=900))
    assert props['private_change_mb'] == 400
    assert props['private_mb_per_h'] == 200.0
    clock.t += 3600
    assert telemetry.build(_sample(private=800))['private_change_mb'] == -100


def test_frame_times_summarised_per_interval(telemetry):
    for s in [1.0] * 19 + [9.0]:
        telemetry.record_frame_time(s)
    telemetry.record_frame_time(-1)
    telemetry.record_frame_time('garbage')
    props = telemetry.build(_sample())
    assert props['frames_in_interval'] == 20
    assert props['frame_proc_mean_s'] == 1.4
    assert props['frame_proc_p95_s'] == 9.0 and props['frame_proc_max_s'] == 9.0
    assert 'frames_in_interval' not in telemetry.build(_sample())


def test_unknown_counters_are_left_out(telemetry):
    props = telemetry.build(_sample(private=-1.0, ws=-1.0, peak_ws=-1.0, cpu=None))
    for key in ('private_mb', 'working_set_mb', 'peak_working_set_mb', 'cpu_percent'):
        assert key not in props
    assert 'uptime_h' in telemetry.build(None)


def test_os_is_named(telemetry):
    import platform
    import sys
    props = telemetry.build(_sample())
    assert props['platform'] == sys.platform
    assert props['os_release'] == platform.release()
    assert props['arch'] == platform.machine()


def test_system_memory_is_read_on_this_machine():
    ram = system_memory_mb()
    assert ram is None or ram > 256


# -- controller wiring ------------------------------------------------------

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QObject, Signal  # noqa: E402

from ui.controllers.resource_monitor_controller import ResourceMonitorController  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class _Processor(QObject):
    processing_time = Signal(float)


class _Window(QObject):
    def __init__(self):
        super().__init__()
        self.config = {'capture_mode': 'camera', 'camera_source': 'alpaca'}
        self.is_capturing = True
        self.image_count = 37
        self.image_processor = _Processor()


class _Mon(ResourceMonitor):
    warning = None

    def sample(self, gauges=None, *, reason=None, new_regime=False):
        s = _sample(gauges={})
        self._last = s
        return ResourceReport(s, line=None, warning=self.warning)


@pytest.fixture
def wired(qapp, clock):
    sent = []
    mw = _Window()
    mon = _Mon()
    tel = ResourceTelemetry(clock=clock, system_ram_mb=lambda: 8192.0, cpu_count=4)
    ctrl = ResourceMonitorController(mw, monitor=mon, telemetry=tel,
                                     send_event=lambda name, props: sent.append((name, props)))
    ctrl.start()
    yield ctrl, mw, mon, sent
    ctrl.stop()


def test_periodic_snapshot_carries_app_state(wired, clock):
    ctrl, mw, mon, sent = wired
    ctrl._tick()
    assert sent == []
    mw.image_processor.processing_time.emit(4.5)
    clock.t += FIRST_AFTER_S
    ctrl._tick()
    (name, props), = sent
    assert name == 'resources_sampled'
    assert props['capturing'] is True and props['mode'] == 'camera'
    assert props['camera_source'] == 'alpaca' and props['images_processed'] == 37
    assert props['frame_proc_max_s'] == 4.5 and 'version' in props
    ctrl._tick()
    assert len(sent) == 1


def test_a_marked_sample_never_sends_a_snapshot(wired, clock):
    ctrl, _mw, _mon, sent = wired
    clock.t += FIRST_AFTER_S
    ctrl.mark('capture started', new_regime=True)
    assert sent == []


def test_growth_warning_sends_its_own_event(wired):
    ctrl, _mw, mon, sent = wired
    mon.warning = "Memory growth: ..."
    ctrl._tick()
    assert [name for name, _ in sent] == ['memory_growth_detected']


def test_properties_for_stop_and_shutdown(wired):
    ctrl, *_ = wired
    props = ctrl.telemetry_properties()
    assert props['private_mb'] == 500 and props['capturing'] is True


def test_a_failing_sender_never_raises(qapp, clock):
    def boom(*_a):
        raise RuntimeError("network")
    mon = _Mon()
    mon.warning = "growth"
    ctrl = ResourceMonitorController(_Window(), monitor=mon, send_event=boom,
                                     telemetry=ResourceTelemetry(clock=clock))
    ctrl._tick()
