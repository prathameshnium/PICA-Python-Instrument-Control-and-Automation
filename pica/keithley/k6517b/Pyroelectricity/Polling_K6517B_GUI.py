"""
Module: Polling_K6517B_GUI.py
Purpose: GUI module for applying a constant DC voltage bias (Polling)
         using the Keithley 6517B. No measurement or plotting.
"""

# ---------------------------------------------------------------------------
# WIRING (Keithley 6517B, source V / measure I):
#   Sample +   ->  V SOURCE HI (V+)
#   Sample -   ->  INPUT HI (I+, centre of the triax)
#   V SOURCE LO (V-)  ->  INPUT LO (I-), by an external wire. It is needed:
#     *RST opens the 6517B's internal link (METER-CONNECT, reference manual
#     p. 11-111) and this program does not close it again.
# For the pyroelectric run Sample + must move from V+ to I-. First power off,
# discharge the sample outside the meter (rated resistor), then short it and
# keep it shorted until it is connected. INPUT limit: 250 V peak.
# ---------------------------------------------------------------------------

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, messagebox, scrolledtext, Canvas
import re
import math
import os
import queue
import threading
import time
import traceback
from datetime import datetime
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


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        # Go up 3 levels: Pyroelectricity -> k6517b -> keithley -> pica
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
# --- REAL INSTRUMENT BACKEND ---
# -------------------------------------------------------------------------------

K6517B_LOW_RANGE_V = 100.0
K6517B_MAX_VOLTAGE_V = 1000.0
DEFAULT_RAMP_STEP_V = 10.0
DEFAULT_RAMP_DWELL_S = 0.05


def validate_source_voltage(voltage):
    """Validate finite Keithley 6517B source voltage within +/-1000 V."""
    try:
        v = float(voltage)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Voltage must be a finite number, got {voltage!r}.") from exc
    if not math.isfinite(v):
        raise ValueError(
            f"Voltage must be a finite number (not NaN/Inf), got {voltage!r}.")
    if abs(v) > K6517B_MAX_VOLTAGE_V:
        raise ValueError(
            f"Voltage out of range ({v} V). The 6517B source is limited to "
            f"±{K6517B_MAX_VOLTAGE_V:g} V.")
    return v


def source_range_for(voltage):
    """100 V range when |V| <= 100 V, else 1000 V range (*RST leaves 100 V)."""
    v = validate_source_voltage(voltage)
    return K6517B_LOW_RANGE_V if abs(v) <= K6517B_LOW_RANGE_V else K6517B_MAX_VOLTAGE_V


def compute_voltage_ramp(start_v, target_v, step_v=DEFAULT_RAMP_STEP_V):
    """Build a safe stepped voltage trajectory from start_v to target_v.

    Every step size is guaranteed <= step_v and ends exactly at target_v.
    """
    start_v = validate_source_voltage(start_v)
    target_v = validate_source_voltage(target_v)
    step_v = float(step_v)
    if not math.isfinite(step_v) or step_v <= 0:
        raise ValueError(f"Ramp step must be a positive finite number, got {step_v!r}.")
    delta = target_v - start_v
    if delta == 0.0:
        return [target_v]
    n_steps = max(1, int(math.ceil(abs(delta) / step_v)))
    steps = []
    for k in range(1, n_steps):
        steps.append(start_v + delta * (k / n_steps))
    steps.append(target_v)
    return steps


def _drop_late_reply(keithley):
    """In a shutdown: a reading that came after its timeout is still in the 6517B
    and would answer the next question. Only at 0 V: the clear may switch the
    source off (see check_6517b_source)."""
    try:
        keithley.adapter.connection.clear()
        time.sleep(0.2)
    except Exception:
        pass                      # a dead link is reported by the shutdown itself


