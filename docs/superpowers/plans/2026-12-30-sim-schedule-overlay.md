# Simulation vs Camera Overlay (step 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Load a simulation heating schedule, match its regions to camera ROIs, and show + record expected vs measured temperature and the planned power, without ever commanding the generator.

**Architecture:** Pure, clock-injected backend modules (parse, clock, readings) under `control/`, held by a `ScheduleHub` that the API ticks once per controller poll (before the recorder) and exposes in `/api/status`. The recorder appends schedule columns plus a long-format `schedule.csv`. The frontend adds a fixed-height panel and draws expected/measured/planned lines on the existing timeline from per-sample history.

**Tech Stack:** Python 3 / FastAPI / pytest (`uv run python -m pytest`), React 18 + TypeScript, Node built-in test runner (`npm test`).

**Spec:** `docs/superpowers/specs/2026-12-30-sim-schedule-overlay-design.md`

## Global Constraints

- Nothing in this feature calls any controller method that changes power, RF, caps, limits, the off-timer or the run clock. The only run-clock call is the operator's button through the existing `api.runClockSet`.
- Do not modify `control/thermal_loop.py`, `control/thermal*.py` or `select_control_temp` / `control_status` behaviour. `integration/flir_roi_temps.py` changes are additive only.
- Format string exactly `heating-schedule/1`. Statistic values exactly `mean` | `max` (→ ROI `mean_c` | `max_c`). Start-temperature tolerance 3 °C. File size cap 1 MB (1_000_000 bytes of UTF-8).
- Time base: RF-on seconds since the first RF-on after Load / Restart; stale-poll rule `STALE_S = 3.0` (same value as `control/run_clock.py`).
- Difference words: camera − expected rounded to whole °C; |d| < 1 → `matches`; else `N °C cooler` / `N °C hotter`. Never any wording that recommends a power change.
- Unknown is null, never 0. Over range is shown as hot, never as missing or cooler.
- HARD UI rule: the panel, its notice area and the timeline legend have fixed heights; nothing moves when data or notes appear.
- Public repo: tests and fixtures use made-up numbers with a `# made-up numbers` comment; never commit the example files, real curves, ink or method names.
- Backend tests: `cd backend && uv run python -m pytest -q`; frontend: `cd frontend && npm test` and `npm run build`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A file loaded while RF is already on → `already_warm`, no differences, until Restart with RF off.
2. Camera dies mid-run while the roster still holds old values → rows must switch to `no_camera` / `old_picture`, not keep showing the last temperature.
3. A matched camera ROI disappears from the feed (redrawn) → `not_in_feed`, not `ok` with a stale number.
4. RF off after the last step → `done`, not `paused`; RF off before it → `paused` sticky, the note gives when and for how long.
5. Malformed file (non-finite numbers, unsorted times, mismatched lengths, JSON that is not an object) → 400 with a reason and the previously loaded schedule untouched.

---

### Task 1: Schedule file parsing and evaluation

**Files:**
- Create: `backend/tc_power_interface/control/heating_schedule.py`
- Test: `backend/tests/test_heating_schedule.py`

**Interfaces:**
- Produces:
  - `class ScheduleError(ValueError)` (message is the operator-facing reason).
  - `@dataclass(frozen=True) Step(power_w: float, seconds: float)`
  - `@dataclass(frozen=True) Region(name: str, where: str, statistic: str, rf_on_s: tuple[float, ...], expected_c: tuple[float, ...])`
  - `@dataclass(frozen=True) Schedule(filename: str, sha256: str, part: str, made: str, simulation: str, ambient_c: float, steps: tuple[Step, ...], surface_max_c: float | None, rf_on_minutes: float | None, trusted_below_c: float | None, regions: tuple[Region, ...], raw: bytes)` with property `total_s` (sum of step seconds).
  - `parse_schedule(raw: bytes, filename: str) -> Schedule`
  - `expected_at(region: Region, t_s: float) -> float | None` — linear interpolation; None if `t_s < rf_on_s[0]` or `> rf_on_s[-1]`.
  - `planned_power(schedule: Schedule, t_s: float) -> dict` with keys `power_w` (float | None, None once `t_s >= total_s`), `next_w` (float | None), `s_to_next` (float | None), `step_index` (int | None), `done` (bool).

