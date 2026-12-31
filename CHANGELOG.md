# Changelog

TC Power Interface (RF generator, matching network and closed-loop control). Newest first.
Versions before 0.13.0 predate this repository's history (imported 2026-09-30).

## 0.22.0 (unreleased)

Simulation vs camera, display only. Nothing here sets power or turns RF on or off.

### Added
- **Simulation vs camera** panel on the Closed-loop page. Load a simulation heating schedule (`heating-schedule/1`, JSON); TC-POWER shows its file name, date and SHA-256, the planned power, the time to the next step and the schedule position in RF-on time.
- Each region in the file is matched by hand to a camera region. Per region: camera temperature, expected temperature and the difference ("13 °C cooler"), or why there is no reading (not matched, no camera, old picture, hotter than the camera can read).
- The run timeline draws the expected curve (dotted above the temperature the model is calibrated for) beside the measured one, and the planned power in the power lane. An optional `note` from the file is shown with the curve.
- Notes for a part that was already warm when the file was loaded, an RF pause (the curves no longer compare after it) and a start temperature more than 3 °C from the simulation's.
- **Set run clock** from the file's total step time (the existing reminder; it never turns RF off).
- Run records keep the file (`schedule.json`), its SHA-256 and schedule state in `telemetry.csv`, and expected vs measured per region in `schedule.csv`.

### Changed
- The camera roster also carries each region's hottest pixel and over-range flag, plus the feed's health, for display. The temperature loop's inputs are unchanged.

## 0.21.0 (2026-12-23)

Temperature loop made fail safe. Auto mode stays locked, and none of this has been tested on hardware yet.

### Added
- Hard over-temperature cutoff on the hottest pixel of the control region, separate from the control temperature.
- Staged test sheet for the first supervised runs, and the written requirements for the core interlock.

### Changed
- Loop gains come from the measured heating response and freeze when the loop is armed, replacing the fixed gains.

### Fixed
- A lost or stale camera temperature now commands 0 W with RF still on, instead of holding the last power.
- **Stop** and **Disarm** command 0 W when the loop was driving.
- The reason shown on screen matches what was actually done.

## 0.20.3 (2026-12-15)

### Fixed
- Under RFAM Suite, T&C starts linked to FLIR (`--flir-url http://127.0.0.1:8000`), so the RF on/off trigger and the FLIR temperature feed work again. The suite had started it without the link.

## 0.20.2 (2026-11-18)

### Fixed
- Run-clock bells are much gentler; **Dismiss** silences them at once; a stale page goes quiet.

## 0.20.1 (2026-11-18)

### Fixed
- The run clock has its own soft sounds and never plays the warning chime.

## 0.20.0 (2026-11-18)

### Added
- **Run clock**: counts RF-on time against a per-run target. Top-bar chip, set / +1 min / cancel pop-up, time's-up pop-up and chimes. Logged in the run record (events and CSV columns).

### Fixed
- The run-clock chip shrinks with the top bar and never widens the page.

## 0.19.3 (2026-10-26)

### Fixed
- Watched ROIs that are no longer in the FLIR feed can be removed.

## 0.19.2 (2026-10-15)

### Fixed
- The operator's Python environment lives outside the Dropbox checkout (Dropbox no longer syncs or locks it).

## 0.19.1 (2026-09-30, merged 2026-10-10)

### Fixed
- Manual capacitor +/- no longer freezes; the UI always resyncs to the live readback.

## 0.19.0 (2026-10-08)

### Added
- Room temperature in the shadow card, with a room-reference ROI picker.

### Fixed
- Room temperature is judged from the part's rest state at RF on; the shadow pauses when it is unknown and replay reuses the decision.

## 0.18.5 (2026-10-07)

### Fixed
- Dashboard sense-loop history survives switching between the Dashboard and Closed-loop tabs.
- Honest shadow estimate: says when it is drifting or ceiling-limited, with confidence, needed power and ceiling.

## 0.18.4 (2026-10-07)

