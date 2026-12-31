"""Holds the loaded heating schedule, the operator's region-to-camera matches and the schedule
clock. Ticked once per poll with numbers (RF state, camera roster, feed health) and read by the
API, the recorder and the UI. Display and record only: it holds no reference to the generator.
"""

from __future__ import annotations

import threading
from typing import Any

from tc_power_interface.control.heating_schedule import (
    Schedule,
    ScheduleError,
    parse_schedule,
    planned_power,
)
from tc_power_interface.control.schedule_clock import ScheduleClock
from tc_power_interface.control.schedule_readings import region_readings, start_note

Event = tuple[str, dict[str, Any]]

WARM_NOTE = (
    "The part was already warm when the file was loaded (RF on). Restart at 0:00 with RF off to "
    "compare."
)
_COMPARING = ("running", "paused", "done")


def _mmss(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


class ScheduleHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sched: Schedule | None = None
        self._clock: ScheduleClock | None = None
        self._matches: dict[str, str | None] = {}
        self._readings: list[dict[str, Any]] = []
        self._start_note: str | None = None
        self._roster: list[dict[str, Any]] = []
        self._feed: dict[str, Any] | None = None
        self._last_tel_ns: int | None = None

    # --- operator actions -----------------------------------------------------------------
    def load(self, raw: bytes, filename: str) -> list[Event]:
        sched = parse_schedule(raw, filename)  # raises before anything changes
        with self._lock:
            self._sched = sched
            self._clock = ScheduleClock(sched.total_s)
            self._matches = {}
            self._start_note = None
            self._refresh(None)
        return [("schedule_loaded", {
            "filename": filename, "sha256": sched.sha256, "part": sched.part, "made": sched.made,
        })]

    def match(self, region: str, roi: str | None) -> list[Event]:
        with self._lock:
            if self._sched is None:
                raise ScheduleError("no schedule is loaded")
            if region not in {r.name for r in self._sched.regions}:
                raise KeyError(region)
            self._matches[region] = roi or None
            self._refresh(self._compare_t())
        return [("schedule_matched", {"region": region, "roi": roi or None})]

    def restart(self) -> list[Event]:
        with self._lock:
            if self._sched is None or self._clock is None:
                raise ScheduleError("no schedule is loaded")
            self._clock.restart()
            self._matches = {}
            self._start_note = None
            self._refresh(None)
        return [("schedule_restarted", {})]

    def clear(self) -> list[Event]:
        with self._lock:
            self._sched, self._clock, self._matches, self._readings = None, None, {}, []
            self._start_note = None
        return [("schedule_cleared", {})]

    def reset_link(self) -> None:
        with self._lock:
            if self._clock is not None:
                self._clock.reset_link()

    # --- per poll -------------------------------------------------------------------------
    def tick(
        self, now_s: float, rf_on: bool | None, roster: list[dict[str, Any]],
        feed: dict[str, Any] | None, tel_ns: int | None = None,
    ) -> list[Event]:
        with self._lock:
            # The poll loop re-sends its LAST telemetry when reads fail: a timestamp that did
            # not advance is a lost link (RF unknown), never more RF-on time.
            if tel_ns is not None:
                if tel_ns == self._last_tel_ns:
                    rf_on = None
                self._last_tel_ns = tel_ns
            if self._sched is None or self._clock is None:
                return []
            events = self._clock.update(now_s, rf_on)
            self._roster, self._feed = roster, feed
            self._refresh(self._compare_t())
            if any(label == "schedule_started" for label, _ in events):
                self._start_note = start_note(self._sched, self._readings)
            return events

    def _compare_t(self) -> float | None:
        assert self._clock is not None
        snap = self._clock.snapshot()
        return snap["on_s"] if snap["state"] in _COMPARING else None

    def _refresh(self, t_s: float | None) -> None:
        assert self._sched is not None
        self._readings = region_readings(self._sched, self._matches, self._roster, self._feed, t_s)

    # --- reads ----------------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            if self._sched is None or self._clock is None:
                return None
            s, clock = self._sched, self._clock.snapshot()
            notes = []
            if clock["state"] == "already_warm":
                notes.append(WARM_NOTE)
            if clock["pause_at_s"] is not None:
                notes.append(
                    f"RF was off for {_mmss(clock['pause_s'])} at {_mmss(clock['pause_at_s'])}. "
                    "The parts cooled, so camera and simulation no longer compare after that "
                    "point."
                )
            if self._start_note:
                notes.append(self._start_note)
            return {
                "file": {
                    "filename": s.filename, "sha256": s.sha256, "part": s.part, "made": s.made,
                    "simulation": s.simulation, "ambient_c": s.ambient_c, "note": s.note,
                    "limits": {"surface_max_c": s.surface_max_c, "rf_on_minutes": s.rf_on_minutes},
                    "trusted_below_c": s.trusted_below_c, "total_s": s.total_s,
                    "steps": [{"power_w": st.power_w, "seconds": st.seconds} for st in s.steps],
                },
                "clock": clock,
                "plan": planned_power(s, clock["on_s"]),
                "regions": [dict(r) for r in self._readings],
                "notes": notes[:2],
            }

    def record_fields(self) -> dict[str, Any]:
        with self._lock:
            if self._sched is None or self._clock is None:
                return dict.fromkeys(
                    ("sched_file", "sched_sha256", "sched_on_s", "sched_state", "sched_plan_w")
                )
            clock = self._clock.snapshot()
            return {
                "sched_file": self._sched.filename,
                "sched_sha256": self._sched.sha256,
                "sched_on_s": clock["on_s"],
                "sched_state": clock["state"],
                "sched_plan_w": planned_power(self._sched, clock["on_s"])["power_w"],
            }

    def sidecar_rows(self, ts_ns: int) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "host_timestamp_ns": ts_ns, "region": r["region"], "roi": r["roi"],
                    "statistic": r["statistic"], "measured_c": r["camera_c"],
                    "expected_c": r["expected_c"], "status": r["status"],
                }
                for r in self._readings
            ]

    def raw(self) -> tuple[str, bytes, str] | None:
        """(filename, exact bytes, sha256) of the loaded file, read together."""
        with self._lock:
            s = self._sched
            return None if s is None else (s.filename, s.raw, s.sha256)

    def load_event(self) -> tuple[str, dict[str, Any]] | None:
        """The ``schedule_loaded`` event for the loaded file (for each run that gets a copy)."""
        with self._lock:
            s = self._sched
            if s is None:
                return None
            return ("schedule_loaded", {
                "filename": s.filename, "sha256": s.sha256, "part": s.part, "made": s.made,
            })
