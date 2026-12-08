"""
PIL's colour enhancement one band of rows at a time.

``ImageEnhance.Color(img).enhance(f)`` builds a grey copy of the whole frame,
converts it back to the frame's mode and blends the two into a third: three
full frames beside the input (150 MB at 3552 px, where PIL keeps RGB at four
bytes a pixel). Both steps are per pixel, so running them on strips and
pasting each back gives the same bytes with strip-sized temporaries
(issue #191).
"""
from PIL import Image, ImageEnhance

_BAND_ROWS = 256


def enhance_color_in_place(img: Image.Image, factor: float) -> Image.Image:
    """Apply ``ImageEnhance.Color(img).enhance(factor)`` to ``img`` itself.

    The caller must own ``img``. Returns it for chaining.
    """
    width, height = img.size
    for top in range(0, height, _BAND_ROWS):
        box = (0, top, width, min(top + _BAND_ROWS, height))
        img.paste(ImageEnhance.Color(img.crop(box)).enhance(factor), box)
    return img
