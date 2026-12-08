#!/usr/bin/env python3
"""Roof open / closed from the DINOv2 roof model (roof_classifier_v2.onnx).

Same call as `RoofClassifier`: `predict(image, metadata)` -> `RoofPrediction`.
The model reads pixels only; the metadata argument is accepted and ignored
(on held-out rigs the context values added nothing, docs/ML_DATA_REFRESH_PLAN.md).

The graph expects `resize_for_model(gray, 256)` stretched 1-99 percentile to
[0, 1], shape (1, 1, 256, 256); the resize to 224, the RGB repeat and the
ImageNet normalisation happen inside it (ml/train_roof_dino.py).
"""
from pathlib import Path
from typing import Optional, Union

import numpy as np

try:
    from ml.image_preprocess import resize_for_model, as_gray_float32
    from ml.roof_classifier import RoofPrediction
except ImportError:  # run as a script: ml/ is on path, not the project root
    from image_preprocess import resize_for_model, as_gray_float32
    from roof_classifier import RoofPrediction

INPUT_SIZE = 256
# One frame every few seconds at most: two threads keep the rig's other work
# responsive and still infer in well under a tenth of a second.
INFERENCE_THREADS = 2


class RoofDinoClassifier:
    """ONNX inference for the DINOv2 roof model."""

    def __init__(self, session):
        self.session = session
        self.input_name = session.get_inputs()[0].name

    @classmethod
    def load(cls, model_path: Union[str, Path]) -> 'RoofDinoClassifier':
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = INFERENCE_THREADS
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(str(model_path), sess_options=opts,
                                       providers=['CPUExecutionProvider'])
        return cls(session)

    @staticmethod
    def preprocess_image(image: np.ndarray) -> np.ndarray:
        """(1, 1, 256, 256) float32 in [0, 1]. `image` is only read."""
        small = resize_for_model(as_gray_float32(image), INPUT_SIZE)
        p1, p99 = np.percentile(small, [1, 99])
        if p99 > p1:
            small = (small - p1) / (p99 - p1)
        return np.clip(small, 0, 1).astype(np.float32)[np.newaxis, np.newaxis]

    def predict(self, image: np.ndarray, metadata: Optional[dict] = None,
                **_ignored) -> RoofPrediction:
        logit = float(self.session.run(None, {self.input_name: self.preprocess_image(image)})[0][0])
        prob_open = 1.0 / (1.0 + np.exp(-np.clip(logit, -60.0, 60.0)))
        roof_open = prob_open > 0.5
        return RoofPrediction(roof_open=bool(roof_open),
                              confidence=float(prob_open if roof_open else 1.0 - prob_open),
                              raw_logit=logit)
