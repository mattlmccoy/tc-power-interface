"""In-situ thermal closed loop: a pure ramp/approach/soak/cool control law and the controller that
applies it. Safety: the loop only adjusts the RF *setpoint* (bounded); it NEVER enables RF, and it
disarms on a fault or loss of RF. See the design spec under docs/superpowers/specs/.
"""

from __future__ import annotations

import enum
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tc_power_interface.control.plant_estimator import GRID_S, PlantEstimate
from tc_power_interface.control.shadow_loop import SETTLE_BAND_C, ShadowLoop, pi_gains

logger = logging.getLogger(__name__)

#: Hard bounds for the thermal plan (tighten-only; loop_ceiling_w is also clamped to max_forward_w).
THERMAL_BOUNDS: dict[str, tuple[float, float]] = {
    "target_c": (30, 300),
    "soak_s": (0, 3600),
    "approach_band_c": (1, 60),
    "loop_ceiling_w": (0, 400),
    "max_step_w": (1, 50),
    "done_below_c": (25, 200),
    "abort_c": (50, 250),  # hottest-pixel cutoff: 250 C (Matt, 2026-09-07) can only be tightened
}
#: A lost temperature commands 0 W at once; lost for longer than this also disarms the loop.
SENSOR_GRACE_S = 3.0
#: Re-arming after a hottest-pixel cutoff needs the hottest pixel this far below the cutoff.
ABORT_HYST_C = 10.0


class ThermalPhase(enum.Enum):
    RAMP = "ramp"
    APPROACH = "approach"
    SOAK = "soak"
    COOL = "cool"
    DONE = "done"


#: Phases only advance (never regress), so a dip below target during soak does not reset the soak.
_PHASE_ORDER = {
    ThermalPhase.RAMP: 0,
    ThermalPhase.APPROACH: 1,
    ThermalPhase.SOAK: 2,
    ThermalPhase.COOL: 3,
    ThermalPhase.DONE: 4,
}


@dataclass(frozen=True)
class ThermalPlan:
    target_c: float = 185.0  # ~melt temp of nylon 12 (PA12), the powder being sintered
    soak_s: float = 30.0
    approach_band_c: float = 15.0
    loop_ceiling_w: int = 200
    max_step_w: int = 25
    done_below_c: float = 50.0
    abort_c: float = 250.0

    @classmethod
    def bounded(cls, *, target_c: float, soak_s: float, approach_band_c: float,
                loop_ceiling_w: float, max_step_w: float, done_below_c: float,
                max_forward_w: int, abort_c: float = 250.0) -> ThermalPlan:
        def clamp(name: str, v: float) -> float:
            lo, hi = THERMAL_BOUNDS[name]
            return max(lo, min(v, hi))

        return cls(
            target_c=clamp("target_c", target_c),
            soak_s=clamp("soak_s", soak_s),
            approach_band_c=clamp("approach_band_c", approach_band_c),
            loop_ceiling_w=int(min(clamp("loop_ceiling_w", loop_ceiling_w), max_forward_w)),
            max_step_w=int(clamp("max_step_w", max_step_w)),
            done_below_c=clamp("done_below_c", done_below_c),
            abort_c=clamp("abort_c", abort_c),
        )


@dataclass(frozen=True)
class ThermalCommand:
    phase: ThermalPhase
    reason: str


def plan_step(*, temp_c: float, phase: ThermalPhase, elapsed_soak_s: float,
              plan: ThermalPlan) -> ThermalCommand:
    """Pure phase logic: the new phase and why. The power comes from ThermalController's PI loop."""
    if phase is ThermalPhase.DONE:
        return ThermalCommand(ThermalPhase.DONE, "done")
    if phase is ThermalPhase.COOL:
        if temp_c < plan.done_below_c:
            return ThermalCommand(ThermalPhase.DONE, "cooled below done threshold")
        return ThermalCommand(ThermalPhase.COOL, "cooling")
    if phase is ThermalPhase.SOAK and elapsed_soak_s >= plan.soak_s:
        return ThermalCommand(ThermalPhase.COOL, "soak complete -> cool")
    if temp_c >= plan.target_c - SETTLE_BAND_C:  # the PI loop settles just below the target
        return ThermalCommand(ThermalPhase.SOAK, "soaking near target")
    if temp_c >= plan.target_c - plan.approach_band_c:
        return ThermalCommand(ThermalPhase.APPROACH, "approaching target; easing off")
    return ThermalCommand(ThermalPhase.RAMP, "ramping to target")


