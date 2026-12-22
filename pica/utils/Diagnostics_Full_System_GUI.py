#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===============================================================================
 PROGRAM:      Full System Diagnostics
 VERSION:      1.0
 DATE:         23 Dec 2026

 PURPOSE:
   Guided, step-by-step all-in-one diagnostic suite for PICA. Runs all five
   non-instrument-specific PICA diagnostic modules sequentially — one step at
   a time (click Next between steps) or all remaining steps in sequence —
   and merges every finding into one complete context report that can be
   copied or saved as plain text (.txt) or structured JSON (.json):

     1. Python Environment Diagnostics  (Diagnostics_Python_Env_GUI.py)
     2. System and Driver Diagnostics   (Diagnostics_System_Info_GUI.py)
     3. Communication Interface Diag.   (Diagnostics_Comms_Interfaces_GUI.py)
     4. Connected Devices and Drivers   (Diagnostics_Connected_Devices_GUI.py)
     5. VISA Instrument Scanner         (VISA_Instrument_Scanner_GUI.py)
     6. Complete Report & Export        (merged executive summary + TXT/JSON)

   Reuses the five sibling diagnostic engines directly (loaded from the same
   pica/utils/ directory without pica.* cross-imports so the file stays
   self-contained and portable). Any improvement to an individual diagnostic
   flows straight into this combined suite.

 READ-ONLY:
   Steps 1–4 are read-only and open no instruments or serial ports: nothing
   is installed, modified, enabled, disabled, rescanned, or written. When
   launched with --measurement-active, VISA resource enumeration in Steps 1
   and 3 is also unticked by default.
   Step 5 (VISA Instrument Scanner) performs a read-only *IDN? bus scan
   respecting configured protected GPIB addresses, skipping secondary GPIB
   addresses and serial (ASRL) ports by default, asks for confirmation if a
   measurement is active, and can be skipped with one click.
   The only files ever written are the .txt / .json reports you explicitly
   ask to save.

 DEPENDENCIES:
   Standard library and Tkinter only. Optional libraries (pyvisa, psutil,
   etc.) are handled defensively by the sibling diagnostic engines.
