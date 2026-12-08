#!/usr/bin/env python3
"""Roof open / closed from the DINOv2 roof model (roof_classifier_v2.onnx).

Same call as `RoofClassifier`: `predict(image, metadata)` -> `RoofPrediction`,
whose `features` carry the 768-d DINOv2 features the sky head reads
(ml/sky_classifier_dino.py) when the model file exports them.
The model reads pixels only; the metadata argument is accepted and ignored
(on held-out rigs the context values added nothing, docs/ML_DATA_REFRESH_PLAN.md).

The graph expects `resize_for_model(gray, 256)` stretched 1-99 percentile to
[0, 1], shape (1, 1, 256, 256); the resize to 224, the RGB repeat and the
ImageNet normalisation happen inside it (ml/train_roof_dino.py).
Outputs: `logit` (N,), and `features` (N, 768) in files exported since 2026-12-08.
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

    uses_context = False
    version = 'roof_classifier_v2'

    def __init__(self, session, model_path: Optional[Union[str, Path]] = None):
        self.session = session
        self.input_name = session.get_inputs()[0].name
        # The sky head checks its pairing against this file (sky_classifier_dino.load_paired).
        self.model_path = Path(model_path) if model_path else None

    @classmethod
    def load(cls, model_path: Union[str, Path]) -> 'RoofDinoClassifier':
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = INFERENCE_THREADS
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(str(model_path), sess_options=opts,
                                       providers=['CPUExecutionProvider'])
        return cls(session, model_path)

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
        outputs = self.session.run(None, {self.input_name: self.preprocess_image(image)})
        logit = float(outputs[0][0])
        if not np.isfinite(logit):
            # A NaN would read as Closed with confidence NaN and reach /status;
            # make it a failed prediction instead, which the callers already handle.
            raise ValueError("roof model returned a non-finite logit")
        features = outputs[1][0] if len(outputs) > 1 else None
        prob_open = 1.0 / (1.0 + np.exp(-np.clip(logit, -60.0, 60.0)))
        roof_open = prob_open > 0.5
        return RoofPrediction(roof_open=bool(roof_open),
                              confidence=float(prob_open if roof_open else 1.0 - prob_open),
                              raw_logit=logit, features=features)

    def predict_from_fits(self, fits_path: Union[str, Path],
                          metadata: Optional[dict] = None) -> RoofPrediction:
        """Same as `RoofClassifier.predict_from_fits` (the labelling tool calls it)."""
        from astropy.io import fits
        with fits.open(fits_path) as hdul:
            image = hdul[0].data
        if image is None:
            raise ValueError(f"No image data in FITS file: {fits_path}")
        return self.predict(np.asarray(image, dtype=np.float32), metadata)
