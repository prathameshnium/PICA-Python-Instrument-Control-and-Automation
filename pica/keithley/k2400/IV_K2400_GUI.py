"""
Module: IV_K2400_GUI.py
Purpose: GUI module for IV K2400 GUI v13.

v13.1 (05 Dec 2026) - rear/front terminals, 2/4-wire sensing, -Max to Max sweep
- Added Terminals selector ("Rear" / "Front", default "Rear") in the GUI,
    wired to use_rear_terminals() / use_front_terminals() in the backend
    and recorded in the output file header.
- Added Sensing selector ("4-Wire" / "2-Wire", default "4-Wire") in the GUI,
    wired to Keithley2400.wires (:SYST:RSEN ON/OFF) before enabling output
    and recorded in the output file header.
- Added "-Max to Max" sweep type (symmetric -Max -> 0 -> Max with exact
    endpoints and no duplicate zero) and set it as the default sweep type.

v13.0 (05 Oct 2026) - verified and hardened sweep logic
- Sweep types: "0 to Max", "Loop (0 -> Max -> 0 -> -Max -> 0)" and
    "Custom List". The point generator is a pure, testable function
    (build_sweep_points): every sweep hits Max exactly even when Max is not
    a multiple of Step, never overshoots Max, the loop passes through 0 and
    the turnarounds carry no duplicate points, and "Loops" repeats the
    whole pattern. The custom list accepts commas, semicolons, spaces or
    new lines, and the GUI shows a worked example in the box.
- FIX: the 2400 was never told to measure volts. After *RST the sense
    function is CURRent only, so every :READ? returned +9.91E+37 for the
    voltage element (manual p. 18-11 / 18-59). The backend now calls
    measure_voltage() before the compliance is set.
- FIX: compliance is now detected with :SENS:VOLT:PROT:TRIP? (manual
    p. 18-68) instead of comparing the reading against 9.9e37, which is the
    overflow value and is never returned for a compliance-limited point.
- FIX: the sweep is generated and validated BEFORE the instrument is
    touched, so a bad entry can no longer leave the output enabled.
- The sweep runs in a worker thread that owns the instrument from
    connect to shutdown on every exit path (finished, Stop, error); the GUI
    stays responsive and Stop is honoured mid-delay.
- No modal dialog is opened during or after a run: completion and errors
    go to the console, the title banner and a beep. Dialogs remain only
    for pre-run validation and the close confirmation.
"""

import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, filedialog, messagebox, scrolledtext, Canvas
import threading
import queue
import numpy as np
import csv
import math
import os
import time
import traceback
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

# --- Packages for Back end ---
try:
    from pymeasure.instruments.keithley import Keithley2400
    PYMEASURE_AVAILABLE = True
except ImportError:
    Keithley2400 = None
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

try:
    import pyvisa
except ImportError:
    pyvisa = None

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
    script_dir = os.path.dirname(os.path.abspath(__file__))
    # Go up 2 levels: k2400 -> keithley -> pica
    plotter_path = os.path.join(
        script_dir,
        "..", "..", "utils", "PlotterUtil_GUI.py")

    if not os.path.exists(plotter_path):
        messagebox.showerror("File Not Found",
                             f"Plotter Utility not found at:\n{plotter_path}")
        return
    Process(target=run_script_process, args=(plotter_path,)).start()


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    # Go up 2 levels: k2400 -> keithley -> pica
    scanner_path = os.path.join(
        script_dir,
        "..", "..", "utils", "GPIB_Instrument_Scanner_GUI.py")

    if not os.path.exists(scanner_path):
        messagebox.showerror("File Not Found",
                             f"GPIB Scanner not found at:\n{scanner_path}")
        return
    Process(target=run_script_process, args=(scanner_path,)).start()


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
# The same code is carried by IV_K2400_K2182_GUI.py and IV_K6517B_GUI.py.)
# ===============================================================================

SWEEP_NEG_MAX_TO_MAX = "-Max to Max"
SWEEP_ZERO_TO_MAX = "0 to Max"
SWEEP_LOOP = "Loop (0 → Max → 0 → -Max → 0)"
SWEEP_CUSTOM = "Custom List"
SWEEP_TYPES = (
    SWEEP_NEG_MAX_TO_MAX,
    SWEEP_ZERO_TO_MAX,
    SWEEP_LOOP,
    SWEEP_CUSTOM,
)

TERMINAL_REAR = "Rear"
TERMINAL_FRONT = "Front"
TERMINAL_OPTIONS = (TERMINAL_REAR, TERMINAL_FRONT)

SENSE_4WIRE = "4-Wire"
SENSE_2WIRE = "2-Wire"
SENSE_OPTIONS = (SENSE_4WIRE, SENSE_2WIRE)

# Keithley 2400: 1.05 A is the full scale of the 1 A source range
# (manual Table 18-63 / :SOUR:CURR:RANG, -1.05 to 1.05 A).
K2400_MAX_CURRENT_A = 1.05
K2400_MAX_COMPLIANCE_V = 210.0
# A value of 9.9e37 or more in a reading is the 2400's "OVERFLOW" code
# (manual p. 7-6: "9.91E+37 will be returned via remote").
K2400_OVERFLOW = 9.9e37
K2400_COMPLIANCE_NOTE = ""

# --- K2400 source limits and start checks ------------------------------------
# Same text in every PyMeasure K2400 module (compared by
# tests/test_k2400_safety_limits.py); edit all copies together.
K2400_MIN_COMPLIANCE_V = 200e-6      # 0.1 % of the 200 mV range (manual p. 18-68)
K2400_LOW_COMPLIANCE_V = 0.02        # 0.1 % of the 20 V range that *RST selects
K2400_POWER_LIMIT_W = 22.05          # 105 mA x 210 V = 1.05 A x 21 V
K2400_HIGH_V_MAX_CURRENT_A = 0.105   # above this the 2400 allows 21 V at most
K2400_HIGH_I_MAX_VOLTAGE_V = 21.0


