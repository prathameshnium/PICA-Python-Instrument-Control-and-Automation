"""
Module: RT_K6221_K2182_CC34_T_Sensing_GUI.py
Purpose: GUI module for RT K6221 2182 CC34 T Sensing GUI v1.

         Cryocon Model 34 equivalent of
         RT_K6221_K2182_L350_T_Sensing_GUI.py. Measurement logic is
         unchanged: the Keithley 6221 sources a DC current and the Keithley
         2182 nanovoltmeter measures the voltage, while temperature is
         logged passively. Only the thermometry differs -- temperature comes
         from Cryocon input channel A instead of Lakeshore 350 input A.

         The Cryocon is treated as READ ONLY. No *RST, no CONTROL/STOP, no
         heater, loop or configuration command is ever sent, so whatever is
         driving the temperature keeps running untouched.

         v1.1, 25 Sep 2026: hardened for unattended overnight runs, after
         the Temprature_Scan_Passive v1.3 pattern but kept on the Tk
         after() chain (no worker thread):
           * every Cryo-con query is held CRYOCON_MIN_GAP_S (0.08 s) after
             the one before it (_PacedCryoconSession);
           * a comm error no longer ends the run. It is logged, the title
             says RECONNECTING, a beep sounds, and all three instruments
             are closed, re-opened and re-configured after 5, 10, 30,
             60 s (60 s cap) until they answer; then logging resumes on
             the same elapsed-time origin;
           * every data row is fsync'd; a failed disk write is buffered
             and retried in order, and never triggers a reconnect;
           * no message box during or after a run: log, title and beep;
           * Windows is kept awake while a run is live.
         The data file format is unchanged.

Cryocon SCPI verified against the Cryo-con User's Guide; the command set is
common to the Model 32/32B/34 family:
  - INPUT? <ch>          -> channel temperature in that channel's display units
  - INPUT <ch>:UNITS?    -> display units (K, C, F, V or O)
  - GPIB: factory address 12, EOI framing, no EOS terminator
"""

# -------------------------------------------------------------------------------
# Name:         R-T Sweep Passive GUI for K6221/2182 & Cryocon 34
# Purpose:      Provide a professional GUI for passively logging R vs T data.
#               This version does not control temperature.
# Author:       Prathamesh Deshmukh
# Created:      05/10/2025
# Version:      1.1
# Modified:     25/09/2026 (v1.1: unattended-run hardening, see docstring)
# -------------------------------------------------------------------------------

# --- GUI and Plotting Packages ---
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext, Canvas
import sys
import os
import math
import re
import time
import traceback
import ctypes     # stdlib: Windows SetThreadExecutionState keep-awake; the call is a try/except no-op elsewhere
import threading  # stdlib: the alert beep plays in a daemon thread; measurement stays on the Tk thread
from collections import deque  # stdlib: in-order buffer for rows a failed disk write could not take
from datetime import datetime
import csv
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


# --- winsound for unattended-run alerts (stdlib, Windows only; optional) ---
try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False


# ===============================================================================
# CRYOCON LINK HARDENING  (read-only; inlined so each module stays standalone)
# ===============================================================================
#
# Three failures seen on a Cryo-con Model 34 Rev 3.03A, 28 Aug 2026:
#
#   1. The bus scan identified the instrument, and the very next session's
#      '*IDN?' died inside viWrite with VI_ERROR_TMO. Pressing Start again
#      connected normally. A timeout on the WRITE means the instrument stopped
#      accepting bytes for a moment, not that it is absent or at another
#      address, so the cure is to wait and ask again instead of giving up.
#      Handled by CRYOCON_OPEN_SETTLE_S plus the retry loop in
#      open_cryocon_session().
#
#   2. A reading query answered with a Cryo-con status string instead of a
#      number and float() raised, which killed the worker thread. The front
#      panel shows dashes for a sensor fault and dots for a reading that is
#      inside the instrument's range but off the sensor's calibration curve;
#      over the bus those arrive as the literal strings below. A reply can
#      also carry a trailing unit character, as in '77.350K', which float()
#      rejects outright. Handled by parse_cryocon_number(), which names the
#      condition instead of raising a bare ValueError.
#
#   3. The Cryocon was picked by address alone. It is at GPIB0::12 as of
#      29 Aug 2026, and the Lakeshore 350 now sits on GPIB1::12 -- the
#      Cryo-con's own factory address. Selection is by '*IDN?' content, so a
#      re-addressed Cryocon is still found and a stranger on the factory
#      address is not mistaken for one.
#
# Nothing in this block writes to the instrument.

# Lab address, used only as a last-resort hint when nothing answers.
# The lab's Cryocon 34 was moved to IEEE address 23 on 3 Sep 2026: 12 is the
# shared factory default of the Cryocon, the Lakeshore 340/350 and the 6221.
# Board-independent hint ("::23::INSTR" matches GPIB0 or GPIB1); *IDN? decides.
CRYOCON_ADDRESS_HINT = "::23::INSTR"
CRYOCON_IDN_MARKERS = ("CRYOCON", "CRYO-CON", "CRYO CON")

CRYOCON_TIMEOUT_MS = 10000          # per-operation VISA timeout
CRYOCON_OPEN_SETTLE_S = 0.30        # pause after open, before the first command
CRYOCON_MIN_GAP_S = 0.08            # minimum gap between consecutive operations
CRYOCON_CONNECT_ATTEMPTS = 3        # tries for the first '*IDN?'
CRYOCON_RETRY_WAIT_S = 1.5          # pause between those tries

# Timeout for the identification pass, matched to the standalone GPIB
# scanner so this module does not call an instrument silent that the scanner
# reads without trouble.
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

