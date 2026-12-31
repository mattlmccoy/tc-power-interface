"""ScheduleHub: holds the loaded schedule, the region matches and the schedule clock; ticks once per
poll with numbers only (no controller). All numbers are MADE UP."""

import inspect
import json

import pytest

import tc_power_interface.control.schedule_hub as hub_mod
from tc_power_interface.control.heating_schedule import ScheduleError
from tc_power_interface.control.schedule_hub import ScheduleHub

LIVE = {"live": True, "stale": False, "age_ms": 100.0, "poll_age_s": 0.1}


def _raw(**over):
    # made-up numbers
    doc = {
        "format": "heating-schedule/1", "part": "p", "made": "2000-01-01", "simulation": "s",
        "ambient_c": 20.0,
        "steps": [{"power_w": 100, "minutes": 1}, {"power_w": 50, "minutes": 1}],
        "limits": {"surface_max_c": 150, "rf_on_minutes": 5},
        "model_trusted_below_c": 60,
        "regions": [{"name": "region 1", "where": "", "statistic": "mean",
                     "rf_on_s": [0, 120], "expected_c": [20, 140]}],
    }
    doc.update(over)
    return json.dumps(doc).encode()


def _roster(c):
    return [{"name": "cam1", "mean_c": c, "max_c": c + 5, "over_range": False, "valid": True}]


def _run(hub, t0, t1, rf, c=40.0, step=0.5):
    ev, t = [], t0
    while t < t1 - 1e-9:
        ev += hub.tick(t, rf, _roster(c), LIVE)
        t += step
    return ev, t


def test_nothing_loaded():
    h = ScheduleHub()
    assert h.snapshot() is None and h.tick(0.0, True, [], LIVE) == []
    assert h.record_fields() == {
        "sched_file": None, "sched_sha256": None, "sched_on_s": None, "sched_state": None,
        "sched_plan_w": None,
    }
    assert h.sidecar_rows(1) == [] and h.raw() is None


def test_load_reports_the_file():
    h = ScheduleHub()
    ev = h.load(_raw(), "example.json")
    assert ev[0][0] == "schedule_loaded" and ev[0][1]["filename"] == "example.json"
    s = h.snapshot()
    assert s["file"]["filename"] == "example.json" and s["file"]["total_s"] == 120.0
    assert s["file"]["limits"] == {"surface_max_c": 150.0, "rf_on_minutes": 5.0}
    assert s["file"]["trusted_below_c"] == 60.0
    assert s["file"]["steps"] == [{"power_w": 100.0, "seconds": 60.0},
                                  {"power_w": 50.0, "seconds": 60.0}]
    assert s["clock"]["state"] == "waiting" and s["plan"]["power_w"] == 100.0
    assert s["regions"][0]["status"] == "not_matched" and s["notes"] == []
    assert h.raw()[:2] == ("example.json", _raw()) and len(h.raw()[2]) == 64


def test_a_bad_file_keeps_the_previous_schedule():
    h = ScheduleHub()
    h.load(_raw(), "good.json")
    with pytest.raises(ScheduleError):
        h.load(_raw(format="nope"), "bad.json")
    assert h.snapshot()["file"]["filename"] == "good.json"


def test_match_unknown_region_and_nothing_loaded():
    h = ScheduleHub()
    with pytest.raises(ScheduleError):
        h.match("region 1", "cam1")
    h.load(_raw(), "x.json")
    with pytest.raises(KeyError):
        h.match("region 9", "cam1")
    matched = ("schedule_matched", {"region": "region 1", "roi": "cam1"})
    assert h.match("region 1", "cam1") == [matched]


def test_running_readings_compare_at_rf_on_time():
    h = ScheduleHub()
    h.load(_raw(), "x.json")
    h.match("region 1", "cam1")
    _, t = _run(h, 0.0, 1.0, False)
    ev, t = _run(h, t, t + 30.5, True)
    assert ("schedule_started", {}) in ev
    r = h.snapshot()["regions"][0]
    assert h.snapshot()["clock"]["on_s"] == 30.0
    assert r["status"] == "ok" and r["expected_c"] == 50.0 and r["diff"] == "10 °C cooler"
    assert h.snapshot()["plan"]["s_to_next"] == 30.0


