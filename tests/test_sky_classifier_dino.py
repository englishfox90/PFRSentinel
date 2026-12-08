"""`SkyDinoClassifier` — sky v2 reads the roof v2 model's DINOv2 features: output
mapping to `SkyPrediction`, `ml_service` pairing it only with the roof file it was
stamped for and feeding it that frame's features, the labelling tool; and the
safety around the v2 pair: a v2 file that won't load falls back to v1, a failing
model is one WARNING, a non-finite logit or feature is a failed prediction, the
v1-only context plane is skipped, and the dev export loader borrows the service's
models."""
from pathlib import Path

import numpy as np
import pytest

from ml.roof_classifier import RoofPrediction
from ml.roof_classifier_dino import RoofDinoClassifier
from ml.sky_classifier import SkyPrediction
from ml.sky_classifier_dino import FEATURES, SkyDinoClassifier, file_sha256, load_paired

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


def _new_service():
    from services.ml_service import MLService
    # A private instance through the real __init__, so the app's singleton is untouched.
    service = object.__new__(MLService)
    service._initialized = False
    MLService.__init__(service)
    return service


def _service(roof_session, sky_v2_present=True, monkeypatch=None, tmp_path=None, stamp=None):
    service = _new_service()
    roof_file = tmp_path / "roof_classifier_v2.onnx"
    roof_file.write_bytes(b"roof model bytes")
    service._roof_classifier = RoofDinoClassifier(roof_session, roof_file)
    sky_session = _SkySession()
    stamp = file_sha256(roof_file) if stamp is None else stamp
    monkeypatch.setattr(SkyDinoClassifier, "load", classmethod(lambda cls, p: cls(sky_session, stamp)))
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: sky_v2_present if self.name == "sky_classifier_v2.onnx"
                        else real_exists(self))
    return service, sky_session


def test_ml_service_loads_sky_v2_with_a_feature_exporting_roof(monkeypatch, tmp_path):
    service, _ = _service(_RoofSession(), monkeypatch=monkeypatch, tmp_path=tmp_path)
    assert service._init_sky_classifier()
    assert isinstance(service._sky_classifier, SkyDinoClassifier)


def test_ml_service_keeps_sky_v1_when_the_roof_model_has_no_features(monkeypatch, tmp_path):
    service, _ = _service(_RoofSession(with_features=False), monkeypatch=monkeypatch, tmp_path=tmp_path)
    service._init_sky_classifier()
    assert not isinstance(service._sky_classifier, SkyDinoClassifier)


def test_ml_service_feeds_the_roof_features_to_sky_v2(monkeypatch, tmp_path):
    service, sky_session = _service(_RoofSession(logit=4.0), monkeypatch=monkeypatch, tmp_path=tmp_path)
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


def test_ml_service_skips_sky_v2_while_the_roof_is_closed(monkeypatch, tmp_path):
    service, sky_session = _service(_RoofSession(logit=-4.0), monkeypatch=monkeypatch, tmp_path=tmp_path)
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


def test_sky_head_stamped_for_another_roof_file_falls_back_to_v1(monkeypatch, tmp_path):
    from services import ml_service
    warnings = []
    monkeypatch.setattr(ml_service.app_logger, "warning", lambda msg, *a, **k: warnings.append(msg))
    service, _ = _service(_RoofSession(), monkeypatch=monkeypatch, tmp_path=tmp_path, stamp="0" * 64)
    service._init_sky_classifier()
    assert not isinstance(service._sky_classifier, SkyDinoClassifier)
    assert any("not trained on this roof model" in w for w in warnings)


def test_load_paired_needs_a_stamp_and_a_matching_file(tmp_path, monkeypatch):
    roof_file = tmp_path / "roof.onnx"
    roof_file.write_bytes(b"x")
    head_file = tmp_path / "sky.onnx"
    head_file.write_bytes(b"y")
    roof = RoofDinoClassifier(_RoofSession(), roof_file)
    for stamp, ok in ((None, False), ("0" * 64, False), (file_sha256(roof_file), True)):
        monkeypatch.setattr(SkyDinoClassifier, "load", classmethod(lambda cls, p, s=stamp: cls(_SkySession(), s)))
        head, why = load_paired(head_file, roof)
        assert (head is not None) is ok and (why == "") is ok
    assert load_paired(head_file, RoofDinoClassifier(_RoofSession(with_features=False), roof_file))[0] is None


