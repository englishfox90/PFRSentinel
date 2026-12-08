"""
Utility functions for ZWO ASI camera operations
"""
import sys
import threading
import numpy as np
from datetime import datetime

# Moved to services/image_stats.py (histogram-based); re-exported for callers.
from services.image_stats import calculate_image_stats  # noqa: F401


class SDKTimeoutError(Exception):
    """A blocking ZWO SDK call exceeded its allotted time and was abandoned."""


def call_with_timeout(fn, timeout: float, hint: str = ""):
    """Run a blocking ZWO SDK C-call with a hard upper bound on wall time.

    ZWO SDK functions are synchronous ctypes calls that hold the GIL for their
    full duration and cannot be interrupted. On a wedged USB device they can
    block indefinitely — pinning the capture thread (so the 3s stop-join never
    completes) and, if the call holds sdk_lock, blocking disconnect()'s close()
    forever, which is the "USB hung until reboot" failure mode.

    This runs ``fn`` on a daemon thread and waits up to ``timeout`` seconds. On
    timeout it raises :class:`SDKTimeoutError`; the worker thread is abandoned
    (a stuck C-call cannot be killed) but, being a daemon, it will not block
    process exit. Converting an unbounded hang into a catchable error lets the
    caller's recovery/retry path run instead of deadlocking.

    A daemon thread is used rather than ThreadPoolExecutor on purpose: the pool
    joins its workers on shutdown (and via an interpreter atexit hook), which a
    truly-wedged call would block forever.
    """
    result = [None]
    exc = [None]

    def _run():
        try:
            result[0] = fn()
        except Exception as e:  # noqa: BLE001 — propagated to caller below
            exc[0] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        msg = f"ZWO SDK call timed out after {timeout:.0f}s"
        if hint:
            msg += f" — {hint}"
        raise SDKTimeoutError(msg)
    if exc[0] is not None:
        raise exc[0]
    return result[0]


def clean_camera_name(name: str) -> str:
    """Strip the ``(Index: N)`` suffix from a stored camera name."""
    if not name:
        return ''
    if '(Index:' in name:
        return name.split('(Index:')[0].strip()
    return name.strip()


def get_selected_camera_name(config) -> str:
    """Name of the currently-selected camera, with legacy-key fallback.

    'zwo_selected_camera_name' is the live key every write path sets;
    'zwo_camera_name' is a legacy default no current path writes, kept only as a
    migration fallback. Centralised so readers don't each re-encode the
    precedence — a missed site silently reads '' and picks the wrong (or a
    zeroed) profile.
    """
    return (config.get('zwo_selected_camera_name', '')
            or config.get('zwo_camera_name', '') or '')


def simple_debayer_rggb(raw_data, width, height):
    """
    Simple Bayer RGGB to RGB conversion using nearest neighbor interpolation
    This is a fallback for when OpenCV is not available

    Args:
        raw_data: Raw Bayer pattern data (numpy array)
        width: Image width
        height: Image height

    Returns:
        RGB image as numpy array (height, width, 3)
    """
    # Reshape to 2D array
    bayer = raw_data.reshape((height, width))

    # Create RGB image
    rgb = np.zeros((height, width, 3), dtype=np.uint8)

    # RGGB pattern (Red at even rows/even cols, Blue at odd rows/odd cols)
    # R at (0,0), G at (0,1) and (1,0), B at (1,1)

    # Red channel - copy from even rows, even columns
    rgb[::2, ::2, 0] = bayer[::2, ::2]  # R positions
    # Interpolate for other positions (simple nearest neighbor)
    rgb[1::2, ::2, 0] = bayer[::2, ::2]  # Copy down
    rgb[::2, 1::2, 0] = bayer[::2, ::2]  # Copy right
    rgb[1::2, 1::2, 0] = bayer[::2, ::2]  # Copy diagonal

    # Green channel - average of two green positions
    rgb[::2, 1::2, 1] = bayer[::2, 1::2]  # G at R row
    rgb[1::2, ::2, 1] = bayer[1::2, ::2]  # G at B row
    rgb[::2, ::2, 1] = (bayer[::2, 1::2].astype(np.uint16) + bayer[1::2, ::2].astype(np.uint16)) // 2  # Interpolate
    rgb[1::2, 1::2, 1] = (bayer[::2, 1::2].astype(np.uint16) + bayer[1::2, ::2].astype(np.uint16)) // 2  # Interpolate

    # Blue channel - copy from odd rows, odd columns
    rgb[1::2, 1::2, 2] = bayer[1::2, 1::2]  # B positions
    # Interpolate for other positions
    rgb[::2, 1::2, 2] = bayer[1::2, 1::2]  # Copy up
    rgb[1::2, ::2, 2] = bayer[1::2, 1::2]  # Copy left
    rgb[::2, ::2, 2] = bayer[1::2, 1::2]  # Copy diagonal

    return rgb


