// Telemetry types (mirror of the backend snapshot JSON) + a small ring buffer for plots.

import type { ScheduleBlock } from "./cockpit/schedule.ts";
import type { RunClockBlock } from "./runClock.ts";
import type { RunModeName, Shadow } from "./cockpit/shadowText.ts";
import type { LinkBlock, RfClockBlock } from "./heartbeat.ts";
import type { ScopeStatus } from "./scope.ts";

export interface Telemetry {
  host_timestamp_ns: number;
  forward_w: number;
  reverse_w: number;
  load_w: number;
  reflected_fraction: number;
  rf_on: boolean;
  temperature_c: number;
  operation_mode: string;
  tuner: string;
  status: number;
  // Matching-network / generator readback (optional: older operators may omit these).
  manual_mode?: boolean;
  tune_cap_percent?: number;
  load_cap_percent?: number;
  dc_voltage?: number;
  preset_slot?: number;
}

export interface Limits {
  max_forward_w: number;
  max_reflected_w: number;
  temperature_c_trip: number;
  reflected_fraction_warn: number;
  forward_caution_w: number;
  forward_danger_w: number;
}

export interface SafetyLimitsForm {
  max_forward_w: number;
  max_reflected_w: number;
  temperature_c_trip: number;
  forward_caution_w: number;
  forward_danger_w: number;
}

export interface SafetyLimitsStatus extends SafetyLimitsForm {
  bounds: Record<string, [number, number]>;
}

export interface Snapshot {
  state: "disconnected" | "connected" | "fault" | "closed";
  armed: boolean;
  fault_reasons: string[];
  warnings: string[];
  telemetry: Telemetry | null;
  limits: Limits;
  /** The last setpoint WE wrote to the generator (backend controller.py snapshot). null = unknown. */
  commanded_setpoint_w?: number | null;
  /** Operator<->generator link heartbeat (absent on older backends). */
  link?: LinkBlock;
  /** Last setpoint the server applied (controller.py); null until one is sent. Absent on older operators. */
  last_setpoint_w?: number | null;
}

export interface DeviceInfo {
  id?: string;
  serial?: string;
  firmware?: { ui: string; rf: string };
  frequency_hz?: number;
  power_limit_w?: number;
}

/** Live state of the in-situ thermal closed loop (top-level `thermal` block of the snapshot). */
export interface ThermalStatus {
  running: boolean;
  phase: "ramp" | "approach" | "soak" | "cool" | "done";
  mode: string;
  armed: boolean;
  source: string;
  /** null = no trustworthy reading (see temp_status) — never 0. */
  control_temp_c: number | null;
  /** Why there is / isn't a control temperature: ok, no_roi_selected, roi_not_in_feed, not_live, no_feed, roi_invalid, simulated. */
  temp_status?: string;
  target_c: number;
  /** null = no confident heating estimate to recommend from. */
  recommended_w: number | null;
  applied_w: number | null;
  /** What the loop last did and why; `aborted` = the hottest-pixel cutoff is latched. Absent on
   *  older operators. */
  reason?: string;
  aborted?: boolean;
  /** The selected control ROI name, and the live FLIR roster to pick from (empty unless FLIR). */
  control_roi?: string | null;
  available_rois?: string[];
  /** The room reference ROI, read at RF on when the part was not seen at rest (v0.19+). */
  ambient_roi?: string | null;
  /** Hottest pixel of the control ROI (FLIR source only; null at saturation/sim). Absent on older operators. */
  control_max_c?: number | null;
  /** Compact per-ROI roster for the optional hero overlay. Absent on older operators. */
  roi_temps?: { name: string; mean_c: number | null; valid: boolean }[];
  /** Cockpit shadow estimate + suggestion (backend control/cockpit.py). Absent on older operators. */
  shadow?: Shadow;
  /** Core-watch ROIs (display/record only); shape from backend control/core_watch.py:62. */
  watch?: { name: string; temp_c: number | null; rate_c_per_min: number | null; status: string }[];
  /** The operator-chosen run mode (bookkeeping only; it never sets power). */
  run_mode?: RunMode;
  /** Whether the temperature loop may drive power. Always unavailable until the core interlock exists. */
  engage?: { available: boolean; reason: string };
}

/** `/api/run-mode` and `thermal.run_mode` (backend api/app.py run_mode_payload). */
export interface RunMode {
  mode: RunModeName;
  ladder_w: number[];
  fixed_w: number;
  fixed_min: number;
}

