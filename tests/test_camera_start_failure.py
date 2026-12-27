"""A ZWO start that fails says why, and is retried (issue #211).

The reporter's rig failed seven starts in a row with "Failed to connect to
camera" and nothing else: the connection logged the cause and returned a bare
False, and a start that failed before the first frame was never retried.
"""
from unittest.mock import MagicMock

import pytest

from services.camera import camera_connection, camera_reconnect
from services.camera import connect_failure_text as failure_text
from services.camera.camera_connection import CameraConnection
from services.camera.camera_index_resolver import resolve_camera_index
from services.camera.camera_utils import SDKTimeoutError
from services.camera.errors import CameraSetupError
from services.camera.zwo_camera import ZWOCamera
from services.config import Config

INFO = {'Name': 'ZWO ASI676MC', 'MaxWidth': 3552, 'MaxHeight': 3552, 'PixelSize': 2.0}


@pytest.fixture
def qt_app():
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        pytest.skip("PySide6 not installed")
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(camera_connection.time, 'sleep', lambda _s: None)
    connection = CameraConnection(logger=lambda _m: None)
    connection.asi = MagicMock()
    connection._log_invalid_id_diagnostics = lambda _i: None
    connection._usb_disable_enable_func = None
    return connection


def _controller(tmp_path, auto_recovery=True):
    from ui.controllers.camera_controller import CameraControllerQt
    config = Config(str(tmp_path / "config.json"))
    config.set("camera_source", "zwo")
    config.set("camera_auto_recovery", auto_recovery)
    main_window = MagicMock()
    main_window.config = config
    ctrl = CameraControllerQt(main_window)
    ctrl._usb_reset.run_async = MagicMock()
    return ctrl


class TestWording:
    @pytest.mark.parametrize("raw,expected", [
        ("Invalid ID", "would not open"),
        ("Camera removed", "unplugged or lost power"),
        ("Invalid size", "refused its frame size"),
        ("General error", "USB power"),
    ])
    def test_known_sdk_errors_are_explained_and_keep_the_sdk_text(self, raw, expected):
        text = failure_text.describe_connect_failure(Exception(raw))
        assert expected in text
        assert raw in text

    def test_a_timeout_points_at_the_usb_connection(self):
        text = failure_text.describe_connect_failure(
            SDKTimeoutError("ZWO SDK call timed out after 20s"))
        assert "did not answer" in text and "replug" in text
        assert "timed out after 20s" in text

    def test_an_unknown_error_is_passed_through(self):
        assert failure_text.describe_connect_failure(ValueError("boom")).endswith("boom")


class TestConnectionRecordsTheReason:
    def test_open_failure(self, conn):
        conn.asi.Camera.side_effect = Exception("Invalid ID")
        assert conn.connect(0, expected_camera_name='ZWO ASI676MC') is False
        assert "would not open" in conn.last_error
        assert "Invalid ID" in conn.last_error

    def test_wrong_camera_at_the_index(self, conn):
        conn.asi.Camera.return_value.get_camera_property.return_value = dict(
            INFO, Name='ZWO ASI290MM')
        assert conn.connect(1, expected_camera_name='ZWO ASI676MC') is False
        assert "ZWO ASI290MM" in conn.last_error and "ZWO ASI676MC" in conn.last_error

    def test_sdk_that_will_not_load(self, conn):
        conn.asi = None
        conn.initialize_sdk = lambda: False
        assert conn.connect(0) is False
        assert conn.last_error == failure_text.SDK_INIT_FAILED

    def test_a_later_attempt_starts_clean(self, conn):
        conn.last_error = "old reason"
        conn.asi.Camera.side_effect = Exception("Camera removed")
        conn.connect(0)
        assert "old reason" not in conn.last_error

    def test_missing_camera_on_reconnect(self):
        connection = MagicMock()
        connection.auto_recovery_enabled = False
        connection.camera_name = 'ZWO ASI676MC'
        connection.camera_serial = None
        connection.detect_cameras.return_value = []
        assert camera_reconnect.reconnect_safe(connection, settings={}) is False
        assert connection.last_error == failure_text.NO_CAMERAS

    def test_the_session_exposes_it(self):
        cam = ZWOCamera()
        cam._connection.last_error = "why"
        assert cam.last_connect_error == "why"


