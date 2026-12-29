"""
Module: IV_K6517B_GUI.py
Purpose: GUI module for IV K6517B GUI v5.

v5.0 (05 Oct 2026) - sweep types, verified logic, hardened run path
  * Sweep types: "Start → Stop (linear)" (the original behaviour, still
    the default), "0 to Max", "Loop (0 → Max → 0 → -Max → 0)" and
    "Custom List" (volts, with a worked example shown in the box). The
    generator is a pure function shared with the K2400 I-V modules: Max is
    hit exactly, nothing overshoots, turnarounds carry no duplicate point,
    and "Loops" repeats the pattern.
  * FIX: the 6517B voltage source has two ranges, 100 V and 1000 V, and
    *RST leaves it on 100 V (reference manual p. 11-112). A sweep above
    100 V now selects the 1000 V range before the output is enabled;
    previously every point above 100 V was rejected by the instrument.
  * FIX: a reading pymeasure cannot parse (returns None) or an overflow
    (+9.9e37, manual p. 11-59) is recorded as NaN instead of crashing the
    worker with a TypeError on "voltage / resistance".
  * FIX: errors raised in the worker were logged with traceback.format_exc()
    from the GUI thread, which prints "NoneType: None"; the traceback is
    now formatted in the thread that caught it.
  * The worker thread owns the instrument from connect to shutdown on
    every exit path (finished, Stop, error). The ~7 s connect + zero
    correction no longer freezes the window, and Stop never calls into a
    VISA session the worker is still using.
  * No modal dialog during or after a run: completion and errors go to the
    console, the title banner and a beep.
"""

# ---------------------------------------------------------------------------
# WIRING (Keithley 6517B, source V / measure I):
#   Sample +   ->  V SOURCE HI (V+)
#   Sample -   ->  INPUT HI (I+, centre of the triax)
#   V SOURCE LO (V-)  ->  INPUT LO (I-), by an external wire. It is needed:
#     *RST opens the 6517B's internal link (METER-CONNECT, reference manual
#     p. 11-111) and this program does not close it again.
# Never move wires with the output on or in standby. Power off, discharge the
# sample outside the meter and short it first (INPUT limit: 250 V peak).
# ---------------------------------------------------------------------------

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, filedialog, messagebox, scrolledtext, Canvas
import threading
import queue
import math
import re
import numpy as np
import csv
import os
import time
import traceback
from datetime import datetime
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib as mpl
import runpy
from multiprocessing import Process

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

# --- Packages for Back end ---
try:
    import pyvisa
    from pymeasure.instruments.keithley import Keithley6517B
    from pyvisa.errors import VisaIOError
    PYMEASURE_AVAILABLE = True

except ImportError:
    pyvisa = None
    Keithley6517B = None
    VisaIOError = None
    PYMEASURE_AVAILABLE = False

# --- PYMEASURE 0.10 BLOCK (same in every program that uses PyMeasure) ---
try:
    from pymeasure.adapters import Adapter as _PyMeasureAdapter
    if not hasattr(_PyMeasureAdapter, "close"):     # only 0.10; 0.15 has its own
        def _close_adapter(adapter):
            if adapter.connection is not None:
                adapter.connection.close()
        _PyMeasureAdapter.close = _close_adapter

        # As in 0.15. The 0.10 one reads twice after a short reply (a timeout)
        # and never ends on a reply that is no number.
        def _check_errors(instrument):
            errors = []
            while True:
                err = instrument.values("SYST:ERR?")
                if int(err[0]) == 0:
                    return errors
                errors.append(err)
        from pymeasure.instruments import keithley as _pymeasure_keithley
        _pymeasure_keithley.Keithley2400.check_errors = _check_errors
        _pymeasure_keithley.Keithley6517B.check_errors = _check_errors
except Exception:       # PyMeasure missing: the program says so itself
    pass
# --- END OF PYMEASURE 0.10 BLOCK ---

# --- K6517B REPLY BLOCK (same in the 11 programs of the 6517B) ---
# On 23 and 29 Dec 2026 the lab 6517B sent characters twice: 'KKEITHHLEY',
# '++22.644167E+09'. A doubled digit is still a number: 5.4e3 ohm was saved as
# 5.4e33. With a line feed as terminator, the way Scan & Identify always opened
# it, 0 of 40 replies were damaged; without it 40 of 40. Why is not known, so
# the replies are checked as well.
K6517B_LINE_END = {"read_termination": "\n", "write_termination": "\n"}
_K6517B_NAME = re.compile(r"KEITHLEY INSTRUMENTS INC\.,\s*MODEL 6517[AB]?\b")
# '+2.644167E+09NOHM': 7 digits at most, 2 in the exponent, a status letter.
_K6517B_READING = re.compile(
    r"[+-]?(?=[\d.]{2,8}E)\d+\.\d*E[+-]\d\d([A-Z]?(OHMS?|ADC|VDC|COUL))?")


def name_6517b(ask):
    """(name, '') for a 6517B whose name comes clean 5 times in a row, else
    (last answer, what is wrong). ask() returns the answer to *IDN?."""
    name = first = None
    try:
        for _ in range(5):
            name = str(ask() or "").strip()
            first = first or name
            if name != first or not _K6517B_NAME.match(name.upper()):
                break
        else:
            return name, ""
    except Exception:
        name = "no reply"         # so not known to be a 6517B
    if "6517" in re.sub(r"(.)\1+", r"\1", name):
        return name, (f"answered {name!r}. This is the 6517B, but its replies arrive damaged. "
                      "The address is right: check the GPIB cables and the USB-GPIB adapter")
    return name, f"answered {name!r}, not a Keithley 6517B (check for swapped VISA addresses)"


def check_6517b_reading(reply):
    """Raise ValueError, a missed reading, if characters came twice."""
    field = str(reply).split(",")[0].strip().upper()
    if not (_K6517B_READING.fullmatch(field) or field in ("9.9E37", "+9.9E37", "-9.9E37")):
        raise ValueError(f"not a 6517B reading: {reply!r}")


def check_6517b_source(ask, session, tries=1):
    """Raise ConnectionError if the voltage source is off, ValueError if the
    6517B does not say. ask(question) returns the answer.

    No device clear while the source is on: in all 4 lab runs of 29 Dec 2026
    with one, the source was off right after it. Only a 6517B that does not
    answer this question either gets one; tries=2 then asks once more."""
    try:
        reply, late = "", False
        for _ in range(4):
            reply = str(session.read() if late else ask(":OUTP?")).strip().upper()
            if reply in ("1", "ON"):
                return
            if reply in ("0", "OFF"):
                raise ConnectionError(
                    "the 6517B output is OFF (power cut or link reset?); stop and start the run")
            # Anything but a doubled 0 or 1 is a late reply to an earlier
            # question: the answer to this one is still to be read.
            late = reply not in ("00", "11", "")
    except ConnectionError:
        raise
    except Exception:
        normal, session.timeout = session.timeout, 2000    # it may be dead
        try:
            session.clear()
            time.sleep(0.2)
        finally:
            session.timeout = normal
        if tries > 1:
            return check_6517b_source(ask, session, tries - 1)
        raise
    raise ValueError(f":OUTP? was answered with {reply!r}")


def confirm_6517b_source_on(ask, session):
    """Right after OUTPUT ON: asks up to 3 times, 0.3 s apart, as the quick fix
    that worked in the lab does. Raises if the source is still off."""
    for left in (2, 1, 0):
        time.sleep(0.3)
        try:
            return check_6517b_source(ask, session)
        except ConnectionError as e:
            if not left:
                raise ConnectionError(
                    "The 6517B was told to switch its voltage source ON, but its output is OFF "
                    "(:OUTP? = 0). The run was not started.") from e
