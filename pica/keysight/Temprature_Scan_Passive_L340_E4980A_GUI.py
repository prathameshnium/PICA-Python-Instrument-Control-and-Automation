"""
Module:             Temprature_Scan_Passive_L340_E4980A_GUI.py
Purpose:            GUI module for Temperature-Dependent Dielectric
                    Measurement (Keysight E4980A + Lakeshore 340), the
                    Lakeshore used as a PASSIVE thermometer only.
                    Port of Temprature_Scan_Passive_E4980A_GUI.py
                    (Lakeshore 350) to the Model 340 command set.
Original Authors:   Prathamesh Deshmukh (template programs)
Version:            V: 1.4 (same E4980A logic, hardening and unattended
                    policy as the 350 version; only the Lake Shore side
                    changed, see below)

What is different from the Model 350 version, and why
-----------------------------------------------------
  * RANGE takes no output number on a 340: "RANGE 0" turns the (Loop 1)
    heater off, "RANGE?" reads it back.  The 350 form "RANGE 1,0" is a
    syntax error on a 340.                       (340 manual, printed 9-40/9-41)
  * HTR? takes no argument on a 340 and always reports Loop 1 in percent.
                                                 (printed 9-33)
  * No *RST, ever.  On a 340 "*RST sets controller parameters to power-up
    settings" (printed 9-24): it can change the control loop, setpoint and
    ramp.  The 350 version already avoided *RST in passive mode; here only
    *CLS is sent.
  * The "Set Range to Zero" box became "Turn heater OFF at start (RANGE 0)",
    still ON by default.  When ticked the monitor sends "RANGE 0" once,
    reads "RANGE?" back and refuses to start if the readback is not 0.
    When unticked the heater is left exactly as found.  The heater is never
    touched at Stop or on window close (the 350 version sent RANGE 1,0 at
    close when the box was ticked); only the hardcoded 400 K kill switch
    sends RANGE 0 later, exactly as before.
  * The sensor input is selectable (default A; B on a base Model 340; C and
    D only with the 3462 option card).  The 350 version fixed it to A.
  * RDGST? <input> (printed 9-41) is read with every temperature sample.  A
    non-zero status (invalid, old, under/over range, units zero/overrange)
    is logged with the sample and written to the T-log so a 0.000 K row is
    never mistaken for a real reading.
  * The identity-aware scan accepts an address as the Lakeshore only if
    *IDN? contains MODEL340 (case-insensitive, spaces ignored) and prefers
    the lab's address ::19:: (since 3 Sep 2026).  Start refuses anything
    that does not answer as a Model 340.  No CSET/CMODE/CLIMIT: the loop is
    never enabled or configured by a passive module.

Model 340 commands used (User's Manual, Chapter 9):
  *IDN?          LSCI,MODEL340,<serial>,<firmware>
  *CLS           clear status registers
  RANGE 0        heater off (Loop 1)          RANGE?  -> n     (9-40/9-41)
  HTR?           Loop 1 heater output, %      (no argument)    (9-33)
  KRDG? <input>  kelvin reading
  RDGST? <input> reading status bit weighting                  (9-41)
"""

# ===============================================================================
# IMPORTS  (union of both source programs)
# ===============================================================================

import tkinter as tk
from tkinter import (
    ttk, Label, Entry, LabelFrame, filedialog, messagebox,
    scrolledtext, Canvas,
)
import threading
import queue
import os
import time
import ctypes
import math
import platform
import traceback
import atexit
from datetime import datetime
from collections import deque
import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.gridspec as gridspec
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


# --- winsound for unattended-run alerts (Windows; optional) ---
try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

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

# --- PyVISA for instrument communication ---
try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False


# ===============================================================================
# UTILITY LAUNCH FUNCTIONS  (verbatim from source programs)
# ===============================================================================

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
            script_dir, "..", "utils", "PlotterUtil_GUI.py")
        if not os.path.exists(plotter_path):
            messagebox.showerror(
                "File Not Found",
                f"Plotter utility not found at expected path:\n{plotter_path}")
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(
            script_dir, "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found",
                f"GPIB Scanner not found at expected path:\n{scanner_path}")
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch GPIB Scanner: {e}")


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
# BACKEND: LAKESHORE 340  (passive: queries only, plus one optional RANGE 0)
# ===============================================================================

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


def is_model_340_idn(idn):
    """True when an *IDN? reply names a Model 340 (spaces/case ignored)."""
    return "MODEL340" in str(idn).upper().replace(' ', '')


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


class Lakeshore340_Backend:
    """Passive monitor for the Lake Shore Model 340.

    The only command that changes anything is the optional "RANGE 0" sent
    once at start when the operator has asked for the heater to be turned
    off (and the same RANGE 0 from the hardcoded kill switch). Everything
    else is a query.  Nothing is sent at close.
    """

    MODEL_TOKENS = ("MODEL340", "MODEL 340")

    def __init__(self, visa_address):
        self.instrument = None
        rm = pyvisa.ResourceManager()
        inst = rm.open_resource(visa_address)
        try:
            inst.timeout = 10000
            # The 340 answers with <CR><LF> and EOI by default (IEEE command,
            # printed 9-33); '\n' as read terminator is what the lab's 340
            # modules use and it works.
            inst.read_termination = '\n'
            inst.write_termination = '\n'
            self.idn = inst.query('*IDN?').strip()
            self.instrument = inst
            print(f"Lakeshore Connected: {self.idn}")
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            self.instrument = None
            raise

    def is_model_340(self):
        idn = self.idn.upper().replace(' ', '')
        return any(tok.replace(' ', '') in idn for tok in self.MODEL_TOKENS)

    def configure_for_monitoring(self, heater_off=True):
        """Clear the status registers; optionally turn the heater off.

        No *RST: on a 340 that resets loop, setpoint and ramp settings.
        Returns the heater range read back after configuration.
        """
        self.instrument.write('*CLS')
        time.sleep(0.2)
        if heater_off:
            self.instrument.write('RANGE 0')
            time.sleep(0.3)
        rng = self.get_heater_range()
        if heater_off and rng != 0:
            raise RuntimeError(
                f"Sent RANGE 0 but RANGE? reads back {rng}. Heater is NOT off. "
                "Check the front panel (Remote/Local) and try again.")
        return rng

    def get_heater_range(self):
        """RANGE? -> 0 (off) .. 5.  No output argument on a 340."""
        return int(float(self.instrument.query('RANGE?').strip()))

    def heater_off(self):
        """RANGE 0, verified with RANGE?.  Used by the 400 K kill switch."""
        self.instrument.write('RANGE 0')
        time.sleep(0.3)
        rng = self.get_heater_range()
        if rng != 0:
            raise RuntimeError(
                f"Sent RANGE 0 but RANGE? reads back {rng}. Heater is NOT off.")

    def get_heater_output(self):
        """HTR? -> Loop 1 heater output in percent.  No argument on a 340."""
        return float(self.instrument.query('HTR?').strip())

    def get_temperature(self, sensor='A'):
        """KRDG? <input> -> kelvin."""
        return float(self.instrument.query(f'KRDG? {sensor}').strip())

    def get_reading_status(self, sensor='A'):
        """RDGST? <input> -> bit-weighted status (0 = good)."""
        return int(float(self.instrument.query(f'RDGST? {sensor}').strip()))

    def close(self):
        """Closes the connection to the instrument, changing nothing."""
        if self.instrument:
            try:
                self.instrument.close()
            except Exception as e:
                print(f"Warning: Issue during Lakeshore shutdown: {e}")
            finally:
                self.instrument = None


# ===============================================================================
# BACKEND: KEYSIGHT E4980A LCR  (verbatim from freq-scan program)
# ===============================================================================

