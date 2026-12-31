"""Per-region camera vs simulation readings for a loaded schedule. Pure.

Every reading carries a status; anything but ``ok`` has no difference (unknown is never 0). A
region above the camera's range is ``over_range`` (shown as hot), never merely missing. The
difference is worded as a fact ("13 °C cooler"), never as advice.
"""

from __future__ import annotations

import math
from typing import Any

from tc_power_interface.control.heating_schedule import Schedule, expected_at

#: Older than this the camera picture is "old" (the control path uses the same 1 s).
MAX_AGE_MS = 1000.0
#: Our own last successful poll older than this = the poller is stuck (flir_roi_temps STALE_S).
MAX_POLL_AGE_S = 3.0
START_TOLERANCE_C = 3.0

_STAT_KEY = {"mean": "mean_c", "max": "max_c"}


def diff_words(camera_c: float, expected_c: float) -> str:
    d = round(camera_c - expected_c)
    if abs(camera_c - expected_c) < 1.0 or d == 0:
        return "matches"
    return f"{abs(d)} °C {'cooler' if d < 0 else 'hotter'}"


def feed_reason(feed: dict[str, Any] | None) -> str | None:
    """``no_camera`` / ``old_picture`` when the camera feed cannot be trusted, else None."""
    if not feed or not feed.get("live") or feed.get("poll_age_s") is None:
        return "no_camera"
    age = feed.get("age_ms")
    if feed.get("stale") or age is None or age > MAX_AGE_MS:
        return "old_picture"
    if feed["poll_age_s"] > MAX_POLL_AGE_S:
        return "old_picture"
    return None


def _finite(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def region_readings(
    schedule: Schedule,
    matches: dict[str, str | None],
    roster: list[dict[str, Any]],
    feed: dict[str, Any] | None,
    t_s: float | None,
) -> list[dict[str, Any]]:
    """One reading per file region, in file order. ``t_s`` None = no comparison yet."""
    by_name = {r.get("name"): r for r in roster if isinstance(r, dict)}
    reason = feed_reason(feed)
    out = []
    for region in schedule.regions:
        roi = matches.get(region.name)
        expected = None if t_s is None else expected_at(region, t_s)
        camera = None
        if roi is None:
            status = "not_matched"
        elif reason is not None:
            status = reason
        elif roi not in by_name or (feed is not None and roi not in feed.get("names", [roi])):
            status = "not_in_feed"  # absent from the LATEST poll, even if the kept roster has it
        elif by_name[roi].get("over_range"):
            status = "over_range"
        else:
            camera = _finite(by_name[roi].get(_STAT_KEY[region.statistic]))
            status = "ok" if by_name[roi].get("valid") and camera is not None else "invalid"
            if status != "ok":
                camera = None
        diff = diff_words(camera, expected) if camera is not None and expected is not None else None
        out.append({
            "region": region.name, "roi": roi, "statistic": region.statistic,
            "camera_c": camera, "expected_c": expected, "diff": diff, "status": status,
        })
    return out


def start_note(schedule: Schedule, readings: list[dict[str, Any]]) -> str | None:
    """Say so when the part starts more than 3 °C from the simulation's start temperature."""
    for r in readings:
        c = r.get("camera_c")
        if r.get("status") == "ok" and c is not None:
            if abs(c - schedule.ambient_c) > START_TOLERANCE_C:
                return (
                    f"The part started at {c:.0f} °C. The simulation starts at "
                    f"{schedule.ambient_c:.0f} °C (more than 3 °C apart)."
                )
    return None
