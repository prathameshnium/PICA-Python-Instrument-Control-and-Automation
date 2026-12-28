"""
Module: Delta_RT_K6221_K2182_CC34_Sensing_GUI.py
Purpose: GUI module for Delta RT K6221 K2182 CC34 Sensing GUI.
Legacy tag: v1 (old file-series number; current version is PROGRAM_VERSION)

         Cryocon Model 34 equivalent of
         Delta_RT_K6221_K2182_L350_Sensing_GUI.py. Measurement logic is
         unchanged: the Keithley 6221/2182 pair runs in delta mode while
         temperature is logged passively. Only the thermometry differs --
         temperature comes from Cryocon input channel A instead of
         Lakeshore 350 input A.

         The Cryocon is treated as READ ONLY. No *RST, no CONTROL/STOP, no
         heater, loop or configuration command is ever sent, so whatever is
         driving the temperature keeps running untouched.

         v8.2, 25 Sep 2026: unattended overnight-run hardening, the v1.3
         pattern of Temprature_Scan_Passive_CC34_E4980A_GUI.py. A comm
         error no longer ends the run: it is logged, both instruments are
         re-opened and the delta measurement re-armed exactly as at Start,
         with a 5 -> 10 -> 30 -> 60 s backoff, until they answer or Stop is
         pressed. Every data row is fsync'd (and buffered, then retried in
         order, if the disk or share hiccups); Windows is kept awake for
         the run; consecutive Cryocon queries are held CRYOCON_MIN_GAP_S
         apart; and once a run has started nothing opens a modal dialog --
         a runtime error or Stop is a console line, a banner and a beep.

Cryocon SCPI verified against the Cryo-con User's Guide; the command set is
common to the Model 32/32B/34 family:
  - INPUT? <ch>          -> channel temperature in that channel's display units
  - INPUT <ch>:UNITS?    -> display units (K, C, F, V or O)
  - GPIB: factory address 12, EOI framing, no EOS terminator
"""

import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, messagebox, scrolledtext, Canvas, filedialog
import sys
import os
import re
import math
import time
import traceback
import ctypes  # stdlib: Windows keep-awake (SetThreadExecutionState) during a run; the call is a try/except no-op elsewhere
from collections import deque  # stdlib: in-order buffer of data rows that failed to reach disk, retried every point
from datetime import datetime
import csv
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import threading
import queue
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


# --- winsound for unattended-run alerts (stdlib, Windows only; optional) ---
# A beep, not a dialog, is what announces a runtime error or a Stop.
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
except ImportError:
    pyvisa = None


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
#   4. CRYOCON_MIN_GAP_S was declared here and never applied (found
#      25 Sep 2026). open_cryocon_session() now hands back a
#      _PacedCryoconSession, which holds consecutive queries that far apart.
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
    """A Cryo-con session whose consecutive queries are CRYOCON_MIN_GAP_S apart.

    Back-to-back traffic once made this firmware refuse a command; the gap
    is the cure and the user wants the bus kept slow. Everything except
    query() -- close(), the timeout, anything else -- is forwarded to the
    real session untouched. There is deliberately no write() of its own:
    this module never writes to the Cryocon, and a stray write must reach
    the real session, where it can be seen, rather than hide in here.
    """

    def __init__(self, session):
        # Straight into __dict__ so __setattr__ below is not triggered:
        # these two belong to the proxy, every other name to the session.
        self.__dict__['_session'] = session
        self.__dict__['_last_io'] = 0.0

    def query(self, command):
        # The gap is read at call time, so a test can set it to 0.
        wait = CRYOCON_MIN_GAP_S - (time.time() - self._last_io)
        if wait > 0:
            time.sleep(wait)
        try:
            return self._session.query(command)
        finally:
            # Measured from the END of the exchange, failed ones included.
            self.__dict__['_last_io'] = time.time()

    def __getattr__(self, name):
        # Only reached for names the proxy does not hold itself.
        try:
            session = self.__dict__['_session']
        except KeyError:
            raise AttributeError(name) from None
        return getattr(session, name)

    def __setattr__(self, name, value):
        # .timeout and the like must land on the real VISA resource.
        setattr(self.__dict__['_session'], name, value)