def is_within_scheduled_window(scheduled_capture_enabled, scheduled_start_time, scheduled_end_time):
    """
    Check if current time is within the scheduled capture window.
    Handles overnight captures (e.g., 17:00 - 09:00).
    Returns True if scheduled capture is disabled or if within window.

    Args:
        scheduled_capture_enabled: Whether scheduling is enabled
        scheduled_start_time: Start time string "HH:MM"
        scheduled_end_time: End time string "HH:MM"

    Returns:
        True if within window or scheduling disabled, False otherwise
    """
    if not scheduled_capture_enabled:
        return True  # Always capture if scheduling is disabled

    try:
        now = datetime.now()
        current_time = now.time()

        # Parse start and end times
        start_hour, start_min = map(int, scheduled_start_time.split(':'))
        end_hour, end_min = map(int, scheduled_end_time.split(':'))

        start_time = now.replace(hour=start_hour, minute=start_min, second=0, microsecond=0).time()
        end_time = now.replace(hour=end_hour, minute=end_min, second=0, microsecond=0).time()

        # Check if this is an overnight window (e.g., 17:00 - 09:00)
        if start_time > end_time:
            # Overnight: capture if after start OR before end (exclusive)
            return current_time >= start_time or current_time < end_time
        else:
            # Same day: capture if between start and end (end exclusive)
            return start_time <= current_time < end_time

    except Exception as e:
        from ..logger import app_logger
        app_logger.error(f"Error checking scheduled window: {e}")
        return True  # Default to allowing capture on error


def calculate_brightness(img_array, algorithm='percentile', percentile=75):
    """
    Calculate image brightness using specified algorithm

    Args:
        img_array: Image as numpy array
        algorithm: 'mean', 'median', or 'percentile'
        percentile: Percentile value for percentile algorithm (0-100)

    Returns:
        Brightness value (0-255)
    """
    if algorithm == 'mean':
        return np.mean(img_array)
    elif algorithm == 'median':
        return np.median(img_array)
    elif algorithm == 'percentile':
        return np.percentile(img_array, percentile)
    else:
        return np.mean(img_array)  # Default to mean


def check_clipping(img_array, clipping_threshold=245):
    """
    Check if image has clipped (overexposed) pixels

    Args:
        img_array: Image as numpy array
        clipping_threshold: Pixel value threshold (0-255)

    Returns:
        Tuple of (clipped_percent, is_clipping)
            clipped_percent: Percentage of pixels above threshold
            is_clipping: True if more than 5% of pixels are clipped
    """
    clipped_pixels = np.sum(img_array > clipping_threshold)
    total_pixels = img_array.size
    clipped_percent = (clipped_pixels / total_pixels) * 100
    is_clipping = clipped_percent > 5.0  # Consider clipping if more than 5% of pixels are clipped

    return clipped_percent, is_clipping


def high_byte(rgb16: np.ndarray, dst=None) -> np.ndarray:
    """``(rgb16 >> 8).astype(np.uint8)`` without the full uint16 temporary.

    On a little-endian uint16 array the high byte is every second byte, so a
    strided uint8 view of it copied once gives the same pixels: one 38 MB
    write per 3552 px frame instead of a 76 MB shifted copy plus the cast.
    """
    if (rgb16.dtype == np.uint16 and rgb16.flags.c_contiguous
            and (rgb16.dtype.byteorder == '<'
                 or (rgb16.dtype.byteorder == '=' and sys.byteorder == 'little'))):
        view = rgb16.view(np.uint8)[..., 1::2]
        if dst is not None:
            np.copyto(dst, view)
            return dst
        return np.ascontiguousarray(view)
    return _write_dst((rgb16 >> 8).astype(np.uint8), dst)


def _write_dst(src: np.ndarray, dst) -> np.ndarray:
    """Write src into dst and return dst; return src unchanged when dst is None."""
    if dst is not None:
        np.copyto(dst, src)
        return dst
    return src