/** Editable thermal plan (bounds-clamped server-side). */
export interface ThermalPlanForm {
  target_c: number;
  soak_s: number;
  approach_band_c: number;
  loop_ceiling_w: number;
  max_step_w: number;
  done_below_c: number;
  /** Hottest-pixel cutoff. Absent on older operators and older saved plans (= keep the current). */
  abort_c?: number;
}

export interface ThermalPlanStatus extends ThermalPlanForm {
  bounds: Record<string, [number, number]>;
}

/** Live state of the software power ramp (init -> target at W/s). */
export interface RampStatus {
  running: boolean;
  done: boolean;
  output_w: number;
  init_w: number;
  target_w: number;
  rate_w_per_s: number;
}

export interface RampForm {
  init_w: number;
  target_w: number;
  rate_w_per_s: number;
}

export interface RampConfig extends RampForm {
  bounds: Record<string, [number, number]>;
}

/** Live state of the auto-shutoff timer (N minutes -> RF off). */
export interface TimerStatus {
  running: boolean;
  done: boolean;
  minutes: number;
  elapsed_s: number;
  remaining_s: number;
}

export interface TimerConfig {
  minutes: number;
  bounds: Record<string, [number, number]>;
}

/** One software tuner-cap preset slot. */
export interface PresetSlot {
  tune_cap_percent: number;
  load_cap_percent: number;
}

export interface PresetsStatus {
  slots: Record<string, PresetSlot | null>;
  num_slots: number;
}

/** Live state of the simulator-first PULSE (setpoint gated on/off). */
export interface PulseStatus {
  running: boolean;
  on_ms: number;
  off_ms: number;
  power_w: number;
  duty: number;
  output_on: boolean;
}

export interface PulseConfig {
  on_ms: number;
  off_ms: number;
  power_w: number;
  bounds: Record<string, [number, number]>;
}

/** One perturb-and-observe move the tuner made (or would make). */
export interface MatchTunerMove {
  axis: "tune" | "load";
  delta: number;
}

/** Live state of the software matching auto-tuner (top-level `match_tuner` block). */
export interface MatchTunerStatus {
  running: boolean;
  armed: boolean;
  phase: "idle" | "searching" | "holding";
  mode: string;
  reverse_fraction: number | null;
  best: number | null;
  last_move: MatchTunerMove | null;
  recommended: { tune: number; load: number } | null;
}

/** Editable match-tuner config (bounds-clamped server-side). */
export interface MatchTunerForm {
  mode: string;
  tune_step: number;
  load_step: number;
  guard: number;
}

export interface MatchTunerConfig extends MatchTunerForm {
  bounds: Record<string, [number, number]>;
}

export interface Status {
  device: DeviceInfo;
  controller: Snapshot;
  recording: { active: boolean; run: string | null; run_path?: string | null; experiments_root?: string };
  thermal: ThermalStatus;
  ramp: RampStatus;
  timer: TimerStatus;
  /** Read-only sense-loop scope (absent on older backends). */
  scope?: ScopeStatus;
  presets: PresetsStatus;
  pulse: PulseStatus;
  match_tuner: MatchTunerStatus;
  /** VNA pre-run auto-tune interlock: while `active`, RF-enable is refused (409). `stale` marks a
   * lost heartbeat (reported, but only an explicit End clears the session). */
  vna_session?: { active: boolean; stale: boolean; age_s: number | null };
  /** RF on-time clock: current burn, last burn, RF-on total in the run (absent on older backends). */
  rf_clock?: RfClockBlock;
  /** Per-run RF-on-time reminder (v0.20+). */
  run_clock?: RunClockBlock;
  /** Simulation heating schedule, display only (v0.22+; null = no file loaded). */
  schedule?: ScheduleBlock | null;
}

export interface Point {
  t: number;
  v: number;
}

/** Fixed-capacity ring buffer keeping the most recent N points in insertion order. */
export class TraceBuffer {
  private readonly capacity: number;
  private points: Point[] = [];

  constructor(capacity: number) {
    this.capacity = capacity;
  }

  push(t: number, v: number): void {
    this.points.push({ t, v });
    if (this.points.length > this.capacity) {
      this.points.shift();
    }
  }

  toArray(): Point[] {
    return [...this.points];
  }
}
