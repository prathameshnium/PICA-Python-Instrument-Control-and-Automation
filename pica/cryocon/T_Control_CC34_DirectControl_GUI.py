"""
Module: T_Control_CC34_DirectControl_GUI.py
Purpose: Direct command workbench GUI for the Cryocon (Cryogenic Control
         Systems) Model 34 Cryogenic Temperature Controller.
         Sends individual SCPI commands for control-loop PID gains,
         setpoint, ramp rate, control type, heater range, heater load,
         manual power, input configuration
         (units, sensor index, name), alarms, over-temperature disconnect,
         keypad lockout, display settings and control engage/disengage.

         Cryocon equivalent of T_Control_L350_DirectControl_GUI.py.

         Non-destructive disconnect: the instrument retains all settings
         after the programme closes. Disconnect never sends STOP, never
         changes a loop, and never sends *RST.

SCPI commands verified against:
  - Cryo-con User's Guide, Model 32 / 32B (Remote Operation chapter).
    The Cryo-con SCPI command set is common across the product family
    (Models 24C / 32 / 32B / 34 / 62); the Model 34 adds a second control
    loop, four input channels and relays.
    https://pf18b.neocities.org/docu/Cryocon_32_Temperature_Controller.pdf

Instrument facts used here (from that manual):
  - Input channels are addressed as A, B, C, D (or CHA, CHB, ...)
  - INPUT? <ch> reports temperature in that channel's OWN display units
  - Loop 1 is the primary heater (50 W into 50 ohm / 25 W into 25 ohm),
    with ranges in watts (see v1.6 below; the Model 32's Hi / Mid / Low
    words are not Model 34 values)
  - LOOP:PGAIN 0-1000 (unitless), LOOP:IGAIN 0-1000 SECONDS,
    LOOP:DGAIN 0-1000 inverse seconds
  - LOOP:SETPT allowed 0 K to 1000 K, LOOP:RATE 0-100 units/min
  - CONTROL engages the loops, STOP disengages them and drops the heaters
  - Over Temperature Disconnect (OVERTEMP:*) is the safety cut-out
  - GPIB: factory address 12, EOI framing, no EOS terminator
  - *RST is a HARDWARE reset: the instrument is unreachable for ~15 s

v1.1, 28 Aug 2026. Changes after a failed session on a Model 34
Rev 3.03A at GPIB1::12:
  - the first '*IDN?' of a session could die inside viWrite with
    VI_ERROR_TMO even though the bus scan had just identified the
    instrument. connect() now settles after opening the session and retries
    the first query, which is what connecting a second time by hand did;
  - every VISA operation is paced, so commands are never sent back to back
    into a slow firmware revision;
  - the 1 Hz status poll used to fire more than thirty queries in one burst
    on the Tk main thread. It is now staged: each tick asks one small group
    and the panel cycles through the groups, which keeps the window
    responsive and stops the instrument being flooded;
  - readings that come back as Cryo-con status strings ('-------' for a
    sensor fault, '.......' for a reading off the calibration curve) are
    reported as those conditions instead of raising a bare number error.

v1.4, 25 Sep 2026. Addresses the control loops BY NAME (HEATER = loop 1,
AOUT = loop 2), which is the only form the lab Model 34 answers; the
numbered form stays as a probed fallback.

v1.6, 23 Dec 2026. Live polling asks its questions in the background, so the
window no longer freezes while the instrument does not answer. A button
pressed while a question is open still waits for that one answer.

v1.5, 25 Sep 2026. Live polling tells a refused query from a dead bus.
The lab unit refuses CONTROL?, and each poll cycle paid a 10 s timeout
for it on the Tk thread; a genuinely dead bus was polled for ever,
because every field swallowed its own timeout. A field that has never
answered is now asked once and then left alone; a timeout on one that
has answered stops polling. See DirectControlGUI._poll_field.

v1.6, 21 Oct 2026. Commands brought in line with the Model 34 manual
(Edition 4, Remote Command Summary pp. 198-205) and with what the lab
unit answered on 17 and 25 Sep 2026:
  - heater range is sent in watts as the manual lists them, 50W / 5.0W /
    0.5W / 0.05W for a 50 ohm load and 25W / 2.5W / 0.3W / 0.03W for
    25 ohm. The lab unit itself answers HEATER:RANGE? with '5.0W'. The
    load is read from the instrument before a range is sent, so a range
    from the other load's list never goes out;
  - the sensor curve is assigned with INPUT <ch>:SENIX, a Master Sensor
    Table index (factory 0-14, user curve n = index n + 14). ISENIX and
    USENIX are Model 32 commands; both time out on the lab unit, so the
    old panel's curve assignment never reached it;
  - the Output Limits panel (MAXPWR / MAXSET) and the SENPR? raw-reading
    query are gone. None is in the Model 34 manual and the lab unit
    refuses all three under either loop prefix.

v1.3, 17 Sep 2026. Adds "Run Self-Test (read-only survey)" to the
Advanced / System panel. The mnemonics above were verified against the
Model 32/32B manual, and the Model 34's own manual does not document all
of them: INPUT:SENPR, INPUT:ISENIX, INPUT:USENIX, LOOP:MAXPWR,
LOOP:MAXSET and LOOP:OUTPWR are absent from it.

On 2026-09-25 that turned out to be only half the story. This firmware
addresses its control loops BY NAME - HEATER is loop 1, AOUT is loop 2 -
and every numbered 'LOOP <n>:...' times out, in every spelling. So none
of the setpoint, PID, range, load or heater commands this module sent
had ever reached the lab controller, silently, because a Cryo-con
refuses by not answering. Under the name prefix the unit answers the
UNDOCUMENTED OUTPWR? and refuses the documented HTRREAD?, so the manual
is wrong in both directions at once. Both forms are kept and the right
one is settled per connection: see LOOP_NAMES and _probe_loop_prefix().

LOOP:OUTPWR turned out to
be absent from the 24C manual too, and had been sitting in the dielectric
temperature scan's per-sweep heater read, where a Cryo-con's way of
refusing an unknown command - no reply at all, so a VISA timeout - fed a
retry-forever reconnect loop. The self-test sends every query these
programmes rely on, times it, records the reply verbatim and reports
which mnemonics THIS unit accepts. It also sweeps the Master Sensor
Table index by index - what sensor types this controller supports, which
user slots hold a calibrated curve, what type strings the firmware
itself uses and which curve each input is running on - because the
manual's Appendix A gives two contradictory answers for where the user
block starts. It writes nothing, so it is safe to run against a
controller driving a live experiment.

NOTE on the integral term: on a Cryocon, I is a time in SECONDS and a
LARGER value means SLOWER integral action. This is the opposite sense to
the Lake Shore 350, where a larger I is faster. Lakeshore PID numbers must
not be copied across.
"""

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, Canvas, filedialog
import os
import queue
import re
import threading
import time
import traceback
from datetime import datetime

# threading + queue are used by ONE feature: the read-only self-test at the
# bottom of this file. It deliberately sends commands the instrument may not
# answer, and a probe that waits out a VISA timeout on the Tk thread freezes
# the window. filedialog is the self-test's 'Save Log As...'. Everything else
# in this programme still runs on the Tk thread.

# --- Optional Packages ---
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

import runpy
from multiprocessing import Process


# ---------------------------------------------------------------------------
# UTILITY LAUNCHERS (identical to reference programme)
# ---------------------------------------------------------------------------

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
    """Wrapper to execute a script in its own directory via runpy."""
    try:
        os.chdir(os.path.dirname(script_path))
        import sys
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in "
              f"{os.path.basename(script_path)} ---")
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


def pica_sibling(*parts):
    """Absolute path to a module inside the pica package, or ''.

    pica_utility() only reaches pica/utils. The curve loader is a Cryo-con
    module and lives beside this one, so it needs its own resolver rather
    than a hard-wired '..' that breaks the moment a file is moved.
    """
    if not PICA_ROOT:
        return ""
    path = os.path.join(PICA_ROOT, *parts)
    return path if os.path.exists(path) else ""


def launch_curve_loader():
    """Open the sensor curve loader in its own process.

    A Model 34 has no Cernox curve of its own, so a calibrated Cernox has to
    be installed as one of its twelve user curves before the Sensor Index
    field above can point at it. That is what the loader does; this window
    cannot, because sending a curve is a 130-line CALCUR transfer rather than
    a single command.

    Launched as a separate process, like every other utility here, so a
    curve transfer never shares a VISA session with the control panel.
    """
    path = pica_sibling("cryocon", "Sensor_Curve_Loader_CC34_GUI.py")
    if not path:
        messagebox.showerror(
            "Sensor Curve Loader Not Available",
            "Sensor_Curve_Loader_CC34_GUI.py could not be found.\n\n"
            "This module is running outside the pica package, so its sibling "
            "modules are not reachable. Everything else in this window works "
            "normally; copy the loader into pica/cryocon/ to get this button "
            "back.")
        return False
    try:
        Process(target=run_script_process, args=(path,)).start()
        return True
    except Exception as e:
        messagebox.showerror("Launch Error",
                             f"Failed to launch the Sensor Curve Loader: {e}")
        return False


# ---------------------------------------------------------------------------
# BACKEND: Cryocon Model 34 Instrument Control
# ---------------------------------------------------------------------------

# A Cryo-con replies to *IDN? with something like
# "Cryocon,Model 34,204683,3.18A". Both spellings of the maker name are in
# circulation, so both are accepted.
CRYOCON_IDN_MARKERS = ("CRYOCON", "CRYO-CON")

# VISA resource kinds worth probing during a scan. Serial ports are left
# alone: on a Windows rack ASRL1 is as likely to be a UPS or a Bluetooth port
# as an instrument, and a *IDN? at one of those blocks for the whole timeout.
PROBE_RESOURCE_PREFIXES = ("GPIB", "USB", "TCPIP")

# Lab address hint (not the factory 12), used only as a last-resort hint.
# Identification is by
# *IDN? content, so a re-addressed Cryocon is still found.
# The lab's Cryocon 34 was moved to IEEE address 23 on 3 Sep 2026: 12 is the
# shared factory default of the Cryocon, the Lakeshore 340/350 and the 6221.
# Board-independent hint ("::23::INSTR" matches GPIB0 or GPIB1); *IDN? decides.
CRYOCON_ADDRESS_HINT = "::23::INSTR"

# Short timeout for the identification pass so one silent address cannot
# stall the whole scan.
IDN_SCAN_TIMEOUT_MS = 1200


# ===============================================================================
# CRYOCON LINK HARDENING  (read-only; inlined so each module stays standalone)
# ===============================================================================
#
# Two failures seen on a Cryo-con Model 34 Rev 3.03A at GPIB1::12, 28 Aug 2026:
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
# The hardening itself sends nothing but '*IDN?'; CryoconLink.write() below
# exists only for this module's control commands. GPIB device clear is an
# interface message rather than a SCPI command, but its effect is
# device-dependent and the Cryo-con guide does not document it, so it stays
# off unless ALLOW_DEVICE_CLEAR_ON_RETRY is turned on deliberately.

