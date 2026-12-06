"""
Pytest configuration and fixtures
"""
import pytest
import os
import sys
import tempfile
import shutil

from services import app_config

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# Qt needs a platform plugin before the first QApplication, and CI is headless
# on every runner. Set here rather than per-file so any test that reaches Qt
# indirectly still works — including on a developer's own headless Linux box,
# where the previous per-file setdefault calls left the rest of the suite
# aborting at import. setdefault, so a real display still wins locally.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_IS_WINDOWS = sys.platform == "win32"


def pytest_collection_modifyitems(config, items):
    """Skip `requires_windows` tests off Windows.

    The marker exists so these are selectable (`-m requires_windows`), which an
    inline skipif is not; skipping here keeps one pytest command line working
    unchanged on all three CI runners.
    """
    if _IS_WINDOWS:
        return
    skip = pytest.mark.skip(reason="Windows-only behaviour")
    for item in items:
        if "requires_windows" in item.keywords:
            item.add_marker(skip)


# Every construction of the real PostHog client, with the stack that made it.
# The real client sends whatever it queues from a background thread and again
# at exit, so building one in a test is enough to put CI events in the app's
# analytics (2026-11-10 to 11-30). Armed at conftest import, before any test
# module is collected, so an import-time construction is caught too.
_REAL_POSTHOG_CLIENTS = []


def _arm_real_posthog_client_tripwire():
    import traceback

    from posthog.client import Client

    def _refuse(self, *args, **kwargs):
        _REAL_POSTHOG_CLIENTS.append("".join(traceback.format_stack(limit=12)))
        raise RuntimeError(
            "A test constructed the real PostHog client; analytics are "
            "replaced by the `analytics_client` fixture in tests/conftest.py")

    Client.__init__ = _refuse


_arm_real_posthog_client_tripwire()


class FakeAnalyticsClient:
    """Stands in for ``posthog.Posthog``: records instead of sending."""

    def __init__(self):
        self.disabled = False
        self.captured = []
        self.person_updates = []

    def capture(self, distinct_id=None, event=None, properties=None, **kwargs):
        self.captured.append({'distinct_id': distinct_id, 'event': event,
                              'properties': dict(properties or {})})

    def capture_exception(self, exception, **kwargs):
        self.captured.append({'distinct_id': kwargs.get('distinct_id'),
                              'event': '$exception', 'exception': exception})

    def set(self, distinct_id=None, properties=None, **kwargs):
        self.person_updates.append(('set', distinct_id, dict(properties or {})))

    def set_once(self, distinct_id=None, properties=None, **kwargs):
        self.person_updates.append(('set_once', distinct_id, dict(properties or {})))

    def flush(self, *args, **kwargs):
        pass

    def shutdown(self, *args, **kwargs):
        pass


def _install_fake_analytics(monkeypatch, *, enabled):
    from services import posthog_service
    fake = FakeAnalyticsClient()
    monkeypatch.setattr(posthog_service, "_build_client", lambda: fake)
    monkeypatch.setattr(posthog_service, "_client", None)
    monkeypatch.setattr(posthog_service, "_opted_out", not enabled)
    # get_distinct_id() would otherwise mint one into the developer's real
    # config.json on first use.
    monkeypatch.setattr(posthog_service, "_distinct_id", "test-install-id")
    return fake


@pytest.fixture(autouse=True)
def _analytics_disabled(monkeypatch):
    """No test sends or queues an analytics event.

    Analytics read as opted out, so ``capture_event`` / ``capture_error`` and
    the log forwarder return before reaching a client, and the client factory
    hands back a recorder in case anything asks for one regardless. A test of
    the helpers themselves opts in with the ``analytics_client`` fixture.
    """
    _install_fake_analytics(monkeypatch, enabled=False)
    del _REAL_POSTHOG_CLIENTS[:]
    yield
    if _REAL_POSTHOG_CLIENTS:
        stacks = "\n".join(_REAL_POSTHOG_CLIENTS)
        del _REAL_POSTHOG_CLIENTS[:]
        pytest.fail("The real PostHog client was constructed during this test:\n"
                    + stacks, pytrace=False)


@pytest.fixture
def analytics_client(monkeypatch):
    """Analytics switched on for this test, delivered to a recorder.

    Returns the ``FakeAnalyticsClient`` that ``posthog_service.get_client()``
    builds, so a test can assert on what the helpers would have sent.
    """
    return _install_fake_analytics(monkeypatch, enabled=True)


@pytest.fixture(autouse=True)
def _app_logger_reaches_caplog():
    """Let ``caplog`` see ``app_logger``'s records.

    ``services/logger.py`` sets ``propagate = False`` on the app's stdlib
    logger so the running app never writes a line twice, but pytest's
    ``caplog`` handler sits on the root logger, so without this every
    ``caplog`` assertion on an ``app_logger`` line reads an empty log.
    """
    import logging
    from services.app_config import APP_NAME
    app_log = logging.getLogger(APP_NAME)
    previous = app_log.propagate
    app_log.propagate = True
    yield
    app_log.propagate = previous


