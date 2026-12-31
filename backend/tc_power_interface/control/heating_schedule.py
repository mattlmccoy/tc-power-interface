"""Simulation heating schedules (``heating-schedule/1``): parse, validate and evaluate.

A schedule is made by the simulation: power steps over RF-on time and, per part region, the
expected temperature curve. This module only reads it: nothing here commands the generator.
Pure, no I/O. Any malformed file is refused whole with an operator-facing reason.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

FORMAT = "heating-schedule/1"
MAX_BYTES = 1_000_000
STATISTICS = ("mean", "max")
MAX_NOTE = 300


class ScheduleError(ValueError):
    """A schedule file was refused; the message is the reason shown to the operator."""


@dataclass(frozen=True)
class Step:
    power_w: float
    seconds: float


@dataclass(frozen=True)
class Region:
    name: str
    where: str
    statistic: str
    rf_on_s: tuple[float, ...]
    expected_c: tuple[float, ...]


@dataclass(frozen=True)
class Schedule:
    filename: str
    sha256: str
    part: str
    made: str
    simulation: str
    ambient_c: float
    steps: tuple[Step, ...]
    surface_max_c: float | None
    rf_on_minutes: float | None
    trusted_below_c: float | None
    regions: tuple[Region, ...]
    raw: bytes
    #: Optional words from the simulation, shown beside the expected curve (e.g. what the model
    #: cannot show). Kept in the file so no result is written into this public code.
    note: str = ""

    @property
    def total_s(self) -> float:
        return sum(s.seconds for s in self.steps)


def _num(value: Any, what: str) -> float:
    """A finite number (bools are not numbers here), else ScheduleError naming ``what``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScheduleError(f"{what} must be a number")
    f = float(value)
    if not math.isfinite(f):
        raise ScheduleError(f"{what} must be a finite number")
    return f


def _opt_num(value: Any, what: str) -> float | None:
    return None if value is None else _num(value, what)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _parse_steps(doc: dict[str, Any]) -> tuple[Step, ...]:
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ScheduleError("the file has no steps")
    out = []
    for i, s in enumerate(steps, 1):
        if not isinstance(s, dict):
            raise ScheduleError(f"step {i} is not an object")
        power = _num(s.get("power_w"), f"step {i} power_w")
        if power < 0:
            raise ScheduleError(f"step {i} power_w must not be negative")
        minutes = _num(s.get("minutes"), f"step {i} minutes")
        if minutes <= 0:
            raise ScheduleError(f"step {i} minutes must be more than 0")
        out.append(Step(power_w=power, seconds=minutes * 60.0))
    return tuple(out)


def _parse_region(r: Any, i: int) -> Region:
    if not isinstance(r, dict):
        raise ScheduleError(f"region {i} is not an object")
    name = r.get("name")
    if not isinstance(name, str) or not name:
        raise ScheduleError(f"region {i} has no name")
    stat = r.get("statistic")
    if stat not in STATISTICS:
        raise ScheduleError(f"region {name!r}: statistic must be 'mean' or 'max'")
    ts, cs = r.get("rf_on_s"), r.get("expected_c")
    if not isinstance(ts, list) or not isinstance(cs, list):
        raise ScheduleError(f"region {name!r}: rf_on_s and expected_c must be lists")
    if len(ts) != len(cs):
        raise ScheduleError(f"region {name!r}: rf_on_s and expected_c must be the same length")
    if len(ts) < 2:
        raise ScheduleError(f"region {name!r}: needs at least 2 points")
    t = tuple(_num(v, f"region {name!r} rf_on_s") for v in ts)
    c = tuple(_num(v, f"region {name!r} expected_c") for v in cs)
    if any(b <= a for a, b in zip(t, t[1:], strict=False)):
        raise ScheduleError(f"region {name!r}: rf_on_s must be strictly increasing")
    return Region(
        name=name, where=_text(r.get("where")), statistic=stat, rf_on_s=t, expected_c=c
    )


def parse_schedule(raw: bytes, filename: str) -> Schedule:
    """Parse and validate a schedule file; raises :class:`ScheduleError` with the reason."""
    if len(raw) > MAX_BYTES:
        raise ScheduleError("the file is too large (over 1 MB)")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ScheduleError(f"the file is not valid JSON ({exc})") from exc
    if not isinstance(doc, dict):
        raise ScheduleError("the file is not a JSON object")
    if doc.get("format") != FORMAT:
        raise ScheduleError(f"format must be {FORMAT!r}, got {doc.get('format')!r}")
    steps = _parse_steps(doc)
    regions_in = doc.get("regions", [])
    if not isinstance(regions_in, list):
        raise ScheduleError("regions must be a list")
    regions = tuple(_parse_region(r, i) for i, r in enumerate(regions_in, 1))
    names = [r.name for r in regions]
    if len(set(names)) != len(names):
        raise ScheduleError("duplicate region names")
    note = doc.get("note", "")
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        raise ScheduleError(f"note must be text of at most {MAX_NOTE} characters")
    raw_limits = doc.get("limits")
    limits = raw_limits if isinstance(raw_limits, dict) else {}
    return Schedule(
        filename=filename,
        sha256=hashlib.sha256(raw).hexdigest(),
        part=_text(doc.get("part")),
        made=_text(doc.get("made")),
        simulation=_text(doc.get("simulation")),
        ambient_c=_num(doc.get("ambient_c"), "ambient_c"),
        steps=steps,
        surface_max_c=_opt_num(limits.get("surface_max_c"), "limits.surface_max_c"),
        rf_on_minutes=_opt_num(limits.get("rf_on_minutes"), "limits.rf_on_minutes"),
        trusted_below_c=_opt_num(doc.get("model_trusted_below_c"), "model_trusted_below_c"),
        regions=regions,
        raw=raw,
        note=note,
    )


def expected_at(region: Region, t_s: float) -> float | None:
    """Expected temperature at ``t_s`` RF-on seconds, linear between points; None outside."""
    ts = region.rf_on_s
    if not math.isfinite(t_s) or t_s < ts[0] or t_s > ts[-1]:
        return None
    i = bisect.bisect_right(ts, t_s)
    if i >= len(ts):
        return region.expected_c[-1]
    t0, t1 = ts[i - 1], ts[i]
    c0, c1 = region.expected_c[i - 1], region.expected_c[i]
    return c0 + (c1 - c0) * (t_s - t0) / (t1 - t0)


def planned_power(schedule: Schedule, t_s: float) -> dict[str, Any]:
    """The step running at ``t_s`` RF-on seconds, the next step's power and time to it."""
    end = 0.0
    for i, step in enumerate(schedule.steps):
        end += step.seconds
        if t_s < end:
            nxt = schedule.steps[i + 1].power_w if i + 1 < len(schedule.steps) else None
            return {
                "power_w": step.power_w, "next_w": nxt, "s_to_next": end - t_s,
                "step_index": i, "done": False,
            }
    return {"power_w": None, "next_w": None, "s_to_next": None, "step_index": None, "done": True}
