'''
 PROGRAM:      Novocontrol Alpha-AN Frequency Scan GUI (32-bit, raw NI-488.2)
 EDITION:      This is the 32-bit / no-VISA twin of
               Frequency_Scan_AlphaAN_GUI.py, for the Novocontrol BDS PC
               whose only working GPIB stack is a 32-bit gpib-32.dll with no
               VISA GPIB interface configured. There
               pyvisa.ResourceManager().list_resources() returns nothing
               however healthy the bus is. Everything below the transport is
               identical to the VISA edition: same command flow, same safety
               ceilings, same ack protocol, same WinDETA export.

               RUN IT IN 32-BIT PYTHON:

                   py -3.10-32 Frequency_Scan_AlphaAN_32bit_GUI.py

               matplotlib (and Pillow, for the logo) must be installed in
               that interpreter. A 64-bit run reports the wrong bitness and
               refuses to open rather than failing obscurely.

               The two editions are separate files by choice, so the proven
               VISA program is never disturbed by work on this one. A fix to
               the sweep logic, the safety ceilings or the export format has
               to be made in BOTH.

 PURPOSE:      Fixed-temperature broadband frequency scan on a Novocontrol
               Alpha-AN mainframe with a ZG4 sample interface, over direct
               GPIB. Sweeps one of three frozen series (20 Hz - 1 MHz,
               20 Hz - 10 MHz, or the E4980A's 40 Hz - 2 MHz list) or a
               comma-separated list the user
               types (each value checked against the 3e-6 Hz - 20 MHz
               generator span), converts the measured complex impedance to permittivity,
               electric modulus and AC conductivity, and writes a
               WinDETA-compatible file alongside a PICA .dat for the
               built-in Plotter.

               Commands are Novocontrol proprietary (not SCPI), taken from
               the Alpha-AN Impedance Analyzer manual. Command flow was
               cross-checked against JUMP (github.com/JMoVS/JUMP, MIT);
               no code was copied.

               SAFETY: this module never uses DC bias. DCV/DCE are never
               transmitted (the analyzer does have DC bias - see
               INSTRUMENT). Every exit path drives the generator to a
               safe state before releasing the GPIB handle.

 INSTRUMENT:   The lab system this module was written for, read from
               WinALPHA's auto-detect on 22 Oct 2026:
                 Analyzer   Novocontrol ALPHA ("ALPHA, BETA Analyzer"),
                            SN 284
                 Interface  ZG4 sample cell interface, SN 284-0
                 *IDN?      ALPHA Analyzer, Novocontrol Technologies,
                            6.25_200_40_284_ANB_16012009_G2
                 GPIB       address 10 on the BDS PC's NI GPIB card; a
                            Keysight E4991B shares that bus at 17
                 DC bias    +/-40 V, 70 mA: ANB = 20 MHz mainframe (AN) with
                            dc bias option B (novocontrol.de/php/ana_alpha_main.php);
                            not measured on this unit. Limits:
                            Alpha-A User's Manual, Issue 7/2019 Rev. 3.5, p. 173
'''

import tkinter as tk
from tkinter import (
    ttk,
    Label,
    Entry,
    LabelFrame,
    filedialog,
    messagebox,
    scrolledtext,
    Canvas,
)
import os
import json
import math
import time
import queue
import sys  # TerminalTee swaps sys.stdout / sys.stderr
import atexit
import runpy
import threading
import traceback
from datetime import datetime, timezone
from multiprocessing import Process

import matplotlib as mpl
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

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



def run_script_process(script_path):
    """Wrapper to execute a script using runpy in its own directory."""
    try:
        os.chdir(os.path.dirname(script_path))
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")


def launch_list_maker():
    """Finds and launches the List Maker utility in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        maker_path = os.path.join(
            script_dir, "..", "utils", "List_Maker_GUI.py"
        )
        if not os.path.exists(maker_path):
            messagebox.showerror(
                "File Not Found",
                f"List Maker not found at expected path:\n{maker_path}",
            )
            return
        Process(target=run_script_process, args=(maker_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch List Maker: {e}"
        )


def launch_plotter_utility():
    """Finds and launches the plotter utility script in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        plotter_path = os.path.join(
            script_dir, "..", "utils", "PlotterUtil_GUI.py"
        )
        if not os.path.exists(plotter_path):
            messagebox.showerror(
                "File Not Found",
                f"Plotter utility not found at expected path:\n{plotter_path}",
            )
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch Plotter Utility: {e}"
        )


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(
            script_dir, "..", "utils", "GPIB_Scanner_32bit_GUI.py"
        )
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found",
                f"GPIB Scanner not found at expected path:\n{scanner_path}",
            )
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch GPIB Scanner: {e}"
        )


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

# ===============================================================================
# BACK END TRANSPORT - raw NI-488.2 through ctypes. No pyvisa, no VISA.
#
# On the Novocontrol BDS PC the only working GPIB stack is a 32-bit
# gpib-32.dll with no VISA GPIB interface configured, so
# pyvisa.ResourceManager().list_resources() returns nothing however healthy
# the bus is. AlphaGpibSession below presents the same handful of methods the
# measurement code already uses (write / read / query / read_stb /
# wait_for_srq / close, plus the timeout and termination attributes), so every
# command site in this file is byte-for-byte the same as in the VISA edition.
#
# A 32-bit DLL can only be driven from 32-bit Python. Run this module with
# 'py -3.10-32'; matplotlib (and Pillow, for the logo) must be installed in
# that interpreter.
# ===============================================================================

import ctypes
import struct

# --- NI-488.2 status bits (ibsta) ---
ERR = 1 << 15    # error: consult iberr -- and ONLY then, it is stale otherwise
TIMO = 1 << 14   # timeout
END = 1 << 13    # EOI (or EOS) seen: full response received
RQS = 1 << 11    # device is requesting service (SRQ)
CMPL = 1 << 8    # I/O complete

# --- NI-488.2 timeout codes, seconds -> code ---
# The Alpha needs a long ceiling: a single MTM point at the bottom of the
# sweep is slow, and the VISA edition sets 60 s. There is no 60 s code, so
# _timeout_code always rounds UP (60 s -> T100s). Rounding down would abort
# legitimate low-frequency points.
TIMEOUT_CODES = ((0.3, 10), (1, 11), (3, 12), (10, 13), (30, 14),
                 (100, 15), (300, 16), (1000, 17))

IBERR_MEANINGS = {
    0: "EDVR: system error (board index not present / driver not bound)",
    1: "ECIC: board is not Controller-In-Charge",
    2: "ENOL: no listener at that address (device off / wrong address?)",
    3: "EADR: board not addressed correctly",
    4: "EARG: invalid argument",
    5: "ESAC: board is not the system controller",
    6: "EABO: I/O aborted (timeout -- device present but silent?)",
    7: "ENEB: no such GPIB board index (driver/board configuration)",
    8: "EDMA: DMA error",
    10: "EOIP: asynchronous I/O in progress",
    11: "ECAP: capability not available",
    12: "EFSO: file system error",
    14: "EBUS: command byte transfer error",
    15: "ESTB: serial poll status byte lost",
    16: "ESRQ: SRQ line stuck on",
    20: "ETAB: table overflow",
    28: "EPWR: interface has lost power",
}

# GPIB primary addresses that may hold an instrument. 0 is the controller
# board itself and 31 is UNL/UNT, so neither is probed.
SCAN_ADDRESSES = range(1, 31)

# Boards looked at by the bus census, in order.
SCAN_BOARDS = (0, 1)

# The Alpha's address on the BDS bus, as WinALPHA's auto-detect reports it
# ("Found device: Address: 10 - IDN string: ALPHA Analyzer, ..."). The
# Keysight E4991B shares the bus at 17, so a scan finds two listeners.
DEFAULT_ALPHA_PAD = 10


class GpibError(RuntimeError):
    """Any failure reported by the NI-488.2 driver."""

    def __init__(self, message, iberr=None):
        super().__init__(message)
        self.iberr = iberr


# iberr for "no listener". A write that fails with it put no data byte on
# the bus, so it is the one GPIB error that is always safe to retry.
ENOL_CODE = 2

# iberr of a transfer that ran into its timeout. While the Alpha restarts it
# can also be addressed but not take or send data yet; the 32-bit diagnostic
# (Alpha_GPIB_Diagnostic_32bit.py) waits through both.
EABO_CODE = 6

# iberr when the board is not Controller-In-Charge. Typically left behind by
# another GPIB program (WinALPHA / WinDETA); cleared by ibsic, which asserts
# Interface Clear and makes the System Controller board CIC again. NI:
# "Often ECIC errors are caused when you do not send an interface clear at
# the start of your program" (GPIB Error Codes and Common Solutions).
ECIC_CODE = 1


def iberr_text(code):
    if code is None:
        return "iberr unavailable"
    return IBERR_MEANINGS.get(code, f"iberr={code} (unknown)")


def sta_text(sta):
    bits = [name for mask, name in ((ERR, "ERR"), (TIMO, "TIMO"),
                                    (END, "END"), (RQS, "RQS"),
                                    (CMPL, "CMPL")) if sta & mask]
    return f"0x{sta & 0xFFFF:04X} [{' '.join(bits) or 'none'}]"


def _timeout_code(seconds):
    """Nearest NI-488.2 timeout code at or ABOVE the requested seconds."""
    for limit, code in TIMEOUT_CODES:
        if seconds <= limit:
            return code
    return TIMEOUT_CODES[-1][1]


def find_dll_candidates():
    """The standard GPIB DLL locations, tried once each -- no disk hunting.

    From a 32-bit process Windows redirects System32 to SysWOW64, so the
    System32 entry is what actually delivers the 32-bit gpib-32.dll.
    SysWOW64 is listed too, so a 64-bit run can at least report that the
    32-bit library exists (it refuses to load it, WinError 193).
    """
    windir = os.environ.get("SystemRoot", r"C:\Windows")
    paths = (
        os.path.join(windir, "System32", "gpib-32.dll"),
        os.path.join(windir, "System32", "ni4882.dll"),
        os.path.join(windir, "SysWOW64", "gpib-32.dll"),
    )
    seen, ordered = set(), []
    for path in paths:
        key = os.path.normcase(path)
        if key not in seen and os.path.isfile(path):
            seen.add(key)
            ordered.append(path)
    return ordered


def _bind(lib, name, argtypes, restype=ctypes.c_int):
    try:
        function = getattr(lib, name)
    except AttributeError:
        return None
    function.argtypes = argtypes
    function.restype = restype
    return function


class RawGpib:
    """Minimal ctypes binding of the traditional NI-488.2 API.

    Deliberately does not touch ibfind: the 32-bit library on the Novocontrol
    PC exports ibfindA/ibfindW only, so board-level work goes through the
    board index directly (0-3 are valid board descriptors).
    """

    def __init__(self, dll_path):
        self.path = dll_path
        lib = self.lib = ctypes.WinDLL(dll_path)
        c_int, c_size_t = ctypes.c_int, ctypes.c_size_t

        self.ibdev = _bind(lib, "ibdev", [c_int] * 6)
        self.ibonl = _bind(lib, "ibonl", [c_int, c_int])
        self.ibwrt = _bind(lib, "ibwrt", [c_int, ctypes.c_char_p, c_size_t])
        self.ibrd = _bind(lib, "ibrd", [c_int, ctypes.c_char_p, c_size_t])
        self.ibtmo = _bind(lib, "ibtmo", [c_int, c_int])
        self.ibwait = _bind(lib, "ibwait", [c_int, c_int])
        self.ibrsp = _bind(lib, "ibrsp", [c_int, ctypes.POINTER(ctypes.c_char)])
        self.ibln = _bind(
            lib, "ibln",
            [c_int, c_int, c_int, ctypes.POINTER(ctypes.c_short)])

        missing = [name for name in ("ibdev", "ibonl", "ibwrt", "ibrd",
                                     "ibtmo", "ibwait", "ibrsp", "ibln")
                   if getattr(self, name) is None]
        if missing:
            raise OSError(
                f"{os.path.basename(dll_path)} lacks required exports: "
                f"{', '.join(missing)}")

        # Optional: only needed to recover from ECIC.
        self.ibsic = _bind(lib, "ibsic", [c_int])
        # Optional: device clear after a timed-out *IDN? try.
        self.ibclr = _bind(lib, "ibclr", [c_int])

        self._thread_iberr = _bind(lib, "ThreadIberr", [])
        self._thread_ibcnt = (_bind(lib, "ThreadIbcntl", [], ctypes.c_long)
                              or _bind(lib, "ThreadIbcnt", [], ctypes.c_long))
        self._ibcnt_var = None
        if self._thread_ibcnt is None:
            for name in ("ibcntl", "ibcnt"):
                try:
                    self._ibcnt_var = ctypes.c_long.in_dll(lib, name)
                    break
                except Exception:
                    continue

    def error_code(self):
        if self._thread_iberr is not None:
            try:
                return self._thread_iberr()
            except Exception:
                return None
        try:
            return ctypes.c_int.in_dll(self.lib, "iberr").value
        except Exception:
            return None

    def count(self):
        if self._thread_ibcnt is not None:
            try:
                return self._thread_ibcnt()
            except Exception:
                return None
        if self._ibcnt_var is not None:
            return self._ibcnt_var.value
        return None

    def listener_at(self, board, pad):
        """ibln: assert a listen address and watch NDAC. Sends no data.

        Returns (present, ibsta); 'present' is None when the call errored,
        which means the board is unusable, not that the address is empty.
        """
        flag = ctypes.c_short(0)
        sta = self.ibln(board, pad, 0, ctypes.byref(flag))
        if sta & ERR:
            return None, sta
        return bool(flag.value), sta

    def reclaim_controller(self, board):
        """ibsic on the board: assert IFC and become Controller-In-Charge.

        IFC resets the GPIB interface of every device on the bus (they are
        unaddressed); it is not a device clear and sends no command bytes,
        so instrument settings and measurements are not touched. Returns
        (ok, message).
        """
        if self.ibsic is None:
            return False, "driver has no ibsic export"
        sta = self.ibsic(board)
        if sta & ERR:
            return False, (f"ibsic failed: {sta_text(sta)}; "
                           f"{iberr_text(self.error_code())}")
        return True, f"Interface Clear sent on board {board}"

    def ensure_controller(self, board, pad, log=print):
        """Probe the board; if it is not CIC, reclaim it once and re-probe.

        Returns (present, ibsta) exactly like listener_at.
        """
        present, sta = self.listener_at(board, pad)
        if present is None and self.error_code() == ECIC_CODE:
            log(f"  board {board} is not Controller-In-Charge (another GPIB "
                f"program such as WinALPHA may have taken the bus). "
                f"Reclaiming it with Interface Clear...")
            ok, message = self.reclaim_controller(board)
            log(f"  {message}")
            if ok:
                present, sta = self.listener_at(board, pad)
        return present, sta

    def open_device(self, board, pad, timeout_code):
        """ibdev with EOI on writes (eot=1) and no EOS byte -- the framing
        the Novocontrol Alpha requires."""
        return self.ibdev(board, pad, 0, timeout_code, 1, 0)


def load_gpib_driver():
    """Returns (RawGpib or None, list of report lines). Never raises."""
    bits = struct.calcsize("P") * 8
    lines = []
    if os.name != "nt":
        return None, ["This edition drives the Windows NI-488.2 DLL; "
                      "on Linux use linux-gpib."]
    candidates = find_dll_candidates()
    if not candidates:
        return None, ["No GPIB driver DLL found in System32 or SysWOW64."]
    for path in candidates:
        try:
            ctypes.WinDLL(path)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 193:
                lines.append(f"{path}: WRONG BITNESS for this {bits}-bit "
                             "Python. Run this module with 'py -3.10-32'.")
            else:
                lines.append(f"{path}: failed to load ({exc}).")
            continue
        try:
            driver = RawGpib(path)
        except OSError as exc:
            lines.append(f"{path}: {exc}")
            continue
        lines.append(f"GPIB driver in use: {path}")
        return driver, lines
    return None, lines


