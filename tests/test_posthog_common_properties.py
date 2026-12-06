"""Every analytics event names the build and OS (issue #191): the memory
errors in PostHog carried neither, so they could not be tied to a release."""
import sys

import services.posthog_service as ps


def test_every_event_carries_version_and_os(monkeypatch):
    sent = []
    monkeypatch.setattr(ps, 'is_enabled', lambda: True)
    monkeypatch.setattr(ps, 'get_distinct_id', lambda: 'id')
    monkeypatch.setattr(ps.posthog, 'capture', lambda **kw: sent.append(kw))
    ps.capture_event('thing_happened', {'n': 1})
    ps.capture_event('error_captured', {'os': 'override'})
    from version import __version__
    assert sent[0]['properties'] == {'app_version': __version__, 'os': sys.platform, 'n': 1}
    assert sent[1]['properties']['os'] == 'override'


def test_nothing_sent_when_disabled(monkeypatch):
    monkeypatch.setattr(ps, 'is_enabled', lambda: False)
    monkeypatch.setattr(ps.posthog, 'capture', lambda **kw: (_ for _ in ()).throw(AssertionError))
    ps.capture_event('thing_happened')


def test_the_suite_never_reaches_the_real_client(_no_real_analytics):
    """The conftest guard: analytics reads as off and the SDK is stubbed, so
    the controller paths that send events (capture stop, camera errors,
    uploads) send nothing from a test run."""
    assert ps.is_enabled() is False
    assert ps.posthog.disabled is True
    ps.capture_event('capture_stopped', {'mode': 'camera'})
    ps.capture_error(RuntimeError('boom'), context='camera_start')
    assert _no_real_analytics == []
    assert ps.get_distinct_id() == 'test-distinct-id'
