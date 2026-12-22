"""What the thermal loop COMMANDS when its temperature is lost or the part is too hot.

2026-12-22: with the camera lost the loop only set ``recommended_w = 0`` and said "holding at 0 W"
while the generator stayed at its last power (250 W for the remaining 340 s, no setpoint call). The
fake generator below holds its last setpoint, as the real one does.
"""

import math

import pytest

from tc_power_interface.control.plant_estimator import PlantEstimate
from tc_power_interface.control.safety import SafetyLimits
from tc_power_interface.control.temperature import TemperatureSample
from tc_power_interface.control.thermal_loop import SENSOR_GRACE_S, ThermalController, ThermalPlan

EST = PlantEstimate(k_c_per_w=1.0, tau_s=60.0, confidence=0.9, t_amb_c=25.0, updates=50)


class Generator:
    backend = "serial"

    def __init__(self, forward_w=150.0):
        self.limits = SafetyLimits(max_forward_w=350)
        self.forward_w = forward_w
        self.rf_on = True
        self.setpoints = []
        self.fail_setpoint = False
        self.dead = False

    def set_setpoint(self, w):
        if self.fail_setpoint or self.dead:
            raise OSError("no ACK")
        self.setpoints.append(w)
        self.forward_w = float(w)
        return w

    def disable_rf(self):
        if self.dead:
            raise OSError("link down")
        self.rf_on = False
        self.forward_w = 0.0

    def snapshot(self):
        return {
            "state": "connected",
            "telemetry": {
                "rf_on": self.rf_on, "forward_w": self.forward_w, "load_w": self.forward_w,
            },
        }


class Camera:
    def __init__(self, c=60.0, max_c=70.0):
        self.c, self.max_c, self.valid = c, max_c, True

    def read(self):
        return TemperatureSample(celsius=self.c, valid=self.valid, ts=0.0, max_c=self.max_c)


def _driving(**plan):
    gen, cam = Generator(), Camera()
    tc = ThermalController(gen, cam, plan=ThermalPlan(target_c=120, **plan), mode="auto",
                           plant=lambda: EST)
    tc.start()
    tc.arm()
    return gen, cam, tc


# --- lost temperature -----------------------------------------------------------------------------
def test_lost_temperature_while_driving_commands_zero_watts_and_keeps_rf_on():
    gen, cam, tc = _driving()
    cam.valid = False
    tc.tick(0.5)
    assert gen.forward_w == 0.0
    assert gen.setpoints[-1] == 0
    assert tc.applied_w == 0
    assert gen.rf_on is True  # FLIR contract 2026-09-08: 0 W with RF held on
    assert "commanded 0 W" in tc.snapshot()["reason"]


def test_a_non_finite_temperature_marked_valid_is_a_lost_temperature():
    gen, cam, tc = _driving()
    cam.c = math.nan
    tc.tick(0.5)
    assert gen.forward_w == 0.0


def test_a_brief_dropout_resumes_but_a_long_one_disarms():
    gen, cam, tc = _driving()
    cam.valid = False
    tc.tick(0.5)
    assert tc.armed is True
    cam.valid = True
    tc.tick(0.5)
    cam.valid = False
    for _ in range(int(SENSOR_GRACE_S / 0.5)):  # the grace restarts after a good reading
        tc.tick(0.5)
    assert tc.armed is True
    tc.tick(0.5)
    assert tc.armed is False
    assert "disarmed" in tc.reason
    cam.valid = True
    n = len(gen.setpoints)
    tc.tick(0.5)
    assert len(gen.setpoints) == n and gen.forward_w == 0.0  # no auto-resume
    assert "disarmed" in tc.snapshot()["reason"]  # still says why it stopped
    tc.arm()
    tc.tick(0.5)
    assert "disarmed" not in tc.snapshot()["reason"]