def parse_gpib_address(address):
    """'GPIB0::5::INSTR' or 'GPIB::5' or '5' -> (board, primary address)."""
    text = str(address).strip().upper()
    parts = [p for p in text.replace("::", ":").split(":") if p]
    board, pad = 0, None
    for part in parts:
        if part.startswith("GPIB"):
            tail = part[4:]
            if tail.isdigit():
                board = int(tail)
        elif part.isdigit():
            pad = int(part)
        elif part == "INSTR":
            continue
    if pad is None:
        raise ValueError(f"Cannot read a GPIB address out of {address!r}. "
                         f"Expected something like GPIB0::5::INSTR.")
    if not 1 <= pad <= 30:
        raise ValueError(f"GPIB primary address {pad} is out of range 1-30.")
    return board, pad


class AlphaGpibSession:
    """A pyvisa-shaped session over the raw NI-488.2 driver.

    Only the surface this module actually uses is implemented. The framing is
    fixed at open time to what the Alpha-AN requires -- EOI on writes
    (eot=1), no EOS byte (eos=0) -- so read_termination / write_termination /
    send_end are accepted for source compatibility and, being already true of
    the transport, change nothing.
    """

    # Padding the Alpha adds around EOI-terminated replies.
    RESPONSE_STRIP = b" \t\r\n\x00\x10"

    def __init__(self, driver, board, pad, timeout_ms=60000):
        self._driver = driver
        self.board = board
        self.pad = pad
        self.resource_name = f"GPIB{board}::{pad}::INSTR"
        self._timeout_ms = timeout_ms
        self._handle = driver.open_device(
            board, pad, _timeout_code(timeout_ms / 1000.0))
        if self._handle < 0:
            raise GpibError(
                f"Could not open {self.resource_name}: "
                f"{iberr_text(driver.error_code())}")
        # Present for source compatibility with the VISA edition.
        self.read_termination = ""
        self.write_termination = ""
        self.send_end = True

    # --- pyvisa-shaped attributes ---
    @property
    def timeout(self):
        return self._timeout_ms

    @timeout.setter
    def timeout(self, milliseconds):
        self._set_timeout_seconds(milliseconds / 1000.0)
        self._timeout_ms = milliseconds

    def _set_timeout_seconds(self, seconds):
        sta = self._driver.ibtmo(self._handle, _timeout_code(seconds))
        if sta & ERR:
            raise GpibError(f"ibtmo failed: {sta_text(sta)}; "
                            f"{iberr_text(self._driver.error_code())}")

    # --- transfers ---
    def write(self, command):
        payload = command.encode("ascii")
        sta = self._driver.ibwrt(self._handle, payload, len(payload))
        if sta & ERR:
            code = self._driver.error_code()
            raise GpibError(
                f"write {command!r} failed: {sta_text(sta)}; "
                f"{iberr_text(code)}", iberr=code)
        return len(payload)

    def read(self, max_len=65536):
        buffer = ctypes.create_string_buffer(max_len)
        sta = self._driver.ibrd(self._handle, buffer, max_len)
        if sta & ERR:
            code = self._driver.error_code()
            raise GpibError(
                f"read failed: {sta_text(sta)}; "
                f"{iberr_text(code)}", iberr=code)
        count = self._driver.count()
        if count is not None and 0 <= count <= max_len:
            data = buffer.raw[:count]
        else:
            data = buffer.raw.rstrip(b"\x00")
        return data.strip(self.RESPONSE_STRIP).decode("ascii", "replace")

    def query(self, command):
        self.write(command)
        return self.read()

    def clear(self):
        """Selected device clear: drops a half-received command."""
        if getattr(self._driver, "ibclr", None) is None:
            raise GpibError("the driver has no ibclr export")
        sta = self._driver.ibclr(self._handle)
        if sta & ERR:
            raise GpibError(f"ibclr failed: {sta_text(sta)}; "
                            f"{iberr_text(self._driver.error_code())}")

    # --- status and service request ---
    def read_stb(self):
        """Serial poll. Also clears the device's pending service request."""
        status = ctypes.c_char()
        sta = self._driver.ibrsp(self._handle, ctypes.byref(status))
        if sta & ERR:
            raise GpibError(
                f"serial poll failed: {sta_text(sta)}; "
                f"{iberr_text(self._driver.error_code())}")
        return ord(status.value) if status.value else 0

    def wait_for_srq(self, timeout_ms=25000):
        """Block until this device requests service, or raise TimeoutError.

        ibwait takes its deadline from the device timeout, so the requested
        window is installed first and the working timeout restored after.
        The longest NI-488.2 timeout code is T1000s, so a longer window
        (slow low-frequency points) is waited out as repeated ibwait
        calls of at most 1000 s each until the full deadline has passed.
        """
        previous = self._timeout_ms
        longest = TIMEOUT_CODES[-1][0]
        deadline = time.monotonic() + timeout_ms / 1000.0
        try:
            while True:
                remaining = deadline - time.monotonic()
                self._set_timeout_seconds(min(max(remaining, 0.0), longest))
                sta = self._driver.ibwait(self._handle, RQS | TIMO)
                if sta & ERR and not sta & TIMO:
                    raise GpibError(
                        f"ibwait failed: {sta_text(sta)}; "
                        f"{iberr_text(self._driver.error_code())}")
                if sta & RQS:
                    return
                if remaining <= longest or time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"No SRQ within {timeout_ms / 1000.0:.0f} s "
                        f"({sta_text(sta)}).")
        finally:
            try:
                self._set_timeout_seconds(previous / 1000.0)
            except GpibError:
                pass

    def close(self):
        if self._handle is not None and self._handle >= 0:
            try:
                self._driver.ibonl(self._handle, 0)
            finally:
                self._handle = None


# --- Packages for Back end ---
# The driver is loaded once, at import, exactly as the VISA edition creates
# its ResourceManager once. Loading a DLL touches no instrument.
GPIB_DRIVER, GPIB_DRIVER_REPORT = load_gpib_driver()
GPIB_AVAILABLE = GPIB_DRIVER is not None


# ===============================================================================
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

# How a calibration ended: ZTSTAT? answers "ZTSTAT=<task> <state>" (Alpha-A
# User's Manual, Issue 7/2019 Rev. 3.5, p. 138). Only state 3 is a success;
# 6 is saved but suspicious (p. 171).
CAL_TASK_IDS = {"REF": 3, "SL_SHORT": 7, "SL_100": 8}
CAL_STATE_DONE = 3
CAL_STATE_OUT_OF_LIMITS = 6
CAL_STATE_MEANINGS = {
    0: "not activated",
    1: "stopped by a user break (MBK)",
    2: "stopped by an error",
    3: "successfully terminated",
    4: "paused",
    5: "still running",
    6: "finished and saved, but internal calibration standards were "
       "measured outside their expected limits",
    7: "the signal source could not be connected, or was disconnected",
}


def parse_ztstat(response):
    """'ZTSTAT=3 3' -> (task, state). Raises ValueError on anything else."""
    text = response.strip(" \t\r\n\x00\x10")
    name, sep, values = text.partition("=")
    fields = values.split()
    if name.strip() != "ZTSTAT" or not sep or len(fields) != 2:
        raise ValueError(f"unexpected ZTSTAT? answer {response!r}")
    return int(fields[0]), int(fields[1])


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

# After *RST the Alpha drops off the GPIB bus while it reinitializes (no
# listener: every write fails with ENOL) and only answers again some seconds
# later. On the BDS PC it was still away after 1 s; on 23 Oct 2026 this
# edition saw it answer after 1.4 s, so the first try waits RESET_SETTLE_S
# and the deadline is generous.
# Only *IDN? is retried, on ENOL (no listener) and EABO (timeout), until this
# deadline; each try runs on RESET_POLL_TIMEOUT_MS, not on the 60 s session
# timeout. A session opened just after a park (*RST) can meet the same wait,
# so connect retries *IDN? the same way for CONNECT_READY_TIMEOUT_S.
RESET_SETTLE_S = 2.0
RESET_READY_TIMEOUT_S = 60.0
RESET_RETRY_INTERVAL_S = 0.5
RESET_POLL_TIMEOUT_MS = 3000
CONNECT_READY_TIMEOUT_S = 15.0

EPS0_SI = 8.8541878128e-12   # F/m  - used for the geometric capacitance C0
EPS0_CM = 8.8541878128e-14   # F/cm - used only so sigma lands in S/cm

# Wire modes exposed by the ZG4 interface.
WIRE_MODES = ("2", "3", "4")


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


# Frozen frequency series: 20 Hz, x1.1 per step, final point clamped to
# exactly 1 MHz. 115 points. Generated once, deliberately NOT recomputed at
# runtime and NOT user-editable, so every scan in the lab is directly
# comparable point-for-point.
FREQUENCIES_115PT_1MHZ = (
    2.000000e+01, 2.200000e+01, 2.420000e+01, 2.662000e+01, 2.928200e+01,
    3.221020e+01, 3.543122e+01, 3.897434e+01, 4.287178e+01, 4.715895e+01,
    5.187485e+01, 5.706233e+01, 6.276857e+01, 6.904542e+01, 7.594997e+01,
    8.354496e+01, 9.189946e+01, 1.010894e+02, 1.111983e+02, 1.223182e+02,
    1.345500e+02, 1.480050e+02, 1.628055e+02, 1.790860e+02, 1.969947e+02,
    2.166941e+02, 2.383635e+02, 2.621999e+02, 2.884199e+02, 3.172619e+02,
    3.489880e+02, 3.838868e+02, 4.222755e+02, 4.645031e+02, 5.109534e+02,
    5.620487e+02, 6.182536e+02, 6.800790e+02, 7.480869e+02, 8.228956e+02,
    9.051851e+02, 9.957036e+02, 1.095274e+03, 1.204801e+03, 1.325282e+03,
    1.457810e+03, 1.603591e+03, 1.763950e+03, 1.940345e+03, 2.134379e+03,
    2.347817e+03, 2.582599e+03, 2.840859e+03, 3.124945e+03, 3.437439e+03,
    3.781183e+03, 4.159301e+03, 4.575231e+03, 5.032754e+03, 5.536030e+03,
    6.089633e+03, 6.698596e+03, 7.368456e+03, 8.105301e+03, 8.915831e+03,
    9.807415e+03, 1.078816e+04, 1.186697e+04, 1.305367e+04, 1.435904e+04,
    1.579494e+04, 1.737443e+04, 1.911188e+04, 2.102306e+04, 2.312537e+04,
    2.543791e+04, 2.798170e+04, 3.077987e+04, 3.385785e+04, 3.724364e+04,
    4.096800e+04, 4.506480e+04, 4.957129e+04, 5.452841e+04, 5.998126e+04,
    6.597938e+04, 7.257732e+04, 7.983505e+04, 8.781856e+04, 9.660041e+04,
    1.062605e+05, 1.168865e+05, 1.285751e+05, 1.414327e+05, 1.555759e+05,
    1.711335e+05, 1.882469e+05, 2.070716e+05, 2.277787e+05, 2.505566e+05,
    2.756122e+05, 3.031735e+05, 3.334908e+05, 3.668399e+05, 4.035239e+05,
    4.438763e+05, 4.882639e+05, 5.370903e+05, 5.907993e+05, 6.498793e+05,
    7.148672e+05, 7.863539e+05, 8.649893e+05, 9.514882e+05, 1.000000e+06,
)

# Second frozen series: the WinDETA measurement definition
# (data_file_for_ref/mes_def_Fscan.txt, LIST ORDERING). 20 Hz, x1.4 per
# step, 40 points, final point exactly 10 MHz. Transcribed verbatim from
# the mes_def - deliberately NOT recomputed and NOT user-editable.
FREQUENCIES_40PT_10MHZ = (
    2.000000e+01, 2.800000e+01, 3.920000e+01, 5.488000e+01, 7.683200e+01,
    1.075648e+02, 1.505907e+02, 2.108270e+02, 2.951578e+02, 4.132209e+02,
    5.785093e+02, 8.099130e+02, 1.133878e+03, 1.587430e+03, 2.222401e+03,
    3.111362e+03, 4.355907e+03, 6.098269e+03, 8.537577e+03, 1.195261e+04,
    1.673365e+04, 2.342711e+04, 3.279796e+04, 4.591714e+04, 6.428399e+04,
    8.999759e+04, 1.259966e+05, 1.763953e+05, 2.469534e+05, 3.457347e+05,
    4.840286e+05, 6.776401e+05, 9.486961e+05, 1.328175e+06, 1.859444e+06,
    2.603222e+06, 3.644511e+06, 5.102316e+06, 7.143242e+06, 1.000000e+07,
)

# Third frozen series: the list the Keysight E4980A modules sweep
# (Frequency_Scan_E4980A_GUI), so an Alpha scan lines up point-for-point
# with an LCR-meter scan. Linear inside each decade: 40-990 Hz in 10 Hz
# steps, then 100 Hz, 1 kHz and 10 kHz steps, then 1-2 MHz in 100 kHz
# steps. 377 points. Built from integer ranges, so every value is exact.
FREQUENCIES_377PT_2MHZ = tuple(
    float(f) for f in (
        *range(40, 1000, 10),
        *range(1000, 10000, 100),
        *range(10000, 100000, 1000),
        *range(100000, 1000000, 10000),
        *range(1000000, 2000001, 100000),
    )
)

# The only three scan recipes this program will run. Keys are the combobox
# labels; the default preset is listed first.
FREQ_PRESETS = {
    "115 pts, 20 Hz - 1 MHz (x1.1)": FREQUENCIES_115PT_1MHZ,
    "40 pts, 20 Hz - 10 MHz (x1.4)": FREQUENCIES_40PT_10MHZ,
    "377 pts, 40 Hz - 2 MHz (E4980A list)": FREQUENCIES_377PT_2MHZ,
}
DEFAULT_FREQ_PRESET = "115 pts, 20 Hz - 1 MHz (x1.1)"

# Guardrail: refuse to even import with a frequency the hardware cannot reach.
for _name, _series in FREQ_PRESETS.items():
    assert all(
        FREQ_HW_MIN <= _f <= FREQ_HW_MAX for _f in _series
    ), f"Preset {_name!r} contains a point outside the Alpha-AN range."

# Last choice in the Frequency List box: a list the user types. Not a
# preset, so it never goes through the guardrail above; every value is
# checked by parse_frequency_list instead (and again by
# validate_parameters before anything reaches the bus).
CUSTOM_FREQ_LABEL = "Custom list (type your own below)"
# Sanity cap only: at ~1 s per point this is already a 15+ minute sweep.
CUSTOM_FREQ_MAX_POINTS = 1000

# Second-to-last choice: WinDETA's "Measurement Points by Steps" dialog,
# logarithmic division. Start, End and Factor in, list out.
LOG_FREQ_LABEL = "Start / End / Factor (WinDETA-style)"
LOG_FREQ_DEFAULTS = ("20", "3e6", "1.4")   # today's WinDETA Fscan list
# What the Frequency List box shows at start-up (DEFAULT_FREQ_PRESET stays
# the default among the frozen presets).
DEFAULT_FREQ_CHOICE = LOG_FREQ_LABEL
# The hint lists every point up to this many; click it for the rest.
HINT_FULL_LIST_MAX = 60