### Fixed
- Calm GEN heartbeat: no ticking age while the link is healthy.

## 0.18.3 (2026-10-07)

### Fixed
- The connection popover stays on screen at phone width.
- One **Requested** value (commanded setpoint) shared by the Dashboard and the cockpit.

## 0.18.2 (2026-10-07)

### Fixed
- Connection popover text wraps again.
- A stale link drop no longer kills a re-attached generator link.

## 0.18.1 (2026-10-07)

### Fixed
- Dashboard **Requested** shows the setpoint last written to the generator.

## 0.18.0 (2026-10-07)

### Added
- **Closed-loop cockpit**: dials, setpoint, Tune/Load, timeline, shadow estimate, watched cores and run modes (advisory; the temperature loop stays locked without the core interlock).
- **Runs view**: replay a run with ROI choice, re-run the shadow, compare runs, events on the time axis.

### Fixed
- The idle observer reads temperatures with the advisory loop running; idle power is unknown, not 0 W.
- FLIR temperatures and watched cores are observed with no generator attached.
- Replay keeps unlogged RF-off edges; malformed events never hang a run.
- Per-thread poll stop events, so a re-attach cannot revive a stalled poller; a poll tick whose link changed is discarded.

## 0.17.7 / 0.17.6 (2026-10-07)

### Fixed
- The connection popover footer shows the real release versions; `health.app_version` is re-read per request.

## 0.17.5 (2026-10-07)

### Fixed
- The top bar stays within the viewport at narrow widths.

## 0.17.4 (2026-10-07)

### Added
- Key live numbers on collapsed dashboard panels, readable at a glance.

## 0.17.3 (2026-10-07)

### Added
- **RF on-time clock** (burn, last burn, run total) and GEN/APP heartbeat LEDs in the top bar.
- Core warn thresholds for the cockpit (provisional defaults).

## 0.17.2 (2026-10-07)

### Added
- Rearrangeable dashboard panels: drag by grip, collapse to one line, reset layout; the collapsed Generator panel keeps the internal temperature visible.

## 0.17.0 (2026-10-07)

### Added
- **Sense loop** (Siglent SDS1202X-E scope, read-only VISA link): live Vrms, B and f0, per-power-level table, seating and detune flags, session mT/sqrt(W) fit. `scope_*` columns in telemetry.csv; scope.csv download.
- Run files list and download, run paths in status, reveal in the file browser.

### Fixed
- Invalid generator status words still enforce reflected-power and temperature limits; RF on is judged by forward power.
- A garbled status word on connect is retried instead of forcing manual (keeps hand-tuned caps).
- Scope settings changed mid-connection apply fully or not at all; a stale reading is never shown as live.

## 0.16.2 (2026-10-07)

### Fixed
- A status word with undefined bits is an invalid read, not real alarms (a false FAULT on 0xFFFF).

## 0.16.1 (2026-10-06)

### Fixed
- Readable possible-match display, 1 % Tune steps in Quick mode, rough-map warning.
- The FLIR part temperature reaches the loop and recordings; unknown is null, never 0 °C.

## 0.15.0 (2026-10-05)

### Added
- Fast match-map capture: 2 sweeps per point (a 3rd only on disagreement), 0.8 s settle, Quick 5x5 mode.

## 0.14.0 (2026-10-05)

### Added
- **Anchor map here** in the VNA view: re-anchor a saved map from one VNA reading; the Match aid shows the anchor and shift.

## 0.13.0 (2026-10-02)

### Added
- **Match map aid**: capture a cold match map Z(Tune, Load) in the VNA view (least-squares fit with held-out check, model chosen by held-out error), and an in-run Match aid panel that locates the drifted match from live readings.
- Drift and travel tracker in the Match aid panel; wide default capture grid.

### Fixed
- Stale-read guard: a repeated NanoVNA sweep is never shown, tuned on or mapped.
- Fault and warning alerts are fixed pop-ups instead of strips that shift the page.
- Nothing from one run steers another (per-run drift, symmetric grid).