class LCR_Backend:
    """Handles all SCPI communication with the Keysight E4980A."""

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
        """Configures the instrument for a multi-frequency R-X measurement."""
        print("\n--- [Backend] Initializing Keysight E4980A ---")
        self.params = p
        if not self.rm:
            raise ConnectionError("VISA Resource Manager unavailable.")

        inst = self.rm.open_resource(p["lcr_visa"])
        idn_verified = False
        try:
            # 15 s: LONG-aperture point time is < 1 s, so this is generous
            # while letting the retry-forever loop detect a hung bus quickly.
            inst.timeout = 15000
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
            v_ac_max   = min(2.0, 20.0 if self.has_opt001 else 2.0)

            if abs(p["dc_bias"]) > v_bias_max:
                raise ValueError(f"|DC Bias| > {v_bias_max} V safety limit.")
            if not (0 < p["ac_bias"] <= v_ac_max):
                raise ValueError(
                    f"AC level outside 0-{v_ac_max} Vrms safety limit.")

            # --- Instrument configuration ---
            inst.write("*RST; *CLS")
            time.sleep(1.0)
            inst.write(":DISP:ENAB ON")
            time.sleep(0.2)

            inst.write(":FUNC:IMP RX")
            inst.write(f":APER {p['aper']}")
            inst.write(":FUNC:IMP:RANG:AUTO ON")
            time.sleep(0.2)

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
            time.sleep(0.5)

            inst.write(":TRIG:SOUR BUS")
            inst.write(":INIT:CONT ON")
            time.sleep(0.2)

            # --- Conditional DC Bias Handling ---
            if abs(p["dc_bias"]) < 1e-9:
                inst.write(":BIAS:VOLT 0")
                inst.write(":BIAS:STAT OFF")
            else:
                inst.write(":BIAS:VOLT 0")
                inst.write(":BIAS:STAT ON")
                time.sleep(0.5)
                if self.has_opt001:
                    print(f"  Ramping DC Bias to {p['dc_bias']} V...")
                    self.safe_ramp_dc_bias(p["dc_bias"])
                else:
                    if p["dc_bias"] not in (1.5, 2.0):
                        raise ValueError(
                            "Without Option 001, DC bias must be 0, 1.5 or 2 V.")
                    inst.write(f":BIAS:VOLT {p['dc_bias']}")
                    time.sleep(1.0)

            self._check_errors("configuration")
            self._last_point_at = time.monotonic()
            print(f"  Connected & configured (RX mode): {idn}")
        except Exception:
            if idn_verified:
                try:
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

    # LCR-IDLE-1. Seconds without a point after which the mode is asked again;
    # after a failed point it is always asked.
    RECHECK_IDLE_S = 10.0
    _last_point_at = None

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
        """Set frequency, settle, trigger one measurement, fetch R, X, status."""
        if not self.instrument:
            raise ConnectionError("Instrument is not connected.")
        self._check_after_wait()
        self._last_point_at = -math.inf          # stays so if this point fails
        self.instrument.write(f":FREQ {freq}")
        time.sleep(delay)
        if delay >= self.RECHECK_IDLE_S:
            self._check_after_wait()
        self.instrument.write(":TRIG:IMM")
        self.instrument.query("*OPC?")  # Wait for operation complete
        vals = self.instrument.query_ascii_values(":FETC?")
        if len(vals) < 3:        # always R, X, status (User's Guide p. 264)
            raise ValueError(f"incomplete :FETC? reply {vals!r}")
        R, X, status = vals[0], vals[1], int(vals[2])
        self._last_point_at = time.monotonic()
        return R, X, status

    def close_instrument(self):
        print("--- [Backend] Closing LCR instrument connection. ---")
        inst = self.instrument
        if not inst:
            return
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


# Wait before the second reading that must confirm one at/above 400 K
KILL_CONFIRM_WAIT_S = 0.3


def read_checked_temperature(lakeshore, sensor):
    """KRDG? that counts only if RDGST? calls the reading good (0)."""
    temp = lakeshore.get_temperature(sensor)
    if lakeshore.get_reading_status(sensor):
        return float('nan')
    return temp


def recheck_high_reading(temp, read_again):
    """Second look at a reading at/above the 400 K limit, so that one false
    reading does not end the run. Returns the temperature to use.

    Only a clear second reading below the limit replaces the first. A
    dropout (0 K), a sensor fault or a read that fails says nothing about
    the sample, so the first reading stays and the safety kill follows.
    """
    limit = Combined_Backend.SAFETY_KILL_TEMP_K
    if not temp >= limit:
        return temp
    time.sleep(KILL_CONFIRM_WAIT_S)
    try:
        again = read_again()
    except Exception as e:
        print(f"Second reading failed: {e}")
        return temp
    return again if 0 < again < limit else temp


# ===============================================================================
# BACKEND: COMBINED  (Appendix A.1 — per-point temperature binding)
#                  +  PASSIVE init + hardcoded 400 K safety kill switch
# ===============================================================================

class Combined_Backend:
    """Manages the Lakeshore 340 (read-only / passive) and the Keysight E4980A."""

    # HARDCODED SAFETY KILL SWITCH — do not expose in UI
    SAFETY_KILL_TEMP_K = 400.0
    partial_cycle = None      # sweep in progress, kept if the link is lost
    kill_heater_confirmed = None

    def __init__(self):
        self.lakeshore = None
        self.lcr = LCR_Backend()
        self.params = {}
        self.kill_heater_confirmed = None

    def initialize_instruments(self, parameters):
        self.params = parameters
        self.kill_heater_confirmed = None
        print("\n--- [Backend] Initializing Instruments (PASSIVE mode) ---")
        self.lakeshore = Lakeshore340_Backend(parameters['lakeshore_visa'])
        if not self.lakeshore.is_model_340():
            idn = self.lakeshore.idn
            self.lakeshore.close()
            self.lakeshore = None
            raise ConnectionError(
                f"'{parameters['lakeshore_visa']}' answered '{idn}', which is "
                "not a Lake Shore Model 340. Refusing to send RANGE 0 to an "
                "unknown instrument. Pick the right address.")

        # NOTE: *CLS only. No *RST (on a 340 it resets loop, setpoint and
        # ramp), no CSET/CMODE, no RAMP, no SETP: a passive module never
        # configures the control loop.
        try:
            rng = self.lakeshore.configure_for_monitoring(
                heater_off=parameters['zero_range'])
            if parameters['zero_range']:
                # RANGE 0 => Loop 1 heater OFF, verified with RANGE? (340 manual
                # printed 9-40/9-41). Fully passive from here on.
                print("  Heater turned OFF (RANGE 0 sent, RANGE? = 0). Fully passive.")
            else:
                print(f"  Heater left as found: RANGE? = {rng} "
                      f"({'off' if rng == 0 else 'ON'}).")

            self.lcr.initialize_instrument(parameters)
        except Exception:
            try:
                self.lakeshore.close()
            except Exception:
                pass
            self.lakeshore = None
            raise

    def check_safety_kill(self, temperature_k):
        """Hardcoded kill switch: force heater OFF at/above 400 K.
        Always fires, regardless of the zero-range checkbox."""
        if math.isfinite(temperature_k) and temperature_k >= self.SAFETY_KILL_TEMP_K:
            killed = False
            for attempt in range(3):
                try:
                    self.lakeshore.heater_off()   # RANGE 0, verified
                    killed = True
                    break
                except Exception as e:
                    print(f"Kill attempt {attempt+1} failed: {e}")
                    time.sleep(0.5)
            self.kill_heater_confirmed = killed
            if killed:
                print(f"!!! SAFETY KILL: T={temperature_k:.3f} K. "
                      "Heater turned OFF.")
            else:
                print(f"!!! CRITICAL: SAFETY KILL UNCONFIRMED at "
                      f"T={temperature_k:.3f} K — TURN OFF HEATER MANUALLY! !!!")
            return True
        return False

    def measure_frequency_sweep(self, frequencies, delay, stop_event=None):
        """
        Appendix A.1 — CRITICAL:
        Reads Lakeshore temperature INSIDE the frequency loop so every
        single data point is bound to the exact temperature at which it
        was measured.  No cycle-average temperature is computed.

        Model 340: RDGST? <input> is read right after every KRDG?.  A
        non-zero status is collected in 'reading_status' (one entry per
        affected point) so the GUI can log it beside the sample; the last
        status of the sweep goes into the T-log.

        If the link is lost mid-sweep the exception goes to the caller and
        the points already measured stay in partial_cycle (see
        take_partial_cycle).
        """
        self.partial_cycle = None
        sensor = self.params.get('sensor', 'A')
        htr = self.lakeshore.get_heater_output()      # HTR?, no argument
        points = []
        reading_status = []
        false_high = []       # (rejected K, second K), for the console
        cycle = {'heater': htr, 'points': points,
                 'reading_status': reading_status,
                 'last_reading_status': 0, 'false_high': false_high}
        self.partial_cycle = cycle
        for f in frequencies:
            if stop_event is not None and stop_event.is_set():
                break                     # abort mid-sweep, cleanly
            first = self.lakeshore.get_temperature(sensor)
            last_status = self.lakeshore.get_reading_status(sensor)
            if last_status:
                reading_status.append((first, f, last_status))
            temp = recheck_high_reading(      # T for THIS point
                first,
                lambda: read_checked_temperature(self.lakeshore, sensor))
            if temp < first:
                false_high.append((first, temp))
                last_status = 0        # the reading used is a good one
            if math.isfinite(temp) and temp >= self.SAFETY_KILL_TEMP_K:
                self.check_safety_kill(temp)
                points.append((temp, f, float('nan'), float('nan'), -1))
                cycle['last_reading_status'] = last_status
                break
            R, X, status = self.lcr.perform_measurement(f, delay)
            points.append((temp, f, R, X, status))
            cycle['last_reading_status'] = last_status
        self.partial_cycle = None
        cycle['wall_time'] = datetime.now()
        return cycle

    def take_partial_cycle(self):
        """The sweep a lost link cut short, once; None if there is none."""
        cycle, self.partial_cycle = self.partial_cycle, None
        if cycle is not None:
            cycle['wall_time'] = datetime.now()
        return cycle

    def reconnect(self):
        """Close both sessions and re-initialize from the stored params.
        Used by the worker's retry-forever loop after a comm failure;
        re-init restores the full LCR configuration (RX mode, aperture,
        ALC, corrections, bias re-ramp) even after an instrument
        power-cycle."""
        try:
            self.close_instruments()
        except Exception as e:
            print(f"  Pre-reconnect cleanup warning: {e}")
        self.initialize_instruments(self.params)

    def close_instruments(self):
        print("\n--- [Backend] Closing all instrument connections. ---")
        try:
            if self.lakeshore:
                if self.kill_heater_confirmed is False:
                    try:
                        self.lakeshore.heater_off()
                        self.kill_heater_confirmed = True
                        print("  Safety kill retry at close succeeded: "
                              "Heater turned OFF.")
                    except Exception as e:
                        print(f"  CRITICAL: Safety kill retry at close "
                              f"FAILED: {e} — TURN OFF HEATER MANUALLY!")
                self.lakeshore.close()
        finally:
            self.lcr.close_instrument()


