# Simulation vs camera: show the expected temperature beside the measured one (step 1)

Status: design approved by Matt 2026-12-30 ("Sounds good" to the design shown with the screen
mockup). Built on released 0.21.0 (6439b3d). Display and record only.

## Intent

The simulation predicts how a part heats at a given power. Matt wants to watch that prediction
beside the IR camera during a run, and to keep both side by side in the run record so the
simulation can be checked and improved. Later steps (not this design) let TC-POWER run the
simulated power program itself (part B, its own design and approval) and let the camera correct the
schedule.

The first planned use is a lab test on Jan 4 at the earliest. If this is not approved, tested and
installed by Sunday Jan 3 the test runs without it; nothing on the lab computer changes on the day.

## Goals

1. Load a schedule file made by the simulation (`heating-schedule/1`, JSON). Refuse any other format
   with a reason. Show part name, date made, simulation note, file name and SHA-256 (short).
2. Match each region in the file to a live camera region, by the operator. Never by name alone:
   camera regions are redrawn between prints.
3. For every region: camera value (the file's `statistic`: `mean` → `mean_c`, `max` → `max_c`),
   expected value, and the difference in words ("13 °C cooler" / "6 °C hotter").
4. On the run timeline: the expected curve of the selected region (or all), dashed; dotted above
   `model_trusted_below_c` ("not calibrated here"). The measured curve of the same region, solid.
5. Planned power now, time to the next step, schedule position (RF-on m:ss / total). A button sets the
   run clock to the step total (operator click, existing run-clock API).
6. Run record: file name and SHA-256, and per tick and region the expected and measured values.

## Non-goals

- Setting power, turning RF on or off, changing any limit, timer or the run clock by itself.
  Matt sets the power by hand. (Part B.)
- Showing `limits` other than as text. They change nothing in step 1.
- Extrapolating past the last simulated point; fitting or correcting the simulation.
- Picking up files from a print-job folder / RFAM Suite hand-off (part B, agreed with the slicer
  session).

## Anti-goals (would make it a failure even if it works)

- A missing reading shown as a difference of 0, or as healthy. Every non-reading says why.
- A region above the camera's range shown as merely "missing": it is shown as **hotter than the
  camera can read**, in the hot colour, never as cooler.
- Suggesting more power, or calling it a fault, when a part stops warming for a minute or more.
  That can be expected and the simulation may not show it. No wording here ever
  recommends a power change.
- Anything that moves the page while a run is live (HARD UI rule): the panel and its notice area
  have fixed reserved heights whether or not a file is loaded.
- Example files, unpublished results, ink recipes or method names in the public repository, its
  tests or screenshots. Tests use made-up numbers marked as such.

## Constraints

- Must not change the temperature-loop control code (`control/thermal_loop.py` and friends).
  The session that made 0.21.0 is no longer running; this design stays out of its files except an
  additive roster change (below).
- Nothing from one run may steer another: a loaded schedule is per run. Starting a new recording or
  pressing "Restart at 0:00" is needed for the next part.
- Display-only modules are pure and clock-injected (like `control/run_clock.py`), TDD'd.

## The file (`heating-schedule/1`)

Owned by the simulation session. Fields used:

| Field | Use |
|---|---|
| `format` | must equal `heating-schedule/1`, else refused with the reason |
| `part`, `made`, `simulation` | shown in the panel header |
| `ambient_c` | start-temperature check (> 3 °C apart → note) |
| `steps[]` `{power_w, minutes}` | planned power and next-step time; their sum is the run-clock total |
| `limits` `{surface_max_c, rf_on_minutes}` | shown only; `rf_on_minutes` is a ceiling, not the run length |
| `model_trusted_below_c` | above it the expected curve is dotted |
| `regions[]` `{name, where, statistic, rf_on_s[], expected_c[]}` | one row each; may be empty (camera optional) |

Validation (refuse with a reason, nothing partially loaded): wrong/missing `format`; no or empty
`steps`; a step with non-positive `minutes` or negative / non-finite `power_w`; a region whose
`statistic` is not `mean`/`max`; `rf_on_s` and `expected_c` of different lengths, fewer than 2
points, non-finite, or `rf_on_s` not strictly increasing; duplicate region names. File size cap
1 MB. The SHA-256 is of the exact bytes uploaded.

## Time base

Schedule time = **RF-on seconds since the first RF-on after the file was loaded** (or after
"Restart at 0:00"). It counts only while telemetry says RF is on, with the same stale-poll rule as
the run clock (`run_clock.py` STALE_S). It reuses the run clock's counting logic, not its state.

- RF already on when the file is loaded: state `already_warm`. The panel says "the part is already
  warm" and draws no difference until a restart with RF off.
- RF turns off after time zero and before the schedule's end: state `paused` from then on (sticky
  for the run). The note says "RF was off for m:ss at m:ss. The parts cooled, so camera and
  simulation no longer compare after that point." Expected and measured are still recorded;
  differences after the pause are greyed.
