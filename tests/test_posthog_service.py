"""
Tests for services/posthog_service.py, and the suite-wide guarantee that no
test sends or queues a real analytics event (CI runs reached the app's
PostHog project from 2026-11-10 to 11-30).
"""
import subprocess
import sys
import textwrap
from pathlib import Path

import posthog
import pytest

from services import posthog_service

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestSuiteNeverReachesTheRealClient:
    def test_importing_the_service_constructs_no_client(self):
        """The client is built on first use, not at import: importing the
        module (every test that reaches a controller does) sends nothing."""
        script = textwrap.dedent("""
            import posthog.client
            built = []
            real_init = posthog.client.Client.__init__
            def counting_init(self, *a, **k):
                built.append(1)
                real_init(self, *a, **k)
            posthog.client.Client.__init__ = counting_init
            import services.posthog_service as svc
            assert svc._client is None, "client cached at import"
            print(len(built))
        """)
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=PROJECT_ROOT,
            capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "0"

    def test_constructing_the_real_client_is_refused(self):
        from tests import conftest
        with pytest.raises(RuntimeError, match="real PostHog client"):
            posthog.Posthog("phc_test", host="https://example.invalid")
        assert len(conftest._REAL_POSTHOG_CLIENTS) == 1
        del conftest._REAL_POSTHOG_CLIENTS[:]

    def test_get_client_returns_the_recorder_not_a_real_client(self):
        client = posthog_service.get_client()
        assert not isinstance(client, posthog.Client)
        assert type(client).__name__ == "FakeAnalyticsClient"

    def test_helpers_are_silent_by_default(self):
        posthog_service.capture_event("test_event", {"a": 1})
        posthog_service.capture_error(ValueError("boom"), context="test")
        assert posthog_service.is_enabled() is False
        assert posthog_service._client is None
        assert posthog_service.get_client().captured == []

    def test_default_never_reads_or_writes_the_real_config(self, monkeypatch):
        def refuse(*a, **k):
            raise AssertionError("posthog_service touched the real config")
        monkeypatch.setattr(posthog_service, "Config", refuse)
        posthog_service.capture_event("test_event")
        assert posthog_service.is_enabled() is False
        assert posthog_service.get_distinct_id() == "test-install-id"


class TestHelpersWhenOptedIn:
    def test_capture_event_sends_with_the_install_id(self, analytics_client):
        posthog_service.capture_event("image_processed", {"mode": "watch"})
        assert analytics_client.captured == [{
            'distinct_id': 'test-install-id', 'event': 'image_processed',
            'properties': {'mode': 'watch'}}]

    def test_capture_event_defaults_properties_to_empty(self, analytics_client):
        posthog_service.capture_event("app_started")
        assert analytics_client.captured[0]['properties'] == {}

    def test_capture_error_carries_type_message_and_context(self, analytics_client):
        try:
            raise ValueError("bad frame")
        except ValueError as exc:
            posthog_service.capture_error(exc, context="watcher")
        [sent] = analytics_client.captured
        assert sent['event'] == 'error_captured'
        props = sent['properties']
        assert props['error_type'] == 'ValueError'
        assert props['error_message'] == 'bad frame'
        assert props['context'] == 'watcher'
        assert 'ValueError: bad frame' in props['stack_trace']

    def test_opting_out_stops_events_and_disables_the_client(self, analytics_client):
        posthog_service.get_client()
        posthog_service.set_enabled(False)
        posthog_service.capture_event("camera_disconnected")
        assert analytics_client.captured == []
        assert analytics_client.disabled is True
        posthog_service.set_enabled(True)
        assert analytics_client.disabled is False

    def test_client_is_built_once_with_the_opt_out_applied(self, analytics_client, monkeypatch):
        builds = []
        monkeypatch.setattr(posthog_service, "_build_client",
                            lambda: builds.append(1) or analytics_client)
        posthog_service.set_enabled(False)
        assert posthog_service.get_client() is analytics_client
        assert posthog_service.get_client() is analytics_client
        assert builds == [1]
        assert analytics_client.disabled is True

    def test_a_failing_client_never_raises(self, analytics_client, monkeypatch):
        def boom(**kwargs):
            raise ConnectionError("offline")
        monkeypatch.setattr(analytics_client, "capture", boom)
        posthog_service.capture_event("capture_stopped")