===============================================================================
"""

import argparse
import importlib.util
import json
import math
import multiprocessing
import os
import platform
import queue
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
from datetime import datetime
from tkinter import filedialog, messagebox, scrolledtext, ttk


PROGRAM_NAME = "Full System Diagnostics"
PROGRAM_VERSION = "1.0"
REPORT_SCHEMA_VERSION = "1.0"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SEPARATOR = "-" * 74
BANNER_RULE = "=" * 74
SUMMARY_STEP_ID = "summary"


# ===============================================================================
# STEP CATALOGUE
# ===============================================================================
# Ordered from the Python environment down through OS/drivers, interfaces,
# connected hardware devices, and finally the live read-only VISA bus scan.
# Fallback section lists match each sibling's DEEP_SECTIONS so startup stays
# instant and resilient even if a sibling file is temporarily absent.

DIAGNOSTIC_STEPS = [
    {
        "id": "python_env",
        "number": 1,
        "short_title": "1. Python Env",
        "title": "Python Environment Diagnostics",
        "module_file": "Diagnostics_Python_Env_GUI.py",
        "kind": "survey",
        "safety_badge": "read-only · touches no hardware",
        "what": (
            "Checks the Python interpreter underneath PICA (version, 32- or "
            "64-bit build, virtual environment), verifies every required and "
            "optional package against PICA's minimums, inspects Tk/Tcl and "
            "the resolved VISA backend, and detects whether an installed "
            "pica_suite is shadowing this repository."
        ),
        "what_it_runs": (
            "Always runs: Python interpreter + OS summary and the required / "
            "optional package version table, plus the extra sections selected "
            "below."
        ),
        "fallback_sections": [
            ("tkinter", "Tk / Tcl version and what the GUIs will look like",
             "instant", True),
            ("visa", "VISA layer: which backend Python would actually use",
             "~1 s", True),
            ("shadow", "Whether an installed pica_suite is shadowing this repo",
             "instant", True),
            ("paths", "Full sys.path, in order", "instant", False),
            ("inventory", "Every installed distribution and its version",
             "~1 s", False),
            ("resources", "List VISA addresses (enumerate only -- opens nothing)",
             "~2 s", False),
        ],
    },
    {
        "id": "system_info",
        "number": 2,
        "short_title": "2. System & Drivers",
        "title": "System and Driver Diagnostics",
        "module_file": "Diagnostics_System_Info_GUI.py",
        "kind": "survey",
        "safety_badge": "read-only · touches no hardware",
        "what": (
            "Inspects the host computer and the instrument-control software "
            "installed on it: NI-488.2, NI-VISA, Keysight IO Libraries, IVI, "
            "the actual driver DLLs on disk (path, date, version, and 32/64-bit "
            "PE header), whether THIS Python can load each DLL, environment "
            "variables / PATH order, and free disk space."
        ),
        "what_it_runs": (
            "Always runs: host hardware & Python bitness summary, plus the "
            "driver and system sections selected below. Registry keys are "
            "opened read-only; no bus is touched."
        ),
        "fallback_sections": [
            ("registry", "Versions the installers registered", "instant", True),
            ("dlls", "Driver DLLs on disk: path, date, 32/64-bit", "~1 s", True),
            ("loadable", "Whether THIS Python can load each driver DLL",
             "~2 s", True),
            ("software", "Instrument-control software in the uninstall list",
             "~3 s", False),
            ("environment", "Environment variables and PATH, entry by entry",
             "instant", False),
            ("storage", "Disk space where data is written", "instant", False),
        ],
    },
    {
        "id": "comms_interfaces",
        "number": 3,
        "short_title": "3. Comm. Interfaces",
        "title": "Communication Interface Diagnostics",
        "module_file": "Diagnostics_Comms_Interfaces_GUI.py",
        "kind": "survey",
        "safety_badge": "read-only · opens no instruments or ports",
        "what": (
            "Checks the communication interfaces one layer below the "
            "instruments: which VISA backend loads and every address it "
            "enumerates, PCI/PCIe and USB-GPIB adapters and services, serial / "
            "USB-serial ports (never opened so DTR cannot reset a gauge), USB "
            "2/3 host controllers, and network subnets for LAN instruments."
        ),
        "what_it_runs": (
            "Always runs: machine summary, plus the interface sections "
            "selected below. No instrument or serial port is opened and no "
            "*IDN? is sent. (VISA enumeration is unticked automatically when "
            "a measurement is active.)"
        ),
        "fallback_sections": [
            ("visa", "VISA layer: which backend, and every address it enumerates",
             "~2 s", True),
            ("gpib", "GPIB boards and adapters Windows knows about",
             "~1 s", True),
            ("serial", "Serial and USB-serial ports (never opened)",
             "instant", True),
            ("usb", "USB devices and whether the controllers are USB 2 or 3",
             "~2 s", False),
            ("network", "Network interfaces LAN instruments live on",
             "~1 s", False),
        ],
    },
    {
        "id": "connected_devices",
        "number": 4,
        "short_title": "4. Connected Devices",
        "title": "Connected Devices and Drivers",
        "module_file": "Diagnostics_Connected_Devices_GUI.py",
        "kind": "connected_devices",
        "safety_badge": "read-only · query calls only",
        "what": (
            "Asks Windows Plug and Play about every connected device: whether "
            "it is present right now, whether a driver is running, Device "
            "Manager error codes (e.g. Code 28 missing driver, Code 43 USB "
            "fault), COM port ownership, previously seen instrument USB "
            "devices, installed third-party driver packages (FTDI, NI, "
            "Keysight), and LAN neighbours already in the ARP cache."
        ),
        "what_it_runs": (
            "Always runs: machine summary and device-change comparison, plus "
            "the device sections selected below. To find a device that does "
            "not show up: unplug it, click 'Run This Step', plug it in, wait "
            "10 s, and click 'Re-run This Step' to see exactly what arrived."
        ),
        "fallback_sections": [
            ("attention", "Devices Windows reports a problem with (any kind)",
             "~1 s", True),
            ("usb", "USB devices connected now, with their drivers",
             "~1 s", True),
            ("ports", "Serial (COM) ports and the device that owns each",
             "instant", True),
            ("history", "Instrument USB devices seen before but not connected now",
             "~1 s", True),
            ("drivers", "Third-party driver packages installed (FTDI, NI, ...)",
             "~2 s", True),
            ("network", "Network adapters and LAN neighbours Windows already knows",
             "instant", True),
        ],
    },
    {
        "id": "visa_scanner",
        "number": 5,
        "short_title": "5. VISA Bus Scan",
        "title": "VISA Instrument Scanner",
        "module_file": "VISA_Instrument_Scanner_GUI.py",
        "kind": "visa_scan",
        "safety_badge": "read-only *IDN? · skips ASRL & secondary",
        "what": (
            "Enumerates VISA resources and sends read-only *IDN? queries to "
            "identify connected lab instruments (Lakeshore, Keithley, "
            "Keysight, Cryo-con, Novocontrol, SR830, Tektronix). Configured "
            "protected GPIB addresses are never opened; secondary GPIB "
            "addresses and serial (ASRL) ports are skipped by default."
        ),
        "what_it_runs": (
            "Sends read-only *IDN? to probeable VISA addresses (GPIB / USB / "
            "TCPIP) and optionally reads one read-only temperature / pressure "
            "snapshot. Skip this step if a measurement is currently active."
        ),
        "fallback_sections": [],
    },
]

STEP_BY_ID = {step["id"]: step for step in DIAGNOSTIC_STEPS}
STEP_ORDER = [step["id"] for step in DIAGNOSTIC_STEPS]

DEFAULT_VISA_OPTIONS = {
    "skip_secondary": True,
    "skip_asrl": True,
    "read_tp": True,
    "timeout_ms": 900,
}

_SIBLING_CACHE = {}
_SIBLING_LOCK = threading.Lock()


class _StepCancelled(Exception):
    """Internal signal raised from emit() when cancel_event fires mid-step."""


# ===============================================================================
# SIBLING LOADER & MACHINE CONTEXT (NO pica.* CROSS-IMPORTS)
# ===============================================================================

def load_sibling_module(filename, script_dir=None, cache=None):
    """Load one sibling diagnostic script from pica/utils/ by file path.

    Thread-safe and uses importlib.util.spec_from_file_location so this file
    stays self-contained (no `from pica...` / `import pica.*` cross-imports)
    while still reusing each diagnostic's authoritative headless engine.
    """
    base_dir = script_dir or SCRIPT_DIR
    path = os.path.join(base_dir, filename)
    store = _SIBLING_CACHE if cache is None else cache
    cache_key = os.path.normcase(os.path.abspath(path))

    with _SIBLING_LOCK:
        if cache_key in store:
            return store[cache_key]
        if not os.path.isfile(path):
            raise FileNotFoundError(
                f"Sibling diagnostic module not found: {path}"
            )
        alias = f"_pica_full_diag_sibling_{os.path.splitext(filename)[0]}"
        spec = importlib.util.spec_from_file_location(alias, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not create module spec for {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[alias] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(alias, None)
            raise
        store[cache_key] = module
        return module


def get_step_sections(step_id, module_loader=None):
    """Return [(key, label, cost, default), ...] for one survey step."""
    step = STEP_BY_ID[step_id]
    if step["kind"] == "visa_scan":
        return []
    loader = module_loader or load_sibling_module
    try:
        mod = loader(step["module_file"])
        sections = getattr(mod, "DEEP_SECTIONS", None)
        if sections:
            return list(sections)
    except Exception:
        pass
    return list(step["fallback_sections"])


def get_default_step_options(step_id, module_loader=None, measurement_active=False):
    """Return the default options dict/set for one diagnostic step."""
    step = STEP_BY_ID[step_id]
    if step["kind"] == "visa_scan":
        return dict(DEFAULT_VISA_OPTIONS)
    sections = get_step_sections(step_id, module_loader=module_loader)
    selected = {key for key, _label, _cost, default in sections if default}
    if measurement_active:
        if step_id == "python_env":
            selected.discard("resources")
        elif step_id == "comms_interfaces":
            selected.discard("visa")
    return selected


def get_all_step_options(step_id, module_loader=None, measurement_active=False):
    """Return options with every section enabled for comprehensive context."""
    step = STEP_BY_ID[step_id]
    if step["kind"] == "visa_scan":
        return dict(DEFAULT_VISA_OPTIONS)
    sections = get_step_sections(step_id, module_loader=module_loader)
    selected = {key for key, _label, _cost, _default in sections}
    if measurement_active:
        if step_id == "python_env":
            selected.discard("resources")
        elif step_id == "comms_interfaces":
            selected.discard("visa")
    return selected


def get_protected_gpib_addresses(module_loader=None):
    """Read configured protected GPIB primary addresses via the scanner module."""
    loader = module_loader or load_sibling_module
    try:
        mod = loader(STEP_BY_ID["visa_scanner"]["module_file"])
        fn = getattr(mod, "load_protected_addresses", None)
        if callable(fn):
            return sorted(fn())
    except Exception:
        pass
    return []


def _detect_pica_info():
    """Return (version, pica_file) preferring the repo sibling pica/__init__.py.

    Reading the sibling file first avoids reporting a stale site-packages
    pica_suite version when this script is launched standalone.
    """
    sibling_init = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "__init__.py"))
    repo_version = None
    if os.path.isfile(sibling_init):
        try:
            with open(sibling_init, "r", encoding="utf-8") as fh:
                head = fh.read(4096)
            match = re.search(
                r'^\s*__version__\s*=\s*["\']([^"\']+)["\']', head, re.MULTILINE
            )
            if match:
                repo_version = match.group(1)
        except OSError:
            pass

    imported_version = None
    imported_file = None
    try:
        import pica
        imported_version = getattr(pica, "__version__", None)
        imported_file = getattr(pica, "__file__", None)
        if imported_file:
            imported_file = os.path.abspath(imported_file)
    except Exception:
        pass

    version = str(repo_version or imported_version or "unknown")
    source_file = imported_file or (
        sibling_init if os.path.isfile(sibling_init) else None
    )
    return version, source_file


def get_machine_context(measurement_active=False):
    """Small, read-only metadata snapshot shared by TXT and JSON reports."""
    bits = struct.calcsize("P") * 8
    now = datetime.now()
    pica_version, pica_file = _detect_pica_info()
    return {
        "program": PROGRAM_NAME,
        "program_version": PROGRAM_VERSION,
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": now.isoformat(timespec="seconds"),
        "generated_human": now.strftime("%d %b %Y  %H:%M:%S"),
        "hostname": socket.gethostname(),
        "os_system": platform.system(),
        "os_release": platform.release(),
        "os_platform": platform.platform(),
        "os_arch": platform.architecture()[0],
        "python_version": platform.python_version(),
        "python_bits": bits,
        "python_executable": sys.executable,
        "pica_version": pica_version,
        "pica_file": pica_file,
        "measurement_active": bool(measurement_active),
    }


# ===============================================================================
# HEADLESS STEP RUNNER & SUITE ORCHESTRATOR (NO TK)
# ===============================================================================

def _safe_emit(emit, line):
    if emit is not None:
        emit(str(line))


def _format_visa_progress_event(event):
    """Convert one VISA scanner progress event into a live console line."""
    etype = event.get("type")
    if etype == "start":
        total = event.get("total", 0)
        sec_skip = event.get("secondary_skipped", 0)
        prot = event.get("protected") or []
        parts = [f"Enumerated {total} VISA resource(s) to inspect."]
        if sec_skip:
            parts.append(f"Filtered {sec_skip} secondary GPIB address(es).")
        if prot:
            parts.append(
                "Protected GPIB addresses (never opened): "
                + ", ".join(str(a) for a in prot)
            )
        else:
            parts.append(
                "Protected GPIB addresses: none configured "
                "(every probeable GPIB address will be queried)."
            )
        return "  " + "  ".join(parts)
    if etype == "row":
        idx = event.get("index", 0)
        total = event.get("total", 0)
        res = event.get("resource", "")
        name = event.get("name") or "-"
        status = event.get("status") or ""
        reply = event.get("reply") or ""
        ms = event.get("elapsed_ms")
        t_txt = f" ({ms:.0f} ms)" if isinstance(ms, (int, float)) else ""
        return f"  [{idx}/{total}] {res:<26} {name:<22} [{status}] {reply}{t_txt}"
    if etype == "tp_pending":
        return "  Reading optional read-only temperature / pressure snapshot..."
    return None


def _run_visa_scan_step(mod, options, emit, cancel_event=None):
    """Execute VISA_Instrument_Scanner_GUI.scan_instruments and format output."""
    opts = dict(DEFAULT_VISA_OPTIONS)
    if isinstance(options, dict):
        opts.update(options)

    skip_secondary = bool(opts.get("skip_secondary", True))
    skip_asrl = bool(opts.get("skip_asrl", True))
    read_tp = bool(opts.get("read_tp", True))
    try:
        timeout_ms = max(100, min(30000, int(opts.get("timeout_ms", 900))))
    except (TypeError, ValueError):
        timeout_ms = 900

    emit("VISA Instrument Scanner (Read-Only Bus Scan)")
    emit(datetime.now().strftime("Run %d %b %Y  %H:%M:%S"))
    emit(
        f"Options: skip_secondary={skip_secondary}, skip_asrl={skip_asrl}, "
        f"read_tp={read_tp}, timeout_ms={timeout_ms}"
    )
    emit("")

    def on_progress(event):
        if isinstance(event, dict):
            msg = _format_visa_progress_event(event)
            if msg:
                emit(msg)

    scan_kwargs = {
        "progress": on_progress,
        "skip_secondary": skip_secondary,
        "skip_asrl": skip_asrl,
        "timeout_ms": timeout_ms,
        "read_tp": read_tp,
        "cancel_event": cancel_event,
    }
    if "rm_factory" in opts and opts["rm_factory"] is not None:
        scan_kwargs["rm_factory"] = opts["rm_factory"]
    if "skip_addresses" in opts and opts["skip_addresses"] is not None:
        scan_kwargs["skip_addresses"] = opts["skip_addresses"]
    else:
        prot_loader = getattr(mod, "load_protected_addresses", None)
        if callable(prot_loader):
            scan_kwargs["protected_provider"] = prot_loader
    if "gauge" in opts and opts["gauge"] is not None:
        scan_kwargs["gauge"] = opts["gauge"]
    if "protected_path" in opts and opts["protected_path"] is not None:
        scan_kwargs["protected_path"] = opts["protected_path"]

    result = mod.scan_instruments(**scan_kwargs)

    emit("")
    table_fn = getattr(mod, "format_scan_table", None)
    if callable(table_fn):
        for line in table_fn(result).splitlines():
            emit(line)
    emit("")

    problems = []
    warnings = []
    detected_raw = dict(result.get("detected") or {})
    detected_found = {name: res for name, res in detected_raw.items() if res}
    unknown_map = dict(result.get("unknown") or {})
    rows = list(result.get("rows") or [])
    no_reply_addrs = [
        str(row.get("resource", ""))
        for row in rows
        if row.get("status") == "no_reply" and row.get("resource")
    ]

    if result.get("error"):
        problems.append(f"VISA scan error: {result['error']}")
    else:
        resources = list(result.get("resources") or [])
        cancelled = bool(result.get("cancelled"))
        if cancelled:
            warnings.append("VISA bus scan was cancelled before completion.")
        elif not resources:
            warnings.append(
                "No VISA resources were listed on this machine. Check GPIB "
                "drivers, cables, or instrument power."
            )
        elif not detected_found and not unknown_map:
            warnings.append(
                f"{len(resources)} VISA resource(s) were listed, but none "
                "answered *IDN? (all silent, skipped, or protected)."
            )
        elif no_reply_addrs:
            warnings.append(
                f"{len(no_reply_addrs)} address(es) did not answer *IDN?: "
                + ", ".join(no_reply_addrs)
                + " (normal for instruments without *IDN? such as Keithley "
                "197A; otherwise check power, address, or cable)."
            )
        if result.get("pressure_error"):
            warnings.append(
                f"Pressure gauge read warning: {result['pressure_error']}"
            )

    emit("VERDICT")
    emit(SEPARATOR)
    if detected_found:
        names = ", ".join(
            f"{name} ({res})" for name, res in detected_found.items()
        )
        emit(f"  Identified {len(detected_found)} known instrument(s): {names}")
    if unknown_map:
        unk_names = ", ".join(
            f"{name} ({res})" for name, res in unknown_map.items()
        )
        emit(f"  {len(unknown_map)} other responding device(s): {unk_names}")
    if not problems and not warnings:
        emit("  VISA bus scan completed cleanly.")
    if problems:
        emit(f"  {len(problems)} problem(s):")
        for item in problems:
            emit(f"    * {item}")
    if warnings:
        emit(f"  {len(warnings)} thing(s) worth knowing:")
        for item in warnings:
            emit(f"    - {item}")
    emit("")

    extra = {
        "visa_scan": {
            "timestamp_iso": result.get("timestamp_iso"),
            "elapsed_s": result.get("elapsed_s"),
            "timeout_ms": result.get("timeout_ms", timeout_ms),
            "skip_secondary": result.get("skip_secondary", skip_secondary),
            "skip_asrl": result.get("skip_asrl", skip_asrl),
            "secondary_skipped": result.get("secondary_skipped", 0),
            "asrl_skipped": result.get("asrl_skipped", 0),
            "protected_skipped": result.get("protected_skipped", 0),
            "protected_addresses": list(result.get("protected_addresses") or []),
            "cancelled": bool(result.get("cancelled", False)),
            "resources": list(result.get("resources") or []),
            "detected": detected_found,
            "unknown": unknown_map,
            "no_reply": no_reply_addrs,
            "skipped": list(result.get("skipped") or []),
            "skip_reason": dict(result.get("skip_reason") or {}),
            "idns": dict(result.get("idns") or {}),
            "probe_s": dict(result.get("probe_s") or {}),
            "rows": rows,
            "temperature": result.get("temperature"),
            "temp_units": result.get("temp_units", "K"),
            "temp_source": result.get("temp_source"),
            "pressure": result.get("pressure"),
            "pressure_units": result.get("pressure_units"),
            "pressure_source": result.get("pressure_source"),
            "pressure_error": result.get("pressure_error"),
            "error": result.get("error"),
        }
    }
    return problems, warnings, extra


def _serialize_options(step_id, options):
    """JSON-safe representation of one step's selected options."""
    if STEP_BY_ID[step_id]["kind"] == "visa_scan":
        out = dict(DEFAULT_VISA_OPTIONS)
        if isinstance(options, dict):
            for key in ("skip_secondary", "skip_asrl", "read_tp", "timeout_ms"):
                if key in options:
                    out[key] = options[key]
        return out
    return sorted(str(x) for x in (options or ()))


