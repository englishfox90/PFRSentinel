"""recent_frames + the feed — the run of measurements a client with limits of
its own (the NINA plugin) judges, with the frame counts imaging_ok uses."""
from datetime import datetime, timezone

from services.imaging_conditions.recent_frames import MAX_FRAMES, RecentFrames, frame_entry
from tests.test_imaging_conditions_feed import CFG, feed_frames, make_feed

AT = datetime(2026, 11, 30, 6, 3, 4, tzinfo=timezone.utc)
KEYS = {'at', 'roof_state', 'cloud_cover_pct', 'star_ratio', 'star_change_pct',
        'fwhm_px', 'fwhm_arcsec', 'fwhm_change_pct'}


def test_an_entry_carries_the_measurements_a_limit_can_be_set_on():
    record = {'roof': {'state': 'Open'}, 'cloud_cover_pct': 12.0,
              'stars': {'ratio': 0.88, 'change_pct': -4.0},
              'fwhm': {'px': 6.4, 'arcsec': None, 'change_pct': 6.7}}
    entry = frame_entry(record, AT)
    assert set(entry) == KEYS
    assert entry['at'] == '2026-11-30T06:03:04.000Z'
    assert (entry['roof_state'], entry['cloud_cover_pct']) == ('Open', 12.0)
    assert (entry['star_ratio'], entry['star_change_pct']) == (0.88, -4.0)
    assert (entry['fwhm_px'], entry['fwhm_change_pct']) == (6.4, 6.7)


def test_a_bare_record_gives_nulls_not_an_error():
    assert set(frame_entry({}, AT).values()) - {None} == {'2026-11-30T06:03:04.000Z'}


def test_payload_is_the_newest_frames_oldest_first_and_bounded():
    recent = RecentFrames()
    for i in range(MAX_FRAMES + 5):
        recent.add({'cloud_cover_pct': float(i)}, AT)
    assert [f['cloud_cover_pct'] for f in recent.payload(3)] == [22.0, 23.0, 24.0]
    assert len(recent.payload(500)) == MAX_FRAMES
    assert len(recent.payload(0)) == 1
    recent.payload(3)[0]['cloud_cover_pct'] = -1.0       # a copy: the store is not written
    assert recent.payload(3)[0]['cloud_cover_pct'] == 22.0
    recent.clear()
    assert recent.payload(3) == []


def test_conditions_carry_the_frame_counts_and_the_run(tmp_path):
    feed, store, clock, _ = make_feed(tmp_path)
    cold = store.snapshot()
    assert cold['hysteresis'] == {'bad_frames': 3, 'good_frames': 3}
    assert cold['recent_frames'] == []
    feed_frames(feed, clock, 2)
    feed_frames(feed, clock, 1, roof='Closed')
    snap = store.snapshot()
    assert [f['roof_state'] for f in snap['recent_frames']] == ['Open', 'Open', 'Closed']
    assert snap['recent_frames'][-1]['fwhm_px'] == snap['fwhm']['px']
    feed_frames(feed, clock, 4)
    assert len(store.snapshot()['recent_frames']) == 3      # max(bad_frames, good_frames)


def test_the_run_is_as_long_as_the_longer_of_the_two_counts(tmp_path):
    feed, store, clock, _ = make_feed(tmp_path)
    cfg = {'imaging_conditions': {'bad_frames': 5, 'good_frames': 2}}
    feed_frames(feed, clock, 8, cfg=cfg)
    snap = store.snapshot()
    assert snap['hysteresis'] == {'bad_frames': 5, 'good_frames': 2}
    assert len(snap['recent_frames']) == 5


def test_a_gap_in_the_frames_starts_the_run_over(tmp_path):
    feed, store, clock, _ = make_feed(tmp_path)
    feed_frames(feed, clock, 3)
    clock.t += 3600.0
    feed_frames(feed, clock, 1)
    assert len(store.snapshot()['recent_frames']) == 1
    feed.reset()
    feed_frames(feed, clock, 1)
    assert len(store.snapshot()['recent_frames']) == 1


def test_a_disabled_feed_reports_no_frames(tmp_path):
    feed, store, clock, _ = make_feed(tmp_path)
    feed_frames(feed, clock, 3)
    clock.t += 30.0
    feed.observe({}, {'imaging_conditions': {'enabled': False}}, None)
    assert store.snapshot()['recent_frames'] == []
    assert CFG == {'imaging_conditions': {}}
