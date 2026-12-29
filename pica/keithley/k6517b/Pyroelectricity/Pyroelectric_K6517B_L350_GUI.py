"""
Module: Pyroelectric_K6517B_L350_GUI.py
Purpose: GUI module for Pyroelectric K6517B L350 GUI.
Legacy tag: v4 (old file-series number; current version is PROGRAM_VERSION)
"""

# ---------------------------------------------------------------------------
# WIRING (Keithley 6517B, sample directly across the ammeter):
#   Sample +   ->  INPUT LO (I-), NOT V SOURCE HI (V+)
#   Sample -   ->  INPUT HI (I+, centre of the triax)
# The voltage source is not used here. In standby a relay disconnects V+
# (reference manual p. 3-12), so a sample left on V+ has an open circuit.
# After poling with Sample + on V+, the current released on heating has the
# opposite sign to the poling current.
# Before moving Sample + after poling: power off, discharge the sample outside
# the meter (rated resistor), then short it and keep it shorted until it is
# connected. INPUT limit: 250 V peak.
# ---------------------------------------------------------------------------

# AUDIT-FIX-2026-12-22: VISA thread lock + worker join, fresh data_queue per run,
# None/overflow current guards, HV source OFF before ZCH OFF, verified LS350
# OUTMODE/RAMP pinning/RDGST?/HTRST?/shutdown, and startup-error cleanup.

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, Entry, filedialog, messagebox, scrolledtext, Canvas
import re
import math
import os
import time
import traceback
from datetime import datetime
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib as mpl
import threading
import queue
import matplotlib.pyplot as plt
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
    PYVISA_AVAILABLE = True
except ImportError:
    PYVISA_AVAILABLE = False

import runpy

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
    script_dir = os.path.dirname(os.path.abspath(__file__))
    plotter_path = os.path.join(
        script_dir,
        "..", "..", "..", "utils", "PlotterUtil_GUI.py")

    if not os.path.exists(plotter_path):
        messagebox.showerror(
            "File Not Found",
            f"Plotter utility not found at expected path:\n{plotter_path}")
        return
    Process(target=run_script_process, args=(plotter_path,)).start()


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    scanner_path = os.path.join(
        script_dir,
        "..", "..", "..", "utils", "GPIB_Instrument_Scanner_GUI.py")

    if not os.path.exists(scanner_path):
        messagebox.showerror(
            "File Not Found",
            f"GPIB Scanner not found at expected path:\n{scanner_path}")
        return
    Process(target=run_script_process, args=(scanner_path,)).start()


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


# A reading of 9.9e37 or more is the 6517B overflow code (manual p. 11-59).
K6517B_OVERFLOW = 9.9e37


def is_6517b_overflow(reply):
    """True for +9.9E37, which comes as a bare number without a unit (6517B
    reference manual, p. 11-59). +9.91E37 is zero check: not an overflow."""
    try:
        return 9.895e37 < abs(float(str(reply).split(",")[0])) < 9.905e37
    except ValueError:
        return False

# Lake Shore 350 RDGST? bit weights.
RDGST_BITS = (
    (1, "invalid reading"),
    (16, "temp underrange"),
    (32, "temp overrange"),
    (64, "units zero"),
    (128, "units overrange"),
)

LS350_HEATER_ERRORS = {
    0: "No error",
    1: "Heater open load",
    2: "Heater short",
}

# Abort and turn heater OFF after this many consecutive invalid temperature readings
# (RDGST? != 0 or None/NaN/Inf temperature).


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


# --- rows are kept while a file is locked (ROWS-KEPT-1, 23 Dec 2026) ----------
# Same text in every program that has it (tests/test_rows_kept.py).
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


