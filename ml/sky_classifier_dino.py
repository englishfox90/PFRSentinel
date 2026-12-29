#!/usr/bin/env python3
"""Sky conditions from the roof model's DINOv2 features (sky_classifier_v2.onnx).

The roof v2 model already runs DINOv2 on every frame and hands back its 768-d
features (`RoofPrediction.features`); this head turns them into the same
`SkyPrediction` the v1 ResNet18 sky model returns, for about a millisecond.
It needs no image and no context values. Trained by ml/train_sky_dino_heads.py.

The head only means anything on the features of the roof file it was trained
on: retraining the roof model moves them. The exporter stamps that roof file's
SHA-256 into the head's ONNX metadata, and `load_paired` refuses a head whose
stamp does not match the roof model loaded beside it, so the caller falls back
to sky v1 instead of reading shifted features.
"""
import hashlib
from pathlib import Path
from typing import Optional, Tuple, Union

import numpy as np

try:
    from ml.sky_classifier import IDX_TO_SKY, SkyPrediction
except ImportError:  # run as a script: ml/ is on path, not the project root
    from sky_classifier import IDX_TO_SKY, SkyPrediction

FEATURES = 768
PAIRING_KEY = 'roof_model_sha256'


def _sigmoid(x: float) -> float:
    return float(1.0 / (1.0 + np.exp(-np.clip(x, -60.0, 60.0))))


def file_sha256(path: Union[str, Path]) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


class SkyDinoClassifier:
    """ONNX inference for the sky head on DINOv2 features."""

    needs_features = True
    uses_context = False
    version = 'sky_classifier_v2'

    def __init__(self, session, roof_sha256: Optional[str] = None):
        self.session = session
        self.roof_sha256 = roof_sha256

    @classmethod
    def load(cls, model_path: Union[str, Path]) -> 'SkyDinoClassifier':
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(str(model_path), sess_options=opts,
                                       providers=['CPUExecutionProvider'])
        stamp = session.get_modelmeta().custom_metadata_map.get(PAIRING_KEY)
        return cls(session, roof_sha256=stamp)

    def pairs_with(self, roof_model_path: Optional[Union[str, Path]]) -> bool:
        if not self.roof_sha256 or not roof_model_path:
            return False
        try:
            return file_sha256(roof_model_path) == self.roof_sha256
        except OSError:
            return False

    def predict(self, features: np.ndarray) -> SkyPrediction:
        f = np.asarray(features, dtype=np.float32).reshape(1, FEATURES)
        if not np.isfinite(f).all():
            raise ValueError("roof features are not finite")
        sky_logits, stars_logit, density, moon_logit = self.session.run(None, {'features': f})
        z = sky_logits[0] - sky_logits[0].max()
        probs = np.exp(z) / np.exp(z).sum()
        idx = int(np.argmax(probs))
        stars_p = _sigmoid(float(stars_logit[0, 0]))
        moon_p = _sigmoid(float(moon_logit[0, 0]))
        return SkyPrediction(
            sky_condition=IDX_TO_SKY[idx],
            sky_confidence=float(probs[idx]),
            sky_probabilities={IDX_TO_SKY[i]: float(p) for i, p in enumerate(probs)},
            stars_visible=stars_p > 0.5,
            stars_confidence=stars_p if stars_p > 0.5 else 1.0 - stars_p,
            star_density=float(density[0, 0]),
            moon_visible=moon_p > 0.5,
            moon_confidence=moon_p if moon_p > 0.5 else 1.0 - moon_p,
        )


def roof_exports_features(roof_classifier) -> bool:
    session = getattr(roof_classifier, 'session', None)
    try:
        return session is not None and any(o.name == 'features' for o in session.get_outputs())
    except Exception:
        return False


def load_paired(head_path: Union[str, Path], roof_classifier
                ) -> Tuple[Optional[SkyDinoClassifier], str]:
    """(head, '') when the head at `head_path` can read `roof_classifier`'s
    features, else (None, why not). Never raises."""
    head_path = Path(head_path)
    if not head_path.exists():
        return None, f"{head_path.name} not found"
    if not roof_exports_features(roof_classifier):
        return None, "the roof model does not export DINOv2 features"
    try:
        head = SkyDinoClassifier.load(head_path)
    except Exception as e:
        return None, f"{head_path.name} could not be loaded ({e})"
    roof_path = getattr(roof_classifier, 'model_path', None)
    if not head.pairs_with(roof_path):
        return None, (f"{head_path.name} was not trained on this roof model "
                      f"({Path(roof_path).name if roof_path else 'unknown file'}); "
                      "retrain it with ml/train_sky_dino_heads.py")
    return head, ''
