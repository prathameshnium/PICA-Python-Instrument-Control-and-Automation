"""
Module: Diagnostics_CC34_GUI.py
Purpose: Diagnostic console for the Cryocon (Cryogenic Control Systems)
         Model 34 Cryogenic Temperature Controller. The survey and every
         deep section are READ-ONLY; the two opt-in Advanced tests write,
         and say so on their face.

         Asks the instrument what it actually does, instead of trusting a
         manual for a different model, and writes the answers to a log
         file you can carry away.

WHY THIS EXISTS

The Cryo-con SCPI set is shared across the 24C / 32 / 32B / 34 / 62
family, and PICA's Cryo-con modules were written against the Model 32/32B
manual because that is the manual that was to hand. The Model 34's own
manual (shipped as "The User Interface - Cryogenic Control Systems,
Inc..pdf") does not document all of it. Six mnemonics in daily use here
are absent from it:

    LOOP <n>:OUTPWR?     INPUT <ch>:SENPR?
    LOOP <n>:MAXPWR?     INPUT <ch>:ISENIX?
    LOOP <n>:MAXSET?     INPUT <ch>:USENIX?

On 17 Sep 2026 LOOP:OUTPWR? turned out to be absent from the 24C manual
as well, and it had been sitting in the dielectric temperature scan's
per-sweep heater read. What made that dangerous is HOW a Cryo-con refuses
a command it does not recognise: it does not answer. No error string, and
nothing usable at the call site - just silence, so the call surfaces as a
VISA timeout, indistinguishable from a dead bus. (The error queue does
collect undocumented numeric codes, but far fewer than the commands that
were refused, and only after the fact.) Inside a
measurement loop, in front of a retry-forever reconnect handler, that is
a night of reconnecting over a logging column.

Guessing is what put it there. This program stops the guessing.

WHAT IT DOES

    Core survey (always run, about a minute)
      - every query PICA's Cryo-con modules rely on, timed, with the
        reply recorded verbatim and a verdict per command
      - the Master Sensor Table swept index by index: every sensor type
        this controller supports, which user slots hold a calibrated
        curve, the type strings the firmware itself uses, and the curve
        each input is running on
      - how replies are framed on the wire, before anything strips them
      - whether the inter-command pacing gap is still needed
      - the error queue afterwards

    Deep measurements (tick them; each costs real time)
      - reading resolution and short-term noise
      - how often the reading actually changes, which is the shortest
        poll interval worth using
      - the lowest VISA timeout this unit still answers within
      - a soak test
      - how much SCPI syntax sloppiness the parser forgives

SAFETY

Every probe in the survey is a QUERY. The survey has no write path: no *RST
(on a Cryo-con that is a ~15 s hardware reset), no CONTROL, no STOP, no
setpoint, loop, heater, range or configuration command. It is safe to run
against a controller that is driving a live experiment. The only state it
touches is its own VISA session timeout.

The two Advanced tests are the exception. Both are off until a box is
ticked and a phrase is typed:

    STOP test       does STOP disengage the loops? (it drops the heater)
    Settings test   do the loop settings PICA writes arrive? (it runs only
                    while the loops are OFF, and never engages them)

WHAT IS VERIFIED AND WHAT IS NOT

The list is CC34_VERIFICATION below. The "Checklist" button prints it, and
every survey log ends with it, so the log itself says what is still open.
Update that table when a lab run settles something.

v1.0, 17 Sep 2026. v1.2, 23 Dec 2026.
"""

import os
import queue
import re
import statistics
import threading
import time
import tkinter as tk
import traceback
from datetime import datetime
from tkinter import (ttk, messagebox, scrolledtext, filedialog,
                     simpledialog)   # simpledialog: typed confirmation
                                     # before the one test that writes

try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False


# ===============================================================================
# CRYOCON LINK  (read-only; self-contained, as every PICA module is)
# ===============================================================================

CRYOCON_IDN_MARKERS = ("CRYOCON", "CRYO-CON")
CRYOCON_ADDRESS_HINT = "::23::INSTR"     # a hint only; *IDN? decides
CRYOCON_INPUT_CHANNELS = ("A", "B", "C", "D")

CRYOCON_TIMEOUT_MS = 10000          # per-operation VISA timeout
CRYOCON_OPEN_SETTLE_S = 0.30        # pause after open, before the first command
CRYOCON_MIN_GAP_S = 0.08            # minimum gap between consecutive operations
CRYOCON_CONNECT_ATTEMPTS = 3        # tries for the first '*IDN?'
CRYOCON_RETRY_WAIT_S = 1.5          # pause between those tries

# Replies that are status, not data. The front panel shows a run of dashes
# for a sensor fault and a run of dots for a reading off the sensor's
# calibration curve; over the bus those arrive as literal strings.
CRYOCON_STATUS_STRINGS = {
    '-------': "sensor fault: the sensor is open, disconnected or shorted",
    '.......': ("the reading is within the instrument's range but outside "
                "the sensor's calibration curve"),
    'N/A': "the channel is disabled, or the value does not apply",
    'NACK': "the instrument did not acknowledge the command",
}