# --- END OF K6517B REPLY BLOCK ---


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
        # Go up 3 levels: High_Resistance -> k6517b -> keithley -> pica
        plotter_path = os.path.join(
            script_dir,
            "..", "..", "..", "utils", "PlotterUtil_GUI.py")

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
        # Go up 3 levels: High_Resistance -> k6517b -> keithley -> pica
        scanner_path = os.path.join(
            script_dir,
            "..", "..", "..", "utils", "GPIB_Instrument_Scanner_GUI.py")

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
        scanner_path = os.path.join(script_dir, "..", "..", "..", "utils", "VISA_Instrument_Scanner_GUI.py")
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
# The same code is carried by IV_K2400_GUI.py and IV_K2400_K2182_GUI.py.)
# ===============================================================================

SWEEP_LINEAR = "Start → Stop (linear)"
SWEEP_ZERO_TO_MAX = "0 to Max"
SWEEP_LOOP = "Loop (0 → Max → 0 → -Max → 0)"
SWEEP_CUSTOM = "Custom List"
SWEEP_TYPES = (SWEEP_LINEAR, SWEEP_ZERO_TO_MAX, SWEEP_LOOP, SWEEP_CUSTOM)

# Keithley 6517B voltage source: +/-1000 V on the 1000 V range, +/-100 V
# on the 100 V range (reference manual p. 11-112, :SOURce:VOLTage:RANGe).
K6517B_MAX_VOLTAGE_V = 1000.0
K6517B_LOW_RANGE_V = 100.0
HV_RAMP_STEP_V = 10.0
HV_RAMP_DWELL_S = 0.05
# A reading of 9.9e37 or more is the 6517B overflow code (manual p. 11-59:
# "An overflow reading reads as +9.9e37"; zero-check reads +9.91E37).
K6517B_OVERFLOW = 9.9e37


def is_6517b_overflow(reply):
    """True for +9.9E37, which comes as a bare number without a unit (6517B
    reference manual, p. 11-59). +9.91E37 is zero check: not an overflow."""
    try:
        return 9.895e37 < abs(float(str(reply).split(",")[0])) < 9.905e37
    except ValueError:
        return False


def _is_gpib_address(resource, hint):
    """True if resource is on the GPIB primary address named in hint, such
    as "::19::" or "::23::INSTR", on any board. Secondary-address copies
    (board::primary::secondary::INSTR), which a Lakeshore answers on, are
    not a match."""
    want = [part for part in hint.split("::") if part.isdigit()][:1]
    parts = resource.split("::")
    return (len(parts) == 3 and parts[0].upper().startswith("GPIB")
            and parts[1:2] == want)


def _sanitize_sample_name(name):
    """Sanitize sample name for safe filename construction."""
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', str(name).strip()).strip('._')
    return cleaned or "sample"


def compute_voltage_ramp(start_v, target_v, step_v=HV_RAMP_STEP_V):
    """Build a safe stepped voltage trajectory from start_v to target_v (<= step_v/step)."""
    start_v = float(start_v)
    target_v = float(target_v)
    step_v = float(step_v)
    if not (math.isfinite(start_v) and math.isfinite(target_v)):
        raise ValueError(f"Ramp voltages must be finite: {start_v!r} -> {target_v!r}.")
    if abs(start_v) > K6517B_MAX_VOLTAGE_V or abs(target_v) > K6517B_MAX_VOLTAGE_V:
        raise ValueError(
            f"Voltage exceeds Keithley 6517B limit (±{K6517B_MAX_VOLTAGE_V:g} V).")
    if not math.isfinite(step_v) or step_v <= 0:
        raise ValueError(f"Ramp step must be positive and finite, got {step_v!r}.")
    delta = target_v - start_v
    if delta == 0.0:
        return [target_v]
    n_steps = max(1, int(math.ceil(abs(delta) / step_v)))
    steps = [start_v + delta * (k / n_steps) for k in range(1, n_steps)]
    steps.append(target_v)
    return steps


# --- K6517B ZERO CORRECTION BLOCK (same in the 8 programs that use it) ---
ZERO_CORRECTION_TIMEOUT_MS = 3000     # both answers normally come within 0.2 s


def _ask_6517b_briefly(keithley, question):
    """One question with a short timeout. After a miss a late reply is dropped,
    so that it cannot disturb the next question."""
    session = getattr(getattr(keithley, "adapter", None), "connection", None)
    old = getattr(session, "timeout", None)
    try:
        if isinstance(old, (int, float)) and old > ZERO_CORRECTION_TIMEOUT_MS:
            session.timeout = ZERO_CORRECTION_TIMEOUT_MS
        return str(keithley.ask(question)).strip()
    except Exception:
        try:
            session.clear()
            time.sleep(0.2)
        except Exception:
            pass
        raise
    finally:
        try:
            if session.timeout != old:
                session.timeout = old
        except Exception:
            pass


def acquire_zero_correction(keithley):
    """Take one reading, then acquire it as the zero value. Zero check must be on.
    Returns '' or why there was no reading.

    *RST leaves the 6517B idle. Without a reading there is nothing to acquire
    and it answers error -200 (lab 6517B, 28 Dec 2026). The value read here is
    not used. If it does not come, the start goes on as before."""
    missed = ""
    try:
        _ask_6517b_briefly(keithley, ':READ?')
    except Exception as e:
        missed = f"no reading with zero check on: {e}"
    keithley.write(':SYSTem:ZCORrect:ACQuire')
    return missed


def zero_correction_problem(keithley, missed=""):
    """'' if the 6517B accepted the zero correction, else what is wrong. After
    a missed reading it is not asked: a silent meter must not hold up Stop."""
    errors = [missed] if missed else []
    try:
        while not missed and len(errors) < 10:
            reply = _ask_6517b_briefly(keithley, ':SYSTem:ERRor?')
            code, _, text = reply.partition(',')
            if '"' not in text:                # a reading, not an error message
                raise ValueError(f"odd reply {reply!r}")
            if int(code) == 0:
                break
            errors.append(reply)
    except Exception as e:
        errors.append(f"error queue not read: {e}")
    return "; ".join(errors)


ZERO_CORRECTION_WARNING = (
    "WARNING: zero correction was NOT confirmed ({}). The run goes on; very small "
    "currents may include the meter's own offset.")
# --- END OF K6517B ZERO CORRECTION BLOCK ---


def _drop_late_reply(keithley):
    """In a shutdown: a reading that came after its timeout is still in the 6517B
    and would answer the next question. Only at 0 V: the clear may switch the
    source off (see check_6517b_source)."""
    try:
        keithley.adapter.connection.clear()
        time.sleep(0.2)
    except Exception:
        pass                      # a dead link is reported by the shutdown itself


def _readback_output_off(inst):
    """Query :OUTP? if supported to confirm HV output is OFF."""
    query_fn = getattr(inst, "ask", None) or getattr(inst, "query", None)
    if not callable(query_fn):
        return True
    try:
        resp = str(query_fn(":OUTP?")).strip().upper()
    except Exception:
        return False
    # Nothing else is proof: a late ':SOUR:VOLT?' answer is 0.0000000E+00.
    return resp in ("0", "OFF")

# Shown inside the custom-list box the first time "Custom List" is chosen,
# so the expected format is visible without reading a manual. It is a valid
# list: a full loop with fine steps near zero and coarse steps at the top.
CUSTOM_LIST_EXAMPLE = (
    "0, 1, 2, 5, 10, 20, 50, 100,\n"
    "50, 20, 10, 5, 2, 1, 0,\n"
    "-1, -2, -5, -10, -20, -50, -100,\n"
    "-50, -20, -10, -5, -2, -1, 0")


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
    if not (math.isfinite(step) and math.isfinite(target)):
        raise ValueError("Max and Step must be finite numbers.")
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


