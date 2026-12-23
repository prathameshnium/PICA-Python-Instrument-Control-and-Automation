"""
Module: T_Control_L340_Step_GUI_advanced.py
Purpose: ADVANCED Lakeshore 340 temperature step-sequence controller.
         Port of T_Control_L350_Step_GUI_advanced.py to the Model 340
         command set.  Fully self-contained (no imports from other PICA
         programs).

What is different from the Model 350 version, and why
-----------------------------------------------------
  * RANGE takes no loop number on a 340: "RANGE <0-5>" sets the Loop 1
    heater range, "RANGE?" reads it back.  The 350 form "RANGE 1,<n>" is a
    syntax error on a 340.  Every RANGE write is verified with RANGE?.
                                                 (340 manual, printed 9-40/9-41)
  * HTR? takes no argument and always reports Loop 1 in percent.  (9-33)
  * Loop 1 is DISABLED from the factory on a 340: the heater stays off
    until "CSET 1,<input>,1,1" is sent.  The worker sends it at the start
    of the sequence and verifies with CSET? 1.                     (9-31)
  * "CMODE 1,1" (Manual PID) is sent and verified so nothing inside the
    instrument (zone table, AutoTune) overrides the PID this GUI sends.
                                                                   (9-29)
  * There is no TLIMIT on a 340.  "CLIMIT? 1" is read at start and its
    setpoint limit, max current code and max range are logged; a step (or
    a 'from above' pre-target) above the setpoint limit, or a heater range
    above the max range, is refused before the first ramp.         (9-28)
  * A 340 ramps from the CURRENT SETPOINT, not from the temperature.  Each
    ramp stage therefore pins the setpoint to the present reading with the
    ramp off (RAMP 1,0,0; SETP 1,<T now>) before enabling the ramp and
    sending the (pre-)target, exactly as T_Control_L340_RangeControl_GUI.py
    does.  The stage-2 handover (setpoint already at the pre-target, i.e.
    within tolerance of the reading) only changes the rate and target.
  * PID limits are 0-1000 for P, I and D (350: P<=9999, D<=200); the ramp
    rate is 0.1-100 K/min (350: 0.001-100).  Any computed rate below 0.1
    K/min is raised to 0.1 with a log line rather than aborting a run.
                                                                   (9-40)
  * HTRST? is read on every poll; a change is logged once, a non-zero code
    (05 open heater load, 06 load < 10 ohm) beeps and shows in the banner.
    RDGST? is read with every sample; a non-zero status is logged and that
    sample is not used for the stability window or pre-target test.
                                                                   (9-41)
  * The control/sensor input is selectable (A or B on a base 340; C and D
    only with the 3462 option card).  Default A, as the 350 file fixed it.
  * No *RST anywhere: on a 340 "*RST sets controller parameters to
    power-up settings" (9-24), which would wipe loop, setpoint and ramp.
    Only *CLS is sent.
  * The connection is accepted only if *IDN? contains MODEL340 (the 350
    file merely printed a warning).  Scan pre-selects the lab address
    (::19::) and never auto-picks 12 or 15; Identify confirms by *IDN?.
  * MODE is not sent (the 350 file did not send it either).       (9-38)
  * The hardcoded 340 K kill switch is a temperature, unrelated to the
    model number; it is unchanged.

This program supersedes T_Control_L340_Step_GUI.py for demanding runs
(the classic script is kept unchanged for existing workflows). It embeds
the newer, field-tested stabilization logic from the v1.2 overhaul of
Step_Frequency_Scan_E4980A_GUI.py (STB-1/2/3, REL-1, FRZ-1..5) and adds
adaptive ramping and safety features for the LN2-dewar probe setup.

============================================================
FEATURES
============================================================
STABILIZATION (embedded from the proven v1.2 logic):
  * TWO-STAGE APPROACH (STB-1): if the target is farther than
    `Approach Band` (K) away, ramp at the computed step rate to a
    PRE-TARGET that stops `Approach Band` short of the target, then
    switch to the slow `Approach Rate` (K/min) for the final approach.
    The setpoint never slews into the target at full speed -> greatly
    reduced overshoot (worst below 100 K).
  * ROLLING-WINDOW STABILITY (STB-2): stable = over the last
    `Window` (s): max |T - target| <= Tolerance AND |linear drift| <=
    Drift Limit (K/min). Noise spikes slide out of the window instead
    of resetting the soak.
  * STABILIZATION TIMEOUT (STB-3): `Timeout` (min, 0 = off). On
    timeout a loud warning is logged and the program still beeps and
    waits for Proceed so the user decides.

ADAPTIVE RAMP RATE (new):
    proposed = |target - current| * Step Factor        (bigger step -> faster)
    cap      = low-T cap table looked up at min(current, target)
               (the coldest temperature the ramp traverses governs)
    rate     = min(max(proposed, Min Rate), cap, Max Rate)
    first setpoint of a run: rate *= First-Step Factor (overshoot is
    worst on the first point, so it is approached extra slowly)

    Cap table syntax (editable in the GUI):  "77:0.3, 100:0.5, else:5"
      -> below 77 K max 0.3 K/min; below 100 K max 0.5 K/min;
         otherwise max 5 K/min.
    THE CAP TABLE IS A GLOBAL SAFETY ENVELOPE: it clamps EVERY rate the
    program sends to the Lakeshore — the adaptive rate, the fixed rate,
    the slow approach rate, and live mid-run rate updates (`capped_rate`
    helper; a log line reports every clamp). Min Rate cannot override a
    cap either (it floors the proposed rate BEFORE the cap is applied).
    Rationale: on the LN2-dewar probe even a small heater input raises
    the temperature a lot below 100 K; medium/low PID still overshoots
    unless the setpoint ramp itself is very slow.

    Worked examples (defaults: factor 0.2, caps 77:0.3/100:0.5/else:5):
      10 K step at  80 K -> min(10*0.2, 0.5) = 0.5 K/min
      10 K step at 150 K -> min(10*0.2, 5.0) = 2.0 K/min
      50 K step at 250 K -> min(50*0.2, 5.0) = 5.0 K/min (ceiling)
    The "Temperature Ramp" panel selects the rate source with radio
    buttons (Adaptive / Fixed); the inactive group is greyed out so it
    is always obvious which rate is in effect.

APPROACH FROM ONE SIDE (new, for hysteresis-sensitive measurements):
    "Always from below"/"Always from above" forces the pre-target onto
    the chosen side of the target, so the slow final ramp always comes
    from that side (e.g. from below: when cooling, first go to
    target - band, then ramp slowly UP into the target).
    "From above" setpoints whose pre-target (T + band) would exceed the
    soft Max Temp limit are rejected at Start (fail early instead of a
    SoftLimitAbort in the middle of an overnight run).

SAFETY:
  * Hardcoded 340 K kill switch (heater off + abort) — not in the GUI.
  * User-configurable soft Max Temp limit (<= 340 K): graceful abort
    (stop ramp, heater off) if exceeded; setpoints above it are
    rejected at Start. Heater range 0 (off) is rejected at Start.
  * Crash-safe: worker `finally` + atexit always stop the ramp and
    turn the heater off; window close is non-blocking (polls worker).

CONTROL / GUI:
  * Non-blocking worker thread; two queues (cmd_queue GUI->worker,
    gui_queue worker->GUI); the worker is the only writer of
    is_running. Pause/Resume (holds the current setpoint, suspends the
    stability window + timeout clock) and Skip Step (abandons the
    current setpoint) are available mid-run.
  * After each stabilization the program ALWAYS beeps and waits for
    the Proceed button (external measurement handshake).
  * Live plot: temperature + heater vs time, target line, +/-Tolerance
    band for the current setpoint, Matplotlib toolbar, X-min window
    control. Throttled redraw + display decimation (FRZ-1/2) so
    overnight runs cannot freeze the GUI.
  * Dynamic PID per setpoint (optional): Ultra-slow PID (P=0.2, I=1)
    below 100 K, Medium above; live PID panel still available.
    Ultra-slow replaces the old Slow tier (P=0.5, I=4) below 100 K:
    lab runs (2026-07-10) showed Slow still overshoots at 80-90 K and
    the wound-up integral then holds the heater on, so the overshoot
    never decays (the probe can only cool passively). Slow remains a
    manual preset in the live PID panel.
  * Sequence editable while running (append/remove upcoming steps).
  * Logging: main CSV (per poll) with ramp rate + phase columns, and a
    per-setpoint summary CSV (rate used, stabilization time, outcome).
"""

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog, Canvas
import os
import time
import math
import csv
import queue
import threading
import atexit
import traceback
import platform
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


# --- Optional Packages ---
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


def _is_gpib_address(resource, hint):
    """True if resource is on the GPIB primary address named in hint, such
    as "::19::" or "::23::INSTR", on any board. Secondary-address copies
    (board::primary::secondary::INSTR), which a Lakeshore answers on, are
    not a match."""
    want = [part for part in hint.split("::") if part.isdigit()][:1]
    parts = resource.split("::")
    return (len(parts) == 3 and parts[0].upper().startswith("GPIB")
            and parts[1:2] == want)


def _is_secondary_gpib(addr):
    """True for GPIB secondary-address resources (e.g. GPIB1::12::0::INSTR or GPIB1::12::5)."""
    parts = [p.strip() for p in str(addr or "").strip().split("::")]
    if len(parts) < 3 or not parts[0].upper().startswith("GPIB"):
        return False
    return parts[1].isdigit() and parts[2].isdigit()


def run_script_process(script_path, argv=None):
    """Wrapper function to execute a script using runpy in its own directory."""
    try:
        os.chdir(os.path.dirname(script_path))
        import sys
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)


def launch_plotter_utility():
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        plotter_path = os.path.join(script_dir, "..", "utils", "PlotterUtil_GUI.py")
        if not os.path.exists(plotter_path):
            messagebox.showerror("File Not Found", plotter_path)
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(
            script_dir, "..", "utils", "GPIB_Instrument_Scanner_GUI.py"
        )
        if not os.path.exists(scanner_path):
            messagebox.showerror("File Not Found", scanner_path)
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch GPIB Scanner: {e}")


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


# ===============================================================================
# --- STABILIZATION / ADAPTIVE-RAMP HELPERS (pure functions, unit-testable) ---
# (embedded copy of the v1.2 logic from Step_Frequency_Scan_E4980A_GUI.py)
# ===============================================================================

