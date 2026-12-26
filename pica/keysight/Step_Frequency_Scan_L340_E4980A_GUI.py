"""
Module: Step_Frequency_Scan_L340_E4980A_GUI.py
Purpose: Combined Lakeshore 340 temperature control + Keysight E4980A
         frequency sweep GUI.
         Port of Step_Frequency_Scan_E4980A_GUI.py (Lakeshore 350) to the
         Model 340 command set.  Only the Lake Shore side changed; the
         E4980A backend, stabilization, adaptive-rate, pause/skip, comm
         recovery and file logic are the 350 version's, verbatim.

What is different from the Model 350 version, and why
-----------------------------------------------------
  * No *RST anywhere.  On a 340 "*RST sets controller parameters to
    power-up settings" (340 manual, printed 9-24): it resets the control
    loop, setpoint and ramp.  Only *CLS is sent at connect / reconnect
    (the 350 version already avoided *RST mid-run; the E4980A keeps its
    own *RST, that is a different instrument).
  * Loop setup at start.  A 340 control loop is DISABLED from the factory
    and the heater stays off until CSET turns it on, so the worker sends
    CSET 1,<input>,1,1 (printed 9-31) and CMODE 1,1 = Manual PID (9-29)
    right after connecting and verifies both with CSET? 1 / CMODE? 1.
    CLIMIT? 1 (9-28) is read and logged: any setpoint above the 340's
    setpoint limit (or a 'from above' pre-target above it), or a heater
    range above its max-range field, refuses the run before the heater
    is ever turned on (the 340 has no TLIMIT).  HTRST? must read 0.
  * RANGE takes no output number on a 340: "RANGE <0-5>" / "RANGE?"
    (printed 9-40/9-41).  Every range write is read back with RANGE? and
    an unexpected readback raises.  The combobox keeps the 0-5 choices;
    the 'off/low/medium/high' names still map to 0/1/3/5 as before.
  * HTR? takes no argument on a 340 and reports Loop 1 in percent
    (printed 9-33).
  * The 340 ramps from the CURRENT SETPOINT, not from the temperature
    (RAMP, printed 9-40).  Every stage-1 ramp therefore pins the setpoint
    to the present temperature with the ramp off (RAMP 1,0,0; SETP 1,T),
    then enables the ramp at the requested rate and sends the target.
    Heater range and PID are set BEFORE the ramp.  The stage-2 handover
    (set_ramp_rate + set_setpoint) continues from the pre-target, exactly
    as in the 350 version.
  * RAMP rate is 0.1-100 K/min on a 340 (0.001-100 on a 350).  Start
    refuses fixed / approach / min / max rates and low-T cap entries
    outside that range; every rate actually sent is clamped into it
    (logged) so an adaptive rate below 0.1 K/min cannot abort a run.
  * PID limits are P, I, D each 0-1000 on a 340 (printed 9-40); the
    350's P<=9999, D<=200 check is replaced.  Presets are unchanged.
  * RDGST? <input> (printed 9-41) is read with every temperature sample.
    A non-zero status (invalid, old, under/over range, units zero/over)
    is logged on change, written as the last column of the temperature
    log, and such a sample never advances the pre-target test or enters
    the rolling stability window.
  * HTRST? (heater error, 0 ok ... 5 open load, 6 load < 10 ohm) is read
    every poll and logged once on every change; a non-zero code logs,
    beeps and marks the status banner, no dialog.
  * The control/sensor input is selectable (A or B on a base Model 340;
    C and D only with the 3462 option card); the 350 version fixed 'A'.
  * The identity-aware VISA scan accepts an address only if *IDN? contains
    MODEL340 (case-insensitive, spaces ignored) and prefers the lab's
    address 19 (::19::) when several answer; connect() refuses anything
    that is not a MODEL340.  Nothing is ever picked by address alone.
  * Stop / kill switch / shutdown = RAMP 1,0,0 + RANGE 0 exactly where the
    350 version turned the heater off.  Reconnect after a comm loss is
    still session-only: *CLS + *IDN? and nothing else.
  MODE (9-38), INTYPE (9-34) and ZONE (9-43) are not sent by this module;
  the 350 version did not send their counterparts either.

Model 340 commands used (User's Manual, Chapter 9):
  *IDN?, *CLS, CSET 1,<in>,1,1 / CSET? 1, CMODE 1,1 / CMODE? 1, CLIMIT? 1,
  RAMP 1,<on>,<rate> (0.1-100 K/min), SETP 1,<K>, RANGE <0-5> / RANGE?,
  PID 1,<P>,<I>,<D> / PID? 1 (0-1000 each), HTR?, HTRST?, KRDG? <in>,
  SRDG? <in>, RDGST? <in>

Note: despite the filename (Step_Frequency_Scan…), this program performs
a temperature-STEPPED dielectric scan: a full frequency sweep at each
temperature setpoint. Filename kept for compatibility.

Architecture (per design doc §2):
  - Single GUI thread, single hardware worker thread.
  - Worker owns BOTH instruments (Lakeshore + E4980A). No VISA access
    from the Tk thread.
  - Two message queues: cmd_queue (GUI->worker), gui_queue (worker->GUI).
  - Hardcoded 340 K overtemperature kill switch (§3a).
  - Dynamic PID per setpoint (§3b).
  - Temperature log CSV with `Measuring` flag column (§3c).
  - Per-setpoint frequency scan files with T_set(K) as column 20 (§3d).
  - Temperature plot marks measurement regions; Matplotlib toolbar for
    zoom/pan (§3e).
  - Crash-safe finally block + atexit (§3f).

Bug fixes from §1 applied (see v1.0/1.1 history): #1-#13, CRIT-1/2,
MAJ-3/4/5, MIN-6/8, LCR-1.

============================================================
v1.2 — FREEZE + STABILIZATION OVERHAUL
============================================================
FREEZE FIXES (GUI froze mid-run, plot stopped updating):
  FRZ-1  Plot redraw is now THROTTLED. `temp_point` / `scan_point`
         messages only append to data lists and set a dirty flag.
         A single periodic `_redraw_tick` (every REDRAW_MS, default
         750 ms) does set_data / relim / autoscale / draw_idle ONCE.
         Previously every single point triggered a full relim+redraw
         on ever-growing lists → O(N) per point → GUI ground to a
         halt on long runs.
  FRZ-2  Plot data is DECIMATED for display: when a displayed series
         exceeds MAX_PLOT_POINTS, every 2nd point is dropped (display
         only — the CSV log always keeps every reading). Prevents
         unbounded memory + redraw cost on overnight runs.
  FRZ-3  `_beep` no longer touches Tk from the worker thread.
         Tkinter is NOT thread-safe: the old code called
         `self.root.bell()` from a worker-spawned thread, which can
         hard-freeze the whole interpreter with no traceback. The
         worker now sends a ("beep") message through gui_queue and the
         main thread performs the beep. This was the most likely cause
         of the total lock-up.
  FRZ-4  `_process_gui_queue` drains at most MAX_MSGS_PER_CYCLE
         messages per 50 ms tick so message bursts (interleaved temp
         logging during sweeps) can no longer starve the Tk event loop.
  FRZ-5  Matplotlib toolbars are now actually packed (they were
         created with pack_toolbar=False and never packed, so
         zoom/pan was invisible).

STABILIZATION OVERHAUL (overshoot < 100 K, very slow first point):
  STB-1  TWO-STAGE APPROACH. If the target is farther than
         `Approach Band` (K) away, the worker first ramps at the full
         rate to a PRE-TARGET that stops `Approach Band` short of the
         real target, then switches to a slow `Approach Rate` (K/min)
         for the final approach. The setpoint therefore never slews
         into the target at full speed → drastically reduced overshoot
         (the old code ramped the setpoint at 10 K/min straight into
         the target; thermal lag + integral windup then overshot,
         worst at low T).
  STB-2  ROLLING-WINDOW STABILITY CRITERION replaces the fragile
         "every instantaneous reading in band or restart the soak"
         logic. Stability = over the last `Soak/Window` seconds:
           (a) max |T - target| <= Tolerance, AND
           (b) |linear drift| <= Drift Limit (K/min).
         A single noise spike no longer resets a nearly-complete soak
         to zero (that was why the first point took forever); the
         window simply slides until the spike ages out. The drift
         check also guarantees the sample has genuinely settled (not
         merely passing through the band) before a sweep starts.
  STB-3  STABILIZATION TIMEOUT (min, 0 = disabled). For unattended
         overnight runs: if a setpoint cannot stabilize within the
         timeout, the program logs a loud warning and proceeds with
         the sweep anyway instead of hanging on one bad point all
         night. The warning is also written to the console log.

RELIABILITY:
  REL-1  `Lakeshore_Backend.get_status` now retries transient VISA
         read failures (2 retries with device clear + 0.5 s backoff)
         so a single glitched query at 3 a.m. no longer aborts the
         whole run. Persistent failures still raise.
  REL-2  Live "rate" updates are deferred while the slow final
         approach is active (would otherwise silently defeat STB-1).

============================================================
v1.3 — ADVANCED CONTROL (parity with T_Control_L350_Step_GUI_advanced)
============================================================
Self-contained by design: the logic below is an embedded copy of the
helpers in pica/lakeshore/T_Control_L350_Step_GUI_advanced.py (PICA
programs do not import from each other).

  ADV-1  ADAPTIVE RAMP RATE. Per setpoint:
             proposed = |target - current| * Step Factor
             cap      = low-T cap table at min(current, target)
                        (the coldest temperature traversed governs)
             rate     = min(max(proposed, Min Rate), cap, Max Rate)
         First setpoint of a run is slowed further by First-Step x
         (overshoot is worst there). Cap table is editable text,
         default "77:0.3, 100:0.5, else:5" — below 100 K never faster
         than 0.5 K/min (0.3 below 77 K): on the LN2-dewar probe even
         a small heater input overshoots at low T. Untick "Adaptive"
         to use the fixed Ramp Rate field as before.
  ADV-2  APPROACH FROM ONE SIDE (hysteresis-sensitive measurements):
         "Always from below/above" forces the pre-target onto the
         chosen side so the slow final ramp always enters the
         setpoint from that side.
  ADV-3  PAUSE/RESUME + SKIP STEP. Pause holds the current setpoint
         (stability window + timeout clock suspended, logging
         continues). Skip abandons the current stabilization (that
         setpoint gets no sweep) or aborts the remainder of a running
         sweep.
  ADV-4  SOFT MAX-TEMP LIMIT (GUI, default 320 K, <= 340 K): graceful
         abort (ramp stopped, heater off) if exceeded; setpoints
         above it are rejected at Start; heater range 0 rejected.
         The hardcoded 340 K kill switch remains the backstop.
  ADV-5  Tolerance band (target +/- tol) drawn on the temperature
         plot for the current setpoint.
  ADV-6  Logging: temperature CSV gains Ramp_rate_K_min and Phase
         columns (appended at the end — existing readers unaffected);
         new per-setpoint <sample>_<stamp>_StabSummary.csv records
         rate used, approach mode, stabilization duration, outcome.

============================================================
v1.4 — INTUITIVE PANELS + RATE-CONFLICT FIXES
============================================================
  UI-1   Left panel reorganized by intent (mirrors
         T_Control_L350_Step_GUI_advanced): "Stabilization Criteria"
         (tol/window/drift/timeout/poll), "Temperature Ramp" (rate
         source + low-T caps + approach band/rate/mode), "Instrument &
         Safety" (Max Temp, heater range, Auto-PID, VISA). The old
         grab-bag "Lakeshore 350 Settings" frame is gone.
  UI-2   Rate source is a RADIO pair (Adaptive / Fixed); the inactive
         group is greyed out, so exactly one rate source is ever
         editable. Radios are locked while a sequence runs (the mode
         is only read at Start). Fixed Rate default is 2.0 K/min
         (was 10.0 — unsafe on the LN2-dewar probe).
  RATE-1 The low-T cap table is now a GLOBAL SAFETY ENVELOPE: it
         clamps EVERY rate sent to the Lakeshore — adaptive, fixed,
         the slow approach rate (both send points), and live mid-run
         rate updates (`capped_rate`; each clamp is logged). This also
         fixes the inversion where below the caps the stage-1 ramp
         crawled while the "slow" stage-2 approach was faster.
  RATE-2 `compute_ramp_rate` clamp order fixed: Min Rate floors the
         proposed rate BEFORE the cap, so Min Rate can no longer
         silently defeat a low-T safety cap.
  RATE-3 "Always from above" setpoints whose pre-target (T + band)
         would exceed Max Temp are rejected at Start instead of
         SoftLimitAbort-ing the run at 3 a.m.
  PID-1  "Auto PID per setpoint" checkbox (parity with the advanced
         T-controller): untick to keep manual Live-PID values instead
         of having them silently overwritten at every setpoint.

============================================================
v1.5 — 2x2 PLOT GRID + PERSISTENT SPECTRUM
============================================================
  UI-3   All four plots (Temperature, Heater %, Cp, G) now live in
         ONE 2x2 figure on a single canvas — no more toggling
         between the two plot tabs.
  UI-4   The completed Cp/G spectrum PERSISTS on screen, titled with
         its measurement temperature, through the entire ramp +
         stabilization to the next setpoint. `scan_reset` moved from
         the top of the setpoint loop to the moment the sweep starts
         (so the plot is cleared only when new points are imminent);
         a new `scan_done` message marks the held spectrum as
         "Last scan: <T> K".

============================================================
v1.6 — ULTRA-SLOW PID BELOW 100 K (anti-windup)
============================================================
  PID-2  Lab runs (2026-07-10) showed the Slow preset (P=0.5, I=4)
         still overshoots at 80-90 K, and after the overshoot the
         temperature would NOT come back down (it crept upward).
         Diagnosis: integral windup. The Lake Shore output is
         ~ P*[e + (I/1000)*Int(e dt) + ...]; the integral accumulated
         during the ramp keeps the heater output nonzero after the
         temperature passes the setpoint, and on the LN2-dewar probe
         the only way down is passive cooling. New PID_ULTRA
         (P=0.2, I=1, D=0) — P*I windup product ~10x smaller — is now
         the Auto-PID tier below 100 K. Slow stays in the live-PID
         preset dropdown for manual use. Expect a slower final
         approach in exchange for reduced overshoot and much faster
         recovery.

============================================================
v1.7 — UNATTENDED-RUN HARDENING (Passive v1.4 pattern)
============================================================
  HARD-1 Windows keep-awake (SetThreadExecutionState) while a
         sequence runs — an overnight run can no longer be killed
         by system sleep. Display may still sleep.
  HARD-2 RETRY-FOREVER COMM RECOVERY. Any VISA/comm failure in the
         worker (Lakeshore status reads, E4980A measurements) now
         enters a reconnect loop with escalating backoff
         (5→10→30→60 s) instead of aborting the run: both sessions
         are closed and re-opened (the E4980A is fully
         re-configured, bias re-ramped; the Lakeshore reconnect is
         SESSION-ONLY and never re-sends setpoints — the 340 keeps
         executing its ramp while the link is down). The current
         frequency point is retried after recovery. Stop stays
         responsive throughout. REL-1's quick retries remain the
         first line of defense.
  HARD-3 FSYNC-PER-ROW writes: temperature-log rows, stabilization
         summary rows and every sweep data row are forced to the
         physical disk (flush + os.fsync) so a power cut cannot
         lose OS-buffered data.
  HARD-4 NO MODAL DIALOGS during/after a run (unattended policy):
         the "Sequence Complete" messagebox is replaced by the
         banner + log + triple beep; safety aborts and critical
         errors also beep. `_beep(times=N)` upgraded to the
         Passive v1.4 multi-beep helper. Start-time validation
         dialogs and the exit confirm (user-clicked) remain.
"""

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog
import os
import time
import math
import csv
import io
import queue
import threading
import atexit
import traceback
import platform
import ctypes                    # HARD-1: Windows keep-awake during a run
from datetime import datetime
from collections import deque
from multiprocessing import Process
import runpy

import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import (
    FigureCanvasTkAgg,
    NavigationToolbar2Tk,
)
import matplotlib as mpl

def _pica_logo_path(filename="UGC_DAE_CSR_NBG.png"):
    """Resolve a PICA logo via pica.logo with standalone walk-up fallback."""
    import os as _os
    import sys as _sys
    try:
        from pica.logo import resolve_logo_path
        path = resolve_logo_path(filename, start_file=globals().get("__file__"))
        if path:
            return path
    except Exception:
        pass
    base = getattr(_sys, "_MEIPASS", None)
    if base:
        for parts in (("pica", "assets", "LOGO", filename), ("assets", "LOGO", filename)):
            cand = _os.path.join(base, *parts)
            if _os.path.isfile(cand):
                return cand
    here = _os.path.dirname(_os.path.abspath(__file__)) if "__file__" in globals() else _os.getcwd()
    for _ in range(6):
        for parts in (("assets", "LOGO", filename), ("pica", "assets", "LOGO", filename)):
            cand = _os.path.join(here, *parts)
            if _os.path.isfile(cand):
                return cand
        parent = _os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return ""


# --- Optional packages ---
try:
    import winsound  # imported once (fix #8)
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
    try:
        RESAMPLE_FILTER = Image.Resampling.LANCZOS
    except AttributeError:
        RESAMPLE_FILTER = Image.LANCZOS
except ImportError:
    PIL_AVAILABLE = False

try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False


# ============================================================
# Subprocess launchers (unchanged from originals)
# ============================================================
def _is_gpib_address(resource, hint):
    """True if resource is on the GPIB primary address named in hint, such
    as "::19::" or "::23::INSTR", on any board. Secondary-address copies
    (board::primary::secondary::INSTR), which a Lakeshore answers on, are
    not a match."""
    want = [part for part in hint.split("::") if part.isdigit()][:1]
    parts = resource.split("::")
    return (len(parts) == 3 and parts[0].upper().startswith("GPIB")
            and parts[1:2] == want)


def run_script_process(script_path, argv=None):
    try:
        os.chdir(os.path.dirname(script_path))
        import sys
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error: {e} ---")


