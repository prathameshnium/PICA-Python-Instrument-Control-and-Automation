'''
 PROGRAM:      Keysight E4980A Frequency Scan (R-X) GUI
 PURPOSE:      Provide a robust interface for automating Frequency sweeps with ALC,
               Aperture control, Open/Short corrections, Cable Length correction,
               and Full Impedance calculations derived from measured R-X.
               Mirrors legacy LabVIEW panel: Funct R-X, Level 1V, Range auto,
               Bias 0V, Meas Time Med, V_ac on, V_dc off, Corr 1m open short.
'''

import tkinter as tk
from tkinter import (
    ttk,
    Label,
    Entry,
    LabelFrame,
    filedialog,
    messagebox,
    scrolledtext,
    Canvas,
)
import os
import time
import math
import traceback
from datetime import datetime
import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.ticker import EngFormatter, NullFormatter
import matplotlib as mpl
from multiprocessing import Process
import runpy
import threading
import queue
import atexit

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



def run_script_process(script_path, argv=None):
    """Wrapper to execute a script using runpy in its own directory."""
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
        plotter_path = os.path.join(
            script_dir, "..", "utils", "PlotterUtil_GUI.py"
        )
        if not os.path.exists(plotter_path):
            messagebox.showerror(
                "File Not Found",
                f"Plotter utility not found at expected path:\n{plotter_path}",
            )
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch Plotter Utility: {e}"
        )


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(
            script_dir, "..", "utils", "GPIB_Instrument_Scanner_GUI.py"
        )
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found",
                f"GPIB Scanner not found at expected path:\n{scanner_path}",
            )
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch GPIB Scanner: {e}"
        )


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


# --- Pillow for Logo Image ---
try:
    from PIL import Image, ImageTk

    PIL_AVAILABLE = True
    try:
        RESAMPLE_FILTER = Image.Resampling.LANCZOS
    except AttributeError:
        RESAMPLE_FILTER = Image.LANCZOS
except ImportError:
    PIL_AVAILABLE = False

# --- Packages for Back end ---
try:
    import pyvisa

    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False


# ===============================================================================
# BACKEND CLASS - Instrument Control Logic
# ===============================================================================

E4980A_OVERLOAD_THRESHOLD = 9.0e37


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


class LCR_Backend:
    """Handles all SCPI communication with the Keysight E4980A."""

    SETUP_TIMEOUT_MS = 15000
    MEAS_TIMEOUT_MS = 60000       # low-freq + LONG + autorange can be slow
    CLOSE_TIMEOUT_MS = 3000       # only short commands: do not hang on a dead link
    bias_uncertain = False        # True from bias on until read back off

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
        """Drain SCPI error queue; raise on any error."""
        errors = []
        for _ in range(20):
            err = self.instrument.query(":SYST:ERR?").strip()
            if err.startswith("0,") or err.startswith("+0,"):
                break
            errors.append(err)
        if errors:
            raise RuntimeError(f"SCPI errors after {context}: {errors}")

    def safe_ramp_dc_bias(self, target_v, step=0.5, dwell=0.1):
        """Safely ramps the DC bias to the target voltage."""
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
        """Configures the instrument for a Frequency sweep using R-X function."""
        print("\n--- [Backend] Initializing Keysight E4980A ---")
        self.params = p
        if not self.rm:
            raise ConnectionError("VISA Resource Manager unavailable.")

        inst = self.rm.open_resource(p["lcr_visa"])
        idn_verified = False
        try:
            inst.timeout = self.SETUP_TIMEOUT_MS      # raised below, for the points
            inst.read_termination = "\n"
            inst.write_termination = "\n"
            self.instrument = inst

            idn = inst.query("*IDN?").strip()
            if "E4980" not in idn:
                raise ConnectionError(f"Not an E4980A: {idn}")
            idn_verified = True

            self.has_opt001 = "001" in inst.query("*OPT?")

            # Strict Safety Ceilings: Hard cap at 2.0 V regardless of options
            v_bias_max = min(2.0, 40.0 if self.has_opt001 else 2.0)
            v_ac_max = min(2.0, 20.0 if self.has_opt001 else 2.0)
            
            if abs(p["dc_bias"]) > v_bias_max:
                raise ValueError(f"|DC Bias| > {v_bias_max} V safety limit.")
            if not (0 < p["ac_bias"] <= v_ac_max):
                raise ValueError(f"AC level outside 0-{v_ac_max} Vrms safety limit.")
            if (not self.has_opt001 and abs(p["dc_bias"]) >= 1e-9
                    and p["dc_bias"] not in (1.5, 2.0)):
                raise ValueError(
                    "Without Option 001, DC bias must be 0, 1.5 or 2 V."
                )

            # Instrument configuration
            inst.write("*RST; *CLS")
            time.sleep(1.0)  # Graceful reset
            inst.write(":DISP:ENAB ON")
            time.sleep(0.2)

            inst.write(":FUNC:IMP RX")
            inst.write(f":APER {p['aper']}")
            inst.write(":FUNC:IMP:RANG:AUTO ON")
            time.sleep(0.2)

            # Fix: :FORM ASC (ASC is a parameter, not a node)
            inst.write(":FORM ASC")

            inst.write(":FUNC:SMON:VAC ON")
            inst.write(":FUNC:SMON:IAC ON")
            if self.has_opt001:
                inst.write(":FUNC:SMON:VDC OFF")
                inst.write(":FUNC:SMON:IDC OFF")
            time.sleep(0.2)

            if p["alc_enabled"]:
                inst.write(":AMPL:ALC ON")
            else:
                inst.write(":AMPL:ALC OFF")
            time.sleep(0.2)

            inst.write(f":CORR:LENG {p['cable_len']}")
            if p["corr_enabled"]:
                inst.write(":CORR:OPEN:STAT ON")
                inst.write(":CORR:SHOR:STAT ON")
            else:
                inst.write(":CORR:OPEN:STAT OFF")
                inst.write(":CORR:SHOR:STAT OFF")
            time.sleep(0.2)

            inst.write(f":VOLT {p['ac_bias']}")
            time.sleep(0.5)  # Let AC level settle

            inst.write(":TRIG:SOUR BUS")
            inst.write(":INIT:CONT ON")
            time.sleep(0.2)

            # Conditional DC Bias Handling
            if abs(p["dc_bias"]) < 1e-9:
                inst.write(":BIAS:VOLT 0")
                inst.write(":BIAS:STAT OFF")
            else:
                inst.write(":BIAS:VOLT 0")
                self.bias_uncertain = True
                inst.write(":BIAS:STAT ON")
                time.sleep(0.5)
                
                if self.has_opt001:
                    print(f"  Ramping DC Bias to {p['dc_bias']} V...")
                    self.safe_ramp_dc_bias(p["dc_bias"])
                else:
                    inst.write(f":BIAS:VOLT {p['dc_bias']}")
                    time.sleep(1.0)  # Graceful settle for discrete bias step

            self._check_errors("configuration")
            if abs(p["dc_bias"]) < 1e-9:
                self.bias_uncertain = False      # switched off above, no error reported
            inst.timeout = self.MEAS_TIMEOUT_MS
            print(f"  Connected & configured (RX mode): {idn}")
        except Exception:
            if idn_verified:
                try:
                    inst.timeout = self.CLOSE_TIMEOUT_MS
                    inst.write(":BIAS:VOLT 0")
                    inst.write(":BIAS:STAT OFF")
                    self._confirm_bias_off(inst)
                except Exception:
                    pass
            try:
                inst.close()
            except Exception:
                pass
            self.instrument = None
            raise

    def perform_measurement(self, freq, delay):
        """Set frequency, settle, trigger one measurement, fetch R, X, status."""
        if not self.instrument:
            raise ConnectionError("Instrument is not connected.")

        self.instrument.write(f":FREQ {freq}")
        time.sleep(delay)  # settle at the new frequency
        if delay >= 10.0 and str(self.instrument.query(":FUNC:IMP?")).strip().upper() != "RX":
            raise ConnectionError("the E4980A is not in RX mode (switched off and on "
                                  "during the delay?)")

        self.instrument.write(":TRIG:IMM")  # trigger one measurement (BUS armed)
        self.instrument.query("*OPC?")  # Wait for operation complete
        vals = self.instrument.query_ascii_values(":FETC?")
        if len(vals) < 3:        # always R, X, status (User's Guide p. 264)
            raise ValueError(f"incomplete :FETC? reply {vals!r}")

        return vals[0], vals[1], int(vals[2])

    def reconnect(self):
        """Close and set the meter up again with the Start settings (also
        right after a power cut)."""
        if self.instrument:
            self.close_instrument()
        self.initialize_instrument(self.params)

    def _confirm_bias_off(self, inst):
        """After :BIAS:STAT OFF. Asked only when the bias had been on."""
        if self.bias_uncertain and float(inst.query(":BIAS:STAT?")) == 0:
            self.bias_uncertain = False

    def close_instrument(self):
        """-> False if the DC bias was on and is not confirmed off."""
        print("--- [Backend] Closing instrument connection. ---")
        inst = self.instrument
        if not inst and self.bias_uncertain:
            # The link was lost with the bias on: open the session once more,
            # only to switch the bias off.
            try:
                inst = self.rm.open_resource(self.params["lcr_visa"])
                inst.timeout = self.CLOSE_TIMEOUT_MS
                inst.read_termination = inst.write_termination = "\n"
                if "E4980" not in inst.query("*IDN?"):
                    raise ConnectionError("not an E4980A")
            except Exception as e:
                print(f"  CRITICAL: cannot reach the E4980A to switch the bias off: {e}")
                try:
                    inst.close()
                except Exception:
                    pass
                return False
            self.instrument = inst
        if not inst:
            return True
        try:
            inst.timeout = self.CLOSE_TIMEOUT_MS
            if self.bias_uncertain:
                inst.clear()             # no old reply may answer :BIAS:STAT? below
        except Exception:
            pass
        ramped = False
        if self.has_opt001:
            try:
                print("  Ramping bias to zero and turning off...")
                self.safe_ramp_dc_bias(0.0)
                ramped = True
            except Exception as e:
                print(f"  Warning during LCR bias ramp to 0: {e}")
        if not ramped:
            try:
                inst.write(":BIAS:VOLT 0")
                time.sleep(0.5)
            except Exception as e:
                print(f"  Warning setting :BIAS:VOLT 0: {e}")
        try:
            inst.write(":BIAS:STAT OFF")
            self._confirm_bias_off(inst)
        except Exception as e:
            print(f"  Warning sending :BIAS:STAT OFF: {e}")
        try:
            inst.write(":DISP:PAGE MEAS")
            time.sleep(0.2)
        except Exception as e:
            print(f"  Warning restoring display page: {e}")
        try:
            inst.close()
            print("  E4980A connection closed.")
        except Exception as e:
            print(f"  Warning closing VISA session: {e}")
        finally:
            self.instrument = None
        return not self.bias_uncertain


