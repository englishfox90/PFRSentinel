"""`RoofDinoClassifier` — preprocessing, the RoofPrediction contract, and the
ML service preferring the v2 model over v1."""
from pathlib import Path

import numpy as np
import pytest

from ml.roof_classifier import RoofPrediction
from ml.roof_classifier_dino import INPUT_SIZE, RoofDinoClassifier

ROOF_V2 = Path(__file__).parent.parent / "ml" / "models" / "roof_classifier_v2.onnx"


class _Input:
    name = "image"


class _FakeSession:
    def __init__(self, logit):
        self.logit = logit
        self.fed = None

    def get_inputs(self):
        return [_Input()]

    def run(self, _outputs, feed):
        self.fed = feed["image"]
        return [np.array([self.logit], dtype=np.float32)]


def test_preprocess_is_the_256_px_stretched_plane():
    rng = np.random.default_rng(1)
    frame = rng.normal(1000, 200, size=(1080, 1920)).astype(np.float32)
    x = RoofDinoClassifier.preprocess_image(frame)
    assert x.shape == (1, 1, INPUT_SIZE, INPUT_SIZE)
    assert x.dtype == np.float32
    assert x.min() >= 0.0 and x.max() <= 1.0
    assert np.isclose(np.percentile(x, 1), 0.0, atol=0.01)
    assert np.isclose(np.percentile(x, 99), 1.0, atol=0.01)


def test_preprocess_reads_rgb_and_never_writes_the_frame():
    frame = np.random.default_rng(2).integers(0, 255, (300, 300, 3)).astype(np.uint8)
    before = frame.copy()
    assert RoofDinoClassifier.preprocess_image(frame).shape == (1, 1, INPUT_SIZE, INPUT_SIZE)
    np.testing.assert_array_equal(frame, before)


def test_flat_frame_does_not_divide_by_zero():
    x = RoofDinoClassifier.preprocess_image(np.full((256, 256), 7.0, np.float32))
    assert np.isfinite(x).all()


@pytest.mark.parametrize("logit, is_open, conf", [(3.0, True, 0.9526), (-2.0, False, 0.8808), (0.0, False, 0.5)])
def test_predict_maps_logit_to_roof_prediction(logit, is_open, conf):
    session = _FakeSession(logit)
    result = RoofDinoClassifier(session).predict(np.zeros((64, 64), np.float32), {"hour": 3})
    assert isinstance(result, RoofPrediction)
    assert result.roof_open is is_open
    assert result.confidence == pytest.approx(conf, abs=1e-4)
    assert result.raw_logit == pytest.approx(logit)
    assert session.fed.shape == (1, 1, INPUT_SIZE, INPUT_SIZE)


def test_huge_logit_does_not_overflow():
    result = RoofDinoClassifier(_FakeSession(-1e6)).predict(np.zeros((8, 8), np.float32))
    assert result.roof_open is False
    assert result.confidence == pytest.approx(1.0)


def test_ml_service_prefers_v2(monkeypatch):
    from services import ml_service as svc_mod
    loaded = []
    monkeypatch.setattr(RoofDinoClassifier, "load", classmethod(lambda cls, p: loaded.append(p) or cls(_FakeSession(1.0))))
    monkeypatch.setattr(Path, "exists", lambda self: self.name == "roof_classifier_v2.onnx" or Path.is_file(self))
    service = svc_mod.MLService.__new__(svc_mod.MLService)
    service._roof_classifier = None
    service._roof_error = None
    assert service._init_roof_classifier()
    assert isinstance(service._roof_classifier, RoofDinoClassifier)
    assert loaded and loaded[0].endswith("roof_classifier_v2.onnx")


@pytest.mark.requires_ml_models
def test_real_v2_model_runs():
    if not ROOF_V2.exists():
        pytest.skip("roof_classifier_v2.onnx not present")
    clf = RoofDinoClassifier.load(ROOF_V2)
    rng = np.random.default_rng(3)
    result = clf.predict(rng.normal(100, 15, (512, 512)).astype(np.float32))
    assert 0.5 <= result.confidence <= 1.0
    assert np.isfinite(result.raw_logit)
