"""
Module: VISA_Instrument_Scanner_GUI.py
Purpose: Standalone read-only VISA / GPIB instrument scanner GUI with live
         row-by-row streaming, KNOWN_INSTRUMENTS identification, secondary
         GPIB filtering, protected-address awareness, optional module
         requirement highlighting, and read-only T/P snapshot.

Zero dependency on pica.main_v2 or pica.main: runs cleanly both directly as
`python pica/utils/VISA_Instrument_Scanner_GUI.py` and when spawned via
multiprocessing.Process from a launcher or CCR module.
"""

# -------------------------------------------------------------------------------
# Name:         VISA Instrument Scanner GUI
# Purpose:      Standalone PICA VISA/GPIB bus scanner (read-only)
# Author:       Prathamesh Deshmukh
# Created:      21/12/2026
# Version:      V: 1.0
# -------------------------------------------------------------------------------

import argparse
import csv
import importlib.util
import json
import math
import multiprocessing
import os
import queue
import re
import sys
import tempfile
import threading
import time
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter import font as tkfont
    TK_AVAILABLE = True
except ImportError:  # headless environments without tkinter
    tk = None
    ttk = None
    tkfont = None
    filedialog = None
    messagebox = None
    TK_AVAILABLE = False


PROGRAM_VERSION = "1.0.0"

# -------------------------------------------------------------------------------
#  Lazy PyVISA discovery (avoids ~0.7 s import on startup / headless tests)
# -------------------------------------------------------------------------------
pyvisa = None
try:
    PYVISA_AVAILABLE = importlib.util.find_spec("pyvisa") is not None
except ValueError:  # already in sys.modules without a spec (e.g. a stand-in)
    PYVISA_AVAILABLE = True


def _load_pyvisa():
    """Import pyvisa on first use; returns the module or None."""
    global pyvisa, PYVISA_AVAILABLE
    if pyvisa is None and PYVISA_AVAILABLE:
        try:
            import pyvisa as _pyvisa
            pyvisa = _pyvisa
        except Exception:
            PYVISA_AVAILABLE = False
    return pyvisa


# -------------------------------------------------------------------------------
#  Paths (standalone, compatible with pica/main_v2.py JSON schemas)
# -------------------------------------------------------------------------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PICA_DIR = os.path.dirname(SCRIPT_DIR)
REPO_ROOT = os.path.dirname(PICA_DIR)
LOCAL_DATA_DIR = os.path.join(PICA_DIR, "local_data")

# Primary path requested for local persistent data, plus the legacy location
# currently read by pica/main_v2.py so both stay 100% compatible.
PROTECTED_ADDRESS_FILE = os.path.join(LOCAL_DATA_DIR, "launcher_protected_gpib.json")
LEGACY_PROTECTED_ADDRESS_FILE = os.path.join(PICA_DIR, "launcher_protected_gpib.json")

PRESSURE_GAUGE_FILE = os.path.join(LOCAL_DATA_DIR, "launcher_pressure_gauge.json")
LEGACY_PRESSURE_GAUGE_FILE = os.path.join(PICA_DIR, "launcher_pressure_gauge.json")


# -------------------------------------------------------------------------------
#  Instrument identification catalog (matched by *IDN? content, never address)
# -------------------------------------------------------------------------------
KNOWN_INSTRUMENTS = [
    ("Lakeshore 350",        ["MODEL350", "MODEL 350"]),
    ("Lakeshore 340",        ["MODEL340", "MODEL 340"]),
    ("Cryocon 34",           [("CRYOCON", "34"), ("CRYO-CON", "34")]),
    ("Keithley 2400",        ["MODEL 2400"]),
    ("Keithley 6221",        ["MODEL 6221"]),
    ("Keithley 2182",        ["MODEL 2182"]),
    ("Keithley 6517B",       ["MODEL 6517"]),
    ("Keysight E4980A",      ["E4980"]),
    ("Keysight E4991B",      ["E4991"]),
    ("Novocontrol Alpha-AN", ["NOVOCONTROL", "ALPHA-AN", "ALPHA ANALYZER"]),
    ("SR830 Lock-in",        ["SR830"]),
    ("Tektronix AFG3022B",   ["AFG3022"]),
    # Keithley 197A has no *IDN?; its interface card returns a pending reading.
    ("Keithley 197A",        ["DCV+", "ACV+", "DCA+", "ACA+", "OHM+"]),
]
_KNOWN_INSTRUMENT_NAMES = frozenset(name for name, _ in KNOWN_INSTRUMENTS)

# Optional short aliases accepted by --needed CLI argument.
NEEDED_ALIASES = {
    "l350": "Lakeshore 350",
    "ls350": "Lakeshore 350",
    "lakeshore350": "Lakeshore 350",
    "l340": "Lakeshore 340",
    "ls340": "Lakeshore 340",
    "lakeshore340": "Lakeshore 340",
    "cc34": "Cryocon 34",
    "cryocon34": "Cryocon 34",
    "cryo-con 34": "Cryocon 34",
    "k2400": "Keithley 2400",
    "k6221": "Keithley 6221",
    "k2182": "Keithley 2182",
    "k6517": "Keithley 6517B",
    "k6517b": "Keithley 6517B",
    "k197": "Keithley 197A",
    "k197a": "Keithley 197A",
    "e4980": "Keysight E4980A",
    "e4980a": "Keysight E4980A",
    "e4991": "Keysight E4991B",
    "e4991b": "Keysight E4991B",
    "alpha": "Novocontrol Alpha-AN",
    "alpha-an": "Novocontrol Alpha-AN",
    "alphaan": "Novocontrol Alpha-AN",
    "sr830": "SR830 Lock-in",
    "afg3022": "Tektronix AFG3022B",
    "afg3022b": "Tektronix AFG3022B",
}

# In-source override for GPIB primary addresses that must never be opened.
SKIP_GPIB_ADDRESSES = set()

# Safe VISA resource prefixes for *IDN? auto-probing (ASRL excluded by default).
PROBE_RESOURCE_PREFIXES = ("GPIB", "USB", "TCPIP")

# Short per-resource *IDN? timeout so unresponsive addresses never stall scans.
# The Keysight VISA of the lab PC waits about 2 s all the same (28 Dec 2026).
IDN_TIMEOUT_MS = 900
TEMP_TIMEOUT_MS = 1500
GAUGE_TIMEOUT_MS = 1500

# Alpha-AN at GPIB 10 uses EOI-only framing (no newline terminators) and
# terminates replies with a NUL byte; proven read-only safe on *IDN? (Oct 2026).
ALPHA_EOI_GPIB_ADDRESSES = frozenset({10})


def _brief_visa_error(exc):
    """Return a concise, ASCII-safe reason for a non-timeout VISA probe error."""
    msg = str(exc or "").strip()
    up = msg.upper()
    if "TMO" in up or "TIMEOUT" in up or "TIMED OUT" in up:
        return None
    m = re.search(r"(VI_ERROR_[A-Z0-9_]+)", up)
    if m:
        return m.group(1)
    if not msg:
        return exc.__class__.__name__
    first = " ".join(msg.splitlines()[0].split())
    return first[:48]


def _query_idn_safe(inst, addr=None):
    """Send read-only *IDN? with instrument-appropriate framing and safe decode.

    Returns (idn_or_none, error_brief_or_none). Never raises.
    """
    if addr in ALPHA_EOI_GPIB_ADDRESSES:
        try:
            inst.read_termination = ""
            inst.write_termination = ""
            inst.send_end = True
        except Exception:
            pass
    try:
        raw_reply = inst.query("*IDN?")
        cleaned = str(raw_reply).strip("\x00 \r\n\t") if raw_reply is not None else ""
        if "6517" in re.sub(r"(.)\1+", r"\1", cleaned) and "MODEL 6517" not in cleaned:
            # A 6517B with doubled characters (lab, 29 Dec 2026): a line feed cures it.
            inst.read_termination = inst.write_termination = "\n"
            cleaned = str(inst.query("*IDN?")).strip()
        return (cleaned or None), None
    except UnicodeDecodeError:
        # Real PyVISA decodes replies as strict ASCII; fall back to raw bytes
        # decoded with replacement so non-ASCII vendor strings still surface.
        try:
            if hasattr(inst, "write") and hasattr(inst, "read_raw"):
                inst.write("*IDN?")
                raw_bytes = inst.read_raw()
                if isinstance(raw_bytes, (bytes, bytearray)):
                    cleaned = raw_bytes.decode("latin-1", errors="replace").strip("\x00 \r\n\t")
                    return (cleaned or None), None
        except Exception as inner:
            return None, _brief_visa_error(inner)
        return None, "non-ASCII reply"
    except Exception as exc:
        return None, _brief_visa_error(exc)


def _read_lakeshore_temp_k(inst):
    """Read Input A temperature in Kelvin, rejecting sensor-fault 0.00 K / RDGST != 0."""
    raw = str(inst.query("KRDG? A")).strip("\x00 \r\n\t")
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"invalid Kelvin reading: {val!r}")
    try:
        rdgst = str(inst.query("RDGST? A")).strip("\x00 \r\n\t")
        if rdgst and int(rdgst) != 0:
            raise ValueError(f"sensor fault RDGST? A={rdgst}")
    except ValueError:
        raise
    except Exception:
        pass
    return val


# Status text used for unresponsive addresses (neutral, non-alarming).
NO_REPLY_TEXT = "[no reply]"


def _idn_head(idn):
    """Return the vendor+model head of a *IDN? reply, upper-cased.

    For IEEE-488.2 replies (<vendor>,<model>,<serial>,<firmware>), only the
    first two comma-separated fields are returned so serial numbers cannot
    masquerade as model numbers. Free-text replies are returned whole.
    """
    text = str(idn or "").upper()
    parts = text.split(",")
    return ",".join(parts[:2]) if len(parts) > 2 else text


def _idn_short_name(idn):
    """Short human-readable chip label for an unrecognised *IDN? reply."""
    text = str(idn or "")
    parts = [f.strip() for f in text.split(",") if f.strip()]
    name = " ".join(parts[:2]) if len(parts) > 2 else text.strip()
    name = " ".join(name.split())
    return name[:28] if len(name) > 28 else name


def _idn_matches(head, pattern):
    """True if one KNOWN_INSTRUMENTS pattern matches an identity head."""
    if isinstance(pattern, (tuple, list)):
        return all(part.upper() in head for part in pattern)
    return pattern.upper() in head


def identify_instrument(idn):
    """Identify an instrument from its *IDN? reply.

    Returns (display_name, is_known). Returns (None, False) for empty input.
    """
    if not idn or not str(idn).strip():
        return None, False
    head = _idn_head(idn)
    for name, subs in KNOWN_INSTRUMENTS:
        if any(_idn_matches(head, s) for s in subs):
            return name, True
    return _idn_short_name(idn), False


def gpib_address_of(resource):
    """Return the integer GPIB primary address of a VISA resource, or None.

    Handles full (GPIB0::12::INSTR), bare (GPIB0::12), and secondary
    (GPIB0::12::7::INSTR) forms.
    """
    m = re.search(r"GPIB\d*::(\d+)(?:::|$)", str(resource or "").upper())
    return int(m.group(1)) if m else None


_GPIB_SECONDARY_RE = re.compile(r"^GPIB\d*::\d+::\d+(?:::|$)", re.IGNORECASE)


def is_secondary_gpib(resource):
    """True for a GPIB secondary-address resource (e.g. GPIB1::12::5::INSTR or GPIB1::12::5)."""
    return bool(_GPIB_SECONDARY_RE.match(str(resource or "").strip()))


def is_asrl_resource(resource):
    """True for serial (ASRL) VISA resources."""
    return str(resource or "").strip().upper().startswith("ASRL")


def is_probeable(resource):
    """True if this resource kind is safe to send a *IDN? query."""
    return str(resource or "").strip().upper().startswith(PROBE_RESOURCE_PREFIXES)


# Private aliases matching pica/main_v2.py naming.
_gpib_address_of = gpib_address_of
_is_secondary_gpib = is_secondary_gpib
_is_probeable = is_probeable


