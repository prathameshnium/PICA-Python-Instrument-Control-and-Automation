"""
Module:             Temprature_Scan_L340_AlphaAN_GUI.py
Purpose:             GUI module for Temperature-Dependent Dielectric
                     Measurement (Novocontrol Alpha-AN + Lakeshore 340).
                     Port of keysight/Temprature_Scan_L340_E4980A_GUI.py
                     v1.1: the Lakeshore 340 layer (CSET/CMODE/CLIMIT,
                     RANGE readback, RDGST?/HTRST? logging, ramp from the
                     current setpoint), per-point temperature binding,
                     per-frequency files and plots are unchanged; only the
                     LCR layer is replaced by the Alpha-AN backend from
                     novocontrol/Frequency_Scan_AlphaAN_GUI.py (EOI-only
                     framing, read-every-ack, SRQ completion, ZG4 AC
                     ceiling, safe-state on every exit). The E4980A's
                     aperture, ALC, open/short correction and cable length
                     have no Alpha equivalent and are gone; MTM integration
                     time and a ZG4 wire-mode choice replace them.
Original Authors:    Prathamesh Deshmukh (template programs)
Version:             V: 1.0 (Alpha-AN port, 22 Oct 2026)

SAFETY:             This module never uses DC bias. DCV/DCE are never
                    transmitted (the analyzer does have DC bias - see
                    INSTRUMENT). Every Alpha setting is validated before
                    either instrument is opened. Not yet run on the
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

What is different from the Model 350 version, and why
-----------------------------------------------------
  * No *RST at start.  On a 340 "*RST sets controller parameters to
    power-up settings" (340 manual, printed 9-24): it resets the control
    loop, setpoint and ramp.  Only *CLS is sent.  Because nothing resets
    the ramp any more, the ramp is explicitly switched off (RAMP 1,0,0)
    before the stabilization phase sends its direct setpoint.
  * HTRSET does not exist on a 340.  Instead the control loop is
    enabled at start with CSET 1,<input>,1,1 (printed 9-31; a 340 loop is
    DISABLED from the factory and the heater stays off until CSET turns
    it on), put in Manual PID mode with CMODE 1,1 (9-29), and both are
    read back and verified.  CLIMIT? 1 (9-28) is read and logged: a
    Start or End temperature above the 340's setpoint limit, or the
    heater range 5 above its max-range field, is refused before the
    heater is ever turned on (the 340 has no TLIMIT).
  * RANGE takes no output number on a 340: "RANGE <0-5>" / "RANGE?"
    (printed 9-40/9-41).  Every range write is read back with RANGE? and
    an unexpected readback raises.  The 'off/low/medium/high' names of
    the 350 version are kept and map to 0/2/4/5 exactly as before.
  * HTR? takes no argument on a 340 and reports Loop 1 in percent
    (printed 9-33).
  * The 340 ramps from the CURRENT SETPOINT, not from the temperature
    (RAMP, printed 9-40).  The ramp phase therefore pins the setpoint to
    the present temperature with the ramp off, then enables the ramp at
    the requested rate (0.1-100 K/min on a 340) and sends the end
    temperature.  Heater range is set BEFORE the ramp, as the brief asks.
  * RDGST? <input> (printed 9-41) is read with every temperature sample.
    A non-zero status (invalid, old, under/over range, units zero/over)
    is logged with the sample; such a sample never satisfies the
    stabilization test and is reported per frequency point.
  * HTRST? (heater error, 0 ok ... 5 open load, 6 load < 10 ohm) is read
    every poll and logged once on every change; a non-zero code logs,
    beeps and marks the console, no dialog.
  * The control/sensor input is selectable (A or B on a base Model 340;
    C and D only with the 3462 option card); the 350 version fixed 'A'.
  * The identity-aware scan accepts an address only if *IDN? contains
    MODEL340 (case-insensitive, spaces ignored); Start refuses anything
    else.  The lab's 340 answers at IEEE address 19 (::19::).
  * Stop / close = RAMP 1,0,0 + RANGE 0 exactly where the 350 version
    turned the heater off (close_instruments and the safety kill).
  MODE (9-38), INTYPE (9-34) and ZONE (9-43) are not sent by this module;
  the 350 version did not send their counterparts either.

Model 340 commands used (User's Manual, Chapter 9):
  *IDN?, *CLS, CSET 1,<in>,1,1 / CSET? 1, CMODE 1,1 / CMODE? 1, CLIMIT? 1,
  RAMP 1,<on>,<rate> (0.1-100 K/min), SETP 1,<K>, RANGE <0-5> / RANGE?,
  HTR?, HTRST?, KRDG? <in>, RDGST? <in>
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
import time
import math
import traceback
import atexit
from collections import deque
from datetime import datetime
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
# BACKEND: LAKESHORE 340  (Model 340 command set, see header docstring)
# ===============================================================================

# The lab's Model 340 was moved to IEEE address 19 on 3 Sep 2026 so that it
# no longer collides with the 350, the Cryocon 34 and the Keithley 6221, which
# all default to 12. A hint only: the IDN check decides.
LAKESHORE340_ADDRESS_HINT = "::19::"


def is_model_340_idn(idn):
    """True when an *IDN? reply names a Model 340 (spaces/case ignored)."""
    return "MODEL340" in str(idn).upper().replace(' ', '')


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


class Lakeshore340_Backend:
    """A class to control the Lakeshore Model 340 Temperature Controller.

    Loop 1 only.  RANGE / HTR? / HTRST? take no output number on a 340.
    No *RST is ever sent (it would reset loop, setpoint and ramp).
    """

    MODEL_TOKENS = ("MODEL340", "MODEL 340")
    RANGE_NAMES = {'off': 0, 'low': 2, 'medium': 4, 'high': 5}
    HEATER_ERRORS = {
        0: "No error",
        1: "Power supply over voltage",
        2: "Power supply under voltage",
        3: "Output DAC error",
        4: "Current limit DAC error",
        5: "OPEN HEATER LOAD",
        6: "Heater load < 10 ohm",
    }
    MAX_CURRENT_CODES = {1: "0.25 A", 2: "0.5 A", 3: "1.0 A", 4: "2.0 A",
                         5: "User (CLIMI)"}
    # RDGST? bit weights, Model 340 manual printed 9-41.
    RDGST_BITS = (
        (1, "invalid reading"), (2, "old reading"), (16, "temp underrange"),
        (32, "temp overrange"), (64, "units zero"), (128, "units overrange"),
    )

    def __init__(self, visa_address):
        self.instrument = None
        rm = pyvisa.ResourceManager()
        self.instrument = rm.open_resource(visa_address)
        try:
            self.instrument.timeout = 10000
            # The 340 answers with <CR><LF> and EOI by default; '\n' as
            # read terminator is what the lab's 340 modules use and it works.
            self.instrument.read_termination = '\n'
            self.instrument.write_termination = '\n'
            self.idn = self.instrument.query('*IDN?').strip()
        except Exception:
            # The caller never gets this object, so nobody else could
            # close the session: close it here (wrong address, timeout).
            try:
                self.instrument.close()
            except Exception:
                pass
            self.instrument = None
            raise
        print(f"Lakeshore Connected: {self.idn}")

    def is_model_340(self):
        idn = self.idn.upper().replace(' ', '')
        return any(tok.replace(' ', '') in idn for tok in self.MODEL_TOKENS)

    def _query(self, cmd):
        return self.instrument.query(cmd).strip()

    def clear_status(self):
        """*CLS only.  No *RST on a 340 (printed 9-24)."""
        self.instrument.write('*CLS')
        time.sleep(0.2)

    # -- loop setup (CSET 9-31, CMODE 9-29, CLIMIT 9-28) --

    def prepare_loop(self, control_input):
        """*CLS; heater off; enable Loop 1 on <input> in kelvin; Manual
        PID; ramp off.

        Returns (CSET? dict, CMODE? code, CLIMIT? dict) for logging.
        RAMP 1,0,0 replaces the ramp-off side effect the 350 version got
        from *RST, so the stabilization setpoint is applied at once.
        RANGE 0 goes out before CSET: a 340 left at a non-zero range with
        an old setpoint would otherwise heat towards it from the moment
        CSET enables the loop, through the whole Alpha connect, until the
        worker arms the approach. A disabled loop may ignore that first
        RANGE 0, so it is sent again, and verified, once CSET has landed.
        """
        self.clear_status()
        self.instrument.write('RANGE 0')
        self.instrument.write(f'CSET 1,{control_input},1,1')
        self.instrument.write('CMODE 1,1')
        time.sleep(0.2)
        cset = self.get_control_loop(1)
        if (cset['input'].upper() != str(control_input).upper()
                or not cset['enabled']):
            raise RuntimeError(
                f"CSET 1,{control_input},1,1 did not stick: CSET? 1 reads "
                f"{cset}. Check the front panel (Remote/Local) and retry.")
        cmode = int(float(self._query('CMODE? 1')))
        if cmode != 1:
            raise RuntimeError(f"CMODE 1,1 did not stick: CMODE? 1 = {cmode}.")
        self.instrument.write('RAMP 1,0,0')
        time.sleep(0.2)
        self.set_heater_range('off')
        return cset, cmode, self.get_control_limits(1)

    def get_control_loop(self, loop=1):
        parts = [p.strip() for p in self._query(f'CSET? {loop}').split(',')]
        if len(parts) < 4:
            raise ValueError(f"unexpected CSET? reply '{','.join(parts)}'")
        return {'input': parts[0], 'units': int(float(parts[1])),
                'enabled': int(float(parts[2])), 'powerup': int(float(parts[3]))}

    def get_control_limits(self, loop=1):
        parts = [p.strip() for p in self._query(f'CLIMIT? {loop}').split(',')]
        if len(parts) < 5:
            raise ValueError(f"unexpected CLIMIT? reply '{','.join(parts)}'")
        return {'sp_limit': float(parts[0]), 'pos_slope': float(parts[1]),
                'neg_slope': float(parts[2]), 'max_current': int(float(parts[3])),
                'max_range': int(float(parts[4]))}

    # -- ramp / setpoint (RAMP, SETP printed 9-40, 9-42) --

    def setup_ramp(self, output, rate_k_per_min, ramp_on=True):
        """Configures the instrument's internal ramp generator (0.1-100 K/min)."""
        if ramp_on and not (0.1 <= rate_k_per_min <= 100):
            raise ValueError(
                f"Ramp rate must be 0.1-100 K/min on a Model 340, got {rate_k_per_min}")
        self.instrument.write(
            f'RAMP {output},{1 if ramp_on else 0},{rate_k_per_min}')
        time.sleep(0.5)

    def set_setpoint(self, output, temperature_k):
        self.instrument.write(f'SETP {output},{temperature_k}')

    def start_ramp(self, target, rate, current_temperature):
        """Setpoint = now (ramp off), then ramp on and target.

        The 340 ramps from the current setpoint; pinning it to the present
        temperature first makes the ramp start from where the sample is.
        """
        if not (0.1 <= rate <= 100):
            raise ValueError(
                f"Ramp rate must be 0.1-100 K/min on a Model 340, got {rate}")
        self.instrument.write('RAMP 1,0,0')
        self.instrument.write(f'SETP 1,{current_temperature:.3f}')
        time.sleep(0.2)
        self.instrument.write(f'RAMP 1,1,{rate}')
        self.instrument.write(f'SETP 1,{target}')

    # -- heater range (RANGE printed 9-40/9-41): no output number --

    @classmethod
    def range_code(cls, heater_range):
        """'off'/'low'/'medium'/'high' (as the 350 version) or 0-5."""
        try:
            code = int(heater_range)
        except (TypeError, ValueError):
            code = cls.RANGE_NAMES.get(str(heater_range).lower())
        if code is None or not (0 <= code <= 5):
            raise ValueError(f"Invalid heater range: {heater_range!r}")
        return code

    def set_heater_range(self, heater_range):
        """RANGE <0-5>, verified with RANGE?."""
        code = self.range_code(heater_range)
        self.instrument.write(f'RANGE {code}')
        time.sleep(0.1)
        back = self.get_heater_range()
        if back != code:
            raise RuntimeError(
                f"RANGE {code} did not stick: RANGE? = {back}. The CLIMIT "
                "max range may be lower, or the loop is disabled.")

    def get_heater_range(self):
        return int(float(self._query('RANGE?')))

    def heater_off(self):
        """RAMP 1,0,0 (guarded) + RANGE 0 (verified via RANGE? == 0)."""
        err = None
        try:
            self.instrument.write('RAMP 1,0,0')
        except Exception as e:
            err = e
        try:
            self.set_heater_range('off')
        except Exception as e:
            err = e
        if err is not None:
            raise err

    # -- readings --

    def get_temperature(self, sensor):
        return float(self._query(f'KRDG? {sensor}'))

    def get_reading_status(self, sensor):
        """RDGST? <input> -> (code, text); text is '' for a good reading."""
        code = int(float(self._query(f'RDGST? {sensor}')))
        names = [n for bit, n in self.RDGST_BITS if code & bit]
        if code and not names:
            names = [f"unknown bit(s) {code}"]
        return code, ", ".join(names)

    def get_heater_output(self):
        """HTR? -> Loop 1 heater output in percent (no argument on a 340)."""
        return float(self._query('HTR?'))

    def get_heater_status(self):
        """HTRST? -> (code, text)."""
        code = int(float(self._query('HTRST?')))
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    def close(self):
        if self.instrument:
            confirmed = False
            try:
                for attempt in range(3):
                    try:
                        self.heater_off()
                        confirmed = True
                        break
                    except Exception as e:
                        print(f"Warning: Lakeshore 340 heater_off attempt "
                              f"{attempt + 1} failed: {e}")
                        time.sleep(0.5)
                if not confirmed:
                    print("CRITICAL: Lakeshore 340 heater OFF UNCONFIRMED "
                          "during close — TURN OFF HEATER MANUALLY!")
                time.sleep(0.2)
                self.instrument.close()
            except Exception as e:
                print(f"Warning: Issue during Lakeshore shutdown: {e}")
            finally:
                self.instrument = None
            return confirmed
        return True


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
    before the heater is switched on or a ramp is programmed."""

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
    # 0 < v < inf also refuses NaN (C0 = nan drops every WinDETA row)
    # and inf (C0 = 0 or inf: garbage eps).
    if not (0 < diameter_mm < math.inf and 0 < thickness_mm < math.inf):
        raise ValueError(
            "Diameter and thickness must both be positive, finite numbers.")
    d_m = diameter_mm * 1e-3
    t_m = thickness_mm * 1e-3
    area = math.pi * (d_m / 2.0) ** 2
    return EPS0_SI * area / t_m


def compute_c0_from_area(area_mm2, thickness_mm):
    """Geometric (empty-cell) capacitance from electrode AREA, in F.

    For irregular electrodes where the area is known directly.
    C0 = eps0 * A / d, with A in mm^2 (as WinDETA) and d in mm.
    """
    if not (0 < area_mm2 < math.inf and 0 < thickness_mm < math.inf):
        raise ValueError(
            "Area and thickness must both be positive, finite numbers.")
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

    0 < v < inf also refuses NaN and inf: C0 = nan would silently drop
    every WinDETA row of the run, C0 = 0 or inf would write garbage eps.
    """
    if params["geometry_mode"] == "area":
        box, value = "Electrode Area (mm^2)", params["area_mm2"]
    else:
        box, value = "Electrode Diameter (mm)", params["diameter_mm"]
    for name, v in ((box, value),
                    ("Sample Thickness (mm)", params["thickness_mm"])):
        if not 0 < v < math.inf:
            raise ValueError(f"{name} must be a positive, finite number "
                             f"(got {v}).")
    if not (params["save_pica"] or params["save_windeta"]):
        raise ValueError(
            "Tick at least one output format (PICA or WinDETA).")


