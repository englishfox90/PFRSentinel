"""
Whole-frame brightness statistics from one histogram.

Every camera frame's metadata carries mean / median / min / max / std /
p25 / p75 / p95 of the displayed pixels. Computed directly with numpy on a
3552 px RGB frame (38 M values) that cost a 300 MB float64 temporary for
``np.std`` plus a full copy per ``np.percentile`` call — ~1 s and the largest
single allocation of each frame (issue #191 memory profile, 2026-12-08).

For integer pixels the histogram holds everything those numbers need, so
they are read off 256 (uint8) or 65536 (uint16) bins instead: a few kB, and
the same values — percentiles use numpy's default linear interpolation
between the two order statistics either side, exactly as ``np.percentile``.
Other dtypes keep the direct numpy path.
"""
import numpy as np

_PERCENTILES = (25, 50, 75, 95)


# cv2.calcHist counts in float32, exact only up to 2**24 per bin; a dark
# 3552 px RGB frame (37.9 M values) can put more than that in one bin and
# move a percentile. Each band stays under it; the sum is float64.
_BAND_VALUES = 1 << 24


def _histogram(img: np.ndarray):
    """Counts per value (float64) for uint8 / uint16 input, else None."""
    if img.dtype == np.uint8:
        bins = 256
    elif img.dtype == np.uint16:
        bins = 65536
    else:
        return None
    flat = np.ascontiguousarray(img).reshape(-1, 1)
    counts = np.zeros(bins, dtype=np.float64)
    try:
        import cv2
        for start in range(0, flat.shape[0], _BAND_VALUES):
            counts += cv2.calcHist([flat[start:start + _BAND_VALUES]], [0], None,
                                   [bins], [0, bins]).ravel()
    except ImportError:
        # np.histogram works in fixed-size blocks: small temporaries too.
        counts = np.histogram(flat, bins=bins, range=(0, bins))[0].astype(np.float64)
    return counts


def _percentile(cumulative: np.ndarray, n: int, q: float) -> np.float64:
    """``np.percentile(values, q)`` (linear) from the cumulative counts."""
    pos = (n - 1) * q / 100.0
    lo_rank = np.floor(pos)
    lo = np.searchsorted(cumulative, lo_rank, side='right')
    hi = np.searchsorted(cumulative, np.ceil(pos), side='right')
    return np.float64(lo + (hi - lo) * (pos - lo_rank))


def _direct_stats(img: np.ndarray) -> dict:
    return {
        'mean': np.mean(img),
        'median': np.median(img),
        'min': int(np.min(img)),
        'max': int(np.max(img)),
        'std_dev': np.std(img),
        'p25': np.percentile(img, 25),
        'p75': np.percentile(img, 75),
        'p95': np.percentile(img, 95),
    }


def calculate_image_stats(img_array) -> dict:
    """Brightness statistics of every value in ``img_array`` (all channels
    together): mean, median, min, max, std_dev (population), p25, p75, p95."""
    img = np.asarray(img_array)
    counts = _histogram(img) if img.size else None
    if counts is None:
        return _direct_stats(img)

    n = img.size
    values = np.arange(counts.size, dtype=np.float64)
    occupied = np.flatnonzero(counts)
    mean = float(counts @ values) / n
    variance = float(counts @ np.square(values - mean)) / n
    cumulative = np.cumsum(counts)
    p25, median, p75, p95 = (_percentile(cumulative, n, q) for q in _PERCENTILES)
    return {
        'mean': np.float64(mean),
        'median': median,
        'min': int(occupied[0]),
        'max': int(occupied[-1]),
        'std_dev': np.float64(np.sqrt(variance)),
        'p25': p25,
        'p75': p75,
        'p95': p95,
    }