class PyroelectricBackend:
    """
    Handles all backend instrument communication.
    Integrates advanced ramp control with pyroelectric current measurement.
    """

    meter = None      # MeterRetry during a run (LINK-RETRY-1)
    link_error = None

    def __init__(self):
        self.params = {}
        self.keithley = None
        self.lakeshore = None
        self._lock = threading.RLock()
        self._last_shutdown_errors = []
        self.last_reading_status = 0
        self.last_heater_status = (0, "No error")
        if PYVISA_AVAILABLE:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(
                    f"Could not initialize VISA resource manager. Error: {e}")
                self.rm = None
        else:
            self.rm = None

    def initialize_instruments(self, parameters):
        """Connects, resets, and performs initial configuration of
        instruments."""
        print("\n--- [Backend] Initializing Instruments ---")
        with self._lock:
            self._last_shutdown_errors = []
            self.params = parameters
            if not self.rm:
                raise ConnectionError("VISA Resource Manager is not available.")
            try:
                # --- Connect and Configure Lakeshore 350 ---
                print(
                    f"  Connecting to Lakeshore 350 via "
                    f"{self.params['lakeshore_visa']}...")
                self.lakeshore = self.rm.open_resource(
                    self.params['lakeshore_visa'])
                self.lakeshore.timeout = 15000
                ls_idn = self.lakeshore.query('*IDN?').strip()
                print(f"    Connected to: {ls_idn}")
                if "MODEL350" not in ls_idn.upper().replace(" ", ""):
                    # Not ours: close it without sending it RANGE or RAMP.
                    other, self.lakeshore = self.lakeshore, None
                    try:
                        other.close()
                    except Exception:
                        pass
                    raise ConnectionError(
                        f"Instrument at {self.params['lakeshore_visa']} answered "
                        f"{ls_idn!r}, not a Lake Shore Model 350. "
                        "Refusing to send LS350 commands.")

                # No *RST: it would reset all four outputs of a live controller. Heater
                # and ramp off by name, then this module's own settings.
                self.lakeshore.write('*CLS')
                self.lakeshore.write('RANGE 1,0')
                self.lakeshore.write('RAMP 1,0,0')
                self.lakeshore.write('MOUT 1,0')
                time.sleep(0.5)

                # HTRSET <output>,<resistance>,<max current>,
                # <max user current>,<display>
                # resistance=1 (25Ω), max_current=2 (1A)
                self.lakeshore.write('HTRSET 1,1,2,0,1')
                # Closed-loop PID on Input A (verified LS350 command).
                self.lakeshore.write('OUTMODE 1,1,1,0')
                print("  Lakeshore heater configured (25Ω, 1A max, OUTMODE 1,1,1,0).")

                # --- Connect and Configure Keithley 6517B ---
                print(
                    f"  Connecting to Keithley 6517B via "
                    f"{self.params['keithley_visa']}...")
                self.keithley = Keithley6517B(
                    self.params['keithley_visa'], **K6517B_LINE_END)
                time.sleep(1)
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
                print(f"    Connected to: {k_idn}")

                # High-voltage safety guard: zero and disable the 6517B HV
                # source BEFORE releasing Zero Check (e.g. after HV poling).
                self.keithley.write(":SOUR:VOLT:LEV 0")
                self.keithley.write(":OUTP OFF")
                time.sleep(0.2)

                # Configure for current measurement
                self.keithley.measure_current()

                # Enable autorange so a too-low fixed range does not also
                # trigger overflow.
                self.keithley.write("CURR:RANG:AUTO ON")
                time.sleep(0.5)

                # --- Perform zero correction (best practice, non-*RST safe) ---
                # 1. Disable prior zero correction and enable zero check so a
                #    fresh reference can be acquired even on Run 2+.
                self.keithley.write("SYST:ZCOR OFF")
                self.keithley.write("SYST:ZCH ON")
                time.sleep(0.5)
                self.keithley.write(":INIT")
                time.sleep(0.5)
                # 2. Acquire the zero-correction value.
                self.keithley.write("SYST:ZCOR:ACQ")
                time.sleep(0.5)
                # 3. Disable zero check so real current can be measured.
                self.keithley.write("SYST:ZCH OFF")
                time.sleep(0.5)
                # 4. Enable zero correction on the measurement.
                self.keithley.write("SYST:ZCOR ON")
                time.sleep(0.5)

                print(
                    "  Keithley 6517B configured: HV source OFF at 0 V, "
                    "current mode, Zero Check OFF, autorange ON, zero "
                    "correction applied.")
                print(
                    "--- [Backend] Instrument Initialization Complete ---")

            except Exception as e:
                print(
                    f"  ERROR: Could not connect/configure an instrument. {e}")
                self.close_instruments()
                raise e

    def get_reading_status(self):
        """RDGST? A -> bit-weighted reading status (0 = good)."""
        with self._lock:
            if not self.lakeshore:
                return 0
            return int(float(self.lakeshore.query('RDGST? A').strip()))

    def get_heater_status(self):
        """HTRST? 1 -> (code, text); 0 = no error."""
        with self._lock:
            if not self.lakeshore:
                return 0, "No error"
            code = int(float(self.lakeshore.query('HTRST? 1').strip()))
            return code, LS350_HEATER_ERRORS.get(code, f"unknown code {code}")

    def start_stabilization(self):
        """Begins moving to the start temperature for stabilization."""
        with self._lock:
            print(
                f"  Moving to start temperature: "
                f"{self.params['start_temp']} K")
            self.lakeshore.write("RAMP 1,0,0")
            self.lakeshore.write(f"SETP 1,{self.params['start_temp']}")
            # Use 'high' range for stabilization
            self.lakeshore.write("RANGE 1,5")
            print("  Heater range set to 'High' (5) for stabilization.")

    def start_ramp(self):
        """Configures and starts the temperature ramp.

        Verified LS350 order: RAMP off -> pin SETP to T now -> RAMP on ->
        SETP target -> RANGE 1,5.
        """
        with self._lock:
            rate = abs(float(self.params['rate']))
            if not math.isfinite(rate) or not (0.001 <= rate <= 100):
                raise ValueError(
                    f"Ramp rate must be 0.001-100 K/min on a Model 350, "
                    f"got {self.params['rate']}")
            t_now = float(self.lakeshore.query('KRDG? A').strip())
            if not math.isfinite(t_now) or not (0 < t_now < 1000):
                raise RuntimeError(
                    f"Cannot start ramp from invalid temperature reading: {t_now} K")
            print(
                f"  Ramp starting from {t_now:.3f} K towards "
                f"{self.params['end_temp']} K at {rate:g} K/min.")
            self.lakeshore.write("RAMP 1,0,0")
            self.lakeshore.write(f"SETP 1,{t_now:.3f}")
            time.sleep(0.15)
            # RAMP <output>,<on/off>,<rate>
            self.lakeshore.write(f"RAMP 1,1,{rate:g}")
            self.lakeshore.write(f"SETP 1,{self.params['end_temp']}")
            # Ensure heater range is sufficient for ramp
            self.lakeshore.write("RANGE 1,5")
            print("  Ramp configured and setpoint updated.")

    def get_measurement(self):
        """Reads temperature and current from the instruments."""
        with self._lock:
            if not self.keithley or not self.lakeshore:
                raise ConnectionError(
                    "One or more instruments are not connected.")
            try:
                temp_str = self.lakeshore.query('KRDG? A').strip()
                temperature = float(temp_str)
                try:
                    self.last_reading_status = int(
                        float(self.lakeshore.query('RDGST? A').strip()))
                except Exception:
                    self.last_reading_status = 1
                try:
                    code = int(float(self.lakeshore.query('HTRST? 1').strip()))
                    self.last_heater_status = (
                        code, LS350_HEATER_ERRORS.get(code, f"unknown code {code}"))
                except Exception as htr_exc:
                    self.last_heater_status = (
                        -1, f"no HTRST? 1 reply ({htr_exc})")
                raw_current = (self.meter.read(self._read_current) if self.meter
                               else self._read_current())
                if raw_current is None:
                    current = float('nan')
                else:
                    current = float(raw_current)
                    if not math.isfinite(current) or abs(current) >= K6517B_OVERFLOW:
                        current = float('nan')
                return temperature, current
            except (pyvisa.errors.VisaIOError, ValueError, TypeError, LinkDown) as exc:
                if isinstance(exc, LinkDown):
                    self.link_error = exc      # the worker waits for the link
                self.last_reading_status = 1
                self.last_heater_status = (-1, "no HTRST? reply (VISA error)")
                return float('nan'), float('nan')

    def get_last_status(self):
        """Return (last_reading_status, last_heater_status) safely under _lock."""
        with self._lock:
            return self.last_reading_status, self.last_heater_status

    def _read_current(self):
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
            value = self.keithley.current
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
        # is in the reply, so volts are never saved as amps.
        unit = str(raw[-1]).split(",")[0].upper() if raw else ""
        if any(u in unit for u in ("VDC", "OHM", "COUL")):
            raise ValueError(f"the 6517B is not measuring current any more: {raw[-1]!r}")
        return float(value) if value is not None else float('nan')

    def close_instruments(self):
        """Safely shuts down and disconnects from all instruments.

        Returns a list of any shutdown error messages (empty on clean exit).
        """
        print("--- [Backend] Closing instrument connections. ---")
        errors = []
        end_link(self.lakeshore)       # ends a wait at once
        with self._lock:
            if self.lakeshore:
                # Heater first: a silent 6517B can hold up its own shutdown for
                # many seconds. Sent again and reported below.
                try:
                    self.lakeshore.write("RANGE 1,0")
                except Exception:
                    pass
            if self.keithley:
                try:
                    _drop_late_reply(self.keithley)
                    # Re-enable Zero Check and ensure HV source is off before shutdown.
                    self.keithley.write(":SOUR:VOLT:LEV 0")
                    self.keithley.write(":OUTP OFF")
                    self.keithley.write("SYST:ZCH ON")
                    self.keithley.shutdown()
                    if not _readback_output_off(self.keithley):
                        errors.append(
                            "Keithley 6517B :OUTP? readback did not confirm OFF")
                    print("  Keithley 6517B connection closed.")
                except Exception as e:
                    msg = f"Keithley 6517B shutdown warning: {e}"
                    print(f"  WARNING: {msg}")
                    _drop_late_reply(self.keithley)
                    for cmd in (":SOUR:VOLT:LEV 0", ":OUTP OFF", "SYST:ZCH ON"):
                        try:
                            self.keithley.write(cmd)
                        except Exception:
                            pass
                    if _readback_output_off(self.keithley):
                        print("  Output is OFF all the same (:OUTP? = 0).")
                    else:
                        errors.append(msg)
                finally:
                    try:
                        self.keithley.adapter.close()
                    except Exception:
                        pass
                    self.keithley = None
            if self.lakeshore:
                heater_off_ok = False
                try:
                    self.lakeshore.write("RANGE 1,0")  # Turn off heater first
                    heater_off_ok = True
                except Exception as e:
                    msg = f"Lakeshore 350 RANGE 1,0 warning: {e}"
                    print(f"  WARNING: {msg}")
                    errors.append(msg)
                try:
                    self.lakeshore.write("RAMP 1,0,0")  # Stop ramp cleanly
                except Exception as e:
                    msg = f"Lakeshore 350 RAMP 1,0,0 warning: {e}"
                    print(f"  WARNING: {msg}")
                    errors.append(msg)
                if heater_off_ok and callable(getattr(self.lakeshore, "query", None)):
                    try:
                        rng_back = int(float(self.lakeshore.query("RANGE? 1").strip()))
                        if rng_back != 0:
                            self.lakeshore.write("RANGE 1,0")
                            rng_back = int(float(self.lakeshore.query("RANGE? 1").strip()))
                            if rng_back != 0:
                                heater_off_ok = False
                                errors.append(
                                    f"Lakeshore 350 RANGE? 1 still {rng_back} after RANGE 1,0")
                    except Exception as e:
                        heater_off_ok = False
                        errors.append(f"Lakeshore 350 RANGE? 1 verify warning: {e}")
                try:
                    self.lakeshore.close()
                    if heater_off_ok:
                        print("  Lakeshore 350 connection closed, heater OFF.")
                    else:
                        print("  Lakeshore 350 connection closed, but HEATER OFF NOT CONFIRMED!")
                except Exception as e:
                    msg = f"Lakeshore 350 close warning: {e}"
                    print(f"  WARNING: {msg}")
                    errors.append(msg)
                finally:
                    self.lakeshore = None
            if not hasattr(self, '_last_shutdown_errors'):
                self._last_shutdown_errors = []
            self._last_shutdown_errors.extend(errors)
            return list(self._last_shutdown_errors)