# -------------------------------------------------------------------------------
#  Protected GPIB addresses (compatible with pica/main_v2.py JSON schema)
# -------------------------------------------------------------------------------
def _read_protected_file(path):
    """Read one protected-address JSON file. Never raises."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return set()
    addresses = data.get("skip_addresses") if isinstance(data, dict) else None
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
    """Load protected GPIB primary addresses. Never raises.

    When path is supplied explicitly, only that file is read.
    When path is None, both pica/local_data/launcher_protected_gpib.json and
    the legacy pica/launcher_protected_gpib.json (used by main_v2.py) are read
    and unioned.
    """
    if path is not None:
        return _read_protected_file(path)
    out = set()
    for candidate in (PROTECTED_ADDRESS_FILE, LEGACY_PROTECTED_ADDRESS_FILE):
        if os.path.exists(candidate):
            out |= _read_protected_file(candidate)
    return out


def save_protected_addresses(addresses, path=None):
    """Persist protected GPIB primary addresses in main_v2.py-compatible JSON.

    When ``path`` is None, writes BOTH ``pica/local_data/launcher_protected_gpib.json``
    and ``pica/launcher_protected_gpib.json`` (read by ``pica/main_v2.py``) so
    protected entries stay synchronized across tools even on a fresh install.

    Writes atomically via a same-directory temporary file and ``os.replace()``.
    Returns True if all targets succeeded, False otherwise. Never raises.
    """
    cleaned = set()
    try:
        items = list(addresses or ())
    except TypeError:
        return False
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
    targets = (
        [path]
        if path is not None
        else [PROTECTED_ADDRESS_FILE, LEGACY_PROTECTED_ADDRESS_FILE]
    )
    ok = True
    for target in targets:
        tmp_path = None
        try:
            parent = os.path.dirname(os.path.abspath(target))
            if parent:
                os.makedirs(parent, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=".tmp_protected_", suffix=".json", dir=parent
            )
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        except Exception:
            ok = False
        finally:
            if tmp_path is not None:
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
    return ok


# -------------------------------------------------------------------------------
#  Read-only Pfeiffer TPG 361 pressure gauge helpers (never writes config)
# -------------------------------------------------------------------------------
GAUGE_UNITS = {0: "mbar", 1: "Torr", 2: "Pa", 3: "micron", 4: "hPa", 5: "Volt"}
GAUGE_STATUS = {
    0: "Measurement data okay",
    1: "Underrange",
    2: "Overrange",
    3: "Sensor error",
    4: "Sensor off",
    5: "No sensor",
    6: "Identification error",
}
GAUGE_ACK = "\x06"
GAUGE_NAK = "\x15"
GAUGE_ENQ = b"\x05"
GAUGE_TCP_PORT = 8000


def normalise_gauge_resource(text):
    """Normalise user-entered gauge address to a VISA resource string."""
    t = (text or "").strip()
    if not t:
        return ""
    up = t.upper()
    if "::" in up:
        if up.startswith("ASRL"):
            return up if up.endswith("::INSTR") else up + "::INSTR"
        return t
    m = re.fullmatch(r"(?:ASRL|COM)?\s*(\d+)", up)
    if m:
        return f"ASRL{int(m.group(1))}::INSTR"
    m = re.fullmatch(r"([A-Za-z0-9.\-]+)(?::(\d+))?", t)
    if m:
        port = int(m.group(2)) if m.group(2) else GAUGE_TCP_PORT
        return f"TCPIP0::{m.group(1)}::{port}::SOCKET"
    return t


def is_network_gauge(resource):
    """True for an Ethernet (TCPIP) gauge resource."""
    return (resource or "").strip().upper().startswith("TCPIP")


def load_pressure_gauge(path=None):
    """Read the opt-in pressure gauge config (read-only), or None."""
    candidates = [path] if path is not None else [
        PRESSURE_GAUGE_FILE, LEGACY_PRESSURE_GAUGE_FILE
    ]
    for candidate in candidates:
        if not candidate or not os.path.exists(candidate):
            continue
        try:
            with open(candidate, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        resource = data.get("resource")
        if not isinstance(resource, str) or not resource.strip():
            continue
        try:
            baud = int(data.get("baud", 9600))
        except (TypeError, ValueError):
            baud = 9600
        return {"resource": normalise_gauge_resource(resource), "baud": baud}
    return None


def _gauge_query(inst, mnemonic):
    """One read-only Pfeiffer mnemonic / ACK / ENQ / data exchange."""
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
    """Read one pressure snapshot from a configured Pfeiffer TPG 361."""
    out = {"pressure": None, "units": None, "source": None, "error": None}
    inst = None
    try:
        inst = rm.open_resource(gauge["resource"])
        inst.timeout = GAUGE_TIMEOUT_MS
        if not is_network_gauge(gauge["resource"]):
            try:
                visa_mod = _load_pyvisa()
                inst.baud_rate = gauge["baud"]
                inst.data_bits = 8
                if visa_mod is not None and hasattr(visa_mod, "constants"):
                    inst.parity = visa_mod.constants.Parity.none
                    inst.stop_bits = visa_mod.constants.StopBits.one
            except Exception:
                pass
        inst.write_termination = "\r\n"
        inst.read_termination = "\r\n"

        try:
            unit_code = int(_gauge_query(inst, "UNI"))
        except Exception:
            unit_code = 0
        out["units"] = GAUGE_UNITS.get(unit_code, f"unit-{unit_code}")

        status_str, value_str = (_gauge_query(inst, "PR1").split(",") + [""])[:2]
        status = int(status_str)
        if status == 0:
            out["pressure"] = float(value_str)
            out["source"] = f"Pfeiffer TPG 361 - {gauge['resource']}"
        else:
            out["error"] = GAUGE_STATUS.get(status, f"status {status}")
    except Exception as e:
        out["error"] = str(e) or e.__class__.__name__
    finally:
        if inst is not None:
            try:
                inst.close()
            except Exception:
                pass
    return out


# -------------------------------------------------------------------------------
#  Formatting & ASCII-safe export helpers
# -------------------------------------------------------------------------------
def _ascii(text):
    """Convert text safely to ASCII for CSV/JSON/clipboard outputs."""
    return (
        str(text)
        .replace("\u00b7", "-")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .encode("ascii", "replace")
        .decode("ascii")
    )


def format_elapsed_ms(elapsed_ms):
    """Format a per-resource duration in ms or s."""
    if elapsed_ms is None:
        return "-"
    if elapsed_ms < 1000:
        return f"{elapsed_ms:.0f} ms"
    return f"{elapsed_ms / 1000.0:.2f} s"


def format_elapsed_s(elapsed_s):
    """Format total scan duration cleanly."""
    if elapsed_s is None:
        return "-"
    if elapsed_s < 1.0:
        return f"{elapsed_s * 1000.0:.0f} ms"
    return f"{elapsed_s:.2f} s"


def format_scan_row(resource, name, reply, elapsed_ms=None):
    """Format one aligned ASCII row for clipboard or log output."""
    t_str = format_elapsed_ms(elapsed_ms) if elapsed_ms is not None else ""
    return f"{_ascii(resource):<28}{_ascii(name):<28}{_ascii(reply):<48}{t_str:>10}"


def format_scan_table(result):
    """Build a complete ASCII table summary of a scan result dict."""
    lines = [
        f"PICA VISA Instrument Scanner v{PROGRAM_VERSION}",
        f"Timestamp: {result.get('timestamp_iso') or result.get('timestamp', '-')}",
        f"Elapsed:   {format_elapsed_s(result.get('elapsed_s'))}",
        "",
        format_scan_row("RESOURCE", "INSTRUMENT", "STATUS / *IDN? REPLY", None)[:-10]
        + f"{'TIME':>10}",
        "-" * 114,
    ]
    for row in result.get("rows") or []:
        lines.append(
            format_scan_row(
                row.get("resource", ""),
                row.get("name", "-"),
                row.get("reply", ""),
                row.get("elapsed_ms"),
            )
        )
    if not (result.get("rows") or []):
        lines.append("No VISA resources listed.")
    lines.append("-" * 114)
    if result.get("temperature") is not None:
        lines.append(
            f"Temperature: {result['temperature']:.3f} {result.get('temp_units', 'K')} "
            f"({_ascii(result.get('temp_source') or '')})"
        )
    if result.get("pressure") is not None:
        lines.append(
            f"Pressure:    {result['pressure']:.2E} {result.get('pressure_units', '')} "
            f"({_ascii(result.get('pressure_source') or '')})"
        )
    elif result.get("pressure_error"):
        lines.append(f"Pressure:    {_ascii(result['pressure_error'])}")
    n_sec = result.get("secondary_skipped") or 0
    if n_sec:
        lines.append(f"Secondary GPIB addresses skipped: {n_sec}")
    return "\n".join(lines) + "\n"


def export_scan_json(result, path):
    """Write scan result dict as ASCII-safe JSON."""
    payload = {
        "scanner_version": PROGRAM_VERSION,
        "timestamp": result.get("timestamp"),
        "timestamp_iso": result.get("timestamp_iso"),
        "elapsed_s": result.get("elapsed_s"),
        "timeout_ms": result.get("timeout_ms"),
        "skip_secondary": result.get("skip_secondary"),
        "skip_asrl": result.get("skip_asrl"),
        "secondary_skipped": result.get("secondary_skipped", 0),
        "asrl_skipped": result.get("asrl_skipped", 0),
        "protected_skipped": result.get("protected_skipped", 0),
        "resources": list(result.get("resources") or []),
        "detected": dict(result.get("detected") or {}),
        "unknown": dict(result.get("unknown") or {}),
        "skipped": list(result.get("skipped") or []),
        "skip_reason": {k: _ascii(v) for k, v in (result.get("skip_reason") or {}).items()},
        "idns": {k: (_ascii(v) if v is not None else None)
                 for k, v in (result.get("idns") or {}).items()},
        "probe_s": dict(result.get("probe_s") or {}),
        "rows": [
            {k: (_ascii(v) if isinstance(v, str) else v) for k, v in row.items()}
            for row in (result.get("rows") or [])
        ],
        "temperature": result.get("temperature"),
        "temp_units": _ascii(result.get("temp_units") or "K"),
        "temp_source": _ascii(result.get("temp_source")) if result.get("temp_source") else None,
        "pressure": result.get("pressure"),
        "pressure_units": _ascii(result.get("pressure_units")) if result.get("pressure_units") else None,
        "pressure_source": _ascii(result.get("pressure_source")) if result.get("pressure_source") else None,
        "pressure_error": _ascii(result.get("pressure_error")) if result.get("pressure_error") else None,
        "error": _ascii(result.get("error")) if result.get("error") else None,
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=True)
        fh.write("\n")


def export_scan_csv(result, path):
    """Write scan table rows as ASCII-safe CSV."""
    fieldnames = ["Resource", "Instrument", "Status", "Reply", "Elapsed_ms", "Needed"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(fieldnames)
        for row in result.get("rows") or []:
            elapsed = row.get("elapsed_ms")
            writer.writerow([
                _ascii(row.get("resource", "")),
                _ascii(row.get("name", "")),
                _ascii(row.get("status", "")),
                _ascii(row.get("reply", "")),
                f"{elapsed:.1f}" if isinstance(elapsed, (int, float)) else "",
                "yes" if row.get("is_needed") else "no",
            ])


# -------------------------------------------------------------------------------
#  CLI argument parsing
# -------------------------------------------------------------------------------
def normalize_needed_list(raw_items):
    """Normalise comma-separated instrument names/aliases to canonical names."""
    if not raw_items:
        return []
    canonical_by_lower = {name.lower(): name for name in _KNOWN_INSTRUMENT_NAMES}
    if isinstance(raw_items, str):
        tokens = [raw_items]
    else:
        tokens = list(raw_items)
    out = []
    seen = set()
    for token in tokens:
        for part in str(token).split(","):
            item = part.strip()
            if not item:
                continue
            low = item.lower()
            name = canonical_by_lower.get(low) or NEEDED_ALIASES.get(low) or item
            if name not in seen:
                seen.add(name)
                out.append(name)
    return out


def parse_cli_args(argv=None):
    """Parse optional CLI flags for launching from main_v2.py or CCR modules."""
    parser = argparse.ArgumentParser(
        description="Standalone PICA read-only VISA/GPIB instrument scanner."
    )
    parser.add_argument(
        "--needed",
        action="append",
        default=[],
        help="Comma-separated instrument names or aliases required by caller "
             "(e.g. 'Lakeshore 350,Keithley 2400' or 'l340,k6517b').",
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Optional custom window title.",
    )
    parser.add_argument(
        "--no-autostart",
        action="store_true",
        help="Open the window without immediately running a scan.",
    )
    parser.add_argument(
        "--measurement-active",
        action="store_true",
        help="Indicate a measurement is running: disables auto-scan and asks "
             "for confirmation before every Rescan.",
    )
    parser.add_argument(
        "--include-secondary",
        action="store_true",
        help="Start with secondary GPIB address filtering disabled.",
    )
    parser.add_argument(
        "--include-asrl",
        action="store_true",
        help="Start with ASRL serial port skipping disabled (use with care).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=IDN_TIMEOUT_MS,
        help=f"Per-resource *IDN? timeout in ms (default: {IDN_TIMEOUT_MS}).",
    )
    args, _unknown = parser.parse_known_args(argv)
    args.needed = normalize_needed_list(args.needed)
    args.timeout = max(100, min(30000, int(args.timeout)))
    return args


def _normalize_gauge_dict(gauge):
    """Normalize a caller-supplied gauge config dict or return None."""
    if not gauge or not isinstance(gauge, dict):
        return None
    resource = normalise_gauge_resource(gauge.get("resource", ""))
    if not resource:
        return None
    try:
        baud = int(gauge.get("baud", 9600))
    except (TypeError, ValueError):
        baud = 9600
    return {"resource": resource, "baud": baud}


# -------------------------------------------------------------------------------
#  Headless, thread-safe VISA scan engine
# -------------------------------------------------------------------------------
def scan_instruments(
    skip_addresses=None,
    gauge=None,
    progress=None,
    skip_secondary=True,
    skip_asrl=True,
    timeout_ms=IDN_TIMEOUT_MS,
    read_tp=True,
    needed=None,
    protected_path=None,
    rm_factory=None,
    cancel_event=None,
    protected_provider=None,
    unprotected_addresses=None,
):
    """Perform one read-only VISA bus scan. Safe to run in a worker thread.

    Events emitted to ``progress(event_dict)`` in order:
      - ``{'type': 'start', 'total': int, 'secondary_skipped': int, 'protected': list[int]}``
      - ``{'type': 'row', 'index': int, 'total': int, 'resource': str, 'name': str,
           'chip': str|None, 'status': 'ok'|'new'|'no_reply'|'skipped',
           'reply': str, 'elapsed_ms': float|None, 'elapsed_s': float|None,
           'is_known': bool, 'is_needed': bool}``
      - ``{'type': 'tp_pending', 'total': int}`` (only if read_tp and a T/P device applies)
      - ``{'type': 'done', 'result': dict}``

    Never raises for individual resource timeouts or callback exceptions.
    Never opens protected GPIB addresses.
    """
    started = time.perf_counter()
    now = datetime.now()
    needed_set = set(normalize_needed_list(needed))
    timeout_ms = max(100, int(timeout_ms))

    def emit(event):
        if progress is None:
            return
        try:
            progress(event)
        except Exception:
            pass

    def is_cancelled():
        return cancel_event is not None and cancel_event.is_set()

    unprotected = set()
    for item in (unprotected_addresses or ()):
        try:
            addr = int(item)
            if 0 <= addr <= 30:
                unprotected.add(addr)
        except (TypeError, ValueError):
            continue

    protected = set(SKIP_GPIB_ADDRESSES)
    protected |= load_protected_addresses(protected_path)
    for item in (skip_addresses or ()):
        try:
            addr = int(item)
            if 0 <= addr <= 30:
                protected.add(addr)
        except (TypeError, ValueError):
            continue
    protected -= unprotected

    def current_protected():
        if protected_provider is not None:
            try:
                live = set(protected_provider())
                return live | set(SKIP_GPIB_ADDRESSES)
            except Exception:
                pass
        return protected

    result = {
        "available": PYVISA_AVAILABLE or (rm_factory is not None),
        "error": None,
        "cancelled": False,
        "resources": [],
        "rows": [],
        "skipped": [],
        "secondary_skipped": 0,
        "asrl_skipped": 0,
        "protected_skipped": 0,
        "detected": {name: None for name, _ in KNOWN_INSTRUMENTS},
        "idns": {},
        "skip_reason": {},
        "unknown": {},
        "probe_s": {},
        "elapsed_s": None,
        "timeout_ms": timeout_ms,
        "skip_secondary": bool(skip_secondary),
        "skip_asrl": bool(skip_asrl),
        "protected_addresses": sorted(protected),
        "temperature": None,
        "temp_units": "K",
        "temp_source": None,
        "pressure": None,
        "pressure_units": None,
        "pressure_source": None,
        "pressure_error": None,
        "timestamp": now.strftime("%H:%M:%S"),
        "timestamp_iso": now.isoformat(timespec="seconds"),
    }

    if not result["available"]:
        result["error"] = "PyVISA not installed"
        result["elapsed_s"] = time.perf_counter() - started
        emit({"type": "done", "result": result})
        return result

    if rm_factory is None:
        visa_mod = _load_pyvisa()
        if visa_mod is None:
            result["available"] = False
            result["error"] = "PyVISA not installed"
            result["elapsed_s"] = time.perf_counter() - started
            emit({"type": "done", "result": result})
            return result
        rm_factory = visa_mod.ResourceManager

    gauge_auto_loaded = gauge is None
    if gauge is None:
        gauge = load_pressure_gauge()
    elif gauge is False:
        gauge = None
    else:
        gauge = _normalize_gauge_dict(gauge)

    rm = None
    try:
        try:
            rm = rm_factory()
            resources = [str(r) for r in rm.list_resources()]
        except Exception as e:
            result["error"] = f"VISA backend error: {e}"
            return result

        if skip_secondary:
            kept = [r for r in resources if not is_secondary_gpib(r)]
            result["secondary_skipped"] = len(resources) - len(kept)
            resources = kept

        result["resources"] = resources
        total = len(resources)
        emit({
            "type": "start",
            "total": total,
            "secondary_skipped": result["secondary_skipped"],
            "protected": sorted(protected),
        })

        ls350_resource = None
        ls340_resource = None
        cryocon_resource = None
        done = 0

        def _prefer_primary(current, candidate):
            if current is None:
                return candidate
            if is_secondary_gpib(current) and not is_secondary_gpib(candidate):
                return candidate
            return current

        def record_row(res, name, chip, status, reply, elapsed_s=None, is_known=False):
            nonlocal done
            done += 1
            elapsed_ms = (elapsed_s * 1000.0) if elapsed_s is not None else None
            is_needed = bool(chip and chip in needed_set)
            row = {
                "type": "row",
                "index": done,
                "total": total,
                "resource": res,
                "name": name,
                "chip": chip,
                "status": status,
                "reply": reply,
                "elapsed_ms": elapsed_ms,
                "elapsed_s": elapsed_s,
                "is_known": is_known,
                "is_needed": is_needed,
            }
            result["rows"].append(row)
            emit(row)

        for res in resources:
            if is_cancelled():
                result["cancelled"] = True
                break

            upper_res = res.strip().upper()
            addr = gpib_address_of(res)
            live_protected = current_protected()
            if addr is not None and addr in live_protected:
                reason = "protected - never probed"
                result["skipped"].append(res)
                result["skip_reason"][res] = reason
                result["protected_skipped"] += 1
                record_row(res, "-", None, "skipped", reason)
                continue

            if gauge and upper_res == gauge["resource"].upper():
                reason = "pressure gauge - read by its own protocol"
                result["skipped"].append(res)
                result["skip_reason"][res] = reason
                record_row(res, "Pfeiffer TPG 361", None, "skipped", reason)
                continue

            if upper_res.endswith(("::INTFC", "::BACKPLANE")):
                reason = "VISA interface/backplane - skipped"
                result["skipped"].append(res)
                result["skip_reason"][res] = reason
                record_row(res, "-", None, "skipped", reason)
                continue

            if is_asrl_resource(res):
                if skip_asrl:
                    reason = "serial port skipped (default) - never auto-probed"
                    result["skipped"].append(res)
                    result["skip_reason"][res] = reason
                    result["asrl_skipped"] += 1
                    record_row(res, "-", None, "skipped", reason)
                    continue
            elif not is_probeable(res):
                reason = "non-SCPI resource kind - skipped"
                result["skipped"].append(res)
                result["skip_reason"][res] = reason
                record_row(res, "-", None, "skipped", reason)
                continue

            idn = None
            err_brief = None
            inst = None
            t0 = time.perf_counter()
            try:
                inst = rm.open_resource(res)
                inst.timeout = timeout_ms
                idn, err_brief = _query_idn_safe(inst, addr=addr)
            except Exception as exc:
                idn = None
                err_brief = _brief_visa_error(exc)
            finally:
                if inst is not None:
                    try:
                        inst.close()
                    except Exception:
                        pass
            probe_s = time.perf_counter() - t0
            result["idns"][res] = idn
            result["probe_s"][res] = probe_s

            if not idn:
                reply_txt = (
                    f"{NO_REPLY_TEXT} ({err_brief})" if err_brief else NO_REPLY_TEXT
                )
                record_row(res, "-", None, "no_reply", reply_txt, elapsed_s=probe_s)
                continue

            matched, is_known = identify_instrument(idn)
            if is_known:
                result["detected"][matched] = _prefer_primary(
                    result["detected"][matched], res
                )
                if matched == "Lakeshore 350":
                    ls350_resource = _prefer_primary(ls350_resource, res)
                elif matched == "Lakeshore 340":
                    ls340_resource = _prefer_primary(ls340_resource, res)
                elif matched == "Cryocon 34":
                    cryocon_resource = _prefer_primary(cryocon_resource, res)
                record_row(
                    res, matched, matched, "ok", idn,
                    elapsed_s=probe_s, is_known=True,
                )
            else:
                unk_key = matched
                if unk_key in result["unknown"] and result["unknown"][unk_key] != res:
                    unk_key = f"{matched} ({res})"
                result["unknown"][unk_key] = res
                record_row(
                    res, f"{matched} (new)", unk_key, "new", idn,
                    elapsed_s=probe_s, is_known=False,
                )

        if not result["cancelled"] and read_tp and (
            ls350_resource or ls340_resource or cryocon_resource or gauge
        ):
            emit({"type": "tp_pending", "total": total})

        if not result["cancelled"] and read_tp:
            for ls_res, ls_name in (
                (ls350_resource, "Lakeshore 350"),
                (ls340_resource, "Lakeshore 340"),
            ):
                if is_cancelled():
                    result["cancelled"] = True
                    break
                if not ls_res:
                    continue
                ls_addr = gpib_address_of(ls_res)
                if ls_addr is not None and ls_addr in current_protected():
                    continue
                inst = None
                try:
                    inst = rm.open_resource(ls_res)
                    inst.timeout = TEMP_TIMEOUT_MS
                    result["temperature"] = _read_lakeshore_temp_k(inst)
                    result["temp_source"] = f"{ls_name} - Input A"
                    break
                except Exception:
                    result["temperature"] = None
                finally:
                    if inst is not None:
                        try:
                            inst.close()
                        except Exception:
                            pass

            if is_cancelled():
                result["cancelled"] = True

        if (
            not result["cancelled"]
            and read_tp
            and result["temperature"] is None
            and cryocon_resource
        ):
            cc_addr = gpib_address_of(cryocon_resource)
            if cc_addr is not None and cc_addr in current_protected():
                cryocon_resource = None

        if (
            not result["cancelled"]
            and read_tp
            and result["temperature"] is None
            and cryocon_resource
        ):
            inst = None
            try:
                inst = rm.open_resource(cryocon_resource)
                inst.timeout = TEMP_TIMEOUT_MS
                temp = str(inst.query("INPUT? A")).strip()
                units = str(inst.query("INPUT A:UNITS?")).strip().upper()
                result["temperature"] = float(temp)
                result["temp_units"] = units[:1] or "K"
                result["temp_source"] = "Cryocon 34 - Input A"
            except Exception:
                result["temperature"] = None
            finally:
                if inst is not None:
                    try:
                        inst.close()
                    except Exception:
                        pass

        if not result["cancelled"] and read_tp and gauge:
            if is_cancelled():
                result["cancelled"] = True
            elif gauge_auto_loaded and skip_asrl and is_asrl_resource(gauge["resource"]):
                result["pressure_error"] = "serial skipped (Skip ASRL on)"
            else:
                reading = read_pressure_gauge(rm, gauge)
                result["pressure"] = reading["pressure"]
                result["pressure_units"] = reading["units"]
                result["pressure_source"] = reading["source"]
                result["pressure_error"] = reading["error"]
    except Exception as e:
        result["error"] = f"Scan error: {e}"
    finally:
        result["protected_addresses"] = sorted(current_protected())
        if rm is not None:
            try:
                rm.close()
            except Exception:
                pass
        result["elapsed_s"] = time.perf_counter() - started
        emit({"type": "done", "result": result})

    return result


# -------------------------------------------------------------------------------
#  Built-in GPIB Address Book (self-contained mirror of rack reference table)
# -------------------------------------------------------------------------------
ADDRESS_BOOK_SEEN = "21 Oct 2026"

ADDRESS_BOOK = [
    (0, "Never", "", "", "", "The PC's GPIB board (bus controller)"),
    (1, "Avoid", "", "", "", "Tektronix factory default"),
    (2, "Free", "", "", "", ""),
    (3, "Free", "", "", "", ""),
    (4, "Free", "", "", "", ""),
    (5, "Avoid", "", "", "", "Old Alpha-AN guess, never its real address; don't use"),
    (6, "Free", "", "", "", ""),
    (7, "Reserved", "Keithley 2182", "", "not recently", "Kept for the 2182"),
    (8, "In use", "SRS SR830 lock-in", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (9, "Avoid", "", "", "", "Agilent 34970A factory default"),
    (10, "In use", "Novocontrol Alpha-AN", "BDS GPIB0", "22 Oct 2026",
     "BDS PC bus, not the rack. Answers *IDN? (EOI-only); never probe mid-run"),
    (11, "In use", "Tektronix AFG3022B", "GPIB1", ADDRESS_BOOK_SEEN,
     "Switched on/off at the rack"),
    (12, "In use", "Lakeshore 350", "GPIB1", ADDRESS_BOOK_SEEN,
     "Also answers on every secondary address"),
    (13, "In use", "Keithley 6221", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (14, "Avoid", "", "", "", "Keithley 6485 factory default"),
    (15, "Avoid", "", "", "", "Old Lakeshore address, still in two Instrument_Control scripts"),
    (16, "Avoid", "", "", "", "Keithley 2000/2010/2700 factory default"),
    (17, "In use", "Keysight E4980A / E4991B", "GPIB1", ADDRESS_BOOK_SEEN,
     "E4980A on GPIB1 (was GPIB0). E4991B on BDS GPIB0, seen 22 Oct 2026"),
    (18, "Avoid", "", "", "", "Keithley 2450 factory default"),
    (19, "In use", "Lakeshore 340", "GPIB1", ADDRESS_BOOK_SEEN,
     "Was 12 before 3 Sep 2026; answers on every secondary"),
    (20, "In use", "Keithley 197A DMM", "GPIB1", ADDRESS_BOOK_SEEN,
     "No *IDN?: replies with a reading"),
    (21, "Never", "", "", "", "Controllers and Keysight adapters"),
    (22, "Avoid", "", "", "", "Agilent 3458A/34401A factory default"),
    (23, "In use", "Cryocon 34", "GPIB1", ADDRESS_BOOK_SEEN,
     "Was 12 before 3 Sep 2026"),
    (24, "In use", "Keithley 2400", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (25, "Free", "", "", "", ""),
    (26, "Free", "", "", "", ""),
    (27, "In use", "Keithley 6517B", "GPIB1", ADDRESS_BOOK_SEEN, ""),
    (28, "Free", "", "", "", ""),
    (29, "Free", "", "", "", ""),
    (30, "Never", "", "", "", "Used by some adapters (31 is invalid)"),
]

FREE_ADDRESSES_SAFEST_FIRST = (26, 29, 25, 28, 2, 3, 4, 6)

ADDRESS_BOOK_COLOURS = {
    "In use":   ("#5E8C4F", "#FFFFFF", "#D9E8CF"),
    "Reserved": ("#8F8173", "#FFFFFF", "#E5DCD3"),
    "Free":     ("#FFFFFF", "#2C2825", "#FFFFFF"),
    "Avoid":    ("#E3B24A", "#2C2825", "#F6E3B8"),
    "Never":    ("#B5483B", "#FFFFFF", "#EDC2BB"),
}

_TILE_NAME_CUTS = (
    ("Keithley ", "K"), ("Lakeshore ", "LS"), ("Tektronix ", ""),
    ("SRS ", ""), (" lock-in", ""), ("Keysight ", ""),
    ("Novocontrol ", ""), (" DMM", ""),
)


def _tile_name(row):
    """Short label for an Address Book tile."""
    name = row[2]
    if not name:
        return row[1].lower()
    for old, new in _TILE_NAME_CUTS:
        name = name.replace(old, new)
    return name


def show_address_book(parent):
    """Open the self-contained GPIB Address Book popup."""
    bg, panel, text, dim, accent = "#B8A392", "#E5DCD3", "#2C2825", "#6B5F54", "#BA6B5E"
    font_base = ("Segoe UI", 10)

    win = tk.Toplevel(parent)
    win.title("PICA GPIB Address Book")
    win.configure(bg=bg)
    win.geometry("980x780")
    win.minsize(780, 540)

    frame = tk.Frame(win, bg=bg, padx=16, pady=12)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(4, weight=1)

    head = tk.Frame(frame, bg=bg)
    head.grid(row=0, column=0, sticky="ew")
    tk.Label(head, text="GPIB Address Book", bg=bg, fg=accent,
             font=("Segoe UI", 17, "bold")).pack(side="left")
    tk.Label(head, text=f"  bus seen {ADDRESS_BOOK_SEEN} - hints, trust the scan",
             bg=bg, fg=dim, font=("Segoe UI", 10)).pack(side="left", pady=(6, 0))
    tk.Label(head, text=f"Next free: {FREE_ADDRESSES_SAFEST_FIRST[0]}",
             bg=ADDRESS_BOOK_COLOURS["In use"][0], fg="#FFFFFF",
             font=("Segoe UI", 11, "bold"), padx=10, pady=4).pack(side="right")

    legend = tk.Frame(frame, bg=bg)
    legend.grid(row=1, column=0, sticky="w", pady=(8, 6))
    for status, (tile_bg, tile_fg, _) in ADDRESS_BOOK_COLOURS.items():
        count = sum(1 for row in ADDRESS_BOOK if row[1] == status)
        tk.Label(legend, text=f" {status}  {count} ", bg=tile_bg, fg=tile_fg,
                 font=("Segoe UI", 9, "bold"), padx=6, pady=2,
                 highlightthickness=1, highlightbackground="#8F8173").pack(
            side="left", padx=(0, 8))

    grid = tk.Frame(frame, bg=bg)
    grid.grid(row=2, column=0, sticky="ew")
    cols = 8
    for c in range(cols):
        grid.columnconfigure(c, weight=1, uniform="tile")
    tiles = list(ADDRESS_BOOK) + [(31, "Never", "", "", "", "Invalid address")]
    tree_rows = {}

    def _select(addr):
        item = tree_rows.get(addr)
        if item:
            tree.selection_set(item)
            tree.see(item)

    for i, row in enumerate(tiles):
        tile_bg, tile_fg, _ = ADDRESS_BOOK_COLOURS[row[1]]
        tile = tk.Frame(grid, bg=tile_bg, highlightthickness=1,
                        highlightbackground="#8F8173", padx=6, pady=4, cursor="hand2")
        tile.grid(row=i // cols, column=i % cols, sticky="nsew", padx=3, pady=3)
        num = tk.Label(tile, text=str(row[0]), bg=tile_bg, fg=tile_fg,
                       font=("Segoe UI", 15, "bold"))
        num.pack(anchor="w")
        lbl = tk.Label(tile, text=_tile_name(row) if row[0] < 31 else "invalid",
                       bg=tile_bg, fg=tile_fg,
                       font=("Segoe UI", 9, "bold" if row[2] else "normal"))
        lbl.pack(anchor="w")
        for w in (tile, num, lbl):
            w.bind("<Button-1>", lambda _e, a=row[0]: _select(a))

    tk.Label(frame, text="DETAILS  (click a tile to jump to its row)", bg=bg, fg=dim,
             font=("Segoe UI", 9, "bold")).grid(row=3, column=0, sticky="w", pady=(10, 4))

    table = tk.Frame(frame, bg=bg)
    table.grid(row=4, column=0, sticky="nsew")
    table.rowconfigure(0, weight=1)
    table.columnconfigure(0, weight=1)

    style = ttk.Style(win)
    line_h = tkfont.Font(root=win, font=font_base).metrics("linespace")
    style.configure("AddrBook.Treeview", font=font_base, rowheight=int(line_h * 1.4))
    style.configure("AddrBook.Treeview.Heading", font=font_base + ("bold",))

    columns = ("addr", "status", "instrument", "bus", "seen", "note")
    headings = ("Addr", "Status", "Instrument", "Bus", "Last seen", "Note")
    widths = (55, 88, 210, 82, 105, 320)
    tree = ttk.Treeview(table, columns=columns, show="headings", style="AddrBook.Treeview")
    for col, heading, width in zip(columns, headings, widths):
        tree.heading(col, text=heading)
        tree.column(col, width=width, minwidth=width,
                    anchor="center" if col in ("addr", "status", "bus") else "w",
                    stretch=(col == "note"))
    for status, (_, _, row_bg) in ADDRESS_BOOK_COLOURS.items():
        tree.tag_configure(status, background=row_bg)
    for row in ADDRESS_BOOK:
        tree_rows[row[0]] = tree.insert("", "end", values=row, tags=(row[1],))
    scroll = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")

    tk.Button(frame, text="Close", command=win.destroy, bg=panel, fg=accent,
              font=("Segoe UI", 10, "bold"), relief="flat", pady=6).grid(
        row=5, column=0, sticky="ew", pady=(10, 0))
    return win


def _find_window_icon():
    """Return path to a PICA icon/logo file if present, else None."""
    for logo_dir in (
        os.path.join(REPO_ROOT, "pica", "assets", "LOGO"),
        os.path.join(REPO_ROOT, "assets", "LOGO"),
    ):
        for name in ("PICA_LOGO_ICON.ico", "PICA_LOGO.ico", "PICA_LOGO_ICON.png",
                     "UGC_DAE_CSR_NBG_64.png"):
            candidate = os.path.join(logo_dir, name)
            if os.path.isfile(candidate):
                return candidate
    return None


# -------------------------------------------------------------------------------
#  GUI Front End (authentic PICA warm sand / cream / terracotta theme)
# -------------------------------------------------------------------------------
class VISAInstrumentScannerGUI:
    """Standalone read-only VISA/GPIB instrument scanner window."""

    PROGRAM_VERSION = PROGRAM_VERSION

    # Palette matching pica/main_v2.py
    CLR_APP = "#B8A392"          # warm sand window background
    CLR_PANEL = "#E5DCD3"        # cream panel / card
    CLR_PANEL2 = "#F1EBE4"       # lighter cream table / input surface
    CLR_ACCENT = "#BA6B5E"       # terracotta accent
    CLR_ACCENT_SOFT = "#EAD9D2"  # pale terracotta highlight
    CLR_HOVER = "#8B3A2F"        # deep maroon hover
    CLR_TEXT = "#2C2825"
    CLR_TEXT_DIM = "#6B5F54"
    CLR_TEXT_FAINT = "#8A7C6E"
    CLR_TEXT_LIGHT = "#FFFFFF"
    CLR_BORDER = "#C4B2A0"
    CLR_BORDER_CRISP = "#A89684"
    CLR_RULE = "#D3C5B6"
    CLR_TILE_OFF_BG = "#EFE9E2"
    CLR_TILE_OFF_BORDER = "#CFC0B0"
    CLR_TILE_ON_BG = "#E8F3E5"
    CLR_TILE_ON_BORDER = "#7FA367"
    CLR_TILE_ON_FG = "#1F4E24"
    CLR_ERR_BG = "#FBECEB"
    CLR_ERR_FG = "#9B2C2C"
    CLR_OK = "#5B7A3F"           # olive green semantic status
    CLR_LIVE = "#12D64B"         # vivid green responding dot

    # Subtle neutral/semantic row tints (no scary red for unresponsive addresses)
    ROW_OK_BG = "#E6EFE0"
    ROW_NEW_BG = "#F6EEE0"
    ROW_NOREPLY_BG = "#F1EBE4"
    ROW_SKIP_BG = "#E8E1DA"

    FONT_TITLE = ("Segoe UI", 16, "bold")
    FONT_SUB = ("Segoe UI", 10)
    FONT_LABEL = ("Segoe UI", 9, "bold")
    FONT_BASE = ("Segoe UI", 10)
    FONT_BOLD = ("Segoe UI", 10, "bold")
    FONT_CHIP = ("Segoe UI", 9)
    FONT_CHIP_BOLD = ("Segoe UI", 9, "bold")
    FONT_DOT = ("Segoe UI", 11)
    FONT_STAT = ("Consolas", 13, "bold")
    FONT_MONO = ("Consolas", 10)

    def __init__(
        self,
        root,
        needed=None,
        title=None,
        autostart=True,
        skip_secondary=True,
        skip_asrl=True,
        timeout_ms=IDN_TIMEOUT_MS,
        measurement_active=False,
    ):
        self.root = root
        self.needed = normalize_needed_list(needed)
        self.needed_set = set(self.needed)
        self._measurement_active = bool(measurement_active)
        if self._measurement_active:
            autostart = False
        self.custom_title = title or f"PICA - VISA Instrument Scanner v{PROGRAM_VERSION}"
        self.root.title(self.custom_title)
        self.root.configure(bg=self.CLR_APP)
        self.root.geometry("1120x720")
        self.root.minsize(900, 580)
        self._apply_window_icon()

        # State
        self.event_queue = queue.Queue()
        self._scanning = False
        self._last_result = None
        self._rows_by_resource = {}
        self._all_rows = []
        self._live_chips = {}        # chip_name -> resource
        self._chip_widgets = {}      # chip_name -> (card, dot, lbl, accent_bar)
        self._unknown_names = []
        self._needed_widgets = {}    # name -> (dot, lbl)
        self._tree_items = {}        # resource -> tree iid
        self._row_filter_mode = tk.StringVar(value="all")
        self._filter_text = tk.StringVar(value="")
        self._skip_secondary = tk.BooleanVar(value=bool(skip_secondary))
        self._skip_asrl = tk.BooleanVar(value=bool(skip_asrl))
        self._timeout_ms = tk.IntVar(value=int(timeout_ms))
        self._session_protected_add = set()
        self._session_protected_remove = set()
        self._protected_lock = threading.Lock()
        self._protected = self._effective_protected()
        self._address_book_win = None
        self._protected_win = None
        self._protected_refill = None
        self._icon_ref = None
        self._queue_after = None
        self._autostart_after = None
        self._close_after = None
        self._worker = None
        self._cancel_event = threading.Event()
        self._closing = False

        self._setup_styles()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._queue_after = self.root.after(50, self._process_queue)
        if autostart and PYVISA_AVAILABLE:
            self._autostart_after = self.root.after(120, self.start_scan)
        elif not PYVISA_AVAILABLE:
            self._set_progress("PyVISA not installed (pip install pyvisa pyvisa-py)")
        elif self._measurement_active:
            self._set_progress(
                "Measurement active - standby mode (press Rescan only when bus is idle)."
            )
        else:
            self._set_progress("Ready - press Rescan to probe the VISA bus.")

    def _apply_window_icon(self):
        icon_path = _find_window_icon()
        if not icon_path:
            return
        try:
            if icon_path.lower().endswith(".ico"):
                self.root.iconbitmap(icon_path)
            else:
                img = tk.PhotoImage(file=icon_path)
                self._icon_ref = img
                self.root.iconphoto(False, img)
        except Exception:
            pass

    def _setup_styles(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("Scanner.TButton", font=self.FONT_BASE, padding=(10, 6),
                        width=0, foreground=self.CLR_TEXT, background="#FFFFFF",
                        bordercolor="#9E8A78", lightcolor="#FFFFFF",
                        darkcolor="#FFFFFF", borderwidth=1,
                        focusthickness=0, focuscolor="#FFFFFF")
        style.map("Scanner.TButton",
                  background=[("active", self.CLR_HOVER),
                              ("pressed", self.CLR_HOVER),
                              ("disabled", self.CLR_PANEL)],
                  foreground=[("active", self.CLR_TEXT_LIGHT),
                              ("pressed", self.CLR_TEXT_LIGHT),
                              ("disabled", self.CLR_TEXT_FAINT)],
                  lightcolor=[("active", self.CLR_HOVER)],
                  darkcolor=[("active", self.CLR_HOVER)])

        style.configure("Primary.TButton", font=self.FONT_BOLD, padding=(12, 6),
                        width=0, foreground=self.CLR_TEXT_LIGHT, background=self.CLR_ACCENT,
                        bordercolor=self.CLR_HOVER, lightcolor=self.CLR_ACCENT,
                        darkcolor=self.CLR_ACCENT, borderwidth=1,
                        focusthickness=0, focuscolor=self.CLR_ACCENT)
        style.map("Primary.TButton",
                  background=[("active", self.CLR_HOVER),
                              ("disabled", self.CLR_BORDER_CRISP)],
                  foreground=[("disabled", "#EFE8E1"),
                              ("active", self.CLR_TEXT_LIGHT)],
                  lightcolor=[("active", self.CLR_HOVER)],
                  darkcolor=[("active", self.CLR_HOVER)])

        style.configure("Filter.TButton", font=self.FONT_CHIP, padding=(8, 3),
                        width=0, foreground=self.CLR_TEXT_DIM, background=self.CLR_PANEL2,
                        bordercolor=self.CLR_BORDER, relief="flat",
                        focusthickness=0, focuscolor=self.CLR_PANEL2)
        style.configure("FilterOn.TButton", font=self.FONT_CHIP_BOLD, padding=(8, 3),
                        width=0, foreground=self.CLR_TEXT_LIGHT, background=self.CLR_ACCENT,
                        bordercolor=self.CLR_HOVER, relief="flat",
                        focusthickness=0, focuscolor=self.CLR_ACCENT)

        style.configure("Scanner.TCheckbutton", background=self.CLR_PANEL,
                        foreground=self.CLR_TEXT, font=self.FONT_CHIP,
                        focusthickness=0, focuscolor=self.CLR_PANEL)
        style.map("Scanner.TCheckbutton",
                  background=[("active", self.CLR_PANEL)])

        line_h = tkfont.Font(root=self.root, font=self.FONT_BASE).metrics("linespace")
        style.configure("Scan.Treeview", font=self.FONT_MONO,
                        background=self.CLR_PANEL2, fieldbackground=self.CLR_PANEL2,
                        foreground=self.CLR_TEXT, rowheight=max(24, int(line_h * 1.4)),
                        borderwidth=0)
        style.configure("Scan.Treeview.Heading", font=self.FONT_BOLD,
                        background=self.CLR_PANEL, foreground=self.CLR_TEXT,
                        bordercolor=self.CLR_BORDER, relief="flat", padding=(6, 5))
        style.map("Scan.Treeview",
                  background=[("selected", self.CLR_ACCENT_SOFT)],
                  foreground=[("selected", self.CLR_TEXT)])

    def _build_ui(self):
        outer = tk.Frame(self.root, bg=self.CLR_APP)
        outer.pack(fill="both", expand=True, padx=14, pady=12)

        # --- 1. Header bar ----------------------------------------------------
        head = tk.Frame(outer, bg=self.CLR_APP)
        head.pack(fill="x", pady=(0, 8))

        # Pack action buttons first so they always keep their full width even on
        # narrower windows or high-DPI displays; pack Rescan first inside btn_bar.
        btn_bar = tk.Frame(head, bg=self.CLR_APP)
        btn_bar.pack(side="right", anchor="ne", pady=(4, 0))

        self.rescan_btn = ttk.Button(
            btn_bar, text="Rescan", style="Primary.TButton",
            command=self.start_scan,
        )
        self.rescan_btn.pack(side="left")
        self.stop_btn = ttk.Button(
            btn_bar, text="Stop", style="Scanner.TButton",
            command=self.stop_scan, state="disabled",
        )
        self.stop_btn.pack(side="left", padx=(6, 0))
        ttk.Button(
            btn_bar, text="Address Book", style="Scanner.TButton",
            command=self._open_address_book,
        ).pack(side="left", padx=(6, 0))
        ttk.Button(
            btn_bar, text="Protected", style="Scanner.TButton",
            command=self._open_protected_manager,
        ).pack(side="left", padx=(6, 0))
        self.copy_btn = ttk.Button(
            btn_bar, text="Copy Table", style="Scanner.TButton",
            command=self._copy_table, state="disabled",
        )
        self.copy_btn.pack(side="left", padx=(6, 0))
        self.export_btn = ttk.Button(
            btn_bar, text="Export...", style="Scanner.TButton",
            command=self._export_dialog, state="disabled",
        )
        self.export_btn.pack(side="left", padx=(6, 0))

        title_box = tk.Frame(head, bg=self.CLR_APP)
        title_box.pack(side="left", fill="both", expand=True, padx=(0, 12))
        tk.Label(
            title_box, text="VISA Instrument Scanner",
            bg=self.CLR_APP, fg=self.CLR_TEXT, font=self.FONT_TITLE,
        ).pack(anchor="w")
        self._subtitle_lbl = tk.Label(
            title_box,
            text="Click a green tile to highlight its VISA row · Right-click any row to copy address or protect GPIB.",
            bg=self.CLR_APP, fg="#3B332C", font=self.FONT_SUB,
            justify="left", anchor="w",
        )
        self._subtitle_lbl.pack(anchor="w", fill="x")

        self._subtitle_wrap = 0

        def _sync_subtitle_wrap(event):
            new_wrap = max(180, event.width - 4)
            if self._subtitle_wrap != new_wrap:
                self._subtitle_wrap = new_wrap
                self._subtitle_lbl.configure(wraplength=new_wrap)

        title_box.bind("<Configure>", _sync_subtitle_wrap)

        # --- 2. Summary & options strip --------------------------------------
        summary = tk.Frame(outer, bg=self.CLR_PANEL, highlightthickness=1,
                           highlightbackground=self.CLR_BORDER_CRISP)
        summary.pack(fill="x", pady=(0, 8))
        sum_inner = tk.Frame(summary, bg=self.CLR_PANEL)
        sum_inner.pack(fill="x", padx=12, pady=8)

        # Stats on left (with S3 live status pill tucked here so title never clips at 900px)
        stats = tk.Frame(sum_inner, bg=self.CLR_PANEL)
        stats.pack(side="left")
        self._status_pill = tk.Frame(
            stats, bg=self.CLR_TILE_OFF_BG, highlightthickness=1,
            highlightbackground=self.CLR_BORDER_CRISP,
            highlightcolor=self.CLR_BORDER_CRISP,
        )
        self._status_pill.pack(side="left", padx=(0, 10))
        self._status_pill_dot = tk.Label(
            self._status_pill, text="\u25cf", bg=self.CLR_TILE_OFF_BG,
            fg=self.CLR_TEXT_FAINT, font=self.FONT_CHIP,
        )
        self._status_pill_dot.pack(side="left", padx=(6, 3), pady=2)
        self._status_pill_lbl = tk.Label(
            self._status_pill, text="Ready", bg=self.CLR_TILE_OFF_BG,
            fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL,
        )
        self._status_pill_lbl.pack(side="left", padx=(0, 8), pady=2)
        self.found_lbl = tk.Label(
            stats, text=f"0 / {len(KNOWN_INSTRUMENTS)} known",
            bg=self.CLR_PANEL, fg=self.CLR_TEXT, font=self.FONT_STAT,
        )
        self.found_lbl.pack(side="left")
        tk.Label(stats, text="  |  ", bg=self.CLR_PANEL, fg=self.CLR_BORDER,
                 font=self.FONT_BASE).pack(side="left")
        self.elapsed_lbl = tk.Label(
            stats, text="-", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
            font=self.FONT_STAT,
        )
        self.elapsed_lbl.pack(side="left")
        tk.Label(stats, text="  |  ", bg=self.CLR_PANEL, fg=self.CLR_BORDER,
                 font=self.FONT_BASE).pack(side="left")
        self.progress_lbl = tk.Label(
            stats, text="Initializing...", bg=self.CLR_PANEL,
            fg=self.CLR_TEXT_DIM, font=self.FONT_SUB,
        )
        self.progress_lbl.pack(side="left")

        # Options on right
        opts = tk.Frame(sum_inner, bg=self.CLR_PANEL)
        opts.pack(side="right")
        ttk.Checkbutton(
            opts, text="Skip secondary GPIB", variable=self._skip_secondary,
            style="Scanner.TCheckbutton",
        ).pack(side="left", padx=(0, 10))
        ttk.Checkbutton(
            opts, text="Skip ASRL serial", variable=self._skip_asrl,
            style="Scanner.TCheckbutton", command=self._on_skip_asrl_toggle,
        ).pack(side="left", padx=(0, 10))
        tk.Label(opts, text="Timeout (ms):", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP).pack(side="left", padx=(0, 4))
        self.timeout_spin = tk.Spinbox(
            opts, from_=100, to=30000, increment=100, width=6,
            textvariable=self._timeout_ms, font=self.FONT_CHIP,
            bg=self.CLR_PANEL2, fg=self.CLR_TEXT, relief="flat",
            highlightthickness=1, highlightbackground=self.CLR_BORDER,
        )
        self.timeout_spin.pack(side="left")

        # Optional caller-required instruments banner
        if self.needed:
            req_bar = tk.Frame(summary, bg=self.CLR_ACCENT_SOFT)
            req_bar.pack(fill="x", side="bottom")
            req_in = tk.Frame(req_bar, bg=self.CLR_ACCENT_SOFT)
            req_in.pack(fill="x", padx=12, pady=5)
            self.needed_summary_lbl = tk.Label(
                req_in, text=f"REQUIRED (0/{len(self.needed)}):",
                bg=self.CLR_ACCENT_SOFT, fg=self.CLR_HOVER, font=self.FONT_LABEL,
            )
            self.needed_summary_lbl.pack(side="left", padx=(0, 8))
            for name in self.needed:
                badge = tk.Frame(req_in, bg=self.CLR_PANEL2, highlightthickness=1,
                                 highlightbackground=self.CLR_ACCENT)
                badge.pack(side="left", padx=(0, 6))
                dot = tk.Label(badge, text="\u25cf", bg=self.CLR_PANEL2,
                               fg=self.CLR_TEXT_FAINT, font=self.FONT_DOT)
                dot.pack(side="left", padx=(6, 3))
                lbl = tk.Label(badge, text=name, bg=self.CLR_PANEL2,
                               fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP_BOLD)
                lbl.pack(side="left", padx=(0, 7))
                self._needed_widgets[name] = (dot, lbl)

        # --- 3. Known Instruments chip grid -----------------------------------
        chip_panel = tk.Frame(outer, bg=self.CLR_PANEL, highlightthickness=1,
                              highlightbackground=self.CLR_BORDER_CRISP)
        chip_panel.pack(fill="x", pady=(0, 8))
        chip_pad = tk.Frame(chip_panel, bg=self.CLR_PANEL)
        chip_pad.pack(fill="x", padx=12, pady=8)

        chip_cap = tk.Frame(chip_pad, bg=self.CLR_PANEL)
        chip_cap.pack(fill="x", pady=(0, 5))
        tk.Label(chip_cap, text="KNOWN INSTRUMENTS", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL).pack(side="left")
        self.protected_badge = tk.Label(
            chip_cap, text="", bg=self.CLR_PANEL,
            fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP,
        )
        self.protected_badge.pack(side="right")
        self._refresh_protected_badge()

        # Dot legend
        legend = tk.Frame(chip_cap, bg=self.CLR_PANEL)
        legend.pack(side="right", padx=(0, 16))
        tk.Label(legend, text="\u25cf", bg=self.CLR_PANEL, fg=self.CLR_LIVE,
                 font=self.FONT_DOT).pack(side="left")
        tk.Label(legend, text=" responding   ", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP).pack(side="left")
        tk.Label(legend, text="\u25cf", bg=self.CLR_PANEL, fg=self.CLR_TEXT_FAINT,
                 font=self.FONT_DOT).pack(side="left")
        tk.Label(legend, text=" offline / not seen", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP).pack(side="left")

        tk.Frame(chip_pad, bg=self.CLR_RULE, height=1).pack(fill="x", pady=(0, 6))

        self.chips_grid = tk.Frame(chip_pad, bg=self.CLR_PANEL)
        self.chips_grid.pack(fill="x")
        self._rebuild_chips()

        # --- 4. Full VISA Resource Table + filter bar -------------------------
        table_card = tk.Frame(outer, bg=self.CLR_PANEL, highlightthickness=1,
                              highlightbackground=self.CLR_BORDER_CRISP)
        table_card.pack(fill="both", expand=True, pady=(0, 8))

        filter_bar = tk.Frame(table_card, bg=self.CLR_PANEL)
        filter_bar.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(filter_bar, text="VISA RESOURCES", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_LABEL).pack(side="left")

        # Filter mode toggle buttons
        self._filter_btns = {}
        mode_box = tk.Frame(filter_bar, bg=self.CLR_PANEL)
        mode_box.pack(side="left", padx=(14, 0))
        for mode, label in (("all", "All"), ("ok", "Responding"),
                            ("known", "Known"), ("skipped", "Skipped")):
            btn = ttk.Button(
                mode_box, text=label,
                style="FilterOn.TButton" if mode == "all" else "Filter.TButton",
                command=lambda m=mode: self._set_filter_mode(m),
            )
            btn.pack(side="left", padx=(0, 4))
            self._filter_btns[mode] = btn

        # Search filter box
        search_box = tk.Frame(filter_bar, bg=self.CLR_PANEL)
        search_box.pack(side="right")
        tk.Label(search_box, text="Filter:", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP).pack(side="left", padx=(0, 4))
        self.filter_entry = tk.Entry(
            search_box, textvariable=self._filter_text, width=22,
            font=self.FONT_CHIP, bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            relief="flat", highlightthickness=1, highlightbackground=self.CLR_BORDER,
        )
        self.filter_entry.pack(side="left")
        self._filter_text.trace_add("write", lambda *_: self._refresh_table())

        # Treeview
        tree_wrap = tk.Frame(table_card, bg=self.CLR_PANEL2)
        tree_wrap.pack(fill="both", expand=True, padx=12, pady=(2, 10))
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)

        columns = ("resource", "instrument", "reply", "time")
        self.tree = ttk.Treeview(
            tree_wrap, columns=columns, show="headings", style="Scan.Treeview"
        )
        self.tree.heading("resource", text="Resource")
        self.tree.heading("instrument", text="Instrument")
        self.tree.heading("reply", text="Status / *IDN? Reply")
        self.tree.heading("time", text="Time")

        self.tree.column("resource", width=215, minwidth=150, anchor="w", stretch=False)
        self.tree.column("instrument", width=215, minwidth=140, anchor="w", stretch=False)
        self.tree.column("reply", width=520, minwidth=240, anchor="w", stretch=True)
        self.tree.column("time", width=90, minwidth=70, anchor="e", stretch=False)

        self.tree.tag_configure("ok", background=self.ROW_OK_BG, foreground=self.CLR_TEXT)
        self.tree.tag_configure("new", background=self.ROW_NEW_BG, foreground=self.CLR_TEXT)
        self.tree.tag_configure("no_reply", background=self.ROW_NOREPLY_BG,
                                foreground=self.CLR_TEXT_DIM)
        self.tree.tag_configure("skipped", background=self.ROW_SKIP_BG,
                                foreground=self.CLR_TEXT_DIM)

        vbar = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        hbar = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vbar.grid(row=0, column=1, sticky="ns")
        hbar.grid(row=1, column=0, sticky="ew")

        self.tree.bind("<Button-3>", self._on_tree_right_click)
        self._ctx_menu = tk.Menu(self.root, tearoff=0)

        # --- 5. Bottom live T/P snapshot & footer -----------------------------
        foot = tk.Frame(outer, bg=self.CLR_PANEL, highlightthickness=1,
                        highlightbackground=self.CLR_BORDER_CRISP)
        foot.pack(fill="x")
        foot_in = tk.Frame(foot, bg=self.CLR_PANEL)
        foot_in.pack(fill="x", padx=12, pady=7)

        self.temp_lbl = tk.Label(
            foot_in, text="T: -", bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            font=self.FONT_MONO, padx=10, pady=3,
            highlightthickness=1, highlightbackground=self.CLR_BORDER,
        )
        self.temp_lbl.pack(side="left", padx=(0, 8))
        self.pres_lbl = tk.Label(
            foot_in, text="P: -", bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            font=self.FONT_MONO, padx=10, pady=3,
            highlightthickness=1, highlightbackground=self.CLR_BORDER,
        )
        self.pres_lbl.pack(side="left", padx=(0, 12))

        self.footer_note = tk.Label(
            foot_in, text="", bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM,
            font=self.FONT_CHIP, anchor="w",
        )
        self.footer_note.pack(side="left", fill="x", expand=True)

        ttk.Button(
            foot_in, text="Close", style="Scanner.TButton",
            command=self._on_close,
        ).pack(side="right")

        if not PYVISA_AVAILABLE:
            self._set_progress("PyVISA not installed (pip install pyvisa pyvisa-py)")
            self._set_status_pill(
                "PyVISA missing", bg=self.CLR_ERR_BG, fg=self.CLR_ERR_FG,
                dot=self.CLR_ERR_FG, border=self.CLR_ERR_FG,
            )
            self.rescan_btn.config(state="disabled")

    def _set_status_pill(self, text, *, bg=None, fg=None, dot=None, border=None):
        """Update the S3 header status pill safely."""
        pill = getattr(self, "_status_pill", None)
        dot_w = getattr(self, "_status_pill_dot", None)
        lbl_w = getattr(self, "_status_pill_lbl", None)
        if pill is None or dot_w is None or lbl_w is None:
            return
        bg = bg or self.CLR_TILE_OFF_BG
        fg = fg or self.CLR_TEXT_DIM
        dot = dot or self.CLR_TEXT_FAINT
        border = border or self.CLR_BORDER_CRISP
        try:
            pill.configure(bg=bg, highlightbackground=border, highlightcolor=border)
            dot_w.configure(bg=bg, fg=dot)
            lbl_w.configure(bg=bg, fg=fg, text=text)
        except tk.TclError:
            pass

    def _rebuild_chips(self):
        for w in self.chips_grid.winfo_children():
            w.destroy()
        self._chip_widgets = {}
        names = [name for name, _ in KNOWN_INSTRUMENTS] + list(self._unknown_names)
        cols = 5
        for c in range(cols):
            self.chips_grid.columnconfigure(c, weight=1, uniform="chip")
        for idx, name in enumerate(names):
            is_needed = name in self.needed_set
            card = tk.Frame(
                self.chips_grid, bg=self.CLR_TILE_OFF_BG,
                highlightthickness=1,
                highlightbackground=self.CLR_ACCENT if is_needed else self.CLR_TILE_OFF_BORDER,
                cursor="hand2",
            )
            card.grid(row=idx // cols, column=idx % cols, sticky="ew", padx=3, pady=3)
            bar = tk.Frame(
                card, bg=self.CLR_ACCENT if is_needed else self.CLR_TILE_OFF_BG, width=3
            )
            bar.pack(side="left", fill="y")
            dot = tk.Label(card, text="\u25cf", bg=self.CLR_TILE_OFF_BG,
                           fg=self.CLR_TEXT_FAINT, font=self.FONT_DOT)
            dot.pack(side="left", padx=(5, 3), pady=2)
            lbl = tk.Label(
                card, text=name, bg=self.CLR_TILE_OFF_BG, fg=self.CLR_TEXT_DIM,
                font=self.FONT_CHIP_BOLD if is_needed else self.FONT_CHIP,
                anchor="w",
            )
            lbl.pack(side="left", fill="x", expand=True, padx=(0, 6), pady=2)
            for w in (card, dot, lbl, bar):
                w.bind("<Button-1>", lambda _e, n=name: self._select_chip(n))
            self._chip_widgets[name] = (card, dot, lbl, bar)
        self._paint_chips()

    def _paint_chips(self):
        for name, (card, dot, lbl, bar) in self._chip_widgets.items():
            found = name in self._live_chips
            is_needed = name in self.needed_set
            if found:
                bg = self.CLR_TILE_ON_BG
                border = self.CLR_TILE_ON_BORDER
                fg = self.CLR_TILE_ON_FG
                dot_fg = self.CLR_LIVE
                lbl_font = self.FONT_CHIP_BOLD
            else:
                bg = self.CLR_TILE_OFF_BG
                border = self.CLR_ACCENT if is_needed else self.CLR_TILE_OFF_BORDER
                fg = self.CLR_TEXT_DIM
                dot_fg = self.CLR_TEXT_FAINT
                lbl_font = self.FONT_CHIP_BOLD if is_needed else self.FONT_CHIP
            card.config(bg=bg, highlightbackground=border, highlightcolor=border)
            bar.config(bg=self.CLR_ACCENT if is_needed else bg)
            dot.config(bg=bg, fg=dot_fg)
            lbl.config(bg=bg, fg=fg, font=lbl_font)

        n_known_found = len(set(self._live_chips) & _KNOWN_INSTRUMENT_NAMES)
        self.found_lbl.config(
            text=f"{n_known_found} / {len(KNOWN_INSTRUMENTS)} known",
            fg=self.CLR_OK if n_known_found else self.CLR_TEXT,
        )

        if self.needed:
            n_req_found = 0
            for name, (dot, lbl) in self._needed_widgets.items():
                ok = name in self._live_chips
                if ok:
                    n_req_found += 1
                    dot.config(fg=self.CLR_LIVE)
                    lbl.config(fg=self.CLR_TEXT)
                else:
                    dot.config(fg=self.CLR_TEXT_FAINT)
                    lbl.config(fg=self.CLR_TEXT_DIM)
            self.needed_summary_lbl.config(
                text=f"REQUIRED ({n_req_found}/{len(self.needed)}):"
            )

    def _effective_protected(self):
        return (
            set(SKIP_GPIB_ADDRESSES)
            | load_protected_addresses()
            | set(self._session_protected_add)
        ) - set(self._session_protected_remove)

    def _live_protected_snapshot(self):
        disk = load_protected_addresses()
        with self._protected_lock:
            return (
                set(SKIP_GPIB_ADDRESSES)
                | disk
                | set(self._session_protected_add)
            ) - set(self._session_protected_remove)

    def _on_skip_asrl_toggle(self):
        if self._skip_asrl.get():
            return
        proceed = messagebox.askyesno(
            "Probe Serial (ASRL) Ports?",
            "Opening serial (ASRL) ports asserts DTR and can reset a Pfeiffer "
            "TPG 361 gauge or disturb other non-SCPI serial hardware.\n\n"
            "Disable ASRL skipping and probe serial ports on the next scan?",
            icon="warning",
            default="no",
            parent=self.root,
        )
        if not proceed:
            self._skip_asrl.set(True)

    def _refresh_protected_badge(self):
        if self._protected:
            addrs = ", ".join(str(a) for a in sorted(self._protected))
            self.protected_badge.config(text=f"Protected GPIB: [{addrs}]")
        else:
            self.protected_badge.config(text="Protected GPIB: none")

    def _select_chip(self, name):
        res = self._live_chips.get(name)
        if not res:
            return
        iid = self._tree_items.get(res)
        if (not iid or not self.tree.exists(iid)) and res in self._rows_by_resource:
            # Clear active filter/search so the clicked chip's row is visible.
            self._row_filter_mode.set("all")
            for m, btn in self._filter_btns.items():
                btn.configure(style="FilterOn.TButton" if m == "all" else "Filter.TButton")
            self._filter_text.set("")
            self._refresh_table()
            iid = self._tree_items.get(res)
        if iid and self.tree.exists(iid):
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self.tree.see(iid)

    def _set_progress(self, text):
        self.progress_lbl.config(text=text)

    def _set_filter_mode(self, mode):
        self._row_filter_mode.set(mode)
        for m, btn in self._filter_btns.items():
            btn.configure(style="FilterOn.TButton" if m == mode else "Filter.TButton")
        self._refresh_table()

    def _row_matches_filter(self, row):
        mode = self._row_filter_mode.get()
        status = row.get("status")
        if mode == "ok" and status not in ("ok", "new"):
            return False
        if mode == "known" and not row.get("is_known"):
            return False
        if mode == "skipped" and status != "skipped":
            return False
        q = self._filter_text.get().strip().lower()
        if q:
            hay = " ".join([
                str(row.get("resource", "")),
                str(row.get("name", "")),
                str(row.get("reply", "")),
            ]).lower()
            return q in hay
        return True

    def _insert_tree_row(self, row):
        res = row.get("resource", "")
        name = row.get("name", "-")
        if row.get("is_needed"):
            name = f"[REQ] {name}"
        reply = row.get("reply", "")
        t_str = format_elapsed_ms(row.get("elapsed_ms"))
        status = row.get("status", "no_reply")
        iid = self.tree.insert(
            "", "end", values=(res, name, reply, t_str), tags=(status,)
        )
        self._tree_items[res] = iid
        return iid

    def _refresh_table(self):
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._tree_items = {}
        for row in self._all_rows:
            if self._row_matches_filter(row):
                self._insert_tree_row(row)

    # --- Scanning lifecycle ---------------------------------------------------
    def stop_scan(self):
        """Request cooperative cancellation of the active scan."""
        if not self._scanning:
            return
        self._cancel_event.set()
        self.stop_btn.config(state="disabled", text="Stopping...")
        self._set_progress("Stopping scan after current address...")

    def start_scan(self):
        """Launch a one-shot background VISA scan streaming into event_queue."""
        if self._closing or self._scanning or not PYVISA_AVAILABLE:
            return
        if self._measurement_active:
            proceed = messagebox.askyesno(
                "Measurement in Progress",
                "A measurement was active when this scanner opened.\n\n"
                "Scanning sends *IDN? queries over the VISA/GPIB bus and can "
                "disturb a running measurement.\n\n"
                "Proceed with scan anyway?",
                icon="warning",
                default="no",
                parent=self.root,
            )
            if not proceed:
                self._set_progress("Scan cancelled - measurement active.")
                return
        try:
            timeout_ms = max(100, min(30000, int(self._timeout_ms.get())))
        except Exception:
            timeout_ms = IDN_TIMEOUT_MS
            self._timeout_ms.set(timeout_ms)

        with self._protected_lock:
            self._protected = self._effective_protected()
            protected_snapshot = set(self._protected)
            unprotected_snapshot = set(self._session_protected_remove)
        self._refresh_protected_badge()

        self._cancel_event = threading.Event()
        self._scanning = True
        self._all_rows = []
        self._rows_by_resource = {}
        self._live_chips = {}
        self._unknown_names = []
        self._tree_items = {}
        self._rebuild_chips()
        self._refresh_table()

        self.rescan_btn.config(state="disabled", text="Scanning...")
        self.stop_btn.config(state="normal", text="Stop")
        self.copy_btn.config(state="disabled")
        self.export_btn.config(state="disabled")
        self.elapsed_lbl.config(text="...")
        self.temp_lbl.config(text="T: -")
        self.pres_lbl.config(text="P: -")
        self.footer_note.config(text="")
        self._set_progress("Listing VISA resources...")
        self._set_status_pill(
            "Scanning...", bg="#F5E7E1", fg=self.CLR_HOVER,
            dot=self.CLR_ACCENT, border=self.CLR_ACCENT,
        )

        skip_sec = bool(self._skip_secondary.get())
        skip_asrl = bool(self._skip_asrl.get())
        cancel_ev = self._cancel_event

        worker = threading.Thread(
            target=scan_instruments,
            kwargs={
                "skip_addresses": protected_snapshot,
                "unprotected_addresses": unprotected_snapshot,
                "protected_provider": self._live_protected_snapshot,
                "progress": self.event_queue.put,
                "skip_secondary": skip_sec,
                "skip_asrl": skip_asrl,
                "timeout_ms": timeout_ms,
                "read_tp": True,
                "needed": self.needed,
                "cancel_event": cancel_ev,
            },
            daemon=True,
        )
        self._worker = worker
        worker.start()

    def _root_exists(self):
        try:
            return bool(self.root.winfo_exists())
        except Exception:
            return False

    def _process_queue(self):
        try:
            if self._closing or not self._root_exists():
                self._closing = True
                return
            while True:
                event = self.event_queue.get_nowait()
                try:
                    self._handle_scan_event(event)
                except tk.TclError as exc:
                    if not self._root_exists():
                        self._closing = True
                        return
                    self._set_progress(f"Display warning: {exc}")
                except Exception as exc:
                    self._set_progress(f"Display warning: {exc}")
        except queue.Empty:
            pass
        except tk.TclError as exc:
            if not self._root_exists():
                self._closing = True
                return
            self._set_progress(f"Display warning: {exc}")
        finally:
            if not self._closing:
                try:
                    self._queue_after = self.root.after(50, self._process_queue)
                except tk.TclError:
                    self._closing = True

    def _handle_scan_event(self, event):
        etype = event.get("type")
        if etype == "start":
            total = event.get("total", 0)
            n_sec = event.get("secondary_skipped", 0)
            sec_txt = f" ({n_sec} secondary hidden)" if n_sec else ""
            if total == 0:
                self._set_progress(f"No VISA resources found{sec_txt}.")
            else:
                self._set_progress(f"Probing 0/{total}{sec_txt}...")
        elif etype == "row":
            self._all_rows.append(event)
            self._rows_by_resource[event["resource"]] = event
            chip = event.get("chip")
            if chip:
                self._live_chips[chip] = event["resource"]
                if not event.get("is_known") and chip not in self._unknown_names:
                    self._unknown_names.append(chip)
                    self._rebuild_chips()
                else:
                    self._paint_chips()
            if self._row_matches_filter(event):
                iid = self._insert_tree_row(event)
                self.tree.see(iid)
            idx = event.get("index", 0)
            total = event.get("total", 0)
            self._set_progress(f"Probing {idx}/{total}...")
        elif etype == "tp_pending":
            self._set_progress("Reading live T / P snapshot...")
        elif etype == "done":
            self._apply_result(event["result"])

    def _apply_result(self, r):
        self._scanning = False
        self._last_result = r
        self.rescan_btn.config(state="normal", text="Rescan")
        self.stop_btn.config(state="disabled", text="Stop")
        self.copy_btn.config(state="normal")
        self.export_btn.config(state="normal")
        self.elapsed_lbl.config(text=format_elapsed_s(r.get("elapsed_s")))

        if r.get("error"):
            self._set_progress(r["error"])
            self.footer_note.config(text=r["error"])
            self._set_status_pill(
                "VISA Error", bg=self.CLR_ERR_BG, fg=self.CLR_ERR_FG,
                dot=self.CLR_ERR_FG, border=self.CLR_ERR_FG,
            )
            return

        self._paint_chips()
        n_res = len(r.get("resources") or [])
        n_skip = len(r.get("skipped") or [])
        n_sec = r.get("secondary_skipped") or 0
        n_known_found = sum(1 for v in (r.get("detected") or {}).values() if v)
        n_new = len(r.get("unknown") or {})

        new_txt = f" + {n_new} new" if n_new else ""
        if r.get("cancelled"):
            self._set_progress(
                f"Cancelled - {n_known_found}/{len(KNOWN_INSTRUMENTS)} known{new_txt} found"
            )
            self._set_status_pill(
                f"Cancelled · {n_known_found}/{len(KNOWN_INSTRUMENTS)}",
                bg=self.CLR_TILE_OFF_BG, fg=self.CLR_TEXT_DIM,
                dot=self.CLR_ACCENT, border=self.CLR_BORDER_CRISP,
            )
        else:
            self._set_progress(
                f"Done - {n_known_found}/{len(KNOWN_INSTRUMENTS)} known{new_txt} found"
            )
            if n_known_found or n_new:
                self._set_status_pill(
                    f"{n_known_found} / {len(KNOWN_INSTRUMENTS)} online{new_txt}",
                    bg=self.CLR_TILE_ON_BG, fg=self.CLR_TILE_ON_FG,
                    dot=self.CLR_LIVE, border=self.CLR_OK,
                )
            else:
                self._set_status_pill(
                    f"0 / {len(KNOWN_INSTRUMENTS)} online",
                    bg=self.CLR_TILE_OFF_BG, fg=self.CLR_TEXT_DIM,
                    dot=self.CLR_TEXT_FAINT, border=self.CLR_BORDER_CRISP,
                )
        sec_txt = f", {n_sec} secondary hidden" if n_sec else ""
        self.footer_note.config(
            text=f"{n_res} resource(s), {n_skip} skipped{sec_txt} - scan {r.get('timestamp', '')}"
        )

        # Read-only Temperature / Pressure snapshot
        if r.get("temperature") is not None:
            t_src = r.get("temp_source") or ""
            self.temp_lbl.config(
                text=f"T: {r['temperature']:.2f} {r.get('temp_units', 'K')}  ({t_src})",
                fg=self.CLR_OK,
            )
        else:
            self.temp_lbl.config(text="T: -", fg=self.CLR_TEXT_DIM)

        if r.get("pressure") is not None:
            p_u = r.get("pressure_units") or ""
            self.pres_lbl.config(
                text=f"P: {r['pressure']:.2E} {p_u}", fg=self.CLR_OK
            )
        elif r.get("pressure_error"):
            self.pres_lbl.config(
                text=f"P: {r['pressure_error']}", fg=self.CLR_TEXT_DIM
            )
        else:
            self.pres_lbl.config(text="P: -", fg=self.CLR_TEXT_DIM)

    # --- Actions: Copy / Export / Context menu / Popups -----------------------
    def _copy_table(self):
        if not self._last_result:
            return
        text = format_scan_table(self._last_result)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._set_progress("Table copied to clipboard.")

    def _export_dialog(self):
        if not self._last_result:
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Export VISA Scan Results",
            initialfile=f"PICA_VISA_Scan_{stamp}.json",
            defaultextension=".json",
            filetypes=[("JSON file", "*.json"), ("CSV file", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            if path.lower().endswith(".csv"):
                export_scan_csv(self._last_result, path)
            else:
                export_scan_json(self._last_result, path)
            self._set_progress(f"Exported to {os.path.basename(path)}")
        except Exception as e:
            messagebox.showerror("Export Failed", f"Could not write file:\n\n{e}",
                                 parent=self.root)

    def _on_tree_right_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        vals = self.tree.item(iid, "values")
        if not vals:
            return
        res, _name, reply, _t = vals
        addr = gpib_address_of(res)

        row_meta = self._rows_by_resource.get(res, {})
        reply_label = (
            "Copy *IDN? Reply"
            if row_meta.get("status") in ("ok", "new")
            else "Copy Status"
        )
        self._ctx_menu.delete(0, "end")
        self._ctx_menu.add_command(
            label="Copy Resource",
            command=lambda: self._copy_text(res, "Resource copied."),
        )
        self._ctx_menu.add_command(
            label=reply_label,
            command=lambda: self._copy_text(reply, "Reply copied."),
        )
        self._ctx_menu.add_command(
            label="Copy Row",
            command=lambda: self._copy_text(
                f"{res}\t{_name}\t{reply}\t{_t}", "Row copied."
            ),
        )
        if addr is not None:
            self._ctx_menu.add_separator()
            if addr in self._protected:
                self._ctx_menu.add_command(
                    label=f"Unprotect GPIB address {addr}",
                    command=lambda a=addr: self._toggle_protected(a, False),
                )
            else:
                self._ctx_menu.add_command(
                    label=f"Protect GPIB address {addr} (never probe)",
                    command=lambda a=addr: self._toggle_protected(a, True),
                )
        try:
            self._ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._ctx_menu.grab_release()

    def _copy_text(self, text, msg):
        self.root.clipboard_clear()
        self.root.clipboard_append(str(text))
        self._set_progress(msg)

    def _toggle_protected(self, addr, add):
        addr = int(addr)
        with self._protected_lock:
            # Re-read disk first so edits from another open window are preserved.
            merged = (
                load_protected_addresses()
                | set(self._session_protected_add)
            ) - set(self._session_protected_remove)
            if add:
                merged.add(addr)
            else:
                merged.discard(addr)
            saved = save_protected_addresses(merged)
            if saved:
                self._session_protected_add.discard(addr)
                self._session_protected_remove.discard(addr)
                self._protected = set(SKIP_GPIB_ADDRESSES) | merged
            else:
                if add:
                    self._session_protected_add.add(addr)
                    self._session_protected_remove.discard(addr)
                else:
                    self._session_protected_remove.add(addr)
                    self._session_protected_add.discard(addr)
                self._protected = set(SKIP_GPIB_ADDRESSES) | merged
        self._refresh_protected_badge()
        if self._protected_refill is not None:
            try:
                self._protected_refill()
            except Exception:
                pass
        if saved:
            self._set_progress(
                f"GPIB {addr} {'protected' if add else 'unprotected'} (saved)."
            )
        else:
            self._set_progress(
                f"GPIB {addr} {'protected' if add else 'unprotected'} (session only)."
            )
        return saved

    def _open_address_book(self):
        win = self._address_book_win
        if win is not None and win.winfo_exists():
            win.deiconify()
            win.lift()
            return
        self._address_book_win = show_address_book(self.root)

    def _open_protected_manager(self):
        win = self._protected_win
        if win is not None and win.winfo_exists():
            win.deiconify()
            win.lift()
            return

        win = tk.Toplevel(self.root)
        self._protected_win = win
        win.title("Protected GPIB Addresses")
        win.configure(bg=self.CLR_APP)
        win.geometry("460x380")
        win.resizable(False, False)

        card = tk.Frame(win, bg=self.CLR_PANEL, padx=14, pady=12,
                        highlightthickness=1, highlightbackground=self.CLR_BORDER)
        card.pack(fill="both", expand=True, padx=12, pady=12)

        tk.Label(card, text="Protected GPIB Addresses", bg=self.CLR_PANEL,
                 fg=self.CLR_HOVER, font=("Segoe UI", 13, "bold")).pack(anchor="w")
        tk.Label(
            card,
            text="Addresses listed here are never opened and never probed during "
                 "scans. Saved in launcher_protected_gpib.json (shared schema "
                 "with PICA Launcher v2).",
            bg=self.CLR_PANEL, fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP,
            justify="left", wraplength=410,
        ).pack(anchor="w", pady=(2, 8))

        listbox = tk.Listbox(
            card, font=self.FONT_MONO, bg=self.CLR_PANEL2, fg=self.CLR_TEXT,
            selectmode="single", height=8, relief="flat",
            highlightthickness=1, highlightbackground=self.CLR_BORDER,
        )
        listbox.pack(fill="both", expand=True)

        status_var = tk.StringVar(value="")

        def refill():
            listbox.delete(0, "end")
            for a in sorted(self._protected):
                note = ""
                for row in ADDRESS_BOOK:
                    if row[0] == a and row[2]:
                        note = f"  - {row[2]}"
                        break
                listbox.insert("end", f"GPIB {a:>2}{note}")

        refill()
        self._protected_refill = refill

        def _on_mgr_close():
            self._protected_refill = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", _on_mgr_close)

        entry_row = tk.Frame(card, bg=self.CLR_PANEL)
        entry_row.pack(fill="x", pady=(8, 0))
        tk.Label(entry_row, text="Address (0-30):", bg=self.CLR_PANEL,
                 fg=self.CLR_TEXT, font=self.FONT_CHIP).pack(side="left")
        addr_var = tk.StringVar()
        addr_entry = tk.Entry(entry_row, textvariable=addr_var, width=6,
                              font=self.FONT_MONO, bg=self.CLR_PANEL2,
                              fg=self.CLR_TEXT, relief="flat",
                              highlightthickness=1, highlightbackground=self.CLR_BORDER)
        addr_entry.pack(side="left", padx=(6, 8))

        def add_addr():
            raw = addr_var.get().strip()
            try:
                val = int(raw)
                if not (0 <= val <= 30):
                    raise ValueError
            except ValueError:
                messagebox.showwarning("Invalid Address",
                                       "Enter a GPIB primary address from 0 to 30.",
                                       parent=win)
                return
            saved = self._toggle_protected(val, True)
            addr_var.set("")
            status_var.set(
                f"GPIB {val} protected (saved)."
                if saved
                else f"GPIB {val} protected (session only - could not write file)."
            )

        def remove_addr():
            sel = listbox.curselection()
            if not sel:
                return
            text = listbox.get(sel[0])
            m = re.search(r"(\d+)", text)
            if not m:
                return
            val = int(m.group(1))
            saved = self._toggle_protected(val, False)
            status_var.set(
                f"GPIB {val} unprotected (saved)."
                if saved
                else f"GPIB {val} unprotected (session only - could not write file)."
            )

        ttk.Button(entry_row, text="Add", style="Primary.TButton",
                   command=add_addr).pack(side="left", padx=(0, 6))
        ttk.Button(entry_row, text="Remove Selected", style="Scanner.TButton",
                   command=remove_addr).pack(side="left")

        tk.Label(
            card, textvariable=status_var, bg=self.CLR_PANEL,
            fg=self.CLR_TEXT_DIM, font=self.FONT_CHIP, anchor="w",
        ).pack(fill="x", pady=(6, 0))
        path_lbl = tk.Label(
            card, text=f"Files: {PROTECTED_ADDRESS_FILE}\n       {LEGACY_PROTECTED_ADDRESS_FILE}",
            bg=self.CLR_PANEL, fg=self.CLR_TEXT_FAINT, font=("Segoe UI", 8),
            anchor="w", wraplength=410, justify="left",
        )
        path_lbl.pack(fill="x", pady=(6, 4))
        ttk.Button(card, text="Close", style="Scanner.TButton",
                   command=_on_mgr_close).pack(anchor="e")

    def _on_close(self):
        self._closing = True
        self._cancel_event.set()
        for attr in ("_autostart_after", "_queue_after", "_close_after"):
            after_id = getattr(self, attr, None)
            setattr(self, attr, None)
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except Exception:
                    pass

        worker = self._worker
        if worker is not None and worker.is_alive():
            try:
                self.root.withdraw()
            except Exception:
                pass
            self._wait_for_worker_and_destroy(remaining=60)
            return
        self.root.destroy()

    def _wait_for_worker_and_destroy(self, remaining):
        worker = self._worker
        if worker is None or not worker.is_alive() or remaining <= 0:
            self._close_after = None
            try:
                self.root.destroy()
            except Exception:
                pass
            return
        try:
            self._close_after = self.root.after(
                50, lambda: self._wait_for_worker_and_destroy(remaining - 1)
            )
        except tk.TclError:
            pass


def _resolve_main_argv(argv=None):
    """Preserve sys.argv when spawned via run_script_process (which sets
    sys.argv[0] to this script), while clearing inherited parent argv for
    legacy Process(target=main) spawns."""
    if argv is not None:
        return argv
    if multiprocessing.current_process().name != "MainProcess":
        argv0 = os.path.basename(sys.argv[0]) if sys.argv else ""
        if argv0 != os.path.basename(__file__):
            return []
    return None


def main(argv=None):
    """Entry point for direct CLI launch or multiprocessing spawn."""
    args = parse_cli_args(_resolve_main_argv(argv))
    if not TK_AVAILABLE:
        raise RuntimeError("tkinter is required to launch VISA_Instrument_Scanner_GUI.")
    root = tk.Tk()
    VISAInstrumentScannerGUI(
        root,
        needed=args.needed,
        title=args.title,
        autostart=not args.no_autostart,
        skip_secondary=not args.include_secondary,
        skip_asrl=not args.include_asrl,
        timeout_ms=args.timeout,
        measurement_active=args.measurement_active,
    )
    root.mainloop()


if __name__ == "__main__":
    main()
