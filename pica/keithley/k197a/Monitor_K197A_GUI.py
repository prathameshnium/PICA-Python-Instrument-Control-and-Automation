"""
Module: Monitor_K197A_GUI.py
Purpose: GUI module for logging readings from a Keithley 197A Autoranging
         Microvolt DMM over GPIB.

The 197A is a pre-SCPI instrument with no built-in bus. Remote operation
requires the add-on Model 1973A (or 1972A) IEEE-488 interface, which speaks
IEEE-488-1978. There is no identify query, no *RST and no colon-prefixed
commands. Nothing in this module assumes otherwise.
"""

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, filedialog, messagebox, scrolledtext, Canvas
import os
import re
import time
import traceback
import threading
import queue
from datetime import datetime
import csv
import io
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

# ---------------------------------------------------------------------------
# Keithley 197A device-dependent commands, via the Model 1973A / 1972A
# IEEE-488 interface.
#
# !! UNVERIFIED !!  These letters have NOT been confirmed against hardware or
# against a machine-readable manual. The authoritative source is the printed
# Model 1973/1972 IEEE-488 Interface Instruction Manual. Correct this table
# from that manual before trusting any reading, and change nothing else.
#
# Every command is terminated with 'X' to execute. Several may be concatenated
# into one string, e.g. "F0R0X".
# ---------------------------------------------------------------------------
CMD = {
    "function": {          # F<n>X
        "DC volts":    "F0",
        "AC volts":    "F1",
        "2-wire ohms": "F2",
        "DC amps":     "F3",
        "AC amps":     "F4",
        "dB":          "F5",
        # NO 4-wire ohms entry. The 197A is a 2-wire meter: it has no sense
        # terminals, so there is no 4-wire function to select and F6 does not
        # mean 4-wire ohms on this family. An earlier revision of this table
        # listed one; selecting it would have set some other function while
        # the log column still said "Ohm".
    },
    "range": {             # R<n>X ; R0 is autorange on this family
        "auto": "R0", "1": "R1", "2": "R2", "3": "R3",
        "4": "R4", "5": "R5", "6": "R6", "7": "R7",
    },
    "execute": "X",
}

# Unit label per function. Derived from the selected function, never from the
# reply string, because the reply format is itself unverified.
FUNCTION_UNITS = {
    "DC volts": "V",
    "AC volts": "V",
    "2-wire ohms": "Ohm",
    "DC amps": "A",
    "AC amps": "A",
    "dB": "dB",
}

FUNCTION_NAMES = [
    "DC volts", "AC volts", "2-wire ohms",
    "DC amps", "AC amps", "dB",
]

RANGE_NAMES = ["auto", "1", "2", "3", "4", "5", "6", "7"]

# The 197A specifications (Rev. B) give a maximum of 3 readings per second.
# Polling faster than the meter can answer returns stale readings that look
# like real data, so the interval is clamped here.
MIN_POLL_INTERVAL = 0.34
DEFAULT_POLL_INTERVAL = 1.0

# The 197A is at address 20 (bus scan, 21 Oct 2026). The board number (GPIB0
# or GPIB1) depends on the PC; run the GPIB Scanner if it is wrong.
DEFAULT_VISA_ADDRESS = "GPIB1::20::INSTR"

# UNVERIFIED: the reply format of the 197A is not documented to us. This
# regex pulls the first floating point number out of whatever comes back.
# Confirm the real format from the 1973/1972 interface manual.
NUMBER_RE = re.compile(r'[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?')

NO_RESPONSE_MESSAGE = (
    "No response from GPIB address {addr}. The 197A has no built-in IEEE-488 "
    "interface; check that a Model 1973A or 1972A card is fitted, that the "
    "address switches on the card match, and that the meter is in remote. "
    "Run the GPIB Scanner utility to list what is actually on the bus.")


def parse_reading(raw):
    """Pulls the first floating point number out of a 197A reply string.

    Returns (value, raw) where value is None if nothing numeric was found.
    """
    if raw is None:
        return None, ""
    match = NUMBER_RE.search(raw)
    if not match:
        return None, raw
    try:
        return float(match.group(0)), raw
    except ValueError:
        return None, raw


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
        # Go up 2 levels: k197a -> keithley -> pica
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
        # Go up 2 levels: k197a -> keithley -> pica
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


class NoResponseError(Exception):
    """Raised when the address answers nothing at all, so the caller can
    print a diagnosis instead of a traceback."""