def k2400_max_compliance_v(idn=""):
    """Highest compliance allowed: this module's cap, or 21 V on a 2400-LV / 2401."""
    up = str(idn or "").upper().replace(" ", "")
    if "MODEL2401" in up or "MODEL2400-LV" in up or "MODEL2400LV" in up:
        return min(K2400_MAX_COMPLIANCE_V, K2400_HIGH_I_MAX_VOLTAGE_V)
    return K2400_MAX_COMPLIANCE_V


def validate_k2400_source(current_a, compliance_v, idn=""):
    """Raise ValueError unless the current and compliance fit the 2400 (no bus traffic)."""
    current, limit = abs(float(current_a)), float(compliance_v)
    top = k2400_max_compliance_v(idn)
    if not current <= K2400_MAX_CURRENT_A:          # also catches NaN
        raise ValueError(f"Source Current must be within +/-{K2400_MAX_CURRENT_A:g} A.")
    if not K2400_MIN_COMPLIANCE_V <= limit <= top:
        raise ValueError(
            f"Compliance must be between {K2400_MIN_COMPLIANCE_V:g} and {top:g} V."
            + K2400_COMPLIANCE_NOTE)
    slack = 1.0 + 1e-9
    if (current > K2400_HIGH_V_MAX_CURRENT_A * slack
            and limit > K2400_HIGH_I_MAX_VOLTAGE_V * slack):
        raise ValueError(
            f"Above {K2400_HIGH_V_MAX_CURRENT_A * 1e3:g} mA the 2400 allows at most "
            f"{K2400_HIGH_I_MAX_VOLTAGE_V:g} V compliance (22 W limit).")
    if current * limit > K2400_POWER_LIMIT_W * slack:
        raise ValueError(
            f"{current:g} A x {limit:g} V = {current * limit:.3g} W is above the "
            "2400's 22 W limit. Lower the current or the compliance.")


def set_k2400_compliance(k2400, compliance_v):
    """Write the voltage compliance and read it back (:SENS:VOLT:PROT?)."""
    limit = float(compliance_v)
    if limit < K2400_LOW_COMPLIANCE_V:
        # The 2400 refuses a compliance below 0.1 % of the present range.
        k2400.voltage_range = 0.2
    k2400.compliance_voltage = limit
    back = float(k2400.compliance_voltage)
    if not abs(back - limit) <= max(1e-6, 0.01 * limit):
        raise RuntimeError(
            f"K2400 compliance did not stick: set {limit:g} V, :SENS:VOLT:PROT? "
            f"reads {back:g} V. Output left OFF.")


def check_k2400_errors(k2400, max_reads=10):
    """Empty :SYST:ERR? before the output goes on; returns the messages found.

    A -2xx execution error means that a setting was refused, so it raises.
    """
    found = []
    for _ in range(max_reads):
        reply = str(k2400.ask(":SYST:ERR?")).strip()
        try:
            code = int(float(reply.split(",")[0]))
        except ValueError:
            break
        if code == 0:
            break
        found.append(reply)
        if -299 <= code <= -200:
            raise RuntimeError(f"K2400 refused a setting ({reply}). Output left OFF.")
    return found
# --- end of K2400 source limits ----------------------------------------------


def _idn_model(idn):
    """Model field of an *IDN? reply, upper case without spaces ("MODEL2400")."""
    parts = str(idn or "").upper().replace(" ", "").split(",")
    return parts[1] if len(parts) > 1 else parts[0]


def validate_k2400_idn(idn):
    """Refuse to reset or source anything unless *IDN? is a Keithley 24xx."""
    if "KEITHLEY" not in str(idn or "").upper() or not _idn_model(idn).startswith("MODEL24"):
        raise RuntimeError(
            f"'{idn}' is not a Keithley 2400-series SourceMeter. "
            "Check that the VISA addresses are not swapped.")


# --- K2400 OLD REPLY BLOCK (same in every K2400 program) ---
def drop_k2400_reply(dev):
    """Device clear: throw away a reply that still waits in the 2400.

    The lab 2400 (firmware C20) keeps an unread reply and gives it as the
    answer to the next question, and closing the link does not remove it
    (28 Dec 2026). A device clear does. With the output ON it left the output,
    the current and the compliance as they were (3 of 3). The short timeout
    keeps a dead link from holding up the program. Never raises. True if the
    clear went through: if not, an old reply may still wait."""
    session, old, cleared = None, None, False
    try:
        session = dev.adapter.connection if hasattr(dev, "adapter") else dev
        old = getattr(session, "timeout", None)
        if old is not None:
            session.timeout = 1000
        session.clear()
        cleared = True
        time.sleep(0.2)
    except Exception:
        pass
    if old is not None:
        try:
            session.timeout = old
        except Exception:
            pass
    return cleared


def is_old_k2400_reply(reply):
    """True if this answer to *IDN? is an older reply: a reading, '1' or
    '0,"No error"'. An *IDN? text never starts with a number."""
    return str(reply or "").strip().lstrip("+-")[:1].isdigit()
# --- END OF K2400 OLD REPLY BLOCK ---


def open_k2400_checked(address):
    """Open the 2400 and check *IDN? before any write. Returns (session, idn).

    A wrong instrument is closed untouched, so it never gets a reset or an
    OUTPUT OFF."""
    dev = Keithley2400(address)
    try:
        for _ in range(3):             # old replies come first. No device clear
            idn = str(dev.id).strip()  # yet: it could be another instrument
            if not is_old_k2400_reply(idn):
                break
        validate_k2400_idn(idn)
        drop_k2400_reply(dev)          # it is a 2400: nothing old may wait in it
    except Exception:
        try:
            dev.adapter.close()
        except Exception:
            pass
        raise
    return dev, idn

