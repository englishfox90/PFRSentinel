"""``color_balance`` — banded gray world and manual gains (issue #191).

The whole-frame versions below are the pre-#191 code, kept as the reference.
The banded rewrite must compute the same gains, give the same pixels without
dither (within one level: the gain is applied in float32), keep the dither a
triangular +-1 level, and hold a fraction of the old peak.
"""
import tracemalloc

import cv2
import numpy as np
import pytest

from services import color_balance
from services.camera.camera_utils import apply_white_balance


def _old_gray_world_gains(img_bgr, low_pct=5, high_pct=95):
    img = img_bgr.astype(np.float32)
    b, g, r = cv2.split(img)
    intensity = 0.299 * r + 0.587 * g + 0.114 * b
    low = np.percentile(intensity, low_pct)
    high = np.percentile(intensity, high_pct)
    mask = (intensity >= low) & (intensity <= high)
    if np.count_nonzero(mask) < 100:
        mask = np.ones_like(intensity, dtype=bool)
    avg_r, avg_g, avg_b = np.mean(r[mask]), np.mean(g[mask]), np.mean(b[mask])
    target = (avg_r + avg_g + avg_b) / 3.0
    return target / (avg_r + 1e-6), target / (avg_g + 1e-6), target / (avg_b + 1e-6)


def _old_apply(img_bgr, gains_rgb):
    img = img_bgr.astype(np.float32)
    b, g, r = cv2.split(img)
    r *= gains_rgb[0]
    g *= gains_rgb[1]
    b *= gains_rgb[2]
    return np.clip(cv2.merge([b, g, r]), 0, 255).astype(np.uint8)


def _old_gray_world_full(img_bgr):
    img = img_bgr.astype(np.float32)
    b, g, r = cv2.split(img)
    intensity = 0.299 * r + 0.587 * g + 0.114 * b
    low, high = np.percentile(intensity, 5), np.percentile(intensity, 95)
    mask = (intensity >= low) & (intensity <= high)
    avg = [np.mean(c[mask]) for c in (r, g, b)]
    target = sum(avg) / 3.0
    gains = [target / (a + 1e-6) for a in avg]
    r *= gains[0]
    g *= gains[1]
    b *= gains[2]
    if max(gains) > 1.05:
        for c in (r, g, b):
            c += np.random.uniform(-0.5, 0.5, c.shape) + np.random.uniform(-0.5, 0.5, c.shape)
    return np.clip(cv2.merge([b, g, r]), 0, 255).astype(np.uint8)


def _sky(height, width, seed=1, cast=(1.0, 1.25, 0.8)):
    """A dim, colour-cast sky with stars, BGR."""
    rng = np.random.default_rng(seed)
    base = rng.normal(40, 8, (height, width)).clip(0, 255)
    img = np.stack([base * cast[2], base * cast[1], base * cast[0]], -1)
    ys, xs = rng.integers(0, height, 200), rng.integers(0, width, 200)
    img[ys, xs] = 250
    return img.clip(0, 255).astype(np.uint8)


@pytest.mark.parametrize('size', [(7, 13), (300, 301), (600, 257)])
@pytest.mark.parametrize('pcts', [(5, 95), (0, 100), (20, 80)])
def test_gains_match_the_whole_frame_version(size, pcts):
    img = _sky(*size)
    old = _old_gray_world_gains(img, *pcts)
    new = color_balance.gray_world_gains(img, *pcts)
    assert np.allclose(new, old, rtol=1e-4)


def test_too_few_midtones_falls_back_to_every_pixel():
    img = np.zeros((20, 20, 3), dtype=np.uint8)
    img[..., 2] = 50
    old = _old_gray_world_gains(img)
    assert np.allclose(color_balance.gray_world_gains(img), old, rtol=1e-4)


def test_rgb_order_is_the_bgr_result_mirrored():
    bgr = _sky(300, 301)
    rgb = np.ascontiguousarray(bgr[..., ::-1])
    gains_bgr = color_balance.gray_world_gains(bgr)
    gains_rgb = color_balance.gray_world_gains(rgb, channel_order='rgb')
    assert np.allclose(gains_bgr, gains_rgb)
    out_bgr = color_balance._apply_gains(bgr, color_balance._in_order(*gains_bgr, 'bgr'), None, None)
    out_rgb = color_balance._apply_gains(rgb, color_balance._in_order(*gains_rgb, 'rgb'), None, None)
    assert np.array_equal(out_bgr[..., ::-1], out_rgb)


def test_undithered_pixels_match_within_one_level():
    img = _sky(600, 257)
    gains = color_balance.gray_world_gains(img)
    new = color_balance._apply_gains(img, color_balance._in_order(*gains, 'bgr'), None, None)
    old = _old_apply(img, gains)
    assert np.abs(new.astype(int) - old.astype(int)).max() <= 1


def test_dither_is_triangular_within_one_level():
    img = np.full((512, 512, 3), 100, dtype=np.uint8)
    rng = np.random.default_rng(3)
    out = color_balance._apply_gains(img, [1.2, 1.2, 1.2], 1.0, rng).astype(int)
    assert out.min() >= 119 and out.max() <= 121
    assert abs(out.mean() - 120.0) < 0.6


def test_gray_world_balances_a_colour_cast():
    out = color_balance.apply_gray_world_robust(_sky(400, 400), rng=np.random.default_rng(1))
    means = out[100:300, 100:300].reshape(-1, 3).mean(axis=0)
    assert np.ptp(means) < 1.5


def test_manual_gains_scale_red_and_blue_only():
    img = np.full((64, 64, 3), 100, dtype=np.uint8)
    out = color_balance.apply_manual_gains(img, red_gain=0.5, blue_gain=0.8)
    assert (out[..., 2] == 50).all() and (out[..., 0] == 80).all() and (out[..., 1] == 100).all()
    dithered = color_balance.apply_manual_gains(img, 1.5, 1.0, rng=np.random.default_rng(2))
    assert (dithered[..., 1] == 100).all()
    assert 149 <= dithered[..., 2].min() and dithered[..., 2].max() <= 151


def test_apply_white_balance_works_on_rgb_without_a_round_trip():
    rgb = np.ascontiguousarray(_sky(300, 300)[..., ::-1])
    cfg = {'mode': 'gray_world', 'gray_world_low_pct': 5, 'gray_world_high_pct': 95}
    out = apply_white_balance(rgb, cfg)
    gains = color_balance.gray_world_gains(rgb, channel_order='rgb')
    expected = color_balance._apply_gains(rgb, color_balance._in_order(*gains, 'rgb'), None, None)
    assert out.shape == rgb.shape and out.dtype == np.uint8
    assert np.abs(out.astype(int) - expected.astype(int)).max() <= 1


@pytest.mark.slow
def test_full_frame_peak_is_a_fraction_of_the_old():
    """3552 px RGB8: the old version peaked at several frames' worth of
    float32 / float64 temporaries on the camera thread."""
    img = _sky(3552, 3552)

    def peak(fn):
        tracemalloc.start()
        fn(img)
        _, top = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return top / 1e6

    old_peak = peak(_old_gray_world_full)
    new_peak = peak(lambda i: color_balance.apply_gray_world_robust(i))
    assert new_peak <= 0.25 * old_peak, f"new {new_peak:.0f} MB vs old {old_peak:.0f} MB"
    assert new_peak <= 3 * img.nbytes / 1e6