def _passthrough_rgb(raw_data, width, height, bayer_pattern, bit_depth, return_raw16,
                     dst_rgb8, dst_rgb16):
    dtype = np.uint16 if bit_depth == 16 else np.uint8
    if bayer_pattern == 'RGB':
        img_rgb = np.frombuffer(raw_data, dtype=dtype).reshape((height, width, 3)).copy()
    else:
        plane = np.frombuffer(raw_data, dtype=dtype).reshape((height, width))
        img_rgb = np.repeat(plane[:, :, None], 3, axis=2)
    if bit_depth == 16:
        img_rgb_raw16 = _write_dst(img_rgb, dst_rgb16) if return_raw16 else None
        return high_byte(img_rgb, dst_rgb8), img_rgb_raw16
    return _write_dst(img_rgb, dst_rgb8), None


def debayer_raw_image(raw_data, width, height, bayer_pattern='BGGR', bit_depth=8, return_raw16=False,
                      dst_rgb8=None, dst_rgb16=None):
    """
    Convert raw Bayer data to RGB using OpenCV (or fallback).

    Args:
        raw_data: Raw byte data from camera
        width: Image width
        height: Image height
        bayer_pattern: Bayer pattern string (RGGB, BGGR, GRBG, GBRG)
        bit_depth: Bit depth of raw data (8 for RAW8, 16 for RAW16)
        return_raw16: If True and bit_depth=16, include the full uint16 RGB in tuple
        dst_rgb8: Optional pre-allocated (H,W,3) uint8 array to write 8-bit result into
        dst_rgb16: Optional pre-allocated (H,W,3) uint16 array to write 16-bit result into

    Returns:
        tuple: (img_rgb_uint8, img_rgb_raw16_or_None)
            - img_rgb_uint8: Always uint8 RGB array for display/processing pipeline
            - img_rgb_raw16_or_None: uint16 RGB if bit_depth=16 AND return_raw16=True, else None

    ``'MONO'`` (one plane, grey copied to R=G=B) and ``'RGB'`` (three planes,
    row-major H*W*3, as an Alpaca SensorType Color camera delivers) are not
    mosaics and skip the debayer.
    """
    if bayer_pattern in ('MONO', 'RGB'):
        return _passthrough_rgb(raw_data, width, height, bayer_pattern, bit_depth,
                                return_raw16, dst_rgb8, dst_rgb16)
    if bit_depth == 16:
        img_array = np.frombuffer(raw_data, dtype=np.uint16).reshape((height, width))
    else:
        img_array = np.frombuffer(raw_data, dtype=np.uint8).reshape((height, width))

    try:
        import cv2
        bayer_map = {
            'RGGB': cv2.COLOR_BayerRG2RGB,
            'BGGR': cv2.COLOR_BayerBG2RGB,
            'GRBG': cv2.COLOR_BayerGR2RGB,
            'GBRG': cv2.COLOR_BayerGB2RGB
        }
        bayer_code = bayer_map.get(bayer_pattern, cv2.COLOR_BayerBG2RGB)
        img_rgb = cv2.cvtColor(img_array, bayer_code)  # cv2 always allocates internally

        if bit_depth == 16:
            img_rgb_raw16 = _write_dst(img_rgb, dst_rgb16) if return_raw16 else None
            # The high byte, never / 257: that promotes to a ~304 MB float64.
            img_rgb = high_byte(img_rgb, dst_rgb8)
        else:
            img_rgb_raw16 = None
            img_rgb = _write_dst(img_rgb, dst_rgb8)

        return img_rgb, img_rgb_raw16
    except ImportError:
        result = simple_debayer_rggb(img_array, width, height)
        if dst_rgb8 is not None:
            np.copyto(dst_rgb8, result)
            result = dst_rgb8
        return result, None


def apply_white_balance(img_rgb, wb_config):
    """
    Apply software white balance adjustments to RGB image.

    Args:
        img_rgb: RGB numpy array
        wb_config: Dict with white balance settings

    Returns:
        Adjusted RGB numpy array
    """
    if not wb_config:
        return img_rgb

    wb_mode = wb_config.get('mode', 'asi_auto')

    if wb_mode == 'gray_world':
        from services.color_balance import apply_gray_world_robust
        # RGB in place of the old RGB→BGR→RGB round trip: two full-frame
        # copies per capture for nothing (issue #191).
        return apply_gray_world_robust(
            img_rgb,
            low_pct=wb_config.get('gray_world_low_pct', 5),
            high_pct=wb_config.get('gray_world_high_pct', 95),
            channel_order='rgb',
        )

    elif wb_mode == 'manual' and wb_config.get('apply_software_gains', False):
        from services.color_balance import apply_manual_gains
        return apply_manual_gains(
            img_rgb,
            red_gain=wb_config.get('manual_red_gain', 1.0),
            blue_gain=wb_config.get('manual_blue_gain', 1.0),
            channel_order='rgb',
        )

    return img_rgb
