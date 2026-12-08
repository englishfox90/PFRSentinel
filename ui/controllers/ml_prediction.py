"""
ML Prediction integration for Dev Mode

Provides roof state and sky condition predictions from trained ML models 
to include in calibration JSON files for validation and monitoring.

This loader is dev-only: it feeds the calibration JSON export and is off when
DEV_MODE_AVAILABLE=False. It is NOT the per-frame ML path. Production inference
lives in services/ml_service.py and runs in every build when ml_models.enabled
is on. Of the ML code, only this loader and model training (ml/train_*.py)
are dev-only.

Usage:
    from ui.controllers.ml_prediction import predict_roof_state, predict_sky_condition
    
    # Roof prediction (always run)
    roof_result = predict_roof_state(image_array, corner_analysis, time_context)
    
    # Sky prediction (only run when roof is open)
    if roof_result and roof_result['roof_open']:
        sky_result = predict_sky_condition(image_array, corner_analysis, time_context, moon_context)
"""
from typing import Optional
import numpy as np

from services.logger import app_logger
from services.dev_mode_config import is_dev_mode_available
from services.ml_service import get_ml_service

# ============================================================================
# Classifiers: borrowed from the production ML service
# ============================================================================
# This loader used to open its own sessions, so a dev build held every model
# twice (a second DINOv2 session plus the 45 MB ResNet18 sky model). It now
# uses the ones services/ml_service.py has already loaded.

_roof_classifier = None
_roof_classifier_error = None
ROOF_ML_AVAILABLE = False
_sky_classifier = None
_sky_classifier_error = None
SKY_ML_AVAILABLE = False

# Sky v2 reads the roof model's features: predict_roof_state keeps the last
# frame's, keyed by the array it ran on, so the sky call needs no second pass.
_last_roof_features = (None, None)


def _dev_mode_off() -> Optional[str]:
    if is_dev_mode_available():
        return None
    return "Dev-mode ML export loader disabled (DEV_MODE_AVAILABLE=False)"


def _init_roof_classifier():
    """Borrow the ML service's roof classifier on first use."""
    global ROOF_ML_AVAILABLE, _roof_classifier, _roof_classifier_error
    off = _dev_mode_off()
    if off:
        _roof_classifier_error = off
        return False
    if _roof_classifier is not None:
        return True
    if _roof_classifier_error is not None:
        return False
    service = get_ml_service()
    if service._init_roof_classifier():
        _roof_classifier = service._roof_classifier
        ROOF_ML_AVAILABLE = True
        return True
    _roof_classifier_error = service._roof_error or "No roof model loaded"
    return False


def _init_sky_classifier():
    """Borrow the ML service's sky classifier on first use."""
    global SKY_ML_AVAILABLE, _sky_classifier, _sky_classifier_error
    off = _dev_mode_off()
    if off:
        _sky_classifier_error = off
        return False
    if _sky_classifier is not None:
        return True
    if _sky_classifier_error is not None:
        return False
    service = get_ml_service()
    service._init_roof_classifier()  # sky v2 pairs with the roof model
    if service._init_sky_classifier():
        _sky_classifier = service._sky_classifier
        SKY_ML_AVAILABLE = True
        return True
    _sky_classifier_error = service._sky_error or "No sky model loaded"
    return False


def _model_version(classifier, v1: str, v2: str) -> str:
    return v2 if not getattr(classifier, 'uses_context', True) else v1


# ============================================================================
# Prediction Functions
# ============================================================================