def test_lost_temperature_when_not_driving_commands_nothing_and_says_so():
    gen, cam, tc = _driving()
    tc.mode = "advisory"
    cam.valid = False
    tc.tick(0.5)
    assert gen.setpoints == [] and gen.forward_w == 150.0  # the operator's power is theirs
    assert "0 W" not in tc.reason and "not driving" in tc.reason


def test_rf_is_turned_off_if_the_zero_watt_command_fails():
    gen, cam, tc = _driving()
    cam.valid, gen.fail_setpoint = False, True
    tc.tick(0.5)
    assert gen.rf_on is False
    assert "RF off" in tc.reason


# --- hottest-pixel cutoff -------------------------------------------------------------------------
def test_hottest_pixel_cutoff_commands_zero_disarms_and_latches():
    gen, cam, tc = _driving(abort_c=150)
    cam.max_c = 150.0  # the control (mean) temperature is still 60 C
    tc.tick(0.5)
    assert gen.forward_w == 0.0 and tc.armed is False
    snap = tc.snapshot()
    assert snap["aborted"] is True and snap["control_max_c"] == 150.0
    assert "150.0 C" in snap["reason"] and "commanded 0 W" in snap["reason"]
    cam.max_c = 60.0
    n = len(gen.setpoints)
    tc.tick(0.5)
    assert tc.aborted is True and len(gen.setpoints) == n  # cooling alone never resumes it
    assert "150.0 C" in tc.snapshot()["reason"]  # still says why it stopped


def test_rearm_after_a_cutoff_needs_a_known_cooler_part():
    gen, cam, tc = _driving(abort_c=150)
    cam.max_c = 155.0
    tc.tick(0.5)
    for max_c, valid in ((145.0, True), (100.0, False), (None, True)):
        cam.max_c, cam.valid = max_c, valid
        tc.tick(0.5)
        with pytest.raises(RuntimeError):
            tc.arm()
        assert tc.armed is False
    cam.max_c, cam.valid = 139.9, True  # below cutoff - 10 C
    tc.tick(0.5)
    tc.arm()
    assert tc.armed is True and tc.aborted is False


def test_restarting_the_loop_does_not_clear_a_cutoff():
    gen, cam, tc = _driving(abort_c=150)
    cam.max_c = 155.0
    tc.tick(0.5)
    tc.stop()
    tc.start()
    tc.tick(0.5)
    assert tc.aborted is True


def test_cutoff_in_advisory_latches_but_commands_nothing():
    gen, cam, tc = _driving(abort_c=150)
    tc.mode = "advisory"
    cam.max_c = 155.0
    tc.tick(0.5)
    assert gen.setpoints == [] and tc.aborted is True and tc.recommended_w == 0.0
    assert "commanded" not in tc.reason


def test_cutoff_holds_on_the_simulated_backend_which_drives_without_an_arm():
    gen, cam, tc = _driving(abort_c=150)
    gen.backend = "simulated"
    cam.max_c = 155.0
    tc.tick(0.5)
    cam.max_c = 60.0
    tc.tick(0.5)
    assert gen.forward_w == 0.0


def test_cutoff_is_tighten_only():
    kw = dict(target_c=120, soak_s=30, approach_band_c=15, loop_ceiling_w=200, max_step_w=25,
              done_below_c=50, max_forward_w=350)
    assert ThermalPlan().abort_c == 250.0
    assert ThermalPlan.bounded(**kw).abort_c == 250.0
    assert ThermalPlan.bounded(**kw, abort_c=400).abort_c == 250.0
    assert ThermalPlan.bounded(**kw, abort_c=150).abort_c == 150.0