def run_diagnostic_step(
    step_id,
    options=None,
    emit=None,
    state=None,
    module_loader=None,
    cancel_event=None,
    use_previous_snapshot=True,
):
    """Execute one diagnostic step headlessly and return a StepResult dict.

    No Tk is touched anywhere in this function.
    """
    if step_id not in STEP_BY_ID:
        raise ValueError(f"Unknown diagnostic step: {step_id!r}")

    step = STEP_BY_ID[step_id]
    loader = module_loader or load_sibling_module
    started_dt = datetime.now()
    t0 = time.perf_counter()
    captured_lines = []

    def record(line, *, check_cancel=True):
        if check_cancel and cancel_event is not None and cancel_event.is_set():
            raise _StepCancelled()
        text = str(line)
        captured_lines.append(text)
        _safe_emit(emit, text)

    if options is None:
        options = get_default_step_options(step_id, module_loader=loader)

    problems = []
    warnings = []
    extra = {}
    status = "ok"

    try:
        mod = loader(step["module_file"])
        kind = step["kind"]
        if kind in ("survey", "connected_devices"):
            selected = set(options)
            all_keys = [
                k for k, _lbl, _cost, _def
                in get_step_sections(step_id, module_loader=loader)
            ]
            extra["sections_run"] = [k for k in all_keys if k in selected]
            extra["sections_not_run"] = [k for k in all_keys if k not in selected]

            if kind == "survey":
                problems, warnings = mod.run_survey(selected, record)
            else:
                previous = None
                if use_previous_snapshot and isinstance(state, dict):
                    previous = state.get("connected_devices_snapshot")
                problems, warnings, snapshot = mod.run_survey(
                    selected, record, previous=previous
                )
                if isinstance(state, dict) and snapshot is not None:
                    state["connected_devices_snapshot"] = snapshot
                extra["device_count"] = (
                    len(snapshot) if isinstance(snapshot, dict) else None
                )
        elif kind == "visa_scan":
            # VISA scanner handles cancel_event cooperatively inside its loop
            # so it can still close handles and print a partial table.
            problems, warnings, extra = _run_visa_scan_step(
                mod,
                options,
                lambda line: record(line, check_cancel=False),
                cancel_event=cancel_event,
            )
            if extra.get("visa_scan", {}).get("cancelled"):
                status = "cancelled"
        else:
            raise ValueError(f"Unsupported step kind: {kind!r}")
    except _StepCancelled:
        msg = f"[{step['title']} cancelled by user before completion]"
        record(msg, check_cancel=False)
        warnings = ["Step was cancelled before completion (partial output kept)."]
        status = "cancelled"
    except Exception as exc:
        msg = f"{step['title']} failed to run: {exc}"
        record(msg, check_cancel=False)
        problems = [msg]
        extra["traceback"] = traceback.format_exc()
        status = "error"

    elapsed_s = round(time.perf_counter() - t0, 3)
    if status not in ("error", "cancelled"):
        if problems:
            status = "problems"
        elif warnings:
            status = "warnings"
        else:
            status = "ok"

    return {
        "step_id": step_id,
        "number": step["number"],
        "title": step["title"],
        "module_file": step["module_file"],
        "status": status,
        "started_at": started_dt.isoformat(timespec="seconds"),
        "elapsed_s": elapsed_s,
        "options": _serialize_options(step_id, options),
        "lines": captured_lines,
        "problems": list(problems),
        "warnings": list(warnings),
        "extra": extra,
    }


def make_skipped_result(step_id, reason="Skipped by user"):
    """Build a standardized StepResult dict for a skipped diagnostic step."""
    step = STEP_BY_ID[step_id]
    now = datetime.now().isoformat(timespec="seconds")
    return {
        "step_id": step_id,
        "number": step["number"],
        "title": step["title"],
        "module_file": step["module_file"],
        "status": "skipped",
        "started_at": now,
        "elapsed_s": 0.0,
        "options": None,
        "lines": [f"[{step['title']} skipped: {reason}]"],
        "problems": [],
        "warnings": [],
        "extra": {"skip_reason": reason},
    }


def run_full_diagnostics(
    step_ids=None,
    step_options=None,
    emit=None,
    on_step_start=None,
    on_step_done=None,
    module_loader=None,
    cancel_event=None,
    state=None,
):
    """Run all (or selected) diagnostic steps sequentially and return results.

    Returns a dict mapping step_id -> StepResult in STEP_ORDER. If
    cancel_event is set mid-sequence, unstarted steps are left pending
    (omitted from the returned dict) so they remain resumable.
    """
    target_ids = list(STEP_ORDER if step_ids is None else step_ids)
    step_options = step_options or {}
    shared_state = {} if state is None else state
    results = {}

    for step_id in target_ids:
        if cancel_event is not None and cancel_event.is_set():
            break
        if on_step_start is not None:
            on_step_start(step_id)
        res = run_diagnostic_step(
            step_id,
            options=step_options.get(step_id),
            emit=emit,
            state=shared_state,
            module_loader=module_loader,
            cancel_event=cancel_event,
            use_previous_snapshot=(len(target_ids) == 1),
        )
        results[step_id] = res
        if on_step_done is not None:
            on_step_done(step_id, res)
    return results


# ===============================================================================
# AGGREGATED SUMMARY, TEXT REPORT & JSON CONTEXT EXPORT
# ===============================================================================

def summarize_results(step_results):
    """Aggregate status, problems, and warnings across all 5 diagnostic steps."""
    completed = []
    skipped = []
    pending = []
    all_problems = []
    all_warnings = []
    total_elapsed = 0.0

    for step in DIAGNOSTIC_STEPS:
        sid = step["id"]
        res = (step_results or {}).get(sid)
        if res is None:
            pending.append(sid)
            continue
        st = res.get("status", "pending")
        if st == "skipped":
            skipped.append(sid)
            continue
        completed.append(sid)
        total_elapsed += float(res.get("elapsed_s") or 0.0)
        for item in res.get("problems") or []:
            all_problems.append({"step_id": sid, "step": step["title"],
                                 "message": str(item)})
        for item in res.get("warnings") or []:
            all_warnings.append({"step_id": sid, "step": step["title"],
                                 "message": str(item)})

    if not completed:
        overall_status = "not_run"
    elif all_problems:
        overall_status = "problems"
    elif all_warnings:
        overall_status = "warnings"
    else:
        overall_status = "ok"

    complete = len(pending) == 0 and len(skipped) == 0

    return {
        "overall_status": overall_status,
        "complete": complete,
        "completed_steps": completed,
        "skipped_steps": skipped,
        "pending_steps": pending,
        "completed_count": len(completed),
        "skipped_count": len(skipped),
        "pending_count": len(pending),
        "total_steps": len(DIAGNOSTIC_STEPS),
        "total_elapsed_s": round(total_elapsed, 3),
        "total_problems": len(all_problems),
        "total_warnings": len(all_warnings),
        "problems": all_problems,
        "warnings": all_warnings,
    }


def _status_label(status):
    return {
        "ok": "ALL CLEAR",
        "warnings": "NOTES",
        "problems": "PROBLEMS",
        "error": "ERROR",
        "cancelled": "CANCELLED",
        "skipped": "SKIPPED",
        "pending": "NOT RUN",
    }.get(status, str(status).upper())