def build_sweep_points(sweep_type, max_val=0.0, step_val=0.0, num_loops=1,
                       custom_values=None, start_val=0.0, stop_val=0.0,
                       num_points=0):
    """Return the ordered list of source set-points for one run.

    sweep_type   one of SWEEP_TYPES
    max_val      end value for "0 to Max" / turning value for "Loop"
    step_val     step magnitude for those two modes
    num_loops    how many times the whole pattern is repeated (>= 1)
    custom_values  list of floats for "Custom List" (already parsed)
    start_val, stop_val, num_points   for "Start → Stop (linear)"

    Values are returned in the unit they were given in. The caller applies
    the hardware limit check (see check_sweep_limits).
    """
    try:
        loops = int(num_loops)
    except (TypeError, ValueError):
        raise ValueError("Loops must be a whole number of 1 or more.")
    if loops < 1:
        raise ValueError("Loops must be 1 or more.")

    if sweep_type == SWEEP_LINEAR:
        try:
            n = int(num_points)
        except (TypeError, ValueError):
            raise ValueError("No. of Points must be a whole number.")
        if n < 2:
            raise ValueError("No. of Points must be 2 or more.")
        s_val = float(start_val)
        e_val = float(stop_val)
        if not (math.isfinite(s_val) and math.isfinite(e_val)):
            raise ValueError("Start and Stop values must be finite numbers.")
        base = list(np.linspace(s_val, e_val, n))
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
    """Raise ValueError if any point is non-finite or |point| exceeds the hardware limit."""
    if len(points) == 0:
        raise ValueError("The sweep contains no points.")
    arr = np.asarray(points, dtype=float)
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"Sweep contains non-finite {unit_name} values.")
    worst = float(np.max(np.abs(arr)))
    if not math.isfinite(worst) or worst > limit:
        raise ValueError(
            f"Sweep reaches {worst:g} {unit_name}, above the instrument "
            f"limit of {limit:g} {unit_name}.")


def source_range_for(max_abs_voltage):
    """100 V range when every point fits in it, else the 1000 V range."""
    return K6517B_LOW_RANGE_V if abs(max_abs_voltage) <= K6517B_LOW_RANGE_V \
        else K6517B_MAX_VOLTAGE_V


# -------------------------------------------------------------------------------
# --- REAL INSTRUMENT BACKEND ---
# The setup and measurement logic from the V5 Core script is kept here.
# -------------------------------------------------------------------------------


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