- [ ] **Step 1: Write failing tests** (made-up numbers): a valid file round-trips (`total_s == 600.0` for steps 250 W × 6 min + 0 W × 4 min, sha256 equals `hashlib.sha256(raw).hexdigest()`); `regions: []` is accepted; each refusal raises `ScheduleError` whose message contains: `"format"` (missing / `heating-schedule/2`), `"steps"` (missing/empty), `"minutes"` (≤ 0), `"power_w"` (negative, NaN, `true`), `"statistic"` (`"median"`), `"same length"`, `"at least 2"`, `"increasing"`, `"duplicate"`, `"not a JSON object"` (`[]`), `"JSON"` (invalid bytes), `"too large"` (1_000_001 bytes); `expected_at` at a knot, between knots (exact linear value), before start → None, after end → None; `planned_power` at 0 s → `{power_w: 250, next_w: 0, s_to_next: 360, step_index: 0, done: False}`, at 599 s last step with `next_w None`, at 600 s → `done True, power_w None`.
- [ ] **Step 2: Run** `cd backend && uv run python -m pytest tests/test_heating_schedule.py -q` — expect ImportError/FAIL.
- [ ] **Step 3: Implement** with `json.loads`, `math.isfinite`, reject bools as numbers; `limits` and `model_trusted_below_c` optional (None if absent). Pure, no I/O.
- [ ] **Step 4: Run tests** — PASS.
- [ ] **Step 5: Commit** `feat(schedule): parse and evaluate heating-schedule/1 files`

### Task 2: Schedule clock

**Files:**
- Create: `backend/tc_power_interface/control/schedule_clock.py`
- Test: `backend/tests/test_schedule_clock.py`

**Interfaces:**
- Produces: `class ScheduleClock(total_s: float)` with
  - `update(now_s: float, rf_on: bool | None) -> list[tuple[str, dict]]` — events: `("schedule_started", {})` at time zero, `("schedule_paused", {"at_s": float})` when RF goes off before `total_s`, `("schedule_done", {})` when `on_s` reaches `total_s`.
  - `restart() -> None`, `reset_link() -> None` (forget prev poll, like `RunClock.reset_link`).
  - `snapshot(now_s: float) -> dict` keys: `state` (`waiting` | `already_warm` | `running` | `paused` | `done`), `on_s` (float), `started` (bool), `pause_at_s` (float | None), `pause_s` (float, RF-off wall seconds accumulated after the first pause), `already_warm` (bool).
- State rules (spec "Time base"): the first `update` with `rf_on is True` and no prior `False`/`None`-free observation of RF off since construction/restart → `already_warm` (sticky until `restart()`; never starts). A `False` then `True` edge → time zero. Counting copies `RunClock.update`'s interval rule (prev RF True, gap `0 ≤ dt ≤ STALE_S`). RF False (or None after started) before `total_s` → `paused` (sticky). `on_s ≥ total_s` → `done`; RF off after done is not a pause.