def build_text_report(step_results, meta=None):
    """Build one complete, human-readable text diagnostic context report."""
    meta = meta or get_machine_context()
    exported_at = datetime.now().isoformat(timespec="seconds")
    summary = summarize_results(step_results)
    lines = [
        BANNER_RULE,
        f" PICA {PROGRAM_NAME.upper()} — COMPLETE CONTEXT REPORT",
        BANNER_RULE,
        f"  Last step run      {meta.get('generated_human') or meta.get('generated_at', '-')}",
        f"  Report exported    {exported_at}",
        f"  Host               {meta.get('hostname', '-')}",
        f"  Operating system   {meta.get('os_system', '-')} {meta.get('os_release', '')} "
        f"({meta.get('os_arch', '-')})",
        f"  Python             {meta.get('python_version', '-')} "
        f"({meta.get('python_bits', '?')}-bit)",
        f"  Python executable  {meta.get('python_executable', '-')}",
        f"  PICA version       {meta.get('pica_version', 'unknown')}",
    ]
    if meta.get("pica_file"):
        lines.append(f"  PICA package path  {meta['pica_file']}")
    lines.extend([
        f"  Measurement active {'yes' if meta.get('measurement_active') else 'no'}",
        f"  Suite version      {PROGRAM_VERSION}",
        "",
        "EXECUTIVE SUMMARY",
        SEPARATOR,
        f"  {'STEP':<38}{'STATUS':<12}{'TIME':<10}{'PROBLEMS':<10}NOTES",
    ])

    for step in DIAGNOSTIC_STEPS:
        res = (step_results or {}).get(step["id"])
        label = f"{step['number']}. {step['title']}"
        if res is None:
            lines.append(f"  {label:<38}{'NOT RUN':<12}{'-':<10}{'-':<10}-")
            continue
        st = _status_label(res.get("status", "pending"))
        elapsed = f"{float(res.get('elapsed_s') or 0.0):.2f} s"
        n_prob = len(res.get("problems") or [])
        n_warn = len(res.get("warnings") or [])
        lines.append(
            f"  {label:<38}{st:<12}{elapsed:<10}{n_prob:<10}{n_warn}"
        )

    lines.append("")
    lines.append(
        f"  Completed: {summary['completed_count']}/{summary['total_steps']}  "
        f"Skipped: {summary['skipped_count']}  "
        f"Pending: {summary['pending_count']}  "
        f"Total time: {summary['total_elapsed_s']:.2f} s"
    )
    lines.append("")

    scope_note = (
        "" if summary["complete"]
        else f" ({summary['completed_count']} of {summary['total_steps']} steps run — incomplete)"
    )
    if summary["overall_status"] == "not_run":
        lines.append("  No diagnostic steps have been run yet.")
    elif summary["overall_status"] == "ok":
        lines.append(
            f"  OVERALL VERDICT: All clear across completed diagnostic steps{scope_note}."
        )
    else:
        lines.append(
            f"  OVERALL VERDICT: {summary['total_problems']} problem(s), "
            f"{summary['total_warnings']} note(s){scope_note}."
        )

    if summary["problems"]:
        lines.append("")
        lines.append("ALL PROBLEMS FOUND")
        lines.append(SEPARATOR)
        for item in summary["problems"]:
            lines.append(f"  * [{item['step']}] {item['message']}")

    if summary["warnings"]:
        lines.append("")
        lines.append("ALL NOTES / WARNINGS")
        lines.append(SEPARATOR)
        for item in summary["warnings"]:
            lines.append(f"  - [{item['step']}] {item['message']}")

    lines.append("")

    for step in DIAGNOSTIC_STEPS:
        res = (step_results or {}).get(step["id"])
        lines.append(BANNER_RULE)
        lines.append(
            f" STEP {step['number']}/{len(DIAGNOSTIC_STEPS)}: "
            f"{step['title'].upper()}  ({step['module_file']})"
        )
        lines.append(BANNER_RULE)
        if res is None:
            lines.append("  [Not run in this session.]")
            lines.append("")
            continue
        lines.append(
            f"  Status: {_status_label(res.get('status'))}  |  "
            f"Started: {res.get('started_at', '-')}  |  "
            f"Elapsed: {float(res.get('elapsed_s') or 0.0):.2f} s"
        )
        extra = res.get("extra") or {}
        if "sections_run" in extra or "sections_not_run" in extra:
            sec_run = ", ".join(extra.get("sections_run") or []) or "(core only)"
            sec_not = ", ".join(extra.get("sections_not_run") or []) or "none"
            lines.append(f"  Sections run:     {sec_run}")
            lines.append(f"  Sections not run: {sec_not}")
        lines.append("")
        for raw_line in res.get("lines") or []:
            lines.append(str(raw_line))
        if not (res.get("lines") or []):
            lines.append("  (no output recorded)")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _json_safe(value):
    """Recursively convert values into strictly valid JSON primitives.

    Non-finite floats (NaN, +/-Inf) become None so json.dumps(..., allow_nan=False)
    always produces RFC-8259-compliant JSON.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return str(value)


def build_json_report(step_results, meta=None):
    """Build a structured JSON-serializable complete diagnostic context dict."""
    meta = meta or get_machine_context()
    exported_at = datetime.now().isoformat(timespec="seconds")
    summary = summarize_results(step_results)
    steps_payload = []
    for step in DIAGNOSTIC_STEPS:
        res = (step_results or {}).get(step["id"])
        if res is None:
            steps_payload.append({
                "step_id": step["id"],
                "number": step["number"],
                "title": step["title"],
                "module_file": step["module_file"],
                "status": "pending",
                "started_at": None,
                "elapsed_s": None,
                "options": None,
                "problem_count": 0,
                "warning_count": 0,
                "problems": [],
                "warnings": [],
                "output_lines": [],
                "output_text": "",
                "extra": {},
            })
            continue
        out_lines = [str(line) for line in (res.get("lines") or [])]
        steps_payload.append({
            "step_id": step["id"],
            "number": step["number"],
            "title": step["title"],
            "module_file": step["module_file"],
            "status": res.get("status", "pending"),
            "started_at": res.get("started_at"),
            "elapsed_s": _json_safe(res.get("elapsed_s")),
            "options": _json_safe(res.get("options")),
            "problem_count": len(res.get("problems") or []),
            "warning_count": len(res.get("warnings") or []),
            "problems": [str(x) for x in (res.get("problems") or [])],
            "warnings": [str(x) for x in (res.get("warnings") or [])],
            "output_lines": out_lines,
            "output_text": "\n".join(out_lines),
            "extra": _json_safe(res.get("extra") or {}),
        })

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "program": PROGRAM_NAME,
        "program_version": PROGRAM_VERSION,
        "generated_at": meta.get("generated_at"),
        "exported_at": exported_at,
        "machine": _json_safe(meta),
        "summary": _json_safe(summary),
        "steps": steps_payload,
    }


def _atomic_write_text(path, content):
    """Write text atomically (same-folder temp file + fsync + os.replace)."""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix=".tmp_pica_diag_", suffix=".tmp", dir=parent
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, abs_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def save_text_report(step_results, path, meta=None):
    """Save the complete diagnostic context report as UTF-8 plain text."""
    text = build_text_report(step_results, meta=meta)
    _atomic_write_text(path, text)
    return text


def save_json_report(step_results, path, meta=None):
    """Save the complete diagnostic context report as strict ASCII-safe JSON."""
    payload = build_json_report(step_results, meta=meta)
    serialized = (
        json.dumps(payload, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
    )
    _atomic_write_text(path, serialized)
    return payload


# ===============================================================================
# CLI ARGUMENTS
# ===============================================================================

def parse_cli_args(argv=None):
    """Optional launch flags (e.g. --measurement-active from a launcher)."""
    parser = argparse.ArgumentParser(
        description="PICA Full System Diagnostics — guided all-in-one suite."
    )
    parser.add_argument(
        "--measurement-active",
        action="store_true",
        help="Warn before Step 5 (VISA Bus Scan) because a measurement is active.",
    )
    args, _unknown = parser.parse_known_args(argv)
    return args


def _resolve_main_argv(argv=None):
    """Preserve sys.argv when spawned via run_script_process while clearing
    inherited parent argv for legacy Process(target=main) spawns."""
    if argv is not None:
        return argv
    if multiprocessing.current_process().name != "MainProcess":
        argv0 = os.path.basename(sys.argv[0]) if sys.argv else ""
        if argv0 != os.path.basename(__file__):
            return []
    return None


# ===============================================================================
# THE GUIDED WIZARD GUI
# ===============================================================================

class FullSystemDiagnosticsGUI:
    """Guided step-by-step wizard combining all five PICA system diagnostics."""

    PROGRAM_NAME = PROGRAM_NAME
    PROGRAM_VERSION = PROGRAM_VERSION
    POLL_MS = 60

    # House palette, matching the other PICA diagnostic consoles.
    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_INPUT_BG = '#F4EFEA'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#BA6B5E'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_CONSOLE_BG = '#F4EFEA'
    CLR_STATUS_OK = '#6B8E4E'
    CLR_STATUS_WARN = '#9E6B2E'
    CLR_STATUS_BAD = '#BA6B5E'
    CLR_STEP_ACTIVE = '#BA6B5E'
    CLR_STEP_IDLE = '#E5DCD3'
    CLR_STEP_DONE = '#DCE6D3'
    CLR_STEP_WARN = '#EFE1CC'
    CLR_STEP_BAD = '#EDD5D0'
    CLR_STEP_SKIP = '#D8CFC6'

    FONT_BASE = ('Segoe UI', 11)
    FONT_SMALL = ('Segoe UI', 9)
    FONT_TITLE = ('Segoe UI', 13, 'bold')
    FONT_HEADLINE = ('Segoe UI', 12, 'bold')
    FONT_STEP = ('Segoe UI', 9, 'bold')
    FONT_CONSOLE = ('Consolas', 10)

    def __init__(self, root, measurement_active=False):
        self.root = root
        self.measurement_active = bool(measurement_active)
        self.root.title(
            f"{self.PROGRAM_NAME} v{self.PROGRAM_VERSION} (read-only)"
        )
        self.root.geometry("1140x780")
        self.root.minsize(920, 600)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.queue = queue.Queue()
        self.worker = None
        self.after_id = None
        self._close_after_id = None
        self.cancel_event = threading.Event()
        self._running = False
        self._advance_to_summary = False
        self._option_widgets = []

        # Per-step state preserved across Back / Next navigation.
        self.step_ids = list(STEP_ORDER) + [SUMMARY_STEP_ID]
        self.current_index = 0
        self.step_results = {}
        self.shared_state = {}
        self.report_meta = None

        # Per-step section / option Tk variables.
        self.section_vars = {}
        self.include_all_sections_var = tk.BooleanVar(value=False)
        self.visa_skip_secondary = tk.BooleanVar(value=True)
        self.visa_skip_asrl = tk.BooleanVar(value=True)
        self.visa_read_tp = tk.BooleanVar(value=True)
        self.visa_timeout_var = tk.StringVar(
            value=str(DEFAULT_VISA_OPTIONS["timeout_ms"])
        )
        self.report_format_var = tk.StringVar(value="txt")

        # Widget refs populated in create_widgets.
        self.step_buttons = {}
        self.options_container = None
        self.console = None
        self.progress = None
        self.status_var = tk.StringVar(value="Ready. Step 1 of 5.")
        self.headline_var = tk.StringVar(value="")
        self.step_title_var = tk.StringVar(value="")
        self.step_badge_var = tk.StringVar(value="")
        self.step_what_var = tk.StringVar(value="")
        self.step_runs_var = tk.StringVar(value="")

        self._init_section_vars()
        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def _init_section_vars(self):
        for step in DIAGNOSTIC_STEPS:
            if step["kind"] == "visa_scan":
                continue
            sid = step["id"]
            self.section_vars[sid] = {}
            defaults = get_default_step_options(
                sid, measurement_active=self.measurement_active
            )
            for key, _label, _cost, _default in get_step_sections(sid):
                self.section_vars[sid][key] = tk.BooleanVar(
                    value=(key in defaults)
                )

    # -- styles --

    def setup_styles(self):
        """The shared PICA look: clam, warm panels on the darker backing."""
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('Panel.TFrame', background=self.CLR_FRAME_BG)
        style.configure('TLabel', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT)
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        style.configure('Backing.TLabel', background=self.CLR_BG_DARK)
        style.configure('TButton', font=self.FONT_BASE, padding=(10, 7),
                        foreground=self.CLR_TEXT_DARK,
                        background=self.CLR_HEADER, borderwidth=0,
                        focusthickness=0, focuscolor='none')
        style.map('TButton',
                  background=[('active', self.CLR_ACCENT_GOLD),
                              ('hover', self.CLR_ACCENT_GOLD)],
                  foreground=[('active', self.CLR_TEXT_DARK),
                              ('hover', self.CLR_TEXT_DARK)])
        style.configure('Connect.TButton', background=self.CLR_ACCENT_GREEN,
                        foreground=self.CLR_TEXT_DARK)
        style.map('Connect.TButton',
                  background=[('active', '#8AB845'), ('hover', '#8AB845')])
        style.configure('Small.TButton', font=self.FONT_SMALL, padding=(6, 3),
                        foreground=self.CLR_TEXT_DARK,
                        background=self.CLR_INPUT_BG, borderwidth=0,
                        focusthickness=0, focuscolor='none')
        style.map('Small.TButton',
                  background=[('active', self.CLR_ACCENT_GOLD),
                              ('hover', self.CLR_ACCENT_GOLD)])
        style.configure('TLabelframe', background=self.CLR_FRAME_BG,
                        bordercolor=self.CLR_ACCENT_GOLD)
        style.configure('TLabelframe.Label', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        style.configure('TCheckbutton', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT)
        style.map('TCheckbutton', background=[('active', self.CLR_FRAME_BG)])
        style.configure('Backing.TCheckbutton', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_SMALL)
        style.map('Backing.TCheckbutton',
                  background=[('active', self.CLR_BG_DARK)])
        style.configure('TRadiobutton', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT)
        style.map('TRadiobutton', background=[('active', self.CLR_FRAME_BG)])
        style.configure('TProgressbar', background=self.CLR_ACCENT_GREEN,
                        troughcolor=self.CLR_INPUT_BG,
                        bordercolor=self.CLR_ACCENT_GOLD)

    # -- layout --

    def create_widgets(self):
        # Top header bar
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        ttk.Label(
            header, text=self.PROGRAM_NAME, style='Header.TLabel',
            font=('Segoe UI', self.FONT_BASE[1] + 4, 'bold'),
            foreground=self.CLR_ACCENT_GOLD,
        ).pack(side='left', padx=(20, 10), pady=10)
        ttk.Label(
            header,
            text="Guided All-in-One System, Driver, Interface & VISA Bus Check",
            style='Header.TLabel', font=self.FONT_SMALL,
            foreground=self.CLR_FG_LIGHT,
        ).pack(side='left', pady=10)
        badge_txt = (
            "measurement active · standby" if self.measurement_active
            else "read-only"
        )
        ttk.Label(
            header, text=badge_txt, style='Header.TLabel',
            foreground=(
                self.CLR_STATUS_WARN if self.measurement_active
                else self.CLR_STATUS_OK
            ),
        ).pack(side='right', padx=20)

        # Horizontal step rail (5 diagnostic steps + 6th Summary & Export)
        rail = tk.Frame(self.root, bg=self.CLR_BG_DARK)
        rail.pack(fill='x', padx=12, pady=(8, 4))
        rail_items = [
            (step["id"], step["short_title"]) for step in DIAGNOSTIC_STEPS
        ] + [(SUMMARY_STEP_ID, "6. Complete Report")]

        for idx, (sid, label) in enumerate(rail_items):
            btn = tk.Button(
                rail,
                text=label,
                font=self.FONT_STEP,
                bg=self.CLR_STEP_IDLE,
                fg=self.CLR_TEXT_DARK,
                activebackground=self.CLR_ACCENT_GOLD,
                activeforeground=self.CLR_TEXT_DARK,
                relief='flat',
                bd=0,
                highlightthickness=2,
                highlightbackground=self.CLR_BG_DARK,
                padx=8,
                pady=6,
                cursor='hand2',
                command=lambda i=idx: self._jump_to_step(i),
            )
            btn.pack(side='left', fill='x', expand=True,
                     padx=(0 if idx == 0 else 4, 0))
            self.step_buttons[sid] = btn

        # Current step info card
        self.step_card = ttk.LabelFrame(
            self.root, text="Current step", padding=(12, 8)
        )
        self.step_card.pack(fill='x', padx=12, pady=(4, 4))

        title_row = ttk.Frame(self.step_card, style='Panel.TFrame')
        title_row.pack(fill='x')
        ttk.Label(
            title_row, textvariable=self.step_title_var, font=self.FONT_TITLE
        ).pack(side='left')
        self.step_badge_lbl = ttk.Label(
            title_row, textvariable=self.step_badge_var,
            font=self.FONT_SMALL, foreground=self.CLR_STATUS_OK
        )
        self.step_badge_lbl.pack(side='right')

        self.step_what_lbl = ttk.Label(
            self.step_card, textvariable=self.step_what_var,
            wraplength=860, justify='left'
        )
        self.step_what_lbl.pack(anchor='w', pady=(4, 2))
        self.step_runs_lbl = ttk.Label(
            self.step_card, textvariable=self.step_runs_var,
            font=self.FONT_SMALL, wraplength=860, justify='left',
            foreground='#4A433D'
        )
        self.step_runs_lbl.pack(anchor='w', pady=(0, 6))
        self.step_card.bind("<Configure>", self._on_card_resize)

        # Dynamic options / summary controls container inside the card
        self.options_container = ttk.Frame(self.step_card, style='Panel.TFrame')
        self.options_container.pack(fill='x')

        # Primary action & wizard navigation bar
        bar = ttk.Frame(self.root, padding=(12, 4))
        bar.pack(fill='x')

        self.run_step_btn = ttk.Button(
            bar, text="Run This Step", style='Connect.TButton',
            command=self._start_current_step
        )
        self.run_step_btn.pack(side='left')

        self.run_all_btn = ttk.Button(
            bar, text="Run All Remaining", command=self._start_all_remaining
        )
        self.run_all_btn.pack(side='left', padx=(6, 0))

        self.stop_btn = ttk.Button(
            bar, text="Stop", command=self._stop_run, state='disabled'
        )
        self.stop_btn.pack(side='left', padx=(6, 0))

        self.copy_step_btn = ttk.Button(
            bar, text="Copy Console", command=self._copy_console,
            state='disabled'
        )
        self.copy_step_btn.pack(side='left', padx=(6, 0))

        self.include_all_chk = ttk.Checkbutton(
            bar,
            text="Include all optional sections",
            variable=self.include_all_sections_var,
            style='Backing.TCheckbutton',
            command=self._on_include_all_toggled,
        )
        self.include_all_chk.pack(side='left', padx=(12, 0))

        # Right-side wizard navigation
        self.next_btn = ttk.Button(
            bar, text="Next ->", command=self._go_next
        )
        self.next_btn.pack(side='right')

        self.skip_btn = ttk.Button(
            bar, text="Skip Step", command=self._skip_current_step
        )
        self.skip_btn.pack(side='right', padx=(0, 6))

        self.back_btn = ttk.Button(
            bar, text="<- Back", command=self._go_back
        )
        self.back_btn.pack(side='right', padx=(0, 6))

        # Status + verdict headline + progress bar
        self.status_row = ttk.Frame(self.root, padding=(12, 2))
        self.status_row.pack(fill='x')
        self.headline = ttk.Label(
            self.status_row, textvariable=self.headline_var,
            style='Backing.TLabel', font=self.FONT_HEADLINE,
            wraplength=640, justify='left'
        )
        self.headline.pack(side='left', fill='x', expand=True)
        ttk.Label(
            self.status_row, textvariable=self.status_var,
            style='Backing.TLabel'
        ).pack(side='right', padx=(12, 0))
        self.status_row.bind("<Configure>", self._on_status_row_resize)

        prog = ttk.Frame(self.root, padding=(12, 0))
        prog.pack(fill='x')
        self.progress = ttk.Progressbar(prog, mode='determinate', maximum=100)
        self.progress.pack(fill='x')

        # Console with vertical + horizontal scrolling
        console_frame = ttk.Frame(self.root)
        console_frame.pack(fill='both', expand=True, padx=12, pady=(6, 12))
        self.console = scrolledtext.ScrolledText(
            console_frame, wrap='none', font=self.FONT_CONSOLE,
            bg=self.CLR_CONSOLE_BG, fg=self.CLR_TEXT_DARK,
            insertbackground=self.CLR_TEXT_DARK,
            relief='flat', highlightthickness=1,
            highlightbackground=self.CLR_ACCENT_GOLD
        )
        self.console.pack(side='top', fill='both', expand=True)
        hscroll = ttk.Scrollbar(
            console_frame, orient='horizontal', command=self.console.xview
        )
        hscroll.pack(side='bottom', fill='x')
        self.console.configure(xscrollcommand=hscroll.set, state='disabled')
        self._show_step(0)

    def _on_card_resize(self, event):
        width = max(360, int(getattr(event, "width", 900)) - 36)
        self.step_what_lbl.configure(wraplength=width)
        self.step_runs_lbl.configure(wraplength=width)

    def _on_status_row_resize(self, event):
        width = max(280, int(getattr(event, "width", 900)) - 280)
        self.headline.configure(wraplength=width)

    def _on_include_all_toggled(self):
        all_on = bool(self.include_all_sections_var.get())
        for step in DIAGNOSTIC_STEPS:
            if step["kind"] == "visa_scan":
                continue
            sid = step["id"]
            chosen = (
                get_all_step_options(
                    sid, measurement_active=self.measurement_active
                )
                if all_on
                else get_default_step_options(
                    sid, measurement_active=self.measurement_active
                )
            )
            step_vars = self.section_vars.get(sid, {})
            for key, var in step_vars.items():
                var.set(key in chosen)

    def _on_skip_asrl_toggled(self):
        """Ask for explicit confirmation before enabling serial (ASRL) probing."""
        if self.visa_skip_asrl.get():
            return
        proceed = messagebox.askyesno(
            "Probe serial (ASRL) ports?",
            "Opening a serial (COM / ASRL) port asserts DTR and can reset "
            "connected devices (such as a Pfeiffer TPG 361 pressure gauge).\n\n"
            "Include serial (ASRL) ports in the VISA scan anyway?",
            icon='warning',
            default='no',
            parent=self.root,
        )
        if not proceed:
            self.visa_skip_asrl.set(True)

    # -- step rendering & navigation --

    def _current_step_id(self):
        return self.step_ids[self.current_index]

    def _has_real_result(self, sid):
        res = self.step_results.get(sid)
        return res is not None and res.get("status") not in ("skipped", "pending")

    def _jump_to_step(self, index):
        if self._running:
            return
        if 0 <= index < len(self.step_ids):
            self._show_step(index)

    def _go_back(self):
        if self._running or self.current_index <= 0:
            return
        self._show_step(self.current_index - 1)

    def _go_next(self):
        if self._running or self.current_index >= len(self.step_ids) - 1:
            return
        self._show_step(self.current_index + 1)

    def _skip_current_step(self):
        if self._running:
            return
        sid = self._current_step_id()
        if sid == SUMMARY_STEP_ID or self._has_real_result(sid):
            return
        self.step_results[sid] = make_skipped_result(sid)
        self.report_meta = get_machine_context(
            measurement_active=self.measurement_active
        )
        if self.current_index < len(self.step_ids) - 1:
            self._show_step(self.current_index + 1)
        else:
            self._show_step(self.current_index)

    def _refresh_step_rail(self):
        cur_sid = self._current_step_id()
        btn_state = 'disabled' if self._running else 'normal'
        for step in DIAGNOSTIC_STEPS:
            sid = step["id"]
            btn = self.step_buttons.get(sid)
            if btn is None:
                continue
            res = self.step_results.get(sid)
            prefix = ""
            bg = self.CLR_STEP_IDLE
            if res is not None:
                st = res.get("status")
                if st == "ok":
                    prefix = "✓ "
                    bg = self.CLR_STEP_DONE
                elif st == "warnings":
                    prefix = "• "
                    bg = self.CLR_STEP_WARN
                elif st in ("problems", "error"):
                    prefix = "! "
                    bg = self.CLR_STEP_BAD
                elif st == "skipped":
                    prefix = "– "
                    bg = self.CLR_STEP_SKIP
                elif st == "cancelled":
                    prefix = "× "
                    bg = self.CLR_STEP_WARN
            if sid == cur_sid:
                btn.configure(
                    text=f"{prefix}{step['short_title']}",
                    bg=self.CLR_STEP_ACTIVE,
                    fg='#FFFFFF',
                    highlightbackground=self.CLR_TEXT_DARK,
                    state=btn_state,
                )
            else:
                btn.configure(
                    text=f"{prefix}{step['short_title']}",
                    bg=bg,
                    fg=self.CLR_TEXT_DARK,
                    highlightbackground=self.CLR_BG_DARK,
                    state=btn_state,
                )

        summary_btn = self.step_buttons.get(SUMMARY_STEP_ID)
        if summary_btn is not None:
            summary = summarize_results(self.step_results)
            tag = (
                f" ({summary['completed_count']}/{summary['total_steps']})"
                if summary["completed_count"] else ""
            )
            if cur_sid == SUMMARY_STEP_ID:
                summary_btn.configure(
                    text=f"6. Complete Report{tag}",
                    bg=self.CLR_STEP_ACTIVE,
                    fg='#FFFFFF',
                    highlightbackground=self.CLR_TEXT_DARK,
                    state=btn_state,
                )
            else:
                bg = self.CLR_STEP_IDLE
                if summary["overall_status"] == "ok":
                    bg = self.CLR_STEP_DONE
                elif summary["overall_status"] == "warnings":
                    bg = self.CLR_STEP_WARN
                elif summary["overall_status"] == "problems":
                    bg = self.CLR_STEP_BAD
                summary_btn.configure(
                    text=f"6. Complete Report{tag}",
                    bg=bg,
                    fg=self.CLR_TEXT_DARK,
                    highlightbackground=self.CLR_BG_DARK,
                    state=btn_state,
                )

    def _clear_options_container(self):
        self._option_widgets = []
        for child in self.options_container.winfo_children():
            child.destroy()

    def _set_options_state(self, enabled):
        state = 'normal' if enabled else 'disabled'
        for widget in self._option_widgets:
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass

    def _build_step_options_ui(self, sid):
        self._clear_options_container()
        if sid == SUMMARY_STEP_ID:
            self._build_summary_controls()
            return

        step = STEP_BY_ID[sid]
        if step["kind"] == "visa_scan":
            row1 = ttk.Frame(self.options_container, style='Panel.TFrame')
            row1.pack(fill='x', pady=(0, 2))
            c1 = ttk.Checkbutton(
                row1, text="Skip secondary GPIB addresses",
                variable=self.visa_skip_secondary,
            )
            c1.pack(side='left', padx=(0, 16))
            c2 = ttk.Checkbutton(
                row1, text="Skip serial (ASRL) ports — prevents DTR reset",
                variable=self.visa_skip_asrl,
                command=self._on_skip_asrl_toggled,
            )
            c2.pack(side='left', padx=(0, 16))
            c3 = ttk.Checkbutton(
                row1, text="Read T / P snapshot (read-only)",
                variable=self.visa_read_tp,
            )
            c3.pack(side='left')
            self._option_widgets.extend([c1, c2, c3])

            row2 = ttk.Frame(self.options_container, style='Panel.TFrame')
            row2.pack(fill='x', pady=(2, 0))
            ttk.Label(row2, text="Timeout per address (ms):").pack(side='left')
            ent = ttk.Entry(
                row2, textvariable=self.visa_timeout_var, width=8
            )
            ent.pack(side='left', padx=(6, 18))
            self._option_widgets.append(ent)

            protected = get_protected_gpib_addresses()
            if protected:
                prot_text = (
                    "Protected GPIB addresses (never opened): "
                    + ", ".join(str(a) for a in protected)
                )
                prot_fg = self.CLR_FG_LIGHT
            else:
                prot_text = (
                    "Protected GPIB addresses: none configured — "
                    "every probeable GPIB address will be queried."
                )
                prot_fg = self.CLR_STATUS_WARN
            ttk.Label(
                row2, text=prot_text, font=self.FONT_SMALL, foreground=prot_fg
            ).pack(side='left')

            if self.measurement_active:
                ttk.Label(
                    self.options_container,
                    text=(
                        "Notice: launched while a measurement is active. "
                        "'Run All Remaining' skips this step; 'Run This Step' "
                        "will ask for confirmation first."
                    ),
                    font=self.FONT_SMALL, foreground=self.CLR_STATUS_BAD,
                ).pack(anchor='w', pady=(4, 0))
            self._set_options_state(not self._running)
            return

        sections = get_step_sections(sid)
        step_vars = self.section_vars.setdefault(sid, {})
        defaults = get_default_step_options(
            sid, measurement_active=self.measurement_active
        )
        grid_frame = ttk.Frame(self.options_container, style='Panel.TFrame')
        grid_frame.pack(fill='x')
        for idx, (key, label, cost, _default) in enumerate(sections):
            var = step_vars.get(key)
            if var is None:
                var = tk.BooleanVar(value=(key in defaults))
                step_vars[key] = var
            chk = ttk.Checkbutton(
                grid_frame, text=f"{label}  ({cost})", variable=var
            )
            chk.grid(
                row=idx // 2, column=idx % 2, sticky='w', padx=(0, 18), pady=1
            )
            self._option_widgets.append(chk)

        quick_row = ttk.Frame(self.options_container, style='Panel.TFrame')
        quick_row.pack(fill='x', pady=(4, 0))
        b_all = ttk.Button(
            quick_row, text="Select All Sections", style='Small.TButton',
            command=lambda s=sid: self._set_step_sections(s, all_on=True)
        )
        b_all.pack(side='left')
        b_def = ttk.Button(
            quick_row, text="Restore Defaults", style='Small.TButton',
            command=lambda s=sid: self._set_step_sections(s, all_on=False)
        )
        b_def.pack(side='left', padx=(6, 0))
        self._option_widgets.extend([b_all, b_def])
        self._set_options_state(not self._running)

    def _set_step_sections(self, sid, all_on=True):
        chosen = (
            get_all_step_options(
                sid, measurement_active=self.measurement_active
            )
            if all_on
            else get_default_step_options(
                sid, measurement_active=self.measurement_active
            )
        )
        step_vars = self.section_vars.get(sid, {})
        for key, var in step_vars.items():
            var.set(key in chosen)

    def _build_summary_controls(self):
        summary = summarize_results(self.step_results)
        # Compact per-step status strip
        grid = ttk.Frame(self.options_container, style='Panel.TFrame')
        grid.pack(fill='x', pady=(0, 6))
        for idx, step in enumerate(DIAGNOSTIC_STEPS):
            res = self.step_results.get(step["id"])
            short = step['short_title'].split('. ', 1)[1]
            if res is None:
                txt = f"{step['number']}. {short}: Not run"
                clr = '#5C534C'
            else:
                st = res.get("status")
                n_p = len(res.get("problems") or [])
                n_w = len(res.get("warnings") or [])
                detail = _status_label(st)
                if st in ("problems", "warnings"):
                    detail = f"{n_p}P / {n_w}N"
                txt = f"{step['number']}. {short}: {detail}"
                clr = (
                    self.CLR_STATUS_BAD if st in ("problems", "error")
                    else self.CLR_STATUS_WARN if st in ("warnings", "cancelled")
                    else self.CLR_STATUS_OK if st == "ok"
                    else '#5C534C'
                )
            ttk.Label(
                grid, text=txt, font=self.FONT_STEP, foreground=clr
            ).grid(row=0, column=idx, sticky='w', padx=(0, 14))

        # Format switch + export action buttons
        controls = ttk.Frame(self.options_container, style='Panel.TFrame')
        controls.pack(fill='x')
        ttk.Label(controls, text="View format:").pack(side='left')
        ttk.Radiobutton(
            controls, text="Formatted Text (.txt)", value="txt",
            variable=self.report_format_var,
            command=self._render_summary_console,
        ).pack(side='left', padx=(8, 12))
        ttk.Radiobutton(
            controls, text="Structured JSON (.json)", value="json",
            variable=self.report_format_var,
            command=self._render_summary_console,
        ).pack(side='left', padx=(0, 16))

        ttk.Button(
            controls, text="Save TXT As...", style='Connect.TButton',
            command=self._save_txt_as
        ).pack(side='right')
        ttk.Button(
            controls, text="Save JSON As...", style='Connect.TButton',
            command=self._save_json_as
        ).pack(side='right', padx=(0, 6))
        ttk.Button(
            controls, text="Copy JSON", command=self._copy_json
        ).pack(side='right', padx=(0, 6))
        ttk.Button(
            controls, text="Copy TXT", command=self._copy_txt
        ).pack(side='right', padx=(0, 6))

        ttk.Label(
            self.options_container,
            text=(
                "Privacy note: reports include host name, user/install paths, "
                "and LAN neighbours — review before sharing publicly."
            ),
            font=self.FONT_SMALL, foreground='#4A433D',
        ).pack(anchor='w', pady=(4, 0))

        if summary["pending_count"] > 0:
            self.status_var.set(
                f"{summary['completed_count']}/{summary['total_steps']} steps "
                f"run ({summary['pending_count']} still pending)."
            )
        else:
            self.status_var.set(
                f"Complete report ready ({summary['completed_count']} run, "
                f"{summary['skipped_count']} skipped)."
            )

    def _show_step(self, index):
        self.current_index = index
        sid = self._current_step_id()
        self._refresh_step_rail()

        if sid == SUMMARY_STEP_ID:
            self.step_card.configure(text="Step 6 of 6 — Complete Context Report")
            self.step_title_var.set("Complete Diagnostic Context & Export")
            self.step_badge_var.set("copy or save as .txt / .json")
            self.step_badge_lbl.configure(foreground=self.CLR_STATUS_OK)
            self.step_what_var.set(
                "All completed diagnostic steps are merged below into one "
                "complete system, driver, interface, connected-device, and "
                "VISA bus context report. Copy it to the clipboard or save it "
                "as a .txt or .json file for troubleshooting or bug reports."
            )
            self.step_runs_var.set(
                "Tip: click any numbered step above to revisit or re-run a "
                "single diagnostic, or press 'Run Remaining' to fill in any "
                "pending steps."
            )
            self._build_step_options_ui(sid)
            self._update_nav_buttons()
            self._render_summary_console()
            return

        step = STEP_BY_ID[sid]
        self.step_card.configure(
            text=f"Step {step['number']} of {len(DIAGNOSTIC_STEPS)} — "
                 f"{step['module_file']}"
        )
        self.step_title_var.set(step["title"])
        self.step_badge_var.set(step["safety_badge"])
        self.step_badge_lbl.configure(
            foreground=(
                self.CLR_STATUS_WARN if step["kind"] == "visa_scan"
                else self.CLR_STATUS_OK
            )
        )
        self.step_what_var.set(step["what"])
        self.step_runs_var.set(step["what_it_runs"])
        self._build_step_options_ui(sid)
        self._update_nav_buttons()

        res = self.step_results.get(sid)
        if res is not None:
            self._set_console_text("\n".join(res.get("lines") or []) + "\n")
            self._apply_step_headline(res)
        else:
            self._show_step_briefing(step)

    def _show_step_briefing(self, step):
        briefing = [
            f"Step {step['number']} of {len(DIAGNOSTIC_STEPS)}: {step['title']}",
            f"Source module: {step['module_file']}",
            f"Safety:        {step['safety_badge']}",
            "",
            step["what"],
            "",
            step["what_it_runs"],
            "",
            "Actions:",
            "  * Click 'Run This Step' to run this diagnostic now.",
            "  * Click 'Next ->' afterwards to move to the next diagnostic.",
            "  * Or click 'Run All Remaining' to run all remaining steps in order.",
            "  * Click 'Skip Step' if you want to skip this check.",
        ]
        self._set_console_text("\n".join(briefing) + "\n")
        self.headline.configure(foreground=self.CLR_FG_LIGHT)
        self.headline_var.set(
            f"Step {step['number']} ready — press 'Run This Step' to begin."
        )
        self.status_var.set(
            f"Step {step['number']} of {len(DIAGNOSTIC_STEPS)}: ready."
        )

    def _update_nav_buttons(self):
        sid = self._current_step_id()
        is_summary = sid == SUMMARY_STEP_ID
        has_any_result = sid in self.step_results
        has_real = self._has_real_result(sid)
        pending = [s for s in STEP_ORDER if s not in self.step_results]

        # N3: Hide Copy Console on Step 6 (where Copy TXT / Copy JSON live),
        # and only enable it on Steps 1-5 once the step has real output.
        if is_summary:
            self.copy_step_btn.pack_forget()
        else:
            if not self.copy_step_btn.winfo_manager():
                self.copy_step_btn.pack(
                    side='left', padx=(6, 0), after=self.stop_btn
                )
            self.copy_step_btn.config(
                state=('normal' if (has_any_result and not self._running)
                       else 'disabled')
            )

        if self._running:
            self.run_step_btn.config(state='disabled')
            self.run_all_btn.config(state='disabled')
            self.stop_btn.config(state='normal')
            self.include_all_chk.config(state='disabled')
            self.back_btn.config(state='disabled')
            self.skip_btn.config(state='disabled')
            self.next_btn.config(state='disabled')
            self._set_options_state(False)
            return

        self.stop_btn.config(state='disabled')
        self.include_all_chk.config(state='normal')
        self._set_options_state(True)
        self.back_btn.config(
            state='normal' if self.current_index > 0 else 'disabled'
        )

        if is_summary:
            self.run_step_btn.config(
                text="Run This Step", state='disabled', style='TButton'
            )
            self.skip_btn.config(state='disabled')
            self.next_btn.config(
                text="Next ->", state='disabled', style='TButton'
            )
            self.run_all_btn.config(
                text=(
                    f"Run Remaining ({len(pending)})"
                    if pending else "Re-run All 5 Steps"
                ),
                state='normal',
            )
            return

        # I2: never allow Skip Step to erase a completed real result.
        self.skip_btn.config(state='disabled' if has_real else 'normal')
        self.run_all_btn.config(
            text=(
                f"Run All Remaining ({len(pending)})"
                if pending else "Re-run All 5 Steps"
            ),
            state='normal',
        )
        if has_any_result:
            self.run_step_btn.config(
                text="Re-run This Step", state='normal', style='TButton'
            )
            next_label = (
                "View Complete Report ->"
                if self.current_index == len(DIAGNOSTIC_STEPS) - 1
                else "Next ->"
            )
            self.next_btn.config(
                text=next_label, state='normal', style='Connect.TButton'
            )
        else:
            self.run_step_btn.config(
                text="Run This Step", state='normal', style='Connect.TButton'
            )
            next_label = (
                "Complete Report ->"
                if self.current_index == len(DIAGNOSTIC_STEPS) - 1
                else "Next ->"
            )
            self.next_btn.config(
                text=next_label, state='normal', style='TButton'
            )

    def _apply_step_headline(self, res):
        st = res.get("status")
        n_p = len(res.get("problems") or [])
        n_w = len(res.get("warnings") or [])
        elapsed = float(res.get("elapsed_s") or 0.0)
        next_hint = (
            "Click 'View Complete Report ->' to copy or save."
            if res.get("number") == len(DIAGNOSTIC_STEPS)
            else "Click 'Next ->' for the next diagnostic."
        )
        if st in ("problems", "error"):
            self.headline.configure(foreground=self.CLR_STATUS_BAD)
            first = (res.get("problems") or ["Step reported a problem."])[0]
            self.headline_var.set(first)
            self.status_var.set(
                f"{n_p} problem(s), {n_w} note(s) ({elapsed:.2f} s). {next_hint}"
            )
        elif st == "warnings":
            self.headline.configure(foreground=self.CLR_STATUS_WARN)
            first = (res.get("warnings") or ["Step finished with notes."])[0]
            self.headline_var.set(first)
            self.status_var.set(
                f"No problems; {n_w} note(s) ({elapsed:.2f} s). {next_hint}"
            )
        elif st == "skipped":
            self.headline.configure(foreground=self.CLR_FG_LIGHT)
            self.headline_var.set("This step was skipped.")
            self.status_var.set("Skipped.")
        elif st == "cancelled":
            self.headline.configure(foreground=self.CLR_STATUS_WARN)
            self.headline_var.set("Step cancelled before completion.")
            self.status_var.set(f"Cancelled ({elapsed:.2f} s).")
        else:
            self.headline.configure(foreground=self.CLR_STATUS_OK)
            self.headline_var.set(f"{res['title']}: all clear. {next_hint}")
            self.status_var.set(f"All clear ({elapsed:.2f} s).")

    def _render_summary_console(self):
        meta = self.report_meta or get_machine_context(
            measurement_active=self.measurement_active
        )
        summary = summarize_results(self.step_results)
        if self.report_format_var.get() == "json":
            payload = build_json_report(self.step_results, meta=meta)
            text = (
                json.dumps(payload, indent=2, ensure_ascii=True, allow_nan=False)
                + "\n"
            )
        else:
            text = build_text_report(self.step_results, meta=meta)
        self._set_console_text(text)

        scope = (
            "" if summary["complete"]
            else f" ({summary['completed_count']} of {summary['total_steps']} steps run)"
        )
        if summary["overall_status"] == "not_run":
            self.headline.configure(foreground=self.CLR_FG_LIGHT)
            self.headline_var.set(
                "No diagnostic steps have been run yet. Run Steps 1–5 first."
            )
        elif summary["overall_status"] == "problems":
            self.headline.configure(foreground=self.CLR_STATUS_BAD)
            self.headline_var.set(
                f"{summary['total_problems']} problem(s) and "
                f"{summary['total_warnings']} note(s) found{scope}."
            )
        elif summary["overall_status"] == "warnings":
            self.headline.configure(foreground=self.CLR_STATUS_WARN)
            self.headline_var.set(
                f"No problems; {summary['total_warnings']} note(s){scope}."
            )
        else:
            self.headline.configure(foreground=self.CLR_STATUS_OK)
            self.headline_var.set(
                f"All clear across completed diagnostic steps{scope}."
            )

    # -- console helpers --

    def _set_console_text(self, text):
        self.console.config(state='normal')
        self.console.delete('1.0', 'end')
        self.console.insert('end', text)
        self.console.see('1.0')
        self.console.config(state='disabled')

    def _append_console_line(self, text):
        self.console.config(state='normal')
        self.console.insert('end', str(text) + "\n")
        self.console.see('end')
        self.console.config(state='disabled')

    # -- running steps on worker thread --

    def _collect_step_options(self, sid):
        step = STEP_BY_ID[sid]
        if step["kind"] == "visa_scan":
            raw = self.visa_timeout_var.get().strip()
            try:
                parsed = int(raw)
                clamped = max(100, min(30000, parsed))
                if clamped != parsed:
                    self.status_var.set(
                        f"Timeout adjusted to {clamped} ms (valid range: 100–30000 ms)."
                    )
                timeout_ms = clamped
            except ValueError:
                timeout_ms = DEFAULT_VISA_OPTIONS["timeout_ms"]
                self.status_var.set(
                    f"Invalid timeout '{raw}'; using default {timeout_ms} ms."
                )
            self.visa_timeout_var.set(str(timeout_ms))
            return {
                "skip_secondary": bool(self.visa_skip_secondary.get()),
                "skip_asrl": bool(self.visa_skip_asrl.get()),
                "read_tp": bool(self.visa_read_tp.get()),
                "timeout_ms": timeout_ms,
            }
        step_vars = self.section_vars.get(sid, {})
        return {key for key, var in step_vars.items() if var.get()}

    def _start_current_step(self):
        if self._running:
            return
        sid = self._current_step_id()
        if sid == SUMMARY_STEP_ID:
            return
        # C2: confirm before probing VISA bus when a measurement is active.
        if sid == "visa_scanner" and self.measurement_active:
            proceed = messagebox.askyesno(
                "Measurement in progress",
                "A measurement launched from PICA was active when this "
                "diagnostic opened.\n\n"
                "Probing the VISA/GPIB bus with *IDN? can collide with an "
                "active measurement.\n\n"
                "Run the VISA Bus Scan anyway?",
                icon='warning',
                default='no',
                parent=self.root,
            )
            if not proceed:
                self.status_var.set(
                    "VISA Bus Scan cancelled — measurement active."
                )
                return
        self._launch_steps([sid])

    def _start_all_remaining(self):
        if self._running:
            return
        pending = [sid for sid in STEP_ORDER if sid not in self.step_results]
        target = pending if pending else list(STEP_ORDER)
        if self.measurement_active and "visa_scanner" in target:
            # Never auto-probe the bus uninvited during an active measurement,
            # and never overwrite an existing completed VISA scan (I2).
            if not self._has_real_result("visa_scanner"):
                self.step_results["visa_scanner"] = make_skipped_result(
                    "visa_scanner",
                    reason="Auto-skipped because a measurement is active",
                )
                self.report_meta = get_machine_context(
                    measurement_active=self.measurement_active
                )
            target = [sid for sid in target if sid != "visa_scanner"]
        if not target:
            self._show_step(len(self.step_ids) - 1)
            return
        self._launch_steps(target, advance_to_summary=True)

    def _launch_steps(self, step_ids, advance_to_summary=False):
        """Run one or more steps on a background worker thread.

        Tk widgets are touched ONLY from the main thread via self.queue and a
        single self.root.after poll chain.
        """
        if self.worker is not None and self.worker.is_alive():
            return

        options_by_step = {
            sid: self._collect_step_options(sid) for sid in step_ids
        }
        use_prev_snap = (len(step_ids) == 1)
        worker_state = {}
        if use_prev_snap and "connected_devices_snapshot" in self.shared_state:
            worker_state["connected_devices_snapshot"] = (
                self.shared_state["connected_devices_snapshot"]
            )

        self.cancel_event = threading.Event()
        self._running = True
        self._advance_to_summary = bool(advance_to_summary)
        self._refresh_step_rail()
        self._update_nav_buttons()
        self.progress.config(mode='indeterminate')
        self.progress.start(40)

        cancel_ev = self.cancel_event

        def work():
            try:
                for sid in step_ids:
                    if cancel_ev.is_set():
                        # I1: leave unstarted steps pending so user can resume.
                        break
                    self.queue.put(("__step_start__", sid))
                    res = run_diagnostic_step(
                        sid,
                        options=options_by_step[sid],
                        emit=lambda line: self.queue.put(("__line__", line)),
                        state=worker_state,
                        cancel_event=cancel_ev,
                        use_previous_snapshot=use_prev_snap,
                    )
                    snap = worker_state.get("connected_devices_snapshot")
                    self.queue.put(("__step_done__", sid, res, snap))
            except Exception as exc:                        # pragma: no cover
                self.queue.put(("__line__", f"Diagnostic runner error: {exc}"))
            finally:
                self.queue.put(("__all_done__",))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()
        self.after_id = self.root.after(self.POLL_MS, self._drain)

    def _drain(self):
        """Consume worker queue items on the Tk main thread."""
        self.after_id = None
        try:
            while True:
                item = self.queue.get_nowait()
                tag = item[0]
                if tag == "__step_start__":
                    sid = item[1]
                    step = STEP_BY_ID[sid]
                    self.current_index = self.step_ids.index(sid)
                    self._refresh_step_rail()
                    self.step_card.configure(
                        text=f"Step {step['number']} of {len(DIAGNOSTIC_STEPS)}"
                             f" — {step['module_file']}"
                    )
                    self.step_title_var.set(step["title"])
                    self.step_badge_var.set(step["safety_badge"])
                    self.step_badge_lbl.configure(
                        foreground=(
                            self.CLR_STATUS_WARN if step["kind"] == "visa_scan"
                            else self.CLR_STATUS_OK
                        )
                    )
                    self.step_what_var.set(step["what"])
                    self.step_runs_var.set(step["what_it_runs"])
                    self._build_step_options_ui(sid)
                    self._set_console_text("")
                    self.headline.configure(foreground=self.CLR_FG_LIGHT)
                    self.headline_var.set(f"Running {step['title']}...")
                    self.status_var.set(
                        f"Running Step {step['number']} of "
                        f"{len(DIAGNOSTIC_STEPS)}..."
                    )
                elif tag == "__line__":
                    self._append_console_line(item[1])
                elif tag == "__step_done__":
                    sid, res, snap = item[1], item[2], item[3]
                    # I2: if a re-run was cancelled mid-step, keep a previous
                    # completed result instead of replacing it with partial/cancelled.
                    kept_previous = False
                    if (res.get("status") == "cancelled"
                            and self._has_real_result(sid)):
                        kept_previous = True
                    else:
                        self.step_results[sid] = res
                    if snap is not None:
                        self.shared_state["connected_devices_snapshot"] = snap
                    self.report_meta = get_machine_context(
                        measurement_active=self.measurement_active
                    )
                    self._refresh_step_rail()
                    # I3: only update the headline for the step on screen.
                    if sid == self._current_step_id():
                        if kept_previous:
                            self.headline.configure(
                                foreground=self.CLR_STATUS_WARN
                            )
                            self.headline_var.set(
                                "Re-run cancelled — previous completed result kept."
                            )
                            self.status_var.set("Cancelled; previous result kept.")
                        else:
                            self._apply_step_headline(res)
                elif tag == "__all_done__":
                    self._finish_run()
                    return
        except queue.Empty:
            pass
        except Exception as exc:                            # pragma: no cover
            # N9: never leave the UI stuck in running state on drain error.
            self.status_var.set(f"Display update error: {exc}")
            self._finish_run()
            return
        self.after_id = self.root.after(self.POLL_MS, self._drain)

    def _finish_run(self):
        self._running = False
        self.progress.stop()
        completed = summarize_results(self.step_results)["completed_count"]
        pct = int(round(100.0 * completed / len(DIAGNOSTIC_STEPS)))
        self.progress.config(mode='determinate', value=pct)
        if self._advance_to_summary and not self.cancel_event.is_set():
            self._show_step(len(self.step_ids) - 1)
        else:
            self._refresh_step_rail()
            self._update_nav_buttons()

    def _stop_run(self):
        if self._running:
            self.cancel_event.set()
            self.status_var.set("Stopping...")

    # -- copy & save --

    def _copy_console(self):
        text = self.console.get('1.0', 'end-1c')
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Console output copied to clipboard.")

    def _copy_txt(self):
        meta = self.report_meta or get_machine_context(
            measurement_active=self.measurement_active
        )
        text = build_text_report(self.step_results, meta=meta)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Complete TXT report copied to clipboard.")

    def _copy_json(self):
        meta = self.report_meta or get_machine_context(
            measurement_active=self.measurement_active
        )
        payload = build_json_report(self.step_results, meta=meta)
        text = (
            json.dumps(payload, indent=2, ensure_ascii=True, allow_nan=False)
            + "\n"
        )
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Complete JSON context copied to clipboard.")

    def _save_txt_as(self):
        path = filedialog.asksaveasfilename(
            title="Save Full System Diagnostics Report (Text)",
            defaultextension=".txt",
            initialfile=datetime.now().strftime(
                "pica_full_diagnostics_%Y%m%d_%H%M%S.txt"
            ),
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            meta = self.report_meta or get_machine_context(
                measurement_active=self.measurement_active
            )
            save_text_report(self.step_results, path, meta=meta)
        except OSError as exc:
            messagebox.showerror("Could not save text report", str(exc))
            return
        self.status_var.set(f"Saved TXT report to {os.path.basename(path)}")

    def _save_json_as(self):
        path = filedialog.asksaveasfilename(
            title="Save Full System Diagnostics Context (JSON)",
            defaultextension=".json",
            initialfile=datetime.now().strftime(
                "pica_full_diagnostics_%Y%m%d_%H%M%S.json"
            ),
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            meta = self.report_meta or get_machine_context(
                measurement_active=self.measurement_active
            )
            save_json_report(self.step_results, path, meta=meta)
        except OSError as exc:
            messagebox.showerror("Could not save JSON report", str(exc))
            return
        self.status_var.set(f"Saved JSON context to {os.path.basename(path)}")

    # -- lifecycle --

    def _on_closing(self):
        self.cancel_event.set()
        for attr in ("after_id", "_close_after_id"):
            cid = getattr(self, attr, None)
            setattr(self, attr, None)
            if cid is not None:
                try:
                    self.root.after_cancel(cid)
                except Exception:
                    pass

        # I4: if a worker (especially VISA scan) is still finishing, hide the
        # window and wait up to ~3 s so VISA handles close cleanly before exit.
        worker = self.worker
        if worker is not None and worker.is_alive():
            try:
                self.root.withdraw()
            except Exception:
                pass
            self._wait_for_worker_and_destroy(remaining=60)
            return
        self.root.destroy()

    def _wait_for_worker_and_destroy(self, remaining):
        worker = self.worker
        if worker is None or not worker.is_alive() or remaining <= 0:
            self._close_after_id = None
            try:
                self.root.destroy()
            except Exception:
                pass
            return
        try:
            self._close_after_id = self.root.after(
                50, lambda: self._wait_for_worker_and_destroy(remaining - 1)
            )
        except tk.TclError:
            pass


def main(argv=None):
    args = parse_cli_args(_resolve_main_argv(argv))
    root = tk.Tk()
    FullSystemDiagnosticsGUI(root, measurement_active=args.measurement_active)
    root.mainloop()


if __name__ == "__main__":
    main()