# ===============================================================================
# FRONT END (GUI)
# ===============================================================================

class Integrated_CT_GUI:
    """
    Main GUI application for Temperature-Dependent Dielectric Measurement.
    Combines Lakeshore 340 temperature sensing with E4980A multi-frequency
    LCR measurement.  The Lakeshore is treated as a PASSIVE temperature
    sensor; the heater is never ramped or setpoint-driven from this GUI.
    A hardcoded 400 K safety kill switch always forces RANGE 0.
    Built for unattended multi-day runs: comm errors auto-reconnect
    forever, every data row is fsync'd to disk immediately, and heating/
    cooling direction is never assumed — whatever temperature profile is
    thrown at it is recorded as-is.
    """

    PROGRAM_VERSION = "1.4"
    LOGO_SIZE = 110
    CONSOLE_MAX_LINES = 2000   # bound console growth on multi-day runs
    PLOT_MAX_POINTS = 10000    # halve plot buffers at this size (if enabled)

    # SetThreadExecutionState flags (Windows keep-awake during a run)
    ES_CONTINUOUS      = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    # --- Default frequency list (Section 4 of original instructions) ---
    DEFAULT_FREQS = (
        "1000, 2000, 3000, 5000, 7000, 10000, 25000, 50000, "
        "70000, 90000, 100000, 120000, 150000, 170000, 200000, "
        "250000, 500000, 1000000, 1500000, 2000000"
    )

    # --- Appendix A.2: exact 19-column header (Temperature + 18 derived) ---
    DATA_HEADER = (
        "Temperature\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\t"
        "theta\tchi\tR(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\t"
        "Cp''\tCs''"
    )

    # --- Robust logo path finding (fixes missing logo issue) ---
    LOGO_FILE_PATH = _pica_logo_path()

    # --- Theme constants (identical to both source programs) ---
    CLR_BG_DARK     = '#B8A392'
    CLR_HEADER      = '#E5DCD3'
    CLR_FG_LIGHT    = '#2C2825'
    CLR_TEXT_DARK   = '#1A1A1A'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_ACCENT_GREEN= '#B68B6E'
    CLR_ACCENT_RED  = '#BA6B5E'
    CLR_CONSOLE_BG  = '#E5DCD3'
    CLR_GRAPH_BG    = '#F4EFEA'
    FONT_SIZE_BASE  = 11
    FONT_BASE       = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SUB_LABEL  = ('Segoe UI', FONT_SIZE_BASE - 2)
    FONT_TITLE      = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_CONSOLE    = ('Consolas', 10)

    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    # ------------------------------------------------------------------
    def __init__(self, root):
        self.root = root
        self.root.title(
            "E4980A & L340: Dielectric vs. Temperature (Passive T-Monitor)")
        self.root.geometry("1600x980")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 880)

        # --- State flags ---
        self.is_running = False
        self.is_stabilizing = False   # retained but always False (legacy)
        self._stopping = False          # re-entrancy guard for stop
        self._close_after_stop = False  # destroy window once worker exits
        self.start_time = None
        self._last_draw_time = 0.0
        self._redraw_interval = 1.0    # seconds; 1 Hz is ample at 1-2 K/min

        # --- Backend ---
        self.backend = Combined_Backend()
        atexit.register(self.backend.close_instruments)

        # --- File / frequency state ---
        self.file_location_path = ""
        self.frequencies = []
        self.freq_filepaths = {}
        self.t_log_path = None
        self.plot_freq = None

        # Rows that failed to reach disk (network share / disk hiccup);
        # retried every cycle so measured data is never silently dropped.
        self._pending_rows = deque()
        self._write_error_logged = False

        # --- Data storage (Appendix A.4: keyed per frequency) ---
        # Plain lists: when plot thinning is enabled they are halved in
        # place at PLOT_MAX_POINTS (plot-only; files keep every point).
        self.data_storage = {
            'time': [],
            'temperature': [],
            'cp': {},   # {freq: {'T': list, 'v': list}}
            'g':  {},   # {freq: {'T': list, 'v': list}}
        }

        # --- UI variables ---
        # Y-scale mode: 'auto' uses decade-snapped log when the data
        # spans >= 1 decade and linear otherwise; 'log'/'linear' force it.
        self.y_scale_var = tk.StringVar(value="auto")
        self.logo_image = None

        # Decade log autoscale state (LabVIEW-style): current snapped
        # y-limits per axis key ("cp" / "g")
        self._decade_ylims = {}

        # --- Threading ---
        self.data_queue = queue.Queue()
        self.measurement_thread = None
        self.stop_event = threading.Event()

        # --- Build the GUI ---
        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    # ==================================================================
    # STYLES
    # ==================================================================
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TCheckbutton', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TLabelframe', background=self.CLR_BG_DARK,
                        bordercolor=self.CLR_HEADER, borderwidth=1)
        style.configure('TLabelframe.Label', background=self.CLR_BG_DARK,
                        foreground=self.CLR_ACCENT_GOLD, font=self.FONT_TITLE)
        style.configure('TButton', font=self.FONT_BASE, padding=(10, 9),
                        foreground=self.CLR_ACCENT_GOLD,
                        background=self.CLR_HEADER,
                        borderwidth=0, focusthickness=0, focuscolor='none')
        style.map('TButton',
                  background=[('active', self.CLR_ACCENT_GOLD),
                              ('hover',  self.CLR_ACCENT_GOLD)],
                  foreground=[('active', self.CLR_TEXT_DARK),
                              ('hover',  self.CLR_TEXT_DARK)])
        style.configure('Start.TButton', font=self.FONT_BASE,
                        padding=(10, 9),
                        background=self.CLR_ACCENT_GREEN,
                        foreground=self.CLR_TEXT_DARK)
        style.map('Start.TButton',
                  background=[('active', '#8AB845'),
                              ('hover',  '#8AB845')])
        style.configure('Stop.TButton', font=self.FONT_BASE,
                        padding=(10, 9),
                        background=self.CLR_ACCENT_RED,
                        foreground=self.CLR_FG_LIGHT)
        style.map('Stop.TButton',
                  background=[('active', '#D63C2A'),
                              ('hover',  '#D63C2A')])

        mpl.rcParams['font.family'] = 'Segoe UI'
        mpl.rcParams['font.size'] = self.FONT_SIZE_BASE
        mpl.rcParams['axes.titlesize'] = self.FONT_SIZE_BASE + 4
        mpl.rcParams['axes.labelsize'] = self.FONT_SIZE_BASE + 2

        # Prevent mousewheel scroll bleed from accidentally changing dropdown/spinbox values
        for _cls in ("TCombobox", "TSpinbox"):
            for _seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.root.unbind_class(_cls, _seq)

    # ==================================================================
    # LAYOUT
    # ==================================================================
    def create_widgets(self):
        self.create_header()

        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        # --- Left panel (scrollable) ---
        # FIX: pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)

        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)

        canvas = Canvas(left_panel_container, bg=self.CLR_BG_DARK,
                        highlightthickness=0)
        scrollbar = ttk.Scrollbar(left_panel_container,
                                  orient="vertical",
                                  command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=scrollable_frame,
                             anchor="nw")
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

        self.create_info_frame(scrollable_frame).pack(
            fill='x', padx=10, pady=5)
        self.create_input_frame(scrollable_frame).pack(
            fill='x', padx=10, pady=5)
        self.create_console_frame(scrollable_frame).pack(
            fill='both', expand=True, padx=10, pady=5)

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

    # ------------------------------------------------------------------
    def create_header(self):
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')

        Label(header_frame,
              text="E4980A & L340: Dielectric vs. Temperature (Passive T-Monitor)",
              bg=self.CLR_HEADER, fg=self.CLR_ACCENT_GOLD,
              font=font_title_main).pack(side='left', padx=20, pady=10)

        ttk.Button(header_frame, text="📈",
                   command=launch_plotter_utility,
                   width=3).pack(side='right', padx=10, pady=5)
        ttk.Button(header_frame, text="📟",
                   command=launch_gpib_scanner,
                   width=3).pack(side='right', padx=(0, 5), pady=5)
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
            command=lambda: launch_visa_scanner(needed=('Keysight E4980A', 'Lakeshore 340'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(header_frame, text=f"Version: {self.PROGRAM_VERSION}",
              bg=self.CLR_HEADER, fg=self.CLR_FG_LIGHT,
              font=self.FONT_SUB_LABEL).pack(
                  side='right', padx=20, pady=10)

    # ------------------------------------------------------------------
    def create_info_frame(self, parent):
        frame = LabelFrame(parent, text='Information', relief='groove',
                           bg=self.CLR_BG_DARK, fg=self.CLR_FG_LIGHT,
                           font=self.FONT_TITLE)
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(frame, width=self.LOGO_SIZE,
                             height=self.LOGO_SIZE,
                             bg=self.CLR_BG_DARK, highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3,
                         padx=(15, 10), pady=10)

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                              RESAMPLE_FILTER)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    self.LOGO_SIZE / 2, self.LOGO_SIZE / 2,
                    image=self.logo_image)
            except Exception:
                logo_canvas.create_text(
                    self.LOGO_SIZE / 2, self.LOGO_SIZE / 2,
                    text="LOGO\nERROR", font=self.FONT_BASE,
                    fill=self.CLR_FG_LIGHT, justify='center')
        else:
            logo_canvas.create_text(
                self.LOGO_SIZE / 2, self.LOGO_SIZE / 2,
                text="LOGO\nMISSING", font=self.FONT_BASE,
                fill=self.CLR_FG_LIGHT, justify='center')

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 6, 'bold')
        ttk.Label(frame, text="UGC-DAE Consortium for Scientific Research",
                  font=institute_font,
                  background=self.CLR_BG_DARK).grid(
                      row=0, column=1, padx=10, pady=(10, 0), sticky='sw')
        ttk.Label(frame, text="Mumbai Centre",
                  font=institute_font,
                  background=self.CLR_BG_DARK).grid(
                      row=1, column=1, padx=10, sticky='nw')

        ttk.Separator(frame, orient='horizontal').grid(
            row=2, column=1, sticky='ew', padx=10, pady=8)

        details_text = (
            "Program Name: Dielectric vs. Temperature (Passive T-Monitor)\n"
            "Instruments: Lakeshore 340 (read-only), Keysight E4980A\n"
            "Inputs: A, B (C, D with 3462 option card)\n"
            "Function: FUNC:IMP RX, multi-frequency scan per T point\n"
            "Safety: hardcoded 400 K heater kill switch (RANGE 0)")
        ttk.Label(frame, text=details_text, justify='left').grid(
            row=3, column=0, columnspan=2, padx=15, pady=(0, 10),
            sticky='w')

        return frame

    # ------------------------------------------------------------------
    def create_input_frame(self, parent):
        frame = LabelFrame(parent, text='Experiment Parameters',
                           relief='groove',
                           bg=self.CLR_BG_DARK, fg=self.CLR_FG_LIGHT,
                           font=self.FONT_TITLE)
        for i in range(2):
            frame.grid_columnconfigure(i, weight=1)

        self.entries = {}
        pady_val = (5, 5)
        padx_val = 10
        r = 0

        # --- Sample Name (span 2) ---
        Label(frame, text="Sample Name:").grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=pady_val, sticky='w')
        r += 1
        self.entries["Sample Name"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=(0, 10), sticky='ew')
        r += 1

        # --- AC Bias | DC Bias ---
        Label(frame, text="AC Bias Voltage (V):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="DC Bias Voltage (V):").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.entries["AC Bias"] = Entry(frame, font=self.FONT_BASE)
        self.entries["AC Bias"].insert(0, "1.0")
        self.entries["AC Bias"].grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        self.entries["DC Bias"] = Entry(frame, font=self.FONT_BASE)
        self.entries["DC Bias"].insert(0, "0.0")
        self.entries["DC Bias"].grid(
            row=r, column=1, padx=(5, 10), pady=(0, 10), sticky='ew')
        r += 1

        # --- Delay | Aperture ---
        Label(frame, text="Delay per Freq (s):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="Aperture (:APER):").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.entries["Delay"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Delay"].insert(0, "0.1")
        self.entries["Delay"].grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        self.aper_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=["SHOR", "MED", "LONG"])
        self.aper_combobox.set("LONG")
        self.aper_combobox.grid(
            row=r, column=1, padx=(5, 10), pady=(0, 10), sticky='ew')
        r += 1

        # --- Checkbuttons: ALC, Corrections ---
        self.var_alc  = tk.BooleanVar(value=True)
        self.var_corr = tk.BooleanVar(value=True)
        ttk.Checkbutton(frame, text="Enable Auto Level Control (ALC)",
                        variable=self.var_alc).grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=2, sticky='w')
        r += 1
        ttk.Checkbutton(frame, text="Enable Open/Short Corrections",
                        variable=self.var_corr).grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=2, sticky='w')
        r += 1

        # --- Passive heater-off at start (Model 340: RANGE 0, no loop
        #     number, verified with RANGE?). ON by default: a passive
        #     monitor is normally started on a system that should be
        #     drifting freely, and the 340 keeps whatever heater range was
        #     last set through the keypad. ---
        self.var_zero_range = tk.BooleanVar(value=True)   # CHECKED by default
        self.heater_off_cb = ttk.Checkbutton(
            frame,
            text="Turn heater OFF at start (RANGE 0)",
            variable=self.var_zero_range)
        self.heater_off_cb.grid(
            row=r, column=0, columnspan=2, padx=padx_val, pady=2,
            sticky='w')
        r += 1

        # --- Sensor input (A/B standard; C/D with the 3462 option card) ---
        Label(frame, text="Sensor Input (KRDG?):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.sensor_var = tk.StringVar(value='A')
        self.sensor_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            textvariable=self.sensor_var, values=['A', 'B', 'C', 'D'])
        self.sensor_cb.grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        r += 1

        # --- Plot thinning for very long runs (plot-only; files keep all) ---
        self.var_plot_thin = tk.BooleanVar(value=False)   # OFF by default
        ttk.Checkbutton(
            frame,
            text="Thin plot points on long runs (halve when full)",
            variable=self.var_plot_thin).grid(
            row=r, column=0, columnspan=2, padx=padx_val, pady=2,
            sticky='w')
        r += 1

        # --- Cable Length ---
        Label(frame, text="Cable Length (m):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.cable_len_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=["0", "1", "2", "4"])
        self.cable_len_combobox.set("1")
        self.cable_len_combobox.grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        r += 1

        # --- Frequency list text box (Section 4) ---
        Label(frame, text="Frequencies (Hz, comma-separated):").grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=(5, 0), sticky='w')
        r += 1
        self.freq_text = tk.Text(frame, font=self.FONT_BASE,
                                 height=3, wrap='word')
        self.freq_text.insert('1.0', self.DEFAULT_FREQS)
        self.freq_text.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=(0, 10), sticky='ew')
        r += 1

        # --- Plot Frequency dropdown (Appendix A.4) ---
        Label(frame, text="Live Plot Frequency:").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.plot_freq_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='disabled')
        self.plot_freq_cb.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=(0, 10), sticky='ew')
        self.plot_freq_cb.bind(
            "<<ComboboxSelected>>", self._on_plot_freq_change)
        r += 1

        # --- Lakeshore VISA | LCR VISA ---
        Label(frame, text="Lakeshore VISA:").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="LCR (E4980A) VISA:").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.lakeshore_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.lakeshore_cb.grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        self.lcr_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.lcr_cb.grid(
            row=r, column=1, padx=(5, 10), pady=(0, 10), sticky='ew')
        r += 1

        # --- Scan for Instruments ---
        self.scan_button = ttk.Button(
            frame, text="Scan for Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=4, sticky='ew')
        r += 1

        # --- Browse Destination Folder ---
        self.file_button = ttk.Button(
            frame, text="Browse Destination Folder...",
            command=self._browse_file_location)
        self.file_button.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=4, sticky='ew')
        r += 1

        # --- Start | Stop ---
        self.start_button = ttk.Button(
            frame, text="Start Measurement",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=r, column=0, padx=padx_val, pady=(10, 10), sticky='ew')
        self.stop_button = ttk.Button(
            frame, text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton', state='disabled')
        self.stop_button.grid(
            row=r, column=1, padx=padx_val, pady=(10, 10), sticky='ew')

        return frame

    # ------------------------------------------------------------------
    def create_console_frame(self, parent):
        frame = LabelFrame(parent, text='Console Output', relief='groove',
                           bg=self.CLR_BG_DARK, fg=self.CLR_FG_LIGHT,
                           font=self.FONT_TITLE)
        self.console_widget = scrolledtext.ScrolledText(
            frame, state='disabled',
            bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE, wrap='word', bd=0, height=10)
        self.console_widget.pack(pady=5, padx=5, fill='both', expand=True)
        self.log("Console initialized. Configure parameters and scan "
                 "for instruments.")
        if not PYVISA_AVAILABLE:
            self.log("CRITICAL: PyVISA not found.")
        return frame

    # ------------------------------------------------------------------
    def create_graph_frame(self, parent):
        graph_container = LabelFrame(
            parent, text='Live Graphs', relief='groove',
            bg=self.CLR_GRAPH_BG, fg=self.CLR_BG_DARK,
            font=self.FONT_TITLE)
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)

        # --- Y-scale selector ---
        top_bar = tk.Frame(graph_container, bg=self.CLR_GRAPH_BG)
        top_bar.pack(side='top', fill='x', pady=(0, 5))
        scale_bar = tk.Frame(top_bar, bg=self.CLR_GRAPH_BG)
        scale_bar.pack(side='right', padx=5)
        tk.Label(scale_bar, text="Y scale:",
                 bg=self.CLR_GRAPH_BG).pack(side='left')
        for text, val in (("Auto", "auto"), ("Log", "log"),
                          ("Linear", "linear")):
            ttk.Radiobutton(scale_bar, text=text, value=val,
                            variable=self.y_scale_var,
                            command=self._on_y_scale_change).pack(
                side='left', padx=(8, 0))

        # --- Matplotlib figure with 3 axes ---
        self.figure = Figure(figsize=(8, 8), dpi=100,
                             facecolor=self.CLR_GRAPH_BG,
                             layout='constrained')
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)

        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0])
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1])

        # Main: Cp vs Temperature
        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED,
            marker='o', markersize=3, linestyle='-')
        self.ax_main.set_title("Cp vs. Temperature", fontweight='bold')
        self.ax_main.set_xlabel("Temperature (K)")
        self.ax_main.set_ylabel("Capacitance, Cp (F)")
        self.ax_main.grid(True, which="both", linestyle='--', alpha=0.6)

        # Sub 1: G vs Temperature
        self.line_sub1, = self.ax_sub1.plot(
            [], [], color=self.CLR_ACCENT_GOLD,
            marker='.', markersize=3, linestyle='-')
        self.ax_sub1.set_xlabel("Temperature (K)")
        self.ax_sub1.set_ylabel("Conductance, G (S)")
        self.ax_sub1.grid(True, linestyle='--', alpha=0.6)

        # Sub 2: Temperature vs Time
        self.line_sub2, = self.ax_sub2.plot(
            [], [], color=self.CLR_ACCENT_GREEN,
            marker='.', markersize=3, linestyle='-')
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Temperature (K)")
        self.ax_sub2.grid(True, linestyle='--', alpha=0.6)

        self.canvas.get_tk_widget().pack(
            fill=tk.BOTH, expand=True, padx=5, pady=5)

    # ==================================================================
    # IMPEDANCE CALCULATIONS  (verbatim from freq-scan program)
    # ==================================================================
    def calculate_impedance_parameters(self, f, R, X):
        """
        Calculates all 18 parameters from measured R (series resistance)
        and X (reactance).

        Complex impedance:  Z = R + jX
        Complex admittance: Y = 1/Z = (R - jX) / |Z|^2
                           G = Re(Y) = R / |Z|^2
                           B = Im(Y) = -X / |Z|^2

        Returns list of 18 values in DATA_HEADER column order:
            Q, D, G, B, Cp, Lp, Cs, Ls, |Z|, theta(rad), chi, Rs,
            theta(deg), Rp, 1/|Z|, omega, Cp'', Cs''
        """
        omega = 2 * np.pi * f
        omega_safe = omega if omega != 0 else 1e-20

        if (not math.isfinite(R) or not math.isfinite(X)
                or abs(R) >= E4980A_OVERLOAD_THRESHOLD
                or abs(X) >= E4980A_OVERLOAD_THRESHOLD):
            nan = float('nan')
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
            G = R / Z_mag_sq    # conductance (real part of Y)
            B = -X / Z_mag_sq   # susceptance (imaginary part of Y)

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

        D = G_safe / B_safe   # dissipation factor
        D_safe = D if D != 0 else 1e-20
        Q = 1.0 / D_safe

        theta_rad = math.atan2(X, R)
        theta_deg = math.degrees(theta_rad)

        chi = X       # reactance
        Rs = R        # series resistance (directly measured)

        Y_mag = 1.0 / Z_mag_safe

        # Complex capacitance C* = C' - jC''
        Cp_double_prime = G / omega_safe
        Cs_double_prime = D * Cs  # Corrected from Cp_double_prime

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

    # ==================================================================
    # FREQUENCY PARSING  (Section 4)
    # ==================================================================
    def _parse_frequencies(self):
        raw = self.freq_text.get('1.0', 'end').replace('\n', ' ')
        freqs = []
        for tok in raw.split(','):
            tok = tok.strip()
            if not tok:
                continue
            f = float(tok)
            if not (20 <= f <= 2e6):
                raise ValueError(
                    f"Frequency {f} Hz outside E4980A range "
                    f"(20 Hz - 2 MHz).")
            freqs.append(f)
        if not freqs:
            raise ValueError("Frequency list is empty.")
        return sorted(set(freqs))

    # ==================================================================
    # LOGGING
    # ==================================================================
    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        # Trim to the last CONSOLE_MAX_LINES: an unbounded Text widget is
        # the main cause of Tk slowdown/freeze on multi-day runs.
        try:
            line_count = int(
                self.console_widget.index('end-1c').split('.')[0])
            if line_count > self.CONSOLE_MAX_LINES:
                self.console_widget.delete(
                    '1.0', f'{line_count - self.CONSOLE_MAX_LINES + 1}.0')
        except tk.TclError:
            pass
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _set_keep_awake(self, enable):
        """Stop Windows from sleeping mid-run (display may still sleep).
        Best-effort no-op on other platforms."""
        try:
            flags = self.ES_CONTINUOUS | (
                self.ES_SYSTEM_REQUIRED if enable else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    def _beep(self, times=1):
        """Audible alert (main/Tk thread only). Beeps in a daemon thread
        so the GUI never blocks; falls back to the Tk bell. Used instead
        of modal dialogs on unattended-run events (kill switch, runtime
        error) — a messagebox nobody is there to click must never linger
        over a multi-day run."""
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

    def _handle_log_message(self, message):
        self.log(message)

    # ==================================================================
    # START / STOP
    # ==================================================================
    def start_measurement(self):
        if (getattr(self, 'is_running', False)
                or getattr(self, 'is_stabilizing', False)
                or getattr(self, '_stopping', False)
                or (getattr(self, 'measurement_thread', None) is not None
                    and self.measurement_thread.is_alive())):
            self.log("Measurement is already active or stopping.")
            return
        initialized = False
        try:
            # --- Parse frequencies ---
            self.frequencies = self._parse_frequencies()

            # --- Gather parameters ---
            params = {
                'sample_name':   self.entries["Sample Name"].get(),
                'zero_range':    bool(self.var_zero_range.get()),
                'sensor':        self.sensor_var.get(),
                'ac_bias':       float(self.entries["AC Bias"].get()),
                'dc_bias':       float(self.entries["DC Bias"].get()),
                'delay':         float(self.entries["Delay"].get()),
                'aper':          self.aper_combobox.get(),
                'alc_enabled':   self.var_alc.get(),
                'corr_enabled':  self.var_corr.get(),
                'cable_len':     self.cable_len_combobox.get(),
                'lakeshore_visa': self._extract_visa(
                                      self.lakeshore_cb.get()),
                'lcr_visa':      self._extract_visa(
                                      self.lcr_cb.get()),
            }

            # --- Validation ---
            if not all([params['sample_name'],
                        params['lakeshore_visa'],
                        params['lcr_visa']]) or not self.file_location_path:
                raise ValueError(
                    "Sample Name, both VISA addresses, and a destination "
                    "folder are required.")
            if not all(math.isfinite(params[k])
                       for k in ('ac_bias', 'dc_bias', 'delay')):
                raise ValueError(
                    "AC Bias, DC Bias, and Delay must be finite numbers.")
            if params['ac_bias'] <= 0:
                raise ValueError("AC Bias must be positive.")
            if params['delay'] < 0:
                raise ValueError("Delay must be >= 0 s.")

            if params['corr_enabled']:
                self.log(
                    f"WARNING: Ensure physical Open/Short calibration was "
                    f"performed with {params['cable_len']} m cable before "
                    f"enabling corrections!")

            # --- Initialize hardware ---
            self.backend.initialize_instruments(params)
            initialized = True
            self.log(f"Connected: {self.backend.lakeshore.idn}")
            if params['zero_range']:
                self.log("Heater turned OFF (RANGE 0 sent, RANGE? = 0).")
            else:
                rng = self.backend.lakeshore.get_heater_range()
                self.log(f"Heater left as found: RANGE? = {rng} "
                         f"({'off' if rng == 0 else 'ON'}).")
            self.log(f"Backend initialized for sample: "
                     f"{params['sample_name']} (input {params['sensor']})")

            # --- Appendix A.2: create one file per frequency ---
            self._create_per_frequency_files(params['sample_name'])
            self.log(
                f"Number of frequencies entered: {len(self.frequencies)}. "
                f"{len(self.frequencies)} output files created in "
                f"{self.file_location_path}")

            # --- Appendix A.4: populate plot-frequency dropdown ---
            self._populate_plot_freq_dropdown()

            # --- Reset state ---
            self.is_stabilizing, self.is_running = False, True
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            self.scan_button.config(state='disabled')
            self.heater_off_cb.config(state='disabled')
            self.sensor_cb.config(state='disabled')

            self.data_storage['time'] = []
            self.data_storage['temperature'] = []
            self.data_storage['cp'] = {
                f: {'T': [], 'v': []} for f in self.frequencies}
            self.data_storage['g'] = {
                f: {'T': [], 'v': []} for f in self.frequencies}
            self._pending_rows.clear()
            self._write_error_logged = False
            self._decade_ylims.clear()  # fresh dataset re-snaps decades

            for line in (self.line_main, self.line_sub1, self.line_sub2):
                line.set_data([], [])
            self.ax_main.set_title(
                f"Cp vs. T @ {int(self.plot_freq)} Hz", fontweight='bold')
            self.canvas.draw_idle()

            # A new queue for every run: nothing the last run left behind
            # (its final sweep, a late COMPLETE) can reach this one.
            self.data_queue = queue.Queue()
            self.stop_event.clear()
            self._set_keep_awake(True)   # multi-day run: no system sleep
            self.log("Starting passive temperature-sensing measurement...")

            # --- Launch worker thread ---
            self.measurement_thread = threading.Thread(
                target=self._measurement_worker, daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)

        except Exception as e:
            if initialized:
                try:
                    self.backend.close_instruments()
                except Exception:
                    pass
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            messagebox.showerror(
                "Initialization Error",
                f"Could not start measurement.\n{e}")

    # ------------------------------------------------------------------
    def _extract_visa(self, combo_val):
        """Strips the '  ->  IDN' suffix added by the identity-aware scan."""
        if "  ->  " in combo_val:
            return combo_val.split("  ->  ")[0].strip()
        return combo_val.strip()

    # ------------------------------------------------------------------
    def _create_per_frequency_files(self, sample_name):
        """
        Appendix A.2 / A.3:
        One .txt file per frequency, header pre-written.
        If any target file (per-frequency data, _T-log.txt, or companion
        _StatusFlags.txt) already exists, appends a unique timestamp tag to
        the sample name to avoid silently overwriting previous data or flags.
        """
        def _target_paths(tag):
            per_freq = {
                f: os.path.join(self.file_location_path,
                                f"{tag}-{int(f)}Hz.txt")
                for f in self.frequencies
            }
            t_log = os.path.join(self.file_location_path, f"{tag}_T-log.txt")
            status_path = os.path.join(
                self.file_location_path, f"{tag}_StatusFlags.txt")
            return per_freq, t_log, status_path

        candidate_paths, t_log_path, status_path = _target_paths(sample_name)
        all_targets = list(candidate_paths.values()) + [t_log_path, status_path]
        if any(os.path.exists(p) for p in all_targets):
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            base_tag = f"{sample_name}_{ts}"
            sample_name = base_tag
            candidate_paths, t_log_path, status_path = _target_paths(sample_name)
            suffix = 1
            while any(
                os.path.exists(p)
                for p in list(candidate_paths.values()) + [t_log_path, status_path]
            ):
                sample_name = f"{base_tag}_{suffix}"
                candidate_paths, t_log_path, status_path = _target_paths(
                    sample_name)
                suffix += 1
            self.log(f"Existing files detected. Using unique sample "
                     f"tag: {sample_name}")

        self.freq_filepaths = candidate_paths
        for f, path in self.freq_filepaths.items():
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(self.DATA_HEADER + "\n")
                fh.flush()
                os.fsync(fh.fileno())

        # Timestamped temperature log (separate file so the legacy
        # 19-column per-frequency format stays untouched).
        self.t_log_path = t_log_path
        with open(self.t_log_path, 'w', encoding='utf-8') as fh:
            fh.write("DateTime\tElapsed_s\tTemperature_K\tHeater_pct\t"
                     "Reading_Status\n")
            fh.flush()
            os.fsync(fh.fileno())

        self.status_log_path = status_path
        with open(self.status_log_path, 'w', encoding='utf-8') as fh:
            fh.write(
                "Temperature(K)\tFrequency(Hz)\tR(Ohm)\tX(Ohm)\t"
                "E4980A_Status\tOverload_Flag\n")
            fh.flush()
            os.fsync(fh.fileno())

    # ------------------------------------------------------------------
    def _populate_plot_freq_dropdown(self):
        """
        Appendix A.4:
        Populate the plot-frequency dropdown.  Default selection is the
        lowest frequency (index 0) — the sweep measures lowest-first, so
        the live plot shows data as soon as the measurement starts.
        """
        vals = [f"{int(f)} Hz" for f in self.frequencies]
        self.plot_freq_cb.config(state='readonly')
        self.plot_freq_cb['values'] = vals
        default_index = 0
        self.plot_freq_cb.current(default_index)
        self.plot_freq = self.frequencies[default_index]
        self.log(
            f"Default live-plot frequency: {int(self.plot_freq)} Hz "
            f"(lowest of {len(self.frequencies)}).")

    # ------------------------------------------------------------------
    def _on_plot_freq_change(self, event=None):
        """
        Appendix A.4:
        Main-thread-only redraw.  Never touches the worker thread or the
        instruments, so switching frequency cannot cause measurement lag,
        errors, or a hang.
        """
        sel = self.plot_freq_cb.get().replace(" Hz", "")
        self.plot_freq = float(sel)
        self._decade_ylims.clear()  # new frequency re-snaps decades
        self.ax_main.set_title(
            f"Cp vs. T @ {int(self.plot_freq)} Hz", fontweight='bold')
        self._update_live_plots(force=True)

    # ------------------------------------------------------------------
    def stop_measurement(self, from_user=True):
        # Wait for worker to finish before touching VISA. The wait is a
        # non-blocking root.after() poll so the GUI never freezes (was a
        # join(15) that stalled the window on Stop).
        if self._stopping or not (self.is_running or self.is_stabilizing):
            return
        self._stopping = True
        self.is_running, self.is_stabilizing = False, False
        self.stop_event.set()
        self.stop_button.config(state='disabled')
        if from_user:
            self.log("Stop requested; waiting for worker to finish...")

        self._stop_requested_at = time.time()
        self._stop_next_notice = self._stop_requested_at + 15.0
        self._poll_worker_stopped(from_user)

    def _poll_worker_stopped(self, from_user):
        """Wait (without blocking Tk) for the worker to exit. Never touch
        VISA handles on the Tk thread while the worker is still alive."""
        t = self.measurement_thread
        if t is not None and t.is_alive():
            now = time.time()
            if now >= getattr(self, '_stop_next_notice', 0.0):
                self._stop_next_notice = now + 15.0
                elapsed = now - getattr(self, '_stop_requested_at', now)
                self.log(f"Still waiting for worker to exit before closing "
                         f"instruments ({elapsed:.0f} s)...")
            self.root.after(
                200, lambda: self._poll_worker_stopped(from_user))
            return
        self._finalize_stop(from_user)

    def _drain_queue_at_stop(self):
        """Main thread, at Stop, after the worker has gone: the pump stops
        re-scheduling when the run flags drop, so the sweep that Stop cut
        short is still in the queue. Save it here; left there it was lost
        from its own file and written into the NEXT run's files.

        End-of-run events are only logged: the stop is already under way."""
        while True:
            try:
                data = self.data_queue.get_nowait()
            except queue.Empty:
                break
            try:
                if isinstance(data, str) and data.startswith("LOG:"):
                    self._handle_log_message(data[4:])
                elif isinstance(data, tuple) and data[0] == 'CYCLE':
                    self._process_cycle(data[1], data[2])
                elif isinstance(data, tuple) and data[0] == 'ERROR':
                    self.log(f"RUNTIME ERROR (after stop): {data[1]}\n"
                             f"{data[2]}")
                elif isinstance(data, Exception):
                    self.log(f"RUNTIME ERROR (after stop): {data!r}")
            except Exception:
                self.log("GUI ERROR while saving the last sweep: "
                         f"{traceback.format_exc()}")
        self._flush_pending_rows()
        if self._pending_rows:
            self._rescue_pending_rows()

    def _rescue_pending_rows(self):
        """A data file is still locked at Stop (open in Excel?): put its
        buffered rows into a new file beside it instead of losing them."""
        rows = {}
        while self._pending_rows:
            path, text = self._pending_rows.popleft()
            rows.setdefault(path, []).append(text)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for path, texts in rows.items():
            stem, ext = os.path.splitext(path)
            rescue = f"{stem}_RESCUED_{stamp}{ext}"
            try:
                self._durable_write(rescue, "".join(texts))
                self.log(f"WARNING: {os.path.basename(path)} was still locked. "
                         f"Its last {len(texts)} row(s) are in "
                         f"{os.path.basename(rescue)}.")
            except OSError as e:
                self.log(f"WARNING: {len(texts)} row(s) for {path} could not "
                         f"be written: {e}")

    def _finalize_stop(self, from_user):
        self._set_keep_awake(False)  # allow system sleep again
        self.start_button.config(state='normal')
        self.scan_button.config(state='normal')
        self.heater_off_cb.config(state='normal')
        self.sensor_cb.config(state='readonly')
        try:
            self.backend.close_instruments()
        except Exception as e:
            self.log(f"WARNING: error closing instruments: {e}")
        self._drain_queue_at_stop()
        self._stopping = False

        if self._close_after_stop:
            self.root.destroy()
            return

        if from_user:
            self.log("Measurement stopped and instruments disconnected. "
                     "Heater state was not touched at stop.")
            messagebox.showinfo(
                "Info", "Measurement stopped and instruments disconnected.")

    # ==================================================================
    # WORKER THREAD  (Passive monitoring — no stabilization, no ramp,
    #                 no direction assumption; comm errors retry forever)
    # ==================================================================
    def _measurement_worker(self):
        params = self.backend.params
        try:
            self.start_time = time.time()
            self.data_queue.put("LOG:Passive monitoring started. "
                                "Measuring until stopped by user.")
            comm_failures = 0
            while self.is_running and not self.stop_event.is_set():
                try:
                    cycle = self.backend.measure_frequency_sweep(
                        self.frequencies, params['delay'], self.stop_event)
                    comm_failures = 0
                except Exception:
                    # Comm glitch (GPIB/VISA/instrument power blip):
                    # never give up — log, back off, reconnect, resume.
                    comm_failures += 1
                    self.data_queue.put(
                        f"LOG:COMM ERROR (failure #{comm_failures}): "
                        f"{traceback.format_exc(limit=3)}")
                    # Save the points measured before the link was lost.
                    partial = self.backend.take_partial_cycle()
                    if partial is not None:
                        self._report_false_high(partial)
                        if partial['points']:
                            self.data_queue.put((
                                'CYCLE', partial,
                                time.time() - self.start_time))
                    if not self._reconnect_with_backoff(comm_failures):
                        break   # stop requested during backoff
                    continue

                elapsed = time.time() - self.start_time
                self._report_false_high(cycle)

                if cycle['points']:
                    self.data_queue.put(('CYCLE', cycle, elapsed))
                else:
                    break   # stop_event aborted the sweep pre-first-point

                # Hardcoded 400 K kill switch (checks max finite T in cycle)
                finite_temps = [pt[0] for pt in cycle['points']
                                if math.isfinite(pt[0])]
                if finite_temps and self.backend.check_safety_kill(
                        max(finite_temps)):
                    self.data_queue.put("KILL")
                    break
        except Exception as e:
            # Last-resort safety net for unexpected (non-comm) bugs only;
            # comm errors are handled by the retry loop above.
            # The traceback is formatted HERE, in the thread where the
            # exception is live. Formatting it on the GUI thread printed
            # 'NoneType: None' and lost the fault.
            self.data_queue.put(('ERROR', e, traceback.format_exc()))

    def _report_false_high(self, cycle):
        """Worker thread: log readings at/above the kill limit that the
        second reading did not confirm."""
        for bad, again in cycle.get('false_high', ()):
            self.data_queue.put(
                f"LOG:WARNING: a single reading of {bad:.3f} K was not "
                f"confirmed (next reading {again:.3f} K). Ignored; the run "
                "continues.")

    def _reconnect_with_backoff(self, attempt):
        """Worker-thread helper: close and re-open both instruments,
        escalating the wait between tries (5 -> 10 -> 30 -> 60 s cap).
        Loops until reconnected; returns False only if Stop was
        requested while waiting or reconnecting."""
        backoffs = (5, 10, 30, 60)
        while self.is_running and not self.stop_event.is_set():
            delay_s = backoffs[min(attempt - 1, len(backoffs) - 1)]
            self.data_queue.put(
                f"LOG:Reconnect attempt in {delay_s} s "
                "(Stop stays responsive)...")
            deadline = time.time() + delay_s
            while time.time() < deadline:
                if self.stop_event.wait(1.0):
                    return False
            try:
                self.backend.reconnect()
                self.data_queue.put(
                    "LOG:Reconnected. Resuming measurement.")
                return True
            except Exception as e:
                attempt += 1
                self.data_queue.put(f"LOG:Reconnect failed: {e}")
        return False

    # ==================================================================
    # QUEUE PROCESSING (main thread)
    # ==================================================================
    def _process_data_queue(self):
        terminal = None
        try:
            while not self.data_queue.empty():
                data = self.data_queue.get_nowait()

                try:
                    if isinstance(data, str) and data.startswith("LOG:"):
                        self._handle_log_message(data[4:])
                    elif isinstance(data, str) and data == "KILL":
                        terminal = "KILL"          # defer; keep draining
                    elif isinstance(data, tuple) and data[0] == 'ERROR':
                        _, exc, tb_text = data
                        self.log(f"WORKER TRACEBACK:\n{tb_text}")
                        terminal = exc
                    elif isinstance(data, Exception):
                        terminal = data
                    elif isinstance(data, tuple) and data[0] == 'CYCLE':
                        _, cycle, elapsed = data
                        self._process_cycle(cycle, elapsed)
                except Exception:
                    # A GUI-side failure (plot/log/file) must never kill
                    # this pump: acquisition continues in the worker and
                    # the next items still get processed.
                    try:
                        self.log("GUI ERROR (non-fatal): "
                                 f"{traceback.format_exc()}")
                    except Exception:
                        pass
        except queue.Empty:
            pass
        finally:
            # Re-scheduling lives in a finally so the pump survives any
            # unexpected error above — a frozen-looking-but-alive window
            # silently dropping data is the worst multi-day failure mode.
            try:
                if terminal == "KILL":
                    self._handle_kill_event()
                elif isinstance(terminal, Exception):
                    self._handle_runtime_error(terminal)
                elif self.is_running or self.is_stabilizing:
                    self.root.after(200, self._process_data_queue)
            except tk.TclError:
                pass   # window already destroyed

    # ------------------------------------------------------------------
    def _process_cycle(self, cycle, elapsed):
        # Log non-zero status or E4980A overload warnings (all raw data kept)
        for (temp, f, R, X, status) in cycle['points']:
            overload = (abs(R) >= E4980A_OVERLOAD_THRESHOLD
                        or abs(X) >= E4980A_OVERLOAD_THRESHOLD)
            if status != 0 or overload:
                ov_tag = " [OVERLOAD ±9.9E37]" if overload else ""
                self.log(
                    f"WARNING: f={int(f)} Hz status={status}{ov_tag} "
                    f"({e4980a_status_note(status, overload)}; raw data saved) "
                    f"at T={temp:.3f} K")

        # Model 340 RDGST?: a non-zero status means the temperature column
        # of that point is not a real reading (invalid/old/out of range).
        for (temp, f, code) in cycle.get('reading_status', ()):
            self.log(
                f"WARNING: RDGST? {code} ({describe_reading_status(code)}) "
                f"at f={int(f)} Hz, T={temp:.3f} K -- not a valid reading")

        last_temp = cycle['points'][-1][0]
        self.log(
            f"Cycle @ t={elapsed:.1f}s | last T={last_temp:.3f} K | "
            f"Htr={cycle['heater']:.1f}%")

        # Appendix A.3: safe per-point file writing
        self._save_cycle_to_files(cycle)

        # One timestamped T-log row per sweep (multi-day thermal history)
        self._append_t_log(cycle, elapsed)

        # Update in-memory storage for plotting
        self._update_data_storage(cycle, elapsed)

        # Redraw plots (throttled)
        self._update_live_plots()

    # ==================================================================
    # Appendix A.3: Safe per-point file writing (open / append / close)
    # + fsync so a sudden power cut cannot lose OS-buffered rows
    # ==================================================================
    def _durable_write(self, path, text):
        """Append text and force it to the physical disk immediately."""
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass      # already written: keeping it would write it twice

    def _write_or_buffer(self, path, row_str):
        """Write a row durably; on disk/share hiccup, buffer it for
        retry next cycle so measured data is never silently dropped.
        While rows are pending, new rows go straight to the buffer to
        preserve per-file ordering."""
        if any(waiting == path for waiting, _ in self._pending_rows):
            self._pending_rows.append((path, row_str))
            return
        try:
            self._durable_write(path, row_str)
        except OSError as e:
            self._pending_rows.append((path, row_str))
            if not self._write_error_logged:
                self._write_error_logged = True
                self.log(f"WRITE ERROR: {e} — buffering rows and "
                         "retrying every cycle.")

    def _flush_pending_rows(self):
        """Write the rows that were held back, file by file and in order. A
        file that is still locked keeps its own rows and no others."""
        waiting = {}
        for path, row in self._pending_rows:
            waiting.setdefault(path, []).append(row)
        for path, rows in waiting.items():
            try:
                self._durable_write(path, "".join(rows))
            except OSError:
                continue         # still failing; retry next cycle
            self._pending_rows = deque(
                held for held in self._pending_rows if held[0] != path)
        if self._write_error_logged and not self._pending_rows:
            self._write_error_logged = False
            self.log("Write path recovered; buffered rows flushed.")

    def _save_cycle_to_files(self, cycle):
        self._flush_pending_rows()
        for (temp, f, R, X, status) in cycle['points']:
            try:
                calc = self.calculate_impedance_parameters(f, R, X)
            except Exception as calc_err:
                self.log(f"Calc error at {int(f)} Hz: {calc_err}. "
                         f"Writing NaNs.")
                calc = [float('nan')] * 18

            # Every value — including temperature — formatted as %.6E
            row_vals = [temp] + calc
            row_str = "\t".join("{:.6E}".format(v) for v in row_vals)
            self._write_or_buffer(self.freq_filepaths[f], row_str + "\n")

            status_path = getattr(self, 'status_log_path', None)
            if status_path:
                overload = int(abs(R) >= E4980A_OVERLOAD_THRESHOLD
                               or abs(X) >= E4980A_OVERLOAD_THRESHOLD)
                self._write_or_buffer(
                    status_path,
                    f"{temp:.6E}\t{f:.6E}\t{R:.6E}\t{X:.6E}\t"
                    f"{int(status):d}\t{overload:d}\n")

    def _append_t_log(self, cycle, elapsed):
        """One row per sweep: wall-clock, elapsed s, T, heater %, RDGST?."""
        if not self.t_log_path:
            return
        wall = cycle.get('wall_time') or datetime.now()
        last_temp = cycle['points'][-1][0]
        row = (f"{wall.strftime('%Y-%m-%d %H:%M:%S')}\t{elapsed:.1f}\t"
               f"{last_temp:.4f}\t{cycle['heater']:.2f}\t"
               f"{cycle.get('last_reading_status', 0)}\n")
        self._write_or_buffer(self.t_log_path, row)

    # ==================================================================
    # DATA STORAGE UPDATE (Appendix A.4: per-frequency keyed)
    # ==================================================================
    @staticmethod
    def _thin_pair(a, b):
        """Halve two aligned plot lists (drop every other point) while
        always keeping the newest point. Plot-only: the data files keep
        every measured point. Both lists get the identical slice so
        they stay aligned."""
        if len(a) % 2 == 0:
            return a[::2] + a[-1:], b[::2] + b[-1:]
        return a[::2], b[::2]

    def _update_data_storage(self, cycle, elapsed):
        thin = self.var_plot_thin.get()
        for (temp, f, R, X, status) in cycle['points']:
            try:
                calc = self.calculate_impedance_parameters(f, R, X)
                cp, g = calc[4], calc[2]
            except Exception:
                cp, g = float('nan'), float('nan')

            for key, val in (('cp', cp), ('g', g)):
                store = self.data_storage[key][f]
                store['T'].append(temp)
                store['v'].append(val)
                if thin and len(store['T']) >= self.PLOT_MAX_POINTS:
                    store['T'], store['v'] = self._thin_pair(
                        store['T'], store['v'])

        self.data_storage['time'].append(elapsed)
        self.data_storage['temperature'].append(cycle['points'][-1][0])
        if thin and len(self.data_storage['time']) >= self.PLOT_MAX_POINTS:
            self.data_storage['time'], self.data_storage['temperature'] = \
                self._thin_pair(self.data_storage['time'],
                                self.data_storage['temperature'])

    # ==================================================================
    # PLOTTING (Appendix A.4: decoupled from acquisition)
    # ==================================================================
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

    # ------------------------------------------------------------------
    def _on_y_scale_change(self):
        self._decade_ylims.clear()  # re-snap from scratch on mode change
        self._update_live_plots(force=True)
        self.canvas.draw_idle()

    # ------------------------------------------------------------------
    def _update_live_plots(self, force=False):
        fq = self.plot_freq
        if fq is None or fq not in self.data_storage['cp']:
            return

        # Update line data for the currently selected frequency
        self.line_main.set_data(
            self.data_storage['cp'][fq]['T'],
            self.data_storage['cp'][fq]['v'])
        self.line_sub1.set_data(
            self.data_storage['g'][fq]['T'],
            self.data_storage['g'][fq]['v'])
        self.line_sub2.set_data(
            self.data_storage['time'],
            self.data_storage['temperature'])

        # Throttle expensive redraws
        now = time.time()
        if not force and (now - self._last_draw_time) < self._redraw_interval:
            return
        self._last_draw_time = now

        self._rescale_main_axis()
        self.ax_sub1.relim()
        self.ax_sub1.autoscale_view(scalex=True, scaley=False)
        self._apply_y_scale(
            self.ax_sub1, self.data_storage['g'][fq]['v'], "g")
        self.ax_sub2.relim()
        self.ax_sub2.autoscale_view()

        self.canvas.draw_idle()

    # ------------------------------------------------------------------
    def _rescale_main_axis(self):
        """Autoscale the main Cp axis, safely handling log y-scale."""
        fq = self.plot_freq
        if fq is None or fq not in self.data_storage['cp']:
            return
        vals = self.data_storage['cp'][fq]['v']
        temps = self.data_storage['cp'][fq]['T']
        if not vals:
            return

        self._apply_y_scale(self.ax_main, vals, "cp")

        # NaN temperatures (sensor-fault points) must not reach min/max:
        # a NaN in the first position makes both NaN and the x-axis would
        # never rescale again for the rest of the run.
        temps = [t for t in temps if t == t]
        if temps:
            xlo, xhi = min(temps), max(temps)
            if xhi > xlo:
                pad = (xhi - xlo) * 0.05
                self.ax_main.set_xlim(xlo - pad, xhi + pad)

    # ==================================================================
    # EVENT HANDLERS
    # ==================================================================
    def _handle_kill_event(self):
        # UNATTENDED POLICY: no modal dialog — runs execute overnight
        # with nobody at the PC. Loud console log + beeps only; the run
        # is already stopped and every row is fsync'd on disk.
        kill_t = self.backend.SAFETY_KILL_TEMP_K
        confirmed = getattr(self.backend, 'kill_heater_confirmed', None)
        if confirmed is True:
            self.log(f"!!! HARDCODED SAFETY KILL ({kill_t:.0f} K) TRIGGERED — "
                     "Heater turned OFF !!!")
            self._update_live_plots(force=True)
            self.stop_measurement(False)
            self.log(f"Temperature reached {kill_t:.0f} K. Heater turned OFF "
                     "and measurement stopped. Data is on disk.")
        else:
            self.log(f"!!! CRITICAL: SAFETY KILL ({kill_t:.0f} K) UNCONFIRMED "
                     "— TURN OFF HEATER MANUALLY! !!!")
            self._update_live_plots(force=True)
            self.stop_measurement(False)
            self.log(f"CRITICAL: Temperature reached {kill_t:.0f} K and "
                     "safety kill was UNCONFIRMED. TURN OFF HEATER MANUALLY! "
                     "Measurement stopped; data is on disk.")
        self._beep(times=5)

    # ------------------------------------------------------------------
    def _handle_runtime_error(self, exception):
        # UNATTENDED POLICY: no modal dialog (see _handle_kill_event).
        # The worker's traceback was already logged by the queue pump
        # (it is formatted in the worker thread, where the exception is
        # live); format_exc() here would only print 'NoneType: None'.
        self.log(f"RUNTIME ERROR: {type(exception).__name__}: {exception}")
        self.stop_measurement(False)
        self.log(f"A critical error occurred: {exception}. Measurement "
                 "stopped; all written data is on disk.")
        self._beep(times=3)

    # ==================================================================
    # VISA SCAN (identity-aware, for BOTH instruments)
    # ==================================================================
    def _scan_for_visa_instruments(self):
        """
        Identity-aware instrument scan (from freq-scan program, extended
        to auto-select both the Lakeshore 340 and the E4980A).
        Queries *IDN? on every discovered VISA resource, then auto-selects
        the device reporting 'E4980' → LCR combobox and the device
        reporting 'MODEL340' → Lakeshore combobox, preferring the lab's
        address ::19:: when more than one 340 answers.  An address that
        does not answer as MODEL340 is never auto-picked for the Lakeshore
        (12 and 15 are shared by other instruments in the lab).
        Displays 'address  ->  IDN' in both comboboxes.
        """
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA is not installed.")
            return

        try:
            rm = pyvisa.ResourceManager()
        except Exception as e:
            self.log(f"ERROR: Cannot create VISA Resource Manager: {e}")
            return

        self.log("Scanning for VISA instruments (querying *IDN?)...")
        try:
            resources = rm.list_resources()
        except Exception as e:
            self.log(f"ERROR: Failed to list VISA resources: {e}")
            return
        if not resources:
            self.log("No VISA instruments found.")
            return

        found = []
        lakeshore_label = None
        lcr_label = None

        for res in resources:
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
            self.log(f"  {label}")

            # Auto-select Lakeshore 340 (IDN decides; ::19:: preferred)
            if is_model_340_idn(idn) and (
                    lakeshore_label is None
                    or _is_gpib_address(res, LAKESHORE340_ADDRESS_HINT)):
                lakeshore_label = label

            # Auto-select E4980A
            if lcr_label is None and "E4980" in idn:
                lcr_label = label

        self.lakeshore_cb['values'] = found
        self.lcr_cb['values'] = found

        if lakeshore_label:
            self.lakeshore_cb.set(lakeshore_label)
            self.log("Lakeshore 340 auto-selected.")
        else:
            self.lakeshore_cb.set('')
            self.log("WARNING: No address answered *IDN? as a Lakeshore "
                     "MODEL340; pick it yourself (the lab's 340 is at "
                     f"{LAKESHORE340_ADDRESS_HINT}). Start will refuse "
                     "anything that is not a Model 340.")

        if lcr_label:
            self.lcr_cb.set(lcr_label)
            self.log("E4980A auto-selected.")
        else:
            self.lcr_cb.set('')
            self.log("WARNING: No E4980A found; "
                     "please select the E4980A manually.")

    # ==================================================================
    # FILE BROWSE  (Appendix A.2: askdirectory)
    # ==================================================================
    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Destination folder set to: {path}")

    # ==================================================================
    # WINDOW CLOSE
    # ==================================================================
    def _on_closing(self):
        if self.is_running or self.is_stabilizing:
            if messagebox.askyesno(
                    "Exit",
                    "Measurement is running. Stop and exit?"):
                # Destroy is deferred to _finalize_stop so the worker
                # can exit cleanly without freezing the GUI.
                self._close_after_stop = True
                self.stop_measurement(from_user=False)
        elif self._stopping:
            # Stop already in progress — just close once it finishes.
            self._close_after_stop = True
        else:
            self.root.destroy()


# ===============================================================================
# MAIN ENTRY POINT
# ===============================================================================

def main():
    if not PYVISA_AVAILABLE:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Dependency Error",
            "PyVISA is not installed.\n\nPlease run:\n"
            "pip install pyvisa")
        return

    root = tk.Tk()
    Integrated_CT_GUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()