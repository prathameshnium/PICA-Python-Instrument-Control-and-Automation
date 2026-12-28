"""
Module: PPMS_Sync_Freq_Scan_CC34_E4980A_GUI.py
Purpose: PASSIVE temperature-synchronized dielectric spectroscopy for
         PPMS-based measurements. Keysight E4980A frequency sweep +
         Cryo-con Model 34 used STRICTLY READ-ONLY as the probe
         thermometer.

This is the Cryo-con sibling of PPMS_Sync_Freq_Scan_E4980A_GUI.py, which
stays exactly as it is for Lakeshore 350 work. Only the thermometer
differs: the scan engine, the stability logic, the timing planner, the
sequence generator and the data format are the same code, and the two
programs produce interchangeable files.

The PPMS runs its own temperature sequence — this program never talks to
the PPMS and never sends a single control command to the Cryocon (no
STOP/CONTROL/loop/setpoint/heater). The sample sits on a custom probe with large
thermal inertia: it lags the PPMS setpoint and needs extra time to
equilibrate after the PPMS itself has settled. The run is:

  0. INITIAL SLEEP — optional ONE-TIME fixed wait at Start (e.g.
                     3 h 30 min while the PPMS does its first big
                     cooldown). Checkbox + duration; not per step.
  Then, per temperature in the schedule list:
  1. WAIT_STABLE   — active stabilization detection from the probe
                     thermometer alone (rolling window; three selectable
                     criteria, see below).
  2. SCAN          — full 40 Hz – 2 MHz frequency sweep (identical scan
                     engine and data format as
                     Step_Frequency_Scan_E4980A_GUI.py).

Stability criteria (radio selectable):
  - Band around target : every reading in the window within ±Tolerance
                         of the schedule target AND |drift| ≤ limit.
  - Flatness           : window peak-to-peak ≤ 2×Tolerance AND |drift|
                         ≤ limit — self-referenced, immune to the
                         (unknown) probe-vs-PPMS temperature offset.
                         A coarse "Target guard" (±K, 0 = off) rejects
                         stabilization at the WRONG setpoint (e.g. a
                         misjudged sleep time left the PPMS at the
                         previous temperature).
  - Flatness + band    : both checks (DEFAULT since v1.3).

Timing intelligence:
  - Live scan-duration estimate from the sweep parameters (aperture,
    per-point delay, VISA overhead, low-frequency period limit);
    replaced by the MEASURED mean per-point time after the first sweep.
  - "Generate PPMS plan" works BEFORE the run, with no
    instruments connected: per setpoint it shows
        suggested PPMS wait = stability window + estimated scan + Margin
    so the PPMS sequence can be written up front.
  - During the run each row is replaced by measured values:
        suggested PPMS wait = probe settle time + scan time + Margin
    (settle is measured from the end of the previous scan — i.e. from
    when the PPMS started moving — to declared stability). Suggestions
    appear live in the "Timing / PPMS Suggestions" tab and in the
    TimingLog CSV, so the next run of the same sequence can be
    tightened.
  - If the sample temperature leaves the stability band DURING a sweep
    (PPMS moved on too early), the sweep still completes but the step
    is flagged (TempDriftDuringScan) in the timing log — flag-only
    policy for unattended runs.
  - The same button is also the clock-time planner: enter the sequence
    start and desired end time (24h or AM/PM) and it back-solves the PPMS
    ramp rate for the N-1 ramps between setpoints —
        rate = sum(|dT|) / (available - initial sleep - N x wait)
    then shows ramping / stabilizing / initial-delay / total and the
    projected finish clock. Clamped to Max rate (default 8 K/min)
    with an achievable-end warning when the window is too tight.

Architecture (inherited from Step_Frequency_Scan_E4980A_GUI.py v1.4):
  - Single GUI thread, single hardware worker thread. Worker owns BOTH
    instruments; no VISA access from the Tk thread.
  - Two message queues: cmd_queue (GUI->worker), gui_queue (worker->GUI).
  - Throttled plot redraw (FRZ-1), display decimation (FRZ-2), beep via
    gui_queue (FRZ-3), bounded queue drain (FRZ-4).
  - VISA read retry with device clear (REL-1).
  - Crash-safe finally block + atexit.
Self-contained by design: PICA programs never import from each other;
shared logic is embedded as a copy.

============================================================
v1.1 — 2x2 PLOT GRID + PERSISTENT SPECTRUM
============================================================
  UI-3   Temperature, Cp and G now live in ONE figure on a single
         canvas ("Plots" tab): temperature spans the left column,
         Cp/G stack in the right column — no more toggling between
         the two plot tabs. The Timing / PPMS Suggestions table
         keeps its own tab.
  UI-4   The completed Cp/G spectrum PERSISTS on screen, titled with
         its measurement temperature, through the entire wait for
         the next PPMS setpoint. `scan_reset` moved from the top of
         the schedule loop to the moment the sweep starts (so the
         plot is cleared only when new points are imminent); a new
         `scan_done` message marks the held spectrum as
         "Last scan: <T> K".

============================================================
v1.2 — EDITABLE PER-STEP PPMS SEQUENCE BUILDER
============================================================
  UI-5   The "Timing / PPMS Suggestions" tab is now an editable PPMS
         sequence guide (planning aid — this program still never
         commands the PPMS). Each setpoint carries its OWN ramp rate
         and wait/soak; double-click a Rate or Wait cell to edit, or
         use "Set all" at the top of a column to change the whole
         column at once. An "Initial wait" sits at the top and the
         Total + projected finish clock recompute live as you edit.
         Default rates are temperature-aware (slower below 100 K) and
         clamped to the Max rate. During a run the MEASURED PPMS wait
         replaces each row's wait in place. Timer meridiem now defaults
         to AM/PM instead of 24h.

============================================================
v1.3 — UNATTENDED-RUN HARDENING (power cuts / comm errors)
============================================================
  HARD-1 Durable data writes: every row (TempLog CSV, TimingLog CSV
         and the per-scan data file) is now written open/append/close
         with flush + os.fsync, so a sudden power cut cannot lose
         OS-buffered rows. A disk/share hiccup buffers rows in memory
         and retries them on every subsequent write — measured data
         is never silently dropped (pattern from
         Temprature_Scan_Passive_E4980A_GUI.py).
  HARD-2 Comm errors retry forever: a failed thermometer or E4980A
         query no longer kills the run. The worker reconnects with
         escalating backoff (5 → 10 → 30 → 60 s cap) and resumes at
         the exact point it left off — the E4980A re-init restores
         the full configuration (RX mode, aperture, ALC, corrections,
         bias re-ramp) even after an instrument power-cycle. Stop
         stays responsive throughout. LCR VISA timeout lowered
         60 s → 15 s so a hung bus is detected quickly.
  HARD-3 Windows keep-awake (SetThreadExecutionState) during a run so
         the PC cannot sleep mid-sequence; released when idle.
  HARD-4 Defaults tuned for the PPMS probe: criterion = Flatness +
         band, Tolerance ±0.5 K, stabilization timeout 90 min
         (timeout proceeds with the sweep and flags the step).

============================================================
v1.4 — UNATTENDED POLICY + VALIDATED .seq EXPORT
(backported from PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py)
============================================================
  UNAT-1 No modal dialogs during/after a run: the sequence-complete
         messagebox is gone (it blocked the GUI queue pump — logs,
         plots, worker_done — until someone clicked OK, and runs
         execute overnight/holidays with nobody in the lab).
         Completion = console log + banner + beep only.
  SEQ-1  "Export .seq…" on the Timing / PPMS Suggestions tab renders
         the editable per-step plan (each row's rate and wait) into a
         real MultiVu sequence:
             TMP TEMP <K> <K/min> <mode> + WAI WAITFOR <wait> 1 0 0 0 0
         with a TMP approach toggle (No overshoot (1) default, as the
         reference Dielectric_Fscan.seq; Fast settle (0) selectable).
         The first setpoint (no ramp row) uses the temperature-aware
         default rate.
  SEQ-2  validate_ppms_seq(): every exported line is checked against
         the exact MultiVu grammar with PPMS value ranges (T <= 400 K,
         rate <= 20 K/min) BEFORE the file can be saved — a faulty
         sequence ruins an unattended run.
  SAFE-1 One-time loud console warning + beep if the sample reads
         above 340 K (this program is read-only and cannot act).
  SMART-1 Cooldown-end detection for the initial sleep (checkbox, ON
         by default per user decision): the sleep ends as soon as the
         probe dips below "Base arm" (default 30 K) and then rises
         2 K off its observed minimum, held for 3 min (median-of-5
         filtered) — i.e. the PPMS has finished its first cooldown
         and is moving to the first setpoint. The timed sleep stays
         as a fallback ceiling. Same "definitely sure" detector as
         the Master module.
  RATE-1 Sequence-plan default ramp rate is now a flat 1 K/min for
         all setpoints, matching the reference Dielectric_Tscan.seq /
         Dielectric_Fscan.seq (the PPMS owns the ramp; the old
         temperature-tiered 0.5/1/2 K/min defaults were for the
         LN2-dewar Lakeshore rig). Still clamped to Max rate and
         per-cell editable.
  FIX-1  The left "Timing & PPMS Suggestion" planner and the right
         "Timing / PPMS Suggestions" table now always agree:
         'Generate PPMS plan' RESETS the table to the computed plan
         (stale cell edits no longer survive it), writes the solved
         ramp rate into every ramp row, stores waits unrounded (was
         a 0.01-min rounding drift), and mirrors a DISABLED initial
         sleep as a zero initial wait. Same rates + same waits +
         same initial wait = identical Total and projected finish
         on both sides.

============================================================
v1.5 — DOUBLE-START RACE FIX + ASCII-SAFE .seq
============================================================
  HARD-5 start_sequence() now has a re-entry guard, and
         sequence_complete no longer re-enables the UI — only
         worker_done does. Previously the Start button came back
         while the worker was still in its finally block closing
         instruments (bias ramp-down takes seconds); a click in
         that window launched a SECOND worker onto the same VISA
         sessions.
  SEQ-3  Exported .seq files are now guaranteed pure ASCII:
         MultiVu/DynaCool reads .seq as ANSI, so the em-dash in
         the initial-wait REM note rendered as mojibake in the
         sequence editor. The note is reworded symbol-free and
         validate_ppms_seq() now rejects ANY non-ASCII character
         on any line (comments included), catching hand-edits too.

============================================================
v1.6 — TEMPERATURE-DEPENDENT TOLERANCE (low-T probe offset)
============================================================
  TOL-1  Measured 2026-07-18: the probe settles ABOVE the PPMS
         setpoint at low T (~1.15 K at 30 K, ~1.0 at 40 K, ~0.55
         at 50 K, ~0.3 at 60–70 K) — constant heat leak vs falling
         link conductance. One fixed tolerance either fails the
         band check down low or is too loose up high, and nobody
         can raise it live overnight. New "Tolerance varies with
         T" table (ON by default; presets "Safe (recommended)" /
         "As used 2026-07-18" / Custom): linear between entries,
         held above the top entry, slope-extrapolated (cap 3 K,
         logged) below the lowest, effective Tol = max(base Tol,
         table). Applies to the band check, flatness (2×tol), the
         plotted band and the mid-sweep drift flag; the DRIFT
         LIMIT is deliberately untouched — it stays the
         offset-immune "still equilibrating" guard.

============================================================
v1.7 — DATED CLOCK PLANNER + EXPLICIT LOW-T TOLERANCES
============================================================
  DATE-1 The Start / End (est.) clock planner now also asks for the
         DATE (YYYY-MM-DD next to each time). Start date defaults to
         today ("Now" refreshes it); End date may be left blank,
         meaning the first occurrence of that clock time after Start
         (the old cross-midnight behavior). With the End date filled
         the window is exact and may exceed 24 h (holiday plans).
         Projected finishes are shown with the day whenever they land
         on a different date than Start.
  TOL-2  The tolerance presets now spell out 20 K and 25 K (and every
         other point actually used) EXPLICITLY instead of relying on
         below-table extrapolation, so they are directly editable:
         "Safe (recommended)" gains 20:1.8, 25:1.65 — numerically
         identical to what the old extrapolation produced, now
         visible in the entry. Base Tolerance default 0.5 → 0.4
         (matches the table's high-T floor). What happens BETWEEN
         entries stays spelled out live by the preview label
         (linear interpolation, e.g. 35 K → ±1.35).
  SEQ-3  Default TMP approach for exported .seq steps is now
         "Fast settle (0)" (user decision 2026-07-19; "No overshoot
         (1)" — the reference-sequence value — stays selectable).

============================================================
v1.8 — DESYNC RECOVERY (Ref-A Fscan-at-Tstep forensic, 2026-07-23)
============================================================
Root cause fixed here: on the 2026-07-17..19 run the PPMS advanced
its .seq every 25 min while this scanner waited up to 90 min per
step — above ~205 K the scanner fell behind and every scan file was
labelled with the scanner's own (stale) setpoint. The sample was
always PPMS-controlled; only the labels were wrong.
  DATA-1   Scan files now record the MEASURED probe temperature:
           the per-row column is T_sample(K) (read right after each
           frequency point); the commanded setpoint appears ONLY in
           the '#' comment header (T_set = …). After the sweep a
           second TOP comment line (no footers — user decision) is
           inserted atomically with the median measured T and its
           deviation from T_set. A label can never again silently
           desync from reality.
  RESYNC-1 "Re-sync to PPMS on timeout" checkbox (OFF by default).
           When a stabilization timeout fires and the measured T sits
           closer to a LATER schedule setpoint than to the current
           one, the scanner jumps its step counter forward to that
           setpoint (skipped steps are logged as SKIPPED-resync in
           the TimingLog) and re-runs stability detection there —
           staying in lockstep with a PPMS that ran ahead. With the
           box off, the old proceed-anyway behavior stands, but see
           DESYNC-1.
  DESYNC-1 Unconditional desync alarm: whenever a stabilization wait
           ends (stable OR timeout) with the measured T further from
           the target than the guard (or 2×tol when guard is off),
           the log gets a loud MISLABEL-RISK banner + beep. No modal
           dialogs (unattended-run policy).
  GLITCH-1 Probe readings are validated before use: T ≤ 1 K (the
           Lake Shore 0.000-K dropout) or a jump > 20 K in one poll
           is treated as an INVALID READ — logged in the TempLog
           with phase '|GLITCH', never fed to the stability window,
           the drift fit, or the scan rows. A genuine step change is
           accepted once two consecutive readings agree (±2 K).
  AGNOS-1  "Setpoint-agnostic" mode (OFF by default): no schedule at
           all — the scanner watches the probe, detects each plateau
           by SELF-referenced flatness (peak-to-peak ≤ 2×tol at the
           window mean) + drift over the window, scans it, and labels
           the file with the measured MEDIAN temperature. A new
           plateau must sit ≥ Min ΔT (default 2 K) from the last
           scanned one. Nothing can desync because there is no step
           counter; the PPMS owns the plan entirely. Runs until Stop.
  DWELL-1  The sequence builder gains "Wait varies with T" (T:min
           pairs, same syntax as the tolerance table): per-step
           WAITFOR defaults become max(planner suggestion, table
           value), so the exported .seq under-waits nowhere — the
           run's own TimingLog suggested ~40 min above 200 K where
           the old flat 25 min dwell caused the runaway.
  RATE-2   Slope-matched default ramp rates from the measured probe
           response (Ref-A TempLog): 0.8 K/min below 120 K, 0.5 for
           120-150 K, 0.3 K/min above 150 K (the probe cannot follow
           faster there — the old 1-3 K/min only built lag). Tier
           picked by the warmer end of each ramp: direction-neutral,
           so DESCENDING (cooling) schedules get the same rates.
  TOL-3    "Safe" preset 20/25 K tolerances widened to 3.0/2.5 K
           (user decision — old 1.8/1.65 too tight near base T).
  TIME-1   Stabilization Timeout default 90 → 35 min. Design rule
           from the forensic: the timeout clock starts when the
           stability wait begins (right after the previous sweep),
           and its value must stay below ONE PPMS step period
           (ramp + WAITFOR) minus the scan time — the 90-min value
           let the scanner fall 3+ steps behind per timeout. On
           every .seq export the log prints the matched timeout
           computed from that actual plan.
  FNAME-1  Scan filenames (both modes) carry the MEASURED temperature,
           with 'p' as the decimal mark (Sample_80p05K_<stamp>_
           FreqScan.txt — a dot inside the stem reads as a bogus
           extension to some tools). The file is created under a
           provisional name from the start-of-sweep reading and
           atomically renamed to the sweep MEDIAN on completion; the
           commanded setpoint appears only in the '#' header.
  COOL-1   Verified direction-neutral for cooling runs (descending
           setpoint ladders): stability, guard, resync, plateau
           separation and drift checks all use |differences|; the
           smart-sleep warming detector cannot false-fire on a warm
           start (it must first dip below the arm temperature).

============================================================
v1.8-CC34 — CRYO-CON MODEL 34 SIBLING (29 Aug 2026)
============================================================
Derived from PPMS_Sync_Freq_Scan_E4980A_GUI.py v1.8. That file is
unchanged and stays the Lakeshore 350 program; this one is its
Cryo-con sibling, not a replacement. Everything below is forced by
the instrument:

  CC34-1  Thermometry is a Cryo-con Model 34. The reading command is
          'INPUT? <ch>' rather than 'KRDG? <ch>', and the reply is
          parsed by parse_cryocon_number() instead of float(): a
          Model 34 can answer '77.350K' (trailing unit), a run of
          dashes (sensor fault) or a run of dots (reading off the
          sensor's calibration curve), and a bare float() turned all
          three into a dead worker thread.
  CC34-2  The input channel is verified at Start. INPUT? reports in
          each channel's own display units, so a channel left in C
          or F would log wrong numbers against every point of a
          multi-day run. 'INPUT <ch>:UNITS?' must answer K, and the
          channel must return a live reading, before the run begins.
  CC34-3  The instrument is chosen by identity, never by address.
          The Cryocon was at GPIB0::12 on 29 Aug 2026 (address 23
          since 3 Sep 2026) and the Lakeshore 350 answers on
          GPIB1::12 — the Cryo-con's own factory address — so an
          address-based pick would index a
          whole run by the wrong instrument's temperature. Connect
          refuses anything whose *IDN? is not a Cryo-con.
  CC34-4  Opening is retried and all traffic is paced. On a Rev
          3.03A unit the first '*IDN?' after a bus scan could time
          out inside viWrite; a settle delay, three attempts and a
          minimum gap between operations fix it. GPIB device clear
          is NOT used: the Cryo-con guide does not document its
          effect (ALLOW_DEVICE_CLEAR_ON_RETRY, off).
  CC34-5  A sensor-status reply is an INVALID READING, not a comm
          error. The instrument answered; the sensor did not.
          get_temperature() returns NaN, GLITCH-1 flags the point
          '|GLITCH' in the TempLog and the run carries on — where
          raising would have sent the retry-forever reconnect loop
          spinning for the rest of the night on a fault reconnecting
          cannot cure.
  CC34-6  Still strictly read-only, and more strictly than before:
          the backend has no write() path at all. No *RST (on a
          Cryocon that is a ~15 s hardware reset to power-up
          defaults), no STOP, no CONTROL, no loop, heater, range or
          setpoint command. Whatever is driving the cryostat is
          untouched from Start to Stop.
  CC34-7  The VISA scan no longer probes serial resources and no
          longer forces "\n" terminations on the instruments it
          identifies: the Cryocon's GPIB port frames lines with EOI
          and no EOS character.
  CC34-8  A bad reading is RETRIED, not spent. Sensor-status
          replies, a range switch and a lone garbage spike all
          clear on their own, usually within a second, so a
          reading that fails validation is re-read in place
          (three times inside one poll, then for up to
          INVALID_READ_RETRY_S) before the point is given up
          on. Past that, every later poll retries as well, so
          a longer outage still recovers on its own with
          nobody in the lab. Comm errors retry FOREVER, as
          they always did (HARD-2). The per-poll window is
          bounded and degrades to one quick re-read once the
          sensor looks genuinely down: readings are
          interleaved between frequency points, so an
          unbounded wait would stretch every sweep and walk
          the scanner out of step with the PPMS.
  ISSUE53-AB  Issue #53 A/B defaults (v1.9-CC34), defaults only, no
           logic change: Setpoint-agnostic mode (AGNOS-1) is now
           ON by default; the Wait-vs-T dwell table default is
           "200:10, 310:20" (was "200:30, 210:40, 310:45").
           The first .seq ramp (initial cooldown to the first
           setpoint, which has no Rate cell) now defaults to
           INITIAL_COOL_RATE_DEFAULT = 3 K/min, still clamped to
           Max rate (was the RATE-2 tier, 0.3/0.5/0.8 K/min).
"""

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog
import os
import re                        # SEQ-2: sequence grammar validation
import time
import math
import queue
import threading
import atexit
import traceback
import platform
import ctypes                    # HARD-3: Windows keep-awake during a run
from datetime import datetime, date, timedelta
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
    import winsound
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
# Timing helpers
# ============================================================
def parse_duration_min(text):
    """Parse a schedule duration into MINUTES.

    Accepts plain minutes ("210", "12.5") or clock style "H:MM" /
    "H:MM:SS" ("3:30" -> 210 min). Raises ValueError on garbage.
    """
    s = str(text).strip()
    if not s:
        return 0.0
    if ":" in s:
        parts = s.split(":")
        if len(parts) == 2:
            h, m = parts
            return float(h) * 60.0 + float(m)
        if len(parts) == 3:
            h, m, sec = parts
            return float(h) * 60.0 + float(m) + float(sec) / 60.0
        raise ValueError(f"Duration '{s}' must be minutes, H:MM or H:MM:SS.")
    if not math.isfinite(float(s)):          # "inf" and "nan" are numbers for float()
        raise ValueError(f"Duration '{s}' must be minutes, H:MM or H:MM:SS.")
    return float(s)


def fmt_hms(seconds):
    """Seconds -> 'H:MM:SS' (floored at 0)."""
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def parse_clock_minutes(text, meridiem="24h"):
    """'H:MM' (+ AM/PM combobox choice) -> minutes since midnight.

    meridiem '24h': hours 0-23. 'AM'/'PM': 12-hour style where
    12 AM -> 0 h and 12 PM -> 12 h. Raises ValueError on garbage.
    """
    s = str(text).strip()
    if ":" not in s:
        raise ValueError(f"Time '{s}' must be H:MM.")
    h_str, m_str = s.split(":", 1)
    h, m = int(h_str), int(m_str)
    if not (0 <= m <= 59):
        raise ValueError(f"Minutes in '{s}' must be 00-59.")
    if meridiem in ("AM", "PM"):
        if not (1 <= h <= 12):
            raise ValueError(f"Hour in '{s}' must be 1-12 for {meridiem}.")
        h = h % 12 + (12 if meridiem == "PM" else 0)
    elif not (0 <= h <= 23):
        raise ValueError(f"Hour in '{s}' must be 0-23 (24h).")
    return h * 60 + m


def fmt_clock(minutes):
    """Minutes since midnight (any float, wrapped mod 24 h) -> 'H:MM AM/PM'."""
    total = int(round(minutes)) % (24 * 60)
    h24, m = divmod(total, 60)
    ampm = "AM" if h24 < 12 else "PM"
    h12 = h24 % 12 or 12
    return f"{h12}:{m:02d} {ampm}"


def parse_date_opt(text):
    """DATE-1: '' -> None; 'YYYY-MM-DD' -> datetime.date.
    Strict ISO so a typo fails loudly at plan time instead of silently
    shifting the window by a day."""
    s = str(text).strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"Date '{s}' must be YYYY-MM-DD "
                         f"(e.g. {date.today():%Y-%m-%d}).")


def resolve_start_end(start_min, end_min, start_date=None, end_date=None):
    """DATE-1: clock minutes + optional dates -> (start_dt, end_dt).

    start_date None -> today. end_date None -> the first occurrence of
    the end clock time after Start (the pre-date cross-midnight
    behavior); identical times then still error, because a 24 h window
    needs an explicit End date. With both dates the window is exact and
    may span any number of days; End must be after Start."""
    d0 = start_date if start_date is not None else date.today()
    day0 = datetime.combine(d0, datetime.min.time())
    start_dt = day0 + timedelta(minutes=float(start_min))
    if end_date is not None:
        end_dt = (datetime.combine(end_date, datetime.min.time())
                  + timedelta(minutes=float(end_min)))
        if end_dt <= start_dt:
            raise ValueError("End date/time is not after Start.")
    else:
        if int(end_min) == int(start_min):
            raise ValueError("Start and End times are identical — "
                             "fill the End date for a 24 h+ window.")
        end_dt = day0 + timedelta(minutes=float(end_min))
        if end_dt < start_dt:
            end_dt += timedelta(days=1)
    return start_dt, end_dt


def fmt_clock_dt(dt, ref=None):
    """DATE-1: datetime -> 'H:MM AM/PM', plus ' (Sun 20 Jul)' whenever
    dt falls on a different day than ref — a projected finish must
    never be ambiguous about which day it lands on."""
    txt = fmt_clock(dt.hour * 60 + dt.minute)
    if ref is not None and dt.date() != ref.date():
        txt += dt.strftime(" (%a %d %b)")
    return txt


# Per-point timing model for the E4980A sweep (used until real data
# replaces it). t_meas = max(base, cycles/f): apertures have a fixed
# floor but are period-limited at low frequency (dominates < ~1 kHz).
APER_MEAS_MODEL = {          # aperture -> (base_s, cycles)
    "SHOR": (0.02, 1.0),
    "MED": (0.09, 4.0),
    "LONG": (0.85, 32.0),
}
VISA_OVERHEAD_S = 0.25       # :FREQ + :TRIG:IMM + *OPC? + :FETC? round trips
TEMP_LOG_S = 0.10            # one interleaved INPUT? per frequency point