# Shown inside the custom-list box the first time "Custom List" is chosen,
# so the expected format is visible without reading a manual. It is a valid
# list: a full loop with coarse steps near zero and a bigger step at the top.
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
                       custom_values=None):
    """Return the ordered list of source set-points for one run.

    sweep_type   one of SWEEP_TYPES
    max_val      end value for "0 to Max" / "-Max to Max" / turning value for "Loop"
    step_val     step magnitude for those modes
    num_loops    how many times the whole pattern is repeated (>= 1)
    custom_values  list of floats for "Custom List" (already parsed)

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


# ===============================================================================
# BACKEND
# ===============================================================================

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


class Keithley2400_IV_Backend:
    """Backend communication with the Keithley 2400 for I-V sweeps.

    Source current, measure voltage. Every method is called from the
    worker thread only; the GUI thread never touches the instrument.
    """

    def __init__(self):
        self.keithley = None
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(
                    f"Could not initialize VISA resource manager. Error: {e}")
                self.rm = None
        else:
            self.rm = None

    def connect_and_configure(self, visa_address, max_abs_current, compliance_v,
                              terminals=TERMINAL_REAR, wires=4):
        """Connect, reset and configure: source I, measure V.

        Order matters on the 2400 (manual section 18, SENSe1 subsystem):
1. *RST leaves the sense function at CURRent only, so
             measure_voltage() must enable VOLTage and make :READ? return
             the voltage element alone (:FORM:ELEM VOLT).