CRYOCON_TIMEOUT_MS = 10000          # per-operation VISA timeout
CRYOCON_OPEN_SETTLE_S = 0.30        # pause after open, before the first command
CRYOCON_MIN_GAP_S = 0.08            # minimum gap between consecutive operations
CRYOCON_CONNECT_ATTEMPTS = 3        # tries for the first '*IDN?'
CRYOCON_RETRY_WAIT_S = 1.5          # pause between those tries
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
    In this module that caller is Cryocon34Backend._write(), which every
    control command goes through.
    """

    # Live polling asks from its own thread: one exchange at a time, or a
    # reply would be read as the answer to another question.
    _io_lock = threading.RLock()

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
        with self._io_lock:
            if self.instrument is None:
                raise ConnectionError("Not connected to the Cryocon.")
            self._pace()
            try:
                reply = self.instrument.query(command)
            finally:
                self._last_io = time.time()
        return reply.strip()

    def write(self, command):
        """Only the direct-control module calls this."""
        with self._io_lock:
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
        with self._io_lock:
            self._drop_session()


class Cryocon34Backend:
    """
    Backend for Cryocon Model 34 communication.

    All SCPI commands are verified against the Cryo-con User's Guide
    (Remote Operation chapter); the command set is shared across the
    Cryo-con family.

    Disconnect is non-destructive: it only closes the VISA resource.
    No *RST, no STOP, no loop/heater/setpoint changes on disconnect.
    The instrument continues operating autonomously with its current
    settings.
    """

    # --- Input channels on a Model 34 ---
    INPUT_CHANNELS = ['A', 'B', 'C', 'D']

    # --- Control loops (Loop 1 is the primary heater) ---
    LOOPS = ['1', '2']

    # --- How this firmware ADDRESSES those loops -------------------------
    #
    # Settled on the lab unit 2026-09-25, five diagnostic runs agreeing
    # exactly (Untracked_Stuff/Lab_Imports/log_25_09_26/): a Model 34 at
    # Rev 3.03A addresses its control loops BY NAME, not by number.
    #
    #   HEATER:SETPT?  -> '330.000000K'      LOOP 1:SETPT?  -> TIMEOUT
    #   AOUT:SETPT?    -> '100.000000K'      LOOP 2:SETPT?  -> TIMEOUT
    #
    # 15 name-form queries answered; 0 of the numbered form did, in any
    # spelling. Every command this backend sent before that run was
    # numbered, so none of them ever reached the instrument - PICA could
    # not control this unit at all, silently, because an unrecognised
    # Cryo-con command is answered with nothing rather than an error.
    #
    # The numbered form is what the manual's LOOP chapter documents and is
    # presumably what a Model 32/32B takes, so it is kept as a fallback
    # rather than deleted: the prefix is settled ONCE per connection by
    # _probe_loop_prefix() and then reused, never guessed per command.
    LOOP_NAMES = {'1': 'HEATER', '2': 'AOUT'}

    # --- Display units for INPUT <ch>:UNITS ---
    DISPLAY_UNITS = {
        'K': "Kelvin",
        'C': "Celsius",
        'F': "Fahrenheit",
        'S': "Sensor units (V or Ohms)",
    }

    # --- Control types for LOOP <n>:TYPE ---
    CONTROL_TYPES = {
        'Off': "Loop disabled",
        'PID': "Closed loop PID",
        'Man': "Manual power (uses PMANUAL)",
        'Table': "PID table lookup",
        'RampP': "PID with setpoint ramping (uses RATE)",
    }

    # --- Loop 1 heater ranges (LOOP 1:RANGE), per heater load in ohms ---
    # Model 34 manual, LOOP 1:RANGE: the values are full-scale watts and
    # depend on the load. The lab unit answers RANGE? with '5.0W'.
    HEATER_RANGES = {
        '50': ['50W', '5.0W', '0.5W', '0.05W'],
        '25': ['25W', '2.5W', '0.3W', '0.03W'],
    }

    # --- Master Sensor Table indices for INPUT <ch>:SENIX ---
    # Measured on the lab unit 17 Sep 2026: factory block 0-14, twelve user
    # slots 15-26 (user curve n = index n + 14), nothing past 26. Index 0
    # is 'no sensor' and disables readings on that input.
    SENSOR_INDEX_MAX = 26

    # --- Display filter time constants (SYSTEM:DISTC), seconds ---
    DISPLAY_TIME_CONSTANTS = ['0.5', '1', '2', '4', '8', '16', '32', '64']

    def __init__(self, log=None):
        self.link = None
        self.rm = None
        # Settled once per connection by _probe_loop_prefix(). 'name' until
        # an instrument says otherwise: see LOOP_NAMES above for why the
        # default is the name form and not the manual's numbered one.
        self.loop_prefix_mode = 'name'
        # Settled once per connection by _probe_heater_query(). The lab unit
        # answers HEATER:OUTPWR? and refuses HEATER:HTRREAD?, which is the
        # opposite of what the manual documents.
        self.heater_query = None
        self.log = log if callable(log) else (lambda msg: print(msg))
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"Could not initialize VISA: {e}")
                self.rm = None
        else:
            print("PyVISA not available.")

    @property
    def cryocon(self):
        """The live VISA resource, or None. Kept for older callers."""
        return self.link.instrument if self.link else None

    # -- Connection management --

    def connect(self, visa_address):
        """
        Open VISA connection and query *IDN?.
        Returns the identification string.
        """
        if not self.rm:
            raise ConnectionError(
                "PyVISA ResourceManager not available. "
                "Install pyvisa and a VISA backend (NI-VISA or pyvisa-py).")
        # CryoconLink opens the session, waits for it to settle and retries
        # the first '*IDN?'. That first command is the one that timed out
        # inside viWrite when a bus scan had just finished.
        self.link = CryoconLink(visa_address, log=self.log)
        idn = self.link.idn
        # This module drives heaters, setpoints and control loops. GPIB
        # addresses get changed, so confirm what actually answered before
        # sending it a LOOP or CONTROL command; refuse anything that is not a
        # Cryo-con rather than write control commands into a stranger.
        if not is_cryocon_idn(idn):
            self.disconnect()
            raise ConnectionError(
                f"{visa_address} is not a Cryo-con: it identifies itself as "
                f"'{idn}'. Refusing to send control commands. Scan the bus "
                f"and pick the Cryocon's actual address (it does not have to "
                f"be {CRYOCON_ADDRESS_HINT}).")
        # Two read-only probes, here rather than inside the control panels,
        # so the addressing form and the heater read-back mnemonic are known
        # before the first command is built and are never guessed again.
        self._probe_loop_prefix()
        self._probe_heater_query()
        return idn

    def identify_resources(self, resources):
        """Return {resource: idn} for every resource that answers *IDN?.

        Never raises: an address that is busy, silent or not SCPI simply does
        not appear in the result. Serial resources are not probed at all.
        """
        found = {}
        if not self.rm:
            return found
        for res in resources:
            if not str(res).upper().startswith(PROBE_RESOURCE_PREFIXES):
                continue
            inst = None
            try:
                inst = self.rm.open_resource(res)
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
        return found

    def disconnect(self):
        """
        Non-destructive disconnect.
        Only closes the VISA resource handle. Does NOT:
          - send *RST
          - send STOP or disengage the control loops
          - change PID, range, setpoint, or any setting
        The instrument retains all current settings and continues
        operating autonomously.
        """
        if self.link:
            try:
                self.link.close()
            except Exception as e:
                print(f"  Warning during disconnect: {e}")
            finally:
                self.link = None
                # The next instrument may not be this one.
                self.loop_prefix_mode = 'name'
                self.heater_query = None

    @property
    def is_connected(self):
        return self.link is not None and self.link.is_connected

    # -- Low-level command helpers --

    def _write(self, command):
        """Send a SCPI write command. Raises if not connected.

        Paced: consecutive operations are held apart by
        CRYOCON_MIN_GAP_S, because back-to-back traffic is what left this
        firmware revision refusing to accept the next byte.
        """
        if not self.link:
            raise ConnectionError("Not connected to instrument.")
        self.link.write(command)

    def _query(self, command):
        """Send a SCPI query and return stripped response."""
        if not self.link:
            raise ConnectionError("Not connected to instrument.")
        return self.link.query(command)

    @staticmethod
    def _to_float(raw, what):
        """Parse a numeric response, with a readable error on junk.

        Percent signs are stripped first; the rest is handed to
        parse_cryocon_number, which knows the instrument's status strings
        and tolerates a trailing unit character.
        """
        return parse_cryocon_number(str(raw).strip().rstrip('%'), what)

    @staticmethod
    def _check_loop(loop):
        if str(loop) not in Cryocon34Backend.LOOPS:
            raise ValueError(f"Loop must be 1 or 2, got {loop}")
        return str(loop)

    # -- Loop addressing: name form or numbered form --

    def _probe_loop_prefix(self):
        """Settle how this controller wants its loops addressed. Once.

        Read-only: both probes are queries, so nothing about the running
        experiment changes. Called from connect(), after the *IDN? check,
        so the answer is in hand before any control command is built.

        Falls back to the name form if NEITHER answers, because that is
        what the lab unit takes and because the alternative - defaulting to
        a form known not to work there - is the bug this replaces.
        """
        for mode, probe in (('name', 'HEATER:SETPT?'),
                            ('number', 'LOOP 1:SETPT?')):
            try:
                reply = self._query(probe)
            except Exception:
                continue
            if str(reply).strip():
                self.loop_prefix_mode = mode
                self.log(f"  Loop addressing: {mode} form "
                         f"({probe} answered '{str(reply).strip()}').")
                return mode
        self.loop_prefix_mode = 'name'
        self.log("  Loop addressing: neither HEATER:SETPT? nor "
                 "LOOP 1:SETPT? answered. Defaulting to the name form "
                 "(HEATER/AOUT), which is what the lab Model 34 takes. "
                 "Control commands may not reach this unit - check the "
                 "CC34 diagnostics tool.")
        return 'name'

    def _loop(self, loop):
        """The command prefix for a loop, in whichever form this unit takes.

        '1' -> 'HEATER' or 'LOOP 1'.  Every loop command is built through
        this, so the form is decided in exactly one place.
        """
        loop = self._check_loop(loop)
        if self.loop_prefix_mode == 'number':
            return f"LOOP {loop}"
        return self.LOOP_NAMES[loop]

    # -- PID gains (Manual: LOOP:PGAIN / IGAIN / DGAIN) --
    # P: 0 to 1000, unitless
    # I: 0 to 1000 SECONDS   (larger = slower integral action)
    # D: 0 to 1000 inverse seconds (usually 0 for cryogenic work)

    def set_pid(self, loop, p, i, d):
        """Set the three gain terms for the given loop (1 or 2)."""
        loop = self._check_loop(loop)
        if not (0 <= p <= 1000):
            raise ValueError(f"P must be 0-1000, got {p}")
        if not (0 <= i <= 1000):
            raise ValueError(f"I must be 0-1000 seconds, got {i}")
        if not (0 <= d <= 1000):
            raise ValueError(f"D must be 0-1000 /second, got {d}")
        cmd = f"{self._loop(loop)}:PGAIN {p};IGAIN {i};DGAIN {d}"
        self._write(cmd)
        return cmd

    def get_pid(self, loop):
        """Query the gain terms. Returns (P, I, D) as floats."""
        loop = self._check_loop(loop)
        prefix = self._loop(loop)
        p = self._to_float(self._query(f"{prefix}:PGAIN?"), "PGAIN?")
        i = self._to_float(self._query(f"{prefix}:IGAIN?"), "IGAIN?")
        d = self._to_float(self._query(f"{prefix}:DGAIN?"), "DGAIN?")
        return p, i, d

    # -- Setpoint (Manual: LOOP:SETPT, LOOP:RATE, LOOP:TYPE) --
    # SETPT allowed values are 0 K to 1000 K, in the display units of the
    # loop's source channel. RATE is in units/minute, 0 to 100.

    def set_setpoint_immediate(self, loop, value):
        """
        Set the setpoint with no ramping.
        Sends <loop>:TYPE PID (leaving ramp mode if it was active) then
        <loop>:SETPT <value>, where <loop> is _loop() (HEATER/AOUT or LOOP <n>).
        """
        loop = self._check_loop(loop)
        if not (0 <= value <= 1000):
            raise ValueError(f"Setpoint must be 0-1000 K, got {value}")
        cmd = f"{self._loop(loop)}:TYPE PID;SETPT {value}"
        self._write(cmd)
        return cmd

    def set_setpoint_with_ramp(self, loop, value, rate_per_min):
        """
        Set the setpoint with a controlled ramp.
        Sends <loop>:RATE <rate>, <loop>:TYPE RampP, then SETPT (prefix from _loop()).
        Rate is in display units per minute, 0 to 100.
        """
        loop = self._check_loop(loop)
        if not (0 <= value <= 1000):
            raise ValueError(f"Setpoint must be 0-1000 K, got {value}")
        if not (0 < rate_per_min <= 100):
            raise ValueError(
                f"Ramp rate must be >0 and <=100 K/min, got {rate_per_min}")
        cmd = f"{self._loop(loop)}:RATE {rate_per_min};TYPE RampP;SETPT {value}"
        self._write(cmd)
        return cmd

    def get_setpoint(self, loop):
        """Query the current setpoint for the given loop."""
        loop = self._check_loop(loop)
        return self._to_float(
            self._query(f"{self._loop(loop)}:SETPT?"), "SETPT?")

    def set_rate(self, loop, rate_per_min):
        """Set the ramp rate (units/minute) without touching the setpoint."""
        loop = self._check_loop(loop)
        if not (0 <= rate_per_min <= 100):
            raise ValueError(
                f"Ramp rate must be 0-100 K/min, got {rate_per_min}")
        cmd = f"{self._loop(loop)}:RATE {rate_per_min}"
        self._write(cmd)
        return cmd

    def get_rate(self, loop):
        """Query the ramp rate in units/minute."""
        loop = self._check_loop(loop)
        return self._to_float(
            self._query(f"{self._loop(loop)}:RATE?"), "RATE?")

    def get_ramp_status(self, loop):
        """Query whether a ramp is in progress. Returns 'ON' or 'OFF'."""
        loop = self._check_loop(loop)
        return self._query(f"{self._loop(loop)}:RAMP?")

    # -- Control type and source channel (Manual: LOOP:TYPE / LOOP:SOURCE) --

    def set_loop_type(self, loop, control_type):
        """Set the loop control type (Off / PID / Man / Table / RampP)."""
        loop = self._check_loop(loop)
        if control_type not in self.CONTROL_TYPES:
            raise ValueError(
                f"Control type must be one of "
                f"{list(self.CONTROL_TYPES)}, got {control_type}")
        cmd = f"{self._loop(loop)}:TYPE {control_type}"
        self._write(cmd)
        return cmd

    def get_loop_type(self, loop):
        """Query the loop control type."""
        loop = self._check_loop(loop)
        return self._query(f"{self._loop(loop)}:TYPE?")

    def set_loop_source(self, loop, channel):
        """Set which input channel the loop controls from."""
        loop = self._check_loop(loop)
        if channel not in self.INPUT_CHANNELS:
            raise ValueError(
                f"Channel must be one of {self.INPUT_CHANNELS}, "
                f"got {channel}")
        cmd = f"{self._loop(loop)}:SOURCE CH{channel}"
        self._write(cmd)
        return cmd

    def get_loop_source(self, loop):
        """Query the loop's controlling input channel (e.g. 'CHA')."""
        loop = self._check_loop(loop)
        return self._query(f"{self._loop(loop)}:SOURCE?")

    # -- Heater range and load (Manual: LOOP 1:RANGE / LOOP 1:LOAD) --
    # Both are Loop 1 (primary heater) commands only.

    def set_range(self, range_value, load=None):
        """Set the Loop 1 heater range, in watts for the fitted load.

        With no load given the instrument is asked (LOAD?), so a range
        from the other load's list is refused here instead of being sent
        and silently ignored.
        """
        if load is None:
            load = self.get_load()
        load = str(load).strip().upper().rstrip('OHMS').strip()
        if load not in self.HEATER_RANGES:
            raise ValueError(f"Heater load must be 50 or 25 ohm, got {load}")
        if range_value not in self.HEATER_RANGES[load]:
            raise ValueError(
                f"Range for a {load} ohm load must be one of "
                f"{self.HEATER_RANGES[load]}, got {range_value}")
        cmd = f"{self._loop(1)}:RANGE {range_value}"
        self._write(cmd)
        return cmd

    def get_range(self):
        """Query the Loop 1 heater range."""
        return self._query(f"{self._loop(1)}:RANGE?")

    def set_load(self, ohms):
        """Set the Loop 1 heater load resistance (50 or 25 ohm)."""
        if str(ohms) not in ('50', '25'):
            raise ValueError(f"Load must be 50 or 25 ohm, got {ohms}")
        cmd = f"{self._loop(1)}:LOAD {ohms}"
        self._write(cmd)
        return cmd

    def get_load(self):
        """Query the Loop 1 heater load resistance."""
        return self._query(f"{self._loop(1)}:LOAD?")


    # -- Manual power (Manual: LOOP:PMANUAL) --
    # Only used while the loop's TYPE is Man.

    def set_manual_power(self, loop, percent):
        """Set the manual output power (percent of full scale)."""
        loop = self._check_loop(loop)
        if not (0 <= percent <= 100):
            raise ValueError(
                f"Manual power must be 0-100 %, got {percent}")
        cmd = f"{self._loop(loop)}:PMANUAL {percent}"
        self._write(cmd)
        return cmd

    def get_manual_power(self, loop):
        """Query the manual output power setting in percent."""
        loop = self._check_loop(loop)
        return self._to_float(
            self._query(f"{self._loop(loop)}:PMANUAL?"), "PMANUAL?")

    # -- Output readback --
    #
    # The manual documents HTRREAD? and does not document OUTPWR? at all.
    # The lab unit does the opposite: under the name prefix it answers
    # OUTPWR? with '0' and refuses HTRREAD? outright (2026-09-25, five runs).
    # So the mnemonic cannot be taken from the manual OR from the earlier
    # correction - it has to be asked of the instrument, once, and the
    # answer kept. Order below puts the one that works on the lab unit
    # first; the rest are for other firmware.
    HEATER_READ_CANDIDATES = ('OUTPWR?', 'HTRREAD?', 'HTRR?')

    def _probe_heater_query(self):
        """Settle which heater read-back mnemonic this unit answers.

        All queries, so nothing is disturbed. Sets self.heater_query to the
        sub-mnemonic that answered, or leaves it None - in which case the
        read-back reads NaN and, importantly, sends NOTHING further. A
        refused Cryo-con command costs a full VISA timeout and looks exactly
        like a dead bus, so retrying one per poll is what turns a logging
        column into a night of spurious reconnects.
        """
        prefix = self._loop(1)
        for candidate in self.HEATER_READ_CANDIDATES:
            try:
                reply = self._query(f"{prefix}:{candidate}")
            except Exception:
                continue
            if str(reply).strip():
                self.heater_query = candidate
                self.log(f"  Heater read-back: {prefix}:{candidate} "
                         f"answered '{str(reply).strip()}'.")
                return candidate
        self.heater_query = None
        self.log("  Heater read-back: none of "
                 f"{', '.join(self.HEATER_READ_CANDIDATES)} answered under "
                 f"'{prefix}:'. Heater output will read NaN and will not be "
                 "asked for again this session.")
        return None

    def get_output_power(self, loop):
        """Commanded output power of the loop, percent of full scale.

        NaN if this controller answers no read-back mnemonic - never a
        further query, which is what keeps a refused command out of the
        poll loop.
        """
        loop = self._check_loop(loop)
        if not self.heater_query:
            return float('nan')
        return self._to_float(
            self._query(f"{self._loop(loop)}:{self.heater_query}"),
            self.heater_query)

    def get_heater_readback(self, loop):
        """Measured heater output, as the raw reply (may carry a '%')."""
        loop = self._check_loop(loop)
        if not self.heater_query:
            return 'nan'
        return self._query(f"{self._loop(loop)}:{self.heater_query}")

    # -- Temperature readings (Manual: INPUT?) --
    # INPUT? reports in the CHANNEL's display units, not always Kelvin.

    def get_temperature(self, channel):
        """Query the channel reading in its own display units."""
        raw = self._query(f"INPUT? {channel}")
        return self._to_float(raw, f"INPUT? {channel}")

    def get_alarm_status(self, channel):
        """Query the channel alarm status ('--', 'SF', 'HI' or 'LO')."""
        return self._query(f"INPUT {channel}:ALARM?")

    # -- Input configuration (Manual: INPUT:UNITS / SENIX / NAME) --

    def set_units(self, channel, units):
        """Set the channel display units (K, C, F or S)."""
        if units not in self.DISPLAY_UNITS:
            raise ValueError(
                f"Units must be one of {list(self.DISPLAY_UNITS)}, "
                f"got {units}")
        cmd = f"INPUT {channel}:UNITS {units}"
        self._write(cmd)
        return cmd

    def get_units(self, channel):
        """Query the channel display units."""
        return self._query(f"INPUT {channel}:UNITS?")

    def set_sensor_index(self, channel, index):
        """Point an input at a Master Sensor Table entry (SENIX).

        Factory curves are 0-14 and user curve n is index n + 14; 0 means
        no sensor and disables readings on the input.
        """
        if channel not in self.INPUT_CHANNELS:
            raise ValueError(
                f"Channel must be one of {self.INPUT_CHANNELS}, "
                f"got {channel}")
        if not (0 <= index <= self.SENSOR_INDEX_MAX):
            raise ValueError(
                f"Sensor index must be 0-{self.SENSOR_INDEX_MAX}, "
                f"got {index}")
        cmd = f"INPUT {channel}:SENIX {index}"
        self._write(cmd)
        return cmd

    def get_sensor_index(self, channel):
        """Query the Master Sensor Table index an input is using."""
        return self._query(f"INPUT {channel}:SENIX?")

    def get_sensor_name(self, index):
        """Query the name of a Master Sensor Table entry (SENTYPE?)."""
        return self._query(f"SENTYPE? {index}")

    def set_input_name(self, channel, name):
        """Set a custom name for an input channel (15 chars max)."""
        cmd = f'INPUT {channel}:NAME "{name}"'
        self._write(cmd)
        return cmd

    def get_input_name(self, channel):
        """Query the name of an input channel."""
        return self._query(f"INPUT {channel}:NAME?")

    # -- Alarms (Manual: INPUT:ALARM:*) --

    def set_alarm(self, channel, high, low, high_enable, low_enable):
        """Set the high/low alarm setpoints and their enables."""
        if channel not in self.INPUT_CHANNELS:
            raise ValueError(
                f"Channel must be one of {self.INPUT_CHANNELS}, "
                f"got {channel}")
        for name, value in (("High alarm", high), ("Low alarm", low)):
            # The only setter without a range check, so the only one that
            # would pass a NaN or an infinity straight to the instrument.
            if not float('-inf') < value < float('inf'):
                raise ValueError(f"{name} must be a finite number, "
                                 f"got {value}")
        if low > high:
            raise ValueError(
                f"Low alarm {low} must not exceed the high alarm {high}")
        cmd = (f"INPUT {channel}:ALARM:HIGHEST {high};"
               f"LOWEST {low};"
               f"HIENA {'YES' if high_enable else 'NO'};"
               f"LOENA {'YES' if low_enable else 'NO'}")
        self._write(cmd)
        return cmd

    def get_alarm(self, channel):
        """Query high setpoint, low setpoint and both enables."""
        high = self._query(f"INPUT {channel}:ALARM:HIGHEST?")
        low = self._query(f"INPUT {channel}:ALARM:LOWEST?")
        hiena = self._query(f"INPUT {channel}:ALARM:HIENA?")
        loena = self._query(f"INPUT {channel}:ALARM:LOENA?")
        return high, low, hiena, loena

    # -- Over Temperature Disconnect (Manual: OVERTEMP:*) --
    # Safety: if the source channel exceeds the limit, the heater is
    # disconnected. This is the Cryocon analogue of Lake Shore TLIMIT.

    def set_overtemp(self, enable, channel, temperature):
        """Configure the over-temperature disconnect."""
        if channel not in self.INPUT_CHANNELS:
            raise ValueError(
                f"Channel must be one of {self.INPUT_CHANNELS}, "
                f"got {channel}")
        if not (0 <= temperature <= 1000):
            raise ValueError(
                f"Over-temperature limit must be 0-1000 K, "
                f"got {temperature}")
        cmd = (f"OVERTEMP:SOURCE CH{channel};"
               f"TEMP {temperature};"
               f"ENABLE {'ON' if enable else 'OFF'}")
        self._write(cmd)
        return cmd

    def get_overtemp(self):
        """Query the over-temperature disconnect (enable, source, temp)."""
        enable = self._query("OVERTEMP:ENABLE?")
        source = self._query("OVERTEMP:SOURCE?")
        temp = self._query("OVERTEMP:TEMP?")
        return enable, source, temp

    # -- Control loop engage / disengage (Manual: CONTROL / STOP) --

    def control_engage(self):
        """CONTROL: activate every enabled control loop."""
        self._write("CONTROL")
        return "CONTROL"

    def control_stop(self):
        """STOP: disengage all control loops and disconnect the heaters."""
        self._write("STOP")
        return "STOP"

    def get_control_status(self):
        """Query whether the control loops are engaged ('ON' / 'OFF')."""
        return self._query("CONTROL?")

    # -- System settings (Manual: SYSTEM:*) --

    def set_lockout(self, enable):
        """Lock or unlock the front-panel keypad."""
        cmd = f"SYSTEM:LOCKOUT {'ON' if enable else 'OFF'}"
        self._write(cmd)
        return cmd

    def get_lockout(self):
        """Query the front-panel keypad lockout state."""
        return self._query("SYSTEM:LOCKOUT?")

    def set_display_resolution(self, resolution):
        """Set the front-panel display resolution (FULL, 1, 2 or 3)."""
        if str(resolution).upper() not in ('FULL', '1', '2', '3'):
            raise ValueError(
                f"Display resolution must be FULL, 1, 2 or 3, "
                f"got {resolution}")
        cmd = f"SYSTEM:DRES {resolution}"
        self._write(cmd)
        return cmd

    def get_display_resolution(self):
        """Query the front-panel display resolution."""
        return self._query("SYSTEM:DRES?")

    def set_display_time_constant(self, tc):
        """Set the display filter time constant in seconds."""
        if str(tc) not in self.DISPLAY_TIME_CONSTANTS:
            raise ValueError(
                f"Time constant must be one of "
                f"{self.DISPLAY_TIME_CONSTANTS} s, got {tc}")
        cmd = f"SYSTEM:DISTC {tc}"
        self._write(cmd)
        return cmd

    def get_display_time_constant(self):
        """Query the display filter time constant in seconds."""
        return self._query("SYSTEM:DISTC?")

    def save_to_flash(self):
        """SYSTEM:NVSAVE - persist the current configuration to flash."""
        self._write("SYSTEM:NVSAVE")
        return "SYSTEM:NVSAVE"

    def get_ambient(self):
        """Internal reference temperature, e.g. '+25C'."""
        return self._query("SYSTEM:AMBIENT?")

    def get_error_queue(self):
        """Query the instrument error queue."""
        return self._query("SYSTEM:ERROR?")

    # -- Common SCPI commands --

    def clear_status(self):
        """Send *CLS to clear status registers."""
        self._write("*CLS")

    def reset(self):
        """Send *RST. DANGEROUS: a ~15 s hardware reset to power-up
        defaults, during which the instrument answers nothing."""
        self._write("*RST")

    def get_idn(self):
        """Query *IDN? for instrument identification."""
        return self._query("*IDN?")

    # -- Scan for VISA resources --

    def scan_resources(self):
        """List available VISA resources."""
        if not self.rm:
            return []
        return self.rm.list_resources()