class Keithley6517B_Backend:
    """
    A dedicated class to handle backend communication with a real Keithley 6517B.
    Configured for voltage sourcing only (no measurement), with strict +/-1000 V
    validation, 1000 V range selection, stepped HV ramping, and guaranteed
    OUTPUT OFF shutdown fallback.
    """

    def __init__(self):
        self.keithley = None
        self.is_connected = False
        self._source_enabled = False
        self._current_voltage = 0.0
        self.last_shutdown_confirmed = True
        self.last_shutdown_message = ""
        self._lock = threading.RLock()
        if not PYMEASURE_AVAILABLE:
            raise ImportError(
                "PyMeasure or PyVISA is not installed. Please run 'pip install pymeasure'.")

    @staticmethod
    def _readback_output_off(k):
        """Query :OUTP? if supported to confirm HV output is OFF.

        Returns True if readback confirms OFF (or the instrument object has no
        query/ask method, e.g. a minimal test fake), False if readback reports
        ON or raises an error.
        """
        query_fn = getattr(k, "ask", None) or getattr(k, "query", None)
        if not callable(query_fn):
            return True
        try:
            resp = str(query_fn(":OUTP?")).strip().upper()
        except Exception:
            return False
        # Nothing else is proof: a late ':SOUR:VOLT?' answer is 0.0000000E+00.
        return resp in ("0", "OFF")

    def initialize_instruments(self, parameters):
        """Connects to the instrument and prepares the voltage source safely at 0 V."""
        print(
            f"\n--- [Backend] Initializing Instrument at {parameters['keithley_visa']} ---")
        target_v = validate_source_voltage(parameters.get('voltage', 0.0))
        with self._lock:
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
                print(f"  Successfully connected to: {idn}")

                print("  Resetting instrument and configuring voltage source...")
                self.keithley.reset()
                time.sleep(1)

                # *RST leaves the meter in its volts function. With zero check off
                # its input is then nearly an open circuit: a sample wired from
                # V SOURCE HI to INPUT would see almost none of the voltage, and
                # the input almost all of it (250 V maximum). With zero check on
                # it is 10 Mohm and an insulator gets nearly all. The two manuals
                # disagree on which one *RST gives (the lab 6517B: zero check on,
                # 28 Dec 2026), so set amps: the input sits
                # near 0 V; 20 mA is above the source's own limit (10 mA, or 1 mA
                # on 1000 V). A sample that breaks down above 250 V can still
                # damage the input (user's manual p. 3-3).
                self.keithley.write(":SYST:ZCH ON")      # before a function change
                self.keithley.write(":SENS:FUNC 'CURR'")
                self.keithley.current_range = 0.02       # autorange off, 20 mA
                self.keithley.write(":SYST:ZCH OFF")

                # *RST leaves the 6517B on the 100 V range; explicitly select
                # 1000 V whenever |V| > 100 V (before enabling output at 0 V).
                rng = source_range_for(target_v)
                self.keithley.write(f":SOURce:VOLTage:RANGe {rng:g}")
                self.keithley.source_voltage = 0.0
                self._current_voltage = 0.0
                self._source_enabled = False

                self.is_connected = True
                print(
                    f"--- [Backend] Instrument Initialized and Ready "
                    f"(range {rng:g} V, output OFF at 0 V) ---")

            except Exception as e:
                # Guarantee VISA session cleanup even when *IDN? or reset() fails
                # before is_connected becomes True.
                self.close_instruments()
                if VisaIOError is not None and isinstance(e, VisaIOError):
                    print(f"  [VISA Connection Error] Could not connect. Details: {e}")
                    raise ConnectionError(
                        "Could not connect to Keithley 6517B.\n"
                        "Check address and connections.") from e
                print(f"  [Unexpected Error] during initialization. Details: {e}")
                raise

    def ramp_to_voltage(self, target_voltage, step_v=DEFAULT_RAMP_STEP_V,
                        dwell_s=DEFAULT_RAMP_DWELL_S, stop_event=None,
                        on_step=None):
        """Safely ramp the HV source in bounded steps from current voltage to target.

        If stop_event is set mid-ramp, aborts immediately, ramps cleanly back
        down to 0 V, disables output, and returns False. Returns True when
        target_voltage is reached.
        """
        target_v = validate_source_voltage(target_voltage)
        if not self.is_connected or not self.keithley:
            raise ConnectionError("Instrument not connected.")

        with self._lock:
            if not self._source_enabled:
                rng = source_range_for(target_v)
                self.keithley.write(f":SOURce:VOLTage:RANGe {rng:g}")
                self.keithley.source_voltage = 0.0
                self._current_voltage = 0.0
                self.keithley.enable_source()
                self._source_enabled = True
                confirm_6517b_source_on(self.keithley.ask, self.keithley.adapter.connection)
            elif abs(target_v) > K6517B_LOW_RANGE_V:
                self.keithley.write(":SOURce:VOLTage:RANGe 1000")

            steps = compute_voltage_ramp(self._current_voltage, target_v, step_v=step_v)
            for v in steps:
                if stop_event is not None and stop_event.is_set():
                    self.ramp_down_to_zero(step_v=step_v, dwell_s=dwell_s, on_step=on_step)
                    return False
                self.keithley.source_voltage = v
                self._current_voltage = v
                if on_step is not None:
                    try:
                        on_step(v)
                    except Exception:
                        pass
                if dwell_s > 0:
                    if stop_event is not None:
                        if stop_event.wait(dwell_s):
                            self.ramp_down_to_zero(
                                step_v=step_v, dwell_s=dwell_s, on_step=on_step)
                            return False
                    else:
                        time.sleep(dwell_s)
            return True

    def ramp_down_to_zero(self, step_v=DEFAULT_RAMP_STEP_V,
                          dwell_s=DEFAULT_RAMP_DWELL_S, on_step=None):
        """Ramp the HV voltage source safely down to 0 V in bounded steps and disable output.

        Returns (confirmed: bool, message: str).
        """
        with self._lock:
            if not self.keithley:
                self._current_voltage = 0.0
                self._source_enabled = False
                return True, "No instrument connected."
            if self._current_voltage != 0.0:
                steps = compute_voltage_ramp(self._current_voltage, 0.0, step_v=step_v)
                for v in steps:
                    self.keithley.source_voltage = v
                    self._current_voltage = v
                    if on_step is not None:
                        try:
                            on_step(v)
                        except Exception:
                            pass
                    if dwell_s > 0 and v != 0.0:
                        time.sleep(dwell_s)
            else:
                self.keithley.source_voltage = 0.0
            self.keithley.disable_source()
            _drop_late_reply(self.keithley)
            self._current_voltage = 0.0
            self._source_enabled = False
            if not self._readback_output_off(self.keithley):
                return (
                    False,
                    "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED "
                    "(:OUTP? readback did not confirm OFF) — TURN OFF "
                    "KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!",
                )
            return True, "Voltage ramped to 0 V and output confirmed OFF."

    def set_voltage(self, voltage, step_v=DEFAULT_RAMP_STEP_V,
                    dwell_s=DEFAULT_RAMP_DWELL_S, stop_event=None,
                    on_step=None):
        """Sets the voltage source level via safe stepped ramping and enables output."""
        return self.ramp_to_voltage(
            voltage, step_v=step_v, dwell_s=dwell_s,
            stop_event=stop_event, on_step=on_step)

    def disable_voltage(self):
        """Ramps down to 0 V and disables the voltage source output without disconnecting."""
        if self.keithley:
            return self.ramp_down_to_zero()
        return True, "No instrument connected."

    def close_instruments(self, on_step=None):
        """Safely ramps down, shuts down the voltage source, and disconnects.

        Guarantees raw SCPI ':SOUR:VOLT:LEV 0' + ':OUTP OFF' fallback if
        ramping or shutdown() raises, and closes the VISA adapter even if
        initialization failed before is_connected became True.

        Returns (confirmed: bool, message: str). `confirmed` is True ONLY
        when source_voltage=0 and output OFF were actually sent without
        error (and confirmed by :OUTP? readback when supported).
        """
        print("--- [Backend] Closing instrument connection. ---")
        # Without an instrument, keep the result of the last shutdown.
        confirmed = getattr(self, "last_shutdown_confirmed", True)
        message = ("No instrument connected." if confirmed
                   else self.last_shutdown_message)
        with self._lock:
            if self.keithley:
                k = self.keithley
                confirmed = False
                try:
                    ramp_ok = True
                    ramp_msg = ""
                    if self._source_enabled or self._current_voltage != 0.0:
                        print("  Ramping voltage source down to 0 V...")
                        ramp_ok, ramp_msg = self.ramp_down_to_zero(on_step=on_step)
                    _drop_late_reply(k)
                    print("  Shutting down voltage source...")
                    k.shutdown()
                    try:
                        k.write(":SYST:ZCH ON")
                    except Exception:
                        pass
                    readback_ok = self._readback_output_off(k)
                    if ramp_ok and readback_ok:
                        confirmed = True
                        message = "Voltage ramped to 0 V and OFF. Instrument connection closed."
                        print("  Voltage source OFF. Instrument is safe.")
                    else:
                        confirmed = False
                        message = (
                            ramp_msg or
                            "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                            "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!"
                        )
                        print(f"  {message}")
                except Exception as e:
                    print(
                        f"  Warning: Could not gracefully shut down instrument. "
                        f"Error: {e}. Sending raw emergency HV-OFF fallback.")
                    lev_ok = False
                    off_ok = False
                    fallback_errs = [str(e)]
                    try:
                        k.write(":SOUR:VOLT:LEV 0")
                        lev_ok = True
                    except Exception as fe:
                        fallback_errs.append(f":SOUR:VOLT:LEV 0 failed: {fe}")
                    try:
                        k.write(":OUTP OFF")
                        off_ok = True
                    except Exception as fe:
                        fallback_errs.append(f":OUTP OFF failed: {fe}")
                    try:
                        k.write(":SYST:ZCH ON")
                    except Exception:
                        pass
                    _drop_late_reply(k)  # shutdown() may have left a reply unread
                    if lev_ok and off_ok and self._readback_output_off(k):
                        confirmed = True
                        message = (
                            "Graceful shutdown failed, but emergency raw "
                            ":SOUR:VOLT:LEV 0 and :OUTP OFF succeeded."
                        )
                    else:
                        confirmed = False
                        message = (
                            "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                            "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL! "
                            f"({'; '.join(fallback_errs)})"
                        )
                        print(f"  {message}")
                finally:
                    try:
                        k.adapter.close()
                    except Exception:
                        pass
                    self._current_voltage = 0.0
                    self._source_enabled = False
                    self.is_connected = False
                    self.keithley = None
            self.last_shutdown_confirmed = confirmed
            self.last_shutdown_message = message
        return confirmed, message

# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class VoltagePolling_GUI:
    """The main GUI application class (Front End)."""
    PROGRAM_VERSION = "1.0.0"
    LOGO_SIZE = 110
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
    CLR_INDICATOR_ON = '#4CAF50'
    CLR_INDICATOR_OFF = '#9E2A2B'
    FONT_SIZE_BASE = 11
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SUB_LABEL = ('Segoe UI', FONT_SIZE_BASE - 2)
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_CONSOLE = ('Consolas', 10)
    FONT_TIMER = ('Consolas', 28, 'bold')
    FONT_STATUS = ('Segoe UI', FONT_SIZE_BASE + 3, 'bold')

    def __init__(self, root):
        self.root = root
        self.root.title("Keithley 6517B: Voltage Polling (Constant Bias)")
        self.root.geometry("700x900")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(600, 800)

        self.is_running = False
        self._stopping = False
        self._close_after_stop = False
        self._stop_from_user = True
        self._stop_deadline = 0.0
        self._shutdown_result = None
        self.start_time = None
        self.timer_job = None
        self._queue_job = None
        self._stop_poll_job = None
        self.stop_event = threading.Event()
        self.ui_queue = queue.Queue()
        self.ramp_thread = None
        self.logo_image = None  # Attribute to hold the logo image reference
        try:
            self.backend = Keithley6517B_Backend()
        except Exception as e:
            messagebox.showerror(
                "Backend Error",
                f"Could not initialize the backend.\nError: {e}\n\n"
                "Please ensure PyMeasure and NI-VISA are installed correctly.")
            self.backend = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        """Configures ttk styles for a modern look."""
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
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

    def create_widgets(self):
        """Lays out the main frames and populates them with widgets."""
        self.create_header()
        main_frame = ttk.Frame(self.root)
        main_frame.pack(fill='both', expand=True, padx=10, pady=10)

        # Create the console frame first to initialize the logger,
        # but pack it last so the layout order is correct.
        console_frame = self.create_console_frame(main_frame)

        self.create_info_frame(main_frame)
        self.create_input_frame(main_frame)
        self.create_status_frame(main_frame)

        console_frame.pack(pady=10, padx=10, fill='both', expand=True)

    def create_header(self):
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')

        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')

        Label(
            header_frame,
            text="Keithley 6517B: Voltage Polling",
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
        gpib_button.pack(side='right', padx=10, pady=5)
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

        details_text = ("Program Name: Voltage Polling (Constant Bias)\n"
                        "Instrument: Keithley 6517B Electrometer\n"
                        "Source Range: ±1000 V DC")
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
            text='Polling Parameters',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=10, padx=10, fill='x')
        for i in range(4):
            frame.grid_columnconfigure(i, weight=1)

        pady_val = (5, 5)

        Label(
            frame,
            text="Applied Voltage (V):").grid(
            row=0,
            column=0,
            columnspan=2,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.voltage_entry = Entry(frame, font=self.FONT_BASE)
        self.voltage_entry.grid(
            row=0, column=2, columnspan=2, padx=10,
            pady=pady_val, sticky='ew')

        Label(
            frame,
            text="Keithley 6517B VISA:").grid(
            row=1,
            column=0,
            columnspan=4,
            padx=10,
            pady=(
                10,
                5),
            sticky='w')
        self.keithley_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_combobox.grid(
            row=2, column=0, columnspan=4, padx=10, pady=(
                0, 5), sticky='ew')

        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(
            row=3,
            column=0,
            columnspan=4,
            padx=10,
            pady=5,
            sticky='ew')

        self.start_button = ttk.Button(
            frame,
            text="Start (Voltage ON)",
            command=self.start_polling,
            style='Start.TButton')
        self.start_button.grid(
            row=4,
            column=0,
            columnspan=2,
            padx=10,
            pady=15,
            sticky='ew')
        self.stop_button = ttk.Button(
            frame,
            text="Stop (Voltage OFF)",
            command=self.stop_polling,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=4,
            column=2,
            columnspan=2,
            padx=10,
            pady=15,
            sticky='ew')

    def create_status_frame(self, parent):
        """Creates the frame with the ON/OFF indicator and elapsed time counter."""
        frame = LabelFrame(
            parent,
            text='Status',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=10, padx=10, fill='x')
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_columnconfigure(1, weight=2)

        # --- Indicator (LED-style circle + text) ---
        indicator_container = tk.Frame(frame, bg=self.CLR_BG_DARK)
        indicator_container.grid(row=0, column=0, padx=20, pady=15)

        self.indicator_canvas = Canvas(
            indicator_container,
            width=50,
            height=50,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        self.indicator_canvas.pack()
        self.indicator_circle = self.indicator_canvas.create_oval(
            5, 5, 45, 45,
            fill=self.CLR_INDICATOR_OFF,
            outline=self.CLR_FG_LIGHT,
            width=2)

        self.indicator_label = Label(
            indicator_container,
            text="VOLTAGE OFF",
            bg=self.CLR_BG_DARK,
            fg=self.CLR_INDICATOR_OFF,
            font=self.FONT_STATUS)
        self.indicator_label.pack(pady=(5, 0))

        # --- Elapsed Time Counter ---
        timer_container = tk.Frame(frame, bg=self.CLR_BG_DARK)
        timer_container.grid(row=0, column=1, padx=20, pady=15)

        Label(
            timer_container,
            text="Elapsed Time (HH:MM:SS)",
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_BASE).pack()
        self.timer_label = Label(
            timer_container,
            text="00:00:00",
            bg=self.CLR_BG_DARK,
            fg=self.CLR_TEXT_DARK,
            font=self.FONT_TIMER)
        self.timer_label.pack()

        # --- Applied voltage readout ---
        self.applied_v_label = Label(
            frame,
            text="Set Voltage: --- V",
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        self.applied_v_label.grid(
            row=1, column=0, columnspan=2, pady=(0, 15))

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
            "Console initialized. Enter voltage and scan for instruments.")
        if not PYMEASURE_AVAILABLE:
            self.log(
                "CRITICAL: PyMeasure or PyVISA not found. Please run 'pip install pymeasure'.")
        return frame

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _set_indicator(self, on):
        """Updates the LED indicator and status text."""
        if on:
            self.indicator_canvas.itemconfig(
                self.indicator_circle, fill=self.CLR_INDICATOR_ON)
            self.indicator_label.config(
                text="VOLTAGE ON", fg=self.CLR_INDICATOR_ON)
        else:
            self.indicator_canvas.itemconfig(
                self.indicator_circle, fill=self.CLR_INDICATOR_OFF)
            self.indicator_label.config(
                text="VOLTAGE OFF", fg=self.CLR_INDICATOR_OFF)

    def _update_timer(self):
        """Updates the elapsed-time counter every second while running."""
        if self.is_running and self.start_time is not None:
            elapsed = int(time.time() - self.start_time)
            h, rem = divmod(elapsed, 3600)
            m, s = divmod(rem, 60)
            self.timer_label.config(text=f"{h:02d}:{m:02d}:{s:02d}")
            self.timer_job = self.root.after(1000, self._update_timer)

    def start_polling(self):
        if self.backend is None:
            messagebox.showerror(
                "Backend Error",
                "Backend is not available. Cannot start polling.")
            return
        if getattr(self, '_stopping', False):
            self.log("Shutdown still in progress; please wait before restarting.")
            return
        try:
            params = {}
            voltage = validate_source_voltage(self.voltage_entry.get())
            params['voltage'] = voltage
            params['keithley_visa'] = self.keithley_combobox.get()

            if not params['keithley_visa']:
                raise ValueError(
                    "A voltage value and VISA address are required.")

            self.backend.initialize_instruments(params)
            self.log("Backend initialized.")

            self.stop_event = threading.Event()
            self.ui_queue = queue.Queue()
            self._stopping = False
            self._close_after_stop = False
            self._shutdown_result = None

            self.is_running = True
            self.start_time = time.time()
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            self.voltage_entry.config(state='disabled')
            self.scan_button.config(state='disabled')
            self.keithley_combobox.config(state='disabled')
            self._set_indicator(on=True)
            self.applied_v_label.config(text=f"Ramping to: {voltage:.3f} V...")
            self.timer_label.config(text="00:00:00")
            self._update_timer()

            self.log(
                f"Safely ramping voltage source to {voltage:.3f} V "
                f"(step <= {DEFAULT_RAMP_STEP_V:g} V)...")

            local_queue = self.ui_queue
            local_stop = self.stop_event

            def _ramp_worker():
                # Strictly NO Tkinter calls inside this worker thread!
                # All status/progress/error/shutdown events flow through
                # local_queue and are applied on the Tk main thread.
                try:
                    def _step_cb(v):
                        local_queue.put(("STEP", v, voltage))

                    reached = self.backend.set_voltage(
                        voltage, stop_event=local_stop, on_step=_step_cb)
                    if reached and not local_stop.is_set():
                        local_queue.put(("COMPLETE", voltage))
                    else:
                        confirmed, msg = self.backend.close_instruments(
                            on_step=lambda v: local_queue.put(("STEP_DOWN", v)))
                        local_queue.put(("STOPPED", confirmed, msg))
                except Exception as exc:
                    err_text = str(exc)
                    confirmed, msg = self.backend.close_instruments()
                    local_queue.put(("ERROR", err_text, confirmed, msg))

            self.ramp_thread = threading.Thread(target=_ramp_worker, daemon=True)
            self.ramp_thread.start()
            self._schedule_queue_poll()

        except Exception as e:
            self.is_running = False
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            if self.backend is not None:
                confirmed, msg = self.backend.close_instruments()
                if not confirmed:
                    self.log(msg)
            messagebox.showerror(
                "Initialization Error",
                f"Could not start polling.\n{e}")

    def _schedule_queue_poll(self):
        if getattr(self, '_queue_job', None) is not None:
            try:
                self.root.after_cancel(self._queue_job)
            except Exception:
                pass
            self._queue_job = None
        if self.is_running or getattr(self, '_stopping', False):
            self._queue_job = self.root.after(100, self._process_queue)

    def _process_queue(self):
        """Main-thread poller draining all worker status/error/shutdown messages."""
        self._queue_job = None
        ui_q = getattr(self, 'ui_queue', None)
        if ui_q is not None:
            while True:
                try:
                    item = ui_q.get_nowait()
                except queue.Empty:
                    break
                if not isinstance(item, tuple) or not item:
                    continue
                kind = item[0]
                if kind == "STEP":
                    _, val, target_v = item
                    if self.is_running or getattr(self, '_stopping', False):
                        self.applied_v_label.config(
                            text=f"Ramping: {val:.3f} V / {target_v:.3f} V")
                elif kind == "STEP_DOWN":
                    _, val = item
                    self.applied_v_label.config(
                        text=f"Ramping down: {val:.3f} V -> 0.000 V")
                elif kind == "COMPLETE":
                    _, target_v = item
                    self._on_ramp_complete(target_v)
                elif kind == "STOPPED":
                    _, confirmed, msg = item
                    self._shutdown_result = (confirmed, msg)
                elif kind == "ERROR":
                    _, err_text, confirmed, msg = item
                    self._shutdown_result = (confirmed, msg)
                    self._on_ramp_error(err_text, confirmed=confirmed, shutdown_msg=msg)
        if self.is_running or getattr(self, '_stopping', False):
            self._queue_job = self.root.after(100, self._process_queue)

    def _on_ramp_complete(self, voltage):
        if self.is_running:
            self.applied_v_label.config(text=f"Set Voltage: {voltage:.3f} V")
            self.log(f"Voltage source ON: {voltage:.3f} V applied to sample.")

    def _on_ramp_error(self, err_text, confirmed=None, shutdown_msg=""):
        self.log(f"ERROR during voltage ramp: {err_text}")
        if confirmed is None:
            if self.backend is not None:
                confirmed, shutdown_msg = self.backend.close_instruments()
            else:
                confirmed = False
                shutdown_msg = "Backend unavailable."
        self.is_running = False
        self._stopping = False
        if getattr(self, '_stop_poll_job', None) is not None:
            try:
                self.root.after_cancel(self._stop_poll_job)
            except Exception:
                pass
            self._stop_poll_job = None
        if self.timer_job:
            try:
                self.root.after_cancel(self.timer_job)
            except Exception:
                pass
            self.timer_job = None
        self._apply_stopped_ui(confirmed, shutdown_msg)
        if confirmed:
            messagebox.showerror(
                "Ramp Error",
                f"Voltage ramp aborted; output confirmed OFF.\n{err_text}")
        else:
            crit_msg = (
                "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!"
            )
            self.log(crit_msg)
            if shutdown_msg:
                self.log(f"Shutdown details: {shutdown_msg}")
            messagebox.showerror(
                "CRITICAL: Ramp Error — HV OFF UNCONFIRMED",
                f"{crit_msg}\n\nRamp error: {err_text}\n{shutdown_msg}")

    def _apply_stopped_ui(self, confirmed, shutdown_msg=""):
        """Update status widgets honestly after shutdown completes."""
        if confirmed:
            self._set_indicator(on=False)
            self.applied_v_label.config(text="Set Voltage: --- V")
        else:
            self.indicator_canvas.itemconfig(
                self.indicator_circle, fill=self.CLR_ACCENT_RED)
            self.indicator_label.config(
                text="HV OFF UNCONFIRMED!", fg=self.CLR_ACCENT_RED)
            self.applied_v_label.config(
                text="HV OFF UNCONFIRMED — CHECK FRONT PANEL!")
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        self.voltage_entry.config(state='normal')
        self.scan_button.config(state='normal')
        self.keithley_combobox.config(state='readonly')

    def stop_polling(self, from_user=True):
        """Non-blocking stop: signals worker to ramp down & close, then polls completion."""
        if not self.is_running:
            return
        self.is_running = False
        self._stopping = True
        self._stop_from_user = from_user
        self._shutdown_result = None

        stop_ev = getattr(self, 'stop_event', None)
        if stop_ev is not None:
            stop_ev.set()
        if self.timer_job:
            try:
                self.root.after_cancel(self.timer_job)
            except Exception:
                pass
            self.timer_job = None

        self.stop_button.config(state='disabled')
        self.indicator_label.config(text="STOPPING...", fg=self.CLR_ACCENT_GOLD)
        self.applied_v_label.config(text="Stopping (ramping to 0 V)...")
        self.log("Stop requested — ramping voltage safely to 0 V...")

        ramp_t = getattr(self, 'ramp_thread', None)
        if ramp_t is None or not ramp_t.is_alive():
            # Ramp already finished (holding steady bias): perform ramp-down
            # and close in a background thread so Tk stays responsive.
            local_queue = getattr(self, 'ui_queue', None)
            if local_queue is None:
                local_queue = queue.Queue()
                self.ui_queue = local_queue

            def _shutdown_worker():
                if self.backend is not None:
                    confirmed, msg = self.backend.close_instruments(
                        on_step=lambda v: local_queue.put(("STEP_DOWN", v)))
                else:
                    confirmed, msg = True, "No backend connected."
                local_queue.put(("STOPPED", confirmed, msg))

            self.ramp_thread = threading.Thread(
                target=_shutdown_worker, daemon=True)
            self.ramp_thread.start()

        self._stop_deadline = time.time() + 20.0
        self._schedule_queue_poll()
        self._stop_poll_job = self.root.after(100, self._poll_worker_stopped)

    def _poll_worker_stopped(self):
        """Main-thread poller waiting for ramp/shutdown worker without blocking Tk."""
        self._stop_poll_job = None
        self._process_queue()
        if not getattr(self, '_stopping', False):
            return
        ramp_t = getattr(self, 'ramp_thread', None)
        if (ramp_t is not None and ramp_t.is_alive()
                and time.time() < self._stop_deadline):
            self._stop_poll_job = self.root.after(100, self._poll_worker_stopped)
            return
        if (ramp_t is None or not ramp_t.is_alive()) and self._shutdown_result is None:
            if self.backend is not None and (
                    self.backend.is_connected or self.backend.keithley is not None):
                # Rare race: ramp worker finished right as Stop was pressed.
                local_queue = self.ui_queue

                def _late_shutdown_worker():
                    confirmed, msg = self.backend.close_instruments(
                        on_step=lambda v: local_queue.put(("STEP_DOWN", v)))
                    local_queue.put(("STOPPED", confirmed, msg))

                self.ramp_thread = threading.Thread(
                    target=_late_shutdown_worker, daemon=True)
                self.ramp_thread.start()
                self._stop_poll_job = self.root.after(100, self._poll_worker_stopped)
                return
        if ramp_t is not None and ramp_t.is_alive():
            self.log(
                "CRITICAL: Ramp/shutdown worker did not exit within timeout! "
                "HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — TURN OFF KEITHLEY 6517B MANUALLY!")
            self._shutdown_result = (
                False,
                "Worker timed out before shutdown completed; HV OFF UNCONFIRMED.",
            )
        self._finalize_stop()

    def _finalize_stop(self):
        """Finalize UI on Tk main thread after worker has finished shutting down."""
        # Drain any last queue messages from the worker before reading result.
        self._process_queue()
        self._stopping = False
        if getattr(self, '_queue_job', None) is not None:
            try:
                self.root.after_cancel(self._queue_job)
            except Exception:
                pass
            self._queue_job = None

        elapsed = int(time.time() - self.start_time) if self.start_time else 0
        h, rem = divmod(elapsed, 3600)
        m, s = divmod(rem, 60)
        self.log(
            f"Voltage applied for a total of {h:02d}:{m:02d}:{s:02d}.")

        if self._shutdown_result is not None:
            confirmed, shutdown_msg = self._shutdown_result
        elif self.backend is not None and (
                self.backend.is_connected or self.backend.keithley is not None):
            confirmed, shutdown_msg = self.backend.close_instruments()
        elif self.backend is not None:
            confirmed = getattr(self.backend, 'last_shutdown_confirmed', False)
            shutdown_msg = getattr(self.backend, 'last_shutdown_message', '')
        else:
            confirmed, shutdown_msg = True, "No instrument connected."

        if confirmed:
            self.log("Voltage ramped to 0 V and OFF. Instrument connection closed.")
        else:
            crit_msg = (
                "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!"
            )
            self.log(crit_msg)
            if shutdown_msg:
                self.log(f"Shutdown details: {shutdown_msg}")

        self._apply_stopped_ui(confirmed, shutdown_msg)

        if self._close_after_stop:
            if not confirmed:
                messagebox.showerror(
                    "CRITICAL: High Voltage Warning",
                    "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                    "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!\n\n"
                    f"{shutdown_msg}")
            self.root.destroy()
            return

        if not confirmed:
            messagebox.showerror(
                "CRITICAL: High Voltage Warning",
                "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!\n\n"
                f"{shutdown_msg}")
        elif self._stop_from_user:
            messagebox.showinfo(
                "Info",
                "Voltage ramped to 0 V, turned OFF, and instrument disconnected.")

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
                # Attempt to find a likely candidate for the Keithley (exact GPIB primary address)
                for res in resources:
                    parts = res.split("::")
                    if (len(parts) == 3 and parts[0].upper().startswith("GPIB")
                            and parts[1] in ("27", "26", "25")):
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

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno(
                    "Exit", "Voltage is currently ON. Turn it OFF and exit?"):
                # Defer destroy to _finalize_stop so the worker ramps down
                # cleanly without deadlocking the Tk main thread.
                self._close_after_stop = True
                self.stop_polling(from_user=False)
        elif getattr(self, '_stopping', False):
            self._close_after_stop = True
        else:
            if self.backend and (self.backend.is_connected or self.backend.keithley):
                confirmed, msg = self.backend.close_instruments()
                if not confirmed:
                    messagebox.showerror(
                        "CRITICAL: High Voltage Warning",
                        "CRITICAL: HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED — "
                        "TURN OFF KEITHLEY 6517B MANUALLY AT THE FRONT PANEL!\n\n"
                        f"{msg}")
            self.root.destroy()


def main():
    root = tk.Tk()
    VoltagePolling_GUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()