class WrongInstrumentError(Exception):
    """Raised when the address answers, but not like a 197A.

    The 197A is normally at address 20 (GPIB0 or GPIB1, depending on the PC),
    but any address can be changed on the rack. Without this check a
    mis-set address would have the meter's 197-dialect commands ("F0R0X")
    written into whatever else is sitting there, and its replies logged as
    readings.
    """


def looks_like_reading(raw):
    """True if a reply is shaped like a 197A reading, not an identity string.

    A 197A answers with a number, optionally behind a 4-character function
    prefix ("NDCV+1.23456E+0"). A modern SCPI instrument that has been left
    with a pending *IDN? answers a comma-separated vendor string, which also
    contains digits -- so the comma count, not the presence of a number, is
    what separates them.
    """
    value, _ = parse_reading(raw)
    if value is None:
        return False
    return str(raw).count(',') < 2


WRONG_INSTRUMENT_MESSAGE = (
    "The instrument at {addr} answered {reply!r}, which is not a 197A "
    "reading. That address is holding something else. The 197A is normally "
    "at address 20 (GPIB0::20 or GPIB1::20, depending on the PC). Run the "
    "GPIB Scanner utility and use the 197A's actual address. Nothing was "
    "sent to the instrument.")


class Keithley197A_Backend:
    """Talks to a Keithley 197A through a Model 1973A / 1972A interface.

    Deliberately contains no identify, reset or clear query. Those are
    IEEE 488.2 features the 1973/1972 does not provide.
    """

    def __init__(self, visa_address):
        self.visa_address = visa_address
        self.instrument = None
        rm = pyvisa.ResourceManager()
        self.instrument = rm.open_resource(visa_address)
        self.instrument.read_termination = '\n'
        self.instrument.write_termination = '\n'
        self.instrument.timeout = 5000

    def probe(self):
        """Sends the bare execute character and tries to read one reply.

        This is the only connection check available: there is no identify
        query on this interface. Raises NoResponseError on a bus timeout.
        """
        try:
            self.instrument.write(CMD["execute"])
            reply = self.instrument.read().strip()
        except Exception as e:
            if pyvisa is not None and isinstance(e, pyvisa.errors.VisaIOError):
                raise NoResponseError(
                    NO_RESPONSE_MESSAGE.format(addr=self.visa_address))
            raise
        # Something answered. Confirm it answered like a meter before any
        # 197-dialect command is written to it.
        if not looks_like_reading(reply):
            raise WrongInstrumentError(
                WRONG_INSTRUMENT_MESSAGE.format(
                    addr=self.visa_address, reply=reply))
        return reply

    def configure(self, function_name, range_name):
        """Sets function and range in one concatenated command string."""
        # UNVERIFIED: that F and R may be concatenated and that a single
        # trailing X executes both. Confirm from the 1973/1972 manual.
        command = (CMD["function"][function_name]
                   + CMD["range"][range_name]
                   + CMD["execute"])
        self.instrument.write(command)
        return command

    def read_raw(self):
        """Reads one reading from the meter as a raw, unparsed string."""
        # UNVERIFIED: whether the meter talks on demand (a bare read) or
        # needs a trigger command first. Confirm from the interface manual.
        return self.instrument.read().strip()

    def close(self):
        """Closes the connection to the instrument."""
        if self.instrument:
            try:
                self.instrument.close()
            except Exception as e:
                print(f"Warning: Issue during 197A shutdown: {e}")
            finally:
                self.instrument = None

# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------


