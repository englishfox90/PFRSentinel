---
globs: "ml/**/*.py"
description: ML module conventions — local ONNX inference only
---

# ML Module Rules

The `ml/` module trains and runs scene classifiers (roof open/closed, sky conditions, stars, moon).

## Inference
- All production inference uses **ONNX models loaded via `onnxruntime`**. No cloud APIs, no PyTorch at runtime.
- Production interface: `services/ml_service.py` — `MLService.analyze_image()` behind the `get_ml_service()` singleton. It runs on every frame whenever `ml_models.enabled` is on, in every build. Add new inference there, not as a new entry point.
- Model files live in the repo at `ml/models/` and are resolved **relative to the source tree**, not the app-data dir — `services/ml_service.py` resolves them from its own `__file__`. `PFRSentinel.spec` bundles the `.onnx` files (roof v2 with `LICENSE-dinov2.txt`, roof v1 as the fallback, sky) to the same `ml/models` path and lists `ml.roof_classifier` / `ml.roof_classifier_dino` / `ml.sky_classifier` in `hiddenimports`, so the shipped app carries them.
- The roof v2 model is DINOv2: the exported graph holds the resize to 224, the RGB repeat and the ImageNet normalisation, so inference stays numpy + onnxruntime. Ship it int8-quantised (`onnxruntime.quantization.quantize_dynamic`): fp32 is 87 MB, int8 22.5 MB with no decision changed on the test set. Score a new roof model on a whole camera left out, not only on held-out nights — that is the test the old CNN failed.
- The sky v2 model is a head on the roof v2 model's DINOv2 features, not a network of its own: retraining the roof model changes those features, so **retrain the sky head after every roof retrain** (`ml/train_roof_dino.py`, then `ml/train_sky_dino_heads.py`, which reads features from the shipped int8 roof file). The exporter stamps the roof file's SHA-256 into the head's ONNX metadata (`roof_model_sha256`); `sky_classifier_dino.load_paired` refuses a head whose stamp does not match the loaded roof file, and the app then falls back to sky v1 with a WARNING — as it does for a roof file without the `features` output. A v2 file that fails to load falls back to v1 (roof and sky).
- `ui/controllers/ml_prediction.py` borrows `get_ml_service()`'s classifiers; never give it sessions of its own.
- `ui/controllers/ml_prediction.py` is **not** the production path. It is a dev-only wrapper, over the service's own classifiers, used by `ui/controllers/dev_mode_utils.py` to put roof/sky predictions into the per-frame calibration JSON export. Don't route new features through it.
- `services.dev_mode_config.is_dev_mode_available()` gates only that dev-only loader, `dev_mode_utils.py`, and the Dev Mode card in `ui/panels/image_processing.py`. It does not gate `services/ml_service.py` — per-frame ML runs in production builds.

## Training
- Training scripts in `ml/` are dev-only — they may import `torch`, `torchvision`, etc. without affecting the shipped app.
- Training data sources: NINA API (roof state), weather API (conditions ground-truth), all-sky camera + manual labels.

## Community data
- Opt-in only. Captures are 256x256 FITS + a calibration JSON sidecar.
- Never upload anything without explicit user consent in config.

## Standalone tools
- `ml/labeling_tool.py` is a standalone dev UI — it has its own size budget and doesn't follow the panel/controller split.
