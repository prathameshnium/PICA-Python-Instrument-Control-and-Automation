"""
Module: IV_K6221_K2182_GUI.py
Purpose: Non-Delta (separate GPIB) I-V Sweep GUI for Keithley 6221 + 2182/2182A.

v1.0 - Non-Delta separate-GPIB Keithley 6221 + 2182/2182A port.

Inherited sweep features: sweep types, verified logic, hardened run path
  * Sweep types: "Start → Stop (linear)" (the original behaviour, still
    the default), "0 to Max", "Loop (0 → Max → 0 → -Max → 0)" and
    "Custom List" (mA, with a worked example shown in the box). Same
    generator as the other PICA I-V sweep modules.
  * FIX: a Start Current of 0 mA was rejected as "All fields must be
    filled" because 0.0 is falsy; only the text fields are checked now.
  * Source range follows the largest |set-point| of the whole sweep, so a
    sweep from -5 mA to +1 mA asked for 5 mA on a 1 mA range. The range
    now follows the largest |set-point| of the whole sweep.
  * FIX: the step sign is taken from the direction (Start -> Stop), so a
    positive step with Start > Stop no longer yields an empty sweep.
  * Compliance is reported per point via STAT:MEAS:COND? bit B3 (value 8) and a
    resistance column (V / I) is written next to the raw readings.
  * One worker thread owns both instruments from connect to shutdown on
    every exit path (finished, Stop, error): Stop no longer calls into a
    VISA session the measurement thread is still using.
  * No modal dialog during or after a run: completion and errors go to the
    console, the title banner and a beep.
"""

# -------------------------------------------------------------------------------
# Name:         IV Sweep GUI for Keithley 6221 + 2182/2182A (Non-Delta, Separate GPIB)
# Purpose:      Provide a professional GUI for performing I-V sweeps using a
#               Keithley 6221 as a current source and a Keithley 2182
#               as a nanovoltmeter.
# Author:       Prathamesh Deshmukh
# Created:      04/10/2025
# Version:      3.0
# -------------------------------------------------------------------------------

# --- GUI and Plotting Packages ---
import tkinter as tk
from tkinter import Canvas
from tkinter import ttk, filedialog, messagebox, scrolledtext
import numpy as np
import os
import math
import time
import traceback
import csv
import threading
import queue
from datetime import datetime
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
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


# --- winsound for run-end alerts (stdlib, Windows only; optional) ---
try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

# --- Pillow for Logo Image ---
try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# --- Instrument Control Packages ---
try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False

import runpy
from multiprocessing import Process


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
    """
    Wrapper function to execute a script using runpy in its own directory.
    This becomes the target for the new, isolated process.
    """
    try:
        os.chdir(os.path.dirname(script_path))
        import sys
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")