def predict_roof_state(
    image_array: np.ndarray,
    corner_analysis: dict,
    time_context: dict,
) -> Optional[dict]:
    """
    Run ML model prediction on captured image for roof state.
    
    Args:
        image_array: Raw image array (grayscale or RGB)
        corner_analysis: Dict with corner_to_center_ratio, etc from image analysis
        time_context: Dict with is_astronomical_night, hour, etc
        
    Returns:
        Dict with prediction results, or None if ML not available:
        {
            'roof_open': bool,
            'confidence': float,
            'raw_logit': float,
            'model_version': str,
        }
    """
    if not _init_roof_classifier():
        return None
    
    try:
        # Build metadata dict for model
        metadata = {
            'corner_to_center_ratio': corner_analysis.get('corner_to_center_ratio', 1.0),
            'median_lum': corner_analysis.get('center_med', 0.0),  # Use center median as proxy
            'is_astronomical_night': time_context.get('is_astronomical_night', False),
            'hour': time_context.get('hour', 12),
        }
        
        # Run prediction
        result = _roof_classifier.predict(image_array, metadata)
        global _last_roof_features
        _last_roof_features = (id(image_array), getattr(result, 'features', None))

        return {
            'roof_open': bool(result.roof_open),  # Ensure native bool for JSON
            'confidence': round(float(result.confidence), 4),
            'raw_logit': round(float(result.raw_logit), 4),
            'model_version': _model_version(_roof_classifier, 'roof_classifier_v1', 'roof_classifier_v2'),
        }
        
    except Exception as e:
        app_logger.error(f"ML Prediction (roof) failed: {e}")
        return None


def predict_sky_condition(
    image_array: np.ndarray,
    corner_analysis: dict,
    time_context: dict,
    moon_context: Optional[dict] = None,
) -> Optional[dict]:
    """
    Run ML model prediction on captured image for sky condition.
    
    IMPORTANT: Only call this when roof is OPEN. The sky classifier is trained
    on pier camera images which can only see the sky when the roof is open.
    
    Args:
        image_array: Raw image array (grayscale or RGB)
        corner_analysis: Dict with corner_to_center_ratio, median_lum, etc
        time_context: Dict with is_astronomical_night, hour, etc
        moon_context: Dict with moon_illumination, moon_is_up, etc (optional)
        
    Returns:
        Dict with prediction results, or None if ML not available:
        {
            'sky_condition': str,  # Clear, Partly Cloudy or Overcast
            'sky_confidence': float,
            'sky_probabilities': dict,
            'stars_visible': bool,
            'stars_confidence': float,
            'star_density': float,
            'moon_visible': bool,
            'moon_confidence': float,
            'model_version': str,
        }
    """
    if not _init_sky_classifier():
        return None
    
    try:
        # Build metadata dict for model (6 features)
        moon_context = moon_context or {}
        
        metadata = {
            'corner_to_center_ratio': corner_analysis.get('corner_to_center_ratio', 1.0),
            'median_lum': corner_analysis.get('center_med', 0.0),
            'is_astronomical_night': time_context.get('is_astronomical_night', False),
            'hour': time_context.get('hour', 12),
            'moon_illumination': moon_context.get('illumination_pct', 0.0),
            'moon_is_up': moon_context.get('moon_is_up', False),
        }
        
        if getattr(_sky_classifier, 'needs_features', False):
            key, features = _last_roof_features
            if key != id(image_array) or features is None:
                if not _init_roof_classifier():
                    return None
                features = _roof_classifier.predict(image_array).features
            result = _sky_classifier.predict(features)
        else:
            result = _sky_classifier.predict(image_array, metadata)
        
        return {
            'sky_condition': result.sky_condition,
            'sky_confidence': round(float(result.sky_confidence), 4),
            'sky_probabilities': {k: round(v, 4) for k, v in result.sky_probabilities.items()},
            'stars_visible': bool(result.stars_visible),
            'stars_confidence': round(float(result.stars_confidence), 4),
            'star_density': round(float(result.star_density), 4),
            'moon_visible': bool(result.moon_visible),
            'moon_confidence': round(float(result.moon_confidence), 4),
            'model_version': _model_version(_sky_classifier, 'sky_classifier_v1', 'sky_classifier_v2'),
        }
        
    except Exception as e:
        app_logger.error(f"ML Prediction (sky) failed: {e}")
        return None


def get_ml_status() -> dict:
    """
    Get ML prediction system status.
    
    Returns:
        Dict with availability and error info for both models
    """
    _init_roof_classifier()  # Try to init if not done
    _init_sky_classifier()
    
    return {
        'roof_classifier': {
            'available': ROOF_ML_AVAILABLE,
            'error': _roof_classifier_error,
            'model_loaded': _roof_classifier is not None,
        },
        'sky_classifier': {
            'available': SKY_ML_AVAILABLE,
            'error': _sky_classifier_error,
            'model_loaded': _sky_classifier is not None,
        },
    }


# Legacy alias for backward compatibility
ML_AVAILABLE = property(lambda self: ROOF_ML_AVAILABLE)
