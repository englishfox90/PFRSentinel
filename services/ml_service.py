"""
ML Service - Observatory Condition Classification

Provides ML-based image analysis for:
1. Roof State Classification - Detects if observatory roof is open/closed
2. Sky Condition Classification - Detects sky conditions when roof is open

This service is available independent of Dev Mode and can be enabled via
the "ML Models (Beta)" setting in Image Processing settings.

Usage:
    from services.ml_service import MLService

    ml = MLService()
    ml.initialize()

    # Get predictions for an image
    results = ml.analyze_image(image_array, metadata)

    # Results include:
    # - roof_status: "Open" | "Closed" | "N/A"
    # - roof_confidence: 0.0-1.0
    # - sky_condition: "Clear" | "Partly Cloudy" | "Overcast" | "N/A"
    # - sky_confidence: 0.0-1.0
    # - stars_visible: True | False | None
    # - star_density: 0.0-1.0 | None
"""
import os
import time
from pathlib import Path
from typing import Optional, Dict, Any
import numpy as np

from services.frame_static_score import STATIC_RATIO_THRESHOLD, measure_static
from services.logger import app_logger
from services.moon import get_configured_location
from services.time_context import compute_time_context


class MLService:
    """
    Singleton service for ML-based image analysis.

    Provides roof state and sky condition predictions for use in:
    - Overlay tokens ({ROOF_STATUS}, {SKY_CONDITION}, etc.)
    - Live monitoring display
    - Discord notifications
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._roof_classifier = None
        self._sky_classifier = None
        self._roof_error = None
        self._sky_error = None
        self._initialized = True
        self._models_loaded = False

        # Cache last prediction results for quick access
        self._last_results = {}
        self._frame_was_static = False
        self._failing = set()

    def initialize(self) -> bool:
        """
        Initialize ML models.

        Returns:
            True if at least one model loaded successfully
        """
        roof_ok = self._init_roof_classifier()
        sky_ok = self._init_sky_classifier()

        self._models_loaded = roof_ok or sky_ok
        return self._models_loaded

    def _init_roof_classifier(self) -> bool:
        """Initialize roof classifier model."""
        if self._roof_classifier is not None:
            return True

        if self._roof_error is not None:
            return False

        models_dir = Path(__file__).parent.parent / "ml" / "models"
        # v2 (DINOv2) holds up on rigs it never saw; v1 (small CNN) is the
        # fallback for a build without the v2 file or with one that won't load
        # (truncated, an onnxruntime too old for it).
        dino_path = models_dir / "roof_classifier_v2.onnx"
        if dino_path.exists():
            try:
                from ml.roof_classifier_dino import RoofDinoClassifier
                self._roof_classifier = RoofDinoClassifier.load(str(dino_path))
                app_logger.info(f"ML Service: Loaded roof classifier from {dino_path.name}")
                return True
            except Exception as e:
                app_logger.warning(f"ML Service: {dino_path.name} could not be loaded ({e}); "
                                   "falling back to the v1 roof model")

        try:
            from ml.roof_classifier import RoofClassifier
            model_path = next((p for p in (models_dir / "roof_classifier_v1.onnx",
                                           models_dir / "roof_classifier_v1.pth") if p.exists()), None)
            if model_path is None:
                self._roof_error = "Roof model file not found"
                app_logger.warning(f"ML Service: {self._roof_error}")
                return False

            self._roof_classifier = RoofClassifier.load(str(model_path))
            app_logger.info(f"ML Service: Loaded roof classifier from {model_path.name}")
            return True

        except ImportError as e:
            self._roof_error = f"Import error: {e}"
            app_logger.warning(f"ML Service (roof): {self._roof_error}")
            return False
        except Exception as e:
            self._roof_error = f"Load error: {e}"
            app_logger.error(f"ML Service (roof): {self._roof_error}")
            return False

    def _init_sky_classifier(self) -> bool:
        """Initialize sky classifier model."""
        if self._sky_classifier is not None:
            return True

        if self._sky_error is not None:
            return False

        head_path = Path(__file__).parent.parent / "ml" / "models" / "sky_classifier_v2.onnx"
        if head_path.exists() and self._roof_exports_features():
            try:
                from ml.sky_classifier_dino import load_paired
                head, why_not = load_paired(head_path, self._roof_classifier)
            except Exception as e:
                head, why_not = None, f"{head_path.name} could not be loaded ({e})"
            if head is not None:
                self._sky_classifier = head
                app_logger.info(f"ML Service: Loaded sky classifier from {head_path.name} "
                                "(reads the roof model's DINOv2 features)")
                return True
            app_logger.warning(f"ML Service: sky v2 not used: {why_not}; falling back to the v1 sky model")

        try:
            from ml.sky_classifier import SkyClassifier
            # ONNX first: the shipped app has no PyTorch.
            model_path = next((p for p in (head_path.with_name("sky_classifier_v1.onnx"),
                                           head_path.with_name("sky_classifier_v1.pth")) if p.exists()), None)
            if model_path is None:
                self._sky_error = "Sky model file not found"
                app_logger.warning(f"ML Service: {self._sky_error}")
                return False

            self._sky_classifier = SkyClassifier.load(str(model_path))
            app_logger.info(f"ML Service: Loaded sky classifier from {model_path.name}")
            return True

        except ImportError as e:
            self._sky_error = f"Import error: {e}"
            app_logger.warning(f"ML Service (sky): {self._sky_error}")
            return False
        except Exception as e:
            self._sky_error = f"Load error: {e}"
            app_logger.error(f"ML Service (sky): {self._sky_error}")
            return False

    @staticmethod
    def _apply_sky_result(sky_result, results: dict) -> None:
        results['sky_condition'] = sky_result.sky_condition
        results['sky_confidence'] = round(float(sky_result.sky_confidence), 3)
        results['stars_visible'] = sky_result.stars_visible
        results['star_density'] = round(float(sky_result.star_density), 3)
        results['moon_visible'] = sky_result.moon_visible

    def _roof_exports_features(self) -> bool:
        """The sky v2 head reads the roof model's features, so it is only usable
        when the loaded roof model is the DINOv2 one and its file exports them."""
        try:
            from ml.sky_classifier_dino import roof_exports_features
        except ImportError:
            return False
        return roof_exports_features(self._roof_classifier)

    def _prediction_failed(self, model: str, error: Optional[Exception]) -> None:
        """One WARNING when a model starts failing and one INFO when it recovers;
        per-frame repeats stay at DEBUG. Without this the operator only saw the
        roof read N/A (UNSAFE to the SafetyMonitor) with no reason in the log."""
        failing = self._failing
        if error is None:
            if model in failing:
                failing.discard(model)
                app_logger.info(f"ML Service: {model} prediction working again")
            return
        if model not in failing:
            failing.add(model)
            app_logger.warning(f"ML Service: {model} prediction failed: {error} "
                               "(repeats logged at DEBUG until it recovers)")
        else:
            app_logger.debug(f"ML Service: {model} prediction failed: {error}")

    def _needs_context(self, roof_enabled: bool, sky_enabled: bool) -> bool:
        """The v1 models take corner / brightness / time context values; the
        DINOv2 pair reads pixels only, so the full-frame plane those values are
        measured on is skipped when nothing enabled will use them."""
        return any(getattr(clf, 'uses_context', True)
                   for clf, on in ((self._roof_classifier, roof_enabled),
                                   (self._sky_classifier, sky_enabled))
                   if clf is not None and on)

    def classifiers(self):
        """(roof, sky, roof_error, sky_error), loaded on first use, roof first
        because sky v2 pairs with it. The dev export loader shares these."""
        self._init_roof_classifier()
        self._init_sky_classifier()
        return self._roof_classifier, self._sky_classifier, self._roof_error, self._sky_error

    def active_models(self) -> Dict[str, Optional[str]]:
        """Model version doing each job, None when none is loaded; a fallback to v1
        (78 % on a rig it never saw) shows here, in every result and in /status."""
        return {job: getattr(clf, 'version', f'{job}_classifier_v1') if clf is not None else None
                for job, clf in (('roof', self._roof_classifier), ('sky', self._sky_classifier))}

    def is_available(self) -> bool:
        """Check if ML service has any models available."""
        return self._roof_classifier is not None or self._sky_classifier is not None

    def get_status(self) -> Dict[str, Any]:
        """
        Get ML service status information.

        Returns:
            Dict with model availability and error info
        """
        return {
            'available': self.is_available(),
            'models_loaded': self._models_loaded,
            'roof_classifier': {
                'available': self._roof_classifier is not None,
                'error': self._roof_error,
            },
            'sky_classifier': {
                'available': self._sky_classifier is not None,
                'error': self._sky_error,
            },
        }

    def analyze_image(
        self,
        image_array: np.ndarray,
        metadata: Optional[Dict] = None,
        config: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """Roof and sky readings for one frame (grayscale or RGB array).

        `config` is the `ml_models` block ('roof_classifier' / 'sky_classifier'
        flags). Returns the `results` dict below: 'N/A' / None for anything not
        predicted; sky is only predicted while the roof reads Open.
        """
        config = config or {}
        metadata = metadata or {}

        results = {
            'roof_status': 'N/A',
            'roof_confidence': None,
            'sky_condition': 'N/A',
            'sky_confidence': None,
            'stars_visible': None,
            'star_density': None,
            'moon_visible': None,
            'static_ratio': None,
            'frame_is_static': False,
        }
        results['roof_model'], results['sky_model'] = self.active_models().values()

        # Build analysis context from image. This runs first and releases its
        # own plane before the shared luminance plane below is allocated, so the
        # two full-frame float32 planes are never resident together.
        roof_enabled = config.get('roof_classifier', True)
        sky_enabled = config.get('sky_classifier', True)
        if self._needs_context(roof_enabled, sky_enabled):
            corner_analysis = self._compute_corner_analysis(image_array)
            time_context = self._compute_time_context()
        else:
            corner_analysis, time_context = {}, {}

        # One luminance plane per frame, shared by both classifiers. They used
        # to build one each, in float64 — three 101 MB temporaries per
        # conversion, which is where the bulk of the per-frame peak came from.
        # Neither writes into it.
        gray = image_array
        if self.is_available():
            try:
                # Deferred like every other ml.* import here: `ml` is a namespace
                # package that the frozen build may not carry, and this service
                # has to stay importable without it.
                from ml.image_preprocess import to_gray_float32
                gray = to_gray_float32(image_array)
            except Exception as e:
                app_logger.debug(f"ML Service: grayscale conversion failed: {e}")

        self._report_static(gray, results)

        # Roof prediction
        roof_features = None
        if roof_enabled and self._roof_classifier is not None:
            try:
                roof_meta = {
                    'corner_to_center_ratio': corner_analysis.get('corner_to_center_ratio', 1.0),
                    'median_lum': corner_analysis.get('frame_med', 0.0),
                    'is_astronomical_night': time_context.get('is_astronomical_night', False),
                    'hour': time_context.get('hour', 12),
                }

                roof_result = self._roof_classifier.predict(gray, roof_meta)
                roof_features = getattr(roof_result, 'features', None)
                results['roof_status'] = 'Open' if roof_result.roof_open else 'Closed'
                results['roof_confidence'] = round(float(roof_result.confidence), 3)
                self._prediction_failed('roof', None)
            except Exception as e:
                self._prediction_failed('roof', e)

        # Sky prediction (only when roof is open)
        roof_is_open = results['roof_status'] == 'Open'

        if sky_enabled and roof_is_open and getattr(self._sky_classifier, 'needs_features', False):
            try:
                if roof_features is not None:
                    self._apply_sky_result(self._sky_classifier.predict(roof_features), results)
                    self._prediction_failed('sky', None)
            except Exception as e:
                self._prediction_failed('sky', e)
        elif sky_enabled and roof_is_open and self._sky_classifier is not None:
            try:
                moon = self._moon_context()
                sky_meta = {
                    'corner_to_center_ratio': corner_analysis.get('corner_to_center_ratio', 1.0),
                    'median_lum': corner_analysis.get('frame_med', 0.0),
                    'is_astronomical_night': time_context.get('is_astronomical_night', False),
                    'hour': time_context.get('hour', 12),
                    'moon_illumination': float(moon.get('illumination_pct') or 0.0),
                    'moon_is_up': bool(moon.get('moon_is_up')),
                }
                app_logger.debug(
                    f"ML Service: sky moon_illum={sky_meta['moon_illumination']:.0f}% "
                    f"moon_up={sky_meta['moon_is_up']}")

                self._apply_sky_result(self._sky_classifier.predict(gray, sky_meta), results)
                self._prediction_failed('sky', None)
            except Exception as e:
                self._prediction_failed('sky', e)

        # Cache results
        self._last_results = results

        return results

    def _report_static(self, plane: np.ndarray, results: Dict[str, Any]) -> None:
        """Record whether the frame is only sensor noise. REPORTING ONLY: both
        models still run and nothing downstream (ASCOM file, roof gates) reads
        these keys — see frame_static_score for why it must stay that way until
        the score is validated on real frames."""
        try:
            score = measure_static(plane)
        except Exception as e:
            app_logger.debug(f"ML Service: static score failed: {e}")
            return
        if score is None:
            return

        results['static_ratio'] = round(score.ratio, 3)
        results['frame_is_static'] = score.is_static

        # INFO on the transition only; the per-frame value rides on the
        # existing DEBUG prediction line.
        if score.is_static != self._frame_was_static:
            self._frame_was_static = score.is_static
            if score.is_static:
                app_logger.info(
                    f"ML Service: frame looks like sensor noise only (static ratio "
                    f"{score.ratio:.2f} < {STATIC_RATIO_THRESHOLD}) - roof and sky "
                    f"readings may be unreliable. Reporting only; predictions unchanged.")
            else:
                app_logger.info(
                    f"ML Service: frame has scene structure again (static ratio {score.ratio:.2f})")

    def get_last_results(self) -> Dict[str, Any]:
        """Get cached results from last analysis."""
        return self._last_results.copy()

    def _compute_corner_analysis(self, image_array: np.ndarray) -> Dict[str, float]:
        """Compute corner-to-center analysis for ML features.

        Deliberately builds its own plane instead of borrowing the shared
        luminance one: these features are the channel *mean*, not Rec.601 luma,
        and the trained roof model is sensitive to both of them. Switching to
        luma moves corner_to_center_ratio by up to ~9% on real frames. The plane
        is private and dies before the shared one is allocated, so the two are
        never resident at the same time and this costs no extra peak.
        """
        try:
            # Convert to grayscale if needed. Accumulate in float32, not numpy's
            # default float64 for integer input: a 3552x3552 frame costs 50 MB
            # this way against 101 MB. The 3-channel sum (<= 196605) is exact in
            # float32, but the /3 and the medians below still round, so the
            # features this returns differ from the old float64 path at ~1e-7
            # relative — orders of magnitude below anything that could move a
            # classifier decision, though not bit-identical if you diff dev-mode
            # calibration JSON across versions. Both branches yield a freshly
            # allocated array, so the normalisation below is applied in place
            # instead of allocating a second full-frame copy.
            orig_dtype = image_array.dtype
            if len(image_array.shape) == 3:
                # RGB to grayscale
                gray = np.mean(image_array, axis=2, dtype=np.float32)
            else:
                gray = image_array.astype(np.float32)

            # Normalize to 0-1 by the *source* bit depth. Production feeds 16-bit
            # raw frames (0-65535); watch mode feeds 8-bit (0-255). Infer scale
            # from dtype, not the max value — a dark 16-bit frame can peak below
            # 255 and must not be mistaken for 8-bit. median_lum has to land in
            # [0,1] (the model trained on 16-bit / 65535) or roof predictions flip.
            if np.issubdtype(orig_dtype, np.integer):
                gray /= float(np.iinfo(orig_dtype).max)
            else:
                gray_max = float(gray.max())
                if gray_max > 1.0:
                    gray /= gray_max

            h, w = gray.shape

            # Define regions (corners and center)
            corner_size = min(h, w) // 8

            # Corners
            corners = [
                gray[:corner_size, :corner_size],  # Top-left
                gray[:corner_size, -corner_size:],  # Top-right
                gray[-corner_size:, :corner_size],  # Bottom-left
                gray[-corner_size:, -corner_size:],  # Bottom-right
            ]

            # Center region
            ch, cw = h // 4, w // 4
            center = gray[ch:h-ch, cw:w-cw]

            corner_med = np.median([np.median(c) for c in corners])
            center_med = np.median(center)

            ratio = corner_med / max(center_med, 0.001)

            return {
                'corner_med': float(corner_med),
                'center_med': float(center_med),
                # whole-frame median == training's median_lum. overwrite_input
                # lets np.median partition *gray* in place instead of copying a
                # whole frame (48 MB at 3552x3552); safe only because this is
                # the last read of gray — corner_med and center_med are already
                # reduced to scalars above, and gray is private to this call.
                'frame_med': float(np.median(gray, overwrite_input=True)),
                'corner_to_center_ratio': float(ratio),
            }

        except Exception as e:
            app_logger.debug(f"ML Service: Corner analysis failed: {e}")
            return {'corner_med': 0.0, 'center_med': 0.0, 'frame_med': 0.0, 'corner_to_center_ratio': 1.0}

    def _moon_context(self) -> Dict[str, Any]:
        """Real moon illumination / up-state for the sky model — the same astral
        source the training data used. Cached ~5 min (moon moves slowly); {} on error."""
        cached = getattr(self, '_moon_cache', None)
        now = time.time()
        if cached and now - cached[0] < 300:
            return cached[1]
        try:
            from services.moon import compute_moon_context
            ctx = compute_moon_context() or {}
        except Exception as e:
            app_logger.debug(f"ML Service: moon context failed: {e}")
            ctx = {}
        self._moon_cache = (now, ctx)
        return ctx

    def _compute_time_context(self) -> Dict[str, Any]:
        """Time context for the ML features — the same sun-elevation source the
        calibration JSON (training data) uses, so ``is_astronomical_night``
        means the same thing at inference as in the data the next models are
        trained on (issue #86). The clock stand-in this replaces flipped the
        flag hours off true darkness depending on season and latitude, and
        that flag is what tips a borderline roof frame."""
        try:
            return compute_time_context(location=self._configured_location())
        except Exception as e:
            app_logger.debug(f"ML Service: time context failed: {e}")
            return {'hour': 12, 'is_astronomical_night': False}

    def _configured_location(self):
        """Observer (lat, lon, name) from the weather config, cached ~5 min so a
        frame doesn't re-read config.json. The sun maths itself is per call —
        the flag has to flip at the minute darkness arrives, not a cache TTL later."""
        cached = getattr(self, '_location_cache', None)
        now = time.time()
        if cached and now - cached[0] < 300:
            return cached[1]
        location = get_configured_location()
        self._location_cache = (now, location)
        return location


# Global singleton instance
_ml_service = None


def get_ml_service() -> MLService:
    """Get the global ML service instance."""
    global _ml_service
    if _ml_service is None:
        _ml_service = MLService()
    return _ml_service


def analyze_image_for_tokens(
    image_array: np.ndarray,
    config: Optional[Dict] = None
) -> Dict[str, str]:
    """
    Convenience function to get ML predictions formatted for overlay tokens.

    Args:
        image_array: Image as numpy array
        config: ML models config dict

    Returns:
        Dict with token values ready for overlay replacement:
        {
            'ROOF_STATUS': "Open (95%)" or "Closed (98%)" or "N/A",
            'SKY_CONDITION': "Clear (87%)" or "N/A",
            'STARS_VISIBLE': "Yes" or "No" or "N/A",
            'STAR_DENSITY': "High (0.85)" or "Low (0.12)" or "N/A",
        }
    """
    ml = get_ml_service()

    if not ml.is_available():
        return {
            'ROOF_STATUS': 'N/A',
            'SKY_CONDITION': 'N/A',
            'STARS_VISIBLE': 'N/A',
            'STAR_DENSITY': 'N/A',
        }

    results = ml.analyze_image(image_array, config=config)

    # Format for overlay display
    tokens = {}

    # Roof status
    if results['roof_confidence'] is not None:
        pct = int(results['roof_confidence'] * 100)
        tokens['ROOF_STATUS'] = f"{results['roof_status']} ({pct}%)"
    else:
        tokens['ROOF_STATUS'] = results['roof_status']

    # Sky condition
    if results['sky_confidence'] is not None:
        pct = int(results['sky_confidence'] * 100)
        tokens['SKY_CONDITION'] = f"{results['sky_condition']} ({pct}%)"
    else:
        tokens['SKY_CONDITION'] = results['sky_condition']

    # Stars visible
    if results['stars_visible'] is not None:
        tokens['STARS_VISIBLE'] = 'Yes' if results['stars_visible'] else 'No'
    else:
        tokens['STARS_VISIBLE'] = 'N/A'

    # Star density
    if results['star_density'] is not None:
        density = results['star_density']
        if density > 0.6:
            label = 'High'
        elif density > 0.3:
            label = 'Medium'
        else:
            label = 'Low'
        tokens['STAR_DENSITY'] = f"{label} ({density:.2f})"
    else:
        tokens['STAR_DENSITY'] = 'N/A'

    return tokens
