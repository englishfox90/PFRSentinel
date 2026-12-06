"""Per-channel (unlinked) RGB stretch, one plane and one band at a time.

The default stretch settings — unlinked channels, dark-scene channel
normalisation, SCNR — used to run on the whole float32 frame and build a
dozen full-frame temporaries along the way: ~530 MB above the frame for a
2664 px RGB image, which on a 3552 px all-sky camera was most of the
process's 1.5-2.3 GB per-frame peak (issue #191). Only the whole-plane
reductions (median, MAD, 1st percentile, post-clip median) need a full plane;
everything else is elementwise. So each channel is built as one float32
plane, its statistics taken, and the clip / MTF evaluated in row bands into
that same plane. Only the three stretched planes (what SCNR reads) outlive a
channel, and the 8-bit output is written band by band.

Every expression is transcribed from ``image_stretch._stretch_channel`` /
``_normalize_channel_medians`` / ``_apply_scnr`` operator for operator: under
NEP 50 the result dtype depends on whether a scalar is a Python or a NumPy
float, and some intermediates here are float64 only for that reason. The
output is byte-identical to the whole-frame path (``tests/test_image_stretch``
pins it to the frozen reference). Only SCNR's debug-log statistics are taken
on every fourth row: they are never applied to a pixel.
"""
import numpy as np

from .logger import app_logger

_LOG_STRIDE = 4


def _channel_plane(source, c):
    """Channel ``c`` of ``source`` as a float32 [0, 1] plane, built band by band."""
    plane = np.empty(source.shape[:2], dtype=np.float32)
    for start, stop in source.bands():
        plane[start:stop] = source.band(start, stop)[:, :, c]
    return plane


def _normalisation_scales(source):
    """Per-channel scale of ``_normalize_channel_medians`` (None = leave alone)."""
    medians = []
    for c in range(3):
        medians.append(np.median(_channel_plane(source, c)))
    r_median, g_median, b_median = medians
    target_median = 0.299 * r_median + 0.587 * g_median + 0.114 * b_median
    min_median = 0.001

    app_logger.debug(f"Dark scene normalization: R={r_median:.4f}, G={g_median:.4f}, B={b_median:.4f}")
    app_logger.debug(f"  Luminance target: {target_median:.4f}")

    scales = []
    for median, name in zip(medians, 'RGB'):
        if median <= min_median:
            scales.append(None)
            continue
        scale = target_median / median
        scale = 1.0 + 0.5 * (scale - 1.0)
        scales.append(scale)
        app_logger.debug(f"  {name} scaled by {scale:.3f}")
    return scales


def _clip_band_preserving_blacks(band, true_black, effective_black_point):
    result = np.zeros_like(band)
    is_black = band <= true_black
    is_normal = band > effective_black_point
    is_transition = ~is_black & ~is_normal
    result[is_black] = 0.0

    if np.any(is_transition):
        t = (band[is_transition] - true_black) / (effective_black_point - true_black + 1e-10)
        t = t * t * (3 - 2 * t)
        stretched_val = (band[is_transition] - effective_black_point) / (1.0 - effective_black_point)
        stretched_val = np.clip(stretched_val, 0, 1)
        result[is_transition] = t * stretched_val

    if np.any(is_normal):
        normal_vals = np.clip(band[is_normal], effective_black_point, 1.0)
        result[is_normal] = (normal_vals - effective_black_point) / (1.0 - effective_black_point)
    return result


