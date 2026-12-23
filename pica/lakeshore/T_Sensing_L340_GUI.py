"""
Module: T_Sensing_L340_GUI.py
Purpose: Passive temperature monitor for the Lake Shore Model 340.
         Port of T_Sensing_L350_GUI.py to the Model 340 command set.

What is different from the Model 350 version, and why
-----------------------------------------------------
  * RANGE takes no output number on a 340: "RANGE 0" turns the (Loop 1)
    heater off, "RANGE?" reads it back.  The 350 form "RANGE 1,0" is a
    syntax error on a 340.                       (340 manual, printed 9-40)
  * HTR? takes no argument on a 340 and always reports Loop 1 in percent.
                                                 (340 manual, printed 9-33)
  * No *RST at start.  On a 340 "*RST sets controller parameters to
    power-up settings" (printed 9-24): it can change the control loop,
    setpoint and ramp.  A passive monitor has no business doing that.  Only
    *CLS is sent.
  * Heater-off at start is a checkbox, ON by default.  When ticked the
    monitor sends "RANGE 0" once, reads "RANGE?" back and refuses to log if
    the readback is not 0.  When unticked the heater is left exactly as it
    was, like the 350 version.
  * The sensor input is selectable (A or B on a base Model 340; C and D are
    only present with the 3462 dual-input option card).
  * RDGST? is read with every sample.  A non-zero status (invalid, old,
    under/over range, units zero/overrange) is logged with the reading so
    a 0.000 K row in the file is never mistaken for a real reading.
  * Runtime errors do not open a modal dialog.  Unattended runs log, show
    a banner and beep; a dialog would hide the console and block nothing
    useful.

Commands used (all verified against the Model 340 User's Manual, Chapter 9):
  *IDN?          LSCI,MODEL340,<serial>,<firmware>
  *CLS           clear status registers
  RANGE 0        heater off (Loop 1)          RANGE?  -> n
  HTR?           Loop 1 heater output, %      (no argument)
  KRDG? <input>  kelvin reading, +nnn.nnnE+n
  RDGST? <input> reading status bit weighting
"""

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, filedialog, messagebox, scrolledtext, Canvas
import math
import os
import re
import time
import traceback
import threading
import queue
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


# --- Pillow for Logo Image ---
try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# --- Packages for Back end ---
try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False

