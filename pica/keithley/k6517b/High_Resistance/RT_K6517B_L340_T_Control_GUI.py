"""
Module: RT_K6517B_L340_T_Control_GUI.py
Purpose: High-resistance R vs T (Keithley 6517B) with the temperature ramp
         driven by a Lake Shore Model 340 (heater range 5).
         Port of RT_K6517B_L350_T_Control_GUI.py to the Model 340 command set.

What is different from the Model 350 version, and why
-----------------------------------------------------
  * No *RST at connect.  On a 340 "*RST sets controller parameters to
    power-up settings" (340 manual, printed 9-24): it disables the control
    loop and resets setpoint and ramp.  Only *CLS is sent.
  * Control Loop 1 is enabled explicitly with "CSET 1,<input>,1,1" and
    verified with "CSET? 1" (printed 9-31).  A 340 loop is DISABLED from
    the factory and the heater stays off until CSET turns it on.  The loop
    is put in Manual PID mode with "CMODE 1,1" and verified (printed 9-29).
  * "CLIMIT? 1" is read at start (printed 9-28): setpoint limit, slope
    limits, max current code and max heater range are logged.  An end
    temperature above the setpoint limit is refused, and so is the module's
    fixed heater range 5 when the CLIMIT max range is lower.  The 350's
    HTRSET (25 ohm / 1 A) does not exist on a 340 and is not sent.
  * RANGE takes no output number: "RANGE 5" / "RANGE 0", read back with
    "RANGE?" and verified after every write (printed 9-40 / 9-41).  The 350
    form "RANGE 1,5" is a syntax error on a 340.
  * HTR? takes no argument and reports Loop 1 in percent (printed 9-33).
  * The ramp is pinned: "RAMP 1,0,0"; "SETP 1,<T now>"; "RAMP 1,1,<rate>";
    "SETP 1,<target>".  A 340 ramps from the CURRENT SETPOINT, not from the
    temperature.  Heater range 5 is set BEFORE the ramp is enabled.  The
    ramp rate is validated to 0.1-100 K/min.
  * HTRST? (heater error, 0 = ok, 5 = open load, 6 = load < 10 ohm) is read
    with every sample and logged once whenever it changes: beep + console,
    no dialog.
  * RDGST? <input> is read with every sample (printed 9-41).  A non-zero
    status (invalid, old, under/over range, units zero/overrange) is logged
    with the reading and such a sample never drives the stabilisation test
    or the end-of-ramp / cutoff test.
  * The control input is selectable (A or B on a base Model 340; C and D
    only with the 3462 option card).  The 350 version fixed it to A.
  * Stop, cutoff, completion and runtime errors no longer open a modal
    dialog: a ramp can run unattended, so they log, beep and retitle the
    plot.  Only a refused Start opens a dialog.
  * The scanner pre-selects the lab's 340 at IEEE address 19 ("::19::")
    instead of the old "15"/"12" hint; the *IDN? reply must contain MODEL340.

Commands used (all verified against the Model 340 User's Manual, Chapter 9):
  *IDN?, *CLS, CSET 1,<in>,1,1 / CSET? 1, CMODE 1,1 / CMODE? 1, CLIMIT? 1,
  RAMP 1,<on>,<rate> (0.1-100 K/min), SETP 1,<K>, RANGE <0-5> / RANGE?,
  HTR?, HTRST?, KRDG? <in>, RDGST? <in>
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

# -------------------------------------------------------------------------------
# Name:             Integrated R-T Measurement GUI (Aggressive Ramp)
# Purpose:          Provide a GUI for the Lakeshore 340 and Keithley 6517B
#                   using a hardware ramp with a fixed high-power heater setting.
# Author:           Prathamesh Deshmukh
# Created:          26/09/2025
# Version:          V: 3.9 (Performance & UI Update)
# -------------------------------------------------------------------------------


# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, filedialog, messagebox, scrolledtext, Canvas
import re
import threading
import queue
import math
import os
import time
import traceback
from datetime import datetime
import csv
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.gridspec as gridspec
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

import runpy
from multiprocessing import Process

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
# -------------------------------------------------------------------------------
# --- BACKEND INSTRUMENT CONTROL ---
# -------------------------------------------------------------------------------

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
K6517B_LOW_RANGE_V = 100.0
K6517B_MAX_VOLTAGE_V = 1000.0
HV_RAMP_STEP_V = 10.0
HV_RAMP_DWELL_S = 0.05


def validate_source_voltage(voltage):
    """Validate finite Keithley 6517B source voltage within +/-1000 V."""
    v = float(voltage)
    if not math.isfinite(v):
        raise ValueError(f"Source voltage must be finite, got {voltage!r}.")
    if abs(v) > K6517B_MAX_VOLTAGE_V:
        raise ValueError(
            f"Source voltage {v} V exceeds Keithley 6517B limit (±{K6517B_MAX_VOLTAGE_V:g} V).")
    return v


def source_range_for(voltage):
    """100 V range when |V| <= 100 V, else 1000 V range (*RST leaves 100 V)."""
    v = validate_source_voltage(voltage)
    return K6517B_LOW_RANGE_V if abs(v) <= K6517B_LOW_RANGE_V else K6517B_MAX_VOLTAGE_V


def compute_voltage_ramp(start_v, target_v, step_v=HV_RAMP_STEP_V):
    """Build a safe stepped voltage trajectory from start_v to target_v (<= step_v/step)."""
    start_v = validate_source_voltage(start_v)
    target_v = validate_source_voltage(target_v)
    step_v = float(step_v)
    if not math.isfinite(step_v) or step_v <= 0:
        raise ValueError(f"Ramp step must be positive and finite, got {step_v!r}.")
    delta = target_v - start_v
    if delta == 0.0:
        return [target_v]
    n_steps = max(1, int(math.ceil(abs(delta) / step_v)))
    steps = [start_v + delta * (k / n_steps) for k in range(1, n_steps)]
    steps.append(target_v)
    return steps


# RDGST? bit weights, Model 340 manual printed 9-41.
RDGST_BITS = (
    (1, "invalid reading"),
    (2, "old reading"),
    (16, "temp underrange"),
    (32, "temp overrange"),
    (64, "units zero"),
    (128, "units overrange"),
)


def describe_reading_status(status):
    """Turn an RDGST? integer into readable text ('' when the reading is good)."""
    try:
        status = int(status)
    except (TypeError, ValueError):
        return f"unparseable status '{status}'"
    if status == 0:
        return ""
    names = [name for bit, name in RDGST_BITS if status & bit]
    if not names:
        names = [f"unknown bit(s) {status}"]
    return ", ".join(names)


# The lab's Model 340 was moved to IEEE address 19 on 3 Sep 2026 so that it
# no longer collides with the 350, the Cryocon 34 and the Keithley 6221, which
# all default to 12. A hint only: the IDN check decides.
LAKESHORE340_ADDRESS_HINT = "::19::"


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


def _readback_output_off(keithley):
    """Query :OUTP? if supported to confirm HV output is OFF."""
    query_fn = getattr(keithley, "ask", None) or getattr(keithley, "query", None)
    if not callable(query_fn):
        return True
    try:
        resp = str(query_fn(":OUTP?")).strip().upper()
    except Exception:
        return False
    # Nothing else is proof: a late ':SOUR:VOLT?' answer is 0.0000000E+00.
    return resp in ("0", "OFF")


def _sanitize_sample_filename(name):
    """Strip path-traversal characters from sample name for safe file paths."""
    cleaned = str(name).strip().replace("/", "_").replace("\\", "_").replace("\x00", "_")
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    return cleaned or "sample"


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


class Lakeshore340_Backend:
    """A class to control the Lakeshore Model 340 Temperature Controller."""

    MODEL_TOKENS = ("MODEL340", "MODEL 340")
    # HTRST? codes, 340 manual 11.9.
    HEATER_ERRORS = {
        0: "No error",
        1: "Power supply over voltage",
        2: "Power supply under voltage",
        3: "Output DAC error",
        4: "Current limit DAC error",
        5: "OPEN HEATER LOAD",
        6: "Heater load < 10 ohm",
    }
    # CLIMIT <max current> codes, printed 9-28.
    MAX_CURRENT_CODES = {1: "0.25 A", 2: "0.5 A", 3: "1.0 A", 4: "2.0 A",
                         5: "User (CLIMI)"}
    # Heater range names kept from the 350 version, mapped to RANGE <n>.
    RANGE_MAP = {'off': 0, 'low': 2, 'medium': 4, 'high': 5}

    def __init__(self, visa_address):
        self.instrument = None
        self.idn = ""
        self.control_input = 'A'
        rm = pyvisa.ResourceManager()
        self.instrument = rm.open_resource(visa_address)
        self.instrument.timeout = 10000
        # The 340 answers with <CR><LF> and EOI by default (IEEE command,
        # printed 9-33); '\n' as read terminator works on the lab's 340.
        self.instrument.read_termination = '\n'
        self.instrument.write_termination = '\n'
        self.idn = self._query('*IDN?')
        print(f"Lakeshore Connected: {self.idn}")
        if not self.is_model_340():
            try:
                self.instrument.close()
            finally:
                self.instrument = None
            raise RuntimeError(
                f"'{visa_address}' answered '{self.idn}', which is not a "
                "Lake Shore Model 340. Refusing to send 340-only commands "
                "(CSET, RANGE n) to it. Pick the right address.")

    def _write(self, cmd):
        if not self.instrument:
            raise ConnectionError("Lakeshore 340 is not connected.")
        self.instrument.write(cmd)

    def _query(self, cmd):
        if not self.instrument:
            raise ConnectionError("Lakeshore 340 is not connected.")
        return self.instrument.query(cmd).strip()

    def is_model_340(self):
        idn = self.idn.upper().replace(' ', '')
        return any(tok.replace(' ', '') in idn for tok in self.MODEL_TOKENS)

    def clear_status(self):
        """*CLS only.  No *RST: on a 340 it resets loop, setpoint and ramp
        (printed 9-24)."""
        self._write('*CLS')
        time.sleep(0.2)

    def prepare_loop(self, control_input):
        """CSET 1,<input>,1,1 (verified); CMODE 1,1 (verified); ramp off;
        returns CLIMIT? 1 as a dict."""
        control_input = str(control_input).strip().upper()
        self.control_input = control_input
        self._write(f'CSET 1,{control_input},1,1')
        self._write('CMODE 1,1')
        time.sleep(0.2)
        cset = self.get_control_loop()
        if cset['input'].upper() != control_input or not cset['enabled']:
            raise RuntimeError(
                f"CSET 1,{control_input},1,1 did not stick: CSET? 1 reads "
                f"{cset}. Check the front panel (Remote/Local) and retry.")
        cmode = int(float(self._query('CMODE? 1')))
        if cmode != 1:
            raise RuntimeError(f"CMODE 1,1 did not stick: CMODE? 1 = {cmode}.")
        # Ramp off so the stabilisation setpoint takes effect at once; a
        # leftover ramp would make the 340 crawl from its old setpoint.
        self._write('RAMP 1,0,0')
        return self.get_control_limits()

    def get_control_loop(self):
        parts = [p.strip() for p in self._query('CSET? 1').split(',')]
        if len(parts) < 4:
            raise ValueError(f"unexpected CSET? reply '{','.join(parts)}'")
        return {'input': parts[0], 'units': int(float(parts[1])),
                'enabled': int(float(parts[2])), 'powerup': int(float(parts[3]))}

    def get_control_limits(self):
        parts = [p.strip() for p in self._query('CLIMIT? 1').split(',')]
        if len(parts) < 5:
            raise ValueError(f"unexpected CLIMIT? reply '{','.join(parts)}'")
        return {'sp_limit': float(parts[0]), 'pos_slope': float(parts[1]),
                'neg_slope': float(parts[2]), 'max_current': int(float(parts[3])),
                'max_range': int(float(parts[4]))}

    def setup_ramp(self, rate_k_per_min, ramp_on=True):
        """ Configures the instrument's internal ramp generator (Loop 1). """
        if ramp_on and not (0.1 <= rate_k_per_min <= 100):
            raise ValueError(
                f"Ramp rate must be 0.1-100 K/min on a Model 340, "
                f"got {rate_k_per_min}")
        self._write(
            f'RAMP 1,{1 if ramp_on else 0},{rate_k_per_min if ramp_on else 0}')
        time.sleep(0.5)

    def start_ramp(self, target_k, rate_k_per_min, current_temperature):
        """Setpoint = now (ramp off), then ramp on and target.

        The 340 ramps from the current setpoint; pinning it to the present
        temperature first makes the ramp start from where the sample is.
        The heater range must already be set (RANGE before RAMP).
        """
        if not (0.1 <= rate_k_per_min <= 100):
            raise ValueError(
                f"Ramp rate must be 0.1-100 K/min on a Model 340, "
                f"got {rate_k_per_min}")
        t_now = float(current_temperature)
        if not math.isfinite(t_now) or not (0 < t_now < 1000):
            raise RuntimeError(
                f"Cannot start ramp from invalid temperature {t_now!r} K.")
        self._write('RAMP 1,0,0')
        self._write(f'SETP 1,{t_now:.3f}')
        time.sleep(0.2)
        self._write(f'RAMP 1,1,{rate_k_per_min}')
        self._write(f'SETP 1,{target_k}')

    def stop_ramp(self):
        """Heater off (RANGE 0) FIRST, then RAMP off. Loop stays enabled.

        Each write runs in its own try/except so a failing RAMP write can
        never skip RANGE 0.
        """
        errors = []
        try:
            self._write('RANGE 0')
        except Exception as e:
            errors.append(f"RANGE 0 failed: {e}")
        try:
            self._write('RAMP 1,0,0')
        except Exception as e:
            errors.append(f"RAMP 1,0,0 failed: {e}")
        if errors:
            raise RuntimeError("; ".join(errors))

    def set_setpoint(self, temperature_k):
        self._write(f'SETP 1,{temperature_k}')

    def set_heater_range(self, heater_range):
        """RANGE <0-5>: Loop 1 only, no output number on a 340. Verified.

        Accepts the 350-era names (off/low/medium/high -> 0/2/4/5) or a
        numeric code 0-5.
        """
        if isinstance(heater_range, str) and not heater_range.strip().isdigit():
            range_code = self.RANGE_MAP.get(heater_range.strip().lower())
            if range_code is None:
                raise ValueError("Invalid heater range.")
        else:
            range_code = int(heater_range)
        if not (0 <= range_code <= 5):
            raise ValueError(f"Heater range must be 0-5, got {range_code}")
        self._write(f'RANGE {range_code}')
        time.sleep(0.1)
        back = self.get_heater_range()
        if back != range_code:
            raise RuntimeError(
                f"RANGE {range_code} did not stick: RANGE? = {back}. The CLIMIT "
                "max range may be lower, or the loop is disabled.")

    def get_heater_range(self):
        """RANGE? -> 0 (off) .. 5.  No output argument on a 340."""
        return int(float(self._query('RANGE?')))

    def get_temperature(self, sensor=None):
        sensor = sensor or self.control_input
        return float(self._query(f'KRDG? {sensor}'))

    def get_reading_status(self, sensor=None):
        """RDGST? <input> -> bit-weighted status (0 = good)."""
        sensor = sensor or self.control_input
        return int(float(self._query(f'RDGST? {sensor}')))

    def get_heater_output(self):
        """HTR? -> Loop 1 heater output in percent.  No argument on a 340."""
        return float(self._query('HTR?'))

    def get_heater_status(self):
        """HTRST? -> (code, text); 0 = no error."""
        code = int(float(self._query('HTRST?')))
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    def turn_heater_off(self):
        """Immediately command Loop 1 heater OFF (RANGE 0 first, then RAMP 1,0,0)."""
        errors = []
        heater_off_ok = False
        if self.instrument:
            try:
                self.stop_ramp()
                heater_off_ok = True
            except Exception as e:
                msg = f"Lakeshore 340 heater-off warning: {e}"
                print(f"Warning: {msg}")
                errors.append(msg)
        return heater_off_ok, errors

    def verify_and_close(self, heater_off_ok=True):
        """Verify RANGE? == 0 (when supported) and close the VISA session."""
        errors = []
        if self.instrument:
            if heater_off_ok and callable(getattr(self.instrument, "query", None)):
                try:
                    rng_back = int(float(self._query('RANGE?')))
                    if rng_back != 0:
                        self._write('RANGE 0')
                        rng_back = int(float(self._query('RANGE?')))
                        if rng_back != 0:
                            errors.append(
                                f"Lakeshore 340 RANGE? still {rng_back} after RANGE 0")
                except Exception as e:
                    errors.append(f"Lakeshore 340 RANGE? verify failed: {e}")
            try:
                time.sleep(0.5)
                self.instrument.close()
            except Exception as e:
                msg = f"Lakeshore 340 close warning: {e}"
                print(f"Warning: {msg}")
                errors.append(msg)
            finally:
                self.instrument = None
        return errors

    def close(self):
        """Turn heater off (RANGE 0 first, then RAMP 1,0,0) and close VISA.

        Returns a list of any shutdown error messages (empty on clean exit).
        """
        heater_off_ok, errors = self.turn_heater_off()
        errors.extend(self.verify_and_close(heater_off_ok=heater_off_ok))
        return errors


