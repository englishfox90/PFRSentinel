"""``banded_enhance.enhance_color_in_place`` equals PIL's whole-frame
``ImageEnhance.Color`` byte for byte (issue #191)."""
import numpy as np
import pytest
from PIL import Image, ImageEnhance

from services import banded_enhance
from services.banded_enhance import enhance_color_in_place


@pytest.mark.parametrize('mode', ['RGB', 'RGBA'])
@pytest.mark.parametrize('factor', [0.0, 0.7, 1.5, 2.3])
def test_same_bytes_as_whole_frame(monkeypatch, mode, factor):
    monkeypatch.setattr(banded_enhance, '_BAND_ROWS', 7)   # several bands and a short last one
    channels = len(mode)
    arr = np.random.default_rng(int(factor * 10)).integers(0, 256, (45, 31, channels), dtype=np.uint8)
    img = Image.fromarray(arr, mode)
    want = ImageEnhance.Color(img.copy()).enhance(factor)
    got = enhance_color_in_place(img, factor)
    assert got is img and got.mode == mode
    assert got.tobytes() == want.tobytes()


def test_auto_stretch_saturation_boost_unchanged():
    from services.config_defaults import DEFAULT_CONFIG
    from services.image_stretch import auto_stretch_image
    rng = np.random.default_rng(11)
    raw = (rng.normal(0.08, 0.02, (300, 280, 3)).clip(0, 1) * 65535).astype(np.uint16)
    raw[..., 0] = (raw[..., 0] * 1.3).clip(0, 65535).astype(np.uint16)
    img = Image.fromarray((raw >> 8).astype(np.uint8))
    cfg = dict(DEFAULT_CONFIG['auto_stretch'])
    boosted = auto_stretch_image(img, cfg, raw_16bit=raw)
    plain = auto_stretch_image(img, dict(cfg, saturation_boost=1.0), raw_16bit=raw)
    assert cfg['saturation_boost'] != 1.0
    assert boosted.tobytes() == ImageEnhance.Color(plain).enhance(cfg['saturation_boost']).tobytes()