# --- power-off that fails, RF loss, hand-back (review, 2026-12-22) ---
def test_cutoff_latches_and_keeps_trying_when_no_power_off_command_gets_through():
    gen, cam, tc = _driving(abort_c=150)
    cam.max_c, gen.dead = 155.0, True
    tc.tick(0.5)
    assert tc.aborted is True and tc.armed is False
    assert "retrying" in tc.snapshot()["reason"] and gen.forward_w == 150.0
    cam.max_c = 130.0
    with pytest.raises(RuntimeError, match="power-off"):
        tc.arm()  # cool enough, but the old power is still on
    tc.stop()  # stopping the loop must not end the retries
    gen.dead = False
    tc.tick(0.5)
    assert gen.forward_w == 0.0 and "commanded 0 W" in tc.snapshot()["reason"]
    n = len(gen.setpoints)
    tc.tick(0.5)
    assert len(gen.setpoints) == n  # once is enough: the operator has the power back


def test_rf_loss_or_a_fault_while_driving_zeroes_the_setpoint():
    # The generator keeps its setpoint: without this, RF back on resumed the loop's last power.
    for state in ("connected", "fault"):
        gen, cam, tc = _driving()
        real = gen.snapshot
        gen.snapshot = lambda real=real, state=state: {**real(), "state": state}
        gen.rf_on = state == "fault"
        tc.tick(0.5)
        assert gen.setpoints == [0] and tc.armed is False
        assert "commanded 0 W" in tc.snapshot()["reason"]


def test_rf_loss_in_advisory_commands_nothing():
    gen, cam, tc = _driving()
    tc.mode, gen.rf_on = "advisory", False
    tc.tick(0.5)
    assert gen.setpoints == [] and tc.armed is False


def test_no_hottest_pixel_means_no_drive_on_real_hardware():
    # The simulated part has no hottest pixel and never goes stale: the cutoff could never act.
    gen, cam, tc = _driving()
    cam.max_c = None
    tc.tick(0.5)
    assert gen.forward_w == 0.0
    tc.disarm()
    with pytest.raises(RuntimeError, match="camera"):
        tc.arm()


def test_arm_needs_a_running_loop():
    gen, cam, tc = _driving()
    tc.stop()
    with pytest.raises(RuntimeError, match="start"):
        tc.arm()


@pytest.mark.parametrize("end", ["disarm", "stop"])
def test_disarm_and_stop_command_zero_watts_while_driving(end):
    # Matt, 2026-12-22: taking the power back from the loop must not leave its last power on.
    gen, cam, tc = _driving()
    tc.tick(0.5)
    getattr(tc, end)()
    assert gen.forward_w == 0.0 and gen.setpoints[-1] == 0  # at once, not on the next tick
    assert gen.rf_on is True and tc.armed is False
    sent = len(gen.setpoints)
    tc.tick(0.5)
    assert len(gen.setpoints) == sent  # handed back: nothing more is commanded
    assert f"loop {end}" in tc.snapshot()["reason"]
    assert "commanded 0 W, RF still on" in tc.snapshot()["reason"]


@pytest.mark.parametrize("end", ["disarm", "stop"])
def test_disarm_and_stop_leave_the_operators_power_alone_when_not_driving(end):
    gen, cam, tc = _driving()
    tc.mode = "advisory"
    getattr(tc, end)()
    getattr(tc, end)()  # again, now unarmed
    assert gen.setpoints == [] and gen.forward_w == 150.0


@pytest.mark.parametrize("end", ["disarm", "stop"])
def test_a_failed_zero_on_disarm_or_stop_turns_rf_off(end):
    gen, cam, tc = _driving()
    gen.fail_setpoint = True
    getattr(tc, end)()
    assert gen.rf_on is False
    assert "commanded RF off" in tc.snapshot()["reason"]


def test_stop_after_an_estop_sends_nothing_and_does_not_report_a_failure():
    # E-STOP, device disarm and a lost link release control after commanding RF off, then stop the
    # loop: a refused 0 W there is not a failure, and must not stay pending for the next link.
    gen, cam, tc = _driving()
    gen.armed, gen.fail_setpoint = False, True
    gen.disable_rf = lambda: pytest.fail("RF off was already commanded")
    tc.stop()
    assert tc.armed is False and tc._off_pending == ""
    assert "RF off already commanded" in tc.snapshot()["reason"]
