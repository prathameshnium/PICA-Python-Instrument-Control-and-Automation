'''
===============================================================================
 PROGRAM:      PICA Launcher (v2)

 PURPOSE:      A modernised dashboard for launching PICA measurement scripts.
               The main window is the Quick Select view: category -> module
               -> protocol, three dropdowns and a plain-language description
               of each choice. Everything PICA can launch lives in the
               Advanced Options window (View menu, or Ctrl+Shift+A), which
               keeps the full card grid and the whole instrument list.
               Both windows carry a status strip along the bottom edge: a
               temperature reading, a pressure placeholder, and -- on Quick
               Select -- a button that opens the Instrument Status window,
               where the per-instrument lights and the raw VISA/GPIB scan
               table live.

 STATUS:       The PICA launcher. `pica-gui` and run_pica.py open it as
               Advanced Options alone (main_advanced / start_in_advanced):
               the Quick Select window stays hidden until the Home button
               brings it up, closing Advanced Options quits, and the
               standalone scanner is not auto-opened. run_pica_v2.py and
               `python -m pica.main_v2` open it on Quick Select. The classic
               launcher (pica/main.py) is outdated, kept as View > Legacy
               Launcher and tools/legacy_stuff/run_pica_legacy.py.

 STATUS SAFETY (important):
               The launcher talks to the instruments ONLY at startup and when
               the user presses "Reload" on the status strip. It NEVER polls in
               the background, so once a measurement is launched the launcher
               stays off the GPIB bus. A running measurement must never be
               disturbed -- Reload therefore warns and asks for confirmation if
               any measurement launched from this window is still alive.

               The one opt-in exception: a LONG PRESS (or right-click) on
               Reload opens Continuous Logging, which reads the temperature
               controller the last scan found and the pressure gauge every
               N seconds into a CSV. It never repeats the bus scan, and it
               skips the GPIB temperature read while a launched measurement
               is running. Off until somebody presses Start.

               The scan identifies instruments by the content of their *IDN?
               reply rather than by address, so a re-addressed instrument is
               still found. The Novocontrol Alpha-AN is probed like any other
               instrument (it used to be identified once and then protected).
               An address listed in launcher_protected_gpib.json or
               SKIP_GPIB_ADDRESSES is never opened at all.

               Serial (ASRL) resources are never probed at all -- see
               PROBE_RESOURCE_PREFIXES.

 FINDING A MODULE:
               Ctrl+F (or View > Search Modules…) opens a search panel in
               the middle of the window it was pressed in. It is a fuzzy
               search over the module names, the categories,
               the instruments, the plain-language descriptions and the
               input fields, so "k2400 rt", "butterfly" or a misspelt
               "resistence" all land on the right program; Enter launches
               the highlighted result. In Advanced Options, resting the
               pointer on a module row for a moment opens a card that says
               what the program measures, which instruments it talks to and
               which fields it will ask for (pica/module_info.py).

 AUTHOR:       Prathamesh Deshmukh
 GUIDED BY:    Dr. Sudip Mukherjee
 INSTITUTE:    UGC-DAE Consortium for Scientific Research, Mumbai Centre
===============================================================================
'''
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, font, scrolledtext, Toplevel
import contextlib
import json
import math
import os
import re
import sys
import tempfile
import platform
import shlex
import shutil
import importlib.util   # find_spec: is pyvisa installed, without importing it
import subprocess
import webbrowser
import threading
import time             # per-address scan timing, so a slow scan says why
import multiprocessing
from multiprocessing import Process
from datetime import datetime

# Run this file directly (python pica/main_v2.py) and sys.path[0] is the pica
# folder, not the repo root, so "import pica.main" can bind to an older copy
# installed in site-packages instead of the one sitting next to this file. A
# launcher that half-loads a stale twin reports things like "Unknown module
# key" for modules that plainly exist, so put the repo root first.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Reuse the proven helpers from the legacy launcher so the launch path and the
# resolved script locations stay identical between v1 and v2.
from pica.main import (
    resource_path,
    GPIB_SCANNER_PATH,
    VISA_SCANNER_PATH,
    PLOTTER_PATH,
    UTILS_AVAILABLE,
    PICALauncherApp,
)
# The spawn target comes from a Tk-free module so a launched program does not
# import tkinter, PIL and pica.main just to unpickle it (pica/spawn_target.py).
from pica.spawn_target import (run_script_process, run_staged_process,
                                use_pica_icon, optimize_tk_responsiveness,
                                WarmSpare, warm_spare_enabled,
                                allow_foreground)
# Local modules in pica/staging/ that stand in for a stock one (Tk-free).
from pica import staging_manager

# The pre-imported spare process modules are handed to (see WarmSpare in
# pica/spawn_target.py). main() makes it; a launcher built any other way (the
# tests) has none and starts every module in a plain process, as before.
_warm_spare = None
_warm_spare_root = None
# First spare once the launcher has drawn itself; the next one a few seconds
# after each launch, so it does not compete with the module's own start-up.
WARM_SPARE_FIRST_MS = 1200
WARM_SPARE_REFILL_MS = 4000


def _spawn_module(script_path, argv=None, staged=False):
    """Start a module script in its own process and return the Process.

    Uses the warm spare when one is waiting, else a fresh process, which is
    exactly how every launch worked before the spare existed. 'staged' marks
    a script from pica/staging/ ([STAGED] in its window titles).
    """
    spare = _warm_spare
    badge = {'staged': True} if staged else {}
    proc = spare.take(script_path, argv, **badge) if spare is not None else None
    if proc is None:
        args = (script_path, list(argv or []))
        if staged:
            proc = Process(target=run_staged_process, args=args)
        else:
            proc = Process(target=run_script_process, args=args)
        proc.start()
    # The launcher is the foreground process at click time; pass that on so
    # the module's first window opens in front instead of behind it.
    allow_foreground(getattr(proc, "pid", None))
    if spare is not None and _warm_spare_root is not None:
        try:
            _warm_spare_root.after(WARM_SPARE_REFILL_MS, spare.start)
        except tk.TclError:
            pass            # launcher already closing: no new spare
    return proc


def _spawn_by_key(script_key, stock_path, argv=None):
    """_spawn_module for a SCRIPT_PATHS key, honouring a staged override.

    Without an active override (or if it cannot be used) this is a plain
    stock launch. What happened is left on the Process as pica_staged_note
    for _track_process to log.
    """
    path, staged, note = staging_manager.resolve_for_launch(
        script_key, stock_path)
    if staged:
        proc = _spawn_module(path, argv, staged=True)
        note = (f"STAGED OVERRIDE: '{script_key}' is running the local file "
                f"{path}, not the stock module.")
    else:
        proc = _spawn_module(stock_path, argv)
        if note:
            note = f"WARNING: '{script_key}': {note}."
    if note:
        try:
            proc.pica_staged_note = note
        except AttributeError:
            pass
    return proc


def launch_gpib_scanner():
    """The VISA/GPIB scanner utility in its own process (via the spare)."""
    if not UTILS_AVAILABLE or not os.path.exists(GPIB_SCANNER_PATH):
        messagebox.showerror("File Not Found",
                             f"Scanner not found at:\n{GPIB_SCANNER_PATH}")
        return None
    try:
        return _spawn_by_key("GPIB Scanner", GPIB_SCANNER_PATH)
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch GPIB Scanner: {e}")
        return None


def launch_visa_scanner(argv=None):
    """The standalone live-status VISA Instrument Scanner in its own process."""
    if not os.path.exists(VISA_SCANNER_PATH):
        messagebox.showerror("File Not Found",
                             f"VISA Instrument Scanner not found at:\n{VISA_SCANNER_PATH}")
        return None
    try:
        return _spawn_by_key("VISA Instrument Scanner", VISA_SCANNER_PATH, argv=argv)
    except Exception as e:
        messagebox.showerror("Launch Error",
                             f"Failed to launch VISA Instrument Scanner: {e}")
        return None


def launch_plotter_utility():
    """The Plotter utility in its own process (via the spare)."""
    if not UTILS_AVAILABLE or not os.path.exists(PLOTTER_PATH):
        messagebox.showerror("File Not Found",
                             f"Plotter not found at:\n{PLOTTER_PATH}")
        return None
    try:
        return _spawn_by_key("Plotter Utility", PLOTTER_PATH)
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")
        return None


def _is_proc_alive(proc):
    """True if a multiprocessing.Process or subprocess.Popen handle is alive."""
    if proc is None:
        return False
    try:
        if hasattr(proc, 'is_alive'):
            return bool(proc.is_alive())
        if hasattr(proc, 'poll'):
            return proc.poll() is None
    except Exception:
        return False
    return False


def check_relaunch_blockers(launched_processes):
    """Inspect tracked child processes before relaunching PICA.

    Prunes dead processes and returns (alive_procs, measurement_labels,
    utility_labels). Measurement windows (and Legacy Launcher, which can
    spawn untracked measurements) strictly block relaunch so a live
    experiment is never disturbed.
    """
    alive = []
    measurements = []
    utilities = []
    for p in (launched_processes or ()):
        if not _is_proc_alive(p):
            continue
        alive.append(p)
        label = (getattr(p, 'pica_label', None)
                 or getattr(p, 'pica_script_key', None)
                 or "Child process")
        if getattr(p, 'pica_is_utility', False):
            utilities.append(label)
        else:
            measurements.append(label)
    return alive, measurements, utilities


def _parse_launch_mode(argv=None, default_advanced=False):
    """Resolve advanced=True/False from CLI flags (--advanced / --home)."""
    args = sys.argv[1:] if argv is None else argv
    if "--advanced" in args:
        return True
    if "--home" in args:
        return False
    return bool(default_advanced)


def _relaunch_command(advanced=False):
    """Build (argv, cwd) to start a fresh detached PICA Launcher process."""
    if getattr(sys, 'frozen', False):
        cmd = [sys.executable, "--advanced" if advanced else "--home"]
        return cmd, os.path.dirname(os.path.abspath(sys.executable))
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    expr = f"from pica.main_v2 import main; main(advanced={bool(advanced)})"
    return [sys.executable, "-c", expr], repo_root
# What each program measures, which instruments it opens and what it asks
# for -- the text behind the hover card in Advanced Options and the corpus
# the Ctrl+F search ranks. Tk-free, so it is tested on its own.
from pica.module_info import (
    CONTROLLER_TEXT,
    FILTER_CONTROLLERS,
    MODE_TAGS,
    edition_button_text,
    edition_column,
    edition_groups,
    edition_passes,
    measure_kind,
    edition_text,
    grid_columns,
    measurement_rows,
    UTILITY_TOOLS,
    SETTINGS_TOOLS,
    display_name,
    module_info,
    canonical_key,
    build_search_index,
    search_modules,
)

# pyvisa costs ~0.7 s to import and the launcher window does not need it to
# draw, so it is looked up here and imported on first use by _visa().
PYVISA_AVAILABLE = importlib.util.find_spec("pyvisa") is not None
pyvisa = None


def _visa():
    """Return the pyvisa module, importing it the first time it is needed."""
    global pyvisa
    if pyvisa is None:
        import pyvisa as _pyvisa
        pyvisa = _pyvisa
    return pyvisa


def _close_non_singleton_rm(rm):
    """Close only non-PyVISA (test-double) ResourceManagers.

    PyVISA's real ResourceManager() is a process-wide shared singleton; calling
    rm.close() from one worker thread invalidates live VISA handles held by
    other threads in the launcher process.
    """
    if rm is None:
        return
    mod = getattr(type(rm), "__module__", "") or ""
    if mod == "pyvisa" or mod.startswith("pyvisa."):
        return
    try:
        rm.close()
    except Exception:
        pass

# Pillow is only a fallback for the logo, used when a pre-scaled PNG is
# missing: looked up here, imported by _logo_photo only if needed.
PIL_AVAILABLE = importlib.util.find_spec("PIL") is not None


# -----------------------------------------------------------------------------
#  Instrument identification (read-only, startup / reload only)
# -----------------------------------------------------------------------------
# Each entry: friendly name -> substrings that identify it in a *IDN? reply.
#
# Identification is by *IDN? CONTENT, never by GPIB address: an instrument that
# has been re-addressed since the reference table was written is still found,
# and two instruments that swap addresses cannot be confused for one another.
# A pattern is either a substring, or a tuple of substrings that must ALL be
# present. Patterns are matched against the identity head (see _idn_head), not
# the whole reply, so a serial number that happens to contain "2400" or "34"
# cannot masquerade as a model number.
KNOWN_INSTRUMENTS = [
    # Matched on the model, not on the "LSCI" maker token: every Lake Shore
    # controller answers LSCI, and a 340 on the same rack was being lit up
    # as a 350. Each model gets a chip of its own.
    ("Lakeshore 350",   ["MODEL350", "MODEL 350"]),
    ("Lakeshore 340",   ["MODEL340", "MODEL 340"]),
    # A Cryo-con answers either IEEE-488.2 style ("Cryocon,34,204683,3.18A")
    # or as free text ("Cryocon Model 34 Rev 3.18A"), and both spellings of
    # the maker name are in circulation. Matching maker AND model as separate
    # tokens covers every one of those; a single contiguous "CRYOCON MODEL 34"
    # matched none of the comma-separated forms.
    ("Cryocon 34",      [("CRYOCON", "34"), ("CRYO-CON", "34")]),
    ("Keithley 2400",   ["MODEL 2400"]),
    ("Keithley 6221",   ["MODEL 6221"]),
    ("Keithley 2182",   ["MODEL 2182"]),
    ("Keithley 6517B",  ["MODEL 6517"]),
    ("Keysight E4980A", ["E4980"]),
    # RF impedance analyser, 1 MHz - 3 GHz; GPIB 17 on the BDS rack, where
    # WinAlpha found it as "Keysight Technologies,E4991B,<serial>,A.01.03".
    ("Keysight E4991B", ["E4991"]),
    # The Alpha answers "ALPHA Analyzer, Novocontrol Technologies, <fw>" (GPIB
    # 10 on the BDS rack). It is probed like the rest: one *IDN? on a
    # startup or Reload scan, never during a measurement.
    ("Novocontrol Alpha-AN", ["NOVOCONTROL", "ALPHA-AN", "ALPHA ANALYZER"]),
    ("SR830 Lock-in",   ["SR830"]),
    ("Tektronix AFG3022B", ["AFG3022"]),
    # The 197A has no *IDN?: the 1973A/1972A card simply hands back whatever
    # reading is pending, e.g. "OOHM+9.99999E+9" (overflow, ohms) as seen on
    # the 29 Aug 2026 scan at GPIB1::20. The 4-character function prefix is
    # the identity -- any of these substrings means a 197-dialect DMM, and
    # none of them appear in an IEEE-488.2 vendor/model field.
    ("Keithley 197A",   ["DCV+", "ACV+", "DCA+", "ACA+", "OHM+"]),
]
_KNOWN_INSTRUMENT_NAMES = frozenset(name for name, _ in KNOWN_INSTRUMENTS)


def _idn_head(idn):
    """The vendor+model part of a *IDN? reply, upper-cased.

    An IEEE-488.2 reply is <vendor>,<model>,<serial>,<firmware>, so the first
    two fields are the identity and everything after is a serial number that
    must not be pattern-matched -- a serial containing "34" would otherwise
    read as a Model 34. Instruments that answer free text have no commas and
    so no serial field to confuse, and are matched whole.
    """
    parts = idn.upper().split(",")
    return ",".join(parts[:2]) if len(parts) > 2 else idn.upper()


def _idn_short_name(idn):
    """A chip label for an instrument that is not in the reference table.

    An IEEE-488.2 reply is <vendor>,<model>,<serial>,<firmware>, so vendor and
    model make a readable name and the serial is dropped -- two identical
    instruments would otherwise appear as two unrelated strangers. Free-text
    repliers have no fields to take, so the reply itself is trimmed to
    something that fits a chip.
    """
    parts = [f.strip() for f in idn.split(",") if f.strip()]
    name = " ".join(parts[:2]) if len(parts) > 2 else idn.strip()
    name = " ".join(name.split())
    return name[:28] if len(name) > 28 else name


def _idn_matches(head, pattern):
    """True if one KNOWN_INSTRUMENTS pattern matches an identity head."""
    if isinstance(pattern, (tuple, list)):
        return all(part.upper() in head for part in pattern)
    return pattern.upper() in head

# Instruments that must never be auto-probed. Each gets a permanently greyed
# "(protected)" chip on the status strip: the launcher never sends them
# anything, so it never has a state to report. Empty since the Novocontrol
# Alpha-AN joined KNOWN_INSTRUMENTS (Oct 2026).
NEVER_PROBED_INSTRUMENTS = []

# GPIB primary addresses that must be skipped during the scan even if VISA
# lists them. Anything here is never opened and never written to. This is the
# in-source override; PROTECTED_ADDRESS_FILE below is the persistent one.
SKIP_GPIB_ADDRESSES = set()

LOCAL_DATA_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "local_data")

# Persistent, hand-edited list of addresses that must not be probed:
#     {"skip_addresses": [5, 20]}
# Older launchers wrote the Alpha's address here automatically. A lab PC
# that still lists it keeps skipping the Alpha until the entry is removed.
# Synced with VISA_Instrument_Scanner_GUI.py across both paths.
PROTECTED_ADDRESS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "launcher_protected_gpib.json")
LOCAL_PROTECTED_ADDRESS_FILE = os.path.join(
    LOCAL_DATA_DIR, "launcher_protected_gpib.json")

# VISA resource kinds that are safe to probe. ASRL (serial) is deliberately
# excluded: on a Windows rack ASRL1 is as likely to be a UPS, a Bluetooth port
# or a modem as an instrument, and a *IDN? at one of those either blocks for
# the whole timeout or wedges the port. Serial resources are still listed in
# the resource count -- they are just not spoken to.
PROBE_RESOURCE_PREFIXES = ("GPIB", "USB", "TCPIP")

# Short per-resource *IDN? timeout so a non-responding address does not stall
# the whole scan. The Lakeshore temperature read gets a little longer.
IDN_TIMEOUT_MS = 900
TEMP_TIMEOUT_MS = 1500


def _gpib_address_of(resource):
    """Return the integer GPIB primary address of a VISA resource, or None.

    Handles the full form (GPIB0::12::INSTR), the bare form (GPIB0::12) and
    a secondary address (GPIB0::12::7::INSTR, whose primary is still 12).
    """
    m = re.search(r'GPIB\d+::(\d+)(?:::|$)', resource.upper())
    return int(m.group(1)) if m else None


_GPIB_SECONDARY_RE = re.compile(r"^GPIB\d*::\d+::\d+(?:::|$)", re.IGNORECASE)


def _is_secondary_gpib(resource):
    """True for a GPIB secondary-address resource (GPIB1::12::5::INSTR or GPIB1::12::5).

    The Lakeshore 340 and 350 answer on every secondary address of their
    primary one, so each is listed 31 more times; nothing in the lab uses
    secondary addresses. Skipping them is the Instrument Status toggle.
    """
    return bool(_GPIB_SECONDARY_RE.match(str(resource or "").strip()))


def _is_probeable(resource):
    """True if this resource kind may be sent a *IDN?.

    See PROBE_RESOURCE_PREFIXES for why serial is left alone.
    """
    return resource.upper().startswith(PROBE_RESOURCE_PREFIXES)


def _read_protected_file(path):
    """Read one protected-address JSON file. Never raises."""
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception:
        return set()
    addresses = data.get('skip_addresses') if isinstance(data, dict) else None
    if not isinstance(addresses, list):
        return set()
    out = set()
    for item in addresses:
        try:
            addr = int(item)
            if 0 <= addr <= 30:
                out.add(addr)
        except (TypeError, ValueError):
            continue
    return out


def load_protected_addresses(path=None):
    """Read the persistent protected-address list. Never raises.

    When ``path`` is supplied explicitly, only that file is read.
    When ``path`` is None, returns the union of
    ``pica/local_data/launcher_protected_gpib.json`` and
    ``pica/launcher_protected_gpib.json`` so the launcher stays in sync
    with ``VISA_Instrument_Scanner_GUI.py``.
    """
    if path is not None:
        return _read_protected_file(path)
    out = set()
    for candidate in (LOCAL_PROTECTED_ADDRESS_FILE, PROTECTED_ADDRESS_FILE):
        if os.path.exists(candidate):
            out |= _read_protected_file(candidate)
    return out


def save_protected_addresses(addresses, path=None):
    """Persist the protected-address list atomically. Returns True on success.

    When ``path`` is None, writes both
    ``pica/local_data/launcher_protected_gpib.json`` and
    ``pica/launcher_protected_gpib.json`` via temp file + ``os.replace()``
    so entries stay synchronized with ``VISA_Instrument_Scanner_GUI.py``.
    Never raises.
    """
    try:
        items = list(addresses or ())
    except TypeError:
        return False
    cleaned = set()
    for item in items:
        try:
            addr = int(item)
            if 0 <= addr <= 30:
                cleaned.add(addr)
        except (TypeError, ValueError):
            continue
    payload = {
        "_comment": "GPIB primary addresses the PICA launcher must never probe.",
        "skip_addresses": sorted(cleaned),
    }
    targets = ([path] if path is not None
               else [LOCAL_PROTECTED_ADDRESS_FILE, PROTECTED_ADDRESS_FILE])
    ok = True
    for target in targets:
        tmp_path = None
        try:
            parent = os.path.dirname(os.path.abspath(target))
            if path is None and parent:
                os.makedirs(parent, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=".tmp_protected_", suffix=".json", dir=parent)
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        except Exception:
            ok = False
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
    return ok


# -----------------------------------------------------------------------------
#  Pressure gauge (Pfeiffer TPG 361 SingleGauge)
# -----------------------------------------------------------------------------
# The TPG 361 has no GPIB. It reaches the PC over USB (an FTDI virtual COM
# port, so an ASRL resource) or over Ethernet (TCP port 8000, fixed, so a
# TCPIP0::<ip>::8000::SOCKET resource). Neither can be found by the bus
# scan: it does not answer *IDN?, ASRL is the one resource kind PICA refuses
# to probe blind (see PROBE_RESOURCE_PREFIXES, because an unannounced write
# to an unknown COM port is how you wedge a UPS), and a socket resource is
# never enumerated by VISA at all.
#
# So the gauge is OPT-IN. Nothing here runs until somebody names its address
# in Advanced Options (the Gauge Address Setup row on the Vacuum Gauge
# Logging card, or search "pressure"), and from then
# on the scan speaks to that one resource and no other -- and never sends it
# a *IDN?, even if it does show up in list_resources(). Both status strips already carry the PRESSURE
# tile; this is what finally fills it.
PRESSURE_GAUGE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "launcher_pressure_gauge.json")

# UNI reply -> unit name. Read rather than assumed: the tile must never label
# a Torr reading "mbar".
GAUGE_UNITS = {0: "mbar", 1: "Torr", 2: "Pa", 3: "micron", 4: "hPa", 5: "Volt"}

# PR1 status codes. Only 0 is a number worth showing; the rest are states the
# tile reports in words instead of printing a meaningless pressure.
GAUGE_STATUS = {
    0: "Measurement data okay",
    1: "Underrange",
    2: "Overrange",
    3: "Sensor error",
    4: "Sensor off",
    5: "No sensor",
    6: "Identification error",
}

GAUGE_ACK = '\x06'
GAUGE_NAK = '\x15'
GAUGE_ENQ = b'\x05'
GAUGE_TIMEOUT_MS = 1500
GAUGE_TCP_PORT = 8000            # fixed on the TPG 36x Ethernet interface
PFEIFFER_OUI = "00-A0-41"        # first three octets of every Pfeiffer MAC
# Verified lab TPG 361 defaults (TPG361,PTG28040,44877780 over FTDI FT232R
# USB-serial VID 0403 / PID 6001, serial AR0JZGTT): USB on COM3 @ 9600 8-N-1.
# Pre-filled in the setup dialog only. It is NOT read until somebody presses
# Save: the gauge stays opt-in, because COM3 on another PC may be anything at
# all. Most of the time the pressure gauge is NOT hooked up to the system --
# that is completely normal and optional; its absence must never raise an error
# or disturb any measurement.
GAUGE_DEFAULT_PORT = "COM3"
GAUGE_DEFAULT_BAUD = 9600
GAUGE_DEFAULT_LINK = "usb"

# Disjoint worker-thread I/O locks so launcher bus scans, deferred optional
# T/P reads, continuous logging ticks, and gauge test reads never overlap on
# the GPIB bus or the TPG 361 serial/TCP port. Never acquired on the Tk thread,
# and never nested inside each other (zero deadlock risk).
_GPIB_IO_LOCK = threading.Lock()
_GAUGE_IO_LOCK = threading.Lock()

# Error fragments that indicate a busy/in-use port vs an unplugged/absent gauge.
_GAUGE_BUSY_HINTS = (
    "vi_error_rsrc_busy",
    "permissionerror",
    "access is denied",
)
_GAUGE_UNREACHABLE_HINTS = (
    "vi_error_rsrc_nfound",
    "vi_error_tmo",
    "vi_error_conn_lost",
    "vi_error_ncic",
    "vi_error_intf_num_nconfig",
    "could not open port",
    "cannot find the file",
    "no such file",
    "filenotfounderror",
    "serialexception",
    "timed out",
    "timeout",
    "connection refused",
    "host unreachable",
    "network is unreachable",
    "no ack",
    "pyvisa not installed",
)


def _is_gauge_busy_error(err_text):
    """True when err_text indicates the gauge port is currently held by another program."""
    low = (err_text or "").lower()
    return any(hint in low for hint in _GAUGE_BUSY_HINTS)


def _is_gauge_unreachable_error(err_text):
    """True when err_text indicates an absent/unplugged optional gauge."""
    low = (err_text or "").lower()
    return any(hint in low for hint in _GAUGE_UNREACHABLE_HINTS)


def is_valid_gauge_resource(resource):
    """Only ASRL serial ports and TCPIP SOCKET endpoints are valid TPG 361
    resources -- never GPIB or arbitrary USB instruments."""
    up = (resource or "").strip().upper()
    if up.startswith("ASRL") and up.endswith("::INSTR"):
        return True
    if up.startswith("TCPIP") and up.endswith("::SOCKET"):
        return True
    return False


def normalise_gauge_resource(text):
    """Whatever was typed -> a VISA resource string.

        COM5 / com5 / 5 / ASRL5 / ASRL5::INSTR  -> ASRL5::INSTR
        192.168.1.50 / 192.168.1.50:8000        -> TCPIP0::192.168.1.50::8000::SOCKET
        any other full VISA string              -> unchanged
        ""                                      -> ""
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
        port = int(m.group(2)) if m.group(2) else GAUGE_TCP_PORT
        return f"TCPIP0::{m.group(1)}::{port}::SOCKET"
    return t


def is_network_gauge(resource):
    """True for an Ethernet (TCPIP) gauge resource, False for a COM port."""
    return (resource or "").strip().upper().startswith("TCPIP")


def pfeiffer_hosts_from_arp(arp_text):
    """IPv4 addresses in an `arp -a` listing whose MAC carries the Pfeiffer
    OUI -- the one way a LAN device gives itself away without being spoken
    to. Handles both 00-a0-41-.. and 00:a0:41:.. forms."""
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


def load_pressure_gauge(path=None):
    """Read the configured gauge, or None if there is not one. Never raises.

    A missing or corrupt file simply means "no gauge" -- the tile says so and
    the scan skips the whole business.
    """
    path = path or PRESSURE_GAUGE_FILE
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    resource = data.get('resource')
    if not isinstance(resource, str) or not resource.strip():
        return None
    norm = normalise_gauge_resource(resource)
    if not is_valid_gauge_resource(norm):
        return None
    try:
        baud = int(data.get('baud', GAUGE_DEFAULT_BAUD))
    except (TypeError, ValueError):
        baud = GAUGE_DEFAULT_BAUD
    return {'resource': norm, 'baud': baud}


def save_pressure_gauge(resource, baud=9600, path=None):
    """Persist (or, with resource None, forget) the gauge. Returns True on
    success. Never raises: an installed copy may sit in a read-only folder,
    and losing the setting is not a reason to fail."""
    path = path or PRESSURE_GAUGE_FILE
    resource = normalise_gauge_resource(resource)
    if resource and not is_valid_gauge_resource(resource):
        return False
    try:
        if not resource:
            if os.path.exists(path):
                os.remove(path)
            return True
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({
                "_comment": "Address of the Pfeiffer TPG 361 pressure gauge: "
                            "ASRLn::INSTR for its USB (FTDI) COM port, or "
                            "TCPIP0::<ip>::8000::SOCKET for Ethernet. This "
                            "is the ONLY serial/socket resource the PICA "
                            "launcher ever speaks to, and it is never sent "
                            "a *IDN?. Delete this file to switch the "
                            "pressure tile off again.",
                "resource": resource,
                "baud": int(baud),
            }, fh, indent=2)
        return True
    except Exception:
        return False


def gauge_port_choices(resources):
    """Annotate ASRL resources with the port's friendly name where possible.

    "ASRL3::INSTR" tells somebody who already knows which COM the gauge is
    on. "ASRL3::INSTR — USB Serial Port (COM3)" tells everybody else, which
    is the whole difficulty with a serial instrument: nothing identifies
    itself until you speak to it, and speaking to the wrong one is exactly
    what PICA refuses to do.

    pyserial is an optional import -- it ships with pyvisa-py but is not a
    declared PICA dependency, so its absence costs the labels and nothing
    else.
    """
    try:
        from serial.tools import list_ports
        ports = {p.device.upper(): p for p in list_ports.comports()}
    except Exception:
        return list(resources)

    out = []
    for res in resources:
        m = re.search(r'ASRL(?:COM)?(\d+)', res.upper())
        p = ports.get(f"COM{m.group(1)}") if m else None
        if p is None:
            out.append(res)
            continue
        # The TPG 36x USB socket IS an FTDI FT232R (VID 0403), so an FTDI
        # port is flagged as the likely gauge -- same rule as the module.
        blob = f"{p.description} {getattr(p, 'manufacturer', '') or ''} " \
               f"{getattr(p, 'hwid', '') or ''}".upper()
        ftdi = "FTDI" in blob or "VID:PID=0403" in blob
        out.append(f"{res} — {p.description}"
                   + ("  [FTDI: likely the TPG]" if ftdi else ""))
    return out


def gauge_resource_from_choice(text):
    """The bare VISA resource from a (possibly annotated) dropdown choice."""
    return (text or "").split("—")[0].split(" -- ")[0].strip()


def _gauge_query(inst, mnemonic):
    """One Pfeiffer mnemonic / ACK / ENQ / data exchange.

    The TPG 26x/36x protocol is three steps and the ENQ carries NO
    terminator -- write() would append CRLF and the controller would sit
    there waiting instead of answering.
    """
    inst.write(mnemonic)
    acknowledged = False
    for _ in range(3):
        reply = inst.read()
        if GAUGE_ACK in reply:
            acknowledged = True
            break
        if GAUGE_NAK in reply:
            raise IOError(f"gauge rejected '{mnemonic}'")
    if not acknowledged:
        raise IOError(f"no ACK for '{mnemonic}'")
    inst.write_raw(GAUGE_ENQ)
    return inst.read().strip()


def read_pressure_gauge(rm, gauge):
    """Read one pressure from the configured gauge.

    Returns a dict with 'pressure', 'units', 'source', 'error',
    'not_connected' and 'busy'; any of the first three may be None.
    Read-only: UNI and PR1 are both queries, so a scan can never disturb a
    gauge that is guarding somebody's pump-down. Serialized by _GAUGE_IO_LOCK
    so Test, Save, deferred refresh and continuous logging never contend for
    the same COM port or TCP socket.
    """
    out = {'pressure': None, 'units': None, 'source': None, 'error': None,
           'not_connected': False, 'busy': False}
    if not gauge or not is_valid_gauge_resource(gauge.get('resource')):
        out['error'] = "invalid gauge resource (expected COM/ASRL or TCP SOCKET)"
        return out
    inst = None
    with _GAUGE_IO_LOCK:
        try:
            inst = rm.open_resource(gauge['resource'])
            inst.timeout = GAUGE_TIMEOUT_MS
            if not is_network_gauge(gauge['resource']):
                try:
                    inst.baud_rate = gauge['baud']
                    inst.data_bits = 8
                    inst.parity = _visa().constants.Parity.none
                    inst.stop_bits = _visa().constants.StopBits.one
                except Exception:
                    pass                  # backend without full serial control
            inst.write_termination = '\r\n'
            inst.read_termination = '\r\n'

            try:
                unit_code = int(_gauge_query(inst, 'UNI'))
            except Exception:
                unit_code = 0             # label falls back to mbar, reading stands
            out['units'] = GAUGE_UNITS.get(unit_code, f"unit-{unit_code}")

            status_str, value_str = (_gauge_query(inst, 'PR1').split(',') + [''])[:2]
            status = int(status_str)
            if status == 0:
                out['pressure'] = float(value_str)
                out['source'] = f"Pfeiffer TPG 361 · {gauge['resource']}"
            else:
                # An underrange at the end of a pump-down is normal, not a fault,
                # so the state is reported in words rather than as an error.
                out['error'] = GAUGE_STATUS.get(status, f"status {status}")
        except Exception as e:
            err_text = str(e) or e.__class__.__name__
            out['error'] = err_text
            if _is_gauge_busy_error(err_text):
                out['busy'] = True
            else:
                out['not_connected'] = (inst is None) or _is_gauge_unreachable_error(err_text)
        finally:
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
    return out


# -----------------------------------------------------------------------------
#  Continuous logging (long-press on Reload)
# -----------------------------------------------------------------------------
# Opt-in and off by default: a long press on any status strip's Reload button
# opens a small window that reads the temperature and the pressure every N
# seconds and appends them to a CSV file. It is NOT a repeated bus scan --
# each tick reads only the temperature controller the last scan found
# (KRDG? A / INPUT? A, the same queries the scan uses) and the configured
# gauge (UNI / PR1). All of them are read-only queries.
#
# While a measurement launched from this window is running, the GPIB
# temperature read is skipped (the row says why) so the launcher never
# competes with the measurement for the bus. The gauge is on its own serial
# port or socket and is still read; if the pressure-log module holds that
# port, the row records the error and the next tick tries again.
TP_LOG_DEFAULT_INTERVAL_S = 60
TP_LOG_MIN_INTERVAL_S = 2
TP_LOG_COLUMNS = ["Timestamp", "Elapsed_s", "Temperature", "T_Units",
                  "T_Source", "Pressure", "P_Units", "P_Status"]


def _ascii(text):
    """Data-file text that survives a cp1252 lab PC: '·' -> '-', the rest
    of anything non-ASCII -> '?'."""
    return (str(text).replace("·", "-").replace("—", "-")
            .encode("ascii", "replace").decode("ascii"))


def read_temperature_snapshot(rm, detected, should_abort=None,
                              abort_reason="skipped: a measurement is running"):
    """One temperature from whichever controller the last scan found.

    Same priority and the same read-only queries as scan_instruments: a
    Lakeshore 350, then a 340, then the Cryocon 34. If the first detected
    controller fails or has a faulted reading, falls through cleanly to the
    next detected controller instead of giving up early. If should_abort()
    becomes True after acquiring _GPIB_IO_LOCK or before opening a controller,
    aborts immediately without touching GPIB. Returns
    (temperature, units, source, error); temperature is None on failure or
    when no controller was found.
    """
    detected = detected or {}
    errors = []
    with _GPIB_IO_LOCK:
        for name in ("Lakeshore 350", "Lakeshore 340"):
            res = detected.get(name)
            if not res:
                continue
            if should_abort is not None and should_abort():
                return None, None, None, abort_reason
            inst = None
            try:
                inst = rm.open_resource(res)
                inst.timeout = TEMP_TIMEOUT_MS
                temp = float(inst.query("KRDG? A").strip("\x00 \r\n\t"))
                if not (math.isfinite(temp) and 0.0 < temp < 1e9):
                    raise ValueError(f"invalid Kelvin reading {temp!r}")
                return (temp, 'K', f"{name} · Input A", None)
            except Exception as e:
                errors.append(f"{name}: {str(e) or e.__class__.__name__}")
            finally:
                if inst is not None:
                    try:
                        inst.close()
                    except Exception:
                        pass
        res = detected.get("Cryocon 34")
        if res:
            if should_abort is not None and should_abort():
                return None, None, None, abort_reason
            inst = None
            try:
                inst = rm.open_resource(res)
                inst.timeout = TEMP_TIMEOUT_MS
                temp = float(inst.query("INPUT? A").strip())
                if not math.isfinite(temp):
                    raise ValueError(f"non-finite temperature reading {temp!r}")
                units = inst.query("INPUT A:UNITS?").strip().upper()[:1] or 'K'
                return temp, units, "Cryocon 34 · Input A", None
            except Exception as e:
                errors.append(f"Cryocon 34: {str(e) or e.__class__.__name__}")
            finally:
                if inst is not None:
                    try:
                        inst.close()
                    except Exception:
                        pass
    if errors:
        return None, None, None, "; ".join(errors)
    return None, None, None, "no temperature controller found by the last scan"


def _read_temperature_controllers_locked(rm, detected, should_abort=None):
    """Internal body for read_temperature_controllers (caller holds _GPIB_IO_LOCK)."""
    detected = detected or {}
    temperatures = {}
    errors = {}
    aborted = False

    for name in ("Lakeshore 350", "Lakeshore 340"):
        res = detected.get(name)
        if not res:
            continue
        if should_abort is not None and should_abort():
            aborted = True
            break
        inst = None
        try:
            inst = rm.open_resource(res)
            inst.timeout = TEMP_TIMEOUT_MS
            raw = inst.query("KRDG? A").strip("\x00 \r\n\t")
            t_val = float(raw)
            if not (math.isfinite(t_val) and 0.0 < t_val < 1e9):
                raise ValueError(f"invalid Kelvin reading {t_val!r}")
            try:
                rdgst = str(inst.query("RDGST? A")).strip("\x00 \r\n\t")
                if rdgst and int(rdgst) != 0:
                    raise ValueError(f"sensor status RDGST? A = {rdgst}")
            except ValueError:
                raise
            except Exception:
                pass
            temperatures[name] = {
                'value': t_val, 'units': 'K', 'source': f"{name} · Input A"}
        except Exception as e:
            errors[name] = str(e) or e.__class__.__name__
        finally:
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass

    cryo_res = detected.get("Cryocon 34")
    if cryo_res and not temperatures and not aborted:
        if should_abort is not None and should_abort():
            aborted = True
        else:
            inst = None
            try:
                inst = rm.open_resource(cryo_res)
                inst.timeout = TEMP_TIMEOUT_MS
                temp = float(inst.query("INPUT? A").strip())
                if not math.isfinite(temp):
                    raise ValueError(f"non-finite Cryocon reading {temp!r}")
                units = inst.query("INPUT A:UNITS?").strip().upper()[:1] or 'K'
                temperatures["Cryocon 34"] = {
                    'value': temp, 'units': units, 'source': "Cryocon 34 · Input A"}
            except Exception as e:
                errors["Cryocon 34"] = str(e) or e.__class__.__name__
            finally:
                if inst is not None:
                    try:
                        inst.close()
                    except Exception:
                        pass

    primary_name = next(
        (n for n in ("Lakeshore 350", "Lakeshore 340", "Cryocon 34")
         if n in temperatures),
        None)
    if primary_name is not None:
        primary = temperatures[primary_name]
        source = primary['source']
        if "Lakeshore 350" in temperatures and "Lakeshore 340" in temperatures:
            l340 = temperatures["Lakeshore 340"]
            source = f"Lakeshore 350 · L340 {l340['value']:.1f} {l340['units']}"
        return {
            'temperature': primary['value'],
            'temp_units': primary['units'],
            'temp_source': source,
            'temp_note': None,
            'temperatures': temperatures,
            'temp_errors': errors,
        }

    if aborted:
        note = "paused: measurement running"
    elif not errors:
        note = "no Lakeshore / Cryocon reading (optional)"
    else:
        note = "temp controller unreachable (optional)"
    return {
        'temperature': None,
        'temp_units': 'K',
        'temp_source': None,
        'temp_note': note,
        'temperatures': temperatures,
        'temp_errors': errors,
    }


def read_temperature_controllers(rm, detected, should_abort=None):
    """Read-only snapshot across ALL detected temperature controllers.

    Queries both Lake Shore controllers (350 and 340) when present on the
    CCR rack, and falls back to Cryocon 34 if present. Everything here is
    strictly optional and read-only (KRDG? A / RDGST? A / INPUT? A /
    INPUT A:UNITS?): missing or faulted controllers never raise and never
    alter any instrument setting. Serialized by _GPIB_IO_LOCK so it can
    never overlap with a bus scan or continuous-logging GPIB query.
    """
    with _GPIB_IO_LOCK:
        return _read_temperature_controllers_locked(
            rm, detected, should_abort=should_abort)


def read_optional_tp_snapshot(detected, gauge, read_temperature=True,
                              read_pressure=True,
                              temp_skip_reason="paused: measurement running",
                              pressure_skip_reason="paused: pressure logger running",
                              should_abort_temp=None,
                              should_abort_pressure=None):
    """One-shot, read-only optional T & P snapshot run AFTER the bus scan.

    Runs in a worker thread -- touches no Tk object and never raises.
    Both temperature controllers (Lakeshore 350 & 340, plus Cryocon 34) and
    the opt-in Pfeiffer TPG 361 pressure gauge are strictly optional
    convenience readings: if none are attached or responding, the launcher
    keeps working normally with no error dialog and without disturbing any
    measurement.
    """
    snap = {
        'time': datetime.now(),
        'temperature': None,
        'temp_units': 'K',
        'temp_source': None,
        'temp_note': None,
        'temperatures': {},
        'temp_errors': {},
        'pressure': None,
        'pressure_units': None,
        'pressure_source': None,
        'pressure_error': None,
        'pressure_not_connected': False,
        'pressure_busy': False,
        'pressure_configured': bool(gauge),
    }
    if not PYVISA_AVAILABLE:
        snap['temp_note'] = "PyVISA not installed"
        snap['pressure_error'] = "PyVISA not installed" if gauge else None
        snap['pressure_not_connected'] = bool(gauge)
        return snap

    rm = None
    try:
        rm = _visa().ResourceManager()
        if read_temperature:
            t_res = read_temperature_controllers(
                rm, detected, should_abort=should_abort_temp)
            snap.update(t_res)
        else:
            snap['temp_note'] = temp_skip_reason

        if not read_pressure or (should_abort_pressure is not None
                                 and should_abort_pressure()):
            snap['pressure_error'] = pressure_skip_reason
        elif gauge:
            reading = read_pressure_gauge(rm, gauge)
            snap['pressure'] = reading['pressure']
            snap['pressure_units'] = reading['units']
            snap['pressure_source'] = reading['source']
            snap['pressure_error'] = reading['error']
            snap['pressure_not_connected'] = bool(reading.get('not_connected'))
            snap['pressure_busy'] = bool(reading.get('busy'))
    except Exception as e:
        err_txt = str(e) or e.__class__.__name__
        snap['temp_note'] = snap['temp_note'] or f"optional T read skipped ({err_txt})"
        if gauge:
            snap['pressure_error'] = snap['pressure_error'] or err_txt
            if _is_gauge_busy_error(err_txt):
                snap['pressure_busy'] = True
            else:
                snap['pressure_not_connected'] = True
    finally:
        _close_non_singleton_rm(rm)
    return snap


def read_logging_snapshot(detected, gauge, read_temperature=True,
                          temp_skip_reason="skipped",
                          read_pressure=True,
                          pressure_skip_reason="skipped: pressure logger is running",
                          should_abort_temp=None,
                          should_abort_pressure=None):
    """Temperature + pressure for one logging tick. Runs in a worker thread;
    touches no Tk object and never raises."""
    snap = {'time': datetime.now(), 'temperature': None, 'temp_units': None,
            'temp_source': None, 'temp_note': None, 'pressure': None,
            'pressure_units': None, 'pressure_source': None,
            'pressure_error': None, 'pressure_not_connected': False,
            'pressure_busy': False, 'pressure_configured': bool(gauge)}
    if not PYVISA_AVAILABLE:
        snap['temp_note'] = snap['pressure_error'] = "PyVISA not installed"
        snap['pressure_not_connected'] = bool(gauge)
        return snap
    rm = None
    try:
        rm = _visa().ResourceManager()
        if read_temperature:
            (snap['temperature'], snap['temp_units'], snap['temp_source'],
             snap['temp_note']) = read_temperature_snapshot(
                rm, detected, should_abort=should_abort_temp,
                abort_reason=temp_skip_reason)
        else:
            snap['temp_note'] = temp_skip_reason
        if not read_pressure or (should_abort_pressure is not None
                                 and should_abort_pressure()):
            snap['pressure_error'] = pressure_skip_reason
        elif gauge:
            reading = read_pressure_gauge(rm, gauge)
            snap['pressure'] = reading['pressure']
            snap['pressure_units'] = reading['units']
            snap['pressure_source'] = reading['source']
            snap['pressure_error'] = reading['error']
            snap['pressure_not_connected'] = bool(reading.get('not_connected'))
            snap['pressure_busy'] = bool(reading.get('busy'))
        else:
            snap['pressure_error'] = "no gauge configured"
    except Exception as e:
        err_txt = str(e) or e.__class__.__name__
        snap['temp_note'] = snap['temp_note'] or f"VISA backend error: {err_txt}"
        snap['pressure_error'] = snap['pressure_error'] or f"VISA backend error: {err_txt}"
        if gauge:
            if _is_gauge_busy_error(err_txt):
                snap['pressure_busy'] = True
            else:
                snap['pressure_not_connected'] = True
    # Do NOT close rm: PyVISA's ResourceManager() is a shared process-wide
    # singleton; closing it from the logging worker invalidates live sessions
    # opened concurrently by scan_instruments() or the gauge dialog.
    return snap


def tp_log_row(snap, started):
    """One CSV row (list of str) for a logging snapshot."""
    t = snap['temperature']
    p = snap['pressure']
    return [
        snap['time'].strftime("%Y-%m-%d %H:%M:%S"),
        f"{(snap['time'] - started).total_seconds():.1f}",
        f"{t:.4f}" if t is not None else "NaN",
        snap['temp_units'] or "",
        _ascii(snap['temp_source'] or snap['temp_note'] or ""),
        f"{p:.4E}" if p is not None else "NaN",
        snap['pressure_units'] or "",
        "OK" if p is not None else _ascii(snap['pressure_error'] or ""),
    ]


def start_tp_log_file(path, interval_s, gauge, started):
    """Create the CSV with its ASCII header. Returns True on success."""
    import csv
    try:
        with open(path, 'w', newline='', encoding='utf-8') as fh:
            w = csv.writer(fh)
            w.writerow([f"# PICA launcher continuous log - started "
                        f"{started.strftime('%Y-%m-%d %H:%M:%S')}"])
            w.writerow([f"# Interval: {interval_s:g} s"])
            w.writerow([f"# Pressure gauge: "
                        f"{_ascii(gauge['resource']) if gauge else 'none configured'}"])
            w.writerow(TP_LOG_COLUMNS)
            fh.flush()
            os.fsync(fh.fileno())
        return True
    except Exception:
        return False


def append_tp_log_row(path, row):
    """Append one row and force it to disk. Returns None or the error text."""
    import csv
    try:
        with open(path, 'a', newline='', encoding='utf-8') as fh:
            csv.writer(fh).writerow(row)
            fh.flush()
            os.fsync(fh.fileno())
        return None
    except Exception as e:
        return str(e) or e.__class__.__name__


def scan_row(resource, name, reply):
    """One line of the Instrument Status scan table."""
    return f"{resource:<28}{name:<36}{reply}\n"


def scan_instruments(skip_addresses=None, gauge=None, progress=None,
                     skip_secondary=False, read_sensors=True):
    """Perform a one-shot, read-only VISA scan.

    Runs in a worker thread -- must not touch any Tk object. Returns a plain
    dict the GUI can apply on the main thread.

    Every resource that is not protected and not excluded by kind IS probed,
    whether or not it is in KNOWN_INSTRUMENTS: a reply matching nothing in the
    table comes back under 'unknown' and is shown as a new instrument rather
    than discarded.

    With skip_secondary, GPIB secondary-address resources (GPIB1::12::5::INSTR)
    are dropped before anything is probed; how many is in 'secondary_skipped'.

    With read_sensors=False, the scan completes immediately after identifying
    all VISA addresses (without rushing or delaying the Instrument Status
    window for optional temperature/pressure queries); the launcher then runs
    a single deferred background read of the optional temperature controllers
    and pressure gauge once the status scan has finished.

    Never probes an address listed in SKIP_GPIB_ADDRESSES, in the persistent
    protected-address file, or in the caller-supplied 'skip_addresses'.

    'progress', if given, is called as progress(line, chip, done, total):
    once with line None and done 0 as soon as the bus is listed, then once per
    resource the moment it is finished, with its scan_row() line and the name
    of the instrument it turned out to be (None when nothing was identified).
    That is what lets the table fill and the dots light while the rest of the
    bus is still being asked. It adds nothing to the bus traffic and an
    exception from it is ignored. Called from this (worker) thread.
    """
    started = time.perf_counter()
    done = [0]

    def report(res, name, reply, chip=None):
        if progress is None:
            return
        if res is not None:
            done[0] += 1
        try:
            progress(scan_row(res, name, reply) if res is not None else None,
                     chip, done[0], len(result['resources']))
        except Exception:
            pass

    protected = set(SKIP_GPIB_ADDRESSES)
    protected |= load_protected_addresses()
    protected |= set(skip_addresses or ())

    result = {
        'available': PYVISA_AVAILABLE,
        'error': None,
        'resources': [],
        'skipped': [],
        'secondary_skipped': 0,
        'detected': {name: None for name, _ in KNOWN_INSTRUMENTS},
        # Every *IDN? reply this scan collected, resource -> reply (None when
        # the address was opened but stayed silent). Nothing extra is sent to
        # get it: the identification pass already has these in hand, and the
        # Instrument Status window shows them rather than re-probing the bus.
        'idns': {},
        # Why each skipped resource was passed over, resource -> reason. The
        # Instrument Status table prints it rather than a bare "not probed",
        # which would read as a failure when every one of them is deliberate.
        'skip_reason': {},
        # Instruments that answered but match nothing in KNOWN_INSTRUMENTS,
        # display name -> resource. They are shown as chips of their own
        # rather than being dropped: an unrecognised reply means the rack has
        # something the reference table has not been told about yet, which is
        # exactly the thing worth seeing.
        'unknown': {},
        # How long each probed resource took, resource -> seconds, and the
        # whole scan. A silent address costs the full IDN_TIMEOUT_MS, which is
        # where a slow scan nearly always goes.
        'probe_s': {},
        'elapsed_s': None,
        'temperature': None,
        'temp_units': 'K',
        'temp_source': None,
        'temp_note': None,
        'temperatures': {},
        # Pressure comes from the opt-in serial/LAN gauge, not the bus scan.
        'pressure': None,
        'pressure_units': None,
        'pressure_source': None,
        'pressure_error': None,
        'pressure_not_connected': False,
        'pressure_busy': False,
        'pressure_configured': False,
        'sensors_pending': not read_sensors,
        'temp_at': None,
        'pressure_at': None,
        'timestamp': datetime.now().strftime("%H:%M:%S"),
    }
    if not PYVISA_AVAILABLE:
        result['error'] = "PyVISA not installed"
        return result

    gauge = load_pressure_gauge() if gauge is None else gauge
    result['pressure_configured'] = bool(gauge)

    rm = None
    try:
        with _GPIB_IO_LOCK:
            try:
                rm = _visa().ResourceManager()
                resources = list(rm.list_resources())
            except Exception as e:
                result['error'] = f"VISA backend error: {e}"
                return result
            if skip_secondary:
                kept = [res for res in resources if not _is_secondary_gpib(res)]
                result['secondary_skipped'] = len(resources) - len(kept)
                resources = kept

            result['resources'] = resources
            report(None, None, None)

            for res in resources:
                addr = _gpib_address_of(res)
                if addr is not None and addr in protected:
                    result['skipped'].append(res)   # protected: never opened
                    result['skip_reason'][res] = "protected — never probed"
                    report(res, "—", result['skip_reason'][res])
                    continue
                if gauge and res.strip().upper() == gauge['resource'].upper():
                    # The gauge speaks Pfeiffer mnemonics, not SCPI. It is read
                    # below with its own protocol and must never see a *IDN?,
                    # even if VISA has it registered as a TCPIP/USB resource.
                    result['skipped'].append(res)
                    result['skip_reason'][res] = "pressure gauge — read by its own protocol"
                    report(res, "—", result['skip_reason'][res])
                    continue
                if not _is_probeable(res):
                    result['skipped'].append(res)   # serial: see the gauge policy
                    result['skip_reason'][res] = (
                        "serial port — only the configured pressure gauge is read")
                    report(res, "—", result['skip_reason'][res])
                    continue

                idn = None
                inst = None
                t0 = time.perf_counter()
                try:
                    inst = rm.open_resource(res)
                    inst.timeout = IDN_TIMEOUT_MS
                    if addr == 10:
                        try:
                            inst.read_termination = ""
                            inst.write_termination = ""
                            inst.send_end = True
                        except Exception:
                            pass
                    idn = inst.query("*IDN?").strip("\x00 \r\n\t")
                    if "6517" in re.sub(r"(.)\1+", r"\1", idn) and "MODEL 6517" not in idn:
                        # A 6517B with doubled characters (lab, 29 Dec 2026): a line feed cures it.
                        inst.read_termination = inst.write_termination = "\n"
                        idn = inst.query("*IDN?").strip()
                except Exception:
                    idn = None
                finally:
                    # 'inst' stays None when open_resource itself failed, so this
                    # can never close a stale handle from an earlier iteration.
                    if inst is not None:
                        try:
                            inst.close()
                        except Exception:
                            pass

                result['idns'][res] = idn
                result['probe_s'][res] = time.perf_counter() - t0
                if not idn:
                    report(res, "—", "no reply")
                    continue

                head = _idn_head(idn)
                matched = None
                for name, subs in KNOWN_INSTRUMENTS:
                    if any(_idn_matches(head, s) for s in subs):
                        matched = name
                        result['detected'][name] = res
                chip = matched
                if not matched:
                    chip = _idn_short_name(idn)
                    result['unknown'][chip] = res
                    matched = f"{chip} (new)"
                report(res, matched, idn, chip=chip)

            if read_sensors:
                # Optional read-only temperature snapshot across both Lakeshore
                # controllers (350 & 340) and Cryocon 34 if present.
                t_res = _read_temperature_controllers_locked(rm, result['detected'])
                result['temperature'] = t_res['temperature']
                result['temp_units'] = t_res['temp_units']
                result['temp_source'] = t_res['temp_source']
                result['temp_note'] = t_res['temp_note']
                result['temperatures'] = t_res['temperatures']
                result['temp_at'] = datetime.now().strftime("%H:%M:%S")

        # _GPIB_IO_LOCK is released BEFORE reading the pressure gauge so the
        # two locks are strictly disjoint (never nested).
        if read_sensors and gauge:
            reading = read_pressure_gauge(rm, gauge)
            result['pressure'] = reading['pressure']
            result['pressure_units'] = reading['units']
            result['pressure_source'] = reading['source']
            result['pressure_error'] = reading['error']
            result['pressure_not_connected'] = bool(reading.get('not_connected'))
            result['pressure_busy'] = bool(reading.get('busy'))
            result['pressure_at'] = datetime.now().strftime("%H:%M:%S")
    finally:
        _close_non_singleton_rm(rm)

    result['elapsed_s'] = time.perf_counter() - started
    return result


# -----------------------------------------------------------------------------
#  Diagnostic tools
# -----------------------------------------------------------------------------
# Programs that interrogate an instrument and write a log, rather than
# measuring a sample. They live in their own place - Tools > Diagnostic
# Tools, and a "Diagnostic Tools" suite in Advanced Options - because
# they are not a step in any measurement: you open one when something
# does not add up and you want to know what the instrument really does.
#
# The rule for anything listed here: it must be READ-ONLY. A diagnostic
# that can change the instrument is a diagnostic nobody dares run while
# an experiment is going, which is exactly when it is needed.
#
# Why the first one exists: the Cryo-con SCPI set is shared across the
# 24C / 32 / 32B / 34 / 62 family, PICA's Cryo-con modules were written
# against the Model 32/32B manual, and the Model 34's own manual does not
# document all of it. A Cryo-con refuses a command it does not know by
# not answering at all - no error string, nothing in the error queue - so
# a wrong mnemonic surfaces as a VISA timeout indistinguishable from a
# dead bus, and can live in a measurement module for months. (One did:
# LOOP <n>:OUTPWR?, found 17 Sep 2026 - whose real fault turned out on
# 25 Sep to be the LOOP <n>: prefix, not the OUTPWR? mnemonic.) The
# only cure is to ask the
# instrument, which is what the diagnostics program does.
#
# The second one answers the layer below: before an instrument can be
# wrong, the Python running PICA has to be the one you think it is. It
# reports the interpreter version and whether it is 32- or 64-bit (which
# decides which NI-488.2 install VISA can load at all), checks every
# dependency against the minimum the project pins, and says whether an
# installed pica_suite is shadowing this working tree. It touches no
# instrument.
#
# The third and fourth go down the remaining two layers. "System and
# Drivers" asks what this computer has installed for talking to
# instruments -- NI-488.2, NI-VISA, the Keysight IO libraries -- and
# reads each driver DLL's bit-ness straight out of its PE header, which
# is the one thing that explains a VISA that will not load. "Communication
# Interfaces" asks what is physically there: GPIB cards and USB-GPIB
# adapters, serial and USB-serial ports, USB controller generations,
# network interfaces, and the VISA addresses they add up to. It stops
# short of identification on purpose -- no *IDN? and no serial port is
# ever opened, because opening one asserts DTR and can reset whatever is
# on the other end. Identification stays with the Instrument Status
# window and the Full VISA / GPIB Scanner.
#
# "Connected Devices and Drivers" is for the device that does not show up
# anywhere. Per device it says whether Windows sees it right now, whether it
# has a driver, the Device Manager error code if not, and the COM port it
# made; it lists installed third-party driver packages and the LAN
# neighbours already in the ARP cache, and a second run says what was
# plugged in or out in between. Windows' query calls only: nothing is
# opened, sent, rescanned or installed.
#
# Each entry: (menu label, SCRIPT_PATHS key).
DIAGNOSTIC_TOOLS = [
    ("Full System Diagnostics (guided, all checks)…",
     "Full System Diagnostics"),
    ("VISA Instrument Scanner (Live Status)", "VISA Instrument Scanner"),
    ("Cryocon 34 Diagnostics (read-only survey)…", "Cryocon Diagnostics"),
    ("Python Environment Check (packages, 32/64-bit)…",
     "Python Environment Diagnostics"),
    ("System and Drivers (NI-488.2, VISA, DLLs)…",
     "System and Driver Diagnostics"),
    ("Communication Interfaces (GPIB, USB, serial, LAN)…",
     "Communication Interface Diagnostics"),
    ("Connected Devices and Drivers (USB, COM, LAN, error codes)…",
     "Connected Device Diagnostics"),
    ("Novocontrol Alpha-AN Diagnostics (VISA, read-only checks)…",
     "Alpha-AN Diagnostics"),
]


# -----------------------------------------------------------------------------
#  Measurement catalogue (mirrors the module suites; maps to SCRIPT_PATHS keys)
# -----------------------------------------------------------------------------
# Each module: (label, script_key, family) where family is 'control' | 'sensing'
# | 'master' | None. script_key must exist in PICALauncherApp.SCRIPT_PATHS.
CATALOG = [
    {
        'category': "Delta Mode (10 nΩ – 100 MΩ)",
        'type': "Current Driven",
        'instruments': "K6221 (RS-232) · K2182 · Lakeshore 350 / 340 or Cryocon 34",
        'modules': [
            ("Sweep Mode I-V", "K6221 + 2182A DC Sweep I-V", None),
            ("Delta Mode R vs. T (T Control)", "Delta Mode R-T", "control"),
            ("Delta Mode R vs. T (T Sensing, L350)", "Delta Mode R-T (T_Sensing)", "sensing"),
            ("Delta Mode R vs. T (T Control, L340)", "Delta Mode R-T (L340)", "control"),
            ("Delta Mode R vs. T (T Sensing, L340)", "Delta Mode R-T (T_Sensing, L340)", "sensing"),
            ("Delta Mode R vs. T (T Sensing, Cryocon 34)", "Delta Mode R-T (T_Sensing, CC34)", "sensing"),
            ("Delta Mode R vs. T (CCR Heating, L350 + L340)", "Delta Mode R-T (CCR)", "control"),
            ("Delta Mode R vs. T (CCR Passive, L350 + L340)", "Delta Mode R-T (T_Sensing, CCR)", "sensing"),
            ("Delta Mode R vs. Time", "Delta Mode vs Time", None),
            # Standalone K6221 compliance/filter bench diagnostic (writes allowlisted
            # SCPI commands and restores baseline, so kept out of read-only DIAGNOSTIC_TOOLS).
            ("Compliance & Filter Diagnostics", "K6221 Compliance Diagnostics", None),
        ],
    },
    {
        'category': "Ultra-Low Resistance (1 µΩ – 100 MΩ)",
        'type': "Current Driven",
        'instruments': "K6221 (GPIB) · K2182 (GPIB) · Lakeshore 350 / 340 or Cryocon 34",
        'modules': [
            ("I-V Sweep", "K6221_2182 I-V", None),
            ("R vs. T (T Control)", "K6221_2182 R-T", "control"),
            ("R vs. T (T Sensing, L350)", "K6221_2182 R-T (T_Sensing)", "sensing"),
            ("R vs. T (T Control, L340)", "K6221_2182 R-T (L340)", "control"),
            ("R vs. T (T Sensing, L340)", "K6221_2182 R-T (T_Sensing, L340)", "sensing"),
            ("R vs. T (T Sensing, Cryocon 34)", "K6221_2182 R-T (T_Sensing, CC34)", "sensing"),
            ("R vs. T (CCR Heating, L350 + L340)", "K6221_2182 R-T (CCR)", "control"),
            ("R vs. T (CCR Passive, L350 + L340)", "K6221_2182 R-T (T_Sensing, CCR)", "sensing"),
            ("R vs. Time", "K6221_2182 R vs Time", None),
        ],
    },
    {
        'category': "Mid Resistance (100 µΩ – 200 MΩ)",
        'type': "Current Driven",
        'instruments': "K2400 · Lakeshore 350 / 340 or Cryocon 34",
        'modules': [
            ("I-V Sweep", "K2400 I-V", None),
            ("Direct Control (bench)", "K2400 Direct Control", None),
            ("R vs. T (T Control)", "K2400 R-T", "control"),
            ("R vs. T (T Sensing, L350)", "K2400 R-T (T_Sensing)", "sensing"),
            ("R vs. T (T Control, L340)", "K2400 R-T (L340)", "control"),
            ("R vs. T (T Sensing, L340)", "K2400 R-T (T_Sensing, L340)", "sensing"),
            ("R vs. T (T Sensing, Cryocon 34)", "K2400 R-T (T_Sensing, CC34)", "sensing"),
            ("R vs. T (CCR Heating, L350 + L340)", "K2400 R-T (CCR)", "control"),
            ("R vs. T (CCR Passive, L350 + L340)", "K2400 R-T (T_Sensing, CCR)", "sensing"),
            # Memristor (resistive switching) modules: same single 2400, but
            # voltage sourced. Advanced-only; not on the Quick Select screen.
            ("Memristor Switching I-V Sweep", "K2400 Memristor Sweep", None),
            ("Memristor Retention (R vs. time)", "K2400 Memristor Retention", None),
            ("Memristor Endurance (SET / RESET cycles)", "K2400 Memristor Endurance", None),
        ],
    },
    {
        'category': "Mid Resistance (Precision, 1 µΩ – 100 MΩ)",
        'type': "Current Driven",
        'instruments': "K2400 · K2182 · Lakeshore 350 / 340 or Cryocon 34",
        'modules': [
            ("I-V Sweep", "K2400_2182 I-V", None),
            ("R vs. T (T Control)", "K2400_2182 R-T", "control"),
            ("R vs. T (T Sensing, L350)", "K2400_2182 R-T (T_Sensing)", "sensing"),
            ("R vs. T (T Control, L340)", "K2400_2182 R-T (L340)", "control"),
            ("R vs. T (T Sensing, L340)", "K2400_2182 R-T (T_Sensing, L340)", "sensing"),
            ("R vs. T (T Sensing, Cryocon 34)", "K2400_2182 R-T (T_Sensing, CC34)", "sensing"),
            ("R vs. T (CCR Heating, L350 + L340)", "K2400_2182 R-T (CCR)", "control"),
            ("R vs. T (CCR Passive, L350 + L340)", "K2400_2182 R-T (T_Sensing, CCR)", "sensing"),
        ],
    },
    {
        'category': "High Resistance (1 Ω – 10 PΩ)",
        'type': "Voltage Driven",
        'instruments': "K6517B · Lakeshore 350 / 340 or Cryocon 34",
        'modules': [
            ("I-V Sweep", "K6517B I-V", None),
            ("R vs. T (T Control)", "K6517B R-T", "control"),
            ("R vs. T (T Sensing, L350)", "K6517B R-T (T_Sensing)", "sensing"),
            ("R vs. T (T Control, L340)", "K6517B R-T (L340)", "control"),
            ("R vs. T (T Sensing, L340)", "K6517B R-T (T_Sensing, L340)", "sensing"),
            ("R vs. T (T Sensing, Cryocon 34)", "K6517B R-T (T_Sensing, CC34)", "sensing"),
            ("R vs. T (CCR Heating, L350 + L340)", "K6517B R-T (CCR)", "control"),
            ("R vs. T (CCR Passive, L350 + L340)", "K6517B R-T (T_Sensing, CCR)", "sensing"),
        ],
    },
    {
        'category': "Pyroelectric Measurement",
        'type': "Current Sensing",
        'instruments': "K6517B · Lakeshore 350 / 340",
        'modules': [
            # T Control: the script sets the Lakeshore 350 start point and
            # drives it with SETP/RAMP to the end temperature while it reads
            # the current. It was listed here as untyped, which put no family
            # strip on the row and left the Lakeshore off the card.
            ("PyroCurrent vs. T", "Pyroelectric Current", "control"),
            ("PyroCurrent vs. T (L340)", "Pyroelectric Current (L340)", "control"),
            ("Voltage Polling (Bias)", "K6517B Polling (Bias)", None),
        ],
    },
    {
        'category': "Bench Multimeter Logging",
        'type': "Passive Logging",
        'instruments': "Keithley 197A · Model 1973A / 1972A IEEE-488 card",
        'modules': [
            ("197A Reading Monitor", "K197A Monitor", "sensing"),
        ],
    },
    {
        'category': "Vacuum Gauge Logging",
        'type': "Passive Logging",
        # USB / Ethernet, not GPIB: the TPG 361 never shows up in the launcher's bus
        # scan, so the module asks for the COM port itself.
        'instruments': "Pfeiffer TPG 361 SingleGauge · USB (FTDI COM) or Ethernet",
        'modules': [
            ("Pressure vs. Time", "TPG361 Pressure Log", "sensing"),
        ],
        # Rows drawn exactly like the module rows, but they open a launcher
        # settings dialog (module_info.SETTINGS_TOOLS) instead of a script:
        # here, the gauge address the status strip's PRESSURE tile reads.
        'settings': [
            ("Gauge Address Setup", "Pressure Gauge Setup"),
        ],
    },
    {
        'category': "Signal Generation",
        'type': "Waveform Source",
        # A source, not a measurement: this module sets the drive another
        # module measures against, so it carries no data file of its own.
        'instruments': "Tektronix AFG 3022B (2 ch, 25 MHz)",
        'modules': [
            ("Function Generator Direct Control", "AFG3022B Function Generator",
             "control"),
        ],
    },
    {
        'category': "Temperature Utilities",
        'type': "Control Utility",
        'instruments': "Lakeshore 350 · Lakeshore 340 · Cryocon 34",
        'modules': [
            ("Temperature Ramp (L350)", "Lakeshore Temp Control", "control"),
            ("Temperature Ramp (L340)", "Lakeshore 340 Temp Control", "control"),
            ("CCR Heating (L350 dual heater + L340)", "Lakeshore CCR Temp Control", "control"),
            ("CCR Passive Monitor (L350 + L340)", "Lakeshore CCR Temp Monitor", "sensing"),
            ("Step-wise Control (Basic, L350)", "Lakeshore Step Control", "control"),
            ("Step-wise Control (Advanced, L350)", "Lakeshore Step Control (Advanced)", "control"),
            ("Step-wise Control (Basic, L340)", "Lakeshore 340 Step Control", "control"),
            ("Step-wise Control (Advanced, L340)", "Lakeshore 340 Step Control (Advanced)", "control"),
            ("Direct Control (L350)", "Lakeshore Direct Control", "control"),
            ("Temperature Monitor (L350)", "Lakeshore Temp Monitor", "sensing"),
            ("Direct Control (L340)", "Lakeshore 340 Direct Control", "control"),
            ("Temperature Monitor (L340)", "Lakeshore 340 Temp Monitor", "sensing"),
            # The viewers are read-only: they ask the instrument what
            # curves it holds and can send nothing but queries.
            ("Sensor Curve Loader (L340 / L350)",
             "Lakeshore Sensor Curve Loader", "control"),
            ("Sensor Curve Viewer (L350, read only)", "Lakeshore Sensor Curve Viewer", "sensing"),
            ("Sensor Curve Viewer (L340, read only)", "Lakeshore 340 Sensor Curve Viewer", "sensing"),
            ("Direct Control (Cryocon 34)", "Cryocon Direct Control", "control"),
            ("Temperature Monitor (Cryocon 34)", "Cryocon Temp Monitor", "sensing"),
            ("Sensor Curve Loader (Cryocon 34)", "Cryocon Sensor Curve Loader", "control"),
            ("Sensor Curve Viewer (Cryocon 34, read only)", "Cryocon Sensor Curve Viewer", "sensing"),
            ("PID Simulator", "PID Simulator", None),
        ],
    },
    {
        'category': "Impedance Spectroscopy",
        'type': "Voltage Driven",
        'instruments': "Keysight E4980A",
        'modules': [
            ("C-V Measurement", "LCR C-V Measurement", None),
            ("Open/Short Correction (guided, inspect + redo)", "LCR Open/Short Correction", None),
            ("Dielectric Frequency Scan", "LCR Frequency Scan", None),
            ("Temp. Step Freq. Scan (T Control)", "LCR Temp. Step Freq. Scan (T_Control)", "control"),
            ("Field Step Freq. Scan (PPMS, manual H, T Sensing)", "LCR Field Step Freq. Scan (PPMS, manual H)", "sensing"),
            ("Temp. Step Freq. Scan (T Control, L340)", "LCR Temp. Step Freq. Scan (T_Control, L340)", "control"),
            ("Temp. Step Freq. Scan (PPMS, T Sensing, L350)", "PPMS Sync Freq. Scan", "sensing"),
            ("Temp. Step Freq. Scan (PPMS, T Sensing, L340)", "PPMS Sync Freq. Scan (L340)", "sensing"),
            ("Temp. Step Freq. Scan (PPMS, T Sensing, Cryocon 34)", "PPMS Sync Freq. Scan (CC34)", "sensing"),
            ("Dielectric Master Tscan+Fscan (PPMS, L350)", "PPMS Dielectric Master", "master"),
            ("Dielectric Master Tscan+Fscan (PPMS, L340)", "PPMS Dielectric Master (L340)", "master"),
            ("Dielectric Master Tscan+Fscan (PPMS, Cryocon 34)", "PPMS Dielectric Master (CC34)", "master"),
            ("Dielectric Temp. Scan (T Control)", "LCR Temp. Scan (T_Control)", "control"),
            ("Dielectric Temp. Scan (T Control, L340)", "LCR Temp. Scan (T_Control, L340)", "control"),
            ("Dielectric Temp. Scan (T Sensing, L350)", "LCR Temp. Scan (T_Sensing)", "sensing"),
            ("Dielectric Temp. Scan (T Sensing, L340)", "LCR Temp. Scan (T_Sensing, L340)", "sensing"),
            ("Dielectric Temp. Scan (T Sensing, Cryocon 34)", "LCR Temp. Scan (T_Sensing, CC34)", "sensing"),
            ("Dielectric Temp. Scan (CCR Heating, L350 + L340)", "LCR Temp. Scan (CCR)", "control"),
            ("Dielectric Temp. Scan (CCR Passive, L350 + L340)", "LCR Temp. Scan (T_Sensing, CCR)", "sensing"),
            ("Temp. Step Freq. Scan (CCR, L350 + L340)", "LCR Temp. Step Freq. Scan (CCR)", "control"),
            ("Dielectric Time Scan (continuous, T from PPMS log)", "LCR Time Scan (Continuous)", None),
        ],
    },
    {
        'category': "Broadband Dielectric Spectroscopy",
        'type': "Voltage Driven",
        'instruments': "Novocontrol Alpha-AN · ZG4",
        'experimental': True,
        'modules': [
            ("Frequency Scan (fixed T)", "Alpha-AN Freq. Scan", None),
            ("Frequency Scan (fixed T, 32-bit GPIB)",
             "Alpha-AN Freq. Scan (32-bit)", None),
            # Ports of the E4980A modules, not yet run on the hardware.
            ("Calibration (REF, load-short, open)", "Alpha-AN Calibration", None),
            ("C-V Measurement", "Alpha-AN C-V Measurement", None),
            ("Temp. Step Freq. Scan (T Control)", "Alpha-AN Temp. Step Freq. Scan (T_Control)", "control"),
            ("Temp. Step Freq. Scan (T Control, L340)", "Alpha-AN Temp. Step Freq. Scan (T_Control, L340)", "control"),
            ("Dielectric Temp. Scan (T Control)", "Alpha-AN Temp. Scan (T_Control)", "control"),
            ("Dielectric Temp. Scan (T Control, L340)", "Alpha-AN Temp. Scan (T_Control, L340)", "control"),
            ("Dielectric Temp. Scan (T Sensing, L350)", "Alpha-AN Temp. Scan (T_Sensing)", "sensing"),
            ("Dielectric Temp. Scan (T Sensing, L340)", "Alpha-AN Temp. Scan (T_Sensing, L340)", "sensing"),
            ("Dielectric Temp. Scan (T Sensing, Cryocon 34)", "Alpha-AN Temp. Scan (T_Sensing, CC34)", "sensing"),
            ("Dielectric Temp. Scan (CCR Heating, L350 + L340)", "Alpha-AN Temp. Scan (CCR)", "control"),
            ("Dielectric Temp. Scan (CCR Passive, L350 + L340)", "Alpha-AN Temp. Scan (T_Sensing, CCR)", "sensing"),
            ("Temp. Step Freq. Scan (CCR, L350 + L340)", "Alpha-AN Temp. Step Freq. Scan (CCR)", "control"),
        ],
    },
    {
        'category': "Lock-in Amplifier",
        'type': "AC Current Driven",
        'instruments': "Keithley 6221 · SRS SR830 DSP Lock-in",
        'experimental': True,
        'modules': [
            ("Comms and Control", "SR830 Lock-in Comms", None),
            ("AC Resistivity (4-probe)", "SR830 AC Resistivity", None),
            ("AC I-V Sweep", "SR830 AC I-V", None),
            ("AC Frequency Scan", "SR830 AC Freq. Scan", None),
            ("AC R vs. T (T Control)", "SR830 AC R-T", "control"),
            ("AC R vs. T (T Sensing, L350)", "SR830 AC R-T (T_Sensing)", "sensing"),
            ("AC R vs. T (T Control, L340)", "SR830 AC R-T (L340)", "control"),
            ("AC R vs. T (T Sensing, L340)", "SR830 AC R-T (T_Sensing, L340)", "sensing"),
            ("AC R vs. T (T Sensing, Cryocon 34)", "SR830 AC R-T (T_Sensing, CC34)", "sensing"),
        ],
    },
    {
        'category': "AC Transport without a Lock-in",
        'type': "AC Current Driven",
        'instruments': "Keithley 6221 · Keithley 197A (AC volts)",
        # No reference and no phase: R is a magnitude and an upper bound.
        # Kept apart from the lock-in suite so the two are never confused.
        'experimental': True,
        'modules': [
            ("AC I-V Sweep", "K197A AC I-V", None),
            ("AC Frequency Scan", "K197A AC Freq. Scan", None),
            ("AC R vs. T (T Control)", "K197A AC R-T", "control"),
            ("AC R vs. T (T Sensing, L350)", "K197A AC R-T (T_Sensing)", "sensing"),
            ("AC R vs. T (T Control, L340)", "K197A AC R-T (L340)", "control"),
            ("AC R vs. T (T Sensing, L340)", "K197A AC R-T (T_Sensing, L340)", "sensing"),
            ("AC R vs. T (T Sensing, Cryocon 34)", "K197A AC R-T (T_Sensing, CC34)", "sensing"),
        ],
    },
    {
        'category': "Diagnostic Tools",
        'type': "Read Only",
        'instruments': "Cryocon 34 · no instrument (machine and bus checks)",
        # Not a measurement suite. These interrogate an instrument and
        # write a log; none of them can change anything, so any of them
        # is safe to run against a live experiment. See DIAGNOSTIC_TOOLS.
        'modules': [(label, key, "sensing")
                    for label, key in DIAGNOSTIC_TOOLS],
    },
]



# -----------------------------------------------------------------------------
#  Quick Select catalogue (the main screen)
# -----------------------------------------------------------------------------
# The main window is the "Quick Select" view: it is what a new PICA user meets
# first, so it asks three plain questions -- what kind of measurement, which
# module, which protocol -- instead of showing every script at once. The full
# CATALOG above stays behind View > Advanced Options (Ctrl+Shift+A).
#
# Structure:
#   category -> modules -> protocols
# where a protocol is one launchable script. Each level carries its own short
# description, shown stacked at the bottom of the screen as the user narrows
# down, and each module names the instruments that matter to it -- the status
# strip then shows only those chips.
#
# Deliberate differences from CATALOG:
#   * Under DC Resistance, "Delta Mode (10 nΩ – 100 MΩ)" holds the linked
#     RS-232 current-reversal protocols (plus linked Sweep Mode I-V), while
#     "Ultra-Low Resistance (~1 µΩ – 100 MΩ)" is a separate entry
#     for the separate-GPIB DC protocols (non-Delta polled readings).
#   * Every temperature-controller variant of a measurement is listed next to
#     the Lakeshore 350 one: Lakeshore 340 T Control / T Sensing (CCR and LN2
#     probe, plus passive T Sensing and PPMS sequences on MFP / PPMS) and
#     Cryo-con 34 T Sensing / PPMS sequences (MFP / PPMS and LN2 probe). The
#     "System Under Use" hero and its inline Temperature Controller picker
#     above the three dropdowns narrow Quick Select to the rig and controller
#     in use -- see SYSTEM_PROFILES, CONTROLLER_PROFILES and
#     filter_quick_catalog below. Pyroelectric has no CC34 twin written yet.
#   * A protocol may carry two optional tags that the selector reads:
#       'systems'     -- the rigs it belongs to, a tuple of SYSTEM_IDS
#                        ('ccr', 'mfp', 'ln2'). Without it the family
#                        decides (protocol_systems): fixed-T and passive
#                        T Sensing run on every rig, T Control on the CCR
#                        and the LN2 probe, a PPMS master sequence on MFP.
#       'controllers' -- the thermometers it can read, a tuple of
#                        CONTROLLER_IDS ('ls350', 'ls340', 'cc34'). Without
#                        it the script key decides (protocol_controllers).
#     A future CCR-only module (the dual-heater Lakeshore 350 scan, the
#     Lakeshore 350 + 340 dual-sensor scan) needs only 'systems': ('ccr',).
#   * PICA is the software. The rack it drives is the ITMS (Integrated
#     Transport Measurement System, formerly ATMS), so descriptions say "the
#     module" or "the ITMS rack" where they mean the hardware, never "PICA".
#   * Impedance Spectroscopy is split by analyser, not by measurement:
#     broadband (Novocontrol Alpha-A, 3 µHz - 20 MHz), high frequency
#     (Keysight E4991B, 1 MHz - 3 GHz) and LCR (Keysight E4980A, 20 Hz -
#     2 MHz). The E4991B has no script yet, so its module carries no
#     protocols and the protocol box stays disabled. The Alpha module says
#     "Experimental" in its description, and like the rest of Quick Select
#     lists only the Lakeshore 350 and Cryo-con 34 variants.
#   * Temperature utilities, the bench multimeter, the pressure log and the
#     function generator are Advanced-only: they are not measurements a
#     newcomer starts from.
#   * The three Keithley 2400 memristor modules (switching sweep, retention,
#     endurance) are Advanced-only, under Mid Resistance; Ctrl+F finds them.
#
# Instrument names are written out in full in every description -- "Keithley
# 2400", not "K2400". A newcomer has not yet learned to read the shorthand,
# and this screen is the one place in PICA that assumes nothing.
QUICK_CATALOG = [
    {
        'category': "DC Resistance",
        'desc': "A steady current is passed through the sample and the "
                "voltage across it is measured, in a two- or four-wire "
                "arrangement. The modules below use different instrument "
                "pairs for different resistance ranges; pick the one whose "
                "range covers the sample.",
        # The ranges in the names are approximate (hence the "~"): they are
        # where each instrument pair is comfortable, not hard limits.
        'modules': [
            {
                'name': "Delta Mode (10 nΩ – 100 MΩ)",
                'desc': "Linked Keithley 6221 current source with a Keithley "
                        "2182 nanovoltmeter (RS-232 link) in delta mode. The "
                        "current is reversed at every point and the two "
                        "readings are averaged, which cancels thermal EMFs "
                        "in the leads and contacts. For superconductors, "
                        "metallic films and ultra-low contact resistance.",
                'instruments': ["Keithley 6221", "Keithley 2182",
                                "Lakeshore 350", "Lakeshore 340",
                                "Cryocon 34"],
                'protocols': [
                    {'label': "K6221 + 2182A DC Sweep I-V",
                     'key': "K6221 + 2182A DC Sweep I-V", 'family': None,
                     'desc': "Current sweep at a fixed temperature, recording "
                             "V against I. Run this first to check that the "
                             "contacts are ohmic."},
                    {'label': "R vs. T (CCR Passive, Lakeshore 350 + 340)",
                     'key': "Delta Mode R-T (T_Sensing, CCR)",
                     'family': 'sensing',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Resistance during a passive CCR cooldown. No "
                             "heater is used; the Lakeshore 350 reads the "
                             "sample and the Lakeshore 340 logs sensors A "
                             "and B."},
                    {'label': "R vs. T (CCR Heating, Lakeshore 350 + 340)",
                     'key': "Delta Mode R-T (CCR)", 'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Slow warming ramp on the CCR. The Lakeshore 350 "
                             "heats with its small Output 2 heater at the "
                             "lowest temperatures and hands over to Output 1 "
                             "without a power jump; the Lakeshore 340 logs "
                             "its sensors A and B alongside."},
                    {'label': "R vs. T (T Sensing, Lakeshore 350)",
                     'key': "Delta Mode R-T (T_Sensing)", 'family': 'sensing',
                     'desc': "Resistance against temperature while the PPMS, "
                             "or a manual dewar warm-up, drives the "
                             "temperature. The Lakeshore 350 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 350)",
                     'key': "Delta Mode R-T", 'family': 'control',
                     'desc': "Resistance against temperature. The module sets "
                             "each Lakeshore 350 setpoint, waits for it to "
                             "settle, then takes the reading."},
                    {'label': "R vs. T (T Sensing, Lakeshore 340)",
                     'key': "Delta Mode R-T (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system or ramp drives T. The Lakeshore "
                             "340 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 340)",
                     'key': "Delta Mode R-T (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same setpoint-by-setpoint scan on the CCR "
                             "or LN2 probe, with the module driving a "
                             "Lakeshore 340."},
                    {'label': "R vs. T (T Sensing, Cryocon 34)",
                     'key': "Delta Mode R-T (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "Resistance against temperature while the PPMS "
                             "or a manual warm-up drives the temperature, "
                             "with the Cryo-con 34 as the thermometer."},
                    {'label': "R vs. Time (fixed current)",
                     'key': "Delta Mode vs Time", 'family': None,
                     'desc': "Delta-mode resistance against elapsed time at "
                             "a fixed current, with an on-screen running "
                             "average. No temperature control; an optional "
                             "read-only Lakeshore 350 temperature column. "
                             "Experimental, not yet run on the hardware."},
                ],
            },
            {
                'name': "Ultra-Low Resistance (~1 µΩ – 100 MΩ)",
                'desc': "Separate-GPIB Keithley 6221 current source and "
                        "Keithley 2182 nanovoltmeter (non-Delta DC mode). "
                        "Both instruments are addressed directly over GPIB "
                        "with polled nanovoltmeter readings, without the "
                        "RS-232 Delta-mode link.",
                'instruments': ["Keithley 6221", "Keithley 2182",
                                "Lakeshore 350", "Lakeshore 340",
                                "Cryocon 34"],
                'protocols': [
                    {'label': "I-V Sweep",
                     'key': "K6221_2182 I-V", 'family': None,
                     'desc': "DC current sweep at a fixed temperature over "
                             "separate GPIB addresses, recording V against I."},
                    {'label': "R vs. T (CCR Passive, Lakeshore 350 + 340)",
                     'key': "K6221_2182 R-T (T_Sensing, CCR)",
                     'family': 'sensing',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Resistance during a passive CCR cooldown with "
                             "separate-GPIB Keithley 6221 and 2182. No heater "
                             "is used; Lakeshore 340 logs sensors A and B."},
                    {'label': "R vs. T (CCR Heating, Lakeshore 350 + 340)",
                     'key': "K6221_2182 R-T (CCR)", 'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Slow warming ramp on the CCR with separate-GPIB "
                             "Keithley 6221 and 2182. The Lakeshore 350 heats "
                             "with Output 2 at low temperature and hands over "
                             "to Output 1; the Lakeshore 340 logs A and B."},
                    {'label': "R vs. T (T Sensing, Lakeshore 350)",
                     'key': "K6221_2182 R-T (T_Sensing)", 'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system drives the temperature. The "
                             "Lakeshore 350 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 350)",
                     'key': "K6221_2182 R-T", 'family': 'control',
                     'desc': "Resistance against temperature in normal "
                             "(non-Delta) mode. The module drives the "
                             "Lakeshore 350."},
                    {'label': "R vs. T (T Sensing, Lakeshore 340)",
                     'key': "K6221_2182 R-T (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system or ramp drives T. The Lakeshore "
                             "340 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 340)",
                     'key': "K6221_2182 R-T (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same setpoint-by-setpoint scan on the CCR "
                             "or LN2 probe, with the module driving a "
                             "Lakeshore 340."},
                    {'label': "R vs. T (T Sensing, Cryocon 34)",
                     'key': "K6221_2182 R-T (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "Resistance against temperature while the PPMS "
                             "or a manual warm-up drives the temperature, "
                             "with the Cryo-con 34 as the thermometer."},
                    {'label': "R vs. Time (fixed current)",
                     'key': "K6221_2182 R vs Time", 'family': None,
                     'desc': "Non-Delta resistance against elapsed time at a "
                             "fixed DC current with an on-screen running "
                             "average and optional read-only Lakeshore 350 "
                             "temperature column."},
                ],
            },
            {
                'name': "Resistance, High Precision (~1 µΩ – 100 MΩ)",
                'desc': "Keithley 2400 SourceMeter as the current source and "
                        "a Keithley 2182 nanovoltmeter to read the sample "
                        "voltage, in a true four-wire arrangement. Better "
                        "voltage resolution than the Keithley 2400 alone, for "
                        "picking out small features such as phase "
                        "transitions.",
                'instruments': ["Keithley 2400", "Keithley 2182",
                                "Lakeshore 350", "Lakeshore 340",
                                "Cryocon 34"],
                'protocols': [
                    {'label': "I-V Sweep", 'key': "K2400_2182 I-V",
                     'family': None,
                     'desc': "Current sweep at a fixed temperature, with the "
                             "voltage read by the Keithley 2182."},
                    {'label': "R vs. T (CCR Passive, Lakeshore 350 + 340)",
                     'key': "K2400_2182 R-T (T_Sensing, CCR)",
                     'family': 'sensing',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Resistance during a passive CCR cooldown. No "
                             "heater is used; the Lakeshore 350 reads the "
                             "sample and the Lakeshore 340 logs sensors A "
                             "and B."},
                    {'label': "R vs. T (CCR Heating, Lakeshore 350 + 340)",
                     'key': "K2400_2182 R-T (CCR)", 'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Slow warming ramp on the CCR. The Lakeshore 350 "
                             "heats with its small Output 2 heater at the "
                             "lowest temperatures and hands over to Output 1 "
                             "without a power jump; the Lakeshore 340 logs "
                             "its sensors A and B alongside."},
                    {'label': "R vs. T (T Sensing, Lakeshore 350)",
                     'key': "K2400_2182 R-T (T_Sensing)", 'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system drives the temperature. The "
                             "Lakeshore 350 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 350)",
                     'key': "K2400_2182 R-T", 'family': 'control',
                     'desc': "Resistance against temperature, setpoint by "
                             "setpoint, with the module driving the "
                             "Lakeshore 350."},
                    {'label': "R vs. T (T Sensing, Lakeshore 340)",
                     'key': "K2400_2182 R-T (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system or ramp drives T. The Lakeshore "
                             "340 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 340)",
                     'key': "K2400_2182 R-T (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same setpoint-by-setpoint scan on the CCR "
                             "or LN2 probe, with the module driving a "
                             "Lakeshore 340."},
                    {'label': "R vs. T (T Sensing, Cryocon 34)",
                     'key': "K2400_2182 R-T (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "Resistance against temperature while the PPMS "
                             "or a manual warm-up drives the temperature, "
                             "with the Cryo-con 34 as the thermometer."},
                ],
            },
            {
                'name': "Normal Resistance (~100 µΩ – 200 MΩ)",
                'desc': "A single Keithley 2400 SourceMeter sources the "
                        "current and measures the voltage. The simplest "
                        "wiring on the ITMS rack, and the usual choice for "
                        "semiconductors, oxides and general transport.",
                'instruments': ["Keithley 2400", "Lakeshore 350",
                                "Lakeshore 340", "Cryocon 34"],
                'protocols': [
                    {'label': "I-V Sweep", 'key': "K2400 I-V", 'family': None,
                     'desc': "Current sweep at a fixed temperature: linear "
                             "sweeps, hysteresis loops or a custom current "
                             "list."},
                    {'label': "R vs. T (CCR Passive, Lakeshore 350 + 340)",
                     'key': "K2400 R-T (T_Sensing, CCR)",
                     'family': 'sensing',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Resistance during a passive CCR cooldown. No "
                             "heater is used; the Lakeshore 350 reads the "
                             "sample and the Lakeshore 340 logs sensors A "
                             "and B."},
                    {'label': "R vs. T (CCR Heating, Lakeshore 350 + 340)",
                     'key': "K2400 R-T (CCR)", 'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Slow warming ramp on the CCR. The Lakeshore 350 "
                             "heats with its small Output 2 heater at the "
                             "lowest temperatures and hands over to Output 1 "
                             "without a power jump; the Lakeshore 340 logs "
                             "its sensors A and B alongside."},
                    {'label': "R vs. T (T Sensing, Lakeshore 350)",
                     'key': "K2400 R-T (T_Sensing)", 'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system drives the temperature. The "
                             "Lakeshore 350 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 350)",
                     'key': "K2400 R-T", 'family': 'control',
                     'desc': "Resistance against temperature, setpoint by "
                             "setpoint, with the module driving the "
                             "Lakeshore 350."},
                    {'label': "R vs. T (T Sensing, Lakeshore 340)",
                     'key': "K2400 R-T (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system or ramp drives T. The Lakeshore "
                             "340 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 340)",
                     'key': "K2400 R-T (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same setpoint-by-setpoint scan on the CCR "
                             "or LN2 probe, with the module driving a "
                             "Lakeshore 340."},
                    {'label': "R vs. T (T Sensing, Cryocon 34)",
                     'key': "K2400 R-T (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "Resistance against temperature while the PPMS "
                             "or a manual warm-up drives the temperature, "
                             "with the Cryo-con 34 as the thermometer."},
                    {'label': "Direct Control (bench)",
                     'key': "K2400 Direct Control", 'family': None,
                     'desc': "Bench workbench: hold one operating point, set "
                             "compliance and every source and measure "
                             "setting by hand, and watch a live reading. "
                             "Writes no data file."},
                ],
            },
            {
                'name': "High Resistance (~1 Ω – 10 PΩ)",
                'desc': "Keithley 6517B electrometer. A voltage is applied "
                        "and the leakage current, down to the pA and fA "
                        "range, is measured. For insulators, ceramics, "
                        "polymers and dielectric films. The module allows a "
                        "settling delay so the current reaches steady state "
                        "before it is recorded.",
                # Electrometer bench: every temperature controller is offered.
                'instruments': ["Keithley 6517B", "Lakeshore 350",
                                "Lakeshore 340", "Cryocon 34"],
                'protocols': [
                    {'label': "I-V Sweep", 'key': "K6517B I-V", 'family': None,
                     'desc': "Voltage sweep at a fixed temperature, with the "
                             "current read by the electrometer."},
                    {'label': "R vs. T (CCR Passive, Lakeshore 350 + 340)",
                     'key': "K6517B R-T (T_Sensing, CCR)",
                     'family': 'sensing',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Resistance during a passive CCR cooldown. No "
                             "heater is used; the Lakeshore 350 reads the "
                             "sample and the Lakeshore 340 logs sensors A "
                             "and B."},
                    {'label': "R vs. T (CCR Heating, Lakeshore 350 + 340)",
                     'key': "K6517B R-T (CCR)", 'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Slow warming ramp on the CCR with a fixed "
                             "bias voltage. The Lakeshore 350 heats with "
                             "Output 2 at the lowest temperatures and hands "
                             "over to Output 1; the Lakeshore 340 logs its "
                             "sensors A and B alongside."},
                    {'label': "R vs. T (T Sensing, Lakeshore 350)",
                     'key': "K6517B R-T (T_Sensing)", 'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system drives the temperature. The "
                             "Lakeshore 350 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 350)",
                     'key': "K6517B R-T", 'family': 'control',
                     'desc': "Resistance against temperature. The module sets "
                             "each Lakeshore 350 setpoint and waits for it to "
                             "settle before the reading is taken."},
                    {'label': "R vs. T (T Sensing, Lakeshore 340)",
                     'key': "K6517B R-T (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "Resistance against temperature while an "
                             "external system or ramp drives T. The Lakeshore "
                             "340 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 340)",
                     'key': "K6517B R-T (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same setpoint-by-setpoint scan on the CCR "
                             "or LN2 probe, with the module driving a "
                             "Lakeshore 340."},
                    {'label': "R vs. T (T Sensing, Cryocon 34)",
                     'key': "K6517B R-T (T_Sensing, CC34)", 'family': 'sensing',
                     'systems': ('mfp', 'ln2'),
                     'desc': "The same passive scan, with the Cryo-con 34 as "
                             "the thermometer."},
                ],
            },
        ],
    },
    {
        'category': "AC Resistance",
        'desc': "A small alternating current is passed through the sample "
                "and the voltage at the drive frequency is measured. With a "
                "lock-in amplifier, drift, 1/f noise and mains pickup are "
                "rejected, so much smaller signals can be resolved than with "
                "DC. Both modules here are experimental.",
        'modules': [
            {
                'name': "Lock-in AC Resistivity (4-probe)",
                'desc': "Keithley 6221 as the AC current source and a "
                        "Stanford Research SR830 lock-in amplifier to read "
                        "the in-phase voltage. The 6221 must supply the "
                        "reference to the SR830 (Trigger Link line 3 to REF "
                        "IN) or the readings are meaningless. Experimental: "
                        "the pairing works but has not been through a full "
                        "measurement campaign.",
                # The AC modules use the Lakeshore 350 for T Control and
                # either thermometer for T Sensing; both chips must be listed
                # or the R vs. T protocols show no thermometer at all.
                'instruments': ["Keithley 6221", "SR830 Lock-in",
                                "Lakeshore 350", "Lakeshore 340",
                                "Cryocon 34"],
                'protocols': [
                    {'label': "SR830 Comms and Control",
                     'key': "SR830 Lock-in Comms", 'family': None,
                     'desc': "Direct control of the SR830: sensitivity, time "
                             "constant, phase and reference, with X, Y, R "
                             "and theta shown live. Use it to get the lock-in "
                             "locked before a measurement."},
                    {'label': "AC Resistivity, 4-probe (SR830)",
                     'key': "SR830 AC Resistivity", 'family': None,
                     'desc': "Four-probe AC resistance against time at a "
                             "fixed current and frequency."},
                    {'label': "AC I-V Sweep", 'key': "SR830 AC I-V",
                     'family': None,
                     'desc': "Current amplitude sweep at a fixed frequency. "
                             "A straight line through the origin means an "
                             "ohmic contact, and shows which current to use "
                             "for the temperature scans."},
                    {'label': "AC Frequency Scan",
                     'key': "SR830 AC Freq. Scan", 'family': None,
                     'desc': "Frequency sweep at a fixed current. A flat R(f) "
                             "is a plain resistance; a roll-off points to "
                             "cable capacitance or contact impedance."},
                    {'label': "R vs. T (T Control, Lakeshore 350)",
                     'key': "SR830 AC R-T",
                     'family': 'control',
                     'desc': "AC resistance against temperature along a "
                             "Lakeshore 350 ramp that the module drives. The "
                             "heater is switched off on every exit path."},
                    {'label': "R vs. T (T Sensing, Lakeshore 350)",
                     'key': "SR830 AC R-T (T_Sensing)", 'family': 'sensing',
                     'desc': "AC resistance against temperature while an "
                             "external system drives the temperature. The "
                             "Lakeshore 350 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 340)",
                     'key': "SR830 AC R-T (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same setpoint-by-setpoint scan on the CCR "
                             "or LN2 probe, with the module driving a "
                             "Lakeshore 340."},
                    {'label': "R vs. T (T Sensing, Lakeshore 340)",
                     'key': "SR830 AC R-T (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "AC resistance against temperature while an "
                             "external system or ramp drives T. The Lakeshore "
                             "340 is only read."},
                    {'label': "R vs. T (T Sensing, Cryocon 34)",
                     'key': "SR830 AC R-T (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "The same passive scan, with the Cryo-con 34 as "
                             "the thermometer."},
                ],
            },
            {
                'name': "DMM AC Resistance (no lock-in)",
                'desc': "Keithley 6221 as the AC current source and a "
                        "Keithley 197A bench multimeter on AC volts. There "
                        "is no reference and no phase, so the result is a "
                        "magnitude and an upper bound: noise inside the "
                        "meter's passband adds to it. Use it only when the "
                        "voltage is well above the meter's noise floor and "
                        "no lock-in is free. The 197A needs its 1973A/1972A "
                        "interface card, and its command table is not yet "
                        "verified against the manual.",
                'instruments': ["Keithley 6221", "Keithley 197A",
                                "Lakeshore 350", "Lakeshore 340",
                                "Cryocon 34"],
                'protocols': [
                    {'label': "AC I-V Sweep", 'key': "K197A AC I-V",
                     'family': None,
                     'desc': "Current amplitude sweep at a fixed frequency. "
                             "Start at a current that gives a voltage the "
                             "197A can resolve."},
                    {'label': "AC Frequency Scan",
                     'key': "K197A AC Freq. Scan", 'family': None,
                     'desc': "Frequency sweep at a fixed current. A roll-off "
                             "at the top of the range is usually the meter's "
                             "own passband, not the sample."},
                    {'label': "R vs. T (T Control, Lakeshore 350)",
                     'key': "K197A AC R-T",
                     'family': 'control',
                     'desc': "AC resistance against temperature along a "
                             "Lakeshore 350 ramp that the module drives."},
                    {'label': "R vs. T (T Sensing, Lakeshore 350)",
                     'key': "K197A AC R-T (T_Sensing)", 'family': 'sensing',
                     'desc': "AC resistance against temperature while an "
                             "external system drives the temperature. The "
                             "Lakeshore 350 is only read."},
                    {'label': "R vs. T (T Control, Lakeshore 340)",
                     'key': "K197A AC R-T (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same setpoint-by-setpoint scan on the CCR "
                             "or LN2 probe, with the module driving a "
                             "Lakeshore 340."},
                    {'label': "R vs. T (T Sensing, Lakeshore 340)",
                     'key': "K197A AC R-T (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "AC resistance against temperature while an "
                             "external system or ramp drives T. The Lakeshore "
                             "340 is only read."},
                    {'label': "R vs. T (T Sensing, Cryocon 34)",
                     'key': "K197A AC R-T (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "The same passive scan, with the Cryo-con 34 as "
                             "the thermometer."},
                ],
            },
        ],
    },
    {
        'category': "Impedance Spectroscopy",
        'desc': "A small AC voltage is applied over a range of frequencies "
                "and the complex impedance is measured. Capacitance, "
                "dielectric permittivity and loss tangent follow from it. "
                "Used for C-V analysis, magnetocapacitance and dielectric "
                "anomalies at phase transitions. The three modules are the "
                "three analysers, by frequency range: pick the one whose "
                "range covers the relaxation you are after.",
        # One module per analyser, lowest frequency range first, so the choice
        # reads as "which band" rather than "which script". Within a module
        # the protocols run fixed T first, then temperature scans, then PPMS.
        'modules': [
            {
                'name': "Broadband Dielectric Spectroscopy (3 µHz – 20 MHz)",
                'desc': "Novocontrol Alpha-A analyser with the ZG4 sample "
                        "interface, 3 µHz to 20 MHz. The widest range in "
                        "the lab, for slow relaxations and conductivity "
                        "down to the lowest frequencies. Experimental: only "
                        "the fixed-T frequency scan has been run on the "
                        "hardware; the others are ports of the E4980A "
                        "modules. Read the Novocontrol GPIB runbook before "
                        "the first run.",
                'instruments': ["Novocontrol Alpha-AN", "Lakeshore 350",
                                "Lakeshore 340", "Cryocon 34"],
                'protocols': [
                    {'label': "Frequency Scan (fixed T)",
                     'key': "Alpha-AN Freq. Scan", 'family': None,
                     'desc': "Frequency sweep at one temperature, recording "
                             "impedance, permittivity and loss, saved in a "
                             "WinDETA-compatible layout. The one Alpha "
                             "protocol already run on the hardware."},
                    {'label': "Frequency Scan (fixed T, 32-bit GPIB)",
                     'key': "Alpha-AN Freq. Scan (32-bit)", 'family': None,
                     'desc': "The same scan for the BDS PC, which drives the "
                             "GPIB card through a 32-bit Python and no VISA."},
                    {'label': "Dielectric Temp. Scan (CCR Passive, Lakeshore 350 + 340)",
                     'key': "Alpha-AN Temp. Scan (T_Sensing, CCR)",
                     'family': 'sensing',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Alpha frequency sweeps during a passive CCR "
                             "cooldown. No heater is used; the Lakeshore 350 "
                             "reads the sample and the Lakeshore 340 logs "
                             "sensors A and B."},
                    {'label': "Dielectric Temp. Scan (CCR Heating, Lakeshore 350 + 340)",
                     'key': "Alpha-AN Temp. Scan (CCR)", 'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Alpha frequency sweeps along a slow CCR warming "
                             "ramp. The Lakeshore 350 heats with Output 2 at "
                             "the lowest temperatures and hands over to "
                             "Output 1; the Lakeshore 340 logs its sensors A "
                             "and B alongside."},
                    {'label': "Dielectric Temp. Scan (T Sensing, L350)",
                     'key': "Alpha-AN Temp. Scan (T_Sensing)",
                     'family': 'sensing',
                     'desc': "Permittivity against temperature while an "
                             "external ramp warms or cools the sample. The "
                             "Lakeshore 350 is only read."},
                    {'label': "Dielectric Temp. Scan (T Sensing, L340)",
                     'key': "Alpha-AN Temp. Scan (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "Permittivity against temperature while an "
                             "external ramp warms or cools the sample. The "
                             "Lakeshore 340 is only read."},
                    {'label': "Dielectric Temp. Scan (T Sensing, CC34)",
                     'key': "Alpha-AN Temp. Scan (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "The same passive scan with the Cryo-con 34 as "
                             "the thermometer."},
                    {'label': "Dielectric Temp. Scan (T Control)",
                     'key': "Alpha-AN Temp. Scan (T_Control)",
                     'family': 'control',
                     'desc': "Permittivity against temperature at a few fixed "
                             "frequencies along a Lakeshore 350 ramp that "
                             "the module drives."},
                    {'label': "Dielectric Temp. Scan (T Control, L340)",
                     'key': "Alpha-AN Temp. Scan (T_Control, L340)",
                     'family': 'control', 'systems': ('ccr', 'ln2'),
                     'desc': "Permittivity against temperature along a "
                             "Lakeshore 340 ramp that the module drives."},
                    {'label': "Temp. Step Freq. Scan (CCR, Lakeshore 350 + 340)",
                     'key': "Alpha-AN Temp. Step Freq. Scan (CCR)",
                     'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Each CCR setpoint is held while a full Alpha "
                             "frequency sweep is run. The Lakeshore 350 "
                             "heats with Output 2 at the lowest "
                             "temperatures and hands over to Output 1; the "
                             "Lakeshore 340 logs sensors A and B. "
                             "Experimental, not yet run on the hardware."},
                    {'label': "Temp. Step Freq. Scan (T Control)",
                     'key': "Alpha-AN Temp. Step Freq. Scan (T_Control)",
                     'family': 'control',
                     'desc': "Each Lakeshore 350 setpoint is held while a "
                             "full Alpha frequency sweep is run, then the "
                             "next setpoint is taken."},
                    {'label': "Temp. Step Freq. Scan (T Control, L340)",
                     'key': "Alpha-AN Temp. Step Freq. Scan (T_Control, L340)",
                     'family': 'control', 'systems': ('ccr', 'ln2'),
                     'desc': "Each Lakeshore 340 setpoint is held while a "
                             "full Alpha frequency sweep is run."},
                    {'label': "C-V Measurement",
                     'key': "Alpha-AN C-V Measurement", 'family': None,
                     'desc': "Capacitance against DC bias at a fixed "
                             "frequency. Not yet run on the hardware."},
                    {'label': "Calibration (REF, load-short, open)",
                     'key': "Alpha-AN Calibration", 'family': None,
                     'desc': "Guided calibration of the Alpha before a "
                             "campaign. Not a sample measurement."},
                ],
            },
            {
                'name': "High-Frequency Impedance (1 MHz – 3 GHz)",
                # Planned: no script yet, so no protocols, and Quick Select
                # keeps the protocol box disabled for it.
                'desc': "Keysight E4991B RF impedance / material analyser, "
                        "1 MHz to 3 GHz, for the dielectric response above "
                        "the reach of the other two. Not available yet: no "
                        "PICA module has been written for it.",
                'instruments': ["Keysight E4991B"],
                'protocols': [],
            },
            {
                'name': "LCR Meter (20 Hz – 2 MHz)",
                'desc': "Keysight E4980A precision LCR meter, 20 Hz to "
                        "2 MHz. The everyday dielectric bench: C-V, "
                        "frequency scans, temperature scans and the PPMS "
                        "sequences.",
                'instruments': ["Keysight E4980A", "Lakeshore 350",
                                "Lakeshore 340", "Cryocon 34"],
                'protocols': [
                    {'label': "Dielectric Frequency Scan",
                     'key': "LCR Frequency Scan", 'family': None,
                     'desc': "Frequency sweep at one temperature, recording "
                             "capacitance, permittivity and loss."},
                    {'label': "Dielectric Temp. Scan (CCR Passive, Lakeshore 350 + 340)",
                     'key': "LCR Temp. Scan (T_Sensing, CCR)",
                     'family': 'sensing',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "E4980A frequency sweeps during a passive CCR "
                             "cooldown. No heater is used; the Lakeshore 350 "
                             "reads the sample and the Lakeshore 340 logs "
                             "sensors A and B."},
                    {'label': "Dielectric Temp. Scan (CCR Heating, Lakeshore 350 + 340)",
                     'key': "LCR Temp. Scan (CCR)", 'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "E4980A frequency sweeps along a slow CCR "
                             "warming ramp. The Lakeshore 350 heats with "
                             "Output 2 at the lowest temperatures and hands "
                             "over to Output 1; the Lakeshore 340 logs its "
                             "sensors A and B alongside."},
                    {'label': "Dielectric Temp. Scan (T Sensing, L350)",
                     'key': "LCR Temp. Scan (T_Sensing)", 'family': 'sensing',
                     'desc': "Permittivity against temperature while the "
                             "PPMS or another external ramp warms or cools "
                             "the sample. The Lakeshore 350 is only read."},
                    {'label': "Dielectric Temp. Scan (T Sensing, L340)",
                     'key': "LCR Temp. Scan (T_Sensing, L340)",
                     'family': 'sensing',
                     'desc': "Permittivity against temperature while an "
                             "external ramp warms or cools the sample. The "
                             "Lakeshore 340 is only read."},
                    {'label': "Dielectric Temp. Scan (T Sensing, CC34)",
                     'key': "LCR Temp. Scan (T_Sensing, CC34)",
                     'family': 'sensing', 'systems': ('mfp', 'ln2'),
                     'desc': "The same passive scan with the Cryo-con 34 as "
                             "the thermometer. This is the hardened version: "
                             "it reconnects by itself and writes every point "
                             "to disk as it goes."},
                    {'label': "Dielectric Temp. Scan (T Control)",
                     'key': "LCR Temp. Scan (T_Control)", 'family': 'control',
                     'desc': "Setpoint by setpoint: the dielectric response "
                             "is measured once each Lakeshore 350 setpoint "
                             "has settled. Every point is stamped with the "
                             "temperature it was actually taken at."},
                    {'label': "Dielectric Temp. Scan (T Control, L340)",
                     'key': "LCR Temp. Scan (T_Control, L340)",
                     'family': 'control', 'systems': ('ccr', 'ln2'),
                     'desc': "Setpoint by setpoint: the dielectric response "
                             "is measured once each Lakeshore 340 setpoint "
                             "has settled."},
                    {'label': "Temp. Step Freq. Scan (CCR, Lakeshore 350 + 340)",
                     'key': "LCR Temp. Step Freq. Scan (CCR)",
                     'family': 'control',
                     'systems': ('ccr',), 'controllers': ('ls350', 'ls340'),
                     'desc': "Each CCR setpoint is held while a full E4980A "
                             "frequency sweep is run. The Lakeshore 350 "
                             "heats with Output 2 at the lowest "
                             "temperatures and hands over to Output 1; the "
                             "Lakeshore 340 logs sensors A and B. "
                             "Experimental, not yet run on the hardware."},
                    {'label': "Temp. Step Freq. Scan (T Control)",
                     'key': "LCR Temp. Step Freq. Scan (T_Control)",
                     'family': 'control',
                     'desc': "Each Lakeshore 350 setpoint is held while a "
                             "full frequency sweep is run, then the next "
                             "setpoint is taken. Stand-alone, no PPMS "
                             "involved."},
                    {'label': "Temp. Step Freq. Scan (T Control, L340)",
                     'key': "LCR Temp. Step Freq. Scan (T_Control, L340)",
                     'family': 'control', 'systems': ('ccr', 'ln2'),
                     'desc': "Each Lakeshore 340 setpoint is held while a "
                             "full frequency sweep is run."},
                    {'label': "C-V Measurement", 'key': "LCR C-V Measurement",
                     'family': None,
                     'desc': "Capacitance against DC bias at a fixed "
                             "frequency, for ferroelectric butterfly loops, "
                             "depletion profiling and tunability."},
                    {'label': "Dielectric Time Scan (continuous)",
                     'key': "LCR Time Scan (Continuous)", 'family': None,
                     # Fixed-T in form, but temperature comes from the PPMS
                     # log afterwards: only meaningful on the MFP / PPMS.
                     'systems': ('mfp',),
                     'desc': "The frequency list swept over and over from "
                             "Start to Stop, every point time-stamped. No "
                             "thermometer: temperature is matched later "
                             "from the PPMS log."},
                    {'label': "Field Step Freq. Scan (PPMS, manual H)",
                     'key': "LCR Field Step Freq. Scan (PPMS, manual H)",
                     'family': 'sensing', 'systems': ('mfp',),
                     # One script, either thermometer: picked in its form.
                     'controllers': ('ls350', 'cc34'),
                     'desc': "Magnetic-field-dependent dielectric scan. You "
                             "set T and H by hand on the PPMS; pick the field "
                             "in the list and press Measure for one E4980A "
                             "sweep per field, one file per field. The "
                             "Lakeshore 350 or Cryo-con 34 is only read."},
                    {'label': "PPMS Sync Freq. Scan (T Sensing, L350)",
                     'key': "PPMS Sync Freq. Scan", 'family': 'sensing',
                     'systems': ('mfp',),
                     'desc': "Waits for the PPMS to hold a plateau, runs a "
                             "full frequency sweep there, then waits for the "
                             "next one. Gives a clean grid in frequency and "
                             "temperature."},
                    {'label': "PPMS Sync Freq. Scan (T Sensing, L340)",
                     'key': "PPMS Sync Freq. Scan (L340)", 'family': 'sensing',
                     'systems': ('mfp',),
                     'desc': "The same plateau-synchronised frequency scan "
                             "with the Lakeshore 340 as the thermometer."},
                    {'label': "PPMS Sync Freq. Scan (T Sensing, CC34)",
                     'key': "PPMS Sync Freq. Scan (CC34)", 'family': 'sensing',
                     'systems': ('mfp',),
                     'desc': "The same plateau-synchronised frequency scan "
                             "with the Cryo-con 34 as the thermometer."},
                    {'label': "PPMS Dielectric Master (L350)",
                     'key': "PPMS Dielectric Master", 'family': 'master',
                     'systems': ('mfp',),
                     'desc': "Temperature scans and frequency scans in one "
                             "run, following a written sequence, with field "
                             "tags and per-run cooldowns. For an overnight "
                             "PPMS campaign."},
                    {'label': "PPMS Dielectric Master (L340)",
                     'key': "PPMS Dielectric Master (L340)", 'family': 'master',
                     'systems': ('mfp',),
                     'desc': "The same master sequence with the Lakeshore 340 "
                             "as the thermometer."},
                    {'label': "PPMS Dielectric Master (CC34)",
                     'key': "PPMS Dielectric Master (CC34)", 'family': 'master',
                     'systems': ('mfp',),
                     'desc': "The same master sequence with the Cryo-con 34 "
                             "as the thermometer."},
                ],
            },
        ],
    },
    {
        'category': "Pyroelectric",
        'desc': "The current a poled sample releases as its temperature "
                "changes, measured down to the fA range. Integrating it "
                "gives the released charge, and from that the remanent "
                "polarisation and the depolarisation (TSDC) peaks that mark "
                "a ferroelectric transition or Curie temperature.",
        'modules': [
            {
                'name': "Pyroelectric / TSDC Current",
                # The electrometer bench may use the Cryo-con 34, but no CC34
                # twin of these two scripts is written yet.
                'desc': "Keithley 6517B electrometer reading the sample "
                        "current at zero bias while the temperature ramps. "
                        "Pole the sample first with the same instrument's "
                        "voltage source. Proper shielding matters at these "
                        "currents.",
                'instruments': ["Keithley 6517B", "Lakeshore 350",
                                "Lakeshore 340"],
                'protocols': [
                    # T Control, not untyped: the script sets the Lakeshore
                    # 350 start point and drives it with SETP/RAMP to the end
                    # temperature while it reads the current.
                    {'label': "Pyroelectric Current vs. T",
                     'key': "Pyroelectric Current", 'family': 'control',
                     'desc': "The measurement itself: depolarisation current "
                             "against temperature during a linear ramp that "
                             "the module drives on the Lakeshore 350."},
                    {'label': "Pyroelectric Current vs. T (Lakeshore 340)",
                     'key': "Pyroelectric Current (L340)", 'family': 'control',
                     'systems': ('ccr', 'ln2'),
                     'desc': "The same depolarisation-current ramp on the "
                             "CCR or LN2 probe, driven on a Lakeshore 340."},
                    {'label': "Voltage Polling (Bias / Poling)",
                     'key': "K6517B Polling (Bias)", 'family': None,
                     'desc': "Hold a poling voltage on the sample. Run this "
                             "before the pyroelectric scan."},
                ],
            },
        ],
    },
]

# The temperature controllers, which are what distinguishes one protocol
# from the next within a module: an I-V sweep uses neither, a T Control scan
# drives the Lakeshore, a T Sensing scan reads whichever one its script names.
TEMPERATURE_CHIPS = ("Lakeshore 350", "Lakeshore 340", "Cryocon 34")


# -----------------------------------------------------------------------------
#  System Under Use (Quick Select filter)
# -----------------------------------------------------------------------------
# The lab has three cryogenic rigs, and each one can run only some of the
# Quick Select protocols:
#
#   CCR        closed-cycle refrigerator, 4-350 K (startup default). Driven
#              by a Lakeshore 350 and/or a Lakeshore 340 (default: both).
#   MFP / PPMS the multifunctional probe in the PPMS. The PPMS drives the
#              temperature, so nothing here may: T Sensing and PPMS
#              sequences across Cryo-con 34 (default), Lakeshore 350 and
#              Lakeshore 340.
#   LN2 probe  liquid-nitrogen dipstick, 77-350 K. Standard single-heater
#              T Control and passive T Sensing across Lakeshore 340
#              (default), Lakeshore 350 and Cryo-con 34 (no PPMS, no
#              CCR-only dual-heater / dual-sensor modules).
#   All        every module and every controller (empty controller filter by
#              default).
#
# Fixed-temperature work (I-V, C-V, frequency scans, direct control,
# calibration) runs on every rig regardless of controller. Advanced Options
# is never filtered: it is the full list on purpose.
SYSTEM_IDS = ('ccr', 'mfp', 'ln2')

# Temperature controller ids a protocol's 'controllers' tag may name, and
# the status-strip chip each one lights.
CONTROLLER_CHIPS = {
    'ls350': "Lakeshore 350",
    'ls340': "Lakeshore 340",
    'cc34': "Cryocon 34",
}
CONTROLLER_IDS = tuple(CONTROLLER_CHIPS)

# Controller filter choices. '' (empty) means no controller filter at all
# (the default for All Systems, and an option on MFP and LN2).
CONTROLLER_PROFILES = (
    {'id': '', 'label': "All Controllers",
     'controllers': CONTROLLER_IDS},
    {'id': 'ls350_340', 'label': "Lake Shore 350 & 340",
     'controllers': ('ls350', 'ls340')},
    {'id': 'ls350', 'label': "Lake Shore 350",
     'controllers': ('ls350',)},
    {'id': 'ls340', 'label': "Lake Shore 340",
     'controllers': ('ls340',)},
    {'id': 'cc34', 'label': "Cryo-con 34",
     'controllers': ('cc34',)},
)

SYSTEM_PROFILES = (
    {'id': 'ccr', 'label': "CCR — Closed-Cycle Refrigerator",
     'title': "CCR (Closed-Cycle Refrigerator, 4–350 K)",
     'range': "4–350 K",
     'default_controller': 'ls350_340',
     'controller_choices': ('ls350_340', 'ls350', 'ls340')},
    {'id': 'mfp', 'label': "Multifunctional Probe (MFP / PPMS)",
     'title': "Multifunctional Probe (MFP / PPMS)",
     'range': "PPMS drives T",
     'default_controller': 'cc34',
     'controller_choices': ('cc34', 'ls350', 'ls340', '')},
    {'id': 'ln2', 'label': "LN2 Probe",
     'title': "LN2 Probe (77–350 K)",
     'range': "77–350 K",
     'default_controller': 'ls340',
     'controller_choices': ('ls340', 'ls350', 'cc34', '')},
    {'id': 'all', 'label': "All Systems",
     'title': "All systems",
     'range': "Every module",
     'default_controller': '',
     'controller_choices': ('', 'ls350', 'ls340', 'cc34')},
)

DEFAULT_SYSTEM_SELECTION = {'system': 'ccr', 'controller': 'ls350_340'}

# The rig and controller last chosen on this PC. Written only when somebody
# changes a selector, never at startup; ignored by git (lab-PC state).
SYSTEM_CONFIG_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "launcher_system.json")

_SYSTEM_BY_ID = {p['id']: p for p in SYSTEM_PROFILES}
_CONTROLLER_BY_ID = {c['id']: c for c in CONTROLLER_PROFILES}


def default_controller_for(system_id):
    """Default temperature-controller filter for one rig."""
    profile = _SYSTEM_BY_ID.get(system_id, _SYSTEM_BY_ID['ccr'])
    return profile['default_controller']


def controller_choices_for(system_id):
    """Valid temperature-controller filter dicts for one rig, in menu order."""
    profile = _SYSTEM_BY_ID.get(system_id, _SYSTEM_BY_ID['ccr'])
    return [_CONTROLLER_BY_ID[cid] for cid in profile['controller_choices']]


def load_system_selection(path=None):
    """The saved System Under Use and controller choice. Never raises.

    Returns {'system': <SYSTEM_PROFILES id>, 'controller': <valid id for that
    system>}. A missing, unreadable or corrupt file falls back to CCR and its
    default controller ('ls350_340'); a saved controller not allowed for the
    saved system falls back to that system's default controller.
    """
    path = path or SYSTEM_CONFIG_FILE
    out = dict(DEFAULT_SYSTEM_SELECTION)
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception:
        return out
    if not isinstance(data, dict):
        return out
    system = data.get('system')
    if isinstance(system, str) and system in _SYSTEM_BY_ID:
        out['system'] = system
    profile = _SYSTEM_BY_ID[out['system']]
    out['controller'] = profile['default_controller']
    ctrl = data.get('controller')
    if isinstance(ctrl, str) and ctrl in profile['controller_choices']:
        out['controller'] = ctrl
    return out


def save_system_selection(system_id, controller=None, path=None):
    """Remember the System Under Use and controller choice. Never raises.

    Returns True on success, False on an unknown system / disallowed
    controller or an unwritable path.
    """
    if system_id not in _SYSTEM_BY_ID:
        return False
    profile = _SYSTEM_BY_ID[system_id]
    if controller is None:
        controller = profile['default_controller']
    if controller not in profile['controller_choices']:
        return False
    path = path or SYSTEM_CONFIG_FILE
    try:
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({
                "_comment": "System Under Use and temperature controller last "
                            "chosen on the PICA launcher's Quick Select "
                            "screen. system: one of "
                            + ", ".join(p['id'] for p in SYSTEM_PROFILES)
                            + ". Safe to delete.",
                "system": system_id,
                "controller": controller,
            }, fh, indent=2)
        return True
    except Exception:
        return False


# -----------------------------------------------------------------------------
#  Recently used modules (the "Recently used" list on the main window's rail)
# -----------------------------------------------------------------------------
# The last few programs launched from this PC, newest first, so a measurement
# run every day is one click away. Kept in pica/local_data/, the folder for
# files that belong to one lab PC and never to the repository (gitignored as
# a whole): this list now, further launcher state and diagnostic scratch
# files later. The folder is made on the first save.
#
# Nothing depends on the file. Missing, unreadable, corrupt or hand-edited:
# it reads as an empty list and the rail section simply stays hidden. An
# entry naming a program that no longer exists is dropped. A folder that
# cannot be written (a read-only install) means the list is not remembered;
# the launch itself never fails because of it. Writes go to a temporary file
# that then replaces the old one, so a crash mid-save cannot leave half a
# file behind.
RECENT_FILE = os.path.join(LOCAL_DATA_DIR, "recent_modules.json")
RECENT_KEEP = 8         # entries kept in the file
RECENT_SHOWN = 8        # entries shown in the scrollable rail list
_RECENT_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"


def load_recent(path=None, valid_keys=None):
    """[{'key': ..., 'time': datetime}, ...], newest first. Never raises.

    valid_keys: when given, entries for any other key are dropped (a module
    renamed or removed since it was last launched).
    """
    path = path or RECENT_FILE
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception:
        return []
    items = data.get('recent') if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            continue
        key, stamp = item.get('key'), item.get('time')
        if not isinstance(key, str):
            continue
        key = canonical_key(key)    # a module renamed since it was launched
        if key in seen:
            continue
        if valid_keys is not None and key not in valid_keys:
            continue
        try:
            when = datetime.strptime(stamp, _RECENT_TIME_FORMAT)
        except Exception:
            continue
        seen.add(key)
        out.append({'key': key, 'time': when})
        if len(out) >= RECENT_KEEP:
            break
    return out


def save_recent(entries, path=None):
    """Write the list (newest first). Never raises; True on success."""
    path = path or RECENT_FILE
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump({
                "_comment": "Programs last launched from the PICA launcher on "
                            "this PC, newest first. Safe to delete.",
                "recent": [{'key': e['key'],
                            'time': e['time'].strftime(_RECENT_TIME_FORMAT)}
                           for e in entries[:RECENT_KEEP]],
            }, fh, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        return False


def record_recent(key, path=None, now=None, valid_keys=None):
    """Put `key` at the top of the list and save it. Returns the new list.

    Never raises: an unwritable file still returns the list as it would be.
    """
    now = (now or datetime.now()).replace(microsecond=0)
    entries = [e for e in load_recent(path, valid_keys) if e['key'] != key]
    entries.insert(0, {'key': key, 'time': now})
    entries = entries[:RECENT_KEEP]
    save_recent(entries, path)
    return entries


def recent_when(then, now=None):
    """'just now', '5 min ago', '3 h ago', 'yesterday', '4 days ago', '12 Dec'."""
    now = now or datetime.now()
    seconds = (now - then).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    days = (now.date() - then.date()).days
    if days == 0:
        return f"{int(seconds // 3600)} h ago"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    return f"{then.day} {then.strftime('%b')}"


def catalog_editions(catalog=None):
    """SCRIPT_PATHS key -> (category, edition) for every catalogue program."""
    out = {}
    for cat in (catalog if catalog is not None else CATALOG):
        for row in measurement_rows(cat):
            for ed in row['editions']:
                if not ed.get('setting'):
                    out[ed['key']] = (cat, ed)
    return out


def protocol_systems(proto):
    """The rigs a Quick Select protocol runs on, as a tuple of SYSTEM_IDS.

    An explicit 'systems' tag wins. Otherwise the family decides: a fixed-T
    protocol (family None) and a passive T Sensing scan run anywhere, a
    T Control scan needs a heater the launcher may drive (CCR, LN2 probe --
    never the PPMS), and a master sequence is a PPMS sequence.
    """
    explicit = proto.get('systems')
    if explicit is not None:
        return tuple(explicit)
    family = proto.get('family')
    if family == 'control':
        return ('ccr', 'ln2')
    if family == 'master':
        return ('mfp',)
    return SYSTEM_IDS


def protocol_controllers(proto):
    """The thermometers a protocol reads, as a tuple of CONTROLLER_IDS.

    () for a protocol with no temperature dimension. An explicit
    'controllers' tag wins (a script that offers either thermometer in its
    own form); otherwise the script key names it, as it does for every
    Cryo-con and Lakeshore 340 variant.
    """
    explicit = proto.get('controllers')
    if explicit is not None:
        return tuple(explicit)
    if not proto.get('family'):
        return ()
    key = proto['key'].upper()
    if "CC34" in key or "CRYOCON" in key:
        return ('cc34',)
    if "L340" in key or "LAKESHORE 340" in key:
        return ('ls340',)
    return ('ls350',)


def protocol_matches_system(proto, system_id='ccr', controller=None):
    """True if a Quick Select protocol belongs on the given rig and controller.

    'all' matches every rig. `controller` None uses the rig's default; ''
    (empty) applies no controller filter. Fixed-T protocols (no thermometer)
    match every controller.
    """
    if controller is None:
        controller = default_controller_for(system_id) if system_id in _SYSTEM_BY_ID else ''
    if system_id != 'all' and system_id in _SYSTEM_BY_ID:
        if system_id not in protocol_systems(proto):
            return False
    if controller and controller in _CONTROLLER_BY_ID:
        allowed = _CONTROLLER_BY_ID[controller]['controllers']
        ctrls = protocol_controllers(proto)
        if ctrls and not (set(ctrls) & set(allowed)):
            return False
    return True


_EDITION_CONTROLLERS = {
    'L350': ('ls350',), 'L340': ('ls340',), 'CC34': ('cc34',),
    'L350+L340': ('ls350', 'ls340'), 'L350/L340': ('ls350', 'ls340'),
}


def edition_runs_on(edition, system_id, controller=None, quick_protos=None):
    """True if an Advanced Options edition can run on a rig and controller.

    The same rules as Quick Select (protocol_matches_system). A program that
    Quick Select lists is judged by its own protocol entry, explicit
    'systems' tags and all; any other is judged by its role: fixed-T and
    read-only programs run anywhere, Controls T on the CCR and LN2 probe,
    Master on the PPMS, the CCR programs on the CCR only.
    """
    proto = (quick_protos or {}).get(edition['key'])
    if proto is None:
        mode = edition.get('mode')
        proto = {'key': edition['key'],
                 'family': mode if mode in ('sensing', 'control', 'master') else None,
                 'controllers': _EDITION_CONTROLLERS.get(edition.get('controller'), ())}
        if mode == 'ccr':
            proto['family'] = 'control'
            proto['systems'] = ('ccr',)
    return protocol_matches_system(proto, system_id, controller)


def quick_protocols_by_key(catalog=None):
    """SCRIPT_PATHS key -> its Quick Select protocol entry."""
    out = {}
    for cat in (catalog if catalog is not None else QUICK_CATALOG):
        for module in cat['modules']:
            for proto in module['protocols']:
                out.setdefault(proto['key'], proto)
    return out


def filter_quick_catalog(catalog=None, system_id='ccr', controller=None):
    """QUICK_CATALOG narrowed to one rig and controller.

    Returns new category and module dicts (the protocol dicts are shared,
    never changed), so the caller may hold on to it while the catalogue
    itself stays untouched. A module whose protocols all filter away is
    dropped; a module that never had any (a planned analyser, such as the
    E4991B) is kept, since it is not tied to a rig. A category left with no
    modules is dropped.

    When CCR is selected and a module offers CCR-dedicated protocols
    (systems == ('ccr',)), those protocols are placed directly below fixed-T
    protocols (such as I-V sweeps) and ahead of single-controller scans.
    """
    if catalog is None:
        catalog = QUICK_CATALOG
    out = []
    for cat in catalog:
        modules = []
        for module in cat['modules']:
            protos = [p for p in module['protocols']
                      if protocol_matches_system(p, system_id, controller)]
            if module['protocols'] and not protos:
                continue
            if system_id == 'ccr' and any(
                    protocol_systems(p) == ('ccr',) for p in protos):
                def _ccr_order(p):
                    lbl = (p.get('label') or '').lower()
                    is_primary_fixed = (
                        p.get('family') is None
                        and not protocol_controllers(p)
                        and ('i-v' in lbl or 'frequency scan' in lbl)
                    )
                    if is_primary_fixed:
                        return 0
                    if protocol_systems(p) == ('ccr',):
                        if p.get('family') == 'sensing':
                            return 1
                        if p.get('family') == 'control' and 'step freq' not in lbl:
                            return 2
                        return 3
                    return 3
                protos.sort(key=_ccr_order)
            m = dict(module)
            m['protocols'] = protos
            modules.append(m)
        if modules:
            c = dict(cat)
            c['modules'] = modules
            out.append(c)
    return out


def _system_summary(system_id, n_protocols, controller=None):
    """One line describing the rig, its controller and the protocol count."""
    profile = _SYSTEM_BY_ID.get(system_id, _SYSTEM_BY_ID['ccr'])
    if controller is None:
        controller = profile['default_controller']
    ctrl = _CONTROLLER_BY_ID.get(controller, _CONTROLLER_BY_ID[''])
    noun = "protocol" if n_protocols == 1 else "protocols"
    return (f"{profile['title']} — {ctrl['label']} · "
            f"{n_protocols} {noun} available")


def _system_trigger_label(system_id):
    """The bold hero title shown inside the System Under Use switcher."""
    profile = _SYSTEM_BY_ID.get(system_id, _SYSTEM_BY_ID['ccr'])
    return profile['label']


def _controller_trigger_label(controller):
    """Label shown in the quiet inline temperature-controller picker."""
    ctrl = _CONTROLLER_BY_ID.get(controller, _CONTROLLER_BY_ID[''])
    return ctrl['label']


def _system_menu_choices():
    """The 4 pure system entries for the System Under Use popup menu."""
    return [{'system': p['id'], 'label': p['label']} for p in SYSTEM_PROFILES]


def _protocol_instruments(module, proto, controller=''):
    """The instruments one protocol actually talks to.

    Derived from the module's list rather than written out thirty times: the
    module names the hardware, and which thermometer (if any) is in play is
    already stated unambiguously by the protocol itself -- 'CC34' in the
    script key for the Cryo-con variants, 'L340' for the Lakeshore 340 ones,
    or an explicit 'controllers' tag for a script that offers either (see
    protocol_controllers). When `controller` narrows a multi-thermometer
    script (such as Field Step Freq. Scan), only the active thermometer's
    chip is lit.
    """
    names = list(module['instruments'])
    ctrls = protocol_controllers(proto)
    if not ctrls:
        # No temperature dimension at all -- an I-V or fixed-T sweep.
        return [n for n in names if n not in TEMPERATURE_CHIPS]
    if controller and controller in _CONTROLLER_BY_ID:
        allowed = _CONTROLLER_BY_ID[controller]['controllers']
        narrowed = [c for c in ctrls if c in allowed]
        if narrowed:
            ctrls = narrowed
    keep = {CONTROLLER_CHIPS[c] for c in ctrls}
    return [n for n in names if n not in TEMPERATURE_CHIPS or n in keep]


def _quick_instruments(cat, module=None, proto=None, controller=''):
    """Chips for a Quick Select choice, from its (filtered) protocols.

    A protocol counts what it talks to; a module counts what its protocols
    talk to (its own list when it has none yet, a planned module); a category
    counts its modules. Given a filtered catalogue, a thermometer no visible
    protocol uses never shows up.
    """
    if module is not None and proto is not None:
        return set(_protocol_instruments(module, proto, controller))
    modules = [module] if module is not None else cat['modules']
    names = set()
    for m in modules:
        if not m['protocols']:
            names |= set(m['instruments'])
        for p in m['protocols']:
            names |= set(_protocol_instruments(m, p, controller))
    return names


def _run_legacy_launcher():
    """Target for a spawned process: run the classic v1 launcher."""
    from pica.main import main as legacy_main
    legacy_main()


class _OverlayPopup:
    """Non-blocking Tk dropdown overlay placed inside the owner's toplevel.

    Unlike tk.Menu.tk_popup (which enters Win32's modal TrackPopupMenu loop
    and swallows every global keyboard shortcut such as Ctrl+F), a placed
    Frame inside the toplevel keeps Tk's event loop live: pressing Ctrl+F,
    Ctrl+Shift+A, Ctrl+U or any other shortcut works immediately even while a
    dropdown box is open.
    """

    _active = None

    def __init__(self, anchor, items, font, colours, on_close=None):
        self.anchor = anchor
        self.top = anchor.winfo_toplevel()
        self._on_close = on_close
        self._c = colours
        self._rows = []
        self._selectable = []
        self._idx = -1
        # Where the pointer rested when the popup opened. Windows can post a
        # synthetic mouse-move when a window appears under the cursor, so
        # hover events at this exact spot are ignored until it really moves.
        try:
            self._rest_pointer = self.top.winfo_pointerxy()
        except tk.TclError:
            self._rest_pointer = None

        frame = tk.Frame(
            self.top, bg=colours['field'], highlightthickness=1,
            highlightbackground=colours.get('border_strong', colours['border']),
            highlightcolor=colours['accent'], bd=0,
        )
        self.frame = frame

        for item in items:
            if item is None:
                tk.Frame(frame, bg=colours['border'], height=1).pack(
                    fill='x', padx=6, pady=3)
                continue
            label, callback = item
            if callback is None:
                tk.Label(
                    frame, text=label, font=font, bg=colours['field'],
                    fg=colours['faint'], anchor='w', padx=10, pady=3,
                ).pack(fill='x')
                continue
            row = tk.Label(
                frame, text=label, font=font, bg=colours['field'],
                fg=colours['text'], anchor='w', padx=10, pady=4,
                cursor='hand2',
            )
            row.pack(fill='x')
            sel_pos = len(self._selectable)
            self._selectable.append((row, callback))
            self._rows.append(row)
            # Hover on <Motion>, not <Enter>: a popup opening under a resting
            # pointer gets an <Enter> with no mouse movement, which stole the
            # keyboard highlight from the current item (Windows CI, 7ca9036).
            row.bind("<Motion>", lambda e, p=sel_pos: self._hover(e, p))
            row.bind("<Button-1>", lambda _e, p=sel_pos: self._invoke(p))

        frame.bind("<Down>", lambda _e: self._move(+1))
        frame.bind("<Up>", lambda _e: self._move(-1))
        frame.bind("<Return>", lambda _e: self._invoke_current())
        frame.bind("<KP_Enter>", lambda _e: self._invoke_current())
        frame.bind("<space>", lambda _e: self._invoke_current())
        frame.bind("<Escape>", lambda _e: self._escape())
        frame.bind("<FocusOut>", lambda _e: self._focus_out())

        self._bind_toplevel(self.top)
        self._place()
        try:
            self._top_geom = (self.top.winfo_x(), self.top.winfo_y(),
                              self.top.winfo_width(), self.top.winfo_height())
        except tk.TclError:
            self._top_geom = None

    @classmethod
    def _bind_toplevel(cls, top):
        if getattr(top, '_pica_overlay_bound', False):
            return
        top._pica_overlay_bound = True
        top.bind("<Button-1>", cls._on_top_click, add='+')
        top.bind("<Configure>", cls._on_top_configure, add='+')

    @classmethod
    def _on_top_click(cls, event):
        active = cls._active
        if active is None:
            return
        if cls._inside(event.widget, active.frame):
            return
        cls.close_active(restore_focus=False)

    @classmethod
    def _on_top_configure(cls, event):
        active = cls._active
        if active is not None and event.widget is active.top:
            geom = (getattr(event, 'x', None), getattr(event, 'y', None),
                    getattr(event, 'width', None), getattr(event, 'height', None))
            if active._top_geom is not None and geom == active._top_geom:
                return
            cls.close_active(restore_focus=False)

    @staticmethod
    def _inside(widget, container):
        if widget is None or container is None:
            return False
        try:
            path, root = str(widget), str(container)
        except tk.TclError:
            return False
        return path == root or path.startswith(root + ".")

    @classmethod
    def is_open_for(cls, anchor):
        return cls._active is not None and cls._active.anchor is anchor

    @classmethod
    def show(cls, anchor, items, font, colours, initial=0, on_close=None):
        """Open a dropdown overlay under `anchor`, closing any previous one."""
        cls.close_active(restore_focus=False)
        if not items:
            return None
        popup = cls(anchor, items, font, colours, on_close=on_close)
        cls._active = popup
        if popup._selectable:
            start = initial if 0 <= initial < len(popup._selectable) else 0
            popup._highlight(start)
        try:
            popup.frame.focus_set()
        except tk.TclError:
            pass
        return popup

    @classmethod
    def close_active(cls, restore_focus=True):
        active = cls._active
        if active is None:
            return False
        cls._active = None
        anchor = active.anchor
        on_close = active._on_close
        try:
            if active.frame.winfo_exists():
                active.frame.destroy()
        except tk.TclError:
            pass
        if on_close is not None:
            try:
                on_close()
            except Exception:
                pass
        if restore_focus and anchor is not None:
            try:
                if anchor.winfo_exists():
                    anchor.focus_set()
            except tk.TclError:
                pass
        return True

    def _place(self):
        top = self.top
        anchor = self.anchor
        try:
            top.update_idletasks()
            top_w = max(1, top.winfo_width())
            top_h = max(1, top.winfo_height())
            ax = anchor.winfo_rootx() - top.winfo_rootx()
            ay = anchor.winfo_rooty() - top.winfo_rooty()
            aw = max(1, anchor.winfo_width())
            ah = max(1, anchor.winfo_height())
            pw = max(aw, self.frame.winfo_reqwidth())
            ph = self.frame.winfo_reqheight()
            pw = min(pw, max(120, top_w - 16))
            x = max(8, min(ax, top_w - pw - 8))
            y = ay + ah
            if y + ph > top_h - 8 and ay - ph >= 8:
                y = ay - ph
            self.frame.place(x=x, y=y, width=pw)
            self.frame.lift()
        except tk.TclError:
            pass

    def _highlight(self, pos):
        if not (0 <= pos < len(self._selectable)):
            return
        if self._idx == pos:
            return
        c = self._c
        if 0 <= self._idx < len(self._selectable):
            old_row, _ = self._selectable[self._idx]
            try:
                old_row.configure(bg=c['field'], fg=c['text'])
            except tk.TclError:
                pass
        self._idx = pos
        row, _ = self._selectable[pos]
        try:
            row.configure(bg=c['accent'], fg=c['light'])
        except tk.TclError:
            pass

    def _hover(self, event, pos):
        rest = self._rest_pointer
        if rest is not None:
            if (event.x_root, event.y_root) == tuple(rest):
                return
            self._rest_pointer = None
        self._highlight(pos)

    def _move(self, delta):
        if not self._selectable:
            return "break"
        nxt = (self._idx + delta) % len(self._selectable)
        self._highlight(nxt)
        return "break"

    def _invoke_current(self):
        if 0 <= self._idx < len(self._selectable):
            return self._invoke(self._idx)
        return "break"

    def _invoke(self, pos):
        if not (0 <= pos < len(self._selectable)):
            return "break"
        _row, callback = self._selectable[pos]
        _OverlayPopup.close_active(restore_focus=True)
        callback()
        return "break"

    def _escape(self):
        _OverlayPopup.close_active(restore_focus=True)
        return "break"

    def _focus_out(self):
        top = self.top
        try:
            top.after_idle(self._close_if_focus_left)
        except tk.TclError:
            pass

    def _close_if_focus_left(self):
        if _OverlayPopup._active is not self:
            return
        try:
            focused = self.top.focus_get()
        except (tk.TclError, KeyError):
            return
        if focused is None or self._inside(focused, self.frame):
            return
        _OverlayPopup.close_active(restore_focus=False)


class WrapDropdown(tk.Frame):
    """A Quick Select dropdown whose text wraps instead of being cut off.

    A ttk.Combobox shows one line, and its popup list is exactly as wide as
    the box, so a long name such as "Broadband Dielectric Spectroscopy
    (3 µHz – 20 MHz)" lost its tail in both places. Here the box is two lines
    tall and wraps to its own width, and the list is a non-blocking overlay
    that sizes itself to the longest entry without blocking Ctrl+F or other
    launcher shortcuts.

    It answers to the part of the Combobox interface the launcher uses --
    current(), current(i), get(), config(state=..., values=...) and the
    <<ComboboxSelected>> event -- so the selection handlers are unchanged.
    state is 'readonly' (usable) or 'disabled'.
    """

    LINES = 2

    def __init__(self, parent, textvariable, values=(), state='readonly',
                 font=None, colours=None):
        c = colours
        self._highlight = False
        self._hovered = False
        super().__init__(parent, bg=c['field'], takefocus=1,
                         highlightthickness=1, highlightcolor=c['accent'],
                         highlightbackground=c['border'], cursor='hand2')
        self._var = textvariable
        self._values = list(values)
        self._state = state
        self._font = font
        self._c = c
        self._label = tk.Label(self, textvariable=textvariable, font=font,
                               bg=c['field'], fg=c['text'], anchor='w',
                               justify='left', height=self.LINES,
                               padx=10, pady=4)
        self._label.pack(side='left', fill='both', expand=True)
        self._arrow = tk.Label(self, text="▾", font=font, bg=c['field'],
                               fg=c['dim'], padx=8)
        self._arrow.pack(side='right', fill='y')
        # Wrap to whatever width the column gives the box.
        self._wrap = 0
        self._label.bind("<Configure>", self._rewrap)
        # Kept for backwards compatibility with inspection tests; the live
        # popup uses _OverlayPopup so global shortcuts (Ctrl+F) stay active.
        self._menu = tk.Menu(self, tearoff=0, font=font, bg=c['field'],
                             fg=c['text'], activebackground=c['accent'],
                             activeforeground=c['light'], relief='flat', bd=1)
        # The whole box is the click target, and it lights up under the
        # pointer so a click visibly lands.
        for w in (self, self._label, self._arrow):
            w.bind("<Button-1>", self._open)
            w.bind("<Enter>", lambda e: self._hover(True))
            w.bind("<Leave>", lambda e: self._hover(False))
        for key in ("<Return>", "<space>", "<Down>", "<Alt-Down>"):
            self.bind(key, self._open)
        self._paint()

    # --- the Combobox-compatible part -------------------------------------
    def current(self, index=None):
        if index is None:
            try:
                return self._values.index(self._var.get())
            except ValueError:
                return -1
        self._var.set(self._values[index])
        return index

    def get(self):
        return self._var.get()

    def configure(self, cnf=None, **kw):
        if 'values' in kw:
            self._values = list(kw.pop('values'))
        if 'state' in kw:
            self._state = kw.pop('state')
            self._paint()
        if cnf or kw:
            return super().configure(cnf, **kw)
        return None

    config = configure

    def cget(self, key):
        if key == 'values':
            return tuple(self._values)
        if key == 'state':
            return self._state
        return super().cget(key)

    # --- internals ---------------------------------------------------------
    def set_highlight(self, on):
        """Subtly accent the border when this dropdown is the active next step."""
        flag = bool(on)
        if flag != getattr(self, '_highlight', False):
            self._highlight = flag
            self._paint()

    def _paint(self):
        on = self._state != 'disabled'
        c = self._c
        field_bg = (c['field'] if on
                    else c.get('field_disabled', c['field']))
        if on and (getattr(self, '_hovered', False)
                   or getattr(self, '_highlight', False)):
            border = c['accent']
        elif on:
            border = c.get('border_active', c['border'])
        else:
            border = c.get('border_disabled', c['border'])
        self.config(bg=field_bg, highlightbackground=border)
        self._label.config(bg=field_bg,
                           fg=c['text'] if on else c['faint'])
        self._arrow.config(bg=field_bg,
                           fg=c['dim'] if on else c['faint'])
        cursor = 'hand2' if on else ''
        for w in (self, self._label, self._arrow):
            w.config(cursor=cursor)

    def _rewrap(self, event):
        wrap = max(60, event.width - 24)
        if wrap != self._wrap:
            self._wrap = wrap
            self._label.config(wraplength=wrap)

    def _hover(self, inside):
        self._hovered = bool(inside) and self._state != 'disabled'
        self._paint()

    def _open(self, _event=None):
        if self._state == 'disabled' or not self._values:
            return "break"
        if _OverlayPopup.is_open_for(self):
            _OverlayPopup.close_active(restore_focus=True)
            return "break"
        self.focus_set()
        chosen = self.current()
        items = [
            (("●  " if i == chosen else "    ") + value,
             lambda i=i: self._pick(i))
            for i, value in enumerate(self._values)
        ]
        _OverlayPopup.show(self, items, self._font, self._c,
                           initial=max(0, chosen))
        return "break"

    def _pick(self, index):
        self.current(index)
        self.event_generate("<<ComboboxSelected>>")


class _ScrollViewport(tk.Frame):
    """Fast native-clipped scrollable viewport (replaces tk.Canvas+create_window).

    On Windows Tk 8.6, hosting hundreds of child widgets inside a Canvas
    window item forces repeated Canvas layout/paint passes (~60x slower than
    a plain Frame). Sliding a placed inner Frame inside a clipping Frame gives
    native Win32 clipping, instant paint and smooth pixel scrolling while
    speaking the yview / yscrollcommand protocol ttk.Scrollbar expects.
    """

    def __init__(self, parent, bg, step=24, yscrollcommand=None,
                 skip_sync=None):
        super().__init__(parent, bg=bg, highlightthickness=0)
        self._step = step
        self._yscrollcommand = yscrollcommand
        self._skip_sync = skip_sync
        self._offset = 0
        self._in_apply = False
        self._last_yview = None
        self.content = tk.Frame(self, bg=bg)
        self.content.place(x=0, y=0, relwidth=1.0)
        self.bind("<Configure>", self._on_configure, add='+')
        self.content.bind("<Configure>", self._on_configure, add='+')

    def _heights(self):
        vh = max(1, self.winfo_height())
        ch = max(1, self.content.winfo_reqheight(), self.content.winfo_height())
        return vh, ch

    def _apply_offset(self, offset):
        if self._in_apply:
            return
        self._in_apply = True
        try:
            vh, ch = self._heights()
            max_off = max(0, ch - vh)
            offset = max(0, min(int(round(offset)), max_off))
            if offset != self._offset:
                self._offset = offset
                self.content.place_configure(y=-offset)
            if self._yscrollcommand is not None:
                if ch <= vh:
                    lo, hi = 0.0, 1.0
                else:
                    lo = self._offset / ch
                    hi = min(1.0, (self._offset + vh) / ch)
                pair = (lo, hi)
                if pair != self._last_yview:
                    self._last_yview = pair
                    try:
                        self._yscrollcommand(lo, hi)
                    except tk.TclError:
                        pass
        finally:
            self._in_apply = False

    def _on_configure(self, _event=None):
        if self._in_apply or (self._skip_sync is not None and self._skip_sync()):
            return
        self._apply_offset(self._offset)

    def sync(self):
        self._last_yview = None
        self._apply_offset(self._offset)

    def yview(self, *args):
        if not args:
            vh, ch = self._heights()
            if ch <= vh:
                return (0.0, 1.0)
            return (self._offset / ch, min(1.0, (self._offset + vh) / ch))
        cmd = args[0]
        if cmd == 'moveto':
            self.yview_moveto(float(args[1]))
        elif cmd == 'scroll':
            self.yview_scroll(int(args[1]), args[2])

    def yview_moveto(self, fraction):
        _vh, ch = self._heights()
        self._apply_offset(float(fraction) * ch)

    def yview_scroll(self, number, what='units'):
        vh, _ch = self._heights()
        if what == 'pages':
            delta = int(number) * max(self._step, int(vh * 0.85))
        else:
            delta = int(number) * self._step
        self._apply_offset(self._offset + delta)


@contextlib.contextmanager
def _freeze_redraw(widget):
    """Suspend Win32 WM_PAINT while batch-building widgets inside `widget`.

    On Windows Tk 8.6, mapping hundreds of child HWNDs inside a visible
    parent triggers per-HWND redraws (~3x slower). Pausing WM_SETREDRAW while
    widgets are created and laid out, then issuing one RedrawWindow at the
    end, speeds up view switches and prevents mid-build flicker. Safe no-op
    off Windows or while `widget` is not yet mapped.
    """
    if sys.platform != "win32" or widget is None:
        yield
        return
    hwnd = None
    try:
        if widget.winfo_exists() and widget.winfo_ismapped():
            hwnd = widget.winfo_id()
    except tk.TclError:
        hwnd = None
    if not hwnd:
        yield
        return
    import ctypes
    user32 = ctypes.windll.user32
    WM_SETREDRAW = 0x000B
    # RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW
    RDW_FLAGS = 0x0001 | 0x0004 | 0x0080 | 0x0100
    user32.SendMessageW(hwnd, WM_SETREDRAW, 0, 0)
    try:
        yield
        try:
            if widget.winfo_exists():
                widget.update_idletasks()
        except tk.TclError:
            pass
    finally:
        try:
            if widget.winfo_exists():
                user32.SendMessageW(hwnd, WM_SETREDRAW, 1, 0)
                user32.RedrawWindow(hwnd, None, None, RDW_FLAGS)
        except Exception:
            pass


class _SearchRowList(_ScrollViewport):
    """Scrollable row-frame results list for the Ctrl+F search overlay.

    Each row carries a clickable module name on the left and a subtle
    outlined Folder button on the right that opens the containing directory
    without launching the module.

    Row widgets are pooled and reused across queries so typing never destroys
    and recreates dozens of Win32 child windows or triggers mid-update layout
    flushes. The Folder pill is packed before the name label and long names
    are ellipsized so the Folder button is never pushed off-screen.
    """

    def __init__(self, parent, *, bg, row_alt, fg, select_bg, select_fg,
                 row_font, folder_icon, icon_font, strip_font,
                 border_color, hover_bg, accent_color,
                 on_select, on_launch, on_folder, on_tooltip,
                 on_hide_tooltip=None,
                 script_paths=None,
                 yscrollcommand=None, max_rows=10, row_height=28):
        super().__init__(parent, bg=bg, step=row_height,
                         yscrollcommand=yscrollcommand)
        self._bg = bg
        self._row_alt = row_alt
        self._fg = fg
        self._select_bg = select_bg
        self._select_fg = select_fg
        self._row_font = row_font
        self._folder_icon = folder_icon
        self._icon_font = icon_font
        self._strip_font = strip_font
        self._border_color = border_color
        self._hover_bg = hover_bg
        self._accent_color = accent_color
        self._on_select = on_select
        self._on_launch = on_launch
        self._on_folder = on_folder
        self._on_tooltip = on_tooltip
        self._on_hide_tooltip = on_hide_tooltip
        self._script_paths = script_paths if script_paths is not None else {}
        self._max_rows = max_rows
        self._row_h = row_height
        self.configure(height=max_rows * row_height)
        self._pool = []
        self.records = []
        self.row_widgets = []
        self.name_labels = []
        self.folder_buttons = []
        self._sel = -1
        self._hover_idx = -1
        self._viewport_w = 0
        self._measure_font = None
        self.bind("<Leave>", lambda _e: self._set_hover(-1), add='+')

    def _get_measure_font(self):
        mf = self._measure_font
        if mf is None:
            try:
                mf = font.Font(root=self, font=self._row_font)
            except tk.TclError:
                mf = None
            self._measure_font = mf
        return mf

    def _format_row_text(self, full_name, has_folder, fbtn=None):
        full = f" {full_name}"
        avail_w = self._viewport_w
        if avail_w <= 1:
            try:
                avail_w = self.winfo_width()
            except tk.TclError:
                avail_w = 0
        if avail_w <= 40:
            return full
        mf = self._get_measure_font()
        if mf is None:
            return full
        fbtn_w = 0
        if has_folder:
            req = 0
            if fbtn is not None:
                try:
                    req = fbtn.winfo_reqwidth()
                except tk.TclError:
                    req = 0
            fbtn_w = max(80, req + 14)
        max_px = max(48, avail_w - fbtn_w - 16)
        try:
            if mf.measure(full) <= max_px:
                return full
            ell = "…"
            if mf.measure(" " + ell) >= max_px:
                return " " + ell
            # When a name ends with a parenthesized edition tag like
            # "(T Control, L350)" or "(CCR Heating, L350 + L340)", prefer
            # middle truncation so sibling editions stay distinguishable on
            # narrow windows.
            if full_name.endswith(")"):
                open_idx = full_name.rfind(" (")
                if open_idx > 4:
                    suffix = full_name[open_idx:]
                    head = full_name[:open_idx]
                    min_mid = f" {head[:3]}{ell}{suffix}"
                    if mf.measure(min_mid) <= max_px:
                        lo, hi = 3, len(head)
                        while lo < hi:
                            mid = (lo + hi + 1) // 2
                            cand = f" {head[:mid].rstrip()}{ell}{suffix}"
                            if mf.measure(cand) <= max_px:
                                lo = mid
                            else:
                                hi = mid - 1
                        return f" {head[:lo].rstrip()}{ell}{suffix}"
            lo, hi = 1, len(full_name)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                cand = f" {full_name[:mid].rstrip()}{ell}"
                if mf.measure(cand) <= max_px:
                    lo = mid
                else:
                    hi = mid - 1
            return f" {full_name[:lo].rstrip()}{ell}"
        except tk.TclError:
            return full

    def set_viewport_width(self, width):
        width = int(width)
        if width <= 1 or width == self._viewport_w:
            return
        self._viewport_w = width
        self._refresh_row_texts()

    def _refresh_row_texts(self):
        for idx in range(len(self.records)):
            slot = self._pool[idx]
            rendered = self._format_row_text(
                slot['full_name'], slot['fbtn_packed'], slot['fbtn'])
            if slot['text'] != rendered:
                slot['text'] = rendered
                try:
                    slot['name'].configure(text=rendered)
                except tk.TclError:
                    pass

    def _on_configure(self, event=None):
        super()._on_configure(event)
        try:
            w = self.winfo_width()
        except tk.TclError:
            return
        if w > 1 and w != self._viewport_w:
            self._viewport_w = w
            self._refresh_row_texts()

    def _heights(self):
        vh = self.winfo_height()
        if vh <= 1:
            vh = max(self._row_h, self.winfo_reqheight(),
                     self._max_rows * self._row_h)
        ch = max(1, len(self.records) * self._row_h)
        return vh, ch

    def _wheel(self, event):
        if getattr(event, 'num', None) == 4:
            delta = -2
        elif getattr(event, 'num', None) == 5:
            delta = 2
        else:
            delta = -2 if event.delta > 0 else 2 if event.delta < 0 else 0
        if delta:
            self.yview_scroll(delta, 'units')
        return "break"

    def _make_slot(self, idx):
        row = tk.Frame(self.content, bg=self._bg, height=self._row_h)
        row.pack_propagate(False)

        # Pack the Folder pill BEFORE the expanding name label so Tk always
        # reserves its full width on the right even on narrow windows.
        fbtn = tk.Frame(
            row, bg=self._row_alt, highlightthickness=1,
            highlightbackground=self._border_color,
            highlightcolor=self._border_color, takefocus=0,
            cursor='hand2')
        fbtn.pack(side='right', padx=(6, 6), pady=3)
        ficon = tk.Label(
            fbtn, text=self._folder_icon, bg=self._row_alt,
            fg=self._fg, font=self._icon_font, cursor='hand2', padx=2)
        ficon.pack(side='left', padx=(4, 0), pady=0)
        ftext = tk.Label(
            fbtn, text="Folder", bg=self._row_alt, fg=self._fg,
            font=self._strip_font, cursor='hand2', padx=2)
        ftext.pack(side='left', padx=(0, 5), pady=0)

        name_lbl = tk.Label(
            row, text="", bg=self._bg, fg=self._fg,
            font=self._row_font, anchor='w', padx=4, cursor='hand2')
        name_lbl.pack(side='left', fill='both', expand=True)

        slot = {
            'row': row,
            'name': name_lbl,
            'fbtn': fbtn,
            'ficon': ficon,
            'ftext': ftext,
            'key': None,
            'full_name': "",
            'text': None,
            'packed': False,
            'fbtn_packed': True,
        }

        def _click_row(_e, i=idx):
            if i < len(self.records):
                self._on_select(i)
            return "break"

        def _dbl_row(_e, i=idx):
            if i < len(self.records):
                self._on_select(i)
                self._on_launch()
            return "break"

        def _click_folder(_e, s=slot):
            key = s['key']
            if key is not None:
                self._on_folder(key)
            return "break"

        def _folder_hover(on, f=fbtn, ic=ficon, tx=ftext):
            bg = self._hover_bg if on else self._row_alt
            bd = self._accent_color if on else self._border_color
            try:
                f.configure(bg=bg, highlightbackground=bd,
                            highlightcolor=bd)
                ic.configure(bg=bg)
                tx.configure(bg=bg)
            except tk.TclError:
                pass

        slot['reset_folder_hover'] = lambda fn=_folder_hover: fn(False)

        for w in (row, name_lbl):
            w.bind("<Button-1>", _click_row)
            w.bind("<Double-Button-1>", _dbl_row)
            w.bind("<Enter>", lambda _e, i=idx: self._set_hover(i), add='+')
            w.bind("<MouseWheel>", self._wheel, add='+')
            w.bind("<Button-4>", self._wheel, add='+')
            w.bind("<Button-5>", self._wheel, add='+')

        for w in (fbtn, ficon, ftext):
            w.bind("<Button-1>", _click_folder)
            w.bind("<Enter>", lambda _e, fn=_folder_hover, i=idx: (self._set_hover(i), fn(True)), add='+')
            w.bind("<Leave>", lambda _e, fn=_folder_hover: fn(False), add='+')
            w.bind("<MouseWheel>", self._wheel, add='+')
            w.bind("<Button-4>", self._wheel, add='+')
            w.bind("<Button-5>", self._wheel, add='+')

        # Attach tooltip only to the outer pill frame to prevent flicker.
        if self._on_tooltip is not None:
            self._on_tooltip(fbtn, "Open containing folder")

        return slot

    def _pointer_row_index(self, limit):
        """Return the active row index currently under the pointer, or -1.

        Computed from pointer coordinates and viewport geometry rather than
        winfo_containing() so it stays accurate right after resetting scroll
        offset to 0 before Tk repaints child positions.
        """
        if limit <= 0:
            return -1
        try:
            if not self.winfo_ismapped():
                return -1
            px, py = self.winfo_pointerx(), self.winfo_pointery()
            rx, ry = self.winfo_rootx(), self.winfo_rooty()
            rw, rh = self.winfo_width(), self.winfo_height()
        except tk.TclError:
            return -1
        if not (rx <= px < rx + rw and ry <= py < ry + rh):
            return -1
        idx = (py - ry + self._offset) // self._row_h
        return idx if 0 <= idx < limit else -1

    def clear(self):
        if self._on_hide_tooltip is not None:
            self._on_hide_tooltip()
        for slot in self._pool:
            if slot['packed']:
                try:
                    slot['row'].pack_forget()
                except tk.TclError:
                    pass
                slot['packed'] = False
            slot['key'] = None
            slot['full_name'] = ""
        self.records = []
        self.row_widgets = []
        self.name_labels = []
        self.folder_buttons = []
        self._sel = -1
        self._hover_idx = -1
        self._offset = 0
        try:
            self.content.place_configure(y=0, height=1)
        except tk.TclError:
            pass
        self.sync()

    def set_records(self, records):
        if self._on_hide_tooltip is not None:
            self._on_hide_tooltip()
        new_records = list(records)
        n = len(new_records)
        if n == 0:
            self.clear()
            return

        # Grow the reusable widget pool on demand (bounded by SEARCH_LIMIT).
        while len(self._pool) < n:
            self._pool.append(self._make_slot(len(self._pool)))

        # Hide surplus slots first so packing order stays strictly 0..n-1.
        for idx in range(n, len(self._pool)):
            slot = self._pool[idx]
            if slot['packed']:
                try:
                    slot['row'].pack_forget()
                except tk.TclError:
                    pass
                slot['packed'] = False
            slot['key'] = None
            slot['full_name'] = ""

        self.records = new_records
        self._sel = -1
        self._offset = 0

        row_widgets = []
        name_labels = []
        folder_buttons = []

        for idx, rec in enumerate(self.records):
            slot = self._pool[idx]
            slot['key'] = rec['key']
            slot['full_name'] = rec['name']

            # Omit Folder button for setting dialogs / entries without a script.
            has_folder = (not rec.get('setting')) and (rec['key'] in self._script_paths)
            if has_folder != slot['fbtn_packed']:
                if has_folder:
                    slot['fbtn'].pack(side='right', padx=(6, 6), pady=3,
                                      before=slot['name'])
                else:
                    slot['fbtn'].pack_forget()
                slot['fbtn_packed'] = has_folder
            if has_folder:
                slot['reset_folder_hover']()

            label_text = self._format_row_text(
                rec['name'], has_folder, slot['fbtn'])
            if slot['text'] != label_text:
                slot['text'] = label_text
                slot['name'].configure(text=label_text)

            if not slot['packed']:
                slot['row'].pack(fill='x', expand=False)
                slot['packed'] = True

            row_widgets.append(slot['row'])
            name_labels.append(slot['name'])
            folder_buttons.append(slot['fbtn'] if has_folder else None)

        self.row_widgets = row_widgets
        self.name_labels = name_labels
        self.folder_buttons = folder_buttons

        content_h = max(1, n * self._row_h)
        try:
            self.content.place_configure(x=0, y=0, relwidth=1.0,
                                         height=content_h)
        except tk.TclError:
            pass
        # Preserve hover highlight if a stationary pointer is still over an active row.
        self._hover_idx = self._pointer_row_index(n)
        for idx in range(n):
            self._paint_row(idx, selected=False)
        self.sync()

    def _paint_row(self, index, selected=None):
        if not (0 <= index < len(self.row_widgets)):
            return
        is_sel = (index == self._sel) if selected is None else bool(selected)
        is_hov = (not is_sel) and (index == self._hover_idx)
        bg = self._select_bg if is_sel else (self._hover_bg if is_hov else self._bg)
        fg = self._select_fg if is_sel else self._fg
        try:
            self.row_widgets[index].configure(bg=bg)
            self.name_labels[index].configure(bg=bg, fg=fg)
        except tk.TclError:
            pass

    def _set_hover(self, index):
        if index == self._hover_idx:
            return
        old = self._hover_idx
        self._hover_idx = index
        if 0 <= old < len(self.row_widgets):
            self._paint_row(old)
        if 0 <= index < len(self.row_widgets):
            self._paint_row(index)

    def selection_clear(self, *_args):
        old = self._sel
        self._sel = -1
        if 0 <= old < len(self.row_widgets):
            self._paint_row(old)

    def selection_set(self, index):
        if not self.records:
            return
        index = max(0, min(len(self.records) - 1, int(index)))
        if self._sel == index:
            return
        old = self._sel
        self._sel = index
        if 0 <= old < len(self.row_widgets):
            self._paint_row(old)
        self._paint_row(index)

    def activate(self, index):
        return None

    def curselection(self):
        if 0 <= self._sel < len(self.records):
            return (self._sel,)
        return ()

    def see(self, index):
        if not (0 <= index < len(self.records)):
            return
        vh, _ch = self._heights()
        if vh <= 1:
            vh = max(self._row_h, self.winfo_reqheight())
        top = index * self._row_h
        bottom = top + self._row_h
        if top < self._offset or self._row_h >= vh:
            self._apply_offset(top)
        elif bottom > self._offset + vh:
            self._apply_offset(bottom - vh)

    def bbox(self, index):
        if not (0 <= index < len(self.row_widgets)):
            return None
        y = index * self._row_h - self._offset
        w = max(1, self.winfo_width())
        return (0, y, w, self._row_h)

    def get(self, index):
        return self.records[int(index)]['name']

    def size(self):
        return len(self.records)


class PICALauncherV2:
    PROGRAM_VERSION = "2.2.0"
    ADV_TITLE = "PICA — Advanced Options"

    # --- Palette: matches the v1 launcher (warm sand / cream / terracotta) ---
    CLR_APP = '#B8A392'          # tan window background (v1 CLR_BG_DARK)
    CLR_PANEL = '#E5DCD3'        # cream panels / cards / rail (v1 CLR_FRAME_BG)
    CLR_PANEL2 = '#F1EBE4'       # lighter cream for input fields / console
    CLR_ACCENT = '#BA6B5E'       # terracotta accent (v1 CLR_ACCENT_GOLD)
    CLR_ACCENT_SOFT = '#EAD9D2'  # pale terracotta tint for soft fills
    CLR_HOVER = '#8B3A2F'        # deep maroon hover (v1 CLR_HOVER)
    CLR_TEXT = '#2C2825'
    CLR_TEXT_DIM = '#6B5F54'
    CLR_TEXT_FAINT = '#8A7C6E'
    CLR_TEXT_LIGHT = '#FFFFFF'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_BORDER = '#C4B2A0'
    CLR_BORDER_STRONG = '#B8A392'
    CLR_BORDER_CRISP = '#A89684'
    CLR_RULE = '#D3C5B6'
    CLR_TEXT_ON_APP = '#3B332C'
    CLR_TILE_OFF_BG = '#EFE9E2'
    CLR_TILE_OFF_BORDER = '#CFC0B0'
    CLR_TILE_ON_BG = '#E8F3E5'
    CLR_TILE_ON_BORDER = '#7FA367'
    CLR_TILE_ON_FG = '#1F4E24'
    CLR_SCAN_NEW_BG = '#F6EEE0'
    CLR_SCAN_NEW_FG = '#6E4315'
    CLR_SCAN_SKIP_BG = '#EAE3DC'
    CLR_ERR_BG = '#FBECEB'
    CLR_ERR_FG = '#9B2C2C'
    CLR_FIELD_READY = '#F7F3EE'
    CLR_FIELD_DISABLED = '#EAE2D9'
    CLR_STEP_CARD_FILLED = '#F5F0EA'
    CLR_STEP_CARD_PROTO = '#FAF6F1'
    CLR_STEP_CARD_PROTO_BORDER = '#C9A99E'
    CLR_META_FG = '#5C2B23'
    CLR_OK = '#5B7A3F'           # olive green = connected (semantic status)
    # Status dots need to read as "alive" from across the lab bench, which the
    # muted olive above cannot do at dot size. The pair below is the blink:
    # bright on-phase, dimmer green off-phase (never grey, so an idle blink is
    # still obviously "connected" rather than "lost").
    CLR_LIVE = '#12D64B'         # vivid green = instrument answering now
    CLR_LIVE_DIM = '#3E8B4A'     # off-phase of the blink
    CLR_WARN = '#8B3A2F'         # deep maroon = experimental (matches v1)
    CLR_FAMILY_SENSING = '#D8C0A8'   # pale sand   (v1)
    CLR_FAMILY_CONTROL = '#B04A38'   # terracotta  (v1)
    CLR_FAMILY_MASTER = '#4A3222'    # espresso    (v1)

    # --- Type scale: anchored on the same base size as the v1 launcher ---
    # v2 runs two points larger than v1: the module rows, tab labels and menus
    # are read from a standing position at the rig, not from a desk chair.
    FONT_SIZE_BASE = PICALauncherApp.FONT_SIZE_BASE + 2      # 12 -> 14
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SMALL = ('Segoe UI', FONT_SIZE_BASE - 2)
    # Buttons that carry a symbol use Segoe UI Symbol: it holds the Latin
    # letters too, and a glyph missing from the widget's own font sends Tk
    # through every installed font looking for it (~0.3 s for the first
    # one on the lab PC). A character above U+FFFF -- an emoji -- is never
    # found that way and costs ~1 s, so the launcher uses none.
    SYMBOL_FAMILY = 'Segoe UI Symbol'
    # Icon-only buttons draw from Windows' own icon font (Windows 10 and
    # later): clear pictures, every one a single BMP code point, so they cost
    # no font search. Where the font is missing the second, plainer Segoe UI
    # Symbol character is drawn instead. Buttons with a label carry words
    # only: in the icon font Tk draws the label smaller and off its baseline.
    ICON_FAMILY = 'Segoe MDL2 Assets'
    ICONS = {
        'plotter': ('', '∿'),   # area chart
        'scanner': ('', '⌁'),   # devices
        'visa_scanner': ('\uE950', '⚡'),   # Diagnostic pulse (live scanner)
        'relaunch': ('\uE7E8', '⏻'),       # Power / Restart PICA Launcher
        'search': ('', '⌕'),    # magnifier
        'folder': ('', '▤'),    # open folder
        'home': ('', '⌂'),    # house
        'cite': ('\uE82D', '❝'),    # book / quote (Cite PICA)
    }
    FONT_LABEL = ('Segoe UI', FONT_SIZE_BASE - 3, 'bold')
    FONT_WORDMARK = ('Segoe UI', FONT_SIZE_BASE + 10, 'bold')  # v1 FONT_TITLE
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 6, 'bold')    # v1 FONT_INSTITUTE
    FONT_CARD = ('Segoe UI', FONT_SIZE_BASE + 1, 'bold')     # v1 FONT_SUBTITLE
    FONT_INSTITUTE = ('Segoe UI', FONT_SIZE_BASE + 4, 'bold')
    FONT_INFO = ('Segoe UI', FONT_SIZE_BASE)                 # v1 FONT_INFO
    FONT_INFO_BOLD = ('Segoe UI', FONT_SIZE_BASE, 'bold')
    FONT_STAT = ('Consolas', FONT_SIZE_BASE + 4, 'bold')
    FONT_MONO = ('Consolas', 11)                             # v1 FONT_CONSOLE
    FONT_MENU = ('Segoe UI', FONT_SIZE_BASE)                 # menu / sub-menu items
    # Quick Select dropdowns and their popup lists (entry + listbox share it).
    FONT_COMBO = ('Segoe UI', FONT_SIZE_BASE + 2)
    # The status strip runs against the type scale rather than with it: it is a
    # glanceable band, not reading matter, and at the v2 base size it ate three
    # rows of window height. Its own smaller scale keeps it to one compact band.
    FONT_DOT = ('Segoe UI', FONT_SIZE_BASE + 1)              # status dot glyph
    FONT_STRIP = ('Segoe UI', FONT_SIZE_BASE - 4)            # chip / caption text
    FONT_STRIP_BOLD = ('Segoe UI', FONT_SIZE_BASE - 4, 'bold')  # a marked chip
    # The chips that answer "have I got the hardware for this, and is it on?"
    # run well above the strip's own caption scale: text a size under the body
    # copy, and a dot big enough to catch the eye across the bench while it
    # blinks. Only the strips that carry the narrowed selection use them.
    FONT_CHIP = ('Segoe UI', FONT_SIZE_BASE - 1)
    FONT_CHIP_BOLD = ('Segoe UI', FONT_SIZE_BASE - 1, 'bold')
    FONT_CHIP_DOT = ('Segoe UI', FONT_SIZE_BASE + 4)
    FONT_STRIP_CAP = ('Segoe UI', FONT_SIZE_BASE - 5, 'bold')  # tile headings
    FONT_STRIP_STAT = ('Consolas', FONT_SIZE_BASE, 'bold')   # tile big numbers
    # Browse cards keep the v1 sizes. The base bump was for the menus and the
    # chrome; inside a card it only forced titles onto a second line and
    # pushed the instrument line off the right edge.
    FONT_CARD_TITLE = ('Segoe UI', FONT_SIZE_BASE - 1, 'bold')   # 13
    FONT_MOD = ('Segoe UI', FONT_SIZE_BASE - 2)                  # 12, v1 row size
    FONT_CARD_META = ('Consolas', FONT_SIZE_BASE - 5)            # 9, instrument line

    SCRIPT_PATHS = PICALauncherApp.SCRIPT_PATHS
    LOGO_FILE = resource_path("assets/LOGO/UGC_DAE_CSR_NBG.png")
    LOGO_SIZE = PICALauncherApp.LOGO_SIZE                    # 140, as in v1
    RAIL_LOGO_SIZE = 104        # compact rail logo so Recent shows 3-5 items
    ADV_LOGO_SIZE = 32          # compact header badge in Advanced Options
    RAIL_WIDTH = 300
    # Card grid reflows with the window: a maximised 1920 px screen fits four
    # columns, a 1440 px one three, a restored window two, a narrow one a
    # single column. The fourth column is what keeps the taller cards off the
    # scrollbar on a wide monitor -- with fourteen cards, going from three
    # columns to four takes a column from five cards deep to four.
    # 460, not 380: at 380 a 1366 px screen got three ~420 px columns, too
    # narrow for the longest module rows (buttons cannot wrap, so the
    # Diagnostic Tools rows were cut). 1366 now gets two.
    MAX_CARD_COLS = 4
    CARD_MIN_WIDTH = 460
    CARD_HEADER_ROWS = 4        # a card's title band, in module-row heights
    # Hover card in Advanced Options: how long the pointer rests on a module
    # row before the card opens (a pass across the grid must not throw up a
    # card per row), and how wide its text wraps. The search results panel
    # reuses the same card at the same width. 1 s: at 0.6 s the card opened
    # while the pointer was still on its way to a row, and at 2 s it felt
    # like the card was not coming.
    HOVER_DELAY_MS = 1000
    INFO_WRAP = 430
    SEARCH_ROWS = 10            # visible rows in the search results list
    SEARCH_LIMIT = 24           # results kept per query
    MANUAL_FILE = resource_path("docs/User_Manual.md")
    README_FILE = resource_path("README.md")
    CHANGELOG_FILE = resource_path("CHANGELOG.md")
    LICENSE_FILE = resource_path("LICENSE")
    REPO_URL = PICALauncherApp.REPO_URL
    PREPRINT_URL = ("https://prathameshnium.github.io/"
                    "PICA-Python-Instrument-Control-and-Automation/publications/")
    # The PICA release the launcher belongs to (pyproject / CITATION.cff).
    RELEASE_VERSION = PICALauncherApp.PROGRAM_VERSION
    # Citation, kept in step with CITATION.cff (a test checks the two agree).
    CITE_AUTHORS = (("Deshmukh", "Prathamesh Keshao"), ("Mukherjee", "Sudip"))
    CITE_TITLE = ("PICA: Advanced High-Precision Transport Measurement "
                  "Automation with Python")
    CITE_DOI = "10.5281/zenodo.18377216"
    CITE_YEAR = "2026"
    CITE_KEY = "Deshmukh_PICA_2026"
    # Optional OSF preprint citation (unversioned manuscript record).
    CITE_OSF_TITLE = ("PICA: Python-based Instrument Control and Automation "
                      "for High-Precision Transport Measurements")
    CITE_OSF_DOI = "10.17605/OSF.IO/7QK2S"
    CITE_OSF_YEAR = "2026"
    CITE_OSF_PUBLISHER = "OSF"
    CITE_OSF_KEY = "Deshmukh_PICA_OSF_2026"

    def __init__(self, root):
        self.root = root
        self._main_title = f"PICA Launcher — v{self.PROGRAM_VERSION}"
        self.root.title(self._main_title)
        self._staged_keys = ()          # stock keys run from pica/staging/
        self.root.geometry("1280x820")
        self.root.configure(bg=self.CLR_APP)
        # Mapped fully transparent and shown in one step once the layout has
        # settled and the logo is in (_reveal), so startup is not a run of
        # panels, reflowing text and a late logo popping in.
        self._revealed = False
        try:
            self.root.attributes('-alpha', 0.0)
        except tk.TclError:
            self._revealed = True     # no alpha on this platform: show as built
        try:
            self.root.state('zoomed')
        except tk.TclError:
            pass

        # Instrument-status state (updated only on scan)
        self._scanning = False
        # The scan in flight, as it comes in: its table rows, the chips it
        # has lit so far and how many of the bus's addresses are done.
        self._scan_rows = []
        self._scan_found = set()
        self._scan_done = (0, None)
        # Browse-grid layout state, set before the first <Configure> fires.
        self._browse_cols = 2
        self._browse_width = 900
        self._rendering = False
        self._font_cache = {}
        self._adv_rows_cache = {}
        self._adv_cat_keys = [tuple(k for _l, k, _f in c['modules']) for c in CATALOG]
        self._adv_reflow_after = None
        self._adv_view_built = None
        self._adv_col_frames = []
        self._adv_wide_col = None
        self._adv_items_by_key = {}
        self._adv_best_item = None
        self._adv_counts = (0, 0, 0, False)
        self._adv_layout_dirty = False
        self._hover_bindtag = None
        # Folder the File menu's pickers open in (last one the user visited).
        self._last_data_dir = os.getcwd()
        # Every status strip alive right now (Quick Select, and Advanced
        # Options while it is open). One scan result is rendered into all
        # of them; a strip built later catches up from _last_scan.
        self._strips = []
        self._last_scan = None
        self._adv_win = None
        # Set by start_in_advanced(): the main window stays hidden and
        # Advanced Options is the whole launcher (pica-gui, run_pica.py).
        self._advanced_start = False
        self._status_win = None
        self._utils_win = None
        self._cite_win = None
        # Instruments the current Quick Select choice needs: the chips on the
        # Quick Select strip, and the ones tinted in the Instrument Status
        # window.
        self._needed_instruments = set()
        # Every line the launcher has logged, and every console view currently
        # showing them. The log outlives any one view: a console opened after
        # the fact still shows what happened at startup, which is exactly when
        # the interesting lines are written.
        self._log_lines = []
        self._consoles = []
        self._console_win = None
        # The Instrument Status window is shown once, shortly after launch.
        # Later scans must not re-open it.
        self._startup_status_shown = False
        # Names whose dot is currently blinking (detected on the last scan).
        self._live_chips = set()
        self._blink_on = True
        self.launched_processes = []
        # Continuous T/P logging (long press on Reload). None while off;
        # otherwise a dict with the interval, file, pending after-id, etc.
        self._tplog = None
        self._tplog_win = None
        self._tplog_ui = None
        self._reload_press_after = None
        self._reload_long_fired = False
        # Deferred one-shot optional T & P refresh (runs AFTER the startup
        # Instrument Status bus scan finishes, while the user is selecting
        # modules; never loops continuously unless Continuous Logging is
        # explicitly started, and never disturbs an ongoing measurement).
        self._tp_refresh_after = None
        self._tp_refresh_gen = 0
        self._tp_refresh_busy = False
        self._is_initial_scan = True
        # Ctrl+F search: one index for every window (built on first access via
        # the _search_index property), one panel per window (built on first
        # use), and what is on screen right now.
        self._search_index_cache = None
        self._search_panels = {}        # str(window) -> its panel
        self._search_window = None      # the window the open panel is over
        self._search_win = None         # the open panel's frame, if any
        self._search_list = None
        self._search_card = None
        self._search_results = []
        self._search_owner = None       # the open panel's entry
        # The one hover card that may be open, and its pending timer.
        self._hover_win = None
        self._hover_after = None
        # Addresses that must not be probed, read from the persistent
        # hand-edited file (PROTECTED_ADDRESS_FILE) so they are skipped from
        # the very first scan.
        self._session_protected = load_protected_addresses()
        # Instrument Status toggle; hide secondary GPIB addresses by default.
        self._skip_secondary = tk.BooleanVar(master=self.root, value=True)
        # System Under Use & temperature controller: Quick Select is narrowed
        # to the active rig (default CCR, Lake Shore 350 & 340). Read once
        # here; written back only when the user changes a selector.
        selection = load_system_selection()
        self._system_id = selection['system']
        self._controller = selection['controller']
        self._quick_view = filter_quick_catalog(
            QUICK_CATALOG, self._system_id, self._controller)

        # One cheap lookup (~5 ms): is the icon font installed?
        self._icon_font_ok = self.ICON_FAMILY in font.families(self.root)
        self._icon_family = (self.ICON_FAMILY if self._icon_font_ok
                             else self.SYMBOL_FAMILY)
        self._setup_styles()
        self._build_menubar()
        self._build_statusbar()
        self._build_body()

        self.log(f"PICA Launcher v{self.PROGRAM_VERSION} initialized.")
        # First (and only automatic) instrument scan, shortly after the UI draws.
        self.root.after(250, self.start_scan)
        self.root.after(600, self._show_staged_overrides)
        self.root.bind('<FocusIn>', self._show_staged_overrides, add='+')
        self._blink_tick()
        # The Instrument Status window comes up right after the launcher
        # draws, on its own timer rather than off the back of the scan: the
        # scan can end early (no PyVISA, a VISA backend error) and those are
        # the cases where the window has the most to say. It fills in when the
        # scan lands a moment later.
        #
        # The standalone VISA/GPIB scanner is NOT opened here: it repeats, in
        # a second process and a second pass over the bus, what that window
        # already shows. Advanced Options opens it, and it is in the Tools
        # menu and on the toolbar.
        self._startup_status_after = self.root.after(450, self._open_startup_status)
        # Backstop for _reveal: shown even if the logo canvas is never exposed.
        self._reveal_after = self.root.after(1500, self._reveal)

    @property
    def _search_index(self):
        """Lazily build and cache the shared module search index on first use."""
        idx = getattr(self, '_search_index_cache', None)
        if idx is None:
            idx = build_search_index(
                CATALOG, QUICK_CATALOG, self.SCRIPT_PATHS, UTILITY_TOOLS,
                SETTINGS_TOOLS)
            self._search_index_cache = idx
        return idx

    @_search_index.setter
    def _search_index(self, value):
        self._search_index_cache = value

    def _reveal(self):
        """Make the launcher visible, once, after its first layout."""
        if self._revealed:
            return
        self._revealed = True
        self._reveal_after = None
        self.root.update_idletasks()
        try:
            self.root.attributes('-alpha', 1.0)
        except tk.TclError:
            pass

    def _measure_font(self, font_spec):
        """Cached tk.font.Font for pixel width measurements (avoids Tcl churn)."""
        cache = self.__dict__.setdefault('_font_cache', {})
        f = cache.get(font_spec)
        if f is None:
            f = font.Font(root=self.root, font=font_spec)
            cache[font_spec] = f
        return f

    def _cat_rows(self, cat):
        """Cached measurement_rows(cat) keyed by object identity and size."""
        cache = self.__dict__.setdefault('_adv_rows_cache', {})
        sig = (id(cat), len(cat['modules']), len(cat.get('settings', ())))
        rows = cache.get(sig)
        if rows is None:
            rows = measurement_rows(cat)
            cache[sig] = rows
        return rows

    def _fast_destroy_children(self, container):
        """Destroy every child of `container` in minimal Tcl calls without leaks."""
        children = list(container.children.values())
        if not children:
            return
        cmds = []
        stack = list(children)
        while stack:
            w = stack.pop()
            tc = getattr(w, '_tclCommands', None)
            if tc:
                cmds.extend(tc)
                w._tclCommands = None
            ch = getattr(w, 'children', None)
            if ch:
                stack.extend(ch.values())
                ch.clear()
        container.children.clear()
        tk_call = self.root.tk.call
        for w in children:
            try:
                tk_call('destroy', w._w)
            except tk.TclError:
                pass
        for cmd in cmds:
            try:
                self.root.deletecommand(cmd)
            except tk.TclError:
                pass

    def _open_startup_status(self):
        """Show the Instrument Status window once, just after startup."""
        if self._startup_status_shown:
            return
        self._startup_status_shown = True
        self.open_instrument_status()

    # ---------------------------------------------------------------- styling
    def _icon(self, name):
        """The character for one of ICONS, in whichever font is installed."""
        icon, fallback = self.ICONS[name]
        return icon if self._icon_font_ok else fallback

    def _setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', background=self.CLR_APP, foreground=self.CLR_TEXT,
                        font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_APP)
        style.configure('Panel.TFrame', background=self.CLR_PANEL)
        style.configure('Card.TFrame', background=self.CLR_PANEL)
        style.configure('TLabel', background=self.CLR_APP, foreground=self.CLR_TEXT)
        style.configure('Panel.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT)
        style.configure('Dim.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT_DIM,
                        font=self.FONT_SMALL)
        style.configure('Faint.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT_FAINT,
                        font=self.FONT_LABEL)
        style.configure('Stat.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        font=self.FONT_STAT)
        # Status-strip variants: same colours, tighter type.
        style.configure('StripCap.TLabel', background=self.CLR_PANEL,
                        foreground=self.CLR_TEXT_FAINT, font=self.FONT_STRIP_CAP)
        style.configure('StripDim.TLabel', background=self.CLR_PANEL,
                        foreground=self.CLR_TEXT_DIM, font=self.FONT_STRIP)
        style.configure('StripStat.TLabel', background=self.CLR_PANEL,
                        foreground=self.CLR_TEXT, font=self.FONT_STRIP_STAT)
        style.configure('StripWellStat.TLabel', background=self.CLR_TILE_OFF_BG,
                        foreground=self.CLR_TEXT, font=self.FONT_STRIP_STAT)
        style.configure('StripWellDim.TLabel', background=self.CLR_TILE_OFF_BG,
                        foreground=self.CLR_TEXT_DIM, font=self.FONT_STRIP)
        style.configure('CardTitle.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        font=self.FONT_CARD_TITLE)
        style.configure('Mono.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT_DIM,
                        font=self.FONT_MONO)
        # Rail identity lines (institute, credits) read at full base size --
        # Dim.TLabel is the smaller FONT_SMALL (base - 2) style.
        style.configure('Info.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        font=self.FONT_INFO)
        style.configure('Institute.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        font=self.FONT_INSTITUTE)
        style.configure('RailInstitute.TLabel', background=self.CLR_PANEL,
                        foreground=self.CLR_TEXT,
                        font=('Segoe UI', self.FONT_SIZE_BASE - 1, 'bold'))
        style.configure('InfoBold.TLabel', background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        font=self.FONT_INFO_BOLD)

        # The focus ring is hidden by drawing it in the button's own fill.
        # It was focuscolor='none', which is not a colour: Tk raised a
        # background error ('unknown color name "none"') every time a
        # focused button was redrawn.

        # Primary launch button (accent fill)
        style.configure('Launch.TButton', font=('Segoe UI', self.FONT_SIZE_BASE, 'bold'),
                        foreground=self.CLR_TEXT_LIGHT, background=self.CLR_ACCENT,
                        borderwidth=0, focusthickness=0, focuscolor=self.CLR_ACCENT, padding=(12, 8))
        style.map('Launch.TButton', background=[('active', self.CLR_HOVER),
                                                ('disabled', self.CLR_BORDER_STRONG)])

        # Module row button (flat, left-aligned; maroon hover like v1)
        style.configure('Mod.TButton', font=self.FONT_MOD, anchor='w',
                        foreground=self.CLR_TEXT, background=self.CLR_PANEL,
                        borderwidth=0, focusthickness=0, focuscolor=self.CLR_PANEL, padding=(8, 6))
        style.map('Mod.TButton', background=[('active', self.CLR_HOVER)],
                  foreground=[('active', self.CLR_TEXT_LIGHT)])

        # Edition launch button in Advanced Options ("▶ LS350", "▶ Open").
        # Every launch control there is this one button, white and outlined,
        # so a controller name never reads as a label: it is the button.
        # Segoe UI Symbol carries the ▶ and the Latin letters both.
        style.configure('Var.TButton', font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2, 'bold'),
                        foreground=self.CLR_TEXT, background='#FFFFFF',
                        bordercolor=self.CLR_BORDER_STRONG, lightcolor='#FFFFFF',
                        darkcolor='#FFFFFF', borderwidth=1, focusthickness=0,
                        focuscolor='#FFFFFF', padding=(8, 3))
        style.map('Var.TButton', background=[('active', self.CLR_HOVER)],
                  foreground=[('active', self.CLR_TEXT_LIGHT)],
                  lightcolor=[('active', self.CLR_HOVER)],
                  darkcolor=[('active', self.CLR_HOVER)])
        # The filter's current best match: filled, so the eye lands on it.
        style.configure('VarBest.TButton', font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2, 'bold'),
                        foreground=self.CLR_TEXT_LIGHT, background=self.CLR_ACCENT,
                        bordercolor=self.CLR_HOVER, lightcolor=self.CLR_ACCENT,
                        darkcolor=self.CLR_ACCENT, borderwidth=1, focusthickness=0,
                        focuscolor=self.CLR_ACCENT, padding=(8, 3))
        style.map('VarBest.TButton', background=[('active', self.CLR_HOVER)])
        # The same button ruled out by the filter: dimmed, still clickable.
        style.configure('VarDim.TButton', font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2, 'bold'),
                        foreground=self.CLR_DIM_TEXT, background=self.CLR_PANEL,
                        bordercolor=self.CLR_BORDER, lightcolor=self.CLR_PANEL,
                        darkcolor=self.CLR_PANEL, borderwidth=1, focusthickness=0,
                        focuscolor=self.CLR_PANEL, padding=(8, 3))
        style.map('VarDim.TButton', background=[('active', self.CLR_HOVER)],
                  foreground=[('active', self.CLR_TEXT_LIGHT)])

        # Auxiliary / secondary button (outlined)
        style.configure('Aux.TButton', font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2), foreground=self.CLR_TEXT_DIM,
                        background=self.CLR_PANEL, borderwidth=1, focusthickness=0,
                        focuscolor=self.CLR_PANEL, padding=(10, 7))
        style.map('Aux.TButton', foreground=[('active', self.CLR_ACCENT)],
                  background=[('active', self.CLR_ACCENT_SOFT)])
        # Same button showing only an icon
        style.configure('AuxIcon.TButton', font=(self._icon_family, self.FONT_SIZE_BASE - 2),
                        foreground=self.CLR_TEXT_DIM, background=self.CLR_PANEL,
                        borderwidth=1, focusthickness=0, focuscolor=self.CLR_PANEL,
                        padding=(10, 7))
        style.map('AuxIcon.TButton', foreground=[('active', self.CLR_ACCENT)],
                  background=[('active', self.CLR_ACCENT_SOFT)])

        # Icon button for the top-right toolbar (v1 'Icon.TButton')
        style.configure('Icon.TButton', font=(self._icon_family, self.FONT_SIZE_BASE),
                        foreground=self.CLR_TEXT, background=self.CLR_PANEL,
                        borderwidth=0, focusthickness=0, focuscolor=self.CLR_PANEL,
                        padding=(4, 2))
        style.map('Icon.TButton', background=[('active', self.CLR_ACCENT_SOFT)])

        # Crisp v2.2 polished action buttons (Home Quick Select & Instrument Status)
        style.configure('Action.TButton',
                        font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2),
                        foreground=self.CLR_TEXT, background='#FFFFFF',
                        bordercolor='#9E8A78', lightcolor='#FFFFFF',
                        darkcolor='#FFFFFF', borderwidth=1, focusthickness=0,
                        focuscolor='#FFFFFF', padding=(10, 6))
        style.map('Action.TButton',
                  background=[('active', self.CLR_HOVER),
                              ('disabled', self.CLR_PANEL)],
                  foreground=[('active', self.CLR_TEXT_LIGHT),
                              ('disabled', self.CLR_TEXT_FAINT)],
                  lightcolor=[('active', self.CLR_HOVER)],
                  darkcolor=[('active', self.CLR_HOVER)])

        style.configure('Primary.TButton',
                        font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2, 'bold'),
                        foreground=self.CLR_TEXT_LIGHT, background=self.CLR_ACCENT,
                        bordercolor=self.CLR_HOVER, lightcolor=self.CLR_ACCENT,
                        darkcolor=self.CLR_ACCENT, borderwidth=1, focusthickness=0,
                        focuscolor=self.CLR_ACCENT, padding=(12, 6))
        style.map('Primary.TButton',
                  background=[('disabled', '#7B6E62'),
                              ('active', self.CLR_HOVER)],
                  foreground=[('disabled', '#FAF6F1'),
                              ('active', self.CLR_TEXT_LIGHT)],
                  lightcolor=[('active', self.CLR_HOVER)],
                  darkcolor=[('active', self.CLR_HOVER)])

        style.configure('StatusAccent.TButton',
                        font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2, 'bold'),
                        foreground=self.CLR_TEXT, background='#F4EFE9',
                        bordercolor='#8D7A68', lightcolor='#F4EFE9',
                        darkcolor='#F4EFE9', borderwidth=1, focusthickness=0,
                        focuscolor='#F4EFE9', padding=(10, 6))
        style.map('StatusAccent.TButton',
                  background=[('active', self.CLR_ACCENT_SOFT)],
                  foreground=[('active', self.CLR_HOVER)],
                  lightcolor=[('active', self.CLR_ACCENT_SOFT)],
                  darkcolor=[('active', self.CLR_ACCENT_SOFT)])

        style.configure('ToolbarIcon.TButton',
                        font=(self._icon_family, self.FONT_SIZE_BASE - 1),
                        foreground=self.CLR_TEXT, background=self.CLR_PANEL2,
                        bordercolor=self.CLR_TILE_OFF_BORDER,
                        lightcolor=self.CLR_PANEL2, darkcolor=self.CLR_PANEL2,
                        borderwidth=1, focusthickness=0,
                        focuscolor=self.CLR_PANEL2, padding=(4, 2))
        style.map('ToolbarIcon.TButton',
                  background=[('active', self.CLR_ACCENT_SOFT)],
                  foreground=[('active', self.CLR_HOVER)],
                  lightcolor=[('active', self.CLR_ACCENT_SOFT)],
                  darkcolor=[('active', self.CLR_ACCENT_SOFT)])

        # Cite PICA dialog-only button and tab styles (other windows untouched)
        cite_ui_font = ('Segoe UI', self.FONT_SIZE_BASE - 4)
        cite_ui_bold = ('Segoe UI', self.FONT_SIZE_BASE - 4, 'bold')
        style.configure('CiteTab.TButton',
                        font=cite_ui_font,
                        foreground=self.CLR_TEXT, background='#D9CFC4',
                        borderwidth=0, focusthickness=1,
                        focuscolor=self.CLR_HOVER, padding=(14, 4))
        style.map('CiteTab.TButton',
                  background=[('active', self.CLR_ACCENT_SOFT)],
                  foreground=[('active', self.CLR_TEXT)])

        style.configure('CiteTabActive.TButton',
                        font=cite_ui_bold,
                        foreground=self.CLR_TEXT, background=self.CLR_PANEL,
                        borderwidth=0, focusthickness=1,
                        focuscolor=self.CLR_HOVER, padding=(14, 4))
        style.map('CiteTabActive.TButton',
                  background=[('active', self.CLR_PANEL)],
                  foreground=[('active', self.CLR_TEXT)])

        style.configure('CitePrimary.TButton',
                        font=cite_ui_bold,
                        foreground=self.CLR_TEXT_LIGHT, background=self.CLR_ACCENT,
                        bordercolor=self.CLR_HOVER, lightcolor=self.CLR_ACCENT,
                        darkcolor=self.CLR_ACCENT, borderwidth=1,
                        focusthickness=1, focuscolor=self.CLR_HOVER,
                        padding=(12, 5))
        style.map('CitePrimary.TButton',
                  background=[('active', self.CLR_HOVER)],
                  foreground=[('active', self.CLR_TEXT_LIGHT)],
                  lightcolor=[('active', self.CLR_HOVER)],
                  darkcolor=[('active', self.CLR_HOVER)])

        style.configure('CiteAction.TButton',
                        font=cite_ui_font,
                        foreground=self.CLR_TEXT, background='#FFFFFF',
                        bordercolor='#9E8A78', lightcolor='#FFFFFF',
                        darkcolor='#FFFFFF', borderwidth=1, focusthickness=1,
                        focuscolor=self.CLR_HOVER, padding=(10, 5))
        style.map('CiteAction.TButton',
                  background=[('active', self.CLR_HOVER)],
                  foreground=[('active', self.CLR_TEXT_LIGHT)],
                  lightcolor=[('active', self.CLR_HOVER)],
                  darkcolor=[('active', self.CLR_HOVER)])

        style.configure('CiteAux.TButton',
                        font=cite_ui_font,
                        foreground=self.CLR_TEXT, background=self.CLR_PANEL,
                        bordercolor=self.CLR_BORDER_CRISP,
                        lightcolor=self.CLR_PANEL, darkcolor=self.CLR_PANEL,
                        borderwidth=1, focusthickness=1,
                        focuscolor=self.CLR_HOVER, padding=(10, 4))
        style.map('CiteAux.TButton',
                  background=[('active', self.CLR_ACCENT_SOFT)],
                  foreground=[('active', self.CLR_HOVER)],
                  bordercolor=[('active', self.CLR_ACCENT)],
                  lightcolor=[('active', self.CLR_ACCENT_SOFT)],
                  darkcolor=[('active', self.CLR_ACCENT_SOFT)])

        style.configure('CiteCompactAction.TButton',
                        font=cite_ui_font,
                        foreground=self.CLR_TEXT, background='#FFFFFF',
                        bordercolor='#9E8A78', lightcolor='#FFFFFF',
                        darkcolor='#FFFFFF', borderwidth=1, focusthickness=1,
                        focuscolor=self.CLR_HOVER, padding=(9, 3))
        style.map('CiteCompactAction.TButton',
                  background=[('active', self.CLR_HOVER)],
                  foreground=[('active', self.CLR_TEXT_LIGHT)],
                  lightcolor=[('active', self.CLR_HOVER)],
                  darkcolor=[('active', self.CLR_HOVER)])

        style.configure('CiteCompactAux.TButton',
                        font=cite_ui_font,
                        foreground=self.CLR_TEXT, background=self.CLR_PANEL,
                        bordercolor=self.CLR_BORDER_CRISP,
                        lightcolor=self.CLR_PANEL, darkcolor=self.CLR_PANEL,
                        borderwidth=1, focusthickness=1,
                        focuscolor=self.CLR_HOVER, padding=(9, 3))
        style.map('CiteCompactAux.TButton',
                  background=[('active', self.CLR_ACCENT_SOFT)],
                  foreground=[('active', self.CLR_HOVER)],
                  bordercolor=[('active', self.CLR_ACCENT)],
                  lightcolor=[('active', self.CLR_ACCENT_SOFT)],
                  darkcolor=[('active', self.CLR_ACCENT_SOFT)])

        style.configure('TButton', focusthickness=0, focuscolor=self.CLR_PANEL)
        style.configure('TCheckbutton', focusthickness=0, focuscolor=self.CLR_PANEL)
        style.configure('TRadiobutton', focusthickness=0, focuscolor=self.CLR_PANEL)
        style.configure('TNotebook', background=self.CLR_APP, borderwidth=0)
        style.configure('TNotebook.Tab', font=('Segoe UI', self.FONT_SIZE_BASE - 1, 'bold'),
                        padding=(16, 8), background=self.CLR_APP, foreground=self.CLR_TEXT,
                        focusthickness=0, focuscolor=self.CLR_APP)
        style.map('TNotebook.Tab',
                  background=[('selected', self.CLR_APP)],
                  foreground=[('selected', self.CLR_ACCENT)])

        # The three Quick Select dropdowns are read (and clicked) from a
        # standing position at the rack, so they run a size above the base
        # scale with room around the text. The popup is a plain Tk listbox
        # rather than a ttk widget: it only takes a font and colours through
        # the option database, and only for widgets created afterwards.
        style.configure('TCombobox', fieldbackground=self.CLR_PANEL2,
                        background=self.CLR_PANEL2, foreground=self.CLR_TEXT,
                        arrowcolor=self.CLR_TEXT_DIM, padding=8,
                        font=self.FONT_COMBO)
        style.map('TCombobox',
                  fieldbackground=[('readonly', self.CLR_PANEL2)],
                  foreground=[('readonly', self.CLR_TEXT)])
        self.root.option_add('*TCombobox*Listbox.font', self.FONT_COMBO)
        self.root.option_add('*TCombobox*Listbox.background', self.CLR_PANEL2)
        self.root.option_add('*TCombobox*Listbox.foreground', self.CLR_TEXT)
        self.root.option_add('*TCombobox*Listbox.selectBackground', self.CLR_ACCENT)
        self.root.option_add('*TCombobox*Listbox.selectForeground', self.CLR_TEXT_LIGHT)
        style.configure('Vertical.TScrollbar', troughcolor=self.CLR_APP,
                        background=self.CLR_BORDER_STRONG, arrowcolor=self.CLR_TEXT_DIM,
                        borderwidth=0)

    # --------------------------------------------------------------- menu bar
    # Built once for the main window and again for the Advanced Options
    # window: the expert window lives maximised on its own, and a user in it
    # should not have to find the main window to open a file, reach a tool
    # or read the manual. Every entry acts on the launcher, not on the window
    # the menu hangs from, so the two bars are the same menu twice. The key
    # bindings are global (bind_all) and are registered only with the root.
    def _build_menubar(self, win=None):
        if win is None:
            win = self.root
        menubar = tk.Menu(win, font=self.FONT_MENU)

        # Classic File menu: opening things comes first, then the app commands.
        file_menu = tk.Menu(menubar, tearoff=0, font=self.FONT_MENU)
        file_menu.add_command(label="Open Data File…", accelerator="Ctrl+O",
                              command=self.open_data_file)
        file_menu.add_command(label="Open Data as Graph…", accelerator="Ctrl+G",
                              command=self.open_data_as_graph)
        file_menu.add_command(label="Open Data in Text Editor…",
                              command=self.open_data_in_editor)
        file_menu.add_separator()
        # PPMS files go to the tool that understands their format: a .seq to
        # the Sequence Visualizer, a QD .dat to the PPMS Plotter. The generic
        # "Open Data as Graph" above still routes to the Plotter Utility.
        file_menu.add_command(label="Open Sequence…", accelerator="Ctrl+Q",
                              command=self.open_sequence_file)
        file_menu.add_command(label="Open PPMS Data as Plot…",
                              accelerator="Ctrl+P",
                              command=self.open_ppms_data_as_plot)
        file_menu.add_separator()
        file_menu.add_command(label="Open Folder…", accelerator="Ctrl+Shift+O",
                              command=self.open_folder)
        file_menu.add_command(label="Open PICA Folder", command=self.open_pica_folder)
        file_menu.add_separator()
        file_menu.add_command(label="Reload Instrument Status", command=self.start_scan)
        file_menu.add_command(label="Refresh Module List", command=self._rebuild_browse)
        file_menu.add_separator()
        file_menu.add_command(label="Relaunch PICA",
                              command=lambda w=win: self.relaunch_pica(
                                  advanced=(w is not self.root)))
        file_menu.add_separator()
        file_menu.add_command(label="Exit", accelerator="Alt+F4", command=self.root.destroy)
        menubar.add_cascade(label="File", menu=file_menu)

        if win is self.root:
            self.root.bind_all("<Control-o>", lambda _e: self.open_data_file())
            self.root.bind_all("<Control-g>", lambda _e: self.open_data_as_graph())
            self.root.bind_all("<Control-O>", lambda _e: self.open_folder())
            self.root.bind_all("<Control-q>", lambda _e: self.open_sequence_file())
            self.root.bind_all("<Control-p>",
                               lambda _e: self.open_ppms_data_as_plot())
            # Ctrl+Shift+A: the expert door. Tk reports the shifted letter as
            # an upper-case keysym, so the binding is on "A", not "a".
            self.root.bind_all("<Control-Shift-KeyPress-A>",
                               lambda _e: self.open_advanced())
            # Ctrl+F: the search panel, over whichever window it came from.
            self.root.bind_all("<Control-f>", self._search_shortcut)
            self.root.bind_all("<Control-F>", self._search_shortcut)
            # Ctrl+U: the PICA Utils window (raised if it is already open).
            self.root.bind_all("<Control-u>", self.open_tools_popup)
            self.root.bind_all("<Control-U>", self.open_tools_popup)

        tools_menu = tk.Menu(menubar, tearoff=0, font=self.FONT_MENU)
        tools_menu.add_command(label="GPIB / VISA Scanner", command=self._launch_gpib_scanner)
        tools_menu.add_command(label="VISA Instrument Scanner (Live Status)",
                               command=self._launch_visa_scanner)
        tools_menu.add_command(label="GPIB Scanner (32-bit, no VISA)",
                               command=lambda: self.launch_script("GPIB Scanner (32-bit)"))
        tools_menu.add_command(label="SCPI Console", command=lambda: self.launch_script("SCPI Console"))
        tools_menu.add_command(label="PICA Parameter API Console",
                               command=lambda: self.launch_script("PICA Console"))
        tools_menu.add_command(label="Plotter Utility", command=self._launch_plotter_utility)
        tools_menu.add_command(label="Data Stitching",
                               command=lambda: self.launch_script("Data Stitching"))
        tools_menu.add_separator()
        # Diagnostic Tools: read-only programs that interrogate an
        # instrument and write a log, rather than measuring a sample.
        # Kept in their own submenu because they are not part of any
        # measurement and are reached for when something does not add up.
        diagnostics_menu = tk.Menu(tools_menu, tearoff=0, font=self.FONT_MENU)
        for label, script_key in DIAGNOSTIC_TOOLS:
            diagnostics_menu.add_command(
                label=label,
                command=lambda key=script_key: self.launch_script(key))
        tools_menu.add_cascade(label="Diagnostic Tools",
                               menu=diagnostics_menu)
        tools_menu.add_separator()
        # Local modules and quick-fix copies in pica/staging/.
        tools_menu.add_command(label="Module Workbench…",
                               command=lambda: self.launch_script("Module Workbench"))
        tools_menu.add_command(label="Open Console Logs Folder",
                               command=self.open_console_logs_folder)
        tools_menu.add_command(label="PICA Utils…", accelerator="Ctrl+U",
                               command=self.open_tools_popup)
        menubar.add_cascade(label="Tools", menu=tools_menu)

        # View: every window the launcher can show, and the other two ways
        # in to PICA (the terminal CLI and the outdated classic v1 launcher).
        view_menu = tk.Menu(menubar, tearoff=0, font=self.FONT_MENU)
        view_menu.add_command(label="Main Window", command=self._focus_main)
        view_menu.add_command(label="Advanced Options…", accelerator="Ctrl+Shift+A",
                              command=self.open_advanced)
        view_menu.add_command(label="Search Modules…", accelerator="Ctrl+F",
                              command=lambda w=win: self.open_search(w))
        view_menu.add_command(label="Console", command=self.open_console)
        view_menu.add_separator()
        view_menu.add_command(label="PICA CLI (Terminal)", command=self.open_cli)
        view_menu.add_command(label="Legacy Launcher (v1, outdated)",
                              command=self.open_legacy_launcher)
        menubar.add_cascade(label="View", menu=view_menu)

        help_menu = tk.Menu(menubar, tearoff=0, font=self.FONT_MENU)
        help_menu.add_command(label="User Manual", command=lambda: self.open_doc("manual"))
        help_menu.add_command(label="README", command=lambda: self.open_doc("readme"))
        help_menu.add_command(label="Change Log", command=lambda: self.open_doc("changelog"))
        help_menu.add_command(label="License", command=lambda: self.open_doc("license"))
        help_menu.add_separator()
        help_menu.add_command(label="View Project on GitHub", command=lambda: webbrowser.open(self.REPO_URL))
        help_menu.add_command(label="Cite PICA…", command=self.show_cite)
        help_menu.add_command(label="About PICA", command=self.show_about)
        menubar.add_cascade(label="Help", menu=help_menu)

        win.config(menu=menubar)
        return menubar

    # ------------------------------------------------------------ status strip
    # The strip is the bottom band of a PICA window: a temperature snapshot,
    # the VISA link count, a colour legend and one chip per instrument. It
    # sits at the BOTTOM rather than the top because the eye starts at the
    # chooser above it -- the strip is reference material, not a heading.
    #
    # Several strips can be alive at once (Quick Select, Advanced Options and
    # the Instrument Status window), so each one registers itself in
    # self._strips and every scan result is rendered into all of them. Quick
    # Select rebuilds its chips whenever the selection changes, so it only
    # ever shows the instruments that the chosen measurement actually needs;
    # the Instrument Status window shows all of them.
    #
    # The pressure tile sits immediately to the right of the temperature
    # tile, same StripCap / StripStat / StripDim triple, filled from the same
    # one-shot scan result. Its gauge is serial and opt-in, so unlike every
    # other reading it stays blank until somebody names the port in
    # Advanced Options > Vacuum Gauge Logging > Gauge Address Setup -- see
    # PRESSURE_GAUGE_FILE.
    def _all_chip_names(self):
        """Every instrument chip, in reference-table order."""
        return [n for n, _ in KNOWN_INSTRUMENTS] + NEVER_PROBED_INSTRUMENTS

    def _build_statusbar(self):
        """The Quick Select strip: readings, a button, and the chips the
        current selection needs."""
        self.quick_strip = self._build_status_strip(self.root, None,
                                                    console_button=True,
                                                    selection_chips=True)

    def _build_status_strip(self, parent, chip_names, console_button=False,
                            console=False, selection_chips=False,
                            compact=False):
        """Build one bottom status band and register it for scan updates.

        `chip_names` is the list of instruments to show as chips, or None for
        a strip that carries the Instrument Status button instead. `compact`
        renders a slim single-line strip (used by Advanced Options) with a
        clickable latest-log ticker instead of the tall multi-line console box.
        """
        bar = tk.Frame(parent, bg=self.CLR_PANEL, highlightthickness=1,
                       highlightbackground=self.CLR_BORDER,
                       highlightcolor=self.CLR_BORDER, takefocus=0)
        bar.pack(side='bottom', fill='x')
        inner = tk.Frame(bar, bg=self.CLR_PANEL)
        inner.pack(fill='x', padx=12 if compact else 10,
                   pady=3 if selection_chips else (4 if compact else 5))
        strip = {'bar': bar, 'chips': {}, 'names': [], 'compact': compact}

        if compact:
            # Slim single-line status bar for Advanced Options: T, P, latest
            # log ticker (clicks open full Console), and the three action buttons.
            temp_hit = tk.Frame(inner, bg=self.CLR_PANEL, cursor='hand2')
            temp_hit.pack(side='left')
            temp_cap = tk.Label(temp_hit, text="T ▾:", bg=self.CLR_PANEL,
                                fg=self.CLR_TEXT_FAINT, font=self.FONT_LABEL,
                                cursor='hand2')
            temp_cap.pack(side='left', padx=(0, 3))
            strip['temp_value'] = ttk.Label(temp_hit, text="—",
                                            style='StripStat.TLabel',
                                            anchor='w', cursor='hand2')
            strip['temp_value'].pack(side='left')
            strip['temp_sub'] = tk.Label(temp_hit, text="not scanned",
                                         bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                                         font=self.FONT_ADV_STATUS,
                                         cursor='hand2')
            strip['temp_sub'].pack(side='left', padx=(6, 0))
            strip['temp_tile'] = temp_hit
            self._wire_clickable_tile(
                temp_hit, (temp_hit, temp_cap, strip['temp_value'], strip['temp_sub']),
                temp_cap,
                lambda _e=None, a=temp_hit: self._open_temperature_menu(a),
                "Click to configure or open Temperature controls & logging")

            tk.Frame(inner, bg=self.CLR_BORDER, width=1, height=18).pack(
                side='left', padx=10)

            pres_hit = tk.Frame(inner, bg=self.CLR_PANEL, cursor='hand2')
            pres_hit.pack(side='left')
            pres_cap = tk.Label(pres_hit, text="P ▾:", bg=self.CLR_PANEL,
                                fg=self.CLR_TEXT_FAINT, font=self.FONT_LABEL,
                                cursor='hand2')
            pres_cap.pack(side='left', padx=(0, 3))
            strip['pres_value'] = ttk.Label(pres_hit, text="—",
                                            style='StripStat.TLabel',
                                            anchor='w', cursor='hand2')
            strip['pres_value'].pack(side='left')
            strip['pres_sub'] = tk.Label(pres_hit, text="no gauge",
                                         bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                                         font=self.FONT_ADV_STATUS,
                                         cursor='hand2')
            strip['pres_sub'].pack(side='left', padx=(6, 0))
            strip['pres_tile'] = pres_hit
            self._wire_clickable_tile(
                pres_hit, (pres_hit, pres_cap, strip['pres_value'], strip['pres_sub']),
                pres_cap,
                self._open_pressure_from_tile,
                "Click to configure Pressure Gauge (Pfeiffer TPG 361)")

            tk.Frame(inner, bg=self.CLR_BORDER, width=1, height=18).pack(
                side='left', padx=10)

            strip['reload_btn'] = ttk.Button(inner, text=self._reload_text(),
                                             style='Aux.TButton',
                                             command=self._on_reload_click)
            strip['reload_btn'].pack(side='right', padx=(6, 0))
            strip['reload_btn'].bind('<ButtonPress-1>', self._on_reload_press, add='+')
            strip['reload_btn'].bind('<ButtonRelease-1>', self._on_reload_release, add='+')
            strip['reload_btn'].bind('<Button-3>',
                                     lambda e: self.open_continuous_logging(), add='+')
            self._add_tooltip(
                strip['reload_btn'],
                "Click: one-shot read-only VISA / GPIB rescan\n"
                "Long-press or right-click: Continuous T & P Logging")

            strip['status_btn'] = ttk.Button(
                inner, text="⚡ Instrument Status", style='Aux.TButton',
                command=self.open_instrument_status)
            strip['status_btn'].pack(side='right', padx=(6, 0))

            if console_button:
                ttk.Button(inner, text="Console", style='Aux.TButton',
                           command=self.open_console).pack(side='right', padx=(6, 0))

            last_line = self._log_lines[-1].strip() if self._log_lines else ""
            ticker = tk.Label(inner, text=last_line, bg=self.CLR_PANEL,
                              fg=self.CLR_TEXT_DIM, font=self.FONT_MONO,
                              anchor='w', cursor='hand2')
            ticker.pack(side='left', fill='x', expand=True, padx=(0, 10))
            ticker.bind("<Button-1>", lambda _e: self.open_console())
            self._add_tooltip(ticker, "Click to open full Console log")
            strip['log_ticker'] = ticker

            self._strips.append(strip)
            self._render_strip(strip)
            self._mark_strip_scanning(strip)
            return strip

        # Temperature snapshot tile. Fixed width: the value grows from "—" to
        # "300.00 K" on every scan and an elastic tile would shove the rest of
        # the strip sideways each time. Clickable to reach temperature config /
        # logging / direct control without adding startup overhead.
        use_wells = bool(selection_chips)
        tile_bg = self.CLR_TILE_OFF_BG if use_wells else self.CLR_PANEL
        tile_stat_style = 'StripWellStat.TLabel' if use_wells else 'StripStat.TLabel'
        tile_dim_style = 'StripWellDim.TLabel' if use_wells else 'StripDim.TLabel'
        tile_cap_fg = self.CLR_TEXT_DIM if use_wells else self.CLR_TEXT_FAINT

        temp_tile = tk.Frame(
            inner, bg=tile_bg, cursor='hand2',
            highlightthickness=1 if use_wells else 0,
            highlightbackground=self.CLR_TILE_OFF_BORDER,
            highlightcolor=self.CLR_TILE_OFF_BORDER,
            padx=8 if use_wells else 0, pady=1 if use_wells else 0)
        temp_tile.pack(side='left', padx=(0, 8 if use_wells else 12))
        temp_cap = tk.Label(temp_tile, text="TEMPERATURE ▾", bg=tile_bg,
                            fg=tile_cap_fg, font=self.FONT_STRIP_CAP,
                            cursor='hand2')
        temp_cap.pack(anchor='w')
        strip['temp_value'] = ttk.Label(temp_tile, text="—", style=tile_stat_style,
                                        width=10, anchor='w', cursor='hand2')
        strip['temp_value'].pack(anchor='w', fill='x')
        strip['temp_sub'] = ttk.Label(temp_tile, text="not scanned yet",
                                      style=tile_dim_style, cursor='hand2')
        strip['temp_sub'].pack(anchor='w')
        strip['temp_tile'] = temp_tile
        self._wire_clickable_tile(
            temp_tile, (temp_tile, temp_cap, strip['temp_value'], strip['temp_sub']),
            temp_cap,
            lambda _e=None, a=temp_tile: self._open_temperature_menu(a),
            "Click to configure or open Temperature controls & logging",
            rest_cap_fg=tile_cap_fg,
            rest_border=self.CLR_TILE_OFF_BORDER if use_wells else None)

        if not use_wells:
            tk.Frame(inner, bg=self.CLR_BORDER, width=1).pack(
                side='left', fill='y', padx=(0, 12))

        # Pressure tile, fed by the opt-in Pfeiffer TPG 361 on a serial
        # port. scan_instruments reads it in the same one-shot pass that
        # reads the temperature and _render_strip fills these two labels
        # from result['pressure'] / result['pressure_units']. With no gauge
        # configured the tile stays dashed -- it is drawn either way so the
        # strip does not change shape when one is added. Clickable to open
        # the Pressure Gauge configuration dialog.
        pres_tile = tk.Frame(
            inner, bg=tile_bg, cursor='hand2',
            highlightthickness=1 if use_wells else 0,
            highlightbackground=self.CLR_TILE_OFF_BORDER,
            highlightcolor=self.CLR_TILE_OFF_BORDER,
            padx=8 if use_wells else 0, pady=1 if use_wells else 0)
        pres_tile.pack(side='left', padx=(0, 10 if use_wells else 12))
        pres_cap = tk.Label(pres_tile, text="PRESSURE ▾", bg=tile_bg,
                            fg=tile_cap_fg, font=self.FONT_STRIP_CAP,
                            cursor='hand2')
        pres_cap.pack(anchor='w')
        strip['pres_value'] = ttk.Label(pres_tile, text="—", style=tile_stat_style,
                                        width=10, anchor='w', cursor='hand2')
        strip['pres_value'].pack(anchor='w', fill='x')
        strip['pres_sub'] = ttk.Label(pres_tile, text="no gauge configured",
                                      style=tile_dim_style, cursor='hand2')
        strip['pres_sub'].pack(anchor='w')
        strip['pres_tile'] = pres_tile
        self._wire_clickable_tile(
            pres_tile, (pres_tile, pres_cap, strip['pres_value'], strip['pres_sub']),
            pres_cap,
            self._open_pressure_from_tile,
            "Click to configure Pressure Gauge (Pfeiffer TPG 361)",
            rest_cap_fg=tile_cap_fg,
            rest_border=self.CLR_TILE_OFF_BORDER if use_wells else None)

        tk.Frame(inner, bg=self.CLR_BORDER, width=1).pack(side='left', fill='y', padx=(0, 12))

        # Reload is packed to the right edge before anything elastic, so pack
        # reserves its width instead of letting the rest squeeze it out.
        # A click rescans the bus; a long press (or right-click) opens the
        # continuous temperature / pressure logging window instead.
        btn_style = 'Action.TButton' if use_wells else 'Aux.TButton'
        btn_gap = 6 if use_wells else 12
        strip['reload_btn'] = ttk.Button(inner, text=self._reload_text(),
                                         style=btn_style,
                                         command=self._on_reload_click)
        strip['reload_btn'].pack(side='right', padx=(btn_gap, 0))
        strip['reload_btn'].bind('<ButtonPress-1>', self._on_reload_press, add='+')
        strip['reload_btn'].bind('<ButtonRelease-1>', self._on_reload_release, add='+')
        strip['reload_btn'].bind('<Button-3>',
                                 lambda e: self.open_continuous_logging(), add='+')
        self._add_tooltip(
            strip['reload_btn'],
            "Click: one-shot read-only VISA / GPIB rescan\n"
            "Long-press or right-click: Continuous T & P Logging")

        if chip_names is None:
            strip['status_btn_q3'] = bool(use_wells)
            strip['status_btn'] = ttk.Button(
                inner,
                text="● Instrument Status" if use_wells else "⚡ Instrument Status",
                style='StatusAccent.TButton' if use_wells else 'Aux.TButton',
                command=self.open_instrument_status)
            strip['status_btn'].pack(side='right', padx=(btn_gap, 0))
            if console_button:
                # Quick Select reaches the console through a button rather
                # than a panel: the log matters when something has gone wrong,
                # and until then it is a wall of text on the screen a newcomer
                # is trying to read. Advanced Options has one open inline.
                ttk.Button(inner, text="Console", style=btn_style,
                           command=self.open_console).pack(side='right',
                                                           padx=(btn_gap, 0))
            if console:
                # The console rides in the strip itself, in the gap between
                # the readings and the buttons. That space was empty on the
                # Advanced strip, and a console block above the strip took a
                # slice of height from the card grid to say the same thing.
                console_tile = tk.Frame(inner, bg=self.CLR_PANEL)
                console_tile.pack(side='left', fill='both', expand=True,
                                  padx=(0, 12))
                ttk.Label(console_tile, text="CONSOLE",
                          style='StripCap.TLabel').pack(anchor='w')
                box = tk.Frame(console_tile, bg=self.CLR_PANEL,
                               highlightthickness=1,
                               highlightbackground=self.CLR_BORDER,
                               highlightcolor=self.CLR_BORDER, takefocus=0)
                box.pack(fill='both', expand=True)
                self._make_console(box, height=3).pack(fill='both', expand=True,
                                                       padx=1, pady=1)

            if selection_chips:
                # The instruments the current selection needs, with their
                # lights. They belong here beside the temperature and the
                # pressure -- this is the bus reading, and the strip is where
                # the rack's state is read. Only the window that HAS a
                # selection builds this: on Advanced Options it was an empty
                # frame, and an empty frame packed to expand still takes its
                # share of the width from whatever else wanted it.
                chip_tile = tk.Frame(inner, bg=self.CLR_PANEL)
                chip_tile.pack(side='left', fill='x', expand=True)
                strip['caption'] = ttk.Label(chip_tile, text="",
                                             style='StripCap.TLabel')
                strip['caption'].pack(anchor='w')
                strip['chips_frame'] = tk.Frame(chip_tile, bg=self.CLR_PANEL)
                strip['chips_frame'].pack(anchor='w', fill='x', pady=(2, 0))
                strip['cols'] = 4
                strip['big'] = True
                strip['pill_chips'] = True

            self._strips.append(strip)
            self._render_strip(strip)
            self._mark_strip_scanning(strip)
            return strip

        # GPIB link tile
        link_tile = tk.Frame(inner, bg=self.CLR_PANEL)
        link_tile.pack(side='left', padx=(0, 12))
        ttk.Label(link_tile, text="GPIB / VISA", style='StripCap.TLabel').pack(anchor='w')
        strip['link_value'] = ttk.Label(link_tile, text="—", style='StripStat.TLabel',
                                        width=4, anchor='w')
        strip['link_value'].pack(anchor='w', fill='x')
        strip['link_sub'] = ttk.Label(link_tile, text="press Rescan VISA",
                                      style='StripDim.TLabel')
        strip['link_sub'].pack(anchor='w')

        tk.Frame(inner, bg=self.CLR_BORDER, width=1).pack(side='left', fill='y', padx=(0, 12))

        # The dot key rides on the INSTRUMENTS caption line instead of taking
        # a column at the right edge. That returns the full strip width to
        # the chips, which is what lets them sit six-up in two rows instead
        # of four-up in three -- the strip is a third shorter for it.
        chip_tile = tk.Frame(inner, bg=self.CLR_PANEL)
        chip_tile.pack(side='left', fill='x', expand=True)
        caption_row = tk.Frame(chip_tile, bg=self.CLR_PANEL)
        caption_row.pack(anchor='w', fill='x')
        ttk.Label(caption_row, text="INSTRUMENTS",
                  style='StripCap.TLabel').pack(side='left')
        self._build_dot_key(caption_row, inline=True).pack(side='left', padx=(14, 0))
        strip['chips_frame'] = tk.Frame(chip_tile, bg=self.CLR_PANEL)
        strip['chips_frame'].pack(anchor='w', fill='x')

        self._strips.append(strip)
        self._set_strip_chips(strip, chip_names)
        self._mark_strip_scanning(strip)
        return strip

    def _wire_clickable_tile(self, container, widgets, cap_label, on_click,
                             tooltip_text, rest_cap_fg=None, rest_border=None):
        """Make a status-strip reading tile clickable with subtle hover cues."""
        idle_fg = rest_cap_fg or self.CLR_TEXT_FAINT

        def _enter(_event=None):
            try:
                cap_label.configure(fg=self.CLR_ACCENT)
                if rest_border is not None:
                    container.configure(highlightbackground=self.CLR_ACCENT,
                                        highlightcolor=self.CLR_ACCENT)
            except tk.TclError:
                pass

        def _leave(_event=None):
            try:
                cap_label.configure(fg=idle_fg)
                if rest_border is not None:
                    container.configure(highlightbackground=rest_border,
                                        highlightcolor=rest_border)
            except tk.TclError:
                pass

        def _click(event=None):
            self._hide_tooltips()
            on_click(event)
            return "break"

        for w in widgets:
            w.bind("<ButtonPress-1>", lambda _e: self._hide_tooltips(), add='+')
            w.bind("<Button-1>", _click, add='+')
            w.bind("<Enter>", _enter, add='+')
            w.bind("<Leave>", _leave, add='+')
        self._add_tooltip(container, tooltip_text)

    def _open_pressure_from_tile(self, _event=None):
        """Dismiss any open overlay popup before opening the Pressure dialog."""
        _OverlayPopup.close_active(restore_focus=False)
        self.open_pressure_gauge_dialog()

    def _open_temperature_utilities(self):
        """Open Advanced Options focused directly on Temperature Utilities."""
        temp_ci = next(
            (i for i, cat in enumerate(CATALOG)
             if cat.get('category') == "Temperature Utilities"),
            None)
        if temp_ci is not None and not self._alive(self._adv_win):
            st = self._adv_state()
            st['view'] = 'list'
            st['cat'] = temp_ci
            st['last_cat'] = temp_ci
            self.open_advanced()
            return
        self.open_advanced()
        if temp_ci is not None:
            self._adv_pick_category(temp_ci)

    def _open_temperature_menu(self, anchor):
        """Popup menu anchored to the Temperature tile for configuration & control."""
        if not self._alive(anchor):
            return
        if _OverlayPopup.is_open_for(anchor):
            _OverlayPopup.close_active(restore_focus=True)
            return
        items = [
            ("TEMPERATURE", None),
            ("Refresh T & P Readings Now", self.refresh_optional_tp_now),
            ("Continuous T & P Logging…", self.open_continuous_logging),
            ("Instrument Status (GPIB Bus Scan)…", self.open_instrument_status),
            None,
            ("Browse Temperature Utilities…", self._open_temperature_utilities),
            None,
            ("DIRECT CONTROL", None),
            ("Lakeshore 350 — Direct Control",
             lambda: self.launch_script("Lakeshore Direct Control")),
            ("Lakeshore 340 — Direct Control",
             lambda: self.launch_script("Lakeshore 340 Direct Control")),
            ("Cryocon 34 — Direct Control",
             lambda: self.launch_script("Cryocon Direct Control")),
            ("CCR — Temp Control (L350 + L340)",
             lambda: self.launch_script("Lakeshore CCR Temp Control")),
        ]
        _OverlayPopup.show(anchor, items, self.FONT_ADV_NAV,
                           self._popup_colours(), initial=0)

    def _build_dot_key(self, parent, inline=False):
        """The colour legend for the instrument dots.

        Without it a grey dot reads as "broken" rather than "switched off",
        which is the question people actually ask of the strip. Protected
        instruments get a hollow ring, not a filled dot: PICA has no reading
        for them at all, so they are neither on nor off -- the word is
        "protected", matching the "(prot.)" the chip itself carries.

        `inline` drops the DOT KEY caption and lays the three items out in a
        single row, for sitting beside the INSTRUMENTS caption rather than in
        a column of its own.
        """
        legend = tk.Frame(parent, bg=self.CLR_PANEL)
        if not inline:
            ttk.Label(legend, text="DOT KEY", style='StripCap.TLabel').pack(anchor='w')
        keyrow = tk.Frame(legend, bg=self.CLR_PANEL)
        keyrow.pack(anchor='w')
        keys = [("●", self.CLR_LIVE, "on"), ("●", self.CLR_TEXT_FAINT, "off")]
        # No protected chip, no ring in the key.
        if NEVER_PROBED_INSTRUMENTS:
            keys.append(("○", self.CLR_TEXT_FAINT, "protected"))
        for glyph, colour, text in keys:
            item = tk.Frame(keyrow, bg=self.CLR_PANEL)
            item.pack(side='left', padx=(0, 8))
            tk.Label(item, text=glyph, bg=self.CLR_PANEL, fg=colour,
                     font=self.FONT_STRIP).pack(side='left', padx=(0, 3))
            tk.Label(item, text=text, bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                     font=self.FONT_STRIP).pack(side='left')
        return legend

    def _chip_names_with_unknown(self):
        """Every known instrument, plus anything new the last scan found."""
        names = self._all_chip_names()
        unknown = sorted((self._last_scan or {}).get('unknown') or {})
        return names + [n for n in unknown if n not in names]

    def _mark_strip_scanning(self, strip):
        """Tell a strip built mid-scan that a scan is already in flight.

        start_scan can only speak to the strips that existed when it ran, and
        the startup scan begins before the Instrument Status window is built.
        Without this the new window comes up saying "press Reload to scan"
        while the scan it is waiting for is already running -- which reads as
        a window that never refreshes, rather than one that is about to.
        """
        if not self._scanning:
            return
        if strip.get('reload_btn'):
            strip['reload_btn'].config(state='disabled', text="⟳ Scanning…")
        if strip.get('link_sub'):
            strip['link_sub'].config(text="scanning the VISA bus…")
        if strip.get('temp_sub') and self._last_scan is None:
            strip['temp_sub'].config(text="scanning the VISA bus…")
        self._paint_streamed_rows(strip)
        self._paint_scan_progress(strip)

    def _set_strip_chips(self, strip, chip_names, render=True):
        """Rebuild one strip's chips, then repaint them from the last scan.

        A chip is in one of three modes: a known instrument (its dot follows
        the scan), a protected one (hollow ring, never probed), or one this
        scan found that the reference table does not list (always lit, marked
        "new" -- it answered, so it is certainly there).
        """
        names_list = list(chip_names)
        needed = self._needed_instruments if strip.get('mark_needed') else set()
        cols = strip.get('cols', 6)
        if strip.get('big'):
            # The selection chips run at reading size, so how many fit on a
            # line depends on the window. Measure rather than guess: a fixed
            # count either wrapped a list that had room to stay on one line,
            # or ran the last chip off the edge of a narrow window. Width is 1
            # until the frame has been mapped, which is what the fallback is
            # for -- the next selection change lays it out for real.
            available = strip['chips_frame'].winfo_width()
            if available > 1:
                step = 135 if strip.get('pill_chips') else 150
                cols = max(2, min(len(names_list) or 1, available // step))
        marked_sig = frozenset(n for n in names_list if n in needed)
        if (strip.get('names') == names_list
                and strip.get('_marked_sig') == marked_sig
                and strip.get('_last_cols') == cols
                and (not names_list or strip.get('chips'))):
            if render:
                self._render_strip(strip)
            return

        frame = strip['chips_frame']
        self._fast_destroy_children(frame)
        strip['chips'] = {}
        strip['chip_cards'] = {}
        strip['names'] = names_list
        strip['_marked_sig'] = marked_sig
        strip['_last_cols'] = cols
        known = _KNOWN_INSTRUMENT_NAMES
        big = strip.get('big')
        card_chips = bool(strip.get('card_chips'))
        pill_chips = bool(strip.get('pill_chips'))
        if card_chips:
            for c in range(cols):
                frame.columnconfigure(c, weight=1, uniform='chip')
        for i, name in enumerate(names_list):
            marked = name in needed
            if name in NEVER_PROBED_INSTRUMENTS:
                mode, glyph, colour = 'protected', "○", self.CLR_TEXT_FAINT
                text, fg = f"{name} (prot.)", self.CLR_TEXT_DIM
            elif name not in known:
                mode, glyph, colour = 'unknown', "●", self.CLR_LIVE
                text, fg = f"{name} (new)", self.CLR_TEXT
            else:
                mode, glyph, colour = None, "●", self.CLR_TEXT_FAINT
                text, fg = name, self.CLR_TEXT_DIM

            if card_chips or pill_chips:
                chip_bg = self.CLR_TILE_OFF_BG
                chip_border = self.CLR_TILE_OFF_BORDER
                chip = tk.Frame(
                    frame, bg=chip_bg, highlightthickness=1,
                    highlightbackground=chip_border,
                    highlightcolor=chip_border,
                    cursor='hand2' if card_chips else '')
                if card_chips:
                    chip.grid(row=i // cols, column=i % cols, sticky='ew',
                              padx=3, pady=3)
                else:
                    chip.grid(row=i // cols, column=i % cols, sticky='w',
                              padx=(0, 5), pady=(0, 2))
                accent_bar = None
                if marked:
                    accent_bar = tk.Frame(chip, bg=self.CLR_ACCENT, width=3)
                    accent_bar.pack(side='left', fill='y')
                dot = tk.Label(chip, text=glyph, bg=chip_bg, fg=colour,
                               font=self.FONT_STRIP if pill_chips else self.FONT_DOT,
                               cursor='hand2' if card_chips else '')
                dot.pack(side='left', padx=(5 if not marked else 4, 3),
                         pady=2 if card_chips else 0)
                disp_text = text
                if card_chips and len(text) > 20:
                    disp_text = text[:19] + "…"
                label_font = self.FONT_STRIP_BOLD if marked else self.FONT_STRIP
                lbl = tk.Label(chip, text=disp_text, bg=chip_bg, fg=fg,
                               font=label_font, anchor='w',
                               cursor='hand2' if card_chips else '')
                lbl.pack(side='left', fill='x' if card_chips else 'none',
                         expand=card_chips, padx=(0, 6),
                         pady=2 if card_chips else 0)
                if card_chips:
                    for w in (chip, dot, lbl) + ((accent_bar,) if accent_bar else ()):
                        w.bind('<Button-1>',
                               lambda _e, n=name, s=strip: self._jump_to_status_chip(s, n))
                    if disp_text != text:
                        self._add_tooltip(chip, text)
                strip['chip_cards'][name] = (chip, accent_bar, marked)
            else:
                chip = tk.Frame(frame, bg=self.CLR_PANEL)
                chip.grid(row=i // cols, column=i % cols, sticky='w', padx=(0, 10))
                if marked:
                    tk.Frame(chip, bg=self.CLR_ACCENT, width=4, height=14).pack(
                        side='left', fill='y', padx=(0, 5))
                dot = tk.Label(chip, text=glyph, bg=self.CLR_PANEL, fg=colour,
                               font=self.FONT_CHIP_DOT if big else self.FONT_DOT)
                dot.pack(side='left', padx=(0, 5))
                if big:
                    label_font = self.FONT_CHIP_BOLD if marked else self.FONT_CHIP
                else:
                    label_font = self.FONT_STRIP_BOLD if marked else self.FONT_STRIP
                lbl = tk.Label(chip, text=text, bg=self.CLR_PANEL, fg=fg,
                               font=label_font)
                lbl.pack(side='left')
            strip['chips'][name] = (dot, lbl, mode)
        if render:
            self._render_strip(strip)

    def _style_chip_card(self, strip, name, live, mode):
        """Apply crisp online/offline tile fill & border on framed chip cards/pills."""
        cards = strip.get('chip_cards')
        if not cards or name not in cards:
            return
        widgets = strip['chips'].get(name)
        if not widgets:
            return
        dot, lbl, _mode = widgets
        chip, _bar, marked = cards[name]
        if mode == 'unknown' and live:
            bg, border, fg = self.CLR_SCAN_NEW_BG, self.CLR_ACCENT, self.CLR_SCAN_NEW_FG
        elif live:
            bg, border, fg = self.CLR_TILE_ON_BG, self.CLR_TILE_ON_BORDER, self.CLR_TILE_ON_FG
        else:
            bg, border, fg = self.CLR_TILE_OFF_BG, self.CLR_TILE_OFF_BORDER, self.CLR_TEXT_DIM
        try:
            chip.config(bg=bg, highlightbackground=border, highlightcolor=border)
            dot.config(bg=bg)
            lbl.config(bg=bg, fg=fg,
                       font=self.FONT_STRIP_BOLD if (live or marked) else self.FONT_STRIP)
        except tk.TclError:
            pass

    def _render_strip(self, strip):
        """Paint the most recent scan result into one strip or window.

        Every part is optional: a Quick Select strip has no link tile, and
        the Instrument Status window has no temperature tile.
        """
        r = self._last_scan
        if r is None:
            return
        if not r['available'] or r['error']:
            msg = r['error'] or "PyVISA not installed"
            for key in ('temp_value', 'pres_value', 'link_value'):
                if strip.get(key):
                    strip[key].config(text="—")
            for key in ('temp_sub', 'link_sub'):
                if strip.get(key):
                    strip[key].config(text=msg)
            if strip.get('status_btn'):
                if strip.get('status_btn_q3'):
                    strip['status_btn'].config(text="● Instrument Status")
                else:
                    strip['status_btn'].config(text="⚡ Instrument Status")
            err_label = "PyVISA missing" if not r['available'] else "VISA Error"
            if strip.get('status_badge_lbl'):
                try:
                    strip['status_badge'].config(
                        bg=self.CLR_ERR_BG, highlightbackground=self.CLR_ERR_FG,
                        highlightcolor=self.CLR_ERR_FG)
                    strip['status_badge_dot'].config(
                        bg=self.CLR_ERR_BG, fg=self.CLR_ERR_FG)
                    strip['status_badge_lbl'].config(
                        bg=self.CLR_ERR_BG, fg=self.CLR_ERR_FG,
                        text=err_label)
                except tk.TclError:
                    pass
            self._set_status_header_pill(
                strip, err_label,
                bg=self.CLR_ERR_BG, fg=self.CLR_ERR_FG,
                dot=self.CLR_ERR_FG, border=self.CLR_ERR_FG)
            for name, (dot, lbl, mode) in strip['chips'].items():
                if mode == 'protected':
                    continue
                dot._pica_live = False
                dot.config(fg=self.CLR_TEXT_FAINT)
                lbl.config(fg=self.CLR_TEXT_DIM)
                self._style_chip_card(strip, name, False, mode)
            self._update_status_info_bar(strip)
            if strip is getattr(self, 'quick_strip', None):
                self._update_launch_readiness()
            if strip.get('raw'):
                self._schedule_raw(strip)
            return

        detected = r['detected']
        n_found = sum(1 for v in detected.values() if v)
        n_known = len(KNOWN_INSTRUMENTS)

        n_new = len(r.get('unknown') or {})
        new_tail = f" · +{n_new} new" if n_new else ""
        if strip.get('link_value'):
            strip['link_value'].config(
                text=str(n_found), foreground=self.CLR_OK if n_found else self.CLR_TEXT)
            strip['link_sub'].config(
                text=f"of {n_known} known{new_tail} · scan {r['timestamp']}")
        if strip.get('status_badge_lbl'):
            badge_bg = self.CLR_TILE_ON_BG if n_found else self.CLR_TILE_OFF_BG
            badge_fg = self.CLR_TILE_ON_FG if n_found else self.CLR_TEXT_DIM
            badge_border = self.CLR_TILE_ON_BORDER if n_found else self.CLR_TILE_OFF_BORDER
            dot_fg = self.CLR_LIVE if n_found else self.CLR_TEXT_FAINT
            try:
                strip['status_badge'].config(
                    bg=badge_bg, highlightbackground=badge_border,
                    highlightcolor=badge_border)
                strip['status_badge_dot'].config(bg=badge_bg, fg=dot_fg)
                strip['status_badge_lbl'].config(
                    bg=badge_bg, fg=badge_fg,
                    text=f"{n_found} of {n_known} online{new_tail}")
            except tk.TclError:
                pass
        elapsed_tail = (f" · {r['elapsed_s']:.1f} s"
                        if r.get('elapsed_s') is not None else "")
        if n_found or n_new:
            self._set_status_header_pill(
                strip, f"{n_found} / {n_known} online{new_tail}{elapsed_tail}",
                bg=self.CLR_TILE_ON_BG, fg=self.CLR_TILE_ON_FG,
                dot=self.CLR_LIVE, border=self.CLR_OK)
        else:
            self._set_status_header_pill(
                strip, f"0 / {n_known} online{elapsed_tail}",
                bg=self.CLR_TILE_OFF_BG, fg=self.CLR_TEXT_DIM,
                dot=self.CLR_TEXT_FAINT, border=self.CLR_BORDER_CRISP)
        if strip.get('status_btn'):
            # The button carries the headline the chips used to: how much of
            # the rack answered, without any of it on screen.
            if strip.get('status_btn_q3'):
                strip['status_btn'].config(
                    text=f"● Instrument Status · {n_found}/{n_known}{new_tail}")
            else:
                strip['status_btn'].config(
                    text=f"⚡ Instrument Status   {n_found}/{n_known} on the bus{new_tail}")

        # Temperature and pressure keep independent "as of" timestamps so a
        # pressure-only refresh never stamps an older temperature reading with
        # a new time.
        temp_as_of = r.get('temp_at') or r.get('readings_at') or r['timestamp']
        pres_as_of = r.get('pressure_at') or r.get('readings_at') or r['timestamp']
        compact = bool(strip.get('compact'))
        pending = bool(r.get('sensors_pending'))
        if strip.get('temp_value'):
            if r['temperature'] is not None:
                units = r.get('temp_units', 'K')
                strip['temp_value'].config(text=f"{r['temperature']:.2f} {units}")
                src = r.get('temp_source') or ""
                if compact:
                    short_src = (src.replace("Lakeshore 350", "L350")
                                    .replace("Lakeshore 340", "L340")
                                    .replace("Cryocon 34", "CC34")
                                    .replace(" · Input A", ""))
                    strip['temp_sub'].config(text=f"{short_src} · {temp_as_of}")
                else:
                    strip['temp_sub'].config(text=f"{src} · as of {temp_as_of}")
            elif pending:
                strip['temp_value'].config(text="—")
                strip['temp_sub'].config(
                    text="reading…" if compact else "reading after bus scan…")
            else:
                strip['temp_value'].config(text="—")
                fallback_t = ("optional" if compact
                              else "no Lakeshore / Cryocon (optional)")
                strip['temp_sub'].config(text=r.get('temp_note') or fallback_t)

        if strip.get('pres_value'):
            if r.get('pressure') is not None:
                # Vacuum spans decades, so the tile is always in exponent
                # form -- "1.0E-06 mbar" reads at a glance where 0.000001
                # does not.
                units = r.get('pressure_units') or "mbar"
                strip['pres_value'].config(text=f"{r['pressure']:.1E} {units}")
                if compact:
                    strip['pres_sub'].config(text=f"TPG361 · {pres_as_of}")
                else:
                    strip['pres_sub'].config(
                        text=f"{r['pressure_source']} · as of {pres_as_of}")
            elif pending:
                strip['pres_value'].config(text="—")
                if r.get('pressure_configured'):
                    strip['pres_sub'].config(
                        text="reading…" if compact else "reading after bus scan…")
                else:
                    strip['pres_sub'].config(
                        text="optional" if compact else "optional (not configured)")
            elif r.get('pressure_busy'):
                strip['pres_value'].config(text="—")
                strip['pres_sub'].config(text="port in use (optional)")
            elif r.get('pressure_not_connected'):
                # Most runs do not have the Pfeiffer TPG 361 hooked up; show
                # a calm optional status rather than a raw VISA error code.
                strip['pres_value'].config(text="—")
                strip['pres_sub'].config(
                    text="not connected (optional)")
            elif r.get('pressure_error'):
                # An underrange at the bottom of a pump-down is a state, not
                # a failure, so whatever the gauge said goes in the sub-line
                # verbatim rather than being flattened to "error".
                strip['pres_value'].config(text="—")
                strip['pres_sub'].config(text=f"{r['pressure_error']}")
            else:
                strip['pres_value'].config(text="—")
                strip['pres_sub'].config(
                    text="optional" if compact else "optional (not configured)")

        for name, (dot, lbl, mode) in strip['chips'].items():
            if mode == 'protected':
                # PICA never speaks to it, so it has no state to report. The
                # ring stays hollow and grey whatever the scan says.
                continue
            live = mode == 'unknown' or bool(detected.get(name))
            dot._pica_live = live
            if live:
                dot.config(fg=self.CLR_LIVE)
                lbl.config(fg=self.CLR_TEXT)
            else:
                dot.config(fg=self.CLR_TEXT_FAINT)
                lbl.config(fg=self.CLR_TEXT_DIM)
            self._style_chip_card(strip, name, live, mode)

        self._update_status_info_bar(strip)
        if strip is getattr(self, 'quick_strip', None):
            self._update_launch_readiness()

        if strip.get('raw'):
            self._schedule_raw(strip)

    def _blink_tick(self):
        """Pulse the dots of the instruments that answered the last scan.

        Only live chips blink -- absent and protected instruments keep their
        static colour, so motion in the strip always means "this one is on the
        bus right now". Rescheduled unconditionally; a destroyed root simply
        stops the chain when Tk raises on the next config.
        """
        self._blink_on = not self._blink_on
        try:
            if self._live_chips:
                colour = self.CLR_LIVE if self._blink_on else self.CLR_LIVE_DIM
                for strip in self._strips:
                    chips = strip['chips']
                    if not chips:
                        continue
                    for name in self._live_chips:
                        widgets = chips.get(name)
                        if widgets and widgets[2] != 'protected':
                            widgets[0].config(fg=colour)
            self.root.after(650, self._blink_tick)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------- body
    def _build_body(self):
        body = ttk.Frame(self.root)
        body.pack(side='top', fill='both', expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        self._build_rail(body)

        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky='nsew', padx=(0, 12), pady=12)
        right.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)

        self._build_toolbar(right)
        # The main screen IS the Quick Select view. It carries no tab and no
        # name of its own -- it stopped being one view among several when
        # Browse All Modules became the Advanced Options window (Ctrl+Shift+A).
        self._build_quick(right)

    def start_in_advanced(self):
        """Open as Advanced Options alone, the main window hidden.

        pica-gui and run_pica.py start here. The Quick Select window stays
        withdrawn until Home brings it up, closing Advanced Options while it
        is still hidden quits PICA, and the standalone VISA/GPIB scanner is
        not auto-opened (the Instrument Status window already shows the bus).
        """
        self._advanced_start = True
        self.root.withdraw()
        # Cancel the main-window reveal backstop while hidden, and move the
        # startup Instrument Status + Advanced Options sequence up so startup
        # does not sit idle for 700 ms.
        for attr in ('_reveal_after', '_startup_status_after'):
            pending = getattr(self, attr, None)
            if pending is not None:
                setattr(self, attr, None)
                try:
                    self.root.after_cancel(pending)
                except (tk.TclError, ValueError):
                    pass
        if not self._startup_status_shown:
            self._startup_status_after = self.root.after(
                150, self._open_startup_status)
        # After the startup Instrument Status window (150 ms), so Advanced
        # Options lands on top of it.
        self.root.after(250, self.open_advanced)

    def _main_hidden(self):
        try:
            return self.root.state() == 'withdrawn'
        except tk.TclError:
            return False

    def _dialog_master(self):
        """The window a dialog is made transient to.

        On Windows a window transient to a withdrawn master is not shown, so
        while the main window is hidden (start_in_advanced) dialogs belong to
        Advanced Options instead.
        """
        if (self._main_hidden() and self._adv_win is not None
                and self._adv_win.winfo_exists()):
            return self._adv_win
        return self.root

    def _focus_main(self):
        """Bring the main (Quick Select) window back to the front.

        Only zooms when restoring from withdrawn/iconic so shortcuts like
        Ctrl+F never maximize an intentionally un-maximized Home window.
        """
        try:
            was_hidden = self.root.state() in ('withdrawn', 'iconic')
        except tk.TclError:
            was_hidden = False
        self.root.deiconify()
        if was_hidden:
            try:
                self.root.state('zoomed')
            except tk.TclError:
                pass
        self._reveal()
        self.root.lift()
        self.root.focus_force()
        self.root.after_idle(self._fit_recent)

    def _build_toolbar(self, parent):
        """Top-right icon buttons, carried over from the v1 launcher.

        v1 put the VISA/GPIB scanner and the Plotter Utility one click away
        instead of two menu levels down, and they are the two utilities that
        get used at the start and the end of every session. Same icons, same
        order, same tooltips, so muscle memory transfers.
        """
        toolbar = ttk.Frame(parent)
        toolbar.grid(row=0, column=0, sticky='e', pady=(0, 6))

        # Grouped v2.2 trays: [Cite]  [Diagnostics · Status · Scanner | Plotter · Relaunch]
        tools_tray = tk.Frame(
            toolbar, bg=self.CLR_PANEL, highlightthickness=1,
            highlightbackground=self.CLR_BORDER_CRISP,
            highlightcolor=self.CLR_BORDER_CRISP, padx=3, pady=2, takefocus=0)
        tools_tray.pack(side='right')

        relaunch_button = ttk.Button(
            tools_tray, text=self._icon('relaunch'), width=3,
            style='ToolbarIcon.TButton',
            command=lambda: self.relaunch_pica(advanced=False))
        relaunch_button.pack(side='right', padx=(2, 0))
        self._add_tooltip(relaunch_button, "Restart PICA Launcher (Home)")

        plotter_button = ttk.Button(tools_tray, text=self._icon('plotter'), width=3,
                                    style='ToolbarIcon.TButton',
                                    command=self._launch_plotter_utility)
        plotter_button.pack(side='right', padx=(2, 0))
        self._add_tooltip(plotter_button, "Plotter Utility")

        tk.Frame(tools_tray, bg=self.CLR_BORDER_STRONG, width=1, height=18).pack(
            side='right', padx=4, pady=2)

        gpib_button = ttk.Button(tools_tray, text=self._icon('scanner'), width=3,
                                 style='ToolbarIcon.TButton',
                                 command=self._launch_gpib_scanner)
        gpib_button.pack(side='right', padx=(2, 0))
        self._add_tooltip(gpib_button, "VISA/GPIB Scanner")

        visa_button = ttk.Button(tools_tray, text=self._icon('visa_scanner'), width=3,
                                 style='ToolbarIcon.TButton',
                                 command=self.open_instrument_status)
        visa_button.pack(side='right')
        self._add_tooltip(visa_button, "Instrument Status (VISA / GPIB Live Status)")

        cite_tray = tk.Frame(
            toolbar, bg=self.CLR_PANEL, highlightthickness=1,
            highlightbackground=self.CLR_BORDER_CRISP,
            highlightcolor=self.CLR_BORDER_CRISP, padx=3, pady=2, takefocus=0)
        cite_tray.pack(side='right', padx=(0, 8))

        cite_button = ttk.Button(cite_tray, text=self._icon('cite'), width=3,
                                 style='ToolbarIcon.TButton',
                                 command=self.show_cite)
        cite_button.pack(side='right')
        self._add_tooltip(cite_button, "Cite PICA")

    # ------------------------------------------------------------ search (Ctrl+F)
    # One fuzzy search over everything the launcher can start, opened with
    # Ctrl+F (or View > Search Modules…). It comes up centred over the window
    # the key was pressed in -- the main window or Advanced Options -- with
    # its own entry; the matches appear under it, with the highlighted
    # match's card beside them. Enter launches, Escape or a click outside
    # closes, Up / Down move through the list.
    #
    # It is a frame PLACED over that window, not a window of its own. A
    # borderless popup window cannot be relied on to take the keyboard focus
    # on Windows (letters typed into one went nowhere and it flickered as it
    # was rebuilt), and it outlives or hides behind the window that opened
    # it. The overlay is built once per window, takes the focus like any
    # other field, and goes away with its window.
    #
    # Every timer here is scheduled AND cancelled on self.root, which lives as
    # long as the launcher. Cancelling a timer through a different widget
    # than the one that scheduled it leaves a dead Tcl command registered on
    # the scheduling widget, and destroying that widget then raises -- which
    # is what left the Advanced Options window half torn down and impossible
    # to close.
    #
    # The ranking lives in pica/module_info.py (search_modules) and has no Tk
    # in it, so it is tested on its own.
    SEARCH_DEBOUNCE_MS = 80     # pause in typing before the list refreshes
    SEARCH_WIDTH = 1240         # fixed max panel width; narrower on small windows
    SEARCH_HEIGHT = 760         # fixed max panel height; scaled to window height
    SEARCH_HINT = ("Type a module, an instrument, a quantity or an input field "
                   "— for example  k2400 rt,  lakeshore 340,  dielectric,  "
                   "pyro.")
    _SEARCH_IGNORED_KEYS = ("Up", "Down", "Prior", "Next", "Return", "KP_Enter",
                            "Escape", "Tab", "Shift_L", "Shift_R", "Control_L",
                            "Control_R", "Alt_L", "Alt_R", "Caps_Lock")

    # --- opening and closing -------------------------------------------------
    def _search_window_for(self, widget=None):
        """The window a search should open over: Advanced Options or main.

        Ctrl+F from Advanced Options searches there; from anywhere else (the
        main window, the console, the Instrument Status window) it opens over
        the main window, which is brought to the front.
        """
        top = None
        try:
            if isinstance(widget, str):
                widget = self.root.nametowidget(widget)
            if widget is not None and hasattr(widget, 'winfo_toplevel'):
                top = widget.winfo_toplevel()
        except (tk.TclError, KeyError):
            top = None
        adv = self._adv_win
        if adv is not None and top is adv and self._alive(adv):
            return adv
        return self.root

    def _search_shortcut(self, event=None):
        """Ctrl+F, from any widget of the launcher."""
        self.open_search(self._search_window_for(
            getattr(event, 'widget', None)))
        return "break"

    def open_search(self, window=None):
        """Open the search panel centred over `window` (default: main)."""
        # Dismiss any open dropdown overlay first so its trigger regains focus
        # before we snapshot `returning` and open the search panel.
        _OverlayPopup.close_active(restore_focus=True)
        window = window if window is not None else self.root
        if not self._alive(window):
            window = self.root
        if self._search_owner is not None and self._search_window is not window:
            self.close_search(restore_focus=False)
        # Where the keyboard focus was, so Escape or a launch hands it back.
        # Read before the window is raised: raising it moves the focus.
        returning = None
        if self._search_owner is None:
            try:
                returning = window.focus_get()
            except (tk.TclError, KeyError):
                returning = None
        if window is self.root:
            self._focus_main()
        else:
            try:
                window.deiconify()
                window.lift()
            except tk.TclError:
                pass
        self._hide_hover()
        panel = self._search_panel_for(window)
        entry = panel['entry']
        if self._search_owner is None:
            panel['return_focus'] = returning
        self._search_owner = entry
        self._search_window = window
        self._search_win = panel['frame']
        self._search_list = panel['list']
        self._search_card = panel['card']
        if not entry.get().strip():
            self._show_search_hint(panel)
        else:
            self.run_search(entry)
        self._place_search_panel(force=True)
        entry.focus_set()
        entry.select_range(0, 'end')
        entry.icursor('end')
        return entry

    def close_search(self, restore_focus=True):
        """Hide the search panel; the typed text is kept for next time."""
        entry = self._search_owner
        frame = self._search_win
        window = self._search_window
        self._search_owner = None
        self._search_window = None
        self._search_win = None
        self._search_list = None
        self._search_card = None
        self._search_results = []
        if entry is not None:
            self._cancel_search_timer(entry)
            entry._search_shown = None
        self._hide_tooltips()
        if frame is not None:
            try:
                frame.place_forget()
            except tk.TclError:
                pass
        panel = self._search_panels.get(str(window)) if window is not None else None
        if panel is not None:
            panel['_placed'] = False
            panel['_last_geom'] = None
        if restore_focus and window is not None and self._alive(window):
            back = panel.get('return_focus') if panel else None
            try:
                if back is not None and self._alive(back):
                    back.focus_set()
                else:
                    window.focus_set()
            except tk.TclError:
                pass

    # Kept under its old name: the Advanced Options close path and the
    # tests call it.
    def _close_search(self):
        self.close_search(restore_focus=False)

    # --- the panel -------------------------------------------------------------
    def _search_panel_for(self, window):
        """The search panel for this window, built on first use."""
        key = str(window)
        panel = self._search_panels.get(key)
        if panel is not None and self._alive(panel['frame']):
            return panel

        frame = tk.Frame(window, bg=self.CLR_PANEL, highlightthickness=2,
                         highlightbackground=self.CLR_ACCENT,
                         highlightcolor=self.CLR_ACCENT)
        head = tk.Frame(frame, bg=self.CLR_PANEL)
        head.pack(fill='x', padx=14, pady=(10, 4))
        tk.Label(head, text="Search modules", bg=self.CLR_PANEL,
                 fg=self.CLR_ACCENT, font=self.FONT_CARD).pack(side='left')
        status = tk.Label(head, text="Esc closes", bg=self.CLR_PANEL,
                          fg=self.CLR_TEXT_FAINT, font=self.FONT_STRIP)
        status.pack(side='right')

        box = tk.Frame(frame, bg=self.CLR_PANEL2, highlightthickness=1,
                       highlightbackground=self.CLR_BORDER,
                       highlightcolor=self.CLR_BORDER, takefocus=0)
        box.pack(fill='x', padx=14, pady=(0, 8))
        tk.Label(box, text=self._icon('search'), bg=self.CLR_PANEL2, fg=self.CLR_TEXT_DIM,
                 font=(self._icon_family, self.FONT_SIZE_BASE)).pack(side='left', padx=(8, 4))
        var = tk.StringVar()
        entry = tk.Entry(box, textvariable=var, relief='flat',
                         bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
                         insertbackground=self.CLR_TEXT, font=self.FONT_COMBO,
                         highlightthickness=0)
        entry.pack(side='left', fill='x', expand=True, ipady=6, padx=(0, 8))
        entry._search_var = var
        entry._search_after = None      # pending debounced search
        entry._search_shown = None      # query the list on screen is for

        keys = tk.Label(frame, text="Up / Down choose   ·   Enter / double-click launches   ·   "
                                    "Folder opens directory   ·   Esc closes",
                        bg=self.CLR_PANEL, fg=self.CLR_TEXT_FAINT,
                        font=self.FONT_STRIP, anchor='w')
        keys.pack(side='bottom', fill='x', padx=14, pady=(6, 8))

        stage = tk.Frame(frame, bg=self.CLR_PANEL)
        stage.pack(side='top', fill='both', expand=True)

        hint_pane = tk.Frame(stage, bg=self.CLR_PANEL2, padx=24, pady=24)
        hint = tk.Label(hint_pane, text=self.SEARCH_HINT, bg=self.CLR_PANEL2,
                        fg=self.CLR_TEXT_DIM, font=self.FONT_BASE,
                        justify='center', anchor='center', wraplength=900)
        hint.pack(expand=True, fill='both')

        empty_pane = tk.Frame(stage, bg=self.CLR_PANEL2, padx=24, pady=24)
        empty = tk.Label(empty_pane, text="No module matches that. Try an "
                                          "instrument (2400, lakeshore, lcr), a "
                                          "quantity (resistance, dielectric, pyro) "
                                          "or a protocol (rt, iv, sensing).",
                         bg=self.CLR_PANEL2, fg=self.CLR_TEXT_DIM,
                         font=self.FONT_BASE, justify='center', anchor='center',
                         wraplength=900)
        empty.pack(expand=True, fill='both')

        body = tk.Frame(stage, bg=self.CLR_PANEL)
        left = tk.Frame(body, bg=self.CLR_PANEL, width=640)
        left.pack_propagate(False)
        left.pack(side='left', fill='y', padx=(10, 0), pady=(0, 2))
        scroll = ttk.Scrollbar(left, orient='vertical')
        row_list = _SearchRowList(
            left,
            bg=self.CLR_PANEL,
            row_alt=self.CLR_PANEL2,
            fg=self.CLR_TEXT,
            select_bg=self.CLR_ACCENT,
            select_fg=self.CLR_TEXT_LIGHT,
            row_font=self.FONT_BASE,
            folder_icon=self._icon('folder'),
            icon_font=(self._icon_family, self.FONT_SIZE_BASE - 2),
            strip_font=('Segoe UI', self.FONT_SIZE_BASE - 3),
            border_color=self.CLR_BORDER_STRONG,
            hover_bg=self.CLR_ACCENT_SOFT,
            accent_color=self.CLR_ACCENT,
            on_select=self._search_select,
            on_launch=self._search_launch,
            on_folder=self._search_open_folder,
            on_tooltip=self._add_tooltip,
            on_hide_tooltip=self._hide_tooltips,
            script_paths=self.SCRIPT_PATHS,
            yscrollcommand=scroll.set,
            max_rows=self.SEARCH_ROWS,
            row_height=34,
        )
        scroll.configure(command=row_list.yview)
        scroll.pack(side='right', fill='y')
        row_list.pack(side='left', fill='both', expand=True)

        tk.Frame(body, bg=self.CLR_BORDER, width=1).pack(side='left', fill='y',
                                                         pady=(0, 2))
        card_box = tk.Frame(body, bg=self.CLR_PANEL2)
        card_box.pack(side='left', fill='both', expand=True, padx=(0, 10),
                      pady=(0, 2))
        card_scroll = ttk.Scrollbar(card_box, orient='vertical')
        card_vp = _ScrollViewport(card_box, bg=self.CLR_PANEL2, step=28,
                                  yscrollcommand=card_scroll.set)
        card_scroll.configure(command=card_vp.yview)
        card_scroll.pack(side='right', fill='y')
        card_vp.pack(side='left', fill='both', expand=True)
        card = tk.Frame(card_vp.content, bg=self.CLR_PANEL2, padx=14, pady=10)
        card.pack(fill='x', expand=True)

        def _card_wheel(event, vp=card_vp):
            if getattr(event, 'num', None) == 4:
                delta = -2
            elif getattr(event, 'num', None) == 5:
                delta = 2
            else:
                delta = -2 if event.delta > 0 else 2 if event.delta < 0 else 0
            if delta:
                vp.yview_scroll(delta, 'units')
            return "break"

        for w in (card_vp, card_vp.content, card):
            w.bind("<MouseWheel>", _card_wheel, add='+')
            w.bind("<Button-4>", _card_wheel, add='+')
            w.bind("<Button-5>", _card_wheel, add='+')

        entry.bind("<KeyRelease>", lambda e: self._search_typed(entry, e))
        entry.bind("<Down>", lambda _e: self._search_move(entry, +1))
        entry.bind("<Up>", lambda _e: self._search_move(entry, -1))
        entry.bind("<Next>", lambda _e: self._search_move(entry, self.SEARCH_ROWS))
        entry.bind("<Prior>", lambda _e: self._search_move(entry, -self.SEARCH_ROWS))
        entry.bind("<Return>", lambda _e: self._search_return(entry))
        entry.bind("<KP_Enter>", lambda _e: self._search_return(entry))
        entry.bind("<Escape>", lambda _e: self._search_escape(entry))
        entry.bind("<FocusOut>", lambda _e: self._search_focus_out(entry))
        entry.bind("<Destroy>", lambda _e: self._search_box_destroyed(entry),
                   add='+')
        # A click anywhere else in this window closes the panel; a resize
        # re-centres it. Every widget carries its toplevel in its bindtags,
        # so one binding on the window sees every click in it.
        window.bind("<Button-1>",
                    lambda e: self._search_click_elsewhere(entry, e), add='+')
        window.bind("<Configure>",
                    lambda e: self._search_window_resized(window, e), add='+')

        panel = {'frame': frame, 'entry': entry, 'status': status,
                 'stage': stage, 'hint_pane': hint_pane, 'hint': hint,
                 'empty_pane': empty_pane, 'empty': empty,
                 'body': body, 'left': left, 'keys': keys,
                 'list': row_list, 'card': card, 'card_vp': card_vp,
                 'card_wheel': _card_wheel, 'return_focus': None,
                 '_mode': None, '_last_keys': None, '_last_geom': None,
                 '_card_wrap': self.INFO_WRAP, '_placed': False}
        self._search_panels[key] = panel
        return panel

    def _current_panel(self):
        window = self._search_window
        return self._search_panels.get(str(window)) if window is not None else None

    def _set_search_mode(self, panel, mode):
        if panel.get('_mode') == mode:
            return
        for part in ('hint_pane', 'empty_pane', 'body'):
            panel[part].pack_forget()
        if mode == 'hint':
            panel['hint_pane'].pack(fill='both', expand=True,
                                    padx=14, pady=(0, 2))
        elif mode == 'empty':
            panel['empty_pane'].pack(fill='both', expand=True,
                                     padx=14, pady=(0, 2))
        elif mode == 'results':
            panel['body'].pack(fill='both', expand=True)
        panel['_mode'] = mode

    def _set_search_status(self, panel, text):
        status = panel.get('status')
        if status is not None and panel.get('_last_status') != text:
            panel['_last_status'] = text
            try:
                status.configure(text=text)
            except tk.TclError:
                pass

    def _show_search_hint(self, panel):
        self._set_search_mode(panel, 'hint')
        self._set_search_status(panel, "Esc closes")
        panel['_last_keys'] = None
        self._search_results = []

    def _place_search_panel(self, force=False):
        """Centre the fixed-size search panel near the top of its window.

        Dimensions depend solely on the host window size so typing,
        switching between hint/empty/results, or changing match counts never
        makes the overlay jump or pop between sizes.
        """
        frame, window = self._search_win, self._search_window
        if frame is None or window is None:
            return
        try:
            panel = self._current_panel()
            win_w = window.winfo_width()
            win_h = window.winfo_height()
            if win_w <= 1 or win_h <= 1:
                window.update_idletasks()
                win_w = window.winfo_width()
                win_h = window.winfo_height()
            width = min(self.SEARCH_WIDTH, max(320, win_w - 40))
            y = max(12, int(win_h * 0.05))
            height = min(self.SEARCH_HEIGHT, max(240, win_h - 2 * y))
            if y + height > win_h - 12:
                y = max(12, win_h - height - 12)
            geom = (width, height, y)
            if (not force and panel is not None and panel.get('_placed')
                    and panel.get('_last_geom') == geom):
                return
            if panel is not None:
                # Smoothly monotonic split across all window widths: the card
                # caps at INFO_WRAP + 56 on wide windows and scales gently on
                # narrower ones so the list never suddenly shrinks at 900 px.
                card_w = min(self.INFO_WRAP + 56,
                             max(200, int((width - 28) * 0.44)))
                list_w = max(200, width - card_w - 28)
                panel['left'].configure(width=list_w)
                panel['list'].set_viewport_width(max(120, list_w - 20))
                card_wrap = max(160, min(self.INFO_WRAP, card_w - 50))
                wrap_changed = panel.get('_card_wrap') != card_wrap
                panel['_card_wrap'] = card_wrap
                wrap_msg = max(240, width - 96)
                if panel.get('_last_wrap') != wrap_msg:
                    panel['_last_wrap'] = wrap_msg
                    for part in ('hint', 'empty'):
                        panel[part].configure(wraplength=wrap_msg)
                if wrap_changed and panel.get('_mode') == 'results':
                    self._search_refresh_card()
            frame.place(relx=0.5, y=y, anchor='n', width=width, height=height)
            frame.lift()
            if panel is not None:
                panel['_placed'] = True
                panel['_last_geom'] = geom
        except tk.TclError:
            pass

    def _search_window_resized(self, window, event):
        if event.widget is not window:
            return      # a child's <Configure>, not the window's own
        if self._search_window is window and self._search_win is not None:
            self._place_search_panel()

    # --- typing ----------------------------------------------------------------
    def _search_focus_out(self, entry):
        # Tab, or a click on another field of this window, moves the focus
        # on: close the panel. The focus leaving the application (another
        # program in front) is no reason to close it.
        self.root.after_idle(lambda: self._search_close_if_focus_left(entry))

    def _search_close_if_focus_left(self, entry):
        if self._search_owner is not entry:
            return
        try:
            focused = entry.focus_get()
        except (tk.TclError, KeyError):
            return
        if focused is None or focused is entry:
            return
        if self._widget_inside(focused, self._search_win):
            return
        self.close_search(restore_focus=False)

    @staticmethod
    def _widget_inside(widget, container):
        if widget is None or container is None:
            return False
        try:
            path, root = str(widget), str(container)
        except tk.TclError:
            return False
        return path == root or path.startswith(root + ".")

    def _search_click_elsewhere(self, entry, event):
        if self._search_owner is not entry:
            return
        if self._widget_inside(event.widget, self._search_win):
            return
        self.close_search(restore_focus=False)

    def _search_box_destroyed(self, entry):
        self._cancel_search_timer(entry)
        if self._search_owner is entry:
            self.close_search(restore_focus=False)

    def _search_escape(self, _entry=None):
        self.close_search()
        return "break"

    @staticmethod
    def _alive(widget):
        try:
            return bool(widget.winfo_exists())
        except (tk.TclError, AttributeError):
            return False

    def _cancel_search_timer(self, entry):
        pending = getattr(entry, '_search_after', None)
        entry._search_after = None
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except (tk.TclError, ValueError):
                pass

    def _search_typed(self, entry, event):
        if event.keysym in self._SEARCH_IGNORED_KEYS:
            return
        # Debounced: the list is refreshed once the typing pauses, not on
        # every key, so a fast typist is never waiting on the ranking.
        self._cancel_search_timer(entry)
        entry._search_after = self.root.after(
            self.SEARCH_DEBOUNCE_MS, lambda: self._search_timer_fired(entry))

    def _search_timer_fired(self, entry):
        entry._search_after = None
        if self._alive(entry) and self._search_owner is entry:
            self.run_search(entry)

    def run_search(self, entry):
        """Rank the index against the entry's text and show the results."""
        self._cancel_search_timer(entry)
        panel = self._current_panel()
        if panel is None or panel['entry'] is not entry:
            return []
        query = entry.get()
        if not query.strip():
            self._show_search_hint(panel)
            entry._search_shown = query
            if not panel.get('_placed'):
                self._place_search_panel()
            return []
        results = search_modules(self._search_index, query,
                                 limit=self.SEARCH_LIMIT)
        self._search_results = results
        if not results:
            self._set_search_mode(panel, 'empty')
            self._set_search_status(panel, "0 matches  ·  Esc closes")
            panel['_last_keys'] = ()
        else:
            n = len(results)
            new_keys = tuple(rec['key'] for rec in results)
            row_list = panel['list']
            if panel.get('_last_keys') != new_keys:
                panel['_last_keys'] = new_keys
                row_list.set_records(results)
            self._set_search_mode(panel, 'results')
            self._set_search_status(
                panel, f"{n} match{'es' if n != 1 else ''}  ·  Esc closes")
            self._search_select(0)
        entry._search_shown = query
        if not panel.get('_placed'):
            self._place_search_panel()
        return results

    # --- choosing and launching --------------------------------------------------
    def _search_select(self, index):
        lb = self._search_list
        if lb is None or not self._search_results:
            return
        index = max(0, min(len(self._search_results) - 1, index))
        lb.selection_clear(0, 'end')
        lb.selection_set(index)
        lb.activate(index)
        lb.see(index)
        self._search_refresh_card()

    def _search_selected(self):
        lb = self._search_list
        if lb is None or self._search_win is None or not self._search_results:
            return None
        try:
            sel = lb.curselection()
        except tk.TclError:
            return None
        if not sel:
            return None
        return self._search_results[int(sel[0])]

    def _search_refresh_card(self):
        rec = self._search_selected()
        card = self._search_card
        if rec is None or card is None:
            return
        panel = self._current_panel()
        wrap = panel.get('_card_wrap') if panel is not None else None
        self._fill_module_info(card, rec['key'], rec['label'],
                               rec['category'], rec['family'],
                               experimental=rec.get('experimental'),
                               wrap=wrap)
        if panel is not None:
            wheel = panel.get('card_wheel')
            if wheel is not None and not getattr(card, '_pica_wheel_bound', False):
                card._pica_wheel_bound = True
                def _bind_tree(widget):
                    for child in widget.winfo_children():
                        child.bind("<MouseWheel>", wheel, add='+')
                        child.bind("<Button-4>", wheel, add='+')
                        child.bind("<Button-5>", wheel, add='+')
                        _bind_tree(child)
                _bind_tree(card)
            vp = panel.get('card_vp')
            if vp is not None:
                vp._offset = 0
                try:
                    vp.content.place_configure(y=0)
                except tk.TclError:
                    pass
                vp.sync()

    def _search_move(self, entry, delta):
        if self._search_owner is not entry:
            return "break"
        if entry._search_shown != entry.get():
            self.run_search(entry)
            return "break"
        lb = self._search_list
        if lb is None or not self._search_results:
            return "break"
        sel = lb.curselection()
        cur = int(sel[0]) if sel else -1
        self._search_select(cur + delta)
        return "break"

    def _search_return(self, entry):
        """Enter: show the results for what was typed, or launch the pick.

        If the list on screen is not for the text in the box (Enter came
        before the typing pause), the first Enter only refreshes the list --
        nothing is launched that the user has not seen highlighted.
        """
        if self._search_owner is not entry:
            return "break"
        if entry._search_shown != entry.get():
            self.run_search(entry)
            return "break"
        return self._search_launch()

    def _open_setting(self, key):
        """Open the dialog behind a settings key (search record or card row)."""
        {"Pressure Gauge Setup": self.open_pressure_gauge_dialog}[key]()

    def _search_open_folder(self, key):
        """Open a search result's containing directory without launching."""
        self.open_script_folder(key)
        return "break"

    def _search_launch(self):
        rec = self._search_selected()
        if rec is None:
            return "break"
        self.close_search()
        if rec.get('setting'):
            self.log(f"Search: opening '{rec['label']}'.")
            self._open_setting(rec['key'])
            return "break"
        self.log(f"Search: launching '{rec['label']}' ({rec['key']}).")
        self.launch_script(rec['key'])
        self._refresh_strips()
        return "break"

    # ------------------------------------------------------------ module card
    # The card: what the program measures, which instruments it opens, what
    # it will ask for. Shown on hover in Advanced Options and beside the
    # search results. One renderer for both so they can never disagree.
    FAMILY_TAGS = {'control': "T CONTROL",
                   'sensing': "T SENSING",
                   'master': "MASTER SEQUENCE"}

    def _fill_module_info(self, parent, key, label, category, family=None,
                          experimental=False, wrap=None):
        wrap = wrap or self.INFO_WRAP
        info = module_info(key, QUICK_CATALOG)
        slots = getattr(parent, '_pica_info_slots', None)
        sig = (key, label, category, family, bool(experimental), wrap)
        if slots is not None and slots.get('last_sig') == sig:
            return
        if slots is None:
            bg = parent.cget('bg')
            title = tk.Label(parent, text="", bg=bg, fg=self.CLR_TEXT,
                             font=self.FONT_INFO_BOLD, wraplength=wrap,
                             justify='left', anchor='w')
            title.pack(fill='x', anchor='w')
            meta = tk.Frame(parent, bg=bg)
            meta.pack(fill='x', anchor='w', pady=(3, 8))
            badges = tk.Frame(meta, bg=bg)
            fam_lbl = tk.Label(badges, text="", bg=bg, fg=self.CLR_TEXT_LIGHT,
                               font=self.FONT_LABEL, padx=5, pady=1)
            exp_lbl = tk.Label(badges, text="", bg=self.CLR_WARN,
                               fg=self.CLR_TEXT_LIGHT, font=self.FONT_LABEL,
                               padx=5, pady=1)
            cat_lbl = tk.Label(meta, text="", bg=bg, fg=self.CLR_TEXT_DIM,
                               font=self.FONT_SMALL,
                               wraplength=wrap,
                               justify='left', anchor='w')
            detail_slots = []
            for _ in range(5):
                row = tk.Frame(parent, bg=bg)
                cap = tk.Label(row, text="", bg=bg, fg=self.CLR_TEXT_FAINT,
                               font=self.FONT_LABEL, width=14, anchor='nw',
                               justify='left')
                cap.pack(side='left', anchor='n')
                body = tk.Label(row, text="", bg=bg, fg=self.CLR_TEXT,
                                font=self.FONT_SMALL,
                                wraplength=max(80, wrap - 125),
                                justify='left', anchor='w')
                body.pack(side='left', anchor='n', fill='x')
                detail_slots.append((row, cap, body))
            slots = {'title': title, 'badges': badges, 'fam': fam_lbl,
                     'exp': exp_lbl, 'cat': cat_lbl, 'rows': detail_slots,
                     'wrap': wrap, 'last_sig': None}
            parent._pica_info_slots = slots
        elif slots['wrap'] != wrap:
            slots['wrap'] = wrap
            slots['title'].configure(wraplength=wrap)
            slots['cat'].configure(wraplength=wrap)
            for _row, _cap, body in slots['rows']:
                body.configure(wraplength=max(80, wrap - 125))
        slots['last_sig'] = sig

        # The full name -- instruments, then the label -- on a line of its
        # own, so the card says which bench it is for even away from its
        # Advanced Options card, and a long name wraps cleanly.
        slots['title'].configure(text=display_name(key, label, family))

        # Under it: the T Control / T Sensing / Master and EXPERIMENTAL badges
        # on their own row when present, then the category at full card width
        # so long category names never clip beside the badges. Unused tags are
        # cleared so widget-tree inspections never see text from earlier rows.
        badges = slots['badges']
        fam_lbl, exp_lbl, cat_lbl = slots['fam'], slots['exp'], slots['cat']
        badges.pack_forget()
        fam_lbl.pack_forget()
        exp_lbl.pack_forget()
        cat_lbl.pack_forget()
        tag = self.FAMILY_TAGS.get(family)
        if tag:
            fg = self.CLR_TEXT_DARK if family == 'sensing' else self.CLR_TEXT_LIGHT
            colour = {'sensing': self.CLR_FAMILY_SENSING,
                      'control': self.CLR_FAMILY_CONTROL,
                      'master': self.CLR_FAMILY_MASTER}[family]
            fam_lbl.configure(text=tag, bg=colour, fg=fg)
            fam_lbl.pack(side='left', padx=(0, 8))
        else:
            fam_lbl.configure(text="")
        if experimental:
            exp_lbl.configure(text="EXPERIMENTAL")
            exp_lbl.pack(side='left', padx=(0, 8))
        else:
            exp_lbl.configure(text="")
        if tag or experimental:
            badges.pack(fill='x', anchor='w', pady=(0, 3))
        cat_lbl.configure(text=category)
        cat_lbl.pack(fill='x', anchor='w')

        rows = [("MEASURES", info['what']),
                ("INSTRUMENTS", info['instruments']),
                ("INPUT FIELDS", info['inputs'])]
        if info.get('note'):
            rows.append(("NOTE", info['note']))
        script = os.path.basename(
            self.SCRIPT_PATHS.get(canonical_key(key), "") or "")
        if script:
            rows.append(("SCRIPT", script))
        active = [(c, t) for c, t in rows if t]
        for idx, (row, cap, body) in enumerate(slots['rows']):
            if idx < len(active):
                caption, text = active[idx]
                cap.configure(text=caption)
                body.configure(text=text)
                row.pack(fill='x', anchor='w', pady=(0, 5))
            else:
                row.pack_forget()
                cap.configure(text="")
                body.configure(text="")

    # ------------------------------------------------------------ hover card
    _hover_tag_seq = 0

    def _add_module_hover(self, widget, key, label, category, family=None,
                          experimental=False):
        """Open the module card after the pointer rests on `widget`."""
        tag = self._hover_bindtag
        if tag is None:
            PICALauncherV2._hover_tag_seq += 1
            tag = f"pica_hover_{PICALauncherV2._hover_tag_seq}"
            self._hover_bindtag = tag

            def arm(event):
                w = event.widget
                args = getattr(w, '_pica_hover_args', None)
                if args is None:
                    return
                self._cancel_hover()
                # On self.root, not on the row: see the note at the head of the
                # search-box section on why a timer is cancelled where it was
                # scheduled.
                self._hover_after = self.root.after(
                    self.HOVER_DELAY_MS,
                    lambda w=w, a=args: self._show_hover(w, *a))

            def disarm(_event):
                self._cancel_hover()
                self._hide_hover()

            self.root.bind_class(tag, "<Enter>", arm)
            self.root.bind_class(tag, "<Leave>", disarm)
            self.root.bind_class(tag, "<ButtonPress>", disarm)
            self.root.bind_class(tag, "<Destroy>", disarm)

        widget._pica_hover_args = (key, label, category, family, experimental)
        widget.bindtags((tag,) + widget.bindtags())

    def _cancel_hover(self):
        pending = self._hover_after
        self._hover_after = None
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except (tk.TclError, ValueError):
                pass

    def _show_hover(self, widget, key, label, category, family=None,
                    experimental=False):
        self._hover_after = None
        self._hide_hover()
        if not self._alive(widget):
            return
        try:
            px, py = widget.winfo_pointerx(), widget.winfo_pointery()
            top = widget.winfo_toplevel()
        except tk.TclError:
            return
        # Parented to the window, not to the row: the row is destroyed (and
        # rebuilt) whenever the card grid reflows. Built hidden so it never
        # flashes at (0, 0) before landing beside the pointer.
        win = Toplevel(top)
        win.withdraw()
        win.wm_overrideredirect(True)
        card = tk.Frame(win, bg=self.CLR_PANEL2, highlightthickness=1,
                        highlightbackground=self.CLR_BORDER_STRONG,
                        highlightcolor=self.CLR_BORDER_STRONG, takefocus=0,
                        padx=12, pady=10)
        card.pack(fill='both', expand=True)
        self._fill_module_info(card, key, label, category, family,
                               experimental=experimental)
        tk.Label(card, text="Click its button to open it", bg=self.CLR_PANEL2,
                 fg=self.CLR_TEXT_FAINT, font=self.FONT_STRIP,
                 anchor='w').pack(fill='x', pady=(4, 0))
        win.update_idletasks()
        x, y = self._hover_position(px, py, win.winfo_reqwidth(),
                                    win.winfo_reqheight(),
                                    widget.winfo_screenwidth(),
                                    widget.winfo_screenheight())
        win.wm_geometry(f"+{x}+{y}")
        win.deiconify()
        self._hover_win = win

    @staticmethod
    def _hover_position(px, py, w, h, screen_w, screen_h, gap=16):
        """Top-left corner for a w x h card beside the pointer at (px, py).

        Right of and below the pointer when it fits, otherwise on the other
        side -- never pushed back on top of the pointer. A card under the
        pointer takes the <Leave> from the row, closes, re-arms and opens
        again: on the right-hand column of a wide grid it flickered.
        """
        x = px + gap if px + gap + w <= screen_w else px - gap - w
        y = py + gap if py + gap + h <= screen_h else py - gap - h
        # Last resort, for a card taller or wider than the room on either
        # side: keep all of it on screen rather than cut its text off.
        x = min(max(0, x), max(0, screen_w - w))
        y = min(max(0, y), max(0, screen_h - h))
        return x, y

    def _hide_hover(self):
        win = self._hover_win
        self._hover_win = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def _hide_tooltips(self):
        """Cancel any armed tooltip and destroy any open hover tooltip."""
        for attr in ('_pending_tooltip_hide', '_active_tooltip_hide'):
            cb = getattr(self, attr, None)
            if cb is not None:
                setattr(self, attr, None)
                try:
                    cb(None)
                except tk.TclError:
                    pass

    TOOLTIP_DELAY_MS = 250

    def _add_tooltip(self, widget, text):
        """Hover tooltip with a brief delay so fast cursor sweeps never thrash
        Toplevel creation/destruction over the scrollable browser."""
        tip = {'win': None, 'after': None}

        def cancel_pending():
            pending = tip['after']
            tip['after'] = None
            if pending is not None:
                try:
                    self.root.after_cancel(pending)
                except (tk.TclError, ValueError):
                    pass
            if getattr(self, '_pending_tooltip_hide', None) is hide:
                self._pending_tooltip_hide = None

        def hide(_event=None):
            cancel_pending()
            if tip['win'] is not None:
                try:
                    tip['win'].destroy()
                except tk.TclError:
                    pass
                tip['win'] = None
            if getattr(self, '_active_tooltip_hide', None) is hide:
                self._active_tooltip_hide = None

        def _open():
            tip['after'] = None
            if getattr(self, '_pending_tooltip_hide', None) is hide:
                self._pending_tooltip_hide = None
            if tip['win'] is not None or not self._alive(widget):
                return
            try:
                if not widget.winfo_viewable():
                    return
            except tk.TclError:
                return
            self._hide_tooltips()
            try:
                x = widget.winfo_rootx() + widget.winfo_width() // 2
                y = widget.winfo_rooty() + widget.winfo_height() + 4
                win = Toplevel(widget)
                win.withdraw()
                win.wm_overrideredirect(True)
                tk.Label(win, text=text, bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
                         font=self.FONT_SMALL, bd=1, relief='solid',
                         padx=6, pady=2).pack()
                win.update_idletasks()
                sw = widget.winfo_screenwidth()
                sh = widget.winfo_screenheight()
                tw = win.winfo_reqwidth()
                th = win.winfo_reqheight()
                if x + tw > sw - 8:
                    x = max(8, sw - tw - 8)
                if y + th > sh - 8:
                    y = max(8, widget.winfo_rooty() - th - 4)
                win.wm_geometry(f"+{x}+{y}")
                win.deiconify()
                tip['win'] = win
                self._active_tooltip_hide = hide
            except tk.TclError:
                pass

        def show(_event):
            if tip['win'] is not None:
                return
            prev = getattr(self, '_pending_tooltip_hide', None)
            if prev is not None and prev is not hide:
                try:
                    prev(None)
                except tk.TclError:
                    pass
            cancel_pending()
            try:
                tip['after'] = self.root.after(self.TOOLTIP_DELAY_MS, _open)
                self._pending_tooltip_hide = hide
            except tk.TclError:
                pass

        widget.bind("<Enter>", show, add='+')
        widget.bind("<Leave>", hide, add='+')
        widget.bind("<ButtonPress>", hide, add='+')
        # A tooltip left parented to a destroyed button would linger on top of
        # every other window, so it is torn down with the button itself.
        widget.bind("<Destroy>", hide, add='+')
        return hide

    def _build_rail(self, parent):
        # Compact centered rail (Prototype A) with a slim ~2.5 px white circle
        # around the UGC-DAE CSR emblem, sized so "Recently used" still shows
        # 3–5 entries cleanly at 1280×720, 1366×768 and 1536×810.
        rail = tk.Frame(parent, bg=self.CLR_PANEL, width=self.RAIL_WIDTH,
                        highlightthickness=1, highlightbackground=self.CLR_BORDER,
                        highlightcolor=self.CLR_BORDER, takefocus=0)
        rail.grid(row=0, column=0, sticky='nsew', padx=12, pady=10)
        # The rail's children are packed, so pack_propagate is what pins the
        # width -- grid_propagate does nothing here and the rail was growing to
        # whatever the console asked for (~600 px), eating the module area.
        rail.pack_propagate(False)

        pad = tk.Frame(rail, bg=self.CLR_PANEL)
        pad.pack(fill='both', expand=True, padx=14, pady=6)

        # UGC-DAE CSR logo inside a slim anti-aliased white circular ring
        # (even +6 px diameter avoids 1 px odd-rounding clip on the ring).
        self.logo_image = None
        self.logo_ring_image = None
        badge_d = self.RAIL_LOGO_SIZE + 6
        self.logo_canvas = tk.Canvas(pad, width=badge_d, height=badge_d,
                                     bg=self.CLR_PANEL, highlightthickness=0,
                                     bd=0)
        self.logo_canvas.pack(anchor='center', pady=(0, 2))
        # Loaded once the canvas has first been painted, not on a timer: the
        # window takes ~0.4 s to map maximised, and a timer fires inside that
        # gap and holds back the first paint by the cost of loading Pillow.
        def _first_paint(_event):
            self.logo_canvas.unbind('<Expose>', bind_id)
            self.root.after_idle(self._load_logo)
            self.root.after_idle(self._reveal)
        bind_id = self.logo_canvas.bind('<Expose>', _first_paint)

        tk.Label(pad, text="UGC-DAE Consortium for\nScientific Research\nMumbai Centre",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT,
                 font=('Segoe UI', self.FONT_SIZE_BASE - 2, 'bold'),
                 justify='center', anchor='center',
                 wraplength=self.RAIL_WIDTH - 28).pack(fill='x', pady=(0, 2))

        # Wordmark carries the largest type; the expansion sits centered under
        # it so the acronym is what the eye lands on first.
        tk.Label(pad, text="PICA", bg=self.CLR_PANEL,
                 fg=self.CLR_ACCENT,
                 font=('Segoe UI', self.FONT_SIZE_BASE + 6, 'bold'),
                 anchor='center').pack(fill='x')
        tk.Label(pad, text="Python Instrument Control & Automation",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT,
                 font=('Segoe UI', self.FONT_SIZE_BASE - 3, 'bold'),
                 justify='center', anchor='center',
                 wraplength=self.RAIL_WIDTH - 28).pack(fill='x', pady=(0, 2))
        for name, role in (("Prathamesh Deshmukh", "Development"),
                           ("Dr. Sudip Mukherjee", "Vision & Guidance")):
            line = tk.Frame(pad, bg=self.CLR_PANEL)
            line.pack(anchor='center')
            tk.Label(line, text=name, bg=self.CLR_PANEL, fg=self.CLR_TEXT,
                     font=('Segoe UI', self.FONT_SIZE_BASE - 4, 'bold'),
                     anchor='w').pack(side='left')
            tk.Label(line, text=f" · {role}", bg=self.CLR_PANEL,
                     fg=self.CLR_TEXT_DIM,
                     font=('Segoe UI', self.FONT_SIZE_BASE - 5),
                     anchor='w').pack(side='left')

        tk.Frame(pad, bg=self.CLR_BORDER, height=1).pack(fill='x', pady=(3, 2))

        links = tk.Frame(pad, bg=self.CLR_PANEL)
        links.pack(side='bottom', fill='x', pady=(2, 0))
        tk.Label(links, text=f"PICA Launcher · v{self.PROGRAM_VERSION}",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                 font=('Segoe UI', self.FONT_SIZE_BASE - 4, 'bold')).pack(
            anchor='center', pady=(0, 2))
        link_row = tk.Frame(links, bg=self.CLR_PANEL)
        link_row.pack(anchor='center')
        link_font = font.Font(family='Segoe UI', size=self.FONT_SIZE_BASE - 3, underline=True)
        for idx, (text, action) in enumerate([
            ("Change Log", lambda: self.open_doc("changelog")),
            ("User Manual", lambda: self.open_doc("manual")),
            ("GitHub", lambda: webbrowser.open(self.REPO_URL)),
        ]):
            lnk = tk.Label(link_row, text=text, bg=self.CLR_PANEL, fg=self.CLR_ACCENT,
                           font=link_font, cursor="hand2")
            lnk.pack(side='left', padx=(0 if idx == 0 else 10, 0))
            lnk.bind("<Button-1>", lambda _e, a=action: a())

        # Recently used (Home only): the last few programs launched on this PC,
        # in the rail's middle with its own vertical scrollbar. Empty -- no
        # file, or nothing launched yet -- it shows nothing at all.
        self._recent_box = tk.Frame(pad, bg=self.CLR_PANEL)
        self._recent_box.pack(fill='both', expand=True, anchor='n')
        self._recent_editions = catalog_editions()
        self._recent_vp = None
        self._recent_vsb = None
        self._recent_vsb_shown = False
        self._render_recent()


    # ------------------------------------------------- Recently used (rail)
    def _render_recent(self, entries=None):
        """Fill the rail's Recently used list (from the file unless given).

        Each entry: the measurement's name and when it ran, then its role tag
        and the same ▶ button Advanced Options uses -- one click opens it.
        Clicking the name instead fills the three Quick Select dropdowns with
        it, when the rig in use lists it there, so its description can be
        read before launching.
        """
        box = getattr(self, '_recent_box', None)
        if not self._alive(box):
            return
        self._fast_destroy_children(box)
        known = self._recent_editions
        if entries is None:
            entries = load_recent(valid_keys=known)
        entries = [e for e in entries if e['key'] in known][:RECENT_SHOWN]
        self._recent_head = None
        self._recent_items = []
        self._recent_vp = None
        self._recent_vsb = None
        self._recent_vsb_shown = False
        self._recent_shown_count = 0
        if not entries:
            return
        head = tk.Frame(box, bg=self.CLR_PANEL)
        head.pack(fill='x', pady=(2, 4))
        self._recent_head = head
        tk.Label(head, text="RECENTLY USED", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL).pack(side='left')
        clear = tk.Label(head, text="clear", bg=self.CLR_PANEL,
                         fg=self.CLR_TEXT_FAINT, font=self.FONT_STRIP,
                         cursor="hand2")
        clear.pack(side='right')
        clear.bind("<Button-1>", lambda _e: self._clear_recent())

        list_wrap = tk.Frame(box, bg=self.CLR_PANEL)
        list_wrap.pack(fill='both', expand=True)
        list_wrap.columnconfigure(0, weight=1)
        list_wrap.rowconfigure(0, weight=1)

        vsb = ttk.Scrollbar(list_wrap, orient='vertical')
        self._recent_vsb = vsb

        def _sync_recent_sb(lo, hi):
            if not self._alive(vsb):
                return
            vsb.set(lo, hi)
            need = (float(hi) - float(lo)) < 0.999
            if need and not self._recent_vsb_shown:
                vsb.grid(row=0, column=1, sticky='ns', padx=(4, 0))
                self._recent_vsb_shown = True
            elif not need and self._recent_vsb_shown:
                vsb.grid_remove()
                self._recent_vsb_shown = False

        vp = _ScrollViewport(
            list_wrap, bg=self.CLR_PANEL, step=20,
            yscrollcommand=_sync_recent_sb)
        vp.grid(row=0, column=0, sticky='nsew')
        vsb.configure(command=vp.yview)
        self._recent_vp = vp
        content = vp.content

        now = datetime.now()
        for i, entry in enumerate(entries):
            cat, ed = known[entry['key']]
            item = tk.Frame(content, bg=self.CLR_PANEL2)
            item.pack(fill='x', pady=(0, 2))
            self._recent_items.append(item)
            tk.Frame(item, bg=self.CLR_ACCENT if i == 0 else self.CLR_PANEL2,
                     width=3).pack(side='left', fill='y')
            body = tk.Frame(item, bg=self.CLR_PANEL2)
            body.pack(side='left', fill='x', expand=True, padx=(5, 5), pady=2)
            line1 = tk.Frame(body, bg=self.CLR_PANEL2)
            line1.pack(fill='x')
            tk.Label(line1, text=recent_when(entry['time'], now),
                     bg=self.CLR_PANEL2, fg=self.CLR_TEXT_FAINT,
                     font=self.FONT_STRIP).pack(side='right', anchor='n')
            in_quick = self._quick_path(ed['key']) is not None
            name = tk.Label(line1, text=ed['measurement'], bg=self.CLR_PANEL2,
                            fg=self.CLR_TEXT, font=self.FONT_SMALL, anchor='w',
                            justify='left', wraplength=self.RAIL_WIDTH - 134,
                            cursor="hand2" if in_quick else "")
            name.pack(side='left', fill='x')
            if in_quick:
                name.bind("<Button-1>",
                          lambda _e, k=ed['key']: self._select_in_quick(k))
            self._add_module_hover(name, ed['key'], ed['label'], cat['category'],
                                   ed['family'], bool(cat.get('experimental')))
            line2 = tk.Frame(body, bg=self.CLR_PANEL2)
            line2.pack(fill='x', pady=(1, 0))
            if ed['mode'] is not None:
                self._mode_tag(line2, ed['mode']).pack(side='left', padx=(0, 4))
            button = ttk.Button(line2, text="▶ " + edition_button_text(ed),
                                style='Var.TButton', width=0,
                                command=lambda k=ed['key']: self.launch_script(k))
            button._pica_key = ed['key']
            button.pack(side='left')
            self._add_module_hover(button, ed['key'], ed['label'], cat['category'],
                                   ed['family'], bool(cat.get('experimental')))
        self._recent_shown_count = len(self._recent_items)

        def _on_recent_wheel(event):
            if self._search_win is not None or not self._recent_vsb_shown:
                return
            if getattr(event, 'num', None) == 4:
                delta = -1
            elif getattr(event, 'num', None) == 5:
                delta = 1
            else:
                delta = -1 if event.delta > 0 else 1 if event.delta < 0 else 0
            if delta:
                vp.yview_scroll(delta * 2, 'units')
            return "break"

        def _bind_wheel_tree(w):
            w.bind("<MouseWheel>", _on_recent_wheel, add='+')
            w.bind("<Button-4>", _on_recent_wheel, add='+')
            w.bind("<Button-5>", _on_recent_wheel, add='+')
            for child in w.winfo_children():
                _bind_wheel_tree(child)
        _bind_wheel_tree(vp)
        vp.yview_moveto(0.0)
        self.root.after_idle(self._fit_recent)

    def _fit_recent(self, _event=None):
        """Sync the Recently used scroll viewport and scrollbar."""
        vp = getattr(self, '_recent_vp', None)
        if vp is not None and self._alive(vp):
            vp.sync()

    def _remember_launch(self, key):
        """Put a launched program at the top of Recently used."""
        known = getattr(self, '_recent_editions', None) or {}
        if key not in known:
            return              # a utility (plotter ...), not a measurement
        self._render_recent(record_recent(key, valid_keys=known))

    def _clear_recent(self):
        save_recent([])
        self._render_recent([])
        self.log("Recently used list cleared.")

    def _quick_path(self, key):
        """(category, module, protocol) indices of `key` in Quick Select as
        the rig in use shows it, or None when it is not listed there."""
        for ci, cat in enumerate(self._quick_categories()):
            for mi_, module in enumerate(cat['modules']):
                for pi, proto in enumerate(module['protocols']):
                    if proto['key'] == key:
                        return ci, mi_, pi
        return None

    def _select_in_quick(self, key):
        """Fill the three Quick Select dropdowns with `key`'s protocol."""
        path = self._quick_path(key)
        if path is None or not self._alive(getattr(self, 'cat_combo', None)):
            return
        ci, mi_, pi = path
        self.cat_combo.current(ci)
        self._on_quick_category(auto_pick=False)
        self.mod_combo.current(mi_)
        self._on_quick_module()
        self.proto_combo.current(pi)
        self._on_quick_protocol()

    def _logo_photo(self, size):
        """Institute logo scaled to fit a size x size box, or None.

        Shared by the rail (140 px) and the Advanced Options header (a
        smaller badge). The caller keeps the returned PhotoImage alive.
        """
        cache = self.__dict__.setdefault('_logo_cache', {})
        if size in cache:
            return cache[size]     # scaled once, reused on every open
        # Pre-scaled copies (made with the Pillow resize below) load straight
        # into Tk, which keeps Pillow's ~0.5 s import off startup.
        logo_stem, _logo_ext = os.path.splitext(self.LOGO_FILE)
        prescaled = f"{logo_stem}_{size}.png"
        if os.path.exists(prescaled):
            try:
                cache[size] = tk.PhotoImage(file=prescaled, master=self.root)
                return cache[size]
            except tk.TclError:
                pass               # unreadable: fall back to Pillow
        # Half-size badge (32 px) derived cleanly from the pre-scaled 64 px PNG
        # without importing Pillow.
        prescaled_2x = f"{logo_stem}_{size * 2}.png"
        if os.path.exists(prescaled_2x):
            try:
                base = tk.PhotoImage(file=prescaled_2x, master=self.root)
                cache[size] = base.subsample(2, 2)
                return cache[size]
            except tk.TclError:
                pass
        if not (PIL_AVAILABLE and os.path.exists(self.LOGO_FILE)):
            self.log("Logo not loaded: PIL unavailable or file missing.")
            return None
        try:
            from PIL import Image, ImageTk
            img = Image.open(self.LOGO_FILE)
            img.thumbnail((size, size), Image.Resampling.LANCZOS)
            # Explicit master: without it the image is registered with
            # Tk's default root, and a window on another root (the tests
            # build several) fails with 'image "pyimageN" doesn't exist'.
            cache[size] = ImageTk.PhotoImage(img, master=self.root)
            return cache[size]
        except Exception as e:
            self.log(f"ERROR: Failed to load logo. {e}")
            return None

    def _circle_backdrop_photo(self, diameter, bg_hex, fill_hex='#FFFFFF',
                               border_hex='#C4B2A0', border_px=1.0):
        """Cached anti-aliased circular badge tk.PhotoImage (no Pillow import).

        Supersamples 4x4 only along the 2 px perimeter band (~1-2 ms at 40 px)
        so white circular badges around logos look crisp on high-DPI Windows
        without paying Pillow's startup cost.
        """
        key = (int(diameter), bg_hex, fill_hex, border_hex, float(border_px))
        cache = self.__dict__.setdefault('_badge_cache', {})
        if key in cache:
            return cache[key]
        d = int(diameter)

        def _rgb(h):
            h = h.lstrip('#')
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

        bg_c = _rgb(bg_hex)
        fill_c = _rgb(fill_hex)
        bdr_c = _rgb(border_hex)
        cx = cy = (d - 1) * 0.5
        r_out = d * 0.5 - 0.5
        r_in = max(0.0, r_out - border_px)
        r_in_fast = max(0.0, r_in - 1.0)
        r_out_fast = r_out + 1.0
        subs = (-0.375, -0.125, 0.125, 0.375)
        rows = []
        for y in range(d):
            dy = y - cy
            row = []
            for x in range(d):
                dx = x - cx
                dist = math.hypot(dx, dy)
                if dist <= r_in_fast:
                    row.append(fill_hex)
                elif dist >= r_out_fast:
                    row.append(bg_hex)
                else:
                    rr = gg = bb = 0.0
                    for sy in subs:
                        ddy = dy + sy
                        for sx in subs:
                            dd = math.hypot(dx + sx, ddy)
                            c = fill_c if dd <= r_in else (bdr_c if dd <= r_out else bg_c)
                            rr += c[0]
                            gg += c[1]
                            bb += c[2]
                    row.append(f"#{int(rr / 16 + 0.5):02x}{int(gg / 16 + 0.5):02x}{int(bb / 16 + 0.5):02x}")
            rows.append("{" + " ".join(row) + "}")
        img = tk.PhotoImage(width=d, height=d, master=self.root)
        img.put(" ".join(rows))
        cache[key] = img
        return img

    def _load_logo(self):
        """Load the institute logo into the rail canvas inside a slim white ring."""
        logo_sz = self.RAIL_LOGO_SIZE
        badge_d = logo_sz + 6
        photo = self._logo_photo(logo_sz)
        if photo is None:
            return
        self.logo_ring_image = self._circle_backdrop_photo(
            badge_d, self.CLR_PANEL, fill_hex='#FFFFFF',
            border_hex=self.CLR_BORDER, border_px=1.0)
        self.logo_image = photo  # keep a reference
        self.logo_canvas.create_image(0, 0, anchor='nw',
                                      image=self.logo_ring_image)
        self.logo_canvas.create_image(badge_d // 2, badge_d // 2,
                                      image=self.logo_image)

    # ---------------------------------------------------- Browse (all modules)
    # Advanced Options lists every module PICA ships. Each measurement is ONE
    # row ("R vs. T"), however many editions it comes in: a tag says in words
    # what an edition does with the temperature (Reads T only / Controls T /
    # Master) and one button per controller opens it. Every launch button
    # looks the same and does the same thing -- one click opens the program;
    # its text names the controller it opens with ("▶ LS350"), or says
    # "▶ Open" when there is none to choose. The grouping is Tk-free
    # (module_info.measurement_rows) and tested on its own.
    #
    # Three views of the same rows, picked on the filter bar:
    #   all   -- every category as a card, masonry columns (the old grid);
    #   list  -- the sidebar's category (or all of them) as wide rows;
    #   grid  -- per category, measurements x (role, controller) columns, so
    #            a missing combination shows as a gap.
    # The filter box and chips DIM what does not match rather than hide it,
    # so nothing ever disappears; the sidebar counts what still matches.
    ADV_SIDEBAR_WIDTH = 286     # grouped rail sized for readable 12 pt labels
    ADV_VIEWS = (("list", "List"), ("grid", "Matrix"), ("all", "All cards"))
    # Standing-at-the-rack type scale for the decluttered Advanced Options UI.
    FONT_ADV_BRAND = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')      # 16 pt
    FONT_ADV_BAR = ('Segoe UI', FONT_SIZE_BASE - 1)                # 13 pt
    FONT_ADV_NAV = ('Segoe UI', FONT_SIZE_BASE - 2)                # 12 pt
    FONT_ADV_NAV_BOLD = ('Segoe UI', FONT_SIZE_BASE - 2, 'bold')   # 12 pt bold
    FONT_ADV_NAV_CAP = ('Segoe UI', FONT_SIZE_BASE - 4, 'bold')    # 10 pt bold
    FONT_ADV_COUNT = ('Consolas', FONT_SIZE_BASE - 3)              # 11 pt
    FONT_ADV_CARD_TITLE = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold') # 16 pt bold
    FONT_ADV_META = ('Consolas', FONT_SIZE_BASE - 3)               # 11 pt
    FONT_ADV_ROW = ('Segoe UI', FONT_SIZE_BASE, 'bold')            # 14 pt bold
    FONT_ADV_ROW_COMPACT = ('Segoe UI', FONT_SIZE_BASE - 1)        # 13 pt
    FONT_ADV_SUB = ('Segoe UI', FONT_SIZE_BASE - 3)                # 11 pt
    FONT_ADV_STATUS = ('Segoe UI', FONT_SIZE_BASE - 3)             # 11 pt
    ADV_FILTER_DELAY_MS = 80    # typing pause before the filter is applied
    # The filter box ranks with the Ctrl+F fuzzy search (typos, "lcr",
    # "k2400rt"), keeping hits that score within this fraction of the best:
    # the search alone is loose enough to match half the catalogue.
    ADV_MATCH_CUTOFF = 0.75
    # Role tag colours: (background, text) normal, then dimmed.
    MODE_TAG_COLOURS = {
        'sensing': (('#F3DFC6', '#7A4A17'), ('#F4ECE3', '#CDB9A2')),
        'control': (('#B04A38', '#FFFFFF'), ('#DDB3AA', '#F7ECE9')),
        'master': (('#4A3222', '#FFFFFF'), ('#B3A69C', '#EEE8E3')),
        'ccr': (('#2F5D6B', '#FFFFFF'), ('#AFC3CA', '#EEF3F5')),
        None: (('#D9CFC5', '#5B4F47'), ('#E7E0D9', '#B5A99E')),
    }
    CLR_DIM_TEXT = '#BAAEA3'

    def _build_family_legend(self, parent):
        """Compact key to the role tags: four colour badges with hover glosses
        instead of a full-width prose band."""
        legend = tk.Frame(parent, bg=self.CLR_APP)
        for mode, gloss in (('sensing', "Reads T only — heater left alone"),
                            ('control', "Controls T — drives the heater"),
                            ('master', "Master — full PPMS sequence run"),
                            ('ccr', "CCR — LS350 + LS340 together")):
            tag = self._mode_tag(legend, mode, bg_parent=self.CLR_APP)
            tag.pack(side='left', padx=(6, 0))
            self._add_tooltip(tag, gloss)
        return legend

    def _mode_tag(self, parent, mode, bg_parent=None, text=None):
        (bg, fg), _dim = self.MODE_TAG_COLOURS[mode]
        tag = tk.Label(parent, text=text or MODE_TAGS.get(mode, "No T"),
                       bg=bg, fg=fg, font=self.FONT_LABEL, padx=6, pady=1)
        tag._pica_mode = mode
        return tag

    def _adv_state(self):
        """Filter and view state of the browser; kept for the session, so
        Advanced Options reopens the way it was left.

        Defaults to Category-First (first category in wide List view) with
        All Systems (unfiltered, rig=None) so every module is visible at full
        contrast on open while still rendering ~100 widgets instead of 500+.
        """
        st = self.__dict__.get('_adv')
        if st is None:
            st = {'view': 'list', 'cat': 0, 'last_cat': 0, 'query': "",
                  'controllers': set(), 'modes': set(), 'kinds': set(),
                  'no_controller': False, 'hide_exp': False,
                  'rig': None,
                  'rig_ctrl': None}
            self._adv = st
        return st

    def _build_browse(self, parent):
        self._adv_state()
        self._adv_items = []        # one per launch button, for the filter
        self._adv_items_by_key = {}
        self._adv_best_item = None
        self._adv_rows = []         # one per measurement row (name + tags)
        self._adv_cards = {}        # category index -> its card / header
        self._adv_nav = {}          # sidebar: key -> (row, bar, name, count)
        self._adv_chips = {}
        self._adv_filter_after = None
        self._adv_reflow_after = None
        self._adv_view_built = None
        self._adv_col_frames = []
        self._adv_wide_col = None
        self._adv_wide_wrap = 900
        self._adv_layout_dirty = False
        self._adv_text = {}         # edition key -> filter text, built once

        self._build_adv_filters(parent, getattr(self, '_adv_topbar', None))

        container = tk.Frame(parent, bg=self.CLR_APP)
        container.pack(fill='both', expand=True)
        self._build_adv_sidebar(container)

        right = tk.Frame(container, bg=self.CLR_APP)
        right.pack(side='left', fill='both', expand=True, padx=(10, 12), pady=(6, 6))

        # Quiet single-line footer under the module pane: match count / clear
        # link on the left, compact role badge key on the right.
        footer = tk.Frame(right, bg=self.CLR_APP)
        footer.pack(side='bottom', fill='x', pady=(5, 0))
        self._adv_status = tk.Label(footer, text="", bg=self.CLR_APP,
                                    fg=self.CLR_TEXT, font=self.FONT_ADV_STATUS,
                                    anchor='w')
        self._adv_status.pack(side='left')
        self._adv_clear_link = tk.Label(
            footer, text="Clear filters", bg=self.CLR_APP, fg=self.CLR_HOVER,
            font=(self.FONT_ADV_STATUS[0], self.FONT_ADV_STATUS[1], 'bold'),
            cursor="hand2")
        self._adv_clear_link.bind("<Button-1>", lambda _e: self._adv_clear_all())
        self._build_family_legend(footer).pack(side='right')

        scroll_row = tk.Frame(right, bg=self.CLR_APP)
        scroll_row.pack(fill='both', expand=True)

        # Native-clipped scrollable viewport (much faster paint and smoother
        # pixel scrolling on Windows Tk than tk.Canvas.create_window).
        scrollbar = ttk.Scrollbar(scroll_row, orient="vertical")
        canvas = _ScrollViewport(
            scroll_row, bg=self.CLR_APP, step=24,
            yscrollcommand=scrollbar.set,
            skip_sync=lambda: self._rendering)
        scrollbar.configure(command=canvas.yview)
        self.browse_frame = canvas.content
        self._browse_canvas = canvas
        self._sync_browse_scrollregion = canvas.sync

        def _on_canvas_resize(event):
            w = event.width
            self._browse_width = w
            if (self._rendering or not self._browse_alive()
                    or self._adv_state()['view'] != 'all'):
                return
            if self._grid_columns(w) != self._browse_cols:
                pending = getattr(self, '_adv_reflow_after', None)
                if pending is not None:
                    try:
                        self.root.after_cancel(pending)
                    except (tk.TclError, ValueError):
                        pass
                self._adv_reflow_after = self.root.after(
                    60, self._run_debounced_reflow)
        canvas.bind("<Configure>", _on_canvas_resize, add='+')
        canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y', padx=(4, 0))

        wheel_state = {'steps': 0, 'after': None}

        def _flush_wheel():
            wheel_state['after'] = None
            steps = wheel_state['steps']
            wheel_state['steps'] = 0
            if steps and self._alive(canvas):
                canvas.yview_scroll(steps, "units")

        def _wheel(event):
            if not self._alive(canvas):
                return
            # Never hijack mousewheel from an open Ctrl+F search overlay.
            if self._search_window is parent and self._search_win is not None:
                return
            # Nothing to scroll when the whole grid fits inside the canvas.
            lo, hi = canvas.yview()
            if lo <= 0.0 and hi >= 1.0:
                return
            if getattr(event, 'num', None) == 4:
                steps = -3
            elif getattr(event, 'num', None) == 5:
                steps = 3
            else:
                delta = event.delta
                if not delta:
                    return
                steps = (-int(delta / 40) if abs(delta) >= 40
                         else (-1 if delta > 0 else 1))
            # Dismiss hover cards / tooltips so scrolling never fights popups.
            self._cancel_hover()
            self._hide_hover()
            self._hide_tooltips()
            # Coalesce rapid wheel ticks within one frame (~10 ms) so Windows
            # Tk never queues redundant MoveWindow storms across hundreds of
            # child HWNDs.
            wheel_state['steps'] += steps
            if wheel_state['after'] is None:
                try:
                    wheel_state['after'] = self.root.after(10, _flush_wheel)
                except tk.TclError:
                    wheel_state['steps'] = 0
            self._adv_wheel_after = wheel_state['after']
        self._adv_wheel_state = wheel_state
        parent.bind("<MouseWheel>", _wheel, add='+')
        parent.bind("<Button-4>", _wheel, add='+')
        parent.bind("<Button-5>", _wheel, add='+')

        self._render_cards()

    # ------------------------------------------------------------ filter bar
    def _chip(self, parent, text, on, command, small=False):
        chip = tk.Label(parent, text=text, cursor="hand2", padx=9, pady=2,
                        font=self.FONT_SMALL if not small else self.FONT_STRIP,
                        highlightthickness=1,
                        highlightcolor=self.CLR_BORDER_STRONG, takefocus=0)
        chip._pica_command = command
        chip.bind("<Button-1>", lambda _e: command())
        self._paint_chip(chip, on)
        return chip

    def _paint_chip(self, chip, on):
        if on:
            chip.configure(bg=self.CLR_ACCENT, fg=self.CLR_TEXT_LIGHT,
                           highlightbackground=self.CLR_ACCENT,
                           highlightcolor=self.CLR_ACCENT)
        else:
            chip.configure(bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
                           highlightbackground=self.CLR_BORDER_STRONG,
                           highlightcolor=self.CLR_BORDER_STRONG)
        chip._pica_on = on

    def _build_adv_filters(self, parent, topbar=None):
        """Compact single-row filter bar: live search box, Rig dropdown,
        Filters dropdown (controller / temperature role / experimental), and
        List | Matrix | All cards view switcher — tucked right into the header
        bar so the modules claim the full screen height."""
        st = self._adv_state()
        host = topbar
        if host is None:
            host = tk.Frame(parent, bg=self.CLR_APP)
            host.pack(fill='x', padx=14, pady=(6, 0))

        # View segmented toggle (packed right before the filter dropdowns so
        # the search box can expand smoothly into the center).
        views = tk.Frame(host, bg=self.CLR_BORDER_STRONG, padx=1, pady=1)
        views.pack(side='right', padx=(8, 0))
        for view, text in self.ADV_VIEWS:
            c = self._chip(views, text, st['view'] == view,
                           lambda v=view: self._adv_set_view(v))
            c.configure(font=self.FONT_ADV_NAV, highlightthickness=0,
                        padx=10, pady=4)
            c.pack(side='left')
            self._adv_chips[('view', view)] = c

        # Filters dropdown (Controller, Temperature role, Hide experimental, Clear)
        self._adv_filter_btn = tk.Label(
            host, text="Filters ▾", cursor="hand2", padx=10, pady=4,
            font=self.FONT_ADV_BAR, highlightthickness=1,
            highlightcolor=self.CLR_BORDER_STRONG, takefocus=0)
        self._adv_filter_btn.pack(side='right', padx=(6, 0))
        self._adv_filter_btn.bind("<Button-1>", self._open_adv_filter_menu)
        self._adv_filter_menu = tk.Menu(
            self._adv_filter_btn, tearoff=0, font=self.FONT_ADV_NAV,
            bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            activebackground=self.CLR_ACCENT,
            activeforeground=self.CLR_TEXT_LIGHT, relief='flat', bd=1)

        # System Under Use dropdown (no prefix — shows e.g. "CCR · LS350 & 340 ▾"
        # or "All Systems ▾", synced with Quick Select's System Under Use).
        self._adv_rig_btn = tk.Label(
            host, text="", cursor="hand2", padx=10, pady=4,
            font=self.FONT_ADV_BAR, highlightthickness=1,
            highlightcolor=self.CLR_BORDER_STRONG, takefocus=0)
        self._adv_rig_btn.pack(side='right', padx=(6, 0))
        self._adv_rig_btn.bind("<Button-1>", self._open_adv_rig_menu)
        self._add_tooltip(self._adv_rig_btn, "System Under Use — click to switch")
        self._adv_rig_menu = tk.Menu(
            self._adv_rig_btn, tearoff=0, font=self.FONT_ADV_NAV,
            bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            activebackground=self.CLR_ACCENT,
            activeforeground=self.CLR_TEXT_LIGHT, relief='flat', bd=1)

        # Search / filter box fills the calm center of the top bar.
        box = tk.Frame(host, bg=self.CLR_PANEL2, highlightthickness=1,
                       highlightbackground=self.CLR_BORDER_STRONG,
                       highlightcolor=self.CLR_ACCENT)
        box.pack(side='left', fill='x', expand=True, padx=(14, 8))
        tk.Label(box, text=self._icon('search'), bg=self.CLR_PANEL2,
                 fg=self.CLR_TEXT_DIM,
                 font=(self._icon_family, self.FONT_SIZE_BASE - 1)
                 ).pack(side='left', padx=(9, 5))
        entry = tk.Entry(box, width=26, relief='flat', bg=self.CLR_PANEL2,
                         fg=self.CLR_TEXT, font=self.FONT_ADV_BAR,
                         insertbackground=self.CLR_TEXT)
        entry.insert(0, st['query'])
        entry.pack(side='left', fill='x', expand=True, ipady=4, padx=(0, 4))
        entry.bind("<KeyRelease>", self._adv_key_released)
        entry.bind("<Escape>", lambda _e: self._adv_clear_query())
        # Enter opens the best match; the arrows step through the matches,
        # jumping categories when needed.
        entry.bind("<Return>", lambda _e: self._adv_open_best())
        entry.bind("<Down>", lambda _e: self._adv_step(1))
        entry.bind("<Up>", lambda _e: self._adv_step(-1))
        self._adv_entry = entry

        clear_q = tk.Label(box, text="✕", bg=self.CLR_PANEL2,
                           fg=self.CLR_TEXT_FAINT,
                           font=(self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2),
                           cursor="hand2", padx=6)
        clear_q.bind("<Button-1>", lambda _e: self._adv_clear_query())
        self._adv_clear_q = clear_q
        if st['query']:
            clear_q.pack(side='right')

        self._paint_rig_chips()
        self._paint_adv_filter_btn()

    # System labels used in the compact dropdown and status line.
    RIG_SHORT = {'ccr': "CCR", 'mfp': "MFP / PPMS", 'ln2': "LN2 probe"}
    RIG_CTRL_SHORT = {'ls350_340': "LS350 & 340", 'ls350': "LS350",
                      'ls340': "LS340", 'cc34': "CC34", '': "any controller"}

    def _paint_rig_chips(self):
        st = self._adv_state()
        btn = getattr(self, '_adv_rig_btn', None)
        if not self._alive(btn):
            return
        rig = st['rig']
        if rig:
            ctrl = st['rig_ctrl'] if st['rig_ctrl'] is not None else \
                default_controller_for(rig)
            text = f"{self.RIG_SHORT[rig]} · {self.RIG_CTRL_SHORT.get(ctrl, ctrl)} ▾"
            btn.configure(text=text, bg=self.CLR_ACCENT_SOFT, fg=self.CLR_HOVER,
                          highlightbackground=self.CLR_ACCENT,
                          highlightcolor=self.CLR_ACCENT)
        else:
            btn.configure(text="All Systems ▾", bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
                          highlightbackground=self.CLR_BORDER_STRONG,
                          highlightcolor=self.CLR_BORDER_STRONG)

    def _paint_adv_filter_btn(self):
        btn = getattr(self, '_adv_filter_btn', None)
        if not self._alive(btn):
            return
        st = self._adv_state()
        n = (len(st['controllers']) + len(st['modes']) + len(st['kinds'])
             + int(bool(st['no_controller'])) + int(bool(st['hide_exp'])))
        if n:
            btn.configure(text=f"Filters ({n}) ▾", bg=self.CLR_ACCENT,
                          fg=self.CLR_TEXT_LIGHT,
                          highlightbackground=self.CLR_ACCENT,
                          highlightcolor=self.CLR_ACCENT)
        else:
            btn.configure(text="Filters ▾", bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
                          highlightbackground=self.CLR_BORDER_STRONG,
                          highlightcolor=self.CLR_BORDER_STRONG)

    def _popup_colours(self):
        return {
            'field': self.CLR_PANEL2,
            'text': self.CLR_TEXT,
            'dim': self.CLR_TEXT_DIM,
            'faint': self.CLR_TEXT_FAINT,
            'accent': self.CLR_ACCENT,
            'light': self.CLR_TEXT_LIGHT,
            'border': self.CLR_BORDER,
            'border_strong': self.CLR_BORDER_STRONG,
        }

    def _open_adv_rig_menu(self, _event=None):
        btn = getattr(self, '_adv_rig_btn', None)
        if not self._alive(btn):
            return
        if _OverlayPopup.is_open_for(btn):
            _OverlayPopup.close_active(restore_focus=True)
            return "break"
        st = self._adv_state()
        items = [("SYSTEM UNDER USE", None)]
        initial = 0
        for idx, rig in enumerate(SYSTEM_IDS):
            on = st['rig'] == rig
            if on:
                initial = idx
            ctrl = (st['rig_ctrl'] if on and st['rig_ctrl'] is not None else
                    self._controller if rig == getattr(self, '_system_id', None)
                    else default_controller_for(rig))
            prefix = "●  " if on else "    "
            label = f"{prefix}{self.RIG_SHORT[rig]}  ({self.RIG_CTRL_SHORT.get(ctrl, ctrl)})"
            items.append((label, lambda r=rig: self._adv_pick_rig(r)))
        items.append(None)
        all_prefix = "●  " if st['rig'] is None else "    "
        if st['rig'] is None:
            initial = len(SYSTEM_IDS)
        items.append((f"{all_prefix}All Systems (no filter)",
                      lambda: self._adv_set_rig(None)))
        _OverlayPopup.show(btn, items, self.FONT_ADV_NAV,
                           self._popup_colours(), initial=initial)
        return "break"

    def _adv_set_rig(self, rig):
        st = self._adv_state()
        if st['rig'] == rig:
            return
        st['rig'] = rig
        if rig is not None:
            st['rig_ctrl'] = (self._controller if rig == getattr(self, '_system_id', None)
                              else default_controller_for(rig))
        self._paint_rig_chips()
        self._apply_adv_filter()

    def _open_adv_filter_menu(self, _event=None):
        btn = getattr(self, '_adv_filter_btn', None)
        if not self._alive(btn):
            return
        if _OverlayPopup.is_open_for(btn):
            _OverlayPopup.close_active(restore_focus=True)
            return "break"
        st = self._adv_state()
        items = [("CONTROLLER", None)]
        for ctrl in FILTER_CONTROLLERS:
            mark = "✓  " if ctrl in st['controllers'] else "    "
            items.append((mark + CONTROLLER_TEXT[ctrl],
                          lambda k=ctrl: self._adv_toggle('controllers', k)))
        mark = "✓  " if st['no_controller'] else "    "
        items.append((mark + "No controller",
                      lambda: self._adv_toggle('no_controller')))
        items.append(None)
        items.append(("TEMPERATURE ROLE", None))
        for mode in ('sensing', 'control', 'master', 'ccr'):
            mark = "✓  " if mode in st['modes'] else "    "
            items.append((mark + MODE_TAGS[mode],
                          lambda k=mode: self._adv_toggle('modes', k)))
        items.append(None)
        mark = "✓  " if st['hide_exp'] else "    "
        items.append((mark + "Hide experimental",
                      lambda: self._adv_toggle('hide_exp')))
        items.append(None)
        items.append(("Clear all filters", self._adv_clear_all))
        _OverlayPopup.show(btn, items, self.FONT_ADV_NAV,
                           self._popup_colours(), initial=0)
        return "break"

    def _adv_pick_rig(self, rig):
        st = self._adv_state()
        if st['rig'] == rig:
            st['rig'] = None                    # click the chosen one: off
        else:
            st['rig'] = rig
            st['rig_ctrl'] = (self._controller if rig == getattr(self, '_system_id', None)
                              else default_controller_for(rig))
        self._paint_rig_chips()
        self._apply_adv_filter()

    def _adv_follow_system(self):
        """Quick Select's System Under Use changed: keep Advanced Options on
        All Systems by default unless the user already filtered Advanced to a
        specific rig."""
        st = self.__dict__.get('_adv')
        if st is None or st['rig'] is None:
            return
        st['rig'] = self._system_id if self._system_id in SYSTEM_IDS else None
        st['rig_ctrl'] = self._controller
        self._paint_rig_chips()
        self._apply_adv_filter()

    def _adv_rig_keys(self):
        """Keys that run on the chosen rig, or None when no rig is chosen."""
        st = self._adv_state()
        if st['rig'] is None:
            return None
        sig = (st['rig'], st['rig_ctrl'])
        cache = self.__dict__.setdefault('_adv_rig_cache', {})
        if sig not in cache:
            quick = quick_protocols_by_key()
            cache[sig] = {ed['key'] for cat in CATALOG
                          for row in self._cat_rows(cat)
                          for ed in row['editions']
                          if edition_runs_on(ed, st['rig'], st['rig_ctrl'], quick)}
        return cache[sig]

    def _adv_key_released(self, event):
        if event.keysym in ("Return", "KP_Enter", "Up", "Down", "Escape"):
            return
        self._adv_query_typed()

    # ------------------------------------------------- best match / jump to it
    def _adv_best_key(self):
        matches = getattr(self, '_adv_matches', [])
        if not matches:
            return None
        self._adv_best = max(0, min(getattr(self, '_adv_best', 0), len(matches) - 1))
        return matches[self._adv_best]

    def _adv_label(self, key):
        item = self._adv_items_by_key.get(key)
        if item is None:
            for it in getattr(self, '_adv_items', []):
                if it['ed']['key'] == key:
                    item = it
                    break
        if item is not None:
            ed = item['ed']
            tag = MODE_TAGS.get(ed['mode'])
            return " · ".join([ed['measurement']] + ([tag] if tag else [])
                              + [edition_button_text(ed)])
        return key

    def _adv_paint_best(self):
        """Fill the best match's button; restore the previous one in O(1)."""
        best = self._adv_best_key()
        new_item = self._adv_items_by_key.get(best) if best is not None else None
        prev_item = getattr(self, '_adv_best_item', None)
        if prev_item is not None and prev_item is not new_item:
            pw = prev_item['widget']
            if self._alive(pw):
                want = 'VarDim.TButton' if prev_item['dim'] else 'Var.TButton'
                pw.configure(style=want)
        if new_item is not None:
            nw = new_item['widget']
            if self._alive(nw):
                nw.configure(style='VarBest.TButton')
        self._adv_best_item = new_item

    def _adv_go_to_best(self):
        """Bring the best match into view: switch the By category / Grid
        page to its category when it is on another, then scroll to it."""
        key = self._adv_best_key()
        if key is None:
            return
        st = self._adv_state()
        item = self._adv_items_by_key.get(key)
        if (item is None or (st['view'] != 'all' and st['cat'] is not None
                             and item['ci'] != st['cat'])) and st['view'] != 'all':
            st['cat'] = next((ci for ci, cat in enumerate(CATALOG)
                              if any(k == key for _l, k, _f in cat['modules'])
                              or any(k == key for _l, k in cat.get('settings', []))),
                             None)
            self._paint_adv_sidebar()
            self._show_wide_category(st['cat'])
            item = self._adv_items_by_key.get(key)
        if item is None:
            return
        self._adv_paint_best()
        self._adv_scroll_into_view(item['widget'])
        self._apply_adv_status_only()

    def _apply_adv_status_only(self):
        # The status line carries "match i of n"; refresh only that label
        # instead of re-evaluating the whole filter across 107 buttons.
        self._paint_adv_status()

    def _adv_scroll_into_view(self, widget):
        canvas = getattr(self, '_browse_canvas', None)
        if not (self._alive(canvas) and self._alive(widget)):
            return
        try:
            if (self._adv_layout_dirty or self.browse_frame.winfo_height() <= 1
                    or widget.winfo_height() <= 1):
                canvas.update_idletasks()
                self._adv_layout_dirty = False
            total = max(1, self.browse_frame.winfo_height())
            y = widget.winfo_rooty() - self.browse_frame.winfo_rooty()
            # A third of the way down the view, not hard against its top
            # edge, so the row's card title stays in sight above it.
            top = max(0, y - canvas.winfo_height() // 3)
            canvas.yview_moveto(top / total)
        except tk.TclError:
            pass

    def _adv_step(self, delta):
        matches = getattr(self, '_adv_matches', [])
        if not matches:
            return "break"
        self._adv_best = (getattr(self, '_adv_best', 0) + delta) % len(matches)
        self._adv_go_to_best()
        return "break"

    def _adv_open_best(self):
        key = self._adv_best_key()
        if key is None:
            return "break"
        item = self._adv_items_by_key.get(key)
        if item is not None and self._alive(item['widget']):
            item['widget'].invoke()
        return "break"

    def _adv_query_typed(self):
        if self._adv_filter_after is not None:
            try:
                self.root.after_cancel(self._adv_filter_after)
            except (tk.TclError, ValueError):
                pass
        self._adv_filter_after = self.root.after(
            self.ADV_FILTER_DELAY_MS, self._adv_query_apply)

    def _adv_query_apply(self):
        self._adv_filter_after = None
        entry = getattr(self, '_adv_entry', None)
        if not self._alive(entry):
            return
        q = entry.get()
        self._adv_state()['query'] = q
        cq = getattr(self, '_adv_clear_q', None)
        if self._alive(cq):
            if q:
                cq.pack(side='right')
            else:
                cq.pack_forget()
        self._apply_adv_filter()
        self._adv_best = 0
        self._adv_go_to_best()

    def _adv_clear_query(self):
        entry = getattr(self, '_adv_entry', None)
        if self._alive(entry):
            entry.delete(0, 'end')
        cq = getattr(self, '_adv_clear_q', None)
        if self._alive(cq):
            cq.pack_forget()
        self._adv_state()['query'] = ""
        self._apply_adv_filter()

    def _adv_toggle(self, what, key=None):
        st = self._adv_state()
        if key is None:
            st[what] = not st[what]
            on = st[what]
        else:
            group = st[what]
            group.symmetric_difference_update({key})
            on = key in group
        chip = self._adv_chips.get((what, key))
        if chip is not None:
            self._paint_chip(chip, on)
        self._paint_adv_filter_btn()
        self._apply_adv_filter()

    def _adv_clear_all(self):
        st = self._adv_state()
        st['controllers'].clear()
        st['modes'].clear()
        st['kinds'].clear()
        st['rig'] = None
        st['no_controller'] = st['hide_exp'] = False
        for (what, key), chip in self._adv_chips.items():
            if what != 'view':
                self._paint_chip(chip, False)
        self._paint_rig_chips()
        self._paint_adv_filter_btn()
        self._adv_clear_query()

    def _paint_adv_view_chips(self):
        view = self._adv_state()['view']
        for (what, key), chip in self._adv_chips.items():
            if what == 'view' and self._alive(chip):
                self._paint_chip(chip, key == view)

    def _adv_set_view(self, view):
        st = self._adv_state()
        if st['view'] == view:
            return
        if st['cat'] is not None:
            st['last_cat'] = st['cat']
        st['view'] = view
        if view == 'all':
            st['cat'] = None
        elif st['cat'] is None:
            # Returning from All cards to List / Matrix focuses the last
            # category (~30 widgets, instant) instead of stacking all 15
            # categories (~900 widgets).
            st['cat'] = st.get('last_cat', 0)
        self._paint_adv_sidebar()
        self._paint_adv_view_chips()
        self._render_cards()
        self._adv_scroll_to(None)

    # --------------------------------------------------------------- sidebar
    ADV_SIDEBAR_GROUPS = (
        ("RESISTANCE", ('resistance',)),
        ("DIELECTRIC & PYRO", ('dielectric', 'pyro')),
        ("UTILITIES & DIAGNOSTICS", ('temperature', 'logging', 'diagnostics')),
    )

    def _build_adv_sidebar(self, parent):
        side = tk.Frame(parent, bg=self.CLR_PANEL, width=self.ADV_SIDEBAR_WIDTH,
                        highlightthickness=1, highlightbackground=self.CLR_BORDER,
                        highlightcolor=self.CLR_BORDER, takefocus=0)
        side.pack(side='left', fill='y', padx=(12, 0), pady=(6, 6))
        side.pack_propagate(False)

        short = {"Delta Mode": "Delta Mode (RS-232)",
                 "Ultra-Low Resistance": "Ultra-Low Resistance",
                 "Broadband Dielectric Spectroscopy": "Broadband Dielectric",
                 "AC Transport without a Lock-in": "AC Transport (no lock-in)",
                 "Pyroelectric Measurement": "Pyroelectric",
                 "Bench Multimeter Logging": "Bench Multimeter",
                 "Vacuum Gauge Logging": "Vacuum Gauge"}

        def add_nav_row(key, text, pady=2):
            row = tk.Frame(side, bg=self.CLR_PANEL, cursor="hand2")
            row.pack(fill='x')
            bar = tk.Frame(row, bg=self.CLR_PANEL, width=4)
            bar.pack(side='left', fill='y')
            count = tk.Label(row, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                             font=self.FONT_ADV_COUNT)
            count.pack(side='right', padx=(0, 10))
            name = tk.Label(row, text=text, bg=self.CLR_PANEL, fg=self.CLR_TEXT,
                            anchor='w', font=self.FONT_ADV_NAV)
            name.pack(side='left', fill='x', expand=True, padx=(10, 4), pady=pady)
            for w in (row, bar, name, count):
                w.bind("<Button-1>", lambda _e, k=key: self._adv_pick_category(k))
            self._adv_nav[key] = (row, bar, name, count)

        add_nav_row(None, "All modules", pady=5)
        tk.Frame(side, bg=self.CLR_BORDER, height=1).pack(fill='x', padx=10, pady=(2, 2))

        placed = set()
        for group_title, kinds in self.ADV_SIDEBAR_GROUPS:
            members = [i for i, cat in enumerate(CATALOG)
                       if measure_kind(cat) in kinds and i not in placed]
            if not members:
                continue
            tk.Label(side, text=group_title, bg=self.CLR_PANEL,
                     fg=self.CLR_TEXT_FAINT, font=self.FONT_ADV_NAV_CAP,
                     anchor='w').pack(fill='x', padx=14, pady=(7, 2))
            for i in members:
                placed.add(i)
                cat = CATALOG[i]
                base = cat['category'].split(" (")[0]
                label = short.get(base, base) + (
                    " (Precision)" if "Precision" in cat['category'] else "")
                add_nav_row(i, label, pady=2)
        for i, cat in enumerate(CATALOG):
            if i not in placed:
                add_nav_row(i, cat['category'].split(" (")[0], pady=2)
        self._paint_adv_sidebar()

    def _paint_adv_sidebar(self):
        current = self._adv_state()['cat']
        for key, (row, bar, name, count) in self._adv_nav.items():
            on = key == current
            bg = self.CLR_PANEL2 if on else self.CLR_PANEL
            for w in (row, name, count):
                w.configure(bg=bg)
            bar.configure(bg=self.CLR_ACCENT if on else bg)
            name.configure(font=self.FONT_ADV_NAV_BOLD if on else self.FONT_ADV_NAV)

    def _adv_pick_category(self, key):
        st = self._adv_state()
        st['cat'] = key
        if key is not None:
            st['last_cat'] = key
        # Clicking 'All modules' opens the multi-column card overview (unless
        # already in Matrix); clicking a single category focuses it in List
        # (or keeps Matrix if already in Matrix).
        if key is None:
            if st['view'] == 'list':
                st['view'] = 'all'
                self._paint_adv_view_chips()
                self._paint_adv_sidebar()
                self._render_cards()
                self._adv_scroll_to(None)
                return
        elif st['view'] == 'all':
            st['view'] = 'list'
            self._paint_adv_view_chips()
            self._paint_adv_sidebar()
            self._render_cards()
            self._adv_scroll_to(None)
            return
        self._paint_adv_sidebar()
        if st['view'] == 'all':
            self._adv_scroll_to(key)
        else:
            self._show_wide_category(key)
            self._adv_scroll_to(None)

    def _adv_scroll_to(self, key):
        canvas = getattr(self, '_browse_canvas', None)
        if not self._alive(canvas):
            return
        card = self._adv_cards.get(key) if key is not None else None
        try:
            if card is None or not card.winfo_exists():
                canvas.yview_moveto(0)
                return
            if self._adv_layout_dirty or self.browse_frame.winfo_height() <= 1:
                canvas.update_idletasks()
                self._adv_layout_dirty = False
            total = max(1, self.browse_frame.winfo_height())
            canvas.yview_moveto(max(0, card.winfo_y() - 6) / total)
        except tk.TclError:
            pass

    # -------------------------------------------------------------- rendering
    def _run_debounced_reflow(self):
        self._adv_reflow_after = None
        self._reflow_cards(self._browse_width)

    def _reflow_cards(self, width):
        """Re-lay the card grid if the available width changed the column count."""
        if self._rendering or not self._browse_alive():
            return
        cols = self._grid_columns(width)
        self._browse_width = width
        if cols != self._browse_cols:
            self._browse_cols = cols
            # Only the card view has columns; the others are one wide column.
            if self._adv_state()['view'] == 'all':
                self._render_cards()

    def _browse_alive(self):
        """True while the Advanced Options card grid exists."""
        frame = getattr(self, 'browse_frame', None)
        try:
            return frame is not None and frame.winfo_exists()
        except tk.TclError:
            return False

    def _render_cards(self):
        # Guard: a canvas <Configure> dispatched mid-build must not re-enter
        # this method. The grid also only exists while Advanced Options is
        # open.
        if self._rendering or not self._browse_alive():
            return
        self._rendering = True
        canvas = getattr(self, '_browse_canvas', None)
        try:
            with _freeze_redraw(canvas):
                self._render_cards_inner()
                self._apply_adv_filter()
        finally:
            self._rendering = False
        sync = getattr(self, '_sync_browse_scrollregion', None)
        if sync is not None:
            sync()
        # A resize that arrived while we were building is applied now.
        self._reflow_cards(self._browse_width)

    def _render_cards_inner(self):
        view = self._adv_state()['view']
        cols = self._browse_cols if view == 'all' else 1
        for c in range(self.MAX_CARD_COLS):
            self.browse_frame.columnconfigure(
                c, weight=1 if c < cols else 0, uniform='cols' if c < cols else '')
        # Titles wrap inside their own column, not at a fixed 2-column width.
        wrap = max(180, self._browse_width // cols - 90)

        # Fast in-place column reflow when the card view is already built:
        # re-packing the 14 existing cards into column frames via `in_=`
        # avoids destroying and recreating ~600 Win32 widgets on resize.
        if (view == 'all' and self._adv_view_built == 'all'
                and len(self._adv_cards) == len(CATALOG)
                and self._adv_col_frames
                and self._alive(self._adv_col_frames[0])):
            for card in self._adv_cards.values():
                card.pack_forget()
            columns = []
            for c, col in enumerate(self._adv_col_frames):
                if c < cols:
                    col.grid(row=0, column=c, sticky='new', padx=6)
                    columns.append([col, 0])
                else:
                    col.grid_forget()
            for ci, cat in enumerate(CATALOG):
                target = min(columns, key=lambda c: c[1])
                card = self._adv_cards[ci]
                if str(card._pica_title.cget('wraplength')) != str(wrap):
                    card._pica_title.configure(wraplength=wrap)
                card.pack(in_=target[0], fill='x', pady=(0, 12))
                target[1] += self.CARD_HEADER_ROWS + sum(
                    self._row_lines(r) for r in self._cat_rows(cat))
            self._adv_layout_dirty = True
            return

        self._fast_destroy_children(self.browse_frame)
        self._adv_items = []
        self._adv_items_by_key = {}
        self._adv_best_item = None
        self._adv_rows = []
        self._adv_cards = {}
        self._adv_col_frames = []
        self._adv_wide_col = None
        self._adv_layout_dirty = True

        if view != 'all':
            self._adv_view_built = view
            self._adv_wide_wrap = wrap
            self._render_wide(view, wrap)
            return

        # Masonry layout. A grid row is as tall as its tallest card, so a
        # 1-module card next to a 7-module one left ~200 px of dead space under
        # it. Independent columns let each card sit right under the previous
        # one; every card goes to whichever column is currently shortest.
        #
        # Create all MAX_CARD_COLS column frames before the cards so every card
        # (parented to browse_frame and packed `in_=col`) always stays above
        # the column frames in stacking order across future column reflows.
        for c in range(self.MAX_CARD_COLS):
            col = tk.Frame(self.browse_frame, bg=self.CLR_APP)
            self._adv_col_frames.append(col)
        columns = []
        for c in range(cols):
            col = self._adv_col_frames[c]
            col.grid(row=0, column=c, sticky='new', padx=6)
            columns.append([col, 0])
        for ci, cat in enumerate(CATALOG):
            target = min(columns, key=lambda c: c[1])
            card = self._make_card(self.browse_frame, cat, wrap, ci)
            card.pack(in_=target[0], fill='x', pady=(0, 12))
            self._adv_cards[ci] = card
            target[1] += self.CARD_HEADER_ROWS + sum(
                self._row_lines(r) for r in self._cat_rows(cat))
        self._adv_view_built = 'all'

    @staticmethod
    def _row_lines(row):
        eds = row['editions']
        return 1 if len(eds) == 1 else 1 + len(edition_groups(eds))

    def _build_wide_panel(self, col, ci, cat, view, wrap):
        panel = tk.Frame(col, bg=self.CLR_PANEL, highlightthickness=1,
                         highlightbackground=self.CLR_BORDER,
                         highlightcolor=self.CLR_BORDER, takefocus=0)
        self._card_header(panel, cat, wrap, ci, wide=True)
        body = tk.Frame(panel, bg=self.CLR_PANEL)
        body.pack(fill='x', padx=10, pady=8)
        if view == 'grid':
            self._make_grid_table(body, cat, ci)
        else:
            rows = self._cat_rows(cat)
            for ri, row in enumerate(rows):
                if ri > 0:
                    tk.Frame(body, bg='#D6CBC0', height=1).pack(
                        fill='x', padx=6, pady=2)
                self._make_row(body, cat, row, wrap, wide=True, ci=ci)
        self._adv_cards[ci] = panel
        return panel

    def _render_wide(self, view, wrap):
        """'By category' and 'Grid': one wide column, the sidebar's category
        or every category stacked."""
        current = self._adv_state()['cat']
        col = tk.Frame(self.browse_frame, bg=self.CLR_APP)
        col.grid(row=0, column=0, sticky='new', padx=6)
        self._adv_wide_col = col
        for ci, cat in enumerate(CATALOG):
            if current is not None and ci != current:
                continue
            panel = self._build_wide_panel(col, ci, cat, view, wrap)
            panel.pack(fill='x', pady=(0, 12))

    def _show_wide_category(self, target_cat):
        """Switch the displayed category in 'By category' / 'Grid' without
        destroying panels already built."""
        view = self._adv_state()['view']
        col = self._adv_wide_col
        if (view == 'all' or self._adv_view_built != view
                or not self._alive(col)):
            self._render_cards()
            return
        wrap = self._adv_wide_wrap
        built_any = False
        want = range(len(CATALOG)) if target_cat is None else (target_cat,)
        canvas = getattr(self, '_browse_canvas', None)
        with _freeze_redraw(canvas):
            for ci in want:
                if ci not in self._adv_cards:
                    self._build_wide_panel(col, ci, CATALOG[ci], view, wrap)
                    built_any = True
            for panel in self._adv_cards.values():
                panel.pack_forget()
            for ci in want:
                panel = self._adv_cards.get(ci)
                if panel is not None:
                    panel.pack(fill='x', pady=(0, 12))
            self._adv_layout_dirty = True
            if built_any:
                self._apply_adv_filter()
        sync = getattr(self, '_sync_browse_scrollregion', None)
        if sync is not None:
            sync()

    def _card_header(self, card, cat, wrap, ci, wide=False):
        top = tk.Frame(card, bg=self.CLR_PANEL)
        top.pack(fill='x', padx=14, pady=(12 if wide else 10, 0))
        title = tk.Label(top, text=cat['category'], bg=self.CLR_PANEL, fg=self.CLR_TEXT,
                         font=self.FONT_ADV_CARD_TITLE if wide else self.FONT_CARD,
                         anchor='w', justify='left', wraplength=wrap)
        title.pack(side='left', anchor='w')
        if cat.get('experimental'):
            tk.Label(top, text="EXPERIMENTAL", bg=self.CLR_WARN, fg=self.CLR_TEXT_LIGHT,
                     font=self.FONT_LABEL, padx=6, pady=1).pack(side='left', padx=(8, 0))
        count = tk.Label(top, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                         font=self.FONT_ADV_COUNT)
        first_key = cat['modules'][0][1]
        folder_btn = ttk.Button(
            top, text=self._icon('folder'), style='AuxIcon.TButton', width=3,
            command=lambda k=first_key: self.open_script_folder(k))
        folder_btn.pack(side='right')
        self._add_tooltip(folder_btn, "Open script folder")
        count.pack(side='right', padx=(0, 8))
        card._pica_title = title
        card._pica_count = count
        card._pica_ci = ci

        meta_text = f"{cat['type']}  ·  {cat['instruments']}" if cat.get('type') else cat['instruments']
        tk.Label(card, text=meta_text, bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_ADV_META,
                 anchor='w', justify='left', wraplength=wrap
                 ).pack(fill='x', padx=14, pady=(3, 6))

        tk.Frame(card, bg=self.CLR_BORDER, height=1).pack(fill='x', padx=0, pady=(0, 0))

    def _make_card(self, parent, cat, wrap=320, ci=None):
        card = tk.Frame(parent, bg=self.CLR_PANEL, highlightthickness=1,
                        highlightbackground=self.CLR_BORDER,
                        highlightcolor=self.CLR_BORDER, takefocus=0)
        self._card_header(card, cat, wrap, ci)
        body = tk.Frame(card, bg=self.CLR_PANEL)
        body.pack(fill='x', padx=6, pady=6)
        for row in self._cat_rows(cat):
            self._make_row(body, cat, row, wrap, ci=ci)
        return card

    def _launch_button(self, parent, cat, ed, ci=None):
        """One edition's launch button: '▶ LS350', or '▶ Open'.

        Every launch control in the browser is this button, so they all look
        alike and all open their program on one click. A settings row (the
        gauge address) opens its dialog instead of a script.
        """
        action = self._open_setting if ed.get('setting') else self.launch_script
        button = ttk.Button(parent, text="▶ " + edition_button_text(ed),
                            style='Var.TButton', width=0,
                            command=lambda k=ed['key'], a=action: a(k))
        button._pica_key = ed['key']        # which program this button opens
        button._pica_label = ed['label']    # its catalogue label
        # Rest the pointer on the button and the card says what the program
        # measures, which instruments it opens and what it asks for.
        self._add_module_hover(button, ed['key'], ed['label'], cat['category'],
                               ed['family'], bool(cat.get('experimental')))
        key = ed['key']
        if key not in self._adv_text:
            self._adv_text[key] = edition_text(cat, ed)
        item = {'cat': cat, 'ci': ci, 'ed': ed, 'widget': button,
                'text': self._adv_text[key], 'dim': False}
        self._adv_items.append(item)
        self._adv_items_by_key[key] = item
        return button

    def _make_row(self, parent, cat, row, wrap, wide=False, ci=None):
        """One measurement: its name, then its editions grouped by role.

        In a card a row with one edition is one line (name left, tag and
        button right); a row with several puts each role on its own line
        under the name without extra wrapper Frames (fewer Win32 HWNDs).
        In the wide List view, role groups stack cleanly in column 1 so
        multi-role rows (Reads T only / Controls T / CCR) never overflow
        horizontally or clip the CCR controls on standard screens.
        """
        eds = row['editions']
        groups = edition_groups(eds)
        single = len(eds) == 1
        beside = False
        if wide:
            name_wrap = 330
        elif single:
            # Tag and button beside the name when the three fit on one line,
            # otherwise under it like a row with several editions.
            mod_font = self._measure_font(self.FONT_ADV_ROW_COMPACT)
            btn_font = self._measure_font(
                (self.SYMBOL_FAMILY, self.FONT_SIZE_BASE - 2, 'bold'))
            ed = eds[0]
            need = (mod_font.measure(row['name'])
                    + btn_font.measure("▶ " + edition_button_text(ed))
                    + 44
                    + (self._measure_font(self.FONT_LABEL).measure(
                        MODE_TAGS[ed['mode']]) + 22 if ed['mode'] else 0))
            beside = need <= wrap + 60
            name_wrap = wrap
        else:
            name_wrap = wrap
        name_font = self.FONT_ADV_ROW if wide else self.FONT_ADV_ROW_COMPACT
        first_item = len(self._adv_items)
        tags = []
        many_roles = len(groups) > 1

        if wide:
            line = tk.Frame(parent, bg=self.CLR_PANEL)
            line.pack(fill='x', pady=(4, 3))
            line.columnconfigure(0, weight=0, minsize=350)
            line.columnconfigure(1, weight=1)
            name_box = tk.Frame(line, bg=self.CLR_PANEL)
            name_box.grid(row=0, column=0, sticky='nw', padx=(8, 14), pady=4)
            name = tk.Label(name_box, text=row['name'], bg=self.CLR_PANEL,
                            fg=self.CLR_TEXT, font=name_font, anchor='w',
                            justify='left', wraplength=name_wrap)
            name.pack(anchor='w')
            what = module_info(eds[0]['key']).get('what', '')
            if what:
                first_sent = what.split('. ')[0].rstrip('.')
                if len(first_sent) > 105:
                    first_sent = first_sent[:102].rstrip() + "…"
                tk.Label(name_box, text=first_sent, bg=self.CLR_PANEL,
                         fg=self.CLR_TEXT_DIM, font=self.FONT_ADV_SUB,
                         anchor='w', justify='left', wraplength=name_wrap
                         ).pack(anchor='w', pady=(2, 0))
            wide_holder = tk.Frame(line, bg=self.CLR_PANEL)
            wide_holder.grid(row=0, column=1, sticky='nw', pady=3)
            for gi, (mode, group) in enumerate(groups):
                holder = tk.Frame(wide_holder, bg=self.CLR_PANEL)
                holder.pack(anchor='w', pady=(0, 3) if gi < len(groups) - 1 else (0, 0))
                if mode is not None or many_roles:
                    tag = self._mode_tag(holder, mode)
                    tag.pack(side='left', padx=(0, 6))
                    tags.append((tag, [e['key'] for e in group]))
                for ed in group:
                    self._launch_button(holder, cat, ed, ci=ci).pack(
                        side='left', padx=(0, 4))
        elif beside:
            line = tk.Frame(parent, bg=self.CLR_PANEL)
            line.pack(fill='x', pady=(2, 1))
            name = tk.Label(line, text=row['name'], bg=self.CLR_PANEL,
                            fg=self.CLR_TEXT, font=name_font, anchor='w',
                            justify='left', wraplength=name_wrap)
            name.pack(side='left', padx=(6, 8), pady=2)
            mode, group = groups[0]
            for ed in reversed(group):
                self._launch_button(line, cat, ed, ci=ci).pack(
                    side='right', padx=(0, 4))
            if mode is not None:
                tag = self._mode_tag(line, mode)
                tag.pack(side='right', padx=(0, 4))
                tags.append((tag, [e['key'] for e in group]))
        else:
            # Flat card row: name label and role lines sit directly in `body`
            # (saves ~100 wrapper Frame HWNDs across All cards).
            name = tk.Label(parent, text=row['name'], bg=self.CLR_PANEL,
                            fg=self.CLR_TEXT, font=name_font, anchor='w',
                            justify='left', wraplength=name_wrap)
            name.pack(fill='x', padx=(6, 8), pady=(4, 1))
            for mode, group in groups:
                holder = tk.Frame(parent, bg=self.CLR_PANEL)
                holder.pack(fill='x', padx=(22, 4), pady=1)
                if mode is not None or many_roles:
                    tag = self._mode_tag(holder, mode)
                    tag.pack(side='left', padx=(0, 4))
                    tags.append((tag, [e['key'] for e in group]))
                for ed in group:
                    self._launch_button(holder, cat, ed, ci=ci).pack(
                        side='left', padx=(0, 3))

        self._add_module_hover(name, eds[0]['key'], eds[0]['label'],
                               cat['category'], eds[0]['family'],
                               bool(cat.get('experimental')))
        self._adv_rows.append({'name': name, 'tags': tags,
                               'items': self._adv_items[first_item:],
                               'dim': False})

    def _make_grid_table(self, parent, cat, ci=None):
        """Measurements down, (role, controller) across; a gap where that
        edition does not exist."""
        rows = self._cat_rows(cat)
        cols = grid_columns(rows)
        table = tk.Frame(parent, bg=self.CLR_BORDER)
        table.pack(anchor='w')
        cell_bg = self.CLR_PANEL2
        tk.Label(table, text="Measurement", bg=self.CLR_ACCENT_SOFT,
                 fg=self.CLR_TEXT, font=self.FONT_LABEL, anchor='w', padx=8
                 ).grid(row=0, column=0, sticky='nsew', padx=(0, 1), pady=(0, 1))
        for c, (mode, ctrl, variant) in enumerate(cols, start=1):
            head = tk.Frame(table, bg=self.CLR_ACCENT_SOFT)
            head.grid(row=0, column=c, sticky='nsew', padx=(0, 1), pady=(0, 1))
            self._mode_tag(head, mode).pack(padx=6, pady=(4, 0))
            tk.Label(head, text=(variant.capitalize() if variant
                                 else CONTROLLER_TEXT.get(ctrl, "none")),
                     bg=self.CLR_ACCENT_SOFT, fg=self.CLR_TEXT_DIM,
                     font=self.FONT_ADV_STATUS).pack(padx=6, pady=(0, 4))
        for r, row in enumerate(rows, start=1):
            name = tk.Label(table, text=row['name'], bg=self.CLR_PANEL,
                            fg=self.CLR_TEXT, font=self.FONT_ADV_ROW_COMPACT,
                            anchor='w', justify='left', wraplength=320, padx=10)
            name.grid(row=r, column=0, sticky='nsew', padx=(0, 1), pady=(0, 1))
            first_item = len(self._adv_items)
            by_col = {edition_column(e): e for e in row['editions']}
            for c, col in enumerate(cols, start=1):
                ed = by_col.get(col)
                if ed is None:
                    # One Label directly in the grid (no wrapper Frame): cuts
                    # hundreds of Win32 HWNDs from the Grid view.
                    tk.Label(table, text="—", bg=cell_bg, fg=self.CLR_DIM_TEXT,
                             font=self.FONT_SMALL, padx=8, pady=3
                             ).grid(row=r, column=c, sticky='nsew',
                                    padx=(0, 1), pady=(0, 1))
                else:
                    cell = tk.Frame(table, bg=cell_bg)
                    cell.grid(row=r, column=c, sticky='nsew', padx=(0, 1), pady=(0, 1))
                    self._launch_button(cell, cat, ed, ci=ci).pack(padx=8, pady=3)
            self._add_module_hover(name, row['editions'][0]['key'],
                                   row['editions'][0]['label'], cat['category'],
                                   row['editions'][0]['family'],
                                   bool(cat.get('experimental')))
            self._adv_rows.append({'name': name, 'tags': [],
                                   'items': self._adv_items[first_item:],
                                   'dim': False})

    def _rebuild_browse(self):
        if not self._browse_alive():
            self.log("Module list is rebuilt when Advanced Options opens.")
            return
        self._adv_view_built = None
        self._render_cards()
        self.log("Module list refreshed.")

    # ---------------------------------------------------------------- filter
    def _adv_filter_args(self):
        st = self._adv_state()
        return {'words': (),
                'controllers': tuple(st['controllers']),
                'modes': tuple(st['modes']),
                'no_controller': st['no_controller'],
                'hide_experimental': st['hide_exp'],
                'kinds': tuple(st['kinds']),
                'rig_keys': self._adv_rig_keys()}

    def _adv_all_editions(self):
        """Every edition of the catalogue with its filter text, built once."""
        cached = self.__dict__.get('_adv_all')
        if cached is None:
            cached = [(cat, ed, edition_text(cat, ed)) for cat in CATALOG
                      for row in self._cat_rows(cat) for ed in row['editions']]
            self._adv_all = cached
        return cached

    def _adv_ranked(self):
        """Keys the filter box matches, best first; None for an empty box.

        Two ways of matching, the stricter one first:
          * every word typed is three letters or more and some programs
            hold all of them literally ("ls340", "reads", "ccr cooling"):
            exactly those, in the fuzzy order where it ranks them;
          * otherwise the Ctrl+F fuzzy search (typos, "lcr", "k2400rt"),
            keeping hits within ADV_MATCH_CUTOFF of the best score.
        Short words ("r vs t") go to the fuzzy search: matched literally,
        a lone "r" or "t" is in nearly every program's text.
        """
        query = self._adv_state()['query'].strip()
        if not query:
            return None
        cache = self.__dict__.setdefault('_adv_rank_cache', {})
        if not isinstance(cache, dict):
            cache = {}
            self._adv_rank_cache = cache
        cached = cache.get(query)
        if cached is not None:
            return cached
        hits = search_modules(self._search_index, query, limit=300)
        order = {h['key']: i for i, h in enumerate(hits)}
        words = query.lower().split()
        literal = []
        if all(len(w) >= 3 for w in words):
            literal = [ed['key'] for _cat, ed, text in self._adv_all_editions()
                       if all(w in text for w in words)]
        if literal:
            ranked = sorted(literal, key=lambda k: order.get(k, len(order)))
        elif hits:
            floor = hits[0]['score'] * self.ADV_MATCH_CUTOFF
            ranked = [h['key'] for h in hits if h['score'] >= floor]
        else:
            ranked = []
        if len(cache) >= 64:
            cache.clear()
        cache[query] = ranked
        return ranked

    def _adv_filtering(self):
        args = self._adv_filter_args()
        return bool(self._adv_ranked() is not None
                    or args['controllers'] or args['modes']
                    or args['no_controller'] or args['hide_experimental']
                    or args['kinds'] or args['rig_keys'] is not None)

    def _apply_adv_filter(self):
        """Dim what the filter box and chips rule out; count what is left.

        Restyles the widgets already built -- no rebuild -- and only those
        whose state changed, so typing stays instant.
        """
        if not self._browse_alive():
            return
        args = self._adv_filter_args()
        kinds = args.pop('kinds')
        ranked = self._adv_ranked()
        filtering = bool(ranked is not None
                         or args['controllers'] or args['modes']
                         or args['no_controller'] or args['hide_experimental']
                         or kinds or args['rig_keys'] is not None)
        if ranked is not None:
            match = set(ranked)
            args['rig_keys'] = (match if args['rig_keys'] is None
                                else match & args['rig_keys'])
        passing = set()
        # Each "I want to measure" chip counts what it would show with every
        # other filter as it is, so the numbers say what a click will give.
        # Judged over the whole catalogue, not the widgets on screen: the
        # By category and Grid pages show one category, and the counts, the
        # sidebar and the best match must still see all of them.
        kind_counts = {}
        for cat, ed, text in self._adv_all_editions():
            ok = edition_passes(cat, ed, text=text, **args)
            if ok:
                kind = measure_kind(cat)
                if not ed.get('setting'):
                    kind_counts[kind] = kind_counts.get(kind, 0) + 1
                if not kinds or kind in kinds:
                    passing.add(ed['key'])
        best_key = None
        self._adv_matches = ([k for k in ranked if k in passing]
                             if ranked is not None else [])
        best_key = self._adv_best_key()
        for item in self._adv_items:
            key = item['ed']['key']
            ok = key in passing
            want_dim = not ok
            if item['dim'] != want_dim:
                item['dim'] = want_dim
                if key != best_key:
                    try:
                        item['widget'].configure(
                            style='VarDim.TButton' if want_dim else 'Var.TButton')
                    except tk.TclError:
                        pass
        self._adv_paint_best()
        for row in self._adv_rows:
            dim = not any(i['ed']['key'] in passing for i in row['items'])
            if dim != row['dim']:
                row['dim'] = dim
                try:
                    row['name'].configure(
                        fg=self.CLR_DIM_TEXT if dim else self.CLR_TEXT)
                except tk.TclError:
                    pass
            for tag, keys in row['tags']:
                tdim = not any(k in passing for k in keys)
                if getattr(tag, '_pica_dim', False) != tdim:
                    tag._pica_dim = tdim
                    bg, fg = self.MODE_TAG_COLOURS[tag._pica_mode][1 if tdim else 0]
                    try:
                        tag.configure(bg=bg, fg=fg)
                    except tk.TclError:
                        pass

        for (what, key), chip in self._adv_chips.items():
            if what == 'kinds':
                text = (chip._pica_text + "  ✕" if key in kinds
                        else chip._pica_text + f"  ({kind_counts.get(key, 0)})")
                if getattr(chip, '_pica_last_text', None) != text:
                    chip._pica_last_text = text
                    try:
                        chip.configure(text=text)
                    except tk.TclError:
                        pass

        # Counts: per category, on the cards and in the sidebar.
        total_all, hits_all, cats_hit = 0, 0, 0
        cat_keys_list = self._adv_cat_keys
        for ci in range(len(CATALOG)):
            keys = cat_keys_list[ci]
            total = len(keys)
            hits = sum(1 for k in keys if k in passing) if filtering else total
            total_all += total
            hits_all += hits
            cats_hit += bool(hits)
            text = f"{hits} / {total}" if filtering else str(total)
            fg = self.CLR_TEXT if hits else self.CLR_DIM_TEXT
            nav = self._adv_nav.get(ci)
            if nav is not None:
                if getattr(nav[3], '_pica_last_text', None) != text:
                    nav[3]._pica_last_text = text
                    try:
                        nav[3].configure(text=text)
                    except tk.TclError:
                        pass
                if getattr(nav[2], '_pica_last_fg', None) != fg:
                    nav[2]._pica_last_fg = fg
                    try:
                        nav[2].configure(fg=fg)
                    except tk.TclError:
                        pass
            card = self._adv_cards.get(ci)
            if card is not None:
                ctext = text if filtering else ""
                if getattr(card._pica_count, '_pica_last_text', None) != ctext:
                    card._pica_count._pica_last_text = ctext
                    try:
                        card._pica_count.configure(text=ctext)
                    except tk.TclError:
                        pass
                if getattr(card._pica_title, '_pica_last_fg', None) != fg:
                    card._pica_title._pica_last_fg = fg
                    try:
                        card._pica_title.configure(fg=fg)
                    except tk.TclError:
                        pass
        nav = self._adv_nav.get(None)
        if nav is not None:
            all_text = f"{hits_all} / {total_all}" if filtering else str(total_all)
            if getattr(nav[3], '_pica_last_text', None) != all_text:
                nav[3]._pica_last_text = all_text
                try:
                    nav[3].configure(text=all_text)
                except tk.TclError:
                    pass
        self._adv_counts = (total_all, hits_all, cats_hit, filtering)
        self._paint_adv_status()

    def _paint_adv_status(self):
        status = getattr(self, '_adv_status', None)
        if status is None:
            return
        total_all, hits_all, cats_hit, filtering = self._adv_counts
        if filtering:
            st = self._adv_state()
            where = ""
            if st['rig']:
                ctrl = st['rig_ctrl'] if st['rig_ctrl'] is not None else \
                    default_controller_for(st['rig'])
                where = (f" on the {self.RIG_SHORT[st['rig']]} "
                         f"({self.RIG_CTRL_SHORT.get(ctrl, ctrl)})")
            text = (f"{hits_all} of {total_all} modules match{where}, "
                    f"in {cats_hit} categor{'y' if cats_hit == 1 else 'ies'}")
            best = self._adv_best_key()
            if best is not None:
                n = len(self._adv_matches)
                text += (f"  ·  match {self._adv_best + 1} of {n}: "
                         f"{self._adv_label(best)}   — Enter opens it, "
                         f"↓ ↑ for the next")
            else:
                text += "  (the rest are dimmed, not hidden)"
        else:
            text = f"{total_all} modules in {len(CATALOG)} categories"
        if getattr(status, '_pica_last_text', None) != text:
            status._pica_last_text = text
            try:
                status.configure(text=text)
            except tk.TclError:
                pass
        clr = getattr(self, '_adv_clear_link', None)
        if self._alive(clr):
            if filtering:
                clr.pack(side='left', padx=(10, 0))
            else:
                clr.pack_forget()

    # ------------------------------------------------ Quick Select (main screen)
    # Three questions, asked in plain language and in the order a person
    # actually thinks in: what kind of measurement, which module, which
    # protocol. Each answer explains itself underneath, and the status strip
    # narrows to the instruments that answer needs.
    def _build_quick(self, parent):
        outer = tk.Frame(parent, bg=self.CLR_APP)
        outer.grid(row=1, column=0, sticky='nsew')

        card = tk.Frame(outer, bg=self.CLR_PANEL, highlightthickness=1,
                        highlightbackground=self.CLR_BORDER_CRISP,
                        highlightcolor=self.CLR_BORDER_CRISP, takefocus=0)
        card.pack(fill='both', expand=True)
        inner = tk.Frame(card, bg=self.CLR_PANEL)
        inner.pack(fill='both', expand=True, padx=24, pady=14)

        # Centered system-first hero: shows which rig is active and opens
        # the rig switcher menu on click, narrowing the dropdowns below.
        self._build_system_bar(inner)

        grid = tk.Frame(inner, bg=self.CLR_PANEL)
        grid.pack(fill='x')
        grid.columnconfigure((0, 1, 2), weight=1, uniform='q')

        self.cat_var = tk.StringVar()
        self.mod_var = tk.StringVar()
        self.proto_var = tk.StringVar()
        self._step_badges = {}

        self.cat_combo = self._combo_column(
            grid, 0, "1", "Category", self.cat_var,
            [c['category'] for c in self._quick_categories()], 'readonly',
            self._on_quick_category)
        self.mod_combo = self._combo_column(
            grid, 1, "2", "Module", self.mod_var, [], 'disabled',
            self._on_quick_module)
        self.proto_combo = self._combo_column(
            grid, 2, "3", "Protocol", self.proto_var, [], 'disabled',
            self._on_quick_protocol)

        # The Launch row is packed BEFORE the description stack: pack hands
        # out space in packing order, so on a short screen the descriptions
        # are what get clipped, never the Launch button. Pack Launch and
        # Folder FIRST on the right so they never shrink at 125% scaling.
        actions_wrap = tk.Frame(inner, bg=self.CLR_PANEL)
        actions_wrap.pack(fill='x', side='bottom')
        tk.Frame(actions_wrap, bg=self.CLR_RULE, height=1).pack(
            fill='x', pady=(0, 8))
        actions = tk.Frame(actions_wrap, bg=self.CLR_PANEL)
        actions.pack(fill='x')

        self.launch_btn = ttk.Button(actions, text="▶  Launch Protocol",
                                     style='Launch.TButton', state='disabled',
                                     width=22, command=self._launch_selected)
        self.launch_btn.pack(side='right')
        self.folder_btn = ttk.Button(actions, text="Folder", style='Action.TButton',
                                     state='disabled', command=self._folder_selected)
        self.folder_btn.pack(side='right', padx=(0, 8))

        readiness = tk.Frame(actions, bg=self.CLR_PANEL)
        readiness.pack(side='left', fill='x', expand=True, padx=(0, 12))
        self._launch_hint_dot = tk.Label(
            readiness, text="●", bg=self.CLR_PANEL, fg=self.CLR_TEXT_FAINT,
            font=self.FONT_DOT)
        self._launch_hint_dot.pack(side='left', padx=(0, 5))
        self._launch_hint_lbl = tk.Label(
            readiness,
            text="Choose Category → Module → Protocol to arm Launch",
            bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM, font=self.FONT_SMALL,
            anchor='w', justify='left')
        self._launch_hint_lbl.pack(side='left', fill='x', expand=True)
        readiness.bind(
            '<Configure>',
            lambda e: self._launch_hint_lbl.config(
                wraplength=max(140, e.width - 24)),
            add='+')

        # Description stack: one stepped micro-card per level, filled in as
        # the user narrows down and quiet until then. Hosted in a scrollable
        # viewport whose scrollbar appears only if a short window or a long
        # protocol description actually overflows, so text is never clipped.
        desc_wrap = tk.Frame(inner, bg=self.CLR_PANEL)
        desc_wrap.pack(fill='both', expand=True, pady=(10, 8))
        desc_wrap.rowconfigure(0, weight=1)
        desc_wrap.columnconfigure(0, weight=1)
        self._desc_vsb = ttk.Scrollbar(desc_wrap, orient='vertical')
        self._desc_vsb_shown = False

        def _sync_desc_sb(lo, hi):
            self._desc_vsb.set(lo, hi)
            need = (float(hi) - float(lo)) < 0.999
            if need and not self._desc_vsb_shown:
                self._desc_vsb.grid(row=0, column=1, sticky='ns', padx=(6, 0))
                self._desc_vsb_shown = True
            elif not need and self._desc_vsb_shown:
                self._desc_vsb.grid_remove()
                self._desc_vsb_shown = False

        self._desc_vp = _ScrollViewport(
            desc_wrap, bg=self.CLR_PANEL, step=20,
            yscrollcommand=_sync_desc_sb)
        self._desc_vp.grid(row=0, column=0, sticky='nsew')
        self._desc_vsb.configure(command=self._desc_vp.yview)
        desc = self._desc_vp.content
        self._desc_last_wrap = None
        self._desc_blocks = {
            'category': self._desc_block(desc, "CATEGORY"),
            'module': self._desc_block(desc, "MODULE"),
            'protocol': self._desc_block(desc, "PROTOCOL"),
        }
        # Body text wraps to whatever width the viewport currently gives it.
        self._desc_vp.bind("<Configure>", self._rewrap_descriptions, add='+')

        def _on_desc_wheel(event):
            if not self._desc_vsb_shown:
                return
            delta = -1 if event.delta > 0 else 1 if event.delta < 0 else 0
            if delta:
                self._desc_vp.yview_scroll(delta * 2, 'units')
            return "break"

        def _bind_wheel_tree(w):
            w.bind("<MouseWheel>", _on_desc_wheel, add='+')
            for child in w.winfo_children():
                _bind_wheel_tree(child)
        _bind_wheel_tree(self._desc_vp)

        self._selected_key = None
        self._reset_descriptions()
        self._update_step_badges()
        self._update_launch_readiness()

    # ------------------------------------------------ System Under Use hero
    # Borderless centered system-first header (P2): small "SYSTEM UNDER USE"
    # kicker, large borderless clickable rig title that opens a clean 4-system
    # popup menu (CCR, MFP / PPMS, LN2 Probe, All Systems), and a quiet
    # inline Temperature Controller picker inside the subtitle line below.
    FONT_SUB_PICK = ('Segoe UI', FONT_SIZE_BASE - 2, 'bold')
    # Resting look of the selected rig title and controller (#53 Q): accent
    # text on the plain panel, no tinted box. Both fonts are already bold.
    # Hover highlights only the text colour (no surrounding box); the label
    # padding is unchanged, so nothing moves on hover or selection change.
    SELECTED_PICK_STYLE = {'bg': CLR_PANEL, 'fg': CLR_ACCENT}

    def _quick_categories(self):
        """The Quick Select catalogue as filtered for the rig in use."""
        view = getattr(self, '_quick_view', None)
        return QUICK_CATALOG if view is None else view

    def _build_system_bar(self, parent):
        hero = tk.Frame(parent, bg=self.CLR_PANEL)
        hero.pack(fill='x', pady=(0, 12))
        self._system_bar = hero

        tk.Label(hero, text="SYSTEM UNDER USE", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL
                 ).pack(anchor='center', pady=(0, 2))

        # Borderless hero trigger: sits directly on the cream panel with no
        # box at rest or on hover; only the text colour shifts on hover.
        trigger = tk.Frame(hero, bg=self.CLR_PANEL, cursor='hand2',
                           takefocus=1, highlightthickness=0)
        trigger.pack(anchor='center')
        self.system_trigger = trigger

        self._system_trigger_var = tk.StringVar()
        title_lbl = tk.Label(
            trigger, textvariable=self._system_trigger_var,
            **self.SELECTED_PICK_STYLE,
            font=self.FONT_TITLE, padx=10, pady=3, cursor='hand2')
        title_lbl.pack(side='left')
        chevron = tk.Label(
            trigger, text="▾", bg=self.CLR_PANEL, fg=self.CLR_ACCENT,
            font=self.FONT_COMBO, padx=4, pady=3, cursor='hand2')
        chevron.pack(side='left')
        self._system_trigger_parts = (trigger, title_lbl, chevron)

        self._system_menu = tk.Menu(
            trigger, tearoff=0, font=self.FONT_COMBO,
            bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            activebackground=self.CLR_ACCENT,
            activeforeground=self.CLR_TEXT_LIGHT, relief='flat', bd=1)

        self._sys_hovered = False
        self._sys_focused = False
        for w in self._system_trigger_parts:
            w.bind("<Button-1>", self._open_system_menu)
            w.bind("<Enter>", lambda _e: self._hover_system_trigger(True))
            w.bind("<Leave>", lambda _e: self._hover_system_trigger(False))
        trigger.bind("<FocusIn>", lambda _e: self._focus_system_trigger(True))
        trigger.bind("<FocusOut>", lambda _e: self._focus_system_trigger(False))
        for key in ("<Return>", "<space>", "<Down>", "<Alt-Down>"):
            trigger.bind(key, self._open_system_menu)

        # Quiet subtitle line: "<range> · [Controller ▾] · <N> protocols"
        sub_row = tk.Frame(hero, bg=self.CLR_PANEL)
        sub_row.pack(anchor='center', pady=(4, 0))
        self._system_range_lbl = tk.Label(
            sub_row, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
            font=self.FONT_SMALL)
        self._system_range_lbl.pack(side='left')

        # Selected controller: accent text, no pill at rest (#53 Q). The
        # label padding stays, so the line does not shift on hover/change.
        ctrl_trigger = tk.Frame(sub_row, bg=self.SELECTED_PICK_STYLE['bg'],
                                cursor='hand2', takefocus=1,
                                highlightthickness=0)
        ctrl_trigger.pack(side='left', padx=6)
        self.controller_trigger = ctrl_trigger
        self._controller_var = tk.StringVar()
        ctrl_lbl = tk.Label(
            ctrl_trigger, textvariable=self._controller_var,
            **self.SELECTED_PICK_STYLE,
            font=self.FONT_SUB_PICK, padx=7, pady=1, cursor='hand2')
        ctrl_lbl.pack(side='left')
        ctrl_chev = tk.Label(
            ctrl_trigger, text="▾", bg=self.SELECTED_PICK_STYLE['bg'],
            fg=self.CLR_ACCENT, font=self.FONT_SMALL, padx=3, pady=1,
            cursor='hand2')
        ctrl_chev.pack(side='left')
        self._controller_trigger_parts = (ctrl_trigger, ctrl_lbl, ctrl_chev)

        self._controller_menu = tk.Menu(
            ctrl_trigger, tearoff=0, font=self.FONT_BASE,
            bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            activebackground=self.CLR_ACCENT,
            activeforeground=self.CLR_TEXT_LIGHT, relief='flat', bd=1)

        self._ctrl_hovered = False
        self._ctrl_focused = False
        for w in self._controller_trigger_parts:
            w.bind("<Button-1>", self._open_controller_menu)
            w.bind("<Enter>", lambda _e: self._hover_controller_trigger(True))
            w.bind("<Leave>", lambda _e: self._hover_controller_trigger(False))
        ctrl_trigger.bind("<FocusIn>", lambda _e: self._focus_controller_trigger(True))
        ctrl_trigger.bind("<FocusOut>", lambda _e: self._focus_controller_trigger(False))
        for key in ("<Return>", "<space>", "<Down>", "<Alt-Down>"):
            ctrl_trigger.bind(key, self._open_controller_menu)

        self.system_summary = tk.Label(
            sub_row, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
            font=self.FONT_SMALL)
        self.system_summary.pack(side='left')

        tk.Frame(hero, bg=self.CLR_RULE, height=1).pack(
            fill='x', pady=(10, 0))

        self._paint_system_bar()

    def _paint_system_trigger_state(self):
        trigger, title_lbl, chevron = self._system_trigger_parts
        rest = self.SELECTED_PICK_STYLE
        active = getattr(self, '_sys_hovered', False) or getattr(self, '_sys_focused', False)
        bg = rest['bg']
        fg = self.CLR_HOVER if active else rest['fg']
        trigger.config(bg=bg)
        title_lbl.config(bg=bg, fg=fg)
        chevron.config(bg=bg, fg=self.CLR_HOVER if active else self.CLR_ACCENT)

    def _hover_system_trigger(self, inside):
        self._sys_hovered = bool(inside)
        self._paint_system_trigger_state()

    def _focus_system_trigger(self, focused):
        self._sys_focused = bool(focused)
        self._paint_system_trigger_state()

    def _paint_controller_trigger_state(self):
        trigger, lbl, chev = self._controller_trigger_parts
        rest = self.SELECTED_PICK_STYLE
        active = getattr(self, '_ctrl_hovered', False) or getattr(self, '_ctrl_focused', False)
        bg = rest['bg']
        fg = self.CLR_HOVER if active else rest['fg']
        trigger.config(bg=bg)
        lbl.config(bg=bg, fg=fg)
        chev.config(bg=bg, fg=self.CLR_HOVER if active else self.CLR_ACCENT)

    def _hover_controller_trigger(self, inside):
        self._ctrl_hovered = bool(inside)
        self._paint_controller_trigger_state()

    def _focus_controller_trigger(self, focused):
        self._ctrl_focused = bool(focused)
        self._paint_controller_trigger_state()

    def _populate_system_menu(self):
        """Fill the popup menu with the 4 pure system choices."""
        menu = self._system_menu
        menu.delete(0, 'end')
        for choice in _system_menu_choices():
            sid = choice['system']
            prefix = "●  " if sid == self._system_id else "    "
            menu.add_command(
                label=prefix + choice['label'],
                command=lambda s=sid: self._select_system(s))

    def _populate_controller_menu(self):
        """Fill the inline controller menu for the currently active rig."""
        menu = self._controller_menu
        menu.delete(0, 'end')
        for ctrl in controller_choices_for(self._system_id):
            cid = ctrl['id']
            prefix = "●  " if cid == self._controller else "    "
            menu.add_command(
                label=prefix + ctrl['label'],
                command=lambda c=cid: self._select_controller(c))

    def _open_system_menu(self, _event=None):
        if _OverlayPopup.is_open_for(self.system_trigger):
            _OverlayPopup.close_active(restore_focus=True)
            return "break"
        self.system_trigger.focus_set()
        self._populate_system_menu()
        choices = _system_menu_choices()
        items = []
        initial = 0
        for idx, choice in enumerate(choices):
            sid = choice['system']
            if sid == self._system_id:
                initial = idx
            prefix = "●  " if sid == self._system_id else "    "
            items.append((prefix + choice['label'],
                          lambda s=sid: self._select_system(s)))
        _OverlayPopup.show(self.system_trigger, items, self.FONT_BASE,
                           self._popup_colours(), initial=initial)
        return "break"

    def _open_controller_menu(self, _event=None):
        if _OverlayPopup.is_open_for(self.controller_trigger):
            _OverlayPopup.close_active(restore_focus=True)
            return "break"
        self.controller_trigger.focus_set()
        self._populate_controller_menu()
        choices = controller_choices_for(self._system_id)
        items = []
        initial = 0
        for idx, ctrl in enumerate(choices):
            cid = ctrl['id']
            if cid == self._controller:
                initial = idx
            prefix = "●  " if cid == self._controller else "    "
            items.append((prefix + ctrl['label'],
                          lambda c=cid: self._select_controller(c)))
        _OverlayPopup.show(self.controller_trigger, items, self.FONT_BASE,
                           self._popup_colours(), initial=initial)
        return "break"

    def _paint_system_bar(self):
        """Update the hero rig title, inline controller picker and count."""
        profile = _SYSTEM_BY_ID.get(self._system_id, _SYSTEM_BY_ID['ccr'])
        self._system_trigger_var.set(_system_trigger_label(self._system_id))
        self._system_range_lbl.config(text=f"{profile['range']}  ·")
        self._controller_var.set(_controller_trigger_label(self._controller))
        keys = {p['key'] for c in self._quick_categories()
                for m in c['modules'] for p in m['protocols']}
        noun = "protocol" if len(keys) == 1 else "protocols"
        self.system_summary.config(text=f"·  {len(keys)} {noun} available")

    def _select_system(self, system_id):
        """User picked a rig: switch to its default controller and narrow."""
        if system_id not in _SYSTEM_BY_ID or system_id == self._system_id:
            return "break"
        self._system_id = system_id
        self._controller = default_controller_for(system_id)
        save_system_selection(self._system_id, self._controller)
        self._apply_system_filter()
        self._adv_follow_system()       # Advanced Options' rig chip follows
        return "break"

    def _select_controller(self, controller_id):
        """User picked a temperature controller for the active rig."""
        profile = _SYSTEM_BY_ID.get(self._system_id, _SYSTEM_BY_ID['ccr'])
        if (controller_id not in profile['controller_choices']
                or controller_id == self._controller):
            return "break"
        self._controller = controller_id
        save_system_selection(self._system_id, self._controller)
        self._apply_system_filter()
        self._adv_follow_system()       # Advanced Options' rig chip follows
        return "break"

    def _apply_system_filter(self):
        """Rebuild the dropdowns for the rig and controller in use.

        A category, module or protocol that is still on offer stays chosen;
        the first one that is not is cleared together with everything below
        it, so a protocol the new rig cannot run is never left armed behind a
        live Launch button. Returns which level was cleared first
        ('category', 'module', 'protocol') or None if the choice survived.
        """
        old_cat, old_mod = self.cat_var.get(), self.mod_var.get()
        old_proto = self.proto_var.get()
        self._quick_view = filter_quick_catalog(
            QUICK_CATALOG, self._system_id, self._controller)
        self._paint_system_bar()
        view = self._quick_view
        self.cat_combo.config(values=[c['category'] for c in view])

        cleared = None
        cat_names = [c['category'] for c in view]
        if old_cat and old_cat in cat_names:
            ci = cat_names.index(old_cat)
            mod_names = [m['name'] for m in view[ci]['modules']]
            self.cat_combo.current(ci)
            self._on_quick_category(
                auto_pick=not old_mod or old_mod in mod_names)
            if old_mod and old_mod in mod_names:
                mi = mod_names.index(old_mod)
                self.mod_combo.current(mi)
                self._on_quick_module()
                labels = [p['label']
                          for p in view[ci]['modules'][mi]['protocols']]
                if old_proto and old_proto in labels:
                    self.proto_combo.current(labels.index(old_proto))
                    self._on_quick_protocol()
                elif old_proto:
                    cleared = 'protocol'
            elif old_mod:
                cleared = 'module'
        else:
            if old_cat:
                cleared = 'category'
            self.cat_var.set('')
            self.mod_var.set('')
            self.proto_var.set('')
            self.mod_combo.config(state='disabled', values=[])
            self.proto_combo.config(state='disabled', values=[])
            self._reset_descriptions()
            self._set_quick_actions(False)

        keys = {p['key'] for c in view for m in c['modules']
                for p in m['protocols']}
        self.log("System under use: " + _system_summary(
            self._system_id, len(keys), self._controller))
        gone = {'category': old_cat, 'module': old_mod,
                'protocol': old_proto}.get(cleared)
        if gone:
            self.log(f"  '{gone}' is not available on this system; "
                     f"{cleared} selection cleared.")
        self._paint_system_bar()
        self._update_step_badges()
        self._update_launch_readiness()
        strip = getattr(self, '_status_strip', None)
        if strip is not None:
            self._update_status_info_bar(strip)
        return cleared

    def _combo_column(self, parent, column, step_num, caption, var, values,
                      state, handler):
        """One labelled dropdown with numbered step badge in the 3-across row."""
        col = tk.Frame(parent, bg=self.CLR_PANEL)
        col.grid(row=0, column=column, sticky='ew',
                 padx=(0 if column == 0 else 7, 0 if column == 2 else 7))
        cap_row = tk.Frame(col, bg=self.CLR_PANEL)
        cap_row.pack(anchor='w', pady=(0, 4))
        badge = tk.Label(
            cap_row, text=step_num, bg=self.CLR_BORDER, fg=self.CLR_TEXT_LIGHT,
            font=('Segoe UI', self.FONT_SIZE_BASE - 4, 'bold'),
            width=2, pady=0)
        badge.pack(side='left', padx=(0, 6))
        tk.Label(cap_row, text=caption, bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_LABEL).pack(side='left')
        self._step_badges[column] = badge
        # Two lines tall and wrapping: some module names are longer than a
        # third of the window (see WrapDropdown).
        combo = WrapDropdown(col, textvariable=var, values=values, state=state,
                             font=self.FONT_COMBO, colours={
                                 'field': self.CLR_FIELD_READY,
                                 'field_disabled': self.CLR_FIELD_DISABLED,
                                 'text': self.CLR_TEXT,
                                 'dim': self.CLR_TEXT_DIM,
                                 'faint': self.CLR_TEXT_FAINT,
                                 'accent': self.CLR_ACCENT,
                                 'light': self.CLR_TEXT_LIGHT,
                                 'border': '#B29F8C',
                                 'border_active': '#B29F8C',
                                 'border_disabled': '#D2C4B5'})
        combo.pack(fill='x')
        combo.bind("<<ComboboxSelected>>", handler)
        return combo

    def _update_step_badges(self):
        """Colour the 1/2/3 step badges and highlight the active next dropdown."""
        badges = getattr(self, '_step_badges', None)
        if not badges:
            return
        combos = (
            getattr(self, 'cat_combo', None),
            getattr(self, 'mod_combo', None),
            getattr(self, 'proto_combo', None),
        )
        next_highlighted = False
        for idx, combo in enumerate(combos):
            badge = badges.get(idx)
            if badge is None or combo is None:
                continue
            enabled = combo.cget('state') != 'disabled'
            picked = bool(combo.get())
            is_next = enabled and not picked and not next_highlighted
            if is_next:
                next_highlighted = True
            if picked:
                bg = self.CLR_ACCENT if idx == 2 else self.CLR_OK
            elif is_next:
                bg = self.CLR_ACCENT
            else:
                bg = '#7B6E62'
            try:
                badge.config(bg=bg)
                if hasattr(combo, 'set_highlight'):
                    combo.set_highlight(is_next)
            except tk.TclError:
                pass

    def _update_launch_readiness(self):
        """Update the inline readiness cue next to the Launch button."""
        dot = getattr(self, '_launch_hint_dot', None)
        lbl = getattr(self, '_launch_hint_lbl', None)
        if dot is None or lbl is None:
            return
        try:
            if not getattr(self, '_selected_key', None):
                dot.config(fg=self.CLR_TEXT_FAINT)
                lbl.config(
                    text="Choose Category → Module → Protocol to arm Launch",
                    fg=self.CLR_TEXT_DIM, font=self.FONT_SMALL)
                return
            needed = [n for n in self._all_chip_names()
                      if n in getattr(self, '_needed_instruments', ())]
            if getattr(self, '_scanning', False) and needed:
                dot.config(fg=self.CLR_ACCENT)
                lbl.config(text="Checking required instruments…",
                           fg=self.CLR_TEXT_DIM, font=self.FONT_SMALL)
                return
            scan = getattr(self, '_last_scan', None)
            if needed and scan is not None and (
                    not scan.get('available') or scan.get('error')):
                dot.config(fg=self.CLR_ERR_FG)
                lbl.config(
                    text="Bus scan failed — check VISA or press Rescan VISA",
                    fg=self.CLR_ERR_FG,
                    font=('Segoe UI', self.FONT_SIZE_BASE - 2, 'bold'))
                return
            if not needed or scan is None:
                dot.config(fg=self.CLR_OK)
                lbl.config(text="Protocol selected — ready to launch",
                           fg=self.CLR_TILE_ON_FG,
                           font=('Segoe UI', self.FONT_SIZE_BASE - 2, 'bold'))
                return
            detected = scan.get('detected') or {}
            online = [n for n in needed if detected.get(n)]
            missing = [n for n in needed if not detected.get(n)]
            if not missing:
                noun = "instrument" if len(online) == 1 else "instruments"
                dot.config(fg=self.CLR_LIVE)
                lbl.config(
                    text=f"All {len(online)} required {noun} online",
                    fg=self.CLR_TILE_ON_FG,
                    font=('Segoe UI', self.FONT_SIZE_BASE - 2, 'bold'))
            else:
                miss_txt = ", ".join(missing[:2])
                if len(missing) > 2:
                    miss_txt += f" +{len(missing) - 2}"
                dot.config(fg=self.CLR_ACCENT)
                lbl.config(
                    text=f"{len(online)} of {len(needed)} required online (offline: {miss_txt})",
                    fg=self.CLR_HOVER,
                    font=('Segoe UI', self.FONT_SIZE_BASE - 2, 'bold'))
        except tk.TclError:
            pass

    def _desc_block(self, parent, caption):
        """One stepped micro-card (caption / title / body / meta) in Quick Select."""
        bg = self.CLR_TILE_OFF_BG
        border = self.CLR_TILE_OFF_BORDER
        card = tk.Frame(parent, bg=bg, highlightthickness=1,
                        highlightbackground=border, highlightcolor=border,
                        takefocus=0)
        card.pack(fill='x', anchor='w', pady=(0, 4))
        bar = tk.Frame(card, bg=border, width=3)
        bar.pack(side='left', fill='y')
        inner = tk.Frame(card, bg=bg)
        inner.pack(side='left', fill='both', expand=True, padx=(10, 12), pady=4)
        inner.columnconfigure(1, weight=1)

        cap_lbl = tk.Label(inner, text=caption, bg=bg, fg=self.CLR_TEXT_FAINT,
                           font=self.FONT_LABEL, width=11, anchor='nw')
        cap_lbl.grid(row=0, column=0, rowspan=3, sticky='nw', padx=(0, 8), pady=(2, 0))
        title = tk.Label(inner, text="—", bg=bg, fg=self.CLR_TEXT_FAINT,
                         font=self.FONT_INFO_BOLD, anchor='w', justify='left',
                         wraplength=680)
        title.grid(row=0, column=1, sticky='ew')
        body = tk.Label(inner, text="", bg=bg, fg=self.CLR_TEXT_DIM,
                        font=self.FONT_SMALL, anchor='w', justify='left',
                        wraplength=680)
        meta = tk.Label(inner, text="", bg=self.CLR_ACCENT_SOFT,
                        fg=self.CLR_META_FG,
                        font=('Segoe UI', self.FONT_SIZE_BASE - 3, 'bold'),
                        anchor='w', justify='left', padx=8, pady=3,
                        wraplength=660)
        return {'card': card, 'bar': bar, 'inner': inner, 'cap': cap_lbl,
                'title': title, 'body': body, 'body_packed': False,
                'meta': meta, 'meta_packed': False}

    def _rewrap_descriptions(self, event):
        wrap = max(260, event.width - 155)
        if getattr(self, '_desc_last_wrap', None) == wrap:
            return
        self._desc_last_wrap = wrap
        for block in self._desc_blocks.values():
            block['title'].config(wraplength=wrap)
            block['body'].config(wraplength=wrap)
            block['meta'].config(wraplength=max(240, wrap - 16))

    def _set_desc(self, level, title, text, meta=""):
        block = self._desc_blocks[level]
        filled = bool(title)
        if filled and level == 'protocol':
            bg = self.CLR_STEP_CARD_PROTO
            border = self.CLR_STEP_CARD_PROTO_BORDER
            bar_clr = self.CLR_ACCENT
            cap_fg = self.CLR_ACCENT
        elif filled:
            bg = self.CLR_STEP_CARD_FILLED
            border = self.CLR_BORDER
            bar_clr = '#9E8A78'
            cap_fg = self.CLR_TEXT_DIM
        else:
            bg = self.CLR_TILE_OFF_BG
            border = self.CLR_TILE_OFF_BORDER
            bar_clr = self.CLR_TILE_OFF_BORDER
            cap_fg = self.CLR_TEXT_FAINT

        block['card'].config(bg=bg, highlightbackground=border,
                             highlightcolor=border)
        block['bar'].config(bg=bar_clr)
        block['inner'].config(bg=bg)
        block['cap'].config(bg=bg, fg=cap_fg)
        block['title'].config(text=title or "—", bg=bg,
                              fg=self.CLR_TEXT if filled else self.CLR_TEXT_FAINT)
        body_text = text or ""
        block['body'].config(text=body_text, bg=bg)
        if body_text and not block['body_packed']:
            block['body'].grid(row=1, column=1, sticky='ew', pady=(2, 0))
            block['body_packed'] = True
        elif not body_text and block['body_packed']:
            block['body'].grid_remove()
            block['body_packed'] = False
        meta_text = meta or ""
        block['meta'].config(text=meta_text)
        if meta_text and not block['meta_packed']:
            block['meta'].grid(row=2, column=1, sticky='w', pady=(5, 0))
            block['meta_packed'] = True
        elif not meta_text and block['meta_packed']:
            block['meta'].grid_remove()
            block['meta_packed'] = False
        vp = getattr(self, '_desc_vp', None)
        if vp is not None:
            vp.yview_moveto(0.0)
            vp.sync()

    def _reset_descriptions(self):
        self._set_desc('category', None, None)
        self._set_desc('module', None, None)
        self._set_desc('protocol', None, None)
        self._needed_instruments = set()
        row = getattr(self, 'quick_strip', None)
        if row is not None and row.get('caption') is not None:
            self._set_strip_chips(row, [], render=not self._scanning)
            row['caption'].config(text="")
        strip = getattr(self, '_status_strip', None)
        if strip is not None:
            self._set_strip_chips(
                strip, self._chip_names_with_unknown(),
                render=not self._scanning)
            if self._scanning:
                self._paint_scan_progress(strip)
            self._sync_status_highlight_legend(strip)
            self._update_status_info_bar(strip)

    def _on_quick_category(self, _event=None, auto_pick=True):
        idx = self.cat_combo.current()
        if idx < 0:
            return
        cat = self._quick_categories()[idx]
        self.mod_combo.config(state='readonly',
                              values=[m['name'] for m in cat['modules']])
        self.mod_var.set('')
        self.proto_var.set('')
        self.proto_combo.config(state='disabled', values=[])
        self._reset_descriptions()
        self._set_desc('category', cat['category'], cat['desc'])
        self._set_quick_actions(False)
        self._update_needed_instruments(cat)
        # A category with a single module is not a choice, so make it for the
        # user rather than asking them to click through it. (Not when a
        # System Under Use change has just taken the user's module away:
        # that clears the module, it does not swap in another one.)
        if auto_pick and len(cat['modules']) == 1:
            self.mod_combo.current(0)
            self._on_quick_module()
        else:
            self._update_step_badges()

    def _on_quick_module(self, _event=None):
        cat_idx, mod_idx = self.cat_combo.current(), self.mod_combo.current()
        if cat_idx < 0 or mod_idx < 0:
            return
        cat = self._quick_categories()[cat_idx]
        module = cat['modules'][mod_idx]
        # A planned module with no script yet keeps the protocol box shut.
        self.proto_combo.config(
            state='readonly' if module['protocols'] else 'disabled',
            values=[p['label'] for p in module['protocols']])
        self.proto_var.set('')
        self._set_desc('module', module['name'], module['desc'])
        self._set_desc('protocol', None, None)
        self._set_quick_actions(False)
        self._update_needed_instruments(cat, module)
        self._update_step_badges()

    def _on_quick_protocol(self, _event=None):
        cat_idx, mod_idx = self.cat_combo.current(), self.mod_combo.current()
        proto_idx = self.proto_combo.current()
        if cat_idx < 0 or mod_idx < 0 or proto_idx < 0:
            return
        cat = self._quick_categories()[cat_idx]
        module = cat['modules'][mod_idx]
        proto = module['protocols'][proto_idx]
        self._selected_key = proto['key']
        tag = {'control': "  ·  T Control",
               'sensing': "  ·  T Sensing",
               'master': "  ·  Master Sequence"}.get(proto['family'], "")
        # The protocol's own description, then the fields its form will ask
        # for -- the same line the hover card and the search panel show, from
        # the same entry in pica/module_info.py, so a newcomer knows what to
        # have ready before pressing Launch.
        text = proto['desc']
        inputs = module_info(proto['key'])['inputs']
        meta = f"You enter: {inputs}." if inputs else ""
        self._set_desc('protocol', proto['label'] + tag, text, meta=meta)
        self._update_needed_instruments(cat, module, proto)
        self._set_quick_actions(True)
        self._update_step_badges()

    def _update_needed_instruments(self, cat, module=None, proto=None):
        """Record which instruments the current selection needs.

        The set narrows one step at a time: a category counts everything its
        modules' protocols can use, a module counts what its protocols use,
        and a protocol counts only what that script talks to. Nothing is ever empty mid-choice, so
        the row never blinks out between clicks.

        The row under the Quick Select descriptions shows the set with each
        instrument's light; the Instrument Status window marks the same names.

        FUTURE (pressure): a pressure gauge is picked up here like any other
        instrument -- name it in the module's 'instruments' list and nothing
        else has to change.
        """
        # cat and module come from the catalogue as filtered for the System
        # Under Use and Temperature Controller, so a thermometer no protocol
        # on offer reads never shows up as needed.
        self._needed_instruments = _quick_instruments(
            cat, module, proto, getattr(self, '_controller', ''))
        # Keep the reference-table order so chips do not jump around as the
        # selection narrows.
        names = [n for n in self._all_chip_names()
                 if n in self._needed_instruments]
        self._set_strip_chips(self.quick_strip, names,
                              render=not self._scanning)
        if self._scanning:
            self._paint_scan_progress(self.quick_strip)
        self.quick_strip['caption'].config(
            text="INSTRUMENTS FOR THIS PROTOCOL" if names else "")
        # Repaint the marks if the status window happens to be open behind us.
        strip = getattr(self, '_status_strip', None)
        if strip is not None:
            self._set_strip_chips(
                strip, self._chip_names_with_unknown(),
                render=not self._scanning)
            if self._scanning:
                self._paint_scan_progress(strip)
            self._sync_status_highlight_legend(strip)
            self._update_status_info_bar(strip)
        self._update_launch_readiness()

    def _set_quick_actions(self, enabled):
        state = 'normal' if enabled else 'disabled'
        for b in (self.launch_btn, self.folder_btn):
            b.config(state=state)
        if not enabled:
            self._selected_key = None
        self._update_launch_readiness()

    def _launch_selected(self):
        """Launch the chosen protocol and repaint the status panels.

        No window is opened here. The Instrument Status window comes up once,
        when the launcher starts; putting it in front of the user again on
        every single measurement launch only buried the module they had just
        asked for.

        The bottom panel of every open window is repainted -- NOT rescanned. A
        module that has just been launched is opening its own connections
        right now, and the launcher going back on the bus to confirm what it
        already knows is exactly the interference the status design exists to
        avoid. Reload is there for a deliberate rescan.
        """
        if not self._selected_key:
            return
        self.launch_script(self._selected_key)
        self._refresh_strips()

    def _folder_selected(self):
        if self._selected_key:
            self.open_script_folder(self._selected_key)

    # ----------------------------------------------- Instrument Status window
    # The chips, the dot key and the raw VISA/GPIB scan in one place, opened
    # from the button on the Quick Select strip. This is the VISA scanner the
    # launcher itself runs: the same read-only pass that lights the dots also
    # fills the table, so opening this window costs the bus nothing. The
    # standalone SCPI scanner is unchanged and one button away.
    def open_instrument_status(self):
        """Open the Instrument Status window, or raise the one already open."""
        if self._status_win is not None and self._status_win.winfo_exists():
            self._status_win.deiconify()
            self._status_win.lift()
            self._status_win.focus_force()
            return

        win = Toplevel(self.root)
        win.withdraw()        # built hidden, shown complete at the end
        win.title("PICA — Instrument Status")
        win.configure(bg=self.CLR_APP)
        # Wider than tall: five uniform chip columns and the widest resource
        # strings in the scan table both need horizontal room, with enough
        # vertical height so the scan table and footer are always visible.
        win.geometry("1040x640")
        win.minsize(940, 520)
        win.protocol("WM_DELETE_WINDOW", self._close_instrument_status)
        self._status_win = win

        strip = {'chips': {}, 'chip_cards': {}, 'names': [], 'cols': 5,
                 'card_chips': True, '_flash_after': None}

        # --- Header + S3 Live Status Pill + Action Hierarchy ---------------
        head = tk.Frame(win, bg=self.CLR_APP)
        head.pack(fill='x', padx=16, pady=(12, 8))
        tk.Label(head, text="Instrument Status", bg=self.CLR_APP,
                 fg=self.CLR_TEXT, font=self.FONT_TITLE).pack(side='left')

        strip['reload_btn'] = ttk.Button(head, text="⟳ Rescan VISA",
                                         style='Primary.TButton',
                                         command=self.start_scan)
        strip['reload_btn'].pack(side='right')
        self._add_tooltip(
            strip['reload_btn'],
            "Run one read-only VISA / GPIB *IDN? scan across connected instruments")
        ttk.Button(head, text="Full VISA / GPIB Scanner",
                   style='Action.TButton',
                   command=self._launch_gpib_scanner).pack(side='right', padx=(0, 6))
        ttk.Button(head, text="Address Book", style='Action.TButton',
                   command=self._open_address_book).pack(side='right', padx=(0, 6))

        pill = tk.Frame(head, bg=self.CLR_TILE_OFF_BG, highlightthickness=1,
                        highlightbackground=self.CLR_BORDER_CRISP,
                        highlightcolor=self.CLR_BORDER_CRISP, takefocus=0)
        pill.pack(side='right', padx=(0, 8))
        pill_dot = tk.Label(pill, text="●", bg=self.CLR_TILE_OFF_BG,
                            fg=self.CLR_TEXT_FAINT, font=self.FONT_SMALL)
        pill_dot.pack(side='left', padx=(8, 4), pady=4)
        pill_lbl = tk.Label(pill, text="Ready", bg=self.CLR_TILE_OFF_BG,
                            fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL)
        pill_lbl.pack(side='left', padx=(0, 10), pady=4)
        strip['status_pill'] = pill
        strip['status_pill_dot'] = pill_dot
        strip['status_pill_lbl'] = pill_lbl

        # --- Actionable live bench info strip (replaces static boilerplate) --
        # Pack info_meta on the right FIRST so it never gets clipped by long
        # status or VISA error text, and wrap info_main to the remaining width.
        info_card = tk.Frame(win, bg=self.CLR_PANEL, highlightthickness=1,
                             highlightbackground=self.CLR_BORDER_CRISP,
                             highlightcolor=self.CLR_BORDER_CRISP, takefocus=0)
        info_card.pack(fill='x', padx=16, pady=(0, 9))
        info_bar = tk.Frame(info_card, bg=self.CLR_OK, width=3)
        info_bar.pack(side='left', fill='y')
        info_in = tk.Frame(info_card, bg=self.CLR_PANEL)
        info_in.pack(side='left', fill='x', expand=True, padx=10, pady=5)
        strip['info_bar'] = info_bar
        strip['info_meta'] = tk.Label(
            info_in, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
            font=self.FONT_STRIP, anchor='e')
        strip['info_meta'].pack(side='right', padx=(12, 0))
        strip['info_main'] = tk.Label(
            info_in, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT,
            font=self.FONT_STRIP, anchor='w', justify='left')
        strip['info_main'].pack(side='left', fill='x', expand=True)

        def _sync_info_wrap(event, main_lbl=strip['info_main'],
                            meta_lbl=strip['info_meta']):
            try:
                avail = max(220, event.width - meta_lbl.winfo_reqwidth() - 24)
                main_lbl.config(wraplength=avail)
            except tk.TclError:
                pass
        info_in.bind('<Configure>', _sync_info_wrap, add='+')

        # --- Known instruments card (uniform framed mini-tiles) ------------
        panel = tk.Frame(win, bg=self.CLR_PANEL, highlightthickness=1,
                         highlightbackground=self.CLR_BORDER_CRISP,
                         highlightcolor=self.CLR_BORDER_CRISP, takefocus=0)
        panel.pack(fill='x', padx=16)
        pad = tk.Frame(panel, bg=self.CLR_PANEL)
        pad.pack(fill='x', padx=12, pady=9)

        cap = tk.Frame(pad, bg=self.CLR_PANEL)
        cap.pack(fill='x')
        tk.Label(cap, text="KNOWN INSTRUMENTS", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL).pack(side='left')

        strip['link_sub'] = ttk.Label(cap, text="press Rescan VISA",
                                      style='StripDim.TLabel')
        strip['link_sub'].pack(side='right')
        strip['link_value'] = ttk.Label(cap, text="—", style='StripStat.TLabel',
                                        width=3, anchor='e')
        strip['link_value'].pack(side='right', padx=(8, 4))

        badge = tk.Frame(cap, bg=self.CLR_TILE_OFF_BG, highlightthickness=1,
                         highlightbackground=self.CLR_TILE_OFF_BORDER,
                         highlightcolor=self.CLR_TILE_OFF_BORDER, takefocus=0)
        badge.pack(side='right', padx=(0, 6))
        badge_dot = tk.Label(badge, text="●", bg=self.CLR_TILE_OFF_BG,
                             fg=self.CLR_TEXT_FAINT, font=self.FONT_STRIP)
        badge_dot.pack(side='left', padx=(6, 3), pady=1)
        badge_lbl = tk.Label(badge, text="not scanned", bg=self.CLR_TILE_OFF_BG,
                             fg=self.CLR_TEXT_DIM, font=self.FONT_STRIP_BOLD)
        badge_lbl.pack(side='left', padx=(0, 7), pady=1)
        strip['status_badge'] = badge
        strip['status_badge_dot'] = badge_dot
        strip['status_badge_lbl'] = badge_lbl

        tk.Frame(pad, bg=self.CLR_RULE, height=1).pack(fill='x', pady=(5, 6))

        strip['chips_frame'] = tk.Frame(pad, bg=self.CLR_PANEL)
        strip['chips_frame'].pack(fill='x', pady=(0, 6))

        tk.Frame(pad, bg=self.CLR_RULE, height=1).pack(fill='x', pady=(0, 5))

        keys = tk.Frame(pad, bg=self.CLR_PANEL)
        keys.pack(fill='x')
        self._build_dot_key(keys, inline=True).pack(side='left')
        tint = tk.Frame(keys, bg=self.CLR_PANEL)
        tk.Frame(tint, bg=self.CLR_ACCENT, width=3, height=12).pack(
            side='left', padx=(0, 5))
        tk.Label(tint, text="needed by your Quick Select choice",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_STRIP_BOLD).pack(side='left')
        strip['highlight_legend'] = tint
        tk.Label(keys, text="Click an online instrument to jump to its VISA row",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_STRIP).pack(side='right')
        self._sync_status_highlight_legend(strip)

        # --- Framed Footer Summary Bar (packed bottom FIRST so never clipped)
        foot_card = tk.Frame(win, bg=self.CLR_PANEL, highlightthickness=1,
                             highlightbackground=self.CLR_BORDER_CRISP,
                             highlightcolor=self.CLR_BORDER_CRISP, takefocus=0)
        foot_card.pack(side='bottom', fill='x', padx=16, pady=(0, 12))
        foot_in = tk.Frame(foot_card, bg=self.CLR_PANEL)
        foot_in.pack(fill='x', padx=10, pady=5)
        tk.Label(foot_in, text="Address Book: GPIB map · Full Scanner: manual SCPI",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_STRIP).pack(side='right', padx=(12, 0))
        strip['raw_note'] = tk.Label(
            foot_in, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT,
            font=self.FONT_STRIP, anchor='w', justify='left')
        strip['raw_note'].pack(side='left', fill='x', expand=True)

        # --- S3 Integrated VISA / GPIB Scan Card ---------------------------
        table_wrap = tk.Frame(win, bg=self.CLR_PANEL, highlightthickness=1,
                              highlightbackground=self.CLR_BORDER_CRISP,
                              highlightcolor=self.CLR_BORDER_CRISP, takefocus=0)
        table_wrap.pack(fill='both', expand=True, padx=16, pady=(10, 8))
        table_wrap.rowconfigure(2, weight=1)
        table_wrap.columnconfigure(0, weight=1)

        scan_bar = tk.Frame(table_wrap, bg=self.CLR_PANEL)
        scan_bar.grid(row=0, column=0, columnspan=2, sticky='ew',
                      padx=10, pady=5)
        tk.Label(scan_bar, text="VISA / GPIB SCAN", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL).pack(side='left')

        copy_btn = ttk.Button(
            scan_bar, text="Copy Table", style='Action.TButton',
            command=lambda s=strip: self._copy_status_table(s))
        copy_btn.pack(side='right', padx=(10, 0))
        strip['copy_btn'] = copy_btn
        self._build_secondary_toggle(scan_bar, bg=self.CLR_PANEL).pack(side='right')

        tk.Frame(table_wrap, bg=self.CLR_BORDER, height=1).grid(
            row=1, column=0, columnspan=2, sticky='ew')

        raw_txt = tk.Text(
            table_wrap, state='disabled', bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            font=self.FONT_MONO, wrap='none', bd=0, relief='flat', height=6,
            padx=8, pady=4)
        raw_txt.tag_configure('hdr', background=self.CLR_PANEL,
                              foreground='#4A4038',
                              font=('Consolas', 11, 'bold'))
        raw_txt.tag_configure('rule', foreground=self.CLR_BORDER)
        raw_txt.tag_configure('ok', background=self.CLR_TILE_ON_BG,
                              foreground=self.CLR_TILE_ON_FG,
                              font=('Consolas', 11, 'bold'))
        raw_txt.tag_configure('new', background=self.CLR_SCAN_NEW_BG,
                              foreground=self.CLR_SCAN_NEW_FG,
                              font=('Consolas', 11, 'bold'))
        raw_txt.tag_configure('noreply', background=self.CLR_PANEL2,
                              foreground=self.CLR_TEXT_DIM)
        raw_txt.tag_configure('skip', background=self.CLR_SCAN_SKIP_BG,
                              foreground=self.CLR_TEXT_DIM)
        raw_txt.tag_configure('err', background=self.CLR_ERR_BG,
                              foreground=self.CLR_ERR_FG,
                              font=('Consolas', 11, 'bold'))
        raw_txt.tag_configure('flash', background=self.CLR_ACCENT_SOFT,
                              foreground=self.CLR_TEXT,
                              font=('Consolas', 11, 'bold'))
        raw_txt.grid(row=2, column=0, sticky='nsew')
        strip['raw'] = raw_txt

        vbar = ttk.Scrollbar(table_wrap, orient='vertical',
                             command=raw_txt.yview)
        vbar.grid(row=2, column=1, sticky='ns')
        hbar = ttk.Scrollbar(table_wrap, orient='horizontal',
                             command=raw_txt.xview)
        hbar.grid(row=3, column=0, sticky='ew')
        raw_txt.config(yscrollcommand=vbar.set, xscrollcommand=hbar.set)

        strip['auto_names'] = True
        strip['mark_needed'] = True
        self._strips.append(strip)
        self._status_strip = strip
        self._set_strip_chips(strip, self._chip_names_with_unknown(),
                              render=not self._scanning)
        self._update_status_info_bar(strip)
        self._mark_strip_scanning(strip)
        win.update_idletasks()
        win.deiconify()
        self.log("Instrument Status window opened.")

    def _sync_status_highlight_legend(self, strip):
        """Show or hide the Quick Select highlight legend item dynamically."""
        tint = strip.get('highlight_legend')
        if tint is None or not self._alive(tint):
            return
        try:
            if getattr(self, '_needed_instruments', None):
                if not tint.winfo_manager():
                    tint.pack(side='left', padx=(16, 0))
            else:
                if tint.winfo_manager():
                    tint.pack_forget()
        except tk.TclError:
            pass

    def _set_status_header_pill(self, strip, text, *, bg=None, fg=None,
                                dot=None, border=None):
        """Update the S3 header status pill on Instrument Status (if present)."""
        pill = strip.get('status_pill')
        dot_w = strip.get('status_pill_dot')
        lbl_w = strip.get('status_pill_lbl')
        if pill is None or dot_w is None or lbl_w is None:
            return
        bg = bg or self.CLR_TILE_OFF_BG
        fg = fg or self.CLR_TEXT_DIM
        dot = dot or self.CLR_TEXT_FAINT
        border = border or self.CLR_BORDER_CRISP
        try:
            pill.config(bg=bg, highlightbackground=border, highlightcolor=border)
            dot_w.config(bg=bg, fg=dot)
            lbl_w.config(bg=bg, fg=fg, text=text)
        except tk.TclError:
            pass

    def _update_status_info_bar(self, strip):
        """Populate Instrument Status's live actionable bench info strip."""
        main_lbl = strip.get('info_main')
        meta_lbl = strip.get('info_meta')
        bar = strip.get('info_bar')
        if main_lbl is None or meta_lbl is None:
            return
        try:
            rig = _SYSTEM_BY_ID.get(
                getattr(self, '_system_id', 'ccr'), _SYSTEM_BY_ID['ccr'])
            sys_short = {
                'ccr': 'CCR', 'mfp': 'MFP / PPMS',
                'ln2': 'LN2 Probe', 'all': 'All Systems',
            }.get(rig['id'], rig['label'])
            ctrl_txt = _controller_trigger_label(
                getattr(self, '_controller', ''))
            sys_prefix = f"System: {sys_short} ({ctrl_txt})"

            protected = sorted(
                set(SKIP_GPIB_ADDRESSES)
                | set(getattr(self, '_session_protected', ()) or ()))
            prot_txt = (f"Protected GPIB: {', '.join(str(a) for a in protected)}"
                        if protected else "Protected GPIB: none")
            meta_lbl.config(text=f"{prot_txt}  ·  ASRL skipped")

            r = getattr(self, '_last_scan', None)
            needed = [n for n in self._all_chip_names()
                      if n in getattr(self, '_needed_instruments', ())]
            bar_clr = self.CLR_OK
            fg_clr = self.CLR_TEXT

            if getattr(self, '_scanning', False):
                msg = f"{sys_prefix}  ·  Probing GPIB / USB / TCPIP bus — instruments light up as they answer"
                bar_clr = self.CLR_ACCENT
            elif r is None:
                msg = f"{sys_prefix}  ·  Press Rescan VISA to scan connected instruments"
                bar_clr = self.CLR_BORDER_CRISP
            elif not r.get('available') or r.get('error'):
                msg = (f"{sys_prefix}  ·  {r.get('error') or 'PyVISA not installed'} — "
                       f"check NI-VISA / PyVISA in Tools > Diagnostic Tools")
                bar_clr = self.CLR_ERR_FG
                fg_clr = self.CLR_ERR_FG
            elif not (r.get('resources') or []):
                msg = (f"{sys_prefix}  ·  No VISA resources found — "
                       f"check GPIB/USB cable, adapter, or NI-VISA driver")
                bar_clr = self.CLR_ACCENT
                fg_clr = self.CLR_HOVER
            elif getattr(self, '_selected_key', None) and needed:
                detected = r.get('detected') or {}
                missing = [n for n in needed if not detected.get(n)]
                if not missing:
                    noun = "instrument" if len(needed) == 1 else "instruments"
                    msg = f"{sys_prefix}  ·  All {len(needed)} Quick Select {noun} online and ready"
                    bar_clr = self.CLR_OK
                    fg_clr = self.CLR_TILE_ON_FG
                else:
                    miss_list = ", ".join(missing[:3])
                    if len(missing) > 3:
                        miss_list += f" +{len(missing) - 3}"
                    msg = (f"{sys_prefix}  ·  Offline for Quick Select: {miss_list} "
                           f"— switch on & press Rescan VISA")
                    bar_clr = self.CLR_ACCENT
                    fg_clr = self.CLR_HOVER
            else:
                idns = r.get('idns') or {}
                silent = sum(1 for v in idns.values() if not v)
                if not idns:
                    msg = (f"{sys_prefix}  ·  No GPIB/USB/TCPIP resources probed "
                           f"(all listed entries were skipped)")
                    bar_clr = self.CLR_BORDER_CRISP
                elif silent:
                    noun = "address" if silent == 1 else "addresses"
                    msg = (f"{sys_prefix}  ·  {silent} {noun} gave no reply — "
                           f"check power, GPIB cable, or close open modules, then Rescan VISA")
                    bar_clr = self.CLR_ACCENT
                else:
                    msg = (f"{sys_prefix}  ·  All probed addresses responded — "
                           f"power-cycled an instrument? Press Rescan VISA to refresh")
                    bar_clr = self.CLR_OK

            main_lbl.config(text=msg, fg=fg_clr)
            if bar is not None:
                bar.config(bg=bar_clr)
        except tk.TclError:
            pass

    def _jump_to_status_chip(self, strip, name):
        """Scroll and briefly highlight a clicked instrument's row in the scan table."""
        widget = strip.get('raw')
        r = getattr(self, '_last_scan', None)
        if widget is None or r is None:
            return
        res = (r.get('detected') or {}).get(name) or (r.get('unknown') or {}).get(name)
        if not res:
            return
        try:
            prev_after = strip.get('_flash_after')
            if prev_after is not None:
                strip['_flash_after'] = None
                try:
                    self.root.after_cancel(prev_after)
                except (tk.TclError, ValueError):
                    pass
            widget.tag_remove('flash', '1.0', 'end')
            idx = widget.search(res, '1.0', stopindex='end')
            if not idx:
                return
            line_no = idx.split('.')[0]
            widget.tag_add('flash', f"{line_no}.0", f"{line_no}.end+1c")
            widget.see(f"{line_no}.0")

            def _clear_flash(w=widget, s=strip):
                s['_flash_after'] = None
                if self._alive(w):
                    try:
                        w.tag_remove('flash', '1.0', 'end')
                    except tk.TclError:
                        pass

            strip['_flash_after'] = self.root.after(1400, _clear_flash)
        except tk.TclError:
            pass

    def _copy_status_table(self, strip):
        """Copy the raw VISA / GPIB scan table to the clipboard."""
        widget = strip.get('raw')
        if widget is None:
            return
        try:
            text = widget.get('1.0', 'end-1c')
            if not text.strip():
                return
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            btn = strip.get('copy_btn')
            if btn is not None and self._alive(btn):
                btn.config(text="Copied")
                self.root.after(
                    1200, lambda b=btn: self._alive(b) and b.config(text="Copy Table"))
        except tk.TclError:
            pass

    @staticmethod
    def _scan_line_tag(line):
        """Classify one scan_row() line into a tk.Text tag name."""
        if not line or not line.strip():
            return None
        if line.startswith("RESOURCE"):
            return 'hdr'
        if line.startswith("---"):
            return 'rule'
        if "(new)" in line:
            return 'new'
        if "no reply" in line:
            return 'noreply'
        if ("not probed" in line or "protected" in line
                or "serial port" in line or "pressure gauge" in line):
            return 'skip'
        return 'ok'

    def _insert_scan_line(self, widget, line, tag=None):
        """Insert one scan_row line into `widget` with its colour tag."""
        t = tag if tag is not None else self._scan_line_tag(line)
        if t:
            widget.insert('end', line, (t,))
        else:
            widget.insert('end', line)

    def _close_instrument_status(self):
        strip = getattr(self, '_status_strip', None)
        if strip is not None:
            prev_after = strip.get('_flash_after')
            if prev_after is not None:
                strip['_flash_after'] = None
                try:
                    self.root.after_cancel(prev_after)
                except (tk.TclError, ValueError):
                    pass
        if strip in self._strips:
            self._strips.remove(strip)
        self._status_strip = None
        if self._status_win is not None:
            self._status_win.destroy()
        self._status_win = None

    def _schedule_raw(self, strip):
        """Redraw the raw scan table from the finished scan, straight away.

        It used to wait half a second after the lights, but the rows now
        stream in while the scan runs, so there is nothing left to wait for.
        """
        self._render_raw(strip)

    def _render_raw(self, strip):
        """Render the resource-by-resource listing of the last scan.

        Everything shown here was collected by the scan that lit the dots. No
        address is opened a second time to build this table.
        """
        widget = strip.get('raw')
        r = self._last_scan
        if widget is None or r is None:
            return
        try:
            widget.config(state='normal')
            widget.delete('1.0', 'end')
            if not r['available'] or r['error']:
                self._insert_scan_line(
                    widget, (r['error'] or "PyVISA not installed") + "\n", tag='err')
            else:
                by_resource = {res: name for name, res in r['detected'].items() if res}
                by_resource.update({res: f"{name} (new)"
                                    for name, res in (r.get('unknown') or {}).items()})
                skipped = set(r.get('skipped') or ())
                self._insert_scan_line(
                    widget, scan_row('RESOURCE', 'IDENTIFIED AS', 'REPLY'), tag='hdr')
                self._insert_scan_line(widget, "-" * 108 + "\n", tag='rule')
                for res in r['resources']:
                    if res in skipped:
                        name = "—"
                        reply = r.get('skip_reason', {}).get(res, "not probed")
                        tag = 'skip'
                    else:
                        name = by_resource.get(res, "—")
                        reply = r.get('idns', {}).get(res) or "no reply"
                        if reply == "no reply":
                            tag = 'noreply'
                        elif "(new)" in name:
                            tag = 'new'
                        else:
                            tag = 'ok'
                    self._insert_scan_line(widget, scan_row(res, name, reply), tag=tag)
                if not r['resources']:
                    self._insert_scan_line(
                        widget, "No VISA resources found.\n", tag='noreply')
            widget.config(state='disabled')
            widget.yview_moveto(0)      # the live rows left it scrolled down
            n_skipped = len(r.get('skipped') or ())
            n_secondary = r.get('secondary_skipped') or 0
            hidden = (f", {n_secondary} secondary hidden"
                      if n_secondary else "")
            strip['raw_note'].config(
                text=f"{len(r['resources'])} VISA resource(s), {n_skipped} not probed"
                     f"{hidden} · scan {r['timestamp']}{self._scan_timing_tail(r)}")
        except tk.TclError:
            pass

    # ------------------------------------------------- Advanced Options window
    # This was the "Browse All Modules" tab. It is now a window of its own,
    # opened from Tools / View or with Ctrl+Shift+A, and it is unfiltered on
    # purpose: the full card grid with every module and its range exactly as
    # before. Quick Select is the guided route for a new user;
    # this is the one for someone who already knows the module name.
    def open_advanced(self):
        _OverlayPopup.close_active(restore_focus=False)
        if self._adv_win is not None and self._adv_win.winfo_exists():
            self._adv_win.deiconify()
            self._adv_win.lift()
            self._adv_win.focus_force()
            return

        win = Toplevel(self.root)
        # Built hidden and shown once, complete. Shown first, it was filled in
        # on screen card by card, then laid out a second time when the
        # maximise arrived -- the slow, flickering open this replaces.
        win.withdraw()
        win.title(self.ADV_TITLE + (
            f"  ·  {len(self._staged_keys)} staged override(s)"
            if self._staged_keys else ""))
        win.bind('<FocusIn>', self._show_staged_overrides, add='+')
        win.configure(bg=self.CLR_APP)
        win.geometry(self.ADV_RESTORE_GEOMETRY)
        win.protocol("WM_DELETE_WINDOW", self._close_advanced)
        self._adv_win = win
        # The same File / Tools / View / Help bar as the main window, so the
        # expert window is a complete launcher on its own.
        self._build_menubar(win)

        # Compact single-row top bar: brand on left, Filter + Rig + Filters +
        # View toggle in the middle, and the four toolbar icons on the right.
        topbar = tk.Frame(win, bg=self.CLR_APP)
        topbar.pack(fill='x', padx=12, pady=(8, 6))

        brand = tk.Frame(topbar, bg=self.CLR_APP)
        brand.pack(side='left')
        self._adv_logo_image = self._logo_photo(self.ADV_LOGO_SIZE)
        if self._adv_logo_image is not None:
            badge_d = self.ADV_LOGO_SIZE + 4
            self._adv_logo_ring = self._circle_backdrop_photo(
                badge_d, self.CLR_APP, fill_hex='#FFFFFF',
                border_hex='#9E8A78', border_px=1.0)
            logo_badge = tk.Canvas(
                brand, width=badge_d, height=badge_d, bg=self.CLR_APP,
                highlightthickness=0, bd=0)
            logo_badge.create_image(badge_d / 2, badge_d / 2,
                                    image=self._adv_logo_ring)
            logo_badge.create_image(badge_d / 2, badge_d / 2,
                                    image=self._adv_logo_image)
            logo_badge.pack(side='left', padx=(0, 8))
            self._add_tooltip(
                logo_badge,
                "UGC-DAE Consortium for Scientific Research, Mumbai Centre\n"
                "PICA — Python Instrument Control & Automation")
        title_lbl = tk.Label(brand, text="PICA · ", bg=self.CLR_APP,
                             fg=self.CLR_TEXT, font=self.FONT_ADV_BRAND)
        title_lbl.pack(side='left')
        adv_lbl = tk.Label(brand, text="Advanced", bg=self.CLR_APP,
                           fg=self.CLR_HOVER, font=self.FONT_ADV_BRAND)
        adv_lbl.pack(side='left')
        self._add_tooltip(
            adv_lbl,
            "Every module PICA ships. Click a category on the left, or All modules\n"
            "for the full overview. Rest the pointer on any ▶ button for inputs.")

        # The same toolbar icon buttons the main window carries in its top-right
        # corner, in the same order with the same tooltips.
        adv_tools = tk.Frame(topbar, bg=self.CLR_APP)
        adv_tools.pack(side='right', padx=(10, 0))
        adv_relaunch = ttk.Button(
            adv_tools, text=self._icon('relaunch'), width=3,
            style='Icon.TButton',
            command=lambda: self.relaunch_pica(advanced=True))
        adv_relaunch.pack(side='right', padx=(2, 0))
        self._add_tooltip(adv_relaunch, "Restart PICA Launcher (Advanced Options)")
        adv_plotter = ttk.Button(adv_tools, text=self._icon('plotter'), width=3,
                                 style='Icon.TButton',
                                 command=self._launch_plotter_utility)
        adv_plotter.pack(side='right', padx=(2, 0))
        self._add_tooltip(adv_plotter, "Plotter Utility")
        adv_scanner = ttk.Button(adv_tools, text=self._icon('scanner'), width=3,
                                 style='Icon.TButton',
                                 command=self._launch_gpib_scanner)
        adv_scanner.pack(side='right', padx=(0, 2))
        self._add_tooltip(adv_scanner, "VISA/GPIB Scanner")
        adv_visa = ttk.Button(adv_tools, text=self._icon('visa_scanner'), width=3,
                              style='Icon.TButton',
                              command=self.open_instrument_status)
        adv_visa.pack(side='right', padx=(0, 2))
        self._add_tooltip(adv_visa, "Instrument Status (VISA / GPIB Live Status)")
        adv_home = ttk.Button(adv_tools, text=self._icon('home'), width=3,
                              style='Icon.TButton', command=self._focus_main)
        adv_home.pack(side='right', padx=(0, 6))
        self._add_tooltip(adv_home, "Home (Quick Select)")
        adv_cite = ttk.Button(adv_tools, text=self._icon('cite'), width=3,
                              style='Icon.TButton', command=self.show_cite)
        adv_cite.pack(side='right', padx=(0, 2))
        self._add_tooltip(adv_cite, "Cite PICA")

        tk.Frame(win, bg=self.CLR_BORDER, height=1).pack(fill='x', padx=12)

        # Compact single-line status strip along the bottom edge: T, P, latest
        # log ticker (clicks open Console), Instrument Status and Reload.
        self._adv_strip = self._build_status_strip(
            win, None, console_button=True, compact=True)
        # Width for the browser pane (used when switching to All cards).
        self._adv_topbar = topbar
        self._browse_width = self._advanced_grid_width(win)
        self._browse_cols = self._grid_columns(self._browse_width)
        self._build_browse(win)
        self._show_advanced(win)
        self.log("Advanced Options opened.")
        # Open the live Instrument Status panel with Advanced Options (instead
        # of spawning the legacy v2.1 GPIB/VISA Scanner process, which stays
        # available on the toolbar and in Tools). Delayed slightly so Advanced
        # Options lands on screen first.
        self.root.after(1500, self._auto_launch_gpib_scanner)

    # Restore size of Advanced Options; it opens maximised where the platform
    # can maximise a window (Windows, macOS).
    ADV_RESTORE_GEOMETRY = "1400x900"

    def _advanced_grid_width(self, win):
        """The card grid's width once Advanced Options is on screen."""
        try:
            width = int(self.ADV_RESTORE_GEOMETRY.split("x")[0])
            if sys.platform in ("win32", "darwin"):
                width = win.winfo_screenwidth()
        except (tk.TclError, ValueError):
            width = 1400
        # Less the canvas padding and the scrollbar beside it.
        # Less the sidebar, the canvas padding and the scrollbar beside it.
        return max(self.CARD_MIN_WIDTH, width - 60 - self.ADV_SIDEBAR_WIDTH)

    def _grid_columns(self, width):
        return max(1, min(self.MAX_CARD_COLS, width // self.CARD_MIN_WIDTH))

    def _show_advanced(self, win):
        """Put the finished Advanced Options window on screen, maximised.

        It opens maximised, like the main launcher. This is the window whose
        whole job is fitting as many module cards on screen at once as it
        can, and a fixed 1400x900 frame on a 1080p screen threw away a third
        of the height it could have used -- the restore geometry is only what
        it returns to. Maximising also maps the window on Windows; where it
        is not supported (X11) the window is simply shown.
        """
        # Flush geometry while still withdrawn so Windows maps the whole
        # widget tree in one atomic step instead of painting 600+ HWNDs live.
        try:
            win.update_idletasks()
        except tk.TclError:
            pass
        try:
            win.state('zoomed')
        except tk.TclError:
            pass
        try:
            win.deiconify()
            win.lift()
            win.focus_force()
        except tk.TclError:
            pass

    def _close_advanced(self):
        """Tear down the Advanced window and un-register its status strip.

        The window is destroyed whatever happens in the clean-up before it:
        a failure there once left the window half torn down -- header, strip
        and a column of cards gone -- with no way left to close it.
        """
        win = self._adv_win
        self._adv_win = None
        try:
            strip = getattr(self, '_adv_strip', None)
            if strip in self._strips:
                self._strips.remove(strip)
            self._adv_strip = None
            # A hover card or a search panel belonging to this window goes
            # with it, and so does its search panel's record.
            self._cancel_hover()
            self._hide_hover()
            _OverlayPopup.close_active(restore_focus=False)
            if win is not None and self._search_window is win:
                self._close_search()
            if win is not None:
                self._search_panels.pop(str(win), None)
            # The card grid lives in this window; drop the reference so a
            # stray refresh cannot reach into a destroyed widget tree.
            self.browse_frame = None
            self._adv_view_built = None
            self._adv_col_frames = []
            self._adv_wide_col = None
            self._adv_items_by_key = {}
            self._adv_best_item = None
            for attr in ('_adv_filter_after', '_adv_reflow_after', '_adv_wheel_after'):
                pending = getattr(self, attr, None)
                setattr(self, attr, None)
                if pending is not None:
                    try:
                        self.root.after_cancel(pending)
                    except (tk.TclError, ValueError):
                        pass
            ws = getattr(self, '_adv_wheel_state', None)
            if isinstance(ws, dict):
                ws['steps'] = 0
                ws['after'] = None
        except Exception as e:      # noqa: BLE001 - closing must not fail
            self.log(f"WARNING: Advanced Options clean-up: {e}")
        finally:
            if win is not None:
                self._destroy_window(win)
            # Started as Advanced Options alone and the main window was
            # never brought up: this window was the launcher, so quit.
            if self._advanced_start and self._main_hidden():
                self.root.destroy()

    def _destroy_window(self, win):
        """Destroy a Toplevel; fall back to Tcl if the Python walk raises."""
        try:
            win.destroy()
        except Exception as e:      # noqa: BLE001
            self.log(f"WARNING: window destroy raised ({e}); forcing it.")
            try:
                self.root.tk.call('destroy', str(win))
            except tk.TclError:
                pass

    # ------------------------------------------------- continuous logging
    # Long press (or right-click) on any Reload button opens this. A short
    # click is still a one-shot bus scan, exactly as before.
    RELOAD_LONG_PRESS_MS = 600

    @staticmethod
    def _fmt_interval(seconds):
        """60 -> '1 min', 90 -> '90 s', 2.5 -> '2.5 s'."""
        if seconds >= 60 and seconds % 60 == 0:
            return f"{seconds / 60:g} min"
        return f"{seconds:g} s"

    def _reload_text(self):
        lg = getattr(self, '_tplog', None)
        if lg:
            return f"⟳ Rescan VISA · logging every {self._fmt_interval(lg['interval_s'])}"
        return "⟳ Rescan VISA"

    def _paint_reload_buttons(self):
        if self._scanning:
            return          # "Scanning…" stays until the scan lands
        for strip in self._strips:
            btn = strip.get('reload_btn')
            if btn is not None:
                try:
                    btn.config(text=self._reload_text())
                except tk.TclError:
                    pass

    def _on_reload_press(self, event=None):
        # Every press starts clean, so a long press whose release landed on
        # the new window cannot swallow the next ordinary click.
        self._reload_long_fired = False
        self._cancel_reload_press()
        self._reload_press_after = self.root.after(
            self.RELOAD_LONG_PRESS_MS, self._on_reload_long_press)

    def _cancel_reload_press(self):
        if self._reload_press_after is not None:
            try:
                self.root.after_cancel(self._reload_press_after)
            except tk.TclError:
                pass
            self._reload_press_after = None

    def _on_reload_long_press(self):
        self._reload_press_after = None
        self._reload_long_fired = True
        self.open_continuous_logging()

    def _on_reload_release(self, event=None):
        # Runs before the button's own release handling (widget bindings
        # come ahead of the class binding), so a short press is cancelled
        # here and _on_reload_click still sees the right flag.
        self._cancel_reload_press()

    def _on_reload_click(self):
        if self._reload_long_fired:
            self._reload_long_fired = False
            return
        self.start_scan()

    def _default_tplog_path(self):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return os.path.join(self._last_data_dir, f"PICA_TP_log_{stamp}.csv")

    def open_continuous_logging(self):
        """The continuous temperature / pressure logging window.

        Sentence-style: "Read every [60] [seconds]", a file, Start / Stop.
        Closing the window does NOT stop logging -- an overnight log must
        survive somebody tidying the screen; long-press Reload to come back.
        """
        if self._tplog_win is not None:
            try:
                self._tplog_win.deiconify()
                self._tplog_win.lift()
                self._tplog_win.focus_force()
                return
            except tk.TclError:
                self._tplog_win = None

        win = tk.Toplevel(self.root)
        self._tplog_win = win
        win.title("PICA — Continuous Logging")
        win.configure(bg=self.CLR_APP)
        win.transient(self._dialog_master())
        win.resizable(False, False)

        def _close():
            self._tplog_win = None
            self._tplog_ui = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _close)

        pad = tk.Frame(win, bg=self.CLR_APP)
        pad.pack(fill='both', expand=True, padx=18, pady=16)
        ttk.Label(pad, text="Log temperature and pressure",
                  style='CardTitle.TLabel').pack(anchor='w')
        ttk.Label(pad, style='Dim.TLabel', justify='left',
                  text="Reads the temperature controller the last scan found and\n"
                       "the pressure gauge, then writes one row to a CSV file.\n"
                       "No bus scan is repeated. While a measurement launched\n"
                       "from here is running, the temperature (GPIB) is skipped\n"
                       "so the measurement is never disturbed.").pack(
            anchor='w', pady=(2, 12))

        lg = self._tplog
        every = tk.Frame(pad, bg=self.CLR_APP)
        every.pack(anchor='w', pady=(0, 10))
        tk.Label(every, text="Read every", bg=self.CLR_APP, fg=self.CLR_TEXT,
                 font=self.FONT_COMBO).pack(side='left')
        if lg:
            secs = lg['interval_s']
            start_n, start_u = ((f"{secs / 60:g}", "minutes")
                                if secs >= 60 and secs % 60 == 0
                                else (f"{secs:g}", "seconds"))
        else:
            start_n, start_u = str(TP_LOG_DEFAULT_INTERVAL_S), "seconds"
        n_var = tk.StringVar(value=start_n)
        n_entry = ttk.Entry(every, textvariable=n_var, width=7,
                            font=self.FONT_COMBO, justify='center')
        n_entry.pack(side='left', padx=6)
        u_var = tk.StringVar(value=start_u)
        u_cb = ttk.Combobox(every, textvariable=u_var, state='readonly',
                            values=("seconds", "minutes"), width=9,
                            font=self.FONT_COMBO)
        u_cb.pack(side='left')

        save_var = tk.BooleanVar(value=True if not lg else bool(lg['path']))
        save_chk = ttk.Checkbutton(pad, text="Save every reading to this CSV file:",
                                   variable=save_var)
        save_chk.pack(anchor='w')
        file_row = tk.Frame(pad, bg=self.CLR_APP)
        file_row.pack(fill='x', pady=(2, 12))
        path_var = tk.StringVar(value=(lg['path'] if lg and lg['path']
                                       else self._default_tplog_path()))
        path_entry = ttk.Entry(file_row, textvariable=path_var, width=52,
                               font=self.FONT_COMBO)
        path_entry.pack(side='left', fill='x', expand=True)

        def _browse():
            chosen = filedialog.asksaveasfilename(
                parent=win, title="Save the log as",
                initialdir=os.path.dirname(path_var.get()) or self._last_data_dir,
                initialfile=os.path.basename(path_var.get()),
                defaultextension=".csv",
                filetypes=[("CSV file", "*.csv"), ("All files", "*.*")])
            if chosen:
                path_var.set(chosen)
        browse_btn = ttk.Button(file_row, text="Browse…", style='Aux.TButton',
                                command=_browse)
        browse_btn.pack(side='left', padx=(8, 0))

        status_lbl = ttk.Label(pad, style='Dim.TLabel', justify='left', text="")
        status_lbl.pack(anchor='w', pady=(0, 12))

        row = tk.Frame(pad, bg=self.CLR_APP)
        row.pack(fill='x')

        def _start():
            try:
                n = float(n_var.get().strip())
            except ValueError:
                status_lbl.config(text="The interval must be a number.")
                return
            secs = n * 60 if u_var.get() == "minutes" else n
            if secs < TP_LOG_MIN_INTERVAL_S:
                status_lbl.config(
                    text=f"The shortest interval is {TP_LOG_MIN_INTERVAL_S} s.")
                return
            path = None
            if save_var.get():
                path = os.path.abspath(path_var.get().strip() or
                                       self._default_tplog_path())
                if os.path.exists(path):
                    # Never overwrite an earlier log.
                    status_lbl.config(text="That file already exists — "
                                           "choose another name.")
                    return
            self.start_continuous_logging(secs, path)
            if self._tplog is None and path:
                status_lbl.config(text=f"Could not create {path}.")

        def _stop():
            self.stop_continuous_logging()
            path_var.set(self._default_tplog_path())

        start_btn = ttk.Button(row, text="Start logging", style='Launch.TButton',
                               command=_start)
        start_btn.pack(side='left')
        stop_btn = ttk.Button(row, text="Stop", style='Aux.TButton',
                              command=_stop)
        stop_btn.pack(side='left', padx=(8, 0))
        ttk.Button(row, text="Close (keeps logging)", style='Aux.TButton',
                   command=_close).pack(side='right')

        self._tplog_ui = {'status': status_lbl, 'start': start_btn,
                          'stop': stop_btn, 'inputs': (n_entry, u_cb, save_chk,
                                                       path_entry, browse_btn)}
        self._tplog_paint_status()

    def _tplog_paint_status(self):
        ui = getattr(self, '_tplog_ui', None)
        if not ui:
            return
        lg = self._tplog
        try:
            ui['start'].config(state='disabled' if lg else 'normal')
            ui['stop'].config(state='normal' if lg else 'disabled')
            for w in ui['inputs']:
                w.config(state='disabled' if lg else
                         ('readonly' if isinstance(w, ttk.Combobox) else 'normal'))
            if lg is None:
                ui['status'].config(text="Not logging.")
                return
            where = (f"→ {os.path.basename(lg['path'])}" if lg['path']
                     else "(screen only, no file)")
            text = (f"Logging every {self._fmt_interval(lg['interval_s'])} since "
                    f"{lg['started'].strftime('%H:%M:%S')} · {lg['rows']} row(s) "
                    f"{where}")
            if lg['last']:
                text += f"\nLast: {lg['last']}"
            ui['status'].config(text=text)
        except tk.TclError:
            self._tplog_ui = None

    def start_continuous_logging(self, interval_s, path=None):
        """Start the T/P logger. Idempotent: a running logger is stopped
        first, so two after-chains can never run side by side."""
        self.stop_continuous_logging(quiet=True)
        started = datetime.now()
        if path:
            if not start_tp_log_file(path, interval_s, load_pressure_gauge(),
                                     started):
                self.log(f"Continuous logging NOT started: could not create {path}.")
                self._tplog_paint_status()
                return
            self._last_data_dir = os.path.dirname(path)
        self._tplog = {'interval_s': float(interval_s), 'path': path,
                       'started': started, 'after': None, 'busy': False,
                       'rows': 0, 'last': "", 'write_failed': False}
        self.log(f"Continuous logging started: temperature + pressure every "
                 f"{self._fmt_interval(float(interval_s))}"
                 + (f", saved to {path}." if path else " (not saved to a file)."))
        self._paint_reload_buttons()
        self._tplog_paint_status()
        self._tplog_tick()

    def stop_continuous_logging(self, quiet=False):
        lg = self._tplog
        if lg is None:
            return
        self._tplog = None
        if lg['after'] is not None:
            try:
                self.root.after_cancel(lg['after'])
            except tk.TclError:
                pass
        if not quiet:
            self.log(f"Continuous logging stopped after {lg['rows']} row(s)"
                     + (f" — data in {lg['path']}." if lg['path'] else "."))
        self._paint_reload_buttons()
        self._tplog_paint_status()

    def _active_measurement_processes(self):
        """Prune exited child processes and return live non-utility measurements."""
        self.launched_processes = [
            p for p in getattr(self, 'launched_processes', [])
            if _is_proc_alive(p)]
        return [
            p for p in self.launched_processes
            if not getattr(p, 'pica_is_utility', False)]

    def _is_pressure_logger_running(self):
        """True if the standalone TPG361 Pressure Log module is currently alive."""
        return any(
            getattr(p, 'pica_script_key', None) == "TPG361 Pressure Log"
            for p in self._active_measurement_processes())

    def _tplog_tick(self):
        lg = self._tplog
        if lg is None:
            return
        # Next tick is booked first, so the cadence holds whatever this one
        # costs; a tick that finds the last still in flight is skipped.
        lg['after'] = self.root.after(int(lg['interval_s'] * 1000), self._tplog_tick)
        if lg['busy'] or self._scanning:
            return
        lg['busy'] = True
        active_measurements = self._active_measurement_processes()
        read_t = not active_measurements
        read_p = not self._is_pressure_logger_running()
        detected = dict((self._last_scan or {}).get('detected') or {})
        gauge = load_pressure_gauge()
        threading.Thread(target=self._tplog_worker,
                         args=(lg, detected, gauge, read_t, read_p),
                         daemon=True).start()

    def _has_active_measurement_readonly(self):
        """Thread-safe read-only check for live non-utility measurements."""
        return any(
            _is_proc_alive(p) and not getattr(p, 'pica_is_utility', False)
            for p in list(getattr(self, 'launched_processes', [])))

    def _has_active_pressure_logger_readonly(self):
        """Thread-safe read-only check for a live TPG361 Pressure Log."""
        return any(
            _is_proc_alive(p)
            and not getattr(p, 'pica_is_utility', False)
            and getattr(p, 'pica_script_key', None) == "TPG361 Pressure Log"
            for p in list(getattr(self, 'launched_processes', [])))

    def _tplog_worker(self, lg, detected, gauge, read_t, read_p=True):
        snap = read_logging_snapshot(
            detected, gauge, read_temperature=read_t,
            temp_skip_reason="skipped: a measurement is running",
            read_pressure=read_p,
            pressure_skip_reason="skipped: pressure logger is running",
            should_abort_temp=self._has_active_measurement_readonly,
            should_abort_pressure=self._has_active_pressure_logger_readonly)
        try:
            self.root.after(0, lambda: self._tplog_apply(lg, snap, req_gauge=gauge))
        except (tk.TclError, RuntimeError):
            pass            # launcher closed while the reading was in flight

    _UNSET_GAUGE = object()

    def _tplog_apply(self, lg, snap, req_gauge=_UNSET_GAUGE):
        lg['busy'] = False
        if self._tplog is not lg:
            return          # stopped (or restarted) while this was in flight
        row = tp_log_row(snap, lg['started'])
        if lg['path']:
            err = append_tp_log_row(lg['path'], row)
            if err:
                # Logged once per run of failures, never a dialog: this
                # runs unattended.
                if not lg['write_failed']:
                    self.log(f"WARNING: continuous log could not write to "
                             f"{lg['path']}: {err}. Will keep trying.")
                lg['write_failed'] = True
            else:
                if lg['write_failed']:
                    self.log("Continuous log: writing to the file again.")
                lg['write_failed'] = False
                lg['rows'] += 1
        else:
            lg['rows'] += 1
        t_txt = (f"{snap['temperature']:.2f} {snap['temp_units']}"
                 if snap['temperature'] is not None
                 else f"T — ({snap['temp_note']})")
        p_txt = (f"{snap['pressure']:.2E} {snap['pressure_units']}"
                 if snap['pressure'] is not None
                 else f"P — ({snap['pressure_error']})")
        lg['last'] = f"{snap['time'].strftime('%H:%M:%S')}  {t_txt}  ·  {p_txt}"

        if self._last_scan is not None:
            r = dict(self._last_scan)
            ts = snap['time'].strftime("%H:%M:%S")
            r.update(temperature=snap['temperature'],
                     temp_units=snap['temp_units'] or 'K',
                     temp_source=snap['temp_source'],
                     temp_note=snap['temp_note'],
                     temp_at=ts,
                     sensors_pending=False)
            # Only apply pressure if the configured gauge was not cleared or
            # changed while this tick was in flight.
            if req_gauge is self._UNSET_GAUGE or load_pressure_gauge() == req_gauge:
                r.update(pressure=snap['pressure'],
                         pressure_units=snap['pressure_units'],
                         pressure_source=snap['pressure_source'],
                         pressure_error=snap['pressure_error'],
                         pressure_not_connected=bool(snap.get('pressure_not_connected')),
                         pressure_busy=bool(snap.get('pressure_busy')),
                         pressure_configured=bool(snap.get('pressure_configured')),
                         pressure_at=ts)
            self._last_scan = r
            self._refresh_strips()
        self._tplog_paint_status()

    # ------------------------------------ deferred optional T & P snapshot
    # Startup ordering: the Instrument Status bus scan completes FIRST so the
    # rack view is never slowed down or held up by optional sensor queries.
    # Shortly afterwards (while the user is choosing a system/module), a
    # single one-shot background read tries both Lake Shore temperature
    # controllers (350 & 340, plus Cryocon 34 if detected) and the opt-in
    # Pfeiffer TPG 361 pressure gauge.
    #
    # Everything in this pass is OPTIONAL and read-only: most of the time the
    # pressure gauge is not hooked up to the system (and a temperature
    # controller may be off). Failing to reach either is completely fine,
    # never triggers an error dialog, and is logged clearly as an optional
    # convenience reading -- never required for measurements. Before touching
    # any instrument, we verify no launched measurement is running so an
    # active experiment is never disturbed.
    OPTIONAL_TP_STARTUP_DELAY_MS = 1200

    def _cancel_tp_refresh(self):
        pending = getattr(self, '_tp_refresh_after', None)
        self._tp_refresh_after = None
        if pending is not None and getattr(self, 'root', None) is not None:
            try:
                self.root.after_cancel(pending)
            except (tk.TclError, ValueError):
                pass
        self._tp_refresh_gen = getattr(self, '_tp_refresh_gen', 0) + 1

    def _schedule_optional_tp_refresh(self, delay_ms=None,
                                      include_temperature=True,
                                      include_pressure=True):
        """Schedule one deferred, read-only optional T/P snapshot."""
        self._cancel_tp_refresh()
        gen = self._tp_refresh_gen
        root = getattr(self, 'root', None)
        if root is None:
            return
        wait = (self.OPTIONAL_TP_STARTUP_DELAY_MS
                if delay_ms is None else max(0, int(delay_ms)))
        try:
            self._tp_refresh_after = root.after(
                wait,
                lambda g=gen, t=include_temperature, p=include_pressure:
                    self._start_optional_tp_refresh(g, t, p))
        except (tk.TclError, RuntimeError):
            self._tp_refresh_after = None

    def refresh_optional_tp_now(self):
        """User-triggered one-shot T & P refresh (no full GPIB bus rescan)."""
        if self._scanning:
            self.log("Instrument scan is already running — T & P will refresh "
                     "right after it finishes.")
            return
        if self._last_scan is None:
            self.start_scan()
            return
        self._schedule_optional_tp_refresh(
            delay_ms=0, include_temperature=True, include_pressure=True)

    def _start_optional_tp_refresh(self, gen, include_temperature=True,
                                   include_pressure=True):
        self._tp_refresh_after = None
        if gen != getattr(self, '_tp_refresh_gen', 0):
            return
        if getattr(self, '_scanning', False) or self._last_scan is None:
            return
        if getattr(self, '_tp_refresh_busy', False):
            # A previous T/P worker is still winding down; wait briefly
            # instead of dropping this newer generation or running two
            # workers concurrently on the bus/COM port.
            root = getattr(self, 'root', None)
            if root is not None:
                try:
                    self._tp_refresh_after = root.after(
                        250,
                        lambda g=gen, t=include_temperature, p=include_pressure:
                            self._start_optional_tp_refresh(g, t, p))
                except (tk.TclError, RuntimeError):
                    pass
            return

        active_measurements = self._active_measurement_processes()
        pressure_logger_alive = self._is_pressure_logger_running()
        read_t = bool(include_temperature) and not active_measurements
        read_p = bool(include_pressure) and not pressure_logger_alive

        detected = dict((self._last_scan or {}).get('detected') or {})
        gauge = load_pressure_gauge()

        if active_measurements and include_temperature:
            self.log("Optional T/P status: skipped GPIB temperature read "
                     "because a measurement is already running (active "
                     "measurements are never disturbed).")
        if pressure_logger_alive and include_pressure and gauge:
            self.log("Optional T/P status: skipped pressure gauge read "
                     "because TPG361 Pressure Log is currently running.")

        # Fast-path when nothing needs I/O (e.g. no temp controller detected,
        # no gauge configured, or both paused due to running measurements).
        has_temp_ctrl = any(
            detected.get(n) for n in ("Lakeshore 350", "Lakeshore 340", "Cryocon 34"))
        if (not read_t or not has_temp_ctrl) and (not read_p or not gauge):
            snap = {
                'time': datetime.now(),
                'temperature': None,
                'temp_units': 'K',
                'temp_source': None,
                'temp_note': ("paused: measurement running"
                              if (include_temperature and not read_t)
                              else "no Lakeshore / Cryocon (optional)"),
                'temperatures': {},
                'temp_errors': {},
                'pressure': None,
                'pressure_units': None,
                'pressure_source': None,
                'pressure_error': ("paused: pressure logger running"
                                   if (include_pressure and not read_p)
                                   else None),
                'pressure_not_connected': False,
                'pressure_busy': False,
                'pressure_configured': bool(gauge),
            }
            self._apply_tp_refresh(
                gen, snap, include_temperature, include_pressure, req_gauge=gauge)
            return

        self._tp_refresh_busy = True
        threading.Thread(
            target=self._tp_refresh_worker,
            args=(gen, detected, gauge, read_t, read_p,
                  include_temperature, include_pressure),
            daemon=True).start()

    def _tp_refresh_worker(self, gen, detected, gauge, read_t, read_p,
                           include_temperature, include_pressure):
        snap = read_optional_tp_snapshot(
            detected, gauge,
            read_temperature=read_t,
            read_pressure=read_p,
            temp_skip_reason="paused: measurement running",
            pressure_skip_reason="paused: pressure logger running",
            should_abort_temp=self._has_active_measurement_readonly,
            should_abort_pressure=self._has_active_pressure_logger_readonly)
        try:
            self.root.after(
                0,
                lambda: self._apply_tp_refresh(
                    gen, snap, include_temperature, include_pressure,
                    req_gauge=gauge))
        except (tk.TclError, RuntimeError):
            pass

    def _apply_tp_refresh(self, gen, snap, include_temperature=True,
                          include_pressure=True, req_gauge=_UNSET_GAUGE):
        self._tp_refresh_busy = False
        if gen != getattr(self, '_tp_refresh_gen', 0) or self._last_scan is None:
            return
        r = dict(self._last_scan)
        r['sensors_pending'] = False
        ts = snap['time'].strftime("%H:%M:%S")
        if include_temperature:
            r['temperature'] = snap['temperature']
            r['temp_units'] = snap['temp_units'] or 'K'
            r['temp_source'] = snap['temp_source']
            r['temp_note'] = snap['temp_note']
            r['temperatures'] = snap.get('temperatures') or {}
            r['temp_at'] = ts
        gauge_still_matches = (
            req_gauge is self._UNSET_GAUGE or load_pressure_gauge() == req_gauge)
        if include_pressure and gauge_still_matches:
            r['pressure'] = snap['pressure']
            r['pressure_units'] = snap['pressure_units']
            r['pressure_source'] = snap['pressure_source']
            r['pressure_error'] = snap['pressure_error']
            r['pressure_not_connected'] = bool(snap.get('pressure_not_connected'))
            r['pressure_busy'] = bool(snap.get('pressure_busy'))
            r['pressure_configured'] = bool(snap.get('pressure_configured'))
            r['pressure_at'] = ts
        self._last_scan = r
        self._refresh_strips()

        # Calm, informational log -- explicitly noting optional status so a
        # missing gauge or off controller never looks like a launcher fault.
        parts = []
        if include_temperature:
            temps = snap.get('temperatures') or {}
            if temps:
                t_list = ", ".join(
                    f"{n} = {info['value']:.2f} {info['units']}"
                    for n, info in temps.items())
                parts.append(f"T: {t_list}")
            elif snap.get('temp_errors'):
                err_txt = "; ".join(
                    f"{n} ({e})" for n, e in snap['temp_errors'].items())
                parts.append(
                    f"T: not read ({err_txt} — optional, not required for measurements)")
            else:
                parts.append(f"T: {snap.get('temp_note') or 'not detected (optional)'}")
        if include_pressure and gauge_still_matches:
            if snap['pressure'] is not None:
                parts.append(
                    f"P: {snap['pressure']:.2E} {snap['pressure_units']} "
                    f"({snap['pressure_source']})")
            elif snap.get('pressure_busy'):
                parts.append(
                    "P: pressure gauge port is currently in use — optional, "
                    "not required for measurements")
            elif snap.get('pressure_not_connected'):
                parts.append(
                    "P: pressure gauge not connected — this is optional and "
                    "not required (most runs do not have the TPG 361 hooked up)")
            elif snap.get('pressure_error'):
                parts.append(f"P: {snap['pressure_error']} (optional)")
            else:
                parts.append(
                    "P: no pressure gauge configured (optional; click PRESSURE "
                    "to configure if attached)")
        if parts:
            self.log("Optional T/P snapshot complete — " + " | ".join(parts) + ".")

    # ------------------------------------------------------- scan lifecycle
    def start_scan(self):
        """Trigger a one-shot instrument scan (startup or manual reload)."""
        if self._scanning:
            return
        # Guard: never scan the bus while a launched measurement is still running.
        # Utility/diagnostic windows (e.g. Plotter Utility) do not block Reload.
        active_measurements = self._active_measurement_processes()
        if active_measurements:
            proceed = messagebox.askyesno(
                "Measurement in progress",
                "A measurement launched from this window is still running.\n\n"
                "Reloading the instrument status sends commands over the GPIB bus "
                "and can disturb a running measurement.\n\n"
                "Reload anyway?",
                icon='warning', default='no')
            if not proceed:
                self.log("Reload cancelled — measurement still running.")
                return

        self._cancel_tp_refresh()
        self._scanning = True
        for strip in self._strips:
            if strip.get('reload_btn'):
                strip['reload_btn'].config(state='disabled', text="⟳ Scanning…")
            if strip.get('link_sub'):
                strip['link_sub'].config(text="scanning the VISA bus…")
            # The Quick Select strip has no GPIB tile to put that line in, so
            # the temperature tile carries it -- but only until there is a
            # reading worth keeping on screen.
            elif strip.get('temp_sub') and self._last_scan is None:
                strip['temp_sub'].config(text="scanning the VISA bus…")
        self.log("Scanning instruments (startup/reload only)…")
        # Every light goes out and comes back on as its instrument answers
        # THIS scan, so a dot that is lit always means "answered just now".
        self._scan_rows = []
        self._scan_found = set()
        self._scan_done = (0, None)
        self._live_chips = set()
        self._update_launch_readiness()
        for strip in self._strips:
            for name, (dot, lbl, mode) in strip['chips'].items():
                if mode == 'protected':
                    continue
                dot._pica_live = False
                try:
                    dot.config(fg=self.CLR_TEXT_FAINT)
                    lbl.config(fg=self.CLR_TEXT_DIM)
                except tk.TclError:
                    pass
                self._style_chip_card(strip, name, False, mode)
            self._paint_streamed_rows(strip)
            self._paint_scan_progress(strip)
        threading.Thread(target=self._scan_worker,
                         args=(self._skip_secondary.get(),), daemon=True).start()

    def _scan_worker(self, skip_secondary=False):
        def progress(line, chip, done, total):
            try:
                self.root.after(0, lambda: self._stream_scan_row(line, chip, done, total))
            except (tk.TclError, RuntimeError):
                pass
        # Bus scan runs FIRST without rushing/blocking on optional T/P reads;
        # _apply_scan() schedules the deferred optional T/P snapshot once the
        # Instrument Status scan has finished.
        results = scan_instruments(skip_addresses=self._session_protected,
                                   progress=progress,
                                   skip_secondary=skip_secondary,
                                   read_sensors=False)
        # Marshal back to the Tk thread -- unless the launcher was closed
        # while the scan ran, in which case there is nothing left to tell.
        try:
            self.root.after(0, lambda: self._apply_scan(results))
        except (tk.TclError, RuntimeError):
            pass

    def _stream_scan_row(self, line, chip, done, total):
        """Show one finished resource everywhere, mid-scan.

        The old standalone scanner printed each address as it answered; the
        Status window used to stay empty until the very last one had, which
        on a rack with a silent address or two felt far slower than it was.
        Now the row goes into the table, the instrument's dot lights and
        starts blinking, and the counters move, the moment it answers. The
        whole window is still redrawn from the finished scan once it lands.
        """
        if not self._scanning:
            return          # a late row from a scan that has already landed
        self._scan_done = (done, total)
        if line is not None:
            self._scan_rows.append(line)
        if chip:
            self._scan_found.add(chip)
            self._live_chips.add(chip)
        for strip in list(self._strips):
            widget = strip.get('raw')
            try:
                if widget is not None and line is not None:
                    widget.config(state='normal')
                    self._insert_scan_line(widget, line)
                    widget.see('end')
                    widget.config(state='disabled')
                self._paint_scan_progress(strip)
            except tk.TclError:
                pass

    def _paint_scan_progress(self, strip):
        """Paint the scan in flight into one strip: its lights and counters."""
        done, total = self._scan_done
        n_found = len(self._scan_found & _KNOWN_INSTRUMENT_NAMES)
        n_known = len(KNOWN_INSTRUMENTS)
        if total is None:
            where = "listing the VISA bus…"
        elif done < total:
            where = f"{done} of {total} addresses checked"
        else:
            where = f"all {total} addresses checked, finishing bus scan…"
        try:
            for name, (dot, lbl, mode) in strip['chips'].items():
                if mode == 'protected':
                    continue
                found = name in self._scan_found
                if getattr(dot, '_pica_live', None) is not found:
                    dot._pica_live = found
                    if found:
                        dot.config(fg=self.CLR_LIVE)
                        lbl.config(fg=self.CLR_TEXT)
                    else:
                        dot.config(fg=self.CLR_TEXT_FAINT)
                        lbl.config(fg=self.CLR_TEXT_DIM)
                    self._style_chip_card(strip, name, found, mode)
            if strip.get('link_value'):
                strip['link_value'].config(
                    text=str(n_found),
                    foreground=self.CLR_OK if n_found else self.CLR_TEXT)
                strip['link_sub'].config(text=f"SCANNING… {where}")
            if strip.get('status_badge_lbl'):
                strip['status_badge'].config(
                    bg='#F5E7E1', highlightbackground=self.CLR_ACCENT,
                    highlightcolor=self.CLR_ACCENT)
                strip['status_badge_dot'].config(bg='#F5E7E1', fg=self.CLR_ACCENT)
                strip['status_badge_lbl'].config(
                    bg='#F5E7E1', fg=self.CLR_HOVER,
                    text=f"scanning… {n_found}/{n_known}")
            pill_txt = (f"Scanning… {done}/{total}" if total is not None
                        else "Scanning…")
            self._set_status_header_pill(
                strip, pill_txt, bg='#F5E7E1', fg=self.CLR_HOVER,
                dot=self.CLR_ACCENT, border=self.CLR_ACCENT)
            self._update_status_info_bar(strip)
            if strip.get('status_btn'):
                if strip.get('status_btn_q3'):
                    strip['status_btn'].config(
                        text=f"● Instrument Status · {n_found}/{n_known}…")
                else:
                    strip['status_btn'].config(
                        text=f"⚡ Instrument Status   scanning… {n_found}/{n_known} found so far")
            if strip.get('raw_note'):
                strip['raw_note'].config(
                    text=f"● Scan still running — {where}. Each address appears "
                         f"here the moment it answers or times out.",
                    fg=self.CLR_ACCENT)
            if (strip is getattr(self, '_status_strip', None)
                    and self._status_win is not None
                    and not getattr(self, '_status_title_scanning', False)):
                self._status_title_scanning = True
                self._status_win.title("PICA — Instrument Status  (scanning…)")
        except tk.TclError:
            pass

    def _paint_streamed_rows(self, strip):
        """Header plus whatever rows of the running scan are already in."""
        widget = strip.get('raw')
        if widget is None:
            return
        try:
            widget.config(state='normal')
            widget.delete('1.0', 'end')
            self._insert_scan_line(
                widget, scan_row('RESOURCE', 'IDENTIFIED AS', 'REPLY'), tag='hdr')
            self._insert_scan_line(widget, "-" * 108 + "\n", tag='rule')
            for line in self._scan_rows:
                self._insert_scan_line(widget, line)
            widget.config(state='disabled')
        except tk.TclError:
            pass

    def _apply_scan(self, r):
        self._scanning = False
        self._last_scan = r
        for strip in self._strips:
            if strip.get('reload_btn'):
                strip['reload_btn'].config(state='normal', text=self._reload_text())
            if strip.get('raw_note'):
                try:
                    strip['raw_note'].config(
                        fg=self.CLR_TEXT if strip.get('status_pill') else self.CLR_TEXT_DIM)
                except tk.TclError:
                    pass
        self._status_title_scanning = False
        if self._status_win is not None:
            try:
                self._status_win.title("PICA — Instrument Status")
            except tk.TclError:
                pass

        if not r['available']:
            self._refresh_strips()
            self.log("PyVISA not available — instrument status unavailable.")
            return
        if r['error']:
            self._refresh_strips()
            self.log(f"Scan error: {r['error']}")
            return

        # Which chips blink is strip-independent, so it is decided once here
        # and each strip picks up whichever of those names it happens to show.
        detected = r['detected']
        self._live_chips = ({name for name, res in detected.items() if res}
                            | set(r.get('unknown') or {}))
        self._refresh_strips()

        # Anything that answered but is not in KNOWN_INSTRUMENTS is worth
        # saying out loud once per scan: it is either a new instrument on the
        # rack or one whose reply has drifted from its reference pattern.
        for name, res in sorted((r.get('unknown') or {}).items()):
            self.log(f"New instrument at {res}: {name} — not in the known list.")

        n_found = len(self._live_chips)
        n_known = len(KNOWN_INSTRUMENTS)
        # No "N not probed" tail here: on the Quick Select console it reads
        # like a warning about instruments PICA failed to reach, when it only
        # ever counts serial ports and protected addresses that are skipped
        # by design. The Instrument Status window still spells it out per
        # resource, which is where somebody auditing the bus is looking.
        self.log(f"Scan complete — {n_found}/{n_known} instruments detected "
                 f"across {len(r['resources'])} VISA resource(s)"
                 f"{self._scan_timing_tail(r)}.")

        # Now that the Instrument Status bus scan has finished cleanly,
        # schedule the deferred one-shot optional T & P snapshot (both
        # Lakeshore controllers / Cryocon 34 + opt-in TPG 361 gauge). On
        # initial startup we wait OPTIONAL_TP_STARTUP_DELAY_MS while the user
        # starts selecting a module; on manual Reload we run right away.
        was_initial = getattr(self, '_is_initial_scan', False)
        self._is_initial_scan = False
        if r.get('sensors_pending'):
            delay = self.OPTIONAL_TP_STARTUP_DELAY_MS if was_initial else 150
            self._schedule_optional_tp_refresh(
                delay_ms=delay, include_temperature=True, include_pressure=True)

        # The standalone scanner runs its own pass over the bus, so it is
        # never started from here: Advanced Options, the Tools menu and the
        # toolbar open it.


    @staticmethod
    def _scan_timing_tail(r):
        """' in 3.1 s (slowest: GPIB0::7::INSTR 0.9 s, no reply)', or ''."""
        if r.get('elapsed_s') is None:
            return ""
        tail = f" in {r['elapsed_s']:.1f} s"
        probes = r.get('probe_s') or {}
        if probes:
            res = max(probes, key=probes.get)
            if probes[res] >= 0.5:
                why = "" if r.get('idns', {}).get(res) else ", no reply"
                tail += f" (slowest: {res} {probes[res]:.1f} s{why})"
        return tail

    def _refresh_strips(self):
        """Render the last scan result into every strip that is alive.

        A strip flagged 'auto_names' shows the whole instrument list, so it is
        rebuilt first: that is how an instrument the reference table has never
        heard of gets a chip without anyone editing the table.
        """
        for strip in list(self._strips):
            try:
                if strip.get('auto_names'):
                    self._set_strip_chips(strip, self._chip_names_with_unknown(),
                                          render=False)
                self._render_strip(strip)
            except tk.TclError:
                self._strips.remove(strip)

    # ----------------------------------------------------------- launching
    def _confirm_second_copy(self, script_key):
        """Double-click guard: True if the launch should go ahead.

        Only processes this launcher started (and tagged with their key) are
        considered, and exited ones are pruned first, so a closed window, a
        different module or a copy started elsewhere never prompts. Checked at
        click time on every click, so a click queued behind an open prompt is
        asked about again rather than launching silently.
        """
        alive = []
        for p in getattr(self, 'launched_processes', []):
            try:
                if p.is_alive():
                    alive.append(p)
            except Exception:
                pass
        self.launched_processes = alive
        if not any(getattr(p, 'pica_script_key', None) == script_key for p in alive):
            return True
        if messagebox.askyesno(
                "Already running",
                f"{script_key} is already running. Launch another?",
                parent=self.root):
            return True
        self.log(f"Launch of '{script_key}' skipped: a copy is already running.")
        return False

    def _track_process(self, proc, label, is_utility=False, script_key=None):
        """Attach metadata and record a spawned child process."""
        if proc is None:
            return None
        try:
            if script_key is not None:
                proc.pica_script_key = script_key
            proc.pica_label = label
            proc.pica_is_utility = bool(is_utility)
        except AttributeError:
            pass
        self.launched_processes.append(proc)
        note = getattr(proc, 'pica_staged_note', None)
        if isinstance(note, str):       # a staged override was involved
            self.log(note)
        return proc

    def _show_staged_overrides(self, event=None):
        """Say in the window titles and the console which launches run a
        staged override. Read at start-up and whenever a launcher window gets
        the focus back (the Module Workbench may have changed them)."""
        if event is not None and event.widget not in (self.root, self._adv_win):
            return              # <FocusIn> of a child widget
        keys = tuple(sorted(staging_manager.active_overrides()))
        if keys == self._staged_keys:
            return
        self._staged_keys = keys
        tag = f"  ·  {len(keys)} staged override(s)" if keys else ""
        self.root.title(self._main_title + tag)
        if self._adv_win is not None and self._alive(self._adv_win):
            self._adv_win.title(self.ADV_TITLE + tag)
        self.log(f"Staged overrides ON: {', '.join(keys)} (Tools > Module "
                 "Workbench)." if keys else "Staged overrides: none active.")

    def relaunch_pica(self, advanced=None):
        """Safely relaunch PICA if no scan or measurement window is active."""
        parent = self._dialog_master() if hasattr(self, '_dialog_master') else self.root

        if getattr(self, '_scanning', False):
            messagebox.showwarning(
                "Scan in Progress",
                "A VISA / GPIB bus scan is currently in progress.\n\n"
                "Please wait a moment for the scan to finish and retry relaunching PICA.",
                parent=parent)
            self.log("Relaunch blocked — bus scan in progress.")
            return False

        alive, measurements, utilities = check_relaunch_blockers(
            getattr(self, 'launched_processes', []))
        self.launched_processes = alive

        if measurements:
            listing = "\n".join(f"  • {name}" for name in measurements)
            messagebox.showwarning(
                "Cannot Relaunch PICA",
                "The following measurement module window(s) are still open:\n\n"
                f"{listing}\n\n"
                "Please stop any running measurement and close those windows "
                "before relaunching PICA.",
                parent=parent)
            self.log("Relaunch blocked — measurement window(s) still open: "
                     + ", ".join(measurements))
            return False

        if utilities:
            listing = "\n".join(f"  • {name}" for name in utilities)
            proceed = messagebox.askyesno(
                "Utility Windows Open",
                "The following utility window(s) are still open:\n\n"
                f"{listing}\n\n"
                "The new launcher runs a startup GPIB bus scan, which can "
                "interfere with an open utility using the bus. It is "
                "recommended to close them first.\n\n"
                "Relaunch PICA anyway?",
                icon='warning', default='no', parent=parent)
            if not proceed:
                self.log("Relaunch cancelled — utility window(s) still open.")
                return False

        if advanced is None:
            adv_win = getattr(self, '_adv_win', None)
            advanced = bool(adv_win is not None and self._alive(adv_win))

        cmd, cwd = _relaunch_command(advanced=bool(advanced))
        try:
            popen_kw = {'cwd': cwd, 'close_fds': True}
            if sys.platform == 'win32':
                flags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                         | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
                if flags:
                    popen_kw['creationflags'] = flags
            else:
                popen_kw['start_new_session'] = True
            subprocess.Popen(cmd, **popen_kw)
        except Exception as e:
            self.log(f"ERROR: Failed to relaunch PICA: {e}")
            messagebox.showerror("Relaunch Error",
                                 f"Could not relaunch PICA:\n\n{e}",
                                 parent=parent)
            return False

        global _warm_spare, _warm_spare_root
        if _warm_spare is not None:
            try:
                _warm_spare.shutdown()
            except Exception:
                pass
            _warm_spare = None
            _warm_spare_root = None

        self.log(f"Relaunching PICA ({'Advanced' if advanced else 'Home'})…")
        self.root.destroy()
        return True

    def launch_script(self, script_key, argv=None):
        script_key = canonical_key(script_key)   # old names of renamed modules
        if script_key == "VISA Instrument Scanner":
            proc = self._launch_visa_scanner(argv=argv)
            if proc is not None:
                self._remember_launch(script_key)
            return
        script_path = self.SCRIPT_PATHS.get(script_key)
        if not script_path:
            self.log(f"ERROR: Unknown module key '{script_key}'.")
            messagebox.showerror("Not Found", f"Module '{script_key}' is not defined.")
            return
        abs_path = os.path.abspath(script_path)
        if not os.path.exists(abs_path):
            self.log(f"ERROR: Script not found: {abs_path}")
            messagebox.showerror("File Not Found", f"Script not found:\n\n{abs_path}")
            return
        if not self._confirm_second_copy(script_key):
            return
        utility_keys = ({k for _l, k, _g in UTILITY_TOOLS}
                        | {k for _l, k in DIAGNOSTIC_TOOLS})
        launch_argv = list(argv) if argv is not None else None
        if script_key == "Full System Diagnostics" and self._active_measurement_processes():
            launch_argv = list(launch_argv or [])
            if "--measurement-active" not in launch_argv:
                launch_argv.append("--measurement-active")
        try:
            proc = _spawn_by_key(script_key, abs_path, launch_argv)
            self.log(f"Launched '{os.path.basename(abs_path)}' in a new process.")
            self._track_process(proc, script_key,
                                is_utility=(script_key in utility_keys),
                                script_key=script_key)
            self._remember_launch(script_key)
        except Exception as e:
            self.log(f"ERROR: Failed to launch. {e}")
            messagebox.showerror("Launch Error", f"Could not launch the module:\n\n{e}")

    # -------------------------------------------------------- File menu actions
    DATA_FILETYPES = [("Data files", "*.txt *.csv *.dat"),
                      ("Text files", "*.txt"),
                      ("CSV files", "*.csv"),
                      ("All files", "*.*")]

    def _ask_data_files(self, title, multiple=False):
        """Common data-file picker; remembers the last folder used."""
        ask = filedialog.askopenfilenames if multiple else filedialog.askopenfilename
        chosen = ask(title=title, initialdir=self._last_data_dir,
                     filetypes=self.DATA_FILETYPES)
        if not chosen:
            return [] if multiple else None
        first = chosen[0] if multiple else chosen
        self._last_data_dir = os.path.dirname(first)
        return list(chosen) if multiple else chosen

    def open_data_file(self):
        """Open a data file in whatever application Windows associates with it."""
        path = self._ask_data_files("Open data file")
        if path:
            self.log(f"Opening '{os.path.basename(path)}'.")
            self._open_path(path)

    def open_data_in_editor(self):
        """Open a data file in Notepad (a plain text editor on other platforms)."""
        path = self._ask_data_files("Open data file in text editor")
        if not path:
            return
        try:
            if platform.system() == "Windows":
                subprocess.Popen(["notepad.exe", os.path.abspath(path)])
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", "-e", os.path.abspath(path)])
            else:
                subprocess.Popen(["xdg-open", os.path.abspath(path)])
            self.log(f"Opened '{os.path.basename(path)}' in a text editor.")
        except Exception as e:
            self.log(f"ERROR: Could not open the text editor. {e}")
            messagebox.showerror("Error", f"Could not open a text editor:\n\n{e}")

    def open_data_as_graph(self):
        """Plot one or more data files by handing them to the Plotter Utility."""
        paths = self._ask_data_files("Open data as graph", multiple=True)
        if not paths:
            return
        self.log(f"Plotting {len(paths)} file(s) in the Plotter Utility.")
        self.launch_script("Plotter Utility", argv=[os.path.abspath(p) for p in paths])

    SEQ_FILETYPES = [("PPMS sequence files", "*.seq"),
                     ("Sequence-like text", "*.seq *.txt *.dat"),
                     ("All files", "*.*")]
    PPMS_DATA_FILETYPES = [("Quantum Design data", "*.dat"),
                           ("Data files", "*.dat *.txt *.csv"),
                           ("All files", "*.*")]

    def _ask_one_file(self, title, filetypes):
        """Single-file picker that remembers the folder the user was last in."""
        chosen = filedialog.askopenfilename(
            title=title, initialdir=self._last_data_dir, filetypes=filetypes)
        if chosen:
            self._last_data_dir = os.path.dirname(chosen)
        return chosen

    def open_sequence_file(self):
        """Open a PPMS .seq file in the Sequence Visualizer."""
        path = self._ask_one_file("Open PPMS sequence file", self.SEQ_FILETYPES)
        if not path:
            return
        self.log(f"Opening '{os.path.basename(path)}' in the "
                 f"Sequence Visualizer.")
        self.launch_script("Sequence Visualizer", argv=[os.path.abspath(path)])

    def open_ppms_data_as_plot(self):
        """Plot Quantum Design PPMS/VSM .dat files in the PPMS Plotter."""
        paths = filedialog.askopenfilenames(
            title="Open PPMS data as plot", initialdir=self._last_data_dir,
            filetypes=self.PPMS_DATA_FILETYPES)
        if not paths:
            return
        self._last_data_dir = os.path.dirname(paths[0])
        self.log(f"Plotting {len(paths)} PPMS file(s) in the PPMS Plotter.")
        self.launch_script("PPMS Plotter Utility",
                           argv=[os.path.abspath(p) for p in paths])

    def open_pressure_gauge_dialog(self):
        """Name the address of the Pfeiffer TPG 361, or forget it again.

        This is the only place PICA is ever told about a serial or socket
        instrument. The first question is HOW the gauge is connected -- the
        same two links the pressure-log module offers:

          USB cable  -> the FTDI virtual COM port. "Scan for USB / Serial
                        Ports" lists the ASRL resources VISA can see, FTDI
                        first, and opens none of them. COM3 is pre-filled
                        (the lab gauge's port) but nothing is read until
                        Save.
          Ethernet   -> an IP address on TCP port 8000. "Find on LAN" reads
                        the ARP table for Pfeiffer MACs and sends nothing.

        "Test connection" is the one button here that talks to the gauge:
        one read-only UNI + PR1 exchange on the address as typed, in a
        worker thread.
        """
        existing = getattr(self, '_pressure_win', None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return
            except tk.TclError:
                pass

        current = load_pressure_gauge() or {}
        cur_res = current.get('resource', "")
        on_lan = is_network_gauge(cur_res)

        win = tk.Toplevel(self.root)
        self._pressure_win = win
        win.title("PICA — Pressure Gauge Setup")
        win.configure(bg=self.CLR_APP)
        win.transient(self._dialog_master())
        win.resizable(False, False)
        win.bind("<Destroy>", lambda e: (
            setattr(self, '_pressure_win', None)
            if e.widget is win and getattr(self, '_pressure_win', None) is win
            else None), add='+')

        pad = tk.Frame(win, bg=self.CLR_APP)
        pad.pack(fill='both', expand=True, padx=18, pady=16)

        # ---- Top header + current status pill ------------------------------
        head = tk.Frame(pad, bg=self.CLR_APP)
        head.pack(fill='x', pady=(0, 10))
        head_left = tk.Frame(head, bg=self.CLR_APP)
        head_left.pack(side='left', fill='x', expand=True)
        tk.Label(head_left, text="Pfeiffer TPG 361 SingleGauge",
                 bg=self.CLR_APP, fg=self.CLR_TEXT,
                 font=self.FONT_ADV_CARD_TITLE, anchor='w').pack(anchor='w')
        tk.Label(head_left,
                 text="Optional status-strip link · never auto-probed until saved (lab default COM3 @ 9600)",
                 bg=self.CLR_APP, fg='#4E4239', font=self.FONT_ADV_STATUS,
                 anchor='w').pack(anchor='w', pady=(1, 0))

        status_pill = tk.Frame(head, bg=self.CLR_PANEL2, highlightthickness=1,
                               highlightbackground=self.CLR_BORDER,
                               highlightcolor=self.CLR_BORDER, takefocus=0)
        status_pill.pack(side='right', anchor='n', padx=(14, 0), pady=(2, 0))
        pill_dot_fg = self.CLR_ACCENT if cur_res else self.CLR_TEXT_FAINT
        if cur_res:
            short_res = cur_res.replace("::INSTR", "").replace("::SOCKET", "")
            pill_txt = f"Saved · {short_res}"
        else:
            pill_txt = "Not configured (optional)"
        pill_dot_lbl = tk.Label(status_pill, text="●", bg=self.CLR_PANEL2,
                                fg=pill_dot_fg, font=self.FONT_STRIP)
        pill_dot_lbl.pack(side='left', padx=(8, 4), pady=3)
        pill_txt_lbl = tk.Label(status_pill, text=pill_txt, bg=self.CLR_PANEL2,
                                fg=self.CLR_TEXT, font=self.FONT_ADV_STATUS)
        pill_txt_lbl.pack(side='left', padx=(0, 9), pady=3)

        # ---- Main cream card (Prototype P1) --------------------------------
        card = tk.Frame(pad, bg=self.CLR_PANEL, highlightthickness=1,
                        highlightbackground=self.CLR_BORDER,
                        highlightcolor=self.CLR_BORDER, takefocus=0)
        card.pack(fill='x')
        card_in = tk.Frame(card, bg=self.CLR_PANEL)
        card_in.pack(fill='x', padx=14, pady=12)

        def _open_logger():
            win.destroy()
            self.launch_script("TPG361 Pressure Log")

        # Row 1: Segmented USB / Ethernet switcher + Open Pressure Logger
        top_ctrl = tk.Frame(card_in, bg=self.CLR_PANEL)
        top_ctrl.pack(fill='x', pady=(0, 12))
        iface_col = tk.Frame(top_ctrl, bg=self.CLR_PANEL)
        iface_col.pack(side='left')
        tk.Label(iface_col, text="CONNECTION INTERFACE", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_STRIP_CAP).pack(
            anchor='w', pady=(0, 4))

        link_var = tk.StringVar(value='lan' if on_lan else GAUGE_DEFAULT_LINK)
        seg_box = tk.Frame(iface_col, bg=self.CLR_PANEL2, highlightthickness=1,
                           highlightbackground=self.CLR_BORDER_STRONG,
                           highlightcolor=self.CLR_BORDER_STRONG, padx=2, pady=2)
        seg_box.pack(anchor='w')
        seg_btns = {}
        for val, text in (('usb', "USB cable · FTDI COM"),
                          ('lan', "Ethernet · LAN (Port 8000)")):
            seg = tk.Label(seg_box, text=text, font=self.FONT_ADV_NAV_BOLD,
                           padx=12, pady=4, cursor='hand2', takefocus=1,
                           highlightthickness=1,
                           highlightbackground=self.CLR_PANEL2,
                           highlightcolor=self.CLR_HOVER)
            seg.pack(side='left', padx=(0 if val == 'usb' else 2, 0))
            seg_btns[val] = seg

        ttk.Button(top_ctrl, text="Open Pressure Logger ↗",
                   style='Var.TButton', command=_open_logger).pack(
            side='right', anchor='s')

        body = tk.Frame(card_in, bg=self.CLR_PANEL)
        body.pack(fill='x')

        # ---- USB / serial --------------------------------------------------
        usb = tk.Frame(body, bg=self.CLR_PANEL)
        usb_row = tk.Frame(usb, bg=self.CLR_PANEL)
        usb_row.pack(fill='x')

        port_col = tk.Frame(usb_row, bg=self.CLR_PANEL)
        port_col.pack(side='left', fill='x', expand=True)
        tk.Label(port_col, text="SERIAL PORT (FTDI HIGHLIGHTED AUTOMATICALLY)",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_STRIP_CAP).pack(anchor='w', pady=(0, 3))
        port_var = tk.StringVar(
            value=cur_res if (cur_res and not on_lan) else GAUGE_DEFAULT_PORT)
        port_cb = ttk.Combobox(port_col, textvariable=port_var, height=8,
                               font=self.FONT_ADV_BAR, width=40)
        port_cb.pack(fill='x', ipady=3)

        baud_col = tk.Frame(usb_row, bg=self.CLR_PANEL)
        baud_col.pack(side='left', padx=(10, 0))
        tk.Label(baud_col, text="BAUD RATE", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_STRIP_CAP).pack(
            anchor='w', pady=(0, 3))
        baud_var = tk.StringVar(value=str(current.get('baud', GAUGE_DEFAULT_BAUD)))
        ttk.Combobox(baud_col, textvariable=baud_var, state='readonly',
                     values=("9600", "19200", "38400", "57600", "115200"),
                     font=self.FONT_ADV_BAR, width=8).pack(ipady=3)

        usb_actions = tk.Frame(usb, bg=self.CLR_PANEL)
        usb_actions.pack(fill='x', pady=(8, 0))
        usb_note = tk.Label(usb, bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                            font=self.FONT_ADV_STATUS, justify='left',
                            anchor='w', wraplength=540, text="")

        def _scan_serial():
            """List ASRL serial resources only (opens none and never probes GPIB)."""
            try:
                rm = _visa().ResourceManager()
                found = [r for r in rm.list_resources("ASRL?*::INSTR")
                         if r.upper().startswith("ASRL")]
            except Exception as e:
                self.log(f"Could not list serial resources: {e}")
                return
            choices = gauge_port_choices(found)
            port_cb['values'] = choices
            if not found:
                usb_note.config(
                    text="No serial ports found. Plug the TPG 361 in; if Device Manager "
                         "shows Code 28 on 'FT232R USB UART', install FTDI VCP driver 2.12.36.20.")
                usb_note.pack(fill='x', pady=(6, 0))
                self.log("No serial ports found — plug in the USB cable or "
                         "install the FTDI VCP driver.")
                return
            usb_note.pack_forget()
            typed = normalise_gauge_resource(
                gauge_resource_from_choice(port_var.get())).upper()
            match = [c for c in choices
                     if gauge_resource_from_choice(c).upper() == typed]
            if match:
                port_var.set(match[0])
            elif not typed:
                port_var.set(choices[0])
            self.log("Serial ports: " + "; ".join(choices))

        ttk.Button(usb_actions, text="⟳ Scan for USB / Serial Ports",
                   style='Var.TButton', command=_scan_serial).pack(side='left')
        tk.Label(usb_actions, text="Lists ports without opening or disturbing any device",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_FAINT,
                 font=self.FONT_ADV_STATUS).pack(side='left', padx=(10, 0))

        # ---- Ethernet ------------------------------------------------------
        lan = tk.Frame(body, bg=self.CLR_PANEL)
        lan_row = tk.Frame(lan, bg=self.CLR_PANEL)
        lan_row.pack(fill='x')

        ip_col = tk.Frame(lan_row, bg=self.CLR_PANEL)
        ip_col.pack(side='left', fill='x', expand=True)
        tk.Label(ip_col, text="IP ADDRESS (TCP PORT 8000 IMPLIED)",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_STRIP_CAP).pack(anchor='w', pady=(0, 3))
        ip_default = ""
        if on_lan:
            m = re.match(r'TCPIP\d*::([^:]+)::', cur_res, re.I)
            ip_default = m.group(1) if m else cur_res
        ip_var = tk.StringVar(value=ip_default)
        ip_cb = ttk.Combobox(ip_col, textvariable=ip_var, height=8,
                             font=self.FONT_ADV_BAR, width=40)
        ip_cb.pack(fill='x', ipady=3)

        def _find_on_lan():
            try:
                out = subprocess.run(["arp", "-a"], capture_output=True,
                                     text=True, timeout=10).stdout
            except Exception as e:
                self.log(f"Could not read the ARP table: {e}")
                return
            hosts = pfeiffer_hosts_from_arp(out)
            if not hosts:
                test_lbl.config(
                    text="No Pfeiffer MAC (00-A0-41) found in ARP table — type IP directly.",
                    fg=self.CLR_TEXT_DIM)
                self.log("No Pfeiffer MAC (00-A0-41) in the ARP table. Ping "
                         "the gauge once, read the IP off its front panel, or "
                         "use Find on LAN in the pressure-log module, which "
                         "can sweep the subnet.")
                return
            ip_cb['values'] = hosts
            ip_var.set(hosts[0])
            test_lbl.config(text=f"Found on LAN: {', '.join(hosts)}", fg=self.CLR_OK)
            self.log(f"Pfeiffer device(s) on the LAN: {', '.join(hosts)}. "
                     "Test or Save.")

        lan_actions = tk.Frame(lan, bg=self.CLR_PANEL)
        lan_actions.pack(fill='x', pady=(8, 0))
        ttk.Button(lan_actions, text="Find on LAN (ARP table)",
                   style='Var.TButton', command=_find_on_lan).pack(side='left')
        tk.Label(lan_actions, text="Reads PC ARP cache for Pfeiffer MAC 00-A0-41 (sends nothing)",
                 bg=self.CLR_PANEL, fg=self.CLR_TEXT_FAINT,
                 font=self.FONT_ADV_STATUS).pack(side='left', padx=(10, 0))

        def _show_link(*_):
            mode = link_var.get()
            for val, seg in seg_btns.items():
                on = (val == mode)
                bg_c = self.CLR_ACCENT if on else self.CLR_PANEL2
                seg.configure(
                    bg=bg_c,
                    fg=self.CLR_TEXT_LIGHT if on else self.CLR_TEXT_DIM,
                    highlightbackground=bg_c)
            usb.pack_forget()
            lan.pack_forget()
            (lan if mode == 'lan' else usb).pack(fill='x')

        def _pick_link(val):
            link_var.set(val)
            _show_link()
            return "break"

        for val, seg in seg_btns.items():
            other = 'lan' if val == 'usb' else 'usb'
            seg.bind("<Button-1>", lambda _e, v=val: _pick_link(v))
            seg.bind("<space>", lambda _e, v=val: _pick_link(v))
            seg.bind("<Return>", lambda _e, v=val: _pick_link(v))
            seg.bind("<Left>", lambda _e, v=other: (seg_btns[v].focus_set(), _pick_link(v))[1])
            seg.bind("<Right>", lambda _e, v=other: (seg_btns[v].focus_set(), _pick_link(v))[1])
        _show_link()

        def _resource():
            if link_var.get() == 'lan':
                ip = ip_var.get().strip()
                return normalise_gauge_resource(ip) if ip else ""
            return normalise_gauge_resource(
                gauge_resource_from_choice(port_var.get()))

        # ---- Live gauge check bar (Prototype P1) ---------------------------
        test_box = tk.Frame(card_in, bg=self.CLR_PANEL2, highlightthickness=1,
                            highlightbackground=self.CLR_BORDER,
                            highlightcolor=self.CLR_BORDER, takefocus=0)
        test_box.pack(fill='x', pady=(12, 0))
        test_in = tk.Frame(test_box, bg=self.CLR_PANEL2)
        test_in.pack(fill='x', padx=10, pady=8)

        def _test():
            if self._is_pressure_logger_running():
                msg = "TPG361 Pressure Log is currently running — test skipped."
                test_lbl.config(text=msg, fg=self.CLR_TEXT_DIM)
                self.log(f"Gauge test: {msg}")
                return
            resource = _resource()
            if not resource:
                test_lbl.config(text="Enter a COM port or IP address first.",
                                fg=self.CLR_WARN)
                return
            if not is_valid_gauge_resource(resource):
                test_lbl.config(
                    text="Enter a COM / ASRL port or an IP / TCP SOCKET address.",
                    fg=self.CLR_WARN)
                return
            if not PYVISA_AVAILABLE:
                test_lbl.config(text="PyVISA not installed.", fg=self.CLR_WARN)
                return
            gauge = {'resource': resource, 'baud': int(baud_var.get())}
            test_btn.config(state='disabled')
            test_lbl.config(text=f"Reading {resource}…", fg=self.CLR_TEXT_DIM)

            def work():
                try:
                    rm = _visa().ResourceManager()
                    r = read_pressure_gauge(rm, gauge)
                except Exception as e:
                    err_txt = str(e) or e.__class__.__name__
                    r = {'pressure': None, 'units': None,
                         'error': err_txt,
                         'busy': _is_gauge_busy_error(err_txt),
                         'not_connected': not _is_gauge_busy_error(err_txt)}

                def done():
                    try:
                        test_btn.config(state='normal')
                        if r['pressure'] is not None:
                            msg = (f"OK — {r['pressure']:.2E} {r['units']} "
                                   f"on {resource}")
                            fg = self.CLR_OK
                            pill_dot_lbl.config(fg=self.CLR_LIVE)
                            pill_txt_lbl.config(
                                text=f"Live · {r['pressure']:.1E} {r['units']}")
                        elif r.get('busy'):
                            msg = (f"Port in use on {resource} (optional — "
                                   f"{r['error']})")
                            fg = self.CLR_TEXT_DIM
                        elif r.get('not_connected'):
                            msg = (f"Not connected on {resource} (optional — "
                                   f"{r['error']})")
                            fg = self.CLR_TEXT_DIM
                        else:
                            msg = f"No reading on {resource}: {r['error']}"
                            fg = self.CLR_WARN
                        test_lbl.config(text=msg, fg=fg)
                        self.log(f"Gauge test: {msg}")
                    except tk.TclError:
                        pass        # dialog closed while the test ran
                try:
                    self.root.after(0, done)
                except (tk.TclError, RuntimeError):
                    pass
            threading.Thread(target=work, daemon=True).start()

        test_btn = ttk.Button(test_in, text="⚡ Test connection",
                              style='Var.TButton', command=_test)
        test_btn.pack(side='left', anchor='center')
        test_text_col = tk.Frame(test_in, bg=self.CLR_PANEL2)
        test_text_col.pack(side='left', fill='x', expand=True, padx=(12, 6))
        tk.Label(test_text_col, text="LIVE GAUGE CHECK (READ-ONLY · UNI + PR1)",
                 bg=self.CLR_PANEL2, fg=self.CLR_TEXT_FAINT,
                 font=self.FONT_STRIP_CAP).pack(anchor='w')
        test_lbl = tk.Label(
            test_text_col,
            text="Press Test connection for a single read-only check",
            bg=self.CLR_PANEL2, fg=self.CLR_TEXT_DIM,
            font=self.FONT_MONO, anchor='w', justify='left', wraplength=390)
        test_lbl.pack(anchor='w', fill='x')

        # ---- Footer actions ------------------------------------------------
        row = tk.Frame(pad, bg=self.CLR_APP)
        row.pack(fill='x', pady=(12, 0))

        def _save():
            resource = _resource()
            if not resource:
                if load_pressure_gauge() is not None:
                    self.log("No address given — existing pressure gauge setting "
                             "kept (use Forget Gauge to disable it).")
                else:
                    self.log("No address given — pressure gauge left unset (optional).")
                win.destroy()
                return
            if not is_valid_gauge_resource(resource):
                test_lbl.config(
                    text="Enter a COM / ASRL port or an IP / TCP SOCKET address.",
                    fg=self.CLR_WARN)
                return
            if not save_pressure_gauge(resource, baud_var.get()):
                self.log("WARNING: could not save the gauge setting to disk "
                         "(read-only folder?); setting was not persisted.")
                test_lbl.config(text="Could not write gauge config to disk.",
                                fg=self.CLR_WARN)
                return
            how = ("over Ethernet" if is_network_gauge(resource)
                   else f"over USB @ {baud_var.get()} baud")
            self.log(f"Pressure gauge set to {resource} {how} (optional). "
                     "Refreshing pressure reading without disturbing GPIB…")
            win.destroy()
            if self._last_scan is not None:
                # Preserve any pending startup temperature snapshot if Save
                # happened before the initial deferred T/P refresh ran.
                need_temp = bool(self._last_scan.get('sensors_pending'))
                self._schedule_optional_tp_refresh(
                    delay_ms=0,
                    include_temperature=need_temp,
                    include_pressure=True)
            else:
                self.start_scan()

        def _clear():
            if not save_pressure_gauge(None):
                self.log("WARNING: could not remove the gauge config file from disk.")
                test_lbl.config(text="Could not clear gauge config on disk.",
                                fg=self.CLR_WARN)
                return
            self.log("Pressure gauge cleared (optional). No serial port or "
                     "socket will be read.")
            win.destroy()
            if self._last_scan is not None:
                had_pending_temp = bool(self._last_scan.get('sensors_pending'))
                # Cancel any in-flight refresh so it cannot write stale
                # pressure data back onto the cleared tile.
                self._cancel_tp_refresh()
                r = dict(self._last_scan)
                r.update(pressure=None, pressure_units=None,
                         pressure_source=None, pressure_error=None,
                         pressure_not_connected=False,
                         pressure_busy=False,
                         pressure_configured=False,
                         pressure_at=None,
                         sensors_pending=had_pending_temp)
                self._last_scan = r
                self._refresh_strips()
                if had_pending_temp:
                    self._schedule_optional_tp_refresh(
                        delay_ms=0,
                        include_temperature=True,
                        include_pressure=False)
            else:
                self.start_scan()

        ttk.Button(row, text="Forget Gauge", style='Aux.TButton',
                   command=_clear).pack(side='left')
        ttk.Button(row, text="Save & Refresh", style='Launch.TButton',
                   command=_save).pack(side='right')
        ttk.Button(row, text="Cancel", style='Aux.TButton',
                   command=win.destroy).pack(side='right', padx=(0, 8))

        # Fill the COM list straight away: listing opens nothing.
        if not on_lan:
            _scan_serial()

    def open_folder(self):
        """Open any folder in the system file browser."""
        folder = filedialog.askdirectory(title="Open folder",
                                         initialdir=self._last_data_dir)
        if folder:
            self._last_data_dir = folder
            self._open_path(folder)

    def open_pica_folder(self):
        """Open the PICA installation folder itself."""
        self._open_path(os.path.dirname(os.path.abspath(self.README_FILE)))

    def open_script_folder(self, script_key):
        script_key = canonical_key(script_key)
        script_path = self.SCRIPT_PATHS.get(script_key)
        if not script_path:
            return
        folder = os.path.dirname(os.path.abspath(script_path))
        if os.path.exists(folder):
            self._open_path(folder)
        else:
            messagebox.showwarning("Not Found", f"Folder not found:\n\n{folder}")

    def open_console_logs_folder(self):
        """Open the folder where automatic per-run console logs are saved."""
        try:
            from pica.console_log import default_logs_folder
            folder = default_logs_folder(create=True)
        except Exception:
            folder = None
        if folder and os.path.isdir(folder):
            self._open_path(folder)
        else:
            messagebox.showwarning(
                "Console Logs",
                "Could not open or create the console logs folder.")

    def open_legacy_launcher(self):
        try:
            proc = Process(target=_run_legacy_launcher)
            proc.start()
            # Legacy Launcher can spawn untracked measurements, so block relaunch while open.
            self._track_process(proc, "Legacy Launcher (v1)", is_utility=False,
                                script_key="Legacy Launcher")
            self.log("Opened the legacy (v1) launcher.")
        except Exception as e:
            messagebox.showerror("Error", f"Could not open the legacy launcher:\n\n{e}")

    def _cli_command(self):
        """argv that opens the PICA CLI (pica/cli.py) in a terminal window,
        and the directory to start it in; None where no terminal is found."""
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cli = [sys.executable, "-m", "pica.cli"]
        system = platform.system()
        if system == "Windows":
            return cli, root_dir
        if system == "Darwin":
            script = (f'cd {shlex.quote(root_dir)} && '
                      + " ".join(shlex.quote(a) for a in cli))
            escaped = script.replace("\\", "\\\\").replace('"', '\\"')
            return ["osascript", "-e",
                    f'tell application "Terminal" to do script "{escaped}"'], root_dir
        for term, flag in (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"),
                           ("konsole", "-e"), ("xfce4-terminal", "-x"), ("xterm", "-e")):
            if shutil.which(term):
                return [term, flag] + cli, root_dir
        return None, root_dir

    def open_cli(self):
        """Open the text-menu PICA CLI in its own terminal window."""
        if getattr(sys, 'frozen', False):
            messagebox.showinfo("PICA CLI",
                                "The CLI runs from a Python install of PICA:\n\n"
                                "pip install pica-suite\npica-cli")
            return
        argv, cwd = self._cli_command()
        if argv is None:
            messagebox.showwarning("PICA CLI",
                                   "No terminal program was found. Run it by hand:\n\n"
                                   "pica-cli")
            return
        try:
            flags = getattr(subprocess, 'CREATE_NEW_CONSOLE', 0)
            proc = subprocess.Popen(argv, cwd=cwd, creationflags=flags)
            self._track_process(proc, "PICA CLI (Terminal)", is_utility=True,
                                script_key="PICA CLI")
            self.log("Opened the PICA CLI in a terminal window.")
        except Exception as e:
            self.log(f"ERROR: could not open the PICA CLI. {e}")
            messagebox.showerror("PICA CLI", f"Could not open the CLI:\n\n{e}")

    def _launch_gpib_scanner(self):
        if not PYVISA_AVAILABLE:
            messagebox.showerror("Dependency Missing",
                                 "The 'pyvisa' library is required.\n\npip install pyvisa pyvisa-py")
            return
        if not self._confirm_second_copy("GPIB Scanner"):
            return
        if self._active_measurement_processes():
            proceed = messagebox.askyesno(
                "Measurement in progress",
                "A measurement launched from this window is still running.\n\n"
                "Opening the GPIB / VISA Scanner can probe the GPIB bus and "
                "disturb a running measurement.\n\n"
                "Launch GPIB / VISA Scanner anyway?",
                icon='warning', default='no')
            if not proceed:
                self.log("GPIB / VISA Scanner launch cancelled — measurement running.")
                return
        proc = launch_gpib_scanner()
        self._track_process(proc, "GPIB / VISA Scanner", is_utility=True,
                            script_key="GPIB Scanner")

    def _launch_full_diagnostics(self):
        """Launch the guided Full System Diagnostics wizard."""
        return self.launch_script("Full System Diagnostics")

    def _launch_visa_scanner(self, argv=None):
        if not PYVISA_AVAILABLE:
            messagebox.showerror("Dependency Missing",
                                 "The 'pyvisa' library is required.\n\npip install pyvisa pyvisa-py")
            return None
        launch_argv = list(argv) if argv else None
        if self._active_measurement_processes():
            proceed = messagebox.askyesno(
                "Measurement in progress",
                "A measurement launched from this window is still running.\n\n"
                "Open VISA Instrument Scanner in standby mode (auto-scan disabled "
                "so it will not probe the bus until you click Rescan)?",
                icon='warning', default='no')
            if not proceed:
                return None
            launch_argv = list(launch_argv or [])
            if "--measurement-active" not in launch_argv:
                launch_argv.append("--measurement-active")
        proc = (launch_visa_scanner(argv=launch_argv)
                if launch_argv is not None else launch_visa_scanner())
        self._track_process(proc, "VISA Instrument Scanner (Live Status)",
                            is_utility=True,
                            script_key="VISA Instrument Scanner")
        return proc

    def _launch_plotter_utility(self):
        proc = launch_plotter_utility()
        self._track_process(proc, "Plotter Utility", is_utility=True,
                            script_key="Plotter Utility")

    def _build_secondary_toggle(self, parent, bg=None):
        """A Show | Hide segmented switch bound to self._skip_secondary."""
        surf = self.CLR_APP if bg is None else bg
        lbl_fg = self.CLR_TEXT_ON_APP if surf == self.CLR_APP else self.CLR_TEXT_DIM
        hint_fg = self.CLR_TEXT_ON_APP if surf == self.CLR_APP else self.CLR_TEXT_DIM
        box = tk.Frame(parent, bg=surf)
        tk.Label(box, text="Secondary addresses", bg=surf,
                 fg=lbl_fg, font=self.FONT_SMALL).pack(
            side='left', padx=(0, 8))
        pill = tk.Frame(box, bg=self.CLR_BORDER_CRISP, padx=1, pady=1)
        pill.pack(side='left')
        segments = {}
        for value, text in ((False, "Show"), (True, "Hide")):
            seg = tk.Label(pill, text=text, font=self.FONT_SMALL, padx=12,
                           pady=2, cursor='hand2')
            seg.pack(side='left')
            seg.bind('<Button-1>', lambda _e, v=value: self._skip_secondary.set(v))
            segments[value] = seg
        # Always shown, so the switch never shifts when it is clicked.
        tk.Label(box, text="from next Rescan", bg=surf,
                 fg=hint_fg, font=self.FONT_STRIP).pack(
            side='left', padx=(8, 0))

        def paint(*_):
            on = self._skip_secondary.get()
            for value, seg in segments.items():
                chosen = value == on
                seg.config(bg=self.CLR_ACCENT if chosen else self.CLR_PANEL2,
                           fg=self.CLR_TEXT_LIGHT if chosen else self.CLR_TEXT_DIM)

        trace = self._skip_secondary.trace_add('write', paint)
        box.bind('<Destroy>', lambda e: e.widget is box and
                 self._skip_secondary.trace_remove('write', trace))
        paint()
        return box

    def _open_address_book(self):
        """Open the standalone GPIB Address Book popup, or raise it if open.

        Hosted in its own standalone module (GPIB_Address_Book_GUI.py) with
        zero PyVISA dependency. Nothing here touches the bus.
        """
        win = getattr(self, '_address_book_win', None)
        if win is not None and win.winfo_exists():
            win.deiconify()
            win.lift()
            return
        from pica.utils.GPIB_Address_Book_GUI import show_address_book
        self._address_book_win = show_address_book(self._status_win or self.root)

    def _auto_launch_gpib_scanner(self):
        """Open the live Instrument Status panel with Advanced Options.

        Replaces auto-launching the legacy v2.1 GPIB/VISA Scanner process
        (which remains one click away on the toolbar and in Tools). Uses the
        launcher's existing read-only bus scan without spawning a second
        process or disturbing running measurements. Never raises.
        """
        if self._adv_win is None:
            return      # Advanced Options was closed before it was due
        if getattr(self, '_advanced_start', False):
            return      # pica-gui / run_pica.py: Instrument Status already opened at startup
        # If Instrument Status is already open, do not steal keyboard focus
        # away from Advanced Options 1.5 s after opening.
        status_win = getattr(self, '_status_win', None)
        if status_win is not None:
            try:
                if status_win.winfo_exists():
                    return
            except tk.TclError:
                pass
        self.log("Opening Instrument Status panel…")
        try:
            self.open_instrument_status()
        except Exception as e:
            self.log(f"ERROR: could not open Instrument Status. {e}")

    # -------------------------------------------------------- tools popup
    # Every standalone utility PICA ships, grouped by what it is used for.
    # An entry is (button label, module key) or (button label, callable) where a
    # tool needs the dedicated launcher with its own dependency check.
    def _utils_groups(self):
        return [
            ("Plotting", [("Plotter Utility", self._launch_plotter_utility),
                          ("PPMS Plotter Utility", "PPMS Plotter Utility"),
                          ("P-E Plotter", "PE Plotter"),
                          ("Memristor Analysis", "Memristor Analysis"),
                          ("Data Stitching", "Data Stitching")]),
            ("PPMS Utilities", [("Sequence Visualizer", "Sequence Visualizer"),
                                ("PPMS Time Estimator", "PPMS Time Estimator"),
                                ("MD Ratio Calculator", "MD Ratio Calculator")]),
            ("Communication", [("Full System Diagnostics (guided, all checks)…",
                                self._launch_full_diagnostics),
                               ("GPIB / VISA Scanner", self._launch_gpib_scanner),
                               ("GPIB Address Book", "GPIB Address Book"),
                               ("VISA Instrument Scanner (Live Status)", self._launch_visa_scanner),
                               ("GPIB Scanner (32-bit)", "GPIB Scanner (32-bit)"),
                               ("SCPI Console", "SCPI Console"),
                               ("PICA Parameter API Console", "PICA Console")]),
            ("Calculators", [("Quick Calc", "Quick Calc"),
                             ("Time Utility", "Time Utility"),
                             ("Unit Converter", "Unit Converter"),
                             ("Ohm's Law Calculator", "Ohm's Law Calculator"),
                             ("List Maker", "List Maker"),
                             ("PID Simulator", "PID Simulator")]),
            ("Local Modules", [("Module Workbench", "Module Workbench")]),
        ]

    def open_tools_popup(self, event=None):
        _OverlayPopup.close_active(restore_focus=False)
        # One PICA Utils window at a time: Ctrl+U (or the menu) on an open
        # one brings it forward instead of stacking a second copy.
        old = getattr(self, '_utils_win', None)
        if old is not None and old.winfo_exists():
            old.deiconify()
            old.lift()
            old.focus_force()
            return
        win = Toplevel(self.root)
        self._utils_win = win
        win.title("PICA Utils")
        win.configure(bg=self.CLR_APP)
        win.transient(self._dialog_master())
        win.resizable(False, False)
        win.bind("<Escape>", lambda _e: win.destroy())
        win.bind("<Destroy>", lambda e: setattr(self, '_utils_win', None)
                 if e.widget is win else None)

        # Header band in the accent colour, so the window reads as PICA's.
        head = tk.Frame(win, bg=self.CLR_ACCENT)
        head.pack(fill='x')
        tk.Label(head, text="PICA Utils", bg=self.CLR_ACCENT, fg=self.CLR_TEXT_LIGHT,
                 font=self.FONT_TITLE).pack(anchor='w', padx=20, pady=(14, 0))
        tk.Label(head, text="Standalone utilities bundled with PICA  ·  Ctrl+U",
                 bg=self.CLR_ACCENT, fg=self.CLR_ACCENT_SOFT,
                 font=self.FONT_SMALL).pack(anchor='w', padx=20, pady=(0, 12))

        body = tk.Frame(win, bg=self.CLR_APP)
        body.pack(fill='both', expand=True, padx=16, pady=16)
        groups = self._utils_groups()
        # Two columns, the groups placed left / right in turn; the last one of
        # an odd number goes below the shorter column, not on a row of its own.
        columns = [tk.Frame(body, bg=self.CLR_APP) for _ in range(2)]
        for i, column in enumerate(columns):
            column.grid(row=0, column=i, sticky='nsew')
        n_tiles = [0, 0]
        for i, (title, tools) in enumerate(groups):
            side = (n_tiles.index(min(n_tiles))
                    if i == len(groups) - 1 and i % 2 == 0 else i % 2)
            n_tiles[side] += len(tools)
            # A cream card with a thin border and a terracotta rule under
            # its title, instead of a bare LabelFrame.
            card = tk.Frame(columns[side], bg=self.CLR_PANEL, highlightthickness=1,
                            highlightbackground=self.CLR_BORDER,
                            highlightcolor=self.CLR_BORDER, takefocus=0)
            # Cards share a column's spare height, so both columns end level.
            card.pack(fill='both', expand=True, padx=6, pady=6)
            tk.Label(card, text=title.upper(), bg=self.CLR_PANEL, fg=self.CLR_ACCENT,
                     font=self.FONT_LABEL, anchor='w').pack(fill='x', padx=12, pady=(10, 4))
            tk.Frame(card, bg=self.CLR_ACCENT, height=2).pack(fill='x', padx=12, pady=(0, 8))
            for label, target in tools:
                cmd = target if callable(target) else (lambda k=target: self.launch_script(k))
                self._util_tile(card, label, cmd).pack(fill='x', padx=12, pady=(0, 6))
            tk.Frame(card, bg=self.CLR_PANEL, height=4).pack()
        body.columnconfigure((0, 1), weight=1, uniform='t')
        body.rowconfigure(0, weight=1)

        foot = tk.Frame(win, bg=self.CLR_APP)
        foot.pack(fill='x', padx=22, pady=(0, 16))
        tk.Label(foot, text="Each tool opens in its own window.", bg=self.CLR_APP,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_SMALL).pack(side='left')
        ttk.Button(foot, text="Close", style='Aux.TButton',
                   command=win.destroy).pack(side='right')
        win.focus_set()

    def _util_tile(self, parent, text, command):
        """One launch tile in PICA Utils: a bordered light button that turns
        maroon under the pointer, so every tool stands apart from its card."""
        btn = tk.Button(parent, text=text, command=command, font=self.FONT_SMALL,
                        bg=self.CLR_PANEL2, fg=self.CLR_TEXT, anchor='w',
                        activebackground=self.CLR_HOVER, activeforeground=self.CLR_TEXT_LIGHT,
                        relief='flat', bd=0, padx=12, pady=7, cursor='hand2',
                        highlightthickness=1, highlightbackground=self.CLR_BORDER,
                        highlightcolor=self.CLR_ACCENT)

        def _hover(on):
            btn.configure(bg=self.CLR_HOVER if on else self.CLR_PANEL2,
                          fg=self.CLR_TEXT_LIGHT if on else self.CLR_TEXT)
        btn.bind("<Enter>", lambda _e: _hover(True))
        btn.bind("<Leave>", lambda _e: _hover(False))
        btn.bind("<Return>", lambda _e: command())
        return btn

    # ------------------------------------------------------------ help docs
    # key -> (window title, file on disk, path of the same file in the repo).
    # The repo path is the fallback: an installed copy of PICA may not carry
    # the docs, and a .md file often has no program to open it on Windows,
    # so the launcher shows them itself instead of handing them to the OS.
    def _docs(self):
        return {
            "manual": ("User Manual", self.MANUAL_FILE, "docs/User_Manual.md"),
            "readme": ("README", self.README_FILE, "README.md"),
            "changelog": ("Change Log", self.CHANGELOG_FILE, "CHANGELOG.md"),
            "license": ("MIT License", self.LICENSE_FILE, "LICENSE"),
        }

    def open_doc(self, key):
        title, path, repo_rel = self._docs()[key]
        # REPO_URL points at the tree view (".../tree/main"); a file lives
        # under ".../blob/main/<path>".
        web_url = f"{self.REPO_URL.split('/tree/')[0]}/blob/main/{repo_rel}"
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            self.log(f"{title}: no local copy at {os.path.abspath(path)}; "
                     "opening it on GitHub.")
            if messagebox.askyesno(
                    title, f"The {title} is not installed with this copy of "
                    f"PICA.\n\nOpen it on GitHub instead?"):
                webbrowser.open(web_url)
            return

        win = Toplevel(self.root)
        win.title(f"PICA — {title}")
        win.configure(bg=self.CLR_APP)
        win.geometry("900x680")
        win.transient(self._dialog_master())
        win.bind("<Escape>", lambda _e: win.destroy())

        head = tk.Frame(win, bg=self.CLR_ACCENT)
        head.pack(fill='x')
        tk.Label(head, text=title, bg=self.CLR_ACCENT, fg=self.CLR_TEXT_LIGHT,
                 font=self.FONT_TITLE).pack(side='left', padx=20, pady=12)

        foot = tk.Frame(win, bg=self.CLR_APP)
        foot.pack(side='bottom', fill='x', padx=16, pady=(0, 12))
        ttk.Button(foot, text="Close", style='Aux.TButton',
                   command=win.destroy).pack(side='right')
        ttk.Button(foot, text="Open on GitHub", style='Aux.TButton',
                   command=lambda: webbrowser.open(web_url)).pack(side='right', padx=6)
        ttk.Button(foot, text="Open File Location", style='Aux.TButton',
                   command=lambda: self._open_path(os.path.dirname(os.path.abspath(path)))
                   ).pack(side='right')

        frame = tk.Frame(win, bg=self.CLR_BORDER)
        frame.pack(fill='both', expand=True, padx=16, pady=12)
        txt = tk.Text(frame, wrap='word', bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
                      font=('Segoe UI', self.FONT_SIZE_BASE - 2), bd=0,
                      padx=22, pady=16, spacing1=2, spacing3=2,
                      highlightthickness=0, cursor='arrow')
        sb = ttk.Scrollbar(frame, orient='vertical', command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y', padx=(0, 1), pady=1)
        txt.pack(side='left', fill='both', expand=True, padx=(1, 0), pady=1)
        if path.lower().endswith('.md'):
            self._render_markdown(txt, text)
        else:
            txt.insert('1.0', text, 'mono')
            self._doc_tags(txt)
        txt.configure(state='disabled')
        self._make_copyable(txt)

    def _doc_tags(self, txt):
        base = self.FONT_SIZE_BASE
        txt.tag_configure('h1', font=('Segoe UI', base + 6, 'bold'),
                          foreground=self.CLR_ACCENT, spacing1=14, spacing3=6)
        txt.tag_configure('h2', font=('Segoe UI', base + 3, 'bold'),
                          foreground=self.CLR_ACCENT, spacing1=12, spacing3=4)
        txt.tag_configure('h3', font=('Segoe UI', base, 'bold'),
                          foreground=self.CLR_TEXT, spacing1=8, spacing3=2)
        txt.tag_configure('bold', font=('Segoe UI', base - 2, 'bold'))
        txt.tag_configure('italic', font=('Segoe UI', base - 2, 'italic'))
        txt.tag_configure('code', font=('Consolas', base - 4),
                          background=self.CLR_ACCENT_SOFT)
        txt.tag_configure('mono', font=('Consolas', base - 4))
        txt.tag_configure('block', font=('Consolas', base - 4),
                          background=self.CLR_PANEL, lmargin1=18, lmargin2=18)
        txt.tag_configure('bullet', lmargin1=14, lmargin2=32)
        txt.tag_configure('quote', foreground=self.CLR_TEXT_DIM,
                          lmargin1=18, lmargin2=18)
        txt.tag_configure('link', foreground=self.CLR_ACCENT, underline=True)
        txt.tag_configure('rule', foreground=self.CLR_BORDER)

    _MD_INLINE = re.compile(
        r'(\*\*[^*]+\*\*|`[^`]+`|!?\[[^\]]*\]\([^)]*\)|(?<![\w*])\*[^*\s][^*]*\*(?![\w*]))')

    def _md_inline(self, txt, line, tags=()):
        """Insert one line, styling **bold**, `code` and [links](url)."""
        for part in self._MD_INLINE.split(line):
            if not part:
                continue
            if part.startswith('**') and part.endswith('**'):
                self._md_inline(txt, part[2:-2], tags + ('bold',))
            elif len(part) > 2 and part[0] == '*' and part[-1] == '*':
                self._md_inline(txt, part[1:-1], tags + ('italic',))
            elif part.startswith('`') and part.endswith('`'):
                txt.insert('end', part[1:-1], tags + ('code',))
            elif part.startswith('!['):
                continue                            # images: not shown here
            elif re.fullmatch(r'\[[^\]]*\]\([^)]*\)', part):
                label, url = re.fullmatch(r'\[([^\]]*)\]\(([^)]*)\)', part).groups()
                tag = f"link{txt.index('end')}"
                txt.insert('end', label, tags + ('link', tag))
                if url.startswith('http'):
                    txt.tag_bind(tag, '<Button-1>', lambda _e, u=url: webbrowser.open(u))
                    txt.tag_bind(tag, '<Enter>', lambda _e: txt.configure(cursor='hand2'))
                    txt.tag_bind(tag, '<Leave>', lambda _e: txt.configure(cursor='arrow'))
            else:
                txt.insert('end', part, tags)

    def _render_markdown(self, txt, text):
        """A small Markdown renderer: enough for PICA's own docs."""
        self._doc_tags(txt)
        in_code = False
        in_figure = False
        lines = text.splitlines()
        # YAML front matter (the manual's Sphinx/MyST metadata) is not text.
        if lines and lines[0].strip() == '---':
            for end, l in enumerate(lines[1:], 1):
                if l.strip() == '---':
                    lines = lines[end + 1:]
                    break
        for raw in lines:
            line = raw.rstrip()
            # MyST admonitions (:::{note} ... :::) become a labelled callout;
            # figures are dropped along with their :option: lines.
            m = re.match(r'\s*:{3,}\s*\{([\w-]+)\}', line)
            if m and not in_code:
                if m.group(1) == 'figure':
                    in_figure = True
                else:
                    txt.insert('end', m.group(1).capitalize() + '\n', ('quote', 'bold'))
                continue
            if re.fullmatch(r'\s*:{3,}\s*', line) and not in_code:
                in_figure = False
                continue
            if in_figure or (re.match(r':[\w-]+:', line) and not in_code):
                continue
            if line.lstrip().startswith('```'):
                in_code = not in_code
                continue
            if in_code:
                txt.insert('end', line + '\n', 'block')
                continue
            stripped = line.strip()
            # Bare HTML (badges, centred logos) means nothing in a text view.
            if re.fullmatch(r'<[^>]+>.*', stripped) or stripped.startswith('<!--'):
                text_only = re.sub(r'<[^>]+>', '', stripped).strip()
                if not text_only:
                    continue
                line = stripped = text_only
            m = re.match(r'(#{1,6})\s+(.*)', stripped)
            if m:
                level = min(len(m.group(1)), 3)
                self._md_inline(txt, m.group(2).strip('# '), (f'h{level}',))
                txt.insert('end', '\n')
            elif re.fullmatch(r'(-{3,}|\*{3,}|_{3,})', stripped):
                txt.insert('end', '─' * 60 + '\n', 'rule')
            elif re.match(r'\s*[-*+]\s+', line):
                indent = (len(line) - len(line.lstrip())) // 2
                body = re.sub(r'^\s*[-*+]\s+', '', line)
                txt.insert('end', '    ' * indent + '•  ', 'bullet')
                self._md_inline(txt, body, ('bullet',))
                txt.insert('end', '\n')
            elif stripped.startswith('>'):
                self._md_inline(txt, stripped.lstrip('> '), ('quote',))
                txt.insert('end', '\n')
            elif stripped.startswith('|'):
                if re.fullmatch(r'\|[\s:|-]+\|?', stripped):
                    continue                        # table header rule
                cells = [c.strip() for c in stripped.strip('|').split('|')]
                for n, cell in enumerate(cells):
                    if n:
                        txt.insert('end', '   ·   ', 'rule')
                    self._md_inline(txt, cell, ('bold',) if n == 0 else ())
                txt.insert('end', '\n')
            else:
                self._md_inline(txt, line)
                txt.insert('end', '\n')

    def _make_copyable(self, txt):
        """Read-only Text that still selects, copies and selects-all."""
        def _copy(_e=None):
            try:
                sel = txt.get('sel.first', 'sel.last')
            except tk.TclError:
                return 'break'
            self.root.clipboard_clear()
            self.root.clipboard_append(sel)
            return 'break'

        def _select_all(_e=None):
            txt.tag_add('sel', '1.0', 'end-1c')
            return 'break'
        txt.bind('<Control-c>', _copy)
        txt.bind('<Control-a>', _select_all)
        txt.bind('<Button-1>', lambda _e: txt.focus_set(), add='+')
        menu = tk.Menu(txt, tearoff=0, font=self.FONT_MENU)
        menu.add_command(label="Copy", command=_copy)
        menu.add_command(label="Select All", command=_select_all)
        txt.bind('<Button-3>', lambda e: menu.tk_popup(e.x_root, e.y_root))

    def _copy_to_clipboard(self, text, what, button=None, restore_label=None):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.log(f"Copied {what} to the clipboard.")
        if button is not None:
            pending = getattr(button, '_copy_flash_after', None)
            if pending is not None:
                try:
                    self.root.after_cancel(pending)
                except tk.TclError:
                    pass
                button._copy_flash_after = None
            if restore_label is None:
                orig = getattr(button, '_copy_orig_label', None)
                if orig is None:
                    orig = button.cget('text')
                    button._copy_orig_label = orig

                def get_label(o=orig):
                    return o
            elif callable(restore_label):
                get_label = restore_label
            else:
                def get_label(lbl=restore_label):
                    return lbl
            button.configure(text="Copied")

            def _restore():
                button._copy_flash_after = None
                if button.winfo_exists():
                    button.configure(text=get_label())

            button._copy_flash_after = self.root.after(1400, _restore)

    # ---------------------------------------------------------- about / cite
    def _about_text(self):
        def _ver(mod):
            try:
                return __import__(mod).__version__
            except Exception:
                return "not installed"
        install = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        frozen = " (packaged build)" if getattr(sys, 'frozen', False) else ""
        return "\n".join([
            "PICA — Python Instrument Control & Automation",
            "",
            f"PICA release        {self.RELEASE_VERSION}",
            f"Launcher            v{self.PROGRAM_VERSION}",
            f"DOI                 https://doi.org/{self.CITE_DOI}",
            "License             MIT",
            f"Repository          {self.REPO_URL}",
            "",
            "Development         Prathamesh Deshmukh",
            "Vision & Guidance   Dr. Sudip Mukherjee",
            "Institute           UGC-DAE Consortium for Scientific Research,",
            "                    Mumbai Centre, India",
            "",
            "Environment",
            f"Python              {platform.python_version()}{frozen}",
            f"Tcl/Tk              {tk.TkVersion}",
            f"OS                  {platform.platform()}",
            f"NumPy               {_ver('numpy')}",
            f"Matplotlib          {_ver('matplotlib')}",
            f"PyVISA              {_ver('pyvisa')}",
            f"Installed at        {install}",
        ])

    def _cite_texts(self, record="zenodo"):
        if record not in ("zenodo", "osf"):
            raise ValueError(f"Unknown citation record: {record!r}")
        names = [f"{fam}, " + " ".join(f"{g[0]}." for g in giv.split())
                 for fam, giv in self.CITE_AUTHORS]
        apa_names = ", ".join(names[:-1]) + ", & " + names[-1] if len(names) > 1 else names[0]
        bib_authors = " and ".join(f"{fam}, {giv}" for fam, giv in self.CITE_AUTHORS)
        if record == "osf":
            apa = (f"{apa_names} ({self.CITE_OSF_YEAR}). {self.CITE_OSF_TITLE}. "
                   f"{self.CITE_OSF_PUBLISHER}. https://doi.org/{self.CITE_OSF_DOI}")
            bibtex = "\n".join([
                f"@misc{{{self.CITE_OSF_KEY},",
                f"  author    = {{{bib_authors}}},",
                f"  title     = {{{{{self.CITE_OSF_TITLE}}}}},",
                f"  year      = {{{self.CITE_OSF_YEAR}}},",
                f"  publisher = {{{self.CITE_OSF_PUBLISHER}}},",
                f"  doi       = {{{self.CITE_OSF_DOI}}},",
                f"  url       = {{https://doi.org/{self.CITE_OSF_DOI}}}",
                "}",
            ])
            return apa, bibtex
        apa = (f"{apa_names} ({self.CITE_YEAR}). {self.CITE_TITLE} "
               f"(Version {self.RELEASE_VERSION}) [Computer software]. Zenodo. "
               f"https://doi.org/{self.CITE_DOI}")
        bibtex = "\n".join([
            f"@software{{{self.CITE_KEY},",
            f"  author    = {{{bib_authors}}},",
            f"  title     = {{{{{self.CITE_TITLE}}}}},",
            f"  year      = {{{self.CITE_YEAR}}},",
            f"  version   = {{{self.RELEASE_VERSION}}},",
            "  publisher = {Zenodo},",
            f"  doi       = {{{self.CITE_DOI}}},",
            f"  url       = {{https://doi.org/{self.CITE_DOI}}}",
            "}",
        ])
        return apa, bibtex

    def _cite_methods_text(self, record="zenodo"):
        if record not in ("zenodo", "osf"):
            raise ValueError(f"Unknown citation record: {record!r}")
        surnames = [fam for fam, _ in self.CITE_AUTHORS]
        who = " & ".join(surnames) if len(surnames) == 2 else ", ".join(surnames)
        year = self.CITE_OSF_YEAR if record == "osf" else self.CITE_YEAR
        doi = self.CITE_OSF_DOI if record == "osf" else self.CITE_DOI
        return (f"Measurements were automated using the open-source PICA "
                f"software suite (v{self.RELEASE_VERSION}; {who}, "
                f"{year}, https://doi.org/{doi}).")

    def _save_bibtex(self, bibtex, parent=None, initialfile="pica.bib"):
        chosen = filedialog.asksaveasfilename(
            parent=parent,
            title="Save BibTeX citation",
            initialfile=initialfile,
            defaultextension=".bib",
            filetypes=[("BibTeX file", "*.bib"), ("All files", "*.*")],
        )
        if not chosen:
            return
        try:
            with open(chosen, "w", encoding="utf-8") as fh:
                fh.write(bibtex + "\n")
            self.log(f"Saved BibTeX citation to {chosen}")
        except OSError as e:
            messagebox.showerror("Save failed", f"Could not save {chosen}:\n\n{e}",
                                 parent=parent)

    def _dialog(self, title, subtitle):
        win = Toplevel(self.root)
        win.title(title)
        win.configure(bg=self.CLR_APP)
        win.transient(self._dialog_master())
        win.resizable(False, False)
        win.bind("<Escape>", lambda _e: win.destroy())
        head = tk.Frame(win, bg=self.CLR_ACCENT)
        head.pack(fill='x')
        tk.Label(head, text=title, bg=self.CLR_ACCENT, fg=self.CLR_TEXT_LIGHT,
                 font=self.FONT_TITLE).pack(anchor='w', padx=20, pady=(14, 0))
        sub_lbl = tk.Label(head, text=subtitle, bg=self.CLR_ACCENT,
                           fg=self.CLR_ACCENT_SOFT, font=self.FONT_SMALL)
        sub_lbl.pack(anchor='w', padx=20, pady=(0, 12))
        win._head_frame = head
        win._subtitle_label = sub_lbl
        return win

    def _copy_box(self, parent, text, height, width=74, mono=True):
        # Monospaced blocks (About, BibTeX) keep their lines whole: the box
        # is sized to the longest line rather than wrapping a URL mid-way.
        if mono:
            width = max(width, max(len(ln) for ln in text.splitlines()) + 1)
        box = tk.Text(parent, height=height, width=width,
                      wrap='none' if mono else 'word',
                      bg=self.CLR_PANEL2, fg=self.CLR_TEXT, bd=0, padx=12, pady=10,
                      font=('Consolas', self.FONT_SIZE_BASE - 4) if mono
                      else ('Segoe UI', self.FONT_SIZE_BASE - 3),
                      highlightthickness=1, highlightbackground=self.CLR_BORDER,
                      highlightcolor=self.CLR_ACCENT)
        box.insert('1.0', text)
        box.configure(state='disabled')
        self._make_copyable(box)
        return box

    def show_about(self):
        win = self._dialog("About PICA",
                           f"Release {self.RELEASE_VERSION}  ·  Launcher v{self.PROGRAM_VERSION}")
        info = self._about_text()
        body = tk.Frame(win, bg=self.CLR_APP)
        body.pack(fill='both', expand=True, padx=20, pady=16)
        tk.Label(body, text="Select any text to copy it, or copy it all for a bug report.",
                 bg=self.CLR_APP, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_SMALL).pack(anchor='w', pady=(0, 6))
        self._copy_box(body, info, height=info.count('\n') + 1).pack(fill='both', expand=True)

        foot = tk.Frame(win, bg=self.CLR_APP)
        foot.pack(fill='x', padx=20, pady=(0, 16))
        copy_btn = ttk.Button(foot, text="Copy Info", style='Aux.TButton')
        copy_btn.configure(command=lambda: self._copy_to_clipboard(
            info, "the About information", copy_btn))
        copy_btn.pack(side='left')
        ttk.Button(foot, text="Cite PICA", style='Launch.TButton',
                   command=self.show_cite).pack(side='left', padx=8)
        ttk.Button(foot, text="GitHub", style='Aux.TButton',
                   command=lambda: webbrowser.open(self.REPO_URL)).pack(side='left')
        ttk.Button(foot, text="Close", style='Aux.TButton',
                   command=win.destroy).pack(side='right')

    def show_cite(self):
        if self._cite_win is not None and self._cite_win.winfo_exists():
            self._cite_win.deiconify()
            self._cite_win.lift()
            self._cite_win.focus_force()
            return

        z_apa, z_bib = self._cite_texts("zenodo")
        z_methods = self._cite_methods_text("zenodo")
        o_apa, o_bib = self._cite_texts("osf")
        o_methods = self._cite_methods_text("osf")
        records = {
            "zenodo": {
                "subtitle": (f"Zenodo software record, v{self.RELEASE_VERSION} "
                             "(recommended citation)"),
                "apa": z_apa,
                "bibtex": z_bib,
                "methods": z_methods,
                "doi_url": f"https://doi.org/{self.CITE_DOI}",
                "bib_file": "pica.bib",
            },
            "osf": {
                "subtitle": "OSF preprint (optional alternative, no version number)",
                "apa": o_apa,
                "bibtex": o_bib,
                "methods": o_methods,
                "doi_url": f"https://doi.org/{self.CITE_OSF_DOI}",
                "bib_file": "pica_osf_preprint.bib",
            },
        }
        tabs_meta = (
            ("apa", "APA", "Copy APA", "APA citation",
             "For Word and manuscripts",
             "Paste into Word, Docs, or a reference list."),
            ("bibtex", "BibTeX", "Copy BibTeX", "BibTeX entry",
             "For LaTeX, Zotero, and Mendeley",
             "Paste into a .bib file or import via Save .bib…"),
            ("methods", "Methods", "Copy Methods", "Methods sentence",
             "For Experimental / Methods text",
             "Paste directly into your Methods section."),
        )
        tab_order = [t[0] for t in tabs_meta]
        tab_info = {t[0]: t for t in tabs_meta}
        state = {"record": "zenodo", "tab": "apa"}

        win = self._dialog("Cite PICA", records["zenodo"]["subtitle"])
        win.withdraw()
        self._cite_win = win
        issues_url = f"{self.REPO_URL.split('/tree/')[0]}/issues"

        def _cancel_flash(btn):
            pending = getattr(btn, '_copy_flash_after', None)
            if pending is not None:
                try:
                    self.root.after_cancel(pending)
                except tk.TclError:
                    pass
                btn._copy_flash_after = None

        def _close(_e=None):
            _cancel_flash(copy_btn)
            _cancel_flash(copy_doi_btn)
            self._cite_win = None
            if win.winfo_exists():
                win.destroy()

        def _on_destroy(event):
            if event.widget is win:
                _cancel_flash(copy_btn)
                _cancel_flash(copy_doi_btn)
                if self._cite_win is win:
                    self._cite_win = None

        win.protocol("WM_DELETE_WINDOW", _close)
        win.bind("<Escape>", _close)
        win.bind("<Destroy>", _on_destroy)

        # OSF active banner (created before body so Tab reaches it first in OSF mode)
        osf_banner_wrap = tk.Frame(win, bg=self.CLR_HOVER, bd=0)
        osf_banner = tk.Frame(osf_banner_wrap, bg=self.CLR_SCAN_NEW_BG)
        osf_banner.pack(fill='x', pady=(0, 2))
        tk.Label(
            osf_banner,
            text="Showing the OSF preprint",
            bg=self.CLR_SCAN_NEW_BG,
            fg=self.CLR_SCAN_NEW_FG,
            font=('Segoe UI', self.FONT_SIZE_BASE - 4, 'bold'),
        ).pack(side='left', padx=(20, 10), pady=5)
        osf_banner_btns = tk.Frame(osf_banner, bg=self.CLR_SCAN_NEW_BG)
        osf_banner_btns.pack(side='right', padx=(0, 20), pady=4)
        read_preprint_btn = ttk.Button(
            osf_banner_btns,
            text="Read preprint",
            style='CiteCompactAction.TButton',
            command=lambda: webbrowser.open(self.PREPRINT_URL),
        )
        read_preprint_btn.pack(side='left', padx=(0, 6))
        back_zenodo_btn = ttk.Button(
            osf_banner_btns,
            text="Back to Zenodo",
            style='CiteCompactAction.TButton',
            command=lambda: _set_record("zenodo"),
        )
        back_zenodo_btn.pack(side='left')

        # Main body (created before footer for top-to-bottom Tab traversal)
        body = tk.Frame(win, bg=self.CLR_APP)

        # Tab strip
        tabstrip = tk.Frame(body, bg=self.CLR_APP)
        tabstrip.pack(fill='x')
        tabs_left = tk.Frame(tabstrip, bg=self.CLR_APP)
        tabs_left.pack(side='left')

        tab_buttons = {}
        tab_wraps = {}
        tab_accents = {}
        for key, label, _cbtn, _cname, _tnote, _ahint in tabs_meta:
            wrap = tk.Frame(tabs_left, bg=self.CLR_BORDER_CRISP, bd=0)
            wrap.pack(side='left', padx=(0, 3), anchor='s')
            accent = tk.Frame(wrap, height=3, bg=self.CLR_ACCENT)
            accent.pack(fill='x', padx=1, pady=(1, 0))
            tbtn = ttk.Button(
                wrap,
                text=label,
                style='CiteTab.TButton',
                command=lambda k=key: _set_tab(k),
            )
            tbtn.pack(padx=1, pady=(0, 0))
            tbtn.bind("<Return>", lambda _e, b=tbtn: (b.invoke(), "break")[1])
            tab_buttons[key] = tbtn
            tab_wraps[key] = wrap
            tab_accents[key] = accent

        tab_note_lbl = tk.Label(
            tabstrip,
            text="",
            bg=self.CLR_APP,
            fg=self.CLR_TEXT_ON_APP,
            font=('Segoe UI', self.FONT_SIZE_BASE - 4),
        )
        tab_note_lbl.pack(side='right', anchor='s', pady=(0, 4))

        # Card holding the single fixed-size citation text box and actions
        card_border = tk.Frame(body, bg=self.CLR_BORDER_CRISP, bd=0)
        card_border.pack(fill='x')
        card = tk.Frame(card_border, bg=self.CLR_PANEL, padx=11, pady=9)
        card.pack(fill='both', expand=True, padx=1, pady=1)

        prose_font = ('Segoe UI', self.FONT_SIZE_BASE - 4)
        mono_font = ('Consolas', self.FONT_SIZE_BASE - 5)
        mono_metrics = font.Font(root=self.root, font=mono_font)
        char_w = max(1, mono_metrics.measure("0"))
        line_h = max(1, mono_metrics.metrics("linespace"))
        box_cols = 94
        box_padx = 10
        box_pady = 7
        inner_px_w = box_cols * char_w

        def _wrapped_lines(text):
            total = 0
            for raw in text.splitlines():
                if not raw or mono_metrics.measure(raw) <= inner_px_w:
                    total += 1
                    continue
                cur = ""
                for tok in re.findall(r'\S+\s*|\s+', raw):
                    cand = cur + tok
                    if cur and mono_metrics.measure(cand.rstrip()) > inner_px_w:
                        total += 1
                        cur = tok.lstrip()
                    else:
                        cur = cand
                if cur:
                    total += 1
            return total

        bib_lines = max(_wrapped_lines(z_bib), _wrapped_lines(o_bib))
        box_px_w = inner_px_w + 2 * box_padx + 4
        box_px_h = bib_lines * line_h + 2 * box_pady + 4

        box_holder = tk.Frame(
            card,
            width=box_px_w,
            height=box_px_h,
            bg=self.CLR_PANEL2,
            bd=0,
        )
        box_holder.pack(fill='x')
        box_holder.pack_propagate(False)

        box = tk.Text(
            box_holder,
            wrap='word',
            bg=self.CLR_PANEL2,
            fg=self.CLR_TEXT,
            bd=0,
            padx=box_padx,
            pady=box_pady,
            font=prose_font,
            highlightthickness=1,
            highlightbackground=self.CLR_BORDER,
            highlightcolor=self.CLR_HOVER,
            takefocus=1,
        )
        box.pack(fill='both', expand=True)
        self._make_copyable(box)
        box.bind("<Tab>", lambda e: (e.widget.tk_focusNext().focus_set(), "break")[1])
        box.bind("<Shift-Tab>", lambda e: (e.widget.tk_focusPrev().focus_set(), "break")[1])

        actions = tk.Frame(card, bg=self.CLR_PANEL)
        actions.pack(fill='x', pady=(8, 0))

        def _copy_active():
            rec = records[state["record"]]
            tkey = state["tab"]
            _k, _lbl, _cbtn, cname, _tn, _ah = tab_info[tkey]
            self._copy_to_clipboard(
                rec[tkey],
                cname,
                copy_btn,
                restore_label=lambda: tab_info[state["tab"]][2],
            )

        copy_btn = ttk.Button(
            actions,
            text="Copy APA",
            width=13,
            style='CitePrimary.TButton',
            command=_copy_active,
        )
        copy_btn.pack(side='left', padx=(0, 8))

        def _save_active_bib():
            rec = records[state["record"]]
            self._save_bibtex(rec["bibtex"], win, initialfile=rec["bib_file"])

        save_btn = ttk.Button(
            actions,
            text="Save .bib…",
            style='CiteAction.TButton',
            command=_save_active_bib,
        )
        save_btn.pack(side='left')

        action_hint_lbl = tk.Label(
            actions,
            text="",
            bg=self.CLR_PANEL,
            fg=self.CLR_TEXT_DIM,
            font=('Segoe UI', self.FONT_SIZE_BASE - 4),
        )
        action_hint_lbl.pack(side='right', padx=(12, 0))

        # DOI bar
        doi_border = tk.Frame(body, bg=self.CLR_BORDER_CRISP, bd=0)
        doi_border.pack(fill='x', pady=(8, 0))
        doi_bar = tk.Frame(doi_border, bg=self.CLR_PANEL, padx=10, pady=5)
        doi_bar.pack(fill='both', expand=True, padx=1, pady=1)

        tk.Label(
            doi_bar,
            text="DOI",
            bg=self.CLR_PANEL,
            fg=self.CLR_HOVER,
            font=self.FONT_LABEL,
        ).pack(side='left', padx=(0, 8))

        doi_var = tk.StringVar(value=records["zenodo"]["doi_url"])
        doi_entry = tk.Entry(
            doi_bar,
            textvariable=doi_var,
            state='readonly',
            readonlybackground=self.CLR_PANEL2,
            fg=self.CLR_TEXT,
            font=('Consolas', self.FONT_SIZE_BASE - 5),
            bd=0,
            highlightthickness=1,
            highlightbackground=self.CLR_BORDER,
            highlightcolor=self.CLR_HOVER,
            takefocus=1,
        )
        doi_entry.pack(side='left', fill='x', expand=True, ipady=3, padx=(0, 8))
        doi_entry.bind("<Control-a>",
                       lambda e: (e.widget.selection_range(0, 'end'), "break")[1])

        copy_doi_btn = ttk.Button(
            doi_bar,
            text="Copy DOI",
            width=9,
            style='CiteCompactAction.TButton',
            command=lambda: self._copy_to_clipboard(
                records[state["record"]]["doi_url"],
                "DOI",
                copy_doi_btn,
                restore_label="Copy DOI",
            ),
        )
        copy_doi_btn.pack(side='left', padx=(0, 6))

        open_doi_btn = ttk.Button(
            doi_bar,
            text="Open DOI",
            style='CiteCompactAux.TButton',
            command=lambda: webbrowser.open(records[state["record"]]["doi_url"]),
        )
        open_doi_btn.pack(side='left')

        # Quiet OSF preprint switch row (shown only in Zenodo mode)
        osf_link_row = tk.Frame(body, bg=self.CLR_APP)
        osf_link_btn = tk.Button(
            osf_link_row,
            text="Cite the OSF preprint instead",
            command=lambda: _set_record("osf"),
            relief='flat',
            bd=0,
            padx=2,
            pady=1,
            bg=self.CLR_APP,
            activebackground=self.CLR_APP,
            fg=self.CLR_TEXT,
            activeforeground=self.CLR_META_FG,
            font=('Segoe UI', self.FONT_SIZE_BASE - 4, 'underline'),
            cursor='hand2',
            takefocus=1,
            highlightthickness=1,
            highlightbackground=self.CLR_APP,
            highlightcolor=self.CLR_HOVER,
        )
        osf_link_btn.pack(side='left')
        osf_link_btn.bind("<Enter>", lambda _e: osf_link_btn.configure(fg=self.CLR_META_FG))
        osf_link_btn.bind("<Leave>", lambda _e: osf_link_btn.configure(fg=self.CLR_TEXT))
        osf_link_btn.bind("<Return>", lambda _e: (osf_link_btn.invoke(), "break")[1])

        # Footer (created after body for Tab order, packed bottom before body)
        foot_wrap = tk.Frame(win, bg=self.CLR_APP)
        tk.Frame(foot_wrap, height=1, bg=self.CLR_BORDER_CRISP).pack(fill='x')
        foot = tk.Frame(foot_wrap, bg=self.CLR_APP)
        foot.pack(fill='x', padx=20, pady=(8, 11))

        list_paper_btn = ttk.Button(
            foot,
            text="List My Paper…",
            style='CiteAux.TButton',
            command=lambda: webbrowser.open(issues_url),
        )
        list_paper_btn.pack(side='left', padx=(0, 10))
        tk.Label(
            foot,
            text="Published with PICA? Add it to our docs list.",
            bg=self.CLR_APP,
            fg=self.CLR_TEXT_ON_APP,
            font=('Segoe UI', self.FONT_SIZE_BASE - 4),
        ).pack(side='left')
        close_btn = ttk.Button(
            foot,
            text="Close",
            style='CiteAux.TButton',
            command=_close,
        )
        close_btn.pack(side='right')

        for b in (read_preprint_btn, back_zenodo_btn, copy_btn, save_btn,
                  copy_doi_btn, open_doi_btn, list_paper_btn, close_btn):
            b.bind("<Return>", lambda _e, btn=b: (btn.invoke(), "break")[1])

        foot_wrap.pack(side='bottom', fill='x')
        body.pack(side='top', fill='both', expand=True, padx=20, pady=(10, 8))

        def _render():
            rec = records[state["record"]]
            tkey = state["tab"]
            _k, _lbl, cbtn_lbl, _cname, tnote, ahint = tab_info[tkey]

            win._subtitle_label.configure(text=rec["subtitle"])
            if state["record"] == "osf":
                if not osf_banner_wrap.winfo_manager():
                    osf_banner_wrap.pack(fill='x', after=win._head_frame)
                if osf_link_row.winfo_manager():
                    osf_link_row.pack_forget()
            else:
                if osf_banner_wrap.winfo_manager():
                    osf_banner_wrap.pack_forget()
                if not osf_link_row.winfo_manager():
                    osf_link_row.pack(fill='x', pady=(8, 0))

            for key in tab_order:
                active = key == tkey
                tab_buttons[key].configure(
                    style='CiteTabActive.TButton' if active else 'CiteTab.TButton'
                )
                tab_accents[key].configure(
                    bg=self.CLR_ACCENT if active else '#D9CFC4'
                )
                tab_wraps[key].pack_configure(pady=(0, 0) if active else (2, 0))

            box.configure(state='normal',
                          font=mono_font if tkey == "bibtex" else prose_font)
            box.delete('1.0', 'end')
            box.insert('1.0', rec[tkey])
            box.yview_moveto(0.0)
            box.configure(state='disabled')

            doi_var.set(rec["doi_url"])
            tab_note_lbl.configure(text=tnote)
            action_hint_lbl.configure(text=ahint)
            _cancel_flash(copy_btn)
            copy_btn.configure(text=cbtn_lbl)

        def _set_tab(tab_key):
            state["tab"] = tab_key
            _render()

        def _set_record(rec_key):
            state["record"] = rec_key
            _cancel_flash(copy_doi_btn)
            copy_doi_btn.configure(text="Copy DOI")
            _render()

        def _step_tab(delta):
            focused = win.focus_get()
            if isinstance(focused, (tk.Text, tk.Entry)):
                return None
            idx = tab_order.index(state["tab"])
            new_tab = tab_order[(idx + delta) % len(tab_order)]
            _set_tab(new_tab)
            if focused in tab_buttons.values():
                tab_buttons[new_tab].focus_set()
            return "break"

        win.bind("<Left>", lambda _e: _step_tab(-1))
        win.bind("<Right>", lambda _e: _step_tab(1))

        # Measure required size across both records and all tabs so the window
        # never resizes when switching tabs or between Zenodo and OSF.
        req_w = 0
        req_h = 0
        for rec_key in ("osf", "zenodo"):
            state["record"] = rec_key
            for tkey in tab_order:
                state["tab"] = tkey
                _render()
                win.update_idletasks()
                req_w = max(req_w, win.winfo_reqwidth())
                req_h = max(req_h, win.winfo_reqheight())

        state["record"] = "zenodo"
        state["tab"] = "apa"
        _render()
        win.update_idletasks()
        win.geometry(f"{req_w}x{req_h}")
        win.minsize(req_w, req_h)
        win.maxsize(req_w, req_h)
        win.deiconify()
        win.lift()
        win.focus_set()

    # ------------------------------------------------------------- helpers
    def _open_path(self, path):
        abs_path = os.path.abspath(path)
        if not os.path.exists(abs_path):
            self.log(f"ERROR: Path not found: {abs_path}")
            messagebox.showwarning("Not Found", f"Path does not exist:\n\n{abs_path}")
            return
        try:
            if platform.system() == "Windows":
                os.startfile(abs_path)
            elif platform.system() == "Darwin":
                subprocess.run(['open', abs_path], check=True)
            else:
                subprocess.run(['xdg-open', abs_path], check=True)
        except Exception as e:
            messagebox.showerror("Error", f"Could not open:\n{path}\n\n{e}")

    def log(self, message):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}\n"
        self._log_lines.append(line)
        for widget in list(self._consoles):
            try:
                widget.config(state='normal')
                widget.insert('end', line)
                widget.see('end')
                widget.config(state='disabled')
            except tk.TclError:
                # Its window was closed; the line is still in the buffer.
                self._consoles.remove(widget)
        stripped = line.strip()
        for strip in list(self._strips):
            ticker = strip.get('log_ticker')
            if ticker is not None:
                try:
                    ticker.configure(text=stripped)
                except tk.TclError:
                    pass

    def _make_console(self, parent, height=10):
        """Build a console view, fill it from the log, and keep it fed."""
        widget = scrolledtext.ScrolledText(
            parent, state='disabled', bg=self.CLR_PANEL2, fg=self.CLR_TEXT_DIM,
            font=self.FONT_MONO, wrap='word', bd=0, relief='flat',
            height=height, width=1)
        widget.config(state='normal')
        widget.insert('end', "".join(self._log_lines))
        widget.see('end')
        widget.config(state='disabled')
        self._consoles.append(widget)
        return widget

    def open_console(self):
        """Show the console in a window of its own (Quick Select route)."""
        if self._console_win is not None and self._console_win.winfo_exists():
            self._console_win.deiconify()
            self._console_win.lift()
            self._console_win.focus_force()
            return
        win = Toplevel(self.root)
        win.title("PICA — Console")
        win.configure(bg=self.CLR_APP)
        win.geometry("760x420")
        win.protocol("WM_DELETE_WINDOW", self._close_console)
        self._console_win = win

        head = tk.Frame(win, bg=self.CLR_APP)
        head.pack(fill='x', padx=16, pady=(12, 6))
        tk.Label(head, text="Console", bg=self.CLR_APP, fg=self.CLR_ACCENT,
                 font=self.FONT_TITLE).pack(side='left')
        tk.Label(head, text="Everything this launcher has done, oldest first.",
                 bg=self.CLR_APP, fg=self.CLR_TEXT_DIM,
                 font=self.FONT_SMALL).pack(side='left', padx=(12, 0))

        body = tk.Frame(win, bg=self.CLR_PANEL, highlightthickness=1,
                        highlightbackground=self.CLR_BORDER,
                        highlightcolor=self.CLR_BORDER, takefocus=0)
        body.pack(fill='both', expand=True, padx=16, pady=(0, 14))
        self._make_console(body, height=18).pack(fill='both', expand=True,
                                                 padx=1, pady=1)

    def _close_console(self):
        if self._console_win is not None:
            self._console_win.destroy()
        self._console_win = None


def main(advanced=False):
    """Run launcher v2 on Quick Select (python -m pica.main_v2,
    run_pica_v2.py). advanced=True opens Advanced Options alone, the main
    window hidden until Home brings it up (see start_in_advanced)."""
    # pica-gui (a console script) calls this directly, skipping the
    # __main__ block below: force spawn here too, so a launched module never
    # forks a process that already holds a Tk interpreter (Linux defaults
    # to fork; Windows already spawns).
    try:
        multiprocessing.set_start_method('spawn', force=True)
    except RuntimeError:
        pass
    use_pica_icon()
    optimize_tk_responsiveness()
    root = tk.Tk()
    app = PICALauncherV2(root)
    if advanced:
        app.start_in_advanced()
    global _warm_spare, _warm_spare_root
    if warm_spare_enabled():
        _warm_spare, _warm_spare_root = WarmSpare(), root
        root.after(WARM_SPARE_FIRST_MS, _warm_spare.start)
    try:
        root.mainloop()
    finally:
        if _warm_spare is not None:
            _warm_spare.shutdown()
        _warm_spare_root = None



def main_advanced():
    """The pica-gui entry point: launcher v2 as Advanced Options alone."""
    main(advanced=True)


if __name__ == '__main__':
    multiprocessing.set_start_method('spawn', force=True)
    multiprocessing.freeze_support()
    main(advanced=_parse_launch_mode(default_advanced=False))