# Leading signed decimal, with or without an exponent. Used to peel a trailing
# unit character off replies such as '77.350K'.
_CRYOCON_NUMBER_RE = re.compile(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')

# The dash and dot runs are as long as the display resolution setting makes
# them, so they are matched by shape rather than by a fixed seven characters.
_CRYOCON_FAULT_RE = re.compile(r'^-{2,}$')
_CRYOCON_RANGE_RE = re.compile(r'^\.{2,}$')


# A sensor-status reply ('-------' / '.......') is an INVALID READING, not a
# communication error: the instrument answered, the sensor did not, so no
# amount of reconnecting cures it and the comm-retry path must never be
# entered on one. Almost every one of them is transient -- the Model 34 shows
# dashes for a moment while an input range switches -- so the reading is
# retried in place first. Past that the point's temperature becomes NaN: the
# electrical measurement at that point is still good and is still written,
# only the thermometry column is missing, and the run carries on so that a
# sensor which recovers at 3 a.m. resumes logging on its own.
CRYOCON_READ_RETRIES = 3            # extra tries before a point becomes NaN
CRYOCON_READ_RETRY_S = 0.3          # pause between those tries


def _is_gpib_address(resource, hint):
    """True if resource is on the GPIB primary address named in hint, such
    as "::19::" or "::23::INSTR", on any board. Secondary-address copies
    (board::primary::secondary::INSTR), which a Lakeshore answers on, are
    not a match."""
    want = [part for part in hint.split("::") if part.isdigit()][:1]
    parts = resource.split("::")
    return (len(parts) == 3 and parts[0].upper().startswith("GPIB")
            and parts[1:2] == want)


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


class _PacedCryoconSession:
    """Holds consecutive Cryo-con queries CRYOCON_MIN_GAP_S apart.

    Back-to-back traffic is what provoked the Rev 3.03A write timeout, and
    the user wants this bus slow. Everything except query() is forwarded
    to the real session untouched, attribute writes included, so
    '.timeout = x' still reaches the VISA resource. There is deliberately
    no write() here: this module never writes to the Cryo-con, and a
    stray write forwarded to the session stays visible to the tests.
    """

    def __init__(self, session, last_io=0.0):
        # Via __dict__ so that __setattr__ does not forward these two.
        self.__dict__['_session'] = session
        self.__dict__['_last_io'] = last_io

    def query(self, command):
        # The gap is read at call time, so a test can set it to 0.
        wait = CRYOCON_MIN_GAP_S - (time.time() - self._last_io)
        if wait > 0:
            time.sleep(wait)
        try:
            return self._session.query(command)
        finally:
            self.__dict__['_last_io'] = time.time()

    def __getattr__(self, name):
        if name in ('_session', '_last_io'):
            raise AttributeError(name)
        return getattr(self._session, name)

    def __setattr__(self, name, value):
        setattr(self._session, name, value)


def open_cryocon_session(visa_address, log=None):
    """Open a Cryo-con session, retrying the first '*IDN?'.

    Returns (instrument, idn), the instrument wrapped in a
    _PacedCryoconSession. Raises ConnectionError if nothing answers, or
    if what answers is not a Cryo-con: this module logs the temperature that
    the whole run is indexed by, so reading it off the wrong instrument is
    worse than not running at all.
    """
    if pyvisa is None:
        raise ConnectionError(
            "PyVISA is not available. Install pyvisa and a VISA backend "
            "(NI-VISA or pyvisa-py).")
    say = log if callable(log) else (lambda msg: print(msg))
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
            idn = inst.query('*IDN?').strip()
            if not idn:
                raise ConnectionError(
                    f"{visa_address} accepted the command but sent no "
                    "identification.")
            if not is_cryocon_idn(idn):
                inst.close()
                raise ConnectionError(
                    f"{visa_address} is not a Cryo-con: it identifies itself "
                    f"as '{idn}'. Scan the bus and pick the Cryocon's actual "
                    f"address (it does not have to be "
                    f"{CRYOCON_ADDRESS_HINT}).")
            if attempt > 1:
                say(f"  Cryocon answered on attempt {attempt}.")
            # The '*IDN?' above counts as the last operation, so the first
            # paced query is held off it too.
            return _PacedCryoconSession(inst, last_io=time.time()), idn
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

    Never raises: an address that is busy, silent or not SCPI simply does not
    appear in the result. Serial resources are not probed at all.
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


try:
    # Dynamically find the project root and add it to the path
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.abspath(os.path.join(script_dir, os.pardir))
    if project_root not in sys.path:
        sys.path.append(project_root)
except Exception:
    # Path manipulation can fail in some environments (e.g., frozen
    # executables)
    pass

import runpy
from multiprocessing import Process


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


# -------------------------------------------------------------------------------
# --- BACKEND INSTRUMENT CONTROL ---
# -------------------------------------------------------------------------------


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
        if hasattr(k2182, "clear"):
            try:
                k2182.clear()
            except Exception:
                pass
        try:
            k2182.write(":ABOR")
        except Exception:
            pass
        err_detail = ""
        prev_timeout = getattr(k2182, "timeout", None)
        try:
            if prev_timeout is not None:
                k2182.timeout = 2000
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



def output_off_problem(ask, command="OUTP?"):
    """'' when the source reads back as off, else what is wrong."""
    try:
        reply = str(ask(command)).strip().upper()
        return "" if reply == "OFF" or float(reply) == 0 else f"{command} = {reply}"
    except Exception as exc:
        return str(exc) or type(exc).__name__


# === SPLIT 2182 READ BLOCK (SPLIT-READ-1, 27 Dec 2026) =======================
# Same text in the ten programs that have it (tests/test_split_2182_read.py
# compares the copies): edit all of them together.
# A filtered reading of the 2182 takes about 4 s. All instruments share one GPIB
# bus, and a program that waits in read() for the 2182 keeps that bus: the window
# stood still, and neither Stop nor the temperature cutoff could act, for up to
# 30 s with a silent 2182. A second thread would not free the bus. So the reading
# is only started here; the reply is fetched when the 2182 reports it is ready.
# Keithley 2182/2182A User's Manual, 2182A-900-01 Rev. B (May 2017):
#   p. 11-12: a serial poll "may be performed at any time".
#   p. 11-18: MAV (bit 4 = 16) is set when data is in the output queue.
#   p. 12-8/12-9: :INIT, *OPC, then *ESR? until bit 0 is set (second way, for an
#       adapter that cannot do a serial poll).
class SplitReadError(OSError):
    """The 2182 gave no usable reading (counts as a lost link)."""


class SplitRead:
    """One 2182 reading in steps: start(), poll() until result is set, take()."""

    POLL_MS = 250
    LIMIT_S = 30.0            # as long as the read timeout was before
    IO_TIMEOUT_MS = 2000      # each step is short, so a dead 2182 is noticed soon
    use_opc = False           # the second way; set for the class, so that a new
                              # session on the same adapter does not try again

    def __init__(self, k2182, log=print):
        self.k2182, self.log = k2182, log
        self.pending, self.result, self.end = False, None, 0.0
        self.dirty = False            # an old reply may still be waiting
        self.mav_seen = False
        try:
            k2182.timeout = self.IO_TIMEOUT_MS
        except Exception:
            pass                      # a dead session: start() finds out

    def start(self):
        self.pending, self.result = False, None
        try:
            if self.dirty or (not self.use_opc and int(self.k2182.read_stb()) & 16):
                self.k2182.clear()
                self.k2182.write(":ABOR")
                self.dirty = False
            # With a sample count above 1 a reading fails (-225) while old ones
            # are still in the buffer (p. 13-4).
            self.k2182.write(":TRAC:CLE")
            if self.use_opc:
                self.k2182.query("*ESR?")      # reading it clears an old "done"
                self.k2182.write(":INIT")
                self.k2182.write("*OPC")
            else:
                self.k2182.write(":READ?")
            self.pending, self.end = True, time.monotonic() + self.LIMIT_S
        except Exception as exc:
            self._fail(exc)

    def poll(self):
        try:
            if self.use_opc:
                ready = int(float(self.k2182.query("*ESR?"))) & 1
            else:
                ready = int(self.k2182.read_stb()) & 16
            if ready:
                reply = self.k2182.query(":FETC?") if self.use_opc else self.k2182.read()
                values = [float(v) for v in reply.strip().split(",")]
                bad = any(not math.isfinite(v) or abs(v) >= 9.9e37 for v in values)
                self.result = (float("nan") if bad else sum(values) / len(values), None)
                self.pending, self.mav_seen = False, True
            elif time.monotonic() >= self.end:
                raise SplitReadError(f"no reading within {self.LIMIT_S:g} s")
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc):
        self.drop()
        if not self.use_opc and not self.mav_seen and self._no_serial_poll(exc):
            SplitRead.use_opc = True
            self.log("The serial poll does not work with this 2182 or GPIB adapter; "
                     "asking it with *ESR? instead.")
            self.start()
            return
        self.result = (None, exc)

    def _no_serial_poll(self, exc):
        if isinstance(exc, (NotImplementedError, AttributeError)) or "NSUP" in str(exc):
            return True
        if not isinstance(exc, SplitReadError):
            return False
        try:                                  # never ready, but does it answer?
            self.k2182.clear()
            return "2182" in str(self.k2182.query("*IDN?"))
        except Exception:
            return False

    def drop(self):
        """Forget the reading under way. Nothing is sent, the link may be down."""
        self.pending, self.result, self.dirty = False, None, True

    def take(self):
        """The finished reading in volts (NaN for an overflow), once."""
        (value, error), self.result = self.result or (None, "none was started"), None
        if error is not None:
            raise SplitReadError(str(error) or type(error).__name__)
        return value


