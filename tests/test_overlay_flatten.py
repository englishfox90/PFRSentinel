"""``overlay_renderer.flatten_on_white`` — the last step of ``add_overlays``
(issue #191): a fully opaque frame is a plain convert, anything else is
composited over white exactly as before."""
import numpy as np
from PIL import Image

from services.overlay_renderer import add_overlays, flatten_on_white


def _reference(img):
    rgb = Image.new('RGB', img.size, (255, 255, 255))
    rgb.paste(img, mask=img.split()[3])
    return rgb


def _rgba(alpha):
    rng = np.random.default_rng(3)
    arr = rng.integers(0, 256, (40, 50, 4), dtype=np.uint8)
    arr[..., 3] = alpha
    return Image.fromarray(arr, 'RGBA')


def test_opaque_frame_matches_the_composite():
    img = _rgba(255)
    got = flatten_on_white(img)
    assert got.mode == 'RGB' and got.tobytes() == _reference(img).tobytes()


def test_partly_transparent_frame_matches_the_composite():
    alpha = np.full((40, 50), 255, dtype=np.uint8)
    alpha[5:15, 5:30] = 90
    alpha[20:22, :] = 0
    img = _rgba(alpha)
    assert flatten_on_white(img).tobytes() == _reference(img).tobytes()


def test_add_overlays_output_unchanged_on_an_rgb_frame():
    img = Image.fromarray(np.random.default_rng(5).integers(0, 256, (60, 80, 3), dtype=np.uint8))
    overlays = [{'type': 'text', 'text': 'Hi', 'anchor': 'Top-Left', 'font_size': 14,
                 'color': 'white', 'background_enabled': True, 'background_color': 'black'}]
    out = add_overlays(img, overlays, {})
    want = img.convert('RGBA')
    from services.overlay_renderer import add_text_overlay
    want = _reference(add_text_overlay(want, overlays[0], {}))
    assert out.mode == 'RGB' and out.tobytes() == want.tobytes()
