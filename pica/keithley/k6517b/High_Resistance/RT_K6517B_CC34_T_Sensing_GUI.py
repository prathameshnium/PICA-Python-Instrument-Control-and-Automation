"""
Module: RT_K6517B_CC34_T_Sensing_GUI.py
Purpose: GUI module for RT K6517B CC34 T Sensing GUI.
Legacy tag: v1 (old file-series number; current version is PROGRAM_VERSION)

         Cryocon Model 34 equivalent of RT_K6517B_L350_T_Sensing_GUI.py.
         Measurement logic is unchanged: the Keithley 6517B sources a bias
         voltage and measures resistance while temperature is logged
         passively. Only the thermometry differs -- temperature comes from
         Cryocon input channel A instead of Lakeshore 350 input A, and the
         logged heater column is Cryocon Loop 1 output power.

         The Cryocon is treated as READ ONLY. Unlike the Lakeshore version,
         which sends *RST and forces the heater off, this module sends no
         *RST, no CONTROL/STOP and no heater, loop or configuration command,
         so whatever is driving the temperature keeps running untouched.

         v4.4, 25 Sep 2026: unattended overnight-run hardening, the v1.3
         pattern of Temprature_Scan_Passive_CC34_E4980A_GUI.py. A comm
         error no longer ends the run: it is logged, both instruments are
         re-opened -- the 6517B reset, zero-corrected and its source
         re-applied exactly as at Start, the Cryocon re-checked for Kelvin
         and its heater read-back carried over, never re-probed -- with a
         5 -> 10 -> 30 -> 60 s backoff, until they answer or Stop is
         pressed. Every data row is fsync'd (and buffered, then retried in
         order, if the disk or share hiccups); Windows is kept awake for
         the run; consecutive Cryocon queries (INPUT? then the heater read,
         every point) are held CRYOCON_MIN_GAP_S apart; and once a run has
         started nothing opens a modal dialog -- a runtime error or Stop is
         a console line, a banner and a beep.

Cryocon SCPI verified against the Cryo-con User's Guide; the command set is
common to the Model 32/32B/34 family:
  - INPUT? <ch>          -> channel temperature in that channel's display units
  - INPUT <ch>:UNITS?    -> display units (K, C, F, V or O)
  - HEATER:OUTPWR?       -> control loop 1 output power in percent
                            (this firmware addresses loops by NAME;
                             every LOOP <n>:... form times out)
  - GPIB: factory address 12, EOI framing, no EOS terminator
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
import os
import re
import time
import traceback
import ctypes  # stdlib: Windows keep-awake (SetThreadExecutionState) during a run; the call is a try/except no-op elsewhere
from collections import deque  # stdlib: in-order buffer of data rows that failed to reach disk, retried every point
from datetime import datetime
import csv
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


# A reading of 9.9e37 or more is the 6517B overflow code (manual p. 11-59:
# "An overflow reading reads as +9.9e37"; zero-check reads +9.91E37).
K6517B_OVERFLOW = 9.9e37
# PyVISA's own 2 s could run out while the meter autoranges down to pA, and here
# a missed reading means closing and setting up the 6517B again.
K6517B_TIMEOUT_MS = 10000


def is_6517b_overflow(reply):
    """True for +9.9E37, which comes as a bare number without a unit (6517B
    reference manual, p. 11-59). +9.91E37 is zero check: not an overflow."""
    try:
        return 9.895e37 < abs(float(str(reply).split(",")[0])) < 9.905e37
    except ValueError:
        return False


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
#      Handled by CRYOCON_OPEN_SETTLE_S plus the retry loop in open_cryocon_session().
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
#      25 Sep 2026), so INPUT? and the heater read went out back to back
#      on every point. open_cryocon_session() now hands back a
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

# How long to wait for a reply to a command we are not sure exists.
#
# Deliberately NOT the operating timeout above. The 10 s is there for a
# worst case on a busy bus, and the 80 ms pacing gap is there because
# back-to-back traffic once made this firmware refuse a write; neither
# has anything to do with a command the instrument has already declined
# to answer. A Cryo-con refuses by staying silent, so a probe of a
# mnemonic this unit may not have is a pure wait, and waiting ten
# seconds for it does not make the instrument any happier.
#
# 3 s is not a guess: it is what the diagnostics survey
# (pica/cryocon/Diagnostics_CC34_GUI.py) used against this exact unit on
# 2026-09-17, twice, and it separated the answered commands (82-108 ms)
# from the refused ones cleanly. That is roughly 30x the slowest real
# reply. The operating timeout and the pacing gap are untouched.
CRYOCON_PROBE_TIMEOUT_MS = 3000

# The heater read-back, in the order it is tried once at Start.
#
# The Model 34 manual's Remote Command Summary documents exactly one:
# LOOP <n>:HTRREAD? ("output current of the selected control loop", per
# cent of full scale). 'OUTPWR' is in neither the Model 34 nor the 24C
# manual. On the lab unit the manual is wrong about both halves of that.
#
# 2026-09-17: every LOOP <n>:...? timed out, so this settled to "no heater
# read-back" - correct behaviour, but for the wrong reason.
# 2026-09-25, five runs agreeing exactly
# (Untracked_Stuff/Lab_Imports/log_25_09_26/):
#
#     HEATER:OUTPWR?    -> '0'        ANSWERS
#     HEATER:HTRREAD?   -> TIMEOUT
#     LOOP 1:HTRREAD?   -> TIMEOUT
#     LOOP 1:OUTPWR?    -> TIMEOUT
#
# The loops are addressed by NAME on this firmware (HEATER = loop 1,
# AOUT = loop 2), and under that prefix it takes the UNDOCUMENTED OUTPWR?
# and refuses the documented HTRREAD?. So the prefix is part of what is in
# question, and these are full commands rather than sub-mnemonics. The one
# that works on the lab unit is first, so a normal Start pays one query
# instead of four timeouts.
CRYOCON_HEATER_QUERIES = (
    'HEATER:OUTPWR?',
    'HEATER:HTRREAD?',
    'LOOP {loop}:HTRREAD?',
    'LOOP {loop}:OUTPWR?',
)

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
    query() -- close(), the timeout the heater probe shortens and restores,
    anything else -- is forwarded to the real session untouched. There is
    deliberately no write() of its own: this module never writes to the
    Cryocon, and a stray write must reach the real session, where it can
    be seen, rather than hide in here.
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
            if "6517" in re.sub(r"(.)\1+", r"\1", idn) and "MODEL 6517" not in idn:
                # A 6517B with doubled characters (lab, 29 Dec 2026): a line feed cures it.
                inst.read_termination = inst.write_termination = "\n"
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
        messagebox.showerror("Launch Error", f"Failed to launch GPIB Scanner: {e}")# -------------------------------------------------------------------------------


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
# --- BACKEND INSTRUMENT CONTROL ---
# -------------------------------------------------------------------------------


class Cryocon34_Backend:
    """A class to passively read the Cryocon Model 34 Temperature Monitor.

    Every method here is a query. Nothing in this class writes to the
    instrument, so its control loops, heater and settings are untouched.
    """

    def __init__(self, visa_address, log=None):
        self.instrument = None
        self.idn = ""
        # A settle delay and a retried first '*IDN?': on 28 Aug 2026 the very
        # first query of a session died inside viWrite with VI_ERROR_TMO
        # seconds after a bus scan had identified the instrument.
        self.instrument, self.idn = open_cryocon_session(visa_address, log=log)
        print(f"Cryocon Connected: {self.idn}")
        # Which heater read-back this unit answers; settled at Start by
        # probe_heater_command(). None once probed = no read-back at all.
        self.heater_query = None
        self.heater_probed = False

    def verify_units(self, sensor):
        """Confirm the channel reports Kelvin.

        INPUT? returns the reading in the channel's own display units, so a
        channel left in C or F would silently log wrong numbers. This is a
        query only -- the units are never changed from here.
        """
        units = self.instrument.query(
            f'INPUT {sensor}:UNITS?').strip().upper()
        if not units.startswith('K'):
            raise ValueError(
                f"Cryocon channel {sensor} is reporting in '{units}', not "
                "Kelvin. Set that channel to K on the Cryocon front panel "
                "(this program never writes to it).")
        print(f"Cryocon channel {sensor} display units: K")

    def get_temperature(self, sensor):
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
            raw = self.instrument.query(f'INPUT? {sensor}').strip()
            try:
                return parse_cryocon_number(raw, "temperature",
                                            channel=sensor)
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

    def probe_heater_command(self, loop=1):
        """Settle, once and at Start, how this unit reports heater output.

        See CRYOCON_HEATER_QUERIES and CRYOCON_PROBE_TIMEOUT_MS. The
        guessing is confined to Start, where somebody is watching, rather
        than happening on every data point: an unrecognised command on a
        Cryo-con comes back as a VISA timeout, which at the call site is
        indistinguishable from a dead bus.

        Sets self.heater_query to the mnemonic that answered, or to None
        if none did, and returns it. With None the heater column logs NaN
        and nothing further is put on the bus.
        """
        self.heater_probed = True
        answered_but_not_a_number = None
        saved_timeout = getattr(self.instrument, 'timeout', None)
        try:
            if saved_timeout is not None:
                self.instrument.timeout = CRYOCON_PROBE_TIMEOUT_MS
            for query in CRYOCON_HEATER_QUERIES:
                command = query.format(loop=loop)
                try:
                    raw = self.instrument.query(command).strip()
                except Exception as e:
                    print(f"  Heater read-back '{command}' did not answer "
                          f"({type(e).__name__}); trying the next form.")
                    continue
                try:
                    value = parse_cryocon_number(raw.rstrip('%'), command)
                except CryoconStatusError as e:
                    if raw.upper().startswith('NACK'):
                        # Not taken at all - a rejection, not a reading.
                        print(f"  Heater read-back '{command}' was not "
                              "acknowledged; trying the next form.")
                        continue
                    # The instrument replied, so it knows the command; the
                    # loop just has nothing to report right now.
                    print(f"  Heater read-back '{command}' answered "
                          f"'{raw}' ({e}).")
                    if answered_but_not_a_number is None:
                        answered_but_not_a_number = command
                    continue
                self.heater_query = command
                print(f"  Heater read-back: '{command}' -> {value:.1f} %.")
                return command
        finally:
            if saved_timeout is not None:
                self.instrument.timeout = saved_timeout
        self.heater_query = answered_but_not_a_number
        if self.heater_query is None:
            print("  No heater read-back on this controller (tried "
                  f"{', '.join(CRYOCON_HEATER_QUERIES)}). The heater column "
                  "will be NaN; temperature and resistance are unaffected.")
        return self.heater_query

    def get_heater_output(self, loop=1):
        """Control loop output power in percent (read-only).

        Uses the mnemonic probe_heater_command() settled at Start. If it
        found none, nothing is put on the bus at all - this is called for
        every data point.
        """
        if not self.heater_probed:
            self.probe_heater_command(loop)
        if self.heater_query is None:
            return float('nan')
        # heater_query is the WHOLE command, prefix included, because
        # the prefix is part of what was settled at Start.
        command = self.heater_query
        raw = self.instrument.query(command).strip()
        try:
            return parse_cryocon_number(raw.rstrip('%'), command)
        except CryoconStatusError:
            # The heater column is context, not the measurement. A loop that
            # is off or not configured must not stop the run.
            return float('nan')

    def close(self):
        if self.instrument:
            try:
                # Passive: close the session only. No STOP and no heater or
                # loop command, so the Cryocon carries on undisturbed --
                # the user may be monitoring an ongoing experiment.
                self.instrument.close()
            except Exception as e:
                print(f"Warning: Issue during Cryocon shutdown: {e}")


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


class Combined_Backend:
    """Manages both the Cryocon 34 and Keithley 6517B."""

    # Cryocon input channel used for thermometry (fixed, as on the
    # Lakeshore version which always reads input A).
    CC_CHANNEL = 'A'

    def __init__(self):
        self.cryocon = None
        self.keithley = None
        self.params = {}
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
        validate_source_voltage(parameters['source_voltage'])
        with self._lock:
            self._last_shutdown_errors = []
            self._verified_visa = None         # a new Start checks the name anew
            self.params = parameters
            print("\n--- [Backend] Initializing Instruments ---")
            try:
                self.cryocon = Cryocon34_Backend(self.params['cryocon_visa'])
                self.cryocon.verify_units(self.CC_CHANNEL)
                # Settle the heater read-back here, while Start is still attended.
                self.cryocon.probe_heater_command(1)
                print("Cryocon 34 connection is passive. No settings will be changed.")

                self._open_keithley(stop_event=stop_event)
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

    def _open_keithley(self, stop_event=None):
        """Open the 6517B, verify *IDN?, and configure it as Start always has.

        One path for Start and for reconnect(), so a power-cycled
        electrometer comes back reset, zero-corrected and sourcing safely
        via stepped HV ramping (<= 10 V/step from 0 V).
        """
        source_v = validate_source_voltage(self.params['source_voltage'])
        self.keithley = Keithley6517B(
            self.params['keithley_visa'], timeout=K6517B_TIMEOUT_MS, **K6517B_LINE_END)
        k_idn, wrong_name = name_6517b(lambda: self.keithley.id)
        if wrong_name:
            # In a reconnect this address is known to be the 6517B: keep the
            # session, so that Stop can still switch its output off.
            if ((k_idn == "no reply" or "damaged" in wrong_name)
                    and getattr(self, '_verified_visa', None) == self.params['keithley_visa']):
                raise ConnectionError(
                    f"The Keithley 6517B {wrong_name}." if "damaged" in wrong_name
                    else f"The Keithley 6517B did not identify itself ({k_idn!r}).")
            # Not ours: close it without sending it a ramp or OUTPUT OFF.
            wrong, self.keithley = self.keithley, None
            try:
                wrong.adapter.close()
            except Exception:
                pass
            raise ConnectionError(
                f"Instrument at {self.params['keithley_visa']} {wrong_name}.")
        self._verified_visa = self.params['keithley_visa']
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

    def reconnect(self, stop_event=None):
        """Close both sessions and re-open them from the stored params.

        Used by the worker's retry-forever loop after a comm failure. The
        6517B goes through the Start path again (_open_keithley). The
        Cryocon is re-opened (settle delay, retried '*IDN?', identity check)
        and its channel re-checked for Kelvin -- queries only. Its heater
        read-back is carried over from Start and NOT settled again: that
        guessing is Start-only by design, because an unanswered candidate
        costs a timeout that mid-run looks exactly like a dead bus.
        """
        with self._lock:
            heater_query = getattr(self.cryocon, 'heater_query', None)
            try:
                self.close_instruments()
            except Exception as e:
                print(f"  Pre-reconnect cleanup warning: {e}")
            cryocon = Cryocon34_Backend(self.params['cryocon_visa'])
            # Set before anything else can fail, so a later retry still finds
            # the read-back that was settled at Start.
            cryocon.heater_query = heater_query
            cryocon.heater_probed = True
            self.cryocon = cryocon
            self.cryocon.verify_units(self.CC_CHANNEL)
            self._open_keithley(stop_event=stop_event)
            # A successful reconnect clears any errors recorded by the pre-reconnect close.
            self._last_shutdown_errors = []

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
        delay = self.params['delay']
        if delay > 0:
            if stop_event is not None:
                stop_event.wait(delay)
            else:
                time.sleep(delay)
        with self._lock:
            current_temp = self.cryocon.get_temperature(self.CC_CHANNEL)
            # Loop 1 output power, read only -- reports whatever the Cryocon is
            # doing on its own, which may be non-zero during a passive scan.
            heater_output = self.cryocon.get_heater_output(1)
            resistance = self._read_resistance()
            if not math.isfinite(resistance) or abs(resistance) >= K6517B_OVERFLOW:
                resistance = float('nan')
            if math.isfinite(resistance) and resistance != 0:
                current = self.params['source_voltage'] / resistance
            else:
                current = float('nan')
            return current_temp, heater_output, current, resistance

    def close_instruments(self):
        print("\n--- [Backend] Closing all instrument connections. ---")
        errors = []
        # Each instrument on its own under _lock: a session that died with its
        # instrument (the reconnect case) raises, and that must not leave
        # the other one open or race with a worker mid-I/O.
        with self._lock:
            if self.keithley:
                k = self.keithley
                try:
                    if self._current_source_voltage != 0.0:
                        self._ramp_keithley_voltage(0.0)
                    _drop_late_reply(k)
                    k.shutdown()
                    if callable(getattr(k, "ask", None) or getattr(k, "query", None)):
                        try:
                            k.write(":SYST:ZCH ON")
                        except Exception:
                            pass
                        if not _readback_output_off(k):
                            errors.append("Keithley 6517B :OUTP? did not confirm OFF")
                    print("  Keithley connection closed and source OFF.")
                except Exception as e:
                    msg = f"Keithley shutdown did not complete: {e}"
                    print(f"  Warning: {msg}")
                    _drop_late_reply(k)
                    for cmd in (":SOUR:VOLT:LEV 0", ":OUTP OFF", ":SYST:ZCH ON"):
                        try:
                            k.write(cmd)
                        except Exception:
                            pass
                    if _readback_output_off(k):
                        print("  Output is OFF all the same (:OUTP? = 0).")
                    else:
                        errors.append(msg)
                try:
                    # shutdown() turns the source off but leaves the VISA
                    # session open, and a reconnect opens a fresh one.
                    k.adapter.close()
                except Exception:
                    pass
                self._current_source_voltage = 0.0
                self.keithley = None
            if self.cryocon:
                try:
                    self.cryocon.close()
                    print("  Cryocon connection closed (heater state unchanged).")
                except Exception as e:
                    msg = f"Cryocon close did not complete: {e}"
                    print(f"  Warning: {msg}")
                    errors.append(msg)
                finally:
                    self.cryocon = None
            if not hasattr(self, '_last_shutdown_errors'):
                self._last_shutdown_errors = []
            self._last_shutdown_errors.extend(errors)
            return list(self._last_shutdown_errors)

# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class Integrated_RT_GUI:
    # 4.3: heater read-back candidates carry their own prefix, and
    #      HEATER:OUTPWR? leads. See CRYOCON_HEATER_QUERIES.
    # 4.4: unattended-run hardening -- retry-forever reconnect, fsync'd
    #      rows, keep-awake, paced Cryocon, no dialogs once running.
    PROGRAM_VERSION = "4.4"
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 400  # default sash position so the left panel starts fully visible
    CONSOLE_MAX_LINES = 2000   # one line per point: bound it for overnight runs

    # SetThreadExecutionState flags (Windows keep-awake during a run)
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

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
    FONT_INPUT = ('Segoe UI', FONT_SIZE_BASE - 1)  # Smaller font for inputs
    FONT_CONSOLE = ('Consolas', 10)

    def __init__(self, root):
        self.root = root
        self.root.title("K6517B & Cryocon 34: R-T (T-Sensing)")
        self.root.geometry("1550x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1200, 850)

        self.is_running = False
        self.start_time = None
        self.backend = Combined_Backend()
        self.file_location_path = ""
        self.data_storage = {
            'time': [],
            'temperature': [],
            'current': [],
            'resistance': []}
        self.log_scale_var = tk.BooleanVar(value=True)
        self.logo_image = None  # Attribute to hold the logo image reference
        self.data_queue = queue.Queue()
        self.measurement_thread = None
        self._plot_dirty = False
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
        self.create_banner()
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

        self.create_info_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)
        self.create_console_frame(scrollable_frame)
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
        self.header_frame = header_frame  # the banner packs just below it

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
            command=lambda: launch_visa_scanner(needed=('Keithley 6517B', 'Cryocon 34'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            header_frame,
            text="K6517B & Cryocon 34: R-T (T-Sensing)",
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
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=(15, 10), pady=10)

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

        ttk.Separator(
            frame,
            orient='horizontal').grid(
            row=2,
            column=1,
            sticky='ew',
            padx=10,
            pady=8)

        # Program details
        details_text = ("Program Name: R vs. T (T-Sensing)\n"
                        "Instruments: Cryocon 34, Keithley 6517B\n"
                        "Measurement Range: 1 Ω to 10 PΩ")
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

        # --- SIMPLIFIED INPUTS ---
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
            text="Source Voltage (V):").grid(
            row=2,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Source Voltage"] = Entry(
            frame, font=self.FONT_BASE, width=15)
        self.entries["Source Voltage"].grid(
            row=3, column=0, padx=(
                10, 5), pady=(
                0, 5), sticky='ew')

        Label(
            frame,
            text="Logging Delay (s):").grid(
            row=2,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Delay"] = Entry(frame, font=self.FONT_BASE, width=15)
        self.entries["Delay"].grid(
            row=3, column=1, padx=(
                5, 10), pady=(
                0, 5), sticky='ew')
        self.entries["Delay"].insert(0, "1.0")  # Default to 1 second

        Label(
            frame,
            text="Cryocon 34 VISA:").grid(
            row=4,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.cryocon_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.cryocon_cb.grid(
            row=5, column=0, padx=(
                10, 5), pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Keithley VISA:").grid(
            row=4,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.keithley_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_cb.grid(
            row=5, column=1, padx=(
                5, 10), pady=(
                0, 10), sticky='ew')

        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(
            row=6,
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
            row=7,
            column=0,
            columnspan=2,
            padx=10,
            pady=4,
            sticky='ew')
        self.start_button = ttk.Button(
            frame,
            text="Start Logging",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=8, column=0, padx=(
                10, 5), pady=(
                10, 10), sticky='ew')
        self.stop_button = ttk.Button(
            frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=8, column=1, padx=(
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
        frame.pack(pady=5, padx=10, fill='x')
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
                             facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(
            gs[1, 0], sharex=self.ax_main)  # Share X-axis with main plot
        self.ax_sub2 = self.figure.add_subplot(
            gs[1, 1])  # Temp vs Time has its own X-axis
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
        self.figure.tight_layout(pad=3.0)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def _update_y_scale(self):
        self.ax_main.set_yscale('log' if self.log_scale_var.get() else 'linear')
        self._plot_dirty = True       # force a rescale on next refresh
        self.canvas.draw_idle()

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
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
            # queries. Only reachable if a Stop gave up waiting (15 s) on a
            # worker stuck in a long VISA call.
            if (self.measurement_thread is not None
                    and self.measurement_thread.is_alive()):
                raise RuntimeError(
                    "The previous run is still letting go of the "
                    "instruments. Wait a few seconds and press Start again.")
            params = {
                'sample_name': self.entries["Sample Name"].get(),
                'source_voltage': float(self.entries["Source Voltage"].get()),
                'delay': float(self.entries["Delay"].get()),
                'cryocon_visa': self.cryocon_cb.get(),
                'keithley_visa': self.keithley_cb.get()
            }
            if not all([params['sample_name'],
                        params['cryocon_visa'],
                        params['keithley_visa'],
                        self.file_location_path]):
                raise ValueError(
                    "All fields, VISA addresses, and save location are required.")
            if not (math.isfinite(params['source_voltage'])
                    and math.isfinite(params['delay'])):
                raise ValueError(
                    "Source voltage and delay must be finite numbers.")
            if params['delay'] < 0:
                raise ValueError("Delay must be non-negative.")
            validate_source_voltage(params['source_voltage'])

            self.backend.initialize_instruments(params)
            self.log(
                f"Backend initialized for sample: {params['sample_name']}")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_sample = _sanitize_sample_filename(params['sample_name'])
            file_name = f"{safe_sample}_{ts}_RT_passive.dat"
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
            self._last_shutdown_confirmed = True
            self._last_shutdown_errors = []
            while True:
                try:
                    self.data_queue.get_nowait()
                except queue.Empty:
                    break
            self.stop_event.clear()
            self._clear_banner()

            # --- START LOGGING DIRECTLY ---
            self.is_running = True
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

            self._set_keep_awake(True)   # overnight run: no system sleep
            self.log("Starting passive data logging...")
            self.start_time = time.time()

            self.measurement_thread = threading.Thread(
                target=self._measurement_worker, daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)
            self.root.after(250, self._refresh_plot)

        except Exception as e:
            self.is_running = False
            try:
                self._set_keep_awake(False)
            except Exception:
                pass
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

    def stop_measurement(self, from_user=True):
        # The sessions are closed only once the worker has let go of them,
        # found by a non-blocking root.after() poll so the GUI never
        # freezes. Closing them under a worker that is mid-query -- or
        # mid-reconnect, about to re-enable the 6517B source -- is what
        # this avoids.
        if self._stopping or not self.is_running:
            return
        self._stopping = True
        self.is_running = False
        self.stop_event.set()
        self.stop_button.config(state='disabled')
        if from_user:
            self.log("Stop requested; waiting for the worker to finish...")
        self._stop_deadline = time.time() + 15.0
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
            self.log("WARNING: worker did not exit in 15 s; "
                     "closing sessions anyway.")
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
        self._refresh_plot()   # is_running is False: no reschedule
        self.canvas.draw_idle()
        self.start_button.config(state='normal')
        close_errs = []
        try:
            errs = self.backend.close_instruments()
            if errs:
                close_errs.extend(errs)
        except Exception as e:
            close_errs.append(str(e))
            self.log(f"WARNING: error closing instruments: {e}")
        self._last_shutdown_confirmed = not bool(close_errs)
        self._last_shutdown_errors = list(close_errs)
        if close_errs:
            self.log("CRITICAL: KEITHLEY HV OFF NOT CONFIRMED: " + "; ".join(close_errs))
        self._stopping = False

        if self._close_after_stop:
            self._complete_window_close()
            return
        if close_errs:
            self._alert(
                "CRITICAL: KEITHLEY 6517B HV OFF NOT CONFIRMED — CHECK FRONT PANEL! "
                + "; ".join(close_errs),
                beeps=3,
            )
            return
        if from_user:
            # No dialog: log + banner + beep, like every other run event.
            self._alert("Measurement stopped by user; instruments "
                        "disconnected.")

    def _measurement_worker(self):
        """Worker thread: measure (after the logging delay), queue, repeat.

        A comm error (GPIB/VISA timeout, instrument power blip, garbled
        reply, a heater read that stops answering) never ends the run: it
        is logged with a short traceback, both instruments are re-opened
        (_reconnect_with_backoff), and measuring resumes. The elapsed-time
        origin is not touched. A Cryocon sensor fault is not a comm error:
        get_temperature() gives NaN and the point is logged as usual.
        """
        try:
            comm_failures = 0
            while self.is_running and not self.stop_event.is_set():
                try:
                    try:
                        temp, htr, cur, res = self.backend.get_measurement(
                            stop_event=self.stop_event)
                    except TypeError:
                        temp, htr, cur, res = self.backend.get_measurement()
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
                self.data_queue.put((temp, htr, cur, res, elapsed))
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
                try:
                    self.backend.reconnect(stop_event=self.stop_event)
                except TypeError:
                    self.backend.reconnect()
            except Exception as e:
                attempt += 1
                self.data_queue.put(f"LOG:Reconnect failed: {e}")
                continue
            if self.stop_event.is_set():
                # Stop came while the instruments were re-opening, and its
                # own close may already have run: close what was just
                # opened, so the 6517B source is not left on after Stop.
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
                    elif isinstance(data, tuple) and data and isinstance(
                            data[0], Exception):
                        exc, tb_text = data[0], data[1]
                        self.log(f"RUNTIME ERROR: {exc}")
                        self.log(tb_text)
                        terminal = exc      # defer; keep draining
                    elif isinstance(data, Exception):
                        self.log(f"RUNTIME ERROR: {data}")
                        terminal = data
                    else:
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
                    self.root.after(200, self._process_data_queue)
            except tk.TclError:
                pass   # window already destroyed

    def _handle_runtime_error(self, exception):
        # UNATTENDED POLICY: no modal dialog -- runs go overnight with
        # nobody at the PC, and a messagebox here would also block this
        # pump. The worker's traceback was already logged by the pump (it
        # is formatted in the worker thread, where the exception is live).
        self.log(f"RUNTIME ERROR: {type(exception).__name__}: {exception}")
        self.stop_measurement(False)
        if getattr(self, '_last_shutdown_confirmed', True):
            self._alert(f"Measurement stopped by an unexpected error: "
                        f"{exception}. All data written so far is on disk.",
                        beeps=3)

    # --- Durable writes: open / append / flush / fsync / close per row,
    # --- so a power cut cannot lose OS-buffered rows.
    def _durable_write(self, path, text):
        """Append text and force it to the physical disk immediately."""
        # newline='' keeps the csv '\r\n' row ending exactly as before.
        with open(path, 'a', newline='') as fh:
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
        """Unpacks, saves and logs a single data point."""
        temp, htr, cur, res, elapsed = data
        # The row the csv module wrote before 25 Sep 2026, byte for byte:
        # no field can hold a comma, quote or newline, so none was ever
        # quoted, and csv ends a row with '\r\n'. NaN stays 'nan'.
        row = ",".join([
            datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            f"{elapsed:.2f}",
            f"{temp:.4f}",
            f"{htr:.2f}",
            f"{self.backend.params['source_voltage']:.4e}",
            f"{cur:.4e}",
            f"{res:.4e}"]) + "\r\n"
        self._flush_pending_rows()
        self._write_or_buffer(self.data_filepath, row)
        self.log(f"T:{temp:.3f}K | R:{res:.3e}Ω | I:{cur:.3e}A")

        self.data_storage['time'].append(elapsed)
        self.data_storage['temperature'].append(temp)
        self.data_storage['current'].append(cur)
        self.data_storage['resistance'].append(res)
        # Mark that the plot needs a refresh; actual redraw is
        # decoupled and throttled (see _refresh_plot).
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
            cur = self.data_storage['current']
            t = self.data_storage['time']

            self.line_main.set_data(temps, res)
            self.line_sub1.set_data(temps, cur)
            self.line_sub2.set_data(t, temps)

            # Recompute and apply limits on every axis.
            self._autoscale_axis(self.ax_main, x=temps, y=res,
                                 log_y=self.log_scale_var.get())
            self._autoscale_axis(self.ax_sub1, x=temps, y=cur)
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
                self.cryocon_cb['values'] = resources
                self.keithley_cb['values'] = resources

                # Pick the Cryocon by what it says it is, not by where it
                # sits. It has moved more than once (now address 23) and
                # the Lakeshore 350 answers on GPIB1::12, the Cryocon's
                # own factory address -- selecting by address would log the wrong
                # instrument's temperature against every resistance point.
                identities = identify_resources(rm, resources)
                for res in resources:
                    self.log(f"  {res}  ->  {identities.get(res, 'no reply')}")

                cryocon = next(
                    (r for r in resources
                     if is_cryocon_idn(identities.get(r, ''))), None)
                if cryocon:
                    self.cryocon_cb.set(cryocon)
                    self.log(f"Cryocon identified at {cryocon} and selected.")
                else:
                    hint = next(
                        (r for r in resources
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
                    (r for r in resources
                     if '6517' in str(identities.get(r, ''))), None)
                if keithley:
                    self.keithley_cb.set(keithley)
                    self.log(f"Keithley 6517B identified at {keithley}.")
                else:
                    for res in resources:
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

    def _complete_window_close(self):
        """Warn if HV-off was not confirmed, then destroy the window."""
        if not getattr(self, '_last_shutdown_confirmed', True):
            detail = "; ".join(getattr(self, '_last_shutdown_errors', None) or [])
            messagebox.showwarning(
                "CRITICAL: High Voltage Off Not Confirmed",
                "HIGH VOLTAGE OUTPUT OFF IS NOT CONFIRMED — CHECK THE "
                f"KEITHLEY 6517B FRONT PANEL MANUALLY!\n\n{detail}")
        self.root.destroy()

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno("Exit",
                                   "Measurement running. Stop and exit?"):
                # The window goes once the worker has let go of the
                # instruments (_finalize_stop), not before.
                self._close_after_stop = True
                self.stop_measurement(from_user=False)
        elif self._stopping:
            # Stop already in progress -- just close once it finishes.
            self._close_after_stop = True
        else:
            self._complete_window_close()


def main():
    root = tk.Tk()
    Integrated_RT_GUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