_CRYOCON_NUMBER_RE = re.compile(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')
# Matched by shape rather than by a fixed seven characters: the lab
# unit ran DRES=2 and still sent a seven-character run, so the length
# is not tied to DRES, and another unit's may differ.
_CRYOCON_FAULT_RE = re.compile(r'^-{2,}$')
_CRYOCON_RANGE_RE = re.compile(r'^\.{2,}$')


class CryoconStatusError(ValueError):
    """A query returned a Cryo-con status string where a number was
    expected. NOT a comm error: the instrument answered, the sensor did
    not, so reconnecting cannot cure it."""


def is_cryocon_idn(idn):
    return any(marker in str(idn).upper() for marker in CRYOCON_IDN_MARKERS)


def parse_cryocon_number(raw, what, channel=None):
    """Turn a Cryo-con reply into a float, or say precisely why it is not.

    Handles the three things a plain float() call does not: status
    strings, a trailing unit character ('77.350K'), and multi-field
    replies, which come back separated by semicolons.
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
        match = _CRYOCON_NUMBER_RE.match(text)
        if match:
            return float(match.group(0))
        raise CryoconStatusError(
            f"Cryocon {what}{where} returned '{text}', which is not a "
            "number this program recognises.")


class CryoconLink:
    """One paced VISA session, opened with retries. Read-only in practice.

    There is deliberately no write() on this class. A write path named
    write() on the object every read goes through is a write path that gets
    called by mistake, and the core survey's whole value is that it cannot
    disturb a running experiment.

    write_once() exists for the two advanced tests only, which cannot be
    done any other way because a write returns nothing. It is named
    so that it cannot be reached by autocompleting "write", it refuses to be
    used by the survey, and everything that calls it goes through
    CryoconWriteGate, which checks the command against CC34_ALLOWED_WRITES
    first. Grep for write_once to find every write this program can make.
    """

    def __init__(self, visa_address, timeout_ms=CRYOCON_TIMEOUT_MS, log=None):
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

    def _drop_session(self):
        if self.instrument is not None:
            try:
                self.instrument.close()
            except Exception:
                pass
            finally:
                self.instrument = None

    def _open_and_identify(self):
        """Open, settle, then ask '*IDN?' with retries.

        On a Rev 3.03A unit the first command of a session, seconds after
        a bus scan read the instrument perfectly well, could die inside
        viWrite with VI_ERROR_TMO. A timeout on the WRITE means the
        instrument stopped accepting bytes for a moment, not that it is
        absent, so the cure is to wait and ask again.
        """
        last_error = None
        for attempt in range(1, CRYOCON_CONNECT_ATTEMPTS + 1):
            try:
                self.instrument = self.rm.open_resource(self.address)
                self.instrument.timeout = self.timeout_ms
                # The Cryo-con GPIB port frames lines with EOI and no EOS
                # character, so the PyVISA defaults are left alone.
                time.sleep(CRYOCON_OPEN_SETTLE_S)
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
                    self._log(f"  No answer at {self.address} (attempt "
                              f"{attempt} of {CRYOCON_CONNECT_ATTEMPTS}): "
                              f"{type(exc).__name__}. Retrying.")
                    time.sleep(CRYOCON_RETRY_WAIT_S)
        raise ConnectionError(
            f"No reply from a Cryo-con at {self.address} after "
            f"{CRYOCON_CONNECT_ATTEMPTS} attempts. Last error: {last_error}. "
            "Check that the instrument is powered, that its SYS menu has "
            "RIO-Port set to GPIB rather than RS-232, and that RIO-Address "
            "matches this VISA address.")

    def write_once(self, command):
        """Put one command on the bus. The ONLY write path in this program.

        Paced like every read, and it does not try to read a reply: STOP,
        CONTROL and the setpoint writes answer nothing, so waiting for an
        answer would cost a whole timeout and leave the session out of step.

        Not called by CryoconSurvey - only by CryoconWriteGate, which vets
        the command first. See CC34_ALLOWED_WRITES.
        """
        if self.instrument is None:
            raise ConnectionError("Not connected.")
        self._pace()
        try:
            self.instrument.write(command)
        finally:
            self._last_io = time.time()

    def _pace(self):
        gap = CRYOCON_MIN_GAP_S - (time.time() - self._last_io)
        if gap > 0:
            time.sleep(gap)

    def query(self, command):
        if self.instrument is None:
            raise ConnectionError("Not connected to the Cryocon.")
        self._pace()
        try:
            return self.instrument.query(command).strip()
        finally:
            self._last_io = time.time()

    @property
    def is_connected(self):
        return self.instrument is not None

    def close(self):
        """Close the session only. Nothing is written on the way out, so
        whatever is driving the cryostat carries on untouched."""
        self._drop_session()


# ===============================================================================
# THE SURVEY
# ===============================================================================
#
# Probes, as (group, command, status, note).
#
#   'DOC'    the Model 34 manual documents this command
#   'UNDOC'  it does not - these are the ones being settled
#   'FORM'   an alternate or short form the manual shows; checking that
#            this firmware really accepts it

CC34_PROBES = [
    # -- identity and firmware ------------------------------------------
    ("Identity", "*IDN?", "DOC", "manual: 'Cryocon Model 34 Rev <fw><hw>'"),
    ("Identity", "SYSTEM:HWREV?", "DOC", "hardware revision"),
    ("Identity", "SYSTEM:FWREV?", "DOC", "firmware revision"),
    ("Identity", "SYSTEM:NAME?", "DOC", "instrument name string"),
    ("Identity", "SYSTEM:ADRS?", "DOC", "IEEE-488/USB address"),
    ("Identity", "*OPC?", "DOC", "expect '1'"),
    ("Identity", "*ESR?", "DOC", "standard event register"),
    ("Identity", "*ESE?", "DOC", "standard event enable register"),
    ("Identity", "*STB?", "UNDOC",
     "the manual describes the status byte but never lists *STB? itself"),
    ("Identity", "SYSTEM:REMOTE?", "UNDOC",
     "the summary lists SYSTEM:REMOTE as set-only - is there a query?"),

    # -- how a reading actually comes back ------------------------------
    # The group behind the '77.350K' bug: a number with a trailing unit
    # character, which plain float() rejects.
    ("Reading shape", "INPUT? A", "DOC",
     "does the reply carry a trailing unit character?"),
    ("Reading shape", "INPUT A:UNITS?", "DOC", "expect K, C, F, V or O"),
    ("Reading shape", "INPUT A:TEMPER?", "DOC",
     "manual's alternate form of INPUT? A"),
    ("Reading shape", "INP? A", "FORM", "documented short form"),
    ("Reading shape", "INP A:TEMP?", "FORM", "documented short form"),
    ("Reading shape", "INPUT? 0", "DOC", "numeric channel form (0-3)"),
    ("Reading shape", "INPUT? CHA", "DOC", "channel-tag form"),
    ("Reading shape", "INP A:TEMP?;UNIT?", "FORM",
     "manual's compound-query example; expect '27.9906K' or two fields"),

    # -- heater read-back ------------------------------------------------
    ("Heater read-back", "LOOP 1:HTRREAD?", "DOC",
     "THE documented heater read-back; manual example reply '22%'"),
    ("Heater read-back", "LOOP 2:HTRREAD?", "DOC", "same, loop 2"),
    ("Heater read-back", "LOOP 1:HTRR?", "FORM", "documented short form"),
    ("Heater read-back", "LOOP 1:OUTPWR?", "UNDOC",
     "NOT in the Model 34 or 24C manual - does this firmware take it?"),
    ("Heater read-back", "LOOP 1:PMANUAL?", "DOC",
     "manual-mode output power setting"),
    ("Heater read-back", "SYSTEM:HTRREAD?", "DOC",
     "documented too (manual p. 135), under SYSTEM rather than LOOP: the "
     "independently measured heater current. Never asked before v1.2"),
    ("Heater read-back", "LOOP 3:HTRREAD?", "UNDOC",
     "a Model 34 has two loops; a 24C has four. Expect this to be refused "
     "- it settles the loop count from the instrument itself"),

    # -- the mnemonics inherited from the 32B manual ---------------------
    ("Undocumented set", "LOOP 1:MAXPWR?", "UNDOC",
     "not in the Model 34 manual"),
    ("Undocumented set", "LOOP 1:MAXSET?", "UNDOC",
     "not in the Model 34 manual"),
    ("Undocumented set", "INPUT A:SENPR?", "UNDOC",
     "not in the Model 34 manual; raw sensor Volts/Ohms"),
    ("Undocumented set", "INPUT A:ISENIX?", "UNDOC",
     "not in the Model 34 manual; factory sensor index"),
    ("Undocumented set", "INPUT A:USENIX?", "UNDOC",
     "not in the Model 34 manual; user curve index"),
    ("Undocumented set", "INPUT A:SENIX?", "DOC",
     "the form the Model 34 manual DOES document"),

    # -- loop state, read only -------------------------------------------
    ("Loop state", "CONTROL?", "DOC", "are the loops engaged?"),
    ("Loop state", "SYSTEM:LOOP?", "DOC", "expect ON or OFF"),
    ("Loop state", "LOOP 1:SOURCE?", "DOC", "controlling input channel"),
    ("Loop state", "LOOP 1:SETPT?", "DOC", "setpoint"),
    ("Loop state", "LOOP 1:TYPE?", "DOC", "OFF/PID/MAN/TABLE/RAMPP/RAMPT"),
    ("Loop state", "LOOP 1:RANGE?", "DOC",
     "primary heater range - the manual's example sets it as '5.0W', the "
     "front panel calls the same thing Hi/Mid/Low. Which comes back?"),
    ("Loop state", "LOOP 1:LOAD?", "DOC", "25 or 50 ohm"),
    ("Loop state", "LOOP 1:RATE?", "DOC", "ramp rate, units/min"),
    ("Loop state", "LOOP 1:RAMP?", "DOC", "is a ramp in progress?"),
    ("Loop state", "LOOP 1:PGAIN?", "DOC", "P"),
    ("Loop state", "LOOP 1:IGAIN?", "DOC",
     "I - on a Cryo-con this is SECONDS and larger is SLOWER, the opposite "
     "sense to a Lakeshore 350. Lakeshore PID numbers never transfer"),
    ("Loop state", "LOOP 1:DGAIN?", "DOC", "D"),
    ("Loop state", "LOOP 1:TABLEIX?", "DOC", "PID table index"),
    ("Loop state", "LOOP 1:NAME?", "DOC", "loop name string"),
    ("Loop state", "LOOP 2:SOURCE?", "DOC", "loop 2 source channel"),
    ("Loop state", "LOOP 2:TYPE?", "DOC", "loop 2 control type"),
    ("Loop state", "PIDTABLE? 1", "DOC",
     "name of PID table 1 - what LOOP:TABLEIX selects"),
    ("Loop state", "PIDTABLE 1:NENTRY?", "DOC", "its number of entries"),
    ("Loop state", "HEATER:AUTOTUNE:STATUS?", "DOC",
     "autotune state; the manual prefixes autotune with HEATER or AOUT"),
    ("Loop state", "HEATER:AUTOTUNE:DELTAP?", "DOC",
     "autotune maximum power excursion"),

    # -- safety cut-out ---------------------------------------------------
    ("Safety", "OVERTEMP:ENABLE?", "DOC",
     "over-temperature disconnect - the Cryo-con equivalent of TLIMIT"),
    ("Safety", "OVERTEMP:SOURCE?", "DOC", "its source channel"),
    ("Safety", "OVERTEMP:TEMP?", "DOC", "its trip temperature"),
    ("Safety", "SYSTEM:LOCKOUT?", "DOC", "front-panel keypad lockout"),

    # -- system -----------------------------------------------------------
    ("System", "SYSTEM:AMBIENT?", "DOC", "internal reference temperature"),
    ("System", "SYSTEM:HTRHST?", "DOC", "heater heatsink temperature"),
    ("System", "SYSTEM:DISTC?", "DOC",
     "display filter time constant - it filters EVERY reported reading"),
    ("System", "SYSTEM:DRES?", "DOC",
     "display resolution - front panel only; the bus still answered to "
     "six decimals with DRES=2 on 17 Sep 2026"),
    ("System", "SYSTEM:LINEFREQ?", "DOC", "AC line frequency setting"),
    ("System", "SYSTEM:CJTEMP?", "DOC", "cold-junction compensation temp"),
    ("System", "SYSTEM:REMLED?", "DOC", "remote LED state"),
    ("System", "SYSTEM:CONTRAST?", "DOC", "VFD contrast (Model 34/62 only)"),
    ("System", "RELAYS? 1", "DOC", "relay status (Model 34/62 only)"),
    ("System", "RELAYS? 2", "DOC", "relay 2"),
    ("System", "STATS:TIME?", "DOC",
     "minutes of accumulated input statistics - a free drift measure the "
     "passive modules could log without any extra plumbing"),
]

# Run for each of the four inputs.
CC34_CHANNEL_PROBES = [
    ("INPUT? {ch}", "DOC", "reading, in that channel's OWN display units"),
    ("INPUT {ch}:UNITS?", "DOC", "K, C, F, V or O"),
    ("INPUT {ch}:SENIX?", "DOC",
     "sensor index into the Master Sensor Table; 0 means no sensor"),
    ("INPUT {ch}:NAME?", "DOC", "channel name string"),
    ("INPUT {ch}:BIAS?", "DOC", "excitation bias type (Model 32/34 only)"),
    ("INPUT {ch}:ALARM?", "DOC", "alarm status: '--', 'SF', 'HI' or 'LO'"),
    ("INPUT {ch}:ALARM:HIGHEST?", "DOC", "high alarm setpoint"),
    ("INPUT {ch}:ALARM:LOWEST?", "DOC", "low alarm setpoint"),
    ("INPUT {ch}:ALARM:HIENA?", "DOC", "high alarm enable"),
    ("INPUT {ch}:ALARM:LOENA?", "DOC", "low alarm enable"),
    ("INPUT {ch}:ALARM:FAULT?", "DOC", "sensor-fault alarm enable"),
    ("INPUT {ch}:MINIMUM?", "DOC", "statistics since the last STATS:RESET"),
    ("INPUT {ch}:MAXIMUM?", "DOC", "statistics since the last STATS:RESET"),
    ("INPUT {ch}:VARIANCE?", "DOC", "statistics since the last STATS:RESET"),
    ("INPUT {ch}:SLOPE?", "DOC",
     "best-fit drift rate - would answer 'is it settled?' in one query"),
]


# -- sensor curves and sensor types -------------------------------------
#
# The Model 34 stores sensor types in a Master Sensor Table: a factory
# block that cannot be edited, then twelve user slots for calibrated
# sensors. A Cernox has to go in one of those - the Model 34 ships no
# Cernox curve of its own, its factory list stops at two RuOx entries.
#
# THE MANUAL CONTRADICTS ITSELF ABOUT WHERE THE USER SLOTS START.
# Appendix A's "Factory Installed Curves" runs index 0-13, ending at
# '13 AuFe 0.07%'. Its "User Installed Sensor Curves" on the very next
# page says 'Senix index 10 = User 1' through '21 = User 12'. Index 10
# cannot be both 'TC type K' and 'User Sensor 1'. Work on this firmware
# in Sep 2026 put the user block at 15-26, matching neither.
#
# So the map is read off the instrument, not out of the manual. Whatever
# comes back IS the map, and the type strings that come back ARE this
# firmware's vocabulary - which matters, because CALCUR silently discards
# a whole curve block whose type field it cannot identify.
CC34_SENSOR_TABLE_MAX_INDEX = 30
CC34_SENSOR_TABLE_DETAIL = ("SENTYPE {ix}:TYPE?", "SENTYPE {ix}:MULTIPLY?")

# Syntax the parser may or may not forgive. Every one of these is the
# same harmless reading query wearing different clothes. Worth knowing:
# the manual's OWN query syntax is written 'INPUT ? <channel>', with a
# space before the '?', while every worked example writes 'INPUT? B'.
CC34_SYNTAX_VARIANTS = [
    ("INPUT? A", "the form every PICA module sends"),
    ("INPUT ? A", "the manual's formal Query Syntax line"),
    ("INPUT?A", "no space before the channel"),
    ("input? a", "lower case"),
    ("  INPUT? A  ", "leading and trailing whitespace"),
    ("INP?A", "short form, no space"),
]

CC34_BURST_COMMAND = "INPUT? A"
CC34_BURST_N = 10


# -- loop addressing ----------------------------------------------------
#
# THE OPEN QUESTION FROM THE 17 Sep 2026 RUNS.
#
# On the lab unit (Model 34, Rev 3.03A, firmware 3.03, hardware A) EVERY
# 'LOOP <n>:...?' query timed out - all eighteen of them, on loops 1, 2
# and 3, including the documented LOOP 1:HTRREAD? and its short form
# LOOP 1:HTRR?. So did CONTROL?. Two identical runs, twenty minutes
# apart, agreed exactly.
#
# It is not a parser-shape problem: 'PIDTABLE 1:NENTRY?' has the same
# <KEYWORD> <number>:<SUBKEY>? shape and answered fine. It is not a
# wedged bus either: queries either side of the LOOP block answered
# normally. And it is not that the loops are idle - SYSTEM:LOOP? answered
# 'OFF' and HEATER:AUTOTUNE:STATUS? answered 'Idle'.
#
# What DID answer points at the cause. The autotune commands are the one
# place the manual spells the output channel out: "<oc> is the output
# channel to tune and may be either HEATER or AOUT". 'HEATER:AUTOTUNE:
# STATUS?' answered. And the manual contradicts its own LOOP chapter in
# two places - it calls the ramp query "the HEATER:RAMP? Command" (p.64)
# and gives 'AOUT: MODE HTR' as the worked example for what it documents
# as 'LOOP 2:MODE' (p.165).
#
# So the hypothesis this section tests is that on this firmware the
# control loops are addressed by NAME - HEATER for loop 1, AOUT for
# loop 2 - and 'LOOP <n>:' is a different model's or a different
# firmware's spelling.
#
# It matters a great deal: every setpoint, PID, range and heater command
# in T_Control_CC34_DirectControl_GUI.py was written 'LOOP <n>:' (it has
# addressed the loops by name since its v1.4).
#
# The section short-circuits. It asks 'HEATER:SETPT?' first; if that
# answers, it sweeps the HEATER/AOUT family and skips the LOOP spelling
# variants, and vice versa - so it is quick when something works and
# only slow when everything is refused.
CC34_LOOP_PROBE = "HEATER:SETPT?"

CC34_LOOP_BY_NAME = [
    ("HEATER:SETPT?", "loop 1 setpoint"),
    ("HEATER:TYPE?", "loop 1 control type"),
    ("HEATER:SOURCE?", "loop 1 controlling input"),
    ("HEATER:RANGE?", "loop 1 heater range"),
    ("HEATER:LOAD?", "loop 1 heater load resistance"),
    ("HEATER:RATE?", "loop 1 ramp rate"),
    ("HEATER:RAMP?", "the manual calls this 'the HEATER:RAMP? Command'"),
    ("HEATER:PGAIN?", "loop 1 P"),
    ("HEATER:IGAIN?", "loop 1 I (SECONDS on a Cryo-con; larger is SLOWER)"),
    ("HEATER:DGAIN?", "loop 1 D"),
    ("HEATER:HTRREAD?", "loop 1 heater read-back - the one PICA needs"),
    ("HEATER:OUTPWR?", "the older mnemonic, under the name prefix"),
    ("HEATER:PMANUAL?", "loop 1 manual output power"),
    ("HEATER:MAXPWR?", "loop 1 maximum power"),
    ("HEATER:MAXSET?", "loop 1 maximum setpoint"),
    ("HEATER:TABLEIX?", "loop 1 PID table index"),
    ("HEATER:NAME?", "loop 1 name string"),
    ("AOUT:SETPT?", "loop 2 setpoint"),
    ("AOUT:TYPE?", "loop 2 control type"),
    ("AOUT:MODE?", "the manual's worked example is 'AOUT: MODE HTR'"),
    ("AOUT:HTRREAD?", "loop 2 output read-back"),
    # Added in v1.2. The Direct Control window polls these, but no lab run
    # had asked them. Each one the unit refuses freezes that window for a
    # full 10 s timeout when polling starts, so it is worth knowing which.
    ("AOUT:OUTPWR?", "loop 2 output power - polled by Direct Control"),
    ("AOUT:SOURCE?", "loop 2 controlling input - polled by Direct Control"),
    ("AOUT:RATE?", "loop 2 ramp rate - polled by Direct Control"),
    ("AOUT:RAMP?", "loop 2 ramp status - polled by Direct Control"),
    ("AOUT:PGAIN?", "loop 2 P - polled by Direct Control"),
    ("AOUT:IGAIN?", "loop 2 I - polled by Direct Control"),
    ("AOUT:DGAIN?", "loop 2 D - polled by Direct Control"),
    ("AOUT:PMANUAL?", "loop 2 manual output power"),
]

CC34_LOOP_SPELLINGS = [
    ("LOOP 1:SETPT?", "the spelling the manual's LOOP chapter documents"),
    ("LOOP1:SETPT?", "no space after the keyword"),
    ("LOOP 1::SETPT?", "the manual's own Query Syntax line uses '::' twice"),
    ("LOOP:SETPT?", "no loop number at all"),
    ("LOOP 0:SETPT?", "zero-based loop numbering"),
    ("LOO 1:SETPT?", "short form of the keyword"),
    ("LOOP 1:SETP?", "short form of the sub-mnemonic"),
    ("CONTROL?", "are the loops engaged - also timed out on 17 Sep"),
    ("CONT?", "its short form"),
]

# Odds and ends the 17 Sep runs left hanging. All cheap, all queries.
CC34_LOOSE_ENDS = [
    ("PIDTABLE? 0", "PIDTABLE? 1 answered 'PID Table 2' - off by one?"),
    ("PIDTABLE? 2", "so what does table 2 call itself?"),
    ("RELAYS? 0", "RELAYS? 1 answered and RELAYS? 2 timed out"),
    ("RELAYS?", "with no index at all"),
    ("SYSTEM:LINEF?", "SYSTEM:LINEFREQ? timed out; try the short form"),
    ("SYSTEM:HOME?", "documented as set-only, like SYSTEM:REMOTE was"),
    ("INPUT A:SENP?", "short form of the SENPR? that timed out"),
]

# Deep sections. Each is off by default because each costs real time.
CC34_NOISE_SAMPLES = 30             # repeated reads for resolution/noise
CC34_UPDATE_RATE_SECONDS = 6.0      # how long to watch for a value change
CC34_SOAK_QUERIES = 200             # soak-test length
CC34_DROPOUT_ROUNDS = 150           # four-channel rounds, ~0.4 s each
CC34_TIMEOUT_LADDER_MS = (3000, 1000, 500, 200, 100, 50)
CC34_TIMEOUT_LADDER_TRIES = 5

# A shorter VISA timeout while the survey runs. A command this firmware
# does not know costs one whole timeout, and there are a dozen of those;
# at the normal 10 s the survey would be minutes of dead air.
CC34_SURVEY_TIMEOUT_MS = 3000

# CALCUR? is deliberately NOT sent. It returns a whole curve block - a
# header plus up to 200 points - and one query() reads one line, leaving
# the rest queued on the bus and desynchronising every reply after it.
# That is not a thing to do to a controller running an experiment. Curve
# contents have their own read-only window: Sensor_Curve_Viewer_CC34_GUI.
CC34_NOT_SENT = [
    ("CALCUR? <ix>",
     "returns a multi-line curve block; one query() would leave the rest "
     "on the bus. Use Sensor_Curve_Viewer_CC34_GUI.py instead."),
    ("*RST, *CLS, CONTROL, STOP, SYSTEM:NVSAVE",
     "writes, and *RST on a Cryo-con is a ~15 s hardware reset. The "
     "survey has no write path at all - only the two opt-in Advanced "
     "tests write, and only the commands in CC34_ALLOWED_WRITES."),
    ("SENTYPE <ix>:NAME <name>, CALCUR <n>, INPUT <ch>:SENIX <ix>",
     "writes. Curve loading belongs to Sensor_Curve_Loader_CC34_GUI.py, "
     "which asks before it changes anything."),
]

# The optional deep sections, as (key, label, rough cost, default).
CC34_DEEP_SECTIONS = [
    ("loops", "Loop addressing - why LOOP <n>: does not answer",
     "~20 s, or ~90 s if nothing answers", False),
    ("noise", "Reading resolution and short-term noise",
     f"{CC34_NOISE_SAMPLES} reads, ~5 s", False),
    ("update", "How often the reading actually changes",
     f"~{CC34_UPDATE_RATE_SECONDS:.0f} s", False),
    ("timeout", "Lowest VISA timeout this unit answers within",
     f"{len(CC34_TIMEOUT_LADDER_MS)} steps, ~15 s", False),
    ("syntax", "How much SCPI syntax sloppiness the parser forgives",
     f"{len(CC34_SYNTAX_VARIANTS)} variants, ~10 s", False),
    ("scan", "Cost of reading all four channels round-robin",
     "10 rounds, ~5 s", False),
    ("soak", "Soak test",
     f"{CC34_SOAK_QUERIES} queries, ~{CC34_SOAK_QUERIES * 0.1:.0f} s", False),
    ("dropouts", "Sensor dropouts on all four inputs (loose contact)",
     f"{CC34_DROPOUT_ROUNDS} rounds, ~{CC34_DROPOUT_ROUNDS * 0.4:.0f} s",
     False),
]


# ===============================================================================
# WHAT IS VERIFIED, AND WHAT IS STILL TO CHECK
# ===============================================================================
#
# The state of knowledge about the lab Model 34 (Rev 3.03A), as of
# 23 Dec 2026. "VERIFIED" means a saved log from the instrument shows it;
# a manual page on its own never counts, because this firmware refuses
# documented commands and accepts undocumented ones.
#
# Sources: seven diagnostic runs (17 and 25 Sep 2026) and one dielectric
# scan (21 Oct 2026). All of them only READ. No PICA log yet contains a
# write to a control loop, so every heater command is still unproven.
#
# When a lab run settles an entry, move it to VERIFIED with the date.
# Printed by the Checklist button and at the end of every survey.
#
# In this lab the Cryocon is mostly a thermometer for the PPMS probes and is
# not expected to heat. Everything under "BY HAND" and the two writing tests
# only matter if that changes; plain temperature logging needs none of them.
CC34_CHECKLIST_VERSION = "1.2, 23 Dec 2026"
CC34_VERIFICATION = [
    # -- (state, what, evidence or how to check) --
    ("VERIFIED", "INPUT? A-D, UNITS?, SENIX?, NAME?, alarm queries",
     "all seven runs. A reading is a plain number with six decimals"),
    ("VERIFIED", "'-------' and '.......' are how a bad sensor reads",
     "25 Sep and 21 Oct. Programs log NaN and carry on"),
    ("VERIFIED", "Loops answer by NAME: HEATER is loop 1, AOUT is loop 2",
     "25 Sep. Every LOOP <n>: query and CONTROL? is refused"),
    ("VERIFIED", "HEATER:OUTPWR? is the heater read-back that answers",
     "25 Sep and 21 Oct - but only ever seen at 0, with the loops off"),
    ("VERIFIED", "SYSTEM:LOOP? says whether the loops are engaged",
     "all seven runs - but only ever seen OFF, never ON"),
    ("VERIFIED", "*OPC? answers 1 whether or not STOP was sent",
     "all seven runs answered 1 and none had sent STOP, so *OPC? = 1 does "
     "not show that STOP worked. SYSTEM:LOOP? = OFF does"),
    ("VERIFIED", "Over-temperature cut-out was ON: input A, 310 K",
     "17 and 25 Sep. The loop 1 setpoint was 330 K, above that trip"),
    ("VERIFIED", "Bus timing: replies in ~10 ms, 10 new readings a second",
     "17 and 25 Sep. 200 of 200 reads answered in each soak test"),

    ("TEST HERE", "STOP disengages the loops",
     "never sent in any log. It is the 400 K kill in the dielectric "
     "T-scan. Advanced > STOP test, with 'Arm loop 1' ticked"),
    ("TEST HERE", "Loop settings arrive: P, I, D, rate, setpoint, type, "
     "range, manual power",
     "never written in any log. Direct Control sends exactly these. "
     "Advanced > Settings test"),
    ("TEST HERE", "SYSTEM:HTRREAD?, the documented heater current",
     "never asked before v1.2. In the core survey"),
    ("TEST HERE", "Which AOUT (loop 2) queries answer",
     "only SETPT?, TYPE? and MODE? were asked. Tick 'Loop addressing'"),
    ("TEST HERE", "Loose sensor contact",
     "21 Oct: input A read 312 K, then no reading for the rest of the "
     "run. Tick 'Sensor dropouts' and move the cable"),

    ("BY HAND", "Does a ramp start from the present temperature?",
     "small step (5 K, 1 K/min, lowest range). Watch SETPT? and the heater"),
    ("BY HAND", "Ramped setpoint sent BEFORE engaging: ramp, or jump?",
     "the manual (p. 63) starts a ramp only when the setpoint CHANGES "
     "after Control is pressed, so engaging afterwards may go straight to "
     "the target. Until checked: engage first at the present temperature, "
     "then send the ramped setpoint"),
    ("BY HAND", "HEATER:OUTPWR? against the front panel, heater running",
     "it has only been seen at 0. Compare at 5 to 10 % on the lowest range"),
    ("BY HAND", "Does the over-temperature cut-out drop the heater?",
     "the manual says it does (p. 215). Set the trip just above the "
     "present temperature, on the lowest range, and note whether the "
     "loops have to be engaged again by hand"),
    ("BY HAND", "Does a failed control sensor drop the heater?",
     "the manual says the loops disengage and stay off (p. 215), except in "
     "Manual mode, where nothing watches the sensor. Unplug the control "
     "sensor with the lowest range engaged"),
    ("BY HAND", "Loop 2 (AOUT) as a second heater",
     "it was found in heater mode at 100 K. CONTROL engages BOTH loops, "
     "so set loop 2 to Off unless it is wired and wanted"),
]


# ===============================================================================
# ADVANCED TESTS - THE ONLY PART OF THIS PROGRAM THAT WRITES
# ===============================================================================
#
# Everything above is read-only and stays that way: CryoconLink has no
# write() and CryoconSurvey has no write path, both enforced by
# tests/test_cryocon_diagnostics.py. This section is separate, off by
# default, and asks for typed confirmation before it sends anything.
#
# It exists because two questions cannot be answered any other way. The
# second (do the loop settings arrive?) is CryoconSettingsTest, below.
#
# THE FIRST QUESTION: does STOP actually do anything on this controller?
#
# STOP is the 400 K safety kill in
# Temprature_Scan_Passive_CC34_E4980A_GUI.py (CRYOCON_STOP_COMMAND) and the
# "disengage loops at Start" checkbox. It is a WRITE, and it returns
# nothing, so a read-only survey cannot test it. Until 2026-09-25 the whole
# LOOP subsystem was silent on this unit, which raised the real possibility
# that the kill switch had never done anything at all.
#
# STOP answers nothing, so it can only be judged by its EFFECT: read the
# loop state, send STOP once, read the same state again, compare. That
# became possible only when the name form was settled, because
# HEATER:TYPE? and AOUT:TYPE? are what "the loops are engaged" is read from.

# The 400 K safety kill, spelled exactly as
# Temprature_Scan_Passive_CC34_E4980A_GUI.py spells it. Named here rather
# than written inline so the two cannot drift apart: a test that verifies a
# different string from the one the measurement module sends is worthless.
CC34_STOP_COMMAND = "STOP"

# Read before and after. All queries. These are what "engaged" is read
# from, so they are what a working STOP has to change.
CC34_STOP_STATE_PROBES = [
    ("SYSTEM:LOOP?", "master loop enable - the clearest single indicator"),
    ("HEATER:TYPE?", "loop 1 control type. It is a setting, not a state: "
                     "it read RAMPT while SYSTEM:LOOP? was OFF"),
    ("HEATER:OUTPWR?", "loop 1 output power, percent"),
    ("HEATER:PMANUAL?", "loop 1 manual power - arming sets it to 0, so it "
                        "has to be put back"),
    ("HEATER:SETPT?", "loop 1 setpoint - recorded so it can be put back"),
    ("HEATER:RANGE?", "loop 1 heater range - recorded for the same reason"),
    ("AOUT:TYPE?", "loop 2 control type"),
    ("AOUT:SETPT?", "loop 2 setpoint"),
    ("INPUT? A", "channel A, so the log says how warm it was at the time"),
    ("*OPC?", "what the dielectric T-scan takes as proof that STOP worked. "
              "If it reads 1 before STOP as well, it proves nothing"),
    ("OVERTEMP:TEMP?", "a reading above this trip can stop CONTROL from "
                       "engaging, which would make the test inconclusive"),
]

# Arming, for the case where the loops are already off and STOP therefore
# has nothing to disengage - the likely case, since SYSTEM:LOOP? read OFF on
# 2026-09-25. Manual mode at ZERO per cent: the loop counts as engaged so
# STOP has something to act on, but the heater is commanded to no power at
# all. Least invasive way to give STOP a job. Still a write, so it is a
# separate opt-in from the STOP test itself.
CC34_STOP_ARM_COMMANDS = [
    ("HEATER:PMANUAL 0", "manual output power to ZERO first, so engaging "
                         "the loop cannot heat anything"),
    ("HEATER:TYPE Man", "loop 1 to manual mode at that zero power"),
    ("AOUT:TYPE Off", "loop 2 off: CONTROL engages BOTH loops, and loop 2 "
                      "was found in heater mode with a 100 K setpoint"),
    ("CONTROL", "engage the enabled loops - now STOP has something to do"),
]

# What must read back before CONTROL may be sent. This firmware ignores a
# command it does not take and says nothing, so an ignored 'TYPE Man' would
# leave loop 1 in its old mode (RAMPT at 330 K on 25 Sep 2026) and CONTROL
# would then heat. No matching read-back, no CONTROL.
CC34_STOP_ARM_CHECKS = [
    ("HEATER:PMANUAL?", "0"),
    ("HEATER:TYPE?", "Man"),
    ("AOUT:TYPE?", "Off"),
]

# Every command this program is allowed to write, ever. The gate below
# refuses anything else, so the blast radius of the advanced tests is this
# list and nothing more. Restore commands are matched by prefix because
# their value comes from the instrument.
CC34_ALLOWED_WRITES = ("STOP", "CONTROL", "HEATER:PMANUAL ", "HEATER:TYPE ",
                       "HEATER:SETPT ", "HEATER:RANGE ", "HEATER:PGAIN ",
                       "HEATER:IGAIN ", "HEATER:DGAIN ", "HEATER:RATE ",
                       "AOUT:TYPE ", "AOUT:SETPT ")

# The only writes that may contain a ';'. These are the three combined
# commands T_Control_CC34_DirectControl_GUI.py really sends (set_pid,
# set_setpoint_immediate, set_setpoint_with_ramp), so the settings test has
# to send the same thing. Matched whole, with numbers only, so nothing else
# can be chained on.
_CC34_NUM = r"\d+(?:\.\d+)?"
CC34_ALLOWED_COMBINED = (
    re.compile(rf"HEATER:PGAIN {_CC34_NUM};IGAIN {_CC34_NUM};"
               rf"DGAIN {_CC34_NUM}"),
    re.compile(rf"HEATER:TYPE PID;SETPT {_CC34_NUM}"),
    re.compile(rf"HEATER:RATE {_CC34_NUM};TYPE RampP;SETPT {_CC34_NUM}"),
)

# How long to let the instrument act before reading the state back. STOP is
# a front-panel-level action, and the display filter (SYSTEM:DISTC, 0.5 s on
# the lab unit) also smooths what INPUT? reports.
CC34_STOP_SETTLE_S = 2.0


class CryoconWriteGate:
    """The one place this program can put a write on the bus.

    Deliberately NOT a method on CryoconLink. That class has no write() and
    keeps none: a write path that exists on the object every read goes
    through is a write path that gets called by mistake. Reaching a write
    here means constructing this gate on purpose.

    Every command is checked against CC34_ALLOWED_WRITES first, so *RST
    (a ~15 s hardware reset on a Cryo-con), *CLS, SYSTEM:NVSAVE and CALCUR
    cannot be sent from this program even by a coding mistake.
    """

    def __init__(self, link):
        self.link = link
        self.sent = []

    @staticmethod
    def is_allowed(command):
        raw = str(command)
        if any(ch in raw for ch in ("\n", "\r")):
            return False
        if ";" in raw:
            return any(p.fullmatch(raw) for p in CC34_ALLOWED_COMBINED)
        text = raw.strip()
        return any(text == allowed.strip() if allowed.endswith(" ") is False
                   else text.startswith(allowed)
                   for allowed in CC34_ALLOWED_WRITES)

    def send(self, command):
        """Write one allowed command. Raises ValueError on anything else."""
        text = str(command).strip()
        if not self.is_allowed(text):
            raise ValueError(
                f"{text!r} is not in this program's allowed-write list. "
                "The advanced tests may send only "
                f"{', '.join(CC34_ALLOWED_WRITES)}.")
        self.link.write_once(text)
        self.sent.append(text)
        return text


class CryoconStopTest:
    """Reads the loop state, writes STOP once, reads it back, and says
    whether STOP did anything.

    Pushes ('line', text) / ('done', verdict) onto a queue, exactly like
    CryoconSurvey, and touches no Tk object for the same reason: a worker
    thread that calls into Tk raises 'main thread is not in main loop' the
    moment the main thread leaves mainloop(), and the message is lost.

    `arm` is passed in rather than read from a widget, so a checkbox cannot
    change under the worker mid-run.
    """

    def __init__(self, link, out_queue, stop_event, arm=False):
        self.link = link
        self.queue = out_queue
        self.stop = stop_event
        self.arm = bool(arm)
        self.gate = CryoconWriteGate(link)
        self.before = {}
        self.after = {}
        self.armed_state = {}
        self.verdict = None
        self.armed = False          # True from CONTROL until the loops are
                                    # seen OFF: decides what clean-up is safe

    # -- output --

    def _emit(self, text=""):
        self.queue.put(("line", text))

    def _heading(self, title):
        self._emit("")
        self._emit(f"--- {title} " + "-" * max(0, 72 - len(title)))

    # -- bus --

    def _ask(self, command):
        """One query for a decision or a read-back: the reply, or "" when
        there is none."""
        try:
            return str(self.link.query(command)).strip()
        except Exception:
            return ""

    @staticmethod
    def _same(reply, wanted):
        """Does a read-back match what was written? '330.000000K' is 330,
        'RAMPP' is RampP; anything unreadable is a mismatch."""
        reply, wanted = str(reply).strip(), str(wanted).strip()
        if not reply:
            return False
        if reply.upper() == wanted.upper():
            return True
        try:
            want = float(wanted)
            have = parse_cryocon_number(reply.rstrip("%"), "read-back")
        except (ValueError, CryoconStatusError):
            return False
        return abs(have - want) <= max(1e-3, 1e-4 * abs(want))

    def _loops_off(self):
        """Loops OFF, as SYSTEM:LOOP? reports them. No answer is not OFF."""
        return self._ask("SYSTEM:LOOP?").upper() in ("OFF", "0")

    def _read_state(self, into, label):
        """Every state probe, recorded. A probe that fails IS a result."""
        for command, note in CC34_STOP_STATE_PROBES:
            if self.stop.is_set() and not self.armed:
                return
            try:
                raw = self.link.query(command)
                verdict = "OK" if str(raw).strip() else "EMPTY"
            except Exception as exc:
                raw = f"{type(exc).__name__}: {exc}"
                verdict = ("TIMEOUT" if "TMO" in raw or "imeout" in raw
                           else "ERROR")
            into[command] = (verdict, str(raw).strip())
            flag = "  " if verdict == "OK" else "XX"
            self._emit(f" {flag} {command:<18} {verdict:<8} "
                       f"{str(raw).strip()!r}")
            if note and label == "before":
                self._emit(f"                        -- {note}")

    def _write(self, command, note=""):
        """Send one write through the gate, and say so in the log.

        A failed write is reported and the run continues: what matters
        afterwards is the record of what was attempted.
        """
        try:
            self.gate.send(command)
            self._emit(f" -> WROTE  {command}")
        except Exception as exc:
            self._emit(f" XX WRITE FAILED  {command}  "
                       f"({type(exc).__name__}: {exc})")
        if note:
            self._emit(f"                        -- {note}")

    def _put_back(self, recipe):
        """Leave the controller as it was found, or say why it was not.

        Runs on every way out, the Stop button and a fault included. If the
        loops are not known to be OFF nothing is restored: putting the old
        mode and setpoint back into an ENGAGED loop would start it heating
        towards them (330 K on the lab unit).
        """
        self._heading("Restoring the state read at the start")
        if self.armed and not self._loops_off():
            self._write(CC34_STOP_COMMAND, "clean-up: this test engaged the "
                                           "loops, so it must not leave them on")
            time.sleep(CC34_STOP_SETTLE_S)
        if not self._loops_off():
            self._emit("  THE LOOPS ARE NOT CONFIRMED OFF, so nothing is")
            self._emit("  restored: the old setpoint in an engaged loop would")
            self._emit("  heat.")
            if self.armed:
                self._emit("")
                self._emit("  THIS TEST ENGAGED THEM. PRESS Stop ON THE CRYOCON")
                self._emit("  FRONT PANEL NOW, check that it shows OFF, then set")
                self._emit("  the values listed above by hand.")
            return False
        self.armed = False
        if not recipe:
            self._emit("  Nothing readable to restore.")
            return True
        wrong = []
        for line in recipe:
            self._write(line)
            mnemonic, value = line.split(" ", 1)
            back = self._ask(f"{mnemonic}?")
            if not self._same(back, value):
                wrong.append(f"{line}   (reads back {back!r})")
        self._emit("")
        if wrong:
            self._emit("  NOT RESTORED - set these on the front panel:")
            for line in wrong:
                self._emit(f"    {line}")
        else:
            self._emit("  Every setting reads back as it was found.")
        self._emit("  CONTROL is deliberately NOT sent: re-engaging a")
        self._emit("  heater loop is not something a test should do")
        self._emit("  behind you. If the loops were engaged when you")
        self._emit("  started, engage them yourself.")
        return not wrong

    def _restore_recipe(self, state):
        """The commands that put this controller back as it was found.

        Printed BEFORE anything is written, so that if the run is
        interrupted - a crash, a closed window, a pulled cable - the log
        already contains what is needed to undo it.
        """
        wanted = [
            ("HEATER:SETPT?", "HEATER:SETPT {}"),
            ("HEATER:RANGE?", "HEATER:RANGE {}"),
            ("HEATER:PMANUAL?", "HEATER:PMANUAL {}"),
            ("HEATER:TYPE?", "HEATER:TYPE {}"),
            ("AOUT:SETPT?", "AOUT:SETPT {}"),
            ("AOUT:TYPE?", "AOUT:TYPE {}"),
        ]
        lines = []
        for probe, template in wanted:
            verdict, raw = state.get(probe, ("MISSING", ""))
            if verdict != "OK" or not raw:
                continue
            value = raw.rstrip("%")
            # Setpoints come back with their unit attached ('330.000000K');
            # the SET form does not take one.
            if probe.endswith("SETPT?") and value and value[-1].isalpha():
                value = value[:-1]
            if value:
                lines.append(template.format(value))
        return lines

    @staticmethod
    def _looks_engaged(state):
        """Is a control loop engaged, as far as the replies can say?

        SYSTEM:LOOP? is trusted first: it is the one probe that speaks
        directly to "are the loops running". Falling back to the TYPE
        fields, anything other than Off on either loop counts as engaged.
        """
        master = state.get("SYSTEM:LOOP?", ("", ""))[1].strip().upper()
        if master in ("ON", "1"):
            return True
        if master in ("OFF", "0"):
            return False
        types = [state.get(f"{name}:TYPE?", ("", ""))[1].strip().upper()
                 for name in ("HEATER", "AOUT")]
        return any(kind and kind not in ("OFF",) for kind in types)

    # -- the run --

    def run(self):
        try:
            self._run()
        except Exception:
            # Formatted HERE, on the thread where the exception is live.
            self._emit("")
            self._emit("TEST ABORTED - unexpected fault:")
            for line in traceback.format_exc().splitlines():
                self._emit("    " + line)
            try:
                if self.gate.sent:
                    self._put_back(self._restore_recipe(self.before))
            except Exception as exc:
                self._emit(f"  Clean-up failed too: {exc}")
            self._emit("")
            self._emit("Check the front panel before walking away. The restore")
            self._emit("recipe is printed above.")
            self.queue.put(("done", "ABORTED"))

    def _run(self):
        self._emit("=" * 78)
        self._emit("ADVANCED TEST - DOES 'STOP' ACTUALLY DO ANYTHING?")
        self._emit("=" * 78)
        self._emit(f"Started        : {datetime.now():%Y-%m-%d %H:%M:%S}")
        self._emit(f"VISA address   : {self.link.address}")
        self._emit(f"*IDN?          : {self.link.idn}")
        self._emit(f"Arm loop first : {'YES' if self.arm else 'no'}")
        self._emit("")
        self._emit("THIS TEST WRITES. Everything else in this program is")
        self._emit("read-only; this section is not. It sends STOP, which")
        self._emit("disengages every control loop and drops the heater.")
        self._emit("")
        self._emit("Allowed writes, and nothing else can be sent:")
        self._emit(f"  {', '.join(CC34_ALLOWED_WRITES)}")
        self._emit("")
        self._emit("STOP returns nothing, so it cannot be judged by its")
        self._emit("reply - only by its effect. The loop state is read")
        self._emit("before and after and compared.")

        self._heading("Loop state BEFORE")
        self._read_state(self.before, "before")
        if self.stop.is_set():
            self.queue.put(("done", "STOPPED"))
            return

        recipe = self._restore_recipe(self.before)
        self._heading("How to put this controller back as it was found")
        if recipe:
            self._emit("  Printed before anything is written, so this log is")
            self._emit("  a complete record even if the run is interrupted.")
            self._emit("")
            for line in recipe:
                self._emit(f"    {line}")
            self._emit("")
            self._emit("  Then CONTROL to re-engage, if it was engaged.")
        else:
            self._emit("  Nothing readable to restore - the state probes")
            self._emit("  above did not answer. Read the front panel before")
            self._emit("  going further.")

        engaged = self._looks_engaged(self.before)
        self._heading("Is there anything for STOP to do?")
        self._emit(f"  Loops look {'ENGAGED' if engaged else 'IDLE'} before "
                   "the test.")
        if not engaged and not self.arm:
            self._emit("")
            self._emit("  The loops are already idle, so STOP changing")
            self._emit("  nothing would prove nothing. Tick 'Arm loop 1")
            self._emit("  safely first' to give STOP something to disengage:")
            self._emit("  manual mode at ZERO per cent, which engages the")
            self._emit("  loop without commanding any heater power.")

        if self.arm:
            self._heading("Arming loop 1 - manual mode, ZERO power")
            refused = self._arm_loop_1()
            if refused:
                self._heading("VERDICT")
                self._emit(f"  {refused}")
                self._emit("  So STOP still has nothing to act on, and this")
                self._emit("  test cannot decide anything.")
                self._put_back(recipe)
                self.verdict = ("STOPPED" if self.stop.is_set()
                                else "INCONCLUSIVE - arming failed")
                self._signature()
                self.queue.put(("done", self.verdict))
                return

        self._heading("Sending STOP - once")
        self._write(CC34_STOP_COMMAND,
                    "the 400 K safety kill in the passive dielectric scan")
        time.sleep(CC34_STOP_SETTLE_S)

        self._heading("Loop state AFTER")
        self._read_state(self.after, "after")

        # Compare against the state STOP was actually given to act on. With
        # arming, that is the armed state, not the state found at the start:
        # comparing before/after there would print "nothing changed" directly
        # under a verdict of STOP WORKS, because arming and STOP cancel out.
        reference = self.armed_state if self.arm else self.before
        reference_label = "armed" if self.arm else "before"

        self._heading(f"What changed ({reference_label} -> after)")
        changed = []
        for command, _note in CC34_STOP_STATE_PROBES:
            if command == "INPUT? A":
                continue            # the temperature moves on its own
            was = reference.get(command, ("MISSING", ""))
            now = self.after.get(command, ("MISSING", ""))
            mark = "  "
            if was != now:
                changed.append(command)
                mark = "=>"
            self._emit(f" {mark} {command:<18} {was[1]!r}  ->  {now[1]!r}")
        if self.arm:
            self._emit("")
            self._emit("  Compared against the ARMED state, which is what")
            self._emit("  STOP was given to act on. The state found at the")
            self._emit("  very start is in the first table above.")

        was_engaged = self._looks_engaged(reference)
        now_engaged = self._looks_engaged(self.after)

        self._heading("VERDICT")
        if was_engaged and not now_engaged:
            self.verdict = "STOP WORKS"
            self._emit("  STOP WORKS on this controller. The loops were")
            self._emit("  engaged and STOP disengaged them.")
            self.armed = False
            self._emit("")
            self._emit("  So the 400 K kill in")
            self._emit("  Temprature_Scan_Passive_CC34_E4980A_GUI.py is real")
            self._emit("  protection, and the 'disengage loops at Start' box")
            self._emit("  does what it says.")
        elif was_engaged and now_engaged:
            self.verdict = "STOP DID NOTHING"
            self._emit("  STOP DID NOTHING. The loops were engaged before")
            self._emit("  and they are still engaged after.")
            self._emit("")
            self._emit("  THIS IS A SAFETY FINDING. The 400 K kill switch in")
            self._emit("  Temprature_Scan_Passive_CC34_E4980A_GUI.py writes")
            self._emit(f"  '{CC34_STOP_COMMAND}' and nothing else. If that")
            self._emit("  command does not disengage the loops, an overheat")
            self._emit("  is NOT being stopped by software. Do not rely on")
            self._emit("  it. The instrument's own OVERTEMP - a hardware")
            self._emit("  disconnect - and the front panel are the real")
            self._emit("  protection until this is fixed.")
        elif not was_engaged:
            self.verdict = "INCONCLUSIVE - nothing was engaged"
            self._emit("  INCONCLUSIVE. Nothing was engaged before STOP, so")
            self._emit("  STOP changing nothing says nothing about whether")
            self._emit("  STOP works.")
            self._emit("")
            self._emit("  Run it again with 'Arm loop 1 safely first'.")
        else:
            self.verdict = "UNCLEAR"
            self._emit("  UNCLEAR - the state probes did not give a clean")
            self._emit("  before/after picture. Read the table above.")

        self._emit("")
        if changed:
            self._emit(f"  {len(changed)} state probe(s) changed: "
                       f"{', '.join(changed)}")
        else:
            self._emit("  Not one state probe changed.")

        self._put_back(recipe)
        self._signature()
        self.queue.put(("done", self.verdict))

    def _signature(self):
        """The last lines of the log: every write that was made."""
        self._emit("")
        self._emit(f"Writes sent ({len(self.gate.sent)}): "
                   f"{', '.join(self.gate.sent) or 'none'}")
        self._emit(f"Finished       : {datetime.now():%Y-%m-%d %H:%M:%S}")
        self._emit("=" * 78)

    def _arm_loop_1(self):
        """Engage loop 1 in manual mode at zero power, with loop 2 off.

        Returns "" when armed, or the reason it was not. CONTROL is sent
        only after the settings before it have READ BACK as written; see
        CC34_STOP_ARM_CHECKS for why.
        """
        for command, note in CC34_STOP_ARM_COMMANDS:
            if self.stop.is_set():
                return "Stopped by the operator before the loops were engaged."
            if command == "CONTROL":
                for probe, wanted in CC34_STOP_ARM_CHECKS:
                    reply = self._ask(probe)
                    if not self._same(reply, wanted):
                        return (f"NOT ARMED: {probe} reads {reply!r}, not "
                                f"{wanted!r}, so CONTROL was not sent.")
                self._emit("    Read back as written: zero power, manual mode, "
                           "loop 2 off.")
                self.armed = True       # before the write: it may arrive
                                        # even if the call reports a fault
            self._write(command, note)
        time.sleep(CC34_STOP_SETTLE_S)
        self._emit("")
        self._emit("  State after arming:")
        self._read_state(self.armed_state, "armed")
        if not self._looks_engaged(self.armed_state):
            return ("ARMING DID NOT TAKE: CONTROL did not engage the loops. If "
                    "that is not the over-temperature cut-out, PICA cannot "
                    "drive this controller at all.")
        return ""


# ---- the second advanced test ------------------------------------------
#
# THE QUESTION: do the loop settings PICA writes actually arrive?
#
# Every loop command in T_Control_CC34_DirectControl_GUI.py was moved to the
# name form in its v1.4, on the strength of QUERIES that answered. No log
# contains a single loop WRITE, and a write this firmware does not take is
# ignored without a word, so "SENT ... completed" in that window proves
# nothing yet. This writes each setting once, reads it back, and restores it.
#
# Safe because it runs only while SYSTEM:LOOP? reads OFF, checks that again
# after every write, and never sends CONTROL.
CC34_SETTINGS_PROBES = [
    ("HEATER:PGAIN?", "loop 1 P"),
    ("HEATER:IGAIN?", "loop 1 I, seconds"),
    ("HEATER:DGAIN?", "loop 1 D"),
    ("HEATER:RATE?", "loop 1 ramp rate"),
    ("HEATER:SETPT?", "loop 1 setpoint"),
    ("HEATER:RANGE?", "loop 1 heater range"),
    ("HEATER:PMANUAL?", "loop 1 manual power"),
    ("HEATER:TYPE?", "loop 1 control type"),
    ("AOUT:SETPT?", "loop 2 setpoint"),
    ("AOUT:TYPE?", "loop 2 control type"),
]
CC34_SETTINGS_SETTLE_S = 0.5
CC34_LOW_RANGES = ("0.05W", "0.5W", "0.03W", "0.3W")    # 50 ohm, then 25


class CryoconSettingsTest(CryoconStopTest):
    """Writes each loop setting once with the loops OFF, reads it back and
    puts it back. Uses the STOP test's gate, log and clean-up."""

    def _restore_recipe(self, state):
        lines = []
        for probe, _note in CC34_SETTINGS_PROBES:
            verdict, raw = state.get(probe, ("MISSING", ""))
            if verdict != "OK" or not raw:
                continue
            value = raw
            if probe.endswith(("SETPT?", "PMANUAL?")):
                value = raw.rstrip("%KCFVO ")
            lines.append(f"{probe[:-1]} {value}")
        return lines

    @staticmethod
    def _other(value, step, low, high):
        """A nearby value that is different and still in range."""
        new = value + step if value + step <= high else value - step
        return round(min(max(new, low), high), 3)

    def _cases(self):
        """(what, command, [(query, expected), ...]) from what was read."""
        def num(probe):
            return parse_cryocon_number(self.before[probe][1], probe)

        cases = []
        try:
            p, i, d = (self._other(num(f"HEATER:{k}GAIN?"), 1, 0, 1000)
                       for k in "PID")
            cases.append(("P, I and D", f"HEATER:PGAIN {p};IGAIN {i};DGAIN {d}",
                          [("HEATER:PGAIN?", p), ("HEATER:IGAIN?", i),
                           ("HEATER:DGAIN?", d)]))
        except (KeyError, ValueError):
            pass
        try:
            first = self._other(num("HEATER:SETPT?"), -1, 1, 1000)
            second = self._other(first, -1, 1, 1000)
            rate = self._other(num("HEATER:RATE?"), 0.5, 0.1, 100)
            cases.append(("setpoint without a ramp",
                          f"HEATER:TYPE PID;SETPT {first}",
                          [("HEATER:TYPE?", "PID"), ("HEATER:SETPT?", first)]))
            cases.append(("setpoint with a ramp",
                          f"HEATER:RATE {rate};TYPE RampP;SETPT {second}",
                          [("HEATER:RATE?", rate), ("HEATER:TYPE?", "RampP"),
                           ("HEATER:SETPT?", second)]))
        except (KeyError, ValueError):
            pass
        manual = 0 if not self._same(
            self.before.get("HEATER:PMANUAL?", ("", ""))[1], 0) else 1
        cases.append(("manual power", f"HEATER:PMANUAL {manual}",
                      [("HEATER:PMANUAL?", manual)]))
        load = self._ask("HEATER:LOAD?")
        lows = CC34_LOW_RANGES[2:] if load.startswith("25") \
            else CC34_LOW_RANGES[:2]
        now = self.before.get("HEATER:RANGE?", ("", ""))[1].upper()
        wanted = lows[0] if now != lows[0] else lows[1]
        cases.append(("heater range", f"HEATER:RANGE {wanted}",
                      [("HEATER:RANGE?", wanted)]))
        cases.append(("manual mode", "HEATER:TYPE Man",
                      [("HEATER:TYPE?", "Man")]))
        cases.append(("loop 1 off", "HEATER:TYPE Off",
                      [("HEATER:TYPE?", "Off")]))
        try:
            second = self._other(num("AOUT:SETPT?"), -1, 1, 1000)
            cases.append(("loop 2 setpoint", f"AOUT:SETPT {second}",
                          [("AOUT:SETPT?", second)]))
        except (KeyError, ValueError):
            pass
        cases.append(("loop 2 off", "AOUT:TYPE Off", [("AOUT:TYPE?", "Off")]))
        return cases

    def _run(self):
        self._emit("=" * 78)
        self._emit("ADVANCED TEST - DO THE LOOP SETTINGS PICA WRITES ARRIVE?")
        self._emit("=" * 78)
        self._emit(f"Started        : {datetime.now():%Y-%m-%d %H:%M:%S}")
        self._emit(f"VISA address   : {self.link.address}")
        self._emit(f"*IDN?          : {self.link.idn}")
        self._emit("")
        self._emit("THIS TEST WRITES. It changes each loop setting once, reads")
        self._emit("it back, and restores it. The loops stay OFF throughout,")
        self._emit("so no heat is applied. CONTROL is never sent.")

        self._heading("Are the loops off?")
        if not self._loops_off():
            self._emit("  SYSTEM:LOOP? does not read OFF. NOTHING WAS WRITTEN.")
            self._emit("  Press Stop on the front panel and run this again when")
            self._emit("  nothing depends on this controller.")
            self.verdict = "NOT RUN - the loops are not off"
            self.queue.put(("done", self.verdict))
            return
        self._emit("  Yes, SYSTEM:LOOP? reads OFF.")

        self._heading("Settings as found")
        for probe, note in CC34_SETTINGS_PROBES:
            raw = self._ask(probe)
            self.before[probe] = ("OK" if raw else "TIMEOUT", raw)
            self._emit(f"    {probe:<18} {raw!r}  -- {note}")
        recipe = self._restore_recipe(self.before)
        self._emit("")
        self._emit("  To put them back by hand, should this be interrupted:")
        for line in recipe:
            self._emit(f"    {line}")

        self._heading("Writing each setting and reading it back")
        arrived, ignored, engaged = [], [], False
        for what, command, checks in self._cases():
            if self.stop.is_set():
                break
            self._write(command)
            time.sleep(CC34_SETTINGS_SETTLE_S)
            replies = [(q, want, self._ask(q)) for q, want in checks]
            good = all(self._same(got, want) for _q, want, got in replies)
            (arrived if good else ignored).append(what)
            for query, want, got in replies:
                flag = "  " if self._same(got, want) else "XX"
                self._emit(f" {flag} {query:<18} wanted {want}, reads {got!r}")
            if not self._loops_off():
                engaged = True
                self.armed = True       # so that the clean-up sends STOP
                self._emit("  THE LOOPS NO LONGER READ OFF. Stopping here.")
                break

        restored = self._put_back(recipe)

        self._heading("VERDICT")
        if engaged:
            self.verdict = "UNSAFE - a settings write engaged the loops"
            self._emit("  A settings write changed the loop state. Do not use")
            self._emit("  Direct Control on this unit until that is understood.")
        elif ignored:
            self.verdict = f"{len(ignored)} SETTING(S) DID NOT ARRIVE"
            self._emit("  These did not read back as written, so Direct Control")
            self._emit(f"  cannot set them: {', '.join(ignored)}.")
        elif self.stop.is_set():
            self.verdict = "STOPPED"
            self._emit("  Stopped by the operator before the end.")
        else:
            self.verdict = "ALL SETTINGS ARRIVE"
            self._emit("  Every loop setting Direct Control sends was accepted.")
        if arrived:
            self._emit(f"  Arrived: {', '.join(arrived)}.")
        if not restored:
            self._emit("  NOT EVERYTHING WAS RESTORED - see the list above.")
            self.verdict += ", NOT RESTORED"
        self._signature()
        self.queue.put(("done", self.verdict))


def verification_lines():
    """CC34_VERIFICATION as log lines, for the survey and the Checklist
    button."""
    titles = (
        ("VERIFIED", "VERIFIED on the lab Model 34 (from saved logs)"),
        ("TEST HERE", "NOT YET VERIFIED - this program can test it"),
        ("BY HAND", "NOT YET VERIFIED - needs you at the cryostat"),
    )
    out = []
    for state, title in titles:
        out += ["", f"  {title}"]
        for entry_state, what, how in CC34_VERIFICATION:
            if entry_state != state:
                continue
            mark = "[x]" if state == "VERIFIED" else "[ ]"
            out.append(f"    {mark} {what}")
            line = "       "
            for word in how.split():
                if len(line) + len(word) + 1 > 76:
                    out.append(line)
                    line = "       "
                line += " " + word
            out.append(line)
    return out


class CryoconSurvey:
    """Runs the survey against a live CryoconLink, on a worker thread.

    Results go onto a queue as ('line', text) / ('progress', a, b) /
    ('done', rows). Nothing here touches Tk: a worker that calls into the
    window, or into root.after(), raises 'main thread is not in main
    loop' as soon as the main thread is not sitting in mainloop(), and
    the message is lost. The window drains the queue from its own after()
    chain instead.
    """

    def __init__(self, link, out_queue, stop_event, deep=()):
        self.link = link
        self.queue = out_queue
        self.stop = stop_event
        self.deep = set(deep)
        self.rows = []          # (group, command, status, verdict, ms, raw)
        self.sensor_table = {}  # index -> (name, type, multiplier) or None

    # -- output --

    def _emit(self, text=""):
        self.queue.put(("line", text))

    def _progress(self, done, total):
        self.queue.put(("progress", done, total))

    def _heading(self, title):
        self._emit("")
        self._emit(f"--- {title} " + "-" * max(4, 70 - len(title)))

    # -- one probe --

    def _probe(self, group, command, status, note):
        """Send one query. Never raises: a probe that fails IS the result."""
        started = time.time()
        try:
            raw = self.link.query(command)
            elapsed = (time.time() - started) * 1000.0
            if raw == "":
                verdict = "EMPTY"
            elif raw.strip().upper().startswith("NACK"):
                verdict = "NACK"
            else:
                verdict = "OK"
        except Exception as exc:
            elapsed = (time.time() - started) * 1000.0
            raw = f"{type(exc).__name__}: {exc}"
            # A Cryo-con does not answer a command it does not know, so a
            # timeout here is the instrument saying "I do not take that",
            # not necessarily a bus fault.
            verdict = "TIMEOUT" if ("TMO" in raw or "imeout" in raw) else "ERROR"
        self.rows.append((group, command, status, verdict, elapsed, raw))
        flag = {"OK": "  ", "NACK": "!!", "EMPTY": "??",
                "TIMEOUT": "XX", "ERROR": "XX"}.get(verdict, "??")
        self._emit(f" {flag} {command:<26} {verdict:<8} "
                   f"{elapsed:7.0f} ms  {raw!r}")
        if note:
            self._emit(f"                                   -- {note}")
        return verdict

    # -- the run --

    def run(self):
        try:
            self._run()
        except Exception:
            # Formatted HERE, on the thread where the exception is live.
            # traceback.format_exc() on the Tk thread has no live
            # exception and prints 'NoneType: None'.
            self._emit("")
            self._emit("SURVEY ABORTED - unexpected fault:")
            for line in traceback.format_exc().splitlines():
                self._emit("    " + line)
            self.queue.put(("done", self.rows))

    def _run(self):
        channel_probes = [
            (f"Channel {ch}", template.format(ch=ch), status, note)
            for ch in CRYOCON_INPUT_CHANNELS
            for template, status, note in CC34_CHANNEL_PROBES
        ]
        all_probes = list(CC34_PROBES) + channel_probes
        total = len(all_probes)

        self._banner(total)

        last_group = None
        for index, (group, command, status, note) in enumerate(all_probes, 1):
            if self.stop.is_set():
                self._emit("")
                self._emit("-- stopped by the operator --")
                break
            if group != last_group:
                self._heading(group)
                last_group = group
            self._probe(group, command, status, note)
            self._progress(index, total)

        if not self.stop.is_set():
            self._sensor_table()
            self._framing()
            self._bus_timing()
            if "loops" in self.deep:
                self._loop_addressing()
            if "noise" in self.deep:
                self._noise()
            if "update" in self.deep:
                self._update_rate()
            if "scan" in self.deep:
                self._channel_scan()
            if "syntax" in self.deep:
                self._syntax()
            if "timeout" in self.deep:
                self._timeout_ladder()
            if "soak" in self.deep:
                self._soak()
            if "dropouts" in self.deep:
                self._dropouts()
            self._error_queue()
            self._not_sent()
        self._summary()
        self.queue.put(("done", self.rows))

    def _banner(self, total):
        self._emit("=" * 78)
        self._emit("CRYOCON MODEL 34 DIAGNOSTICS - read-only behaviour survey")
        self._emit("=" * 78)
        self._emit(f"Started        : {datetime.now():%Y-%m-%d %H:%M:%S}")
        self._emit(f"VISA address   : {self.link.address}")
        self._emit(f"*IDN?          : {self.link.idn}")
        self._emit(f"Probe timeout  : {CC34_SURVEY_TIMEOUT_MS} ms "
                   f"(PICA's normal operating timeout is "
                   f"{CRYOCON_TIMEOUT_MS} ms)")
        self._emit(f"Pacing gap     : {CRYOCON_MIN_GAP_S * 1000:.0f} ms "
                   "between operations")
        self._emit(f"Core probes    : {total}")
        deep = sorted(self.deep) or ["none"]
        self._emit(f"Deep sections  : {', '.join(deep)}")
        self._emit("")
        self._emit("Every probe is a QUERY. Nothing is written to the")
        self._emit("instrument, so its loops, heater and settings are")
        self._emit("untouched. Columns: verdict, round trip, raw reply.")
        self._emit("")
        self._emit("  OK       answered")
        self._emit("  TIMEOUT  no reply - on a Cryo-con this is how an")
        self._emit("           unrecognised command fails. There is no")
        self._emit("           error string, so the call site cannot tell")
        self._emit("           it from a dead bus. See the error-queue")
        self._emit("           section below for what the queue does keep.")
        self._emit("  NACK     explicitly not acknowledged")
        self._emit("  EMPTY    answered with nothing")

    # -- sensor types and calibration curves --

    def _sensor_table(self):
        """Read the Master Sensor Table off the instrument, index by index.

        This is the section that says what sensor types this controller
        supports and which curves are loaded where. Swept rather than
        taken from the manual - see the note on
        CC34_SENSOR_TABLE_MAX_INDEX for why.
        """
        self._heading("Master Sensor Table")
        self._emit("  Every sensor type this controller knows, read from the")
        self._emit("  instrument. The factory block cannot be edited; the")
        self._emit("  user slots are where a calibrated Cernox or diode goes.")
        self._emit("")
        self._emit(f"  {'ix':>3}  {'name':<22} {'type':<12} multiplier")
        self._emit(f"  {'-' * 3}  {'-' * 22} {'-' * 12} {'-' * 10}")

        for index in range(0, CC34_SENSOR_TABLE_MAX_INDEX + 1):
            if self.stop.is_set():
                return
            try:
                name = self.link.query(f"SENTYPE? {index}")
            except Exception as exc:
                self.sensor_table[index] = None
                self._emit(f"  {index:>3}  -- no reply "
                           f"({type(exc).__name__}) --")
                # Past the end of the table every index behaves the same.
                # Two in a row is enough to stop asking.
                if (index >= 1
                        and self.sensor_table.get(index - 1, "x") is None):
                    self._emit(f"       (nothing answers from index "
                               f"{index - 1} on; end of table)")
                    return
                continue
            details = {}
            for template in CC34_SENSOR_TABLE_DETAIL:
                try:
                    details[template] = self.link.query(
                        template.format(ix=index))
                except Exception as exc:
                    details[template] = f"<{type(exc).__name__}>"
            stype = details.get("SENTYPE {ix}:TYPE?", "")
            mult = details.get("SENTYPE {ix}:MULTIPLY?", "")
            self.sensor_table[index] = (name, stype, mult)
            self._emit(f"  {index:>3}  {name:<22} {stype:<12} {mult}")

    # -- how replies are framed on the wire --

    def _framing(self):
        r"""The reply exactly as it arrives, before anything strips it.

        CryoconLink.query() returns reply.strip(), so a trailing '\r\n',
        a stray space or a unit character is invisible everywhere else in
        these programmes. The '77.350K' bug lived in that gap.
        """
        self._heading("Reply framing")
        instrument = self.link.instrument
        for attribute in ("read_termination", "write_termination",
                          "send_end", "timeout", "chunk_size"):
            try:
                self._emit(f"  session {attribute:<18} = "
                           f"{getattr(instrument, attribute, '<n/a>')!r}")
            except Exception as exc:
                self._emit(f"  session {attribute:<18} = <{exc}>")
        self._emit("  Replies below are UNSTRIPPED - what came off the bus:")
        for command in ("*IDN?", "INPUT? A", "INPUT A:UNITS?",
                        "LOOP 1:HTRREAD?", "SYSTEM:LOOP?"):
            if self.stop.is_set():
                return
            self._emit(f"    {command:<20} {self._raw(command)!r}")

    def _raw(self, command):
        """One unpaced, unstripped query straight at the resource.

        The link's own clock is kept honest so whatever runs after this
        still gets its pacing gap.
        """
        try:
            reply = self.link.instrument.query(command)
            self.link._last_io = time.time()
            return reply
        except Exception as exc:
            self.link._last_io = time.time()
            return f"<{type(exc).__name__}: {exc}>"

    # -- bus behaviour --

    def _bus_timing(self):
        """Is the pacing gap still needed on this unit?

        CRYOCON_MIN_GAP_S was added after a Rev 3.03A unit refused a
        write that followed too closely on the last one. Nobody has
        measured since, and it costs 80 ms on every single operation.
        """
        self._heading("Bus timing")
        self._emit(f"  {CC34_BURST_N} x {CC34_BURST_COMMAND!r}, paced then "
                   "unpaced. Queries only.")
        paced = self._burst(paced=True)
        self._emit(f"  paced   ({CRYOCON_MIN_GAP_S * 1000:.0f} ms gap): "
                   f"{paced['ok']}/{paced['n']} answered, "
                   f"min {paced['min']:.0f} / mean {paced['mean']:.0f} / "
                   f"max {paced['max']:.0f} ms")
        unpaced = self._burst(paced=False)
        self._emit(f"  unpaced (no gap)   : "
                   f"{unpaced['ok']}/{unpaced['n']} answered, "
                   f"min {unpaced['min']:.0f} / mean {unpaced['mean']:.0f} / "
                   f"max {unpaced['max']:.0f} ms")
        if unpaced["ok"] < unpaced["n"]:
            self._emit("  => back-to-back traffic DOES drop commands on this "
                       "unit. Keep the pacing gap.")
        else:
            self._emit("  => back-to-back traffic answered cleanly here. The "
                       f"pacing gap costs {CRYOCON_MIN_GAP_S * 1000:.0f} ms "
                       "on every operation.")
        for entry in unpaced["failures"]:
            self._emit(f"     failure: {entry}")

    def _burst(self, paced):
        command = CC34_BURST_COMMAND
        times, ok, failures = [], 0, []
        for _ in range(CC34_BURST_N):
            if self.stop.is_set():
                break
            started = time.time()
            try:
                if paced:
                    self.link.query(command)
                else:
                    self.link.instrument.query(command)
                    self.link._last_io = time.time()
                ok += 1
            except Exception as exc:
                failures.append(f"{type(exc).__name__}: {exc}")
            times.append((time.time() - started) * 1000.0)
        if not times:
            times = [0.0]
        return {"n": len(times), "ok": ok, "failures": failures,
                "min": min(times), "max": max(times),
                "mean": sum(times) / len(times)}

    # -- deep section: how the control loops are addressed --

    def _loop_addressing(self):
        """Settle how this firmware addresses its control loops.

        See the note on CC34_LOOP_PROBE for why. Short-circuits on the
        first probe so it is quick when something works.
        """
        self._heading("Loop addressing")
        self._emit("  On the lab unit every 'LOOP <n>:...?' timed out while")
        self._emit("  HEATER:AUTOTUNE:STATUS? answered. The manual calls the")
        self._emit("  ramp query 'the HEATER:RAMP? Command' in one place and")
        self._emit("  'LOOP 1:RAMP?' in another, so the loops may be")
        self._emit("  addressed by NAME (HEATER = loop 1, AOUT = loop 2)")
        self._emit("  rather than by number on this firmware.")
        self._emit("")

        by_name_works = self._loop_try(CC34_LOOP_PROBE,
                                       "probe: does the name form answer?")

        if by_name_works:
            self._emit("")
            self._emit("  The NAME form answers. Sweeping HEATER / AOUT:")
            answered = self._loop_sweep(CC34_LOOP_BY_NAME)
            self._emit("")
            self._emit("  Checking the numbered form once, for the record:")
            numbered = self._loop_sweep(CC34_LOOP_SPELLINGS[:1])
            self._verdict_by_name(answered, numbered)
        else:
            self._emit("")
            self._emit("  The name form did not answer either. Trying every")
            self._emit("  spelling of the numbered form:")
            spellings = self._loop_sweep(CC34_LOOP_SPELLINGS)
            self._emit("")
            self._emit("  ... and the rest of the name family, in case only")
            self._emit("  SETPT is missing:")
            named = self._loop_sweep(CC34_LOOP_BY_NAME[:6])
            self._verdict_neither(spellings, named)

        self._emit("")
        self._emit("  Loose ends from the 17 Sep runs:")
        self._loop_sweep(CC34_LOOSE_ENDS)

    def _loop_try(self, command, note):
        """One probe, recorded in the rows like any other."""
        return self._probe("Loop addressing", command, "UNDOC", note) == "OK"

    def _loop_sweep(self, table):
        """Probe a table, returning the commands that answered."""
        answered = []
        for command, note in table:
            if self.stop.is_set():
                break
            if self._probe("Loop addressing", command, "UNDOC", note) == "OK":
                answered.append(command)
        return answered

    def _verdict_by_name(self, answered, numbered):
        self._emit("")
        self._emit("  => SETTLED: this firmware addresses its control loops")
        self._emit("     BY NAME. HEATER is loop 1, AOUT is loop 2.")
        self._emit(f"     {len(answered)} of the name-form queries answered; "
                   f"{len(numbered)} of the numbered form did.")
        if answered:
            self._emit("     Working:")
            for command in answered:
                self._emit(f"       {command}")
        self._emit("")
        self._emit("     T_Control_CC34_DirectControl_GUI.py has sent the")
        self._emit("     name form since its v1.4; a copy older than that")
        self._emit("     does not work here. That the queries answer does not")
        self._emit("     prove the WRITES arrive: the Settings test below the")
        self._emit("     survey checks that.")
        self._emit("     Sensing is unaffected: INPUT? is a different")
        self._emit("     subsystem and answered throughout.")

    def _verdict_neither(self, spellings, named):
        self._emit("")
        if spellings or named:
            self._emit("  => PARTLY SETTLED. These answered:")
            for command in spellings + named:
                self._emit(f"       {command}")
            self._emit("     Use those spellings and re-run this section.")
        else:
            self._emit("  => NOT SETTLED. No spelling of a control-loop")
            self._emit("     query answered at all, by number or by name,")
            self._emit("     while INPUT? and the SYSTEM group answered")
            self._emit("     throughout. That is not a syntax question any")
            self._emit("     more - it points at the control-loop subsystem")
            self._emit("     itself being unavailable on this unit (an")
            self._emit("     option not fitted, a firmware build without it,")
            self._emit("     or a fault). Worth a call to Cryo-con with this")
            self._emit("     log, and worth checking whether the front panel")
            self._emit("     can set a setpoint at all.")

    # -- deep section: resolution and noise --

    def _noise(self):
        """What is the smallest change this thermometer can report, and
        how much does a still reading wander?

        Both numbers set the floor for any tolerance window: asking a
        control loop to settle inside a band narrower than the noise is
        asking it to wait forever.
        """
        self._heading("Reading resolution and short-term noise")
        values, raws = [], []
        for _ in range(CC34_NOISE_SAMPLES):
            if self.stop.is_set():
                return
            try:
                raw = self.link.query("INPUT? A")
                raws.append(raw)
                values.append(parse_cryocon_number(raw, "reading", "A"))
            except CryoconStatusError as exc:
                self._emit(f"  status reply mid-sample: {exc}")
            except Exception as exc:
                self._emit(f"  read failed: {type(exc).__name__}: {exc}")
        if len(values) < 3:
            self._emit("  Not enough good readings to say anything.")
            return

        distinct = sorted(set(values))
        steps = [b - a for a, b in zip(distinct, distinct[1:]) if b > a]
        spread = max(values) - min(values)
        self._emit(f"  {len(values)} readings of INPUT? A on channel A")
        self._emit(f"  first / last  : {values[0]!r} / {values[-1]!r}")
        self._emit(f"  min / max     : {min(values)} / {max(values)}")
        self._emit(f"  peak-to-peak  : {spread:.6g}")
        self._emit(f"  std deviation : "
                   f"{statistics.pstdev(values):.6g}")
        self._emit(f"  distinct values: {len(distinct)} of {len(values)}")
        if steps:
            self._emit(f"  smallest step between distinct values: "
                       f"{min(steps):.6g}")
            self._emit("    The step in the READING, not the instrument's")
            self._emit("    resolution: the bus reply is full precision")
            self._emit("    whatever SYSTEM:DRES is set to (the lab unit ran")
            self._emit("    DRES=2 and still answered to six decimals on")
            self._emit("    17 Sep 2026). DRES shortens the DISPLAY only.")
        if len(distinct) == 1:
            self._emit("    Every reading identical. Either the cryostat is")
            self._emit("    very still, or the display filter (SYSTEM:DISTC)")
            self._emit("    is long enough to flatten the sample window.")
        self._emit(f"  a few raw replies: "
                   f"{', '.join(repr(r) for r in raws[:4])}")
        self._emit("")
        self._emit("  => at the temperature this was measured at, a")
        self._emit("     settle-band or drift limit tighter than the")
        self._emit(f"     peak-to-peak above ({spread:.6g}) can never be met.")
        self._emit("     This number belongs to THIS sensor at THIS")
        self._emit("     temperature and does not carry: a Cernox near room")
        self._emit("     temperature is at the flat end of its curve and is")
        self._emit("     far noisier in kelvin than the same sensor at 30 K.")
        self._emit("     Re-measure at the working temperature before")
        self._emit("     setting a tolerance from it.")

    # -- deep section: update rate --

    def _update_rate(self):
        """How often does the number behind INPUT? actually change?

        Polling faster than that returns the same value again and costs
        bus time for nothing. This is the measurement that says what the
        shortest useful dwell in a passive scan is.
        """
        self._heading("How often the reading actually changes")
        self._emit(f"  Reading INPUT? A as fast as the bus allows for "
                   f"{CC34_UPDATE_RATE_SECONDS:.0f} s.")
        samples = []
        started = time.time()
        while time.time() - started < CC34_UPDATE_RATE_SECONDS:
            if self.stop.is_set():
                return
            now = time.time()
            try:
                raw = self.link.instrument.query("INPUT? A")
                self.link._last_io = time.time()
                samples.append((now, raw.strip()))
            except Exception as exc:
                self._emit(f"  read failed: {type(exc).__name__}: {exc}")
                break
        if len(samples) < 2:
            self._emit("  Not enough samples.")
            return

        elapsed = samples[-1][0] - samples[0][0]
        rate = len(samples) / elapsed if elapsed > 0 else 0.0
        changes = [samples[i][0] for i in range(1, len(samples))
                   if samples[i][1] != samples[i - 1][1]]
        self._emit(f"  {len(samples)} queries in {elapsed:.1f} s "
                   f"= {rate:.1f} queries/s unpaced")
        self._emit(f"  the value changed {len(changes)} times")
        if len(changes) >= 2:
            intervals = [b - a for a, b in zip(changes, changes[1:])]
            mean_interval = sum(intervals) / len(intervals)
            self._emit(f"  mean interval between changes: "
                       f"{mean_interval * 1000:.0f} ms "
                       f"(min {min(intervals) * 1000:.0f}, "
                       f"max {max(intervals) * 1000:.0f})")
            self._emit("")
            self._emit(f"  => polling faster than about "
                       f"{mean_interval:.2f} s returns the same number")
            self._emit("     again. That is the shortest dwell worth using.")
        elif changes:
            self._emit("  Only one change seen - too still to measure the")
            self._emit("  update period. Try again during a ramp.")
        else:
            self._emit("  The value never changed in the sample window.")
            self._emit("  Either the cryostat is very still or the display")
            self._emit("  filter (SYSTEM:DISTC) is long. Check DISTC above.")

    # -- deep section: four-channel scan cost --

    def _channel_scan(self):
        """What does logging all four inputs actually cost per round?"""
        self._heading("Four-channel round-robin cost")
        rounds = []
        for _ in range(10):
            if self.stop.is_set():
                return
            started = time.time()
            failed = False
            for channel in CRYOCON_INPUT_CHANNELS:
                try:
                    self.link.query(f"INPUT? {channel}")
                except Exception:
                    failed = True
            rounds.append(((time.time() - started) * 1000.0, failed))
        times = [t for t, _f in rounds]
        bad = sum(1 for _t, f in rounds if f)
        self._emit(f"  10 rounds of INPUT? A/B/C/D, paced "
                   f"({CRYOCON_MIN_GAP_S * 1000:.0f} ms gap):")
        self._emit(f"    min {min(times):.0f} / mean "
                   f"{sum(times) / len(times):.0f} / max {max(times):.0f} ms "
                   "per round")
        if bad:
            self._emit(f"    {bad} round(s) had a failed read")
        self._emit("")
        self._emit(f"  => a four-channel poll costs about "
                   f"{sum(times) / len(times) / 1000:.2f} s. A one-second")
        self._emit("     poll that also reads a heater and a loop state is")
        self._emit("     tighter than it looks.")

    # -- deep section: syntax tolerance --

    def _syntax(self):
        """How fussy is the command parser?

        Worth knowing because the manual's own formal Query Syntax line
        is 'INPUT ? <channel>', with a space before the '?', while every
        worked example writes 'INPUT? B'. If both work the manual is just
        sloppy; if only one works, that is a trap for anyone building a
        command string by hand.
        """
        self._heading("Syntax tolerance")
        self._emit("  The same reading query in six spellings:")
        for variant, note in CC34_SYNTAX_VARIANTS:
            if self.stop.is_set():
                return
            started = time.time()
            try:
                reply = self.link.query(variant)
                verdict = "OK" if reply else "EMPTY"
            except Exception as exc:
                reply = f"{type(exc).__name__}"
                verdict = "REFUSED"
            self._emit(f"    {variant!r:<22} {verdict:<8} "
                       f"{(time.time() - started) * 1000:6.0f} ms  "
                       f"{reply!r}")
            self._emit(f"        -- {note}")

    # -- deep section: timeout ladder --

    def _timeout_ladder(self):
        """How low can the VISA timeout go and still be safe?

        It matters because a mnemonic this firmware does not know costs
        one whole timeout every time it is sent. PICA uses 10 s. If this
        unit answers reliably inside 200 ms, a wrong command costs 200 ms
        instead of ten seconds, and a stalled bus is noticed sooner.
        """
        self._heading("Lowest workable VISA timeout")
        original = self.link.instrument.timeout
        best = None
        try:
            for milliseconds in CC34_TIMEOUT_LADDER_MS:
                if self.stop.is_set():
                    return
                self.link.instrument.timeout = milliseconds
                ok = 0
                for _ in range(CC34_TIMEOUT_LADDER_TRIES):
                    try:
                        self.link.query("INPUT? A")
                        ok += 1
                    except Exception:
                        pass
                self._emit(f"    {milliseconds:>5} ms timeout: "
                           f"{ok}/{CC34_TIMEOUT_LADDER_TRIES} answered")
                if ok == CC34_TIMEOUT_LADDER_TRIES:
                    best = milliseconds
                else:
                    break
        finally:
            self.link.instrument.timeout = original
        self._emit("")
        if best is None:
            self._emit(f"  => nothing below {CC34_TIMEOUT_LADDER_MS[0]} ms")
            self._emit(f"     was reliable. Keep {CRYOCON_TIMEOUT_MS} ms.")
        else:
            self._emit(f"  => {best} ms was still 100% reliable over "
                       f"{CC34_TIMEOUT_LADDER_TRIES} tries.")
            self._emit("     This is a short sample on a quiet bus, so leave")
            self._emit("     a wide margin - but it shows the "
                       f"{CRYOCON_TIMEOUT_MS} ms PICA uses is")
            self._emit("     set for a worst case, not a typical one.")

    # -- deep section: soak --

    def _soak(self):
        """Does it stay up? A long run of ordinary reads, counting
        failures and recording every distinct error."""
        self._heading("Soak test")
        self._emit(f"  {CC34_SOAK_QUERIES} paced reads of INPUT? A.")
        ok, failures, statuses = 0, {}, {}
        times = []
        started_all = time.time()
        for index in range(CC34_SOAK_QUERIES):
            if self.stop.is_set():
                break
            started = time.time()
            try:
                raw = self.link.query("INPUT? A")
                ok += 1
                try:
                    parse_cryocon_number(raw, "reading", "A")
                except CryoconStatusError:
                    statuses[raw] = statuses.get(raw, 0) + 1
            except Exception as exc:
                key = f"{type(exc).__name__}: {exc}"
                failures[key] = failures.get(key, 0) + 1
            times.append((time.time() - started) * 1000.0)
            if index % 25 == 0:
                self._progress(index, CC34_SOAK_QUERIES)
        total = len(times)
        self._emit(f"  {ok}/{total} answered in "
                   f"{time.time() - started_all:.1f} s "
                   f"(mean {sum(times) / max(1, total):.0f} ms, "
                   f"max {max(times or [0]):.0f} ms)")
        for key, count in sorted(statuses.items()):
            self._emit(f"    status reply {key!r} x{count}")
        for key, count in sorted(failures.items()):
            self._emit(f"    FAILURE {key} x{count}")
        if not failures:
            self._emit("  => no comm failure over the whole run.")

    # -- deep section: sensor dropouts --

    def _dropouts(self):
        """Watch all four inputs and log each time one loses or regains
        its reading.

        On 21 Oct 2026 input A read 312 K at Start and gave no reading ten
        seconds later, for the rest of the run. That is a sensor, cable or
        connector fault, and it is much cheaper to find here than in a
        cooldown.
        """
        self._heading("Sensor dropouts")
        self._emit(f"  {CC34_DROPOUT_ROUNDS} rounds of all four inputs. Move "
                   "the sensor cable now;")
        self._emit("  every change between a reading and a fault is listed.")
        state, good, bad, errors, changes = {}, {}, {}, {}, 0
        started = time.time()
        for index in range(CC34_DROPOUT_ROUNDS):
            if self.stop.is_set():
                break
            for channel in CRYOCON_INPUT_CHANNELS:
                try:
                    raw = self.link.query(f"INPUT? {channel}")
                except Exception as exc:
                    # The bus failed, not the sensor: counted apart.
                    errors[channel] = errors.get(channel, 0) + 1
                    if errors[channel] == 1:
                        self._emit(f"    input {channel}: read failed "
                                   f"({type(exc).__name__})")
                    continue
                try:
                    parse_cryocon_number(raw, "reading", channel)
                    now = "reading"
                    good[channel] = good.get(channel, 0) + 1
                except CryoconStatusError:
                    now = "no reading"
                    bad[channel] = bad.get(channel, 0) + 1
                before = state.get(channel)
                if before is not None and before != now:
                    changes += 1
                    self._emit(f"    {time.time() - started:6.1f} s  input "
                               f"{channel}: {before} -> {now} ({raw!r})")
                state[channel] = now
            if index % 10 == 0:
                self._progress(index, CC34_DROPOUT_ROUNDS)
        self._emit("")
        for channel in CRYOCON_INPUT_CHANNELS:
            self._emit(f"    input {channel}: {good.get(channel, 0)} good, "
                       f"{bad.get(channel, 0)} without a reading, "
                       f"{errors.get(channel, 0)} bus errors")
        if changes:
            self._emit(f"  => {changes} change(s). An input that comes and "
                       "goes has a loose")
            self._emit("     contact, or sits at the edge of its curve.")
        else:
            self._emit("  => no input changed state while it was watched.")

    # -- error queue --

    def _error_queue(self):
        """Drain SYSTEM:ERROR? after the survey.

        The interesting question: do the commands that TIMED OUT above
        leave anything behind here, or does an unrecognised Cryo-con
        command vanish without trace? If it vanishes, a wrong mnemonic
        can only ever be caught by reading the manual - which is the
        whole reason this program exists.
        """
        self._heading("Error queue after the survey")
        for _ in range(10):
            if self.stop.is_set():
                return
            try:
                reply = self.link.query("SYSTEM:ERROR?")
            except Exception as exc:
                self._emit(f"  SYSTEM:ERROR? did not answer: "
                           f"{type(exc).__name__}: {exc}")
                return
            self._emit(f"  {reply!r}")
            if not reply or reply.strip() in ("0", "NO ERROR", "No Error",
                                              '0,"No error"'):
                break
        timed_out = sum(1 for r in self.rows if r[3] == "TIMEOUT")
        if timed_out:
            self._emit(f"  {timed_out} probe(s) timed out during this survey.")
            self._emit("  On the lab unit (17 Sep 2026) the queue came back")
            self._emit("  as a short run of bare numbers - so an unrecognised")
            self._emit("  command DOES leave something behind. The codes are")
            self._emit("  not documented anywhere in the Model 34 manual, and")
            self._emit("  there were far fewer of them than timed-out probes,")
            self._emit("  so the queue is a hint, not an audit trail. It")
            self._emit("  still cannot be read at the call site: the call")
            self._emit("  itself only ever reports a VISA timeout.")

    def _not_sent(self):
        self._heading("Deliberately NOT sent")
        for command, why in CC34_NOT_SENT:
            self._emit(f"  {command}")
            self._emit(f"      {why}")

    # -- verdict --

    def _summary(self):
        by_verdict = {}
        for row in self.rows:
            by_verdict.setdefault(row[3], []).append(row)
        answered = len(by_verdict.get("OK", []))

        self._emit("")
        self._emit("=" * 78)
        self._emit("SUMMARY")
        self._emit("=" * 78)
        self._emit(f"  {answered} of {len(self.rows)} probes answered.")

        undoc = [r for r in self.rows if r[2] == "UNDOC"]
        if undoc:
            self._emit("")
            self._emit("  Mnemonics the Model 34 manual does NOT document:")
            for _group, command, _st, verdict, ms, _raw in undoc:
                taken = ("ACCEPTED by this unit" if verdict == "OK"
                         else f"REFUSED ({verdict})")
                self._emit(f"    {command:<26} {taken}  [{ms:.0f} ms]")
            self._emit("")
            self._emit("    ACCEPTED: safe on THIS controller, but still not")
            self._emit("    in the manual - prefer the documented form where")
            self._emit("    one exists, and do not assume the next unit or")
            self._emit("    the next firmware will take it.")
            self._emit("    REFUSED: must be replaced. Every send costs a")
            self._emit("    full VISA timeout and looks like a dead bus.")

        forms = [r for r in self.rows if r[2] == "FORM" and r[3] != "OK"]
        if forms:
            self._emit("")
            self._emit("  Documented short/alternate forms this firmware "
                       "did NOT take:")
            for _group, command, _st, verdict, _ms, _raw in forms:
                self._emit(f"    {command:<26} {verdict}")

        doc_failed = [r for r in self.rows if r[2] == "DOC" and r[3] != "OK"]
        if doc_failed:
            self._emit("")
            self._emit("  DOCUMENTED commands that did not answer (worth a")
            self._emit("  second look - an option, a wiring or a firmware "
                       "difference):")
            for _group, command, _st, verdict, _ms, _raw in doc_failed:
                self._emit(f"    {command:<26} {verdict}")

        self._sensor_summary()
        self._reading_chain_summary()
        self._overtemp_summary()

        self._emit("")
        self._emit("CHECKLIST (as of v" + CC34_CHECKLIST_VERSION + ")")
        for line in verification_lines():
            self._emit(line)

        slow = sorted(self.rows, key=lambda r: -r[4])[:5]
        self._emit("")
        self._emit("  Slowest probes:")
        for _group, command, _st, _verdict, ms, _raw in slow:
            self._emit(f"    {command:<26} {ms:7.0f} ms")
        self._emit("")
        self._emit(f"Finished       : {datetime.now():%Y-%m-%d %H:%M:%S}")
        self._emit("=" * 78)

    def _sensor_summary(self):
        """Where the factory block ends, where the user slots start, and
        which of them are in use - read off the instrument, not the
        manual, which contradicts itself here."""
        answered = {ix: v for ix, v in self.sensor_table.items()
                    if v is not None}
        if not answered:
            return
        self._emit("")
        self._emit("  Sensor table, as this controller reports it:")
        self._emit(f"    {len(answered)} entries, index {min(answered)} to "
                   f"{max(answered)}; nothing answers past {max(answered)}")

        # Where the user block starts is read out of the PLACEHOLDER NAMES,
        # not out of which index the first placeholder sits at.
        #
        # This is the 17 Sep 2026 lesson. On the lab unit the first five
        # user slots already hold named curves (S700, CX1030 X17680,
        # CX1030 X17681, P17 R8K10UA, DT470 STANDARD1), so the lowest
        # slot still SAYING "User Sensor ..." was index 20 - and index 20
        # is 'User Sensor 6'. Bracketing by index alone reported the user
        # block as 20-26 and the offset as n+19, both wrong. The name
        # carries the user-curve number, so 'User Sensor 6' at index 20
        # gives the offset directly: 20 - 6 = 14.
        offsets = {}
        for index, entry in answered.items():
            match = re.match(r"user\s*sensor\s*([0-9A-C])\s*$",
                             entry[0].strip(), re.IGNORECASE)
            if not match:
                continue
            token = match.group(1).upper()
            # The Cryo-con names slots 10, 11 and 12 'A', 'B' and 'C'.
            number = (int(token) if token.isdigit()
                      else 10 + ord(token) - ord("A"))
            offsets[index - number] = offsets.get(index - number, 0) + 1

        if offsets:
            offset = max(offsets, key=offsets.get)
            first, last = offset + 1, offset + 12
            self._emit(f"    user curve slots are index {first}-{last} "
                       f"(12 slots)")
            self._emit(f"    => user curve n is table index n + {offset}")
            self._emit("       Read off the placeholder names themselves")
            self._emit("       ('User Sensor 6' at index "
                       f"{offset + 6} gives the offset), because")
            self._emit("       Appendix A of the manual gives two different")
            self._emit("       answers for this and neither matches.")
            if len(offsets) > 1:
                self._emit(f"       NOTE: the names imply more than one "
                           f"offset {sorted(offsets)} - read the table above.")
            loaded = {ix: answered[ix] for ix in range(first, last + 1)
                      if ix in answered
                      and not answered[ix][0].strip().lower().startswith(
                          "user sensor")}
            if loaded:
                self._emit("    user slots with a curve loaded:")
                for ix in sorted(loaded):
                    name, stype, mult = loaded[ix]
                    self._emit(f"      index {ix} (user curve "
                               f"{ix - offset}): {name}")
                    self._emit(f"          type={stype} multiplier={mult}")
                self._emit("      A NEGATIVE multiplier means a negative")
                self._emit("      temperature coefficient (Cernox, RuOx); a")
                self._emit("      positive one a diode or Pt RTD. A curve")
                self._emit("      loaded with the wrong sign reads plausible")
                self._emit("      nonsense and nothing announces it.")
            else:
                self._emit("    every user slot still has its default name "
                           "- no calibrated curve is loaded")
            factory = sorted(ix for ix in answered if ix < first)
            if factory:
                self._emit(f"    factory block is index {factory[0]}-"
                           f"{factory[-1]}, and it is NOT the list in the")
                self._emit("    manual's Appendix A - check the table above")
                self._emit("    before quoting a factory curve by index.")

        vocabulary = sorted({v[1].strip() for v in answered.values()
                             if v[1] and not v[1].startswith("<")})
        if vocabulary:
            self._emit("")
            self._emit("    Sensor TYPE strings this firmware actually uses:")
            self._emit(f"      {', '.join(vocabulary)}")
            self._emit("      These, not the manual's list, are the spellings")
            self._emit("      a CALCUR header must use. A type field the")
            self._emit("      firmware cannot identify makes it discard the")
            self._emit("      whole curve block without saying so.")

        in_use = {}
        for _group, command, _st, verdict, _ms, raw in self.rows:
            match = re.match(r"INPUT ([A-D]):SENIX\?$", command)
            if match and verdict == "OK":
                in_use[match.group(1)] = raw.strip()
        if in_use:
            self._emit("")
            self._emit("    Curve in use on each input:")
            for channel in sorted(in_use):
                index_text = in_use[channel]
                try:
                    entry = answered.get(int(float(index_text)))
                except (TypeError, ValueError):
                    entry = None
                label = entry[0] if entry else "<index not in the table>"
                if index_text.strip() in ("0", "0.0"):
                    label = "None - this input is switched OFF"
                self._emit(f"      input {channel}: SENIX {index_text} "
                           f"-> {label}")

    def _overtemp_summary(self):
        """Would the over-temperature cut-out let the heater run right now?

        On 17 Sep 2026 it was set to 310 K on input A while input A read
        316 K, and the loop 1 setpoint was 330 K: a heater that will not
        come on, for a reason no error message gives.
        """
        values = {row[1]: row[5].strip() for row in self.rows
                  if row[3] == "OK"}
        enable = values.get("OVERTEMP:ENABLE?", "").upper()
        source = values.get("OVERTEMP:SOURCE?", "").upper()
        if not enable or not source:
            return
        self._emit("")
        self._emit("  Over-temperature cut-out:")
        if enable not in ("ON", "YES", "1"):
            self._emit(f"    It is {enable}. Nothing in this controller stops")
            self._emit("    an overheating stage.")
            return
        channel = source[-1:]
        try:
            limit = parse_cryocon_number(values["OVERTEMP:TEMP?"], "trip")
        except (KeyError, CryoconStatusError):
            self._emit("    ON, but its trip temperature could not be read.")
            return
        self._emit(f"    ON, input {channel}, trips at {limit:g}.")
        try:
            reading = parse_cryocon_number(
                values[f"INPUT? {channel}"], "reading", channel)
        except (KeyError, CryoconStatusError):
            self._emit(f"    INPUT {channel} HAS NO VALID READING, so do not")
            self._emit("    count on this cut-out until it does.")
        else:
            if reading >= limit:
                self._emit(f"    INPUT {channel} READS {reading:g}, ALREADY "
                           "ABOVE THE TRIP. Expect")
                self._emit("    the heater to refuse to come on.")
        try:
            setpoint = parse_cryocon_number(values["HEATER:SETPT?"], "setpoint")
        except (KeyError, CryoconStatusError):
            return
        if setpoint > limit:
            self._emit(f"    The loop 1 setpoint ({setpoint:g}) is above the "
                       "trip.")

    def _reading_chain_summary(self):
        """Settings that quietly shape every number this controller
        reports, and therefore every number PICA logs."""
        values = {}
        for _group, command, _st, verdict, _ms, raw in self.rows:
            if verdict == "OK":
                values[command] = raw.strip()
        distc = values.get("SYSTEM:DISTC?")
        dres = values.get("SYSTEM:DRES?")
        units = {ch: values.get(f"INPUT {ch}:UNITS?")
                 for ch in CRYOCON_INPUT_CHANNELS}
        non_kelvin = {ch: u for ch, u in units.items()
                      if u and not u.upper().startswith("K")}

        if not (distc or dres or non_kelvin):
            return
        self._emit("")
        self._emit("  What shapes the numbers this controller reports:")
        if distc:
            self._emit(f"    SYSTEM:DISTC = {distc} s display filter.")
            self._emit("      The manual is explicit that INPUT? is filtered")
            self._emit("      by this, so it is applied to EVERY temperature")
            self._emit("      PICA logs, not just the front panel.")
            try:
                seconds = float(re.sub(r"[^0-9.]", "", distc) or 0)
            except ValueError:
                seconds = 0.0
            if seconds >= 8:
                self._emit("      At this setting a temperature ramp is")
                self._emit("      visibly smeared and a step is delayed.")
                self._emit("      Worth reducing before ramp measurements.")
        if dres:
            self._emit(f"    SYSTEM:DRES = {dres} display resolution.")
            self._emit("      It shortens the front-panel display. It does")
            self._emit("      NOT shorten what comes over the bus: on the lab")
            self._emit("      unit, DRES=2 still gave six-decimal readings and")
            self._emit("      a seven-character '-------' fault string. The")
            self._emit("      fault strings are matched by shape anyway, so")
            self._emit("      a unit that does shorten them still parses.")
        if non_kelvin:
            self._emit("    CHANNELS NOT REPORTING KELVIN:")
            for channel, unit in sorted(non_kelvin.items()):
                self._emit(f"      input {channel} is in '{unit}'")
            self._emit("      INPUT? reports in each channel's OWN display")
            self._emit("      units. A channel left in C or F logs wrong")
            self._emit("      numbers against every point of a run, which is")
            self._emit("      why every PICA module checks units at Start.")


# ===============================================================================
# THE CONSOLE
# ===============================================================================

class DiagnosticsGUI:
    """A console: connect, pick what to measure, run, read, save.

    Deliberately plain. This is a tool you open when something does not
    add up, so what matters is that the log is complete and easy to hand
    to somebody else, not that the window is pretty.
    """

    PROGRAM_NAME = "Cryocon 34 Diagnostics"
    # 1.1: corrections from the 17 Sep runs, the "Loop addressing"
    #      section that settled them, and the one Advanced test that
    #      WRITES - the STOP test. Everything else stays read-only.
    # 1.2: 23 Dec 2026. Added the verified / still-to-check list, the
    #      Settings test, the sensor-dropout watch, the loop 2 and
    #      SYSTEM:HTRREAD? probes and the over-temperature summary.
    #      The STOP test had never been run; reading it again found that
    #      arming could heat. It now switches loop 2 off first, sends
    #      CONTROL only after its settings read back, never restores a
    #      setpoint into an engaged loop, restores the manual power, and
    #      cleans up when Stop is pressed or it fails half way.
    PROGRAM_VERSION = "1.2"
    POLL_MS = 60

    # House palette, identical to the other PICA modules (see
    # T_Control_CC34_DirectControl_GUI). A diagnostics console has no reason
    # to look like a different program from the one that drives the run.
    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_INPUT_BG = '#F4EFEA'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#BA6B5E'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_CONSOLE_BG = '#F4EFEA'
    CLR_GRAPH_BG = '#F4EFEA'
    CLR_STATUS_OK = '#6B8E4E'
    CLR_STATUS_BAD = '#BA6B5E'

    FONT_BASE = ('Segoe UI', 11)
    FONT_TITLE = ('Segoe UI', 13, 'bold')
    FONT_CONSOLE = ('Consolas', 10)

    def __init__(self, root):
        self.root = root
        self.root.title(f"{self.PROGRAM_NAME} v{self.PROGRAM_VERSION} "
                        "(read-only)")
        # Tall enough to leave the log readable under the test panels.
        self.root.geometry(
            f"1200x{min(960, self.root.winfo_screenheight() - 90)}")
        self.root.minsize(820, 560)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.link = None
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.after_id = None
        self.saved_timeout = None
        self.lines = []
        self.deep_vars = {}

        self.setup_styles()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._log_line(f"{self.PROGRAM_NAME} v{self.PROGRAM_VERSION}")
        self._log_line("")
        self._log_line("The survey and every deep section are READ-ONLY:")
        self._log_line("no *RST, no CONTROL, no STOP, no setpoint, loop or")
        self._log_line("heater command. Safe against a live experiment.")
        self._log_line("")
        self._log_line("Scan, pick the Cryocon, Connect, then Run Survey.")
        self._log_line("")
        self._log_line("The two Advanced tests DO write. They are off until")
        self._log_line("you tick the box and type a confirmation, and they")
        self._log_line("put the settings back.")
        self._log_line("")
        self._log_line("Checklist lists what is verified on the lab unit and")
        self._log_line("what is still to be checked.")
        if not PYVISA_AVAILABLE:
            self._log_line("")
            self._log_line("PyVISA is not installed - nothing can be reached.")
            self._log_line("  pip install pyvisa pyvisa-py")

    # -- styles --

    def setup_styles(self):
        """The shared PICA look: clam, warm panels on the darker backing."""
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure(
            '.',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT)
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        # The description and the status word sit directly on the backing,
        # not inside a panel, so they need its colour rather than a panel's.
        style.configure('Backing.TLabel', background=self.CLR_BG_DARK)
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(10, 9),
            foreground=self.CLR_TEXT_DARK,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor='none')
        style.map(
            'TButton',
            background=[('active', self.CLR_ACCENT_GOLD),
                        ('hover', self.CLR_ACCENT_GOLD)],
            foreground=[('active', self.CLR_TEXT_DARK),
                        ('hover', self.CLR_TEXT_DARK)])
        style.configure(
            'Connect.TButton',
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'Connect.TButton',
            background=[('active', '#8AB845'),
                        ('hover', '#8AB845')])
        style.configure(
            'Disconnect.TButton',
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT)
        style.map(
            'Disconnect.TButton',
            background=[('active', '#D63C2A'),
                        ('hover', '#D63C2A')])
        style.configure(
            'TLabelframe',
            background=self.CLR_FRAME_BG,
            bordercolor=self.CLR_ACCENT_GOLD)
        style.configure(
            'TLabelframe.Label',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        style.configure(
            'TCheckbutton',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT)
        style.map(
            'TCheckbutton',
            background=[('active', self.CLR_FRAME_BG)])
        style.configure(
            'TEntry',
            fieldbackground=self.CLR_GRAPH_BG,
            foreground=self.CLR_TEXT_DARK,
            insertcolor=self.CLR_TEXT_DARK)
        style.configure(
            'TCombobox',
            fieldbackground=self.CLR_GRAPH_BG,
            foreground=self.CLR_TEXT_DARK)
        style.configure(
            'TProgressbar',
            background=self.CLR_ACCENT_GREEN,
            troughcolor=self.CLR_INPUT_BG,
            bordercolor=self.CLR_ACCENT_GOLD)

    # -- layout --

    def _build(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        ttk.Label(
            header,
            text="Cryocon Model 34 Diagnostics",
            style='Header.TLabel',
            font=('Segoe UI', self.FONT_BASE[1] + 4, 'bold'),
            foreground=self.CLR_ACCENT_GOLD).pack(
            side='left', padx=20, pady=10)
        ttk.Label(
            header, text="read-only", style='Header.TLabel',
            foreground=self.CLR_STATUS_OK).pack(side='right', padx=20)

        head = ttk.Frame(self.root, padding=(12, 10, 12, 4))
        head.pack(fill='x')
        ttk.Label(
            head,
            style='Backing.TLabel',
            text=("Asks the instrument what it actually does. Every probe "
                  "is a query - nothing is written, so this is safe to run "
                  "while the controller is driving an experiment."),
            wraplength=980, justify='left').pack(anchor='w')

        conn = ttk.LabelFrame(self.root, text="Connection",
                              padding=(10, 6))
        conn.pack(fill='x', padx=12, pady=(6, 4))
        ttk.Label(conn, text="VISA address:").pack(side='left')
        self.address_var = tk.StringVar(value=f"GPIB1{CRYOCON_ADDRESS_HINT}")
        self.address_box = ttk.Combobox(conn, textvariable=self.address_var,
                                        width=32)
        self.address_box.pack(side='left', padx=(6, 6))
        ttk.Button(conn, text="Scan", command=self._scan).pack(side='left')
        self.connect_btn = ttk.Button(conn, text="Connect",
                                      style='Connect.TButton',
                                      command=self._connect)
        self.connect_btn.pack(side='left', padx=(6, 0))
        self.disconnect_btn = ttk.Button(conn, text="Disconnect",
                                         style='Disconnect.TButton',
                                         command=self._disconnect,
                                         state='disabled')
        self.disconnect_btn.pack(side='left', padx=(6, 0))
        self.idn_var = tk.StringVar(value="not connected")
        ttk.Label(conn, textvariable=self.idn_var).pack(side='left',
                                                        padx=(12, 0))

        deep = ttk.LabelFrame(
            self.root,
            text="Deep measurements (the core survey always runs)",
            padding=(10, 6))
        deep.pack(fill='x', padx=12, pady=4)
        for column, (key, label, cost, default) in enumerate(
                CC34_DEEP_SECTIONS):
            var = tk.BooleanVar(value=default)
            self.deep_vars[key] = var
            ttk.Checkbutton(deep, text=f"{label}  ({cost})",
                            variable=var).grid(
                row=column // 2, column=column % 2, sticky='w',
                padx=(0, 20), pady=1)

        # -- advanced tests: the only part of this program that writes ----
        #
        # Kept in its own frame, below the read-only sections, with the
        # warning on the face of it rather than buried in a dialog. The
        # Run button is separate from "Run Survey" so that nobody starts a
        # write by pressing the button they always press.
        adv = ttk.LabelFrame(
            self.root,
            text="Advanced tests - THESE WRITE TO THE INSTRUMENT",
            padding=(10, 6))
        adv.pack(fill='x', padx=12, pady=4)
        # Everything but the tick box stays folded away until it is ticked:
        # on a lab screen these panels otherwise leave no room for the log.
        note = ttk.Label(
            adv,
            text=("Do not run these while anything depends on this "
                  "controller. The log prints how to put the settings back\n"
                  "before anything is written, and the test restores them "
                  "itself.\n"
                  "Settings test: with the loops OFF, writes each loop "
                  "setting once and reads it back. No heat. Run it first.\n"
                  "STOP test: DISENGAGES EVERY CONTROL LOOP AND DROPS THE "
                  "HEATER, to see whether STOP (the 400 K kill) works."),
            justify='left')
        note.grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 6))
        self.stop_test_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            adv,
            text="Show and enable the two tests that write (Settings test, "
                 "STOP test)",
            variable=self.stop_test_var,
            command=self._sync_stop_test).grid(row=1, column=0, sticky='w')
        self.stop_arm_var = tk.BooleanVar(value=False)
        self.arm_check = ttk.Checkbutton(
            adv,
            text=("STOP test: arm loop 1 safely first (manual mode, ZERO "
                  "power, loop 2 off) - needed if the loops are off"),
            variable=self.stop_arm_var, state='disabled')
        self.arm_check.grid(row=2, column=0, sticky='w')
        self.stop_test_btn = ttk.Button(
            adv, text="Run STOP Test (writes)", command=self._start_stop_test,
            state='disabled')
        self.stop_test_btn.grid(row=2, column=1, sticky='ew', padx=(20, 0),
                                pady=(4, 0))
        self.settings_test_btn = ttk.Button(
            adv, text="Run Settings Test (writes)",
            command=self._start_settings_test, state='disabled')
        self.settings_test_btn.grid(row=1, column=1, sticky='ew',
                                    padx=(20, 0))
        self._adv_details = (note, self.arm_check, self.stop_test_btn,
                             self.settings_test_btn)
        for widget in self._adv_details:
            widget.grid_remove()

        bar = ttk.Frame(self.root, padding=(12, 4))
        bar.pack(fill='x')
        self.run_btn = ttk.Button(bar, text="Run Survey", command=self._start,
                                  state='disabled')
        self.run_btn.pack(side='left')
        self.stop_btn = ttk.Button(bar, text="Stop", command=self._stop,
                                   state='disabled')
        self.stop_btn.pack(side='left', padx=(6, 0))
        self.save_btn = ttk.Button(bar, text="Save Log As...",
                                   command=self._save_as, state='disabled')
        self.save_btn.pack(side='left', padx=(6, 0))
        self.copy_btn = ttk.Button(bar, text="Copy All", command=self._copy,
                                   state='disabled')
        self.copy_btn.pack(side='left', padx=(6, 0))
        ttk.Button(bar, text="Checklist", command=self._show_checklist).pack(
            side='left', padx=(6, 0))
        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(bar, textvariable=self.status_var,
                  style='Backing.TLabel').pack(side='right')

        prog = ttk.Frame(self.root, padding=(12, 0))
        prog.pack(fill='x')
        self.progress = ttk.Progressbar(prog, mode='determinate')
        self.progress.pack(fill='x')

        self.console = scrolledtext.ScrolledText(
            self.root, wrap='none', font=self.FONT_CONSOLE,
            bg=self.CLR_CONSOLE_BG, fg=self.CLR_TEXT_DARK,
            insertbackground=self.CLR_TEXT_DARK,
            relief='flat', highlightthickness=1,
            highlightbackground=self.CLR_ACCENT_GOLD)
        self.console.pack(fill='both', expand=True, padx=12, pady=(6, 12))
        self.console.config(state='disabled')

    def _show_checklist(self):
        """What is verified and what is not. Needs no instrument."""
        self._log_line("")
        self._log_line(f"CHECKLIST (as of v{CC34_CHECKLIST_VERSION})")
        for line in verification_lines():
            self._log_line(line)

    # -- console --

    def _log_line(self, text):
        self.lines.append(text)
        self.console.config(state='normal')
        self.console.insert('end', text + "\n")
        self.console.see('end')
        self.console.config(state='disabled')

    # -- connection --

    def _scan(self):
        """List VISA resources and pre-select anything that says Cryo-con.

        Identification is by *IDN? content: the factory address is shared
        with a Lakeshore 340/350 and a K6221, so picking by address alone
        is how you end up logging the wrong instrument's temperature.
        """
        if not PYVISA_AVAILABLE:
            messagebox.showerror("PyVISA Missing",
                                 "Install pyvisa and a VISA backend.")
            return
        self._log_line("")
        self._log_line("Scanning the bus...")
        try:
            rm = pyvisa.ResourceManager()
            resources = list(rm.list_resources())
        except Exception as exc:
            self._log_line(f"  VISA scan failed: {exc}")
            return
        self.address_box['values'] = resources
        found = None
        for resource in resources:
            if resource.upper().startswith("ASRL"):
                self._log_line(f"  {resource}: skipped (serial)")
                continue
            try:
                instrument = rm.open_resource(resource)
                instrument.timeout = 2000
                try:
                    idn = instrument.query('*IDN?').strip()
                finally:
                    # Also when it did not answer: a session left open here
                    # is one the next Connect has to share the address with.
                    instrument.close()
            except Exception as exc:
                self._log_line(f"  {resource}: no answer "
                               f"({type(exc).__name__})")
                continue
            self._log_line(f"  {resource}: {idn}")
            if found is None and is_cryocon_idn(idn):
                found = resource
        if found:
            self.address_var.set(found)
            self._log_line(f"Cryo-con found at {found}.")
        else:
            self._log_line("No Cryo-con identified. Check the address and "
                           "that its SYS menu has RIO-Port set to GPIB.")

    def _connect(self):
        address = self.address_var.get().strip()
        if not address:
            messagebox.showerror("No Address", "Enter or scan for an address.")
            return
        self._log_line("")
        self._log_line(f"Connecting to {address}...")
        try:
            link = CryoconLink(address, log=self._log_line)
        except Exception as exc:
            self._log_line(f"  {exc}")
            messagebox.showerror("Connection Failed", str(exc))
            return
        if not is_cryocon_idn(link.idn):
            link.close()
            message = (f"{address} is not a Cryo-con: it identifies itself "
                       f"as '{link.idn}'. Its replies would be recorded as "
                       "Cryo-con behaviour, so this refuses to continue.")
            self._log_line(f"  {message}")
            messagebox.showerror("Wrong Instrument", message)
            return
        self.link = link
        self.idn_var.set(link.idn)
        self._log_line(f"  Connected: {link.idn}")
        self.connect_btn.config(state='disabled')
        self.disconnect_btn.config(state='normal')
        self.run_btn.config(state='normal')
        self._sync_stop_test()

    def _disconnect(self):
        if self.worker is not None and self.worker.is_alive():
            messagebox.showinfo("Survey Running",
                                "Stop the survey before disconnecting.")
            return
        if self.link:
            self.link.close()
            self.link = None
        self.idn_var.set("not connected")
        self._log_line("Disconnected.")
        self.connect_btn.config(state='normal')
        self.disconnect_btn.config(state='disabled')
        self.run_btn.config(state='disabled')
        self._sync_stop_test()

    # -- the advanced (writing) test --

    def _sync_stop_test(self):
        """The two tests need BOTH a connection and the acknowledgement
        ticked. Unticking it also clears the arm box, so an arming choice
        made earlier cannot survive into a later session unnoticed."""
        enabled = bool(self.link) and self.stop_test_var.get()
        self.stop_test_btn.config(state='normal' if enabled else 'disabled')
        self.settings_test_btn.config(
            state='normal' if enabled else 'disabled')
        self.arm_check.config(state='normal' if enabled else 'disabled')
        for widget in getattr(self, '_adv_details', ()):
            if self.stop_test_var.get():
                widget.grid()
            else:
                widget.grid_remove()
        if not self.stop_test_var.get():
            self.stop_arm_var.set(False)

    def _start_stop_test(self):
        """Confirm in words, then run the one test that writes.

        Typed confirmation rather than a yes/no box: this disengages a
        heater loop, and a reflexive click on "Yes" is exactly what a
        confirmation is supposed to catch.
        """
        if self.worker is not None and self.worker.is_alive():
            return
        if self.link is None or not self.link.is_connected:
            messagebox.showerror("Not Connected", "Connect first.")
            return

        arm = bool(self.stop_arm_var.get())
        detail = (
            "This WRITES to the Cryocon.\n\n"
            f"It will send {CC34_STOP_COMMAND}, which disengages every "
            "control loop and drops the heater.\n\n")
        if arm:
            detail += (
                "You have also asked it to ARM loop 1 first: "
                "HEATER:PMANUAL 0, HEATER:TYPE Man, AOUT:TYPE Off, CONTROL. "
                "That engages the loop at ZERO per cent power, so STOP has "
                "something to disengage. CONTROL is sent only if the first "
                "three read back as written.\n\n")
        detail += (
            "The settings read at the start are printed in the log BEFORE "
            "anything is written, and written back at the end. CONTROL is "
            "not re-sent: if the loops were engaged, engage them yourself "
            "afterwards.\n\n"
            "Do NOT run this if a measurement depends on this controller "
            "holding temperature right now.\n\n"
            "Type  RUN STOP TEST  to continue:")
        if not self._confirmed(detail, "RUN STOP TEST"):
            return
        self._launch_writing_test(
            CryoconStopTest(self.link, self.queue, self.stop_event, arm=arm),
            "STOP test running (writing)...")

    def _start_settings_test(self):
        """The same typed confirmation, for the test that writes settings."""
        if self.worker is not None and self.worker.is_alive():
            return
        if self.link is None or not self.link.is_connected:
            messagebox.showerror("Not Connected", "Connect first.")
            return
        detail = (
            "This WRITES to the Cryocon.\n\n"
            "It changes P, I, D, ramp rate, setpoint, range, manual power and "
            "control type once, reads each one back, and restores it. It runs "
            "only if the loops are OFF, and never engages them.\n\n"
            "Do not change anything on the front panel while it runs "
            "(about 20 s).\n\n"
            "Type  RUN SETTINGS TEST  to continue:")
        if not self._confirmed(detail, "RUN SETTINGS TEST"):
            return
        self._launch_writing_test(
            CryoconSettingsTest(self.link, self.queue, self.stop_event),
            "Settings test running (writing)...")

    def _confirmed(self, detail, phrase):
        answer = simpledialog.askstring(
            "Confirm a test that writes", detail, parent=self.root)
        if (answer or "").strip().upper() == phrase:
            return True
        self._log_line("")
        self._log_line("Test cancelled - nothing was written.")
        return False

    def _launch_writing_test(self, test, status):
        try:
            self.saved_timeout = self.link.instrument.timeout
            self.link.instrument.timeout = CC34_SURVEY_TIMEOUT_MS
        except Exception:
            self.saved_timeout = None

        self.stop_event.clear()
        self.run_btn.config(state='disabled')
        self.stop_test_btn.config(state='disabled')
        self.settings_test_btn.config(state='disabled')
        self.stop_btn.config(state='normal')
        self.save_btn.config(state='disabled')
        self.copy_btn.config(state='disabled')
        self.disconnect_btn.config(state='disabled')
        self.progress.config(value=0, maximum=100)
        self.status_var.set(status)
        self._log_line("")

        self._writing_test = test
        self.worker = threading.Thread(target=test.run, daemon=True)
        self.worker.start()
        self._pump()

    # -- running --

    def _start(self):
        if self.worker is not None and self.worker.is_alive():
            return
        if self.link is None or not self.link.is_connected:
            messagebox.showerror("Not Connected", "Connect first.")
            return
        deep = {key for key, var in self.deep_vars.items() if var.get()}

        # A probe that is not answered costs one whole timeout.
        try:
            self.saved_timeout = self.link.instrument.timeout
            self.link.instrument.timeout = CC34_SURVEY_TIMEOUT_MS
        except Exception:
            self.saved_timeout = None

        self.stop_event.clear()
        self.run_btn.config(state='disabled')
        self.stop_btn.config(state='normal')
        self.save_btn.config(state='disabled')
        self.copy_btn.config(state='disabled')
        self.disconnect_btn.config(state='disabled')
        self.progress.config(value=0, maximum=100)
        self.status_var.set("Running...")
        self._log_line("")

        survey = CryoconSurvey(self.link, self.queue, self.stop_event, deep)
        self.worker = threading.Thread(target=survey.run, daemon=True)
        self.worker.start()
        self._pump()

    def _stop(self):
        self.stop_event.set()
        self.status_var.set("Stopping...")

    def _pump(self):
        """Drain the worker's queue on the Tk thread."""
        try:
            while True:
                item = self.queue.get_nowait()
                kind = item[0]
                if kind == "line":
                    self._log_line(item[1])
                elif kind == "progress":
                    done, total = item[1], item[2]
                    self.progress.config(value=done, maximum=max(1, total))
                    self.status_var.set(f"Probe {done} of {total}")
                elif kind == "done":
                    self._finish()
                    return
        except queue.Empty:
            pass
        self.after_id = self.root.after(self.POLL_MS, self._pump)

    def _finish(self):
        self.after_id = None
        self._writing_test = None
        self._restore_timeout()
        self.run_btn.config(state='normal')
        self.stop_btn.config(state='disabled')
        self.save_btn.config(state='normal')
        self.copy_btn.config(state='normal')
        self.disconnect_btn.config(state='normal')
        self._sync_stop_test()
        self.status_var.set("Finished.")
        self.progress.config(value=self.progress["maximum"])
        path = self._autosave()
        if path:
            self._log_line("")
            self._log_line(f"Log saved to: {path}")
        if getattr(self, "_close_when_done", False):
            if self.worker is not None:
                self.worker.join(timeout=5.0)
            self._on_closing()

    def _restore_timeout(self):
        if self.saved_timeout is None:
            return
        try:
            self.link.instrument.timeout = self.saved_timeout
        except Exception:
            pass
        self.saved_timeout = None

    # -- the log --

    def _text(self):
        return "\n".join(self.lines) + "\n"

    def _autosave(self):
        """Write the log out without being asked.

        The whole value of this program is the file that leaves the lab
        with you, and a save dialog at the end of a long session is one
        more thing to forget.
        """
        name = f"CC34_diagnostics_{datetime.now():%Y%m%d_%H%M%S}.txt"
        path = os.path.join(os.path.expanduser("~"), name)
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self._text())
                handle.flush()
                os.fsync(handle.fileno())
            return path
        except Exception as exc:
            self._log_line(f"Could not auto-save the log: {exc}")
            return None

    def _save_as(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".txt",
            filetypes=[("Text file", "*.txt"), ("All files", "*.*")],
            initialfile=f"CC34_diagnostics_"
                        f"{datetime.now():%Y%m%d_%H%M%S}.txt")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self._text())
            self._log_line(f"Log saved to {path}")
        except Exception as exc:
            messagebox.showerror("Save Failed", str(exc), parent=self.root)

    def _copy(self):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self._text())
            self.status_var.set("Copied to clipboard.")
        except Exception as exc:
            messagebox.showerror("Copy Failed", str(exc), parent=self.root)

    # -- teardown --

    def _on_closing(self):
        """The survey writes nothing, so it closes without asking. A test
        that writes is different: closing half way could leave the loops
        engaged, so the window stays until its clean-up has finished."""
        self.stop_event.set()
        test = getattr(self, "_writing_test", None)
        if (test is not None and self.worker is not None
                and self.worker.is_alive()):
            if not getattr(self, "_close_when_done", False):
                self._close_when_done = True
                self.status_var.set("Cleaning up, then closing...")
                self._log_line("Closing once the test has put things back.")
            return
        if self.after_id is not None:
            try:
                self.root.after_cancel(self.after_id)
            except Exception:
                pass
            self.after_id = None
        worker = getattr(self, "worker", None)
        if worker is not None and worker.is_alive():
            worker.join(timeout=5.0)
        if worker is None or not worker.is_alive():
            self._restore_timeout()
            if self.link:
                try:
                    self.link.close()
                except Exception:
                    pass
                self.link = None
        self.root.destroy()


# ---------------------------------------------------------------------------
# MAIN ENTRY POINT
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    root = tk.Tk()
    if not PYVISA_AVAILABLE:
        messagebox.showwarning(
            "PyVISA Missing",
            "PyVISA is not installed, so no instrument can be reached.\n\n"
            "  pip install pyvisa pyvisa-py\n\n"
            "The window will open so you can read what this tool does.")
    app = DiagnosticsGUI(root)
    root.mainloop()
