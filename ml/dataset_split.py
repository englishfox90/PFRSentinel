#!/usr/bin/env python3
"""Train / validation / test split by observing night, per camera (dev tool).

Frames from one night are near-copies of each other (the collector keeps one
every ~30 min), so a frame-by-frame random split puts a night's twin of almost
every test frame into training and the score says little about a new night or
a rig that has changed. The Dec 2026 roof retrain scored 99.9 % that way and
still misread the ASI676MC after its move to a Mac mini: none of that setup's
open-roof nights were in the data, and the split could not show it.

So whole nights go to one split. Within each camera the nights are walked in
date order and every k-th goes to test (and a different k-th to validation),
which spreads the held-out nights across every camera and every month rather
than bunching them in one season. Deterministic: same folder, same split.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta

# The library's night cutoff: noon to noon, so a night is never split at midnight.
NIGHT_CUTOFF_HOURS = 12
# A camera with fewer nights than this keeps them all for training.
MIN_NIGHTS_TO_HOLD_OUT = 3


def observing_night(timestamp: str) -> str:
    """'YYYYMMDD_HHMMSS' → the date the night started on, 'YYYYMMDD'."""
    t = datetime.strptime(timestamp[:15], "%Y%m%d_%H%M%S")
    return (t - timedelta(hours=NIGHT_CUTOFF_HOURS)).strftime("%Y%m%d")


def night_key(sample: dict) -> tuple[str, str]:
    return sample.get('camera') or 'unknown', observing_night(sample['timestamp'])


def assign_nights(nights: list[str], test_frac: float, val_frac: float) -> dict[str, str]:
    """Spread test and validation nights evenly through one camera's sorted nights."""
    nights = sorted(nights)
    if len(nights) < MIN_NIGHTS_TO_HOLD_OUT:
        return {n: 'train' for n in nights}
    # Start half a step in, so the first held-out night is not always the oldest.
    acc_test, acc_val, out = 0.5, 0.25, {}
    for night in nights:
        acc_test += test_frac
        acc_val += val_frac
        if acc_test >= 1.0:
            acc_test -= 1.0
            out[night] = 'test'
        elif acc_val >= 1.0:
            acc_val -= 1.0
            out[night] = 'val'
        else:
            out[night] = 'train'
    return out


def split_by_night(samples: list, test_frac: float, val_frac: float):
    """(train, val, test), whole nights each, held-out nights spread per camera.

    `val_frac` is a fraction of all nights, not of what test leaves.
    """
    per_camera = defaultdict(set)
    for s in samples:
        cam, night = night_key(s)
        per_camera[cam].add(night)
    where = {}
    for cam, nights in per_camera.items():
        for night, part in assign_nights(list(nights), test_frac, val_frac).items():
            where[(cam, night)] = part
    parts = {'train': [], 'val': [], 'test': []}
    for s in samples:
        parts[where[night_key(s)]].append(s)
    return parts['train'], parts['val'], parts['test']


def describe_split(parts: dict, label=None) -> str:
    """Per-camera frame and night counts per split, plus label counts if asked."""
    lines = []
    cams = sorted({night_key(s)[0] for p in parts.values() for s in p})
    for cam in cams:
        cells = []
        for name, p in parts.items():
            mine = [s for s in p if night_key(s)[0] == cam]
            nights = len({night_key(s)[1] for s in mine})
            cell = f"{name} {len(mine)} ({nights} nights"
            if label is not None and mine:
                counts = Counter(label(s) for s in mine)
                cell += ", " + " ".join(f"{k}:{v}" for k, v in sorted(counts.items(), key=str))
            cells.append(cell + ")")
        lines.append(f"  {cam:14} " + " | ".join(cells))
    return "\n".join(lines)
