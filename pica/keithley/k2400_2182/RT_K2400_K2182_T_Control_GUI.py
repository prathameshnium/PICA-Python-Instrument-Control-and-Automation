"""
Module: RT_K2400_K2182_T_Control_GUI.py
Purpose: GUI module for RT K2400 K2182 T Control GUI.
Legacy tag: v3 (old file-series number; current version is PROGRAM_VERSION)

v2.3 (K2400-TERM-SENSE-1) - K2400 Rear/Front terminals and safety fixes
- Added K2400 Terminals selector ("Rear" / "Front", default "Rear") wired to
  use_rear_terminals()/use_front_terminals() before enabling output, and
  recorded in the output file header. (Sensing mode is not exposed because
  the K2182 nanovoltmeter measures sample voltage.)
- Fixed source_current_range calculation (no * 1.05 overshoot), added K2400
  limit validation and OUTPUT OFF shutdown fallback.
"""

# -------------------------------------------------------------------------------
# Name:         V-T Sweep Active GUI for K2400/2182 & LS350
# Purpose:      Provide a professional GUI for performing automated V vs T sweeps
#               with active temperature control (stabilize then ramp).
# Author:       Prathamesh Deshmukh
# Created:      05/10/2025
# Version:      2.2 (JOSS Cleaned)
# -------------------------------------------------------------------------------

# --- GUI and Plotting Packages ---
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext, Canvas
import os
import math
import time
import traceback
from datetime import datetime
import csv
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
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


try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    import pyvisa
    from pymeasure.instruments.keithley import Keithley2400
    PYMEASURE_AVAILABLE = True
except ImportError:
    pyvisa, Keithley2400 = None, None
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
        # Go up 2 levels: k2400_2182 -> keithley -> pica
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
        # Go up 2 levels: k2400_2182 -> keithley -> pica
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

TERMINAL_REAR = "Rear"
TERMINAL_FRONT = "Front"
TERMINAL_OPTIONS = (TERMINAL_REAR, TERMINAL_FRONT)

K2400_MAX_CURRENT_A = 1.05
# 100 V, not the 2400's 210 V: the 2182/2182A sits across the same sample.
K2400_MAX_COMPLIANCE_V = 100.0
K2400_COMPLIANCE_NOTE = (
    " The Keithley 2182/2182A across the sample measures 120 V at most on "
    "Channel 1 and its inputs are protected to 150 V peak only.")

# --- K2400 source limits and start checks ------------------------------------
# Same text in every PyMeasure K2400 module (compared by
# tests/test_k2400_safety_limits.py); edit all copies together.
K2400_MIN_COMPLIANCE_V = 200e-6      # 0.1 % of the 200 mV range (manual p. 18-68)
K2400_LOW_COMPLIANCE_V = 0.02        # 0.1 % of the 20 V range that *RST selects
K2400_POWER_LIMIT_W = 22.05          # 105 mA x 210 V = 1.05 A x 21 V
K2400_HIGH_V_MAX_CURRENT_A = 0.105   # above this the 2400 allows 21 V at most
K2400_HIGH_I_MAX_VOLTAGE_V = 21.0


def k2400_max_compliance_v(idn=""):
    """Highest compliance allowed: this module's cap, or 21 V on a 2400-LV / 2401."""
    up = str(idn or "").upper().replace(" ", "")
    if "MODEL2401" in up or "MODEL2400-LV" in up or "MODEL2400LV" in up:
        return min(K2400_MAX_COMPLIANCE_V, K2400_HIGH_I_MAX_VOLTAGE_V)
    return K2400_MAX_COMPLIANCE_V


def validate_k2400_source(current_a, compliance_v, idn=""):
    """Raise ValueError unless the current and compliance fit the 2400 (no bus traffic)."""
    current, limit = abs(float(current_a)), float(compliance_v)
    top = k2400_max_compliance_v(idn)
    if not current <= K2400_MAX_CURRENT_A:          # also catches NaN
        raise ValueError(f"Source Current must be within +/-{K2400_MAX_CURRENT_A:g} A.")
    if not K2400_MIN_COMPLIANCE_V <= limit <= top:
        raise ValueError(
            f"Compliance must be between {K2400_MIN_COMPLIANCE_V:g} and {top:g} V."
            + K2400_COMPLIANCE_NOTE)
    slack = 1.0 + 1e-9
    if (current > K2400_HIGH_V_MAX_CURRENT_A * slack
            and limit > K2400_HIGH_I_MAX_VOLTAGE_V * slack):
        raise ValueError(
            f"Above {K2400_HIGH_V_MAX_CURRENT_A * 1e3:g} mA the 2400 allows at most "
            f"{K2400_HIGH_I_MAX_VOLTAGE_V:g} V compliance (22 W limit).")
    if current * limit > K2400_POWER_LIMIT_W * slack:
        raise ValueError(
            f"{current:g} A x {limit:g} V = {current * limit:.3g} W is above the "
            "2400's 22 W limit. Lower the current or the compliance.")


def set_k2400_compliance(k2400, compliance_v):
    """Write the voltage compliance and read it back (:SENS:VOLT:PROT?)."""
    limit = float(compliance_v)
    if limit < K2400_LOW_COMPLIANCE_V:
        # The 2400 refuses a compliance below 0.1 % of the present range.
        k2400.voltage_range = 0.2
    k2400.compliance_voltage = limit
    back = float(k2400.compliance_voltage)
    if not abs(back - limit) <= max(1e-6, 0.01 * limit):
        raise RuntimeError(
            f"K2400 compliance did not stick: set {limit:g} V, :SENS:VOLT:PROT? "
            f"reads {back:g} V. Output left OFF.")


def check_k2400_errors(k2400, max_reads=10):
    """Empty :SYST:ERR? before the output goes on; returns the messages found.

    A -2xx execution error means that a setting was refused, so it raises.
    """
    found = []
    for _ in range(max_reads):
        reply = str(k2400.ask(":SYST:ERR?")).strip()
        try:
            code = int(float(reply.split(",")[0]))
        except ValueError:
            break
        if code == 0:
            break
        found.append(reply)
        if -299 <= code <= -200:
            raise RuntimeError(f"K2400 refused a setting ({reply}). Output left OFF.")
    return found