2. The compliance value also selects the voltage measurement
             range ("the measurement range will be on the same range as the
             compliance setting"), so it is written AFTER measure_voltage()
             and is the last word on the range.
3. Terminal routing (front/rear) and remote sensing (2-wire/4-wire)
             are set while the output is still OFF.
4. The output is enabled at 0 A, never at the first set-point.
        """
        if not PYMEASURE_AVAILABLE:
            raise ImportError(
                "Pymeasure library is required. Please run 'pip install pymeasure'.")

        # *IDN? is checked before anything is written to the instrument.
        self.keithley = None
        self.keithley, idn = open_k2400_checked(visa_address)
        validate_k2400_source(max_abs_current, compliance_v, idn)
        self.keithley.reset()

        term_key = str(terminals).strip().lower()
        if term_key == "rear":
            self.keithley.use_rear_terminals()
        elif term_key == "front":
            self.keithley.use_front_terminals()
        else:
            raise ValueError(
                f"Unknown terminal selection '{terminals}'. Use 'Rear' or 'Front'.")

        if wires in (4, "4", SENSE_4WIRE):
            self.keithley.wires = 4
        elif wires in (2, "2", SENSE_2WIRE):
            self.keithley.wires = 2
        else:
            raise ValueError(
                f"Unknown sensing mode '{wires}'. Use 2 or 4 wires.")

        self.keithley.apply_current()
        self.keithley.measure_voltage(nplc=1, auto_range=True)

        # :SOUR:CURR:RANG picks the lowest source range that accommodates
        # the value (each range spans 105 % of its nominal), so the largest
        # |set-point| of the sweep is the right value to hand it.
        rng = abs(float(max_abs_current))
        self.keithley.source_current_range = rng if rng > 0 else 1e-6
        set_k2400_compliance(self.keithley, compliance_v)
        self.keithley.source_current = 0
        for msg in check_k2400_errors(self.keithley):
            print(f"  K2400 :SYST:ERR? before output on: {msg}")
        self.keithley.enable_source()
        return idn

    def set_current(self, current_setpoint):
        """Ramp the source to the set-point (5 short steps)."""
        self.keithley.ramp_to_current(float(current_setpoint), steps=5, pause=0.01)

    def read_voltage(self):
        """Read volts and the compliance flag.

        Returns (voltage, in_compliance). An overflow reading (>= 9.9e37)
        is returned as NaN so it never pollutes a plot or a fit. The
        compliance flag is :SENS:VOLT:PROT:TRIP? (1 = I-source is limited
        by the voltage compliance, manual p. 18-68).
        """
        voltage_reading = self.keithley.voltage
        if isinstance(voltage_reading, (list, tuple, np.ndarray)):
            voltage_reading = voltage_reading[0]
        voltage = float(voltage_reading)
        if abs(voltage) >= K2400_OVERFLOW:
            voltage = float('nan')
        tripped = str(self.keithley.ask(":SENS:VOLT:PROT:TRIP?")).strip()
        in_compliance = tripped.startswith("1")
        return voltage, in_compliance

    def measure_at_current(self, current_setpoint, delay_s, wait=time.sleep):
        """Ramp to the set-point, settle for delay_s, then read.

        wait(seconds) defaults to time.sleep; the GUI passes
        threading.Event.wait so Stop interrupts the settling delay. If the
        wait returns True (stop requested) nothing is read and None is
        returned.
        """
        self.set_current(current_setpoint)
        if delay_s > 0 and wait(delay_s):
            return None
        return self.read_voltage()

    def shutdown(self):
        """Ramp to 0 A, output OFF, close. Never raises."""
        inst, self.keithley = self.keithley, None
        # "" only after OUTP? = 0 below: without a session nothing was asked.
        self.off_problem = "not connected, state not read"
        if inst is None:
            return
        drop_k2400_reply(inst)         # shutdown() asks for the present current
        lost = False                   # an old "0" may answer OUTP? below
        try:
            inst.shutdown()
        except Exception as e:
            # Last resort: make sure the output is off even if the ramp
            # (which queries the present level) failed. Its late answer, for
            # example 0 A, must not pass for "output off" below.
            lost = not drop_k2400_reply(inst)
            try:
                inst.write("OUTPUT OFF")
            except Exception:
                pass
            print(f"Warning: shutdown error on Keithley 2400: {e}")
        self.off_problem = output_off_problem(inst.ask)
        if lost and not self.off_problem:
            self.off_problem = "the device clear failed, OUTP? may be an old reply"


# ===============================================================================
# FRONT END
# ===============================================================================

class MeasurementAppGUI:
    PROGRAM_VERSION = "13.1"
    CLR_BG_DARK, CLR_HEADER, CLR_FG_LIGHT = '#B8A392', '#E5DCD3', '#2C2825'
    CLR_ACCENT_GREEN, CLR_ACCENT_RED, CLR_ACCENT_GOLD = '#B68B6E', '#BA6B5E', '#BA6B5E'
    CLR_BTN_BG, CLR_BTN_HOVER = '#D6C8BC', '#C8B6A6'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_CONSOLE_BG = '#F4EFEA'
    CLR_GRAPH_BG = '#F4EFEA'
    CLR_BORDER = '#C8B8A8'
    FONT_SIZE_BASE = 12
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_HINT = ('Segoe UI', FONT_SIZE_BASE - 2, 'italic')
    LOGO_FILE = _pica_logo_path()
    LOGO_SIZE = 120
    LEFT_PANEL_WIDTH = 480  # default sash position so the left panel starts fully visible
    BASE_TITLE = "Keithley 2400 I-V Measurement"

    def __init__(self, root):
        self.root = root
        self.root.title(self.BASE_TITLE)
        self.root.geometry("1600x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 850)

        self.is_running = False
        self.stop_event = threading.Event()
        self.data_queue = queue.Queue()
        self.measurement_thread = None
        self._pump_after_id = None
        self.backend = Keithley2400_IV_Backend()
        self.file_location_path = ""
        self.data_filepath = None
        self.params = {}
        self.sweep_points = np.array([])
        self.data_storage = {'current': [], 'voltage': [], 'resistance': []}
        self.logo_image = None
        self.pre_init_logs = []

        self.custom_list_label = None
        self.custom_list_text = None
        self.custom_list_hint = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._on_sweep_type_change()

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure(
            'Hint.TLabel',
            background=self.CLR_BG_DARK,
            foreground='#5E544C',
            font=self.FONT_HINT)
        style.configure(
            'TCheckbutton',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure(
            'TRadiobutton',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure(
            'TLabelframe',
            background=self.CLR_BG_DARK,
            bordercolor=self.CLR_BORDER)
        style.configure(
            'TLabelframe.Label',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(10, 8),
            foreground=self.CLR_FG_LIGHT,
            background=self.CLR_BTN_BG,
            borderwidth=1,
            bordercolor='#C0B0A0',
            focusthickness=0,
            focuscolor='none')
        style.map(
            'TButton',
            foreground=[('active', self.CLR_TEXT_DARK), ('hover', self.CLR_TEXT_DARK)],
            background=[('active', self.CLR_BTN_HOVER), ('hover', self.CLR_BTN_HOVER)])
        style.configure(
            'Start.TButton',
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK,
            borderwidth=0)
        style.map(
            'Start.TButton',
            background=[('active', '#A57A5D'), ('hover', '#A57A5D')])
        style.configure(
            'Stop.TButton',
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT,
            borderwidth=0)
        style.map(
            'Stop.TButton',
            background=[('active', '#A6584B'), ('hover', '#A6584B')])
        style.configure(
            'TEntry',
            fieldbackground=self.CLR_GRAPH_BG,
            foreground=self.CLR_FG_LIGHT,
            insertcolor=self.CLR_FG_LIGHT)
        style.configure(
            'TCombobox',
            font=self.FONT_BASE,
            fieldbackground=self.CLR_GRAPH_BG,
            background=self.CLR_BTN_BG,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'TCombobox',
            fieldbackground=[('disabled', '#DCDAD5'), ('readonly', self.CLR_GRAPH_BG)],
            foreground=[('disabled', '#8C8C8C'), ('readonly', self.CLR_TEXT_DARK)],
            selectbackground=[('readonly', self.CLR_GRAPH_BG)],
            selectforeground=[('readonly', self.CLR_TEXT_DARK)])
        style.configure(
            'TProgressbar',
            thickness=25,
            background=self.CLR_ACCENT_GREEN)
        mpl.rcParams['font.family'] = 'Segoe UI'

    def create_widgets(self):
        self.create_header()

        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        # FIX: pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)

        right_panel_container = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel_container, weight=1)

        canvas = Canvas(
            left_panel_container,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            left_panel_container,
            orient="vertical",
            command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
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

        def _on_mousewheel(event):
            try:
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
            except Exception:
                pass
        canvas.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", _on_mousewheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        for cls in ("TCombobox", "TSpinbox"):
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.root.unbind_class(cls, seq)

        self.create_info_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)
        self.create_console_frame(scrollable_frame)
        self.create_graph_frame(right_panel_container)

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
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')

        # --- Plotter Launch Button (packed first to be on the far right) ---
        plotter_button = ttk.Button(
            header_frame,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)

        # --- GPIB Scanner Button (packed second to be to the left of the plotter) ---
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
            command=lambda: launch_visa_scanner(needed=('Keithley 2400',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            header_frame,
            text="Keithley 2400: I-V Measurement",
            bg=self.CLR_HEADER,
            fg=self.CLR_ACCENT_GOLD,
            font=font_title_main).pack(
            side='left',
            padx=20,
            pady=10)
        Label(
            header_frame,
            text=f"Version: {self.PROGRAM_VERSION}",
            bg=self.CLR_HEADER,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_BASE).pack(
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
        frame.pack(pady=10, padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(
            frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        logo_canvas.grid(
            row=0,
            column=0,
            rowspan=4,
            padx=15,
            pady=15,
            sticky='ns')

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE):
            try:
                img = Image.open(
                    self.LOGO_FILE).resize(
                    (self.LOGO_SIZE,
                     self.LOGO_SIZE),
                    Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    image=self.logo_image)
            except Exception as e:
                self.log(f"WARNING: Could not process logo file: {e}")
                logo_canvas.create_text(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    text="LOGO\nERROR",
                    font=self.FONT_BASE,
                    fill=self.CLR_FG_LIGHT,
                    justify='center')
        else:
            self.log(
                f"WARNING: Logo file '{self.LOGO_FILE}' not found or Pillow not installed.")
            logo_canvas.create_text(
                self.LOGO_SIZE / 2,
                self.LOGO_SIZE / 2,
                text="LOGO\nMISSING",
                font=self.FONT_BASE,
                fill=self.CLR_FG_LIGHT,
                justify='center')

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 1, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_BG_DARK).grid(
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
        details_text = ("Program Name: I-V Sweep (2/4-Probe)\n"
                        "Instrument: Keithley 2400\n"
                        "Measurement Range: 100 µΩ to 200 MΩ")
        ttk.Label(
            frame,
            text=details_text,
            justify='left',
            background=self.CLR_BG_DARK).grid(
            row=3,
            column=1,
            padx=10,
            pady=(
                0,
                10),
            sticky='w')

    def create_input_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Sweep Parameters',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=10, padx=10, fill='x')
        self.entries = {}
        grid = ttk.Frame(frame)
        grid.pack(padx=10, pady=10, fill='x')
        grid.grid_columnconfigure((0, 1, 2), weight=1)

        entry_kw = dict(
            font=self.FONT_BASE,
            bg=self.CLR_GRAPH_BG,
            fg=self.CLR_FG_LIGHT,
            insertbackground=self.CLR_FG_LIGHT,
            relief='flat',
            highlightthickness=1,
            highlightbackground=self.CLR_BORDER,
        )

        ttk.Label(
            grid,
            text="Sample Name:").grid(
            row=0,
            column=0,
            columnspan=3,
            sticky='w')
        self.entries["Sample Name"] = Entry(grid, width=20, **entry_kw)
        self.entries["Sample Name"].grid(
            row=1,
            column=0,
            columnspan=3,
            sticky='ew',
            pady=(
                0,
                10))

        ttk.Label(
            grid,
            text="Max Current (µA):").grid(
            row=2,
            column=0,
            sticky='w')
        self.entries["Max Current"] = Entry(grid, width=10, **entry_kw)
        self.entries["Max Current"].grid(
            row=3, column=0, sticky='ew', padx=(0, 5))
        ttk.Label(
            grid,
            text="Step Current (µA):").grid(
            row=2,
            column=1,
            sticky='w')
        self.entries["Step Current"] = Entry(grid, width=10, **entry_kw)
        self.entries["Step Current"].grid(
            row=3, column=1, sticky='ew', padx=(0, 5))
        ttk.Label(grid, text="Loops:").grid(row=2, column=2, sticky='w')
        self.entries["Num Loops"] = Entry(grid, width=5, **entry_kw)
        self.entries["Num Loops"].grid(row=3, column=2, sticky='ew')
        self.entries["Num Loops"].insert(0, "1")

        ttk.Label(
            grid,
            text="Compliance (V):").grid(
            row=4,
            column=0,
            columnspan=2,
            sticky='w',
            pady=(
                10,
                0))
        self.entries["Compliance"] = Entry(grid, width=10, **entry_kw)
        self.entries["Compliance"].grid(
            row=5,
            column=0,
            columnspan=2,
            sticky='ew',
            padx=(
                0,
                5))
        ttk.Label(
            grid,
            text="Delay (s):").grid(
            row=4,
            column=2,
            sticky='w',
            pady=(
                10,
                0))
        self.entries["Delay"] = Entry(grid, width=5, **entry_kw)
        self.entries["Delay"].grid(row=5, column=2, sticky='ew')
        self.entries["Delay"].insert(0, "0.1")

        ttk.Label(
            grid,
            text="Sweep Type:").grid(
            row=6,
            column=0,
            columnspan=3,
            sticky='w',
            pady=(
                10,
                0))
        # Explicit master: a StringVar without one binds to Tk's default
        # root, which may belong to another window in the same process.
        self.sweep_type_var = tk.StringVar(master=self.root)
        self.sweep_type_cb = ttk.Combobox(
            grid,
            textvariable=self.sweep_type_var,
            state='readonly',
            font=self.FONT_BASE,
            values=list(SWEEP_TYPES))
        self.sweep_type_cb.grid(
            row=7,
            column=0,
            columnspan=3,
            sticky='ew',
            pady=(
                0,
                10))
        self.sweep_type_cb.set(SWEEP_NEG_MAX_TO_MAX)
        self.sweep_type_cb.bind(
            "<<ComboboxSelected>>",
            self._on_sweep_type_change)

        self.custom_list_label = ttk.Label(
            grid, text="Custom Current List (µA):")
        self.custom_list_label.grid(
            row=8,
            column=0,
            columnspan=3,
            sticky='w',
            pady=(
                10,
                0))
        self.custom_list_hint = ttk.Label(
            grid,
            style='Hint.TLabel',
            text=("Separate values with commas, spaces or new lines. "
                  "Points are sourced in the order written, e.g.\n"
                  "0, 1, 2, 5, 10, 5, 2, 1, 0, -1, -2, -5, -10, -5, -2, -1, 0"),
            wraplength=self.LEFT_PANEL_WIDTH - 60,
            justify='left')
        self.custom_list_hint.grid(
            row=9, column=0, columnspan=3, sticky='w')
        self.custom_list_text = scrolledtext.ScrolledText(
            grid, height=5, font=self.FONT_BASE, wrap='word',
            bg=self.CLR_GRAPH_BG, fg=self.CLR_FG_LIGHT,
            insertbackground=self.CLR_FG_LIGHT, relief='flat',
            highlightthickness=1, highlightbackground=self.CLR_BORDER)
        self.custom_list_text.grid(row=10, column=0, columnspan=3, sticky='ew')

        ttk.Label(
            grid,
            text="Keithley 2400 VISA:").grid(
            row=11,
            column=0,
            columnspan=3,
            sticky='w',
            pady=(10, 0))
        self.keithley_combobox = ttk.Combobox(
            grid, font=self.FONT_BASE, state='readonly', width=20)
        self.keithley_combobox.grid(
            row=12,
            column=0,
            columnspan=3,
            sticky='ew',
            pady=(
                0,
                10))

        hw_row = ttk.Frame(grid)
        hw_row.grid(row=13, column=0, columnspan=3, sticky='ew', pady=(0, 10))
        hw_row.grid_columnconfigure((0, 1), weight=1)

        ttk.Label(hw_row, text="Terminals:").grid(row=0, column=0, sticky='w')
        self.terminals_var = tk.StringVar(master=self.root, value=TERMINAL_REAR)
        self.terminals_cb = ttk.Combobox(
            hw_row,
            textvariable=self.terminals_var,
            state='readonly',
            font=self.FONT_BASE,
            width=10,
            values=list(TERMINAL_OPTIONS))
        self.terminals_cb.grid(row=1, column=0, sticky='ew', padx=(0, 5))
        self.terminals_cb.set(TERMINAL_REAR)

        ttk.Label(hw_row, text="Sensing:").grid(row=0, column=1, sticky='w')
        self.sense_mode_var = tk.StringVar(master=self.root, value=SENSE_4WIRE)
        self.sense_mode_cb = ttk.Combobox(
            hw_row,
            textvariable=self.sense_mode_var,
            state='readonly',
            font=self.FONT_BASE,
            width=10,
            values=list(SENSE_OPTIONS))
        self.sense_mode_cb.grid(row=1, column=1, sticky='ew')
        self.sense_mode_cb.set(SENSE_4WIRE)

        button_grid = ttk.Frame(frame)
        button_grid.pack(padx=10, pady=5, fill='x')
        button_grid.grid_columnconfigure((0, 1), weight=1)
        self.scan_button = ttk.Button(
            button_grid,
            text="Scan Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(row=0, column=0, sticky='ew', padx=(0, 5))
        self.file_location_button = ttk.Button(
            button_grid,
            text="Save Location...",
            command=self._browse_file_location)
        self.file_location_button.grid(row=0, column=1, sticky='ew')

        bf = ttk.Frame(frame)
        bf.pack(padx=10, pady=10, fill='x')
        bf.grid_columnconfigure((0, 1), weight=1)
        self.start_button = ttk.Button(
            bf,
            text="Start",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(row=0, column=0, sticky='ew', padx=(0, 5))
        self.stop_button = ttk.Button(
            bf,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(row=0, column=1, sticky='ew')

        self.progress_bar = ttk.Progressbar(
            frame, orient='horizontal', mode='determinate')
        self.progress_bar.pack(padx=10, pady=(5, 10), fill='x')

    def _on_sweep_type_change(self, event=None):
        if not hasattr(self, 'sweep_type_var'):
            return

        selection = self.sweep_type_var.get()
        standard_sweep_entries = [
            self.entries["Max Current"],
            self.entries["Step Current"]]

        if selection == SWEEP_CUSTOM:
            self.custom_list_label.grid()
            self.custom_list_hint.grid()
            self.custom_list_text.grid()
            # Show the worked example the first time the box appears so the
            # expected format is obvious; the user overwrites it freely.
            try:
                if not self.custom_list_text.get("1.0", tk.END).strip():
                    self.custom_list_text.insert("1.0", CUSTOM_LIST_EXAMPLE)
            except tk.TclError:
                pass
            for entry in standard_sweep_entries:
                entry.config(state='disabled')
        else:
            self.custom_list_label.grid_remove()
            self.custom_list_hint.grid_remove()
            self.custom_list_text.grid_remove()
            for entry in standard_sweep_entries:
                entry.config(state='normal')

    def create_console_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Console Output',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=10, padx=10, fill='x')
        self.console_widget = scrolledtext.ScrolledText(
            frame, state='disabled', bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG_LIGHT, font=(
                'Consolas', 10), wrap='word', bd=0, relief='flat',
            highlightthickness=1, highlightbackground=self.CLR_BORDER)
        self.console_widget.pack(
            pady=5,
            padx=5,
            fill='both',
            expand=True,
            side='bottom')

        if self.pre_init_logs:
            self.console_widget.config(state='normal')
            for msg in self.pre_init_logs:
                self.console_widget.insert('end', msg)
            self.console_widget.see('end')
            self.console_widget.config(state='disabled')
            self.pre_init_logs = []

        self.log("Console initialized.")
        return frame

    def create_graph_frame(self, parent):
        graph_container = LabelFrame(
            parent,
            text='Live I-V Curve',
            relief='groove',
            bg=self.CLR_GRAPH_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)

        self.figure = Figure(
            figsize=(8, 8), dpi=100, facecolor=self.CLR_GRAPH_BG,
            constrained_layout=True)
        self.ax_vi, self.ax_ri = self.figure.subplots(2, 1, sharex=True)

        self.ax_vi.grid(True, linestyle='--', alpha=0.7)
        self.ax_vi.axhline(
            0,
            color='k',
            linestyle='--',
            linewidth=0.7,
            alpha=0.5)
        self.line_main, = self.ax_vi.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=4, linestyle='-')
        self.ax_vi.set_title("Voltage vs. Current", fontweight='bold')
        self.ax_vi.set_ylabel("Voltage (V)")

        self.ax_ri.grid(True, linestyle='--', alpha=0.7)
        self.line_resistance, = self.ax_ri.plot(
            [], [], color=self.CLR_ACCENT_GREEN, marker='o', markersize=4, linestyle='-')
        self.ax_ri.set_title("Resistance vs. Current", fontweight='bold')
        self.ax_ri.set_xlabel("Current (A)")
        self.ax_ri.set_ylabel("Resistance (Ω)")
        self.ax_ri.set_yscale('log')

        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_line = f"[{timestamp}] {message}\n"
        if hasattr(self, 'console_widget'):
            self.console_widget.config(state='normal')
            self.console_widget.insert('end', log_line)
            self.console_widget.see('end')
            self.console_widget.config(state='disabled')
        else:
            self.pre_init_logs.append(log_line)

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
        """Run state in the window title and the figure title. Never raises."""
        try:
            self.root.title(f"{self.BASE_TITLE} -- {text}" if text else self.BASE_TITLE)
            sample = self.params.get('sample_name', '')
            self.figure.suptitle(
                f"Sample: {sample}  |  {text}" if text else f"Sample: {sample}",
                fontweight='bold')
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
        sense_mode = self.sense_mode_var.get()
        params = {
            'sample_name': self.entries["Sample Name"].get().strip(),
            'sweep_type': sweep_type,
            'visa_address': self.keithley_combobox.get(),
            'terminals': self.terminals_var.get(),
            'sense_mode': sense_mode,
            'wires': 4 if sense_mode == SENSE_4WIRE else 2,
            'save_path': self.file_location_path,
            'max_current_uA': 0.0,
            'step_current_uA': 0.0,
            'custom_list_str': '',
        }
        if not params['sample_name']:
            raise ValueError("Sample Name is required.")
        if not params['visa_address']:
            raise ValueError("Select the Keithley 2400 VISA address (Scan Instruments).")
        if params['terminals'] not in TERMINAL_OPTIONS:
            raise ValueError("Select Rear or Front terminals.")
        if params['sense_mode'] not in SENSE_OPTIONS:
            raise ValueError("Select 4-Wire or 2-Wire sensing.")
        if not params['save_path']:
            raise ValueError("Choose a Save Location first.")
        if not os.path.isdir(params['save_path']):
            raise ValueError(f"Save Location does not exist:\n{params['save_path']}")

        try:
            params['num_loops'] = int(self.entries["Num Loops"].get().strip())
        except ValueError:
            raise ValueError("Loops must be a whole number (1 or more).")
        try:
            params['compliance_v'] = float(self.entries["Compliance"].get().strip())
        except ValueError:
            raise ValueError("Compliance (V) must be a number.")
        validate_k2400_source(0.0, params['compliance_v'])   # with the current below
        try:
            params['delay_s'] = float(self.entries["Delay"].get().strip())
        except ValueError:
            raise ValueError("Delay (s) must be a number.")
        if not math.isfinite(params['delay_s']) or params['delay_s'] < 0:
            raise ValueError("Delay (s) must be a finite non-negative number.")

        custom_values = None
        if sweep_type == SWEEP_CUSTOM:
            params['custom_list_str'] = self.custom_list_text.get("1.0", tk.END)
            custom_values = parse_custom_list(params['custom_list_str'])
        else:
            try:
                params['max_current_uA'] = float(self.entries["Max Current"].get().strip())
                params['step_current_uA'] = float(self.entries["Step Current"].get().strip())
            except ValueError:
                raise ValueError("Max Current and Step Current (µA) must be numbers.")
            if not (math.isfinite(params['max_current_uA']) and math.isfinite(params['step_current_uA'])):
                raise ValueError("Max Current and Step Current (µA) must be finite numbers.")
            if params['max_current_uA'] == 0:
                raise ValueError("Max Current must not be zero.")
            if params['step_current_uA'] <= 0:
                raise ValueError("Step Current must be greater than zero.")

        points_uA = build_sweep_points(
            sweep_type,
            max_val=params['max_current_uA'],
            step_val=params['step_current_uA'],
            num_loops=params['num_loops'],
            custom_values=custom_values)
        points_A = points_uA * 1e-6
        check_sweep_limits(points_A, K2400_MAX_CURRENT_A, "A")
        params['max_abs_current_A'] = float(np.max(np.abs(points_A)))
        validate_k2400_source(params['max_abs_current_A'], params['compliance_v'])
        return params, points_A

    def _write_file_header(self, params, n_points):
        with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
            f.write(f"# Program: Keithley 2400 I-V Sweep v{self.PROGRAM_VERSION}\n")
            f.write(f"# Sample: {params['sample_name']}\n")
            f.write(f"# Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"# Instrument: Keithley 2400 at {params['visa_address']} "
                    f"(source I, measure V, {params['terminals'].lower()} terminals, "
                    f"{params['sense_mode']})\n")
            f.write(f"# Sweep type: {ascii_label(params['sweep_type'])}\n")
            if params['sweep_type'] == SWEEP_CUSTOM:
                f.write(f"# Custom list (uA): {' '.join(params['custom_list_str'].split())}\n")
            else:
                f.write(f"# Max current: {params['max_current_uA']:g} uA, "
                        f"step: {params['step_current_uA']:g} uA\n")
            f.write(f"# Loops: {params['num_loops']}, points: {n_points}\n")
            f.write(f"# Compliance: {params['compliance_v']:g} V, delay: {params['delay_s']:g} s\n")
            f.write("# Compliance column: 1 = voltage compliance reached at that point\n")
            writer = csv.writer(f, delimiter='\t')
            writer.writerow(
                ["Current (A)", "Voltage (V)", "Resistance (Ohm)", "Compliance"])

    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _append_row(self, current, voltage, resistance, in_compliance):
        cells = [f"{current:.8e}", f"{voltage:.8e}", f"{resistance:.8e}",
                 "1" if in_compliance else "0"]
        self._keeper().append(self.data_filepath, "\t".join(cells) + "\n", eol="\r\n")

    def start_measurement(self):
        if self.is_running:
            return
        try:
            params, points = self._collect_params()
        except Exception as e:
            self.log(f"Cannot start: {e}")
            messagebox.showerror("Check the parameters", f"{e}")
            return

        try:
            self.params = params
            self.sweep_points = points
            self.log(f"Sweep type '{params['sweep_type']}': {len(points)} points, "
                     f"|I|max = {params['max_abs_current_A'] * 1e6:g} µA, "
                     f"compliance {params['compliance_v']:g} V, "
                     f"terminals: {params['terminals']}, "
                     f"sensing: {params['sense_mode']}.")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_name = f"{params['sample_name']}_{ts}_IV.dat"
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
        self.start_button.config(state='disabled')
        self.stop_button.config(state='normal')
        for key in self.data_storage:
            self.data_storage[key].clear()

        self.line_main.set_data([], [])
        self.line_resistance.set_data([], [])
        self.progress_bar['value'] = 0
        self.progress_bar['maximum'] = len(points)
        self._set_banner("RUNNING")
        self.log("Measurement sweep started.")

        self.measurement_thread = threading.Thread(
            target=self._measurement_worker,
            args=(params, points),
            daemon=True)
        self.measurement_thread.start()
        self._pump_after_id = self.root.after(100, self._process_data_queue)

    def stop_measurement(self):
        """Ask the worker to stop. The worker finishes the point in hand,
        ramps the source to zero and switches the output off itself; the
        GUI thread never touches the instrument."""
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
    def _measurement_worker(self, params, points):
        q = self.data_queue
        outcome = "finished"
        try:
            q.put(("LOG", f"Connecting to {params['visa_address']}..."))
            idn = self.backend.connect_and_configure(
                params['visa_address'],
                params['max_abs_current_A'],
                params['compliance_v'],
                terminals=params['terminals'],
                wires=params['wires'])
            q.put(("LOG",
                   f"Connected: {idn} ({params['terminals']} terminals, "
                   f"{params['sense_mode']})"))
            q.put(("LOG", "Output ON at 0 A. Sweeping..."))

            delay = params['delay_s']
            n = len(points)
            for i, current in enumerate(points):
                if self.stop_event.is_set():
                    outcome = "stopped"
                    break
                # Event.wait returns True as soon as Stop is pressed, so a
                # long settling delay never holds the output on.
                result = self.backend.measure_at_current(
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
            q.put(("LOG", "Ramping to 0 A and switching the output OFF..."))
            self.backend.shutdown()
            q.put(("DONE", outcome))

    # ------------------------------------------------------------------
    # GUI-thread queue pump
    # ------------------------------------------------------------------
    def _process_data_queue(self):
        self._pump_after_id = None
        finished = False
        try:
            while True:
                item = self.data_queue.get_nowait()
                kind = item[0]
                if kind == "LOG":
                    self.log(item[1])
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
            self._pump_after_id = self.root.after(100, self._process_data_queue)

    def _handle_point(self, i, n, current, voltage, tripped):
        if tripped:
            self.log(f"WARNING: voltage compliance reached at {current:.4e} A "
                     "- check the sample connections.")
        resistance = voltage / current if current != 0 else float('nan')
        self.data_storage['current'].append(current)
        self.data_storage['voltage'].append(voltage)
        self.data_storage['resistance'].append(resistance)
        try:
            self._append_row(current, voltage, resistance, tripped)
        except Exception as e:
            self.log(f"ERROR writing data file: {e}")
        self.log(f"  {i + 1}/{n}: I = {current:.4e} A, V = {voltage:.6e} V, "
                 f"R = {resistance:.4e} Ω")
        self._update_plots()
        self.progress_bar['value'] = i + 1

    def _update_plots(self):
        i_data = np.array(self.data_storage['current'], dtype=float)
        v_data = np.array(self.data_storage['voltage'], dtype=float)
        r_data = np.array(self.data_storage['resistance'], dtype=float)

        ok_v = np.isfinite(i_data) & np.isfinite(v_data)
        self.line_main.set_data(i_data[ok_v], v_data[ok_v])
        # log y-axis: keep finite, positive resistances only
        ok_r = np.isfinite(i_data) & np.isfinite(r_data) & (r_data > 0)
        self.line_resistance.set_data(i_data[ok_r], r_data[ok_r])

        self.ax_vi.relim()
        self.ax_vi.autoscale_view()

        r_pos = r_data[ok_r]
        self.ax_ri.relim()
        if r_pos.size > 0 and float(np.min(r_pos)) == float(np.max(r_pos)):
            r0 = float(r_pos[0])
            self.ax_ri.autoscale_view(scalex=True, scaley=False)
            self.ax_ri.set_ylim(r0 / 10.0, r0 * 10.0)
        else:
            self.ax_ri.set_autoscaley_on(True)
            self.ax_ri.autoscale_view()
        self.canvas.draw_idle()

    def _finish_run(self, outcome):
        self._keeper().finish()
        self.is_running = False
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        n_pts = len(self.data_storage['current'])
        if outcome == "finished":
            msg = f"SWEEP COMPLETE - {n_pts} points saved."
        elif outcome == "stopped":
            msg = f"STOPPED by user after {n_pts} points. Output is OFF."
        else:
            msg = f"ABORTED on error after {n_pts} points. Output is OFF. See console."
        problem = getattr(self.backend, 'off_problem', "")
        if isinstance(problem, str) and problem:
            msg = (f"CRITICAL: K2400 OUTPUT OFF NOT CONFIRMED - CHECK FRONT PANEL "
                   f"({problem}; {outcome} after {n_pts} points)")
            outcome = "error"
        self.log(msg)
        if self.data_filepath:
            self.log(f"Data file: {self.data_filepath}")
        self._set_banner(msg.split(' - ')[0].split('.')[0])
        self._beep(2 if outcome == "finished" else 3)

    # ------------------------------------------------------------------
    def _scan_for_visa_instruments(self):
        if pyvisa is None or self.backend.rm is None:
            self.log("ERROR: PyVISA not found or NI-VISA backend is missing.")
            return
        self.log("Scanning for VISA instruments...")
        try:
            resources = self.backend.rm.list_resources()
            if resources:
                self.log(f"Found: {resources}")
                self.keithley_combobox['values'] = resources
                default_k2400_addr = next(
                    (r for r in resources if _is_gpib_address(r, "::24::")), None)
                if default_k2400_addr:
                    self.keithley_combobox.set(default_k2400_addr)
                else:
                    for res in resources:
                        if _is_gpib_address(res, "::24::"):
                            self.keithley_combobox.set(res)
                            break
                    if not self.keithley_combobox.get() and resources:
                        self.keithley_combobox.set(resources[0])
            else:
                self.log("No VISA instruments found.")
        except Exception as e:
            self.log(f"ERROR during scan: {e}")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        if self.is_running:
            if not messagebox.askyesno(
                    "Exit", "Measurement is running. Stop and exit?"):
                return
            # Let the worker take the output off; it owns the instrument.
            self.stop_event.set()
            t = self.measurement_thread
            if t is not None and t.is_alive():
                t.join(timeout=15)
                if t.is_alive():
                    self.log(
                        "WARNING: Worker thread is still shutting down after timeout; "
                        "K2400 output may still be live.")
                    if messagebox.askyesno(
                            "Shutdown Still Running",
                            "The measurement worker has not finished shutting down the "
                            "Keithley 2400 yet.\n\nKeep waiting for a safe shutdown?\n"
                            "(Select No to close anyway and verify K2400 output is OFF.)"):
                        return
            try:
                if self._pump_after_id is not None:
                    self.root.after_cancel(self._pump_after_id)
            except Exception:
                pass
        if self.is_running:
            try:
                self._process_data_queue()          # points the worker still queued
            except Exception as e:
                print(f"last points not saved: {e}")
        self._keeper().finish()
        self.root.destroy()


def main():
    root = tk.Tk()
    MeasurementAppGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
