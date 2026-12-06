"""The banded unlinked stretch (``services/image_stretch_unlinked.py``, issue #191).

The default stretch settings — unlinked channels, dark-scene normalisation,
SCNR — used to run on the whole float32 frame. Every combination must stay
byte-identical to the frozen full-frame reference, including with one-row
bands so every band boundary falls inside the image, and a full ASI676MC
frame must stretch far under the old peak.
"""
import numpy as np
import pytest
from PIL import Image

import services.image_stretch_chunked as chunked
from services.config_defaults import DEFAULT_CONFIG
from services.image_stretch import auto_stretch_image
from services.logger import app_logger
from tests.reference.image_stretch_v371 import auto_stretch_image as reference_stretch
from tests.test_image_stretch import (
    FRAME_MAKERS, SMALL_SIZES, _as_pil, _config, _production_frame, _traced,
    assert_identical, dark_sky_frame,
)

DEFAULTS = {k: v for k, v in DEFAULT_CONFIG['auto_stretch'].items() if k != 'enabled'}


@pytest.fixture(autouse=True)
def quiet_stretch_logging(monkeypatch):
    monkeypatch.setattr(app_logger, 'debug', lambda *args, **kwargs: None)


@pytest.fixture
def single_row_bands(monkeypatch):
    monkeypatch.setattr(chunked, 'BAND_TARGET_BYTES', 1)


def _unlinked(**overrides):
    return _config(linked_stretch=False, **overrides)


@pytest.mark.parametrize('maker', FRAME_MAKERS, ids=[m.__name__ for m in FRAME_MAKERS])
@pytest.mark.parametrize('size', SMALL_SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
@pytest.mark.parametrize('scnr_amount', [0.0, 0.46, 1.0])
@pytest.mark.parametrize('normalize', [False, True])
def test_every_unlinked_option_matches_reference(maker, size, scnr_amount, normalize):
    raw = maker(*size)
    config = _unlinked(scnr_amount=scnr_amount, normalize_channels=normalize,
                       dark_scene_threshold=0.12)
    assert_identical(_as_pil(raw), config, raw_16bit=raw)
    assert_identical(_as_pil(raw), config)


@pytest.mark.parametrize('preserve_blacks', [True, False])
@pytest.mark.parametrize('black_point', [0.0, 0.02, 0.1])
@pytest.mark.parametrize('shadow_aggressiveness', [1.0, 1.8, 5.0])
def test_clip_branches_match_reference(preserve_blacks, black_point, shadow_aggressiveness):
    """Covers the float64 clip (no black preservation, NumPy black point) and
    the float32 one, and both with and without the MTF."""
    raw = dark_sky_frame(61, 97)
    config = _unlinked(preserve_blacks=preserve_blacks, black_point=black_point,
                       shadow_aggressiveness=shadow_aggressiveness, scnr_amount=0.46,
                       normalize_channels=True, dark_scene_threshold=0.12)
    assert_identical(_as_pil(raw), config, raw_16bit=raw)
    assert_identical(_as_pil(raw), config)


@pytest.mark.parametrize('maker', FRAME_MAKERS, ids=[m.__name__ for m in FRAME_MAKERS])
@pytest.mark.parametrize('size', SMALL_SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
def test_single_row_bands_match_reference(single_row_bands, maker, size):
    raw = maker(*size)
    assert_identical(_as_pil(raw), DEFAULTS, raw_16bit=raw)
    assert_identical(_as_pil(raw), DEFAULTS)


def _whole_frame_unlinked(img, config):
    """The current whole-frame unlinked branch, composed from its own helpers.
    The frozen reference predates the 0.02 target floor (issue #13), so a
    target under 0.05 is compared against this instead."""
    import services.image_stretch as stretch
    from PIL import ImageEnhance
    arr = np.array(img, dtype=np.float32)
    arr /= 255.0
    target = np.clip(config['target_median'], stretch.TARGET_MEDIAN_MIN, 0.95)
    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    if config['normalize_channels'] and np.median(lum) < config['dark_scene_threshold']:
        arr = stretch._normalize_channel_medians(arr)
    out = np.zeros_like(arr)
    for c in range(3):
        out[:, :, c] = stretch._stretch_channel(
            arr[:, :, c], target, '', config['preserve_blacks'],
            np.clip(config['black_point'], 0.0, 0.1),
            np.clip(config['shadow_aggressiveness'], 1.0, 5.0))
    if config['scnr_amount'] > 0:
        out = stretch._apply_scnr(out, config['scnr_amount'])
    np.multiply(out, 255.0, out=out)
    result = Image.fromarray(out.astype(np.uint8), mode='RGB')
    return ImageEnhance.Color(result).enhance(config['saturation_boost'])


@pytest.mark.parametrize('target', [0.02, 0.04])
def test_reporter_settings_match_whole_frame_path(single_row_bands, target):
    """The #191 reporter's settings (target 0.04, normalise, SCNR 0.93, 8-bit)."""
    img = _as_pil(dark_sky_frame(97, 61))
    config = _unlinked(target_median=target, shadow_aggressiveness=3.0, saturation_boost=1.4,
                       normalize_channels=True, dark_scene_threshold=0.05, scnr_amount=0.93)
    expected = _whole_frame_unlinked(img, config)
    assert np.array_equal(np.asarray(auto_stretch_image(img, config)), np.asarray(expected))


def test_caller_frame_is_not_mutated():
    raw = dark_sky_frame(33, 17)
    img = _as_pil(raw)
    before = np.asarray(img).copy()
    auto_stretch_image(img, DEFAULTS)
    assert np.array_equal(np.asarray(img), before)


@pytest.mark.slow
def test_default_settings_full_frame_peak_memory():
    """A full ASI676MC frame with the default settings: identical output, and
    the peak a fraction of the whole-frame path's (2.3 GB of process peak on
    the #191 reporter's machine came mostly from here)."""
    raw = _production_frame()
    img = Image.fromarray((raw // 257).astype(np.uint8), 'RGB')

    expected, ref_peak, _ = _traced(reference_stretch, img, DEFAULTS, None)
    actual, new_peak, _ = _traced(auto_stretch_image, img, DEFAULTS, None)

    assert np.array_equal(actual, expected)
    app_logger.info(f"Unlinked stretch peak at 3552 px: {new_peak:.0f} MB "
                    f"(whole-frame reference {ref_peak:.0f} MB)")
    assert new_peak <= 0.4 * ref_peak, (
        f"banded peak {new_peak:.0f} MB is not under 40% of the reference {ref_peak:.0f} MB")