# ===============================================================================
# LIVE-PLOT COLUMNS - every saved column (except Frequency) can be put on
# either subplot. Order, names and indices MUST match DATA_HEADER and the
# list returned by calculate_impedance_parameters (checked after the class).
# Labels are plot-only text; the data file never sees them.
# ===============================================================================

PLOT_COLUMNS = (
    # (DATA_HEADER name, calc index, Y-axis label)
    ("Q", 0, "Quality Factor, Q"),
    ("D", 1, "Dissipation Factor, D"),
    ("G(1/Rp)", 2, "Conductance, G (S)"),
    ("B", 3, "Susceptance, B (S)"),
    ("Cp", 4, "Capacitance, Cp (F)"),
    ("Lp", 5, "Inductance, Lp (H)"),
    ("Cs", 6, "Series Capacitance, Cs (F)"),
    ("Ls", 7, "Series Inductance, Ls (H)"),
    ("lZl", 8, "Impedance Magnitude, |Z| (Ω)"),
    ("theta", 9, "Phase Angle, θ (rad)"),
    ("chi", 10, "Reactance, X (Ω)"),
    ("R(Rs)", 11, "Series Resistance, Rs (Ω)"),
    ("theta(deg.)", 12, "Phase Angle, θ (deg)"),
    ("Rp", 13, "Parallel Resistance, Rp (Ω)"),
    ("1/lZl", 14, "Admittance Magnitude, |Y| (S)"),
    ("Omega", 15, "Angular Frequency, ω (rad/s)"),
    ("Cp''", 16, "Imaginary Capacitance, Cp'' (F)"),
    ("Cs''", 17, "Series Imaginary Capacitance, Cs'' (F)"),
)
PLOT_COLUMN_NAMES = tuple(name for name, _, _ in PLOT_COLUMNS)
PLOT_COLUMN_INDEX = {name: idx for name, idx, _ in PLOT_COLUMNS}
PLOT_COLUMN_LABELS = {name: label for name, _, label in PLOT_COLUMNS}
PLOT_COLUMN_BY_LABEL = {label: name for name, _, label in PLOT_COLUMNS}
DEFAULT_TOP_Y = "Cp"
DEFAULT_BOTTOM_Y = "G(1/Rp)"
# Order of the Top Y / Bottom Y drop-down lists only: R, X, Cp, G, D
# first, then every other column in DATA_HEADER order. Display order
# only; PLOT_COLUMNS (above) still maps the saved columns.
PLOT_MENU_FIRST = ("R(Rs)", "chi", "Cp", "G(1/Rp)", "D")
PLOT_MENU_ORDER = (
    tuple(n for n in PLOT_MENU_FIRST if n in PLOT_COLUMN_INDEX)
    + tuple(n for n in PLOT_COLUMN_NAMES if n not in PLOT_MENU_FIRST)
)

# Pre-v2 data_storage keys, kept as aliases of the per-column lists so
# older code paths keep working ("freq" and "status" are their own lists).
LEGACY_STORAGE_ALIASES = {
    "cp": "Cp",
    "g": "G(1/Rp)",
    "rs": "R(Rs)",
    "rp": "Rp",
}


def new_data_storage():
    """Fresh in-memory store: "freq", "status", one list per PLOT_COLUMNS
    name, and the legacy keys as aliases (same list objects), so
    list.clear() on every key keeps the aliases intact."""
    storage = {"freq": []}
    for name in PLOT_COLUMN_NAMES:
        storage[name] = []
    for alias, name in LEGACY_STORAGE_ALIASES.items():
        storage[alias] = storage[name]
    storage["status"] = []
    return storage


def _finite_values(values):
    """Finite floats from values, skipping NaN/inf/None/non-numbers."""
    out = []
    for v in values:
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            out.append(fv)
    return out


# ===============================================================================
# FREQUENCY SWEEP DENSITY (Advanced Options). Pure helpers, no Tk.
# The default 379-point array spans 20 Hz to 2 MHz and is used unless the
# user explicitly picks another density in Advanced Options.
# ===============================================================================

FREQ_HW_MIN = 20.0           # Hz, Keysight E4980A lowest test frequency
FREQ_HW_MAX = 2_000_000.0    # Hz, Keysight E4980A highest test frequency
MAX_SWEEP_POINTS = 10000     # a typo must never queue millions of points

MAX_BANDS = 10               # rows in the Advanced Options band table

# The default sweep written as (From Hz, To Hz, Step Hz) bands, To
# inclusive; a point shared by two bands is measured once. Built from
# these bands the sweep is identical to default_sweep_frequencies().
DEFAULT_BANDS = (
    (20, 1000, 10),
    (1000, 10000, 100),
    (10000, 100000, 1000),
    (100000, 1000000, 10000),
    (1000000, 2000000, 100000),
)

FREQ_MODES = {
    "default": "Default (379 pts, 20 Hz - 2 MHz)",
    "bands": "Custom bands: From - To, Step (LabVIEW style)",
    "points_per_decade": "Log-spaced: Points per decade",
    "total_log": "Log-spaced: Total points in range",
    "total_linear": "Linear-spaced: Total points in range",
}

DEFAULT_FREQ_CONFIG = {
    "mode": "default",
    "start_hz": FREQ_HW_MIN,
    "stop_hz": FREQ_HW_MAX,
    "points_per_decade": 20,
    "total_points": 100,
    "bands": DEFAULT_BANDS,
}


def default_sweep_frequencies():
    """The standard 379-point sweep, 20 Hz to 2 MHz (integer Hz, so the
    :FREQ command text and the saved rows stay exact integers)."""
    return np.concatenate(
        [
            np.arange(20, 1000, 10),             # 20-990 Hz, 10 Hz steps
            np.arange(1000, 10000, 100),         # 1-9.9 kHz, 100 Hz steps
            np.arange(10000, 100000, 1000),      # 10-99 kHz, 1 kHz steps
            np.arange(100000, 1000000, 10000),   # 100-990 kHz, 10 kHz steps
            np.arange(1000000, 2000001, 100000),  # 1-2 MHz, 100 kHz steps
        ]
    )


def _as_freq(value, name):
    """value as a finite float in [FREQ_HW_MIN, FREQ_HW_MAX] Hz."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number in Hz.")
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number in Hz.") from None
    if not math.isfinite(f):
        raise ValueError(f"{name} must be a finite number.")
    if not FREQ_HW_MIN <= f <= FREQ_HW_MAX:
        raise ValueError(
            f"{name} ({f:g} Hz) is outside the E4980A range "
            f"20 Hz - 2 MHz.")
    return f


def _as_count(value, name):
    """value as an int >= 1 (integral floats such as 20.0 accepted)."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a whole number.")
    if isinstance(value, (int, np.integer)):
        n = int(value)
    else:
        try:
            f = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a whole number.") from None
        if not math.isfinite(f) or not f.is_integer():
            raise ValueError(f"{name} must be a whole number.")
        n = int(f)
    if n < 1:
        raise ValueError(f"{name} must be at least 1.")
    return n


def build_band_frequencies(bands):
    """Sweep from (From, To, Step) bands: each band runs From, From+Step,
    ... up to To inclusive (To is added if the steps do not land on
    it). The union is sorted and shared points are measured once."""
    bands = list(bands or ())
    if not bands:
        raise ValueError("Enter at least one band (From, To, Step).")
    if len(bands) > MAX_BANDS:
        raise ValueError(f"At most {MAX_BANDS} bands.")
    parts = []
    total = 0
    for i, band in enumerate(bands, start=1):
        try:
            lo, hi, step = band
        except (TypeError, ValueError):
            raise ValueError(
                f"Band {i} needs From, To and Step.") from None
        lo = _as_freq(lo, f"Band {i} From")
        hi = _as_freq(hi, f"Band {i} To")
        if lo > hi:
            raise ValueError(f"Band {i}: From must not be above To.")
        if isinstance(step, bool):
            raise ValueError(f"Band {i} Step must be a number in Hz.")
        try:
            st = float(step)
        except (TypeError, ValueError):
            raise ValueError(
                f"Band {i} Step must be a number in Hz.") from None
        if not math.isfinite(st) or st <= 0:
            raise ValueError(f"Band {i} Step must be above 0 Hz.")
        n_steps = math.floor((hi - lo) / st + 1e-9)
        total += n_steps + 2
        if total > MAX_SWEEP_POINTS + MAX_BANDS:
            raise ValueError(
                f"Band {i}: that Step gives more than "
                f"{MAX_SWEEP_POINTS} points.")
        vals = lo + st * np.arange(n_steps + 1)
        vals = np.round(vals, 6)  # 0.1 + 0.2 noise must not split points
        vals = vals[vals <= hi]
        if vals.size == 0 or vals[-1] < hi:
            vals = np.append(vals, hi)
        parts.append(vals)
    arr = np.unique(np.concatenate(parts).astype(float))
    if arr.size > MAX_SWEEP_POINTS:
        raise ValueError(
            f"The bands give {arr.size} points; at most "
            f"{MAX_SWEEP_POINTS}.")
    if np.all(arr == np.round(arr)):
        # Whole-Hz bands send ":FREQ 1000", exactly like the default.
        return arr.astype(np.int64)
    return arr


def format_bands(bands):
    """'20 Hz-1 kHz/10 Hz; ...' ASCII text of a band list."""
    return "; ".join(
        f"{format_hz(lo)}-{format_hz(hi)}/{format_hz(st)}"
        for lo, hi, st in bands)


