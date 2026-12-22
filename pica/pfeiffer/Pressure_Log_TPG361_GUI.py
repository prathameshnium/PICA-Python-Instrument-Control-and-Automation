"""
Module: Pressure_Log_TPG361_GUI.py
Purpose: GUI module for logging vacuum pressure vs. time from a Pfeiffer
         Vacuum TPG 361 SingleGauge controller.

  Instrument: Pfeiffer Vacuum TPG 361 SingleGauge
              D-35614 Asslar  |  P/N PT G28 040  |  S/N 44877780
              Verified lab identity: TPG361,PTG28040,44877780
              Mains 100-240 V, 50-60 Hz, 40 VA
  Interface:  There is no GPIB on this box, so it never appears in the
              launcher's GPIB scan. The TPG 36x family talks over three
              rear-panel ports, and this module handles the two the lab
              can use:

                USB (type B socket)  -> default lab link: FTDI FT232R virtual
                                        COM port (VID 0403 / PID 6001, serial
                                        AR0JZGTT) on COM3 @ 9600 baud (8-N-1).
                                        Windows shows it as "USB Serial Port
                                        (COM3)"; PyVISA sees ASRL3::INSTR.
                                        If Device Manager reports Code 28 on
                                        FT232R USB UART, install FTDI VCP
                                        driver 2.12.36.20 manually.
                Ethernet (RJ45)      -> the same protocol on TCP port 8000
                                        (fixed). PyVISA resource
                                        TCPIP0::<ip>::8000::SOCKET.
                RS-485               -> not used here.

              The address box accepts any of "COM5", "5", "ASRL5::INSTR",
              "192.168.1.50", "192.168.1.50:8000" or a full VISA string;
              normalise_resource() turns each into the VISA form.

  Serial (USB) defaults, TPG 36x factory settings: 9600 baud, 8 data bits,
  no parity, 1 stop bit, no handshake. The controller's BAU parameter can
  be 9600 / 19200 / 38400 / 57600 / 115200, so the baud is selectable
  below. Over Ethernet the baud is meaningless and is not applied.

  Finding the address when nobody knows it:
    USB      -> "Scan for USB / Serial Ports" lists every COM port with its
                Windows name; the FTDI one is the gauge.
    Ethernet -> "Find on LAN" reads the PC's ARP table for Pfeiffer MAC
                addresses (their OUI is 00-A0-41), optionally after a ping
                sweep of the local /24 so the table is populated, then
                sends AYT to those hosts only -- never to anything else.
                The IP is also shown on the gauge's front panel under the
                Ethernet parameter group, and can be fixed or DHCP there.

  Protocol -- the Pfeiffer "mnemonic" handshake used by the TPG 26x/36x
  family. Every exchange is three steps, and skipping the ENQ leaves the
  controller waiting mid-conversation:

      host -> PR1<CR><LF>              the mnemonic
      TPG  -> <ACK><CR><LF>            0x06 accepted, 0x15 (NAK) rejected
      host -> <ENQ>                    0x05, sent RAW with no terminator
      TPG  -> 0,+1.0000E-03<CR><LF>    status , pressure

  Mnemonics this module uses, all read-only -- nothing here ever changes a
  setting on the controller, so it is safe to run alongside a pump-down
  that somebody else is supervising:

      AYT   device identification (type, part no., serial no., firmware)
      UNI   pressure unit currently displayed  (0 mbar, 1 Torr, 2 Pa,
                                                3 micron, 4 hPa, 5 Volt)
      PR1   pressure of gauge 1 -- "status,value"

  PR1 status codes: 0 measurement ok, 1 underrange, 2 overrange,
  3 sensor error, 4 sensor off, 5 no sensor, 6 identification error.
  Only status 0 rows are plotted; every row, good or bad, is written to
  the data file with its status so a gap in the curve can be explained
  afterwards.

  Unattended runs: a pump-down is logged overnight, so this module follows
  the PICA hardening pattern -- retry-forever reconnect with backoff, an
  fsync after every data row, Windows keep-awake while running, and no
  modal dialog once the run has started (banner + console + beep instead).
"""

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, filedialog, messagebox, scrolledtext, Canvas
import os
import time
import platform
import ctypes
import re
import traceback
import threading
import queue
import socket
import subprocess
import ipaddress
from concurrent.futures import ThreadPoolExecutor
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

# --- Audible alert for unattended runs (Windows only) ---
try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

# --- Packages for Back end ---
try:
    import pyvisa
    from pyvisa import constants as visa_constants
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    visa_constants = None
    PYVISA_AVAILABLE = False