def open_cryocon_session(visa_address, log=None):
    """Open a Cryo-con session, retrying the first '*IDN?'.

    Returns (instrument, idn), the instrument being a _PacedCryoconSession
    so every query on it, the '*IDN?' included, keeps CRYOCON_MIN_GAP_S
    from the one before. Raises ConnectionError if nothing answers, or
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
            inst = _PacedCryoconSession(rm.open_resource(visa_address))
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
        # Go up 2 levels: delta_mode -> keithley -> pica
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
        # Go up 2 levels: delta_mode -> keithley -> pica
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


def _fmt_filter_state(val):
    if val is True:
        return "ON"
    if val is False:
        return "OFF"
    return str(val)


def configure_delta_filters(
    keithley,
    nvpr,
    *,
    enable_2182_analog_filter=False,
    enable_2182_digital_filter=True,
    enable_6221_avg_filter=False,
    log_fn=None,
    ser_wait_s=0.2,
):
    """Query, log, and reconcile Keithley 2182 (LPAS/DFIL) and 6221 (SENS1:AVER) filters.

    Runs BEFORE SOUR:DELT:ARM. 2182 RS-232 passthrough commands are only sent
    when SOUR:DELT:NVPR? replied 1. Never raises on filter query/write timeout.
    """
    _log = log_fn if callable(log_fn) else print
    results = {
        "k2182_lpas_initial": "unknown",
        "k2182_lpas_final": "unknown",
        "k2182_dfil_initial": "unknown",
        "k2182_dfil_final": "unknown",
        "k6221_aver_initial": "unknown",
        "k6221_aver_final": "unknown",
        "k2182_lpas_requested": bool(enable_2182_analog_filter),
        "k2182_dfil_requested": bool(enable_2182_digital_filter),
        "k6221_aver_requested": bool(enable_6221_avg_filter),
    }

    def _ser_query(payload, max_polls=3):
        keithley.write(f'SYST:COMM:SER:SEND "{payload}"')
        if ser_wait_s:
            time.sleep(ser_wait_s)
        reply = ""
        for attempt in range(max(1, int(max_polls))):
            reply = str(keithley.query("SYST:COMM:SER:ENT?")).strip()
            if reply:
                return reply
            if attempt + 1 < max_polls and ser_wait_s:
                time.sleep(ser_wait_s)
        return reply

    def _ser_write(payload):
        keithley.write(f'SYST:COMM:SER:SEND "{payload}"')
        if ser_wait_s:
            time.sleep(ser_wait_s)

    if nvpr == 1:
        for tag, label, desired, key_prefix in (
            ("LPAS", "K2182 Analog Filter (LPAS)", bool(enable_2182_analog_filter), "k2182_lpas"),
            ("DFIL", "K2182 Digital Filter (DFIL)", bool(enable_2182_digital_filter), "k2182_dfil"),
        ):
            q_cmd = f":SENS:VOLT:CHAN1:{tag}?"
            try:
                raw = _ser_query(q_cmd)
                if not raw:
                    _log(f"WARN: {label} query returned empty reply (serial timeout?); skipping update.")
                    continue
                cur = _parse_filter_bool(raw)
                if cur is None:
                    _log(f"WARN: {label} returned unparseable reply (raw={raw!r}); skipping update.")
                    continue
                results[f"{key_prefix}_initial"] = _fmt_filter_state(cur)
                results[f"{key_prefix}_final"] = _fmt_filter_state(cur)
                _log(f"{label} initial state: {_fmt_filter_state(cur)} (raw={raw!r})")
                if cur != desired:
                    target = _fmt_filter_state(desired)
                    results[f"{key_prefix}_final"] = "unknown"
                    _log(f"{label} changing {_fmt_filter_state(cur)} -> {target}...")
                    _ser_write(f":SENS:VOLT:CHAN1:{tag} {target}")
                    rb_raw = _ser_query(q_cmd)
                    rb_val = _parse_filter_bool(rb_raw)
                    if rb_val is not None:
                        results[f"{key_prefix}_final"] = _fmt_filter_state(rb_val)
                        if rb_val == desired:
                            _log(f"{label} confirmed: {_fmt_filter_state(rb_val)} (raw={rb_raw!r})")
                        else:
                            _log(
                                f"WARN: {label} readback mismatch "
                                f"(requested {target}, read {_fmt_filter_state(rb_val)}, raw={rb_raw!r})."
                            )
                    else:
                        _log(f"WARN: {label} readback empty/unparseable (raw={rb_raw!r}).")
                else:
                    _log(f"{label} already matches requested state ({_fmt_filter_state(desired)}).")
            except Exception as exc:
                _log(f"WARN: {label} check failed ({type(exc).__name__}: {exc}).")
                _drop_late_k6221_reply(keithley)      # Delta is not armed yet
    else:
        _log(
            f"2182 RS-232 link not detected (SOUR:DELT:NVPR? = {nvpr}); "
            "skipping K2182 LPAS/DFIL filter check."
        )
        results["k2182_lpas_initial"] = "skipped"
        results["k2182_lpas_final"] = "skipped"
        results["k2182_dfil_initial"] = "skipped"
        results["k2182_dfil_final"] = "skipped"

    try:
        raw = str(keithley.query("SENS1:AVER:STAT?")).strip()
        if not raw:
            _log("WARN: K6221 Avg Filter (SENS1:AVER) query returned empty reply; skipping update.")
        else:
            cur = _parse_filter_bool(raw)
            if cur is None:
                _log(f"WARN: K6221 Avg Filter (SENS1:AVER) unparseable reply (raw={raw!r}); skipping update.")
            else:
                desired = bool(enable_6221_avg_filter)
                results["k6221_aver_initial"] = _fmt_filter_state(cur)
                results["k6221_aver_final"] = _fmt_filter_state(cur)
                _log(f"K6221 Avg Filter (SENS1:AVER) initial state: {_fmt_filter_state(cur)} (raw={raw!r})")
                if cur != desired:
                    target = _fmt_filter_state(desired)
                    results["k6221_aver_final"] = "unknown"
                    _log(f"K6221 Avg Filter (SENS1:AVER) changing {_fmt_filter_state(cur)} -> {target}...")
                    keithley.write(f"SENS1:AVER:STAT {target}")
                    rb_raw = str(keithley.query("SENS1:AVER:STAT?")).strip()
                    rb_val = _parse_filter_bool(rb_raw)
                    if rb_val is not None:
                        results["k6221_aver_final"] = _fmt_filter_state(rb_val)
                        if rb_val == desired:
                            _log(f"K6221 Avg Filter (SENS1:AVER) confirmed: {_fmt_filter_state(rb_val)} (raw={rb_raw!r})")
                        else:
                            _log(
                                f"WARN: K6221 Avg Filter (SENS1:AVER) readback mismatch "
                                f"(requested {target}, read {_fmt_filter_state(rb_val)}, raw={rb_raw!r})."
                            )
                    else:
                        _log(f"WARN: K6221 Avg Filter (SENS1:AVER) readback empty/unparseable (raw={rb_raw!r}).")
                else:
                    _log(f"K6221 Avg Filter (SENS1:AVER) already matches requested state ({_fmt_filter_state(desired)}).")
    except Exception as exc:
        _log(f"WARN: K6221 Avg Filter (SENS1:AVER) check failed ({type(exc).__name__}: {exc}).")
        _drop_late_k6221_reply(keithley)      # Delta is not armed yet

    return results


def format_filter_header(
    enable_2182_analog_filter=False,
    enable_2182_digital_filter=True,
    enable_6221_avg_filter=False,
    results=None,
):
    """Return an ASCII-safe header summary string for the CSV metadata."""
    if isinstance(results, dict):
        lpas = results.get("k2182_lpas_final", _fmt_filter_state(bool(enable_2182_analog_filter)))
        dfil = results.get("k2182_dfil_final", _fmt_filter_state(bool(enable_2182_digital_filter)))
        aver = results.get("k6221_aver_final", _fmt_filter_state(bool(enable_6221_avg_filter)))
    else:
        lpas = _fmt_filter_state(bool(enable_2182_analog_filter))
        dfil = _fmt_filter_state(bool(enable_2182_digital_filter))
        aver = _fmt_filter_state(bool(enable_6221_avg_filter))
    return f"Filters: 2182_LPAS={lpas}; 2182_DFIL={dfil}; 6221_AVER={aver}"


# -----------------------------------------------------------------------------
# K6221 DELTA RECOVERY BLOCK (byte-identical in the 8 Delta Mode GUIs; checked
# by tests/test_delta_k6221_recovery.py, so change it in all of them)
#
# An armed 6221 ignores ordinary commands, *IDN? included. A run that ended on
# a bus error therefore left Delta Mode on, and the next Start failed on its
# first *IDN?. Everything here starts with a Selected Device Clear, which is
# addressed to the 6221 only: no interface clear, no rm.close(), because the
# Lake Shore units share the bus.
# -----------------------------------------------------------------------------

K6221_ON_BANNER = "CRITICAL: K6221 MAY STILL BE ON - PRESS LOCAL->EXIT OR START"
K6221_ON_TITLE = "K6221 MAY STILL BE ON"
K6221_ON_HELP = (
    "K6221 OFF was NOT confirmed: Delta Mode and its current may still be on. "
    "On the 6221 front panel press LOCAL, then EXIT (or OUTPUT OFF), "
    "or click Start to auto-recover (the 6221 is cleared before the new run)."
)
K6221_FATAL_ARM_ERRORS = (-221, -241, 419)
# SOUR:DELT:ARM? while arming, and after an abort: the lab 6221 took 2.4 s to
# answer it then (28 Dec 2026, 6 of 6).
K6221_ARM_TIMEOUT_MS = 5000
# After a failed clear or write the next command waits this long only: a live
# 6221 takes a command within milliseconds, a dead bus takes none.
K6221_DEAD_TIMEOUT_MS = 1000
K6221_BUS_DEAD = "bus dead (no command and no device clear got through)"
_NO_TIMEOUT = object()


class K6221StillOnError(RuntimeError):
    """A verified 6221 still reports Delta Mode armed after the recovery."""


def is_k6221_idn(idn):
    """True for a Keithley 6221 *IDN? reply. The maker and the model field are
    checked: '6221' alone also occurs in a stale reading (+1.662210E-03)."""
    text = str(idn or "").upper().replace(" ", "")
    fields = text.split(",")
    return "KEITHLEY" in text and "6221" in (fields[1] if len(fields) > 1 else text)


def _swap_k6221_timeout(inst, value):
    """Set inst.timeout and return the old value (_NO_TIMEOUT if it has none)."""
    if value is _NO_TIMEOUT:
        return _NO_TIMEOUT
    try:
        old = inst.timeout
        inst.timeout = value
        return old
    except Exception:          # no such attribute, or the session is dead
        return _NO_TIMEOUT


def _k6221_query(inst, command, timeout_ms=3000):
    """One query under its own short timeout; the session timeout is put back."""
    old = _swap_k6221_timeout(inst, timeout_ms)
    try:
        return str(inst.query(command)).strip()
    finally:
        _swap_k6221_timeout(inst, old)


def _clear_k6221(inst):
    """Selected Device Clear, if the session has one. Returns the error or None."""
    clear = getattr(inst, "clear", None)
    if callable(clear):
        try:
            clear()
        except Exception as e:
            return e
    return None


def _drop_late_k6221_reply(inst):
    """Device clear with a short timeout. Never while Delta runs: it ends it."""
    old = _swap_k6221_timeout(inst, K6221_DEAD_TIMEOUT_MS)
    _clear_k6221(inst)
    _swap_k6221_timeout(inst, old)


def refuse_status_number(reply):
    """A Delta reading is '+1.2E-06,+2.1E-01'. A bare '136' or '1' is a late
    answer to a status question and must not be saved as volts."""
    if str(reply).strip().lstrip("+-").isdigit():
        raise ValueError(f"the 6221 sent {str(reply).strip()!r} instead of a reading")


def _read_k6221_errors(inst, max_reads=8):
    """Read SYST:ERR? until code 0. Returns ([(code, reply), ...], exception)."""
    errors = []
    for _ in range(max_reads):
        try:
            raw = _k6221_query(inst, "SYST:ERR?")
        except Exception as e:
            return errors, e
        try:
            code = int(float(raw.split(",")[0]))
        except ValueError:
            break              # not an error-queue reply
        if code == 0:
            break
        errors.append((code, raw))
    return errors, None


def recover_k6221_delta(inst, log_fn=None, timeout_ms=3000, sleep_fn=None):
    """Take a 6221 out of Delta Mode and check it: (ok, problems).

    Device clear, SOUR:SWE:ABOR, SOUR:CLE:IMM, then SOUR:DELT:ARM? and OUTP?
    must both read 0; two attempts. If the clear and both writes fail, the bus
    is dead: the check and the second attempt are left out, as they could only
    time out again. Only for a session that *IDN? has shown to be a 6221, or
    one reopened on that same address in the same run.
    """
    sleep = sleep_fn if callable(sleep_fn) else time.sleep
    problems = []

    def note(text):
        problems.append(text)
        if callable(log_fn):
            log_fn(f"WARN: {text}")

    old_timeout = _swap_k6221_timeout(inst, timeout_ms)
    try:
        for attempt in (1, 2):
            tag = f"K6221 recovery {attempt}/2"
            _swap_k6221_timeout(inst, timeout_ms)
            dead_ms = min(timeout_ms, K6221_DEAD_TIMEOUT_MS)
            error = _clear_k6221(inst)
            if error is None:
                sleep(0.2)
            else:
                note(f"{tag}: device clear failed: {error}")
                _swap_k6221_timeout(inst, dead_ms)
            sent = 0
            for command in ("SOUR:SWE:ABOR", "SOUR:CLE:IMM"):
                try:
                    inst.write(command)
                except Exception as e:
                    note(f"{tag}: {command} failed: {e}")
                    _swap_k6221_timeout(inst, dead_ms)
                else:
                    sent += 1
                    sleep(0.2)
            if error is not None and not sent:
                note(f"{tag}: {K6221_BUS_DEAD}")
                break
            if sent == 2:         # both commands got through
                _swap_k6221_timeout(inst, max(timeout_ms, K6221_ARM_TIMEOUT_MS))
            try:
                armed = str(inst.query("SOUR:DELT:ARM?")).strip()
                output = str(inst.query("OUTP?")).strip()
            except Exception as e:
                note(f"{tag}: OFF check failed: {e}")
                continue
            if _parse_filter_bool(armed) is False and _parse_filter_bool(output) is False:
                return True, problems
            note(f"{tag}: still armed={armed}, output={output}")
    finally:
        _swap_k6221_timeout(inst, old_timeout)
    return False, problems


def shutdown_k6221_delta(inst, rm=None, visa_addr=None, close_session=True,
                         log_fn=None, timeout_ms=3000, sleep_fn=None):
    """End Delta Mode and close the session: (status, problems). Never raises.

    status is "never_connected", "verified_off" or "not_confirmed". If the
    session is dead and rm / visa_addr are given, the 6221 is reopened on that
    address and tried again; the reopened session is always closed here.
    """
    if inst is None:
        return "never_connected", []
    problems = []

    def attempt(session, wait_ms):
        try:
            ok, found = recover_k6221_delta(session, log_fn, wait_ms, sleep_fn)
        except Exception as e:
            ok, found = False, [f"K6221 recovery failed: {e}"]
        problems.extend(found)
        return ok

    def close(session):
        try:
            session.close()
        except Exception as e:
            problems.append(f"K6221 close failed: {e}")

    ok = attempt(inst, timeout_ms)
    reopen = not ok and rm is not None and bool(visa_addr)
    if close_session or reopen:
        close(inst)
    if reopen:
        try:
            fresh = rm.open_resource(visa_addr)
        except Exception as e:
            problems.append(f"K6221 reopen failed: {e}")
        else:
            ok = attempt(fresh, min(timeout_ms, 1500))
            close(fresh)
    return ("verified_off" if ok else "not_confirmed"), problems


def k6221_bus_dead(status, problems):
    """True if the shutdown ended with a 6221 that took neither an OFF command
    nor a device clear (on the reopened session too, if there was one)."""
    tries = [p for p in problems if p.startswith("K6221 recovery ")]
    return status == "not_confirmed" and bool(tries) and tries[-1].endswith(K6221_BUS_DEAD)


def k6221_shutdown_report(status, problems, others=(), unresolved=(),
                          clean_prefix="", tag="SHUTDOWN WARNINGS"):
    """Console lines for the end of a run. "Shutdown clean" appears only when
    nothing went wrong and the 6221 is verified off (or was never connected).
    unresolved: 6221 problems of an earlier run that were never cleared up."""
    lines = []
    if status == "not_confirmed":
        lines.append(f"CRITICAL: {K6221_ON_HELP} Details: {'; '.join(problems)}")
    elif status == "never_connected" and unresolved:
        lines.append("CRITICAL: the K6221 was not reached in this run, and its last "
                     f"shutdown was not confirmed. {K6221_ON_HELP}")
    rest = list(others) + (list(problems) if status == "verified_off" else [])
    if rest:
        lines.append(f"{tag}: {'; '.join(rest)}")
        if status == "verified_off":
            lines.append("K6221 verified OFF.")
    elif not lines:
        lines.append(f"Shutdown clean: {clean_prefix}" + (
            "K6221 verified OFF, sessions closed." if status == "verified_off"
            else "sessions closed (K6221 was not connected)."))
    return lines


def connect_verified_k6221(rm, visa_addr, work_timeout_ms=25000, probe_timeout_ms=3000,
                           log_fn=None, sleep_fn=None):
    """Open the 6221, check *IDN?, end any Delta run left on it: (inst, idn).

    A silent or garbled *IDN? is retried once after a device clear. Until
    *IDN? names a 6221 nothing is written; a wrong instrument is closed.
    """
    say = log_fn if callable(log_fn) else print
    sleep = sleep_fn if callable(sleep_fn) else time.sleep
    inst = rm.open_resource(visa_addr)
    try:
        inst.timeout = probe_timeout_ms
        idn, error = "", None
        for attempt in (1, 2):
            if attempt == 2:
                say(f"WARN: no 6221 *IDN? at {visa_addr} ({error or repr(idn)}); "
                    "sending a device clear and asking once more.")
                _clear_k6221(inst)
                sleep(0.2)
            try:
                idn, error = str(inst.query("*IDN?")).strip(), None
            except Exception as e:
                idn, error = "", e
            if is_k6221_idn(idn):
                break
        else:
            if error is not None:
                raise RuntimeError(
                    f"No *IDN? reply at {visa_addr} ({error}). If the Keithley 6221 is "
                    "stuck in Delta Mode, press LOCAL, then EXIT (or OUTPUT OFF) on its "
                    "front panel and click Start again.")
            raise RuntimeError(
                f"'{idn}' is not a Keithley Model 6221. Check that the Keithley and "
                "temperature controller VISA addresses are not swapped.")
        ok, problems = recover_k6221_delta(inst, log_fn=say, timeout_ms=probe_timeout_ms,
                                           sleep_fn=sleep)
        if not ok:
            try:
                armed = _parse_filter_bool(inst.query("SOUR:DELT:ARM?"))
            except Exception:
                armed = None
            if armed:
                raise K6221StillOnError(
                    "The Keithley 6221 is still armed in Delta Mode after two recovery "
                    "attempts. Press LOCAL, then EXIT (or OUTPUT OFF) on its front panel "
                    f"and click Start again. ({'; '.join(problems)})")
            say("WARN: the 6221 OFF state was not confirmed before setup; "
                "going on with the reset.")
        inst.timeout = work_timeout_ms
        return inst, idn
    except Exception:
        try:
            inst.close()
        except Exception:
            pass
        raise


def check_delta_current(current_a):
    """Refuse a Delta current the 6221 does not take, and say why."""
    # Keithley 6220/6221 Reference Manual, 622x-901-01 Rev. C (Oct 2008); two
    # independent readings of the manual agreed (26 Dec 2026):
    #   p. 5-24: "I-High can be set from 0 to +105mA and I-Low can be set from 0 to
    #       -105mA." Setting I-High sets I-Low to the same size, negative.
    #   p. 5-31, Table 5-3: SOUR:DELT:HIGH "<NRf> = 0 to 105e-3", default 1e-3 (1 mA).
    #       (Table 14-6, p. 14-9, prints the default as 1e3: a misprint.)
    #   p. 10-17: "An invalid command generates an error and is not executed." So a
    #       refused HIGH should leave the 1 mA of *RST in place (inferred, not
    #       stated outright, not checked on the bench).
    # Only Pulse Delta takes a negative HIGH (p. 5-49, Table 5-4).
    # The 6221 does take 0; it is refused here because R = V/I needs a current.
    if math.isfinite(current_a) and 0 < current_a <= 0.105:
        return
    if math.isfinite(current_a) and current_a < 0:
        raise ValueError(
            f"Apply Current {current_a:g} A is negative, and Delta Mode does not accept "
            "a negative value. Why: the 6221 already switches between +I and -I by "
            f"itself, so enter only the size, {abs(current_a):g} A. It takes 0 to 0.105 A "
            "here; a refused value could leave it at its default of 1 mA, which may "
            "damage the sample.")
    raise ValueError(
        f"Apply Current must be above 0 and at most 0.105 A (105 mA) for K6221 "
        f"Delta Mode, got {current_a:g} A.")


def setup_keithley_delta(
    keithley,
    current_a,
    compliance_v,
    log_fn=None,
    check_filters=False,
    enable_2182_analog_filter=False,
    enable_2182_digital_filter=True,
    enable_6221_avg_filter=False,
    stop_event=None,
):
    """Arm verified Keithley 6221 + 2182A for Delta Mode without addressing 2182A.

    stop_event (optional): once it is set this returns early, perhaps with the
    6221 armed. The caller checks it next and runs shutdown_k6221_delta().
    """
    check_delta_current(current_a)      # before anything is sent
    say = log_fn if callable(log_fn) else print

    def stopped():
        return stop_event is not None and stop_event.is_set()

    keithley.write("*rst; status:preset; *cls")
    nvpr = None
    for attempt in range(4):
        if attempt:
            time.sleep(0.3)
        if stopped():
            return None
        try:
            nvpr = int(float(_k6221_query(keithley, "SOUR:DELT:NVPR?")))
        except Exception as e:
            say(f"WARN: SOUR:DELT:NVPR? failed: {e}")
            _clear_k6221(keithley)      # a late reply must not answer the next query
        if nvpr == 1:
            break
    else:
        say(f"WARN: SOUR:DELT:NVPR? = {nvpr} after 4 tries "
            "(check the 6221-2182A RS-232 / Trigger Link cables; the 6221 manual "
            "also asks for 2182 firmware A10+ or 2182A firmware C01+).")
    filter_results = None
    if check_filters:
        filter_results = configure_delta_filters(
            keithley,
            nvpr,
            enable_2182_analog_filter=enable_2182_analog_filter,
            enable_2182_digital_filter=enable_2182_digital_filter,
            enable_6221_avg_filter=enable_6221_avg_filter,
            log_fn=log_fn,
        )
    if stopped():
        return filter_results
    # A leftover "1" here would pass for a successful arm further down.
    try:
        armed = _k6221_query(keithley, "SOUR:DELT:ARM?")
    except Exception as e:
        raise RuntimeError(f"Keithley 6221: SOUR:DELT:ARM? failed before arming: {e}")
    if _parse_filter_bool(armed) is not False:
        raise RuntimeError(
            f"Keithley 6221 is not disarmed before setup (SOUR:DELT:ARM? = {armed}). "
            "Press LOCAL, then EXIT on its front panel and click Start again.")
    keithley.write(f"SOUR:DELT:HIGH {current_a}")
    # Voltage compliance (fixed 23 Dec 2026: SOUR:DELT:PROT was sent before).
    # Keithley 6220/6221 Reference Manual, 622x-901-01 Rev. C (Oct 2008):
    #   p. 3-17, Table 3-2: "CURRent:COMPliance <NRf>  Sets voltage compliance
    #       (volts). <NRf> = 0.1 to 105"; p. 14-8, Table 14-6: default 10 V.
    #   p. 5-31, Table 5-3 lists every Delta command: no SOUR:DELT:PROT there,
    #       nor anywhere else in the manual.
    #   p. 5-24: Delta can abort "if the current source goes into compliance",
    #       so the source's own limit is taken to apply in Delta Mode (inferred,
    #       not stated outright; bench check pending).
    # Must stay before SOUR:DELT:ARM.
    keithley.write(f"SOUR:CURR:COMP {compliance_v}")
    errors, failure = _read_k6221_errors(keithley)
    for _code, raw in errors:
        say(f"WARN: K6221 SYST:ERR? before arming: {raw}")
    if any(code == -222 for code, _raw in errors):
        # The current or the compliance was refused: arming now would run the
        # sample at another value than the one asked for.
        raise RuntimeError(
            "Keithley 6221 refused the current or the compliance (-222, out of "
            "range). Delta Mode was not started.")
    if failure is not None:
        say(f"WARN: K6221 SYST:ERR? failed before arming: {failure}")
        _clear_k6221(keithley)
    if stopped():
        return filter_results
    keithley.write("SOUR:DELT:ARM")
    armed = None
    for wait_s in (0.8, 0.5, 0.5, 0.5):
        time.sleep(wait_s)
        if stopped():
            return filter_results
        # No retry on an error: a late reply to this query would be taken for
        # the first Delta reading.
        try:
            armed = _k6221_query(keithley, "SOUR:DELT:ARM?", K6221_ARM_TIMEOUT_MS)
        except Exception as e:
            raise RuntimeError(f"Keithley 6221 did not confirm Delta Mode: {e}")
        if _parse_filter_bool(armed) is True:
            break
    errors, failure = _read_k6221_errors(keithley)
    for _code, raw in errors:
        say(f"WARN: K6221 SYST:ERR? after arming: {raw}")
    if failure is not None:
        say(f"WARN: K6221 SYST:ERR? failed after arming: {failure}")
    text = "; ".join(raw for _code, raw in errors)
    if any(code in K6221_FATAL_ARM_ERRORS for code, _raw in errors):
        recover_k6221_delta(keithley, log_fn=say)
        raise RuntimeError(f"Keithley 6221 refused Delta Mode: {text}")
    if _parse_filter_bool(armed) is not True:
        raise RuntimeError(
            f"Keithley 6221 failed to arm Delta Mode (SOUR:DELT:ARM? = {armed}"
            + (f"; {text})." if text else ")."))
    if stopped():
        return filter_results
    keithley.write("INIT:IMM")
    return filter_results


class K6221LimitWatch:
    """Warns when a Delta run cannot drive its current (open lead, bad contact).

    With an open current lead the 2182 can still show a few microvolts, which
    look like a small resistance. Bit 3 (value 8) of STAT:MEAS:COND? is the
    6221 compliance flag; the lab 6221 answers it while Delta runs (28 Dec
    2026: 136 with open leads). Only one question, now and then: no reading and
    no setting is changed, and nothing here ever raises.
    """
    CHECK_S = 30.0            # normal time between two questions
    CHANGE_S = 5.0            # sooner if the readings start or stop to overflow
    REPEAT_S = 600.0          # the warning comes again while the fault lasts

    def __init__(self, log_fn, current, compliance):
        self.log_fn, self.current, self.compliance = log_fn, current, compliance
        self.state = self._pending = ""       # "", "limit" or "overflow"
        self._asked = self._said = None
        self._overflow = False
        self._no_answer = 0

    def after_reading(self, inst, voltage):
        """Call it after each reading that came; voltage is nan for an overflow."""
        try:
            self._look(inst, voltage != voltage)
        except Exception:
            pass

    def _look(self, inst, overflow):
        now = time.monotonic()
        if self._no_answer >= 2 or not self.current:
            return
        wait = self.CHANGE_S if overflow != self._overflow else self.CHECK_S
        if self._asked is not None and now - self._asked < wait and not self._pending:
            return
        self._asked, self._overflow = now, overflow
        try:
            at_limit = bool(int(_k6221_query(inst, "STAT:MEAS:COND?")) & 8)
        except Exception as e:
            self._pending = ""
            self._no_answer += 1
            if self._no_answer == 2:
                self.log_fn("WARN: the K6221 does not answer STAT:MEAS:COND? "
                            f"({e}); no voltage-limit warnings in this run.")
            return
        self._no_answer = 0
        state = "limit" if at_limit else "overflow" if overflow else ""
        if state and state != self.state and state != self._pending:
            self._pending = state             # look again at the next reading first
            return
        self._pending = ""
        if state and (state != self.state or now - self._said >= self.REPEAT_S):
            self._said = now
            self.log_fn(self._text(state))
        elif self.state and not state:
            self.log_fn("K6221/K2182: the voltage limit / overflow is gone; readings are normal again.")
        self.state = state

    def _text(self, state):
        if state == "overflow":
            return ("WARNING: the 2182 reads an overflow; it is saved as nan. TO FIX: check the "
                    "two voltage leads (V+ and V-) and the cable to the 2182. If they are fine, "
                    "use a smaller current. The run goes on.")
        amps, volts = abs(self.current), self.compliance
        return (f"WARNING: the K6221 is at its voltage limit ({volts:g} V) and cannot drive "
                f"{amps:g} A. The resistance may be false (very small, or nan). TO FIX: 1) check "
                "both current leads (I+ and I-) and the sample contacts; 2) if they are fine, the "
                f"resistance in the current path is about {volts / amps:.3g} ohm or more: use a "
                "smaller current or a higher compliance. The run goes on.")
# END OF K6221 DELTA RECOVERY BLOCK


# K6221 GUI STATE BLOCK (byte-identical in the 5 non-CCR R-T Delta GUIs; checked
# by tests/test_delta_k6221_recovery.py)


class K6221BackendMixin:
    """6221 session handling of the backend. k6221_status stays
    "not_confirmed" until a later run connects and clears the 6221."""

    k6221_status = "never_connected"
    k6221_problems = ()
    _k6221_addr = None

    def connect_k6221(self, visa_addr, log_fn=None):
        try:
            self.keithley, idn = connect_verified_k6221(self.rm, visa_addr, log_fn=log_fn)
        except K6221StillOnError as e:
            self.k6221_status, self.k6221_problems = "not_confirmed", [str(e)]
            raise
        self._k6221_addr = visa_addr
        self.k6221_status, self.k6221_problems = "connected", ()
        print(f"    Connected to: {idn}")
        return idn

    def shutdown_k6221(self):
        keithley, self.keithley = self.keithley, None
        if keithley is None:
            return
        print("  Ending Delta Mode on the Keithley 6221...")
        self.k6221_status, self.k6221_problems = shutdown_k6221_delta(
            keithley, rm=getattr(self, 'rm', None), visa_addr=self._k6221_addr)
        for line in k6221_shutdown_report(self.k6221_status, self.k6221_problems):
            print(f"  {line}")


class K6221GuiMixin:
    """Red strip over the header while the 6221 is not confirmed off."""

    _k6221_label = None

    def k6221_unconfirmed(self):
        return getattr(self.backend, 'k6221_status', None) == "not_confirmed"

    def show_k6221_state(self):
        """Show or remove the strip. True if the 6221 may still be on."""
        if not self.k6221_unconfirmed():
            if self._k6221_label is not None:
                try:
                    self._k6221_label.place_forget()
                except tk.TclError:
                    pass
            return False
        self.log(f"CRITICAL: {K6221_ON_HELP} "
                 f"Details: {'; '.join(self.backend.k6221_problems)}")
        try:
            if self._k6221_label is None:
                self._k6221_label = tk.Label(
                    self.root, text=K6221_ON_BANNER, bg='#B22222', fg='white',
                    font=('Segoe UI', 14, 'bold'), pady=8)
            self._k6221_label.place(relx=0, rely=0, relwidth=1)
            self._k6221_label.lift()
            self.root.bell()
        except Exception:
            pass               # window already gone; the log line is written
        return True

    def warn_k6221_on_close(self):
        """The user is closing the window: a dialog, because the strip goes too."""
        if self.k6221_unconfirmed():
            messagebox.showwarning(K6221_ON_TITLE, K6221_ON_HELP)
# END OF K6221 GUI STATE BLOCK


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


class Combined_Backend(K6221BackendMixin):
    """
    A dedicated class to handle backend instrument communication.
    - Keithley 6221 logic is preserved from Delta_Lakeshore_Front_end_V7.py.
    - Cryocon 34 is read passively for temperature sensing only.
    """

    # Cryocon input channel used for thermometry (fixed, as on the
    # Lakeshore version which always reads input A).
    CC_CHANNEL = 'A'

    def __init__(self):
        self.params = {}
        self.keithley = None
        self.cryocon = None
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(
                    f"Could not initialize VISA resource manager. Error: {e}")
                self.rm = None
        else:
            self.rm = None

    def initialize_instruments(self, parameters):
        """Receives all parameters from the GUI and configures the instruments."""
        print("\n--- [Backend] Initializing Instruments ---")
        self.params = parameters
        if not self.rm:
            raise ConnectionError("VISA Resource Manager is not available.")
        try:
            # --- Initialize Keithley 6221 ---
            print("  Connecting to Keithley 6221...")
            self.connect_k6221(self.params['keithley_visa'], self.params.get('log_fn'))
            self.last_filter_results = setup_keithley_delta(
                self.keithley, self.params['apply_current'], self.params['compliance_v'],
                log_fn=self.params.get('log_fn'),
                check_filters=bool(self.params.get('check_filters', False)),
                enable_2182_analog_filter=bool(self.params.get('enable_2182_analog_filter', False)),
                enable_2182_digital_filter=bool(self.params.get('enable_2182_digital_filter', True)),
                enable_6221_avg_filter=bool(self.params.get('enable_6221_avg_filter', False)),
            )
            print("  Keithley 6221/2182 Configured and Armed for Delta Mode.")

            # --- Initialize Cryocon 34 (Passive Mode) ---
            # The Cryocon GPIB port frames lines with EOI and no EOS
            # character, so the PyVISA termination defaults are left alone.
            print("  Connecting to Cryocon 34 for passive monitoring...")
            # A settle delay and a retried first '*IDN?': on 28 Aug 2026 the
            # very first query of a session died inside viWrite with
            # VI_ERROR_TMO seconds after a bus scan had identified the
            # instrument. open_cryocon_session also refuses a non-Cryocon.
            self.cryocon, cc_idn = open_cryocon_session(
                self.params['cryocon_visa'])
            print(f"    Connected to: {cc_idn}")
            self._verify_units()
            print("  Cryocon 34 connection is passive. No settings will be changed.")

            print("--- [Backend] Instrument Initialization Complete ---")
        except pyvisa.errors.VisaIOError as e:
            print(f"  ERROR: Could not connect/configure an instrument. {e}")
            raise e

    def get_measurement(self):
        """Performs a single measurement and returns all relevant data."""
        if not self.keithley or not self.cryocon:
            raise ConnectionError("One or more instruments are not connected.")

        # Get data from Keithley
        refused = False
        raw_data = self.keithley.query('SENSe:DATA:FRESh?')
        try:
            refuse_status_number(raw_data)
        except ValueError as e:       # one missed point, no reason to reconnect
            print(f"  WARN: {e}; this point is saved as nan.")
            raw_data, refused = "nan", True
        data_points = raw_data.strip().split(',')
        voltage = float(data_points[0])
        if not (math.isfinite(voltage) and abs(voltage) < 9.9e37):
            voltage = float('nan')
        # A refused status number is no reading and no overflow of the 2182.
        if getattr(self, 'limit_watch', None) is not None and not refused:
            self.limit_watch.after_reading(self.keithley, voltage)

        # Avoid division by zero if current is zero
        if self.params['apply_current'] != 0:
            resistance = voltage / self.params['apply_current']
        else:
            resistance = float('inf')

        # Get data from the Cryocon
        temperature = self.read_temperature()

        return resistance, voltage, temperature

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
        print(f"    Cryocon channel {self.CC_CHANNEL} display units: K")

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

    def reconnect(self):
        """Close both sessions and re-initialise from the stored params.

        Used by the worker's retry-forever loop after a comm failure. The
        re-init is the Start path itself, so even after a power-cycle the
        6221 is reset and re-armed for delta mode exactly as at Start, and
        the Cryocon is re-opened (settle delay, retried '*IDN?', identity
        check) and its channel re-checked for Kelvin -- queries only.
        """
        try:
            self.close_instruments()
        except Exception as e:
            print(f"  Pre-reconnect cleanup warning: {e}")
        self.initialize_instruments(self.params)

    def close_instruments(self):
        """Safely shuts down and disconnects from all instruments."""
        print("--- [Backend] Closing instrument connections. ---")
        # Any exception, not only a VisaIOError: a session that died with
        # its instrument (the reconnect case) raises whatever the VISA
        # layer throws, and it must not stop the other session closing.
        self.shutdown_k6221()      # never raises: the other session still closes
        if self.cryocon:
            try:
                # Passive: close the session only. No STOP and no heater or
                # loop command, so the Cryocon carries on undisturbed.
                self.cryocon.close()
                print("  Cryocon 34 connection closed (was in passive mode).")
            except Exception as e:
                print(f"  Warning: Cryocon 34 did not close cleanly: {e}")
            finally:
                self.cryocon = None


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------
class MeasurementAppGUI(K6221GuiMixin):
    """The main GUI application class (Front End)."""
    # 8.2: unattended-run hardening -- retry-forever reconnect, fsync'd
    #      rows, keep-awake, paced Cryocon, no dialogs once running.
    PROGRAM_VERSION = "8.2"
    LOGO_SIZE = 110
    # Stop waits this long for the worker: longer than one 25 s Delta read
    # plus a 6221 shutdown that has to reopen the session.
    STOP_WAIT_S = 60.0
    CONSOLE_MAX_LINES = 2000   # one line per point: bound it for overnight runs

    # SetThreadExecutionState flags (Windows keep-awake during a run)
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    LOGO_FILE_PATH = _pica_logo_path()

    # --- Theming and Styling ---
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
        self.root.title(
            "K6221/2182 & Cryocon 34: Delta Mode R-T (Passive Sensing)")
        self.root.geometry("1600x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 850)

        self.is_running = False
        self.start_time = None
        self.backend = Combined_Backend()
        self.file_location_path = ""
        self.data_storage = {
            'time': [],
            'voltage': [],
            'resistance': [],
            'temperature': []}
        self.logo_image = None  # Attribute to hold the logo image reference
        self.data_queue = queue.Queue()
        # Plot updates are decoupled from data acquisition: data callbacks
        # only set this flag; _refresh_plot redraws on a fixed cadence.
        self._plot_dirty = False
        self.visa_queue = queue.Queue()
        self.measurement_thread = None
        # Stop signal the worker can WAIT on, so a reconnect backoff (up to
        # 60 s) is cut short the moment Stop is pressed.
        self.stop_event = threading.Event()
        self._stopping = False          # re-entrancy guard for stop
        self._close_after_stop = False  # destroy the window once stopped
        # Rows that failed to reach disk (network share / disk hiccup);
        # retried before every new row so none is silently dropped.
        self._pending_rows = deque(maxlen=20000)
        self._write_error_logged = False

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        """Configures ttk styles for the modern look."""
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
            'TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            foreground=self.CLR_TEXT_DARK,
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

    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    def create_widgets(self):
        """Lays out the main frames and populates them with widgets."""
        self.create_header()
        self.create_banner()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        # pack_propagate(False) makes the requested width stick; weight=0
        # keeps the left panel from being squeezed as the window resizes,
        # while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(
            self.main_pane, width=self.LEFT_PANEL_WIDTH)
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

        window_id = canvas.create_window(
            (0, 0), window=scrollable_frame, anchor="nw")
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
        self.main_pane.add(right_panel, weight=1)

        self.create_info_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)
        console_pane = self.create_console_frame(scrollable_frame)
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
        self.header_frame = header_frame  # the banner packs just below it
        Label(
            header_frame,
            text="K6221/2182 & Cryocon 34: Delta Mode R-T (Passive Sensing)",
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
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'Cryocon 34'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            header_frame,
            text=f"v{self.PROGRAM_VERSION}",
            bg=self.CLR_HEADER,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_SUB_LABEL).pack(
            side='right',
            padx=20,
            pady=10)

    def create_banner(self):
        """A one-line alert strip under the header.

        This is what replaces the modal dialog once a run has started: a
        messagebox raised at 02:00 blocks the queue pump behind a button
        nobody is there to press. The banner shouts without stopping
        anything.
        """
        self.banner_var = tk.StringVar(value="")
        self.banner = tk.Label(
            self.root, textvariable=self.banner_var, bg=self.CLR_ACCENT_RED,
            fg=self.CLR_HEADER, font=self.FONT_TITLE, anchor='w', padx=12)
        # Not packed yet -- it appears only when there is something to say.

    def _show_banner(self, message):
        try:
            self.banner_var.set(message)
            if not self.banner.winfo_ismapped():
                self.banner.pack(side='top', fill='x', after=self.header_frame)
        except tk.TclError:
            pass   # window already destroyed

    def _clear_banner(self):
        try:
            self.banner_var.set("")
            if self.banner.winfo_ismapped():
                self.banner.pack_forget()
        except tk.TclError:
            pass

    def _alert(self, message, beeps=1):
        """Console line + banner + beep: never a dialog once a run has
        started, because an overnight run has nobody there to click OK."""
        self.log(message)
        self._show_banner(message)
        self._beep(times=beeps)

    def create_info_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Information',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=(5, 0), padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)
        logo_canvas = Canvas(
            frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=15, pady=10)
        self.root.after(50, lambda: self._load_logo(logo_canvas))
        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 1, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font).grid(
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
            font=institute_font).grid(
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

        details_text = ("Program Mode: R vs. T (Passive Sensing)\n"
                        "Instruments: Keithley 6221/2182, Cryocon 34\n"
                        "Measurement Range: 10 nΩ to 100 MΩ")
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

    def _load_logo(self, canvas):
        """Loads the logo image after the main window is drawn."""
        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                              Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)  # Keep a reference
                canvas.create_image(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    image=self.logo_image)
            except Exception as e:
                self.log(f"ERROR: Failed to load logo. {e}")
                canvas.create_text(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    text="LOGO\nERROR",
                    font=self.FONT_BASE,
                    fill=self.CLR_FG_LIGHT,
                    justify='center')
        else:
            canvas.create_text(
                self.LOGO_SIZE / 2,
                self.LOGO_SIZE / 2,
                text="LOGO\nMISSING",
                font=self.FONT_BASE,
                fill=self.CLR_FG_LIGHT,
                justify='center')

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
            text="Apply Current (A):").grid(
            row=2,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Apply Current"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Apply Current"].grid(
            row=3, column=0, padx=(
                10, 5), pady=(
                0, 5), sticky='ew')
        self.entries["Apply Current"].insert(0, "1E-6")  # Default value

        Label(
            frame,
            text="Compliance Voltage (V):").grid(
            row=2,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Compliance Voltage"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Compliance Voltage"].grid(
            row=3, column=1, padx=(
                5, 10), pady=(
                0, 5), sticky='ew')
        self.entries["Compliance Voltage"].insert(0, "10")  # Default value

        Label(
            frame,
            text="Keithley 6221 VISA:").grid(
            row=4,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.keithley_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_cb.grid(
            row=5, column=0, padx=(
                10, 5), pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Cryocon 34 VISA:").grid(
            row=4,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.cryocon_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.cryocon_cb.grid(
            row=5, column=1, padx=(
                5, 10), pady=(
                0, 10), sticky='ew')

        flt = ttk.LabelFrame(frame, text="Filter Settings (Checked Pre-Arm)")
        flt.grid(row=6, column=0, columnspan=2, padx=10, pady=(2, 4), sticky='ew')
        self.filter_2182_analog_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_2182_analog_cb = ttk.Checkbutton(
            flt, text="2182 Analog Filter (LPAS)", variable=self.filter_2182_analog_var)
        self.filter_2182_analog_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_2182_analog_cb,
                 "2182/2182A analog low-pass filter (default OFF). ~125 ms/ADC settling penalty and 10 mV range AC attenuation.")
        self.filter_2182_digital_var = tk.BooleanVar(master=self.root, value=True)
        self.filter_2182_digital_cb = ttk.Checkbutton(
            flt, text="2182 Digital Filter (DFIL)", variable=self.filter_2182_digital_var)
        self.filter_2182_digital_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_2182_digital_cb,
                 "2182/2182A digital moving filter (default ON). Smooths voltage noise on channel 1.")
        self.filter_6221_avg_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_6221_avg_cb = ttk.Checkbutton(
            flt, text="6221 Avg Filter (SENS1:AVER)", variable=self.filter_6221_avg_var)
        self.filter_6221_avg_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_6221_avg_cb,
                 "6221 averaging filter SENS1:AVER:STAT (default OFF). Averages readings on the 6221.")

        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self.start_visa_scan)
        self.scan_button.grid(
            row=7,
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
            row=8,
            column=0,
            columnspan=2,
            padx=10,
            pady=4,
            sticky='ew')
        self.start_button = ttk.Button(
            frame,
            text="Start Measurement",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=9, column=0, padx=(
                10, 5), pady=(
                10, 10), sticky='ew')
        self.stop_button = ttk.Button(
            frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=9, column=1, padx=(
                5, 10), pady=(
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
        if not pyvisa:
            self.log("CRITICAL: PyVISA not found. Please run 'pip install pyvisa'.")
        if not PIL_AVAILABLE:
            self.log(
                "WARNING: Pillow not found. Logo will not display. Run 'pip install Pillow'.")
        if not os.path.exists(self.LOGO_FILE_PATH):
            self.log(
                f"WARNING: '{self.LOGO_FILE_PATH}' not found. Logo cannot be displayed.")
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
        self.figure = Figure(figsize=(8, 8), dpi=100,
                             facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0])
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1])

        # Main Plot: Resistance vs Temperature
        self.line_main, = self.ax_main.plot([], [], color=self.CLR_ACCENT_RED, marker='o',
                                            markersize=3, linestyle='-')
        self.ax_main.set_title("Resistance vs. Temperature", fontweight='bold')
        self.ax_main.set_xlabel("Temperature (K)")
        self.ax_main.set_ylabel("Resistance (Ω)")
        self.ax_main.grid(True, which="both", linestyle='--', alpha=0.6)

        # Sub Plot 1: Voltage vs Temperature
        self.line_sub1, = self.ax_sub1.plot([], [], color=self.CLR_ACCENT_GOLD, marker='.',
                                            markersize=4, linestyle='-')
        self.ax_sub1.set_xlabel("Temperature (K)")
        self.ax_sub1.set_ylabel("Voltage (V)")
        self.ax_sub1.grid(True, linestyle='--', alpha=0.6)

        # Sub Plot 2: Temperature vs Time
        self.line_sub2, = self.ax_sub2.plot([], [], color=self.CLR_ACCENT_GREEN, marker='.',
                                            markersize=4, linestyle='-')
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Temperature (K)")
        self.ax_sub2.grid(True, linestyle='--', alpha=0.6)

        self.figure.tight_layout(pad=3.0)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        if threading.current_thread() is not threading.main_thread():
            root = getattr(self, 'root', None)
            if root is not None:
                try:
                    root.after(0, self._append_log_line, timestamp, message)
                except (tk.TclError, RuntimeError):
                    pass
            return
        self._append_log_line(timestamp, message)

    def _append_log_line(self, timestamp, message):
        try:
            self.console_widget.config(state='normal')
            self.console_widget.insert('end', f"[{timestamp}] {message}\n")
            # Trim to the last CONSOLE_MAX_LINES: an unbounded Text widget is
            # the main cause of Tk slowdown/freeze on overnight runs.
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
        except tk.TclError:
            pass

    def _log_from_any_thread(self, message):
        """A reconnect runs the backend in the worker thread, which must not
        touch Tk: there the line goes through the data queue."""
        if threading.current_thread() is threading.main_thread():
            self.log(message)
        else:
            self.data_queue.put(f"LOG:{message}")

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
        of modal dialogs once a run has started -- a messagebox nobody is
        there to click must never linger over an overnight run.
        winsound imports only on Windows, so HAS_WINSOUND is the platform
        check."""
        if HAS_WINSOUND:
            def _do_beep():
                try:
                    for _ in range(max(1, times)):
                        winsound.Beep(1000, 500)
                        time.sleep(0.2)
                except RuntimeError:
                    pass   # no sound device; the banner still shows
            threading.Thread(target=_do_beep, daemon=True).start()
        else:
            try:
                self.root.bell()
            except Exception:
                pass

    def start_measurement(self):
        try:
            # Two workers on one set of instruments would interleave their
            # queries. Only reachable if a Stop gave up waiting (STOP_WAIT_S) on a
            # worker stuck in a long VISA call.
            if (self.measurement_thread is not None
                    and self.measurement_thread.is_alive()):
                raise RuntimeError(
                    "The previous run is still letting go of the "
                    "instruments. Wait a few seconds and press Start again.")
            params = {
                'sample_name': self.entries["Sample Name"].get(),
                'apply_current': float(
                    self.entries["Apply Current"].get()),
                'compliance_v': float(
                    self.entries["Compliance Voltage"].get()),
                'keithley_visa': self.keithley_cb.get(),
                'cryocon_visa': self.cryocon_cb.get()}
            if not all(params.values()) or not self.file_location_path:
                raise ValueError(
                    "All fields, VISA addresses, and a save location are required.")
            check_delta_current(params['apply_current'])
            if not (math.isfinite(params['compliance_v']) and 0.1 <= params['compliance_v'] <= 105.0):
                raise ValueError(
                    "Compliance Voltage must be a finite number between 0.1 and 105 V.")
            params['check_filters'] = True
            params['enable_2182_analog_filter'] = (
                bool(self.filter_2182_analog_var.get())
                if hasattr(self, 'filter_2182_analog_var') else False
            )
            params['enable_2182_digital_filter'] = (
                bool(self.filter_2182_digital_var.get())
                if hasattr(self, 'filter_2182_digital_var') else True
            )
            params['enable_6221_avg_filter'] = (
                bool(self.filter_6221_avg_var.get())
                if hasattr(self, 'filter_6221_avg_var') else False
            )
            params['log_fn'] = self._log_from_any_thread

            self.backend.initialize_instruments(params)
            self.log(
                f"Backend initialized for sample: {params['sample_name']}")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_name = f"{params['sample_name']}_{ts}_Delta_passive.dat"
            self.data_filepath = os.path.join(
                self.file_location_path, file_name)

            with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                filter_hdr = format_filter_header(
                    enable_2182_analog_filter=params['enable_2182_analog_filter'],
                    enable_2182_digital_filter=params['enable_2182_digital_filter'],
                    enable_6221_avg_filter=params['enable_6221_avg_filter'],
                    results=getattr(self.backend, 'last_filter_results', None),
                )
                writer.writerow([f"# Sample: {params['sample_name']}",
                                 f"Applied Current: {params['apply_current']:.4e} A",
                                 filter_hdr])
                writer.writerow(["Timestamp",
                                 "Elapsed Time (s)",
                                 "Temperature (K)",
                                 "Voltage (V)",
                                 "Resistance (Ohm)"])
                f.flush()
                os.fsync(f.fileno())

            self.log(
                f"Output file created: {os.path.basename(self.data_filepath)}")
            # A fresh run starts clean: no rows buffered by an earlier run's
            # write failures, nothing an earlier worker queued after its pump
            # had stopped, no Stop signal and no banner left over.
            self._pending_rows.clear()
            self._write_error_logged = False
            while True:
                try:
                    self.data_queue.get_nowait()
                except queue.Empty:
                    break
            self.stop_event.clear()
            self._clear_banner()
            self.show_k6221_state()     # connected and cleared: strip goes
            self.is_running = True
            self.start_time = time.time()
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
                _cb = getattr(self, _cb_name, None)
                if _cb is not None:
                    _cb.config(state='disabled')
            for key in self.data_storage:
                self.data_storage[key].clear()
            for line in [self.line_main, self.line_sub1, self.line_sub2]:
                line.set_data([], [])
            self.ax_main.set_title(
                f"Sample: {params['sample_name']} | I = {params['apply_current']:.2e} A",
                fontweight='bold')

            self._plot_dirty = False
            self.canvas.draw_idle()

            self._set_keep_awake(True)   # overnight run: no system sleep
            self.log("Measurement loop started.")

            # Start the worker thread, the queue processor and the plot timer
            self.measurement_thread = threading.Thread(
                target=self._measurement_worker, daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)
            self.root.after(250, self._refresh_plot)

        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            # Before the dialog, which blocks with the current still on.
            if self.backend:
                self.backend.close_instruments()
                self.show_k6221_state()
            messagebox.showerror(
                "Initialization Error",
                f"Could not start measurement.\n{e}")

    def stop_measurement(self, from_user=True):
        # The sessions are closed only once the worker has let go of them,
        # found by a non-blocking root.after() poll so the GUI never
        # freezes. Closing them under a worker that is mid-query -- or
        # mid-reconnect, about to re-arm the 6221 -- is what this avoids.
        if self._stopping or not self.is_running:
            return
        self._stopping = True
        self.is_running = False
        self.stop_event.set()
        self.stop_button.config(state='disabled')
        if from_user:
            self.log("Stop requested; waiting for the worker to finish...")
        self._stop_deadline = time.time() + self.STOP_WAIT_S
        self._poll_worker_stopped(from_user)

    def _poll_worker_stopped(self, from_user):
        t = self.measurement_thread
        if (
            t is not None
            and t.is_alive()
            and time.time() < self._stop_deadline
        ):
            self.root.after(
                200, lambda: self._poll_worker_stopped(from_user))
            return
        if t is not None and t.is_alive():
            self.log(f"WARNING: worker did not exit in {self.STOP_WAIT_S:g} s; "
                     "marking K6221 state unconfirmed.")
        self._finalize_stop(from_user)

    def _finalize_stop(self, from_user):
        self._set_keep_awake(False)  # allow system sleep again
        # Whatever the worker queued on its way out (its last point, its
        # last log lines) is written, not left behind in the queue.
        self._process_data_queue()
        self._flush_pending_rows()
        if self._pending_rows:
            self.log(f"WARNING: {len(self._pending_rows)} data row(s) could "
                     f"not be written to {self.data_filepath}.")
        # Final flush: is_running is already False, so this won't
        # reschedule the timer.
        self._refresh_plot()
        self.canvas.draw_idle()
        self.start_button.config(state='normal')
        for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
            _cb = getattr(self, _cb_name, None)
            if _cb is not None:
                _cb.config(state='normal')
        try:
            t = self.measurement_thread
            if t is not None and t.is_alive():
                # Do not touch PyVISA sessions while the worker is still blocked
                # inside a VISA call or reconnect; mark K6221 state unconfirmed.
                self.backend.k6221_status = "not_confirmed"
                self.backend.k6221_problems = ["the worker thread is still busy"]
            else:
                self.backend.close_instruments()
                if not self.k6221_unconfirmed():
                    self.log("Instrument connections closed.")
        except Exception as e:
            self.log(f"WARNING: error closing instruments: {e}")
        self._stopping = False

        if self._close_after_stop:
            self.warn_k6221_on_close()
            self.root.destroy()
            return
        if self.show_k6221_state():
            self._beep(times=3)
        elif from_user:
            # No dialog: log + banner + beep, like every other run event.
            self._alert("Measurement stopped by user; instruments "
                        "disconnected.")

    def _measurement_worker(self):
        """Worker thread: measure, queue, pause 1 s, repeat until Stop.

        A comm error (GPIB/VISA timeout, instrument power blip, garbled
        reply) never ends the run: it is logged with a short traceback,
        both instruments are re-opened and the delta measurement re-armed
        (_reconnect_with_backoff), and measuring resumes. The elapsed-time
        origin is not touched. A Cryocon sensor fault is not a comm error:
        read_temperature() gives NaN and the point is logged as usual.
        """
        try:
            comm_failures = 0
            cfg = getattr(self.backend, 'params', None) or {}
            self.backend.limit_watch = K6221LimitWatch(
                lambda text: self.data_queue.put("LOG:" + text),
                cfg.get('apply_current'), cfg.get('compliance_v'))
            while self.is_running and not self.stop_event.is_set():
                try:
                    res, volt, temp = self.backend.get_measurement()
                    comm_failures = 0
                except Exception as e:
                    # Never give up: log, back off, reconnect, resume.
                    comm_failures += 1
                    self.data_queue.put(
                        f"LOG:COMM ERROR (failure #{comm_failures}): "
                        f"{traceback.format_exc(limit=3)}")
                    self.data_queue.put(
                        f"BANNER:Comm error at {datetime.now():%H:%M:%S} "
                        f"(failure #{comm_failures}, {type(e).__name__}). "
                        "Reconnecting; the run continues.")
                    if not self._reconnect_with_backoff(comm_failures):
                        break   # Stop requested during the backoff
                    continue
                elapsed = time.time() - self.start_time
                # Put the acquired data into the queue for the main thread
                self.data_queue.put((res, volt, temp, elapsed))
                # Control the measurement frequency; Stop cuts it short.
                if self.stop_event.wait(1):
                    break
        except Exception as e:
            # Last-resort net for an unexpected (non-comm) bug only; comm
            # errors are handled by the retry loop above.
            # Ship the worker's own traceback. Calling format_exc() on
            # the GUI thread renders 'NoneType: None', because no
            # exception is live there -- that is what hid the original
            # fault on 28 Aug 2026.
            self.data_queue.put((e, traceback.format_exc()))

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
            except Exception as e:
                attempt += 1
                self.data_queue.put(f"LOG:Reconnect failed: {e}")
                continue
            if self.stop_event.is_set():
                # Stop came while the instruments were re-opening, and its
                # own close may already have run: close what was just
                # opened, so the 6221 is not left armed after Stop.
                try:
                    self.backend.close_instruments()
                except Exception:
                    pass
                return False
            self.data_queue.put(
                f"BANNER:Reconnected at {datetime.now():%H:%M:%S} after a "
                "comm error; measurement resumed.")
            return True
        return False

    def _process_data_queue(self):
        """Drains the worker's queue on the Tk thread.

        One bad item never stops the pump (per-item try/except), and the
        re-scheduling lives in a finally, so a GUI-side error cannot leave
        a live-looking window that has silently stopped writing data.
        """
        terminal = None
        try:
            while not self.data_queue.empty():
                data = self.data_queue.get_nowait()
                try:
                    if isinstance(data, str) and data.startswith("LOG:"):
                        self.log(data[4:])
                    elif isinstance(data, str) and data.startswith("BANNER:"):
                        self.log(data[7:])
                        self._show_banner(data[7:])
                    # The worker sends (exception, formatted traceback).
                    elif isinstance(data, tuple) and len(data) == 2 and \
                            isinstance(data[0], Exception):
                        exc, tb_text = data
                        self.log(f"RUNTIME ERROR in worker thread: {exc}")
                        self.log(tb_text)
                        terminal = exc      # defer; keep draining
                    elif isinstance(data, Exception):
                        self.log(f"RUNTIME ERROR in worker thread: {data}")
                        terminal = data
                    elif data is not None:
                        # Unpack and save data
                        self._handle_new_data_point(data)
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
            try:
                if terminal is not None:
                    self._handle_runtime_error(terminal)
                elif self.is_running:
                    # Schedule the next check while the run is live
                    self.root.after(100, self._process_data_queue)
            except tk.TclError:
                pass   # window already destroyed

    def _handle_runtime_error(self, exception):
        # UNATTENDED POLICY: no modal dialog -- runs go overnight with
        # nobody at the PC, and a messagebox here would also block this
        # pump. The worker's traceback was already logged by the pump (it
        # is formatted in the worker thread, where the exception is live).
        self.log(f"RUNTIME ERROR: {type(exception).__name__}: {exception}")
        self.stop_measurement(False)
        self._alert(f"Measurement stopped by an unexpected error: "
                    f"{exception}. All data written so far is on disk.",
                    beeps=3)

    # --- Durable writes: open / append / flush / fsync / close per row,
    # --- so a power cut cannot lose OS-buffered rows.
    def _durable_write(self, path, text):
        """Append text and force it to the physical disk immediately."""
        # newline='' keeps the csv '\r\n' row ending exactly as before.
        with open(path, 'a', newline='', encoding='utf-8') as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())

    def _write_or_buffer(self, path, row_str):
        """Write a row durably; on a disk/share hiccup, buffer it for a
        retry before the next row so measured data is never silently
        dropped. While rows are pending, new rows go straight to the
        buffer to keep the file in order."""
        if self._pending_rows:
            self._pending_rows.append((path, row_str))
            return
        try:
            self._durable_write(path, row_str)
        except OSError as e:
            self._pending_rows.append((path, row_str))
            if not self._write_error_logged:
                self._write_error_logged = True
                self.log(f"WRITE ERROR: {e} - buffering rows and "
                         "retrying before every new point.")

    def _flush_pending_rows(self):
        while self._pending_rows:
            path, row = self._pending_rows[0]
            try:
                self._durable_write(path, row)
            except OSError:
                return   # still failing; keep buffer, retry next point
            self._pending_rows.popleft()
        if self._write_error_logged:
            self._write_error_logged = False
            self.log("Write path recovered; buffered rows flushed.")

    def _handle_new_data_point(self, data):
        """Helper: Unpacks, saves and logs a single data point."""
        res, volt, temp, elapsed = data
        # The row the csv module wrote before 25 Sep 2026, byte for byte:
        # no field can hold a comma, quote or newline, so none was ever
        # quoted, and csv ends a row with '\r\n'. NaN stays 'nan'.
        row = ",".join([datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                        f"{elapsed:.2f}", f"{temp:.4f}", f"{volt:.6e}",
                        f"{res:.6e}"]) + "\r\n"
        self._flush_pending_rows()
        self._write_or_buffer(self.data_filepath, row)
        self.log(f"T: {temp:.3f} K | R: {res:.4e} Ω | V: {volt:.4e} V")

        self.data_storage['time'].append(elapsed)
        self.data_storage['temperature'].append(temp)
        self.data_storage['voltage'].append(volt)
        self.data_storage['resistance'].append(res)
        self._plot_dirty = True

    def _refresh_plot(self):
        """Redraws the plots at a fixed cadence, independent of data rate.

        A normal (non-blitted) draw is used so that the axes — ticks,
        limits, gridlines and scale — always stay in sync with the data.
        """
        if self._plot_dirty:
            self._plot_dirty = False

            temps = self.data_storage['temperature']
            res = self.data_storage['resistance']
            volts = self.data_storage['voltage']
            t = self.data_storage['time']

            self.line_main.set_data(temps, res)
            self.line_sub1.set_data(temps, volts)
            self.line_sub2.set_data(t, temps)

            # Recompute and apply limits on every axis.
            self._autoscale_axis(self.ax_main, x=temps, y=res)
            self._autoscale_axis(self.ax_sub1, x=temps, y=volts)
            self._autoscale_axis(self.ax_sub2, x=t, y=temps)

            # Full redraw keeps ticks/labels/gridlines correct and is
            # resize-proof. draw_idle() coalesces redraws efficiently.
            self.canvas.draw_idle()

        if self.is_running:
            self.root.after(250, self._refresh_plot)

    def _autoscale_axis(self, ax, x, y, log_y=False, margin=0.05):
        """Rescale an axis, ignoring non-finite and (for log) non-positive
        values so the axis never collapses or freezes."""
        import math

        xs = [v for v in x if v is not None and math.isfinite(v)]
        if log_y:
            ys = [v for v in y if v is not None and math.isfinite(v) and v > 0]
        else:
            ys = [v for v in y if v is not None and math.isfinite(v)]

        if not xs or not ys:
            return

        xmin, xmax = min(xs), max(xs)
        ymin, ymax = min(ys), max(ys)

        # X padding (linear)
        xpad = (xmax - xmin) * margin or 0.5
        ax.set_xlim(xmin - xpad, xmax + xpad)

        # Y padding
        if log_y:
            # pad multiplicatively in log space
            ax.set_ylim(ymin / (1 + margin), ymax * (1 + margin))
        else:
            ypad = (ymax - ymin) * margin or abs(ymax) * margin or 1e-12
            ax.set_ylim(ymin - ypad, ymax + ypad)

    def start_visa_scan(self):
        """Starts the VISA scan in a separate thread to keep the GUI responsive."""
        self.scan_button.config(state='disabled')
        self.log("Scanning for VISA instruments...")
        threading.Thread(target=self._visa_scan_worker, daemon=True).start()
        self.root.after(100, self._process_visa_queue)

    def _visa_scan_worker(self):
        """Worker function that performs the slow VISA scan."""
        if not pyvisa:
            self.log("ERROR: PyVISA is not installed.")
            return
        try:
            rm = pyvisa.ResourceManager()
            resources = rm.list_resources()
            # Ask every address what it is while still off the GUI thread,
            # so the Cryocon can be picked by identity rather than address.
            identities = identify_resources(rm, resources)
            self.visa_queue.put((resources, identities))
        except Exception as e:
            self.visa_queue.put(e)

    def _process_visa_queue(self):
        """Checks the queue for results from the VISA scan worker."""
        try:
            result = self.visa_queue.get_nowait()
            identities = {}
            if isinstance(result, tuple) and len(result) == 2:
                result, identities = result
            if isinstance(result, Exception):
                self.log(f"ERROR during VISA scan: {result}")
            elif result:
                self.log(f"Found: {result}")
                self.cryocon_cb['values'] = result
                self.keithley_cb['values'] = result
                for res in result:
                    self.log(f"  {res}  ->  {identities.get(res, 'no reply')}")

                # Pick the Cryocon by what it says it is, not by where it
                # sits. It now sits at address 23, and 12 (the Cryocon's own
                # factory address) is shared with the Lakeshores and the
                # 6221 -- selecting by address would log the wrong
                # instrument's temperature against every resistance point.
                cryocon = next(
                    (r for r in result
                     if is_cryocon_idn(identities.get(r, ''))), None)
                if cryocon:
                    self.cryocon_cb.set(cryocon)
                    self.log(f"Cryocon identified at {cryocon} and selected.")
                else:
                    hint = next(
                        (r for r in result
                         if _is_gpib_address(r, CRYOCON_ADDRESS_HINT)), None)
                    if hint:
                        self.cryocon_cb.set(hint)
                        self.log(
                            f"WARNING: no Cryo-con answered *IDN?. Selected "
                            f"{hint} on the factory address alone -- check "
                            f"the instrument is powered and in remote.")
                    else:
                        self.log(
                            "WARNING: no Cryo-con found on the bus. Pick an "
                            "address manually if you know it.")

                keithley = next(
                    (r for r in result
                     if '6221' in str(identities.get(r, ''))), None)
                if keithley:
                    self.keithley_cb.set(keithley)
                    self.log(f"Keithley 6221 identified at {keithley}.")
                else:
                    for res in result:
                        if _is_gpib_address(res, "::13::"):
                            self.keithley_cb.set(res)
            else:
                self.log("No VISA instruments found.")

            self.scan_button.config(state='normal')

        except queue.Empty:
            # If the queue is empty, it means the worker is still running.
            self.root.after(100, self._process_visa_queue)

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno("Exit",
                                   "Measurement is running. Stop and exit?"):
                # The window goes once the worker has let go of the
                # instruments (_finalize_stop), not before.
                self._close_after_stop = True
                self.stop_measurement(from_user=False)
        elif self._stopping:
            # Stop already in progress -- just close once it finishes.
            self._close_after_stop = True
        else:
            self.warn_k6221_on_close()
            self.root.destroy()


def main():
    root = tk.Tk()
    MeasurementAppGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
