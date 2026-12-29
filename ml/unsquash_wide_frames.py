#!/usr/bin/env python3
"""
Repair 256x256 lum frames that the old collector squashed (dev tool).

Before December 2026 `MLDataCollector._downscale_image` picked the vertical and
horizontal block sizes separately (`H // 256`, `W // 256`) and kept the top-left
`256*block` pixels, so a 16:9 frame was squeezed ~1.75x sideways and lost a strip
off its right and bottom edges. Live inference (`resize_for_model`) instead
centre-crops a square first, so the model was trained on a shape it never sees.

The centre square is still inside every squashed frame. This script cuts it back
out and stretches it to 256x256. The square is as tall as the rows the old code
kept (1024 of 1080 on a 662MC), so nothing is invented for the lost bottom strip;
the result is ~5 % tighter than the live crop and a little softer side to side.

Assumes the rig captured at full sensor resolution (no binning) — the files do not
record it. Labels and every other part of the calibration JSON are left alone.
A rewritten file carries UNSQUASH = T in its header, so a second run skips it.

    python ml/unsquash_wide_frames.py                 # dry run: counts only
    python ml/unsquash_wide_frames.py --apply         # zip the originals, then rewrite
"""
import argparse
import os
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
from astropy.io import fits
from PIL import Image

SIZE = 256
FLAG = "UNSQUASH"

# Full-resolution sensor size, width x height, for every non-square camera seen in the dataset.
SENSORS = {
    "ZWO ASI662MC": (1920, 1080),
    "ZWO ASI678MC": (3840, 2160),
}


def crop_box(width: int, height: int, n: int = SIZE) -> tuple[float, float, float, float]:
    """The centre square, in the squashed frame's pixel coordinates (left, top, right, bottom)."""
    block_w, block_h = width // n, height // n
    side = min(height, block_h * n)          # source rows the old code kept
    left = (width - side) / 2 / block_w
    right = (width + side) / 2 / block_w
    return left, 0.0, right, side / block_h


def unsquash(data: np.ndarray, width: int, height: int) -> np.ndarray:
    """Rebuild the centre square from a squashed frame, same size and value range."""
    plane = np.asarray(data, dtype=np.float32)
    rebuilt = Image.fromarray(plane, mode="F").resize(
        plane.shape[::-1], Image.BICUBIC, box=crop_box(width, height, plane.shape[1]))
    # Bicubic can ring past the original range around hot pixels.
    return np.clip(np.asarray(rebuilt, dtype=np.float32), plane.min(), plane.max())


def needs_repair(header) -> bool:
    return (header.get("CAMERA") in SENSORS and not header.get(FLAG)
            and header.get("NAXIS1") == SIZE and header.get("NAXIS2") == SIZE)


def repair_file(path: Path) -> bool:
    """Rewrite one FITS in place. False when it needs no repair."""
    # memmap=False: on Windows a mapped file cannot be replaced while the array lives.
    with fits.open(path, memmap=False) as hdul:
        header = hdul[0].header.copy()
        data = hdul[0].data
        if not needs_repair(header):
            return False
        width, height = SENSORS[header["CAMERA"]]
        fixed = unsquash(data, width, height).astype(data.dtype)
    del data
    header[FLAG] = (True, "centre square rebuilt from a squashed frame")
    tmp = path.with_suffix(".unsquash.tmp")
    fits.PrimaryHDU(fixed, header=header).writeto(tmp, overwrite=True)
    os.replace(tmp, path)
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("data_dir", nargs="?", default=r"D:\Pier Camera ML Data")
    parser.add_argument("--apply", action="store_true", help="Back up and rewrite (default: dry run).")
    parser.add_argument("--backup", default=None,
                        help="Zip for the originals (default: beside the data folder, never inside "
                             "it, so the labelling tool cannot pick the copies up).")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    todo = []
    for path in sorted(data_dir.glob("lum_*.fits")):
        with fits.open(path) as hdul:
            if needs_repair(hdul[0].header):
                todo.append((path, hdul[0].header["CAMERA"]))
    per_cam = {}
    for _, cam in todo:
        per_cam[cam] = per_cam.get(cam, 0) + 1
    print(f"{len(todo)} squashed frame(s) to repair: {per_cam or 'none'}")
    if not args.apply or not todo:
        if todo:
            print("Dry run. Add --apply to back up the originals and rewrite them.")
        return 0

    backup = Path(args.backup) if args.backup else (
        data_dir.parent / f"{data_dir.name} backups" / f"unsquash_{datetime.now():%Y%m%d_%H%M%S}.zip")
    backup.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(backup, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, _ in todo:
            zf.write(path, path.name)
    print(f"Originals backed up to {backup}")

    done = failed = 0
    for path, _ in todo:
        try:
            done += repair_file(path)
        except Exception as e:  # keep going: one unreadable file should not strand the rest
            failed += 1
            print(f"  FAILED {path.name}: {e}", file=sys.stderr)
    print(f"Done. Rewrote {done}, failed {failed}.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