class K197AMonitorGUI:
    PROGRAM_VERSION = "1.0"
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 500
    _CLOSE_WAIT_SECONDS = 8.0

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
        self.root.title("Keithley 197A Monitor")
        try:
            self.root.state('zoomed')  # Launch maximized
        except tk.TclError:
            # 'zoomed' is a Windows-only window state; X11 (including the
            # xvfb display CI runs under) rejects it. Not being maximised is
            # not a reason to refuse to open.
            pass
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1200, 850)

        self.is_running = False
        self._stopping = False
        self._closing = False
        self._stop_event = threading.Event()
        self.measurement_thread = None
        self._queue_after_id = None
        self._plot_flush_id = None
        self._close_after_id = None
        self._close_deadline = 0.0
        self.start_time = None
        self.backend = None
        self.file_location_path = ""
        self.data_filepath = None
        self.data_storage = {'time': [], 'reading': []}
        self.logo_image = None
        self.data_queue = queue.Queue()
        self.poll_interval = DEFAULT_POLL_INTERVAL
        self.active_unit = "V"
        self._redraw_interval = 0.25
        self._last_plot_draw = 0.0
        self._plot_dirty = False

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

        self.log("Keithley 197A monitor ready.")
        self.log("The 197A needs a Model 1973A / 1972A IEEE-488 card to be "
                 "controllable at all.")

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
        self.create_console_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)
        self.create_status_frame(scrollable_frame)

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
            command=lambda: launch_visa_scanner(needed=('Keithley 197A',), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            header_frame,
            text="Keithley 197A Monitor",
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
            except Exception:
                logo_canvas.create_text(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    text="LOGO\nERROR",
                    font=self.FONT_BASE,
                    fill=self.CLR_FG_LIGHT,
                    justify='center')
        else:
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

        details_text = ("Program Name: Keithley 197A Monitor\n"
                        "Instrument: Keithley 197A Autoranging Microvolt DMM\n"
                        "Interface: Model 1973A / 1972A IEEE-488 card (required)\n"
                        "Max reading rate: 3 readings per second")
        ttk.Label(
            frame,
            text=details_text,
            justify='left').grid(
            row=3, column=0, columnspan=2, padx=15, pady=(0, 10), sticky='w')

    def create_input_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Experiment Parameters')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)

        self.entries = {}
        pady_val = (5, 5)
        row = 0

        ttk.Label(frame, text="Sample Name:").grid(
            row=row, column=0, columnspan=2, padx=10, pady=pady_val, sticky='w')
        row += 1
        self.entries["Sample Name"] = ttk.Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=row, column=0, columnspan=2, padx=10, pady=(0, 5), sticky='ew')
        row += 1

        ttk.Label(frame, text="VISA Address:").grid(
            row=row, column=0, columnspan=2, padx=10, pady=pady_val, sticky='w')
        row += 1
        self.entries["Address"] = ttk.Entry(frame, font=self.FONT_BASE)
        self.entries["Address"].grid(
            row=row, column=0, columnspan=2, padx=10, pady=(0, 5), sticky='ew')
        self.entries["Address"].insert(0, DEFAULT_VISA_ADDRESS)
        row += 1

        ttk.Label(frame, text="Function:").grid(
            row=row, column=0, padx=10, pady=pady_val, sticky='w')
        ttk.Label(frame, text="Range:").grid(
            row=row, column=1, padx=10, pady=pady_val, sticky='w')
        row += 1
        self.function_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly', values=FUNCTION_NAMES)
        self.function_cb.set(FUNCTION_NAMES[0])
        self.function_cb.grid(row=row, column=0, padx=10, pady=(0, 5), sticky='ew')
        self.range_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly', values=RANGE_NAMES)
        self.range_cb.set("auto")
        self.range_cb.grid(row=row, column=1, padx=10, pady=(0, 5), sticky='ew')
        row += 1

        ttk.Label(
            frame,
            text=f"Poll Interval (s), floor {MIN_POLL_INTERVAL}:").grid(
            row=row, column=0, columnspan=2, padx=10, pady=pady_val, sticky='w')
        row += 1
        self.entries["Interval"] = ttk.Entry(frame, font=self.FONT_BASE)
        self.entries["Interval"].grid(
            row=row, column=0, columnspan=2, padx=10, pady=(0, 5), sticky='ew')
        self.entries["Interval"].insert(0, str(DEFAULT_POLL_INTERVAL))
        row += 1

        self.connect_button = ttk.Button(
            frame, text="Connect", command=self.connect_instrument)
        self.connect_button.grid(
            row=row, column=0, columnspan=2, padx=10, pady=4, sticky='ew')
        row += 1
        self.file_button = ttk.Button(
            frame,
            text="Browse Save Location...",
            command=self._browse_file_location)
        self.file_button.grid(
            row=row, column=0, columnspan=2, padx=10, pady=4, sticky='ew')
        row += 1

        control_frame = ttk.Frame(frame)
        control_frame.grid(
            row=row, column=0, columnspan=2, padx=10, pady=(10, 10), sticky='ew')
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
        frame = ttk.LabelFrame(parent, text='Live Status')
        frame.pack(pady=5, padx=10, fill='x')

        status_inner_frame = ttk.Frame(frame, style='TFrame')
        status_inner_frame.pack(fill='x', expand=True, padx=5, pady=5)

        self.reading_label_var = tk.StringVar(value="--.---- V")
        status_label = ttk.Label(
            status_inner_frame,
            textvariable=self.reading_label_var,
            style='Status.TLabel',
            anchor='center',
            padding=(0, 10))
        status_label.pack(pady=10, fill='x')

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
            relief='flat',
            height=12)
        self.console_widget.pack(pady=5, padx=5, fill='both', expand=True)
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
        self.ax_main.set_title("Reading vs. Time", fontweight='bold')
        self.ax_main.set_xlabel("Elapsed Time (s)")
        self.ax_main.set_ylabel("Reading (V)")
        self.ax_main.grid(True, linestyle='--', alpha=0.6)

        self.figure.tight_layout(pad=3.0)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _get_interval(self):
        """Reads the poll interval field, clamping it to the meter's own
        maximum reading rate and saying so."""
        try:
            value = float(self.entries["Interval"].get())
        except ValueError:
            self.log(f"Poll interval not a number. Using "
                     f"{DEFAULT_POLL_INTERVAL} s.")
            value = DEFAULT_POLL_INTERVAL
        if value < MIN_POLL_INTERVAL:
            self.log(f"Poll interval {value} s is faster than the 197A can "
                     f"answer (3 readings per second). Clamped to "
                     f"{MIN_POLL_INTERVAL} s.")
            value = MIN_POLL_INTERVAL
        self.entries["Interval"].delete(0, 'end')
        self.entries["Interval"].insert(0, str(value))
        return value

    def _get_stop_event(self):
        ev = self.__dict__.get('_stop_event')
        if ev is None:
            ev = self._stop_event = threading.Event()
        return ev

    def _worker_alive(self):
        t = getattr(self, 'measurement_thread', None)
        return t is not None and t.is_alive()

    def _cancel_after(self, attr_name):
        after_id = getattr(self, attr_name, None)
        if after_id is not None:
            setattr(self, attr_name, None)
            root = getattr(self, 'root', None)
            if root is not None:
                try:
                    root.after_cancel(after_id)
                except Exception:
                    pass

    def connect_instrument(self):
        """Opens the resource and probes it. Reports a diagnosis, never a
        traceback, when nothing answers."""
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA not installed, cannot connect.")
            return False

        if self.is_running or self._worker_alive():
            self.log("Cannot reconnect while the logging worker is still active. "
                     "Stop logging and wait for the current read to finish.")
            return False

        address = self.entries["Address"].get().strip()
        if not address:
            self.log("ERROR: VISA address is empty.")
            return False

        if self.backend:
            self.backend.close()
            self.backend = None

        try:
            backend = Keithley197A_Backend(address)
        except Exception as e:
            self.log(f"ERROR: could not open {address}: {e}")
            return False

        try:
            reply = backend.probe()
        except NoResponseError as e:
            self.log(str(e))
            backend.close()
            return False
        except WrongInstrumentError as e:
            self.log(f"ERROR: {e}")
            backend.close()
            return False
        except Exception as e:
            self.log(f"ERROR while probing {address}: {e}")
            backend.close()
            return False

        self.backend = backend
        self.log(f"Address {address} answered. Raw reply: {reply!r}")
        self.log("Note: this interface has no identify query. The reply was "
                 "checked for a meter-like shape, which rules out a modern "
                 "SCPI instrument at this address but does not prove the "
                 "meter is specifically a 197A.")
        return True

    def start_measurement(self):
        if self.is_running or self._worker_alive():
            self.log("Previous logging worker is still finishing its current read; "
                     "please wait a moment before starting again.")
            return
        try:
            sample_name = self.entries["Sample Name"].get().strip()
            address = self.entries["Address"].get().strip()
            function_name = self.function_cb.get()
            range_name = self.range_cb.get()

            if not sample_name:
                raise ValueError("Sample name is required.")
            if not self.file_location_path:
                raise ValueError("Save location is required.")

            interval = self._get_interval()
            self.poll_interval = interval
            self.active_unit = FUNCTION_UNITS[function_name]

            if not self.backend:
                if not self.connect_instrument():
                    return

            command = self.backend.configure(function_name, range_name)
            self.log(f"Configured with: {command}")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_name = f"{sample_name}_{ts}_K197A_monitor.dat"
            self.data_filepath = os.path.join(self.file_location_path, file_name)

            with open(self.data_filepath, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(["# PICA - Keithley 197A monitor"])
                writer.writerow(
                    [f"# Module: Monitor_K197A_GUI.py version {self.PROGRAM_VERSION}"])
                writer.writerow([f"# Sample: {sample_name}"])
                writer.writerow([f"# Instrument: Keithley 197A at {address}"])
                writer.writerow(
                    ["# Interface: Model 1973A / 1972A IEEE-488 (assumed; "
                     "not identified by the instrument)"])
                writer.writerow([f"# Function: {function_name}"])
                writer.writerow([f"# Range: {range_name}"])
                writer.writerow([f"# Poll interval (s): {interval}"])
                writer.writerow(["# Command table verified against manual: NO"])
                writer.writerow(
                    [f"# Started: {datetime.now().isoformat(timespec='seconds')}"])
                writer.writerow(
                    ["Timestamp", "Elapsed (s)", "Reading", "Unit", "Raw response"])

            self.log(f"Output file created: {os.path.basename(self.data_filepath)}")

            self.is_running = True
            self._stopping = False
            self._get_stop_event().clear()
            while True:
                try:
                    self.data_queue.get_nowait()
                except queue.Empty:
                    break
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            for key in self.data_storage:
                self.data_storage[key].clear()
            self.line_main.set_data([], [])
            self.ax_main.set_title(f"{function_name}: {sample_name}",
                                   fontweight='bold')
            self.ax_main.set_ylabel(f"Reading ({self.active_unit})")
            self._last_plot_draw = 0.0
            self._plot_dirty = False
            self.canvas.draw_idle()

            self.log(f"Logging {function_name} every {interval} s...")
            self.start_time = time.time()

            backend_ref = self.backend
            self.measurement_thread = threading.Thread(
                target=self._measurement_worker,
                args=(backend_ref,),
                daemon=True)
            self.measurement_thread.start()
            self._cancel_after('_queue_after_id')
            self._queue_after_id = self.root.after(100, self._process_data_queue)

        except Exception as e:
            self.is_running = False
            self._get_stop_event().set()
            worker_alive = self._worker_alive()
            self._stopping = worker_alive
            if worker_alive:
                try:
                    self.start_button.config(state='disabled')
                    self.stop_button.config(state='disabled')
                except Exception:
                    pass
                if (not getattr(self, '_closing', False)
                        and getattr(self, '_queue_after_id', None) is None):
                    try:
                        self._queue_after_id = self.root.after(
                            50, self._process_data_queue)
                    except Exception:
                        pass
            else:
                try:
                    self.start_button.config(state='normal')
                    self.stop_button.config(state='disabled')
                except Exception:
                    pass
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            messagebox.showerror(
                "Initialization Error", f"Could not start logging.\n{e}")

    def stop_measurement(self, log_message="Logging stopped by user."):
        was_running = self.is_running
        self.is_running = False
        self._get_stop_event().set()
        worker_still_alive = self._worker_alive()
        if was_running or worker_still_alive:
            self._stopping = worker_still_alive
            if log_message:
                self.log(log_message)
            try:
                self.stop_button.config(state='disabled')
            except Exception:
                pass
            if worker_still_alive:
                try:
                    self.start_button.config(state='disabled')
                except Exception:
                    pass
                if not getattr(self, '_closing', False) and getattr(self, '_queue_after_id', None) is None:
                    try:
                        self._queue_after_id = self.root.after(50, self._process_data_queue)
                    except Exception:
                        pass
            else:
                self._drain_data_queue()
                self._keeper().finish()
                if getattr(self, '_plot_dirty', False):
                    self._refresh_plot(force=True)
                if not getattr(self, '_closing', False):
                    try:
                        self.start_button.config(state='normal')
                    except Exception:
                        pass

    def _measurement_worker(self, backend=None):
        """Worker thread for handling blocking instrument calls."""
        if backend is None:
            backend = self.backend
        stop_event = self._get_stop_event()
        while self.is_running and not stop_event.is_set():
            try:
                raw = backend.read_raw()
                elapsed = time.time() - self.start_time
                self.data_queue.put((elapsed, raw))
            except Exception as e:
                if not stop_event.is_set():
                    self.data_queue.put(e)
                break
            if stop_event.wait(self.poll_interval):
                break

    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _drain_data_queue(self):
        """Drain all currently queued readings/errors and persist rows."""
        saw_error = False
        while True:
            try:
                item = self.data_queue.get_nowait()
            except queue.Empty:
                break

            if isinstance(item, Exception):
                saw_error = True
                self.log(f"RUNTIME ERROR in worker thread: {item}")
                continue

            elapsed, raw = item
            value, raw_text = parse_reading(raw)

            if value is None:
                # A reply we cannot read as a number is logged and written
                # with a blank value, so a bad parse never kills a run.
                self.log(f"Unparsed reply: {raw_text!r}")
                value_text = ""
            else:
                try:
                    self.reading_label_var.set(
                        f"{value:.6g} {self.active_unit}")
                except Exception:
                    pass
                self.log(f"{value:.6g} {self.active_unit}")
                value_text = f"{value:.6e}"

            if self.data_filepath:
                line = io.StringIO()
                csv.writer(line).writerow([
                    datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    f"{elapsed:.2f}", value_text, self.active_unit, raw_text])
                self._keeper().append(self.data_filepath, line.getvalue(), eol="\n")

            if value is not None:
                self.data_storage['time'].append(elapsed)
                self.data_storage['reading'].append(value)
                if not getattr(self, '_closing', False):
                    self._refresh_plot()

        return saw_error

    def _process_data_queue(self):
        """Processes data from the worker thread to update the GUI."""
        self._queue_after_id = None
        saw_error = self._drain_data_queue()
        if saw_error and self.is_running:
            self.stop_measurement(log_message=None)

        if getattr(self, '_closing', False):
            return

        if self.is_running or self._worker_alive():
            if self._queue_after_id is None:
                delay = 200 if self.is_running else 50
                try:
                    self._queue_after_id = self.root.after(delay, self._process_data_queue)
                except Exception:
                    pass
        else:
            # Worker has exited; drain one more time in case a final reading
            # was queued right before thread exit, then flush and re-enable.
            self._drain_data_queue()
            self._stopping = False
            self._keeper().finish()
            if getattr(self, '_plot_dirty', False):
                self._refresh_plot(force=True)
            try:
                self.start_button.config(state='normal')
                self.stop_button.config(state='disabled')
            except Exception:
                pass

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
            self.data_storage['reading'])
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

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        if getattr(self, '_closing', False):
            return
        if self.is_running:
            if not messagebox.askyesno("Exit", "Logging running. Stop and exit?"):
                return
            if getattr(self, '_closing', False):
                return
        self._closing = True
        self._get_stop_event().set()
        if self.is_running or self._worker_alive():
            self.stop_measurement(
                log_message="Logging stopped by user." if self.is_running else None)
        if self._worker_alive():
            self._close_deadline = time.monotonic() + float(
                getattr(self, '_CLOSE_WAIT_SECONDS', 8.0))
            self.log("Waiting for Keithley 197A read to finish before closing...")
            self._cancel_after('_close_after_id')
            try:
                self._close_after_id = self.root.after(50, self._poll_close_ready)
                return
            except Exception:
                # Headless / non-mainloop fallback: wait briefly before finalizing
                t = getattr(self, 'measurement_thread', None)
                if t is not None:
                    t.join(timeout=float(getattr(self, '_CLOSE_WAIT_SECONDS', 8.0)))
        self._finalize_close(worker_stuck=self._worker_alive())

    def _poll_close_ready(self):
        self._close_after_id = None
        if self._worker_alive():
            if time.monotonic() < getattr(self, '_close_deadline', 0.0):
                try:
                    self._close_after_id = self.root.after(50, self._poll_close_ready)
                    return
                except Exception:
                    pass
            # Note: PyVISA registers an atexit ResourceManager cleanup on
            # interpreter exit, though our 5 s VISA timeout is shorter than
            # the 8 s close wait so a stuck worker here should be rare.
            self.log(
                "WARNING: Keithley 197A worker did not finish in time; closing "
                "window without closing the active VISA handle.")
            self._finalize_close(worker_stuck=True)
            return
        self._finalize_close(worker_stuck=False)

    def _finalize_close(self, worker_stuck=False):
        self._cancel_after('_queue_after_id')
        self._cancel_after('_close_after_id')
        try:
            self._drain_data_queue()
        except Exception as e:
            try:
                self.log(f"ERROR draining queue during close: {e}")
            except Exception:
                pass
        self._cancel_after('_plot_flush_id')
        try:
            self._keeper().finish()
        except Exception as e:
            try:
                self.log(f"ERROR flushing data file during close: {e}")
            except Exception:
                pass
        self._stopping = False
        try:
            if not worker_stuck and not self._worker_alive():
                if self.backend:
                    try:
                        self.backend.close()
                    finally:
                        self.backend = None
        finally:
            try:
                self.root.destroy()
            except Exception:
                pass


def main():
    root = tk.Tk()
    K197AMonitorGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
