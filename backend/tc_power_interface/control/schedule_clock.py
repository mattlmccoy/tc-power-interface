"""Schedule clock: RF-on seconds since the first RF-on after a schedule was loaded (or restarted).

States: ``waiting`` (no RF-on edge yet), ``already_warm`` (RF was already on when loaded: never
starts until :meth:`ScheduleClock.restart`), ``running``, ``paused`` (RF went off, or telemetry was
lost, before the last step ended; sticky, since the part cooled and the simulation no longer
applies) and ``done`` (the last step ended; RF off after that is not a pause).

Pure and clock-injected like ``run_clock.py``; display and record only, never commands anything.
"""

from __future__ import annotations

import threading
from typing import Any

from tc_power_interface.control.run_clock import STALE_S

Event = tuple[str, dict[str, Any]]


class ScheduleClock:
    def __init__(self, total_s: float) -> None:
        self._total_s = float(total_s)
        self._mutex = threading.Lock()
        self.restart()

    def restart(self) -> None:
        """Back to ``waiting`` with nothing counted (the next part)."""
        with self._mutex:
            self._state = "waiting"
            self._seen_off = False
            self._on_s = 0.0
            self._pause_at_s: float | None = None
            self._pause_s = 0.0
            self._prev_rf: bool | None = None
            self._prev_now: float | None = None

    def reset_link(self) -> None:
        """Forget the previous poll (device detached / link dropped); counts are kept."""
        with self._mutex:
            self._prev_rf = None
            self._prev_now = None

    def update(self, now_s: float, rf_on: bool | None) -> list[Event]:
        """Advance by one controller poll; returns the events to record."""
        with self._mutex:
            events = self._advance(now_s, rf_on)
            self._prev_rf, self._prev_now = rf_on, now_s
            return events

    def _advance(self, now_s: float, rf_on: bool | None) -> list[Event]:
        if self._state == "already_warm":
            return []
        if self._state == "waiting":
            if rf_on is False:
                self._seen_off = True
            elif rf_on is True:
                if not self._seen_off:
                    self._state = "already_warm"
                    return []
                self._state = "running"
                return [("schedule_started", {})]
            return []
        dt = None
        if self._prev_now is not None and 0.0 <= now_s - self._prev_now <= STALE_S:
            dt = now_s - self._prev_now
        events: list[Event] = []
        if dt is not None and self._prev_rf is True and rf_on is not None:
            self._on_s += dt
        elif dt is not None and self._state == "paused" and self._prev_rf is not True:
            self._pause_s += dt
        if self._state == "running" and self._on_s >= self._total_s:  # paused never un-pauses
            self._state = "done"
            events.append(("schedule_done", {}))
        if self._state == "running" and rf_on is not True:
            self._state = "paused"
            self._pause_at_s = round(self._on_s, 3)
            events.append(("schedule_paused", {"at_s": self._pause_at_s}))
        return events

    def snapshot(self) -> dict[str, Any]:
        with self._mutex:
            return {
                "state": self._state,
                "on_s": round(self._on_s, 3),
                "started": self._state in ("running", "paused", "done"),
                "pause_at_s": self._pause_at_s,
                "pause_s": round(self._pause_s, 3),
                "already_warm": self._state == "already_warm",
            }
