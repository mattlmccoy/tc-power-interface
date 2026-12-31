// Simulation vs camera (heating-schedule/1): the status block's types and pure view helpers.
// Display only: nothing here can set power or touch RF. Unknown stays null, never 0; a region
// above the camera's range reads as hot, never as missing.

import { mmss } from "./format.ts";

export type ReadingStatus =
  | "ok" | "not_matched" | "not_in_feed" | "no_camera" | "old_picture" | "over_range" | "invalid";

export interface ReadingRow {
  region: string;
  roi: string | null;
  statistic: "mean" | "max";
  camera_c: number | null;
  expected_c: number | null;
  diff: string | null;
  status: ReadingStatus;
}

export interface SchedulePlan {
  power_w: number | null;
  next_w: number | null;
  s_to_next: number | null;
  step_index: number | null;
  done: boolean;
}

export interface ScheduleClockSnap {
  state: "waiting" | "already_warm" | "running" | "paused" | "done" | string;
  on_s: number;
  started?: boolean;
  pause_at_s?: number | null;
  pause_s?: number;
  already_warm?: boolean;
}

export interface ScheduleFile {
  filename: string;
  sha256: string;
  part: string;
  made: string;
  simulation: string;
  ambient_c: number;
  note: string;
  limits: { surface_max_c: number | null; rf_on_minutes: number | null };
  trusted_below_c: number | null;
  total_s: number;
  steps: { power_w: number; seconds: number }[];
}

/** `status.schedule` (null when no file is loaded; absent on an older operator). */
export interface ScheduleBlock {
  file: ScheduleFile;
  clock: ScheduleClockSnap;
  plan: SchedulePlan;
  regions: ReadingRow[];
  notes: string[];
}

const REASON: Record<Exclude<ReadingStatus, "ok" | "not_in_feed">, string> = {
  over_range: "hotter than the camera can read",
  not_matched: "no reading: not matched to a camera region",
  no_camera: "no reading: no camera",
  old_picture: "no reading: camera picture is old",
  invalid: "no reading: camera value not usable",
};

/** The difference column: the backend's words, or why there is none. Never advice. */
export function statusText(r: ReadingRow, clockState?: ScheduleClockSnap["state"]): string {
  if (r.status === "ok" && r.diff == null) {
    if (clockState === "waiting") return "waiting for RF on";
    if (clockState === "already_warm") return "part already warm: no comparison";
    return "past the simulated time";
  }
  if (r.status === "ok") return r.diff as string;
  if (r.status === "not_in_feed") return `no reading: camera region ${r.roi ?? "?"} is not in the camera list`;
  return REASON[r.status] ?? "no reading";
}

export interface CurvePoint {
  t: number;
  c: number | null;
}

/**
 * Split a curve into runs drawn trusted (dashed) or not (dotted, above `trustedBelowC`). A run
 * crossing the threshold gets the crossing point in both runs so the lines meet. Unknown values
 * (null) break the line. No threshold: all trusted.
 */
export function trustSegments(
  points: CurvePoint[], trustedBelowC: number | null,
): { t: number; c: number | null; trusted: boolean }[][] {
  const out: { t: number; c: number; trusted: boolean }[][] = [];
  let cur: { t: number; c: number; trusted: boolean }[] = [];
  const isT = (c: number) => trustedBelowC == null || c <= trustedBelowC;
  for (const p of points) {
    if (p.c == null || !Number.isFinite(p.c)) {
      if (cur.length) out.push(cur);
      cur = [];
      continue;
    }
    const trusted = isT(p.c);
    const prev = cur[cur.length - 1];
    if (prev && prev.trusted !== trusted && trustedBelowC != null) {
      const f = (trustedBelowC - prev.c) / (p.c - prev.c);
      const t = prev.t + f * (p.t - prev.t);
      cur.push({ t, c: trustedBelowC, trusted: prev.trusted });
      out.push(cur);
      cur = [{ t, c: trustedBelowC, trusted }];
    }
    cur.push({ t: p.t, c: p.c, trusted });
  }
  if (cur.length) out.push(cur);
  return out;
}

/** The plan block's three lines. */
export function planText(
  plan: SchedulePlan, clock: Pick<ScheduleClockSnap, "state" | "on_s">, totalS: number,
): { now: string; next: string; position: string } {
  const position = `${mmss(Math.min(clock.on_s, totalS))} / ${mmss(totalS)}`;
  if (plan.done || plan.power_w == null) return { now: "—", next: "schedule finished", position };
  const left = mmss(plan.s_to_next ?? Number.NaN);
  const next = plan.next_w == null ? `last step, ${left} left` : `${plan.next_w} W in ${left}`;
  return { now: `${plan.power_w} W`, next, position };
}