def window_check(window, target, tol, window_s, drift_limit):
    """Rolling-window stability test (STB-2).

    `window` = iterable of (time_s, temp_K), already trimmed to window_s.
    Returns (ok, max_dev, drift_K_per_min).
    ok requires: span >= 95% of window_s, max |T - target| <= tol,
    AND |linear drift| <= drift_limit (K/min).
    """
    window = list(window)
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
    ok = (span >= 0.95 * window_s
          and max_dev <= tol
          and abs(drift) <= drift_limit)
    return ok, max_dev, drift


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
        if not (math.isfinite(rate) and rate > 0):
            raise ValueError(f"Ramp table rate must be finite and positive: '{chunk}'.")
        if key.lower() in ("else", "default", "*"):
            default_cap = rate
        else:
            t_bound = float(key)
            if not math.isfinite(t_bound):
                raise ValueError(f"Ramp table temperature bound must be finite: '{chunk}'.")
            caps.append((t_bound, rate))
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
    """Adaptive ramp rate for one step (formula in the module docstring).

    `p` is the validated params dict (keys: step_factor, ramp_caps,
    ramp_default_cap, min_rate, max_rate, first_factor).
    Returns (rate_K_per_min, reason_str) — reason_str goes to the log so
    the user sees why the rate was chosen.

    Clamp order: Min Rate floors the PROPOSED rate before the low-T cap
    and Max Rate are applied, so the caps are hard ceilings that neither
    Min Rate nor the first-step factor can override.
    """
    if not (math.isfinite(current_T) and math.isfinite(target_T)):
        raise ValueError(f"Non-finite temperature in compute_ramp_rate: {current_T}, {target_T}")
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
    (manual) rate and the slow approach rate, not just the adaptive
    rate. The cap is looked up at min(current_T, target_T) — the
    coldest temperature the ramp traverses.
    Returns (rate_K_per_min, clamp_message_or_None).
    """
    if not all(math.isfinite(v) for v in (requested, current_T, target_T)) or requested <= 0:
        raise ValueError(f"Non-finite or non-positive rate/temperature in capped_rate: {requested}, {current_T}, {target_T}")
    coldest = min(current_T, target_T)
    cap = ramp_cap_for(coldest, p["ramp_caps"], p["ramp_default_cap"])
    if requested > cap:
        return cap, (f"{label} rate {requested:g} K/min capped to "
                     f"{cap:g} K/min by low-T table @ {coldest:.1f} K")
    return requested, None


class SoftLimitAbort(RuntimeError):
    """Raised when the user-configured soft Max Temp limit is exceeded."""


# -------------------------------------------------------------------------------
# --- BACKEND INSTRUMENT CONTROL (v1.2 backend: retries + kill switch) ---
# -------------------------------------------------------------------------------

# The lab's Model 340 was moved to IEEE address 19 on 3 Sep 2026 so that it
# no longer collides with the 350, the Cryocon 34 and the Keithley 6221, which
# all default to 12. A hint only: the IDN check decides.
LAKESHORE340_ADDRESS_HINT = "::19::"


def explain_visa_error(exc):
    """Plain-language hint for the VISA errors seen on the lab PCs."""
    text = str(exc)
    if 'VI_ERROR_ALLOC' in text:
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
                "PICA. Then use 'Identify' to see which address answers as "
                "MODEL340.")
    if 'VI_ERROR_TMO' in text:
        return ("Timeout: the address exists but nothing answered *IDN?. "
                "Check the 340 is powered, its IEEE address matches, and no "
                "other programme holds the session.")
    return ""


# === LINK RETRY BLOCK (LINK-RETRY-1, 23 Dec 2026) ============================
# Same text in every program that has it (tests/test_link_retry.py compares the
# copies): edit all of them together.
# A lost link never ends a run. A temperature controller goes on by itself and
# no command reaches it, so giving up would leave a heater on with nobody
# watching. Seconds between tries; the last one repeats until Stop.
LINK_RETRY_S = (1, 2, 5, 10, 30, 60)
LINK_PROBE_TIMEOUT_MS = 2000      # keeps Stop quick while the link is down
_LINK_ERRORS = ("VisaIOError", "InvalidSession", "LinkDown", "K2182ReadError",
                "NoResponseError")
_NUMBER_QUERIES = ("KRDG?", "SRDG?", "RDGST?", "HTR?", "HTRST?", "RANGE?", "SETP?")


class LinkDown(Exception):
    """An instrument did not answer, or not with what was asked for."""


class LinkGap(Exception):
    """The link was lost inside a command sequence that must stay whole."""


def is_link_error(exc):
    """True for a lost or garbled reply. Anything else is a real fault."""
    return exc is not None and (
        isinstance(exc, (OSError, UnicodeError))
        or type(exc).__name__ in _LINK_ERRORS
        or is_link_error(exc.__cause__))


class RetryLink:
    """The controller's VISA session, for the length of a run.

    query() and write() pass straight through. After start(), one that fails
    waits until *IDN? is answered again and is then sent once more (wait=True,
    worker threads), or raises LinkDown so that the caller can come back with
    try_later() (wait=False, the window's own thread). stopped() ends any
    wait. finish() goes back to one plain try: a heater-off at the end of a
    run must fail at once and be reported, not wait.

    gaps counts the outages: a point that spans one is not a point.
    """

    def __init__(self, session, model, log=print):
        self.session, self.model, self.log = session, model, log
        self.address = str(getattr(session, "_resource_name", "") or "")
        self.wait, self.stopped, self.on_back = False, None, None
        self.gaps = self.tries = 0
        self.strict = False           # inside whole(): do not send it again
        self.normal_timeout = getattr(session, "timeout", None)

    def __getattr__(self, name):      # clear(), timeout, read(), ...
        if name in ("session", "stopped"):
            raise AttributeError(name)
        return getattr(self.session, name)

    @property
    def timeout(self):
        return self.session.timeout

    @timeout.setter
    def timeout(self, value):
        self.session.timeout = value

    def start(self, stopped, wait, log=None, on_back=None, address=""):
        self.address = str(address or self.address)
        self.normal_timeout = getattr(self.session, "timeout", None)
        self.wait, self.on_back, self.tries = wait, on_back, 0
        self.log = log or self.log
        self.stopped = stopped

    def finish(self):
        self.stopped = None

    def write(self, command):
        return self._do(self.session_write, command)

    def query(self, command):
        return self._do(self.session_query, command)

    def session_write(self, command):
        return self.session.write(command)

    def session_query(self, command):
        reply = self.session.query(command)
        if self.stopped is not None and command.split(" ")[0] in _NUMBER_QUERIES:
            try:
                float(reply)
            except (TypeError, ValueError):
                raise LinkDown(f"{command} was answered with {reply!r}") from None
        return reply

    def _do(self, send, command):
        while True:
            try:
                return send(command)
            except Exception as exc:
                if self.stopped is None or not is_link_error(exc):
                    raise
                if not self.wait:
                    raise LinkDown(f"{self.model} did not answer {command}: {exc}") from exc
                error = exc
            if not self.wait_back(error):
                raise LinkDown(f"stopped while the {self.model} did not answer") from error
            if self.strict:
                raise LinkGap(command)

    def _pause(self, error):
        """Seconds until the next try; logs the first tries, then every 10th."""
        if self.tries == 0:
            self.gaps += 1
            self.log(f"WARNING: {self.model} not answering ({error}). No data until it is back. "
                     "If its heater is on, it stays on. Trying again until Stop.")
        elif self.tries <= 6 or self.tries % 10 == 0:
            self.log(f"{self.model}: try {self.tries} failed ({error}).")
        pause = LINK_RETRY_S[min(self.tries, len(LINK_RETRY_S) - 1)]
        self.tries += 1
        return pause

    def _answers(self):
        """'' when the right instrument answers *IDN?, else what went wrong."""
        try:
            try:
                idn = self._identify(self.session)
            except Exception:
                if not self.address:
                    raise
                new = pyvisa.ResourceManager().open_resource(self.address)
                for name in ("read_termination", "write_termination"):
                    try:
                        setattr(new, name, getattr(self.session, name))
                    except Exception:
                        pass
                try:
                    idn = self._identify(new)
                except Exception:
                    new.close()
                    raise
                old, self.session = self.session, new
                try:
                    old.close()
                except Exception:
                    pass
        except Exception as exc:
            return str(exc) or type(exc).__name__
        if self.normal_timeout is not None:
            self.session.timeout = self.normal_timeout
        self.log(f"{self.model} answers again after {self.tries} tries ({idn}). The run goes on; "
                 "nothing was switched on again.")
        self.tries = 0
        if self.on_back is not None:
            self.on_back()
        return ""

    def _identify(self, session):
        session.timeout = LINK_PROBE_TIMEOUT_MS
        idn = str(session.query("*IDN?")).strip()
        if self.model.split()[-1] not in idn:
            raise LinkDown(f"*IDN? was answered with {idn!r}")
        return idn

    def wait_back(self, error):
        while True:
            end = time.monotonic() + self._pause(error)
            while time.monotonic() < end:
                if self.stopped is None or self.stopped():
                    return False
                time.sleep(0.1)
            error = self._answers()
            if not error:
                return True

    def try_later(self, error, after, resume, keep_id=None):
        """Window thread: call resume() once the link is back. Nothing blocks
        in between, and nothing is called after Stop."""
        def tick():
            if self.stopped is None or self.stopped():
                return
            problem = self._answers()
            if problem:
                self.try_later(problem, after, resume, keep_id)
            else:
                resume()
        after_id = after(int(self._pause(error) * 1000), tick)
        if keep_id is not None:
            keep_id(after_id)


class MeterRetry:
    """A silent meter gives NaN and is asked less and less often, so that the
    temperature is still logged and the cutoffs still act.

    check() is run once after a gap (of the meter or of the controller) and
    raises if the source is off: a power cut leaves it off, and a reading of
    it would look like a real one. Nothing is switched on again.
    """

    def __init__(self, name, log=print, check=None, idle_s=0.0,
                 after_power_cut="stop and start the run: it is not set up again by itself"):
        self.name, self.log, self.check = name, log, check
        self.idle_s, self.after_power_cut = idle_s, after_power_cut
        self.misses, self.next_try, self.suspect = 0, 0.0, False

    def recheck(self):
        self.suspect = True

    def read(self, ask, lost=float("nan")):
        if time.monotonic() < self.next_try:
            time.sleep(self.idle_s)       # worker threads: no flood of NaN rows
            return lost
        try:
            if (self.misses or self.suspect) and self.check is not None:
                self.check()
            value = ask()
        except Exception as exc:
            if not (is_link_error(exc) or isinstance(exc, ValueError)):
                raise
            self.misses += 1
            if self.misses <= 3 or self.misses % 10 == 0:
                self.log(f"WARNING: {self.name} read miss {self.misses}: {exc}")
            if self.misses == 3:
                self.log(f"{self.name} not answering: temperature is still logged, the measured "
                         f"value as NaN, until it is back or Stop. If it lost its power: {self.after_power_cut}.")
            if self.misses >= 3:
                self.next_try = time.monotonic() + LINK_RETRY_S[
                    min(self.misses - 3, len(LINK_RETRY_S) - 1)]
            return lost
        if self.misses:
            self.log(f"{self.name} answers again after {self.misses} missed reading(s).")
        self.misses, self.next_try, self.suspect = 0, 0.0, False
        return value


def arm_link(session, model, stopped, wait, log, on_back=None, address=""):
    """The session as a RetryLink that waits from now on (None stays None)."""
    if session is None:
        return None
    link = session if isinstance(session, RetryLink) else RetryLink(session, model, log)
    link.start(stopped, wait, log, on_back, address)
    return link


def gaps_of(link):
    return link.gaps if isinstance(link, RetryLink) else 0


def whole(link, send, t_now, read_t):
    """Send a ramp start, send(t_now), as one piece. If the link is lost inside
    it, read T again and start from the beginning: with an old T, or with a
    setpoint that ramped on without a heater, the sample would be heated at
    full power instead of at the ramp rate. Returns the T it started from."""
    if not isinstance(link, RetryLink):
        send(t_now)
        return t_now
    while True:
        gaps, link.strict = link.gaps, True
        try:
            send(t_now)
        except LinkGap:
            pass
        finally:
            link.strict = False
        if link.gaps == gaps:
            return t_now
        t_now = read_t()
        while not (math.isfinite(t_now) and t_now > 0):
            if link.stopped is None or link.stopped():
                raise LinkDown("stopped before the ramp was started")
            time.sleep(2)
            t_now = read_t()


def end_link(link):
    """First step of every shutdown: back to one plain try per command."""
    if isinstance(link, RetryLink):
        link.finish()


def source_is_on(ask, name, command="OUTP?"):
    """Raise LinkDown when the source reports that it is off (reply 0)."""
    if float(ask(command)) == 0:
        raise LinkDown(f"the {name} output is OFF (power cut?); stop and start the run")
# === end of LINK RETRY BLOCK =================================================


class Lakeshore_Backend:
    """Model 340 control backend (Loop 1 only).  No *RST is ever sent."""

    HARD_TEMP_LIMIT_K = 340.0  # hardcoded kill switch (kelvin) — not in the GUI
    RAMP_MIN = 0.1             # RAMP rate limits on a Model 340, K/min (9-40)
    RAMP_MAX = 100.0

    MODEL_TOKENS = ("MODEL340", "MODEL 340")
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
    RDGST_BITS = (
        (1, "invalid reading"), (2, "old reading"), (16, "temp underrange"),
        (32, "temp overrange"), (64, "units zero"), (128, "units overrange"),
    )

    def __init__(self):
        self.lakeshore = None
        self.rm = None
        self.idn = ""
        self.heater_off_confirmed = True
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"Could not initialize VISA: {e}")

    # -- session --

    def connect(self, visa_address):
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        inst = self.rm.open_resource(visa_address)
        try:
            inst.timeout = 10000
            inst.read_termination = '\n'
            inst.write_termination = '\n'
            self.idn = inst.query("*IDN?").strip()
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            raise
        self.lakeshore = inst
        return self.idn

    def is_model_340(self):
        idn = self.idn.upper().replace(' ', '')
        return any(tok.replace(' ', '') in idn for tok in self.MODEL_TOKENS)

    def _write(self, cmd):
        if not self.lakeshore:
            raise ConnectionError("Not connected to instrument.")
        self.lakeshore.write(cmd)

    def _query(self, cmd):
        if not self.lakeshore:
            raise ConnectionError("Not connected to instrument.")
        return self.lakeshore.query(cmd).strip()

    def identify_resources(self, addresses, timeout_ms=900):
        """Send *IDN? to each address (user-triggered). {addr: reply|'[no reply]'}.

        Skips secondary GPIB addresses (e.g. GPIB0::12::1::INSTR).
        """
        out = {}
        if not self.rm:
            return out
        for addr in addresses:
            if _is_secondary_gpib(addr):
                continue
            inst = None
            try:
                inst = self.rm.open_resource(addr)
                inst.timeout = timeout_ms
                inst.read_termination = '\n'
                inst.write_termination = '\n'
                reply = inst.query('*IDN?').strip()
                out[addr] = reply if reply else "[no reply]"
            except Exception:
                out[addr] = "[no reply]"
            finally:
                if inst is not None:
                    try:
                        inst.close()
                    except Exception:
                        pass
        return out

    # -- loop setup --

    def prepare_loop(self, control_input):
        """*CLS; enable Loop 1 on <input> in kelvin; Manual PID mode.

        Returns (CSET? dict, CMODE? code, CLIMIT? dict) for logging.
        """
        self._write('*CLS')
        time.sleep(0.2)
        self._write(f'CSET 1,{control_input},1,1')
        self._write('CMODE 1,1')
        time.sleep(0.2)
        cset = self.get_control_loop(1)
        if cset['input'].upper() != str(control_input).upper() or not cset['enabled']:
            raise RuntimeError(
                f"CSET 1,{control_input},1,1 did not stick: CSET? 1 reads "
                f"{cset}. Check the front panel (Remote/Local) and retry.")
        cmode = int(float(self._query('CMODE? 1')))
        if cmode != 1:
            raise RuntimeError(f"CMODE 1,1 did not stick: CMODE? 1 = {cmode}.")
        return cset, cmode, self.get_control_limits(1)

    def get_control_loop(self, loop=1):
        parts = [p.strip() for p in self._query(f'CSET? {loop}').split(',')]
        if len(parts) < 4:
            raise ValueError(f"unexpected CSET? reply '{','.join(parts)}'")
        return {'input': parts[0], 'units': int(float(parts[1])),
                'enabled': int(float(parts[2])), 'powerup': int(float(parts[3]))}

    def get_control_limits(self, loop=1):
        parts = [p.strip() for p in self._query(f'CLIMIT? {loop}').split(',')]
        if len(parts) < 5:
            raise ValueError(f"unexpected CLIMIT? reply '{','.join(parts)}'")
        return {'sp_limit': float(parts[0]), 'pos_slope': float(parts[1]),
                'neg_slope': float(parts[2]), 'max_current': int(float(parts[3])),
                'max_range': int(float(parts[4]))}

    # -- heater range --

    @staticmethod
    def range_code(heater_range):
        """Heater range code from a string ('High', '5 (Max)') or number (5)."""
        if isinstance(heater_range, bool):
            raise ValueError(f"Heater range must be 0-5. Got: {heater_range}")
        try:
            code = int(str(heater_range).split()[0])
            if 0 <= code <= 5:
                return code
        except (ValueError, TypeError, IndexError):
            pass
        range_map = {"off": 0, "low": 2, "medium": 4, "high": 5}
        key = str(heater_range).strip().lower()
        if key in range_map:
            return range_map[key]
        raise ValueError(f"Heater range must be 0-5. Got: {heater_range}")

    def set_heater_range(self, heater_range):
        """RANGE <0-5>: Loop 1 only, no loop number on a 340.  Verified."""
        range_code = self.range_code(heater_range)
        if not (0 <= range_code <= 5):
            raise ValueError(f"Heater range must be 0-5. Got: {heater_range}")
        self._write(f"RANGE {range_code}")
        time.sleep(0.1)
        back = self.get_heater_range()
        if back != range_code:
            raise RuntimeError(
                f"RANGE {range_code} did not stick: RANGE? = {back}. The CLIMIT "
                "max range may be lower, or the loop is disabled.")

    def get_heater_range(self):
        return int(float(self._query("RANGE?")))

    # -- ramp --

    @classmethod
    def clamp_rate(cls, rate):
        """Clamp a rate to the 340's RAMP range.  Returns (rate, msg|None).
        Rejects non-finite or non-positive rates."""
        rate = float(rate)
        if not (math.isfinite(rate) and rate > 0.0):
            raise ValueError(
                f"Ramp rate must be finite and positive on a Model 340, got {rate}"
            )
        if rate < cls.RAMP_MIN:
            return cls.RAMP_MIN, (f"rate {rate:g} K/min below the Model 340 "
                                  f"minimum; using {cls.RAMP_MIN:g} K/min")
        if rate > cls.RAMP_MAX:
            return cls.RAMP_MAX, (f"rate {rate:g} K/min above the Model 340 "
                                  f"maximum; using {cls.RAMP_MAX:g} K/min")
        return rate, None

    def configure_ramp(self, setpoint, rate, heater_range, current_temperature):
        """Validate rate & range first, then pin setpoint to now (ramp off),
        enable heater range, arm ramp, and write target setpoint.  A 340
        ramps from the CURRENT SETPOINT, so without the pin a leftover
        setpoint would make the ramp start far away.
        Returns the rate actually sent (clamped to 0.1-100 K/min)."""
        rate = float(rate)
        if not (math.isfinite(rate) and rate > 0.0):
            raise ValueError(
                f"Ramp rate must be positive and finite on a Model 340, got {rate}"
            )
        range_code = self.range_code(heater_range)
        current_temperature = float(current_temperature)
        if not (math.isfinite(current_temperature) and current_temperature > 0.0):
            raise RuntimeError(
                f"Invalid current temperature {current_temperature} K; "
                "refusing to start ramp."
            )
        rate, _ = self.clamp_rate(rate)
        self._write("RAMP 1,0,0")
        self._write(f"SETP 1,{current_temperature:.3f}")
        time.sleep(0.2)
        self.set_heater_range(range_code)
        self._write(f"RAMP 1,1,{rate}")  # enable ramp FIRST
        time.sleep(0.1)
        self._write(f"SETP 1,{setpoint}")
        return rate

    def hold_setpoint(self, current_temperature):
        """Pause an active ramp in hardware: disable RAMP and pin SETP to T_now."""
        current_temperature = float(current_temperature)
        if not (math.isfinite(current_temperature) and current_temperature > 0.0):
            raise RuntimeError(
                f"Invalid current temperature {current_temperature} K; "
                "cannot pin setpoint for pause."
            )
        self._write("RAMP 1,0,0")
        self._write(f"SETP 1,{current_temperature:.3f}")

    def resume_ramp(self, setpoint, rate):
        """Resume a paused ramp in hardware: re-arm RAMP and restore target SETP.
        Returns the rate actually sent (clamped to 0.1-100 K/min)."""
        rate = float(rate)
        if not (math.isfinite(rate) and rate > 0.0):
            raise ValueError(
                f"Ramp rate must be positive and finite on a Model 340, got {rate}"
            )
        rate, _ = self.clamp_rate(rate)
        self._write(f"RAMP 1,1,{rate}")
        time.sleep(0.1)
        self._write(f"SETP 1,{setpoint}")
        return rate

    def set_ramp_rate(self, rate):
        """Change ramp rate without touching heater range or setpoint.
        Returns the rate actually sent (clamped to 0.1-100 K/min)."""
        rate, _ = self.clamp_rate(rate)
        self._write(f"RAMP 1,1,{rate}")
        return rate

    def set_setpoint(self, setpoint):
        self._write(f"SETP 1,{setpoint}")

    # -- readings --

    def get_status(self, control_input, retries=2):
        """REL-1: retry transient VISA glitches so a single failed query
        at 3 a.m. does not abort an overnight run. Persistent failures
        still raise (the worker's except/finally shuts down safely).
        -> (temperature K, sensor units, heater %, reading-status text)."""
        last_err = None
        for attempt in range(retries + 1):
            try:
                temp = float(self._query(f"KRDG? {control_input}"))
                resistance = float(self._query(f"SRDG? {control_input}"))
                htr_output = float(self._query("HTR?"))
                code = int(float(self._query(f"RDGST? {control_input}")))
                names = [n for bit, n in self.RDGST_BITS if code & bit]
                return temp, resistance, htr_output, ", ".join(names)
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

    def get_temperature(self, control_input):
        return float(self._query(f"KRDG? {control_input}"))

    def get_heater_status(self):
        """HTRST? -> (code, text).  05 = open heater load."""
        code = int(float(self._query("HTRST?")))
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    # -- PID --

    def set_pid(self, loop, p, i, d):
        """PID 1,P,I,D.  On a Model 340 P, I and D are each 0-1000."""
        p, i, d = float(p), float(i), float(d)
        if not (all(math.isfinite(v) for v in (p, i, d))
                and 0 <= p <= 1000 and 0 <= i <= 1000 and 0 <= d <= 1000):
            raise ValueError("PID values must be 0-1000 on a Model 340.")
        # NOTE: Lake Shore controllers treat I=0 / D=0 as "off". Do not set
        # I=0 unless you intend to disable integral action (permanent offset).
        self._write(f"PID {loop},{p},{i},{d}")

    def get_pid(self, loop):
        parts = self._query(f"PID? {loop}").split(",")
        return float(parts[0]), float(parts[1]), float(parts[2])

    # -- safety / stop --

    def check_overtemp(self, temp):
        """Returns True and kills heater if temp is non-finite or >= HARD_TEMP_LIMIT_K."""
        if (not math.isfinite(temp)) or temp >= self.HARD_TEMP_LIMIT_K:
            self.stop_ramp()
            return True
        return False

    def stop_ramp(self):
        """Heater off FIRST (RANGE 0 with retry + RANGE? verify), then RAMP off.
        Loop stays enabled (harmless at range 0). Returns True iff heater-off confirmed."""
        if not self.lakeshore:
            self.heater_off_confirmed = False
            return False
        confirmed = False
        for attempt in range(2):
            try:
                self._write("RANGE 0")
                time.sleep(0.1)
                rb = self.get_heater_range()
                if rb == 0:
                    confirmed = True
                    break
                print(f"stop_ramp warning: RANGE? read back {rb} (expected 0)")
            except Exception as e:
                print(f"stop_ramp RANGE 0 attempt {attempt + 1} failed: {e}")
            if attempt == 0:
                try:
                    if hasattr(self.lakeshore, "clear"):
                        self.lakeshore.clear()
                except Exception:
                    pass
                time.sleep(0.1)
        try:
            self._write("RAMP 1,0,0")
        except Exception as e:
            print(f"stop_ramp RAMP 1,0,0 warning: {e}")
        self.heater_off_confirmed = confirmed
        return confirmed

    def shutdown(self):
        confirmed = True
        end_link(self.lakeshore)
        if self.lakeshore:
            try:
                confirmed = self.stop_ramp()
                self.lakeshore.close()
            except Exception as e:
                print(f"Lakeshore shutdown warning: {e}")
                confirmed = False
            finally:
                self.lakeshore = None
        return confirmed


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------

class TempControlAdvancedGUI:
    PROGRAM_VERSION = "1.1-Step-Advanced"  # ultra-slow anti-windup PID <100 K

    # --- FRZ-1 / FRZ-2 / FRZ-4 tuning knobs ---
    REDRAW_MS = 750           # plot redraw interval (ms), one redraw per tick
    MAX_PLOT_POINTS = 4000    # displayed points per series before decimation
    MAX_MSGS_PER_CYCLE = 300  # gui_queue messages processed per 50 ms tick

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
    FONT_BASE = ("Segoe UI", 10)
    FONT_TITLE = ("Segoe UI", 12, "bold")
    FONT_CONSOLE = ("Consolas", 9)

    LEFT_PANEL_WIDTH = 540

    # Dynamic PID presets (applied per setpoint when Auto-PID is on)
    # The Lake Shore integral term scales with BOTH P and I, and the LN2 probe
    # can only cool passively — so below 100 K windup must stay tiny or
    # an overshoot never recovers. Keep I > 0 (I=0 disables integral
    # action entirely -> permanent offset).
    PID_ULTRA = (0.2, 1.0, 0)     # below 100 K — anti-windup
    PID_SLOW = (0.5, 4.0, 0)      # manual use; winds up below 100 K
    PID_MEDIUM = (20.0, 15.0, 0)  # 100 K and above

    APPROACH_MODES = {
        "Two-stage (default)": None,
        "Always from below": "below",
        "Always from above": "above",
    }

    def __init__(self, root):
        self.root = root
        self.root.title(
            f"Lakeshore 340 ADVANCED Step Control v{self.PROGRAM_VERSION}"
        )
        self.root.geometry("1500x900")
        self.root.minsize(1250, 800)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.backend = Lakeshore_Backend()
        self.resource_labels = {}   # combobox label -> VISA address
        self.climit = None          # CLIMIT? 1 dict, read at sequence start
        self._last_htr_error = 0    # HTRST? code, logged once on change

        self.is_running = False          # written ONLY by the worker thread
        self.worker_thread = None
        self._stop_event = threading.Event()
        self.cmd_queue = queue.Queue()   # GUI -> worker
        self.gui_queue = queue.Queue()   # worker -> GUI

        atexit.register(self._atexit_shutdown)

        self.logo_image = None
        self.save_dir = ""   # chosen by the user via Browse Save…

        # Plot data — main thread only
        self.plot_t = []
        self.plot_temp = []
        self.plot_target = []
        self.plot_heater = []
        self._temp_plot_dirty = False
        self._band_params = None       # (target, tol) of the current setpoint
        self._band_dirty = False
        self.band_patch = None

        # Worker-side state (worker thread only writes these)
        self._phase = ""               # PRE_RAMP/FINAL_APPROACH/WAITING/PAUSED
        self._paused = False
        self._current_rate = 0.0
        self._current_target = None    # setpoint being worked on (for caps)
        self._active_setpoint = None   # hardware target (pre_target or target)
        self._pause_pending = None     # GUI request, consumed by worker

        # Dynamic step-sequence state (editable while running)
        self.setpoint_lock = threading.Lock()
        self.setpoint_floats = []
        self.current_step_index = 0

        self.PID_PRESETS = {
            "Ultra-slow (P=0.2, I=1, D=0)": self.PID_ULTRA,
            "Slow (P=0.5, I=4, D=0)": self.PID_SLOW,
            "Medium (P=20, I=15, D=0)": self.PID_MEDIUM,
            "Fast (P=50, I=20, D=0)": (50.0, 20.0, 0),
        }

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self.root.after(self.REDRAW_MS, self._redraw_tick)
        self.log(f"Advanced Step Control v{self.PROGRAM_VERSION} initialized.")
        self.log("Stabilization: two-stage approach + rolling-window "
                 "(tolerance AND drift) criterion. 340 K kill switch active.")
        self.log("Ramp: adaptive or fixed (radio buttons); the low-T cap "
                 "table clamps EVERY rate incl. fixed + approach "
                 "(defaults: <77 K: 0.3, <100 K: 0.5, else 5 K/min).")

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
                        foreground=self.CLR_TEXT_DARK,
                        background=self.CLR_HEADER, borderwidth=0,
                        focusthickness=0, focuscolor="none")
        style.map("TButton",
                  background=[("active", self.CLR_ACCENT_GOLD),
                              ("hover", self.CLR_ACCENT_GOLD)])
        style.configure("Start.TButton", background=self.CLR_ACCENT_GREEN)
        style.configure("Stop.TButton", background=self.CLR_ACCENT_RED,
                        foreground=self.CLR_FRAME_BG)
        style.configure("Proceed.TButton", font=("Segoe UI", 12, "bold"),
                        background=self.CLR_ACCENT_GREEN)
        style.configure("TLabelframe", background=self.CLR_FRAME_BG,
                        bordercolor="#BA6B5E")
        style.configure("TLabelframe.Label", background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        style.configure("TEntry", fieldbackground=self.CLR_GRAPH_BG,
                        foreground=self.CLR_TEXT_DARK)
        style.configure("TCheckbutton", background=self.CLR_FRAME_BG)
        style.configure("TRadiobutton", background=self.CLR_FRAME_BG)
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
        ttk.Label(header,
                  text="Lakeshore 340 Advanced Step Sequence Utility",
                  style="Header.TLabel",
                  font=("Segoe UI", 14, "bold"),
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
            command=lambda: launch_visa_scanner(needed=('Lakeshore 340',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        self.main_pane = ttk.PanedWindow(self.root, orient="horizontal")
        self.main_pane.pack(fill="both", expand=True, padx=10, pady=10)

        left_panel = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel.pack_propagate(False)
        self.main_pane.add(left_panel, weight=0)
        right_panel = ttk.Frame(self.main_pane)
        self.main_pane.add(right_panel, weight=1)

        self._populate_left_panel(left_panel)
        self._populate_right_panel(right_panel)
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            target = content_w + 30 if content_w > 1 else self.LEFT_PANEL_WIDTH
            self.main_pane.sashpos(0, target)
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1))

    def _populate_left_panel(self, panel):
        canvas = tk.Canvas(panel, bg=self.CLR_BG_DARK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(panel, orient="vertical", command=canvas.yview)
        sf = ttk.Frame(canvas)
        sf.bind("<Configure>",
                lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=sf, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = sf
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        sf.grid_columnconfigure(0, weight=1)
        sf.grid_rowconfigure(7, weight=1)

        self._create_info_panel(sf, 0)
        self._create_sequence_panel(sf, 1)
        self._create_stability_panel(sf, 2)
        self._create_ramp_panel(sf, 3)
        self._create_safety_panel(sf, 4)
        self._create_pid_panel(sf, 5)
        self._create_action_panel(sf, 6)
        self._create_console_panel(sf, 7)

    def _create_info_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Information")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure(1, weight=1)
        LOGO_SIZE = 80
        logo_canvas = Canvas(frame, width=LOGO_SIZE, height=LOGO_SIZE,
                             bg=self.CLR_FRAME_BG, highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=2, padx=10, pady=10)
        try:
            logo_path = _pica_logo_path()
            if PIL_AVAILABLE and os.path.exists(logo_path):
                img = Image.open(logo_path).resize(
                    (LOGO_SIZE, LOGO_SIZE), RESAMPLE_FILTER)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    LOGO_SIZE / 2, LOGO_SIZE / 2, image=self.logo_image)
        except Exception:
            pass
        f = ("Segoe UI", 12, "bold")
        ttk.Label(frame, text="UGC-DAE Consortium for Scientific Research",
                  font=f, background=self.CLR_FRAME_BG
                  ).grid(row=0, column=1, padx=5, pady=(12, 0), sticky="sw")
        ttk.Label(frame, text="Mumbai Centre", font=f,
                  background=self.CLR_FRAME_BG
                  ).grid(row=1, column=1, padx=5, sticky="nw")
        ttk.Label(frame,
                  text="Lake Shore Model 340 | Loop 1 heater | "
                       "CSET/CMODE/CLIMIT at start",
                  font=("Segoe UI", 9), background=self.CLR_FRAME_BG
                  ).grid(row=2, column=1, padx=5, pady=(0, 8), sticky="nw")

    def _create_sequence_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Measurement Sequence Builder")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        for i in range(4):
            frame.grid_columnconfigure(i, weight=1)

        list_frame = ttk.Frame(frame)
        list_frame.grid(row=0, column=0, columnspan=4, sticky="nsew",
                        padx=10, pady=5)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical")
        self.listbox = tk.Listbox(list_frame, height=6, selectmode=tk.EXTENDED,
                                  font=self.FONT_BASE, bg=self.CLR_INPUT_BG,
                                  fg=self.CLR_TEXT_DARK,
                                  yscrollcommand=scrollbar.set)
        scrollbar.config(command=self.listbox.yview)
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        ttk.Label(frame, text="Start(K):").grid(row=1, column=0, sticky="e", padx=2)
        self.entry_start = ttk.Entry(frame, width=6)
        self.entry_start.grid(row=1, column=1, sticky="w", padx=2)
        ttk.Label(frame, text="End(K):").grid(row=1, column=2, sticky="e", padx=2)
        self.entry_end = ttk.Entry(frame, width=6)
        self.entry_end.grid(row=1, column=3, sticky="w", padx=2)
        ttk.Label(frame, text="Step(K):").grid(row=2, column=0, sticky="e", padx=2)
        self.entry_step = ttk.Entry(frame, width=6)
        self.entry_step.grid(row=2, column=1, sticky="w", padx=2)
        self.btn_generate_steps = ttk.Button(
            frame, text="Generate Steps", command=self._generate_steps)
        self.btn_generate_steps.grid(row=2, column=2, columnspan=2,
                                     sticky="ew", padx=5, pady=2)

        ttk.Separator(frame, orient="horizontal").grid(
            row=3, column=0, columnspan=4, sticky="ew", pady=5, padx=10)

        ttk.Label(frame, text="Order:").grid(row=4, column=0, sticky="e", padx=2)
        self.sort_var = tk.StringVar(value="Ascending")
        self.sort_cb = ttk.Combobox(frame, textvariable=self.sort_var,
                                    values=["Ascending", "Descending"],
                                    state="readonly", width=10)
        self.sort_cb.grid(row=4, column=1, sticky="w", padx=2)
        self.sort_cb.bind("<<ComboboxSelected>>", lambda e: self._sort_listbox())

        ttk.Label(frame, text="Manual(K):").grid(row=5, column=0, sticky="e",
                                                 padx=2, pady=5)
        self.entry_manual = ttk.Entry(frame, width=6)
        self.entry_manual.grid(row=5, column=1, sticky="w", padx=2, pady=5)
        ttk.Button(frame, text="Add", command=self._add_manual_step).grid(
            row=5, column=2, sticky="ew", padx=2, pady=5)
        ttk.Button(frame, text="Remove", command=self._remove_step).grid(
            row=5, column=3, sticky="ew", padx=2, pady=5)
        ttk.Button(frame, text="Clear All", command=self._clear_listbox).grid(
            row=6, column=0, columnspan=4, sticky="ew", padx=10, pady=(0, 5))

        self.lbl_seq_hint = ttk.Label(frame, text="",
                                      foreground=self.CLR_ACCENT_GOLD,
                                      font=("Segoe UI", 8, "italic"))
        self.lbl_seq_hint.grid(row=7, column=0, columnspan=4, sticky="w", padx=10)

    def _create_stability_panel(self, parent, grid_row):
        """When do we call the temperature stable (STB-2/3)."""
        frame = ttk.LabelFrame(parent, text="Stabilization Criteria")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in (1, 4) else 0)
        self.entries = {}
        self._create_grid_entry(frame, "Tolerance (±K):", "tol", "0.5", 0, 0)
        self._create_grid_entry(frame, "Window (s):", "soak", "120", 0, 3)
        self._create_grid_entry(frame, "Drift Lim (K/min):", "drift", "0.10", 1, 0)
        self._create_grid_entry(frame, "Timeout (min, 0=off):",
                                "stab_timeout", "90", 1, 3)
        self._create_grid_entry(frame, "Poll Delay (s):", "delay", "1", 2, 0)

    def _create_ramp_panel(self, parent, grid_row):
        """How we travel to a setpoint: rate source + final approach.
        Exactly ONE rate source (adaptive or fixed) is active; the other
        group is greyed out so it is always obvious which rate wins."""
        frame = ttk.LabelFrame(parent, text="Temperature Ramp")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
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
        self.approach_cb = ttk.Combobox(
            frame, textvariable=self.approach_var,
            values=list(self.APPROACH_MODES.keys()),
            state="readonly", width=20)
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

    def _create_safety_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Instrument & Safety")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in (1, 4) else 0)

        self._create_grid_entry(frame, "Max Temp (K):", "max_temp", "320", 0, 0)

        ttk.Label(frame, text="Heater Range:").grid(row=0, column=3,
                                                    sticky="w", padx=10, pady=5)
        self.heater_range_var = tk.StringVar(value="5")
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

        ttk.Label(frame, text="VISA Addr:").grid(row=2, column=0, sticky="w",
                                                 padx=10, pady=5)
        self.ls_cb = ttk.Combobox(frame, state="readonly", width=18)
        self.ls_cb.grid(row=2, column=1, columnspan=3, sticky="ew", padx=5)
        ttk.Button(frame, text="Scan VISA", command=self._scan_for_visa).grid(
            row=2, column=4, columnspan=2, sticky="ew", padx=5)

        # Control input: A or B on a base Model 340 (C, D need the 3462 card).
        ttk.Label(frame, text="Control Input:").grid(row=3, column=0, sticky="w",
                                                     padx=10, pady=5)
        self.input_var = tk.StringVar(value="A")
        self.input_cb = ttk.Combobox(frame, textvariable=self.input_var,
                                     values=["A", "B", "C", "D"],
                                     state="readonly", width=5)
        self.input_cb.grid(row=3, column=1, sticky="w", padx=5)
        self.identify_btn = ttk.Button(frame, text="Identify",
                                       command=self._identify_visa)
        self.identify_btn.grid(row=3, column=4, columnspan=2, sticky="ew", padx=5)

        ttk.Button(frame, text="Browse Save…", command=self._browse_save).grid(
            row=4, column=0, columnspan=2, sticky="ew", padx=10, pady=(2, 2))
        self.save_dir_lbl = ttk.Label(frame, text="Save dir: (not set)",
                                      foreground=self.CLR_ACCENT_GOLD,
                                      font=("Segoe UI", 8))
        self.save_dir_lbl.grid(row=4, column=2, columnspan=4, sticky="w", padx=5)

    def _create_pid_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Live PID Tuning (Loop 1, P/I/D 0-1000)")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure(1, weight=1)
        ttk.Label(frame, text="Preset:").grid(row=0, column=0, sticky="w",
                                              padx=10, pady=5)
        self.pid_preset_var = tk.StringVar()
        pid_cb = ttk.Combobox(frame, textvariable=self.pid_preset_var,
                              values=list(self.PID_PRESETS.keys()) + ["Custom"],
                              state="readonly")
        pid_cb.grid(row=0, column=1, sticky="ew", padx=10, pady=5)
        pid_cb.bind("<<ComboboxSelected>>", self._on_pid_preset_change)
        self.pid_p_entry = self._mk_entry(frame, "P:", "50.0", 1, 0)
        self.pid_i_entry = self._mk_entry(frame, "I:", "30.0", 1, 2)
        self.pid_d_entry = self._mk_entry(frame, "D:", "0.0", 2, 0)
        btn_frame = ttk.Frame(frame)
        btn_frame.grid(row=3, column=0, columnspan=6, sticky="ew", pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(btn_frame, text="Send PID", command=self._send_pid).grid(
            row=0, column=0, sticky="ew", padx=5)
        ttk.Button(btn_frame, text="Read PID", command=self._read_pid).grid(
            row=0, column=1, sticky="ew", padx=5)

    def _create_action_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Run Control")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure((0, 1, 2), weight=1)

        self.start_button = ttk.Button(frame, text="Start Sequence",
                                       style="Start.TButton",
                                       command=self.start_sequence)
        self.start_button.grid(row=0, column=0, sticky="ew", padx=5, pady=5)
        self.stop_button = ttk.Button(frame, text="Stop All",
                                      style="Stop.TButton", state="disabled",
                                      command=self.stop_sequence)
        self.stop_button.grid(row=0, column=1, sticky="ew", padx=5, pady=5)
        ttk.Button(frame, text="Apply Live Updates",
                   command=self._send_live_updates
                   ).grid(row=0, column=2, sticky="ew", padx=5, pady=5)

        self.pause_button = ttk.Button(frame, text="Pause", state="disabled",
                                       command=self._toggle_pause)
        self.pause_button.grid(row=1, column=0, sticky="ew", padx=5, pady=(0, 5))
        self.skip_button = ttk.Button(frame, text="Skip Step", state="disabled",
                                      command=self._skip_step)
        self.skip_button.grid(row=1, column=1, sticky="ew", padx=5, pady=(0, 5))

    def _create_console_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Console Log")
        frame.grid(row=grid_row, column=0, sticky="nsew", pady=5, padx=5)
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        self.console = scrolledtext.ScrolledText(
            frame, state="disabled", bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT, font=self.FONT_CONSOLE, wrap="word",
            borderwidth=0)
        self.console.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)

    def _populate_right_panel(self, panel):
        panel.grid_rowconfigure(1, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        status_frame = ttk.Frame(panel)
        status_frame.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        status_frame.grid_columnconfigure(0, weight=1)

        self.lbl_status = tk.Label(status_frame, text="READY TO START",
                                   font=("Segoe UI", 16, "bold"),
                                   bg=self.CLR_FRAME_BG,
                                   fg=self.CLR_TEXT_DARK, pady=10)
        self.lbl_status.grid(row=0, column=0, sticky="ew")

        self.lbl_current_temp = tk.Label(status_frame, text="--- K",
                                         font=("Segoe UI", 26, "bold"),
                                         bg=self.CLR_FRAME_BG,
                                         fg=self.CLR_ACCENT_RED, padx=20)
        self.lbl_current_temp.grid(row=0, column=1, sticky="e", padx=10)

        self.btn_proceed = ttk.Button(status_frame,
                                      text="Measurement Complete - Proceed ➔",
                                      style="Proceed.TButton",
                                      state="disabled",
                                      command=self._on_proceed)
        self.btn_proceed.grid(row=0, column=2, sticky="ew", padx=10, ipady=5)

        container = ttk.LabelFrame(panel, text="Live Temperature Monitoring")
        container.grid(row=1, column=0, sticky="nsew")
        container.grid_columnconfigure(0, weight=1)
        container.grid_rowconfigure(1, weight=1)

        plot_ctrl = ttk.Frame(container)
        plot_ctrl.grid(row=0, column=0, sticky="ew", padx=5, pady=(5, 0))
        ttk.Label(plot_ctrl, text="X-axis min (s):").pack(side="left", padx=(5, 2))
        self.xmin_var = tk.StringVar(value="0")
        xmin_entry = ttk.Entry(plot_ctrl, textvariable=self.xmin_var, width=8)
        xmin_entry.pack(side="left")
        xmin_entry.bind("<Return>", lambda e: self._mark_plot_dirty())
        ttk.Button(plot_ctrl, text="Apply",
                   command=self._mark_plot_dirty).pack(side="left", padx=4)
        ttk.Button(plot_ctrl, text="Full View",
                   command=lambda: (self.xmin_var.set("0"),
                                    self._mark_plot_dirty())
                   ).pack(side="left", padx=4)

        plot_frame = ttk.Frame(container)
        plot_frame.grid(row=1, column=0, sticky="nsew", padx=5, pady=5)

        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG)
        self.ax_temp = self.figure.add_subplot(211)
        self.ax_heater = self.figure.add_subplot(212, sharex=self.ax_temp)

        self.line_target = self.ax_temp.plot(
            [], [], color=self.CLR_ACCENT_GREEN, linestyle="--",
            label="Target Setpoint")[0]
        self.line_temp = self.ax_temp.plot(
            [], [], color=self.CLR_ACCENT_RED, marker="o", markersize=3,
            linestyle="-", label="Actual Temp")[0]
        self.ax_temp.set_ylabel("Temperature (K)")
        self.ax_temp.grid(True, linestyle="--", alpha=0.6)
        self.ax_temp.legend(loc="best", frameon=True,
                            facecolor=self.CLR_GRAPH_BG)
        self.ax_temp.tick_params(axis="x", which="both", bottom=False,
                                 labelbottom=False)

        self.line_heater = self.ax_heater.plot(
            [], [], color=self.CLR_ACCENT_GOLD, marker=".", markersize=3,
            linestyle="-")[0]
        self.ax_heater.set_xlabel("Time (s)")
        self.ax_heater.set_ylabel("Heater Output (%)")
        self.ax_heater.grid(True, linestyle="--", alpha=0.6)
        self.figure.tight_layout()

        # FRZ-5: toolbar packed BEFORE the canvas so it stays visible
        self.canvas = FigureCanvasTkAgg(self.figure, plot_frame)
        toolbar = NavigationToolbar2Tk(self.canvas, plot_frame,
                                       pack_toolbar=False)
        toolbar.update()
        toolbar.pack(side="bottom", fill="x")
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

    # ------------------------------------------------------------
    # UI HELPERS
    # ------------------------------------------------------------
    def _create_grid_entry(self, parent, label, key, default_value, row, col,
                           lockable=True):
        ttk.Label(parent, text=label).grid(row=row, column=col, sticky="w",
                                           padx=(10, 2), pady=2)
        entry = ttk.Entry(parent, font=self.FONT_BASE, width=10)
        entry.grid(row=row, column=col + 1, sticky="ew", padx=2, pady=2)
        entry.insert(0, default_value)
        if lockable:
            lock_btn = ttk.Button(parent, text="🔓", width=2,
                                  command=lambda k=key: self._toggle_entry_lock(k))
            lock_btn.grid(row=row, column=col + 2, sticky="w",
                          padx=(0, 10), pady=2)
            self.entries[key] = {"entry": entry, "lock": lock_btn,
                                 "locked": False}
        else:
            self.entries[key] = {"entry": entry, "lock": None, "locked": False}
        return entry

    def _mk_entry(self, parent, label, default, r, c):
        ttk.Label(parent, text=label).grid(row=r, column=c, sticky="w",
                                           padx=(10, 2), pady=2)
        e = ttk.Entry(parent, width=10)
        e.grid(row=r, column=c + 1, sticky="ew", padx=2, pady=2)
        e.insert(0, default)
        return e

    def _toggle_entry_lock(self, key):
        w = self.entries[key]
        if w["locked"]:
            w["entry"].config(state="normal")
            w["lock"].config(text="🔓")
            w["locked"] = False
        else:
            w["entry"].config(state="disabled")
            w["lock"].config(text="🔒")
            w["locked"] = True

    def _on_pid_preset_change(self, event=None):
        preset = self.pid_preset_var.get()
        if preset in self.PID_PRESETS:
            p, i, d = self.PID_PRESETS[preset]
            for e, v in ((self.pid_p_entry, p), (self.pid_i_entry, i),
                         (self.pid_d_entry, d)):
                e.delete(0, "end")
                e.insert(0, str(v))

    def log(self, message):
        ts = datetime.now().strftime("%H:%M:%S")
        self.console.config(state="normal")
        self.console.insert("end", f"[{ts}] {message}\n")
        # Keep the console bounded on overnight runs
        try:
            if int(self.console.index("end-1c").split(".")[0]) > 5000:
                self.console.delete("1.0", "1000.0")
        except Exception:
            pass
        self.console.see("end")
        self.console.config(state="disabled")

    def _update_status_ui(self, text, color):
        self.lbl_status.config(text=text, bg=color)

    def _beep(self):
        """FRZ-3: only ever called from the main (Tk) thread."""
        if HAS_WINSOUND and platform.system() == "Windows":
            threading.Thread(
                target=lambda: winsound.Beep(1000, 500), daemon=True).start()
        else:
            try:
                self.root.bell()
            except Exception:
                pass

    # ------------------------------------------------------------
    # Sequence builder (with live editing while running)
    # ------------------------------------------------------------
    def _sort_listbox(self):
        if self.is_running:
            self.log("Sort disabled while a sequence is running.")
            return
        items = list(self.listbox.get(0, tk.END))
        if not items:
            return
        try:
            floats = sorted({float(x) for x in items},
                            reverse=(self.sort_var.get() == "Descending"))
            self.listbox.delete(0, tk.END)
            for val in floats:
                self.listbox.insert(tk.END, f"{val:.2f}")
        except Exception:
            pass

    def _generate_steps(self):
        if self.is_running:
            messagebox.showwarning(
                "Not Available",
                "Bulk-generate is disabled while a sequence is running.\n"
                "Use 'Manual(K) → Add' to append steps live.")
            return
        try:
            start = float(self.entry_start.get())
            end = float(self.entry_end.get())
            step = float(self.entry_step.get())
            if step <= 0:
                raise ValueError("Step must be positive")
            if start < end:
                pts = np.arange(start, end + step / 2, step)
            else:
                pts = np.arange(start, end - step / 2, -step)
            for v in pts:
                self.listbox.insert(tk.END, f"{v:.2f}")
            self._sort_listbox()
        except ValueError:
            messagebox.showerror(
                "Input Error",
                "Please enter valid numeric values for Start, End, and Step.")

    def _add_manual_step(self):
        try:
            val = float(self.entry_manual.get())
            self.listbox.insert(tk.END, f"{val:.2f}")
            if not self.is_running:
                self._sort_listbox()
            self.entry_manual.delete(0, tk.END)
            self._sync_setpoints_from_listbox()
        except ValueError:
            messagebox.showerror("Input Error", "Enter a valid numeric temperature.")

    def _remove_step(self):
        selection = self.listbox.curselection()
        if self.is_running:
            for index in reversed(selection):
                if index <= self.current_step_index:
                    messagebox.showwarning(
                        "Cannot Remove",
                        "That step has already completed or is currently "
                        "active and cannot be removed.")
                    return
        for index in reversed(selection):
            self.listbox.delete(index)
        self._sync_setpoints_from_listbox()

    def _clear_listbox(self):
        if self.is_running:
            messagebox.showwarning(
                "Not Available", "Cannot clear the sequence while it is running.")
            return
        self.listbox.delete(0, tk.END)

    def _sync_setpoints_from_listbox(self):
        """Push listbox contents into the worker's shared setpoint list.
        Completed/active steps must remain an untouched prefix."""
        if not self.is_running:
            return
        try:
            new_list = [float(x) for x in self.listbox.get(0, tk.END)]
        except ValueError:
            return
        with self.setpoint_lock:
            idx = self.current_step_index
            protected = self.setpoint_floats[: idx + 1]
            if new_list[: idx + 1] == protected:
                self.setpoint_floats = new_list
                remaining = new_list[idx + 1:]
                self.log(f"Sequence updated live. Remaining steps: {remaining}")
                restore = None
            else:
                self.log("WARN: edit touched a completed/active step; "
                         "change rejected.")
                restore = list(self.setpoint_floats)
        if restore is not None:
            self.listbox.delete(0, tk.END)
            for v in restore:
                self.listbox.insert(tk.END, f"{v:.2f}")

    # ------------------------------------------------------------
    # Live-update command senders (queue-based)
    # ------------------------------------------------------------
    def _on_heater_range_changed(self, event=None):
        if self.is_running:
            r = self.heater_range_var.get().split()[0]
            self.log(f"Queued heater range update: {r}")
            self.cmd_queue.put(("heater", r))

    def _send_pid(self):
        if not self.is_running:
            messagebox.showwarning("Not Running",
                                   "PID can only be sent while running.")
            return
        try:
            p = float(self.pid_p_entry.get())
            i = float(self.pid_i_entry.get())
            d = float(self.pid_d_entry.get())
            self.cmd_queue.put(("pid_send", (p, i, d)))
            self.log(f"Queued PID SEND: P={p}, I={i}, D={d}")
        except ValueError:
            messagebox.showerror("Invalid Input", "P, I, D must be numeric.")

    def _read_pid(self):
        if not self.is_running:
            messagebox.showwarning("Not Running",
                                   "PID can only be read while running.")
            return
        self.cmd_queue.put(("pid_read",))
        self.log("Queued PID READ request.")

    def _send_live_updates(self):
        """Validate unlocked numeric fields + ramp table, queue an update."""
        if not self.is_running:
            messagebox.showwarning(
                "Not Running",
                "Parameters can only be updated while a sequence is active.")
            return
        updates = {}
        try:
            for key, w in self.entries.items():
                if w["lock"] is not None and not w["locked"]:
                    val = float(w["entry"].get())
                    if not math.isfinite(val):
                        raise ValueError(f"Parameter '{key}' must be finite.")
                    updates[key] = val
            if "tol" in updates and updates["tol"] <= 0:
                raise ValueError("Tolerance must be positive.")
            if "soak" in updates and updates["soak"] <= 0:
                raise ValueError("Stability window must be positive.")
            if "drift" in updates and updates["drift"] <= 0:
                raise ValueError("Drift limit must be positive.")
            if "delay" in updates and updates["delay"] <= 0:
                raise ValueError("Poll delay must be positive.")
            if "app_rate" in updates and not (
                Lakeshore_Backend.RAMP_MIN <= updates["app_rate"] <= Lakeshore_Backend.RAMP_MAX
            ):
                raise ValueError("Approach rate must be 0.1-100 K/min on a Model 340.")
            if "stab_timeout" in updates and updates["stab_timeout"] < 0:
                raise ValueError("Timeout must be >= 0.")
            if "step_factor" in updates and updates["step_factor"] <= 0:
                raise ValueError("Step factor must be positive.")
            if "first_factor" in updates and not (0 < updates["first_factor"] <= 1):
                raise ValueError("First-step factor must be in (0, 1].")
            if "rate" in updates and not (
                Lakeshore_Backend.RAMP_MIN <= updates["rate"] <= Lakeshore_Backend.RAMP_MAX
            ):
                raise ValueError("Fixed rate must be 0.1-100 K/min on a Model 340.")
            if "max_temp" in updates and not (0 < updates["max_temp"] <= Lakeshore_Backend.HARD_TEMP_LIMIT_K):
                raise ValueError(
                    f"Max Temp must be in (0, {Lakeshore_Backend.HARD_TEMP_LIMIT_K:g}] K.")
            eff_tol = updates.get("tol", self.params.get("tol", 0.5))
            eff_band = updates.get("app_band", self.params.get("app_band", 5.0))
            if "app_band" in updates or "tol" in updates:
                if eff_band <= eff_tol:
                    raise ValueError("Approach band must be larger than Tolerance.")
            eff_min = updates.get("min_rate", self.params.get("min_rate", 0.1))
            eff_max = updates.get("max_rate", self.params.get("max_rate", 10.0))
            if "min_rate" in updates or "max_rate" in updates:
                if not (Lakeshore_Backend.RAMP_MIN <= eff_min <= eff_max <= Lakeshore_Backend.RAMP_MAX):
                    raise ValueError("Need 0.1 <= Min Rate <= Max Rate <= 100 K/min on a Model 340.")
        except ValueError as e:
            messagebox.showerror("Invalid Input", str(e))
            return
        try:
            caps, default_cap = parse_ramp_table(self.ramp_table_var.get())
            updates["ramp_caps"] = caps
            updates["ramp_default_cap"] = default_cap
        except ValueError as e:
            messagebox.showerror("Ramp Table Error", str(e))
            return
        self.cmd_queue.put(("params", updates))
        self.log(f"Queued live parameter update: "
                 f"{ {k: v for k, v in updates.items() if k != 'ramp_caps'} }")

    def _toggle_pause(self):
        if not self.is_running:
            return
        if self.pause_button["text"] == "Pause":
            self.cmd_queue.put(("pause",))
            self.pause_button.config(text="Resume")
            self.log("PAUSE requested (holds current setpoint; window & "
                     "timeout suspended).")
        else:
            self.cmd_queue.put(("resume",))
            self.pause_button.config(text="Pause")
            self.log("RESUME requested.")

    def _skip_step(self):
        if not self.is_running:
            return
        self.cmd_queue.put(("skip",))
        self.log("SKIP STEP requested.")

    def _on_proceed(self):
        self.log("User confirmed measurement. Moving to next setpoint.")
        self.btn_proceed.config(state="disabled")
        self.cmd_queue.put(("proceed",))

    # ------------------------------------------------------------
    # VISA scan / save dir
    # ------------------------------------------------------------
    def _selected_address(self):
        label = self.ls_cb.get()
        return self.resource_labels.get(label, label)

    def _scan_for_visa(self):
        if self.backend.rm is None:
            self.log("ERROR: PyVISA library missing.")
            return
        self.log("Scanning for VISA instruments...")
        try:
            resources = list(self.backend.rm.list_resources())
        except Exception as e:
            self.log(f"Scan error: {e}")
            return
        if resources:
            self.log(f"Found: {resources}")
            self.resource_labels = {r: r for r in resources}
            self.ls_cb["values"] = resources
            # The lab's 340 is set to address 19 (3 Sep 2026); pre-select
            # it when present. Identify confirms by *IDN?.
            preferred = [r for r in resources if _is_gpib_address(r, LAKESHORE340_ADDRESS_HINT)]
            if preferred:
                self.ls_cb.set(preferred[0])
                self.log(f"Pre-selected {preferred[0]} (lab address 19). "
                         "Press Identify to confirm it answers as MODEL340.")
            elif len(resources) == 1:
                self.ls_cb.set(resources[0])
            else:
                self.ls_cb.set("")
                self.log("Several addresses. Press Identify to find the "
                         "MODEL340, or pick it yourself.")
        else:
            self.log("No VISA instruments found.")

    def _identify_visa(self):
        if self.backend.rm is None:
            self.log("ERROR: PyVISA library missing.")
            return
        if self.is_running:
            return
        addresses = list(self.resource_labels.values())
        if not addresses:
            self.log("Nothing to identify: press Scan VISA first.")
            return
        probe_addrs = [a for a in addresses if not _is_secondary_gpib(a)]
        if not probe_addrs:
            self.log("Nothing to identify: no primary addresses listed.")
            return
        self.log(f"Identifying {len(probe_addrs)} address(es) with *IDN? "
                 "(0.9 s timeout each)...")
        self.root.update_idletasks()
        replies = self.backend.identify_resources(probe_addrs)
        labels, chosen = {}, None
        for addr in probe_addrs:
            reply = replies.get(addr, "[no reply]")
            if not reply or reply.startswith("[no reply") or reply.startswith("ERROR:"):
                self.log(f"  {addr}: [no reply]")
                labels[f"{addr}  [no reply]"] = addr
            else:
                self.log(f"  {addr}: {reply}")
                label = f"{addr}  ({reply[:32]})"
                labels[label] = addr
                if 'MODEL340' in reply.upper().replace(' ', '') and chosen is None:
                    chosen = label
        self.resource_labels = labels
        self.ls_cb["values"] = list(labels.keys())
        if chosen:
            self.ls_cb.set(chosen)
            self.log(f"Selected the Model 340 at {labels[chosen]}.")
        else:
            self.ls_cb.set("")
            self.log("No address answered as a Model 340.")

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
        setpoints = list(self.listbox.get(0, tk.END))
        if not setpoints:
            messagebox.showwarning(
                "Empty Sequence",
                "Please add at least one target temperature to the list.")
            return
        if not self.save_dir:
            messagebox.showwarning(
                "No Save Dir",
                "Choose a save directory first (Browse Save…).")
            return
        try:
            self.params = self._validate_and_get_params()
            floats = [float(x) for x in setpoints]
            if not all(math.isfinite(t) and t > 0 for t in floats):
                raise ValueError("All setpoints must be finite positive temperatures (K).")
            # Safety: every setpoint must respect the soft limit
            too_hot = [t for t in floats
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
                too_close = [t for t in floats
                             if t + band > self.params["max_temp"]]
                if too_close:
                    raise ValueError(
                        f"'From above' pre-target (T + {band:g} K band) "
                        f"exceeds Max Temp ({self.params['max_temp']:g} K) "
                        f"for setpoints: {too_close}. Lower the setpoints/"
                        f"band or raise Max Temp.")
            # Heads-up (not an error): approach rate will be auto-capped
            # by the low-T table at the coldest setpoint of the run.
            coldest_cap = ramp_cap_for(min(floats),
                                       self.params["ramp_caps"],
                                       self.params["ramp_default_cap"])
            if self.params["app_rate"] > coldest_cap:
                self.log(f"NOTE: Approach Rate "
                         f"{self.params['app_rate']:g} K/min exceeds the "
                         f"low-T cap ({coldest_cap:g} K/min at "
                         f"{min(floats):g} K) — it will be auto-capped "
                         f"during the run.")
            with self.setpoint_lock:
                self.setpoint_floats = floats
                self.current_step_index = 0
        except Exception as e:
            messagebox.showerror("Configuration Error", str(e))
            return

        if self.worker_thread is not None and self.worker_thread.is_alive():
            messagebox.showwarning("Busy", "Previous run is still shutting down. Please wait.")
            return
        self.set_ui_state(running=True)
        self._stop_event.clear()
        self.is_running = True   # handed to the worker; worker owns it from here
        self._consecutive_invalid = 0

        # Clear plot data
        for L in (self.plot_t, self.plot_temp, self.plot_target,
                  self.plot_heater):
            L.clear()
        self.line_target.set_data([], [])
        self.line_temp.set_data([], [])
        self.line_heater.set_data([], [])
        if self.band_patch is not None:
            try:
                self.band_patch.remove()
            except Exception:
                pass
            self.band_patch = None
        self._band_params = None
        self.xmin_var.set("0")
        self.canvas.draw_idle()
        self._temp_plot_dirty = False
        self._band_dirty = False

        # Drain queues from any previous run
        for q in (self.cmd_queue, self.gui_queue):
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break

        self.pause_button.config(text="Pause")
        self.start_time = time.time()

        # Open CSV files (main log + per-setpoint summary)
        os.makedirs(self.save_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.data_filepath = os.path.join(self.save_dir,
                                          f"TStepAdv_{stamp}.csv")
        self.data_file = open(self.data_filepath, "w", newline="")
        self.csv_writer = csv.writer(self.data_file)
        self.csv_writer.writerow(
            ["Timestamp", "Elapsed_s", "Target_K", "Temperature_K",
             "Resistance_Ohm", "Heater_pct", "Ramp_rate_K_min", "Phase"])
        self.data_file.flush()

        self.summary_filepath = os.path.join(
            self.save_dir, f"TStepAdv_{stamp}_summary.csv")
        self.summary_file = open(self.summary_filepath, "w", newline="")
        self.summary_writer = csv.writer(self.summary_file)
        self.summary_writer.writerow(
            ["Setpoint_K", "Ramp_rate_K_min", "Approach_mode", "Start_time",
             "End_time", "Stabilization_s", "Outcome"])
        self.summary_file.flush()

        self.log(f"Logging data to: {self.data_filepath}")
        self.log(f"Step summary to: {self.summary_filepath}")

        self.worker_thread = threading.Thread(
            target=self._hardware_worker_loop, daemon=True)
        self.worker_thread.start()
        self.root.after(50, self._process_gui_queue)

    def stop_sequence(self, reason=""):
        if not self.is_running:
            return
        self.log(f"STOP requested: {reason or 'user'}")
        stop_ev = getattr(self, "_stop_event", None)
        if stop_ev is not None:
            stop_ev.set()
        # The worker is the only writer of is_running; it flips it False
        # in its ("stop",) handler and again in its finally block.
        self.cmd_queue.put(("stop",))
        self._update_status_ui("STOPPING…", self.CLR_ACCENT_RED)

    def _validate_and_get_params(self):
        p = {
            "tol": float(self.entries["tol"]["entry"].get()),
            "soak": float(self.entries["soak"]["entry"].get()),
            "drift": float(self.entries["drift"]["entry"].get()),
            "delay": float(self.entries["delay"]["entry"].get()),
            "app_band": float(self.entries["app_band"]["entry"].get()),
            "app_rate": float(self.entries["app_rate"]["entry"].get()),
            "stab_timeout": float(self.entries["stab_timeout"]["entry"].get()),
            "step_factor": float(self.entries["step_factor"]["entry"].get()),
            "first_factor": float(self.entries["first_factor"]["entry"].get()),
            "min_rate": float(self.entries["min_rate"]["entry"].get()),
            "max_rate": float(self.entries["max_rate"]["entry"].get()),
            "rate": float(self.entries["rate"]["entry"].get()),
            "max_temp": float(self.entries["max_temp"]["entry"].get()),
            "heater_range": self.heater_range_var.get().split()[0],
            "input": self.input_var.get(),
            "ls_visa": self._selected_address(),
            "adaptive": self.ramp_mode_var.get() == "adaptive",
            "auto_pid": self.var_auto_pid.get(),
            "approach_side": self.APPROACH_MODES.get(
                self.approach_var.get(), None),
        }
        p["ramp_caps"], p["ramp_default_cap"] = \
            parse_ramp_table(self.ramp_table_var.get())

        numeric_keys = (
            "tol", "soak", "drift", "delay", "app_band", "app_rate",
            "stab_timeout", "step_factor", "first_factor",
            "min_rate", "max_rate", "rate", "max_temp",
        )
        for k in numeric_keys:
            if not math.isfinite(p[k]):
                raise ValueError(f"Parameter '{k}' must be a finite number.")
        if not p["ls_visa"]:
            raise ValueError("Please select a VISA address.")
        if p["tol"] <= 0:
            raise ValueError("Tolerance must be positive.")
        if p["soak"] <= 0:
            raise ValueError("Stability window must be positive.")
        if p["drift"] <= 0:
            raise ValueError("Drift limit must be positive.")
        if p["delay"] <= 0:
            raise ValueError("Poll delay must be positive.")
        if p["app_band"] <= p["tol"]:
            raise ValueError("Approach band should be larger than Tolerance.")
        if not (Lakeshore_Backend.RAMP_MIN <= p["app_rate"]
                <= Lakeshore_Backend.RAMP_MAX):
            raise ValueError("Approach rate must be 0.1-100 K/min on a Model 340.")
        if p["stab_timeout"] < 0:
            raise ValueError("Timeout must be >= 0 (0 disables).")
        if p["step_factor"] <= 0:
            raise ValueError("Step factor must be positive.")
        if not (0 < p["first_factor"] <= 1):
            raise ValueError("First-step factor must be in (0, 1].")
        if (p["min_rate"] < Lakeshore_Backend.RAMP_MIN
                or p["max_rate"] < p["min_rate"]
                or p["max_rate"] > Lakeshore_Backend.RAMP_MAX):
            raise ValueError("Need 0.1 <= Min Rate <= Max Rate <= 100 K/min "
                             "on a Model 340.")
        if not (Lakeshore_Backend.RAMP_MIN <= p["rate"]
                <= Lakeshore_Backend.RAMP_MAX):
            raise ValueError("Fixed rate must be 0.1-100 K/min on a Model 340.")
        if p["heater_range"] == "0":
            raise ValueError("Heater range 0 (off) cannot start a sequence.")
        if not (0 < p["max_temp"] <= Lakeshore_Backend.HARD_TEMP_LIMIT_K):
            raise ValueError(
                f"Max Temp must be in (0, "
                f"{Lakeshore_Backend.HARD_TEMP_LIMIT_K:g}] K.")
        return p

    def set_ui_state(self, running: bool):
        state = "disabled" if running else "normal"
        self.start_button.config(state=state)
        self.stop_button.config(state="normal" if running else "disabled")
        self.pause_button.config(state="normal" if running else "disabled")
        self.skip_button.config(state="normal" if running else "disabled")
        if not running:
            self.pause_button.config(text="Pause")

        for w in self.entries.values():
            entry = w["entry"]
            if running:
                if w.get("lock") is not None:
                    entry.config(state="disabled" if w.get("locked") else "normal")
                else:
                    entry.config(state="normal")
            else:
                entry.config(state="disabled" if w.get("locked") else "normal")
            if w.get("lock") is not None:
                w["lock"].config(state="normal")  # locks stay clickable mid-run

        # Sequence builder: dynamic add/remove stays enabled during a run
        self.entry_manual.config(state="normal")
        self.listbox.config(state="normal")
        self.btn_generate_steps.config(state=state)
        self.entry_start.config(state=state)
        self.entry_end.config(state=state)
        self.entry_step.config(state=state)
        self.sort_cb.config(state=("disabled" if running else "readonly"))
        self.lbl_seq_hint.config(
            text="Sequence is live: you may Add/Remove upcoming steps."
            if running else "")

        self.approach_cb.config(state=("disabled" if running else "readonly"))
        # Ramp mode is only read at Start — lock the radios during a run
        self.rb_adaptive.config(state=state)
        self.rb_fixed.config(state=state)
        self._on_ramp_mode_changed()  # re-grey the inactive rate source
        self.ramp_table_entry.config(state="normal")  # live-updatable
        self.ls_cb.config(state=state if state == "normal" else "readonly")
        self.input_cb.config(state="disabled" if running else "readonly")
        self.identify_btn.config(state=state)
        self.btn_proceed.config(state="disabled")

    # ------------------------------------------------------------
    # GUI queue processing (FRZ-3/4) + throttled redraw (FRZ-1/2)
    # ------------------------------------------------------------
    def _mark_plot_dirty(self):
        self._temp_plot_dirty = True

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
                elif t == "temp_display":
                    self.lbl_current_temp.config(text=f"{m['value']:.3f} K")
                elif t == "temp_point":
                    self.plot_t.append(m["t"])
                    self.plot_temp.append(m["temp"])
                    self.plot_target.append(m["target"])
                    self.plot_heater.append(m["heater"])
                    self._temp_plot_dirty = True
                elif t == "new_setpoint":
                    self._band_params = (m["target"], m["tol"])
                    self._band_dirty = True
                    self._temp_plot_dirty = True
                elif t == "handshake_ready":
                    self.btn_proceed.config(state="normal")
                    self._beep()
                elif t == "pid_read_result":
                    p, i, d = m["values"]
                    for e, v in ((self.pid_p_entry, p), (self.pid_i_entry, i),
                                 (self.pid_d_entry, d)):
                        e.delete(0, "end")
                        e.insert(0, str(v))
                    self.pid_preset_var.set("Custom")
                elif t == "pause_state":
                    self.pause_button.config(
                        text="Resume" if m["paused"] else "Pause")
                elif t == "sequence_complete":
                    messagebox.showinfo("Sequence Complete",
                                        "All setpoints processed.")
                elif t == "worker_done":
                    self.set_ui_state(running=False)
                    if not m.get("heater_confirmed", True):
                        self._update_status_ui(
                            "HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT",
                            self.CLR_ACCENT_RED)
                        self._beep()
                    elif m.get("had_error") or m.get("aborted"):
                        pass  # Preserve SAFETY ABORT / OVERTEMP / ERROR banner
                    elif m.get("completed"):
                        self._update_status_ui("COMPLETE", self.CLR_ACCENT_GREEN)
                        messagebox.showinfo("Sequence Complete",
                                            "All setpoints processed.")
                    else:
                        self._update_status_ui("IDLE", self.CLR_HEADER)
                    return  # worker gone; stop polling
        except queue.Empty:
            pass
        if self.worker_thread and self.worker_thread.is_alive():
            self.root.after(50, self._process_gui_queue)
        elif not self.gui_queue.empty():
            self.root.after(50, self._process_gui_queue)

    def _decimate_display_series(self):
        """FRZ-2: bound displayed series (display only; CSV keeps all data)."""
        if len(self.plot_t) > self.MAX_PLOT_POINTS:
            self.plot_t[:] = self.plot_t[::2]
            self.plot_temp[:] = self.plot_temp[::2]
            self.plot_target[:] = self.plot_target[::2]
            self.plot_heater[:] = self.plot_heater[::2]

    def _redraw_tick(self):
        """FRZ-1: single periodic redraw; all plot mutation happens here."""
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
                    target, tol = self._band_params
                    self.band_patch = self.ax_temp.axhspan(
                        target - tol, target + tol,
                        color=self.CLR_ACCENT_GREEN, alpha=0.15, zorder=0)
            if self._temp_plot_dirty:
                self._temp_plot_dirty = False
                self._decimate_display_series()
                t = self.plot_t
                self.line_target.set_data(t, self.plot_target)
                self.line_temp.set_data(t, self.plot_temp)
                self.line_heater.set_data(t, self.plot_heater)
                if t:
                    try:
                        x_min = max(0.0, float(self.xmin_var.get()))
                    except (ValueError, tk.TclError):
                        x_min = 0.0
                    x_max = t[-1]
                    if x_min >= x_max:
                        x_min = max(0.0, x_max - 60)
                    vis = [k for k, tv in enumerate(t) if tv >= x_min]

                    def _ylim_from(*series_list):
                        vals = [s[k] for s in series_list for k in vis]
                        if not vals:
                            return None
                        lo, hi = min(vals), max(vals)
                        pad = max((hi - lo) * 0.05, 0.05)
                        return lo - pad, hi + pad

                    margin = max((x_max - x_min) * 0.02, 1)
                    for ax in (self.ax_temp, self.ax_heater):
                        ax.set_xlim(x_min, x_max + margin)
                    yl = _ylim_from(self.plot_temp, self.plot_target)
                    if yl:
                        self.ax_temp.set_ylim(*yl)
                    yl = _ylim_from(self.plot_heater)
                    if yl:
                        self.ax_heater.set_ylim(*yl)
                self.canvas.draw_idle()
        except Exception as e:
            # A plotting hiccup must never kill the redraw loop overnight.
            print(f"redraw warning: {e}")
        finally:
            self.root.after(self.REDRAW_MS, self._redraw_tick)

    # ============================================================
    # WORKER THREAD
    # ============================================================
    def _wait_poll_delay(self, delay):
        ev = getattr(self, "_stop_event", None)
        if ev is not None:
            ev.wait(delay)
        else:
            time.sleep(delay)

    def _put_gui_msg(self, msg_type, **kw):
        kw["type"] = msg_type
        self.gui_queue.put(kw)

    def _process_cmd_queue(self):
        """Drain the command queue. Returns "stop", "skip", "proceed" or
        None. Heater/PID/params/pause commands are handled inline."""
        action = None
        try:
            while True:
                cmd = self.cmd_queue.get_nowait()
                kind = cmd[0]
                if kind == "stop":
                    self._put_gui_msg("log", text="Stop received by worker.")
                    self.is_running = False
                    return "stop"
                elif kind == "skip":
                    action = "skip"
                elif kind == "proceed":
                    action = action or "proceed"
                elif kind == "pause":
                    if not self._paused:
                        try:
                            temp_now = self.backend.get_temperature(
                                self.params["input"])
                            self.backend.hold_setpoint(temp_now)
                            self._put_gui_msg(
                                "log",
                                text=f"Hardware paused: RAMP 1,0,0; setpoint "
                                     f"pinned to {temp_now:.3f} K.")
                        except Exception as e:
                            self._put_gui_msg(
                                "log",
                                text=f"WARN: Pause hardware hold failed: {e}")
                    self._paused = True
                    self._put_gui_msg("pause_state", paused=True)
                elif kind == "resume":
                    was_paused = self._paused
                    self._paused = False
                    if was_paused and self._active_setpoint is not None:
                        try:
                            if self._phase in ("PRE_RAMP", "FINAL_APPROACH") and self._current_rate:
                                actual_rate = self.backend.resume_ramp(
                                    self._active_setpoint, self._current_rate)
                                self._current_rate = actual_rate
                                self._put_gui_msg(
                                    "log",
                                    text=f"Hardware ramp resumed: "
                                         f"{actual_rate:g} K/min -> "
                                         f"{self._active_setpoint:.3f} K.")
                            elif self._phase == "WAITING":
                                self.backend.set_setpoint(self._active_setpoint)
                                self._put_gui_msg(
                                    "log",
                                    text=f"Setpoint restored to "
                                         f"{self._active_setpoint:.3f} K.")
                        except Exception as e:
                            self._put_gui_msg(
                                "log",
                                text=f"WARN: Resume hardware ramp failed: {e}")
                    self._put_gui_msg("pause_state", paused=False)
                elif kind == "heater":
                    try:
                        new_code = self.backend.range_code(cmd[1])
                        if self.climit and new_code > self.climit["max_range"]:
                            raise ValueError(
                                f"range {new_code} exceeds CLIMIT max range "
                                f"{self.climit['max_range']}")
                        self.backend.set_heater_range(new_code)
                        self.params["heater_range"] = str(new_code)
                        self._put_gui_msg("log",
                                          text=f"Heater range set: RANGE "
                                               f"{new_code} (verified)")
                    except Exception as e:
                        self._put_gui_msg("log",
                                          text=f"Heater update failed: {e}")
                elif kind == "pid_send":
                    p, i, d = cmd[1]
                    try:
                        self.backend.set_pid(1, p, i, d)
                        self._put_gui_msg("log",
                                          text=f"PID set: P={p}, I={i}, D={d}")
                    except Exception as e:
                        self._put_gui_msg("log", text=f"PID send failed: {e}")
                elif kind == "pid_read":
                    try:
                        vals = self.backend.get_pid(1)
                        self._put_gui_msg("pid_read_result", values=vals)
                    except Exception as e:
                        self._put_gui_msg("log", text=f"PID read failed: {e}")
                elif kind == "params":
                    updates = cmd[1]
                    self.params.update(updates)
                    shown = {k: v for k, v in updates.items()
                             if k not in ("ramp_caps",)}
                    self._put_gui_msg("log", text=f"Params applied: {shown}")
                    # Never override the slow final approach (REL-2)
                    if "rate" in updates and not self.params["adaptive"]:
                        if self._phase == "FINAL_APPROACH":
                            self._put_gui_msg(
                                "log",
                                text="Ramp rate stored; slow final approach "
                                     "active — applies from next ramp stage.")
                        else:
                            try:
                                temp_now = self.backend.get_temperature(
                                    self.params["input"])
                                tgt = self._current_target
                                new_rate, cap_msg = capped_rate(
                                    updates["rate"], temp_now,
                                    tgt if tgt is not None else temp_now,
                                    self.params, "Live")
                                if cap_msg:
                                    self._put_gui_msg("log", text=cap_msg)
                                new_rate, lim_msg = \
                                    self.backend.clamp_rate(new_rate)
                                if lim_msg:
                                    self._put_gui_msg("log", text=f"Live {lim_msg}")
                                self._current_rate = new_rate
                                if self._paused:
                                    self._put_gui_msg(
                                        "log",
                                        text=f"Ramp rate stored ({new_rate} K/min); "
                                             "will apply on Resume.")
                                else:
                                    self.backend.set_ramp_rate(new_rate)
                                    self._put_gui_msg(
                                        "log",
                                        text=f"Ramp rate -> {new_rate} K/min")
                            except Exception as e:
                                self._put_gui_msg(
                                    "log", text=f"Ramp rate update failed: {e}")
        except queue.Empty:
            pass
        return action

    def _read_temp_point(self, target):
        """Read Lakeshore, check hard + soft temperature limits, write the
        CSV row (with ramp rate + phase), queue plot/display messages.

        Returns the temperature, or None when RDGST? flags the reading
        (invalid/old/over-range): such a sample is logged and plotted but
        must not drive the pre-target test or the stability window."""
        temp, resistance, htr, rd_status = self.backend.get_status(
            self.params["input"])

        # Heater error register (HTRST?): logged once on change, no dialog.
        code, text = self.backend.get_heater_status()
        if code != self._last_htr_error:
            self._last_htr_error = code
            if code != 0:
                self._put_gui_msg(
                    "log", text=f"HEATER ERROR HTRST? {code:02d}: {text}")
                self._put_gui_msg(
                    "status",
                    text=f"HEATER ERROR {code:02d}: {text} (see console)",
                    color=self.CLR_ACCENT_RED)
                self._put_gui_msg("beep")
            else:
                self._put_gui_msg("log", text="Heater error cleared (HTRST? 00).")

        if (not math.isfinite(temp)) or self.backend.check_overtemp(temp):
            self.backend.stop_ramp()
            self._put_gui_msg(
                "log",
                text=f"!!! KILL SWITCH: {temp} K invalid or >= "
                     f"{Lakeshore_Backend.HARD_TEMP_LIMIT_K:g} K. "
                     f"Heater OFF. Aborting.")
            self._put_gui_msg("status", text="OVERTEMP / INVALID ABORT",
                              color=self.CLR_ACCENT_RED)
            self.is_running = False
            raise RuntimeError("Hard overtemperature or non-finite reading limit reached.")
        if (not math.isfinite(self.params["max_temp"])) or temp >= self.params["max_temp"]:
            raise SoftLimitAbort(
                f"Soft Max Temp limit reached: {temp:.2f} K >= "
                f"{self.params['max_temp']:g} K.")
        elapsed = time.time() - self.start_time
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        phase = "PAUSED" if self._paused else (self._phase or "")
        try:
            self.csv_writer.writerow(
                [now_str, f"{elapsed:.2f}", f"{target:.4f}", f"{temp:.4f}",
                 f"{resistance:.6g}", f"{htr:.2f}",
                 f"{self._current_rate:.3f}", phase])
            self.data_file.flush()
        except Exception as e:
            self._put_gui_msg("log", text=f"WARN: data write failed: {e}")
        self._put_gui_msg("temp_point", t=elapsed, temp=temp, target=target,
                          heater=htr)
        self._put_gui_msg("temp_display", value=temp)
        if rd_status:
            self._consecutive_invalid = getattr(self, "_consecutive_invalid", 0) + 1
            self._put_gui_msg(
                "log",
                text=f"T:{temp:.3f} K   [RDGST {rd_status}] - sample not "
                     f"used for stability ({self._consecutive_invalid} in a row)")
            # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
            # it does not make sense for our setups. A sensor or controller can give bad
            # readings for a while and then recover, and a stop throws away a good run.
            # Bad readings are only logged and flagged. While they last the software
            # cutoff cannot see the temperature, so check the heater if this is logged.
            return None
        self._consecutive_invalid = 0
        return temp

    def _apply_dynamic_pid(self, target):
        if not self.params["auto_pid"]:
            return
        p, i, d = self.PID_ULTRA if target < 100.0 else self.PID_MEDIUM
        try:
            self.backend.set_pid(1, p, i, d)
            self._put_gui_msg("log",
                              text=f"Dynamic PID @ {target} K: "
                                   f"P={p}, I={i}, D={d}")
        except Exception as e:
            self._put_gui_msg("log", text=f"Dynamic PID failed: {e}")

    def _choose_pre_target(self, temp, target):
        """Pre-target selection (STB-1 + optional one-side approach).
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
            # ramp always comes from that side.
            return target + sign * p["app_band"]
        if abs(delta) > p["app_band"]:
            return target - math.copysign(p["app_band"], delta)
        return None

    def _ramp_and_stabilize(self, target, ramp_rate):
        """Two-stage approach (STB-1) + rolling-window stability (STB-2)
        + timeout (STB-3) + pause/skip support.

        Returns (outcome, elapsed_s); outcome in
        "stable" | "timeout" | "skipped" | "stopped".
        Raises on kill switch / soft limit / persistent VISA failure.
        """
        p = self.params
        self._current_rate = ramp_rate
        self._current_target = target
        # Wait for a good reading however long it takes; only Stop ends the wait
        # (no stop on repeated bad readings, see the note in _read_temp_point).
        while True:
            temp = self._read_temp_point(target)
            if temp is not None:
                break
            if not self.is_running or self._stop_event.is_set():
                return "stopped", 0.0
            self._wait_poll_delay(p["delay"])
        pre_target = self._choose_pre_target(temp, target)
        # Low-T safety envelope applies to the approach rate too
        app_rate, app_msg = capped_rate(p["app_rate"], temp, target, p,
                                        "Approach")
        if app_msg:
            self._put_gui_msg("log", text=app_msg)
        # CLIMIT setpoint limit applies to the pre-target as well
        # ('from above' places it above the setpoint).
        if pre_target is not None and pre_target > self.climit["sp_limit"]:
            raise ValueError(
                f"Pre-target {pre_target:.2f} K is above the 340's setpoint "
                f"limit of {self.climit['sp_limit']:g} K (CLIMIT).")

        # Each stage pins the setpoint to the present temperature before
        # enabling the ramp (a 340 ramps from the current setpoint).
        if pre_target is not None:
            self._phase = "PRE_RAMP"
            self._active_setpoint = pre_target
            ramp_rate, lim_msg = self.backend.clamp_rate(ramp_rate)
            if lim_msg:
                self._put_gui_msg("log", text=f"Stage 1 {lim_msg}")
            self._current_rate = ramp_rate
            temp = whole(
                self.backend.lakeshore,
                lambda t_now: self.backend.configure_ramp(
                    pre_target, ramp_rate, p["heater_range"], t_now),
                temp, lambda: self.backend.get_status(p["input"])[0])
            self._put_gui_msg(
                "log",
                text=f"Stage 1: setpoint pinned to {temp:.3f} K, ramp "
                     f"({ramp_rate:g} K/min) to pre-target "
                     f"{pre_target:.2f} K ({p['app_band']:g} K short of "
                     f"{target} K).")
            self._put_gui_msg(
                "status",
                text=f"RAMPING TO {target} K (pre: {pre_target:.1f} K)",
                color=self.CLR_ACCENT_RED)
        else:
            self._phase = "FINAL_APPROACH"
            self._active_setpoint = target
            app_rate, lim_msg = self.backend.clamp_rate(app_rate)
            if lim_msg:
                self._put_gui_msg("log", text=f"Approach {lim_msg}")
            self._current_rate = app_rate
            temp = whole(
                self.backend.lakeshore,
                lambda t_now: self.backend.configure_ramp(
                    target, app_rate, p["heater_range"], t_now),
                temp, lambda: self.backend.get_status(p["input"])[0])
            self._put_gui_msg(
                "log",
                text=f"Already within approach band — setpoint pinned to "
                     f"{temp:.3f} K, slow approach ({app_rate:g} K/min) "
                     f"to {target} K.")
            self._put_gui_msg("status", text=f"APPROACHING {target} K",
                              color=self.CLR_STABLE_WAIT)

        # Direction of travel toward the pre-target (may differ from the
        # overall direction when approach_side forces an overshoot).
        pre_heating = (pre_target is not None) and (pre_target > temp)

        window = deque()          # (time, temp) rolling stability window
        step_start = time.time()
        paused_s = 0.0            # pause time excluded from the timeout
        last_status = 0.0

        try:
            while self.is_running:
                action = self._process_cmd_queue()
                if action == "stop":
                    return "stopped", time.time() - step_start
                if action == "skip":
                    return "skipped", time.time() - step_start

                temp = self._read_temp_point(target)
                now = time.time()

                if temp is None:
                    # RDGST? flagged the sample: neither pre-target test
                    # nor stability window may use it.  Trim the window
                    # by time only and poll again.
                    while window and (now - window[0][0]) > p["soak"]:
                        window.popleft()
                    self._wait_poll_delay(p["delay"])
                    continue

                if self._paused:
                    # Hold at the current setpoint: keep polling/logging,
                    # but suspend the stability window and timeout clock.
                    paused_s += p["delay"]
                    window.clear()
                    self._put_gui_msg(
                        "status",
                        text=f"PAUSED (holding, target {target} K)",
                        color=self.CLR_ACCENT_GOLD)
                    self._wait_poll_delay(p["delay"])
                    continue

                if self._phase == "PRE_RAMP":
                    reached = (temp >= pre_target - p["tol"]) if pre_heating \
                        else (temp <= pre_target + p["tol"])
                    if reached:
                        # Stage 2: hand over to the slow final approach.
                        # Re-check the cap at the handover temperature.
                        app_rate, app_msg = capped_rate(
                            p["app_rate"], temp, target, p, "Approach")
                        if app_msg:
                            self._put_gui_msg("log", text=app_msg)
                        app_rate, lim_msg = self.backend.clamp_rate(app_rate)
                        if lim_msg:
                            self._put_gui_msg("log", text=f"Approach {lim_msg}")
                        self._phase = "FINAL_APPROACH"
                        self._current_rate = app_rate
                        self._active_setpoint = target
                        # Setpoint is already at the pre-target (within
                        # tolerance of the reading): no pin needed here.
                        self.backend.set_ramp_rate(app_rate)
                        time.sleep(0.1)
                        self.backend.set_setpoint(target)
                        window.clear()
                        self._put_gui_msg(
                            "log",
                            text=f"Pre-target reached ({temp:.3f} K). "
                                 f"Stage 2: slow approach "
                                 f"({app_rate:g} K/min) to {target} K.")
                        self._put_gui_msg("status",
                                          text=f"APPROACHING {target} K",
                                          color=self.CLR_STABLE_WAIT)
                else:
                    # FINAL_APPROACH: rolling-window criterion (STB-2)
                    window.append((now, temp))
                    while window and (now - window[0][0]) > p["soak"]:
                        window.popleft()
                    ok, max_dev, drift = window_check(
                        window, target, p["tol"], p["soak"], p["drift"])
                    if ok:
                        self._put_gui_msg(
                            "log",
                            text=f"STABLE at {target} K: max dev "
                                 f"{max_dev:.3f} K, drift {drift:+.3f} K/min "
                                 f"over last {p['soak']:.0f} s.")
                        return "stable", time.time() - step_start
                    if now - last_status > 3.0:
                        last_status = now
                        if max_dev is not None:
                            self._put_gui_msg(
                                "status",
                                text=f"STABILIZING {target} K | "
                                     f"Δmax={max_dev:.3f} K | "
                                     f"drift={drift:+.3f} K/min",
                                color=self.CLR_STABLE_WAIT)

                # STB-3: overnight-safety timeout (pause time excluded)
                if p["stab_timeout"] > 0 and \
                        (now - step_start - paused_s) > p["stab_timeout"] * 60.0:
                    return "timeout", time.time() - step_start

                self._wait_poll_delay(p["delay"])
        finally:
            self._phase = ""
        return "stopped", time.time() - step_start

    def _wait_for_proceed(self, target):
        """Hold at the stable setpoint, keep logging, until Proceed /
        Skip / Stop. Returns "proceed" or "stopped"."""
        self._phase = "WAITING"
        self._active_setpoint = target
        try:
            while self.is_running:
                action = self._process_cmd_queue()
                if action == "stop":
                    return "stopped"
                if action in ("proceed", "skip"):
                    return "proceed"
                self._read_temp_point(target)
                self._wait_poll_delay(self.params["delay"])
            return "stopped"
        finally:
            self._phase = ""

    def _hardware_worker_loop(self):
        had_error = False
        aborted = False
        completed = False
        try:
            self._put_gui_msg("log", text="Connecting to Lakeshore...")
            idn = self.backend.connect(self.params["ls_visa"])
            # LINK-RETRY-1: from here on a lost link is waited for until Stop.
            if getattr(self.backend, 'lakeshore', None) is not None:
                self.backend.lakeshore = arm_link(
                    self.backend.lakeshore, "Lake Shore 340", lambda: not self.is_running, True,
                    lambda text: self._put_gui_msg("log", text=text),
                    address=self.params["ls_visa"])
            self._put_gui_msg("log", text=f"Connected: {idn}")
            if not self.backend.is_model_340():
                raise RuntimeError(
                    f"'{idn}' is not a Lake Shore Model 340. Refusing to send "
                    "340-only commands (CSET, RANGE n) to it.")

            # --- Model 340 loop setup: CSET / CMODE / CLIMIT? (verified) ---
            inp = self.params["input"]
            cset, cmode, limits = self.backend.prepare_loop(inp)
            self.climit = limits
            cur = self.backend.MAX_CURRENT_CODES.get(
                limits["max_current"], f"code {limits['max_current']}")
            self._put_gui_msg(
                "log",
                text=f"Loop 1 enabled on input {cset['input']} (kelvin), "
                     f"Manual PID (CMODE {cmode}). CLIMIT: setpoint <= "
                     f"{limits['sp_limit']:g} K, max current {cur}, "
                     f"max range {limits['max_range']}.")
            if self.params["max_temp"] > limits["sp_limit"]:
                self._put_gui_msg(
                    "log",
                    text=f"NOTE: Max Temp {self.params['max_temp']:g} K is "
                         f"above the 340's CLIMIT setpoint limit "
                         f"{limits['sp_limit']:g} K; the instrument limit "
                         "wins for setpoints.")
            with self.setpoint_lock:
                planned = list(self.setpoint_floats)
            band = self.params["app_band"] \
                if self.params["approach_side"] == "above" else 0.0
            too_hot = [t for t in planned if t + band > limits["sp_limit"]]
            if too_hot:
                raise ValueError(
                    f"Setpoint(s) {too_hot} K"
                    f"{' (+ from-above band)' if band else ''} are above the "
                    f"340's setpoint limit of {limits['sp_limit']:g} K "
                    "(CLIMIT). Remove them or raise the limit in the Direct "
                    "Control module first.")
            wanted_range = self.backend.range_code(self.params["heater_range"])
            if wanted_range > limits["max_range"]:
                raise ValueError(
                    f"Heater range {wanted_range} exceeds the 340's max range "
                    f"{limits['max_range']} (CLIMIT). Lower it or raise the limit.")
            code, text = self.backend.get_heater_status()
            self._last_htr_error = code
            if code != 0:
                raise RuntimeError(
                    f"Heater error HTRST? {code:02d}: {text}. "
                    "Fix the heater circuit before ramping.")

            if self.params["approach_side"]:
                self._put_gui_msg(
                    "log",
                    text=f"Approach mode: always from "
                         f"{self.params['approach_side']} (hysteresis-safe).")

            step_index = 0
            first_step = True
            while self.is_running:
                with self.setpoint_lock:
                    total = len(self.setpoint_floats)
                    if step_index >= total:
                        break
                    target = self.setpoint_floats[step_index]
                    self.current_step_index = step_index

                self._put_gui_msg(
                    "log",
                    text=f"--- Sequence Step {step_index+1}/{total}: "
                         f"Target {target} K ---")
                self._put_gui_msg("new_setpoint", target=target,
                                  tol=self.params["tol"])

                # Steps added live are checked here against the CLIMIT
                # setpoint limit read at start.
                if target > self.climit["sp_limit"]:
                    raise ValueError(
                        f"Step target {target} K is above the 340's setpoint "
                        f"limit of {self.climit['sp_limit']:g} K (CLIMIT).")

                # Adaptive (or manual) ramp rate for this step
                temp_now = self.backend.get_temperature(inp)
                if self.params["adaptive"]:
                    rate, reason = compute_ramp_rate(
                        temp_now, target, self.params, first_step)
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

                self._apply_dynamic_pid(target)

                t_start = datetime.now()
                outcome, elapsed = self._ramp_and_stabilize(target, rate)
                self._write_summary_row(target, rate, t_start,
                                        elapsed, outcome)

                if outcome == "stopped" or not self.is_running:
                    break
                if outcome == "skipped":
                    self._put_gui_msg(
                        "log", text=f"Step {target} K skipped by user.")
                    step_index += 1
                    first_step = False
                    continue
                if outcome == "timeout":
                    self._put_gui_msg(
                        "log",
                        text=f"⚠️⚠️ STABILIZATION TIMEOUT at {target} K after "
                             f"{elapsed/60.0:.1f} min — check this point! "
                             f"Waiting for Proceed anyway.")
                    self._put_gui_msg(
                        "status",
                        text=f"TIMEOUT AT {target} K | AWAITING MEASUREMENT",
                        color=self.CLR_ACCENT_RED)
                else:
                    self._put_gui_msg(
                        "log",
                        text=f"Stabilized at {target} K in "
                             f"{elapsed/60.0:.1f} min. "
                             f"Ready for external measurement.")
                    self._put_gui_msg(
                        "status",
                        text=f"STABLE AT {target} K | AWAITING MEASUREMENT",
                        color=self.CLR_ACCENT_GREEN)
                self._put_gui_msg("handshake_ready")

                if self._wait_for_proceed(target) == "stopped":
                    break
                step_index += 1
                first_step = False

            if self.is_running:
                completed = True
                self._put_gui_msg("log", text="Measurement Sequence Complete.")
                self._put_gui_msg("status", text="COMPLETE",
                                  color=self.CLR_ACCENT_GREEN)

        except LinkDown:
            pass                  # Stop during an outage
        except SoftLimitAbort as e:
            aborted = True
            self._put_gui_msg("log", text=f"SAFETY ABORT: {e} "
                                          f"Stopping ramp and turning heater off...")
            self._put_gui_msg("status", text="SAFETY ABORT (MAX TEMP)",
                              color=self.CLR_ACCENT_RED)
        except Exception as e:
            had_error = True
            self._put_gui_msg(
                "log",
                text=f"CRITICAL ERROR IN HARDWARE THREAD: {e}\n"
                     f"{traceback.format_exc()}")
            hint = explain_visa_error(e)
            if hint:
                self._put_gui_msg("log", text=f"HINT: {hint}")
            self._put_gui_msg("status",
                              text="ERROR: SEQUENCE STOPPED (see console)",
                              color=self.CLR_ACCENT_RED)
            self._put_gui_msg("beep")
        finally:
            # Crash-safe: always stop the ramp + heater, close files.
            heater_confirmed = False
            try:
                heater_confirmed = bool(self.backend.shutdown())
            except Exception as e:
                print(f"Lakeshore shutdown warning: {e}")
            if not heater_confirmed:
                self._put_gui_msg(
                    "log",
                    text="CRITICAL: HEATER OFF NOT CONFIRMED — CHECK LS340 FRONT PANEL!")
            self._close_data_files()
            self.is_running = False
            self._paused = False
            self._phase = ""
            self._current_target = None
            self._put_gui_msg(
                "worker_done",
                heater_confirmed=heater_confirmed,
                had_error=had_error,
                aborted=aborted,
                completed=completed,
            )

    def _write_summary_row(self, target, rate, t_start, elapsed, outcome):
        try:
            side = self.params["approach_side"] or "two-stage"
            self.summary_writer.writerow(
                [f"{target:.4f}", f"{rate:.3f}", side,
                 t_start.strftime("%Y-%m-%d %H:%M:%S"),
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 f"{elapsed:.1f}", outcome])
            self.summary_file.flush()
        except Exception as e:
            self._put_gui_msg("log", text=f"WARN: summary write failed: {e}")

    def _close_data_files(self):
        for attr, label in (("data_file", "Data"), ("summary_file", "Summary")):
            f = getattr(self, attr, None)
            if f:
                try:
                    f.flush()
                    f.close()
                    self._put_gui_msg("log", text=f"{label} file closed.")
                except Exception:
                    pass
                finally:
                    setattr(self, attr, None)

    # ------------------------------------------------------------
    # Shutdown / close
    # ------------------------------------------------------------
    def _atexit_shutdown(self):
        """Process-exit safety backstop: signal stop, join worker up to 12 s,
        then ALWAYS run backend.shutdown() so a live heater is never left ON."""
        stop_ev = getattr(self, "_stop_event", None)
        if stop_ev is not None:
            stop_ev.set()
        try:
            self.cmd_queue.put(("stop",))
        except Exception:
            pass
        self.is_running = False
        t = getattr(self, "worker_thread", None)
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=12.0)
        try:
            self.backend.shutdown()
        except Exception:
            pass

    def _on_closing(self):
        t = getattr(self, "worker_thread", None)
        if self.is_running or (t is not None and t.is_alive()):
            if messagebox.askyesno("Exit",
                                   "A sequence is active. Stop hardware "
                                   "and exit?"):
                self.stop_sequence("User closed application.")
                self._close_deadline = time.time() + 15.0
                self._poll_worker_exit_then_destroy()
        else:
            if not getattr(self.backend, "heater_off_confirmed", True):
                if getattr(self.backend, "lakeshore", None) is not None:
                    try:
                        self.backend.stop_ramp()
                    except Exception:
                        pass
                if not getattr(self.backend, "heater_off_confirmed", True):
                    if not messagebox.askyesno(
                        "HEATER OFF NOT CONFIRMED",
                        "Could NOT confirm the Lake Shore 340 heater is OFF!\n\n"
                        "Check the instrument front panel and turn the heater OFF manually.\n\n"
                        "Close the window anyway?",
                    ):
                        return
            self.root.destroy()

    def _poll_worker_exit_then_destroy(self):
        t = self.worker_thread
        if (t is not None and t.is_alive()
                and time.time() < self._close_deadline):
            self.root.after(200, self._poll_worker_exit_then_destroy)
            return
        if t is not None and t.is_alive():
            self.log("WARNING: worker did not exit within timeout; HEATER STATE UNKNOWN.")
            if not messagebox.askyesno(
                "HEATER STATE UNKNOWN",
                "The hardware worker did not finish shutting down within the timeout.\n\n"
                "Check the Lake Shore 340 front panel to verify the heater is OFF.\n\n"
                "Close the window anyway?",
            ):
                self._close_deadline = time.time() + 15.0
                self.root.after(200, self._poll_worker_exit_then_destroy)
                return
            try:
                self.backend.stop_ramp()
            except Exception:
                pass
        elif not getattr(self.backend, "heater_off_confirmed", True):
            if not messagebox.askyesno(
                "HEATER OFF NOT CONFIRMED",
                "Could NOT confirm the Lake Shore 340 heater is OFF!\n\n"
                "Check the instrument front panel and turn the heater OFF manually.\n\n"
                "Close the window anyway?",
            ):
                return
        self.root.destroy()


# ============================================================
# Entry point
# ============================================================
def main():
    if not PYVISA_AVAILABLE:
        root = tk.Tk()
        try:
            root.withdraw()
            messagebox.showerror(
                "Dependency Error",
                "PyVISA is not installed. Please run 'pip install pyvisa'.")
        finally:
            root.destroy()
        return
    root = tk.Tk()
    TempControlAdvancedGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