# ---------------------------------------------------------------------------
# FRONTEND: Direct Control GUI
# ---------------------------------------------------------------------------

class DirectControlGUI:
    """
    GUI for the Cryocon 34 Direct Control Utility.

    Each control panel sends SCPI commands independently.
    Disconnect is non-destructive - instrument settings persist.
    """

    # 1.4: loops addressed BY NAME (HEATER/AOUT). Every command this
    #      module sent before was 'LOOP <n>:...' and none of it ever
    #      reached the lab unit. See Cryocon34Backend.LOOP_NAMES.
    # 1.5: polling asks a refused query once, and stops on a dead bus.
    PROGRAM_VERSION = "1.6"
    PROGRAM_NAME = "Cryocon 34 Direct Control Utility"

    # Color scheme (identical to reference programme)
    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_INPUT_BG = '#F4EFEA'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#BA6B5E'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_BTN_BG = '#D6C8BC'
    CLR_BTN_HOVER = '#C8B6A6'
    CLR_BORDER = '#C8B8A8'
    CLR_CONSOLE_BG = '#F4EFEA'
    CLR_GRAPH_BG = '#F4EFEA'
    CLR_STATUS_OK = '#6B8E4E'
    CLR_STATUS_BAD = '#BA6B5E'

    FONT_BASE = ('Segoe UI', 11)
    FONT_TITLE = ('Segoe UI', 13, 'bold')
    FONT_CONSOLE = ('Consolas', 10)
    FONT_STATUS = ('Segoe UI', 12, 'bold')

    LEFT_PANEL_WIDTH = 520  # default sash position so the left panel starts fully visible

    # PID starting points. On a Cryocon, I is in SECONDS and larger means
    # SLOWER, so these are NOT the Lake Shore numbers and must be tuned
    # against the actual cryostat before use.
    PID_PRESETS = {
        'Gentle (P=5, I=60 s, D=0)': (5.0, 60.0, 0.0),
        'Moderate (P=20, I=20 s, D=0)': (20.0, 20.0, 0.0),
        'Aggressive (P=50, I=8 s, D=0)': (50.0, 8.0, 0.0),
    }

    def __init__(self, root):
        self.root = root
        self.root.title(
            f"{self.PROGRAM_NAME} v{self.PROGRAM_VERSION}")
        self.root.geometry("1600x950")
        self.root.minsize(1200, 750)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.backend = Cryocon34Backend(log=self.log)
        # Display units per input channel, refreshed on connect and after
        # a units change, so the 1 s poll does not re-query them every tick.
        self.channel_units = {
            ch: '' for ch in Cryocon34Backend.INPUT_CHANNELS}
        self.logo_image = None
        self.is_connected = False
        self.polling_active = False
        # Staged polling: which group the next tick refreshes, and the
        # last message logged per field so a recurring fault is reported
        # once rather than every tick.
        self._poll_stage = 0
        self._poll_notes = {}
        # What this firmware refuses is re-learned on every Start, so a
        # restart after a firmware change or a bus fix asks afresh.
        self._poll_refused = set()
        self._poll_answered = set()
        # The read-only self-test window, while one is open. Only one at a
        # time: two callers on one VISA session read each other's replies.
        self._self_test_window = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    # -----------------------------------------------------------------------
    # STYLES
    # -----------------------------------------------------------------------

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure(
            '.',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('Card.TFrame', background=self.CLR_FRAME_BG)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT)
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(10, 9),
            foreground=self.CLR_FG_LIGHT,
            background=self.CLR_BTN_BG,
            borderwidth=1,
            bordercolor='#C0B0A0',
            focusthickness=0,
            focuscolor='none')
        style.map(
            'TButton',
            background=[('active', self.CLR_BTN_HOVER),
                        ('hover', self.CLR_BTN_HOVER)],
            foreground=[('active', self.CLR_TEXT_DARK),
                        ('hover', self.CLR_TEXT_DARK)])
        style.configure(
            'Connect.TButton',
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK,
            borderwidth=0)
        style.map(
            'Connect.TButton',
            background=[('active', '#A57A5D'),
                        ('hover', '#A57A5D')])
        style.configure(
            'Disconnect.TButton',
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT,
            borderwidth=0)
        style.map(
            'Disconnect.TButton',
            background=[('active', '#A6584B'),
                        ('hover', '#A6584B')])
        style.configure(
            'TLabelframe',
            background=self.CLR_FRAME_BG,
            bordercolor='#BA6B5E')
        style.configure(
            'TLabelframe.Label',
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        style.configure(
            'TEntry',
            fieldbackground=self.CLR_GRAPH_BG,
            foreground=self.CLR_TEXT_DARK,
            insertcolor=self.CLR_TEXT_DARK)
        style.configure(
            'TCombobox',
            fieldbackground=self.CLR_GRAPH_BG,
            background=self.CLR_BTN_BG,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'TCombobox',
            fieldbackground=[('readonly', self.CLR_GRAPH_BG)],
            foreground=[('readonly', self.CLR_TEXT_DARK)],
            selectbackground=[('readonly', self.CLR_GRAPH_BG)],
            selectforeground=[('readonly', self.CLR_TEXT_DARK)])

    # -----------------------------------------------------------------------
    # WIDGET CREATION
    # -----------------------------------------------------------------------

    def create_widgets(self):
        # --- Header ---
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        font_title_main = (
            'Segoe UI', self.FONT_BASE[1] + 4, 'bold')
        ttk.Label(
            header,
            text=self.PROGRAM_NAME,
            style='Header.TLabel',
            font=font_title_main,
            foreground=self.CLR_ACCENT_GOLD).pack(
            side='left', padx=20, pady=10)

        plotter_button = ttk.Button(
            header,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)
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
            command=lambda: launch_visa_scanner(needed=('Cryocon 34',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        # --- Main paned window ---
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        # pack_propagate(False) makes the requested width stick; weight=0
        # keeps the left panel from being squeezed as the window resizes,
        # while the right panel absorbs all extra space.
        left_panel = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel.pack_propagate(False)
        self.main_pane.add(left_panel, weight=0)
        right_panel = ttk.Frame(self.main_pane)
        self.main_pane.add(right_panel, weight=1)

        self._populate_left_panel(left_panel)
        self._populate_right_panel(right_panel)

        # sashpos() has no effect until the PanedWindow is actually mapped
        # and laid out — an early call fails SILENTLY. So we (a) wait for the
        # window to be drawn, (b) measure the real required width of the
        # left-panel content instead of guessing, and (c) retry until the
        # sash position verifiably sticks.
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()  # force geometry to be computed

            content_w = self.left_scrollable_frame.winfo_reqwidth()
            if content_w > 1:
                target = content_w + 30  # scrollbar (~15px) + padding
            else:
                target = self.LEFT_PANEL_WIDTH
            pane_w = self.main_pane.winfo_width()
            if pane_w > 600:
                # Keep Live Status + Notes & Guides unclipped on 1280px+ displays
                target = min(target, max(440, int(pane_w * 0.44)))

            self.main_pane.sashpos(0, target)

            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1))

    # -- Left panel (controls) --

    def _install_mousewheel_dispatch(self):
        """Route wheel events to the scrollable canvas under the pointer and
        prevent wheel-bleed from changing TCombobox/TSpinbox values."""
        for cls in ('TCombobox', 'TSpinbox'):
            for seq in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                self.root.unbind_class(cls, seq)
        for seq in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.root.bind(seq, self._dispatch_mousewheel)

    def _find_scroll_canvas(self, widget):
        """Return the scrollable canvas owning `widget`, or None if inside a
        self-scrolling widget (Text/Listbox) or outside scrollable panels."""
        left_canvas = getattr(self, '_left_canvas', None)
        status_canvas = getattr(self, '_status_canvas', None)
        cur = widget
        while cur is not None:
            if isinstance(cur, str):
                try:
                    cur = self.root.nametowidget(cur)
                except (tk.TclError, KeyError, AttributeError):
                    return None
            if isinstance(cur, (tk.Text, tk.Listbox)):
                return None
            if cur is left_canvas:
                return left_canvas
            if cur is status_canvas:
                return status_canvas
            try:
                parent_name = cur.winfo_parent()
                cur = cur.nametowidget(parent_name) if parent_name else None
            except (tk.TclError, KeyError, AttributeError):
                return None
        return None

    def _dispatch_mousewheel(self, event):
        target = self._find_scroll_canvas(getattr(event, 'widget', None))
        if target is None:
            return
        num = getattr(event, 'num', None)
        if num == 4:
            units = -1
        elif num == 5:
            units = 1
        else:
            delta = getattr(event, 'delta', 0)
            if not delta:
                return
            units = int(-1 * (delta / 120)) if abs(delta) >= 120 else (-1 if delta > 0 else 1)
        target.yview_scroll(units, 'units')
        return 'break'

    def _populate_left_panel(self, panel):
        """Create a scrollable left panel containing all control sections."""
        canvas = tk.Canvas(
            panel,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            panel, orient='vertical', command=canvas.yview)
        scroll_frame = ttk.Frame(canvas)

        scroll_frame.bind(
            '<Configure>',
            lambda e: canvas.configure(
                scrollregion=canvas.bbox('all')))
        window_id = canvas.create_window(
            (0, 0), window=scroll_frame, anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set)

        # Keep the inner frame exactly as wide as the canvas viewport, so
        # widgets are never clipped on the right edge (they reflow instead),
        # and remember the frame so the sash logic can measure its true width.
        canvas.bind(
            '<Configure>',
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = scroll_frame
        self._left_canvas = canvas

        canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')

        self._install_mousewheel_dispatch()

        scroll_frame.grid_columnconfigure(0, weight=1)
        scroll_frame.grid_rowconfigure(99, weight=1)

        self._create_info_panel(scroll_frame, 0)
        self._create_connection_panel(scroll_frame, 1)
        self._create_engage_panel(scroll_frame, 2)
        self._create_pid_panel(scroll_frame, 3)
        self._create_setpoint_panel(scroll_frame, 4)
        self._create_range_panel(scroll_frame, 5)
        self._create_manual_output_panel(scroll_frame, 6)
        self._create_input_config_panel(scroll_frame, 8)
        self._create_alarm_panel(scroll_frame, 9)
        self._create_advanced_panel(scroll_frame, 10)
        self._create_overtemp_panel(scroll_frame, 11)
        self._create_console_panel(scroll_frame, 99)

    def _create_info_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Information')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        LOGO_SIZE = 90
        logo_canvas = Canvas(
            frame,
            width=LOGO_SIZE,
            height=LOGO_SIZE,
            bg=self.CLR_FRAME_BG,
            highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=2,
                         padx=10, pady=10)

        try:
            logo_path = pica_asset("LOGO", "UGC_DAE_CSR_NBG.png")
            if PIL_AVAILABLE and logo_path:
                img = Image.open(logo_path).resize(
                    (LOGO_SIZE, LOGO_SIZE),
                    Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    LOGO_SIZE / 2, LOGO_SIZE / 2,
                    image=self.logo_image)
        except Exception:
            pass  # Logo is optional

        institute_font = (
            'Segoe UI', self.FONT_BASE[1] + 1, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            wraplength=300,
            justify='left',
            background=self.CLR_FRAME_BG).grid(
            row=0, column=1, padx=10, pady=(20, 0), sticky='sw')
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_FRAME_BG).grid(
            row=1, column=1, padx=10, pady=(0, 5), sticky='nw')
        ttk.Label(
            frame,
            text="Cryocon Model 34 | Loop 1: 50 W Heater",
            background=self.CLR_FRAME_BG).grid(
            row=2, column=0, columnspan=2,
            padx=10, pady=(0, 10), sticky='w')

    def _create_connection_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Connection')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(frame, text="VISA Address:").grid(
            row=0, column=0, sticky='w', padx=10, pady=5)
        self.visa_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.visa_cb.grid(row=0, column=1, sticky='ew',
                          padx=10, pady=5)

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=1, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1, 2), weight=1)

        self.connect_btn = ttk.Button(
            btn_frame,
            text="Connect",
            style='Connect.TButton',
            command=self._do_connect)
        self.connect_btn.grid(row=0, column=0, sticky='ew', padx=5)

        self.disconnect_btn = ttk.Button(
            btn_frame,
            text="Disconnect",
            style='Disconnect.TButton',
            state='disabled',
            command=self._do_disconnect)
        self.disconnect_btn.grid(
            row=0, column=1, sticky='ew', padx=5)

        ttk.Button(
            btn_frame,
            text="Scan",
            command=self._scan_visa).grid(
            row=0, column=2, sticky='ew', padx=5)

        self.status_label = ttk.Label(
            frame,
            text="● Not Connected",
            font=self.FONT_STATUS,
            foreground=self.CLR_STATUS_BAD,
            background=self.CLR_FRAME_BG)
        self.status_label.grid(
            row=2, column=0, columnspan=2,
            sticky='w', padx=10, pady=(0, 5))

    def _create_engage_panel(self, parent, grid_row):
        """CONTROL / STOP plus the loop control type and source channel."""
        frame = ttk.LabelFrame(parent, text='Control Loop Engage')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=("CONTROL engages every enabled loop; STOP\n"
                  "disengages all loops and drops the heaters.\n"
                  "Set a loop's type to Off to disable it alone."),
            background=self.CLR_FRAME_BG,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 5))

        self.type_loop_var = tk.StringVar(value='1')
        ttk.Label(frame, text="Loop:").grid(
            row=1, column=0, sticky='w', padx=10, pady=5)
        ttk.Combobox(
            frame, textvariable=self.type_loop_var,
            values=Cryocon34Backend.LOOPS, state='readonly',
            width=5).grid(row=1, column=1, sticky='w',
                          padx=10, pady=5)

        ttk.Label(frame, text="Control Type:").grid(
            row=2, column=0, sticky='w', padx=10, pady=5)
        self.loop_type_var = tk.StringVar(value='PID')
        ttk.Combobox(
            frame, textvariable=self.loop_type_var,
            values=list(Cryocon34Backend.CONTROL_TYPES),
            state='readonly').grid(
            row=2, column=1, sticky='ew', padx=10, pady=5)

        ttk.Label(frame, text="Source Input:").grid(
            row=3, column=0, sticky='w', padx=10, pady=5)
        self.loop_source_var = tk.StringVar(value='A')
        ttk.Combobox(
            frame, textvariable=self.loop_source_var,
            values=Cryocon34Backend.INPUT_CHANNELS,
            state='readonly',
            width=5).grid(row=3, column=1, sticky='w',
                          padx=10, pady=5)

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=4, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send Type + Source",
            command=self._send_loop_type).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Read Type + Source",
            command=self._read_loop_type).grid(
            row=0, column=1, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="CONTROL (engage loops)",
            style='Connect.TButton',
            command=self._send_control).grid(
            row=1, column=0, sticky='ew', padx=5, pady=(5, 0))
        ttk.Button(
            btn_frame,
            text="STOP (all heaters off)",
            style='Disconnect.TButton',
            command=self._send_stop).grid(
            row=1, column=1, sticky='ew', padx=5, pady=(5, 0))

    def _create_pid_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='PID Gains')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=("Cryocon I is a TIME in seconds: larger = slower\n"
                  "integral action. This is the opposite sense to a\n"
                  "Lake Shore 350 -- do not copy L350 numbers here.\n"
                  "D adds noise and is normally left at 0."),
            background=self.CLR_FRAME_BG,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 5))

        self.pid_loop_var = tk.StringVar(value='1')
        ttk.Label(frame, text="Loop:").grid(
            row=1, column=0, sticky='w', padx=10, pady=5)
        ttk.Combobox(
            frame, textvariable=self.pid_loop_var,
            values=Cryocon34Backend.LOOPS, state='readonly',
            width=5).grid(row=1, column=1, sticky='w',
                          padx=10, pady=5)

        ttk.Label(frame, text="Preset:").grid(
            row=2, column=0, sticky='w', padx=10, pady=5)
        self.pid_preset_var = tk.StringVar()
        pid_preset_cb = ttk.Combobox(
            frame, textvariable=self.pid_preset_var,
            values=list(self.PID_PRESETS.keys()) + ['Custom'],
            state='readonly')
        pid_preset_cb.grid(row=2, column=1, sticky='ew',
                           padx=10, pady=5)
        pid_preset_cb.bind(
            '<<ComboboxSelected>>',
            self._on_pid_preset_change)

        self.pid_p_entry = self._make_entry(
            frame, "P (0-1000, unitless)", "20", 3)
        self.pid_i_entry = self._make_entry(
            frame, "I (0-1000 seconds)", "20", 4)
        self.pid_d_entry = self._make_entry(
            frame, "D (0-1000 /second)", "0", 5)

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=6, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send PID",
            command=self._send_pid).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Read PID",
            command=self._read_pid).grid(
            row=0, column=1, sticky='ew', padx=5)

    def _create_setpoint_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Setpoint Control')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=("Setpoint units follow the display units of the\n"
                  "loop's source channel. Sending a setpoint also\n"
                  "sets the loop type: PID, or RampP when ramping."),
            background=self.CLR_FRAME_BG,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 5))

        self.setp_loop_var = tk.StringVar(value='1')
        ttk.Label(frame, text="Loop:").grid(
            row=1, column=0, sticky='w', padx=10, pady=5)
        ttk.Combobox(
            frame, textvariable=self.setp_loop_var,
            values=Cryocon34Backend.LOOPS, state='readonly',
            width=5).grid(row=1, column=1, sticky='w',
                          padx=10, pady=5)

        self.setp_entry = self._make_entry(
            frame, "Setpoint (K)", "300", 2)

        self.ramp_enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame,
            text="Enable Ramp (LOOP:TYPE RampP)",
            variable=self.ramp_enabled_var,
            command=self._toggle_ramp_fields).grid(
            row=3, column=0, columnspan=2, sticky='w',
            padx=10, pady=2)

        self.ramp_rate_entry = self._make_entry(
            frame, "Ramp Rate (K/min, 0-100)", "2.0", 4)
        self.ramp_rate_entry.config(state='disabled')

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=5, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send Setpoint",
            command=self._send_setpoint).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Read Setpoint",
            command=self._read_setpoint).grid(
            row=0, column=1, sticky='ew', padx=5)

    def _create_range_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(
            parent, text='Heater Range and Load (Loop 1)')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=("RANGE and LOAD apply to Loop 1, the primary\n"
                  "heater. Changing LOAD tells the instrument what\n"
                  "resistor is fitted; it does not change wiring."),
            background=self.CLR_FRAME_BG,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 5))

        ttk.Label(frame, text="Range:").grid(
            row=1, column=0, sticky='w', padx=10, pady=5)
        self.range_var = tk.StringVar(value='5.0W')
        self.range_combo = ttk.Combobox(
            frame, textvariable=self.range_var,
            values=Cryocon34Backend.HEATER_RANGES['50'],
            state='readonly')
        self.range_combo.grid(
            row=1, column=1, sticky='ew', padx=10, pady=5)

        ttk.Label(frame, text="Load (ohm):").grid(
            row=2, column=0, sticky='w', padx=10, pady=5)
        self.load_var = tk.StringVar(value='50')
        load_combo = ttk.Combobox(
            frame, textvariable=self.load_var,
            values=['50', '25'], state='readonly',
            width=6)
        load_combo.grid(row=2, column=1, sticky='w', padx=10, pady=5)
        # The range list is the one for the selected load (manual: the
        # watt values differ between a 50 and a 25 ohm heater).
        load_combo.bind('<<ComboboxSelected>>',
                        lambda _e: self._match_ranges_to_load())

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=3, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send Range",
            command=self._send_range).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Read Range",
            command=self._read_range).grid(
            row=0, column=1, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Send Load",
            command=self._send_load).grid(
            row=1, column=0, sticky='ew', padx=5, pady=(5, 0))
        ttk.Button(
            btn_frame,
            text="Read Load",
            command=self._read_load).grid(
            row=1, column=1, sticky='ew', padx=5, pady=(5, 0))

    def _create_manual_output_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Manual Output')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=("PMANUAL is only used while the loop's control\n"
                  "type is Man. It may be set at any time."),
            background=self.CLR_FRAME_BG,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 5))

        self.mout_loop_var = tk.StringVar(value='1')
        ttk.Label(frame, text="Loop:").grid(
            row=1, column=0, sticky='w', padx=10, pady=5)
        ttk.Combobox(
            frame, textvariable=self.mout_loop_var,
            values=Cryocon34Backend.LOOPS, state='readonly',
            width=5).grid(row=1, column=1, sticky='w',
                          padx=10, pady=5)

        self.mout_entry = self._make_entry(
            frame, "Manual Power (%)", "0", 2)

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=3, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send PMANUAL",
            command=self._send_pmanual).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Read PMANUAL",
            command=self._read_pmanual).grid(
            row=0, column=1, sticky='ew', padx=5)

    def _create_input_config_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Input Configuration')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=("Sensor index (SENIX) selects the calibration\n"
                  "curve: factory curves 0-14, user curve n is\n"
                  "index n + 14 (up to 26). 0 means no sensor and\n"
                  "disables readings on the input.\n\n"
                  "A user curve has to be installed before an index\n"
                  "can point at it. The Model 34 has no Cernox curve\n"
                  "of its own, so a calibrated Cernox needs loading\n"
                  "first — that is what the button below does."),
            background=self.CLR_FRAME_BG,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 5))

        ttk.Label(frame, text="Input:").grid(
            row=1, column=0, sticky='w', padx=10, pady=5)
        self.incfg_ch_var = tk.StringVar(value='A')
        ttk.Combobox(
            frame, textvariable=self.incfg_ch_var,
            values=Cryocon34Backend.INPUT_CHANNELS,
            state='readonly',
            width=5).grid(row=1, column=1, sticky='w',
                          padx=10, pady=5)

        ttk.Label(frame, text="Display Units:").grid(
            row=2, column=0, sticky='w', padx=10, pady=5)
        self.incfg_units_var = tk.StringVar(value='K')
        ttk.Combobox(
            frame, textvariable=self.incfg_units_var,
            values=list(Cryocon34Backend.DISPLAY_UNITS),
            state='readonly',
            width=5).grid(row=2, column=1, sticky='w',
                          padx=10, pady=5)

        # Blank, not 0: sending a default 0 would disable the input.
        self.incfg_index_entry = self._make_entry(
            frame, "Sensor Index", "", 4)
        self.incfg_name_entry = self._make_entry(
            frame, "Channel Name", "", 5)

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=6, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send Units",
            command=self._send_units).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Send Sensor Index",
            command=self._send_sensor_index).grid(
            row=0, column=1, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Send Name",
            command=self._send_input_name).grid(
            row=1, column=0, sticky='ew', padx=5, pady=(5, 0))
        ttk.Button(
            btn_frame,
            text="Read Input Config",
            command=self._read_input_config).grid(
            row=1, column=1, sticky='ew', padx=5, pady=(5, 0))
        # Opens in its own process and holds its own VISA session, so a
        # 130-line curve transfer never shares this window's connection.
        ttk.Button(
            btn_frame,
            text="Load a Sensor Curve (Cernox, RuOx ...)",
            command=launch_curve_loader).grid(
            row=2, column=0, columnspan=2, sticky='ew',
            padx=5, pady=(8, 0))

    def _create_alarm_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Input Alarms')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=("Alarms annunciate only; they do not cut the\n"
                  "heater. Use the Over-Temperature Disconnect\n"
                  "panel below for a protective shutdown."),
            background=self.CLR_FRAME_BG,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 5))

        ttk.Label(frame, text="Input:").grid(
            row=1, column=0, sticky='w', padx=10, pady=5)
        self.alarm_ch_var = tk.StringVar(value='A')
        ttk.Combobox(
            frame, textvariable=self.alarm_ch_var,
            values=Cryocon34Backend.INPUT_CHANNELS,
            state='readonly',
            width=5).grid(row=1, column=1, sticky='w',
                          padx=10, pady=5)

        self.alarm_high_entry = self._make_entry(
            frame, "High Alarm (K)", "320", 2)
        self.alarm_low_entry = self._make_entry(
            frame, "Low Alarm (K)", "0", 3)

        self.alarm_high_en_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame,
            text="Enable high alarm",
            variable=self.alarm_high_en_var).grid(
            row=4, column=0, columnspan=2, sticky='w',
            padx=10, pady=2)
        self.alarm_low_en_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame,
            text="Enable low alarm",
            variable=self.alarm_low_en_var).grid(
            row=5, column=0, columnspan=2, sticky='w',
            padx=10, pady=2)

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=6, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send Alarms",
            command=self._send_alarm).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Read Alarms",
            command=self._read_alarm).grid(
            row=0, column=1, sticky='ew', padx=5)

    def _create_advanced_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Advanced / System')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(frame, text="Keypad Lockout:").grid(
            row=0, column=0, sticky='w', padx=10, pady=5)
        self.lockout_var = tk.StringVar(value='Off')
        ttk.Combobox(
            frame, textvariable=self.lockout_var,
            values=['Off', 'On'], state='readonly',
            width=6).grid(row=0, column=1, sticky='w',
                          padx=10, pady=5)
        ttk.Button(
            frame,
            text="Send Lockout",
            command=self._send_lockout).grid(
            row=1, column=0, columnspan=2,
            sticky='ew', padx=10, pady=2)

        ttk.Label(frame, text="Display Resolution:").grid(
            row=2, column=0, sticky='w', padx=10, pady=5)
        self.dres_var = tk.StringVar(value='FULL')
        ttk.Combobox(
            frame, textvariable=self.dres_var,
            values=['FULL', '1', '2', '3'], state='readonly',
            width=6).grid(row=2, column=1, sticky='w',
                          padx=10, pady=5)

        ttk.Label(frame, text="Display Filter (s):").grid(
            row=3, column=0, sticky='w', padx=10, pady=5)
        self.distc_var = tk.StringVar(value='2')
        ttk.Combobox(
            frame, textvariable=self.distc_var,
            values=Cryocon34Backend.DISPLAY_TIME_CONSTANTS,
            state='readonly',
            width=6).grid(row=3, column=1, sticky='w',
                          padx=10, pady=5)
        ttk.Button(
            frame,
            text="Send Display Settings",
            command=self._send_display_settings).grid(
            row=4, column=0, columnspan=2,
            sticky='ew', padx=10, pady=2)

        ttk.Button(
            frame,
            text="Read Error Queue (SYSTEM:ERROR?)",
            command=self._read_errors).grid(
            row=5, column=0, columnspan=2,
            sticky='ew', padx=10, pady=2)

        # Read-only behaviour survey. Placed above the two buttons that do
        # change the instrument, because this one does not.
        ttk.Button(
            frame,
            text="Run Self-Test (read-only survey)",
            command=self._open_self_test).grid(
            row=6, column=0, columnspan=2,
            sticky='ew', padx=10, pady=2)

        ttk.Button(
            frame,
            text="Save Config to Flash (SYSTEM:NVSAVE)",
            command=self._save_to_flash).grid(
            row=7, column=0, columnspan=2,
            sticky='ew', padx=10, pady=2)

        ttk.Button(
            frame,
            text="⚠ Hardware Reset (*RST)",
            command=self._factory_reset).grid(
            row=8, column=0, columnspan=2,
            sticky='ew', padx=10, pady=2)

    def _create_overtemp_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(
            parent,
            text='⚠ DANGER: Over-Temperature Disconnect (OVERTEMP)')
        frame.grid(row=grid_row, column=0, sticky='new',
                   pady=5, padx=10)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text="THIS IS NOT THE CONTROL SETPOINT!",
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_ACCENT_RED,
            font=('Segoe UI', 10, 'bold')).grid(
            row=0, column=0, columnspan=2,
            sticky='w', padx=10, pady=(5, 0))
        ttk.Label(
            frame,
            text=("Protective shutdown: if the source channel\n"
                  "exceeds this temperature, the heater is\n"
                  "disconnected. The limit is in the source\n"
                  "channel's own display units.\n"
                  "To set a target temperature, use the\n"
                  "'Setpoint Control' panel above instead."),
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_ACCENT_RED,
            font=('Segoe UI', 9),
            justify='left').grid(
            row=1, column=0, columnspan=2,
            sticky='w', padx=10, pady=(0, 5))

        ttk.Label(frame, text="Source Input:").grid(
            row=2, column=0, sticky='w', padx=10, pady=5)
        self.otd_ch_var = tk.StringVar(value='A')
        ttk.Combobox(
            frame, textvariable=self.otd_ch_var,
            values=Cryocon34Backend.INPUT_CHANNELS,
            state='readonly',
            width=5).grid(row=2, column=1, sticky='w',
                          padx=10, pady=5)

        self.otd_temp_entry = self._make_entry(
            frame, "Disconnect Above (K)", "320", 3)

        self.otd_enable_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame,
            text="Enable over-temperature disconnect",
            variable=self.otd_enable_var).grid(
            row=4, column=0, columnspan=2, sticky='w',
            padx=10, pady=2)

        btn_frame = ttk.Frame(frame, style='Card.TFrame')
        btn_frame.grid(row=5, column=0, columnspan=2,
                       sticky='ew', pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(
            btn_frame,
            text="Send OVERTEMP",
            command=self._send_overtemp).grid(
            row=0, column=0, sticky='ew', padx=5)
        ttk.Button(
            btn_frame,
            text="Read OVERTEMP",
            command=self._read_overtemp).grid(
            row=0, column=1, sticky='ew', padx=5)

    def _create_console_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Console')
        frame.grid(row=grid_row, column=0, sticky='nsew',
                   pady=5, padx=10)
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)

        self.console = scrolledtext.ScrolledText(
            frame,
            state='disabled',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap='word',
            borderwidth=0,
            relief='flat',
            highlightthickness=1,
            highlightbackground=self.CLR_BORDER,
            height=8)
        self.console.grid(row=0, column=0, sticky='nsew',
                          padx=5, pady=5)
        self.log("Console initialized. Scan for instruments, "
                 "then connect.")

    # -- Right panel (live status monitor) --

    def _populate_right_panel(self, panel):
        # One row, two columns. Give more space to the status panel.
        panel.grid_rowconfigure(0, weight=1)
        panel.grid_columnconfigure(0, weight=3, minsize=340)
        panel.grid_columnconfigure(1, weight=2, minsize=260)

        container = ttk.LabelFrame(
            panel, text='Live Instrument Status')
        container.grid(row=0, column=0, sticky='nsew',
                       padx=5, pady=5)
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        canvas = tk.Canvas(
            container,
            bg=self.CLR_FRAME_BG,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            container, orient='vertical', command=canvas.yview)
        scroll_frame = ttk.Frame(canvas, style='Card.TFrame')

        scroll_frame.bind(
            '<Configure>',
            lambda e: canvas.configure(
                scrollregion=canvas.bbox('all')))
        canvas.create_window((0, 0), window=scroll_frame,
                             anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set)
        self._status_canvas = canvas

        canvas.pack(side='left', fill='both', expand=True,
                    padx=5, pady=5)
        scrollbar.pack(side='right', fill='y')

        # --- Status display widgets ---
        self.status_labels = {}
        row = 0

        ttk.Label(
            scroll_frame,
            text="── Temperatures ──",
            font=self.FONT_TITLE,
            background=self.CLR_FRAME_BG).grid(
            row=row, column=0, columnspan=2,
            sticky='w', pady=(10, 5))
        row += 1

        for ch in Cryocon34Backend.INPUT_CHANNELS:
            ttk.Label(
                scroll_frame,
                text=f"Input {ch}:",
                background=self.CLR_FRAME_BG).grid(
                row=row, column=0, sticky='w', padx=20, pady=2)
            lbl = ttk.Label(
                scroll_frame,
                text="---",
                font=self.FONT_STATUS,
                background=self.CLR_FRAME_BG)
            lbl.grid(row=row, column=1, sticky='w', padx=20, pady=2)
            self.status_labels[f'temp_{ch}'] = lbl
            row += 1

        for ch in Cryocon34Backend.INPUT_CHANNELS:
            ttk.Label(
                scroll_frame,
                text=f"Input {ch} alarm:",
                background=self.CLR_FRAME_BG).grid(
                row=row, column=0, sticky='w', padx=20, pady=2)
            lbl = ttk.Label(
                scroll_frame,
                text="---",
                background=self.CLR_FRAME_BG)
            lbl.grid(row=row, column=1, sticky='w', padx=20, pady=2)
            self.status_labels[f'alarm_{ch}'] = lbl
            row += 1

        ttk.Label(
            scroll_frame,
            text="── Heater ──",
            font=self.FONT_TITLE,
            background=self.CLR_FRAME_BG).grid(
            row=row, column=0, columnspan=2,
            sticky='w', pady=(15, 5))
        row += 1

        for loop in Cryocon34Backend.LOOPS:
            ttk.Label(
                scroll_frame,
                text=f"Loop {loop} output (%):",
                background=self.CLR_FRAME_BG).grid(
                row=row, column=0, sticky='w',
                padx=20, pady=2)
            lbl = ttk.Label(
                scroll_frame,
                text="---",
                font=self.FONT_STATUS,
                background=self.CLR_FRAME_BG)
            lbl.grid(row=row, column=1, sticky='w',
                     padx=20, pady=2)
            self.status_labels[f'outpwr_{loop}'] = lbl
            row += 1

        for loop in Cryocon34Backend.LOOPS:
            ttk.Label(
                scroll_frame,
                text=f"Loop {loop} read-back:",
                background=self.CLR_FRAME_BG).grid(
                row=row, column=0, sticky='w',
                padx=20, pady=2)
            lbl = ttk.Label(
                scroll_frame,
                text="---",
                background=self.CLR_FRAME_BG)
            lbl.grid(row=row, column=1, sticky='w',
                     padx=20, pady=2)
            self.status_labels[f'htrread_{loop}'] = lbl
            row += 1

        ttk.Label(
            scroll_frame,
            text="── Control Parameters ──",
            font=self.FONT_TITLE,
            background=self.CLR_FRAME_BG).grid(
            row=row, column=0, columnspan=2,
            sticky='w', pady=(15, 5))
        row += 1

        for label_text, key in [
            ("Control loops:", 'control_status'),
            ("Setpoint 1:", 'setpoint_1'),
            ("Setpoint 2:", 'setpoint_2'),
            ("PID 1 (P, I, D):", 'pid_1'),
            ("PID 2 (P, I, D):", 'pid_2'),
            ("Type 1 / Source 1:", 'type_1'),
            ("Type 2 / Source 2:", 'type_2'),
            ("Ramp 1 (state, rate):", 'ramp_1'),
            ("Ramp 2 (state, rate):", 'ramp_2'),
            ("Heater range / load:", 'range_1'),
            ("Over-temp disconnect:", 'overtemp'),
            ("Keypad lockout:", 'lockout'),
        ]:
            ttk.Label(
                scroll_frame,
                text=label_text,
                background=self.CLR_FRAME_BG).grid(
                row=row, column=0, sticky='w',
                padx=20, pady=2)
            lbl = ttk.Label(
                scroll_frame,
                text="---",
                background=self.CLR_FRAME_BG)
            lbl.grid(row=row, column=1, sticky='w',
                     padx=20, pady=2)
            self.status_labels[key] = lbl
            row += 1

        # Polling control
        row += 1
        ttk.Separator(scroll_frame).grid(
            row=row, column=0, columnspan=2,
            sticky='ew', padx=20, pady=10)
        row += 1

        self.poll_btn = ttk.Button(
            scroll_frame,
            text="Start Polling",
            command=self._toggle_polling)
        self.poll_btn.grid(row=row, column=0, columnspan=2,
                           sticky='ew', padx=20, pady=5)

        # --- Notes Panel ---
        notes_frame = ttk.LabelFrame(panel, text="Notes & Guides")
        notes_frame.grid(row=0, column=1, sticky='nsew', padx=5, pady=5)
        notes_frame.grid_columnconfigure(0, weight=1)
        notes_frame.grid_rowconfigure(0, weight=1)

        notes_text_widget = scrolledtext.ScrolledText(
            notes_frame,
            wrap='word',
            width=34,
            bg=self.CLR_FRAME_BG,
            fg=self.CLR_TEXT_DARK,
            font=('Consolas', 10),
            borderwidth=0,
            relief='flat'
        )
        notes_text_widget.pack(fill='both', expand=True, padx=5, pady=5)

        # --- Build guide tables with fixed-width columns ---
        def _build_table(headers, rows, widths):
            def fmt(cells):
                return (
                    "│ "
                    + " │ ".join(
                        c.ljust(w) for c, w in zip(cells, widths)
                    )
                    + " │"
                )

            seg = ["─" * (w + 2) for w in widths]
            top = "┌" + "┬".join(seg) + "┐"
            mid = "├" + "┼".join(seg) + "┤"
            bot = "└" + "┴".join(seg) + "┘"

            lines = [top, fmt(headers), mid]
            lines += [fmt(r) for r in rows]
            lines.append(bot)
            return "\n".join(lines)

        range_table = _build_table(
            ("Range", "50 ohm load", "25 ohm load", "Full-scale current"),
            [
                ("Hi", "50 W", "25 W", "1.0 A"),
                ("Mid", "5 W", "2.5 W", "0.333 A"),
                ("Low", "0.5 W", "0.25 W", "0.1 A"),
            ],
            (6, 12, 12, 19),
        )

        type_table = _build_table(
            ("LOOP:TYPE", "Meaning"),
            [
                ("Off", "Loop disabled"),
                ("PID", "Closed loop PID"),
                ("Man", "Manual power, uses PMANUAL"),
                ("Table", "PID table lookup, uses TABLEIX"),
                ("RampP", "PID with setpoint ramp, uses RATE"),
            ],
            (10, 38),
        )

        notes_content = (
            "Instrument facts confirmed from the Cryo-con manual:\n"
            "  • Input channels A, B, C, D\n"
            "  • Loop 1 is the primary heater; Loop 2 is the\n"
            "    secondary output\n"
            "  • LOOP:PGAIN 0-1000 (unitless)\n"
            "  • LOOP:IGAIN 0-1000 SECONDS\n"
            "  • LOOP:DGAIN 0-1000 inverse seconds\n"
            "  • LOOP:SETPT 0 K to 1000 K\n"
            "  • LOOP:RATE 0 to 100 units/minute\n"
            "  • CONTROL engages loops, STOP drops all heaters\n"
            "  • OVERTEMP:* is the protective disconnect\n"
            "  • GPIB: factory address 12, EOI framing, no EOS\n"
            "  • *RST is a ~15 s HARDWARE reset\n\n"
            "IMPORTANT - the integral term:\n"
            "  On a Cryocon, I is a TIME in seconds and a LARGER\n"
            "  value means SLOWER integral action. On a Lake Shore\n"
            "  350 a larger I is FASTER. Lakeshore PID numbers do\n"
            "  not transfer; retune against the cryostat.\n\n"
            "Loop 1 heater ranges:\n\n"
            + range_table
            + "\n\n"
            "Control types:\n\n"
            + type_table
            + "\n\n"
            "Reading units:\n"
            "  INPUT? reports in the CHANNEL's own display units.\n"
            "  Set a channel to K in 'Input Configuration' before\n"
            "  trusting a Kelvin reading, and note that the loop\n"
            "  setpoint follows the units of its source channel.\n\n"
            "Persistence:\n"
            "  Settings sent here are live immediately but are only\n"
            "  restored after a power cycle if you use 'Save Config\n"
            "  to Flash (SYSTEM:NVSAVE)'.\n\n"
            "Disconnect is non-destructive: closing this program\n"
            "leaves the instrument controlling exactly as it was."
        )

        notes_text_widget.insert('1.0', notes_content)
        notes_text_widget.config(state='disabled')

    # -----------------------------------------------------------------------
    # HELPER METHODS
    # -----------------------------------------------------------------------

    def _make_entry(self, parent, label_text, default, row):
        """Create a labeled entry widget. Returns the entry."""
        ttk.Label(
            parent,
            text=f"{label_text}:").grid(
            row=row, column=0, sticky='w', padx=10, pady=5)
        entry = ttk.Entry(parent, font=self.FONT_BASE)
        entry.grid(row=row, column=1, sticky='ew', padx=10, pady=5)
        entry.insert(0, default)
        return entry

    def log(self, message):
        """Append a timestamped message to the console."""
        ts = datetime.now().strftime("%H:%M:%S")
        log_msg = f"[{ts}] {message}\n"
        self.console.config(state='normal')
        self.console.insert('end', log_msg)
        self.console.see('end')
        self.console.config(state='disabled')

    def _require_connection(self):
        """Check if connected. Returns True/False, shows error if not."""
        if not self.is_connected or not self.backend.is_connected:
            self.log("ERROR: Not connected to instrument.")
            messagebox.showerror(
                "Not Connected",
                "Please connect to the instrument first.")
            return False
        return True

    def _safe_command(self, description, func, *args, **kwargs):
        """
        Execute a backend command with full error handling.
        Logs the command, response, and any errors.
        """
        if not self._require_connection():
            return None
        try:
            self.log(f">>> {description}")
            result = func(*args, **kwargs)
            if result:
                self.log(f"    SENT: {result}")
            self.log(f"    OK: {description} completed.")
            return result
        except ValueError as e:
            self.log(f"    VALIDATION ERROR: {e}")
            messagebox.showerror("Invalid Input", str(e))
        except Exception as e:
            err_detail = traceback.format_exc()
            self.log(f"    ERROR: {err_detail}")
            messagebox.showerror("Command Failed", str(e))
        return None

    def _read_float_entry(self, entry, label):
        """Parse an entry as a float, raising a readable ValueError.

        float() also accepts 'nan' and 'inf'. The range checks in the
        setters happen to reject both, but set_alarm had none, so typing
        'nan' sent 'INPUT A:ALARM:HIGHEST nan' to the instrument. Refused
        here, for every field, with the field named.
        """
        try:
            value = float(entry.get())
        except ValueError:
            raise ValueError(f"{label} must be a numeric value.")
        if not float('-inf') < value < float('inf'):     # NaN fails too
            raise ValueError(f"{label} must be a finite number, "
                             f"not '{entry.get().strip()}'.")
        return value

    # -----------------------------------------------------------------------
    # CONNECTION HANDLERS
    # -----------------------------------------------------------------------

    def _scan_visa(self):
        """Scan for VISA resources and populate the combobox."""
        if not self.backend.rm:
            self.log("ERROR: PyVISA library not available.")
            messagebox.showerror(
                "PyVISA Missing",
                "PyVISA is not installed. "
                "Run: pip install pyvisa pyvisa-py")
            return

        self.log("Scanning for VISA instruments...")
        try:
            resources = self.backend.scan_resources()
        except Exception as e:
            self.log(f"Scan error: {e}")
            return

        resources = list(resources)
        if not resources:
            self.log("No VISA instruments found.")
            return

        self.log(f"Found {len(resources)} resource(s):")
        self.visa_cb['values'] = resources

        # Identify by *IDN? rather than by address: the Cryocon does not have
        # to be at its factory address for this to find it, and a different
        # instrument sitting at that address cannot be picked by mistake.
        identities = self.backend.identify_resources(resources)
        for r in resources:
            self.log(f"  {r}  ->  {identities.get(r, 'no reply')}")

        cryocon = next(
            (r for r in resources if is_cryocon_idn(identities.get(r, ''))),
            None)
        if cryocon:
            self.visa_cb.set(cryocon)
            self.log(f"Cryocon identified at {cryocon} and selected.")
            return

        # Nothing identified itself as a Cryo-con. Offer the lab address hint
        # (CRYOCON_ADDRESS_HINT, ::23::) only -- connect() checks *IDN? again
        # and refuses anything that is not a Cryo-con, so this can never start
        # driving a heater on the wrong instrument.
        hint = next(
            (r for r in resources if _is_gpib_address(r, CRYOCON_ADDRESS_HINT)), None)
        if hint:
            self.visa_cb.set(hint)
            self.log(f"WARNING: no Cryo-con answered *IDN?. Selected {hint} "
                     f"on the factory address alone — check the instrument "
                     f"is powered and in remote.")
        else:
            self.log("WARNING: no Cryo-con found on the bus. Pick an address "
                     "manually if you know it.")

    def _do_connect(self):
        """Connect to the selected VISA address."""
        visa_addr = self.visa_cb.get()
        if not visa_addr:
            self.log("ERROR: No VISA address selected.")
            messagebox.showerror(
                "No Address",
                "Please scan and select a VISA address.")
            return

        try:
            self.log(f"Connecting to {visa_addr}...")
            idn = self.backend.connect(visa_addr)
            self.is_connected = True
            self.log(f"Connected: {idn}")
            if 'cryocon' not in idn.lower():
                self.log(
                    "WARNING: *IDN? does not mention Cryocon. Check that "
                    "this address is the Model 34 before sending commands.")
            self._refresh_channel_units()
            self.status_label.config(
                text="● Connected",
                foreground=self.CLR_STATUS_OK)
            self.connect_btn.config(state='disabled')
            self.disconnect_btn.config(state='normal')
            self.visa_cb.config(state='disabled')
            # Auto-start polling
            self._start_polling()
        except Exception as e:
            err_detail = traceback.format_exc()
            self.log(f"CONNECT ERROR: {err_detail}")
            messagebox.showerror(
                "Connection Failed",
                f"Could not connect to {visa_addr}:\n{e}")

    def _do_disconnect(self):
        """
        Non-destructive disconnect.
        Only closes the VISA resource. Instrument retains all settings.
        """
        self._stop_polling()
        self.log("Disconnecting (non-destructive)...")
        self.log("  Instrument settings will be retained.")
        self.backend.disconnect()
        self.is_connected = False
        self.log("Disconnected. Instrument continues operating "
                 "with current settings.")
        self.status_label.config(
            text="● Not Connected",
            foreground=self.CLR_STATUS_BAD)
        self.connect_btn.config(state='normal')
        self.disconnect_btn.config(state='disabled')
        self.visa_cb.config(state='readonly')
        for key in self.status_labels:
            self.status_labels[key].config(text="---")

    # -----------------------------------------------------------------------
    # CONTROL ENGAGE HANDLERS
    # -----------------------------------------------------------------------

    def _send_loop_type(self):
        """Send the loop control type and its source channel."""
        loop = self.type_loop_var.get()
        ctype = self.loop_type_var.get()
        channel = self.loop_source_var.get()
        if self._safe_command(
                f"Set Loop {loop} source to input {channel}",
                self.backend.set_loop_source, loop, channel) is None:
            return
        self._safe_command(
            f"Set Loop {loop} control type to {ctype}",
            self.backend.set_loop_type, loop, ctype)

    def _read_loop_type(self):
        """Read the loop control type and source channel."""
        if not self._require_connection():
            return
        try:
            loop = self.type_loop_var.get()
            ctype = self.backend.get_loop_type(loop)
            source = self.backend.get_loop_source(loop)
            self.log(f"Read Loop {loop}: type={ctype}, source={source}")
        except Exception as e:
            self.log(f"ERROR reading loop type: {e}")
            messagebox.showerror("Read Failed", str(e))

    def _send_control(self):
        """Engage the control loops (CONTROL)."""
        if not self._require_connection():
            return
        if not messagebox.askyesno(
                "Engage Control Loops",
                "CONTROL will activate every enabled control loop "
                "and start driving the heater.\n\n"
                "Check the setpoint, heater range and over-temperature "
                "disconnect first.\n\nEngage now?"):
            self.log("CONTROL cancelled.")
            return
        self._safe_command(
            "Engage control loops (CONTROL)",
            self.backend.control_engage)

    def _send_stop(self):
        """Disengage the control loops (STOP)."""
        self._safe_command(
            "Disengage control loops (STOP)",
            self.backend.control_stop)

    # -----------------------------------------------------------------------
    # PID HANDLERS
    # -----------------------------------------------------------------------

    def _on_pid_preset_change(self, event=None):
        """Update P/I/D entries when a preset is selected."""
        preset = self.pid_preset_var.get()
        if preset in self.PID_PRESETS:
            p, i, d = self.PID_PRESETS[preset]
            for entry, value in (
                    (self.pid_p_entry, p),
                    (self.pid_i_entry, i),
                    (self.pid_d_entry, d)):
                entry.delete(0, 'end')
                entry.insert(0, str(value))

    def _send_pid(self):
        """Send PID gain values to the instrument."""
        try:
            loop = self.pid_loop_var.get()
            p = self._read_float_entry(self.pid_p_entry, "P")
            i = self._read_float_entry(self.pid_i_entry, "I")
            d = self._read_float_entry(self.pid_d_entry, "D")
        except ValueError as e:
            self.log(f"ERROR: {e}")
            messagebox.showerror("Invalid Input", str(e))
            return

        self._safe_command(
            f"Set PID (Loop {loop}): P={p}, I={i} s, D={d}",
            self.backend.set_pid, loop, p, i, d)

    def _read_pid(self):
        """Read current PID gain values from the instrument."""
        if not self._require_connection():
            return
        try:
            loop = self.pid_loop_var.get()
            p, i, d = self.backend.get_pid(loop)
            self.log(f"Read PID (Loop {loop}): P={p}, I={i} s, D={d}")
            for entry, value in (
                    (self.pid_p_entry, p),
                    (self.pid_i_entry, i),
                    (self.pid_d_entry, d)):
                entry.delete(0, 'end')
                entry.insert(0, str(value))
        except Exception as e:
            self.log(f"ERROR reading PID: {e}")
            messagebox.showerror("Read Failed", str(e))

    # -----------------------------------------------------------------------
    # SETPOINT HANDLERS
    # -----------------------------------------------------------------------

    def _toggle_ramp_fields(self):
        """Enable/disable ramp rate entry based on checkbox."""
        if self.ramp_enabled_var.get():
            self.ramp_rate_entry.config(state='normal')
        else:
            self.ramp_rate_entry.config(state='disabled')

    def _send_setpoint(self):
        """Send the setpoint, with or without a ramp."""
        try:
            loop = self.setp_loop_var.get()
            setpoint = self._read_float_entry(
                self.setp_entry, "Setpoint")
            if self.ramp_enabled_var.get():
                rate = self._read_float_entry(
                    self.ramp_rate_entry, "Ramp rate")
            else:
                rate = None
        except ValueError as e:
            self.log(f"ERROR: {e}")
            messagebox.showerror("Invalid Input", str(e))
            return

        if rate is None:
            self._safe_command(
                f"Set setpoint (Loop {loop}): {setpoint} K, no ramp",
                self.backend.set_setpoint_immediate, loop, setpoint)
        else:
            self._safe_command(
                f"Set setpoint (Loop {loop}): {setpoint} K "
                f"ramping at {rate} K/min",
                self.backend.set_setpoint_with_ramp,
                loop, setpoint, rate)

    def _read_setpoint(self):
        """Read the setpoint, ramp rate and ramp state."""
        if not self._require_connection():
            return
        try:
            loop = self.setp_loop_var.get()
            setpoint = self.backend.get_setpoint(loop)
            rate = self.backend.get_rate(loop)
            ramping = self.backend.get_ramp_status(loop)
            self.log(
                f"Read Loop {loop}: setpoint={setpoint}, "
                f"rate={rate} /min, ramping={ramping}")
            self.setp_entry.delete(0, 'end')
            self.setp_entry.insert(0, str(setpoint))
            was_disabled = str(self.ramp_rate_entry['state']) == 'disabled'
            if was_disabled:
                self.ramp_rate_entry.config(state='normal')
            self.ramp_rate_entry.delete(0, 'end')
            self.ramp_rate_entry.insert(0, str(rate))
            if was_disabled:
                self.ramp_rate_entry.config(state='disabled')
        except Exception as e:
            self.log(f"ERROR reading setpoint: {e}")
            messagebox.showerror("Read Failed", str(e))

    # -----------------------------------------------------------------------
    # HEATER RANGE / LOAD HANDLERS
    # -----------------------------------------------------------------------

    def _match_ranges_to_load(self):
        """Offer the range list for the selected load, keeping the same
        step (e.g. 5.0W at 50 ohm becomes 2.5W at 25 ohm)."""
        ranges = Cryocon34Backend.HEATER_RANGES
        new = ranges.get(self.load_var.get(), ranges['50'])
        step = 1
        for values in ranges.values():
            if self.range_var.get() in values:
                step = values.index(self.range_var.get())
        self.range_combo['values'] = new
        self.range_var.set(new[step])

    def _send_range(self):
        """Send the Loop 1 heater range. The backend reads the fitted load
        from the instrument first and refuses a range from the wrong list."""
        range_value = self.range_var.get()
        self._safe_command(
            f"Set Loop 1 heater range to {range_value}",
            self.backend.set_range, range_value)

    def _read_range(self):
        """Read the Loop 1 heater range."""
        if not self._require_connection():
            return
        try:
            value = self.backend.get_range()
            self.log(f"Read Loop 1 heater range: {value}")
            if value in self.range_combo['values']:
                self.range_var.set(value)
        except Exception as e:
            self.log(f"ERROR reading heater range: {e}")
            messagebox.showerror("Read Failed", str(e))

    def _send_load(self):
        """Send the Loop 1 heater load resistance."""
        load = self.load_var.get()
        self._safe_command(
            f"Set Loop 1 heater load to {load} ohm",
            self.backend.set_load, load)

    def _read_load(self):
        """Read the Loop 1 heater load resistance."""
        if not self._require_connection():
            return
        try:
            value = self.backend.get_load()
            self.log(f"Read Loop 1 heater load: {value} ohm")
            if value.strip() in Cryocon34Backend.HEATER_RANGES:
                self.load_var.set(value.strip())
                self._match_ranges_to_load()
        except Exception as e:
            self.log(f"ERROR reading heater load: {e}")
            messagebox.showerror("Read Failed", str(e))

    # -----------------------------------------------------------------------
    # MANUAL POWER HANDLERS
    # -----------------------------------------------------------------------

    def _send_pmanual(self):
        """Send the manual output power."""
        try:
            loop = self.mout_loop_var.get()
            percent = self._read_float_entry(
                self.mout_entry, "Manual power")
        except ValueError as e:
            self.log(f"ERROR: {e}")
            messagebox.showerror("Invalid Input", str(e))
            return

        self._safe_command(
            f"Set manual power (Loop {loop}): {percent} %",
            self.backend.set_manual_power, loop, percent)

    def _read_pmanual(self):
        """Read the manual output power."""
        if not self._require_connection():
            return
        try:
            loop = self.mout_loop_var.get()
            percent = self.backend.get_manual_power(loop)
            self.log(f"Read manual power (Loop {loop}): {percent} %")
            self.mout_entry.delete(0, 'end')
            self.mout_entry.insert(0, str(percent))
        except Exception as e:
            self.log(f"ERROR reading manual power: {e}")
            messagebox.showerror("Read Failed", str(e))

    # -----------------------------------------------------------------------
    # INPUT CONFIGURATION HANDLERS
    # -----------------------------------------------------------------------

    def _refresh_channel_units(self):
        """Cache each input channel's display units."""
        for ch in Cryocon34Backend.INPUT_CHANNELS:
            try:
                self.channel_units[ch] = self.backend.get_units(ch)
            except Exception:
                self.channel_units[ch] = ''

    def _send_units(self):
        """Send the display units for the selected input."""
        channel = self.incfg_ch_var.get()
        units = self.incfg_units_var.get()
        if self._safe_command(
                f"Set input {channel} display units to {units}",
                self.backend.set_units, channel, units) is not None:
            self._refresh_channel_units()

    def _send_sensor_index(self):
        """Send the sensor calibration curve index."""
        channel = self.incfg_ch_var.get()
        try:
            index = int(float(self.incfg_index_entry.get()))
        except ValueError:
            self.log("ERROR: Sensor index must be an integer.")
            messagebox.showerror(
                "Invalid Input", "Sensor index must be an integer.")
            return

        self._safe_command(
            f"Set input {channel} sensor index to {index}",
            self.backend.set_sensor_index, channel, index)

    def _send_input_name(self):
        """Send a custom name for the selected input."""
        channel = self.incfg_ch_var.get()
        name = self.incfg_name_entry.get().strip()
        if not name:
            self.log("ERROR: Channel name is empty.")
            messagebox.showerror(
                "Invalid Input", "Enter a channel name first.")
            return
        if len(name) > 15:
            self.log("ERROR: Channel name exceeds 15 characters.")
            messagebox.showerror(
                "Invalid Input",
                "Channel name must be 15 characters or fewer.")
            return
        self._safe_command(
            f"Set input {channel} name to \"{name}\"",
            self.backend.set_input_name, channel, name)

    def _read_input_config(self):
        """Read units, sensor index and name for the selected input."""
        if not self._require_connection():
            return
        try:
            channel = self.incfg_ch_var.get()
            units = self.backend.get_units(channel)
            senix = self.backend.get_sensor_index(channel)
            try:
                sensor = self.backend.get_sensor_name(senix.strip())
            except Exception:
                sensor = '?'
            name = self.backend.get_input_name(channel)
            self.log(
                f"Read input {channel}: units={units}, "
                f"SENIX={senix} ({sensor}), name={name}")
            self.channel_units[channel] = units
            self.incfg_index_entry.delete(0, 'end')
            self.incfg_index_entry.insert(0, senix.strip())
            self.incfg_name_entry.delete(0, 'end')
            self.incfg_name_entry.insert(0, name.strip('"'))
        except Exception as e:
            self.log(f"ERROR reading input config: {e}")
            messagebox.showerror("Read Failed", str(e))

    # -----------------------------------------------------------------------
    # ALARM HANDLERS
    # -----------------------------------------------------------------------

    def _send_alarm(self):
        """Send the alarm setpoints and enables for the selected input."""
        try:
            channel = self.alarm_ch_var.get()
            high = self._read_float_entry(
                self.alarm_high_entry, "High alarm")
            low = self._read_float_entry(
                self.alarm_low_entry, "Low alarm")
        except ValueError as e:
            self.log(f"ERROR: {e}")
            messagebox.showerror("Invalid Input", str(e))
            return

        if low > high:
            self.log("ERROR: Low alarm is above the high alarm.")
            messagebox.showerror(
                "Invalid Input",
                "The low alarm setpoint must not exceed the high one.")
            return

        self._safe_command(
            f"Set input {channel} alarms: high={high}, low={low}, "
            f"high_en={self.alarm_high_en_var.get()}, "
            f"low_en={self.alarm_low_en_var.get()}",
            self.backend.set_alarm, channel, high, low,
            self.alarm_high_en_var.get(),
            self.alarm_low_en_var.get())

    def _read_alarm(self):
        """Read the alarm setpoints and enables for the selected input."""
        if not self._require_connection():
            return
        try:
            channel = self.alarm_ch_var.get()
            high, low, hiena, loena = self.backend.get_alarm(channel)
            self.log(
                f"Read input {channel} alarms: high={high}, low={low}, "
                f"high_enable={hiena}, low_enable={loena}")
            self.alarm_high_entry.delete(0, 'end')
            self.alarm_high_entry.insert(0, high)
            self.alarm_low_entry.delete(0, 'end')
            self.alarm_low_entry.insert(0, low)
            self.alarm_high_en_var.set(hiena.upper().startswith('Y'))
            self.alarm_low_en_var.set(loena.upper().startswith('Y'))
        except Exception as e:
            self.log(f"ERROR reading alarms: {e}")
            messagebox.showerror("Read Failed", str(e))

    # -----------------------------------------------------------------------
    # OVER-TEMPERATURE DISCONNECT HANDLERS
    # -----------------------------------------------------------------------

    def _send_overtemp(self):
        """Send the over-temperature disconnect configuration."""
        try:
            channel = self.otd_ch_var.get()
            temperature = self._read_float_entry(
                self.otd_temp_entry, "Over-temperature limit")
        except ValueError as e:
            self.log(f"ERROR: {e}")
            messagebox.showerror("Invalid Input", str(e))
            return

        enable = self.otd_enable_var.get()
        if not enable and not messagebox.askyesno(
                "Disable Over-Temperature Protection",
                "The 'Enable over-temperature disconnect' box is "
                "unticked, so sending this will DISABLE the "
                "protective heater cut-out.\n\nSend anyway?"):
            self.log("OVERTEMP send cancelled.")
            return

        self._safe_command(
            f"Set over-temperature disconnect: source={channel}, "
            f"limit={temperature} K, enable={enable}",
            self.backend.set_overtemp, enable, channel, temperature)

    def _read_overtemp(self):
        """Read the over-temperature disconnect configuration."""
        if not self._require_connection():
            return
        try:
            enable, source, temp = self.backend.get_overtemp()
            self.log(
                f"Read over-temperature disconnect: enable={enable}, "
                f"source={source}, limit={temp}")
            self.otd_temp_entry.delete(0, 'end')
            self.otd_temp_entry.insert(0, temp)
            self.otd_enable_var.set(
                enable.upper().startswith(('Y', 'O')) and
                enable.upper() != 'OFF')
        except Exception as e:
            self.log(f"ERROR reading over-temperature disconnect: {e}")
            messagebox.showerror("Read Failed", str(e))

    # -----------------------------------------------------------------------
    # ADVANCED / SYSTEM HANDLERS
    # -----------------------------------------------------------------------

    def _send_lockout(self):
        """Send the front-panel keypad lockout setting."""
        enable = self.lockout_var.get() == 'On'
        self._safe_command(
            f"Set keypad lockout {'ON' if enable else 'OFF'}",
            self.backend.set_lockout, enable)

    def _send_display_settings(self):
        """Send the display resolution and filter time constant."""
        resolution = self.dres_var.get()
        tc = self.distc_var.get()
        if self._safe_command(
                f"Set display resolution to {resolution}",
                self.backend.set_display_resolution,
                resolution) is None:
            return
        self._safe_command(
            f"Set display filter time constant to {tc} s",
            self.backend.set_display_time_constant, tc)

    def _read_errors(self):
        """Read the instrument error queue."""
        if not self._require_connection():
            return
        try:
            errors = self.backend.get_error_queue()
            self.log(f"Error queue: {errors}")
        except Exception as e:
            self.log(f"ERROR reading error queue: {e}")
            messagebox.showerror("Read Failed", str(e))

    def _save_to_flash(self):
        """Persist the current configuration to flash memory."""
        if not self._require_connection():
            return
        if not messagebox.askyesno(
                "Save to Flash",
                "SYSTEM:NVSAVE writes the CURRENT instrument "
                "configuration to flash, so it becomes the power-up "
                "state.\n\nSave now?"):
            self.log("NVSAVE cancelled.")
            return
        self._safe_command(
            "Save configuration to flash (SYSTEM:NVSAVE)",
            self.backend.save_to_flash)

    def _factory_reset(self):
        """Send *RST after two confirmations."""
        if not self._require_connection():
            return
        if not messagebox.askyesno(
                "Hardware Reset",
                "*RST performs a HARDWARE reset of the Cryocon.\n\n"
                "The instrument stops responding on every remote "
                "interface for about 15 seconds and comes back at its "
                "last power-up settings. Any running control is "
                "interrupted.\n\nContinue?"):
            self.log("Hardware reset cancelled.")
            return
        if not messagebox.askyesno(
                "Confirm Hardware Reset",
                "Are you sure? Nothing else should be relying on this "
                "controller right now."):
            self.log("Hardware reset cancelled.")
            return

        self._stop_polling()
        self._safe_command(
            "HARDWARE RESET (*RST)",
            self.backend.reset)
        self.log(
            "Reset sent. The instrument is unreachable for about 15 s; "
            "restart polling once it answers again.")

    # -----------------------------------------------------------------------
    # POLLING / LIVE STATUS
    # -----------------------------------------------------------------------

    def _open_self_test(self):
        """Open the read-only self-test window (one at a time).

        A second window would put a second caller on the same VISA
        session, and both would read each other's replies.
        """
        if not self._require_connection():
            return
        existing = getattr(self, '_self_test_window', None)
        if existing is not None:
            try:
                existing.win.deiconify()
                existing.win.lift()
                existing.win.focus_force()
                return
            except Exception:
                self._self_test_window = None
        self._self_test_window = CryoconSelfTestWindow(self)
        self.log("Self-test window opened (read-only; nothing is written "
                 "to the instrument).")

    def _toggle_polling(self):
        """Start or stop the live status polling."""
        if self.polling_active:
            self._stop_polling()
        else:
            self._start_polling()

    def _start_polling(self):
        """Start the staged polling loop (idempotent).

        v1.2, 4 Sep 2026: a second Start while a tick was still queued
        used to leave two after() chains alive on one VISA session. Each
        chain blocks the Tk thread for its stage, so the window stopped
        repainting and looked hung. Start now refuses while active, and
        Stop cancels the queued tick instead of only clearing the flag.
        """
        if not self._require_connection():
            return
        if self.polling_active:
            return
        self.polling_active = True
        self._poll_stage = 0
        self._poll_notes = {}
        # What this firmware refuses is re-learned on every Start, so a
        # restart after a firmware change or a bus fix asks afresh.
        self._poll_refused = set()
        self._poll_answered = set()
        self.poll_btn.config(text="Stop Polling")
        self.log(f"Live status polling started ({self.POLL_STAGE_COUNT} "
                 f"groups at {self.POLL_STAGE_MS} ms; full refresh every "
                 f"{self.POLL_STAGE_COUNT * self.POLL_STAGE_MS / 1000:.1f} s).")
        self._poll_begin()

    def _stop_polling(self):
        """Stop the polling loop and cancel any queued tick."""
        self.polling_active = False
        after_id = getattr(self, '_poll_after_id', None)
        if after_id is not None:
            self._poll_after_id = None
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        self.poll_btn.config(text="Start Polling")
        if self.is_connected:
            self.log("Live status polling stopped.")

    # The questions of a group are asked on a thread of their own, so that one
    # that is never answered (10 s each) does not freeze the window. What a
    # reply or a silence means is still decided in _poll_loop().
    POLL_IN_BACKGROUND = True
    POLL_CHECK_MS = 30

    def _poll_begin(self):
        """Ask one group in the background, then hand the replies to
        _poll_loop() on the window's thread."""
        self._poll_after_id = None
        if not self.polling_active or not self.is_connected:
            return
        if not self.POLL_IN_BACKGROUND:
            self._poll_loop()
            return
        questions, replies = [], {}
        self._poll_questions = questions          # _poll_field() only notes them
        try:
            self._poll_stage_dispatch(getattr(self, '_poll_stage', 0) % self.POLL_STAGE_COUNT)
        finally:
            self._poll_questions = None
        known = set(self.__dict__.get('_poll_answered') or ()) | set(self.POLL_ALWAYS_ANSWERED)

        def ask():
            for key, read in questions:
                time.sleep(0.02)                  # a waiting button goes first
                if not self.polling_active:
                    return
                try:
                    replies[key] = (read(), None)
                except Exception as e:
                    replies[key] = (None, e)
                    if key in known and self._is_bus_error(e):
                        return                    # dead bus: one timeout, not eight

        worker = threading.Thread(target=ask, daemon=True)
        worker.start()
        self._poll_after_id = self.root.after(
            self.POLL_CHECK_MS, self._poll_collect, worker, replies)

    def _poll_collect(self, worker, replies):
        self._poll_after_id = None
        if not self.polling_active or not self.is_connected:
            return
        if worker.is_alive():
            self._poll_after_id = self.root.after(
                self.POLL_CHECK_MS, self._poll_collect, worker, replies)
            return
        self._poll_replies = replies
        try:
            self._poll_loop()
        finally:
            self._poll_replies = None

    def _poll_loop(self):
        """Refresh one group of status fields, then schedule the next.

        The original version asked for everything at once: four channel
        temperatures, four alarms, two output powers, two heater read-backs,
        the control status, two setpoints, two PID triplets, two loop types
        and sources, two ramp states and rates, the range and load, the
        over-temperature settings and the lockout. That is more than thirty
        queries fired back to back on the Tk main thread once a second. It
        froze the window and it is the traffic pattern that left this
        firmware revision refusing the next command. Each tick now refreshes
        one group and the panel cycles through them.
        """
        self._poll_after_id = None
        if not self.polling_active or not self.is_connected:
            return
        stage = getattr(self, '_poll_stage', 0) % self.POLL_STAGE_COUNT
        self._poll_stage = (stage + 1) % self.POLL_STAGE_COUNT
        try:
            self._poll_stage_dispatch(stage)
        except Exception as e:
            self.log(f"Polling error: {e}")
            # A bus error (VI_ERROR_TMO and friends) costs a full VISA
            # timeout per query, and stage 0 alone is eight queries: keep
            # rescheduling and the window freezes for over a minute per
            # tick. Stop the loop; the operator restarts it once the bus
            # answers again. A sensor fault ('-------', '.......') is a
            # CryoconStatusError handled inside the stage and never lands
            # here, and neither does a query this firmware simply refuses
            # (see _poll_field).
            if self._is_bus_error(e):
                self.log("Live status polling stopped: the instrument did "
                         "not answer. Check the bus, then press Start "
                         "Polling again.")
                self._stop_polling()
                return
        if self.polling_active:
            self._poll_after_id = self.root.after(self.POLL_STAGE_MS,
                                                  self._poll_begin)

    # -- polling stages -----------------------------------------------------

    POLL_STAGE_MS = 400        # gap between groups
    POLL_STAGE_COUNT = 7       # so a full refresh takes about 2.8 s

    # Fields whose query every Cryo-con answers, so a timeout on one of
    # them is the bus and never the firmware. An input with nothing on it
    # still answers INPUT? - with '-------', as channels B-D of the lab
    # unit do.
    POLL_ALWAYS_ANSWERED = tuple(
        f'temp_{ch}' for ch in Cryocon34Backend.INPUT_CHANNELS)

    @staticmethod
    def _is_bus_error(exc):
        """A failure of the bus or the session, not of one reply.

        Runs inside every field's except clause, so it must not raise
        itself: a pyvisa without VisaIOError (a stub, a broken install)
        answers False rather than taking the poll loop down with it.
        """
        if isinstance(exc, ConnectionError):
            return True
        visa_error = getattr(pyvisa, 'VisaIOError', None)
        return isinstance(visa_error, type) and isinstance(exc, visa_error)

    def _poll_field(self, key, read, render, on_error=None):
        """Refresh one status label, and decide what a failure means.

        A Cryo-con answers a query it does not take with silence, so a
        refused query and a dead bus look identical at the call site: a
        full VISA timeout. The lab Model 34 refuses CONTROL? (5 of 5
        diagnostic runs, 25 Sep 2026). Before v1.5 every per-field except
        clause swallowed that timeout, so the "stop on a bus error" branch
        in _poll_loop could never run: CONTROL? froze the window for 10 s
        in every 2.8 s cycle, and a genuinely dead bus was polled for ever.
        Now:

          - a field that has not answered since polling started is taken
            to be refused by this firmware. It costs its timeout ONCE, is
            logged once, shows 'no answer', and is not asked again until
            polling is restarted;
          - a field that HAS answered, or one of POLL_ALWAYS_ANSWERED,
            timing out means the bus has gone. The error goes up to
            _poll_loop, which stops polling, and nothing else in the stage
            is asked - one timeout, not eight;
          - any other failure (a status string, an unparseable reply) is the
            field's own business: on_error deals with it, or the label is
            left as it was.
        """
        refused = self.__dict__.setdefault('_poll_refused', set())
        answered = self.__dict__.setdefault('_poll_answered', set())
        if key in refused:
            return
        questions = self.__dict__.get('_poll_questions')
        if questions is not None:
            questions.append((key, read))
            return
        replies = self.__dict__.get('_poll_replies')
        try:
            if replies is None:
                value = read()
            else:
                value, error = replies[key]
                if error is not None:
                    raise error
            text = render(value)
        except Exception as e:
            if not self._is_bus_error(e):
                if on_error is not None:
                    on_error(e)
                return
            if key in answered or key in self.POLL_ALWAYS_ANSWERED:
                raise
            refused.add(key)
            self.status_labels[key].config(text="no answer")
            self._poll_note(key, f"{key}: no answer ({type(e).__name__}). "
                                 "This unit does not seem to take that query, "
                                 "so it is not asked again until polling is "
                                 "restarted.")
            return
        answered.add(key)
        self.status_labels[key].config(text=text)

    def _poll_stage_dispatch(self, stage):
        if stage == 0:
            self._poll_temperatures()
        elif stage == 1:
            self._poll_power()
        elif stage == 2:
            self._poll_control_and_setpoints()
        elif stage == 3:
            self._poll_pid()
        elif stage == 4:
            self._poll_type_and_source()
        elif stage == 5:
            self._poll_ramp()
        else:
            self._poll_range_and_safety()

    def _show_temperature_problem(self, ch, e):
        """Name the condition instead of showing a bare 'Error': an unused
        channel reads as a sensor fault, and that is worth seeing."""
        if isinstance(e, CryoconStatusError):
            self.status_labels[f'temp_{ch}'].config(text="no sensor")
            self._poll_note(f'temp_{ch}', str(e))
        else:
            self.status_labels[f'temp_{ch}'].config(text="Error")
            self._poll_note(f'temp_{ch}', f"{type(e).__name__}: {e}")

    def _poll_temperatures(self):
        # Temperatures and alarm flags (all channels). The reading is in
        # each channel's own display units, so the units are shown
        # alongside rather than assumed to be Kelvin.
        for ch in Cryocon34Backend.INPUT_CHANNELS:
            self._poll_field(
                f'temp_{ch}',
                lambda ch=ch: self.backend.get_temperature(ch),
                lambda temp, ch=ch: (
                    f"{temp:.3f} {self.channel_units[ch]}".strip()),
                on_error=lambda e, ch=ch: self._show_temperature_problem(
                    ch, e))
            self._poll_field(
                f'alarm_{ch}',
                lambda ch=ch: self.backend.get_alarm_status(ch),
                lambda text: text)

    def _poll_power(self):
        # Loop output power and heater read-back
        for loop in Cryocon34Backend.LOOPS:
            self._poll_field(
                f'outpwr_{loop}',
                lambda loop=loop: self.backend.get_output_power(loop),
                lambda pwr: f"{pwr:.1f} %",
                on_error=lambda e, loop=loop: self.status_labels[
                    f'outpwr_{loop}'].config(text="Error"))
            self._poll_field(
                f'htrread_{loop}',
                lambda loop=loop: self.backend.get_heater_readback(loop),
                lambda text: text)

    def _poll_control_and_setpoints(self):
        # Control engage status. CONTROL? is refused by the lab unit, so
        # this field reads 'no answer' there after the first cycle.
        self._poll_field('control_status',
                         lambda: self.backend.get_control_status(),
                         lambda text: text)
        # Setpoints
        for loop in Cryocon34Backend.LOOPS:
            self._poll_field(
                f'setpoint_{loop}',
                lambda loop=loop: self.backend.get_setpoint(loop),
                lambda sp: f"{sp:.3f}")

    def _poll_pid(self):
        # PID gains
        for loop in Cryocon34Backend.LOOPS:
            self._poll_field(
                f'pid_{loop}',
                lambda loop=loop: self.backend.get_pid(loop),
                lambda pid: f"P={pid[0]}, I={pid[1]} s, D={pid[2]}")

    def _poll_type_and_source(self):
        # Control type and source channel
        for loop in Cryocon34Backend.LOOPS:
            self._poll_field(
                f'type_{loop}',
                lambda loop=loop: (self.backend.get_loop_type(loop),
                                   self.backend.get_loop_source(loop)),
                lambda pair: f"{pair[0]} / {pair[1]}")

    def _poll_ramp(self):
        # Ramp state and rate
        for loop in Cryocon34Backend.LOOPS:
            self._poll_field(
                f'ramp_{loop}',
                lambda loop=loop: (self.backend.get_ramp_status(loop),
                                   self.backend.get_rate(loop)),
                lambda pair: f"{pair[0]}, {pair[1]} /min")

    def _poll_range_and_safety(self):
        # Loop 1 heater range and load
        self._poll_field(
            'range_1',
            lambda: (self.backend.get_range(), self.backend.get_load()),
            lambda pair: f"{pair[0]} / {pair[1]} ohm")
        # Over-temperature disconnect
        self._poll_field(
            'overtemp',
            lambda: self.backend.get_overtemp(),
            lambda ot: f"{ot[0]}, {ot[1]}, {ot[2]}")
        # Keypad lockout
        self._poll_field('lockout',
                         lambda: self.backend.get_lockout(),
                         lambda text: text)

    def _poll_note(self, key, message):
        """Log a polling problem once per field, not once per second."""
        if getattr(self, '_poll_notes', None) is None:
            self._poll_notes = {}
        if self._poll_notes.get(key) != message:
            self._poll_notes[key] = message
            self.log(f"  Poll: {message}")

    # -----------------------------------------------------------------------
    # WINDOW CLOSE
    # -----------------------------------------------------------------------

    def _on_closing(self):
        """Handle window close event.

        Polling is stopped BEFORE the confirmation dialog: askyesno runs a
        nested Tk event loop, so queued poll ticks kept firing (and
        blocking on VISA) behind the dialog, which is one way the window
        appeared hung while closing. If the operator cancels, polling
        resumes.
        """
        # A self-test worker mid-probe is blocked on VISA. Tell it to stop
        # and take its window down before anything closes the session
        # underneath it.
        self_test = getattr(self, '_self_test_window', None)
        if self_test is not None:
            try:
                self_test._close()
            except Exception:
                pass
            self._self_test_window = None

        if self.is_connected:
            was_polling = self.polling_active
            self._stop_polling()
            if messagebox.askyesno(
                    "Exit",
                    "You are still connected to the instrument.\n\n"
                    "Disconnecting is non-destructive - the "
                    "instrument will retain all settings and "
                    "continue controlling.\n\n"
                    "Disconnect and exit?"):
                self.backend.disconnect()
                self.root.destroy()
            elif was_polling:
                self._start_polling()
        else:
            self.root.destroy()