# --- end of K2400 source limits ----------------------------------------------


def _idn_model(idn):
    """Model field of an *IDN? reply, upper case without spaces ("MODEL2400")."""
    parts = str(idn or "").upper().replace(" ", "").split(",")
    return parts[1] if len(parts) > 1 else parts[0]


def validate_k2400_idn(idn):
    """Refuse to reset or source anything unless *IDN? is a Keithley 24xx."""
    if "KEITHLEY" not in str(idn or "").upper() or not _idn_model(idn).startswith("MODEL24"):
        raise RuntimeError(
            f"'{idn}' is not a Keithley 2400-series SourceMeter. "
            "Check that the VISA addresses are not swapped.")


# --- K2400 OLD REPLY BLOCK (same in every K2400 program) ---
def drop_k2400_reply(dev):
    """Device clear: throw away a reply that still waits in the 2400.

    The lab 2400 (firmware C20) keeps an unread reply and gives it as the
    answer to the next question, and closing the link does not remove it
    (28 Dec 2026). A device clear does. With the output ON it left the output,
    the current and the compliance as they were (3 of 3). The short timeout
    keeps a dead link from holding up the program. Never raises. True if the
    clear went through: if not, an old reply may still wait."""
    session, old, cleared = None, None, False
    try:
        session = dev.adapter.connection if hasattr(dev, "adapter") else dev
        old = getattr(session, "timeout", None)
        if old is not None:
            session.timeout = 1000
        session.clear()
        cleared = True
        time.sleep(0.2)
    except Exception:
        pass
    if old is not None:
        try:
            session.timeout = old
        except Exception:
            pass
    return cleared


def is_old_k2400_reply(reply):
    """True if this answer to *IDN? is an older reply: a reading, '1' or
    '0,"No error"'. An *IDN? text never starts with a number."""
    return str(reply or "").strip().lstrip("+-")[:1].isdigit()
# --- END OF K2400 OLD REPLY BLOCK ---


def open_k2400_checked(address):
    """Open the 2400 and check *IDN? before any write. Returns (session, idn).

    A wrong instrument is closed untouched, so it never gets a reset or an
    OUTPUT OFF."""
    dev = Keithley2400(address)
    try:
        for _ in range(3):             # old replies come first. No device clear
            idn = str(dev.id).strip()  # yet: it could be another instrument
            if not is_old_k2400_reply(idn):
                break
        validate_k2400_idn(idn)
        drop_k2400_reply(dev)          # it is a 2400: nothing old may wait in it
    except Exception:
        try:
            dev.adapter.close()
        except Exception:
            pass
        raise
    return dev, idn


def validate_k2182_idn(idn):
    """Refuse to reset anything that is not a Keithley 2182/2182A."""
    if "KEITHLEY" not in str(idn or "").upper() or not _idn_model(idn).startswith("MODEL2182"):
        raise RuntimeError(
            f"'{idn}' is not a Keithley 2182/2182A nanovoltmeter. "
            "Check that the VISA addresses are not swapped.")


def validate_ls350_idn(idn):
    """Refuse to reset or heat with anything that is not a Lake Shore 350."""
    if not _idn_model(idn).startswith("MODEL350"):
        raise RuntimeError(
            f"'{idn}' is not a Lake Shore Model 350. "
            "Check that the VISA addresses are not swapped.")


def open_visa_checked(rm, address, check, timeout_ms):
    """Open a VISA session and run check(idn) before any write. Returns
    (session, idn); a wrong instrument is closed untouched. A silent *IDN? is
    asked once more after a device clear."""
    dev = rm.open_resource(address)
    try:
        dev.timeout = min(timeout_ms, 5000)       # two tries must not take 2 x 15 s
        try:
            idn = str(dev.query('*IDN?')).strip()
        except Exception:
            # Silent: one device clear (to this address only), then ask again.
            if hasattr(dev, "clear"):
                try:
                    dev.clear()
                except Exception:
                    pass
            time.sleep(0.2)
            idn = str(dev.query('*IDN?')).strip()
        check(idn)
        dev.timeout = timeout_ms
    except Exception:
        try:
            dev.close()
        except Exception:
            pass
        raise
    return dev, idn


