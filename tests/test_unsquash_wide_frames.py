"""ml/unsquash_wide_frames.py — rebuilding the centre square from frames the old
collector squashed."""
import zipfile

import numpy as np
import pytest
from astropy.io import fits

from ml.image_preprocess import resize_for_model
from ml.unsquash_wide_frames import FLAG, SENSORS, crop_box, main, unsquash


def _old_collector_downscale(img, n=256):
    """The pre-December collector: separate block sizes, top-left trim."""
    bh, bw = img.shape[0] // n, img.shape[1] // n
    return img[:bh * n, :bw * n].reshape(n, bh, n, bw).mean(axis=(1, 3)).astype(np.float32)


def _scene(width, height):
    """A disc at the centre plus a gradient, so shape and position both show."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    disc = ((xx - width / 2) ** 2 + (yy - height / 2) ** 2) < (height * 0.3) ** 2
    return (0.2 + 0.3 * xx / width + 0.4 * disc).astype(np.float32)


@pytest.mark.parametrize("camera", sorted(SENSORS))
def test_rebuilt_frame_matches_what_inference_sees(camera):
    width, height = SENSORS[camera]
    scene = _scene(width, height)
    squashed = _old_collector_downscale(scene)
    rebuilt = unsquash(squashed, width, height)
    assert rebuilt.shape == (256, 256)
    # The repair is the centre square as tall as the rows the old code kept
    # (~5 % tighter than the live crop): that square, downscaled the live way.
    side = (height // 256) * 256
    x0 = (width - side) // 2
    intended = resize_for_model(scene[:side, x0:x0 + side], 256)
    inner = (slice(8, 248), slice(8, 248))
    assert np.corrcoef(rebuilt[inner].ravel(), intended[inner].ravel())[0, 1] > 0.98
    live = resize_for_model(scene, 256)
    assert np.corrcoef(rebuilt[inner].ravel(), live[inner].ravel())[0, 1] > \
        np.corrcoef(squashed[inner].ravel(), live[inner].ravel())[0, 1] + 0.1


def test_the_disc_comes_back_round():
    width, height = SENSORS["ZWO ASI662MC"]
    rebuilt = unsquash(_old_collector_downscale(_scene(width, height)), width, height)
    on = rebuilt > 0.55
    rows, cols = np.nonzero(on)
    aspect = (cols.max() - cols.min()) / (rows.max() - rows.min())
    assert 0.93 < aspect < 1.07


def test_crop_box_stays_inside_the_squashed_frame():
    for width, height in SENSORS.values():
        left, top, right, bottom = crop_box(width, height)
        assert 0 < left < right <= 256 and top == 0 and bottom == 256


def test_values_stay_in_the_original_range():
    rng = np.random.default_rng(3)
    data = rng.random((256, 256), dtype=np.float32)
    data[100, 100] = 1.0
    out = unsquash(data, *SENSORS["ZWO ASI678MC"])
    assert out.min() >= data.min() and out.max() <= data.max()


def _write(path, camera, data):
    hdr = fits.Header()
    hdr["CAMERA"] = camera
    hdr["IMGSIZE"] = 256
    fits.PrimaryHDU(data, header=hdr).writeto(path)


def test_apply_backs_up_rewrites_once_and_leaves_square_cameras(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    squashed = _old_collector_downscale(_scene(*SENSORS["ZWO ASI662MC"]))
    _write(data_dir / "lum_wide.fits", "ZWO ASI662MC", squashed)
    _write(data_dir / "lum_square.fits", "ZWO ASI676MC", squashed)
    cal = data_dir / "calibration_wide.json"
    cal.write_text('{"labels": {"roof_open": true}}', encoding="utf-8")
    backup = tmp_path / "backup.zip"

    assert main([str(data_dir)]) == 0                       # dry run writes nothing
    assert not fits.getheader(data_dir / "lum_wide.fits").get(FLAG)

    assert main([str(data_dir), "--apply", "--backup", str(backup)]) == 0
    with fits.open(data_dir / "lum_wide.fits") as h:
        assert h[0].header[FLAG] is True and h[0].header["CAMERA"] == "ZWO ASI662MC"
        assert not np.allclose(h[0].data, squashed)
    assert np.array_equal(fits.getdata(data_dir / "lum_square.fits"), squashed)
    assert zipfile.ZipFile(backup).namelist() == ["lum_wide.fits"]
    assert cal.read_text(encoding="utf-8") == '{"labels": {"roof_open": true}}'

    once = fits.getdata(data_dir / "lum_wide.fits").copy()
    assert main([str(data_dir), "--apply", "--backup", str(tmp_path / "b2.zip")]) == 0
    assert np.array_equal(fits.getdata(data_dir / "lum_wide.fits"), once)
    assert not (tmp_path / "b2.zip").exists()