def finished_voltage(split, meter, ask):
    """What the window has waited for, through MeterRetry (misses, back-off).
    split None: ask() reads the 2182 in one go."""
    if split is not None and split.result is None:
        return float("nan")                   # MeterRetry rests, none was started
    try:
        return meter.read(ask) if meter else ask()
    finally:
        if split is not None:
            split.result = None               # if not used now, it is too old later


def quiet_2182(k2182):
    """Before the reset at the end: end a reading under way. Never raises."""
    try:
        k2182.timeout = 2000                   # a dead bus must not hold up the rest
        k2182.clear()
    except Exception:
        pass


class SplitReadLoop:
    """The window's part. Its loop returns at once while this says True."""

    def _loop_later(self, ms, again):
        """The next step of the run. One slot, so never two loops at a time."""
        self._cancel_loop()
        self._loop_after_id = self.root.after(ms, again)

    def _cancel_loop(self):
        after_id, self._loop_after_id = getattr(self, "_loop_after_id", None), None
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass

    def _split(self):
        """The reader for the present 2182 session; None if it cannot be polled."""
        b = self.backend
        inst = getattr(b, "k2182", None)
        if not hasattr(type(inst), "read_stb"):
            b.split = None
            return None
        split = getattr(b, "split", None)
        if split is None or split.k2182 is not inst:
            split = b.split = SplitRead(inst, self.log)
        return split

    def _reading_2182(self, again):
        """True while a 2182 reading is under way; again() is then called later.
        False: go on, the reading is done, or it is not time to ask."""
        split = self._split()
        if split is None or split.result is not None:
            return False
        if split.pending:
            split.poll()
        else:
            meter = getattr(self.backend, "meter", None)
            if meter is not None and time.monotonic() < meter.next_try:
                return False                  # silent before: NaN, T is still logged
            split.start()
            self._cutoff_checked = time.monotonic()
        if not split.pending:
            return False
        self._loop_later(split.POLL_MS, again)
        return True

    def _drop_reading(self):
        """The controller was lost: this voltage would get the wrong T."""
        split = getattr(self.backend, "split", None)
        if isinstance(split, SplitRead):
            split.drop()
# === end of SPLIT 2182 READ BLOCK ============================================


