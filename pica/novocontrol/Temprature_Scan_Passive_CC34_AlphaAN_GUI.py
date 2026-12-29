"""
Module:             Temprature_Scan_Passive_CC34_AlphaAN_GUI.py
Purpose:             GUI module for Temperature-Dependent Dielectric
                     Measurement (Novocontrol Alpha-AN + Cryocon Model 34).
                     Port of keysight/Temprature_Scan_Passive_CC34_E4980A_GUI.py
                     v1.8: the read-only Cryocon side (CryoconLink,
                     Cryocon34_Backend, the 400 K STOP kill switch, the
                     opt-in STOP at Start), the per-point temperature
                     binding, the retry-forever reconnect, fsync-per-point
                     writes, keep-awake, the no-dialog unattended policy,
                     the per-frequency files and plots are unchanged; only
                     the LCR layer is replaced by the Alpha-AN backend from
                     novocontrol/Frequency_Scan_AlphaAN_GUI.py (EOI-only
                     framing, read-every-ack, SRQ completion, ZG4 AC
                     ceiling, safe-state on every exit).
                     What changed with the instrument: AC level -> ACV
                     (Vrms, ZG4 ceiling checked before any instrument is
                     opened); aperture -> MTM integration time; ALC,
                     open/short correction and cable length have no Alpha
                     equivalent and are gone; a ZG4 wire-mode box is new;
                     the DC bias field is gone (see SAFETY); R, X from
                     :FETC? -> Zs', Zs'' from ZRE?, converted at the
                     frequency the Alpha actually produced; ZRE? status 6
                     (signal source disconnected) stops the run instead
                     of entering the reconnect loop.
Original Authors:    Prathamesh Deshmukh (template programs)
Version:             V: 1.0 (Alpha-AN port, 22 Oct 2026)

SAFETY:             This module never uses DC bias. DCV/DCE are never
                    transmitted (the analyzer does have DC bias - see
                    INSTRUMENT). The Cryocon is read only except for STOP,
                    exactly as in the E4980A source. Not yet run on the
                    hardware.

INSTRUMENT:         The lab system this module was written for, read from
                    WinALPHA's auto-detect on 22 Oct 2026:
                      Analyzer   Novocontrol ALPHA ("ALPHA, BETA
                                 Analyzer"), SN 284
                      Interface  ZG4 sample cell interface, SN 284-0
                      *IDN?      ALPHA Analyzer, Novocontrol Technologies,
                                 6.25_200_40_284_ANB_16012009_G2
                      GPIB       address 10 on the BDS PC's NI GPIB card;
                                 a Keysight E4991B shares that bus at 17
                      DC bias    +/-40 V, 70 mA: ANB = 20 MHz mainframe (AN) with
                                 dc bias option B (novocontrol.de/php/ana_alpha_main.php);
                                 not measured on this unit. Limits:
                                 Alpha-A User's Manual, Issue 7/2019 Rev. 3.5, p. 173

History of the E4980A source (Cryocon side, carried over unchanged):
                     V: 1.8  (v1.3 multi-day hardening: 400 K kill
                     switch, retry-forever comm recovery, fsync-per-point
                     writes, timestamped T-log, bounded console, optional
                     plot thinning, Windows keep-awake;
                     v1.4 unattended policy: the safety-kill and
                     runtime-error handlers no longer open modal dialogs
                     - console log + beeps only, so an unattended
                     overnight run never ends behind a messagebox nobody
                     is there to click. The user-clicked Stop info box is
                     kept: that action is attended by definition;
                     v1.5, 28 Aug 2026: Cryocon Model 34 in place of the
                     Lakeshore 350. Keep Temprature_Scan_Passive_E4980A_GUI.py
                     as it is for Lakeshore work; this file is the Cryocon
                     sibling, not a replacement;
                     v1.6, 10 Sep 2026: verification pass against the
                     Lakeshore base. The two heater call sites of the base
                     are back with their Cryocon equivalent (RANGE 1,0 ->
                     STOP): the 400 K kill switch disengages the loops
                     exactly as the base does, and "STOP at Start" is an
                     opt-in checkbox, OFF by default. A heater-read comm
                     error now reaches the reconnect loop instead of being
                     swallowed; NaN temperatures no longer freeze the
                     x-axis; the runtime-error handler no longer prints
                     'NoneType: None';
                     v1.7, 17 Sep 2026: heater read-back fixed. The
                     Model 34 manual documents LOOP <n>:HTRREAD?, not
                     OUTPWR? - an undocumented mnemonic that a Cryo-con
                     answers with a timeout, which on every sweep would
                     have driven the retry-forever reconnect loop all
                     night over a logging column. The query is now
                     settled once at Start (HTRREAD? first, OUTPWR? as a
                     fallback) and falls back to logging NaN.)

Differences from the Lakeshore 350 version, all forced by the instrument:

  1. The Cryocon is read only by default. The Lakeshore version offers a
     "Set Range to Zero" checkbox (RANGE 1,0 at Start) and forces RANGE
     1,0 at 400 K. The Cryocon equivalent of both is the single command
     STOP, which disengages every control loop and drops every heater.
     Here the Start-time STOP is a checkbox that is OFF by default (the
     Cryocon may be driving the cryostat for somebody else), while the
     400 K kill switch sends STOP unconditionally, as the base does.
     STOP is the ONLY command this module ever writes. See the SAFETY
     note below.

  2. The sensor channel is chosen in the GUI. A Model 34 has four inputs
     and INPUT? reports in each channel's own display units, so the
     channel is picked explicitly and checked for Kelvin at Start.

  3. The link is opened with a settle delay and a retried first '*IDN?',
     and every operation is paced. On a Rev 3.03A unit the first command
     after a bus scan could otherwise time out inside viWrite.

  4. A worker-thread exception now travels with its own formatted
     traceback. The previous code called traceback.format_exc() on the
     GUI thread, where no exception is live, and printed 'NoneType: None'
     instead of the real fault.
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
import sys  # TerminalTee swaps sys.stdout / sys.stderr
import os
import re
import time
import ctypes
import math
import platform
import traceback
import atexit
from datetime import datetime
import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.gridspec as gridspec
import matplotlib as mpl
import runpy
from multiprocessing import Process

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


# ===============================================================================
# PICA RESOURCE RESOLUTION  (self-contained; inlined in every module)
# ===============================================================================
#
# These modules are run three ways: from inside the installed pica package,
# from a copy of the repository tree, and as a single file dropped somewhere
# on its own. The logo and the sibling utility scripts used to be reached by
# a fixed number of "..", so a file that moved lost its logo and its Scan
# button, and in one place a missing logo crashed the window before the
# console existed to report it.
#
# find_pica_root() looks for the package in three ways and gives up quietly.
# Everything downstream treats a missing resource as a disabled feature, never
# as an error: no instrument code depends on any of it.

def find_pica_root():
    """Absolute path of the pica package directory, or None.

    Tried in order: the installed package, then each directory above this
    file, then a 'pica' directory inside each of those. A directory counts as
    the package root when it holds both 'assets' and 'utils'.
    """
    def looks_like_root(path):
        return (os.path.isdir(os.path.join(path, "assets")) and
                os.path.isdir(os.path.join(path, "utils")))

    try:
        import pica as _pica_pkg
        pkg_dir = os.path.dirname(os.path.abspath(_pica_pkg.__file__))
        if looks_like_root(pkg_dir):
            return pkg_dir
    except Exception:
        pass

    try:
        here = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        here = os.path.abspath(os.getcwd())

    candidate = here
    for _ in range(5):
        if looks_like_root(candidate):
            return candidate
        nested = os.path.join(candidate, "pica")
        if os.path.isdir(nested) and looks_like_root(nested):
            return nested
        parent = os.path.dirname(candidate)
        if parent == candidate:
            break
        candidate = parent
    return None


PICA_ROOT = find_pica_root()


def pica_asset(*parts):
    """Absolute path to a file under pica/assets, or '' if unavailable."""
    if not PICA_ROOT:
        return ""
    path = os.path.join(PICA_ROOT, "assets", *parts)
    return path if os.path.exists(path) else ""


def pica_utility(script_name):
    """Absolute path to a script under pica/utils, or '' if unavailable."""
    if not PICA_ROOT:
        return ""
    path = os.path.join(PICA_ROOT, "utils", script_name)
    return path if os.path.exists(path) else ""


def launch_pica_utility(script_name, friendly_name):
    """Run a pica/utils script in its own process.

    Says plainly what is missing rather than reporting a path that was only
    ever a guess. Returns True if the process was started.
    """
    path = pica_utility(script_name)
    if not path:
        messagebox.showerror(
            f"{friendly_name} Not Available",
            f"{friendly_name} could not be found.\n\n"
            "This module is running outside the pica package, so the shared "
            "utilities in pica/utils are not reachable. Everything else in "
            "this window works normally; copy the file into pica/<folder>/ "
            "to get the utility buttons back.")
        return False
    try:
        Process(target=run_script_process, args=(path,)).start()
        return True
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch {friendly_name}: {e}")
        return False


def launch_plotter_utility():
    """Finds and launches the plotter utility script in a new process."""
    launch_pica_utility("PlotterUtil_GUI.py", "Plotter Utility")


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    launch_pica_utility("GPIB_Instrument_Scanner_GUI.py", "GPIB Scanner")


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
# CRYOCON MODEL 34 CONSTANTS
# ===============================================================================

# A Cryo-con replies to *IDN? with something like
# "Cryocon Model 34, Rev 3.03A". Both spellings of the maker name are in
# circulation, so both are accepted.
CRYOCON_IDN_MARKERS = ("CRYOCON", "CRYO-CON", "CRYO CON")

# Input channels on a Model 34.
CRYOCON_INPUT_CHANNELS = ('A', 'B', 'C', 'D')

# Control loops. Loop 1 is the primary heater; its output power is read
# (never set) so the T-log keeps the heater column the Lakeshore file has.
CRYOCON_HEATER_LOOP = '1'

# How that output power is asked for. The Model 34 manual's Remote Command
# Summary lists exactly one heater read-back:
#
#     LOOP:HTRREAD?   "Queries the output current of the selected control
#                      loop. This is a numeric field that is a percent of
#                      full scale."   (example reply: '22%')
#
# ... and the lab unit refuses it. On 2026-09-25, five diagnostic runs
# agreeing exactly (Untracked_Stuff/Lab_Imports/log_25_09_26/):
#
#     HEATER:OUTPWR?    -> '0'        ANSWERS
#     HEATER:HTRREAD?   -> TIMEOUT
#     LOOP 1:HTRREAD?   -> TIMEOUT    (the documented one)
#     LOOP 1:OUTPWR?    -> TIMEOUT
#
# So the original bug was the PREFIX, not the mnemonic: this firmware
# addresses its loops by NAME (HEATER = loop 1, AOUT = loop 2) and under
# that prefix it takes the undocumented OUTPWR? and refuses the documented
# HTRREAD?. Neither the manual nor the earlier correction predicts that,
# which is exactly why the mnemonic is asked of the instrument rather than
# chosen here.
#
# Full commands, not sub-mnemonics, because the prefix is part of what is
# in question. Ordered with the one that works on the lab unit first, so a
# normal run pays one query instead of four timeouts; the rest are for
# other firmware. Settled once, at Start, by
# Cryocon34_Backend.probe_heater_command(): an unknown command on a
# Cryo-con times out rather than answering, and a timeout on every sweep
# would otherwise drive the worker's retry-forever reconnect loop all
# night over a logging column. If none is answered the column logs NaN
# and the run carries on.
CRYOCON_HEATER_QUERIES = (
    'HEATER:OUTPWR?',
    'HEATER:HTRREAD?',
    'LOOP {loop}:HTRREAD?',
    'LOOP {loop}:OUTPWR?',
)

# Lab address, used only as a last-resort hint. Identification is by
# *IDN? content, so a re-addressed Cryocon is still found.
# The lab's Cryocon 34 was moved to IEEE address 23 on 3 Sep 2026: 12 is the
# shared factory default of the Cryocon, the Lakeshore 340/350 and the 6221.
# Board-independent hint ("::23::INSTR" matches GPIB0 or GPIB1); *IDN? decides.
CRYOCON_ADDRESS_HINT = "::23::INSTR"

# --- SAFETY: what happens at the 400 K limit -----------------------------
# The Lakeshore version forces RANGE 1,0 (heater output 1 OFF) and stops
# the run. The Cryocon equivalent is STOP, which disengages BOTH control
# loops and drops both heaters (Cryocon 34 manual: "STOP: disengage all
# control loops"; CONTROL re-engages them). That is what check_safety_kill
# sends, three attempts, exactly as the base retries RANGE 1,0. STOP has no
# reply, so nothing is left unread on the bus.
#
# The base also zeroes the heater range at Start when its "Set Range to
# Zero" box is ticked (ticked by default there). Here the same thing is the
# "Disengage Cryocon control loops at Start (STOP)" box, OFF by default:
# the Cryocon may be driving the cryostat for another program, and a
# passive monitor must not switch that off unless told to.
#
# STOP is the only command ever written. No *RST (a ~15 s hardware reset
# on this instrument), no CONTROL, no loop, heater, range or setpoint
# command. CryoconLink.write() exists for STOP alone and every write goes
# through the same pacing as the queries.
CRYOCON_STOP_COMMAND = "STOP"


# ===============================================================================
# CRYOCON LINK HARDENING  (read-only; inlined so each module stays standalone)
# ===============================================================================
#
# Two failures seen on a Cryo-con Model 34 Rev 3.03A (then at GPIB address
# 12; the lab unit is at 23 since 3 Sep 2026), 28 Aug 2026:
#
#   1. The bus scan identified the instrument, and the very next session's
#      '*IDN?' died inside viWrite with VI_ERROR_TMO. Pressing Start again
#      connected normally. A timeout on the WRITE means the instrument stopped
#      accepting bytes for a moment, not that it is absent or at another
#      address, so the cure is to wait and ask again instead of giving up.
#      Handled by CRYOCON_OPEN_SETTLE_S plus the retry loop in CryoconLink.
#
#   2. A reading query answered with a Cryo-con status string instead of a
#      number and float() raised, which killed the worker thread. The front
#      panel shows seven dashes for a sensor fault and seven dots for a
#      reading that is inside the instrument's range but off the sensor's
#      calibration curve; over the bus those arrive as the literal strings
#      below. Handled by parse_cryocon_number(), which names the condition
#      instead of raising a bare ValueError.
#
# Nothing in this block writes to the instrument. GPIB device clear is an
# interface message rather than a SCPI command, but its effect is
# device-dependent and the Cryo-con guide does not document it, so it stays
# off unless ALLOW_DEVICE_CLEAR_ON_RETRY is turned on deliberately.

CRYOCON_TIMEOUT_MS = 10000          # per-operation VISA timeout
CRYOCON_OPEN_SETTLE_S = 0.30        # pause after open, before the first command
CRYOCON_MIN_GAP_S = 0.08            # minimum gap between consecutive operations
CRYOCON_CONNECT_ATTEMPTS = 3        # tries for the first '*IDN?'
CRYOCON_RETRY_WAIT_S = 1.5          # pause between those tries

# A sensor-status reply ('-------' / '.......') is an INVALID READING, not a
# comm error: the instrument answered, the sensor did not, so reconnecting
# cannot cure it and the retry-forever comm loop must never be entered on
# one. Almost all of them are transient (dashes while an input range
# switches), so the reading is retried in place first; past that the point's
# temperature becomes NaN. The electrical measurement at that point is still
# good and is still written -- only the thermometry column is missing.
CRYOCON_READ_RETRIES = 3            # extra tries before a point becomes NaN
CRYOCON_READ_RETRY_S = 0.3          # pause between those tries
ALLOW_DEVICE_CLEAR_ON_RETRY = False # see note above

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


class CryoconLink:
    """One paced VISA session to a Cryo-con, opened with retries.

    Every method is a query unless the caller explicitly asks for write().
    The only caller of write() in this module is the STOP path (the
    Start-time checkbox and the 400 K kill switch).
    """

    def __init__(self, visa_address, timeout_ms=CRYOCON_TIMEOUT_MS,
                 log=None):
        # Gate on the module object, not on the import-time flag: the test
        # harness swaps in a fake pyvisa after import, and a flag frozen at
        # import would lock it out.
        if pyvisa is None:
            raise ConnectionError(
                "PyVISA is not available. Install pyvisa and a VISA backend "
                "(NI-VISA or pyvisa-py).")
        self.address = visa_address
        self.timeout_ms = timeout_ms
        self.instrument = None
        self.idn = ""
        self._log = log if callable(log) else (lambda msg: print(msg))
        self._last_io = 0.0
        self.rm = pyvisa.ResourceManager()
        self._open_and_identify()

    # -- session handling --

    def _drop_session(self):
        if self.instrument is not None:
            try:
                self.instrument.close()
            except Exception:
                pass
            finally:
                self.instrument = None

    def _open_and_identify(self):
        last_error = None
        for attempt in range(1, CRYOCON_CONNECT_ATTEMPTS + 1):
            try:
                self.instrument = self.rm.open_resource(self.address)
                self.instrument.timeout = self.timeout_ms
                # The Cryocon GPIB port frames lines with EOI and no EOS
                # character, so the PyVISA termination defaults are left alone.
                time.sleep(CRYOCON_OPEN_SETTLE_S)
                if attempt > 1 and ALLOW_DEVICE_CLEAR_ON_RETRY:
                    try:
                        self.instrument.clear()
                        time.sleep(CRYOCON_OPEN_SETTLE_S)
                    except Exception as exc:
                        self._log(f"  Device clear declined: {exc}")
                self.idn = self.query('*IDN?')
                if not self.idn:
                    raise ConnectionError(
                        f"{self.address} accepted the command but sent no "
                        "identification.")
                if attempt > 1:
                    self._log(f"  Cryocon answered on attempt {attempt}.")
                return
            except Exception as exc:
                last_error = exc
                self._drop_session()
                if attempt < CRYOCON_CONNECT_ATTEMPTS:
                    self._log(
                        f"  Cryocon did not answer at {self.address} "
                        f"(attempt {attempt} of {CRYOCON_CONNECT_ATTEMPTS}): "
                        f"{type(exc).__name__}. Retrying in "
                        f"{CRYOCON_RETRY_WAIT_S:.1f} s.")
                    time.sleep(CRYOCON_RETRY_WAIT_S)
        raise ConnectionError(
            f"No reply from a Cryo-con at {self.address} after "
            f"{CRYOCON_CONNECT_ATTEMPTS} attempts. Last error: {last_error}. "
            "Check that the instrument is powered, that its SYS menu has "
            "RIO-Port set to GPIB rather than RS-232, and that RIO-Address "
            "matches this VISA address.")

    # -- paced I/O --

    def _pace(self):
        """Hold a minimum gap between operations. Rev 3.03A firmware is slow
        and back-to-back traffic is what provoked the write timeout."""
        gap = CRYOCON_MIN_GAP_S - (time.time() - self._last_io)
        if gap > 0:
            time.sleep(gap)

    def query(self, command):
        if self.instrument is None:
            raise ConnectionError("Not connected to the Cryocon.")
        self._pace()
        try:
            reply = self.instrument.query(command)
        finally:
            self._last_io = time.time()
        return reply.strip()

    def write(self, command):
        """Paced write. Cryocon set commands send no reply, so there is
        nothing to read back and nothing is left on the bus. Same pacing
        as query(): back-to-back traffic is what provoked the Rev 3.03A
        write timeout. Only STOP is ever sent through here."""
        if self.instrument is None:
            raise ConnectionError("Not connected to the Cryocon.")
        self._pace()
        try:
            self.instrument.write(command)
        finally:
            self._last_io = time.time()

    def reconnect(self):
        """Drop the session and open a fresh one. Sends no SCPI beyond
        '*IDN?'; used after a comm failure mid-run."""
        self._drop_session()
        time.sleep(CRYOCON_RETRY_WAIT_S)
        self._open_and_identify()

    @property
    def is_connected(self):
        return self.instrument is not None

    def close(self):
        """Close the session only. No *RST, no STOP, no heater, loop or
        setpoint command, so whatever is driving the cryostat carries on."""
        self._drop_session()


# ===============================================================================
# BACKEND: CRYOCON MODEL 34  (read only)
# ===============================================================================

class Cryocon34_Backend:
    """Passive temperature source for the dielectric scan.

    Every method is a query except stop_control_loops(), the Cryocon
    equivalent of the Lakeshore base's RANGE 1,0 (heater off). No *RST
    (on a Cryocon that is a ~15 s hardware reset to power-up defaults),
    no CONTROL, no loop, heater-range or setpoint command. Unless the
    Start-time STOP box is ticked or the 400 K limit is reached, whatever
    is driving the cryostat is untouched from Start to Stop.
    """

    def __init__(self, visa_address, channel='A', log=None):
        self.channel = (str(channel).strip().upper() or 'A')
        self.log = log if callable(log) else (lambda msg: print(msg))
        self.link = CryoconLink(visa_address, log=self.log)
        self.idn = self.link.idn
        self.status_reports = 0     # sensor-fault readings seen so far
        # Which heater read-back this unit answers; settled at Start by
        # probe_heater_command(). None once probed = no read-back at all.
        self.heater_query = None
        self.heater_probed = False
        if not is_cryocon_idn(self.idn):
            self.link.close()
            raise ConnectionError(
                f"{visa_address} is not a Cryo-con: it identifies itself as "
                f"'{self.idn}'. Its reply to INPUT? would be logged as a "
                "sample temperature, so this refuses to continue. Scan the "
                "bus and pick the Cryocon's actual address (it does not have "
                f"to be {CRYOCON_ADDRESS_HINT}).")
        self.log(f"Cryocon connected: {self.idn}")

    def verify_channel(self, reconnecting=False):
        """Confirm the chosen channel reads Kelvin and has a live sensor.

        Both checks run at Start so a wrong or empty channel is named here,
        by channel letter, rather than killing the worker thread after the
        first sweep. INPUT? reports in the channel's own display units, so a
        channel left in C or F would silently log wrong numbers.
        """
        ch = self.channel
        units = self.link.query(f'INPUT {ch}:UNITS?').upper()
        if not units.startswith('K'):
            raise ValueError(
                f"Cryocon channel {ch} is reporting in '{units}', not "
                "Kelvin. Either set that channel to K on the Cryocon front "
                "panel (this program never writes to it), or pick the "
                "channel your sample sensor is actually on.")
        try:
            value = self.get_temperature()
            self.log(f"  Cryocon channel {ch}: {value:.4f} K, units K. "
                     "Heater and loop state unchanged.")
        except CryoconStatusError as e:
            # At Start an open sensor is worth refusing. On a reconnect the
            # link is back and only the sensor is out: carry on, or the
            # dielectric data stops too. The points get T = NaN.
            if not reconnecting:
                raise
            value = float('nan')
            self.log(f"  Reconnected; {e} Points are logged with T = NaN "
                     "until the sensor reads again.")
        # Settle the heater read-back here, while Start is still attended.
        self.probe_heater_command()
        return value

    def get_temperature(self, sensor=None):
        """Strict read: a sensor-status reply raises.

        Used by verify_channel() at Start, where a faulted channel really
        is a reason to refuse to run. The sweep uses the tolerant read.
        """
        ch = (str(sensor).strip().upper() if sensor else self.channel)
        raw = self.link.query(f'INPUT? {ch}')
        return parse_cryocon_number(raw, 'temperature reading', ch)

    def read_temperature_tolerant(self, sensor=None):
        """One temperature for a data point: NaN instead of a raise.

        A status reply is retried in place, because dashes during a range
        switch clear within a second and must not cost a point. If it still
        will not read, NaN comes back: the point keeps its capacitance and
        conductance, the temperature column reads NaN, the plot leaves a
        gap, and the run carries on. A genuine comm failure still raises,
        and the worker's retry-forever reconnect loop takes it.
        """
        ch = (str(sensor).strip().upper() if sensor else self.channel)
        for attempt in range(CRYOCON_READ_RETRIES + 1):
            raw = self.link.query(f'INPUT? {ch}')
            try:
                return parse_cryocon_number(raw, 'temperature reading', ch)
            except CryoconStatusError as e:
                if attempt < CRYOCON_READ_RETRIES:
                    time.sleep(CRYOCON_READ_RETRY_S)
                    continue
                self.status_reports += 1
                if (self.status_reports <= 5
                        or self.status_reports % 25 == 0):
                    self.log(f"Sensor fault #{self.status_reports}: "
                             f"temperature logged as NaN, run continues. {e}")
                return float('nan')

    def probe_heater_command(self, loop=CRYOCON_HEATER_LOOP):
        """Settle, once and at Start, how this unit reports heater output.

        The documented Model 34 query is 'LOOP <n>:HTRREAD?', but the lab
        unit answers only the undocumented 'HEATER:OUTPWR?', so that form
        is tried first and the rest follow (see CRYOCON_HEATER_QUERIES). An unrecognised
        command does not come back with an error string on a Cryo-con,
        it comes back as a VISA timeout, which is indistinguishable from
        a dead bus at the call site - so the guessing is confined to
        Start, where somebody is watching, instead of happening on every
        sweep in front of the retry-forever reconnect loop.

        Sets self.heater_query to the mnemonic that answered, or to None
        if none did, and returns it. With None the Heater_pct column
        logs NaN for the rest of the run and the bus is left alone.
        """
        self.heater_probed = True
        answered_but_not_a_number = None
        for query in CRYOCON_HEATER_QUERIES:
            command = query.format(loop=loop)
            try:
                raw = self.link.query(command)
            except Exception as e:
                self.log(f"  Heater read-back '{command}' did not answer "
                         f"({e}); trying the next form.")
                continue
            try:
                value = parse_cryocon_number(raw.rstrip('%'), command)
            except CryoconStatusError as e:
                if str(raw).strip().upper().startswith('NACK'):
                    # 'NACK' is the instrument saying it did not take the
                    # command at all - a rejection, not a reading. Move on
                    # rather than settling on a query that can only ever
                    # produce NaN, once per sweep, all night.
                    self.log(f"  Heater read-back '{command}' was not "
                             "acknowledged; trying the next form.")
                    continue
                # Otherwise the instrument replied, so it knows the
                # command; the loop just has nothing to report right now.
                self.log(f"  Heater read-back '{command}' answered "
                         f"'{raw}' ({e}).")
                if answered_but_not_a_number is None:
                    answered_but_not_a_number = command
                continue
            self.heater_query = command
            self.log(f"  Heater read-back: '{command}' -> {value:.1f} %.")
            return command
        self.heater_query = answered_but_not_a_number
        if self.heater_query is None:
            self.log("  No heater read-back on this controller "
                     f"(tried {', '.join(CRYOCON_HEATER_QUERIES)}). "
                     "Heater_pct will be logged as NaN; the temperature "
                     "and dielectric data are unaffected.")
        return self.heater_query

    def get_heater_output(self, loop=CRYOCON_HEATER_LOOP):
        """Loop output power as a percentage of full scale. Query only.

        The Cryocon equivalent of the base's 'HTR? 1'; kept so the T-log
        keeps its Heater_pct column. A status reply (loop off, 'N/A',
        dashes) gives NaN rather than raising: a heater number that cannot
        be read is not a reason to interrupt a dielectric measurement. A
        COMM failure still raises, as 'HTR?' did in the base, so the
        worker's retry-forever reconnect loop sees it instead of the
        error being hidden behind a NaN until the next INPUT?.

        The mnemonic is the one probe_heater_command() settled on at
        Start. If that found none, nothing is put on the bus at all.
        """
        if not self.heater_probed:
            self.probe_heater_command(loop)
        if self.heater_query is None:
            return float('nan')
        # heater_query is the WHOLE command, prefix included, because the
        # prefix is part of what probe_heater_command() settled.
        command = self.heater_query
        raw = self.link.query(command)
        try:
            return parse_cryocon_number(raw.rstrip('%'), command)
        except CryoconStatusError:
            return float('nan')

    def stop_control_loops(self):
        """STOP: disengage all Cryocon control loops and drop the heaters.

        This is the Cryocon equivalent of the base's 'RANGE 1,0' (heater
        output OFF). It is the only command this module ever writes, and
        it is sent from exactly two places: the opt-in Start-time
        checkbox and the 400 K kill switch. STOP returns nothing, so no
        reply is left unread on the bus.
        """
        self.link.write(CRYOCON_STOP_COMMAND)
        self.log("Cryocon control loops disengaged (STOP).")

    def reconnect(self):
        self.link.reconnect()

    def close(self):
        """Close the session only. Nothing is written on the way out."""
        if self.link:
            try:
                self.link.close()
            except Exception as e:
                print(f"Warning: Issue during Cryocon shutdown: {e}")


# ===============================================================================
# BACKEND: NOVOCONTROL ALPHA-AN  (copied from
# novocontrol/Frequency_Scan_AlphaAN_GUI.py - keep the two in step)
#
# SAFETY CONSTANTS - hardware ceilings. NEVER raise these to "make it work".
# ===============================================================================

# Alpha-AN generator span, 3 uHz - 20 MHz (Alpha-A User's Manual, Issue
# 7/2019 Rev. 3.5, p. 103 and p. 173). Every requested frequency is
# checked against this before a single byte reaches the bus.
FREQ_HW_MIN, FREQ_HW_MAX = 3e-6, 20e6

# Generator AC amplitude ceiling (Vrms), from the ZG4 spec: 3 Vrms up to
# 4 MHz, 2 Vrms from 4 to 10 MHz (ZG4 technical data chart), 1 Vrms above
# 10 MHz. Frequency-dependent, so it is enforced per-point rather than as
# one flat number. The 2 Vrms mid tier is the conservative reading of the
# manual ("3 Vrms <= 10 MHz" in one place, "2 Vrms above 4 MHz" in the
# ZG4 chart) - we take the lower of the two.
# ACV is the open-circuit voltage behind the generator's 50 ohm output
# (novocontrol.de/php/ana_alpha_main.php), so the sample gets only
# |Z / (Z + 50 ohm)| x ACV: nearly all of it above a few kohm, but only half
# for a 50 ohm load. The measured impedance is not affected; only the field on
# a low-impedance sample is lower.
ACV_MAX_LOW_FREQ = 3.0        # <= 4 MHz
ACV_MAX_MID_FREQ = 2.0        # 4 - 10 MHz
ACV_MAX_HIGH_FREQ = 1.0       # > 10 MHz
ACV_FREQ_MID_HZ = 4e6
ACV_FREQ_BREAK_HZ = 10e6

# Integration time bounds (s). MTM=0 is legal and means "shortest available";
# the analyzer never integrates less than one period regardless, which is
# where the recipe's "max of 0.5 s or 1 period" behaviour comes from. The
# 0.01 s floor here is conservative but harmless.
MTM_MIN_S, MTM_MAX_S = 0.01, 1000.0

# ZRE? status field. 2 = Result Valid; anything else is not trustworthy.
# Meanings verified against the Alpha manual.
STATUS_RESULT_VALID = 2
# Statuses that abort the whole sweep rather than just flagging one point.
# 6 = the signal source was disconnected mid-measurement (hardware fault).
STATUS_FATAL = frozenset({6})
STATUS_MEANINGS = {
    0: "Invalid (result buffer empty)",
    1: "Measurement still in progress",
    2: "Result valid",
    3: "Voltage V1 out of range for sample measurement (check ACV/sample)",
    4: "Current out of range for sample measurement (check ACV/sample)",
    5: "Voltage V1 out of range for reference measurement",
    6: "Signal source disconnected during measurement (hardware fault)",
}

# Acknowledgment strings a Novocontrol executable command leaves in the
# result buffer. Every set command (ACV=, MTM=, GFR=, FRS=, ...) answers
# "OK" on success or one of these codes on failure, and that response MUST
# be read - otherwise it desynchronizes every later query. MST is sent
# without reading an answer. The manual lists "OK" for it (p. 112), but its
# own example program goes straight from MST to the SRQ and then ZRE?
# (App. B, p. 183 and p. 188), and PICA does the same. TO CHECK on the instrument: when
# that "OK" arrives. Until then a refused MST shows up as an SRQ timeout.
# Codes: Alpha-A User's Manual, Issue 7/2019 Rev. 3.5, Tab. 22, pp. 170-171
# (the command pages also write "CE" for the connection test, p. 99).
CMD_ERROR_MEANINGS = {
    "AR": "POT/GAL only: the current exceeds the fixed current range",
    "CA": "Cannot execute during an active calibration",
    "CE": "System connection test (CONCHECK) required",
    "CR": "Required test-interface calibration does not exist (Recalibrate)",
    "CN": "Unavailable while the CE output of a POT/GAL interface is "
          "connected",
    "EC": "System connection test (CONCHECK) required",
    "ER": "General command error",
    "HR": "The REF calibration of the IMP_HV150 mode is invalid",
    "II": "Command not supported by the connected test interface",
    "IM": "Command not available in the current mode (MODE=)",
    "IP": "Invalid command parameter",
    "MR": "Not allowed while a measurement/calibration is running",
    "NA": "DC bias is not activated (DCE=1 must come first)",
    "NC": "Unavailable while the CE output of a POT/GAL interface is not "
          "connected",
    "NI": "Calibration started without its _INIT command",
    "NO": "The DC bias option is not installed in this mainframe",
    "RE": "Range error: a parameter is outside the allowed range",
    "UC": "Unknown command",
}

# ZG4 interface code reported by INTTYP? (the ZG4 is code 5, not a string).
ZG4_INTERFACE_CODE = 5

# Timeouts (s) for the SRQ waits. A REF calibration takes ~30 s.
SRQ_TIMEOUT_MEASURE_S = 120.0
# VISA timeouts are 32-bit milliseconds, so no wait may pass 4.29e6 s.
SRQ_TIMEOUT_MAX_S = 4.0e6
SRQ_TIMEOUT_CAL_S = 300.0


def point_timeout_s(freq_hz, mtm_s):
    """How long to wait for one point before calling it failed (seconds).

    Only the Novocontrol programs need a limit that grows this much. The
    Alpha-AN measures down to 3 uHz (Alpha-A User's Manual, Issue 7/2019
    Rev. 3.5, p. 103 and p. 173), where one signal period lasts minutes to
    days. The LCR meter programs in PICA start at 20 Hz (one period is
    50 ms), so a short fixed limit is enough there.

    Signal periods one point can need (same manual):
      - 4 to 6 below 1 Hz with the reference measurement on (Tab. 18 and
        Tab. 20, pp. 89-90);
      - about 1 more for each decade of current range the Alpha switches
        (p. 122). Auto ranging is always on in impedance mode (p. 108) and
        is left alone here, so the current range is still chosen by the
        Alpha; the ZG4 ranges run from 40 mA to 1.5 pA, about 11 decades
        (p. 173).
    6 + 11 + 1 spare = 18 periods, plus 60 s for commands and settling. A
    long integration time (MTM) counts 4 times, for the sample and the
    reference measurement with their delays.

    Below about 4.5 uHz the VISA limit (SRQ_TIMEOUT_MAX_S) allows fewer, 12 at
    3 uHz.

    This is only a ceiling: the SRQ ends the wait as soon as the point is
    done, so good points are never slowed down.
    """
    period_s = 1.0 / float(freq_hz)
    budget_s = 4.0 * max(float(mtm_s), period_s) + 14.0 * period_s + 60.0
    return min(SRQ_TIMEOUT_MAX_S, max(SRQ_TIMEOUT_MEASURE_S, budget_s))


def freq_tag(freq_hz):
    """Frequency label for file names and the plot dropdown.

    int(f) collapsed sub-Hz and fractional frequencies (0.1 and 0.5 Hz both
    became "0"), interleaving two frequencies in one file. Integer
    frequencies keep their old form, so existing file names do not change.
    """
    f = float(freq_hz)
    return str(int(f)) if f.is_integer() else format(f, ".10g")

# After *RST the Alpha drops off the GPIB bus while it reinitializes (no
# listener: every write fails with VI_ERROR_NLISTENERS, NI-488.2's ENOL) and
# only answers again some seconds later. Seen on hardware 22 Oct 2026: a
# fixed 1 s sleep was too short and MODE=IMP failed. Commands are retried on
# "no listeners" and on timeout, until this deadline.
# Through 64-bit Keysight VISA (23 Oct 2026) the first *IDN? after *RST did
# not fail with "no listeners" but hung in viWrite for the whole 60 s session
# timeout (VI_ERROR_TMO). While waiting, each try therefore gets a short
# timeout of its own, and a timed-out try is followed by a device clear.
# On one PC (23 Oct 2026) the Alpha answered 1.4 s after *RST through the
# 32-bit NI-488.2 edition and 4.1 s through 64-bit VISA, so the first try
# waits RESET_SETTLE_S and the deadline is generous.
# A session opened just after a park (*RST) can meet the same wait, so
# connect retries *IDN? the same way for CONNECT_READY_TIMEOUT_S.
RESET_SETTLE_S = 2.0
RESET_READY_TIMEOUT_S = 60.0
RESET_RETRY_INTERVAL_S = 0.5
RESET_POLL_TIMEOUT_MS = 3000
CONNECT_READY_TIMEOUT_S = 15.0


class StopRequested(Exception):
    """Stop was pressed while the instruments were being connected or
    initialised. Raised by the stop-aware waits so the worker unwinds
    before any measurement is started."""

# VISA status codes, as pyvisa reports them in VisaIOError.error_code.
# NLISTENERS: no listener at that address; the write put no byte on the bus,
# so it is the one GPIB error that is always safe to retry.
# NCIC: the board is not Controller-In-Charge - typically left behind by
# WinALPHA / WinDETA; cleared by one Interface Clear on the board.
# TMO: the transfer did not complete in time; part of a command may have
# reached the device, so it is retried only after a device clear.
VI_ERROR_NLISTENERS = -1073807265
VI_ERROR_NCIC = -1073807264
VI_ERROR_TMO = -1073807339

# The Alpha's address on the BDS bus, as WinALPHA's auto-detect reports it
# ("Found device: Address: 10 - IDN string: ALPHA Analyzer, ..."). The
# Keysight E4991B shares that bus at 17.
DEFAULT_ALPHA_PAD = 10

EPS0_SI = 8.8541878128e-12   # F/m  - used for the geometric capacitance C0
EPS0_CM = 8.8541878128e-14   # F/cm - used only so sigma lands in S/cm

# Wire modes exposed by the ZG4 interface.
WIRE_MODES = ("2", "3", "4")


# WinDETA Tscan export: one file per fixed frequency, laid out exactly like
# data_file_for_ref/Sample_Tscan.TXT - title line, geometry line, fixed
# value(s) line, this column header, then T / eps' / eps'' / tan(delta) /
# phi rows. WinDETA writes the temperature in deg C and the file in cp1252
# with CRLF. Tan(Delta) and Phi [Deg] are spelt as in the GUI frequency
# scan's WINDETA_HEADER (user request, 27 Oct 2026). Never add lines to it.
WINDETA_TSCAN_HEADER = (" Temp. [°C]\t Eps'    \t Eps''   \t Tan(Delta)\t"
                        " Phi [Deg]")
KELVIN_OFFSET = 273.15


def compute_c0(diameter_mm, thickness_mm):
    """Geometric (empty-cell) capacitance of a round-plate electrode, in F.

    A = pi * (D/2)^2 ;  C0 = eps0 * A / d
    """
    if diameter_mm <= 0 or thickness_mm <= 0:
        raise ValueError("Diameter and thickness must both be positive.")
    d_m = diameter_mm * 1e-3
    t_m = thickness_mm * 1e-3
    area = math.pi * (d_m / 2.0) ** 2
    return EPS0_SI * area / t_m


def compute_c0_from_area(area_mm2, thickness_mm):
    """Geometric (empty-cell) capacitance from electrode AREA, in F.

    For irregular electrodes where the area is known directly.
    C0 = eps0 * A / d, with A in mm^2 (as WinDETA) and d in mm.
    """
    if area_mm2 <= 0 or thickness_mm <= 0:
        raise ValueError("Area and thickness must both be positive.")
    a_m2 = area_mm2 * 1e-6
    t_m = thickness_mm * 1e-3
    return EPS0_SI * a_m2 / t_m


def c0_from_params(params):
    """C0 from the geometry the user chose (validated, positive)."""
    if params["geometry_mode"] == "area":
        return compute_c0_from_area(params["area_mm2"],
                                    params["thickness_mm"])
    return compute_c0(params["diameter_mm"], params["thickness_mm"])


def calculate_eps(f_actual, zr, zi, c0):
    """eps' and eps'' from the series impedance Zs = zr + j*zi, as the
    frequency scan module (and WinDETA) computes them:

        eps* = 1 / (j * w * C0 * Zs)
    """
    omega = 2.0 * math.pi * f_actual
    omega_safe = omega if omega != 0 else 1e-20
    z_mag_sq = zr ** 2 + zi ** 2
    z_mag_sq_safe = z_mag_sq if z_mag_sq != 0 else 1e-20
    c0_safe = c0 if c0 != 0 else 1e-20
    denom = omega_safe * c0_safe * z_mag_sq_safe
    return -zi / denom, zr / denom


def loss_phase_cp_g(zr, zi, f_actual):
    """Loss tangent, phase, Cp and G from Zs = zr + j*zi, exactly as the
    GUI frequency scan computes them: (tan_delta, phi_deg, Cp, G).

        tan(delta) = eps''/eps' = -R/X     (WinDETA 'Tan(Delta)')
        phi        = atan2(X, R) in deg    (phase of Z, negative for a
                                            capacitor)
        Cp = B/w = -X / (w*|Z|^2)          parallel capacitance, F
        G  = R / |Z|^2                     parallel conductance, S

    Only tan_delta and phi go to the WinDETA Tscan file.
    """
    omega = 2.0 * math.pi * f_actual
    omega_safe = omega if omega != 0 else 1e-20
    z_mag_sq = zr ** 2 + zi ** 2
    z_mag_sq_safe = z_mag_sq if z_mag_sq != 0 else 1e-20
    zi_safe = zi if zi != 0 else 1e-20

    tan_d = -zr / zi_safe
    phi_deg = math.degrees(math.atan2(zi, zr))
    cp = -zi / (omega_safe * z_mag_sq_safe)
    g = zr / z_mag_sq_safe
    return (tan_d, phi_deg, cp, g)


def windeta_tscan_header_lines(params, freq_hz, when):
    """The three header lines of a WinDETA Tscan export plus its column
    header (Sample_Tscan.TXT). The title is the sample name, dated like
    the frequency scan's WinDETA file. WinDETA records a diameter only, so
    an area is written as the round plate of the same area.
    """
    if params["geometry_mode"] == "area":
        diameter = 2.0 * math.sqrt(params["area_mm2"] / math.pi)
    else:
        diameter = params["diameter_mm"]
    date_str = f"{when.day:2d}.{when.month:02d}.{when.year}"
    time_str = f"{when.hour}:{when.minute:02d}"
    return [
        f"{params['sample_name']}, {date_str}, {time_str}",
        f"Diameter[mm] {diameter:.3e}  "
        f"Thickness[mm] {params['thickness_mm']:.3e}  "
        f"Spacer Capacity[pF] {0.0:.3e}  Spacer Area[mm^2] {0.0:.3e}",
        f"Fixed value(s) :  Freq. [Hz]={freq_hz:.3e}  "
        f"AC Volt  [Vrms]={params['acv']:.3e}",
        WINDETA_TSCAN_HEADER,
    ]


def windeta_tscan_row(temp_k, eps1, eps2, tan_d, phi_deg):
    """One WinDETA Tscan data row: T in deg C, then eps', eps'',
    tan(delta) and phi (deg)."""
    return "\t".join(f"{v:.5e}"
                     for v in (temp_k - KELVIN_OFFSET, eps1, eps2,
                               tan_d, phi_deg))


def dat_metadata_lines(params, c0_farads, freq_hz, when):
    """'#' comment rows for a PICA per-frequency file: what WinDETA keeps
    in its measurement definition (SAMPLE / START CONDITIONS / LIST /
    IMPEDANCE DEVICE sections of mes_def_Tscan.txt), so a file documents
    itself.

    ASCII only - the lab PCs are cp1252 and the Plotter skips '#' rows.
    The analyzer settings below are the ones initialize_instrument sends.
    """
    freqs = params["frequencies"]
    if params["geometry_mode"] == "area":
        evaluation = "Area electrode"
        size = f"A = {params['area_mm2']} mm^2"
    else:
        evaluation = "Round plate electrode"
        size = f"D = {params['diameter_mm']} mm"
    wires = f"{str(params['wire_mode']).strip()} Wire"
    return [
        f"# Sample: {params['sample_name']} | "
        f"ACV: {params['acv']} Vrms | MTM: {params['mtm']} s | "
        f"FRS: {params['wire_mode']}-wire | "
        f"Fixed frequency: {freq_tag(freq_hz)} Hz",
        f"# Geometry: {size}, d = {params['thickness_mm']} mm, "
        f"C0 = {c0_farads:.5e} F",
        "# Last REF calibration: not recorded by PICA (Start never "
        "calibrates)",
        f"# Comment    : {params['sample_name']}",
        f"# Date       : {when.strftime('%d.%m.%Y %H:%M:%S')}",
        f"# Evaluation : {evaluation}",
        f"# Size       : {size}",
        f"# Thickness  = {params['thickness_mm']} mm",
        "# C-Spacer   = 0 pF, A-Spacer = 0 mm^2, edge compensation off",
        f"# AcV        = {params['acv']} Vrms (no DC bias)",
        f"# Frequency list : {len(freqs)} pts, {min(freqs):g} - "
        f"{max(freqs):g} Hz",
        f"# Temperature    : {params['temp_program']}",
        f"# Delay per freq : {params['delay']} s",
        f"# Analyzer       : Novocontrol Alpha-AN + ZG4 at "
        f"{params['lcr_visa']}",
        "# Reference Measurement                : Always, 3 auto "
        "capacitors max (ZREFMODE=-3)",
        "# Low capacity open calibration        : Off",
        "# Low impedance load short calibration : On (ZSLCAL=1)",
        "# Low loss reference capacitor corr.   : On (ZLLCOR=1)",
        f"# 4 Wire Front State                   : {wires}",
        "# Driven HI / LO Shield                : Off / Off (DRS=0 0)",
        f"# Integration time                     : {params['mtm']} s (MTM)",
    ]


def validate_output_settings(params):
    """Geometry and output-format checks, run before any instrument opens.
    NaN and inf are refused too: 'nan <= 0' is False, and a NaN C0 would
    silently drop every WinDETA row of the run."""
    if params["geometry_mode"] == "area":
        geom, box = params["area_mm2"], "Electrode Area (mm^2)"
    else:
        geom, box = params["diameter_mm"], "Electrode Diameter (mm)"
    if not (math.isfinite(geom) and geom > 0):
        raise ValueError(f"{box} must be a positive number (got {geom}).")
    thick = params["thickness_mm"]
    if not (math.isfinite(thick) and thick > 0):
        raise ValueError(
            f"Sample Thickness (mm) must be a positive number (got {thick}).")
    if not (params["save_pica"] or params["save_windeta"]):
        raise ValueError(
            "Tick at least one output format (PICA or WinDETA).")


# Longest settle per frequency accepted at Start. Past threading.TIMEOUT_MAX
# stop_event.wait() raises OverflowError, which the worker would take for a
# comm error and reconnect (Alpha *RST) forever.
MAX_DELAY_PER_FREQ_S = 3600.0
# Characters Windows refuses in a file name (':' would even "work": it
# writes to an NTFS alternate data stream that Explorer does not show).
INVALID_FILENAME_CHARS = '<>:"/\\|?*'


def validate_save_target(folder, sample_name, save_windeta):
    """Save folder and Sample Name checks, run before any instrument opens,
    so a missing folder or an unusable name never costs a *RST of the
    Alpha (or a STOP on the Cryocon) and never leaves half-made files."""
    if not os.path.isdir(folder):
        raise ValueError(
            f"Destination folder '{folder}' does not exist (deleted or "
            "unplugged?). Browse to it again.")
    bad = sorted({c for c in sample_name
                  if c in INVALID_FILENAME_CHARS or ord(c) < 32})
    if bad:
        raise ValueError(
            f"Sample Name: {' '.join(repr(c) for c in bad)} cannot be used "
            "in a Windows file name.")
    if sample_name != sample_name.rstrip(" ."):
        raise ValueError("Sample Name: must not end with a dot or a space.")
    if save_windeta:
        try:
            sample_name.encode("cp1252")
        except UnicodeEncodeError:
            raise ValueError(
                "Sample Name: contains a character the WinDETA file "
                "(cp1252) cannot store. Use plain letters, or untick "
                "WinDETA format.") from None


def acv_ceiling(freq_hz):
    """ZG4 AC-voltage ceiling (Vrms) at a given frequency."""
    if freq_hz <= ACV_FREQ_MID_HZ:
        return ACV_MAX_LOW_FREQ
    if freq_hz <= ACV_FREQ_BREAK_HZ:
        return ACV_MAX_MID_FREQ
    return ACV_MAX_HIGH_FREQ


def status_message(status):
    """Human-readable meaning of a ZRE? status code."""
    return STATUS_MEANINGS.get(status, f"unknown status {status}")


def parse_inttyp(response):
    """Extract the numeric interface code from an INTTYP? response.

    Format is 'INTTYP=%d1 %d2' (code, then serial); the ZG4 is code 5.
    """
    text = response.strip(" \t\r\n\x00\x10")
    if "=" in text:
        text = text.split("=", 1)[1]
    return int(text.split()[0])


def visa_error_code(exc):
    """The VISA status code carried by a pyvisa VisaIOError, else None."""
    code = getattr(exc, "error_code", None)
    return int(code) if code is not None else None


def gpib_board_of(visa_addr):
    """'GPIB0::10::INSTR' -> 0; 'GPIB::10' -> 0; None if not a GPIB address."""
    head = str(visa_addr).strip().upper().split("::", 1)[0]
    if not head.startswith("GPIB"):
        return None
    tail = head[4:]
    return int(tail) if tail.isdigit() else 0


def parse_zre(response):
    """Parse a ZRE? response into (Zs', Zs'', f_actual, status, ref).

    The analyzer answers 'ZRE=Zs' Zs'' freq status ref'. The leading
    'ZRE=' echo is stripped if present; fields are whitespace separated.

    Responses terminate on EOI (plus an EOS byte), so strip trailing
    non-whitespace terminator bytes (CR/NUL/DLE) that .strip() misses.
    """
    text = response.strip(" \t\r\n\x00\x10")
    if "=" in text:
        text = text.split("=", 1)[1]
    fields = text.replace(",", " ").split()
    # A bare 'CR' (Recalibrate) is returned when load-short correction
    # (ZSLCAL=1) is on but no load-short calibration is stored.
    if fields and fields[0].upper() == "CR":
        raise RuntimeError(
            "Instrument returned 'CR' (Recalibrate): load-short correction "
            "(ZSLCAL=1) is enabled but no load-short calibration is stored. "
            "Run a load-short calibration, or disable ZSLCAL."
        )
    if len(fields) < 5:
        raise ValueError(f"Malformed ZRE? response: {response!r}")
    zr = float(fields[0])
    zi = float(fields[1])
    f_actual = float(fields[2])
    status = int(float(fields[3]))
    ref = int(float(fields[4]))
    return zr, zi, f_actual, status, ref


def validate_alpha_parameters(frequencies, acv, mtm, wire_mode):
    """Reject anything unsafe BEFORE a single byte reaches the Alpha.

    The ZG4 AC ceiling is frequency-dependent, so the binding limit is the
    lowest ceiling over the whole frequency list. Raises ValueError.
    """
    if not frequencies:
        raise ValueError("Frequency list is empty.")
    for f in frequencies:
        if not (FREQ_HW_MIN <= f <= FREQ_HW_MAX):
            raise ValueError(
                f"Frequency {f} Hz is outside the Alpha-AN range "
                f"{FREQ_HW_MIN:g}-{FREQ_HW_MAX:g} Hz.")
    max_acv = min(acv_ceiling(f) for f in frequencies)
    if not (0.0 < acv <= max_acv):
        raise ValueError(
            f"AC voltage {acv} Vrms outside the 0 < V <= {max_acv} Vrms "
            f"safety limit (frequency-dependent ZG4 ceiling).")
    if not (MTM_MIN_S <= mtm <= MTM_MAX_S):
        raise ValueError(
            f"Integration time {mtm} s outside {MTM_MIN_S}-{MTM_MAX_S} s.")
    if wire_mode not in WIRE_MODES:
        raise ValueError(f"Wire mode must be one of {WIRE_MODES}.")


# === ALPHA RESTART CHECK (28 Dec 2026) =======================================
# Same text in every Alpha-AN program (tests/test_alphaan_restart_check.py
# compares the copies): edit all of them together.
# After power-on or *RST the generator is at ACV=0 (Alpha-A User's Manual,
# Issue 7/2019 Rev. 3.5, p. 99). A point at 0 V still ends normally and ZRE?
# calls it valid (status 2; 9 of 9 on the instrument, 28 Dec 2026), but the
# value is noise. A short power cut that gives no GPIB error is therefore only
# seen by asking ACV?. It is asked after each point, before the point is used:
# that also finds a restart during the point. Never while a point or a
# calibration runs: a query would spoil it.
ALPHA_CHECK_TIMEOUT_MS = 1000     # the answer comes within 16 ms
ALPHA_SILENT_TIMEOUT_MS = 500     # for a question that was not answered before
ALPHA_LINK_TIMEOUT_MS = 3000      # for the *IDN? that decides "lost link"
ALPHA_ACV_READABLE_V = 0.002      # ACV? has 3 decimals: less may read 0.000
ALPHA_POWER_ON_HZ = 710.0         # GFR? after power-on
ALPHA_RESTART_TRIES = 3           # per point; then it is discarded
ALPHA_FINISHED = (2, 3, 4, 5)     # ZRE? status of a point that ran to its end


class AlphaRestarted(ConnectionError):
    """The Alpha has lost its settings. Handled like a lost link: it needs the
    whole set-up again, and the point is not used."""


class AlphaNotChecked(ConnectionError):
    """The point was read, then the link failed before it could be checked."""

    def __init__(self, message, result):
        super().__init__(message)
        self.result = result


class AlphaRestartCheck:
    """Made at every set-up of the Alpha; compares it with what was set.

    A check that cannot work on an instrument must not cost a good run. A
    restart ends a running point, so when the sign was right just before MST
    and wrong after the finished point, the sign is useless. After two of
    those in a row the check says so and stays off until the next Start."""

    def __init__(self, acv_set, previous=None, run=None):
        self.acv_set = float(acv_set)
        self.small = self.acv_set < ALPHA_ACV_READABLE_V
        self.run = run
        self.freq_set = None          # of the last good point
        self.live = False             # the sign was right just before MST
        self.hz = None                # last answer to GFR?
        self.unchecked = []           # points kept without an answer
        # The same run (set up again): what was learned stays. A new Start
        # begins from zero.
        old = previous if previous is not None and previous.run is run else None
        self.proven = old.proven if old else False    # right after a point
        self.doubts = old.doubts if old else 0
        self.off = old.off if old else False
        self.told = old.told if old else False
        self.silent = old.silent if old else set()    # unanswered questions
        self.said = old.said if old else False        # and the user knows it

    def before_point(self, inst):
        """Before GFR=, and only for a voltage too small for ACV?: GFR? must
        still be the last frequency. After the next GFR= that sign is gone."""
        freq, self.freq_set, self.live = self.freq_set, None, False
        if (self.small and not self.off and freq is not None
                and self._restarted(inst, freq)):
            self.doubts = max(self.doubts, 1)
            raise AlphaRestarted("the Alpha has restarted and lost its "
                                 "settings since the last point.")

    def before_start(self, inst, freq):
        """Right before MST, until the sign has been right after a point, and
        again after it was wrong for a small voltage. Else sends nothing."""
        question = "GFR?" if self.small else "ACV?"
        if (self.off or question in self.silent
                or (self.proven and not (self.small and self.doubts))):
            return
        value = self._ask(inst, question)
        if value is None:
            return
        if self.small:
            self.hz = value
            self.live = not self._other_frequency(freq)
            if not self.live and self._doubt():
                return
        else:
            self.live = value > 0
        if not self.live:
            raise AlphaRestarted(f"the Alpha has lost its settings before the "
                                 f"point at {freq:.6g} Hz: it has restarted.")

    def after_timeout(self, inst, freq):
        """No SRQ came and MBK was answered: was it a restart?"""
        if self.off:
            return
        try:
            restarted = self._restarted(inst, freq)
        except Exception as exc:
            print(f"  No answer after the abort: {exc}")
            return
        if restarted is None:
            print(f"  The point at {freq:.6g} Hz has no result. Whether the "
                  f"Alpha has restarted is not known.")
        elif restarted:
            raise AlphaRestarted(f"the Alpha has restarted during the point "
                                 f"at {freq:.6g} Hz (its AC voltage is 0 V).")

    def after_point(self, inst, freq, result):
        """Raises unless `result` (from parse_zre) may be used."""
        if self.off or result[3] in STATUS_FATAL:
            return                    # status 6 ends the run anyway
        try:
            restarted = self._restarted(inst, freq)
        except Exception as exc:
            raise AlphaNotChecked(
                f"the Alpha stopped answering right after the point at "
                f"{freq:.6g} Hz, so a restart cannot be ruled out ({exc}).",
                result) from exc
        if restarted is None:
            self.unchecked.append(freq)
            if not self.said:
                self.said = True
                question = "ACV?" if "ACV?" in self.silent else "GFR?"
                print(f"  WARNING: {question} gives no usable answer. The "
                      f"point at {freq:.6g} Hz and the next ones are kept, "
                      f"but not checked for a restart until it answers again.")
            return
        if restarted:
            if (self.live and result[3] in ALPHA_FINISHED and self._doubt()):
                return
            if self.small:
                self.doubts = max(self.doubts, 1)
            text = (f"the Alpha has restarted (its AC voltage is 0 V): the "
                    f"point at {freq:.6g} Hz is noise and is not used.")
            if self.unchecked:
                text += (" The points just before it that could not be checked "
                         "may be noise too: "
                         + ", ".join(f"{f:.6g}" for f in self.unchecked[-5:])
                         + " Hz.")
            raise AlphaRestarted(text)
        self.proven, self.doubts, self.unchecked = True, 0, []
        self.said = False
        self.freq_set = freq

    def _doubt(self):
        """The sign was wrong where a restart is not possible. True when that
        happened twice in a row: the check is then switched off."""
        if (self.small and abs(self.hz - ALPHA_POWER_ON_HZ)
                < 0.01 * ALPHA_POWER_ON_HZ):
            return False              # the power-on value: a real restart
        self.doubts += 1
        if self.doubts > 1:
            self.off = True
            what = ("GFR? does not show the frequency that was set"
                    if self.small else
                    "ACV? reads 0 after a finished point although the voltage "
                    "was on before it")
            print(f"  WARNING: {what} (twice in a row). It cannot show a "
                  f"restart of the Alpha here. Until the next Start the points "
                  f"are used WITHOUT this check: after a power cut they can be "
                  f"noise at 0 V.")
        return self.off

    def _other_frequency(self, freq):
        return abs(self.hz - freq) > 0.01 * freq

    def _restarted(self, inst, freq):
        """True, False, or None when the answers do not tell."""
        volts = self._ask(inst, "ACV?")
        if volts is None or volts > 0 or not self.small:
            return None if volts is None else volts == 0
        if not self.told:
            self.told = True
            print(f"  NOTE: ACV={self.acv_set:g} V is too small for ACV? (it "
                  f"reads 0.000). GFR? is used to find a restart. That does "
                  f"not work before the first point and near "
                  f"{ALPHA_POWER_ON_HZ:g} Hz.")
        self.hz = self._ask(inst, "GFR?")
        return None if self.hz is None else self._other_frequency(freq)

    def _ask(self, inst, question):
        """The value the Alpha holds, or None if it answers but not with a
        value. Raises when it does not answer *IDN? either (lost link). A
        question that stays unanswered is asked only once from then on, with a
        shorter time limit: in a heating scan the cutoff waits for this."""
        quiet = question in self.silent
        session_timeout = inst.timeout
        limit = ALPHA_SILENT_TIMEOUT_MS if quiet else ALPHA_CHECK_TIMEOUT_MS
        try:
            inst.timeout = limit
            for _ in range(1 if quiet else 2):
                try:
                    reply = inst.query(question).strip(" \t\r\n\x00\x10")
                    head, _, text = reply.partition("=")
                    if (head + "?" == question
                            and (head != "ACV" or text[-4:-3] == ".")):
                        value = float(text)
                        if 0 <= value < float("inf"):
                            self.silent.discard(question)
                            if quiet:
                                print(f"  {question} is answered again.")
                            return value
                    problem = f"answered {reply!r}"
                except Exception as exc:
                    problem = f"failed: {exc}"
                if not quiet:
                    print(f"  {question} {problem}")
                # A late answer must not pass for the next one. An empty
                # buffer answers at once with a bare CR.
                try:
                    for _ in range(3):
                        if not inst.read().strip(" \t\r\n\x00\x10"):
                            break
                except Exception:
                    # A slow Alpha is not a lost one: more time for this.
                    inst.timeout = ALPHA_LINK_TIMEOUT_MS
                    try:
                        inst.query("*IDN?")      # raises on a lost link
                    except UnicodeError:
                        pass                     # damaged, but it answers
                    inst.timeout = limit
            self.silent.add(question)
            return None
        finally:
            try:
                inst.timeout = session_timeout
            except Exception as exc:  # must not hide the real error
                print(f"  Warning: session timeout not restored: {exc}")
# === end of ALPHA RESTART CHECK ==============================================


class AlphaAN_Backend:
    """All GPIB traffic with the Novocontrol Alpha-AN mainframe.

    Not SCPI. Commands are Novocontrol proprietary high-level commands plus
    the IEEE-488.2 common set (*IDN?, *RST).
    """

    def __init__(self):
        self.instrument = None
        self.params = {}
        self.rm = None
        # True between MST/ZRUNCAL and the corresponding SRQ. Tells the
        # shutdown path whether an MBK abort is actually needed.
        self._task_may_be_running = False
        # The GUI's stop_event while a worker connects/initialises: the
        # *RST rejoin and connect retry waits end early when it is set.
        self.stop_event = None
        # True from the moment *RST is written until the rejoin *IDN? is
        # answered. A Stop during that wait leaves it True, and the shutdown
        # path then sends the Alpha nothing (see close_instrument).
        self._alpha_rebooting = False
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"VISA init failed: {e}")

    # --- connection ---------------------------------------------------

    def connect(self, visa_addr, allow_ifc=False):
        """Open the session and confirm we are talking to an Alpha with ZG4.

        allow_ifc defaults to False on multi-instrument buses so IFC is never
        asserted unexpectedly while Cryo-con shares the GPIB bus.
        """
        if not self.rm:
            raise ConnectionError("VISA Resource Manager unavailable.")

        inst = self.rm.open_resource(visa_addr)
        inst.timeout = 60000  # 60 s; a long MTM at low frequency is slow
        # The Alpha-AN terminates responses with EOI (plus an EOS byte) and
        # accepts commands on EOI only - it does NOT use a newline terminator.
        inst.read_termination = ""
        inst.write_termination = ""
        inst.send_end = True
        self.instrument = inst
        is_alpha = False

        try:
            try:
                idn = self._query_idn_until_answered(
                    CONNECT_READY_TIMEOUT_S, "while connecting").strip()
            except Exception as exc:
                if visa_error_code(exc) != VI_ERROR_NCIC:
                    raise
                board = gpib_board_of(visa_addr)
                # INTENDED (user rule, 23 Dec 2026): do not take the bus back automatically.
                # Interface Clear resets the GPIB interface of EVERY instrument on the bus
                # and could cut off a Lake Shore in the middle of a run. If WinDETA or
                # WinALPHA holds the bus, this error is the right outcome: close that
                # program and connect again.
                if not allow_ifc:
                    raise ConnectionError(
                        f"GPIB board {board} is not Controller-In-Charge "
                        f"(VI_ERROR_NCIC); Interface Clear (IFC) suppressed "
                        f"(allow_ifc=False) to protect other instruments on "
                        f"the shared GPIB bus. Close WinALPHA / WinDETA and "
                        f"retry.") from exc
                print(f"  GPIB board {board} is not Controller-In-Charge "
                      f"(another GPIB program such as WinALPHA may have "
                      f"taken the bus). Reclaiming it with Interface "
                      f"Clear...")
                self.send_interface_clear(board, allow_ifc=True)
                try:
                    idn = self._query_idn_until_answered(
                        CONNECT_READY_TIMEOUT_S, "while connecting").strip()
                except Exception as exc2:
                    if visa_error_code(exc2) == VI_ERROR_NCIC:
                        raise ConnectionError(
                            f"GPIB board {board} is still not "
                            f"Controller-In-Charge after Interface Clear. "
                            f"Close WinALPHA / WinDETA and any other GPIB "
                            f"program, then try again.") from exc2
                    raise
            # This session's *IDN? was answered: the Alpha is not rebooting.
            self._alpha_rebooting = False
            # A wrong address must not get the Alpha shutdown sequence
            # (ACV=0, ZCONSPL=0, *RST) sent to another instrument.
            if not any(k in idn.upper() for k in ("ALPHA", "NOVOCONTROL")):
                raise ConnectionError(
                    f"{visa_addr} answered {idn!r}, which is not a "
                    f"Novocontrol Alpha. Check the address.")
            is_alpha = True
            # INTTYP? returns 'INTTYP=<code> <serial>'; the ZG4 is code 5,
            # NOT the literal string "ZG4".
            code = parse_inttyp(inst.query("INTTYP?"))
            if code != ZG4_INTERFACE_CODE:
                raise ConnectionError(
                    f"Expected a ZG4 sample interface (INTTYP code "
                    f"{ZG4_INTERFACE_CODE}), got code {code}. Refusing to "
                    f"continue."
                )
            # Serial-poll once to clear any stale status left on the bus, so
            # the first wait_for_srq cannot latch onto a leftover event.
            inst.read_stb()
        except Exception:
            # Never leave a half-open session behind on a failed handshake.
            if is_alpha:
                self.close_instrument()
            else:
                try:
                    inst.close()
                except Exception:
                    pass
                self.instrument = None
            raise

        print(f"  Connected: {idn} | ZG4 interface code {code}")
        return idn, code

    def send_interface_clear(self, board, allow_ifc=False):
        """Assert IFC on a GPIB board and make it Controller-In-Charge.

        Suppressed by default (allow_ifc=False) on multi-instrument buses.
        """
        if not allow_ifc:
            raise ConnectionError(
                f"Interface Clear (IFC) on GPIB{board} is suppressed "
                f"(allow_ifc=False) to protect other instruments on the "
                f"shared GPIB bus.")
        if board is None:
            raise ConnectionError(
                "Interface Clear needs a GPIB address (GPIBn::...).")
        intfc = self.rm.open_resource(f"GPIB{board}::INTFC")
        try:
            intfc.send_ifc()
        finally:
            intfc.close()
        print(f"  Interface Clear sent on GPIB{board}.")

    # --- command acknowledgment ---------------------------------------

    def _exec(self, cmd):
        """Send one executable command and consume its acknowledgment.

        Every Novocontrol set command (ACV=, MTM=, GFR=, FRS=, ...) writes
        'OK' (or an error code) into the result buffer, and that response
        MUST be read - unread acks desynchronize every later query, e.g.
        ZRE? would return a stale 'OK' instead of data. MST is
        written directly, never through here (see CMD_ERROR_MEANINGS).
        """
        resp = self.instrument.query(cmd).strip(" \t\r\n\x00\x10")
        if resp != "OK":
            meaning = CMD_ERROR_MEANINGS.get(resp, "unrecognized response")
            raise RuntimeError(
                f"Command {cmd!r} failed: instrument answered {resp!r} "
                f"({meaning})."
            )

    def _query_idn_until_answered(self, timeout_s, situation):
        """*IDN?, repeated while the Alpha is away reinitializing.

        While the Alpha reinitializes after *RST it is not a listener. Through
        NI-488.2 every write then fails at once with VI_ERROR_NLISTENERS,
        which put nothing on the bus. Through 64-bit Keysight VISA the write
        hangs until the session timeout instead (VI_ERROR_TMO). Both are
        retried: each try runs on a short timeout, a timed-out try is
        followed by a device clear (after *RST; while
        connecting only once the instrument has said it is the Alpha), and
        the session timeout is restored afterwards. Any other error is
        raised at once.
        Returns the *IDN? answer.
        """
        inst = self.instrument
        start = time.monotonic()
        clear_due = False
        session_timeout = inst.timeout
        inst.timeout = RESET_POLL_TIMEOUT_MS
        try:
            while True:
                try:
                    idn = inst.query("*IDN?")
                    if clear_due and any(k in idn.upper() for k in
                                         ("ALPHA", "NOVOCONTROL")):
                        # It is the Alpha: drop what the timed-out tries
                        # left behind and ask once more.
                        clear_due = False
                        try:
                            inst.clear()
                        except Exception as clear_exc:
                            print(f"  Device clear failed: {clear_exc}")
                        idn = inst.query("*IDN?")
                    # The Alpha ends its ID text with a NUL (lab, 23 Oct and 28 Dec 2026);
                    # Python 3.10 cannot write that to a CSV file.
                    return idn.strip(" \t\r\n\x00\x10")
                except Exception as exc:
                    code = visa_error_code(exc)
                    if code not in (VI_ERROR_NLISTENERS, VI_ERROR_TMO):
                        raise
                    elapsed = time.monotonic() - start
                    kind = ("no listener" if code == VI_ERROR_NLISTENERS
                            else "timeout")
                    print(f"  Waiting for the Alpha {situation}: "
                          f"{elapsed:.1f} s, {kind}.")
                    if code == VI_ERROR_TMO and not getattr(
                            self, "_alpha_rebooting", False):
                        # Connecting: not known to be the Alpha yet, so no
                        # device clear until it has identified itself.
                        clear_due = True
                    elif code == VI_ERROR_TMO:
                        try:
                            inst.clear()
                        except Exception as clear_exc:
                            print(f"  Device clear failed: {clear_exc}")
                    if elapsed >= timeout_s:
                        raise ConnectionError(
                            f"The Alpha did not rejoin the GPIB bus within "
                            f"{timeout_s:.0f} s {situation}. Last error: "
                            f"{exc}") from exc
                self._pause(RESET_RETRY_INTERVAL_S)
        finally:
            try:
                inst.timeout = session_timeout
            except Exception as exc:     # must not hide the real error
                print(f"  Warning: session timeout not restored: {exc}")

    def _pause(self, seconds):
        """Stop-aware sleep for the connect and *RST waits.

        Without a stop_event it is a plain time.sleep. With one it waits on
        the event, which returns the moment Stop sets it, and then raises
        StopRequested so connect / initialise unwind at once. Never used on
        the shutdown path (close_instrument must finish after a Stop).
        """
        event = getattr(self, 'stop_event', None)
        if event is None:
            time.sleep(seconds)
        elif event.wait(seconds):
            raise StopRequested("Stop pressed while waiting for the Alpha.")

    def _reset_and_set_impedance_mode(self,
                                      timeout_s=RESET_READY_TIMEOUT_S):
        """*RST, wait until the Alpha answers again, then MODE=IMP.

        *RST leaves no Novocontrol ack. The first *IDN? goes out after
        RESET_SETTLE_S and is repeated until it is answered - the same
        handshake JUMP uses after *RST (github.com/JMoVS/JUMP,
        MeasurementHardware.py, ALPHA.initialize_instrument), including its
        extra 1 s settle before MODE=IMP.
        """
        inst = self.instrument
        # Set before the write: from here until the rejoin *IDN? is
        # answered the Alpha may be off the bus, and a Stop that ends the
        # wait below (StopRequested) leaves the flag set on purpose.
        self._alpha_rebooting = True
        try:
            inst.write("*RST")
        except Exception:
            self._alpha_rebooting = False   # the *RST never went out
            raise
        start = time.monotonic()
        self._pause(RESET_SETTLE_S)
        self._query_idn_until_answered(timeout_s, "after *RST")
        self._alpha_rebooting = False
        print(f"  *RST complete; Alpha answering after "
              f"{time.monotonic() - start:.1f} s.")
        self._pause(1.0)
        self._exec("MODE=IMP")

    def _exec_tolerant(self, cmd):
        """_exec for shutdown paths: never raises, reports success."""
        try:
            resp = self.instrument.query(cmd).strip(" \t\r\n\x00\x10")
        except Exception as e:
            print(f"  Warning: {cmd} failed during shutdown: {e}")
            return False
        if resp != "OK":
            print(f"  Warning: {cmd} answered {resp!r} during shutdown.")
            return False
        return True

    # --- SRQ ------------------------------------------------------------

    def _wait_for_srq(self, timeout_s, context):
        """Block until the analyzer asserts SRQ, then clear the request.

        When self.stop_event is set, slices the wait so Stop responds
        promptly instead of hanging for the full low-frequency timeout.
        """
        inst = self.instrument
        stop = getattr(self, "stop_event", None)
        try:
            if stop is None:
                inst.wait_for_srq(int(timeout_s * 1000))
            else:
                self._wait_for_srq_sliced(timeout_s, stop)
        except StopRequested:
            state = self.abort_and_diagnose()
            print(f"  Stop during {context}: aborted (MBK). "
                  f"ZTSTAT? reports: {state}.")
            raise
        except Exception as exc:
            state = self.abort_and_diagnose()
            raise TimeoutError(
                f"No SRQ within {timeout_s:.0f} s during {context}. "
                f"Aborted (MBK). ZTSTAT? reports: {state}. "
                f"Underlying: {exc}"
            )

        self._task_may_be_running = False
        stb = inst.read_stb()
        if not stb & 0x01:
            print(f"  WARNING: SRQ during {context} with STB=0x{stb:02X} "
                  f"(bit 0 not set).")
        return stb

    def _wait_for_srq_sliced(self, timeout_s, stop, slice_s=1.0):
        """Wait for SRQ in short slices, checking stop between them."""
        inst = self.instrument
        left = float(timeout_s)
        while True:
            if stop.is_set():
                raise StopRequested("Stop pressed during SRQ wait.")
            if left <= 0:
                raise TimeoutError("no SRQ")
            step = min(slice_s, left)
            try:
                inst.wait_for_srq(max(1, int(step * 1000)))
                return
            except Exception as exc:
                if not (isinstance(exc, TimeoutError)
                        or visa_error_code(exc) == VI_ERROR_TMO):
                    raise
            left -= step

    def abort_and_diagnose(self):
        """Abort any running task, then read the task state ONCE.

        ZTSTAT? is a post-fault diagnostic only. Calling it here is safe
        because MBK has already stopped the measurement.
        """
        state = "unavailable"
        try:
            # MBK is an executable command: read its ack like any other,
            # but tolerate a non-OK answer - we are already in a fault path.
            resp = self.instrument.query("MBK").strip(" \t\r\n\x00\x10")
            self._task_may_be_running = False
            if resp != "OK":
                state = f"MBK answered {resp!r}; "
        except Exception as e:
            return f"MBK failed: {e}"
        try:
            state = self.instrument.query("ZTSTAT?").strip(" \t\r\n\x00\x10")
        except Exception as e:
            state = f"ZTSTAT? failed: {e}"
        return state

    # --- measurement setup ----------------------------------------------

    def initialize_instrument(self, p):
        """Reset, confirm the interface, then apply measurement settings.

        *RST does NOT delete stored calibration data. Test interfaces are
        auto-identified on connection and the mainframe reloads that
        interface's latest cal set from internal memory, which is why no
        recalibration is needed after a reset or an interface swap. So a
        sweep here runs on the previous REF calibration, by design.
        """
        print("\n--- [Backend] Initializing Novocontrol Alpha-AN ---")
        self.params = p


        inst = self.instrument
        if inst is None:
            raise ConnectionError("Instrument is not connected.")

        self._reset_and_set_impedance_mode()

        code = parse_inttyp(inst.query("INTTYP?"))
        if code != ZG4_INTERFACE_CODE:
            raise ConnectionError(f"ZG4 not present (INTTYP code {code}).")

        # Settings AFTER any calibration: a calibration task may change
        # MTM, ZTDEL, ACV, DCE, IAC and IRG. ZREFMODE/ZLLCOR/ZSLCAL already
        # hold these values after *RST; we write them anyway - defensive
        # against a non-default state, and it documents intent at the call
        # site. Each _exec consumes the command's 'OK' ack, which also
        # fully synchronizes the bus (no settle sleeps needed).
        #
        # ZREFMODE (verified against the manual): negative = auto reference
        # mode, magnitude = max number of internal reference capacitors
        # combined. -3 = auto, up to 3 caps = the mes_def's "Reference
        # Measurement: Always, 3 auto capacitors max".
        self._exec("ZREFMODE=-3")
        self._exec("ZLLCOR=1")      # low-loss correction on
        self._exec("ZSLCAL=1")      # apply stored load-short cal data
        # "Low capacity open calibration: Off" (mes_def): RESOLVED - there
        # is no analyzer command for it. Open calibration is a host-software
        # correction (WinDETA measures Z_open and computes
        # 1/Zs = 1/Zmes - 1/Zopen itself). This program does not implement
        # it, so the mes_def's "Off" is matched by construction.
        self._exec(f"FRS={p['wire_mode']}")
        self._exec("DRS=0 0")       # driven shields off

        self._exec(f"ACV={p['acv']:.6g}")
        self._exec(f"MTM={p['mtm']:.6g}")
        self._restart_check = AlphaRestartCheck(
            p['acv'], self._restart_check, p)

        # DCV / DCE are NEVER sent: this module does not use DC bias.

        print(f"  Configured: ACV={p['acv']} Vrms, MTM={p['mtm']} s, "
              f"FRS={p['wire_mode']}-wire")

    # --- per-point -------------------------------------------------------

    _restart_check = None           # made by initialize_instrument()

    def measure_point(self, freq, timeout_s=None):
        """Set frequency, trigger one point, wait for SRQ, read the result.

        Returns (Zs', Zs'', f_actual, status, ref). The caller must use
        f_actual - not the requested frequency - for the conversion.
        """
        inst = self.instrument
        if inst is None:
            raise ConnectionError("Instrument is not connected.")
        if timeout_s is None:
            timeout_s = point_timeout_s(freq, self.params.get('mtm', 0.0))

        check = self._restart_check
        if check is not None:
            check.before_point(inst)
        self._exec(f"GFR={freq:.6e}")
        if check is not None:
            check.before_start(inst, freq)
        # Clear any stale status immediately before triggering, so a fast
        # point cannot let wait_for_srq latch onto a leftover completion.
        inst.read_stb()
        self._task_may_be_running = True
        # MST: the answer is not read (see CMD_ERROR_MEANINGS). Completion
        # is signalled by SRQ and the result is fetched with ZRE?
        # (Alpha-A manual, p. 88).
        inst.write("MST")
        try:
            self._wait_for_srq(timeout_s, f"measurement at {freq:.6g} Hz")
        except TimeoutError:
            # After a restart during the point no SRQ ever comes.
            if check is not None and not self._task_may_be_running:
                check.after_timeout(inst, freq)
            raise

        # ZRE? also clears status bit 0.
        result = parse_zre(inst.query("ZRE?"))
        if check is not None:
            check.after_point(inst, freq, result)
        return result

    # --- shutdown --------------------------------------------------------

    def safe_state(self):
        """Drive the generator to a safe state. Never raises.

        Safe for any error handler to call. MBK first (a task may be
        mid-flight), then park the AC generator (ACV=0) and disconnect the
        current input to high impedance (ZCONSPL=0) - the manual's defined
        safe idle state. *RST would also park the generator, but it is
        attempted separately in close_instrument so a failing *RST cannot
        prevent the ACV=0 that actually matters.
        """
        inst = self.instrument
        if inst is None:
            return
        if getattr(self, "_alpha_rebooting", False):
            # Still rebooting after *RST: a write would hang until the
            # session timeout. A fresh *RST leaves the generator off.
            return
        if self._task_may_be_running:
            if self._exec_tolerant("MBK"):
                self._task_may_be_running = False
        for cmd in ("ACV=0", "ZCONSPL=0"):
            self._exec_tolerant(cmd)

    def release_for_reconnect(self):
        """Park the generator and drop the session, WITHOUT *RST. Never
        raises.

        For the reconnect path only: a *RST here takes the Alpha off the
        bus for seconds, so the connect() 0.2 s later failed with 'no
        listeners' and every reconnect needed a second backoff round.
        initialize_instrument() does the *RST with the proper rejoin wait.
        """
        if not self.instrument:
            return
        try:
            self.safe_state()
        except Exception as e:
            print(f"  Warning during reconnect cleanup: {e}")
        try:
            self.instrument.close()
        except Exception as e:
            print(f"  Warning closing VISA session: {e}")
        finally:
            self.instrument = None

    def close_instrument(self):
        """Safe-state, reset, release the session. Never leaves output live."""
        print("--- [Backend] Closing Alpha-AN connection. ---")
        if not self.instrument:
            return
        if getattr(self, "_alpha_rebooting", False):
            # Stop pressed during the *RST rejoin wait (StopRequested left
            # the flag set). The Alpha may not be a listener yet, and
            # through 64-bit Keysight VISA every write would hang until the
            # 60 s session timeout on the Tk thread. Send nothing: a fresh
            # *RST leaves the generator off (ACV=0, DCE=0), and DC bias
            # cannot be on - this module never sends DCV/DCE, and the run
            # applies ACV only after initialise completes. Just release
            # the session.
            print("  Alpha still resetting after *RST - closing the session "
                  "without shutdown commands (a fresh *RST leaves the "
                  "generator off)")
            try:
                self.instrument.close()
                print("  Alpha-AN connection closed.")
            except Exception as e:
                print(f"  Warning closing VISA session: {e}")
            finally:
                self.instrument = None
                self._task_may_be_running = False
            return
        try:
            self.safe_state()
            try:
                # *RST parks the generator (ACV=0, DCE=0) and preserves the
                # stored calibration tables.
                self.instrument.write("*RST")
                time.sleep(0.2)
            except Exception as e:
                print(f"  Warning: *RST failed ({e}); escalating to RSTH.")
                try:
                    self.instrument.write("RSTH")
                    time.sleep(0.5)
                except Exception as e2:
                    print(f"  Warning: RSTH also failed: {e2}")
        except Exception as e:
            print(f"  Warning during shutdown: {e}")
        finally:
            try:
                self.instrument.close()
                print("  Alpha-AN connection closed.")
            except Exception as e:
                print(f"  Warning closing VISA session: {e}")
            finally:
                self.instrument = None


# ===============================================================================
# BACKEND: COMBINED  (Appendix A.1 — per-point temperature binding)
#                  +  PASSIVE init + hardcoded 400 K safety kill switch
# ===============================================================================

class AlphaFatalStatusError(RuntimeError):
    """A ZRE? status in STATUS_FATAL (6: signal source disconnected).

    Its own type so the worker can tell a hardware fault, which must stop
    the run, from a comm glitch, which the retry-forever loop cures.
    """


# Wait before the second reading that must confirm one at/above 400 K
KILL_CONFIRM_WAIT_S = 0.3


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


class Combined_Backend:
    """Manages the Cryocon Model 34 (read-only) and the Novocontrol
    Alpha-AN."""

    # HARDCODED SAFETY KILL SWITCH — do not expose in UI
    SAFETY_KILL_TEMP_K = 400.0
    kill_heater_confirmed = None

    def __init__(self, log=None):
        self.cryocon = None
        self.lcr = AlphaAN_Backend()
        self.params = {}
        self.log = log if callable(log) else (lambda msg: print(msg))
        self.stop_event = None
        self.kill_heater_confirmed = None

    def _check_stop(self):
        """Raise StopRequested once Stop is pressed during initialise."""
        event = getattr(self, 'stop_event', None)
        if event is not None and event.is_set():
            raise StopRequested(
                "Stop pressed while connecting; nothing was started.")

    def initialize_instruments(self, parameters, reconnecting=False,
                               stop_event=None):
        """Open and set up both instruments. Runs on the worker thread.

        reconnecting=True (the worker's mid-run reconnect) never sends
        the Start-time STOP: by then something else may have re-engaged
        CONTROL on purpose, and nobody is watching.

        stop_event (the GUI's) is checked between steps and handed to the
        Alpha backend so its *RST / connect waits end early: a Stop here
        raises StopRequested. Nothing in here starts a measurement, and
        the Cryocon is only read (plus the opt-in Start-time STOP)."""
        self.params = parameters
        if not reconnecting:
            self.kill_heater_confirmed = None
        self.stop_event = stop_event
        self.lcr.stop_event = stop_event
        print("\n--- [Backend] Initializing Instruments (PASSIVE mode) ---")
        # Every Alpha setting is checked before a byte reaches either bus.
        # AlphaAN_Backend.initialize_instrument expects keys:
        #   acv, mtm, wire_mode (lcr_visa is opened by connect)
        validate_alpha_parameters(
            parameters['frequencies'], parameters['acv'],
            parameters['mtm'], parameters['wire_mode'])
        self._check_stop()
        self.cryocon = Cryocon34_Backend(
            parameters['cryocon_visa'],
            channel=parameters['channel'],
            log=self.log)
        self._check_stop()

        # NOTE: no reset_and_clear(), no setup_heater(), no setup_ramp(),
        # no set_setpoint() - and no *RST at all (a Cryocon *RST is a ~15 s
        # hardware reset). The base's 'RANGE 1,0 at Start' becomes STOP
        # here, and only when the box is ticked (OFF by default).
        self.cryocon.verify_channel(reconnecting=reconnecting)
        self._check_stop()
        if parameters.get('stop_loops', False) and not reconnecting:
            # STOP => all control loops disengaged, heaters off
            # (Cryocon 34 manual). Fully passive from here on.
            self.cryocon.stop_control_loops()
            link = getattr(self.cryocon, 'link', None)
            if link is not None and callable(getattr(link, 'query', None)):
                opc = str(link.query('*OPC?')).strip()
                if opc == '1':
                    print("  Cryocon control loops disengaged (STOP, *OPC?=1). Fully passive.")
                else:
                    print(f"  WARNING: Cryocon STOP *OPC? returned {opc!r} (expected '1').")
            else:
                print("  Cryocon control loops disengaged (STOP). Fully passive.")
        elif reconnecting:
            print("  Reconnect: Cryocon control loops left as they are "
                  "(STOP is sent only at Start).")
        else:
            print("  Cryocon control loops left UNTOUCHED per user request.")

        self._check_stop()
        self.lcr.connect(parameters['lcr_visa'])
        self._check_stop()
        self.lcr.initialize_instrument(parameters)
        self._check_stop()

    def check_safety_kill(self, temperature_k):
        """Hardcoded kill switch: disengage the control loops (STOP) at or
        above 400 K. Always fires, regardless of the Start-time STOP
        checkbox - the Cryocon equivalent of the base forcing RANGE 1,0.
        Three attempts, as in the base; a failure is logged, never raised,
        so the worker still stops the run and the data stays on disk.
        """
        if math.isfinite(temperature_k) and temperature_k >= self.SAFETY_KILL_TEMP_K:
            killed = False
            for attempt in range(3):
                try:
                    self.cryocon.stop_control_loops()
                    link = getattr(self.cryocon, 'link', None)
                    if link is not None and callable(getattr(link, 'query', None)):
                        opc = ''
                        for _poll in range(3):
                            opc = str(link.query('*OPC?')).strip()
                            if opc == '1':
                                killed = True
                                break
                            time.sleep(0.2)
                        if killed:
                            break
                        print(f"Kill attempt {attempt+1} unconfirmed: "
                              f"*OPC? returned {opc!r} (expected '1').")
                        time.sleep(0.5)
                        continue
                    killed = True
                    break
                except Exception as e:
                    print(f"Kill attempt {attempt+1} failed: {e}")
                    time.sleep(0.5)
            self.kill_heater_confirmed = killed
            if killed:
                print(f"!!! SAFETY KILL: T={temperature_k:.3f} K. "
                      "Cryocon STOP sent (loops disengaged, heaters off).")
            else:
                print(f"!!! CRITICAL: SAFETY KILL UNCONFIRMED at "
                      f"T={temperature_k:.3f} K — Cryocon STOP FAILED! "
                      "TURN OFF HEATER MANUALLY! !!!")
            return True
        return False

    def measure_frequency_sweep(self, frequencies, delay, stop_event=None):
        """
        Appendix A.1 — CRITICAL:
        Reads the Cryocon temperature INSIDE the frequency loop so every
        single data point is bound to the exact temperature at which it
        was measured.  No cycle-average temperature is computed.

        Each point is (T, f_requested, Zs', Zs'', status, f_actual). The
        requested frequency keys the per-frequency file; f_actual (what
        the Alpha's generator really produced) is used for the conversion.
        A fatal ZRE? status raises AlphaFatalStatusError, which the worker
        lets through to the run-stopping handler instead of reconnecting.
        """
        htr = self.cryocon.get_heater_output()
        points = []
        false_high = []       # (rejected K, second K), for the console
        todo, restarts = list(frequencies), {}
        try:
            for n, f in enumerate(todo, start=1):
                if stop_event is not None and stop_event.is_set():
                    break                     # abort mid-sweep, cleanly
                # Optional settle per point, BEFORE the T read so the
                # reading belongs to the point measured right after it.
                if delay > 0:
                    if stop_event is not None:
                        if stop_event.wait(delay):
                            break         # Stop during the settle: no point
                    else:
                        time.sleep(delay)
                # NaN on a sensor fault: the point keeps its LCR data.
                # T for THIS point
                first = self.cryocon.read_temperature_tolerant()
                temp = recheck_high_reading(
                    first, self.cryocon.read_temperature_tolerant)
                if temp < first:
                    false_high.append((first, temp))
                if temp >= self.SAFETY_KILL_TEMP_K:
                    self.check_safety_kill(temp)
                    points.append(
                        (temp, f, float('nan'), float('nan'), -1, f))
                    break
                try:
                    try:
                        R, X, f_act, status, _ref = self.lcr.measure_point(f)
                    except AlphaRestarted as exc:
                        # The session still works: all settings are sent on
                        # it, then the point is measured again with a new T.
                        print(f"  WARNING: {exc} All settings are sent again.")
                        self.lcr.initialize_instrument(self.params)
                        restarts[f] = restarts.get(f, 0) + 1
                        if restarts[f] < ALPHA_RESTART_TRIES:
                            todo.insert(n, f)
                            continue
                        R, X, f_act, status = float('nan'), float('nan'), f, 0
                except StopRequested:
                    break
                if status in STATUS_FATAL:
                    raise AlphaFatalStatusError(
                        f"Alpha-AN status {status} at {f:.6g} Hz: "
                        f"{status_message(status)}. Sweep aborted.")
                points.append((temp, f, R, X, status, f_act))
        except Exception as exc:
            # Points already measured in this sweep are real data: hand
            # them to the worker with the error so they are still saved
            # (status 6, a refused command or a comm drop mid-sweep would
            # otherwise discard the whole sweep).
            if points or false_high:
                exc.partial_cycle = {'heater': htr, 'points': points,
                                     'false_high': false_high,
                                     'wall_time': datetime.now()}
            raise
        return {'heater': htr, 'points': points,
                'false_high': false_high,
                'wall_time': datetime.now()}

    def reconnect(self):
        """Close both sessions and re-initialize from the stored params.
        Used by the worker's retry-forever loop after a comm failure;
        re-init runs the Alpha backend's connect() (*IDN?, INTTYP? = ZG4,
        one IFC if the board lost CIC) and initialize_instrument() (*RST,
        wait to rejoin, MODE=IMP, ZREFMODE/ZLLCOR/ZSLCAL, FRS, DRS, ACV,
        MTM), so the full Alpha configuration is restored even after an
        instrument power-cycle. The old Alpha session is only parked (MBK
        if a point was in flight, ACV=0, ZCONSPL=0) and released - no *RST
        here, because that takes the Alpha off the bus and the connect()
        right after it failed with 'no listeners'; initialize_instrument()
        does the *RST and waits for the rejoin. The Cryocon session is
        closed as before."""
        try:
            try:
                self.lcr.release_for_reconnect()
            finally:
                if self.cryocon:
                    self.cryocon.close()
        except Exception as e:
            print(f"  Pre-reconnect cleanup warning: {e}")
        # The run's stop_event stays in force, so a Stop during the
        # reconnect's *RST rejoin ends it early as well.
        self.initialize_instruments(
            self.params, reconnecting=True,
            stop_event=getattr(self, 'stop_event', None))

    def close_instruments(self):
        print("\n--- [Backend] Closing all instrument connections. ---")
        try:
            if self.cryocon:
                if getattr(self, 'kill_heater_confirmed', None) is False:
                    try:
                        self.cryocon.stop_control_loops()
                        link = getattr(self.cryocon, 'link', None)
                        if link is not None and callable(getattr(link, 'query', None)):
                            opc = str(link.query('*OPC?')).strip()
                            if opc != '1':
                                raise RuntimeError(
                                    f"Unexpected *OPC? reply after STOP: {opc!r} (expected '1')")
                        self.kill_heater_confirmed = True
                        print("  Close-time retry: Cryocon STOP sent "
                              "(loops disengaged, heaters off).")
                    except Exception as e:
                        print(f"  CRITICAL: Close-time Cryocon STOP retry "
                              f"failed ({e}) — STOP CRYO-CON MANUALLY!")
                self.cryocon.close()
        finally:
            self.lcr.close_instrument()


# ===============================================================================
# FRONT END (GUI)
# ===============================================================================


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


class Integrated_CT_GUI:
    """
    Main GUI application for Temperature-Dependent Dielectric Measurement.
    Combines Cryocon Model 34 temperature sensing with Alpha-AN
    multi-frequency impedance measurement.  The Cryocon is a PASSIVE temperature
    sensor; the heater is never ramped or setpoint-driven from this GUI.
    A hardcoded 400 K safety kill switch always sends STOP (loops
    disengaged, heaters off - the Cryocon's RANGE 1,0).
    Built for unattended multi-day runs: comm errors auto-reconnect
    forever, every data row is fsync'd to disk immediately, and heating/
    cooling direction is never assumed — whatever temperature profile is
    thrown at it is recorded as-is.
    """

    # Was "1.4", the same string the Lakeshore base shows, so the
    # title bar could not tell the two siblings apart on screen.
    # 1.8-CC34: heater read-back candidates carry their own prefix, and
    #           HEATER:OUTPWR? leads - it is the one the lab unit
    #           answers. See CRYOCON_HEATER_QUERIES.
    # 1.0-CC34: Alpha-AN port of the E4980A 1.8-CC34 module.
    PROGRAM_VERSION = "1.0-CC34"   # Cryo-con 34 sibling, Alpha-AN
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

    # Resolved wherever the file happens to live; '' when the package is
    # not reachable, which the header code treats as "draw the placeholder".
    LOGO_FILE_PATH = pica_asset("LOGO", "UGC_DAE_CSR_NBG.png")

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

    lbl_status = None   # status banner, made by create_input_frame
    FONT_SIZE_BASE  = 11
    FONT_BASE       = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SUB_LABEL  = ('Segoe UI', FONT_SIZE_BASE - 2)
    FONT_TITLE      = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_CONSOLE    = ('Consolas', 10)

    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    # ------------------------------------------------------------------
    def __init__(self, root):
        self.root = root
        # log() writes to Tk widgets only on this thread (see log()).
        self._tk_thread = threading.current_thread()
        self.root.title(
            "Alpha-AN & Cryocon 34: Dielectric vs. Temperature (Passive T-Monitor) - 64-bit (VISA)")
        self.root.geometry("1600x980")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 880)

        # --- State flags ---
        self.is_running = False
        # No stabilization in a passive run: True only while the worker
        # connects/initialises, so Stop and window-close work then too.
        self.is_stabilizing = False
        self._stopping = False          # re-entrancy guard for stop
        self._close_after_stop = False  # destroy window once worker exits
        self.start_time = None
        self._last_draw_time = 0.0
        self._redraw_interval = 1.0    # seconds; 1 Hz is ample at 1-2 K/min

        # --- Backend ---
        self.backend = Combined_Backend(log=self.log)
        atexit.register(self.backend.close_instruments)

        # --- File / frequency state ---
        self.file_location_path = ""
        self.frequencies = []
        self.freq_filepaths = {}      # PICA format, {freq: path}
        self.windeta_filepaths = {}   # WinDETA format, {freq: path}
        self.c0_farads = None
        self.t_log_path = None
        self.plot_freq = None

        # Rows that failed to reach disk (network share / disk hiccup);
        # retried every cycle so measured data is never silently dropped.
        self._row_keeper = RowKeeper(self.log)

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
        # Set by the Tk thread once the output files exist after CONNECTED;
        # the worker waits for it before the first sweep.
        self._files_ready = threading.Event()
        # A connect/initialise failure, shown in a dialog once the stop
        # it triggers has finished (the user is at Start for it).
        self._startup_error = None

        # --- Build the GUI ---
        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        # Terminal output (print, warnings, tracebacks) also goes to the console.
        install_terminal_log(self)

    # ==================================================================
    # STYLES
    # ==================================================================
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        # Plain tk Labels default to the system grey; match the panel.
        # (A Label that passes its own bg keeps it.)
        self.root.option_add("*Label.background", self.CLR_BG_DARK)
        self.root.option_add("*Label.foreground", self.CLR_FG_LIGHT)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TCheckbutton', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TRadiobutton', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('Graph.TRadiobutton', background=self.CLR_GRAPH_BG,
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

        # Mouse wheel scrolls the parameter panel while the pointer is over
        # it; text boxes (console, frequency list) keep their own wheel.
        def _wheel(e):
            if isinstance(e.widget, tk.Text):
                return
            if scrollable_frame.winfo_reqheight() > canvas.winfo_height():
                canvas.yview_scroll(int(-e.delta / 120), "units")
        canvas.bind("<Enter>",
                    lambda e: canvas.bind_all("<MouseWheel>", _wheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        for _cls in ('TCombobox', 'TSpinbox'):
            for _seq in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                self.root.unbind_class(_cls, _seq)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.create_info_frame(scrollable_frame).pack(
            fill='x', padx=10, pady=5)
        self.create_input_frame(scrollable_frame).pack(
            fill='x', padx=10, pady=5)
        # A wheel over a dropdown must never change its choice (Tk's
        # Combobox steps through its values on the wheel); scroll the
        # panel instead and stop the Combobox's own binding.
        for box in (self.wire_combobox, self.channel_cb, self.plot_freq_cb,
                    self.cryocon_cb, self.lcr_cb):
            box.bind("<MouseWheel>", lambda e: (_wheel(e), "break")[1])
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
              text="Alpha-AN & Cryocon 34: Dielectric vs. Temperature (Passive T-Monitor)"
                   "   [64-bit edition, VISA]",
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
            command=lambda: launch_visa_scanner(needed=('Novocontrol Alpha-AN', 'Cryocon 34'), measurement_active=_is_visa_measurement_active(self)), width=3)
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
            "Instruments: Cryocon Model 34 (read-only), Novocontrol "
            "Alpha-AN + ZG4\n"
            "Function: MODE=IMP (Zs', Zs''), multi-frequency scan per T "
            "point\n"
            "Safety: hardcoded 400 K kill switch (Cryocon STOP)")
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

        # --- AC Voltage | Integration Time ---
        # No DC bias field: this module never sends DCV/DCE.
        Label(frame, text="AC Voltage (Vrms):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="Integration Time (s):").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.entries["AC Bias"] = Entry(frame, font=self.FONT_BASE)
        self.entries["AC Bias"].insert(0, "1.0")
        self.entries["AC Bias"].grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        # MTM: 0.5 s matches the lab's WinDETA definition ("Maximum of
        # 0.500 Seconds or 1 Periods"); the Alpha never integrates less
        # than one period.
        self.entries["MTM"] = Entry(frame, font=self.FONT_BASE)
        self.entries["MTM"].insert(0, "0.5")
        self.entries["MTM"].grid(
            row=r, column=1, padx=(5, 10), pady=(0, 10), sticky='ew')
        r += 1

        # --- Delay | Wire Mode ---
        Label(frame, text="Delay per Freq (s):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="ZG4 Wire Mode:").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.entries["Delay"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Delay"].insert(0, "0")
        self.entries["Delay"].grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        self.wire_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=list(WIRE_MODES))
        self.wire_combobox.set("2")
        self.wire_combobox.grid(
            row=r, column=1, padx=(5, 10), pady=(0, 10), sticky='ew')
        r += 1

        # --- Geometry: Area (mm^2) or Diameter (mm), as WinDETA ---
        # Each mode keeps its own value, so flipping the toggle never turns
        # an area into a diameter: defaults D = 1 mm, A = 1 mm^2, d = 1 mm.
        self.geom_mode_var = tk.StringVar(value="area")
        self._geom_values = {"area": "1.0", "diameter": "1.0"}
        geom_radio_frame = tk.Frame(frame, bg=self.CLR_BG_DARK)
        geom_radio_frame.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=pady_val, sticky='w')
        Label(geom_radio_frame, text="Geometry input:").pack(side='left')
        self.geom_radios = []
        for text, value in (("Area (mm²)", "area"),
                            ("Diameter (mm)", "diameter")):
            radio = ttk.Radiobutton(
                geom_radio_frame, text=text, value=value,
                variable=self.geom_mode_var,
                command=self._on_geom_mode_change)
            radio.pack(side='left', padx=(10, 0))
            self.geom_radios.append(radio)
        r += 1
        self.lbl_geom = Label(frame, text="Electrode Area (mm²):")
        self.lbl_geom.grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="Sample Thickness (mm):").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.entries["Geometry"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Geometry"].insert(0, "1.0")
        self.entries["Geometry"].grid(
            row=r, column=0, padx=(10, 5), pady=(0, 5), sticky='ew')
        self.entries["Thickness"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Thickness"].insert(0, "1.0")
        self.entries["Thickness"].grid(
            row=r, column=1, padx=(5, 10), pady=(0, 5), sticky='ew')
        r += 1
        # Live C0 readout, recomputed as the geometry is typed.
        self.lbl_c0 = Label(frame, text="C0 = --")
        self.lbl_c0.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=(0, 10), sticky='w')
        for key in ("Geometry", "Thickness"):
            self.entries[key].bind("<KeyRelease>", self._update_c0_label)
        self._update_c0_label()
        r += 1

        # --- Cryocon sensor channel --------------------------------------
        # New in the Cryocon version (the base's "Set Range to Zero" box
        # became the STOP checkbox below): which of the four inputs the
        # sample sensor is on, since INPUT? reports in that channel's own units.
        Label(frame, text="Cryocon Sensor Channel:").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.channel_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=CRYOCON_INPUT_CHANNELS, width=6)
        self.channel_cb.set(CRYOCON_INPUT_CHANNELS[0])
        self.channel_cb.grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='w')
        r += 1

        # --- Passive control-loop disengage (the base's "Set Range to
        #     Zero"; RANGE 1,0 -> STOP). OFF by default here: the Cryocon
        #     may be driving the cryostat for another program. ---
        self.var_stop_loops = tk.BooleanVar(value=False)   # OFF by default
        self.stop_loops_check = ttk.Checkbutton(
            frame,
            text="Disengage Cryocon control loops at Start (STOP; heaters OFF)",
            variable=self.var_stop_loops)
        self.stop_loops_check.grid(
            row=r, column=0, columnspan=2, padx=padx_val, pady=2,
            sticky='w')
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

        # --- Cryocon VISA | Alpha-AN VISA ---
        Label(frame, text="Cryocon 34 VISA:").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="Alpha-AN VISA:").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.cryocon_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.cryocon_cb.grid(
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

        # --- Output formats. Both on by default; at least one required ---
        self.fmt_pica_var = tk.BooleanVar(value=True)
        self.fmt_windeta_var = tk.BooleanVar(value=True)
        fmt_frame = tk.Frame(frame, bg=self.CLR_BG_DARK)
        fmt_frame.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=(4, 0), sticky='w')
        Label(fmt_frame, text="Save as:").pack(side='left')
        self.fmt_checks = []
        for text, var in (("PICA format (.dat)", self.fmt_pica_var),
                          ("WinDETA format (.txt)", self.fmt_windeta_var)):
            check = ttk.Checkbutton(fmt_frame, text=text, variable=var)
            check.pack(side='left', padx=(10, 0))
            self.fmt_checks.append(check)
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
        r += 1

        # Status banner: how the last run ended stays visible after an
        # unattended run (the console is trimmed and keeps scrolling).
        self.lbl_status = ttk.Label(
            frame, text="IDLE", font=("Segoe UI", 12, "bold"),
            foreground=self.CLR_FG_LIGHT)
        self.lbl_status.grid(row=r, column=0, columnspan=2, pady=(0, 8))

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
                            style='Graph.TRadiobutton',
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
            try:
                f = float(tok)
            except ValueError:
                raise ValueError(
                    f"Frequencies: '{tok}' is not a number.") from None
            if not (FREQ_HW_MIN <= f <= FREQ_HW_MAX):
                raise ValueError(
                    f"Frequency {f} Hz outside the Alpha-AN range "
                    f"({FREQ_HW_MIN:g} Hz - {FREQ_HW_MAX:g} Hz).")
            freqs.append(f)
        if not freqs:
            raise ValueError("Frequency list is empty.")
        return sorted(set(freqs))

    # ==================================================================
    # LOGGING
    # ==================================================================
    def log(self, message):
        # Combined_Backend gets this method as its log, and connect /
        # initialise run on the worker (Cryocon 'connected', channel check,
        # STOP, link retries). Tk widgets must only be touched from the Tk
        # thread, so a call from any other thread is handed to the data
        # pump as a LOG: message and written by _process_data_queue (or
        # _drain_queue_at_stop) on the Tk thread.
        tk_thread = getattr(self, '_tk_thread', None) or threading.main_thread()
        if threading.current_thread() is not tk_thread:
            self.data_queue.put(f"LOG:{message}")
            return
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

    def _set_status(self, text, color=None):
        """Status banner (IDLE / RUNNING / STOPPED / ERROR / SAFETY KILL).
        Repainted at once, so it also shows while Start is connecting."""
        if self.lbl_status is None:
            return
        self.lbl_status.config(text=text,
                               foreground=color or self.CLR_ACCENT_RED)
        try:
            self.lbl_status.update_idletasks()
        except tk.TclError:
            pass

    def _entry_float(self, key, name):
        """Finite float from an entry, or a ValueError that names the box."""
        text = self.entries[key].get().strip()
        try:
            value = float(text)
        except ValueError:
            raise ValueError(f"{name}: '{text}' is not a number.") from None
        if not math.isfinite(value):
            raise ValueError(f"{name}: '{text}' is not a finite number.")
        return value

    def _set_inputs_enabled(self, enabled):
        """Lock every parameter widget during a run so the screen always
        shows what is being recorded; unlock afterwards. The live-plot
        controls (plot frequency, thinning, Y scale) stay usable."""
        state = 'normal' if enabled else 'disabled'
        for entry in self.entries.values():
            entry.config(state=state)
        self.freq_text.config(state=state)
        for widget in (self.geom_radios + self.fmt_checks
                       + [self.stop_loops_check, self.file_button]):
            widget.config(state=state)
        for box in (self.wire_combobox, self.channel_cb,
                    self.cryocon_cb, self.lcr_cb):
            box.config(state='readonly' if enabled else 'disabled')

    # ==================================================================
    # START / STOP
    # ==================================================================
    def start_measurement(self):
        t = self.measurement_thread
        if t is not None and t.is_alive():
            self.log("Previous run is still finishing; wait for it before "
                     "starting again.")
            return
        # A worker that outlived Stop's queue drain may have left a partial
        # CYCLE or an exception behind. It belongs to the previous run: a
        # fresh queue keeps it out of this run's files and error handling.
        self.data_queue = queue.Queue()
        self._set_status("Starting...", self.CLR_FG_LIGHT)
        locked = False
        try:
            # --- Parse frequencies ---
            self.frequencies = self._parse_frequencies()

            # --- Gather parameters ---
            params = {
                'sample_name':   self.entries["Sample Name"].get(),
                'channel':       self.channel_cb.get(),
                'stop_loops':    self.var_stop_loops.get(),
                'acv':           self._entry_float(
                                      "AC Bias", "AC Voltage (Vrms)"),
                'mtm':           self._entry_float(
                                      "MTM", "Integration Time (s)"),
                'delay':         self._entry_float(
                                      "Delay", "Delay per Freq (s)"),
                'wire_mode':     self.wire_combobox.get(),
                'frequencies':   list(self.frequencies),
                'cryocon_visa':  self._extract_visa(
                                      self.cryocon_cb.get()),
                'lcr_visa':      self._extract_visa(
                                      self.lcr_cb.get()),
                'geometry_mode': self.geom_mode_var.get(),
                'thickness_mm':  self._entry_float(
                                      "Thickness", "Sample Thickness (mm)"),
                'save_pica':     self.fmt_pica_var.get(),
                'save_windeta':  self.fmt_windeta_var.get(),
            }
            geom_value = self._entry_float(
                "Geometry", "Electrode Area (mm^2)"
                if params['geometry_mode'] == "area"
                else "Electrode Diameter (mm)")
            if params['geometry_mode'] == "area":
                params['area_mm2'] = geom_value
            else:
                params['diameter_mm'] = geom_value
            params['temp_program'] = (
                f"Passive, read only: Cryocon 34 input {params['channel']} "
                f"at {params['cryocon_visa']} logged while an external "
                f"program drives T; control loops "
                + ("disengaged at Start (STOP, heaters off)"
                   if params['stop_loops'] else
                   "left untouched (PICA never controls T)"))

            # --- Validation ---
            if not all([params['sample_name'],
                        params['cryocon_visa'],
                        params['channel'],
                        params['lcr_visa']]) or not self.file_location_path:
                raise ValueError(
                    "Sample Name, both VISA addresses, and a destination "
                    "folder are required.")

            if not (0.0 <= params['delay'] <= MAX_DELAY_PER_FREQ_S):
                raise ValueError(
                    "Delay per Freq (s) must be between 0 and "
                    f"{MAX_DELAY_PER_FREQ_S:.0f} s.")
            validate_output_settings(params)
            validate_save_target(self.file_location_path,
                                 params['sample_name'],
                                 params['save_windeta'])
            self.c0_farads = c0_from_params(params)

            # --- Reset plot state (Tk only, before anything is locked) ---
            self.data_storage['time'] = []
            self.data_storage['temperature'] = []
            self.data_storage['cp'] = {
                f: {'T': [], 'v': []} for f in self.frequencies}
            self.data_storage['g'] = {
                f: {'T': [], 'v': []} for f in self.frequencies}
            # Rows the last run could not write: one more try (said in the log).
            self._finish_rows()
            self._decade_ylims.clear()  # fresh dataset re-snaps decades

            for line in (self.line_main, self.line_sub1, self.line_sub2):
                line.set_data([], [])
            self.canvas.draw_idle()

            # --- Reset state ---
            # Connect and initialise run on the worker (the Alpha *RST
            # rejoin alone can take ~75 s): the window stays live and Stop
            # works. is_stabilizing covers the connect phase for Stop /
            # close; _on_connected switches to is_running.
            self._run_params = params
            self._startup_error = None
            self.is_stabilizing, self.is_running = True, False
            self.stop_event.clear()
            self._files_ready.clear()
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            self.scan_button.config(state='disabled')
            self._set_inputs_enabled(False)
            locked = True
            self._set_status("CONNECTING... (Stop is available)",
                             self.CLR_FG_LIGHT)
            self.log("Connecting to the instruments...")

            # --- Launch worker thread ---
            self.measurement_thread = threading.Thread(
                target=self._run_worker, args=(params,), daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)

        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            self._set_status("Start failed - see console")
            self.is_stabilizing = self.is_running = False
            if locked:   # failed after the run state was set up
                self._set_inputs_enabled(True)
                self.start_button.config(state='normal')
                self.scan_button.config(state='normal')
                self.stop_button.config(state='disabled')
            # No worker is alive here (checked above), so closing from the
            # Tk thread is safe. Connect/initialise failures arrive later
            # through CONNECT_FAILED; this only guards Start's own steps.
            try:
                self.backend.close_instruments()
            except Exception as close_err:
                self.log(f"WARNING: error closing instruments: {close_err}")
            messagebox.showerror(
                "Initialization Error",
                f"Could not start measurement.\n{e}")

    # ------------------------------------------------------------------
    def _on_geom_mode_change(self):
        """Relabel the geometry entry when the Diameter/Area toggle flips,
        parking the old mode's value and restoring the new mode's."""
        new_mode = self.geom_mode_var.get()
        old_mode = "diameter" if new_mode == "area" else "area"
        entry = self.entries["Geometry"]
        self._geom_values[old_mode] = entry.get()
        entry.delete(0, "end")
        entry.insert(0, self._geom_values[new_mode])
        if new_mode == "area":
            self.lbl_geom.config(text="Electrode Area (mm²):")
        else:
            self.lbl_geom.config(text="Electrode Diameter (mm):")
        self._update_c0_label()

    def _update_c0_label(self, _event=None):
        try:
            g = float(self.entries["Geometry"].get())
            t = float(self.entries["Thickness"].get())
            if self.geom_mode_var.get() == "area":
                c0 = compute_c0_from_area(g, t)
            else:
                c0 = compute_c0(g, t)
            self.lbl_c0.config(text=f"C0 = {c0:.5e} F")
        except (ValueError, ZeroDivisionError):
            self.lbl_c0.config(text="C0 = -- (check geometry)")

    # ------------------------------------------------------------------
    def _extract_visa(self, combo_val):
        """Strips the '  ->  IDN' suffix added by the identity-aware scan."""
        if "  ->  " in combo_val:
            return combo_val.split("  ->  ")[0].strip()
        return combo_val.strip()

    # ------------------------------------------------------------------
    def _create_per_frequency_files(self, params):
        """
        Appendix A.2 / A.3:
        One file per frequency and ticked format, header pre-written:
        <sample>-<f>Hz_pica_format.dat (ASCII '#' metadata rows, then
        DATA_HEADER) and <sample>-<f>Hz_windeta_format.txt (the WinDETA
        Tscan layout, cp1252, CRLF). An unticked format gets no files.
        If any target file already exists, appends a timestamp to the
        sample name to avoid silently overwriting previous data.
        """
        def paths_for(sample_name, suffix, wanted):
            if not wanted:
                return {}
            return {
                f: os.path.join(self.file_location_path,
                                f"{sample_name}-{freq_tag(f)}Hz{suffix}")
                for f in self.frequencies
            }

        def t_log_for(sample_name):
            return os.path.join(self.file_location_path,
                                f"{sample_name}_T-log.txt")

        sample_name = params['sample_name']
        pica = paths_for(sample_name, "_pica_format.dat",
                         params['save_pica'])
        windeta = paths_for(sample_name, "_windeta_format.txt",
                            params['save_windeta'])
        # The T-log counts too: it is opened with 'w', and a run with the
        # same name but other frequencies/formats would truncate it.
        if any(os.path.exists(p)
               for p in list(pica.values()) + list(windeta.values())
               + [t_log_for(sample_name)]):
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            sample_name = f"{sample_name}_{ts}"
            pica = paths_for(sample_name, "_pica_format.dat",
                             params['save_pica'])
            windeta = paths_for(sample_name, "_windeta_format.txt",
                                params['save_windeta'])
            self.log(f"Existing files detected. Using unique sample "
                     f"tag: {sample_name}")

        now = datetime.now()
        self.freq_filepaths = pica
        self.windeta_filepaths = windeta
        for f, path in self.freq_filepaths.items():
            with open(path, 'w', encoding='utf-8') as fh:
                for line in dat_metadata_lines(params, self.c0_farads, f,
                                               now):
                    fh.write(line + "\n")
                fh.write(self.DATA_HEADER + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        # newline="\r\n" and cp1252: WinDETA exports are CRLF and ANSI
        # (the deg C sign is byte 0xB0), on any OS.
        for f, path in self.windeta_filepaths.items():
            with open(path, 'w', encoding='cp1252', newline='\r\n') as fh:
                for line in windeta_tscan_header_lines(params, f, now):
                    fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())

        # Timestamped temperature log (separate file so the legacy
        # 19-column per-frequency format stays untouched).
        self.t_log_path = t_log_for(sample_name)
        # Name the heater query that this controller actually answered
        # at Start (probe_heater_command), so the file says what was
        # read rather than what the program hoped to read.
        htr_query = getattr(self.backend.cryocon, 'heater_query', None)
        htr_note = (f"Heater_pct is {htr_query}"
                    if htr_query else
                    "no heater read-back on this controller, "
                    "Heater_pct is NaN")
        with open(self.t_log_path, 'w', encoding='utf-8') as fh:
            fh.write("# Cryocon Model 34, input channel "
                     f"{self.backend.params.get('channel', '?')}, read only; "
                     f"{htr_note}; "
                     # One row per sweep, while the per-frequency files
                     # carry the T read before each of their own points.
                     "Temperature_K is the reading taken before the last "
                     "frequency of each sweep\n")
            fh.write("DateTime\tElapsed_s\tTemperature_K\tHeater_pct\n")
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
        vals = [f"{freq_tag(f)} Hz" for f in self.frequencies]
        self.plot_freq_cb.config(state='readonly')
        self.plot_freq_cb['values'] = vals
        default_index = 0
        self.plot_freq_cb.current(default_index)
        self.plot_freq = self.frequencies[default_index]
        self.log(
            f"Default live-plot frequency: {freq_tag(self.plot_freq)} Hz "
            f"(lowest of {len(self.frequencies)}).")

    # ------------------------------------------------------------------
    def _on_plot_freq_change(self, event=None):
        """
        Appendix A.4:
        Main-thread-only redraw.  Never touches the worker thread or the
        instruments, so switching frequency cannot cause measurement lag,
        errors, or a hang.
        """
        idx = self.plot_freq_cb.current()
        if idx < 0:
            return
        self.plot_freq = self.frequencies[idx]
        self._decade_ylims.clear()  # new frequency re-snaps decades
        self.ax_main.set_title(
            f"Cp vs. T @ {freq_tag(self.plot_freq)} Hz", fontweight='bold')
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
            self._set_status("STOPPING...", self.CLR_FG_LIGHT)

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

    def _finalize_stop(self, from_user):
        self._set_keep_awake(False)  # allow system sleep again
        self.start_button.config(state='normal')
        self.scan_button.config(state='normal')
        self._set_inputs_enabled(True)
        try:
            self.backend.close_instruments()
        except Exception as e:
            self.log(f"WARNING: error closing instruments: {e}")
        # Points the worker measured after the pump stopped (Stop pressed
        # mid-sweep) are still in the queue: save them before going idle.
        self._drain_queue_at_stop()
        self._stopping = False

        if self._close_after_stop:
            # The stop may have timed out with the worker still inside a
            # reconnect: wait (bounded) for it to leave its VISA I/O and
            # close what it reopened before the process goes.
            self._destroy_when_worker_gone()
            return

        # Connect/initialise failed: the user is at Start for that, so the
        # old Start dialog is kept - shown here, on the Tk thread, after
        # the sessions are closed and the inputs unlocked.
        startup_error = getattr(self, '_startup_error', None)
        if startup_error is not None:
            self._startup_error = None
            messagebox.showerror(
                "Initialization Error",
                f"Could not start measurement.\n{startup_error}")
            return

        if from_user:
            # An unattended ending (ERROR / SAFETY KILL) keeps its banner.
            self._set_status("STOPPED", self.CLR_FG_LIGHT)
            self.log("Measurement stopped and instruments disconnected.")
            messagebox.showinfo(
                "Info", "Measurement stopped and instruments disconnected.")

    # ==================================================================
    # WORKER THREAD  (Passive monitoring — no stabilization, no ramp,
    #                 no direction assumption; comm errors retry forever)
    # ==================================================================
    def _run_worker(self, params):
        """Worker thread target: connect + initialise, then the run.

        Only this thread touches the VISA sessions while it is alive.
        Connect/initialise happen here so the Tk thread never blocks on
        them (the Alpha *RST rejoin alone can take ~75 s). Queue messages:
          'CONNECTED'                 -> Tk creates the files, then sets
                                         _files_ready
          ('CONNECT_FAILED', exc)     -> Tk ends the run with ERROR
        A Stop during this phase returns before any sweep; the normal stop
        path then closes whatever was opened.
        """
        try:
            self.backend.initialize_instruments(
                params, stop_event=self.stop_event)
        except Exception as e:
            if isinstance(e, StopRequested) or self.stop_event.is_set():
                self.data_queue.put(
                    "LOG:Stopped while connecting; no measurement was "
                    "started.")
                return
            e.pica_traceback = traceback.format_exc()
            self.data_queue.put(('CONNECT_FAILED', e))
            return
        self.data_queue.put('CONNECTED')
        # No sweep (no ACV on the sample) until the Tk thread has the files.
        while not self._files_ready.is_set():
            if self.stop_event.wait(0.1):
                return
        self._measurement_worker()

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
                except RuntimeError as e:
                    # The Alpha refused (non-OK ack, 'CR' = no load-short
                    # cal stored) or reported a hardware fault (status 6,
                    # AlphaFatalStatusError). A reconnect cannot fix any of
                    # them: end the run via the no-dialog error path.
                    self._queue_partial_cycle(e)
                    raise
                except Exception as e:
                    # Comm glitch (GPIB/VISA/instrument power blip):
                    # never give up — log, back off, reconnect, resume.
                    self._queue_partial_cycle(e)
                    comm_failures += 1
                    self.data_queue.put(
                        f"LOG:COMM ERROR (failure #{comm_failures}): "
                        f"{traceback.format_exc(limit=3)}")
                    if not self._reconnect_with_backoff(comm_failures):
                        break   # stop requested during backoff
                    continue

                elapsed = time.time() - self.start_time
                self._report_false_high(cycle)

                if cycle['points']:
                    self.data_queue.put(('CYCLE', cycle, elapsed))
                else:
                    break   # stop_event aborted the sweep pre-first-point

                # Hardcoded 400 K kill switch (checks max T in cycle).
                # NaN points are sensor faults, not measurements, and are
                # left out: a NaN reaching max() would hide a real 400 K.
                real_temps = [pt[0] for pt in cycle['points']
                              if pt[0] == pt[0]]
                if real_temps and self.backend.check_safety_kill(
                        max(real_temps)):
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

    def _queue_partial_cycle(self, exc):
        """Worker-thread helper: queue the points a sweep measured before
        it raised, so they are written and plotted like a full sweep."""
        cycle = getattr(exc, 'partial_cycle', None)
        if not cycle:
            return
        self._report_false_high(cycle)
        if not cycle['points']:
            return
        self.data_queue.put(
            f"LOG:Sweep interrupted after {len(cycle['points'])} point(s); "
            "saving the points already measured.")
        self.data_queue.put(
            ('CYCLE', cycle, time.time() - self.start_time))

    def _kill_check_while_reconnecting(self):
        """Worker-thread helper: keep the 400 K kill switch alive through
        a long Alpha outage. Reads T (query only) whenever the Cryocon
        session is open; True (and 'KILL' queued) if the kill fired."""
        cryo = getattr(self.backend, 'cryocon', None)
        link = getattr(cryo, 'link', None)
        if link is None or not link.is_connected:
            return False
        try:
            first = cryo.read_temperature_tolerant()
        except Exception:
            return False          # the reconnect below deals with the bus
        temp = recheck_high_reading(first, cryo.read_temperature_tolerant)
        if temp < first:
            self._report_false_high({'false_high': [(first, temp)]})
        if temp == temp and self.backend.check_safety_kill(temp):
            self.data_queue.put("KILL")
            return True
        return False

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
            if self._kill_check_while_reconnecting():
                return False
            try:
                self.backend.reconnect()
            except RuntimeError:
                # The Alpha refused a setting (non-OK ack, 'CR') or reported
                # a fatal status: retrying cannot fix it, so end the run.
                raise
            except Exception as e:
                attempt += 1
                self.data_queue.put(f"LOG:Reconnect failed: {e}")
                continue
            if self.stop_event.is_set() or not self.is_running:
                # Stop came while reconnect() was still running (it can take
                # longer than the stop deadline), so the main thread may
                # already have closed everything. Close the fresh sessions
                # here so none is left live.
                try:
                    self.backend.close_instruments()
                except Exception as e:
                    self.data_queue.put(
                        f"LOG:WARNING: error closing instruments: {e}")
                return False
            self.data_queue.put(
                "LOG:Reconnected. Resuming measurement.")
            return True
        return False

    # ==================================================================
    # QUEUE PROCESSING (main thread)
    # ==================================================================
    def _drain_queue_at_stop(self):
        """Main thread, at stop: the pump stops re-scheduling as soon as
        the run flags drop, so a sweep the worker cut short at Stop (or
        queued just before an error) would sit unread and be lost. Write
        those points to disk now (same fsync'd path as every cycle), then
        retry any rows still buffered from a disk hiccup. A late kill or
        error is only logged: the stop is already in progress."""
        while True:
            try:
                data = self.data_queue.get_nowait()
            except queue.Empty:
                break
            try:
                if isinstance(data, str) and data.startswith("LOG:"):
                    self._handle_log_message(data[4:])
                elif isinstance(data, str) and data == "KILL":
                    self.log("!!! 400 K SAFETY KILL fired as the run "
                             "stopped. Cryocon STOP sent. !!!")
                elif isinstance(data, tuple) and data[0] == 'ERROR':
                    _, exc, tb_text = data
                    self.log(f"RUNTIME ERROR (after stop): {exc}\n"
                             f"WORKER TRACEBACK:\n{tb_text}")
                elif isinstance(data, Exception):
                    self.log(f"RUNTIME ERROR (after stop): {data!r}")
                elif isinstance(data, tuple) and data[0] == 'CONNECT_FAILED':
                    tb = getattr(data[1], 'pica_traceback', repr(data[1]))
                    self.log(f"ERROR during startup (after stop): {tb}")
                elif isinstance(data, tuple) and data[0] == 'CYCLE':
                    _, cycle, elapsed = data
                    self._process_cycle(cycle, elapsed)
            except Exception:
                self.log("GUI ERROR while saving the last sweep: "
                         f"{traceback.format_exc()}")
        self._finish_rows()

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
                    elif isinstance(data, str) and data == "CONNECTED":
                        try:
                            self._on_connected()
                        except Exception as exc:
                            # No files, no run: end it through the error
                            # path (the worker is waiting on _files_ready).
                            self.log("WORKER TRACEBACK:\n"
                                     f"{traceback.format_exc()}")
                            terminal = exc
                    elif (isinstance(data, tuple)
                          and data[0] == 'CONNECT_FAILED'):
                        # The stop it starts drops the run flags, so the
                        # finally below does not re-schedule the pump.
                        self._handle_connect_failure(data[1])
                        return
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
        # Log non-zero status warnings
        for (temp, f, R, X, status, f_act) in cycle['points']:
            if status not in (STATUS_RESULT_VALID, -1):
                self.log(
                    f"WARNING: f={freq_tag(f)} Hz status={status} "
                    f"({status_message(status)}) "
                    f"at T={temp:.3f} K. Point discarded.")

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
    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _write_or_buffer(self, path, row_str, windeta=False):
        """Append one row and fsync it. A file another program holds open
        (Excel) keeps only its own rows waiting, in order; every other file
        is still written. A WinDETA file is cp1252 with CRLF line ends."""
        if windeta:
            self._keeper().append(path, row_str, eol='\r\n',
                                  encoding='cp1252')
        else:
            self._keeper().append(path, row_str)

    def _finish_rows(self):
        """At stop: a file that is still locked gets its last rows in a
        second file (_RESCUED_) next to it. Rows that cannot be written there
        either (disk full, share or USB stick gone) stay in memory and are
        tried again at the next Start and Stop and when the window closes.
        Returns True when nothing is left in memory."""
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
        if keeper.waiting:
            self.log(f"WARNING: the last rows of {len(keeper.waiting)} "
                     "file(s) are still in memory (disk full or folder not "
                     "reachable?). Free or reconnect it: they are tried "
                     "again at the next Start and when this window closes.")
        return not keeper.waiting

    def _close_window(self):
        """Close now, after one more try to save rows still in memory."""
        if not self._finish_rows() and not messagebox.askyesno(
                "Rows not saved",
                "Some measured rows could not be written yet (see the "
                "console). They are lost if you close now.\n\nClose anyway?",
                icon="warning", default="no"):
            return
        self.root.destroy()

    def _save_cycle_to_files(self, cycle):
        for (temp, f, R, X, status, f_act) in cycle['points']:
            # Not a valid result: discard, as Frequency_Scan_AlphaAN does
            # (-1 is the safety-kill NaN row, which is kept).
            if status not in (STATUS_RESULT_VALID, -1):
                continue
            try:
                calc = self.calculate_impedance_parameters(f_act, R, X)
            except Exception as calc_err:
                self.log(f"Calc error at {freq_tag(f)} Hz: {calc_err}. "
                         f"Writing NaNs.")
                calc = [float('nan')] * 18

            # Every value — including temperature — formatted as %.6E
            row_vals = [temp] + calc
            row_str = "\t".join("{:.6E}".format(v) for v in row_vals)
            if f in self.freq_filepaths:
                self._write_or_buffer(self.freq_filepaths[f], row_str + "\n")

            # WinDETA file: T (deg C), eps' ... phi. The safety-kill NaN
            # row is PICA-only - WinFIT cannot read 'nan'. Same durable
            # write / buffer-and-retry path as the PICA row.
            if f in self.windeta_filepaths:
                eps1, eps2 = calculate_eps(f_act, R, X, self.c0_farads)
                tan_d, phi_deg = loss_phase_cp_g(R, X, f_act)[:2]
                vals = (temp, eps1, eps2, tan_d, phi_deg)
                if all(math.isfinite(v) for v in vals):
                    self._write_or_buffer(self.windeta_filepaths[f],
                                          windeta_tscan_row(*vals) + "\n",
                                          windeta=True)

    def _append_t_log(self, cycle, elapsed):
        """One row per sweep: wall-clock, elapsed s, T, heater %."""
        if not self.t_log_path:
            return
        wall = cycle.get('wall_time') or datetime.now()
        last_temp = cycle['points'][-1][0]
        row = (f"{wall.strftime('%Y-%m-%d %H:%M:%S')}\t{elapsed:.1f}\t"
               f"{last_temp:.4f}\t{cycle['heater']:.2f}\n")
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
        for (temp, f, R, X, status, f_act) in cycle['points']:
            if status not in (STATUS_RESULT_VALID, -1):
                continue
            try:
                calc = self.calculate_impedance_parameters(f_act, R, X)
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
                single decade band. Any finite value <= 0 (negative Cp
                or G) forces linear, since log would hide those points. Data only accumulates during a
                sweep, so the span is monotone and auto cannot flicker
                back from log to linear mid-sweep.
        Falls back to linear whenever there is no positive finite data.
        Returns True when a log scale was applied."""
        mode = self.y_scale_var.get()
        pos = [v for v in values if isinstance(v, (int, float))
               and math.isfinite(v) and v > 0]
        use_log = bool(pos) and mode != 'linear'
        if use_log and mode == 'auto':
            if any(isinstance(v, (int, float)) and math.isfinite(v)
                   and v <= 0 for v in values):
                use_log = False
            else:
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
            else:
                # One temperature so far (first sweep, or T held still):
                # centre on it, or the last run's x-range would hide it.
                self.ax_main.set_xlim(xlo - 1.0, xhi + 1.0)

    # ==================================================================
    # EVENT HANDLERS
    # ==================================================================
    def _handle_kill_event(self):
        # UNATTENDED POLICY: no modal dialog — runs execute overnight
        # with nobody at the PC. Loud console log + beeps only; the run
        # is already stopped and every row is fsync'd on disk.
        kill_t = self.backend.SAFETY_KILL_TEMP_K
        confirmed = getattr(self.backend, 'kill_heater_confirmed', None)
        if confirmed is False:
            self.log(f"!!! CRITICAL: SAFETY KILL UNCONFIRMED ({kill_t:.0f} K) "
                     "— STOP CRYO-CON MANUALLY! !!!")
        else:
            self.log(f"!!! HARDCODED SAFETY KILL ({kill_t:.0f} K) TRIGGERED — "
                     "Cryocon STOP sent, control loops disengaged !!!")
        self._update_live_plots(force=True)
        self.stop_measurement(False)
        if confirmed is False:
            self._set_status(
                f"SAFETY KILL UNCONFIRMED ({kill_t:.0f} K) - STOP CRYO-CON MANUALLY!")
            self.log(f"CRITICAL: Temperature reached {kill_t:.0f} K, but all "
                     "Cryocon STOP attempts failed. Close-time retry will be "
                     "attempted; STOP CRYO-CON MANUALLY and verify heaters "
                     "are off! Data is on disk.")
        else:
            self._set_status(f"SAFETY KILL ({kill_t:.0f} K) - see console")
            self.log(f"Temperature reached {kill_t:.0f} K. Cryocon loops "
                     "disengaged (STOP) and measurement stopped. Data is on "
                     "disk. Check the controller before re-engaging CONTROL.")
        self._beep(times=5)

    # ------------------------------------------------------------------
    def _handle_runtime_error(self, exception):
        # UNATTENDED POLICY: no modal dialog (see _handle_kill_event).
        # The worker's traceback was already logged by the queue pump
        # (it is formatted in the worker thread, where the exception is
        # live); format_exc() here would only print 'NoneType: None'.
        self.log(f"RUNTIME ERROR: {type(exception).__name__}: {exception}")
        self.stop_measurement(False)
        self._set_status("ERROR - see console")
        self.log(f"A critical error occurred: {exception}. Measurement "
                 "stopped; all written data is on disk.")
        self._beep(times=3)

    # ------------------------------------------------------------------
    def _on_connected(self):
        """Tk thread, on 'CONNECTED': the worker has both instruments set
        up. Create the output files, then let the worker start the run.
        An error here ends the run through the pump's error path."""
        if self.stop_event.is_set() or not self.is_stabilizing:
            return                       # Stop won the race: no files
        params = self._run_params
        self.log(f"Backend initialized for sample: "
                 f"{params['sample_name']}")

        # --- Appendix A.2: create one file per frequency ---
        self._create_per_frequency_files(params)
        n_files = len(self.freq_filepaths) + len(self.windeta_filepaths)
        self.log(
            f"Number of frequencies entered: {len(self.frequencies)}. "
            f"{n_files} output files created in "
            f"{self.file_location_path} (C0 = {self.c0_farads:.5e} F)")

        # --- Appendix A.4: populate plot-frequency dropdown ---
        self._populate_plot_freq_dropdown()
        self.ax_main.set_title(
            f"Cp vs. T @ {freq_tag(self.plot_freq)} Hz", fontweight='bold')
        self.canvas.draw_idle()

        # Passive: no stabilization phase, the run starts at once.
        self.is_stabilizing, self.is_running = False, True
        self._set_keep_awake(True)   # multi-day run: no system sleep
        self.log("Starting passive temperature-sensing measurement...")
        self._set_status("RUNNING", self.CLR_FG_LIGHT)
        self._files_ready.set()

    # ------------------------------------------------------------------
    def _handle_connect_failure(self, exception):
        """Tk thread, on CONNECT_FAILED: end the run cleanly. The stop
        path waits for the worker, closes what was opened, unlocks the
        inputs and re-enables Start; _finalize_stop then shows the Start
        dialog the user expects."""
        tb = getattr(exception, 'pica_traceback', repr(exception))
        self.log(f"ERROR during startup: {tb}")
        self.log(f"Could not connect/initialise the instruments: "
                 f"{exception}")
        self._set_status(f"ERROR - could not start: {exception}. "
                         "See console.")
        self._beep(times=3)
        # Last: the worker has usually exited already, so the stop (and
        # its dialog) can finish inside this call.
        self._startup_error = exception
        self.stop_measurement(False)

    # ==================================================================
    # VISA SCAN (identity-aware, for BOTH instruments)
    # ==================================================================
    def _scan_for_visa_instruments(self):
        """
        Identity-aware instrument scan, Alpha-safe. Queries *IDN? with
        EOI-only framing (the Alpha uses no newline terminator; the
        Cryocon GPIB port also frames lines with EOI and no EOS
        character), auto-selects the device reporting Novocontrol/ALPHA
        for the Alpha combobox (falling back to GPIB address
        10, the Alpha's address in WinALPHA) and the device
        reporting 'Cryocon' or 'Cryo-con' for the Cryocon combobox. A
        board left not-Controller-In-Charge by WinALPHA/WinDETA gets ONE
        Interface Clear, then the query is retried once.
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

        def _identify(res):
            with rm.open_resource(res) as dev:
                dev.timeout = 2000
                dev.read_termination = ""
                dev.write_termination = ""
                dev.send_end = True
                return dev.query("*IDN?").strip(" \t\r\n\x00\x10")

        self.log("Scanning for VISA instruments (querying *IDN?)...")
        resources = rm.list_resources()
        if not resources:
            self.log("No VISA instruments found.")
            return

        found = []
        cryocon_label = None
        alpha_label = None
        alpha_default = None
        cleared_boards = set()

        for res in resources:
            idn = "Unknown / no response"
            try:
                idn = _identify(res)
            except Exception as exc:
                board = gpib_board_of(res)
                if (visa_error_code(exc) == VI_ERROR_NCIC
                        and board is not None
                        and board not in cleared_boards):
                    cleared_boards.add(board)
                    self.log(f"  GPIB{board} is not Controller-In-Charge "
                             f"(WinALPHA/WinDETA may have taken the bus). "
                             f"Interface Clear (IFC) is suppressed on shared "
                             f"buses; close WinALPHA/WinDETA and re-scan.")
                # otherwise busy / non-SCPI / timeout - skip silently
            time.sleep(0.05)   # let the address settle before the next one

            label = f"{res}  ->  {idn}"
            found.append(label)
            self.log(f"  {label}")
            upper = idn.upper()

            # Auto-select the Cryocon
            if cryocon_label is None and is_cryocon_idn(idn):
                cryocon_label = label

            # Auto-select the Alpha-AN
            if alpha_label is None and (
                    "NOVOCONTROL" in upper or "ALPHA" in upper):
                alpha_label = label
            if (alpha_default is None and res.upper().startswith("GPIB")
                    and f"::{DEFAULT_ALPHA_PAD}::" in res):
                alpha_default = label

        self.cryocon_cb['values'] = found
        self.lcr_cb['values'] = found

        if cryocon_label:
            self.cryocon_cb.set(cryocon_label)
            self.log("Cryocon 34 auto-selected.")
        elif found:
            self.cryocon_cb.set(found[0])
            self.log("WARNING: No Cryo-con answered *IDN?; defaulted to the "
                     "first device. Start will refuse it unless it really "
                     "is a Cryo-con.")

        if alpha_label:
            self.lcr_cb.set(alpha_label)
            self.log("Alpha-AN auto-selected.")
        elif alpha_default:
            self.lcr_cb.set(alpha_default)
            self.log(f"WARNING: no instrument identified itself as an "
                     f"Alpha; selected address {DEFAULT_ALPHA_PAD}. Start "
                     f"will confirm it is an Alpha with a ZG4.")
        elif found:
            self.lcr_cb.set(found[0])
            self.log("WARNING: No Alpha-AN found; "
                     "defaulted to first device.")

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
        elif (self.measurement_thread is not None
              and self.measurement_thread.is_alive()):
            # Stop timed out with the worker still inside a reconnect: let
            # it leave its instrument I/O before the process goes away.
            if not self._close_after_stop:
                self._close_after_stop = True
                self.log("Waiting for the worker to finish before "
                         "closing...")
                self._close_when_worker_exits(
                    time.time() + self.CLOSE_WAIT_S)
        else:
            self._close_window()

    CLOSE_WAIT_S = 90.0   # > Alpha connect (15 s) + *RST rejoin (60 s)

    def _destroy_when_worker_gone(self):
        """Destroy the window only once the worker has exited (bounded by
        CLOSE_WAIT_S), closing the sessions afterwards. Same behaviour as
        Temprature_Scan_Passive_AlphaAN_GUI's helper of this name."""
        self._close_when_worker_exits(time.time() + self.CLOSE_WAIT_S)

    def _close_when_worker_exits(self, deadline):
        t = self.measurement_thread
        if t is not None and t.is_alive() and time.time() < deadline:
            self.root.after(
                200, lambda: self._close_when_worker_exits(deadline))
            return
        try:
            self.backend.close_instruments()
        except Exception as e:
            self.log(f"WARNING: error closing instruments: {e}")
        self.root.destroy()


# ===============================================================================
# MAIN ENTRY POINT
# ===============================================================================

# ===============================================================================
# TERMINAL -> PICA CONSOLE
# Backend code reports with print() (e.g. "*RST failed; escalating to RSTH",
# shutdown warnings, tracebacks). Those lines used to reach only the black
# terminal window, so the PICA console could not show them. TerminalTee
# copies every complete stdout/stderr line into a queue that the GUI drains
# into its own console as "[terminal] ..."; the terminal still gets
# everything. The same block is in every Alpha-AN GUI - keep them in step.
# ===============================================================================

TERMINAL_LOG_POLL_MS = 250
TERMINAL_LOG_MAX_LINES_PER_POLL = 200


class TerminalTee:
    """File-like stand-in for sys.stdout / sys.stderr.

    Forwards every write to the original stream (when there is one: under
    pythonw there is none) and queues each complete line for the GUI
    console. Writes from the thread that is draining the queue are not
    queued, so the console can never echo itself."""

    def __init__(self, original, line_queue):
        self.original = original
        self.line_queue = line_queue
        self.muted_thread = None
        self._buffer = ""
        self._lock = threading.Lock()

    def write(self, text):
        if self.original is not None:
            try:
                self.original.write(text)
            except Exception:
                pass
        if not text or threading.get_ident() == self.muted_thread:
            return len(text or "")
        with self._lock:
            self._buffer += text
            *lines, self._buffer = self._buffer.split("\n")
        for line in lines:
            line = line.rstrip()
            if line:
                self.line_queue.put(line)
        return len(text)

    def flush(self):
        if self.original is not None:
            try:
                self.original.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        # encoding, isatty, fileno ... come from the real stream.
        return getattr(self.original, name)


def install_terminal_log(gui):
    """Copy terminal output into gui.log() until gui.root is destroyed.

    Called once from the GUI's __init__. The queue is drained on the Tk
    thread with a stored, cancellable after() id; the original streams are
    put back when the root window goes. Returns the restore function."""
    lines = queue.Queue()
    saved = (sys.stdout, sys.stderr)
    tees = (TerminalTee(saved[0], lines), TerminalTee(saved[1], lines))
    sys.stdout, sys.stderr = tees
    state = {'after_id': None}

    def drain():
        state['after_id'] = None
        for tee in tees:
            tee.muted_thread = threading.get_ident()
        try:
            for _ in range(TERMINAL_LOG_MAX_LINES_PER_POLL):
                try:
                    line = lines.get_nowait()
                except queue.Empty:
                    break
                try:
                    gui.log(f"[terminal] {line}")
                except Exception:
                    break  # console not usable; the terminal still has it
        finally:
            for tee in tees:
                tee.muted_thread = None
        try:
            state['after_id'] = gui.root.after(TERMINAL_LOG_POLL_MS, drain)
        except Exception:
            pass  # root already destroyed

    def restore(event=None):
        if event is not None and event.widget is not gui.root:
            return  # <Destroy> also fires for every child widget
        if state['after_id'] is not None:
            try:
                gui.root.after_cancel(state['after_id'])
            except Exception:
                pass
            state['after_id'] = None
        if sys.stdout is tees[0]:
            sys.stdout = saved[0]
        if sys.stderr is tees[1]:
            sys.stderr = saved[1]

    gui.root.bind("<Destroy>", restore, add="+")
    state['after_id'] = gui.root.after(TERMINAL_LOG_POLL_MS, drain)
    return restore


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