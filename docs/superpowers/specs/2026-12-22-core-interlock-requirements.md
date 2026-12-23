# Core interlock: what has to exist before the temperature loop may drive power

**Date:** 2026-12-22. **Status: requirements only. Nothing here is built, and the lock is untouched:**
`POST /api/thermal/start {"mode":"auto"}` and `POST /api/thermal/engage` still answer 409.

**Sources:** cockpit spec `2026-10-06-closed-loop-cockpit-design.md` (D3, D10, D12, D13 and the Engage
gates in section 4), and the lab's interlock design of 2026-09-25 (design only, kept with the experiment
records, not in this repo). Rule names R1 to R7 and checks V1 to V6 are from that design.

## What "core" means

The interlock protects the **transformer cores in the matching network**, not the inside of the part (D3).
The cause: on 2026-09-24 an in-run Load retune kept reflected power near zero while a transformer core ran
away. The reflected-power trip had been acting as an accidental thermal sensor, and retuning removed it.

**It does not make the inside of the part safe.** The camera sees only the part's top surface. In one
simulated 13.6 mm slab the inside reached 274 °C while the top read 221 °C. The part's hottest-pixel cutoff
(added with this document) is a third, separate thing, and it also sees only the surface.

## What it must do

Every trip turns **RF off** (not 0 W), latches, and refuses RF enable until the operator acknowledges.
A retune never clears a trip. The thresholds come from two recorded runs with one runaway between them, so
they are starting values, not validated limits.

| Rule | Requirement | In the code today | Missing |
|---|---|---|---|
| R1 Temperature | **Hottest pixel** of any core ROI: warn and block power increases at 85 °C, trip at 100 °C | `core_watch.py` shows the ROI **mean** and only warns | Per-ROI `max_c` in the roster (`latest_roi_temps()` drops it); the trip; the block on increases |
| R2 Heating rate | Trip at 0.3 °C/s or more over 10 s, only while that ROI is at 85 °C or above | A rate over a 60 s window, display only | 10 s window, the temperature gate, the trip |
| R3 Retune distance | With RF on, log every Tune/Load change. 5 points from the cold match: block increases until acknowledged. 10 points: trip | Tune/Load are recorded every sample | A stored cold-match reference; the acknowledgement; the trip |
| R4 Lost camera | Any guard ROI missing, invalid, frozen, or older than 1 s with RF on: trip | Stale and missing are detected for the **part** ROI; the core roster is kept after a failed poll | Age and frozen-frame check on every core ROI; the trip |
| R5 Reflected power | Keep the existing trip as an independent layer | Done in `safety.py` (default 25 W; the 09-25 design assumes 15 W) | Decide the value |
| R7 Cold check | Before RF, the cold match must be within 2 points of the stored reference, else RF enable is refused | Nothing | All of it |
| Power ceiling (R0) | A per-build ceiling on accepted power | `max_forward_w` clamps the setpoint | A number: a 2026-09-29 note says the first ceilings are contradicted by the run history |

R6 (a stopped cooling fan trips) and a hardware loop that works without the PC belong to the later full
version. Until then the interlock depends on the PC, the serial link and the FLIR tool all running.

## Where it has to live

1. In the protection layer (`control/safety.py` and `Controller._tick`), so it guards **every** RF run,
   manual ones included, and reuses the latched FAULT and the Clear-fault button. Not in the thermal loop,
   which can be stopped, and not in the cockpit observer, which is not allowed to command anything.
2. It must refuse RF enable when no core ROI is configured. "Nothing watched" is not healthy.
3. `thermal.engage.available` becomes true only when the interlock is armed and all core ROIs are live. The
   cockpit's other Engage gates stay: to-temperature mode, control ROI live, confidence 60 % or more on
   this run, at least one live watched core.

## Proof required before trusting it

| Check | Pass |
|---|---|
| V1 Replay, no RF | The recorded runaway trips by 435 s; the recorded normal run never trips; a frozen segment trips within 1 s |
| V2 Reading, RF off | Each core ROI hottest pixel within 5 °C of a contact thermometer at 5 points from 40 to 110 °C |
| V3 Speed, 10 to 20 W into a dummy load | Threshold crossing to forward below 1 W in 2 s or less, 20 of 20; RF enable refused until acknowledged, 20 of 20 |
| V4 Watchdogs, 10 W | Camera loss trips within 1 s plus one sample, 5 of 5. Killing the operator process drops RF within 2 s, 5 of 5. That 2 s generator lease is **unverified on this unit** |
| V5 Retune logging, RF off | Every software and front-panel move is logged; the 5 and 10 point actions fire |
| V6 First powered run | Holds to plateau at rising power with every rule live; sets the final R1 and R2 values |

After V1 to V6, D12 also asks that the shadow loop prove itself on a few real runs at power. Then Matt
unlocks it.

## Open questions for Matt

1. In the 09-24 run, was Load changed in the tool or with the front-panel knob, and does the readback show
   knob moves? R3 is blind to knob moves if it does not.
2. Is the 15 W reflected trip set in this tool, in the generator, or in both?
3. Can the camera see every core face and the part at the same time? R1 needs every core in view.
4. What is the interim power ceiling?
5. Who builds R1 to R4, and is a 50 ohm dummy load available for V3 and V4?