# ===============================================================================
# CRYOCON MODEL 34 SELF-TEST  (read-only behaviour survey)
# ===============================================================================
#
# WHY THIS EXISTS
#
# Several mnemonics in this programme came from the Model 32/32B manual,
# because that is the manual that was to hand when it was written. The
# Model 34's own manual (shipped as "The User Interface - Cryogenic
# Control Systems, Inc..pdf") does NOT document all of them. On
# 17 Sep 2026 one of them - LOOP <n>:OUTPWR? - turned out to be absent
# from both the Model 34 and the 24C manuals, and it had been sitting in
# the dielectric temperature scan's per-sweep heater read.
#
# That one mattered because of HOW a Cryo-con rejects a command it does
# not know: it does not answer at all. There is no error string, so the
# call surfaces as a VISA timeout - indistinguishable, at the call site,
# from a dead bus. Put that inside a measurement loop in front of a
# retry-forever reconnect handler and an unattended run spends the night
# reconnecting over a logging column.
#
# Guessing from a manual for a different model is how that happened. This
# self-test asks the instrument itself. It sends every query these
# programmes rely on, times each one, records the reply verbatim, and
# says plainly which mnemonics this particular unit and firmware answer.
#
# SAFETY: every probe is a QUERY. The self-test sends no write of any
# kind - no *RST, no CONTROL, no STOP, no setpoint, loop, heater or
# configuration command - so it is safe to run while the Cryo-con is
# controlling a live experiment. The only state it touches is the VISA
# session timeout, which it lowers for the duration (an unknown command
# costs one whole timeout, and at 10 s a survey of a dozen of them would
# be minutes of dead air) and restores when it finishes.