@pytest.fixture(autouse=True, scope="session")
def _allsky_catalogue_epoch_pinned():
    """Precess the star catalogues to one fixed date, not to today.

    ``services.allsky.catalogs`` precesses each catalogue to the moment it is
    loaded, which is right for the app and made the synthetic skies in
    ``tests/allsky_synth.py`` move with the calendar: a star on the edge of
    the sky circle drops in or out, the seeded jitter after it shifts, and a
    seed chosen for one outcome gives another.
    ``test_coherence_rejection_is_logged_once`` passed until 2026-11-29,
    failed from the 30th and would have passed again around 12 December, on
    every branch at once. The pinned date is the synthetic nights' own
    (``allsky_synth.T0``).
    """
    from datetime import datetime

    from services.allsky import catalogs

    class _PinnedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 23, 4, 0, 0, tzinfo=tz)

    real = catalogs.datetime
    catalogs.datetime = _PinnedDatetime
    try:
        yield
    finally:
        catalogs.datetime = real


@pytest.fixture(autouse=True)
def _allsky_buffer_dumps_in_tmp(tmp_path_factory, monkeypatch):
    """Keep calibration buffer dumps out of the developer's real app-data.

    The calibration service writes its buffer to ``<app-data>/allsky/`` when
    basin escapes are exhausted (services/allsky/buffer_dump.py), and several
    test files drive it there. A dump left behind by a test run would be the
    one the next diagnostics bundle ships. The directory is created only if
    a test actually dumps.
    """
    holder = []

    def _dump_dir(create=True):
        if not holder:
            holder.append(str(tmp_path_factory.mktemp("allsky_dumps")))
        return holder[0]

    monkeypatch.setattr(app_config, "get_allsky_buffer_dir", _dump_dir)


@pytest.fixture(autouse=True)
def _imaging_conditions_isolated(tmp_path_factory, monkeypatch):
    """A fresh imaging-conditions feed and store per test, with the learned
    star baseline kept out of the developer's real app-data: every pipeline
    test that processes a frame feeds the process-wide singleton."""
    from services.imaging_conditions import (
        conditions_history, reset_conditions_store, reset_imaging_conditions_feed,
        session_state, star_baseline)
    from services.imaging_conditions.nina_checkin import reset_nina_checkins
    holder = []
    events_dir = []

    def _events_path():
        if not events_dir:
            events_dir.append(str(tmp_path_factory.mktemp("imaging_conditions_events")))
        return os.path.join(events_dir[0], "events.json")

    def _path():
        if not holder:
            holder.append(str(tmp_path_factory.mktemp("imaging_conditions") / "star_baseline.json"))
        return holder[0]

    monkeypatch.setattr(star_baseline, "default_baseline_path", _path)
    monkeypatch.setattr(conditions_history, "default_events_path", _events_path)
    monkeypatch.setattr(session_state, "default_state_path",
                        lambda: os.path.join(os.path.dirname(_events_path()),
                                             "session_state.json"))
    reset_imaging_conditions_feed()
    reset_conditions_store()
    conditions_history.reset_conditions_history()
    reset_nina_checkins()
    yield
    reset_imaging_conditions_feed()
    reset_conditions_store()
    conditions_history.reset_conditions_history()
    reset_nina_checkins()


@pytest.fixture
def temp_dir():
    """Create a temporary directory for test files"""
    temp_path = tempfile.mkdtemp(prefix="asiwd_test_")
    yield temp_path
    # Cleanup after test
    if os.path.exists(temp_path):
        shutil.rmtree(temp_path)


@pytest.fixture
def temp_config(temp_dir):
    """Create a temporary config file"""
    config_path = os.path.join(temp_dir, "config.json")
    return config_path


@pytest.fixture
def sample_image():
    """Create a sample test image"""
    from PIL import Image
    img = Image.new('RGB', (640, 480), color=(100, 100, 100))
    return img


@pytest.fixture
def sample_metadata():
    """Sample camera metadata for testing"""
    return {
        'camera': 'ASI294MC Pro',
        'exposure': '5.0s',
        'gain': '200',
        'temperature': '-10.5°C',
        'resolution': '4144x2822',
        'filename': 'test_image.fit',
        'session': 'TestSession',
        'datetime': '2025-12-30 15:30:00'
    }


@pytest.fixture
def mock_camera_info():
    """Mock camera info structure"""
    return {
        'Name': 'ZWO ASI294MC Pro',
        'CameraID': 0,
        'MaxHeight': 2822,
        'MaxWidth': 4144,
        'IsColorCam': True,
        'BayerPattern': 'RGGB',
        'SupportedBins': [1, 2, 3, 4],
        'SupportedVideoFormat': [0, 1, 2],
        'PixelSize': 4.63,
        'MechanicalShutter': False,
        'ST4Port': True,
        'IsCoolerCam': True,
        'IsUSB3Host': True,
        'IsUSB3Camera': True,
        'ElecPerADU': 0.399,
        'BitDepth': 14
    }


# Mark slow tests
def pytest_configure(config):
    config.addinivalue_line(
        "markers", "slow: marks tests as slow (deselect with '-m \"not slow\"')"
    )
    config.addinivalue_line(
        "markers", "requires_camera: marks tests that need a physical camera"
    )
    config.addinivalue_line(
        "markers", "requires_network: marks tests that need network access"
    )