class Keithley6517B_Backend:
    """
    Backend communication with a real Keithley 6517B.
    Every method is called from the worker thread only; the GUI thread
    never touches the instrument.
    """

    _source_step_v = 0.05

    def __init__(self):
        self.keithley = None
        self.is_connected = False
        self._current_voltage = 0.0
        self._log = print
        self.last_shutdown_confirmed = True
        self.last_shutdown_message = ""
        if not PYMEASURE_AVAILABLE:
            raise ImportError(
                "PyMeasure or PyVISA is not installed. Please run 'pip install pymeasure'.")

    def initialize_instruments(self, parameters, log=print):
        """
        Connects to the instrument, verifies *IDN?, performs the zero-check
        sequence (V5 Core methodology), selects the source range for the sweep
        and enables the output at 0 V.
        parameters['keithley_visa']     VISA address
        parameters['max_abs_voltage']   largest |V| of the sweep
        """
        log(f"--- [Backend] Initializing Instrument at {parameters['keithley_visa']} ---")
        self._log = log
        # "Not confirmed off" from the run before stays until a shutdown is confirmed.
        if self.last_shutdown_confirmed:
            self.last_shutdown_message = ""
        try:
            self.keithley = Keithley6517B(
                parameters['keithley_visa'], timeout=20000, **K6517B_LINE_END)
            idn, wrong_name = name_6517b(lambda: self.keithley.id)
            if wrong_name:
                # Not ours: close it without sending it a ramp or OUTPUT OFF.
                wrong, self.keithley = self.keithley, None
                try:
                    wrong.adapter.close()
                except Exception:
                    pass
                raise ConnectionError(
                    f"Instrument at {parameters['keithley_visa']} {wrong_name}. "
                    "Aborting before *RST / HV.")
            log(f"  Successfully connected to: {idn}")

            # --- Configure Measurement and Perform Zero Correction (V5 Core Logic) ---
            log("  Configuring instrument and performing zero correction...")
            self.keithley.reset()
            # Resistance function with the 6517B's own V-source: after *RST
            # :SENS:RES:VSControl is MANual (manual p. 11-100), so the sweep
            # voltages written below are the ones used for R = V / I.
            self.keithley.measure_resistance()

            # --- Perform Zero Correction Sequence ---
            log("  Starting zero correction procedure...")
            time.sleep(1)  # Reduced wait time for GUI responsiveness

            # 1. Enable Zero Check
            log("    Step 1/4: Enabling Zero Check mode...")
            self.keithley.write(':SYSTem:ZCHeck ON')  # type: ignore
            time.sleep(2)

            # 2. Acquire the zero measurement
            log("    Step 2/4: Acquiring zero correction value...")
            missed = acquire_zero_correction(self.keithley)
            time.sleep(2)  # Allow time for acquisition

            # 3. Disable Zero Check
            log("    Step 3/4: Disabling Zero Check mode...")
            self.keithley.write(':SYSTem:ZCHeck OFF')  # type: ignore
            time.sleep(1)

            # 4. Enable Zero Correct
            log("    Step 4/4: Enabling Zero Correction for all measurements.")
            self.keithley.write(':SYSTem:ZCORrect ON')  # type: ignore
            time.sleep(1)
            problem = zero_correction_problem(self.keithley, missed)
            log("  " + (ZERO_CORRECTION_WARNING.format(problem) if problem
                        else "Zero Correction Complete."))

            # Set resistance integration rate (and keep current_nplc synced for V5 compatibility)
            self.keithley.resistance_nplc = 1
            self.keithley.current_nplc = 1

            # Source range: *RST leaves 100 V; anything above needs 1000 V.
            rng = source_range_for(parameters.get('max_abs_voltage', 0.0))
            self.keithley.write(f':SOURce:VOLTage:RANGe {rng:g}')
            self._source_step_v = 0.005 if rng <= K6517B_LOW_RANGE_V else 0.05
            log(f"  Voltage source range: {rng:g} V")

            # Output ON at 0 V, never at the first set-point.
            self.keithley.source_voltage = 0
            self._current_voltage = 0.0
            self.keithley.enable_source()
            confirm_6517b_source_on(self.keithley.ask, self.keithley.adapter.connection)

            self.is_connected = True
            log("--- [Backend] Instrument Initialized and Ready (output ON at 0 V) ---")

        except Exception as e:
            if VisaIOError is not None and isinstance(e, VisaIOError):
                log(f"  [VISA Connection Error] Could not connect. Details: {e}")
                self.close_instruments(log)
                raise ConnectionError(
                    "Could not connect to Keithley 6517B.\nCheck address and connections.") from e
            log(f"  [Unexpected Error] during initialization. Details: {e}")
            self.close_instruments(log)
            raise

    def set_voltage(self, voltage, step_v=HV_RAMP_STEP_V, dwell_s=HV_RAMP_DWELL_S,
                    stop_event=None):
        """Steps the voltage source safely (<= 10 V/step) from _current_voltage to voltage.

        Returns True when target voltage is reached, False if interrupted by stop_event.
        """
        if not self.is_connected:
            raise ConnectionError("Instrument not connected.")
        target_v = float(voltage)
        steps = compute_voltage_ramp(self._current_voltage, target_v, step_v=step_v)
        for v in steps:
            if stop_event is not None and stop_event.is_set():
                return False
            self.keithley.source_voltage = v
            self._current_voltage = v
            if dwell_s > 0 and v != target_v:
                if stop_event is not None:
                    if stop_event.wait(dwell_s):
                        return False
                else:
                    time.sleep(dwell_s)
        return True

    def _read_resistance(self):
        """NaN for an overflow; ValueError (a missed reading) for a reply that
        is no reading. PyMeasure raises or gives None for both, so its raw
        reply is kept to tell them apart."""
        raw = []

        def keep(reply):
            raw.append(reply)
            return reply
        # PyMeasure 0.15 calls this on the instrument, 0.10 on its adapter.
        hooks = [h for h in (self.keithley, getattr(self.keithley, "adapter", None)) if h is not None]
        for hook in hooks:
            hook.preprocess_reply = keep
        try:
            value = self.keithley.resistance
        except (TypeError, IndexError):
            value = None
            raw = raw or ["?"]
        finally:
            for hook in hooks:
                hook.preprocess_reply = None
        if value is None and raw and not is_6517b_overflow(raw[-1]):
            raise ValueError(f"not a 6517B reading: {raw[-1]!r}")
        if raw:
            check_6517b_reading(raw[-1])
        # After a power cut the 6517B wakes up in its volts function; the unit
        # is in the reply, so volts are never saved as ohms.
        unit = str(raw[-1]).split(",")[0].upper() if raw else ""
        if any(u in unit for u in ("VDC", "ADC", "COUL")):
            raise ValueError(f"the 6517B is not measuring resistance any more: {raw[-1]!r}")
        return float(value) if value is not None else float('nan')

    def _read_point(self):
        """-> (source voltage read back, resistance)."""
        voltage = self.keithley.source_voltage
        if isinstance(voltage, (list, str)):          # a late reading, not a voltage
            raise ValueError(f"not a 6517B source voltage: {voltage!r}")
        voltage = float(voltage) if voltage is not None else float('nan')
        # A doubled digit is still a number. The source has steps of 5 mV on its
        # 100 V range and 50 mV on 1000 V. "not <=": NaN is refused too.
        if not abs(voltage - self._current_voltage) <= (
                1.2 * self._source_step_v + 1e-3 * abs(self._current_voltage)):
            raise ValueError(f"the 6517B gives {voltage:g} V as its source voltage, "
                             f"{self._current_voltage:g} V was set")
        return voltage, self._read_resistance()

    def get_measurement(self, stop_event=None):
        """
        Reads resistance and derives current, mirroring the V5 Core script.
        Returns (resistance, current, voltage). An overflow (>= 9.9e37) comes
        back as NaN. A late or damaged reply is asked for once more; a second
        miss is raised, and the run ends with the output off.
        """
        if not self.is_connected:
            raise ConnectionError("Instrument not connected.")

        try:
            voltage, resistance = self._read_point()
        except Exception as e:
            if stop_event is not None and stop_event.is_set():
                raise
            self._log(f"  WARNING: 6517B read miss ({e}). Asking once more...")
            # After a power cut the output is off and a reading would look real.
            check_6517b_source(
                self.keithley.ask, self.keithley.adapter.connection, tries=2)
            if stop_event is not None and stop_event.is_set():
                raise
            voltage, resistance = self._read_point()
        if abs(resistance) >= K6517B_OVERFLOW:
            resistance = float('nan')

        if np.isfinite(resistance) and resistance != 0:
            current = voltage / resistance
        else:
            current = float('nan')
        return resistance, current, voltage

    def measure_at_voltage(self, voltage, delay_s, wait=time.sleep, stop_event=None):
        """Ramp to voltage in <= 10 V steps, settle for delay_s, then read.

        wait(seconds) defaults to time.sleep; the GUI passes
        threading.Event.wait so Stop interrupts both multi-step HV ramping
        and the settling delay. If Stop is requested nothing is read and
        None is returned.
        """
        if not self.set_voltage(voltage, stop_event=stop_event):
            return None
        if delay_s > 0 and wait(delay_s):
            return None
        return self.get_measurement(stop_event=stop_event)

    def close_instruments(self, log=print):
        """Safely ramps HV down to 0 V (<= 10 V/step), shuts down, enables Zero Check,
        verifies :OUTP?, and closes the VISA adapter. Never raises."""
        inst, self.keithley = self.keithley, None
        was_connected = self.is_connected
        start_v = self._current_voltage
        self.is_connected = False
        self._current_voltage = 0.0
        if inst is None:
            return      # nothing to switch off: keep the result of the last shutdown
        log("--- [Backend] Closing instrument connection. ---")
        confirmed = False
        msg = ""
        try:
            if was_connected and start_v != 0.0:
                log(f"  Ramping voltage source from {start_v:g} V down to 0 V...")
                for v in compute_voltage_ramp(start_v, 0.0, step_v=HV_RAMP_STEP_V):
                    inst.source_voltage = v
                    if HV_RAMP_DWELL_S > 0 and v != 0.0:
                        time.sleep(HV_RAMP_DWELL_S)
            _drop_late_reply(inst)
            log("  Shutting down voltage source...")
            inst.shutdown()
            try:
                inst.write(":SYST:ZCH ON")
            except Exception:
                pass
            if _readback_output_off(inst):
                confirmed = True
                msg = "Voltage source OFF and Zero Check ON. Instrument is safe."
                log("  " + msg)
            else:
                confirmed = False
                msg = ("CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED (:OUTP?) — "
                       "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!")
                log("  " + msg)
        except Exception as e:
            log(f"  Warning: Could not gracefully shut down instrument. Error: {e}")
            lev_ok = False
            off_ok = False
            try:
                inst.write(":SOUR:VOLT:LEV 0")
                lev_ok = True
            except Exception:
                pass
            try:
                inst.write("OUTPUT OFF")
                off_ok = True
            except Exception:
                pass
            try:
                inst.write(":OUTP OFF")
                off_ok = True
            except Exception:
                pass
            try:
                inst.write(":SYST:ZCH ON")
            except Exception:
                pass
            _drop_late_reply(inst)       # shutdown() may have left a reply unread
            if lev_ok and off_ok and _readback_output_off(inst):
                confirmed = True
                msg = "Output forced OFF via raw SCPI fallback."
                log("  " + msg)
            else:
                confirmed = False
                msg = ("CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                       f"TURN OFF KEITHLEY 6517B MANUALLY! ({e})")
                log("  " + msg)
        finally:
            adapter = getattr(inst, "adapter", None)
            if adapter is not None:
                try:
                    adapter.close()
                except Exception:
                    pass
            self.last_shutdown_confirmed = confirmed
            self.last_shutdown_message = msg

# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class HighResistanceIV_GUI:
    """The main GUI application class (Front End)."""
    PROGRAM_VERSION = "5.0"
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible
    BASE_TITLE = "Keithley 6517B: High Resistance I-V Measurement"
    LOGO_FILE_PATH = _pica_logo_path()

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_BLUE = '#BA6B5E'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#EF233C'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_GRAPH_BG = '#F4EFEA'
    FONT_SIZE_BASE = 11
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SUB_LABEL = ('Segoe UI', FONT_SIZE_BASE - 2)
    FONT_HINT = ('Segoe UI', FONT_SIZE_BASE - 2, 'italic')
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_CONSOLE = ('Consolas', 10)

    def __init__(self, root):
        self.root = root
        self.root.title(self.BASE_TITLE)
        self.root.geometry("1550x900")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1200, 800)

        self.is_running = False
        self.start_time = None
        self.logo_image = None  # Attribute to hold the logo image reference
        try:
            self.backend = Keithley6517B_Backend()
        except Exception as e:
            messagebox.showerror(
                "Backend Error",
                f"Could not initialize the backend.\nError: {e}\n\n"
                "Please ensure PyMeasure and NI-VISA are installed correctly.")
            self.backend = None
        self.file_location_path = ""
        self.data_filepath = None
        self.params = {}
        self.data_storage = {
            'time': [],
            'voltage_applied': [],
            'current_measured': [],
            'resistance': []}
        self.voltage_list = np.array([])
        self.data_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.measurement_thread = None
        self._pump_after_id = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._on_sweep_type_change()

    def setup_styles(self):
        """Configures ttk styles and Matplotlib for a modern look."""
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure('Hint.TLabel', font=self.FONT_HINT)
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                8),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor='none')
        style.map(
            'TButton',
            background=[('active', self.CLR_ACCENT_GOLD),
                        ('hover', self.CLR_ACCENT_GOLD)],
            foreground=[('active', self.CLR_TEXT_DARK),
                        ('hover', self.CLR_TEXT_DARK)]
        )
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
        mpl.rcParams['font.family'] = 'Segoe UI'
        mpl.rcParams['font.size'] = self.FONT_SIZE_BASE
        mpl.rcParams['axes.titlesize'] = self.FONT_SIZE_BASE + 4
        mpl.rcParams['axes.labelsize'] = self.FONT_SIZE_BASE + 2

    def create_widgets(self):
        """Lays out the main frames and populates them with widgets."""
        self.create_header()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        # FIX: pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)

        # --- Make the left panel scrollable ---
        canvas = Canvas(
            left_panel_container,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            left_panel_container,
            orient="vertical",
            command=canvas.yview)
        # This is the frame that will be scrolled
        scrollable_frame = ttk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        window_id = canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        # Keep the inner frame exactly as wide as the canvas viewport, so
        # widgets are never clipped on the right edge (they reflow instead),
        # and remember the frame so the sash logic can measure its true width.
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = scrollable_frame

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        right_panel = tk.Frame(self.main_pane, bg='white')
        self.main_pane.add(right_panel, weight=1)  # More weight for the graph panel

        # Create the console frame first to initialize the logger, but don't pack it yet.
        console_pane = self.create_console_frame(scrollable_frame)

        # Create and populate the top frame, which can now safely log messages.
        self.create_info_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)

        # Pack the console last so it appears at the bottom of the scroll area.
        console_pane.pack(pady=5, padx=10, fill='x')

        self.create_graph_frame(right_panel)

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

    def create_header(self):
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')

        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')

        # --- Plotter Launch Button ---
        plotter_button = ttk.Button(
            header_frame,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)

        Label(
            header_frame,
            text="Keithley 6517B: High Resistance I-V Sweep",
            bg=self.CLR_HEADER,
            fg=self.CLR_ACCENT_GOLD,
            font=font_title_main).pack(
            side='left',
            padx=20,
            pady=10)

        # --- GPIB Scanner Launch Button ---
        gpib_button = ttk.Button(
            header_frame,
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
            header_frame, text=_vs_icon, style=_vs_style,
            command=lambda: launch_visa_scanner(needed=('Keithley 6517B',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            header_frame,
            text=f"Version: {self.PROGRAM_VERSION}",
            bg=self.CLR_HEADER,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_SUB_LABEL).pack(
            side='right',
            padx=20,
            pady=10)

    def create_info_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Information',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=(10, 10), padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(
            frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=15, pady=10)

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                              Image.Resampling.LANCZOS)
                # IMPORTANT: Keep a reference to the image to prevent it from
                # being garbage collected
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    image=self.logo_image)
            except Exception as e:
                self.log(f"ERROR: Failed to load logo. {e}")
                logo_canvas.create_text(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    text="LOGO\nERROR",
                    font=self.FONT_BASE,
                    fill=self.CLR_FG_LIGHT,
                    justify='center')
        else:
            self.log(f"Warning: Logo not found at '{self.LOGO_FILE_PATH}'")
            logo_canvas.create_text(
                self.LOGO_SIZE / 2,
                self.LOGO_SIZE / 2,
                text="LOGO\nMISSING",
                font=self.FONT_BASE,
                fill=self.CLR_FG_LIGHT,
                justify='center')

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 1, 'bold')
        info_label = ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_BG_DARK)
        info_label.grid(
            row=0,
            column=1,
            padx=10,
            pady=(
                10,
                0),
            sticky='sw')
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_BG_DARK).grid(
            row=1,
            column=1,
            padx=10,
            sticky='nw')

        ttk.Separator(
            frame,
            orient='horizontal').grid(
            row=2,
            column=1,
            sticky='ew',
            padx=10,
            pady=8)

        details_text = ("Program Name: I-V Sweep\n"
                        "Instrument: Keithley 6517B Electrometer\n"
                        "Measurement Range: 1 Ω to 10 PΩ (10¹⁶ Ω)")
        ttk.Label(
            frame,
            text=details_text,
            justify='left').grid(
            row=3,
            column=0,
            columnspan=2,
            padx=15,
            pady=(
                0,
                10),
            sticky='w')

    def create_input_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Experiment Parameters',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=10, padx=10, fill='x')
        for i in range(4):
            frame.grid_columnconfigure(i, weight=1)

        self.entries = {}
        pady_val = (5, 5)
        row = 0

        Label(
            frame, bg=self.CLR_BG_DARK,
            text="Sample Name:").grid(
            row=row, column=0, columnspan=4, padx=10, pady=pady_val, sticky='w')
        row += 1
        self.entries["Sample Name"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=row, column=0, columnspan=4, padx=10, pady=(0, 10), sticky='ew')
        row += 1

        # --- Sweep type ---
        Label(frame, bg=self.CLR_BG_DARK, text="Sweep Type:").grid(
            row=row, column=0, columnspan=4, padx=10, pady=pady_val, sticky='w')
        row += 1
        # Explicit master: a StringVar without one binds to Tk's default
        # root, which may belong to another window in the same process.
        self.sweep_type_var = tk.StringVar(master=self.root)
        self.sweep_type_cb = ttk.Combobox(
            frame,
            textvariable=self.sweep_type_var,
            state='readonly',
            font=self.FONT_BASE,
            values=list(SWEEP_TYPES))
        self.sweep_type_cb.grid(
            row=row, column=0, columnspan=4, padx=10, pady=(0, 10), sticky='ew')
        self.sweep_type_cb.set(SWEEP_LINEAR)
        self.sweep_type_cb.bind("<<ComboboxSelected>>", self._on_sweep_type_change)
        row += 1

        # --- Linear: Start / Stop / Points  (one row, shown for "linear") ---
        self._linear_widgets = []
        lbl = Label(frame, bg=self.CLR_BG_DARK, text="Start V:")
        lbl.grid(row=row, column=0, padx=(10, 0), pady=pady_val, sticky='w')
        self.entries["Start V"] = Entry(frame, font=self.FONT_BASE, width=8)
        self.entries["Start V"].grid(row=row, column=1, padx=(0, 10), pady=pady_val, sticky='w')
        lbl2 = Label(frame, bg=self.CLR_BG_DARK, text="Stop V:")
        lbl2.grid(row=row, column=2, padx=(10, 0), pady=pady_val, sticky='w')
        self.entries["Stop V"] = Entry(frame, font=self.FONT_BASE, width=8)
        self.entries["Stop V"].grid(row=row, column=3, padx=(0, 10), pady=pady_val, sticky='w')
        self._linear_widgets += [lbl, self.entries["Start V"], lbl2, self.entries["Stop V"]]
        row += 1
        lbl3 = Label(frame, bg=self.CLR_BG_DARK, text="No. of Points:")
        lbl3.grid(row=row, column=0, padx=(10, 0), pady=pady_val, sticky='w')
        self.entries["Steps"] = Entry(frame, font=self.FONT_BASE, width=8)
        self.entries["Steps"].grid(row=row, column=1, padx=(0, 10), pady=pady_val, sticky='w')
        self._linear_widgets += [lbl3, self.entries["Steps"]]
        self._linear_row_points = row
        row += 1

        # --- 0 to Max / Loop: Max V / Step V ---
        self._maxstep_widgets = []
        lbl4 = Label(frame, bg=self.CLR_BG_DARK, text="Max V:")
        lbl4.grid(row=row, column=0, padx=(10, 0), pady=pady_val, sticky='w')
        self.entries["Max V"] = Entry(frame, font=self.FONT_BASE, width=8)
        self.entries["Max V"].grid(row=row, column=1, padx=(0, 10), pady=pady_val, sticky='w')
        lbl5 = Label(frame, bg=self.CLR_BG_DARK, text="Step V:")
        lbl5.grid(row=row, column=2, padx=(10, 0), pady=pady_val, sticky='w')
        self.entries["Step V"] = Entry(frame, font=self.FONT_BASE, width=8)
        self.entries["Step V"].grid(row=row, column=3, padx=(0, 10), pady=pady_val, sticky='w')
        self._maxstep_widgets += [lbl4, self.entries["Max V"], lbl5, self.entries["Step V"]]
        row += 1

        # --- Custom list ---
        self.custom_list_label = Label(frame, bg=self.CLR_BG_DARK, text="Custom Voltage List (V):")
        self.custom_list_label.grid(
            row=row, column=0, columnspan=4, padx=10, pady=(5, 0), sticky='w')
        row += 1
        self.custom_list_hint = ttk.Label(
            frame,
            style='Hint.TLabel',
            text=("Separate values with commas, spaces or new lines. "
                  "Points are sourced in the order written, e.g.\n"
                  "0, 1, 2, 5, 10, 5, 2, 1, 0, -1, -2, -5, -10, -5, -2, -1, 0"),
            wraplength=self.LEFT_PANEL_WIDTH - 60,
            justify='left')
        self.custom_list_hint.grid(
            row=row, column=0, columnspan=4, padx=10, sticky='w')
        row += 1
        self.custom_list_text = scrolledtext.ScrolledText(
            frame, height=5, font=self.FONT_BASE, wrap='word')
        self.custom_list_text.grid(
            row=row, column=0, columnspan=4, padx=10, pady=(0, 5), sticky='ew')
        row += 1

        # --- Loops / Delay (all sweep types) ---
        Label(frame, bg=self.CLR_BG_DARK, text="Loops:").grid(
            row=row, column=0, padx=(10, 0), pady=pady_val, sticky='w')
        self.entries["Loops"] = Entry(frame, font=self.FONT_BASE, width=8)
        self.entries["Loops"].grid(row=row, column=1, padx=(0, 10), pady=pady_val, sticky='w')
        self.entries["Loops"].insert(0, "1")
        Label(frame, bg=self.CLR_BG_DARK, text="Delay (s):").grid(
            row=row, column=2, padx=(10, 0), pady=pady_val, sticky='w')
        self.entries["Delay (s)"] = Entry(frame, font=self.FONT_BASE, width=8)
        self.entries["Delay (s)"].grid(
            row=row, column=3, padx=(0, 10), pady=pady_val, sticky='w')
        self.entries["Delay (s)"].insert(0, "1.0")
        row += 1

        Label(
            frame, bg=self.CLR_BG_DARK,
            text="Keithley 6517B VISA:").grid(
            row=row, column=0, columnspan=4, padx=10, pady=(10, 5), sticky='w')
        row += 1
        self.keithley_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_combobox.grid(
            row=row, column=0, columnspan=4, padx=10, pady=(0, 5), sticky='ew')
        row += 1

        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(
            row=row, column=0, columnspan=4, padx=10, pady=5, sticky='ew')
        row += 1

        self.file_location_button = ttk.Button(
            frame,
            text="Browse Save Location...",
            command=self._browse_file_location)
        self.file_location_button.grid(
            row=row, column=0, columnspan=4, padx=10, pady=5, sticky='ew')
        row += 1

        self.start_button = ttk.Button(
            frame,
            text="Start Sweep",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=row, column=0, columnspan=2, padx=10, pady=15, sticky='ew')
        self.stop_button = ttk.Button(
            frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=row, column=2, columnspan=2, padx=10, pady=15, sticky='ew')

    def _on_sweep_type_change(self, event=None):
        """Show only the entries that the chosen sweep type uses."""
        if not hasattr(self, 'sweep_type_var'):
            return
        selection = self.sweep_type_var.get()
        show_linear = selection == SWEEP_LINEAR
        show_maxstep = selection in (SWEEP_ZERO_TO_MAX, SWEEP_LOOP)
        show_custom = selection == SWEEP_CUSTOM

        for w in self._linear_widgets:
            w.grid() if show_linear else w.grid_remove()
        for w in self._maxstep_widgets:
            w.grid() if show_maxstep else w.grid_remove()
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

    def create_console_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Console Output',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        self.console_widget = scrolledtext.ScrolledText(
            frame,
            state='disabled',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap='word',
            bd=0)
        self.console_widget.pack(pady=5, padx=5, fill='both', expand=True)
        self.log(
            "Console initialized. Configure parameters and scan for instruments.")
        if not PYMEASURE_AVAILABLE:
            self.log(
                "CRITICAL: PyMeasure or PyVISA not found. Please run 'pip install pymeasure'.")
        return frame

    def create_graph_frame(self, parent):
        """Creates the frame for graphs, now with two subplots."""
        graph_container = LabelFrame(
            parent,
            text='Live Graphs',
            relief='groove',
            bg=self.CLR_GRAPH_BG,
            fg=self.CLR_BG_DARK,
            font=self.FONT_TITLE)
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)

        self.figure = Figure(figsize=(8, 8), dpi=100,
                             facecolor=self.CLR_GRAPH_BG)

        # Create two subplots stacked vertically
        self.ax_iv = self.figure.add_subplot(2, 1, 1)  # Top plot
        self.ax_rv = self.figure.add_subplot(2, 1, 2)  # Bottom plot

        # --- Configure Top Plot: I-V Curve ---
        self.line_iv, = self.ax_iv.plot(
            [], [], color=self.CLR_ACCENT_BLUE, marker='o', markersize=5, linestyle='-')
        self.ax_iv.set_title("Current vs. Voltage", fontweight='bold')
        self.ax_iv.set_ylabel("Measured Current (A)")
        self.ax_iv.grid(True, linestyle='--', alpha=0.6)

        # --- Configure Bottom Plot: R-V Curve ---
        self.line_rv, = self.ax_rv.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=5, linestyle='-')
        self.ax_rv.set_title("Resistance vs. Voltage", fontweight='bold')
        self.ax_rv.set_xlabel("Applied Voltage (V)")
        self.ax_rv.set_ylabel("Resistance (Ω)")

        # The y-axis is now logarithmic for better visualization of high resistance changes.
        self.ax_rv.set_yscale('log')
        self.ax_rv.grid(True, which="both", linestyle='--', alpha=0.6)

        self.figure.tight_layout(pad=3.0)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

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

    def _set_banner(self, text="", critical=False):
        """Run state in the window title and the top plot title. Never raises."""
        try:
            self.root.title(f"{self.BASE_TITLE} -- {text}" if text else self.BASE_TITLE)
            sample = self.params.get('sample_name', '')
            title = f"I-V Curve: {sample}  |  {text}" if text else f"I-V Curve: {sample}"
            if critical:
                self.ax_iv.set_title(title, fontweight='bold', color=self.CLR_ACCENT_RED)
            else:
                self.ax_iv.set_title(title, fontweight='bold', color=self.CLR_FG_LIGHT)
            self.canvas.draw_idle()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Parameter validation (pre-run; a dialog here is acceptable)
    # ------------------------------------------------------------------
    def _collect_params(self):
        """Read and validate every entry. Raises ValueError with a message
        the user can act on. Nothing here touches the instrument."""
        sweep_type = self.sweep_type_var.get()
        params = {
            'sample_name': self.entries["Sample Name"].get().strip(),
            'sweep_type': sweep_type,
            'keithley_visa': self.keithley_combobox.get(),
            'save_path': self.file_location_path,
            'start_v': 0.0, 'stop_v': 0.0, 'steps': 0,
            'max_v': 0.0, 'step_v': 0.0, 'custom_list_str': '',
        }
        if not params['sample_name']:
            raise ValueError("Sample Name is required.")
        if not params['keithley_visa']:
            raise ValueError("Select the Keithley 6517B VISA address (Scan for Instruments).")
        if not params['save_path']:
            raise ValueError("Choose a save location first.")
        if not os.path.isdir(params['save_path']):
            raise ValueError(f"Save location does not exist:\n{params['save_path']}")

        try:
            params['num_loops'] = int(self.entries["Loops"].get().strip())
        except ValueError:
            raise ValueError("Loops must be a whole number (1 or more).")
        try:
            params['delay_s'] = float(self.entries["Delay (s)"].get().strip())
        except ValueError:
            raise ValueError("Delay (s) must be a number.")
        if not math.isfinite(params['delay_s']) or params['delay_s'] < 0:
            raise ValueError("Delay (s) must be a finite non-negative number.")

        custom_values = None
        if sweep_type == SWEEP_LINEAR:
            try:
                params['start_v'] = float(self.entries["Start V"].get().strip())
                params['stop_v'] = float(self.entries["Stop V"].get().strip())
            except ValueError:
                raise ValueError("Start V and Stop V must be numbers.")
            if not (math.isfinite(params['start_v']) and math.isfinite(params['stop_v'])):
                raise ValueError("Start V and Stop V must be finite numbers.")
            try:
                params['steps'] = int(self.entries["Steps"].get().strip())
            except ValueError:
                raise ValueError("No. of Points must be a whole number.")
        elif sweep_type in (SWEEP_ZERO_TO_MAX, SWEEP_LOOP):
            try:
                params['max_v'] = float(self.entries["Max V"].get().strip())
                params['step_v'] = float(self.entries["Step V"].get().strip())
            except ValueError:
                raise ValueError("Max V and Step V must be numbers.")
            if not (math.isfinite(params['max_v']) and math.isfinite(params['step_v'])):
                raise ValueError("Max V and Step V must be finite numbers.")
            if params['max_v'] == 0:
                raise ValueError("Max V must not be zero.")
            if params['step_v'] <= 0:
                raise ValueError("Step V must be greater than zero.")
        elif sweep_type == SWEEP_CUSTOM:
            params['custom_list_str'] = self.custom_list_text.get("1.0", tk.END)
            custom_values = parse_custom_list(params['custom_list_str'])

        points = build_sweep_points(
            sweep_type,
            max_val=params['max_v'],
            step_val=params['step_v'],
            num_loops=params['num_loops'],
            custom_values=custom_values,
            start_val=params['start_v'],
            stop_val=params['stop_v'],
            num_points=params['steps'])
        check_sweep_limits(points, K6517B_MAX_VOLTAGE_V, "V")
        params['max_abs_voltage'] = float(np.max(np.abs(points)))
        return params, points

    def _sweep_description(self, params):
        t = params['sweep_type']
        if t == SWEEP_LINEAR:
            return f"{params['start_v']:g} V to {params['stop_v']:g} V in {params['steps']} points"
        if t == SWEEP_CUSTOM:
            return "custom list: " + " ".join(params['custom_list_str'].split())
        return f"{t}: max {params['max_v']:g} V, step {params['step_v']:g} V"

    def _write_file_header(self, params, n_points):
        with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
            f.write(f"# Program: Keithley 6517B High Resistance I-V Sweep v{self.PROGRAM_VERSION}\n")
            f.write(f"# Sample Name: {params['sample_name']}\n")
            f.write(f"# Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"# Instrument: Keithley 6517B at {params['keithley_visa']} "
                    f"(V-source, resistance function, zero corrected, NPLC 1)\n")
            f.write(f"# Sweep type: {ascii_label(params['sweep_type'])}\n")
            f.write(f"# Voltage Sweep: {ascii_label(self._sweep_description(params))}\n")
            f.write(f"# Loops: {params['num_loops']}, points: {n_points}, "
                    f"delay: {params['delay_s']:g} s, "
                    f"source range: {source_range_for(params['max_abs_voltage']):g} V\n")
            writer = csv.writer(f)
            writer.writerow(["Time (s)",
                             "Applied Voltage (V)",
                             "Measured Current (A)",
                             "Resistance (Ohms)"])

    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _append_row(self, elapsed_time, volt, cur, res):
        cells = [f"{elapsed_time:.3f}", f"{volt:.4e}", f"{cur:.4e}", f"{res:.4e}"]
        self._keeper().append(self.data_filepath, ",".join(cells) + "\n", eol="\r\n")

    def start_measurement(self):
        if self.is_running:
            return
        if self.backend is None:
            messagebox.showerror(
                "Backend Error",
                "Backend is not available. Cannot start measurement.")
            return
        try:
            params, points = self._collect_params()
        except Exception as e:
            self.log(f"Cannot start: {e}")
            messagebox.showerror("Check the parameters", f"{e}")
            return

        try:
            self.params = params
            self.voltage_list = points
            self.log(f"Sweep '{params['sweep_type']}': {len(points)} points, "
                     f"|V|max = {params['max_abs_voltage']:g} V "
                     f"({source_range_for(params['max_abs_voltage']):g} V source range).")

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_sample = _sanitize_sample_name(params['sample_name'])
            file_name = f"{safe_sample}_{timestamp}_IV.dat"
            self.data_filepath = os.path.join(params['save_path'], file_name)
            self._write_file_header(params, len(points))
            self.log(f"Output file created: {os.path.basename(self.data_filepath)}")
        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            messagebox.showerror(
                "Initialization Error",
                f"Could not create the data file.\n{e}")
            return

        self.is_running = True
        self.stop_event.clear()
        self.start_time = time.time()
        self.start_button.config(state='disabled')
        self.stop_button.config(state='normal')
        for key in self.data_storage:
            self.data_storage[key].clear()

        # Clear both plot lines and redraw with the new title
        self.line_iv.set_data([], [])
        self.line_rv.set_data([], [])
        for ax in [self.ax_iv, self.ax_rv]:
            ax.relim()
            ax.autoscale_view()
        self._set_banner("CONNECTING")
        self.log("Measurement sweep started.")

        # The worker owns the instrument: connect, zero-correct, sweep, shut down.
        self.measurement_thread = threading.Thread(
            target=self._measurement_worker,
            args=(params, points),
            daemon=True)
        self.measurement_thread.start()
        self._pump_after_id = self.root.after(100, self._process_data_queue)

    def stop_measurement(self):
        """Ask the worker to stop. It finishes the point in hand, ramps the
        source to zero and switches the output off itself; the GUI thread
        never touches the instrument."""
        if not self.is_running:
            return
        if not self.stop_event.is_set():
            self.stop_event.set()
            self.log("Stop requested; finishing the current point and switching the output off...")
            self._set_banner("STOPPING")
        self.stop_button.config(state='disabled')

    # ------------------------------------------------------------------
    # Worker thread: owns the instrument from connect to shutdown
    # ------------------------------------------------------------------
    def _measurement_worker(self, params, voltage_list):
        q = self.data_queue
        outcome = "finished"
        log = lambda msg: q.put(("LOG", msg))
        try:
            self.backend.initialize_instruments(params, log=log)
            if self.stop_event.is_set():
                outcome = "stopped"
            else:
                q.put(("STATE", "RUNNING"))
                delay = params['delay_s']
                n = len(voltage_list)
                for i, voltage in enumerate(voltage_list):
                    if self.stop_event.is_set():
                        outcome = "stopped"
                        break
                    log(f"Step {i + 1}/{n}: Set V = {voltage:.3f} V. Waiting {delay:g} s...")
                    # Event.wait returns True as soon as Stop is pressed, so
                    # a long settling delay or multi-step HV ramp never holds the output on.
                    try:
                        result = self.backend.measure_at_voltage(
                            float(voltage), delay, wait=self.stop_event.wait,
                            stop_event=self.stop_event)
                    except TypeError:
                        result = self.backend.measure_at_voltage(
                            float(voltage), delay, wait=self.stop_event.wait)
                    if result is None:
                        outcome = "stopped"
                        break
                    res, cur, volt = result
                    elapsed_time = time.time() - self.start_time
                    q.put(("DATA", res, cur, volt, elapsed_time))
        except Exception as e:
            tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            q.put(("ERROR", tb))
            outcome = "error"
        finally:
            self.backend.close_instruments(log=log)
            q.put(("DONE", outcome))

    # ------------------------------------------------------------------
    # GUI-thread queue pump
    # ------------------------------------------------------------------
    def _update_plots(self):
        """Safely updates plots discarding non-finite values to prevent crashes on log scales."""
        v_data = np.array(self.data_storage['voltage_applied'], dtype=float)
        i_data = np.array(self.data_storage['current_measured'], dtype=float)
        r_data = np.array(self.data_storage['resistance'], dtype=float)

        # --- Update I-V Plot ---
        # Filter out NaN/Inf that might result from math errors (like zero division)
        valid_iv = np.isfinite(v_data) & np.isfinite(i_data)
        self.line_iv.set_data(v_data[valid_iv], i_data[valid_iv])
        self.ax_iv.relim()
        self.ax_iv.autoscale_view()

        # --- Update R-V Plot ---
        # Because R-V has a log y-axis, we must also filter out zero and negative values
        valid_rv = np.isfinite(v_data) & np.isfinite(r_data) & (r_data > 0)
        self.line_rv.set_data(v_data[valid_rv], r_data[valid_rv])
        self.ax_rv.relim()
        self.ax_rv.autoscale_view()

        # Trigger a full redraw of the canvas to ensure ticks/labels update
        self.canvas.draw_idle()

    def _process_data_queue(self):
        """Processes data from the queue to update the GUI. Runs in the main thread."""
        self._pump_after_id = None
        finished = False
        try:
            while True:
                data = self.data_queue.get_nowait()
                kind = data[0]
                if kind == "LOG":
                    self.log(data[1])
                elif kind == "STATE":
                    self._set_banner(data[1])
                elif kind == "DATA":
                    _, res, cur, volt, elapsed_time = data
                    self._handle_point(res, cur, volt, elapsed_time)
                elif kind == "ERROR":
                    self.log(f"RUNTIME ERROR in worker thread:\n{data[1]}")
                elif kind == "DONE":
                    self._finish_run(data[1])
                    finished = True
        except queue.Empty:
            pass  # No data to process, which is normal

        if self.is_running and not finished:
            self._pump_after_id = self.root.after(200, self._process_data_queue)

    def _handle_point(self, res, cur, volt, elapsed_time):
        self.log(f"  Read -> V: {volt:.3e} V, I: {cur:.3e} A, R: {res:.3e} Ω")
        try:
            self._append_row(elapsed_time, volt, cur, res)
        except Exception as e:
            self.log(f"ERROR writing data file: {e}")

        self.data_storage['time'].append(elapsed_time)
        self.data_storage['voltage_applied'].append(volt)
        self.data_storage['current_measured'].append(cur)
        self.data_storage['resistance'].append(res)
        self._update_plots()

    def _finish_run(self, outcome):
        self._keeper().finish()
        self.is_running = False
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        n_pts = len(self.data_storage['voltage_applied'])
        confirmed = getattr(self.backend, "last_shutdown_confirmed", True)
        if not confirmed:
            detail = getattr(self.backend, "last_shutdown_message", "")
            msg = (
                f"CRITICAL: HV OFF NOT CONFIRMED - CHECK K6517B FRONT PANEL! "
                f"({n_pts} points saved; {detail})"
            )
            self.log(msg)
            if self.data_filepath:
                self.log(f"Data file: {self.data_filepath}")
            self._set_banner("HV OFF NOT CONFIRMED - CHECK K6517B", critical=True)
            self._beep(3)
            return

        if outcome == "finished":
            msg = f"SWEEP COMPLETE - {n_pts} points saved."
        elif outcome == "stopped":
            msg = f"STOPPED by user after {n_pts} points. Output is OFF."
        else:
            # No shutdown message: the 6517B was never reached, so nothing was read back.
            state = ("Output is OFF" if getattr(self.backend, "last_shutdown_message", "")
                     else "6517B not reached, output state not known")
            msg = f"ABORTED on error after {n_pts} points. {state}. See console."
        self.log(msg)
        if self.data_filepath:
            self.log(f"Data file: {self.data_filepath}")
        self._set_banner(msg.split(' - ')[0].split('.')[0])
        self._beep(2 if outcome == "finished" else 3)

    # ------------------------------------------------------------------
    def _scan_for_visa_instruments(self):
        if not pyvisa:
            self.log("ERROR: PyVISA is not installed. Cannot scan.")
            return
        try:
            rm = pyvisa.ResourceManager()
            self.log("Scanning for VISA instruments...")
            resources = rm.list_resources()
            if resources:
                self.log(f"Found: {resources}")
                self.keithley_combobox['values'] = resources
                # Attempt to find a likely candidate for the Keithley
                for res in resources:
                    if _is_gpib_address(res, "::27::"):
                        self.keithley_combobox.set(res)
                        break
                else:
                    self.keithley_combobox.set(resources[0])
            else:
                self.log("No VISA instruments found.")
                self.keithley_combobox['values'] = []
                self.keithley_combobox.set("")
        except Exception as e:
            self.log(f"ERROR during VISA scan: {e}")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        worker_timed_out = False
        if self.is_running:
            if not messagebox.askyesno(
                    "Exit", "Measurement sweep is running. Stop and exit?"):
                return
            # Let the worker take the output off; it owns the instrument.
            self.stop_event.set()
            t = self.measurement_thread
            if t is not None and t.is_alive():
                t.join(timeout=30)
                worker_timed_out = t.is_alive()
            try:
                if self._pump_after_id is not None:
                    self.root.after_cancel(self._pump_after_id)
            except Exception:
                pass
        if worker_timed_out or not getattr(self.backend, "last_shutdown_confirmed", True):
            detail = ("Worker did not finish shutting down within 30 s."
                      if worker_timed_out
                      else getattr(self.backend, "last_shutdown_message", ""))
            messagebox.showwarning(
                "CRITICAL: High Voltage Off Not Confirmed",
                "HIGH VOLTAGE OUTPUT OFF IS NOT CONFIRMED — CHECK THE "
                f"KEITHLEY 6517B FRONT PANEL MANUALLY!\n\n{detail}")
        if self.is_running:
            try:
                self._process_data_queue()          # points the worker still queued
            except Exception as e:
                print(f"last points not saved: {e}")
        self._keeper().finish()
        self.root.destroy()


def main():
    root = tk.Tk()
    HighResistanceIV_GUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