# Probes, as (group, command, status, note).
#
#   'DOC'    the Model 34 manual documents this command
#   'UNDOC'  it does not - these are the ones being settled
#   'FORM'   an alternate or short form the manual shows; checking that
#            this firmware really accepts it
CC34_SELF_TEST_PROBES = [
    # -- identity and firmware ------------------------------------------
    ("Identity", "*IDN?", "DOC",
     "manual: 'Cryocon Model 34 Rev <fw><hw>'"),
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
    # This is the group behind the '77.350K' bug: a number with a trailing
    # unit character, which plain float() rejects.
    ("Reading shape", "INPUT? A", "DOC",
     "does the reply carry a trailing unit character?"),
    ("Reading shape", "INPUT A:UNITS?", "DOC", "expect K, C, F, V or O"),
    ("Reading shape", "INPUT A:TEMPER?", "DOC",
     "manual's alternate form of INPUT? A"),
    ("Reading shape", "INP? A", "FORM", "documented short form"),
    ("Reading shape", "INP A:TEMP?", "FORM", "documented short form"),
    ("Reading shape", "INPUT? 0", "DOC",
     "numeric channel form (0-3)"),
    ("Reading shape", "INPUT? CHA", "DOC", "channel-tag form"),
    ("Reading shape", "INP A:TEMP?;UNIT?", "FORM",
     "manual's compound-query example; expect '27.9906K' or two fields"),

    # -- loop addressing: the answer, now that it is settled -------------
    #
    # Placed FIRST among the loop probes because it decides how to read
    # every one below it. On the lab unit the name form answers and the
    # numbered form does not (2026-09-25, five runs). This module now
    # sends the name form, so the self-test must show it working - and
    # show the numbered form failing - on the controller in front of it.
    ("Loop addressing", "HEATER:SETPT?", "VERIFIED",
     "loop 1 setpoint by NAME - what this module now sends"),
    ("Loop addressing", "HEATER:TYPE?", "VERIFIED", "loop 1 control type"),
    ("Loop addressing", "HEATER:SOURCE?", "VERIFIED",
     "loop 1 controlling input"),
    ("Loop addressing", "HEATER:RANGE?", "VERIFIED", "loop 1 heater range"),
    ("Loop addressing", "HEATER:LOAD?", "VERIFIED", "loop 1 load resistance"),
    ("Loop addressing", "HEATER:RATE?", "VERIFIED", "loop 1 ramp rate"),
    ("Loop addressing", "HEATER:RAMP?", "VERIFIED", "is a ramp running?"),
    ("Loop addressing", "HEATER:PGAIN?", "VERIFIED", "loop 1 P"),
    ("Loop addressing", "HEATER:IGAIN?", "VERIFIED",
     "loop 1 I - SECONDS on a Cryo-con, and larger is SLOWER"),
    ("Loop addressing", "HEATER:DGAIN?", "VERIFIED", "loop 1 D"),
    ("Loop addressing", "AOUT:SETPT?", "VERIFIED", "loop 2 setpoint"),
    ("Loop addressing", "AOUT:TYPE?", "VERIFIED", "loop 2 control type"),
    ("Loop addressing", "AOUT:MODE?", "VERIFIED",
     "the manual's worked example is 'AOUT: MODE HTR'"),
    ("Loop addressing", "LOOP 1:SETPT?", "DOC",
     "the numbered form the manual documents - expected to TIME OUT here; "
     "if it answers, this unit takes both and the fallback is live"),

    # -- heater read-back: the question this file was written for --------
    ("Heater read-back", "HEATER:OUTPWR?", "VERIFIED",
     "the read-back that WORKS on the lab unit, undocumented though it is"),
    ("Heater read-back", "HEATER:HTRREAD?", "DOC",
     "the documented mnemonic under the verified prefix - times out on the "
     "lab unit, which is why the probe tries more than one"),
    ("Heater read-back", "HEATER:PMANUAL?", "VERIFIED",
     "loop 1 manual output power"),
    ("Heater read-back", "LOOP 1:HTRREAD?", "DOC",
     "THE documented heater read-back; manual example reply '22%'"),
    ("Heater read-back", "LOOP 2:HTRREAD?", "DOC", "same, loop 2"),
    ("Heater read-back", "LOOP 1:HTRR?", "FORM", "documented short form"),
    ("Heater read-back", "LOOP 1:OUTPWR?", "UNDOC",
     "NOT in the Model 34 or 24C manual - does this firmware take it?"),
    ("Heater read-back", "LOOP 1:PMANUAL?", "DOC",
     "manual-mode output power setting"),
    ("Heater read-back", "LOOP 3:HTRREAD?", "UNDOC",
     "a Model 34 has two loops; a 24C has four. Expect this to be "
     "refused - it tells us the loop count from the instrument itself"),

    # -- the other mnemonics this programme inherited from the 32B -------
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
    ("Loop 1 state", "CONTROL?", "DOC", "are the loops engaged?"),
    ("Loop 1 state", "SYSTEM:LOOP?", "DOC", "expect ON or OFF"),
    ("Loop 1 state", "LOOP 1:SOURCE?", "DOC", "controlling input channel"),
    ("Loop 1 state", "LOOP 1:SETPT?", "DOC", "setpoint"),
    ("Loop 1 state", "LOOP 1:TYPE?", "DOC", "OFF/PID/MAN/TABLE/RAMPP/RAMPT"),
    ("Loop 1 state", "LOOP 1:RANGE?", "DOC", "primary heater range"),
    ("Loop 1 state", "LOOP 1:LOAD?", "DOC", "25 or 50 ohm"),
    ("Loop 1 state", "LOOP 1:RATE?", "DOC", "ramp rate, units/min"),
    ("Loop 1 state", "LOOP 1:RAMP?", "DOC", "is a ramp in progress?"),
    ("Loop 1 state", "LOOP 1:PGAIN?", "DOC", "P"),
    ("Loop 1 state", "LOOP 1:IGAIN?", "DOC",
     "I - on a Cryo-con this is SECONDS and larger is SLOWER"),
    ("Loop 1 state", "LOOP 1:DGAIN?", "DOC", "D"),
    ("Loop 1 state", "LOOP 1:TABLEIX?", "DOC", "PID table index"),
    ("Loop 1 state", "LOOP 1:NAME?", "DOC", "loop name string"),
    ("Loop 1 state", "PIDTABLE? 1", "DOC",
     "name of PID table 1 - what LOOP:TABLEIX selects"),
    ("Loop 1 state", "PIDTABLE 1:NENTRY?", "DOC", "its number of entries"),
    ("Loop 1 state", "HEATER:AUTOTUNE:STATUS?", "DOC",
     "autotune state; the manual prefixes autotune with HEATER or AOUT"),
    ("Loop 1 state", "HEATER:AUTOTUNE:DELTAP?", "DOC",
     "autotune maximum power excursion"),

    # -- safety cut-out ---------------------------------------------------
    ("Safety", "OVERTEMP:ENABLE?", "DOC", "over-temperature disconnect"),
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

# Channels swept in the per-channel section.
CC34_SELF_TEST_CHANNELS = ("A", "B", "C", "D")

CC34_SELF_TEST_CHANNEL_PROBES = [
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
# block that cannot be edited, then twelve user curve slots for
# calibrated sensors (a Cernox has to go in one of these - the Model 34
# ships no Cernox curve of its own).
#
# THE MANUAL CONTRADICTS ITSELF ABOUT WHERE THE USER SLOTS START.
# Appendix A's "Factory Installed Curves" runs index 0-13, ending at
# '13 AuFe 0.07%'. Its "User Installed Sensor Curves" on the very next
# page says 'Senix index 10 = User 1' through '21 = User 12'. Index 10
# cannot be both 'TC type K' and 'User Sensor 1'. Work on this firmware
# in Sep 2026 put the user block at index 15-26 (user curve n = index
# n + 14), which matches neither table.
#
# So the map is not read out of the manual, it is read off the
# instrument: sweep SENTYPE? over the index range and print the name at
# every index. Whatever comes back IS the map, and the type strings that
# come back ARE this firmware's vocabulary - which matters, because
# CALCUR silently discards a whole curve block whose type field it
# cannot identify.
CC34_SENSOR_TABLE_MAX_INDEX = 30

# Asked only at an index whose SENTYPE? answered, so an empty tail past
# the end of the table does not cost three timeouts per index.
CC34_SENSOR_TABLE_DETAIL = ("SENTYPE {ix}:TYPE?", "SENTYPE {ix}:MULTIPLY?")

# CALCUR? is deliberately NOT sent. It returns a whole curve block - a
# header plus up to 200 points - and a single query() reads one line,
# which would leave the rest of the block queued on the bus and
# desynchronise every reply after it. That is not a thing to do to a
# controller running an experiment. The curve contents already have
# their own read-only window: Sensor_Curve_Viewer_CC34_GUI.py.
CC34_SELF_TEST_SKIPPED = [
    ("CALCUR? <ix>",
     "returns a multi-line curve block; one query() would leave the rest "
     "on the bus. Use Sensor_Curve_Viewer_CC34_GUI.py instead."),
    ("SENTYPE <ix>:NAME <name>, CALCUR <n>, INPUT <ch>:SENIX <ix>",
     "writes. This survey never writes."),
]

# Bus-timing section. Both bursts are the same harmless query; the point
# is whether back-to-back traffic without the pacing gap still answers.
# CRYOCON_MIN_GAP_S exists because of a write timeout seen on a Rev 3.03A
# unit, and nobody has since measured whether it is still needed.
CC34_SELF_TEST_BURST_COMMAND = "INPUT? A"
CC34_SELF_TEST_BURST_N = 10

# A shorter VISA timeout while the survey runs (see SAFETY above).
CC34_SELF_TEST_TIMEOUT_MS = 3000


class CryoconSelfTest:
    """Runs the probe list against a live CryoconLink, on a worker thread.

    Results are pushed onto a queue as ('line', text) / ('progress', a, b)
    / ('done', summary) tuples. Nothing here touches Tk: a worker that
    calls into the window, or into root.after(), raises 'main thread is
    not in main loop' as soon as the main thread is not sitting in
    mainloop(), and the message is lost. The window drains the queue from
    its own after() chain instead.
    """

    def __init__(self, link, out_queue, stop_event):
        self.link = link
        self.queue = out_queue
        self.stop = stop_event
        self.rows = []          # (group, command, status, verdict, ms, raw)
        self.sensor_table = {}  # index -> (name, type, multiplier) or None

    # -- output helpers --

    def _emit(self, text=""):
        self.queue.put(("line", text))

    def _progress(self, done, total):
        self.queue.put(("progress", done, total))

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
            verdict = "TIMEOUT" if "TMO" in raw or "imeout" in raw else "ERROR"
        self.rows.append((group, command, status, verdict, elapsed, raw))
        flag = {"OK": "  ", "NACK": "!!", "EMPTY": "??",
                "TIMEOUT": "XX", "ERROR": "XX"}.get(verdict, "??")
        self._emit(f" {flag} {command:<24} {verdict:<8} "
                   f"{elapsed:7.0f} ms  {raw!r}")
        if note:
            self._emit(f"                                 -- {note}")
        return verdict

    # -- the survey --

    def run(self):
        try:
            self._run()
        except Exception:
            # Format the traceback HERE, on the thread where the exception
            # is live. traceback.format_exc() on the Tk thread has no live
            # exception and prints 'NoneType: None'.
            self._emit("")
            self._emit("SELF-TEST ABORTED - unexpected fault:")
            for line in traceback.format_exc().splitlines():
                self._emit("    " + line)
            self.queue.put(("done", None))

    def _run(self):
        channel_probes = [
            (f"Channel {ch}", tmpl.format(ch=ch), st, note)
            for ch in CC34_SELF_TEST_CHANNELS
            for tmpl, st, note in CC34_SELF_TEST_CHANNEL_PROBES
        ]
        all_probes = list(CC34_SELF_TEST_PROBES) + channel_probes
        total = len(all_probes)

        self._emit("=" * 78)
        self._emit("CRYOCON MODEL 34 SELF-TEST - read-only behaviour survey")
        self._emit("=" * 78)
        self._emit(f"Started        : {datetime.now():%Y-%m-%d %H:%M:%S}")
        self._emit(f"VISA address   : {self.link.address}")
        self._emit(f"*IDN?          : {self.link.idn}")
        self._emit(f"Probe timeout  : {CC34_SELF_TEST_TIMEOUT_MS} ms "
                   f"(normal operating timeout {CRYOCON_TIMEOUT_MS} ms)")
        self._emit(f"Pacing gap     : {CRYOCON_MIN_GAP_S * 1000:.0f} ms "
                   "between operations")
        self._emit("")
        self._emit("Every probe below is a QUERY. Nothing is written to the")
        self._emit("instrument, so its loops, heater and settings are")
        self._emit("untouched. Columns: verdict, round trip, raw reply.")
        self._emit("")
        self._emit("  OK       answered")
        self._emit("  TIMEOUT  no reply - on a Cryo-con this is how an")
        self._emit("           unrecognised command fails")
        self._emit("  NACK     explicitly not acknowledged")
        self._emit("  EMPTY    answered with nothing")
        self._emit("")

        last_group = None
        for index, (group, command, status, note) in enumerate(all_probes, 1):
            if self.stop.is_set():
                self._emit("")
                self._emit("-- stopped by the operator --")
                break
            if group != last_group:
                self._emit("")
                self._emit(f"--- {group} " + "-" * max(0, 62 - len(group)))
                last_group = group
            self._probe(group, command, status, note)
            self._progress(index, total)

        if not self.stop.is_set():
            self._sensor_table()
            self._framing()
            self._bus_timing()
            self._error_queue()
            self._not_asked()
        self._summary()
        self.queue.put(("done", self.rows))

    # -- sensor types and calibration curves --

    def _sensor_table(self):
        """Read the Master Sensor Table off the instrument, index by index.

        This is the section that says what sensor types this controller
        supports and which curves are loaded where. See the note on
        CC34_SENSOR_TABLE_MAX_INDEX for why it is swept rather than taken
        from the manual's Appendix A.
        """
        self._emit("")
        self._emit("--- Master Sensor Table " + "-" * 47)
        self._emit("  Every sensor type this controller knows, read from the")
        self._emit("  instrument. The factory block cannot be edited; the")
        self._emit("  user slots are where a calibrated Cernox or diode goes.")
        self._emit("")
        self._emit(f"  {'ix':>3}  {'name':<20} {'type':<12} multiplier")
        self._emit(f"  {'-' * 3}  {'-' * 20} {'-' * 12} {'-' * 10}")

        for index in range(0, CC34_SENSOR_TABLE_MAX_INDEX + 1):
            if self.stop.is_set():
                return
            try:
                name = self.link.query(f"SENTYPE? {index}")
            except Exception as exc:
                self.sensor_table[index] = None
                self._emit(f"  {index:>3}  -- no reply "
                           f"({type(exc).__name__}) --")
                # Past the end of the table every index behaves the same
                # way. Two in a row is enough to stop asking.
                if self._tail_is_empty(index):
                    self._emit(f"       (nothing answers from index "
                               f"{index - 1} on; end of table)")
                    return
                continue
            details = {}
            for template in CC34_SENSOR_TABLE_DETAIL:
                command = template.format(ix=index)
                try:
                    details[template] = self.link.query(command)
                except Exception as exc:
                    details[template] = f"<{type(exc).__name__}>"
            stype = details.get("SENTYPE {ix}:TYPE?", "")
            mult = details.get("SENTYPE {ix}:MULTIPLY?", "")
            self.sensor_table[index] = (name, stype, mult)
            self._emit(f"  {index:>3}  {name:<20} {stype:<12} {mult}")

    def _tail_is_empty(self, index):
        """True when this index and the one before it both said nothing."""
        return (index >= 1
                and self.sensor_table.get(index) is None
                and self.sensor_table.get(index - 1, "x") is None)

    # -- how replies are framed on the wire --

    def _framing(self):
        """The reply exactly as it arrives, before anything strips it.

        CryoconLink.query() returns reply.strip(), so a trailing '\\r\\n',
        a stray space or a unit character is invisible everywhere else in
        these programmes. The '77.350K' bug lived in that gap.
        """
        self._emit("")
        self._emit("--- Reply framing " + "-" * 53)
        instrument = self.link.instrument
        for attribute in ("read_termination", "write_termination",
                          "send_end", "timeout"):
            try:
                self._emit(f"  session {attribute:<18} = "
                           f"{getattr(instrument, attribute, '<n/a>')!r}")
            except Exception as exc:
                self._emit(f"  session {attribute:<18} = <{exc}>")
        self._emit("  Replies below are UNSTRIPPED - what came off the bus:")
        for command in ("*IDN?", "INPUT? A", "INPUT A:UNITS?",
                        "LOOP 1:HTRREAD?"):
            if self.stop.is_set():
                return
            try:
                raw = instrument.query(command)
                self.link._last_io = time.time()
                self._emit(f"    {command:<20} {raw!r}")
            except Exception as exc:
                self._emit(f"    {command:<20} <{type(exc).__name__}: {exc}>")

    # -- what was deliberately left out --

    def _not_asked(self):
        self._emit("")
        self._emit("--- Deliberately NOT sent " + "-" * 45)
        for command, why in CC34_SELF_TEST_SKIPPED:
            self._emit(f"  {command}")
            self._emit(f"      {why}")

    # -- bus behaviour --

    def _bus_timing(self):
        """Is the pacing gap still needed on this unit?

        CRYOCON_MIN_GAP_S was added after a Rev 3.03A unit refused a write
        that followed too closely on the last one. Nobody has measured
        since. Both bursts send the same harmless reading query.
        """
        self._emit("")
        self._emit("--- Bus timing " + "-" * 56)
        self._emit(f"  {CC34_SELF_TEST_BURST_N} x {CC34_SELF_TEST_BURST_COMMAND!r}, "
                   "paced then unpaced. Queries only.")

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
                       "pacing gap costs "
                       f"{CRYOCON_MIN_GAP_S * 1000:.0f} ms per operation.")
        for entry in unpaced["failures"]:
            self._emit(f"     failure: {entry}")

    def _burst(self, paced):
        """N reads in a row, with or without the pacing gap."""
        command = CC34_SELF_TEST_BURST_COMMAND
        times, ok, failures = [], 0, []
        for _ in range(CC34_SELF_TEST_BURST_N):
            if self.stop.is_set():
                break
            started = time.time()
            try:
                if paced:
                    self.link.query(command)
                else:
                    # Straight at the resource, so the gap is skipped. The
                    # link's own clock is kept honest for whatever runs
                    # after the self-test.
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

    def _error_queue(self):
        """Drain SYSTEM:ERROR? after the survey.

        The interesting question: do the commands that TIMED OUT above
        leave anything behind here, or does an unrecognised Cryo-con
        command vanish without trace? If it vanishes, a wrong mnemonic can
        only ever be found by reading the manual - which is the whole
        reason this self-test exists.
        """
        self._emit("")
        self._emit("--- Error queue after the survey " + "-" * 38)
        for _ in range(10):
            if self.stop.is_set():
                break
            try:
                reply = self.link.query("SYSTEM:ERROR?")
            except Exception as exc:
                self._emit(f"  SYSTEM:ERROR? did not answer: "
                           f"{type(exc).__name__}: {exc}")
                break
            self._emit(f"  {reply!r}")
            if not reply or reply.strip() in ("0", "NO ERROR", "No Error",
                                              "0,\"No error\""):
                break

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

        # The whole point: which of the undocumented mnemonics work here.
        undoc = [r for r in self.rows if r[2] == "UNDOC"]
        if undoc:
            self._emit("")
            self._emit("  Mnemonics the Model 34 manual does NOT document:")
            for _group, command, _st, verdict, ms, _raw in undoc:
                taken = "ACCEPTED by this unit" if verdict == "OK" \
                    else f"REJECTED ({verdict})"
                self._emit(f"    {command:<24} {taken}  [{ms:.0f} ms]")
            self._emit("")
            self._emit("    An ACCEPTED one is safe to keep using on THIS")
            self._emit("    controller but is still not in the manual, so")
            self._emit("    prefer the documented form where one exists.")
            self._emit("    A REJECTED one must be replaced: it costs a full")
            self._emit("    VISA timeout every time it is sent.")

        forms = [r for r in self.rows if r[2] == "FORM" and r[3] != "OK"]
        if forms:
            self._emit("")
            self._emit("  Documented short/alternate forms this firmware "
                       "did NOT take:")
            for _group, command, _st, verdict, _ms, _raw in forms:
                self._emit(f"    {command:<24} {verdict}")

        doc_failed = [r for r in self.rows if r[2] == "DOC" and r[3] != "OK"]
        if doc_failed:
            self._emit("")
            self._emit("  DOCUMENTED commands that did not answer (worth a "
                       "second look - a wiring, option or firmware issue):")
            for _group, command, _st, verdict, _ms, _raw in doc_failed:
                self._emit(f"    {command:<24} {verdict}")

        # VERIFIED = undocumented, but measured working on the lab Model 34
        # on 2026-09-25. These are the commands this module now SENDS, so a
        # summary that stayed silent about them would be hiding the half of
        # the report a reader most needs: whether the controller in front of
        # them behaves like the one the rewrite was based on.
        verified = [r for r in self.rows if r[2] == "VERIFIED"]
        if verified:
            failed = [r for r in verified if r[3] != "OK"]
            self._emit("")
            self._emit("  Commands verified on the lab Model 34 (2026-09-25) "
                       "but absent from the manual:")
            self._emit(f"    {len(verified) - len(failed)} of "
                       f"{len(verified)} answered here.")
            for _group, command, _st, verdict, ms, _raw in verified:
                mark = "  " if verdict == "OK" else "XX"
                self._emit(f"    {mark} {command:<24} {verdict}")
            if failed:
                self._emit("")
                self._emit("    This controller does NOT behave like the lab "
                           "unit. The loop commands this module sends are the "
                           "name form (HEATER/AOUT); if those failed above, "
                           "temperature control will not work here and "
                           "Cryocon34Backend.loop_prefix_mode should have "
                           "fallen back to the numbered form - check the "
                           "connect log.")

        self._sensor_summary()
        self._reading_chain_summary()

        slow = sorted(self.rows, key=lambda r: -r[4])[:5]
        self._emit("")
        self._emit("  Slowest probes:")
        for _group, command, _st, _verdict, ms, _raw in slow:
            self._emit(f"    {command:<24} {ms:7.0f} ms")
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
                   f"{max(answered)}; nothing answers past "
                   f"{max(answered)}")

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

        # Which curve each input is actually running on.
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

    def _reading_chain_summary(self):
        """Settings that quietly shape every number these programmes log."""
        values = {}
        for _group, command, _st, verdict, _ms, raw in self.rows:
            if verdict == "OK":
                values[command] = raw.strip()

        distc = values.get("SYSTEM:DISTC?")
        dres = values.get("SYSTEM:DRES?")
        if not (distc or dres):
            return
        self._emit("")
        self._emit("  What shapes the numbers this controller reports:")
        if distc:
            self._emit(f"    SYSTEM:DISTC = {distc} s display filter.")
            self._emit("      The manual is explicit that INPUT? is filtered")
            self._emit("      by this, so it is applied to EVERY temperature")
            self._emit("      these programmes log, not just the front panel.")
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