def build_log_frequency_list(start, end, factor):
    """WinDETA logarithmic value list: start, start*factor, start*factor^2 ...
    while short of End, then End itself as the last point (WinDETA help:
    the multiplier is constant 'except the last point').

    Each point is start*factor^k rounded to 7 significant digits, the
    precision WinDETA stores. This reproduces the mes_def list exactly
    (20 Hz x1.4 to 3 MHz: 37 points, ...2.603222e6, 3e6) and both frozen
    presets above. start > end gives a descending list (divide by factor).
    Raises ValueError with a readable reason.
    """
    for name, v in (("Start", start), ("End", end), ("Factor", factor)):
        if not math.isfinite(v):
            raise ValueError(f"{name} is not a finite number.")
    for name, v in (("Start", start), ("End", end)):
        if not (FREQ_HW_MIN <= v <= FREQ_HW_MAX):
            raise ValueError(
                f"{name} {v:g} Hz is outside the Alpha-AN range "
                f"{FREQ_HW_MIN:g} Hz to {FREQ_HW_MAX:g} Hz."
            )
    if factor <= 1.0:
        raise ValueError("Factor must be greater than 1 (e.g. 1.4).")
    if start == end:
        raise ValueError("Start and End are the same frequency.")
    step = factor if end > start else 1.0 / factor
    rising = end > start
    values = []
    k = 0
    while True:
        f = float(f"{start * step ** k:.6e}")
        # Stop once the next point reaches End (1e-9 slack: no duplicate
        # End when the series lands on it exactly, e.g. 20 Hz x10 to 2 MHz).
        if (f >= end * (1 - 1e-9)) if rising else (f <= end * (1 + 1e-9)):
            break
        if values and f == values[-1]:
            raise ValueError(
                f"Factor {factor:g} is too close to 1: points repeat at "
                f"7-digit resolution. Use a larger factor."
            )
        values.append(f)
        k += 1
        if len(values) >= CUSTOM_FREQ_MAX_POINTS:
            raise ValueError(
                f"Factor {factor:g} gives more than "
                f"{CUSTOM_FREQ_MAX_POINTS} points; use a larger factor."
            )
    values.append(float(end))
    return tuple(values)


def log_list_label(freqs, factor):
    """Header/log label in the preset style, e.g. '37 pts, 20 Hz - 3 MHz'."""
    return (f"{len(freqs)} pts, {freqs[0]:g} Hz - {freqs[-1]:g} Hz "
            f"(x{factor:g})")


def parse_frequency_list(text):
    """User-typed frequency list (Hz) -> tuple of floats, in typed order.

    Commas separate values; semicolons, spaces and new lines are accepted
    too, so a list pasted from List Maker or a spreadsheet works as is.
    Every value must lie inside the Alpha-AN generator span
    FREQ_HW_MIN-FREQ_HW_MAX. Raises ValueError naming the first bad entry.
    """
    tokens = text.replace(",", " ").replace(";", " ").split()
    if not tokens:
        raise ValueError("Custom frequency list is empty.")
    if len(tokens) > CUSTOM_FREQ_MAX_POINTS:
        raise ValueError(
            f"Custom frequency list has {len(tokens)} points; the limit is "
            f"{CUSTOM_FREQ_MAX_POINTS}."
        )
    values = []
    for tok in tokens:
        try:
            f = float(tok)
        except ValueError:
            raise ValueError(
                f"Custom frequency list: '{tok}' is not a number. "
                f"Use values in Hz such as 20, 1000, 1e6."
            ) from None
        if not math.isfinite(f):
            raise ValueError(
                f"Custom frequency list: '{tok}' is not a finite number."
            )
        if not (FREQ_HW_MIN <= f <= FREQ_HW_MAX):
            raise ValueError(
                f"Custom frequency list: {tok} Hz is outside the Alpha-AN "
                f"range {FREQ_HW_MIN:g} Hz to {FREQ_HW_MAX:g} Hz."
            )
        values.append(f)
    return tuple(values)


# WinDETA column header. WinFIT parses this positionally, so keep the
# order. Zp comes BEFORE Sig, matching the WinDETA export paired with the
# mes_def (data_file_for_ref/Fscan_data_Novo_Windeta.dat). Tan(Delta)
# follows Eps'' and the phase angle closes the row (user layout, 27 Oct
# 2026; names from WinDETA's variable list).
WINDETA_HEADER = (
    " Freq. [Hz]\t Eps'    \t Eps''   \t Tan(Delta)\t Modulus'  \t"
    " Modulus''  \t Zp' [Ohms]\t Zp'' [Ohms]\t Sig' [S/cm]\t Sig'' [S/cm]\t"
    " Phi [Deg]"
)

# PICA .dat header: the LCR-meter layout of the Step Fscan modules
# (DATA_HEADER there) minus T_set(K) - this sweep has no temperature.
# Frequency + the 18 derived_columns values, in that order (user layout,
# 27 Oct 2026). The dielectric quantities live in the WinDETA .txt.
PICA_HEADER = (
    "Frequency\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\ttheta\tchi\t"
    "R(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\tCp''\tCs''"
)

# Live-plot Y columns: every saved non-frequency column of both files,
# keyed by its exact header name (WinDETA .txt columns first, then the
# PICA .dat ones, each in header order) with the axis label shown on the
# plot. Only the live plot reads these: the choice never changes what is
# saved, and all 28 columns are computed whichever files are ticked.
WINDETA_PLOT_COLUMNS = (
    ("Eps'", "Permittivity, ε′"),
    ("Eps''", "Dielectric Loss, ε″"),
    ("Tan(Delta)", "Loss factor, tan δ"),
    ("Modulus'", "Electric Modulus, M′"),
    ("Modulus''", "Electric Modulus, M″"),
    ("Zp' [Ohms]", "Parallel Impedance, Zp′ (Ω)"),
    ("Zp'' [Ohms]", "Parallel Impedance, Zp″ (Ω)"),
    ("Sig' [S/cm]", "AC Conductivity, σ′ (S/cm)"),
    ("Sig'' [S/cm]", "Imaginary Conductivity, σ″ (S/cm)"),
    ("Phi [Deg]", "Phase Angle, φ (deg)"),
)
PICA_PLOT_COLUMNS = (
    ("Q", "Quality Factor, Q"),
    ("D", "Dissipation Factor, D"),
    ("G(1/Rp)", "Conductance, G (S)"),
    ("B", "Susceptance, B (S)"),
    ("Cp", "Capacitance, Cp (F)"),
    ("Lp", "Inductance, Lp (H)"),
    ("Cs", "Series Capacitance, Cs (F)"),
    ("Ls", "Series Inductance, Ls (H)"),
    ("lZl", "Impedance Magnitude, |Z| (Ω)"),
    ("theta", "Phase Angle, θ (rad)"),
    ("chi", "Reactance, X (Ω)"),
    ("R(Rs)", "Series Resistance, Rs (Ω)"),
    ("theta(deg.)", "Phase Angle, θ (deg)"),
    ("Rp", "Parallel Resistance, Rp (Ω)"),
    ("1/lZl", "Admittance Magnitude, |Y| (S)"),
    ("Omega", "Angular Frequency, ω (rad/s)"),
    ("Cp''", "Imaginary Capacitance, Cp'' (F)"),
    ("Cs''", "Series Imaginary Capacitance, Cs'' (F)"),
)
PLOT_COLUMN_LABELS = dict(WINDETA_PLOT_COLUMNS + PICA_PLOT_COLUMNS)
PLOT_COLUMNS = tuple(PLOT_COLUMN_LABELS)
DEFAULT_TOP_Y = "Eps'"
DEFAULT_BOTTOM_Y = "Tan(Delta)"
# Order of the Top Y / Bottom Y drop-down lists only: R, X, Cp, G, D
# first (PICA .dat R(Rs), chi, Cp, G(1/Rp), D), then every other column
# in PLOT_COLUMNS order. Display order only; PLOT_COLUMNS still maps the
# saved columns.
PLOT_MENU_FIRST = ("R(Rs)", "chi", "Cp", "G(1/Rp)", "D")
PLOT_MENU_ORDER = (
    tuple(n for n in PLOT_MENU_FIRST if n in PLOT_COLUMN_LABELS)
    + tuple(n for n in PLOT_COLUMNS if n not in PLOT_MENU_FIRST)
)
# Older code and tests read data_storage["eps1"] / ["tand"]: the same
# list objects as the Eps' / Tan(Delta) columns.
LEGACY_PLOT_KEYS = {"eps1": DEFAULT_TOP_Y, "tand": DEFAULT_BOTTOM_Y}


def new_data_storage():
    """Empty live-plot store: "freq", the 28 PLOT_COLUMNS, and the legacy
    "eps1" / "tand" keys aliasing the Eps' / Tan(Delta) lists."""
    store = {"freq": []}
    for name in PLOT_COLUMNS:
        store[name] = []
    for legacy, name in LEGACY_PLOT_KEYS.items():
        store[legacy] = store[name]
    return store


def plot_column_of(choice, default):
    """Column name for a combobox choice (its label or the column name
    itself); anything unknown falls back to default."""
    if choice in PLOT_COLUMN_LABELS:
        return choice
    for name, label in PLOT_COLUMN_LABELS.items():
        if label == choice:
            return name
    return default


# ===============================================================================
# PURE HELPERS - no VISA, no Tk. These are what the numerical tests exercise.
# ===============================================================================

def compute_c0(diameter_mm, thickness_mm):
    """Geometric (empty-cell) capacitance of a round-plate electrode, in F.

    A = pi * (D/2)^2 ;  C0 = eps0 * A / d
    """
    if diameter_mm <= 0 or thickness_mm <= 0:
        raise ValueError("Diameter and thickness must both be positive.")
    d_m = diameter_mm * 1e-3
    t_m = thickness_mm * 1e-3
    area = math.pi * (d_m / 2.0) ** 2
    return EPS0_SI * area / t_m


def compute_c0_from_area(area_mm2, thickness_mm):
    """Geometric (empty-cell) capacitance from electrode AREA, in F.

    For irregular electrodes where the area is known directly.
    C0 = eps0 * A / d, with A in mm^2 (as WinDETA) and d in mm.
    """
    if area_mm2 <= 0 or thickness_mm <= 0:
        raise ValueError("Area and thickness must both be positive.")
    a_m2 = area_mm2 * 1e-6
    t_m = thickness_mm * 1e-3
    return EPS0_SI * a_m2 / t_m


