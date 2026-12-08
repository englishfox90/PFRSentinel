"""ml/dataset_split.py — whole nights per split, held-out nights spread per camera."""
from datetime import datetime, timedelta

from ml.dataset_split import (
    MIN_NIGHTS_TO_HOLD_OUT, assign_nights, describe_split, night_key, observing_night,
    split_by_night,
)


def _frames(camera, first_night, n_nights, per_night=6):
    """`per_night` frames 30 min apart from 21:00 on each of `n_nights` nights."""
    out = []
    for d in range(n_nights):
        start = datetime.strptime(first_night, "%Y%m%d") + timedelta(days=d, hours=21)
        for k in range(per_night):
            t = start + timedelta(minutes=30 * k)
            out.append({'camera': camera, 'timestamp': t.strftime("%Y%m%d_%H%M%S"),
                        'label': d % 2 == 0})
    return out


def test_a_night_runs_noon_to_noon():
    assert observing_night("20261207_230236") == "20261207"
    assert observing_night("20261208_040000") == "20261207"
    assert observing_night("20261208_115959") == "20261207"
    assert observing_night("20261208_120000") == "20261208"


def test_no_night_is_split_between_parts():
    samples = _frames("A", "20260101", 40) + _frames("B", "20260601", 25)
    parts = split_by_night(samples, 0.2, 0.12)
    seen = {}
    for name, part in zip(("train", "val", "test"), parts):
        for s in part:
            assert seen.setdefault(night_key(s), name) == name
    assert sum(len(p) for p in parts) == len(samples)


def test_every_camera_with_enough_nights_has_test_and_validation_nights():
    samples = _frames("A", "20260101", 40) + _frames("B", "20261001", 10) + _frames("C", "20261201", 5)
    train, val, test = split_by_night(samples, 0.2, 0.12)
    for cam in "ABC":
        assert any(s['camera'] == cam for s in test), cam
        assert any(s['camera'] == cam for s in train), cam
    assert any(s['camera'] == "A" for s in val)


def test_held_out_nights_are_spread_through_time_not_bunched():
    nights = [(datetime(2026, 1, 1) + timedelta(days=d)).strftime("%Y%m%d") for d in range(100)]
    where = assign_nights(nights, 0.2, 0.12)
    test_idx = [i for i, n in enumerate(sorted(nights)) if where[n] == 'test']
    assert 18 <= len(test_idx) <= 22
    gaps = [b - a for a, b in zip(test_idx, test_idx[1:])]
    assert max(gaps) <= 6
    assert test_idx[0] < 10 and test_idx[-1] > 90


def test_a_camera_with_too_few_nights_trains_on_them_all():
    nights = ["20261205", "20261206"][:MIN_NIGHTS_TO_HOLD_OUT - 1]
    assert set(assign_nights(nights, 0.5, 0.5).values()) == {'train'}


def test_split_is_deterministic_and_independent_of_order():
    samples = _frames("A", "20260101", 30) + _frames("B", "20260301", 12)
    a = split_by_night(samples, 0.2, 0.12)
    b = split_by_night(list(reversed(samples)), 0.2, 0.12)
    for pa, pb in zip(a, b):
        assert sorted(s['timestamp'] + s['camera'] for s in pa) == \
            sorted(s['timestamp'] + s['camera'] for s in pb)


def test_missing_camera_reads_as_unknown_and_description_names_each_camera():
    samples = [{**s, 'camera': None} for s in _frames("x", "20260101", 5)] + _frames("B", "20260101", 5)
    train, val, test = split_by_night(samples, 0.2, 0.12)
    text = describe_split({'train': train, 'val': val, 'test': test},
                          label=lambda s: 'open' if s['label'] else 'closed')
    assert "unknown" in text and "B" in text and "nights" in text