# Characters Windows refuses in a file name. ':' is worse than refused:
# 'S:1-1000Hz...' silently writes to an NTFS stream of a file called 'S'.
WINDOWS_ILLEGAL_NAME_CHARS = '<>:"/\\|?*'

# Upper bound for 'Delay per Freq (s)': stop_event.wait(inf) raises
# OverflowError on the first sweep, after the heater is already on.
MAX_DELAY_S = 3600.0


def validate_save_location(folder, params):
    """Save-folder and sample-name checks, run before any instrument opens,
    so a bad name is not found only after the 340 loop is enabled and the
    Alpha *RST (or after some .dat files were already written)."""
    if not os.path.isdir(folder):
        raise ValueError(f"Destination folder not found: {folder}. "
                         "Browse to it again.")
    name = params["sample_name"]
    bad = sorted({c for c in name
                  if c in WINDOWS_ILLEGAL_NAME_CHARS or ord(c) < 32})
    if bad:
        raise ValueError(
            f"Sample Name: {' '.join(repr(c) for c in bad)} cannot be used "
            "in a Windows file name.")
    if name != name.rstrip(" ."):
        raise ValueError("Sample Name: a Windows file name cannot end in a "
                         "dot or a space.")
    if params["save_windeta"]:
        try:
            name.encode("cp1252")
        except UnicodeEncodeError as e:
            raise ValueError(
                f"Sample Name: {name[e.start:e.end]!r} cannot be written to "
                "a WinDETA (cp1252) file. Use plain letters, or untick "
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
        # answered. A Stop inside that wait leaves it True, and the shutdown
        # path then sends nothing to the Alpha (it is not a listener yet).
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
        asserted unexpectedly while Lake Shore shares the GPIB bus.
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
        # Set before the write: the Alpha may drop off the bus the moment
        # *RST lands. Cleared only once *IDN? is answered again, so a Stop
        # (StopRequested) out of the waits below leaves it True.
        self._alpha_rebooting = True
        try:
            inst.write("*RST")
        except Exception:
            # The *RST never went out: the Alpha is not resetting.
            self._alpha_rebooting = False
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
            # Still reinitialising after *RST: not a listener, and a fresh
            # *RST already leaves the generator off. Send nothing.
            return
        if self._task_may_be_running:
            if self._exec_tolerant("MBK"):
                self._task_may_be_running = False
        for cmd in ("ACV=0", "ZCONSPL=0"):
            self._exec_tolerant(cmd)

    def release_for_reconnect(self):
        """Safe-state and drop the session WITHOUT *RST. Never raises.

        Used by the reconnect path: close_instrument()'s *RST takes the
        Alpha off the bus for seconds, and the reconnect would then talk
        to it 0.2 s later. initialize_instrument() sends its own *RST and
        waits for the Alpha to rejoin the bus.
        """
        inst = self.instrument
        if inst is None:
            return
        try:
            self.safe_state()
        except Exception as e:
            print(f"  Warning: safe-state before reconnect failed: {e}")
        try:
            inst.close()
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
            # Stop arrived during the *RST rejoin wait. The Alpha is not a
            # listener yet: through 64-bit Keysight VISA every write would
            # hang until the 60 s session timeout. Nothing needs parking -
            # the *RST already left the generator off, and this module never
            # sends DC bias (DCV/DCE), so no bias can be on. Just release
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
                self._alpha_rebooting = False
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
# ===============================================================================


class Combined_Backend:
    """Manages the Lakeshore 340 and the Novocontrol Alpha-AN together."""

    SAFETY_KILL_TEMP_K = 350.0  # Hard safety ceiling
    kill_heater_confirmed = None

    meter = None      # MeterRetry during a run (LINK-RETRY-1)
    _link_stop = None

    def __init__(self):
        self.lakeshore = None
        self.lcr = AlphaAN_Backend()
        self.params = {}
        self.SAFETY_KILL_TEMP_K = 350.0  # Hard safety ceiling
        self.kill_heater_confirmed = None
        self.limits = {}                 # CLIMIT? 1 readback at start
        self.startup_notes = []          # log lines for the GUI console
        self.stop_event = None

    def _check_stop(self):
        """Raise StopRequested once Stop is pressed during initialise."""
        event = self.stop_event
        if event is not None and event.is_set():
            raise StopRequested(
                "Stop pressed while connecting; nothing was started.")

    def initialize_instruments(self, parameters, stop_event=None):
        """Open and set up both instruments. Runs on the worker thread.

        stop_event (the GUI's) is checked between steps and handed to the
        Alpha backend so its *RST / connect waits end early: a Stop here
        raises StopRequested. Nothing in here turns the heater on
        (prepare_loop sends RANGE 0 and RAMP 1,0,0) or programs a ramp.
        """
        self.params = parameters
        self.kill_heater_confirmed = None
        self.last_heater_off_confirmed = None
        self.startup_notes = []
        self.stop_event = stop_event
        self.lcr.stop_event = stop_event
        print("\n--- [Backend] Initializing Instruments ---")
        # Every Alpha setting is checked before a byte reaches either bus.
        validate_alpha_parameters(
            parameters['frequencies'], parameters['acv'],
            parameters['mtm'], parameters['wire_mode'])
        self._check_stop()
        self.lakeshore = Lakeshore340_Backend(parameters['lakeshore_visa'])
        if not self.lakeshore.is_model_340():
            idn = self.lakeshore.idn
            # try/finally: a close() that raises must still drop the
            # reference, or Start's error path would send RANGE to it.
            try:
                self.lakeshore.instrument.close()
            except Exception as e:
                print(f"  Lakeshore session close warning: {e}")
            finally:
                self.lakeshore = None
            raise RuntimeError(
                f"'{parameters['lakeshore_visa']}' answered '{idn}', which is "
                "not a Lake Shore Model 340. Refusing to send 340-only "
                "commands (CSET, RANGE n) to it. Pick the right address.")
        self._check_stop()

        # No *RST (would reset loop/setpoint/ramp on a 340). CSET enables
        # Loop 1 on the chosen input, CMODE 1,1 = Manual PID, CLIMIT? is
        # the 340's over-temperature guard (no TLIMIT on a 340).
        sensor = parameters.get('sensor', 'A')
        cset, cmode, limits = self.lakeshore.prepare_loop(sensor)
        self._check_stop()
        self.limits = limits
        cur = self.lakeshore.MAX_CURRENT_CODES.get(
            limits['max_current'], f"code {limits['max_current']}")
        self.startup_notes.append(
            f"Lakeshore 340: {self.lakeshore.idn}")
        self.startup_notes.append(
            f"Loop 1 enabled on input {cset['input']} (kelvin), Manual PID "
            f"(CMODE? 1 = {cmode}), ramp off, heater RANGE 0. "
            f"CLIMIT? 1: setpoint <= "
            f"{limits['sp_limit']:g} K, max current {cur}, "
            f"max range {limits['max_range']}.")
        too_hot = [k for k in ('start_temp', 'end_temp')
                   if parameters[k] > limits['sp_limit']]
        if too_hot:
            raise ValueError(
                f"{', '.join(too_hot)} above the 340's setpoint limit of "
                f"{limits['sp_limit']:g} K (CLIMIT? 1). Lower the target or "
                "raise the limit in the L340 Direct Control module first.")
        high_code = self.lakeshore.range_code('high')
        if high_code > limits['max_range']:
            raise ValueError(
                f"This program ramps with heater range {high_code} ('high'), "
                f"but the 340's CLIMIT max range is {limits['max_range']}. "
                "Raise it in the L340 Direct Control module first.")
        code, text = self.lakeshore.get_heater_status()
        if code != 0:
            raise RuntimeError(
                f"Heater error HTRST? {code:02d}: {text}. Fix the heater "
                "circuit before starting.")
        self._check_stop()
        # AlphaAN_Backend.initialize_instrument expects keys:
        #   acv, mtm, wire_mode (lcr_visa is opened by connect)
        self.lcr.connect(parameters['lcr_visa'])
        self._check_stop()
        self.lcr.initialize_instrument(parameters)
        self._check_stop()

    def check_safety_kill(self, temperature_k):
        if temperature_k >= self.SAFETY_KILL_TEMP_K:
            heater_off = False
            for attempt in range(3):
                try:
                    self.lakeshore.heater_off()   # RAMP 1,0,0 + RANGE 0
                    heater_off = True
                    break
                except Exception as e:
                    print(f"Kill attempt {attempt+1} failed: {e}")
                    time.sleep(0.5)
            self.kill_heater_confirmed = heater_off
            if heater_off:
                print(f"!!! SAFETY KILL: T={temperature_k:.3f} K. "
                      "Heater OFF.")
            else:
                # Never claim OFF after three failed writes. The cutoff
                # path's close_instruments sends RAMP 1,0,0 + RANGE 0 once
                # more.
                print(f"!!! SAFETY KILL: T={temperature_k:.3f} K. Heater "
                      "NOT CONFIRMED OFF: all 3 RAMP 1,0,0 + RANGE 0 "
                      "attempts failed. Check the Lakeshore 340 NOW.")
            return True
        return False

    def arm_link(self, stop_event, log):
        """LINK-RETRY-1: from here on a lost link is waited for until Stop."""
        self._link_stop = stop_event
        self.meter = MeterRetry(
            "Alpha-AN", log, check=self._restore_meter, idle_s=1.0,
            after_power_cut="it is set up again with the Start settings")
        ls = self.lakeshore
        if getattr(ls, 'instrument', None) is not None:
            ls.instrument = arm_link(ls.instrument, "Lake Shore 340", stop_event.is_set,
                                     True, log, self.meter.recheck,
                                     self.params.get('lakeshore_visa', ''))

    def _meter_answers(self):
        """Raise LinkDown within seconds when the meter is silent. The set-up
        below would wait for its long timeout at every command, with nobody
        watching T and Stop unheard."""
        if self._link_stop is not None and self._link_stop.is_set():
            raise LinkDown("stopped")
        old, probe = self.lcr.instrument, None
        try:
            probe = pyvisa.ResourceManager().open_resource(self.params['lcr_visa'])
            probe.timeout = LINK_PROBE_TIMEOUT_MS
            for name in ("read_termination", "write_termination"):
                if old is not None:
                    setattr(probe, name, getattr(old, name))
            if not str(probe.query("*IDN?")).strip():
                raise LinkDown("empty *IDN? reply")
        except Exception as exc:
            raise LinkDown(f"no answer to *IDN?: {exc}") from exc
        finally:
            if probe is not None:
                try:
                    probe.close()
                except Exception:
                    pass

    def _restore_meter(self):
        """After a gap: set the Alpha-AN up again, as the passive scans do. A
        power cut would leave it measuring with its own defaults."""
        self._meter_answers()
        try:
            self.lcr.release_for_reconnect()
            self.lcr.connect(self.params['lcr_visa'])
            self.lcr.initialize_instrument(self.params)
        except StopRequested:
            raise
        except Exception as exc:
            raise LinkDown(f"set-up failed: {exc}") from exc

    def _one_point(self, f, restarted):
        """lcr.measure_point(f). MeterRetry makes a plain miss of a point
        that may not be used (AlphaRestartCheck), so f is noted here."""
        try:
            return self.lcr.measure_point(f)
        except (AlphaRestarted, AlphaNotChecked):
            restarted.append(f)
            raise

    def measure_frequency_sweep(self, frequencies, delay, stop_event=None):
        """
        Appendix A.1 — CRITICAL:
        Reads Lakeshore temperature INSIDE the frequency loop so every
        single data point is bound to the exact temperature at which it
        was measured.  No cycle-average temperature is computed.

        Each point is (T, f_requested, Zs', Zs'', status, f_actual). The
        requested frequency keys the per-frequency file; f_actual (what
        the Alpha's generator really produced) is used for the conversion.
        """
        sensor = self.params.get('sensor', 'A')
        htr = self.lakeshore.get_heater_output()        # HTR? (no argument)
        htr_status = self.lakeshore.get_heater_status()  # HTRST? once per cycle
        points = []
        tstatus = []          # (RDGST? code, text) parallel to points
        last_valid_temp = None
        killed = False
        consec_invalid = 0
        todo, repeated = list(frequencies), set()
        try:
            for n, f in enumerate(todo, start=1):
                if stop_event is not None and stop_event.is_set():
                    break                     # abort mid-sweep, cleanly
                # Optional settle per point, BEFORE T is read (so T is not
                # 'delay' seconds stale). Stop during it ends the sweep:
                # no extra MST with ACV live after Stop.
                if (delay > 0 and stop_event is not None
                        and stop_event.wait(delay)):
                    break
                # T for THIS point
                try:
                    gaps = gaps_of(getattr(self.lakeshore, 'instrument', None))
                    temp = self.lakeshore.get_temperature(sensor)
                    rdg_code, rdg_text = self.lakeshore.get_reading_status(sensor)
                    if gaps_of(getattr(self.lakeshore, 'instrument', None)) != gaps:
                        temp = self.lakeshore.get_temperature(sensor)      # an outage in between
                except LinkDown:
                    break                 # Stop during an outage: keep the points so far

                # Issue #2: per-point safety kill check
                if temp >= self.SAFETY_KILL_TEMP_K:
                    killed = self.check_safety_kill(temp)
                    points.append(
                        (temp, f, float('nan'), float('nan'), -1, f))
                    tstatus.append((rdg_code, rdg_text))
                    break

                if rdg_code != 0:
                    consec_invalid += 1
                    # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                    # it does not make sense for our setups. A sensor or controller can give bad
                    # readings for a while and then recover, and a stop throws away a good run.
                    # Bad readings are only logged and flagged. While they last the software
                    # cutoff cannot see the temperature, so check the heater if this is logged.
                else:
                    consec_invalid = 0

                restarted = []
                try:
                    R, X, f_act, status, _ref = (
                        self.meter.read(lambda: self._one_point(f, restarted),
                                        (float('nan'), float('nan'), f, -1, None))
                        if self.meter else self._one_point(f, restarted))
                    if restarted and self.meter:
                        # NaN for this point. Set the Alpha up now, so that
                        # T is read after it, and measure the point once more
                        # (once: the cutoffs are checked after the sweep).
                        self.meter.read(lambda: None)
                        if f not in repeated:
                            repeated.add(f)
                            todo.insert(n, f)
                except StopRequested:
                    break
                if status in STATUS_FATAL:
                    raise RuntimeError(
                        f"Alpha-AN status {status} at {f:.6g} Hz: "
                        f"{status_message(status)}. Sweep aborted.")
                points.append((temp, f, R, X, status, f_act))
                tstatus.append((rdg_code, rdg_text))
                if rdg_code == 0:
                    last_valid_temp = temp
        except Exception as exc:
            # Points already measured in this sweep are real data: hand
            # them to the worker with the error so they are still saved
            # (status 6, a refused command or a comm drop mid-sweep would
            # otherwise discard the whole sweep).
            if points:
                exc.partial_cycle = {
                    'heater': htr, 'heater_status': htr_status,
                    'points': points, 'tstatus': tstatus,
                    'last_valid_temp': last_valid_temp, 'killed': killed}
            raise
        return {'heater': htr, 'heater_status': htr_status,
                'points': points, 'tstatus': tstatus,
                'last_valid_temp': last_valid_temp, 'killed': killed}

    def close_instruments(self):
        print("\n--- [Backend] Closing all instrument connections. ---")
        # True/False: did RANGE? read back 0? The GUI must not say "Heater
        # OFF" on a False (same as the LS350 version).
        confirmed = True
        end_link(getattr(self.lakeshore, 'instrument', None))
        try:
            if self.lakeshore:
                confirmed = (self.lakeshore.close() is not False)
        except Exception as e:
            confirmed = False
            print(f"Warning: Issue during Lakeshore close: {e}")
        finally:
            self.last_heater_off_confirmed = confirmed
            self.lcr.close_instrument()
        return confirmed


# ===============================================================================
# FRONT END (GUI)
# ===============================================================================

class Integrated_CT_GUI:
    """
    Main GUI application for Temperature-Dependent Dielectric Measurement.
    Combines Lakeshore 340 temperature control with Alpha-AN
    multi-frequency impedance measurement.
    """

    PROGRAM_VERSION = "1.0"
    LOGO_SIZE = 110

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
            "Alpha-AN & L340: Dielectric vs. Temperature (T-Control) - 64-bit (VISA)")
        self.root.geometry("1600x980")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 880)

        # --- State flags ---
        self.is_running = False
        self.is_stabilizing = False
        self._stopping = False          # re-entrancy guard for stop
        self._close_after_stop = False  # destroy window once worker exits
        self.start_time = None
        self._last_draw_time = 0.0
        self._redraw_interval = 0.25   # seconds; redraw at most ~4×/sec

        # --- Stop Event (Issue #1 Fix) ---
        self.stop_event = threading.Event()
        # Set by the Tk thread once the output files exist after CONNECTED;
        # the worker waits for it before the heater is touched.
        self._files_ready = threading.Event()
        # A connect/initialise failure, shown in a dialog once the stop
        # it triggers has finished (the user is at Start for it).
        self._startup_error = None

        # --- Backend ---
        self.backend = Combined_Backend()
        atexit.register(self.backend.close_instruments)

        # --- File / frequency state ---
        self.file_location_path = ""
        self.frequencies = []
        self.freq_filepaths = {}      # PICA format, {freq: path}
        self.windeta_filepaths = {}   # WinDETA format, {freq: path}
        self.c0_farads = None
        self.plot_freq = None

        # --- Data storage (Appendix A.4: keyed per frequency, bounded) ---
        self.data_storage = {
            'time': deque(maxlen=10000),
            'temperature': deque(maxlen=10000),
            'cp': {},   # {freq: {'T': deque, 'v': deque}}
            'g':  {},   # {freq: {'T': deque, 'v': deque}}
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
        self.root.option_add('*Label.background', self.CLR_BG_DARK)
        self.root.option_add('*Label.foreground', self.CLR_FG_LIGHT)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        # Radiobuttons: geometry toggle on the panel, Y-scale on the graph.
        style.configure('TRadiobutton', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('Graph.TRadiobutton', background=self.CLR_GRAPH_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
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
        for box in (self.wire_combobox, self.plot_freq_cb,
                    self.sensor_combobox, self.lakeshore_cb, self.lcr_cb):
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
              text="Alpha-AN & L340: Dielectric vs. Temperature (T-Control)"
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
            command=lambda: launch_visa_scanner(needed=('Novocontrol Alpha-AN', 'Lakeshore 340'), measurement_active=_is_visa_measurement_active(self)), width=3)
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
            "Program Name: Dielectric vs. Temperature (T-Control)\n"
            "Instruments: Lakeshore 340, Novocontrol Alpha-AN + ZG4\n"
            "Function: MODE=IMP (Zs', Zs''), multi-frequency scan per T point")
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

        # --- Start Temp | End Temp ---
        Label(frame, text="Start Temp (K):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="End Temp (K):").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.entries["Start Temp"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Start Temp"].grid(
            row=r, column=0, padx=(10, 5), pady=(0, 5), sticky='ew')
        self.entries["End Temp"] = Entry(frame, font=self.FONT_BASE)
        self.entries["End Temp"].grid(
            row=r, column=1, padx=(5, 10), pady=(0, 5), sticky='ew')
        r += 1

        # --- Ramp Rate | Safety Cutoff ---
        Label(frame, text="Ramp Rate (K/min):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="Safety Cutoff (K):").grid(
            row=r, column=1, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.entries["Rate"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Rate"].grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        self.entries["Cutoff"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Cutoff"].grid(
            row=r, column=1, padx=(5, 10), pady=(0, 10), sticky='ew')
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
        geom_radios = []
        for text, value in (("Area (mm²)", "area"),
                            ("Diameter (mm)", "diameter")):
            radio = ttk.Radiobutton(
                geom_radio_frame, text=text, value=value,
                variable=self.geom_mode_var,
                command=self._on_geom_mode_change)
            radio.pack(side='left', padx=(10, 0))
            geom_radios.append(radio)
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

        # --- Lakeshore control/sensor input (A, B; C, D need the 3462 card) ---
        Label(frame, text="Lakeshore 340 Input (CSET / KRDG?):").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        r += 1
        self.sensor_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=["A", "B", "C", "D"])
        self.sensor_combobox.set("A")
        self.sensor_combobox.grid(
            row=r, column=0, padx=(10, 5), pady=(0, 10), sticky='ew')
        r += 1

        # --- Lakeshore VISA | Alpha-AN VISA ---
        Label(frame, text="Lakeshore VISA:").grid(
            row=r, column=0, padx=padx_val, pady=pady_val, sticky='w')
        Label(frame, text="Alpha-AN VISA:").grid(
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

        # --- Output formats. Both on by default; at least one required ---
        self.fmt_pica_var = tk.BooleanVar(value=True)
        self.fmt_windeta_var = tk.BooleanVar(value=True)
        fmt_frame = tk.Frame(frame, bg=self.CLR_BG_DARK)
        fmt_frame.grid(
            row=r, column=0, columnspan=2, padx=padx_val,
            pady=(4, 0), sticky='w')
        Label(fmt_frame, text="Save as:").pack(side='left')
        fmt_checks = []
        for text, var in (("PICA format (.dat)", self.fmt_pica_var),
                          ("WinDETA format (.txt)", self.fmt_windeta_var)):
            check = ttk.Checkbutton(fmt_frame, text=text, variable=var)
            check.pack(side='left', padx=(10, 0))
            fmt_checks.append(check)
        r += 1

        # Locked while a run is on: params are frozen at Start, so an edit
        # (or a Browse) mid-run would only make the panel lie about what
        # is being recorded. Live Plot Frequency and Y scale stay live.
        # (widget, state that re-enables it)
        self._run_locked = (
            [(e, 'normal') for e in self.entries.values()]
            + [(self.freq_text, 'normal'), (self.file_button, 'normal')]
            + [(w, 'normal') for w in geom_radios + fmt_checks]
            + [(cb, 'readonly') for cb in (
                self.wire_combobox, self.sensor_combobox,
                self.lakeshore_cb, self.lcr_cb)])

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
        # Banner: the unattended-run replacement for a dialog. Run end,
        # cutoff, errors and heater faults land here (plus log + beep).
        self.status_var = tk.StringVar(value="Idle.")
        Label(frame, textvariable=self.status_var, anchor='w',
              justify='left', wraplength=440,
              bg=self.CLR_BG_DARK, fg=self.CLR_TEXT_DARK,
              font=('Segoe UI', self.FONT_SIZE_BASE, 'bold')).pack(
                  fill='x', padx=5, pady=(5, 0))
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
                            style='Graph.TRadiobutton',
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
        Cs_double_prime = D * Cs  # Fix Issue #7: Physically correct series loss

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
                raise ValueError(f"Frequencies (Hz): {tok!r} is not a "
                                 "number.") from None
            if not (FREQ_HW_MIN <= f <= FREQ_HW_MAX):
                raise ValueError(
                    f"Frequency {f} Hz outside the Alpha-AN range "
                    f"({FREQ_HW_MIN:g} Hz - {FREQ_HW_MAX:g} Hz).")
            freqs.append(f)
        if not freqs:
            raise ValueError("Frequency list is empty.")
        return sorted(set(freqs))

    def _entry_float(self, key, label):
        """float() of one entry box; the error names the box ('30O' in one
        of nine boxes used to say only 'could not convert string to
        float'). NaN and inf are refused too."""
        text = self.entries[key].get()
        try:
            value = float(text)
        except ValueError:
            raise ValueError(f"{label}: {text!r} is not a number.") from None
        if not math.isfinite(value):
            raise ValueError(f"{label}: {text!r} must be a finite number.")
        return value

    def _set_run_inputs_state(self, enabled):
        """Lock (False) or unlock (True) the inputs frozen at Start."""
        for widget, on_state in getattr(self, '_run_locked', ()):
            try:
                widget.config(state=on_state if enabled else 'disabled')
            except tk.TclError:
                pass

    # ==================================================================
    # LOGGING
    # ==================================================================
    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _handle_log_message(self, message):
        self.log(message)

    def _banner(self, message, beep=False):
        """Console line + banner (+ optional beep). Never a dialog: a run
        may be unattended (overnight), so nothing may block on a click."""
        self.log(message)
        self.status_var.set(message)
        if beep:
            try:
                self.root.bell()
            except tk.TclError:
                pass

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
        # Neutral banner while connecting: neither the previous run's
        # outcome nor 'Running.' before anything has started.
        self.status_var.set("Starting...")
        try:
            # --- Parse frequencies ---
            self.frequencies = self._parse_frequencies()

            # --- Gather parameters (errors name the box) ---
            num = self._entry_float
            params = {
                'sample_name':   self.entries["Sample Name"].get(),
                'start_temp':    num("Start Temp", "Start Temp (K)"),
                'end_temp':      num("End Temp", "End Temp (K)"),
                'rate':          num("Rate", "Ramp Rate (K/min)"),
                'cutoff':        num("Cutoff", "Safety Cutoff (K)"),
                'acv':           num("AC Bias", "AC Voltage (Vrms)"),
                'mtm':           num("MTM", "Integration Time (s)"),
                'delay':         num("Delay", "Delay per Freq (s)"),
                'wire_mode':     self.wire_combobox.get(),
                'frequencies':   list(self.frequencies),
                'sensor':        self.sensor_combobox.get() or "A",
                'lakeshore_visa': self._extract_visa(
                                      self.lakeshore_cb.get()),
                'lcr_visa':      self._extract_visa(
                                      self.lcr_cb.get()),
                'geometry_mode': self.geom_mode_var.get(),
                'thickness_mm':  num("Thickness", "Sample Thickness (mm)"),
                'save_pica':     self.fmt_pica_var.get(),
                'save_windeta':  self.fmt_windeta_var.get(),
            }
            geom_value = num("Geometry",
                             "Electrode Area (mm^2)"
                             if params['geometry_mode'] == "area"
                             else "Electrode Diameter (mm)")
            if params['geometry_mode'] == "area":
                params['area_mm2'] = geom_value
            else:
                params['diameter_mm'] = geom_value
            params['temp_program'] = (
                f"Ramp {params['start_temp']} -> {params['end_temp']} K at "
                f"{params['rate']} K/min, cutoff {params['cutoff']} K, "
                f"control input {params['sensor']} "
                f"(Lakeshore 340 at {params['lakeshore_visa']})")

            # --- Validation ---
            if not all([params['sample_name'],
                        params['lakeshore_visa'],
                        params['lcr_visa']]) or not self.file_location_path:
                raise ValueError(
                    "Sample Name, both VISA addresses, and a destination "
                    "folder are required.")
            kill_limit = getattr(
                self.backend, 'SAFETY_KILL_TEMP_K',
                Combined_Backend.SAFETY_KILL_TEMP_K)
            if not (0.0 < params['start_temp'] <
                    params['end_temp'] < params['cutoff'] <= kill_limit):
                raise ValueError(
                    f"Temperatures must satisfy 0 < start < end < cutoff "
                    f"<= {kill_limit:g} K (hard safety ceiling).")
            # Model 340 RAMP accepts 0.1-100 K/min (350: 0.001-100).
            if not (0.1 <= params['rate'] <= 100.0):
                raise ValueError(
                    "Ramp rate must be 0.1-100 K/min on a Model 340.")
            if not (0 <= params['delay'] <= MAX_DELAY_S):
                raise ValueError(
                    f"Delay per Freq (s) must be 0 - {MAX_DELAY_S:g} s.")
            validate_output_settings(params)
            validate_save_location(self.file_location_path, params)
            self.c0_farads = c0_from_params(params)

            # --- Reset plot state (Tk only, before anything is locked) ---
            self.data_storage['time'] = deque(maxlen=10000)
            self.data_storage['temperature'] = deque(maxlen=10000)
            self.data_storage['cp'] = {
                f: {'T': deque(maxlen=10000), 'v': deque(maxlen=10000)} for f in self.frequencies}
            self.data_storage['g'] = {
                f: {'T': deque(maxlen=10000), 'v': deque(maxlen=10000)} for f in self.frequencies}
            self._decade_ylims.clear()  # fresh dataset re-snaps decades

            for line in (self.line_main, self.line_sub1, self.line_sub2):
                line.set_data([], [])
            self.canvas.draw_idle()

            # --- Reset state ---
            # Connect and initialise run on the worker (the *RST rejoin
            # alone can take ~75 s): the window stays live and Stop works.
            # is_stabilizing covers the connect phase for Stop / close.
            self._run_params = params
            self._startup_error = None
            self._last_htr_error = 0
            self.is_stabilizing, self.is_running = True, False
            self.stop_event.clear()  # Issue #1: Clear stop event
            self._files_ready.clear()
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            self.scan_button.config(state='disabled')
            self._set_run_inputs_state(False)
            self.status_var.set("CONNECTING... (Stop is available)")
            self.log("Connecting to the instruments...")

            # --- Launch worker thread ---
            self.measurement_thread = threading.Thread(
                target=self._run_worker, args=(params,), daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)

        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            self.is_stabilizing = self.is_running = False
            # No worker is alive here (checked above), so closing from the
            # Tk thread is safe. Connect/initialise failures arrive later
            # through CONNECT_FAILED; this only guards Start's own steps.
            try:
                self.backend.close_instruments()
            except Exception as close_err:
                self.log(f"WARNING: error closing instruments: {close_err}")
            self._set_run_inputs_state(True)
            self.status_var.set(f"Start failed: {e}")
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

        sample_name = params['sample_name']
        pica = paths_for(sample_name, "_pica_format.dat",
                         params['save_pica'])
        windeta = paths_for(sample_name, "_windeta_format.txt",
                            params['save_windeta'])
        if any(os.path.exists(p)
               for p in list(pica.values()) + list(windeta.values())):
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
        # newline="\r\n" and cp1252: WinDETA exports are CRLF and ANSI
        # (the deg C sign is byte 0xB0), on any OS.
        for f, path in self.windeta_filepaths.items():
            with open(path, 'w', encoding='cp1252', newline='\r\n') as fh:
                for line in windeta_tscan_header_lines(params, f, now):
                    fh.write(line + "\n")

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
        # Issue #1 Fix: Wait for worker to finish before touching VISA.
        # The wait is a non-blocking root.after() poll so the GUI never
        # freezes (was a join(15) that stalled the window on Stop).
        if self._stopping or not (self.is_running or self.is_stabilizing):
            return
        self._stopping = True
        self.is_running, self.is_stabilizing = False, False
        self.stop_event.set()
        self.stop_button.config(state='disabled')
        if from_user:
            self.log("Stop requested; waiting for worker to finish...")

        mtm = self.backend.params.get('mtm', 0.0)
        worst = max((point_timeout_s(f, mtm) for f in self.frequencies),
                    default=SRQ_TIMEOUT_MEASURE_S)
        self._stop_requested_at = time.time()
        self._stop_deadline = self._stop_requested_at + worst + 15.0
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

    def _with_heater_result(self, message):
        """`message` plus what is KNOWN about the heater. "Heater OFF" is
        claimed only after RANGE? has read back 0."""
        backend = getattr(self, 'backend', None)
        kill_ok = getattr(backend, 'kill_heater_confirmed', None)
        close_ok = getattr(backend, 'last_heater_off_confirmed', None)
        if kill_ok is False or close_ok is False:
            return (f"CRITICAL: {message} HEATER OFF NOT CONFIRMED! "
                    "Check the Lakeshore 340 front panel immediately.")
        if close_ok is True:
            return f"{message} Heater OFF (RAMP 1,0,0 + RANGE 0)."
        return f"{message} Turning the heater off..."

    def _end_banner(self, message):
        """Banner for a run that ended by itself. If the worker is still
        finishing, the heater is not off yet: _finalize_stop then repeats
        the message with the result."""
        backend = getattr(self, 'backend', None)
        if getattr(backend, 'last_heater_off_confirmed', None) is None:
            self._pending_end_message = message
        self._banner(self._with_heater_result(message), beep=True)

    def _finalize_stop(self, from_user):
        # Idle from here on, whatever a late worker did to the flags.
        self.is_running = self.is_stabilizing = False
        self.start_button.config(state='normal')
        self.scan_button.config(state='normal')
        self._set_run_inputs_state(True)
        try:
            heater_ok = self.backend.close_instruments() is not False
        except Exception as e:
            heater_ok = False
            self.backend.last_heater_off_confirmed = False
            self.log(f"WARNING: error closing instruments: {e}")
        # Points the worker measured after the pump stopped (Stop pressed
        # mid-sweep) are still in the queue: save them before going idle.
        self._drain_queue_at_stop()
        self._keeper().finish()
        self._stopping = False

        if not heater_ok:
            self._banner(self._with_heater_result("Run ended."), beep=True)

        if self._close_after_stop:
            if not heater_ok:
                # The window is about to go, and the log with it; the
                # operator is here, having just closed it.
                messagebox.showwarning(
                    "HEATER OFF NOT CONFIRMED",
                    "Lake Shore 340 heater OFF could NOT be confirmed!\n"
                    "Turn off the heater manually at the front panel.")
            self.root.destroy()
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
            # No dialog: log + banner + beep (unattended-run policy).
            self._banner(self._with_heater_result(
                "Measurement stopped and instruments disconnected."),
                beep=True)
            return
        pending = getattr(self, '_pending_end_message', None)
        self._pending_end_message = None
        if pending:
            self._banner(self._with_heater_result(pending), beep=True)

    # ==================================================================
    # WORKER THREAD  (Section 7, amended by Appendix A.1)
    # ==================================================================
    def _check_heater_status(self, code_text=None):
        """HTRST? once per poll; a change is logged once (beep + banner).

        Runs in the worker thread; the GUI side receives queue messages.
        No dialog: the run may be unattended.
        """
        if code_text is None:
            code_text = self.backend.lakeshore.get_heater_status()
        code, text = code_text
        if code == self._last_htr_error:
            return
        self._last_htr_error = code
        if code:
            self.data_queue.put(
                f"BANNER:!!! Lakeshore 340 HEATER ERROR: HTRST? = {code} "
                f"({text}). Check the heater leads. !!!")
        else:
            # STATUS: replaces the error banner (no beep), or it would
            # show a cleared fault for the rest of the run.
            self.data_queue.put(
                "STATUS:Running. Lakeshore 340 heater error cleared "
                "(HTRST? = 0).")

    def _run_worker(self, params):
        """Worker thread target: connect + initialise, then the run.

        Only this thread touches the VISA sessions while it is alive.
        Connect/initialise happen here so the Tk thread never blocks on
        them (the Alpha *RST rejoin alone can take ~75 s). Queue messages:
          'CONNECTED'                 -> Tk creates the files, then sets
                                         _files_ready
          ('CONNECT_FAILED', exc)     -> Tk ends the run with ERROR
        A Stop during this phase returns without touching the heater; the
        normal stop path then closes whatever was opened.
        """
        try:
            self.backend.initialize_instruments(params, self.stop_event)
        except Exception as e:
            if isinstance(e, StopRequested) or self.stop_event.is_set():
                self.data_queue.put(
                    "LOG:Stopped while connecting; the heater was not "
                    "switched on and no ramp was programmed.")
                return
            e.pica_traceback = traceback.format_exc()
            self.data_queue.put(('CONNECT_FAILED', e))
            return
        self.data_queue.put('CONNECTED')
        # The heater stays untouched until the Tk thread has the files.
        while not self._files_ready.is_set():
            if self.stop_event.wait(0.1):
                return
        self._measurement_worker()

    def _measurement_worker(self):
        params = self.backend.params
        lakeshore = self.backend.lakeshore
        sensor = params.get('sensor', 'A')
        try:
            if hasattr(self.backend, 'arm_link'):
                self.backend.arm_link(self.stop_event, lambda text: self.data_queue.put(f"LOG:{text}"))
            # --- Stabilization Phase (same 5 K logic as the 350 version) ---
            # The 340 ramps from its CURRENT SETPOINT, so the approach to
            # the start temperature is armed once with start_ramp(), which
            # pins the setpoint to the present temperature first.  It is
            # re-armed only after the heater was switched off (T too high).
            kill_limit = getattr(
                self.backend, 'SAFETY_KILL_TEMP_K',
                Combined_Backend.SAFETY_KILL_TEMP_K)
            approach_armed = False
            consec_invalid = 0
            while self.is_stabilizing and not self.stop_event.is_set():
                current_temp = lakeshore.get_temperature(sensor)
                rdg_code, rdg_text = lakeshore.get_reading_status(sensor)
                self._check_heater_status()
                if current_temp >= kill_limit:
                    self.data_queue.put(
                        f"LOG:!!! SAFETY KILL during stabilization: "
                        f"T={current_temp:.4f} K >= {kill_limit:g} K !!!")
                    self.backend.check_safety_kill(current_temp)
                    self.is_stabilizing = False
                    self.is_running = False
                    self.data_queue.put("CUTOFF")
                    return
                if rdg_code:
                    # A flagged reading (RDGST? != 0) is logged and never
                    # used to decide that the sample has stabilized.
                    consec_invalid += 1
                    self.data_queue.put(
                        f"LOG:Lakeshore 340 RDGST? {sensor} = {rdg_code} "
                        f"({rdg_text}) at {current_temp:.4f} K; sample "
                        f"ignored for the stabilization test "
                        f"({consec_invalid} in a row).")
                    # No stop on repeated bad readings here either: see the note above.
                    self.stop_event.wait(2)
                    continue
                consec_invalid = 0
                self.data_queue.put(
                    f"LOG:Stabilizing... Current: {current_temp:.4f} K "
                    f"(Target: {params['start_temp']} K)")

                if current_temp > params['start_temp'] + 5.0:
                    lakeshore.heater_off()          # RANGE 0 (verified) + RAMP 1,0,0
                    approach_armed = False
                elif not approach_armed:
                    # Pin setpoint and arm ramp FIRST, then enable heater range
                    if not math.isfinite(current_temp):
                        raise RuntimeError(
                            f"Cannot start approach ramp: non-finite temperature {current_temp}.")
                    def start_heating(t_now):
                        lakeshore.start_ramp(params['start_temp'], params['rate'], t_now)
                        lakeshore.set_heater_range('high')
                    current_temp = whole(getattr(lakeshore, 'instrument', None), start_heating,
                                         current_temp, lambda: lakeshore.get_temperature(sensor))
                    approach_armed = True
                    self.data_queue.put(
                        f"LOG:Approach armed from {current_temp:.4f} K "
                        f"(setpoint pinned there first): "
                        f"{params['start_temp']} K at {params['rate']} "
                        f"K/min, RANGE {lakeshore.range_code('high')}.")

                if abs(current_temp - params['start_temp']) < 5.0:
                    self.data_queue.put(
                        f"LOG:Stabilized at {current_temp:.4f} K. "
                        f"Waiting 5s before ramp...")
                    if self.stop_event.wait(5):
                        # Stop during the wait: leave the flags as
                        # stop_measurement set them (never is_running
                        # = True after the run has ended).
                        break
                    self.is_stabilizing = False
                    self.is_running = True
                    break
                self.stop_event.wait(2)

            # --- Ramp Phase ---
            if self.is_running and not self.stop_event.is_set():
                # Pin setpoint and arm ramp FIRST (RAMP 1,0,0 -> SETP T_now ->
                # RAMP 1,1,rate -> SETP end_temp), THEN enable heater range.
                current_temp = lakeshore.get_temperature(sensor)
                if not math.isfinite(current_temp):
                    raise RuntimeError(
                        f"Cannot start ramp: non-finite temperature {current_temp}.")
                if current_temp >= kill_limit:
                    self.data_queue.put(
                        f"LOG:!!! SAFETY KILL before ramp: "
                        f"T={current_temp:.4f} K >= {kill_limit:g} K !!!")
                    self.backend.check_safety_kill(current_temp)
                    self.is_running = False
                    self.data_queue.put("CUTOFF")
                    return
                def start_heating(t_now):
                    lakeshore.start_ramp(params['end_temp'], params['rate'], t_now)
                    lakeshore.set_heater_range('high')
                current_temp = whole(getattr(lakeshore, 'instrument', None), start_heating,
                                     current_temp, lambda: lakeshore.get_temperature(sensor))
                self.data_queue.put(
                    f"LOG:Hardware ramp armed from {current_temp:.4f} K "
                    f"(setpoint pinned there first) towards "
                    f"{params['end_temp']} K at {params['rate']} K/min, "
                    f"RANGE {lakeshore.range_code('high')}.")
                self.start_time = time.time()

            # --- Measurement Loop ---
            # Appendix A.1: measure_frequency_sweep reads T inside the
            # frequency loop so every data point is bound to its own T.
            consec_invalid = 0
            while self.is_running and not self.stop_event.is_set():
                cycle = self.backend.measure_frequency_sweep(
                    self.frequencies, params['delay'], self.stop_event)
                
                if not cycle['points']:
                    break

                elapsed = time.time() - self.start_time
                self.data_queue.put(('CYCLE', cycle, elapsed))
                self._check_heater_status(cycle['heater_status'])

                # Check if the safety kill was triggered
                if cycle.get('killed', False):
                    self.data_queue.put("CUTOFF")
                    break

                # Termination check uses the temperature of the LAST
                # VALID (RDGST? = 0) point measured in this cycle; a cycle
                # with only flagged readings never ends the run.
                last_temp = cycle['last_valid_temp']
                tstatus_list = cycle.get('tstatus')
                if tstatus_list:
                    for _code, _text in tstatus_list:
                        if _code:
                            consec_invalid += 1
                        else:
                            consec_invalid = 0
                elif last_temp is None:
                    consec_invalid += 1
                else:
                    consec_invalid = 0
                # No stop on repeated bad readings here either: see the note above.
                if last_temp is None:
                    continue
                if last_temp >= params['cutoff']:
                    self.data_queue.put("CUTOFF")
                    break
                elif last_temp >= params['end_temp']:
                    self.data_queue.put("COMPLETE")
                    break

        except LinkDown:
            pass                  # Stop during an outage
        except Exception as e:
            e.pica_traceback = traceback.format_exc()
            # Points measured before the error go ahead of it, so the
            # queue pump writes them before the error ends the run.
            self._queue_partial_cycle(e)
            self.data_queue.put(e)

    def _queue_partial_cycle(self, exc):
        """Worker-thread helper: queue the points a sweep measured before
        it raised, so they are written and plotted like a full sweep."""
        cycle = getattr(exc, 'partial_cycle', None)
        if not cycle or not cycle['points']:
            return
        self.data_queue.put(
            f"LOG:Sweep interrupted after {len(cycle['points'])} point(s); "
            "saving the points already measured.")
        elapsed = time.time() - (self.start_time or time.time())
        self.data_queue.put(('CYCLE', cycle, elapsed))

    # ==================================================================
    # QUEUE PROCESSING (main thread)
    # ==================================================================
    def _drain_queue_at_stop(self):
        """Main thread, at stop: the pump stops re-scheduling as soon as
        the run flags drop, so a sweep the worker cut short at Stop (or
        queued just before an error) would sit unread and be lost. Write
        those points to disk now. End-of-run events are already being
        handled by the stop in progress; a late error is only logged."""
        while True:
            try:
                data = self.data_queue.get_nowait()
            except queue.Empty:
                return
            try:
                if isinstance(data, str) and data.startswith("LOG:"):
                    self._handle_log_message(data[4:])
                elif isinstance(data, str) and data.startswith(
                        ("BANNER:", "STATUS:")):
                    self.log(data[7:])
                elif isinstance(data, Exception):
                    tb = getattr(data, 'pica_traceback', repr(data))
                    self.log(f"RUNTIME ERROR (after stop): {tb}")
                elif isinstance(data, tuple) and data[0] == 'CONNECT_FAILED':
                    tb = getattr(data[1], 'pica_traceback', repr(data[1]))
                    self.log(f"ERROR during startup (after stop): {tb}")
                elif isinstance(data, tuple) and data[0] == 'CYCLE':
                    _, cycle, elapsed = data
                    self._process_cycle(cycle, elapsed)
            except Exception:
                self.log("GUI ERROR while saving the last sweep: "
                         f"{traceback.format_exc()}")

    def _process_data_queue(self):
        # Issue #4 Fix: Fully drain the queue before acting on terminal events
        # Every item is handled in its own try: an exception escaping this
        # after() callback would kill the pump for good, and the worker's
        # COMPLETE/CUTOFF would then never be read - no stop, no
        # close_instruments, heater left on at the end temperature.
        terminal = None
        while True:
            try:
                data = self.data_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(data, str) and data == "CONNECTED":
                try:
                    self._on_connected()
                except Exception as exc:
                    # No files, no run: end it through the error path
                    # (heater off, sessions closed).
                    exc.pica_traceback = traceback.format_exc()
                    terminal = exc
                continue
            if isinstance(data, tuple) and data[0] == 'CONNECT_FAILED':
                self._handle_connect_failure(data[1])
                return
            try:
                if isinstance(data, str) and data.startswith("LOG:"):
                    self._handle_log_message(data[4:])
                elif isinstance(data, str) and data.startswith("BANNER:"):
                    self._banner(data[7:], beep=True)
                elif isinstance(data, str) and data.startswith("STATUS:"):
                    self._banner(data[7:])
                elif isinstance(data, str) and data == "CUTOFF":
                    terminal = "CUTOFF"          # defer; keep draining
                elif isinstance(data, str) and data == "COMPLETE":
                    terminal = "COMPLETE"        # defer; keep draining
                elif isinstance(data, Exception):
                    terminal = data
                elif isinstance(data, tuple) and data[0] == 'CYCLE':
                    _, cycle, elapsed = data
                    self._process_cycle(cycle, elapsed)
            except Exception as e:
                self.log("GUI ERROR while handling a sweep (the run "
                         f"continues): {traceback.format_exc()}")
                self._banner(f"GUI error while handling a sweep: {e}. "
                             "The run continues; see the console.",
                             beep=True)

        if terminal is not None:
            try:
                if terminal == "CUTOFF":
                    self._handle_cutoff_event()
                elif terminal == "COMPLETE":
                    self._handle_complete_event()
                else:
                    self._handle_runtime_error(terminal)
            except Exception:
                # The run must still end: heater off, sessions closed.
                self.log("GUI ERROR in the end-of-run handler: "
                         f"{traceback.format_exc()}")
                self.stop_measurement(False)
            return
        if self.is_running or self.is_stabilizing:
            self.root.after(200, self._process_data_queue)

    # ------------------------------------------------------------------
    def _process_cycle(self, cycle, elapsed):
        # Log non-zero status warnings
        for (temp, f, R, X, status, f_act) in cycle['points']:
            if status not in (STATUS_RESULT_VALID, -1):
                self.log(
                    f"WARNING: f={freq_tag(f)} Hz status={status} "
                    f"({status_message(status)}) "
                    f"at T={temp:.3f} K. Point discarded.")

        # Log flagged Lakeshore readings (RDGST? != 0), once per code
        flagged = {}
        for (temp, f, R, X, status, f_act), (code, text) in zip(
                cycle['points'], cycle.get('tstatus', [])):
            if code:
                flagged.setdefault((code, text), []).append(freq_tag(f))
        for (code, text), fs in flagged.items():
            self.log(
                f"WARNING: Lakeshore 340 RDGST? = {code} ({text}) for "
                f"{len(fs)} point(s) (f={fs[0]}..{fs[-1]} Hz); these "
                f"temperatures are not used for the end/cutoff test.")

        last_temp = cycle['points'][-1][0]
        self.log(
            f"Cycle @ t={elapsed:.1f}s | last T={last_temp:.3f} K | "
            f"Htr={cycle['heater']:.1f}%")

        # Appendix A.3: safe per-point file writing
        self._save_cycle_to_files(cycle)

        # Update in-memory storage for plotting
        self._update_data_storage(cycle, elapsed)

        # Redraw plots (throttled)
        self._update_live_plots()

    # ==================================================================
    # Appendix A.3: Safe per-point file writing (open / append / close)
    # ==================================================================
    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _save_cycle_to_files(self, cycle):
        # One file that cannot be written (open in Excel/Origin, which
        # locks it on Windows, or a dropped USB/network folder) only waits
        # by itself: every other file still gets this sweep's points.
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

            # Open, append, flush + fsync, close for every single point: if
            # the program crashes or the power drops mid-experiment, no
            # data already written is lost.
            if f in self.freq_filepaths:
                self._keeper().append(self.freq_filepaths[f], row_str + "\n")

            # WinDETA file: T (deg C), eps' ... phi. The safety-kill NaN
            # row is PICA-only - WinFIT cannot read 'nan'.
            if f in self.windeta_filepaths:
                eps1, eps2 = calculate_eps(f_act, R, X, self.c0_farads)
                tan_d, phi_deg = loss_phase_cp_g(R, X, f_act)[:2]
                vals = (temp, eps1, eps2, tan_d, phi_deg)
                if all(math.isfinite(v) for v in vals):
                    self._keeper().append(
                        self.windeta_filepaths[f], windeta_tscan_row(*vals) + "\n",
                        eol="\r\n", encoding='cp1252')

        waiting = len(self._keeper().waiting)
        if waiting:
            self._banner(
                f"WRITE ERROR: {waiting} file(s) cannot be written now (open in "
                "another program, or the folder is gone). Their rows are kept "
                "and written later; the run continues.", beep=True)

    # ==================================================================
    # DATA STORAGE UPDATE (Appendix A.4: per-frequency keyed)
    # ==================================================================
    def _update_data_storage(self, cycle, elapsed):
        for (temp, f, R, X, status, f_act) in cycle['points']:
            if status not in (STATUS_RESULT_VALID, -1):
                continue
            try:
                calc = self.calculate_impedance_parameters(f_act, R, X)
                cp, g = calc[4], calc[2]
            except Exception:
                cp, g = float('nan'), float('nan')

            self.data_storage['cp'][f]['T'].append(temp)
            self.data_storage['cp'][f]['v'].append(cp)
            self.data_storage['g'][f]['T'].append(temp)
            self.data_storage['g'][f]['v'].append(g)

        self.data_storage['time'].append(elapsed)
        self.data_storage['temperature'].append(cycle['points'][-1][0])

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
                back from log to linear mid-sweep. Any finite value <= 0
                (negative Cp, negative G) keeps auto linear: a log axis
                would silently hide that point.
        Falls back to linear whenever there is no positive finite data.
        Returns True when a log scale was applied."""
        mode = self.y_scale_var.get()
        finite = [v for v in values if isinstance(v, (int, float))
                  and math.isfinite(v)]
        pos = [v for v in finite if v > 0]
        use_log = bool(pos) and mode != 'linear'
        if use_log and mode == 'auto':
            span = math.log10(max(pos)) - math.log10(min(pos))
            use_log = (span >= 1.0  # at least one full decade of data
                       and len(pos) == len(finite))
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

        if temps:
            xlo, xhi = min(temps), max(temps)
            if xhi > xlo:
                pad = (xhi - xlo) * 0.05
                self.ax_main.set_xlim(xlo - pad, xhi + pad)
            else:
                # One temperature (the first sweep of a run): set_xlim
                # has switched x-autoscale off, so without this the
                # previous run's range (or 0-1) would hide the point.
                self.ax_main.set_xlim(xlo - 1.0, xhi + 1.0)

    # ==================================================================
    # EVENT HANDLERS  (identical logic to R-T template)
    # ==================================================================
    # No dialogs here: a run may be unattended, so every end-of-run event
    # is console log + banner + beep.  Heater off (RAMP 1,0,0 + RANGE 0)
    # happens in stop_measurement -> close_instruments -> Lakeshore close.
    def _handle_cutoff_event(self):
        self.log("!!! SAFETY CUTOFF REACHED !!!")
        self._update_live_plots(force=True)
        self.stop_measurement(False)
        heater_confirmed = getattr(
            getattr(self, 'backend', None), 'kill_heater_confirmed', None)
        if heater_confirmed is False:
            msg = ("CRITICAL: Safety cutoff reached — HEATER NOT CONFIRMED "
                   "OFF! Check the Lakeshore 340 immediately.")
            self.log(msg)
            self._banner(msg, beep=True)
        else:
            self._end_banner("Safety cutoff temperature reached.")

    # ------------------------------------------------------------------
    def _handle_complete_event(self):
        self.log("Target temperature reached.")
        self._update_live_plots(force=True)
        self.stop_measurement(False)
        self._end_banner("Measurement complete.")

    # ------------------------------------------------------------------
    def _on_connected(self):
        """Tk thread, on 'CONNECTED': the worker has both instruments set
        up. Create the output files, then let the worker start the run.
        An error here ends the run through the pump's error path."""
        if self.stop_event.is_set() or not self.is_stabilizing:
            return                       # Stop won the race: no files
        params = self._run_params
        for note in self.backend.startup_notes:
            self.log(note)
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

        # T is read between points only: say so when one point can take long.
        slowest = min(self.frequencies, default=1.0)
        if slowest < 0.3:
            wait = point_timeout_s(slowest, self.backend.params.get('mtm', 0.0))
            self.log(f"WARNING: one point at {slowest:g} Hz can take up to "
                     f"{wait / 60.0:.0f} min, and the temperature (400 K stop "
                     "included) is not checked during a point. Set the "
                     "temperature limit on the Lakeshore as well, and stay "
                     "near the setup.")
        self.log("Starting stabilization process...")
        self.status_var.set("Running.")
        self._files_ready.set()

    # ------------------------------------------------------------------
    def _handle_connect_failure(self, exception):
        """Tk thread, on CONNECT_FAILED: end the run cleanly. The stop
        path waits for the worker, closes what was opened, unlocks the
        inputs and re-enables Start; _finalize_stop then shows the Start
        dialog the user expects."""
        tb = getattr(exception, 'pica_traceback', repr(exception))
        self.log(f"ERROR during startup: {tb}")
        self._banner(f"Could not connect/initialise the instruments: "
                     f"{exception}", beep=True)
        self.status_var.set(f"ERROR - could not start: {exception}. "
                            "See console.")
        # Last: the worker has usually exited already, so the stop (and
        # its dialog) can finish inside this call.
        self._startup_error = exception
        self.stop_measurement(False)

    # ------------------------------------------------------------------
    def _handle_runtime_error(self, exception):
        tb = getattr(exception, 'pica_traceback', repr(exception))
        self.log(f"RUNTIME ERROR: {tb}")
        self.stop_measurement(False)
        self._end_banner(f"A critical error occurred: {exception}.")

    # ==================================================================
    # VISA SCAN (identity-aware, for BOTH instruments)
    # ==================================================================
    def _scan_for_visa_instruments(self):
        """
        Identity-aware instrument scan, Alpha-safe. Queries *IDN? with
        EOI-only framing (the Alpha uses no newline terminator; the
        Lakeshore 340 also ends its reply with EOI), auto-selects the
        device reporting Novocontrol/ALPHA for the Alpha combobox (falling
        back to GPIB address 10, the Alpha's address in
        WinALPHA) and the device reporting 'MODEL340' for the Lakeshore
        combobox. A board left not-Controller-In-Charge by
        WinALPHA/WinDETA gets ONE Interface Clear, then the query is
        retried once. Displays 'address  ->  IDN' in both comboboxes.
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
        lakeshore_label = None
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

            label = f"{res}  ->  {idn}"
            found.append(label)
            self.log(f"  {label}")

            # Auto-select the Lakeshore 340 by model, never by the LSCI
            # maker token alone: a 350 on the same bus also answers LSCI.
            if is_model_340_idn(idn) and (
                    lakeshore_label is None
                    or _is_gpib_address(res, LAKESHORE340_ADDRESS_HINT)):
                # First MODEL340 wins, unless a later one sits at the
                # lab's address 19 (hint only; IDN decides membership).
                lakeshore_label = label

            upper = idn.upper()
            if alpha_label is None and (
                    "NOVOCONTROL" in upper or "ALPHA" in upper):
                alpha_label = label
            if (alpha_default is None and res.upper().startswith("GPIB")
                    and f"::{DEFAULT_ALPHA_PAD}::" in res):
                alpha_default = label

        self.lakeshore_cb['values'] = found
        self.lcr_cb['values'] = found

        if lakeshore_label:
            self.lakeshore_cb.set(lakeshore_label)
            self.log("Lakeshore 340 auto-selected.")
        elif found:
            self.lakeshore_cb.set(found[0])
            self.log("WARNING: No Lakeshore 340 (MODEL340) found; "
                     "defaulted to first device. Start will refuse a "
                     "non-340 address.")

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
        else:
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