"""Cosmetic star sharpening via a single-pass unsharp mask.

This is purely cosmetic enhancement — it increases edge contrast to make
slightly trailed stars appear crisper. It does NOT recover detail lost to
star trailing or atmospheric seeing.

Typical call in the pipeline (before overlay rendering):

    from services.sharpening import apply_unsharp_mask
    img = apply_unsharp_mask(img, radius=1.5, amount=80, threshold=3)
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageChops, ImageFilter

# A pixel with any band above this is treated as clipped and left unsharpened.
SATURATION_LEVEL = 250


def apply_unsharp_mask(
    frame: "Image.Image | np.ndarray",
    radius: float = 1.5,
    amount: int = 80,
    threshold: int = 3,
) -> "Image.Image | np.ndarray":
    """Apply a single-pass unsharp mask to improve perceived star sharpness.

    Pixels where any channel exceeds 250 in the original (saturated regions
    such as the Moon or bright planets) are restored from the original so
    sharpening haloes are not added to already-clipped areas.

    The input is never modified in place; a copy is always returned.

    Args:
        frame: Input frame as PIL Image (RGB or RGBA) or numpy uint8 array.
        radius: Gaussian blur radius in pixels. Wider radii affect larger
            features; keep <= 2 for star sharpening. Default 1.5.
        amount: Sharpening strength on Pillow's 0-500 scale. 80 is a subtle
            improvement roughly equivalent to 30 % sharpening in most editors.
            Default 80.
        threshold: Minimum pixel difference (0-255) to trigger sharpening.
            Higher values protect the flat dark-sky background from noise
            amplification. Default 3.

    Returns:
        Sharpened copy in the same type as the input (PIL Image or ndarray).
    """
    input_is_array = isinstance(frame, np.ndarray)
    # filter() returns a new image and never writes its source, so the
    # caller's frame needs no defensive copy.
    pil_img = Image.fromarray(frame) if input_is_array else frame

    sharpened = pil_img.filter(
        ImageFilter.UnsharpMask(radius=radius, percent=amount, threshold=threshold)
    )

    # Restore saturated pixels from the original so bright objects (Moon,
    # planets) are not ringed by sharpening haloes. The mask is one 8-bit
    # plane and the restore a paste into the sharpened copy: the numpy
    # version held both frames as arrays, a boolean frame and two result
    # frames — ~7x the image at once (issue #191: 289 MB at 3552 px).
    mask = saturation_mask(pil_img)
    if mask is not None:
        sharpened.paste(pil_img, mask=mask)

    if input_is_array:
        return np.asarray(sharpened).copy()
    return sharpened


def saturation_mask(img: Image.Image):
    """Mode-'L' mask, 255 where any band of ``img`` exceeds 250, else None
    when no pixel does."""
    if all(high <= SATURATION_LEVEL for _, high in _band_extrema(img)):
        return None
    brightest = img.getchannel(0)
    for band in range(1, len(img.getbands())):
        brightest = ImageChops.lighter(brightest, img.getchannel(band))
    return brightest.point(lambda v: 255 if v > SATURATION_LEVEL else 0)


def _band_extrema(img: Image.Image):
    extrema = img.getextrema()
    return [extrema] if len(img.getbands()) == 1 else extrema