- [ ] **Step 1: Write failing tests**: waiting until RF on; off→on edge starts and counts 10 s of 0.5 s polls to `on_s == 10.0`; load-while-on → `already_warm`, `on_s` stays 0 even after off→on (until `restart()`), and after `restart()` with RF off then on it starts; pause before end → `paused`, `pause_at_s` equals `on_s` at the off edge, `pause_s` grows with RF-off time, counting continues when RF returns but state stays `paused`; reaching total → `done` + one `schedule_done` event, then RF off gives no `schedule_paused`; a poll gap > 3 s adds nothing; `rf_on None` after start → paused.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement** (thread-safe with a `threading.Lock`, like `RunClock`).
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(schedule): RF-on schedule clock with already-warm, pause and done`

### Task 3: Region readings, difference words, start check

**Files:**
- Create: `backend/tc_power_interface/control/schedule_readings.py`
- Test: `backend/tests/test_schedule_readings.py`

**Interfaces:**
- Consumes: `Schedule`, `Region`, `expected_at` (Task 1).
- Produces:
  - `diff_words(camera_c: float, expected_c: float) -> str` (Global Constraints wording).
  - `feed_reason(feed: dict | None) -> str | None` — `feed` is Task 4's `feed_health()`; returns `"no_camera"` (None, not live, no successful poll), `"old_picture"` (stale, `age_ms > 1000`, or `poll_age_s > 3.0`), else None.
  - `region_readings(schedule: Schedule, matches: dict[str, str | None], roster: list[dict], feed: dict | None, t_s: float | None) -> list[dict]` — one dict per file region, in file order: `region, roi, statistic, camera_c, expected_c, diff, status`. Status precedence: `not_matched` → feed reason → `not_in_feed` → `over_range` (roster `over_range` true) → `invalid` (not valid / stat null / non-finite) → `ok`. `expected_c` is `expected_at(region, t_s)` when `t_s` is not None else None; `diff` only when status `ok` and expected not None, else None. `t_s` None means no comparison (waiting / already_warm).
  - `start_note(schedule: Schedule, readings: list[dict]) -> str | None` — first `ok` reading with |camera − ambient_c| > 3 → `"The part started at {c:.0f} °C. The simulation starts at {a:.0f} °C (more than 3 °C apart)."`
- [ ] **Step 1: Write failing tests**: `diff_words(118.4, 131.0) == "13 °C cooler"`, `(137, 131) == "6 °C hotter"`, `(130.6, 131) == "matches"`; every status reachable from a made-up roster (`{"name","mean_c","max_c","over_range","valid"}`); `statistic "max"` reads `max_c`; over range with a stale feed reports the feed reason (feed precedes); `t_s=None` → `expected_c None`, `diff None`; start note at 31 vs 22 and none at 24 vs 22.
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(schedule): per-region readings with honest reasons`

### Task 4: Camera roster and feed health (additive)

**Files:**
- Modify: `backend/tc_power_interface/integration/flir_roi_temps.py` (`poll_once` roster dict ~line 154; new method)
- Test: `backend/tests/test_flir_roi_temps.py`

**Interfaces:**
- Produces: roster entries additionally carry `max_c` and `over_range` (bool); `FlirPollingSource.feed_health() -> dict` keys `live` (bool), `stale` (bool), `age_ms` (float | None), `poll_age_s` (float | None: monotonic seconds since the last poll that returned a payload; None before any).
- [ ] **Step 1: Write failing tests** using the file's existing captured payloads and injected `_get`/`_clock`: roster has `max_c`/`over_range`; `feed_health()` reflects `live/stale/age_ms` of the last successful payload; a raising `_get` leaves `poll_age_s` growing (clock advanced) and does not reset it; existing control-selection tests unchanged and passing.
- [ ] **Step 2: Run** `uv run python -m pytest tests/test_flir_roi_temps.py -q` — new tests FAIL.
- [ ] **Step 3: Implement** — store payload `live`, `stale`, `age_ms` and `self._clock()` under the lock on a successful fetch only.
- [ ] **Step 4: Run the whole backend suite** — PASS.
- [ ] **Step 5: Commit** `feat(flir): roster carries max/over_range; feed health for display`

### Task 5: ScheduleHub (state holder)