def estimate_scan_seconds(freqs, freq_delay, aper):
    """Model estimate of one full frequency sweep, in seconds."""
    base, cycles = APER_MEAS_MODEL.get(aper, APER_MEAS_MODEL["MED"])
    total = 0.0
    for f in freqs:
        total += freq_delay + max(base, cycles / max(float(f), 1.0)) \
                 + VISA_OVERHEAD_S + TEMP_LOG_S
    return total


# ============================================================
# SEQ-1/SEQ-2: MultiVu sequence rendering + strict validation
# (embedded copy from PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py —
# PICA programs never import from each other)
# ============================================================
def render_fscan_seq(sample, steps, mode, initial_note=None,
                     initial_wait_s=0.0):
    """Render the per-step plan into a MultiVu sequence, in the exact
    line format of the reference Dielectric_Fscan.seq:
        TMP TEMP <target K> <rate K/min> <mode>
        WAI WAITFOR <wait s> 1 0 0 0 0     (temperature-stable + delay)
    When initial_wait_s > 0, step 1 emits WAI WAITFOR <init s> 0 0 0 0 0
    before its stable WAITFOR so the PPMS holds at setpoint 1 through the
    plan's Initial wait (overlapping the initial ramp from sequence start,
    matching PICA's initial sleep) before step 1's normal dwell begins.
    steps: [(target_K, rate_K_per_min, wait_s), ...]
    mode:  TMP approach — 0 fast settle, 1 no overshoot (reference).
    """
    L = []
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    L.append(f"REM ==== PICA PPMS-Sync Fscan plan | sample: {sample} | "
             f"generated {stamp} ====")
    if initial_note:
        L.append(f"REM {initial_note}")
    init_s = (int(round(initial_wait_s))
              if initial_wait_s and initial_wait_s > 0 else 0)
    for i, (target, rate, wait_s) in enumerate(steps, 1):
        L.append(f"REM -- step {i}: {target:g} K --")
        L.append(f"TMP TEMP {target:.6f} {rate:.6f} {int(mode)}")
        if i == 1 and init_s > 0:
            L.append(f"WAI WAITFOR {init_s} 0 0 0 0 0")
        L.append(f"WAI WAITFOR {int(round(wait_s))} 1 0 0 0 0")
    L.append("REM ==== End of Fscan plan ====")
    return "\n".join(L) + "\n"


# MultiVu is unforgiving: one malformed line ruins an unattended run.
# The validator accepts general decimal formatting (a hand-edited
# "25.5" is as valid as the generator's "25.500000") but rejects any
# line whose SHAPE or VALUES a PPMS could not execute.
SEQ_TMP_RE = re.compile(
    r"^TMP TEMP (\d+(?:\.\d+)?) (\d+(?:\.\d+)?) ([01])$")
SEQ_FLD_RE = re.compile(
    r"^FLD FIELD (-?\d+(?:\.\d+)?) (\d+(?:\.\d+)?) ([0-2]) ([01])$")
SEQ_WAI_RE = re.compile(
    r"^WAI WAITFOR (\d+(?:\.\d+)?) ([01]) ([01]) ([01]) ([01]) ([01])$")

PPMS_MAX_TEMP_K = 400.0        # PPMS temperature range ends at 400 K
PPMS_MAX_TRATE = 20.0          # PPMS max temperature rate (K/min)
PPMS_MAX_FIELD_OE = 160000.0   # generous: covers any PPMS magnet


# ============================================================
# SEQ-LOG-1 (21 Dec 2026): MultiVu "Log PPMS Data" start line at the top
# of every exported .seq. The exact form was saved from the lab
# DynaCool's Sequence Editor:
#   LOG 0 1 13.00 1022 4194303 0 "<path>.dat" "Title" "Comment" ""
# The numbers are the logging settings chosen in the MultiVu dialog and
# are copied as saved (not interpreted). Only the file path, Title and
# Comment change: <sample>_PPMS_Log.dat next to the .seq, Title = sample
# name, Comment = program + AC/DC bias as entered. MultiVu needs no stop
# line. Opt-out: the "Start PPMS data log" checkbox (on by default).
# ============================================================
SEQ_LOG_PREFIX = "LOG 0 1 13.00 1022 4194303 0"
SEQ_LOG_RE = re.compile(
    r'^LOG 0 1 13\.00 1022 4194303 0 '
    r'"((?:[A-Za-z]:\\|\\\\)[^"]*\.dat)" "([^"]*)" "([^"]*)" ""$')


def _seq_ascii(text):
    """ASCII-only, quote-free, single-spaced text for a .seq field."""
    s = str(text).encode("ascii", "ignore").decode("ascii")
    return " ".join(s.replace('"', "'").split())


def ppms_log_path(seq_path, sample):
    """<folder of the .seq>\\<sample>_PPMS_Log.dat, Windows separators."""
    p = str(seq_path).replace("/", "\\")
    folder = p.rsplit("\\", 1)[0] if "\\" in p else ""
    stem = re.sub(r'[<>:"/\\|?*]', "_", _seq_ascii(sample)).strip(" .")
    name = f"{stem or 'Sample'}_PPMS_Log.dat"
    return f"{folder}\\{name}" if folder else name


def ppms_log_comment(program, ac_bias, dc_bias):
    """Comment field from the values entered in the GUI."""
    return f"PICA {program} | AC {ac_bias} V, DC {dc_bias} V"


def render_ppms_log_line(log_path, title, comment):
    return (f'{SEQ_LOG_PREFIX} "{_seq_ascii(log_path)}" '
            f'"{_seq_ascii(title)}" "{_seq_ascii(comment)}" ""')


def apply_ppms_log_line(text, log_line):
    """Put log_line right after the leading REM header (first line),
    replacing any LOG line already in the sequence."""
    lines = [ln for ln in text.splitlines()
             if not ln.strip().startswith("LOG ")]
    at = 1 if lines and lines[0].lstrip().startswith("REM") else 0
    lines.insert(at, log_line)
    return "\n".join(lines) + "\n"


def validate_ppms_seq(text):
    """Check every line of a MultiVu sequence against the exact grammar
    of the reference sequences. Returns a list of error strings (empty
    list = the sequence is safe to save). Comment lines (REM), disabled
    lines (! prefix), MES remarks and blank lines are passed through.
    Every line (comments included) must be pure ASCII: MultiVu/DynaCool
    reads .seq files as ANSI, so a UTF-8 em-dash or arrow turns into
    mojibake in the sequence editor."""
    errors = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        if not raw.isascii():
            bad = "".join(sorted({ch for ch in raw if not ch.isascii()}))
            errors.append(f"line {lineno}: non-ASCII character(s) {bad!r} "
                          f"- DynaCool reads .seq as ANSI and will "
                          f"garble them: {raw!r}")
            continue
        s = raw.strip()
        if not s or s.startswith(("REM", "!", "MES")):
            continue
        m = SEQ_TMP_RE.match(s)
        if m:
            temp, rate = float(m.group(1)), float(m.group(2))
            if not (0.0 < temp <= PPMS_MAX_TEMP_K):
                errors.append(f"line {lineno}: temperature {temp:g} K "
                              f"outside PPMS range (0, {PPMS_MAX_TEMP_K:g}]"
                              f": {s!r}")
            if not (0.0 < rate <= PPMS_MAX_TRATE):
                errors.append(f"line {lineno}: temperature rate {rate:g} "
                              f"K/min outside (0, {PPMS_MAX_TRATE:g}]: {s!r}")
            continue
        m = SEQ_FLD_RE.match(s)
        if m:
            field, rate = float(m.group(1)), float(m.group(2))
            if abs(field) > PPMS_MAX_FIELD_OE:
                errors.append(f"line {lineno}: field {field:g} Oe beyond "
                              f"±{PPMS_MAX_FIELD_OE:g} Oe: {s!r}")
            if rate <= 0:
                errors.append(f"line {lineno}: field rate must be "
                              f"positive: {s!r}")
            continue
        if SEQ_WAI_RE.match(s):
            continue
        if s.startswith("LOG "):
            # SEQ-LOG-1: only the exact saved MultiVu form is accepted.
            if not SEQ_LOG_RE.match(s):
                errors.append(f"line {lineno}: LOG line does not match "
                              f"the saved MultiVu 'Log PPMS Data' form "
                              f"({SEQ_LOG_PREFIX} \"<X:\\path.dat>\" "
                              f"\"<title>\" \"<comment>\" \"\"): {s!r}")
            continue
        errors.append(f"line {lineno}: does not match any known MultiVu "
                      f"command (TMP TEMP / FLD FIELD / WAI WAITFOR / LOG / "
                      f"REM / MES / !): {s!r}")
    return errors


# ============================================================
# TOL-1: temperature-dependent stability tolerance
# (the probe settles ABOVE the PPMS setpoint at low T — measured
# 2026-07-18: ~1.15 K high at 30 K, ~1.0 at 40 K, ~0.55 at 50 K,
# ~0.3 at 60–70 K, small above 100 K — so a single tolerance either
# fails the band check at low T or is too loose at high T)
# ============================================================
TOL_TABLE_PRESETS = {
    # observed offset + ~0.3 K cushion, settling to the overnight-safe
    # 0.4. TOL-2: 20 K and 25 K are EXPLICIT entries (numerically what
    # the below-table extrapolation used to produce) so they can be
    # edited directly instead of being implied.
    # TOL-3 (2026-07-23): 20/25 K widened to 3.0/2.5 (user decision) —
    # the probe offset near base T plus PPMS settling wander made the
    # old 1.8/1.65 too tight in practice.
    "Safe (recommended)":
        "20:3.0, 25:2.5, 30:1.5, 40:1.2, 50:0.8, 60:0.55, "
        "70:0.45, 100:0.4",
    # exactly the values used attended on 2026-07-18 (thin cushion);
    # 20/25 K spelled out flat, matching the old flat extrapolation
    "As used 2026-07-18":
        "20:1.2, 25:1.2, 30:1.2, 40:1.2, 50:1.0, 60:0.5, "
        "70:0.4, 100:0.4",
}
TOL_EXTRAP_CAP_K = 3.0   # ceiling for below-table extrapolation


