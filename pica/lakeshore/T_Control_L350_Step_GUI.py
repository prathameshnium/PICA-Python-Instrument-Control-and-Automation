"""
Module: T_Control_L350_Step_GUI.py
Purpose: GUI module for T Control L350 Step Measurement GUI (Threaded & Multi-plot).

CHANGELOG (this revision):
  1. Plot: added user-adjustable X-axis minimum + window-scoped Y auto-scaling.
  2. UI: added large live-temperature readout; fixed left-panel default sizing.
  3. Dynamic step management: sequence can be edited (add/remove) while running.
  4. Bug fixes: pad-lock buttons now stay usable during a run; stabilization now
     requires a continuous dwell (timer + consecutive in-band samples) instead of
     declaring "stable" on the first sample that clips the tolerance band.
"""

# AUDIT-FIX-2026-12-22: FINAL-B-003 (ramp pinning & command order), FINAL-B-022 (heater range parsing & persistence)

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, Canvas
import os
import math
import time
import traceback
import threading
import queue
from datetime import datetime
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib as mpl
import runpy
from multiprocessing import Process
import csv
import platform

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


# --- Optional Packages ---
# A module-level `import winsound` (try/except ImportError) was removed from
# here on 31 Oct 2026 as redundant: it was never used, because _beep()._ring()
# imports winsound itself, on Windows only, inside an except Exception.
try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    import pyvisa
except ImportError:
    pyvisa = None


def run_script_process(script_path, argv=None):
    """Wrapper function to execute a script using runpy in its own directory."""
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
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        plotter_path = os.path.join(script_dir, "..", "utils", "PlotterUtil_GUI.py")
        if not os.path.exists(plotter_path):
            messagebox.showerror(
                "File Not Found", f"Plotter utility not found at:\n{plotter_path}"
            )
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(script_dir, "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found", f"GPIB Scanner not found at:\n{scanner_path}"
            )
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


class Lakeshore_Backend:
    MODEL_TOKENS = ("MODEL350", "MODEL 350")
    HEATER_ERRORS = {
        0: "No error",
        1: "Heater open load",
        2: "Heater short (Output 1) / compliance (Output 2)",
    }
    RDGST_BITS = (
        (1, "invalid reading"), (16, "temp underrange"), (32, "temp overrange"),
        (64, "sensor units zero"), (128, "sensor units overrange"),
    )

    def __init__(self):
        self.lakeshore = None
        self.idn = ""
        self.heater_off_confirmed = True
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"Could not initialize VISA: {e}")
                self.rm = None
        else:
            self.rm = None

    def is_model_350(self):
        idn = str(getattr(self, "idn", "")).upper().replace(" ", "")
        return any(tok.replace(" ", "") in idn for tok in self.MODEL_TOKENS)

    def connect(self, visa_address):
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        inst = self.rm.open_resource(visa_address)
        try:
            inst.timeout = 10000
            inst.write("*CLS")  # clear status once; do NOT *RST mid-run
            idn = inst.query("*IDN?").strip()
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            raise
        norm = idn.upper().replace(" ", "")
        if not any(tok.replace(" ", "") in norm for tok in self.MODEL_TOKENS):
            try:
                inst.close()
            except Exception:
                pass
            raise RuntimeError(
                f"'{idn}' is not a Lake Shore Model 350. Refusing to send "
                "Model 350 commands (RANGE 1,n / HTR? 1) to a different instrument."
            )
        self.lakeshore = inst
        self.idn = idn
        return idn

    @staticmethod
    def range_code(heater_range):
        """Parse heater range code (0-5) from int, '5 (Max)', or label ('High')."""
        if isinstance(heater_range, bool):
            raise ValueError(f"Heater range must be 0-5. Got: {heater_range}")
        try:
            code = int(str(heater_range).split()[0])
            if 0 <= code <= 5:
                return code
        except (ValueError, TypeError, IndexError):
            pass
        range_map = {"off": 0, "low": 2, "medium": 4, "high": 5}
        key = str(heater_range).strip().lower()
        if key in range_map:
            return range_map[key]
        raise ValueError(f"Heater range must be 0-5. Got: {heater_range}")

    def get_temperature(self):
        return float(self.lakeshore.query("KRDG? A").strip())

    def configure_ramp(self, setpoint, rate, heater_range, current_temperature=None):
        """Validate rate & range first, then disable ramp, pin setpoint to now,
        enable heater range, arm ramp, and write target setpoint."""
        rate = float(rate)
        if not (math.isfinite(rate) and 0.001 <= rate <= 100.0):
            raise ValueError(
                f"Ramp rate must be 0.001-100 K/min on a Model 350, got {rate}"
            )
        range_code = self.range_code(heater_range)
        if current_temperature is None:
            current_temperature = self.get_temperature()
        current_temperature = float(current_temperature)
        if not (math.isfinite(current_temperature) and current_temperature > 0.0):
            raise RuntimeError(
                f"Invalid current temperature {current_temperature} K; "
                "refusing to start ramp."
            )
        self.lakeshore.write("RAMP 1,0,0")
        self.lakeshore.write(f"SETP 1,{current_temperature:.3f}")
        time.sleep(0.2)
        self.set_heater_range(1, range_code)  # heater on only after setpoint is pinned
        self.lakeshore.write(f"RAMP 1,1,{rate}")  # enable ramp FIRST
        time.sleep(0.1)
        self.lakeshore.write(f"SETP 1,{setpoint}")  # now the change is ramped

    def set_ramp_rate(self, rate):
        rate = float(rate)
        if not (math.isfinite(rate) and 0.001 <= rate <= 100.0):
            raise ValueError(
                f"Ramp rate must be 0.001-100 K/min on a Model 350, got {rate}"
            )
        self.lakeshore.write(f"RAMP 1,1,{rate}")

    def set_heater_range(self, output, heater_range):
        """Set heater range from string ('High', '5 (Max)') or number (5)."""
        range_code = self.range_code(heater_range)
        self.lakeshore.write(f"RANGE {output},{range_code}")

    def get_reading_status(self, sensor="A"):
        code = int(float(self.lakeshore.query(f"RDGST? {sensor}").strip()))
        return ", ".join(n for bit, n in self.RDGST_BITS if code & bit)

    def get_heater_status(self, output=1):
        code = int(float(self.lakeshore.query(f"HTRST? {output}").strip()))
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    def get_status(self):
        temp = float(self.lakeshore.query("KRDG? A").strip())
        resistance = float(self.lakeshore.query("SRDG? A").strip())
        htr_output = float(self.lakeshore.query("HTR? 1").strip())
        return temp, resistance, htr_output

    def stop_ramp(self):
        """Turn heater OFF first (RANGE 1,0 with retry + RANGE? 1 verify),
        then disable RAMP (RAMP 1,0,0). Returns True iff heater-off confirmed."""
        if not self.lakeshore:
            self.heater_off_confirmed = False
            return False
        confirmed = False
        for attempt in range(2):
            try:
                self.lakeshore.write("RANGE 1,0")
                time.sleep(0.1)
                rb = int(float(self.lakeshore.query("RANGE? 1").strip()))
                if rb == 0:
                    confirmed = True
                    break
                print(f"  Warning: RANGE? 1 read back {rb} (expected 0).")
            except Exception as e:
                print(f"  Warning: RANGE 1,0 attempt {attempt + 1} failed: {e}")
            if attempt == 0:
                try:
                    if hasattr(self.lakeshore, "clear"):
                        self.lakeshore.clear()
                except Exception:
                    pass
                time.sleep(0.1)
        try:
            self.lakeshore.write("RAMP 1,0,0")
        except Exception as e:
            print(f"  Warning: RAMP 1,0,0 failed. {e}")
        self.heater_off_confirmed = confirmed
        if confirmed:
            print("  Lakeshore ramp stopped and heater confirmed OFF.")
        else:
            print("  CRITICAL WARNING: Could NOT confirm heater is OFF!")
        return confirmed

    def shutdown(self):
        confirmed = True
        end_link(self.lakeshore)
        if self.lakeshore:
            try:
                confirmed = self.stop_ramp()
                self.lakeshore.close()
            except Exception as e:
                print(f"  Warning: Error during Lakeshore shutdown. {e}")
                confirmed = False
            finally:
                self.lakeshore = None
        return confirmed

    def set_pid(self, output, p, i, d):
        """Set PID values for the given output (1 or 2)."""
        p, i, d = float(p), float(i), float(d)
        if not (all(math.isfinite(v) for v in (p, i, d))
                and 0 <= p <= 9999 and 0 <= i <= 1000 and 0 <= d <= 200):
            raise ValueError("PID values out of range.")
        self.lakeshore.write(f"PID {output},{p},{i},{d}")

    def get_pid(self, output):
        """Query current PID values. Returns (P, I, D) as floats."""
        resp = self.lakeshore.query(f"PID? {output}")
        parts = resp.split(",")
        return float(parts[0]), float(parts[1]), float(parts[2])


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------

