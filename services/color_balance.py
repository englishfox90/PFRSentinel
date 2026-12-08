"""
Color balance / white balance algorithms

Both run on every camera frame (``camera_utils.apply_white_balance``), on the
full-resolution image before the processor sees it. They work one band of
rows at a time: the whole-frame version held a float32 copy, its three split
channels, the intensity plane, two percentile copies and six float64 dither
planes at once — several hundred MB per 3552 px frame, and the only place
PostHog has ever recorded an allocation failure (issue #191).
"""
import numpy as np

# Rows per band: ~4 MB of float32 at 3552 px wide.
_BAND_ROWS = 256

# Index of (red, green, blue) for each channel order.
_ORDER = {'bgr': (2, 1, 0), 'rgb': (0, 1, 2)}


def _bands(height):
    for start in range(0, height, _BAND_ROWS):
        yield start, min(start + _BAND_ROWS, height)


def _apply_gains(img, gains, dither, rng):
    """``clip(img * gains + triangular dither, 0, 255)`` as uint8, band by band.

    ``gains`` is per channel in ``img``'s own order. The dither is the sum of
    two uniform(-0.5, 0.5) draws — a triangular PDF on (-1, 1) that hides the
    banding a gain leaves after rounding — drawn per band in float32.
    """
    gains = np.asarray(gains, dtype=np.float32)
    out = np.empty_like(img)
    for start, stop in _bands(img.shape[0]):
        band = img[start:stop].astype(np.float32)
        band *= gains
        if dither is not None:
            noise = rng.random(band.shape, dtype=np.float32)
            noise += rng.random(band.shape, dtype=np.float32)
            noise -= 1.0
            noise *= dither
            band += noise
            del noise
        np.clip(band, 0, 255, out=band)
        out[start:stop] = band.astype(np.uint8)
    return out


def gray_world_gains(img: np.ndarray, low_pct: float = 5, high_pct: float = 95,
                     channel_order: str = 'bgr'):
    """(red, green, blue) gains equalising the channel means of the mid-tone
    pixels (intensity between the two percentiles)."""
    ri, gi, bi = _ORDER[channel_order]
    height = img.shape[0]

    def band_intensity(start, stop):
        band = img[start:stop].astype(np.float32)
        return (0.299 * band[:, :, ri] + 0.587 * band[:, :, gi]
                + 0.114 * band[:, :, bi])

    intensity = np.empty(img.shape[:2], dtype=np.float32)
    for start, stop in _bands(height):
        intensity[start:stop] = band_intensity(start, stop)
    # overwrite_input: percentile partitions this plane instead of a 50 MB
    # copy of it. The mask pass below recomputes each band's intensity with
    # the same arithmetic, so it sees exactly the values ranked here.
    low, high = np.percentile(intensity, [low_pct, high_pct], overwrite_input=True)
    del intensity

    sums = np.zeros(3, dtype=np.float64)
    count = 0
    for start, stop in _bands(height):
        band = band_intensity(start, stop)
        mask = (band >= low) & (band <= high)
        count += int(np.count_nonzero(mask))
        sums += img[start:stop][mask].sum(axis=0, dtype=np.float64)

    # Fallback in case the mid-tones are too few to judge: every pixel.
    if count < 100:
        count = img.shape[0] * img.shape[1]
        sums = img.reshape(-1, img.shape[2]).sum(axis=0, dtype=np.float64)

    means = sums / max(count, 1)
    avg_r, avg_g, avg_b = means[ri], means[gi], means[bi]
    target = (avg_r + avg_g + avg_b) / 3.0
    return (target / (avg_r + 1e-6), target / (avg_g + 1e-6), target / (avg_b + 1e-6))


def _in_order(red, green, blue, channel_order):
    ri, gi, bi = _ORDER[channel_order]
    gains = [0.0, 0.0, 0.0]
    gains[ri], gains[gi], gains[bi] = red, green, blue
    return gains


def apply_gray_world_robust(img_bgr: np.ndarray,
                            low_pct: float = 5,
                            high_pct: float = 95,
                            channel_order: str = 'bgr',
                            rng=None) -> np.ndarray:
    """
    Robust Gray World white balance.
    - Ignores extremes based on intensity percentiles.
    - Uses masked means for each channel.

    Args:
        img_bgr: Input image (uint8), BGR unless ``channel_order='rgb'``
        low_pct: Lower percentile for intensity masking (0-20)
        high_pct: Upper percentile for intensity masking (80-100)

    Returns:
        White-balanced uint8 image in the same channel order
    """
    gain_r, gain_g, gain_b = gray_world_gains(img_bgr, low_pct, high_pct, channel_order)
    # Dither only when a significant gain was applied.
    dither = 1.0 if max(gain_r, gain_g, gain_b) > 1.05 else None
    return _apply_gains(img_bgr, _in_order(gain_r, gain_g, gain_b, channel_order), dither,
                        rng if rng is not None else np.random.default_rng())


def apply_manual_gains(img_bgr: np.ndarray,
                       red_gain: float,
                       blue_gain: float,
                       channel_order: str = 'bgr',
                       rng=None) -> np.ndarray:
    """
    Apply manual red/blue gains for white balance with dithering to reduce banding.

    Args:
        img_bgr: Input image (uint8), BGR unless ``channel_order='rgb'``
        red_gain: Multiplier for red channel (0.1-4.0)
        blue_gain: Multiplier for blue channel (0.1-4.0)

    Returns:
        White-balanced uint8 image in the same channel order
    """
    # Green is never dithered, so its noise term is zero.
    ri, gi, bi = _ORDER[channel_order]
    dither = None
    if red_gain > 1.0 or blue_gain > 1.0:
        dither = np.zeros(3, dtype=np.float32)
        dither[ri] = dither[bi] = 1.0
    return _apply_gains(img_bgr, _in_order(red_gain, 1.0, blue_gain, channel_order), dither,
                        rng if rng is not None else np.random.default_rng())