def build_frequency_array(mode="default", start_hz=FREQ_HW_MIN,
                          stop_hz=FREQ_HW_MAX, points_per_decade=20,
                          total_points=100, bands=None):
    """Sweep frequencies (1-D float array, ascending) for a density mode.

    "default" ignores every other argument and returns
    default_sweep_frequencies(). The custom modes span
    [start_hz, stop_hz] inclusive, both within 20 Hz - 2 MHz, with
    exact endpoints. Raises ValueError on any invalid input."""
    if mode not in FREQ_MODES:
        raise ValueError(f"Unknown frequency mode: {mode!r}.")
    if mode == "default":
        return default_sweep_frequencies()
    if mode == "bands":
        return build_band_frequencies(
            DEFAULT_BANDS if bands is None else bands)

    start = _as_freq(start_hz, "Start frequency")
    stop = _as_freq(stop_hz, "Stop frequency")
    if start > stop:
        raise ValueError("Start frequency must not be above Stop frequency.")

    if mode == "points_per_decade":
        ppd = _as_count(points_per_decade, "Points per decade")
        if start == stop:
            return np.array([start])
        try:
            n_float = math.log10(stop / start) * ppd
        except OverflowError:
            n_float = math.inf
        if not n_float + 1 <= MAX_SWEEP_POINTS:
            raise ValueError(
                f"{ppd} points per decade gives more than "
                f"{MAX_SWEEP_POINTS} points.")
        n_pts = max(2, int(round(n_float)) + 1)
        arr = np.geomspace(start, stop, n_pts)
    else:
        n_pts = _as_count(total_points, "Total points")
        if n_pts > MAX_SWEEP_POINTS:
            raise ValueError(
                f"Total points must be at most {MAX_SWEEP_POINTS}.")
        if start == stop:
            return np.array([start])
        if n_pts < 2:
            raise ValueError(
                "Total points must be at least 2 when Start and Stop "
                "differ.")
        if mode == "total_log":
            arr = np.geomspace(start, stop, n_pts)
        else:
            arr = np.linspace(start, stop, n_pts)

    arr = np.asarray(arr, dtype=float)
    arr[0], arr[-1] = start, stop
    if not (np.all(np.isfinite(arr)) and np.all(arr > 0)
            and np.all(np.diff(arr) > 0)):
        raise ValueError(
            "Start and Stop are too close together for that many points.")
    return arr


def format_hz(f):
    """Compact ASCII frequency text: 40 Hz, 1.5 kHz, 2 MHz."""
    f = float(f)
    for scale, unit in ((1e6, "MHz"), (1e3, "kHz")):
        if abs(f) >= scale:
            return f"{f / scale:.6g} {unit}"
    return f"{f:.6g} Hz"


def format_freq_readout(f):
    """'Measuring:' label text: 1,000 Hz, or 31.62 Hz when fractional."""
    f = float(f)
    if f.is_integer():
        return f"{f:,.0f} Hz"
    return f"{f:,.2f} Hz"


def format_sweep_summary(config, freqs):
    """One-line ASCII description of a sweep, for the GUI and the
    '# Sweep:' line of the data file."""
    config = config or {}
    mode = config.get("mode", "default")
    vals = [float(f) for f in freqs]
    n = len(vals)
    count = f"{n} pt" if n == 1 else f"{n} pts"
    if not vals:
        span = ""
    elif min(vals) == max(vals):
        span = format_hz(vals[0])
    else:
        span = f"{format_hz(min(vals))} - {format_hz(max(vals))}"

    def with_span(head):
        return f"{head}, {span}" if span else head

    if mode == "default":
        text = f"Default ({with_span(count)})"
    elif mode == "bands":
        bands = config.get("bands") or DEFAULT_BANDS
        try:
            detail = format_bands(bands)
        except (TypeError, ValueError):
            detail = "?"
        text = f"Custom bands {detail} ({with_span(count)})"
    elif mode == "points_per_decade":
        text = (f"Custom log {config.get('points_per_decade')} pts/dec "
                f"({with_span(count)})")
    elif mode == "total_log":
        text = f"Custom log {count} ({span})" if span else \
            f"Custom log {count}"
    elif mode == "total_linear":
        text = f"Custom linear {count} ({span})" if span else \
            f"Custom linear {count}"
    else:
        text = f"Custom ({with_span(count)})"
    return text.encode("ascii", "replace").decode("ascii")


def parse_freq_inputs(mode, start_text, stop_text, ppd_text, total_text,
                      fallback=None, band_texts=None):
    """Advanced Options entry texts -> config dict (no array built).

    Default mode keeps the fallback's range/density values, so the
    custom values the user had are offered again next time. Raises
    ValueError with a plain message on unreadable input."""
    fallback = dict(DEFAULT_FREQ_CONFIG, **(fallback or {}))
    if mode not in FREQ_MODES:
        raise ValueError(f"Unknown frequency mode: {mode!r}.")
    if mode == "default":
        return dict(fallback, mode="default")

    def number(text, name):
        try:
            v = float(str(text).strip())
        except ValueError:
            raise ValueError(
                f"{name} must be a number in Hz (e.g. 1000 or 2e6)."
            ) from None
        if not math.isfinite(v):
            raise ValueError(f"{name} must be a finite number.")
        return v

    config = dict(fallback, mode=mode)
    if mode == "bands":
        bands = []
        for i, row in enumerate(band_texts or (), start=1):
            cells = [str(c).strip() for c in row]
            if not any(cells):
                continue  # blank row: ignored
            if not all(cells):
                raise ValueError(
                    f"Band row {i}: fill in From, To and Step "
                    "(or clear the whole row).")
            bands.append(tuple(
                number(c, f"Band row {i} {name}")
                for c, name in zip(cells, ("From", "To", "Step"))))
        if not bands:
            raise ValueError("Enter at least one band (From, To, Step).")
        config["bands"] = tuple(bands)
        return config
    config["start_hz"] = number(start_text, "Start frequency")
    config["stop_hz"] = number(stop_text, "Stop frequency")
    if mode == "points_per_decade":
        config["points_per_decade"] = _as_count(
            str(ppd_text).strip(), "Points per decade")
    else:
        config["total_points"] = _as_count(
            str(total_text).strip(), "Total points")
    return config


def build_from_config(config):
    """build_frequency_array driven by a freq_config dict."""
    cfg = dict(DEFAULT_FREQ_CONFIG, **(config or {}))
    return build_frequency_array(
        cfg["mode"], cfg["start_hz"], cfg["stop_hz"],
        cfg["points_per_decade"], cfg["total_points"], cfg["bands"])


# ===============================================================================
# FRONTEND CLASS - The Main GUI Application
# ===============================================================================

