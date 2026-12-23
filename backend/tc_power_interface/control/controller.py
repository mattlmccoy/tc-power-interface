"""Supervisory controller: telemetry polling, control-lease keepalive, and protection.

Responsibilities (protection dominant):
- Poll telemetry on a background thread faster than the 2 s control lease; polling both feeds
  consumers and refreshes the lease.
- Apply the pure :func:`~tc_power_interface.control.safety.evaluate` verdict every sample and
  command RF **off** (latched FAULT) on any trip or telemetry read error.
- Gate the RF-enable path: RF can only be enabled while CONNECTED (never while FAULT).

This is the base for later match-tracking and thermal loops; those are intentionally NOT here.
The controller never enables RF on its own — only an explicit :meth:`enable_rf` call does.
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from tc_power_interface.control.safety import SafetyDecision, SafetyLimits, evaluate
from tc_power_interface.device.base import Telemetry
from tc_power_interface.protocol.codec import InvalidStatusWord

logger = logging.getLogger(__name__)


class ControllerState(enum.Enum):
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    FAULT = "fault"
    CLOSED = "closed"


class Controller:
    """Own the control lease, stream telemetry, and enforce protection."""

    #: Invalid status words tolerated in a sliding window of recent reads: the LIMIT-th invalid
    #: word within the last WINDOW reads is a read failure even if the glitches are not consecutive.
    INVALID_STATUS_WINDOW_READS = 20
    INVALID_STATUS_WINDOW_LIMIT = 3

    def __init__(
        self,
        device: Any,
        limits: SafetyLimits | None = None,
        poll_interval_s: float = 0.5,
        clock: Callable[[], float] = time.monotonic,
        link_loss_reads: int = 3,
        stale_trip_reads: int = 2,
    ) -> None:
        self.device = device
        self.limits = limits or SafetyLimits()
        self.poll_interval_s = poll_interval_s
        self._clock = clock
        #: Consecutive failed telemetry reads that mean "the link is gone" (generator off / cable
        #: pulled) while IDLE — debounces a single flaky USB read before tearing the link down. The
        #: RF-ON case never waits for this: it faults on the first failure (protection).
        self.link_loss_reads = link_loss_reads
        self._read_failures = 0
        #: Consecutive reads whose status word had undefined bits (codec.InvalidStatusWord, e.g.
        #: the real 0xFFFF of 2026-10-07). The FIRST in a row is a glitch and is discarded; a SECOND
        #: is a persisting garbled link and goes through _on_read_failure (fail safe). Only a good
        #: read resets it (and a detach / link drop, so a new link starts clean).
        self._invalid_status_reads = 0
        #: Sliding window of recent read outcomes (True = invalid status word) and its count, which
        #: the poll thread maintains and snapshot() reports as invalid_status_reads_recent.
        self._status_window: deque[bool] = deque(maxlen=self.INVALID_STATUS_WINDOW_READS)
        self._invalid_recent = 0
        #: Consecutive LATE-but-successful reads (idle gap > telemetry_timeout_s) needed before the
        #: staleness watchdog faults. Debounces a single stalled poll cycle (e.g. a disk/flush
        #: hiccup) so it never faults a healthy run; 1 restores the original trip-on-first behavior.
        self.stale_trip_reads = stale_trip_reads
        self._stale_ticks = 0
        #: Optional hook the app wires to halt its drivers (ramp/timer/thermal/tuner) when the
        #: controller auto-drops a lost link — the driver objects live in the API layer, so the
        #: controller cannot reach them directly. Mirrors what POST /api/disconnect does manually.
        self.on_link_dropped: Callable[[], None] | None = None
        #: Optional hook fired after every SUCCESSFUL tune/load cap command, with {axis, source,
        #: requested, readback_before, rf_on, forward_w, reverse_w}. The app records it as a run
        #: event so in-run cap moves can be reconstructed (the settled "after" is in the CSV).
        self.on_cap_command: Callable[[dict[str, Any]], None] | None = None
        #: Backend name ("simulated"/"serial"), set by the app; the thermal loop's arming gate
        #: allows auto-drive freely in sim but requires an explicit arm on real hardware.
        self.backend = "simulated"
        #: Global control ARM gate. A runtime-connected device (attach_device) starts DISARMED —
        #: read-only telemetry, all control commands refused — until arm() is called (the UI's ARM
        #: button; replaces the read-only CLI probe). The boot/start() path stays armed so existing
        #: flows and tests are unchanged. disarm() drops RF and re-locks control.
        self.armed = True

        #: VNA pre-run auto-tune interlock. While a VNA session is active the matching network is
        #: being tuned against a NanoVNA with RF OFF, so enable_rf() must be REFUSED (fail safe).
        #: Only end_vna_session() clears it; a stale heartbeat is reported but never clears it, and
        #: disable_rf()/estop()/disarm() are never gated by it (RF-off / E-STOP always allowed).
        self._vna_session_active = False
        self._vna_hb_ns: int | None = None
        self._vna_stale_s = 10.0

        self.state = ControllerState.DISCONNECTED
        self.latest_telemetry: Telemetry | None = None
        self.latest_decision: SafetyDecision | None = None
        self.fault_reasons: tuple[str, ...] = ()

        self._last_sample_monotonic: float | None = None
        #: Count of SUCCESSFUL telemetry reads (display-only: the UI's GEN heartbeat blinks when it
        #: changes). Written only by the poll thread; never read by protection.
        self._poll_seq = 0
        self._lock = threading.Lock()  # guards published state
        self._io_lock = threading.Lock()  # serializes all transport access
        # Last setpoint TC-POWER commanded (no device readback; front-panel changes are not seen);
        # None = unknown, not 0. Guarded by _lock; never taken while holding _io_lock. Published in
        # the snapshot as BOTH `last_setpoint_w` (scope level tracker, dashboard summaries) and
        # `commanded_setpoint_w` (recorder setpoint_w column, cockpit power dial): one value.
        self._last_setpoint_w: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: Link generation, bumped (under _lock) whenever the link changes: attach, detach (at its
        #: START, before it waits on _io_lock) and _drop_link. Each poll loop is started with the
        #: generation of its link; its _tick DISCARDS a result if it changed meanwhile, and its
        #: _drop_link is a no-op on a changed generation, so a tick still in flight on a hung read
        #: can never publish, fault, or drop-link onto a detached or re-attached link.
        self._link_gen = 0
        self._listeners: list[Callable[[dict[str, Any]], None]] = []

    def add_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Register a callback invoked with the snapshot dict after each poll cycle."""
        self._listeners.append(callback)

    def _notify(self) -> None:
        snap = self.snapshot()
        for cb in self._listeners:
            try:
                cb(snap)
            except Exception:  # noqa: BLE001 - a listener must never break the control loop ...
                # ... but it must not fail SILENTLY either: a broken recorder/notifier has to be
                # visible in the operator log, not swallowed forever.
                logger.exception("controller listener %r failed", getattr(cb, "__qualname__", cb))

    # --- lifecycle -------------------------------------------------------------------------
    def connect(self) -> None:
        """Acquire the control lease and ensure MANUAL tuning (never the forbidden auto-tuner) —
        WITHOUT
        disturbing the cap positions. Sending the manual-mode command resets the AG 0613's cap DACs,
        which would wipe a hand-tuned AIT match, so only force it when the generator is NOT already
        in
        manual mode. If it already is, it is safe and we leave the caps exactly where they are. If
        the
        mode cannot be read, force it (never risk a live ATUNE)."""
        with self._io_lock:
            granted = self.device.request_control()
        if not granted:
            raise RuntimeError("generator denied control request")
        # SAFETY: the built-in auto-tuner must never run. Forcing manual mode guarantees that, but
        # it
        # also zeroes the caps — so only do it if we can't confirm the generator is already manual.
        # Mode comes from the GT/match block ONLY (the same field read_telemetry reports), so a
        # garbled GS status word can never be mistaken for "mode unreadable" and reset the caps.
        already_manual = False
        with self._io_lock:
            try:
                already_manual = bool(self.device.read_match().manual_mode)
            except Exception:  # noqa: BLE001 - unreadable mode -> force manual below, never risk ATUNE
                already_manual = False
        if not already_manual:
            with self._io_lock:
                self.device.force_manual_mode()  # only when needed; this resets the caps
        self.state = ControllerState.CONNECTED

    def identify(self) -> dict[str, Any]:
        """Return static device identity/limits (serialized against the poll loop)."""
        with self._io_lock:
            return dict(self.device.identify())

    def _start_polling(self) -> None:
        # A FRESH stop event per poll thread, never clear() a shared one: if a previous
        # _stop_polling join timed out (thread stalled in a read or a listener), clearing the shared
        # event would wake that old thread and run TWO poll loops against the generator. The old
        # thread keeps its own (set) event and exits when it unsticks.
        # The loop also carries the link generation it was started for, so everything it does
        # (including _drop_link) acts only on ITS link and ITS event, never on a re-attached one.
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop,
            args=(self._stop, self._link_gen),
            name="tcp-controller",
            daemon=True,
        )
        self._thread.start()

    @property
    def polling(self) -> bool:
        """True while the CURRENT generator poll loop is live (started, not told to stop).

        Per-thread model: ``_thread`` is the current poll thread and ``_stop`` is that thread's own
        event (both replaced together by :meth:`_start_polling`). False after detach / ``stop()``
        (``_stop_polling`` sets the event and clears ``_thread``, even when the join times out on a
        stalled thread, which then exits on its own set event) and after ``_drop_link`` (sets the
        current thread's event before the thread exits). True across slow reads and FAULT with RF
        on, which keep the loop running. The only mismatched pair is the instant inside
        ``_start_polling`` between assigning ``_stop`` and ``_thread``, where a new loop is about to
        run anyway."""
        t = self._thread
        stop = self._stop
        return t is not None and t.is_alive() and not stop.is_set()

    def _stop_polling(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _safe_shutdown_device(self) -> None:
        """Best-effort: command RF off and release the control lease on the current device."""
        try:
            with self._io_lock:
                if self.device is not None:
                    self.device.set_rf(False)
                    self.device.release_control()
        except Exception:  # noqa: BLE001 - best-effort safe shutdown
            pass

    def start(self) -> None:
        """Acquire control and begin background telemetry polling."""
        self.connect()
        self._start_polling()

    def stop(self) -> None:
        """Stop polling, force RF off, and release control."""
        self._stop_polling()
        self._safe_shutdown_device()
        self.state = ControllerState.CLOSED

    # --- runtime device attach/detach (connect UI) -----------------------------------------
    def attach_device(self, device: Any, backend: str | None = None) -> None:
        """Attach a device at runtime and begin polling. Used by the connect UI; the operator can
        boot idle (device=None) and attach a real generator (or the simulator) on demand. Detaches
        any current device first so re-connecting is safe. Never enables RF."""
        if self.device is not None:
            self.detach_device()
        if backend is not None:
            self.backend = backend
        with self._lock:
            self.device = device
            self._link_gen += 1
            self._last_setpoint_w = None  # any new device starts unknown
        try:
            self.connect()  # request control + force MANUAL (never ATUNE) -> CONNECTED
        except Exception:
            # Connect failed (denied control, dead port): close the just-opened device and return to
            # idle so a serial port is freed and the operator keeps serving. Re-raise to the caller.
            try:
                self.device.close()
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self.device = None
                self.state = ControllerState.DISCONNECTED
            raise
        self.armed = False  # runtime-connected devices are read-only until explicitly ARMED
        self._start_polling()

    def arm(self) -> None:
        """Take control of a connected device (enables the control commands). Only from CONNECTED —
        clear any fault first. Never enables RF; it only unlocks the control path."""
        if self.state is not ControllerState.CONNECTED:
            raise RuntimeError(f"cannot arm in state {self.state.value}")
        self.armed = True

    def disarm(self) -> None:
        """Drop control: force RF off and re-lock the control commands. Always allowed."""
        self.armed = False
        try:
            with self._io_lock:
                if self.device is not None:
                    self.device.set_rf(False)
        except Exception:  # noqa: BLE001 - best-effort RF-off on disarm
            pass

    def _require_armed(self) -> None:
        if not self.armed:
            raise RuntimeError("not armed — press ARM to take control of the device")

    def estop(self) -> None:
        """Emergency stop: force RF off and setpoint 0 on the device (BYPASSING the arm gate) and
        disarm. Best-effort and safe in any state (no device / disarmed / faulted) — it must never
        be blocked by a gate."""
        zeroed = False
        with self._io_lock:
            self.armed = False  # inside the lock: no setpoint waiting for it may land after this
            dev = self.device
            if dev is not None:
                try:
                    dev.set_rf(False)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    dev.set_setpoint(0)
                    zeroed = True  # recorded as 0 only once the write succeeded
                except Exception:  # noqa: BLE001
                    pass
        if zeroed:
            with self._lock:
                self._last_setpoint_w = 0

    def detach_device(self) -> None:
        """Stop polling, force RF off, release the lease, close the transport, and go DISCONNECTED
        (re-attachable — unlike ``stop()`` which is terminal). Safe to call when already idle."""
        with self._lock:
            self._link_gen += 1  # first: a tick blocked on a hung read must discard its result
        self._stop_polling()
        self._safe_shutdown_device()
        try:
            if self.device is not None:
                self.device.close()
        except Exception:  # noqa: BLE001 - best-effort close; frees a serial port for reconnect
            pass
        with self._lock:
            self.device = None
            self.armed = False
            self.state = ControllerState.DISCONNECTED
            self.latest_telemetry = None
            self.latest_decision = None
            self.fault_reasons = ()
            self._last_setpoint_w = None
        self._last_sample_monotonic = None
        self._reset_invalid_status()  # the next link starts with a clean glitch history

    def _require_device(self) -> None:
        if self.device is None:
            raise RuntimeError("no device connected")

    def _loop(self, stop: threading.Event, gen: int) -> None:
        while not stop.is_set():
            self._tick(stop, gen)
            stop.wait(self.poll_interval_s)

    # --- core poll cycle -------------------------------------------------------------------
    def _tick(self, stop: threading.Event | None = None, gen: int | None = None) -> None:
        """One telemetry+protection cycle. Safe to call directly (tests) or from the thread.

        ``stop``/``gen`` are the calling poll loop's own stop event and link generation (defaults:
        the current ones, for direct calls). A tick whose link has since changed does nothing."""
        if stop is None:
            stop = self._stop
        if gen is None:
            gen = self._link_gen
        if self._link_gen != gen:
            return  # this loop's link is gone; never read a re-attached device from here
        read_start = self._clock()
        try:
            with self._io_lock:
                telemetry = self.device.read_telemetry()
        except InvalidStatusWord as exc:
            if self._link_gen != gen:
                return  # the link changed during the read: this result belongs to no live link
            if self._on_invalid_status(exc, stop, gen):
                return  # discarded glitch: no state change, no fake sample to listeners
            self._notify()
            return
        except Exception as exc:  # noqa: BLE001 - a read failure is a lost link, or (RF-on) a protection event
            if self._link_gen != gen:
                return
            self._record_read_outcome(invalid=False)
            self._on_read_failure(exc, stop=stop, gen=gen)
            self._notify()
            return
        if self._link_gen != gen:
            return
        self._record_read_outcome(invalid=False)
        self._read_failures = 0  # a good read clears the link-loss debounce
        self._poll_seq += 1  # display-only heartbeat counter
        self._invalid_status_reads = 0

        # Staleness = the IDLE GAP between reads (a stalled/starved poll loop), NOT the duration of
        # the read itself. A single real read is three sequential CXN round-trips over a slow, flaky
        # USB-serial link and can take ~1 s; measuring age from the read's COMPLETION counted that
        # duration against the timeout and spuriously FAULTed ("telemetry stale") right after
        # connect, even though the sample just read is fresh. So age spans the previous read's
        # completion -> this read's start; a genuinely stalled loop still trips.
        last = self._last_sample_monotonic
        age = 0.0 if last is None else read_start - last
        self._last_sample_monotonic = self._clock()  # this read's completion time

        # Staleness is owned HERE, not in evaluate(), so it can be DEBOUNCED: a single stalled poll
        # cycle (e.g. a slow disk flush from the recorder) must not fault a healthy run — only a
        # SUSTAINED loss trips. evaluate() is given age 0 so it judges only the instantaneous safety
        # conditions (reflected power, temperature, status bits), which always trip on the first bad
        # sample; the staleness reason is added here after stale_trip_reads consecutive late reads.
        base = evaluate(telemetry, self.limits, telemetry_age_s=0.0)
        if age > self.limits.telemetry_timeout_s:
            self._stale_ticks += 1
        else:
            self._stale_ticks = 0
        reasons = list(base.reasons)
        if self._stale_ticks >= self.stale_trip_reads:
            reasons.append(
                f"telemetry stale/timeout ({age:.2f}s > {self.limits.telemetry_timeout_s:.2f}s)"
            )
        decision = SafetyDecision(
            trip=bool(reasons), reasons=tuple(reasons), warnings=base.warnings
        )
        with self._lock:
            if self._link_gen != gen:
                return
            self.latest_telemetry = telemetry
            self.latest_decision = decision
        if decision.trip:
            self._enter_fault(decision.reasons)
        self._notify()

    def _enter_fault(self, reasons: tuple[str, ...]) -> None:
        try:
            with self._io_lock:
                self.device.set_rf(False)
        except Exception:  # noqa: BLE001 - keep faulting even if the off-command itself fails
            pass
        with self._lock:
            self.state = ControllerState.FAULT
            self.fault_reasons = reasons

    def clear_fault(self) -> bool:
        """Leave FAULT if the latest sample is no longer tripping (the UI's 'Clear fault' button).
        Returns True if the controller is not (or no longer) faulted; False if a live trip condition
        still holds it in FAULT. RF stays off — the operator re-enables it explicitly."""
        with self._lock:
            if self.state is not ControllerState.FAULT:
                return True
            if self.latest_decision is not None and not self.latest_decision.trip:
                self.state = ControllerState.CONNECTED
                self.fault_reasons = ()
                return True
            return False

    def _record_read_outcome(self, *, invalid: bool) -> None:
        self._status_window.append(invalid)
        self._invalid_recent = sum(self._status_window)

    def _reset_invalid_status(self) -> None:
        self._invalid_status_reads = 0
        self._status_window.clear()
        self._invalid_recent = 0

    def _on_invalid_status(
        self,
        exc: InvalidStatusWord,
        stop: threading.Event | None = None,
        gen: int | None = None,
    ) -> bool:
        """Handle a status word with undefined bits. Returns True if the read was DISCARDED.

        The status bits are unusable, but the same cycle's forward/reverse power and temperature are
        real readings, so the absolute limits are enforced on EVERY invalid word (FAULT at once).
        Otherwise the first invalid word in a row is discarded as a glitch (the 2026-10-07 0xFFFF:
        sane power and temperature): no state change, latest sample untouched, listeners not
        notified (no phantom RF-on edge for the auto-logger), not counted toward link loss, and the
        staleness clock refreshed (the device did answer). A second consecutive one, or the
        INVALID_STATUS_WINDOW_LIMIT-th in the recent window, is a broken link and goes through
        _on_read_failure, with RF classified as live if forward power says so.
        """
        self._invalid_status_reads += 1
        self._record_read_outcome(invalid=True)
        word = f"0x{exc.raw_word:04X}"
        lim = self.limits
        reasons: list[str] = []
        if exc.reverse_w is not None and exc.reverse_w > lim.max_reflected_w:
            reasons.append(
                f"reflected {exc.reverse_w:.1f} W over limit {lim.max_reflected_w:.1f} W "
                f"(status word unreadable {word})"
            )
        if exc.temperature_c is not None and exc.temperature_c > lim.temperature_c_trip:
            reasons.append(
                f"heat-sink temperature {exc.temperature_c:.1f} C over limit "
                f"{lim.temperature_c_trip:.1f} C (status word unreadable {word})"
            )
        if reasons:
            logger.warning("invalid status read with a limit exceeded: %s", "; ".join(reasons))
            self._enter_fault(tuple(reasons))
            return False
        if (
            self._invalid_status_reads == 1
            and self._invalid_recent < self.INVALID_STATUS_WINDOW_LIMIT
        ):
            logger.warning("discarded invalid status read (first in a row): %s", exc)
            self._last_sample_monotonic = self._clock()  # the device answered
            return True
        logger.warning(
            "invalid status read (%d in a row, %d in the last %d reads), treating as a read "
            "failure: %s",
            self._invalid_status_reads,
            self._invalid_recent,
            self.INVALID_STATUS_WINDOW_READS,
            exc,
        )
        rf_live = exc.forward_w is not None and exc.forward_w > 1.0
        self._on_read_failure(exc, rf_maybe_on=rf_live, stop=stop, gen=gen)
        return False

    def _on_read_failure(
        self,
        exc: Exception,
        rf_maybe_on: bool = False,
        stop: threading.Event | None = None,
        gen: int | None = None,
    ) -> None:
        """Classify a telemetry read failure — the fix for a turned-off generator latching a stuck
        FAULT. If the last known sample had RF ON, the generator may still be delivering power with
        no telemetry: latch a loud FAULT at once (protection; no debounce). Otherwise it is a benign
        lost link (generator off / cable pulled) — debounce one flaky read, then go DISCONNECTED so
        the UI shows the truth and the state is cleanly re-attachable, not a fault that can never be
        cleared while reads keep failing. ``rf_maybe_on`` (forward power seen in a partial read,
        e.g. a garbled status word) also counts as RF ON — RF may have been enabled since the last
        good sample."""
        self._read_failures += 1
        last = self.latest_telemetry
        if (last is not None and last.rf_on) or rf_maybe_on:
            self._enter_fault(
                (
                    "link lost while RF was ON — the generator may still be live; "
                    f"kill power at the console ({exc})",
                )
            )
            return
        if self._read_failures >= self.link_loss_reads:
            self._drop_link(stop, gen)

    def _drop_link(self, stop: threading.Event | None = None, gen: int | None = None) -> None:
        """Tear down a lost link from INSIDE the poll loop and return to DISCONNECTED (re-attachable
        for a reconnect). Signals the loop to stop — it runs ON this thread, so it must NEVER join
        itself the way
        :meth:`detach_device` does — then forces RF off and closes the transport best-effort and
        clears published state. Finally fires :attr:`on_link_dropped` (outside the locks) so the app
        halts its drivers, matching the manual Disconnect path.

        ``stop``/``gen`` are the detecting loop's own event and link generation (defaults: the
        current ones). Only that loop's event is set, and if the link generation has changed (a
        detach + re-attach slipped in after the tick's check) the device and state belong to a
        NEWER link and are left untouched: no RF-off/close on it, no state reset, no hook."""
        if stop is None:
            stop = self._stop
        if gen is None:
            gen = self._link_gen
        stop.set()  # let OUR _loop() exit after this tick; do not join our own thread
        # Claim the link atomically: check the generation and take the device in one _lock section
        # (attach sets device + generation together under _lock), so a re-attach can never be torn
        # down. The RF-off/close then goes to exactly the device this link owned.
        with self._lock:
            if self._link_gen != gen:
                return  # stale: the link this loop detected as lost was already replaced
            dev = self.device
            self.device = None
            self._link_gen += 1
            self.armed = False
            self.state = ControllerState.DISCONNECTED
            self.latest_telemetry = None
            self.latest_decision = None
            self.fault_reasons = ()
            self._last_setpoint_w = None
        if dev is not None:
            with self._io_lock:
                try:
                    dev.set_rf(False)
                except Exception:  # noqa: BLE001 - best-effort RF-off; the link is already gone
                    pass
                try:
                    dev.close()
                except Exception:  # noqa: BLE001 - best-effort close; frees the port for reconnect
                    pass
        self._last_sample_monotonic = None
        self._read_failures = 0
        self._reset_invalid_status()
        hook = self.on_link_dropped
        if hook is not None:
            try:
                hook()
            except Exception:  # noqa: BLE001 - a driver-halt hook must never break link teardown
                logger.exception("on_link_dropped hook failed")

    # --- guarded commands ------------------------------------------------------------------
    def enable_rf(self) -> None:
        # SAFETY: VNA-session interlock is the FIRST gate — refuse RF before any arm/state check
        # while the matching network is being tuned against a NanoVNA with RF off. Fail safe.
        if self._vna_session_active:
            raise RuntimeError("VNA mode — RF disabled")
        self._require_armed()
        if self.state is ControllerState.FAULT:
            raise RuntimeError(f"cannot enable RF while faulted: {'; '.join(self.fault_reasons)}")
        if self.state is not ControllerState.CONNECTED:
            raise RuntimeError(f"cannot enable RF in state {self.state.value}")
        with self._io_lock:
            self.device.set_rf(True)

    def disable_rf(self) -> None:
        self._require_device()
        with self._io_lock:
            self.device.set_rf(False)

    def set_setpoint(self, watts: int) -> int:
        self._require_device()
        self._require_armed()
        clamped = self.limits.clamp_setpoint(watts)
        with self._io_lock:
            self._require_armed()  # again: an E-STOP may have run while this waited for the lock
            self.device.set_setpoint(clamped)
        with self._lock:
            self._last_setpoint_w = clamped
        return clamped

    def set_limits(self, limits: SafetyLimits) -> None:
        """Swap the protection limits live; ``evaluate`` reads ``self.limits`` each tick."""
        with self._lock:
            self.limits = limits

    def set_manual_mode(self, on: bool = True) -> None:
        """Force MANUAL tuning. ``on`` is accepted for API compatibility but always treated as True:
        there is no path to the forbidden automatic (ATUNE) mode."""
        with self._io_lock:
            self.device.force_manual_mode()

    def set_tune_capacity(self, percent: float, source: str = "unspecified") -> None:
        """Move the tune cap. ``source`` tags who asked (operator / preset / match_tuner) in the run
        log; the command itself is identical whatever the source."""
        self._require_device()
        self._require_armed()
        before = self._cap_context("tune_cap_percent")
        with self._io_lock:
            self.device.set_tune_capacity(percent)
        self._emit_cap_command("tune", percent, source, before)

    def set_load_capacity(self, percent: float, source: str = "unspecified") -> None:
        """Move the load cap. ``source`` tags who asked (see :meth:`set_tune_capacity`)."""
        self._require_device()
        self._require_armed()
        before = self._cap_context("load_cap_percent")
        with self._io_lock:
            self.device.set_load_capacity(percent)
        self._emit_cap_command("load", percent, source, before)

    def _cap_context(self, cap_field: str) -> dict[str, Any]:
        """The latest sample's readback of this cap + RF context, taken just BEFORE a command."""
        with self._lock:
            t = self.latest_telemetry
        if t is None:
            return {"readback_before": None, "rf_on": None, "forward_w": None, "reverse_w": None}
        return {
            "readback_before": getattr(t, cap_field),
            "rf_on": t.rf_on,
            "forward_w": t.forward_w,
            "reverse_w": t.reverse_w,
        }

    def _emit_cap_command(
        self, axis: str, requested: float, source: str, context: dict[str, Any]
    ) -> None:
        hook = self.on_cap_command
        if hook is None:
            return
        try:
            hook({"axis": axis, "source": source, "requested": requested, **context})
        except Exception:  # noqa: BLE001 - logging a cap move must never break the move itself
            logger.exception("on_cap_command hook failed")

    # --- VNA pre-run auto-tune session (RF interlock) --------------------------------------
    def begin_vna_session(self) -> None:
        """Enter VNA-tune mode: RF is refused until end_vna_session(). Forces RF off best-effort
        (defense in depth); the disable is ignored when no device is attached so begin never
        raises. E-STOP / RF-OFF stay available throughout."""
        with self._lock:
            self._vna_session_active = True
            self._vna_hb_ns = time.monotonic_ns()
        try:
            self.disable_rf()  # defense in depth; ignored if no device
        except Exception:  # noqa: BLE001 - best-effort RF-off; no-device must not raise
            pass

    def end_vna_session(self) -> None:
        """Leave VNA-tune mode. RF is allowed again (arm/connected/not-faulted gates still apply).
        Never enables RF itself."""
        with self._lock:
            self._vna_session_active = False
            self._vna_hb_ns = None

    def vna_heartbeat(self) -> None:
        """Refresh the VNA-session liveness timestamp. A missing/stale heartbeat is REPORTED in the
        snapshot but never clears the session — only end_vna_session() does."""
        with self._lock:
            if self._vna_session_active:
                self._vna_hb_ns = time.monotonic_ns()

    # --- snapshot for the API --------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            t = self.latest_telemetry
            d = self.latest_decision
            vna_active = self._vna_session_active
            vna_hb_ns = self._vna_hb_ns
            last_sp = self._last_setpoint_w
            poll_seq = self._poll_seq
            last_ok = self._last_sample_monotonic
            read_failures = self._read_failures
        age_s = None if vna_hb_ns is None else (time.monotonic_ns() - vna_hb_ns) / 1e9
        return {
            "state": self.state.value,
            "armed": self.armed,
            "commanded_setpoint_w": last_sp,
            "fault_reasons": list(self.fault_reasons),
            "invalid_status_reads_recent": self._invalid_recent,
            "telemetry": None
            if t is None
            else {
                "host_timestamp_ns": t.host_timestamp_ns,
                "forward_w": t.forward_w,
                "reverse_w": t.reverse_w,
                "load_w": t.load_w,
                "reflected_fraction": t.reflected_fraction,
                "rf_on": t.rf_on,
                "temperature_c": t.temperature_c,
                "operation_mode": t.operation_mode,
                "tuner": t.tuner,
                "status": int(t.status),
                "manual_mode": t.manual_mode,
                "tune_cap_percent": t.tune_cap_percent,
                "load_cap_percent": t.load_cap_percent,
                "dc_voltage": t.dc_voltage,
                "preset_slot": t.preset_slot,
            },
            "last_setpoint_w": last_sp,
            "warnings": [] if d is None else list(d.warnings),
            # Display-only link heartbeat (operator<->generator): good-read counter, age of the last
            # good read on the controller clock, and the consecutive read-failure count.
            "link": {
                "poll_seq": poll_seq,
                "last_ok_age_s": None if last_ok is None else max(0.0, self._clock() - last_ok),
                "read_failures": read_failures,
            },
            "vna_session": {
                "active": vna_active,
                "stale": bool(vna_active and age_s is not None and age_s > self._vna_stale_s),
                "age_s": age_s,
            },
            "limits": {
                "max_forward_w": self.limits.max_forward_w,
                "max_reflected_w": self.limits.max_reflected_w,
                "temperature_c_trip": self.limits.temperature_c_trip,
                "reflected_fraction_warn": self.limits.reflected_fraction_warn,
                "forward_caution_w": self.limits.forward_caution_w,
                "forward_danger_w": self.limits.forward_danger_w,
            },
        }
