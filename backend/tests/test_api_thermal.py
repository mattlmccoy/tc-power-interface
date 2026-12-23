"""Tests for the thermal-loop API (plan, start/stop/arm, sim source, snapshot)."""

import time

from fastapi.testclient import TestClient

from tc_power_interface.api.app import create_app
from tc_power_interface.control.plant_estimator import PlantEstimate

EST = PlantEstimate(k_c_per_w=1.0, tau_s=60.0, confidence=0.9, t_amb_c=25.0, updates=50)


def _client(tmp_path):
    return TestClient(
        create_app(backend="simulated", poll_interval_s=0.05, experiments_root=tmp_path)
    )


def test_get_thermal_plan_defaults_and_bounds(tmp_path):
    with _client(tmp_path) as c:
        b = c.get("/api/thermal/plan").json()
        assert b["target_c"] == 185.0  # default = ~nylon 12 (PA12) melt temp
        assert b["bounds"]["target_c"] == [30, 300]


def test_put_thermal_plan_clamps_ceiling_to_max_forward(tmp_path):
    with _client(tmp_path) as c:
        r = c.put(
            "/api/thermal/plan",
            json={"target_c": 150, "soak_s": 30, "approach_band_c": 15,
                  "loop_ceiling_w": 9999, "max_step_w": 25, "done_below_c": 50},
        )
        assert r.status_code == 200
        assert r.json()["loop_ceiling_w"] == 350  # clamped to the default max_forward_w


def test_status_has_thermal_block(tmp_path):
    with _client(tmp_path) as c:
        th = c.get("/api/status").json()["thermal"]
        assert th["running"] is False
        assert th["phase"] == "ramp"


def _spy_setpoint(c):
    """Record every setpoint write at the controller AND at the device (the wire)."""
    calls: list[tuple[str, int]] = []
    ctrl = c.app.state.controller
    real_ctrl, real_dev = ctrl.set_setpoint, ctrl.device.set_setpoint
    ctrl.set_setpoint = lambda w: calls.append(("controller", w)) or real_ctrl(w)
    ctrl.device.set_setpoint = lambda w: calls.append(("device", w)) or real_dev(w)
    return calls


def test_start_auto_is_refused_and_never_drives(tmp_path):
    # D12 (Matt, 2026-10-07): no loop drives power until the core interlock exists. The
    # legacy auto loop used to drive the simulator's setpoint (25 -> 50 W); the API now refuses it.
    with _client(tmp_path) as c:
        calls = _spy_setpoint(c)
        r = c.post("/api/thermal/start", json={"mode": "auto"})
        assert r.status_code == 409
        detail = r.json()["detail"]
        # This release IS v0.18.0 and still has no interlock: the message must not name a version.
        assert "core interlock is built" in detail and "v0." not in detail
        th = c.get("/api/status").json()["thermal"]
        assert th["mode"] == "advisory" and th["running"] is False
        c.post("/api/rf/enable")  # operator enables RF (sim)
        time.sleep(0.5)  # ~10 ticks with RF on
        c.post("/api/rf/disable")
        assert c.app.state.thermal.mode == "advisory"
        assert calls == []


def test_start_advisory_still_works_and_never_drives_even_armed(tmp_path):
    with _client(tmp_path) as c:
        c.app.state.thermal.plant = lambda: EST
        calls = _spy_setpoint(c)
        r = c.post("/api/thermal/start", json={"mode": "advisory"})
        assert r.status_code == 200 and r.json()["running"] is True
        assert r.json()["mode"] == "advisory"
        assert c.post("/api/thermal/arm").status_code == 200
        c.post("/api/rf/enable")
        # The advisory loop computes a recommendation every tick but never applies it.
        recommended = None
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not recommended:
            th = c.get("/api/status").json()["thermal"]
            recommended = th["recommended_w"]
            time.sleep(0.05)
        c.post("/api/rf/disable")
        c.post("/api/thermal/stop")
        assert recommended  # it really ran (not a false green)
        assert c.get("/api/status").json()["thermal"]["applied_w"] is None
        assert calls == []


def test_start_unknown_mode_is_rejected_and_leaves_mode_advisory(tmp_path):
    with _client(tmp_path) as c:
        assert c.post("/api/thermal/start", json={"mode": "AUTO"}).status_code == 422
        assert c.app.state.thermal.mode == "advisory"
        assert c.app.state.thermal.running is False


def test_arm_and_disarm(tmp_path):
    with _client(tmp_path) as c:
        r = c.post("/api/thermal/arm")  # nothing learned yet: no gains to drive with
        assert r.status_code == 409 and "estimate" in r.json()["detail"]
        c.app.state.thermal.plant = lambda: EST
        c.post("/api/thermal/start", json={"mode": "advisory"})
        assert c.post("/api/thermal/arm").status_code == 200
        assert c.post("/api/thermal/disarm").status_code == 200