def test_start_note_and_pause_note():
    h = ScheduleHub()
    h.load(_raw(), "x.json")
    h.match("region 1", "cam1")
    _, t = _run(h, 0.0, 1.0, False, c=31.0)
    _, t = _run(h, t, t + 20.5, True, c=31.0)
    _, t = _run(h, t, t + 65.0, False, c=31.0)
    notes = h.snapshot()["notes"]
    assert notes == [
        "RF was off for 1:04 at 0:20. The parts cooled, so camera and simulation no longer "
        "compare after that point.",
        "The part started at 31 °C. The simulation starts at 20 °C (more than 3 °C apart).",
    ]


def test_already_warm_note_and_no_differences():
    h = ScheduleHub()
    h.load(_raw(), "x.json")
    h.match("region 1", "cam1")
    _run(h, 0.0, 5.0, True)
    s = h.snapshot()
    assert s["notes"] == [
        "The part was already warm when the file was loaded (RF on). Restart at 0:00 with RF "
        "off to compare."
    ]
    assert s["regions"][0]["expected_c"] is None and s["regions"][0]["diff"] is None


def test_restart_clears_matches_and_the_clock():
    h = ScheduleHub()
    h.load(_raw(), "x.json")
    h.match("region 1", "cam1")
    _run(h, 0.0, 5.0, True)
    assert h.restart() == [("schedule_restarted", {})]
    s = h.snapshot()
    assert s["clock"]["state"] == "waiting" and s["regions"][0]["roi"] is None and s["notes"] == []


def test_record_fields_and_sidecar_rows():
    h = ScheduleHub()
    h.load(_raw(), "x.json")
    h.match("region 1", "cam1")
    _, t = _run(h, 0.0, 1.0, False)
    _run(h, t, t + 10.5, True)
    f = h.record_fields()
    assert f["sched_file"] == "x.json" and len(f["sched_sha256"]) == 64
    assert f["sched_on_s"] == 10.0 and f["sched_state"] == "running" and f["sched_plan_w"] == 100.0
    assert h.sidecar_rows(7) == [{
        "host_timestamp_ns": 7, "region": "region 1", "roi": "cam1", "statistic": "mean",
        "measured_c": 40.0, "expected_c": 30.0, "status": "ok",
    }]


def test_clear():
    h = ScheduleHub()
    h.load(_raw(), "x.json")
    assert h.clear() == [("schedule_cleared", {})]
    assert h.snapshot() is None


def test_the_hub_cannot_reach_the_generator():
    assert "controller" not in inspect.getsource(hub_mod).lower()


def test_the_file_note_is_in_the_snapshot():
    h = ScheduleHub()
    h.load(_raw(note="made-up note"), "x.json")
    assert h.snapshot()["file"]["note"] == "made-up note"


def test_repeated_telemetry_timestamp_reads_as_lost_link_and_pauses():
    # The controller keeps notifying with its LAST telemetry (rf_on True) when reads fail: a
    # timestamp that does not advance is a lost link, not RF-on time.
    h = ScheduleHub()
    h.load(_raw(), "x.json")
    t, ns = 0.0, 1

    def tick(rf, advance=True):
        nonlocal t, ns
        out = h.tick(t, rf, _roster(30.0), LIVE, tel_ns=ns)
        t += 0.5
        if advance:
            ns += 1
        return out

    for _ in range(3):
        tick(False)
    for _ in range(10):
        tick(True)
    on = h.snapshot()["clock"]["on_s"]
    ev = []
    for _ in range(10):  # link lost: the same last sample, RF still "on" in it
        ev += tick(True, advance=False)
    s = h.snapshot()["clock"]
    assert s["state"] == "paused" and ("schedule_paused" in [e[0] for e in ev])
    assert s["on_s"] <= on + 0.5