class PyroelectricAppGUI:
    """The main GUI application class (Front End)."""
    PROGRAM_VERSION = "3.1"  # Added Zero Check / Zero Correction fix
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

    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    def __init__(self, root):
        self.root = root
        self.root.title("Pyroelectric Measurement Interface")
        self.root.geometry("1600x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 850)

        self.is_running, self.start_time = False, None
        self.experiment_state = 'idle'
        self.last_htr_error = 0
        self.backend = PyroelectricBackend()
        self.file_location_path = ""
        self.data_storage = {
            'time': [], 'temperature': [], 'current': []}
        self.data_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.measurement_thread = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        """Configures ttk styles for a modern, beautiful look."""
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
            padding=(10, 9),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor='none')
        style.map(
            'TButton',
            background=[
                ('active', self.CLR_ACCENT_GOLD),
                ('hover', self.CLR_ACCENT_GOLD)],
            foreground=[
                ('active', self.CLR_TEXT_DARK),
                ('hover', self.CLR_TEXT_DARK)])
        style.configure(
            'Start.TButton',
            font=self.FONT_BASE,
            padding=(10, 9),
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'Start.TButton',
            background=[('active', '#8AB845'),
                        ('hover', '#8AB845')])
        style.configure(
            'Stop.TButton',
            font=self.FONT_BASE,
            padding=(10, 9),
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT)
        style.map(
            'Stop.TButton',
            background=[('active', '#D63C2A'),
                        ('hover', '#D63C2A')])
        style.configure(
            'TLabelframe',
            background=self.CLR_BG_DARK,
            bordercolor=self.CLR_HEADER,
            borderwidth=1)
        style.configure(
            'TLabelframe.Label',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD,
            font=self.FONT_TITLE)

        mpl.rcParams['font.family'] = 'Segoe UI'
        mpl.rcParams['font.size'] = self.FONT_SIZE_BASE
        mpl.rcParams['axes.titlesize'] = self.FONT_SIZE_BASE + 4
        mpl.rcParams['axes.labelsize'] = self.FONT_SIZE_BASE + 2

    def create_widgets(self):
        """Lays out the main frames and populates them with widgets."""
        self.create_header()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=15, pady=15)

        # --- Create a scrollable left panel ---
        # FIX (2b): pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)

        canvas = Canvas(
            left_panel_container,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            left_panel_container,
            orient="vertical",
            command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(
                scrollregion=canvas.bbox("all")))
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

        # --- Create the right panel for graphs ---
        right_panel = tk.Frame(self.main_pane, bg=self.CLR_BG_DARK)
        self.main_pane.add(right_panel, weight=3)

        # --- Populate the scrollable frame ---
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
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')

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
            command=lambda: launch_visa_scanner(needed=('Keithley 6517B', 'Lakeshore 350'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            header_frame,
            text="Pyroelectric Measurement",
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

    def create_info_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Information')
        frame.pack(pady=(0, 10), padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)

        LOGO_SIZE = 110
        logo_canvas = Canvas(
            frame,
            width=LOGO_SIZE,
            height=LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=2, padx=15, pady=15)

        logo_path = _pica_logo_path()
        self.logo_image = self._process_logo_image(
            logo_path, size=LOGO_SIZE)
        if self.logo_image:
            logo_canvas.create_image(
                LOGO_SIZE / 2,
                LOGO_SIZE / 2,
                image=self.logo_image)
        else:
            logo_canvas.create_text(
                LOGO_SIZE / 2,
                LOGO_SIZE / 2,
                text="LOGO",
                font=self.FONT_TITLE,
                fill=self.CLR_FG_LIGHT)

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 1, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_BG_DARK).grid(
            row=0,
            column=1,
            padx=10,
            pady=(10, 0),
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

        details_text = (
            "Program Name: Pyroelectric Current vs. T\n"
            "Instruments: Keithley 6517B, Lakeshore 350\n"
            "Measurement Range: 1 fA to 20 mA\n"
            "Temperature Controller Range: 5 (High)")
        ttk.Label(
            frame,
            text=details_text,
            justify='left').grid(
            row=3,
            column=0,
            columnspan=2,
            padx=15,
            pady=(0, 10),
            sticky='w')

    def create_input_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Experiment Parameters')
        frame.pack(pady=10, padx=10, fill='x', expand=False)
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
            row=1, column=0, columnspan=2, padx=10, pady=(0, 10),
            sticky='ew')

        Label(
            frame,
            text="Start Temp (K):").grid(
            row=2,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries['Start Temp'] = Entry(frame, font=self.FONT_BASE)
        self.entries['Start Temp'].grid(
            row=3, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')

        Label(
            frame,
            text="End Temp (K):").grid(
            row=2,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries['End Temp'] = Entry(frame, font=self.FONT_BASE)
        self.entries['End Temp'].grid(
            row=3, column=1, padx=(5, 10), pady=(0, 10), sticky='ew')

        Label(
            frame,
            text="Ramp Rate (K/min):").grid(
            row=4,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries['Ramp Rate'] = Entry(frame, font=self.FONT_BASE)
        self.entries['Ramp Rate'].grid(
            row=5, column=0, padx=(10, 5), pady=(0, 15), sticky='ew')

        Label(
            frame,
            text="Safety Cutoff (K):").grid(
            row=4,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries['Safety Cutoff'] = Entry(frame, font=self.FONT_BASE)
        self.entries['Safety Cutoff'].grid(
            row=5, column=1, padx=(5, 10), pady=(0, 15), sticky='ew')

        Label(
            frame,
            text="Lakeshore 350 VISA:").grid(
            row=6,
            column=0,
            columnspan=2,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.lakeshore_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.lakeshore_combobox.grid(
            row=7, column=0, columnspan=2, padx=10, pady=(0, 5),
            sticky='ew')

        Label(
            frame,
            text="Keithley 6517B VISA:").grid(
            row=8,
            column=0,
            columnspan=2,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.keithley_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_combobox.grid(
            row=9, column=0, columnspan=2, padx=10, pady=(0, 15),
            sticky='ew')

        self.scan_button = ttk.Button(
            frame,
            text="Scan Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(
            row=10,
            column=0,
            columnspan=2,
            padx=10,
            pady=5,
            sticky='ew')
        self.file_location_button = ttk.Button(
            frame,
            text="Browse Save Location",
            command=self._browse_file_location)
        self.file_location_button.grid(
            row=11,
            column=0,
            columnspan=2,
            padx=10,
            pady=5,
            sticky='ew')

        button_frame = ttk.Frame(frame)
        button_frame.grid(
            row=12,
            column=0,
            columnspan=2,
            padx=10,
            pady=10,
            sticky='ew')
        button_frame.grid_columnconfigure(0, weight=1)
        button_frame.grid_columnconfigure(1, weight=1)
        self.start_button = ttk.Button(
            button_frame,
            text="Start Measurement",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=0, column=0, padx=(0, 5), pady=5, sticky='ew')
        self.stop_button = ttk.Button(
            button_frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=0, column=1, padx=(5, 0), pady=5, sticky='ew')

    def create_console_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Console Output')
        frame.pack(pady=10, padx=10, fill='both', expand=True)
        self.console_widget = scrolledtext.ScrolledText(
            frame,
            state='disabled',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap='word',
            bd=0,
            relief='flat',
            height=10)
        self.console_widget.pack(pady=10, padx=10, fill='both',
                                 expand=True)
        self.log("Console initialized.")
        if not PIL_AVAILABLE:
            self.log(
                "Note: 'Pillow' not found. Logo cannot be displayed. "
                "Run 'pip install Pillow'.")
        if not PYVISA_AVAILABLE:
            self.log("CRITICAL ERROR: pyvisa or pymeasure not found.")
        else:
            self.log(
                "Please select a save location and scan for instruments.")
        return frame

    def create_graph_frame(self, parent):
        graph_container = ttk.LabelFrame(parent, text='Live Graphs')
        graph_container.pack(fill='both', expand=True, padx=(10, 0),
                            pady=0)

        try:
            plt.style.use('seaborn-v0_8-whitegrid')
        except OSError:
            try:
                plt.style.use('seaborn-whitegrid')
            except OSError:
                self.log(
                    "Warning: Seaborn plot style not found. "
                    "Using default.")
                pass

        self.figure = Figure(
            figsize=(10, 8), dpi=100, facecolor=self.CLR_GRAPH_BG)
        gs = self.figure.add_gridspec(2, 2, height_ratios=[2, 1.2])
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0])
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1])
        self.axes = [self.ax_main, self.ax_sub1, self.ax_sub2]

        self.line_main, = self.ax_main.plot(
            [], [], color='#e63946', marker='o', markersize=4,
            linestyle='-', linewidth=1.5)
        self.ax_main.set_title("Current vs. Temperature",
                               fontweight='bold')
        self.ax_main.set_xlabel("Temperature (K)")
        self.ax_main.set_ylabel("Current (A)")

        self.line_sub1, = self.ax_sub1.plot(
            [], [], color='#0077b6', marker='.', markersize=4,
            linestyle='-', linewidth=1)
        self.ax_sub1.set_title("Temp vs. Time")
        self.ax_sub1.set_xlabel("Time (s)")
        self.ax_sub1.set_ylabel("Temperature (K)")

        self.line_sub2, = self.ax_sub2.plot(
            [], [], color='#06d6a0', marker='.', markersize=4,
            linestyle='-', linewidth=1)
        self.ax_sub2.set_title("Current vs. Time")
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Current (A)")

        for ax in self.axes:
            ax.grid(True, linestyle='--', alpha=0.7)
            ax.ticklabel_format(
                axis='y', style='sci', scilimits=(-2, 3),
                useMathText=True)
        self.figure.tight_layout(pad=3.0)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        self.canvas.get_tk_widget().pack(
            fill='both', expand=True, padx=5, pady=5)

    def _process_logo_image(self, input_path, size=100):
        if not (PIL_AVAILABLE and os.path.exists(input_path)):
            return None
        try:
            with Image.open(input_path) as img:
                img_resized = img.resize(
                    (size, size), Image.Resampling.LANCZOS)
                return ImageTk.PhotoImage(img_resized)
        except Exception as e:
            print(
                f"ERROR: Could not process logo image "
                f"'{input_path}'. Reason: {e}")
            return None

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _handle_worker_thread_completion(self):
        pass

    def _beep(self):
        try:
            self.root.bell()
        except Exception:
            pass

    def _check_heater_status(self, htr_code, htr_text):
        """HTRST? 1 each sample; log once on change, beep on error, no dialog."""
        last_err = getattr(self, 'last_htr_error', 0)
        if htr_code != last_err:
            self.last_htr_error = htr_code
            if htr_code != 0:
                self.log(f"HEATER ERROR HTRST? 1 = {htr_code:02d}: {htr_text}")
                self._beep()
            else:
                self.log("Heater error cleared (HTRST? 1 = 00).")

    def _handle_worker_thread_error(self, exception):
        # Format the exception the worker sent. format_exc() here only
        # ever printed "NoneType: None" (fixed 15 Dec 2026).
        self.log("RUNTIME ERROR in worker thread:\n" + "".join(
            traceback.format_exception(
                type(exception), exception, exception.__traceback__)))
        self.stop_measurement("stopped after a runtime error")
        if getattr(self, '_last_heater_off_confirmed', True):
            self.ax_main.set_title(
                "ERROR: measurement stopped, heater off (see console)",
                fontweight='bold')
        self.canvas.draw_idle()
        self._beep()

    def _process_stabilizing_state(self, current_temp, params, rd_text=""):
        if self.experiment_state != 'stabilizing':
            return
        # Always enforce safety cutoff for any finite temperature reading,
        # even if RDGST? has an overrange bit set.
        if (current_temp is not None and math.isfinite(current_temp)
                and current_temp >= params['safety_cutoff']):
            self.stop_measurement(
                f"SAFETY CUTOFF REACHED at {current_temp:.4f} K!")
            return
        if rd_text or current_temp is None or not math.isfinite(current_temp):
            self.log(f"Stabilizing... RDGST A: {rd_text or 'non-finite'} "
                     f"(reading {current_temp} K ignored)")
            return
        self.log(
            f"Stabilizing... Current Temp: {current_temp:.4f} K "
            f"(Target: {params['start_temp']} K)")
        if abs(current_temp - params['start_temp']) < 5:
            self.log(
                f"Stabilized at {params['start_temp']} K. Starting ramp "
                "(setpoint pinned to present temperature first).")
            try:
                self.backend.start_ramp()
            except LinkDown as exc:
                self.log(f"Ramp not started yet ({exc}); trying again at the next reading.")
                return
            except Exception as exc:
                self.log(
                    f"CRITICAL: Failed to start temperature ramp: {exc}. "
                    "Aborting measurement and turning heater OFF.")
                self.stop_measurement(f"aborted — ramp could not be started ({exc})")
                return
            self.experiment_state = 'ramping'
            self.start_time = time.time()

    def _process_ramping_state(self, current_temp, current_val, params,
                               rd_text=""):
        if self.start_time is None:
            self.start_time = time.time()
        elapsed_time = time.time() - self.start_time
        if current_val is None:
            current_val = float('nan')
        else:
            current_val = float(current_val)
            if not math.isfinite(current_val) or abs(current_val) >= K6517B_OVERFLOW:
                current_val = float('nan')

        # Enforce safety cutoff FIRST (before CSV write, and even if RDGST?
        # has an overrange bit set) so neither a locked CSV nor a 400 K
        # overrange flag can ever bypass a safety cutoff.
        temp_finite = (current_temp is not None and math.isfinite(current_temp))
        if temp_finite and current_temp >= params['safety_cutoff']:
            try:
                self._log_and_save_ramping_data(
                    elapsed_time, current_temp, current_val, rd_text)
                self._update_data_storage_and_plots(
                    elapsed_time, current_temp, current_val)
            except Exception as save_exc:
                self.log(f"WARNING: Failed to save cutoff point: {save_exc}")
            self.stop_measurement(
                f"SAFETY CUTOFF REACHED at {current_temp:.4f} K!")
            return

        try:
            self._log_and_save_ramping_data(
                elapsed_time, current_temp, current_val, rd_text)
        except Exception as save_exc:
            self.log(f"WARNING: Failed to write CSV row: {save_exc}")
        self._update_data_storage_and_plots(
            elapsed_time, current_temp, current_val)
        if not rd_text and temp_finite:
            self._check_ramping_completion_conditions(current_temp, params)

    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _log_and_save_ramping_data(
            self, elapsed_time, current_temp, current_val, rd_text=""):
        curr_str = (f"{current_val:.2e}A"
                    if current_val is not None and math.isfinite(current_val)
                    else "NaN")
        log_msg = (
            f"Time: {elapsed_time:.1f}s | "
            f"Temp: {current_temp:.2f}K | "
            f"Current: {curr_str}"
        )
        if rd_text:
            log_msg += f" | RDGST A: {rd_text}"
        self.log(log_msg)
        self._keeper().append(
            self.data_filepath, f"{elapsed_time:.2f},{current_temp:.4f},{current_val}\n", eol="\n")

    def _update_data_storage_and_plots(
            self, elapsed_time, current_temp, current_val):
        self.data_storage['time'].append(elapsed_time)
        self.data_storage['temperature'].append(current_temp)
        self.data_storage['current'].append(current_val)

        temp = self.data_storage['temperature']
        curr = self.data_storage['current']
        t = self.data_storage['time']

        self.line_main.set_data(temp, curr)
        self.line_sub1.set_data(t, temp)
        self.line_sub2.set_data(t, curr)

        for ax in self.axes:
            ax.relim()
            ax.autoscale_view()

        self.canvas.draw_idle()

    def _check_ramping_completion_conditions(self, current_temp, params):
        if current_temp >= params['safety_cutoff']:
            self.stop_measurement(
                f"SAFETY CUTOFF REACHED at {current_temp:.4f} K!")
            return
        if current_temp >= params['end_temp']:
            self.stop_measurement(
                f"Target temperature of {params['end_temp']} K reached.")
            return

    def start_measurement(self):
        try:
            params = {
                'sample_name': self.entries["Sample Name"].get(),
                'start_temp': float(self.entries["Start Temp"].get()),
                'end_temp': float(self.entries["End Temp"].get()),
                'rate': float(self.entries["Ramp Rate"].get()),
                'safety_cutoff': float(
                    self.entries["Safety Cutoff"].get()),
                'lakeshore_visa': self.lakeshore_combobox.get(),
                'keithley_visa': self.keithley_combobox.get()
            }
            if not all([params['sample_name'],
                        params['lakeshore_visa'],
                        params['keithley_visa'],
                        self.file_location_path]):
                raise ValueError(
                    "All fields, VISA addresses, and a save location "
                    "are required.")
            if not all(math.isfinite(params[k]) for k in (
                    'start_temp', 'end_temp', 'rate', 'safety_cutoff')):
                raise ValueError(
                    "Temperatures and ramp rate must be finite numbers.")
            if not (params['start_temp'] < params['end_temp']
                    < params['safety_cutoff']):
                raise ValueError(
                    "Temperatures must be in ascending order "
                    "(Start < End < Cutoff).")
            if params['rate'] <= 0 or not (0.001 <= params['rate'] <= 100):
                raise ValueError(
                    "Ramp rate must be 0.001-100 K/min on a Model 350.")

            self.backend.initialize_instruments(params)
            self.last_htr_error = 0
            self.log(
                f"Backend initialized for sample: "
                f"{params['sample_name']}")

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_sample = _sanitize_sample_filename(params['sample_name'])
            file_name = f"{safe_sample}_{timestamp}_Pyro.csv"
            self.data_filepath = os.path.join(
                self.file_location_path, file_name)
            with open(self.data_filepath, 'w', newline='') as f:
                header = (
                    f"# Sample: {params['sample_name']}\n"
                    f"# Start: {params['start_temp']} K, "
                    f"End: {params['end_temp']} K, "
                    f"Ramp: {params['rate']} K/min\n"
                )
                f.write(header)
                f.write("Time (s),Temperature (K),Current (A)\n")
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass
            self.log(
                f"Output file created: "
                f"{os.path.basename(self.data_filepath)}")

            self.is_running = True
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            for key in self.data_storage:
                self.data_storage[key].clear()
            for line in [self.line_main, self.line_sub1, self.line_sub2]:
                line.set_data([], [])
            self.ax_main.set_title(
                f"I vs T | Sample: {params['sample_name']}",
                fontweight='bold')

            for ax in self.axes:
                ax.relim()
                ax.autoscale_view()
            self.figure.tight_layout(pad=3.0)
            self.canvas.draw_idle()
            self.log("Live graphs initialized.")

            self.log(
                "Moving to start temperature for stabilization...")
            self.experiment_state = 'stabilizing'
            self.backend.start_stabilization()

            # Fresh queue and stop event per run so stale None sentinels
            # from a previous worker can never freeze Run 2.
            self.data_queue = queue.Queue()
            if not hasattr(self, 'stop_event') or self.stop_event is None:
                self.stop_event = threading.Event()
            else:
                self.stop_event.clear()
            run_queue = self.data_queue

            self.measurement_thread = threading.Thread(
                target=self._measurement_worker, args=(run_queue,),
                daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)

        except Exception as e:
            self.is_running = False
            self.experiment_state = 'idle'
            try:
                self.start_button.config(state='normal')
                self.stop_button.config(state='disabled')
            except Exception:
                pass
            if getattr(self, 'backend', None) is not None:
                close_errs = self.backend.close_instruments()
                if close_errs:
                    self.log("Shutdown warnings after startup error: "
                             + "; ".join(close_errs))
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            messagebox.showerror(
                "Initialization Error",
                f"Could not start measurement.\n\nDetails:\n{e}")

    def _drain_data_queue(self):
        """Remove any leftover items/sentinels from self.data_queue."""
        q = getattr(self, 'data_queue', None)
        if q is None:
            return
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break

    def stop_measurement(self, reason="stopped by user", prior_close_errs=None):
        if self.is_running:
            self.is_running = False
            self.experiment_state = 'idle'
            stop_ev = getattr(self, 'stop_event', None)
            if stop_ev is not None:
                stop_ev.set()
            self.log(f"Measurement loop {reason}.")
            self.start_button.config(state='normal')
            self.stop_button.config(state='disabled')
            if (self.measurement_thread is not None
                    and self.measurement_thread.is_alive()
                    and threading.current_thread()
                    is not self.measurement_thread):
                self.measurement_thread.join(timeout=16.0)
                if self.measurement_thread.is_alive():
                    self.log("WARNING: worker thread did not exit within "
                             "16 s; closing instruments under lock.")
            self._drain_data_queue()
            close_errs = list(prior_close_errs or [])
            try:
                errs = self.backend.close_instruments()
                if errs:
                    for err in errs:
                        if err not in close_errs:
                            close_errs.append(err)
            except Exception as exc:
                close_errs.append(f"close_instruments() exception: {exc}")
            self._last_heater_off_confirmed = not bool(close_errs)
            self._keeper().finish()
            if close_errs:
                self.log("WARNING during instrument shutdown: "
                         + "; ".join(close_errs))
                self.log(
                    "CRITICAL: HEATER OFF NOT CONFIRMED — "
                    "TURN OFF LAKE SHORE HEATER MANUALLY!")
                self.ax_main.set_title(
                    "CRITICAL: HEATER OFF NOT CONFIRMED — check Lake Shore!",
                    fontweight='bold')
            else:
                # Unattended-safe: no modal dialog after a run.
                self.log(f"Instrument connections closed. Heater is OFF. "
                         f"Reason: {reason}.")
                self.ax_main.set_title(f"Measurement {reason}", fontweight='bold')
            self.canvas.draw_idle()
            self._beep()

    def _arm_link(self, stop_ev):
        """LINK-RETRY-1: from here on a lost link is waited for until Stop.
        The worker does the waiting; the window's thread never does."""
        b = self.backend
        if not isinstance(getattr(b, 'params', None), dict):
            return None
        def log(text):
            # Never root.after() here: Stop waits for _lock on the window's thread.
            self.data_queue.put(f"LOG:{text}")

        def check():
            # Drop a late reply first: every answer would be one question late.
            b.keithley.adapter.connection.clear()
            time.sleep(0.2)
        b.meter, b.link_error = MeterRetry("K6517B", log, check=check), None
        if getattr(b, 'lakeshore', None) is None:
            return None
        b.lakeshore = arm_link(
            b.lakeshore, "Lake Shore 350",
            lambda: not self.is_running or (stop_ev is not None and stop_ev.is_set()),
            False, log, address=b.params.get('lakeshore_visa', ''))
        return b.lakeshore

    def _measurement_worker(self, run_queue=None):
        """Worker thread to perform measurements and put data into a
        queue."""
        out_q = self.data_queue if run_queue is None else run_queue
        stop_ev = getattr(self, 'stop_event', None)
        link = self._arm_link(stop_ev)
        while self.is_running and not (stop_ev is not None and stop_ev.is_set()):
            try:
                current_temp, current_val = \
                    self.backend.get_measurement()
                lost = getattr(self.backend, 'link_error', None)
                if link is not None and isinstance(lost, LinkDown):
                    self.backend.link_error = None
                    if not link.wait_back(lost):
                        break
                    continue
                if callable(getattr(self.backend, 'get_last_status', None)):
                    rd_status, (htr_code, htr_text) = self.backend.get_last_status()
                else:
                    lock = getattr(self.backend, '_lock', None)
                    if lock is not None:
                        with lock:
                            rd_status = getattr(self.backend, 'last_reading_status', 0)
                            htr_code, htr_text = getattr(
                                self.backend, 'last_heater_status', (0, "No error"))
                    else:
                        rd_status = getattr(self.backend, 'last_reading_status', 0)
                        htr_code, htr_text = getattr(
                            self.backend, 'last_heater_status', (0, "No error"))
                out_q.put(
                    (current_temp, current_val, self.experiment_state,
                     rd_status, htr_code, htr_text))

                temp_finite = (
                    current_temp is not None and math.isfinite(current_temp))
                params = getattr(self.backend, 'params', None) or {}
                cutoff = params.get('safety_cutoff')
                # Safety cutoff acts on ANY finite temperature reading, even if
                # RDGST? has an overrange bit set.
                if temp_finite and cutoff is not None and current_temp >= cutoff:
                    close_errs = []
                    if hasattr(self.backend, 'close_instruments'):
                        try:
                            close_errs = self.backend.close_instruments() or []
                        except Exception as ce:
                            close_errs = [f"close_instruments() failed: {ce}"]
                    out_q.put(("SAFETY_CUTOFF", current_temp, close_errs))
                    break

                # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                # it does not make sense for our setups. A sensor or controller can give bad
                # readings for a while and then recover, and a stop throws away a good run.
                # Bad readings are only logged and flagged. While they last the software
                # cutoff cannot see the temperature, so check the heater if this is logged.

                if stop_ev is not None:
                    if stop_ev.wait(2.0):
                        break
                else:
                    time.sleep(2)  # Control the measurement frequency
            except Exception as e:
                out_q.put(e)
                break
        out_q.put(None)  # Sentinel value to signal completion

    def _process_data_queue(self):
        """Processes data from the queue to update the GUI. Runs in the
        main thread."""
        stopped_by_sentinel = False
        try:
            while self.is_running and not self.data_queue.empty():
                data = self.data_queue.get_nowait()
                if isinstance(data, str):
                    self.log(data[4:] if data.startswith("LOG:") else data)
                    continue
                if data is None:
                    self._handle_worker_thread_completion()
                    stopped_by_sentinel = True
                    return
                if isinstance(data, Exception):
                    self._handle_worker_thread_error(data)
                    stopped_by_sentinel = True
                    return
                if isinstance(data, tuple) and data and data[0] == "SAFETY_CUTOFF":
                    _, cutoff_temp, close_errs = data
                    self.stop_measurement(
                        f"SAFETY CUTOFF REACHED at {cutoff_temp:.4f} K!",
                        prior_close_errs=close_errs)
                    stopped_by_sentinel = True
                    return

                try:
                    if len(data) == 6:
                        (current_temp, current_val, state,
                         rd_status, htr_code, htr_text) = data
                    else:
                        current_temp, current_val, state = data
                        rd_status, htr_code, htr_text = 0, 0, "No error"
                    params = self.backend.params
                    rd_text = describe_reading_status(rd_status)
                    self._check_heater_status(htr_code, htr_text)

                    temp_finite = (
                        current_temp is not None and math.isfinite(current_temp))
                    if (temp_finite and 'safety_cutoff' in params
                            and current_temp >= params['safety_cutoff']):
                        self.stop_measurement(
                            f"SAFETY CUTOFF REACHED at {current_temp:.4f} K!")
                        stopped_by_sentinel = True
                        return

                    if state == 'stabilizing':
                        self._process_stabilizing_state(
                            current_temp, params, rd_text)
                    elif state == 'ramping':
                        self._process_ramping_state(
                            current_temp, current_val, params, rd_text)
                except Exception as exc:
                    self.log(
                        f"ERROR processing queued reading: {exc}\n"
                        + "".join(traceback.format_exception(
                            type(exc), exc, exc.__traceback__)))

        except queue.Empty:
            pass
        finally:
            if self.is_running and not stopped_by_sentinel:
                self.root.after(200, self._process_data_queue)

    def _scan_for_visa_instruments(self):
        if not self._check_visa_prerequisites():
            return

        self.log("Scanning for VISA instruments...")
        try:
            resources = self.backend.rm.list_resources()
            if resources:
                self.log(f"Found: {resources}")
                self._assign_instruments_to_comboboxes(resources)
                self._set_default_combobox_values(resources)
            else:
                self.log("No VISA instruments found.")
        except Exception as e:
            self.log(f"ERROR during scan: {e}")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno(
                    "Exit",
                    "Measurement is running. Stop and exit?"):
                self.stop_measurement()
                if not getattr(self, '_last_heater_off_confirmed', True):
                    messagebox.showerror(
                        "CRITICAL: Heater Off Not Confirmed",
                        "CRITICAL: LAKE SHORE HEATER OFF WAS NOT CONFIRMED!\n\n"
                        "Turn off the Lake Shore 350 heater manually at the front panel.")
                self.root.destroy()
        else:
            close_errs = []
            if getattr(self, 'backend', None) is not None and (
                    self.backend.keithley or self.backend.lakeshore):
                close_errs = self.backend.close_instruments() or []
            if close_errs:
                messagebox.showerror(
                    "CRITICAL: Shutdown Warning",
                    "CRITICAL: HEATER / HV OFF NOT CONFIRMED!\n\n"
                    + "; ".join(close_errs))
            self.root.destroy()

    def _check_visa_prerequisites(self):
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA not installed.")
            return False
        if self.backend.rm is None:
            self.log("ERROR: VISA manager failed. Is NI-VISA installed?")
            return False
        return True

    def _assign_instruments_to_comboboxes(self, resources):
        self.keithley_combobox['values'] = resources
        self.lakeshore_combobox['values'] = resources
        for res in resources:
            if _is_gpib_address(res, "::27::"):
                self.keithley_combobox.set(res)
            if _is_gpib_address(res, "::12::"):
                self.lakeshore_combobox.set(res)

    def _set_default_combobox_values(self, resources):
        if not self.keithley_combobox.get() and resources:
            self.keithley_combobox.set(resources[0])
        if not self.lakeshore_combobox.get() and resources:
            if (len(resources) > 1
                    and resources[0] == self.keithley_combobox.get()):
                self.lakeshore_combobox.set(resources[1])
            elif resources:
                self.lakeshore_combobox.set(resources[0])


if __name__ == '__main__':
    root = tk.Tk()
    app = PyroelectricAppGUI(root)
    root.mainloop()