def launch_plotter_utility():
    """Finds and launches the plotter utility script in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        # Go up 2 levels: k6221_2182 -> keithley -> pica
        plotter_path = os.path.join(
            script_dir,
            "..", "..", "utils", "PlotterUtil_GUI.py")
        if not os.path.exists(plotter_path):
            messagebox.showerror(
                "File Not Found",
                f"Plotter utility not found at expected path:\n{plotter_path}")
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        # Go up 2 levels: k6221_2182 -> keithley -> pica
        scanner_path = os.path.join(
            script_dir,
            "..", "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found",
                f"GPIB Scanner not found at expected path:\n{scanner_path}")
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
        scanner_path = os.path.join(script_dir, "..", "..", "utils", "VISA_Instrument_Scanner_GUI.py")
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
# SWEEP GENERATION  (pure functions; inlined so the module stays standalone.
# Self-contained sweep generator.)
# ===============================================================================

SWEEP_NEG_MAX_TO_MAX = "-Max to Max"
SWEEP_LINEAR = "Start → Stop (linear)"
SWEEP_ZERO_TO_MAX = "0 to Max"
SWEEP_LOOP = "Loop (0 → Max → 0 → -Max → 0)"
SWEEP_CUSTOM = "Custom List"
SWEEP_TYPES = (
    SWEEP_NEG_MAX_TO_MAX,
    SWEEP_LINEAR,
    SWEEP_ZERO_TO_MAX,
    SWEEP_LOOP,
    SWEEP_CUSTOM,
)


# -------------------------------------------------------------------------------
# --- KEITHLEY 6221 + 2182/2182A HELPERS (DIRECT SEPARATE-GPIB, NON-DELTA)   ---
# -------------------------------------------------------------------------------
# Verified against Untracked_Stuff/Manuals/Keithley_6221_Manual.pdf:
#   - Table 3-2 / Table 14-6: SOUR:CURR, SOUR:CURR:RANG, SOUR:CURR:RANG:AUTO,
#     SOUR:CURR:COMP (0.1 to 105 V), OUTP ON|OFF, SOUR:CLE:IMM.
#     NOTE: K6221 has NO SOUR:FUNC command (current-only source).
#   - Section 11-15 / Table 11-4: STAT:MEAS:COND? bit B3 (value 8) = Compliance
#     (error/status code +114).
# Verified against Untracked_Stuff/Manuals/Keithley_2182A_Manual.pdf (Table 14-7):
#   - :SENS:VOLT:CHAN1:LPAS[?] (analog filter, default OFF)
#   - :SENS:VOLT:CHAN1:DFIL[?] (digital filter, default ON)

K6221_MAX_CURRENT_A = 0.105        # +/-105 mA full scale
K6221_MIN_COMPLIANCE_V = 0.1       # 0.1 V minimum compliance
K6221_MAX_COMPLIANCE_V = 105.0     # 105 V maximum compliance
K6221_COMPLIANCE_BIT = 8           # STAT:MEAS:COND? bit B3 (Comp, status +114)
K6221_ADDRESS_HINT = "::13::"
K2182_ADDRESS_HINT = "::7::"
K2182_OVERFLOW = 9.9e37


def _ascii_safe(text) -> str:
    """Keep headers, CSV cells, and JSON metadata strictly ASCII."""
    return (
        str(text)
        .replace("\u2192", "->")
        .replace("\u00b5", "u")
        .replace("\u03a9", "Ohm")
        .replace("\u00b1", "+/-")
        .replace("\u0394", "d")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .encode("ascii", "replace")
        .decode("ascii")
    )


def validate_k6221_idn(idn: str) -> None:
    """Refuse to reset or source current unless *IDN? identifies a Keithley 6221."""
    up = str(idn or "").upper()
    if "6221" not in up:
        raise RuntimeError(
            f"'{idn}' is not a Keithley Model 6221 current source. "
            "Check that the VISA addresses are not swapped."
        )


def validate_k2182_idn(idn: str) -> None:
    """Accept both Keithley Model 2182 and Model 2182A nanovoltmeters."""
    up = str(idn or "").upper().replace(" ", "")
    if "2182" not in up:
        raise RuntimeError(
            f"'{idn}' is not a Keithley 2182/2182A nanovoltmeter. "
            "Check that the VISA addresses are not swapped."
        )


def validate_k6221_current(current_a: float, allow_zero: bool = False) -> None:
    """Validate Keithley 6221 DC current level in amps (+/-105 mA)."""
    val = float(current_a)
    if not math.isfinite(val) or abs(val) > K6221_MAX_CURRENT_A:
        raise ValueError(
            f"Source current must be within +/-{K6221_MAX_CURRENT_A:g} A "
            f"(+/-105 mA) for K6221, got {val:g} A."
        )
    if not allow_zero and val == 0.0:
        raise ValueError(
            f"Source current must be non-zero and within +/-{K6221_MAX_CURRENT_A:g} A "
            f"(+/-105 mA) for K6221."
        )


def validate_k6221_compliance(compliance_v: float) -> None:
    """Validate Keithley 6221 voltage compliance (0.1 to 105 V)."""
    val = float(compliance_v)
    if not math.isfinite(val) or not (K6221_MIN_COMPLIANCE_V <= val <= K6221_MAX_COMPLIANCE_V):
        raise ValueError(
            f"Compliance voltage must be {K6221_MIN_COMPLIANCE_V:g}-"
            f"{K6221_MAX_COMPLIANCE_V:g} V for K6221, got {val:g} V."
        )


def validate_k6221_params(current_ma: float, compliance_v: float) -> None:
    """Validate single-current GUI inputs (current in mA, compliance in V)."""
    validate_k6221_current(float(current_ma) * 1e-3, allow_zero=False)
    validate_k6221_compliance(float(compliance_v))


def ramp_k6221_current(k6221, start_a: float, target_a: float,
                       steps: int = 10, pause: float = 0.05) -> float:
    """Smoothly ramp K6221 DC current from start_a to target_a in steps."""
    s = float(start_a)
    t = float(target_a)
    validate_k6221_current(t, allow_zero=True)
    n = max(1, int(steps))
    if n <= 1 or s == t:
        k6221.write(f"SOUR:CURR {t:.6e}")
        return t
    for idx in range(1, n + 1):
        val = s + (t - s) * (idx / n)
        k6221.write(f"SOUR:CURR {val:.6e}")
        if pause > 0 and idx < n:
            time.sleep(pause)
    return t


def setup_k6221(k6221, compliance_v: float, current_range_a=None,
                initial_current_a: float = 0.0, log_fn=None) -> float:
    """Configure verified Keithley 6221 as a standalone DC current source.

    Uses SOUR:CURR:COMP (NOT SOUR:DELT:PROT), SOUR:CURR:RANG or AUTO,
    SOUR:CURR 0, OUTP ON (verified via OUTP? and SYST:ERR?), then ramps
    smoothly to initial_current_a.
    Does NOT send SOUR:FUNC CURR (not supported on K6221).
    """
    _log = log_fn if callable(log_fn) else None
    validate_k6221_compliance(compliance_v)
    validate_k6221_current(initial_current_a, allow_zero=True)
    k6221.timeout = 10000
    k6221.write("*RST")
    try:
        k6221.query("*OPC?")
    except Exception:
        if hasattr(k6221, "clear"):
            try:
                k6221.clear()
            except Exception:
                pass
        time.sleep(0.5)
    k6221.write("*CLS")
    if current_range_a is not None and abs(float(current_range_a)) > 0:
        rng = min(abs(float(current_range_a)), K6221_MAX_CURRENT_A)
        k6221.write(f"SOUR:CURR:RANG {rng:.6e}")
    else:
        k6221.write("SOUR:CURR:RANG:AUTO ON")
    # 0.1 to 105 V, *RST default 10 V: 6220/6221 Reference Manual, 622x-901-01
    # Rev. C, p. 3-17 (Table 3-2) and p. 14-8 (Table 14-6).
    k6221.write(f"SOUR:CURR:COMP {float(compliance_v):g}")
    k6221.write("SOUR:CURR 0")
    k6221.write("OUTP ON")
    # Confirm output actually turned ON (catches open interlock / error +402)
    try:
        outp_raw = str(k6221.query("OUTP?")).strip()
    except Exception as exc:
        raise RuntimeError(f"K6221 OUTP? readback failed after OUTP ON: {exc}") from exc
    outp_on = _parse_filter_bool(outp_raw)
    k6221_errs = []
    for _ in range(10):
        try:
            err = str(k6221.query("SYST:ERR?")).strip()
        except Exception:
            break
        if not err or err.startswith("0") or "no error" in err.lower():
            break
        k6221_errs.append(err)
        if _log is not None:
            _log(f"WARN: K6221 setup error queue: {err}")
    if outp_on is not True:
        err_detail = f" (SYST:ERR?: {'; '.join(k6221_errs)})" if k6221_errs else ""
        raise RuntimeError(
            f"Keithley 6221 output failed to turn ON (OUTP?={outp_raw!r}){err_detail}. "
            "Check the rear-panel interlock and front panel."
        )
    if float(initial_current_a) != 0.0:
        return ramp_k6221_current(k6221, 0.0, float(initial_current_a),
                                  steps=10, pause=0.05)
    return 0.0


def _drop_late_k6221_reply(k6221):
    """Device clear after a missed answer: it changes no setting (6221 manual,
    DCL) and no sweep or Delta runs in this program. The short timeout keeps a
    dead 6221 from holding up each point. Never raises."""
    old = None
    try:
        old, k6221.timeout = k6221.timeout, 1000
        k6221.clear()
        time.sleep(0.2)
    except Exception:
        pass
    finally:
        if old is not None:
            try:
                k6221.timeout = old
            except Exception:
                pass


def k6221_compliance_tripped(k6221):
    """Return True if K6221 Measurement Compliance bit B3 (value 8) is set in
    STAT:MEAS:COND? or STAT:MEAS:EVEN?, False if clear, or None if query failed."""
    if k6221 is None:
        return False
    try:
        cond = int(float(str(k6221.query("STAT:MEAS:COND?")).strip()))
    except Exception:
        _drop_late_k6221_reply(k6221)
        return None
    even = 0
    try:
        even = int(float(str(k6221.query("STAT:MEAS:EVEN?")).strip()))
    except Exception:
        _drop_late_k6221_reply(k6221)
        even = 0
    return bool((cond | even) & K6221_COMPLIANCE_BIT)


def shutdown_k6221(k6221, last_current_a: float = 0.0, close: bool = True):
    """Safely ramp K6221 current to 0, turn output off, clear, and optionally close.

    Never raises; returns a list of any warning strings encountered.
    """
    problems = []
    if k6221 is None:
        return problems
    if float(last_current_a) != 0.0:
        try:
            ramp_k6221_current(k6221, float(last_current_a), 0.0, steps=5, pause=0.02)
        except Exception as e:
            problems.append(f"K6221 ramp to 0 failed: {e}")
    for cmd in ("SOUR:CURR 0", "OUTP OFF", "SOUR:CLE:IMM"):
        try:
            k6221.write(cmd)
        except Exception as e:
            problems.append(f"K6221 {cmd} failed: {e}")
    if close:
        try:
            k6221.close()
        except Exception as e:
            problems.append(f"K6221 close failed: {e}")
    return problems


def _parse_filter_bool(raw):
    """Parse a SCPI boolean reply ('0'/'1'/'OFF'/'ON') -> False/True/None."""
    text = str(raw if raw is not None else "").strip().upper()
    if text in ("1", "ON", "+1"):
        return True
    if text in ("0", "OFF", "+0"):
        return False
    try:
        v = float(text)
        if v == 1.0:
            return True
        if v == 0.0:
            return False
    except ValueError:
        pass
    return None


def _fmt_filter_state(val) -> str:
    if val is True:
        return "ON"
    if val is False:
        return "OFF"
    return str(val)


def configure_k2182_filters(k2182, *, enable_lpas: bool = False,
                            enable_dfil: bool = True, log_fn=None) -> dict:
    """Query, log, and reconcile K2182/2182A LPAS & DFIL directly over GPIB.

    Never raises on filter query/write errors.
    """
    _log = log_fn if callable(log_fn) else print
    results = {
        "k2182_lpas_initial": "unknown",
        "k2182_lpas_final": "unknown",
        "k2182_dfil_initial": "unknown",
        "k2182_dfil_final": "unknown",
        "k2182_lpas_requested": bool(enable_lpas),
        "k2182_dfil_requested": bool(enable_dfil),
    }
    for tag, label, desired, key_prefix in (
        ("LPAS", "K2182/2182A Analog Filter (LPAS)", bool(enable_lpas), "k2182_lpas"),
        ("DFIL", "K2182/2182A Digital Filter (DFIL)", bool(enable_dfil), "k2182_dfil"),
    ):
        q_cmd = f":SENS:VOLT:CHAN1:{tag}?"
        try:
            raw = str(k2182.query(q_cmd)).strip()
            if not raw:
                _log(f"WARN: {label} query returned empty reply; skipping update.")
                continue
            cur = _parse_filter_bool(raw)
            if cur is None:
                _log(f"WARN: {label} unparseable reply (raw={raw!r}); skipping update.")
                continue
            results[f"{key_prefix}_initial"] = _fmt_filter_state(cur)
            results[f"{key_prefix}_final"] = _fmt_filter_state(cur)
            _log(f"{label} initial state: {_fmt_filter_state(cur)} (raw={raw!r})")
            if cur != desired:
                target = _fmt_filter_state(desired)
                _log(f"{label} changing {_fmt_filter_state(cur)} -> {target}...")
                results[f"{key_prefix}_final"] = "unknown"
                k2182.write(f":SENS:VOLT:CHAN1:{tag} {target}")
                rb_raw = str(k2182.query(q_cmd)).strip()
                rb_val = _parse_filter_bool(rb_raw)
                if rb_val is not None:
                    results[f"{key_prefix}_final"] = _fmt_filter_state(rb_val)
                    if rb_val != desired:
                        _log(
                            f"WARN: {label} readback mismatch "
                            f"(requested {target}, read {_fmt_filter_state(rb_val)})."
                        )
                    else:
                        _log(f"{label} confirmed: {_fmt_filter_state(rb_val)} (raw={rb_raw!r})")
                else:
                    _log(f"WARN: {label} readback empty/unparseable (raw={rb_raw!r}).")
            else:
                _log(f"{label} already matches requested state ({_fmt_filter_state(desired)}).")
        except Exception as exc:
            _log(f"WARN: {label} check failed ({type(exc).__name__}: {exc}).")
    return results


def format_k2182_filter_header(enable_lpas: bool = False,
                               enable_dfil: bool = True,
                               results=None) -> str:
    """Return ASCII-safe filter summary string for CSV/JSON metadata."""
    if isinstance(results, dict):
        lpas = results.get("k2182_lpas_final", _fmt_filter_state(bool(enable_lpas)))
        dfil = results.get("k2182_dfil_final", _fmt_filter_state(bool(enable_dfil)))
    else:
        lpas = _fmt_filter_state(bool(enable_lpas))
        dfil = _fmt_filter_state(bool(enable_dfil))
    return f"Filters: 2182_LPAS={lpas}; 2182_DFIL={dfil}"


def setup_k2182(k2182, *, enable_lpas: bool = False, enable_dfil: bool = True,
                log_fn=None) -> dict:
    """Configure Keithley 2182/2182A for polled DC voltage readings (no SRQ)."""
    k2182.timeout = 30000  # 30 s (PyVISA takes milliseconds)
    k2182.write("*RST")
    try:
        k2182.query("*OPC?")
    except Exception:
        if hasattr(k2182, "clear"):
            try:
                k2182.clear()
            except Exception:
                pass
        time.sleep(1.0)
    k2182.write("*CLS")
    k2182.write(":INIT:CONT OFF; :ABOR")
    k2182.write(":SENS:FUNC 'VOLT:DC'")
    k2182.write(":SENS:CHAN 1")
    k2182.write(":SENS:VOLT:CHAN1:RANG:AUTO ON")
    k2182.write(":FORM:ELEM READ")
    k2182.write(":TRIG:SOUR IMM")
    k2182.write(":TRIG:COUN 1")
    k2182.write(":TRIG:DEL 0.1")
    k2182.write(":SAMP:COUN 2")
    # 2182 digital filter: 10 NEW conversions per reading, window off.
    # Keithley 2182/2182A User's Manual, 2182A-900-01 Rev. B (May 2017):
    #   p. 3-9: moving filter (the default): "the oldest conversion is discarded,
    #       and the stack is re-averaged"; repeating filter: "the stack is then
    #       cleared". So the moving filter can mix the previous point into the next.
    #   p. 3-9: outside the window "the filter resets". Default window 0.01 % of
    #       range = 1 uV on 10 mV: a smaller step does not reset the moving filter
    #       (smeared), and noise above 1 uV could keep restarting a repeating one.
    #   p. 3-12, Table 3-4: window 0 to 10 %, default 0.01; 0 taken as "NONE".
    # Time: 5 PLC x 20 ms (50 Hz) x 2 (Front Autozero, p. 2-7) = 0.2 s, x 10 =
    # 2 s per reading, so about 4 s per point for 2 readings; hence the 30 s limit.
    k2182.write(":SENS:VOLT:CHAN1:DFIL:TCON REP")
    k2182.write(":SENS:VOLT:CHAN1:DFIL:WIND 0")
    results = configure_k2182_filters(
        k2182, enable_lpas=enable_lpas, enable_dfil=enable_dfil, log_fn=log_fn
    )
    # Best-effort drain and log of K2182/2182A error queue after setup
    _log = log_fn if callable(log_fn) else None
    for _ in range(10):
        try:
            err = str(k2182.query(":SYST:ERR?")).strip()
        except Exception:
            break
        if not err or err.startswith("0") or "no error" in err.lower():
            break
        if _log is not None:
            _log(f"WARN: K2182 setup error queue: {err}")
    return results


def read_k2182_voltage(k2182) -> float:
    """Take 2 immediately-triggered DCV samples via :READ? and return their mean.

    Rejects the whole reading as NaN if any sample is non-finite or overflows
    (abs(v) >= 9.9e37). On VISA error, runs best-effort clear(), :ABOR, and
    :SYST:ERR? with a temporary 2 s timeout (restored in finally).
    """
    try:
        # Clear the buffer, then one :READ?. Keithley 2182/2182A User's Manual,
        # 2182A-900-01 Rev. B (May 2017), p. 13-3/13-4: :READ? = :ABORt, :INITiate,
        # :FETCh?, and with a sample count above 1 it fails (-225) while old readings
        # are still in the buffer. Example program: p. E-7.
        k2182.write(":TRAC:CLE")
        voltages = k2182.query_ascii_values(":READ?")
    except Exception as exc:
        # 2 s per step: on a dead bus each one would otherwise wait out the
        # 30 s read timeout before the 6221 output goes off.
        err_detail = ""
        prev_timeout = None
        try:
            prev_timeout = getattr(k2182, "timeout", None)
            if prev_timeout is not None:
                k2182.timeout = 2000
            if hasattr(k2182, "clear"):
                try:
                    k2182.clear()
                except Exception:
                    pass
            k2182.write(":ABOR")
            err_detail = f" (K2182 :SYST:ERR?: {k2182.query(':SYST:ERR?').strip()})"
        except Exception:
            pass
        finally:
            if prev_timeout is not None:
                try:
                    k2182.timeout = prev_timeout
                except Exception:
                    pass
        raise RuntimeError(f"K2182/2182A :READ? failed: {exc}{err_detail}") from exc
    if not voltages:
        return float('nan')
    vals = [float(v) for v in voltages]
    if any((not math.isfinite(v) or abs(v) >= K2182_OVERFLOW) for v in vals):
        return float('nan')
    return sum(vals) / len(vals)


# Shown inside the custom-list box the first time "Custom List" is chosen,
# so the expected format is visible without reading a manual. It is a valid
# list (mA): a full loop with fine steps near zero and coarse steps at the top.
CUSTOM_LIST_EXAMPLE = (
    "0, 0.1, 0.2, 0.5, 1, 2, 5, 10,\n"
    "5, 2, 1, 0.5, 0.2, 0.1, 0,\n"
    "-0.1, -0.2, -0.5, -1, -2, -5, -10,\n"
    "-5, -2, -1, -0.5, -0.2, -0.1, 0")


def parse_custom_list(text):
    """Parse a user-typed list of numbers.

    Commas, semicolons, spaces, tabs and new lines all separate values, so
    a column pasted from a spreadsheet works as well as "0, 1, 2". Blank
    tokens are ignored. Raises ValueError naming the first bad token.
    Returns a plain list of floats (in the unit the user typed).
    """
    if text is None:
        raise ValueError("Custom list is empty.")
    cleaned = text.replace(",", " ").replace(";", " ")
    tokens = cleaned.split()
    if not tokens:
        raise ValueError("Custom list is empty.")
    values = []
    for tok in tokens:
        try:
            v = float(tok)
        except ValueError:
            raise ValueError(
                f"Custom list: '{tok}' is not a number. Use values such as "
                f"'0, 1, 2, 5' separated by commas, spaces or new lines.")
        if not np.isfinite(v):
            raise ValueError(f"Custom list: '{tok}' is not a finite number.")
        values.append(v)
    return values


def _zero_to_max_segment(max_val, step_val):
    """0, step, 2*step ... up to and INCLUDING max_val.

    Built from an integer count, not np.arange on floats, so the last point
    is exactly max_val and nothing beyond it. If max_val is not a multiple
    of step_val the final partial step lands on max_val itself (0, 0.3,
    0.6, 0.9, 1.0 for max 1, step 0.3). The sign of max_val sets the
    direction; step_val is always taken as a magnitude.
    """
    step = abs(float(step_val))
    target = float(max_val)
    if step <= 0:
        raise ValueError("Step must be greater than zero.")
    if target == 0:
        raise ValueError("Max must not be zero.")
    sign = 1.0 if target > 0 else -1.0
    magnitude = abs(target)
    # 1e-9 relative slack so 1.0 / 0.1 counts as 10 steps, not 9.
    n_full = int(np.floor(magnitude / step + 1e-9))
    points = [sign * k * step for k in range(n_full + 1)]
    if abs(points[-1]) < magnitude * (1 - 1e-9):
        points.append(target)
    else:
        points[-1] = target  # kill the float residue on the end point
    return points


def _linear_segment(start_val, stop_val, step_val):
    """start, start+step ... up to and INCLUDING stop (direction from the
    sign of stop - start; step is a magnitude). A single point when
    start == stop."""
    step = abs(float(step_val))
    a, b = float(start_val), float(stop_val)
    if step <= 0:
        raise ValueError("Step must be greater than zero.")
    if a == b:
        return [a]
    span = b - a
    sign = 1.0 if span > 0 else -1.0
    n_full = int(np.floor(abs(span) / step + 1e-9))
    points = [a + sign * k * step for k in range(n_full + 1)]
    if abs(points[-1] - a) < abs(span) * (1 - 1e-9):
        points.append(b)
    else:
        points[-1] = b
    return points


def build_sweep_points(sweep_type, max_val=0.0, step_val=0.0, num_loops=1,
                       custom_values=None, start_val=0.0, stop_val=0.0):
    """Return the ordered list of source set-points for one run.

    sweep_type   one of SWEEP_TYPES
    max_val      end value for "0 to Max" / turning value for "Loop"
    step_val     step magnitude ("0 to Max", "Loop" and "linear")
    num_loops    how many times the whole pattern is repeated (>= 1)
    custom_values  list of floats for "Custom List" (already parsed)
    start_val, stop_val   for "Start → Stop (linear)"

    Values are returned in the unit they were given in. The caller applies
    the hardware limit check (see check_sweep_limits).
    """
    try:
        loops = int(num_loops)
    except (TypeError, ValueError):
        raise ValueError("Loops must be a whole number of 1 or more.")
    if loops < 1:
        raise ValueError("Loops must be 1 or more.")

    if sweep_type == SWEEP_NEG_MAX_TO_MAX:
        up = _zero_to_max_segment(max_val, step_val)          # 0 -> Max
        neg = [-v for v in up[1:][::-1]]                      # -Max -> -step
        base = neg + up                                       # -Max -> 0 -> Max
    elif sweep_type == SWEEP_LINEAR:
        base = _linear_segment(start_val, stop_val, step_val)
    elif sweep_type == SWEEP_ZERO_TO_MAX:
        base = _zero_to_max_segment(max_val, step_val)
    elif sweep_type == SWEEP_LOOP:
        up = _zero_to_max_segment(max_val, step_val)          # 0 -> Max
        down = up[::-1][1:]                                    # Max -> 0
        neg_up = [-v for v in up][1:]                          # 0 -> -Max
        neg_down = [-v for v in up][::-1][1:]                  # -Max -> 0
        base = up + down + neg_up + neg_down
    elif sweep_type == SWEEP_CUSTOM:
        if not custom_values:
            raise ValueError("Custom list is empty.")
        base = [float(v) for v in custom_values]
    else:
        raise ValueError(f"Unknown sweep type '{sweep_type}'.")

    return np.tile(np.asarray(base, dtype=float), loops)


def ascii_label(text):
    """Data-file-safe version of a GUI label: the arrows in the sweep-type
    names and the micro sign are replaced so the header never depends on
    the console code page (cp1252 on the lab PCs cannot encode the arrow).
    """
    return (str(text).replace("\u2192", "->").replace("\u00b5", "u")
            .replace("\u03a9", "Ohm").encode("ascii", "replace").decode("ascii"))


def check_sweep_limits(points, limit, unit_name):
    """Raise ValueError if any |point| exceeds the hardware limit."""
    if len(points) == 0:
        raise ValueError("The sweep contains no points.")
    worst = float(np.max(np.abs(points)))
    if worst > limit:
        raise ValueError(
            f"Sweep reaches {worst:g} {unit_name}, above the instrument "
            f"limit of {limit:g} {unit_name}.")


# -------------------------------------------------------------------------------
# --- BACKEND INSTRUMENT CONTROL ---
# -------------------------------------------------------------------------------


class _ToolTip:
    """Lightweight hover tooltip for Tkinter/ttk widgets."""

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self._tip = None
        self._after_id = None
        widget.bind('<Enter>', self._schedule, add='+')
        widget.bind('<Leave>', self._hide, add='+')
        widget.bind('<ButtonPress>', self._hide, add='+')

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(450, self._show)

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self):
        if self._tip or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 18
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                tw, text=self.text, justify='left', wraplength=320,
                background='#2C2825', foreground='#FAF7F3',
                relief='solid', borderwidth=1, padx=8, pady=5,
                font=('Segoe UI', 9),
            )
            lbl.pack()
            self._tip = tw
        except Exception:
            self._tip = None

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None

# --- rows are kept while a file is locked (ROWS-KEPT-1, 23 Dec 2026) ----------
# Same text in every program that has it (tests/test_rows_kept.py).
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


def output_off_problem(ask, command=":OUTP?"):
    """'' when the source reads back as off, else what is wrong."""
    try:
        reply = str(ask(command)).strip().upper()
        return "" if reply == "OFF" or float(reply) == 0 else f"{command} = {reply}"
    except Exception as exc:
        return str(exc) or type(exc).__name__


class IV_Backend:
    """ Manages direct separate-GPIB communication with Keithley 6221 and 2182/2182A.
    Non-Delta mode (no SOUR:DELT:*, no RS-232 passthrough, no SRQ).
    Every method is called from the worker thread only; the GUI thread
    never touches the instruments. """

    def __init__(self):
        self.k6221, self.k2182 = None, None
        self.last_current_a = 0.0
        self.filter_results = {}
        self.rm = None
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"Could not initialize VISA: {e}")
                self.rm = None

    def connect(self, k6221_visa, k2182_visa, log=print):
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        k6221 = self.rm.open_resource(k6221_visa)
        k6221.timeout = 10000
        try:
            k6221_idn = k6221.query("*IDN?").strip()
            validate_k6221_idn(k6221_idn)
        except Exception:
            try:
                k6221.close()
            except Exception:
                pass
            raise
        self.k6221 = k6221
        log(f"  K6221 Connected: {k6221_idn}")

        k2182 = self.rm.open_resource(k2182_visa)
        k2182.timeout = 15000
        try:
            k2182_idn = k2182.query("*IDN?").strip()
            validate_k2182_idn(k2182_idn)
        except Exception:
            try:
                k2182.close()
            except Exception:
                pass
            shutdown_k6221(self.k6221, close=True)
            self.k6221 = None
            raise
        self.k2182 = k2182
        log(f"  K2182/2182A Connected: {k2182_idn}")

    def configure_instruments(self, compliance_v, current_range_a,
                              enable_lpas=False, enable_dfil=True, log=print):
        """current_range_a is the largest |set-point| of the whole sweep."""
        self.filter_results = setup_k2182(
            self.k2182,
            enable_lpas=enable_lpas,
            enable_dfil=enable_dfil,
            log_fn=log,
        )
        self.last_current_a = setup_k6221(
            self.k6221, compliance_v,
            current_range_a=current_range_a,
            initial_current_a=0.0,
            log_fn=log,
        )
        return self.filter_results

    def set_current(self, current_a):
        self.last_current_a = ramp_k6221_current(
            self.k6221, self.last_current_a, float(current_a),
            steps=10, pause=0.05,
        )

    def read_voltage(self):
        """One 2182/2182A reading (mean of 2 samples via :READ?, no SRQ)
        plus the K6221 compliance flag (STAT:MEAS:COND? bit B3 = 8)."""
        voltage = read_k2182_voltage(self.k2182)
        tripped = k6221_compliance_tripped(self.k6221)
        return float(voltage), tripped

    def measure_voltage_at_current(self, current_a, delay_s, wait=time.sleep):
        """Ramp, settle (interruptible: wait returning True aborts and
        returns None), then read. Returns (voltage, in_compliance)."""
        self.set_current(current_a)
        if delay_s > 0 and wait(delay_s):
            return None
        return self.read_voltage()

    def shutdown(self, log=print):
        """Ramp K6221 to 0 A, OUTP OFF, SOUR:CLE:IMM, reset and close K2182.
        Never raises."""
        k6221, self.k6221 = self.k6221, None
        k2182, self.k2182 = self.k2182, None
        last_i, self.last_current_a = self.last_current_a, 0.0
        # "" only after OUTP? = 0 below: without a session nothing was asked.
        self.off_problem = "not connected, state not read"
        if k6221 is not None:
            for prob in shutdown_k6221(k6221, last_current_a=last_i, close=False):
                log(f"  Warning: {prob}")
            self.off_problem = output_off_problem(k6221.query, "OUTP?")
            try:
                k6221.close()
            except Exception as exc:
                log(f"  Warning: K6221 close failed: {exc}")
        if k2182 is not None:
            try:
                k2182.timeout = 2000      # a dead 2182 must not hold up the end
                k2182.write("*RST")
                k2182.write(":INIT:CONT ON")
            except Exception:
                pass
            finally:
                try:
                    k2182.close()
                except Exception:
                    pass
        if k6221 is not None or k2182 is not None:
            log("  Instruments shut down and disconnected.")

# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class IV_GUI:
    PROGRAM_VERSION = "1.0"
    CLOSE_WAIT_S = 45.0       # a silent 2182 takes about 36 s
    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_INPUT_BG = '#F4EFEA'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GREEN, CLR_ACCENT_RED, CLR_ACCENT_BLUE = '#B68B6E', '#BA6B5E', '#BA6B5E'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_GRAPH_BG = '#F4EFEA'
    FONT_BASE = ('Segoe UI', 11)
    FONT_TITLE = ('Segoe UI', 13, 'bold')
    FONT_CONSOLE = ('Consolas', 10)

    LEFT_PANEL_WIDTH = 480  # default sash position so the left panel starts fully visible
    FONT_HINT = ('Segoe UI', 9, 'italic')

    def __init__(self, root):
        self.root = root
        self.BASE_TITLE = f"I-V Sweep (K6221 + K2182/2182A) v{self.PROGRAM_VERSION}"
        self.root.title(self.BASE_TITLE)
        self.root.geometry("1650x950")
        self.root.minsize(1400, 800)
        self.root.configure(bg=self.CLR_BG_DARK)
        self.is_running = False
        self.logo_image = None
        self.backend = IV_Backend()
        self.data_storage = {'current': [], 'voltage': [], 'resistance': []}
        self.params = {}
        self.current_points = np.array([])
        self.data_filepath = None
        self.stop_event = threading.Event()
        self.filter_2182_analog_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_2182_digital_var = tk.BooleanVar(master=self.root, value=True)
        self.measurement_thread = None
        self._pump_after_id = None
        self.setup_styles()
        self.result_queue = queue.Queue()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._on_sweep_type_change()

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure(
            '.',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT)
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        style.configure('Hint.TLabel', background=self.CLR_FRAME_BG, font=self.FONT_HINT)
        style.configure(
            'TEntry',
            fieldbackground=self.CLR_INPUT_BG,
            foreground=self.CLR_FG_LIGHT,
            insertcolor=self.CLR_FG_LIGHT)
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_HEADER)
        style.map(
            'TButton', background=[
                ('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD)], foreground=[
                ('active', self.CLR_BG_DARK), ('hover', self.CLR_BG_DARK)])
        style.configure(
            'Start.TButton',
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'Start.TButton', background=[
                ('active', '#8AB845'), ('hover', '#8AB845')])
        style.configure(
            'Stop.TButton',
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT)
        style.map(
            'Stop.TButton', background=[
                ('active', '#D63C2A'), ('hover', '#D63C2A')])
        # --- NEW: Style for the Browse button ---
        style.configure(
            'Browse.TButton',
            foreground=self.CLR_TEXT_DARK,
            background=self.CLR_ACCENT_BLUE)
        style.map(
            'Browse.TButton', background=[
                ('active', '#7C899E'), ('hover', '#7C899E')])
        style.configure(
            'TLabelframe',
            background=self.CLR_FRAME_BG,
            bordercolor=self.CLR_ACCENT_BLUE)
        style.configure(
            'TLabelframe.Label',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        mpl.rcParams.update({'font.family': 'Segoe UI',
                             'font.size': 11,
                             'axes.titlesize': 15,
                             'axes.labelsize': 13})

    def create_widgets(self):
        font_title_main = ('Segoe UI', self.FONT_BASE[1] + 4, 'bold')
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')

        # --- Plotter Launch Button ---
        plotter_button = ttk.Button(
            header,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)

        # --- GPIB Scanner Launch Button ---
        gpib_button = ttk.Button(
            header,
            text="📟",
            command=launch_gpib_scanner,
            width=3)
        gpib_button.pack(side='right', padx=(0, 5), pady=5)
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
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'Keithley 2182'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        ttk.Label(
            header,
            text="I-V Sweep (K6221 + K2182/2182A)",
            style='Header.TLabel',
            font=font_title_main,
            foreground=self.CLR_ACCENT_GOLD).pack(
            side='left',
            padx=20,
            pady=10)
        main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane = main_pane
        main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        left_panel_container = ttk.Frame(main_pane)
        left_panel_container.pack_propagate(False)
        # Give more weight to controls
        main_pane.add(left_panel_container, weight=0)

        # --- Make the left panel scrollable ---
        canvas = Canvas(
            left_panel_container,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            left_panel_container,
            orient="vertical",
            command=canvas.yview)
        # This is now the scrollable_frame
        left_panel = ttk.Frame(canvas, padding=5)
        left_panel.bind(
            "<Configure>",
            lambda e: canvas.configure(
                scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=left_panel, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        # Keep the inner frame exactly as wide as the canvas viewport so
        # widgets are never clipped on the right edge (they reflow instead).
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = left_panel
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        right_panel = self._create_right_panel(main_pane)
        main_pane.add(right_panel, weight=1)
        self._populate_left_panel(left_panel)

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

    def _populate_left_panel(self, panel):
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(3, weight=1)
        self._create_info_panel(panel, 0)
        self._create_params_panel(panel, 1)
        self._create_control_panel(panel, 2)
        self._create_console_panel(panel, 3)

    def _create_info_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Information')
        frame.grid(row=grid_row, column=0, sticky='new', pady=5)
        frame.grid_columnconfigure(1, weight=1)
        LOGO_SIZE = 110
        logo_canvas = Canvas(
            frame,
            width=LOGO_SIZE,
            height=LOGO_SIZE,
            bg=self.CLR_FRAME_BG,
            highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=10, pady=10)
        try:  # Use a more robust relative path
            logo_path = _pica_logo_path()
            if PIL_AVAILABLE and os.path.exists(logo_path):
                img = Image.open(logo_path).resize(
                    (LOGO_SIZE, LOGO_SIZE), Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    LOGO_SIZE / 2, LOGO_SIZE / 2, image=self.logo_image)
        except Exception as e:
            self.log(f"Warning: Could not load logo. {e}")

        institute_font = ('Segoe UI', self.FONT_BASE[1] + 6, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_FRAME_BG).grid(
            row=0,
            column=1,
            padx=10,
            pady=(
                15,
                0),
            sticky='sw')
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_FRAME_BG).grid(
            row=1,
            column=1,
            padx=10,
            pady=(
                0,
                5),
            sticky='nw')
        ttk.Separator(
            frame,
            orient='horizontal').grid(
            row=2,
            column=1,
            sticky='ew',
            padx=10,
            pady=8)
        details_text = ("Program Name: I-V Sweep (4-Probe)\n"
                        "Instruments: Keithley 6221, Keithley 2182/2182A\n"
                        "Measurement Range: 1 uOhm to 100 MOhm")
        ttk.Label(
            frame,
            text=details_text,
            justify='left',
            background=self.CLR_FRAME_BG).grid(
            row=3,
            column=0,
            columnspan=2,
            padx=15,
            pady=(
                0,
                10),
            sticky='w')

    def _create_right_panel(self, parent):
        panel = ttk.Frame(parent, padding=5)
        container = ttk.LabelFrame(panel, text='Live I-V Curve')
        container.pack(fill='both', expand=True)
        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG)
        self.ax_main = self.figure.add_subplot(111)
        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=4, linestyle='-')
        self.ax_main.set_title("Waiting for experiment...", fontweight='bold')
        self.ax_main.set_xlabel("Voltage (V)")
        self.ax_main.set_ylabel("Current (A)")
        self.ax_main.grid(True, linestyle='--', alpha=0.6)
        self.figure.tight_layout()
        self.canvas = FigureCanvasTkAgg(self.figure, container)
        self.canvas.get_tk_widget().pack(fill='both', expand=True, padx=5, pady=5)
        return panel

    def _create_params_panel(self, parent, grid_row):
        container = ttk.Frame(parent)
        container.grid(row=grid_row, column=0, sticky='new', pady=5)
        container.grid_columnconfigure(0, weight=1)
        self.entries = {}

        sweep_frame = ttk.LabelFrame(container, text='Sweep Parameters')
        sweep_frame.grid(row=0, column=0, sticky='nsew', pady=(0, 5))
        sweep_frame.grid_columnconfigure(1, weight=1)

        ttk.Label(sweep_frame, text="Sweep Type:").grid(
            row=0, column=0, sticky='w', padx=10, pady=3)
        # Explicit master: a StringVar without one binds to Tk's default
        # root, which may belong to another window in the same process.
        self.sweep_type_var = tk.StringVar(master=self.root)
        self.sweep_type_cb = ttk.Combobox(
            sweep_frame,
            textvariable=self.sweep_type_var,
            state='readonly',
            font=self.FONT_BASE,
            values=list(SWEEP_TYPES))
        self.sweep_type_cb.grid(
            row=0, column=1, sticky='ew', padx=10, pady=3, columnspan=2)
        self.sweep_type_cb.set(SWEEP_NEG_MAX_TO_MAX)
        self.sweep_type_cb.bind("<<ComboboxSelected>>", self._on_sweep_type_change)

        # Row widgets are remembered per sweep type so the panel only shows
        # the entries the chosen type uses.
        self._rows = {}
        self._rows["Start Current (mA)"] = self._create_entry(sweep_frame, "Start Current (mA)", "-1", 1)
        self._rows["Stop Current (mA)"] = self._create_entry(sweep_frame, "Stop Current (mA)", "1", 2)
        self._rows["Max Current (mA)"] = self._create_entry(sweep_frame, "Max Current (mA)", "1", 3)
        self._rows["Step Current (mA)"] = self._create_entry(sweep_frame, "Step Current (mA)", "0.1", 4)

        self.custom_list_label = ttk.Label(sweep_frame, text="Custom Current List (mA):")
        self.custom_list_label.grid(row=5, column=0, columnspan=3, sticky='w', padx=10, pady=(6, 0))
        self.custom_list_hint = ttk.Label(
            sweep_frame,
            style='Hint.TLabel',
            text=("Separate values with commas, spaces or new lines. "
                  "Points are sourced in the order written, e.g.\n"
                  "0, 0.1, 0.2, 0.5, 1, 0.5, 0.2, 0.1, 0, -0.1, -0.2, -0.5, -1, -0.5, -0.2, -0.1, 0"),
            wraplength=self.LEFT_PANEL_WIDTH - 70,
            justify='left')
        self.custom_list_hint.grid(row=6, column=0, columnspan=3, sticky='w', padx=10)
        self.custom_list_text = scrolledtext.ScrolledText(
            sweep_frame, height=5, font=self.FONT_BASE, wrap='word')
        self.custom_list_text.grid(row=7, column=0, columnspan=3, sticky='ew', padx=10, pady=(0, 6))

        self._create_entry(sweep_frame, "Loops", "1", 8)
        self._create_entry(sweep_frame, "Compliance (V)", "10", 9)
        self._create_entry(sweep_frame, "Dwell Time (s)", "0.5", 10)

        visa_frame = ttk.LabelFrame(container, text='Instrument Addresses')
        visa_frame.grid(row=1, column=0, sticky='nsew')
        visa_frame.grid_columnconfigure(1, weight=1)
        self.k6221_cb = self._create_combobox(
            visa_frame, "Keithley 6221 VISA", 0)
        self.k2182_cb = self._create_combobox(
            visa_frame, "Keithley 2182/2182A VISA", 1)

        flt_frame = ttk.LabelFrame(container, text='K2182/2182A Filters (Applied Before Run)')
        flt_frame.grid(row=2, column=0, sticky='ew', pady=(5, 0))
        self.filter_2182_analog_cb = ttk.Checkbutton(
            flt_frame, text="2182 Analog Filter (LPAS)", variable=self.filter_2182_analog_var)
        self.filter_2182_analog_cb.pack(anchor='w', padx=10, pady=2)
        _ToolTip(self.filter_2182_analog_cb, "2182/2182A analog low-pass filter (default OFF). Adds ~125 ms/ADC settling penalty and attenuates AC signals on the 10 mV range.")
        self.filter_2182_digital_cb = ttk.Checkbutton(
            flt_frame, text="2182 Digital Filter (DFIL)", variable=self.filter_2182_digital_var)
        self.filter_2182_digital_cb.pack(anchor='w', padx=10, pady=(0, 4))
        _ToolTip(self.filter_2182_digital_cb, "2182/2182A digital moving filter (default ON). Smooths low-level voltage noise on channel 1.")

    def _on_sweep_type_change(self, event=None):
        """Show only the entries that the chosen sweep type uses."""
        if not hasattr(self, 'sweep_type_var'):
            return
        selection = self.sweep_type_var.get()
        visible = {
            "Start Current (mA)": selection == SWEEP_LINEAR,
            "Stop Current (mA)": selection == SWEEP_LINEAR,
            "Max Current (mA)": selection in (SWEEP_NEG_MAX_TO_MAX, SWEEP_ZERO_TO_MAX, SWEEP_LOOP),
            "Step Current (mA)": selection in (SWEEP_NEG_MAX_TO_MAX, SWEEP_LINEAR, SWEEP_ZERO_TO_MAX, SWEEP_LOOP),
        }
        for key, show in visible.items():
            for w in self._rows[key]:
                w.grid() if show else w.grid_remove()
        show_custom = selection == SWEEP_CUSTOM
        for w in (self.custom_list_label, self.custom_list_hint, self.custom_list_text):
            w.grid() if show_custom else w.grid_remove()
        if show_custom:
            # Show the worked example the first time the box appears so the
            # expected format is obvious; the user overwrites it freely.
            try:
                if not self.custom_list_text.get("1.0", tk.END).strip():
                    self.custom_list_text.insert("1.0", CUSTOM_LIST_EXAMPLE)
            except tk.TclError:
                pass

    def _create_control_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Experiment Control')
        frame.grid(row=grid_row, column=0, sticky='new', pady=5)
        frame.grid_columnconfigure(0, weight=1)
        self._create_entry(frame, "Sample Name", "Sample_IV", 0)
        self._create_entry(frame, "Save Location", "", 1, browse=True)
        button_frame = ttk.Frame(frame)
        button_frame.grid(row=2, column=0, columnspan=4, sticky='ew', pady=5)
        button_frame.grid_columnconfigure((0, 1, 2), weight=1)
        self.start_button = ttk.Button(
            button_frame,
            text="Start",
            style='Start.TButton',
            command=self.start_experiment)
        self.start_button.grid(row=0, column=0, sticky='ew', padx=5)
        self.stop_button = ttk.Button(
            button_frame,
            text="Stop",
            style='Stop.TButton',
            state='disabled',
            command=self.stop_experiment)
        self.stop_button.grid(row=0, column=1, sticky='ew', padx=5)
        ttk.Button(
            button_frame,
            text="Scan",
            command=self._scan_for_visa).grid(
            row=0,
            column=2,
            sticky='ew',
            padx=5)

    def _create_console_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Console')
        frame.grid(row=grid_row, column=0, sticky='nsew', pady=5)
        self.console = scrolledtext.ScrolledText(
            frame,
            state='disabled',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap='word',
            borderwidth=0)
        self.console.pack(fill='both', expand=True, padx=5, pady=5)

    def log(self, message):
        ts = datetime.now().strftime("%H:%M:%S")
        log_msg = f"[{ts}] {message}\n"
        self.console.config(state='normal')
        self.console.insert('end', log_msg)
        self.console.see('end')
        self.console.config(state='disabled')

    # ------------------------------------------------------------------
    # Run-end alerts: never a modal dialog (nobody may be there to click)
    # ------------------------------------------------------------------
    def _beep(self, times=2):
        """Audible alert from a daemon thread so the GUI never blocks."""
        if HAS_WINSOUND:
            def _do_beep():
                try:
                    for _ in range(max(1, times)):
                        winsound.Beep(1000, 400)
                        time.sleep(0.15)
                except Exception:
                    pass
            threading.Thread(target=_do_beep, daemon=True).start()
        else:
            try:
                self.root.bell()
            except Exception:
                pass

    def _set_banner(self, text=""):
        """Run state in the window title and the plot title. Never raises."""
        try:
            self.root.title(f"{self.BASE_TITLE} -- {text}" if text else self.BASE_TITLE)
            name = self.params.get('name', '')
            self.ax_main.set_title(
                f"I-V Curve: {name}  |  {text}" if text else f"I-V Curve: {name}",
                fontweight='bold')
            self.canvas.draw_idle()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Start / Stop
    # ------------------------------------------------------------------
    def start_experiment(self):
        if self.is_running:
            return
        try:
            params, points = self._validate_and_get_params()
        except Exception as e:
            self.log(f"Cannot start: {e}")
            messagebox.showerror("Check the parameters", f"{e}")
            return

        try:
            self.params = params
            self.current_points = points
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"{params['name']}_{ts}_IV.csv"
            self.data_filepath = os.path.join(params['save_path'], filename)
            self._write_file_header(params, len(points))
            self.log(f"Output file created: {filename}")
        except Exception as e:
            self.log(f"ERROR: {traceback.format_exc()}")
            messagebox.showerror("Start Failed", f"Could not create the data file.\n{e}")
            return

        self.stop_event.clear()
        self.set_ui_state(running=True)
        for key in self.data_storage:
            self.data_storage[key].clear()
        self.line_main.set_data([], [])
        self._set_banner("CONNECTING")
        self.log(
            f"Starting sweep '{params['sweep_type']}': {len(points)} points, "
            f"|I|max = {params['max_abs_current_A'] * 1e3:g} mA, "
            f"compliance {params['compliance_v']:g} V, "
            f"2182 LPAS={params['enable_lpas']}, DFIL={params['enable_dfil']}.")

        self.measurement_thread = threading.Thread(
            target=self._measurement_worker, args=(params, points), daemon=True)
        self.measurement_thread.start()
        self._pump_after_id = self.root.after(100, self._process_queue)

    def stop_experiment(self, reason=""):
        """Ask the worker to stop. It finishes the point in hand, ramps the
        6221 to zero and switches the output off itself; the GUI thread
        never touches the instruments."""
        if not self.is_running:
            return
        if not self.stop_event.is_set():
            self.stop_event.set()
            self.log(f"Stopping... {reason}" if reason else
                     "Stop requested; finishing the current point and switching the output off...")
            self._set_banner("STOPPING")
        self.stop_button.config(state='disabled')

    def _write_file_header(self, params, n_points, filter_results=None):
        with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
            f.write(f"# Program: I-V Sweep (K6221 + K2182/2182A) v{self.PROGRAM_VERSION}\n")
            f.write(f"# Sample: {_ascii_safe(params['name'])}\n")
            f.write(f"# Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"# Instruments: Keithley 6221 at {params['k6221_visa']} "
                    f"(DC current source, non-Delta), "
                    f"Keithley 2182/2182A at {params['k2182_visa']} (measure V)\n")
            f.write(f"# {format_k2182_filter_header(params['enable_lpas'], params['enable_dfil'], filter_results)}\n")
            f.write(f"# Sweep type: {ascii_label(params['sweep_type'])}\n")
            t = params['sweep_type']
            if t == SWEEP_LINEAR:
                f.write(f"# Start: {params['start_mA']:g} mA, stop: {params['stop_mA']:g} mA, "
                        f"step: {params['step_mA']:g} mA\n")
            elif t == SWEEP_CUSTOM:
                f.write(f"# Custom list (mA): {' '.join(params['custom_list_str'].split())}\n")
            else:
                f.write(f"# Max: {params['max_mA']:g} mA, step: {params['step_mA']:g} mA\n")
            f.write(f"# Loops: {params['num_loops']}, points: {n_points}, "
                    f"compliance: {params['compliance_v']:g} V, dwell: {params['delay_s']:g} s\n")
            f.write("# Compliance column: 1 = voltage compliance reached at that point\n")
            writer = csv.writer(f)
            writer.writerow(["Current (A)", "Voltage (V)", "Resistance (Ohm)", "Compliance"])

    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _append_row(self, current, voltage, resistance, tripped):
        comp_str = "?" if tripped is None else ("1" if tripped else "0")
        cells = [f"{current:.6e}", f"{voltage:.6e}", f"{resistance:.6e}",
                 comp_str]
        self._keeper().append(self.data_filepath, ",".join(cells) + "\n", eol="\r\n")

    def _measurement_worker(self, params, points):
        q = self.result_queue
        outcome = "finished"
        log = lambda msg: q.put(("LOG", msg))
        try:
            log("Connecting to instruments...")
            self.backend.connect(params['k6221_visa'], params['k2182_visa'], log=log)
            flt_res = self.backend.configure_instruments(
                params['compliance_v'], params['max_abs_current_A'],
                enable_lpas=params['enable_lpas'],
                enable_dfil=params['enable_dfil'],
                log=log)
            # Rewrite CSV header now with confirmed filter readback before any data rows
            self._write_file_header(params, len(points), filter_results=flt_res)
            log("All instruments connected and configured (non-Delta DC). Output ON at 0 A.")
            q.put(("STATE", "RUNNING"))

            delay = params['delay_s']
            n = len(points)
            for i, current in enumerate(points):
                if self.stop_event.is_set():
                    outcome = "stopped"
                    break
                log(f"--- Setting current to {current:.3e} A ({i + 1}/{n}) ---")
                result = self.backend.measure_voltage_at_current(
                    float(current), delay, wait=self.stop_event.wait)
                if result is None:
                    outcome = "stopped"
                    break
                voltage, tripped = result
                q.put(("DATA", i, n, float(current), voltage, tripped))
        except Exception as e:
            tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            q.put(("ERROR", tb))
            outcome = "error"
        finally:
            log("Ramping to 0 A and switching the output OFF...")
            self.backend.shutdown(log=log)
            q.put(("DONE", outcome))

    # ------------------------------------------------------------------
    # GUI-thread queue pump
    # ------------------------------------------------------------------
    def _process_queue(self):
        """Process messages from the measurement worker thread."""
        self._pump_after_id = None
        finished = False
        try:
            while True:
                item = self.result_queue.get_nowait()
                kind = item[0]
                if kind == "LOG":
                    self.log(item[1])
                elif kind == "STATE":
                    self._set_banner(item[1])
                elif kind == "DATA":
                    _, i, n, current, voltage, tripped = item
                    self._handle_point(i, n, current, voltage, tripped)
                elif kind == "ERROR":
                    self.log(f"RUNTIME ERROR in worker thread:\n{item[1]}")
                elif kind == "DONE":
                    self._finish_run(item[1])
                    finished = True
        except queue.Empty:
            pass
        if self.is_running and not finished:
            self._pump_after_id = self.root.after(100, self._process_queue)

    def _handle_point(self, i, n, current, voltage, tripped):
        if tripped:
            self.log(f"WARNING: voltage compliance reached at {current:.4e} A "
                     "- check the sample connections.")
        resistance = voltage / current if current != 0 else float('nan')
        self.log(f"  Read: V = {voltage:.6e} V, R = {resistance:.4e} Ohm")
        self.data_storage['current'].append(current)
        self.data_storage['voltage'].append(voltage)
        self.data_storage['resistance'].append(resistance)
        try:
            self._append_row(current, voltage, resistance, tripped)
        except Exception as e:
            self.log(f"ERROR writing data file: {e}")
        v = np.array(self.data_storage['voltage'], dtype=float)
        c = np.array(self.data_storage['current'], dtype=float)
        ok = np.isfinite(v) & np.isfinite(c)
        self.line_main.set_data(v[ok], c[ok])
        self.ax_main.relim()
        self.ax_main.autoscale_view()
        self.canvas.draw_idle()

    def _finish_run(self, outcome):
        self._keeper().finish()
        self.set_ui_state(running=False)
        n_pts = len(self.data_storage['current'])
        if outcome == "finished":
            msg = f"SWEEP COMPLETE - {n_pts} points saved."
        elif outcome == "stopped":
            msg = f"STOPPED by user after {n_pts} points. Output is OFF."
        else:
            msg = f"ABORTED on error after {n_pts} points. Output is OFF. See console."
        problem = getattr(self.backend, 'off_problem', "")
        if isinstance(problem, str) and not problem.startswith("not connected"):
            self._output_problem = problem      # "" = read back as off
        if isinstance(problem, str) and problem:
            msg = (f"CRITICAL: K6221 OUTPUT OFF NOT CONFIRMED - CHECK FRONT PANEL "
                   f"({problem}; {outcome} after {n_pts} points)")
            outcome = "error"
        self.log(msg)
        if self.data_filepath:
            self.log(f"Data file: {self.data_filepath}")
        self._set_banner(msg.split(' - ')[0].split('.')[0])
        self._beep(2 if outcome == "finished" else 3)

    # ------------------------------------------------------------------
    # Parameter validation (pre-run; a dialog here is acceptable)
    # ------------------------------------------------------------------
    def _validate_and_get_params(self):
        """Read and validate every entry. Returns (params, points_A).
        Raises ValueError with a message the user can act on. Nothing here
        touches the instruments."""
        sweep_type = self.sweep_type_var.get()
        params = {
            'name': self.entries["Sample Name"].get().strip(),
            'save_path': self.entries["Save Location"].get().strip(),
            'sweep_type': sweep_type,
            'k6221_visa': self.k6221_cb.get(),
            'k2182_visa': self.k2182_cb.get(),
            'enable_lpas': bool(self.filter_2182_analog_var.get()),
            'enable_dfil': bool(self.filter_2182_digital_var.get()),
            'start_mA': 0.0, 'stop_mA': 0.0, 'max_mA': 0.0, 'step_mA': 0.0,
            'custom_list_str': '',
        }
        if not params['name']:
            raise ValueError("Sample Name is required.")
        if not params['save_path']:
            raise ValueError("Choose a Save Location first.")
        if not os.path.isdir(params['save_path']):
            raise ValueError(f"Save Location does not exist:\n{params['save_path']}")
        if not params['k6221_visa'] or not params['k2182_visa']:
            raise ValueError("Select both VISA addresses (Scan).")
        if params['k6221_visa'] == params['k2182_visa']:
            raise ValueError("The 6221 and the 2182/2182A cannot share one VISA address.")

        def _num(key, label):
            try:
                val = float(self.entries[key].get().strip())
            except ValueError:
                raise ValueError(f"{label} must be a number.")
            if not math.isfinite(val):
                raise ValueError(f"{label} must be a finite number.")
            return val

        try:
            params['num_loops'] = int(self.entries["Loops"].get().strip())
        except ValueError:
            raise ValueError("Loops must be a whole number (1 or more).")
        params['compliance_v'] = _num("Compliance (V)", "Compliance (V)")
        validate_k6221_compliance(params['compliance_v'])
        params['delay_s'] = _num("Dwell Time (s)", "Dwell Time (s)")
        if params['delay_s'] < 0:
            raise ValueError("Dwell Time (s) cannot be negative.")

        custom_values = None
        if sweep_type == SWEEP_LINEAR:
            params['start_mA'] = _num("Start Current (mA)", "Start Current (mA)")
            params['stop_mA'] = _num("Stop Current (mA)", "Stop Current (mA)")
            params['step_mA'] = _num("Step Current (mA)", "Step Current (mA)")
            if params['step_mA'] <= 0:
                raise ValueError("Step Current must be greater than zero.")
        elif sweep_type in (SWEEP_NEG_MAX_TO_MAX, SWEEP_ZERO_TO_MAX, SWEEP_LOOP):
            params['max_mA'] = _num("Max Current (mA)", "Max Current (mA)")
            params['step_mA'] = _num("Step Current (mA)", "Step Current (mA)")
            if params['max_mA'] == 0:
                raise ValueError("Max Current must not be zero.")
            if params['step_mA'] <= 0:
                raise ValueError("Step Current must be greater than zero.")
        elif sweep_type == SWEEP_CUSTOM:
            params['custom_list_str'] = self.custom_list_text.get("1.0", tk.END)
            custom_values = parse_custom_list(params['custom_list_str'])

        points_mA = build_sweep_points(
            sweep_type,
            max_val=params['max_mA'],
            step_val=params['step_mA'],
            num_loops=params['num_loops'],
            custom_values=custom_values,
            start_val=params['start_mA'],
            stop_val=params['stop_mA'])
        points_A = points_mA * 1e-3
        check_sweep_limits(points_A, K6221_MAX_CURRENT_A, "A")
        params['max_abs_current_A'] = float(np.max(np.abs(points_A)))
        return params, points_A

    def set_ui_state(self, running: bool):
        self.is_running = running
        state = 'disabled' if running else 'normal'
        self.start_button.config(state=state)
        for key, w in self.entries.items():
            if key == "Save Location":
                continue  # always read-only; filled by Browse...
            w.config(state=state)
        self.custom_list_text.config(state=state)
        self.sweep_type_cb.config(state='disabled' if running else 'readonly')
        for cb in (self.k6221_cb, self.k2182_cb):
            if cb is not None:
                cb.config(state='disabled' if running else 'readonly')
        for w in (getattr(self, 'filter_2182_analog_cb', None),
                  getattr(self, 'filter_2182_digital_cb', None)):
            if w is not None:
                w.config(state=state)
        self.stop_button.config(state='normal' if running else 'disabled')

    def _scan_for_visa(self):
        if self.backend.rm is None:
            self.log("ERROR: PyVISA library missing.")
            return
        self.log("Scanning for VISA instruments...")
        resources = self.backend.rm.list_resources()
        if resources:
            self.log(f"Found: {resources}")
            self.k6221_cb['values'] = resources
            self.k2182_cb['values'] = resources
            for r in resources:
                if '6221' in r or _is_gpib_address(r, K6221_ADDRESS_HINT):
                    self.k6221_cb.set(r)
                if '2182' in r or _is_gpib_address(r, K2182_ADDRESS_HINT):
                    self.k2182_cb.set(r)
        else:
            self.log("No VISA instruments found.")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.entries["Save Location"].config(state='normal')
            self.entries["Save Location"].delete(0, 'end')
            self.entries["Save Location"].insert(0, path)
            self.entries["Save Location"].config(state='disabled')

    def _create_entry(
            self,
            parent,
            label_text,
            default_value,
            row,
            browse=False):
        label = ttk.Label(parent, text=f"{label_text}:")
        label.grid(
            row=row,
            column=0,
            sticky='w',
            padx=10,
            pady=3)
        entry = ttk.Entry(parent, font=self.FONT_BASE, width=30)
        entry.grid(
            row=row,
            column=1,
            sticky='ew',
            padx=10,
            pady=3,
            columnspan=2)
        entry.insert(0, default_value)
        self.entries[label_text] = entry
        if browse:
            btn = ttk.Button(
                parent,
                text="Browse...",
                style='Browse.TButton',
                command=self._browse_file_location)
            btn.grid(row=row, column=3, sticky='e', padx=(0, 10))
            entry.config(state='disabled')
        return (label, entry)

    def _create_combobox(self, parent, label_text, row):
        ttk.Label(
            parent,
            text=f"{label_text}:").grid(
            row=row,
            column=0,
            sticky='w',
            padx=10,
            pady=3)
        cb = ttk.Combobox(
            parent,
            font=self.FONT_BASE,
            state='readonly',
            style='TCombobox')
        cb.grid(row=row, column=1, sticky='ew', padx=10, pady=3, columnspan=3)
        return cb

    def _on_closing(self):
        if getattr(self, '_closing', False):
            return                    # already waiting for the instruments
        if self.is_running:
            if not messagebox.askyesno(
                    "Exit", "Experiment is running. Stop and exit?"):
                return
            # The worker takes the output off; it owns the instruments. A 2182
            # that does not answer holds it up for 30 s, so wait without
            # freezing the window and close when the 6221 has been read back.
            self._closing = True
            self._close_deadline = time.monotonic() + self.CLOSE_WAIT_S
            self.stop_experiment("window closing")
            self._poll_close_ready()
            return
        self._finish_close()

    def _poll_close_ready(self):
        t = self.measurement_thread
        if not self.is_running or t is None or not t.is_alive():
            self._finish_close()
            return
        if time.monotonic() >= self._close_deadline:
            self.log("CRITICAL: K6221 OUTPUT OFF NOT CONFIRMED - CHECK FRONT PANEL. "
                     "The worker has not finished its shutdown.")
            leave = messagebox.askyesno(
                "K6221 output may still be ON",
                f"The instruments did not finish shutting down within {self.CLOSE_WAIT_S:g} s, "
                "so the K6221 is NOT confirmed off.\n\n"
                "Check its front panel and press OUTPUT if the light is on.\n\n"
                "Yes: close the window anyway.\nNo: keep waiting.",
                icon='warning', default='no')
            if leave:
                self._finish_close(warned=t.is_alive())
                return
            self._close_deadline = time.monotonic() + self.CLOSE_WAIT_S
        self.root.after(100, self._poll_close_ready)

    def _cancel_pump(self):
        try:
            if self._pump_after_id is not None:
                self.root.after_cancel(self._pump_after_id)
        except Exception:
            pass

    def _finish_close(self, warned=False):
        self._closing = True
        self._cancel_pump()
        if self.is_running:
            try:
                self._process_queue()          # points the worker still queued
            except Exception as e:
                print(f"last points not saved: {e}")
        self._cancel_pump()           # _process_queue() may have set a new one
        try:
            self._keeper().finish()
        except Exception as e:        # the window must still close
            print(f"last rows not saved: {e}")
        problem = getattr(self, '_output_problem', "")
        if self.is_running:           # its DONE message was not processed
            unread = getattr(self.backend, 'off_problem', "")
            if not unread.startswith("not connected"):
                problem = unread or problem
        if problem and not warned:
            messagebox.showwarning(
                "K6221 output may still be ON",
                f"The K6221 is NOT confirmed off ({problem}).\n\n"
                "Check its front panel and press OUTPUT if the light is on.")
        self.root.destroy()


if __name__ == '__main__':
    if not PYVISA_AVAILABLE:
        messagebox.showerror(
            "Dependency Error",
            "PyVISA is not installed. Please run 'pip install pyvisa'.")
    else:
        root = tk.Tk()
        app = IV_GUI(root)
        root.mainloop()