def parse_tol_table(text):
    """'30:1.5, 40:1.2, …' -> sorted [(T_K, tol_K), …].
    Raises ValueError on garbage, duplicate temperatures or
    non-positive tolerances — a bad table must fail loudly at Start,
    never silently mid-run."""
    pairs = []
    for tok in str(text).replace(";", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        if ":" not in tok:
            raise ValueError(f"Tolerance table entry '{tok}' must be "
                             "T:tolerance (e.g. 30:1.5).")
        a, b = tok.split(":", 1)
        T, tol = float(a), float(b)
        if tol <= 0:
            raise ValueError(f"Tolerance at {T:g} K must be positive.")
        pairs.append((T, tol))
    if not pairs:
        raise ValueError("Tolerance table is empty.")
    pairs.sort()
    temps = [p[0] for p in pairs]
    if len(set(temps)) != len(temps):
        raise ValueError("Tolerance table has duplicate temperatures.")
    return pairs


def tol_from_table(table, target, base_tol):
    """Effective tolerance at a target temperature.

    Inside the table: linear interpolation. Above the top entry: hold
    the last value. Below the lowest entry: extrapolate the slope of
    the two lowest entries (the probe offset keeps growing toward
    base), never below the lowest entry and capped at
    TOL_EXTRAP_CAP_K. The result is never below base_tol — the table
    can only widen the tolerance, not tighten it."""
    if not table:
        return float(base_tol)
    temps = [t for t, _ in table]
    tols = [v for _, v in table]
    if target >= temps[-1]:
        v = tols[-1]
    elif target <= temps[0]:
        v = tols[0]
        if target < temps[0] and len(table) >= 2:
            slope = (tols[1] - tols[0]) / (temps[1] - temps[0])
            v = tols[0] + slope * (target - temps[0])
            v = min(max(v, tols[0]), TOL_EXTRAP_CAP_K)
    else:
        v = float(np.interp(target, temps, tols))
    return max(float(base_tol), float(v))


# ============================================================
# GLITCH-1: probe-reading validation thresholds
# (the Ref-A run logged 39 stray 0.000 K reads plus a few non-zero
# garbage spikes — brief Lake Shore glitches, never real temperature)
# ============================================================
GLITCH_LOW_K = 1.0       # PPMS base T is 1.8 K; anything ≤ 1 K is a dropout
GLITCH_JUMP_K = 20.0     # > 20 K in one ~2 s poll is physically impossible
GLITCH_CONFIRM_K = 2.0   # two consecutive "jumped" reads this close = real


# ============================================================
# CC34-8: invalid-read retry (transient faults clear themselves)
# ============================================================
# A Cryo-con can spoil a single poll without anything being wrong for
# long: it answers with dashes while an input range switches, with dots
# for a reading that has briefly wandered off the sensor's calibration
# curve, and a noisy cable can produce one garbage value. All of those
# clear on their own, usually within a second, so a reading that fails
# GLITCH-1 validation is RE-READ rather than spent. Only if it is still
# bad after the window below does the point get flagged; every later poll
# retries too, so recovery from a longer outage is still automatic and
# needs nobody in the lab.
#
# The window is bounded on purpose. Temperature is read interleaved
# between frequency points, so an unbounded wait on a genuinely dead
# sensor would stretch every sweep and walk the scanner out of step with
# the PPMS - exactly the desync DESYNC-1 exists to catch. After
# STREAK_MAX consecutive polls that never recovered, the sensor is
# treated as down and each poll pays only one quick re-read until a valid
# reading returns (which resets the streak and the full window).
#
# Comm errors are NOT bounded here: those retry FOREVER in
# _log_temperature_point via _reconnect_with_backoff (HARD-2).
INVALID_READ_RETRY_S = 6.0    # per-poll re-read window; 0 = accept first read
INVALID_READ_POLL_S = 0.5     # gap between re-reads inside that window
INVALID_READ_STREAK_MAX = 5   # polls that never recovered -> sensor is down


# ============================================================
# DWELL-1: temperature-dependent PPMS wait (WAITFOR) table
# (same T:value syntax and parser as the tolerance table; different
# lookup: hold below the first entry, interpolate between entries,
# hold above the last — no extrapolation, a dwell must never shrink
# below what was explicitly entered)
# ============================================================
# ISSUE53-AB (issue #53 B): shortened from "200:30, 210:40, 310:45".
DWELL_TABLE_DEFAULT = "200:10, 310:20"

# ISSUE53-AB (issue #53 B): rate (K/min) of the first .seq ramp, the
# initial cooldown to the first setpoint. Clamped to Max rate.
INITIAL_COOL_RATE_DEFAULT = 3.0


def fmt_temp_p(T):
    """FNAME-1: 80.05 -> '80p05' — a dot inside a filename stem reads
    as a bogus extension to some tools, so the decimal mark becomes
    'p' in scan filenames (the real values live in the header)."""
    return f"{float(T):.2f}".replace(".", "p")


def sanitize_sample_name(name):
    """A sample name safe for a file name on every OS: ASCII letters,
    digits, '-', '.', '_' only; runs of anything else become one '_'."""
    name = str(name).encode("ascii", "replace").decode("ascii").strip()
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    if not name or set(name) <= {"."}:
        return "Sample"
    return name


def dwell_from_table(table, target):
    """Suggested PPMS wait (minutes) at a target temperature.
    Below the first entry / above the last: hold that entry's value;
    between entries: linear interpolation."""
    temps = [t for t, _ in table]
    waits = [v for _, v in table]
    if target <= temps[0]:
        return float(waits[0])
    if target >= temps[-1]:
        return float(waits[-1])
    return float(np.interp(target, temps, waits))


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


# ============================================================
# SMART-1: cooldown-end detection for the initial sleep
# (embedded copy from PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py)
# ============================================================
class TurnaroundDetector:
    """Detects warming-start (rise off the minimum) from a stream of
    probe temperatures. A median-of-5 filter on the incoming readings
    makes single glitched values (sensor spike, comm hiccup) unable to
    poison the tracked min/max or fake a turnaround."""

    MEDIAN_N = 5

    def __init__(self):
        self._raw = deque(maxlen=self.MEDIAN_N)
        self.min_T = float("inf")
        self.max_T = float("-inf")
        self.last_T = float("nan")   # median-filtered

    def update(self, temp):
        if temp is None or not math.isfinite(temp):
            return self.last_T
        self._raw.append(float(temp))
        med = float(np.median(list(self._raw)))
        self.last_T = med
        if med < self.min_T:
            self.min_T = med
        if med > self.max_T:
            self.max_T = med
        return med

    def warming_started(self, arm_below_k, rise_k):
        """True once T dipped below arm_below_k and has since risen
        rise_k off the observed minimum."""
        return (self.min_T <= arm_below_k
                and math.isfinite(self.last_T)
                and (self.last_T - self.min_T) >= rise_k)


class SustainedCondition:
    """A condition must hold CONTINUOUSLY for hold_s seconds before it
    counts — the phase only changes when it is definitely sure."""

    def __init__(self, hold_s):
        self.hold_s = max(0.0, float(hold_s))
        self._since = None

    def update(self, ok, now=None):
        now = time.time() if now is None else now
        if not ok:
            self._since = None
            return False
        if self._since is None:
            self._since = now
        return (now - self._since) >= self.hold_s


# ============================================================
# CRYO-CON LINK HARDENING
# (read-only; inlined so this module stays self-contained)
# ============================================================
#
# Three failures seen on a Cryo-con Model 34 Rev 3.03A, 28-29 Aug 2026:
#
#   1. The bus scan identified the instrument, and the very next session's
#      '*IDN?' died inside viWrite with VI_ERROR_TMO. Pressing Start again
#      connected normally. A timeout on the WRITE means the instrument
#      stopped accepting bytes for a moment, not that it is absent or at
#      another address, so the cure is to wait and ask again instead of
#      giving up. Handled by CRYOCON_OPEN_SETTLE_S plus the retry loop in
#      open_cryocon_session().
#
#   2. A reading query answered with a Cryo-con status string instead of a
#      number and float() raised, which killed the worker thread. The front
#      panel shows dashes for a sensor fault and dots for a reading that is
#      inside the instrument's range but off the sensor's calibration curve;
#      over the bus those arrive as the literal strings below. A healthy
#      reply can also carry a trailing unit character, as in '77.350K',
#      which float() rejects outright. Handled by parse_cryocon_number(),
#      which names the condition instead of raising a bare ValueError.
#
#   3. The Cryocon was picked by address alone. It was at GPIB0::12 on
#      29 Aug 2026 (address 23 since 3 Sep 2026; see CRYOCON_ADDRESS_HINT),
#      and the Lakeshore 350 now sits on GPIB1::12 - the
#      Cryo-con's own factory address. Selection here is by '*IDN?'
#      content, so a re-addressed Cryocon is still found and a stranger on
#      the factory address is never mistaken for one. Every measured point
#      in this program is indexed by the probe temperature, so reading it
#      off the wrong instrument is worse than not running at all.
#
# Nothing in this block writes to the instrument.

# Lab address, used only as a last-resort hint when nothing answers.
# The lab's Cryocon 34 was moved to IEEE address 23 on 3 Sep 2026: 12 is the
# shared factory default of the Cryocon, the Lakeshore 340/350 and the 6221.
# Board-independent hint ("::23::INSTR" matches GPIB0 or GPIB1); *IDN? decides.
CRYOCON_ADDRESS_HINT = "::23::INSTR"
CRYOCON_IDN_MARKERS = ("CRYOCON", "CRYO-CON", "CRYO CON")

# Input channels on a Model 34.
CRYOCON_INPUT_CHANNELS = ("A", "B", "C", "D")

CRYOCON_TIMEOUT_MS = 10000          # per-operation VISA timeout
CRYOCON_OPEN_SETTLE_S = 0.30        # pause after open, before the first command
CRYOCON_MIN_GAP_S = 0.08            # minimum gap between consecutive operations
CRYOCON_CONNECT_ATTEMPTS = 3        # tries for the first '*IDN?'
CRYOCON_RETRY_WAIT_S = 1.5          # pause between those tries

# CC34-8: in-place re-reads of ONE temperature poll. A comm glitch and a
# sensor-status reply are both usually over within a second, so both are
# retried right here before the caller ever hears about them.
CRYOCON_READ_RETRIES = 3
CRYOCON_READ_RETRY_S = 0.4

# GPIB device clear is an interface message rather than a SCPI command, but
# its effect is device-dependent and the Cryo-con guide does not document
# it, so it stays off unless turned on deliberately.
ALLOW_DEVICE_CLEAR_ON_RETRY = False

# Timeout for the identification pass, matched to the standalone GPIB
# scanner so this module does not call an instrument silent that the
# scanner reads without trouble.
IDN_SCAN_TIMEOUT_MS = 2000
PROBE_RESOURCE_PREFIXES = ("GPIB", "USB", "TCPIP")

# Literal replies that are status, not data.
CRYOCON_STATUS_STRINGS = {
    '-------': "sensor fault: the sensor is open, disconnected or shorted",
    '.......': ("the reading is within the instrument's range but outside "
                "the sensor's calibration curve"),
    'N/A': "the channel is disabled, or the value does not apply",
    'NACK': "the instrument did not acknowledge the command",
}

# Leading signed decimal, with or without an exponent. Used to peel a
# trailing unit character off replies such as '77.350K'.
_CRYOCON_NUMBER_RE = re.compile(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')

# The dash and dot runs are as long as the display resolution setting makes
# them, so they are matched by shape rather than by a fixed seven characters.
_CRYOCON_FAULT_RE = re.compile(r'^-{2,}$')
_CRYOCON_RANGE_RE = re.compile(r'^\.{2,}$')


class CryoconStatusError(ValueError):
    """A query returned a Cryo-con status string where a number was expected."""


def parse_cryocon_number(raw, what, channel=None):
    """Turn a Cryo-con reply into a float, or say precisely why it is not one.

    Handles three things the plain float() call did not: status strings, a
    trailing unit character, and multi-channel replies, which come back as
    fields separated by semicolons.
    """
    text = str(raw).strip()
    where = f" on channel {channel}" if channel else ""
    if ';' in text:
        text = text.split(';')[0].strip()
    if text in CRYOCON_STATUS_STRINGS:
        raise CryoconStatusError(
            f"Cryocon {what}{where} returned '{text}': "
            f"{CRYOCON_STATUS_STRINGS[text]}.")
    if _CRYOCON_FAULT_RE.match(text):
        raise CryoconStatusError(
            f"Cryocon {what}{where} returned '{text}': "
            f"{CRYOCON_STATUS_STRINGS['-------']}.")
    if _CRYOCON_RANGE_RE.match(text):
        raise CryoconStatusError(
            f"Cryocon {what}{where} returned '{text}': sensor fault, no "
            f"sensor, or {CRYOCON_STATUS_STRINGS['.......']}.")
    if not text:
        raise CryoconStatusError(
            f"Cryocon {what}{where} returned an empty reply.")
    try:
        return float(text)
    except ValueError:
        pass
    match = _CRYOCON_NUMBER_RE.match(text)
    if match:
        return float(match.group(0))
    raise CryoconStatusError(
        f"Cryocon {what}{where} returned '{text}' "
        "(sensor fault, no sensor, or reading out of range).")


def is_cryocon_idn(idn):
    """True if a '*IDN?' reply came from a Cryo-con temperature instrument."""
    return any(marker in str(idn).upper() for marker in CRYOCON_IDN_MARKERS)


def open_cryocon_session(visa_address, log=None, rm=None):
    """Open a Cryo-con session, retrying the first '*IDN?'.

    Returns (instrument, idn). Raises ConnectionError if nothing answers,
    or if what answers is not a Cryo-con: this program indexes every
    measured point by the temperature read here, so reading it off the
    wrong instrument is worse than not running at all.

    Sends nothing but '*IDN?'. In particular no *RST - on a Cryocon that
    is a ~15 s hardware reset to power-up defaults, which would drop the
    heater of whatever is actually driving the cryostat.
    """
    if pyvisa is None:
        raise ConnectionError(
            "PyVISA is not available. Install pyvisa and a VISA backend "
            "(NI-VISA or pyvisa-py).")
    say = log if callable(log) else (lambda msg: print(msg))
    if rm is None:
        rm = pyvisa.ResourceManager()
    last_error = None
    for attempt in range(1, CRYOCON_CONNECT_ATTEMPTS + 1):
        inst = None
        try:
            inst = rm.open_resource(visa_address)
            inst.timeout = CRYOCON_TIMEOUT_MS
            # The Cryocon GPIB port frames lines with EOI and no EOS
            # character, so the PyVISA termination defaults are left alone.
            time.sleep(CRYOCON_OPEN_SETTLE_S)
            if attempt > 1 and ALLOW_DEVICE_CLEAR_ON_RETRY:
                try:
                    inst.clear()
                    time.sleep(CRYOCON_OPEN_SETTLE_S)
                except Exception as exc:
                    say(f"  Device clear declined: {exc}")
            idn = inst.query('*IDN?').strip()
            if not idn:
                raise ConnectionError(
                    f"{visa_address} accepted the command but sent no "
                    "identification.")
            if not is_cryocon_idn(idn):
                inst.close()
                raise ConnectionError(
                    f"{visa_address} is not a Cryo-con: it identifies itself "
                    f"as '{idn}'. Its reply to INPUT? would be logged as a "
                    "sample temperature, so this refuses to continue. Scan "
                    "the bus and pick the Cryocon's actual address (it does "
                    f"not have to be {CRYOCON_ADDRESS_HINT}).")
            if attempt > 1:
                say(f"  Cryocon answered on attempt {attempt}.")
            return inst, idn
        except ConnectionError:
            # Wrong instrument, or a silent one. Retrying will not change
            # the answer, so let it out immediately.
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
            raise
        except Exception as exc:
            last_error = exc
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
            if attempt < CRYOCON_CONNECT_ATTEMPTS:
                say(f"  Cryocon did not answer at {visa_address} "
                    f"(attempt {attempt} of {CRYOCON_CONNECT_ATTEMPTS}): "
                    f"{type(exc).__name__}. Retrying in "
                    f"{CRYOCON_RETRY_WAIT_S:.1f} s.")
                time.sleep(CRYOCON_RETRY_WAIT_S)
    raise ConnectionError(
        f"No reply from a Cryo-con at {visa_address} after "
        f"{CRYOCON_CONNECT_ATTEMPTS} attempts. Last error: {last_error}. "
        "Check that the instrument is powered, that its SYS menu has "
        "RIO-Port set to GPIB rather than RS-232, and that RIO-Address "
        "matches this VISA address.")


def identify_resources(rm, resources):
    """Return {resource: idn} for every resource that answers '*IDN?'.

    Never raises: an address that is busy, silent or not SCPI simply does
    not appear in the result. Serial resources are not probed at all.
    """
    found = {}
    for res in resources:
        if not str(res).upper().startswith(PROBE_RESOURCE_PREFIXES):
            continue
        inst = None
        try:
            inst = rm.open_resource(res)
            inst.timeout = IDN_SCAN_TIMEOUT_MS
            idn = inst.query('*IDN?').strip()
            if idn:
                found[res] = idn
        except Exception:
            pass
        finally:
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
                # Let the address settle before the next one is addressed.
                time.sleep(0.05)
    return found


# ============================================================
# BACKEND: Cryo-con Model 34 as READ-ONLY probe thermometer
# ============================================================
class Probe_Thermometer_Backend:
    """Strictly read-only. The only commands ever sent are '*IDN?',
    'INPUT? <ch>' and 'INPUT <ch>:UNITS?' - the PPMS owns temperature
    control entirely, and the Cryocon may be driving the cryostat for
    somebody else at the same time.

    No *RST (on a Cryocon that is a ~15 s hardware reset to power-up
    defaults), no STOP, no CONTROL, no loop, heater, range or setpoint
    command. There is deliberately no write() path on this class: a write
    path that exists is a write path that can be called by mistake.

    The interface is the one the Lakeshore backend presented - connect /
    reconnect / get_temperature / shutdown - so the worker thread below is
    the parent module's apart from the marked CC34 additions (CC34-2
    channel check, CC34-8 invalid-read re-reads). verify_channel() is the
    single backend addition, called once at Start.
    """

    def __init__(self):
        self.cryocon = None
        self.idn = ""
        self.visa_address = None
        self._channel = None
        self.rm = None
        self._last_io = 0.0
        self._status_reports = 0
        self.last_status_error = None   # why the last NaN was a NaN
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"VISA init failed: {e}")

    # -- session handling --

    def connect(self, visa_address):
        self.visa_address = visa_address   # HARD-2: kept for reconnect()
        self.cryocon, self.idn = open_cryocon_session(
            visa_address, rm=self.rm)
        self._last_io = time.time()
        return self.idn

    def reconnect(self):
        """HARD-2: close and re-open the session from the stored address.
        Used by the worker's retry-forever loop after a comm failure;
        survives a controller power-cycle (still read-only afterwards, and
        still refuses to talk to anything that is not a Cryo-con)."""
        try:
            self.shutdown()
        except Exception as e:
            print(f"  Pre-reconnect cleanup warning: {e}")
        idn = self.connect(self.visa_address)
        if self._channel:
            try:
                self.verify_channel(self._channel)
            except CryoconStatusError:
                pass
        return idn

    def shutdown(self):
        """Close the session only. Nothing is written on the way out, so
        whatever is driving the cryostat carries on untouched."""
        if self.cryocon:
            try:
                self.cryocon.close()
            except Exception as e:
                print(f"Thermometer shutdown warning: {e}")
            finally:
                self.cryocon = None

    # -- paced, read-only I/O --

    def _query(self, command):
        """Every instrument access in this class goes through here. Rev
        3.03A firmware is slow and back-to-back traffic is what provoked
        the write timeout, hence the enforced minimum gap."""
        if self.cryocon is None:
            raise ConnectionError("Not connected to the Cryocon.")
        gap = CRYOCON_MIN_GAP_S - (time.time() - self._last_io)
        if gap > 0:
            time.sleep(gap)
        try:
            return self.cryocon.query(command).strip()
        finally:
            self._last_io = time.time()

    def verify_channel(self, channel):
        """Confirm the chosen input reads Kelvin and has a live sensor.

        INPUT? reports in each channel's own display units, so a channel
        left in C or F would silently log wrong numbers against every data
        point of a multi-day run. Both checks run once at Start, which is
        attended by definition: a wrong or empty channel is named here, by
        letter, instead of poisoning the whole protocol. Returns the
        current reading in K.
        """
        ch = str(channel).strip().upper()
        self._channel = ch
        units = self._query(f"INPUT {ch}:UNITS?").upper()
        if not units.startswith("K"):
            raise ValueError(
                f"Cryocon channel {ch} is reporting in '{units}', not "
                "Kelvin. Either set that channel to K on the Cryocon front "
                "panel (this program never writes to it), or pick the "
                "channel the probe sensor is actually on.")
        return parse_cryocon_number(
            self._query(f"INPUT? {ch}"), "temperature reading", ch)

    def get_temperature(self, channel, retries=None):
        """Read one temperature, retrying a transient fault in place.

        Two different things can spoil a single poll, and BOTH usually
        clear within a second, so both are retried here before the caller
        ever hears about them (CC34-8):

          - a comm glitch: a VISA timeout on a slow Rev 3.03A bus;
          - a STATUS reply instead of a number: dashes while an input
            range switches, dots for a reading that has briefly wandered
            off the sensor's calibration curve.

        After the retry budget the two part company. A status reply is NOT
        a comm error - the instrument answered, the sensor did not - and
        reconnecting cannot fix it, so it returns NaN rather than raising.
        The worker then keeps re-reading (_retry_invalid_reading) and, past
        that, retries on every later poll for as long as the run lasts, so
        recovery stays automatic without a reconnect loop spinning on a
        fault no reconnect can cure. A genuine comm failure still raises,
        and the worker's retry-forever reconnect loop takes it (HARD-2).
        """
        if retries is None:
            retries = CRYOCON_READ_RETRIES
        ch = str(channel).strip().upper()
        if getattr(self, "_channel", None) is None:
            self._channel = ch
        last_err = None
        for attempt in range(retries + 1):
            try:
                raw = self._query(f"INPUT? {ch}")
            except Exception as e:
                last_err = e
                if attempt < retries:
                    print(f"get_temperature retry {attempt+1}: {e}")
                    if ALLOW_DEVICE_CLEAR_ON_RETRY:
                        try:
                            self.cryocon.clear()
                        except Exception:
                            pass
                    time.sleep(CRYOCON_READ_RETRY_S)
                continue
            try:
                return parse_cryocon_number(raw, "temperature reading", ch)
            except CryoconStatusError as e:
                last_err = e
                self.last_status_error = str(e)
                if attempt < retries:
                    # Retried exactly like a comm glitch: an input range
                    # switch shows dashes for a moment and then reads
                    # normally, and that must not cost a data point.
                    time.sleep(CRYOCON_READ_RETRY_S)
                    continue
                self._status_reports += 1
                if (self._status_reports <= 5
                        or self._status_reports % 25 == 0):
                    print(f"Cryocon status reply "
                          f"#{self._status_reports}: {e}")
                return float("nan")
        raise last_err


# ============================================================
# BACKEND: Keysight E4980A (verbatim from the combined program)
# ============================================================
class LCR_Backend:
    DATA_HEADER = (
        "Frequency\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\ttheta\tchi\t"
        "R(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\tCp''\tCs''\tT_sample(K)"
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

    # False after a set-up that failed half way (link lost again): the meter would
    # answer, but with another mode or AC level than the run asked for.
    _set_up = True

    def initialize_instrument(self, p):
        print("\n--- [LCR] Initializing E4980A ---")
        self.params = p
        if not self.rm:
            raise ConnectionError("VISA Resource Manager unavailable.")
        inst = self.rm.open_resource(p["lcr_visa"])
        # HARD-2: 15 s — LONG-aperture point time is < 1 s, so this is
        # generous while letting the retry loop detect a hung bus quickly.
        inst.timeout = 15000
        inst.read_termination = "\n"
        inst.write_termination = "\n"
        self.instrument = inst
        self._set_up = False                     # True at the end of this function

        idn = inst.query("*IDN?").strip()
        if "E4980" not in idn:
            inst.close()
            self.instrument = None
            raise ConnectionError(f"Not an E4980A: {idn}")
        self.has_opt001 = "001" in inst.query("*OPT?")

        v_bias_max = min(2.0, 40.0 if self.has_opt001 else 2.0)
        v_ac_max = min(2.0, 20.0 if self.has_opt001 else 2.0)
        if abs(p["dc_bias"]) > v_bias_max:
            raise ValueError(f"|DC Bias| > {v_bias_max} V safety limit.")
        if not (0 < p["ac_bias"] <= v_ac_max):
            raise ValueError(f"AC level outside 0-{v_ac_max} Vrms limit.")
        if (not self.has_opt001 and abs(p["dc_bias"]) >= 1e-9
                and p["dc_bias"] not in (1.5, 2.0)):
            raise ValueError(
                "Without Option 001, DC bias must be 0, 1.5 or 2 V."
            )

        inst.write("*RST; *CLS"); time.sleep(1.0)
        inst.write(":DISP:ENAB ON"); time.sleep(0.2)
        inst.write(":FUNC:IMP RX")
        inst.write(f":APER {p['aper']}")
        inst.write(":FUNC:IMP:RANG:AUTO ON"); time.sleep(0.2)
        inst.write(":FORM ASC")
        inst.write(":FUNC:SMON:VAC ON")
        inst.write(":FUNC:SMON:IAC ON")
        # NOTE: VDC/IDC monitors require Option 001 on standard E4980A units
        # (lab unit has Option 001).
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
                inst.write(f":BIAS:VOLT {p['dc_bias']}")
                time.sleep(1.0)

        self._check_errors("configuration")
        self._set_up = True
        self._last_point_at = time.monotonic()
        print(f"  E4980A configured: {idn}")

    # LCR-IDLE-1. Seconds without a point after which the mode is asked again;
    # after a failed point it is always asked.
    RECHECK_IDLE_S = 10.0
    _last_point_at = None

    def _check_after_wait(self):
        """The meter sits unused while a setpoint is reached or the run is
        paused, or was silent for a moment. If it was switched off and on, or
        changed by hand, :FETC? still answers, but with Cp-D numbers that would
        be saved as R and X. The error makes the run set the meter up again."""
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
        if not self._set_up:
            raise ConnectionError("The E4980A set-up was not finished.")
        self._check_after_wait()
        self._last_point_at = -math.inf          # stays so if this point fails
        self.instrument.write(f":FREQ {freq}")
        time.sleep(delay)
        if delay >= self.RECHECK_IDLE_S:
            self._check_after_wait()
        self.instrument.write(":TRIG:IMM")
        # Block until the triggered measurement is actually complete
        # before fetching. *OPC? returns "1" when the prior command finishes.
        self.instrument.query("*OPC?")
        vals = self.instrument.query_ascii_values(":FETC?")
        if len(vals) < 3:        # always R, X, status (User's Guide p. 264)
            raise ValueError(f"incomplete :FETC? reply {vals!r}")
        R, X, status = vals[0], vals[1], int(vals[2])
        self._last_point_at = time.monotonic()
        return R, X, status

    def ensure_rx_mode(self):
        """Query :FUNC:IMP? and reconnect() if the E4980A explicitly
        reports a non-RX mode (e.g. CPD after a silent power-cycle).
        Returns True if a reconnect was performed."""
        inst = self.instrument
        if inst is None or not hasattr(inst, "query"):
            return False
        try:
            mode = str(inst.query(":FUNC:IMP?")).strip().upper()
        except Exception:
            return False
        if not (mode.isascii() and mode.isalpha()) or mode == "RX":
            return False
        self.reconnect()
        return True

    def reconnect(self):
        """HARD-2: close and fully re-initialize from the stored params.
        Used by the worker's retry-forever loop after a comm failure;
        re-init restores the whole configuration (RX mode, aperture,
        ALC, corrections, bias re-ramp) even after an instrument
        power-cycle."""
        try:
            self.close_instrument()
        except Exception as e:
            print(f"  Pre-reconnect cleanup warning: {e}")
        self.initialize_instrument(self.params)

    def close_instrument(self):
        """Bias to 0 V and OFF, then close. Every step has its own try block:
        a timeout or ramp error on :BIAS:VOLT? must never skip :BIAS:STAT OFF."""
        print("--- [LCR] Closing ---")
        inst = self.instrument
        if not inst:
            return

        def attempt(what, action):
            try:
                action()
                return True
            except Exception as e:
                print(f"  LCR shutdown warning ({what}): {e}")
                return False

        ramped = False
        if self.has_opt001:
            ramped = attempt("DC bias ramp to 0", lambda: self.safe_ramp_dc_bias(0.0))
        if not ramped:
            if attempt(":BIAS:VOLT 0", lambda: inst.write(":BIAS:VOLT 0")):
                time.sleep(0.5)
        attempt(":BIAS:STAT OFF", lambda: inst.write(":BIAS:STAT OFF"))
        attempt(":DISP:PAGE MEAS", lambda: inst.write(":DISP:PAGE MEAS"))
        time.sleep(0.2)
        try:
            inst.close()
        except Exception as e:
            print(f"  LCR close warning: {e}")
        finally:
            self.instrument = None


# ============================================================
# FRONTEND: PPMS-synchronized GUI
# ============================================================
class PPMSSyncGUI:
    PROGRAM_VERSION = "1.9-PPMS-Sync-CC34"  # Cryo-con 34 sibling of v1.9 (ISSUE53-AB)
    LEFT_PANEL_WIDTH = 480

    # HARD-3: SetThreadExecutionState flags (Windows keep-awake during a run)
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    # --- FRZ-1 / FRZ-2 / FRZ-4 tuning knobs ---
    REDRAW_MS = 750
    MAX_PLOT_POINTS = 4000
    MAX_MSGS_PER_CYCLE = 300

    # Theme (identical to the combined program)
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
    CLR_SLEEP = "#9BA8B8"
    CLR_CONSOLE_BG = "#E5DCD3"
    CLR_GRAPH_BG = "#F4EFEA"
    CLR_MEAS = "#2A6B3A"
    FONT_BASE = ("Segoe UI", 10)
    FONT_TITLE = ("Segoe UI", 12, "bold")
    FONT_CONSOLE = ("Consolas", 9)

    STAB_MODES = (
        ("band", "Band around target"),
        ("flat", "Flatness (self-referenced)"),
        ("flat_band", "Flatness + band"),
    )

    LOGO_FILE_PATH = _pica_logo_path()

    def __init__(self, root):
        self.root = root
        self.root.title(
            "PPMS-Sync Dielectric Spectroscopy (Cryo-con 34) "
            f"v{self.PROGRAM_VERSION}"
        )
        self.root.geometry("1700x950")
        self.root.minsize(1400, 850)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.thermo_backend = Probe_Thermometer_Backend()
        self.lcr_backend = LCR_Backend()

        self.is_running = False
        self.worker_thread = None

        self.cmd_queue = queue.Queue()   # GUI -> worker
        self.gui_queue = queue.Queue()   # worker -> GUI

        atexit.register(self._atexit_shutdown)

        self.logo_image = None
        self.save_dir = ""

        # Frequency array (fixed, as in the original: 40 Hz to 2 MHz)
        self.sweep_frequencies = np.concatenate([
            np.arange(40, 1000, 10),
            np.arange(1000, 10000, 100),
            np.arange(10000, 100000, 1000),
            np.arange(100000, 1000000, 10000),
            np.arange(1000000, 2000001, 100000),
        ])

        # Plot data — main thread only
        self.plot_t = []
        self.plot_temp = []
        self.plot_target = []
        self.meas_t = []
        self.meas_temp = []
        self.scan_f = []
        self.scan_cp = []
        self.scan_g = []

        # PPMS sequence-builder rows (editable planning aid; rendered in
        # the "Timing / PPMS Suggestions" tab). Each dict:
        #   target, dT (|Δ| from previous, None for the first), rate
        #   (K/min, None for the first), wait (min), status.
        self.seq_rows = []

        # FRZ-1: dirty flags — redraw happens only in _redraw_tick
        self._temp_plot_dirty = False
        self._freq_plot_dirty = False
        self._pending_progress = None

        # Pause/skip + band-patch state
        self._paused = False           # worker-only write
        self._skip_requested = False   # worker-only write
        self._band_params = None       # (center, half_width) of current step
        self._band_dirty = False
        self.band_patch = None

        # Y-scale mode: 'auto' uses decade-snapped log when the data
        # spans >= 1 decade and linear otherwise; 'log'/'linear' force it.
        self.y_scale_var = tk.StringVar(value="auto")
        self._decade_ylims = {}

        # UI-4: scan label state — ("measuring"|"done", T_set) or None.
        # Rendered as the Cp axis title by _redraw_tick.
        self._scan_info = None

        # Worker-side phase marker (worker thread writes; CSV Phase column)
        self._worker_phase = None

        # Scan-time estimate state: measured mean per-point time replaces
        # the analytic model after the first completed sweep.
        self._measured_point_s = None
        self._scan_est_s = 0.0

        # HARD-1: rows a failing disk could not take yet (worker thread
        # only) — retried before every subsequent write, order preserved.
        self._pending_rows = {}      # path -> rows waiting for that file
        self._write_error_logged = False
        self.tlog_path = None
        self.timing_path = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self.root.after(self.REDRAW_MS, self._redraw_tick)
        self._update_scan_estimate()
        self.log(f"PPMS-Sync CC34 GUI v{self.PROGRAM_VERSION} "
                 "initialized. Cryo-con Model 34 is READ-ONLY (INPUT? "
                 "only) — the PPMS owns all temperature control.")
        self.log("Run: optional one-time initial sleep, then per setpoint: "
                 "stability detection (band / flatness / both) -> "
                 "40 Hz–2 MHz sweep.")
        self.log("Use 'Generate PPMS plan' (Timing panel) to plan the PPMS "
                 "sequence BEFORE the run — wait table plus, with Start/End "
                 "times filled, a suggested ramp rate; rows update with "
                 "measured times as steps complete.")

    # ------------------------------------------------------------
    # Styling (unchanged)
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
        style.configure("Treeview", background=self.CLR_INPUT_BG,
                        fieldbackground=self.CLR_INPUT_BG,
                        foreground=self.CLR_TEXT_DARK)
        style.configure("Treeview.Heading", background=self.CLR_HEADER,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        mpl.rcParams.update({
            "font.family": "Segoe UI",
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.labelsize": 11,
            "figure.facecolor": self.CLR_GRAPH_BG,
        })

    # ------------------------------------------------------------
    # Widget construction
    # ------------------------------------------------------------
    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side="top", fill="x")
        ttk.Label(header, text="PPMS-Synchronized Dielectric Spectroscopy "
                               "(passive T-sync)",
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
            command=lambda: launch_visa_scanner(needed=('Keysight E4980A', 'Cryocon 34'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        self.main_pane = ttk.PanedWindow(self.root, orient="horizontal")
        self.main_pane.pack(fill="both", expand=True, padx=10, pady=10)

        left = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left.pack_propagate(False)
        self.main_pane.add(left, weight=0)
        right = ttk.Frame(self.main_pane)
        self.main_pane.add(right, weight=1)

        self._populate_left(left)
        self._populate_right(right)

        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            if content_w > 1:
                target = content_w + 30
            else:
                target = self.LEFT_PANEL_WIDTH
            self.main_pane.sashpos(0, target)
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
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = sf

        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for cls in ("TCombobox", "TSpinbox"):
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.root.unbind_class(cls, seq)
        sf.grid_columnconfigure(0, weight=1)
        sf.grid_rowconfigure(6, weight=1)

        self._create_info_panel(sf, 0)
        self._create_schedule_panel(sf, 1)
        self._create_stability_panel(sf, 2)
        self._create_thermo_panel(sf, 3)
        self._create_lcr_settings_panel(sf, 4)
        self._create_timing_panel(sf, 5)
        self._create_console_panel(sf, 6)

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

    # ------------------------------------------------------------
    # Temperature schedule (simple setpoint list, like the original)
    # ------------------------------------------------------------
    def _create_schedule_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Temperature Schedule "
                                             "(same setpoints as the PPMS "
                                             "sequence)")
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
        self.entry_start = ttk.Entry(frame, width=6)
        self.entry_start.grid(row=1, column=1, sticky="w", padx=2)
        ttk.Label(frame, text="End(K):").grid(row=1, column=2, sticky="e", padx=2)
        self.entry_end = ttk.Entry(frame, width=6)
        self.entry_end.grid(row=1, column=3, sticky="w", padx=2)
        ttk.Label(frame, text="Step(K):").grid(row=2, column=0, sticky="e", padx=2)
        self.entry_step = ttk.Entry(frame, width=6)
        self.entry_step.grid(row=2, column=1, sticky="w", padx=2)
        self.sched_buttons = []
        b = ttk.Button(frame, text="Generate Steps", command=self._generate_steps)
        b.grid(row=2, column=2, columnspan=2, sticky="ew", padx=5, pady=2)
        self.sched_buttons.append(b)

        ttk.Label(frame, text="Order:").grid(row=3, column=0, sticky="e", padx=2)
        self.sort_var = tk.StringVar(value="Ascending")
        self.sort_cb = ttk.Combobox(frame, textvariable=self.sort_var,
                                    values=["Ascending", "Descending"],
                                    state="readonly", width=10)
        self.sort_cb.grid(row=3, column=1, sticky="w", padx=2)
        self.sort_cb.bind("<<ComboboxSelected>>", lambda e: self._sort_listbox())

        ttk.Label(frame, text="Manual(K):").grid(row=4, column=0, sticky="e", padx=2, pady=5)
        self.entry_manual = ttk.Entry(frame, width=6)
        self.entry_manual.grid(row=4, column=1, sticky="w", padx=2, pady=5)
        b = ttk.Button(frame, text="Add", command=self._add_manual_step)
        b.grid(row=4, column=2, sticky="ew", padx=2, pady=5)
        self.sched_buttons.append(b)
        b = ttk.Button(frame, text="Remove", command=self._remove_step)
        b.grid(row=4, column=3, sticky="ew", padx=2, pady=5)
        self.sched_buttons.append(b)
        b = ttk.Button(frame, text="Clear All", command=self._clear_listbox)
        b.grid(row=5, column=0, columnspan=4, sticky="ew", padx=10, pady=(0, 5))
        self.sched_buttons.append(b)

        ttk.Separator(frame, orient="horizontal").grid(
            row=6, column=0, columnspan=4, sticky="ew", pady=4, padx=10)

        # One-time initial sleep (first big cooldown), NOT per setpoint.
        self.var_sleep_enabled = tk.BooleanVar(value=True)
        self.chk_sleep = ttk.Checkbutton(
            frame, text="Initial sleep before the first setpoint:",
            variable=self.var_sleep_enabled)
        self.chk_sleep.grid(row=7, column=0, columnspan=2, sticky="w",
                            padx=10, pady=(2, 0))
        self.sleep_entry = ttk.Entry(frame, width=8)
        self.sleep_entry.insert(0, "3:30")
        self.sleep_entry.grid(row=7, column=2, sticky="w", padx=2, pady=(2, 0))
        ttk.Label(frame, text="(min or h:mm)").grid(row=7, column=3,
                                                    sticky="w", padx=2,
                                                    pady=(2, 0))
        ttk.Label(frame,
                  text="One-time wait at Start while the PPMS finishes its "
                       "first cooldown. Every later step goes straight to "
                       "stability detection.",
                  font=("Segoe UI", 8, "italic"), wraplength=420
                  ).grid(row=8, column=0, columnspan=4, sticky="w",
                         padx=10, pady=(0, 5))

        # SMART-1: temperature-inferred early end for the initial sleep
        # (ON by default per user decision 2026-07-17 — the protocol
        # always starts with the big cooldown, and detection beats a
        # blind timer; the fixed time above stays a fallback ceiling).
        self.var_smart_sleep = tk.BooleanVar(value=True)
        self.chk_smart_sleep = ttk.Checkbutton(
            frame, text="End sleep early when cooldown-end is detected:",
            variable=self.var_smart_sleep)
        self.chk_smart_sleep.grid(row=9, column=0, columnspan=2,
                                  sticky="w", padx=10, pady=(2, 0))
        ttk.Label(frame, text="Base arm (K):").grid(
            row=9, column=2, sticky="e", padx=2, pady=(2, 0))
        self.smart_arm_entry = ttk.Entry(frame, width=6)
        self.smart_arm_entry.insert(0, "30")
        self.smart_arm_entry.grid(row=9, column=3, sticky="w", padx=2,
                                  pady=(2, 0))
        ttk.Label(frame,
                  text="Probe must dip below Base arm, then rise 2 K off "
                       "its minimum, held 3 min (median-filtered) — the "
                       "PPMS is moving to the first setpoint. The timed "
                       "sleep above still ends the wait if detection "
                       "never fires.",
                  font=("Segoe UI", 8, "italic"), wraplength=420
                  ).grid(row=10, column=0, columnspan=4, sticky="w",
                         padx=10, pady=(0, 5))

    def _generate_steps(self):
        try:
            start = float(self.entry_start.get())
            end = float(self.entry_end.get())
            step = float(self.entry_step.get())
            if step <= 0:
                raise ValueError("Step must be positive")
            if start < end:
                pts = np.arange(start, end + step/2, step)
            else:
                pts = np.arange(start, end - step/2, -step)
            for v in pts:
                self.listbox.insert(tk.END, f"{v:.2f}")
            self._sort_listbox()
        except ValueError:
            messagebox.showerror("Input Error", "Invalid Start/End/Step.")

    def _add_manual_step(self):
        try:
            v = float(self.entry_manual.get())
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
            floats = sorted({float(x) for x in items},  # dedupe
                            reverse=(self.sort_var.get() == "Descending"))
            self.listbox.delete(0, tk.END)
            for v in floats:
                self.listbox.insert(tk.END, f"{v:.2f}")
        except Exception:
            pass

    def _get_targets(self):
        """Schedule as a list of floats (listbox order)."""
        return [float(x) for x in self.listbox.get(0, tk.END)]

    # ------------------------------------------------------------
    # Stabilization criteria
    # ------------------------------------------------------------
    def _create_stability_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Stabilization Criteria "
                                             "(sample thermometer)")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in (1, 4) else 0)
        self.entries = {}

        self.stab_mode_var = tk.StringVar(value="flat_band")
        self.stab_mode_radios = []
        for c, (value, label) in enumerate(self.STAB_MODES):
            rb = ttk.Radiobutton(frame, text=label,
                                 variable=self.stab_mode_var, value=value,
                                 command=self._on_stab_mode_changed)
            rb.grid(row=0 if c < 2 else 1, column=(c % 2) * 3,
                    columnspan=3, sticky="w", padx=10, pady=(5, 0))
            self.stab_mode_radios.append(rb)

        # TOL-2: base default 0.4 = the table's high-T floor, so table
        # ON/OFF agree above 100 K.
        self._create_grid_entry(frame, "Tolerance (±K):", "tol", "0.4", 2, 0)
        self._create_grid_entry(frame, "Window (min):", "window_min", "7", 2, 3)
        self._create_grid_entry(frame, "Drift Lim (K/min):", "drift", "0.05", 3, 0)
        self._create_grid_entry(frame, "Target guard (±K, 0=off):",
                                "guard", "2.0", 3, 3)
        # TIME-1: 35 min ≈ one slope-matched PPMS step period minus the
        # scan — a single timeout can never leave the scanner a full
        # step behind (the old 90 min default let it fall 3+ steps
        # behind per timeout on the Ref-A run).
        self._create_grid_entry(frame, "Timeout (min, 0=off):",
                                "stab_timeout", "35", 4, 0)
        self._create_grid_entry(frame, "Poll Delay (s):", "delay", "2", 4, 3)

        # TOL-1: temperature-dependent tolerance table (ON by default —
        # the probe settles above the PPMS setpoint at low T, so a single
        # tolerance cannot serve 30 K and 300 K at once).
        self.var_tol_table = tk.BooleanVar(value=True)
        self.chk_tol_table = ttk.Checkbutton(
            frame, text="Tolerance varies with T:",
            variable=self.var_tol_table)
        self.chk_tol_table.grid(row=5, column=0, columnspan=3,
                                sticky="w", padx=10, pady=(4, 0))
        self.tol_preset_cb = ttk.Combobox(
            frame, state="readonly", width=18,
            values=list(TOL_TABLE_PRESETS) + ["Custom"])
        self.tol_preset_cb.set("Safe (recommended)")
        self.tol_preset_cb.grid(row=5, column=3, columnspan=3,
                                sticky="ew", padx=(2, 10), pady=(4, 0))
        self.tol_preset_cb.bind("<<ComboboxSelected>>",
                                self._on_tol_preset)
        self.tol_table_entry = ttk.Entry(frame, font=self.FONT_BASE)
        self.tol_table_entry.insert(
            0, TOL_TABLE_PRESETS["Safe (recommended)"])
        self.tol_table_entry.grid(row=6, column=0, columnspan=6,
                                  sticky="ew", padx=10, pady=2)
        self.tol_table_entry.bind(
            "<KeyRelease>", lambda e: self.tol_preset_cb.set("Custom"))

        # Live preview: the EFFECTIVE tolerance at every schedule
        # setpoint (or example temperatures) — 20 K, 25 K, anything
        # between table entries is spelled out, never left implicit.
        self.tol_preview_lbl = ttk.Label(
            frame, text="—", font=("Segoe UI", 8), wraplength=420,
            foreground="#2A6B3A", justify="left")
        self.tol_preview_lbl.grid(row=7, column=0, columnspan=6,
                                  sticky="w", padx=10, pady=(0, 2))

        ttk.Label(frame,
                  text="Flatness: peak-to-peak ≤ 2×Tol over the window, "
                       "any offset from target. Guard rejects 'stable at "
                       "the wrong setpoint'. Table: T:tol pairs — BETWEEN "
                       "entries the tolerance is linearly interpolated "
                       "(e.g. 35 K, halfway 30→40, gives ±1.35); above "
                       "the top entry the last value holds; below the "
                       "lowest it is slope-extrapolated (cap 3 K). "
                       "Effective Tol = max(base Tol, table) — read at "
                       "Start. Drift limit is unaffected.",
                  font=("Segoe UI", 8, "italic"), wraplength=420
                  ).grid(row=8, column=0, columnspan=6, sticky="w",
                         padx=10, pady=(0, 2))

        # RESYNC-1: jump the step counter forward on a diverged timeout
        # (OFF by default — new behavior is opt-in).
        self.var_resync = tk.BooleanVar(value=False)
        self.chk_resync = ttk.Checkbutton(
            frame, text="Re-sync to PPMS on timeout (jump to the later "
                        "setpoint the sample actually sits at)",
            variable=self.var_resync)
        self.chk_resync.grid(row=9, column=0, columnspan=6,
                             sticky="w", padx=10, pady=(4, 0))

        # AGNOSTIC-1: setpoint-free plateau follower. ON by default
        # since ISSUE53-AB (issue #53 A); was OFF.
        self.var_agnostic = tk.BooleanVar(value=True)
        self.chk_agnostic = ttk.Checkbutton(
            frame, text="Setpoint-agnostic: scan EVERY plateau the PPMS "
                        "makes (schedule optional; label = measured "
                        "median).  Min ΔT between scans (K):",
            variable=self.var_agnostic)
        self.chk_agnostic.grid(row=10, column=0, columnspan=5,
                               sticky="w", padx=10, pady=(2, 0))
        self.agn_dt_entry = ttk.Entry(frame, width=6)
        self.agn_dt_entry.insert(0, "2.0")
        self.agn_dt_entry.grid(row=10, column=5, sticky="w",
                               padx=(2, 10), pady=(2, 0))

        ttk.Button(frame, text="Apply Live Updates",
                   command=self._send_live_updates
                   ).grid(row=11, column=0, columnspan=6, sticky="ew",
                          padx=10, pady=(2, 6))
        self._on_stab_mode_changed()
        self.root.after(500, self._tol_preview_tick)

    def _on_tol_preset(self, event=None):
        name = self.tol_preset_cb.get()
        preset = TOL_TABLE_PRESETS.get(name)
        if preset is not None:
            self.tol_table_entry.delete(0, tk.END)
            self.tol_table_entry.insert(0, preset)
        self._update_tol_preview()

    def _tol_preview_tick(self):
        """Cheap periodic refresh so the preview always reflects the
        current table, base Tolerance and schedule."""
        try:
            self._update_tol_preview()
        except Exception:
            pass
        self.root.after(1500, self._tol_preview_tick)

    def _update_tol_preview(self):
        if not self.var_tol_table.get():
            self.tol_preview_lbl.config(
                text="Table OFF — the single Tolerance above applies at "
                     "every temperature.")
            return
        try:
            table = parse_tol_table(self.tol_table_entry.get())
            base = float(self.entries["tol"]["entry"].get())
        except (ValueError, tk.TclError):
            self.tol_preview_lbl.config(
                text="Effective tolerance: — (fix the table / Tolerance "
                     "entry first)")
            return
        try:
            targets = self._get_targets()
        except (ValueError, tk.TclError):
            targets = []
        if targets:
            temps = sorted(set(targets))
            prefix = "At your setpoints:  "
        else:
            temps = [20, 25, 30, 35, 40, 50, 60, 70, 80, 100, 200, 300]
            prefix = "Examples (add setpoints to see yours):  "
        parts = []
        for T in temps:
            tol = tol_from_table(table, T, base)
            mark = "*" if T < table[0][0] else ""
            parts.append(f"{T:g} K→±{tol:.2f}{mark}")
        txt = prefix + "   ".join(parts)
        if any(T < table[0][0] for T in temps):
            txt += "   (* extrapolated below the table)"
        self.tol_preview_lbl.config(text=txt)

    def _on_stab_mode_changed(self):
        # Target guard only matters for the flatness modes.
        self._set_entry_enabled("guard", self.stab_mode_var.get() != "band")

    def _set_entry_enabled(self, key, enabled):
        w = self.entries.get(key)
        if not w:
            return
        if enabled and not w["locked"]:
            w["entry"].config(state="normal")
        else:
            w["entry"].config(state="disabled")

    # ------------------------------------------------------------
    # Thermometer + LCR panels
    # ------------------------------------------------------------
    def _create_thermo_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Probe Thermometer "
                                             "(Cryo-con Model 34, READ-ONLY)")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure(1, weight=1)
        ttk.Label(frame, text="Cryocon VISA:").grid(row=0, column=0,
                                                    sticky="w",
                                                    padx=10, pady=5)
        self.ls_cb = ttk.Combobox(frame, state="readonly", width=18)
        self.ls_cb.grid(row=0, column=1, columnspan=2, sticky="ew", padx=5)
        ttk.Label(frame, text="Input Ch:").grid(row=1, column=0, sticky="w",
                                                padx=10, pady=5)
        self.channel_cb = ttk.Combobox(frame, values=["A", "B", "C", "D"],
                                       state="readonly", width=4)
        self.channel_cb.set("A")
        self.channel_cb.grid(row=1, column=1, sticky="w", padx=5)
        ttk.Label(frame,
                  text="Only *IDN?/INPUT?/UNITS? are ever sent — no STOP, "
                       "CONTROL, loop, heater or setpoint command exists "
                       "in this program.",
                  font=("Segoe UI", 8, "italic"), wraplength=420
                  ).grid(row=2, column=0, columnspan=3, sticky="w",
                         padx=10, pady=(0, 5))

    def _create_lcr_settings_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="E4980A LCR Settings")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(4):
            frame.grid_columnconfigure(i, weight=1)
        self.lcr_entries = {}

        self._add_lcr_entry(frame, "Sample Name:", "sample_name", 0, 0, 3, "Sample")
        self._add_lcr_entry(frame, "AC Bias (V):", "ac_bias", 1, 0, 1, "1.0")
        self._add_lcr_entry(frame, "DC Bias (V):", "dc_bias", 1, 2, 1, "0.0")
        self._add_lcr_entry(frame, "Freq Delay (s):", "delay", 2, 0, 1, "0.2")
        ttk.Label(frame, text="Aperture:").grid(row=2, column=2, sticky="w", padx=5, pady=2)
        self.aper_cb = ttk.Combobox(frame, values=["SHOR", "MED", "LONG"], state="readonly", width=8)
        self.aper_cb.set("MED")
        self.aper_cb.grid(row=2, column=3, sticky="w", padx=5, pady=2)
        self.aper_cb.bind("<<ComboboxSelected>>",
                          lambda e: self._update_scan_estimate())
        self.lcr_entries["delay"].bind("<KeyRelease>",
                                       lambda e: self._update_scan_estimate())

        ttk.Label(frame, text="Cable (m):").grid(row=3, column=0, sticky="w", padx=5, pady=2)
        self.cable_cb = ttk.Combobox(frame, values=["0", "1", "2", "4"], state="readonly", width=4)
        self.cable_cb.set("1")
        self.cable_cb.grid(row=3, column=1, sticky="w", padx=5, pady=2)
        ttk.Label(frame, text="LCR VISA:").grid(row=3, column=2, sticky="w", padx=5, pady=2)
        self.lcr_cb = ttk.Combobox(frame, state="readonly", width=28)
        self.lcr_cb.grid(row=3, column=3, sticky="ew", padx=5, pady=2)

        self.var_alc = tk.BooleanVar(value=True)
        self.var_corr = tk.BooleanVar(value=True)
        self.chk_alc = ttk.Checkbutton(frame, text="ALC", variable=self.var_alc)
        self.chk_alc.grid(row=4, column=0, columnspan=2, sticky="w", padx=5, pady=2)
        self.chk_corr = ttk.Checkbutton(frame, text="Open/Short Corr", variable=self.var_corr)
        self.chk_corr.grid(row=4, column=2, columnspan=2, sticky="w", padx=5, pady=2)

        bf = ttk.Frame(frame); bf.grid(row=5, column=0, columnspan=4, sticky="ew", pady=5, padx=5)
        bf.grid_columnconfigure((0, 1, 2), weight=1)
        self.start_button = ttk.Button(bf, text="Start Sequence", style="Start.TButton", command=self.start_sequence)
        self.start_button.grid(row=0, column=0, sticky="ew", padx=2)
        self.stop_button = ttk.Button(bf, text="Stop All", style="Stop.TButton", state="disabled", command=self.stop_sequence)
        self.stop_button.grid(row=0, column=1, sticky="ew", padx=2)
        self.scan_visa_button = ttk.Button(bf, text="Scan VISA", command=self._scan_for_visa)
        self.scan_visa_button.grid(row=0, column=2, sticky="ew", padx=2)
        self.pause_button = ttk.Button(bf, text="Pause", state="disabled",
                                       command=self._toggle_pause)
        self.pause_button.grid(row=1, column=0, sticky="ew", padx=2, pady=(4, 0))
        self.skip_button = ttk.Button(bf, text="Skip Step", state="disabled",
                                      command=self._skip_step)
        self.skip_button.grid(row=1, column=1, sticky="ew", padx=2, pady=(4, 0))

        self.browse_save_button = ttk.Button(frame, text="Browse Save…", command=self._browse_save)
        self.browse_save_button.grid(row=6, column=0, columnspan=4, sticky="ew", padx=5, pady=(0, 5))
        self.save_dir_lbl = ttk.Label(frame, text="Save dir: (not set)", foreground=self.CLR_ACCENT_GOLD)
        self.save_dir_lbl.grid(row=7, column=0, columnspan=4, sticky="w", padx=5)

    # ------------------------------------------------------------
    # Timing / suggestion settings
    # ------------------------------------------------------------
    def _create_timing_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Timing & PPMS Suggestion")
        frame.grid(row=row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in (1, 4) else 0)

        self.scan_est_lbl = ttk.Label(frame, text="Scan estimate: —",
                                      font=("Segoe UI", 10, "bold"),
                                      foreground=self.CLR_ACCENT_GOLD)
        self.scan_est_lbl.grid(row=0, column=0, columnspan=6, sticky="w",
                               padx=10, pady=(5, 2))

        self._create_grid_entry(frame, "Margin (min):", "margin_min", "10", 1, 0)
        ttk.Label(frame,
                  text="One button, whole plan: per-setpoint wait table "
                       "(= probe settle + scan time + Margin, see the "
                       "'Timing / PPMS Suggestions' tab) plus — when Start "
                       "and End are filled — a suggested PPMS ramp rate. "
                       "Works BEFORE the run; measured values replace each "
                       "row as steps complete.",
                  font=("Segoe UI", 8, "italic"), wraplength=420
                  ).grid(row=2, column=0, columnspan=6, sticky="w",
                         padx=10, pady=(0, 5))

        # Clock-time planner: start + estimated end -> suggested PPMS
        # ramp rate for the N-1 ramps between setpoints (advisory only).
        ttk.Separator(frame, orient="horizontal").grid(
            row=3, column=0, columnspan=6, sticky="ew", padx=10, pady=4)
        ttk.Label(frame, text="Start:").grid(row=4, column=0, sticky="w",
                                             padx=(10, 2), pady=2)
        self.time_start_entry = ttk.Entry(frame, font=self.FONT_BASE, width=7)
        self.time_start_entry.grid(row=4, column=1, sticky="ew", padx=2, pady=2)
        self.time_start_ampm = ttk.Combobox(
            frame, values=["24h", "AM", "PM"], state="readonly", width=4)
        self.time_start_ampm.set("AM" if datetime.now().hour < 12 else "PM")
        self.time_start_ampm.grid(row=4, column=2, sticky="w", padx=2, pady=2)
        # DATE-1: each clock time carries its date.
        self.date_start_entry = ttk.Entry(frame, font=self.FONT_BASE,
                                          width=11)
        self.date_start_entry.insert(0, f"{date.today():%Y-%m-%d}")
        self.date_start_entry.grid(row=4, column=3, columnspan=2,
                                   sticky="w", padx=2, pady=2)
        # Editing Start also re-projects the sequence-builder finish clock.
        self.time_start_ampm.bind(
            "<<ComboboxSelected>>", lambda e: self._seq_recompute_total())
        self.time_start_entry.bind(
            "<KeyRelease>", lambda e: self._seq_recompute_total())
        self.date_start_entry.bind(
            "<KeyRelease>", lambda e: self._seq_recompute_total())
        self.time_now_button = ttk.Button(frame, text="Now", width=5,
                                          command=self._fill_start_now)
        self.time_now_button.grid(row=4, column=5, sticky="w", padx=2, pady=2)

        ttk.Label(frame, text="End (est.):").grid(row=5, column=0, sticky="w",
                                                  padx=(10, 2), pady=2)
        self.time_end_entry = ttk.Entry(frame, font=self.FONT_BASE, width=7)
        self.time_end_entry.grid(row=5, column=1, sticky="ew", padx=2, pady=2)
        self.time_end_ampm = ttk.Combobox(
            frame, values=["24h", "AM", "PM"], state="readonly", width=4)
        self.time_end_ampm.set("AM" if datetime.now().hour < 12 else "PM")
        self.time_end_ampm.grid(row=5, column=2, sticky="w", padx=2, pady=2)
        self.date_end_entry = ttk.Entry(frame, font=self.FONT_BASE, width=11)
        self.date_end_entry.grid(row=5, column=3, columnspan=2,
                                 sticky="w", padx=2, pady=2)
        ttk.Label(frame,
                  text="Times H:MM, dates YYYY-MM-DD. End date blank = "
                       "first end-time after Start (may roll past "
                       "midnight); fill it for windows over 24 h.",
                  font=("Segoe UI", 8, "italic"), wraplength=420
                  ).grid(row=6, column=0, columnspan=6, sticky="w",
                         padx=10, pady=(0, 2))

        self._create_grid_entry(frame, "Max rate (K/min):", "max_rate", "8",
                                7, 0, lockable=False)
        self.suggest_button = ttk.Button(
            frame, text="Generate PPMS plan",
            command=self._generate_ppms_plan)
        self.suggest_button.grid(row=7, column=3, columnspan=3,
                                 sticky="ew", padx=(2, 10), pady=2)

        self.ramp_sug_lbl = ttk.Label(frame, text="Ramp suggestion: —",
                                      font=("Segoe UI", 9, "bold"),
                                      foreground=self.CLR_ACCENT_GOLD,
                                      wraplength=420, justify="left")
        self.ramp_sug_lbl.grid(row=8, column=0, columnspan=6, sticky="w",
                               padx=10, pady=(2, 5))

    def _create_console_panel(self, parent, row):
        frame = ttk.LabelFrame(parent, text="Console Log")
        frame.grid(row=row, column=0, sticky="nsew", pady=5, padx=5)
        frame.grid_rowconfigure(0, weight=1); frame.grid_columnconfigure(0, weight=1)
        self.console = scrolledtext.ScrolledText(frame, state="disabled",
                                                 bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG_LIGHT,
                                                 font=self.FONT_CONSOLE, wrap="word", borderwidth=0)
        self.console.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)

    # ------------------------------------------------------------
    # Right panel: status banner + plots + suggestions tab
    # ------------------------------------------------------------
    def _populate_right(self, panel):
        panel.grid_rowconfigure(1, weight=1); panel.grid_columnconfigure(0, weight=1)

        sf = ttk.Frame(panel); sf.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        sf.grid_columnconfigure(0, weight=1)
        self.lbl_status = tk.Label(sf, text="READY TO START",
                                   font=("Segoe UI", 16, "bold"),
                                   bg=self.CLR_FRAME_BG, fg=self.CLR_TEXT_DARK,
                                   pady=8)
        self.lbl_status.grid(row=0, column=0, sticky="ew")
        self.lbl_temp_now = tk.Label(sf, text="--- K",
                                     font=("Consolas", 18, "bold"),
                                     bg=self.CLR_HEADER,
                                     fg=self.CLR_TEXT_DARK, padx=16, pady=6)
        self.lbl_temp_now.grid(row=0, column=1, sticky="nse", padx=(8, 0))
        self.progress = ttk.Progressbar(sf, orient="horizontal", mode="determinate")
        self.progress.grid(row=1, column=0, columnspan=2, sticky="ew",
                           padx=10, pady=(0, 5))

        nb = ttk.Notebook(panel); nb.grid(row=1, column=0, sticky="nsew")

        # UI-3: single plot grid — temperature + Cp + G on one canvas
        p_tab = ttk.Frame(nb); nb.add(p_tab, text="Plots")
        self._build_plots(p_tab)

        s_tab = ttk.Frame(nb); nb.add(s_tab, text="Timing / PPMS Suggestions")
        self._build_timing_tab(s_tab)

    def _build_plots(self, parent):
        """UI-3: one figure, 2x2 grid. Temperature vs time spans the
        whole left column; Cp and G vs frequency (shared log x) stack
        in the right column."""
        self.fig = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG)
        gs = self.fig.add_gridspec(2, 2)
        self.ax_temp = self.fig.add_subplot(gs[:, 0])
        self.ax_cp = self.fig.add_subplot(gs[0, 1])
        self.ax_g = self.fig.add_subplot(gs[1, 1], sharex=self.ax_cp)

        self.line_target, = self.ax_temp.plot([], [], color=self.CLR_ACCENT_GREEN, ls="--", label="Schedule target")
        self.line_temp, = self.ax_temp.plot([], [], color=self.CLR_ACCENT_RED, marker="o", ms=3, ls="-", label="Sample T")
        self.scat_meas, = self.ax_temp.plot([], [], ls="", marker="o", ms=5, color=self.CLR_MEAS, label="Measuring (flag=1)")
        self.ax_temp.set_xlabel("Time (s)")
        self.ax_temp.set_ylabel("Temperature (K)")
        self.ax_temp.grid(True, ls="--", alpha=0.6)
        self.ax_temp.legend(loc="best", frameon=True, facecolor=self.CLR_GRAPH_BG)

        self.line_cp, = self.ax_cp.plot([], [], color="#C00000", marker="o", ms=3, ls="-")
        self.ax_cp.set_ylabel("Cp (F)"); self.ax_cp.set_xscale("log")
        self.ax_cp.grid(True, ls="--", alpha=0.7)
        self.ax_cp.tick_params(axis="x", which="both", labelbottom=False)
        self.line_g, = self.ax_g.plot([], [], color=self.CLR_MEAS, marker="s", ms=3, ls="-")
        self.ax_g.set_xlabel("Frequency (Hz)"); self.ax_g.set_ylabel("G (S)")
        self.ax_g.set_xscale("log"); self.ax_g.grid(True, ls="--", alpha=0.7)

        # top leaves room for the UI-4 scan-temperature title on ax_cp
        self.fig.subplots_adjust(left=0.17, right=0.97, top=0.93,
                                 bottom=0.10, hspace=0.20, wspace=0.45)

        scale_bar = ttk.Frame(parent)
        scale_bar.pack(side="top", anchor="w", padx=5, pady=(5, 0))
        ttk.Label(scale_bar, text="Y scale:").pack(side="left")
        for text, val in (("Auto", "auto"), ("Log", "log"),
                          ("Linear", "linear")):
            ttk.Radiobutton(scale_bar, text=text, value=val,
                            variable=self.y_scale_var,
                            command=self._on_y_scale_change).pack(
                side="left", padx=(8, 0))
        self.canvas_plots = FigureCanvasTkAgg(self.fig, parent)
        tb = NavigationToolbar2Tk(self.canvas_plots, parent, pack_toolbar=False)
        tb.update()
        tb.pack(side="bottom", fill="x")
        self.canvas_plots.get_tk_widget().pack(fill="both", expand=True)

    TIMING_COLS = ("step", "target", "dT", "rate", "ramp",
                   "wait", "steptot", "status")

    def _build_timing_tab(self, parent):
        ttk.Label(parent,
                  text="PPMS sequence guide (planning aid — this program "
                       "never commands the PPMS). Each setpoint gets its own "
                       "ramp rate and wait/soak; double-click a Rate or Wait "
                       "cell to edit, or use 'Set all' to change a whole "
                       "column at once. The Total and projected finish "
                       "recompute as you edit. During a run the measured PPMS "
                       "wait replaces each row's Wait.",
                  wraplength=900, background=self.CLR_BG_DARK,
                  foreground=self.CLR_FG_LIGHT, justify="left"
                  ).pack(side="top", anchor="w", padx=8, pady=(6, 2))

        # --- Controls: load/reset + initial wait ---
        ctl = ttk.Frame(parent)
        ctl.pack(side="top", fill="x", padx=8, pady=2)
        self.seq_load_btn = ttk.Button(
            ctl, text="Load / reset from schedule",
            command=self._seq_load_from_schedule)
        self.seq_load_btn.pack(side="left", padx=(0, 14))
        ttk.Label(ctl, text="Initial wait (min or h:mm):",
                  background=self.CLR_BG_DARK,
                  foreground=self.CLR_FG_LIGHT).pack(side="left")
        self.seq_init_entry = ttk.Entry(ctl, width=8)
        self.seq_init_entry.insert(0, "3:30")
        self.seq_init_entry.pack(side="left", padx=(4, 0))
        self.seq_init_entry.bind("<KeyRelease>",
                                 lambda e: self._seq_recompute_total())

        # --- Bulk "set all" for the Rate and Wait columns ---
        bulk = ttk.Frame(parent)
        bulk.pack(side="top", fill="x", padx=8, pady=(0, 2))
        ttk.Label(bulk, text="Set all →", background=self.CLR_BG_DARK,
                  foreground=self.CLR_FG_LIGHT).pack(side="left")
        ttk.Label(bulk, text="Rate (K/min):", background=self.CLR_BG_DARK,
                  foreground=self.CLR_FG_LIGHT).pack(side="left", padx=(12, 2))
        self.seq_rate_all = ttk.Entry(bulk, width=7)
        self.seq_rate_all.pack(side="left")
        self.seq_rate_all_btn = ttk.Button(
            bulk, text="Apply", width=7,
            command=lambda: self._seq_set_all("rate", self.seq_rate_all))
        self.seq_rate_all_btn.pack(side="left", padx=(2, 16))
        ttk.Label(bulk, text="Wait (min or h:mm):",
                  background=self.CLR_BG_DARK,
                  foreground=self.CLR_FG_LIGHT).pack(side="left", padx=(0, 2))
        self.seq_wait_all = ttk.Entry(bulk, width=7)
        self.seq_wait_all.pack(side="left")
        self.seq_wait_all_btn = ttk.Button(
            bulk, text="Apply", width=7,
            command=lambda: self._seq_set_all("wait", self.seq_wait_all))
        self.seq_wait_all_btn.pack(side="left", padx=(2, 0))

        # --- DWELL-1: temperature-dependent WAITFOR floor (Ref-A: the
        # flat 25-min dwell above ~205 K caused the label runaway; the
        # run's own TimingLog suggested ~40 min there) ---
        dwl = ttk.Frame(parent)
        dwl.pack(side="top", fill="x", padx=8, pady=(0, 2))
        self.var_dwell_table = tk.BooleanVar(value=True)
        self.chk_dwell_table = ttk.Checkbutton(
            dwl, text="Wait varies with T (T:min pairs — floor under "
                      "each row's wait; hold below/above the table, "
                      "interpolate between):",
            variable=self.var_dwell_table)
        self.chk_dwell_table.pack(side="left")
        self.dwell_table_entry = ttk.Entry(dwl, width=30)
        self.dwell_table_entry.insert(0, DWELL_TABLE_DEFAULT)
        self.dwell_table_entry.pack(side="left", padx=(4, 0))

        # --- SEQ-1: export the edited plan as a validated .seq file ---
        exp = ttk.Frame(parent)
        exp.pack(side="top", fill="x", padx=8, pady=(0, 2))
        ttk.Label(exp, text="TMP approach:", background=self.CLR_BG_DARK,
                  foreground=self.CLR_FG_LIGHT).pack(side="left")
        self.seq_mode_cb = ttk.Combobox(
            exp, values=["Fast settle (0)", "No overshoot (1)"],
            state="readonly", width=14)
        # SEQ-3: Fast settle default (user decision 2026-07-19);
        # "No overshoot (1)" is the reference-Fscan value, selectable.
        self.seq_mode_cb.set("Fast settle (0)")
        self.seq_mode_cb.pack(side="left", padx=(4, 12))
        self.seq_export_btn = ttk.Button(exp, text="Export .seq…",
                                         command=self._export_seq)
        self.seq_export_btn.pack(side="left")
        # SEQ-LOG-1: MultiVu LOG line at the top of the exported .seq.
        self.var_seq_log = tk.BooleanVar(value=True)
        self.chk_seq_log = ttk.Checkbutton(exp, text="Start PPMS data log",
                                           variable=self.var_seq_log)
        self.chk_seq_log.pack(side="left", padx=(8, 0))
        ttk.Label(exp,
                  text="(validated line-by-line before saving — a faulty "
                       "sequence ruins an unattended run)",
                  font=("Segoe UI", 8, "italic"),
                  background=self.CLR_BG_DARK,
                  foreground=self.CLR_FG_LIGHT).pack(side="left", padx=8)

        # --- Live total / projected finish ---
        self.seq_total_lbl = ttk.Label(
            parent, text="Total: —  (click 'Load / reset from schedule')",
            font=("Segoe UI", 11, "bold"), background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD)
        self.seq_total_lbl.pack(side="top", anchor="w", padx=8, pady=(2, 4))

        tf = ttk.Frame(parent); tf.pack(fill="both", expand=True, padx=5, pady=5)
        sb = ttk.Scrollbar(tf, orient="vertical")
        self.timing_tree = ttk.Treeview(
            tf, columns=self.TIMING_COLS, show="headings",
            yscrollcommand=sb.set)
        sb.config(command=self.timing_tree.yview)
        heads = {"step": ("#", 36), "target": ("Target (K)", 82),
                 "dT": ("ΔT (K)", 66),
                 "rate": ("Rate K/min ✎", 108),
                 "ramp": ("Ramp time", 92),
                 "wait": ("Wait / soak ✎", 108),
                 "steptot": ("Step total", 96),
                 "status": ("Status", 168)}
        for col in self.TIMING_COLS:
            text, width = heads[col]
            self.timing_tree.heading(col, text=text)
            self.timing_tree.column(col, width=width, anchor="center",
                                    stretch=True)
        self.timing_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        # Double-click a Rate/Wait cell to edit it in place.
        self.timing_tree.bind("<Double-1>", self._seq_on_double_click)

        # Disabled during a run (pre-run planning aids)
        self.seq_controls = [self.seq_load_btn, self.seq_init_entry,
                             self.seq_rate_all, self.seq_rate_all_btn,
                             self.seq_wait_all, self.seq_wait_all_btn,
                             self.seq_export_btn,
                             self.chk_dwell_table, self.dwell_table_entry]

    def _on_y_scale_change(self):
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
        if len(self.plot_t) > self.MAX_PLOT_POINTS:
            self.plot_t[:] = self.plot_t[::2]
            self.plot_temp[:] = self.plot_temp[::2]
            self.plot_target[:] = self.plot_target[::2]
        if len(self.meas_t) > self.MAX_PLOT_POINTS:
            self.meas_t[:] = self.meas_t[::2]
            self.meas_temp[:] = self.meas_temp[::2]

    def _redraw_tick(self):
        try:
            if self._band_dirty:
                self._band_dirty = False
                if self.band_patch is not None:
                    try:
                        self.band_patch.remove()
                    except Exception:
                        pass
                    self.band_patch = None
                if self._band_params is not None:
                    center, halfw = self._band_params
                    self.band_patch = self.ax_temp.axhspan(
                        center - halfw, center + halfw,
                        color=self.CLR_ACCENT_GREEN, alpha=0.15, zorder=0)
            need_draw = False
            if self._temp_plot_dirty:
                self._temp_plot_dirty = False
                self._decimate_display_series()
                self.line_temp.set_data(self.plot_t, self.plot_temp)
                self.line_target.set_data(self.plot_t, self.plot_target)
                self.scat_meas.set_data(self.meas_t, self.meas_temp)
                self.ax_temp.relim(); self.ax_temp.autoscale_view()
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

    def log(self, msg):
        try:
            ts = datetime.now().strftime("%H:%M:%S")
            self.console.config(state="normal")
            self.console.insert("end", f"[{ts}] {msg}\n")
            try:
                if int(self.console.index("end-1c").split(".")[0]) > 5000:
                    self.console.delete("1.0", "1000.0")
            except Exception:
                pass
            self.console.see("end")
            self.console.config(state="disabled")
        except tk.TclError:
            # Window mid-destroy — a late log line must never block
            # shutdown (root.destroy would otherwise never run).
            print(f"[log during teardown] {msg}")

    def _update_status_ui(self, text, color):
        self.lbl_status.config(text=text, bg=color)

    def _set_keep_awake(self, enable):
        """HARD-3: stop Windows from sleeping mid-run (display may still
        sleep). Best-effort no-op on other platforms."""
        try:
            flags = self.ES_CONTINUOUS | (
                self.ES_SYSTEM_REQUIRED if enable else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    def _beep(self):
        """FRZ-3: main (Tk) thread only; worker beeps via gui_queue."""
        if HAS_WINSOUND and platform.system() == "Windows":
            threading.Thread(
                target=lambda: winsound.Beep(1000, 500), daemon=True
            ).start()
        else:
            try:
                self.root.bell()
            except Exception:
                pass

    # ------------------------------------------------------------
    # Scan-time estimate
    # ------------------------------------------------------------
    def _update_scan_estimate(self):
        n = len(self.sweep_frequencies)
        try:
            freq_delay = float(self.lcr_entries["delay"].get())
            if freq_delay < 0:
                raise ValueError
        except (ValueError, tk.TclError):
            self.scan_est_lbl.config(text="Scan estimate: — (bad Freq Delay)")
            return
        if self._measured_point_s is not None:
            total = n * self._measured_point_s
            src = "measured"
        else:
            total = estimate_scan_seconds(self.sweep_frequencies,
                                          freq_delay, self.aper_cb.get())
            src = "model"
        self._scan_est_s = total
        self.scan_est_lbl.config(
            text=f"One scan ({n} pts): ~{fmt_hms(total)}  [{src}]")

    # ------------------------------------------------------------
    # Live-update / run-control senders
    # ------------------------------------------------------------
    def _send_live_updates(self):
        if not self.is_running:
            messagebox.showwarning("Not Running", "Only during an active sequence."); return
        updates = {}
        try:
            for k, w in self.entries.items():
                if w["lock"] is not None and not w["locked"]:
                    updates[k] = float(w["entry"].get())
        except ValueError:
            messagebox.showerror("Invalid Input", "Unlocked params must be numeric.")
            return
        self.cmd_queue.put(("params", updates))
        self.log(f"Queued live params: {updates}")

    def _toggle_pause(self):
        if not self.is_running:
            return
        if self.pause_button["text"] == "Pause":
            self.cmd_queue.put(("pause",))
            self.pause_button.config(text="Resume")
            self.log("PAUSE requested (sleep countdown / stability clock "
                     "frozen; temperature logging continues).")
        else:
            self.cmd_queue.put(("resume",))
            self.pause_button.config(text="Pause")
            self.log("RESUME requested.")

    def _skip_step(self):
        """Phase-sensitive skip: SLEEP -> stability wait; WAIT_STABLE ->
        scan starts immediately; SCAN -> remainder of sweep aborted."""
        if not self.is_running:
            return
        self.cmd_queue.put(("skip",))
        self.log("SKIP STEP requested.")

    # ------------------------------------------------------------
    # VISA scan / file browse
    # ------------------------------------------------------------
    def _scan_for_visa(self):
        if not PYVISA_AVAILABLE:
            self.log("PyVISA not available."); return
        rm = self.thermo_backend.rm or self.lcr_backend.rm
        if rm is None:
            self.log("VISA RM unavailable."); return
        self.log("Scanning VISA instruments (querying *IDN?)…")
        found = []
        ls_pick = lcr_pick = None
        try:
            # CC34-7: identify_resources() skips serial resources and
            # leaves the PyVISA termination defaults alone — the
            # Cryocon frames its replies with EOI and no EOS character.
            resources = list(rm.list_resources())
            identities = identify_resources(rm, resources)
            for res in resources:
                idn = identities.get(res, "Unknown")
                label = f"{res}  ->  {idn}"
                found.append(label)
                # CC34-3: identity, never address. The Lakeshore 350
                # now sits on the Cryo-con factory address.
                if is_cryocon_idn(idn) and ls_pick is None:
                    ls_pick = label
                if "E4980" in idn and lcr_pick is None:
                    lcr_pick = label
                self.log(f"  {label}")
            self.ls_cb["values"] = found
            self.lcr_cb["values"] = found
            if ls_pick:
                self.ls_cb.set(ls_pick)
                self.log(f"Cryocon auto-selected: {ls_pick}")
            else:
                self.ls_cb.set("")
                self.log("No Cryo-con answered *IDN?; thermometer left unselected.")
            if lcr_pick:
                self.lcr_cb.set(lcr_pick)
                self.log(f"E4980A auto-selected: {lcr_pick}")
            else:
                self.lcr_cb.set("")
                self.log("No E4980A answered *IDN?; LCR address left unselected.")
        except Exception as e:
            self.log(f"Scan error: {e}")

    def _browse_save(self):
        p = filedialog.askdirectory()
        if p:
            self.save_dir = p
            self.save_dir_lbl.config(text=f"Save dir: {p}")
            self.log(f"Save directory: {p}")

    # ------------------------------------------------------------
    # Start / Stop
    # ------------------------------------------------------------
    def start_sequence(self):
        if self.is_running:
            return   # HARD-5: re-entry guard — never launch a second worker
        try:
            self.schedule = self._get_targets()
        except ValueError as e:
            messagebox.showerror("Schedule Error", f"Bad setpoint: {e}")
            return
        if not self.schedule and not self.var_agnostic.get():
            messagebox.showwarning(
                "Empty Schedule",
                "Add at least one setpoint (or enable Setpoint-agnostic "
                "mode, which needs no schedule)."); return
        if not self.save_dir:
            messagebox.showwarning("No Save Dir", "Choose a save directory first."); return
        try:
            self.params = self._validate_params()
            self.lcr_params = self._validate_lcr_params()
        except Exception as e:
            messagebox.showerror("Config Error", str(e)); return

        self.set_ui_state(running=True)
        self.is_running = True
        self._worker_phase = None
        self._paused = False
        self._skip_requested = False
        # GLITCH-1: fresh probe-validation state per run — a stale
        # _last_temp from a previous run at a very different T would
        # make the new run's first reading look like a >20 K jump.
        self._last_temp = float("nan")
        self._glitch_candidate = None
        self._glitch_total = 0
        # CC34-8: sensor-down state is per run too. A run stopped while the
        # sensor was 'down' otherwise hands the next run the short re-read
        # window with its one warning already spent.
        self._invalid_streak = 0
        self._invalid_recoveries = 0
        self._sensor_down_logged = False
        self._overtemp_warned = False
        self.pause_button.config(text="Pause")

        for L in (self.plot_t, self.plot_temp, self.plot_target,
                  self.meas_t, self.meas_temp,
                  self.scan_f, self.scan_cp, self.scan_g):
            L.clear()
        self.line_temp.set_data([], []); self.line_target.set_data([], [])
        self.scat_meas.set_data([], [])
        self.line_cp.set_data([], []); self.line_g.set_data([], [])
        if self.band_patch is not None:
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
        self.progress["value"] = 0
        self._pending_progress = None
        # AGNOSTIC-1: with no schedule the number of plateaus is unknown
        # — the bar then tracks a single sweep at a time.
        self.progress["maximum"] = (
            max(len(self.schedule), 1) * len(self.sweep_frequencies)
            if not self.var_agnostic.get() else len(self.sweep_frequencies))

        # Pre-fill the suggestions tab with lower-bound estimates;
        # measured rows replace them as steps complete.
        self._update_scan_estimate()
        sug = (self.params["window_min"] * 60.0 + self._scan_est_s
               + self.params["margin_min"] * 60.0)
        # Keep the user's edited plan if it already matches this schedule.
        self._fill_timing_tab(self.schedule, sug)

        while not self.cmd_queue.empty():
            try: self.cmd_queue.get_nowait()
            except queue.Empty: break
        while not self.gui_queue.empty():
            try: self.gui_queue.get_nowait()
            except queue.Empty: break

        self.worker_thread = threading.Thread(target=self._hardware_worker_loop, daemon=True)
        self.worker_thread.start()
        self.root.after(50, self._process_gui_queue)

    def stop_sequence(self, reason=""):
        if not self.is_running:
            return
        self.log(f"STOP requested: {reason or 'user'}")
        # Worker is the only writer of is_running (MAJ-5 pattern).
        self.cmd_queue.put(("stop",))
        self._update_status_ui("STOPPING…", self.CLR_ACCENT_RED)

    def _validate_params(self):
        ls_visa = self.ls_cb.get()
        if "  ->  " in ls_visa:
            ls_visa = ls_visa.split("  ->  ")[0].strip()
        p = {
            "mode": self.stab_mode_var.get(),
            "tol": float(self.entries["tol"]["entry"].get()),
            "window_min": float(self.entries["window_min"]["entry"].get()),
            "drift": float(self.entries["drift"]["entry"].get()),
            "guard": float(self.entries["guard"]["entry"].get()),
            "stab_timeout": float(self.entries["stab_timeout"]["entry"].get()),
            "delay": float(self.entries["delay"]["entry"].get()),
            "margin_min": float(self.entries["margin_min"]["entry"].get()),
            "thermo_visa": ls_visa,
            "channel": self.channel_cb.get() or "A",
            "sleep_enabled": self.var_sleep_enabled.get(),
            "initial_sleep_min": parse_duration_min(
                self.sleep_entry.get() or "0"),
            "smart_sleep": self.var_smart_sleep.get(),
            "smart_arm": float(self.smart_arm_entry.get() or "30"),
            # TOL-1: parsed once at Start; a bad table fails loudly here.
            "tol_table": (parse_tol_table(self.tol_table_entry.get())
                          if self.var_tol_table.get() else None),
            "resync": self.var_resync.get(),        # RESYNC-1
            "agnostic": self.var_agnostic.get(),    # AGNOSTIC-1
            "agn_min_dT": float(self.agn_dt_entry.get() or "2"),
        }
        if not p["thermo_visa"]: raise ValueError("Select the Cryocon VISA.")
        if p["tol"] <= 0: raise ValueError("Tolerance must be positive.")
        if p["window_min"] <= 0: raise ValueError("Window must be positive.")
        if p["drift"] <= 0: raise ValueError("Drift limit must be positive.")
        if p["guard"] < 0: raise ValueError("Target guard must be >= 0 (0 disables).")
        if p["stab_timeout"] < 0: raise ValueError("Timeout must be >= 0 (0 disables).")
        if p["delay"] <= 0: raise ValueError("Poll delay must be positive.")
        if p["margin_min"] < 0: raise ValueError("Margin must be >= 0 min.")
        if p["initial_sleep_min"] < 0:
            raise ValueError("Initial sleep must be >= 0.")
        if p["smart_arm"] <= 0:
            raise ValueError("Base arm (K) must be positive.")
        if p["agnostic"] and p["agn_min_dT"] <= 0:
            raise ValueError("Min ΔT between plateau scans must be > 0 K.")
        for t in self.schedule:
            if t <= 0:
                raise ValueError(f"Schedule setpoint {t} K invalid.")
        return p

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
        if not math.isfinite(p["ac_bias"]):
            raise ValueError("AC bias must be a finite number.")
        if not math.isfinite(p["dc_bias"]):
            raise ValueError("DC bias must be a finite number.")
        if not math.isfinite(p["delay"]) or p["delay"] < 0:
            raise ValueError("LCR delay must be a finite non-negative number.")
        return p

    def set_ui_state(self, running: bool):
        # HARD-3: keep-awake tracks the run state exactly
        self._set_keep_awake(running)
        st = "disabled" if running else "normal"
        self.start_button.config(state=st)
        self.stop_button.config(state="normal" if running else "disabled")
        self.pause_button.config(state="normal" if running else "disabled")
        self.skip_button.config(state="normal" if running else "disabled")
        if not running:
            self.pause_button.config(text="Pause")
        # Stability mode + initial sleep are only read at Start
        for rb in self.stab_mode_radios:
            rb.config(state=st)
        self.chk_sleep.config(state=st)
        self.sleep_entry.config(state=st)
        self.chk_smart_sleep.config(state=st)
        self.smart_arm_entry.config(state=st)
        # TOL-1: the tolerance table is read once at Start
        self.chk_tol_table.config(state=st)
        self.tol_table_entry.config(state=st)
        # RESYNC-1 / AGNOSTIC-1: read once at Start
        self.chk_resync.config(state=st)
        self.chk_agnostic.config(state=st)
        self.agn_dt_entry.config(state=st)
        self.tol_preset_cb.config(
            state="readonly" if not running else "disabled")
        # Pre-run suggestion generator would clobber measured rows mid-run
        self.suggest_button.config(state=st)
        # Clock-time ramp planner is pre-run only (advisory)
        self.time_now_button.config(state=st)
        self.time_start_entry.config(state=st)
        self.time_end_entry.config(state=st)
        self.date_start_entry.config(state=st)
        self.date_end_entry.config(state=st)
        self.time_start_ampm.config(
            state="readonly" if not running else "disabled")
        self.time_end_ampm.config(
            state="readonly" if not running else "disabled")
        for b in self.sched_buttons:
            b.config(state=st)
        self.sort_cb.config(state="readonly" if not running else "disabled")
        for e in (self.entry_start, self.entry_end, self.entry_step,
                  self.entry_manual):
            e.config(state=st)
        for w in self.entries.values():
            if running:
                if w["lock"] is not None:
                    w["entry"].config(state="disabled" if w["locked"] else "normal")
                else:
                    # Non-lockable entries (max_rate) feed only the
                    # pre-run planner — read-only while running.
                    w["entry"].config(state="disabled")
            else:
                w["entry"].config(state="disabled" if w["locked"] else "normal")
            if w["lock"] is not None:
                w["lock"].config(state=st)
        if not running:
            self._on_stab_mode_changed()  # re-grey guard if band mode
        self.ls_cb.config(state="readonly" if not running else "disabled")
        self.lcr_cb.config(state="readonly" if not running else "disabled")
        self.channel_cb.config(state="readonly" if not running else "disabled")
        # LCR settings are read once at Start (lcr_params) — editable
        # fields during a run would suggest live effect they don't have.
        for e in self.lcr_entries.values():
            e.config(state=st)
        self.aper_cb.config(state="readonly" if not running else "disabled")
        self.cable_cb.config(state="readonly" if not running else "disabled")
        for w in (self.chk_alc, self.chk_corr, self.scan_visa_button,
                  self.browse_save_button, self.chk_seq_log):
            w.config(state=st)
        # Sequence-builder controls are pre-run planning aids
        for w in getattr(self, "seq_controls", []):
            try:
                w.config(state=st)
            except tk.TclError:
                pass
        # Comboboxes must go back to readonly, never editable "normal"
        if getattr(self, "seq_mode_cb", None) is not None:
            self.seq_mode_cb.config(
                state="disabled" if running else "readonly")

    # ------------------------------------------------------------
    # Timing tab plumbing (main thread)
    # ------------------------------------------------------------
    def _generate_ppms_plan(self):
        """One-button PPMS plan: fill the per-setpoint wait table, then —
        if Start / End (est.) are filled — also back-solve the ramp rate."""
        if not self._generate_pre_run_suggestions():
            return
        if (self.time_start_entry.get().strip()
                and self.time_end_entry.get().strip()):
            self._suggest_ramp_rate()
        else:
            self.ramp_sug_lbl.config(
                text="Ramp suggestion: — (fill Start and End (est.) above "
                     "to also get a suggested PPMS ramp rate)",
                foreground=self.CLR_ACCENT_GOLD)

    def _generate_pre_run_suggestions(self):
        """Fill the Timing / PPMS Suggestions tab from the schedule alone —
        no instruments needed, works before the run: per setpoint
        suggested wait = stability window + estimated scan + Margin.
        This is the pre-run 'Generate PPMS plan' path (Start rebuilds the
        table directly via _fill_timing_tab). Returns True on success."""
        if self.is_running:
            return False
        try:
            targets = self._get_targets()
        except ValueError as e:
            messagebox.showerror("Schedule", f"Bad setpoint in list: {e}")
            return False
        if not targets:
            messagebox.showwarning(
                "Empty Schedule",
                "Add setpoints first (Generate Steps or Manual Add).")
            return False
        try:
            window_min = float(self.entries["window_min"]["entry"].get())
            margin_min = float(self.entries["margin_min"]["entry"].get())
            if window_min <= 0 or margin_min < 0:
                raise ValueError
        except (ValueError, tk.TclError):
            messagebox.showerror("Timing",
                                 "Check Window (min) and Margin (min).")
            return False
        self._update_scan_estimate()
        sug = window_min * 60.0 + self._scan_est_s + margin_min * 60.0
        # FIX-1: 'Generate PPMS plan' is authoritative — RESET the table
        # to this plan (keep_edits would preserve stale cell edits and
        # make the left planner and the right table disagree). Fine-tune
        # cells by double-click AFTER generating.
        self._fill_timing_tab(targets, sug, keep_edits=False)
        self.log(f"PPMS suggestion (pre-run, all setpoints): wait ≥ "
                 f"{fmt_hms(sug)} at each temperature "
                 f"(= window {window_min:g} min + scan "
                 f"{fmt_hms(self._scan_est_s)} + margin {margin_min:g} min). "
                 f"Measured values will replace these during the run.")
        return True

    def _fill_start_now(self):
        now = datetime.now()
        h12 = now.hour % 12 or 12
        self.time_start_entry.delete(0, tk.END)
        self.time_start_entry.insert(0, f"{h12}:{now.minute:02d}")
        self.time_start_ampm.set("AM" if now.hour < 12 else "PM")
        # DATE-1: "Now" also refreshes the Start date (the GUI may have
        # been open since yesterday).
        self.date_start_entry.delete(0, tk.END)
        self.date_start_entry.insert(0, f"{now:%Y-%m-%d}")

    def _suggest_ramp_rate(self):
        """Back-solve the PPMS ramp rate from the start / estimated-end
        clock times: rate = sum|dT| between setpoints over whatever time
        is left after the initial sleep and the per-setpoint waits
        (from the matching sequence table — preserving dwell-table floors
        and manual/measured edits — or seeded from window + scan + Margin
        with the Wait-vs-T dwell table floor). Advisory only; nothing is
        sent anywhere."""
        if self.is_running:
            return
        try:
            targets = self._get_targets()
        except ValueError as e:
            messagebox.showerror("Schedule", f"Bad setpoint in list: {e}")
            return
        if not targets:
            messagebox.showwarning(
                "Empty Schedule",
                "Add setpoints first (Generate Steps or Manual Add).")
            return
        try:
            window_min = float(self.entries["window_min"]["entry"].get())
            margin_min = float(self.entries["margin_min"]["entry"].get())
            if window_min <= 0 or margin_min < 0:
                raise ValueError
        except (ValueError, tk.TclError):
            messagebox.showerror("Timing",
                                 "Check Window (min) and Margin (min).")
            return
        try:
            max_rate = float(self.entries["max_rate"]["entry"].get())
            if max_rate <= 0:
                raise ValueError
        except (ValueError, tk.TclError):
            messagebox.showerror("Timing", "Max rate (K/min) must be > 0.")
            return
        try:
            start_min = parse_clock_minutes(self.time_start_entry.get(),
                                            self.time_start_ampm.get())
            end_min = parse_clock_minutes(self.time_end_entry.get(),
                                          self.time_end_ampm.get())
            # DATE-1: dates make the window exact (and >24 h possible).
            start_dt, end_dt = resolve_start_end(
                start_min, end_min,
                parse_date_opt(self.date_start_entry.get()),
                parse_date_opt(self.date_end_entry.get()))
        except ValueError as e:
            messagebox.showerror("Timing", f"Start/End time: {e}")
            return
        try:
            sleep_s = (parse_duration_min(self.sleep_entry.get() or "0")
                       * 60.0 if self.var_sleep_enabled.get() else 0.0)
            if sleep_s < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Timing",
                                 "Check Initial sleep (min or h:mm).")
            return

        avail_s = (end_dt - start_dt).total_seconds()
        if avail_s <= 0:   # resolve_start_end guarantees > 0; keep the guard
            messagebox.showerror("Timing", "End is not after Start.")
            return

        self._update_scan_estimate()
        n = len(targets)
        targets_f = [float(t) for t in targets]
        base_wait_s = window_min * 60.0 + self._scan_est_s + margin_min * 60.0
        # Keep the left planner and right sequence table on the exact same
        # per-setpoint waits: reuse existing matching rows (preserving
        # dwell-table floors and manual/measured per-row edits), otherwise
        # seed the table from base_wait_s + the Wait-vs-T dwell table.
        if (self.seq_rows
                and [float(r["target"]) for r in self.seq_rows] == targets_f):
            waits_from_table = True
        else:
            self._fill_timing_tab(targets_f, base_wait_s, keep_edits=False)
            waits_from_table = False
        per_waits_s = [max(0.0, float(r.get("wait") or 0.0)) * 60.0
                       for r in self.seq_rows]
        stab_s = sum(per_waits_s)
        dT = float(sum(abs(b - a) for a, b in zip(targets, targets[1:])))
        ramp_budget_s = avail_s - sleep_s - stab_s

        # Shared breakdown text; the rate line + color depend on the case.
        min_w, max_w = min(per_waits_s), max(per_waits_s)
        if max_w - min_w < 1e-6:
            wait_detail = f"{n} × {fmt_hms(per_waits_s[0])}"
        else:
            src = "table waits" if waits_from_table else "dwell table"
            wait_detail = (f"{n} steps, {fmt_hms(min_w)}–{fmt_hms(max_w)}, "
                           f"{src}")

        def breakdown(ramp_s):
            parts = [f"Ramping {fmt_hms(ramp_s)} ({dT:.1f} K over "
                     f"{n - 1} ramps)",
                     f"Stabilizing {fmt_hms(stab_s)} ({wait_detail})"]
            if sleep_s > 0:
                parts.append(f"Initial delay {fmt_hms(sleep_s)}")
            return "  +  ".join(parts)

        # DATE-1: projected finishes name the day when it differs from
        # the Start date.
        def fmt_finish(total_s):
            return fmt_clock_dt(start_dt + timedelta(seconds=total_s),
                                start_dt)

        if dT <= 0:
            total_s = sleep_s + stab_s
            head = "No ramping needed (single setpoint / zero span)."
            ok = total_s <= avail_s
            tail = (f"Total {fmt_hms(total_s)} → finishes "
                    f"~{fmt_finish(total_s)}"
                    + ("" if ok else
                       f" — LATER than requested "
                       f"{fmt_clock_dt(end_dt, start_dt)}"))
            text = f"{head}\n{breakdown(0)}\n{tail}" if n > 1 else \
                   f"{head}\n{tail}"
            color = self.CLR_ACCENT_GOLD if ok else self.CLR_ACCENT_RED
        elif ramp_budget_s <= 0:
            min_total_s = sleep_s + stab_s + dT / max_rate * 60.0
            text = ("INFEASIBLE: the initial delay + stabilizing waits "
                    f"alone exceed the {fmt_hms(avail_s)} window — no ramp "
                    "rate can help.\n"
                    f"{breakdown(dT / max_rate * 60.0)}\n"
                    f"Earliest possible end (at max {max_rate:g} K/min): "
                    f"~{fmt_finish(min_total_s)} "
                    f"(total {fmt_hms(min_total_s)}).")
            color = self.CLR_ACCENT_RED
        else:
            # Round UP to 0.1 K/min so the plan finishes at/before End.
            rate_needed = dT / (ramp_budget_s / 60.0)
            rate = math.ceil(rate_needed * 10.0 - 1e-9) / 10.0
            clamped = rate > max_rate
            rate = min(rate, max_rate)
            ramp_s = dT / rate * 60.0
            total_s = sleep_s + ramp_s + stab_s
            finish = fmt_finish(total_s)
            if clamped:
                head = (f"Needs {rate_needed:.1f} K/min — clamped to max "
                        f"{max_rate:g} K/min, end time will slip.")
                tail = (f"Total {fmt_hms(total_s)} → finishes ~{finish} "
                        f"(requested {fmt_clock_dt(end_dt, start_dt)})")
                color = self.CLR_ACCENT_RED
            else:
                head = (f"Suggested PPMS rate: {rate:g} K/min "
                        f"(max {max_rate:g})")
                tail = f"Total {fmt_hms(total_s)} → finishes ~{finish}"
                color = self.CLR_ACCENT_GOLD
            text = f"{head}\n{breakdown(ramp_s)}\n{tail}"

        # FIX-1: keep the right sequence table fully synchronized with
        # the left planner (initial delay + solved rate on ramp rows), so
        # both show the SAME Total and projected finish clock time.
        # (Infeasible window -> max rate, matching the 'earliest
        # possible end' the label reports.)
        if (not self.is_running
                and getattr(self, "seq_init_entry", None) is not None):
            self.seq_init_entry.delete(0, tk.END)
            self.seq_init_entry.insert(
                0, (self.sleep_entry.get() or "0")
                if self.var_sleep_enabled.get() else "0")
        if dT > 0:
            applied = max_rate if ramp_budget_s <= 0 else rate
            for i, r in enumerate(self.seq_rows):
                if i > 0 and r.get("dT"):
                    r["rate"] = applied
            self._seq_render()
            self.log(f"Sequence table: applied {applied:g} K/min to all "
                     "ramp rows (matches the planner above).")
        else:
            self._seq_render()

        self.ramp_sug_lbl.config(text=text, foreground=color)
        self.log("PPMS ramp planner ["
                 f"{start_dt:%Y-%m-%d %H:%M} → {end_dt:%Y-%m-%d %H:%M}]: "
                 + text.replace("\n", " | "))

    # ------------------------------------------------------------
    # PPMS sequence builder (editable planning table)
    # ------------------------------------------------------------
    def _seq_default_rate(self, target, prev):
        """Default ramp rate (K/min) for the PPMS plan, clamped to Max
        rate. RATE-2 (2026-07-23): SLOPE-MATCHED to the measured probe
        response of the Ref-A run — the probe follows the
        block at ~0.8-0.95 K/min below 120 K but only ~0.25-0.3 K/min
        above 150 K; commanding the block faster (the old 1-3 K/min)
        only builds probe lag that the dwell then has to absorb. The
        tier is chosen by the WARMER end of the ramp, so warming and
        cooling ladders get the same (direction-neutral) rate. Purely
        a starting suggestion — every cell is editable."""
        if prev is None:
            return None
        hi = max(float(target), float(prev))
        if hi < 120.0:
            rate = 0.8
        elif hi <= 150.0:
            rate = 0.5
        else:
            rate = 0.3
        try:
            max_rate = float(self.entries["max_rate"]["entry"].get())
            if max_rate > 0:
                rate = min(rate, max_rate)
        except (ValueError, tk.TclError, KeyError):
            pass
        return rate

    def _seq_clamp_rate(self, rate):
        """Clamp a user-entered rate to the Max rate envelope, logging
        when it bites (Max rate is the global safety ceiling)."""
        try:
            max_rate = float(self.entries["max_rate"]["entry"].get())
            if max_rate <= 0:
                raise ValueError
        except (ValueError, tk.TclError):
            return rate
        if rate > max_rate:
            self.log(f"Sequence: rate {rate:g} K/min clamped to Max rate "
                     f"{max_rate:g} K/min.")
            return max_rate
        return rate

    def _fill_timing_tab(self, targets, suggest_s, keep_edits=True):
        """(Re)build the sequence-builder rows from a list of setpoints,
        seeding each per-step wait from the suggested PPMS wait (seconds)
        and each rate from the temperature-aware default. When keep_edits
        is True and the schedule is unchanged, existing rate/wait edits
        are preserved (only a re-render happens)."""
        targets = [float(t) for t in targets]
        if (keep_edits and self.seq_rows
                and [r["target"] for r in self.seq_rows] == targets):
            self._seq_render()
            return
        # FIX-1: store the wait UNROUNDED so the table total agrees with
        # the left planner to the second (was round(.., 2) -> up to
        # 0.3 s/row drift between the two displays).
        wait_min = suggest_s / 60.0
        # DWELL-1: per-target floor from the wait-vs-T table.
        dwell_table = self._dwell_table_or_none()
        rows = []
        prev = None
        for t in targets:
            dT = None if prev is None else abs(t - prev)
            rate = None if (prev is None or dT == 0) \
                else self._seq_default_rate(t, prev)
            w = wait_min if dwell_table is None \
                else max(wait_min, dwell_from_table(dwell_table, t))
            rows.append({"target": t, "dT": dT, "rate": rate,
                         "wait": w, "status": "planned"})
            prev = t
        self.seq_rows = rows
        # Mirror the schedule's initial-sleep field as the initial wait.
        # Pre-run only: during a run seq_init_entry is disabled (writes
        # would be ignored) and the user's planned value must stand.
        # FIX-1: mirror in BOTH states — a disabled sleep must zero the
        # table's initial wait, or the two totals disagree.
        if (not self.is_running
                and getattr(self, "seq_init_entry", None) is not None):
            self.seq_init_entry.delete(0, tk.END)
            self.seq_init_entry.insert(
                0, (self.sleep_entry.get() or "0")
                if self.var_sleep_enabled.get() else "0")
        self._seq_render()

    def _dwell_table_or_none(self):
        """DWELL-1: parsed wait-vs-T table (T:min pairs, tolerance-table
        syntax), or None when the box is off / entry unparsable (a bad
        table only loses the floor — it never blocks planning)."""
        if not getattr(self, "var_dwell_table", None) \
                or not self.var_dwell_table.get():
            return None
        try:
            return parse_tol_table(self.dwell_table_entry.get())
        except (ValueError, tk.TclError) as e:
            self.log(f"Wait-vs-T table ignored (parse error: {e}).")
            return None

    def _seq_load_from_schedule(self):
        """Pull the current setpoints and rebuild a fresh default plan
        (discards previous rate/wait edits)."""
        if self.is_running:
            return
        try:
            targets = self._get_targets()
        except ValueError as e:
            messagebox.showerror("Schedule", f"Bad setpoint in list: {e}")
            return
        if not targets:
            messagebox.showwarning(
                "Empty Schedule",
                "Add setpoints first (Generate Steps or Manual Add).")
            return
        self._update_scan_estimate()
        try:
            window_min = float(self.entries["window_min"]["entry"].get())
            margin_min = float(self.entries["margin_min"]["entry"].get())
        except (ValueError, tk.TclError):
            window_min, margin_min = 7.0, 10.0
        sug_s = window_min * 60.0 + self._scan_est_s + margin_min * 60.0
        self._fill_timing_tab(targets, sug_s, keep_edits=False)
        self.log(f"PPMS sequence loaded ({len(targets)} setpoints): default "
                 f"wait {fmt_hms(sug_s)} per step, temperature-aware rates. "
                 f"Double-click Rate/Wait cells or use 'Set all' to edit.")

    def _export_seq(self):
        """SEQ-1: render the (edited) per-step plan into a MultiVu .seq
        file. Every line is validated against the exact grammar before
        the file can be saved (SEQ-2) — pre-run, user-initiated, so
        dialogs are fine here."""
        if self.is_running:
            return
        if not self.seq_rows:
            messagebox.showinfo(
                "Sequence", "No steps yet — click 'Load / reset from "
                            "schedule' first.")
            return
        mode = 1 if "(1)" in self.seq_mode_cb.get() else 0
        steps = []
        for r in self.seq_rows:
            target = float(r["target"])
            rate = r.get("rate")
            if not rate:
                # First setpoint has no ramp row in the table; MultiVu
                # still needs a rate. This is the initial cooldown:
                # ISSUE53-AB default 3 K/min, clamped to Max rate.
                rate = self._seq_clamp_rate(INITIAL_COOL_RATE_DEFAULT)
            wait_min = r.get("wait") or 0.0
            steps.append((target, float(rate), wait_min * 60.0))

        # ASCII only: MultiVu/DynaCool reads .seq files as ANSI, so any
        # non-ASCII character (em-dash, arrows, ...) shows up as mojibake
        # like 'a-euro-' garbage in the sequence editor.
        init_txt = self.seq_init_entry.get().strip()
        init_s = 0
        try:
            if init_txt:
                init_min = parse_duration_min(init_txt)
                if init_min < 0:
                    raise ValueError(init_txt)
                if init_min > 0:
                    init_s = int(round(init_min * 60.0))
        except ValueError:
            self.log(f"WARNING: Initial wait {init_txt!r} is not usable; "
                     "exporting without an initial hold.")
        note = None
        if init_s > 0:
            note = (f"Step 1 holds for {fmt_hms(init_s)} ({init_s} s, "
                    "WAI WAITFOR 0 0 0 0 0 from start) before its stable "
                    "WAITFOR to match PICA's initial sleep. Each 1 0 0 0 0 "
                    "WAITFOR starts only after the PPMS reports stable.")

        sample = self.lcr_entries["sample_name"].get().strip() or "Sample"
        text = render_fscan_seq(sample, steps, mode, initial_note=note,
                                initial_wait_s=init_s)
        errors = validate_ppms_seq(text)
        if errors:
            shown = "\n".join(errors[:8])
            if len(errors) > 8:
                shown += f"\n… and {len(errors) - 8} more."
            messagebox.showerror(
                "Invalid Sequence — NOT saved",
                "The exported plan has errors (check per-step rates and "
                f"waits in the table):\n\n{shown}")
            self.log(f"Sequence export blocked: {len(errors)} validation "
                     "error(s).")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".seq",
            initialfile=f"{sample}_Fscan.seq",
            filetypes=[("MultiVu sequence", "*.seq"),
                       ("All files", "*.*")])
        if not path:
            return
        if self.var_seq_log.get():
            # SEQ-LOG-1: the log file sits next to the saved .seq.
            log_path = ppms_log_path(path, sample)
            text = apply_ppms_log_line(text, render_ppms_log_line(
                log_path, sample, ppms_log_comment(
                    "PPMS Sync Fscan",
                    self.lcr_entries["ac_bias"].get().strip(),
                    self.lcr_entries["dc_bias"].get().strip())))
            errors = validate_ppms_seq(text)
            if errors:
                messagebox.showerror(
                    "Invalid Sequence — NOT saved",
                    "The PPMS data log line has errors:\n\n"
                    + "\n".join(errors[:8]))
                self.log(f"Sequence export blocked: {len(errors)} "
                         "validation error(s) in the LOG line.")
                return
            self.log(f"PPMS data log (MultiVu LOG): {log_path}")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.log(f"PPMS sequence exported and VALIDATED "
                     f"({len(steps)} steps, TMP mode {mode}): {path}")
        except OSError as e:
            messagebox.showerror("Save failed", str(e))
            return
        sleep_var = getattr(self, "var_sleep_enabled", None)
        sleep_ent = getattr(self, "sleep_entry", None)
        if sleep_var is not None and sleep_ent is not None:
            try:
                if sleep_var.get():
                    run_min = parse_duration_min(sleep_ent.get() or "0")
                    run_sleep_s = max(0, int(round(run_min * 60.0)))
                    run_desc = fmt_hms(run_sleep_s)
                else:
                    run_sleep_s = 0
                    run_desc = "0:00:00 (Initial sleep OFF)"
                if init_s != run_sleep_s:
                    self.log(
                        f"WARNING: Exported .seq initial wait "
                        f"({fmt_hms(init_s)}) differs from the run's "
                        f"Initial sleep ({run_desc}) — match them before "
                        "starting or the PPMS and scanner will start out "
                        "of sync.")
            except ValueError:
                self.log("WARNING: Could not parse the run's Initial sleep "
                         "entry to compare against the sequence Initial "
                         "wait.")
        # TIME-1: matched-timeout advice from THIS plan. Rule (Ref-A
        # forensic): the scanner's stabilization Timeout must not exceed
        # one PPMS step period (ramp + WAITFOR) minus the scan, or a
        # single timeout leaves the scanner a full step behind.
        self._update_scan_estimate()
        per_step_s = []
        prev_t = None
        for target, rate, wait_s in steps:
            if prev_t is not None and rate > 0:
                per_step_s.append(abs(target - prev_t) / rate * 60.0
                                  + wait_s)
            prev_t = target
        if per_step_s:
            shortest = min(per_step_s)
            rec_min = max(5.0, (shortest - self._scan_est_s - 120.0) / 60.0)
            self.log(f"Matched-timeout advice: shortest PPMS step in this "
                     f"plan is {fmt_hms(shortest)} (ramp + wait). Set the "
                     f"scanner's stabilization Timeout ≤ {rec_min:.0f} min "
                     f"(= step − scan {fmt_hms(self._scan_est_s)} − 2 min) "
                     f"so one timeout can never leave the scanner a full "
                     f"step behind the PPMS.")

    def _seq_render(self):
        """Redraw the sequence tree from self.seq_rows and refresh totals.
        Each row caches its ramp and step seconds for the total."""
        if not hasattr(self, "timing_tree"):
            return
        for iid in self.timing_tree.get_children():
            self.timing_tree.delete(iid)
        for i, r in enumerate(self.seq_rows):
            dT = r.get("dT")
            rate = r.get("rate")
            wait_min = r.get("wait", 0.0) or 0.0
            if i == 0 or dT is None or dT <= 0 or not rate:
                ramp_s = 0.0
                dT_txt = "—" if dT is None else f"{dT:.2f}"
                rate_txt = "—"
                ramp_txt = "—"
            else:
                ramp_s = dT / rate * 60.0
                dT_txt = f"{dT:.2f}"
                rate_txt = f"{rate:g}"
                ramp_txt = fmt_hms(ramp_s)
            wait_s = wait_min * 60.0
            step_s = ramp_s + wait_s
            r["_ramp_s"] = ramp_s
            r["_step_s"] = step_s
            self.timing_tree.insert("", "end", iid=f"s{i}", values=(
                i + 1, f"{r['target']:.2f}", dT_txt, rate_txt, ramp_txt,
                fmt_hms(wait_s), fmt_hms(step_s),
                r.get("status", "planned")))
        self._seq_recompute_total()

    def _seq_recompute_total(self):
        """Total = initial wait + Σ(ramp + wait); append the projected
        finish clock when a Start time is filled."""
        if not hasattr(self, "seq_total_lbl"):
            return
        try:
            init_min = parse_duration_min(self.seq_init_entry.get() or "0")
            if init_min < 0:
                init_min = 0.0
        except ValueError:
            init_min = 0.0
        steps_s = sum(r.get("_step_s", 0.0) for r in self.seq_rows)
        total_s = init_min * 60.0 + steps_s
        n = len(self.seq_rows)
        if n == 0:
            self.seq_total_lbl.config(
                text="Total: —  (click 'Load / reset from schedule')")
            return
        txt = (f"Total: {fmt_hms(total_s)}   (initial wait "
               f"{fmt_hms(init_min * 60.0)} + {n} step"
               f"{'' if n == 1 else 's'} {fmt_hms(steps_s)})")
        start_txt = self.time_start_entry.get().strip()
        if start_txt:
            try:
                start_min = parse_clock_minutes(
                    start_txt, self.time_start_ampm.get())
                # DATE-1: anchor the projection on the Start date so the
                # finish names its day when it rolls past midnight.
                d0 = (parse_date_opt(self.date_start_entry.get())
                      or date.today())
                start_dt = (datetime.combine(d0, datetime.min.time())
                            + timedelta(minutes=start_min))
                fin = start_dt + timedelta(seconds=total_s)
                txt += f"   →  finishes ~ {fmt_clock_dt(fin, start_dt)}"
            except ValueError:
                pass
        self.seq_total_lbl.config(text=txt)

    def _seq_set_all(self, field, entry):
        """Bulk-set the Rate or Wait column from the header entry."""
        if not self.seq_rows:
            messagebox.showinfo(
                "Sequence", "No steps yet — click 'Load / reset from "
                            "schedule' first.")
            return
        txt = entry.get().strip()
        try:
            if field == "wait":
                v = parse_duration_min(txt)
                if v < 0:
                    raise ValueError
            else:
                v = float(txt)
                if v <= 0:
                    raise ValueError
        except ValueError:
            messagebox.showerror(
                "Sequence",
                "Enter a positive number "
                + ("(min or h:mm) " if field == "wait" else "")
                + "to set the whole column.")
            return
        if field == "rate":
            v = self._seq_clamp_rate(v)
        for i, r in enumerate(self.seq_rows):
            if field == "rate" and (i == 0 or not r.get("dT")):
                continue  # first setpoint has no ramp
            r[field] = v
        self._seq_render()
        self.log(f"Sequence: set all {field} = {v:g}"
                 + (" min." if field == "wait" else " K/min."))

    def _seq_on_double_click(self, event):
        """Open an in-place editor for a Rate or Wait cell."""
        if self.is_running:
            return
        if self.timing_tree.identify_region(event.x, event.y) != "cell":
            return
        col = self.timing_tree.identify_column(event.x)
        rowid = self.timing_tree.identify_row(event.y)
        if not rowid or not col:
            return
        try:
            col_name = self.TIMING_COLS[int(col.replace("#", "")) - 1]
            idx = int(rowid[1:])
        except (ValueError, IndexError):
            return
        if col_name not in ("rate", "wait"):
            return
        if not (0 <= idx < len(self.seq_rows)):
            return
        if col_name == "rate" and (idx == 0 or not self.seq_rows[idx].get("dT")):
            return  # first setpoint has no ramp
        bbox = self.timing_tree.bbox(rowid, col)
        if not bbox:
            return
        self._seq_edit_cell(idx, col_name, bbox)

    def _seq_apply_cell_value(self, idx, col_name, raw):
        """Parse/validate a raw cell string and write it into seq_rows[idx].
        Rate must be > 0 (clamped to Max rate); wait may be >= 0 and accepts
        min or H:MM. Re-renders on success. Returns (ok, error_message)."""
        if not (0 <= idx < len(self.seq_rows)):
            return False, "Row no longer exists."
        try:
            if col_name == "wait":
                v = parse_duration_min(raw)
                if v < 0:
                    raise ValueError
            else:
                v = float(raw)
                if v <= 0:
                    raise ValueError
        except (ValueError, TypeError):
            return False, (
                "Wait must be a non-negative number (min or h:mm)."
                if col_name == "wait"
                else "Rate must be a positive number (K/min).")
        if col_name == "rate":
            v = self._seq_clamp_rate(v)
        self.seq_rows[idx][col_name] = v
        self._seq_render()
        return True, ""

    def _seq_edit_cell(self, idx, col_name, bbox):
        x, y, w, h = bbox
        cur = self.seq_rows[idx][col_name]
        editor = ttk.Entry(self.timing_tree)
        editor.place(x=x, y=y, width=w, height=h)
        editor.insert(0, f"{cur:g}" if cur is not None else "")
        editor.select_range(0, tk.END)
        editor.focus_set()
        state = {"done": False}

        def commit(event=None):
            if state["done"]:
                return
            state["done"] = True
            raw = editor.get().strip()
            editor.destroy()
            ok, err = self._seq_apply_cell_value(idx, col_name, raw)
            if not ok:
                messagebox.showerror("Sequence", err)

        def cancel(event=None):
            if state["done"]:
                return
            state["done"] = True
            editor.destroy()

        editor.bind("<Return>", commit)
        editor.bind("<KP_Enter>", commit)
        editor.bind("<FocusOut>", commit)
        editor.bind("<Escape>", cancel)

    def _apply_timing_row(self, m):
        """During a run: replace a step's planned Wait with the MEASURED
        PPMS wait (settle + scan + margin) and update its status. Planned
        rate/ramp are kept; the total re-projects live."""
        idx = m["index"]
        if 0 <= idx < len(self.seq_rows):
            self.seq_rows[idx]["wait"] = round(m["suggest_s"] / 60.0, 2)
            self.seq_rows[idx]["status"] = f"measured · {m['status']}"
            self._seq_render()

    # ------------------------------------------------------------
    # Queue plumbing
    # ------------------------------------------------------------
    def _put_gui_msg(self, msg_type, **kw):
        kw["type"] = msg_type
        self.gui_queue.put(kw)

    def _process_gui_queue(self):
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
                elif t == "beep":
                    self._beep()
                elif t == "temp_point":
                    self.plot_t.append(m["t"])
                    self.plot_temp.append(m["temp"])
                    self.plot_target.append(m["target"])
                    if m["measuring"] == 1:
                        self.meas_t.append(m["t"])
                        self.meas_temp.append(m["temp"])
                    self.lbl_temp_now.config(text=f"{m['temp']:.3f} K")
                    self._temp_plot_dirty = True
                elif t == "band":
                    self._band_params = (m["center"], m["halfw"])
                    self._band_dirty = True
                    self._temp_plot_dirty = True
                elif t == "pause_state":
                    self.pause_button.config(
                        text="Resume" if m["paused"] else "Pause")
                elif t == "scan_reset":
                    self.scan_f.clear(); self.scan_cp.clear(); self.scan_g.clear()
                    self._decade_ylims.clear()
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
                elif t == "point_time":
                    self._measured_point_s = m["avg"]
                    self._update_scan_estimate()
                elif t == "timing_row":
                    self._apply_timing_row(m)
                elif t == "sequence_complete":
                    # UNAT-1: never open a modal dialog from the queue
                    # pump — it would block all further queue processing
                    # (logs, plots, worker_done) until someone clicks OK,
                    # and unattended runs have nobody in the lab.
                    # HARD-5: the UI is re-enabled ONLY on worker_done —
                    # the worker is still closing instruments here, and a
                    # re-enabled Start could launch a second worker onto
                    # the same VISA sessions.
                    self.log("★★★ SEQUENCE COMPLETE — all schedule steps "
                             "measured. Data is on disk. ★★★")
                    self._beep()
                elif t == "worker_done":
                    self.set_ui_state(running=False)
                    self._update_status_ui("IDLE", self.CLR_HEADER)
                    break
        except queue.Empty:
            pass
        if self.worker_thread and self.worker_thread.is_alive():
            self.root.after(50, self._process_gui_queue)
        elif not self.gui_queue.empty():
            self.root.after(50, self._process_gui_queue)

    # ------------------------------------------------------------
    # Impedance math (carried over verbatim from E4980A program)
    # ------------------------------------------------------------
    def calculate_impedance_parameters(self, f, R, X, status=0):
        if (status in (-1, 1, 2)
                or not math.isfinite(R) or not math.isfinite(X)
                or abs(R) >= 9.0e37 or abs(X) >= 9.0e37):
            return [float("nan")] * 18
        omega = 2 * np.pi * f
        omega_safe = omega if omega != 0 else 1e-20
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
        Cs_dp = D * Cs   # legacy LabVIEW series-model loss convention
        return [Q, D, G, B, Cp, Lp, Cs, Ls, Z_mag, theta_rad, X, R,
                theta_deg, Rp, Y_mag, omega, Cp_dp, Cs_dp]

    # ============================================================
    # WORKER THREAD (owns both instruments)
    # ============================================================
    def _hardware_worker_loop(self):
        self.start_time = time.time()
        self.tlog_path = None
        self.timing_path = None
        self._pending_rows.clear()
        self._write_error_logged = False
        try:
            self._put_gui_msg("log", text="Connecting to probe thermometer "
                                          "(Cryo-con Model 34, read-only)…")
            idn = self.thermo_backend.connect(self.params["thermo_visa"])
            # CC34-2: units and a live sensor are checked once, here at
            # Start, where a wrong channel can still be named by letter
            # instead of silently logging Celsius for days.
            t_now = self.thermo_backend.verify_channel(
                self.params["channel"])
            self._put_gui_msg("log",
                text=f"Thermometer: {idn} "
                     f"(channel {self.params['channel']}, "
                     f"{t_now:.3f} K, units K)")

            self._put_gui_msg("log", text="Connecting to Keysight E4980A…")
            self.lcr_backend.initialize_instrument(self.lcr_params)
            self._put_gui_msg("log", text="E4980A initialized.")

            # HARD-1: both logs are written open/append/close + fsync per
            # row — no handle is held, so a power cut or disk hiccup can
            # never lose or corrupt previously written rows.
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_sample = sanitize_sample_name(
                self.lcr_params["sample_name"])
            self.tlog_path = os.path.join(
                self.save_dir,
                f"{safe_sample}_{stamp}_TempLog.csv",
            )
            self._write_or_buffer(self.tlog_path, self._csv_line(
                ["Timestamp", "Elapsed_s", "Target_K", "Sample_T_K",
                 "Measuring", "Phase"]))
            self._put_gui_msg("log", text=f"Temperature log: {self.tlog_path}")

            self.timing_path = os.path.join(
                self.save_dir,
                f"{safe_sample}_{stamp}_TimingLog.csv",
            )
            self._write_or_buffer(self.timing_path, self._csv_line(
                ["Step", "Target_K", "Step_start", "Sleep_used_s",
                 "Stab_wait_s", "Stab_outcome", "Scan_s",
                 "TempDriftDuringScan",
                 "Suggested_PPMS_wait_s", "Suggested_PPMS_wait_hms"]))
            self._put_gui_msg("log", text=f"Timing log: {self.timing_path}")

            total_pts = len(self.schedule) * len(self.sweep_frequencies)
            done_pts = 0
            n_steps = len(self.schedule)

            # Phase 0: ONE-TIME initial sleep (first big PPMS cooldown)
            initial_sleep_used_s = 0.0
            p = self.params
            if p["sleep_enabled"] and p["initial_sleep_min"] > 0 \
                    and self.is_running:
                first_target = (self.schedule[0] if self.schedule
                                else float("nan"))
                if self.schedule:
                    self._send_band_msg(first_target)
                outcome, initial_sleep_used_s = self._sleep_phase(
                    first_target, p["initial_sleep_min"] * 60.0)
                if outcome == "stopped":
                    self.is_running = False

            if p.get("agnostic") and self.is_running:
                # AGNOSTIC-1: no schedule — follow PPMS plateaus.
                self._run_agnostic_loop(initial_sleep_used_s)
                n_steps = 0   # the schedule loop below is bypassed
            i = 0
            first_step = True
            while self.is_running and i < n_steps:
                target = self.schedule[i]
                self._put_gui_msg("log",
                    text=f"--- Step {i+1}/{n_steps}: target {target} K ---")
                self._send_band_msg(target)

                step_start_dt = datetime.now()
                sleep_used_s = initial_sleep_used_s if first_step else 0.0

                # Phase 1: WAIT_STABLE (active detection)
                stab_outcome, settle_s = self._wait_for_stability(target)
                if stab_outcome == "stopped" or not self.is_running:
                    break
                if stab_outcome == "timeout":
                    self._put_gui_msg("log",
                        text=f"⚠️⚠️ STABILIZATION TIMEOUT at {target} K after "
                             f"{settle_s/60.0:.1f} min — proceeding with the "
                             f"sweep anyway (unattended-run policy). "
                             f"Check this data point!")
                    # DESYNC-1: loud mislabel-risk alarm whenever the
                    # sample sits outside the guard around the target.
                    eff_tol = tol_from_table(p.get("tol_table"), target,
                                             p["tol"])
                    halfw = p["guard"] if p["guard"] > 0 else 2.0 * eff_tol
                    if math.isfinite(self._last_temp) \
                            and abs(self._last_temp - target) > halfw:
                        self._put_gui_msg("log",
                            text=f"⚠️⚠️ DESYNC / MISLABEL RISK: sample reads "
                                 f"{self._last_temp:.2f} K but this step is "
                                 f"labelled {target} K (> ±{halfw:g} K). The "
                                 f"PPMS has probably run ahead of this "
                                 f"scanner — lengthen its WAITFOR dwells!")
                        self._put_gui_msg("beep")
                        if p.get("resync"):
                            j = self._resync_step(i)
                            if j is not None:
                                for k in range(i, j):
                                    # skipped steps: explicit TimingLog rows
                                    self._write_or_buffer(
                                        self.timing_path, self._csv_line(
                                            [k + 1,
                                             f"{self.schedule[k]:.4f}",
                                             step_start_dt.strftime(
                                                 "%Y-%m-%d %H:%M:%S"),
                                             "0.0", "0.0", "SKIPPED-resync",
                                             "0.0", 0, "0.0", "-"]))
                                    self._put_gui_msg(
                                        "timing_row", index=k,
                                        target=self.schedule[k],
                                        sleep_s=0.0, settle_s=0.0,
                                        scan_s=0.0, suggest_s=0.0,
                                        status="SKIPPED (resync)")
                                i = j
                                continue   # redo stability at the new target
                elif stab_outcome == "forced":
                    self._put_gui_msg("log",
                        text=f"⏭ Stability wait skipped by user at {target} K "
                             f"— starting sweep immediately.")

                # Phase 2: SCAN
                self._put_gui_msg("log",
                    text=f"Starting frequency sweep at {target} K "
                         f"(sample reads {self._last_temp:.3f} K).")
                self._put_gui_msg("status",
                    text=f"SCANNING AT {target} K", color=self.CLR_ACCENT_GREEN)
                self._put_gui_msg("beep")
                # UI-4: clear the held previous spectrum only NOW, when
                # new points are imminent (was at the top of the loop).
                self._put_gui_msg("scan_reset", target=target)
                done_pts, scan_s, drift_flag = self._run_frequency_sweep(
                    target, done_pts, total_pts)

                self._write_timing_row(
                    i, target, step_start_dt, sleep_used_s, settle_s,
                    stab_outcome, scan_s, drift_flag)
                first_step = False
                if not self.is_running:
                    break
                self._put_gui_msg("scan_done", target=target)  # UI-4
                self._put_gui_msg("log",
                    text=f"Sweep done at {target} K. Proceeding.")
                i += 1

            if self.is_running:
                self._put_gui_msg("log", text="Sequence complete.")
                self._put_gui_msg("status", text="COMPLETE", color=self.CLR_ACCENT_GREEN)
                self._put_gui_msg("sequence_complete")

        except Exception as e:
            self._put_gui_msg("log",
                text=f"CRITICAL: {e}\n{traceback.format_exc()}")
            self._put_gui_msg("status", text="ERROR", color=self.CLR_ACCENT_RED)
        finally:
            try:
                self.lcr_backend.close_instrument()
            except Exception as e:
                print(f"LCR shutdown warning: {e}")
            try:
                self.thermo_backend.shutdown()
            except Exception as e:
                print(f"Thermometer shutdown warning: {e}")
            self._close_data_file()
            self.is_running = False
            self._worker_phase = None
            self._paused = False
            self._skip_requested = False
            self._put_gui_msg("worker_done")

    # ------------------------------------------------------------
    # Worker phases
    # ------------------------------------------------------------
    def _send_band_msg(self, target):
        """Tolerance band drawn on the plot: ±tol around the target in the
        band modes; ±guard (if set, else ±2·tol) in pure flatness mode.
        TOL-1: the plotted band uses the same per-target effective
        tolerance as the stability check, so what you see is what is
        tested."""
        p = self.params
        tol = tol_from_table(p.get("tol_table"), target, p["tol"])
        if p["mode"] == "flat":
            halfw = p["guard"] if p["guard"] > 0 else 2.0 * tol
        else:
            halfw = tol
        self._put_gui_msg("band", center=target, halfw=halfw)

    def _sleep_phase(self, target, sleep_s):
        """Phase 0: ONE-TIME initial wait while the PPMS finishes its
        first cooldown. Pause freezes the countdown (deadline shifts);
        Skip ends the sleep early. SMART-1: when enabled, the sleep also
        ends as soon as cooldown-end is DETECTED from the probe (dip
        below Base arm, rise 2 K off the minimum, held 3 min) — the
        timed sleep then only acts as a fallback ceiling.
        Returns (outcome, used_s);
        outcome in "done" | "detected" | "skipped" | "stopped"."""
        p = self.params
        self._worker_phase = "SLEEP"
        phase_start = time.time()
        deadline = phase_start + sleep_s
        smart = bool(p.get("smart_sleep"))
        det = TurnaroundDetector()
        confirm = SustainedCondition(180.0)   # 3 min "definitely sure"
        # AGNOS-1: no schedule -> target is NaN; name the mode instead.
        target_txt = (f"{target} K" if math.isfinite(target)
                      else "first plateau (agnostic)")
        self._put_gui_msg("log",
            text=f"Initial sleep {fmt_hms(sleep_s)} before stability "
                 f"detection at {target_txt} (skip with 'Skip Step')."
                 + (f" Smart end armed: dip below {p['smart_arm']:g} K, "
                    "rise 2 K, hold 3 min." if smart else ""))
        try:
            while self.is_running and time.time() < deadline:
                if self._process_cmd_queue():
                    return "stopped", time.time() - phase_start
                if self._skip_requested:
                    self._skip_requested = False
                    self._put_gui_msg("log",
                        text="⏭ Sleep skipped — starting stability detection.")
                    return "skipped", time.time() - phase_start
                temp = self._log_temperature_point(target, measuring_flag=0)
                if self._paused:
                    deadline += p["delay"]   # paused time doesn't count
                    self._put_gui_msg("status",
                        text=f"PAUSED (sleeping, target {target_txt})",
                        color=self.CLR_ACCENT_GOLD)
                else:
                    if smart:
                        det.update(temp)
                        if confirm.update(
                                det.warming_started(p["smart_arm"], 2.0)):
                            used = time.time() - phase_start
                            self._put_gui_msg("log",
                                text=f"COOLDOWN END DETECTED after "
                                     f"{fmt_hms(used)} (min "
                                     f"{det.min_T:.2f} K, now "
                                     f"{det.last_T:.2f} K) — ending the "
                                     f"initial sleep "
                                     f"{fmt_hms(sleep_s)} early; starting "
                                     "stability detection.")
                            self._put_gui_msg("beep")
                            return "detected", used
                    remaining = deadline - time.time()
                    self._put_gui_msg("status",
                        text=(f"SLEEPING — {fmt_hms(remaining)} left "
                              f"(of {fmt_hms(sleep_s)}) | {target_txt}"
                              + (" | auto-end on warming" if smart else "")),
                        color=self.CLR_SLEEP)
                time.sleep(p["delay"])
        finally:
            self._worker_phase = None
        return "done", time.time() - phase_start

    def _window_check(self, window, target, p):
        """Rolling-window stability test with three modes.

        Returns (ok, metrics) where metrics is a dict with span, max_dev,
        pkpk, mean, drift (all None until >= 5 points collected).
        ok requires the window to span >= 95% of the configured length,
        plus, per mode:
          band      : max |T - target| <= tol  AND |drift| <= limit
          flat      : peak-to-peak <= 2*tol AND |drift| <= limit AND
                      (guard off OR |mean - target| <= guard)
          flat_band : flatness AND max |T - target| <= tol AND drift
        """
        if len(window) < 5:
            return False, None
        t0 = window[0][0]
        span = window[-1][0] - t0
        temps = np.array([w[1] for w in window])
        times = np.array([w[0] - t0 for w in window])
        max_dev = float(np.max(np.abs(temps - target)))
        pkpk = float(np.max(temps) - np.min(temps))
        mean = float(np.mean(temps))
        drift = 0.0
        if span > 1.0:
            drift = float(np.polyfit(times, temps, 1)[0]) * 60.0  # K/min
        metrics = {"span": span, "max_dev": max_dev, "pkpk": pkpk,
                   "mean": mean, "drift": drift}

        # TOL-1: per-target effective tolerance (probe offset grows at
        # low T). Drift limit is deliberately NOT table-widened — it is
        # the offset-immune "still equilibrating" guard.
        tol = tol_from_table(p.get("tol_table"), target, p["tol"])
        span_ok = span >= 0.95 * p["window_min"] * 60.0
        drift_ok = abs(drift) <= p["drift"]
        band_ok = max_dev <= tol
        flat_ok = pkpk <= 2.0 * tol
        guard_ok = p["guard"] <= 0 or abs(mean - target) <= p["guard"]

        mode = p["mode"]
        if mode == "band":
            ok = span_ok and band_ok and drift_ok
        elif mode == "flat":
            ok = span_ok and flat_ok and drift_ok and guard_ok
        else:  # flat_band
            ok = span_ok and flat_ok and band_ok and drift_ok
        return ok, metrics

    def _wait_for_stability(self, target):
        """Phase 1: rolling-window stabilization detection.
        Returns (outcome, wait_s) with outcome in
        "stable" | "timeout" | "forced" | "stopped".
        wait_s excludes paused time."""
        p = self.params
        self._worker_phase = "WAIT_STABLE"
        window = deque()
        phase_start = time.time()
        paused_s = 0.0
        last_status = 0.0
        # TOL-1: announce the effective tolerance for this step
        eff_tol = tol_from_table(p.get("tol_table"), target, p["tol"])
        if p.get("tol_table"):
            note = ""
            if target < p["tol_table"][0][0]:
                note = (" (EXTRAPOLATED below the table's "
                        f"{p['tol_table'][0][0]:g} K entry)")
            self._put_gui_msg("log",
                text=f"Effective tolerance at {target} K: "
                     f"±{eff_tol:g} K [table]{note}")
        self._put_gui_msg("status",
            text=f"WAITING FOR STABILITY at {target} K",
            color=self.CLR_STABLE_WAIT)
        try:
            while self.is_running:
                if self._process_cmd_queue():
                    return "stopped", time.time() - phase_start - paused_s
                if self._skip_requested:
                    self._skip_requested = False
                    return "forced", time.time() - phase_start - paused_s

                temp = self._log_temperature_point(target, measuring_flag=0)
                now = time.time()

                if self._paused:
                    paused_s += p["delay"]
                    window.clear()
                    self._put_gui_msg("status",
                        text=f"PAUSED (stability wait, target {target} K)",
                        color=self.CLR_ACCENT_GOLD)
                    time.sleep(p["delay"])
                    continue

                if math.isfinite(temp):   # GLITCH-1: never poison the window
                    window.append((now, temp))
                soak_s = p["window_min"] * 60.0
                while window and (now - window[0][0]) > soak_s:
                    window.popleft()

                ok, m = self._window_check(window, target, p)
                if ok:
                    wait_s = time.time() - phase_start - paused_s
                    self._put_gui_msg("log",
                        text=f"STABLE at {target} K after {fmt_hms(wait_s)}: "
                             f"mean {m['mean']:.3f} K, p-p {m['pkpk']:.3f} K, "
                             f"drift {m['drift']:+.3f} K/min, max dev from "
                             f"target {m['max_dev']:.3f} K over last "
                             f"{p['window_min']:g} min "
                             f"[{p['mode']} criterion].")
                    return "stable", wait_s
                if now - last_status > 3.0:
                    last_status = now
                    if m is not None:
                        fill = min(100.0, 100.0 * m["span"]
                                   / (p["window_min"] * 60.0))
                        self._put_gui_msg("status",
                            text=(f"WAITING STABILITY {target} K | "
                                  f"window {fill:.0f}% | "
                                  f"p-p {m['pkpk']:.3f} K | "
                                  f"drift {m['drift']:+.3f} K/min"),
                            color=self.CLR_STABLE_WAIT)

                if p["stab_timeout"] > 0 and \
                        (now - phase_start - paused_s) > p["stab_timeout"] * 60.0:
                    return "timeout", time.time() - phase_start - paused_s

                time.sleep(p["delay"])
        finally:
            self._worker_phase = None
        return "stopped", time.time() - phase_start - paused_s

    # ------------------------------------------------------------
    # RESYNC-1: catch up with a PPMS that ran ahead
    # ------------------------------------------------------------
    def _resync_step(self, i):
        """Called on a diverged stabilization timeout at step i. Returns
        the index j > i of the LATER schedule setpoint the measured
        temperature fits best — only if it fits strictly better than
        the current step's setpoint — else None (no jump)."""
        T = self._last_temp
        if not math.isfinite(T):
            return None
        best, best_d = None, abs(self.schedule[i] - T)
        for j in range(i + 1, len(self.schedule)):
            d = abs(self.schedule[j] - T)
            if d < best_d:
                best, best_d = j, d
        if best is not None:
            self._put_gui_msg("log",
                text=f"⏩ RESYNC: sample at {T:.2f} K matches setpoint "
                     f"{self.schedule[best]:g} K (step {best+1}) better "
                     f"than {self.schedule[i]:g} K (step {i+1}) — jumping "
                     f"forward; steps {i+1}..{best} logged as SKIPPED. "
                     f"Redoing stability detection at the new target.")
            self._put_gui_msg("beep")
        return best

    # ------------------------------------------------------------
    # AGNOSTIC-1: setpoint-free plateau follower
    # ------------------------------------------------------------
    def _run_agnostic_loop(self, initial_sleep_used_s):
        """No schedule, no step counter, nothing to desync: the PPMS
        owns the temperature plan entirely; this loop just detects each
        plateau (self-referenced flatness + drift over the window),
        labels the sweep with the MEDIAN measured temperature and waits
        for the next plateau (which must sit at least agn_min_dT away
        from the last scanned one). Runs until Stop."""
        p = self.params
        n_scan = 0
        last_label = None
        first = True
        self._put_gui_msg("log",
            text="AGNOSTIC MODE: no setpoint schedule — every detected "
                 "plateau (peak-to-peak ≤ 2×Tol AND |drift| ≤ limit over "
                 f"the {p['window_min']:g}-min window) is scanned and "
                 "labelled with the measured MEDIAN temperature. Next "
                 f"plateau must differ by ≥ {p['agn_min_dT']:g} K. "
                 "Runs until Stop.")
        while self.is_running:
            step_start_dt = datetime.now()
            outcome, label_T, settle_s = self._wait_for_plateau(last_label)
            if outcome != "plateau" or not self.is_running:
                break
            n_scan += 1
            self._put_gui_msg("log",
                text=f"Plateau #{n_scan} detected at {label_T:.3f} K "
                     f"after {fmt_hms(settle_s)} — starting sweep.")
            self._put_gui_msg("status",
                text=f"SCANNING AT {label_T:.2f} K",
                color=self.CLR_ACCENT_GREEN)
            self._put_gui_msg("beep")
            self._put_gui_msg("scan_reset", target=label_T)
            _, scan_s, drift_flag = self._run_frequency_sweep(
                label_T, 0, len(self.sweep_frequencies))
            self._write_timing_row(
                n_scan - 1, label_T, step_start_dt,
                initial_sleep_used_s if first else 0.0,
                settle_s, "plateau", scan_s, drift_flag)
            first = False
            if not self.is_running:
                break
            self._put_gui_msg("scan_done", target=label_T)
            last_label = label_T
            self._put_gui_msg("log",
                text=f"Sweep done at {label_T:.3f} K. Watching for the "
                     f"next plateau (≥ {p['agn_min_dT']:g} K away)…")

    def _wait_for_plateau(self, last_label):
        """AGNOSTIC-1 stability wait: SELF-referenced — no target. The
        rolling window must span the configured length with peak-to-peak
        ≤ 2×Tol (tolerance table evaluated at the window MEAN) and
        |drift| ≤ the limit. A plateau within agn_min_dT of the last
        scanned one does not count (still the same plateau). The
        stabilization timeout only logs a heads-up here — with no label
        to get wrong there is nothing to force. 'Skip Step' scans the
        current window immediately.
        Returns (outcome, label_T, wait_s); outcome 'plateau'|'stopped';
        label_T = median of the window."""
        p = self.params
        self._worker_phase = "WAIT_STABLE"
        window = deque()
        phase_start = time.time()
        paused_s = 0.0
        last_status = 0.0
        timeout_warned = False

        def window_median():
            return float(np.median([w[1] for w in window]))

        try:
            while self.is_running:
                if self._process_cmd_queue():
                    break
                if self._skip_requested:
                    self._skip_requested = False
                    if window:
                        self._put_gui_msg("log",
                            text="⏭ Plateau wait skipped by user — "
                                 "scanning the current temperature.")
                        return ("plateau", window_median(),
                                time.time() - phase_start - paused_s)
                temp = self._log_temperature_point(float("nan"),
                                                   measuring_flag=0)
                now = time.time()
                if self._paused:
                    paused_s += p["delay"]
                    window.clear()
                    self._put_gui_msg("status",
                        text="PAUSED (plateau watch)",
                        color=self.CLR_ACCENT_GOLD)
                    time.sleep(p["delay"])
                    continue
                if math.isfinite(temp):   # GLITCH-1 filtered upstream
                    window.append((now, temp))
                soak_s = p["window_min"] * 60.0
                while window and (now - window[0][0]) > soak_s:
                    window.popleft()

                ok = False
                m = None
                if len(window) >= 5:
                    t0 = window[0][0]
                    temps = np.array([w[1] for w in window])
                    times = np.array([w[0] - t0 for w in window])
                    span = window[-1][0] - t0
                    pkpk = float(np.max(temps) - np.min(temps))
                    mean = float(np.mean(temps))
                    med = float(np.median(temps))
                    drift = 0.0
                    if span > 1.0:
                        drift = float(np.polyfit(times, temps, 1)[0]) * 60.0
                    tol = tol_from_table(p.get("tol_table"), mean, p["tol"])
                    m = {"span": span, "pkpk": pkpk, "mean": mean,
                         "med": med, "drift": drift, "tol": tol}
                    ok = (span >= 0.95 * soak_s
                          and pkpk <= 2.0 * tol
                          and abs(drift) <= p["drift"])
                    if ok and last_label is not None \
                            and abs(med - last_label) < p["agn_min_dT"]:
                        ok = False   # still sitting on the scanned plateau
                if ok:
                    wait_s = time.time() - phase_start - paused_s
                    self._put_gui_msg("log",
                        text=f"PLATEAU at {m['med']:.3f} K (median; mean "
                             f"{m['mean']:.3f} K, p-p {m['pkpk']:.3f} K, "
                             f"drift {m['drift']:+.3f} K/min, tol "
                             f"±{m['tol']:g} K) after {fmt_hms(wait_s)}.")
                    return "plateau", m["med"], wait_s

                if now - last_status > 3.0:
                    last_status = now
                    if m is not None:
                        fill = min(100.0, 100.0 * m["span"] / soak_s)
                        extra = ""
                        if last_label is not None \
                                and abs(m["med"] - last_label) \
                                < p["agn_min_dT"]:
                            extra = (f" | still at scanned "
                                     f"{last_label:.2f} K plateau")
                        self._put_gui_msg("status",
                            text=(f"PLATEAU WATCH ~{m['med']:.2f} K | "
                                  f"window {fill:.0f}% | "
                                  f"p-p {m['pkpk']:.3f} K | "
                                  f"drift {m['drift']:+.3f} K/min"
                                  + extra),
                            color=self.CLR_STABLE_WAIT)
                        # band drawn around the CURRENT median
                        self._put_gui_msg("band", center=m["med"],
                                          halfw=m["tol"])

                if (not timeout_warned and p["stab_timeout"] > 0
                        and (now - phase_start - paused_s)
                        > p["stab_timeout"] * 60.0):
                    timeout_warned = True
                    self._put_gui_msg("log",
                        text=f"Note: no plateau within "
                             f"{p['stab_timeout']:g} min — still watching "
                             "(agnostic mode has no label to get wrong).")

                time.sleep(p["delay"])
        finally:
            self._worker_phase = None
        return "stopped", float("nan"), time.time() - phase_start - paused_s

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
                elif kind == "params":
                    updates = cmd[1]
                    self.params.update(updates)
                    self._put_gui_msg("log", text=f"Params applied: {updates}")
        except queue.Empty:
            pass
        return False

    # ------------------------------------------------------------
    # HARD-1: durable, buffered file writes (worker thread only)
    # ------------------------------------------------------------
    @staticmethod
    def _csv_line(fields):
        """Comma-joined CSV row. Every field this program writes is
        comma-free by construction (numbers, ISO timestamps, single
        words), so no quoting is needed."""
        return ",".join(str(v) for v in fields) + "\n"

    @staticmethod
    def _durable_append(path, text):
        """Append text and force it to the physical disk immediately, so
        a sudden power cut cannot lose OS-buffered rows. A write that
        fails half-way (disk full) is taken back before it is retried."""
        data = memoryview(text.replace("\n", os.linesep).encode("utf-8"))
        with open(path, "ab", buffering=0) as fh:
            start = fh.seek(0, os.SEEK_END)
            try:
                while data:
                    data = data[fh.write(data):]
            except OSError:
                fh.truncate(start)       # no half row, nothing twice
                raise
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass      # already written: keeping it would write it twice

    def _write_or_buffer(self, path, text):
        """Write a row durably; on a disk/share hiccup, buffer it for
        retry on the next write so measured data is never silently
        dropped. While a file has rows pending, its new rows join the
        buffer to preserve per-file ordering."""
        self._flush_pending_rows()
        if path in self._pending_rows:
            self._pending_rows[path].append(text)
            return
        try:
            self._durable_append(path, text)
        except OSError as e:
            self._pending_rows[path] = [text]
            if not self._write_error_logged:
                self._write_error_logged = True
                self._put_gui_msg("log",
                    text=f"⚠️ WRITE ERROR: {e} — buffering rows and "
                         "retrying on every subsequent write.")

    def _flush_pending_rows(self):
        """Write the rows that were held back, file by file and in order. A
        file that is still locked keeps its own rows and no others."""
        for path in list(self._pending_rows):
            try:
                with open(path, "ab"):
                    pass         # still locked: leave before joining rows
                self._durable_append(path, "".join(self._pending_rows[path]))
            except OSError:
                continue         # still failing; retry next write
            del self._pending_rows[path]
        if self._write_error_logged and not self._pending_rows:
            self._write_error_logged = False
            self._put_gui_msg("log",
                text="Write path recovered; buffered rows flushed.")

    def _rescue_pending_rows(self):
        """A data file is still locked at Stop (open in Excel?): put its
        buffered rows into a new file beside it instead of losing them."""
        rows, self._pending_rows = self._pending_rows, {}
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for path, texts in rows.items():
            stem, ext = os.path.splitext(path)
            rescue = f"{stem}_RESCUED_{stamp}{ext}"
            # The header of the locked file ('#' lines and column names)
            # goes on top; Excel still lets others read the file.
            head = ""
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        head += line
                        if not line.startswith("#"):
                            break
            except OSError:
                pass
            if (not head and path.endswith("_FreqScan.txt")
                    and not texts[0].startswith("#")):
                head = LCR_Backend.DATA_HEADER + "\n"
            try:
                self._durable_append(rescue, head + "".join(texts))
                self._put_gui_msg("log",
                    text=f"WARNING: {os.path.basename(path)} was still "
                         f"locked. Its last {len(texts)} row(s) are in "
                         f"{os.path.basename(rescue)}.")
            except OSError as e:
                self._put_gui_msg("log",
                    text=f"WARNING: {len(texts)} row(s) for {path} could "
                         f"not be written: {e}")

    # ------------------------------------------------------------
    # HARD-2: retry-forever comm recovery (worker thread only)
    # ------------------------------------------------------------
    def _reconnect_with_backoff(self, name, reconnect_fn, attempt):
        """Reconnect one instrument with escalating waits between tries
        (5 -> 10 -> 30 -> 60 s cap). Loops until reconnected; returns
        False only if Stop was requested while waiting or reconnecting.
        Stop stays responsive (cmd queue polled every second)."""
        backoffs = (5, 10, 30, 60)
        while self.is_running:
            delay_s = backoffs[min(attempt - 1, len(backoffs) - 1)]
            self._put_gui_msg("status",
                text=f"COMM ERROR ({name}) — reconnecting…",
                color=self.CLR_ACCENT_RED)
            self._put_gui_msg("log",
                text=f"Reconnect ({name}) attempt #{attempt} in {delay_s} s "
                     "(Stop stays responsive)…")
            deadline = time.time() + delay_s
            while time.time() < deadline:
                if self._process_cmd_queue():
                    return False
                time.sleep(1.0)
            try:
                reconnect_fn()
                self._put_gui_msg("log",
                    text=f"{name} reconnected. Resuming where it left off.")
                return True
            except Exception as e:
                self._put_gui_msg("log", text=f"Reconnect ({name}) failed: {e}")
                attempt += 1
        return False

    _last_temp = float("nan")
    _overtemp_warned = False
    _glitch_candidate = None   # GLITCH-1: last rejected "jump" reading
    _glitch_total = 0
    _invalid_streak = 0        # CC34-8: consecutive polls never recovered
    _invalid_recoveries = 0    # CC34-8: points saved by a re-read
    _sensor_down_logged = False

    def _validate_probe_reading(self, raw):
        """GLITCH-1: True if the reading is physically plausible.
        Rejects the 0.000-K sensor dropout (raw ≤ 1 K) and any
        jump > GLITCH_JUMP_K from the last valid reading in one poll.
        A REAL large step (e.g. after a long comm outage) is accepted
        once two consecutive readings agree within GLITCH_CONFIRM_K."""
        if raw is None or not math.isfinite(raw) or raw <= GLITCH_LOW_K:
            self._glitch_candidate = None
            return False
        if math.isfinite(self._last_temp) \
                and abs(raw - self._last_temp) > GLITCH_JUMP_K:
            cand = self._glitch_candidate
            if cand is not None and abs(raw - cand) <= GLITCH_CONFIRM_K:
                self._glitch_candidate = None
                self._put_gui_msg("log",
                    text=f"Large temperature step CONFIRMED by two "
                         f"consecutive readings ({cand:.2f} / {raw:.2f} K) "
                         f"— accepting.")
                return True
            self._glitch_candidate = raw
            return False
        self._glitch_candidate = None
        return True

    def _retry_invalid_reading(self, temp):
        """CC34-8: re-read an invalid point instead of spending it.

        A Cryo-con status reply (dashes during a range switch, dots off
        the calibration curve) and a one-off garbage spike both usually
        clear within a second. Keep re-reading for up to
        INVALID_READ_RETRY_S; the moment a reading validates it is
        returned and no data point is lost. Re-reading also lets GLITCH-1
        confirm a REAL large step right here - two consecutive agreeing
        readings - instead of waiting a whole poll for it.

        Returns (temperature, valid). Stop stays responsive throughout:
        the command queue is polled between re-reads.

        A sustained fault degrades to one quick re-read per poll (see the
        constants) so a dead sensor cannot stretch every sweep and walk
        the scanner out of step with the PPMS. The run keeps moving and
        keeps logging evidence either way, and because every later poll
        retries as well, recovery whenever the sensor comes back is
        automatic. Comm failures are not handled here - they retry
        forever in the caller via _reconnect_with_backoff.
        """
        window = INVALID_READ_RETRY_S
        if window <= 0:
            return temp, False
        if self._invalid_streak >= INVALID_READ_STREAK_MAX:
            # Sensor looks genuinely down: stop paying the full window on
            # every point, but never stop looking.
            window = INVALID_READ_POLL_S * 2
            if not self._sensor_down_logged:
                self._sensor_down_logged = True
                self._put_gui_msg("log",
                    text=f"⚠️ Probe has not returned a valid reading for "
                         f"{self._invalid_streak} polls — treating the "
                         "sensor as down. Still re-reading every poll, "
                         "and the run continues; readings resume "
                         "automatically the moment it recovers.")
                self._put_gui_msg("beep")
        started = time.time()
        deadline = started + window
        tries = 0
        while self.is_running and time.time() < deadline:
            if self._process_cmd_queue():
                break                      # Stop requested
            time.sleep(INVALID_READ_POLL_S)
            tries += 1
            try:
                temp = self.thermo_backend.get_temperature(
                    self.params["channel"], retries=0)
            except Exception as e:
                # A comm failure mid-recovery belongs to the caller's
                # retry-forever reconnect loop, not to a second copy here.
                self._put_gui_msg("log",
                    text=f"⚠️ Probe re-read failed ({e}) — handing over "
                         "to the reconnect loop.")
                break
            if self._validate_probe_reading(temp):
                if self._sensor_down_logged:
                    self._put_gui_msg("log",
                        text="Probe sensor is reading again.")
                self._invalid_streak = 0
                self._sensor_down_logged = False
                self._invalid_recoveries += 1
                self._put_gui_msg("log",
                    text=f"Probe read recovered after {tries} re-read"
                         f"{'' if tries == 1 else 's'} "
                         f"({time.time() - started:.1f} s): {temp:.3f} K "
                         "— no point lost.")
                return temp, True
        self._invalid_streak += 1
        return temp, False

    T_TOO_OLD_S = 60.0
    _last_temp_at = None

    def _recent_temp(self):
        """The last valid temperature, NaN when it is from before an outage:
        the sample can be far from it by now."""
        at = self._last_temp_at
        if at is not None and time.monotonic() - at > self.T_TOO_OLD_S:
            return float("nan")
        return self._last_temp

    def _row_temp(self, temp, target):
        """The temperature for a data row. A refused reading falls back to the
        last valid one. If that is too old: NaN, but after a large step T is
        read once more, GLITCH-1 takes it from the second reading on. (Not for
        a dead sensor: the sweep must keep its pace.)"""
        if not math.isfinite(temp):
            temp = self._recent_temp()
            if (not math.isfinite(temp) and self.is_running
                    and self._glitch_candidate is not None):
                time.sleep(1.0)
                temp = self._log_temperature_point(target, 1)
        return temp

    def _log_temperature_point(self, target, measuring_flag):
        """Reads the probe thermometer, writes a durable CSV row, queues
        the plot message. On a comm failure the thermometer is
        reconnected with escalating backoff, forever (HARD-2); returns
        NaN only if Stop was requested during recovery. Read-only — no
        safety actions exist because this program controls no heater."""
        attempt = 0
        while True:
            try:
                temp = self.thermo_backend.get_temperature(
                    self.params["channel"])
                break
            except Exception as e:
                attempt += 1
                self._put_gui_msg("log",
                    text=f"⚠️ THERMOMETER COMM ERROR (failure #{attempt}): {e}")
                if not self._reconnect_with_backoff(
                        "thermometer", self.thermo_backend.reconnect,
                        attempt):
                    return float("nan")   # Stop requested during recovery
        # GLITCH-1: validate before ANYTHING uses the reading. Invalid
        # reads are still logged (flagged) but never become _last_temp,
        # never enter the stability window and never reach the plot.
        valid = self._validate_probe_reading(temp)
        # CC34-8: an invalid reading is RETRIED, not spent — a status
        # reply or a lone garbage spike normally clears within a
        # second, and re-reading here saves the point.
        if not valid:
            temp, valid = self._retry_invalid_reading(temp)
        if valid:
            self._invalid_streak = 0
            self._last_temp, self._last_temp_at = temp, time.monotonic()
        else:
            self._glitch_total += 1
            if self._glitch_total <= 5 or self._glitch_total % 25 == 0:
                self._put_gui_msg("log",
                    text=f"⚠️ INVALID PROBE READ #{self._glitch_total}: "
                         f"{temp:.3f} K (last valid "
                         f"{self._last_temp:.3f} K) — ignored, logged "
                         f"as GLITCH in the TempLog.")
        # SAFE-1: one-time loud overtemperature warning. This program is
        # strictly read-only — it cannot act, only alert the console.
        if valid and temp > 340.0 and not self._overtemp_warned:
            self._overtemp_warned = True
            self._put_gui_msg("log",
                text=f"⚠️⚠️ SAMPLE ABOVE 340 K ({temp:.2f} K)! This "
                     "program is read-only and cannot act — check the "
                     "PPMS sequence!")
            self._put_gui_msg("beep")
        elapsed = time.time() - self.start_time
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        phase = "PAUSED" if self._paused else (self._worker_phase or "")
        if not valid:
            phase = (phase + "|GLITCH") if phase else "GLITCH"
        self._write_or_buffer(self.tlog_path, self._csv_line(
            [now_str, f"{elapsed:.2f}", f"{target:.4f}", f"{temp:.4f}",
             measuring_flag, phase]))
        if valid:
            self._put_gui_msg("temp_point", t=elapsed, temp=temp,
                              target=target, measuring=measuring_flag)
        return temp if valid else float("nan")

    def _run_frequency_sweep(self, target_temp, done_pts, total_pts):
        """Runs the E4980A frequency sweep at one stable setpoint.
        Logs temperature (flag=1) interleaved between frequency points.
        Watches for the sample temperature leaving the stability band
        mid-sweep (flag-only: the sweep always completes). Comm errors
        reconnect forever and resume at the same point (HARD-2); every
        row is fsync'd to disk (HARD-1).
        Returns (done_pts, scan_s, drift_flag)."""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # FNAME-1: the filename carries the MEASURED temperature, both
        # in scheduled and agnostic mode ('p' decimal mark). Provisional
        # name = start-of-sweep probe reading; _finalize_scan_header
        # renames to the sweep MEDIAN when the sweep completes. The
        # commanded setpoint lives only in the header.
        name_T = self._last_temp if math.isfinite(self._last_temp) \
            else target_temp
        safe_sample = sanitize_sample_name(self.lcr_params["sample_name"])
        fname = (f"{safe_sample}_{fmt_temp_p(name_T)}K_"
                 f"{stamp}_FreqScan.txt")
        fpath = os.path.join(self.save_dir, fname)
        sweep_start = time.time()
        paused_s = 0.0
        drift_flag = False
        # Drift reference: the temperature the sweep started at (flatness
        # modes settle at an offset from the target, so the target itself
        # is the wrong reference there).
        ref_T = target_temp if self.params["mode"] == "band" \
            else (self._last_temp if math.isfinite(self._last_temp)
                  else target_temp)
        drift_halfw = 2.0 * tol_from_table(
            self.params.get("tol_table"), target_temp,
            self.params["tol"])
        n_measured = 0
        sweep_temps = []   # DATA-1: valid measured T over the sweep
        self._write_or_buffer(
            fpath,
            f"# Sample: {self.lcr_params['sample_name']} | T_set = {target_temp} K "
            f"(commanded setpoint; T_sample(K) column = measured probe) | "
            f"T_sample_start = {self._last_temp:.4f} K | "
            f"AC: {self.lcr_params['ac_bias']} V | DC: {self.lcr_params['dc_bias']} V | "
            f"APER: {self.lcr_params['aper']}\n"
            + self.lcr_backend.DATA_HEADER + "\n")
        self._worker_phase = "SCAN"
        n_freqs = len(self.sweep_frequencies)
        if self.is_running and n_freqs > 0:
            try:
                ensure_rx = getattr(
                    self.lcr_backend, "ensure_rx_mode", None)
                if callable(ensure_rx) and ensure_rx():
                    self._put_gui_msg("log",
                        text=f"Fscan @ {target_temp} K: E4980A mode was not "
                             "RX (possible power-cycle) — reconnected "
                             "E4980A.")
            except Exception as e:
                self._put_gui_msg("log",
                    text=f"⚠️ Fscan @ {target_temp} K: E4980A RX-mode check/"
                         f"reconnect failed ({e}) — continuing to retry "
                         "loop.")
        for i, freq in enumerate(self.sweep_frequencies):
            if not self.is_running:
                break
            if self._process_cmd_queue():
                break
            if not self.is_running:
                break
            if self._skip_requested:
                self._skip_requested = False
                self._put_gui_msg("log",
                    text="⏭ Remaining sweep skipped by user.")
                break
            while self._paused and self.is_running:
                pause_tick = time.time()
                self._put_gui_msg("status",
                    text=f"PAUSED (sweep at {target_temp} K)",
                    color=self.CLR_ACCENT_GOLD)
                if self._process_cmd_queue():
                    break
                if self._skip_requested:
                    break   # Skip must be able to break out of a pause too
                time.sleep(1.0)
                paused_s += time.time() - pause_tick
            if not self.is_running:
                break
            if self._skip_requested:
                self._skip_requested = False
                self._put_gui_msg("log",
                    text="⏭ Remaining sweep skipped by user.")
                break
            # HARD-2: a comm failure never aborts the sweep — reconnect
            # with backoff (re-init restores the full LCR config) and
            # retry the SAME frequency point until it measures or Stop.
            comm_attempt = 0
            while True:
                try:
                    R, X, status = self.lcr_backend.perform_measurement(
                        freq, self.lcr_params["delay"]
                    )
                    break
                except Exception as e:
                    comm_attempt += 1
                    self._put_gui_msg("log",
                        text=f"⚠️ LCR COMM ERROR @ {freq} Hz "
                             f"(failure #{comm_attempt}): {e}")
                    if not self._reconnect_with_backoff(
                            "E4980A", self.lcr_backend.reconnect,
                            comm_attempt):
                        break   # Stop requested during recovery
            if not self.is_running:
                break
            if status != 0:
                self._put_gui_msg("log",
                    text=f"⚠️ E4980A status {status} @ {freq:.1f} Hz — "
                         f"{e4980a_status_note(status)} (row kept)")
            vals = self.calculate_impedance_parameters(freq, R, X, status)
            # DATA-1: read the probe BEFORE writing the row so each row
            # carries the temperature at which that point was measured;
            # a glitched read (NaN) falls back to the last valid value.
            measured_at = time.monotonic()
            temp = self._log_temperature_point(target_temp,
                                               measuring_flag=1)
            valid_at = self._last_temp_at
            row_T = self._row_temp(temp, target_temp)
            if self._last_temp_at != valid_at:
                temp = row_T             # read again: also for median and drift
            if time.monotonic() - measured_at > self.T_TOO_OLD_S:
                row_T = float("nan")     # silent thermometer: not of this point
            # Only a reading taken DURING this sweep counts towards the
            # median that names the file. The fallback used to be appended
            # too, so a sensor down for the whole sweep produced a file
            # named after an old reading, headed 'median over N readings'
            # when there had been none.
            if math.isfinite(temp):
                sweep_temps.append(temp)
            row = [freq] + vals + [row_T]
            self._write_or_buffer(
                fpath, "\t".join(f"{v:.6E}" for v in row) + "\n")
            n_measured += 1
            if not self.is_running:
                break
            if math.isfinite(temp) and not drift_flag \
                    and abs(temp - ref_T) > drift_halfw:
                drift_flag = True
                self._put_gui_msg("log",
                    text=f"⚠️⚠️ TEMPERATURE DRIFT DURING SCAN at "
                         f"{target_temp} K: sample moved to "
                         f"{temp:.3f} K (> ±{drift_halfw:g} K from "
                         f"{ref_T:.3f} K). PPMS probably moved on — "
                         f"increase its wait time. Sweep continues; "
                         f"step is flagged in the timing log.")
            done_pts += 1
            self._put_gui_msg("scan_point", freq=freq, cp=vals[4], g=vals[2],
                              progress=done_pts)
            # Throttled ETA in the banner (every 10 points)
            if i % 10 == 0 and i > 0:
                per_pt = (time.time() - sweep_start - paused_s) / max(n_measured, 1)
                eta = per_pt * (n_freqs - i - 1)
                self._put_gui_msg("status",
                    text=(f"SCANNING AT {target_temp} K | "
                          f"pt {i+1}/{n_freqs} | ETA {fmt_hms(eta)}"),
                    color=self.CLR_ACCENT_GREEN)
        self._worker_phase = None
        scan_s = time.time() - sweep_start - paused_s
        # DATA-1/FNAME-1: median into the TOP comments (no footers) and
        # the file renamed to the median measured temperature.
        fname = self._finalize_scan_header(
            fpath, target_temp, sweep_temps, stamp) or fname
        if n_measured >= 20:
            # Refine the live scan estimate with real per-point timing
            self._put_gui_msg("point_time", avg=scan_s / n_measured)
        self._put_gui_msg("log", text=f"Sweep saved: {fname} "
                                      f"({n_measured} pts, {fmt_hms(scan_s)}).")
        return done_pts, scan_s, drift_flag

    def _finalize_scan_header(self, fpath, target_temp, sweep_temps,
                              stamp):
        """DATA-1/FNAME-1: after the sweep, (a) insert the measured
        MEDIAN sample temperature as a second '#' comment at the TOP of
        the scan file (no footers — user decision 2026-07-23) and
        (b) rename the file so its name carries that median
        ('p' decimal mark, e.g. Sample_80p05K_<stamp>_FreqScan.txt).
        One atomic step: the updated content is written to a temp file
        and os.replace'd onto the FINAL name, then the provisional file
        is removed — a crash at any point leaves a complete file under
        one of the two names, never a corrupt one.
        Returns the final filename, or None if nothing was finalized."""
        if not sweep_temps:
            return None
        med_T = float(np.median(sweep_temps))
        self._flush_pending_rows()
        if fpath in self._pending_rows:
            # Renaming now would split the scan into two files.
            self._put_gui_msg("log",
                text=f"⚠️ {os.path.basename(fpath)} is locked (open in "
                     "Excel?) — it keeps its provisional name and gets its "
                     "remaining rows when it is closed; median for this "
                     f"sweep: {med_T:.4f} K.")
            return None
        line = (f"# T_sample_median = {med_T:.4f} K over "
                f"{len(sweep_temps)} readings | T_set = {target_temp} K "
                f"| deviation = {med_T - target_temp:+.4f} K\n")
        safe_sample = sanitize_sample_name(self.lcr_params["sample_name"])
        new_fname = (f"{safe_sample}_"
                     f"{fmt_temp_p(med_T)}K_{stamp}_FreqScan.txt")
        new_path = os.path.join(self.save_dir, new_fname)
        tmp = fpath + ".tmp"
        try:
            with open(fpath, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
            lines.insert(1, line)
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.writelines(lines)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, new_path)
            if os.path.abspath(new_path) != os.path.abspath(fpath):
                try:
                    os.remove(fpath)
                except OSError:
                    pass   # provisional copy left behind is harmless
            self._put_gui_msg("log",
                text=f"Scan finalized as {new_fname}: T_sample_median "
                     f"{med_T:.3f} K (T_set {target_temp} K, deviation "
                     f"{med_T - target_temp:+.3f} K).")
            return new_fname
        except OSError as e:
            try:
                os.remove(tmp)           # no half-made copy left behind
            except OSError:
                pass
            self._put_gui_msg("log",
                text=f"⚠️ Could not finalize the scan file ({e}) — data "
                     f"is intact under its provisional name; median for "
                     f"this sweep: {med_T:.4f} K.")
            return None

    def _write_timing_row(self, index, target, step_start_dt, sleep_s,
                          settle_s, stab_outcome, scan_s, drift_flag):
        """One row per completed step: measured timings + the PPMS wait
        suggestion (settle + scan + Margin; the initial sleep counts into
        the first step's settle). Written to the TimingLog CSV and
        mirrored into the Timing / PPMS Suggestions tab."""
        p = self.params
        margin_s = p["margin_min"] * 60.0
        suggest_s = sleep_s + settle_s + scan_s + margin_s
        status = {"stable": "stable", "timeout": "TIMEOUT — check data",
                  "forced": "forced by user"}.get(stab_outcome, stab_outcome)
        if drift_flag:
            status += " | DRIFT DURING SCAN"
        self._write_or_buffer(self.timing_path, self._csv_line(
            [index + 1, f"{target:.4f}",
             step_start_dt.strftime("%Y-%m-%d %H:%M:%S"),
             f"{sleep_s:.1f}", f"{settle_s:.1f}", stab_outcome,
             f"{scan_s:.1f}", int(drift_flag),
             f"{suggest_s:.1f}", fmt_hms(suggest_s)]))
        self._put_gui_msg("timing_row", index=index, target=target,
                          sleep_s=sleep_s, settle_s=settle_s, scan_s=scan_s,
                          suggest_s=suggest_s, status=status)
        self._put_gui_msg("log",
            text=f"→ Suggested PPMS wait at {target} K: {fmt_hms(suggest_s)} "
                 f"(settle {fmt_hms(sleep_s + settle_s)} + scan "
                 f"{fmt_hms(scan_s)} + margin {p['margin_min']:g} min).")

    def _close_data_file(self):
        """HARD-1: files are opened per append, so there is nothing to
        close — just retry any rows a failing disk left buffered."""
        try:
            self._flush_pending_rows()
        except Exception:
            pass
        if self._pending_rows:
            self._rescue_pending_rows()
        else:
            self._put_gui_msg("log", text="All data rows are on disk.")

    # ------------------------------------------------------------
    # Shutdown / close
    # ------------------------------------------------------------
    def _atexit_shutdown(self):
        try:
            self.lcr_backend.close_instrument()
        except Exception:
            pass
        try:
            self.thermo_backend.shutdown()
        except Exception:
            pass

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno("Exit", "Sequence is running. Stop and exit?"):
                self.stop_sequence("User closed application.")
                self._close_deadline = time.time() + 15.0
                self._poll_worker_exit_then_destroy()
        else:
            self.root.destroy()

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
        self.root.destroy()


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
    PPMSSyncGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