**Files:**
- Create: `backend/tc_power_interface/control/schedule_hub.py`
- Test: `backend/tests/test_schedule_hub.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces: `class ScheduleHub` (no controller reference; numbers in, numbers out) with
  - `load(raw: bytes, filename: str) -> list[Event]` (raises `ScheduleError`; on error the previous state is kept) → event `("schedule_loaded", {filename, sha256, part, made})`; clears matches; new clock.
  - `match(region: str, roi: str | None) -> list[Event]` (KeyError for an unknown region) → `("schedule_matched", {region, roi})`.
  - `restart() -> list[Event]` → clears matches and restarts the clock, `("schedule_restarted", {})`.
  - `clear() -> list[Event]` → `("schedule_cleared", {})`.
  - `reset_link() -> None`.
  - `tick(now_s: float, rf_on: bool | None, roster: list[dict], feed: dict | None) -> list[Event]` — advances the clock, computes and caches readings (`t_s` = clock `on_s` when state is `running`, `paused` or `done`, else None), records the start note once at time zero; passes clock events through.
  - `snapshot() -> dict | None` (None when nothing loaded): `{file: {filename, sha256, part, made, simulation, ambient_c, limits: {surface_max_c, rf_on_minutes}, trusted_below_c, total_s, steps: [{power_w, seconds}]}, clock: <ScheduleClock.snapshot>, plan: <planned_power at on_s>, regions: <readings>, notes: [str]}`. Notes (in order, at most 2 kept, fixed strings from the spec): already warm → `"The part was already warm when the file was loaded (RF on). Restart at 0:00 with RF off to compare."`; paused → `"RF was off for {m:ss} at {m:ss}. The parts cooled, so camera and simulation no longer compare after that point."`; the start note.
  - `record_fields() -> dict` keys `sched_file, sched_sha256, sched_on_s, sched_state, sched_plan_w` (all None when nothing loaded).
  - `sidecar_rows(ts_ns: int) -> list[dict]` keys `host_timestamp_ns, region, roi, statistic, measured_c, expected_c, status`.
  - `raw() -> tuple[str, bytes] | None` (filename, bytes) for the run-folder copy.
- [ ] **Step 1: Write failing tests** (made-up file): load→snapshot fields; bad load keeps the old schedule; match unknown region → KeyError; restart clears matches; tick sequence off→on produces running readings with expected at `on_s`; paused note text with formatted times; record_fields/sidecar_rows shapes; snapshot None after clear; a structural check that `schedule_hub.py` never imports the controller (`"controller" not in` module source).
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement** (lock around state). **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(schedule): hub holding the loaded schedule, matches and clock`

### Task 6: Recording

**Files:**
- Modify: `backend/tc_power_interface/recording/recorder.py` (`_COCKPIT_FIELDS` append, sidecar like `roi_temps.csv`, `start()` / new `attach_file`)
- Test: `backend/tests/test_recording.py`

**Interfaces:**
- Consumes: snapshot keys `cockpit` (now also carries `sched_*`), `schedule_rows` (list of dicts from `sidecar_rows`).
- Produces: `_COCKPIT_FIELDS` gains, appended last, `"sched_file", "sched_sha256", "sched_on_s", "sched_state", "sched_plan_w"`; `schedule.csv` with header `host_timestamp_ns,region,roi,statistic,measured_c,expected_c,status` created at run start and written only when `schedule_rows` is non-empty; `Recorder.save_attachment(name: str, data: bytes) -> bool` writes into the current run folder (False when not recording; never overwrites an existing file — append `-2`, `-3`).
- [ ] **Step 1: Update/extend tests**: header tests include the five new columns at the end (intended contract change); `schedule.csv` rows written and non-finite cells blank; `save_attachment` writes `schedule.json` and the second call writes `schedule-2.json`.
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement** (writer thread only, like `_write_roi_rows`). **Step 4: Run backend suite** — PASS.
- [ ] **Step 5: Commit** `feat(recording): schedule columns, schedule.csv and the file copy`

### Task 7: API wiring