# RDGST? bit weights, Model 350 manual section 6.6 (0 = good reading).
RDGST_BITS = (
    (1, "invalid reading"),
    (16, "temp underrange"),
    (32, "temp overrange"),
    (64, "sensor units zero"),
    (128, "sensor units overrange"),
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
    return ", ".join(names or [f"unknown bit(s) {status}"])


class K2182ReadError(RuntimeError):
    """One 2182/2182A :READ? failed; the run goes on until MAX_K2182_MISSES."""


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


class VT_Backend:
    """ Manages communication with the K2400, K2182, and Lakeshore 350. """

    split = None      # SplitRead while the window measures (SPLIT-READ-1)

    meter = None      # MeterRetry during a run (LINK-RETRY-1)
    # '' or why the K2400 is not known to be off. Set only when it is switched
    # off, so that a Start that fails later does not wipe the warning.
    source_problem = ""

    def __init__(self):
        self.k2400 = None
        self.k2182 = None
        self.lakeshore = None
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"Could not initialize VISA: {e}")
                self.rm = None
        else:
            self.rm = None
        self.last_compliance_tripped = False

    def connect(self, k2400_visa, k2182_visa, ls_visa):
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        if not PYMEASURE_AVAILABLE:
            raise ImportError("Pymeasure is not available.")

        # *IDN? is checked before anything is written to an instrument, and a
        # session is kept only if it passed (shutdown() writes to the rest).
        self.k2400 = self.lakeshore = self.k2182 = None
        self.k2400, self.k2400_idn = open_k2400_checked(k2400_visa)
        print(f"  K2400 Connected: {self.k2400_idn}")

        self.k2182, k2182_idn = open_visa_checked(
            self.rm, k2182_visa, validate_k2182_idn, 15000)  # 15 s in ms
        print(f"  K2182 Connected: {k2182_idn}")

        self.lakeshore, ls_idn = open_visa_checked(
            self.rm, ls_visa, validate_ls350_idn, 10000)
        print(f"  Lakeshore Connected: {ls_idn}")

    def configure_instruments(self, current_ma, compliance_v,
                              terminals=TERMINAL_REAR):
        # Lakeshore setup
        # No *RST: it would reset all four outputs of a live controller. Heater
        # and ramp off by name, then this module's own settings.
        self.lakeshore.write('*CLS')
        self.lakeshore.write('RANGE 1,0')
        self.lakeshore.write('RAMP 1,0,0')
        self.lakeshore.write('MOUT 1,0')
        # Preserve hardware heater setup (do not blindly overwrite HTRSET).
        try:
            self.lakeshore_htrset = self.lakeshore.query('HTRSET? 1').strip()
            print(f"  Lakeshore HTRSET? 1 (preserved): {self.lakeshore_htrset}")
        except Exception as exc:
            self.lakeshore_htrset = ""
            print(f"  WARN: Could not query HTRSET? 1: {exc}")
        self.lakeshore.write('OUTMODE 1,1,1,0')  # closed-loop PID on input A

        # Keithley 2400/2182 setup (K2400 sources I; K2182 measures V)
        validate_k2400_source(float(current_ma) * 1e-3, compliance_v,
                              getattr(self, 'k2400_idn', ''))
        self.k2400.reset()
        term_key = str(terminals).strip().lower()
        if term_key == "rear":
            self.k2400.use_rear_terminals()
        elif term_key == "front":
            self.k2400.use_front_terminals()
        else:
            raise ValueError(
                f"Unknown terminal selection '{terminals}'. Use 'Rear' or 'Front'.")
        self.k2400.apply_current()
        # The 2182 reads the sample. The 2400 also measures, at 0.1 PLC, only
        # so that :SENS:VOLT:PROT:TRIP? describes a fresh source-measure cycle.
        self.k2400.measure_voltage(nplc=0.1)
        current_a = float(current_ma) * 1e-3
        rng = abs(current_a)
        self.k2400.source_current_range = rng if rng > 0 else 1e-6
        set_k2400_compliance(self.k2400, compliance_v)
        self.k2400.source_current = current_a
        for msg in check_k2400_errors(self.k2400):
            print(f"  K2400 :SYST:ERR? before output on: {msg}")
        self.last_compliance_tripped = False
        self.k2400.enable_source()
        # Keithley 2182/2182A setup (polled :READ?, no SRQ / bus trigger)
        self.k2182.timeout = 30000  # 30 s (PyVISA takes milliseconds)
        self.k2182.write("*RST")
        try:
            self.k2182.query("*OPC?")  # Manual p. 12-12: wait for *RST completion
        except Exception:
            if hasattr(self.k2182, "clear"):
                try:
                    self.k2182.clear()
                except Exception:
                    pass
            time.sleep(1.0)
        self.k2182.write("*CLS")
        self.k2182.write(":INIT:CONT OFF; :ABOR")
        self.k2182.write(":SENS:FUNC 'VOLT:DC'")
        self.k2182.write(":SENS:CHAN 1")
        self.k2182.write(":SENS:VOLT:CHAN1:RANG:AUTO ON")
        self.k2182.write(":FORM:ELEM READ")
        self.k2182.write(":TRIG:SOUR IMM")
        self.k2182.write(":TRIG:COUN 1")
        self.k2182.write(":TRIG:DEL 0.1")
        self.k2182.write(":SAMP:COUN 2")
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
        self.k2182.write(":SENS:VOLT:CHAN1:DFIL:TCON REP")
        self.k2182.write(":SENS:VOLT:CHAN1:DFIL:WIND 0")
        for _ in range(10):
            try:
                _err = str(self.k2182.query(":SYST:ERR?")).strip()
            except Exception:
                break
            if not _err or _err.startswith("0") or "no error" in _err.lower():
                break
            print(f"  WARN: K2182 :SYST:ERR? after setup: {_err}")

    def get_temperature(self):
        if not self.lakeshore:
            return 0.0
        return float(self.lakeshore.query('KRDG? A').strip())

    def get_reading_status(self):
        """RDGST? A -> bit-weighted status (0 = good)."""
        return int(float(self.lakeshore.query('RDGST? A').strip()))

    def set_heater_range(self, output, heater_range):
        range_map = {'off': 0, 'low': 2, 'medium': 4, 'high': 5}
        range_code = range_map.get(heater_range.lower())
        if range_code is None:
            raise ValueError("Invalid heater range.")
        self.lakeshore.write(f'RANGE {output},{range_code}')

    def set_setpoint(self, output, temperature_k):
        self.lakeshore.write(f'RAMP {output},0,0')
        self.lakeshore.write(f'SETP {output},{temperature_k}')

    def start_ramp(self, end_temp, rate_k_min, current_temperature=None):
        """Ramp Output 1 from the present temperature to end_temp.

        Order: RAMP off, SETP = T now, RAMP on, SETP = target, heater on. With
        the ramp still off a SETP takes effect at once, so writing the target
        first would drive the sample to it at full power. Only the magnitude
        of the rate is sent (0.001-100 K/min); the target sets the direction.
        """
        rate = abs(float(rate_k_min))
        if not 0.001 <= rate <= 100:
            raise ValueError(
                f"Ramp rate must be 0.001-100 K/min on a Model 350, got {rate_k_min}")
        t_now = float(self.get_temperature() if current_temperature is None
                      else current_temperature)
        if not 0 < t_now < 1000:
            raise RuntimeError(f"Cannot start the ramp from a reading of {t_now} K.")
        self.lakeshore.write('RAMP 1,0,0')
        self.lakeshore.write(f'SETP 1,{t_now:.3f}')
        time.sleep(0.15)
        self.lakeshore.write(f'RAMP 1,1,{rate:g}')
        self.lakeshore.write(f'SETP 1,{end_temp}')
        self.lakeshore.write('RANGE 1,5')  # Heater High for ramp

    def _check_compliance_tripped(self):
        """Query K2400 voltage compliance trip bit (:SENS:VOLT:PROT:TRIP?).

        Nothing else triggers the 2400 here (the 2182 reads the sample) and
        an idle 2400 "cannot perform any measurements" (manual, Trigger model),
        so one 0.1 PLC :READ? is taken first.
        """
        if self.k2400 is None or not hasattr(self.k2400, "ask"):
            return False
        try:
            self.k2400.voltage
            return str(self.k2400.ask(":SENS:VOLT:PROT:TRIP?")).strip().startswith("1")
        except Exception:
            drop_k2400_reply(self.k2400)
            return False

    def read_k2182(self):
        """Polled :READ? (mean of 2 samples, no SRQ); K2182ReadError if it fails."""
        if self.split is not None:    # the reading the window has waited for
            try:
                return self.split.take()
            except SplitReadError as exc:
                raise K2182ReadError(f"K2182/2182A reading failed: {exc}") from exc
        try:
            # Clear the buffer, then one :READ?. Keithley 2182/2182A User's Manual,
            # 2182A-900-01 Rev. B (May 2017), p. 13-3/13-4: :READ? = :ABORt, :INITiate,
            # :FETCh?, and with a sample count above 1 it fails (-225) while old readings
            # are still in the buffer. Example program: p. E-7.
            # The service-request wait used before gave up after 10 ms and ended the
            # run on the first point (lab log, 21 Dec 2026). Do not bring it back.
            self.k2182.write(":TRAC:CLE")
            voltages = self.k2182.query_ascii_values(":READ?")
        except Exception as exc:
            # 2 s per step: on a dead bus each one would otherwise wait out the
            # 15 s read timeout before the 2400 output goes off.
            err_detail = ""
            prev_timeout = getattr(self.k2182, "timeout", None)
            try:
                try:
                    self.k2182.timeout = 2000
                except Exception:
                    pass
                if hasattr(self.k2182, "clear"):
                    try:
                        self.k2182.clear()
                    except Exception:
                        try:
                            self.k2182.timeout = 1000
                        except Exception:
                            pass
                abor_ok = False
                try:
                    self.k2182.write(":ABOR")
                    abor_ok = True
                except Exception:
                    pass
                if abor_ok:
                    try:
                        err_detail = f" (K2182 :SYST:ERR?: {self.k2182.query(':SYST:ERR?').strip()})"
                    except Exception:
                        pass
            finally:
                if prev_timeout is not None:
                    try:
                        self.k2182.timeout = prev_timeout
                    except Exception:
                        pass
            raise K2182ReadError(f"K2182/2182A :READ? failed: {exc}{err_detail}") from exc
        if not voltages or any((not math.isfinite(v) or abs(v) >= 9.9e37) for v in voltages):
            return float('nan')
        return sum(voltages) / len(voltages)

    def get_measurement(self, voltage=None):
        # A voltage given by the caller (NaN after a missed 2182 read) is used
        # as it is, so that temperature and status are still read.
        if voltage is None:
            voltage = finished_voltage(self.split, self.meter, self.read_k2182)

        # Lakeshore temperature reading
        temperature = float(self.lakeshore.query('KRDG? A').strip())
        self.last_reading_status = self.get_reading_status()
        self.last_compliance_tripped = self._check_compliance_tripped()
        return temperature, voltage

    def _heater_off(self):
        """RANGE 1,0 first, read back, one retry after a device clear; then the
        ramp off on its own. Returns '' or what is wrong; never raises."""
        problem = ""
        for attempt in range(2):
            if attempt:
                try:
                    self.lakeshore.clear()
                except Exception:
                    pass
            try:
                self.lakeshore.write("RANGE 1,0")
                back = int(float(self.lakeshore.query("RANGE? 1").strip()))
                problem = f"RANGE? 1 reads {back} after RANGE 1,0" if back else ""
            except Exception as exc:
                problem = f"RANGE 1,0 failed: {exc}"
            if not problem:
                break
        try:
            self.lakeshore.write("RAMP 1,0,0")
        except Exception:
            pass
        return problem

    def _source_off(self):
        """Ramp to 0, output off, read back (SOURCE-OFF-1, 25 Dec 2026).
        Returns '' or why the 2400 is not known to be off; never raises."""
        k, problem = self.k2400, ""
        for attempt in range(2):
            try:
                if attempt:               # drop a late reply, then once more
                    k.adapter.connection.clear()
                    time.sleep(0.2)
                k.shutdown()
                # Asked only here: shutdown() got its own answers, so this one
                # is not an old "0" that came late.
                problem = output_off_problem(k.ask)
            except BaseException as exc:  # a Ctrl+C too: the output must go off
                problem = str(exc) or type(exc).__name__
                try:
                    k.write("OUTPUT OFF")     # at once, without the ramp
                except BaseException:
                    pass
            if not problem:
                break
        return problem

    def shutdown(self):
        end_link(self.lakeshore)
        self.last_compliance_tripped = False
        self.split = None
        if self.k2400:                # stays if a Ctrl+C ends this early
            self.source_problem = "switching off was not finished"
        # The heater goes off first; no other step can delay or skip it.
        self.heater_problem = ""
        if self.lakeshore:
            self.heater_problem = self._heater_off()
            if self.heater_problem:
                print(f"  HEATER STATE UNKNOWN - CHECK LS350: {self.heater_problem}")
        if self.k2400:
            self.source_problem = self._source_off()
        if self.k2182:
            try:
                self.k2182.timeout = 2000      # a dead bus must not hold up the rest
            except Exception:
                pass
            try:
                quiet_2182(self.k2182)
                self.k2182.write("*rst")
            except Exception:
                pass
            finally:
                try:
                    self.k2182.close()
                except Exception:
                    pass
                self.k2182 = None
        if self.lakeshore:
            try:
                self.lakeshore.close()
            except Exception:
                pass
        print("  Instruments shut down and disconnected.")


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------
class VT_GUI_Active(SplitReadLoop):
    PROGRAM_VERSION = "2.3"
    MAX_K2182_MISSES = 3          # consecutive missed 2182 reads that end the run
    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_INPUT_BG = '#F4EFEA'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#BA6B5E'
    CLR_ACCENT_BLUE = '#BA6B5E'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_GRAPH_BG = '#F4EFEA'
    FONT_BASE = ('Segoe UI', 11)
    FONT_TITLE = ('Segoe UI', 13, 'bold')
    FONT_CONSOLE = ('Consolas', 10)

    LEFT_PANEL_WIDTH = 480  # default sash position so the left panel starts fully visible

    def __init__(self, root):
        self.root = root
        self.root.title(
            f"K2400/2182 & L350: R-T Sweep (T-Control) v{self.PROGRAM_VERSION}")
        self.root.geometry("1650x950")
        self.root.minsize(1400, 800)
        self.root.configure(bg=self.CLR_BG_DARK)
        self.experiment_state = 'idle'
        self.logo_image = None
        self.backend = VT_Backend()
        self.data_storage = {'temperature': [], 'voltage': []}
        # Plot updates are decoupled from data acquisition: data callbacks
        # only set this flag; _refresh_plot redraws on a fixed cadence.
        self._plot_dirty = False
        self._loop_after_id = None
        self._plot_after_id = None
        self._stab_cutoff_armed = False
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
        mpl.rcParams.update({'font.family': 'Segoe UI', 'font.size': 11,
                             'axes.titlesize': 15, 'axes.labelsize': 13})

    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        font_title_main = ('Segoe UI', self.FONT_BASE[1] + 4, 'bold')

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
            command=lambda: launch_visa_scanner(needed=('Keithley 2400', 'Keithley 2182', 'Lakeshore 350'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        ttk.Label(
            header,
            text="K2400/2182 & L350: R-T Sweep (T-Control)",
            style='Header.TLabel',
            font=font_title_main,
            foreground=self.CLR_ACCENT_GOLD).pack(
            side='left',
            padx=20,
            pady=10)
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        # FIX: pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(self.main_pane)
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
        left_panel = ttk.Frame(canvas, padding=10)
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
        logo_canvas = Canvas(frame, width=LOGO_SIZE, height=LOGO_SIZE,
                             bg=self.CLR_FRAME_BG, highlightthickness=0)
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

        institute_font = ('Segoe UI', self.FONT_BASE[1] + 1, 'bold')
        ttk.Label(frame, text="UGC-DAE Consortium for Scientific Research",
                  font=institute_font, background=self.CLR_FRAME_BG).grid(
                      row=0, column=1, padx=10, pady=(15, 0), sticky='sw')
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
        details_text = ("Program Name: R vs. T (T-Control) - [range 5]\n"
                        "Instruments: K2400, K2182, L350\n"
                        "Measurement Range: 10⁻⁶ Ω to 10⁹ Ω")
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
        self.ax_main.set_yscale('log')
        self.ax_main.set_title("Waiting for experiment...", fontweight='bold')
        self.ax_main.set_xlabel("Temperature (K)")
        self.ax_main.set_ylabel("Voltage (V)")
        self.ax_main.grid(True, linestyle='--', alpha=0.6)
        self.figure.tight_layout()
        self.canvas = FigureCanvasTkAgg(self.figure, container)
        self.canvas.get_tk_widget().pack(fill='both', expand=True, padx=5, pady=5)
        return panel

    def _create_params_panel(self, parent, grid_row):
        container = ttk.Frame(parent)
        container.grid(row=grid_row, column=0, sticky='new', pady=5)
        # Sections stack vertically (like the k6517b/keysight panels) so the
        # left panel stays narrow and the graph keeps the space.
        container.grid_columnconfigure(0, weight=1)
        self.entries = {}
        temp_frame = ttk.LabelFrame(container, text='Temperature')
        temp_frame.grid(row=0, column=0, sticky='nsew')
        temp_frame.grid_columnconfigure(1, weight=1)
        self._create_entry(temp_frame, "Start Temp (K)", "300", 0)
        self._create_entry(temp_frame, "End Temp (K)", "310", 1)
        self._create_entry(temp_frame, "Ramp Rate (K/min)", "2", 2)
        self._create_entry(temp_frame, "Safety Cutoff (K)", "320", 3)
        self.ls_cb = self._create_combobox(temp_frame, "Lakeshore VISA", 4)

        iv_frame = ttk.LabelFrame(container, text='Measurement Settings')
        iv_frame.grid(row=1, column=0, sticky='nsew', pady=(5, 0))
        iv_frame.grid_columnconfigure(1, weight=1)
        self._create_entry(iv_frame, "Source Current (mA)", "1", 0)
        self._create_entry(iv_frame, "Compliance (V)", "10", 1)
        self._create_entry(iv_frame, "Logging Delay (s)", "1", 2)
        self.k2400_cb = self._create_combobox(
            iv_frame, "Keithley 2400 VISA", 3)
        self.k2182_cb = self._create_combobox(
            iv_frame, "Keithley 2182 VISA", 4)

        ttk.Label(iv_frame, text="K2400 Terminals:").grid(
            row=5, column=0, sticky='w', padx=10, pady=3)
        self.terminals_var = tk.StringVar(master=self.root, value=TERMINAL_REAR)
        self.terminals_cb = ttk.Combobox(
            iv_frame, textvariable=self.terminals_var, font=self.FONT_BASE,
            values=list(TERMINAL_OPTIONS), state='readonly', style='TCombobox')
        self.terminals_cb.grid(
            row=5, column=1, sticky='ew', padx=10, pady=3, columnspan=3)
        self.terminals_cb.set(TERMINAL_REAR)

    def _create_control_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Experiment Control')
        frame.grid(row=grid_row, column=0, sticky='new', pady=5)
        frame.grid_columnconfigure(0, weight=1)
        self._create_entry(frame, "Sample Name", "Sample_VT_Active", 0)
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

    def _beep(self):
        try:
            self.root.bell()
        except Exception:
            pass

    def _cancel_timers(self):
        for attr in ('_loop_after_id', '_plot_after_id'):
            aid = getattr(self, attr, None)
            if aid is not None:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def start_experiment(self):
        self._compliance_active = False
        self._k2182_misses = 0
        self._stab_cutoff_armed = False
        self._cancel_timers()
        try:
            self.params = self._validate_and_get_params()
            self.log("Connecting to instruments...")
            self.backend.connect(
                self.params['k2400_visa'],
                self.params['k2182_visa'],
                self.params['ls_visa'])
            terminals = self.params.get('terminals', TERMINAL_REAR)
            self.backend.configure_instruments(
                self.params['current_ma'], self.params['compliance_v'],
                terminals=terminals)
            htrset = getattr(self.backend, 'lakeshore_htrset', '')
            if htrset:
                self.log(f"Lakeshore HTRSET? 1 (preserved): {htrset}")
            self.log(
                f"All instruments connected and configured "
                f"(K2400: {terminals} terminals).")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"{self.params['name']}_{ts}_VT_Active.csv"
            self.data_filepath = os.path.join(
                self.params['save_path'], filename)
            with open(self.data_filepath, 'w', newline='') as f:
                f.write(
                    f"# Instrument: Keithley 2400 at {self.params['k2400_visa']} "
                    f"(source I, {terminals.lower()} terminals), "
                    f"Keithley 2182 at {self.params['k2182_visa']}\n")
                f.write(
                    f"# Source current: {self.params['current_ma'] * 1e-3:.6e} A, "
                    f"compliance: {self.params['compliance_v']:g} V "
                    "(Compliance column: 1 = K2400 voltage compliance reached)\n")
                writer = csv.writer(f)
                writer.writerow(
                    ["Temperature (K)", "Voltage (V)", "Resistance (Ohm)",
                     "Elapsed Time (s)", "Source Current (A)", "Compliance",
                     "LS350 Reading Status"])

            self.set_ui_state(running=True)
            self.experiment_state = 'stabilizing'
            self._stab_cutoff_armed = False
            for key in self.data_storage:
                self.data_storage[key].clear()
            self.line_main.set_data([], [])
            self.ax_main.set_title(f"R-T Curve: {self.params['name']}")
            self.ax_main.set_yscale('log')
            self._plot_dirty = False
            self.canvas.draw_idle()

            self.log(
                f"Starting stabilization at {self.params['start_temp']} K...")
            self._arm_link()
            self._loop_after_id = self.root.after(100, self._experiment_loop)
            self._plot_after_id = self.root.after(250, self._refresh_plot)
        except Exception as e:
            self.log(f"ERROR: {traceback.format_exc()}")
            self.backend.shutdown()   # before the dialog, which blocks
            self._source_warning()
            messagebox.showerror("Start Failed", f"{e}")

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

    def _source_warning(self):
        """After a shutdown: log it if the K2400 is not known to be off. Returns
        the text for the plot title ('' if it is off). No dialog: the run may
        have been unattended."""
        problem = getattr(self.backend, 'source_problem', '')
        if not (problem and isinstance(problem, str)):
            return ""
        text = "K2400 OUTPUT NOT CONFIRMED OFF - CHECK ITS FRONT PANEL"
        self.log(f"CRITICAL: {text} ({problem})")
        return text

    def stop_experiment(self, reason=""):
        if self.experiment_state == 'idle':
            return
        self.log(
            f"Stopping... {reason}" if reason else "Stopping by user request.")
        self.experiment_state = 'idle'
        self._cancel_timers()
        self.backend.shutdown()
        source_on = self._source_warning()
        problem = getattr(self.backend, 'heater_problem', '')
        if problem and isinstance(problem, str):
            self.log(f"CRITICAL: HEATER STATE UNKNOWN - CHECK LS350 ({problem})")
        self.set_ui_state(running=False)
        self._rescue_pending_rows()
        # Final flush: state is already 'idle', so this won't reschedule.
        self._refresh_plot()
        self.ax_main.set_title(
            f"Experiment stopped. {reason}" if reason else "Experiment stopped.")
        if source_on:
            self.ax_main.set_title(source_on)
        self.canvas.draw_idle()
        if reason:
            # Unattended-safe: no modal dialog after a run. Console + title + beep.
            self.log(f"Experiment finished: {reason}"
                     + ("" if problem else " Heater is OFF."))
            self._beep()

    def _check_stab_cutoff(self, t_now, rate, cutoff):
        if cutoff is not None and math.isfinite(t_now):
            safe_side = (rate > 0 and t_now < cutoff) or (rate < 0 and t_now > cutoff)
            crossed = (rate > 0 and t_now >= cutoff) or (rate < 0 and t_now <= cutoff)
            if safe_side:
                self._stab_cutoff_armed = True
            elif getattr(self, '_stab_cutoff_armed', False) and crossed:
                self.stop_experiment(f"Safety cutoff reached during stabilization at {t_now:.2f} K.")
                return True
        return False

    def _arm_link(self):
        """LINK-RETRY-1: from here on a lost link is waited for until Stop."""
        b = self.backend

        def source_check():
            if not drop_k2400_reply(b.k2400):     # a late answer is not this one
                raise LinkDown("K2400: no device clear got through")
            source_is_on(b.k2400.ask, "K2400")
        b.meter = MeterRetry("K2182/2182A", self.log, check=source_check)
        if getattr(b, 'lakeshore', None) is not None:
            b.lakeshore = RetryLink(b.lakeshore, "Lake Shore 350", self.log)
            b.lakeshore.start(lambda: self.experiment_state == 'idle', wait=False,
                              on_back=b.meter.recheck, address=self.params.get('ls_visa', ''))

    def _link_lost(self, error, resume):
        """The controller is silent: try later, then go on with resume()."""
        def keep(after_id):
            self._loop_after_id = after_id
        self._drop_reading()
        self.backend.lakeshore.try_later(error, self.root.after, resume, keep)

    def _stabilization_loop(self):
        if self.experiment_state != 'stabilizing':
            return
        try:
            t_now = self.backend.get_temperature()
            rd = describe_reading_status(self.backend.get_reading_status())
            st, rate = self.params['start_temp'], self.params.get('rate', 0.0)
            if rd:
                self.log(f"RDGST A: {rd} ({t_now:.4f} K ignored)")
                # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                # it does not make sense for our setups. A sensor or controller can give bad
                # readings for a while and then recover, and a stop throws away a good run.
                # Bad readings are only logged and flagged. While they last the software
                # cutoff cannot see the temperature, so check the heater if this is logged.
                self._loop_after_id = self.root.after(2000, self._stabilization_loop)
                return
            if self._check_stab_cutoff(t_now, rate, self.params.get('cutoff')):
                return
            if abs(t_now - st) < 5.0:
                if rate < 0 and t_now >= st:
                    self.backend.set_heater_range(1, 'off')
                self.log(f"Stabilized at {t_now:.4f} K. Waiting 5s...")
                self.experiment_state = 'ramping_setup'
                self._loop_after_id = self.root.after(5000, self._experiment_loop)
            elif t_now < st:
                self.log(f"Heating... {t_now:.4f} K < {st} K")
                self.backend.set_setpoint(1, st)
                self.backend.set_heater_range(1, 'high')
                self._loop_after_id = self.root.after(2000, self._stabilization_loop)
            else:
                self.log(f"Cooling... {t_now:.4f} K > {st} K")
                self.backend.set_heater_range(1, 'off')
                self._loop_after_id = self.root.after(2000, self._stabilization_loop)
        except LinkDown as e:
            self._link_lost(e, self._stabilization_loop)
        except Exception as e:
            self.log(f"ERROR during stabilization: {e}")
            self.stop_experiment("Stabilization Error")

    def _measure(self, *args):
        """get_measurement(); a missed 2182 read gives NaN volts, and only the
        third one in a row is an error (as in the 6221 + 2182 modules)."""
        try:
            result = self.backend.get_measurement(*args)
            self._k2182_misses = 0
            return result
        except K2182ReadError as miss:
            self._k2182_misses = getattr(self, '_k2182_misses', 0) + 1
            self.log(f"WARN: K2182 read miss {self._k2182_misses}/{self.MAX_K2182_MISSES}: {miss}")
            if self._k2182_misses >= self.MAX_K2182_MISSES:
                raise
        return self.backend.get_measurement(*args, voltage=float('nan'))

    CUTOFF_EVERY_S = 1.0

    def _cutoff_while_reading(self):
        """The temperature cutoff, once a second while the 2182 is busy.
        True if it ended the run."""
        split = getattr(self.backend, "split", None)
        now = time.monotonic()
        if (not isinstance(split, SplitRead) or not split.pending
                or now - self._cutoff_checked < self.CUTOFF_EVERY_S):
            return False
        self._cutoff_checked = now
        status, temp = self.backend.get_reading_status(), self.backend.get_temperature()
        if status or not math.isfinite(temp):
            return False
        rate, cutoff = self.params["rate"], self.params["cutoff"]
        if (rate > 0 and temp >= cutoff) or (rate < 0 and temp <= cutoff):
            self.stop_experiment(f"Safety cutoff reached at {temp:.2f} K.")
            return True
        return False

    def _experiment_loop(self):
        if self.experiment_state == 'idle':
            return
        try:
            if self.experiment_state == 'stabilizing':
                self._stabilization_loop()
                return

            elif self.experiment_state == 'ramping_setup':
                temp_now = self.backend.get_temperature()
                rd_text = describe_reading_status(self.backend.get_reading_status())
                if rd_text:
                    self.log(f"RDGST A: {rd_text}; ramp start postponed.")
                    # No stop on repeated bad readings here either: see the note above.
                    self._loop_after_id = self.root.after(
                        2000, self._experiment_loop)
                    return
                self.backend.start_ramp(
                    self.params['end_temp'], self.params['rate'], temp_now)
                self.log(f"Setpoint pinned to {temp_now:.3f} K; ramp started towards "
                         f"{self.params['end_temp']} K at {abs(self.params['rate'])} K/min.")
                self.experiment_state = 'ramping'
                self.start_time = time.time()
                self._loop_after_id = self.root.after(100, self._experiment_loop)
                return

            elif self.experiment_state == 'ramping':
                if (self._cutoff_while_reading()
                        or self._reading_2182(self._experiment_loop)):
                    return
                temp, voltage = self._measure()
                rd_status = getattr(self.backend, 'last_reading_status', 0)
                rd_text = describe_reading_status(rd_status)
                tripped = bool(getattr(self.backend, 'last_compliance_tripped', False))
                if tripped and not getattr(self, '_compliance_active', False):
                    self.log(
                        "WARNING: Keithley 2400 voltage compliance tripped! "
                        "Check terminals (Rear/Front), sensing wires, or compliance limit.")
                elif not tripped and getattr(self, '_compliance_active', False):
                    self.log("Keithley 2400 voltage compliance cleared.")
                self._compliance_active = tripped
                elapsed = time.time() - self.start_time
                resistance = voltage / \
                    (self.params['current_ma'] * 1e-3) if self.params['current_ma'] != 0 else float('inf')
                self.log(f"T: {temp:.3f} K | R: {resistance:.4e} Ω"
                         + (f" | RDGST A: {rd_text}" if rd_text else ""))

                self.data_storage['temperature'].append(temp)
                self.data_storage['voltage'].append(voltage)
                self._write_row([f"{temp:.4f}", f"{voltage:.6e}", f"{resistance:.6e}",
                                 f"{elapsed:.2f}", f"{self.params['current_ma'] * 1e-3:.6e}",
                                 "1" if tripped else "0", rd_status])

                self._plot_dirty = True

                # Check end conditions (only on a valid reading)
                # No stop on repeated bad readings here either: see the note above.
                if rd_text:
                    self._loop_after_id = self.root.after(
                        int(self.params['delay_s'] * 1000), self._experiment_loop)
                elif (self.params['rate'] > 0 and temp >= self.params['cutoff']) or \
                     (self.params['rate'] < 0 and temp <= self.params['cutoff']):
                    self.stop_experiment(
                        f"Safety cutoff reached at {temp:.2f} K.")
                elif (self.params['rate'] > 0 and temp >= self.params['end_temp']) or \
                     (self.params['rate'] < 0 and temp <= self.params['end_temp']):
                    self.stop_experiment("End temperature reached.")
                else:
                    self._loop_after_id = self.root.after(
                        int(self.params['delay_s'] * 1000), self._experiment_loop)

        except LinkDown as e:
            self._link_lost(e, self._experiment_loop)
        except Exception as e:
            self.log(f"CRITICAL ERROR: {traceback.format_exc()}")
            # Outputs off first: a dialog blocks until someone answers it.
            self.stop_experiment("Runtime Error")
            messagebox.showerror("Runtime Error", f"{e}")

    def _refresh_plot(self):
        """Redraws the plot at a fixed cadence, independent of data rate.

        A normal (non-blitted) draw is used so that the axes — ticks,
        limits, gridlines and scale — always stay in sync with the data.
        """
        if self._plot_dirty:
            self._plot_dirty = False

            temps = self.data_storage['temperature']
            volts = self.data_storage['voltage']

            self.line_main.set_data(temps, volts)

            # Recompute and apply limits.
            self._autoscale_axis(self.ax_main, x=temps, y=volts, log_y=True)

            # Full redraw keeps ticks/labels/gridlines correct and is
            # resize-proof. draw_idle() coalesces redraws efficiently.
            self.canvas.draw_idle()

        if self.experiment_state != 'idle':
            self._plot_after_id = self.root.after(250, self._refresh_plot)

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

    def _validate_and_get_params(self):
        try:
            terminals = self.terminals_var.get()
            params = {
                'name': self.entries["Sample Name"].get().strip(),
                'save_path': self.entries["Save Location"].get().strip(),
                'start_temp': float(self.entries["Start Temp (K)"].get()),
                'end_temp': float(self.entries["End Temp (K)"].get()),
                'rate': float(self.entries["Ramp Rate (K/min)"].get()),
                'cutoff': float(self.entries["Safety Cutoff (K)"].get()),
                'ls_visa': self.ls_cb.get(),
                'current_ma': float(self.entries["Source Current (mA)"].get()),
                'compliance_v': float(self.entries["Compliance (V)"].get()),
                'delay_s': float(self.entries["Logging Delay (s)"].get()),
                'k2400_visa': self.k2400_cb.get(),
                'k2182_visa': self.k2182_cb.get(),
                'terminals': terminals
            }
            for _k in ('start_temp', 'end_temp', 'rate', 'cutoff',
                       'current_ma', 'compliance_v', 'delay_s'):
                if not math.isfinite(params[_k]):
                    raise ValueError(f"{_k} must be a finite number.")
            if not all([params['name'], params['save_path'], params['ls_visa'],
                        params['k2400_visa'], params['k2182_visa']]):
                raise ValueError("A required field is empty.")
            if terminals not in TERMINAL_OPTIONS:
                raise ValueError("Select Rear or Front terminals.")
            if params['current_ma'] == 0 or abs(params['current_ma'] * 1e-3) > K2400_MAX_CURRENT_A:
                raise ValueError(
                    f"Source Current must be non-zero and within +/-"
                    f"{K2400_MAX_CURRENT_A:g} A.")
            validate_k2400_source(params['current_ma'] * 1e-3, params['compliance_v'])
            if params['delay_s'] <= 0:
                raise ValueError("Logging Delay (s) must be greater than 0.")
            if params['rate'] == 0:
                raise ValueError(
                    "Ramp Rate cannot be zero for an active sweep.")
            if not 0.001 <= abs(params['rate']) <= 100:
                raise ValueError(
                    "Ramp rate magnitude must be 0.001-100 K/min on a Model 350 "
                    "(negative = cooling sweep).")
            if params['rate'] > 0 and not (
                    params['start_temp'] < params['end_temp'] < params['cutoff']):
                raise ValueError(
                    "For heating, temperatures must be in order: start < end < cutoff.")
            if params['rate'] < 0 and not (
                    params['start_temp'] > params['end_temp'] > params['cutoff']):
                raise ValueError(
                    "For cooling, temperatures must be in order: start > end > cutoff.")
            return params
        except Exception as e:
            raise ValueError(f"Invalid parameter input: {e}")

    def set_ui_state(self, running: bool):
        state = 'disabled' if running else 'normal'
        self.start_button.config(state=state)
        for w in self.entries.values():
            w.config(state=state)
        cb_state = 'disabled' if running else 'readonly'
        for cb in (self.ls_cb, self.k2400_cb, self.k2182_cb,
                   getattr(self, 'terminals_cb', None)):
            if cb is not None:
                cb.config(state=cb_state)
        self.stop_button.config(state='normal' if running else 'disabled')

    def _scan_for_visa(self):
        if self.backend.rm is None:
            self.log("ERROR: PyVISA library missing.")
            return
        self.log("Scanning for VISA instruments...")
        try:
            resources = self.backend.rm.list_resources()
        except Exception as e:
            self.log(f"VISA scan error: {e}")
            return
        if resources:
            self.log(f"Found: {resources}")
            self.ls_cb['values'] = resources
            self.k2400_cb['values'] = resources
            self.k2182_cb['values'] = resources
            for r in resources:
                if _is_gpib_address(r, "::12::"):
                    self.ls_cb.set(r)
                if '2400' in r or _is_gpib_address(r, "::24::"):
                    self.k2400_cb.set(r)
                if '2182' in r or _is_gpib_address(r, "::7::"):
                    self.k2182_cb.set(r)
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
            btn = ttk.Button(parent, text="Browse...", style='Browse.TButton',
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
        if self.experiment_state != 'idle':
            if not messagebox.askyesno(
                    "Exit", "Experiment is running. Stop and exit?"):
                return
            self.stop_experiment("Application closed by user.")
        problem = getattr(self.backend, 'heater_problem', '')
        if problem and isinstance(problem, str):
            messagebox.showwarning(
                "HEATER STATE UNKNOWN",
                f"Could not confirm Lake Shore heater OFF:\n\n{problem}\n\n"
                "Check the Lake Shore 350 front panel before leaving.")
        problem = getattr(self.backend, 'source_problem', '')
        if problem and isinstance(problem, str):
            messagebox.showwarning(
                "K2400 OUTPUT NOT CONFIRMED OFF",
                f"Could not confirm that the K2400 output is off:\n\n{problem}\n\n"
                "Check its front panel before you touch the sample or leave.")
        self._cancel_timers()
        self.root.destroy()


if __name__ == '__main__':
    if not PYMEASURE_AVAILABLE:
        messagebox.showerror(
            "Dependency Error",
            "Pymeasure or PyVISA is not installed. Please run 'pip install pymeasure'.")
    else:
        root = tk.Tk()
        app = VT_GUI_Active(root)
        root.mainloop()