"""Schedule clock: RF-on seconds since the first RF-on after load. Loaded with RF already on = the
part is already warm (never starts until a restart). RF off before the end = paused (sticky). The
end of the last step = done, and RF off after that is not a pause. Times are made up."""

from tc_power_interface.control.schedule_clock import ScheduleClock


def _feed(clock, start, stop, rf_on, step=0.5):
    events, t = [], start
    while t < stop - 1e-9:
        events += clock.update(t, rf_on)
        t += step
    return events, t


def _labels(events):
    return [label for label, _ in events]


def test_waits_until_rf_turns_on():
    c = ScheduleClock(600.0)
    _feed(c, 0.0, 5.0, False)
    s = c.snapshot()
    assert s["state"] == "waiting" and s["on_s"] == 0.0 and s["started"] is False


def test_off_to_on_edge_starts_and_counts_rf_on_seconds():
    c = ScheduleClock(600.0)
    ev, t = _feed(c, 0.0, 2.0, False)
    ev2, t = _feed(c, t, t + 10.5, True)
    assert _labels(ev2)[:1] == ["schedule_started"]
    s = c.snapshot()
    assert s["state"] == "running" and s["started"] is True
    assert s["on_s"] == 10.0  # the first poll at the edge only marks time zero


def test_loaded_while_rf_on_is_already_warm_until_restart():
    c = ScheduleClock(600.0)
    _, t = _feed(c, 0.0, 5.0, True)
    assert c.snapshot()["state"] == "already_warm" and c.snapshot()["already_warm"] is True
    _, t = _feed(c, t, t + 2.0, False)
    _, t = _feed(c, t, t + 5.0, True)
    assert c.snapshot()["state"] == "already_warm" and c.snapshot()["on_s"] == 0.0
    c.restart()
    _, t = _feed(c, t, t + 2.0, False)
    ev, t = _feed(c, t, t + 3.0, True)
    assert "schedule_started" in _labels(ev) and c.snapshot()["state"] == "running"


def test_rf_off_before_the_end_pauses_and_stays_paused():
    c = ScheduleClock(600.0)
    _, t = _feed(c, 0.0, 1.0, False)
    _, t = _feed(c, t, t + 20.5, True)
    ev, t = _feed(c, t, t + 30.0, False)
    assert _labels(ev) == ["schedule_paused"]
    assert ev[0][1]["at_s"] == 20.5  # the off-edge interval was RF-on
    s = c.snapshot()
    assert s["state"] == "paused" and s["pause_at_s"] == 20.5
    assert 29.0 <= s["pause_s"] <= 30.0
    _, t = _feed(c, t, t + 10.0, True)
    s = c.snapshot()
    assert s["state"] == "paused" and s["on_s"] > 20.0  # still counts, still paused


def test_reaching_the_total_is_done_and_rf_off_after_is_not_a_pause():
    c = ScheduleClock(10.0)
    _, t = _feed(c, 0.0, 1.0, False)
    ev, t = _feed(c, t, t + 15.0, True)
    assert _labels(ev).count("schedule_done") == 1
    ev, t = _feed(c, t, t + 5.0, False)
    assert ev == [] and c.snapshot()["state"] == "done"


def test_a_poll_gap_longer_than_stale_adds_nothing():
    c = ScheduleClock(600.0)
    c.update(0.0, False)
    c.update(1.0, True)
    c.update(2.0, True)
    c.update(12.0, True)  # 10 s gap: a stall, not RF-on time
    assert c.snapshot()["on_s"] == 1.0


def test_lost_telemetry_after_start_pauses():
    c = ScheduleClock(600.0)
    _, t = _feed(c, 0.0, 1.0, False)
    _, t = _feed(c, t, t + 5.0, True)
    ev = c.update(t, None)
    assert _labels(ev) == ["schedule_paused"] and c.snapshot()["state"] == "paused"


def test_paused_stays_paused_even_past_the_total():
    c = ScheduleClock(10.0)
    _, t = _feed(c, 0.0, 1.0, False)
    _, t = _feed(c, t, t + 5.0, True)
    _, t = _feed(c, t, t + 2.0, False)
    ev, t = _feed(c, t, t + 20.0, True)  # RF back on and past the end
    assert c.snapshot()["state"] == "paused"
    assert "schedule_done" not in _labels(ev)