import runpy
from multiprocessing import Process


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
        plotter_path = os.path.join(
            script_dir,
            "..", "utils", "PlotterUtil_GUI.py")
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
        scanner_path = os.path.join(
            script_dir,
            "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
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


# -------------------------------------------------------------------------------
# --- BACKEND INSTRUMENT CONTROL ---
# -------------------------------------------------------------------------------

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


def _sanitize_filename(name):
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', str(name).strip()).strip('._')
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


class Lakeshore340_Backend:
    """Passive monitor for the Lake Shore Model 340.

    The only command that changes anything is the optional "RANGE 0" sent
    once at start when the operator has asked for the heater to be turned
    off. Everything else is a query.
    """

    MODEL_TOKENS = ("MODEL340", "MODEL 340")

    def __init__(self, visa_address, resource_manager=None):
        self.instrument = None
        self.idn = ""
        rm = resource_manager or pyvisa.ResourceManager()
        inst = rm.open_resource(visa_address)
        try:
            inst.timeout = 10000
            # The 340 answers with <CR><LF> and EOI by default (IEEE command,
            # printed 9-33); '\n' as read terminator is what the curve loader
            # uses on the lab's 340 and it works.
            inst.read_termination = '\n'
            inst.write_termination = '\n'
            self.idn = inst.query('*IDN?').strip()
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            raise
        self.instrument = inst
        print(f"Lakeshore Connected: {self.idn}")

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
        end_link(self.instrument)
        if self.instrument:
            try:
                self.instrument.close()
            except Exception as e:
                print(f"Warning: Issue during Lakeshore shutdown: {e}")
            finally:
                self.instrument = None


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class TempMonitorGUI:
    PROGRAM_VERSION = "1.0"
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    LOGO_FILE_PATH = _pica_logo_path()

    # --- Modern Dark Theme (PICA Standard) ---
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
    FONT_STATUS = ('Segoe UI', 28, 'bold')

    def __init__(self, root):
        self.root = root
        self.root.title("Lakeshore 340 Passive Temperature Monitor")
        try:
            self.root.state('zoomed')  # Launch maximized
        except tk.TclError:
            # 'zoomed' is a Windows-only window state; X11 (including the
            # xvfb display CI runs under) rejects it.
            pass
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1200, 850)

        self.is_running = False
        self.start_time = None
        self.backend = None
        self.file_location_path = ""
        self.data_storage = {'time': [], 'temperature': []}
        self.logo_image = None
        self.data_queue = queue.Queue()
        self._pending_rows = []          # rows a locked data file held back
        self._write_error_logged = False
        self.measurement_thread = None
        self.data_filepath = None
        self._redraw_interval = 0.25
        self._last_plot_draw = 0.0
        self._plot_dirty = False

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
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)

        style.configure(
            'Status.TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD,
            font=self.FONT_STATUS)

        style.configure('TEntry',
                        fieldbackground=self.CLR_GRAPH_BG,
                        foreground=self.CLR_TEXT_DARK,
                        insertcolor=self.CLR_TEXT_DARK,
                        borderwidth=0)
        style.configure(
            'TCombobox',
            fieldbackground=self.CLR_GRAPH_BG,
            foreground=self.CLR_TEXT_DARK,
            arrowcolor=self.CLR_TEXT_DARK,
            selectbackground=self.CLR_ACCENT_GOLD,
            selectforeground=self.CLR_TEXT_DARK)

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
            'TButton', background=[
                ('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD)], foreground=[
                ('active', self.CLR_TEXT_DARK), ('hover', self.CLR_TEXT_DARK)])
        style.configure(
            'Start.TButton',
            font=self.FONT_BASE,
            padding=(10, 9),
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'Start.TButton', background=[
                ('active', '#8AB845'), ('hover', '#8AB845')])
        style.configure(
            'Stop.TButton',
            font=self.FONT_BASE,
            padding=(10, 9),
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT)
        style.map(
            'Stop.TButton', background=[
                ('active', '#D63C2A'), ('hover', '#D63C2A')])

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
        self.create_header()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        left_panel_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)
        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)

        # --- Make the left panel scrollable ---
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
            "<Configure>", lambda e: canvas.configure(
                scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = scrollable_frame

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.create_info_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)
        self.create_status_frame(scrollable_frame)
        self.create_console_frame(scrollable_frame)

        self.create_graph_frame(right_panel)

        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            if content_w > 1:
                target = content_w + 30
            else:
                target = self.LEFT_PANEL_WIDTH
            self.main_pane.sashpos(0, target)
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))

    def create_header(self):
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')

        plotter_button = ttk.Button(
            header_frame,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)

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
            command=lambda: launch_visa_scanner(needed=('Lakeshore 340',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            header_frame,
            text="Passive Temperature Monitor (Lakeshore 340)",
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
            font=self.FONT_BASE).pack(
            side='right',
            padx=20,
            pady=10)

    def create_info_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Information')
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

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 2, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_BG_DARK).grid(
            row=0, column=1, padx=10, pady=(10, 0), sticky='sw')
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_BG_DARK).grid(
            row=1, column=1, padx=10, sticky='nw')

        ttk.Separator(
            frame,
            orient='horizontal').grid(
            row=2, column=1, sticky='ew', padx=10, pady=8)

        details_text = ("Program Name: Temperature Monitor\n"
                        "Instrument: Lakeshore 340 Controller\n"
                        "Inputs: A, B (C, D with 3462 option card)\n"
                        "Only queries are sent, plus one optional RANGE 0.")
        ttk.Label(
            frame,
            text=details_text,
            justify='left').grid(
            row=3, column=0, columnspan=2, padx=15, pady=(0, 10), sticky='w')

    def create_input_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Experiment Parameters')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(0, weight=1)

        self.entries = {}
        pady_val = (5, 5)

        Label(
            frame,
            text="Log File Name:").grid(
            row=0, column=0, columnspan=2, padx=10, pady=pady_val, sticky='w')
        self.entries["Sample Name"] = ttk.Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=1, column=0, columnspan=2, padx=10, pady=(0, 10), sticky='ew')

        ttk.Label(
            frame,
            text="Logging Delay (s):").grid(
            row=2, column=0, padx=10, pady=pady_val, sticky='w')
        self.entries["Delay"] = ttk.Entry(frame, font=self.FONT_BASE)
        self.entries["Delay"].grid(
            row=3, column=0, padx=10, pady=(0, 5), sticky='ew')
        self.entries["Delay"].insert(0, "1.0")

        ttk.Label(
            frame,
            text="Sensor Input:").grid(
            row=4, column=0, padx=10, pady=pady_val, sticky='w')
        self.sensor_var = tk.StringVar(value='A')
        self.sensor_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            textvariable=self.sensor_var, values=['A', 'B', 'C', 'D'])
        self.sensor_cb.grid(row=5, column=0, padx=10, pady=(0, 5), sticky='ew')

        # Heater-off at start. ON by default: a passive monitor is normally
        # started on a system that should be drifting freely, and the 340
        # keeps whatever heater range was last set through the keypad.
        self.heater_off_var = tk.BooleanVar(value=True)
        self.heater_off_cb = ttk.Checkbutton(
            frame,
            text="Turn heater OFF at start (RANGE 0, verified with RANGE?)",
            variable=self.heater_off_var)
        self.heater_off_cb.grid(
            row=6, column=0, padx=10, pady=(4, 6), sticky='w')

        ttk.Label(
            frame,
            text="Lakeshore VISA:").grid(
            row=7, column=0, padx=10, pady=pady_val, sticky='w')
        self.lakeshore_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.lakeshore_cb.grid(
            row=8, column=0, padx=10, pady=(0, 10), sticky='ew')

        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self._scan_for_visa_instruments)
        self.scan_button.grid(row=9, column=0, padx=10, pady=4, sticky='ew')
        self.file_button = ttk.Button(
            frame,
            text="Browse Save Location...",
            command=self._browse_file_location)
        self.file_button.grid(row=10, column=0, padx=10, pady=4, sticky='ew')

        control_frame = ttk.Frame(frame)
        control_frame.grid(row=11, column=0, padx=10, pady=(10, 10), sticky='ew')
        control_frame.columnconfigure(0, weight=1)
        control_frame.columnconfigure(1, weight=1)

        self.start_button = ttk.Button(
            control_frame,
            text="Start Logging",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(row=0, column=0, sticky='ew', padx=(0, 5))
        self.stop_button = ttk.Button(
            control_frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(row=0, column=1, sticky='ew', padx=(5, 0))

    def create_status_frame(self, parent):
        """Creates the frame for displaying live temperature."""
        frame = ttk.LabelFrame(parent, text='Live Status')
        frame.pack(pady=5, padx=10, fill='x')

        status_inner_frame = ttk.Frame(frame, style='TFrame')
        status_inner_frame.pack(fill='x', expand=True, padx=5, pady=5)

        self.temp_label_var = tk.StringVar(value="--.---- K")
        status_label = ttk.Label(
            status_inner_frame,
            textvariable=self.temp_label_var,
            style='Status.TLabel',
            anchor='center',
            padding=(0, 10))
        status_label.pack(pady=10, fill='x')

        # Small line under the big number: heater range / heater % / reading
        # status.  This is where an unattended operator sees that the
        # heater really is off, or that the sensor is out of range.
        self.sub_status_var = tk.StringVar(value="Heater: --   Output: --")
        ttk.Label(
            status_inner_frame,
            textvariable=self.sub_status_var,
            anchor='center').pack(fill='x', pady=(0, 6))

    def create_console_frame(self, parent):
        frame = ttk.LabelFrame(
            parent,
            text='Console Output',
            style='TLabelframe')
        frame.pack(pady=5, padx=10, fill='x', expand=True)
        self.console_widget = scrolledtext.ScrolledText(
            frame,
            state='disabled',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap='word',
            bd=0,
            relief='flat')
        self.console_widget.pack(pady=5, padx=5, fill='both', expand=True)
        self.log(
            "Console initialized. Configure parameters and scan for instruments.")
        if not PYVISA_AVAILABLE:
            self.log("CRITICAL: PyVISA not found.")
        return frame

    def create_graph_frame(self, parent):
        graph_container = ttk.LabelFrame(parent, text='Live Graph')
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)

        self.figure = Figure(figsize=(8, 8), dpi=100,
                             facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)

        self.ax_main = self.figure.add_subplot(1, 1, 1)
        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=3, linestyle='-')
        self.ax_main.set_title("Temperature vs. Time", fontweight='bold')
        self.ax_main.set_xlabel("Elapsed Time (s)")
        self.ax_main.set_ylabel("Temperature (K)")
        self.ax_main.grid(True, linestyle='--', alpha=0.6)

        self.figure.tight_layout(pad=3.0)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _beep(self):
        try:
            self.root.bell()
        except Exception:
            pass

    def start_measurement(self):
        worker = getattr(self, 'measurement_thread', None)
        if worker is not None and worker.is_alive():
            self.log("Previous worker is still shutting down; please wait.")
            return
        try:
            params = {
                'sample_name': self.entries["Sample Name"].get().strip(),
                'delay': float(self.entries["Delay"].get()),
                'lakeshore_visa': self.lakeshore_cb.get(),
                'sensor': self.sensor_var.get(),
                'heater_off': bool(self.heater_off_var.get()),
            }
            if (not params['sample_name'] or not params['lakeshore_visa']
                    or not self.file_location_path):
                raise ValueError(
                    "Log file name, VISA address and save location are required.")
            if not (math.isfinite(params['delay']) and params['delay'] > 0):
                raise ValueError("Logging delay must be a finite positive number.")

            self.backend = Lakeshore340_Backend(params['lakeshore_visa'])
            self.log(f"Connected: {self.backend.idn}")
            if not self.backend.is_model_340():
                raise RuntimeError(
                    f"'{params['lakeshore_visa']}' answered '{self.backend.idn}', "
                    "which is not a Lake Shore Model 340. Refusing to send "
                    "RANGE 0 to an unknown instrument. Pick the right address.")

            rng = self.backend.configure_for_monitoring(
                heater_off=params['heater_off'])
            if params['heater_off']:
                self.log("Heater turned OFF (RANGE 0 sent, RANGE? = 0).")
            else:
                self.log(f"Heater left as found: RANGE? = {rng} "
                         f"({'off' if rng == 0 else 'ON'}).")
            self.log(f"Backend initialized for: {params['sample_name']} "
                     f"(input {params['sensor']})")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_name = _sanitize_filename(params['sample_name'])
            file_name = f"{safe_name}_{ts}_Temp_passive.dat"
            self.data_filepath = os.path.join(
                self.file_location_path, file_name)

            with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([f"# Log File: {params['sample_name']}"])
                writer.writerow([f"# Instrument: {self.backend.idn}"])
                writer.writerow([f"# Sensor input: {params['sensor']}; "
                                 f"heater at start: "
                                 f"{'turned off' if params['heater_off'] else 'unchanged'}"])
                writer.writerow(
                    ["Timestamp", "Elapsed Time (s)", "Temperature (K)",
                     "Heater Output (%)", "Reading Status"])
                f.flush()
                os.fsync(f.fileno())
            self.log(
                f"Output file created: {os.path.basename(self.data_filepath)}")

            self.params = params
            self._stop_event = threading.Event()
            # A new queue for every run, so that a reading left over from
            # the last one cannot land in this run's file.
            self.data_queue = queue.Queue()
            self._pending_rows = []
            self._write_error_logged = False
            self.is_running = True
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            self.heater_off_cb.config(state='disabled')
            self.sensor_cb.config(state='disabled')
            for key in self.data_storage:
                self.data_storage[key].clear()
            self.line_main.set_data([], [])
            self.ax_main.set_title(
                f"Temperature Log: {params['sample_name']}",
                fontweight='bold')
            self._last_plot_draw = 0.0
            self._plot_dirty = False
            self.canvas.draw_idle()

            self.log("Starting passive data logging...")
            self.start_time = time.time()

            self.measurement_thread = threading.Thread(
                target=self._measurement_worker, daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)

        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            # Start is an attended action, so a dialog is acceptable here.
            messagebox.showerror(
                "Initialization Error",
                f"Could not start logging.\n{e}")
            if self.backend:
                self.backend.close()
                self.backend = None

    def stop_measurement(self, reason="Measurement stopped by user."):
        if self.is_running:
            self.is_running = False
            stop_event = getattr(self, '_stop_event', None)
            if stop_event is not None:
                stop_event.set()
            worker = getattr(self, 'measurement_thread', None)
            if worker is not None and worker.is_alive() and worker is not threading.current_thread():
                worker.join(timeout=12.0)
            if getattr(self, '_plot_dirty', False):
                self._refresh_plot(force=True)
            self.log(reason)
            self.stop_button.config(state='disabled')
            if worker is not None and worker.is_alive():
                self.log("WARN: worker still waiting on VISA; deferring disconnect until it exits.")
                if hasattr(self, 'root'):
                    self.root.after(200, self._finalize_stop_when_worker_exits)
                return
            self._finalize_stopped_state()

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

    def _finalize_stopped_state(self):
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        self.heater_off_cb.config(state='normal')
        self.sensor_cb.config(state='readonly')
        if self.backend:
            self.backend.close()
            self.backend = None
        # The worker has gone: save what it still queued (not running any
        # more, so this does not schedule itself again).
        try:
            self._process_data_queue()
            self._rescue_pending_rows()
        except Exception as e:
            self.log(f"WARN: the last reading was not saved: {e}")
        # No dialog here: an unattended run must not end behind a modal.
        self.log("Logging stopped and instrument disconnected. "
                 "Heater state was not touched at stop.")

    def _finalize_stop_when_worker_exits(self):
        worker = getattr(self, 'measurement_thread', None)
        if worker is not None and worker.is_alive():
            if hasattr(self, 'root'):
                self.root.after(200, self._finalize_stop_when_worker_exits)
            return
        self._finalize_stopped_state()

    def _measurement_worker(self):
        """Worker thread for handling blocking instrument calls."""
        delay_s = self.params['delay']
        sensor = self.params['sensor']
        stop_event = getattr(self, '_stop_event', None)
        link = None
        if getattr(self.backend, 'instrument', None) is not None:
            # LINK-RETRY-1: a lost link is waited for until Stop.
            link = self.backend.instrument = arm_link(
                self.backend.instrument, "Lake Shore 340",
                lambda: not self.is_running or (stop_event is not None and stop_event.is_set()),
                True, lambda text: self.data_queue.put(f"LOG:{text}"))
        while self.is_running:
            try:
                gaps = gaps_of(link)
                temp = self.backend.get_temperature(sensor)
                status = self.backend.get_reading_status(sensor)
                htr = self.backend.get_heater_output()
                if gaps_of(link) != gaps:
                    continue      # an outage in the middle: read T again
                elapsed = time.time() - self.start_time
                self.data_queue.put((elapsed, temp, htr, status))
                if stop_event is not None:
                    stop_event.wait(delay_s)
                else:
                    time.sleep(delay_s)
            except LinkDown:
                break             # Stop during an outage
            except Exception as e:
                if self.is_running:
                    self.data_queue.put(e)
                break

    def _process_data_queue(self):
        """Processes data from the worker thread to update the GUI."""
        try:
            while not self.data_queue.empty():
                data = self.data_queue.get_nowait()
                if isinstance(data, str):
                    self.log(data[4:])
                    continue
                if isinstance(data, Exception):
                    self.log(f"RUNTIME ERROR in worker thread: {data!r}")
                    self.temp_label_var.set("ERROR")
                    self.sub_status_var.set("Worker stopped. See console.")
                    self._beep()
                    self.stop_measurement(
                        reason="Logging stopped after a communication error.")
                    return

                elapsed, temp, htr, status = data
                status_text = describe_reading_status(status)
                self.temp_label_var.set(f"{temp:.4f} K")
                self.sub_status_var.set(
                    f"Heater output: {htr:.1f} %   "
                    f"Reading: {'OK' if not status_text else status_text}")
                if status_text:
                    self.log(f"T:{temp:.3f} K   [RDGST {status}: {status_text}]")
                else:
                    self.log(f"T:{temp:.3f} K")

                self._write_row([datetime.now().strftime(
                    '%Y-%m-%d %H:%M:%S'), f"{elapsed:.2f}", f"{temp:.4f}",
                    f"{htr:.1f}", status])

                self.data_storage['time'].append(elapsed)
                self.data_storage['temperature'].append(temp)

                self._refresh_plot()

        except queue.Empty:
            pass
        finally:
            if self.is_running:
                self.root.after(200, self._process_data_queue)

    def _refresh_plot(self, force=False):
        now = time.monotonic()
        last = getattr(self, '_last_plot_draw', 0.0)
        interval = getattr(self, '_redraw_interval', 0.25)
        if not force and last != 0.0 and (now - last) < interval:
            self._plot_dirty = True
            if not getattr(self, '_plot_flush_id', None) and hasattr(self, 'root'):
                delay_ms = max(1, int((interval - (now - last)) * 1000) + 5)
                try:
                    self._plot_flush_id = self.root.after(
                        delay_ms, self._flush_pending_plot)
                except Exception:
                    pass
            return
        self.line_main.set_data(
            self.data_storage['time'],
            self.data_storage['temperature'])
        self.ax_main.relim()
        self.ax_main.autoscale_view()
        self.canvas.draw_idle()
        self._last_plot_draw = now
        self._plot_dirty = False
        self._plot_flush_id = None

    def _flush_pending_plot(self):
        self._plot_flush_id = None
        if getattr(self, '_plot_dirty', False):
            self._refresh_plot(force=True)

    def _scan_for_visa_instruments(self):
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA not installed.")
            return
        try:
            rm = pyvisa.ResourceManager()
            self.log("Scanning for VISA instruments...")
            resources = rm.list_resources()
            if resources:
                self.log(f"Found: {resources}")
                self.lakeshore_cb['values'] = resources
                # Nothing is probed. The lab's 340 is set to address 19
                # (3 Sep 2026; 12 is shared by the 350, the Cryocon and the
                # 6221), so ::19:: is pre-selected when present. Any other
                # address can still be picked by hand.
                preferred = [r for r in resources if _is_gpib_address(r, LAKESHORE340_ADDRESS_HINT)]
                if preferred:
                    self.lakeshore_cb.set(preferred[0])
                elif len(resources) == 1:
                    self.lakeshore_cb.set(resources[0])
            else:
                self.log("No VISA instruments found.")
        except Exception as e:
            self.log(f"ERROR during VISA scan: {e}")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        worker = getattr(self, 'measurement_thread', None)
        if self.is_running or (worker is not None and worker.is_alive()):
            if messagebox.askyesno("Exit",
                                   "Measurement running. Stop and exit?"):
                self.stop_measurement()
                # A worker still blocked in a read puts the final save off,
                # and the window will not be there for it.
                try:
                    self._process_data_queue()
                    self._rescue_pending_rows()
                except Exception as e:
                    self.log(f"WARN: the last reading was not saved: {e}")
                self.root.destroy()
        else:
            if self.backend:
                self.backend.close()
                self.backend = None
            self.root.destroy()


def main():
    root = tk.Tk()
    TempMonitorGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