def dat_metadata_lines(params, c0_farads, cal_age_str, when):
    """'#' comment rows for the PICA .dat: what WinDETA keeps in its
    measurement definition (SAMPLE / START CONDITIONS / LIST / IMPEDANCE
    DEVICE sections of mes_def_Fscan.txt), so a file documents itself.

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
        f"FRS: {params['wire_mode']}-wire | List: {params['freq_preset']}",
        f"# Geometry: {size}, d = {params['thickness_mm']} mm, "
        f"C0 = {c0_farads:.5e} F",
        f"# {cal_age_str}",
        f"# Comment    : {params['comment']}",
        f"# Date       : {when.strftime('%d.%m.%Y %H:%M:%S')}",
        f"# Evaluation : {evaluation}",
        f"# Size       : {size}",
        f"# Thickness  = {params['thickness_mm']} mm",
        "# C-Spacer   = 0 pF, A-Spacer = 0 mm^2, edge compensation off",
        f"# AcV        = {params['acv']} Vrms (no DC bias)",
        f"# Frequency list : {len(freqs)} pts, {min(freqs):g} - "
        f"{max(freqs):g} Hz",
        f"# Initial delay  : {params['delay']} s",
        f"# Analyzer       : Novocontrol Alpha-AN + ZG4 at {params['visa']}",
        "# Reference Measurement                : Always, 3 auto "
        "capacitors max (ZREFMODE=-3)",
        "# Low capacity open calibration        : Off",
        "# Low impedance load short calibration : On (ZSLCAL=1)",
        "# Low loss reference capacitor corr.   : On (ZLLCOR=1)",
        f"# 4 Wire Front State                   : {wires}",
        "# Driven HI / LO Shield                : Off / Off (DRS=0 0)",
        f"# Integration time                     : {params['mtm']} s (MTM)",
        "# Columns: 19, LCR layout of the Step Fscan (no T_set): "
        "D = G/B = -R/X, theta = phase of Z (rad, then deg), SI units",
    ]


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


def impedance_to_dielectric(zr, zi, f_actual, c0):
    """Convert one complex-impedance point to the nine WinDETA quantities.

    Z* = R + jX with R = Zs', X = Zs'' (Zs'' is negative for a capacitive
    sample). eps* = eps' - i*eps''.

        eps'  = -X / (w * C0 * |Z|^2)
        eps'' =  R / (w * C0 * |Z|^2)
        M'    =  eps'  / (eps'^2 + eps''^2)
        M''   =  eps'' / (eps'^2 + eps''^2)
        sig'  =  w * eps0 * eps''        (eps0 in F/cm -> sigma in S/cm)
        sig'' = -w * eps0 * (eps' - 1)

    WinDETA's conductivity is sigma* = i*w*eps0*(eps* - 1): the vacuum
    displacement is subtracted, so sig'' uses (eps' - 1), NOT eps'.
    Verified against both reference exports - with bare eps' the .dat
    disagrees by 12% at 10 MHz (eps' ~ 8); with (eps' - 1) every row of
    both files matches to < 1e-4. sig' is unaffected (vacuum is lossless).

    The WinDETA Zp' / Zp'' columns are the PARALLEL-equivalent impedance,
    NOT the series R / X (verified against the Novocontrol WinDETA exports
    data_file_for_ref/Sample_Fscan_RT.TXT and Fscan_data_Novo_Windeta.dat,
    to < 1e-4):

        Zp'  = 1/G =  (R^2 + X^2) / R      # parallel resistance  Rp
        Zp'' = 1/B = -(R^2 + X^2) / X      # parallel reactance   1/(w*Cp)

    with admittance Y = G + jB = 1/Z. Both are geometry-independent (no C0).

    Returns a 9-tuple in WINDETA_HEADER column order.
    """
    omega = 2.0 * math.pi * f_actual
    omega_safe = omega if omega != 0 else 1e-20

    z_mag_sq = zr ** 2 + zi ** 2
    z_mag_sq_safe = z_mag_sq if z_mag_sq != 0 else 1e-20

    c0_safe = c0 if c0 != 0 else 1e-20
    denom = omega_safe * c0_safe * z_mag_sq_safe

    eps1 = -zi / denom
    eps2 = zr / denom

    eps_sq = eps1 ** 2 + eps2 ** 2
    eps_sq_safe = eps_sq if eps_sq != 0 else 1e-20
    m1 = eps1 / eps_sq_safe
    m2 = eps2 / eps_sq_safe

    sig1 = omega * EPS0_CM * eps2
    # (eps1 - 1): WinDETA's sigma* = i*w*eps0*(eps* - 1), see docstring.
    sig2 = -omega * EPS0_CM * (eps1 - 1.0)

    # Parallel-equivalent impedance (1/G and 1/B), matching WinDETA. These are
    # geometry-independent, so they do not use C0.
    zr_safe = zr if zr != 0 else 1e-20
    zi_safe = zi if zi != 0 else 1e-20
    zp1 = z_mag_sq / zr_safe    # 1/G = parallel resistance
    zp2 = -z_mag_sq / zi_safe   # 1/B = parallel reactance

    return (f_actual, eps1, eps2, m1, m2, zp1, zp2, sig1, sig2)


def loss_phase_cp_g(zr, zi, f_actual):
    """The extra WinDETA .txt columns plus Cp, G: (tan_delta, phi_deg, Cp, G).

        tan(delta) = eps''/eps' = -R/X     (WinDETA 'Tan(Delta)')
        phi        = atan2(X, R) in deg    (phase of Z, negative for a
                                            capacitor; WinDETA showed
                                            +13.394 deg at 3 MHz, inductive)
        Cp = B/w = -X / (w*|Z|^2)          parallel capacitance, F
        G  = R / |Z|^2                     parallel conductance, S

    Geometry-independent: Cp = eps'*C0 and G = 1/Zp'. Only tan_delta and
    phi are written (.txt); the .dat takes Cp and G from derived_columns.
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


def derived_columns(f, R, X):
    """The 18 derived values from measured R (series) and X (reactance),
    in PICA_HEADER order after Frequency. Copied from the Step Fscan's
    calculate_impedance_parameters (legacy LabVIEW convention); math.pi /
    math.sqrt give the same doubles as np.pi / np.sqrt, so no numpy."""
    omega = 2 * math.pi * f
    omega_safe = omega if omega != 0 else 1e-20
    Z_mag = math.sqrt(R**2 + X**2)
    Z_mag_safe = Z_mag if Z_mag != 0 else 1e-20
    Z_mag_sq = Z_mag_safe ** 2
    G = R / Z_mag_sq
    B = -X / Z_mag_sq
    G_safe = G if G != 0 else 1e-20
    B_safe = B if B != 0 else 1e-20
    X_safe = X if X != 0 else 1e-20
    Rp = 1.0 / G_safe
    Cp = B / omega_safe
    Cs = -1.0 / (omega_safe * X_safe)
    Ls = X / omega_safe
    Lp = -1.0 / (omega_safe * B_safe)
    Ls = abs(Ls); Lp = abs(Lp)  # legacy convention
    D = G_safe / B_safe
    D_safe = D if D != 0 else 1e-20
    Q = 1.0 / D_safe
    theta_rad = math.atan2(X, R)
    theta_deg = math.degrees(theta_rad)
    Y_mag = 1.0 / Z_mag_safe
    Cp_dp = G / omega_safe
    # Cs'' = D*Cs (series-model loss) - the legacy LabVIEW convention;
    # differs from Cp'' by (1 + D^2) in general.
    Cs_dp = D * Cs
    return [Q, D, G, B, Cp, Lp, Cs, Ls, Z_mag, theta_rad, X, R,
            theta_deg, Rp, Y_mag, omega, Cp_dp, Cs_dp]


def file_rows(row, extra, derived):
    """(WinDETA row, PICA row) from impedance_to_dielectric's 9-tuple,
    loss_phase_cp_g's 4-tuple and derived_columns' 18 values, in
    WINDETA_HEADER (11) / PICA_HEADER (19) order. Both rows start with
    the same actual frequency row[0]."""
    tan_d, phi_deg = extra[0], extra[1]
    windeta = tuple(row[:3]) + (tan_d,) + tuple(row[3:]) + (phi_deg,)
    return windeta, (row[0],) + tuple(derived)


def validate_parameters(params):
    """Reject anything unsafe BEFORE a single byte reaches the instrument.

    Raises ValueError on the first violation.
    """
    frequencies = params["frequencies"]
    if not frequencies:
        raise ValueError("Frequency list is empty.")

    acv = params["acv"]
    for f in frequencies:
        if not (math.isfinite(f) and FREQ_HW_MIN <= f <= FREQ_HW_MAX):
            raise ValueError(
                f"Frequency {f} Hz is outside the Alpha-AN range "
                f"{FREQ_HW_MIN}-{FREQ_HW_MAX} Hz."
            )

    # The ZG4 ceiling is frequency-dependent (3/2/1 Vrms, see acv_ceiling),
    # so the binding limit is the lowest ceiling over the whole sweep.
    max_acv = min(acv_ceiling(f) for f in frequencies)
    if not (math.isfinite(acv) and 0.0 < acv <= max_acv):
        raise ValueError(
            f"AC voltage {acv} Vrms outside the 0 < V <= {max_acv} Vrms "
            f"safety limit (frequency-dependent ZG4 ceiling)."
        )

    mtm = params["mtm"]
    if not (math.isfinite(mtm) and MTM_MIN_S <= mtm <= MTM_MAX_S):
        raise ValueError(
            f"Integration time {mtm} s outside {MTM_MIN_S}-{MTM_MAX_S} s."
        )

    if params["wire_mode"] not in WIRE_MODES:
        raise ValueError(f"Wire mode must be one of {WIRE_MODES}.")

    if params["geometry_mode"] == "area":
        if not (math.isfinite(params["area_mm2"]) and params["area_mm2"] > 0
                and math.isfinite(params["thickness_mm"]) and params["thickness_mm"] > 0):
            raise ValueError("Area and thickness must both be finite and positive.")
    else:
        if not (math.isfinite(params["diameter_mm"]) and params["diameter_mm"] > 0
                and math.isfinite(params["thickness_mm"]) and params["thickness_mm"] > 0):
            raise ValueError("Diameter and thickness must both be finite and positive.")

    if not (math.isfinite(params["delay"]) and params["delay"] >= 0):
        raise ValueError("Initial delay must be finite and non-negative.")


# --- Calibration-age bookkeeping -------------------------------------------
# Cal data lives IN the instrument and survives *RST, so a sweep on a
# previous calibration is a supported mode. We only track WHEN it happened so
# the operator can judge staleness. We never prompt and never block on it.

def cal_state_path():
    """Path of the small JSON that remembers the last REF cal timestamp."""
    return os.path.join(
        os.path.expanduser("~"), ".pica", "alphaan_cal.json"
    )


def read_last_ref_cal():
    """Return the stored ISO-8601 timestamp, or None if never recorded."""
    try:
        with open(cal_state_path(), "r", encoding="utf-8") as fh:
            return json.load(fh).get("last_ref_cal")
    except Exception:
        return None


def write_last_ref_cal(when=None):
    """Record a successful REF calibration. Returns the ISO string written."""
    stamp = (when or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    path = cal_state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"last_ref_cal": stamp}, fh)
    return stamp


def format_cal_age(iso_stamp, now=None):
    """Human-readable cal age for the console and both file headers."""
    if not iso_stamp:
        return "Last REF calibration: unknown (not recorded by PICA)"
    try:
        then = datetime.fromisoformat(iso_stamp)
    except ValueError:
        return f"Last REF calibration: unparseable ({iso_stamp})"
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    days = (now - then).total_seconds() / 86400.0
    return (
        f"Last REF calibration: {then.strftime('%Y-%m-%dT%H:%MZ')} "
        f"({days:.1f} days ago)"
    )


# ===============================================================================
# BACKEND CLASS - Instrument Control Logic
# ===============================================================================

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


class StopRequested(Exception):
    """Raised internally when the operator presses Stop during an SRQ wait."""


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
        # The loaded NI-488.2 driver, standing in for the VISA edition's
        # ResourceManager. None when no usable DLL was found.
        self.driver = GPIB_DRIVER
        # True between MST/ZRUNCAL and the corresponding SRQ. Tells the
        # shutdown path whether an MBK abort is actually needed.
        self._task_may_be_running = False
        self.stop_event = None
        self._alpha_rebooting = False
        for line in GPIB_DRIVER_REPORT:
            print(f"  {line}")

    # --- connection ---------------------------------------------------

    def connect(self, visa_addr):
        """Open the session and confirm we are talking to an Alpha with ZG4."""
        if not self.driver:
            raise ConnectionError(
                "No usable NI-488.2 driver. "
                + " ".join(GPIB_DRIVER_REPORT))

        board, pad = parse_gpib_address(visa_addr)
        # A board left not-CIC by another program fails every transfer with
        # ECIC; reclaim it first. Nothing else about the bus is changed.
        present, sta = self.driver.ensure_controller(board, pad)
        if present is None:
            raise ConnectionError(
                f"GPIB board {board} is unusable: {sta_text(sta)}; "
                f"{iberr_text(self.driver.error_code())}. Close WinALPHA / "
                f"WinDETA and any other GPIB program, then try again.")
        inst = AlphaGpibSession(self.driver, board, pad)
        # 60 s; a long MTM at low frequency is slow. NI-488.2 timeouts are
        # discrete and there is no 60 s code, so this installs T100s: the
        # ceiling always rounds up, never down onto T30s.
        inst.timeout = 60000
        # The Alpha-AN terminates responses with EOI (plus an EOS byte) and
        # accepts commands on EOI only - it does NOT use a newline terminator.
        # ibdev already opened the device that way (eot=1, eos=0); these three
        # are set for parity with the VISA edition and change nothing.
        inst.read_termination = ""
        inst.write_termination = ""
        inst.send_end = True
        self.instrument = inst
        self._alpha_rebooting = False
        is_alpha = False

        try:
            idn = self._query_idn_until_answered(
                CONNECT_READY_TIMEOUT_S, "while connecting").strip()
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
            # Only a confirmed Alpha gets the shutdown sequence; anything
            # else is released (ibonl) without a single command byte.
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

        While the Alpha reinitializes it is not a listener and every write
        fails at once with ENOL, which put nothing on the bus. It can also be
        addressed but not answer yet: the transfer then runs into its timeout
        (EABO). Both are retried: each try runs on a short timeout, a
        timed-out try is followed by a device clear (after *RST; while
        connecting only once the instrument has said it is the Alpha), and the session timeout is restored
        afterwards. Any other error is raised at once.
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
                    return idn
                except GpibError as exc:
                    if exc.iberr not in (ENOL_CODE, EABO_CODE):
                        raise
                    elapsed = time.monotonic() - start
                    kind = ("no listener" if exc.iberr == ENOL_CODE
                            else "timeout")
                    print(f"  Waiting for the Alpha {situation}: "
                          f"{elapsed:.1f} s, {kind}.")
                    if exc.iberr == EABO_CODE and not getattr(
                            self, "_alpha_rebooting", False):
                        # Connecting: not known to be the Alpha yet, so no
                        # device clear until it has identified itself.
                        clear_due = True
                    elif exc.iberr == EABO_CODE:
                        try:
                            inst.clear()
                        except Exception as clear_exc:
                            print(f"  Device clear failed: {clear_exc}")
                    if elapsed >= timeout_s:
                        raise ConnectionError(
                            f"The Alpha did not rejoin the GPIB bus within "
                            f"{timeout_s:.0f} s {situation}. Last error: "
                            f"{exc}") from exc
                time.sleep(RESET_RETRY_INTERVAL_S)
        finally:
            try:
                inst.timeout = session_timeout
            except Exception as exc:     # must not hide the real error
                print(f"  Warning: session timeout not restored: {exc}")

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
        self._alpha_rebooting = True
        try:
            inst.write("*RST")
        except Exception:
            self._alpha_rebooting = False
            raise
        start = time.monotonic()
        time.sleep(RESET_SETTLE_S)
        self._query_idn_until_answered(timeout_s, "after *RST")
        self._alpha_rebooting = False
        print(f"  *RST complete; Alpha answering after "
              f"{time.monotonic() - start:.1f} s.")
        time.sleep(1.0)
        self._exec("MODE=IMP")

    def _still_resetting(self):
        """True if *RST was sent and the Alpha has not yet rejoined the bus."""
        return bool(getattr(self, "_alpha_rebooting", False))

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

        Completion is SRQ-driven precisely so we never poll ZTSTAT?/ZRE?
        during a measurement - the manual warns that the extra bus traffic
        degrades point accuracy. When self.stop_event is set, slices the
        wait so Stop responds promptly instead of blocking for the full
        low-frequency budget.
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
                if not isinstance(exc, TimeoutError):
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
            state = self.instrument.query("ZTSTAT?").strip()
        except Exception as e:
            state = f"ZTSTAT? failed: {e}"
        return state

    # --- calibration ----------------------------------------------------

    def _check_calibration_result(self, step):
        """Ask the Alpha how calibration `step` ended.

        The "OK" of ZRUNCAL= only says the command was accepted; the result
        is in ZTSTAT? (Alpha-A manual, p. 135 and p. 138). Sent once, after
        the SRQ: while a calibration runs nothing but MBK may be sent, or
        its accuracy may suffer (Alpha/Beta User's Manual, p. 94 and p. 96).

        Returns "" on success, or a warning text when the Alpha saved the
        calibration but found its standards outside the expected limits.
        Raises RuntimeError for every other answer.
        """
        reply = self.instrument.query("ZTSTAT?")
        try:
            task, state = parse_ztstat(reply)
        except ValueError as exc:
            raise RuntimeError(
                f"{step} calibration: the result could not be confirmed "
                f"({exc}). Treat it as failed and repeat it.") from exc
        meaning = CAL_STATE_MEANINGS.get(state, "unknown state")
        if state in (4, 5):
            # Not over yet: the shutdown path must send MBK first.
            self._task_may_be_running = True
        if (task != CAL_TASK_IDS[step]
                or state not in (CAL_STATE_DONE, CAL_STATE_OUT_OF_LIMITS)):
            raise RuntimeError(
                f"{step} calibration FAILED: the Alpha reports task {task}, "
                f"state {state} ({meaning}); expected task "
                f"{CAL_TASK_IDS[step]}, state {CAL_STATE_DONE}."
                + (" The manual does not explain 'paused'; if it comes back "
                   "every time, note it down before trying again."
                   if state == 4 else ""))
        if state == CAL_STATE_OUT_OF_LIMITS:
            again = ("Repeat it with the cables off the ZG4"
                     if step == "REF" else
                     "Check the short and the 100 Ohm standard and their "
                     "connections, then repeat the whole load-short "
                     "calibration with them connected")
            return (f"{step} calibration was saved, but the Alpha measured "
                    f"calibration standards outside the expected limits "
                    f"(ZTSTAT state 6). {again}. If it comes back, contact "
                    f"Novocontrol: it may be a device fault (Alpha-A "
                    f"manual, p. 171).")
        return ""

    def run_reference_calibration(self, timeout_s=SRQ_TIMEOUT_CAL_S):
        """Run ZRUNCAL REF. The SAMPLE MUST BE DISCONNECTED.

        REF calibrates the internal reference capacitors against each other
        (~30 s). It is the before-measurement subset of the full ZRUNCAL=ALL
        converter calibration (~1 h, monthly maintenance, not done here).

        CONCHECK runs automatically ahead of REF - do NOT invoke it here.

        Returns "" or a warning text (see _check_calibration_result).
        """
        inst = self.instrument

        # The manual recommends *RST immediately before a calibration so that
        # prior user settings cannot perturb it. *RST preserves the stored
        # calibration tables; it only resets operating parameters (and parks
        # the generator at ACV=0, DCE=0).
        # *RST is IEEE-488.2 common: it leaves NO Novocontrol ack (JUMP
        # queries *IDN? right after with no stale response in between).
        self._reset_and_set_impedance_mode()

        code = parse_inttyp(inst.query("INTTYP?"))
        if code != ZG4_INTERFACE_CODE:
            raise ConnectionError(f"ZG4 not present (INTTYP code {code}).")

        # REF_INIT acknowledges IMMEDIATELY (no SRQ) - it only arms the
        # calibration. REF is the actual task: the SRQ says it has ended.
        # Its ack is read after the SRQ, then ZTSTAT? gives the result.
        self._exec("ZRUNCAL=REF_INIT")

        inst.read_stb()        # clear stale status before the task starts
        self._task_may_be_running = True
        inst.write("ZRUNCAL=REF")
        self._wait_for_srq(timeout_s, "REF calibration")
        ack = inst.read().strip(" \t\r\n\x00\x10")
        if ack != "OK":
            meaning = CMD_ERROR_MEANINGS.get(ack, "unrecognized response")
            raise RuntimeError(
                f"REF calibration finished with {ack!r} ({meaning})."
            )
        return self._check_calibration_result("REF")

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

        validate_parameters(p)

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
        """_measure_point_once, and again if the Alpha has restarted.

        This program has no reconnect. After a restart that gave no GPIB
        error the session still works, so *RST and all settings of the run
        are sent on it again.
        """
        stop = getattr(self, "stop_event", None)
        for _ in range(ALPHA_RESTART_TRIES):
            try:
                return self._measure_point_once(freq, timeout_s)
            except AlphaNotChecked as exc:
                print(f"  WARNING: {exc} The point is kept.")
                return exc.result
            except AlphaRestarted as exc:
                print(f"  WARNING: {exc} All settings are sent again, then "
                      f"the point is measured again.")
            if stop is not None and stop.is_set():
                raise StopRequested("Stop pressed after an Alpha restart.")
            self.initialize_instrument(self.params)
            if stop is not None and stop.is_set():
                raise StopRequested("Stop pressed after an Alpha restart.")
        print(f"  WARNING: the Alpha restarted {ALPHA_RESTART_TRIES} times at "
              f"{freq:.6g} Hz; no value for this point.")
        return float("nan"), float("nan"), freq, 0, 0

    def _measure_point_once(self, freq, timeout_s=None):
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
        if self._still_resetting():
            # Off the bus mid-*RST: each write can hang until the session
            # timeout. *RST already parks the generator.
            return
        if self._task_may_be_running:
            if self._exec_tolerant("MBK"):
                self._task_may_be_running = False
        parked = True
        for cmd in ("ACV=0", "ZCONSPL=0"):
            parked = self._exec_tolerant(cmd) and parked
        return parked

    def close_instrument(self):
        """Safe-state, reset, release the session. Never leaves output live."""
        print("--- [Backend] Closing Alpha-AN connection. ---")
        if not self.instrument:
            return
        try:
            if not self._still_resetting():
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
                self._alpha_rebooting = False


# ===============================================================================
# FRONTEND CLASS - The Main GUI Application
# ===============================================================================

class AlphaAN_FreqScan_GUI:
    """The main GUI application class for the Alpha-AN frequency scan."""

    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 480

    LOGO_FILE_PATH = _pica_logo_path()

    # --- Theme Colours ---
    CLR_BG_DARK = "#B8A392"
    CLR_HEADER = "#E5DCD3"
    CLR_FG_LIGHT = "#2C2825"
    CLR_TEXT_DARK = "#1A1A1A"
    CLR_ACCENT_GOLD = "#BA6B5E"
    CLR_ACCENT_GREEN = "#B68B6E"
    CLR_ACCENT_RED = "#BA6B5E"
    CLR_CONSOLE_BG = "#E5DCD3"
    CLR_GRAPH_BG = "#F4EFEA"
    FONT_SIZE_BASE = 11
    FONT_BASE = ("Segoe UI", FONT_SIZE_BASE)
    FONT_TITLE = ("Segoe UI", FONT_SIZE_BASE + 2, "bold")
    FONT_CONSOLE = ("Consolas", 10)

    def __init__(self, root):
        self.root = root
        self.root.title("Novocontrol Alpha-AN Frequency Scan - 32-bit (NI-488.2 GPIB)")
        self.root.geometry("1600x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 850)

        self.is_running = False
        self.is_calibrating = False
        self._stopping = False          # re-entrancy guard for stop_sweep
        self._close_after_stop = False  # destroy window once worker exits
        # How the last run ended ("DONE" / "ERROR"); None = stopped by user.
        self._end_status = None
        self.n_discarded = 0
        self.backend = AlphaAN_Backend()
        self.file_location_path = ""
        self.txt_filepath = ""
        self.dat_filepath = ""

        # Threading components
        self.data_queue = queue.Queue()
        self.cal_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker_thread = None
        self.cal_thread = None

        # Forced cleanup: close the backend on crash/exit.
        atexit.register(self.backend.close_instrument)

        self.data_storage = new_data_storage()
        self.logo_image = None
        self.sweep_index = 0
        self.sweep_frequencies = FREQ_PRESETS[DEFAULT_FREQ_PRESET]
        self.c0_farads = None
        self.cal_age_str = format_cal_age(read_last_ref_cal())

        # Decade log autoscale state: eps' and eps'' span several decades
        # over a broadband sweep, so log-Y is on by default.
        self.log_y_var = tk.BooleanVar(value=True)
        self._decade_ylims = {}
        # Live-plot Y columns (combobox text = the column's label). Never
        # locked during a run, never reset by Start.
        self.top_y_var = tk.StringVar(
            value=PLOT_COLUMN_LABELS[DEFAULT_TOP_Y])
        self.bottom_y_var = tk.StringVar(
            value=PLOT_COLUMN_LABELS[DEFAULT_BOTTOM_Y])

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        # Terminal output (print, warnings, tracebacks) also goes to the console.
        install_terminal_log(self)

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        # Plain tk Labels default to the system grey; match the panel.
        # (A Label that passes its own bg keeps it.)
        self.root.option_add("*Label.background", self.CLR_BG_DARK)
        self.root.option_add("*Label.foreground", self.CLR_FG_LIGHT)
        style.configure("TFrame", background=self.CLR_BG_DARK)
        style.configure("TPanedWindow", background=self.CLR_BG_DARK)
        style.configure(
            "TLabel",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.configure(
            "TCheckbutton",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.map(
            "TCheckbutton",
            background=[
                ("active", self.CLR_BG_DARK),
                ("hover", self.CLR_BG_DARK),
            ],
        )
        # Plot-panel toolbar styles: match CLR_GRAPH_BG so controls blend
        # seamlessly across the full width of the right panel.
        style.configure("PlotBar.TFrame", background=self.CLR_GRAPH_BG)
        style.configure(
            "PlotBar.TLabel",
            background=self.CLR_GRAPH_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.configure(
            "PlotBar.TCheckbutton",
            background=self.CLR_GRAPH_BG,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE,
        )
        style.map(
            "PlotBar.TCheckbutton",
            background=[
                ("active", self.CLR_GRAPH_BG),
                ("hover", self.CLR_GRAPH_BG),
            ],
        )
        style.configure(
            "PlotY.TCombobox",
            fieldbackground="#FFFFFF",
            background=self.CLR_HEADER,
            foreground=self.CLR_TEXT_DARK,
            postoffset=(0, 0, 130, 0),
        )
        # foreground must be mapped too: clam maps TCombobox foreground
        # to white for {readonly focus}, which on this white field made
        # the chosen quantity invisible once the picker had focus (i.e.
        # right after picking from it) until focus moved elsewhere.
        style.map(
            "PlotY.TCombobox",
            fieldbackground=[("readonly", "#FFFFFF")],
            foreground=[("readonly", self.CLR_TEXT_DARK)],
            selectbackground=[("readonly", "#FFFFFF")],
            selectforeground=[("readonly", self.CLR_TEXT_DARK)],
        )
        style.configure(
            "TLabelframe",
            background=self.CLR_BG_DARK,
            bordercolor=self.CLR_HEADER,
            borderwidth=1,
        )
        style.configure(
            "TLabelframe.Label",
            background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD,
            font=self.FONT_TITLE,
        )
        style.configure(
            "TButton",
            font=self.FONT_BASE,
            padding=(10, 9),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor="none",
        )
        style.map(
            "TButton",
            background=[
                ("active", self.CLR_ACCENT_GOLD),
                ("hover", self.CLR_ACCENT_GOLD),
            ],
            foreground=[
                ("active", self.CLR_TEXT_DARK),
                ("hover", self.CLR_TEXT_DARK),
            ],
        )
        style.configure(
            "Start.TButton",
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK,
        )
        style.configure(
            "Stop.TButton",
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT,
        )
        style.configure(
            "green.Horizontal.TProgressbar",
            background=self.CLR_ACCENT_GREEN,
        )

        mpl.rcParams.update(
            {
                "font.family": "Segoe UI",
                "font.size": self.FONT_SIZE_BASE,
                "axes.titlesize": self.FONT_SIZE_BASE + 2,
                "axes.labelsize": self.FONT_SIZE_BASE,
                "figure.facecolor": self.CLR_GRAPH_BG,
            }
        )

    def create_widgets(self):
        font_title_italic = (
            "Segoe UI",
            self.FONT_SIZE_BASE + 2,
            "bold",
            "italic",
        )
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side="top", fill="x")

        Label(
            header_frame,
            text="Novocontrol Alpha-AN: Broadband Frequency Scan"
                 "   [32-bit edition, NI-488.2 GPIB]",
            bg=self.CLR_HEADER,
            fg=self.CLR_FG_LIGHT,
            font=font_title_italic,
        ).pack(side="left", padx=20, pady=10)

        ttk.Button(
            header_frame, text="📈", command=launch_plotter_utility, width=3
        ).pack(side="right", padx=10, pady=5)
        ttk.Button(
            header_frame, text="📟", command=launch_gpib_scanner, width=3
        ).pack(side="right", padx=(0, 5), pady=5)

        self.main_pane = ttk.PanedWindow(self.root, orient="horizontal")
        self.main_pane.pack(fill="both", expand=True, padx=10, pady=10)

        left_panel_container = ttk.Frame(
            self.main_pane, width=self.LEFT_PANEL_WIDTH
        )
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)

        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)

        canvas = Canvas(
            left_panel_container, bg=self.CLR_BG_DARK, highlightthickness=0
        )
        scrollbar = ttk.Scrollbar(
            left_panel_container, orient="vertical", command=canvas.yview
        )
        scrollable_frame = ttk.Frame(canvas)
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )

        window_id = canvas.create_window(
            (0, 0), window=scrollable_frame, anchor="nw"
        )
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width),
        )
        self.left_scrollable_frame = scrollable_frame

        # Mouse wheel scrolls the parameter panel while the pointer is over
        # it; text boxes (console, custom list) keep their own wheel.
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

        info_frame = self.create_info_frame(scrollable_frame)
        info_frame.pack(fill="x", expand=True, padx=10, pady=5)

        input_frame = self.create_input_frame(scrollable_frame)
        input_frame.pack(fill="x", expand=True, padx=10, pady=5)

        # A wheel over a dropdown must never change its choice (Tk's
        # Combobox steps through its values on the wheel); scroll the
        # panel instead and stop the Combobox's own binding.
        for box in (self.freq_combobox, self.wire_combobox,
                    self.visa_combobox):
            box.bind("<MouseWheel>", lambda e: (_wheel(e), "break")[1])

        console_frame = self.create_console_frame(scrollable_frame)
        console_frame.pack(fill="both", expand=True, padx=10, pady=5)

        self.create_graph_frame(right_panel)

        # sashpos() silently no-ops before the PanedWindow is mapped.
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            target = content_w + 30 if content_w > 1 else self.LEFT_PANEL_WIDTH
            self.main_pane.sashpos(0, target)
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1)
                )
        except tk.TclError:
            if attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1)
                )

    def create_info_frame(self, parent):
        frame = ttk.LabelFrame(parent, text="Information")
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(
            frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0,
        )
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=(15, 10), pady=10)

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH).resize(
                    (self.LOGO_SIZE, self.LOGO_SIZE), RESAMPLE_FILTER
                )
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    self.LOGO_SIZE / 2, self.LOGO_SIZE / 2,
                    image=self.logo_image,
                )
            except Exception:
                pass

        institute_font = ("Segoe UI", self.FONT_SIZE_BASE + 2, "bold")
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_BG_DARK,
        ).grid(row=0, column=1, padx=10, pady=(10, 0), sticky="sw")
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_BG_DARK,
        ).grid(row=1, column=1, padx=10, sticky="nw")

        return frame

    def create_input_frame(self, parent):
        frame = ttk.LabelFrame(parent, text="Experiment Parameters")
        for i in range(2):
            frame.grid_columnconfigure(i, weight=1)

        self.entries = {}
        padx = 10

        def _vfloat(P):
            # A number, or one on its way: "5e" and "5e-" lead to "5e-1".
            if P in ("", "-", ".", "-."):
                return True
            if any(ch not in "0123456789.eE+-" for ch in P):
                return False  # also keeps out "inf" / "nan"
            for candidate in (P, P + "0"):
                try:
                    float(candidate)
                    return True
                except ValueError:
                    pass
            return False

        self._vfloat_cmd = (frame.register(_vfloat), "%P")

        # This module does not use DC bias - DCV/DCE are never sent.
        # (Deliberately not shown in the UI; see the SAFETY note in the
        # module docstring and initialize_instrument.)

        self._add_entry(
            frame, "Sample Name", "sample_name", 1, 0, colspan=2,
            default="Sample_AlphaAN",
        )
        self._add_entry(
            frame, "Comment (WinDETA header)", "comment", 3, 0, colspan=2,
            default="Alpha-AN frequency scan",
        )
        self._add_entry(
            frame, "AC Voltage (Vrms)", "acv", 5, 0, default="1.0"
        )
        self._add_entry(
            frame, "Integration Time (s)", "mtm", 5, 1, default="0.5"
        )

        # Geometry can be given either as a round-plate DIAMETER or directly
        # as an electrode AREA (irregular electrodes), in mm / mm^2 as
        # WinDETA. Each mode keeps its own value, so flipping the toggle
        # never turns an area into a diameter: defaults D = 1 mm,
        # A = 1 mm^2, d = 1 mm. Diameter is the default mode (WinDETA's
        # round plate electrode).
        self.geom_mode_var = tk.StringVar(value="diameter")
        self._geom_values = {"area": "1.0", "diameter": "1.0"}
        geom_radio_frame = ttk.Frame(frame)
        geom_radio_frame.grid(
            row=7, column=0, columnspan=2, padx=padx, pady=(2, 0), sticky="w"
        )
        Label(
            geom_radio_frame, text="Geometry input:", font=self.FONT_BASE
        ).pack(side="left")
        self.geom_radios = []
        for text, value in (("Area (mm²)", "area"),
                            ("Diameter (mm)", "diameter")):
            radio = ttk.Radiobutton(
                geom_radio_frame, text=text, value=value,
                variable=self.geom_mode_var,
                command=self._on_geom_mode_change,
            )
            radio.pack(side="left", padx=(10, 0))
            self.geom_radios.append(radio)

        self.lbl_geom = self._add_entry(
            frame, "Electrode Diameter (mm)", "geom_value", 8, 0,
            default="1.0",
        )
        self._add_entry(
            frame, "Sample Thickness (mm)", "thickness_mm", 8, 1,
            default="1.0",
        )
        self._add_entry(
            frame, "Initial Delay (s)", "delay", 10, 0, default="1.0"
        )

        Label(
            frame, text="ZG4 Wire Mode (FRS):", font=self.FONT_BASE
        ).grid(row=10, column=1, padx=padx, pady=(2, 0), sticky="w")
        self.wire_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state="readonly",
            values=list(WIRE_MODES),
        )
        self.wire_combobox.set("2")
        self.wire_combobox.grid(
            row=11, column=1, padx=padx, pady=(0, 10), sticky="ew"
        )

        for key in ("acv", "mtm", "geom_value", "thickness_mm", "delay"):
            self.entries[key].config(
                validate="key", validatecommand=self._vfloat_cmd
            )

        # Live C0 readout, recomputed as the geometry is typed.
        self.lbl_c0 = ttk.Label(
            frame, text="C0 = --", font=self.FONT_BASE,
            foreground=self.CLR_TEXT_DARK,
        )
        self.lbl_c0.grid(row=12, column=0, columnspan=2, padx=padx, sticky="w")
        for key in ("geom_value", "thickness_mm"):
            self.entries[key].bind("<KeyRelease>", self._update_c0_label)
        self._update_c0_label()

        # Three frozen scan recipes (never editable, so runs stay comparable
        # point-for-point), a WinDETA-style Start/End/Factor list, and a
        # custom list the user types. The custom box and its List Maker
        # button are greyed, and the Start/End/Factor row hidden, unless
        # chosen.
        Label(
            frame, text="Frequency List:", font=self.FONT_BASE
        ).grid(
            row=13, column=0, columnspan=2, padx=padx, pady=(10, 2), sticky="w"
        )
        freq_frame = ttk.Frame(frame)
        freq_frame.grid(
            row=14, column=0, columnspan=2, padx=padx, pady=(0, 4),
            sticky="ew",
        )
        freq_frame.grid_columnconfigure(0, weight=1)
        self.freq_combobox = ttk.Combobox(
            freq_frame, font=self.FONT_BASE, state="readonly",
            values=[LOG_FREQ_LABEL] + list(FREQ_PRESETS) + [CUSTOM_FREQ_LABEL],
        )
        self.freq_combobox.set(DEFAULT_FREQ_CHOICE)
        self.freq_combobox.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.freq_combobox.bind(
            "<<ComboboxSelected>>", self._on_freq_list_change
        )

        self.lbl_custom_freq = Label(
            freq_frame, font=("Segoe UI", 9),
            text=f"Frequencies in Hz, comma-separated "
                 f"({FREQ_HW_MIN:g} to {FREQ_HW_MAX:g} Hz):",
        )
        self.lbl_custom_freq.grid(row=2, column=0, pady=(4, 0), sticky="w")
        self.list_maker_button = ttk.Button(
            freq_frame, text="List Maker", width=10,
            command=launch_list_maker,
        )
        self.list_maker_button.grid(row=2, column=1, pady=(4, 0), sticky="e")
        self.custom_freq_text = tk.Text(
            freq_frame, height=3, wrap="word", font=self.FONT_CONSOLE,
            relief="solid", bd=1,
        )
        self.custom_freq_text.grid(
            row=3, column=0, columnspan=2, pady=(2, 0), sticky="ew"
        )
        self.custom_freq_text.bind(
            "<KeyRelease>", self._update_custom_freq_hint
        )
        # WinDETA "Measurement Points by Steps": Start, End, Factor.
        # Always shown, greyed unless the WinDETA-style list is chosen.
        self.log_freq_frame = ttk.Frame(freq_frame)
        self.log_freq_frame.grid(
            row=1, column=0, columnspan=2, pady=(4, 0), sticky="ew"
        )
        self.log_freq_entries = {}
        self.log_freq_labels = []
        for col, (key, text, default) in enumerate(zip(
            ("start", "end", "factor"),
            ("Start [Hz]", "End [Hz]", "Factor"),
            LOG_FREQ_DEFAULTS,
        )):
            self.log_freq_frame.grid_columnconfigure(col, weight=1)
            label = Label(
                self.log_freq_frame, text=text, font=("Segoe UI", 9)
            )
            label.grid(row=0, column=col, sticky="w")
            self.log_freq_labels.append(label)
            entry = ttk.Entry(self.log_freq_frame, width=9,
                              font=self.FONT_BASE)
            entry.insert(0, default)
            entry.grid(row=1, column=col, padx=(0, 4), sticky="ew")
            entry.bind("<KeyRelease>", self._update_custom_freq_hint)
            self.log_freq_entries[key] = entry

        # Full panel width (wraplength follows the frame); a click toggles
        # between the short and the complete point list.
        self.hint_show_all = False
        self.lbl_custom_hint = Label(
            freq_frame, text="", font=("Segoe UI", 9), anchor="w",
            justify="left", wraplength=self.LEFT_PANEL_WIDTH - 60,
            cursor="hand2",
        )
        self.lbl_custom_hint.grid(row=4, column=0, columnspan=2, sticky="ew")
        self.lbl_custom_hint.bind("<Button-1>", self._toggle_hint_list)
        freq_frame.bind(
            "<Configure>",
            lambda e: self.lbl_custom_hint.config(
                wraplength=max(e.width - 8, 100)),
        )
        self._on_freq_list_change()

        Label(
            frame, text="Alpha-AN VISA (GPIB):", font=self.FONT_BASE
        ).grid(
            row=15, column=0, columnspan=2, padx=padx, pady=(10, 2), sticky="w"
        )
        self.visa_combobox = ttk.Combobox(
            frame, font=self.FONT_BASE, state="readonly"
        )
        self.visa_combobox.grid(
            row=16, column=0, columnspan=2, padx=padx, pady=(0, 10),
            sticky="ew",
        )

        self.scan_button = ttk.Button(
            frame, text="Scan Instruments", command=self._scan_for_visa
        )
        self.scan_button.grid(row=17, column=0, padx=padx, pady=5, sticky="ew")

        ttk.Button(
            frame, text="Browse Save Loc...",
            command=self._browse_file_location,
        ).grid(row=17, column=1, padx=padx, pady=5, sticky="ew")

        # Where the files go; red until a folder is chosen.
        self.lbl_save_loc = ttk.Label(
            frame, text="Save to: (not set - use Browse Save Loc...)",
            font=("Segoe UI", 9), foreground="#B00020",
        )
        self.lbl_save_loc.grid(
            row=18, column=0, columnspan=2, padx=padx, sticky="w"
        )

        # Output formats. Both on by default; at least one is required.
        self.fmt_pica_var = tk.BooleanVar(value=True)
        self.fmt_windeta_var = tk.BooleanVar(value=True)
        fmt_frame = ttk.Frame(frame)
        fmt_frame.grid(
            row=19, column=0, columnspan=2, padx=padx, pady=(2, 0), sticky="w"
        )
        Label(fmt_frame, text="Save as:", font=self.FONT_BASE).pack(side="left")
        ttk.Checkbutton(
            fmt_frame, text="PICA format (.dat)", variable=self.fmt_pica_var,
        ).pack(side="left", padx=(10, 0))
        ttk.Checkbutton(
            fmt_frame, text="WinDETA format (.txt)",
            variable=self.fmt_windeta_var,
        ).pack(side="left", padx=(10, 0))

        # REF calibration is a DELIBERATE, SEPARATE action. Start never
        # calibrates: the sample may be permanently mounted in the cell.
        self.cal_button = ttk.Button(
            frame, text="Run REF Calibration",
            command=self.run_reference_calibration,
        )
        self.cal_button.grid(
            row=20, column=0, columnspan=2, padx=padx, pady=(10, 2),
            sticky="ew",
        )

        self.lbl_cal_age = ttk.Label(
            frame, text=self.cal_age_str, font=("Segoe UI", 9),
            foreground=self.CLR_TEXT_DARK,
        )
        self.lbl_cal_age.grid(
            row=21, column=0, columnspan=2, padx=padx, sticky="w"
        )

        self.start_button = ttk.Button(
            frame, text="Start Sweep", command=self.start_sweep,
            style="Start.TButton",
        )
        self.start_button.grid(
            row=22, column=0, padx=(padx, 5), pady=15, sticky="ew"
        )
        self.stop_button = ttk.Button(
            frame, text="Stop", command=self.stop_sweep,
            style="Stop.TButton", state="disabled",
        )
        self.stop_button.grid(
            row=22, column=1, padx=(5, padx), pady=15, sticky="ew"
        )

        self.lbl_status = ttk.Label(
            frame, text="Measuring: -- Hz",
            font=("Segoe UI", 12, "bold"),
            foreground=self.CLR_ACCENT_RED,
        )
        self.lbl_status.grid(row=23, column=0, columnspan=2, pady=5)

        self.progress_bar = ttk.Progressbar(
            frame, orient="horizontal", mode="determinate",
            style="green.Horizontal.TProgressbar",
        )
        self.progress_bar.grid(
            row=24, column=0, columnspan=2, padx=padx, pady=(5, 10),
            sticky="ew",
        )

        return frame

    def create_console_frame(self, parent):
        frame = LabelFrame(
            parent,
            text="Console Output",
            relief="groove",
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE,
        )
        self.console_widget = scrolledtext.ScrolledText(
            frame,
            state="disabled",
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap="word",
            bd=0,
            height=8,
        )
        self.console_widget.pack(pady=5, padx=5, fill="both", expand=True)
        self.log(
            f"Alpha-AN Frequency Scan initialized. "
            f"{len(FREQ_PRESETS)} frozen frequency presets available, "
            f"plus a custom list."
        )
        self.log(self.cal_age_str)
        return frame

    def create_graph_frame(self, parent):
        # Constrained layout re-fits the margins on every resize, so the
        # axis labels are never clipped at narrow widths.
        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG,
                             layout="constrained")

        self.ax_eps1 = self.figure.add_subplot(2, 1, 1)
        self.line_eps1, = self.ax_eps1.plot(
            [], [], color="#C00000", marker="o", markersize=3, linestyle="-"
        )
        self.ax_eps1.set_ylabel("Permittivity, ε′")
        self.ax_eps1.set_xscale("log")
        self.ax_eps1.grid(True, linestyle="--", alpha=0.7)

        # Bottom panel: loss factor tan(delta) = eps''/eps', as WinDETA plots.
        self.ax_tand = self.figure.add_subplot(2, 1, 2)
        self.line_tand, = self.ax_tand.plot(
            [], [], color="#2A6B3A", marker="s", markersize=3, linestyle="-"
        )
        self.ax_tand.set_xlabel("Frequency (Hz)")
        self.ax_tand.set_ylabel("Loss factor, tan δ")
        self.ax_tand.set_xscale("log")
        self.ax_tand.grid(True, linestyle="--", alpha=0.7)

        # Empty axes before a run: the Alpha-AN span, no fake y ticks.
        for ax in (self.ax_eps1, self.ax_tand):
            ax.set_xlim(10, 1e7)
            ax.set_yticks([])

        # Plot bar: row 0 = log-Y toggle, row 1 = Top / Bottom Y pickers.
        # Styled with PlotBar.* (matching CLR_GRAPH_BG) and packed fill="x"
        # so there is no abrupt colour edge on the right. Two rows fit
        # inside the ~630 px plot pane at 1300 px min width; postoffset
        # widens only the dropdown. Stay live during a sweep (not in
        # _set_inputs_enabled): switching never alters what is saved.
        plot_bar = ttk.Frame(parent, style="PlotBar.TFrame")
        plot_bar.pack(fill="x", padx=12, pady=(8, 4))
        ttk.Checkbutton(
            plot_bar,
            text="Log Y scale (decade autoscale)",
            variable=self.log_y_var,
            command=self._on_log_y_toggle,
            style="PlotBar.TCheckbutton",
        ).grid(row=0, column=0, columnspan=4, sticky="w")
        ttk.Style().configure("PlotY.TCombobox", postoffset=(0, 0, 130, 0))
        labels = [PLOT_COLUMN_LABELS[name] for name in PLOT_MENU_ORDER]
        ttk.Label(plot_bar, text="Top Y:", style="PlotBar.TLabel").grid(
            row=1, column=0, sticky="w", pady=(4, 0))
        self.top_y_combobox = ttk.Combobox(
            plot_bar, textvariable=self.top_y_var, values=labels,
            state="readonly", width=24, height=15, style="PlotY.TCombobox",
        )
        self.top_y_combobox.grid(
            row=1, column=1, sticky="w", padx=(6, 0), pady=(4, 0))
        self.top_y_combobox.bind("<<ComboboxSelected>>",
                                 self._on_y_column_change)
        ttk.Label(plot_bar, text="Bottom Y:", style="PlotBar.TLabel").grid(
            row=1, column=2, sticky="w", padx=(16, 0), pady=(4, 0))
        self.bottom_y_combobox = ttk.Combobox(
            plot_bar, textvariable=self.bottom_y_var, values=labels,
            state="readonly", width=24, height=15, style="PlotY.TCombobox",
        )
        self.bottom_y_combobox.grid(
            row=1, column=3, sticky="w", padx=(6, 0), pady=(4, 0))
        self.bottom_y_combobox.bind("<<ComboboxSelected>>",
                                    self._on_y_column_change)

        self.canvas = FigureCanvasTkAgg(self.figure, parent)
        self.canvas.get_tk_widget().pack(
            fill=tk.BOTH, expand=True, padx=0, pady=0
        )

    def _on_log_y_toggle(self):
        """Re-snap axes from scratch when the log-Y checkbox flips."""
        self._decade_ylims.clear()
        self._update_sweep_plot()

    def _on_y_column_change(self, event=None):
        """A Y column picker changed: re-snap from scratch and redraw.
        Safe mid-sweep; the stored data already holds every column."""
        if event is not None:
            try:
                event.widget.selection_clear()  # drop the text highlight
            except (AttributeError, tk.TclError):
                pass
        self._decade_ylims.clear()
        self._update_sweep_plot()

    def _y_column(self, which):
        """Selected column name for the "top" or "bottom" plot."""
        default = DEFAULT_TOP_Y if which == "top" else DEFAULT_BOTTOM_Y
        var = getattr(self, which + "_y_var", None)
        return plot_column_of(var.get() if var is not None else default,
                              default)

    def _plot_storage(self):
        """data_storage with every plot column present. A store built
        with only the legacy keys gets its eps1 / tand lists adopted as
        the Eps' / Tan(Delta) columns, so the aliases stay shared."""
        store = self.data_storage
        for legacy, name in LEGACY_PLOT_KEYS.items():
            if name not in store:
                store[name] = store.setdefault(legacy, [])
        for name in ("freq",) + PLOT_COLUMNS:
            store.setdefault(name, [])
        return store

    def _decade_autoscale_y(self, ax, values, key):
        """LabVIEW-style decade autoscale: snap y-limits to
        [10^floor(log10(min_pos)), 10^ceil(log10(max_pos))]; expand only,
        whole decades at a time, so the scale never jitters per point.
        Linear fallback if no positive finite data."""
        finite = [v for v in values if isinstance(v, (int, float))
                  and math.isfinite(v)]
        pos = [v for v in finite if v > 0]
        # A zero/negative point (e.g. tan delta < 0 for an inductive
        # sample) would vanish on a log axis, so show it linear instead.
        if not pos or len(pos) < len(finite):
            ax.set_yscale('linear')
            ax.set_autoscaley_on(True)
            ax.relim()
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
        # Also re-apply if the axis is not log (e.g. a column switch left
        # it linear while these limits were cached).
        if cur != (lo, hi) or ax.get_yscale() != 'log':
            self._decade_ylims[key] = (lo, hi)
            ax.set_yscale('log')
            ax.set_ylim(lo, hi)
        return True

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state="normal")
        self.console_widget.insert("end", f"[{timestamp}] {message}\n")
        self.console_widget.see("end")
        self.console_widget.config(state="disabled")

    def _add_entry(self, parent, text, dict_key, r, c, colspan=1, default=""):
        label = Label(parent, text=f"{text}:", font=self.FONT_BASE)
        label.grid(row=r, column=c, padx=10, pady=(2, 0), sticky="w")
        entry = Entry(parent, font=self.FONT_BASE)
        entry.grid(
            row=r + 1, column=c, columnspan=colspan, padx=10,
            pady=(0, 10), sticky="ew",
        )
        entry.insert(0, default)
        self.entries[dict_key] = entry
        return label

    def _on_geom_mode_change(self):
        """Relabel the geometry entry when the Diameter/Area toggle flips,
        parking the old mode's value and restoring the new mode's."""
        new_mode = self.geom_mode_var.get()
        old_mode = "diameter" if new_mode == "area" else "area"
        entry = self.entries["geom_value"]
        self._geom_values[old_mode] = entry.get()
        entry.delete(0, "end")
        entry.insert(0, self._geom_values[new_mode])
        if new_mode == "area":
            self.lbl_geom.config(text="Electrode Area (mm²):")
        else:
            self.lbl_geom.config(text="Electrode Diameter (mm):")
        self._update_c0_label()

    def _compute_c0_from_inputs(self, geom_value, thickness_mm):
        """C0 from the current geometry mode and typed values."""
        if self.geom_mode_var.get() == "area":
            return compute_c0_from_area(geom_value, thickness_mm)
        return compute_c0(geom_value, thickness_mm)

    def _update_c0_label(self, _event=None):
        # The worker reads self.c0_farads for every point, so it is only
        # (re)set while idle; start_sweep fixes it for the run.
        idle = not (self.is_running or self._stopping)
        try:
            g = float(self.entries["geom_value"].get())
            t = float(self.entries["thickness_mm"].get())
            c0 = self._compute_c0_from_inputs(g, t)
            if idle:
                self.c0_farads = c0
            self.lbl_c0.config(text=f"C0 = {c0:.5e} F")
        except (ValueError, ZeroDivisionError):
            if idle:
                self.c0_farads = None
            self.lbl_c0.config(text="C0 = -- (check geometry)")

    def _set_inputs_enabled(self, enabled):
        """Lock every parameter widget during a run so the screen always
        shows what is being measured; unlock afterwards."""
        state = "normal" if enabled else "disabled"
        for entry in self.entries.values():
            entry.config(state=state)
        for radio in self.geom_radios:
            radio.config(state=state)
        for box in (self.freq_combobox, self.wire_combobox,
                    self.visa_combobox):
            box.config(state="readonly" if enabled else "disabled")
        self.custom_freq_text.config(state=state)
        if enabled:
            self._on_freq_list_change()  # restores Start/End/Factor greying
        else:
            for entry in self.log_freq_entries.values():
                entry.config(state="disabled")

    def _entry_float(self, key, name):
        """Float from an entry, or a ValueError that names the box."""
        text = self.entries[key].get().strip()
        try:
            return float(text)
        except ValueError:
            self.entries[key].focus_set()
            raise ValueError(f'{name}: "{text}" is not a number.') from None

    def _set_status(self, text, color=None):
        self.lbl_status.config(text=text,
                               foreground=color or self.CLR_ACCENT_RED)

    # --- VISA helpers ----------------------------------------------------

    def _selected_visa_address(self):
        raw = self.visa_combobox.get()
        if "  ->  " in raw:
            return raw.split("  ->  ")[0].strip()
        return raw.strip()

    def _scan_for_visa(self):
        """Bus census: which addresses are occupied. Sends nothing.

        The VISA edition queries *IDN? on every resource it enumerates and
        auto-selects whatever answers 'NOVOCONTROL'. That is not possible
        here and would not be wanted anyway: this edition uses ibln, which
        asserts a listen address and watches the NDAC handshake line without
        putting a single byte on the bus. The Alpha answers its own command
        set rather than SCPI, so a listener is the evidence; identity is
        established by the *IDN? and INTTYP? that Connect already sends.
        """
        if not GPIB_AVAILABLE or self.backend.driver is None:
            self.log("ERROR: no usable NI-488.2 driver.")
            for line in GPIB_DRIVER_REPORT:
                self.log(f"  {line}")
            return

        self.log("Scanning the GPIB bus (listen handshake only; nothing is "
                 "sent to any instrument)...")
        driver = self.backend.driver
        found = []

        try:
            for board in SCAN_BOARDS:
                probe, sta = driver.ensure_controller(board, 1, self.log)
                if probe is None:
                    self.log(f"  board {board} unusable: {sta_text(sta)}; "
                             f"{iberr_text(driver.error_code())}")
                    continue
                for pad in SCAN_ADDRESSES:
                    present, _sta = driver.listener_at(board, pad)
                    if present:
                        label = f"GPIB{board}::{pad}::INSTR"
                        found.append(label)
                        self.log(f"  listener at {label}")

            self.visa_combobox["values"] = found

            default = f"GPIB0::{DEFAULT_ALPHA_PAD}::INSTR"
            if len(found) == 1:
                self.visa_combobox.set(found[0])
                self.log("One instrument on the bus; selected. Press Connect "
                         "to confirm it is an Alpha with a ZG4.")
            elif default in found:
                self.visa_combobox.set(default)
                self.log(
                    f"{len(found)} instruments on the bus; selected {default}, "
                    "the Alpha's address in WinALPHA. Press Connect to "
                    "confirm it is an Alpha with a ZG4."
                )
            elif found:
                self.log(
                    f"{len(found)} instruments on the bus. Choose the "
                    "Alpha's address (WinALPHA > Analyzer > Auto-detect "
                    "shows it), then press Connect."
                )
            else:
                self.log("No listeners. Check instrument power, cable "
                         "seating, the address set on the instrument, and "
                         "that no other GPIB program (WinDETA) holds the "
                         "bus.")

        except Exception as e:
            self.log(f"ERROR during scan: {e}")

    def _on_freq_list_change(self, _event=None):
        """Show the custom-list box and List Maker only for the custom
        list; grey the Start/End/Factor row unless that list is chosen."""
        choice = self.freq_combobox.get()
        custom = choice == CUSTOM_FREQ_LABEL
        log_mode = choice == LOG_FREQ_LABEL
        self.hint_show_all = False  # every switch starts with the short list

        for entry in self.log_freq_entries.values():
            entry.config(state="normal" if log_mode else "disabled")
        for label in self.log_freq_labels:
            label.config(fg=self.CLR_TEXT_DARK if log_mode else "#8A837D")

        for widget in (self.lbl_custom_freq, self.list_maker_button,
                       self.custom_freq_text):
            if custom:
                widget.grid()
            else:
                widget.grid_remove()

        if custom or log_mode:
            self.lbl_custom_hint.grid()
            self._update_custom_freq_hint()
        else:
            # An empty Label still draws as a blank strip, so hide it.
            self.lbl_custom_hint.grid_remove()

    def _log_list_from_entries(self):
        """(frequencies, factor) from the Start/End/Factor boxes.
        Raises ValueError with a readable reason."""
        numbers = {}
        for key, name in (("start", "Start"), ("end", "End"),
                          ("factor", "Factor")):
            text = self.log_freq_entries[key].get().strip()
            try:
                numbers[key] = float(text)
            except ValueError:
                raise ValueError(
                    f"{name}: '{text}' is not a number (e.g. 20, 3e6, 1.4)."
                ) from None
        freqs = build_log_frequency_list(
            numbers["start"], numbers["end"], numbers["factor"]
        )
        return freqs, numbers["factor"]

    def _point_list_text(self, freqs):
        """'N points: ...' for the hint: every point up to
        HINT_FULL_LIST_MAX, else the first 40 and last 10 unless the user
        clicked for the whole list."""
        fmt = [f"{f:.4g}" for f in freqs]
        if len(fmt) <= HINT_FULL_LIST_MAX:
            return f"{len(fmt)} points: {', '.join(fmt)} Hz"
        if self.hint_show_all:
            return (f"{len(fmt)} points: {', '.join(fmt)} Hz "
                    f"(click to shorten)")
        return (f"{len(fmt)} points: {', '.join(fmt[:40])}, ... "
                f"{', '.join(fmt[-10:])} Hz (click to show all)")

    def _toggle_hint_list(self, _event=None):
        # Only a long Start/End/Factor list has anything to expand.
        if str(self.lbl_custom_hint.cget("cursor")) != "hand2":
            return
        self.hint_show_all = not self.hint_show_all
        self._update_custom_freq_hint()

    def _update_custom_freq_hint(self, _event=None):
        """Live readout under the custom box or the Start/End/Factor row:
        point count and span, or the reason the list would be refused."""
        if self.freq_combobox.get() == LOG_FREQ_LABEL:
            try:
                freqs, _factor = self._log_list_from_entries()
            except ValueError as e:
                self.lbl_custom_hint.config(text=str(e), fg="#B00020",
                                            cursor="")
                return
            self.lbl_custom_hint.config(
                text=self._point_list_text(freqs), fg=self.CLR_TEXT_DARK,
                cursor="hand2" if len(freqs) > HINT_FULL_LIST_MAX else "",
            )
            return
        if self.freq_combobox.get() != CUSTOM_FREQ_LABEL:
            return
        self.lbl_custom_hint.config(cursor="")
        text = self.custom_freq_text.get("1.0", "end")
        if not text.strip():
            self.lbl_custom_hint.config(
                text="Type or paste a list, e.g. 20, 100, 1000, 1e4, 1e5",
                fg=self.CLR_TEXT_DARK,
            )
            return
        try:
            freqs = parse_frequency_list(text)
        except ValueError as e:
            self.lbl_custom_hint.config(text=str(e), fg="#B00020")
            return
        self.lbl_custom_hint.config(
            text=f"{len(freqs)} points, {min(freqs):g} Hz to "
                 f"{max(freqs):g} Hz",
            fg=self.CLR_TEXT_DARK,
        )

    def _selected_frequencies(self):
        """(label for headers/log, frequency tuple) for the chosen list."""
        choice = self.freq_combobox.get()
        if choice == CUSTOM_FREQ_LABEL:
            freqs = parse_frequency_list(
                self.custom_freq_text.get("1.0", "end")
            )
            return f"Custom list ({len(freqs)} pts)", freqs
        if choice == LOG_FREQ_LABEL:
            freqs, factor = self._log_list_from_entries()
            return log_list_label(freqs, factor), freqs
        return choice, FREQ_PRESETS[choice]

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            shown = path if len(path) <= 55 else "..." + path[-52:]
            self.lbl_save_loc.config(text=f"Save to: {shown}",
                                     foreground=self.CLR_TEXT_DARK)
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    # --- REF calibration --------------------------------------------------

    def run_reference_calibration(self):
        """Prompt, then run ZRUNCAL REF in a worker thread.

        Deliberately never invoked from start_sweep: with a permanently
        mounted cell the operator cannot disconnect the sample on demand.
        """
        if self.is_running or self.is_calibrating:
            return

        visa_addr = self._selected_visa_address()
        if not visa_addr:
            messagebox.showerror(
                "Calibration", "Select the Alpha-AN VISA address first."
            )
            return

        if not messagebox.askokcancel(
            "Reference Calibration",
            "You are about to run a REF (reference) calibration on the "
            f"Alpha-AN at {visa_addr}.\n\n"
            "What it does:\n"
            "  - Measures the analyzer's internal reference capacitors "
            "against each other and stores the result INSIDE the "
            "instrument, replacing the previous REF calibration.\n"
            "  - Every later sweep (from PICA or WinDETA) uses this new "
            "calibration.\n"
            "  - Takes about 30 seconds. Start is locked until it ends.\n\n"
            "Before you press OK:\n"
            "  - DISCONNECT the sample: take the cables off the ZG4's "
            "I high and I low terminals (Alpha-A manual, p. 78). Nothing "
            "may be connected to the sample interface.\n"
            "  - Close WinALPHA / WinDETA so nothing else uses the GPIB "
            "bus.\n\n"
            "Afterwards: reconnect the sample before starting a sweep.\n\n"
            "OK = start the calibration now.   Cancel = go back, nothing "
            "is sent.",
            icon="warning",
        ):
            return

        self.is_calibrating = True
        self.cal_button.config(state="disabled")
        self.start_button.config(state="disabled")
        self.scan_button.config(state="disabled")
        self.lbl_status.config(text="Calibrating: REF...")
        self.log("Starting reference calibration (sample disconnected)...")

        self.cal_thread = threading.Thread(
            target=self._cal_loop, args=(visa_addr,), daemon=True
        )
        self.cal_thread.start()
        self.root.after(200, self._poll_cal_queue)

    def _cal_loop(self, visa_addr):
        """Worker thread: connect, calibrate, disconnect. Never raises out."""
        try:
            self.backend.connect(visa_addr)
            warning = self.backend.run_reference_calibration()
            # A calibration may leave its own ACV and DCE behind (Alpha-A
            # manual, p. 135).
            if self.backend.safe_state() is False:
                warning = ("The generator could not be confirmed off. Check "
                           "the Alpha before you reconnect the sample. "
                           + (warning or ""))
            result = ("CAL_DONE", warning)
        except Exception as e:
            self.backend.safe_state()
            result = ("CAL_ERROR", (e, traceback.format_exc()))
        finally:
            try:
                self.backend.close_instrument()
            except Exception:
                pass
        # Only now: the window tells the user to reconnect the sample.
        self.cal_queue.put(result)

    def _poll_cal_queue(self):
        try:
            while not self.cal_queue.empty():
                kind, payload = self.cal_queue.get_nowait()
                if kind == "CAL_DONE":
                    self._finish_calibration(None, payload)
                    return
                if kind == "CAL_ERROR":
                    self._finish_calibration(payload)
                    return
        except queue.Empty:
            pass

        if self.is_calibrating:
            self.root.after(200, self._poll_cal_queue)

    def _finish_calibration(self, error, warning=""):
        self.is_calibrating = False
        self.cal_button.config(state="normal")
        self.start_button.config(state="normal")
        self.scan_button.config(state="normal")

        if error is not None:
            exc, tb = error
            self.lbl_status.config(text="Calibration: FAILED")
            self.log(f"CALIBRATION ERROR: {exc}\n{tb}")
            messagebox.showerror(
                "Calibration Failed",
                f"Reference calibration failed:\n\n{exc}\n\n"
                "See console for the full traceback.",
            )
            return

        stamp = write_last_ref_cal()
        self.cal_age_str = format_cal_age(stamp)
        self.lbl_cal_age.config(text=self.cal_age_str)
        if warning:
            self.lbl_status.config(text="Calibration: SAVED, CHECK IT")
            self.log(f"CALIBRATION WARNING: {warning}")
            messagebox.showwarning("Calibration saved, but check it", warning)
            return
        self.lbl_status.config(text="Calibration: DONE")
        self.log(f"Reference calibration complete. {self.cal_age_str}")
        messagebox.showinfo(
            "Calibration Complete",
            "Reference calibration finished.\n\n"
            "RECONNECT the sample to the ZG4 before starting a sweep.",
        )

    # --- sweep ------------------------------------------------------------

    def start_sweep(self):
        try:
            if self.is_calibrating:
                raise RuntimeError("A calibration is still running.")
            if self.worker_thread is not None and self.worker_thread.is_alive():
                raise RuntimeError(
                    "The previous sweep is still shutting down; try again "
                    "in a moment."
                )

            geom_mode = self.geom_mode_var.get()
            freq_label, frequencies = self._selected_frequencies()
            params = {
                "sample_name": self.entries["sample_name"].get().strip(),
                "comment": self.entries["comment"].get().strip(),
                "acv": self._entry_float("acv", "AC Voltage"),
                "mtm": self._entry_float("mtm", "Integration Time"),
                "geometry_mode": geom_mode,
                "thickness_mm": self._entry_float(
                    "thickness_mm", "Sample Thickness"),
                "delay": self._entry_float("delay", "Initial Delay"),
                "wire_mode": self.wire_combobox.get(),
                "visa": self._selected_visa_address(),
                "freq_preset": freq_label,
                "frequencies": frequencies,
                "save_pica": self.fmt_pica_var.get(),
                "save_windeta": self.fmt_windeta_var.get(),
            }
            geom_value = self._entry_float(
                "geom_value",
                "Electrode Area" if geom_mode == "area"
                else "Electrode Diameter",
            )
            if geom_mode == "area":
                params["area_mm2"] = geom_value
            else:
                params["diameter_mm"] = geom_value
            missing = [name for name, value in (
                ("Sample Name", params["sample_name"]),
                ("VISA address", params["visa"]),
                ("Save Location", self.file_location_path),
            ) if not value]
            if missing:
                raise ValueError("Missing: " + ", ".join(missing) + ".")
            # The sample name becomes part of the file name.
            if any(ch in params["sample_name"] for ch in '\\/:*?"<>|'):
                raise ValueError(
                    'Sample Name cannot contain \\ / : * ? " < > |'
                )
            if not os.path.isdir(self.file_location_path):
                raise ValueError(
                    "Save Location no longer exists - choose it again "
                    "with Browse Save Loc..."
                )
            if not (params["save_pica"] or params["save_windeta"]):
                raise ValueError(
                    "Tick at least one output format (PICA or WinDETA)."
                )

            # Validate BEFORE opening the session: nothing unsafe ever
            # reaches the bus.
            validate_parameters(params)
            self.c0_farads = self._compute_c0_from_inputs(
                geom_value, params["thickness_mm"]
            )

            self.cal_age_str = format_cal_age(read_last_ref_cal())
            self.lbl_cal_age.config(text=self.cal_age_str)
            self.log(self.cal_age_str)

            # Connect + *RST take seconds on this thread: show it, and
            # lock the buttons so a second click cannot queue up.
            for button in (self.start_button, self.cal_button,
                           self.scan_button):
                button.config(state="disabled")
            self._set_status("Connecting to the Alpha-AN...")
            self.root.update_idletasks()

            self.backend.connect(params["visa"])
            self.backend.initialize_instrument(params)

            self._open_output_files(params)

            try:
                self.is_running = True
                self.start_button.config(state="disabled")
                self.cal_button.config(state="disabled")
                self.scan_button.config(state="disabled")
                self.stop_button.config(state="normal")
                self._set_inputs_enabled(False)
                self._end_status = None
                self.n_discarded = 0
                # Anything a previous, stopped run left behind.
                while not self.data_queue.empty():
                    self.data_queue.get_nowait()

                for key in self.data_storage:
                    self.data_storage[key].clear()
                self.line_eps1.set_data([], [])
                self.line_tand.set_data([], [])
                self._decade_ylims.clear()
                self.canvas.draw_idle()

                self.sweep_index = 0
                self.sweep_frequencies = params["frequencies"]
                self.progress_bar["value"] = 0
                self.progress_bar["maximum"] = len(self.sweep_frequencies)

                self.sweep_delay = params["delay"]
                self._set_status(
                    f"Initial delay {self.sweep_delay:g} s..."
                    if self.sweep_delay > 0
                    else "Measuring: waiting for first point..."
                )
                self.log(
                    f"Starting frequency sweep: {params['freq_preset']}, "
                    f"C0 = {self.c0_farads:.5e} F"
                )

                self.stop_event.clear()
                self.worker_thread = threading.Thread(
                    target=self._sweep_loop, daemon=True
                )
                self.worker_thread.start()
                self.root.after(100, self._poll_queue)

            except Exception as sweep_err:
                self.backend.close_instrument()
                raise sweep_err

        except Exception as e:
            if isinstance(e, ValueError):
                self.log(f"ERROR during startup: {e}")  # input mistake
            else:
                self.log(f"ERROR during startup: {traceback.format_exc()}")
            self.backend.close_instrument()
            if not self.is_running:
                for button in (self.start_button, self.cal_button,
                               self.scan_button):
                    button.config(state="normal")
                self._set_inputs_enabled(True)
                self._set_status("Measuring: -- Hz")
            # Before any run starts, so a dialog cannot stall a sweep.
            messagebox.showerror(
                "Initialization Error", f"Could not start sweep.\n\n{e}"
            )

    def _open_output_files(self, params):
        """Create both output files and write their headers."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = os.path.join(
            self.file_location_path,
            f"{params['sample_name']}_{timestamp}_AlphaAN_FreqScan",
        )
        # The suffix names the format; an unticked format gets no file
        # (empty path, skipped by _write_row).
        self.txt_filepath = (
            base + "_windeta_format.txt" if params["save_windeta"] else ""
        )
        self.dat_filepath = (
            base + "_pica_format.dat" if params["save_pica"] else ""
        )

        now = datetime.now()
        # Line 1 is the comment ONLY, exactly like the WinDETA exports; the
        # cal age lives in the PICA .dat header and the console instead.
        # Date/time matches Fscan_data_Novo_Windeta.dat: space-padded day,
        # zero-padded month and minute (e.g. " 9.07.2026, 20:00").
        date_str = f"{now.day:2d}.{now.month:02d}.{now.year}"
        time_str = f"{now.hour}:{now.minute:02d}"
        # newline="\r\n": WinDETA exports use CRLF. Explicit, so the files
        # are byte-identical on any OS (Python's default translation would
        # write LF on Linux).
        if self.txt_filepath:
            with open(self.txt_filepath, "w", encoding="utf-8",
                      newline="\r\n") as fh:
                fh.write(f"{params['comment']}, {date_str}, {time_str}\n")
                fh.write(
                    f"Fixed value(s) :  AC Volt  [Vrms]={params['acv']:.4e}\n"
                )
                fh.write(WINDETA_HEADER + "\n")

        if self.dat_filepath:
            with open(self.dat_filepath, "w", encoding="utf-8",
                      newline="\r\n") as fh:
                for line in dat_metadata_lines(
                    params, self.c0_farads, self.cal_age_str, now
                ):
                    fh.write(line + "\n")
                fh.write(PICA_HEADER + "\n")

        names = [os.path.basename(p)
                 for p in (self.txt_filepath, self.dat_filepath) if p]
        self.log(f"Output files: {', '.join(names)}")

    def _sweep_loop(self):
        """Worker thread: SRQ-driven per-point acquisition.

        Never polls ZTSTAT?/ZRE? during a measurement - the extra bus traffic
        degrades point accuracy. On any failure the generator is driven to a
        safe state HERE, before the error reaches the GUI.
        """
        self.backend.stop_event = self.stop_event
        try:
            # Interruptible: Stop during the initial delay ends the run now.
            if self.sweep_delay > 0 and self.stop_event.wait(self.sweep_delay):
                return

            for i, target_f in enumerate(self.sweep_frequencies):
                if self.stop_event.is_set():
                    break

                zr, zi, f_actual, status, ref = self.backend.measure_point(
                    target_f
                )

                if status != STATUS_RESULT_VALID:
                    if status in STATUS_FATAL:
                        # e.g. signal source disconnected mid-sweep: abort
                        # the whole run, do not just flag one point.
                        raise RuntimeError(
                            f"f={target_f:.6g} Hz: {status_message(status)} "
                            f"(status {status})."
                        )
                    self.data_queue.put(("FLAG", (i, target_f, status)))
                    continue
                if self.stop_event.is_set():
                    break  # measured after Stop: not part of this run

                # Convert with the ACTUAL frequency the analyzer used.
                row = impedance_to_dielectric(
                    zr, zi, f_actual, self.c0_farads
                )
                extra = loss_phase_cp_g(zr, zi, f_actual)
                derived = derived_columns(f_actual, zr, zi)
                self.data_queue.put(("POINT", (i, row, extra, derived, ref)))

            if not self.stop_event.is_set():
                self.data_queue.put(("DONE", None))

        except StopRequested:
            pass
        except Exception as e:
            # CRITICAL SAFETY: park the generator before surfacing the error.
            self.backend.safe_state()
            # Traceback must be captured HERE (worker thread) - the main
            # thread's format_exc() would just print "NoneType: None".
            self.data_queue.put(("ERROR", (e, traceback.format_exc())))
        finally:
            self.backend.stop_event = None

    def _poll_queue(self):
        """Main thread: drain the worker's queue."""
        try:
            while not self.data_queue.empty():
                kind, payload = self.data_queue.get_nowait()

                if kind == "DONE":
                    self._handle_sweep_completion()
                    return
                if kind == "ERROR":
                    exc, tb = payload
                    self._handle_sweep_error(exc, tb)
                    return
                if kind == "FLAG":
                    idx, f, status = payload
                    self.sweep_index = idx + 1
                    self.n_discarded += 1
                    self.progress_bar["value"] = self.sweep_index
                    self.log(
                        f"WARNING: f = {f:,.6g} Hz -> {status_message(status)} "
                        f"(status {status}). Point discarded."
                    )
                    continue

                idx, row, extra, derived, ref = payload
                self.sweep_index = idx + 1
                self.lbl_status.config(text=f"Measuring: {row[0]:,.6g} Hz")
                try:
                    self._process_sweep_point(row, extra, derived, ref)
                    self._update_sweep_plot()
                except Exception:
                    # One bad point must not stop the pump: the end of the
                    # sweep switches the AC signal off.
                    self.log(f"GUI ERROR (sweep goes on): {traceback.format_exc()}")
        except queue.Empty:
            pass

        if self.is_running:
            self.root.after(100, self._poll_queue)

    def _process_sweep_point(self, row, extra, derived, ref):
        f_actual, eps1, eps2 = row[0], row[1], row[2]
        self.log(
            f"f: {f_actual:,.6g} Hz | eps': {eps1:.4e} | "
            f"eps'': {eps2:.4e} | ref: {ref}"
        )
        self._write_row(row, extra, derived)

        # Every saved column, from the same file_rows the files use, so
        # any of them can be plotted whatever files are ticked. eps1 /
        # tand are aliases of the Eps' / Tan(Delta) lists.
        windeta, pica = file_rows(row, extra, derived)
        store = self._plot_storage()
        store["freq"].append(f_actual)
        for name, value in zip(PLOT_COLUMNS, windeta[1:] + pica[1:]):
            store[name].append(value)

    def _keeper(self):
        keeper = self.__dict__.get('_row_keeper')
        if keeper is None:
            keeper = self._row_keeper = RowKeeper(self.log)
        return keeper

    def _write_row(self, row, extra, derived):
        """Append one point to every enabled output file and flush.

        file_rows builds both rows from the same point (same actual
        frequency): WinDETA's 11 columns and the PICA 19-column LCR row.
        Write-on-acquisition: a crash or abort still leaves every acquired
        point on disk.
        """
        for path, values in zip((self.txt_filepath, self.dat_filepath),
                                file_rows(row, extra, derived)):
            if not path:
                continue
            line = "\t".join(f"{v:.5e}" for v in values)
            self._keeper().append(path, line + "\n", eol="\r\n")

    def _update_sweep_plot(self):
        store = self._plot_storage()
        freq = store["freq"]
        for ax, line, which in (
            (self.ax_eps1, self.line_eps1, "top"),
            (self.ax_tand, self.line_tand, "bottom"),
        ):
            column = self._y_column(which)
            data = store[column]
            key = (which, column)
            line.set_data(freq, data)
            ax.set_ylabel(PLOT_COLUMN_LABELS[column])
            if not data:
                # Nothing measured yet: keep the empty-axis look.
                self._decade_ylims.pop(key, None)
                ax.set_yscale('linear')
                ax.set_yticks([])
                continue
            if isinstance(ax.yaxis.get_major_locator(),
                          mpl.ticker.FixedLocator):
                # set_yticks([]) of the empty axis: restore the scale's
                # own tick locator (Auto for linear, Log for log).
                ax.set_yscale(ax.get_yscale())
            ax.set_autoscalex_on(True)
            ax.relim()
            ax.autoscale_view(scalex=True, scaley=False)
            if self.log_y_var.get():
                self._decade_autoscale_y(ax, data, key)
            else:
                # set_ylim() in the log branch switched autoscale off.
                ax.set_yscale('linear')
                ax.set_autoscaley_on(True)
                ax.autoscale_view(scaley=True)

        self.canvas.draw_idle()
        self.progress_bar["value"] = self.sweep_index

    # --- stop / teardown --------------------------------------------------

    def stop_sweep(self, reason=""):
        """Signal the worker to stop, then finish cleanup asynchronously.

        The instrument is closed only after the worker thread has exited
        (non-blocking root.after() poll), so the worker never touches a
        closed VISA handle and the GUI never freezes while a slow SRQ wait
        drains. The worker is NEVER hard-killed: cancel and SRQ timeout must
        both unwind through the safe-state path.
        """
        if self._stopping or not self.is_running:
            return
        self._stopping = True
        self.is_running = False
        self.stop_event.set()
        self._set_status("Measuring: STOPPING…")
        self.stop_button.config(state="disabled")

        if reason:
            self.log(f"Sweep stopped: {reason}")
        else:
            self.log("Sweep stopped by user.")
        self.log("Waiting for worker thread to finish...")

        # Stop aborts a running point within about 1 s, so the slowest thing
        # to wait for is an Alpha that is restarting or not answering. Only
        # a warning follows; the session is never closed under the worker.
        self._stop_deadline = time.time() + RESET_READY_TIMEOUT_S + 75.0
        self._stop_overdue_logged = False
        self._poll_worker_stopped(reason)

    def _poll_worker_stopped(self, reason):
        t = self.worker_thread
        if t is not None and t.is_alive():
            if time.time() >= self._stop_deadline and not getattr(self, "_stop_overdue_logged", False):
                self._stop_overdue_logged = True
                self.log(
                    "WARNING: worker is taking longer than expected to exit; "
                    "continuing to wait rather than closing GPIB concurrently."
                )
                self._set_status("Measuring: STOPPING (waiting on GPIB)…")
            self.root.after(200, lambda: self._poll_worker_stopped(reason))
            return
        self._finalize_stop(reason)

    def _finalize_stop(self, reason):
        try:
            self.backend.close_instrument()
            self.log("Instrument parked (ACV=0, ZCONSPL=0, *RST) and "
                     "released.")
        except Exception as e:
            self.log(f"WARNING: error closing instrument: {e}")

        self._keeper().finish()

        # No pop-ups at the end of a run (it may be unattended): the status
        # line, the console and a beep say how it ended.
        if self._end_status == "DONE":
            text = "Measuring: DONE"
            if self.n_discarded:
                text += f" ({self.n_discarded} points discarded)"
            self._set_status(text, "#2A6B3A")
            self.progress_bar["value"] = self.progress_bar["maximum"]
        elif self._end_status == "ERROR":
            self._set_status("Measuring: ERROR - see console")
        else:
            self._set_status("Measuring: STOPPED")
        self._end_status = None
        self.start_button.config(state="normal")
        self.scan_button.config(state="normal")
        self.cal_button.config(state="normal")
        self._set_inputs_enabled(True)
        self._stopping = False

        if self._close_after_stop:
            self.root.destroy()
            return
        self.root.bell()

    def _handle_sweep_completion(self):
        self._end_status = "DONE"
        self.log("Sweep finished successfully.")
        if self.n_discarded:
            self.log(f"{self.n_discarded} point(s) were discarded.")
        self.stop_sweep("Sweep naturally complete.")

    def _handle_sweep_error(self, exception, tb=None):
        self._end_status = "ERROR"
        self.log(f"RUNTIME ERROR: {exception}\n{tb or ''}")
        self.stop_sweep("A critical hardware or measurement error occurred.")

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno("Exit", "Sweep is running. Stop and exit?"):
                # Destroy is deferred to _finalize_stop so the worker can
                # exit cleanly through the safe-state path.
                self._close_after_stop = True
                self.stop_sweep("User closed application.")
        elif self._stopping:
            self._close_after_stop = True
        elif self.is_calibrating:
            messagebox.showwarning(
                "Calibration Running",
                "A reference calibration is in progress. "
                "Wait for it to finish before closing.",
            )
        else:
            self.backend.close_instrument()
            self.root.destroy()