class CryoconSelfTestWindow:
    """The self-test window: run it, watch it, save the log.

    Opened from the Advanced / System panel of the direct-control GUI.
    The parent's status polling is stopped while this runs - two callers
    on one VISA session interleave their traffic and both get nonsense.
    """

    POLL_MS = 60        # how often the queue is drained

    def __init__(self, parent_gui):
        self.parent = parent_gui
        self.link = parent_gui.backend.link
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.after_id = None
        self.saved_timeout = None
        self.resume_polling = False
        self.lines = []

        self.win = tk.Toplevel(parent_gui.root)
        self.win.title("Cryocon Model 34 - Self-Test (read-only)")
        self.win.geometry("900x640")
        self.win.configure(bg=parent_gui.CLR_FRAME_BG)
        self.win.protocol("WM_DELETE_WINDOW", self._close)
        self._build()

    # -- layout --

    def _build(self):
        head = ttk.Frame(self.win, padding=(12, 10, 12, 6), style='Card.TFrame')
        head.pack(fill='x')
        ttk.Label(
            head,
            text="Cryocon Model 34 behaviour survey",
            font=("Segoe UI", 13, "bold")).pack(anchor='w')
        ttk.Label(
            head,
            text=("Sends every query these programmes rely on, times each "
                  "one and records the reply verbatim,\nso which mnemonics "
                  "this unit actually accepts stops being a guess.\n\n"
                  "READ-ONLY: not one write is sent - no *RST, no CONTROL, "
                  "no STOP, no setpoint, loop or heater\ncommand - so it is "
                  "safe to run while the controller is driving a live "
                  "experiment.\n\n"
                  "This runs on the session this window already has. For "
                  "the deeper survey - reading noise and\nresolution, the "
                  "real update rate, the lowest workable VISA timeout, a "
                  "soak test - open\nDiagnostics_CC34_GUI.py "
                  "(launcher: Tools > Diagnostic Tools)."),
            justify='left').pack(anchor='w', pady=(4, 0))

        bar = ttk.Frame(self.win, padding=(12, 4), style='Card.TFrame')
        bar.pack(fill='x')
        self.run_btn = ttk.Button(bar, text="Run Self-Test",
                                  command=self._start)
        self.run_btn.pack(side='left')
        self.stop_btn = ttk.Button(bar, text="Stop", command=self._stop,
                                   state='disabled')
        self.stop_btn.pack(side='left', padx=(6, 0))
        self.save_btn = ttk.Button(bar, text="Save Log As...",
                                   command=self._save_as, state='disabled')
        self.save_btn.pack(side='left', padx=(6, 0))
        self.copy_btn = ttk.Button(bar, text="Copy All",
                                   command=self._copy, state='disabled')
        self.copy_btn.pack(side='left', padx=(6, 0))
        ttk.Button(bar, text="Close", command=self._close).pack(side='right')

        prog = ttk.Frame(self.win, padding=(12, 2), style='Card.TFrame')
        prog.pack(fill='x')
        self.progress = ttk.Progressbar(prog, mode='determinate')
        self.progress.pack(side='left', fill='x', expand=True)
        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(prog, textvariable=self.status_var,
                  width=28).pack(side='right', padx=(10, 0))

        self.text = scrolledtext.ScrolledText(
            self.win, wrap='word', font=("Consolas", 9),
            bg='#F4EFEA', fg='#2C2825', insertbackground='#2C2825',
            relief='flat', highlightthickness=1, highlightbackground='#C8B8A8')
        self.text.pack(fill='both', expand=True, padx=12, pady=(6, 12))
        self.text.config(state='disabled')

    # -- running --

    def _start(self):
        if self.worker is not None and self.worker.is_alive():
            return
        if not self.parent.is_connected or not self.parent.backend.is_connected:
            messagebox.showerror(
                "Not Connected",
                "Connect to the Cryocon before running the self-test.",
                parent=self.win)
            return
        self.link = self.parent.backend.link

        # One VISA session, one caller. Two after() chains talking to the
        # same instrument interleave and both read the wrong replies.
        self.resume_polling = self.parent.polling_active
        if self.resume_polling:
            self.parent._stop_polling()
            self.parent.log("Status polling paused for the self-test.")

        # A probe that is not answered costs one whole timeout.
        try:
            self.saved_timeout = self.link.instrument.timeout
            self.link.instrument.timeout = CC34_SELF_TEST_TIMEOUT_MS
        except Exception:
            self.saved_timeout = None

        self.lines = []
        self.text.config(state='normal')
        self.text.delete('1.0', 'end')
        self.text.config(state='disabled')
        self.stop_event.clear()
        self.run_btn.config(state='disabled')
        self.stop_btn.config(state='normal')
        self.save_btn.config(state='disabled')
        self.copy_btn.config(state='disabled')
        self.progress.config(value=0, maximum=100)
        self.status_var.set("Running...")

        tester = CryoconSelfTest(self.link, self.queue, self.stop_event)
        self.worker = threading.Thread(target=tester.run, daemon=True)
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
                    self._append(item[1])
                elif kind == "progress":
                    done, total = item[1], item[2]
                    self.progress.config(value=done, maximum=total)
                    self.status_var.set(f"Probe {done} of {total}")
                elif kind == "done":
                    self._finish()
                    return
        except queue.Empty:
            pass
        self.after_id = self.win.after(self.POLL_MS, self._pump)

    def _append(self, line):
        self.lines.append(line)
        self.text.config(state='normal')
        self.text.insert('end', line + "\n")
        self.text.see('end')
        self.text.config(state='disabled')

    def _finish(self):
        self.after_id = None
        if self.saved_timeout is not None:
            try:
                self.link.instrument.timeout = self.saved_timeout
            except Exception:
                pass
            self.saved_timeout = None
        self.run_btn.config(state='normal')
        self.stop_btn.config(state='disabled')
        self.save_btn.config(state='normal')
        self.copy_btn.config(state='normal')
        self.status_var.set("Finished.")
        self.progress.config(value=self.progress["maximum"])

        path = self._autosave()
        if path:
            self._append("")
            self._append(f"Log saved to: {path}")
            self.parent.log(f"Self-test finished. Log saved to {path}")
        else:
            self.parent.log("Self-test finished (log not auto-saved; use "
                            "Save Log As...).")

        self._resume_parent_polling()

    def _resume_parent_polling(self):
        """Put the parent's status poll back, if this window paused it.

        Guarded on the connection: _start_polling() opens an error dialog
        when there is none, and this can run while the main window is
        already on its way out.
        """
        if not self.resume_polling:
            return
        self.resume_polling = False
        try:
            if self.parent.is_connected and self.parent.backend.is_connected:
                self.parent._start_polling()
        except Exception:
            pass

    # -- the log --

    def _text(self):
        return "\n".join(self.lines) + "\n"

    def _autosave(self):
        """Write the log beside the operator's home directory.

        Auto-saved rather than offered, because the whole value of this
        window is the file that leaves the lab with you, and a dialog is
        one more thing to forget at the end of a long session.
        """
        name = (f"CC34_selftest_"
                f"{datetime.now():%Y%m%d_%H%M%S}.txt")
        path = os.path.join(os.path.expanduser("~"), name)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._text())
                fh.flush()
                os.fsync(fh.fileno())
            return path
        except Exception as exc:
            self._append(f"Could not auto-save the log: {exc}")
            return None

    def _save_as(self):
        path = filedialog.asksaveasfilename(
            parent=self.win, defaultextension=".txt",
            filetypes=[("Text file", "*.txt"), ("All files", "*.*")],
            initialfile=f"CC34_selftest_{datetime.now():%Y%m%d_%H%M%S}.txt")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._text())
            self.parent.log(f"Self-test log saved to {path}")
        except Exception as exc:
            messagebox.showerror("Save Failed", str(exc), parent=self.win)

    def _copy(self):
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(self._text())
            self.status_var.set("Copied to clipboard.")
        except Exception as exc:
            messagebox.showerror("Copy Failed", str(exc), parent=self.win)

    # -- teardown --

    def _close(self):
        """Stop the worker, put the session back as it was, then close.

        No confirmation dialog: the self-test writes nothing, so there is
        nothing to lose but the on-screen copy of a log that has already
        been saved to disk.
        """
        self.stop_event.set()
        if self.after_id is not None:
            try:
                self.win.after_cancel(self.after_id)
            except Exception:
                pass
            self.after_id = None
        worker = getattr(self, "worker", None)
        if worker is not None and worker.is_alive():
            worker.join(timeout=5.0)
        if worker is None or not worker.is_alive():
            if self.saved_timeout is not None:
                try:
                    self.link.instrument.timeout = self.saved_timeout
                except Exception:
                    pass
                self.saved_timeout = None
            self._resume_parent_polling()
        else:
            saved_tmo = self.saved_timeout
            self.saved_timeout = None
            link = self.link
            resume_fn = self._resume_parent_polling
            parent = self.parent

            def _deferred_restore():
                if worker.is_alive():
                    try:
                        parent.root.after(200, _deferred_restore)
                    except Exception:
                        pass
                    return
                if saved_tmo is not None:
                    try:
                        link.instrument.timeout = saved_tmo
                    except Exception:
                        pass
                try:
                    resume_fn()
                except Exception:
                    pass

            try:
                parent.log(
                    "WARN: Self-test worker still exiting; deferring timeout/polling restore until it exits."
                )
            except Exception:
                pass
            try:
                parent.root.after(200, _deferred_restore)
            except Exception:
                pass
        self.parent._self_test_window = None
        self.win.destroy()


# ---------------------------------------------------------------------------
# MAIN ENTRY POINT
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    if not pyvisa:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Dependency Error",
            "PyVISA is not installed.\n\n"
            "Please run:\n"
            "  pip install pyvisa pyvisa-py\n\n"
            "For NI-VISA backend, install NI-VISA runtime\n"
            "from national instruments.")
        root.destroy()
    else:
        root = tk.Tk()
        app = DirectControlGUI(root)
        root.mainloop()