class VT_Backend_Passive:
    """ Manages communication for passive monitoring. """

    split = None      # SplitRead while the window measures (SPLIT-READ-1)

    # Cryocon input channel used for thermometry (fixed, as on the
    # Lakeshore version which always reads input A).
    CC_CHANNEL = 'A'

    # '' or why the K6221 is not known to be off. Set only when it is switched
    # off or its link is lost, so that a Start that fails later keeps the warning.
    source_problem = ""

    def __init__(self):
        self.k6221, self.k2182, self.cryocon = None, None, None
        self.last_current_a = 0.0
        self.filter_results = {}
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"Could not initialize VISA: {e}")
                self.rm = None
        else:
            self.rm = None
        self.last_compliance_tripped = False

    def connect(self, k6221_visa, k2182_visa, cc_visa):
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        # Kept so reconnect() can rebuild all three sessions mid-run.
        self._connect_args = (k6221_visa, k2182_visa, cc_visa)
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
        print(f"  K6221 Connected: {k6221_idn}")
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
            self.source_problem = self._source_off(print)
            raise
        self.k2182 = k2182
        print(f"  K2182/2182A Connected: {k2182_idn}")
        # A settle delay and a retried first '*IDN?': on 28 Aug 2026 the
        # very first query of a session died inside viWrite with
        # VI_ERROR_TMO seconds after a bus scan had identified the
        # instrument. open_cryocon_session also refuses a non-Cryocon.
        try:
            self.cryocon, cc_idn = open_cryocon_session(cc_visa)
            print(f"  Cryocon Connected: {cc_idn}")
            self._verify_units()
        except Exception:
            if self.cryocon is not None:
                try:
                    self.cryocon.close()
                except Exception:
                    pass
                self.cryocon = None
            try:
                self.k2182.close()
            except Exception:
                pass
            self.k2182 = None
            self.source_problem = self._source_off(print)
            raise

    def _verify_units(self):
        """Confirm the channel reports Kelvin.

        INPUT? returns the reading in the channel's own display units, so a
        channel left in C or F would silently log wrong numbers. This is a
        query only -- the units are never changed from here.
        """
        units = self.cryocon.query(
            f'INPUT {self.CC_CHANNEL}:UNITS?').strip().upper()
        if not units.startswith('K'):
            raise ValueError(
                f"Cryocon channel {self.CC_CHANNEL} is reporting in "
                f"'{units}', not Kelvin. Set that channel to K on the "
                "Cryocon front panel (this program never writes to it).")
        print(f"  Cryocon channel {self.CC_CHANNEL} display units: K")

    def read_temperature(self):
        """Read the Cryocon channel in Kelvin; NaN on a sensor fault.

        A status reply ('-------' or '.......') is retried in place, because
        dashes during an input range switch clear within a second and must
        not cost a data point. If it still will not read, NaN comes back
        rather than an exception: the run keeps its electrical data and
        carries on, and the reading resumes on its own when the sensor
        does. A genuine comm failure still raises.
        """
        # parse_cryocon_number names the condition and copes with a reply
        # such as '77.350K', which the plain float() call rejected outright.
        for attempt in range(CRYOCON_READ_RETRIES + 1):
            raw = self.cryocon.query(f'INPUT? {self.CC_CHANNEL}').strip()
            try:
                return parse_cryocon_number(raw, "temperature",
                                            channel=self.CC_CHANNEL)
            except CryoconStatusError as e:
                if attempt < CRYOCON_READ_RETRIES:
                    time.sleep(CRYOCON_READ_RETRY_S)
                    continue
                self._sensor_faults = getattr(self, '_sensor_faults', 0) + 1
                if (self._sensor_faults <= 5
                        or self._sensor_faults % 25 == 0):
                    print(f"  Sensor fault #{self._sensor_faults}: "
                          f"temperature logged as NaN, run continues. {e}")
                return float('nan')

    def configure_instruments(self, current_ma, compliance_v,
                              enable_lpas=False, enable_dfil=True, log_fn=None):
        # The Cryocon needs no configuration: it is read passively and its
        # heater, control loops and settings are deliberately left untouched.
        self._configure_args = (current_ma, compliance_v, enable_lpas, enable_dfil)

        # Keithley 2182/2182A FIRST, then 6221 DC source (non-Delta, separate GPIB)
        current_a = float(current_ma) * 1e-3
        rng = abs(current_a) if abs(current_a) > 0 else None
        self.last_compliance_tripped = False
        self.filter_results = setup_k2182(
            self.k2182,
            enable_lpas=bool(enable_lpas),
            enable_dfil=bool(enable_dfil),
            log_fn=log_fn,
        )
        self.last_current_a = setup_k6221(
            self.k6221, float(compliance_v),
            current_range_a=rng,
            initial_current_a=current_a,
            log_fn=log_fn,
        )
        self.k6221.timeout = 3000       # short status questions only from here on
        return self.filter_results

    def _check_compliance_tripped(self):
        """Query K6221 voltage compliance bit (STAT:MEAS:COND? bit B3 = 8)."""
        return k6221_compliance_tripped(self.k6221)


    def _read_2182(self):
        """The reading the window has waited for; without it, one in one go."""
        if self.split is None:
            return read_k2182_voltage(self.k2182)
        try:
            return self.split.take()
        except SplitReadError as exc:
            raise RuntimeError(f"K2182/2182A reading failed: {exc}") from exc

    def get_measurement(self):
        voltage = self._read_2182()

        # Cryocon temperature reading
        temperature = self.read_temperature()
        self.last_compliance_tripped = self._check_compliance_tripped()
        return temperature, voltage

    def reconnect(self):
        """Close all three sessions and rebuild them from the Start settings.

        Used by the GUI's retry-forever loop after a comm failure. The
        K6221 and K2182 go through the same connect + configure_instruments()
        sequence as at Start (K6221 reset, current source, compliance,
        output on; K2182 reset), so a power-cycled instrument comes back
        exactly as Start left it. The Cryocon is re-opened through
        open_cryocon_session() and its units re-checked; nothing is
        written to it.
        """
        self._close_sessions()
        self.connect(*self._connect_args)
        self.configure_instruments(*self._configure_args)

    def _close_sessions(self):
        """Drop every session without talking to the instruments: after a
        comm failure a shutdown() would only add VISA timeouts, and
        configure_instruments() resets both Keithleys anyway."""
        if self.k6221 is not None:
            # Stop during the reconnect tries has no handle left to ask.
            self.source_problem = "the link was lost during the run"
            try:
                self.k6221.write("OUTP OFF")
            except Exception:
                pass
            finally:
                try:
                    self.k6221.close()
                except Exception:
                    pass
        for session in (self.k2182, self.cryocon):
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
        self.k6221, self.k2182, self.cryocon = None, None, None
        self.split = None

    def _source_off(self, log):
        """Ramp to 0, output off, read back, close (SOURCE-OFF-1, 25 Dec 2026).
        Returns '' or why the 6221 is not known to be off; never raises."""
        k, problem = self.k6221, ""
        for attempt in range(2):
            try:
                problem = ""
                try:
                    k.timeout = 2000      # a dead bus must not hold up the rest
                    # Before the off commands, as it could drop one still
                    # waiting. After it no late "0" can pass for "off".
                    k.clear()
                    time.sleep(0.2)
                except Exception as exc:
                    problem = f"device clear failed: {exc}"
                for prob in shutdown_k6221(k, last_current_a=self.last_current_a, close=False):
                    log(f"  WARN: {prob}")
                self.last_current_a = 0.0
                problem = problem or output_off_problem(k.query)
            except BaseException as exc:  # a Ctrl+C too: the output must go off
                problem = str(exc) or type(exc).__name__
            if not problem:
                break
        try:
            k.close()
        except Exception as exc:
            log(f"  WARN: K6221 close failed: {exc}")
        self.k6221 = None
        return problem

    def shutdown(self):
        self.last_compliance_tripped = False
        self.split = None
        if self.k6221:                # stays if a Ctrl+C ends this early
            self.source_problem = "switching off was not finished"
        if self.k6221:
            self.source_problem = self._source_off(print)
        if self.k2182:
            try:
                quiet_2182(self.k2182)
                self.k2182.write("*RST")
                self.k2182.write(":INIT:CONT ON")
            except Exception:
                pass
            finally:
                try:
                    self.k2182.close()
                except Exception:
                    pass
                self.k2182 = None
        if self.cryocon:
            try:
                # Passive: close the session only. No STOP and no heater or
                # loop command, so the Cryocon carries on undisturbed.
                self.cryocon.close()
            except Exception:
                pass
            finally:
                self.cryocon = None
        print("  Instruments shut down and disconnected.")

# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class VT_GUI_Passive(SplitReadLoop):
    # 1.0: Cryocon 34 port of the L350 module.
    # 1.1: 25 Sep 2026, unattended-run hardening (see module docstring).
    # 1.0: Non-Delta K6221 + K2182/2182A (separate GPIB).
    PROGRAM_VERSION = "1.2"
    RECONNECT_BACKOFF_S = (5, 10, 30, 60)  # wait before each reconnect try; last one repeats
    # SetThreadExecutionState flags (Windows keep-awake during a run)
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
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

    def __init__(self, root):
        self.root = root
        self._base_title = (
            f"K6221/2182 & Cryocon 34: R-T (T-Sensing) v{self.PROGRAM_VERSION}")
        self.root.title(self._base_title)
        self.root.geometry("1600x950")
        self.root.minsize(1400, 800)
        self.root.configure(bg=self.CLR_BG_DARK)
        self.is_running = False
        # Unattended-run state: ONE pending after() id for the whole
        # measure/reconnect chain, the comm-failure count that picks the
        # backoff, and the in-order buffer for rows a disk write refused.
        self._after_id = None
        self._comm_failures = 0
        self._pending_rows = deque(maxlen=20000)
        self._write_error_logged = False
        self.logo_image = None
        self.backend = VT_Backend_Passive()
        self.data_storage = {
            'temperature': [],
            'voltage': [],
            'resistance': []}
        self.filter_2182_analog_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_2182_digital_var = tk.BooleanVar(master=self.root, value=True)
        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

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
        style.configure(
            'TCombobox',
            fieldbackground=self.CLR_INPUT_BG,
            foreground=self.CLR_FG_LIGHT,
            arrowcolor=self.CLR_FG_LIGHT,
            selectbackground=self.CLR_ACCENT_BLUE,
            selectforeground=self.CLR_FG_LIGHT)
        mpl.rcParams.update({'font.family': 'Segoe UI',
                             'font.size': 11,
                             'axes.titlesize': 15,
                             'axes.labelsize': 13})

    def create_widgets(self):
        font_title_main = ('Segoe UI', self.FONT_BASE[1] + 4, 'bold')
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        ttk.Label(
            header,
            text="K6221/2182 & Cryocon 34: R-T (T-Sensing)",
            style='Header.TLabel',
            font=font_title_main,
            foreground=self.CLR_ACCENT_GOLD).pack(
            side='left',
            padx=20,
            pady=10)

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
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'Keithley 2182', 'Cryocon 34'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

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
        # This is now the scrollable_frame
        left_panel = ttk.Frame(canvas, padding=5)
        left_panel.bind(
            "<Configure>",
            lambda e: canvas.configure(
                scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=left_panel, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        # Keep the inner frame exactly as wide as the canvas viewport, so
        # widgets are never clipped on the right edge (they reflow instead),
        # and remember the frame so the sash logic can measure its true width.
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = left_panel

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        right_panel = self._create_right_panel(self.main_pane)
        self.main_pane.add(right_panel, weight=1)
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
        try:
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
        details_text = ("Program Name: R vs. T (T-Sensing)\n"
                        "Instruments: K6221, K2182, Cryocon 34\n"
                        "Measurement Range: 1 µΩ to 100 MΩ")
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
        container = ttk.LabelFrame(panel, text='Live R-T Curve')
        container.pack(fill='both', expand=True)
        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG)
        self.ax_main = self.figure.add_subplot(111)
        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=4, linestyle='-')
        self.ax_main.set_title("Waiting for logging...", fontweight='bold')
        self.ax_main.set_xlabel("Temperature (K)")
        self.ax_main.set_ylabel("Resistance (Ω)")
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

        settings_frame = ttk.LabelFrame(container, text='Measurement Settings')
        settings_frame.grid(row=0, column=0, sticky='nsew', pady=(0, 5))
        settings_frame.grid_columnconfigure(1, weight=1)
        self._create_entry(settings_frame, "Source Current (mA)", "1", 0)
        self._create_entry(settings_frame, "Compliance (V)", "10", 1)
        self._create_entry(settings_frame, "Logging Delay (s)", "1", 2)

        flt_box = ttk.Frame(settings_frame)
        flt_box.grid(row=3, column=0, columnspan=4, sticky="w", padx=10, pady=2)
        self.filter_2182_analog_cb = ttk.Checkbutton(
            flt_box, text="2182 Analog Filter (LPAS)",
            variable=self.filter_2182_analog_var)
        self.filter_2182_analog_cb.pack(anchor="w", pady=1)
        _ToolTip(self.filter_2182_analog_cb, "2182/2182A analog low-pass filter (default OFF). Adds ~125 ms/ADC settling penalty and attenuates AC signals on the 10 mV range.")
        self.filter_2182_digital_cb = ttk.Checkbutton(
            flt_box, text="2182 Digital Filter (DFIL)",
            variable=self.filter_2182_digital_var)
        self.filter_2182_digital_cb.pack(anchor="w", pady=1)
        _ToolTip(self.filter_2182_digital_cb, "2182/2182A digital moving filter (default ON). Smooths low-level voltage noise on channel 1.")

        visa_frame = ttk.LabelFrame(container, text='Instrument Addresses')
        visa_frame.grid(row=1, column=0, sticky='nsew')
        visa_frame.grid_columnconfigure(1, weight=1)
        self.cc_cb = self._create_combobox(visa_frame, "Cryocon 34 VISA", 0)
        self.k6221_cb = self._create_combobox(
            visa_frame, "Keithley 6221 VISA", 1)
        self.k2182_cb = self._create_combobox(
            visa_frame, "Keithley 2182/2182A VISA", 2)

    def _create_control_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='File Control')
        frame.grid(row=grid_row, column=0, sticky='new', pady=5)
        frame.grid_columnconfigure(0, weight=1)
        self._create_entry(frame, "Sample Name", "Sample_VT_Passive", 0)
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
    # Unattended-run helpers (v1.1). Copied from the pattern in
    # Temprature_Scan_Passive_CC34_E4980A_GUI.py, not imported: every PICA
    # program stays self-contained.
    # ------------------------------------------------------------------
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
        """Audible alert (Tk thread only). Beeps in a daemon thread so the
        GUI never blocks; falls back to the Tk bell. Used instead of modal
        dialogs: a message box nobody is there to click must never sit
        over an overnight run."""
        if HAS_WINSOUND:
            def _do_beep():
                try:
                    for _ in range(max(1, times)):
                        winsound.Beep(1000, 500)
                        time.sleep(0.2)
                except Exception:
                    pass
            threading.Thread(target=_do_beep, daemon=True).start()
        else:
            try:
                self.root.bell()
            except Exception:
                pass

    def _set_banner(self, text=""):
        """Show run state in the window title and the plot title, readable
        from across the room. An empty text restores the normal titles.
        Never allowed to break the run."""
        try:
            self.root.title(f"{self._base_title} -- {text}"
                            if text else self._base_title)
            self.ax_main.set_title(
                text if text else f"R-T Curve: {self.params['name']}")
            self.canvas.draw_idle()
        except Exception:
            pass

    def _schedule(self, delay_ms, callback):
        """Schedule the next step of the run, replacing any step still
        pending. One slot for the measurement tick AND the reconnect
        attempt, so two after() chains can never share the VISA sessions
        (two live chains froze a window in this repo) and Stop has exactly
        one id to cancel."""
        self._cancel_pending()
        self._after_id = self.root.after(int(delay_ms), callback)

    def _cancel_pending(self):
        after_id, self._after_id = self._after_id, None
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass

    def _durable_write(self, path, text):
        """Append text and force it to the physical disk immediately.
        newline='' keeps the row's own \\r\\n exactly as csv wrote it."""
        with open(path, 'a', newline='', encoding='utf-8') as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())

    def _write_or_buffer(self, path, text):
        """Write a row durably; on a disk/share hiccup, buffer it for retry
        so measured data is never silently dropped. While rows are
        pending, new rows join the buffer to keep the file in order."""
        if self._pending_rows:
            self._pending_rows.append((path, text))
            return
        try:
            self._durable_write(path, text)
        except OSError as e:
            self._pending_rows.append((path, text))
            if not self._write_error_logged:
                self._write_error_logged = True
                self.log(f"WRITE ERROR: {e} -- buffering rows and "
                         "retrying before every new point.")

    def _flush_pending_rows(self):
        while self._pending_rows:
            path, text = self._pending_rows[0]
            try:
                self._durable_write(path, text)
            except OSError:
                return   # still failing; keep the buffer, retry next point
            self._pending_rows.popleft()
        if self._write_error_logged:
            self._write_error_logged = False
            self.log("Write path recovered; buffered rows flushed.")

    def start_experiment(self):
        self._compliance_active = False
        # Idempotent: a second Start while a run is live must not open a
        # second after() chain on the same sessions.
        if self.is_running:
            return
        try:
            self.params = self._validate_and_get_params()
            self.log("Connecting to instruments...")
            self.backend.connect(
                self.params['k6221_visa'],
                self.params['k2182_visa'],
                self.params['cc_visa'])
            flt_res = self.backend.configure_instruments(
                self.params['current_ma'], self.params['compliance_v'],
                enable_lpas=self.params.get('enable_lpas', False),
                enable_dfil=self.params.get('enable_dfil', True),
                log_fn=self.log)
            self.params['filter_results'] = flt_res
            self.log("All instruments connected and configured (K6221 DC + K2182/2182A).")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"{self.params['name']}_{ts}_RT_Passive.csv"
            self.data_filepath = os.path.join(
                self.params['save_path'], filename)
            with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
                f.write(_ascii_safe(f"# {format_k2182_filter_header(self.params.get('enable_lpas', False), self.params.get('enable_dfil', True), self.params.get('filter_results'))}") + "\n")
                writer = csv.writer(f)
                writer.writerow(["Temperature (K)", "Voltage (V)",
                                "Resistance (Ohm)", "Elapsed Time (s)",
                                "Compliance"])

            self.set_ui_state(running=True)
            for key in self.data_storage:
                self.data_storage[key].clear()
            self.line_main.set_data([], [])
            # Window and plot title back to normal after a previous run.
            self._set_banner("")
            self.log("Starting passive logging...")
            self.start_time = time.time()
            self._comm_failures = 0
            self._pending_rows.clear()
            self._write_error_logged = False
            self._set_keep_awake(True)   # overnight run: no system sleep
            self._schedule(100, self._experiment_loop)
        except Exception as e:
            self._set_keep_awake(False)
            self.backend.shutdown()
            self._set_banner(self._source_warning() or "Start failed.")
            self.log(f"ERROR: {traceback.format_exc()}")
            # Pre-run and user-initiated (Start was just clicked), so a
            # dialog is fine here; nothing after this point opens one.
            messagebox.showerror("Start Failed", f"{e}")

    def _source_warning(self):
        """After a shutdown: log it if the K6221 is not known to be off. Returns
        the text for the banner ('' if it is off). No dialog: the run may
        have been unattended."""
        problem = getattr(self.backend, 'source_problem', '')
        if not (problem and isinstance(problem, str)):
            return ""
        text = "K6221 OUTPUT NOT CONFIRMED OFF - CHECK ITS FRONT PANEL"
        self.log(f"CRITICAL: {text} ({problem})")
        return text

    def stop_experiment(self, reason=""):
        if not self.is_running:
            return
        self.log(
            f"Stopping... {reason}" if reason else "Stopping by user request.")
        self.is_running = False
        # The next tick or a pending reconnect, whichever is waiting.
        self._cancel_pending()
        # Last chance for rows a failed disk write left in the buffer.
        self._flush_pending_rows()
        if self._pending_rows:
            self.log(f"WARNING: {len(self._pending_rows)} buffered row(s) "
                     f"could not be written to {self.data_filepath}.")
        self.backend.shutdown()
        source_on = self._source_warning()
        self._set_keep_awake(False)  # allow system sleep again
        self.set_ui_state(running=False)
        self._set_banner(source_on or "Logging stopped.")   # window and plot title
        if reason:
            # UNATTENDED POLICY: no message box -- log, title and a beep.
            self.log(f"Experiment finished. Reason: {reason}")
            self._beep()

    def _loop_later(self, ms, again):
        self._schedule(ms, again)       # this window has its own single slot

    def _experiment_loop(self):
        self._after_id = None           # this tick has fired
        if not self.is_running:
            return
        try:
            if self._reading_2182(self._experiment_loop):
                return
            temp, voltage = self.backend.get_measurement()
        except Exception:
            # Comm glitch (GPIB/VISA/instrument power blip): never give
            # up -- log, back off, reconnect, resume. A sensor fault is
            # not one of these: read_temperature() returns NaN for it.
            self._on_comm_error()
            return
        self._comm_failures = 0
        try:
            tripped_raw = getattr(self.backend, 'last_compliance_tripped', False)
            tripped = bool(tripped_raw) if tripped_raw is not None else False
            comp_str = "?" if tripped_raw is None else ("1" if tripped else "0")
            if tripped_raw is None:
                self.log("WARN: K6221 compliance status query failed (unknown).")
            elif tripped and not getattr(self, '_compliance_active', False):
                self.log(
                    "WARNING: Keithley 6221 voltage compliance tripped! "
                    "Check sample connections, sensing wires, interlock, or compliance limit.")
            elif not tripped and getattr(self, '_compliance_active', False):
                self.log("Keithley 6221 voltage compliance cleared.")
            self._compliance_active = tripped
            elapsed = time.time() - self.start_time
            resistance = voltage / \
                (self.params['current_ma'] * 1e-3) if self.params['current_ma'] != 0 else float('inf')
            self.log(f"T: {temp:.3f} K | R: {resistance:.4e} Ω")

            self.data_storage['temperature'].append(temp)
            self.data_storage['voltage'].append(voltage)
            self.data_storage['resistance'].append(resistance)
            # Byte for byte what csv.writer(f).writerow() wrote before:
            # plain numbers need no quoting and the excel dialect ends a
            # row with \r\n. Written with fsync, buffered on a disk error.
            row = ",".join([f"{temp:.4f}", f"{voltage:.6e}",
                            f"{resistance:.6e}", f"{elapsed:.2f}",
                            comp_str]) + "\r\n"
            self._flush_pending_rows()
            self._write_or_buffer(self.data_filepath, row)
            self.line_main.set_data(
                self.data_storage['temperature'],
                self.data_storage['resistance'])
            self.ax_main.relim()
            self.ax_main.autoscale_view()
            self.canvas.draw_idle()
        except Exception:
            # A plot or log fault is not a comm fault: no reconnect, the
            # run carries on (as the reference's GUI-side handler does).
            self.log("GUI ERROR (non-fatal, run continues): "
                     f"{traceback.format_exc(limit=3)}")
        self._schedule(int(self.params['delay_s'] * 1000),
                       self._experiment_loop)

    def _on_comm_error(self):
        """Called from inside the except block of a failed tick."""
        self._comm_failures += 1
        self.log(f"COMM ERROR (failure #{self._comm_failures}): "
                 f"{traceback.format_exc(limit=3)}")
        self._beep()
        self._schedule_reconnect()

    def _schedule_reconnect(self):
        """Escalating wait, 5 -> 10 -> 30 -> 60 s, then 60 s for ever. The
        wait is an after() slot, so the window and Stop stay live."""
        backoffs = self.RECONNECT_BACKOFF_S
        delay_s = backoffs[min(max(self._comm_failures, 1) - 1,
                               len(backoffs) - 1)]
        self.log(f"Reconnect attempt in {delay_s} s "
                 "(Stop stays responsive)...")
        self._set_banner(f"RECONNECTING (next try in {delay_s} s)")
        self._schedule(delay_s * 1000, self._attempt_reconnect)

    def _attempt_reconnect(self):
        self._after_id = None           # this attempt has fired
        if not self.is_running:
            return
        self.log("Reconnecting to instruments...")
        try:
            self.backend.reconnect()
        except Exception as e:
            self._comm_failures += 1
            self.log(f"Reconnect failed: {e}")
            self._schedule_reconnect()
            return
        # The elapsed-time origin (self.start_time) is left alone, so the
        # file's time column runs on straight across the outage.
        self.log("Reconnected. Resuming measurement.")
        self._set_banner("")
        self._schedule(100, self._experiment_loop)

    def _validate_and_get_params(self):
        try:
            params = {
                'name': self.entries["Sample Name"].get().strip(),
                'save_path': self.entries["Save Location"].get().strip(),
                'cc_visa': self.cc_cb.get(),
                'current_ma': float(
                    self.entries["Source Current (mA)"].get()),
                'compliance_v': float(
                    self.entries["Compliance (V)"].get()),
                'delay_s': float(
                    self.entries["Logging Delay (s)"].get()),
                'k6221_visa': self.k6221_cb.get(),
                'k2182_visa': self.k2182_cb.get(),
                'enable_lpas': bool(self.filter_2182_analog_var.get()),
            'enable_dfil': bool(self.filter_2182_digital_var.get())}
            if not all([params['name'], params['save_path'], params['cc_visa'],
                        params['k6221_visa'], params['k2182_visa']]):
                raise ValueError("All fields must be filled.")
            validate_k6221_params(params['current_ma'], params['compliance_v'])
            if not math.isfinite(params['delay_s']) or params['delay_s'] <= 0:
                raise ValueError("Logging Delay (s) must be a finite number greater than 0.")
            return params
        except Exception as e:
            raise ValueError(f"Invalid parameter input: {e}")

    def set_ui_state(self, running: bool):
        self.is_running = running
        state = 'disabled' if running else 'normal'
        self.start_button.config(state=state)
        for w in self.entries.values():
            w.config(state=state)
        cb_state = 'disabled' if running else 'readonly'
        for cb in (self.cc_cb, self.k6221_cb, self.k2182_cb,
                   ):
            if cb is not None:
                cb.config(state=cb_state)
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
            self.cc_cb['values'] = resources
            self.k6221_cb['values'] = resources
            self.k2182_cb['values'] = resources
            default_k6221_addr = next(
                (r for r in resources if _is_gpib_address(r, K6221_ADDRESS_HINT)), None)

            # Pick the Cryocon by what it says it is, not by where it sits.
            # It now sits at address 23, and 12 (the Cryocon's own factory
            # address) is shared with the Lakeshores and the 6221.
            identities = identify_resources(self.backend.rm, resources)
            for r in resources:
                self.log(f"  {r}  ->  {identities.get(r, 'no reply')}")
            cryocon = next(
                (r for r in resources
                 if is_cryocon_idn(identities.get(r, ''))), None)
            if cryocon:
                self.cc_cb.set(cryocon)
                self.log(f"Cryocon identified at {cryocon} and selected.")
            else:
                hint = next(
                    (r for r in resources if _is_gpib_address(r, CRYOCON_ADDRESS_HINT)), None)
                if hint:
                    self.cc_cb.set(hint)
                    self.log(f"WARNING: no Cryo-con answered *IDN?. Selected "
                             f"{hint} on the factory address alone -- check "
                             f"the instrument is powered and in remote.")
                else:
                    self.log("WARNING: no Cryo-con found on the bus. Pick an "
                             "address manually if you know it.")
            default_k2182_addr = next(
                (r for r in resources if _is_gpib_address(r, K2182_ADDRESS_HINT)), None)
            if default_k2182_addr in resources:
                self.k2182_cb.set(default_k2182_addr)
            if default_k6221_addr in resources:
                self.k6221_cb.set(default_k6221_addr)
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
        ttk.Label(
            parent,
            text=f"{label_text}:").grid(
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
        if self.is_running:
            if not messagebox.askyesno(
                    "Exit", "Experiment is running. Stop and exit?"):
                return
            self.stop_experiment("Application closed by user.")
        problem = getattr(self.backend, 'source_problem', '')
        if problem and isinstance(problem, str):
            messagebox.showwarning(
                "K6221 OUTPUT NOT CONFIRMED OFF",
                f"Could not confirm that the K6221 output is off:\n\n{problem}\n\n"
                "Check its front panel before you touch the sample or leave.")
        self.root.destroy()


if __name__ == '__main__':
    if not PYVISA_AVAILABLE:
        messagebox.showerror(
            "Dependency Error",
            "PyVISA is not installed. Please run 'pip install pyvisa'.")
    else:
        root = tk.Tk()
        app = VT_GUI_Passive(root)
        root.mainloop()
