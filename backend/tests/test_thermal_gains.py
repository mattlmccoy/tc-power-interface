"""The thermal loop's gains come from the live plant estimate (the shadow loop's tuning), frozen
when the operator hands over. 2026-12-22: the old fixed 8 W/C and 2 W/(C s) swung 0-250 W on a
60 s part.
The parts here are first-order models with a 5 s delay, not fits to rig data."""

from collections import deque

import pytest

from tc_power_interface.control.cockpit import ENGAGE_CONFIDENCE, CockpitObserver
from tc_power_interface.control.plant_estimator import PlantEstimate
from tc_power_interface.control.safety import SafetyLimits
from tc_power_interface.control.shadow_loop import MAX_STEP_W
from tc_power_interface.control.temperature import TemperatureSample
from tc_power_interface.control.thermal_loop import ThermalController, ThermalPhase, ThermalPlan


def est(k, tau):
    return PlantEstimate(k_c_per_w=k, tau_s=tau, confidence=0.9, t_amb_c=25.0, updates=50)


class Rig:
    """Generator + first-order part + camera in one."""

    backend = "serial"

    def __init__(self, k, tau, w=0.0):
        self.k, self.tau, self.w, self.t = k, tau, w, 25.0
        self.valid = True
        self.limits = SafetyLimits(max_forward_w=350)
        self._delay = deque([w] * 5)

    def set_setpoint(self, w):
        self.w = float(w)
        return w

    def snapshot(self):
        return {"state": "connected",
                "telemetry": {"rf_on": True, "forward_w": self.w, "load_w": self.w}}

    def read(self):
        return TemperatureSample(celsius=self.t, valid=self.valid, ts=0.0, max_c=self.t + 5)

    def second(self):
        self._delay.append(self.w)
        self.t += (self.k * self._delay.popleft() - (self.t - 25.0)) / self.tau


def _loop(rig, plant, **kw):
    plan = ThermalPlan(target_c=120, soak_s=3600, loop_ceiling_w=250, **kw)
    tc = ThermalController(rig, rig, plan=plan, mode="auto", plant=lambda: plant)
    tc.start()
    return tc


@pytest.mark.parametrize(("k", "tau"), [(1.0, 300.0), (1.0, 60.0), (1.25, 10.0), (0.5, 180.0)])
def test_estimated_gains_hold_the_target_without_swinging(k, tau):
    rig = Rig(k, tau)
    tc = _loop(rig, est(k, tau))
    tc.arm()
    temps, watts = [], []
    for _ in range(1800):
        rig.second()
        tc.tick(1.0)
        temps.append(rig.t)
        watts.append(rig.w)
    assert max(temps) < 123.0
    assert max(watts[1200:]) - min(watts[1200:]) < 10.0
    assert abs(temps[-1] - 120.0) < 1.0


def test_arm_is_refused_without_a_confident_estimate():
    tc = _loop(Rig(1.0, 60.0), None)
    with pytest.raises(RuntimeError, match="estimate"):
        tc.arm()
    assert tc.armed is False


def test_the_gains_are_frozen_at_the_hand_over():
    a, b = Rig(1.0, 60.0, w=50.0), Rig(1.0, 60.0, w=50.0)
    ta, tb = _loop(a, est(1.0, 60.0)), _loop(b, est(1.0, 60.0))
    ta.arm()
    tb.arm()
    tb.plant = lambda: None  # the live estimate goes invalid mid-run, e.g. after a retune
    for _ in range(300):
        for rig, tc in ((a, ta), (b, tb)):
            rig.second()
            tc.tick(1.0)
    assert b.w == a.w > 0
    tb.disarm()
    tb.tick(1.0)
    assert tb.recommended_w is None  # handed back: the frozen gains are gone too


def test_power_moves_at_most_one_step_per_five_seconds_at_any_tick_rate():
    rig = Rig(1.0, 60.0, w=40.0)
    tc = _loop(rig, est(1.0, 60.0))
    tc.arm()
    for _ in range(10):  # 5 s of 0.5 s ticks, far below target
        tc.tick(0.5)
    assert 40.0 < rig.w <= 40.0 + MAX_STEP_W


def test_power_comes_back_after_a_brief_dropout():
    rig = Rig(1.0, 60.0, w=90.0)
    rig.t = 115.0
    tc = _loop(rig, est(1.0, 60.0))
    tc.arm()
    tc.tick(1.0)
    before = rig.w
    rig.valid = False
    tc.tick(1.0)
    assert rig.w == 0.0
    rig.valid = True
    for _ in range(4):  # back at max_step_w (25 W) per tick, not wound up again from 0
        tc.tick(1.0)
    assert abs(rig.w - before) <= MAX_STEP_W


def test_advisory_without_an_estimate_recommends_nothing_and_says_why():
    rig = Rig(1.0, 60.0, w=40.0)
    tc = _loop(rig, None)
    tc.mode = "advisory"
    tc.tick(1.0)
    snap = tc.snapshot()
    assert snap["recommended_w"] is None and rig.w == 40.0
    assert "estimate" in snap["reason"]


def test_the_cockpit_offers_a_plant_only_at_the_engage_confidence():
    obs = CockpitObserver()
    assert obs.plant() is None
    obs._estimate = est(1.0, 60.0)
    assert obs.plant() is None  # drift unknown: honest confidence is only half the fit
    for t in range(0, 130, 5):
        obs._drift.add(float(t), obs._estimate)
    assert obs.plant() == obs._estimate
    assert ENGAGE_CONFIDENCE == 0.6  # the Engage gate, cockpit spec section 4


def test_the_soak_starts_and_ends_though_the_part_settles_just_below_target():
    # Estimated gains approach the target from below (119.9 C on this part, noise-free). A soak
    # that waited for >= 120 C never began, so the loop held the part hot for good.
    rig = Rig(1.0, 300.0)
    tc = _loop(rig, est(1.0, 300.0))
    tc.plan = ThermalPlan(target_c=120, soak_s=60, loop_ceiling_w=250)
    tc.arm()
    for _ in range(1500):
        rig.second()
        tc.tick(1.0)
    assert tc.phase in (ThermalPhase.COOL, ThermalPhase.DONE)
    assert rig.w == 0.0
