"""Per-region readings: every non-reading says why (never a 0 difference), over range reads as
hot, and the difference is worded without any advice. All numbers are MADE UP."""

import json

from tc_power_interface.control.heating_schedule import parse_schedule
from tc_power_interface.control.schedule_readings import (
    diff_words,
    feed_reason,
    region_readings,
    start_note,
)

LIVE = {"live": True, "stale": False, "age_ms": 120.0, "poll_age_s": 0.2}


def _sched(stat="mean"):
    # made-up numbers
    doc = {
        "format": "heating-schedule/1", "ambient_c": 22.0,
        "steps": [{"power_w": 100, "minutes": 10}],
        "regions": [
            {"name": "region 1", "where": "", "statistic": stat,
             "rf_on_s": [0, 100], "expected_c": [22, 122]},
        ],
    }
    return parse_schedule(json.dumps(doc).encode(), "s.json")


def _roi(**over):
    r = {"name": "cam1", "mean_c": 60.0, "max_c": 70.0, "over_range": False, "valid": True}
    r.update(over)
    return r


def _one(sched, matches, roster, feed=LIVE, t=50.0):
    return region_readings(sched, matches, roster, feed, t)[0]


def test_diff_words():
    assert diff_words(118.4, 131.0) == "13 °C cooler"
    assert diff_words(137.0, 131.0) == "6 °C hotter"
    assert diff_words(130.6, 131.0) == "matches"


def test_ok_reading_has_camera_expected_and_difference():
    r = _one(_sched(), {"region 1": "cam1"}, [_roi()])
    assert r == {
        "region": "region 1", "roi": "cam1", "statistic": "mean", "camera_c": 60.0,
        "expected_c": 72.0, "diff": "12 °C cooler", "status": "ok",
    }


def test_max_statistic_reads_max_c():
    assert _one(_sched("max"), {"region 1": "cam1"}, [_roi()])["camera_c"] == 70.0


def test_every_reason_is_reachable():
    s = _sched()
    m = {"region 1": "cam1"}
    assert _one(s, {}, [_roi()])["status"] == "not_matched"
    assert _one(s, {"region 1": None}, [_roi()])["status"] == "not_matched"
    assert _one(s, m, [_roi()], feed=None)["status"] == "no_camera"
    assert _one(s, m, [_roi()], feed={**LIVE, "live": False})["status"] == "no_camera"
    assert _one(s, m, [_roi()], feed={**LIVE, "poll_age_s": None})["status"] == "no_camera"
    assert _one(s, m, [_roi()], feed={**LIVE, "stale": True})["status"] == "old_picture"
    assert _one(s, m, [_roi()], feed={**LIVE, "age_ms": 1500.0})["status"] == "old_picture"
    assert _one(s, m, [_roi()], feed={**LIVE, "poll_age_s": 3.5})["status"] == "old_picture"
    assert _one(s, m, [_roi(name="other")])["status"] == "not_in_feed"
    over = _one(s, m, [_roi(over_range=True, valid=False, mean_c=None, max_c=None)])
    assert over["status"] == "over_range" and over["camera_c"] is None and over["diff"] is None
    assert _one(s, m, [_roi(valid=False)])["status"] == "invalid"
    assert _one(s, m, [_roi(mean_c=None)])["status"] == "invalid"


def test_a_dead_feed_beats_a_stale_over_range_flag():
    r = _one(_sched(), {"region 1": "cam1"}, [_roi(over_range=True, valid=False)],
             feed={**LIVE, "stale": True})
    assert r["status"] == "old_picture"


def test_no_comparison_time_means_no_expected_and_no_difference():
    r = _one(_sched(), {"region 1": "cam1"}, [_roi()], t=None)
    assert r["status"] == "ok" and r["camera_c"] == 60.0
    assert r["expected_c"] is None and r["diff"] is None


def test_past_the_simulated_range_has_no_expected():
    r = _one(_sched(), {"region 1": "cam1"}, [_roi()], t=150.0)
    assert r["expected_c"] is None and r["diff"] is None


def test_feed_reason_none_when_healthy():
    assert feed_reason(LIVE) is None


def test_start_note_only_when_more_than_3_c_apart():
    s = _sched()
    warm = region_readings(s, {"region 1": "cam1"}, [_roi(mean_c=31.0)], LIVE, 0.0)
    assert start_note(s, warm) == (
        "The part started at 31 °C. The simulation starts at 22 °C (more than 3 °C apart)."
    )
    near = region_readings(s, {"region 1": "cam1"}, [_roi(mean_c=24.0)], LIVE, 0.0)
    assert start_note(s, near) is None


def test_a_region_missing_from_the_latest_poll_is_not_in_feed_even_if_the_roster_kept_it():
    feed = {**LIVE, "names": []}  # the latest live poll had no regions; the roster is the old one
    assert _one(_sched(), {"region 1": "cam1"}, [_roi()], feed=feed)["status"] == "not_in_feed"
    fresh = {**LIVE, "names": ["cam1"]}
    assert _one(_sched(), {"region 1": "cam1"}, [_roi()], feed=fresh)["status"] == "ok"