_PLAN = {"target_c": 120, "soak_s": 30, "approach_band_c": 15, "loop_ceiling_w": 150,
         "max_step_w": 25, "done_below_c": 50}


def test_cutoff_is_set_persisted_and_kept_by_an_older_ui(tmp_path):
    with _client(tmp_path) as c:
        assert c.get("/api/thermal/plan").json()["abort_c"] == 250
        assert c.put("/api/thermal/plan", json={**_PLAN, "abort_c": 160}).json()["abort_c"] == 160
        # a UI that does not know the field must not silently loosen it back to 250
        assert c.put("/api/thermal/plan", json=_PLAN).json()["abort_c"] == 160
    with _client(tmp_path) as c:
        assert c.get("/api/thermal/plan").json()["abort_c"] == 160


def test_arm_is_refused_while_a_cutoff_is_latched_on_a_hot_part(tmp_path):
    with _client(tmp_path) as c:
        c.app.state.thermal.plant = lambda: EST
        c.post("/api/thermal/start", json={"mode": "advisory"})
        c.app.state.thermal.aborted = True  # the simulated source reports no hottest pixel
        r = c.post("/api/thermal/arm")
        assert r.status_code == 409 and "cutoff" in r.json()["detail"]
        assert c.get("/api/status").json()["thermal"]["aborted"] is True


def test_the_temperature_roi_and_source_cannot_change_while_armed(tmp_path):
    # Switching to a cold ROI mid-run would send the power up with the cutoff looking elsewhere.
    with _client(tmp_path) as c:
        c.app.state.thermal.plant = lambda: EST
        c.post("/api/thermal/start", json={"mode": "advisory"})
        c.post("/api/thermal/arm")
        assert c.post("/api/thermal/roi", json={"name": "other"}).status_code == 409
        assert c.post("/api/thermal/source", json={"type": "simulated"}).status_code == 409
        c.post("/api/thermal/disarm")
        assert c.post("/api/thermal/roi", json={"name": "other"}).status_code == 200


def test_the_loop_is_ticked_with_measured_time(tmp_path):
    # Real reads take 0.6-1 s against a 0.5 s poll setting: with the nominal step the 3 s
    # lost-temperature grace and the soak ran up to twice as long as they said.
    with _client(tmp_path) as c:
        ctrl, seen = c.app.state.controller, []
        real_read, real_tick = ctrl.device.read_telemetry, c.app.state.thermal.tick
        ctrl.device.read_telemetry = lambda: time.sleep(0.1) or real_read()
        c.app.state.thermal.tick = lambda dt: seen.append((time.monotonic(), dt)) or real_tick(dt)
        time.sleep(1.2)
        ticks = seen[2:]
        elapsed = ticks[-1][0] - ticks[0][0]
        assert len(ticks) >= 3
        assert abs(sum(dt for _, dt in ticks[1:]) - elapsed) < 0.1 * elapsed


def test_the_loop_cannot_be_restarted_in_advisory_while_armed(tmp_path):
    # That would let go of the generator at the loop's last power, without a 0 W.
    with _client(tmp_path) as c:
        c.app.state.thermal.plant = lambda: EST
        c.post("/api/thermal/start", json={"mode": "advisory"})
        c.app.state.thermal.mode = "auto"  # the API cannot (D12)
        th = c.app.state.thermal
        with c.app.state.observe_lock:  # RF is off here, so a tick would disarm it
            th.armed = True
            assert c.post("/api/thermal/start", json={"mode": "advisory"}).status_code == 409
            assert th.mode == "auto"


def test_ramp_and_pulse_cannot_run_together_with_an_armed_loop(tmp_path):
    # They tick after the loop, so either would undo its 0 W.
    with _client(tmp_path) as c:
        c.app.state.thermal.plant = lambda: EST
        c.post("/api/thermal/start", json={"mode": "advisory"})
        for kind in ("ramp", "pulse"):
            assert c.post(f"/api/{kind}/start").status_code == 200
            assert c.post("/api/thermal/arm").status_code == 409
            c.post(f"/api/{kind}/stop")
            assert c.post("/api/thermal/arm").status_code == 200
            assert c.post(f"/api/{kind}/start").status_code == 409
            c.post("/api/thermal/disarm")


def test_disarm_waits_for_a_loop_tick_in_progress(tmp_path):
    # Else that tick's setpoint could land after the operator took the power back.
    with _client(tmp_path) as c:
        th, order = c.app.state.thermal, []
        real_tick, real_disarm = th.tick, th.disarm

        def slow_tick(dt):
            order.append("tick")
            time.sleep(0.15)
            real_tick(dt)
            order.append("done")

        th.tick = slow_tick
        th.disarm = lambda: order.append("disarm") or real_disarm()
        while not order or order[-1] != "tick":
            time.sleep(0.005)
        c.post("/api/thermal/disarm")
        assert order[order.index("disarm") - 1] == "done"