class LCR_Freq_GUI:
    """The main GUI application class for Frequency measurements."""

    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 480  # default sash position so the left panel starts fully visible

    LOGO_FILE_PATH = _pica_logo_path()

    # --- Theme Colours ---
    CLR_BG_DARK = "#B8A392"
    CLR_HEADER = "#E5DCD3"
    CLR_FG_LIGHT = "#2C2825"
    CLR_TEXT_DARK = "#1A1A1A"
    CLR_ACCENT_GOLD = "#BA6B5E"
    CLR_ACCENT_GREEN = "#B68B6E"
    CLR_ACCENT_RED = "#BA6B5E"
    CLR_CONSOLE_BG = "#E5DCD3"
    CLR_GRAPH_BG = "#F4EFEA"
    FONT_SIZE_BASE = 11
    FONT_BASE = ("Segoe UI", FONT_SIZE_BASE)
    FONT_TITLE = ("Segoe UI", FONT_SIZE_BASE + 2, "bold")
    FONT_CONSOLE = ("Consolas", 10)

    # Required output format string
    DATA_HEADER = (
        "Frequency\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\ttheta\tchi\t"
        "R(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\tCp''\tCs''"
    )

    def __init__(self, root):
        self.root = root
        self.root.title("Keysight E4980A Frequency Scan (R-X)")
        self.root.geometry("1600x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 850)

        self.is_running = False
        self._stopping = False          # re-entrancy guard for stop_sweep
        self._close_after_stop = False  # destroy window once worker exits
        self.backend = LCR_Backend()
        self.file_location_path = ""

        # Threading components
        self.data_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker_thread = None

        # Forced Cleanup: register backend close on crash/exit
        atexit.register(self.backend.close_instrument)

        # All 18 saved columns keyed by DATA_HEADER name, plus the legacy
        # "cp"/"g"/"rs"/"rp" aliases (see new_data_storage).
        self.data_storage = new_data_storage()
        self.logo_image = None
        self.sweep_index = 0

        # Y-scale mode: 'auto' uses decade-snapped log when the data is
        # all positive and spans >= 1 decade, linear otherwise;
        # 'log'/'linear' force it.
        self.y_scale_var = tk.StringVar(value="auto")
        self._decade_ylims = {}

        # Column shown on each subplot (DATA_HEADER names). Survive
        # start_sweep; changeable before, during and after a sweep.
        self.top_y_var = tk.StringVar(value=DEFAULT_TOP_Y)
        self.bottom_y_var = tk.StringVar(value=DEFAULT_BOTTOM_Y)
        self._plotted_columns = {}  # axis key -> column last drawn there

        # Frequency array — 20 Hz to 2 MHz, 379 points by default.
        # Only Advanced Options... can replace it.
        self.freq_config = dict(DEFAULT_FREQ_CONFIG)
        self.sweep_frequencies = default_sweep_frequencies()
        self._advanced_win = None  # the Advanced Options dialog, if open

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        # Plain tk Labels default to the system grey; match the panel.
        # (A Label that passes its own bg keeps it.)
        self.root.option_add("*Label.background", self.CLR_BG_DARK)
        self.root.option_add("*Label.foreground", self.CLR_FG_LIGHT)
        style.configure("TFrame", background=self.CLR_BG_DARK)
        style.configure("TPanedWindow", background=self.CLR_BG_DARK)
        style.configure(
            "TLabel",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.configure(
            "TCheckbutton",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.map(
            "TCheckbutton",
            background=[
                ("active", self.CLR_BG_DARK),
                ("hover", self.CLR_BG_DARK),
            ],
        )
        style.configure(
            "TRadiobutton",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.map(
            "TRadiobutton",
            background=[
                ("active", self.CLR_BG_DARK),
                ("hover", self.CLR_BG_DARK),
            ],
        )
        # Plot-panel toolbar styles: match CLR_GRAPH_BG so controls blend
        # seamlessly across the full width of the right panel.
        style.configure("PlotBar.TFrame", background=self.CLR_GRAPH_BG)
        style.configure(
            "PlotBar.TLabel",
            background=self.CLR_GRAPH_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.configure(
            "PlotBar.TRadiobutton",
            background=self.CLR_GRAPH_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.map(
            "PlotBar.TRadiobutton",
            background=[
                ("active", self.CLR_GRAPH_BG),
                ("hover", self.CLR_GRAPH_BG),
            ],
        )
        style.configure(
            "PlotY.TCombobox",
            fieldbackground="#FFFFFF",
            background=self.CLR_HEADER,
            foreground=self.CLR_TEXT_DARK,
            postoffset=(0, 0, 130, 0),
        )
        # foreground must be mapped too: clam maps TCombobox foreground
        # to white for {readonly focus}, which on this white field made
        # the chosen quantity invisible once the picker had focus (i.e.
        # right after picking from it) until focus moved elsewhere.
        style.map(
            "PlotY.TCombobox",
            fieldbackground=[("readonly", "#FFFFFF")],
            foreground=[("readonly", self.CLR_TEXT_DARK)],
            selectbackground=[("readonly", "#FFFFFF")],
            selectforeground=[("readonly", self.CLR_TEXT_DARK)],
        )
        style.configure(
            "TLabelframe",
            background=self.CLR_BG_DARK,
            bordercolor=self.CLR_HEADER,
            borderwidth=1,
        )
        style.configure(
            "TLabelframe.Label",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD,
            font=self.FONT_TITLE,
        )

        style.configure(
            "TButton",
            font=self.FONT_BASE,
            padding=(10, 9),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor="none",
        )
        style.map(
            "TButton",
            background=[
                ("active", self.CLR_ACCENT_GOLD),
                ("hover", self.CLR_ACCENT_GOLD),
            ],
            foreground=[
                ("active", self.CLR_TEXT_DARK),
                ("hover", self.CLR_TEXT_DARK),
            ],
        )
        style.configure(
            "Start.TButton",
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK,
        )
        style.configure(
            "Stop.TButton",
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT,
        )
        style.configure(
            "green.Horizontal.TProgressbar",
            background=self.CLR_ACCENT_GREEN,
        )

        mpl.rcParams.update(
            {
                "font.family": "Segoe UI",
                "font.size": self.FONT_SIZE_BASE,
                "axes.titlesize": self.FONT_SIZE_BASE + 2,
                "axes.labelsize": self.FONT_SIZE_BASE,
                "figure.facecolor": self.CLR_GRAPH_BG,
            }
        )

        # Prevent mousewheel scroll bleed from accidentally changing dropdown/spinbox values
        for _cls in ("TCombobox", "TSpinbox"):
            for _seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.root.unbind_class(_cls, _seq)

    def create_widgets(self):
        font_title_italic = (
            "Segoe UI",
            self.FONT_SIZE_BASE + 2,
            "bold",
            "italic",
        )
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side="top", fill="x")

        Label(
            header_frame,
            text="Keysight E4980A: Frequency Scan (R-X)",
            bg=self.CLR_HEADER,
            fg=self.CLR_FG_LIGHT,
            font=font_title_italic,
        ).pack(side="left", padx=20, pady=10)

        # --- Utility Launch Buttons ---
        ttk.Button(
            header_frame,
            text="📈",
            command=launch_plotter_utility,
            width=3,
        ).pack(side="right", padx=10, pady=5)
        ttk.Button(
            header_frame,
            text="📟",
            command=launch_gpib_scanner,
            width=3,
        ).pack(side="right", padx=(0, 5), pady=5)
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
            command=lambda: launch_visa_scanner(needed=('Keysight E4980A',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        self.main_pane = ttk.PanedWindow(self.root, orient="horizontal")
        self.main_pane.pack(fill="both", expand=True, padx=10, pady=10)

        # FIX: pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)

        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)

        canvas = Canvas(
            left_panel_container,
            bg=self.CLR_BG_DARK,
            highlightthickness=0,
        )
        scrollbar = ttk.Scrollbar(
            left_panel_container,
            orient="vertical",
            command=canvas.yview,
        )
        scrollable_frame = ttk.Frame(canvas)
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )

        window_id = canvas.create_window(
            (0, 0), window=scrollable_frame, anchor="nw"
        )
        canvas.configure(yscrollcommand=scrollbar.set)

        # Keep the inner frame exactly as wide as the canvas viewport, so
        # widgets are never clipped on the right edge (they reflow instead),
        # and remember the frame so the sash logic can measure its true width.
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width),
        )
        self.left_scrollable_frame = scrollable_frame

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        info_frame = self.create_info_frame(scrollable_frame)
        info_frame.pack(fill="x", expand=True, padx=10, pady=5)

        input_frame = self.create_input_frame(scrollable_frame)
        input_frame.pack(fill="x", expand=True, padx=10, pady=5)

        console_frame = self.create_console_frame(scrollable_frame)
        console_frame.pack(fill="both", expand=True, padx=10, pady=5)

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

    def create_info_frame(self, parent):
        frame = ttk.LabelFrame(parent, text="Information")
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(
            frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0,
        )
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=(15, 10), pady=10)

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH).resize(
                    (self.LOGO_SIZE, self.LOGO_SIZE),
                    RESAMPLE_FILTER,
                )
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    image=self.logo_image,
                )
            except Exception:
                pass

        institute_font = ("Segoe UI", self.FONT_SIZE_BASE + 2, "bold")
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_BG_DARK,
        ).grid(row=0, column=1, padx=10, pady=(10, 0), sticky="sw")
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_BG_DARK,
        ).grid(row=1, column=1, padx=10, sticky="nw")

        return frame

    def create_input_frame(self, parent):
        frame = ttk.LabelFrame(parent, text="Experiment Parameters")
        for i in range(2):
            frame.grid_columnconfigure(i, weight=1)

        self.entries = {}
        pady = (2, 5)
        padx = 10

        # Row 0-1: Sample Name
        self._add_entry(
            frame,
            "Sample Name",
            "sample_name",
            0,
            0,
            colspan=2,
            default="Sample_FreqScan",
        )
        # Row 2-3: AC Bias | DC Bias
        self._add_entry(
            frame, "AC Bias Voltage (V)", "ac_bias", 2, 0, default="1.0"
        )
        self._add_entry(
            frame, "DC Bias Voltage (V)", "dc_bias", 2, 1, default="0.0"
        )
        # Row 4-5: Delay | Aperture
        self._add_entry(
            frame, "Delay per step (s)", "delay", 4, 0, default="0.2"
        )

        Label(
            frame, text="Aperture (:APER):", font=self.FONT_BASE
        ).grid(row=4, column=1, padx=padx, pady=pady, sticky="w")
        self.aper_combobox = ttk.Combobox(
            frame,
            font=self.FONT_BASE,
            state="readonly",
            values=["SHOR", "MED", "LONG"],
        )
        self.aper_combobox.set("MED")
        self.aper_combobox.grid(
            row=5, column=1, padx=padx, pady=(0, 10), sticky="ew"
        )

        # Row 6: ALC checkbox
        self.var_alc = tk.BooleanVar(value=True)
        self.var_corr = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            frame,
            text="Enable Auto Level Control (ALC)",
            variable=self.var_alc,
        ).grid(row=6, column=0, columnspan=2, padx=padx, pady=2, sticky="w")

        # Row 7: Corrections checkbox
        ttk.Checkbutton(
            frame,
            text="Enable Open/Short Corrections",
            variable=self.var_corr,
        ).grid(row=7, column=0, columnspan=2, padx=padx, pady=2, sticky="w")

        # Row 8: Cable Length selector
        Label(
            frame, text="Cable Length (m):", font=self.FONT_BASE
        ).grid(row=8, column=0, padx=padx, pady=pady, sticky="w")
        self.cable_len_combobox = ttk.Combobox(
            frame,
            font=self.FONT_BASE,
            state="readonly",
            values=["0", "1", "2", "4"],
        )
        self.cable_len_combobox.set("1")  # default 1 m to match legacy panel
        self.cable_len_combobox.grid(
            row=8, column=1, padx=padx, pady=pady, sticky="ew"
        )

        # Row 9-10: LCR Meter VISA
        Label(
            frame, text="LCR Meter VISA:", font=self.FONT_BASE
        ).grid(
            row=9, column=0, columnspan=2, padx=padx, pady=(10, 2), sticky="w"
        )
        self.lcr_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state="readonly"
        )
        self.lcr_combobox.grid(
            row=10, column=0, columnspan=2, padx=padx, pady=(0, 10), sticky="ew"
        )

        # Row 11: Scan + Browse buttons
        # MUST be assigned to self.scan_button to disable during sweeps
        self.scan_button = ttk.Button(
            frame, text="Scan Instruments", command=self._scan_for_visa
        )
        self.scan_button.grid(row=11, column=0, padx=padx, pady=5, sticky="ew")
        
        ttk.Button(
            frame,
            text="Browse Save Loc...",
            command=self._browse_file_location,
        ).grid(row=11, column=1, padx=padx, pady=5, sticky="ew")

        # Row 12: Advanced Options (sweep density) + current sweep summary.
        # wraplength keeps the summary from widening the left panel.
        self.advanced_button = ttk.Button(
            frame,
            text="Advanced Options...",
            command=self._open_advanced_options,
        )
        self.advanced_button.grid(
            row=12, column=0, padx=padx, pady=5, sticky="ew"
        )
        self.lbl_freq_summary = ttk.Label(
            frame,
            text=self._freq_summary_text(),
            font=("Segoe UI", self.FONT_SIZE_BASE - 1),
            wraplength=210,
            justify="left",
        )
        self.lbl_freq_summary.grid(
            row=12, column=1, padx=padx, pady=5, sticky="w"
        )

        # Row 13: Start + Stop buttons
        self.start_button = ttk.Button(
            frame,
            text="Start Sweep",
            command=self.start_sweep,
            style="Start.TButton",
        )
        self.start_button.grid(
            row=13, column=0, padx=(padx, 5), pady=15, sticky="ew"
        )

        self.stop_button = ttk.Button(
            frame,
            text="Stop",
            command=self.stop_sweep,
            style="Stop.TButton",
            state="disabled",
        )
        self.stop_button.grid(
            row=13, column=1, padx=(5, padx), pady=15, sticky="ew"
        )

        # Row 14: Current frequency label
        self.lbl_current_freq = ttk.Label(
            frame,
            text="Measuring: -- Hz",
            font=("Segoe UI", 12, "bold"),
            foreground=self.CLR_ACCENT_RED,
        )
        self.lbl_current_freq.grid(
            row=14, column=0, columnspan=2, pady=5
        )

        # Row 15: Progress bar
        self.progress_bar = ttk.Progressbar(
            frame,
            orient="horizontal",
            mode="determinate",
            style="green.Horizontal.TProgressbar",
        )
        self.progress_bar.grid(
            row=15,
            column=0,
            columnspan=2,
            padx=padx,
            pady=(5, 10),
            sticky="ew",
        )

        return frame

    def create_console_frame(self, parent):
        frame = LabelFrame(
            parent,
            text="Console Output",
            relief="groove",
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE,
        )
        self.console_widget = scrolledtext.ScrolledText(
            frame,
            state="disabled",
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap="word",
            bd=0,
            height=8,
        )
        self.console_widget.pack(pady=5, padx=5, fill="both", expand=True)
        self.log(
            "Frequency Scan Initialized. Sweep: "
            + format_sweep_summary(self.freq_config, self.sweep_frequencies)
        )
        return frame

    def create_graph_frame(self, parent):
        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG)

        self.ax_cp = self.figure.add_subplot(2, 1, 1)
        self.line_cp, = self.ax_cp.plot(
            [], [], color="#C00000", marker="o", markersize=3, linestyle="-"
        )
        self.ax_cp.set_ylabel(self._column_label(self.top_y_var.get()))
        self.ax_cp.set_xscale("log")
        self.ax_cp.grid(True, linestyle="--", alpha=0.7)

        self.ax_g = self.figure.add_subplot(2, 1, 2)
        self.line_g, = self.ax_g.plot(
            [], [], color="#2A6B3A", marker="s", markersize=3, linestyle="-"
        )
        self.ax_g.set_xlabel("Frequency (Hz)",
                             fontsize=self.FONT_SIZE_BASE + 3,
                             fontweight="bold")
        self.ax_g.set_ylabel(self._column_label(self.bottom_y_var.get()))
        self.ax_g.set_xscale("log")
        self.ax_g.grid(True, linestyle="--", alpha=0.7)

        # Prominent frequency axis: engineering tick labels (100, 1k,
        # 10k, 100k, 1M) on BOTH subplots, no minor tick labels, and
        # strong solid vertical decade gridlines (y-grid stays dashed).
        for ax in (self.ax_cp, self.ax_g):
            ax.xaxis.set_major_formatter(EngFormatter(sep=""))
            ax.xaxis.set_minor_formatter(NullFormatter())
            ax.tick_params(axis="x", which="major",
                           labelsize=self.FONT_SIZE_BASE + 1)
            ax.grid(True, which="major", axis="x",
                    linestyle="-", linewidth=1.0, alpha=0.8)

        self.figure.subplots_adjust(
            left=0.08, right=0.98, top=0.98, bottom=0.09, hspace=0.24
        )

        # Plot control bar: row 1 = Y scale mode, row 2 = which column
        # each subplot shows. Styled with PlotBar.* (matching CLR_GRAPH_BG)
        # and packed fill="x" so there is no abrupt colour edge on the right.
        scale_bar = ttk.Frame(parent, style="PlotBar.TFrame")
        scale_bar.pack(fill="x", padx=12, pady=(8, 4))
        mode_row = ttk.Frame(scale_bar, style="PlotBar.TFrame")
        mode_row.pack(anchor="w")
        ttk.Label(
            mode_row, text="Y scale:", style="PlotBar.TLabel"
        ).pack(side="left")
        for text, val in (("Auto", "auto"), ("Log", "log"),
                          ("Linear", "linear")):
            ttk.Radiobutton(mode_row, text=text, value=val,
                            variable=self.y_scale_var,
                            command=self._on_y_scale_change,
                            style="PlotBar.TRadiobutton").pack(
                side="left", padx=(8, 0))

        # Column selectors. They show the plain-language axis label;
        # top_y_var/bottom_y_var hold the DATA_HEADER name. Always
        # enabled (before, during and after a sweep). postoffset widens
        # only the drop-down list so the longest labels are not cut.
        ttk.Style().configure("PlotY.TCombobox", postoffset=(0, 0, 130, 0))
        labels = [PLOT_COLUMN_LABELS[name] for name in PLOT_MENU_ORDER]
        column_row = ttk.Frame(scale_bar, style="PlotBar.TFrame")
        column_row.pack(anchor="w", pady=(4, 0))
        self._y_combos = {}
        for text, var, axis_key, pad in (
                ("Top Y:", self.top_y_var, "cp", (0, 0)),
                ("Bottom Y:", self.bottom_y_var, "g", (16, 0))):
            ttk.Label(
                column_row, text=text, style="PlotBar.TLabel"
            ).pack(side="left", padx=pad)
            combo = ttk.Combobox(column_row, values=labels,
                                 state="readonly", width=24,
                                 height=len(labels), style="PlotY.TCombobox")
            combo.set(self._column_label(var.get()))
            combo.pack(side="left", padx=(6, 0))
            combo.bind("<<ComboboxSelected>>", self._on_y_column_change)
            self._y_combos[combo] = (var, axis_key)

        self.canvas = FigureCanvasTkAgg(self.figure, parent)
        self.canvas.get_tk_widget().pack(
            fill=tk.BOTH, expand=True, padx=0, pady=0
        )

    @staticmethod
    def _column_label(name):
        """Y-axis label for a column name (falls back to the name)."""
        return PLOT_COLUMN_LABELS.get(name, name)

    def _selected_column(self, var, default):
        """Column name held by var, or default if it is not a known one."""
        name = var.get()
        return name if name in PLOT_COLUMN_INDEX else default

    def _on_y_scale_change(self):
        """Re-snap axes from scratch when the Y-scale mode changes."""
        self._decade_ylims.clear()
        self._update_sweep_plot()

    def _on_y_column_change(self, event=None):
        """A Top Y / Bottom Y selector changed: store the chosen column
        name, drop the stale decade limits of that axis and redraw.
        Works with or without acquired data, and mid-sweep (plot only;
        the data file always gets all 18 columns)."""
        combos = getattr(self, "_y_combos", {})
        widget = getattr(event, "widget", None)
        if widget in combos:
            try:
                widget.selection_clear()  # drop the text highlight
            except (AttributeError, tk.TclError):
                pass
            var, axis_key = combos[widget]
            name = PLOT_COLUMN_BY_LABEL.get(widget.get())
            if name is not None:
                var.set(name)
            self._decade_ylims.pop(axis_key, None)
        else:
            self._decade_ylims.clear()
        self._update_sweep_plot()

    def _apply_y_scale(self, ax, values, key):
        """Adaptive Y-scale driven by self.y_scale_var ('auto'|'log'|'linear').

        log:    LabVIEW-style decade autoscale — snap y-limits to
                [10^floor(log10(min_pos)), 10^ceil(log10(max_pos))],
                expand only (cached in self._decade_ylims[key]) so the
                scale never jitters per point.
        linear: plain relim/autoscale_view.
        auto:   log only when EVERY finite value is > 0 and the data
                spans >= 1 decade, else linear, so narrow-span data is
                not squashed onto a single decade band and negative or
                zero points (B, chi, theta, ...) never vanish off a log
                axis. Data only accumulates during a sweep, so the span
                is monotone; auto can only leave log mid-sweep if a
                non-positive point arrives.
        NaN/inf points are ignored. Falls back to linear whenever there
        is no positive finite data. Returns True when log was applied."""
        mode = self.y_scale_var.get()
        finite = _finite_values(values)
        pos = [v for v in finite if v > 0]
        use_log = bool(pos) and mode != 'linear'
        if use_log and mode == 'auto':
            span = math.log10(max(pos)) - math.log10(min(pos))
            use_log = (len(pos) == len(finite)  # all strictly positive
                       and span >= 1.0)         # >= one full decade
        if not use_log:
            ax.set_yscale('linear')
            ax.relim()
            ax.set_autoscaley_on(True)  # set_ylim in log mode disables it
            ax.autoscale_view(scaley=True)
            self._decade_ylims.pop(key, None)
            return False
        lo = 10.0 ** math.floor(math.log10(min(pos)))
        hi = 10.0 ** math.ceil(math.log10(max(pos)))
        # log10 rounding (e.g. 9.999999999999999e-11 -> -10.0) can snap
        # a decade edge just inside the data; step out one decade.
        if lo > min(pos):
            lo /= 10.0
        if hi < max(pos):
            hi *= 10.0
        if hi <= lo:
            hi = lo * 10.0
        cur = self._decade_ylims.get(key)
        if cur is not None:
            lo, hi = min(lo, cur[0]), max(hi, cur[1])  # expand only
        if cur != (lo, hi):
            self._decade_ylims[key] = (lo, hi)
            ax.set_ylim(lo, hi)
            ax.set_yscale('log')
        return True

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state="normal")
        self.console_widget.insert("end", f"[{timestamp}] {message}\n")
        self.console_widget.see("end")
        self.console_widget.config(state="disabled")

    def _add_entry(
        self, parent, text, dict_key, r, c, colspan=1, default=""
    ):
        Label(
            parent, text=f"{text}:", font=self.FONT_BASE
        ).grid(row=r, column=c, padx=10, pady=(2, 0), sticky="w")
        entry = Entry(parent, font=self.FONT_BASE)
        entry.grid(
            row=r + 1,
            column=c,
            columnspan=colspan,
            padx=10,
            pady=(0, 10),
            sticky="ew",
        )
        entry.insert(0, default)
        self.entries[dict_key] = entry

    def calculate_impedance_parameters(self, f, R, X):
        """Calculates all 18 parameters from measured R (series resistance)
        and X (reactance).

        Complex impedance:  Z = R + jX
        Complex admittance: Y = 1/Z = (R - jX) / |Z|^2
                           G = Re(Y) = R / |Z|^2
                           B = Im(Y) = -X / |Z|^2

        NOTE: Complex capacitance C* = C' - jC''. Loss terms use the
        model matching each capacitance: Cp'' = G/omega (parallel model)
        and Cs'' = D*Cs (series model), matching the legacy LabVIEW
        program (verified against its reference data files).

        Returns list of 18 values in DATA_HEADER column order:
            Q, D, G, B, Cp, Lp, Cs, Ls, |Z|, theta(rad), chi, Rs,
            theta(deg), Rp, 1/|Z|, omega, Cp'', Cs''
        """
        omega = 2 * np.pi * f

        # Avoid division by zero
        omega_safe = omega if omega != 0 else 1e-20

        if (not math.isfinite(R) or not math.isfinite(X)
                or abs(R) >= E4980A_OVERLOAD_THRESHOLD
                or abs(X) >= E4980A_OVERLOAD_THRESHOLD):
            nan = float("nan")
            return [
                nan, nan, nan, nan, nan, nan, nan, nan, nan, nan,
                X, R, nan, nan, nan, omega, nan, nan,
            ]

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
            Z_mag = np.sqrt(R ** 2 + X ** 2)
            Z_mag_safe = Z_mag if Z_mag != 0 else 1e-20
            Z_mag_sq = Z_mag_safe ** 2

            # Admittance components
            G = R / Z_mag_sq   # conductance (real part of Y)
            B = -X / Z_mag_sq  # susceptance (imaginary part of Y)

        G_safe = G if G != 0 else 1e-20
        B_safe = B if B != 0 else 1e-20
        X_safe = X if X != 0 else 1e-20

        # Derived parameters
        Rp = 1.0 / G_safe
        Cp = B / omega_safe
        Cs = -1.0 / (omega_safe * X_safe)
        Ls = X / omega_safe
        Lp = -1.0 / (omega_safe * B_safe)

        # ------------------------------------------------------------------
        # LEGACY COMPATIBILITY:
        # The older LabVIEW program reports inductances (Ls and Lp) as
        # absolute (positive) magnitudes only, regardless of whether the
        # DUT is inductive (+X) or capacitive (-X). To keep this Python
        # implementation drop-in compatible with that legacy data format
        # (so downstream plotting/analysis tools can consume both files
        # interchangeably), we force Ls and Lp to be non-negative here.
        # NOTE: This discards the sign information. If signed inductance
        # is ever needed, derive it back from X (Ls_signed = X/omega).
        # ------------------------------------------------------------------
        Ls = abs(Ls)
        Lp = abs(Lp)

        D = G_safe / B_safe  # dissipation factor
        D_safe = D if D != 0 else 1e-20
        Q = 1.0 / D_safe

        theta_rad = math.atan2(X, R)
        theta_deg = math.degrees(theta_rad)

        chi = X       # reactance
        Rs = R        # series resistance (directly measured)

        Y_mag = 1.0 / Z_mag_safe  # |Y| = 1/|Z|

        # Complex capacitance C* = C' - jC''
        Cp_double_prime = G / omega_safe
        Cs_double_prime = D * Cs  # series-model loss (legacy LabVIEW convention)

        return [
            Q,                  # 0
            D,                  # 1
            G,                  # 2
            B,                  # 3
            Cp,                 # 4
            Lp,                 # 5   (absolute value — legacy convention)
            Cs,                 # 6
            Ls,                 # 7   (absolute value — legacy convention)
            Z_mag,              # 8
            theta_rad,          # 9
            chi,                # 10
            Rs,                 # 11
            theta_deg,          # 12
            Rp,                 # 13
            Y_mag,              # 14
            omega,              # 15
            Cp_double_prime,    # 16
            Cs_double_prime,    # 17
        ]

    def start_sweep(self):
        if (getattr(self, "is_running", False)
                or getattr(self, "_stopping", False)
                or (getattr(self, "worker_thread", None) is not None
                    and self.worker_thread.is_alive())):
            self.log("Sweep is already active or stopping.")
            return
        self._finish_rows()              # rows of the last sweep, if any still wait
        self._close_after_stop = False
        try:
            # Extract VISA address from combobox (format: "address  ->  IDN")
            visa_val = self.lcr_combobox.get()
            if "  ->  " in visa_val:
                visa_addr = visa_val.split("  ->  ")[0].strip()
            else:
                visa_addr = visa_val.strip()

            params = {
                "sample_name": self.entries["sample_name"].get(),
                "ac_bias": float(self.entries["ac_bias"].get()),
                "dc_bias": float(self.entries["dc_bias"].get()),
                "delay": float(self.entries["delay"].get()),
                "aper": self.aper_combobox.get(),
                "alc_enabled": self.var_alc.get(),
                "corr_enabled": self.var_corr.get(),
                "cable_len": self.cable_len_combobox.get(),
                "lcr_visa": visa_addr,
            }
            if not all(
                [
                    params["sample_name"],
                    params["lcr_visa"],
                    self.file_location_path,
                ]
            ):
                raise ValueError(
                    "Sample Name, VISA address, and Save Location"
                    " are required."
                )
            for k in ("ac_bias", "dc_bias", "delay"):
                if not math.isfinite(params[k]):
                    raise ValueError(f"Parameter '{k}' must be a finite number.")
            if params["ac_bias"] <= 0:
                raise ValueError("AC Bias must be positive.")
            if params["delay"] < 0:
                raise ValueError("Delay must be >= 0 s.")

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_name = (
                f"{params['sample_name']}_{timestamp}_FreqScan.txt"
            )
            self.data_filepath = os.path.join(
                self.file_location_path, file_name
            )

            # Immutable snapshot: the worker iterates this, so nothing the
            # user changes afterwards can alter a sweep in progress.
            sweep_freqs = tuple(self.sweep_frequencies)
            if not sweep_freqs:
                raise ValueError("The frequency list is empty.")
            sweep_summary = format_sweep_summary(
                getattr(self, "freq_config", DEFAULT_FREQ_CONFIG),
                sweep_freqs,
            )

            self.backend.initialize_instrument(params)

            try:
                with open(self.data_filepath, "w", encoding="utf-8") as f:
                    f.write(
                        f"# Sample: {params['sample_name']} | "
                        f"AC: {params['ac_bias']}V | "
                        f"DC: {params['dc_bias']}V | "
                        f"APER: {params['aper']}\n"
                    )
                    f.write(
                        f"# ALC: {params['alc_enabled']} | "
                        f"Corrections: {params['corr_enabled']} | "
                        f"Cable: {params['cable_len']} m | "
                        f"Func: RX\n"
                    )
                    f.write(f"# Sweep: {sweep_summary}\n")
                    f.write(self.DATA_HEADER + "\n")
                    f.flush()
                    os.fsync(f.fileno())

                self.status_filepath = (
                    os.path.splitext(self.data_filepath)[0] + "_StatusFlags.txt"
                )
                with open(self.status_filepath, "w", encoding="utf-8") as sf:
                    sf.write(
                        "Frequency(Hz)\tR(Ohm)\tX(Ohm)\t"
                        "E4980A_Status\tOverload_Flag\n"
                    )
                    sf.flush()
                    os.fsync(sf.fileno())

                self.log(
                    f"Output file created: "
                    f"{os.path.basename(self.data_filepath)}"
                )

                if params["corr_enabled"]:
                    self.log(
                        f"WARNING: Ensure physical Open/Short calibration was"
                        f" performed with {params['cable_len']} m cable before"
                        f" enabling corrections!"
                    )

                self.is_running = True
                self.start_button.config(state="disabled")
                self.stop_button.config(state="normal")
                self.scan_button.config(state="disabled") # Disable scan during sweep
                # Sweep density is locked while running.
                self._close_advanced_options()
                advanced = getattr(self, "advanced_button", None)
                if advanced is not None:
                    advanced.config(state="disabled")
                self._active_sweep_frequencies = sweep_freqs

                # clear() in place keeps the legacy alias keys bound to
                # the per-column lists. Top/Bottom Y choices are kept.
                for key in self.data_storage:
                    self.data_storage[key].clear()

                self.line_cp.set_data([], [])
                self.line_g.set_data([], [])
                self._decade_ylims.clear()  # fresh dataset re-snaps decades
                self.canvas.draw_idle()

                self.sweep_index = 0
                self.progress_bar["value"] = 0
                self.progress_bar["maximum"] = len(sweep_freqs)

                self.log(
                    f"Starting Frequency sweep (R-X mode)... "
                    f"Sweep: {sweep_summary}"
                )
                
                # Read delay from Tk in the main thread before starting worker
                self.sweep_delay = float(self.entries["delay"].get())
                
                # Drain any leftover items from a previous stopped sweep
                dq = getattr(self, "data_queue", None)
                if dq is not None:
                    while not dq.empty():
                        try:
                            dq.get_nowait()
                        except queue.Empty:
                            break

                # Start worker thread
                self.stop_event.clear()
                self.worker_thread = threading.Thread(
                    target=self._sweep_loop, daemon=True
                )
                self.worker_thread.start()
                
                # Start polling the queue
                self.root.after(100, self._poll_queue)

            except Exception as sweep_err:
                self.backend.close_instrument()
                raise sweep_err

        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            if (getattr(self.backend, "bias_uncertain", False) is True
                    and self.backend.close_instrument() is False):
                self._warn_bias_not_off()
            messagebox.showerror(
                "Initialization Error",
                f"Could not start sweep.\n\n{e}",
            )

    def stop_sweep(self, reason=""):
        """Signal the worker to stop, then finish cleanup asynchronously.

        The instrument is closed only after the worker thread has exited
        (non-blocking root.after() poll), so the worker never touches a
        closed VISA handle and the GUI never freezes while a slow VISA
        read drains.
        """
        if self._stopping or not self.is_running:
            return
        self._stopping = True
        self.is_running = False
        self.stop_event.set()  # Signal worker thread to stop
        self.lbl_current_freq.config(text="Measuring: STOPPING…")
        self.stop_button.config(state="disabled")

        if reason:
            self.log(f"Sweep stopped: {reason}")
        else:
            self.log("Sweep stopped by user.")
        self.log("Waiting for worker thread to finish...")

        self._stop_requested_at = time.time()
        self._stop_next_notice = self._stop_requested_at + 15.0
        self._poll_worker_stopped(reason)

    def _poll_worker_stopped(self, reason):
        """Wait (without blocking Tk) for the worker to exit. Never close
        the VISA handle on the Tk thread while the worker is still alive."""
        t = self.worker_thread
        if t is not None and t.is_alive():
            now = time.time()
            if now >= getattr(self, "_stop_next_notice", 0.0):
                self._stop_next_notice = now + 15.0
                elapsed = now - getattr(self, "_stop_requested_at", now)
                self.log(
                    f"Still waiting for worker to exit before closing "
                    f"instrument ({elapsed:.0f} s)..."
                )
            self.root.after(200, lambda: self._poll_worker_stopped(reason))
            return
        self._finalize_stop(reason)

    def _finalize_stop(self, reason):
        self._log_what_is_queued()
        bias_doubt = False
        try:
            bias_doubt = self.backend.close_instrument() is False
        except Exception as e:
            self.log(f"WARNING: error closing instrument: {e}")
        rows_saved = self._finish_rows()

        self.lbl_current_freq.config(text="Measuring: STOPPED")
        self.start_button.config(state="normal")
        self.scan_button.config(state="normal")  # Re-enable scan
        advanced = getattr(self, "advanced_button", None)
        if advanced is not None:
            advanced.config(state="normal")
        self._stopping = False

        if bias_doubt:
            self._warn_bias_not_off()
        if self._close_after_stop:
            self._close_window()
            return
        if not rows_saved:
            messagebox.showwarning(
                "Rows not saved",
                "The last rows of this sweep could not be written (disk full or "
                "folder gone?). They are kept in memory: free the disk, then press "
                "Start or close the window.")

        if not reason:
            messagebox.showinfo(
                "Info",
                "Sweep stopped and instrument disconnected.",
            )

    def _warn_bias_not_off(self):
        self.log("CRITICAL: the DC bias was NOT confirmed off. "
                 "Check the E4980A before touching the sample.")
        messagebox.showwarning(        # the log is gone once the window closes
            "DC bias",
            "The DC bias was NOT confirmed off (no answer from the E4980A).\n\n"
            "Check the meter before touching the sample.",
        )

    def _log_what_is_queued(self):
        """The queue is not read any more after Stop: its last messages about
        lost readings still go to the log."""
        data_queue = getattr(self, "data_queue", None)
        while data_queue is not None and not data_queue.empty():
            item = data_queue.get_nowait()
            if item[0] == "LOG":
                self.log(item[1])

    # Waits between tries when the meter does not answer; the last one repeats.
    RETRY_WAITS_S = (1, 2, 5, 10, 30, 60)

    def _measure_until_ok(self, freq):
        """One point. A lost link or a damaged reply does not end the sweep:
        the meter is set up again and the same frequency is measured again,
        until Stop. -> (R, X, status), or None on Stop."""
        def log(text):
            self.data_queue.put(("LOG", text, None, None, None))

        try:
            return self.backend.perform_measurement(freq, self.sweep_delay)
        except Exception as e:
            log(f"WARNING: no reading at {freq:g} Hz ({e}). Trying again until Stop.")
        tries = 0
        while not self.stop_event.wait(
                self.RETRY_WAITS_S[min(tries, len(self.RETRY_WAITS_S) - 1)]):
            tries += 1
            try:
                self.backend.reconnect()
                if self.stop_event.is_set():
                    break
                result = self.backend.perform_measurement(freq, self.sweep_delay)
            except Exception as e:
                log(f"WARNING: try {tries} at {freq:g} Hz failed: {e}")
                continue
            log(f"E4980A is back and set up again; the sweep goes on at {freq:g} Hz.")
            return result
        return None

    def _sweep_loop(self):
        """Worker thread: performs measurements and puts data in queue."""
        freqs = getattr(self, "_active_sweep_frequencies", None)
        if freqs is None:
            freqs = tuple(self.sweep_frequencies)
        try:
            for i, target_f in enumerate(freqs):
                if self.stop_event.is_set():
                    break
                
                # Use the delay captured from the main thread
                result = self._measure_until_ok(target_f)
                if result is None:
                    break                        # Stop
                R, X, status = result
                self.data_queue.put((target_f, R, X, status, i))
                
            # Signal completion
            if not self.stop_event.is_set():
                self.data_queue.put(("DONE", None, None, None, None))
                
        except Exception as e:
            # Traceback must be captured HERE (worker thread) — the main
            # thread's format_exc() would just print "NoneType: None".
            self.data_queue.put(
                ("ERROR", e, traceback.format_exc(), None, None))

    def _poll_queue(self):
        """Main thread: processes data from the worker thread."""
        try:
            while not self.data_queue.empty():
                item = self.data_queue.get_nowait()
                f, R, X, status, idx = item
                
                if f == "DONE":
                    self._handle_sweep_completion()
                    return
                elif f == "LOG":
                    self.log(R)
                elif f == "ERROR":
                    self._handle_sweep_error(R, X)
                    return
                else:
                    self.sweep_index = idx
                    self.lbl_current_freq.config(
                        text=f"Measuring: {format_freq_readout(f)}"
                    )
                    try:
                        self._process_sweep_point(f, R, X, status)
                        self._update_sweep_plot()
                    except Exception:
                        # One bad point must not stop the pump: the end of
                        # the sweep switches the bias off.
                        self.log(f"GUI ERROR (sweep goes on): {traceback.format_exc()}")
        except queue.Empty:
            pass
            
        if self.is_running:
            self.root.after(100, self._poll_queue)

    def _scan_for_visa(self):
        """Identity-aware instrument scan.

        Queries *IDN? on every discovered VISA resource, auto-selects the
        one reporting 'E4980', and displays 'address  ->  IDN' in the
        combobox so the user can see what each device is.
        """
        if not PYVISA_AVAILABLE or self.backend.rm is None:
            self.log("ERROR: PyVISA/VISA manager unavailable.")
            return

        self.log("Scanning for VISA instruments (querying *IDN?)...")
        rm = self.backend.rm
        found = []
        e4980_label = None

        try:
            for res in rm.list_resources():
                idn = "Unknown / no response"
                try:
                    with rm.open_resource(res) as dev:
                        dev.timeout = 2000
                        dev.read_termination = "\n"
                        dev.write_termination = "\n"
                        idn = dev.query("*IDN?").strip()
                except Exception:
                    pass  # busy / non-SCPI / timeout — skip silently

                label = f"{res}  ->  {idn}"
                found.append(label)
                if "E4980" in idn and e4980_label is None:
                    e4980_label = label
                self.log(f"  {label}")

            self.lcr_combobox["values"] = found

            if e4980_label:
                self.lcr_combobox.set(e4980_label)
                self.log("E4980A auto-selected.")
            elif found:
                self.lcr_combobox.set("")
                self.log(
                    "WARNING: No E4980A found; please select the E4980A manually."
                )
            else:
                self.log("No VISA instruments found.")

        except Exception as e:
            self.log(f"ERROR during scan: {e}")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    # ------------------------------------------------------------------
    # Advanced Options: frequency sweep density
    # ------------------------------------------------------------------

    def _freq_summary_text(self):
        return "Sweep: " + format_sweep_summary(
            getattr(self, "freq_config", DEFAULT_FREQ_CONFIG),
            self.sweep_frequencies,
        )

    def apply_freq_config(self, config):
        """Validate config, then make it the sweep used by the next Start.
        Raises ValueError (bad input) or RuntimeError (sweep running)
        and leaves the current sweep untouched in both cases."""
        if self.is_running or getattr(self, "_stopping", False):
            raise RuntimeError(
                "The sweep cannot be changed while a sweep is running.")
        cfg = dict(DEFAULT_FREQ_CONFIG, **(config or {}))
        freqs = build_from_config(cfg)  # raises ValueError
        self.freq_config = cfg
        self.sweep_frequencies = freqs
        label = getattr(self, "lbl_freq_summary", None)
        if label is not None:
            label.config(text=self._freq_summary_text())
        self.log("Frequency sweep updated: "
                 + format_sweep_summary(cfg, freqs))
        return freqs

    @staticmethod
    def _advanced_preview_text(freqs):
        n = len(freqs)
        if n <= 6:
            sample = ", ".join(format_hz(f) for f in freqs)
        else:
            head = ", ".join(format_hz(f) for f in freqs[:4])
            tail = ", ".join(format_hz(f) for f in freqs[-2:])
            sample = f"{head} ... {tail}"
        span = (format_hz(freqs[0]) if n == 1
                else f"{format_hz(freqs[0])} - {format_hz(freqs[-1])}")
        return (f"Points: {n}\n"
                f"Span:   {span}\n"
                f"Values: {sample}")

    def _open_advanced_options(self):
        """Open (or bring forward) the Advanced Options dialog."""
        win = getattr(self, "_advanced_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.deiconify()
                    win.lift()
                    win.focus_set()
                    return win
            except tk.TclError:
                pass
            self._advanced_win = None
        if self.is_running or getattr(self, "_stopping", False):
            self.log("Advanced Options are locked while a sweep is running.")
            return None

        bg, fg = self.CLR_BG_DARK, self.CLR_FG_LIGHT
        win = tk.Toplevel(self.root)
        win.title("Advanced Options - Frequency Sweep")
        win.configure(bg=bg)
        win.transient(self.root)
        win.resizable(False, False)
        self._advanced_win = win

        cfg = dict(DEFAULT_FREQ_CONFIG, **getattr(self, "freq_config", {}))

        def num_text(v):
            v = float(v)
            return str(int(v)) if v.is_integer() else f"{v:.12g}"

        self._adv_vars = {
            "mode": tk.StringVar(win, value=cfg["mode"]),
            "start_hz": tk.StringVar(win, value=num_text(cfg["start_hz"])),
            "stop_hz": tk.StringVar(win, value=num_text(cfg["stop_hz"])),
            "points_per_decade": tk.StringVar(
                win, value=str(cfg["points_per_decade"])),
            "total_points": tk.StringVar(
                win, value=str(cfg["total_points"])),
        }

        Label(win, text="Frequency Sweep Density", bg=bg,
              fg=self.CLR_ACCENT_GOLD, font=self.FONT_TITLE).pack(
            anchor="w", padx=15, pady=(12, 4))

        mode_frame = LabelFrame(win, text="Point spacing", bg=bg, fg=fg,
                                font=self.FONT_BASE, relief="groove")
        mode_frame.pack(fill="x", padx=15, pady=5)
        for mode, text in FREQ_MODES.items():
            tk.Radiobutton(
                mode_frame, text=text, value=mode,
                variable=self._adv_vars["mode"], bg=bg, fg=fg,
                activebackground=self.CLR_HEADER, selectcolor=self.CLR_HEADER,
                font=self.FONT_BASE, anchor="w",
            ).pack(fill="x", padx=8, pady=1)

        bands_frame = LabelFrame(
            win, text="Custom bands (each band: From - To, Step; "
                      "blank rows ignored)",
            bg=bg, fg=fg, font=self.FONT_BASE, relief="groove")
        bands_frame.pack(fill="x", padx=15, pady=5)
        for col, head in enumerate(("", "From (Hz)", "To (Hz)",
                                    "Step (Hz)")):
            Label(bands_frame, text=head, bg=bg, fg=fg,
                  font=self.FONT_BASE).grid(
                row=0, column=col, padx=4, pady=(2, 0), sticky="w")
        cfg_bands = list(cfg.get("bands") or DEFAULT_BANDS)[:MAX_BANDS]
        self._adv_band_vars = []
        self._adv_band_entries = []
        for i in range(MAX_BANDS):
            band = cfg_bands[i] if i < len(cfg_bands) else None
            Label(bands_frame, text=f"{i + 1}.", bg=bg, fg=fg,
                  font=self.FONT_BASE).grid(
                row=i + 1, column=0, padx=(8, 2), sticky="e")
            row_vars = []
            for col in range(3):
                var = tk.StringVar(
                    win, value=num_text(band[col]) if band else "")
                entry = Entry(bands_frame, textvariable=var,
                              font=self.FONT_BASE, width=12,
                              disabledbackground=self.CLR_HEADER)
                entry.grid(row=i + 1, column=col + 1, padx=4, pady=1)
                row_vars.append(var)
                self._adv_band_entries.append(entry)
            self._adv_band_vars.append(row_vars)

        range_frame = LabelFrame(win, text="Range and density", bg=bg,
                                 fg=fg, font=self.FONT_BASE, relief="groove")
        range_frame.pack(fill="x", padx=15, pady=5)
        range_frame.grid_columnconfigure(1, weight=1)
        self._adv_entries = {}
        for row, (key, text) in enumerate((
                ("start_hz", "Start Frequency (Hz):"),
                ("stop_hz", "Stop Frequency (Hz):"),
                ("points_per_decade", "Points per decade:"),
                ("total_points", "Total points:"))):
            Label(range_frame, text=text, bg=bg, fg=fg,
                  font=self.FONT_BASE).grid(
                row=row, column=0, padx=8, pady=3, sticky="w")
            entry = Entry(range_frame, textvariable=self._adv_vars[key],
                          font=self.FONT_BASE, width=14,
                          disabledbackground=self.CLR_HEADER)
            entry.grid(row=row, column=1, padx=8, pady=3, sticky="ew")
            self._adv_entries[key] = entry
        Label(range_frame,
              text=f"Keysight E4980A range: {format_hz(FREQ_HW_MIN)} - "
                   f"{format_hz(FREQ_HW_MAX)}   (2e6 = 2 MHz)",
              bg=bg, fg=fg, font=("Segoe UI", self.FONT_SIZE_BASE - 1,
                                  "italic")).grid(
            row=4, column=0, columnspan=2, padx=8, pady=(2, 6), sticky="w")

        preview_frame = LabelFrame(win, text="Preview", bg=bg, fg=fg,
                                   font=self.FONT_BASE, relief="groove")
        preview_frame.pack(fill="x", padx=15, pady=5)
        self._adv_preview = Label(
            preview_frame, text="", bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_TEXT_DARK, font=self.FONT_CONSOLE, justify="left",
            anchor="w", wraplength=440, padx=6, pady=4)
        self._adv_preview.pack(fill="x", padx=8, pady=6)

        button_row = ttk.Frame(win)
        button_row.pack(fill="x", padx=15, pady=(5, 12))
        ttk.Button(button_row, text="Reset to Default",
                   command=self._reset_advanced_options).pack(side="left")
        ttk.Button(button_row, text="Cancel",
                   command=self._close_advanced_options).pack(side="right")
        ttk.Button(button_row, text="Apply",
                   command=self._apply_advanced_options).pack(
            side="right", padx=(0, 8))

        for var in list(self._adv_vars.values()) + [
                v for row in self._adv_band_vars for v in row]:
            var.trace_add("write", self._refresh_advanced_preview)
        win.bind("<Return>", lambda e: self._apply_advanced_options())
        win.bind("<Escape>", lambda e: self._close_advanced_options())
        win.protocol("WM_DELETE_WINDOW", self._close_advanced_options)

        self._refresh_advanced_preview()
        win.focus_set()
        return win

    def _advanced_inputs(self):
        """Config parsed from the dialog's fields (may raise ValueError)."""
        v = self._adv_vars
        return parse_freq_inputs(
            v["mode"].get(), v["start_hz"].get(), v["stop_hz"].get(),
            v["points_per_decade"].get(), v["total_points"].get(),
            fallback=getattr(self, "freq_config", None),
            band_texts=[[x.get() for x in row]
                        for row in getattr(self, "_adv_band_vars", [])])

    def _refresh_advanced_preview(self, *_):
        """Enable the fields the mode uses; show the points or the error."""
        win = getattr(self, "_advanced_win", None)
        if win is None:
            return
        mode = self._adv_vars["mode"].get()
        active = {
            "default": (),
            "points_per_decade": ("start_hz", "stop_hz",
                                  "points_per_decade"),
            "total_log": ("start_hz", "stop_hz", "total_points"),
            "total_linear": ("start_hz", "stop_hz", "total_points"),
        }.get(mode, ())
        for key, entry in self._adv_entries.items():
            entry.config(state="normal" if key in active else "disabled")
        for entry in getattr(self, "_adv_band_entries", []):
            entry.config(state="normal" if mode == "bands" else "disabled")
        try:
            freqs = build_from_config(self._advanced_inputs())
        except ValueError as e:
            self._adv_preview.config(text=f"Invalid: {e}", fg="#C00000")
            return
        self._adv_preview.config(text=self._advanced_preview_text(freqs),
                                 fg=self.CLR_TEXT_DARK)

    def _reset_advanced_options(self):
        """Back to the default 379-point sweep (still needs Apply)."""
        v = getattr(self, "_adv_vars", None)
        if not v:
            return
        for i, row in enumerate(getattr(self, "_adv_band_vars", [])):
            band = DEFAULT_BANDS[i] if i < len(DEFAULT_BANDS) else None
            for col, var in enumerate(row):
                var.set(str(band[col]) if band else "")
        for key, value in DEFAULT_FREQ_CONFIG.items():
            if key in ("mode", "bands"):
                continue
            text = (str(int(value)) if float(value).is_integer()
                    else str(value))
            v[key].set(text)
        v["mode"].set("default")
        self._refresh_advanced_preview()

    def _apply_advanced_options(self):
        """Validate and apply the dialog; True when applied and closed."""
        win = getattr(self, "_advanced_win", None)
        if win is None:
            return False
        try:
            self.apply_freq_config(self._advanced_inputs())
        except (ValueError, RuntimeError) as e:
            messagebox.showerror("Invalid Frequency Sweep", str(e),
                                 parent=win)
            return False
        self._close_advanced_options()
        return True

    def _close_advanced_options(self):
        """Close the dialog (Cancel) without changing the sweep."""
        win = getattr(self, "_advanced_win", None)
        self._advanced_win = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno(
                "Exit", "Sweep is running. Stop and exit?"
            ):
                # Destroy is deferred to _finalize_stop so the worker
                # can exit cleanly without freezing the GUI.
                self._close_after_stop = True
                self.stop_sweep("User closed application.")
        elif self._stopping:
            # Stop already in progress — just close once it finishes.
            self._close_after_stop = True
        else:
            self._close_window()

    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = RowKeeper(self.log)
            # A window that is closed while the worker hangs in a meter reading
            # saves the rows itself: one at a time.
            keeper.lock, append = threading.RLock(), keeper.append

            def locked_append(*args, **kwargs):
                with keeper.lock:
                    return append(*args, **kwargs)
            keeper.append = locked_append
            self._row_keeper = keeper
        return keeper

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

    def _process_sweep_point(self, f, R, X, status=0):
        overload = (abs(R) >= E4980A_OVERLOAD_THRESHOLD
                    or abs(X) >= E4980A_OVERLOAD_THRESHOLD)
        if status != 0 or overload:
            ov_tag = " [OVERLOAD ±9.9E37]" if overload else ""
            self.log(
                f"WARNING: f={f} Hz returned status {status}{ov_tag} "
                f"({e4980a_status_note(status, overload)}; raw data saved)."
            )

        self.log(
            f"f: {f} Hz | R: {R:.4e} | X: {X:.4e} | st: {status}"
        )

        # Compute full parameter set from R, X (guard against math errors)
        try:
            calc_vals = self.calculate_impedance_parameters(f, R, X)
        except Exception as calc_err:
            self.log(
                f"Calc error at {f} Hz: {calc_err}. "
                f"Saving raw R/X with NaN for derived values."
            )
            calc_vals = [float("nan")] * 18

        # Row: Frequency + 18 calculated values
        row_vals = [f] + calc_vals
        row_str = "\t".join(f"{v:.6E}" for v in row_vals)

        # Write to disk immediately and flush + fsync so a crash never loses the point
        self._keeper().append(self.data_filepath, row_str + "\n")

        status_path = getattr(self, "status_filepath", None)
        if status_path:
            self._keeper().append(
                status_path,
                f"{f:.6E}\t{R:.6E}\t{X:.6E}\t"
                f"{int(status):d}\t{int(overload):d}\n")

        # Store all 18 columns in memory for plotting. The legacy keys
        # ("cp", "g", "rs", "rp") alias these lists, so append once only.
        self.data_storage["freq"].append(f)
        for name, idx, _ in PLOT_COLUMNS:
            self.data_storage[name].append(calc_vals[idx])
        self.data_storage["status"].append(status)

    def _update_sweep_plot(self):
        freq = self.data_storage["freq"]
        top = self._selected_column(self.top_y_var, DEFAULT_TOP_Y)
        bottom = self._selected_column(self.bottom_y_var, DEFAULT_BOTTOM_Y)

        for ax, line, key, name in (
            (self.ax_cp, self.line_cp, "cp", top),
            (self.ax_g, self.line_g, "g", bottom),
        ):
            if self._plotted_columns.get(key) != name:
                # Different column on this axis: old decades are stale.
                self._decade_ylims.pop(key, None)
                self._plotted_columns[key] = name
            data = self.data_storage[name]
            ax.set_ylabel(self._column_label(name))
            line.set_data(freq, data)
            ax.relim()
            ax.autoscale_view(scalex=True, scaley=False)
            self._apply_y_scale(ax, data, key)

        self.canvas.draw_idle()
        self.progress_bar["value"] = self.sweep_index

    def _handle_sweep_completion(self):
        self.lbl_current_freq.config(text="Measuring: DONE")
        self.log("Sweep finished successfully.")
        self.stop_sweep("Sweep naturally complete.")
        messagebox.showinfo("Finished", "Frequency sweep is complete.")

    def _handle_sweep_error(self, exception, tb=None):
        self.log(f"RUNTIME ERROR: {exception}\n{tb or ''}")
        self.stop_sweep(
            "A critical hardware or measurement error occurred."
        )
        messagebox.showerror(
            "Runtime Error",
            f"An error occurred during the sweep:\n\n{exception}\n\n"
            "See console for the full traceback.",
        )


# The selectable plot columns must mirror the saved file's columns exactly.
if (list(PLOT_COLUMN_NAMES) != LCR_Freq_GUI.DATA_HEADER.split("\t")[1:]
        or [idx for _, idx, _ in PLOT_COLUMNS] != list(range(18))):
    raise RuntimeError("PLOT_COLUMNS is out of step with DATA_HEADER")


def main():
    if not PYVISA_AVAILABLE:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Dependency Error",
            "PyVISA is not installed.\n\nPlease run:\n"
            "pip install pyvisa",
        )
        return

    root = tk.Tk()
    LCR_Freq_GUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()