def relaunch_in_32bit():
    """From 64-bit Python, restart this file under a 32-bit interpreter.

    Returns True when a 32-bit child was started (this process should then
    just exit), False when no 32-bit Python with matplotlib is installed.
    """
    import subprocess
    import sys
    script = os.path.abspath(__file__)
    for tag in ("-3.10-32", "-32"):
        launcher = ["py", tag]
        try:
            probe = subprocess.run(
                launcher + ["-c", "import struct, matplotlib; "
                            "print(struct.calcsize('P') * 8)"],
                capture_output=True, text=True, timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "32":
            subprocess.Popen(launcher + [script] + sys.argv[1:],
                             cwd=os.path.dirname(script))
            return True
    return False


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
    bits = struct.calcsize("P") * 8
    if not GPIB_AVAILABLE and bits == 64 and os.name == "nt":
        # The usual way to land here: double-clicking the file, or running
        # it from an IDE, both of which pick the default 64-bit Python.
        if relaunch_in_32bit():
            return
    if not GPIB_AVAILABLE:
        root = tk.Tk()
        root.withdraw()
        detail = "\n".join(GPIB_DRIVER_REPORT) or "No GPIB DLL found."
        if bits == 64:
            advice = (
                "\n\nThis is 64-bit Python and no 32-bit Python with "
                "matplotlib was found to hand over to. The lab's driver is "
                "the 32-bit gpib-32.dll, which can only be used from 32-bit "
                "Python:"
                "\n\n    py -3.10-32 Frequency_Scan_AlphaAN_32bit_GUI.py"
                "\n\nmatplotlib (and Pillow) must be installed in that "
                "interpreter."
            )
        else:
            advice = ("\n\nInstall or repair the GPIB driver, then reopen "
                      "this window.")
        messagebox.showerror("No GPIB driver", detail + advice)
        return

    root = tk.Tk()
    AlphaAN_FreqScan_GUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
