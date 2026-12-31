"""heating-schedule/1 files: parsing refuses anything malformed with a reason; expected temperature
is interpolated only inside the simulated range; planned power follows the steps.

All numbers here are MADE UP for the tests (not from any real run or simulation)."""

import hashlib
import json
import math

import pytest

from tc_power_interface.control.heating_schedule import (
    ScheduleError,
    expected_at,
    parse_schedule,
    planned_power,
)


def _doc(**over):
    # made-up numbers
    d = {
        "format": "heating-schedule/1",
        "part": "test part",
        "made": "2000-01-01",
        "simulation": "made-up",
        "ambient_c": 20.0,
        "steps": [{"power_w": 250, "minutes": 6}, {"power_w": 0, "minutes": 4}],
        "limits": {"surface_max_c": 200, "rf_on_minutes": 15},
        "model_trusted_below_c": 100,
        "regions": [
            {
                "name": "a",
                "where": "left",
                "statistic": "mean",
                "rf_on_s": [0, 100, 200],
                "expected_c": [20, 70, 100],
            }
        ],
    }
    d.update(over)
    return d


def _raw(d):
    return json.dumps(d).encode()


def test_valid_file_round_trips():
    raw = _raw(_doc())
    s = parse_schedule(raw, "x.json")
    assert s.filename == "x.json"
    assert s.sha256 == hashlib.sha256(raw).hexdigest()
    assert s.total_s == 600.0
    assert s.steps[0].power_w == 250 and s.steps[0].seconds == 360.0
    assert s.surface_max_c == 200 and s.rf_on_minutes == 15 and s.trusted_below_c == 100
    assert s.regions[0].statistic == "mean" and s.regions[0].rf_on_s == (0.0, 100.0, 200.0)
    assert s.raw == raw


def test_no_regions_is_fine_and_limits_are_optional():
    d = _doc(regions=[])
    del d["limits"]
    del d["model_trusted_below_c"]
    s = parse_schedule(_raw(d), "x.json")
    assert s.regions == () and s.surface_max_c is None and s.trusted_below_c is None


def _region(**over):
    r = {"name": "a", "where": "", "statistic": "mean", "rf_on_s": [0, 10], "expected_c": [20, 30]}
    r.update(over)
    return r


@pytest.mark.parametrize(
    ("doc", "word"),
    [
        ({k: v for k, v in _doc().items() if k != "format"}, "format"),
        (_doc(format="heating-schedule/2"), "format"),
        ({k: v for k, v in _doc().items() if k != "steps"}, "steps"),
        (_doc(steps=[]), "steps"),
        (_doc(steps=[{"power_w": 10, "minutes": 0}]), "minutes"),
        (_doc(steps=[{"power_w": -1, "minutes": 1}]), "power_w"),
        (_doc(steps=[{"power_w": True, "minutes": 1}]), "power_w"),
        (_doc(regions=[_region(statistic="median")]), "statistic"),
        (_doc(regions=[_region(expected_c=[1, 2, 3])]), "same length"),
        (_doc(regions=[_region(rf_on_s=[0], expected_c=[1])]), "at least 2"),
        (_doc(regions=[_region(rf_on_s=[10, 0])]), "increasing"),
        (_doc(regions=[_region(), _region()]), "duplicate"),
    ],
)
def test_refusals_name_the_reason(doc, word):
    with pytest.raises(ScheduleError) as e:
        parse_schedule(_raw(doc), "x.json")
    assert word in str(e.value)


def test_non_finite_power_is_refused():
    raw = _raw(_doc()).replace(b'"power_w": 250', b'"power_w": NaN')
    with pytest.raises(ScheduleError, match="power_w"):
        parse_schedule(raw, "x.json")


def test_non_finite_expected_is_refused():
    raw = _raw(_doc()).replace(b"[20, 70, 100]", b"[20, Infinity, 100]")
    with pytest.raises(ScheduleError, match="expected_c"):
        parse_schedule(raw, "x.json")


def test_not_an_object_bad_json_and_too_large():
    with pytest.raises(ScheduleError, match="not a JSON object"):
        parse_schedule(b"[]", "x.json")
    with pytest.raises(ScheduleError, match="JSON"):
        parse_schedule(b"{nope", "x.json")
    with pytest.raises(ScheduleError, match="too large"):
        parse_schedule(b" " * 1_000_001, "x.json")


def test_expected_at_interpolates_inside_the_range_only():
    r = parse_schedule(_raw(_doc()), "x.json").regions[0]
    assert expected_at(r, 100.0) == 70.0
    assert math.isclose(expected_at(r, 150.0), 85.0)
    assert expected_at(r, -0.1) is None
    assert expected_at(r, 200.1) is None


def test_planned_power_follows_the_steps():
    s = parse_schedule(_raw(_doc()), "x.json")
    assert planned_power(s, 0.0) == {
        "power_w": 250.0, "next_w": 0.0, "s_to_next": 360.0, "step_index": 0, "done": False,
    }
    p = planned_power(s, 599.0)
    assert p["power_w"] == 0.0 and p["next_w"] is None and p["step_index"] == 1
    assert math.isclose(p["s_to_next"], 1.0)
    assert planned_power(s, 600.0) == {
        "power_w": None, "next_w": None, "s_to_next": None, "step_index": None, "done": True,
    }


def test_optional_note_is_kept_and_checked():
    assert parse_schedule(_raw(_doc()), "x.json").note == ""
    assert parse_schedule(_raw(_doc(note="model note")), "x.json").note == "model note"
    with pytest.raises(ScheduleError, match="note"):
        parse_schedule(_raw(_doc(note=5)), "x.json")
    with pytest.raises(ScheduleError, match="note"):
        parse_schedule(_raw(_doc(note="x" * 301)), "x.json")
