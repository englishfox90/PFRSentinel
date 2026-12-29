"""AI pre-labeller on Claude Haiku: request shape, reply handling, credential failures."""
import json
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from ml import ai_labeler
from ml.ai_worker import AiLabelWorker
from services.fits_writer import write_fits


class _FakeMessages:
    def __init__(self, reply_text="", stop_reason="end_turn", error=None):
        self.calls = []
        self.reply_text = reply_text
        self.stop_reason = stop_reason
        self.error = error

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            usage=SimpleNamespace(input_tokens=600, output_tokens=200,
                                  cache_creation_input_tokens=0, cache_read_input_tokens=0),
            content=[SimpleNamespace(type="thinking", thinking=""),
                     SimpleNamespace(type="text", text=self.reply_text)])


class _FakeClient:
    def __init__(self, messages):
        self.messages = messages

    def with_options(self, **_):
        return self


GOOD_REPLY = json.dumps({
    "roof_open": True, "roof_confidence": 0.93, "sky_condition": "Partly Cloudy",
    "clouds_visible": True, "sky_confidence": 1.7, "reasoning": "Stars with a cloud bank.",
})


@pytest.fixture
def lum_fits(tmp_path):
    path = tmp_path / "lum_20261201_010101.fits"
    rng = np.random.default_rng(1)
    write_fits(str(path), rng.random((256, 256)).astype(np.float32))
    return path


@pytest.fixture
def fake(monkeypatch):
    def install(**kwargs):
        messages = _FakeMessages(**kwargs)
        monkeypatch.setattr(ai_labeler, "_get_client", lambda: _FakeClient(messages))
        return messages
    monkeypatch.delenv(ai_labeler.MODEL_ENV, raising=False)
    monkeypatch.setenv(ai_labeler.BACKEND_ENV, "api")
    return install


def test_request_uses_haiku_an_enforced_schema_and_the_image(fake, lum_fits):
    messages = fake(reply_text=GOOD_REPLY)

    ai_labeler.label_lum_frame(lum_fits)

    call = messages.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["additionalProperties"] is False
    assert set(fmt["schema"]["required"]) == set(fmt["schema"]["properties"])
    assert call["output_config"]["effort"] == "low"
    image = call["messages"][0]["content"][0]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/jpeg"
    assert image["source"]["data"]


def test_model_can_be_overridden_by_environment_or_argument(fake, lum_fits, monkeypatch):
    messages = fake(reply_text=GOOD_REPLY)
    monkeypatch.setenv(ai_labeler.MODEL_ENV, "claude-sonnet-5-5")
    ai_labeler.label_lum_frame(lum_fits)
    ai_labeler.label_lum_frame(lum_fits, model="claude-opus-5-5")

    assert [c["model"] for c in messages.calls] == ["claude-sonnet-5-5", "claude-opus-5-5"]


def test_reply_is_parsed_clamped_and_stamped_with_the_model(fake, lum_fits):
    fake(reply_text=GOOD_REPLY)

    result = ai_labeler.label_lum_frame(lum_fits)

    assert result["roof_open"] is True
    assert result["sky_condition"] == "Partly Cloudy"
    assert result["sky_confidence"] == 1.0
    assert result["model"] == "claude-haiku-5-5"
    # 600 in at $0.10/MTok + 200 out at $0.50/MTok
    assert result["usage"]["cost_usd"] == pytest.approx(0.00016)
    assert result["backend"] == "api"


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_unfinished_reply_raises_instead_of_storing_a_guess(fake, lum_fits, stop_reason):
    fake(reply_text="", stop_reason=stop_reason)

    with pytest.raises(RuntimeError):
        ai_labeler.label_lum_frame(lum_fits)


def test_missing_credentials_are_recognised():
    error = TypeError("Could not resolve authentication method. Expected one of api_key")
    assert ai_labeler.is_credentials_error(error)
    assert not ai_labeler.is_credentials_error(ValueError("No JSON object"))


@pytest.fixture
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    QCoreApplication.processEvents()


def test_worker_stops_the_batch_on_a_credentials_error(qapp, tmp_path, monkeypatch):
    calls = []

    def no_credentials(*args, **kwargs):
        calls.append(1)
        raise TypeError("Could not resolve authentication method.")

    monkeypatch.setattr("ml.ai_worker.label_lum_frame", no_credentials)
    cal = tmp_path / "calibration_20261201_010101.json"
    cal.write_text("{}")
    jobs = [{'cal_path': str(cal), 'lum_path': 'x.fits', 'timestamp': f"t{i}"} for i in range(50)]
    results = []
    worker = AiLabelWorker(jobs, workers=1)
    worker.completed.connect(lambda *a: results.append(a))
    worker.start()
    worker.wait(10_000)
    QCoreApplication.processEvents()

    labelled, failed, error = results[0]
    assert labelled == 0
    assert len(calls) < len(jobs)
    assert "ant auth login" in error
    worker.deleteLater()