**Files:**
- Modify: `backend/tc_power_interface/api/app.py` (listener near the run-clock listener ~line 541; recorder listener ~558; `reset_link` calls ~734/872/891; `_status_payload` ~831; endpoints near the run-clock routes ~1167)
- Create: `backend/tests/test_api_schedule.py`

**Interfaces:**
- Consumes: `ScheduleHub`, `FlirPollingSource.feed_health` via `getattr(source, "feed_health", None)` (None on the simulated source → `no_camera`).
- Produces endpoints: `GET /api/schedule` → hub snapshot or `{"loaded": false}`; `POST /api/schedule` body `{"filename": str, "content": str}` (content UTF-8 encoded for parsing and sha256) → 200 snapshot / 400 `{"detail": reason}`; `POST /api/schedule/match` `{"region": str, "roi": str | null}` → 404 unknown region / 409 nothing loaded; `POST /api/schedule/restart`, `DELETE /api/schedule`. Status key `"schedule"` (hub snapshot or None). Every event goes through `_record_event`. Listener order: schedule tick after `_run_clock_tick`, before the recorder; it uses `tick_cache["roi_temps"]` and must be wrapped like `_cockpit_fields` (a failure is logged rate-limited and never costs the telemetry row). On load during a recording, and on each new recording start while loaded, `recorder.save_attachment("schedule.json", raw)` and a `schedule_loaded` event are written.
- [ ] **Step 1: Write failing tests** (pattern of `test_api_run_clock.py`, simulated backend): load/refuse(400 with reason)/match/restart/clear; `status["schedule"]` present after load; with RF enabled on the simulated generator the clock reaches `running` and the run folder contains `schedule.json` and a `schedule.csv` header; no-actuation spy: wrap the controller's `set_setpoint`, `enable_rf`, `disable_rf` (and any cap setters used in `test_api_run_clock.py`'s spy) and assert none is called by any schedule endpoint or by ticking.
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4: Run full backend suite + `uv run ruff check .`** — PASS.
- [ ] **Step 5: Commit** `feat(api): heating schedule endpoints, status block and recording`

### Task 8: Frontend data layer and pure helpers

**Files:**
- Modify: `frontend/src/lib/telemetry.ts` (`ScheduleBlock` types; `Status.schedule?: ScheduleBlock | null`), `frontend/src/lib/api.ts` (`scheduleLoad(filename, content)`, `scheduleMatch(region, roi)`, `scheduleRestart()`, `scheduleClear()`), `frontend/src/lib/cockpit/history.ts` (`CockpitSample.sched: Record<string, {exp: number | null; meas: number | null; status: string}>`, `plan: number | null`)
- Create: `frontend/src/lib/cockpit/schedule.ts`, `frontend/src/lib/cockpit/schedule.test.ts`; extend `history.test.ts`

**Interfaces:**
- Produces:
  - `statusText(r: ReadingRow): string` — `ok` → diff words from the backend; `over_range` → `"hotter than the camera can read"`; `not_matched` → `"no reading: not matched to a camera region"`; `not_in_feed` → `"no reading: camera region {roi} is not in the camera list"`; `no_camera` → `"no reading: no camera"`; `old_picture` → `"no reading: camera picture is old"`; `invalid` → `"no reading: camera value not usable"`.
  - `trustSegments(points: {t: number; c: number | null}[], trustedBelowC: number | null): {t: number; c: number | null; trusted: boolean}[][]` — splits a series into runs of equal `trusted`, inserting the crossing point at the threshold so the dashed and dotted parts meet.
  - `planText(plan, clock): {now: string; next: string; position: string}` e.g. `"250 W"`, `"0 W in 2:28"` / `"schedule finished"`, `"5:32 / 10:00"`.