def test_unloadable_roof_v2_falls_back_to_v1(monkeypatch):
    from ml.roof_classifier import RoofClassifier
    from services import ml_service
    warnings = []
    monkeypatch.setattr(ml_service.app_logger, "warning", lambda msg, *a, **k: warnings.append(msg))

    def broken(cls, path):
        raise RuntimeError("truncated file")
    monkeypatch.setattr(RoofDinoClassifier, "load", classmethod(broken))
    v1 = object()
    monkeypatch.setattr(RoofClassifier, "load", classmethod(lambda cls, p: v1))
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: True if self.name.startswith("roof_classifier_v")
                        else real_exists(self))
    service = _new_service()
    assert service._init_roof_classifier()
    assert service._roof_classifier is v1 and service._roof_error is None
    assert any("falling back to the v1 roof model" in w for w in warnings)


def test_non_finite_logit_or_features_are_failed_predictions():
    with pytest.raises(ValueError):
        RoofDinoClassifier(_RoofSession(logit=float("nan"))).predict(np.zeros((32, 32), np.float32))
    with pytest.raises(ValueError):
        SkyDinoClassifier(_SkySession()).predict(np.full(FEATURES, np.nan, np.float32))


def test_a_failing_roof_model_warns_once_and_says_when_it_recovers(monkeypatch, tmp_path):
    from services import ml_service
    logged = []
    for level in ("warning", "info", "debug"):
        monkeypatch.setattr(ml_service.app_logger, level,
                            lambda msg, *a, _l=level, **k: logged.append((_l, msg)))
    roof_session = _RoofSession(logit=float("nan"))
    service, _ = _service(roof_session, monkeypatch=monkeypatch, tmp_path=tmp_path)
    service._models_loaded = service._initialized = True
    cfg = {"enabled": True, "roof_classifier": True, "sky_classifier": False}
    frame = np.zeros((64, 64), np.float32)
    for _ in range(3):
        assert service.analyze_image(frame, config=cfg)["roof_status"] == "N/A"
    roof_session.logit = 3.0
    assert service.analyze_image(frame, config=cfg)["roof_status"] == "Open"
    roof_lines = [(lvl, m) for lvl, m in logged if "roof prediction" in m]
    assert [lvl for lvl, _ in roof_lines] == ["warning", "debug", "debug", "info"]


def test_v2_pair_skips_the_v1_context_plane(monkeypatch, tmp_path):
    from services.ml_service import MLService
    service, _ = _service(_RoofSession(logit=4.0), monkeypatch=monkeypatch, tmp_path=tmp_path)
    service._init_sky_classifier()
    service._models_loaded = service._initialized = True
    calls = []
    monkeypatch.setattr(MLService, "_compute_corner_analysis", lambda self, img: calls.append(1) or {})
    cfg = {"enabled": True, "roof_classifier": True, "sky_classifier": True}
    service.analyze_image(np.zeros((64, 64), np.float32), config=cfg)
    assert calls == []
    service._roof_classifier.uses_context = True  # a v1 model in the pair needs it again
    service.analyze_image(np.zeros((64, 64), np.float32), config=cfg)
    assert calls == [1]


def test_dev_export_loader_borrows_the_service_models(monkeypatch, tmp_path):
    import services.dev_mode_config as dev_cfg
    import ui.controllers.ml_prediction as mlp
    monkeypatch.setattr(dev_cfg, "is_dev_mode_available", lambda: True)
    monkeypatch.setattr(mlp, "is_dev_mode_available", lambda: True)
    service, sky_session = _service(_RoofSession(logit=4.0), monkeypatch=monkeypatch, tmp_path=tmp_path)
    monkeypatch.setattr(mlp, "get_ml_service", lambda: service)
    for name in ("_roof_classifier", "_roof_classifier_error", "_sky_classifier", "_sky_classifier_error"):
        monkeypatch.setattr(mlp, name, None)
    roof_runs = []
    real_run = _RoofSession.run
    monkeypatch.setattr(_RoofSession, "run", lambda self, o, f: roof_runs.append(1) or real_run(self, o, f))
    frame = np.zeros((64, 64), np.float32)
    roof = mlp.predict_roof_state(frame, {}, {})
    sky = mlp.predict_sky_condition(frame, {}, {}, {})
    assert mlp._roof_classifier is service._roof_classifier
    assert mlp._sky_classifier is service._sky_classifier
    assert roof["model_version"] == "roof_classifier_v2" and sky["model_version"] == "sky_classifier_v2"
    assert sky["sky_condition"] == "Partly Cloudy"
    assert len(roof_runs) == 1  # sky reused the roof call's features


