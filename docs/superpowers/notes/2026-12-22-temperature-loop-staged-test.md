# First supervised test of the temperature loop (one page)

**Only Stage 1 can run today.** Stages 2 and 3 are blocked until the core interlock is built, passes its
checks (`../specs/2026-12-22-core-interlock-requirements.md`), and Matt unlocks auto mode.

**What the camera cannot see.** It reads the part's **top surface** only. One simulated 13.6 mm slab reached
274 °C inside while its top read 221 °C, and a 250 °C surface cutoff would not have tripped. So these tests use
a low target, a cutoff set well below 250 °C, a thin part, and a cut-open check afterwards.

**Before every stage**
- The operator sits at the E-STOP, with nothing else to do. The loop never turns RF on; the operator does.
- Generator on before the matching network. Tuner in manual. Match checked. Scope and core ROIs live.
- Control ROI picked, drawn on the part, and holding still in the FLIR view. In past runs a tracking ROI was
  often invalid for tens of seconds: use a fixed ROI.
- FLIR camera range tops out above the cutoff. Out of range counts as a lost temperature.
- One flat part, the same material throughout. One loop cannot hold regions that heat at different rates.
- Ramp and pulse off (the loop refuses to arm while either runs).
- **Stop and Disarm on the loop command 0 W while it drives, with RF left on.** In advisory they change
  nothing. In an emergency use E-STOP.
- Part at room temperature with RF off for at least 1 minute, so the room temperature is known.
- Settings: set target, power ceiling and hottest-pixel cutoff. Read them back. Start a recording.

**Stage 1. Advisory only, short RF run (about 10 min, 150 W or less).** The loop commands nothing.
1. Choose To temperature, target 80 °C, cutoff 120 °C. Start the loop in advisory mode (there is no button):
   `curl -X POST localhost:8010/api/thermal/start -H 'Content-Type: application/json' -d '{"mode":"advisory"}'`
2. The operator sets power by hand: 5 min at one power, then a step of about 20 %, then hold.
3. With the part warm, cover the lens for 1 s, then for 10 s.

Pass: confidence reaches 60 % or more; the suggestion moves by no more than 10 W per 5 s; the reason says
"not driving" while covered; forward power never changes unless the operator changes it; the recording holds
the hottest pixel. Write down **hottest pixel minus ROI mean**: it sets the next cutoff.

**Stage 2. Bounded auto, 150 W or less (blocked).** Target 80 °C, ceiling 150 W, cutoff = target + the
Stage 1 difference + 15 °C, and never above 130 °C.
1. At low power, before relying on it: cover the lens for 1 s (0 W, RF stays on, then resumes), then for 10 s
   (0 W, then disarmed, no restart by itself). Drop the cutoff below the present reading (0 W, latched).
   Turn RF off while armed (0 W set, disarmed), so RF back on starts from 0 W. Arm again, then Disarm:
   forward power goes to 0 W and RF stays on. Repeat with Stop.
2. Heat by hand until confidence is 60 % or more, then arm. Hold 10 min. Do not retune while the loop drives.

Pass: overshoot 5 °C or less, power settled (swing 20 W or less over the last 5 min), every lost reading gives
0 W within one second or two, cores below 85 °C. Cut the part open and look for overheating inside.

**Stage 3. Normal power (blocked).** Only after two clean Stage 2 runs. Raise **one** thing per run: ceiling
150, 200, 250 W, then target in 20 °C steps. Same pass limits. Cut open each part before raising the target.

**Stop at once (E-STOP) if:** forward power rises with no temperature reading; hottest pixel passes the cutoff
and power is not 0; any core reaches 85 °C and is still rising; reflected power climbs; smoke, arcing or smell;
or the screen stops updating. After any stop, find the cause in the recording before the next run.