- [ ] **Step 1: Write failing tests** for the three helpers and `sampleFromStatus` carrying `sched`/`plan` (null-safe for an older operator without `schedule`).
- [ ] **Step 2: Run** `cd frontend && npm test` — FAIL. **Step 3: Implement.** **Step 4: Run** `npm test && npm run build` — PASS.
- [ ] **Step 5: Commit** `feat(ui): schedule types, api calls and pure view helpers`

### Task 9: Panel and timeline (UI)

**Files:**
- Create: `frontend/src/components/cockpit/SchedulePanel.tsx`
- Modify: `frontend/src/pages/CockpitPage.tsx` (panel between `CockpitTimeline` and `.ck-cols3`; pass the selected region to the timeline), `frontend/src/components/cockpit/CockpitTimeline.tsx` + `drawTimeline.ts` (`TimelineInput.sched?: {regions: string[]; trustedBelowC: number | null}` → expected dashed in `var(--ck-shadow)`, dotted above trust with a faint horizontal line at it; measured solid `var(--accent)`; planned W dashed in the power lane; region selector `<select>` with each region and `all`), `frontend/src/cockpit.css`
- Not unit-testable (canvas/DOM): verification gate is the browser check below.

- [ ] **Step 1: Build the panel** per the spec "Frontend" section and the mockup: header (filename, part, made, sha256 first 6 chars), Load file… (hidden `<input type=file accept=".json,application/json">` → `file.text()` → `api.scheduleLoad`; show the 400 reason via `op.flash`), Restart at 0:00, Clear; left plan block with "Set run clock to m:ss" (`api.runClockSet(total_s)`), caption `You set the power. This panel never changes it.`; right table with a camera-ROI `<select>` per region from `op.thermal.available_rois` plus `— pick —`; a 2-line reserved notes area. Fixed height whether loaded or empty.
- [ ] **Step 2: Timeline lines and legend** (legend slots reserved even with no schedule).
- [ ] **Step 3: Verify** `npm test && npm run build` pass; run the simulated operator from the worktree on a spare port with the dev frontend (temporary `.claude/launch.json` entry, removed afterwards), load a made-up schedule, enable RF on the simulated generator, and check in the browser pane: rows, notes, run-clock button, lines; widths 375 / 768 / 1280 / 1600 px with no horizontal overflow; measure that the panel's and the timeline's bounding boxes do not move when a schedule is loaded, when notes appear, and when RF toggles. Mute audio (`AudioNode.prototype.connect` patched) and close the test tab afterwards.
- [ ] **Step 4: Commit** `feat(ui): simulation vs camera panel and timeline overlay`

### Task 10: Real-data replay check, version, changelog

**Files:**
- Modify: `frontend/package.json` (`"version": "0.22.0"`), `CHANGELOG.md` (0.22.0 entry, no unpublished details)
- Scratch only (never committed): a replay script in the session scratchpad.

- [ ] **Step 1: Real-data run (outside the repo):** start the simulated operator from the worktree with a fake FLIR endpoint (a tiny local HTTP server in the session scratchpad) serving `/api/live/roi-temps` frames built from the simulation session's example camera file (kept outside the repo; a region partly above range → `valid false, over_range true`, null temps), advancing by RF-on time. Load its example schedule, match the region, enable RF on the simulated generator, and read `status.schedule` at a few points: the curves separate clearly, over-range rows say `hotter than the camera can read`, the end is `done`. Then check: wrong format → 400 reason; fake FLIR stopped → `no_camera`; `stale: true` frames → `old_picture`; RF off mid-run → `paused` note. Nothing from these files is copied into the repo.
- [ ] **Step 2:** check the branch diff and commit messages for any unpublished detail (material names, real temperatures or curves, file paths of the example data); there must be none.
- [ ] **Step 3: Version + changelog**, `npm run build`, full backend + frontend suites green.
- [ ] **Step 4: Commit** `chore(release): 0.22.0 simulation vs camera overlay` Push the branch and open the PR only after Matt says so; merge, release and lab install each wait for their own yes.