- Past the last step: state `done`; planned power shows "schedule finished".
- Link loss / no telemetry: the counter does not advance (as the run clock). RF reads as off, so a
  link loss after time zero makes the schedule `paused` (honest: the part cooled).
- **Recordings are independent of the schedule** (builder's call, settled 2026-12-30). Starting or
  stopping a recording, including the auto-log that starts one on the RF-on edge
  (`api/app.py` `_auto_log`) and the auto-stop on link loss, never resets, re-zeroes or clears the
  schedule. Only Load file, Restart at 0:00 and Clear do. A recording that starts while a schedule
  is loaded gets the file copy and the `schedule_loaded` event.
- **Restart at 0:00 clears the region matches** as well as the clock (builder's call): it means
  "next part", and camera regions are redrawn between prints, so a kept match could silently pair a
  reused name with a different place. Loading a file also starts with no matches.
- **0 W steps** mean RF stays on at 0 W (confirmed by the simulation session 2026-12-30: its files
  never contain planned RF-off time). Schedule time is RF-on time throughout; any RF-off before the
  last step ends is unplanned and is a pause.
- **After the last step** the schedule is `done`: no expected curve is drawn (cooling is not in the
  file), and RF turning off then is not a pause.

## Readings and their reasons

Per region, a status, one of:

| status | shown as |
|---|---|
| `ok` | camera °C, expected °C, difference |
| `not_matched` | "no reading: not matched to a camera region" |
| `not_in_feed` | "no reading: camera region <name> is not in the camera list" |
| `no_camera` / `old_picture` | "no reading: no camera" / "camera picture is old" (feed `live` false / `stale` / age) |
| `over_range` | "**hotter than the camera can read**" (hot colour; no difference number) |
| `invalid` | "no reading: camera value not usable" |
| `before_start` / `after_end` | expected blank: "before time zero" / "past the simulated time" |

Over range in the live feed: one saturated pixel makes the whole region invalid with
`over_range: true` and null temperatures (flir-research-interface `analysis/live_temps.py`). The
released temperature loop already treats that as a lost temperature and holds 0 W
(`integration/flir_roi_temps.py` `select_control_temp`), so the hottest-pixel cutoff is never
blind. This display adds nothing to that path.

Difference words: |d| < 1 °C → "matches"; otherwise "<|d|> °C cooler/hotter" (camera minus
expected, rounded to whole °C).

Start check: at time zero, for each `ok` region, if |camera − `ambient_c`| > 3 °C, note "The part
started at X °C. The simulation starts at Y °C (more than 3 °C apart)." Shown once per run.

## Approaches considered

1. **Backend owns the schedule, frontend draws** (chosen). The backend parses, validates, counts
   schedule time, evaluates expected values each poll, and records them. `/api/status` carries a
   `schedule` block; the cockpit history stores expected/measured per sample so the timeline draws
   them on its existing wall-time axis (an RF-off gap then shows naturally as a flat expected line).
   Needed because the run record must hold the expected values and the file hash.
2. Frontend-only (parse and draw in the browser). Rejected: nothing in the run record, and a page
   reload or second browser loses it.
3. Use the watched-ROI list for the regions. Rejected: limited to 4 and reserved for the transformer
   cores; a file with many regions would push the cores out.

## Backend

- New pure module `control/heating_schedule.py`:
  `parse_schedule(raw: bytes, name: str) -> Schedule` (raises `ScheduleError` with the reason),
  `expected_at(region, t_s) -> float | None` (linear, None outside the simulated range),
  `planned_power(schedule, t_s)` → (power_w, s_to_next, next_w) or done,
  `ScheduleClock` (time zero, RF-on counting, already_warm / paused / done flags; clock-injected),
  `region_readings(schedule, matches, roster, feed_state, t_s)` → per-region status/values.
- Camera roster: `FlirPollingSource` roster gains `max_c` and `over_range` per ROI, and the source
  gains a read-only feed-health snapshot (`live`, `stale`, `age_ms`, time of the last successful
  poll), all additive in `integration/flir_roi_temps.py` with no change to the control selection
  (builder's call). Needed because the existing `status` describes only the control ROI (it reads
  `no_roi_selected` with no control ROI) and the roster is kept from the last non-empty poll, so old
  values outlive a dead camera. A region reading is `ok` only when the feed snapshot is live, not
  stale, younger than 1 s, and its last poll younger than `STALE_S`; otherwise `no_camera` /
  `old_picture`. No second poller of the camera.
- API (`api/app.py`): `POST /api/schedule` (raw file body + `X-Filename`; 400 with the reason),
  `GET /api/schedule`, `DELETE /api/schedule`, `POST /api/schedule/match` `{region, roi | null}`,
  `POST /api/schedule/restart`. Status gains `schedule` (file meta, state, clock, plan, per-region
  readings, notes). A controller listener advances the clock each poll, before the recorder.
- Recording: CSV columns appended: `sched_file`, `sched_sha256`, `sched_on_s`, `sched_state`,
  `sched_plan_w`. A long-format sidecar `schedule.csv` (`host_timestamp_ns, region, roi, statistic,
  measured_c, expected_c, status`), like `roi_temps.csv`. Events: `schedule_loaded` (name, sha256,
  part, made), `schedule_matched`, `schedule_restarted`, `schedule_paused`, `schedule_cleared`. When a
  recording starts with a schedule loaded (or one is loaded during a recording), a copy of the file
  is written into the run folder as `schedule.json`.
- Matches and the loaded schedule live in memory only; a restart of the operator clears them
  (nothing from one run steers another).

## Frontend (Closed-loop page, live view)

Mockup: shown to Matt 2026-12-30 (not committed; made-up numbers).

- New full-width panel **Simulation vs camera** between the run timeline and the three columns,
  always present with a fixed height ("No schedule loaded · Load file…" when empty).
- Header: file name, part, made, short SHA-256; buttons Load file…, Restart at 0:00, Clear.
- Left: planned now, you are at (forward W), next step and time to it, schedule RF-on position /
  total, file limits (text), button "Set run clock to m:ss" (calls the existing run-clock set).
  Caption: "You set the power. This panel never changes it."
- Right: table, one row per file region: name, camera region picker (from the live roster),
  statistic, camera, expected, difference. Reserved notice area (2 lines) for already-warm / paused /
  start-temperature notes.
- Timeline: a "Draw region" selector (one region, default the first, or all). Expected dashed in the
  simulation colour, dotted above `model_trusted_below_c` with a faint line at that temperature;
  measured solid. Planned power drawn dashed in the power lane. Legend entries are reserved so they
  do not move the layout.
- Replay (Runs view) is out of scope for this step.

## Testing

- Unit (pytest): parser refusals (each reason), interpolation and range ends, planned power and
  next-step times, clock (time zero, already warm, pause, done, stale poll), region readings for
  every status including over range, difference words, start check, record fields, sidecar rows.
  Made-up numbers, marked as such.
- API tests: load/refuse/match/restart/clear, status block, no-actuation spy (no controller command
  is ever sent by any schedule endpoint or listener).
- Frontend (vitest): pure view helpers (difference text, curve segments split at the trusted
  temperature, panel view model).
- Before the lab, outside the repo: load the real example schedule and replay the real example
  camera trace through a simulated camera feed (fraction above range > 0 → over_range). The curves
  must separate clearly; check wrong format, no camera, old picture, RF paused. Browser check of the
  panel at 375–1600 px with no layout shift when data arrives.

## Delivery

The build ends in a PR with the version bumped to 0.22.0 (MINOR, a feature) and CHANGELOG updated.
Merging, the release, and the install on the lab computer (RFAM Suite → Check for updates) each
need Matt's own yes. Target: all three by Sunday Jan 3; otherwise the test runs without it.

## Left to the builder

Exact component split, colours within the existing palette, how the simulated camera replay is
scripted, and file-picker details.
