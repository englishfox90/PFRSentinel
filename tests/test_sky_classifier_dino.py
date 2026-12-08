"""`SkyDinoClassifier` — sky v2 reads the roof v2 model's DINOv2 features: output
mapping to `SkyPrediction`, `ml_service` pairing it only with a roof model that
exports features and feeding it that frame's features, and the labelling tool."""
from pathlib import Path

import numpy as np
import pytest

from ml.roof_classifier import RoofPrediction
from ml.roof_classifier_dino import RoofDinoClassifier
from ml.sky_classifier import SkyPrediction
from ml.sky_classifier_dino import FEATURES, SkyDinoClassifier

MODELS = Path(__file__).parent.parent / "ml" / "models"


class _Out:
    def __init__(self, name):
        self.name = name


class _RoofSession:
    """Roof v2 stand-in: logit plus features, or the logit alone (a pre-2026-12-08 file)."""

    def __init__(self, logit=2.0, with_features=True):
        self.logit = logit
        self.with_features = with_features

    def get_inputs(self):
        return [_Out("image")]

    def get_outputs(self):
        return [_Out("logit")] + ([_Out("features")] if self.with_features else [])

    def run(self, _outputs, feed):
        logit = np.array([self.logit], np.float32)
        if not self.with_features:
            return [logit]
        return [logit, np.full((1, FEATURES), 0.25, np.float32)]


class _SkySession:
    def __init__(self, sky=(0.0, 3.0, 0.0), stars=-2.0, density=0.4, moon=1.5):
        self.out = [np.array([sky], np.float32), np.array([[stars]], np.float32),
                    np.array([[density]], np.float32), np.array([[moon]], np.float32)]
        self.fed = None

    def run(self, _outputs, feed):
        self.fed = feed["features"]
        return self.out


def test_outputs_map_to_sky_prediction():
    session = _SkySession()
    result = SkyDinoClassifier(session).predict(np.zeros(FEATURES, np.float32))
    assert isinstance(result, SkyPrediction)
    assert result.sky_condition == "Partly Cloudy"
    assert sum(result.sky_probabilities.values()) == pytest.approx(1.0)
    assert result.sky_confidence == pytest.approx(max(result.sky_probabilities.values()))
    assert result.stars_visible is False and result.stars_confidence == pytest.approx(0.8808, abs=1e-4)
    assert result.star_density == pytest.approx(0.4)
    assert result.moon_visible is True and result.moon_confidence == pytest.approx(0.8176, abs=1e-4)
    assert session.fed.shape == (1, FEATURES) and session.fed.dtype == np.float32


def test_roof_prediction_carries_features_only_when_exported():
    frame = np.zeros((64, 64), np.float32)
    with_f = RoofDinoClassifier(_RoofSession()).predict(frame)
    without = RoofDinoClassifier(_RoofSession(with_features=False)).predict(frame)
    assert with_f.features.shape == (FEATURES,)
    assert without.features is None
    assert "features" not in with_f.to_dict()
    assert RoofPrediction(True, 0.9, 2.0).features is None


def test_roof_predict_from_fits(tmp_path):
    from astropy.io import fits
    path = tmp_path / "lum.fits"
    fits.PrimaryHDU(np.random.default_rng(0).random((40, 60)).astype(np.float32)).writeto(path)
    assert RoofDinoClassifier(_RoofSession(logit=-3.0)).predict_from_fits(path).roof_open is False


def _service(roof_session, sky_v2_present=True, monkeypatch=None):
    from services.ml_service import MLService
    # A private instance through the real __init__, so the app's singleton is untouched.
    service = object.__new__(MLService)
    service._initialized = False
    MLService.__init__(service)
    service._roof_classifier = RoofDinoClassifier(roof_session)
    sky_session = _SkySession()
    monkeypatch.setattr(SkyDinoClassifier, "load", classmethod(lambda cls, p: cls(sky_session)))
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: sky_v2_present if self.name == "sky_classifier_v2.onnx"
                        else real_exists(self))
    return service, sky_session


def test_ml_service_loads_sky_v2_with_a_feature_exporting_roof(monkeypatch):
    service, _ = _service(_RoofSession(), monkeypatch=monkeypatch)
    assert service._init_sky_classifier()
    assert isinstance(service._sky_classifier, SkyDinoClassifier)


def test_ml_service_keeps_sky_v1_when_the_roof_model_has_no_features(monkeypatch):
    service, _ = _service(_RoofSession(with_features=False), monkeypatch=monkeypatch)
    service._init_sky_classifier()
    assert not isinstance(service._sky_classifier, SkyDinoClassifier)


def test_ml_service_feeds_the_roof_features_to_sky_v2(monkeypatch):
    service, sky_session = _service(_RoofSession(logit=4.0), monkeypatch=monkeypatch)
    service._init_sky_classifier()
    service._models_loaded = True
    service._initialized = True
    frame = np.random.default_rng(1).normal(100, 10, (128, 128)).astype(np.float32)
    results = service.analyze_image(frame, config={"enabled": True, "roof_classifier": True,
                                                   "sky_classifier": True})
    assert results["roof_status"] == "Open"
    assert results["sky_condition"] == "Partly Cloudy"
    assert results["moon_visible"] is True
    np.testing.assert_allclose(sky_session.fed, 0.25)


def test_ml_service_skips_sky_v2_while_the_roof_is_closed(monkeypatch):
    service, sky_session = _service(_RoofSession(logit=-4.0), monkeypatch=monkeypatch)
    service._init_sky_classifier()
    service._models_loaded = True
    service._initialized = True
    results = service.analyze_image(np.zeros((64, 64), np.float32),
                                    config={"enabled": True, "roof_classifier": True, "sky_classifier": True})
    assert results["roof_status"] == "Closed"
    assert sky_session.fed is None


def test_labelling_tool_runs_sky_v2_on_the_roof_features(tmp_path, monkeypatch):
    from astropy.io import fits
    from ml import frame_prediction
    path = tmp_path / "lum.fits"
    fits.PrimaryHDU(np.ones((32, 32), np.float32)).writeto(path)
    roof = RoofDinoClassifier(_RoofSession(logit=3.0))
    sky = SkyDinoClassifier(_SkySession())
    monkeypatch.setattr(frame_prediction, "suggest_labels", lambda cal, pred: {"roof_open": True})
    out = frame_prediction.predict_frame(roof, sky, {"lum": path}, {})
    assert out["roof_error"] is None and out["sky_error"] is None
    assert out["roof"].roof_open is True
    assert out["sky"].sky_condition == "Partly Cloudy"


@pytest.mark.requires_ml_models
def test_shipped_pair_runs_end_to_end():
    roof_path, sky_path = MODELS / "roof_classifier_v2.onnx", MODELS / "sky_classifier_v2.onnx"
    if not (roof_path.exists() and sky_path.exists()):
        pytest.skip("v2 models not present")
    roof = RoofDinoClassifier.load(roof_path)
    pred = roof.predict(np.random.default_rng(2).normal(100, 15, (300, 300)).astype(np.float32))
    assert pred.features is not None and pred.features.shape == (FEATURES,)
    sky = SkyDinoClassifier.load(sky_path).predict(pred.features)
    assert sky.sky_condition in sky.sky_probabilities
    assert 0.0 <= sky.star_density <= 1.0