def _stretch_plane(plane, source, target_median, channel_name, preserve_blacks,
                   black_point, shadow_aggressiveness):
    """``_stretch_channel`` on an owned float32 plane; returns the float32 result
    (``plane`` itself, overwritten, unless the clip runs in float64)."""
    from .image_stretch import _calculate_mtf_midtone, mtf_stretch

    median = np.median(plane)
    deviation = plane - median
    np.abs(deviation, out=deviation)
    mad = np.median(deviation, overwrite_input=True)
    del deviation
    mad = max(mad, 0.001)

    shadow_clip = max(0.0, median - shadow_aggressiveness * mad)
    shadow_clip = min(shadow_clip, median * 0.8)
    effective_black_point = max(shadow_clip, black_point)

    app_logger.debug(f"Auto-stretch {channel_name}: median={median:.4f}, MAD={mad:.4f}, "
                     f"shadow_clip={shadow_clip:.4f}, effective_bp={effective_black_point:.4f}")

    clipped = plane
    if preserve_blacks and effective_black_point > 0:
        true_black = np.percentile(plane, 1)
        for start, stop in source.bands():
            plane[start:stop] = _clip_band_preserving_blacks(
                plane[start:stop], true_black, effective_black_point)
    elif effective_black_point > 0:
        # The whole-frame version's dtype here follows the scalars (float64
        # when the black point is a NumPy float64), and the post-clip median
        # and MTF then run in that dtype — so keep it rather than rounding
        # back into the float32 plane early.
        clipped = None
        for start, stop in source.bands():
            band = np.clip(plane[start:stop], effective_black_point, 1.0)
            band = (band - effective_black_point) / (1.0 - effective_black_point)
            if clipped is None:
                clipped = plane if band.dtype == plane.dtype else np.empty(plane.shape, band.dtype)
            clipped[start:stop] = band

    current_median = np.median(clipped)
    if abs(current_median - target_median) < 0.01 or current_median < 0.0001:
        midtone = None
    else:
        midtone = _calculate_mtf_midtone(current_median, target_median)
        app_logger.debug(f"MTF {channel_name}: post-clip_median={current_median:.4f}, midtone={midtone:.4f}")

    for start, stop in source.bands():
        values = clipped[start:stop]
        plane[start:stop] = mtf_stretch(values, midtone) if midtone is not None else values
    return plane


def _log_scnr(g, neutral_rows, new_g_rows, amount):
    green_excess = np.median(np.maximum(g - neutral_rows, 0))
    correction_pct = (1.0 - np.median(new_g_rows) / (np.median(g) + 1e-10)) * 100
    app_logger.debug(
        f"SCNR: amount={amount:.0%}, green_excess={green_excess:.4f}, "
        f"median_reduction={correction_pct:.1f}%"
    )


def stretch_unlinked_rgb_to_uint8(source, target_median, preserve_blacks=True,
                                  black_point=0.0, shadow_aggressiveness=2.8,
                                  normalize=False, scnr_amount=0.0):
    """Banded equivalent of the unlinked branch of ``auto_stretch_image``:
    optional dark-scene normalisation, ``_stretch_channel`` per channel,
    optional SCNR, then ``* 255`` and the uint8 cast. Returns ``(H, W, 3)``
    uint8, byte-identical to the whole-frame path."""
    scales = _normalisation_scales(source) if normalize else (None, None, None)

    planes = []
    for c, name in enumerate('RGB'):
        plane = _channel_plane(source, c)
        if scales[c] is not None:
            np.multiply(plane, scales[c], out=plane)
            np.clip(plane, 0.0, 1.0, out=plane)
        planes.append(_stretch_plane(plane, source, target_median, name, preserve_blacks,
                                     black_point, shadow_aggressiveness))
    r, g, b = planes

    amount = None
    if scnr_amount > 0:
        amount = np.clip(scnr_amount, 0.0, 1.0)
        rows = slice(None, None, _LOG_STRIDE)
        neutral_rows = (r[rows] + b[rows]) * 0.5
        new_g_rows = (g[rows] * (1.0 - amount)
                      + np.minimum(g[rows], neutral_rows) * amount)
        _log_scnr(g[rows], neutral_rows, new_g_rows, amount)
        del neutral_rows, new_g_rows

    height, width = r.shape
    out = np.empty((height, width, 3), dtype=np.uint8)
    for start, stop in source.bands():
        band = np.empty((stop - start, width, 3), dtype=np.float32)
        band[:, :, 0] = r[start:stop]
        band[:, :, 2] = b[start:stop]
        g_band = g[start:stop]
        if amount is not None:
            neutral = (r[start:stop] + b[start:stop]) * 0.5
            corrected_g = np.minimum(g_band, neutral)
            band[:, :, 1] = g_band * (1.0 - amount) + corrected_g * amount
        else:
            band[:, :, 1] = g_band
        np.multiply(band, 255.0, out=band)
        out[start:stop] = band.astype(np.uint8)
    return out