class TempControlGUI:
    PROGRAM_VERSION = "9.4-Step"
    DEFAULT_MAX_TEMP_K = 340.0
    CLR_BG_DARK = "#B8A392"
    CLR_HEADER = "#E5DCD3"
    CLR_FG_LIGHT = "#2C2825"
    CLR_FRAME_BG = "#E5DCD3"
    CLR_INPUT_BG = "#F4EFEA"
    CLR_TEXT_DARK = "#1A1A1A"
    CLR_ACCENT_GREEN = "#8AB845"
    CLR_ACCENT_RED = "#BA6B5E"
    CLR_ACCENT_GOLD = "#B68B6E"
    CLR_STABLE_WAIT = "#D4A373"
    CLR_CONSOLE_BG = "#E5DCD3"
    CLR_GRAPH_BG = "#F4EFEA"
    FONT_BASE = ("Segoe UI", 10)
    FONT_TITLE = ("Segoe UI", 12, "bold")
    FONT_CONSOLE = ("Consolas", 9)

    LEFT_PANEL_WIDTH = 540  # default sash position so the left panel starts fully visible

    def __init__(self, root):
        self.root = root
        self.root.title(
            f"Lakeshore 350 Step Sequence Control v{self.PROGRAM_VERSION}"
        )
        self.root.geometry("1450x850")
        self.root.minsize(1200, 750)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.is_running = False
        self.measurement_thread = None
        self.gui_queue = queue.Queue()
        self.proceed_event = threading.Event()
        self._stop_event = threading.Event()

        self.logo_image = None
        self.backend = Lakeshore_Backend()

        self.data_storage = {
            "time": [],
            "temperature": [],
            "target": [],
            "resistance": [],
            "heater": [],
        }

        # --- Live update flags (set by GUI, consumed by worker) ---
        self.live_heater_update = None
        self.live_param_update = None
        self.live_pid_update = None

        # --- Dynamic step-sequence state (feature 3) ---
        # setpoint_floats is now the single "live" source of truth for the
        # sequence, mutated by the GUI thread and read by the worker thread
        # under setpoint_lock. current_step_index marks how far the worker
        # has progressed so completed/active steps can't be edited away.
        self.setpoint_lock = threading.Lock()
        self.setpoint_floats = []
        self.current_step_index = 0

        # --- PID Presets ---
        self.PID_PRESETS = {
            "Slow (P=0.5, I=4, D=0)": (0.5, 4.0, 0),
            "Medium (P=20, I=15, D=0)": (20.0, 15.0, 0),
            "Fast (P=50, I=20, D=0)": (50.0, 20.0, 0),
        }

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            ".",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.configure("TFrame", background=self.CLR_BG_DARK)
        style.configure("TPanedWindow", background=self.CLR_BG_DARK)
        style.configure(
            "TLabel", background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT
        )
        style.configure("Header.TLabel", background=self.CLR_HEADER)

        style.configure(
            "TButton",
            font=self.FONT_BASE,
            padding=(8, 6),
            foreground=self.CLR_TEXT_DARK,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor="none",
        )
        style.map(
            "TButton",
            background=[("active", self.CLR_ACCENT_GOLD), ("hover", self.CLR_ACCENT_GOLD)],
        )

        style.configure("Start.TButton", background=self.CLR_ACCENT_GREEN)
        style.configure(
            "Stop.TButton", background=self.CLR_ACCENT_RED, foreground=self.CLR_FRAME_BG
        )
        style.configure(
            "Proceed.TButton",
            font=("Segoe UI", 12, "bold"),
            background=self.CLR_ACCENT_GREEN,
        )

        style.configure(
            "TLabelframe", background=self.CLR_FRAME_BG, bordercolor="#BA6B5E"
        )
        style.configure(
            "TLabelframe.Label",
            background=self.CLR_FRAME_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE,
        )
        style.configure(
            "TEntry", fieldbackground=self.CLR_GRAPH_BG, foreground=self.CLR_TEXT_DARK
        )

        mpl.rcParams.update(
            {
                "font.family": "Segoe UI",
                "font.size": 10,
                "axes.titlesize": 12,
                "axes.labelsize": 11,
            }
        )

    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side="top", fill="x")
        font_title_main = ("Segoe UI", self.FONT_BASE[1] + 4, "bold")
        ttk.Label(
            header,
            text="Lakeshore 350 Step Measurement Sequence Utility",
            style="Header.TLabel",
            font=font_title_main,
            foreground=self.CLR_ACCENT_GOLD,
        ).pack(side="left", padx=20, pady=10)

        ttk.Button(
            header, text="📈", command=launch_plotter_utility, width=3
        ).pack(side="right", padx=10, pady=5)
        ttk.Button(
            header, text="📟", command=launch_gpib_scanner, width=3
        ).pack(side="right", padx=(0, 5), pady=5)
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
            command=lambda: launch_visa_scanner(needed=('Lakeshore 350',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        self.main_pane = ttk.PanedWindow(self.root, orient="horizontal")
        self.main_pane.pack(fill="both", expand=True, padx=10, pady=10)

        # FIX (2b): pack_propagate(False) makes the requested width stick;
        # weight=0 keeps the left panel from being squeezed as the window
        # resizes, while the right (plot) panel absorbs all extra space.
        left_panel = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel.pack_propagate(False)
        self.main_pane.add(left_panel, weight=0)
        right_panel = ttk.Frame(self.main_pane)
        self.main_pane.add(right_panel, weight=1)

        self._populate_left_panel(left_panel)
        self._populate_right_panel(right_panel)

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
        canvas = tk.Canvas(panel, bg=self.CLR_BG_DARK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(panel, orient="vertical", command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )

        window_id = canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        # Keep the inner frame exactly as wide as the canvas viewport, so
        # widgets are never clipped on the right edge (they reflow instead),
        # and remember the frame so the sash logic can measure its true width.
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width),
        )
        self.left_scrollable_frame = scrollable_frame

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        scrollable_frame.grid_columnconfigure(0, weight=1)
        scrollable_frame.grid_rowconfigure(4, weight=1)

        self._create_info_panel(scrollable_frame, 0)
        self._create_sequence_panel(scrollable_frame, 1)
        self._create_settings_panel(scrollable_frame, 2)
        self._create_pid_panel(scrollable_frame, 3)
        self._create_console_panel(scrollable_frame, 4)

    def _create_info_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Information")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure(1, weight=1)

        LOGO_SIZE = 90
        logo_canvas = Canvas(
            frame,
            width=LOGO_SIZE,
            height=LOGO_SIZE,
            bg=self.CLR_FRAME_BG,
            highlightthickness=0,
        )
        logo_canvas.grid(row=0, column=0, rowspan=2, padx=10, pady=10)

        try:
            logo_path = _pica_logo_path()
            if PIL_AVAILABLE and os.path.exists(logo_path):
                img = Image.open(logo_path).resize(
                    (LOGO_SIZE, LOGO_SIZE), Image.Resampling.LANCZOS
                )
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(LOGO_SIZE / 2, LOGO_SIZE / 2, image=self.logo_image)
        except Exception:
            pass

        institute_font = ("Segoe UI", self.FONT_BASE[1] + 2, "bold")
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_FRAME_BG,
        ).grid(row=0, column=1, padx=5, pady=(15, 0), sticky="sw")
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_FRAME_BG,
        ).grid(row=1, column=1, padx=5, sticky="nw")

    def _create_sequence_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Measurement Sequence Builder")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        for i in range(4):
            frame.grid_columnconfigure(i, weight=1)

        list_frame = ttk.Frame(frame)
        list_frame.grid(row=0, column=0, columnspan=4, sticky="nsew", padx=10, pady=5)

        scrollbar = ttk.Scrollbar(list_frame, orient="vertical")
        self.listbox = tk.Listbox(
            list_frame,
            height=6,
            selectmode=tk.EXTENDED,
            font=self.FONT_BASE,
            bg=self.CLR_INPUT_BG,
            fg=self.CLR_TEXT_DARK,
            yscrollcommand=scrollbar.set,
        )
        scrollbar.config(command=self.listbox.yview)

        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        ttk.Label(frame, text="Start(K):").grid(row=1, column=0, sticky="e", padx=2)
        self.entry_start = ttk.Entry(frame, width=6)
        self.entry_start.grid(row=1, column=1, sticky="w", padx=2)

        ttk.Label(frame, text="End(K):").grid(row=1, column=2, sticky="e", padx=2)
        self.entry_end = ttk.Entry(frame, width=6)
        self.entry_end.grid(row=1, column=3, sticky="w", padx=2)

        ttk.Label(frame, text="Step(K):").grid(row=2, column=0, sticky="e", padx=2)
        self.entry_step = ttk.Entry(frame, width=6)
        self.entry_step.grid(row=2, column=1, sticky="w", padx=2)

        self.btn_generate_steps = ttk.Button(
            frame, text="Generate Steps", command=self._generate_steps
        )
        self.btn_generate_steps.grid(row=2, column=2, columnspan=2, sticky="ew", padx=5, pady=2)

        ttk.Separator(frame, orient="horizontal").grid(
            row=3, column=0, columnspan=4, sticky="ew", pady=5, padx=10
        )

        ttk.Label(frame, text="Order:").grid(row=4, column=0, sticky="e", padx=2)
        self.sort_var = tk.StringVar(value="Ascending")
        self.sort_cb = ttk.Combobox(
            frame,
            textvariable=self.sort_var,
            values=["Ascending", "Descending"],
            state="readonly",
            width=10,
        )
        self.sort_cb.grid(row=4, column=1, sticky="w", padx=2)
        self.sort_cb.bind("<<ComboboxSelected>>", lambda e: self._sort_listbox())

        ttk.Label(frame, text="Rows:").grid(row=4, column=2, sticky="e", padx=2)
        self.list_size_var = tk.IntVar(value=6)
        size_spin = ttk.Spinbox(
            frame,
            from_=3,
            to=25,
            textvariable=self.list_size_var,
            width=5,
            command=self._update_list_size,
        )
        size_spin.grid(row=4, column=3, sticky="w", padx=2)
        size_spin.bind("<Return>", self._update_list_size)
        size_spin.bind("<FocusOut>", self._update_list_size)

        ttk.Label(frame, text="Manual(K):").grid(
            row=5, column=0, sticky="e", padx=2, pady=5
        )
        self.entry_manual = ttk.Entry(frame, width=6)
        self.entry_manual.grid(row=5, column=1, sticky="w", padx=2, pady=5)

        ttk.Button(frame, text="Add", command=self._add_manual_step).grid(
            row=5, column=2, sticky="ew", padx=2, pady=5
        )
        ttk.Button(frame, text="Remove", command=self._remove_step).grid(
            row=5, column=3, sticky="ew", padx=2, pady=5
        )

        ttk.Button(frame, text="Clear All", command=self._clear_listbox).grid(
            row=6, column=0, columnspan=4, sticky="ew", padx=10, pady=(0, 5)
        )

        # Live status note shown only while a sequence is running, to make it
        # clear the list is now editable in place (feature 3).
        self.lbl_seq_hint = ttk.Label(
            frame, text="", foreground=self.CLR_ACCENT_GOLD, font=("Segoe UI", 8, "italic")
        )
        self.lbl_seq_hint.grid(row=7, column=0, columnspan=4, sticky="w", padx=10)

    def _create_settings_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Instrument & Stability Settings")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        for i in range(6):
            frame.grid_columnconfigure(i, weight=1 if i in [1, 4] else 0)

        self.entries = {}

        self._create_grid_entry(frame, "Tolerance (±K):", "tol", "0.5", 0, 0)
        # Dwell: the minimum continuous time the temperature must remain
        # inside the tolerance band before the program is allowed to
        # declare "Stabilized".
        self._create_grid_entry(frame, "Dwell (s):", "dwell", "60", 0, 3)
        self._create_grid_entry(frame, "Ramp Rate (K/min):", "rate", "2.0", 1, 0)
        self._create_grid_entry(frame, "Poll Delay (s):", "delay", "1", 1, 3)

        ttk.Label(frame, text="Heater Range:").grid(
            row=2, column=0, sticky="w", padx=10, pady=5
        )
        self.heater_range_var = tk.StringVar(value="5")
        self.heater_cb = ttk.Combobox(
            frame,
            textvariable=self.heater_range_var,
            values=["0 (Off)", "1", "2", "3", "4", "5 (Max)"],
            state="readonly",
            width=10,
        )
        self.heater_cb.grid(row=2, column=1, columnspan=2, sticky="ew", padx=5)
        self.heater_cb.bind("<<ComboboxSelected>>", self._on_heater_range_changed)
        self._create_grid_entry(frame, "Max Temp (K):", "max_temp", "340", 2, 3)

        ttk.Label(frame, text="VISA Addr:").grid(
            row=3, column=0, sticky="w", padx=5, pady=5
        )
        self.ls_cb = ttk.Combobox(frame, state="readonly", width=15)
        self.ls_cb.grid(row=3, column=1, columnspan=2, sticky="ew", padx=5)

        button_frame = ttk.Frame(frame)
        button_frame.grid(row=4, column=0, columnspan=6, sticky="ew", pady=10, padx=10)
        button_frame.grid_columnconfigure((0, 1, 2, 3), weight=1)

        self.start_button = ttk.Button(
            button_frame,
            text="Start Sequence",
            style="Start.TButton",
            command=self.start_sequence,
        )
        self.start_button.grid(row=0, column=0, sticky="ew", padx=2)

        self.stop_button = ttk.Button(
            button_frame,
            text="Stop All",
            style="Stop.TButton",
            state="disabled",
            command=self.stop_ramp,
        )
        self.stop_button.grid(row=0, column=1, sticky="ew", padx=2)

        ttk.Button(
            button_frame, text="Scan VISA", command=self._scan_for_visa
        ).grid(row=0, column=2, sticky="ew", padx=2)

        ttk.Button(
            button_frame, text="Send Updates", command=self._send_live_updates
        ).grid(row=0, column=3, sticky="ew", padx=2)

    def _create_pid_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Live PID Tuning (Output 1)")
        frame.grid(row=grid_row, column=0, sticky="new", pady=5, padx=5)
        frame.grid_columnconfigure(1, weight=1)

        ttk.Label(frame, text="Preset:").grid(
            row=0, column=0, sticky="w", padx=10, pady=5
        )
        self.pid_preset_var = tk.StringVar()
        pid_preset_cb = ttk.Combobox(
            frame,
            textvariable=self.pid_preset_var,
            values=list(self.PID_PRESETS.keys()) + ["Custom"],
            state="readonly",
        )
        pid_preset_cb.grid(row=0, column=1, sticky="ew", padx=10, pady=5)
        pid_preset_cb.bind("<<ComboboxSelected>>", self._on_pid_preset_change)

        self.pid_p_entry = self._create_grid_entry(
            frame, "P:", "pid_p", "50.0", 1, 0, lockable=False
        )
        self.pid_i_entry = self._create_grid_entry(
            frame, "I:", "pid_i", "30.0", 1, 3, lockable=False
        )
        self.pid_d_entry = self._create_grid_entry(
            frame, "D:", "pid_d", "0.0", 2, 0, lockable=False
        )

        btn_frame = ttk.Frame(frame)
        btn_frame.grid(row=3, column=0, columnspan=6, sticky="ew", pady=5)
        btn_frame.grid_columnconfigure((0, 1), weight=1)

        ttk.Button(btn_frame, text="Send PID", command=self._send_pid).grid(
            row=0, column=0, sticky="ew", padx=5
        )
        ttk.Button(btn_frame, text="Read PID", command=self._read_pid).grid(
            row=0, column=1, sticky="ew", padx=5
        )

    def _create_console_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text="Console Log")
        frame.grid(row=grid_row, column=0, sticky="nsew", pady=5, padx=5)
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)

        self.console = scrolledtext.ScrolledText(
            frame,
            state="disabled",
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap="word",
            borderwidth=0,
        )
        self.console.grid(row=0, column=0, sticky="nsew", padx=5, pady=5)
        self.log("Console initialized. Build sequence and start.")

    def _populate_right_panel(self, panel):
        panel.grid_rowconfigure(1, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        status_frame = ttk.Frame(panel)
        status_frame.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        status_frame.grid_columnconfigure(0, weight=1)

        self.lbl_status = tk.Label(
            status_frame,
            text="READY TO START",
            font=("Segoe UI", 16, "bold"),
            bg=self.CLR_FRAME_BG,
            fg=self.CLR_TEXT_DARK,
            pady=10,
        )
        self.lbl_status.grid(row=0, column=0, sticky="ew")

        # --- Large live temperature readout (feature 2a) ---
        self.lbl_current_temp = tk.Label(
            status_frame,
            text="--- K",
            font=("Segoe UI", 26, "bold"),
            bg=self.CLR_FRAME_BG,
            fg=self.CLR_ACCENT_RED,
            padx=20,
        )
        self.lbl_current_temp.grid(row=0, column=1, sticky="e", padx=10)

        self.btn_proceed = ttk.Button(
            status_frame,
            text="Measurement Complete - Proceed ➔",
            style="Proceed.TButton",
            state="disabled",
            command=self._on_proceed,
        )
        self.btn_proceed.grid(row=0, column=2, sticky="ew", padx=10, ipady=5)

        container = ttk.LabelFrame(panel, text="Live Temperature Monitoring")
        container.grid(row=1, column=0, sticky="nsew")
        container.grid_columnconfigure(0, weight=1)
        container.grid_rowconfigure(1, weight=1)  # canvas row expands; toolbar row (0) doesn't

        # --- Plot window controls (feature 1a) ---
        plot_ctrl = ttk.Frame(container)
        plot_ctrl.grid(row=0, column=0, sticky="ew", padx=5, pady=(5, 0))

        ttk.Label(plot_ctrl, text="X-axis min (s):").pack(side="left", padx=(5, 2))
        self.xmin_var = tk.StringVar(value="0")
        xmin_entry = ttk.Entry(plot_ctrl, textvariable=self.xmin_var, width=8)
        xmin_entry.pack(side="left")
        xmin_entry.bind("<Return>", lambda e: self._put_gui_msg("plot"))

        ttk.Button(
            plot_ctrl, text="Apply", command=lambda: self._put_gui_msg("plot")
        ).pack(side="left", padx=4)
        ttk.Button(
            plot_ctrl,
            text="Full View",
            command=lambda: (self.xmin_var.set("0"), self._put_gui_msg("plot")),
        ).pack(side="left", padx=4)

        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG)
        self.ax_temp = self.figure.add_subplot(211)
        self.ax_heater = self.figure.add_subplot(212, sharex=self.ax_temp)

        self.line_target = self.ax_temp.plot(
            [], [], color=self.CLR_ACCENT_GREEN, marker="", linestyle="--", label="Target Setpoint"
        )[0]
        self.line_temp = self.ax_temp.plot(
            [], [], color=self.CLR_ACCENT_RED, marker="o", markersize=3, linestyle="-", label="Actual Temp"
        )[0]
        self.ax_temp.set_ylabel("Temperature (K)")
        self.ax_temp.grid(True, linestyle="--", alpha=0.6)
        self.ax_temp.legend(loc="best", frameon=True, facecolor=self.CLR_GRAPH_BG)
        self.ax_temp.tick_params(axis="x", which="both", bottom=False, top=False, labelbottom=False)

        self.line_heater = self.ax_heater.plot(
            [], [], color=self.CLR_ACCENT_GOLD, marker=".", markersize=3, linestyle="-"
        )[0]
        self.ax_heater.set_xlabel("Time (s)")
        self.ax_heater.set_ylabel("Heater Output (%)")
        self.ax_heater.grid(True, linestyle="--", alpha=0.6)

        self.figure.tight_layout()
        self.canvas = FigureCanvasTkAgg(self.figure, container)
        self.canvas.get_tk_widget().grid(row=1, column=0, sticky="nsew", padx=5, pady=5)

    # --- UI HELPERS ---
    def _create_grid_entry(
        self, parent, label, key, default_value, row, col, lockable=True
    ):
        """Creates a label, entry, and optional lock button."""
        ttk.Label(parent, text=label).grid(
            row=row, column=col, sticky="w", padx=(10, 2), pady=2
        )
        entry = ttk.Entry(parent, font=self.FONT_BASE, width=10)
        entry.grid(row=row, column=col + 1, sticky="ew", padx=2, pady=2)
        entry.insert(0, default_value)

        if lockable:
            lock_btn = ttk.Button(
                parent,
                text="🔓",
                width=2,
                command=lambda k=key: self._toggle_entry_lock(k),
            )
            lock_btn.grid(row=row, column=col + 2, sticky="w", padx=(0, 10), pady=2)
            self.entries[key] = {"entry": entry, "lock": lock_btn, "locked": False}
        else:
            self.entries[key] = {"entry": entry, "lock": None, "locked": False}

        return entry

    def _update_list_size(self, event=None):
        try:
            val = self.list_size_var.get()
            if 3 <= val <= 25:
                self.listbox.config(height=val)
        except Exception:
            pass

    def _sort_listbox(self):
        # FIX (3b): sorting mid-run could silently reorder steps that have
        # already executed, corrupting the worker's index-based progress.
        if self.is_running:
            self.log("Sort disabled while a sequence is running.")
            return
        items = list(self.listbox.get(0, tk.END))
        if not items:
            return
        try:
            floats = [float(x) for x in items]
            is_desc = self.sort_var.get() == "Descending"
            floats.sort(reverse=is_desc)
            self.listbox.delete(0, tk.END)
            for val in floats:
                self.listbox.insert(tk.END, f"{val:.2f}")
        except Exception:
            pass

    def _generate_steps(self):
        if self.is_running:
            messagebox.showwarning(
                "Not Available", "Bulk-generate is disabled while a sequence is running.\n"
                "Use 'Manual(K) → Add' to append steps live."
            )
            return
        try:
            start = float(self.entry_start.get())
            end = float(self.entry_end.get())
            step = float(self.entry_step.get())
            if step <= 0:
                raise ValueError("Step must be positive")

            current = start
            if start < end:
                while current <= end:
                    self.listbox.insert(tk.END, f"{current:.2f}")
                    current += step
            else:
                while current >= end:
                    self.listbox.insert(tk.END, f"{current:.2f}")
                    current -= step
            self._sort_listbox()
        except ValueError:
            messagebox.showerror(
                "Input Error",
                "Please enter valid numeric values for Start, End, and Step.",
            )

    def _add_manual_step(self):
        try:
            val = float(self.entry_manual.get())
            if self.is_running:
                # Append to the end only; do not re-sort (would disturb
                # already-executed steps at the front of the list).
                self.listbox.insert(tk.END, f"{val:.2f}")
            else:
                self.listbox.insert(tk.END, f"{val:.2f}")
                self._sort_listbox()
            self.entry_manual.delete(0, tk.END)
            self._sync_setpoints_from_listbox()
        except ValueError:
            messagebox.showerror("Input Error", "Enter a valid numeric temperature.")

    def _remove_step(self):
        selection = self.listbox.curselection()
        if self.is_running:
            # Guard against removing a step that has already executed or is
            # currently active — _sync_setpoints_from_listbox will validate
            # and reject/rollback if the protected prefix was touched.
            for index in reversed(selection):
                if index <= self.current_step_index:
                    messagebox.showwarning(
                        "Cannot Remove",
                        "That step has already completed or is currently active "
                        "and cannot be removed.",
                    )
                    return
        for index in reversed(selection):
            self.listbox.delete(index)
        self._sync_setpoints_from_listbox()

    def _clear_listbox(self):
        if self.is_running:
            messagebox.showwarning(
                "Not Available", "Cannot clear the sequence while it is running."
            )
            return
        self.listbox.delete(0, tk.END)

    def _sync_setpoints_from_listbox(self):
        """Push listbox contents into the worker's shared setpoint list.

        Only steps at or after the current step index may be changed while a
        sequence is running; completed/active steps must remain a prefix of
        the new list, or the edit is rejected and the listbox is restored to
        the authoritative state (feature 3 + safety guard).
        """
        if not self.is_running:
            return
        try:
            new_list = [float(x) for x in self.listbox.get(0, tk.END)]
        except ValueError:
            return

        with self.setpoint_lock:
            idx = self.current_step_index
            protected = self.setpoint_floats[: idx + 1]
            if new_list[: idx + 1] == protected:
                self.setpoint_floats = new_list
                remaining = new_list[idx + 1:]
                self.log(f"Sequence updated live. Remaining steps: {remaining}")
            else:
                self.log("WARN: edit touched a completed/active step; change rejected.")
                restore = list(self.setpoint_floats)

        if new_list[: idx + 1] != protected:
            # Restore listbox outside the lock to avoid blocking the worker.
            self.listbox.delete(0, tk.END)
            for v in restore:
                self.listbox.insert(tk.END, f"{v:.2f}")

    def log(self, message):
        ts = datetime.now().strftime("%H:%M:%S")
        self.console.config(state="normal")
        self.console.insert("end", f"[{ts}] {message}\n")
        self.console.see("end")
        self.console.config(state="disabled")

    def _update_status_ui(self, text, color):
        self.lbl_status.config(text=text, bg=color)

    def _on_proceed(self):
        self.log("User confirmed measurement. Moving to next setpoint.")
        self.btn_proceed.config(state="disabled")
        self._update_status_ui("INITIATING NEXT RAMP...", self.CLR_HEADER)
        self.proceed_event.set()

    def _on_heater_range_changed(self, event=None):
        """Captures mid-run updates to the heater range dropdown."""
        if self.is_running:
            raw = self.heater_range_var.get().strip()
            new_range = raw.split()[0] if raw else raw
            self.log(f"Live heater update requested: {raw} (code {new_range})")
            self.live_heater_update = new_range

    def _beep(self):
        def _ring():
            try:
                if platform.system() == "Windows":
                    import winsound

                    winsound.Beep(1000, 500)
                else:
                    self.root.bell()
            except Exception:
                pass

        threading.Thread(target=_ring, daemon=True).start()

    def _toggle_entry_lock(self, key):
        """Toggle the lock state of a single parameter entry."""
        if key in self.entries:
            widget_map = self.entries[key]
            if widget_map["locked"]:
                widget_map["entry"].config(state="normal")
                widget_map["lock"].config(text="🔓")
                widget_map["locked"] = False
            else:
                widget_map["entry"].config(state="disabled")
                widget_map["lock"].config(text="🔒")
                widget_map["locked"] = True

    def _on_pid_preset_change(self, event=None):
        """Update P/I/D entries when a preset is selected."""
        preset = self.pid_preset_var.get()
        if preset in self.PID_PRESETS:
            p, i, d = self.PID_PRESETS[preset]
            self.pid_p_entry.delete(0, "end")
            self.pid_p_entry.insert(0, str(p))
            self.pid_i_entry.delete(0, "end")
            self.pid_i_entry.insert(0, str(i))
            self.pid_d_entry.delete(0, "end")
            self.pid_d_entry.insert(0, str(d))

    def _send_pid(self):
        """Queue a request to send PID values to the worker thread."""
        if not self.is_running:
            messagebox.showwarning(
                "Not Running", "PID can only be sent while a sequence is active."
            )
            return
        try:
            p = float(self.pid_p_entry.get())
            i = float(self.pid_i_entry.get())
            d = float(self.pid_d_entry.get())
            if not (all(math.isfinite(v) for v in (p, i, d))
                    and 0 <= p <= 9999 and 0 <= i <= 1000 and 0 <= d <= 200):
                raise ValueError("PID must be finite and within P:0-9999, I:0-1000, D:0-200.")
            self.live_pid_update = {"action": "send", "values": (p, i, d)}
            self.log(f"Queued PID SEND: P={p}, I={i}, D={d}")
        except ValueError as e:
            messagebox.showerror("Invalid Input", str(e))

    def _read_pid(self):
        """Queue a request to read PID values from the worker thread."""
        if not self.is_running:
            messagebox.showwarning(
                "Not Running", "PID can only be read while a sequence is active."
            )
            return
        self.live_pid_update = {"action": "read"}
        self.log("Queued PID READ request.")

    def _validate_live_updates(self, updates):
        """Validate live parameter updates; returns cleaned dict or raises ValueError."""
        cleaned = {}
        for k, raw in updates.items():
            val = float(raw)
            if not math.isfinite(val):
                raise ValueError(f"Parameter '{k}' must be a finite number.")
            if k == "delay" and val <= 0:
                raise ValueError("Poll delay must be > 0.")
            if k == "dwell" and val < 0:
                raise ValueError("Dwell time cannot be negative.")
            if k == "tol" and val <= 0:
                raise ValueError("Tolerance must be > 0.")
            if k == "rate" and not (0.001 <= val <= 100.0):
                raise ValueError("Ramp rate must be 0.001-100 K/min.")
            if k == "max_temp" and val <= 0:
                raise ValueError("Max Temp must be > 0 K.")
            cleaned[k] = val
        return cleaned

    def _send_live_updates(self):
        """Validate unlocked fields and queue a parameter update."""
        if not self.is_running:
            messagebox.showwarning(
                "Not Running",
                "Parameters can only be updated while a sequence is active.",
            )
            return

        updates = {}
        try:
            for key, widgets in self.entries.items():
                if (
                    "lock" in widgets
                    and widgets["lock"]
                    and not widgets["locked"]
                ):
                    updates[key] = float(widgets["entry"].get())

            if updates:
                updates = self._validate_live_updates(updates)
                self.live_param_update = updates
                self.log(f"Queued live parameter update: {updates}")
            else:
                self.log("No unlocked parameters to update.")
        except ValueError as e:
            messagebox.showerror("Invalid Input", str(e))

    def _close_data_file(self):
        f = getattr(self, "data_file", None)
        if f:
            try:
                f.flush()
                f.close()
                self._put_gui_msg("log", text=f"Data file closed: {self.data_filepath}")
            except Exception:
                pass
            finally:
                self.data_file = None

    # --- MAIN LOGIC ---
    def start_sequence(self):
        if self.measurement_thread and self.measurement_thread.is_alive():
            messagebox.showwarning(
                "Busy", "Previous sequence is still shutting down. Please wait."
            )
            return
        setpoints = list(self.listbox.get(0, tk.END))
        if not setpoints:
            messagebox.showwarning(
                "Empty Sequence",
                "Please add at least one target temperature to the list.",
            )
            return

        try:
            self.params = self._validate_and_get_params()
            floats = [float(x) for x in setpoints]
            if not all(math.isfinite(x) and x > 0 for x in floats):
                raise ValueError("All setpoints must be finite positive temperatures (K).")
            too_hot = [x for x in floats if x > self.params["max_temp"]]
            if too_hot:
                raise ValueError(
                    f"Setpoint(s) {too_hot} K exceed Max Temp ({self.params['max_temp']:g} K)."
                )
            with self.setpoint_lock:
                self.setpoint_floats = floats
                self.current_step_index = 0
        except Exception as e:
            messagebox.showerror("Configuration Error", str(e))
            return

        self.set_ui_state(running=True)
        self.is_running = True
        self.live_heater_update = None

        for key in self.data_storage:
            self.data_storage[key].clear()
        self.line_target.set_data([], [])
        self.line_temp.set_data([], [])
        self.line_heater.set_data([], [])
        self.xmin_var.set("0")
        self.canvas.draw_idle()

        self.start_time = time.time()
        self.proceed_event.clear()
        self._stop_event.clear()

        os.makedirs("data", exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.data_filepath = os.path.join("data", f"TStep_{stamp}.csv")
        self.data_file = open(self.data_filepath, "w", newline="")
        self.csv_writer = csv.writer(self.data_file)
        self.csv_writer.writerow(
            [
                "Timestamp",
                "Elapsed_s",
                "Target_K",
                "Temperature_K",
                "Resistance_Ohm",
                "Heater_pct",
            ]
        )
        self.data_file.flush()
        self.log(f"Logging data to: {self.data_filepath}")

        self.root.after(100, self._process_gui_queue)

        self.measurement_thread = threading.Thread(
            target=self._hardware_worker_loop, daemon=True
        )
        self.measurement_thread.start()

    def stop_ramp(self):
        if not self.is_running:
            return
        self.log("ABORT INITIATED BY USER.")
        self.is_running = False
        self.proceed_event.set()
        stop_ev = getattr(self, "_stop_event", None)
        if stop_ev is not None:
            stop_ev.set()
        # Keep Start disabled until the worker exits (worker_done re-enables UI).
        self.stop_button.config(state="disabled")
        self._update_status_ui("STOPPING...", self.CLR_ACCENT_RED)

    def _validate_and_get_params(self):
        max_temp_val = (
            float(self.entries["max_temp"]["entry"].get())
            if "max_temp" in self.entries
            else self.DEFAULT_MAX_TEMP_K
        )
        params = {
            "tol": float(self.entries["tol"]["entry"].get()),
            "rate": float(self.entries["rate"]["entry"].get()),
            "delay": float(self.entries["delay"]["entry"].get()),
            "dwell": float(self.entries["dwell"]["entry"].get()),
            "max_temp": max_temp_val,
            "heater_range": self.heater_range_var.get().split()[0],
            "ls_visa": self.ls_cb.get(),
        }
        for k in ("tol", "rate", "delay", "dwell", "max_temp"):
            if not math.isfinite(params[k]):
                raise ValueError(f"Parameter '{k}' must be a finite number.")
        if not params["ls_visa"]:
            raise ValueError("Please select a VISA address.")
        if not (0.001 <= params["rate"] <= 100.0):
            raise ValueError("Ramp rate must be 0.001-100 K/min on a Model 350.")
        if int(params["heater_range"]) == 0:
            raise ValueError("Heater range 0 (Off) cannot ramp. Pick 1-5.")
        if params["tol"] <= 0:
            raise ValueError("Tolerance must be positive.")
        if params["dwell"] < 0:
            raise ValueError("Dwell time cannot be negative.")
        if params["delay"] <= 0:
            raise ValueError("Poll delay must be positive.")
        if params["max_temp"] <= 0:
            raise ValueError("Max Temp must be positive.")
        return params

    def set_ui_state(self, running: bool):
        state = "disabled" if running else "normal"
        self.start_button.config(state=state)
        self.stop_button.config(state="normal" if running else "disabled")

        # entries are now dicts: {'entry': widget, 'lock': button, 'locked': bool}
        for w in self.entries.values():
            entry = w["entry"]
            if running:
                # Keep lockable params editable during run unless individually locked
                if w.get("lock") is not None:
                    entry.config(
                        state="disabled" if w.get("locked") else "normal"
                    )
                else:
                    # PID entries — always editable during run
                    entry.config(state="normal")
            else:
                entry.config(
                    state="disabled" if w.get("locked") else "normal"
                )
            # FIX (4a): lock buttons must stay clickable at all times.
            # Previously this line set the lock button's state to `state`
            # (== "disabled" while running), so users could never toggle a
            # lock mid-run — defeating the entire live-update workflow.
            if w.get("lock") is not None:
                w["lock"].config(state="normal")

        # FIX (3b): sequence-builder controls that support *dynamic* editing
        # stay enabled during a run; bulk-generation/sort/clear remain locked
        # because they could disturb already-executed steps.
        self.entry_manual.config(state="normal")
        self.listbox.config(state="normal")
        self.btn_generate_steps.config(state=state)
        self.entry_start.config(state=state)
        self.entry_end.config(state=state)
        self.entry_step.config(state=state)
        self.sort_cb.config(state=("disabled" if running else "readonly"))

        self.lbl_seq_hint.config(
            text="Sequence is live: you may Add/Remove upcoming steps below."
            if running else ""
        )

        self.ls_cb.config(state=state if state == "normal" else "readonly")
        self.btn_proceed.config(state="disabled")

    def _scan_for_visa(self):
        if self.backend.rm is None:
            self.log("ERROR: PyVISA library missing.")
            return
        self.log("Scanning for VISA instruments...")
        resources = self.backend.rm.list_resources()
        if resources:
            self.log(f"Found: {resources}")
            self.ls_cb["values"] = resources
            for r in resources:
                if "GPIB" in r and ("12" in r or "15" in r):
                    self.ls_cb.set(r)
                    break
        else:
            self.log("No VISA instruments found.")

    def _put_gui_msg(self, msg_type, **kwargs):
        payload = {"type": msg_type}
        payload.update(kwargs)
        self.gui_queue.put(payload)

    def _process_gui_queue(self):
        try:
            while True:
                msg = self.gui_queue.get_nowait()
                msg_type = msg["type"]

                if msg_type == "log":
                    self.log(msg["text"])

                elif msg_type == "status":
                    self._update_status_ui(msg["text"], msg["color"])

                elif msg_type == "temp_display":
                    # Feature 2a: large live-temperature readout
                    self.lbl_current_temp.config(text=f"{msg['value']:.3f} K")

                elif msg_type == "plot":
                    self._redraw_plot()

                elif msg_type == "handshake_ready":
                    self.btn_proceed.config(state="normal")
                    self._beep()

                elif msg_type == "pid_read_result":
                    p, i, d = msg["values"]
                    self.pid_p_entry.delete(0, "end")
                    self.pid_p_entry.insert(0, str(p))
                    self.pid_i_entry.delete(0, "end")
                    self.pid_i_entry.insert(0, str(i))
                    self.pid_d_entry.delete(0, "end")
                    self.pid_d_entry.insert(0, str(d))
                    self.pid_preset_var.set("Custom")

                elif msg_type == "sequence_complete":
                    messagebox.showinfo(
                        "Sequence Complete",
                        "All setpoints measured successfully.",
                    )

                elif msg_type == "sequence_failed":
                    self._update_status_ui(
                        "ERROR: SEQUENCE STOPPED (SEE CONSOLE)",
                        self.CLR_ACCENT_RED,
                    )
                    self._beep()

                elif msg_type == "worker_done":
                    self.set_ui_state(running=False)
                    if not msg.get("heater_confirmed", True):
                        self._update_status_ui(
                            "HEATER OFF NOT CONFIRMED — CHECK INSTRUMENT",
                            self.CLR_ACCENT_RED,
                        )
                        self._beep()
                    elif msg.get("had_error", False):
                        pass  # Keep error banner
                    elif msg.get("completed", False):
                        self._update_status_ui("READY TO START", self.CLR_HEADER)
                        messagebox.showinfo(
                            "Sequence Complete",
                            "All setpoints measured successfully.",
                        )
                    else:
                        self._update_status_ui("SEQUENCE STOPPED", self.CLR_ACCENT_RED)

        except queue.Empty:
            pass

        # Keep polling while the worker thread is still alive so messages
        # queued from its except/finally blocks are never dropped.
        if (self.is_running or not self.gui_queue.empty()
                or (self.measurement_thread
                    and self.measurement_thread.is_alive())):
            self.root.after(100, self._process_gui_queue)

    def _redraw_plot(self):
        """Feature 1: redraw with a user-adjustable x_min and y-axis limits
        that auto-scale using only the data inside the visible x window."""
        n = min(
            len(self.data_storage["time"]),
            len(self.data_storage["temperature"]),
            len(self.data_storage["heater"]),
            len(self.data_storage["target"]),
        )
        t = self.data_storage["time"][:n]

        self.line_target.set_data(t, self.data_storage["target"][:n])
        self.line_temp.set_data(t, self.data_storage["temperature"][:n])
        self.line_heater.set_data(t, self.data_storage["heater"][:n])

        if not t:
            self.canvas.draw_idle()
            return

        # --- Parse x_min safely; fall back to 0 on bad/empty input ---
        try:
            x_min = max(0.0, float(self.xmin_var.get()))
        except (ValueError, tk.TclError):
            x_min = 0.0
        x_max = t[-1]
        if x_min >= x_max:  # window collapsed or user typed something huge
            x_min = max(0.0, x_max - 60)

        vis = [k for k, tv in enumerate(t) if tv >= x_min]

        def _ylim_from(*series_list):
            vals = [s[k] for s in series_list for k in vis]
            if not vals:
                return None
            lo, hi = min(vals), max(vals)
            pad = max((hi - lo) * 0.05, 0.05)  # 5% margin, never zero-height
            return lo - pad, hi + pad

        margin = max((x_max - x_min) * 0.02, 1)
        for ax in (self.ax_temp, self.ax_heater):
            ax.set_xlim(x_min, x_max + margin)

        yl = _ylim_from(self.data_storage["temperature"][:n], self.data_storage["target"][:n])
        if yl:
            self.ax_temp.set_ylim(*yl)

        yl = _ylim_from(self.data_storage["heater"][:n])
        if yl:
            self.ax_heater.set_ylim(*yl)

        self.canvas.draw_idle()

    def _wait_poll_delay(self, delay):
        ev = getattr(self, "_stop_event", None)
        if ev is not None:
            ev.wait(delay)
        else:
            time.sleep(delay)

    def _hardware_worker_loop(self):
        had_error = False
        completed = False
        try:
            self._put_gui_msg("log", text="Connecting to Lakeshore...")
            idn = self.backend.connect(self.params["ls_visa"])
            # LINK-RETRY-1: from here on a lost link is waited for until Stop.
            if getattr(self.backend, 'lakeshore', None) is not None:
                self.backend.lakeshore = arm_link(
                    self.backend.lakeshore, "Lake Shore 350", lambda: not self.is_running, True,
                    lambda text: self._put_gui_msg("log", text=text),
                    address=self.params["ls_visa"])
            self._put_gui_msg("log", text=f"Connected: {idn}")
            last_htr_error = 0
            try:
                code, text = self.backend.get_heater_status(1)
                last_htr_error = code
                if code != 0:
                    raise RuntimeError(
                        f"Heater error HTRST? 1 = {code}: {text}. "
                        "Fix the heater circuit before ramping."
                    )
            except RuntimeError:
                raise
            except Exception:
                pass

            consecutive_invalid = 0

            # --- Feature 3: index-based loop over the SHARED setpoint list,
            # so the GUI can append/remove upcoming steps mid-run. ---
            step_index = 0
            while self.is_running:
                with self.setpoint_lock:
                    total = len(self.setpoint_floats)
                    if step_index >= total:
                        break
                    target = self.setpoint_floats[step_index]
                    self.current_step_index = step_index

                max_temp = self.params.get("max_temp", self.DEFAULT_MAX_TEMP_K)
                if not math.isfinite(target) or target > max_temp:
                    raise ValueError(
                        f"Step target {target} K exceeds Max Temp ({max_temp:g} K)."
                    )

                self._put_gui_msg(
                    "log",
                    text=f"--- Sequence Step {step_index+1}/{total}: Target {target} K ---",
                )
                self._put_gui_msg(
                    "status",
                    text=f"RAMPING TO {target} K",
                    color=self.CLR_ACCENT_RED,
                )

                temp_now = self.backend.get_temperature()
                link = self.backend.lakeshore
                temp_now = whole(
                    link, lambda t_now: self.backend.configure_ramp(
                    target, self.params["rate"], self.params["heater_range"], t_now),
                    temp_now, lambda: self.backend.get_temperature())

                stable_start_time = None
                consecutive_in_band = 0
                min_consecutive = max(3, int(self.params["dwell"] / self.params["delay"] * 0.9))
                phase = "RAMPING"

                self.proceed_event.clear()

                while self.is_running:
                    # 1. Process Live Heater Updates (Mid-Run adjustments)
                    if self.live_heater_update is not None:
                        new_range = self.live_heater_update
                        self.live_heater_update = None
                        try:
                            new_code = self.backend.range_code(new_range)
                            self.backend.set_heater_range(1, new_code)
                            self.params["heater_range"] = str(new_code)
                            self._put_gui_msg(
                                "log",
                                text=f"Heater successfully switched to: RANGE 1,{new_code}",
                            )
                        except Exception as e:
                            self._put_gui_msg(
                                "log",
                                text=f"Failed to switch heater range: {e}",
                            )

                    # 1b. Process Live Parameter Updates (validated)
                    if self.live_param_update is not None:
                        raw_updates = self.live_param_update
                        self.live_param_update = None
                        try:
                            updates = self._validate_live_updates(raw_updates)
                        except ValueError as e:
                            self._put_gui_msg(
                                "log",
                                text=f"Rejected invalid live parameter update: {e}",
                            )
                            updates = None
                        if updates:
                            if "rate" in updates:
                                try:
                                    self.backend.set_ramp_rate(updates["rate"])
                                    self._put_gui_msg(
                                        "log",
                                        text=f"Ramp rate updated to {updates['rate']} K/min.",
                                    )
                                except Exception as e:
                                    self._put_gui_msg(
                                        "log",
                                        text=f"Failed to update ramp rate: {e}",
                                    )
                                    updates.pop("rate", None)
                            if updates:
                                self.params.update(updates)
                                self._put_gui_msg(
                                    "log", text=f"Live parameters applied: {updates}"
                                )
                                if "dwell" in updates or "delay" in updates:
                                    min_consecutive = max(
                                        3, int(self.params["dwell"] / self.params["delay"] * 0.9)
                                    )

                    # 1c. Process PID Updates (guarded against ValueError / VISA errors)
                    if self.live_pid_update is not None:
                        req = self.live_pid_update
                        self.live_pid_update = None
                        try:
                            if req["action"] == "send":
                                p, i, d = req["values"]
                                self.backend.set_pid(1, p, i, d)
                                self._put_gui_msg(
                                    "log", text=f"PID sent: P={p}, I={i}, D={d}"
                                )
                            elif req["action"] == "read":
                                p, i, d = self.backend.get_pid(1)
                                self._put_gui_msg(
                                    "pid_read_result", values=(p, i, d)
                                )
                        except Exception as e:
                            self._put_gui_msg("log", text=f"PID update failed: {e}")

                    # 2. Get hardware status + RDGST? / HTRST?
                    gaps = gaps_of(link)
                    temp, resistance, htr = self.backend.get_status()
                    rd_status = ""
                    try:
                        rd_status = self.backend.get_reading_status("A")
                    except Exception:
                        pass
                    try:
                        code, text = self.backend.get_heater_status(1)
                        if code != last_htr_error:
                            last_htr_error = code
                            if code != 0:
                                self._put_gui_msg(
                                    "log", text=f"HEATER ERROR HTRST? 1 = {code}: {text}"
                                )
                                self._put_gui_msg(
                                    "status",
                                    text=f"HEATER ERROR {code}: {text}",
                                    color=self.CLR_ACCENT_RED,
                                )
                            else:
                                self._put_gui_msg("log", text="Heater error cleared (HTRST? 1 = 0).")
                    except Exception:
                        pass

                    if gaps_of(link) != gaps:     # an outage in between: read again
                        consecutive_in_band = 0
                        stable_start_time = None
                        if phase == "SOAKING":
                            phase = "RAMPING"
                        continue

                    elapsed = time.time() - self.start_time
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                    # 2b. Check non-finite / invalid reading & software max_temp cutoff
                    if (not math.isfinite(temp)) or bool(rd_status):
                        consecutive_invalid += 1
                        reason_txt = rd_status or "non-finite reading"
                        self._put_gui_msg(
                            "log",
                            text=f"T:{temp} K   [{reason_txt}] "
                                 f"({consecutive_invalid} in a row)",
                        )
                        # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                        # it does not make sense for our setups. A sensor or controller can give bad
                        # readings for a while and then recover, and a stop throws away a good run.
                        # Bad readings are only logged and flagged. While they last the software
                        # cutoff cannot see the temperature, so check the heater if this is logged.
                        self._wait_poll_delay(self.params["delay"])
                        continue
                    consecutive_invalid = 0

                    max_temp = self.params.get("max_temp", self.DEFAULT_MAX_TEMP_K)
                    if (not math.isfinite(max_temp)) or temp >= max_temp:
                        raise RuntimeError(
                            f"SAFETY CUTOFF: T={temp:.3f} K >= Max Temp {max_temp:g} K."
                        )

                    # 3. Store and commit data
                    self.data_storage["time"].append(elapsed)
                    self.data_storage["temperature"].append(temp)
                    self.data_storage["target"].append(target)
                    self.data_storage["resistance"].append(resistance)
                    self.data_storage["heater"].append(htr)

                    try:
                        self.csv_writer.writerow(
                            [
                                now_str,
                                f"{elapsed:.2f}",
                                f"{target:.4f}",
                                f"{temp:.4f}",
                                f"{resistance:.6g}",
                                f"{htr:.2f}",
                            ]
                        )
                        self.data_file.flush()
                        os.fsync(self.data_file.fileno())
                    except Exception as e:
                        self._put_gui_msg(
                            "log", text=f"WARN: data write failed: {e}"
                        )

                    self._put_gui_msg("plot")
                    self._put_gui_msg("temp_display", value=temp)

                    # 4. State Machine Logic (dwell-gated stabilization)
                    in_band = abs(temp - target) <= self.params["tol"]

                    if phase in ("RAMPING", "SOAKING"):
                        if in_band:
                            consecutive_in_band += 1
                            if phase == "RAMPING":
                                stable_start_time = time.time()
                                phase = "SOAKING"
                                self._put_gui_msg(
                                    "log",
                                    text=f"Entered tolerance band (±{self.params['tol']}K). "
                                         f"Starting dwell timer...",
                                )
                                self._put_gui_msg(
                                    "status",
                                    text=f"STABILIZING AT {target} K...",
                                    color=self.CLR_STABLE_WAIT,
                                )
                            elif phase == "SOAKING":
                                dwell_ok = (
                                    time.time() - stable_start_time >= self.params["dwell"]
                                )
                                samples_ok = consecutive_in_band >= min_consecutive
                                if dwell_ok and samples_ok:
                                    self._put_gui_msg(
                                        "log",
                                        text=f"Stable inside window for "
                                             f"{self.params['dwell']}s "
                                             f"({consecutive_in_band} consecutive samples). "
                                             f"Ready for external measurement.",
                                    )
                                    self._put_gui_msg(
                                        "status",
                                        text=f"STABLE AT {target} K | AWAITING MEASUREMENT",
                                        color=self.CLR_ACCENT_GREEN,
                                    )
                                    self._put_gui_msg("handshake_ready")
                                    phase = "WAITING"
                        else:
                            consecutive_in_band = 0
                            if phase == "SOAKING":
                                self._put_gui_msg(
                                    "log",
                                    text="Drifted outside tolerance band. Restarting dwell timer.",
                                )
                                self._put_gui_msg(
                                    "status",
                                    text=f"RAMPING TO {target} K",
                                    color=self.CLR_ACCENT_RED,
                                )
                                stable_start_time = None
                                phase = "RAMPING"

                    elif phase == "WAITING":
                        if self.proceed_event.is_set():
                            self.proceed_event.clear()
                            break

                    # 5. Delay before next poll
                    self._wait_poll_delay(self.params["delay"])

                step_index += 1

            if self.is_running:
                completed = True
                self._put_gui_msg("log", text="Measurement Sequence Complete.")
                self.is_running = False

        except LinkDown:
            pass                  # Stop during an outage
        except Exception as e:
            had_error = True
            self._put_gui_msg(
                "log",
                text=f"CRITICAL ERROR IN HARDWARE THREAD: {e}\n{traceback.format_exc()}",
            )
            self._put_gui_msg("sequence_failed", error=str(e))
            self.is_running = False
        finally:
            # Hardware stop and VISA close always run here, on the worker thread.
            heater_confirmed = self.backend.shutdown()
            self._close_data_file()
            self.is_running = False
            self._put_gui_msg(
                "worker_done",
                heater_confirmed=heater_confirmed,
                had_error=had_error,
                completed=completed,
            )

    def _on_closing(self):
        t = getattr(self, "measurement_thread", None)
        if self.is_running or (t is not None and t.is_alive()):
            if messagebox.askyesno(
                "Exit", "A sequence is active. Stop hardware and exit?"
            ):
                self.stop_ramp()
                self._close_deadline = time.time() + 15.0
                self._poll_worker_exit_then_destroy()
        else:
            if not getattr(self.backend, "heater_off_confirmed", True):
                if getattr(self.backend, "lakeshore", None) is not None:
                    try:
                        self.backend.stop_ramp()
                    except Exception:
                        pass
                if not getattr(self.backend, "heater_off_confirmed", True):
                    if not messagebox.askyesno(
                        "HEATER OFF NOT CONFIRMED",
                        "Could NOT confirm the Lake Shore 350 heater is OFF!\n\n"
                        "Check the instrument front panel and turn the heater OFF manually.\n\n"
                        "Close the window anyway?",
                    ):
                        return
            self.root.destroy()

    def _poll_worker_exit_then_destroy(self):
        t = getattr(self, "measurement_thread", None)
        if t is not None and t.is_alive() and time.time() < self._close_deadline:
            self.root.after(200, self._poll_worker_exit_then_destroy)
            return
        if t is not None and t.is_alive():
            self.log("WARNING: worker did not exit within timeout; HEATER STATE UNKNOWN.")
            if not messagebox.askyesno(
                "HEATER STATE UNKNOWN",
                "The hardware worker did not finish shutting down within the timeout.\n\n"
                "Check the Lake Shore 350 front panel to verify the heater is OFF.\n\n"
                "Close the window anyway?",
            ):
                self._close_deadline = time.time() + 15.0
                self.root.after(200, self._poll_worker_exit_then_destroy)
                return
            try:
                self.backend.stop_ramp()
            except Exception:
                pass
        elif not getattr(self.backend, "heater_off_confirmed", True):
            if not messagebox.askyesno(
                "HEATER OFF NOT CONFIRMED",
                "Could NOT confirm the Lake Shore 350 heater is OFF!\n\n"
                "Check the instrument front panel and turn the heater OFF manually.\n\n"
                "Close the window anyway?",
            ):
                return
        self.root.destroy()


if __name__ == "__main__":
    if not pyvisa:
        messagebox.showerror(
            "Dependency Error",
            "PyVISA is not installed. Please run 'pip install pyvisa'.",
        )
    else:
        root = tk.Tk()
        app = TempControlGUI(root)
        root.mainloop()