#!/usr/bin/env python3
"""Sky conditions from the roof model's DINOv2 features (sky_classifier_v2.onnx).

The roof v2 model already runs DINOv2 on every frame and hands back its 768-d
features (`RoofPrediction.features`); this head turns them into the same
`SkyPrediction` the v1 ResNet18 sky model returns, for about a millisecond.
It needs no image and no context values. Trained by ml/train_sky_dino_heads.py.
"""
from pathlib import Path
from typing import Union

import numpy as np

try:
    from ml.sky_classifier import IDX_TO_SKY, SkyPrediction
except ImportError:  # run as a script: ml/ is on path, not the project root
    from sky_classifier import IDX_TO_SKY, SkyPrediction

FEATURES = 768


def _sigmoid(x: float) -> float:
    return float(1.0 / (1.0 + np.exp(-np.clip(x, -60.0, 60.0))))


class SkyDinoClassifier:
    """ONNX inference for the sky head on DINOv2 features."""

    needs_features = True

    def __init__(self, session):
        self.session = session

    @classmethod
    def load(cls, model_path: Union[str, Path]) -> 'SkyDinoClassifier':
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        return cls(ort.InferenceSession(str(model_path), sess_options=opts,
                                        providers=['CPUExecutionProvider']))

    def predict(self, features: np.ndarray) -> SkyPrediction:
        f = np.asarray(features, dtype=np.float32).reshape(1, FEATURES)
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
