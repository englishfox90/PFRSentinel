"""
PostHog analytics service for PFR Sentinel.
Provides observability and usage tracking.

Each installation gets a random anonymous UUID stored in config.
No personal data is collected — just a stable ID to correlate events.
Users can opt out via Settings > System > "Send anonymous usage data".
"""
import threading
import traceback
import uuid
from posthog import Posthog
from .config import Config
from .logger import app_logger

# Shared across analytics events and log forwarding (see posthog_logs.py).
PROJECT_API_KEY = 'phc_yZQPicEvLtuwo4ws6uMCX2RuLc23fsJVbrh7PdSBggyt'
POSTHOG_HOST = 'https://us.i.posthog.com'

_client = None
_client_lock = threading.Lock()
_distinct_id = None
_opted_out = None


def _build_client():
    """Construct the real PostHog client. Called once, on first use.

    Deferred rather than done at import: constructing it installs exception
    autocapture hooks and starts a sender that flushes at exit, so importing
    this module (as tests and tools do) must not be enough to send anything.
    """
    client = Posthog(
        project_api_key=PROJECT_API_KEY,
        host=POSTHOG_HOST,
        enable_exception_autocapture=True,
    )

    # The SDK generates a new uuid4() for each autocaptured exception when no
    # distinct_id is set, which creates orphan persons in PostHog.
    original_capture_exception = client.capture_exception

    def _capture_exception_with_install_id(exception, **kwargs):
        if kwargs.get('distinct_id') is None:
            kwargs['distinct_id'] = get_distinct_id()
        return original_capture_exception(exception, **kwargs)

    client.capture_exception = _capture_exception_with_install_id
    return client


def get_client():
    """The process-wide PostHog client, built on first use with the opt-out
    applied (so autocapture stays off for an opted-out install)."""
    global _client
    with _client_lock:
        if _client is None:
            client = _build_client()
            client.disabled = not is_enabled()
            _client = client
        return _client


def is_enabled():
    """Check if analytics is enabled (user has not opted out)."""
    global _opted_out
    if _opted_out is None:
        config = Config()
        config.load()
        _opted_out = not config.get('analytics_enabled', True)
    return not _opted_out


def set_enabled(enabled: bool):
    """Update the opt-out state. Called when the user toggles the setting."""
    global _opted_out
    _opted_out = not enabled
    if _client is not None:
        _client.disabled = not enabled


def get_distinct_id():
    """Return a stable anonymous ID for this installation, creating one if needed."""
    global _distinct_id
    if _distinct_id:
        return _distinct_id
    config = Config()
    config.load()
    _distinct_id = config.get('posthog_distinct_id')
    if not _distinct_id:
        _distinct_id = str(uuid.uuid4())
        config.set('posthog_distinct_id', _distinct_id)
        config.save()
    return _distinct_id


def capture_event(event: str, properties: dict = None):
    """Send an analytics event. Silently swallows errors to never affect the app."""
    if not is_enabled():
        return
    try:
        get_client().capture(
            distinct_id=get_distinct_id(),
            event=event,
            properties=properties or {},
        )
    except Exception:
        app_logger.debug(f"PostHog event '{event}' failed (non-critical)")


def capture_error(exception: Exception, context: str = None):
    """Capture a caught exception with stack trace and optional context."""
    if not is_enabled():
        return
    try:
        props = {
            'error_type': type(exception).__name__,
            'error_message': str(exception),
            'stack_trace': traceback.format_exc(),
        }
        if context:
            props['context'] = context
        capture_event('error_captured', props)
    except Exception:
        pass
