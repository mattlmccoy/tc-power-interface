// Simulation-vs-camera view helpers. All numbers are MADE UP.
import assert from "node:assert/strict";
import { test } from "node:test";

import { planText, statusText, trustSegments, type ReadingRow } from "./schedule.ts";

const row = (o: Partial<ReadingRow>): ReadingRow => ({
  region: "region 1", roi: "cam1", statistic: "mean", camera_c: 60, expected_c: 72,
  diff: "12 °C cooler", status: "ok", ...o,
});

test("every status reads as words, over range as hot", () => {
  assert.equal(statusText(row({})), "12 °C cooler");
  const noExp = row({ status: "ok", expected_c: null, diff: null });
  assert.equal(statusText(noExp, "waiting"), "waiting for RF on");
  assert.equal(statusText(noExp, "already_warm"), "part already warm: no comparison");
  assert.equal(statusText(noExp, "running"), "past the simulated time");
  assert.equal(statusText(noExp, "done"), "past the simulated time");
  assert.equal(statusText(row({ status: "over_range" })), "hotter than the camera can read");
  assert.equal(statusText(row({ status: "not_matched", roi: null })), "no reading: not matched to a camera region");
  assert.equal(statusText(row({ status: "not_in_feed", roi: "bar9" })), "no reading: camera region bar9 is not in the camera list");
  assert.equal(statusText(row({ status: "no_camera" })), "no reading: no camera");
  assert.equal(statusText(row({ status: "old_picture" })), "no reading: camera picture is old");
  assert.equal(statusText(row({ status: "invalid" })), "no reading: camera value not usable");
});

test("trustSegments splits at the trusted temperature and meets at the crossing", () => {
  const segs = trustSegments([{ t: 0, c: 20 }, { t: 10, c: 60 }, { t: 20, c: 100 }], 80);
  assert.equal(segs.length, 2);
  assert.deepEqual(segs[0], [
    { t: 0, c: 20, trusted: true }, { t: 10, c: 60, trusted: true }, { t: 15, c: 80, trusted: true },
  ]);
  assert.deepEqual(segs[1], [{ t: 15, c: 80, trusted: false }, { t: 20, c: 100, trusted: false }]);
});

test("trustSegments: no threshold is all trusted; unknowns break the line", () => {
  assert.deepEqual(trustSegments([{ t: 0, c: 20 }, { t: 1, c: 30 }], null), [
    [{ t: 0, c: 20, trusted: true }, { t: 1, c: 30, trusted: true }],
  ]);
  const segs = trustSegments([{ t: 0, c: 20 }, { t: 1, c: null }, { t: 2, c: 30 }], null);
  assert.equal(segs.length, 2);
});

test("planText", () => {
  const clock = { state: "running", on_s: 332 };
  assert.deepEqual(
    planText({ power_w: 250, next_w: 0, s_to_next: 148, step_index: 0, done: false }, clock, 600),
    { now: "250 W", next: "0 W in 2:28", position: "5:32 / 10:00" },
  );
  assert.deepEqual(
    planText({ power_w: 250, next_w: null, s_to_next: 10, step_index: 1, done: false }, clock, 600).next,
    "last step, 0:10 left",
  );
  assert.deepEqual(
    planText({ power_w: null, next_w: null, s_to_next: null, step_index: null, done: true }, { state: "done", on_s: 600 }, 600),
    { now: "—", next: "schedule finished", position: "10:00 / 10:00" },
  );
});