class Combined_Backend:
    """Manages both the Lakeshore 340 and Keithley 6517B."""

    RAMP_RANGE = 5  # the module's fixed heater range for the ramp

    meter = None      # MeterRetry during a run (LINK-RETRY-1)

    def __init__(self):
        self.lakeshore = None
        self.keithley = None
        self.params = {}
        self.limits = {}
        self._current_source_voltage = 0.0
        self._lock = threading.RLock()
        self._last_shutdown_errors = []

    def _ramp_keithley_voltage(self, target_v, step_v=HV_RAMP_STEP_V,
                               dwell_s=HV_RAMP_DWELL_S, stop_event=None):
        """Step the Keithley 6517B source from _current_source_voltage to target_v."""
        steps = compute_voltage_ramp(
            self._current_source_voltage, target_v, step_v=step_v)
        for v in steps:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Stopped during Keithley 6517B voltage ramp.")
            self.keithley.source_voltage = v
            self._current_source_voltage = v
            if dwell_s > 0 and v != target_v:
                if stop_event is not None:
                    if stop_event.wait(dwell_s):
                        raise InterruptedError(
                            "Stopped during Keithley 6517B voltage ramp.")
                else:
                    time.sleep(dwell_s)

    def initialize_instruments(self, parameters, stop_event=None):
        source_v = validate_source_voltage(parameters['source_voltage'])
        with self._lock:
            self._last_shutdown_errors = []
            self.params = parameters
            print("\n--- [Backend] Initializing Instruments ---")
            try:
                self.lakeshore = Lakeshore340_Backend(self.params['lakeshore_visa'])
                self.lakeshore.clear_status()
                self.limits = self.lakeshore.prepare_loop(self.params.get('input', 'A'))
                cur = Lakeshore340_Backend.MAX_CURRENT_CODES.get(
                    self.limits['max_current'], f"code {self.limits['max_current']}")
                print(f"  Loop 1 enabled on input {self.lakeshore.control_input} "
                      f"(kelvin), Manual PID. CLIMIT: setpoint <= "
                      f"{self.limits['sp_limit']:g} K, max current {cur}, "
                      f"max range {self.limits['max_range']}.")

                self.keithley = Keithley6517B(
                    self.params['keithley_visa'], **K6517B_LINE_END)
                k_idn, wrong_name = name_6517b(lambda: self.keithley.id)
                if wrong_name:
                    # Not ours: close it without sending it a ramp or OUTPUT OFF.
                    wrong, self.keithley = self.keithley, None
                    try:
                        wrong.adapter.close()
                    except Exception:
                        pass
                    raise ConnectionError(
                        f"Instrument at {self.params['keithley_visa']} {wrong_name}.")
                print(f"Keithley Connected: {k_idn}")
                self._perform_keithley_zero_check()

                rng = source_range_for(source_v)
                self.keithley.write(f':SOURce:VOLTage:RANGe {rng:g}')
                self.keithley.source_voltage = 0.0
                self._current_source_voltage = 0.0
                self.keithley.resistance_nplc = 1
                self.keithley.enable_source()
                confirm_6517b_source_on(self.keithley.ask, self.keithley.adapter.connection)
                if source_v != 0.0:
                    self._ramp_keithley_voltage(source_v, stop_event=stop_event)
                print(f"Keithley source enabled: {source_v} V (range {rng:g} V)")
            except Exception:
                self.close_instruments()
                raise

    def _perform_keithley_zero_check(self):
        print("  --- Starting Keithley Zero Correction ---")
        self.keithley.reset()
        self.keithley.measure_resistance()
        print("  Step 1: Enabling Zero Check (shorts the input)...")
        self.keithley.write(':SYSTem:ZCHeck ON')
        time.sleep(2)
        print("  Step 2: Acquiring the zero correction value...")
        missed = acquire_zero_correction(self.keithley)
        time.sleep(3)
        print("  Step 3: Disabling Zero Check...")
        self.keithley.write(':SYSTem:ZCHeck OFF')
        time.sleep(1)
        print("  Step 4: Enabling Zero Correction for all measurements...")
        self.keithley.write(':SYSTem:ZCORrect ON')
        time.sleep(1)
        problem = zero_correction_problem(self.keithley, missed)
        print("  " + (ZERO_CORRECTION_WARNING.format(problem) if problem
                      else "Zero Correction Complete."))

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

    def get_measurement(self, stop_event=None):
        """-> (temperature K, heater %, current A, resistance ohm, RDGST? code)."""
        delay = self.params['delay']
        if delay > 0:
            if stop_event is not None:
                stop_event.wait(delay)
            else:
                time.sleep(delay)
        with self._lock:
            if not self.lakeshore or not self.keithley:
                raise ConnectionError("One or more instruments are not connected.")
            current_temp = self.lakeshore.get_temperature()
            rd_status = self.lakeshore.get_reading_status()
            heater_output = self.lakeshore.get_heater_output()
            resistance = (self.meter.read(self._read_resistance) if self.meter
                          else self._read_resistance())
            if not math.isfinite(resistance) or abs(resistance) >= K6517B_OVERFLOW:
                resistance = float('nan')
            if math.isfinite(resistance) and resistance != 0:
                current = self.params['source_voltage'] / resistance
            else:
                current = float('nan')
            return current_temp, heater_output, current, resistance, rd_status

    def close_instruments(self):
        print("\n--- [Backend] Closing all instrument connections. ---")
        errors = []
        end_link(getattr(self.lakeshore, 'instrument', None))   # ends a wait at once
        with self._lock:
            # 1. Heater OFF FIRST before the multi-second Keithley HV ramp-down!
            ls_heater_ok = False
            ls_heater_commanded = False
            if self.lakeshore and hasattr(self.lakeshore, 'turn_heater_off'):
                try:
                    ls_heater_ok, ls_off_errs = self.lakeshore.turn_heater_off()
                    ls_heater_commanded = True
                    if ls_off_errs:
                        errors.extend(ls_off_errs)
                except Exception as e:
                    errors.append(f"Lakeshore heater-off failed: {e}")
                    ls_heater_commanded = True

            # 2. Ramp Keithley 6517B HV down to 0 V, shut down, enable ZCH, verify :OUTP?.
            if self.keithley:
                k = self.keithley
                try:
                    if self._current_source_voltage != 0.0:
                        self._ramp_keithley_voltage(0.0)
                    _drop_late_reply(k)
                    k.shutdown()
                    try:
                        k.write(":SYST:ZCH ON")
                    except Exception:
                        pass
                    if not _readback_output_off(k):
                        errors.append("Keithley 6517B :OUTP? did not confirm OFF")
                    print("  Keithley connection closed and source OFF.")
                except Exception as e:
                    msg = f"Keithley 6517B shutdown warning: {e}"
                    print(f"  Warning: {msg}")
                    _drop_late_reply(k)
                    failed = [msg]
                    try:
                        k.write(":SOUR:VOLT:LEV 0")
                    except Exception as e2:
                        failed.append(f"Keithley 6517B emergency 0 V failed: {e2}")
                    try:
                        k.write(":OUTP OFF")
                    except Exception as e2:
                        failed.append(f"Keithley 6517B emergency OUTP OFF failed: {e2}")
                    try:
                        k.write(":SYST:ZCH ON")
                    except Exception:
                        pass
                    if _readback_output_off(k):
                        print("  Output is OFF all the same (:OUTP? = 0).")
                    else:
                        errors.extend(failed)
                finally:
                    try:
                        k.adapter.close()
                    except Exception:
                        pass
                    self._current_source_voltage = 0.0
                    self.keithley = None

            # 3. Verify RANGE? == 0 and close Lake Shore session.
            if self.lakeshore:
                try:
                    if ls_heater_commanded and hasattr(self.lakeshore, 'verify_and_close'):
                        ls_errs = self.lakeshore.verify_and_close(heater_off_ok=ls_heater_ok)
                    else:
                        ls_errs = self.lakeshore.close()
                    if ls_errs:
                        errors.extend(ls_errs)
                        print("  Lakeshore connection closed, but HEATER OFF NOT CONFIRMED!")
                    else:
                        print("  Lakeshore connection closed and heater OFF.")
                except Exception as e:
                    msg = f"Lakeshore shutdown failed: {e}"
                    print(f"  Warning: {msg}")
                    errors.append(msg)
                finally:
                    self.lakeshore = None
            if not hasattr(self, '_last_shutdown_errors'):
                self._last_shutdown_errors = []
            self._last_shutdown_errors.extend(errors)
            return list(self._last_shutdown_errors)

# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class Integrated_RT_GUI:
    PROGRAM_VERSION = "3.9"
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 500
    LOGO_FILE_PATH = _pica_logo_path()

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#BA6B5E'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_GRAPH_BG = '#F4EFEA'
    FONT_SIZE_BASE = 11
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SUB_LABEL = ('Segoe UI', FONT_SIZE_BASE - 2)
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_CONSOLE = ('Consolas', 10)

    def __init__(self, root):
        self.root = root
        self.root.title("K6517B & L340: R-T Measurement (T-Control)")
        self.root.geometry("1550x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1200, 850)

        self.is_running = False
        self.is_stabilizing = False
        self.start_time = None
        self._last_draw_time = 0.0
        self._redraw_interval = 0.25   # seconds; redraw at most ~4x/sec
        self.backend = Combined_Backend()
        self.file_location_path = ""
        self.data_storage = {
            'time': [],
            'temperature': [],
            'current': [],
            'resistance': []}
        self.log_scale_var = tk.BooleanVar(value=True)
        self.current_heater_range = 'off'
        self.last_htr_error = 0
        self.logo_image = None  # Attribute to hold the logo image reference
        self.data_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.measurement_thread = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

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
            'TCheckbutton',
            background=self.CLR_GRAPH_BG,
            foreground=self.CLR_TEXT_DARK,
            font=self.FONT_BASE)
        style.map(
            'TCheckbutton', background=[
                ('active', self.CLR_GRAPH_BG)], indicatorcolor=[
                ('selected', self.CLR_ACCENT_GREEN)])
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor='none')
        style.map(
            'TButton', background=[
                ('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD)], foreground=[
                ('active', self.CLR_TEXT_DARK), ('hover', self.CLR_TEXT_DARK)])
        style.configure(
            'Start.TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'Start.TButton', background=[
                ('active', '#8AB845'), ('hover', '#8AB845')])
        style.configure(
            'Stop.TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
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

        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)  # More weight for the graph panel

        # Create the console frame first to initialize the logger, but don't pack it yet.
        console_pane = self.create_console_frame(scrollable_frame)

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
        # --- NEW: Define an italic font for the program name ---
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')

        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')
        Label(
            header_frame,
            text="K6517B & L340: R-T Measurement (T-Control)",
            bg=self.CLR_HEADER,
            fg=self.CLR_ACCENT_GOLD,
            font=font_title_main).pack(
            side='left',
            padx=20,
            pady=10)

        # --- Plotter Launch Button ---
        plotter_button = ttk.Button(
            header_frame,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)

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
            command=lambda: launch_visa_scanner(needed=('Keithley 6517B', 'Lakeshore 340'), measurement_active=_is_visa_measurement_active(self)), width=3)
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
        frame.pack(pady=(5, 0), padx=10, fill='x')
        # --- MODIFIED: Use grid layout with 2 columns ---
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(
            frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=(15, 10), pady=10)

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                              Image.Resampling.LANCZOS)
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
            logo_canvas.create_text(
                self.LOGO_SIZE / 2,
                self.LOGO_SIZE / 2,
                text="LOGO\nMISSING",
                font=self.FONT_BASE,
                fill=self.CLR_FG_LIGHT,
                justify='center')

        # Institute Name (larger font)
        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 6, 'bold')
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

        # --- MODIFIED: Use a separator instead of a new frame ---
        ttk.Separator(
            frame,
            orient='horizontal').grid(
            row=2,
            column=1,
            sticky='ew',
            padx=10,
            pady=8)

        # Program details
        details_text = ("Program Name: R vs. T (T-Control) - range 5\n"
                        "Instruments: Lakeshore 340, Keithley 6517B\n"
                        "Measurement Range: <10 Ω to >10 PΩ\n"
                        "Lakeshore inputs: A, B (C, D with 3462 option card)")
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
        frame.pack(pady=5, padx=10, fill='x')
        for i in range(2):
            frame.grid_columnconfigure(i, weight=1)
        self.entries = {}
        pady_val = (5, 5)
        Label(
            frame,
            text="Sample Name:").grid(
            row=0,
            column=0,
            columnspan=2,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Sample Name"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=1, column=0, columnspan=2, padx=10, pady=(
                0, 10), sticky='ew')
        Label(
            frame,
            text="Start Temp (K):").grid(
            row=2,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Start Temp"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Start Temp"].grid(
            row=3, column=0, padx=(
                10, 5), pady=(
                0, 5), sticky='ew')
        Label(
            frame,
            text="End Temp (K):").grid(
            row=2,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["End Temp"] = Entry(frame, font=self.FONT_BASE)
        self.entries["End Temp"].grid(
            row=3, column=1, padx=(
                5, 10), pady=(
                0, 5), sticky='ew')
        Label(frame, text="Ramp Rate (K/min):").grid(row=4,
                                                     column=0, padx=10, pady=pady_val, sticky='w')
        self.entries["Rate"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Rate"].grid(
            row=5, column=0, padx=(
                10, 5), pady=(
                0, 10), sticky='ew')
        Label(
            frame,
            text="Safety Cutoff (K):").grid(
            row=4,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Cutoff"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Cutoff"].grid(
            row=5, column=1, padx=(
                5, 10), pady=(
                0, 10), sticky='ew')
        Label(
            frame,
            text="Source Voltage (V):").grid(
            row=6,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Source Voltage"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Source Voltage"].grid(
            row=7, column=0, padx=(
                10, 5), pady=(
                0, 5), sticky='ew')
        Label(
            frame,
            text="Settling Delay (s):").grid(
            row=6,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Delay"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Delay"].grid(
            row=7, column=1, padx=(
                5, 10), pady=(
                0, 5), sticky='ew')
        self.entries["Delay"].insert(0, "0.5")
        Label(
            frame,
            text="Lakeshore VISA:").grid(
            row=8,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.lakeshore_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.lakeshore_cb.grid(
            row=9, column=0, padx=(
                10, 5), pady=(
                0, 10), sticky='ew')
        Label(
            frame,
            text="Keithley VISA:").grid(
            row=8,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.keithley_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_cb.grid(
            row=9, column=1, padx=(
                5, 10), pady=(
                0, 10), sticky='ew')
        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(
            row=10,
            column=0,
            columnspan=2,
            padx=10,
            pady=4,
            sticky='ew')
        self.file_button = ttk.Button(
            frame,
            text="Browse Save Location...",
            command=self._browse_file_location)
        self.file_button.grid(
            row=11,
            column=0,
            columnspan=2,
            padx=10,
            pady=4,
            sticky='ew')
        # Lake Shore 340 control input (A/B; C/D with the 3462 card).
        Label(
            frame,
            text="Lakeshore Input:").grid(
            row=12,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.input_var = tk.StringVar(master=self.root, value='A')
        self.input_cb = ttk.Combobox(
            frame, textvariable=self.input_var, font=self.FONT_BASE,
            values=['A', 'B', 'C', 'D'], state='readonly', width=4)
        # The mouse wheel would change B to C or D without a click.
        self.input_cb.bind('<MouseWheel>', lambda e: 'break')
        self.input_cb.grid(
            row=12, column=1, padx=(5, 10), pady=pady_val, sticky='w')
        self.start_button = ttk.Button(
            frame,
            text="Start Measurement",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=13, column=0, padx=10, pady=(
                10, 10), sticky='ew')
        self.stop_button = ttk.Button(
            frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=13, column=1, padx=10, pady=(
                10, 10), sticky='ew')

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
            self.log("CRITICAL: PyMeasure or PyVISA not found.")
        return frame

    def create_graph_frame(self, parent):
        graph_container = LabelFrame(
            parent,
            text='Live Graphs',
            relief='groove',
            bg=self.CLR_GRAPH_BG,
            fg=self.CLR_BG_DARK,
            font=self.FONT_TITLE)
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)
        # Use a standard tk.Frame and set its background to match the graph
        # to make the checkbox appear integrated with the graph area.
        top_bar = tk.Frame(graph_container, bg=self.CLR_GRAPH_BG)
        top_bar.pack(side='top', fill='x', pady=(0, 5))
        self.log_scale_cb = ttk.Checkbutton(
            top_bar,
            text="Logarithmic Resistance Axis",
            variable=self.log_scale_var,
            command=self._update_y_scale)
        self.log_scale_cb.pack(side='right', padx=5)
        self.figure = Figure(figsize=(8, 8), dpi=100,
                             facecolor=self.CLR_GRAPH_BG,
                             layout='constrained')
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0])
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1])
        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=3, linestyle='-')
        self.ax_main.set_title("Resistance vs. Temperature", fontweight='bold')
        self.ax_main.set_ylabel("Resistance (Ω)")
        if self.log_scale_var.get():
            self.ax_main.set_yscale('log')
        else:
            self.ax_main.set_yscale('linear')
        self.ax_main.grid(True, which="both", linestyle='--', alpha=0.6)
        self.line_sub1, = self.ax_sub1.plot(
            [], [], color=self.CLR_ACCENT_GOLD, marker='.', markersize=3, linestyle='-')
        self.ax_sub1.set_xlabel("Temperature (K)")
        self.ax_sub1.set_ylabel("Current (A)")
        self.ax_sub1.grid(True, linestyle='--', alpha=0.6)
        self.line_sub2, = self.ax_sub2.plot(
            [], [], color=self.CLR_ACCENT_GREEN, marker='.', markersize=3, linestyle='-')
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Temperature (K)")
        self.ax_sub2.grid(True, linestyle='--', alpha=0.6)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def _update_y_scale(self):
        if self.log_scale_var.get():
            self.ax_main.set_yscale('log')
        else:
            self.ax_main.set_yscale('linear')
        self._rescale_main_axis()
        self.canvas.draw_idle()

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _handle_log_message(self, message):
        self.log(message)

    def _beep(self):
        try:
            self.root.bell()
        except Exception:
            pass

    # Unattended-safe: cutoff, completion and runtime errors log, beep and
    # retitle the plot.  No modal dialog during or after a run.
    def _handle_cutoff_event(self):
        self._update_live_plots(force=True)
        self.stop_measurement(False)
        if getattr(self, '_last_shutdown_confirmed', True):
            self.log("!!! SAFETY CUTOFF REACHED !!! Heater is OFF.")
            self.ax_main.set_title("SAFETY CUTOFF reached, heater off",
                                   fontweight='bold')
        else:
            self.log(
                "!!! SAFETY CUTOFF REACHED !!! CRITICAL: HEATER/HV OFF NOT "
                "CONFIRMED — TURN OFF INSTRUMENTS MANUALLY!")
            self.ax_main.set_title(
                "CRITICAL: SAFETY CUTOFF — HEATER/HV OFF NOT CONFIRMED!",
                fontweight='bold')
        self.canvas.draw_idle()
        self._beep()

    def _handle_complete_event(self):
        self._update_live_plots(force=True)
        self.stop_measurement(False)
        if getattr(self, '_last_shutdown_confirmed', True):
            self.log("Target temperature reached. Measurement complete. Heater is OFF.")
            self.ax_main.set_title("Measurement complete, heater off",
                                   fontweight='bold')
        else:
            self.log(
                "Target temperature reached, but CRITICAL: HEATER/HV OFF NOT "
                "CONFIRMED — CHECK INSTRUMENTS MANUALLY!")
            self.ax_main.set_title(
                "CRITICAL: HEATER/HV OFF NOT CONFIRMED — check instruments!",
                fontweight='bold')
        self.canvas.draw_idle()
        self._beep()

    def _handle_runtime_error(self, exception):
        self.log(f"RUNTIME ERROR: {exception}")
        self.stop_measurement(False)
        if getattr(self, '_last_shutdown_confirmed', True):
            self.ax_main.set_title("ERROR: measurement stopped, heater off (see console)",
                                   fontweight='bold')
        else:
            self.ax_main.set_title(
                "CRITICAL: ERROR — HEATER/HV OFF NOT CONFIRMED!",
                fontweight='bold')
        self.canvas.draw_idle()
        self._beep()

    def _process_measurement_data_point(self, data):
        temp, htr, cur, res, elapsed, rd_status = data
        self._log_measurement_data(temp, htr, cur, res, rd_status)
        self._save_measurement_to_csv(temp, htr, cur, res, elapsed, rd_status)
        self._update_data_storage(temp, htr, cur, res, elapsed)
        self._update_live_plots()

    def _log_measurement_data(self, temp, htr, cur, res, rd_status=0):
        line = (f"T:{temp:.3f}K | R:{res:.3e}Ω | Htr:{htr:.1f}% "
                f"({self.current_heater_range})")
        rd_text = describe_reading_status(rd_status)
        if rd_text:
            inp = (getattr(self.backend.lakeshore, 'control_input', None)
                   or self.backend.params.get('input', 'A'))
            line += f" | RDGST {inp}: {rd_text}"
        self.log(line)

    def _save_measurement_to_csv(self, temp, htr, cur, res, elapsed, rd_status=0):
        self._write_row([
                         datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                         f"{elapsed:.2f}",
                         f"{temp:.4f}",
                         f"{htr:.2f}",
                         f"{self.backend.params['source_voltage']:.4e}",
                         f"{cur:.4e}",
                         f"{res:.4e}",
                         rd_status])

    def _update_data_storage(self, temp, htr, cur, res, elapsed):
        self.data_storage['time'].append(elapsed)
        self.data_storage['temperature'].append(temp)
        self.data_storage['current'].append(cur)
        self.data_storage['resistance'].append(res)

    def _update_live_plots(self, force=False):
        # Always update the underlying data (cheap)
        temps = self.data_storage['temperature']
        res = self.data_storage['resistance']
        cur = self.data_storage['current']
        t = self.data_storage['time']

        self.line_main.set_data(temps, res)
        self.line_sub1.set_data(temps, cur)
        self.line_sub2.set_data(t, temps)

        # Throttle the expensive redraw
        now = time.time()
        if not force and (now - self._last_draw_time) < self._redraw_interval:
            return
        self._last_draw_time = now

        # Rescale all axes to current data
        self._rescale_main_axis()
        for ax in (self.ax_sub1, self.ax_sub2):
            ax.relim()
            ax.autoscale_view()

        self.canvas.draw_idle()

    def _rescale_main_axis(self):
        """Autoscale the main axis, safely handling a log y-scale."""
        res = self.data_storage['resistance']
        temps = self.data_storage['temperature']
        if not res:
            return

        if self.log_scale_var.get():
            # Log axis: ignore non-positive / non-finite values for limits
            valid = [r for r in res if r > 0 and r == r and r != float('inf')]
            if valid:
                lo, hi = min(valid), max(valid)
                # pad by one decade-ish so points aren't on the frame
                self.ax_main.set_ylim(lo * 0.5, hi * 2.0)
        else:
            self.ax_main.relim()
            self.ax_main.autoscale_view(scaley=True)

        # X (temperature) autoscale is always linear-safe
        if temps:
            xlo, xhi = min(temps) , max(temps)
            if xhi > xlo:
                pad = (xhi - xlo) * 0.05
                self.ax_main.set_xlim(xlo - pad, xhi + pad)

    def start_measurement(self):
        try:
            params = {
                'sample_name': self.entries["Sample Name"].get(),
                'start_temp': float(self.entries["Start Temp"].get()),
                'end_temp': float(self.entries["End Temp"].get()),
                'rate': float(self.entries["Rate"].get()),
                'cutoff': float(self.entries["Cutoff"].get()),
                'source_voltage': float(self.entries["Source Voltage"].get()),
                'delay': float(self.entries["Delay"].get()),
                'lakeshore_visa': self.lakeshore_cb.get(),
                'keithley_visa': self.keithley_cb.get(),
                'input': self.input_var.get()
            }
            if not all([params['sample_name'],
                        params['lakeshore_visa'],
                        params['keithley_visa'],
                        params['input'],
                        self.file_location_path]):
                raise ValueError(
                    "All fields, VISA addresses, and save location are required.")
            if not all(math.isfinite(params[k]) for k in (
                    'start_temp', 'end_temp', 'rate', 'cutoff',
                    'source_voltage', 'delay')):
                raise ValueError(
                    "All numeric parameters must be finite numbers.")
            if params['delay'] < 0:
                raise ValueError("Delay must be non-negative.")
            validate_source_voltage(params['source_voltage'])
            if not (params['start_temp'] <
                    params['end_temp'] < params['cutoff']):
                raise ValueError(
                    "Temperatures must be in order: start < end < cutoff.")
            if not (0.1 <= params['rate'] <= 100):
                raise ValueError(
                    "Ramp rate must be 0.1-100 K/min on a Model 340.")

            self.backend.initialize_instruments(params)
            limits = self.backend.limits
            ls = self.backend.lakeshore
            cur = ls.MAX_CURRENT_CODES.get(
                limits['max_current'], f"code {limits['max_current']}")
            self.log(f"Lakeshore: {ls.idn}")
            self.log(f"Loop 1 enabled on input {ls.control_input} (kelvin), "
                     f"Manual PID. CLIMIT: setpoint <= {limits['sp_limit']:g} K, "
                     f"max current {cur}, max range {limits['max_range']}.")
            try:
                if params['end_temp'] > limits['sp_limit']:
                    raise ValueError(
                        f"End temperature {params['end_temp']:g} K is above the "
                        f"340's setpoint limit of {limits['sp_limit']:g} K "
                        "(CLIMIT). Raise the limit in the Direct Control "
                        "module first.")
                if self.backend.RAMP_RANGE > limits['max_range']:
                    raise ValueError(
                        f"This module ramps on heater range "
                        f"{self.backend.RAMP_RANGE}, but the 340's max range is "
                        f"{limits['max_range']} (CLIMIT). Raise the limit first.")
                code, text = ls.get_heater_status()
                if code != 0:
                    raise RuntimeError(
                        f"Heater error HTRST? {code:02d}: {text}. Fix the "
                        "heater circuit before ramping.")
            except Exception:
                self.backend.close_instruments()
                raise
            self.last_htr_error = 0
            self.log(
                f"Backend initialized for sample: {params['sample_name']}")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_sample = _sanitize_sample_filename(params['sample_name'])
            file_name = f"{safe_sample}_{ts}_RT.dat"
            self.data_filepath = os.path.join(
                self.file_location_path, file_name)

            with open(self.data_filepath, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(
                    [f"# Sample: {params['sample_name']}", f"Source V: {params['source_voltage']}V"])
                writer.writerow(["Timestamp",
                                 "Elapsed Time (s)",
                                 "Temperature (K)",
                                 "Heater Output (%)",
                                 "Applied Voltage (V)",
                                 "Measured Current (A)",
                                 "Resistance (Ohm)",
                                 "LS340 Reading Status"])
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass

            self.log(
                f"Output file created: {os.path.basename(self.data_filepath)}")
            self.data_queue = queue.Queue()
            if not hasattr(self, 'stop_event') or self.stop_event is None:
                self.stop_event = threading.Event()
            else:
                self.stop_event.clear()
            run_queue = self.data_queue

            self.is_stabilizing, self.is_running = True, False
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            for key in self.data_storage:
                self.data_storage[key].clear()
            for line in [self.line_main, self.line_sub1, self.line_sub2]:
                line.set_data([], [])
            self.ax_main.set_title(
                f"R-T Curve: {params['sample_name']}",
                fontweight='bold')
            self.canvas.draw_idle()
            self.log("Starting stabilization process...")

            self.measurement_thread = threading.Thread(
                target=self._measurement_worker, args=(run_queue,), daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)

        except Exception as e:
            self.is_running, self.is_stabilizing = False, False
            try:
                self.start_button.config(state='normal')
                self.stop_button.config(state='disabled')
            except Exception:
                pass
            if getattr(self, 'backend', None) is not None:
                self.backend.close_instruments()
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            messagebox.showerror(
                "Initialization Error",
                f"Could not start measurement.\n{e}")

    def _drain_data_queue(self):
        q = getattr(self, 'data_queue', None)
        if q is None:
            return
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break

    # LOCKED-FILE-1 (23 Dec 2026): a data file that is open in Excel must not
    # end the run. Its rows are held here and written as soon as it is free.
    def _write_row(self, cells):
        """Append one row and any that were held back. None: only retry."""
        rows = self.__dict__.setdefault('_pending_rows', [])
        if cells is not None:
            rows.append(cells)
        try:
            with open(self.data_filepath, 'a', newline='', encoding='utf-8') as f:
                csv.writer(f).writerows(rows)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass      # already written: keeping it would write it twice
        except OSError as e:
            if not getattr(self, '_write_error_logged', False):
                self._write_error_logged = True
                self.log(f"WARN: CSV write failed: {e}. Rows are kept and "
                         "written as soon as the file can be opened.")
            return
        rows.clear()
        if getattr(self, '_write_error_logged', False):
            self._write_error_logged = False
            self.log("Data file can be written again; no rows were lost.")

    def _rescue_pending_rows(self):
        """At Stop: if the file is still locked, keep its rows beside it."""
        if self.__dict__.get('_pending_rows'):
            self._write_row(None)
        rows, self._pending_rows = self.__dict__.get('_pending_rows', []), []
        self._write_error_logged = False
        if not rows:
            return
        stem, ext = os.path.splitext(self.data_filepath)
        rescue = f"{stem}_RESCUED_{datetime.now():%Y%m%d_%H%M%S}{ext}"
        try:
            with open(rescue, 'w', newline='', encoding='utf-8') as f:
                csv.writer(f).writerows(rows)
            self.log(f"WARN: data file still locked. Its last {len(rows)} "
                     f"row(s) are in {os.path.basename(rescue)}.")
        except OSError as e:
            self.log(f"WARN: {len(rows)} row(s) could not be written: {e}")

    def stop_measurement(self, from_user=True):
        if self.is_running or self.is_stabilizing:
            self.is_running, self.is_stabilizing = False, False
            stop_ev = getattr(self, 'stop_event', None)
            if stop_ev is not None:
                stop_ev.set()
            self.log("Measurement stopped by user.")
            self.start_button.config(state='normal')
            self.stop_button.config(state='disabled')
            if (self.measurement_thread is not None
                    and self.measurement_thread.is_alive()
                    and threading.current_thread()
                    is not self.measurement_thread):
                self.measurement_thread.join(timeout=12.0)
                if self.measurement_thread.is_alive():
                    self.log("WARNING: worker thread did not exit in 12 s; "
                             "closing instruments under lock.")
            self._drain_data_queue()
            # This backend call will automatically turn the heater off
            # (RANGE 0 first, then RAMP 1,0,0) and ramp/disable HV.
            close_errs = []
            try:
                errs = self.backend.close_instruments()
                if errs:
                    close_errs.extend(errs)
            except Exception as exc:
                close_errs.append(f"close_instruments() exception: {exc}")
            self._last_shutdown_confirmed = not bool(close_errs)
            self._rescue_pending_rows()
            if close_errs:
                self.log("WARNING during instrument shutdown: "
                         + "; ".join(close_errs))
                self.log(
                    "CRITICAL: HEATER/HV OFF NOT CONFIRMED — "
                    "CHECK LAKE SHORE AND KEITHLEY 6517B MANUALLY!")
                self.ax_main.set_title(
                    "CRITICAL: HEATER/HV OFF NOT CONFIRMED — check instruments!",
                    fontweight='bold')
                self.canvas.draw_idle()
                self._beep()
            elif from_user:
                # Unattended-safe: no dialog; console line + beep instead.
                self.log("Measurement stopped and instruments disconnected. "
                         "Heater is OFF.")
                self._beep()

    def _check_heater_status(self, out_q=None):
        """HTRST? from the worker; log once on change, beep on error."""
        q = self.data_queue if out_q is None else out_q
        code, text = self.backend.lakeshore.get_heater_status()
        if code != self.last_htr_error:
            self.last_htr_error = code
            if code != 0:
                q.put(f"LOG:HEATER ERROR HTRST? {code:02d}: {text}")
                q.put("BEEP")
            else:
                q.put("LOG:Heater error cleared (HTRST? 00).")

    def _arm_link(self, stop_ev):
        """LINK-RETRY-1: from here on a lost link is waited for until Stop."""
        b = self.backend

        def check():
            check_6517b_source(b.keithley.ask, b.keithley.adapter.connection)
        b.meter = MeterRetry("K6517B", self.log_from_worker, idle_s=1.0, check=check)
        ls = b.lakeshore
        if getattr(ls, 'instrument', None) is None:
            return None
        ls.instrument = arm_link(
            ls.instrument, "Lake Shore 340",
            lambda: (stop_ev is not None and stop_ev.is_set()) or not (self.is_running or self.is_stabilizing),
            True, self.log_from_worker, b.meter.recheck, (b.params or {}).get('lakeshore_visa', ''))
        return ls.instrument

    def log_from_worker(self, text):
        self.data_queue.put(f"LOG:{text}")

    def _measurement_worker(self, run_queue=None):
        """Worker thread to handle stabilization and measurement loop."""
        params = self.backend.params
        ls = self.backend.lakeshore
        out_q = self.data_queue if run_queue is None else run_queue
        stop_ev = getattr(self, 'stop_event', None)
        link = self._arm_link(stop_ev)

        def _wait(seconds):
            if stop_ev is not None:
                return stop_ev.wait(seconds)
            time.sleep(seconds)
            return False

        try:
            # --- Stabilization Phase ---
            consecutive_invalid = 0
            while self.is_stabilizing and not (stop_ev is not None and stop_ev.is_set()):
                with self.backend._lock:
                    current_temp = ls.get_temperature()
                    rd_status = ls.get_reading_status()
                    rd_text = describe_reading_status(rd_status)
                    self._check_heater_status(out_q)

                temp_finite = (
                    current_temp is not None and math.isfinite(current_temp))
                # Always enforce safety cutoff on any finite reading, even if
                # RDGST? has an overrange bit set (e.g. 400 K vs 320 K cutoff).
                if temp_finite and current_temp >= params['cutoff']:
                    out_q.put(
                        f"LOG:CRITICAL: Safety cutoff reached during stabilization "
                        f"at {current_temp:.4f} K (RDGST={rd_status})! Shutting down heater.")
                    self.backend.close_instruments()
                    out_q.put("CUTOFF")
                    return

                if rd_text or not temp_finite:
                    consecutive_invalid += 1
                    out_q.put(
                        f"LOG:RDGST {ls.control_input}: {rd_text or 'non-finite'} "
                        f"(reading {current_temp} K ignored; "
                        f"invalid {consecutive_invalid} in a row)")
                    # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                    # it does not make sense for our setups. A sensor or controller can give bad
                    # readings for a while and then recover, and a stop throws away a good run.
                    # Bad readings are only logged and flagged. While they last the software
                    # cutoff cannot see the temperature, so check the heater if this is logged.
                    if _wait(2):
                        break
                    continue
                consecutive_invalid = 0
                out_q.put(
                    f"LOG:Stabilizing... Current: {current_temp:.4f} K (Target: {params['start_temp']} K)")

                with self.backend._lock:
                    if current_temp > params['start_temp'] + 5.0:
                        ls.set_heater_range('off')
                    else:
                        # Always update SETP BEFORE energizing RANGE
                        ls.set_setpoint(params['start_temp'])
                        ls.set_heater_range('high')

                if abs(current_temp - params['start_temp']) < 5.0:
                    out_q.put(
                        f"LOG:Stabilized at {current_temp:.4f} K. Waiting 5s before ramp...")
                    if _wait(5) or not self.is_stabilizing:
                        break  # Stopped during the 5 s dwell: never re-arm is_running
                    self.is_stabilizing = False
                    self.is_running = True
                    break
                if _wait(2):
                    break

            # --- Ramp Phase ---
            if self.is_running and not (stop_ev is not None and stop_ev.is_set()):
                # Validate temp_now BEFORE energizing RANGE and starting ramp.
                self.current_heater_range = 'high'
                with self.backend._lock:
                    temp_now = ls.get_temperature()
                    if not math.isfinite(temp_now) or not (0 < temp_now < 1000):
                        raise RuntimeError(
                            f"Cannot start ramp from invalid temperature {temp_now!r} K.")

                    def start_heating(t_now):
                        ls.set_heater_range(self.backend.RAMP_RANGE)
                        ls.start_ramp(params['end_temp'], params['rate'], t_now)
                    temp_now = whole(link, start_heating, temp_now, ls.get_temperature)
                out_q.put(
                    f"LOG:RANGE {self.backend.RAMP_RANGE} set; setpoint pinned to "
                    f"{temp_now:.3f} K; hardware ramp started towards "
                    f"{params['end_temp']} K at {params['rate']} K/min.")
                self.start_time = time.time()
            consecutive_invalid = 0
            while self.is_running and not (stop_ev is not None and stop_ev.is_set()):
                gaps = gaps_of(link)
                temp, htr, cur, res, rd_status = self.backend.get_measurement(stop_event=stop_ev)
                if not self.is_running or (stop_ev is not None and stop_ev.is_set()):
                    break
                if gaps_of(link) != gaps:
                    continue      # an outage in the middle: T and R do not belong together
                elapsed = time.time() - self.start_time
                out_q.put((temp, htr, cur, res, elapsed, rd_status))
                with self.backend._lock:
                    self._check_heater_status(out_q)

                temp_finite = (temp is not None and math.isfinite(temp))
                # Always enforce safety cutoff for any finite reading, even
                # when RDGST? reports an overrange bit.
                if temp_finite and temp >= params['cutoff']:
                    out_q.put(
                        f"LOG:CRITICAL: Safety cutoff reached at {temp:.4f} K "
                        f"(RDGST={rd_status})! Shutting down heater and HV source.")
                    self.backend.close_instruments()
                    out_q.put("CUTOFF")
                    break

                if rd_status != 0 or not temp_finite:
                    consecutive_invalid += 1
                    # No stop on repeated bad readings here either: see the note above.
                    # Invalid / over-range reading never ends the ramp normally.
                    continue
                consecutive_invalid = 0
                if temp >= params['end_temp']:
                    out_q.put("COMPLETE")
                    break
        except LinkDown:
            pass                  # Stop during an outage
        except Exception as e:
            out_q.put(e)

    def _process_data_queue(self):
        """Processes data from the queue to update the GUI."""
        try:
            while not self.data_queue.empty():
                data = self.data_queue.get_nowait()
                if isinstance(data, str) and data.startswith("LOG:"):
                    self._handle_log_message(data[4:])
                elif isinstance(data, str) and data == "BEEP":
                    self._beep()
                elif isinstance(data, str) and data == "CUTOFF":
                    self._handle_cutoff_event()
                    return
                elif isinstance(data, str) and data == "COMPLETE":
                    self._handle_complete_event()
                    return
                elif isinstance(data, Exception):
                    self._handle_runtime_error(data)
                    return
                else:
                    try:
                        self._process_measurement_data_point(data)
                    except Exception as exc:
                        self.log(f"ERROR processing measurement point: {exc}")
        except queue.Empty:
            pass

        if self.is_running or self.is_stabilizing:
            self.root.after(200, self._process_data_queue)

    def _scan_for_visa_instruments(self):
        if not pyvisa:
            self.log("ERROR: PyVISA is not installed.")
            return
        try:
            rm = pyvisa.ResourceManager()
            self.log("Scanning for VISA instruments...")
            resources = rm.list_resources()
            if resources:
                self.log(f"Found: {resources}")
                self.lakeshore_cb['values'] = resources
                self.keithley_cb['values'] = resources
                for res in resources:
                    # Lab 340 sits at IEEE address 19; a hint only, the
                    # IDN check at Start decides.
                    if _is_gpib_address(res, LAKESHORE340_ADDRESS_HINT):
                        self.lakeshore_cb.set(res)
                    if _is_gpib_address(res, "::27::"):
                        self.keithley_cb.set(res)
            else:
                self.log("No VISA instruments found.")
        except Exception as e:
            self.log(f"ERROR during VISA scan: {e}")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location: {path}")

    def _on_closing(self):
        if self.is_running or self.is_stabilizing:
            if not messagebox.askyesno("Exit",
                                       "Measurement running. Stop and exit?"):
                return
            self.stop_measurement(from_user=False)
        if not getattr(self, '_last_shutdown_confirmed', True):
            messagebox.showerror(
                "CRITICAL: Shutdown Not Confirmed",
                "CRITICAL: HEATER / HV OFF WAS NOT CONFIRMED!\n\n"
                "Check the Lake Shore 340 and Keithley 6517B front panels manually.")
        self.root.destroy()


def main():
    root = tk.Tk()
    Integrated_RT_GUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()