def launch_plotter_utility():
    try:
        d = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(d, "..", "utils", "PlotterUtil_GUI.py")
        if not os.path.exists(p):
            messagebox.showerror("File Not Found", p); return
        Process(target=run_script_process, args=(p,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", str(e))


def launch_gpib_scanner():
    try:
        d = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(d, "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(p):
            messagebox.showerror("File Not Found", p); return
        Process(target=run_script_process, args=(p,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", str(e))


def _is_visa_measurement_active(app):
    """True when any measurement, stabilization, polling, live output, or busy op is active."""
    if any(bool(getattr(app, attr, False)) for attr in (
        "is_running", "running", "is_stabilizing", "_stopping",
        "polling_active", "output_live", "busy", "is_calibrating", "is_monitoring",
    )):
        return True
    state = getattr(app, "experiment_state", None)
    return state is not None and str(state).strip().lower() not in ("", "idle", "none")


def launch_visa_scanner(needed=None, measurement_active=False):
    """Launch the standalone VISA Instrument Scanner utility."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(script_dir, "..", "utils", "VISA_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found",
                f"VISA Instrument Scanner not found:\n{scanner_path}")
            return
        argv = ["--needed", ",".join(needed)] if needed else []
        if measurement_active:
            argv.append("--measurement-active")
        Process(target=run_script_process, args=(scanner_path, argv)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch VISA Instrument Scanner: {e}")


# ============================================================
# ADV-1/2/4 helpers (embedded copy — PICA programs stay self-contained)
# ============================================================
def parse_ramp_table(text):
    """Parse "77:0.3, 100:0.5, else:5" -> (sorted caps list, default cap).

    Raises ValueError with a readable message on malformed input.
    """
    caps = []
    default_cap = None
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if ":" not in chunk:
            raise ValueError(f"Ramp table entry '{chunk}' must be 'T:rate'.")
        key, val = (s.strip() for s in chunk.split(":", 1))
        rate = float(val)
        if rate <= 0:
            raise ValueError(f"Ramp table rate must be positive: '{chunk}'.")
        if key.lower() in ("else", "default", "*"):
            default_cap = rate
        else:
            caps.append((float(key), rate))
    if default_cap is None:
        raise ValueError("Ramp table needs an 'else:<rate>' entry.")
    if not caps:
        raise ValueError("Ramp table needs at least one 'T:rate' entry.")
    return sorted(caps), default_cap


def ramp_cap_for(temperature_K, caps, default_cap):
    """Low-T cap lookup: first (T_upper, cap) with temperature < T_upper."""
    for t_upper, cap in caps:
        if temperature_K < t_upper:
            return cap
    return default_cap


def compute_ramp_rate(current_T, target_T, p, is_first_step=False):
    """Adaptive ramp rate for one step (ADV-1; formula in the docstring).

    `p` is the validated params dict (keys: step_factor, ramp_caps,
    ramp_default_cap, min_rate, max_rate, first_factor).
    Returns (rate_K_per_min, reason_str) — reason_str goes to the log.

    Clamp order: Min Rate floors the PROPOSED rate before the low-T cap
    and Max Rate are applied, so the caps are hard ceilings that neither
    Min Rate nor the first-step factor can override.
    """
    step = abs(target_T - current_T)
    proposed = step * p["step_factor"]
    coldest = min(current_T, target_T)
    cap = ramp_cap_for(coldest, p["ramp_caps"], p["ramp_default_cap"])
    rate = min(max(proposed, p["min_rate"]), cap, p["max_rate"])
    reason = (f"step {step:.1f} K x {p['step_factor']:g} = {proposed:.2f} "
              f"K/min, low-T cap @ {coldest:.1f} K = {cap:g} K/min")
    if is_first_step and p["first_factor"] != 1.0:
        rate *= p["first_factor"]
        reason += f", first-step x{p['first_factor']:g}"
    rate = min(rate, cap, p["max_rate"])
    reason += f" -> {rate:.2f} K/min"
    return rate, reason


def capped_rate(requested, current_T, target_T, p, label=""):
    """Clamp ANY rate sent to the Lakeshore to the low-T cap table.

    The table is a global safety envelope: it also governs the fixed
    rate and the slow approach rate, not just the adaptive rate. The
    cap is looked up at min(current_T, target_T) — the coldest
    temperature the ramp traverses.
    Returns (rate_K_per_min, clamp_message_or_None).
    """
    coldest = min(current_T, target_T)
    cap = ramp_cap_for(coldest, p["ramp_caps"], p["ramp_default_cap"])
    if requested > cap:
        return cap, (f"{label} rate {requested:g} K/min capped to "
                     f"{cap:g} K/min by low-T table @ {coldest:.1f} K")
    return requested, None


# E4980A :FETC? status codes. Keysight E4980A/AL User's Guide, Edition 16
# (E4980-90230), p. 265 (codes), p. 446-447 (meaning), p. 117 (what to do).
#   0  normal
#   1  overload: no real value, the meter returns 9.9E37
#      -> check cables and contacts ("check cabling/fixturing", p. 117)
#   3  signal source overloaded: "the test signal current exceeds" its limit,
#      the value "is not guaranteed to be valid" (p. 447)
#      -> lower the AC voltage ("reduce the test signal level")
#   4  ALC (auto level control) unable to regulate: it "does not work", the
#      point is measured as with ALC off (p. 446) -> turn ALC off. Likely near
#      2 Vrms / 20 mArms or below 5 mVrms (p. 94)
#  -1  no data in the buffer
E4980A_STATUS_NOTES = {
    -1: "no data in the buffer; measure this point again",
    1: "overload, no real value; check cables and contacts",
    3: "signal source overloaded (test current too high), value not guaranteed; lower the AC voltage",
    4: "ALC unable to regulate, measured as with ALC off; turn ALC off",
}


def e4980a_status_note(status, overload=False):
    """What a non-zero :FETC? status means and what to do (log text only)."""
    if overload and status == 0:
        status = 1                      # a 9.9E37 value is an overload
    return E4980A_STATUS_NOTES.get(
        status, "code not in the manual; treat this point as invalid")


class SoftLimitAbort(RuntimeError):
    """Raised when the user-configured soft Max Temp limit is exceeded."""


# ============================================================
# BACKEND: Lakeshore 340  (Model 340 command set, see header docstring)
# ============================================================
# The lab's Model 340 was moved to IEEE address 19 on 3 Sep 2026 so that it
# no longer collides with the 350, the Cryocon 34 and the Keithley 6221, which
# all default to 12. A hint only: the IDN check decides.
LAKESHORE340_ADDRESS_HINT = "::19::"


def is_model_340_idn(idn):
    """True when an *IDN? reply names a Model 340 (spaces/case ignored)."""
    return "MODEL340" in str(idn).upper().replace(" ", "")


def explain_visa_error(exc):
    """Plain-language hint for the VISA errors seen on the lab PCs."""
    text = str(exc)
    if "VI_ERROR_ALLOC" in text:
        return ("VI_ERROR_ALLOC comes from the VISA driver before any "
                "command is sent: the VISA library cannot open a session on "
                "that GPIB interface. Most often the interface is a STALE entry "
                "cached by Keysight Connection Expert (an adapter that is no "
                "longer plugged in): list_resources() still reports it, and "
                "opening it fails. Remove the dead interface in Connection "
                "Expert and rescan; the live adapter usually is the other "
                "board (GPIB1::..). If Connection Expert itself cannot talk "
                "to the instrument either, PyVISA may be loading NI-VISA for a "
                "Keysight adapter: tick 'Keysight VISA as primary VISA' in "
                "Connection Expert settings, or set "
                "PYVISA_LIBRARY=C:\\Windows\\System32\\ktvisa32.dll and restart "
                "PICA. Then use 'Scan VISA' to see which address answers as "
                "MODEL340.")
    if "VI_ERROR_TMO" in text:
        return ("Timeout: the address exists but nothing answered *IDN?. "
                "Check the 340 is powered, its IEEE address matches, and no "
                "other programme holds the session.")
    return ""


class Lakeshore_Backend:
    """Lake Shore Model 340, Loop 1 only.

    RANGE / HTR? / HTRST? take no output number on a 340.  No *RST is ever
    sent: on a 340 it resets loop, setpoint and ramp (printed 9-24).
    """

    HARD_TEMP_LIMIT_K = 340.0  # hardcoded kill switch (§3a) — not in GUI
    MODEL_TOKENS = ("MODEL340", "MODEL 340")
    # Names the 350 version accepted, mapped to the same codes as before.
    RANGE_NAMES = {"off": 0, "low": 1, "medium": 3, "high": 5}
    RAMP_MIN_K_MIN = 0.1      # RAMP rate limits on a 340 (printed 9-40)
    RAMP_MAX_K_MIN = 100.0
    PID_MAX = 1000.0          # P, I and D are each 0-1000 on a 340 (9-40)
    HEATER_ERRORS = {
        0: "No error",
        1: "Power supply over voltage",
        2: "Power supply under voltage",
        3: "Output DAC error",
        4: "Current limit DAC error",
        5: "OPEN HEATER LOAD",
        6: "Heater load < 10 ohm",
    }
    MAX_CURRENT_CODES = {1: "0.25 A", 2: "0.5 A", 3: "1.0 A", 4: "2.0 A",
                         5: "User (CLIMI)"}
    # RDGST? bit weights, Model 340 manual printed 9-41.
    RDGST_BITS = (
        (1, "invalid reading"), (2, "old reading"), (16, "temp underrange"),
        (32, "temp overrange"), (64, "units zero"), (128, "units overrange"),
    )

    def __init__(self):
        self.lakeshore = None
        self.last_visa = None    # HARD-2: remembered for reconnect()
        self.idn = ""
        # Filled by every get_status(): RDGST? and HTRST? of the last poll.
        self.last_reading_status = (0, "")
        self.last_heater_status = (0, self.HEATER_ERRORS[0])
        self.rm = None
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"VISA init failed: {e}")

    # -- session --

    def connect(self, visa_address):
        if not self.rm:
            raise ConnectionError("VISA Resource Manager unavailable.")
        self.last_visa = visa_address   # HARD-2: for reconnect()
        inst = self.rm.open_resource(visa_address)
        try:
            inst.timeout = 10000
            # The 340 answers with <CR><LF> and EOI by default; '\n' as read
            # terminator is what the lab's 340 modules use and it works.
            inst.read_termination = "\n"
            inst.write_termination = "\n"
            # Verify *IDN? BEFORE sending *CLS so we never write to the wrong device.
            self.idn = inst.query("*IDN?").strip()
            if not self.is_model_340():
                idn = self.idn
                raise RuntimeError(
                    f"'{visa_address}' answered '{idn}', which is not a Lake "
                    "Shore Model 340. Refusing to send 340-only commands (CSET, "
                    "RANGE n) to it. Pick the right address (the lab's 340 is "
                    f"at {LAKESHORE340_ADDRESS_HINT}).")
            inst.write("*CLS")  # *CLS only; never a reset on a 340
            self.lakeshore = inst
            return self.idn
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            self.lakeshore = None
            raise

    def is_model_340(self):
        idn = self.idn.upper().replace(" ", "")
        return any(tok.replace(" ", "") in idn for tok in self.MODEL_TOKENS)

    def reconnect(self):
        """HARD-2: close and re-open the VISA session only. NEVER
        touches heater range / ramp / setpoint / loop — the 340 keeps
        executing its last program while the PC link is down, and the
        retry-forever loop must not disturb it on recovery."""
        try:
            if self.lakeshore:
                self.lakeshore.close()
        except Exception:
            pass
        self.lakeshore = None
        return self.connect(self.last_visa)

    def _write(self, cmd):
        if not self.lakeshore:
            raise ConnectionError("Not connected to the Lakeshore 340.")
        self.lakeshore.write(cmd)

    def _query(self, cmd):
        if not self.lakeshore:
            raise ConnectionError("Not connected to the Lakeshore 340.")
        return self.lakeshore.query(cmd).strip()

    # -- loop setup (CSET 9-31, CMODE 9-29, CLIMIT 9-28) --

    def prepare_loop(self, control_input):
        """*CLS; enable Loop 1 on <input> in kelvin; Manual PID; ramp off.

        Returns (CSET? dict, CMODE? code, CLIMIT? dict) for logging.
        Sent once per run, right after connect(); never on reconnect().
        """
        self._write("*CLS")
        time.sleep(0.2)
        self._write(f"CSET 1,{control_input},1,1")
        self._write("CMODE 1,1")
        time.sleep(0.2)
        cset = self.get_control_loop(1)
        if (cset["input"].upper() != str(control_input).upper()
                or not cset["enabled"]):
            raise RuntimeError(
                f"CSET 1,{control_input},1,1 did not stick: CSET? 1 reads "
                f"{cset}. Check the front panel (Remote/Local) and retry.")
        cmode = int(float(self._query("CMODE? 1")))
        if cmode != 1:
            raise RuntimeError(f"CMODE 1,1 did not stick: CMODE? 1 = {cmode}.")
        self._write("RAMP 1,0,0")
        time.sleep(0.2)
        return cset, cmode, self.get_control_limits(1)

    def get_control_loop(self, loop=1):
        parts = [p.strip() for p in self._query(f"CSET? {loop}").split(",")]
        if len(parts) < 4:
            raise ValueError(f"unexpected CSET? reply '{','.join(parts)}'")
        return {"input": parts[0], "units": int(float(parts[1])),
                "enabled": int(float(parts[2])), "powerup": int(float(parts[3]))}

    def get_control_limits(self, loop=1):
        parts = [p.strip() for p in self._query(f"CLIMIT? {loop}").split(",")]
        if len(parts) < 5:
            raise ValueError(f"unexpected CLIMIT? reply '{','.join(parts)}'")
        return {"sp_limit": float(parts[0]), "pos_slope": float(parts[1]),
                "neg_slope": float(parts[2]), "max_current": int(float(parts[3])),
                "max_range": int(float(parts[4]))}

    # -- heater range (RANGE printed 9-40/9-41): no output number --

    @classmethod
    def range_code(cls, heater_range):
        """0-5, or 'off'/'low'/'medium'/'high' as the 350 version accepted."""
        try:
            code = int(heater_range)
        except (ValueError, TypeError):
            code = cls.RANGE_NAMES.get(str(heater_range).lower())
        if code is None or not (0 <= code <= 5):
            raise ValueError(f"Heater range must be 0-5. Got: {heater_range}")
        return code

    def set_heater_range(self, heater_range):
        """RANGE <0-5>, verified with RANGE?."""
        code = self.range_code(heater_range)
        self._write(f"RANGE {code}")
        time.sleep(0.1)
        back = self.get_heater_range()
        if back != code:
            raise RuntimeError(
                f"RANGE {code} did not stick: RANGE? = {back}. The CLIMIT "
                "max range may be lower, or the loop is disabled.")

    def get_heater_range(self):
        return int(float(self._query("RANGE?")))

    # -- ramp / setpoint (RAMP, SETP printed 9-40, 9-42) --

    @classmethod
    def check_rate(cls, rate):
        if not (cls.RAMP_MIN_K_MIN <= rate <= cls.RAMP_MAX_K_MIN):
            raise ValueError(
                f"Ramp rate must be {cls.RAMP_MIN_K_MIN:g}-"
                f"{cls.RAMP_MAX_K_MIN:g} K/min on a Model 340, got {rate}")

    def configure_ramp(self, setpoint, rate, heater_range, current_temperature):
        """Pin setpoint and arm ramp FIRST, then energize heater range (verified).

        The 340 ramps from the CURRENT SETPOINT: the setpoint is pinned to
        the present temperature with the ramp off, then the ramp is
        enabled at `rate` and the target is sent, and ONLY THEN is RANGE
        energized (RAMP 1,0,0 -> SETP T_now -> RAMP 1,1,rate -> SETP target -> RANGE).
        """
        if not (math.isfinite(setpoint) and math.isfinite(rate)
                and math.isfinite(current_temperature)):
            raise ValueError(
                f"Invalid ramp parameters: setpoint={setpoint}, rate={rate}, "
                f"T_now={current_temperature}")
        self.check_rate(rate)
        self._write("RAMP 1,0,0")
        self._write(f"SETP 1,{current_temperature:.3f}")
        time.sleep(0.2)
        self._write(f"RAMP 1,1,{rate}")
        time.sleep(0.1)
        self._write(f"SETP 1,{setpoint}")
        time.sleep(0.1)
        self.set_heater_range(heater_range)

    def set_ramp_rate(self, rate):
        """Change ramp rate without touching heater range or setpoint."""
        self.check_rate(rate)
        self._write(f"RAMP 1,1,{rate}")

    def set_setpoint(self, setpoint):
        self._write(f"SETP 1,{setpoint}")

    # -- readings --

    def get_status(self, control_input="A", retries=2):
        """REL-1: retry transient VISA glitches so a single failed query
        at 3 a.m. does not abort an overnight run. Persistent failures
        still raise; the worker's _get_status_hardened() then enters the
        retry-forever reconnect (HARD-2).

        Also reads RDGST? <input> and HTRST? (no argument) and leaves them
        in last_reading_status / last_heater_status as (code, text).
        Returns (temperature K, sensor units, heater %) like the 350 version.
        """
        last_err = None
        for attempt in range(retries + 1):
            try:
                temp = float(self._query(f"KRDG? {control_input}"))
                resistance = float(self._query(f"SRDG? {control_input}"))
                htr_output = float(self._query("HTR?"))
                rd_code = int(float(self._query(f"RDGST? {control_input}")))
                ht_code = int(float(self._query("HTRST?")))
                names = [n for bit, n in self.RDGST_BITS if rd_code & bit]
                if rd_code and not names:
                    names = [f"unknown bit(s) {rd_code}"]
                self.last_reading_status = (rd_code, ", ".join(names))
                self.last_heater_status = (
                    ht_code, self.HEATER_ERRORS.get(ht_code, f"unknown code {ht_code}"))
                return temp, resistance, htr_output
            except Exception as e:
                last_err = e
                if attempt < retries:
                    print(f"get_status retry {attempt+1}: {e}")
                    try:
                        self.lakeshore.clear()   # VISA device clear
                    except Exception:
                        pass
                    time.sleep(0.5)
        raise last_err

    def get_heater_status(self):
        """HTRST? -> (code, text); 0 = no error."""
        code = int(float(self._query("HTRST?")))
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    # -- PID (printed 9-40): P, I, D each 0-1000 on a 340 --

    def set_pid(self, p, i, d):
        if not (0 <= p <= self.PID_MAX and 0 <= i <= self.PID_MAX
                and 0 <= d <= self.PID_MAX):
            raise ValueError("PID values must each be 0-1000 on a Model 340.")
        # NOTE (audit MIN-7): I=0 / D=0 switch that term off. Presets keep
        # I>0; do not set I=0 from the live panel unless you intend to
        # disable integral action (will produce a permanent offset).
        self._write(f"PID 1,{p},{i},{d}")

    def get_pid(self):
        parts = self._query("PID? 1").split(",")
        return float(parts[0]), float(parts[1]), float(parts[2])

    # -- stop --

    def _heater_off_verified(self, retries=3):
        """Send RANGE 0 (verified via RANGE? == 0) + RAMP 1,0,0 up to
        `retries` times. Returns True iff RANGE? confirmed 0."""
        if not self.lakeshore:
            return True
        confirmed = False
        for attempt in range(retries):
            try:
                self._write("RANGE 0")
                time.sleep(0.1)
                back = self.get_heater_range()
                try:
                    self._write("RAMP 1,0,0")
                except Exception as ramp_err:
                    print(f"RAMP 1,0,0 warning: {ramp_err}")
                if back == 0:
                    confirmed = True
                    break
                print(f"Heater-off attempt {attempt + 1} unconfirmed: "
                      f"RANGE? = {back}")
            except Exception as e:
                print(f"Heater-off attempt {attempt + 1} failed: {e}")
            time.sleep(0.5)
        if not confirmed:
            print("CRITICAL: Lake Shore 340 heater OFF UNCONFIRMED — "
                  "TURN OFF HEATER MANUALLY!")
        return confirmed

    def check_overtemp(self, temp):
        """Returns True and kills heater (3x verified) if temp >= HARD_TEMP_LIMIT_K."""
        if math.isfinite(temp) and temp >= self.HARD_TEMP_LIMIT_K:
            self.last_heater_off_confirmed = self._heater_off_verified(retries=3)
            return True
        return False

    def stop_ramp(self):
        """RANGE 0 (verified) + RAMP 1,0,0. Loop stays enabled."""
        if not self.lakeshore:
            self.last_heater_off_confirmed = True
            return True
        ok = self._heater_off_verified(retries=3)
        self.last_heater_off_confirmed = ok
        return ok

    def shutdown(self):
        if not self.lakeshore:
            return True
        confirmed = False
        try:
            confirmed = self.stop_ramp()
            self.lakeshore.close()
        except Exception as e:
            print(f"Lakeshore shutdown warning: {e}")
        finally:
            self.lakeshore = None
        return confirmed


# ============================================================
# BACKEND: Keysight E4980A
# ============================================================
E4980A_OVERLOAD_THRESHOLD = 9.0e37


class RowKeeper:
    """Appends text to data files. While a file cannot be opened (another
    program has it) its rows are kept in memory, in order, and written as soon
    as it is free. Never raises for a locked or missing file."""

    def __init__(self, log):
        self.log, self.waiting = log, {}         # path -> bytes not written yet

    def append(self, path, text, eol=os.linesep, encoding="utf-8"):
        data = self.waiting.pop(path, b"")
        was_locked = bool(data)
        data += text.replace("\n", eol).encode(encoding, "replace")
        try:
            self._save_bytes(path, data)
        except OSError as exc:
            self.waiting[path] = data
            if not was_locked:
                self.log(f"WARNING: cannot write {os.path.basename(path)} ({exc}). The run goes on; "
                         "its rows are kept and written as soon as the file is free.")
            return False
        if was_locked:
            self.log(f"{os.path.basename(path)} can be written again; no rows were lost.")
        return True

    @staticmethod
    def _save_bytes(path, data):
        with open(path, "ab", buffering=0) as fh:
            start = fh.seek(0, os.SEEK_END)
            try:
                view = memoryview(data)
                while view:
                    view = view[fh.write(view):]
            except OSError:
                fh.truncate(start)               # no half row, nothing twice
                raise
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass                             # written: do not write it again

    def finish(self):
        """At the end of a run: a file that is still locked gets a second file."""
        for path in list(self.waiting):
            data = self.waiting.pop(path)
            stem, ext = os.path.splitext(path)
            rescue = f"{stem}_RESCUED_{datetime.now():%Y%m%d_%H%M%S}{ext}"
            try:
                self._save_bytes(path, data)
                continue
            except OSError:
                pass
            try:
                self._save_bytes(rescue, data)
                self.log(f"WARNING: {os.path.basename(path)} is still locked. Its last rows are in "
                         f"{os.path.basename(rescue)}.")
            except OSError as exc:
                self.log(f"WARNING: the last rows of {os.path.basename(path)} could not be written: {exc}")


class LCR_Backend:
    DATA_HEADER = (
        "Frequency\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\ttheta\tchi\t"
        "R(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\tCp''\tCs''\tT_set(K)\tStatus"
    )

    def __init__(self):
        self.instrument = None
        self.params = {}
        self.has_opt001 = False
        self.rm = None
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"VISA init failed: {e}")

    def _check_errors(self, context=""):
        errors = []
        for _ in range(20):
            err = self.instrument.query(":SYST:ERR?").strip()
            if err.startswith("0,") or err.startswith("+0,"):
                break
            errors.append(err)
        if errors:
            raise RuntimeError(f"SCPI errors after {context}: {errors}")

    def safe_ramp_dc_bias(self, target_v, step=0.5, dwell=0.1):
        current_v = float(self.instrument.query(":BIAS:VOLT?"))
        if abs(target_v - current_v) < 0.01:
            return
        if step <= 0:
            self.instrument.write(f":BIAS:VOLT {target_v:.3f}")
            return
        direction = 1 if target_v > current_v else -1
        ramp_points = np.arange(current_v, target_v, direction * step)
        ramp_points = np.append(ramp_points, target_v)
        for v in ramp_points:
            self.instrument.write(f":BIAS:VOLT {v:.3f}")
            time.sleep(dwell)

    def initialize_instrument(self, p):
        print("\n--- [LCR] Initializing E4980A ---")
        self.params = p
        if not self.rm:
            raise ConnectionError("VISA Resource Manager unavailable.")
        inst = self.rm.open_resource(p["lcr_visa"])
        idn_verified = False
        try:
            inst.timeout = self.SETUP_TIMEOUT_MS
            inst.read_termination = "\n"
            inst.write_termination = "\n"
            self.instrument = inst

            idn = inst.query("*IDN?").strip()
            if "E4980" not in idn:
                raise ConnectionError(f"Not an E4980A: {idn}")
            idn_verified = True
            self.has_opt001 = "001" in inst.query("*OPT?")

            v_bias_max = min(2.0, 40.0 if self.has_opt001 else 2.0)
            v_ac_max = min(2.0, 20.0 if self.has_opt001 else 2.0)
            if abs(p["dc_bias"]) > v_bias_max:
                raise ValueError(f"|DC Bias| > {v_bias_max} V safety limit.")
            if not (0 < p["ac_bias"] <= v_ac_max):
                raise ValueError(f"AC level outside 0-{v_ac_max} Vrms limit.")

            inst.write("*RST; *CLS"); time.sleep(1.0)
            inst.write(":DISP:ENAB ON"); time.sleep(0.2)
            inst.write(":FUNC:IMP RX")
            inst.write(f":APER {p['aper']}")
            inst.write(":FUNC:IMP:RANG:AUTO ON"); time.sleep(0.2)
            inst.write(":FORM ASC")
            inst.write(":FUNC:SMON:VAC ON")
            inst.write(":FUNC:SMON:IAC ON")
            if self.has_opt001:
                inst.write(":FUNC:SMON:VDC OFF")
                inst.write(":FUNC:SMON:IDC OFF")
            time.sleep(0.2)
            inst.write(":AMPL:ALC ON" if p["alc_enabled"] else ":AMPL:ALC OFF")
            time.sleep(0.2)
            inst.write(f":CORR:LENG {p['cable_len']}")
            if p["corr_enabled"]:
                inst.write(":CORR:OPEN:STAT ON")
                inst.write(":CORR:SHOR:STAT ON")
            else:
                inst.write(":CORR:OPEN:STAT OFF")
                inst.write(":CORR:SHOR:STAT OFF")
            time.sleep(0.2)
            inst.write(f":VOLT {p['ac_bias']}"); time.sleep(0.5)
            inst.write(":TRIG:SOUR BUS")
            inst.write(":INIT:CONT ON"); time.sleep(0.2)

            if abs(p["dc_bias"]) < 1e-9:
                inst.write(":BIAS:VOLT 0")
                inst.write(":BIAS:STAT OFF")
            else:
                inst.write(":BIAS:VOLT 0")
                inst.write(":BIAS:STAT ON"); time.sleep(0.5)
                if self.has_opt001:
                    self.safe_ramp_dc_bias(p["dc_bias"])
                else:
                    if p["dc_bias"] not in (1.5, 2.0):
                        raise ValueError(
                            "Without Option 001, DC bias must be 0, 1.5 or 2 V."
                        )
                    inst.write(f":BIAS:VOLT {p['dc_bias']}")
                    time.sleep(1.0)

            self._check_errors("configuration")
            inst.timeout = self.MEAS_TIMEOUT_MS
            self._last_point_at = time.monotonic()
            print(f"  E4980A configured: {idn}")
        except Exception:
            if idn_verified:
                try:
                    inst.timeout = self.CLOSE_TIMEOUT_MS
                    inst.write(":BIAS:VOLT 0")
                    inst.write(":BIAS:STAT OFF")
                except Exception:
                    pass
            try:
                inst.close()
            except Exception:
                pass
            self.instrument = None
            raise

    def reconnect(self):
        """HARD-2: close and fully re-initialize from the stored params
        (restores RX mode, aperture, ALC, corrections and the DC-bias
        ramp even after an instrument power-cycle)."""
        try:
            self.close_instrument()
        except Exception:
            pass
        self.instrument = None
        self.initialize_instrument(self.params)

    # LCR-IDLE-1. Seconds without a point after which the mode is asked again;
    # after a failed point it is always asked.
    RECHECK_IDLE_S = 10.0
    _last_point_at = None
    # T is not watched during these commands, so only the points wait long.
    SETUP_TIMEOUT_MS = 15000
    MEAS_TIMEOUT_MS = 60000
    CLOSE_TIMEOUT_MS = 3000

    def _check_after_wait(self):
        """The meter sits unused while a setpoint is reached, or was silent for a
        moment. If it was switched off and on, or changed by hand, :FETC? still
        answers, but with Cp-D numbers that would be saved as R and X. The error
        makes the run set the meter up again."""
        last = self._last_point_at
        if last is None or time.monotonic() - last < self.RECHECK_IDLE_S:
            return
        mode = str(self.instrument.query(":FUNC:IMP?")).strip().upper()
        if mode != "RX":
            raise ConnectionError(f"the E4980A is in {mode or 'an unknown'} mode, not RX "
                                  "(switched off and on, or changed by hand?)")

    def perform_measurement(self, freq, delay):
        if not self.instrument:
            raise ConnectionError("Instrument not connected.")
        self._check_after_wait()
        self._last_point_at = -math.inf          # stays so if this point fails
        self.instrument.write(f":FREQ {freq}")
        time.sleep(delay)
        if delay >= self.RECHECK_IDLE_S:
            self._check_after_wait()
        self.instrument.write(":TRIG:IMM")
        # MIN-6: block until the triggered measurement is actually complete
        # before fetching. *OPC? returns "1" when the prior command finishes.
        self.instrument.query("*OPC?")
        vals = self.instrument.query_ascii_values(":FETC?")
        if len(vals) < 3:        # always R, X, status (User's Guide p. 264)
            raise ValueError(f"incomplete :FETC? reply {vals!r}")
        R, X, status = vals[0], vals[1], int(vals[2])
        self._last_point_at = time.monotonic()
        return R, X, status

    def close_instrument(self):
        print("--- [LCR] Closing ---")
        inst = self.instrument
        if not inst:
            return
        try:
            inst.timeout = self.CLOSE_TIMEOUT_MS
        except Exception:
            pass
        ramped = False
        if self.has_opt001:
            try:
                self.safe_ramp_dc_bias(0.0)
                ramped = True
            except Exception as e:
                print(f"  LCR bias ramp to 0 warning: {e}")
        if not ramped:
            try:
                inst.write(":BIAS:VOLT 0")
                time.sleep(0.5)
            except Exception as e:
                print(f"  LCR :BIAS:VOLT 0 warning: {e}")
        try:
            inst.write(":BIAS:STAT OFF")
        except Exception as e:
            print(f"  LCR :BIAS:STAT OFF warning: {e}")
        try:
            inst.write(":DISP:PAGE MEAS")
            time.sleep(0.2)
        except Exception as e:
            print(f"  LCR display page warning: {e}")
        try:
            inst.close()
        except Exception as e:
            print(f"  LCR close warning: {e}")
        finally:
            self.instrument = None


# ============================================================
# FRONTEND: Combined GUI
# ============================================================
class CombinedGUI:
    PROGRAM_VERSION = "1.7-Combined"  # unattended hardening (HARD-1..4)

    # HARD-1: SetThreadExecutionState flags (Windows keep-awake)
    ES_CONTINUOUS      = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    LEFT_PANEL_WIDTH = 480  # default sash position so the left panel starts fully visible

    # --- FRZ-1 / FRZ-2 / FRZ-4 tuning knobs ---
    REDRAW_MS = 750           # plot redraw interval (ms). One redraw per tick.
    MAX_PLOT_POINTS = 4000    # displayed points per series before decimation
    MAX_MSGS_PER_CYCLE = 300  # gui_queue messages processed per 50 ms tick

    # Theme
    CLR_BG_DARK = "#B8A392"
    CLR_HEADER = "#E5DCD3"
    CLR_FG_LIGHT = "#2C2825"
    CLR_FRAME_BG = "#E5DCD3"
    CLR_INPUT_BG = "#F4EFEA"
    CLR_TEXT_DARK = "#1A1A1A"
    CLR_ACCENT_GREEN = "#8AB845"
    CLR_ACCENT_RED = "#BA6B5E"
    CLR_ACCENT_GOLD = "#B68B6E"
    CLR_STABLE_WAIT = "#D4A373"
    CLR_CONSOLE_BG = "#E5DCD3"
    CLR_GRAPH_BG = "#F4EFEA"
    CLR_MEAS = "#2A6B3A"
    FONT_BASE = ("Segoe UI", 10)
    FONT_TITLE = ("Segoe UI", 12, "bold")
    FONT_CONSOLE = ("Consolas", 9)

    # Dynamic PID presets (§3b)
    # PID-2: the Lake Shore integral term scales with BOTH P and I, and the LN2
    # probe can only cool passively — so below 100 K windup must stay
    # tiny or an overshoot never recovers. Keep I > 0 (I=0 disables
    # integral action entirely -> permanent offset; see MIN-7).
    PID_ULTRA = (0.2, 1.0, 0)     # below 100 K — anti-windup
    PID_SLOW = (0.5, 4.0, 0)      # manual use; winds up below 100 K
    PID_MEDIUM = (20.0, 15.0, 0)  # 100 K and above

    # ADV-2: approach-mode selector -> stabilizer argument
    APPROACH_MODES = {
        "Two-stage (default)": None,
        "Always from below": "below",
        "Always from above": "above",
    }

    LOGO_FILE_PATH = _pica_logo_path()

    def __init__(self, root):
        self.root = root
        self.root.title(
            f"Combined T-Control + Freq Sweep v{self.PROGRAM_VERSION}"
        )
        self.root.geometry("1700x950")
        self.root.minsize(1400, 850)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.ls_backend = Lakeshore_Backend()
        self.lcr_backend = LCR_Backend()

        self.is_running = False
        self.worker_thread = None

        # Two-way queues (fix #1, #3)
        self.cmd_queue = queue.Queue()   # GUI -> worker
        self.gui_queue = queue.Queue()   # worker -> GUI

        atexit.register(self._atexit_shutdown)

        self.logo_image = None
        self.save_dir = ""

        # Frequency array (unchanged: 40 Hz to 2 MHz)
        self.sweep_frequencies = np.concatenate([
            np.arange(40, 1000, 10),
            np.arange(1000, 10000, 100),
            np.arange(10000, 100000, 1000),
            np.arange(100000, 1000000, 10000),
            np.arange(1000000, 2000001, 100000),
        ])

        # Plot data — main thread only (fix #1; CRIT-2 adds plot_heater)
        self.plot_t = []
        self.plot_temp = []
        self.plot_target = []
        self.plot_heater = []   # CRIT-2: GUI-owned heater % series
        self.meas_t = []
        self.meas_temp = []
        self.scan_f = []
        self.scan_cp = []
        self.scan_g = []

        # FRZ-1: dirty flags — redraw happens only in _redraw_tick
        self._temp_plot_dirty = False
        self._freq_plot_dirty = False
        self._pending_progress = None

        # Model 340 per-poll status (worker-side): HTRST? and RDGST? are
        # logged once on every change; a bad RDGST? sample never counts
        # towards stabilization.
        self._last_htr_error = 0
        self._last_rdgst = 0
        self._last_sample_valid = True

        # ADV-3/5: pause/skip + tolerance-band state
        self._paused = False           # worker-only write
        self._skip_requested = False   # worker-only write
        self._current_rate = 0.0       # ramp rate for the CSV Phase column
        self._current_target = None    # setpoint being worked on (for caps)
        self._band_params = None       # (target, tol) of current setpoint
        self._band_dirty = False
        self.band_patch = None

        # Y-scale mode: 'auto' uses decade-snapped log when the data
        # spans >= 1 decade and linear otherwise; 'log'/'linear' force it.
        self.y_scale_var = tk.StringVar(value="auto")
        self._decade_ylims = {}

        # UI-4: scan label state — ("measuring"|"done", T_set) or None.
        # Rendered as the Cp axis title by _redraw_tick.
        self._scan_info = None

        # REL-2: worker-side phase marker (worker thread only writes it;
        # used to defer live ramp-rate updates during final approach)
        self._worker_phase = None

        # PID presets for the live PID panel
        self.PID_PRESETS = {
            "Ultra-slow (P=0.2, I=1, D=0)": self.PID_ULTRA,
            "Slow (P=0.5, I=4, D=0)": self.PID_SLOW,
            "Medium (P=20, I=15, D=0)": self.PID_MEDIUM,
            "Fast (P=50, I=20, D=0)": (50.0, 20.0, 0),
        }

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        # FRZ-1: single periodic redraw loop — runs for the app lifetime
        self.root.after(self.REDRAW_MS, self._redraw_tick)
        self.log("Combined GUI v1.4 initialized. 40 Hz – 2 MHz sweep, "
                 "340 K kill switch active.")
        self.log("Stabilization: two-stage approach + rolling-window "
                 "(tolerance AND drift) criterion.")
        self.log("Lake Shore Model 340 backend: Loop 1 enabled by CSET at "
                 "start, Manual PID, CLIMIT? checked, RANGE n verified, "
                 "setpoint pinned before every ramp, no reset command.")
        self.log("Ramp: adaptive or fixed (radio buttons); the low-T cap "
                 "table clamps EVERY rate incl. fixed + approach "
                 "(defaults: <77 K: 0.3, <100 K: 0.5, else 5 K/min). "
                 "Pause/Skip + soft Max-Temp limit available.")

    # ------------------------------------------------------------
    # Styling
    # ------------------------------------------------------------
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure("TFrame", background=self.CLR_BG_DARK)
        style.configure("TPanedWindow", background=self.CLR_BG_DARK)
        style.configure("TLabel", background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT)
        style.configure("Header.TLabel", background=self.CLR_HEADER)
        style.configure("TButton", font=self.FONT_BASE, padding=(8, 6),
                        foreground=self.CLR_TEXT_DARK, background=self.CLR_HEADER,
                        borderwidth=0, focusthickness=0, focuscolor="none")
        style.map("TButton",
                  background=[("active", self.CLR_ACCENT_GOLD),
                              ("hover", self.CLR_ACCENT_GOLD)])
        style.configure("Start.TButton", background=self.CLR_ACCENT_GREEN)
        style.configure("Stop.TButton", background=self.CLR_ACCENT_RED,
                        foreground=self.CLR_FRAME_BG)
        style.configure("TLabelframe", background=self.CLR_FRAME_BG,
                        bordercolor="#BA6B5E")
        style.configure("TLabelframe.Label", background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        style.configure("TEntry", fieldbackground=self.CLR_GRAPH_BG,
                        foreground=self.CLR_TEXT_DARK)
        style.configure("TCheckbutton", background=self.CLR_FRAME_BG)
        style.configure("TRadiobutton", background=self.CLR_FRAME_BG)
        style.configure("TNotebook", background=self.CLR_BG_DARK)
        style.configure("TNotebook.Tab", padding=(12, 6))
        mpl.rcParams.update({
            "font.family": "Segoe UI",
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.labelsize": 11,
            "figure.facecolor": self.CLR_GRAPH_BG,
        })

        # Prevent mousewheel scroll bleed from accidentally changing dropdown/spinbox values
        for _cls in ("TCombobox", "TSpinbox"):
            for _seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.root.unbind_class(_cls, _seq)

    # ------------------------------------------------------------
    # Widget construction
    # ------------------------------------------------------------
    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side="top", fill="x")
        ttk.Label(header, text="Combined T-Control + Dielectric Spectroscopy",
                  style="Header.TLabel",
                  font=("Segoe UI", 14, "bold", "italic"),
                  foreground=self.CLR_ACCENT_GOLD
                  ).pack(side="left", padx=20, pady=10)
        ttk.Button(header, text="📈", command=launch_plotter_utility,
                   width=3).pack(side="right", padx=10, pady=5)
        ttk.Button(header, text="📟", command=launch_gpib_scanner,
                   width=3).pack(side="right", padx=(0, 5), pady=5)
        _vs_icon, _vs_style = '\u26A1', 'TButton'
        try:
            from tkinter import font as _tkfont
            if "Segoe MDL2 Assets" in _tkfont.families():
                ttk.Style().configure('VisaScanner.TButton', font=('Segoe MDL2 Assets', 11))
                _vs_icon, _vs_style = '\uE950', 'VisaScanner.TButton'
        except Exception:
            pass
        self.btn_visa_scanner = ttk.Button(
            header, text=_vs_icon, style=_vs_style,
            command=lambda: launch_visa_scanner(needed=('Keysight E4980A', 'Lakeshore 340'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        self.main_pane = ttk.PanedWindow(self.root, orient="horizontal")
        self.main_pane.pack(fill="both", expand=True, padx=10, pady=10)

        # FIX: pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left.pack_propagate(False)
        self.main_pane.add(left, weight=0)
        right = ttk.Frame(self.main_pane)
        self.main_pane.add(right, weight=1)

        self._populate_left(left)
        self._populate_right(right)

        # sashpos() has no effect until the PanedWindow is actually mapped and
        # laid out — an early call fails SILENTLY. So we (a) wait for the
        # window to be drawn, (b) measure the real required width of the
        # left-panel content instead of guessing, and (c) retry until the
        # sash position verifiably sticks.
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()  # force geometry to be computed

            # Measure the actual content width: inner scrollable frame +
            # vertical scrollbar + a little breathing room. Falls back to
            # LEFT_PANEL_WIDTH if measurement isn't ready yet.
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            if content_w > 1:
                target = content_w + 30  # scrollbar (~15px) + padding
            else:
                target = self.LEFT_PANEL_WIDTH

            self.main_pane.sashpos(0, target)

            # Verify it stuck; if not (widget not mapped yet), retry.
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))

    def _populate_left(self, panel):
        canvas = tk.Canvas(panel, bg=self.CLR_BG_DARK, highlightthickness=0)
        sb = ttk.Scrollbar(panel, orient="vertical", command=canvas.yview)
        sf = ttk.Frame(canvas)
        sf.bind("<Configure>",
                lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=sf, anchor="nw")
        canvas.configure(yscrollcommand=sb.set)

        # Keep the inner frame exactly as wide as the canvas viewport, so
        # widgets are never clipped on the right edge (they reflow instead),
        # and remember the frame so the sash logic can measure its true width.
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = sf

        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        sf.grid_columnconfigure(0, weight=1)
        sf.grid_rowconfigure(7, weight=1)

        self._create_info_panel(sf, 0)
        self._create_sequence_panel(sf, 1)
        self._create_stability_panel(sf, 2)
        self._create_ramp_panel(sf, 3)
        self._create_safety_panel(sf, 4)
        self._create_lcr_settings_panel(sf, 5)
        self._create_pid_panel(sf, 6)
        self._create_console_panel(sf, 7)

    def _create_info_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Information")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure(1, weight=1)
        LOGO = 80
        lc = tk.Canvas(frame, width=LOGO, height=LOGO,
                       bg=self.CLR_FRAME_BG, highlightthickness=0)
        lc.grid(row=0, column=0, rowspan=2, padx=10, pady=10)
        try:
            if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
                img = Image.open(self.LOGO_FILE_PATH).resize(
                    (LOGO, LOGO), RESAMPLE_FILTER)
                self.logo_image = ImageTk.PhotoImage(img)
                lc.create_image(LOGO/2, LOGO/2, image=self.logo_image)
        except Exception:
            pass
        f = ("Segoe UI", 12, "bold")
        ttk.Label(frame, text="UGC-DAE Consortium for Scientific Research",
                  font=f, background=self.CLR_FRAME_BG
                  ).grid(row=0, column=1, padx=5, pady=(12, 0), sticky="sw")
        ttk.Label(frame, text="Mumbai Centre", font=f,
                  background=self.CLR_FRAME_BG
                  ).grid(row=1, column=1, padx=5, sticky="nw")

    def _create_sequence_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Temperature Sequence Builder")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(4):
            frame.grid_columnconfigure(i, weight=1)

        lf = ttk.Frame(frame)
        lf.grid(row=0, column=0, columnspan=4, sticky="nsew", padx=10, pady=5)
        sb = ttk.Scrollbar(lf, orient="vertical")
        self.listbox = tk.Listbox(lf, height=6, selectmode=tk.EXTENDED,
                                  font=self.FONT_BASE, bg=self.CLR_INPUT_BG,
                                  fg=self.CLR_TEXT_DARK, yscrollcommand=sb.set)
        sb.config(command=self.listbox.yview)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        ttk.Label(frame, text="Start(K):").grid(row=1, column=0, sticky="e", padx=2)
        self.entry_start = ttk.Entry(frame, width=6); self.entry_start.grid(row=1, column=1, sticky="w", padx=2)
        ttk.Label(frame, text="End(K):").grid(row=1, column=2, sticky="e", padx=2)
        self.entry_end = ttk.Entry(frame, width=6); self.entry_end.grid(row=1, column=3, sticky="w", padx=2)
        ttk.Label(frame, text="Step(K):").grid(row=2, column=0, sticky="e", padx=2)
        self.entry_step = ttk.Entry(frame, width=6); self.entry_step.grid(row=2, column=1, sticky="w", padx=2)
        ttk.Button(frame, text="Generate Steps",
                   command=self._generate_steps).grid(row=2, column=2, columnspan=2, sticky="ew", padx=5, pady=2)

        ttk.Separator(frame, orient="horizontal").grid(row=3, column=0, columnspan=4, sticky="ew", pady=5, padx=10)

        ttk.Label(frame, text="Order:").grid(row=4, column=0, sticky="e", padx=2)
        self.sort_var = tk.StringVar(value="Ascending")
        sc = ttk.Combobox(frame, textvariable=self.sort_var,
                          values=["Ascending", "Descending"], state="readonly", width=10)
        sc.grid(row=4, column=1, sticky="w", padx=2)
        sc.bind("<<ComboboxSelected>>", lambda e: self._sort_listbox())

        ttk.Label(frame, text="Manual(K):").grid(row=5, column=0, sticky="e", padx=2, pady=5)
        self.entry_manual = ttk.Entry(frame, width=6)
        self.entry_manual.grid(row=5, column=1, sticky="w", padx=2, pady=5)
        ttk.Button(frame, text="Add", command=self._add_manual_step).grid(row=5, column=2, sticky="ew", padx=2, pady=5)
        ttk.Button(frame, text="Remove", command=self._remove_step).grid(row=5, column=3, sticky="ew", padx=2, pady=5)
        ttk.Button(frame, text="Clear All", command=self._clear_listbox).grid(row=6, column=0, columnspan=4, sticky="ew", padx=10, pady=(0, 5))

    def _create_stability_panel(self, parent, row):
        """When do we call the temperature stable (STB-2/3)."""
        frame = ttk.LabelFrame(parent, text="Stabilization Criteria")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in (1, 4) else 0)
        self.entries = {}
        self._create_grid_entry(frame, "Tolerance (±K):", "tol", "0.5", 0, 0)
        self._create_grid_entry(frame, "Window (s):", "soak", "120", 0, 3)
        self._create_grid_entry(frame, "Drift Lim (K/min):", "drift", "0.10", 1, 0)
        self._create_grid_entry(frame, "Timeout (min, 0=off):",
                                "stab_timeout", "90", 1, 3)
        self._create_grid_entry(frame, "Poll Delay (s):", "delay", "1", 2, 0)

        # MAJ-4: push unlocked values to the worker mid-run.
        ttk.Button(frame, text="Apply Live Updates",
                   command=self._send_live_updates
                   ).grid(row=3, column=0, columnspan=6, sticky="ew",
                          padx=10, pady=(2, 6))

    def _create_ramp_panel(self, parent, row):
        """How we travel to a setpoint: rate source + final approach.
        Exactly ONE rate source (adaptive or fixed) is active; the other
        group is greyed out so it is always obvious which rate wins."""
        frame = ttk.LabelFrame(parent, text="Temperature Ramp")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in (1, 4) else 0)

        self.ramp_mode_var = tk.StringVar(value="adaptive")
        self.rb_adaptive = ttk.Radiobutton(
            frame, text="Adaptive rate (recommended)",
            variable=self.ramp_mode_var, value="adaptive",
            command=self._on_ramp_mode_changed)
        self.rb_adaptive.grid(row=0, column=0, columnspan=3, sticky="w",
                              padx=10, pady=(5, 2))
        self.rb_fixed = ttk.Radiobutton(
            frame, text="Fixed rate", variable=self.ramp_mode_var,
            value="fixed", command=self._on_ramp_mode_changed)
        self.rb_fixed.grid(row=0, column=3, columnspan=3, sticky="w",
                           padx=10, pady=(5, 2))

        self._create_grid_entry(frame, "Step Factor:", "step_factor", "0.2", 1, 0)
        self._create_grid_entry(frame, "First-Step x:", "first_factor", "0.5", 1, 3)
        self._create_grid_entry(frame, "Min Rate (K/min):", "min_rate", "0.1", 2, 0)
        self._create_grid_entry(frame, "Max Rate (K/min):", "max_rate", "5.0", 2, 3)
        self._create_grid_entry(frame, "Fixed Rate (K/min):", "rate", "2.0", 3, 0)

        ttk.Label(frame, text="Low-T caps — all modes (K:K/min):").grid(
            row=4, column=0, columnspan=2, sticky="w", padx=10, pady=(5, 2))
        self.ramp_table_var = tk.StringVar(value="77:0.3, 100:0.5, else:5")
        self.ramp_table_entry = ttk.Entry(frame, textvariable=self.ramp_table_var,
                                          font=self.FONT_BASE)
        self.ramp_table_entry.grid(row=4, column=2, columnspan=4, sticky="ew",
                                   padx=(2, 10), pady=(5, 2))
        ttk.Label(frame,
                  text="Hard ceiling on EVERY rate sent (adaptive, fixed and "
                       "approach). e.g. below 77 K max 0.3 K/min.",
                  font=("Segoe UI", 8, "italic")
                  ).grid(row=5, column=0, columnspan=6, sticky="w",
                         padx=10, pady=(0, 5))

        ttk.Separator(frame, orient="horizontal").grid(
            row=6, column=0, columnspan=6, sticky="ew", padx=10, pady=4)

        self._create_grid_entry(frame, "Approach Band (K):", "app_band", "3.0", 7, 0)
        self._create_grid_entry(frame, "Approach Rate (K/min):", "app_rate", "2.0", 7, 3)
        ttk.Label(frame, text="Approach Mode:").grid(row=8, column=0,
                                                     sticky="w", padx=10, pady=5)
        self.approach_var = tk.StringVar(value="Two-stage (default)")
        self.approach_cb = ttk.Combobox(frame, textvariable=self.approach_var,
                                        values=list(self.APPROACH_MODES.keys()),
                                        state="readonly", width=16)
        self.approach_cb.grid(row=8, column=1, columnspan=4,
                              sticky="ew", padx=5, pady=5)

        self._on_ramp_mode_changed()

    # Rate-source groups for greying (only the active source is editable)
    ADAPTIVE_KEYS = ("step_factor", "first_factor", "min_rate", "max_rate")
    FIXED_KEYS = ("rate",)

    def _on_ramp_mode_changed(self):
        adaptive = self.ramp_mode_var.get() == "adaptive"
        for key in self.ADAPTIVE_KEYS:
            self._set_entry_enabled(key, adaptive)
        for key in self.FIXED_KEYS:
            self._set_entry_enabled(key, not adaptive)

    def _set_entry_enabled(self, key, enabled):
        w = self.entries.get(key)
        if not w:
            return
        if enabled and not w["locked"]:
            w["entry"].config(state="normal")
        else:
            w["entry"].config(state="disabled")

    def _create_safety_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Instrument & Safety")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in (1, 4) else 0)

        # ADV-4: soft max-temp limit (hardcoded 340 K remains the backstop)
        self._create_grid_entry(frame, "Max Temp (K):", "max_temp", "320", 0, 0)
        ttk.Label(frame, text="Heater Range:").grid(row=0, column=3,
                                                    sticky="w", padx=10, pady=5)
        self.heater_range_var = tk.StringVar(value="5 (Max)")
        self.heater_cb = ttk.Combobox(
            frame, textvariable=self.heater_range_var,
            values=["0 (Off)", "1", "2", "3", "4", "5 (Max)"],
            state="readonly", width=8)
        self.heater_cb.grid(row=0, column=4, columnspan=2, sticky="ew", padx=5)
        self.heater_cb.bind("<<ComboboxSelected>>", self._on_heater_range_changed)

        self.var_auto_pid = tk.BooleanVar(value=True)
        ttk.Checkbutton(frame,
                        text="Auto PID per setpoint (Ultra-slow <100 K, Medium ≥100 K)",
                        variable=self.var_auto_pid
                        ).grid(row=1, column=0, columnspan=6, sticky="w",
                               padx=10, pady=2)

        ttk.Label(frame, text="LS VISA:").grid(row=2, column=0, sticky="w",
                                               padx=10, pady=5)
        self.ls_cb = ttk.Combobox(frame, state="readonly", width=18)
        self.ls_cb.grid(row=2, column=1, columnspan=3, sticky="ew", padx=5)
        # Model 340: control/sensor input A or B (C, D only with the 3462
        # option card). The 350 version fixed input A.
        ttk.Label(frame, text="Input:").grid(row=2, column=4, sticky="e",
                                             padx=(10, 2), pady=5)
        self.sensor_var = tk.StringVar(value="A")
        self.sensor_cb = ttk.Combobox(frame, textvariable=self.sensor_var,
                                      values=["A", "B", "C", "D"],
                                      state="readonly", width=3)
        self.sensor_cb.grid(row=2, column=5, sticky="w", padx=(0, 5))

    def _create_lcr_settings_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="E4980A LCR Settings")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(4):
            frame.grid_columnconfigure(i, weight=1)
        self.lcr_entries = {}

        # LCR-1 Layout Fix: Restructured grid to strictly avoid overlaps.
        # Row 0: Sample Name (spanning all columns)
        self._add_lcr_entry(frame, "Sample Name:", "sample_name", 0, 0, 3, "Sample")

        # Row 1: AC Bias and DC Bias
        self._add_lcr_entry(frame, "AC Bias (V):", "ac_bias", 1, 0, 1, "1.0")
        self._add_lcr_entry(frame, "DC Bias (V):", "dc_bias", 1, 2, 1, "0.0")

        # Row 2: Freq Delay and Aperture
        self._add_lcr_entry(frame, "Freq Delay (s):", "delay", 2, 0, 1, "0.2")
        ttk.Label(frame, text="Aperture:").grid(row=2, column=2, sticky="w", padx=5, pady=2)
        self.aper_cb = ttk.Combobox(frame, values=["SHOR", "MED", "LONG"], state="readonly", width=8)
        self.aper_cb.set("MED")  # LCR-1 Enforced default MED
        self.aper_cb.grid(row=2, column=3, sticky="w", padx=5, pady=2)

        # Row 3: Cable and LCR VISA
        ttk.Label(frame, text="Cable (m):").grid(row=3, column=0, sticky="w", padx=5, pady=2)
        self.cable_cb = ttk.Combobox(frame, values=["0", "1", "2", "4"], state="readonly", width=4)
        self.cable_cb.set("1")
        self.cable_cb.grid(row=3, column=1, sticky="w", padx=5, pady=2)
        ttk.Label(frame, text="LCR VISA:").grid(row=3, column=2, sticky="w", padx=5, pady=2)
        self.lcr_cb = ttk.Combobox(frame, state="readonly", width=28)
        self.lcr_cb.grid(row=3, column=3, sticky="ew", padx=5, pady=2)

        # Row 4: ALC and Open/Short Corr Defaults checked
        self.var_alc = tk.BooleanVar(value=True)
        self.var_corr = tk.BooleanVar(value=True)
        ttk.Checkbutton(frame, text="ALC", variable=self.var_alc).grid(row=4, column=0, columnspan=2, sticky="w", padx=5, pady=2)
        ttk.Checkbutton(frame, text="Open/Short Corr", variable=self.var_corr).grid(row=4, column=2, columnspan=2, sticky="w", padx=5, pady=2)

        # Row 5: Start/Stop/Scan Buttons
        bf = ttk.Frame(frame); bf.grid(row=5, column=0, columnspan=4, sticky="ew", pady=5, padx=5)
        bf.grid_columnconfigure((0, 1, 2), weight=1)
        self.start_button = ttk.Button(bf, text="Start Sequence", style="Start.TButton", command=self.start_sequence)
        self.start_button.grid(row=0, column=0, sticky="ew", padx=2)
        self.stop_button = ttk.Button(bf, text="Stop All", style="Stop.TButton", state="disabled", command=self.stop_sequence)
        self.stop_button.grid(row=0, column=1, sticky="ew", padx=2)
        ttk.Button(bf, text="Scan VISA", command=self._scan_for_visa).grid(row=0, column=2, sticky="ew", padx=2)
        # ADV-3: pause/resume + skip step
        self.pause_button = ttk.Button(bf, text="Pause", state="disabled",
                                       command=self._toggle_pause)
        self.pause_button.grid(row=1, column=0, sticky="ew", padx=2, pady=(4, 0))
        self.skip_button = ttk.Button(bf, text="Skip Step", state="disabled",
                                      command=self._skip_step)
        self.skip_button.grid(row=1, column=1, sticky="ew", padx=2, pady=(4, 0))

        # Row 6: Browse Save Button
        ttk.Button(frame, text="Browse Save…", command=self._browse_save).grid(row=6, column=0, columnspan=4, sticky="ew", padx=5, pady=(0, 5))

        # Row 7: Save Directory Label
        self.save_dir_lbl = ttk.Label(frame, text="Save dir: (not set)", foreground=self.CLR_ACCENT_GOLD)
        self.save_dir_lbl.grid(row=7, column=0, columnspan=4, sticky="w", padx=5)

    def _create_pid_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Live PID Tuning (Loop 1, 0-1000 each)")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure(1, weight=1)
        ttk.Label(frame, text="Preset:").grid(row=0, column=0, sticky="w", padx=10, pady=5)
        self.pid_preset_var = tk.StringVar()
        cb = ttk.Combobox(frame, textvariable=self.pid_preset_var,
                          values=list(self.PID_PRESETS.keys()) + ["Custom"], state="readonly")
        cb.grid(row=0, column=1, sticky="ew", padx=10, pady=5)
        cb.bind("<<ComboboxSelected>>", self._on_pid_preset_change)
        self.pid_p_entry = self._mk_entry(frame, "P:", "50.0", 1, 0)
        self.pid_i_entry = self._mk_entry(frame, "I:", "30.0", 1, 2)
        self.pid_d_entry = self._mk_entry(frame, "D:", "0.0", 2, 0)
        bf = ttk.Frame(frame); bf.grid(row=3, column=0, columnspan=6, sticky="ew", pady=5)
        bf.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(bf, text="Send PID", command=self._send_pid).grid(row=0, column=0, sticky="ew", padx=5)
        ttk.Button(bf, text="Read PID", command=self._read_pid).grid(row=0, column=1, sticky="ew", padx=5)

    def _mk_entry(self, parent, label, default, r, c):
        ttk.Label(parent, text=label).grid(row=r, column=c, sticky="w", padx=(10, 2), pady=2)
        e = ttk.Entry(parent, width=10); e.grid(row=r, column=c+1, sticky="ew", padx=2, pady=2)
        e.insert(0, default); return e

    def _create_console_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Console Log")
        frame.grid(row=row, column=0, sticky="nsew", pady=5, padx=5)
        frame.grid_rowconfigure(0, weight=1); frame.grid_columnconfigure(0, weight=1)
        self.console = scrolledtext.ScrolledText(frame, state="disabled",
                                                 bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG_LIGHT,
                                                 font=self.FONT_CONSOLE, wrap="word", borderwidth=0)
        self.console.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)

    def _populate_right(self, panel):
        panel.grid_rowconfigure(1, weight=1); panel.grid_columnconfigure(0, weight=1)

        sf = ttk.Frame(panel); sf.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        sf.grid_columnconfigure(0, weight=1)
        self.lbl_status = tk.Label(sf, text="READY TO START", font=("Segoe UI", 16, "bold"),
                                   bg=self.CLR_FRAME_BG, fg=self.CLR_TEXT_DARK, pady=8)
        self.lbl_status.grid(row=0, column=0, sticky="ew")
        self.progress = ttk.Progressbar(sf, orient="horizontal", mode="determinate")
        self.progress.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 5))

        # UI-3: single 2x2 plot grid — all plots visible at once, no tabs
        plot_frame = ttk.Frame(panel)
        plot_frame.grid(row=1, column=0, sticky="nsew")
        self._build_plots(plot_frame)

    def _build_plots(self, parent):
        """UI-3: one figure, 2x2 grid. Left column: Temperature and
        Heater % vs time (shared x). Right column: Cp and G vs
        frequency (shared log x)."""
        self.fig = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG)
        self.ax_temp = self.fig.add_subplot(221)
        self.ax_heater = self.fig.add_subplot(223, sharex=self.ax_temp)
        self.ax_cp = self.fig.add_subplot(222)
        self.ax_g = self.fig.add_subplot(224, sharex=self.ax_cp)

        self.line_target, = self.ax_temp.plot([], [], color=self.CLR_ACCENT_GREEN, ls="--", label="Target")
        self.line_temp, = self.ax_temp.plot([], [], color=self.CLR_ACCENT_RED, marker="o", ms=3, ls="-", label="Temp")
        self.scat_meas, = self.ax_temp.plot([], [], ls="", marker="o", ms=5, color=self.CLR_MEAS, label="Measuring (flag=1)")
        self.ax_temp.set_ylabel("Temperature (K)"); self.ax_temp.grid(True, ls="--", alpha=0.6)
        self.ax_temp.legend(loc="best", frameon=True, facecolor=self.CLR_GRAPH_BG)
        self.ax_temp.tick_params(axis="x", which="both", bottom=False, labelbottom=False)

        self.line_heater, = self.ax_heater.plot([], [], color=self.CLR_ACCENT_GOLD, marker=".", ms=3, ls="-")
        self.ax_heater.set_xlabel("Time (s)"); self.ax_heater.set_ylabel("Heater (%)")
        self.ax_heater.grid(True, ls="--", alpha=0.6)

        self.line_cp, = self.ax_cp.plot([], [], color="#C00000", marker="o", ms=3, ls="-")
        self.ax_cp.set_ylabel("Cp (F)"); self.ax_cp.set_xscale("log")
        self.ax_cp.grid(True, ls="--", alpha=0.7)
        self.ax_cp.tick_params(axis="x", which="both", labelbottom=False)
        self.line_g, = self.ax_g.plot([], [], color=self.CLR_MEAS, marker="s", ms=3, ls="-")
        self.ax_g.set_xlabel("Frequency (Hz)"); self.ax_g.set_ylabel("G (S)")
        self.ax_g.set_xscale("log"); self.ax_g.grid(True, ls="--", alpha=0.7)

        # top leaves room for the UI-4 scan-temperature title on ax_cp
        self.fig.subplots_adjust(left=0.09, right=0.98, top=0.93,
                                 bottom=0.08, hspace=0.15, wspace=0.28)

        scale_bar = ttk.Frame(parent)
        scale_bar.pack(side="top", anchor="w", padx=5, pady=(5, 0))
        ttk.Label(scale_bar, text="Y scale:").pack(side="left")
        for text, val in (("Auto", "auto"), ("Log", "log"),
                          ("Linear", "linear")):
            ttk.Radiobutton(scale_bar, text=text, value=val,
                            variable=self.y_scale_var,
                            command=self._on_y_scale_change).pack(
                side="left", padx=(8, 0))
        # FRZ-5: pack toolbar BEFORE canvas so it stays visible at the bottom
        self.canvas_plots = FigureCanvasTkAgg(self.fig, parent)
        tb = NavigationToolbar2Tk(self.canvas_plots, parent, pack_toolbar=False)
        tb.update()
        tb.pack(side="bottom", fill="x")
        self.canvas_plots.get_tk_widget().pack(fill="both", expand=True)

    def _on_y_scale_change(self):
        """Re-snap decade limits when the Y-scale mode changes.
        FRZ-1: never draws directly — just marks the plot dirty and lets
        the throttled _redraw_tick do the drawing."""
        self._decade_ylims.clear()
        self._freq_plot_dirty = True

    def _apply_y_scale(self, ax, values, key):
        """Adaptive Y-scale driven by self.y_scale_var ('auto'|'log'|'linear').

        log:    LabVIEW-style decade autoscale — snap y-limits to
                [10^floor(log10(min_pos)), 10^ceil(log10(max_pos))],
                expand only (cached in self._decade_ylims[key]) so the
                scale never jitters per point.
        linear: plain relim/autoscale_view.
        auto:   log when the positive data spans >= 1 decade, else
                linear, so narrow-span data is not squashed onto a
                single decade band. Data only accumulates during a
                sweep, so the span is monotone and auto cannot flicker
                back from log to linear mid-sweep.
        Falls back to linear whenever there is no positive finite data.
        Returns True when a log scale was applied."""
        mode = self.y_scale_var.get()
        pos = [v for v in values if isinstance(v, (int, float))
               and math.isfinite(v) and v > 0]
        use_log = bool(pos) and mode != 'linear'
        if use_log and mode == 'auto':
            span = math.log10(max(pos)) - math.log10(min(pos))
            use_log = span >= 1.0  # at least one full decade of data
        if not use_log:
            ax.set_yscale('linear')
            ax.relim()
            ax.set_autoscaley_on(True)  # set_ylim in log mode disables it
            ax.autoscale_view(scaley=True)
            self._decade_ylims.pop(key, None)
            return False
        lo = 10.0 ** math.floor(math.log10(min(pos)))
        hi = 10.0 ** math.ceil(math.log10(max(pos)))
        if hi <= lo:
            hi = lo * 10.0
        cur = self._decade_ylims.get(key)
        if cur is not None:
            lo, hi = min(lo, cur[0]), max(hi, cur[1])  # expand only
        if cur != (lo, hi):
            self._decade_ylims[key] = (lo, hi)
            ax.set_yscale('log')
            ax.set_ylim(lo, hi)
        return True

    # ------------------------------------------------------------
    # FRZ-1 / FRZ-2: throttled redraw + display decimation
    # ------------------------------------------------------------
    def _decimate_display_series(self):
        """Keep displayed series bounded (display only; CSV keeps all data)."""
        if len(self.plot_t) > self.MAX_PLOT_POINTS:
            self.plot_t[:] = self.plot_t[::2]
            self.plot_temp[:] = self.plot_temp[::2]
            self.plot_target[:] = self.plot_target[::2]
            self.plot_heater[:] = self.plot_heater[::2]
        if len(self.meas_t) > self.MAX_PLOT_POINTS:
            self.meas_t[:] = self.meas_t[::2]
            self.meas_temp[:] = self.meas_temp[::2]

    def _redraw_tick(self):
        """Single periodic redraw. All plot mutation happens here, at a
        bounded rate, regardless of how fast data messages arrive."""
        try:
            if self._band_dirty:
                # ADV-5: redraw the tolerance band for the current setpoint
                self._band_dirty = False
                if self.band_patch is not None:
                    try:
                        self.band_patch.remove()
                    except Exception:
                        pass
                    self.band_patch = None
                if self._band_params is not None:
                    target, tol = self._band_params
                    self.band_patch = self.ax_temp.axhspan(
                        target - tol, target + tol,
                        color=self.CLR_ACCENT_GREEN, alpha=0.15, zorder=0)
            need_draw = False
            if self._temp_plot_dirty:
                self._temp_plot_dirty = False
                self._decimate_display_series()
                self.line_temp.set_data(self.plot_t, self.plot_temp)
                self.line_target.set_data(self.plot_t, self.plot_target)
                self.scat_meas.set_data(self.meas_t, self.meas_temp)
                self.line_heater.set_data(self.plot_t, self.plot_heater)
                for ax in (self.ax_temp, self.ax_heater):
                    ax.relim(); ax.autoscale_view()
                need_draw = True
            if self._freq_plot_dirty:
                self._freq_plot_dirty = False
                self.line_cp.set_data(self.scan_f, self.scan_cp)
                self.line_g.set_data(self.scan_f, self.scan_g)
                for ax, key, data in ((self.ax_cp, "cp", self.scan_cp),
                                      (self.ax_g, "g", self.scan_g)):
                    ax.relim(); ax.autoscale_view(scalex=True, scaley=False)
                    self._apply_y_scale(ax, data, key)
                # UI-4: measurement-temperature label on the spectrum
                if self._scan_info is None:
                    self.ax_cp.set_title("")
                else:
                    state, t_set = self._scan_info
                    if state == "measuring":
                        self.ax_cp.set_title(
                            f"Measuring at {t_set:.2f} K …", fontsize=10)
                    else:
                        self.ax_cp.set_title(
                            f"Last scan: {t_set:.2f} K "
                            f"(held until next scan)", fontsize=10)
                need_draw = True
            if need_draw:
                self.canvas_plots.draw_idle()
            if self._pending_progress is not None:
                self.progress["value"] = self._pending_progress
                self._pending_progress = None
        except Exception as e:
            # A plotting hiccup must never kill the redraw loop overnight.
            print(f"redraw warning: {e}")
        finally:
            self.root.after(self.REDRAW_MS, self._redraw_tick)

    # ------------------------------------------------------------
    # UI helpers
    # ------------------------------------------------------------
    def _create_grid_entry(self, parent, label, key, default, r, c, lockable=True):
        ttk.Label(parent, text=label).grid(row=r, column=c, sticky="w", padx=(10, 2), pady=2)
        e = ttk.Entry(parent, font=self.FONT_BASE, width=10)
        e.grid(row=r, column=c+1, sticky="ew", padx=2, pady=2); e.insert(0, default)
        if lockable:
            lb = ttk.Button(parent, text="🔓", width=2,
                            command=lambda k=key: self._toggle_entry_lock(k))
            lb.grid(row=r, column=c+2, sticky="w", padx=(0, 10), pady=2)
            self.entries[key] = {"entry": e, "lock": lb, "locked": False}
        else:
            self.entries[key] = {"entry": e, "lock": None, "locked": False}
        return e

    def _add_lcr_entry(self, parent, label, key, r, c, span, default):
        # LCR-1 Layout fix: label and entry placed cleanly on same row.
        ttk.Label(parent, text=label).grid(row=r, column=c, sticky="w", padx=5, pady=2)
        e = ttk.Entry(parent, font=self.FONT_BASE, width=12)
        e.grid(row=r, column=c+1, columnspan=span, sticky="ew", padx=5, pady=2)
        e.insert(0, default); self.lcr_entries[key] = e

    def _toggle_entry_lock(self, key):
        w = self.entries[key]
        if w["locked"]:
            w["entry"].config(state="normal"); w["lock"].config(text="🔓"); w["locked"] = False
        else:
            w["entry"].config(state="disabled"); w["lock"].config(text="🔒"); w["locked"] = True

    def _on_pid_preset_change(self, event=None):
        p = self.pid_preset_var.get()
        if p in self.PID_PRESETS:
            v = self.PID_PRESETS[p]
            self.pid_p_entry.delete(0, "end"); self.pid_p_entry.insert(0, str(v[0]))
            self.pid_i_entry.delete(0, "end"); self.pid_i_entry.insert(0, str(v[1]))
            self.pid_d_entry.delete(0, "end"); self.pid_d_entry.insert(0, str(v[2]))

    def log(self, msg):
        ts = datetime.now().strftime("%H:%M:%S")
        self.console.config(state="normal")
        self.console.insert("end", f"[{ts}] {msg}\n")
        # Keep the console itself bounded on overnight runs
        try:
            if int(self.console.index("end-1c").split(".")[0]) > 5000:
                self.console.delete("1.0", "1000.0")
        except Exception:
            pass
        self.console.see("end")
        self.console.config(state="disabled")

    def _update_status_ui(self, text, color):
        self.lbl_status.config(text=text, bg=color)

    def _beep(self, times=1):
        """FRZ-3: MUST only be called from the main (Tk) thread.
        winsound runs in a helper thread (it blocks); root.bell() is
        called directly on the main thread — never from a worker.
        HARD-4: multi-beep (Passive v1.4 pattern) — used instead of
        modal dialogs on unattended-run events; a messagebox nobody is
        there to click must never linger over an overnight run."""
        if HAS_WINSOUND and platform.system() == "Windows":
            def _do_beep():
                for _ in range(max(1, times)):
                    winsound.Beep(1000, 500)
                    time.sleep(0.2)
            threading.Thread(target=_do_beep, daemon=True).start()
        else:
            try:
                self.root.bell()
            except Exception:
                pass

    def _set_keep_awake(self, enable):
        """HARD-1: stop Windows from sleeping mid-run (display may still
        sleep). Best-effort no-op on other platforms."""
        try:
            flags = self.ES_CONTINUOUS | (
                self.ES_SYSTEM_REQUIRED if enable else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    # ------------------------------------------------------------
    # Sequence builder helpers (fix #9, #10, #13)
    # ------------------------------------------------------------
    def _generate_steps(self):
        try:
            start = float(self.entry_start.get())
            end = float(self.entry_end.get())
            step = float(self.entry_step.get())
            if not all(math.isfinite(v) for v in (start, end, step)) or step <= 0:
                raise ValueError("Start, End, and Step must be finite and Step > 0.")
            n_est = int(abs(end - start) / step) + 1
            if n_est > 5000:
                raise ValueError(
                    f"Too many setpoints ({n_est} > 5000). Increase Step.")
            # Fix #9: np.arange with drift-free endpoint
            if start < end:
                pts = np.arange(start, end + step/2, step)
            else:
                pts = np.arange(start, end - step/2, -step)
            for v in pts:
                self.listbox.insert(tk.END, f"{v:.2f}")
            self._sort_listbox()
        except ValueError as e:
            messagebox.showerror("Input Error", str(e))

    def _add_manual_step(self):
        try:
            v = float(self.entry_manual.get())
            if not math.isfinite(v):
                raise ValueError("Temperature must be finite.")
            self.listbox.insert(tk.END, f"{v:.2f}")
            self.entry_manual.delete(0, tk.END)
            self._sort_listbox()
        except ValueError:
            messagebox.showerror("Input Error", "Enter a valid temperature.")

    def _remove_step(self):
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)

    def _clear_listbox(self):
        self.listbox.delete(0, tk.END)

    def _sort_listbox(self):
        items = list(self.listbox.get(0, tk.END))
        if not items:
            return
        try:
            floats = sorted({float(x) for x in items},  # fix #13: dedupe
                            reverse=(self.sort_var.get() == "Descending"))
            self.listbox.delete(0, tk.END)
            for v in floats:
                self.listbox.insert(tk.END, f"{v:.2f}")
        except Exception:
            pass

    # ------------------------------------------------------------
    # Live-update command senders (queue-based, fix #3)
    # ------------------------------------------------------------
    def _on_heater_range_changed(self, event=None):
        if self.is_running:
            r = self.heater_range_var.get().split()[0]
            self.log(f"Queued heater range update: {r}")
            self.cmd_queue.put(("heater", r))

    def _send_pid(self):
        if not self.is_running:
            messagebox.showwarning("Not Running", "PID can only be sent while running."); return
        try:
            p = float(self.pid_p_entry.get()); i = float(self.pid_i_entry.get()); d = float(self.pid_d_entry.get())
            self.cmd_queue.put(("pid_send", (p, i, d)))
            self.log(f"Queued PID SEND: P={p}, I={i}, D={d}")
        except ValueError:
            messagebox.showerror("Invalid Input", "P, I, D must be numeric.")

    def _read_pid(self):
        if not self.is_running:
            messagebox.showwarning("Not Running", "PID can only be read while running."); return
        self.cmd_queue.put(("pid_read",))
        self.log("Queued PID READ request.")

    def _send_live_updates(self):
        if not self.is_running:
            messagebox.showwarning("Not Running", "Only during an active sequence."); return
        updates = {}
        try:
            for k, w in self.entries.items():
                if w["lock"] is not None and not w["locked"]:
                    val = float(w["entry"].get())
                    if not math.isfinite(val):
                        raise ValueError(f"{k} must be a finite number.")
                    updates[k] = val
        except ValueError as e:
            messagebox.showerror("Invalid Input", f"Unlocked params invalid: {e}")
            return
        try:
            caps, default_cap = parse_ramp_table(self.ramp_table_var.get())
            updates["ramp_caps"] = caps
            updates["ramp_default_cap"] = default_cap
        except ValueError as e:
            messagebox.showerror("Ramp Table Error", str(e))
            return
        try:
            merged = dict(self.params)
            merged.update(updates)
            self._check_ls_params(merged)
        except ValueError as e:
            messagebox.showerror("Invalid Live Update", str(e))
            return
        self.cmd_queue.put(("params", updates))
        shown = {k: v for k, v in updates.items() if k != "ramp_caps"}
        self.log(f"Queued live params: {shown}")

    def _toggle_pause(self):
        """ADV-3: pause holds the current setpoint; window/timeout suspend."""
        if not self.is_running:
            return
        if self.pause_button["text"] == "Pause":
            self.cmd_queue.put(("pause",))
            self.pause_button.config(text="Resume")
            self.log("PAUSE requested (holds current setpoint; stability "
                     "window & timeout suspended).")
        else:
            self.cmd_queue.put(("resume",))
            self.pause_button.config(text="Pause")
            self.log("RESUME requested.")

    def _skip_step(self):
        """ADV-3: skip the current stabilization (no sweep at that point)
        or abort the remainder of a running sweep."""
        if not self.is_running:
            return
        self.cmd_queue.put(("skip",))
        self.log("SKIP requested.")

    # ------------------------------------------------------------
    # VISA scan / file browse
    # ------------------------------------------------------------
    def _scan_for_visa(self):
        if not PYVISA_AVAILABLE:
            self.log("PyVISA not available."); return
        rm = self.ls_backend.rm or self.lcr_backend.rm
        if rm is None:
            self.log("VISA RM unavailable."); return
        self.log("Scanning VISA instruments (querying *IDN?)…")
        found = []
        ls_pick = lcr_pick = None
        try:
            for res in rm.list_resources():
                idn = "Unknown"
                try:
                    with rm.open_resource(res) as dev:
                        dev.timeout = 2000
                        dev.read_termination = "\n"
                        dev.write_termination = "\n"
                        idn = dev.query("*IDN?").strip()
                except Exception:
                    pass
                label = f"{res}  ->  {idn}"
                found.append(label)
                # Model 340 only (IDN check); prefer the lab address ::19::
                # when several answer. Never auto-pick by address alone.
                if is_model_340_idn(idn) and (
                        ls_pick is None or _is_gpib_address(res, LAKESHORE340_ADDRESS_HINT)):
                    ls_pick = label
                if "E4980" in idn and lcr_pick is None:
                    lcr_pick = label
                self.log(f"  {label}")
            self.ls_cb["values"] = found
            self.lcr_cb["values"] = found
            if ls_pick:
                self.ls_cb.set(ls_pick)
                self.log(f"Lakeshore 340 auto-selected: {ls_pick}")
            else:
                self.ls_cb.set("")
                self.log(f"No address answered as MODEL340 (the lab's 340 is at {LAKESHORE340_ADDRESS_HINT}).")
            if lcr_pick:
                self.lcr_cb.set(lcr_pick)
                self.log(f"E4980A auto-selected: {lcr_pick}")
            else:
                self.lcr_cb.set("")
                self.log("WARNING: No E4980A found; select manually.")
        except Exception as e:
            self.log(f"Scan error: {e}")

    def _browse_save(self):
        p = filedialog.askdirectory()
        if p:
            self.save_dir = p
            self.save_dir_lbl.config(text=f"Save dir: {p}")
            self.log(f"Save directory: {p}")

    # ------------------------------------------------------------
    # Start / Stop (fix #4: stop only signals worker; MAJ-5: no direct flag write)
    # ------------------------------------------------------------
    def start_sequence(self):
        if self.is_running or (
            getattr(self, "worker_thread", None) is not None
            and self.worker_thread.is_alive()
        ):
            self.log("Sequence is already running.")
            return
        setpoints = list(self.listbox.get(0, tk.END))
        if not setpoints:
            messagebox.showwarning("Empty Sequence", "Add at least one setpoint."); return
        if not self.save_dir:
            messagebox.showwarning("No Save Dir", "Choose a save directory first."); return
        try:
            self.params = self._validate_ls_params()
            self.lcr_params = self._validate_lcr_params()
            self.setpoint_floats = [float(x) for x in setpoints]
            if not all(math.isfinite(t) and t > 0 for t in self.setpoint_floats):
                raise ValueError("All setpoints must be positive finite numbers.")
            # ADV-4: every setpoint must respect the soft limit
            too_hot = [t for t in self.setpoint_floats
                       if t > self.params["max_temp"]]
            if too_hot:
                raise ValueError(
                    f"Setpoints above Max Temp ({self.params['max_temp']} K): "
                    f"{too_hot}. Raise Max Temp (≤ "
                    f"{Lakeshore_Backend.HARD_TEMP_LIMIT_K:g} K) or remove them.")
            # 'From above' would place the pre-target ABOVE the setpoint;
            # reject at Start rather than SoftLimitAbort mid-run.
            if self.params["approach_side"] == "above":
                band = self.params["app_band"]
                too_close = [t for t in self.setpoint_floats
                             if t + band > self.params["max_temp"]]
                if too_close:
                    raise ValueError(
                        f"'From above' pre-target (T + {band:g} K band) "
                        f"exceeds Max Temp ({self.params['max_temp']:g} K) "
                        f"for setpoints: {too_close}. Lower the setpoints/"
                        f"band or raise Max Temp.")
            # Heads-up (not an error): approach rate will be auto-capped
            # by the low-T table at the coldest setpoint of the run.
            coldest_cap = ramp_cap_for(min(self.setpoint_floats),
                                       self.params["ramp_caps"],
                                       self.params["ramp_default_cap"])
            if self.params["app_rate"] > coldest_cap:
                self.log(f"NOTE: Approach Rate "
                         f"{self.params['app_rate']:g} K/min exceeds the "
                         f"low-T cap ({coldest_cap:g} K/min at "
                         f"{min(self.setpoint_floats):g} K) — it will be "
                         f"auto-capped during the run.")
        except Exception as e:
            messagebox.showerror("Config Error", str(e)); return

        self._finish_rows()               # rows of the last run, if any still wait
        self.set_ui_state(running=True)
        self.is_running = True
        self._worker_phase = None
        self._paused = False
        self._skip_requested = False
        self._current_rate = 0.0
        self._current_target = None
        self.pause_button.config(text="Pause")

        # Clear plot data (CRIT-2: include plot_heater)
        for L in (self.plot_t, self.plot_temp, self.plot_target, self.plot_heater,
                  self.meas_t, self.meas_temp,
                  self.scan_f, self.scan_cp, self.scan_g):
            L.clear()
        self.line_temp.set_data([], []); self.line_target.set_data([], [])
        self.scat_meas.set_data([], []); self.line_heater.set_data([], [])
        self.line_cp.set_data([], []); self.line_g.set_data([], [])
        if self.band_patch is not None:            # ADV-5: clear old band
            try:
                self.band_patch.remove()
            except Exception:
                pass
            self.band_patch = None
        self._band_params = None
        self._band_dirty = False
        self._scan_info = None            # UI-4: drop the held spectrum label
        self.ax_cp.set_title("")
        self.canvas_plots.draw_idle()
        self._decade_ylims.clear()
        self._temp_plot_dirty = False
        self._freq_plot_dirty = False
        self._final_status = False
        self.progress["value"] = 0
        self._pending_progress = None
        self.progress["maximum"] = len(self.setpoint_floats) * len(self.sweep_frequencies)

        # Drain queues
        while not self.cmd_queue.empty():
            try: self.cmd_queue.get_nowait()
            except queue.Empty: break
        while not self.gui_queue.empty():
            try: self.gui_queue.get_nowait()
            except queue.Empty: break

        self.worker_thread = threading.Thread(target=self._hardware_worker_loop, daemon=True)
        self.worker_thread.start()
        self._set_keep_awake(True)   # HARD-1: overnight run, no system sleep
        self.root.after(50, self._process_gui_queue)

    def stop_sequence(self, reason=""):
        if not self.is_running:
            return
        self.log(f"STOP requested: {reason or 'user'}")
        # MAJ-5: do NOT mutate is_running here. The worker is the only
        # writer; it flips it False inside its ("stop",) handler and again
        # in its finally block. This eliminates the second stop path.
        self.cmd_queue.put(("stop",))
        self._update_status_ui("STOPPING…", self.CLR_ACCENT_RED)

    def _validate_ls_params(self):
        ls_visa = self.ls_cb.get()
        if "  ->  " in ls_visa:
            ls_visa = ls_visa.split("  ->  ")[0].strip()
        p = {
            "tol": float(self.entries["tol"]["entry"].get()),
            "soak": float(self.entries["soak"]["entry"].get()),
            "rate": float(self.entries["rate"]["entry"].get()),
            "delay": float(self.entries["delay"]["entry"].get()),
            "app_band": float(self.entries["app_band"]["entry"].get()),
            "app_rate": float(self.entries["app_rate"]["entry"].get()),
            "drift": float(self.entries["drift"]["entry"].get()),
            "stab_timeout": float(self.entries["stab_timeout"]["entry"].get()),
            "heater_range": self.heater_range_var.get().split()[0],  # single split here
            "ls_visa": ls_visa,
            "sensor": (self.sensor_var.get().strip().upper() or "A"),  # 340 input
            # ADV-1/2/4: adaptive ramp + approach mode + soft limit
            "max_temp": float(self.entries["max_temp"]["entry"].get()),
            "step_factor": float(self.entries["step_factor"]["entry"].get()),
            "first_factor": float(self.entries["first_factor"]["entry"].get()),
            "min_rate": float(self.entries["min_rate"]["entry"].get()),
            "max_rate": float(self.entries["max_rate"]["entry"].get()),
            "adaptive": self.ramp_mode_var.get() == "adaptive",
            "auto_pid": self.var_auto_pid.get(),
            "approach_side": self.APPROACH_MODES.get(self.approach_var.get(), None),
        }
        p["ramp_caps"], p["ramp_default_cap"] = \
            parse_ramp_table(self.ramp_table_var.get())
        self._check_ls_params(p)
        return p

    def _check_ls_params(self, p):
        """Range & finiteness checks on temperature parameters (Start + Live)."""
        numeric_keys = (
            "tol", "soak", "rate", "delay", "app_band", "app_rate", "drift",
            "stab_timeout", "max_temp", "step_factor", "first_factor",
            "min_rate", "max_rate", "ramp_default_cap",
        )
        for k in numeric_keys:
            if k in p and not math.isfinite(p[k]):
                raise ValueError(f"Parameter '{k}' must be a finite number.")
        if not p["ls_visa"]: raise ValueError("Select Lakeshore VISA.")
        if p["rate"] <= 0: raise ValueError("Fixed rate must be positive.")
        if p["tol"] <= 0: raise ValueError("Tolerance must be positive.")
        if p["soak"] <= 0: raise ValueError("Stabilization window must be positive.")
        if p["delay"] <= 0: raise ValueError("Poll delay must be positive.")
        if p["app_band"] <= 0: raise ValueError("Approach band must be positive.")
        if p["app_rate"] <= 0: raise ValueError("Approach rate must be positive.")
        if p["drift"] <= 0: raise ValueError("Drift limit must be positive.")
        if p["stab_timeout"] < 0: raise ValueError("Timeout must be >= 0 (0 disables).")
        if p["app_band"] <= p["tol"]:
            raise ValueError("Approach band should be larger than tolerance.")
        if p["step_factor"] <= 0:
            raise ValueError("Step factor must be positive.")
        if not (0 < p["first_factor"] <= 1):
            raise ValueError("First-step factor must be in (0, 1].")
        if p["min_rate"] <= 0 or p["max_rate"] < p["min_rate"]:
            raise ValueError("Need 0 < Min Rate <= Max Rate.")
        if p["heater_range"] == "0":
            raise ValueError("Heater range 0 (off) cannot start a sequence.")
        # Model 340 RAMP accepts 0.1-100 K/min (printed 9-40)
        lo, hi = Lakeshore_Backend.RAMP_MIN_K_MIN, Lakeshore_Backend.RAMP_MAX_K_MIN
        for key, name in (("rate", "Fixed Rate"), ("app_rate", "Approach Rate"),
                          ("min_rate", "Min Rate"), ("max_rate", "Max Rate")):
            if not (lo <= p[key] <= hi):
                raise ValueError(
                    f"{name} must be {lo:g}-{hi:g} K/min (Model 340 RAMP limits).")
        if p["ramp_default_cap"] < lo or any(c < lo for _, c in p["ramp_caps"]):
            raise ValueError(
                f"Low-T cap rates must be >= {lo:g} K/min (Model 340 RAMP minimum).")
        if not (0 < p["max_temp"] <= Lakeshore_Backend.HARD_TEMP_LIMIT_K):
            raise ValueError(
                f"Max Temp must be in (0, "
                f"{Lakeshore_Backend.HARD_TEMP_LIMIT_K:g}] K.")

    def _validate_lcr_params(self):
        lcr_visa = self.lcr_cb.get()
        if "  ->  " in lcr_visa:
            lcr_visa = lcr_visa.split("  ->  ")[0].strip()
        p = {
            "sample_name": self.lcr_entries["sample_name"].get().strip() or "Sample",
            "ac_bias": float(self.lcr_entries["ac_bias"].get()),
            "dc_bias": float(self.lcr_entries["dc_bias"].get()),
            "delay": float(self.lcr_entries["delay"].get()),
            "aper": self.aper_cb.get(),
            "alc_enabled": self.var_alc.get(),
            "corr_enabled": self.var_corr.get(),
            "cable_len": self.cable_cb.get(),
            "lcr_visa": lcr_visa,
        }
        if not p["lcr_visa"]: raise ValueError("Select LCR VISA.")
        for k in ("ac_bias", "dc_bias", "delay"):
            if not math.isfinite(p[k]):
                raise ValueError(f"LCR parameter '{k}' must be finite.")
        if p["ac_bias"] <= 0:
            raise ValueError("AC bias must be positive.")
        if p["delay"] < 0:
            raise ValueError("LCR frequency delay must be >= 0 s.")
        return p

    def set_ui_state(self, running: bool):
        st = "disabled" if running else "normal"
        self.start_button.config(state=st)
        self.stop_button.config(state="normal" if running else "disabled")
        # ADV-3: run-control buttons
        self.pause_button.config(state="normal" if running else "disabled")
        self.skip_button.config(state="normal" if running else "disabled")
        if not running:
            self.pause_button.config(text="Pause")
        self.approach_cb.config(state="disabled" if running else "readonly")
        # Ramp mode is only read at Start — lock the radios during a run
        self.rb_adaptive.config(state=st)
        self.rb_fixed.config(state=st)
        self.ramp_table_entry.config(state="normal")  # live-updatable
        for w in self.entries.values():
            if running:
                if w["lock"] is not None:
                    w["entry"].config(state="disabled" if w["locked"] else "normal")
                else:
                    w["entry"].config(state="normal")
            else:
                w["entry"].config(state="disabled" if w["locked"] else "normal")
            if w["lock"] is not None:
                w["lock"].config(state=st)
        self._on_ramp_mode_changed()  # re-grey the inactive rate source
        for e in (self.entry_start, self.entry_end, self.entry_step, self.entry_manual):
            e.config(state=st)
        self.ls_cb.config(state="readonly" if not running else "disabled")
        self.sensor_cb.config(state="readonly" if not running else "disabled")
        self.lcr_cb.config(state="readonly" if not running else "disabled")
        # Fix #10: removed the no-op self.sort_var.set(self.sort_var.get())

    # ------------------------------------------------------------
    # Queue plumbing
    # ------------------------------------------------------------
    def _put_gui_msg(self, msg_type, **kw):
        kw["type"] = msg_type
        self.gui_queue.put(kw)

    def _process_gui_queue(self):
        """FRZ-1: data messages only append + mark dirty (no drawing here).
        FRZ-4: bounded drain so bursts cannot starve the Tk event loop."""
        processed = 0
        try:
            while processed < self.MAX_MSGS_PER_CYCLE:
                m = self.gui_queue.get_nowait()
                processed += 1
                t = m["type"]
                if t == "log":
                    self.log(m["text"])
                elif t == "status":
                    self._update_status_ui(m["text"], m["color"])
                    if m.get("final"):
                        self._final_status = True
                elif t == "beep":
                    # FRZ-3: beep executes on the Tk thread. HARD-4: the
                    # worker may ask for several (alarm-grade events).
                    self._beep(times=m.get("times", 1))
                elif t == "temp_point":
                    self.plot_t.append(m["t"])
                    self.plot_temp.append(m["temp"])
                    self.plot_target.append(m["target"])
                    # CRIT-2: heater series lives entirely in the GUI thread.
                    self.plot_heater.append(m["heater"])
                    if m["measuring"] == 1:
                        self.meas_t.append(m["t"])
                        self.meas_temp.append(m["temp"])
                    self._temp_plot_dirty = True
                elif t == "band":
                    # ADV-5: tolerance band for the current setpoint
                    self._band_params = (m["target"], m["tol"])
                    self._band_dirty = True
                    self._temp_plot_dirty = True
                elif t == "pause_state":
                    self.pause_button.config(
                        text="Resume" if m["paused"] else "Pause")
                elif t == "scan_reset":
                    self.scan_f.clear(); self.scan_cp.clear(); self.scan_g.clear()
                    self._decade_ylims.clear()  # new spectrum re-snaps decades
                    # UI-4: label the incoming spectrum with its temperature
                    target = m.get("target")
                    self._scan_info = None if target is None \
                        else ("measuring", target)
                    self._freq_plot_dirty = True
                elif t == "scan_done":
                    # UI-4: sweep finished — hold the spectrum, mark it done
                    self._scan_info = ("done", m["target"])
                    self._freq_plot_dirty = True
                elif t == "scan_point":
                    self.scan_f.append(m["freq"])
                    self.scan_cp.append(m["cp"])
                    self.scan_g.append(m["g"])
                    self._freq_plot_dirty = True
                    self._pending_progress = m["progress"]
                elif t == "pid_read_result":
                    p, i, d = m["values"]
                    self.pid_p_entry.delete(0, "end"); self.pid_p_entry.insert(0, str(p))
                    self.pid_i_entry.delete(0, "end"); self.pid_i_entry.insert(0, str(i))
                    self.pid_d_entry.delete(0, "end"); self.pid_d_entry.insert(0, str(d))
                    self.pid_preset_var.set("Custom")
                elif t == "sequence_complete":
                    self.set_ui_state(running=False)
                    # HARD-4: unattended policy — no modal on completion.
                    # The worker already set the COMPLETE banner; log +
                    # triple beep announce it audibly instead.
                    self.log("SEQUENCE COMPLETE — all setpoints measured.")
                    self._beep(times=3)
                elif t == "worker_done":
                    self.set_ui_state(running=False)
                    self._set_keep_awake(False)  # HARD-1: sleep allowed again
                    if not getattr(self, "_final_status", False):
                        self._update_status_ui("IDLE", self.CLR_HEADER)
                    return  # worker is gone; stop polling
        except queue.Empty:
            pass
        # Fix #5: keep polling while worker is alive (not just is_running)
        if self.worker_thread and self.worker_thread.is_alive():
            self.root.after(50, self._process_gui_queue)
        elif not self.gui_queue.empty():
            # Worker just died with messages still queued — finish draining.
            self.root.after(50, self._process_gui_queue)

    # ------------------------------------------------------------
    # Impedance math (carried over verbatim from E4980A program)
    # ------------------------------------------------------------
    def calculate_impedance_parameters(self, f, R, X):
        omega = 2 * np.pi * f
        omega_safe = omega if omega != 0 else 1e-20
        if (not math.isfinite(R) or not math.isfinite(X)
                or abs(R) >= E4980A_OVERLOAD_THRESHOLD
                or abs(X) >= E4980A_OVERLOAD_THRESHOLD):
            nan = float("nan")
            return [nan, nan, nan, nan, nan, nan, nan, nan, nan, nan,
                    X, R, nan, nan, nan, omega, nan, nan]
        scale = max(abs(R), abs(X))
        if math.isfinite(scale) and scale > 1e150:
            r_s = R / scale
            x_s = X / scale
            Z_mag = scale * math.hypot(r_s, x_s)
            Z_mag_safe = Z_mag if Z_mag != 0 else 1e-20
            denom = r_s * r_s + x_s * x_s
            G = (r_s / denom) / scale
            B = (-x_s / denom) / scale
        else:
            Z_mag = np.sqrt(R**2 + X**2)
            Z_mag_safe = Z_mag if Z_mag != 0 else 1e-20
            Z_mag_sq = Z_mag_safe ** 2
            G = R / Z_mag_sq
            B = -X / Z_mag_sq
        G_safe = G if G != 0 else 1e-20
        B_safe = B if B != 0 else 1e-20
        X_safe = X if X != 0 else 1e-20
        Rp = 1.0 / G_safe
        Cp = B / omega_safe
        Cs = -1.0 / (omega_safe * X_safe)
        Ls = X / omega_safe
        Lp = -1.0 / (omega_safe * B_safe)
        Ls = abs(Ls); Lp = abs(Lp)  # legacy convention
        D = G_safe / B_safe
        D_safe = D if D != 0 else 1e-20
        Q = 1.0 / D_safe
        theta_rad = math.atan2(X, R)
        theta_deg = math.degrees(theta_rad)
        Y_mag = 1.0 / Z_mag_safe
        Cp_dp = G / omega_safe
        # Cs″ = D·Cs (series-model loss) — the legacy LabVIEW convention,
        # verified against its reference data files; differs from Cp″ by
        # (1 + D²) in general.
        Cs_dp = D * Cs
        return [Q, D, G, B, Cp, Lp, Cs, Ls, Z_mag, theta_rad, X, R,
                theta_deg, Rp, Y_mag, omega, Cp_dp, Cs_dp]

    # ============================================================
    # HARD-2: retry-forever comm recovery (worker thread only;
    # embedded Passive v1.3/1.4 pattern — PICA programs do not
    # import from each other)
    # ============================================================
    WATCH_T_S = 2.0      # T while nothing is measured: logged, safety stops act
    LS_RETRY_S = 10.0    # a silent Lakeshore, inside a longer wait

    def _watch_temperature(self, target):
        """One T reading while the meter is silent or the sweep is paused.
        -> "ok", "lost" (no answer, also after a reconnect) or "end" (kill
        switch: the heater is off, the run ends). The soft limit goes up.
        Not _get_status_hardened(): it would start a recovery inside this one."""
        for again in (True, False):
            try:
                status = self.ls_backend.get_status(self.params["sensor"])
                break
            except Exception as e:
                self._put_gui_msg("log", text=f"Lakeshore read failed while waiting: {e}")
                if not again:
                    return "lost"
                try:
                    self.ls_backend.reconnect()
                except Exception:
                    return "lost"
        try:
            self._log_temperature_point(target, measuring_flag=0, status=status)
        except SoftLimitAbort:
            raise
        except RuntimeError:
            return "end"
        return "ok"

    def _comm_recover(self, context, err, watch_target=None):
        """Close and re-open BOTH sessions with escalating backoff
        (5→10→30→60 s) until they respond or the user stops. The
        Lakeshore keeps executing its last ramp while the link is
        down — its reconnect is session-only and never re-sends
        setpoints. Returns False only if Stop was requested.
        `watch_target` (the setpoint) when only the meter was lost.
        The heater is on, so T is read, logged and checked all the time the
        Lakeshore answers, also when only the meter stays silent after both
        were lost."""
        attempt = 1
        next_watch = 0.0
        ls_answers = watch_target is not None
        target = next((t for t in (watch_target, self._current_target)
                       if t is not None), float("nan"))
        self._put_gui_msg("log",
            text=f"⚠️ COMM ERROR during {context}: {err} — entering "
                 "retry-forever reconnect (Stop stays responsive).")
        self._put_gui_msg("beep", times=2)
        backoffs = (5, 10, 30, 60)
        while self.is_running:
            delay_s = backoffs[min(attempt - 1, len(backoffs) - 1)]
            self._put_gui_msg("status",
                text=f"COMM LOST — reconnect #{attempt} in {delay_s} s",
                color=self.CLR_ACCENT_RED)
            deadline = time.time() + delay_s
            while time.time() < deadline:
                if self._process_cmd_queue() or not self.is_running:
                    return False
                if watch_target is not None and self._skip_requested:
                    self._skip_requested = False
                    self._put_gui_msg("log",
                        text="⏭ Remaining sweep skipped by user.")
                    return False
                if time.time() >= next_watch:
                    if not ls_answers:           # back before the next attempt?
                        try:
                            self.ls_backend.reconnect()
                            ls_answers = True
                        except Exception:
                            pass
                    if ls_answers:
                        seen = self._watch_temperature(target)
                        if seen == "end":
                            return False
                        ls_answers = seen != "lost"
                    next_watch = time.time() + (
                        self.WATCH_T_S if ls_answers else self.LS_RETRY_S)
                time.sleep(0.5)
            if self._process_cmd_queue() or not self.is_running:
                return False                     # Stop came during a slow read
            try:
                ls_answers = False
                idn = self.ls_backend.reconnect()
                ls_answers = True
                # The meter may take long to fail: look at T first.
                seen = self._watch_temperature(target)
                if seen == "end":
                    return False
                if seen == "lost":
                    ls_answers = False
                    raise ConnectionError("the Lakeshore stopped answering again")
                if self._process_cmd_queue() or not self.is_running:
                    return False
                self.lcr_backend.reconnect()
                self._put_gui_msg("log",
                    text=f"✅ Reconnected after {attempt} attempt(s) "
                         f"(Lakeshore: {idn}). Resuming sequence.")
                return True
            except SoftLimitAbort:
                raise
            except Exception as e:
                self._put_gui_msg("log",
                    text=f"Reconnect attempt #{attempt} failed: {e}")
                attempt += 1
                if not ls_answers:               # it was just tried
                    next_watch = time.time() + self.LS_RETRY_S
        return False

    def _ls_rate(self, rate, label):
        """Model 340 RAMP accepts 0.1-100 K/min (printed 9-40). Every rate
        sent to the instrument passes through here; a clamp is logged."""
        lo = Lakeshore_Backend.RAMP_MIN_K_MIN
        hi = Lakeshore_Backend.RAMP_MAX_K_MIN
        clamped = min(max(rate, lo), hi)
        if clamped != rate:
            self._put_gui_msg("log",
                text=f"{label} rate {rate:g} K/min is outside the 340's "
                     f"{lo:g}-{hi:g} K/min RAMP range; using {clamped:g} K/min.")
        return clamped

    def _get_status_hardened(self):
        """HARD-2: get_status that survives a dead link. REL-1's quick
        retries run first (inside get_status); on persistent failure the
        retry-forever reconnect takes over. Raises RuntimeError only
        when the user stops mid-recovery, so callers unwind cleanly."""
        while True:
            try:
                return self.ls_backend.get_status(self.params["sensor"])
            except Exception as e:
                if not self._comm_recover("Lakeshore status read", e):
                    raise RuntimeError("Stopped during comm recovery.")

    # ============================================================
    # WORKER THREAD (owns both instruments)
    # ============================================================
    def _hardware_worker_loop(self):
        self.start_time = time.time()
        # CRIT-2: no worker-side `_heater_series` — heater plot values
        # travel through the gui_queue and are accumulated in plot_heater.
        self.tlog_path = None
        self.sum_path = None
        try:
            # --- Connect Lakeshore ---
            self._put_gui_msg("log", text="Connecting to Lakeshore 340…")
            try:
                idn = self.ls_backend.connect(self.params["ls_visa"])
            except Exception as e:
                hint = explain_visa_error(e)
                if hint:
                    self._put_gui_msg("log", text=f"HINT: {hint}")
                raise
            self._put_gui_msg("log", text=f"Lakeshore: {idn}")

            # Model 340: no reset (it would reset loop/setpoint/ramp).
            # CSET enables Loop 1 on the chosen input, CMODE 1,1 = Manual
            # PID, CLIMIT? is the 340's over-temperature guard (no TLIMIT
            # on a 340). All checked BEFORE the heater is ever turned on.
            sensor = self.params["sensor"]
            cset, cmode, limits = self.ls_backend.prepare_loop(sensor)
            cur = self.ls_backend.MAX_CURRENT_CODES.get(
                limits["max_current"], f"code {limits['max_current']}")
            self._put_gui_msg("log",
                text=f"Loop 1 enabled on input {cset['input']} (kelvin), "
                     f"Manual PID (CMODE? 1 = {cmode}), ramp off. CLIMIT? 1: "
                     f"setpoint <= {limits['sp_limit']:g} K, max current {cur}, "
                     f"max range {limits['max_range']}.")
            too_hot = [t for t in self.setpoint_floats
                       if t > limits["sp_limit"]]
            if too_hot:
                raise ValueError(
                    f"Setpoints {too_hot} are above the 340's setpoint limit "
                    f"of {limits['sp_limit']:g} K (CLIMIT? 1). Lower them or "
                    "raise the limit in the L340 Direct Control module first.")
            if self.params["approach_side"] == "above":
                band = self.params["app_band"]
                too_hot = [t for t in self.setpoint_floats
                           if t + band > limits["sp_limit"]]
                if too_hot:
                    raise ValueError(
                        f"'Always from above' pre-targets (T + {band:g} K) of "
                        f"{too_hot} exceed the 340's setpoint limit of "
                        f"{limits['sp_limit']:g} K (CLIMIT? 1).")
            rng_code = self.ls_backend.range_code(self.params["heater_range"])
            if rng_code > limits["max_range"]:
                raise ValueError(
                    f"Heater range {rng_code} exceeds the 340's CLIMIT max "
                    f"range {limits['max_range']}. Lower it or raise the "
                    "limit in the L340 Direct Control module first.")
            code, text = self.ls_backend.get_heater_status()
            if code != 0:
                raise RuntimeError(
                    f"Heater error HTRST? {code:02d}: {text}. Fix the heater "
                    "circuit before starting.")
            self._last_htr_error = 0
            self._last_rdgst = 0
            self._last_sample_valid = True

            # --- Connect & configure E4980A ---
            self._put_gui_msg("log", text="Connecting to Keysight E4980A…")
            self.lcr_backend.initialize_instrument(self.lcr_params)
            self._put_gui_msg("log", text="E4980A initialized.")

            # --- Open combined temperature log (§3c) ---
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.tlog_path = os.path.join(
                self.save_dir,
                f"{self.lcr_params['sample_name']}_{stamp}_TempLog.csv",
            )
            self._new_csv(
                self.tlog_path,
                ["Timestamp", "Elapsed_s", "Target_K", "Temperature_K",
                 "Heater_pct", "Measuring", "Ramp_rate_K_min", "Phase",
                 "Reading_status"]   # 340 RDGST? code, 0 = good (appended)
            )
            self._put_gui_msg("log", text=f"Temperature log: {self.tlog_path}")

            # ADV-6: per-setpoint stabilization summary
            self.sum_path = os.path.join(
                self.save_dir,
                f"{self.lcr_params['sample_name']}_{stamp}_StabSummary.csv",
            )
            self._new_csv(
                self.sum_path,
                ["Setpoint_K", "Ramp_rate_K_min", "Approach_mode",
                 "Start_time", "End_time", "Stabilization_s", "Outcome"])
            self._put_gui_msg("log", text=f"Stabilization summary: {self.sum_path}")

            total_pts = len(self.setpoint_floats) * len(self.sweep_frequencies)
            done_pts = 0

            for i, target in enumerate(self.setpoint_floats):
                if not self.is_running:
                    break
                self._put_gui_msg("log",
                    text=f"--- Step {i+1}/{len(self.setpoint_floats)}: target {target} K ---")
                self._put_gui_msg("band", target=target,
                                  tol=self.params["tol"])

                # ADV-1: adaptive (or fixed) ramp rate for this step
                temp_now, _, _ = self._get_status_hardened()  # HARD-2
                if self.params["adaptive"]:
                    rate, reason = compute_ramp_rate(
                        temp_now, target, self.params, is_first_step=(i == 0))
                    self._put_gui_msg("log",
                                      text=f"Adaptive ramp rate: {reason}")
                else:
                    rate, cap_msg = capped_rate(self.params["rate"],
                                                temp_now, target,
                                                self.params, "Fixed")
                    if cap_msg:
                        self._put_gui_msg("log", text=cap_msg)
                    self._put_gui_msg(
                        "log", text=f"Fixed ramp rate: {rate:g} K/min.")
                rate = self._ls_rate(rate, "Step")   # 340: 0.1-100 K/min

                # §3b: dynamic PID per setpoint (PID before RANGE/RAMP)
                self._apply_dynamic_pid(target)

                # STB-1/2/3: two-stage approach + rolling-window stability
                t_start = datetime.now()
                result, elapsed = self._ramp_and_stabilize(target, rate)
                self._write_summary_row(target, rate, t_start, elapsed, result)
                if not self.is_running or result == "stopped":
                    break
                if result == "skipped":
                    self._put_gui_msg("log",
                        text=f"⏭ Setpoint {target} K skipped — no sweep taken.")
                    continue
                if result == "timeout":
                    self._put_gui_msg("log",
                        text=f"⚠️⚠️ STABILIZATION TIMEOUT at {target} K after "
                             f"{elapsed/60.0:.1f} min — "
                             f"proceeding with sweep anyway (unattended-run policy). "
                             f"Check this data point!")

                self._put_gui_msg("log",
                    text=f"Stable. Starting frequency sweep at {target} K.")
                self._put_gui_msg("status",
                    text=f"MEASURING AT {target} K", color=self.CLR_ACCENT_GREEN)
                self._put_gui_msg("beep")   # FRZ-3: beep on Tk thread
                # UI-4: clear the held previous spectrum only NOW, when
                # new points are imminent (was at the top of the loop).
                self._put_gui_msg("scan_reset", target=target)
                done_pts = self._run_frequency_sweep(target, done_pts, total_pts)
                if not self.is_running:
                    break
                self._put_gui_msg("scan_done", target=target)  # UI-4
                self._put_gui_msg("log",
                    text=f"Sweep done at {target} K. Proceeding.")

            if self.is_running:
                self._put_gui_msg("log", text="Sequence complete.")
                self._put_gui_msg("status", text="COMPLETE", color=self.CLR_ACCENT_GREEN, final=True)
                self._put_gui_msg("sequence_complete")

        except SoftLimitAbort as e:
            # ADV-4: graceful safety abort (ramp/heater stopped in finally)
            self._put_gui_msg("log",
                text=f"SAFETY ABORT: {e} Soft limit reached; stopping ramp and turning heater off...")
            self._put_gui_msg("status", text="SAFETY ABORT (MAX TEMP)",
                              color=self.CLR_ACCENT_RED, final=True)
            self._put_gui_msg("beep", times=5)   # HARD-4: alarm, no modal
        except Exception as e:
            self._put_gui_msg("log",
                text=f"CRITICAL: {e}\n{traceback.format_exc()}")
            self._put_gui_msg("status", text="ERROR", color=self.CLR_ACCENT_RED, final=True)
            self._put_gui_msg("beep", times=3)   # HARD-4: alarm, no modal
        finally:
            # §3f: crash-safe shutdown — turn heater OFF BEFORE closing LCR
            try:
                if self.ls_backend.shutdown() is False:
                    self._put_gui_msg("log",
                        text="CRITICAL: HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT "
                             "(Lake Shore 340 RANGE? did not confirm 0).")
                    self._put_gui_msg("status",
                        text="HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT",
                        color=self.CLR_ACCENT_RED, final=True)
                    self._put_gui_msg("beep", times=5)
            except Exception as e:
                print(f"Lakeshore shutdown warning: {e}")
            try:
                self.lcr_backend.close_instrument()
            except Exception as e:
                print(f"LCR shutdown warning: {e}")
            self._close_data_file()
            self.is_running = False
            self._worker_phase = None
            self._paused = False
            self._skip_requested = False
            self._current_target = None
            self._put_gui_msg("worker_done")

    # ------------------------------------------------------------
    # STB-1/2/3: robust ramp + stabilization
    # ------------------------------------------------------------
    def _window_check(self, window, target, p):
        """Rolling-window stability test (STB-2).

        Returns (ok, max_dev, drift_K_per_min).
        ok requires: window spans >= 95% of the configured window length,
        max |T - target| <= tol, AND |linear drift| <= drift limit.
        """
        if len(window) < 5:
            return False, None, None
        t0 = window[0][0]
        span = window[-1][0] - t0
        temps = np.array([w[1] for w in window])
        times = np.array([w[0] - t0 for w in window])
        max_dev = float(np.max(np.abs(temps - target)))
        drift = 0.0
        if span > 1.0:
            drift = float(np.polyfit(times, temps, 1)[0]) * 60.0  # K/min
        ok = (span >= 0.95 * p["soak"]
              and max_dev <= p["tol"]
              and abs(drift) <= p["drift"])
        return ok, max_dev, drift

    def _choose_pre_target(self, temp, target):
        """Pre-target selection (STB-1 + ADV-2 one-side approach).
        Returns the pre-target setpoint, or None for a direct slow approach."""
        p = self.params
        delta = target - temp
        side = p["approach_side"]
        if side in ("below", "above"):
            sign = -1.0 if side == "below" else 1.0
            on_correct_side = (temp <= target) if side == "below" \
                else (temp >= target)
            if on_correct_side and abs(delta) <= p["app_band"]:
                return None
            # Force the pre-target onto the chosen side so the final slow
            # ramp always enters the target from that side.
            return target + sign * p["app_band"]
        if abs(delta) > p["app_band"]:
            return target - math.copysign(p["app_band"], delta)
        return None

    def _write_summary_row(self, target, rate, t_start, elapsed, outcome):
        """ADV-6: one row per setpoint in the stabilization summary CSV."""
        try:
            side = self.params["approach_side"] or "two-stage"
            self._add_csv_row(
                self.sum_path,
                [f"{target:.4f}", f"{rate:.3f}", side,
                 t_start.strftime("%Y-%m-%d %H:%M:%S"),
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 f"{elapsed:.1f}", outcome])
        except Exception as e:
            self._put_gui_msg("log", text=f"WARN: summary write failed: {e}")

    def _ramp_and_stabilize(self, target, ramp_rate):
        """Two-stage approach (STB-1) + rolling-window stability (STB-2)
        + optional timeout (STB-3) + pause/skip (ADV-3) + one-side
        approach (ADV-2).

        Stage 1 (PRE_RAMP): ramp at `ramp_rate` (adaptive per step) to a
        pre-target that stops `app_band` K short of the real target — the
        setpoint never slews into the target at full speed, which is what
        caused the big overshoots below 100 K.
        Stage 2 (FINAL_APPROACH): slow `app_rate` ramp from the pre-target
        to the real target, then wait until the rolling window is stable.

        Returns (outcome, elapsed_s); outcome in
        "stable" | "timeout" | "skipped" | "stopped".
        Raises on kill switch / soft limit / persistent VISA failure.
        """
        p = self.params
        self._current_rate = ramp_rate
        self._current_target = target
        temp, _, _ = self._log_temperature_point(target, measuring_flag=0)
        # The 340 ramp is pinned to this reading: it must be a valid one.
        wait_until = time.time() + 60.0
        while not self._last_sample_valid:
            if self._process_cmd_queue():
                return "stopped", 0.0
            if time.time() > wait_until:
                raise RuntimeError(
                    f"Input {p['sensor']} reading invalid for 60 s (RDGST? "
                    f"{self.ls_backend.last_reading_status[0]}: "
                    f"{self.ls_backend.last_reading_status[1]}); cannot ramp.")
            time.sleep(p["delay"])
            temp, _, _ = self._log_temperature_point(target, measuring_flag=0)
        pre_target = self._choose_pre_target(temp, target)
        # Low-T safety envelope applies to the approach rate too
        app_rate, app_msg = capped_rate(p["app_rate"], temp, target, p,
                                        "Approach")
        if app_msg:
            self._put_gui_msg("log", text=app_msg)
        app_rate = self._ls_rate(app_rate, "Approach")   # 340: 0.1-100 K/min

        if pre_target is not None:
            self._worker_phase = "PRE_RAMP"
            # 340: RANGE first (verified), then RAMP off, SETP = now,
            # RAMP on, SETP = pre-target (setpoint pinning).
            self.ls_backend.configure_ramp(pre_target, ramp_rate,
                                           p["heater_range"], temp)
            self._put_gui_msg("log",
                text=f"Stage 1: ramp ({ramp_rate:g} K/min) to pre-target "
                     f"{pre_target:.2f} K ({p['app_band']} K short of {target} K).")
            self._put_gui_msg("status",
                text=f"RAMPING TO {target} K (pre: {pre_target:.1f} K)",
                color=self.CLR_ACCENT_RED)
        else:
            self._worker_phase = "FINAL_APPROACH"
            self._current_rate = app_rate
            self.ls_backend.configure_ramp(target, app_rate,
                                           p["heater_range"], temp)
            self._put_gui_msg("log",
                text=f"Already within approach band — slow approach "
                     f"({app_rate:g} K/min) to {target} K.")
            self._put_gui_msg("status",
                text=f"APPROACHING {target} K", color=self.CLR_STABLE_WAIT)

        # Direction of travel toward the pre-target (may differ from the
        # overall direction when approach_side forces an overshoot).
        pre_heating = (pre_target is not None) and (pre_target > temp)

        window = deque()          # (time, temp) rolling stability window
        step_start = time.time()
        paused_s = 0.0            # pause time excluded from the timeout
        last_status = 0.0

        try:
            while self.is_running:
                if self._process_cmd_queue():
                    return "stopped", time.time() - step_start
                if self._skip_requested:
                    self._skip_requested = False
                    return "skipped", time.time() - step_start

                temp, _, _ = self._log_temperature_point(target, measuring_flag=0)
                now = time.time()

                if self._paused:
                    # ADV-3: hold at the current setpoint; keep logging but
                    # suspend the stability window and timeout clock.
                    paused_s += p["delay"]
                    window.clear()
                    self._put_gui_msg("status",
                        text=f"PAUSED (holding, target {target} K)",
                        color=self.CLR_ACCENT_GOLD)
                    time.sleep(p["delay"])
                    continue

                if self._worker_phase == "PRE_RAMP":
                    reached = (temp >= pre_target - p["tol"]) if pre_heating \
                        else (temp <= pre_target + p["tol"])
                    # A sample flagged by RDGST? never advances the step.
                    if reached and self._last_sample_valid:
                        # STB-1 stage 2: hand over to the slow final approach.
                        # Re-check the cap at the handover temperature.
                        app_rate, app_msg = capped_rate(
                            p["app_rate"], temp, target, p, "Approach")
                        if app_msg:
                            self._put_gui_msg("log", text=app_msg)
                        app_rate = self._ls_rate(app_rate, "Approach")
                        self._worker_phase = "FINAL_APPROACH"
                        self._current_rate = app_rate
                        self.ls_backend.set_ramp_rate(app_rate)
                        time.sleep(0.1)
                        self.ls_backend.set_setpoint(target)
                        window.clear()
                        self._put_gui_msg("log",
                            text=f"Pre-target reached ({temp:.3f} K). Stage 2: "
                                 f"slow approach ({app_rate:g} K/min) to {target} K.")
                        self._put_gui_msg("status",
                            text=f"APPROACHING {target} K", color=self.CLR_STABLE_WAIT)
                else:
                    # FINAL_APPROACH / STABILIZING: rolling-window criterion.
                    # 340: a sample flagged by RDGST? never enters the window.
                    if self._last_sample_valid:
                        window.append((now, temp))
                    while window and (now - window[0][0]) > p["soak"]:
                        window.popleft()
                    ok, max_dev, drift = self._window_check(window, target, p)
                    if ok:
                        self._put_gui_msg("log",
                            text=f"STABLE at {target} K: max dev "
                                 f"{max_dev:.3f} K, drift {drift:+.3f} K/min "
                                 f"over last {p['soak']:.0f} s.")
                        return "stable", time.time() - step_start
                    # Live status (throttled to every ~3 s to limit messages)
                    if now - last_status > 3.0:
                        last_status = now
                        if max_dev is not None:
                            self._put_gui_msg("status",
                                text=(f"STABILIZING {target} K | "
                                      f"Δmax={max_dev:.3f} K | "
                                      f"drift={drift:+.3f} K/min"),
                                color=self.CLR_STABLE_WAIT)

                # STB-3: overnight-safety timeout (pause time excluded)
                if p["stab_timeout"] > 0 and \
                        (now - step_start - paused_s) > p["stab_timeout"] * 60.0:
                    return "timeout", time.time() - step_start

                time.sleep(p["delay"])
        finally:
            self._worker_phase = None
        return "stopped", time.time() - step_start

    # ------------------------------------------------------------
    # Worker-side helpers
    # ------------------------------------------------------------
    def _process_cmd_queue(self):
        """Returns True if a stop was requested."""
        try:
            while True:
                cmd = self.cmd_queue.get_nowait()
                kind = cmd[0]
                if kind == "stop":
                    self._put_gui_msg("log", text="Stop received by worker.")
                    self.is_running = False
                    return True
                elif kind == "pause":
                    self._paused = True
                    self._put_gui_msg("pause_state", paused=True)
                    self._put_gui_msg("log", text="PAUSED by user.")
                elif kind == "resume":
                    self._paused = False
                    self._put_gui_msg("pause_state", paused=False)
                    self._put_gui_msg("log", text="RESUMED.")
                elif kind == "skip":
                    self._skip_requested = True
                elif kind == "heater":
                    try:
                        self.ls_backend.set_heater_range(cmd[1])   # RANGE n, verified
                        self._put_gui_msg("log", text=f"Heater range set: RANGE {cmd[1]} (RANGE? verified)")
                    except Exception as e:
                        self._put_gui_msg("log", text=f"Heater update failed: {e}")
                elif kind == "pid_send":
                    p, i, d = cmd[1]
                    try:
                        self.ls_backend.set_pid(p, i, d)
                        self._put_gui_msg("log", text=f"PID set: P={p}, I={i}, D={d}")
                    except Exception as e:
                        self._put_gui_msg("log", text=f"PID send failed: {e}")
                elif kind == "pid_read":
                    try:
                        vals = self.ls_backend.get_pid()
                        self._put_gui_msg("pid_read_result", values=vals)
                    except Exception as e:
                        self._put_gui_msg("log", text=f"PID read failed: {e}")
                elif kind == "params":
                    updates = cmd[1]
                    try:
                        merged = dict(self.params)
                        merged.update(updates)
                        self._check_ls_params(merged)
                    except ValueError as e:
                        self._put_gui_msg("log",
                            text=f"Rejected invalid live param update: {e}")
                        continue
                    self.params.update(updates)
                    shown = {k: v for k, v in updates.items()
                             if k != "ramp_caps"}
                    self._put_gui_msg("log", text=f"Params applied: {shown}")
                    if "rate" in updates and self.params.get("adaptive"):
                        # ADV-1: adaptive mode computes the rate per step;
                        # a manual rate only applies with Adaptive unticked.
                        self._put_gui_msg("log",
                            text="Adaptive ramp active — manual rate stored "
                                 "but rates stay computed per setpoint.")
                    elif "rate" in updates:
                        # REL-2: never override the slow final approach —
                        # the new rate takes effect from the next stage/step.
                        if self._worker_phase == "FINAL_APPROACH":
                            self._put_gui_msg("log",
                                text="Ramp rate stored; slow final approach "
                                     "active — applies from next ramp stage.")
                        else:
                            try:
                                temp_now, _, _ = self.ls_backend.get_status(
                                    self.params["sensor"])
                                tgt = self._current_target
                                new_rate, cap_msg = capped_rate(
                                    updates["rate"], temp_now,
                                    tgt if tgt is not None else temp_now,
                                    self.params, "Live")
                                if cap_msg:
                                    self._put_gui_msg("log", text=cap_msg)
                                new_rate = self._ls_rate(new_rate, "Live")
                                self.ls_backend.set_ramp_rate(new_rate)
                                self._current_rate = new_rate
                                self._put_gui_msg("log",
                                    text=f"Ramp rate -> {new_rate} K/min")
                            except Exception as e:
                                self._put_gui_msg("log",
                                    text=f"Ramp rate update failed: {e}")
        except queue.Empty:
            pass
        return False

    def _apply_dynamic_pid(self, target):
        if not self.params["auto_pid"]:
            return
        p, i, d = self.PID_ULTRA if target < 100.0 else self.PID_MEDIUM
        try:
            self.ls_backend.set_pid(p, i, d)
            self._put_gui_msg("log", text=f"Dynamic PID @ {target} K: P={p}, I={i}, D={d}")
        except Exception as e:
            self._put_gui_msg("log", text=f"Dynamic PID failed: {e}")

    def _log_temperature_point(self, target, measuring_flag, status=None):
        """Reads Lakeshore, checks overtemp, writes CSV row, queues plot msg.

        CRIT-1: the unused `heater=None` kwarg/parameter has been removed;
        this function always reads the heater itself via get_status().
        Raises RuntimeError if the kill switch trips.
        """
        temp, _, htr = status or self._get_status_hardened()  # HARD-2
        # Model 340: RDGST? and HTRST? ride along with every poll.
        rd_code, rd_text = self.ls_backend.last_reading_status
        ht_code, ht_text = self.ls_backend.last_heater_status
        self._last_sample_valid = (rd_code == 0)
        if rd_code != self._last_rdgst:
            self._last_rdgst = rd_code
            if rd_code:
                self._put_gui_msg("log",
                    text=f"RDGST? {self.params['sensor']} = {rd_code} ({rd_text}) "
                         f"with reading {temp:.3f} K — samples are not used for "
                         "stabilization until the status clears.")
            else:
                self._put_gui_msg("log", text="Reading status cleared (RDGST? 0).")
        if ht_code != self._last_htr_error:
            self._last_htr_error = ht_code
            if ht_code:
                # Unattended policy: log + banner + beep, no dialog.
                self._put_gui_msg("log",
                    text=f"HEATER ERROR HTRST? {ht_code:02d}: {ht_text}")
                self._put_gui_msg("status",
                    text=f"HEATER ERROR {ht_code:02d}: {ht_text}",
                    color=self.CLR_ACCENT_RED)
                self._put_gui_msg("beep", times=2)
            else:
                self._put_gui_msg("log", text="Heater error cleared (HTRST? 00).")
        if self.ls_backend.check_overtemp(temp):
            htr_ok = getattr(self.ls_backend, "last_heater_off_confirmed", True)
            if htr_ok is False:
                self._put_gui_msg("log",
                    text=f"CRITICAL: KILL SWITCH ({temp:.2f} K >= 340 K) — "
                         "HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT!")
                self._put_gui_msg("status",
                    text="HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT",
                    color=self.CLR_ACCENT_RED)
                self._put_gui_msg("beep", times=5)
            else:
                self._put_gui_msg("log",
                    text=f"!!! KILL SWITCH: {temp:.2f} K >= 340 K. Heater OFF. Aborting.")
                self._put_gui_msg("status", text="OVERTEMP ABORT", color=self.CLR_ACCENT_RED)
            self.is_running = False
            raise RuntimeError("Hard overtemperature limit reached.")
        if temp >= self.params["max_temp"]:
            # ADV-4: graceful abort well before the hard kill switch
            raise SoftLimitAbort(
                f"Soft Max Temp limit reached: {temp:.2f} K >= "
                f"{self.params['max_temp']:g} K.")
        elapsed = time.time() - self.start_time
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        phase = "PAUSED" if self._paused else (self._worker_phase or "")
        self._add_csv_row(
            self.tlog_path,
            [now_str, f"{elapsed:.2f}", f"{target:.4f}", f"{temp:.4f}",
             f"{htr:.2f}", measuring_flag,
             f"{self._current_rate:.3f}", phase, rd_code]
        )
        keeper = self._keeper()
        with keeper.lock:
            if keeper.waiting and self.tlog_path not in keeper.waiting:
                for path in list(keeper.waiting):    # the disk works: write the others now
                    keeper.append(path, "")
        # CRIT-2: heater value rides on the queue msg; no worker-side list.
        self._put_gui_msg("temp_point", t=elapsed, temp=temp, target=target,
                          measuring=measuring_flag, heater=htr)
        return temp, _, htr

    # ROWS-KEPT-1: every row is written and fsync'ed at once (HARD-3); while a
    # file is locked or the disk is full the rows wait and the run goes on.
    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = RowKeeper(self._log_rows)
            # A window that is closed while the worker hangs in a meter reading
            # saves the rows itself: one at a time.
            keeper.lock, append = threading.RLock(), keeper.append

            def locked_append(*args, **kwargs):
                with keeper.lock:
                    return append(*args, **kwargs)
            keeper.append = locked_append
            self._row_keeper = keeper
        return keeper

    def _log_rows(self, text):
        """The queue is not read before Start and after the end of a run."""
        if threading.current_thread() is threading.main_thread():
            self.log(text)
        else:
            self._put_gui_msg("log", text=text)

    @staticmethod
    def _new_csv(path, header):
        """At Start: a folder that cannot be written ends the run here,
        before the heater is on."""
        with open(path, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(header)
            fh.flush()
            os.fsync(fh.fileno())

    def _add_csv_row(self, path, values):
        text = io.StringIO()
        csv.writer(text).writerow(values)
        self._keeper().append(path, text.getvalue(), eol="\n")   # has \r\n already

    def _run_frequency_sweep(self, target_temp, done_pts, total_pts):
        """Runs the E4980A frequency sweep at one stable setpoint.
        Logs temperature (flag=1) interleaved between frequency points (§3d)."""
        # MAJ-3: timestamp prevents silent overwrite on re-run.
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = (f"{self.lcr_params['sample_name']}_{target_temp:.2f}K_"
                 f"{stamp}_FreqScan.txt")
        fpath = os.path.join(self.save_dir, fname)
        keeper = self._keeper()
        keeper.append(fpath,
                f"# Sample: {self.lcr_params['sample_name']} | T_set = {target_temp} K | "
                f"AC: {self.lcr_params['ac_bias']} V | DC: {self.lcr_params['dc_bias']} V | "
                f"APER: {self.lcr_params['aper']}\n"
                + self.lcr_backend.DATA_HEADER + "\n")
        self._worker_phase = "SWEEP"
        # HARD-2: while-loop so a frequency point can be RETRIED
        # after a comm recovery instead of abandoning the sweep.
        idx = 0
        while idx < len(self.sweep_frequencies):
            freq = self.sweep_frequencies[idx]
            if not self.is_running:
                break
            # check for stop / pid updates mid-sweep
            if self._process_cmd_queue():
                break
            if not self.is_running:
                break
            # ADV-3: skip aborts the remainder of this sweep
            if self._skip_requested:
                self._skip_requested = False
                self._put_gui_msg("log",
                    text="⏭ Remaining sweep skipped by user.")
                break
            # ADV-3: pause holds between frequency points
            next_watch = 0.0
            while self._paused and self.is_running:
                self._put_gui_msg("status",
                    text=f"PAUSED (sweep at {target_temp} K)",
                    color=self.CLR_ACCENT_GOLD)
                if self._process_cmd_queue() or not self._paused:
                    break
                if time.time() >= next_watch:    # the heater holds the setpoint
                    seen = self._watch_temperature(target_temp)
                    if seen == "end":
                        break
                    next_watch = time.time() + (
                        self.WATCH_T_S if seen == "ok" else self.LS_RETRY_S)
                time.sleep(1.0)
            if not self.is_running:
                break
            try:
                R, X, status = self.lcr_backend.perform_measurement(
                    freq, self.lcr_params["delay"]
                )
            except Exception as e:
                # HARD-2: reconnect forever, then retry THIS point
                # (was: log + abandon the rest of the sweep).
                if self._comm_recover(
                        f"E4980A measurement @ {freq:g} Hz", e,
                        watch_target=target_temp):
                    continue
                break   # stop requested during recovery
            # MIN-6 / FINAL-C-03: surface non-zero E4980A status words or
            # overload (±9.9E37); keep all raw instrument data & save status.
            overload = (abs(R) >= E4980A_OVERLOAD_THRESHOLD
                        or abs(X) >= E4980A_OVERLOAD_THRESHOLD)
            if status != 0 or overload:
                ov_tag = " [OVERLOAD ±9.9E37]" if overload else ""
                self._put_gui_msg("log",
                    text=f"⚠️ E4980A status {status}{ov_tag} @ {freq:.1f} Hz — "
                         f"{e4980a_status_note(status, overload)} (row kept, status saved)")
            vals = self.calculate_impedance_parameters(freq, R, X)
            row = [freq] + vals + [target_temp]
            keeper.append(fpath, "\t".join(f"{v:.6E}" for v in row)
                          + f"\t{int(status):d}\n")
            # Interleaved temperature log (flag=1) — §3c/§3d
            try:
                self._log_temperature_point(target_temp, measuring_flag=1)
            except SoftLimitAbort:
                raise    # ADV-4: graceful abort must reach the worker
            except RuntimeError:
                break
            done_pts += 1
            self._put_gui_msg("scan_point", freq=freq, cp=vals[4], g=vals[2],
                              progress=done_pts)
            idx += 1   # HARD-2: advance only after a completed point
        self._worker_phase = None
        self._put_gui_msg("log", text=(
            f"Sweep saved: {fname}" if fpath not in keeper.waiting else
            f"WARNING: sweep measured, but rows of {fname} still wait for the disk."))
        return done_pts

    def _close_data_file(self):
        """End of the run. After COMPLETE or ERROR, so that this banner stays."""
        if not self._finish_rows():
            self._put_gui_msg("status",
                text="ROWS NOT SAVED — free the disk, then press Start or close",
                color=self.CLR_ACCENT_RED, final=True)
            self._put_gui_msg("beep", times=5)

    def _finish_rows(self):
        """A file that is still locked gets its last rows in a second file
        (_RESCUED_) next to it. Rows that cannot be written there either (disk
        full, folder gone) stay in memory and are tried again at the next Start
        and when the window closes. -> True when nothing is left in memory."""
        with self._keeper().lock:
            return self._finish_rows_locked()

    def _finish_rows_locked(self):
        keeper = self._keeper()
        if not keeper.waiting:
            return True
        waiting, saved = dict(keeper.waiting), []
        save = keeper._save_bytes

        def save_and_note(path, data):
            save(path, data)
            saved.append(data)
        keeper._save_bytes = save_and_note
        try:
            keeper.finish()
        finally:
            keeper._save_bytes = save
        keeper.waiting = {path: data for path, data in waiting.items()
                          if not any(data is done for done in saved)}
        for path, data in keeper.waiting.items():
            keeper.log(f"WARNING: {data.count(bytes([10]))} line(s) of {os.path.basename(path)} are "
                       "still in memory (disk full or folder gone?). Free or reconnect it: they "
                       "are tried again at the next Start and when this window closes.")
        return not keeper.waiting

    def _close_window(self):
        """Close now, after one more try to save rows still in memory."""
        if not self._finish_rows() and not messagebox.askyesno(
                "Rows not saved",
                "Some measured rows could not be written yet (disk full or "
                "folder gone?). They are lost if you close now.\n\nClose anyway?",
                icon="warning", default="no"):
            return
        self.root.destroy()

    # ------------------------------------------------------------
    # Shutdown / close
    # ------------------------------------------------------------
    def _atexit_shutdown(self):
        try:
            self.ls_backend.shutdown()
        except Exception:
            pass
        try:
            self.lcr_backend.close_instrument()
        except Exception:
            pass

    _closing = False         # Stop was sent, the window waits for the worker

    def _on_closing(self):
        if self._closing:
            return
        if self.is_running:
            if messagebox.askyesno("Exit", "Sequence is running. Stop and exit?"):
                self._closing = True
                self.stop_sequence("User closed application.")
                # Non-blocking shutdown: poll for worker exit with
                # root.after instead of join() so the GUI stays alive
                # while a slow VISA read drains (was a hard freeze of
                # up to 10 s here). _atexit_shutdown remains the
                # backstop for instrument cleanup after destroy.
                self._close_deadline = time.time() + 15.0
                self._poll_worker_exit_then_destroy()
        else:
            self._close_window()

    def _poll_worker_exit_then_destroy(self):
        t = self.worker_thread
        if (
            t is not None
            and t.is_alive()
            and time.time() < self._close_deadline
        ):
            self.root.after(200, self._poll_worker_exit_then_destroy)
            return
        if t is not None and t.is_alive():
            self.log("WARNING: worker did not exit within timeout; "
                     "closing anyway (atexit will clean up instruments).")
        self._closing = False            # rows not saved: the window may stay
        self._close_window()


# ============================================================
# Entry point
# ============================================================
def main():
    if not PYVISA_AVAILABLE:
        root = tk.Tk(); root.withdraw()
        messagebox.showerror("Dependency Error",
                             "PyVISA is not installed.\n\npip install pyvisa")
        return
    root = tk.Tk()
    CombinedGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()