def test_no_camera_selected_on_a_multi_camera_rig_is_a_setup_error(tmp_path, monkeypatch):
    from services.camera import camera_index_resolver
    monkeypatch.setattr(camera_index_resolver, '_list_camera_names',
                        lambda _p: [(0, 'ZWO ASI290MM'), (1, 'ZWO ASI676MC')])
    with pytest.raises(CameraSetupError):
        resolve_camera_index(Config(str(tmp_path / "c.json")), '', '', 0)


class TestController:
    def test_the_reason_reaches_the_error_signal(self, qt_app, tmp_path, monkeypatch):
        from services.camera.session_params import read_capture_params
        from ui.controllers import camera_controller
        ctrl = _controller(tmp_path)
        cam = MagicMock()
        cam.connect_camera.return_value = False
        cam.last_connect_error = "The camera did not answer"
        monkeypatch.setattr(camera_controller, 'build_session', lambda *a, **k: cam)
        ctrl._resolve_camera_index = lambda *a: 0
        errors = []
        ctrl.error.connect(errors.append)
        ctrl._start_capture_worker(read_capture_params(ctrl.config, True))
        qt_app.processEvents()
        assert errors == ["The camera did not answer"]
        ctrl._cancel_auto_recovery_timer()

    def test_a_setup_error_is_not_retried(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path)
        ctrl._start_needs_user = True
        ctrl._on_capture_start_done(False, "No camera selected and 2 cameras present")
        assert ctrl._auto_recovery_timer is None

    def test_stop_cancels_a_pending_retry(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path)
        ctrl._on_capture_start_done(False, "Invalid ID")
        assert ctrl._auto_recovery_timer is not None
        ctrl.stop_capture()
        assert ctrl._auto_recovery_timer is None
        assert ctrl._user_requested_stop is True

    def test_stop_with_nothing_pending_changes_nothing(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path)
        ctrl.stop_capture()
        assert ctrl._user_requested_stop is False


class TestWindowState:
    """Issue #211: the window kept showing a capture in progress with no camera."""

    def test_start_state_follows_the_start(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path)
        assert ctrl.start_state is None
        ctrl._capture_starting = True
        assert ctrl.start_state == 'connecting'
        ctrl._on_capture_start_done(False, "Invalid ID")
        assert ctrl.start_state == 'start_retry'
        ctrl.stop_capture()
        assert ctrl.start_state is None

    def test_a_start_that_will_not_be_retried_ends_the_capture_state(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path, auto_recovery=False)
        stopped = []
        ctrl.capture_stopped.connect(lambda: stopped.append(True))
        ctrl._on_capture_start_done(False, "Invalid ID")
        assert stopped == [True]
        assert ctrl.start_state is None

    def test_a_setup_error_ends_the_capture_state(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path)
        stopped = []
        ctrl.capture_stopped.connect(lambda: stopped.append(True))
        ctrl._start_needs_user = True
        ctrl._on_capture_start_done(False, "No camera selected and 2 cameras present")
        assert stopped == [True]

    def test_a_retried_start_keeps_the_capture_state(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path)
        stopped = []
        ctrl.capture_stopped.connect(lambda: stopped.append(True))
        ctrl._on_capture_start_done(False, "Invalid ID")
        assert stopped == []
        ctrl._cancel_auto_recovery_timer()

    def test_the_failure_is_remembered_until_a_start_works(self, qt_app, tmp_path):
        ctrl = _controller(tmp_path)
        ctrl._on_capture_start_done(False, "Invalid ID")
        ctrl._cancel_auto_recovery_timer()
        assert ctrl.last_start_error == "Invalid ID"
        ctrl.zwo_camera = MagicMock()
        ctrl._on_capture_start_done(True, "")
        assert ctrl.last_start_error == ''

    @pytest.mark.parametrize("mode, failed, expected", [
        ("camera", "Invalid ID", "Camera not connected"),
        ("camera", "", None),
        ("watch", "Invalid ID", None),
    ])
    def test_idle_pill_stops_claiming_a_connection(self, tmp_path, mode, failed, expected):
        from types import SimpleNamespace
        from ui.main_window.alpaca_camera import _AlpacaCameraMixin
        config = Config(str(tmp_path / "config.json"))
        config.set("camera_source", "zwo")
        config.set("capture_mode", mode)
        window = _AlpacaCameraMixin()
        window.config = config
        window.camera_controller = SimpleNamespace(last_start_error=failed)
        assert window._camera_idle_label() == expected
