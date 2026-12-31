"""Heating-schedule API on the simulated operator: load / refuse / match / restart / clear, the
status block, recording (file copy + schedule.csv), and never touching the generator.
All schedule numbers are MADE UP."""

import json
import time

from fastapi.testclient import TestClient

from tc_power_interface.api.app import create_app


def _client(tmp_path):
    return TestClient(
        create_app(backend="simulated", poll_interval_s=0.05, experiments_root=tmp_path)
    )


def _content(**over):
    # made-up numbers
    doc = {
        "format": "heating-schedule/1", "part": "p", "made": "2000-01-01", "simulation": "s",
        "ambient_c": 20.0, "steps": [{"power_w": 5, "minutes": 10}],
        "regions": [{"name": "region 1", "where": "", "statistic": "mean",
                     "rf_on_s": [0, 600], "expected_c": [20, 80]}],
    }
    doc.update(over)
    return json.dumps(doc)


def _load(c, **over):
    return c.post("/api/schedule", json={"filename": "example.json", "content": _content(**over)})


def _wait_for(fn, timeout_s=3.0):
    deadline = time.monotonic() + timeout_s
    value = fn()
    while not value and time.monotonic() < deadline:
        time.sleep(0.05)
        value = fn()
    return value


def _sched(c):
    return c.get("/api/status").json()["schedule"]


def test_nothing_loaded(tmp_path):
    with _client(tmp_path) as c:
        assert c.get("/api/schedule").json() == {"loaded": False}
        assert _sched(c) is None
        r = c.post("/api/schedule/match", json={"region": "region 1", "roi": "x"})
        assert r.status_code == 409
        assert c.post("/api/schedule/restart").status_code == 409


def test_load_match_restart_clear(tmp_path):
    with _client(tmp_path) as c:
        r = _load(c)
        assert r.status_code == 200 and r.json()["file"]["filename"] == "example.json"
        assert c.get("/api/schedule").json()["file"]["total_s"] == 600.0
        assert _sched(c)["regions"][0]["status"] == "not_matched"
        m = c.post("/api/schedule/match", json={"region": "region 1", "roi": "cam1"})
        assert m.status_code == 200 and m.json()["regions"][0]["roi"] == "cam1"
        assert c.post("/api/schedule/match", json={"region": "nope", "roi": "x"}).status_code == 404
        assert c.post("/api/schedule/restart").json()["regions"][0]["roi"] is None
        assert c.delete("/api/schedule").json() == {"loaded": False}
        assert _sched(c) is None


def test_a_refused_file_says_why_and_keeps_the_old_one(tmp_path):
    with _client(tmp_path) as c:
        _load(c)
        r = c.post("/api/schedule", json={"filename": "b.json", "content": _content(format="x")})
        assert r.status_code == 400 and "format" in r.json()["detail"]
        assert _sched(c)["file"]["filename"] == "example.json"


def test_simulated_source_reads_no_camera(tmp_path):
    with _client(tmp_path) as c:
        _load(c)
        c.post("/api/schedule/match", json={"region": "region 1", "roi": "cam1"})
        assert _wait_for(lambda: _sched(c)["regions"][0]["status"] == "no_camera")


def test_counts_on_rf_and_records_the_file_and_rows(tmp_path):
    with _client(tmp_path) as c:
        _load(c)
        c.post("/api/schedule/match", json={"region": "region 1", "roi": "cam1"})
        assert _wait_for(lambda: c.get("/api/status").json()["controller"]["telemetry"])
        time.sleep(0.2)  # several RF-off polls, so the next RF-on is a fresh edge
        c.post("/api/setpoint", json={"watts": 5})
        c.post("/api/rf/enable")  # auto-log starts a recording on the RF-on edge
        run = _wait_for(lambda: c.get("/api/recording/status").json()["run"])
        assert _wait_for(lambda: _sched(c)["clock"]["state"] == "running"), _sched(c)
        assert _wait_for(lambda: _sched(c)["clock"]["on_s"] > 0.2)
        c.post("/api/rf/disable")
        assert _wait_for(lambda: _sched(c)["clock"]["state"] == "paused")
        c.post("/api/recording/stop")
        run_dir = tmp_path / run
        assert (run_dir / "schedule.json").read_text() == _content()
        rows = (run_dir / "schedule.csv").read_text().splitlines()
        assert rows[0].startswith("host_timestamp_ns,region") and len(rows) > 1
        events = json.loads((run_dir / "events.json").read_text())
        labels = [e["label"] for e in events]
        assert "schedule_loaded" in labels and "schedule_paused" in labels
        header = (run_dir / "telemetry.csv").read_text().splitlines()[0].split(",")
        assert header[-5:] == ["sched_file", "sched_sha256", "sched_on_s", "sched_state",
                               "sched_plan_w"]


def test_the_schedule_never_touches_the_generator(tmp_path):
    with _client(tmp_path) as c:
        ctrl = c.app.state.controller
        calls = []
        for name in ("set_setpoint", "enable_rf", "disable_rf"):
            real = getattr(ctrl, name)
            setattr(ctrl, name, lambda *a, _n=name, _r=real, **k: calls.append(_n) or _r(*a, **k))
        _load(c)
        c.post("/api/schedule/match", json={"region": "region 1", "roi": "cam1"})
        time.sleep(0.3)  # several ticks
        c.post("/api/schedule/restart")
        c.delete("/api/schedule")
        assert calls == []


def test_loading_during_a_recording_records_one_load_event_and_one_copy(tmp_path):
    with _client(tmp_path) as c:
        assert _wait_for(lambda: c.get("/api/status").json()["controller"]["telemetry"])
        run = c.post("/api/recording/start", json={"name": "t"}).json()["run"]
        _load(c)
        time.sleep(0.4)  # several poll ticks after the load
        c.post("/api/recording/stop")
        events = json.loads((tmp_path / run / "events.json").read_text())
        assert [e["label"] for e in events].count("schedule_loaded") == 1
        assert sorted(p.name for p in (tmp_path / run).glob("schedule*.json")) == ["schedule.json"]