def test_dev_export_sky_never_reuses_an_earlier_frames_features(monkeypatch, tmp_path):
    import services.dev_mode_config as dev_cfg
    import ui.controllers.ml_prediction as mlp
    monkeypatch.setattr(mlp, "is_dev_mode_available", lambda: True)
    monkeypatch.setattr(dev_cfg, "is_dev_mode_available", lambda: True)
    roof_session = _RoofSession(logit=4.0)
    service, _ = _service(roof_session, monkeypatch=monkeypatch, tmp_path=tmp_path)
    monkeypatch.setattr(mlp, "get_ml_service", lambda: service)
    for name in ("_roof_classifier", "_roof_classifier_error", "_sky_classifier", "_sky_classifier_error"):
        monkeypatch.setattr(mlp, name, None)
    runs = []
    real_run = _RoofSession.run
    monkeypatch.setattr(_RoofSession, "run", lambda self, o, f: runs.append(1) or real_run(self, o, f))
    frame = np.zeros((64, 64), np.float32)
    mlp.predict_roof_state(frame, {}, {})
    mlp.predict_sky_condition(frame, {}, {}, {})
    assert len(runs) == 1 and mlp._last_roof_features == (None, None)
    # Sky again on the same array (no roof call in between) runs the roof model
    # itself rather than reading what the first sky call already consumed.
    mlp.predict_sky_condition(frame, {}, {}, {})
    assert len(runs) == 2
    # A failed roof call leaves nothing behind for the next sky call.
    roof_session.logit = float("nan")
    assert mlp.predict_roof_state(frame, {}, {}) is None
    assert mlp._last_roof_features == (None, None)


def test_active_models_are_reported_in_results_and_status(monkeypatch, tmp_path):
    from services import ml_service
    from services.web_output import ImageHTTPHandler
    service, _ = _service(_RoofSession(logit=4.0), monkeypatch=monkeypatch, tmp_path=tmp_path)
    service._init_sky_classifier()
    service._models_loaded = service._initialized = True
    assert service.active_models() == {"roof": "roof_classifier_v2", "sky": "sky_classifier_v2"}
    results = service.analyze_image(np.zeros((64, 64), np.float32),
                                    config={"enabled": True, "roof_classifier": True, "sky_classifier": True})
    assert (results["roof_model"], results["sky_model"]) == ("roof_classifier_v2", "sky_classifier_v2")
    monkeypatch.setattr(ml_service, "get_ml_service", lambda: service)
    assert ImageHTTPHandler._build_status_dict()["ml_models"] == service.active_models()


def test_a_fallback_to_v1_is_visible(monkeypatch):
    from ml.roof_classifier import RoofClassifier

    def broken(cls, path):
        raise RuntimeError("truncated file")
    monkeypatch.setattr(RoofDinoClassifier, "load", classmethod(broken))
    monkeypatch.setattr(RoofClassifier, "load", classmethod(lambda cls, p: object()))
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: True if self.name.startswith("roof_classifier_v")
                        else real_exists(self))
    service = _new_service()
    service._init_roof_classifier()
    assert service.active_models() == {"roof": "roof_classifier_v1", "sky": None}


def test_shipped_sky_head_is_stamped_for_the_shipped_roof_model():
    """Not `requires_ml_models`: both files are in the repo, so CI catches a roof
    model committed without retraining (and re-stamping) the sky head."""
    roof_path, sky_path = MODELS / "roof_classifier_v2.onnx", MODELS / "sky_classifier_v2.onnx"
    if not (roof_path.exists() and sky_path.exists()):
        pytest.skip("v2 models not present")
    head = SkyDinoClassifier.load(sky_path)
    assert head.roof_sha256 == file_sha256(roof_path), (
        "sky_classifier_v2.onnx is not stamped for roof_classifier_v2.onnx - "
        "retrain it with ml/train_sky_dino_heads.py")


@pytest.mark.requires_ml_models
def test_shipped_pair_runs_end_to_end():
    roof_path, sky_path = MODELS / "roof_classifier_v2.onnx", MODELS / "sky_classifier_v2.onnx"
    if not (roof_path.exists() and sky_path.exists()):
        pytest.skip("v2 models not present")
    roof = RoofDinoClassifier.load(roof_path)
    head, why_not = load_paired(sky_path, roof)
    assert head is not None, why_not
    pred = roof.predict(np.random.default_rng(2).normal(100, 15, (300, 300)).astype(np.float32))
    assert pred.features is not None and pred.features.shape == (FEATURES,)
    sky = SkyDinoClassifier.load(sky_path).predict(pred.features)
    assert sky.sky_condition in sky.sky_probabilities
    assert 0.0 <= sky.star_density <= 1.0
