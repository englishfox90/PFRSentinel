"""ML contribution frames are downscaled like inference sees them, and the
weather temperature they store is Celsius whatever units the user picked."""
import numpy as np
import pytest

from ml.image_preprocess import resize_for_model
from services.ml_data_collector import MLDataCollector
from ui.controllers.context_fetchers import temperature_in_celsius


def _downscale(img, size=256):
    return MLDataCollector._downscale_image(None, img, size)


@pytest.mark.parametrize("shape", [(1080, 1920), (2160, 3840)])
def test_wide_frame_is_centre_cropped_like_inference(shape):
    rng = np.random.default_rng(0)
    frame = rng.random(shape).astype(np.float32)

    stored = _downscale(frame)

    assert stored.shape == (256, 256)
    assert np.allclose(stored, resize_for_model(frame, 256))


def test_wide_frame_keeps_square_geometry_not_a_squash():
    """A bright square in the middle stays square; the old squash made it 4:7."""
    h, w = 1080, 1920
    frame = np.zeros((h, w), dtype=np.float32)
    cy, cx, half = h // 2, w // 2, 200
    frame[cy - half:cy + half, cx - half:cx + half] = 1.0

    stored = _downscale(frame)

    rows = np.flatnonzero(stored.max(axis=1) > 0.5)
    cols = np.flatnonzero(stored.max(axis=0) > 0.5)
    assert abs(len(rows) - len(cols)) <= 2


def test_square_frame_is_unchanged_by_the_fix():
    rng = np.random.default_rng(2)
    frame = rng.random((3552, 3552)).astype(np.float32)
    block = 3552 // 256
    legacy = frame[:block * 256, :block * 256].reshape(256, block, 256, block).mean(axis=(1, 3))

    assert np.allclose(_downscale(frame), legacy)


def test_small_frame_passes_through():
    frame = np.ones((200, 100), dtype=np.uint16)
    out = _downscale(frame)
    assert out.shape == (200, 100) and out.dtype == np.float32


@pytest.mark.parametrize("value, units, expected", [
    (57.65, "imperial", 14.25),
    (32, "imperial", 0.0),
    (288.15, "standard", 15.0),
    (14.25, "metric", 14.25),
    ("21.5", "metric", 21.5),
    (None, "imperial", None),
    ("n/a", "metric", None),
])
def test_temperature_is_stored_in_celsius(value, units, expected):
    assert temperature_in_celsius(value, units) == expected
