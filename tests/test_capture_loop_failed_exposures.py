"""A ZWO camera that reopens but fails every exposure (issue #211).

Telemetry showed installs logging ASI_EXP_FAILED every 75-130 s for 10 to 24
hours: each reconnect succeeded and zeroed the loop's error count, so the loop
never reached long-retry, never sent its one "unreachable" alert, and the USB
disable/enable (forced only when the open fails) was never tried.
"""
from unittest.mock import MagicMock

import pytest

from services.camera import camera_reconnect, capture_loop, zwo_capture_worker
from tests.test_camera_auto_recovery import _Clock, _FakeCamera

EXP_FAILED = "Exposure failed (camera returned ASI_EXP_FAILED status)"


class _DeadExposures(_FakeCamera):
    """Every reconnect answers; no exposure completes until ``heal`` is called."""

    def __init__(self, power_cycle=None, stop_after_s=4000.0, auto_recovery=True):
        super().__init__(auto_recovery, frames=[], reconnects=[], max_reconnects=10 ** 6)
        self.lines = []
        self.healed = False
        self.power_cycles = 0
        self._stop_after_s = stop_after_s
        if power_cycle is not None:
            self._power_cycle_result = power_cycle
            self.power_cycle_camera = self._cycle

    def log(self, msg):
        self.lines.append(msg)

    def _cycle(self):
        self.power_cycles += 1
        if self._power_cycle_result == 'heals':
            self.healed = True
            return True
        return bool(self._power_cycle_result)

    def reconnect_camera_safe(self):
        self.reconnect_calls += 1
        return True

    def capture_single_frame(self):
        clock = capture_loop.time
        if clock.now - 1_000_000.0 > self._stop_after_s:
            self.is_capturing = False
        if not self.healed:
            raise Exception(EXP_FAILED)
        self.is_capturing = False          # one good frame is enough
        return MagicMock(), {'FILENAME': 'capture.png'}


@pytest.fixture
def run_loop(monkeypatch):
    monkeypatch.setattr(capture_loop, 'time', _Clock())
    monkeypatch.setattr(capture_loop, 'capture_error', lambda *a, **k: None)
    return zwo_capture_worker.capture_loop


def _counts(cam):
    return [line for line in cam.lines if line.startswith("Consecutive errors")]


def test_the_error_count_survives_a_reconnect_that_answers(run_loop):
    cam = _DeadExposures()
    run_loop(cam)
    assert _counts(cam)[:5] == [f"Consecutive errors: {n}/5" for n in range(1, 6)]


def test_a_camera_that_never_delivers_reaches_long_retry_with_one_alert(run_loop):
    cam = _DeadExposures()
    run_loop(cam)
    assert any("Entering long-interval retry mode" in line for line in cam.lines)
    unreachable = [msg for msg, _fatal in cam.errors if msg.startswith("Camera unreachable")]
    assert len(unreachable) == 1
    # One "attempting recovery" alert per round, not one per failed exposure.
    attempts = [msg for msg, _fatal in cam.errors if "attempting recovery" in msg]
    assert len(attempts) <= 3


def test_usb_power_cycle_is_tried_once_before_long_retry(run_loop):
    cam = _DeadExposures(power_cycle=True)
    run_loop(cam)
    assert cam.power_cycles == 1
    assert any("Entering long-interval retry mode" in line for line in cam.lines)


def test_a_power_cycle_that_works_resumes_capture(run_loop):
    cam = _DeadExposures(power_cycle='heals')
    run_loop(cam)
    assert cam.power_cycles == 1
    assert not any("Entering long-interval retry mode" in line for line in cam.lines)
    assert cam.link_state == 'ok'


def test_a_power_cycle_that_cannot_run_goes_straight_to_long_retry(run_loop):
    cam = _DeadExposures(power_cycle=False)
    run_loop(cam)
    assert cam.power_cycles == 1
    assert any("Entering long-interval retry mode" in line for line in cam.lines)


def test_a_good_frame_still_clears_the_count(run_loop):
    cam = _FakeCamera(True, frames=[Exception(EXP_FAILED), Exception("Camera closed"), True,
                                    Exception(EXP_FAILED)],
                      reconnects=[True, True, True, True], max_reconnects=3)
    lines = []
    cam.log = lines.append
    run_loop(cam)
    counts = [line for line in lines if line.startswith("Consecutive errors")]
    assert counts[:2] == ["Consecutive errors: 1/5", "Consecutive errors: 1/5"]


class TestPowerCycle:
    def _conn(self, admin=True, func=True):
        conn = MagicMock()
        conn.auto_recovery_enabled = True
        conn._usb_disable_enable_func = MagicMock() if func else None
        conn._is_running_as_admin.return_value = admin
        return conn

    def test_runs_the_forced_disable_enable(self, monkeypatch):
        conn = self._conn()
        ladder = MagicMock(return_value=(True, 2, True))
        monkeypatch.setattr(camera_reconnect, 'run_recovery_ladder', ladder)
        assert camera_reconnect.power_cycle(conn, 'ZWO ASI676MC') == 2
        ladder.assert_called_once_with(conn, 'ZWO ASI676MC', force_disable_enable=True)
        conn.disconnect.assert_called_once()

    def test_needs_administrator_and_says_so(self, monkeypatch):
        conn = self._conn(admin=False)
        ladder = MagicMock()
        monkeypatch.setattr(camera_reconnect, 'run_recovery_ladder', ladder)
        assert camera_reconnect.power_cycle(conn, 'ZWO ASI676MC') is None
        ladder.assert_not_called()
        assert "Administrator" in conn.log.call_args[0][0]

    @pytest.mark.parametrize("name, func, recovery", [
        ('', True, True), ('ZWO ASI676MC', False, True), ('ZWO ASI676MC', True, False)])
    def test_does_nothing_without_a_name_a_reset_api_or_recovery(self, monkeypatch,
                                                                 name, func, recovery):
        conn = self._conn(func=func)
        conn.auto_recovery_enabled = recovery
        ladder = MagicMock()
        monkeypatch.setattr(camera_reconnect, 'run_recovery_ladder', ladder)
        assert camera_reconnect.power_cycle(conn, name) is None
        ladder.assert_not_called()

    def test_a_camera_that_does_not_come_back_is_none(self, monkeypatch):
        conn = self._conn()
        monkeypatch.setattr(camera_reconnect, 'run_recovery_ladder',
                            MagicMock(return_value=(False, None, False)))
        assert camera_reconnect.power_cycle(conn, 'ZWO ASI676MC') is None