import runpy
from multiprocessing import Process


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
        # Go up 1 level: pfeiffer -> pica
        plotter_path = os.path.join(
            script_dir, "..", "utils", "PlotterUtil_GUI.py")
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
        # Go up 1 level: pfeiffer -> pica
        scanner_path = os.path.join(
            script_dir, "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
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
# --- PROTOCOL CONSTANTS AND PURE HELPERS ---
# -------------------------------------------------------------------------------
# Kept as module-level functions with no instrument in sight so the reply
# parsing can be exercised by the test suite without a TPG 361 on the bench.

ETX = '\x03'      # reset the controller's comms state machine
ENQ = b'\x05'     # "send me the data you accepted" -- raw, no terminator
ACK = '\x06'
NAK = '\x15'

# Ethernet: the TPG 36x listens on this TCP port and it cannot be changed.
TPG_TCP_PORT = 8000
# Pfeiffer Vacuum's IEEE OUI -- the first three octets of every MAC address
# the company ships. The ARP table is the one place a LAN device announces
# itself without being spoken to.
PFEIFFER_OUI = "00-A0-41"


def normalise_resource(text):
    """Turn whatever somebody typed into a VISA resource string.

        COM5, com5, 5, ASRL5, ASRL5::INSTR          -> ASRL5::INSTR
        192.168.1.50, 192.168.1.50:8000, tpg.local  -> TCPIP0::192.168.1.50::8000::SOCKET
        TCPIP0::192.168.1.50::8000::SOCKET          -> unchanged
        ""                                          -> ""

    A full VISA string of any other kind is passed through untouched so a
    resource this function has never heard of can still be used.
    """
    t = (text or "").strip()
    if not t:
        return ""
    up = t.upper()
    if "::" in up:
        if up.startswith("ASRL"):
            return up if up.endswith("::INSTR") else up + "::INSTR"
        return t
    m = re.fullmatch(r'(?:ASRL|COM)?\s*(\d+)', up)
    if m:
        return f"ASRL{int(m.group(1))}::INSTR"
    m = re.fullmatch(r'([A-Za-z0-9.\-]+)(?::(\d+))?', t)
    if m:
        port = int(m.group(2)) if m.group(2) else TPG_TCP_PORT
        return f"TCPIP0::{m.group(1)}::{port}::SOCKET"
    return t


def is_network_resource(resource):
    """True for an Ethernet (TCPIP) resource, False for a COM port."""
    return (resource or "").strip().upper().startswith("TCPIP")


def describe_link(resource, baud):
    """One line for the data-file header saying how the gauge was reached."""
    if is_network_resource(resource):
        return f"Ethernet {resource} (TCP port {TPG_TCP_PORT})"
    return f"{resource} @ {baud} baud, 8-N-1 (USB / serial)"


def pfeiffer_hosts_from_arp(arp_text):
    """IPv4 addresses in an `arp -a` listing whose MAC carries the Pfeiffer
    OUI. Pure text parsing so it can be tested without a network; accepts
    the Windows (00-a0-41-..) and Unix (00:a0:41:..) separators."""
    oui = PFEIFFER_OUI.lower().replace("-", "")
    hosts = []
    for line in (arp_text or "").splitlines():
        m = re.search(r'(\d{1,3}(?:\.\d{1,3}){3})\D+'
                      r'((?:[0-9a-fA-F]{2}[-:]){5}[0-9a-fA-F]{2})', line)
        if not m:
            continue
        mac = re.sub(r'[-:]', '', m.group(2)).lower()
        if mac.startswith(oui) and m.group(1) not in hosts:
            hosts.append(m.group(1))
    return hosts


def serial_port_choices(resources):
    """Annotate ASRL resources with the port's Windows name, FTDI first.

    "ASRL5::INSTR" tells somebody who already knows which COM the gauge is
    on. "ASRL5::INSTR -- USB Serial Port (COM5)" tells everybody else, and
    the TPG 36x USB port IS an FTDI chip, so an FTDI port goes to the top.
    pyserial is optional (it ships with pyvisa-py); without it the list is
    returned unlabelled and nothing is lost.
    """
    try:
        from serial.tools import list_ports
        ports = {p.device.upper(): p for p in list_ports.comports()}
    except Exception:
        return list(resources)

    labelled = []
    for res in resources:
        m = re.search(r'ASRL(?:COM)?(\d+)', res.upper())
        p = ports.get(f"COM{m.group(1)}") if m else None
        if p is None:
            labelled.append((1, res))
            continue
        blob = f"{p.description} {p.manufacturer or ''} {p.hwid or ''}".upper()
        ftdi = "FTDI" in blob or "VID:PID=0403" in blob
        label = f"{res} -- {p.description}" + ("  [FTDI: likely the TPG]" if ftdi else "")
        labelled.append((0 if ftdi else 1, label))
    labelled.sort(key=lambda t: t[0])
    return [label for _, label in labelled]


def resource_from_choice(text):
    """The bare resource from a (possibly annotated) dropdown choice."""
    return (text or "").split(" -- ")[0].split(" \u2014 ")[0].strip()

# PR1 status field -> what the gauge is telling you.
PRESSURE_STATUS = {
    0: "Measurement data okay",
    1: "Underrange",
    2: "Overrange",
    3: "Sensor error",
    4: "Sensor off",
    5: "No sensor",
    6: "Identification error",
}

# UNI reply -> unit name. The TPG displays and reports in whichever of these
# is selected on its front panel; the module reads it rather than assuming
# mbar, so the data file is always labelled with the truth.
PRESSURE_UNITS = {
    0: "mbar",
    1: "Torr",
    2: "Pa",
    3: "micron",
    4: "hPa",
    5: "Volt",
}


def parse_pressure_reply(reply):
    """Turn a PR1 reply into (status_code, value_float).

    A well-formed reply is "0,+1.0000E-03". Anything else is a protocol
    fault worth reporting by name, not a silent NaN -- a pump-down log that
    quietly fills with zeros is worse than one that stops and says why.
    """
    parts = [p.strip() for p in str(reply).split(',')]
    if len(parts) < 2:
        raise ValueError(f"Malformed PR1 reply: {reply!r}")
    try:
        status = int(parts[0])
    except ValueError:
        raise ValueError(f"Non-numeric status in PR1 reply: {reply!r}")
    try:
        value = float(parts[1])
    except ValueError:
        raise ValueError(f"Non-numeric pressure in PR1 reply: {reply!r}")
    return status, value


def parse_unit_reply(reply):
    """Turn a UNI reply into a unit name; unknown codes keep their number.

    An unrecognised code must not stop a run -- the pressure is still valid,
    only its label is in doubt, so the label says so and logging continues.
    """
    try:
        code = int(str(reply).strip())
    except ValueError:
        return "unknown"
    return PRESSURE_UNITS.get(code, f"unit-{code}")


def status_text(code):
    """Human-readable form of a PR1 status code."""
    return PRESSURE_STATUS.get(code, f"Unknown status {code}")


def format_pressure(value, unit):
    """Vacuum spans decades, so pressure is always shown in exponent form."""
    return f"{value:.3E} {unit}"


# -------------------------------------------------------------------------------
# --- BACKEND INSTRUMENT CONTROL ---
# -------------------------------------------------------------------------------

class TPG361_Backend:
    """Read-only serial link to a Pfeiffer TPG 361 SingleGauge.

    Nothing in this class writes a setting to the controller. The three
    mnemonics used (AYT, UNI, PR1) are all queries, so attaching this
    module to a gauge that is already guarding a running experiment cannot
    change what that gauge does.
    """

    TIMEOUT_MS = 4000

    def __init__(self, visa_address, baud_rate=9600):
        self.visa_address = normalise_resource(visa_address)
        self.baud_rate = int(baud_rate)
        self.instrument = None
        self.unit = "mbar"
        self.identity = ""
        self._rm = None
        try:
            self.connect()
        except Exception:
            # A wrong port or baud fails inside connect() after the port is
            # already open. The GUI never gets this object to close, and a
            # COM port left open is "busy" to the next Start, so let go of
            # it here before the error travels on.
            self.close()
            raise

    # ------------------------------------------------------------------ link
    def connect(self):
        """Open the COM port or TCP socket and confirm the controller answers."""
        self._rm = pyvisa.ResourceManager()
        self.instrument = self._rm.open_resource(self.visa_address)
        self.instrument.timeout = self.TIMEOUT_MS

        # 8-N-1, no handshake: the TPG 36x factory setting. Each attribute is
        # set on its own because a backend that rejects one (pyvisa-py does
        # not expose flow control on every platform) must not cost us the
        # rest of the configuration. Over Ethernet there is no UART to set
        # up, so the block is skipped rather than producing five warnings.
        serial_settings = []
        if not is_network_resource(self.visa_address):
            serial_settings = [('baud_rate', self.baud_rate), ('data_bits', 8)]
        if serial_settings and visa_constants is not None:
            serial_settings += [
                ('parity', visa_constants.Parity.none),
                ('stop_bits', visa_constants.StopBits.one),
                ('flow_control', visa_constants.ControlFlow.none),
            ]
        for attr, value in serial_settings:
            try:
                setattr(self.instrument, attr, value)
            except Exception as e:
                print(f"  Serial attribute '{attr}' not settable: {e}")

        self.instrument.write_termination = '\r\n'
        self.instrument.read_termination = '\r\n'

        # ETX clears any half-finished exchange left by a previous program
        # that wrote a mnemonic and never sent the ENQ. It is the one control
        # character the protocol defines for exactly this, and it changes no
        # setting. Sent raw, unacknowledged, and any stale bytes are dropped.
        try:
            self.instrument.write_raw(ETX.encode('ascii'))
            time.sleep(0.1)
            self._drain()
        except Exception:
            pass

        self.identity = self.query_mnemonic('AYT')
        print(f"TPG 361 Connected: {self.identity}")
        self.unit = parse_unit_reply(self.query_mnemonic('UNI'))
        print(f"TPG 361 reporting in: {self.unit}")

    def _drain(self):
        """Throw away anything already sitting in the input buffer."""
        original = self.instrument.timeout
        try:
            self.instrument.timeout = 120
            while True:
                self.instrument.read()
        except Exception:
            pass
        finally:
            self.instrument.timeout = original

    def query_mnemonic(self, mnemonic):
        """Run one full mnemonic / ACK / ENQ / data exchange.

        The ACK line is read in a short loop: a controller that was mid-reply
        when we opened the port can hand back one stale line before its ACK,
        and treating that as a failure would make every fresh connection look
        broken.
        """
        if self.instrument is None:
            raise IOError("TPG 361 is not connected.")

        self.instrument.write(mnemonic)

        acknowledged = False
        for _ in range(3):
            reply = self.instrument.read()
            if ACK in reply:
                acknowledged = True
                break
            if NAK in reply:
                raise IOError(
                    f"TPG 361 rejected '{mnemonic}' (NAK). Check that the "
                    "mnemonic is supported and the gauge is fitted.")
        if not acknowledged:
            raise IOError(f"No ACK from the TPG 361 for '{mnemonic}'.")

        # ENQ carries no terminator -- write() would append CRLF and the
        # controller would sit there waiting instead of answering.
        self.instrument.write_raw(ENQ)
        return self.instrument.read().strip()

    # --------------------------------------------------------------- reading
    def read_pressure(self):
        """One PR1 reading as (status_code, value, unit)."""
        status, value = parse_pressure_reply(self.query_mnemonic('PR1'))
        return status, value, self.unit

    def reconnect(self):
        """Close and re-open the port, re-reading identity and unit.

        Used by the worker's retry-forever loop. Re-reading UNI matters: if
        somebody power-cycled the controller and it came back on a different
        display unit, the rest of the file would otherwise be mislabelled.
        """
        try:
            self.close()
        except Exception as e:
            print(f"  Pre-reconnect cleanup warning: {e}")
        self.connect()

    def close(self):
        """Close the serial link. Never raises.

        Only the session is closed, never the ResourceManager: pyvisa hands
        every caller the same shared manager, and closing it would also close
        any other session open in this process.
        """
        if self.instrument is not None:
            try:
                self.instrument.close()
            except Exception as e:
                print(f"Warning: issue during TPG 361 shutdown: {e}")
            finally:
                self.instrument = None
        self._rm = None


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------

class PressureMonitorGUI:
    PROGRAM_VERSION = "1.0"
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    # Windows keep-awake flags (SetThreadExecutionState)
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    # Reconnect wait ladder, seconds. Caps rather than growing forever: a
    # pump-down that recovers at 03:00 should resume within the minute.
    RECONNECT_BACKOFFS = (5, 10, 30, 60)

    # The controller's BAU parameter offers these five; USB / serial only.
    BAUD_RATES = ("9600", "19200", "38400", "57600", "115200")
    # Verified lab TPG 361 defaults (TPG361,PTG28040,44877780 over FTDI FT232R
    # USB-serial VID 0403 / PID 6001, serial AR0JZGTT): USB on COM3 @ 9600 8-N-1.
    # Pre-fills the form only; nothing is opened until the user clicks Start.
    DEFAULT_COMM_TYPE = "usb"
    DEFAULT_PORT = "COM3"
    DEFAULT_BAUD = "9600"
    # Per-host timeouts for the LAN search, kept short: 254 pings at 300 ms
    # on 32 threads is a few seconds, and an AYT to a Pfeiffer host that is
    # not a TPG (a turbo controller, say) must not hang the button.
    LAN_PING_TIMEOUT_MS = 300
    LAN_AYT_TIMEOUT_MS = 1500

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
    FONT_STATUS = ('Segoe UI', 26, 'bold')

    def __init__(self, root):
        self.root = root
        self.root.title("Pfeiffer TPG 361 Pressure Logger")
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
        self.stop_event = threading.Event()
        self.start_time = None
        self.backend = None
        self.file_location_path = ""
        self.data_filepath = None
        self.unit = "mbar"
        self.data_storage = {'time': [], 'pressure': []}
        self.logo_image = None
        self.data_queue = queue.Queue()
        self.measurement_thread = None
        self._poll_id = None        # the drain's pending root.after() id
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
            'Status.TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD,
            font=self.FONT_STATUS)
        style.configure(
            'StatusSub.TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_SUB_LABEL)
        style.configure('TCheckbutton',
                        background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT,
                        font=self.FONT_BASE)
        style.map('TCheckbutton',
                  background=[('active', self.CLR_BG_DARK)])
        style.configure('TRadiobutton',
                        background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT,
                        font=self.FONT_BASE)
        style.map('TRadiobutton',
                  background=[('active', self.CLR_BG_DARK)])

        # --- Style for Entry and Combobox widgets for better visibility ---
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
        self.create_banner()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        left_panel_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)
        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)

        # --- Make the left panel scrollable ---
        canvas = Canvas(
            left_panel_container, bg=self.CLR_BG_DARK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            left_panel_container, orient="vertical", command=canvas.yview)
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
        """sashpos() has no effect until the PanedWindow is mapped -- an early
        call fails SILENTLY -- so measure the real content width and retry
        until the position verifiably sticks."""
        try:
            self.root.update_idletasks()
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            target = content_w + 30 if content_w > 1 else self.LEFT_PANEL_WIDTH
            self.main_pane.sashpos(0, target)
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))

    def create_header(self):
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')
        self.header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        self.header_frame.pack(side='top', fill='x')

        plotter_button = ttk.Button(
            self.header_frame, text="📈", command=launch_plotter_utility, width=3)
        plotter_button.pack(side='right', padx=10, pady=5)

        gpib_button = ttk.Button(
            self.header_frame, text="📟", command=launch_gpib_scanner, width=3)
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
            self.header_frame, text=_vs_icon, style=_vs_style,
            command=lambda: launch_visa_scanner(needed=None, measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(
            self.header_frame,
            text="Vacuum Pressure Logger",
            bg=self.CLR_HEADER,
            fg=self.CLR_ACCENT_GOLD,
            font=font_title_main).pack(side='left', padx=20, pady=10)
        Label(
            self.header_frame,
            text=f"Version: {self.PROGRAM_VERSION}",
            bg=self.CLR_HEADER,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_BASE).pack(side='right', padx=20, pady=10)

    def create_banner(self):
        """A one-line alert strip under the header.

        This is what replaces the modal dialog once a run has started: a
        messagebox raised at 02:00 blocks the queue drain behind a button
        nobody is there to press, and the log stops. The banner shouts
        without stopping anything.
        """
        self.banner_var = tk.StringVar(value="")
        self.banner = tk.Label(
            self.root, textvariable=self.banner_var, bg=self.CLR_ACCENT_RED,
            fg=self.CLR_HEADER, font=self.FONT_TITLE, anchor='w', padx=12)
        # Not packed yet -- it appears only when there is something to say.

    def _show_banner(self, message):
        self.banner_var.set(message)
        if not self.banner.winfo_ismapped():
            self.banner.pack(side='top', fill='x', after=self.header_frame)

    def _clear_banner(self):
        self.banner_var.set("")
        if self.banner.winfo_ismapped():
            self.banner.pack_forget()

    def create_info_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Information')
        frame.pack(pady=(5, 0), padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(
            frame, width=self.LOGO_SIZE, height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK, highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=(15, 10), pady=10)

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                              Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    self.LOGO_SIZE / 2, self.LOGO_SIZE / 2, image=self.logo_image)
            except Exception as e:
                self.log(f"ERROR: Failed to load logo. {e}")
                logo_canvas.create_text(
                    self.LOGO_SIZE / 2, self.LOGO_SIZE / 2, text="LOGO\nERROR",
                    font=self.FONT_BASE, fill=self.CLR_FG_LIGHT, justify='center')
        else:
            self.log(f"Warning: Logo not found at '{self.LOGO_FILE_PATH}'")
            logo_canvas.create_text(
                self.LOGO_SIZE / 2, self.LOGO_SIZE / 2, text="LOGO\nMISSING",
                font=self.FONT_BASE, fill=self.CLR_FG_LIGHT, justify='center')

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 2, 'bold')
        ttk.Label(
            frame, text="UGC-DAE Consortium for Scientific Research",
            font=institute_font, background=self.CLR_BG_DARK).grid(
            row=0, column=1, padx=10, pady=(10, 0), sticky='sw')
        ttk.Label(
            frame, text="Mumbai Centre", font=institute_font,
            background=self.CLR_BG_DARK).grid(row=1, column=1, padx=10, sticky='nw')

        ttk.Separator(frame, orient='horizontal').grid(
            row=2, column=1, sticky='ew', padx=10, pady=8)

        details_text = ("Program Name: Pressure vs. Time Logger\n"
                        "Instrument: Pfeiffer TPG 361 SingleGauge (USB / Ethernet)\n"
                        "Reading: gauge 1 (PR1), read-only -- no setting is changed")
        ttk.Label(frame, text=details_text, justify='left').grid(
            row=3, column=0, columnspan=2, padx=15, pady=(0, 10), sticky='w')

    def create_input_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Experiment Parameters')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(0, weight=1)

        self.entries = {}
        pady_val = (5, 5)

        Label(frame, text="Log File Name:").grid(
            row=0, column=0, columnspan=2, padx=10, pady=pady_val, sticky='w')
        self.entries["Sample Name"] = ttk.Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=1, column=0, columnspan=2, padx=10, pady=(0, 10), sticky='ew')

        ttk.Label(frame, text="Logging Delay (s):").grid(
            row=2, column=0, padx=10, pady=pady_val, sticky='w')
        self.entries["Delay"] = ttk.Entry(frame, font=self.FONT_BASE)
        self.entries["Delay"].grid(row=3, column=0, padx=10, pady=(0, 5), sticky='ew')
        self.entries["Delay"].insert(0, "2.0")

        ttk.Label(frame, text="Communication Type:").grid(
            row=4, column=0, padx=10, pady=pady_val, sticky='w')
        self.comm_type_var = tk.StringVar(value=self.DEFAULT_COMM_TYPE)
        comm_row = ttk.Frame(frame)
        comm_row.grid(row=5, column=0, padx=10, pady=(0, 6), sticky='ew')
        self.usb_radio = ttk.Radiobutton(
            comm_row, text="USB (FTDI COM port)",
            value="usb", variable=self.comm_type_var,
            command=self._on_comm_type_change)
        self.usb_radio.pack(side='left', padx=(0, 14))
        self.lan_radio = ttk.Radiobutton(
            comm_row, text="Ethernet (LAN, TCP 8000)",
            value="lan", variable=self.comm_type_var,
            command=self._on_comm_type_change)
        self.lan_radio.pack(side='left')

        ttk.Label(frame, text="TPG 361 Address (COM port, IP address or VISA):").grid(
            row=6, column=0, padx=10, pady=pady_val, sticky='w')
        # Editable, not readonly: a COM port that VISA does not enumerate,
        # or an IP address (which VISA never enumerates), can be typed in
        # by hand -- "COM3", "192.168.1.50" and full VISA strings all work.
        self.port_cb = ttk.Combobox(frame, font=self.FONT_BASE)
        # Pre-filled with the lab gauge's port (FTDI USB -> COM3). Nothing is
        # opened until Start; overwrite it, or use Scan / Find, elsewhere.
        self.port_cb.set(self.DEFAULT_PORT)
        self.port_cb.grid(row=7, column=0, padx=10, pady=(0, 0), sticky='ew')
        self.address_hint_lbl = ttk.Label(
            frame,
            text="Lab default: USB on COM3 @ 9600 baud (8-N-1)  |  or IP / ASRL3::INSTR",
            font=self.FONT_SUB_LABEL)
        self.address_hint_lbl.grid(
            row=8, column=0, padx=10, pady=(0, 6), sticky='w')

        ttk.Label(frame, text="Baud Rate (USB / serial only, ignored over LAN):").grid(
            row=9, column=0, padx=10, pady=pady_val, sticky='w')
        self.baud_cb = ttk.Combobox(frame, font=self.FONT_BASE, state='readonly',
                                    values=self.BAUD_RATES)
        self.baud_cb.set(self.DEFAULT_BAUD)   # TPG 36x factory & lab default
        self.baud_cb.grid(row=10, column=0, padx=10, pady=(0, 10), sticky='ew')

        self.log_scale_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            frame, text="Logarithmic pressure axis",
            variable=self.log_scale_var,
            command=self._apply_axis_scale).grid(
            row=11, column=0, padx=10, pady=(0, 5), sticky='w')

        find_row = ttk.Frame(frame)
        find_row.grid(row=12, column=0, padx=10, pady=4, sticky='ew')
        find_row.columnconfigure(0, weight=1)
        find_row.columnconfigure(1, weight=1)
        self.scan_button = ttk.Button(
            find_row, text="Scan for USB / Serial Ports",
            command=self._scan_for_serial_ports)
        self.scan_button.grid(row=0, column=0, sticky='ew', padx=(0, 5))
        self.lan_button = ttk.Button(
            find_row, text="Find on LAN", command=self._find_on_lan)
        self.lan_button.grid(row=0, column=1, sticky='ew', padx=(5, 0))
        # Off by default: a ping sweep touches every address on the subnet.
        # The ARP table alone is enough once the gauge has spoken to anyone.
        self.lan_sweep_var = tk.BooleanVar(value=False)
        self.lan_sweep_chk = ttk.Checkbutton(
            find_row, text="Ping-sweep the local subnet first (if the ARP table is empty)",
            variable=self.lan_sweep_var)
        self.lan_sweep_chk.grid(
            row=1, column=0, columnspan=2, sticky='w', pady=(2, 0))
        self.file_button = ttk.Button(
            frame, text="Browse Save Location...", command=self._browse_file_location)
        self.file_button.grid(row=13, column=0, padx=10, pady=4, sticky='ew')

        control_frame = ttk.Frame(frame)
        control_frame.grid(row=14, column=0, padx=10, pady=(10, 10), sticky='ew')
        control_frame.columnconfigure(0, weight=1)
        control_frame.columnconfigure(1, weight=1)

        self.start_button = ttk.Button(
            control_frame, text="Start Logging", command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(row=0, column=0, sticky='ew', padx=(0, 5))
        self.stop_button = ttk.Button(
            control_frame, text="Stop", command=self.stop_measurement,
            style='Stop.TButton', state='disabled')
        self.stop_button.grid(row=0, column=1, sticky='ew', padx=(5, 0))
        self._sync_comm_controls()

    def create_status_frame(self, parent):
        """Live pressure, plus the gauge's own status line underneath it."""
        frame = ttk.LabelFrame(parent, text='Live Status')
        frame.pack(pady=5, padx=10, fill='x')

        status_inner_frame = ttk.Frame(frame, style='TFrame')
        status_inner_frame.pack(fill='x', expand=True, padx=5, pady=5)

        self.pressure_label_var = tk.StringVar(value="-.---E+00 mbar")
        ttk.Label(
            status_inner_frame, textvariable=self.pressure_label_var,
            style='Status.TLabel', anchor='center', padding=(0, 10)).pack(
            pady=(10, 0), fill='x')

        self.gauge_status_var = tk.StringVar(value="Not connected")
        ttk.Label(
            status_inner_frame, textvariable=self.gauge_status_var,
            style='StatusSub.TLabel', anchor='center').pack(pady=(0, 10), fill='x')

    def create_console_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Console Output', style='TLabelframe')
        frame.pack(pady=5, padx=10, fill='x', expand=True)
        self.console_widget = scrolledtext.ScrolledText(
            frame, state='disabled', bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE, wrap='word', bd=0, relief='flat')
        self.console_widget.pack(pady=5, padx=5, fill='both', expand=True)
        self.log("Console initialized. Defaults match the lab TPG 361: USB "
                 "(FTDI COM3 @ 9600 baud, 8-N-1). You can also switch to "
                 "Ethernet (TCP 8000) or use Scan / Find, then Start.")
        if not PYVISA_AVAILABLE:
            self.log("CRITICAL: PyVISA not found.")
        return frame

    def create_graph_frame(self, parent):
        graph_container = ttk.LabelFrame(parent, text='Live Graph')
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)

        self.figure = Figure(figsize=(8, 8), dpi=100, facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)

        self.ax_main = self.figure.add_subplot(1, 1, 1)
        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=3, linestyle='-')
        self.ax_main.set_title("Pressure vs. Time", fontweight='bold')
        self.ax_main.set_xlabel("Elapsed Time (s)")
        self.ax_main.set_ylabel("Pressure (mbar)")
        self.ax_main.grid(True, which='both', linestyle='--', alpha=0.6)
        self._apply_axis_scale()

        self.figure.tight_layout(pad=3.0)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def _sync_comm_controls(self):
        """Sync hint text and baud widget state to comm_type_var without
        ever overwriting the address box."""
        is_lan = self.comm_type_var.get() == "lan"
        if is_lan:
            self.address_hint_lbl.config(
                text="Ethernet: enter IP or hostname (TCP port 8000 implied), e.g. 192.168.1.50")
            self.baud_cb.config(state='disabled')
        else:
            self.address_hint_lbl.config(
                text="Lab default: USB on COM3 @ 9600 baud (8-N-1)  |  e.g. COM3, ASRL3::INSTR")
            self.baud_cb.config(state='readonly')

    def _on_comm_type_change(self):
        """Handle a user click on the USB / Ethernet radio buttons."""
        self._sync_comm_controls()
        is_lan = self.comm_type_var.get() == "lan"
        cur_raw = resource_from_choice(self.port_cb.get())
        cur_norm = normalise_resource(cur_raw) if cur_raw else ""
        if is_lan:
            if cur_norm.upper().startswith("ASRL"):
                self.port_cb.set("")
        else:
            if not cur_raw or is_network_resource(cur_norm):
                self.port_cb.set(self.DEFAULT_PORT)

    def _apply_axis_scale(self):
        """Log or linear y-axis.

        Log is the default: a pump-down runs from 1000 mbar to 1e-6 mbar and
        on a linear axis the whole interesting half of that is a flat line on
        the floor. Linear stays available for a gauge held at one pressure.
        """
        try:
            self.ax_main.set_yscale('log' if self.log_scale_var.get() else 'linear')
            self.ax_main.relim()
            self.ax_main.autoscale_view()
            self.canvas.draw_idle()
        except Exception as e:
            self.log(f"Axis scale change failed: {e}")

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', f"[{timestamp}] {message}\n")
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    def _set_keep_awake(self, enable):
        """Stop Windows from sleeping mid-run (display may still sleep).
        Best-effort no-op on other platforms."""
        try:
            flags = self.ES_CONTINUOUS | (self.ES_SYSTEM_REQUIRED if enable else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    def _beep(self, times=1):
        """Audible alert. Beeps in a daemon thread so the GUI never blocks;
        falls back to the Tk bell. Used instead of a modal dialog on
        unattended-run events."""
        def _ring():
            for _ in range(times):
                if HAS_WINSOUND and platform.system() == "Windows":
                    winsound.Beep(880, 250)
                else:
                    try:
                        self.root.bell()
                    except Exception:
                        return
                time.sleep(0.15)
        threading.Thread(target=_ring, daemon=True).start()

    # ------------------------------------------------------------------ run
    def start_measurement(self):
        if self.is_running:
            return      # idempotent: a double-click must not start two runs
        try:
            # A worker from the last run can still be inside a 4 s gauge
            # timeout after Stop. Two threads on one port would interleave
            # their MNE/ACK/ENQ exchanges, so wait for it to let go first.
            old = self.measurement_thread
            if old is not None and old.is_alive():
                old.join(timeout=10)
                if old.is_alive():
                    raise RuntimeError(
                        "The previous run is still releasing the gauge. "
                        "Try Start again in a few seconds.")
            params = {
                'sample_name': self.entries["Sample Name"].get().strip(),
                'delay': float(self.entries["Delay"].get()),
                'port': normalise_resource(resource_from_choice(self.port_cb.get())),
                'baud': self.baud_cb.get().strip(),
            }
            if not all(params.values()) or not self.file_location_path:
                raise ValueError(
                    "Log file name, delay, gauge address, baud rate and save "
                    "location are all required.")
            self.log(f"Connecting to {params['port']} ...")
            if params['delay'] <= 0:
                raise ValueError("Logging delay must be greater than zero.")

            self.backend = TPG361_Backend(params['port'], params['baud'])
            self.unit = self.backend.unit
            self.log(f"Connected: {self.backend.identity}")
            self.log(f"Gauge reporting in {self.unit}.")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_name = f"{params['sample_name']}_{ts}_Pressure_TPG361.dat"
            self.data_filepath = os.path.join(self.file_location_path, file_name)

            with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([f"# Log File: {params['sample_name']}"])
                writer.writerow([f"# Instrument: Pfeiffer TPG 361 "
                                 f"({self.backend.identity})"])
                writer.writerow([f"# Link: {describe_link(params['port'], params['baud'])}"])
                writer.writerow([f"# Pressure unit: {self.unit}"])
                writer.writerow([f"# Started: "
                                 f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"])
                writer.writerow(["Timestamp", "Elapsed Time (s)",
                                 f"Pressure ({self.unit})", "Status Code",
                                 "Status"])
                f.flush()
                os.fsync(f.fileno())
            self.log(f"Output file created: {os.path.basename(self.data_filepath)}")

            # Fresh event and queue per run: a worker still winding down from
            # the last run keeps its own, so nothing it says afterwards can
            # reach this run's file or banner.
            self.stop_event = threading.Event()
            self.data_queue = queue.Queue()
            self.is_running = True
            self._clear_banner()
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            # The scans share pyvisa's ResourceManager with the run; keep
            # them out of the way while it is logging.
            # Keep the radio selection in sync with the address actually opened
            # (e.g. when an IP is typed directly or set via the Parameter API)
            # without altering the address box.
            if hasattr(self, 'comm_type_var'):
                self.comm_type_var.set(
                    "lan" if is_network_resource(params['port']) else "usb")
                if hasattr(self, '_sync_comm_controls'):
                    self._sync_comm_controls()
            self.scan_button.config(state='disabled')
            self.lan_button.config(state='disabled')
            if hasattr(self, 'lan_sweep_chk'):
                self.lan_sweep_chk.config(state='disabled')
            if hasattr(self, 'usb_radio'):
                self.usb_radio.config(state='disabled')
            if hasattr(self, 'lan_radio'):
                self.lan_radio.config(state='disabled')
            for key in self.data_storage:
                self.data_storage[key].clear()
            self.line_main.set_data([], [])
            self.ax_main.set_ylabel(f"Pressure ({self.unit})")
            self.ax_main.set_title(
                f"Pressure Log: {params['sample_name']}", fontweight='bold')
            self._last_plot_draw = 0.0
            self._plot_dirty = False
            self.canvas.draw_idle()

            self._set_keep_awake(True)   # a pump-down log may run for days
            self.log("Starting pressure logging...")
            self.start_time = time.time()

            # The worker owns the backend from here on and closes it itself,
            # so Stop never closes a session mid-read from the Tk thread.
            backend, self.backend = self.backend, None
            self.measurement_thread = threading.Thread(
                target=self._measurement_worker,
                args=(params['delay'], backend, self.stop_event, self.data_queue),
                daemon=True)
            self.measurement_thread.start()
            self._cancel_poll()
            self._poll_id = self.root.after(100, self._process_data_queue)

        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            # Startup is the one moment somebody IS at the keyboard, so a
            # dialog here is fair -- nothing is running yet to be blocked.
            messagebox.showerror("Initialization Error",
                                 f"Could not start logging.\n{e}")
            if self.backend:
                self.backend.close()
                self.backend = None

    def stop_measurement(self):
        if not self.is_running:
            return
        self.is_running = False
        self.stop_event.set()
        self._cancel_poll()
        # Readings already queued belong in the file; status chatter from a
        # worker that is now winding down does not belong on the banner.
        self._process_data_queue(final=True)
        if getattr(self, '_plot_dirty', False):
            self._refresh_plot(force=True)
        self.log("Logging stopped. Data file is complete on disk.")
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        self.scan_button.config(state='normal')
        self.lan_button.config(state='normal')
        if hasattr(self, 'lan_sweep_chk'):
            self.lan_sweep_chk.config(state='normal')
        if hasattr(self, 'usb_radio'):
            self.usb_radio.config(state='normal')
        if hasattr(self, 'lan_radio'):
            self.lan_radio.config(state='normal')
        # Restore widget states only -- never overwrite the user's address box.
        if hasattr(self, '_sync_comm_controls'):
            self._sync_comm_controls()
        self._set_keep_awake(False)
        self.gauge_status_var.set("Disconnected")

    def _cancel_poll(self):
        if self._poll_id is not None:
            try:
                self.root.after_cancel(self._poll_id)
            except Exception:
                pass
            self._poll_id = None
        flush_id = getattr(self, '_plot_flush_id', None)
        if flush_id is not None:
            try:
                self.root.after_cancel(flush_id)
            except Exception:
                pass
            self._plot_flush_id = None

    def _measurement_worker(self, delay_s, backend, stop_event, out_queue):
        """Worker thread: read, queue, sleep. Never gives up on a comm error.

        A serial cable knocked loose at 02:00 must not end a pump-down log,
        so a read failure backs off and reconnects forever; only Stop ends
        the loop. Everything it touches is passed in and owned by this run,
        and it closes the backend itself on the way out.
        """
        comm_failures = 0
        try:
            while not stop_event.is_set():
                try:
                    status, value, unit = backend.read_pressure()
                    elapsed = time.time() - self.start_time
                    out_queue.put((elapsed, status, value, unit))
                    comm_failures = 0
                    # stop_event.wait() instead of sleep(): Stop stays instant
                    # even with a 60 s logging delay.
                    if stop_event.wait(delay_s):
                        break
                except Exception as e:
                    if stop_event.is_set():
                        break
                    comm_failures += 1
                    out_queue.put(f"LOG:Comm error ({e}). Recovering...")
                    if not self._reconnect_with_backoff(
                            comm_failures, backend, stop_event, out_queue):
                        break
        finally:
            backend.close()

    def _reconnect_with_backoff(self, attempt, backend, stop_event, out_queue):
        """Close and re-open the port, escalating the wait (5 -> 10 -> 30 ->
        60 s cap). Loops until reconnected; returns False only if Stop was
        requested while waiting."""
        while not stop_event.is_set():
            delay_s = self.RECONNECT_BACKOFFS[
                min(attempt - 1, len(self.RECONNECT_BACKOFFS) - 1)]
            out_queue.put(
                f"LOG:Reconnect attempt in {delay_s} s (Stop stays responsive)...")
            if stop_event.wait(delay_s):
                return False
            try:
                backend.reconnect()
                if stop_event.is_set():
                    return False
                out_queue.put("LOG:Reconnected. Resuming logging.")
                out_queue.put("BANNER_CLEAR")
                return True
            except Exception as e:
                attempt += 1
                out_queue.put(f"LOG:Reconnect failed: {e}")
        return False

    def _process_data_queue(self, final=False):
        """Drain the worker's queue on the main thread and update the GUI.

        final=True is Stop's last pass: rows still go to the file, messages
        are dropped. Each item is handled on its own, and the reschedule is
        in a finally, so one bad item can never end the chain and leave the
        worker queueing into a log nobody writes.
        """
        try:
            while True:
                try:
                    item = self.data_queue.get_nowait()
                except queue.Empty:
                    break
                if final and isinstance(item, str):
                    continue
                try:
                    self._handle_queue_item(item)
                except Exception as e:
                    try:
                        self.log(f"ERROR handling a reading: {e}")
                    except Exception:
                        pass
        finally:
            self._poll_id = None
            if self.is_running and not final:
                self._poll_id = self.root.after(200, self._process_data_queue)

    def _handle_queue_item(self, item):
        if isinstance(item, str):
            if item == "BANNER_CLEAR":
                self._clear_banner()
            elif item.startswith("LOG:"):
                message = item[4:]
                self.log(message)
                if "Comm error" in message:
                    self._show_banner(
                        "COMMS LOST — retrying. Logging resumes "
                        "automatically; the file so far is safe.")
                    self._beep(2)
            return

        elapsed, status, value, unit = item
        if unit != self.unit:
            self._unit_changed(elapsed, unit)
        self.pressure_label_var.set(format_pressure(value, unit))
        text = status_text(status)
        self.gauge_status_var.set(text)

        if status == 0:
            self.log(f"P = {format_pressure(value, unit)}")
        else:
            # Logged loudly but not fatal: an underrange on a Pirani
            # is the normal end of a pump-down, not a failure.
            self.log(f"Gauge status {status}: {text}")

        self._write_row(elapsed, value, status, text)

        if status == 0:
            self.data_storage['time'].append(elapsed)
            self.data_storage['pressure'].append(value)
            self._refresh_plot()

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
        self.line_main.set_data(self.data_storage['time'],
                                self.data_storage['pressure'])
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

    def _unit_changed(self, elapsed, unit):
        """The gauge came back from a reconnect in another display unit.

        The column header was written at Start, so the change is recorded
        in the file as a comment row, and the plot restarts rather than
        drawing two units on one axis.
        """
        old, self.unit = self.unit, unit
        stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        self._write_comment(f"# Pressure unit changed from {old} to {unit} "
                            f"at {stamp} (elapsed {elapsed:.2f} s); "
                            f"values below are in {unit}")
        self.log(f"WARNING: gauge unit changed from {old} to {unit}.")
        self._show_banner(f"UNIT CHANGED to {unit} — recorded in the file; "
                          f"the plot restarted.")
        for key in self.data_storage:
            self.data_storage[key].clear()
        self.ax_main.set_ylabel(f"Pressure ({unit})")

    def _write_comment(self, text):
        try:
            with open(self.data_filepath, 'a', newline='', encoding='utf-8') as f:
                csv.writer(f).writerow([text])
                f.flush()
                os.fsync(f.fileno())
        except Exception as e:
            self.log(f"ERROR: could not write to the data file: {e}")

    def _write_row(self, elapsed, value, status, text):
        """Append one row and fsync it.

        fsync, not just flush: a power cut during an unattended run must not
        take the last few minutes of the pump-down with it in an OS buffer.
        """
        try:
            with open(self.data_filepath, 'a', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                                 f"{elapsed:.2f}", f"{value:.4E}", status, text])
                f.flush()
                os.fsync(f.fileno())
        except Exception as e:
            self.log(f"ERROR: could not write data row: {e}")
            self._show_banner(f"FILE WRITE FAILED — {e}")

    # ---------------------------------------------------------------- helpers
    def _scan_for_serial_ports(self):
        """List the ASRL (serial) resources VISA knows about.

        Only ASRL resources are offered, and none of them is opened or
        written to by the scan. The TPG 361 answers a protocol that is not
        SCPI -- a *IDN? aimed at it would go unanswered and could leave its
        state machine mid-exchange -- so identification happens at Start,
        via AYT, on the one port the user picked.
        """
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA not installed.")
            return
        try:
            # Not closed afterwards: the manager is shared process-wide (see
            # TPG361_Backend.close), and listing opens no session.
            rm = pyvisa.ResourceManager()
            self.log("Scanning for serial (ASRL) resources...")
            # Query ASRL resources only so NI-VISA does not perform a GPIB
            # find-listeners pass while another measurement may be running.
            resources = [r for r in rm.list_resources("ASRL?*::INSTR")
                         if r.upper().startswith("ASRL")]
            if resources:
                choices = serial_port_choices(resources)
                for c in choices:
                    self.log(f"  {c}")
                if hasattr(self, 'comm_type_var') and self.comm_type_var.get() != "usb":
                    self.comm_type_var.set("usb")
                    self._sync_comm_controls()
                self.port_cb['values'] = choices
                if not self.port_cb.get():
                    self.port_cb.set(choices[0])
                if not any("FTDI" in c for c in choices):
                    self.log("None of these is an FTDI port. If the gauge is on "
                             "USB, check Device Manager for 'USB Serial Port' "
                             "(Code 28 on FT232R USB UART needs FTDI VCP "
                             "driver 2.12.36.20); if it is on the LAN, switch "
                             "to Ethernet and use Find on LAN.")
            else:
                self.log("No serial resources found. If the gauge is on USB, "
                         "plug it in (Code 28 on FT232R USB UART needs FTDI "
                         "VCP driver 2.12.36.20). If it is on the LAN, switch "
                         "to Ethernet and use Find on LAN.")
        except Exception as e:
            self.log(f"ERROR during serial scan: {e}")

    # ------------------------------------------------------------- LAN find
    def _find_on_lan(self):
        """Locate a TPG 36x on the local network without knowing its IP.

        1. Optionally ping every host on the PC's own /24 subnets so the
           ARP table is populated (off by default).
        2. Read the ARP table and keep only MACs with Pfeiffer's OUI.
        3. Send AYT -- read-only -- to those hosts on port 8000, and only
           those, to tell a TPG from any other Pfeiffer box on the LAN.
        Runs in a thread; the GUI hears back via root.after().
        """
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA not installed.")
            return
        self.lan_button.config(state='disabled')
        sweep = self.lan_sweep_var.get()
        threading.Thread(target=self._find_on_lan_worker, args=(sweep,),
                         daemon=True).start()

    def _ui(self, fn, *args):
        """Run fn(*args) on the Tk thread; ignore if window already closed."""
        def _safe_call():
            try:
                fn(*args)
            except (tk.TclError, RuntimeError):
                pass
        try:
            self.root.after(0, _safe_call)
        except (tk.TclError, RuntimeError):
            pass

    @staticmethod
    def _local_subnets():
        """The /24 networks this PC has an IPv4 address on."""
        nets = []
        try:
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
                try:
                    net = ipaddress.ip_network(f"{ip}/24", strict=False)
                except ValueError:
                    continue
                if not net.is_loopback and net not in nets:
                    nets.append(net)
        except Exception:
            pass
        return nets

    def _ping(self, ip):
        if platform.system() == "Windows":
            cmd = ["ping", "-n", "1", "-w", str(self.LAN_PING_TIMEOUT_MS), str(ip)]
            flags = {'creationflags': 0x08000000}          # CREATE_NO_WINDOW
        else:
            cmd = ["ping", "-c", "1", "-W", "1", str(ip)]
            flags = {}
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=self.LAN_PING_TIMEOUT_MS / 1000 + 2, **flags)
        except Exception:
            pass

    @staticmethod
    def _arp_table():
        try:
            out = subprocess.run(["arp", "-a"], capture_output=True, text=True,
                                 timeout=10)
            return out.stdout
        except Exception:
            return ""

    def _ayt_at(self, ip):
        """AYT to one host on port 8000. Returns the identity or None."""
        resource = f"TCPIP0::{ip}::{TPG_TCP_PORT}::SOCKET"
        inst = None
        try:
            inst = pyvisa.ResourceManager().open_resource(resource)
            inst.timeout = self.LAN_AYT_TIMEOUT_MS
            inst.write_termination = '\r\n'
            inst.read_termination = '\r\n'
            inst.write('AYT')
            reply = inst.read()
            if ACK not in reply:
                return None
            inst.write_raw(ENQ)
            return inst.read().strip()
        except Exception:
            return None
        finally:
            # The session only; the shared manager stays open (a running
            # log is using it).
            try:
                if inst is not None:
                    inst.close()
            except Exception:
                pass

    def _find_on_lan_worker(self, sweep):
        try:
            if sweep:
                nets = self._local_subnets()
                if not nets:
                    self._ui(self.log, "No IPv4 network on this PC to sweep.")
                for net in nets:
                    self._ui(self.log, f"Ping-sweeping {net} ...")
                    with ThreadPoolExecutor(max_workers=32) as pool:
                        list(pool.map(self._ping, net.hosts()))

            self._ui(self.log, "Reading the ARP table for Pfeiffer (00-A0-41) MACs...")
            hosts = pfeiffer_hosts_from_arp(self._arp_table())
            if not hosts:
                self._ui(self.log,
                         "No Pfeiffer MAC in the ARP table. Either the gauge "
                         "is not on this network yet, or nothing has talked to "
                         "it: tick the ping-sweep box and try again, read the "
                         "IP off the gauge's front panel (Ethernet parameter "
                         "group), or run Pfeiffer's Ethernet Configuration Tool.")
                return

            found = []
            for ip in hosts:
                identity = self._ayt_at(ip)
                if identity:
                    self._ui(self.log, f"  {ip}: {identity}")
                    found.append(ip)
                else:
                    self._ui(self.log, f"  {ip}: Pfeiffer device, no TPG reply on "
                                       f"port {TPG_TCP_PORT} (not the gauge, or "
                                       "its protocol setting is not Mnemonic).")
            if found:
                choices = [f"TCPIP0::{ip}::{TPG_TCP_PORT}::SOCKET" for ip in found]
                self._ui(self._offer_lan_choices, choices)
            else:
                self._ui(self.log, "No TPG answered. Check the gauge's Ethernet "
                                   "settings (PRO / protocol should allow "
                                   "Mnemonics) and try again.")
        except Exception as e:
            self._ui(self.log, f"ERROR during LAN search: {e}")
        finally:
            # Stays disabled if a run started meanwhile; Stop re-enables it.
            self._ui(lambda: None if self.is_running
                     else self.lan_button.config(state='normal'))

    def _offer_lan_choices(self, choices):
        if self.is_running:
            return
        if hasattr(self, 'comm_type_var'):
            self.comm_type_var.set("lan")
            self._sync_comm_controls()
        self.port_cb['values'] = choices
        self.port_cb.set(choices[0])
        self.log(f"Gauge address set to {choices[0]}. Press Start.")

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        if self.is_running:
            if not messagebox.askyesno("Exit", "Logging is running. Stop and exit?"):
                return
            self.stop_measurement()
        else:
            self._cancel_poll()
        worker = getattr(self, 'measurement_thread', None)
        if worker is not None and worker.is_alive():
            worker.join(timeout=5.0)
        if self.backend:
            self.backend.close()
            self.backend = None
        self._set_keep_awake(False)
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main():
    root = tk.Tk()
    PressureMonitorGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