class ThermalController:
    """Runs ``plan_step`` against a temperature source + the main Controller.

    Drives ``controller.set_setpoint`` only when the arming gate allows; otherwise advisory. NEVER
    calls ``enable_rf``. A fault or loss of RF disarms.

    The power is the shadow loop's PI law (:class:`ShadowLoop`) on ``plant()``, the live estimate if
    it is confident, else None. ``arm()`` freezes that estimate, so the gains stay the same for the
    whole hand-over (Matt, 2026-12-22); without one the loop refuses to arm.

    While driving, a lost temperature commands 0 W with RF left on (the FLIR contract), and the
    control ROI's hottest pixel reaching ``plan.abort_c`` commands 0 W, disarms and latches until
    the operator re-arms. If the 0 W command itself fails, RF is turned off; if that fails too, both
    are retried every tick. RF loss or a fault while driving also zeroes the setpoint, so RF back on
    does not resume the loop's last power. Stop and disarm while driving command 0 W too (Matt,
    2026-12-22); in advisory they command nothing.
    """

    def __init__(self, controller: Any, source: Any, *, plan: ThermalPlan,
                 plant: Callable[[], PlantEstimate | None], mode: str = "advisory") -> None:
        self.controller = controller
        self.source = source
        self.plan = plan
        self.plant = plant
        self.mode = mode
        self.running = False
        self.armed = False
        self.phase = ThermalPhase.RAMP
        # None = no trustworthy reading (never 0.0: TC-POWER logged 0.0 C in 43 of 45 runs that
        # way).
        self.control_temp_c: float | None = None
        self.recommended_w: float | None = 0.0  # None = no confident estimate to recommend from
        self.applied_w: float | None = None
        self.reason = ""
        self.aborted = False  # latched hottest-pixel cutoff; only arm() clears it
        self._stopped_by = ""  # why the loop last cut off or disarmed itself, until the next arm()
        self._hottest_c: float | None = None
        self._rf_on = False
        self._off_pending = ""  # why the power must go off, while no power-off command got through
        self._lost_s = 0.0  # how long the temperature has been lost
        self._soak_elapsed_s = 0.0
        self._frozen: PlantEstimate | None = None  # the estimate at the hand-over; used while armed
        self._pi = ShadowLoop()
        self._restart_pi()

    def _restart_pi(self) -> None:
        """Start the PI again from the power at the next step (bumpless), taken at once."""
        self._pi.reset()
        self._pi_w = 0.0
        self._since_step_s = GRID_S

    def _max_forward(self) -> int:
        limits = getattr(self.controller, "limits", None)
        return int(getattr(limits, "max_forward_w", 400))

    def start(self) -> None:
        self.running = True
        self.phase = ThermalPhase.RAMP
        self._soak_elapsed_s = 0.0
        self._restart_pi()

    def stop(self) -> None:
        self.running = False
        self._hand_back("loop stopped")

    def arm(self) -> None:
        """Hand the loop the setpoint, with the gains of the estimate as it is now. Refused after a
        cutoff until the part is KNOWN cooler, and without a confident estimate."""
        plant = self.plant()
        if plant is None:
            raise RuntimeError("no confident heating estimate yet: keep heating by hand")
        if not self.running:
            raise RuntimeError("start the temperature loop first")
        if self._off_pending:
            raise RuntimeError("the last power-off has not been confirmed yet")
        self._sample()
        if self._blind():
            raise RuntimeError("no usable camera reading of the control region")
        if self.aborted:
            limit = self.plan.abort_c - ABORT_HYST_C
            if self._hottest_c is None or self._hottest_c >= limit:
                now = "unknown" if self._hottest_c is None else f"{self._hottest_c:.1f} C"
                raise RuntimeError(
                    f"over-temperature cutoff: hottest pixel is {now}, must be below {limit:.0f} C"
                )
            self.aborted = False
        self._stopped_by = ""
        self._frozen = plant
        self._restart_pi()
        self.armed = True

    def disarm(self) -> None:
        self._hand_back("loop disarmed")

    def _hand_back(self, cause: str) -> None:
        """Disarm. If the loop held the setpoint, take its power off, not just let go of it."""
        driving = self.armed and self.mode == "auto"
        self.armed = False
        if not driving:
            return
        if getattr(self.controller, "armed", True):
            self._power_off(cause)
        else:  # E-STOP, device disarm or a lost link: each commands RF off as it releases control
            self.reason = f"{cause}: RF off already commanded"
        self._stopped_by = self.reason

    def _read(self, tel: dict[str, Any], dt_s: float) -> float | None:
        """Read the source into control_temp_c / the hottest pixel; None = no usable reading."""
        if hasattr(self.source, "step"):
            self.source.step(load_w=float(tel.get("load_w", 0.0)), dt_s=dt_s)
        return self._sample()

    def _sample(self) -> float | None:
        s = self.source.read()
        ok = s.valid and math.isfinite(s.celsius)
        self.control_temp_c = s.celsius if ok else None
        self._hottest_c = s.max_c if ok and s.max_c is not None and math.isfinite(s.max_c) else None
        return self.control_temp_c

    def _blind(self) -> bool:
        """Real hardware with no temperature or no hottest pixel (e.g. the simulated source): the
        cutoff could never act, so the loop must not drive."""
        return self._backend() != "simulated" and (
            self.control_temp_c is None or self._hottest_c is None
        )

    def _back_off(self, cause: str, drive: bool) -> None:
        """Recommend 0 W and, if the loop is driving, command it. ``reason`` says what was done."""
        self.recommended_w = 0.0
        self.applied_w = None
        if not drive:
            self.reason = f"{cause}: loop is not driving, power left to the operator"
            return
        self._power_off(cause)

    def _power_off(self, cause: str) -> None:
        """Command 0 W, else RF off (and disarm), else keep it pending for the next tick."""
        try:
            self.applied_w = self.controller.set_setpoint(0)
            self._off_pending = ""
            self.reason = f"{cause}: commanded 0 W, RF {'still on' if self._rf_on else 'is off'}"
            return
        except Exception:  # noqa: BLE001 - any failed 0 W command must still remove the power
            logger.exception("0 W command failed; turning RF off")
        self.armed = False
        try:
            self.controller.disable_rf()
            self._off_pending = ""
            self.reason = f"{cause}: 0 W command failed, commanded RF off"
        except Exception:  # noqa: BLE001 - retried every tick until one command gets through
            logger.exception("RF off failed too; retrying")
            self._off_pending = cause
            self.reason = f"{cause}: 0 W and RF off both FAILED, retrying. Use the E-STOP"
        self._stopped_by = self.reason

    def _observe(self, dt_s: float) -> None:
        """Loop stopped: read the temperature for display/recording only. Never computes or commands
        power (recommended 0, applied None)."""
        self._read(self.controller.snapshot().get("telemetry") or {}, dt_s)
        self.recommended_w = 0.0
        self.applied_w = None

    def observe(self, dt_s: float) -> None:
        """The stopped-loop read, callable when no generator is polling (the operator's idle
        observer). Reads the temperature only; never computes or commands power, even if called
        while the loop is running — in which case it also clears that loop's recommended_w (to 0)
        and applied_w (to None): with no generator the loop has nothing to recommend or apply."""
        self._observe(dt_s)

    def _backend(self) -> str:
        return str(getattr(self.controller, "backend", "simulated"))

    def _may_drive(self, rf_on: bool, faulted: bool) -> bool:
        if self.mode != "auto" or faulted or self.aborted:
            return False
        if self._backend() == "simulated":
            return True
        return bool(rf_on and self.armed)

    def tick(self, dt_s: float) -> None:
        snap = self.controller.snapshot()
        tel = snap.get("telemetry") or {}
        rf_on = self._rf_on = bool(tel.get("rf_on"))
        faulted = snap.get("state") == "fault"
        if self._off_pending:
            self._power_off(self._off_pending)
            self._stopped_by = self.reason
        elif self.armed and (faulted or not rf_on):  # lose RF or fault -> disarm
            self.armed = False
            if self.mode == "auto" and self._backend() != "simulated":
                self._power_off("generator fault" if faulted else "RF went off")
                self._stopped_by = self.reason
        if not self.running:
            self._observe(dt_s)  # the temperature is read and logged even when the loop is stopped
            return
        temp_c = self._read(tel, dt_s)
        drive = self._may_drive(rf_on, faulted)
        if temp_c is None or (drive and self._blind()):
            # Absent/stale temperature (e.g. FLIR before a frame) must never be treated as 0 C and
            # ramped from. The generator holds its last setpoint, so 0 W has to be COMMANDED.
            self._lost_s += dt_s
            self._back_off("temperature reading invalid", drive)
            if drive and self._lost_s > SENSOR_GRACE_S:
                self.armed = False
                self.reason += f"; lost for over {SENSOR_GRACE_S:.0f} s, loop disarmed"
                self._stopped_by = self.reason
            return
        self._lost_s = 0.0
        if self.aborted:
            self._back_off("over-temperature cutoff latched", False)
            return
        if self._hottest_c is not None and self._hottest_c >= self.plan.abort_c:
            self.aborted, self.armed = True, False  # first: a failing command must not skip it
            self._back_off(
                f"hottest pixel {self._hottest_c:.1f} C reached the {self.plan.abort_c:.0f} C "
                "cutoff", drive,
            )
            self._stopped_by = self.reason
            return

        current = float(tel.get("forward_w", 0.0))
        cmd = plan_step(temp_c=temp_c, phase=self.phase,
                        elapsed_soak_s=self._soak_elapsed_s, plan=self.plan)
        # Phases only advance (a dip below target during soak does not reset it).
        if _PHASE_ORDER[cmd.phase] >= _PHASE_ORDER[self.phase]:
            self.phase = cmd.phase
        if self.phase is ThermalPhase.SOAK:
            self._soak_elapsed_s += dt_s

        power, self.reason = 0.0, cmd.reason
        if self.phase in (ThermalPhase.COOL, ThermalPhase.DONE):
            self._restart_pi()
        else:
            plant = self._frozen if self.armed else self.plant()
            if plant is None or plant.k_c_per_w is None or plant.tau_s is None:
                self._restart_pi()
                self.recommended_w = self.applied_w = None
                self.reason = "no confident heating estimate yet: power left to the operator"
                return
            power = self._pi_power(plant, temp_c, current, dt_s)
            kc, ti = pi_gains(plant.k_c_per_w, plant.tau_s)
            self.reason += f" (gains {kc:.2f} W/C, {ti:.0f} s)"
        self.recommended_w = power
        self.applied_w = self.controller.set_setpoint(int(power)) if drive else None

    def _pi_power(self, plant: PlantEstimate, temp_c: float, current_w: float, dt_s: float
                  ) -> float:
        """One PI step per GRID_S, held in between. A brief dropout does not restart it, so the
        power returns to where it was, at most ``max_step_w`` per tick from the actual power."""
        ceiling = float(min(self.plan.loop_ceiling_w, self._max_forward()))
        self._since_step_s += dt_s
        if self._since_step_s >= GRID_S:
            self._since_step_s = 0.0
            out = self._pi.step(plant, temp_c=temp_c, power_w=current_w,
                                target_c=self.plan.target_c, ceiling_w=ceiling)
            self._pi_w = out.suggest_w or 0.0  # None = non-finite input: 0 W
        step = self.plan.max_step_w
        return max(0.0, min(max(current_w - step, min(self._pi_w, current_w + step)), ceiling))

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "phase": self.phase.value,
            "mode": self.mode,
            "armed": self.armed,
            "control_temp_c": (
                None if self.control_temp_c is None else round(self.control_temp_c, 1)
            ),
            "control_max_c": self._hottest_c,
            "target_c": self.plan.target_c,
            "recommended_w": (
                None if self.recommended_w is None else round(self.recommended_w, 1)
            ),
            "applied_w": self.applied_w,
            "reason": self._stopped_by or self.reason,
            "aborted": self.aborted,
        }
