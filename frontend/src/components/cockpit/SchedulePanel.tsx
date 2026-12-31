// Simulation vs camera (spec 2026-12-30): load a heating-schedule file, match each of its regions
// to a camera region, and show camera vs expected per region plus the planned power. DISPLAY ONLY:
// nothing here sets power or touches RF. The one action besides the file is "Set run clock",
// the operator's click on the existing run-clock reminder. Fixed height loaded or empty (D9).

import { useRef } from "react";

import type { Operator } from "../../hooks/useOperator.ts";
import { api, detail } from "../../lib/api.ts";
import { f1, mmss } from "../../lib/cockpit/format.ts";
import { planText, statusText, type ReadingRow } from "../../lib/cockpit/schedule.ts";

async function call(op: Operator, what: string, p: Promise<Response>) {
  try {
    const res = await p;
    if (!res.ok) op.flash(`${what}: ${await detail(res)}`);
    return res.ok;
  } catch {
    op.flash(`${what}: could not reach the operator`);
    return false;
  }
}

const cls = (r: ReadingRow) =>
  r.status === "over_range" ? "hot" : r.status !== "ok" ? "none" : r.diff?.endsWith("hotter") ? "hot" : r.diff?.endsWith("cooler") ? "cool" : "";

const temp = (c: number | null) => (c == null ? "—" : `${Math.round(c)} °C`);

export function SchedulePanel({ op }: { op: Operator }) {
  const sc = op.status?.schedule ?? null;
  const file = useRef<HTMLInputElement>(null);
  const rois = op.thermal?.available_rois ?? [];

  async function onFile(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    e.target.value = ""; // the same file can be chosen again
    if (!f) return;
    if (await call(op, "schedule", api.scheduleLoad(f.name, await f.text()))) op.flash(`schedule loaded: ${f.name}`, "ok");
  }

  const head = (
    <h2>
      <span className="ck-sched-title">
        Simulation vs camera
        {sc && (
          <span className="ck-sub" title={`${sc.file.simulation}\nsha256 ${sc.file.sha256}`}>
            {" · "}<span className="mono">{sc.file.filename}</span> · {sc.file.part || "no part name"} · made {sc.file.made || "?"} · sha256{" "}
            <span className="mono">{sc.file.sha256.slice(0, 6)}…</span>
          </span>
        )}
      </span>
      <span className="ck-sched-btns">
        <input ref={file} type="file" accept=".json,application/json" hidden onChange={(e) => void onFile(e)} />
        <button className="btn" onClick={() => file.current?.click()}>Load file…</button>
        <button className="btn" disabled={!sc} onClick={() => void call(op, "restart", api.scheduleRestart())}
          title="Next part: time back to 0:00 and camera regions picked again">Restart at 0:00</button>
        <button className="btn" disabled={!sc} onClick={() => void call(op, "clear", api.scheduleClear())}>Clear</button>
      </span>
    </h2>
  );

  if (!sc) {
    return (
      <section className="panel ck-sched" aria-label="Simulation vs camera">
        {head}
        <div className="ck-sched-empty ck-sub">
          No schedule loaded. Load a simulation file (heating-schedule/1) to see the expected temperature beside the camera
          and the planned power. It never sets power or touches RF.
        </div>
      </section>
    );
  }

  const pt = planText(sc.plan, sc.clock, sc.file.total_s);
  const lim = sc.file.limits;
  const fwd = op.t?.forward_w;
  const paused = sc.clock.state === "paused";
  return (
    <section className="panel ck-sched" aria-label="Simulation vs camera">
      {head}
      <div className="ck-sched-grid">
        <div>
          <dl className="ck-kv">
            <dt>Planned now</dt><dd>{pt.now}</dd>
            <dt>You are at</dt><dd>{fwd != null && Number.isFinite(fwd) ? `${f1(fwd)} W` : "—"}</dd>
            <dt>Next step</dt><dd>{pt.next}</dd>
            <dt>Schedule (RF-on)</dt><dd>{pt.position} · {sc.clock.state.replace("_", " ")}</dd>
            <dt>File limits</dt>
            <dd className="ck-clamp1" title="Shown only: these change nothing">
              {lim.surface_max_c != null ? `≤ ${lim.surface_max_c} °C` : "no surface limit"} ·{" "}
              {lim.rf_on_minutes != null ? `≤ ${lim.rf_on_minutes} min RF` : "no RF-time limit"}
            </dd>
          </dl>
          <div className="ck-inline">
            <button className="btn" onClick={() => void call(op, "run clock", api.runClockSet(Math.round(sc.file.total_s)))}>
              Set run clock to {mmss(sc.file.total_s)}
            </button>
          </div>
          <div className="ck-sub">You set the power. This panel never changes it.</div>
        </div>
        <div className="ck-sched-right">
          <div className="ck-sched-tablebox">
            <table className="ck-sched-table">
              <thead>
                <tr><th>Region in file</th><th>Camera region</th><th>Stat</th><th className="num">Camera</th><th className="num">Expected</th><th>Difference now</th></tr>
              </thead>
              <tbody>
                {sc.regions.length === 0 && (
                  <tr><td colSpan={6} className="none">This file has no regions (no camera comparison).</td></tr>
                )}
                {sc.regions.map((r) => (
                  <tr key={r.region}>
                    <td>{r.region}</td>
                    <td>
                      <select
                        aria-label={`Camera region for ${r.region}`}
                        value={r.roi ?? ""}
                        onChange={(e) => void call(op, "match", api.scheduleMatch(r.region, e.target.value || null))}
                      >
                        <option value="">— pick —</option>
                        {r.roi && !rois.includes(r.roi) && <option value={r.roi}>{r.roi} (not in camera list)</option>}
                        {rois.map((n) => <option key={n} value={n}>{n}</option>)}
                      </select>
                    </td>
                    <td>{r.statistic}</td>
                    <td className="num mono">{r.status === "ok" ? temp(r.camera_c) : ""}</td>
                    <td className="num mono">{temp(r.expected_c)}</td>
                    <td className={`${cls(r)}${paused && r.status === "ok" ? " after-pause" : ""}`}
                      title={paused && r.status === "ok" ? "After the RF pause: no longer comparable" : undefined}>
                      {statusText(r, sc.clock.state)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="ck-sched-notes" aria-live="polite">
            {sc.notes.map((n) => <div key={n} className="ck-sched-note-line" title={n}>{n}</div>)}
          </div>
        </div>
      </div>
    </section>
  );
}
