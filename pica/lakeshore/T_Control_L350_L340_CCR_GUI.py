"""
Module: T_Control_L350_L340_CCR_GUI.py
Purpose: CCR Temperature Ramp Control combining Lake Shore Model 350
         (dual-heater control with seamless Output 2 -> Output 1 low-T
         bumpless handover) and Lake Shore Model 340 (simultaneous passive
         logging of Sensor A and Sensor B in the data file).
         GitHub Issue #53 Sections E & F.
Version: 2.4.11 (30 Dec 2026): Send HTRSET 1 says when the LS350 answers with another limit
         2.4.10 (30 Dec 2026): heater settings and every heater change recorded in the metadata file; active PID in the diagnostics file
         2.4.9 (30 Dec 2026): warning when Out 1 is too weak for the target; option to change the ramp rate with temperature
         2.4.8 (30 Dec 2026): options to keep the heater power at a zone change and to match P and MOUT to the current limit
         2.4.7 (30 Dec 2026): current per heater range shown next to the power; heater facts from the manuals as comments
         2.4.6 (30 Dec 2026): zones can be changed during a run; Start and Stop always in view.
         2.4.5 (30 Dec 2026): Out 1 current limit shown and safely editable in the GUI.
         2.4.4 (30 Dec 2026): Safety Max 315 K and LS350 TLIMIT on by default.
         2.4.3 (30 Dec 2026): default CCR preset is Out 1 only for
         compressor-on heating (R5, P 30, I 10, MOUT 10 %), default ramp
         rate 1 K/min, and Fixed mode defaults to the same Out 1 setting;
         older dual-heater presets remain available. Tested with a simulated
         controller only.
         2.4.2 (30 Dec 2026): handover turns the old output off before any
         command goes to the new one, Start prepares the first heating output
         last, and a both-outputs zone/setting is verified against the LS350
         (avoiding a false heater trip on LS350 firmware 1.7). Tested with a
         simulated controller only.
         2.4.1 (26 Dec 2026): a tripped heater ends the run and stays off
         (HEATER-TRIP-1); the next zone switched it on again. Simulated only.
         2.4 (23 Dec 2026): controller selector (LS350 + LS340, LS350 only,
         LS340 only) and heater selector (LS350 Out 1, Out 2 or both; LS340
         Loop 1). LS340 heating not yet run on hardware.
         2.3.1 (20 Dec 2026): diagnostics CSV gains Heater1_W / Heater2_W
         (already computed for the plot; no extra queries).
         2.3 (20 Dec 2026): LS340 A/B (cold head / sample stage) + LS340_Dropout
         columns in the data file; LS340 dropout recovery (device clear, *CLS,
         reopen; never *RST); <data>_diagnostics.csv replaces <data>_LS340.csv;
         <data>_metadata.json per run (Issue #53 I, L, M). Not yet run on hardware.
         2.2 (20 Dec 2026): selector for the big T readout (LS350 sample,
         LS340 A or B; display only, logging and control unchanged).
         2.1 (20 Dec 2026): Start clears the plot; bigger live T readouts.

Built as a 100% standalone PICA module on the proven architecture of
T_Control_L350_RangeControl_GUI.py (v9.1), leaving all older modules intact.

Key features:
  * Dual-controller VISA setup: LS350 (sample T + heater control) and
    optional LS340 (read-only Sensor A & B logged in the data file with
    editable role labels and quick Swap A <-> B).  *IDN? is verified before
    any write; *RST is never sent to either controller.
  * CCR 25 ohm heater configuration: default preset uses Output 1 only
    (R5, P 30, I 10, MOUT 10 %, up to 75 W, depends on the current limit)
    for compressor-on heating; dual-heater presets keep Output 2 (0.25 W max
    into 25 ohm) below crossover with bumpless handover to Output 1 (up to
    7.5 W R4 / up to 75 W R5, depends on the current limit) above crossover.
    Start always pins setpoints before applying PID/MOUT/RANGE so stale gains
    never cause a spike; idle output's setpoint is
    pinned to T_meas each poll; handover turns the outgoing heater off
    (RANGE 0, MOUT 0) before enabling the incoming RANGE, with power-
    matched P scaling and MOUT seeding.
  * Anti-stall guarantee: automatic handover from Output 2 to Output 1 if
    Output 2 saturates (>= 98 % below setpoint) for 30 s, automatic range
    upshift on Output 1 if saturated below R5, and saturation warning at
    120 s.
  * Full v9.1 control parity: preset & equal-zone generator, Fixed-mode PID
    presets, live HTRST? fault monitoring, invalid-RDGST? guard, optional
    HTRSET 1 setup, optional Sensor Input / Curve / Front Display setup,
    TLIMIT hardware backstop (on by default), optional Lag Watchdog, Windows
    keep-awake during unattended runs, interactive matplotlib toolbar,
    Watts/% heater axis toggle, and handover event markers on the plot.
"""

import csv
import ctypes
import math
import os
import queue
import runpy
import threading
import time
import tkinter as tk
from datetime import datetime
from multiprocessing import Process
from tkinter import Canvas, filedialog, messagebox, scrolledtext, ttk

import matplotlib as mpl
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure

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


try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    import pyvisa
except ImportError:
    pyvisa = None


# =============================================================================
# CCR COMMON BLOCK  (dual LS350 + LS340 backend, Issue #53 E & F; inlined
# verbatim into each of the four standalone _CCR modules so every PICA script
# stays 100% independent with zero shared-backend imports.
# tests/test_ccr_modules.py asserts the four copies stay byte-identical.)
# =============================================================================
import errno  # noqa: E402  (stdlib; why a write failed, CCR-ROWS-1)
import json  # noqa: E402  (stdlib; the per-run metadata file, Issue #53 M)
import threading as _ccr_threading  # noqa: E402
from collections import deque  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple  # noqa: E402

# Lazy PyVISA helper so importing this module never pulls pyvisa unless needed.
_pyvisa = None


def _get_pyvisa():
    global _pyvisa
    if _pyvisa is None:
        try:
            import pyvisa as _pv
            _pyvisa = _pv
        except ImportError:
            _pyvisa = False
    return None if _pyvisa is False else _pyvisa


# Windows sleep prevention during unattended overnight CCR runs (no-op elsewhere)
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def set_keep_awake(active: bool) -> None:
    """Prevent Windows from sleeping while a CCR run is active (no-op on POSIX)."""
    try:
        if os.name == "nt":
            flags = (_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED) if active else _ES_CONTINUOUS
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def format_elapsed(seconds: float) -> str:
    """Format elapsed seconds as HH:MM:SS."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


# -----------------------------------------------------------------------------
# --- HEATER POWER TABLES (Lake Shore Model 350 Manual Tables 1-5..4-14) ---
# --- Kept identical to T_Control_L350_RangeControl_GUI.py v9.1             ---
# -----------------------------------------------------------------------------

RANGE_NAMES = {
    0: "Off",
    1: "Very low",
    2: "Low",
    3: "Medium-low",
    4: "Medium",
    5: "High",
}

OUT1_RESISTANCE = {1: 25.0, 2: 50.0}
OUT1_MAX_CURRENT = {1: 0.707, 2: 1.0, 3: 1.414, 4: 1.732}   # 0 = user
OUT1_CURRENT_LIMIT = {1: 1.732, 2: 1.0}
OUT1_COMPLIANCE_V = 50.0
OUT1_USER_CURRENT_RANGE = (0.1, 1.732)
OUT1_CURRENT_CHOICES = ("0.707 A", "1 A", "1.414 A", "1.732 A", "User")  # see HEATER FACTS below
OUT1_CURRENT_LABEL_TO_CODE = {
    "0.707 A": 1, "1 A": 2, "1.414 A": 3, "1.732 A": 4, "User": 0,
}
OUT1_CODE_TO_CURRENT_LABEL = {
    1: "0.707 A", 2: "1 A", 3: "1.414 A", 4: "1.732 A", 0: "User",
}
OUT1_LIMIT_NOT_READ = "Out 1 limit: not read yet"
OUT2_FIXED_LIMIT_TEXT = (
    "Out 2: 0.1 A at most (0.25 W), fixed by the LS350; choose a lower range for less"
)
OUT1_RATED_W_TOL = 1e-6
OUT2_MAX_CURRENT = 0.1              # see HEATER FACTS below
OUT2_COMPLIANCE_V = 10.0            # see HEATER FACTS below
OUT2_DEFAULT_RESISTANCE = 25.0      # assumed 25 ohm load -> 0.1^2 * 25 = 0.25 W on R5; see HEATER FACTS below

RANGE_STEP_CURRENT = 10 ** 0.5

# Handover & saturation thresholds
OUT2_SAT_HANDOVER_S = 30.0          # auto-handover if Out2 >= 98 % below SP
OUT1_SAT_UPSHIFT_S = 30.0           # auto-upshift Out1 range if < R5 & >= 98 %
SATURATION_WARN_S = 120.0           # warning threshold (matches v9.1)
HANDOVER_HYSTERESIS_K = 0.5         # setpoint-led up & return hysteresis
ZONE_HYSTERESIS_K = 0.5             # same-output zone change, each side of the bound
OUT1_TO_OUT2_POWER_FRAC = 0.6       # return to Out2 only if W1 <= 0.6 * Pfs2
MOUT_SEED_MAX_PCT = 60.0            # leave PID at least 40 % headroom
# The LS350 ADDS MOUT to the PID output, so a seeded MOUT left in place acts
# as a power floor once the integral cannot go far enough below it.  After a
# handover (or a range change) with an "auto" seed, MOUT is ramped linearly
# back to 0 over MOUT_BLEED_S; the integral (I 4 -> ~250 s) takes it over.
MOUT_BLEED_S = 600.0
MOUT_BLEED_MIN_STEP = 0.5           # % per write (limits GPIB traffic)

# Only probe real instrument buses during *IDN? discovery (never touch ASRL COM ports)
PROBE_RESOURCE_PREFIXES = ("GPIB", "USB", "TCPIP")
PROBE_IDN_TIMEOUT_MS = 900


def _is_secondary_gpib(addr: str) -> bool:
    """True for GPIB secondary-address resources (e.g. GPIB1::12::0::INSTR or GPIB1::12::5)."""
    parts = [p.strip() for p in str(addr or "").strip().split("::")]
    if len(parts) < 3 or not parts[0].upper().startswith("GPIB"):
        return False
    return parts[1].isdigit() and parts[2].isdigit()


def _is_probeable_visa_addr(addr: str) -> bool:
    """True when addr is a primary GPIB/USB/TCPIP instrument safe to query with *IDN?."""
    text = str(addr or "").strip()
    up = text.upper()
    if not up.startswith(PROBE_RESOURCE_PREFIXES):
        return False
    if up.startswith("ASRL") or "::INTFC" in up or "::BACKPLANE" in up:
        return False
    if _is_secondary_gpib(text):
        return False
    return True


def _idn_model_field(idn: str) -> str:
    """Return the normalized IEEE-488.2 model field (2nd comma token), or whole reply."""
    text = str(idn or "")
    part = text.split(",", 1)[1].split(",", 1)[0] if "," in text else text
    return part.upper().replace(" ", "")


def _order_probe_addresses(addresses: Iterable[str], priority_hints: Optional[Iterable[str]] = None) -> List[str]:
    """Deduplicate, filter to probeable addresses, and rank by priority_hints index."""
    seen = set()
    candidates: List[str] = []
    for addr in addresses:
        if not _is_probeable_visa_addr(addr):
            continue
        key = str(addr).strip().upper()
        if key in seen:
            continue
        seen.add(key)
        candidates.append(addr)
    hints = [str(h).upper() for h in (priority_hints or ()) if h]
    if not hints:
        return candidates

    def _rank(addr: str) -> int:
        up = str(addr).upper()
        for idx, hint in enumerate(hints):
            if hint in up:
                return idx
        return len(hints)

    return sorted(candidates, key=_rank)


def _no_reply_text(exc: Optional[BaseException] = None) -> str:
    """Neutral unresponsive probe label; never contains the substring 'ERROR'."""
    if exc is None:
        return "[no reply]"
    msg = str(exc).upper()
    name = type(exc).__name__.upper()
    if "TMO" in msg or "TIMEOUT" in msg or "TIMEOUT" in name:
        return "[no reply (timeout)]"
    return "[no reply]"

# Lab GPIB address hints (hints only; *IDN? always decides)
LAKESHORE350_ADDRESS_HINT = "::12::"
LAKESHORE340_ADDRESS_HINT = "::19::"
KEITHLEY6221_ADDRESS_HINT = "::13::"

# Default LS340 channel role labels (editable in UI, written to CSV headers)
DEFAULT_LS340_LABEL_A = "Cold Head"
DEFAULT_LS340_LABEL_B = "Sample Stage"

# Curve metadata (read-only CRVHDR? formatting, matches v9.1)
CURVE_FORMATS = {1: "mV/K", 2: "V/K", 3: "Ohm/K", 4: "log Ohm/K"}
CURVE_KEEP = "(keep present curve)"
CURVE_NONE = "00 - None (raw sensor units)"


def curve_label(number: int, header: Dict[str, Any]) -> str:
    fmt = CURVE_FORMATS.get(header.get("format", 0), "?")
    return f"{int(number):02d} - {header.get('name', '').strip()} ({fmt})"


def curve_matches(sensor_type: int, header: Dict[str, Any]) -> bool:
    """True when a CRVHDR? format fits the selected LS350 sensor type."""
    fmt = header.get("format", 0)
    if sensor_type == 1:
        return fmt in (1, 2)
    if sensor_type in (2, 3):
        return fmt in (3, 4)
    if sensor_type == 4:
        return fmt == 1
    return True


def heater_max_power(current_a: float, resistance_ohm: float, compliance_v: float) -> float:
    """Full-scale power of a current-source heater: min(I^2 R, V^2 / R)."""
    if current_a <= 0 or resistance_ohm <= 0:
        return 0.0
    return min(current_a ** 2 * resistance_ohm, compliance_v ** 2 / resistance_ohm)


def out1_full_power(resistance_code: int, max_current_code: int, user_current: float = 0.0) -> float:
    """Output 1 power on range 5 for an HTRSET setting."""
    r = OUT1_RESISTANCE[int(resistance_code)]
    if int(max_current_code) == 0:
        i = float(user_current)
    else:
        i = OUT1_MAX_CURRENT[int(max_current_code)]
    i = min(i, OUT1_CURRENT_LIMIT[int(resistance_code)])
    return heater_max_power(i, r, OUT1_COMPLIANCE_V)


def out2_full_power(resistance_ohm: float = OUT2_DEFAULT_RESISTANCE) -> float:
    """Output 2 power on range 5 (1 W into 100 ohm, 0.25 W into 25 ohm)."""
    return heater_max_power(OUT2_MAX_CURRENT, float(resistance_ohm), OUT2_COMPLIANCE_V)


def range_power(range_code: int, full_power_w: float) -> float:
    """Power available on a range: each range is one decade below the next."""
    code = int(range_code)
    if code <= 0:
        return 0.0
    return full_power_w / (10 ** (5 - code))


def format_power(watts: float) -> str:
    """ASCII-safe power formatting ('75 W', '7.5 mW', '250 uW')."""
    if watts <= 0:
        return "0 W"
    if watts >= 1:
        return f"{watts:.3g} W"
    if watts >= 1e-3:
        return f"{watts * 1e3:.3g} mW"
    return f"{watts * 1e6:.3g} uW"


def out1_limit_current(max_current_code: int, user_current: float = 0.0, resistance_code: int = 1) -> float:
    """Effective Output 1 current limit (A) for an HTRSET setting."""
    code = int(max_current_code)
    res = int(resistance_code)
    i = float(user_current) if code == 0 else OUT1_MAX_CURRENT[code]
    return min(i, OUT1_CURRENT_LIMIT[res])


def format_out1_limit_line(
    htr_cfg: Optional[Dict[str, Any]], read_at: Optional[str] = None
) -> str:
    """Always-visible Out 1 limit line from a read-back HTRSET dict."""
    if not htr_cfg:
        return OUT1_LIMIT_NOT_READ
    res = int(htr_cfg["resistance"])
    code = int(htr_cfg["max_current"])
    user = float(htr_cfg.get("user_current", 0.0))
    amps = out1_limit_current(code, user, res)
    watts = out1_full_power(res, code, user)
    t_str = read_at if read_at is not None else htr_cfg.get("read_at")
    at_part = f" at {t_str}" if t_str else ""
    return f"Out 1 limit: {amps:g} A = {format_power(watts)} on R5 (read from the LS350{at_part})"


def validate_out1_limit_inputs(
    change_on: bool,
    choice: str,
    user_text: str,
    rated_text: str = "",
) -> Tuple[Optional[int], float, Optional[float]]:
    """Validate typed Out 1 current limit and heater rating fields before connecting.

    Heater rated for (W) is always validated even when change_on is False so it
    also protects against an already-high LS350 limit at Start.
    Returns (max_current_code_or_None, user_current_a, rated_w_or_None).
    """
    rated_w: Optional[float] = None
    raw_r = str(rated_text or "").strip()
    if raw_r:
        try:
            rated_w = float(raw_r)
        except ValueError:
            raise ValueError(
                "Heater rated for (W) must be a number above 0, or left empty."
            ) from None
        if not math.isfinite(rated_w) or rated_w <= 0.0:
            raise ValueError(
                "Heater rated for (W) must be above 0, or left empty."
            )

    if not change_on:
        return None, 0.0, rated_w
    key = str(choice or "").strip()
    if key not in OUT1_CURRENT_LABEL_TO_CODE:
        raise ValueError(
            f"Max current must be one of: {', '.join(OUT1_CURRENT_CHOICES)}."
        )
    code = OUT1_CURRENT_LABEL_TO_CODE[key]
    lo, hi = OUT1_USER_CURRENT_RANGE
    if code == 0:
        raw_u = str(user_text or "").strip()
        try:
            user = float(raw_u)
        except ValueError:
            raise ValueError(
                f"User current (A) must be a number between {lo:g} and {hi:g} A."
            ) from None
        if not math.isfinite(user) or not (lo <= user <= hi):
            raise ValueError(
                f"User current (A) must be between {lo:g} and {hi:g} A (got {raw_u})."
            )
        amps = user
    else:
        user = 0.0
        amps = OUT1_MAX_CURRENT[code]

    if rated_w is not None:
        power_w = amps ** 2 * OUT1_RESISTANCE[1]
        if power_w > rated_w + OUT1_RATED_W_TOL:
            raise ValueError(
                f"Out 1 limit {amps:g} A gives {power_w:.3g} W into 25 ohm, "
                f"above Heater rated for ({rated_w:g} W). Nothing was written."
            )
    return code, user, rated_w


def check_out1_rated_power(htr_cfg: Dict[str, Any], rated_w: Optional[float]) -> None:
    """Refuse Start when the read-back Out 1 limit exceeds Heater rated for (W)."""
    if rated_w is None:
        return
    amps = out1_limit_current(
        htr_cfg["max_current"], htr_cfg["user_current"], htr_cfg["resistance"]
    )
    power_w = amps ** 2 * OUT1_RESISTANCE[1]
    if power_w > float(rated_w) + OUT1_RATED_W_TOL:
        raise RuntimeError(
            f"The LS350 limit {amps:g} A gives {format_power(power_w)}, "
            f"above Heater rated for ({float(rated_w):g} W). Lower the limit first."
        )


def format_out1_limit_preview(
    change_on: bool, choice: str, user_text: str, rated_text: str = ""
) -> str:
    """Live power preview text as the user selects or types an Out 1 limit."""
    if not change_on:
        try:
            _, _, rated_w = validate_out1_limit_inputs(False, choice, user_text, rated_text)
        except ValueError as e:
            return str(e)
        if rated_w is not None:
            return f"Heater rating guard: <= {rated_w:g} W (checked at Start)"
        return ""
    try:
        code, user, rated_w = validate_out1_limit_inputs(True, choice, user_text, rated_text)
    except ValueError as e:
        return str(e)
    amps = out1_limit_current(code, user, 1)
    p5 = out1_full_power(1, code, user)
    p4 = range_power(4, p5)
    base = f"Selected Out 1: {amps:g} A = {format_power(p5)} on R5 (R4 = {format_power(p4)})"
    if rated_w is not None:
        base += f" (<= {rated_w:g} W rating)"
    return base


def out1_start_notes(htr_cfg: Dict[str, Any]) -> List[str]:
    """Plain log notes at Start for the read-back Out 1 HTRSET (never writes)."""
    notes: List[str] = []
    amps = out1_limit_current(
        htr_cfg["max_current"], htr_cfg["user_current"], htr_cfg["resistance"]
    )
    if amps > 1.0 + 1e-6:
        p_est = round(30.0 / amps, 1)
        m_est = round(10.0 / amps, 1)
        notes.append(
            f"The preset PID is meant for 1 A. At {amps:g} A use about "
            f"P = {p_est:g}, MOUT = {m_est:g} %."
        )
    if int(htr_cfg.get("display", 1)) == 2:
        notes.append(
            "This LS350 shows heater output as power: "
            "the default P and MOUT were made for current display."
        )
    return notes


def range_label(code: int, full_power_w: float) -> str:
    code = int(code)
    if code == 0:
        return "0 - Off"
    return f"{code} - {RANGE_NAMES[code]} ({format_power(range_power(code, full_power_w))})"


def parse_range(label: Any) -> int:
    return int(str(label).strip().split()[0])


def watts_from_output(percent: float, range_power_w: float, display_is_power: bool = False) -> float:
    """Actual heater power (W) from HTR? percent and active range full-scale W."""
    if range_power_w <= 0:
        return 0.0
    frac = max(0.0, float(percent)) / 100.0
    return range_power_w * (frac if display_is_power else frac * frac)


# Alias matching T_Control_L350_RangeControl_GUI.py
heater_watts = watts_from_output


def output_from_watts(watts: float, range_power_w: float, display_is_power: bool = False) -> float:
    """Heater output (%) needed to deliver `watts` on `range_power_w`."""
    if range_power_w <= 0 or watts <= 0:
        return 0.0
    frac = max(0.0, float(watts) / float(range_power_w))
    if display_is_power:
        return min(100.0, 100.0 * frac)
    return min(100.0, 100.0 * math.sqrt(frac))


def bumpless_p(p: float, from_range: int, to_range: int, display_is_power: bool = False) -> float:
    """Same-output P scaling across decade range steps, clamped to [0.1, 1000.0]."""
    step = 10.0 if display_is_power else RANGE_STEP_CURRENT
    return max(0.1, min(1000.0, float(p) * step ** (int(from_range) - int(to_range))))


def cross_bumpless_p(
    p_from: float,
    pfs_from: float,
    pfs_to: float,
    display_from_power: bool = False,
    display_to_power: bool = False,
    watts: Optional[float] = None,
) -> float:
    """Match small-signal loop gain dW/de across arbitrary outputs & ranges.

    * Current display on both outputs: P_to = P_from * sqrt(Pfs_from / Pfs_to),
      independent of W0 (generalizes bumpless_p to cross-output handover).
    * Power display on both outputs: P_to = P_from * (Pfs_from / Pfs_to).
    * Mixed displays: matches exact local gain g = 2*sqrt(W0*Pfs)/100 vs Pfs/100.
    Clamped to Model 350 PID limits [0.1, 1000.0].
    """
    if pfs_from <= 0 or pfs_to <= 0:
        return max(0.1, min(1000.0, float(p_from)))
    if (not display_from_power) and (not display_to_power):
        p_to = float(p_from) * math.sqrt(pfs_from / pfs_to)
    elif display_from_power and display_to_power:
        p_to = float(p_from) * (pfs_from / pfs_to)
    else:
        w0 = max(1e-6, float(watts) if watts is not None else 0.5 * min(pfs_from, pfs_to))
        g_from = (pfs_from / 100.0) if display_from_power else (2.0 * math.sqrt(w0 * pfs_from) / 100.0)
        g_to = (pfs_to / 100.0) if display_to_power else (2.0 * math.sqrt(w0 * pfs_to) / 100.0)
        p_to = float(p_from) * (g_from / max(1e-12, g_to))
    return round(max(0.1, min(1000.0, p_to)), 3)


def mout_seed(
    watts: float,
    pfs_to: float,
    display_to_power: bool = False,
    max_pct: float = MOUT_SEED_MAX_PCT,
) -> float:
    """MOUT % to seed on an incoming output so delivered power stays continuous.

    Clamped to [0, max_pct] (default 60 %) so the PID loop retains headroom.
    """
    pct = output_from_watts(watts, pfs_to, display_is_power=display_to_power)
    return round(max(0.0, min(float(max_pct), pct)), 2)


def rescale_mout(
    mout_old: float,
    pfs_old: float,
    pfs_new: float,
    display_is_power: bool = False,
    max_pct: float = MOUT_SEED_MAX_PCT,
) -> float:
    """Rescale a nonzero MOUT % when changing range on the same output."""
    if mout_old <= 0 or pfs_old <= 0 or pfs_new <= 0:
        return 0.0
    w = watts_from_output(mout_old, pfs_old, display_is_power=display_is_power)
    return mout_seed(w, pfs_new, display_to_power=display_is_power, max_pct=max_pct)


# -----------------------------------------------------------------------------
# --- PID PRESETS, RATE TABLES, AND CCR ZONE PRESETS                        ---
# -----------------------------------------------------------------------------

CCR1_BOUND_K = 8.0
PID_CCR1_HIGH = (2.0, 2.0, 0.0)                                   # Out1 R5
PID_CCR1_LOW = (round(bumpless_p(2.0, 5, 4), 1), 2.0, 0.0)        # Out1 R4: P 6.3
PID_CCR_OUT2_STAGE = (10.0, 2.0, 0.0)                             # Out2 R5 (14 Dec 2026 cooldown: P 20 too high for ~450 s sensor lag)
PID_CCR_OUT2_EQUAL = (round(cross_bumpless_p(6.3, 7.5, 0.25), 1), 2.0, 0.0)  # 34.5
# Lab-optimised CCR values (Sep 2026 lab rule, LS340 on this CCR): P 0.5,
# I 4, D 0 on range 5 is the tested 100-310 K setting (same as "LN2 Slow").
# One range down with the same heater power: P x sqrt(10) = 1.6 (the lab
# rule used 1.5 on range 4).  Out 1 rows of the dual-heater zones use these.
PID_CCR_LAB_R5 = (0.5, 4.0, 0.0)                                  # Out1 R5 (tested)
PID_CCR_LAB_R4 = (round(bumpless_p(0.5, 5, 4), 1), 4.0, 0.0)      # Out1 R4: P 1.6
# From the lab data of 29 Dec 2026 (compressor on, Out 1 at 1 A = 25 W on R5):
# simulated, not yet run.
PID_CCR_OUT1_COMPRESSOR = (30.0, 10.0, 0.0)                       # Out1 R5 (simulated)

PID_ULTRA = (0.2, 1.0, 0.0)
PID_SLOW = (0.5, 4.0, 0.0)
PID_MEDIUM = (20.0, 15.0, 0.0)
PID_FAST = (50.0, 20.0, 0.0)

PID_PRESETS = {
    "CCR compressor on (P=30, I=10, D=0) - Out1 R5": PID_CCR_OUT1_COMPRESSOR,
    "CCR lab-tested (P=0.5, I=4, D=0) - Out1 R5": PID_CCR_LAB_R5,
    "CCR lab rule (P=1.6, I=4, D=0) - Out1 R4": PID_CCR_LAB_R4,
    "CCR 1, 8-350 K (P=2, I=2, D=0) - Out1 R5": PID_CCR1_HIGH,
    "CCR 1, below 8 K (P=6.3, I=2, D=0) - Out1 R4": PID_CCR1_LOW,
    "CCR Sample Stage (P=10, I=2, D=0) - Out2 R5": PID_CCR_OUT2_STAGE,
    "CCR Out2 equal-gain (P=34.5, I=2, D=0) - Out2 R5": PID_CCR_OUT2_EQUAL,
    "LN2 Ultra-slow (P=0.2, I=1, D=0) - below 100 K": PID_ULTRA,
    "LN2 Slow (P=0.5, I=4, D=0) - slow heating": PID_SLOW,
    "LN2 Medium (P=20, I=15, D=0) - 100 K and above": PID_MEDIUM,
    "LN2 Fast (P=50, I=20, D=0) - large steps only": PID_FAST,
}
PID_CUSTOM = "Custom (type P, I, D)"

RATE_TABLE_DEFAULT = "77:0.3, 100:0.5, else:5"
# Heating caps from the 14 Dec 2026 passive cooldown (tau ~450 s, so the
# sensor lags the setpoint by about rate x 7.5 min). Untested starting point.
RATE_TABLE_CCR_SLOW = "20:0.3, 60:0.5, 100:1, else:2"
LN2_RATE_CAPS = ((77.0, 0.3), (100.0, 0.5))
LN2_RATE_CAP_ELSE = 5.0

HEATER_OUTPUTS = {1: (1,), 2: (2,), 3: (1, 2)}
FIXED_HEATER_LABELS = {
    1: "Output 1 only (main heater, up to 75 W)",
    2: "Output 2 only (sample heater, 0.25 W into 25 ohm)",
    3: "Both outputs (each with its own PID and range)",
}

# Zone row tuple: (upper_bound_K, heater_code 1|2|3, out1_tuple, out2_tuple)
# where each output tuple is (P, I, D, MOUT_or_'auto', range_code).
MOUT_AUTO = "auto"

ZONES_CCR1 = (
    (CCR1_BOUND_K, 1, PID_CCR1_LOW + (0.0, 4), PID_CCR1_LOW + (0.0, 4)),
    (350.0, 1, PID_CCR1_HIGH + (0.0, 5), PID_CCR1_HIGH + (0.0, 5)),
)

ZONES_LN2 = (
    (100.0, 1, (0.2, 1.0, 0.0, 0.0, 5), (0.2, 1.0, 0.0, 0.0, 5)),
    (340.0, 1, (20.0, 15.0, 0.0, 0.0, 5), (20.0, 15.0, 0.0, 0.0, 5)),
)

# New CCR Dual-Heater presets (Issue #53 E - untested starting points).
CCR_CROSSOVER_K = 6.0
CCR_R4_R5_BOUND_K = 18.0
ZONES_CCR_DUAL = (
    (CCR_CROSSOVER_K, 2, PID_CCR_LAB_R4 + (0.0, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (CCR_R4_R5_BOUND_K, 1, PID_CCR_LAB_R4 + (MOUT_AUTO, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (350.0, 1, PID_CCR_LAB_R5 + (MOUT_AUTO, 5), PID_CCR_OUT2_STAGE + (0.0, 5)),
)

ZONES_CCR_DUAL_STAGE = (
    (6.0, 2, PID_CCR_LAB_R4 + (0.0, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (12.0, 1, PID_CCR_LAB_R4 + (MOUT_AUTO, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (350.0, 1, PID_CCR_LAB_R5 + (MOUT_AUTO, 5), PID_CCR_OUT2_STAGE + (0.0, 5)),
)

# Compressor-on Out 1 default (from 29 Dec 2026 lab data, simulated, not yet run).
# The Out 1 tuples are identical on purpose so PID and MOUT do not change at 6 K
# and 18 K. MOUT is fixed at 10.0 % (not "auto").
ZONES_CCR_OUT1_COMPRESSOR = (
    (6.0, 1, PID_CCR_OUT1_COMPRESSOR + (10.0, 5), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (18.0, 1, PID_CCR_OUT1_COMPRESSOR + (10.0, 5), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (350.0, 1, PID_CCR_OUT1_COMPRESSOR + (10.0, 5), PID_CCR_OUT2_STAGE + (0.0, 5)),
)

CCR_ZONE_PRESETS = {
    "CCR Out 1 only, compressor on (R5, P 30, I 10)": {
        "zones": ZONES_CCR_OUT1_COMPRESSOR,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 315.0,
        "rate_cap_on": False,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": (
            "One setting at all temperatures (Out 1 R5, P 30, I 10, MOUT 10 %); "
            "for Out 1 limited to 1 A (25 W). Simulated from lab data, not yet run. "
            "With the compressor on, 25 W is expected to stop between about 70 and 90 K; "
            "use MOUT 0 to hold below 3.5 K."
        ),
    },
    "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)": {
        "zones": ZONES_CCR_DUAL,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 315.0,
        "rate_cap_on": False,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": (
            "Out 2 R5 (0.25 W, P 10) below 6 K, bumpless handover to Out 1 R4 "
            "(up to 7.5 W, depends on the current limit; P 1.6) up to 18 K, "
            "R5 (up to 75 W, depends on the current limit; lab-tested P 0.5, I 4) above. "
            "Out 2 (0.25 W) reached only about 3.5 K with the compressor on (29 Dec 2026)."
        ),
    },
    "CCR Dual-Heater, Sample Stage (Out 2 < 6 K -> Out 1)": {
        "zones": ZONES_CCR_DUAL_STAGE,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 315.0,
        "rate_cap_on": False,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": (
            "Untested starting point for weakly coupled sample stage: Out 2 R5 below 6 K, "
            "handover to Out 1 R4 / R5. "
            "Out 2 (0.25 W) reached only about 3.5 K with the compressor on (29 Dec 2026)."
        ),
    },
    "CCR Slow Heating (Dual-Heater + rate limits)": {
        "zones": ZONES_CCR_DUAL,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 315.0,
        "rate_cap_on": True,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": (
            "Slow R(T) warming (0.3 K/min < 20 K, 0.5 < 60 K, 1 < 100 K, 2 K/min above) "
            "with dual-heater handover. "
            "Out 2 (0.25 W) reached only about 3.5 K with the compressor on (29 Dec 2026)."
        ),
    },
    "CCR 1, Out 1 only (v9.1 default, 1 W cold head)": {
        "zones": ZONES_CCR1,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 315.0,
        "rate_cap_on": False,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": "Output 1 only (R4 below 8 K, R5 above): use when 0.25 W on Out 2 cannot heat past base T.",
    },
    "LN2 Probe (77-340 K, Out 1 only)": {
        "zones": ZONES_LN2,
        "t_min": 77.0,
        "t_max": 340.0,
        "max_temp": 340.0,
        "rate_cap_on": True,
        "rate_table": RATE_TABLE_DEFAULT,
        "desc": "LN2 dipstick probe defaults from v9.1 (anti-windup below 100 K).",
    },
}

DEFAULT_CCR_PRESET = "CCR Out 1 only, compressor on (R5, P 30, I 10)"
# 315 K default (30 Dec 2026): the Cernox curve on input A ends at 325 K,
# and the lab LS350 held TLIMIT A = 315 K before a run raised it to 355 K.
HARD_TEMP_DEFAULT_K = 315.0
# A PT-100 (LS350 sensor type 2) is unusable as a control sensor below
# about 30 K; the 14 Dec 2026 cooldown floored at ~47 K on one.
PT100_MIN_USEFUL_K = 30.0


def validate_pid(p: float, i: float, d: float) -> None:
    if not 0.1 <= p <= 1000:
        raise ValueError(f"P must be 0.1-1000 on a Model 350, got {p:g}")
    if not 0.1 <= i <= 1000:
        raise ValueError(f"I must be 0.1-1000 on a Model 350, got {i:g} (the 350 has no I = 0)")
    if not 0 <= d <= 200:
        raise ValueError(f"D must be 0-200 % on a Model 350, got {d:g}")


def validate_mout(value: Any) -> Any:
    if isinstance(value, str) and value.strip().lower() == MOUT_AUTO:
        return MOUT_AUTO
    val = float(value)
    if not 0 <= val <= 100:
        raise ValueError(f"Manual output must be 0-100 % (or 'auto'), got {val:g}")
    return val


def validate_keithley_idn(idn: str) -> None:
    """Refuse to send reset/delta commands unless *IDN? identifies a Keithley 6221."""
    up = str(idn or "").upper()
    if "6221" not in up:
        raise RuntimeError(
            f"'{idn}' is not a Keithley Model 6221. "
            "Check that Keithley and Lake Shore VISA addresses are not swapped."
        )


def validate_delta_params(current_a: float, compliance_v: float) -> None:
    """Validate Keithley 6221 Delta Mode current and compliance limits."""
    if not math.isfinite(current_a) or not (0 < current_a <= 0.105):
        raise ValueError(
            f"Apply Current must be positive and at most 0.105 A (105 mA) for K6221, got {current_a:g} A."
        )
    if not math.isfinite(compliance_v) or not (0.1 <= compliance_v <= 105.0):
        raise ValueError(
            f"Compliance voltage must be 0.1-105 V for K6221, got {compliance_v:g} V."
        )


def parse_rate_table(text: str) -> Tuple[Tuple[Tuple[float, float], ...], float]:
    """'20:0.5, 100:1, else:2' -> (((20.0, 0.5), (100.0, 1.0)), 2.0)."""
    caps, default = [], None
    for part in str(text).replace(';', ',').split(','):
        part = part.strip()
        if not part:
            continue
        key, sep, val = part.partition(':')
        if not sep:
            raise ValueError(f"'{part}' is not 'temperature:rate'")
        rate = float(val)
        if rate <= 0:
            raise ValueError(f"rate in '{part}' must be positive")
        if key.strip().lower() == 'else':
            default = rate
        else:
            caps.append((float(key), rate))
    if default is None:
        raise ValueError("the table needs an 'else:<rate>' entry")
    return tuple(sorted(caps)), default


def rate_cap_for(coldest_k: float, caps: Sequence[Tuple[float, float]], default: float) -> float:
    for bound, cap in caps:
        if coldest_k < bound:
            return cap
    return default


def select_zone(
    zones: Sequence[tuple],
    temperature: float,
    cur_idx: Optional[int] = None,
    hyst_k: float = ZONE_HYSTERESIS_K,
) -> int:
    """Zone index for a temperature. With cur_idx (the zone in use) that zone
    is kept until T is more than hyst_k past its bound, on either side, so a
    setpoint on a bound does not switch zones back and forth on noise."""
    if not zones:
        raise ValueError("zone table is empty")
    want = len(zones) - 1
    for idx, zone in enumerate(zones):
        if temperature <= zone[0]:
            want = idx
            break
    if cur_idx is None or not 0 <= cur_idx < len(zones) or want == cur_idx:
        return want
    if want > cur_idx:
        keep = temperature <= zones[cur_idx][0] + hyst_k
    else:
        keep = temperature > zones[cur_idx - 1][0] - hyst_k
    return cur_idx if keep else want


def generate_equal_zones(
    n_segments: int,
    t_min: float = 4.0,
    t_max: float = 350.0,
    template: Sequence[tuple] = ZONES_CCR_DUAL,
) -> List[tuple]:
    n_segments = int(n_segments)
    if n_segments < 1:
        raise ValueError("at least one segment is required")
    if t_max <= t_min:
        raise ValueError("t_max must be above t_min")
    width = (t_max - t_min) / n_segments
    out = []
    for k in range(1, n_segments + 1):
        ub = t_max if k == n_segments else t_min + width * k
        tpl = template[select_zone(template, ub)]
        out.append((round(ub, 3),) + tuple(tpl[1:]))
    return out


def ascii_label(text: Any) -> str:
    """Data-file headers stay ASCII (lab PCs open files as cp1252)."""
    return (
        str(text)
        .replace("\u2192", "->")
        .replace("\u00b5", "u")
        .replace("\u03a9", "Ohm")
        .replace("\u00b1", "+/-")
        .replace("\u0394", "d")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .encode("ascii", "replace")
        .decode("ascii")
    )


def explain_visa_error(exc: Exception) -> str:
    text = str(exc)
    if 'VI_ERROR_ALLOC' in text:
        return (
            "VI_ERROR_ALLOC comes from the VISA driver before any command is sent: "
            "often a stale adapter cached in Keysight Connection Expert."
        )
    if 'VI_ERROR_TMO' in text:
        return (
            "Timeout: the address exists but nothing answered. Check instrument power, "
            "IEEE address, and that no other program holds the session."
        )
    if 'VI_ERROR_RSRC_NFOUND' in text or 'VI_ERROR_RSRC_BUSY' in text:
        return "The resource is missing or busy: rescan and close other programs."
    return ""


# -----------------------------------------------------------------------------
# --- PURE BUMPLESS HANDOVER STATE MACHINE & LAG WATCHDOG                   ---
# -----------------------------------------------------------------------------

@dataclass
class HandoverState:
    """Mutable state tracked across polling ticks for dual-heater control."""
    active_zone: Optional[int] = None
    active_output: Optional[int] = None      # 1 or 2 when single-output zone; None if both
    active_range: Dict[int, int] = None      # {1: r1, 2: r2}
    active_mout: Dict[int, float] = None     # {1: m1, 2: m2}
    out2_latched_off: bool = False           # latched after Out2 -> Out1 handover
    out2_sat_since: Optional[float] = None
    out1_sat_since: Optional[float] = None
    post_switch_remaining: int = 0           # readings to tag 'post_switch'
    forced_range_override: Dict[int, int] = None
    mout_bleed: Dict[int, Tuple[float, float]] = None   # {out: (seed %, t0 monotonic)}

    def __post_init__(self):
        if self.active_range is None:
            self.active_range = {1: 0, 2: 0}
        if self.active_mout is None:
            self.active_mout = {1: 0.0, 2: 0.0}
        if self.forced_range_override is None:
            self.forced_range_override = {}
        if self.mout_bleed is None:
            self.mout_bleed = {}


def start_mout_bleed(
    state: "HandoverState",
    output: int,
    seed: float,
    now: Optional[float] = None,
    end: float = 0.0,
) -> None:
    """Start ramping MOUT on `output` linearly from `seed` to `end` (default 0).
    No-op when seed and end are already equal (including seed == 0, end == 0)."""
    now = time.monotonic() if now is None else float(now)
    s_val, e_val = float(seed), float(end)
    if abs(s_val - e_val) > 1e-9:
        state.mout_bleed[int(output)] = (s_val, now) if e_val == 0.0 else (s_val, now, e_val)
    else:
        state.mout_bleed.pop(int(output), None)


def stop_mout_bleed(state: "HandoverState", output: int) -> None:
    state.mout_bleed.pop(int(output), None)


def mout_bleed_due(
    state: "HandoverState",
    now: Optional[float] = None,
    duration_s: float = MOUT_BLEED_S,
    min_step: float = MOUT_BLEED_MIN_STEP,
) -> List[Tuple[int, float]]:
    """MOUT writes due now as [(output, new %)].  Linear seed -> end (default 0)
    over duration_s; a write is due once it is at least min_step from the last
    value, and the final end value is always written.  The caller writes MOUT,
    then on success sets state.active_mout[out] (and stop_mout_bleed when done)."""
    now = time.monotonic() if now is None else float(now)
    due = []
    for n, entry in sorted(state.mout_bleed.items()):
        seed, t0 = entry[0], entry[1]
        end = float(entry[2]) if len(entry) >= 3 else 0.0
        frac = max(0.0, 1.0 - (now - t0) / max(1e-6, float(duration_s)))
        target = round(end + (seed - end) * frac, 2)
        cur = float(state.active_mout.get(n, seed))
        done = (target <= end) if seed >= end else (target >= end)
        if frac <= 0.0 or done:
            due.append((n, round(end, 2)))
        elif abs(cur - target) >= min_step:
            due.append((n, target))
    return due


class LagWatchdog:
    """Optional ramp-lag monitor (14 Dec 2026 cooldown finding).

    Pauses the LS350 ramp if |SP - T| exceeds max(min_lag_k, rate_k_min * 10)
    (corresponding to rate x 600 s) and resumes once |SP - T| falls below half
    the threshold. Disabled unless the user ticks the opt-in checkbox.
    """

    def __init__(self, enabled: bool = False, min_lag_k: float = 5.0):
        self.enabled = bool(enabled)
        self.min_lag_k = float(min_lag_k)
        self.paused = False

    def threshold_k(self, rate_k_min: float) -> float:
        return max(self.min_lag_k, abs(float(rate_k_min)) * 10.0)

    def check(self, temp: float, setpoint: float, rate_k_min: float) -> Optional[str]:
        if not self.enabled or not (math.isfinite(temp) and math.isfinite(setpoint)):
            return None
        lag = abs(setpoint - temp)
        thresh = self.threshold_k(rate_k_min)
        if not self.paused and lag > thresh:
            self.paused = True
            return "pause"
        if self.paused and lag <= 0.5 * thresh:
            self.paused = False
            return "resume"
        return None


def _find_next_out1_zone(zones: Sequence[tuple], start_idx: int) -> Optional[int]:
    """First zone at or above start_idx that uses Output 1."""
    for i in range(max(0, start_idx), len(zones)):
        if 1 in HEATER_OUTPUTS[zones[i][1]]:
            return i
    return None


def handover_decision(
    state: HandoverState,
    zones: Sequence[tuple],
    temp: float,
    setpoint: float,
    htr_pct: Dict[int, float],
    out1_full_w: float,
    out2_full_w: float,
    display_is_power: Tuple[bool, bool] = (False, False),
    now: Optional[float] = None,
    tol: float = 0.5,
    sat_handover_s: float = OUT2_SAT_HANDOVER_S,
    sat_upshift_s: float = OUT1_SAT_UPSHIFT_S,
) -> Optional[Dict[str, Any]]:
    """Pure decision engine for zone transitions, Out2 <-> Out1 handovers,
    and anti-stall saturation escalation.

    Returns None if no change is needed, or an action dict:
      * {'action': 'handover', 'from_output': 2|1, 'to_output': 1|2,
         'zone_idx': idx, 'reason': str, 'watts': W0,
         'pid': (P, I, D), 'mout': m, 'mout_auto': bool, 'range': r}
      * {'action': 'zone', 'zone_idx': idx, 'reason': str}
      * {'action': 'upshift', 'output': 1, 'from_range': r0, 'to_range': r1,
         'reason': str}
    """
    if not zones:
        return None
    now = time.monotonic() if now is None else float(now)
    disp1, disp2 = display_is_power
    desired_idx = select_zone(zones, temp)
    desired_zone = zones[desired_idx]
    desired_outs = HEATER_OUTPUTS[desired_zone[1]]

    # Initial activation or live zone-table reload (active_zone reset to None).
    # If a single output is already active and the reloaded zone uses the OTHER
    # single output, emit a safe cross-output 'handover' so the outgoing heater
    # turns OFF first and the incoming output starts its ramp cleanly.
    if state.active_zone is None:
        if getattr(state, "_live_reload", False):
            desired_idx = live_reload_zone_index(state, zones, temp, setpoint)
            desired_zone = zones[desired_idx]
            desired_outs = HEATER_OUTPUTS[desired_zone[1]]
        if state.active_output in (1, 2) and len(desired_outs) == 1 and desired_outs[0] != state.active_output:
            f_out = state.active_output
            t_out = desired_outs[0]
            r_from = state.active_range.get(f_out, 5)
            h_from = float(htr_pct.get(f_out, 0.0))
            pfs_from = range_power(r_from, out1_full_w if f_out == 1 else out2_full_w)
            t_cfg = desired_zone[2] if t_out == 1 else desired_zone[3]
            pfs_to = range_power(int(t_cfg[4]), out1_full_w if t_out == 1 else out2_full_w)
            w0 = watts_from_output(h_from, pfs_from, display_is_power=(disp1 if f_out == 1 else disp2))
            seed = (
                mout_seed(w0, pfs_to, display_to_power=(disp1 if t_out == 1 else disp2))
                if t_cfg[3] == MOUT_AUTO else float(t_cfg[3])
            )
            return {
                "action": "handover",
                "from_output": f_out,
                "to_output": t_out,
                "zone_idx": desired_idx,
                "reason": f"zone reload at T={temp:.3f} K",
                "watts": w0,
                "pid": (float(t_cfg[0]), float(t_cfg[1]), float(t_cfg[2])),
                "mout": seed,
                "mout_auto": t_cfg[3] == MOUT_AUTO,
                "range": int(t_cfg[4]),
            }
        return {"action": "zone", "zone_idx": desired_idx, "reason": "initial"}

    cur_idx = state.active_zone
    if cur_idx >= len(zones):
        cur_idx = len(zones) - 1
    cur_zone = zones[cur_idx]
    cur_outs = HEATER_OUTPUTS[cur_zone[1]]
    # Zone changes that keep the output: with hysteresis. The Out2 <-> Out1
    # handovers below have their own bounds and use desired_idx.
    held_idx = select_zone(zones, temp, cur_idx=cur_idx)
    held_outs = HEATER_OUTPUTS[zones[held_idx][1]]

    # --- Case A: Currently running on Output 2 only ---
    if cur_outs == (2,):
        bound = cur_zone[0]
        next_out1_idx = _find_next_out1_zone(zones, cur_idx + 1)

        # Track Output 2 saturation at R5 while below setpoint
        r2 = state.active_range.get(2, cur_zone[3][4])
        h2 = float(htr_pct.get(2, 0.0))
        if r2 >= 5 and h2 >= 98.0 and temp < (setpoint - tol):
            if state.out2_sat_since is None:
                state.out2_sat_since = now
        else:
            state.out2_sat_since = None

        reason = None
        if temp >= bound:
            reason = f"T={temp:.3f} K >= {bound:g} K"
        elif setpoint >= bound + HANDOVER_HYSTERESIS_K:
            reason = f"SP={setpoint:.3f} K >= {bound + HANDOVER_HYSTERESIS_K:g} K (setpoint-led)"
        elif (
            state.out2_sat_since is not None
            and (now - state.out2_sat_since) >= sat_handover_s
        ):
            reason = f"Out2 saturated (>=98 % for {sat_handover_s:g} s below SP)"

        if reason and next_out1_idx is not None:
            target_z = zones[next_out1_idx]
            p1, i1, d1, m1_cfg, r1 = target_z[2]
            pfs2 = range_power(r2, out2_full_w)
            pfs1 = range_power(r1, out1_full_w)
            w0 = watts_from_output(h2, pfs2, display_is_power=disp2)
            seed = mout_seed(w0, pfs1, display_to_power=disp1) if m1_cfg == MOUT_AUTO else float(m1_cfg)
            return {
                "action": "handover",
                "from_output": 2,
                "to_output": 1,
                "zone_idx": next_out1_idx,
                "reason": reason,
                "watts": w0,
                "pid": (float(p1), float(i1), float(d1)),
                "mout": seed,
                "mout_auto": m1_cfg == MOUT_AUTO,
                "range": int(r1),
            }

        # Still inside Output 2 zone (or no Out1 zone exists); check same-output zone change
        if held_idx != cur_idx and held_outs == (2,):
            return {"action": "zone", "zone_idx": held_idx, "reason": f"T={temp:.3f} K"}
        return None

    # --- Case B: Currently running on Output 1 only ---
    if cur_outs == (1,):
        r1 = state.active_range.get(1, cur_zone[2][4])
        h1 = float(htr_pct.get(1, 0.0))

        # Check return to Output 2 (cooling / low-T return) with strict hysteresis + power check
        if desired_outs == (2,):
            if state.out2_latched_off:
                return None
            bound = desired_zone[0]
            pfs1 = range_power(r1, out1_full_w)
            r2_target = int(desired_zone[3][4])
            pfs2 = range_power(r2_target, out2_full_w)
            w1 = watts_from_output(h1, pfs1, display_is_power=disp1)
            can_return = (
                temp <= (bound - HANDOVER_HYSTERESIS_K)
                and setpoint <= (bound - HANDOVER_HYSTERESIS_K)
                and w1 <= OUT1_TO_OUT2_POWER_FRAC * pfs2
            )
            if can_return:
                p2_cfg, i2_cfg, d2_cfg, m2_cfg, r2 = desired_zone[3]
                seed2 = mout_seed(w1, pfs2, display_to_power=disp2) if m2_cfg == MOUT_AUTO else float(m2_cfg)
                return {
                    "action": "handover",
                    "from_output": 1,
                    "to_output": 2,
                    "zone_idx": desired_idx,
                    "reason": f"T={temp:.3f} K & SP={setpoint:.3f} K below {bound - HANDOVER_HYSTERESIS_K:g} K, W1={format_power(w1)}",
                    "watts": w1,
                    "pid": (float(p2_cfg), float(i2_cfg), float(d2_cfg)),
                    "mout": seed2,
                    "mout_auto": m2_cfg == MOUT_AUTO,
                    "range": int(r2),
                }
            # Stay on Output 1 (latched / too much power for Out 2)
            return None

        # Check Output 1 anti-stall upshift when range < 5
        if r1 < 5 and h1 >= 98.0 and temp < (setpoint - tol):
            if state.out1_sat_since is None:
                state.out1_sat_since = now
            elif (now - state.out1_sat_since) >= sat_upshift_s:
                state.out1_sat_since = None
                next_r = min(5, int(r1) + 1)
                return {
                    "action": "upshift",
                    "output": 1,
                    "from_range": int(r1),
                    "to_range": next_r,
                    "reason": f"Out1 R{r1} saturated >=98 % for {sat_upshift_s:g} s below SP",
                }
        else:
            state.out1_sat_since = None

        # Standard Output 1 zone transition
        if held_idx != cur_idx:
            return {"action": "zone", "zone_idx": held_idx, "reason": f"T={temp:.3f} K"}
        return None

    # --- Case C: Both outputs active simultaneously ---
    if held_idx != cur_idx:
        return {"action": "zone", "zone_idx": held_idx, "reason": f"T={temp:.3f} K"}
    return None


# -----------------------------------------------------------------------------
# --- LAKE SHORE 350 CONTROL BACKEND (v9.1 + BUMPLESS HANDOVER)             ---
# -----------------------------------------------------------------------------

# Lake Shore manuals (IEEE-488 / serial interface): start no communication for
# 50 ms after the last one completes, at most 20 per second.
LS_COMMAND_GAP_S = 0.05

# Once a write has failed at shutdown the next ones wait this long only: a live
# instrument takes a command within milliseconds, a dead bus takes none.
DEAD_BUS_TIMEOUT_MS = 1000


def parse_heater_range(reply: Any) -> int:
    """RANGE? reply -> 0 to 5. Both Lake Shores answer with one digit. Any other
    text is a reply to another question: a late HTR? reply "+000.0" must not
    be read as "heater off"."""
    text = str(reply).strip()
    if text not in ("0", "1", "2", "3", "4", "5"):
        raise ValueError(f"'{text[:20]}' is not a heater range (0 to 5)")
    return int(text)


def parse_heater_status(reply: Any) -> int:
    """HTRST? reply -> error code: one digit from an LS350, two from an LS340.
    A late reply to another question must not stop a run as a heater fault."""
    text = str(reply).strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 2):
        raise ValueError(f"'{text[:20]}' is not a heater status")
    return int(text)


class LS350Control:
    """Verified Lake Shore Model 350 backend with dual-heater handover.

    Never sends *RST.  Checks MODEL350 in *IDN? before any write.
    """

    MODEL_TOKENS = ("MODEL350", "MODEL 350")
    INPUT_NUMBERS = {"A": 1, "B": 2, "C": 3, "D": 4}
    HEATER_ERRORS = {
        0: "No error",
        1: "Heater open load",
        2: "Heater short (Output 1) / compliance (Output 2)",
    }
    RDGST_BITS = (
        (1, "invalid reading"),
        (16, "temp underrange"),
        (32, "temp overrange"),
        (64, "sensor units zero"),
        (128, "sensor units overrange"),
    )
    SENSOR_TYPES = {
        0: "Disabled",
        1: "Diode",
        2: "Platinum RTD (PTC)",
        3: "NTC RTD (Cernox, RuOx)",
        4: "Thermocouple (3060 option)",
        5: "Capacitance (3061 option)",
    }
    INPUT_RANGES = {
        0: ["(none)"],
        1: ["2.5 V (silicon diode, e.g. DT-470)", "10 V (GaAlAs diode)"],
        2: ["10 ohm", "30 ohm", "100 ohm", "300 ohm", "1 kohm", "3 kohm", "10 kohm"],
        3: [
            "10 ohm", "30 ohm", "100 ohm", "300 ohm", "1 kohm", "3 kohm",
            "10 kohm", "30 kohm", "100 kohm", "300 kohm",
        ],
        4: ["50 mV"],
        5: ["15 nF", "150 nF"],
    }
    UNITS = {1: "Kelvin", 2: "Celsius", 3: "Sensor units"}
    EXCITATION = {0: "1 mV", 1: "10 mV"}
    DISPLAY_MODES = {
        0: "Input A", 1: "Input B", 2: "Input C", 3: "Input D",
        4: "Custom", 5: "Four Loop", 6: "All Inputs",
    }
    CUSTOM_FIELDS = {0: "2 large", 1: "4 large", 2: "8 small"}
    FIELD_UNITS = {1: "Kelvin", 2: "Celsius", 3: "Sensor units", 4: "Minimum", 5: "Maximum"}
    CURVE_NUMBERS = range(1, 60)
    OFF_TIMEOUT_MS = 2000         # safe_off() on a dead bus must not hang for minutes

    def __init__(self, resource_manager=None, sleep_fn: Callable[[float], None] = time.sleep):
        self.lakeshore = None
        self.idn = ""
        self.address = ""
        self.timeout_ms = 5000
        self._sleep = sleep_fn
        self._last_io = 0.0               # time.monotonic() when the last I/O ended
        self.bus_dead = False             # set by safe_off(), read by last_resort_ifc()
        self.last_pid: Dict[int, Tuple[float, float, float]] = {}
        self.last_mout: Dict[int, float] = {}
        self.last_range: Dict[int, int] = {}
        self._tlimit_op: Optional[Tuple[str, float, Optional[float]]] = None
        self.start_record: Dict[str, Any] = {}
        self.last_out1_limit_changed: bool = False
        if resource_manager is not None:
            self.rm = resource_manager
        else:
            pv = _get_pyvisa()
            if pv is not None:
                try:
                    self.rm = pv.ResourceManager()
                except Exception:
                    self.rm = None
            else:
                self.rm = None

    @property
    def is_connected(self) -> bool:
        return self.lakeshore is not None

    def connect(self, visa_address: str, timeout_ms: int = 5000) -> str:
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        inst = self.rm.open_resource(visa_address)
        inst.timeout = timeout_ms
        inst.read_termination = '\n'
        inst.write_termination = '\n'
        try:
            idn = self._paced(inst.query, '*IDN?').strip()
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            raise
        self.lakeshore = inst
        self.idn = idn
        self.address, self.timeout_ms = visa_address, timeout_ms
        if not self.is_model_350():
            self.close()
            raise RuntimeError(
                f"'{idn}' is not a Lake Shore Model 350. "
                "Check that LS350 and LS340 VISA addresses are not swapped."
            )
        return self.idn

    def is_model_350(self) -> bool:
        idn = self.idn.upper().replace(" ", "")
        return any(tok.replace(" ", "") in idn for tok in self.MODEL_TOKENS)

    def _paced(self, io: Callable[..., Any], *args: Any) -> Any:
        """Run one bus call, LS_COMMAND_GAP_S or more after the last one ended."""
        wait = LS_COMMAND_GAP_S - (time.monotonic() - self._last_io)
        if wait > 0:
            self._sleep(wait)
        try:
            return io(*args)
        finally:
            self._last_io = time.monotonic()

    def _write(self, cmd: str) -> None:
        if not self.lakeshore:
            raise ConnectionError("Not connected to Lake Shore 350.")
        self._paced(self.lakeshore.write, cmd)

    def _query(self, cmd: str) -> str:
        if not self.lakeshore:
            raise ConnectionError("Not connected to Lake Shore 350.")
        try:
            return self._paced(self.lakeshore.query, cmd).strip()
        except Exception:
            # Retry once after clearing bus buffers on transient timeout
            try:
                if hasattr(self.lakeshore, "clear"):
                    self._paced(self.lakeshore.clear)
            except Exception:
                pass
            return self._paced(self.lakeshore.query, cmd).strip()

    def _fields(self, cmd: str, n: int) -> List[str]:
        parts = [p.strip() for p in self._query(cmd).split(",")]
        if len(parts) < n:
            raise ValueError(f"unexpected reply to {cmd}: '{','.join(parts)}'")
        return parts

    def clear_status(self) -> None:
        self._write("*CLS")

    def identify_resources(
        self,
        addresses: Iterable[str],
        timeout_ms: int = PROBE_IDN_TIMEOUT_MS,
        priority_hints: Optional[Iterable[str]] = None,
        on_result: Optional[Callable[[int, int, str, str, Optional[str]], None]] = None,
        required_matchers: Optional[Dict[str, Callable[[str], bool]]] = None,
    ) -> Dict[str, str]:
        """Probe primary GPIB/USB/TCPIP VISA resources with *IDN?.

        Skips ASRL ports, ::INTFC/::BACKPLANE entries, and secondary GPIB
        addresses. Probes priority_hints matches first, streams each probe via
        on_result(idx, total, addr, reply, matched_slot), and stops early once
        every slot in required_matchers has matched. Unresponsive probes return
        '[no reply]' (never containing 'ERROR').
        """
        out: Dict[str, str] = {}
        if not self.rm:
            return out
        ordered = _order_probe_addresses(addresses, priority_hints)
        total = len(ordered)
        matchers = dict(required_matchers or {})
        matched_slots = set()
        for idx, addr in enumerate(ordered, 1):
            inst = None
            reply = "[no reply]"
            try:
                inst = self.rm.open_resource(addr)
                inst.timeout = timeout_ms
                inst.read_termination = '\n'
                inst.write_termination = '\n'
                raw = inst.query("*IDN?").strip()
                reply = raw if raw else "[no reply]"
            except Exception as e:
                reply = _no_reply_text(e)
            finally:
                if inst is not None:
                    try:
                        inst.close()
                    except Exception:
                        pass
                    self._sleep(0.05)
            out[addr] = reply
            matched_slot: Optional[str] = None
            if reply and not reply.startswith("[no reply"):
                for slot, fn in matchers.items():
                    if slot in matched_slots:
                        continue
                    try:
                        if fn(reply):
                            matched_slots.add(slot)
                            matched_slot = slot
                            break
                    except Exception:
                        continue
            if on_result is not None:
                try:
                    on_result(idx, total, addr, reply, matched_slot)
                except Exception:
                    pass
            if matchers and len(matched_slots) >= len(matchers):
                break
        return out

    # -- Control loop & verified writes --

    def get_output_mode(self, output: int) -> Dict[str, int]:
        parts = self._fields(f"OUTMODE? {output}", 3)
        return {
            "mode": int(float(parts[0])),
            "input": int(float(parts[1])),
            "powerup": int(float(parts[2])),
        }

    def prepare_output(self, output: int, control_input: str) -> Dict[str, int]:
        """Ensure Closed Loop PID on control_input; writes only if needed."""
        inp = self.INPUT_NUMBERS[str(control_input).upper()]
        try:
            cur = self.get_output_mode(output)
            if cur["mode"] == 1 and cur["input"] == inp and cur["powerup"] == 0:
                return cur
        except Exception:
            pass
        self._write(f"OUTMODE {output},1,{inp},0")
        self._sleep(0.05)
        mode = self.get_output_mode(output)
        if mode["mode"] != 1 or mode["input"] != inp:
            raise RuntimeError(
                f"OUTMODE {output},1,{inp},0 did not stick: OUTMODE? {output} reads {mode}."
            )
        return mode

    def pin_idle(self, output: int, current_temperature: float, stop_ramp_first: bool = False) -> None:
        """Keep an idle output's setpoint equal to T_meas so its integrator cannot wind up."""
        if stop_ramp_first:
            self._write(f"RAMP {output},0,0")
        self._write(f"SETP {output},{float(current_temperature):.3f}")

    def pin_setpoints(self, outputs: Sequence[int], current_temperature: float) -> None:
        """Turn ramps off and pin setpoints to T_meas before changing PID/range."""
        for n in outputs:
            self._write(f"RAMP {n},0,0")
            self._write(f"SETP {n},{float(current_temperature):.3f}")
        self._sleep(0.08)

    def set_ramp_paused(self, output: int, paused: bool, rate: float = 1.0, target: Optional[float] = None) -> None:
        """Pause or resume the ramp on an active output (used by opt-in LagWatchdog)."""
        if paused:
            self._write(f"RAMP {output},0,0")
        else:
            self._write(f"RAMP {output},1,{float(rate):g}")
            if target is not None:
                self._write(f"SETP {output},{float(target):.3f}")

    def start_ramp_single(self, output: int, target: float, rate: float, start_sp: float) -> None:
        if not (0.001 <= rate <= 100):
            raise ValueError(f"Ramp rate must be 0.001-100 K/min on a Model 350, got {rate}")
        self._write(f"RAMP {output},0,0")
        self._write(f"SETP {output},{float(start_sp):.3f}")
        self._sleep(0.1)
        self._write(f"RAMP {output},1,{float(rate):g}")
        self._write(f"SETP {output},{float(target):.3f}")

    def start_ramp(self, outputs: Sequence[int], target: float, rate: float, current_temperature: float) -> None:
        if not (0.001 <= rate <= 100):
            raise ValueError(f"Ramp rate must be 0.001-100 K/min on a Model 350, got {rate}")
        for n in outputs:
            self._write(f"RAMP {n},0,0")
            self._write(f"SETP {n},{float(current_temperature):.3f}")
        self._sleep(0.15)
        for n in outputs:
            self._write(f"RAMP {n},1,{float(rate):g}")
            self._write(f"SETP {n},{float(target):.3f}")

    def set_pid(self, output: int, p: float, i: float, d: float) -> None:
        validate_pid(p, i, d)
        self._write(f"PID {output},{p:g},{i:g},{d:g}")
        self.__dict__.setdefault("last_pid", {})[int(output)] = (float(p), float(i), float(d))

    def get_pid(self, output: int) -> Tuple[float, float, float]:
        parts = self._fields(f"PID? {output}", 3)
        return float(parts[0]), float(parts[1]), float(parts[2])

    def set_mout(self, output: int, value: float) -> None:
        val = float(value)
        if not 0.0 <= val <= 100.0:
            raise ValueError(f"MOUT must be 0-100 %, got {val:g}")
        self._write(f"MOUT {output},{val:.2f}")
        self.__dict__.setdefault("last_mout", {})[int(output)] = val

    def get_mout(self, output: int) -> float:
        return float(self._query(f"MOUT? {output}"))

    def set_heater_range(self, output: int, range_code: int) -> None:
        range_code = int(range_code)
        if not (0 <= range_code <= 5):
            raise ValueError(f"Heater range must be 0-5, got {range_code}")
        self._write(f"RANGE {output},{range_code}")
        if range_code == 0:
            self.__dict__.setdefault("last_range", {})[int(output)] = 0
        self._sleep(0.05)
        back = self.get_heater_range(output)
        if back != range_code:
            raise RuntimeError(
                f"RANGE {output},{range_code} did not stick: RANGE? {output} = {back}."
            )

    def get_heater_range(self, output: int) -> int:
        val = self._query_parsed(f"RANGE? {output}", parse_heater_range)
        self.__dict__.setdefault("last_range", {})[int(output)] = val
        return val

    def send_output_settings(self, output: int, p: float, i: float, d: float, mout: float, rng: int) -> None:
        """Lower-power-first sequencing for same-output range/PID changes."""
        try:
            old = self.get_heater_range(output)
        except Exception:
            old = int(rng)
        if int(rng) < old:
            self.set_heater_range(output, rng)
            self.set_pid(output, p, i, d)
            self.set_mout(output, mout)
        else:
            self.set_pid(output, p, i, d)
            self.set_mout(output, mout)
            self.set_heater_range(output, rng)

    def handover(
        self,
        from_output: int,
        to_output: int,
        control_input: str,
        pid: Tuple[float, float, float],
        mout_to: float,
        range_to: int,
        target_k: float,
        rate_k_min: float,
        current_temp: float,
        carry_sp: Optional[float] = None,
        ramping: bool = True,
    ) -> None:
        """Bumpless handover between Output 2 and Output 1.

        Exact safety order (outgoing heater OFF before any command to new output):
          1. RANGE from,0 (verified) ; MOUT from,0              [old heater OFF first]
          2. RAMP to,0,0 ; SETP to,<carry_sp>
          3. Verify/set OUTMODE to,1,<in>,0
          4. PID to,P,I,D ; MOUT to,<seed>
          5. (if ramping) RAMP to,1,<rate> ; SETP to,<target>   [to still RANGE 0]
          6. RANGE to,<range_to> (verified)                     [new heater ON last]
          7. RAMP from,0,0 ; SETP from,<current_temp>           [idle output pinned]
        """
        sp_carry = float(current_temp if carry_sp is None else carry_sp)
        # Switch the old output off before any command goes to the new one
        # (30 Dec 2026): on a Model 350 with firmware 1.7, commands to the new
        # output switched the old one off by itself (likely, not proven:
        # OUTMODE on the same input took the input from the old output),
        # causing a false heater trip when RANGE from,0 ran afterwards.
        self.set_heater_range(from_output, 0)
        self.set_mout(from_output, 0.0)
        self._write(f"RAMP {to_output},0,0")
        self._write(f"SETP {to_output},{sp_carry:.3f}")
        self._sleep(0.05)
        self.prepare_output(to_output, control_input)
        self.set_pid(to_output, *pid)
        self.set_mout(to_output, mout_to)
        if ramping and rate_k_min > 0:
            self._write(f"RAMP {to_output},1,{float(rate_k_min):g}")
            self._write(f"SETP {to_output},{float(target_k):.3f}")
        else:
            self._write(f"SETP {to_output},{float(target_k):.3f}")
        self.set_heater_range(to_output, int(range_to))
        self.pin_idle(from_output, current_temp, stop_ramp_first=True)

    def retry_handover(self, from_output: int, to_output: int, control_input: str,
                       pid: Tuple[float, float, float], mout_to: float, range_to: int,
                       target_k: float, rate_k_min: float, current_temp: float,
                       carry_sp: float, ramping: bool = True) -> None:
        """Finish a handover() that lost a command (HANDOVER-RETRY-1, 23 Dec 2026).

        The new heater goes on only after the old one was read back as off, so
        RANGE? of the new output tells how far it got:
          on  -> only tidy up the old output; the ramp goes on from the
                 setpoint the new output has now;
          off -> send the whole handover again. Without a heater the ramp ran
                 ahead of the sample: more than 2 K apart, it starts at T.
        """
        if self.get_heater_range(to_output) > 0:
            self.set_heater_range(from_output, 0)
            self.set_mout(from_output, 0.0)
            self.pin_idle(from_output, current_temp, stop_ramp_first=True)
            if ramping and rate_k_min > 0:
                self.start_ramp_single(to_output, target_k, rate_k_min, self.get_setpoint(to_output))
            else:
                self.pin_idle(to_output, target_k, stop_ramp_first=True)
            return
        if abs(float(carry_sp) - float(current_temp)) > 2.0:
            carry_sp = current_temp
            ramping = ramping or rate_k_min > 0      # back to a held setpoint: at the ramp rate
        self.handover(from_output, to_output, control_input, pid, mout_to, range_to,
                      target_k, rate_k_min, current_temp, carry_sp=carry_sp, ramping=ramping)

    # -- Heater setup, sensor, curves, display, TLIMIT --

    def get_heater_setup(self, output: int = 1) -> Dict[str, Any]:
        cmd = f"HTRSET? {int(output)}"

        def _parse_htrset(raw: str) -> Dict[str, Any]:
            parts = [p.strip() for p in str(raw or "").split(",")]
            if len(parts) != 4:
                raise ValueError(f"unexpected reply to {cmd}: '{str(raw or '').strip()}'")
            res = self._parse_int_token(parts[0], cmd)
            max_cur = self._parse_int_token(parts[1], cmd)
            user_cur = float(parts[2])
            disp = self._parse_int_token(parts[3], cmd)
            if not math.isfinite(user_cur) or user_cur < 0.0:
                raise ValueError(
                    f"invalid user current in reply to {cmd}: '{str(raw or '').strip()}'"
                )
            if res not in OUT1_RESISTANCE:
                raise ValueError(
                    f"unexpected resistance code {res} in reply to {cmd}: '{str(raw or '').strip()}'"
                )
            if max_cur not in (0, 1, 2, 3, 4):
                raise ValueError(
                    f"unexpected max current code {max_cur} in reply to {cmd}: '{str(raw or '').strip()}'"
                )
            if disp not in (1, 2):
                raise ValueError(
                    f"unexpected display code {disp} in reply to {cmd}: '{str(raw or '').strip()}'"
                )
            return {
                "resistance": res,
                "max_current": max_cur,
                "user_current": user_cur,
                "display": disp,
            }

        return self._query_parsed(cmd, _parse_htrset)

    def apply_out1_limit(
        self, max_current: int, user_current: float = 0.0
    ) -> Tuple[Dict[str, Any], str]:
        """Safely change LS350 Output 1 current limit (HTRSET 1) with read-back.

        Steps:
          1. Read HTRSET? 1 (strict parse, keeping resistance and display).
          2. Refuse without writing if resistance is not 1 (25 ohm).
          3. If the setting already matches the wanted limit, write nothing.
          4. Turn both outputs OFF (RANGE 1,0 and RANGE 2,0, each read back).
          5. Write HTRSET 1, wait 0.15 s, read HTRSET? 1 back and compare.
             Raises RuntimeError naming wanted and read-back values on mismatch.
        Returns (read_back_setup, log_message).
        """
        code = int(max_current)
        self.last_out1_limit_changed = False
        if code not in (0, 1, 2, 3, 4):
            raise ValueError("max current code must be 0 (User) or 1-4")
        lo, hi = OUT1_USER_CURRENT_RANGE
        if code == 0:
            user = float(user_current)
            if not math.isfinite(user) or not (lo <= user <= hi):
                raise ValueError(
                    f"User current (A) must be between {lo:g} and {hi:g} A."
                )
        else:
            user = 0.0

        cur = self.get_heater_setup(1)
        if cur["resistance"] != 1:
            ohm = OUT1_RESISTANCE.get(cur["resistance"], cur["resistance"])
            raise RuntimeError(
                f"Out 1 current limit not changed: LS350 HTRSET? 1 reports "
                f"{ohm:g} ohm (code {cur['resistance']}), not 25 ohm (code 1). "
                "Set HTRSET 1 to 25 ohm on the front panel first."
            )

        same_code = cur["max_current"] == code
        same_user = (code != 0) or (abs(cur["user_current"] - user) <= 0.001)
        if same_code and same_user:
            amps = out1_limit_current(cur["max_current"], cur["user_current"], cur["resistance"])
            full_w = out1_full_power(cur["resistance"], cur["max_current"], cur["user_current"])
            return (
                cur,
                f"LS350 Out 1 limit already at {amps:g} A "
                f"({format_power(full_w)} on R5); HTRSET 1 not written.",
            )

        # Never change the current limit while either heater output is on.
        for n in (1, 2):
            self.set_heater_range(n, 0)

        want_amps = out1_limit_current(code, user, cur["resistance"])
        want_w = out1_full_power(cur["resistance"], code, user)
        try:
            cmd = self.set_heater_setup(cur["resistance"], code, user, cur["display"])
            self._sleep(0.15)
            back = self.get_heater_setup(1)
        except Exception as exc:
            raise RuntimeError(
                f"Out 1 limit not confirmed, may now be {want_amps:g} A ({format_power(want_w)}). "
                f"Check it before heating. HTRSET 1 was sent, but not read back. ({exc})"
            ) from exc

        def _desc(res_c: int, cur_c: int, usr_a: float, disp_c: int) -> str:
            lbl = OUT1_CODE_TO_CURRENT_LABEL.get(cur_c, f"code {cur_c}")
            extra = f" ({usr_a:.3f} A)" if cur_c == 0 else ""
            return f"res={res_c}, max_current={cur_c} [{lbl}{extra}], display={disp_c}"

        ok = (
            back["resistance"] == cur["resistance"]
            and back["max_current"] == code
            and back["display"] == cur["display"]
            and (code != 0 or abs(back["user_current"] - user) <= 0.001)
        )
        if not ok:
            want_txt = _desc(cur["resistance"], code, user, cur["display"])
            back_txt = _desc(
                back["resistance"], back["max_current"], back["user_current"], back["display"]
            )
            raise RuntimeError(
                f"LS350 {cmd} did not stick: wanted ({want_txt}), read back ({back_txt}). "
                "Check it before heating."
            )

        self.last_out1_limit_changed = True
        amps = out1_limit_current(back["max_current"], back["user_current"], back["resistance"])
        full_w = out1_full_power(back["resistance"], back["max_current"], back["user_current"])
        return (
            back,
            f"LS350 Out 1 limit set to {amps:g} A ({format_power(full_w)} on R5) via {cmd}. "
            "This limit stays in the LS350 after the run, also for other programs.",
        )

    def set_heater_setup(self, resistance: int, max_current: int, user_current: float, display: int) -> str:
        resistance, max_current, display = int(resistance), int(max_current), int(display)
        if resistance not in OUT1_RESISTANCE:
            raise ValueError("heater resistance must be 1 (25 ohm) or 2 (50 ohm)")
        if max_current not in (0, 1, 2, 3, 4):
            raise ValueError("max current code must be 0 (user) or 1-4")
        if display not in (1, 2):
            raise ValueError("display must be 1 (current) or 2 (power)")
        limit = OUT1_CURRENT_LIMIT[resistance]
        if max_current == 0:
            lo, hi = OUT1_USER_CURRENT_RANGE
            if not lo <= user_current <= min(hi, limit):
                raise ValueError(
                    f"user max current must be {lo:g}-{min(hi, limit):g} A "
                    f"for the {OUT1_RESISTANCE[resistance]:g} ohm setting"
                )
        elif OUT1_MAX_CURRENT[max_current] > limit + 1e-9:
            raise ValueError(
                f"{OUT1_MAX_CURRENT[max_current]:g} A exceeds the "
                f"{OUT1_RESISTANCE[resistance]:g} ohm limit ({limit:g} A)"
            )
        else:
            user_current = 0.0
        cmd = f"HTRSET 1,{resistance},{max_current},{user_current:.3f},{display}"
        self._write(cmd)
        return cmd

    def get_input_type(self, control_input: str) -> Dict[str, int]:
        parts = self._fields(f"INTYPE? {control_input}", 5)
        out = {
            "sensor": int(float(parts[0])),
            "autorange": int(float(parts[1])),
            "range": int(float(parts[2])),
            "compensation": int(float(parts[3])),
            "units": int(float(parts[4])),
        }
        out["excitation"] = int(float(parts[5])) if len(parts) > 5 and parts[5] else 0
        return out

    def set_input_type(
        self, control_input: str, sensor: int, autorange: bool, rng: int,
        compensation: bool, units: int, excitation: int,
    ) -> str:
        sensor = int(sensor)
        if sensor not in self.SENSOR_TYPES:
            raise ValueError("sensor type must be 0-5")
        if not 0 <= int(rng) < len(self.INPUT_RANGES[sensor]):
            raise ValueError(f"range {rng} is not valid for {self.SENSOR_TYPES[sensor]}")
        if int(units) not in self.UNITS:
            raise ValueError("units must be 1 (K), 2 (C) or 3 (sensor)")
        autorange_i = int(autorange) if sensor in (2, 3) else 0
        comp_i = int(compensation) if sensor in (2, 3, 4, 5) else 0
        exc_i = int(excitation) if sensor == 3 else 0
        cmd = f"INTYPE {control_input},{sensor},{autorange_i},{int(rng)},{comp_i},{int(units)},{exc_i}"
        self._write(cmd)
        return cmd

    def get_input_curve(self, control_input: str) -> int:
        return int(float(self._query(f"INCRV? {control_input}")))

    def set_input_curve(self, control_input: str, curve: int) -> str:
        if not 0 <= int(curve) <= 59:
            raise ValueError("curve must be 0-59")
        cmd = f"INCRV {control_input},{int(curve)}"
        self._write(cmd)
        return cmd

    def read_curve_headers(self) -> Dict[int, Dict[str, Any]]:
        """Read-only CRVHDR? 1..59 query; never writes or deletes curves."""
        found: Dict[int, Dict[str, Any]] = {}
        for num in self.CURVE_NUMBERS:
            try:
                parts = self._fields(f"CRVHDR? {num}", 5)
                name = parts[0].strip()
                fmt = int(float(parts[2]))
                if name and fmt > 0:
                    found[num] = {
                        "name": name,
                        "serial": parts[1].strip(),
                        "format": fmt,
                        "limit": float(parts[3]),
                        "coeff": int(float(parts[4])),
                    }
            except Exception:
                continue
        return found

    def get_display(self) -> Tuple[int, int, int]:
        parts = self._fields("DISPLAY?", 3)
        return int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))

    def set_display(self, mode: int, fields: int, out_loop: int) -> str:
        cmd = f"DISPLAY {int(mode)},{int(fields)},{int(out_loop)}"
        self._write(cmd)
        return cmd

    def get_display_field(self, field_num: int) -> Tuple[int, int]:
        parts = self._fields(f"DISPFLD? {int(field_num)}", 2)
        return int(float(parts[0])), int(float(parts[1]))

    def set_display_field(self, field_num: int, inp: int, units: int) -> str:
        cmd = f"DISPFLD {int(field_num)},{int(inp)},{int(units)}"
        self._write(cmd)
        return cmd

    START_STATUS_WARNING_PREFIXES = (
        "The LS350 will switch the heaters off at ",
        "The sensor curve ends at ",
    )

    @staticmethod
    def _parse_single_float(reply: str, cmd: str, min_val: Optional[float] = None) -> float:
        text = str(reply or "").strip()
        if not text or "," in text:
            raise ValueError(f"unexpected reply to {cmd}: '{text}'")
        val = float(text)
        if not math.isfinite(val):
            raise ValueError(f"non-finite reply to {cmd}: '{text}'")
        if min_val is not None and val < min_val:
            raise ValueError(f"out-of-range reply to {cmd}: '{text}'")
        return val

    @staticmethod
    def _parse_int_token(token: str, cmd: str) -> int:
        text = str(token or "").strip()
        if not text:
            raise ValueError(f"empty field in reply to {cmd}")
        s = text[1:] if text[0] in "+-" else text
        if not s.isdigit():
            raise ValueError(f"non-integer field '{text}' in reply to {cmd}")
        return int(text)

    def _query_parsed(self, cmd: str, parser: Callable[[str], Any]) -> Any:
        """Query and parse a reply; on a malformed reply, clear once and retry."""
        try:
            return parser(self._query(cmd))
        except ValueError:
            try:
                if self.lakeshore is not None and hasattr(self.lakeshore, "clear"):
                    self._paced(self.lakeshore.clear)
            except Exception:
                pass
            return parser(self._query(cmd))

    def get_tlimit(self, control_input: str) -> float:
        inp = str(control_input).strip().upper()
        cmd = f"TLIMIT? {inp}"

        asked = []

        def _parse_tlimit(raw: str) -> float:
            # TLIMIT? answers +nnnn. Anything with a decimal point is another
            # query's late reply (KRDG?, HTR?) and must not pass as a limit.
            val = self._parse_int_token(raw, cmd)
            if val < 0:
                raise ValueError(f"out-of-range reply to {cmd}: '{raw}'")
            # A short number can be a late RANGE? or HTRST?: ask once more.
            asked.append(raw)
            if len(raw.strip()) < 5 and len(asked) == 1:
                raise ValueError(f"unusual reply to {cmd}: '{raw}'")
            return float(val)

        return self._query_parsed(cmd, _parse_tlimit)

    def set_tlimit(self, control_input: str, limit_k: float) -> float:
        old = self.get_tlimit(control_input)
        self._write(f"TLIMIT {control_input},{float(limit_k):.2f}")
        return old

    def apply_tlimit(self, control_input: str, safety_max_k: float) -> Tuple[float, bool, str]:
        """Apply Safety Max to LS350 TLIMIT without ever raising a lower limit.

        Reads TLIMIT? first:
          * 0 (off) or above floor(safety_max_k): writes floor(safety_max_k) as
            a whole kelvin (TLIMIT <in>,<n>) and reads TLIMIT? back; raises
            RuntimeError if the read-back differs.
          * at or below floor(safety_max_k): writes nothing.
        Returns (effective_limit_k, written, log_message).
        """
        inp = str(control_input).strip().upper()
        if inp not in self.INPUT_NUMBERS:
            raise ValueError(f"LS350 control input must be A-D, got '{control_input}'")
        smax = float(safety_max_k)
        if not math.isfinite(smax):
            raise ValueError(f"Safety Max must be finite, got {safety_max_k!r}")
        want = math.floor(smax)
        if want < 1:
            raise ValueError(
                f"Safety Max {smax:g} K rounds down to {want} K; "
                "TLIMIT must be at least 1 K (0 disables hardware protection)."
            )
        old = self.get_tlimit(inp)
        self._tlimit_op = None
        if old == 0.0 or old > want:
            self._write(f"TLIMIT {inp},{want}")
            back = self.get_tlimit(inp)
            if abs(back - want) > 1e-6:
                raise RuntimeError(
                    f"LS350 TLIMIT {inp},{want} did not stick: "
                    f"TLIMIT? {inp} read back {back:g} K (expected {want} K)."
                )
            self._tlimit_op = (inp, float(old), float(want))
            msg = f"LS350 TLIMIT {inp} set to {want} K (was {old:g} K)."
            return float(want), True, msg
        self._tlimit_op = (inp, float(old), None)
        msg = (
            f"LS350 TLIMIT {inp} stays at {old:g} K (Safety Max is {smax:g} K). "
            "To raise it, use the front panel or LS350 Direct Control."
        )
        return old, False, msg

    def start_warnings(
        self,
        control_input: str,
        target_k: float,
        safety_max_k: float,
        tlimit_k: Optional[float] = None,
    ) -> List[str]:
        """Read-only Start checks (never writes, never raises).

        Returns a list of plain warning/note texts for:
          1. Effective TLIMIT on control_input <= target_k.
          2. Curve upper end on control_input (INCRV? then CRVHDR?) < Safety Max or target.
          3. Any other input (A-D) having TLIMIT > 0.
          4. Outputs 3 or 4 in an active mode (OUTMODE not 0 or 4).
        A malformed reply appends one note line and the checks continue. No
        answer at all ends the checks: each one would wait for two timeouts.
        """
        warnings: List[str] = []
        inp = str(control_input).strip().upper()
        tgt = float(target_k)
        smax = float(safety_max_k)
        rec: Dict[str, Any] = {
            "tlimit": {"read": {"A": None, "B": None, "C": None, "D": None}, "written": None},
            "curve_upper_limit_K": None,
            "out3_mode": None,
            "out4_mode": None,
        }
        self.start_record = rec
        op = getattr(self, "_tlimit_op", None)
        self._tlimit_op = None

        def failed(what: str, e: Exception) -> bool:
            """Note a failed check; True when the LS350 did not answer."""
            silent = not isinstance(e, ValueError)
            warnings.append(
                f"Start check: could not read {what} ({e})."
                + (" The LS350 did not answer; other Start checks skipped." if silent else "")
            )
            return silent

        # 1. Control input TLIMIT vs target
        lim = tlimit_k
        if lim is None:
            try:
                lim = self.get_tlimit(inp)
            except Exception as e:
                if failed(f"temperature limit on input {inp}", e):
                    return warnings
        elif not math.isfinite(lim):
            lim = None
        if op is not None and op[0] == inp:
            rec["tlimit"]["read"][inp] = op[1]
            rec["tlimit"]["written"] = {inp: op[2]} if op[2] is not None else None
        elif lim is not None:
            rec["tlimit"]["read"][inp] = float(lim)
        if lim is not None and lim > 0.0 and lim <= tgt:
            warnings.append(
                f"The LS350 will switch the heaters off at {lim:g} K, before the target."
            )

        # 2. Curve upper end on control input (INCRV? then CRVHDR?, read-only)
        try:
            incrv_cmd = f"INCRV? {inp}"

            def _parse_incrv(raw: str) -> int:
                num = self._parse_int_token(raw, incrv_cmd)
                if not 0 <= num <= 59:
                    raise ValueError(f"curve number out of range: '{raw}'")
                return num

            crv_num = self._query_parsed(incrv_cmd, _parse_incrv)
            if crv_num > 0:
                hdr_cmd = f"CRVHDR? {crv_num}"

                def _parse_crvhdr(raw: str) -> Optional[float]:
                    parts = [p.strip() for p in str(raw or "").split(",")]
                    if len(parts) != 5:
                        raise ValueError(f"unexpected reply to {hdr_cmd}: '{raw}'")
                    if parts[0].isdigit() and parts[1] in ("0", "1") and parts[3] in ("0", "1"):
                        raise ValueError(f"unexpected reply to {hdr_cmd}: '{raw}'")
                    fmt = self._parse_int_token(parts[2], hdr_cmd)
                    coeff = self._parse_int_token(parts[4], hdr_cmd)
                    if fmt not in (0, 1, 2, 3, 4) or coeff not in (0, 1, 2):
                        raise ValueError(f"unexpected reply to {hdr_cmd}: '{raw}'")
                    if fmt == 0:
                        return None
                    return self._parse_single_float(parts[3], hdr_cmd, min_val=0.0)

                crv_limit = self._query_parsed(hdr_cmd, _parse_crvhdr)
                if crv_limit is not None and crv_limit > 0.0:
                    rec["curve_upper_limit_K"] = float(crv_limit)
                if crv_limit is not None and crv_limit > 0.0 and (smax > crv_limit or tgt > crv_limit):
                    warnings.append(f"The sensor curve ends at {crv_limit:g} K.")
        except Exception as e:
            if failed(f"sensor curve on input {inp}", e):
                return warnings

        # 3. Other inputs (A-D) with TLIMIT > 0
        for ch in ("A", "B", "C", "D"):
            if ch == inp:
                continue
            try:
                other_lim = self.get_tlimit(ch)
                rec["tlimit"]["read"][ch] = float(other_lim)
            except Exception as e:
                if failed(f"temperature limit on input {ch}", e):
                    return warnings
                continue
            if other_lim > 0.0:
                warnings.append(
                    f"Input {ch} has a limit of {other_lim:g} K: "
                    "above it the LS350 switches both heaters off."
                )

        # 4. Outputs 3 and 4 in an active mode (OUTMODE not 0 or 4)
        active_analog: List[int] = []
        for out in (3, 4):
            om_cmd = f"OUTMODE? {out}"

            def _parse_om(raw: str, _cmd: str = om_cmd) -> int:
                parts = [p.strip() for p in str(raw or "").split(",")]
                if len(parts) != 3:
                    raise ValueError(f"unexpected reply to {_cmd}: '{raw}'")
                mode = self._parse_int_token(parts[0], _cmd)
                in_num = self._parse_int_token(parts[1], _cmd)
                pwrup = self._parse_int_token(parts[2], _cmd)
                if not (0 <= mode <= 5 and 0 <= in_num <= 4 and 0 <= pwrup <= 1):
                    raise ValueError(f"out-of-range reply to {_cmd}: '{raw}'")
                return mode

            try:
                mode = self._query_parsed(om_cmd, _parse_om)
                rec[f"out{out}_mode"] = int(mode)
                if mode not in (0, 4):
                    active_analog.append(out)
            except Exception as e:
                if failed(f"output {out} mode", e):
                    return warnings
        if active_analog:
            warnings.append(f"LS350 analog out {active_analog} active (not changed).")

        return warnings

    # -- Readings --

    def get_temperature(self, control_input: str = "A") -> float:
        return float(self._query(f"KRDG? {control_input}"))

    def get_reading_status_code(self, control_input: str = "A") -> int:
        return int(float(self._query(f"RDGST? {control_input}")))

    def get_reading_status(self, control_input: str = "A") -> str:
        code = self.get_reading_status_code(control_input)
        return "; ".join(n for bit, n in self.RDGST_BITS if code & bit)      # no comma: it goes into CSV files

    def get_setpoint(self, output: int) -> float:
        return float(self._query(f"SETP? {output}"))

    def get_heater_output(self, output: int) -> float:
        return float(self._query(f"HTR? {output}"))

    def get_heater_status(self, output: int) -> Tuple[int, str]:
        cmd = f"HTRST? {output}"
        code = self._query_parsed(cmd, parse_heater_status)
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    def _analog_output_modes(self) -> Dict[int, int]:
        """OUTMODE? mode of analog outputs 3 and 4 (those that answer)."""
        modes = {}
        for out in (3, 4):
            try:
                modes[out] = int(self.get_output_mode(out).get("mode", 0))
            except Exception:
                pass
        return modes

    def check_analog_outputs_active(self) -> List[int]:
        """Analog outputs (3, 4) that control or supply something: closed loop
        PID, zone, open loop or warmup supply (OUTMODE 1, 2, 3, 5). Off (0) and
        Monitor Out (4, a reading as a voltage) heat nothing and do not count."""
        return [out for out, mode in self._analog_output_modes().items() if mode not in (0, 4)]

    def check_analog_monitor_outputs(self) -> List[int]:
        """Analog outputs (3, 4) in Monitor Out mode (OUTMODE 4)."""
        return [out for out, mode in self._analog_output_modes().items() if mode == 4]

    # -- Safe stop & shutdown --

    def _reopen(self) -> None:
        """Open the same address again and drop the old session. If it cannot
        be opened the old session stays in use."""
        old = self.lakeshore
        inst = self.rm.open_resource(self.address)
        inst.timeout = self.timeout_ms
        inst.read_termination = '\n'
        inst.write_termination = '\n'
        self.lakeshore = inst
        if old is not inst:
            try:
                old.close()
            except Exception:
                pass

    def _set_timeout(self, timeout_ms: int) -> None:
        try:
            self.lakeshore.timeout = timeout_ms
        except Exception:
            pass

    def _range_off(self, output: int, verify: bool) -> Tuple[str, bool]:
        """RANGE n,0 once, read back if asked. -> (problem or '', write sent)."""
        sent = False
        try:
            self._write(f"RANGE {output},0")
            sent = True
            if verify:
                back = parse_heater_range(self._paced(self.lakeshore.query, f"RANGE? {output}"))
                if back != 0:
                    return f"RANGE? {output} read back {back} after RANGE {output},0", sent
        except Exception as e:
            return f"RANGE {output},0 failed: {e}", sent
        return "", sent

    def safe_off(self, outputs: Sequence[int] = (1, 2), verify: bool = True) -> List[str]:
        """Turn off heaters (RANGE n,0 verified), stop ramps, and clear MOUT n,0.

        Up to 3 rounds: as is, after a device clear, after reopening the VISA
        session.  Every round tries each output that is not yet confirmed off,
        so a fault on one never delays the other.  When no write AND no device
        clear gets through, the second round is left out and the waits are cut
        to DEAD_BUS_TIMEOUT_MS (about 6 s in all on a dead bus); bus_dead is
        then True unless the reopened session takes a write.  Later steps run
        in their own try blocks.  Returns the list of problem strings; one
        starting with "RANGE" or "LS350" means that the heater state is not
        known to be off.
        """
        self.bus_dead = False
        if not self.lakeshore:
            return [f"LS350 not connected: RANGE 0 not sent to {list(outputs)}"]
        off_ms = min(int(self.timeout_ms), self.OFF_TIMEOUT_MS)
        dead_ms = min(off_ms, DEAD_BUS_TIMEOUT_MS)
        failed: Dict[int, str] = {n: "" for n in outputs}
        sent = True                       # did a write of the last round get through
        clear_failed = False
        for step in ("as is", "device clear", "reopen"):
            self._set_timeout(off_ms if sent else dead_ms)
            if step == "device clear":
                try:
                    self._paced(self.lakeshore.clear)
                except Exception:
                    clear_failed = True
                    if not sent:
                        continue              # nothing gets through: no second round
            elif step == "reopen":
                try:
                    self._reopen()
                except Exception:
                    pass                      # still try RANGE 0 on what is there
                self._set_timeout(off_ms if sent else dead_ms)
            sent = False
            for n in list(failed):
                failed[n], ok = self._range_off(n, verify)
                sent = sent or ok
                self._set_timeout(off_ms if ok else dead_ms)
            failed = {n: text for n, text in failed.items() if text}
            if not failed:
                break
        self.bus_dead = clear_failed and not sent
        problems: List[str] = list(failed.values())
        if self.bus_dead:
            problems.append("LS350 takes no command: RAMP n,0,0 and MOUT n,0 not sent")
        else:
            for cmd in [f"RAMP {n},0,0" for n in outputs] + [f"MOUT {n},0" for n in outputs]:
                try:
                    self._write(cmd)
                except Exception as e:
                    problems.append(f"{cmd} failed: {e}")
                    self._set_timeout(dead_ms)
        self._set_timeout(self.timeout_ms)
        return problems

    def close(self) -> None:
        if self.lakeshore:
            try:
                self.lakeshore.close()
            except Exception:
                pass
            finally:
                self.lakeshore = None
        self.__dict__.setdefault("last_pid", {}).clear()
        self.__dict__.setdefault("last_mout", {}).clear()
        self.__dict__.setdefault("last_range", {}).clear()


# -----------------------------------------------------------------------------
# --- LAKE SHORE 340 DUAL-SENSOR AUXILIARY READER (NEVER RAISES)            ---
# -----------------------------------------------------------------------------

LS340_RDGST_BITS = (
    (1, "invalid reading"),
    (2, "old reading"),
    (16, "temp underrange"),
    (32, "temp overrange"),
    (64, "units zero"),
    (128, "units overrange"),
)


def describe_ls340_status(code: Any) -> str:
    try:
        val = int(code)
    except (TypeError, ValueError):
        return f"status:{code}"
    if val == 0:
        return "OK"
    names = [name for bit, name in LS340_RDGST_BITS if val & bit]
    return "; ".join(names) if names else f"RDGST {val}"


class LS340Reader:
    """Auxiliary dual-sensor (A & B) reader for Lake Shore Model 340.

    The LS340 is a side log: nothing it does may disturb the sample
    measurement. So:
      * Never sends *RST or Model 350 syntax (RANGE 1,0 / HTR? 1).
      * Verifies MODEL340 in *IDN? on connect.
      * try_connect() never raises; a failed connect keeps the address and
        read_ab() retries it (recover(), rate limited as below).
      * read_ab() NEVER raises: (T_A, T_B, status_A, status_B) with NaN and
        a status text on error, and sets .dropout (True while an LS340 was
        asked for but gives no reading), which the data files flag.
      * Dropout recovery (Issue #53 I), see recover(): after FAIL_LIMIT
        consecutive failures, Selected Device Clear (viClear) -> *CLS ->
        close and reopen the session (*IDN? checked). Never *RST (it resets
        the 340 control loop). Never Interface Clear: IFC resets the GPIB
        interface of EVERY instrument on the bus (LS350, Keithley, analyzer)
        and can abort a transfer in progress, so it is left out on purpose.
        Recovery runs at most once per backoff period, the period doubling
        from BACKOFF_S up to BACKOFF_MAX_S until a reading succeeds, so a dead
        LS340 costs a few short timeouts every few minutes, not one per point.
      Recovery steps are queued as console messages: pop_events().
    """

    MODEL_TOKENS = ("MODEL340", "MODEL 340")
    BACKOFF_S = 30.0
    BACKOFF_MAX_S = 300.0
    FAIL_LIMIT = 3

    def __init__(
        self,
        resource_manager=None,
        sleep_fn: Callable[[float], None] = time.sleep,
        async_recovery: bool = False,
    ):
        self.instrument = None
        self.idn = ""
        self.address = ""
        self.timeout_ms = 2000
        self._sleep = sleep_fn
        self._last_io = 0.0               # time.monotonic() when the last I/O ended
        self._io_lock = _ccr_threading.Lock()   # innermost: nothing is locked inside
        self._async_recovery = bool(async_recovery)
        self._recover_lock = _ccr_threading.Lock()
        self._state_lock = _ccr_threading.Lock()
        self._events_lock = _ccr_threading.Lock()
        self._recovering = False
        self._close_gen = 0
        self.consecutive_errors = 0
        self._next_retry_at = 0.0
        self._backoff_s = self.BACKOFF_S
        self.last_error = ""
        self.dropout = False
        self.recoveries = 0
        self._events = deque(maxlen=50)
        if resource_manager is not None:
            self.rm = resource_manager
        else:
            pv = _get_pyvisa()
            if pv is not None:
                try:
                    self.rm = pv.ResourceManager()
                except Exception:
                    self.rm = None
            else:
                self.rm = None

    def _paced(self, io: Callable[..., Any], *args: Any) -> Any:
        """Run one bus call, LS_COMMAND_GAP_S or more after the last one ended
        (one at a time: recovery may run on its own thread)."""
        with self._io_lock:
            wait = LS_COMMAND_GAP_S - (time.monotonic() - self._last_io)
            if wait > 0:
                self._sleep(wait)
            try:
                return io(*args)
            finally:
                self._last_io = time.monotonic()

    @property
    def is_connected(self) -> bool:
        return self.instrument is not None

    @property
    def is_requested(self) -> bool:
        """True when an LS340 address was given, even if it is not answering."""
        return bool(self.address)

    def try_connect(self, visa_address: str, timeout_ms: int = 2000) -> str:
        """connect() that never raises. Returns '' on success, else the error.

        The address is kept either way, so read_ab() keeps retrying it.
        """
        self.address = str(visa_address or "")
        self.timeout_ms = int(timeout_ms)
        if not self.address:
            return "no address"
        try:
            self.connect(self.address, timeout_ms)
            return ""
        except Exception as e:
            self.last_error = str(e)
            self._next_retry_at = time.monotonic() + self.BACKOFF_S
            if isinstance(e, RuntimeError) and "not a Lake Shore Model 340" in str(e):
                self.address = ""      # wrong instrument: never retry it
            return str(e)

    def connect(
        self,
        visa_address: str,
        timeout_ms: int = 2000,
        _expected_gen: Optional[int] = None,
    ) -> str:
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        with self._state_lock:
            gen = self._close_gen if _expected_gen is None else _expected_gen
            if self._close_gen != gen:
                raise ConnectionError("LS340 closed before connect completed.")
        inst = self.rm.open_resource(visa_address)
        inst.timeout = timeout_ms
        inst.read_termination = '\n'
        inst.write_termination = '\n'
        try:
            idn = self._paced(inst.query, "*IDN?").strip()
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            raise
        with self._state_lock:
            if self._close_gen != gen:
                try:
                    inst.close()
                except Exception:
                    pass
                raise ConnectionError("LS340 closed while connecting.")
            self.address = str(visa_address)
            self.timeout_ms = int(timeout_ms)
            self.instrument = inst
            self.idn = idn
            self.consecutive_errors = 0
            self._next_retry_at = 0.0
            self.last_error = ""
        if not self.is_model_340():
            self.close()
            raise RuntimeError(
                f"'{idn}' is not a Lake Shore Model 340. "
                "Check that LS350 and LS340 VISA addresses are not swapped."
            )
        return self.idn

    def is_model_340(self) -> bool:
        idn = self.idn.upper().replace(" ", "")
        return any(tok.replace(" ", "") in idn for tok in self.MODEL_TOKENS)

    def clear_status(self) -> None:
        if self.instrument:
            self._paced(self.instrument.write, "*CLS")

    def get_heater_range(self) -> int:
        if not self.instrument:
            raise ConnectionError("Not connected to Lake Shore 340.")
        try:
            return parse_heater_range(self._paced(self.instrument.query, "RANGE?"))
        except ValueError:                      # a late reply to another question: ask again
            self._sleep(0.2)
            return parse_heater_range(self._paced(self.instrument.query, "RANGE?"))

    def get_heater_output(self) -> float:
        if not self.instrument:
            raise ConnectionError("Not connected to Lake Shore 340.")
        return float(self._paced(self.instrument.query, "HTR?").strip())

    def ensure_heater_off(self) -> int:
        """Send 340-dialect RANGE 0 and verify RANGE? == 0."""
        if not self.instrument:
            raise ConnectionError("Not connected to Lake Shore 340.")
        self._paced(self.instrument.write, "*CLS")
        self._sleep(0.1)
        self._paced(self.instrument.write, "RANGE 0")
        self._sleep(0.2)
        rb = self.get_heater_range()
        if rb != 0:
            raise RuntimeError(
                f"LS340 RANGE 0 did not stick: RANGE? reads {rb}. Check front panel."
            )
        return rb

    def _drop_session(self) -> None:
        """Close the VISA session but keep the address for a later retry."""
        inst, self.instrument = self.instrument, None
        if inst is not None:
            try:
                inst.close()
            except Exception:
                pass

    def pop_events(self) -> List[str]:
        """Recovery messages queued since the last call (for the console)."""
        with self._events_lock:
            out = list(self._events)
            self._events.clear()
        return out

    def _push_event(self, msg: str) -> None:
        with self._events_lock:
            self._events.append(msg)

    def _start_async_recovery(self, now: float) -> None:
        """Run recover() on a background daemon thread so Tk stays responsive."""
        with self._recover_lock:
            if self._recovering:
                return
            self._recovering = True

        def _worker() -> None:
            try:
                self.recover(now)
            finally:
                with self._recover_lock:
                    self._recovering = False

        _ccr_threading.Thread(target=_worker, daemon=True).start()

    def recover(self, now: Optional[float] = None) -> bool:
        """LS340 dropout recovery without a power cycle.  Never raises.

        1. Selected Device Clear (pyvisa clear() = viClear), addressed to
           the LS340 only; 2. *CLS; 3. close and reopen the session, which
           checks *IDN? again.  NO *RST: it resets the 340 control loop.
        NO Interface Clear: it would reset the bus interface of every other
        instrument (LS350, Keithley, analyzer) and can cut their transfers.
        Rate limited: the next attempt is allowed only after the backoff
        period, which doubles (BACKOFF_S .. BACKOFF_MAX_S) until a reading
        succeeds.  Returns True when the session is open again.
        """
        now = time.monotonic() if now is None else float(now)
        wait = self._backoff_s
        self._next_retry_at = now + wait
        self._backoff_s = min(self._backoff_s * 2.0, self.BACKOFF_MAX_S)
        with self._state_lock:
            gen = self._close_gen
            addr = self.address
            inst, self.instrument = self.instrument, None
        if not addr:
            return False
        self.recoveries += 1
        steps: List[str] = []
        if inst is None and self.rm is not None:
            try:
                inst = self.rm.open_resource(addr)
                inst.timeout = self.timeout_ms
                inst.read_termination = '\n'
                inst.write_termination = '\n'
            except Exception as e:
                inst = None
                steps.append(f"open failed ({type(e).__name__})")
        if inst is not None:
            try:
                self._paced(inst.clear)
                steps.append("device clear")
            except Exception as e:
                steps.append(f"device clear failed ({type(e).__name__})")
            try:
                self._paced(inst.write, "*CLS")
                steps.append("*CLS")
            except Exception as e:
                steps.append(f"*CLS failed ({type(e).__name__})")
            try:
                inst.close()
            except Exception:
                pass
        with self._state_lock:
            if self._close_gen != gen or not self.address:
                return False
        try:
            self.connect(addr, self.timeout_ms, _expected_gen=gen)
        except Exception as e:
            with self._state_lock:
                if self._close_gen != gen:
                    return False
            self.last_error = str(e)
            if isinstance(e, RuntimeError) and "not a Lake Shore Model 340" in str(e):
                self.address = ""          # wrong instrument: never retry it
            self._next_retry_at = now + wait
            self._push_event(
                f"LS340 recovery {self.recoveries} ({', '.join(steps) or 'no session'}) "
                f"could not reopen: {e}. Next try in {wait:.0f} s; rows keep LS340 = NaN.")
            return False
        self._next_retry_at = now + wait   # connect() cleared it; keep the rate limit
        steps.append("session reopened")
        self._push_event(
            f"LS340 recovery {self.recoveries}: {', '.join(steps)} ({self.idn}).")
        return True

    def read_ab(self, now: Optional[float] = None) -> Tuple[float, float, str, str]:
        """Read Sensor A & B plus RDGST? A/B.  Never raises."""
        now = time.monotonic() if now is None else float(now)
        if self._async_recovery:
            with self._recover_lock:
                if self._recovering:
                    self.dropout = True
                    return math.nan, math.nan, "recovering", "recovering"
        if not self.instrument:
            if not self.address:
                self.dropout = False
                return math.nan, math.nan, "disconnected", "disconnected"
            self.dropout = True
            if now < self._next_retry_at:
                return math.nan, math.nan, "no response", "no response"
            if self._async_recovery:
                self._start_async_recovery(now)
                return math.nan, math.nan, "recovering", "recovering"
            if not self.recover(now):
                return math.nan, math.nan, "no response", "no response"
        try:
            ta = float(self._paced(self.instrument.query, "KRDG? A").strip())
            tb = float(self._paced(self.instrument.query, "KRDG? B").strip())
            sa_code = int(float(self._paced(self.instrument.query, "RDGST? A").strip()))
            sb_code = int(float(self._paced(self.instrument.query, "RDGST? B").strip()))
            self.consecutive_errors = 0
            self.last_error = ""
            self.dropout = False
            self._backoff_s = self.BACKOFF_S
            return ta, tb, describe_ls340_status(sa_code), describe_ls340_status(sb_code)
        except Exception as e:
            self.consecutive_errors += 1
            self.last_error = str(e)
            self.dropout = True
            if self.consecutive_errors >= self.FAIL_LIMIT:
                if now >= self._next_retry_at:
                    if self._async_recovery:
                        self._start_async_recovery(now)
                    else:
                        self.recover(now)
                else:
                    self._drop_session()
            tag = "timeout" if "TMO" in str(e).upper() else f"err:{type(e).__name__}"
            return math.nan, math.nan, tag, tag

    def close(self) -> None:
        """Close the session and forget the address (no further retries)."""
        with self._state_lock:
            self._close_gen += 1
            self.address = ""
            self._drop_session()


# -----------------------------------------------------------------------------
# --- SAFE MULTI-INSTRUMENT SHUTDOWN & COOLING-RATE TRACKER                 ---
# -----------------------------------------------------------------------------

def safe_shutdown(
    ls350: Optional[LS350Control] = None,
    ls340: Optional[LS340Reader] = None,
    keithley: Any = None,
    turn_off_ls350: bool = True,
    turn_off_ls340: bool = False,
    close_sessions: bool = True,
) -> List[str]:
    """Unified fail-safe shutdown across LS350, LS340 and Keithley 6221.

    Every step executes in its own try block so a fault on one instrument
    can never skip turning off heaters or clearing the current source.
    """
    problems: List[str] = []
    if ls350 is not None and ls350.is_connected and turn_off_ls350:
        problems.extend(ls350.safe_off(outputs=(1, 2), verify=True))

    if ls340 is not None and ls340.is_connected and turn_off_ls340:
        try:
            ls340.ensure_heater_off()
        except Exception as e:
            problems.append(f"LS340 RANGE 0 failed: {e}")

    if keithley is not None:
        try:
            keithley.write("SOUR:SWE:ABOR")
        except Exception as e:
            problems.append(f"K6221 SOUR:SWE:ABOR failed: {e}")
        try:
            keithley.write("SOUR:CLE:IMM")
        except Exception as e:
            problems.append(f"K6221 SOUR:CLE:IMM failed: {e}")

    if close_sessions:
        if keithley is not None:
            try:
                keithley.close()
            except Exception as e:
                problems.append(f"K6221 close failed: {e}")
        if ls350 is not None:
            ls350.close()
        if ls340 is not None:
            ls340.close()

    return problems


def cap_timeout(inst: Any, timeout_ms: int) -> None:
    """Shorten a session timeout for the shutdown (never lengthens it)."""
    try:
        if inst.timeout is None or inst.timeout > timeout_ms:
            inst.timeout = timeout_ms
    except Exception:
        pass


def reads_off(reply: Any) -> bool:
    """True for a '0' / 'OFF' reply to an output or range query."""
    text = str(reply).strip().upper()
    try:
        return text == "OFF" or float(text) == 0.0
    except ValueError:
        return False


def reads_range_off(reply: Any) -> bool:
    """True only for the reply "0" to RANGE?: "+000.0" answers another question."""
    return str(reply).strip() == "0"


def gpib_board(address: Any) -> Optional[int]:
    """'GPIB0::12::INSTR' -> 0; None for anything that is not GPIB."""
    head = str(address or "").strip().upper().split("::", 1)[0]
    if head == "GPIB":
        return 0
    return int(head[4:]) if head.startswith("GPIB") and head[4:].isdigit() else None


@dataclass
class PrimaryOff:
    """How to turn a primary instrument OFF once more, and whether its
    shutdown failed. checks: (query, accept(reply)); OFF is confirmed only
    when all of them hold."""

    name: str
    address: str
    dead: bool                            # OFF write AND device clear both failed
    commands: Sequence[str] = ()
    checks: Sequence[Tuple[str, Callable[[str], bool]]] = ()
    termination: Optional[str] = None     # None: leave the PyVISA defaults


def off_on_fresh_session(rm: Any, item: PrimaryOff, sleep_fn: Callable[[float], None],
                         timeout_ms: int = 1500) -> List[str]:
    """One OFF try on a new session: device clear, commands, read-back.
    -> problems; empty only when every check confirmed OFF. Never raises."""
    try:
        inst = rm.open_resource(item.address)
    except Exception as e:
        return [f"{item.name} could not be reopened: {e}"]
    problems: List[str] = []
    try:
        if item.termination is not None:
            inst.read_termination = item.termination
            inst.write_termination = item.termination
        inst.timeout = timeout_ms
        lost = took = False
        try:
            inst.clear()
            sleep_fn(0.2)
        except Exception as e:
            problems.append(f"{item.name} device clear failed: {e}")
            cap_timeout(inst, DEAD_BUS_TIMEOUT_MS)
            lost = True
        for n, cmd in enumerate(item.commands, 1):
            try:
                inst.write(cmd)
                lost, took = False, True
                sleep_fn(0.1)
            except Exception as e:
                problems.append(f"{item.name} {cmd} failed: {e}")
                cap_timeout(inst, DEAD_BUS_TIMEOUT_MS)
                took = False
                if lost and n >= min(2, len(item.commands)):
                    return problems           # dead: no more timeouts
        for idx, (query, accept) in enumerate(item.checks):
            if idx:
                sleep_fn(LS_COMMAND_GAP_S)
            # A 6221 needs 2.4 s to answer this after a Delta abort (lab, 28 Dec
            # 2026). No longer than that: heaters may still wait for their turn.
            if took and "DELT:ARM?" in query:
                inst.timeout = max(timeout_ms, 3500)
            reply = str(inst.query(query))
            if not accept(reply):
                return problems + [f"{item.name} {query} reads '{reply.strip()}'"]
        return []
    except Exception as e:
        return problems + [f"{item.name} OFF read-back failed: {e}"]
    finally:
        try:
            inst.close()
        except Exception:
            pass


def last_resort_ifc(
    ls350: Optional[LS350Control],
    source: Optional[PrimaryOff],
    source_problems: Sequence[str],
    ls350_problems: Sequence[str],
    log_fn: Optional[Callable[[str], None]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Tuple[List[str], List[str], bool]:
    """One GPIB Interface Clear at the end of a failed shutdown, then one more
    OFF try on each instrument. Never raises.
    -> (source problems, LS350 problems, was it sent).

    IFC resets the bus interface of EVERY instrument on the board, so it is
    sent only when BOTH primary instruments of the run, the electrical one
    (source or LCR meter) and the LS350, took neither their OFF command nor a
    device clear and sit on the same GPIB board. Shutdown only, once at most.
    The LS340 and the Cryo-Con hang by themselves now and then; there is no
    way to pass one in here, so they can neither trigger nor add to it.
    """
    src, lak = list(source_problems), list(ls350_problems)
    say = log_fn if callable(log_fn) else print
    sleep = sleep_fn if callable(sleep_fn) else time.sleep
    if source is None or source.dead is not True or getattr(ls350, "bus_dead", None) is not True:
        return src, lak, False
    board = gpib_board(source.address)
    if board is None or board != gpib_board(ls350.address):
        return src, lak, False
    ls350.bus_dead = False                    # once per shutdown
    both = f"{source.name} and LS350"
    try:
        intfc = ls350.rm.open_resource(f"GPIB{board}::INTFC")
        try:
            intfc.send_ifc()
        finally:
            try:
                intfc.close()
            except Exception:
                pass
    except Exception as e:
        say(f"WARN: {both} do not answer on GPIB{board}, and the last-resort "
            f"interface clear (IFC) could not be sent: {e}")
        return src, lak, False
    say(f"LAST RESORT: {both} took neither the OFF command nor a device clear. "
        f"One GPIB interface clear (IFC) was sent on GPIB{board}; "
        "trying OFF once more on each.")
    sleep(0.3)
    heaters = PrimaryOff(
        "LS350", ls350.address, True,
        ("RANGE 1,0", "RANGE 2,0", "RAMP 1,0,0", "RAMP 2,0,0", "MOUT 1,0", "MOUT 2,0"),
        (("RANGE? 1", reads_range_off), ("RANGE? 2", reads_range_off)), "\n")
    results = []
    for item, before in ((source, src), (heaters, lak)):      # current / HV first
        after = off_on_fresh_session(ls350.rm, item, sleep)
        if after:
            say(f"CRITICAL: {item.name} OFF is still NOT confirmed after the interface "
                "clear. Check its front panel.")
        else:
            say(f"{item.name} OFF confirmed by read-back after the interface clear.")
        results.append(before + after if after else [])
    return results[0], results[1], True


class RateTracker:
    """Sliding-window dT/dt estimator in K/min (noise-tolerant for cooldowns)."""

    def __init__(self, window_s: float = 30.0):
        self.window_s = max(5.0, float(window_s))
        self._buf = deque()

    def clear(self) -> None:
        self._buf.clear()

    def update(self, elapsed_s: float, temp_k: float) -> float:
        if not math.isfinite(temp_k):
            return math.nan
        self._buf.append((float(elapsed_s), float(temp_k)))
        cutoff = elapsed_s - self.window_s
        while len(self._buf) > 2 and self._buf[0][0] < cutoff:
            self._buf.popleft()
        if len(self._buf) < 2:
            return 0.0
        dt = self._buf[-1][0] - self._buf[0][0]
        if dt <= 0.5:
            return 0.0
        return (self._buf[-1][1] - self._buf[0][1]) / dt * 60.0


# --- Three files per CCR run (Issue #53 L & M) --------------------------------
# 1. the main data file: the module's own columns plus CCR_MAIN_COLUMNS;
# 2. <data>_diagnostics.csv: every controller reading (CCRDiagnosticsFile);
# 3. <data>_metadata.json: run facts, written at Start, updated at the end
#    (CCRRunMetadata), so a crash still leaves one.
# LS340 mapping verified in the lab on 19 Dec 2026: A = cold head, B = sample stage.

CCR_SENSOR_MAPPING = {
    "LS350": "sample (control input; the module's main temperature)",
    "LS340 A": "cold head",
    "LS340 B": "sample stage",
}
CCR_MAPPING_TEXT = "LS340 A = cold head, LS340 B = sample stage, LS350 = sample"
CCR_MAIN_COLUMNS = ("T_ColdHead_LS340A (K)", "T_SampleStage_LS340B (K)", "LS340_Dropout")


def ccr_fmt(value: Any, spec: str = "{:.4f}") -> str:
    """Number -> text, non-finite or missing -> 'NaN'."""
    try:
        val = float(value)
    except (TypeError, ValueError):
        return "NaN"
    return spec.format(val) if math.isfinite(val) else "NaN"


def ccr_main_values(ta: float, tb: float, dropout: bool) -> List[str]:
    """The CCR_MAIN_COLUMNS cells: LS340 A, LS340 B (NaN when missing), 0/1 flag."""
    return [ccr_fmt(ta), ccr_fmt(tb), "1" if dropout else "0"]


def ls340_header_text(ls340: Any) -> str:
    if not getattr(ls340, "is_requested", False):
        return "LS340: not used (LS340 columns NaN)"
    if getattr(ls340, "is_connected", False):
        return f"LS340: {ls340.idn}"
    return "LS340: not answering at start (NaN, LS340_Dropout=1 until it answers)"


def ccr_header_line(program_file: str, version: str, data_path: str) -> str:
    """Main-file header line: CCR origin, sensor mapping, companion files."""
    return ascii_label(
        f"# CCR module: {os.path.basename(program_file)} v{version} | "
        f"Sensor mapping: {CCR_MAPPING_TEXT} | "
        f"Diagnostics: {os.path.basename(CCRDiagnosticsFile.path_for(data_path))} | "
        f"Metadata: {os.path.basename(CCRRunMetadata.path_for(data_path))}"
    )


def pica_version_from_tree(program_file: str) -> str:
    """__version__ read from pica/__init__.py of the tree this file sits in.

    Read as text, not imported: importing the pica package would add a
    dependency to a standalone script, and a stale installed pica can shadow
    the repo.  '' when the file is not inside a PICA source tree.
    """
    d = os.path.dirname(os.path.abspath(program_file))
    for _ in range(8):
        if os.path.basename(d).lower() == "pica":
            try:
                with open(os.path.join(d, "__init__.py"), encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("__version__") and "=" in line:
                            return line.split("=", 1)[1].strip().strip("'\"")
            except OSError:
                pass
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return ""


def ccr_rescue_file(path: str, data: bytes, skip: Optional[set] = None) -> str:
    """Save data as a new file <name>_RESCUED_<time><ext>: beside path or, if
    that folder cannot be written, in Documents, the home folder or the current
    folder. -> its full path; the last error is raised if no folder works.
    Folders that failed are added to skip and not tried again."""
    skip = set() if skip is None else skip
    stem, ext = os.path.splitext(os.path.basename(path))
    name = f"{stem}_RESCUED_{datetime.now():%Y%m%d_%H%M%S}"
    home = os.path.expanduser("~")
    error = OSError("no folder can be written")
    for folder in (os.path.dirname(path), os.path.join(home, "Documents"), home, os.curdir):
        if folder in skip:
            continue
        for more in ("", *(f"_{n}" for n in range(2, 100))):
            made = False
            try:
                target = os.path.abspath(os.path.join(folder, name + more + ext))
                with open(target, "xb") as fh:
                    made = True
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                return target
            except FileExistsError:              # two in the same second
                continue
            except OSError as e:
                error = e
                skip.add(folder)
                if made:
                    try:
                        os.remove(target)        # no half file
                    except OSError:
                        pass
                break
    raise error


class CCRRowWriter:
    """Rows on their way to a data file; none is lost (CCR-ROWS-1, 25 Dec 2026).

    write() only fills the memory, so a csv.writer can sit on top; save()
    writes and fsyncs.  A row leaves the memory only then.  If a file cannot be
    written (drive or network share gone, disk full, file locked by another
    program), a background thread opens it again by its path and tries until
    it works: the run, and switching the heaters and the source off, never
    wait for a dead drive again after the first error.  The rows arrive in
    order, whole and once.  save() and close() never raise; they return one
    console line or None.

    path is held open during the run, so Excel cannot lock it.  Without a path
    every write() names its file, which is then opened for each save().
    """

    RETRY_S = 5.0                 # between two tries of the background thread
    LAST_TRY_S = 5.0              # close(): longest wait for a drive that hangs

    def __init__(self, path: Optional[str] = None):
        self.path = path
        self.name = os.path.basename(path) if path else "a data file"
        self.headers: Dict[str, bytes] = {}   # path -> header, for an empty or RESCUED file
        self._rows: Dict[str, List[bytes]] = {}      # path -> waiting lines, in order
        self._handles: Dict[str, Any] = {}
        self._good: Dict[str, int] = {}   # path -> its length without a failed try
        self._lock = _ccr_threading.Lock()
        self._failing = False             # True: only the thread touches the files
        self._over = False                # close() has the rows: the thread stays out
        self._thread: Any = None
        self._ending = _ccr_threading.Event()
        self._warned = False
        if path:
            open(path, "wb").close()

    def write(self, text: Any, path: Optional[str] = None) -> None:
        data = text if isinstance(text, bytes) else text.encode("utf-8", "replace")
        with self._lock:
            self._rows.setdefault(path or self.path, []).append(data)

    def flush(self) -> None:
        """The header, once, at the start. Raises if it cannot be written."""
        self.headers[self.path] = b"".join(self._rows.pop(self.path, ()))
        self._rows[self.path] = [b""]
        self._save_file(self.path)

    def save(self) -> Optional[str]:
        """Call after every row. A line when the trouble starts and when it is over."""
        with self._lock:
            if self._failing:
                return None
        error = self._save_all()
        if error is None:
            if not self._warned:
                return None
            self._warned = False
            return f"{self.name} can be written again; no rows were lost"
        note = None if self._warned else (
            f"{self.name} cannot be written ({error}); the run goes on, its rows "
            "are kept in memory and written as soon as that works")
        self._warned = self._failing = True
        self._thread = _ccr_threading.Thread(target=self._keep_trying, daemon=True)
        try:
            self._thread.start()
        except RuntimeError:              # no more threads: the next save() tries
            self._thread, self._failing = None, False
        return note

    def close(self) -> Optional[str]:
        """End of the run, once the heaters and the source are off: a last try;
        rows that still cannot be written go to a RESCUED file."""
        notes = [self.save()]
        if self._failing:
            self._ending.set()
            self._thread.join(self.LAST_TRY_S)
        notes.append(self.save())
        with self._lock:
            self._over = True
            rows, self._rows = self._rows, {}
        if rows:
            notes.append(self._rescue(rows, self._thread is not None and self._thread.is_alive()))
        for fh in list(self._handles.values()):
            try:
                fh.close()
            except Exception:
                pass
        self._handles.clear()
        return "; ".join(n for n in notes if n) or None

    def _keep_trying(self) -> None:
        while True:
            last = self._ending.is_set()
            error = self._save_all()
            with self._lock:
                if self._over:
                    return
                if error is None and not self._rows:
                    self._failing = False
                    return
            if last:
                return
            if error is not None:
                self._ending.wait(self.RETRY_S)

    def _save_all(self) -> Optional[Exception]:
        """Every waiting row into its file. -> the first error, or None."""
        error = None
        for path in list(self._rows):
            try:
                self._save_file(path)
            except Exception as e:
                error = error or e
        return error

    def _save_file(self, path: str) -> None:
        """The waiting rows of one file: at its end, fsynced, forgotten; or an error."""
        with self._lock:
            lines = list(self._rows.get(path, ()))
        if not lines:
            return
        data = b"".join(lines)
        fh = self._handles.pop(path, None) or open(path, "a+b", buffering=0)
        start = None
        try:
            if self._over:                               # this open() took too long
                raise OSError("the run has ended")
            end = fh.seek(0, os.SEEK_END)
            start = min(self._good.get(path, end), end)
            if not start:                                # new or empty file
                data = self.headers.get(path, b"") + data
            if end > start:                              # left by a try that failed:
                fh.seek(start)                           # part of these rows, or zeros
                if data.startswith(fh.read().rstrip(b"\0")):
                    fh.truncate(start)
                else:
                    start = end                          # somebody else's: keep it
            self._good[path] = start
            view = memoryview(data)
            while view:
                done = fh.write(view)
                if not done:
                    raise OSError("nothing was written")
                view = view[done:]
            try:
                os.fsync(fh.fileno())
            except OSError as e:
                if e.errno in (errno.ENOSPC, errno.EDQUOT, errno.EIO):
                    raise
                # Some network and cloud drives have no fsync: the rows are written
                # all the same.  But Windows says EBADF whatever the reason, also when
                # the drive is gone, so see if the file is still there.
                open(path, "rb").close()
            with self._lock:
                if self._over:                           # these rows are rescued already
                    raise OSError("the run has ended")
                left = self._rows.pop(path)[len(lines):]
                if left:
                    self._rows[path] = left
                if path == self.path:
                    self._handles[path] = fh
        except Exception:
            try:
                if start is not None:
                    fh.truncate(start)                   # no half row
            except Exception:
                pass                                     # drive gone: the next try does it
            try:
                fh.close()
            except Exception:
                pass
            raise
        self._good.pop(path, None)
        if path != self.path:
            try:
                fh.close()
            except Exception:
                pass

    def _rescue(self, rows: Dict[str, List[bytes]], hangs: bool) -> Optional[str]:
        notes, skip = [], set()
        for path, lines in rows.items():
            n = sum(map(bool, lines))
            if not n:                                    # only a header was waiting
                continue
            if hangs:                                    # do not wait for that drive again
                skip.add(os.path.dirname(path))
            name = os.path.basename(path)
            try:
                target = ccr_rescue_file(path, self.headers.get(path, b"") + b"".join(lines), skip)
                notes.append(f"{name} still cannot be written: its last {n} rows are in {target}")
            except Exception as e:
                notes.append(f"CRITICAL: the last {n} rows of {path} could not be written anywhere ({e})")
        return "; ".join(notes) or None


class CCRDiagnosticsFile:
    """<data file>_diagnostics.csv: every controller reading, time-stamped.

    Replaces the old <data>_LS340.csv side log.  Opened for every run (the
    LS350 columns matter even without an LS340); rows share Timestamp and
    Elapsed_s with the main file.  write() takes a dict keyed by the second
    field of FIELDS; anything missing is NaN (numbers) or blank (text).
    A drive that is gone loses no row (CCRRowWriter); write() never raises.

    Optional module columns: extra_columns (names, or (name, number format)
    pairs) are appended after FIELDS; write(values, extra=...) takes their
    values as a dict keyed by column name or a sequence in column order.
    Missing extras are NaN (numbers) or blank (text). Without extras the
    header and rows are exactly the fixed FIELDS columns.
    """

    # (column, key, number format or None for text)
    FIELDS = (
        ("Timestamp", "stamp", None),
        ("Elapsed_s", "elapsed", "{:.2f}"),
        ("T_LS350_K", "t350", "{:.4f}"),
        ("RDGST_350", "st350", None),
        ("Setpoint_K", "sp", "{:.4f}"),
        ("Active_Output", "out", None),
        ("Heater1_pct", "h1", "{:.2f}"),
        ("Range1", "r1", None),
        ("Heater2_pct", "h2", "{:.2f}"),
        ("Range2", "r2", None),
        ("T_ColdHead_LS340A (K)", "ta", "{:.4f}"),
        ("T_SampleStage_LS340B (K)", "tb", "{:.4f}"),
        ("RDGST_340A", "sa", None),
        ("RDGST_340B", "sb", None),
        ("Measured", "meas", "{:.6e}"),
        ("Zone", "zone", None),
        ("Handover", "handover", None),
        ("LS340_Dropout", "dropout", None),
        ("Event", "event", None),
    )

    def __init__(self, extra_columns: Sequence[Any] = ()):
        self.fh = None
        self.writer = None
        self.path = None
        self._warned = False
        self._pending = deque(maxlen=500)
        self.extra_columns = tuple(
            (str(c), None) if isinstance(c, str) else (str(c[0]), c[1])
            for c in extra_columns
        )

    @staticmethod
    def path_for(data_path: str) -> str:
        stem, ext = os.path.splitext(data_path)
        return f"{stem}_diagnostics{ext or '.csv'}"

    @property
    def is_open(self) -> bool:
        return self.writer is not None

    def header(self, measured: str = "") -> List[str]:
        cols = [c for c, _k, _f in self.FIELDS]
        if measured:
            cols[cols.index("Measured")] = f"Measured {ascii_label(measured)}"
        return cols + [ascii_label(c) for c, _f in self.extra_columns]

    def open(self, data_path: str, header_lines: Sequence[str], measured: str = "") -> str:
        self.close()
        self.path = self.path_for(data_path)
        self.fh = CCRRowWriter(self.path)
        self.writer = csv.writer(self.fh)
        self._warned = False
        self._pending.clear()
        self.writer.writerow([ascii_label(
            f"# CCR diagnostics for {os.path.basename(data_path)}: every controller "
            "reading; rows share Timestamp and Elapsed_s with it"
        )])
        for line in header_lines:
            text = ascii_label(line)
            self.writer.writerow([text if text.startswith("#") else f"# {text}"])
        self.writer.writerow(self.header(measured))
        self.fh.flush()
        return self.path

    @staticmethod
    def handover_tag(event: Any) -> str:
        parts = [p.strip() for p in str(event or "").split(";")]
        return "; ".join(p for p in parts if p.startswith(("handover", "upshift")))

    def row(self, values: Dict[str, Any], extra: Any = None) -> List[str]:
        vals = dict(values)
        if "handover" not in vals:
            vals["handover"] = self.handover_tag(vals.get("event"))
        if "dropout" in vals and isinstance(vals["dropout"], bool):
            vals["dropout"] = 1 if vals["dropout"] else 0
        out = []
        for _col, key, spec in self.FIELDS:
            val = vals.get(key)
            if spec is not None:
                out.append(ccr_fmt(val, spec))
            else:
                out.append("" if val is None else ascii_label(val))
        if self.extra_columns:
            if isinstance(extra, dict):
                ex = [extra.get(c) for c, _f in self.extra_columns]
            else:
                ex = list(extra or ())
                ex += [None] * (len(self.extra_columns) - len(ex))
            for (_col, spec), val in zip(self.extra_columns, ex):
                if spec is not None:
                    out.append(ccr_fmt(val, spec))
                else:
                    out.append("" if val is None else ascii_label(val))
        return out

    def write(self, values: Dict[str, Any], extra: Any = None) -> Optional[str]:
        """Append one row (flushing any buffered rows first). Returns a warning on first error."""
        if self.writer is None:
            return None
        try:
            self._pending.append(self.row(values, extra))
        except Exception as e:
            return f"diagnostics row skipped: {e}"
        try:
            while self._pending:
                self.writer.writerow(self._pending[0])
                self._pending.popleft()
            self._warned = False
            return self.fh.save()
        except Exception as e:
            if self._warned:
                return None
            self._warned = True
            return f"diagnostics write failed (buffering rows): {e}"

    def close(self) -> Optional[str]:
        """-> where rows went that could not be written, or None."""
        note = self.fh.close() if self.fh is not None else None
        self.fh = None
        self.writer = None
        return note


def _jsonable(obj: Any) -> Any:
    """Plain JSON types only; NaN/inf -> None, anything else -> str."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    return str(obj)


class CCRRunMetadata:
    """<data file>_metadata.json, written at Start and updated at the end.

    Holds start/end time, program file + PROGRAM_VERSION, PICA version, every
    run parameter, the instrument *IDN? strings, the CCR sensor mapping and
    (passive modules) the passive mode.  Each write goes to a temp file that
    replaces the old one (fsync first), so a crash mid-write never leaves a
    half file.  No method raises; failures come back as a warning string.
    If the drive is gone at the end, the last state goes to a RESCUED file.
    """

    FORMAT = "PICA CCR run metadata 1"

    def __init__(self):
        self.path = None
        self.data: Dict[str, Any] = {}

    @staticmethod
    def path_for(data_path: str) -> str:
        return f"{os.path.splitext(data_path)[0]}_metadata.json"

    def start(self, data_path: str, program_file: str, program_version: str,
              parameters: Dict[str, Any], instruments: Dict[str, Any],
              passive_mode: Optional[str] = None) -> Optional[str]:
        self.path = self.path_for(data_path)
        pica_ver = pica_version_from_tree(program_file)
        self.data = {
            "format": self.FORMAT,
            "program_file": os.path.basename(program_file),
            "program_version": str(program_version),
            "pica_version": pica_ver or "unknown (module not inside a PICA source tree)",
            "start_time": datetime.now().isoformat(timespec="seconds"),
            "end_time": None,
            "end_status": "running (no end time: the run is going on or it crashed)",
            "files": {
                "data": os.path.basename(data_path),
                "diagnostics": os.path.basename(CCRDiagnosticsFile.path_for(data_path)),
                "metadata": os.path.basename(self.path),
            },
            "ccr_sensor_mapping": dict(CCR_SENSOR_MAPPING),
            "instruments_idn": _jsonable(instruments),
            "parameters": _jsonable(parameters),
        }
        if passive_mode is not None:
            self.data["passive_mode"] = str(passive_mode)
        return self._write()

    def update(self, **fields: Any) -> Optional[str]:
        if not self.path:
            return None
        for key, val in fields.items():
            self.data[key] = _jsonable(val)
        return self._write()

    def finish(self, status: str, **fields: Any) -> Optional[str]:
        if not self.path:
            return None
        self.data["end_time"] = datetime.now().isoformat(timespec="seconds")
        self.data["end_status"] = str(status)
        warn = self.update(**fields)
        if warn:
            try:
                text = json.dumps(self.data, indent=2, ensure_ascii=True, allow_nan=False)
                # not in the same folder: that drive may hang
                place = ccr_rescue_file(self.path, text.encode("ascii"), {os.path.dirname(self.path)})
                warn += f"; it is in {place}"
            except Exception:
                pass
        return warn

    def _write(self) -> Optional[str]:
        tmp = self.path + ".tmp"
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.data, f, indent=2, ensure_ascii=True, allow_nan=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            return None
        except Exception as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return f"metadata file not written: {e}"


# --- Zone table changed during a run ---

def zone_active_spec(zone: tuple) -> Tuple[int, Tuple[Tuple[int, float, float, float, Any, int], ...]]:
    """Active heater outputs and their (P, I, D, MOUT, range) for a zone row."""
    heater = int(zone[1])
    items = []
    for n in HEATER_OUTPUTS[heater]:
        cfg = zone[2] if n == 1 else zone[3]
        mout = MOUT_AUTO if cfg[3] == MOUT_AUTO else float(cfg[3])
        items.append((n, float(cfg[0]), float(cfg[1]), float(cfg[2]), mout, int(cfg[4])))
    return (heater, tuple(items))


def record_active_zone_spec(state: "HandoverState", zone: tuple) -> None:
    """Remember the settings of the zone currently active on the controller."""
    state._active_spec = zone_active_spec(zone)
    state._live_reload = False


def forget_active_zone_spec(state: "HandoverState") -> None:
    """The heater no longer has the settings of a zone row (a change has begun,
    or a fixed setting was sent): the next zone is always sent in full."""
    state._active_spec = ()


def begin_live_zone_reload(
    state: "HandoverState",
    old_zones: Sequence[tuple],
) -> None:
    """Mark a live zone-table reload without clearing an active auto-upshift.
    The override is only cleared if the active zone's own settings change."""
    idx = state.active_zone
    if idx is not None and 0 <= idx < len(old_zones):       # else: two reloads in a row, keep the first
        if getattr(state, "_active_spec", None) is None:
            state._active_spec = zone_active_spec(old_zones[idx])
        state._reload_from = (tuple(old_zones), idx)
    state._live_reload = True
    state.active_zone = None


def live_reload_zone_index(state: "HandoverState", zones: Sequence[tuple], temp: float,
                           setpoint: Optional[float] = None) -> int:
    """Row of a new live table that goes on with the heater in use, as if the
    table had always been this one: the bounds keep their hysteresis, and a
    finished Out 2 -> Out 1 handover is not undone. A row that the user moved
    to the other heater still changes the heater."""
    want = select_zone(zones, temp)
    old_zones, old_idx = getattr(state, "_reload_from", None) or ((), None)
    f = state.active_output
    if old_idx is None or f not in (1, 2):
        return want
    bound = old_zones[old_idx][0]
    same = next((i for i, z in enumerate(zones) if z[0] == bound), None)     # the row in use
    low = old_zones[old_idx - 1][0] if old_idx else None
    if low is not None and temp <= low:      # held a little below its lower bound: keep that bound
        same = next((i + 1 for i, z in enumerate(zones[:-1]) if z[0] == low), same)
    if f == 1 and HEATER_OUTPUTS[zones[want][1]] == (2,):
        old_want = old_zones[select_zone(old_zones, temp)]
        moved = HEATER_OUTPUTS[old_want[1]] != (2,)   # the user moved this temperature to Out 2
        if moved and (setpoint is None or setpoint < zones[want][0] + HANDOVER_HYSTERESIS_K):
            return want                     # else the next reading would go back to Out 1
        if not moved and same is not None and HEATER_OUTPUTS[zones[same][1]] == (1,):
            return same
        nxt = _find_next_out1_zone(zones, want + 1)
        return want if nxt is None or HEATER_OUTPUTS[zones[nxt][1]] != (1,) else nxt
    if same is not None:
        held = select_zone(zones, temp, cur_idx=same)
        if HEATER_OUTPUTS[zones[held][1]] == (f,):
            return held
    return want


def consume_live_reload_override(state: "HandoverState") -> None:
    """Called just before the settings of a zone are sent: clear
    forced_range_override if a live zone reload changed the settings."""
    forget_active_zone_spec(state)          # until all of the new settings are sent
    if getattr(state, "_live_reload", False):
        state.forced_range_override.clear()
        state._live_reload = False


def zone_settings_unchanged(
    state: "HandoverState",
    new_zone: tuple,
    old_zones: Optional[Sequence[tuple]] = None,
) -> bool:
    """True if switching to new_zone keeps the exact same active output(s),
    range, P, I, D and MOUT already running on the controller."""
    prev = getattr(state, "_active_spec", None)
    if prev is None and old_zones and state.active_zone is not None and 0 <= state.active_zone < len(old_zones):
        prev = zone_active_spec(old_zones[state.active_zone])
    if prev is None:
        return False
    if prev != zone_active_spec(new_zone):
        return False
    active_outs = HEATER_OUTPUTS[int(new_zone[1])]
    for n in (1, 2):
        r_now = int(state.active_range.get(n, 0) or 0)
        if n in active_outs:
            cfg = new_zone[2] if n == 1 else new_zone[3]
            want_r = int(cfg[4])
            if want_r > 0 and r_now <= 0:
                return False
            if want_r == 0 and r_now != 0:
                return False
        elif r_now != 0:
            return False
    return True


def format_zone_row_text(zone: tuple) -> str:
    ub, heater, o1, o2 = zone
    parts = []
    for n, o in ((1, o1), (2, o2)):
        if n in HEATER_OUTPUTS[heater]:
            m_str = o[3] if isinstance(o[3], str) else f"{o[3]:g}%"
            parts.append(f"O{n} P{o[0]:g}/I{o[1]:g}/D{o[2]:g} M={m_str} R{o[4]}")
    return f"<={ub:g}K: " + " + ".join(parts)


def format_zone_table_text(zones: Sequence[tuple]) -> str:
    return "; ".join(format_zone_row_text(z) for z in zones)


def _num_text_differs(old_s: str, new_s: str) -> bool:
    os_, ns_ = str(old_s).strip(), str(new_s).strip()
    if os_ == ns_:
        return False
    try:
        return float(os_) != float(ns_)
    except ValueError:
        return True


def preset_change_messages(
    old_cutoff: str,
    new_cutoff: str,
    cutoff_label: str = "Safety Cutoff",
    old_rate_cap: Optional[bool] = None,
    new_rate_cap: Optional[bool] = None,
    rate_cap_label: str = "Rate cap",
    old_rate_table: Optional[str] = None,
    new_rate_table: Optional[str] = None,
    rate_table_label: str = "Rate table",
) -> List[str]:
    """Log lines for each non-zone setting changed by selecting a preset."""
    msgs: List[str] = []
    if _num_text_differs(old_cutoff, new_cutoff):
        msgs.append(f"Preset changed {cutoff_label} from {old_cutoff.strip()} to {new_cutoff.strip()} K.")
    if old_rate_cap is not None and new_rate_cap is not None and bool(old_rate_cap) != bool(new_rate_cap):
        msgs.append(
            f"Preset changed {rate_cap_label} from {'ON' if old_rate_cap else 'OFF'} "
            f"to {'ON' if new_rate_cap else 'OFF'}."
        )
    if old_rate_table is not None and new_rate_table is not None:
        ot, nt = str(old_rate_table).strip(), str(new_rate_table).strip()
        if ot != nt:
            msgs.append(f"Preset changed {rate_table_label} from '{ot}' to '{nt}'.")
    return msgs


def validate_compact_zone_rows(
    raw_rows: Sequence[Dict[str, Any]],
    target_k: Optional[float] = None,
    min_range: int = 1,
    max_range: int = 5,
) -> Tuple[List[tuple], int]:
    """Validate and sort compact (H9) zone table rows; errors always name the row.
    Returns (sorted_zones, max_bound_row_number)."""
    if not raw_rows:
        raise ValueError("Zone table has no rows (at least one row is required).")
    parsed = []
    seen_bounds: Dict[float, int] = {}
    for row_num, raw in enumerate(raw_rows, start=1):
        ub_s = str(raw.get("ub", "")).strip()
        if not ub_s:
            raise ValueError(f"Row {row_num}: 'Up to K' is empty.")
        try:
            ub = float(ub_s)
        except ValueError:
            raise ValueError(f"Row {row_num}: 'Up to K' ('{ub_s}') is not a number.") from None
        if not math.isfinite(ub) or ub <= 0:
            raise ValueError(f"Row {row_num}: 'Up to K' must be a finite number above 0.")
        if ub in seen_bounds:
            raise ValueError(
                f"Row {seen_bounds[ub]} and Row {row_num}: duplicate 'Up to K' ({ub:g} K)."
            )
        seen_bounds[ub] = row_num

        htr_s = str(raw.get("htr", "")).strip()
        if htr_s == "Out 1":
            heater = 1
        elif htr_s == "Out 2":
            heater = 2
        else:
            raise ValueError(f"Row {row_num}: invalid heater '{htr_s}'.")

        nums = {}
        for key, label in (("p", "P"), ("i", "I"), ("d", "D")):
            s = str(raw.get(key, "")).strip()
            if not s:
                raise ValueError(f"Row {row_num}: '{label}' is empty.")
            try:
                v = float(s)
            except ValueError:
                raise ValueError(f"Row {row_num}: '{label}' ('{s}') is not a number.") from None
            nums[key] = v
        try:
            validate_pid(nums["p"], nums["i"], nums["d"])
        except ValueError as e:
            raise ValueError(f"Row {row_num}: {e}") from None

        mout_s = str(raw.get("mout", "")).strip()
        if not mout_s:
            raise ValueError(f"Row {row_num}: 'MOUT' is empty.")
        try:
            mout = validate_mout(mout_s)
        except ValueError as e:
            raise ValueError(f"Row {row_num}: {e}") from None

        rng_s = str(raw.get("range", "")).strip()
        if not rng_s:
            raise ValueError(f"Row {row_num}: 'Rng' is empty.")
        try:
            rng = int(rng_s)
        except ValueError:
            raise ValueError(f"Row {row_num}: invalid range '{rng_s}'.") from None
        if not (min_range <= rng <= max_range):
            raise ValueError(f"Row {row_num}: range must be {min_range} to {max_range}.")

        tup = (nums["p"], nums["i"], nums["d"], mout, rng)
        o1 = tup if heater == 1 else (PID_CCR1_LOW + (0.0, 4))
        o2 = tup if heater == 2 else (PID_CCR_OUT2_STAGE + (0.0, 5))
        parsed.append((ub, row_num, (ub, heater, o1, o2)))

    max_ub, max_row_num, _ = max(parsed, key=lambda item: item[0])
    if target_k is not None and math.isfinite(float(target_k)) and max_ub < float(target_k):
        raise ValueError(
            f"Row {max_row_num}: last 'Up to K' ({max_ub:g} K) is below target ({float(target_k):g} K)."
        )
    parsed.sort(key=lambda item: item[0])
    return [item[2] for item in parsed], max_row_num


# --- Heater currents and manual facts ---
# HEATER FACTS (Lake Shore Model 350 Temperature Controller User's Manual,
# Rev. 1.6, 25 July 2017, P/N 119-057):
# - Output 1: variable DC current source, 25 or 50 ohm setting; 25 ohm: max
#   1.732 A, 75 W; 50 ohm: max 1 A, 50 W; compliance >= 50 V (Table 1-5, p. 9;
#   Table 2-3, p. 35; section 3.6.1.1, p. 53).
# - Output 1 max current settings and HTRSET codes: 0 = User (0.1 to 1.732 A),
#   1 = 0.707 A (12.5 W into 25 ohm), 2 = 1 A (25 W), 3 = 1.414 A (50 W),
#   4 = 1.732 A (75 W) (section 4.5.1.1, p. 75; Table 4-14, p. 76; HTRSET,
#   section 6.6.1, p. 146). Note: the manual prints "1.141 A" (p. 146) and
#   "2 A" (pp. 36, 75, 146) for codes 3 and 4 in some places.
# - Output 2: variable DC current source, max 100 mA (0.1 A), compliance
#   >= 10 V, 1 W into 100 ohm, load 25 ohm to 2 kohm; into 25 ohm: 0.25 W
#   (Table 1-6, p. 9; Table 2-4, p. 35; section 3.6.1.2 & Table 3-3, p. 53).
#   Its max current cannot be set: resistance, max current and user
#   current in HTRSET are "(output 1 only)" (p. 146); the default line
#   "Output 2 -> Max Current -> 1.414 A" on p. 75 contradicts section 4.5.1.1
#   "(Output 1 Only)", Tables 1-6/2-4/3-3 and p. 146.
#   Section 4.5.1.1.1 (p. 75) says "50 V for both heater outputs" and
#   "25 ohm, 100 W"; Tables 1-5, 1-6, 2-3, 2-4 and p. 53 say 10 V for
#   Output 2 and 75 W for Output 1. This program uses the tables.
# - Output 1 heater load range: 10 to 100 ohm (Table 1-5, p. 9).
# - Ranges: five, one decade in power each, so current steps down by sqrt(10)
#   per range (sections 3.6.1.1 and 3.6.1.2, p. 53). Output 2 range currents:
#   R5 = 100 mA, R4 = 31.6 mA, R3 = 10 mA, R2 = 3.16 mA, R1 = 1 mA
#   (Table 3-3, p. 53).
# - Max power into load R is min(I^2 * R, V^2 / R) (section 2.11.1.3, p. 35).
# - Output % is percent of full-scale current or full-scale power, set by
#   Heater Out Display; Manual Output uses the same units (sec. 4.5.1.3, p. 77).
# - HTRST? codes: 0 = no error, 1 = open load, 2 = heater short (Output 1)
#   or heater compliance (Output 2) (section 6.6.1, p. 147).
# Not from the manual:
# - Lab unit, read on 28 and 29 Dec 2026: Output 1 at 25 ohm, 1 A, current
#   display (HTRSET? 1 -> 1,2,+0.100,1; HTRSET? 2 -> 1,0,+1.732,1).
# - 25 ohm for Output 2 (OUT2_DEFAULT_RESISTANCE) is this program's CCR
#   assumption; no hardware spec in this repository states Out 2's resistance.


def range_current(range_code: int, max_current_a: float) -> float:
    """Max current (A) on a heater range: I_max * 10^(-(5 - r)/2)."""
    code = int(range_code)
    if code <= 0 or float(max_current_a) <= 0.0:
        return 0.0
    return float(max_current_a) * (10.0 ** (-(5 - code) / 2.0))


def format_current(amps: float) -> str:
    """ASCII-safe current formatting ('1 A', '1.732 A', '316 mA', '31.6 mA')."""
    val = float(amps)
    if val <= 0.0:
        return "0 A"
    if val >= 1.0 - 1e-9:
        return f"{val:.4g} A"
    if val >= 1e-3 - 1e-12:
        return f"{val * 1e3:.3g} mA"
    return f"{val * 1e6:.3g} uA"


def format_range_current_power(
    range_code: int, max_current_a: float, full_power_w: float
) -> str:
    """One range entry: 'R5 = 1 A (25 W)'."""
    k = int(range_code)
    cur = format_current(range_current(k, max_current_a))
    pwr = format_power(range_power(k, full_power_w))
    return f"R{k} = {cur} ({pwr})"


def format_heater_ranges_line(
    label: str,
    max_current_a: Optional[float],
    full_power_w: Optional[float],
    ranges: Iterable[int] = (5, 4, 3, 2, 1),
) -> str:
    """Current and power list for one heater output (or 'not read yet')."""
    if max_current_a is None or full_power_w is None:
        return f"{label}: not read yet"
    parts = [format_range_current_power(k, max_current_a, full_power_w) for k in ranges]
    return f"{label}: " + ", ".join(parts)


def format_ls350_range_legend(
    out1_htr_cfg: Optional[Dict[str, Any]],
    ranges: Iterable[int] = (5, 4),
    multiline: bool = False,
    include_out2_note: bool = False,
) -> str:
    """LS350 range legend with current and power for Out 1 (read-back) and Out 2 (0.1 A fixed)."""
    if out1_htr_cfg:
        res = int(out1_htr_cfg["resistance"])
        code = int(out1_htr_cfg["max_current"])
        user = float(out1_htr_cfg.get("user_current", 0.0))
        a1: Optional[float] = out1_limit_current(code, user, res)
        w1: Optional[float] = out1_full_power(res, code, user)
    else:
        a1, w1 = None, None
    a2 = OUT2_MAX_CURRENT
    w2 = out2_full_power(OUT2_DEFAULT_RESISTANCE)
    s1 = format_heater_ranges_line("Out 1", a1, w1, ranges)
    s2 = format_heater_ranges_line("Out 2", a2, w2, ranges)
    sep = "\n" if multiline else " | "
    text = f"{s1}{sep}{s2}"
    if include_out2_note:
        text = f"{text}\n{OUT2_FIXED_LIMIT_TEXT}"
    return text


def format_ls350_range_tooltip(
    out1_htr_cfg: Optional[Dict[str, Any]], output: Optional[int] = None
) -> str:
    """Hover tooltip listing all five ranges (current and power) for LS350 outputs."""
    lines: List[str] = []
    if output in (None, 1):
        if out1_htr_cfg:
            res = int(out1_htr_cfg["resistance"])
            code = int(out1_htr_cfg["max_current"])
            user = float(out1_htr_cfg.get("user_current", 0.0))
            a1 = out1_limit_current(code, user, res)
            w1 = out1_full_power(res, code, user)
            lines.append("Out 1 ranges (LS350 read-back):")
            for k in (5, 4, 3, 2, 1):
                lines.append("  " + format_range_current_power(k, a1, w1))
        else:
            lines.append("Out 1: not read yet")
    if output in (None, 2):
        a2 = OUT2_MAX_CURRENT
        w2 = out2_full_power(OUT2_DEFAULT_RESISTANCE)
        lines.append("Out 2 ranges (0.1 A fixed):")
        for k in (5, 4, 3, 2, 1):
            lines.append("  " + format_range_current_power(k, a2, w2))
    return "\n".join(lines)


# --- Keep the heater power at a zone change ---

SMOOTH_ZONE_WAIT_S = 0.3
SMOOTH_ZONE_MAX_AGE_S = 10.0


def mout_bleed_target(state: "HandoverState", output: int) -> float:
    """End MOUT (%) of an active MOUT ramp on `output` (0.0 if none or default)."""
    entry = state.mout_bleed.get(int(output))
    if entry is None or len(entry) < 3:
        return 0.0
    return round(float(entry[2]), 2)


def mout_bleed_reached(state: "HandoverState", output: int, value: float) -> bool:
    """True once `value` has reached the end target of the MOUT ramp on `output`."""
    entry = state.mout_bleed.get(int(output))
    if entry is None:
        return True
    seed = float(entry[0])
    end = round(float(entry[2]), 2) if len(entry) >= 3 else 0.0
    val = float(value)
    return (val <= end + 1e-6) if seed >= end else (val >= end - 1e-6)


def _decimals(reply: Any) -> int:
    """Digits after the point. The LS350 answers HTR? with one ("+072.0") and MOUT?
    with two ("+010.00"), so a late reply to the other question is seen."""
    return len(str(reply or "").strip().partition(".")[2])


def read_mout_checked(ls350: Any, output: int) -> float:
    """Read MOUT? and verify one number in 0-100 %; clear + 1 retry on a bad reply.
    The LS340 has to give the same number twice."""
    is_340 = type(ls350).__name__ == "LS340HeaterControl"
    cmd = f"MOUT? {int(output)}"

    def _parse_mout(raw: str) -> float:
        val = ls350._parse_single_float(raw, cmd, min_val=0.0)
        if val > 100.0 or not (is_340 or _decimals(raw) == 2):
            raise ValueError(f"'{str(raw or '').strip()[:20]}' is not a reply to {cmd}")
        return val

    val = float(ls350._query_parsed(cmd, _parse_mout))
    if is_340:
        again = float(ls350._query_parsed(cmd, _parse_mout))
        if abs(again - val) > 0.05:
            raise ValueError(f"{cmd} gave {val:g}, then {again:g}")
    return val


def read_heater_output_checked(ls350: Any, output: int) -> float:
    """Read HTR? and verify one finite number in 0-100 %; clear + 1 retry on bad reply."""
    out = int(output)
    is_340 = type(ls350).__name__ == "LS340HeaterControl"
    cmd = "HTR?" if is_340 else f"HTR? {out}"
    if is_340 and out != 1:
        return 0.0

    def _parse_htr(raw: str) -> float:
        val = ls350._parse_single_float(raw, cmd, min_val=0.0)
        if val > 100.0 or not (is_340 or _decimals(raw) == 1):       # LS350: "+072.0"
            raise ValueError(f"out-of-range reply to {cmd}: '{str(raw or '').strip()}'")
        return val

    if hasattr(ls350, "_query_parsed"):
        return float(ls350._query_parsed(cmd, _parse_htr))
    val = float(ls350.get_heater_output(out))
    if not math.isfinite(val) or not (0.0 <= val <= 100.0):
        raise ValueError(f"out-of-range reply to {cmd}: {val!r}")
    return val


def apply_zone_output_smooth(
    ls350: Any,
    state: "HandoverState",
    action: Dict[str, Any],
    output: int,
    p_new: float,
    i_new: float,
    d_new: float,
    m_zone: float,
    r_new: int,
    mout_is_auto: bool,
    log_fn: Callable[[str], None],
) -> Tuple[float, float]:
    """Smooth same-output, same-range zone change.

    Reads u0 = HTR? n, sends new PID (leaving MOUT unchanged), waits 0.3 s,
    reads u1 = HTR? n, shifts MOUT by (u0 - u1) clamped to 0-100, and returns
    (m_sent, target_mout) for linear ramp over MOUT_BLEED_S.

    Retry safety:
      - Keeps the first u0 and its monotonic timestamp for the whole zone change
        so a retry after a PID write error never re-reads u0 with the new P.
      - After a lost MOUT write, never reuses the old shift: reads u1 fresh and
        recomputes the shift; if u0 is older than 10 s, falls back to the zone's
        own MOUT and logs 'heater power could not be carried over'.
      - On any failed HTR? reading, keeps/sends new PID and zone's own MOUT.
    """
    out = int(output)
    target_mout = 0.0 if mout_is_auto else float(m_zone)
    fallback_set = action.setdefault("smooth_fallback", set())
    u0_map = action.setdefault("smooth_u0", {})
    pid_sent = action.setdefault("smooth_pid_sent", set())

    if out in fallback_set:
        ls350.send_output_settings(out, p_new, i_new, d_new, m_zone, r_new)
        return float(m_zone), target_mout

    if out not in u0_map:
        try:
            u0 = read_heater_output_checked(ls350, out)
        except Exception as exc:
            fallback_set.add(out)
            log_fn(
                f"WARN: smooth zone change HTR? {out} failed before PID change ({exc}); "
                f"sending new PID and zone MOUT ({m_zone:g} %)."
            )
            ls350.send_output_settings(out, p_new, i_new, d_new, m_zone, r_new)
            return float(m_zone), target_mout
        u0_map[out] = (u0, time.monotonic())
    else:
        u0, t_u0 = u0_map[out]
        if (time.monotonic() - t_u0) > SMOOTH_ZONE_MAX_AGE_S:
            fallback_set.add(out)
            log_fn(
                f"WARN: heater power could not be carried over "
                f"(HTR? {out} is older than {SMOOTH_ZONE_MAX_AGE_S:g} s); "
                f"using zone MOUT ({m_zone:g} %)."
            )
            if out in pid_sent:
                ls350.set_mout(out, m_zone)
            else:
                ls350.send_output_settings(out, p_new, i_new, d_new, m_zone, r_new)
            return float(m_zone), target_mout

    if out not in pid_sent:
        ls350.set_pid(out, p_new, i_new, d_new)
        pid_sent.add(out)
        sleep_fn = getattr(ls350, "_sleep", time.sleep)
        sleep_fn(SMOOTH_ZONE_WAIT_S)

    try:
        u1 = read_heater_output_checked(ls350, out)
        # Asked, not remembered: a MOUT that arrived but reported an error is
        # already part of u1. The remembered value would shift it a second time.
        present_mout = read_mout_checked(ls350, out)
    except Exception as exc:
        fallback_set.add(out)
        log_fn(
            f"WARN: smooth zone change HTR? {out} or MOUT? {out} failed after PID change ({exc}); "
            f"keeping new PID and sending zone MOUT ({m_zone:g} %)."
        )
        ls350.set_mout(out, m_zone)
        return float(m_zone), target_mout

    m_raw = present_mout + (u0 - u1)
    limited = m_raw < 0.0 or m_raw > 100.0
    m_send = round(max(0.0, min(100.0, m_raw)), 2)
    ls350.set_mout(out, m_send)
    if u0 >= 99.5 or u1 >= 99.5 or limited:
        log_fn(
            f"WARN: heater power could not be carried over fully "
            f"(before {u0:.1f} %, after {u1:.1f} %)."
        )
    return m_send, target_mout


# --- Match P and MOUT of Out 1 to its current limit ---

def out1_limit_scale_factor(htr_cfg: Optional[Dict[str, Any]]) -> Optional[float]:
    """Scale factor for Out 1 P and MOUT relative to the 1 A zone table.

    Current display (display == 1): 1 / L.
    Power display   (display == 2): 1 / L^2.
    Returns None if htr_cfg is missing, not known, or yields L <= 0.
    """
    if not htr_cfg or not isinstance(htr_cfg, dict):
        return None
    if htr_cfg.get("known") is False:
        return None
    try:
        res = int(htr_cfg["resistance"])
        code = int(htr_cfg["max_current"])
        user = float(htr_cfg.get("user_current", 0.0))
        disp = int(htr_cfg.get("display", 1))
        amps = out1_limit_current(code, user, res)
    except Exception:
        return None
    if not math.isfinite(amps) or amps <= 0.0:
        return None
    return (1.0 / (amps * amps)) if disp == 2 else (1.0 / amps)


def scale_out1_pid_mout(
    output: int,
    p: float,
    mout: float,
    htr_cfg: Optional[Dict[str, Any]],
    enabled: bool = True,
    scale_mout: bool = True,
    log_fn: Optional[Callable[[str], None]] = None,
) -> Tuple[float, float]:
    """Scale Out 1 P (and optionally MOUT) for the read-back LS350 current limit.

    Out 2 is never scaled; I and D are unchanged. Current display: x 1/L;
    power display: x 1/L^2. P is rounded to 0.1 and clamped to [0.1, 1000.0];
    MOUT is rounded to 0.01 and clamped to [0.0, 100.0].
    """
    p_val, m_val = float(p), float(mout)
    if not enabled or int(output) != 1:
        return p_val, m_val
    factor = out1_limit_scale_factor(htr_cfg)
    if factor is None:
        if log_fn is not None:
            log_fn("WARN: Out 1 current limit could not be read from LS350; P and MOUT not scaled.")
        return p_val, m_val
    if abs(factor - 1.0) <= 1e-9:
        return p_val, m_val
    p_out = max(0.1, min(1000.0, round(p_val * factor, 1)))
    m_out = (
        max(0.0, min(100.0, round(m_val * factor, 2)))
        if scale_mout else m_val
    )
    return p_out, m_out


def unscale_out1_pid_mout(
    p: float,
    mout: float,
    htr_cfg: Optional[Dict[str, Any]],
) -> Tuple[float, float]:
    """Convert live LS350 Out 1 P and MOUT back to 1 A table values
    (x L for current display, x L^2 for power display), rounded to 0.1 and 0.01."""
    p_val, m_val = float(p), float(mout)
    factor = out1_limit_scale_factor(htr_cfg)
    if factor is None or abs(factor - 1.0) <= 1e-9:
        return p_val, m_val
    inv = 1.0 / factor
    p_out = max(0.1, min(1000.0, round(p_val * inv, 1)))
    m_out = max(0.0, min(100.0, round(m_val * inv, 2)))
    return p_out, m_out


def format_out1_scale_note(htr_cfg: Optional[Dict[str, Any]]) -> str:
    """Start log note describing active Out 1 current-limit scaling."""
    factor = out1_limit_scale_factor(htr_cfg)
    if factor is None:
        return "WARN: Out 1 current limit could not be read from LS350; P and MOUT not scaled."
    amps = out1_limit_current(
        int(htr_cfg["max_current"]),
        float(htr_cfg.get("user_current", 0.0)),
        int(htr_cfg["resistance"]),
    )
    disp = int(htr_cfg.get("display", 1))
    mode = "power (1/L^2)" if disp == 2 else "current (1/L)"
    return f"Matching Out 1 P and MOUT to {amps:g} A ({mode}, factor x{factor:.4g})."


def out1_scale_start_notes(htr_cfg: Optional[Dict[str, Any]]) -> List[str]:
    """Start log lines when 'Match P and MOUT to the current limit' is ON."""
    return [
        format_out1_scale_note(htr_cfg),
        "Match P and MOUT: the table is taken as made for 1 A. "
        "Leave the box off for a table made at another limit.",
    ]


# --- Power needed for a ramp, and ramp rate that depends on the temperature ---
# Power (W) needed on Out 1 for a 1 K/min ramp with the compressor on:
# cautious estimate from lab data of 18, 21 and 29 Dec 2026.
CCR_POWER_FOR_1K_MIN_W = (
    (50.0, 23.0),
    (70.0, 29.0),
    (100.0, 37.0),
    (150.0, 48.0),
    (200.0, 53.0),
    (300.0, 59.0),
)
CCR_POWER_WARN_MIN_TARGET_K = CCR_POWER_FOR_1K_MIN_W[0][0]
RATE_HYSTERESIS_K = 0.5


def ccr_estimated_power_need_w(temp_k: float) -> float:
    """Estimated Out 1 power (W) for 1 K/min with compressor on (linear between
    table points; 300 K value above 300 K; 0.0 below 50 K)."""
    t = float(temp_k)
    if not math.isfinite(t) or t < CCR_POWER_FOR_1K_MIN_W[0][0]:
        return 0.0
    if t >= CCR_POWER_FOR_1K_MIN_W[-1][0]:
        return CCR_POWER_FOR_1K_MIN_W[-1][1]
    for (t0, w0), (t1, w1) in zip(CCR_POWER_FOR_1K_MIN_W, CCR_POWER_FOR_1K_MIN_W[1:]):
        if t <= t1:
            return w0 + (w1 - w0) * (t - t0) / (t1 - t0)
    return CCR_POWER_FOR_1K_MIN_W[-1][1]


def ccr_estimated_stall_temp_k(full_power_w: float) -> int:
    """Temperature (K, rounded to 10 K) where CCR_POWER_FOR_1K_MIN_W crosses full_power_w."""
    w = float(full_power_w)
    if not math.isfinite(w) or w <= CCR_POWER_FOR_1K_MIN_W[0][1]:
        return int(CCR_POWER_FOR_1K_MIN_W[0][0])
    if w >= CCR_POWER_FOR_1K_MIN_W[-1][1]:
        return int(CCR_POWER_FOR_1K_MIN_W[-1][0])
    for (t0, w0), (t1, w1) in zip(CCR_POWER_FOR_1K_MIN_W, CCR_POWER_FOR_1K_MIN_W[1:]):
        if w <= w1:
            t_cross = t0 + (t1 - t0) * (w - w0) / (w1 - w0)
            return int(math.floor(t_cross / 10.0 + 0.5)) * 10
    return int(CCR_POWER_FOR_1K_MIN_W[-1][0])


def out1_low_power_warning(full_power_w: float, target_k: float) -> Optional[str]:
    """Start-time low-power text warning for Out 1. Never raises or writes."""
    try:
        w = float(full_power_w)
        tgt = float(target_k)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(w) and math.isfinite(tgt)) or w < 0.0:
        return None
    if tgt < CCR_POWER_WARN_MIN_TARGET_K:
        return None
    need = ccr_estimated_power_need_w(tgt)
    if w >= need:
        return None
    w_txt = format_power(w)
    if w < CCR_POWER_FOR_1K_MIN_W[0][1]:
        return (
            f"Out 1 gives at most {w_txt}. With the compressor on, "
            f"this ramp may stop below {int(CCR_POWER_WARN_MIN_TARGET_K)} K (estimate)."
        )
    stall_k = ccr_estimated_stall_temp_k(w)
    return (
        f"Out 1 gives at most {w_txt}. With the compressor on, "
        f"this ramp may stop near {stall_k} K (estimate)."
    )


def select_rate_band(
    temp_k: float,
    caps: Sequence[Tuple[float, float]],
    cur_idx: Optional[int] = None,
    hyst_k: float = RATE_HYSTERESIS_K,
) -> int:
    """Rate-table band index for temp_k with hyst_k hysteresis at each bound."""
    t = float(temp_k)
    if not math.isfinite(t):
        if cur_idx is not None and 0 <= cur_idx <= len(caps):
            return cur_idx
        raise ValueError(f"non-finite temperature: {temp_k!r}")
    if cur_idx is None or not (0 <= cur_idx <= len(caps)):
        for idx, (bound, _cap) in enumerate(caps):
            if t < bound:
                return idx
        return len(caps)
    idx = cur_idx
    while idx < len(caps) and t >= caps[idx][0] + hyst_k:
        idx += 1
    while idx > 0 and t <= caps[idx - 1][0] - hyst_k:
        idx -= 1
    return idx


def dynamic_rate_for(
    asked_rate: float,
    temp_k: float,
    caps: Sequence[Tuple[float, float]],
    default: float,
    cur_idx: Optional[int] = None,
    hyst_k: float = RATE_HYSTERESIS_K,
) -> Tuple[float, int]:
    """(new_rate, band_idx) = (min(asked_rate, table_rate), band_idx) with hysteresis."""
    idx = select_rate_band(temp_k, caps, cur_idx=cur_idx, hyst_k=hyst_k)
    table_rate = caps[idx][1] if idx < len(caps) else default
    return min(float(asked_rate), float(table_rate)), idx


# --- Records of the run: heater_settings, heater_changes, active PID ---

CCR_DIAG_ACTIVE_PID_COLUMNS = (
    ("Active_P", "{:.6g}"),
    ("Active_I", "{:.6g}"),
    ("Active_D", "{:.6g}"),
    ("Active_MOUT_pct", "{:.2f}"),
)
HEATER_CHANGES_LIMIT = 500
HEATER_DISPLAY_NAMES = {1: "current", 2: "power"}


def _display_name(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, str):
        low = val.strip().lower()
        return low if low in ("current", "power") else None
    try:
        return HEATER_DISPLAY_NAMES.get(int(val))
    except (TypeError, ValueError):
        return None


def format_zone_rows(zones: Sequence[Any]) -> List[Dict[str, Any]]:
    """Zone tuples -> list of JSON-friendly dicts with up_to_K, heater, out1, out2."""
    rows: List[Dict[str, Any]] = []
    for z in zones or ():
        ub, heater, o1, o2 = z
        rows.append({
            "up_to_K": float(ub),
            "heater": int(heater),
            "out1": {
                "P": float(o1[0]), "I": float(o1[1]), "D": float(o1[2]),
                "MOUT": o1[3] if isinstance(o1[3], str) else float(o1[3]),
                "range": int(o1[4]),
            },
            "out2": {
                "P": float(o2[0]), "I": float(o2[1]), "D": float(o2[2]),
                "MOUT": o2[3] if isinstance(o2[3], str) else float(o2[3]),
                "range": int(o2[4]),
            },
        })
    return rows


def build_heater_settings(
    *,
    preset: Any = None,
    zones: Sequence[Any] = (),
    mode: str = "zones",
    htr_cfg: Optional[Dict[str, Any]] = None,
    out1_limit_changed: bool = False,
    rate_asked: Optional[float] = None,
    rate_applied: Optional[float] = None,
    rate_cap_on: bool = False,
    rate_table: Optional[str] = None,
    lag_guard: bool = False,
    start_record: Optional[Dict[str, Any]] = None,
    out2_display: Any = None,
    fixed_settings: Optional[Dict[Any, Any]] = None,
    match_pid_to_limit: bool = False,
    keep_power_at_zone_change: bool = False,
    rate_by_temperature: bool = False,
) -> Dict[str, Any]:
    """Build the metadata heater_settings block (plain JSON types)."""
    limit_a = full_w = ohm = out1_disp = None
    if isinstance(htr_cfg, dict):
        out1_disp = _display_name(htr_cfg.get("display"))
        if "resistance" in htr_cfg and "max_current" in htr_cfg:
            try:
                res = int(htr_cfg["resistance"])
                mc = int(htr_cfg["max_current"])
                uc = float(htr_cfg.get("user_current", 0.0))
                ohm = OUT1_RESISTANCE.get(res)
                limit_a = out1_limit_current(mc, uc, res)
                full_w = out1_full_power(res, mc, uc)
            except Exception:
                pass
        else:
            limit_a = htr_cfg.get("amps")
            full_w = htr_cfg.get("full_w")
            ohm = htr_cfg.get("ohm")
    rec = start_record if isinstance(start_record, dict) else {}
    tl_src = rec.get("tlimit") if isinstance(rec.get("tlimit"), dict) else {}
    tl_read_src = tl_src.get("read") if isinstance(tl_src.get("read"), dict) else {}
    tlimit = {
        "read": {ch: tl_read_src.get(ch) for ch in ("A", "B", "C", "D")},
        "written": dict(tl_src["written"]) if isinstance(tl_src.get("written"), dict) else None,
    }
    out: Dict[str, Any] = {
        "preset": str(preset) if preset is not None else None,
        "zones": format_zone_rows(zones),
        "mode": str(mode),
        "out1_limit_A": float(limit_a) if limit_a is not None else None,
        "out1_full_W": float(full_w) if full_w is not None else None,
        "out1_resistance_ohm": float(ohm) if ohm is not None else None,
        "out1_display": out1_disp,
        "out1_limit_changed_by_program": bool(out1_limit_changed),
        "rate_asked": float(rate_asked) if rate_asked is not None else None,
        "rate_applied": float(rate_applied) if rate_applied is not None else None,
        "rate_cap_on": bool(rate_cap_on),
        "rate_table": str(rate_table) if rate_table is not None else None,
        "lag_guard": bool(lag_guard),
        "match_pid_to_limit": bool(match_pid_to_limit),
        "keep_power_at_zone_change": bool(keep_power_at_zone_change),
        "rate_by_temperature": bool(rate_by_temperature),
        "tlimit": tlimit,
        "curve_upper_limit_K": rec.get("curve_upper_limit_K"),
        "out2_display": _display_name(out2_display),
        "out3_mode": rec.get("out3_mode"),
        "out4_mode": rec.get("out4_mode"),
    }
    if fixed_settings is not None:
        out["fixed"] = {
            f"out{int(n)}": {
                "P": float(v[0]), "I": float(v[1]), "D": float(v[2]),
                "MOUT": float(v[3]), "range": int(v[4]),
            }
            for n, v in sorted(fixed_settings.items())
        }
    return out


def record_heater_change(
    meta: Optional[CCRRunMetadata],
    elapsed_s: float,
    what: str,
    **values: Any,
) -> Optional[str]:
    """Append one entry to meta.data['heater_changes'] (capped at 500) and
    write via meta.update(). Never raises; after a failed write, logs one
    warning, keeps all entries in memory, skips further mid-run writes, and
    finish() tries again with everything."""
    if meta is None or not meta.path:
        return None
    changes = meta.data.setdefault("heater_changes", [])
    if len(changes) < HEATER_CHANGES_LIMIT:
        el = float(elapsed_s)
        entry: Dict[str, Any] = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "elapsed_s": round(el, 2) if math.isfinite(el) else None,
            "what": str(what),
        }
        for k, v in values.items():
            entry[str(k)] = _jsonable(v)
        changes.append(entry)
    else:
        meta.data["heater_changes_not_listed"] = int(meta.data.get("heater_changes_not_listed", 0)) + 1
    if getattr(meta, "_midrun_write_failed", False):
        return None
    t0 = time.monotonic()
    try:
        warn = meta.update()
    except Exception as e:
        warn = f"metadata file not written: {e}"
    took = time.monotonic() - t0
    if not warn and took > 1.0:
        warn = f"metadata file took {took:.1f} s to write; later heater changes are written at the end of the run"
    if warn:
        meta._midrun_write_failed = True
    return warn


def active_pid_diag_values(
    ls350: Any,
    hstate: Any,
    rng: Optional[Dict[int, int]] = None,
) -> Dict[str, float]:
    """Last PID and MOUT sent to the active output (NaN when no heater is on)."""
    nan = math.nan
    ar = getattr(hstate, "active_range", None) or {}
    lr = getattr(ls350, "last_range", None) or {}

    def _is_on(n: int) -> bool:
        if n in lr:
            return int(lr[n] or 0) > 0
        if rng is not None and n in rng:
            return int(rng[n] or 0) > 0
        return int(ar.get(n, 0) or 0) > 0

    out = getattr(hstate, "active_output", None) if hstate is not None else None
    if out in (1, 2):
        if not _is_on(out):
            out = None
    else:
        if _is_on(1):
            out = 1
        elif _is_on(2):
            out = 2
        else:
            out = None
    if out is None:
        return {"Active_P": nan, "Active_I": nan, "Active_D": nan, "Active_MOUT_pct": nan}
    pid = getattr(ls350, "last_pid", {}).get(out)
    mout = getattr(ls350, "last_mout", {}).get(out)
    return {
        "Active_P": float(pid[0]) if pid is not None else nan,
        "Active_I": float(pid[1]) if pid is not None else nan,
        "Active_D": float(pid[2]) if pid is not None else nan,
        "Active_MOUT_pct": float(mout) if mout is not None else nan,
    }


# END OF CCR COMMON BLOCK


# --- LS340-only heating (v2.4) ------------------------------------------------
# With one controller the LS340 heats on Loop 1. LS340HeaterControl has the same
# methods as LS350Control, so the ramp, zone and stop code below runs unchanged:
# output 1 = Loop 1; output 2 does not exist and always reads as off. Loop 2 is
# not offered: it is an analog voltage output that needs a heater of 100 ohm or
# more, and the CCR heaters are 25 ohm.

CTRL_BOTH = "LS350 + LS340 (LS350 heats, LS340 A/B logged)"
CTRL_350 = "LS350 only"
CTRL_340 = "LS340 only (LS340 heats, A/B logged)"
CTRL_MODES = (CTRL_BOTH, CTRL_350, CTRL_340)

# selector text -> 0 (as ticked in the zones / fixed setting) or the one output used
HEATERS_350 = {
    "Both heaters (Out 1 + Out 2, as set in section 3)": 0,
    "Out 1 only (main heater, up to 75 W)": 1,
    "Out 2 only (sample heater, 0.25 W)": 2,
}
HEATERS_340 = {"Loop 1 (the LS340 heater output)": 1}
LS340_PRESET = "CCR 1, Out 1 only (v9.1 default, 1 W cold head)"
FIXED_PID_PRESET_350 = "CCR compressor on (P=30, I=10, D=0) - Out1 R5"
FIXED_PID_PRESET_340 = "CCR 1, 8-350 K (P=2, I=2, D=0) - Out1 R5"
FIXED_MOUT_DEFAULT_350 = 10.0
FIXED_MOUT_DEFAULT_340 = 0.0
_NON_EDIT_KEYSYMS = frozenset({
    'Tab', 'ISO_Left_Tab', 'Shift_L', 'Shift_R', 'Control_L', 'Control_R',
    'Alt_L', 'Alt_R', 'Caps_Lock', 'Left', 'Right', 'Up', 'Down', 'Home', 'End',
    'Return', 'KP_Enter', 'Escape', 'Prior', 'Next', 'Insert', 'Pause', 'Print',
    'Num_Lock', 'Scroll_Lock', 'Win_L', 'Win_R', 'App', 'Menu',
    *(f'F{i}' for i in range(1, 25)),
})


def _key_changes_text(event):
    """False for keys that only move or select, and for Ctrl+A and Ctrl+C."""
    key, state = getattr(event, 'keysym', ''), getattr(event, 'state', 0)
    ctrl = isinstance(state, int) and state & 0x4
    return key not in _NON_EDIT_KEYSYMS and not (ctrl and key in ('a', 'A', 'c', 'C'))


# LS340 HEATER FACTS (Lake Shore Model 340 Temperature Controller User's Manual,
# Rev. 3.3, 14 May 2009, P/N 119-011):
# - Loop 1: variable DC current source, max 2 A, compliance 50 V, max 100 W into
#   25 ohm (10 to 100 ohm recommended); power is min(I^2 * R, V^2 / R) (Table 1-5,
#   p. 1-8; section 2.4.1, pp. 2-6 to 2-7; section 3.5.1, p. 3-8).
# - Loop 1 max current choices: 0.25 A, 0.5 A, 1 A, 2 A, or User (0.1 to 2.0 A,
#   firmware 01.03.08 and later) (section 6.12.1, p. 6-9).
# - Loop 1 ranges: 5 ranges, spaced in approximate decades in power (current
#   steps by sqrt(10) per range); e.g. at 1 A, 25 ohm: R5 = 1 A (25 W),
#   R4 = 316 mA (2.5 W), R3 = 100 mA (250 mW), R2 = 31.6 mA (25 mW),
#   R1 = 10 mA (2.5 mW) (Table 1-6, p. 1-9; sec. 6.12.1 & Table 6-2, p. 6-9;
#   Table 6-3, p. 6-10).
# - Commands (section 9.4): CLIMIT / CLIMIT? (p. 9-28): <max current> 1 = 0.25 A,
#   2 = 0.5 A, 3 = 1.0 A, 4 = 2.0 A, 5 = User, <max range> 0-5; CLIMI / CLIMI?
#   (p. 9-28): User max current 0.1 to 2.0 A; CDISP / CDISP? (p. 9-27):
#   <resistance> 1-1000 ohm, <current/power> 1 = current, 2 = power.
# - Loop 2: analog DC voltage source (+/-10 V, 100 mA, max 1 W at 100 ohm, load 100 ohm or more,
#   1 range; Table 1-5, p. 1-8; section 6.12.2, p. 6-10).
LS340_MAX_CURRENT_A = {1: 0.25, 2: 0.5, 3: 1.0, 4: 2.0}      # CLIMIT codes; 5 = CLIMI
LS340_COMPLIANCE_V = 50.0


def ls340_range_texts(amps, ohm):
    """Current and power of the five Loop 1 ranges; the 50 V limit can lower the current."""
    r = float(ohm) if float(ohm) > 0 else 25.0
    out = []
    for k in (5, 4, 3, 2, 1):
        i = min(range_current(k, amps), LS340_COMPLIANCE_V / r)
        out.append(f"R{k} = {format_current(i)} ({format_power(i * i * r)})")
    return out


class HeaterTripped(RuntimeError):
    """The controller switched this output off itself: do not send its range again."""

    def __init__(self, output: int, text: str):
        super().__init__(text)
        self.output = output


class TripSafeLS350(LS350Control):
    """HEATER-TRIP-1: LS350Control that never switches a tripped output on again.

    on_range[n] is the last range the output was seen on, until PICA switches it
    off. RANGE? 0 with on_range > 0 means that it went off by itself.
    """

    def __init__(self, *args, **kwargs):
        self.on_range = {1: 0, 2: 0}
        super().__init__(*args, **kwargs)

    def _seen_range(self, output: int, code: int) -> int:
        if code > 0:
            self.on_range[output] = code
        return code

    def get_heater_range(self, output: int) -> int:
        return self._seen_range(output, super().get_heater_range(output))

    def went_off(self, output: int) -> bool:
        """The output was on and now reads 0, twice, without a command from PICA."""
        if not self.on_range[output] or self.get_heater_range(output):
            return False
        self._sleep(0.1)
        return self.get_heater_range(output) == 0

    def _before_range(self, output: int, range_code: int) -> None:
        """Also before a range 0: a heater change must not hide a trip."""
        if self.went_off(output):
            raise HeaterTripped(output, f"Out {output}: range {range_code} not sent, the output had gone off by itself")

    def _after_refusal(self, output: int, range_code: int) -> bool:
        """After a range that did not read back. A 0, still there 0.2 s later, is
        a trip: not sent a second time. -> True: it was only a slow controller."""
        self._sleep(0.2)
        back = self.get_heater_range(output)
        if range_code and back == 0:
            raise HeaterTripped(output, f"Out {output}: range {range_code} did not stick, RANGE? = 0")
        return back == range_code

    def set_heater_range(self, output: int, range_code: int) -> None:
        self._before_range(output, int(range_code))
        refused = False
        try:
            super().set_heater_range(output, range_code)
        except RuntimeError as e:
            if "did not stick" not in str(e):
                raise
            refused = not self._after_refusal(output, int(range_code))
            if refused:
                raise
        finally:
            if not refused:                  # refused: seen on, twice
                self._after_off(output, range_code)

    def _after_off(self, output: int, range_code: int) -> None:
        """Last step of a range 0: a slow controller may have answered with the
        old range. Also after a lost command, which may have arrived: if the
        output is still on, the next reading sees it again."""
        if int(range_code) == 0:
            self.on_range[output] = 0

    def _range_off(self, output: int, verify: bool) -> Tuple[str, bool]:
        self.on_range[output] = 0
        return super()._range_off(output, verify)


class LS340HeaterControl(TripSafeLS350):
    """Lake Shore Model 340, Loop 1, behind the LS350Control methods.

    Never sends *RST. A query that fails is tried again after a device clear
    and then once more on a reopened session, so a short dropout is bridged.
    """

    MODEL_TOKENS = ("MODEL340", "MODEL 340")
    RDGST_BITS = LS340_RDGST_BITS
    HEATER_ERRORS = {
        0: "No error",
        1: "Power supply over voltage",
        2: "Power supply under voltage",
        3: "Output DAC error",
        4: "Current limit DAC error",
        5: "Open heater load",
        6: "Heater load < 10 ohm",
    }
    MIN_RATE = 0.1

    def __init__(self, resource_manager=None, sleep_fn: Callable[[float], None] = time.sleep):
        super().__init__(resource_manager, sleep_fn)
        self.events: List[str] = []
        self.max_range = 5            # CLIMIT max range, read by get_control_limits()

    def connect(self, visa_address: str, timeout_ms: int = 2000) -> str:
        try:
            return super().connect(visa_address, timeout_ms)
        except RuntimeError as e:
            raise RuntimeError(str(e).replace("Model 350", "Model 340")) from None

    def _write(self, cmd: str) -> None:
        if not self.lakeshore:
            raise ConnectionError("Not connected to Lake Shore 340.")
        self._paced(self.lakeshore.write, cmd)

    def _query(self, cmd: str) -> str:
        if not self.lakeshore:
            raise ConnectionError("Not connected to Lake Shore 340.")
        try:
            return super()._query(cmd)          # includes one retry after a device clear
        except Exception as e:
            self._reopen()
            reply = self._paced(self.lakeshore.query, cmd).strip()
            self.events.append(f"LS340 connection recovered: session reopened after {type(e).__name__}.")
            return reply

    # -- loop 1 --

    def prepare_output(self, output: int, control_input: str) -> Dict[str, Any]:
        """Loop 1 on control_input, kelvin, enabled, Manual PID; verified."""
        inp = str(control_input).upper()

        def ready() -> bool:
            c = self._fields("CSET? 1", 3)
            return (c[0].upper() == inp and int(float(c[1])) == 1 and int(float(c[2])) == 1
                    and int(float(self._query("CMODE? 1"))) == 1)

        if not ready():
            self._write(f"CSET 1,{inp},1,1")
            self._write("CMODE 1,1")
            self._sleep(0.2)
            if not ready():
                raise RuntimeError(
                    f"CSET 1,{inp},1,1 / CMODE 1,1 did not stick on the LS340. "
                    "Check its front panel (Remote/Local).")
        return {"mode": 1, "input": inp}

    def get_control_limits(self) -> Dict[str, Any]:
        p = self._fields("CLIMIT? 1", 5)
        self.max_range = int(float(p[4]))
        return {"sp_limit": float(p[0]), "max_current": int(float(p[3])),
                "max_range": self.max_range}

    def get_heater_setup(self, output: int = 1) -> Dict[str, Any]:
        lim = self.get_control_limits()
        disp = self._fields("CDISP? 1", 3)
        ohm = float(disp[1])
        code = lim["max_current"]
        amps = float(self._query("CLIMI?")) if code == 5 else LS340_MAX_CURRENT_A.get(code, 2.0)
        r = ohm if ohm > 0 else 25.0
        return dict(lim, ohm=ohm, amps=amps, display=int(float(disp[2])),
                    full_w=min(amps ** 2 * r, LS340_COMPLIANCE_V ** 2 / r))

    def set_heater_range(self, output: int, range_code: int) -> None:
        range_code = int(range_code)
        if output != 1:
            if range_code:
                raise ValueError("the LS340 has one heater output (Loop 1)")
            return
        if not 0 <= range_code <= 5:
            raise ValueError(f"Heater range must be 0-5, got {range_code}")
        self._before_range(1, range_code)
        refused = False
        try:
            self._write(f"RANGE {range_code}")
            if range_code == 0:
                self.__dict__.setdefault("last_range", {})[1] = 0
            self._sleep(0.1)
            back = self.get_heater_range(1)
            refused = back != range_code and not self._after_refusal(1, range_code)
            if refused:
                raise RuntimeError(
                    f"RANGE {range_code} did not stick: RANGE? = {back}. The LS340 max range "
                    "(CLIMIT) may be lower, or the loop is off.")
        finally:
            if not refused:
                self._after_off(1, range_code)

    def get_heater_range(self, output: int) -> int:
        val = self._seen_range(1, self._query_parsed("RANGE?", parse_heater_range)) if output == 1 else 0
        self.__dict__.setdefault("last_range", {})[int(output)] = val
        return val

    def get_heater_output(self, output: int) -> float:
        return float(self._query("HTR?")) if output == 1 else 0.0

    def get_heater_status(self, output: int) -> Tuple[int, str]:
        code = (self._query_parsed("HTRST?", parse_heater_status)
                if output == 1 else 0)
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    def set_mout(self, output: int, value: float) -> None:
        if output == 1:
            super().set_mout(1, value)

    def pin_idle(self, output: int, current_temperature: float, stop_ramp_first: bool = False) -> None:
        if output == 1:
            super().pin_idle(1, current_temperature, stop_ramp_first)

    def get_input_type(self, control_input: str) -> Dict[str, int]:
        """340 INTYPE? type code, given as the 350 fields Start looks at
        (KRDG? and CSET are always kelvin here, so units = 1)."""
        code = int(float(self._fields(f"INTYPE? {control_input}", 1)[0]))
        return {"sensor": 2 if code in (3, 4, 5) else 1, "units": 1, "type340": code}

    # -- stop --

    def _range_off(self, output: int, verify: bool) -> Tuple[str, bool]:
        sent = False
        self.on_range[1] = 0
        try:
            self._write("RANGE 0")
            sent = True
            if verify:
                self._sleep(0.1)
                back = parse_heater_range(self._paced(self.lakeshore.query, "RANGE?"))
                if back != 0:
                    return f"RANGE? read back {back} after RANGE 0", sent
        except Exception as e:
            return f"RANGE 0 failed: {e}", sent
        return "", sent

    def safe_off(self, outputs: Sequence[int] = (1,), verify: bool = True) -> List[str]:
        return [p.replace("LS350", "LS340") for p in super().safe_off(outputs=(1,), verify=verify)]


class LS340SameSessionReader:
    """Sensor A/B of the LS340 that is heating, read over its one session.
    Has the LS340Reader members this window uses; read_ab() never raises."""

    def __init__(self, ctl: LS340HeaterControl):
        self.ctl = ctl
        self.dropout = False
        self.consecutive_errors = 0
        self.last_error = ""

    @property
    def is_connected(self) -> bool:
        return self.ctl.is_connected

    is_requested = is_connected

    @property
    def idn(self) -> str:
        return self.ctl.idn

    def pop_events(self) -> List[str]:
        out, self.ctl.events = self.ctl.events, []
        return out

    def read_ab(self) -> Tuple[float, float, str, str]:
        try:
            ta, tb = self.ctl.get_temperature("A"), self.ctl.get_temperature("B")
            sa, sb = (describe_ls340_status(self.ctl.get_reading_status_code(k)) for k in "AB")
        except Exception as e:
            self.consecutive_errors += 1
            self.last_error = str(e)
            self.dropout = True
            return math.nan, math.nan, "no response", "no response"
        self.consecutive_errors = 0
        self.dropout = False
        return ta, tb, sa, sb

    def close(self) -> None:
        """The session belongs to the controller, which closes it."""

# Heater output power appended to the diagnostics file (COMMON BLOCK
# extra_columns hook, 20 Dec 2026): computed from the heater % and range
# this module already reads each cycle, so no extra bus traffic.
CCR_DIAG_HEATER_W_COLUMNS = (("Heater1_W", "{:.5g}"), ("Heater2_W", "{:.5g}"), *CCR_DIAG_ACTIVE_PID_COLUMNS)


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
    try:
        os.chdir(os.path.dirname(script_path))
        if argv is not None:
            import sys as _sys
            _sys.argv = [script_path] + list(argv)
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
            messagebox.showerror("File Not Found", f"Plotter utility not found:\n{plotter_path}")
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(script_dir, "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror("File Not Found", f"GPIB Scanner not found:\n{scanner_path}")
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch GPIB Scanner: {e}")


def launch_visa_scanner(needed=None):
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(script_dir, "..", "utils", "VISA_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror("File Not Found", f"VISA Instrument Scanner not found:\n{scanner_path}")
            return
        argv = ["--needed", ",".join(needed)] if needed else []
        Process(target=run_script_process, args=(scanner_path, argv)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch VISA Instrument Scanner: {e}")


class _ToolTip:
    """Lightweight hover tooltip for Tkinter/ttk widgets."""

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self._tip = None
        self._after_id = None
        widget._tooltip = self
        widget.bind('<Enter>', self._schedule, add='+')
        widget.bind('<Leave>', self._hide, add='+')
        widget.bind('<ButtonPress>', self._hide, add='+')

    def get_text(self):
        return self.text() if callable(self.text) else self.text

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(450, self._show)

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self):
        try:
            text = self.get_text()
        except Exception:
            return
        if self._tip or not text:
            return
        try:
            x = self.widget.winfo_rootx() + 18
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                tw, text=text, justify='left', wraplength=320,
                background='#2C2825', foreground='#FAF7F3',
                relief='solid', borderwidth=1, padx=8, pady=5,
                font=('Segoe UI', 9),
            )
            lbl.pack()
            self._tip = tw
        except Exception:
            self._tip = None

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None


# Shown next to "Apply live" until the LS350 has the new table.
ZONES_TAKEN_TEXT = "Taken over, sent at the next good reading"


class CCRTempControlGUI:
    """CCR Heating / Temperature Control GUI (LS350 Dual-Heater + LS340 A/B)."""

    PROGRAM_VERSION = "2.4.11"
    LEFT_PANEL_WIDTH = 660
    IDLE_POLL_MS = 2000
    CONSOLE_MAX_LINES = 2000
    MAX_LS350_MISSES = 3
    # LS340 heating: a lost link never stops the run (user ruling, 23 Dec 2026);
    # it is tried again after these waits, then every 60 s, until Stop.
    LS340_RETRY_S = (1, 2, 5, 10, 20, 30, 60)   # the LS350 too (LINK-RETRY-1, 23 Dec 2026)
    MAX_SWITCH_REFUSED = 3        # answered, but did not take the settings
    heat_dev = "LS350"        # controller that heats; self.ls350 is then its control object
    _own_fixed_heater = None  # fixed-setting output to restore after a one-heater choice
    heater_only = 0           # 0 = as set in section 3, 1 or 2 = only that output

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_CARD_BG = '#F4EFEA'
    CLR_CONFIRMED_BG = '#E3F2E8'
    VISA_SCANNER_NEEDED = ("Lakeshore 350", "Lakeshore 340")
    CLR_CARD_BORDER = '#C4B3A3'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_MUTED = '#665A52'
    CLR_ACCENT_GREEN = '#5B8C3E'
    CLR_ACCENT_RED = '#BA4F45'
    CLR_ACCENT_GOLD = '#A55346'
    CLR_STABLE_WAIT = '#E3C598'
    CLR_OK_GREEN = '#9BC25B'
    CLR_OUT2_BLUE = '#3F6EA8'
    CLR_OUT1_TERRA = '#B85A4A'
    CLR_LS340_A = '#2D6A4F'
    CLR_LS340_B = '#7A4996'
    CLR_CONSOLE_BG = '#EBE3DB'
    CLR_GRAPH_BG = '#F4EFEA'
    CLR_AXES_BG = '#FAF7F3'

    FONT_BASE = ('Segoe UI', 11)
    FONT_SMALL = ('Segoe UI', 10)
    FONT_CAPTION = ('Segoe UI', 9, 'bold')
    FONT_TABLE = ('Segoe UI', 10)
    FONT_TITLE = ('Segoe UI', 12, 'bold')
    FONT_CONSOLE = ('Consolas', 10)
    FONT_T_LIVE = ('Segoe UI', 34, 'bold')   # live LS350 T readout (was 26 pt)
    FONT_T_CARD = ('Segoe UI', 15, 'bold')   # LS340 A/B card readouts (was 11 pt)

    def __init__(self, root):
        self.root = root
        self.root.title(
            f"CCR Temperature Control (LS350 Dual-Heater + LS340 A/B) v{self.PROGRAM_VERSION}"
        )
        self.root.geometry("1560x940")
        self.root.minsize(1200, 740)
        try:
            self.root.state('zoomed')
        except tk.TclError:
            pass
        self.root.configure(bg=self.CLR_BG_DARK)

        self.is_running = False
        self._fixed_out1_saved = None             # see _convert_fixed_out1
        self.logo_image = None
        self.ls350 = TripSafeLS350()
        self.ls340 = LS340Reader(async_recovery=True)
        self.ls350_invalid = 0
        self.handover_state = HandoverState()
        self.lag_watchdog = LagWatchdog(enabled=False)
        self._dyn_rate = {'enabled': False}
        self.lag_retry = None        # a pause or resume that was not fully sent

        self.data_storage = {
            'time': [], 'temperature': [], 'setpoint': [],
            'ls340_a': [], 'ls340_b': [],
            'heater1': [], 'heater2': [],
            'watts1': [], 'watts2': [],
        }
        self._event_markers = []
        self._event_artists = []
        self.resource_labels = {}
        self._visa_queue = queue.Queue()
        self._idn_busy = False
        self._addr_slot_widgets = {}
        self._confirmed_slots = set()
        self._idn_live_items = []
        self._idn_live_matches = {}
        self._scanned_resources = []
        self.params = {}
        self.save_dir = ""
        self.data_file = None
        self.csv_writer = None
        self.data_filepath = None
        self.diag = CCRDiagnosticsFile(extra_columns=CCR_DIAG_HEATER_W_COLUMNS)
        self.meta = CCRRunMetadata()
        self.zones = []
        self._applied_zones = None
        self._zone_applied_text = ""
        self._zone_refused = None         # (table as typed, reason)
        self._last_zone_max_row = 1
        self.run_outputs = (1, 2)
        self.stable_since = None
        self.reached = False
        self.compliance_logged = False        # Out 2 compliance: one log line per run
        self.sat_since = None
        self.sat_warned = set()
        self.ls350_misses = 0
        self._switch = None
        self._both_allowed = False
        self.ls340_last_logged_err = 0
        self.ls340_high_warned = False
        self.poll_job = None
        self.start_time = time.time()
        self._limit_lost = False             # the Out 1 limit was read once and is not known now
        self.heater_cfg = {
            'resistance': 1, 'max_current': 4, 'user_current': 0.0,
            'display': 1, 'display2': 1, 'known': False,
        }
        self.curve_headers = {}
        self.sensor_read_input = None
        self.display_read_ok = False
        self._ui_ready = False

        self.setup_styles()
        self.create_widgets()
        # After create_widgets(): the address boxes do not exist before it.
        for _cb in self._addr_slot_cbs().values():
            if _cb is not None:
                _cb.bind('<<ComboboxSelected>>', lambda e: self._reset_addr_tints(), add='+')
        if self._ui_ready:
            self._refresh_range_labels()
            self._refresh_states()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    # ------------------------------------------------------------------ styles

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('Card.TFrame', background=self.CLR_FRAME_BG)
        style.configure('PlotBar.TFrame', background=self.CLR_GRAPH_BG)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT)
        style.configure('Muted.TLabel', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_MUTED, font=self.FONT_SMALL)
        style.configure('Bold.TLabel', background=self.CLR_FRAME_BG,
                        font=('Segoe UI', 11, 'bold'))
        style.configure('TCheckbutton', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT)
        style.map('TCheckbutton',
                  background=[('active', self.CLR_FRAME_BG)],
                  foreground=[('disabled', '#9A8E84')])
        style.configure('Plot.TCheckbutton', background=self.CLR_GRAPH_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_SMALL)
        style.map('Plot.TCheckbutton', background=[('active', self.CLR_GRAPH_BG)])
        style.configure('TRadiobutton', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT)
        style.map('TRadiobutton',
                  background=[('active', self.CLR_FRAME_BG)],
                  foreground=[('disabled', '#9A8E84')])
        style.configure('Plot.TRadiobutton', background=self.CLR_GRAPH_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_SMALL)
        style.map('Plot.TRadiobutton', background=[('active', self.CLR_GRAPH_BG)])
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        style.configure('TButton', font=('Segoe UI', 10, 'bold'), padding=(8, 4),
                        foreground=self.CLR_FG_LIGHT,
                        background=self.CLR_CARD_BG, borderwidth=1,
                        bordercolor=self.CLR_CARD_BORDER,
                        focusthickness=0, focuscolor='none')
        style.map('TButton',
                  background=[('active', self.CLR_ACCENT_GOLD),
                              ('hover', '#DFCFC1'),
                              ('disabled', '#DCD3CA')],
                  foreground=[('disabled', '#9A8E84'),
                              ('active', '#FFFFFF'),
                              ('hover', self.CLR_TEXT_DARK)])
        style.configure('Small.TButton', font=self.FONT_SMALL, padding=(6, 2),
                        foreground=self.CLR_FG_LIGHT, background=self.CLR_CARD_BG,
                        borderwidth=1, bordercolor=self.CLR_CARD_BORDER)
        style.configure('ApplyAccent.TButton', font=('Segoe UI', 10, 'bold'), padding=(8, 4),
                        background=self.CLR_ACCENT_GOLD, foreground='#FFFFFF',
                        borderwidth=1, bordercolor=self.CLR_ACCENT_GOLD)
        style.map('ApplyAccent.TButton',
                  background=[('active', '#8B3E33'), ('hover', '#BC6354'), ('disabled', '#DCD3CA')],
                  foreground=[('disabled', '#9A8E84'), ('active', '#FFFFFF')])
        style.configure('Start.TButton', font=('Segoe UI', 11, 'bold'), padding=(10, 6),
                        background=self.CLR_ACCENT_GREEN, foreground='#FFFFFF')
        style.map('Start.TButton',
                  background=[('active', '#4C7A32'), ('hover', '#6A9E4A'), ('disabled', '#C7B8AA')],
                  foreground=[('disabled', '#8F837A')])
        style.configure('Stop.TButton', font=('Segoe UI', 11, 'bold'), padding=(10, 6),
                        background=self.CLR_ACCENT_RED, foreground='#FFFFFF')
        style.map('Stop.TButton',
                  background=[('active', '#9F3C33'), ('hover', '#CA5B50'), ('disabled', '#D0B7B3')],
                  foreground=[('disabled', '#F4EFEA')])
        style.configure('TLabelframe', background=self.CLR_FRAME_BG,
                        bordercolor='#BA6B5E', borderwidth=1)
        style.configure('TLabelframe.Label', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        style.configure('TEntry', fieldbackground=self.CLR_CARD_BG,
                        foreground=self.CLR_TEXT_DARK,
                        insertcolor=self.CLR_TEXT_DARK)
        style.map('TEntry',
                  fieldbackground=[('disabled', '#DDD3CA'), ('readonly', '#E9E1D9')],
                  foreground=[('disabled', '#8F837A')])
        style.configure('TCombobox', fieldbackground=self.CLR_CARD_BG,
                        foreground=self.CLR_TEXT_DARK)
        style.map('TCombobox',
                  fieldbackground=[('disabled', '#DDD3CA'), ('readonly', self.CLR_CARD_BG)],
                  foreground=[('disabled', '#8F837A')])
        style.configure('ConfirmedAddr.TFrame', background=self.CLR_CONFIRMED_BG)
        style.configure('ConfirmedAddr.TLabel', background=self.CLR_CONFIRMED_BG, foreground='#1D5B34')
        style.configure('ConfirmedAddr.TCheckbutton', background=self.CLR_CONFIRMED_BG, foreground='#1D5B34')
        style.configure('ConfirmedAddr.TCombobox', fieldbackground=self.CLR_CONFIRMED_BG, foreground=self.CLR_TEXT_DARK)
        style.map('ConfirmedAddr.TCombobox',
                  fieldbackground=[('disabled', '#DDD3CA'), ('readonly', self.CLR_CONFIRMED_BG)],
                  foreground=[('disabled', '#8F837A')])
        style.configure('TSpinbox', fieldbackground=self.CLR_CARD_BG,
                        foreground=self.CLR_TEXT_DARK)
        style.map('TSpinbox',
                  fieldbackground=[('disabled', '#DDD3CA')],
                  foreground=[('disabled', '#8F837A')])
        mpl.rcParams.update({'font.family': 'Segoe UI', 'font.size': 10.5,
                             'axes.titlesize': 12, 'axes.labelsize': 10.5})

    # ----------------------------------------------------------------- layout

    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER, highlightbackground=self.CLR_CARD_BORDER,
                          highlightthickness=1)
        header.pack(side='top', fill='x')
        self._mode_text(ttk.Label(
            header,
            text="CCR Temperature Ramp Control — LS350 Dual-Heater + LS340 A/B",
            style='Header.TLabel',
            font=('Segoe UI', 14, 'bold'),
            foreground=self.CLR_ACCENT_GOLD,
        ), "CCR Temperature Ramp Control — LS340 Loop 1 heater").pack(side='left', padx=14, pady=7)
        self.btn_plot = ttk.Button(header, text="📈", command=launch_plotter_utility, width=3)
        self.btn_plot.pack(side='right', padx=(4, 10), pady=5)
        _ToolTip(self.btn_plot, "Open PICA Plotter Utility to inspect saved CSV files.")
        self.btn_gpib = ttk.Button(header, text="📟", command=self._on_open_gpib_scanner, width=3)
        self.btn_gpib.pack(side='right', padx=4, pady=5)
        _ToolTip(self.btn_gpib, "Open GPIB Instrument Scanner to list all connected instruments.")
        _vs_icon, _vs_style = self._visa_scanner_icon_style()
        self.btn_visa_scanner = ttk.Button(header, text=_vs_icon, style=_vs_style, command=self._on_open_visa_scanner, width=3)
        self.btn_visa_scanner.pack(side='right', padx=4, pady=5)
        _ToolTip(self.btn_visa_scanner, "Open VISA Instrument Scanner (Live Status & Known Instruments)")
        self.lbl_elapsed = tk.Label(
            header, text="00:00:00", bg=self.CLR_CARD_BG, fg=self.CLR_FG_LIGHT,
            font=('Consolas', 11, 'bold'), padx=8, pady=3,
            highlightbackground=self.CLR_CARD_BORDER, highlightthickness=1,
        )
        self.lbl_elapsed.pack(side='right', padx=6, pady=6)
        self.lbl_heater_pill = tk.Label(
            header, text="IDLE / HEATERS OFF", bg=self.CLR_MUTED, fg="#FFFFFF",
            font=('Segoe UI', 10, 'bold'), padx=9, pady=3,
        )
        self.lbl_heater_pill.pack(side='right', padx=4, pady=6)
        tk.Label(
            header, text="CCR HEATING", bg=self.CLR_OUT1_TERRA, fg="#FFFFFF",
            font=('Segoe UI', 10, 'bold'), padx=8, pady=3,
        ).pack(side='right', padx=4, pady=6)

        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=8)
        left_panel = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel.pack_propagate(False)
        self.main_pane.add(left_panel, weight=0)
        right_panel = ttk.Frame(self.main_pane)
        self.main_pane.add(right_panel, weight=1)

        self._populate_left_panel(left_panel)
        self._populate_right_panel(right_panel)
        self._ui_ready = True
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            target = max(content_w + 26 if content_w > 1 else self.LEFT_PANEL_WIDTH,
                         self.LEFT_PANEL_WIDTH)
            window_w = self.root.winfo_width()
            if window_w > 1:
                target = min(target, int(window_w * 0.48))
            self.main_pane.sashpos(0, target)
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))

    def _populate_left_panel(self, panel):
        action_bar = tk.Frame(panel, bg=self.CLR_FRAME_BG,
                              highlightbackground=self.CLR_CARD_BORDER, highlightthickness=1)
        action_bar.pack(side='bottom', fill='x', padx=8, pady=(4, 6))
        self._populate_action_bar(action_bar)

        scroll_area = ttk.Frame(panel)
        scroll_area.pack(side='top', fill='both', expand=True)
        canvas = tk.Canvas(scroll_area, bg=self.CLR_BG_DARK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(scroll_area, orient='vertical', command=canvas.yview)
        frame = ttk.Frame(canvas)
        frame.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        window_id = canvas.create_window((0, 0), window=frame, anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = frame
        canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')

        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), 'units')

        def _wheel_scrolls_panel(event):
            _on_mousewheel(event)
            return 'break'

        canvas.bind('<Enter>', lambda e: canvas.bind_all('<MouseWheel>', _on_mousewheel))
        canvas.bind('<Leave>', lambda e: canvas.unbind_all('<MouseWheel>'))
        for cls in ('TCombobox', 'TSpinbox'):
            self.root.bind_class(cls, '<MouseWheel>', _wheel_scrolls_panel)

        frame.grid_columnconfigure(0, weight=1)
        self._create_info_panel(frame, 0)
        self._create_connect_panel(frame, 1)
        self._create_ramp_panel(frame, 2)
        self._create_pid_panel(frame, 3)
        self._create_heater_setup_panel(frame, 4)
        self._create_sensor_panel(frame, 5)

    def _populate_action_bar(self, parent):
        btns = ttk.Frame(parent, style='Card.TFrame')
        btns.pack(fill='x', padx=6, pady=6)
        btns.grid_columnconfigure((0, 1), weight=1)
        self.start_button = ttk.Button(btns, text="Start CCR Ramp", style='Start.TButton',
                                       command=self.start_ramp)
        self.start_button.grid(row=0, column=0, sticky='ew', padx=4)
        self.stop_button = ttk.Button(btns, text="Stop (Both Heaters Off)", style='Stop.TButton',
                                      command=self.stop_ramp)
        self._mode_text(self.stop_button, "Stop (Heater Off)")
        self.stop_button.grid(row=0, column=1, sticky='ew', padx=4)

    def _section(self, parent, grid_row, title):
        frame = ttk.LabelFrame(parent, text=title)
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure(3, weight=1)
        return frame

    def _inline_entry(self, parent, default, width):
        e = ttk.Entry(parent, width=width, font=self.FONT_BASE, justify='center')
        e.insert(0, default)
        e.pack(side='left', padx=4)
        return e

    def _create_info_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Information')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure(1, weight=1)
        logo_size = 76
        logo_canvas = Canvas(frame, width=logo_size, height=logo_size,
                             bg=self.CLR_FRAME_BG, highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=8, pady=6)
        try:
            logo_path = _pica_logo_path()
            if PIL_AVAILABLE and os.path.exists(logo_path):
                img = Image.open(logo_path).resize((logo_size, logo_size), Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(logo_size / 2, logo_size / 2, image=self.logo_image)
        except Exception:
            pass
        ttk.Label(frame, text="UGC-DAE CSR — Mumbai Centre",
                  style='Bold.TLabel').grid(row=0, column=1, padx=8, pady=(8, 0), sticky='w')
        self._mode_text(ttk.Label(
            frame,
            text="CCR Heating: LS350 Out 1 (up to 75 W, depends on the current limit; 25 ohm) / Out 2 (0.25 W) + LS340 A/B logged.",
            style='Muted.TLabel', wraplength=440, justify='left',
        ), "CCR Heating: LS340 Loop 1 (25 ohm heater, Out 1 in section 3), LS340 A/B logged. LS350 not used.").grid(row=1, column=1, padx=8, sticky='w')
        self._mode_text(ttk.Label(
            frame,
            text="LS340 faults never disturb the run (logged in main CSV + _diagnostics.csv). Presets are starting points.",
            style='Muted.TLabel', wraplength=440, justify='left',
        ), "If the LS340 stops answering, its heater stays ON while the program keeps retrying. "
           "Stay near it. Presets are starting points.").grid(row=2, column=1, padx=8, pady=(0, 6), sticky='w')

    def _create_connect_panel(self, parent, grid_row):
        frame = self._section(parent, grid_row, '1. Controllers & Heaters')

        rm = ttk.Frame(frame, style='Card.TFrame')
        rm.grid(row=0, column=0, columnspan=4, sticky='ew', padx=8, pady=3)
        ttk.Label(rm, text="Controllers:", width=14).pack(side='left')
        self.ctrl_mode_var = tk.StringVar(value=CTRL_BOTH)
        self.ctrl_mode_cb = ttk.Combobox(rm, textvariable=self.ctrl_mode_var, font=self.FONT_BASE,
                                         values=CTRL_MODES, state='readonly', width=44)
        self.ctrl_mode_cb.pack(side='left', fill='x', expand=True, padx=4)
        self.ctrl_mode_cb.bind('<<ComboboxSelected>>', lambda e: self._on_ctrl_mode_changed())
        _ToolTip(self.ctrl_mode_cb, "Which controllers are present. The heater cable must be on the one that heats. Disconnect to change.")

        rh = ttk.Frame(frame, style='Card.TFrame')
        rh.grid(row=1, column=0, columnspan=4, sticky='ew', padx=8, pady=3)
        ttk.Label(rh, text="Heater:", width=14).pack(side='left')
        self.heater_sel_var = tk.StringVar(value=next(iter(HEATERS_350)))
        self.heater_sel_cb = ttk.Combobox(rh, textvariable=self.heater_sel_var, font=self.FONT_BASE,
                                          values=list(HEATERS_350), state='readonly', width=44)
        self.heater_sel_cb.pack(side='left', fill='x', expand=True, padx=4)
        self.heater_sel_cb.bind('<<ComboboxSelected>>', lambda e: self._on_heater_selected())
        _ToolTip(self.heater_sel_cb, "Which heater output(s) the run uses, for both the zone table and the fixed setting.")

        r0 = ttk.Frame(frame, style='Card.TFrame')
        r0.grid(row=2, column=0, columnspan=4, sticky='ew', padx=8, pady=3)
        lbl_ls350 = ttk.Label(r0, text="LS350 (Control):", width=14)
        lbl_ls350.pack(side='left')
        self.ls350_cb = ttk.Combobox(r0, font=self.FONT_BASE, state='readonly', width=24)
        self.ls350_cb.pack(side='left', fill='x', expand=True, padx=4)
        lbl_ls350_inp = ttk.Label(r0, text="LS350 Input:")
        lbl_ls350_inp.pack(side='left')
        self.lbl_ctrl_input = lbl_ls350_inp
        self.input_var = tk.StringVar(value='A')
        self.input_cb = ttk.Combobox(r0, textvariable=self.input_var, font=self.FONT_BASE,
                                     values=['A', 'B', 'C', 'D'], state='readonly', width=3)
        self.input_cb.pack(side='left', padx=(2, 0))

        r1 = ttk.Frame(frame, style='Card.TFrame')
        r1.grid(row=3, column=0, columnspan=4, sticky='ew', padx=8, pady=3)
        self.use_ls340_var = tk.BooleanVar(value=True)
        self.use_ls340_cb = ttk.Checkbutton(
            r1, text="Use LS340", variable=self.use_ls340_var,
            command=self._on_use_ls340_changed,
        )
        self.use_ls340_cb.pack(side='left')
        lbl_ls340_addr = ttk.Label(r1, text="LS340 Address:")
        lbl_ls340_addr.pack(side='left', padx=(4, 0))
        self.ls340_cb = ttk.Combobox(r1, font=self.FONT_BASE, state='readonly', width=24)
        self.ls340_cb.pack(side='left', fill='x', expand=True, padx=4)

        r2 = ttk.Frame(frame, style='Card.TFrame')
        r2.grid(row=4, column=0, columnspan=4, sticky='w', padx=8, pady=3)
        ttk.Label(r2, text="LS340 A:").pack(side='left')
        self.ls340_label_a = self._inline_entry(r2, DEFAULT_LS340_LABEL_A, 12)
        ttk.Label(r2, text="LS340 B:").pack(side='left', padx=(6, 0))
        self.ls340_label_b = self._inline_entry(r2, DEFAULT_LS340_LABEL_B, 12)
        self.ls340_label_a.bind('<KeyRelease>', lambda e: self._refresh_channel_titles())
        self.ls340_label_b.bind('<KeyRelease>', lambda e: self._refresh_channel_titles())
        self.swap_ab_btn = ttk.Button(r2, text="Swap A/B", command=self._swap_ls340_labels)
        self.swap_ab_btn.pack(side='left', padx=6)
        _ToolTip(self.swap_ab_btn, "Swap Channel A and B role names (updates cards, plot legend, and the data-file headers).")

        btns = ttk.Frame(frame, style='Card.TFrame')
        btns.grid(row=5, column=0, columnspan=4, sticky='ew', padx=6, pady=(2, 4))
        btns.grid_columnconfigure((0, 1, 2), weight=1)
        self.scan_btn = ttk.Button(btns, text="Scan VISA", command=self._scan_for_visa)
        self.scan_btn.grid(row=0, column=0, sticky='ew', padx=3)
        _ToolTip(self.scan_btn, "List available VISA addresses on this PC.")
        self.identify_btn = ttk.Button(btns, text="Identify (*IDN?)", command=self._identify_visa)
        self.identify_btn.grid(row=0, column=1, sticky='ew', padx=3)
        _ToolTip(self.identify_btn, "Recommended first step: queries *IDN? on GPIB/USB/TCPIP and auto-selects LS350 and LS340.")
        self.connect_btn = ttk.Button(btns, text="Connect", command=self._toggle_connect)
        self.connect_btn.grid(row=0, column=2, sticky='ew', padx=3)
        _ToolTip(self.connect_btn, "Read-only connect: verifies *IDN? and shows live temperatures without changing instrument settings.")

        self.lbl_conn = ttk.Label(
            frame, text="Step 1: Click 'Identify (*IDN?)' -> Step 2: 'Connect' (read-only) -> Step 3: Start.",
            style='Muted.TLabel',
        )
        self.lbl_conn.grid(row=6, column=0, columnspan=4, sticky='w', padx=8, pady=(0, 5))
        self._addr_slot_widgets = {
            'LS350': (r0, [lbl_ls350, lbl_ls350_inp], self.ls350_cb, None),
            'LS340': (r1, [lbl_ls340_addr], self.ls340_cb, self.use_ls340_cb),
        }

    def _create_ramp_panel(self, parent, grid_row):
        frame = self._section(parent, grid_row, '2. Temperature Ramp (4 - 350 K)')
        self.entries = {}

        r0 = ttk.Frame(frame, style='Card.TFrame')
        r0.grid(row=0, column=0, columnspan=4, sticky='w', padx=8, pady=3)
        ttk.Label(r0, text="Ramp to").pack(side='left')
        self.entries['target'] = self._inline_entry(r0, "300", 7)
        ttk.Label(r0, text="K at").pack(side='left')
        self.entries['rate'] = self._inline_entry(r0, "1", 6)
        ttk.Label(r0, text="K/min.  Safety max").pack(side='left')
        self.entries['max_temp'] = self._inline_entry(r0, f"{HARD_TEMP_DEFAULT_K:g}", 6)
        ttk.Label(r0, text="K").pack(side='left')

        r1 = ttk.Frame(frame, style='Card.TFrame')
        r1.grid(row=1, column=0, columnspan=4, sticky='w', padx=8, pady=3)
        ttk.Label(r1, text="Finish within +/-").pack(side='left')
        self.entries['tol'] = self._inline_entry(r1, "0.5", 5)
        ttk.Label(r1, text="K for").pack(side='left')
        self.entries['dwell'] = self._inline_entry(r1, "60", 5)
        ttk.Label(r1, text="s.  Log every").pack(side='left')
        self.entries['delay'] = self._inline_entry(r1, "1", 4)
        ttk.Label(r1, text="s.").pack(side='left')
        _ToolTip(self.entries['tol'], "Ramp finishes once sample T stays continuously within Target +/- Tolerance for the full dwell time.")
        _ToolTip(self.entries['dwell'], "Continuous stability time (s) required inside Target +/- Tolerance before finishing.")
        _ToolTip(self.entries['delay'], "Polling, CSV write, and zone-check interval in seconds.")

        r2 = ttk.Frame(frame, style='Card.TFrame')
        r2.grid(row=2, column=0, columnspan=4, sticky='w', padx=8, pady=2)
        ttk.Label(r2, text="When done:").pack(side='left')
        self.hold_var = tk.BooleanVar(value=False)
        self.hold_stop_rb = ttk.Radiobutton(
            r2, text="turn heaters off", variable=self.hold_var, value=False,
        )
        self.hold_stop_rb.pack(side='left', padx=6)
        self.hold_keep_rb = ttk.Radiobutton(
            r2, text="hold at target", variable=self.hold_var, value=True,
        )
        self.hold_keep_rb.pack(side='left', padx=6)

        r2b = ttk.Frame(frame, style='Card.TFrame')
        r2b.grid(row=3, column=0, columnspan=4, sticky='w', padx=8, pady=2)
        self.ls340_off_start_var = tk.BooleanVar(value=True)
        self.ls340_off_cb = ttk.Checkbutton(
            r2b, text="Verify LS340 OFF at Start",
            variable=self.ls340_off_start_var,
        )
        self.ls340_off_cb.pack(side='left')
        _ToolTip(self.ls340_off_cb, "Checks LS340 heater range at Start and sends RANGE 0 if ON so both controllers never fight.")
        self.tlimit_var = tk.BooleanVar(value=True)
        self.tlimit_cb = ttk.Checkbutton(
            r2b, text="LS350 TLIMIT", variable=self.tlimit_var,
        )
        self.tlimit_cb.pack(side='left', padx=(10, 0))
        _ToolTip(
            self.tlimit_cb,
            "Also writes Safety Max into the LS350 as its own cutoff. "
            "It works without the PC. The program never raises a limit that is already lower.",
        )
        self.lag_guard_var = tk.BooleanVar(value=False)
        self.lag_guard_cb = ttk.Checkbutton(
            r2b, text="Pause ramp on lag", variable=self.lag_guard_var,
        )
        self.lag_guard_cb.pack(side='left', padx=(10, 0))
        _ToolTip(self.lag_guard_cb, "Optional lag watchdog: pauses ramp if |SP - T| > max(5 K, rate x 10 min) and resumes when caught up.")

        r3_box = ttk.Frame(frame, style='Card.TFrame')
        r3_box.grid(row=4, column=0, columnspan=4, sticky='ew', padx=8, pady=2)
        r3 = ttk.Frame(r3_box, style='Card.TFrame')
        r3.pack(fill='x')
        self.rate_cap_var = tk.BooleanVar(value=False)
        self.rate_cap_cb = ttk.Checkbutton(
            r3, variable=self.rate_cap_var, command=self._refresh_states,
            text="Cap rate by T (K: K/min):",
        )
        self.rate_cap_cb.pack(side='left')
        _ToolTip(self.rate_cap_cb, "Caps ramp rate based on coldest temperature traversed using 'below_K:max_rate, ..., else:rate'.")
        self.rate_table_entry = ttk.Entry(r3, width=26, font=self.FONT_TABLE)
        self.rate_table_entry.insert(0, RATE_TABLE_CCR_SLOW)
        self.rate_table_entry.pack(side='left', fill='x', expand=True, padx=4)
        for key in ('target', 'rate'):
            self.entries[key].bind('<KeyRelease>', lambda e: self._refresh_rate_hint())
        self.rate_table_entry.bind('<KeyRelease>', lambda e: self._refresh_rate_hint())
        r3b = ttk.Frame(r3_box, style='Card.TFrame')
        r3b.pack(fill='x', pady=(2, 0))
        self.dynamic_rate_var = tk.BooleanVar(value=False)
        self.dynamic_rate_cb = ttk.Checkbutton(
            r3b, text="Change the ramp rate with temperature",
            variable=self.dynamic_rate_var, command=self._refresh_states,
        )
        self.dynamic_rate_cb.pack(side='left')
        _ToolTip(
            self.dynamic_rate_cb,
            "Uses the rate table above as temperature changes (min of asked rate and table rate, "
            "0.5 K hysteresis). Starts the new ramp from the present setpoint so it does not jump. "
            "LS350 only.",
        )

        self.lbl_rate_hint = ttk.Label(frame, text="", style='Muted.TLabel')
        self.lbl_rate_hint.grid(row=5, column=0, columnspan=4, sticky='w', padx=8)

        r5 = ttk.Frame(frame, style='Card.TFrame')
        r5.grid(row=6, column=0, columnspan=4, sticky='ew', padx=8, pady=2)
        ttk.Label(r5, text="Save to:", style='Muted.TLabel').pack(side='left')
        self.lbl_save_dir = ttk.Label(r5, text="(default: ./data)", style='Muted.TLabel')
        self.lbl_save_dir.pack(side='left', fill='x', expand=True, padx=6)
        self.open_dir_btn = ttk.Button(r5, text="Open", style='Small.TButton', command=self._open_save_dir)
        self.open_dir_btn.pack(side='right', padx=(3, 0))
        _ToolTip(self.open_dir_btn, "Open the save folder in File Explorer.")
        self.browse_btn = ttk.Button(r5, text="Browse...", command=self._browse_save_dir)
        self.browse_btn.pack(side='right')
        _ToolTip(self.browse_btn, "Choose where sample CSV and companion *_diagnostics.csv / *_metadata.json files are saved.")

    def _create_pid_panel(self, parent, grid_row):
        frame = self._section(parent, grid_row, '3. Heater Zones (Out 1 default, Out 2 -> Out 1 handover optional)')
        self._mode_text(frame, '3. Heater Zones & PID')

        pf = ttk.Frame(frame, style='Card.TFrame')
        pf.grid(row=0, column=0, columnspan=4, sticky='ew', padx=8, pady=3)
        ttk.Label(pf, text="Preset:").pack(side='left')
        self.preset_var = tk.StringVar(value=DEFAULT_CCR_PRESET)
        self.preset_cb = ttk.Combobox(
            pf, textvariable=self.preset_var, state='readonly', font=self.FONT_BASE,
            values=list(CCR_ZONE_PRESETS.keys()), width=42,
        )
        self.preset_cb.pack(side='left', fill='x', expand=True, padx=6)
        self.preset_cb.bind('<<ComboboxSelected>>', lambda e: self._on_preset_selected())

        self.lbl_preset_desc = ttk.Label(
            frame, text=CCR_ZONE_PRESETS[DEFAULT_CCR_PRESET]["desc"],
            style='Muted.TLabel', wraplength=500, justify='left',
        )
        self.lbl_preset_desc.grid(row=1, column=0, columnspan=4, sticky='w', padx=8, pady=(0, 3))

        mf = ttk.Frame(frame, style='Card.TFrame')
        mf.grid(row=2, column=0, columnspan=4, sticky='w', padx=8, pady=2)
        self.pid_mode_var = tk.StringVar(value='zones')
        ttk.Label(mf, text="PID mode:").pack(side='left', padx=(0, 6))
        ttk.Radiobutton(mf, text="Zone table", value='zones',
                        variable=self.pid_mode_var, command=self._on_mode_changed).pack(side='left', padx=(0, 12))
        ttk.Radiobutton(mf, text="Fixed single setting", value='fixed',
                        variable=self.pid_mode_var, command=self._on_mode_changed).pack(side='left')

        # Fixed-mode controls (shown only when 'Fixed single setting' is selected)
        fixed = ttk.LabelFrame(frame, text='Fixed single setting')
        fixed.grid(row=3, column=0, columnspan=4, sticky='ew', padx=6, pady=4)
        self.fixed_frame = fixed
        rf = ttk.Frame(fixed, style='Card.TFrame')
        rf.pack(fill='x', padx=6, pady=3)
        ttk.Label(rf, text="Output:").pack(side='left')
        self.fixed_heater_var = tk.StringVar(value=FIXED_HEATER_LABELS[1])
        self.fixed_heater_cb = ttk.Combobox(
            rf, textvariable=self.fixed_heater_var, font=self.FONT_BASE,
            values=list(FIXED_HEATER_LABELS.values()), state='readonly', width=40,
        )
        self.fixed_heater_cb.pack(side='left', padx=4)
        self.fixed_heater_cb.bind('<<ComboboxSelected>>', lambda e: self._refresh_states())

        self.out_widgets = {}
        for n in (1, 2):
            self.out_widgets[n] = self._create_output_block(fixed, n)

        fb = ttk.Frame(fixed, style='Card.TFrame')
        fb.pack(fill='x', padx=6, pady=(2, 4))
        fb.grid_columnconfigure((0, 1), weight=1)
        self.load_pid_btn = ttk.Button(fb, text="Copy present PID from controller",
                                       command=self._load_present_pid)
        self.load_pid_btn.grid(row=0, column=0, sticky='ew', padx=3)
        self.apply_fixed_btn = ttk.Button(fb, text="Apply live (during run)",
                                          command=self._apply_fixed_live)
        self.apply_fixed_btn.grid(row=0, column=1, sticky='ew', padx=3)

        # Zone table controls (shown only when 'Zone table' is selected)
        zf = ttk.LabelFrame(frame, text='Zone table (MOUT = numeric % or "auto" for bumpless seed)')
        zf.grid(row=4, column=0, columnspan=4, sticky='ew', padx=6, pady=4)
        self.zone_frame = zf

        gen = ttk.Frame(zf, style='Card.TFrame')
        gen.pack(fill='x', padx=6, pady=(3, 2))
        ttk.Label(gen, text="Make").pack(side='left')
        self.zone_segments_var = tk.StringVar(value=str(len(CCR_ZONE_PRESETS[DEFAULT_CCR_PRESET]["zones"])))
        self.zone_seg_spin = ttk.Spinbox(gen, from_=1, to=10, width=3, font=self.FONT_BASE,
                                         textvariable=self.zone_segments_var)
        self.zone_seg_spin.pack(side='left', padx=3)
        ttk.Label(gen, text="equal zones from").pack(side='left')
        self.zone_tmin = self._inline_entry(gen, "4", 5)
        ttk.Label(gen, text="to").pack(side='left')
        self.zone_tmax = self._inline_entry(gen, "350", 5)
        ttk.Label(gen, text="K").pack(side='left')
        self.zone_gen_btn = ttk.Button(gen, text="Generate", command=self._generate_zone_rows)
        self.zone_gen_btn.pack(side='left', padx=4)

        self.zone_table = ttk.Frame(zf, style='Card.TFrame')
        self.zone_table.pack(fill='x', padx=6, pady=3)

        heads = [("Up to K", 0, 1), ("Heaters", 1, 1),
                 ("Output 1 (main)", 2, 5), ("Output 2 (sample)", 7, 5)]
        for text, col, span in heads:
            lbl = ttk.Label(self.zone_table, text=text, style='Bold.TLabel')
            lbl.grid(row=0, column=col, columnspan=span, pady=(0, 1))
        for col, h in enumerate(["P", "I", "D", "MOUT", "Rng"] * 2, start=2):
            ttk.Label(self.zone_table, text=h, style='Muted.TLabel').grid(row=1, column=col)

        self.zone_rows = []
        for z in CCR_ZONE_PRESETS[DEFAULT_CCR_PRESET]["zones"]:
            self._add_zone_row(*z)

        zb = ttk.Frame(zf, style='Card.TFrame')
        zb.pack(fill='x', padx=6, pady=(2, 2))
        zb.grid_columnconfigure((0, 1, 2), weight=1)
        self.zone_add_btn = ttk.Button(zb, text="+ Add zone", command=self._add_default_zone_row)
        self.zone_add_btn.grid(row=0, column=0, sticky='ew', padx=2)
        self.zone_del_btn = ttk.Button(zb, text="- Remove", command=self._remove_zone_row)
        self.zone_del_btn.grid(row=0, column=1, sticky='ew', padx=2)
        self.zone_reset_btn = ttk.Button(zb, text="Reset preset", command=self._on_preset_selected)
        self.zone_reset_btn.grid(row=0, column=2, sticky='ew', padx=2)

        za = ttk.Frame(zf, style='Card.TFrame')
        za.pack(fill='x', padx=6, pady=(0, 4))
        self.zone_apply_btn = ttk.Button(za, text="Apply live", command=self._apply_zone_table)
        self.zone_apply_btn.pack(side='left', padx=2)
        self.lbl_zone_apply_state = ttk.Label(za, text="", style='Muted.TLabel',
                                              wraplength=260, justify='left')
        self.lbl_zone_apply_state.pack(side='left', padx=(8, 2))

        self.lbl_power_legend = ttk.Label(zf, text="", style='Muted.TLabel', justify='left', wraplength=500)
        self.lbl_power_legend.pack(anchor='w', padx=8, pady=(0, 2))
        _ToolTip(self.lbl_power_legend, lambda: self._range_tooltip_text(None))
        self.lbl_zone_status = ttk.Label(zf, text="Active zone: --", style='Bold.TLabel',
                                         foreground=self.CLR_ACCENT_GOLD)
        self.lbl_zone_status.pack(anchor='w', padx=8, pady=(0, 4))

        lim_bar = ttk.Frame(frame, style='Card.TFrame')
        lim_bar.grid(row=5, column=0, columnspan=4, sticky='ew', padx=8, pady=(0, 2))
        self.lbl_out1_limit = ttk.Label(lim_bar, text=OUT1_LIMIT_NOT_READ, style='Bold.TLabel')
        self.lbl_out1_limit.pack(anchor='w')
        self.lbl_out2_limit = ttk.Label(
            lim_bar, text=OUT2_FIXED_LIMIT_TEXT, style='Muted.TLabel',
            wraplength=500, justify='left',
        )
        self.lbl_out2_limit.pack(anchor='w')

        opt_bar = ttk.Frame(frame, style='Card.TFrame')
        opt_bar.grid(row=6, column=0, columnspan=4, sticky='ew', padx=8, pady=(0, 4))
        self.smooth_zone_var = tk.BooleanVar(value=False)
        self.smooth_zone_cb = ttk.Checkbutton(
            opt_bar, text="Keep heater power at a zone change",
            variable=self.smooth_zone_var,
        )
        self.smooth_zone_cb.pack(anchor='w')
        _ToolTip(
            self.smooth_zone_cb,
            "At a zone change on the same output and same range, measure HTR? before and "
            "0.3 s after sending the new PID, shift MOUT to keep the heater power steady, "
            "then ramp MOUT linearly to the new zone's MOUT.",
        )
        self.scale_pid_var = tk.BooleanVar(value=False)
        self.scale_pid_cb = ttk.Checkbutton(
            opt_bar, text="Match P and MOUT to the current limit",
            variable=self.scale_pid_var,
        )
        self.scale_pid_cb.pack(anchor='w')
        _ToolTip(
            self.scale_pid_cb,
            "Scale Out 1 P and MOUT from the 1 A table to the current limit L read back "
            "from LS350 HTRSET? 1 (x 1/L for current display, x 1/L^2 for power display). "
            "I, D, and Out 2 are unchanged; the table on screen does not change.",
        )

    def _create_output_block(self, parent, n):
        w = {}
        box = ttk.Frame(parent, style='Card.TFrame')
        box.pack(fill='x', padx=6, pady=2)
        w['box'] = box
        top = ttk.Frame(box, style='Card.TFrame')
        top.pack(fill='x')
        w['title'] = ttk.Label(top, text=f"Out {n}:", style='Bold.TLabel', width=6)
        w['title'].pack(side='left')
        default_preset = (
            FIXED_PID_PRESET_350
            if n == 1 else "CCR Sample Stage (P=10, I=2, D=0) - Out2 R5"
        )
        w['preset_var'] = tk.StringVar(value=default_preset)
        w['preset'] = ttk.Combobox(
            top, textvariable=w['preset_var'], state='readonly', font=self.FONT_SMALL,
            values=list(PID_PRESETS.keys()) + [PID_CUSTOM], width=40,
        )
        w['preset'].pack(side='left', fill='x', expand=True, padx=4)
        w['preset'].bind('<<ComboboxSelected>>', lambda e, k=n: self._on_fixed_pid_preset(k))

        bot = ttk.Frame(box, style='Card.TFrame')
        bot.pack(fill='x', pady=(2, 1))
        ttk.Label(bot, text="", width=6).pack(side='left')
        default_p = PID_PRESETS[default_preset]
        default_mout = FIXED_MOUT_DEFAULT_350 if n == 1 else 0.0
        for key, label, val, width in (
            ('p', 'P', default_p[0], 5), ('i', 'I', default_p[1], 5),
            ('d', 'D', default_p[2], 4), ('mout', 'MOUT%', default_mout, 5),
        ):
            ttk.Label(bot, text=label).pack(side='left', padx=(4, 1))
            e = ttk.Entry(bot, width=width, font=self.FONT_TABLE, justify='center')
            e.insert(0, f"{val:g}")
            e.pack(side='left')
            w[key] = e
        w['mout_from_program'] = True
        w['mout_program_text'] = f"{default_mout:g}"
        w['pid_typed'] = False
        w['mout'].bind('<KeyRelease>', lambda e, k=n: self._on_fixed_mout_edited(k, e))
        w['mout'].bind('<<Paste>>', lambda e, k=n: self._on_fixed_mout_edited(k, e))
        w['mout'].bind('<<Cut>>', lambda e, k=n: self._on_fixed_mout_edited(k, e))
        for key in ('p', 'i', 'd'):
            w[key].bind('<KeyRelease>', lambda e, k=n: self._on_fixed_pid_edited(k, e))
            for seq in ('<<Paste>>', '<<Cut>>'):
                w[key].bind(seq, lambda e, k=n: self.out_widgets[k].update(pid_typed=True))
        ttk.Label(bot, text="Rng").pack(side='left', padx=(6, 2))
        w['range_var'] = tk.StringVar(value="5")
        w['range'] = ttk.Combobox(bot, textvariable=w['range_var'], state='readonly',
                                  font=self.FONT_SMALL, width=19)
        w['range'].pack(side='left')
        _ToolTip(w['range'], lambda k=n: self._range_tooltip_text(k))
        return w

    def _create_heater_setup_panel(self, parent, grid_row):
        outer = ttk.Frame(parent)
        outer.grid(row=grid_row, column=0, sticky='new', pady=(4, 2), padx=8)
        outer.grid_columnconfigure(0, weight=1)
        self._htr_expanded = False
        self.htr_toggle_btn = ttk.Button(
            outer, text="▸ 4. Heater Setup (25 ohm CCR default, optional — click to expand)",
            command=self._toggle_heater_panel,
        )
        self.htr_toggle_btn.grid(row=0, column=0, sticky='ew')
        _ToolTip(self.htr_toggle_btn, "Optional LS350 Output 1 current limit (HTRSET 1) and display settings. The program assumes a 25 ohm load on both CCR heaters.")
        frame = ttk.LabelFrame(outer, text='Heater Setup (25 ohm CCR default)')
        frame.grid_columnconfigure(3, weight=1)
        self.htr_panel_frame = frame
        r0 = ttk.Frame(frame, style='Card.TFrame')
        r0.grid(row=0, column=0, columnspan=4, sticky='w', padx=8, pady=3)
        self.htr_edit_var = tk.BooleanVar(value=False)
        self.htr_edit_cb = ttk.Checkbutton(r0, text="Change Out 1 current limit",
                                           variable=self.htr_edit_var, command=self._refresh_states)
        self.htr_edit_cb.pack(side='left')
        _ToolTip(self.htr_edit_cb, "When ticked, writes the chosen Out 1 current limit (HTRSET 1) with both heaters off and checks the read-back before heating. When unticked, HTRSET 1 is never written. This limit stays in the LS350 after the run, also for other programs.")
        ttk.Label(r0, text="Heaters: Out 1 and Out 2 fixed at 25 ohm",
                  style='Muted.TLabel').pack(side='left', padx=(14, 2))

        r1 = ttk.Frame(frame, style='Card.TFrame')
        r1.grid(row=1, column=0, columnspan=4, sticky='w', padx=8, pady=3)
        ttk.Label(r1, text="Max current:").pack(side='left')
        self.htr_cur_var = tk.StringVar(value="1 A")
        self.htr_cur_cb = ttk.Combobox(
            r1, textvariable=self.htr_cur_var, state='readonly', font=self.FONT_SMALL,
            values=list(OUT1_CURRENT_CHOICES), width=8,
        )
        self.htr_cur_cb.pack(side='left', padx=4)
        ttk.Label(r1, text="User current (A):").pack(side='left', padx=(4, 0))
        self.htr_user_entry = self._inline_entry(r1, "1.0", 5)
        self.htr_user_entry.bind('<KeyRelease>', lambda e: self._refresh_heater_preview())
        ttk.Label(r1, text="Disp:").pack(side='left', padx=(6, 0))
        self.htr_disp_var = tk.StringVar(value="Current")
        self.htr_disp_cb = ttk.Combobox(r1, textvariable=self.htr_disp_var, state='readonly',
                                        font=self.FONT_SMALL, values=["Current", "Power"], width=8)
        self.htr_disp_cb.pack(side='left', padx=4)
        for wdg in (self.htr_cur_cb, self.htr_disp_cb):
            wdg.bind('<<ComboboxSelected>>', lambda e: self._refresh_states())

        r1b = ttk.Frame(frame, style='Card.TFrame')
        r1b.grid(row=2, column=0, columnspan=4, sticky='w', padx=8, pady=2)
        ttk.Label(r1b, text="Heater rated for (W):").pack(side='left')
        self.htr_rated_entry = self._inline_entry(r1b, "", 7)
        self.htr_rated_entry.bind('<KeyRelease>', lambda e: self._refresh_heater_preview())
        _ToolTip(self.htr_rated_entry, "Optional Out 1 heater rating in watts. Checked before connecting when changing the limit, and also checked against the LS350 read-back at Start even with the box off (and before Send HTRSET 1).")
        self.lbl_htr_out2_note = ttk.Label(
            r1b, text=OUT2_FIXED_LIMIT_TEXT, style='Muted.TLabel',
            wraplength=300, justify='left',
        )
        self.lbl_htr_out2_note.pack(side='left', padx=(12, 2))

        self.lbl_htr_preview = ttk.Label(frame, text="", style='Muted.TLabel')
        self.lbl_htr_preview.grid(row=3, column=0, columnspan=4, sticky='w', padx=8, pady=2)

        hb = ttk.Frame(frame, style='Card.TFrame')
        hb.grid(row=4, column=0, columnspan=4, sticky='ew', padx=6, pady=(2, 6))
        hb.grid_columnconfigure((0, 1), weight=1)
        self.htr_read_btn = ttk.Button(hb, text="Read HTRSET", command=self._read_heater_setup)
        self._mode_text(self.htr_read_btn, "Read heater setup")
        self.htr_read_btn.grid(row=0, column=0, sticky='ew', padx=3)
        self.htr_send_btn = ttk.Button(hb, text="Send HTRSET 1", command=self._send_heater_setup)
        self.htr_send_btn.grid(row=0, column=1, sticky='ew', padx=3)

    def _create_sensor_panel(self, parent, grid_row):
        outer = ttk.Frame(parent)
        outer.grid(row=grid_row, column=0, sticky='new', pady=(2, 6), padx=8)
        outer.grid_columnconfigure(0, weight=1)
        self._sens_expanded = False
        self.sens_toggle_btn = ttk.Button(
            outer, text="▸ 5. LS350 Sensor Input & Front Display (optional — click to expand)",
            command=self._toggle_sensor_panel,
        )
        self.sens_toggle_btn.grid(row=0, column=0, sticky='ew')
        _ToolTip(self.sens_toggle_btn, "Optional setup to read/change LS350 sensor type, calibration curve (INCRV), or front display.")
        frame = ttk.LabelFrame(outer, text='LS350 Sensor Input & Front Display')
        frame.grid_columnconfigure(3, weight=1)
        self.sens_panel_frame = frame
        B = LS350Control
        self.sensor_edit_var = tk.BooleanVar(value=False)
        self.sensor_edit_cb = ttk.Checkbutton(
            frame, text="Allow editing LS350 sensor input / curve / display (locked during run)",
            variable=self.sensor_edit_var, command=self._refresh_states,
        )
        self.sensor_edit_cb.grid(row=0, column=0, columnspan=4, sticky='w', padx=8, pady=(4, 2))

        r1 = ttk.Frame(frame, style='Card.TFrame')
        r1.grid(row=1, column=0, columnspan=4, sticky='ew', padx=8, pady=2)
        ttk.Label(r1, text="Input:").pack(side='left')
        self.sens_input_var = tk.StringVar(value='A')
        self.sens_input_cb = ttk.Combobox(r1, textvariable=self.sens_input_var, state='readonly',
                                          font=self.FONT_SMALL, values=['A', 'B', 'C', 'D'], width=4)
        self.sens_input_cb.pack(side='left', padx=4)
        self.sens_input_cb.bind('<<ComboboxSelected>>', lambda e: self._refresh_states())
        ttk.Label(r1, text="Type:").pack(side='left', padx=(6, 0))
        self.sens_type_var = tk.StringVar(value=B.SENSOR_TYPES[1])
        self.sens_type_cb = ttk.Combobox(r1, textvariable=self.sens_type_var, state='readonly',
                                         font=self.FONT_SMALL, values=list(B.SENSOR_TYPES.values()), width=22)
        self.sens_type_cb.pack(side='left', padx=4)
        self.sens_type_cb.bind('<<ComboboxSelected>>', lambda e: self._on_sensor_type())
        ttk.Label(r1, text="Units:").pack(side='left', padx=(6, 0))
        self.sens_units_var = tk.StringVar(value=B.UNITS[1])
        self.sens_units_cb = ttk.Combobox(r1, textvariable=self.sens_units_var, state='readonly',
                                          font=self.FONT_SMALL, values=list(B.UNITS.values()), width=11)
        self.sens_units_cb.pack(side='left', padx=4)

        r2 = ttk.Frame(frame, style='Card.TFrame')
        r2.grid(row=2, column=0, columnspan=4, sticky='ew', padx=8, pady=2)
        ttk.Label(r2, text="Curve:").pack(side='left')
        self.sens_curve_var = tk.StringVar(value=CURVE_KEEP)
        self.sens_curve_cb = ttk.Combobox(r2, textvariable=self.sens_curve_var, state='readonly',
                                          font=self.FONT_SMALL, values=[CURVE_KEEP], width=30)
        self.sens_curve_cb.pack(side='left', fill='x', expand=True, padx=4)
        self.curve_list_btn = ttk.Button(r2, text="Read curves", command=self._read_curve_list)
        self.curve_list_btn.pack(side='left', padx=2)
        self.curve_all_var = tk.BooleanVar(value=False)
        self.curve_all_cb = ttk.Checkbutton(r2, text="All", variable=self.curve_all_var,
                                            command=self._refresh_curve_choices)
        self.curve_all_cb.pack(side='left', padx=2)

        r3 = ttk.Frame(frame, style='Card.TFrame')
        r3.grid(row=3, column=0, columnspan=4, sticky='w', padx=8, pady=2)
        ttk.Label(r3, text="Auto:").pack(side='left')
        self.sens_auto_var = tk.StringVar(value="Off")
        self.sens_auto_cb = ttk.Combobox(r3, textvariable=self.sens_auto_var, state='readonly',
                                         font=self.FONT_SMALL, values=["Off", "On"], width=4)
        self.sens_auto_cb.pack(side='left', padx=3)
        self.sens_auto_cb.bind('<<ComboboxSelected>>', lambda e: self._refresh_states())
        ttk.Label(r3, text="Range:").pack(side='left', padx=(4, 0))
        self.sens_range_var = tk.StringVar(value=B.INPUT_RANGES[1][0])
        self.sens_range_cb = ttk.Combobox(r3, textvariable=self.sens_range_var, state='readonly',
                                          font=self.FONT_SMALL, values=B.INPUT_RANGES[1], width=18)
        self.sens_range_cb.pack(side='left', padx=3)
        ttk.Label(r3, text="Rev:").pack(side='left', padx=(4, 0))
        self.sens_comp_var = tk.StringVar(value="Off")
        self.sens_comp_cb = ttk.Combobox(r3, textvariable=self.sens_comp_var, state='readonly',
                                         font=self.FONT_SMALL, values=["Off", "On"], width=4)
        self.sens_comp_cb.pack(side='left', padx=3)
        ttk.Label(r3, text="Exc:").pack(side='left', padx=(4, 0))
        self.sens_exc_var = tk.StringVar(value=B.EXCITATION[1])
        self.sens_exc_cb = ttk.Combobox(r3, textvariable=self.sens_exc_var, state='readonly',
                                        font=self.FONT_SMALL, values=list(B.EXCITATION.values()), width=6)
        self.sens_exc_cb.pack(side='left', padx=3)

        sb = ttk.Frame(frame, style='Card.TFrame')
        sb.grid(row=4, column=0, columnspan=4, sticky='ew', padx=6, pady=(2, 4))
        sb.grid_columnconfigure((0, 1), weight=1)
        self.sens_read_btn = ttk.Button(sb, text="Read input", command=self._read_sensor)
        self.sens_read_btn.grid(row=0, column=0, sticky='ew', padx=3)
        self.sens_send_btn = ttk.Button(sb, text="Send input (INTYPE/INCRV)", command=self._send_sensor)
        self.sens_send_btn.grid(row=0, column=1, sticky='ew', padx=3)

        r5 = ttk.Frame(frame, style='Card.TFrame')
        r5.grid(row=5, column=0, columnspan=4, sticky='w', padx=8, pady=(2, 4))
        ttk.Label(r5, text="Front Display:").pack(side='left')
        self.disp_mode_var = tk.StringVar(value=B.DISPLAY_MODES[0])
        self.disp_mode_cb = ttk.Combobox(r5, textvariable=self.disp_mode_var, state='readonly',
                                         font=self.FONT_SMALL, values=list(B.DISPLAY_MODES.values()), width=12)
        self.disp_mode_cb.pack(side='left', padx=4)
        self.disp_read_btn = ttk.Button(r5, text="Read display", command=self._read_display)
        self.disp_read_btn.pack(side='left', padx=3)
        self.disp_send_btn = ttk.Button(r5, text="Send display", command=self._send_display)
        self.disp_send_btn.pack(side='left', padx=3)

    def _make_metric_card(self, parent, row, col, title, fg=None, columnspan=1):
        card = tk.Frame(parent, bg=self.CLR_CARD_BG,
                        highlightbackground=self.CLR_CARD_BORDER, highlightthickness=1)
        card.grid(row=row, column=col, columnspan=columnspan, sticky='nsew', padx=2, pady=2)
        tl = tk.Label(card, text=title.upper(), bg=self.CLR_CARD_BG, fg=self.CLR_MUTED,
                      font=self.FONT_CAPTION, anchor='w')
        tl.pack(fill='x', padx=6, pady=(2, 0))
        vl = tk.Label(card, text="--", bg=self.CLR_CARD_BG, fg=fg or self.CLR_TEXT_DARK,
                      font=(self.FONT_T_CARD if title in ("LS340 A", "LS340 B")
                            else ('Segoe UI', 11, 'bold')),
                      justify='left', anchor='w')
        vl.pack(fill='x', padx=6, pady=(0, 3))
        return tl, vl

    def _populate_right_panel(self, panel):
        panel.grid_rowconfigure(2, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        status_frame = tk.Frame(panel, bg=self.CLR_FRAME_BG,
                                highlightbackground=self.CLR_CARD_BORDER, highlightthickness=1)
        status_frame.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        status_frame.grid_columnconfigure(0, weight=1)
        self.lbl_status = tk.Label(
            status_frame, text="READY: CONNECT OR START CCR RAMP",
            font=('Segoe UI', 13, 'bold'), bg=self.CLR_FRAME_BG,
            fg=self.CLR_TEXT_DARK, pady=6, padx=10, anchor='w',
        )
        self.lbl_status.grid(row=0, column=0, sticky='ew')
        self.lbl_current_temp = tk.Label(
            status_frame, text="--- K", font=self.FONT_T_LIVE,
            bg=self.CLR_FRAME_BG, fg=self.CLR_OUT1_TERRA, padx=14,
        )
        self.lbl_current_temp.grid(row=0, column=1, sticky='e')
        self._build_primary_selector(status_frame)

        strip = tk.Frame(panel, bg=self.CLR_BG_DARK)
        strip.grid(row=1, column=0, sticky='ew', pady=(0, 4))
        for col in range(4):
            strip.grid_columnconfigure(col, weight=1, uniform='cards')
        self.present = {}
        self.present_titles = {}
        card_defs = (
            ("Setpoint", self.CLR_TEXT_DARK, 0, 0, 1),
            ("Output 1", self.CLR_OUT1_TERRA, 0, 1, 1),
            ("Output 2", self.CLR_OUT2_BLUE, 0, 2, 1),
            ("Zone", self.CLR_ACCENT_GOLD, 0, 3, 1),
            ("PID", self.CLR_TEXT_DARK, 1, 0, 1),
            ("LS340 A", self.CLR_LS340_A, 1, 1, 1),
            ("LS340 B", self.CLR_LS340_B, 1, 2, 2),
        )
        for key, color, r, c, cspan in card_defs:
            tl, vl = self._make_metric_card(strip, r, c, key, fg=color, columnspan=cspan)
            self.present_titles[key] = tl
            self.present[key] = vl

        container = ttk.LabelFrame(panel, text='Live CCR Temperature & Dual-Heater Output')
        self._mode_text(container, 'Live CCR Temperature & Heater Output')
        container.grid(row=2, column=0, sticky='nsew')

        top_bar = ttk.Frame(container, style='PlotBar.TFrame')
        top_bar.pack(side='top', fill='x', padx=4, pady=(2, 0))
        self.heater_unit_var = tk.StringVar(value='pct')
        ttk.Label(top_bar, text="Heater axis:", background=self.CLR_GRAPH_BG,
                  font=self.FONT_SMALL).pack(side='left', padx=(4, 2))
        ttk.Radiobutton(top_bar, text="%", value='pct', variable=self.heater_unit_var,
                        style='Plot.TRadiobutton', command=self._update_plot).pack(side='left', padx=2)
        ttk.Radiobutton(top_bar, text="Watts", value='watts', variable=self.heater_unit_var,
                        style='Plot.TRadiobutton', command=self._update_plot).pack(side='left', padx=2)
        self.show_ls340_plot_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            top_bar, text="Plot LS340 A & B", variable=self.show_ls340_plot_var,
            style='Plot.TCheckbutton', command=self._update_plot,
        ).pack(side='right', padx=6)

        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG, layout='constrained')
        self.ax_temp = self.figure.add_subplot(211, facecolor=self.CLR_AXES_BG)
        self.ax_heater = self.figure.add_subplot(212, sharex=self.ax_temp, facecolor=self.CLR_AXES_BG)
        for ax in (self.ax_temp, self.ax_heater):
            ax.spines['top'].set_visible(False)
            ax.spines['right'].set_visible(False)
            ax.spines['left'].set_color('#9E9185')
            ax.spines['bottom'].set_color('#9E9185')
            ax.grid(True, linestyle='--', color='#D6CBC0', alpha=0.8)

        self.line_setp = self.ax_temp.plot([], [], color='#4D8B31',
                                           linestyle='--', linewidth=1.3, label='Setpoint')[0]
        self.line_temp = self.ax_temp.plot([], [], color=self.CLR_OUT1_TERRA, marker='o',
                                           markersize=2.5, linewidth=1.6, label='LS350 Sample')[0]
        self.line_340a = self.ax_temp.plot([], [], color=self.CLR_LS340_A,
                                           linestyle='-', linewidth=1.2, label='LS340 A')[0]
        self.line_340b = self.ax_temp.plot([], [], color=self.CLR_LS340_B,
                                           linestyle='-', linewidth=1.2, label='LS340 B')[0]
        self.ax_temp.set_ylabel("Temperature (K)")
        self.ax_temp.tick_params(axis='x', which='both', bottom=False, top=False, labelbottom=False)

        self.line_heater1 = self.ax_heater.plot([], [], color=self.CLR_OUT1_TERRA,
                                                linewidth=1.5, label='Out 1 (Main)')[0]
        self.line_heater2 = self.ax_heater.plot([], [], color=self.CLR_OUT2_BLUE,
                                                linewidth=1.5, label='Out 2 (Sample)')[0]
        self.ax_heater.set_xlabel("Time (s)")
        self.ax_heater.set_ylabel("Heater (%)")
        self.ax_heater.legend(loc='best', fontsize=9, frameon=True, facecolor=self.CLR_GRAPH_BG)
        self._refresh_plot_legend()

        # Pack toolbar BEFORE canvas so it is always visible and styled cleanly
        toolbar_frame = tk.Frame(container, bg=self.CLR_GRAPH_BG)
        toolbar_frame.pack(side='bottom', fill='x', padx=4, pady=(0, 2))
        self.canvas = FigureCanvasTkAgg(self.figure, container)
        self.canvas.get_tk_widget().pack(side='top', fill='both', expand=True, padx=4, pady=(2, 0))
        self.toolbar = NavigationToolbar2Tk(self.canvas, toolbar_frame)
        self._style_toolbar(self.toolbar)
        self.toolbar.update()

        cframe = ttk.LabelFrame(panel, text='Console')
        cframe.grid(row=3, column=0, sticky='nsew', pady=(4, 0))
        cframe.grid_columnconfigure(0, weight=1)
        self.console = scrolledtext.ScrolledText(
            cframe, state='disabled', bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE, wrap='word', borderwidth=0, height=5,
        )
        self.console.grid(row=0, column=0, sticky='nsew', padx=5, pady=4)
        self.console.tag_config('err', foreground='#9E2A2B')
        self.console.tag_config('warn', foreground='#9A5B13')
        self.console.tag_config('event', foreground='#1E558C')
        self.console.tag_config('ok', foreground='#2D6A4F')
        ttk.Button(cframe, text="Clear", style='Small.TButton',
                   command=self._clear_console).grid(row=0, column=1, sticky='ne', padx=(0, 5), pady=4)
        self.log("CCR Heating ready. Scan & Identify VISA, confirm LS340 A/B labels, then Start.")

    # ------------------------------------------------------- UI state & helpers

    @staticmethod
    def _set_state(widget, enabled, readonly_when_on=False):
        try:
            widget.config(state=('readonly' if readonly_when_on else 'normal') if enabled else 'disabled')
        except Exception:
            pass

    def _style_toolbar(self, tb):
        try:
            tb.config(background=self.CLR_GRAPH_BG)
            for child in tb.winfo_children():
                try:
                    child.config(background=self.CLR_GRAPH_BG)
                except Exception:
                    pass
        except Exception:
            pass

    def _clear_console(self):
        self.console.config(state='normal')
        self.console.delete('1.0', 'end')
        self.console.config(state='disabled')

    def _swap_ls340_labels(self):
        a = self.ls340_label_a.get()
        b = self.ls340_label_b.get()
        self.ls340_label_a.delete(0, 'end')
        self.ls340_label_a.insert(0, b)
        self.ls340_label_b.delete(0, 'end')
        self.ls340_label_b.insert(0, a)
        self._refresh_channel_titles()

    def _refresh_channel_titles(self):
        if not self._ui_ready:
            return
        la = self.ls340_label_a.get().strip() or "Ch A"
        lb = self.ls340_label_b.get().strip() or "Ch B"
        self.present_titles["LS340 A"].config(text=f"LS340 A ({la[:12]})".upper())
        self.present_titles["LS340 B"].config(text=f"LS340 B ({lb[:12]})".upper())
        self._render_temp_display()
        self.line_340a.set_label(f"LS340 A ({la[:14]})")
        self.line_340b.set_label(f"LS340 B ({lb[:14]})")
        self._refresh_plot_legend()

    def _refresh_plot_legend(self):
        if not hasattr(self, 'ax_temp'):
            return
        handles = [self.line_setp, self.line_temp]
        if self.show_ls340_plot_var.get() and (self.ls340.is_requested or not self.ls350.is_connected):
            handles.extend([self.line_340a, self.line_340b])
        self.ax_temp.legend(handles=handles, loc='best', fontsize=9,
                            frameon=True, facecolor=self.CLR_GRAPH_BG)
        if hasattr(self, 'canvas'):
            self.canvas.draw_idle()

    def _out_full_power(self, n):
        if self.heat_dev == "LS340":
            return self.heater_cfg['full_w'] if n == 1 else 0.0
        if n == 1:
            c = self.heater_cfg
            return out1_full_power(c['resistance'], c['max_current'], c['user_current'])
        return out2_full_power(OUT2_DEFAULT_RESISTANCE)

    def _heater_watts(self, htr, rng):
        """Heater1_W / Heater2_W for the diagnostics row, from the cached HTRSET (no query)."""
        try:
            disp = self._display_flags()
            return [watts_from_output(htr[n], range_power(rng[n], self._out_full_power(n)),
                                      display_is_power=disp[n - 1]) for n in (1, 2)]
        except Exception:
            return None

    def _display_flags(self):
        return (self.heater_cfg['display'] == 2, self.heater_cfg.get('display2', 1) == 2)

    def _fixed_heater_code(self):
        if self.heater_only:
            return self.heater_only
        label = self.fixed_heater_var.get()
        return next((k for k, v in FIXED_HEATER_LABELS.items() if v == label), 1)

    def _update_heater_pill(self, rng):
        if not self.is_running:
            self.lbl_heater_pill.config(text="IDLE / HEATERS OFF", bg=self.CLR_MUTED)
            return
        r1, r2 = rng.get(1, 0), rng.get(2, 0)
        if r2 > 0 and r1 == 0:
            p2 = format_power(range_power(r2, self._out_full_power(2)))
            self.lbl_heater_pill.config(text=f"ACTIVE: OUT 2 R{r2} ({p2})", bg=self.CLR_OUT2_BLUE)
        elif r1 > 0 and r2 == 0:
            p1 = format_power(range_power(r1, self._out_full_power(1)))
            name = "LOOP 1" if self.heat_dev == "LS340" else "OUT 1"
            self.lbl_heater_pill.config(text=f"ACTIVE: {name} R{r1} ({p1})", bg=self.CLR_OUT1_TERRA)
        elif r1 > 0 and r2 > 0:
            self.lbl_heater_pill.config(text=f"ACTIVE: BOTH (O1 R{r1} + O2 R{r2})", bg='#7A4996')
        else:
            self.lbl_heater_pill.config(text="RUNNING / HEATERS R0", bg=self.CLR_MUTED)

    def _refresh_states(self):
        if not self._ui_ready:
            return
        connected = self.ls350.is_connected
        running = self.is_running
        idle = not running
        fixed = self.pid_mode_var.get() == 'fixed'

        is350 = self.heat_dev == "LS350"
        for cb in (self.ctrl_mode_cb, self.heater_sel_cb):
            self._set_state(cb, idle and not self._idn_busy
                            and (cb is self.heater_sel_cb or not connected), readonly_when_on=True)
        self._set_state(self.ls350_cb, is350 and idle and not connected, readonly_when_on=True)
        self._set_state(self.ls340_cb, idle and not connected and self.use_ls340_var.get(), readonly_when_on=True)
        self._set_state(self.use_ls340_cb, is350 and idle and not connected and not self._idn_busy)
        ls340_labels_on = idle and self.use_ls340_var.get()
        for w in (self.ls340_label_a, self.ls340_label_b, self.swap_ab_btn):
            self._set_state(w, ls340_labels_on)
        self._set_state(self.input_cb, idle, readonly_when_on=True)
        for b in (self.scan_btn, self.identify_btn):
            self._set_state(b, idle and not connected and not self._idn_busy)
        for b_n in ('btn_visa_scanner', 'btn_gpib'):
            bw = getattr(self, b_n, None)
            if bw is not None:
                self._set_state(bw, idle and not connected and not self._idn_busy)
        self._set_state(self.connect_btn, idle and not self._idn_busy)
        self.connect_btn.config(text="Disconnect" if connected else "Connect")

        for e in self.entries.values():
            self._set_state(e, idle)
        self._set_state(self.rate_cap_cb, idle)
        self._set_state(self.dynamic_rate_cb, is350 and idle)
        self._set_state(self.rate_table_entry, idle and (self.rate_cap_var.get() or (is350 and self.dynamic_rate_var.get())))
        self._set_state(self.tlimit_cb, is350 and idle)
        self._set_state(self.lag_guard_cb, idle)
        self._set_state(self.ls340_off_cb, is350 and idle and self.use_ls340_var.get())
        for cb in (self.htr_edit_cb, self.sensor_edit_cb, self.curve_all_cb):
            self._set_state(cb, is350 and idle)
        self._set_state(self.hold_stop_rb, idle)
        self._set_state(self.hold_keep_rb, idle)
        self._set_state(self.browse_btn, idle)
        self._set_state(self.start_button, idle and not self._idn_busy)
        self._set_state(self.stop_button, running or getattr(self, '_heater_off_unconfirmed', False))

        # Show only the active PID mode frame to keep the panel clean and scannable
        if fixed:
            self.zone_frame.grid_remove()
            self.fixed_frame.grid()
        else:
            self.fixed_frame.grid_remove()
            self.zone_frame.grid()

        self._set_state(self.preset_cb, idle, readonly_when_on=True)
        used = HEATER_OUTPUTS[self._fixed_heater_code()]
        self._set_state(self.fixed_heater_cb, fixed and idle and not self.heater_only, readonly_when_on=True)
        for n, w in self.out_widgets.items():
            on = fixed and (n in used) and (not running or n in self.run_outputs)
            custom = w['preset_var'].get() == PID_CUSTOM
            self._set_state(w['preset'], on, readonly_when_on=True)
            for key in ('p', 'i', 'd'):
                self._set_state(w[key], on and custom)
            self._set_state(w['mout'], on)
            self._set_state(w['range'], on, readonly_when_on=True)
        self._set_state(self.load_pid_btn, fixed and connected)
        self._set_state(self.apply_fixed_btn, fixed and running)

        for b in (self.zone_seg_spin, self.zone_tmin, self.zone_tmax, self.zone_gen_btn,
                  self.zone_reset_btn):
            self._set_state(b, not fixed and idle)
        self._set_state(self.zone_add_btn, not fixed)
        self._set_state(self.zone_del_btn, not fixed and len(self.zone_rows) > 1)
        self._set_state(self.zone_apply_btn, not fixed and running)
        self._set_state(self.smooth_zone_cb, not fixed and idle)
        self._set_state(self.scale_pid_cb, idle and is350)
        for row in self.zone_rows:
            self._refresh_zone_row(row, enabled=not fixed)
        self._refresh_zone_dirty()

        edit_htr = self.htr_edit_var.get() and idle and is350
        self._set_state(self.htr_cur_cb, edit_htr, readonly_when_on=True)
        self._set_state(self.htr_user_entry, edit_htr and self.htr_cur_var.get() == "User")
        self._set_state(self.htr_rated_entry, idle and is350)
        self._set_state(self.htr_disp_cb, edit_htr, readonly_when_on=True)
        self._set_state(self.htr_read_btn, connected and idle)
        self._set_state(self.htr_send_btn, connected and edit_htr and self.heater_cfg['known'])
        if is350:
            self.lbl_out2_limit.config(text=OUT2_FIXED_LIMIT_TEXT)
            self.lbl_out2_limit.pack(anchor='w')
            self.lbl_htr_out2_note.config(text=OUT2_FIXED_LIMIT_TEXT)
            self.lbl_htr_out2_note.pack(side='left', padx=(12, 2))
        else:
            self.lbl_out2_limit.config(text="")
            self.lbl_out2_limit.pack_forget()
            self.lbl_htr_out2_note.config(text="")
            self.lbl_htr_out2_note.pack_forget()

        # Section 5: sensor & front display (locked during run)
        edit_s = self.sensor_edit_var.get() and idle and is350
        stype = self._sensor_type_code()
        auto_on = self.sens_auto_var.get() == "On" and stype in (2, 3)
        self._set_state(self.sens_input_cb, edit_s, readonly_when_on=True)
        self._set_state(self.sens_type_cb, edit_s, readonly_when_on=True)
        self._set_state(self.sens_units_cb, edit_s and stype != 0, readonly_when_on=True)
        self._set_state(self.sens_curve_cb, edit_s and stype != 0, readonly_when_on=True)
        self._set_state(self.sens_auto_cb, edit_s and stype in (2, 3), readonly_when_on=True)
        self._set_state(self.sens_range_cb, edit_s and stype not in (0, 4) and not auto_on,
                        readonly_when_on=True)
        self._set_state(self.sens_comp_cb, edit_s and stype in (2, 3, 4, 5), readonly_when_on=True)
        self._set_state(self.sens_exc_cb, edit_s and stype == 3, readonly_when_on=True)
        self._set_state(self.curve_list_btn, connected and idle and is350)
        self._set_state(self.sens_read_btn, connected and idle and is350)
        self._set_state(self.sens_send_btn, connected and edit_s
                        and self.sensor_read_input == self.sens_input_var.get())
        self._set_state(self.disp_mode_cb, edit_s, readonly_when_on=True)
        self._set_state(self.disp_read_btn, connected and idle and is350)
        self._set_state(self.disp_send_btn, connected and edit_s and self.display_read_ok)

        self._refresh_out1_limit_label()
        self._refresh_heater_preview()
        self._refresh_rate_hint()
        self._refresh_channel_titles()

    def _on_mode_changed(self):
        if self.is_running:
            if self.pid_mode_var.get() == 'zones':
                if self._apply_zone_table():
                    self.params['mode'] = 'zones'
                    self.log("Zones enabled: PID/range follow measured temperature from next sample.")
                else:
                    self.pid_mode_var.set('fixed')
            else:
                self.params['mode'] = 'fixed'
                self.log("Zones paused: PID/range stay as they are until you press Apply live.")
        self._refresh_states()

    def _toggle_heater_panel(self):
        self._htr_expanded = not self._htr_expanded
        if self._htr_expanded:
            self.htr_panel_frame.grid(row=1, column=0, sticky='ew', pady=(2, 0))
            self.htr_toggle_btn.config(text="▾ 4. Heater Setup (25 ohm CCR default, optional — click to hide)")
        else:
            self.htr_panel_frame.grid_remove()
            self.htr_toggle_btn.config(text="▸ 4. Heater Setup (25 ohm CCR default, optional — click to expand)")

    def _toggle_sensor_panel(self):
        self._sens_expanded = not self._sens_expanded
        if self._sens_expanded:
            self.sens_panel_frame.grid(row=1, column=0, sticky='ew', pady=(2, 0))
            self.sens_toggle_btn.config(text="▾ 5. LS350 Sensor Input & Front Display (optional — click to hide)")
        else:
            self.sens_panel_frame.grid_remove()
            self.sens_toggle_btn.config(text="▸ 5. LS350 Sensor Input & Front Display (optional — click to expand)")

    def _open_save_dir(self):
        out_dir = self.save_dir or os.path.join(os.getcwd(), "data")
        os.makedirs(out_dir, exist_ok=True)
        try:
            if hasattr(os, 'startfile'):
                os.startfile(out_dir)
            else:
                self.log(f"Save folder: {out_dir}")
        except Exception as e:
            self.log(f"Could not open folder: {e}")

    def _refresh_rate_hint(self):
        if not self._ui_ready:
            return
        try:
            target = float(self.entries['target'].get())
            rate = float(self.entries['rate'].get())
        except (ValueError, tk.TclError):
            self.lbl_rate_hint.config(text="")
            return
        parts = []
        eff_rate = rate
        by_table = self.dynamic_rate_var.get() and self.heat_dev == "LS350"
        try:
            caps, default = parse_rate_table(self.rate_table_entry.get())
            coldest = target
            cur_t = None
            try:
                v350 = float(self.__dict__.get('_temp_disp', {})['350'][0])
                if not math.isfinite(v350):
                    raise ValueError("no LS350 reading yet")
                cur_t = v350   # LS350 value, not the (selectable) big readout
                coldest = min(target, cur_t)
            except (ValueError, IndexError, KeyError, TypeError):
                pass
            cap = rate_cap_for(coldest, caps, default)
            if by_table:
                parts.append("Rate follows T table.")
            elif rate > cap and self.rate_cap_var.get():
                eff_rate = cap
                parts.append(f"Rate capped to {cap:g} K/min (coldest {coldest:.1f} K).")
            if cur_t is not None and eff_rate > 0:
                mins = abs(target - cur_t) / eff_rate
                if by_table:                      # add up the time in each row of the table
                    mins, (low, high) = 0.0, sorted((cur_t, target))
                    for bound, cap_k in (*caps, (math.inf, default)):
                        top = min(high, bound)
                        if top > low:
                            mins += (top - low) / min(rate, cap_k)
                            low = top
                hrs, rem = divmod(int(round(mins)), 60)
                dur = f"{hrs}h {rem:02d}m" if hrs else f"{rem} min"
                parts.append(f"Est. ramp: ~{dur} ({cur_t:.1f} -> {target:g} K @ "
                             + ("rate table)" if by_table else f"{eff_rate:g} K/min)"))
        except ValueError as e:
            if self.rate_cap_var.get() or (self.dynamic_rate_var.get() and self.heat_dev == "LS350"):
                parts.append(f"Rate table error: {e}")
        self.lbl_rate_hint.config(text="  ".join(parts))

    def _watts_known(self, n):
        """False when the limit of this heater was read once and is no longer known."""
        return n == 2 or bool(self.heater_cfg.get('known')) or not self._limit_lost

    def _range_text(self, n, code):
        label = range_label(code, self._out_full_power(n))
        return label if self._watts_known(n) else label.split(" (")[0]

    def _range_tooltip_text(self, output=None):
        if self.heat_dev == "LS340":
            if output == 2:
                return ""
            if not self.heater_cfg.get('known'):
                return "Loop 1: not read yet"
            return "\n  ".join(["Loop 1 ranges (LS340 read-back):"]
                                + ls340_range_texts(self.heater_cfg.get('amps', 0.0), self.heater_cfg.get('ohm', 25.0)))
        cfg = self.heater_cfg if self.heater_cfg.get('known') else None
        return format_ls350_range_tooltip(cfg, output=output)

    def _refresh_range_labels(self):
        if not self._ui_ready:
            return
        values = {n: [self._range_text(n, k) for k in (5, 4, 3, 2, 1)] for n in (1, 2)}
        for n, w in self.out_widgets.items():
            try:
                code = parse_range(w['range_var'].get())
            except Exception:
                code = 5
            w['range']['values'] = values[n]
            w['range_var'].set(self._range_text(n, max(1, code)))
        if self.heat_dev == "LS340":
            if not self.heater_cfg.get('known'):
                self.lbl_power_legend.config(text="Loop 1: not read yet")
            else:
                self.lbl_power_legend.config(
                    text="Loop 1: " + ", ".join(
                        ls340_range_texts(self.heater_cfg.get('amps', 0.0), self.heater_cfg.get('ohm', 25.0)))
                )
            return
        cfg = self.heater_cfg if self.heater_cfg.get('known') else None
        self.lbl_power_legend.config(
            text=format_ls350_range_legend(cfg, ranges=(5, 4, 3, 2, 1), multiline=True)
        )

    def _refresh_out1_limit_label(self):
        if not self._ui_ready:
            return
        if self.heat_dev == "LS340":
            if self.heater_cfg.get('known'):
                at_txt = f" at {self.heater_cfg['read_at']}" if self.heater_cfg.get('read_at') else ""
                txt = (
                    f"Out 1 limit: LS340 Loop 1 = {format_power(self._out_full_power(1))} "
                    f"(read from the LS340{at_txt})"
                )
            else:
                txt = OUT1_LIMIT_NOT_READ
        elif self.heater_cfg.get('known'):
            txt = format_out1_limit_line(self.heater_cfg, self.heater_cfg.get('read_at'))
        else:
            txt = OUT1_LIMIT_NOT_READ
        self.lbl_out1_limit.config(text=txt)

    def _refresh_heater_preview(self):
        if self.heat_dev == "LS340":
            if self.heater_cfg.get('known'):
                self.lbl_htr_preview.config(
                    text=f"LS340 Loop 1 full-scale R5 = {format_power(self._out_full_power(1))} "
                         "(change it in the Lakeshore 340 window)")
            else:
                self.lbl_htr_preview.config(text="LS340 Loop 1: not read yet")
            return
        preview = format_out1_limit_preview(
            self.htr_edit_var.get(),
            self.htr_cur_var.get(),
            self.htr_user_entry.get(),
            self.htr_rated_entry.get(),
        )
        self.lbl_htr_preview.config(text=preview)

    # ------------------------------------------------------- zone table

    def _zone_heater_code(self, row):
        if self.heater_only:
            return self.heater_only
        return (1 if row['use'][1].get() else 0) + (2 if row['use'][2].get() else 0) or 1

    def _on_zone_heater_toggled(self, row, n):
        if not (row['use'][1].get() or row['use'][2].get()):
            row['use'][n].set(True)
            self.log("A zone needs at least one heater output ticked.")
        row['own_heater'] = self._zone_heater_code(row)
        self._refresh_states()
        self._refresh_zone_dirty()

    def _refresh_zone_row(self, row, enabled):
        heater = self._zone_heater_code(row)
        self._set_state(row['ub'], enabled)
        for n, cb in row['heater'].items():     # in a run: only the outputs set up at Start
            self._set_state(cb, enabled and not self.heater_only
                            and (not self.is_running or n in self.run_outputs))
        for n in (1, 2):
            on = enabled and n in HEATER_OUTPUTS[heater]
            for key in ('p', 'i', 'd', 'mout'):
                self._set_state(row[n][key], on)
            self._set_state(row[n]['range'], on, readonly_when_on=True)

    def _add_zone_row(self, upper=350.0, heater=1,
                      out1=PID_CCR1_HIGH + (MOUT_AUTO, 5),
                      out2=PID_CCR_OUT2_STAGE + (0.0, 5)):
        r = len(self.zone_rows) + 2
        widgets = []
        ub = ttk.Entry(self.zone_table, width=5, font=self.FONT_TABLE, justify='center')
        ub.insert(0, "" if upper == "" or upper is None else (upper if isinstance(upper, str) else f"{upper:g}"))
        ub.grid(row=r, column=0, padx=2, pady=1)
        ub.bind('<KeyRelease>', lambda _e: self._refresh_zone_dirty(), add='+')
        ub.bind('<FocusOut>', lambda _e: self._refresh_zone_dirty(), add='+')
        widgets.append(ub)

        hf = ttk.Frame(self.zone_table, style='Card.TFrame')
        hf.grid(row=r, column=1, padx=2, pady=1)
        widgets.append(hf)
        row = {'ub': ub, 'use': {}, 'heater': {}, 'widgets': widgets, 'own_heater': int(heater)}
        for n in (1, 2):
            var = tk.BooleanVar(value=n in HEATER_OUTPUTS[int(heater)])
            cb = ttk.Checkbutton(
                hf, text=f"O{n}", variable=var,
                command=lambda rw=row, k=n: self._on_zone_heater_toggled(rw, k),
            )
            cb.pack(side='left', padx=1)
            row['use'][n] = var
            row['heater'][n] = cb

        for n, vals, col0 in ((1, out1, 2), (2, out2, 7)):
            cells = {}
            for k, (key, val, width) in enumerate((
                ('p', vals[0], 4), ('i', vals[1], 4),
                ('d', vals[2], 3), ('mout', vals[3], 5),
            )):
                e = ttk.Entry(self.zone_table, width=width, font=self.FONT_TABLE, justify='center')
                e.insert(0, val if isinstance(val, str) else f"{val:g}")
                e.grid(row=r, column=col0 + k, padx=1, pady=1)
                e.bind('<KeyRelease>', lambda _e: self._refresh_zone_dirty(), add='+')
                e.bind('<FocusOut>', lambda _e: self._refresh_zone_dirty(), add='+')
                widgets.append(e)
                cells[key] = e
            rv = tk.StringVar(value=vals[4] if isinstance(vals[4], str) else str(int(vals[4])))
            rcb = ttk.Combobox(self.zone_table, textvariable=rv, state='readonly', width=2,
                               font=self.FONT_TABLE, values=['5', '4', '3', '2', '1', '0'])
            rcb.grid(row=r, column=col0 + 4, padx=(1, 4), pady=1)
            rcb.bind('<<ComboboxSelected>>', lambda _e: self._refresh_zone_dirty(), add='+')
            try:
                rv.trace_add('write', lambda *_a: self._refresh_zone_dirty())
            except Exception:
                pass
            _ToolTip(rcb, lambda k=n: self._range_tooltip_text(k))
            widgets.append(rcb)
            cells['range_var'] = rv
            cells['range'] = rcb
            row[n] = cells

        self._show_zone_ticks(row)
        self.zone_rows.append(row)
        if self._ui_ready:
            self._refresh_states()

    def _generate_zone_rows(self):
        try:
            n_seg = int(self.zone_segments_var.get())
            tmin = float(self.zone_tmin.get())
            tmax = float(self.zone_tmax.get())
            tpl = CCR_ZONE_PRESETS[self.preset_var.get()]["zones"]
            generated = generate_equal_zones(n_seg, tmin, tmax, template=tpl)
        except Exception as e:
            self.log(f"ERROR generating zones: {e}")
            return
        self._clear_zone_rows()
        for z in generated:
            self._add_zone_row(*z)
        self.log(f"Generated {n_seg} equal zones from {tmin:g} to {tmax:g} K.")
        self._refresh_states()

    def _add_default_zone_row(self):
        if self.is_running and self.zone_rows:
            last = self.zone_rows[-1]
            heater = self._zone_heater_code(last)
            o1 = (last[1]['p'].get(), last[1]['i'].get(), last[1]['d'].get(),
                  last[1]['mout'].get(), last[1]['range_var'].get())
            o2 = (last[2]['p'].get(), last[2]['i'].get(), last[2]['d'].get(),
                  last[2]['mout'].get(), last[2]['range_var'].get())
            self._add_zone_row("", heater, o1, o2)
            return
        preset = CCR_ZONE_PRESETS[self.preset_var.get()]
        self._add_zone_row(*preset["zones"][-1])

    def _remove_zone_row(self):
        if len(self.zone_rows) <= 1:
            self.log("At least one zone is required.")
            return
        for w in self.zone_rows.pop()['widgets']:
            w.destroy()
        if self._ui_ready:
            self._refresh_states()

    def _clear_zone_rows(self):
        while self.zone_rows:
            for w in self.zone_rows.pop()['widgets']:
                w.destroy()

    def _on_preset_selected(self):
        preset = CCR_ZONE_PRESETS[self.preset_var.get()]
        old_max = self.entries['max_temp'].get()
        old_rc = bool(self.rate_cap_var.get())
        old_rt = self.rate_table_entry.get()
        self._clear_zone_rows()
        for z in preset["zones"]:
            self._add_zone_row(*z)
        self.zone_segments_var.set(str(len(preset["zones"])))
        self.zone_tmin.delete(0, 'end')
        self.zone_tmin.insert(0, f"{preset['t_min']:g}")
        self.zone_tmax.delete(0, 'end')
        self.zone_tmax.insert(0, f"{preset['t_max']:g}")
        new_rc = bool(preset["rate_cap_on"])
        new_rt = preset["rate_table"]
        new_max = f"{preset['max_temp']:g}"
        self.rate_cap_var.set(new_rc)
        self.rate_table_entry.config(state='normal')
        self.rate_table_entry.delete(0, 'end')
        self.rate_table_entry.insert(0, new_rt)
        self.entries['max_temp'].delete(0, 'end')
        self.entries['max_temp'].insert(0, new_max)
        self.lbl_preset_desc.config(text=preset["desc"])
        self.log(f"Preset loaded: {self.preset_var.get()} - {preset['desc']}")
        for note in preset_change_messages(
            old_max, new_max, cutoff_label="Safety max",
            old_rate_cap=old_rc, new_rate_cap=new_rc, rate_cap_label="Cap rate by T",
            old_rate_table=old_rt, new_rate_table=new_rt, rate_table_label="Rate table",
        ):
            self.log(note)
        self._refresh_states()

    def _live_target_k(self):
        params = getattr(self, 'params', None) or {}
        if 'target' in params:
            return params['target']
        return None

    def _zone_table_is_dirty(self):
        if not self.is_running or getattr(self, '_applied_zones', None) is None:
            return False
        try:
            cur = self._collect_zones()
        except Exception:
            return True
        return cur != self._applied_zones

    def _zone_raw(self):
        """The zone table as typed, to see whether a refused one was edited."""
        return tuple(
            (row['ub'].get(), self._zone_heater_code(row),
             *(row[n][k].get() for n in (1, 2) for k in ('p', 'i', 'd', 'mout', 'range_var')))
            for row in self.zone_rows
        )

    def _refresh_zone_dirty(self):
        lbl = getattr(self, 'lbl_zone_apply_state', None)
        btn = getattr(self, 'zone_apply_btn', None)
        if lbl is None or btn is None:
            return
        if not self.is_running:
            self._zone_refused = None
            lbl.config(text="", foreground=self.CLR_MUTED)
            btn.config(style='TButton')
            return
        # A refusal is shown here, never in the status banner: that one may
        # hold an alarm such as "NOT ANSWERING, HEATER MAY BE ON".
        refused = self._zone_refused
        if refused and refused[0] == self._zone_raw():
            lbl.config(text=f"Not applied: {refused[1]}", foreground=self.CLR_ACCENT_RED)
            btn.config(style='ApplyAccent.TButton')
            return
        self._zone_refused = None
        if self._zone_table_is_dirty():
            lbl.config(text="Changed, not applied yet", foreground=self.CLR_ACCENT_GOLD)
            btn.config(style='ApplyAccent.TButton')
        else:
            lbl.config(text=getattr(self, '_zone_applied_text', ""), foreground=self.CLR_MUTED)
            btn.config(style='TButton')

    def _collect_zones(self):
        if not self.zone_rows:
            raise ValueError("Zone table has no rows (at least one row is required).")
        parsed = []
        seen_bounds = {}
        max_rng = 5
        if getattr(self, 'heat_dev', 'LS350') == "LS340" and getattr(self, 'ls350', None) is not None:
            mr = getattr(self.ls350, 'max_range', None)
            if mr:
                max_rng = int(mr)
        for row_num, row in enumerate(self.zone_rows, start=1):
            ub_s = row['ub'].get().strip()
            if not ub_s:
                raise ValueError(f"Row {row_num}: 'Up to K' is empty.")
            try:
                ub = float(ub_s)
            except ValueError:
                raise ValueError(f"Row {row_num}: 'Up to K' ('{ub_s}') is not a number.") from None
            if not math.isfinite(ub) or ub <= 0:
                raise ValueError(f"Row {row_num}: 'Up to K' must be a finite number above 0.")
            if ub in seen_bounds:
                raise ValueError(
                    f"Row {seen_bounds[ub]} and Row {row_num}: duplicate 'Up to K' ({ub:g} K)."
                )
            seen_bounds[ub] = row_num
            heater = self._zone_heater_code(row)
            if heater not in HEATER_OUTPUTS:
                raise ValueError(f"Row {row_num}: invalid heater selection.")
            outs = {}
            for n in (1, 2):
                c = row[n]
                active = n in HEATER_OUTPUTS[heater]
                if active:
                    nums = {}
                    for key, label in (('p', 'P'), ('i', 'I'), ('d', 'D')):
                        s = c[key].get().strip()
                        if not s:
                            raise ValueError(f"Row {row_num}: Out {n} '{label}' is empty.")
                        try:
                            nums[key] = float(s)
                        except ValueError:
                            raise ValueError(
                                f"Row {row_num}: Out {n} '{label}' ('{s}') is not a number."
                            ) from None
                    try:
                        validate_pid(nums['p'], nums['i'], nums['d'])
                    except ValueError as e:
                        raise ValueError(f"Row {row_num}: Out {n} {e}") from None
                    mout_s = c['mout'].get().strip()
                    if not mout_s:
                        raise ValueError(f"Row {row_num}: Out {n} 'MOUT' is empty.")
                    try:
                        mout_val = validate_mout(mout_s)
                    except ValueError as e:
                        raise ValueError(f"Row {row_num}: Out {n} {e}") from None
                    rng_s = c['range_var'].get().strip()
                    if not rng_s:
                        raise ValueError(f"Row {row_num}: Out {n} 'Rng' is empty.")
                    try:
                        rng = int(rng_s)
                    except ValueError:
                        raise ValueError(f"Row {row_num}: Out {n} invalid range '{rng_s}'.") from None
                    if not (0 <= rng <= max_rng):
                        raise ValueError(
                            f"Row {row_num}: Out {n} range must be 0 to {max_rng}"
                            + (", the maximum range set in the LS340 (CLIMIT)." if max_rng < 5 else "."))
                    outs[n] = (nums['p'], nums['i'], nums['d'], mout_val, rng)
                else:
                    try:
                        mout_val = validate_mout(c['mout'].get())
                        outs[n] = (
                            float(c['p'].get()), float(c['i'].get()), float(c['d'].get()),
                            mout_val, int(c['range_var'].get()),
                        )
                    except Exception:
                        outs[n] = (PID_CCR1_LOW + (0.0, 4)) if n == 1 else (PID_CCR_OUT2_STAGE + (0.0, 5))
            parsed.append((ub, row_num, (ub, heater, outs[1], outs[2])))
        _, max_row_num, _ = max(parsed, key=lambda item: item[0])
        self._last_zone_max_row = max_row_num
        parsed.sort(key=lambda item: item[0])
        return [item[2] for item in parsed]

    @staticmethod
    def _zone_text(zone):
        ub, heater, o1, o2 = zone
        parts = []
        for n, o in ((1, o1), (2, o2)):
            if n in HEATER_OUTPUTS[heater]:
                m_str = o[3] if isinstance(o[3], str) else f"{o[3]:g}%"
                parts.append(f"O{n} P{o[0]:g}/I{o[1]:g}/D{o[2]:g} M={m_str} R{o[4]}")
        return " + ".join(parts)

    def _apply_zone_table(self):
        try:
            zones = self._collect_zones()
            if self.is_running:
                target_k = self._live_target_k()
                if target_k is not None and zones and zones[-1][0] < float(target_k):
                    rnum = getattr(self, '_last_zone_max_row', len(zones))
                    raise ValueError(
                        f"Row {rnum}: last 'Up to K' ({zones[-1][0]:g} K) is below target ({float(target_k):g} K)."
                    )
        except Exception as e:
            self.log(f"ERROR in zone table: {e} Nothing sent; current zone table stays active.")
            self._zone_refused = (self._zone_raw(), str(e))
            self._refresh_zone_dirty()
            return False
        if self.is_running:
            if (getattr(self, 'heat_dev', 'LS350') == "LS350" and any(z[1] == 3 for z in zones)
                    and not getattr(self, "_both_allowed", False)):
                self.log(
                    "WARN: Live zone table refused: both outputs on one input "
                    "were not verified at Start. Keeping the current zone table."
                )
                self._zone_refused = (self._zone_raw(), "both outputs on one input were not verified at Start.")
                self._refresh_zone_dirty()
                return False
            needed = {n for z in zones for n in HEATER_OUTPUTS[z[1]]}
            extra = sorted(needed - set(self.run_outputs))
            if extra:
                self.log(
                    f"WARN: Output(s) {extra} were not configured at Start "
                    f"(run uses {list(self.run_outputs)}). Stop and Start to use them."
                )
                self._zone_refused = (self._zone_raw(), f"Out {extra} was not set up at Start.")
                self._refresh_zone_dirty()
                return False
        old_zones = list(getattr(self, 'zones', ()))
        self.zones = zones
        if self.is_running:
            begin_live_zone_reload(self.handover_state, old_zones)
            self._applied_zones = list(zones)
            self._zone_applied_text = ZONES_TAKEN_TEXT      # "applied at": see _switch_done
        else:
            self.handover_state.active_zone = None
            self.handover_state.forced_range_override.clear()
        if hasattr(self, 'lbl_status'):
            self._clear_refused_status()
        self.log("Zone table applied: " + format_zone_table_text(zones))
        if self.is_running:
            self._note_heater_change("live_zones", zones=format_zone_rows(zones))
            self._csv_note("zone_table_applied: " + format_zone_table_text(zones))
        self._refresh_zone_dirty()
        return True

    def _note_heater_change(self, what, **values):
        meta = getattr(self, "meta", None)
        if meta is None:
            return
        elapsed = max(0.0, time.time() - self.start_time) if getattr(self, "start_time", None) else 0.0
        warn = record_heater_change(meta, elapsed, what, **values)
        if warn:
            self.log(f"WARN: {warn}")

    # ------------------------------------------------------- fixed PID helpers

    def _set_program_mout(self, n, val):
        w = self.out_widgets[n]
        text = f"{val:g}"
        w['mout'].config(state='normal')
        w['mout'].delete(0, 'end')
        w['mout'].insert(0, text)
        w['mout_from_program'] = True
        w['mout_program_text'] = text

    def _is_program_mout(self, n):
        w = self.out_widgets[n]
        return (                              # a run in progress keeps its MOUT
            not self.is_running
            and w.get('mout_from_program', False)
            and w['mout'].get().strip() == w.get('mout_program_text')
        )

    def _on_fixed_mout_edited(self, n, event=None):
        if not _key_changes_text(event):
            return
        self.out_widgets[n]['mout_from_program'] = False

    def _on_fixed_pid_edited(self, n, event=None):
        if not _key_changes_text(event):
            return
        w = self.out_widgets[n]
        w['pid_typed'] = True
        name = w['preset_var'].get()
        if name in PID_PRESETS:
            want = tuple(f"{v:g}" for v in PID_PRESETS[name])
            got = tuple(w[k].get().strip() for k in ('p', 'i', 'd'))
            if got != want:
                w['preset_var'].set(PID_CUSTOM)
                if self._is_program_mout(n) and w.get('mout_program_text') == f"{FIXED_MOUT_DEFAULT_350:g}":
                    self._set_program_mout(n, 0.0)
                self._refresh_states()
        elif self._is_program_mout(n) and w.get('mout_program_text') == f"{FIXED_MOUT_DEFAULT_350:g}":
            self._set_program_mout(n, 0.0)

    def _put_fixed_pid(self, n, pid):
        w = self.out_widgets[n]
        for key, val in zip(('p', 'i', 'd'), pid):
            w[key].config(state='normal')
            w[key].delete(0, 'end')
            w[key].insert(0, f"{val:g}")
        w['pid_typed'] = False

    def _convert_fixed_out1(self, dev):
        """The new default P, I, D were made on the LS350: they go to the LS340 only
        if the user typed them. A change to LS340 only loads the old PID instead and
        remembers what was there; the way back restores exactly that, unless Out 1
        was changed meanwhile. A typed MOUT and the range always stay."""
        w = self.out_widgets[1]
        saved, self._fixed_out1_saved = self._fixed_out1_saved, None
        name = w['preset_var'].get()
        if dev == "LS340":
            try:
                pid = tuple(float(w[k].get()) for k in ('p', 'i', 'd'))
            except ValueError:
                return
            if pid != PID_PRESETS[FIXED_PID_PRESET_350] or not (
                    name == FIXED_PID_PRESET_350 or (name == PID_CUSTOM and not w['pid_typed'])):
                return
            mout = float(w['mout'].get()) if self._is_program_mout(1) else None
            self._fixed_out1_saved = (name, mout)
            w['preset_var'].set(FIXED_PID_PRESET_340)
            self._put_fixed_pid(1, PID_PRESETS[FIXED_PID_PRESET_340])
            if mout is not None:
                self._set_program_mout(1, FIXED_MOUT_DEFAULT_340)
        elif saved and name == FIXED_PID_PRESET_340 and not w['pid_typed']:
            w['preset_var'].set(saved[0])
            self._put_fixed_pid(1, PID_PRESETS[FIXED_PID_PRESET_350])
            if saved[1] is not None and self._is_program_mout(1):
                self._set_program_mout(1, saved[1])

    def _on_fixed_pid_preset(self, n):
        w = self.out_widgets[n]
        name = w['preset_var'].get()
        if n == 1:
            self._fixed_out1_saved = None         # chosen now, so it is not changed back
        if name in PID_PRESETS:
            self._put_fixed_pid(n, PID_PRESETS[name])
        if self._is_program_mout(n):
            self._set_program_mout(n, FIXED_MOUT_DEFAULT_350 if name == FIXED_PID_PRESET_350 else 0.0)
        self._refresh_states()

    def _fixed_settings(self):
        out = {}
        for n in HEATER_OUTPUTS[self._fixed_heater_code()]:
            w = self.out_widgets[n]
            vals = (
                float(w['p'].get()), float(w['i'].get()), float(w['d'].get()),
                float(w['mout'].get()), parse_range(w['range_var'].get()),
            )
            if not all(math.isfinite(v) for v in vals[:4]):
                raise ValueError(f"Output {n}: PID and MOUT values must be finite numbers.")
            validate_pid(*vals[:3])
            validate_mout(vals[3])
            if vals[4] == 0:
                raise ValueError(f"Output {n}: range 0 cannot ramp; choose 1-5.")
            out[n] = vals
        return out

    def _load_present_pid(self):
        if not self.ls350.is_connected:
            self.log(f"Connect first to read present PID from {self.heat_dev}.")
            return
        scale_on = bool(
            self.heat_dev == "LS350"
            and (
                self.params.get('scale_pid_to_limit')
                if self.is_running
                else (getattr(self, 'scale_pid_var', None) and self.scale_pid_var.get())
            )
        )
        outs = HEATER_OUTPUTS[self._fixed_heater_code()]
        if scale_on and 1 in outs and not self.is_running:
            self._read_heater_setup(quiet=True)      # the limit may have changed on the front panel
        if scale_on and 1 in outs and out1_limit_scale_factor(self.heater_cfg) is None:
            self.log(
                "WARN: Cannot load present PID while 'Match P and MOUT to the current limit' "
                "is on: Out 1 current limit is not known. Read HTRSET first."
            )
            return
        try:
            for n in outs:
                p, i, d = self.ls350.get_pid(n)
                mout = self.ls350.get_mout(n)
                rng = self.ls350.get_heater_range(n)
                p_box, m_box = p, mout
                converted = False
                if scale_on and n == 1:
                    p_box, m_box = unscale_out1_pid_mout(p, mout, self.heater_cfg)
                    converted = True
                w = self.out_widgets[n]
                w['preset_var'].set(PID_CUSTOM)
                for key, val in (('p', p_box), ('i', i), ('d', d), ('mout', m_box)):
                    w[key].config(state='normal')
                    w[key].delete(0, 'end')
                    w[key].insert(0, f"{val:g}")
                w['mout_from_program'], w['pid_typed'] = False, True
                if rng > 0:
                    w['range_var'].set(self._range_text(n, rng))
                if converted:
                    amps = out1_limit_current(
                        int(self.heater_cfg["max_current"]),
                        float(self.heater_cfg.get("user_current", 0.0)),
                        int(self.heater_cfg["resistance"]),
                    )
                    self.log(
                        f"{self.heat_dev} Out 1: PID {p:g}/{i:g}/{d:g}, MOUT {mout:g}%, R{rng} "
                        f"-> converted to 1 A values P {p_box:g}, MOUT {m_box:g}% (for {amps:g} A)."
                    )
                    full = mout / out1_limit_scale_factor(self.heater_cfg)
                    if full > 100.005:
                        self.log(f"WARN: MOUT would be {full:.1f}% at 1 A; it was cut to 100%.")
                else:
                    self.log(f"{self.heat_dev} Out {n}: PID {p:g}/{i:g}/{d:g}, MOUT {mout:g}%, R{rng}")
        except Exception as e:
            self.log(f"ERROR reading PID: {e}")
        self._refresh_states()

    def _apply_fixed_live(self):
        if not self.is_running:
            return
        try:
            settings = self._fixed_settings()
        except Exception as e:
            self.log(f"ERROR in the fixed settings: {e}. Nothing was changed.")
            return
        try:
            extra = sorted(set(settings) - set(self.run_outputs))
            if extra:
                self.log(
                    f"WARN: Output(s) {extra} were not configured at Start "
                    f"(run uses {list(self.run_outputs)}). Stop and Start to use them."
                )
                return
            if self.heat_dev == "LS350" and len(settings) > 1 and not self._both_allowed:
                self.log("WARN: Live fixed settings refused: both outputs on one input were not "
                         "verified at Start. Keeping the current settings.")
                self._set_status("LIVE SETTINGS REFUSED (BOTH OUTPUTS)", self.CLR_STABLE_WAIT)
                return
            forget_active_zone_spec(self.handover_state)    # a later zone table is sent in full
            # An output that comes on now ramps from the present temperature, and
            # one that goes off stops its ramp (30 Dec 2026). Before, the new one
            # stayed at an old setpoint and the old one ramped on while off.
            starts, t_now = [], math.nan
            if self.heat_dev == "LS350" and len(self.run_outputs) > 1:
                for n in self.run_outputs:       # a trip counts first, also without a temperature
                    if self.handover_state.active_range.get(n, 0) and self.ls350.went_off(n):
                        raise HeaterTripped(n, f"Out {n}: the output had gone off by itself")
                starts = [n for n in settings if not self.handover_state.active_range.get(n, 0)
                          or self.ls350.get_heater_range(n) == 0]
                t_now = self.ls350.get_temperature(self.params['input'])
                if self.ls350.get_reading_status(self.params['input']):
                    t_now = math.nan
                if starts and not math.isfinite(t_now):
                    self.log("WARN: Live fixed settings not applied: no valid temperature to start "
                             "the ramp from. Try again when the reading is back.")
                    return
            for n in self.run_outputs:
                if n not in settings:
                    self.ls350.set_heater_range(n, 0)
                    self.ls350.set_mout(n, 0.0)
                    if self.heat_dev == "LS350":
                        self.ls350.set_ramp_paused(n, True)
                        if math.isfinite(t_now):
                            self.ls350.pin_idle(n, t_now)
                    self.handover_state.active_range[n] = 0
                    self.handover_state.active_mout[n] = 0.0
                    stop_mout_bleed(self.handover_state, n)
            sent = {}
            for n, vals in settings.items():
                if self.heat_dev == "LS350":
                    # A heater change may have taken the input from this output
                    # (30 Dec 2026, likely, not proven). Writes only if needed.
                    self.ls350.prepare_output(n, self.params['input'])
                if n in starts:
                    self.ls350.start_ramp_single(n, self.params['target'], self.params['rate'], t_now)
                    # The setpoint starts at T, so a pause of the lag guard is over.
                    self.lag_watchdog.paused, self.lag_retry = False, None
                # Set first: if a reply is lost the output may be on, and a trip must be seen.
                p_send, m_send = scale_out1_pid_mout(
                    n, vals[0], vals[3], self.heater_cfg,
                    enabled=(self.heat_dev == "LS350" and bool(self.params.get('scale_pid_to_limit'))),
                    log_fn=self.log,
                )
                self.handover_state.active_range[n] = int(vals[4])
                self.handover_state.active_mout[n] = m_send
                self.ls350.send_output_settings(n, p_send, vals[1], vals[2], m_send, vals[4])
                stop_mout_bleed(self.handover_state, n)
                sent[n] = (p_send, vals[1], vals[2], m_send, vals[4])
                self.log(f"Applied Out {n}: P{p_send:g}/I{vals[1]:g}/D{vals[2]:g} MOUT={m_send:g}% R{vals[4]}")
                self._csv_note(f"manual out{n} P{p_send:g}/I{vals[1]:g}/D{vals[2]:g} M{m_send:g} R{vals[4]}")
            self._note_heater_change(
                "fixed_settings",
                outputs={
                    f"out{int(n)}": {
                        "P": float(v[0]), "I": float(v[1]), "D": float(v[2]),
                        "MOUT": float(v[3]), "range": int(v[4]),
                    }
                    for n, v in sorted(sent.items())
                },
            )
            self._switch = None      # an unfinished zone change is replaced by these settings
            self._clear_refused_status()
            active_outs = sorted(settings.keys())
            self.handover_state.active_output = active_outs[0] if len(active_outs) == 1 else None
            self._update_pid_tile()
        except HeaterTripped as e:
            self._stop_for_trip(self._trip_text(e.output, 0, detail=str(e)))
        except Exception as e:
            self.log(f"ERROR applying fixed PID: {e}. Not finished, a heater may be off: apply again.")
            self._set_status("LIVE SETTINGS NOT FINISHED: APPLY AGAIN", self.CLR_ACCENT_RED)
            self._beep()

    # ------------------------------------------------------- heater & sensor setup

    def _clear_heater_known(self):
        """Forget the cached Out 1 limit when the link drops or before a fresh read."""
        self.heater_cfg['known'] = False
        self._limit_lost = True
        self.heater_cfg.pop('read_at', None)
        self._refresh_out1_limit_label()
        self._refresh_range_labels()

    def _read_heater_setup(self, quiet=False):
        if not self.ls350.is_connected:
            return
        if self.heat_dev == "LS340":
            try:
                cfg = self.ls350.get_heater_setup(1)
                self.heater_cfg.update(cfg, known=True, read_at=datetime.now().strftime("%H:%M"))
                self._refresh_range_labels()
                self._refresh_states()
                self.log(f"LS340 Loop 1: R5 = {format_power(cfg['full_w'])} ({cfg['amps']:g} A, "
                         f"{cfg['ohm']:g} ohm), max range {cfg['max_range']}, "
                         f"setpoint limit {cfg['sp_limit']:g} K")
                if abs(cfg['ohm'] - 25.0) > 1.0:
                    self.log(f"WARN: the LS340 heater resistance (CDISP) is {cfg['ohm']:g} ohm, but "
                             "the CCR heaters are 25 ohm: the watts shown here will be wrong.")
            except Exception as e:
                self._clear_heater_known()
                self._refresh_states()
                self.log(f"ERROR reading the LS340 heater setup: {e}")
            return
        try:
            cfg = self.ls350.get_heater_setup(1)
            try:
                cfg['display2'] = self.ls350.get_heater_setup(2)['display']
            except Exception:
                cfg['display2'] = 1
            self.heater_cfg = dict(cfg, known=True, read_at=datetime.now().strftime("%H:%M"))
            if cfg['resistance'] != 1:
                self.log("WARNING: LS350 Output 1 HTRSET is 50 ohm, but the CCR heaters are "
                         "25 ohm. 'Send HTRSET 1' writes 25 ohm.")
            if not quiet or not self.htr_edit_var.get():
                self.htr_cur_var.set(OUT1_CODE_TO_CURRENT_LABEL.get(cfg['max_current'], "1 A"))
                self.htr_user_entry.config(state='normal')
                self.htr_user_entry.delete(0, 'end')
                if cfg['max_current'] == 0:
                    self.htr_user_entry.insert(0, f"{cfg['user_current']:g}")
                else:
                    self.htr_user_entry.insert(0, "1.0")
                self.htr_disp_var.set("Power" if cfg['display'] == 2 else "Current")
            self._refresh_out1_limit_label()
            self._refresh_range_labels()
            self._refresh_states()
            if not quiet:
                self.log(f"HTRSET? 1 -> {cfg} (R5={format_power(self._out_full_power(1))})")
        except Exception as e:
            self._clear_heater_known()
            self._refresh_states()
            self.log(f"ERROR reading HTRSET: {e}")

    def _send_heater_setup(self):
        try:
            cur, user, _ = validate_out1_limit_inputs(
                True,
                self.htr_cur_var.get(),
                self.htr_user_entry.get(),
                self.htr_rated_entry.get(),
            )
            res = 1
            disp = 2 if self.htr_disp_var.get() == "Power" else 1
            p1 = format_power(out1_full_power(res, cur, user))
        except Exception as e:
            self.log(f"ERROR heater setup: {e}")
            self._beep()
            self._set_status(f"ERROR: {str(e)[:60]}", self.CLR_ACCENT_RED)
            return
        try:
            r1 = self.ls350.get_heater_range(1)
            r2 = self.ls350.get_heater_range(2)
        except Exception as e:
            msg = "Switch both heaters off first: the limit is never changed with a heater on."
            self.log(f"ERROR heater setup: {msg} ({e})")
            self._beep()
            self._set_status(msg, self.CLR_ACCENT_RED)
            return
        if r1 != 0 or r2 != 0:
            msg = "Switch both heaters off first: the limit is never changed with a heater on."
            self.log(f"ERROR heater setup: {msg} (Out 1 R{r1}, Out 2 R{r2})")
            self._beep()
            self._set_status(msg, self.CLR_ACCENT_RED)
            return
        if not self._ask("Send HTRSET 1", f"Write HTRSET 1 ({OUT1_RESISTANCE[res]:g} ohm, R5={p1})?"):
            return
        try:
            cmd = self.ls350.set_heater_setup(res, cur, user, disp)
            self.log(f"SENT: {cmd}. This limit stays in the LS350 after the run, also for other programs.")
            self.ls350._sleep(0.15)
            self._read_heater_setup()
            back = self.heater_cfg
            if back.get('known') and not (
                    (back['resistance'], back['max_current'], back['display']) == (res, cur, disp)
                    and (cur != 0 or abs(float(back['user_current']) - float(user)) <= 0.0015)):
                msg = f"HTRSET 1 did not stick: Out 1 limit is {out1_limit_current(back['max_current'], back['user_current'], back['resistance']):g} A."
                self.log(f"ERROR heater setup: {msg} Sent {cmd}. Check the LS350 before heating.")
                self._beep()
                self._set_status(msg, self.CLR_ACCENT_RED)
        except Exception as e:
            # The write may or may not have arrived: do not keep showing the old limit.
            self._clear_heater_known()
            self._refresh_states()
            self.log(f"ERROR sending HTRSET: {e}. The Out 1 limit may have changed: "
                     "press Read HTRSET and check it before heating.")

    def _sensor_type_code(self):
        label = self.sens_type_var.get()
        return next((k for k, v in LS350Control.SENSOR_TYPES.items() if v == label), 0)

    def _on_sensor_type(self):
        ranges = LS350Control.INPUT_RANGES[self._sensor_type_code()]
        self.sens_range_cb['values'] = ranges
        if self.sens_range_var.get() not in ranges:
            self.sens_range_var.set(ranges[0])
        self._refresh_curve_choices()
        self._refresh_states()

    def _curve_choice_label(self, number):
        number = int(number)
        if number == 0:
            return CURVE_NONE
        if number in self.curve_headers:
            return curve_label(number, self.curve_headers[number])
        return f"{number:02d} - (press Read curves for name)"

    def _refresh_curve_choices(self):
        stype = self._sensor_type_code()
        shown = [n for n, h in sorted(self.curve_headers.items())
                 if self.curve_all_var.get() or curve_matches(stype, h)]
        values = [CURVE_KEEP, CURVE_NONE] + [self._curve_choice_label(n) for n in shown]
        current = self.sens_curve_var.get()
        if current not in (CURVE_KEEP, CURVE_NONE):
            try:
                current = self._curve_choice_label(int(current.split()[0]))
                self.sens_curve_var.set(current)
            except (ValueError, IndexError):
                pass
        if current not in values and current != CURVE_KEEP:
            values.insert(2, current)
        self.sens_curve_cb['values'] = values

    def _read_curve_list(self):
        if not self.ls350.is_connected:
            return
        self.log("Reading LS350 stored curves (CRVHDR? 1-59, read-only)...")
        self.root.update_idletasks()
        self._cancel_poll()
        try:
            self.curve_headers = self.ls350.read_curve_headers()
            self.log(f"Read {len(self.curve_headers)} stored curves from LS350.")
        except Exception as e:
            self.log(f"ERROR reading curve list: {e}")
        finally:
            if self.ls350.is_connected:
                self._schedule_poll(300)
        self._refresh_curve_choices()
        self._refresh_states()

    def _read_sensor(self):
        if not self.ls350.is_connected:
            return
        inp = self.sens_input_var.get()
        B = LS350Control
        try:
            t = self.ls350.get_input_type(inp)
            curve = self.ls350.get_input_curve(inp)
        except Exception as e:
            self.log(f"ERROR reading input {inp}: {e}")
            return
        self.sens_type_var.set(B.SENSOR_TYPES.get(t['sensor'], B.SENSOR_TYPES[0]))
        self._on_sensor_type()
        ranges = B.INPUT_RANGES.get(t['sensor'], ["(none)"])
        self.sens_range_var.set(ranges[t['range']] if t['range'] < len(ranges) else ranges[0])
        self.sens_auto_var.set("On" if t['autorange'] else "Off")
        self.sens_comp_var.set("On" if t['compensation'] else "Off")
        self.sens_units_var.set(B.UNITS.get(t['units'], B.UNITS[1]))
        self.sens_exc_var.set(B.EXCITATION.get(t['excitation'], B.EXCITATION[1]))
        self.sens_curve_var.set(self._curve_choice_label(curve))
        self._refresh_curve_choices()
        self.sensor_read_input = inp
        self.log(
            f"LS350 Input {inp}: {B.SENSOR_TYPES.get(t['sensor'])}, "
            f"units={B.UNITS.get(t['units'])}, curve={curve}, range={self.sens_range_var.get()}"
        )
        self._refresh_states()

    def _send_sensor(self):
        B = LS350Control
        inp = self.sens_input_var.get()
        stype = self._sensor_type_code()
        try:
            rng = B.INPUT_RANGES[stype].index(self.sens_range_var.get())
        except ValueError:
            rng = 0
        units = next(k for k, v in B.UNITS.items() if v == self.sens_units_var.get())
        exc = next(k for k, v in B.EXCITATION.items() if v == self.sens_exc_var.get())
        lbl = self.sens_curve_var.get()
        curve = None if lbl == CURVE_KEEP else int(lbl.split()[0])
        if not self._ask(
            "Send LS350 Input Setup",
            f"Change LS350 Input {inp} to {B.SENSOR_TYPES[stype]} ({B.UNITS[units]})"
            + (f", curve {curve}" if curve is not None else "")
            + "?\nChanging an input turns off heaters controlled by that input.",
        ):
            return
        try:
            cmd = self.ls350.set_input_type(
                inp, stype, self.sens_auto_var.get() == "On", rng,
                self.sens_comp_var.get() == "On", units, exc,
            )
            self.log(f"SENT: {cmd}")
            if curve is not None:
                self.log(f"SENT: {self.ls350.set_input_curve(inp, curve)}")
            time.sleep(0.25)
            self._read_sensor()
        except Exception as e:
            self.log(f"ERROR sending sensor setup: {e}")

    def _read_display(self):
        if not self.ls350.is_connected:
            return
        B = LS350Control
        try:
            mode, fields, out = self.ls350.get_display()
            self.disp_mode_var.set(B.DISPLAY_MODES.get(mode, B.DISPLAY_MODES[0]))
            self.display_read_ok = True
            self.log(f"LS350 DISPLAY? -> {mode},{fields},{out} ({B.DISPLAY_MODES.get(mode)})")
        except Exception as e:
            self.log(f"ERROR reading display: {e}")
        self._refresh_states()

    def _send_display(self):
        B = LS350Control
        mode = next(k for k, v in B.DISPLAY_MODES.items() if v == self.disp_mode_var.get())
        try:
            _m, fields, out = self.ls350.get_display()
            cmd = self.ls350.set_display(mode, fields if mode == 4 else 0, out if 1 <= out <= 4 else 1)
            self.log(f"SENT: {cmd}")
        except Exception as e:
            self.log(f"ERROR sending display: {e}")

    # ------------------------------------------------------- VISA & connect

    def _selected_addr(self, cb):
        lbl = cb.get()
        addr = self.resource_labels.get(lbl, lbl)
        return addr.split("  [", 1)[0].strip() if "  [" in str(addr) else str(addr).strip()

    def _visa_scanner_icon_style(self):
        """Select Option 3 (Segoe MDL2 Assets \uE950 Diagnostic Pulse) with symbol fallback."""
        use_mdl2 = False
        try:
            from tkinter import font as tkfont
            if tkfont is not None and "Segoe MDL2 Assets" in tkfont.families():
                use_mdl2 = True
        except Exception:
            use_mdl2 = False
        if use_mdl2:
            try:
                style = ttk.Style()
                style.configure('VisaScanner.TButton', font=('Segoe MDL2 Assets', 11))
                return "\uE950", 'VisaScanner.TButton'
            except Exception:
                pass
        return "\u26A1", 'TButton'

    def _on_open_visa_scanner(self):
        if self.is_running or self.ls350.is_connected or self._idn_busy:
            self.log("WARN: Cannot open VISA Instrument Scanner while connected, scanning, or running.")
            return
        needed = list(self.VISA_SCANNER_NEEDED)
        if hasattr(self, 'use_ls340_var') and not self.use_ls340_var.get():
            needed = [n for n in needed if "340" not in n]
        if self.heat_dev == "LS340":
            needed = [n for n in needed if "350" not in n]
        launch_visa_scanner(needed=needed)

    def _on_open_gpib_scanner(self):
        if self.is_running or self.ls350.is_connected or self._idn_busy:
            self.log("WARN: Cannot open GPIB Scanner while connected, scanning, or running.")
            return
        launch_gpib_scanner()

    def _addr_slot_cbs(self):
        return {'LS350': getattr(self, 'ls350_cb', None), 'LS340': getattr(self, 'ls340_cb', None)}

    def _set_addr_slot_confirmed(self, slot, confirmed):
        w = getattr(self, '_addr_slot_widgets', {}).get(slot)
        if not w:
            return
        frame, labels, cb, chk = w
        for obj, st in ((frame, 'ConfirmedAddr.TFrame' if confirmed else 'Card.TFrame'),
                        (cb, 'ConfirmedAddr.TCombobox' if confirmed else 'TCombobox'),
                        (chk, 'ConfirmedAddr.TCheckbutton' if confirmed else 'TCheckbutton')):
            if obj is not None:
                try: obj.configure(style=st)
                except Exception: pass
        for lbl in labels:
            try: lbl.configure(style='ConfirmedAddr.TLabel' if confirmed else 'TLabel')
            except Exception: pass

    def _mode_text(self, widget, text340):
        """Remember a second text for a widget, shown while the LS340 heats.
        Not for input labels: the parameter API finds fields by them."""
        self.__dict__.setdefault('_mode_texts', []).append((widget, widget.cget('text'), text340))
        return widget

    def _apply_mode_texts(self, is340):
        for widget, text350, text340 in self._mode_texts:
            widget.config(text=text340 if is340 else text350)
        what = "LS340 Loop 1 heater" if is340 else "LS350 Dual-Heater + LS340 A/B"
        self.root.title(f"CCR Temperature Control ({what}) v{self.PROGRAM_VERSION}")
        self.present_titles["Output 1"].config(text="LOOP 1" if is340 else "OUTPUT 1")
        box2 = self.out_widgets[2]['box']
        if is340:
            box2.pack_forget()
        else:
            box2.pack(fill='x', padx=6, pady=2, after=self.out_widgets[1]['box'])

    def _run_outs(self):
        """Heater outputs the heating controller has."""
        return (1,) if self.heat_dev == "LS340" else (1, 2)

    def _on_ctrl_mode_changed(self):
        """Point the heating controller, A/B reader and labels at the chosen mode."""
        if self.is_running or self.ls350.is_connected:
            return
        mode = self.ctrl_mode_var.get()
        self.use_ls340_var.set(mode != CTRL_350)
        dev = "LS340" if mode == CTRL_340 else "LS350"
        if dev != self.heat_dev:
            if dev == "LS340":
                self._ls350_side = (self.ls350, self.ls340, self.heater_cfg, self.preset_var.get())
                self.ls350 = LS340HeaterControl(resource_manager=self.ls350.rm)
                self.ls340 = LS340SameSessionReader(self.ls350)
                self.heater_cfg = dict(self.heater_cfg, display=1, display2=1, known=False,
                                       full_w=100.0)
                preset = LS340_PRESET
            else:
                self.ls350, self.ls340, self.heater_cfg, preset = self._ls350_side
            self.heat_dev = dev
            is340 = dev == "LS340"
            self._name_primary_choices(is340)
            self.line_temp.set_label("LS340 control" if is340 else "LS350 Sample")
            self.line_heater1.set_label("Loop 1" if is340 else "Out 1 (Main)")
            self.line_heater2.set_data([], [])
            self.ax_heater.legend(
                handles=[self.line_heater1] + ([] if is340 else [self.line_heater2]),
                loc='best', fontsize=9, frameon=True, facecolor=self.CLR_GRAPH_BG)
            self._apply_mode_texts(is340)
            self.input_cb['values'] = ['A', 'B'] if is340 else ['A', 'B', 'C', 'D']
            if is340 and self.input_var.get() not in ('A', 'B'):
                self.input_var.set('A')
            self.lbl_ctrl_input.config(text=f"{dev} Input:")
            names = list(HEATERS_340 if is340 else HEATERS_350)
            self.heater_sel_cb['values'] = names
            self.heater_sel_var.set(names[0])
            self._on_heater_selected()
            self.preset_var.set(preset)
            self._on_preset_selected()
            self._convert_fixed_out1(dev)
            self._refresh_range_labels()
            if is340:
                self.log("LS340 heats on Loop 1. The heater cable must be on the LS340. Pick its "
                         "control input next to the address row: A = cold head, B = sample stage.")
        self._reset_addr_tints()
        self._refresh_states()

    def _on_heater_selected(self):
        """Limit the zone table and the fixed setting to the chosen output."""
        only = {**HEATERS_350, **HEATERS_340}.get(self.heater_sel_var.get(), 0)
        self.heater_only = only
        for row in self.zone_rows:
            self._show_zone_ticks(row)
        if only and self._own_fixed_heater is None:
            self._own_fixed_heater = self.fixed_heater_var.get()
        if only:
            self.fixed_heater_var.set("Loop 1 (the LS340 heater output)" if self.heat_dev == "LS340"
                                      else FIXED_HEATER_LABELS[only])
        elif self._own_fixed_heater is not None:
            self.fixed_heater_var.set(self._own_fixed_heater)
            self._own_fixed_heater = None
        self.log(f"Heater: {self.heater_sel_var.get()}")
        self._refresh_states()

    def _show_zone_ticks(self, row):
        """O1/O2 ticks: the chosen output, or the zone's own ticks for 'both'."""
        code = self.heater_only or row['own_heater']
        for n in (1, 2):
            row['use'][n].set(n in HEATER_OUTPUTS[code])

    def _on_use_ls340_changed(self):
        if getattr(self, 'ctrl_mode_var', None) is not None and self.heat_dev == "LS350":
            self.ctrl_mode_var.set(CTRL_BOTH if self.use_ls340_var.get() else CTRL_350)
        self._reset_addr_tints()
        self._refresh_states()

    def _current_addr_hints(self):
        out = []
        for cb in self._addr_slot_cbs().values():
            if cb is not None:
                a = self._selected_addr(cb)
                if a and a not in out:
                    out.append(a)
        return out

    def _append_unprobed_labels(self, labeled, scanned):
        existing = {a.strip().upper() for a in self.resource_labels.values() if a}
        for addr in (scanned or []):
            key = str(addr).strip().upper()
            if not key or key in existing or not _is_probeable_visa_addr(addr):
                continue
            lbl = f"{addr}  [not probed]"
            self.resource_labels[lbl] = addr
            labeled.append(lbl)
            existing.add(key)
        return labeled

    def _reset_addr_tints(self):
        if hasattr(self, '_confirmed_slots'):
            self._confirmed_slots.clear()
        for slot in getattr(self, '_addr_slot_widgets', {}):
            self._set_addr_slot_confirmed(slot, False)

    def _identify_matchers_and_hints(self, include_ls340=True):
        use_340 = bool(include_ls340)
        all_matchers = {
            'LS350': lambda r: "MODEL350" in _idn_model_field(r),
            'LS340': lambda r: "MODEL340" in _idn_model_field(r),
        }
        req_matchers = {k: v for k, v in all_matchers.items() if k != 'LS340' or use_340}
        hints = [LAKESHORE350_ADDRESS_HINT]
        if self.heat_dev == "LS340":
            req_matchers.pop('LS350')
            hints = []
        if use_340:
            hints.append(LAKESHORE340_ADDRESS_HINT)
        return all_matchers, req_matchers, hints

    def _match_idn_slot(self, rep, all_matchers):
        for slot, fn in all_matchers.items():
            try:
                if fn(rep):
                    return slot
            except Exception:
                continue
        return None

    def _set_identify_btn_text(self, text):
        btn = getattr(self, 'identify_btn', None)
        if btn is not None:
            try: btn.config(text=text)
            except Exception: pass

    def _finalize_identify(self, matches, req_slots):
        missing = [s for s in req_slots if not matches.get(s)]
        if not missing:
            for slot in req_slots:
                self._set_addr_slot_confirmed(slot, True)
            if hasattr(self, '_confirmed_slots'):
                self._confirmed_slots = set(req_slots)
            self.log(f"Identify CHECK OK: all required instruments confirmed ({', '.join(req_slots)})")
        else:
            self._reset_addr_tints()
            self.log(f"WARN: Required instrument(s) NOT found during Identify: {', '.join(missing)}")
        lbl = getattr(self, 'lbl_conn', None)
        if lbl is not None:
            lbl.config(text="Identified: " + " | ".join(
                f"{k}=OK" if matches.get(k) else (f"{k}=?" if k in req_slots else f"{k} not used")
                for k in ('LS350', 'LS340')))

    def _scan_for_visa(self):
        self._reset_addr_tints()
        if self.ls350.rm is None:
            self.log("ERROR: PyVISA is not available.")
            return
        try:
            resources = list(self.ls350.rm.list_resources())
        except Exception as e:
            self.log(f"Scan error: {e}")
            return
        if not resources:
            self.log("No VISA instruments found.")
            return
        self.log(f"Found VISA resources: {resources}")
        self._scanned_resources = list(resources)
        self.resource_labels = {r: r for r in resources}
        self.ls350_cb['values'] = resources
        self.ls340_cb['values'] = resources
        for r in resources:
            if _is_gpib_address(r, LAKESHORE350_ADDRESS_HINT):
                self.ls350_cb.set(r)
            if _is_gpib_address(r, LAKESHORE340_ADDRESS_HINT):
                self.ls340_cb.set(r)

    def _identify_visa(self):
        if self._idn_busy:
            return
        use_340 = bool(self.use_ls340_var.get()) if hasattr(self, 'use_ls340_var') else True
        extra_hints = self._current_addr_hints()
        self._reset_addr_tints()
        self._idn_live_items = []
        self._idn_live_matches = {}
        self.resource_labels = {}
        self._idn_busy = True
        self._set_identify_btn_text("Identifying...")
        self._refresh_states()
        self.log("Identifying VISA resources via *IDN? (background, priority-ordered)...")
        threading.Thread(target=self._identify_worker, args=(None, use_340, extra_hints), daemon=True).start()
        self.root.after(60, self._poll_visa_queue)

    def _identify_worker(self, addrs=None, include_ls340=True, extra_hints=None):
        probe = None
        try:
            probe = LS350Control()
            if probe.rm is None:
                self._visa_queue.put(("err", "PyVISA is not available."))
                return
            if not addrs:
                addrs = list(probe.rm.list_resources())
            else:
                addrs = list(addrs)
            _all_m, req_matchers, hints = self._identify_matchers_and_hints(include_ls340)
            combined_hints = list(extra_hints or ()) + [h for h in hints if h not in (extra_hints or ())]
            req_slots = list(req_matchers.keys())

            def _on_step(idx, total, addr, reply, matched_slot):
                self._visa_queue.put(("idn_step", (idx, total, addr, reply, matched_slot)))

            replies = probe.identify_resources(addrs, priority_hints=combined_hints, on_result=_on_step, required_matchers=req_matchers)
            self._visa_queue.put(("idn_done", (replies, req_slots, addrs)))
        except Exception as e:
            self._visa_queue.put(("err", str(e)))
        finally:
            # Never call probe.rm.close(): PyVISA's ResourceManager is a shared
            # process-wide singleton, so closing it invalidates self.ls350.rm
            # and breaks subsequent Connect calls with InvalidSession.
            pass

    def _poll_visa_queue(self):
        try:
            self._drain_visa_queue()
        finally:
            self._refresh_states()
            if self._idn_busy:
                self.root.after(60, self._poll_visa_queue)

    def _drain_visa_queue(self):
        while True:
            try:
                kind, payload = self._visa_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "idn_step":
                idx, total, addr, rep, matched_slot = payload
                self._set_identify_btn_text(f"Identifying ({idx}/{total})...")
                all_m, _rm, _h = self._identify_matchers_and_hints(True)
                is_no = (not rep) or rep.startswith("[no reply") or rep.startswith("ERROR:")
                lbl = f"{addr}  [no reply]" if is_no else f"{addr}  [{rep[:36]}]"
                self.log(f"  [{idx}/{total}] {addr} -> {rep or '[no reply]'}")
                if not hasattr(self, '_idn_live_items'): self._idn_live_items = []
                if not hasattr(self, '_idn_live_matches'): self._idn_live_matches = {}
                self.resource_labels[lbl] = addr
                self._idn_live_items.append(lbl)
                slot_cbs = self._addr_slot_cbs()
                for cb in slot_cbs.values():
                    if cb is not None: cb['values'] = list(self._idn_live_items)
                if not is_no:
                    slot = matched_slot or self._match_idn_slot(rep, all_m)
                    if slot and (not self._idn_live_matches.get(slot) or (slot == 'LS340' and _is_gpib_address(addr, LAKESHORE340_ADDRESS_HINT))):
                        self._idn_live_matches[slot] = lbl
                        if slot_cbs.get(slot) is not None: slot_cbs[slot].set(lbl)
                continue
            self._idn_busy = False
            self._set_identify_btn_text("Identify (*IDN?)")
            if kind == "err":
                self.log(f"ERROR identifying VISA resources: {payload}")
            else:
                use_340 = bool(self.use_ls340_var.get()) if hasattr(self, 'use_ls340_var') else True
                all_m, req_m, _h = self._identify_matchers_and_hints(use_340)
                scanned = getattr(self, '_scanned_resources', [])
                if kind == "idn_done":
                    if len(payload) == 3:
                        replies, req_slots, scanned = payload
                        self._scanned_resources = list(scanned)
                    else:
                        replies, req_slots = payload
                    live_items = getattr(self, '_idn_live_items', None)
                    matches = dict(getattr(self, '_idn_live_matches', {}))
                else:
                    replies, req_slots, live_items, matches = payload, list(req_m.keys()), None, {}
                if not live_items:
                    labeled = []
                    self.resource_labels = {}
                    slot_cbs = self._addr_slot_cbs()
                    for addr, rep in replies.items():
                        is_no = (not rep) or rep.startswith("[no reply") or rep.startswith("ERROR:")
                        lbl = f"{addr}  [no reply]" if is_no else f"{addr}  [{rep[:36]}]"
                        self.log(f"  {addr} -> {rep or '[no reply]'}")
                        self.resource_labels[lbl] = addr
                        labeled.append(lbl)
                        if not is_no:
                            slot = self._match_idn_slot(rep, all_m)
                            if slot and (not matches.get(slot) or (slot == 'LS340' and _is_gpib_address(addr, LAKESHORE340_ADDRESS_HINT))):
                                matches[slot] = lbl
                    if labeled:
                        for cb in slot_cbs.values():
                            if cb is not None: cb['values'] = labeled
                        for slot, lbl in matches.items():
                            if slot_cbs.get(slot) is not None: slot_cbs[slot].set(lbl)
                slot_cbs = self._addr_slot_cbs()
                all_items = list(self._idn_live_items) if live_items else list(self.resource_labels.keys())
                before_n = len(all_items)
                all_items = self._append_unprobed_labels(all_items, scanned)
                if len(all_items) > before_n:
                    for cb in slot_cbs.values():
                        if cb is not None: cb['values'] = all_items
                self._finalize_identify(matches, req_slots)

    def _toggle_connect(self):
        if self.ls350.is_connected:
            self._cancel_poll()
            self.ls350.close()
            self.ls340.close()
            self.sensor_read_input = None
            self.display_read_ok = False
            self._clear_heater_known()
            self.lbl_conn.config(text="Disconnected (instrument states unchanged).")
            self.log("Disconnected from LS350 / LS340.")
            self._refresh_states()
            return
        try:
            self._connect()
        except Exception as e:
            hint = explain_visa_error(e)
            self.log(f"ERROR connecting: {e}" + (f"\nHINT: {hint}" if hint else ""))
            self.ls350.close()
            self.ls340.close()
            self._clear_heater_known()
            self._refresh_states()

    def _connect(self):
        self._clear_heater_known()
        if self.heat_dev == "LS340":
            addr = self._selected_addr(self.ls340_cb)
            if not addr:
                raise ValueError("Scan and pick the Lake Shore 340 VISA address first.")
            idn = self.ls350.connect(addr)
            self.ls350.clear_status()
            self.log(f"Connected LS340 (control + A/B): {idn}")
            self.lbl_conn.config(text=f"LS340 OK ({idn[:26]}) | LS350 not used")
            self._read_present_state()
            self._refresh_states()
            self._schedule_poll(200)
            return
        addr350 = self._selected_addr(self.ls350_cb)
        if not addr350:
            raise ValueError("Scan and pick the Lake Shore 350 VISA address first.")
        idn350 = self.ls350.connect(addr350)
        self.ls350.clear_status()
        self.log(f"Connected LS350: {idn350}")

        ls340_note = "LS340 disabled"
        if self.use_ls340_var.get():
            addr340 = self._selected_addr(self.ls340_cb)
            if addr340:
                if addr340 == addr350:
                    raise ValueError("LS350 and LS340 cannot share the same VISA address.")
                err340 = self.ls340.try_connect(addr340)
                if err340:
                    self.log(f"WARN: LS340 not answering ({err340}). The run goes on "
                             "without it; its log file flags the missing readings and "
                             "it is retried every 30 s.")
                    ls340_note = "LS340 not answering"
                else:
                    try:
                        self.ls340.clear_status()
                    except Exception:
                        pass
                    self.log(f"Connected LS340 (read-only A/B): {self.ls340.idn}")
                    ls340_note = f"LS340 OK ({self.ls340.idn[:26]})"
            else:
                self.ls340.close()
                self.log("WARN: LS340 logging ticked but no address picked; continuing with LS350 only.")
                ls340_note = "LS340 not selected"
        else:
            self.ls340.close()

        self.lbl_conn.config(text=f"LS350 OK | {ls340_note}")
        self._read_present_state()
        self._refresh_states()
        self._schedule_poll(200)

    def _read_present_state(self):
        """Read-only snapshot of LS350 heater setup, PID, ranges, and control input."""
        self._read_heater_setup(quiet=True)
        inp = self.input_var.get()
        try:
            pid_lines = []
            for n in self._run_outs():
                p, i, d = self.ls350.get_pid(n)
                mout = self.ls350.get_mout(n)
                rng = self.ls350.get_heater_range(n)
                sp = self.ls350.get_setpoint(n)
                self.log(
                    f"{self.heat_dev} Out {n}: SP={sp:.3f} K, PID={p:g}/{i:g}/{d:g}, "
                    f"MOUT={mout:g}%, R{rng} ({format_power(range_power(rng, self._out_full_power(n)))})"
                )
                pid_lines.append(f"O{n}:{p:g}/{i:g}/{d:g}")
            self.present["PID"].config(text="\n".join(pid_lines))
            itype = self.ls350.get_input_type(inp)
            crv = self.ls350.get_input_curve(inp)
            if self.heat_dev == "LS340":
                self.log(f"LS340 Input {inp}: sensor type code {itype['type340']}, curve={crv}")
                return
            sname = LS350Control.SENSOR_TYPES.get(itype['sensor'], str(itype['sensor']))
            uname = LS350Control.UNITS.get(itype['units'], str(itype['units']))
            self.log(f"LS350 Input {inp}: {sname}, units={uname}, curve={crv}")
            if itype['units'] != 1:
                self.log(f"WARN: LS350 Input {inp} is not in Kelvin ({uname}); Start will refuse until set to Kelvin.")
        except Exception as e:
            self.log(f"WARN: partial status snapshot: {e}")

    def _update_pid_tile(self):
        if not self.ls350.is_connected:
            return
        try:
            lines = []
            for n in self._run_outs():
                p, i, d = self.ls350.get_pid(n)
                lines.append(f"O{n}:{p:g}/{i:g}/{d:g}")
            self.present["PID"].config(text="\n".join(lines))
        except Exception:
            pass

    def _browse_save_dir(self):
        path = filedialog.askdirectory()
        if path:
            self.save_dir = path
            short = path if len(path) <= 44 else "..." + path[-41:]
            self.lbl_save_dir.config(text=short)
            self.log(f"Save directory: {path}")

    # ------------------------------------------------------- start / stop ramp

    def start_ramp(self):
        if self.is_running:
            return
        htr_limit_code, htr_limit_user, htr_rated_w = None, 0.0, None
        if self.heat_dev == "LS350":
            try:
                htr_limit_code, htr_limit_user, htr_rated_w = validate_out1_limit_inputs(
                    self.htr_edit_var.get(),
                    self.htr_cur_var.get(),
                    self.htr_user_entry.get(),
                    self.htr_rated_entry.get(),
                )
            except ValueError as e:
                self.log(f"ERROR starting ramp: {e}")
                self._beep()
                self._set_status(f"ERROR: {str(e)[:60]}", self.CLR_ACCENT_RED)
                return
        touched = ()
        try:
            if not self.ls350.is_connected:
                self._connect()
            self._cancel_poll()

            target = float(self.entries['target'].get())
            rate = float(self.entries['rate'].get())
            tol = float(self.entries['tol'].get())
            dwell = float(self.entries['dwell'].get())
            raw_delay = float(self.entries['delay'].get())
            max_temp = float(self.entries['max_temp'].get())
            if not all(math.isfinite(v) for v in (target, rate, tol, dwell, raw_delay, max_temp)):
                raise ValueError("All numeric ramp parameters must be finite numbers.")
            delay = max(0.2, raw_delay)
            inp = self.input_var.get()

            if not (0.001 <= rate <= 100):
                raise ValueError("Ramp rate must be 0.1-100 K/min on a Model 340."
                                 if self.heat_dev == "LS340" else
                                 "Ramp rate must be 0.001-100 K/min on a Model 350.")
            if target <= 0 or target >= max_temp:
                raise ValueError(f"Target ({target} K) must be > 0 and below safety max ({max_temp} K).")
            if tol <= 0 or dwell < 0:
                raise ValueError("Tolerance must be > 0 and dwell >= 0.")

            # Read-only safety checks BEFORE any write
            itype = self.ls350.get_input_type(inp)
            if itype['units'] != 1:
                raise RuntimeError(
                    f"LS350 Input {inp} is in {LS350Control.UNITS.get(itype['units'])}, not Kelvin. "
                    "Set Preferred Units to Kelvin in Section 5 first."
                )
            if itype['sensor'] == 2 and target < PT100_MIN_USEFUL_K:
                self.log(
                    f"WARN: Input {inp} is a platinum RTD (PT-100). Below about "
                    f"{PT100_MIN_USEFUL_K:g} K it barely changes resistance, so the "
                    f"{target:g} K target and any zone below it cannot be controlled "
                    "on this sensor. Fit a Cernox or diode for low-T work."
                )

            rdgst_now = self.ls350.get_reading_status(inp)
            if rdgst_now:
                raise RuntimeError(f"{self.heat_dev} Input {inp} reading is invalid ({rdgst_now}).")
            current_t = self.ls350.get_temperature(inp)
            if current_t >= max_temp:
                raise RuntimeError(f"Current temperature {current_t:.2f} K is already >= safety max {max_temp:g} K.")

            mode = self.pid_mode_var.get()
            if mode == 'zones':
                self.zones = self._collect_zones()
                fixed_cfg = None
                self.run_outputs = tuple(sorted({n for z in self.zones for n in HEATER_OUTPUTS[z[1]]}))
            else:
                fixed_cfg = self._fixed_settings()
                self.zones = []
                self.run_outputs = tuple(sorted(fixed_cfg.keys()))

            for n in self.run_outputs:
                code, msg = self.ls350.get_heater_status(n)
                if code != 0:
                    raise RuntimeError(
                        f"{self.heat_dev} Out {n} heater fault HTRST? {code}: {msg}. "
                        "Check heater wiring before pressing Start again."
                    )

            if self.heat_dev == "LS340":
                lim = self.ls350.get_control_limits()
                if target > lim['sp_limit']:
                    raise ValueError(f"Target {target:g} K is above the LS340 setpoint limit "
                                     f"{lim['sp_limit']:g} K (CLIMIT). Raise it on the LS340 first.")
                rng_max = max([z[2][4] for z in self.zones] if mode == 'zones'
                              else [v[4] for v in fixed_cfg.values()])
                if rng_max > lim['max_range']:
                    raise ValueError(f"Heater range {rng_max} is above the LS340 maximum range "
                                     f"{lim['max_range']} (CLIMIT). Use a lower range.")

            # Check LS340 heater state so two loops never fight (non-fatal if LS340 silent)
            rng340 = 0
            if self.heat_dev == "LS350" and self.ls340.is_connected:
                try:
                    rng340 = self.ls340.get_heater_range()
                except Exception as e:
                    self.log(f"WARN: could not read LS340 heater range ({e}); continuing.")
            if rng340 != 0:
                if self.ls340_off_start_var.get():
                    try:
                        self.ls340.ensure_heater_off()
                        self.log(f"LS340 heater was on range {rng340}; turned OFF (RANGE 0 verified).")
                    except Exception as e:
                        self.log(f"WARN: LS340 heater-off failed ({e}); check its front panel.")
                elif not self._ask(
                    "LS340 Heater Active",
                    f"Lake Shore 340 heater is currently ON (range {rng340}).\n"
                    "Two loops heating one CCR cold head can fight each other.\n"
                    "Continue anyway?",
                ):
                    self._schedule_poll(300)
                    return

            asked_rate = rate
            dyn_rate_on = self.dynamic_rate_var.get()
            if dyn_rate_on and self.heat_dev == "LS340":
                self.log("Note: 'Change the ramp rate with temperature' applies to LS350 only; ignored in LS340 mode.")
                dyn_rate_on = False
            if dyn_rate_on:
                dyn_caps, dyn_default = parse_rate_table(self.rate_table_entry.get())
                if any(min(asked_rate, r) < 0.001 for _, r in dyn_caps) or min(asked_rate, dyn_default) < 0.001:
                    raise ValueError("Ramp rate in rate table must be at least 0.001 K/min on a Model 350.")
                rate, dyn_band = dynamic_rate_for(asked_rate, current_t, dyn_caps, dyn_default)
                if abs(rate - asked_rate) > 1e-9:
                    self.log(f"Dynamic rate by T: starting at {rate:g} K/min (asked {asked_rate:g} K/min, T={current_t:.2f} K).")
                self._dyn_rate = {
                    'enabled': True, 'asked_rate': asked_rate,
                    'caps': dyn_caps, 'default': dyn_default, 'band': dyn_band,
                }
            else:
                self._dyn_rate = {'enabled': False}
                if self.rate_cap_var.get():
                    caps, default_cap = parse_rate_table(self.rate_table_entry.get())
                    cap = rate_cap_for(min(current_t, target), caps, default_cap)
                    if rate > cap:
                        self.log(f"Rate capped from {rate:g} to {cap:g} K/min by rate table.")
                        rate = cap
            if self.heat_dev == "LS340" and rate < LS340HeaterControl.MIN_RATE:
                raise ValueError(f"The LS340 cannot ramp slower than 0.1 K/min (asked: {rate:g}).")

            self.params = {
                'target': target, 'rate': rate, 'tol': tol, 'dwell': dwell,
                'delay': delay, 'max_temp': max_temp, 'input': inp,
                'mode': mode, 'hold': self.hold_var.get(),
                'controllers': self.ctrl_mode_var.get(), 'heater': self.heater_sel_var.get(),
                'label_a': self.ls340_label_a.get().strip() or DEFAULT_LS340_LABEL_A,
                'label_b': self.ls340_label_b.get().strip() or DEFAULT_LS340_LABEL_B,
                'smooth_zone': bool(getattr(self, 'smooth_zone_var', None) and self.smooth_zone_var.get()),
                'scale_pid_to_limit': bool(
                    self.heat_dev == "LS350"
                    and getattr(self, 'scale_pid_var', None)
                    and self.scale_pid_var.get()
                ),
            }
            if dyn_rate_on:                       # for the metadata file
                self.params.update(dynamic_rate=True, rate_asked=asked_rate,
                                   rate_table=self.rate_table_entry.get().strip())

            # Reset plots, state, and open CSV BEFORE writing to LS350
            for lst in self.data_storage.values():
                lst.clear()
            self._clear_event_markers()
            self._clear_plot_for_new_run()
            self.handover_state = HandoverState()
            self.ls350.__dict__.setdefault("last_pid", {}).clear()
            self.ls350.__dict__.setdefault("last_mout", {}).clear()
            self.ls350.__dict__.setdefault("last_range", {}).clear()
            self.lag_watchdog = LagWatchdog(enabled=self.lag_guard_var.get())
            self.lag_retry = None        # a pause or resume that was not fully sent
            self.stable_since = None
            self.reached = False
            self.compliance_logged = False
            self.sat_since = None
            self.sat_warned = set()
            self.ls350_misses = 0
            self._switch = None                   # heater change that lost a command
            self.ls350_invalid = 0
            self.ls340_high_warned = False
            self.start_time = time.time()
            self._open_data_file()

            # Hardware TLIMIT backstop (never raises a lower limit), Out 1 limit, and read-only Start checks
            start_status_warnings = []
            out1_changed = False
            if self.heat_dev == "LS350":
                touched = (1, 2)
                self.ls350.on_range = {1: 0, 2: 0}      # what was on before Start is no trip
                self.ls350._tlimit_op = None           # not the one of a Start that failed
                eff_tl = None
                if self.tlimit_var.get():
                    eff_tl, _, tl_msg = self.ls350.apply_tlimit(inp, max_temp)
                    self.log(tl_msg)
                self._clear_heater_known()
                if self.htr_edit_var.get():
                    htr_cfg, lim_msg = self.ls350.apply_out1_limit(htr_limit_code, htr_limit_user)
                    out1_changed = bool(getattr(self.ls350, "last_out1_limit_changed", False))
                    self.log(lim_msg)
                else:
                    htr_cfg = self.ls350.get_heater_setup(1)
                    if htr_cfg['resistance'] != 1:
                        self.log("WARNING: LS350 Output 1 HTRSET is 50 ohm, but the CCR heaters are "
                                 "25 ohm. 'Send HTRSET 1' writes 25 ohm.")
                self.heater_cfg.update(htr_cfg, known=True, read_at=datetime.now().strftime("%H:%M"))
                self._refresh_out1_limit_label()
                self._refresh_range_labels()
                check_out1_rated_power(htr_cfg, htr_rated_w)
                scale_on = bool(self.params.get('scale_pid_to_limit'))
                if scale_on:
                    for note in out1_scale_start_notes(htr_cfg):
                        self.log(note)
                scaled_ok = scale_on and out1_limit_scale_factor(htr_cfg) is not None
                for note in out1_start_notes(htr_cfg):
                    if not (scaled_ok and note.startswith("The preset PID is meant for 1 A.")):
                        self.log(note)
                for w in self.ls350.start_warnings(inp, target, max_temp, tlimit_k=eff_tl):
                    self.log(f"WARN: {w}")
                    if w.startswith(self.ls350.START_STATUS_WARNING_PREFIXES):
                        start_status_warnings.append(w)
                pw_warn = out1_low_power_warning(
                    out1_full_power(htr_cfg['resistance'], htr_cfg['max_current'], htr_cfg['user_current']),
                    target,
                ) if 1 in self.run_outputs and target > current_t else None
                if pw_warn:
                    self.log(f"WARN: {pw_warn}")
                    start_status_warnings.append(pw_warn)

            warn = self.meta.update(
                heater_settings=build_heater_settings(
                    preset=self.preset_var.get() if mode == 'zones' else None,
                    zones=self.zones if mode == 'zones' else (),
                    mode=mode,
                    htr_cfg=self.heater_cfg if self.heater_cfg.get('known') else None,
                    out1_limit_changed=out1_changed,
                    rate_asked=asked_rate,
                    rate_applied=rate,
                    rate_cap_on=bool(self.rate_cap_var.get()),
                    rate_table=self.rate_table_entry.get().strip() or RATE_TABLE_CCR_SLOW,
                    lag_guard=bool(self.lag_guard_var.get()),
                    match_pid_to_limit=bool(self.params.get('scale_pid_to_limit')),
                    keep_power_at_zone_change=bool(self.params.get('smooth_zone')),
                    rate_by_temperature=bool(self.params.get('dynamic_rate')),
                    start_record=getattr(self.ls350, "start_record", None) if self.heat_dev == "LS350" else None,
                    out2_display=self.heater_cfg.get('display2') if self.heat_dev == "LS350" else None,
                    fixed_settings=fixed_cfg if mode == 'fixed' else None,
                ),
                heater_changes=[],
            )
            if warn:
                self.log(f"WARN: {warn}")

            # Safe Start sequence (matches v9.1):
            # 1) Heaters OFF, 2) OUTMODE, 3) Pin setpoints to T_now,
            # 4) Apply PID/MOUT/RANGE, 5) Re-pin & start ramp.
            touched = (1, 2)
            self.ls350.on_range = {1: 0, 2: 0}      # what was on before Start is no trip
            for n in (1, 2):
                self.ls350.set_heater_range(n, 0)
                self.ls350.set_mout(n, 0.0)
            # Prepare the output that heats first last (30 Dec 2026): on a
            # Model 350 with firmware 1.7, OUTMODE on the same input may clear
            # the other output's input (likely, not proven).
            first = (HEATER_OUTPUTS[self.zones[select_zone(self.zones, current_t)][1]]
                     if mode == 'zones' else self.run_outputs)
            for n in sorted(self.run_outputs, key=lambda n: n in first):
                self.ls350.prepare_output(n, inp)
            self._both_allowed = False
            uses_both = (any(z[1] == 3 for z in self.zones)
                         if mode == 'zones' else self.run_outputs == (1, 2))
            if self.heat_dev == "LS350" and uses_both:
                want = self.ls350.INPUT_NUMBERS[inp]
                if any(self.ls350.get_output_mode(n)["input"] != want for n in (1, 2)):
                    raise RuntimeError(
                        f"The LS350 did not let input {inp} control Out 1 and Out 2 together. "
                        "Use one output per zone."
                    )
                self._both_allowed = True
            self.ls350.pin_setpoints(self.run_outputs, current_t)

            scale_on = bool(self.heat_dev == "LS350" and self.params.get('scale_pid_to_limit'))
            if mode == 'zones':
                idx = select_zone(self.zones, current_t)
                z = self.zones[idx]
                active_outs = HEATER_OUTPUTS[z[1]]
                for n in (1, 2):
                    if n not in active_outs:
                        self.ls350.pin_idle(n, current_t, stop_ramp_first=True)
                sent_notes = []
                for n in active_outs:
                    cfg = z[2] if n == 1 else z[3]
                    mout_val = 0.0 if cfg[3] == MOUT_AUTO else float(cfg[3])
                    p_send, m_send = scale_out1_pid_mout(
                        n, cfg[0], mout_val, self.heater_cfg, enabled=scale_on,
                    )
                    self.ls350.send_output_settings(n, p_send, cfg[1], cfg[2], m_send, cfg[4])
                    self.handover_state.active_range[n] = int(cfg[4])
                    self.handover_state.active_mout[n] = m_send
                    if scale_on and n == 1 and (p_send, m_send) != (float(cfg[0]), mout_val):
                        sent_notes.append(f"Out 1 sent P{p_send:g}/I{cfg[1]:g}/D{cfg[2]:g} MOUT={m_send:g}% R{cfg[4]}")
                t_fresh = self.ls350.get_temperature(inp)
                self.ls350.start_ramp(list(active_outs), target, rate, t_fresh)
                self.handover_state.active_zone = idx
                self.handover_state.active_output = active_outs[0] if len(active_outs) == 1 else None
                record_active_zone_spec(self.handover_state, z)
                self._applied_zones = list(self.zones)
                self._zone_applied_text = ""
                ztxt = self._zone_text(z)
                self.lbl_zone_status.config(text=f"Active zone {idx + 1}: {ztxt}")
                extra_s = ("; " + "; ".join(sent_notes)) if sent_notes else ""
                self.log(f"START ZONE {idx + 1} at T={t_fresh:.3f} K: {ztxt}{extra_s}")
                self._csv_note(f"start zone {idx + 1}: {ztxt}{extra_s}")
            else:
                for n, vals in fixed_cfg.items():
                    p_send, m_send = scale_out1_pid_mout(
                        n, vals[0], vals[3], self.heater_cfg, enabled=scale_on,
                    )
                    self.ls350.send_output_settings(n, p_send, vals[1], vals[2], m_send, vals[4])
                    self.handover_state.active_range[n] = int(vals[4])
                    self.handover_state.active_mout[n] = m_send
                    if scale_on and n == 1 and (p_send, m_send) != (float(vals[0]), float(vals[3])):
                        self.log(f"START Out 1 sent P{p_send:g}/I{vals[1]:g}/D{vals[2]:g} MOUT={m_send:g}% R{vals[4]}")
                active_outs = sorted(fixed_cfg.keys())
                t_fresh = self.ls350.get_temperature(inp)
                self.ls350.start_ramp(active_outs, target, rate, t_fresh)
                self.handover_state.active_output = active_outs[0] if len(active_outs) == 1 else None
                self._applied_zones = None
                self._zone_applied_text = ""
                self.lbl_zone_status.config(text="Active zone: -- (fixed setting)")

            self._update_pid_tile()
            set_keep_awake(True)
            self.ls340_last_logged_err = 0
            self._heater_off_unconfirmed = False
            self.is_running = True
            if start_status_warnings:
                self._set_status(" | ".join(start_status_warnings), self.CLR_STABLE_WAIT)
            else:
                self._set_status(
                    f"RAMPING TO {target:g} K @ {rate:g} K/min", self.CLR_OK_GREEN
                )
            self._update_heater_pill(self.handover_state.active_range)
            self._refresh_states()
            self._schedule_poll(200)
        except Exception as e:
            self.log(f"ERROR starting ramp: {e}")
            set_keep_awake(False)
            self.is_running = False
            if touched:
                if self.ls350.is_connected:
                    probs = self.ls350.safe_off(outputs=touched, verify=True)
                    if probs:
                        self._heater_off_unconfirmed = True
                        self.log(f"CRITICAL: partial-start heater-off issues: {'; '.join(probs)}")
                    else:
                        self._heater_off_unconfirmed = False
                        self.log(f"Partial start aborted cleanly: {self.heat_dev} heater(s) OFF.")
                else:
                    self._heater_off_unconfirmed = True
                    self.log(f"CRITICAL: partial-start aborted while {self.heat_dev} disconnected; heater state unknown.")
            self._close_data_file(status=f"start failed: {e}")
            if touched:
                self._beep()                      # no pop-up here
            if getattr(self, "_heater_off_unconfirmed", False):
                self._set_status(f"HEATER OFF NOT CONFIRMED — CHECK {self.heat_dev} FRONT PANEL", self.CLR_ACCENT_RED)
            else:
                self._set_status(f"ERROR: {str(e)[:60]}", self.CLR_ACCENT_RED)
            self._refresh_out1_limit_label()
            self._refresh_range_labels()
            self._refresh_states()
            if self.ls350.is_connected:
                self._schedule_poll(500)
            if not touched:
                messagebox.showerror("Start Error", str(e))

    def stop_ramp(self, reason="Stopped by user", turn_off=True, banner_color=None):
        was_running = self.is_running
        self.is_running = False
        self._applied_zones = None
        self._zone_applied_text = ""
        self._dyn_rate = {'enabled': False}
        self._cancel_poll()
        set_keep_awake(False)
        ok = True
        if turn_off:
            if self.ls350.is_connected:
                probs = self.ls350.safe_off(outputs=(1, 2), verify=True)
                if probs:
                    ok = False
                    self._heater_off_unconfirmed = True
                    self.log(f"CRITICAL WARNING during heater shutdown: {'; '.join(probs)}")
                else:
                    self._heater_off_unconfirmed = False
                    self.log(("Both LS350 heaters" if self.heat_dev == "LS350" else "LS340 heater")
                             + " OFF (RANGE 0 verified, RAMP 0, MOUT 0).")
            elif was_running or self._heater_off_unconfirmed:
                ok = False
                self._heater_off_unconfirmed = True
                self.log(f"CRITICAL WARNING: {self.heat_dev} disconnected during heater shutdown; heater state unknown.")
        if was_running:
            self._csv_note(reason)
        self._close_data_file(status=reason)
        if not ok:
            self._beep()
            self._set_status(f"HEATER OFF NOT CONFIRMED — CHECK {self.heat_dev} FRONT PANEL", self.CLR_ACCENT_RED)
        else:
            self._set_status(reason.upper(), banner_color or self.CLR_FRAME_BG)
        self._update_heater_pill({1: 0, 2: 0})
        if not ok:
            self.lbl_heater_pill.config(text=f"HEATER STATE UNKNOWN: CHECK {self.heat_dev}", bg=self.CLR_ACCENT_RED)
        self._refresh_states()
        if self.ls350.is_connected:
            self._schedule_poll(self.IDLE_POLL_MS)
        return ok

    # ------------------------------------------------------- polling & handover

    def _schedule_poll(self, delay_ms):
        self._cancel_poll()
        self.poll_job = self.root.after(int(delay_ms), self._poll_tick)

    def _cancel_poll(self):
        if self.poll_job is not None:
            try:
                self.root.after_cancel(self.poll_job)
            except Exception:
                pass
            self.poll_job = None

    def _poll_tick(self):
        self.poll_job = None
        if not self.ls350.is_connected:
            return
        if self.is_running:
            self._monitoring_tick()
        else:
            self._idle_tick()

    def _idle_tick(self):
        inp = self.input_var.get()
        try:
            temp = self.ls350.get_temperature(inp)
            sp = self.ls350.get_setpoint(1)
            self._show_temp('350', temp)
            self.present["Setpoint"].config(text=f"{sp:.3f} K")
            for n in (1, 2):
                pct = self.ls350.get_heater_output(n)
                rng = self.ls350.get_heater_range(n)
                self.present[f"Output {n}"].config(text=self._heater_text(n, pct, rng))
        except Exception as e:
            self.log(f"Idle read stopped: {e}")
            self.ls350.close()
            self.ls340.close()
            self._clear_heater_known()
            self._refresh_states()
            return
        ta, tb, sa, sb = self.ls340.read_ab()
        for msg in self.ls340.pop_events():          # LS340 recovery steps
            self.log(msg)
        self._update_ls340_tiles(ta, tb, sa, sb)
        self._refresh_rate_hint()
        self._schedule_poll(self.IDLE_POLL_MS)

    def _retry_later(self, error):
        """The heating controller did not answer: keep the run, wait longer each
        time. Giving up could not switch its heater off either."""
        n = self.ls350_misses
        dev = self.heat_dev
        wait = max(self.LS340_RETRY_S[min(n, len(self.LS340_RETRY_S)) - 1], self.params['delay'])
        self.log(f"WARN: {dev} not answering ({n}): {error}. Its heater may still be ON. "
                 f"Next try in {wait:g} s.")
        self._set_status(f"{dev} NOT ANSWERING, HEATER MAY BE ON: TRY {n + 1} IN {wait:g} s",
                         self.CLR_ACCENT_RED)
        if n == 1:
            self._beep()
            self._csv_note(f"{dev} not answering; retrying")
        if dev == "LS350":
            # The LS340 class reopens its own link; here the old session stays
            # if no new one opens. Short timeout: this is the window's thread.
            if n >= self.MAX_LS350_MISSES:
                try:
                    self.ls350._reopen()
                except Exception:
                    pass
            self.ls350._set_timeout(2000)
        self._schedule_poll(int(wait * 1000))

    def _on_link_back(self):
        text = f"{self.heat_dev} communications recovered after {self.ls350_misses} missed reading(s)."
        self.log(text)
        if self.heat_dev == "LS350":
            self.ls350._set_timeout(self.ls350.timeout_ms)
        self._csv_note(text)
        # Nothing was seen during the gap: time the dwell and saturation afresh.
        self.stable_since = None
        self.sat_since = None
        self.handover_state.out1_sat_since = None
        p = self.params
        self._set_status(f"HOLDING AT {p['target']:g} K (HEATER ON)" if self.reached
                         else f"RAMPING TO {p['target']:g} K @ {p['rate']:g} K/min", self.CLR_OK_GREEN)

    def _monitoring_tick(self):
        inp = self.params['input']
        elapsed = time.time() - self.start_time
        self.lbl_elapsed.config(text=format_elapsed(elapsed))
        note_parts = []
        temp, rdgst350 = math.nan, ""
        try:
            temp = self.ls350.get_temperature(inp)
            rdgst350 = self.ls350.get_reading_status(inp)
            active_out = self.handover_state.active_output or 1
            sp = self.ls350.get_setpoint(active_out)
            htr = {1: self.ls350.get_heater_output(1), 2: self.ls350.get_heater_output(2)}
            rng = {1: self.ls350.get_heater_range(1), 2: self.ls350.get_heater_range(2)}
            if self.ls350_misses:
                self._on_link_back()
            self.ls350_misses = 0
        except Exception as e:
            max_t = self.params['max_temp']
            if not rdgst350 and math.isfinite(temp) and temp >= max_t:
                # The cutoff also works when a later reply is missing or wrong.
                self.log(f"SAFETY CUTOFF: {self.heat_dev} T={temp:.3f} K >= {max_t:g} K "
                         f"({self.heat_dev} replies incomplete: {e})")
                self._beep()
                self.stop_ramp(reason=f"Safety cutoff at {temp:.2f} K", turn_off=True,
                               banner_color=self.CLR_ACCENT_RED)
                return
            self.ls350_misses += 1
            self._retry_later(e)
            return

        # HTRST? clears itself when read (350 manual, HTRST?): a fault is used in
        # this reading. Out 2 compliance is a live state that switches nothing off.
        faults = {}
        for n in self.run_outputs:
            try:
                code, msg = self.ls350.get_heater_status(n)
            except Exception:
                continue
            if code == 0:
                continue
            note_parts.append(f"out{n}_htrst_{code}")
            compliance = self.heat_dev == "LS350" and n == 2 and code == 2
            if not compliance:
                faults[n] = f"HTRST? {code}: {msg}"
            if not (compliance and self.compliance_logged):
                self.log(f"ERROR: {self.heat_dev} Out {n} HTRST? {code}: {msg}")
                self._beep()
            self.compliance_logged = self.compliance_logged or compliance

        # Auxiliary LS340 read (isolated, never raises)
        ta, tb, sa, sb = self.ls340.read_ab()
        for msg in self.ls340.pop_events():          # LS340 recovery steps
            self.log(msg)
        if self.ls340.is_requested:
            n, last = self.ls340.consecutive_errors, self.ls340_last_logged_err
            if n > last:
                # Only a growing count: it stands still between recovery tries.
                if n in (1, 3) or n % 10 == 0:
                    self.log(f"WARN LS340 read ({n}): {self.ls340.last_error}")
                self.ls340_last_logged_err = n
            elif n == 0 and last > 0 and not self.ls340.dropout:
                self.log("LS340 communications recovered.")
                self.ls340_last_logged_err = 0

        # Pin idle output setpoint to T_meas so its integrator cannot wind up
        t_valid = (not rdgst350) and math.isfinite(temp)
        if t_valid:
            self.ls350_invalid = 0
        else:
            self.ls350_invalid = getattr(self, "ls350_invalid", 0) + 1
            bad_reason = rdgst350 or f"non-finite T={temp}"
            n_bad = self.ls350_invalid
            if n_bad in (1, 3) or n_bad % 10 == 0:
                self.log(f"WARN {self.heat_dev} bad reading, {n_bad} in a row: {bad_reason}")
            # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
            # it does not make sense for our setups. A sensor or controller can give bad
            # readings for a while and then recover, and a stop throws away a good run.
            # Bad readings are only logged and flagged. While they last the software
            # cutoff cannot see the temperature, so check the heater if this is logged.

        if (t_valid and self.params['mode'] == 'zones' and self._switch is None
                and self.handover_state.active_output in (1, 2)):
            idle_out = 2 if self.handover_state.active_output == 1 else 1
            if idle_out in self.run_outputs:
                try:
                    self.ls350.pin_idle(idle_out, temp, stop_ramp_first=False)
                except Exception:
                    pass

        # Safety cutoff check (LS350 valid reading only; LS340 never stops the run)
        max_t = self.params['max_temp']
        if t_valid and temp >= max_t:
            self._csv_row(elapsed, sp, temp, ta, tb, rdgst350, sa, sb, htr, rng, "safety cutoff")
            self.log(f"SAFETY CUTOFF: {self.heat_dev} T={temp:.3f} K >= {max_t:g} K!")
            self._beep()
            self.stop_ramp(reason=f"Safety cutoff at {temp:.2f} K", turn_off=True, banner_color=self.CLR_ACCENT_RED)
            return

        # HEATER-TRIP-1 (26 Dec 2026): a tripped heater ends the run. Before, the
        # next zone, handover or upshift sent its RANGE and switched it on again.
        trip = self._heater_trip(rng, faults, rdgst350)
        if trip:
            self._csv_row(elapsed, sp, temp, ta, tb, rdgst350, sa, sb, htr, rng, "; ".join(note_parts + [trip]))
            self._stop_for_trip(trip)
            return
        for ch_name, ch_val, ch_st in (("A", ta, sa), ("B", tb, sb)):
            if ch_st == "OK" and math.isfinite(ch_val) and ch_val >= max_t + 15.0:
                if not self.ls340_high_warned:
                    self.ls340_high_warned = True
                    self.log(f"WARN: LS340 {ch_name}={ch_val:.2f} K is above {max_t + 15:g} K "
                             f"(logged only; the run is controlled from the {self.heat_dev}).")

        if not t_valid:
            note_parts.append(f"{self.heat_dev} RDGST: {rdgst350 or f'non-finite T={temp}'}")
        else:
            # Optional lag watchdog (opt-in)
            lag_act, self.lag_retry = ((None, self.lag_retry) if self._switch else
                                       (self.lag_watchdog.check(temp, sp, self.params['rate']) or self.lag_retry, None))
            if lag_act == "pause" and not self.reached:
                try:
                    for n in (1, 2):      # a zone may heat with both
                        if n == active_out or self.handover_state.active_range.get(n, 0):
                            self.ls350.set_ramp_paused(n, True)
                    msg = f"WARN LagWatchdog paused ramp (|SP-T|={abs(sp - temp):.2f} K)"
                    self.log(msg)
                    note_parts.append("lag_pause")
                except Exception as e:
                    # Not sent: tried again at the next reading.
                    self.lag_retry = "pause"
                    self.log(f"WARN lag guard pause not sent ({e}); trying again.")
            elif lag_act == "resume" and not self.reached:
                try:
                    for n in (1, 2):      # a zone may heat with both
                        if n == active_out or self.handover_state.active_range.get(n, 0):
                            self.ls350.set_ramp_paused(n, False, self.params['rate'], self.params['target'])
                    self.log(f"LagWatchdog resumed ramp (|SP-T|={abs(sp - temp):.2f} K).")
                    note_parts.append("lag_resume")
                except Exception as e:
                    # Not sent: tried again at the next reading.
                    self.lag_retry = "resume"
                    self.log(f"WARN lag guard resume not sent ({e}); trying again.")

            # Ramp any seeded "auto" MOUT back to 0 (after a handover / range change)
            self._run_mout_bleed()

            # Dual-heater zone / bumpless handover evaluation
            if self.params['mode'] == 'zones' and self.zones:
                action = self._switch or handover_decision(
                    self.handover_state, self.zones, temp, sp, htr,
                    out1_full_w=self._out_full_power(1),
                    out2_full_w=self._out_full_power(2),
                    display_is_power=self._display_flags(),
                    tol=self.params['tol'],
                )
                if (action is not None and action["action"] == "upshift" and self.heat_dev == "LS340"
                        and action["to_range"] > self.ls350.max_range):
                    action = None             # above the LS340's own maximum range
                if action is not None:
                    try:
                        ev = self._execute_handover_action(action, temp, sp, rng, elapsed)
                    except HeaterTripped as e:
                        rng[e.output] = 0
                        self.ls350.__dict__.setdefault("last_range", {})[e.output] = 0
                        trip = self._trip_text(e.output, 0, rdgst350, detail=str(e))
                        self._csv_row(elapsed, sp, temp, ta, tb, rdgst350, sa, sb, htr, rng, "; ".join(note_parts + [trip]))
                        self._stop_for_trip(trip)
                        return
                    if ev:
                        note_parts.append(ev)
                    if self._switch and self._switch.get("refused", 0) >= self.MAX_SWITCH_REFUSED:
                        self._csv_row(elapsed, sp, temp, ta, tb, rdgst350, sa, sb, htr, rng, "; ".join(note_parts))
                        self._beep()
                        self.stop_ramp(reason=f"{self.heat_dev} refused a heater change: {ev}", turn_off=True,
                                       banner_color=self.CLR_ACCENT_RED)
                        return

            # Saturation warning (120 s at 100 % below setpoint, logged once per zone)
            self._check_saturation(temp, sp, htr, rng)

            # Stability / completion check
            if abs(temp - self.params['target']) <= self.params['tol']:
                if self.stable_since is None:
                    self.stable_since = time.time()
                    if not self.reached:
                        self.log(f"Entered +/-{self.params['tol']:g} K band; dwell {self.params['dwell']:g} s started.")
                held_s = time.time() - self.stable_since
                if not self.reached:
                    if held_s >= self.params['dwell']:
                        self.reached = True
                        self._beep()
                        if self.params['hold']:
                            self.log(f"Target {self.params['target']:g} K reached; holding at target.")
                            self._set_status(f"HOLDING AT {self.params['target']:g} K (HEATER ON)", self.CLR_OK_GREEN)
                            note_parts.append("target reached (holding)")
                        else:
                            self._csv_row(elapsed, sp, temp, ta, tb, rdgst350, sa, sb, htr, rng, "target reached")
                            self.log(f"Target {self.params['target']:g} K reached; turning heaters OFF.")
                            self.stop_ramp(
                                reason=f"Complete: {self.params['target']:g} K reached (heaters off)",
                                turn_off=True, banner_color=self.CLR_OK_GREEN,
                            )
                            return
                    else:
                        self._set_status(
                            f"IN BAND AT {self.params['target']:g} K — DWELL {held_s:.0f}/{self.params['dwell']:.0f} s",
                            self.CLR_STABLE_WAIT,
                        )
            else:
                if self.stable_since is not None and not self.reached:
                    self.log("Left tolerance band; dwell timer reset.")
                    self._set_status(
                        f"RAMPING TO {self.params['target']:g} K @ {self.params['rate']:g} K/min",
                        self.CLR_OK_GREEN,
                    )
                self.stable_since = None

            rate_ev = self._maybe_update_dynamic_rate(temp)
            if rate_ev:
                note_parts.append(rate_ev)

        # Update UI cards, CSV, and plot
        disp1, disp2 = self._display_flags()
        w1 = watts_from_output(htr[1], range_power(rng[1], self._out_full_power(1)), display_is_power=disp1)
        w2 = watts_from_output(htr[2], range_power(rng[2], self._out_full_power(2)), display_is_power=disp2)

        self._show_temp('350', temp)
        self.present["Setpoint"].config(text=f"{sp:.3f} K")
        self._update_ls340_tiles(ta, tb, sa, sb)
        for n in (1, 2):
            self.present[f"Output {n}"].config(text=self._heater_text(n, htr[n], rng[n]))
        z_idx = self.handover_state.active_zone
        self.present["Zone"].config(text="--" if z_idx is None else f"Zone {z_idx + 1}")
        self._update_heater_pill(rng)

        self._csv_row(elapsed, sp, temp, ta, tb, rdgst350, sa, sb, htr, rng, "; ".join(note_parts))

        self.data_storage['time'].append(elapsed)
        self.data_storage['temperature'].append(temp)
        self.data_storage['setpoint'].append(sp)
        self.data_storage['ls340_a'].append(ta)
        self.data_storage['ls340_b'].append(tb)
        self.data_storage['heater1'].append(htr[1])
        self.data_storage['heater2'].append(htr[2])
        self.data_storage['watts1'].append(w1)
        self.data_storage['watts2'].append(w2)
        self._update_plot()

        self._schedule_poll(int(self.params['delay'] * 1000))

    def _heater_trip(self, rng, faults, rdgst=""):
        """What tripped, or "". A heater fault (open, short) switches the output
        off (350 manual, error messages); the 340 manual does not say what RANGE?
        reads then, so the fault alone counts. TLIMIT, a sensor over range and a
        power cut give no fault, only a range 0 that PICA did not send."""
        for n, fault in faults.items():
            return self._trip_text(n, rng[n], rdgst, fault)
        for n in (1, 2):
            if not (self.handover_state.active_range.get(n, 0) or n in self._switch_outputs()):
                self.ls350.on_range[n] = 0    # an idle output used on the front panel
            elif rng[n] == 0 and self.ls350.on_range[n]:
                try:
                    if not self.ls350.went_off(n):
                        continue
                except Exception:
                    pass                      # it read 0 a moment ago
                return self._trip_text(n, 0, rdgst)
        return ""

    def _switch_outputs(self):
        """Outputs that an unfinished heater change switches on or off."""
        a = self._switch
        if not a:
            return ()
        if a["action"] == "handover":
            return a["from_output"], a["to_output"]
        return (1,) if a["action"] == "upshift" else HEATER_OUTPUTS[a["zones"][a["zone_idx"]][1]]

    def _trip_text(self, n, rng_now, rdgst="", fault="", detail=""):
        if not fault:
            try:
                code, msg = self.ls350.get_heater_status(n)
                fault = f"HTRST? {code}: {msg}" if code and not (n == 2 and code == 2) else ""
            except Exception:
                pass
        why = fault or (f"sensor: {rdgst}" if rdgst else "TLIMIT, sensor over range, power cut or front panel?")
        want = int(self.handover_state.active_range.get(n, 0) or 0)
        return (f"{self.heat_dev} Out {n} is at RANGE {rng_now}"
                + (f", expected R{want}" if want and want != rng_now else "")
                + (f", {detail}" if detail else "") + f" ({why})")

    def _stop_for_trip(self, trip):
        self.log(f"CRITICAL: {trip}. Run stopped.")
        self._beep()
        if self.stop_ramp(reason=f"Heater tripped: {trip}", turn_off=True, banner_color=self.CLR_ACCENT_RED):
            self._set_status("HEATER TRIPPED - RUN STOPPED: CHECK THE HEATER", self.CLR_ACCENT_RED)

    def _check_saturation(self, temp, sp, htr, rng):
        used = [n for n in self.run_outputs if rng.get(n, 0) > 0]
        if not used or temp >= sp - self.params['tol'] or any(htr[n] < 99.5 for n in used):
            self.sat_since = None
            return
        now = time.time()
        if self.sat_since is None:
            self.sat_since = now
            return
        key = ('fixed' if self.handover_state.active_zone is None
               else (self.handover_state.active_zone, tuple(rng[n] for n in used)))
        if now - self.sat_since < SATURATION_WARN_S or key in self.sat_warned:
            return
        self.sat_warned.add(key)
        text = (
            f"WARN: Heater at 100% for {now - self.sat_since:.0f} s at T={temp:.2f} K "
            f"(below SP {sp:.2f} K) on R{'/'.join(str(rng[n]) for n in used)}."
        )
        self.log(text)
        self._csv_note(text)
        self._beep()

    @staticmethod
    def _zone_settings(zcfg, r_new, full_w, display_is_power):
        """(P, fixed MOUT) of a zone at the range really used. An auto-upshift
        can keep a higher range than the zone asks for; P and a fixed MOUT are
        then rescaled so the heater power for the same error is unchanged."""
        p = zcfg[0]
        mout = 0.0 if zcfg[3] == MOUT_AUTO else float(zcfg[3])
        r_cfg = int(zcfg[4])
        if r_new != r_cfg:
            p = round(bumpless_p(p, r_cfg, r_new, display_is_power=display_is_power), 2)
            mout = rescale_mout(mout, range_power(r_cfg, full_w), range_power(r_new, full_w),
                                display_is_power=display_is_power)
        return p, mout

    def _execute_handover_action(self, action, temp, sp, current_rng, elapsed):
        kind = action["action"]
        disp1, disp2 = self._display_flags()
        scale_on = bool(getattr(self, "heat_dev", "LS350") == "LS350" and self.params.get("scale_pid_to_limit"))
        htr_cfg = getattr(self, "heater_cfg", None)
        action.setdefault("zones", self.zones)      # the table and ranges it was decided with
        action.setdefault("rng", dict(current_rng))
        retry, self._switch = self._switch is not None, action     # kept until it is finished
        try:
            if kind == "handover":
                if not retry:
                    consume_live_reload_override(self.handover_state)
                f_out, t_out = action["from_output"], action["to_output"]
                if not action.get("limit_scaled"):
                    p_h, m_h = scale_out1_pid_mout(
                        t_out, action["pid"][0], action["mout"], htr_cfg,
                        enabled=scale_on, scale_mout=(not action.get("mout_auto")),
                    )
                    action["pid"] = (p_h, action["pid"][1], action["pid"][2])
                    action["mout"] = m_h
                    action["limit_scaled"] = True
                # Ramp paused by the lag guard: the setpoint stays held where
                # it is. The final target with the ramp off would be a jump.
                held = self.lag_watchdog.paused and not self.reached
                (self.ls350.retry_handover if retry else self.ls350.handover)(
                    from_output=f_out,
                    to_output=t_out,
                    control_input=self.params['input'],
                    pid=action["pid"],
                    mout_to=action["mout"],
                    range_to=action["range"],
                    target_k=sp if held else self.params['target'],
                    rate_k_min=self.params['rate'],
                    current_temp=temp,
                    carry_sp=sp,
                    ramping=(not self.reached and not held),
                )
                self.handover_state.active_zone = action["zone_idx"]
                self.handover_state.active_output = t_out
                self.handover_state.active_range[f_out] = 0
                self.handover_state.active_range[t_out] = action["range"]
                self.handover_state.active_mout[f_out] = 0.0
                self.handover_state.active_mout[t_out] = action["mout"]
                record_active_zone_spec(self.handover_state, action["zones"][action["zone_idx"]])
                stop_mout_bleed(self.handover_state, f_out)
                if action.get("mout_auto"):
                    start_mout_bleed(self.handover_state, t_out, action["mout"])
                else:
                    stop_mout_bleed(self.handover_state, t_out)
                if f_out == 2 and t_out == 1:
                    self.handover_state.out2_latched_off = True
                self._add_event_marker(elapsed, f"O{f_out}->O{t_out}")
                self._update_pid_tile()
                msg = (
                    f"HANDOVER Out{f_out}->Out{t_out} ({action['reason']}): "
                    f"R{action['range']}, P{action['pid'][0]:g}/I{action['pid'][1]:g}/D{action['pid'][2]:g}, "
                    f"MOUT={action['mout']:g}% (W0={format_power(action['watts'])})"
                    + (f", MOUT ramps to 0 over {MOUT_BLEED_S:g} s"
                       if t_out in self.handover_state.mout_bleed else "")
                )
                self.log(msg)
                self.lbl_zone_status.config(
                    text=f"Active zone {action['zone_idx'] + 1}: {self._zone_text(action['zones'][action['zone_idx']])}"
                )
                self._note_heater_change(
                    "handover", from_output=f_out, to_output=t_out, zone=action["zone_idx"] + 1,
                    range=action["range"], P=action["pid"][0], I=action["pid"][1], D=action["pid"][2],
                    MOUT=action["mout"], reason=action["reason"],
                )
                return self._switch_done(action, msg)

            if kind == "upshift":
                r_old, r_new = action["from_range"], action["to_range"]
                if "settings" not in action:      # P is scaled once, not again at a retry
                    p_old, i_old, d_old = self.ls350.get_pid(1)
                    p_new = round(bumpless_p(p_old, r_old, r_new, display_is_power=disp1), 2)
                    m_old = self.handover_state.active_mout.get(1, 0.0)
                    pfs_old = range_power(r_old, self._out_full_power(1))
                    pfs_new = range_power(r_new, self._out_full_power(1))
                    m_new = rescale_mout(m_old, pfs_old, pfs_new, display_is_power=disp1)
                    action["settings"] = (p_new, i_old, d_old, m_new)
                p_new, i_old, d_old, m_new = action["settings"]
                self.ls350.send_output_settings(1, p_new, i_old, d_old, m_new, r_new)
                self.handover_state.forced_range_override[1] = r_new
                self.handover_state.active_range[1] = r_new
                self.handover_state.active_mout[1] = m_new
                if 1 in self.handover_state.mout_bleed:
                    end_old = mout_bleed_target(self.handover_state, 1)
                    end_new = rescale_mout(
                        end_old,
                        range_power(r_old, self._out_full_power(1)),
                        range_power(r_new, self._out_full_power(1)),
                        display_is_power=disp1,
                    )
                    start_mout_bleed(self.handover_state, 1, m_new, end=end_new)
                self._add_event_marker(elapsed, f"O1 R{r_old}->R{r_new}")
                self._update_pid_tile()
                msg = f"AUTO-UPSHIFT Out1 R{r_old}->R{r_new} ({action['reason']}): P={p_new:g}, MOUT={m_new:g}%"
                self.log(msg)
                self._note_heater_change(
                    "upshift", output=1, from_range=r_old, to_range=r_new,
                    P=p_new, I=i_old, D=d_old, MOUT=m_new, reason=action["reason"],
                )
                return self._switch_done(action, msg)

            if kind == "zone":
                idx = action["zone_idx"]
                z = action["zones"][idx]
                active_outs = HEATER_OUTPUTS[z[1]]
                if not retry and zone_settings_unchanged(self.handover_state, z, old_zones=action["zones"]):
                    self.handover_state.active_zone = idx
                    self.handover_state.active_output = active_outs[0] if len(active_outs) == 1 else None
                    record_active_zone_spec(self.handover_state, z)
                    ztxt = self._zone_text(z)
                    self.lbl_zone_status.config(text=f"Active zone {idx + 1}: {ztxt}")
                    msg = f"ZONE {idx + 1} at T={temp:.3f} K: settings unchanged (no command sent)."
                    self.log(msg)
                    return self._switch_done(action, msg)
                if not retry:
                    consume_live_reload_override(self.handover_state)
                kept = []                     # outputs on a higher range than the zone's
                sent_outs = {}
                for n in (1, 2):
                    if n not in active_outs:
                        self.ls350.set_heater_range(n, 0)
                        self.ls350.set_mout(n, 0.0)
                        self.handover_state.active_range[n] = 0
                        self.handover_state.active_mout[n] = 0.0
                        stop_mout_bleed(self.handover_state, n)
                for n in active_outs:
                    cfg = z[2] if n == 1 else z[3]
                    r_old = action["rng"].get(n, self.handover_state.active_range.get(n, cfg[4]))
                    # kept for a retry: a live zone table clears the override
                    r_new = action.setdefault("zone_range", {}).setdefault(
                        n, max(int(cfg[4]), self.handover_state.forced_range_override.get(n, 0)))
                    full_w = self._out_full_power(n)
                    p_new, m_fixed = self._zone_settings(cfg, r_new, full_w, disp1 if n == 1 else disp2)
                    p_raw, m_raw_fixed = p_new, m_fixed
                    p_new, m_fixed = scale_out1_pid_mout(
                        n, p_new, m_fixed, htr_cfg, enabled=scale_on,
                    )
                    if r_new != int(cfg[4]):
                        kept.append(f"Out {n} stays on R{r_new} after an auto-upshift, P={p_new:g}")
                    if cfg[3] == MOUT_AUTO:
                        m_old = self.handover_state.active_mout.get(n, 0.0)
                        m_new = rescale_mout(
                            m_old, range_power(r_old, full_w), range_power(r_new, full_w),
                            display_is_power=(disp1 if n == 1 else disp2),
                        )
                    else:
                        m_new = m_fixed
                    # scaled once per change, not again when it is finished later
                    m_new = action.setdefault("zone_mout", {}).setdefault(n, m_new)
                    self.ls350.prepare_output(n, self.params['input'])
                    if r_old == 0 and self.lag_watchdog.paused and not self.reached:
                        self.ls350.pin_idle(n, sp, stop_ramp_first=True)
                    elif r_old == 0 and not self.reached:
                        self.ls350.start_ramp_single(n, self.params['target'], self.params['rate'], sp)
                    if self.params.get('smooth_zone') and r_old > 0 and r_old == r_new:
                        m_sent, m_end = apply_zone_output_smooth(
                            self.ls350, self.handover_state, action, n,
                            p_new, cfg[1], cfg[2], m_new, r_new,
                            cfg[3] == MOUT_AUTO, self.log,
                        )
                        self.handover_state.active_range[n] = r_new
                        self.handover_state.active_mout[n] = m_sent
                        start_mout_bleed(self.handover_state, n, m_sent, end=m_end)
                    else:
                        self.ls350.send_output_settings(n, p_new, cfg[1], cfg[2], m_new, r_new)
                        self.handover_state.active_range[n] = r_new
                        self.handover_state.active_mout[n] = m_new
                        m_sent = m_new
                        if cfg[3] == MOUT_AUTO:
                            start_mout_bleed(self.handover_state, n, m_new)
                        else:
                            stop_mout_bleed(self.handover_state, n)
                    sent_outs[str(n)] = {"P": p_new, "I": cfg[1], "D": cfg[2], "MOUT": m_sent, "range": r_new}
                    if scale_on and n == 1 and (p_new, m_fixed) != (p_raw, m_raw_fixed):
                        kept.append(f"Out 1 sent P{p_new:g}/I{cfg[1]:g}/D{cfg[2]:g} MOUT={m_sent:g}% R{r_new}")
                self.handover_state.active_zone = idx
                self.handover_state.active_output = active_outs[0] if len(active_outs) == 1 else None
                record_active_zone_spec(self.handover_state, z)
                self._add_event_marker(elapsed, f"Z{idx + 1}")
                self._update_pid_tile()
                ztxt = self._zone_text(z)
                self.lbl_zone_status.config(text=f"Active zone {idx + 1}: {ztxt}")
                msg = "; ".join([f"ZONE {idx + 1} at T={temp:.3f} K: {ztxt}"] + kept)
                self.log(msg)
                self._note_heater_change(
                    "zone", zone=idx + 1, up_to_K=float(z[0]), heater=int(z[1]),
                    outputs=sent_outs, reason=action["reason"],
                )
                return self._switch_done(action, msg)
        except HeaterTripped:
            raise                             # never retried: the run ends
        except Exception as e:
            # HANDOVER-RETRY-1 (23 Dec 2026): the change is kept and finished at
            # the next reading. A lost link is retried until Stop; settings the
            # controller refuses end the run at the third try.
            if isinstance(e, (RuntimeError, ValueError)):
                action["refused"] = action.get("refused", 0) + 1
            self.log(f"WARN heater {kind} not finished ({e}); finishing it at the next reading.")
            return f"{kind}_not_finished: {e}"
        self._switch = None
        return ""

    def _switch_done(self, action, msg):
        self._switch = None
        if action["zones"] is not self.zones:       # table changed meanwhile
            begin_live_zone_reload(self.handover_state, action["zones"])
        elif getattr(self, '_zone_applied_text', "") == ZONES_TAKEN_TEXT:
            self._zone_applied_text = f"Zone table applied at {datetime.now().strftime('%H:%M:%S')}"
            self._refresh_zone_dirty()
        return msg

    def _apply_ramp_rate_change(self, new_rate):
        """Change the active LS350 ramp rate without jumping the setpoint."""
        new_rate = float(new_rate)
        if not math.isfinite(new_rate) or not (0.001 <= new_rate <= 100.0):
            self.log(f"WARN: invalid dynamic ramp rate {new_rate!r}; keeping {self.params['rate']:g} K/min.")
            return False
        outputs = [n for n in (1, 2) if self.handover_state.active_range.get(n, 0) > 0]
        if not outputs:
            if self.handover_state.active_output in (1, 2):
                outputs = [self.handover_state.active_output]
            else:
                return False
        try:
            cur_sps = {}
            for n in outputs:
                sp_now = self.ls350.get_setpoint(n)
                sp_again = self.ls350.get_setpoint(n)    # a reply can belong to another program
                if not (math.isfinite(sp_now) and sp_now > 0.0 and abs(sp_again - sp_now) <= 0.2):
                    raise ValueError(f"SETP? {n} gave {sp_now!r}, then {sp_again!r}")
                cur_sps[n] = sp_now
            target = self.params['target']
            self._dyn_rate['unfinished'] = True       # from here a ramp may be off
            for n in outputs:
                self.ls350.start_ramp_single(n, target, new_rate, cur_sps[n])
            self._dyn_rate['unfinished'] = False
        except Exception as e:
            self.log(
                f"WARN: ramp rate change to {new_rate:g} K/min not sent ({e}); "
                "the ramp may stand still; trying again at the next reading."
            )
            return False
        old_rate = self.params['rate']
        self.params['rate'] = new_rate
        sp_txt = ", ".join(f"Out{n} SP={cur_sps[n]:.3f} K" for n in outputs)
        self.log(f"Ramp rate changed: {old_rate:g} -> {new_rate:g} K/min ({sp_txt}).")
        if abs(new_rate - old_rate) > 1e-9:       # else only the same ramp switched on again
            self._note_heater_change("ramp_rate", from_K_min=old_rate, to_K_min=new_rate)
        return True

    def _maybe_update_dynamic_rate(self, temp):
        """Evaluate temperature-dependent ramp rate when safe to change."""
        dr = getattr(self, "_dyn_rate", None)
        if not dr or not dr.get("enabled"):
            return ""
        unfinished = dr.get("unfinished", False)
        if (self.reached and not unfinished) or self.lag_watchdog.paused or self.lag_retry is not None or self._switch is not None:
            return ""
        if not math.isfinite(temp):
            return ""
        want_rate, want_band = dynamic_rate_for(
            dr["asked_rate"], temp, dr["caps"], dr["default"], cur_idx=dr["band"]
        )
        if unfinished or abs(want_rate - self.params['rate']) > 1e-9:
            if self._apply_ramp_rate_change(want_rate):
                dr["band"] = want_band
                return f"rate_{want_rate:g}"
            return ""
        dr["band"] = want_band
        return ""

    def _run_mout_bleed(self):
        """Write the MOUT ramp-down steps that are due (one short write each)."""
        st = self.handover_state
        for n, val in mout_bleed_due(st):
            try:
                self.ls350.set_mout(n, val)
            except Exception as e:
                self.log(f"WARN: MOUT {n} ramp-down write failed ({e}); retrying next reading.")
                continue
            st.active_mout[n] = val
            if mout_bleed_reached(st, n, val):
                end = mout_bleed_target(st, n)
                stop_mout_bleed(st, n)
                if end <= 0.0:
                    self.log(f"MOUT {n} ramped to 0 %: the PID loop now holds the heater on its own.")
                    self._csv_note(f"mout{n} ramped to 0")
                else:
                    self.log(f"MOUT {n} ramped to {end:g} %.")
                    self._csv_note(f"mout{n} ramped to {end:g}")

    # ------------------------------------------------------- UI updates & CSV

    def _add_event_marker(self, elapsed, label):
        self._event_markers.append((elapsed, label))
        for ax in (self.ax_temp, self.ax_heater):
            ln = ax.axvline(elapsed, color='#7D6B5D', linestyle=':', linewidth=1.0, alpha=0.75)
            self._event_artists.append(ln)

    def _clear_event_markers(self):
        self._event_markers.clear()
        for art in self._event_artists:
            try:
                art.remove()
            except Exception:
                pass
        self._event_artists.clear()

    def _heater_text(self, n, pct, rng):
        if n not in self._run_outs():
            return "not used"
        if rng == 0:
            return f"off ({pct:.1f}%)"
        if not self._watts_known(n):
            return f"{pct:.1f}% R{rng}\nW not known"
        full = range_power(rng, self._out_full_power(n))
        disp_pow = self._display_flags()[n - 1]
        watts = watts_from_output(pct, full, display_is_power=disp_pow)
        return f"{pct:.1f}% R{rng}\n~{format_power(watts)}"

    def _update_ls340_tiles(self, ta, tb, sa, sb):
        if not self.ls340.is_requested:
            self._show_temp('A', math.nan, "--")
            self._show_temp('B', math.nan, "--")
            return
        self._show_temp('A', ta, f"{ta:.2f} K\n{sa}" if math.isfinite(ta) else f"NaN\n{sa}")
        self._show_temp('B', tb, f"{tb:.2f} K\n{sb}" if math.isfinite(tb) else f"NaN\n{sb}")

    # --- Primary sensor selector (Issue #53 N, 20 Dec 2026) -----------------
    # DISPLAY ONLY: picks which reading the big live readout shows. Logging,
    # file columns/headers and the LS350 control input never read from here.
    PRIMARY_SENSORS = ("LS350 sample", "LS340 A (cold head)", "LS340 B (sample stage)")
    PRIMARY_SWAP_TITLE = "LS350 SAMPLE"

    def _build_primary_selector(self, parent):
        box = tk.Frame(parent, bg=self.CLR_FRAME_BG)
        box.grid(row=0, column=2, sticky='e', padx=(0, 10))
        tk.Label(box, text="Big readout:", font=self.FONT_CAPTION, bg=self.CLR_FRAME_BG,
                 fg=self.CLR_TEXT_DARK, anchor='w').pack(fill='x')
        self.primary_sensor_var = tk.StringVar(value=self.PRIMARY_SENSORS[0])
        self.primary_sensor_cb = ttk.Combobox(box, textvariable=self.primary_sensor_var,
                                              values=self.PRIMARY_SENSORS, state='readonly',
                                              width=22)
        self.primary_sensor_cb.pack(fill='x')
        self.primary_sensor_cb.bind('<<ComboboxSelected>>',
                                    lambda _e: self._render_temp_display())
        _ToolTip(self.primary_sensor_cb,
                 "Which temperature the big number shows (can be changed during a run). "
                 "Display only: the data file and the LS350 control input do not change. "
                 "The LS350 reading moves into the LS340 card it swaps with.")

    def _name_primary_choices(self, is340):
        """Big-readout names for the controller that heats (display only)."""
        self.primary_sensor_var.set(self.PRIMARY_SENSORS[0])
        self._render_temp_display()              # puts swapped card titles back first
        cls = type(self)
        first = "LS340 control input" if is340 else cls.PRIMARY_SENSORS[0]
        self.PRIMARY_SENSORS = (first,) + cls.PRIMARY_SENSORS[1:]
        self.PRIMARY_SWAP_TITLE = "LS340 CONTROL" if is340 else cls.PRIMARY_SWAP_TITLE
        self.primary_sensor_cb['values'] = self.PRIMARY_SENSORS
        self.primary_sensor_var.set(first)

    def _primary_key(self):
        var = getattr(self, 'primary_sensor_var', None)
        choice = var.get() if var is not None else self.PRIMARY_SENSORS[0]
        return {self.PRIMARY_SENSORS[1]: 'A', self.PRIMARY_SENSORS[2]: 'B'}.get(choice, '350')

    def _show_temp(self, key, value, card_text=None):
        """Store a display reading ('350', 'A' or 'B') and redraw the readouts."""
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = math.nan
        if card_text is None:
            card_text = f"{value:.3f} K" if math.isfinite(value) else "--"
        self.__dict__.setdefault('_temp_disp', {})[key] = (value, card_text)
        self._render_temp_display()

    def _render_temp_display(self):
        """Big readout = the chosen sensor; the LS350 reading takes the card
        of the LS340 channel shown big, so no reading disappears."""
        try:
            disp = self.__dict__.get('_temp_disp', {})
            prim = self._primary_key()
            if prim == '350' and '350' not in disp:
                big = "--- K"
            else:
                v = disp.get(prim, (math.nan, "--"))[0]
                big = f"{v:.3f} K" if math.isfinite(v) else "--"
            base_fg = self.__dict__.setdefault('_big_fg', self.lbl_current_temp.cget('fg'))
            colors = {'A': getattr(self, 'CLR_LS340_A', base_fg),
                      'B': getattr(self, 'CLR_LS340_B', base_fg)}
            self.lbl_current_temp.config(text=big, fg=colors.get(prim, base_fg))
            cards = getattr(self, 'present', {})
            titles = getattr(self, 'present_titles', {})
            saved = self.__dict__.setdefault('_card_title_base', {})
            for k in ('A', 'B'):
                card = cards.get(f"LS340 {k}")
                if card is not None:
                    shown = disp.get('350' if k == prim else k, (math.nan, "--"))[1]
                    card.config(text=shown, fg=base_fg if k == prim else colors[k])
                tl = titles.get(f"LS340 {k}")
                if tl is None:
                    continue
                cur = str(tl.cget('text'))
                if k == prim and cur != self.PRIMARY_SWAP_TITLE:
                    saved[k] = cur
                    tl.config(text=self.PRIMARY_SWAP_TITLE)
                elif k != prim and k in saved:
                    if cur == self.PRIMARY_SWAP_TITLE:
                        tl.config(text=saved[k])
                    del saved[k]
        except Exception as e:
            if not self.__dict__.get('_temp_disp_warned'):
                self._temp_disp_warned = True
                self.log(f"WARN: live T readout not updated ({e}); logging goes on.")

    def _clear_plot_for_new_run(self):
        """Blank every plot line on Start so the last run's curve does not
        stay on screen until the first new point arrives."""
        try:
            for name, ln in list(vars(self).items()):
                if name.startswith('line_') and hasattr(ln, 'set_data'):
                    ln.set_data([], [])
            for ax in self.figure.axes:
                ax.relim()
                ax.autoscale_view()
            self.canvas.draw_idle()
        except Exception as e:
            self.log(f"WARN: could not clear the plot ({e}); the run goes on.")

    def _update_plot(self):
        t = self.data_storage['time']
        if not t:
            return
        self.line_temp.set_data(t, self.data_storage['temperature'])
        self.line_setp.set_data(t, self.data_storage['setpoint'])
        if self.show_ls340_plot_var.get() and self.ls340.is_requested:
            self.line_340a.set_data(t, self.data_storage['ls340_a'])
            self.line_340b.set_data(t, self.data_storage['ls340_b'])
        else:
            self.line_340a.set_data([], [])
            self.line_340b.set_data([], [])

        if self.heater_unit_var.get() == 'watts':
            self.line_heater1.set_data(t, self.data_storage['watts1'])
            self.line_heater2.set_data(t, self.data_storage['watts2'])
            self.ax_heater.set_ylabel("Heater Power (W)")
        else:
            self.line_heater1.set_data(t, self.data_storage['heater1'])
            self.line_heater2.set_data(t, self.data_storage['heater2'])
            self.ax_heater.set_ylabel("Heater Output (%)")

        if self.heat_dev == "LS340":
            self.line_heater2.set_data([], [])

        self._refresh_plot_legend()
        for ax in (self.ax_temp, self.ax_heater):
            ax.relim()
            ax.autoscale_view()
        self.canvas.draw_idle()

    def _open_data_file(self):
        out_dir = self.save_dir or os.path.join(os.getcwd(), "data")
        os.makedirs(out_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.data_filepath = os.path.join(
            out_dir, f"CCR_Heating_{'LS340' if self.heat_dev == 'LS340' else 'LS350_LS340'}_{stamp}.csv")
        self.data_file = CCRRowWriter(self.data_filepath)
        self.csv_writer = csv.writer(self.data_file)
        p = self.params
        is340 = self.heat_dev == "LS340"
        id350 = ("not used; the LS340 heats on Loop 1 (Heater1 columns) and T_Control is its "
                 f"input {p['input']}") if is340 else self.ls350.idn
        self.csv_writer.writerow([ascii_label(f"# LS350: {id350}")])
        self.csv_writer.writerow([ascii_label(f"# {ls340_header_text(self.ls340)}")])
        self.csv_writer.writerow([ascii_label(
            f"# target {p['target']} K, rate {p['rate']} K/min{' at Start, then by the rate table' if p.get('dynamic_rate') else ''}, input {p['input']}, "
            f"preset '{self.preset_var.get()}' (untested starting point), max {p['max_temp']} K"
        )])
        self.csv_writer.writerow([ccr_header_line(__file__, self.PROGRAM_VERSION, self.data_filepath)])
        self.csv_writer.writerow([
            "Timestamp", "Elapsed_s", "Setpoint_K",
            f"T_Control_LS340{p['input']}_K" if is340 else "T_Sample_LS350_K",
            f"RDGST_340{p['input']}" if is340 else "RDGST_350", "Heater1_pct", "Range1", "Heater2_pct", "Range2", "Zone", "Note",
            *CCR_MAIN_COLUMNS,
        ])
        self.data_file.flush()
        self.log(f"Logging to: {self.data_filepath}")
        try:
            self.diag.open(self.data_filepath, [
                f"LS350: {id350} (In {p['input']})",
                f"{ls340_header_text(self.ls340)} | labels A={p['label_a']}, B={p['label_b']}",
            ])
            self.log(f"Diagnostics CSV: {self.diag.path}")
        except Exception as e:
            self.log(f"WARN: could not open the diagnostics file: {e}")
        warn = self.meta.start(
            self.data_filepath, __file__, self.PROGRAM_VERSION,
            dict(p, preset=self.preset_var.get()),
            {"LS350": None if is340 else self.ls350.idn, "LS340": self.ls340.idn or None})
        self.log(f"WARN: {warn}" if warn else f"Metadata JSON: {self.meta.path}")

    def _flush_csv_rows(self):
        warn = self.data_file.save()
        if warn:
            self.log(f"WARN: {warn}")

    def _csv_row(self, elapsed, sp, temp, ta, tb, st350, sa, sb, htr, rng, note=""):
        if not self.csv_writer:
            return
        z = "" if self.handover_state.active_zone is None else str(self.handover_state.active_zone + 1)
        stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        is340 = self.heat_dev == "LS340"       # then the LS350 columns stay empty
        watts = self._heater_watts(htr, rng)
        diag_extra = {'Heater1_W': watts[0], 'Heater2_W': watts[1]} if watts is not None else {}
        diag_extra.update(active_pid_diag_values(self.ls350, self.handover_state, rng=rng))
        clean_note = ascii_label(note).replace(",", ";")
        warn = self.diag.write({
            'stamp': stamp, 'elapsed': elapsed, 't350': math.nan if is340 else temp,
            'st350': "not used" if is340 else (st350 or "OK"), 'sp': sp,
            'out': self.handover_state.active_output or 1,
            'h1': htr[1], 'r1': rng[1], 'h2': htr[2], 'r2': rng[2],
            'ta': ta, 'tb': tb, 'sa': sa, 'sb': sb,
            'zone': z, 'dropout': self.ls340.dropout, 'event': clean_note,
        }, extra=diag_extra)
        if warn:
            self.log(f"WARN: {warn}")
        self.csv_writer.writerow([
            stamp,
            f"{elapsed:.2f}", f"{sp:.4f}", f"{temp:.4f}",
            ascii_label(st350 or "OK"),
            f"{htr[1]:.2f}", rng[1], f"{htr[2]:.2f}", rng[2],
            z, clean_note,
            *ccr_main_values(ta, tb, self.ls340.dropout),
        ])
        self._flush_csv_rows()

    def _csv_note(self, note):
        if self.csv_writer:
            self.csv_writer.writerow([
                datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                f"{time.time() - self.start_time:.2f}",
                "", "", "", "", "", "", "", "",
                ascii_label(note).replace(",", ";"), "", "", "",
            ])
            self._flush_csv_rows()

    def _close_data_file(self, status="finished"):
        # The rows first; the metadata, which may wait for a dead drive, last.
        if self.data_file:
            warn = self.data_file.close()
            if warn:
                self.log(f"WARN: {warn}")
            self.log(f"Data file closed: {self.data_filepath}")
            self.data_file = None
            self.csv_writer = None
        if self.diag.is_open:
            warn = self.diag.close()
            if warn:
                self.log(f"WARN: {warn}")
            self.log(f"Diagnostics CSV closed: {self.diag.path}")
        if self.meta.path:
            warn = self.meta.finish(status)
            if warn:
                self.log(f"WARN: {warn}")
            self.meta = CCRRunMetadata()

    def log(self, message):
        ts = datetime.now().strftime("%H:%M:%S")
        up = str(message).upper()
        tag = None
        if up.startswith("WARN"):
            tag = 'warn'
        elif any(k in up for k in ("ERROR", "CRITICAL", "SAFETY", "NOT CONFIRMED")):
            tag = 'err'
        elif "WARN" in up:
            tag = 'warn'
        elif any(k in up for k in ("HANDOVER", "AUTO-UPSHIFT", "START ZONE", "ZONE ")):
            tag = 'event'
        elif any(k in up for k in ("CONNECTED", "COMPLETE", "RECOVERED", "CHECK OK", "HOLDING")):
            tag = 'ok'
        self.console.config(state='normal')
        if tag:
            self.console.insert('end', f"[{ts}] {message}\n", tag)
        else:
            self.console.insert('end', f"[{ts}] {message}\n")
        lines = int(self.console.index('end-1c').split('.')[0])
        if lines > self.CONSOLE_MAX_LINES:
            self.console.delete('1.0', f"{lines - self.CONSOLE_MAX_LINES}.0")
        self.console.see('end')
        self.console.config(state='disabled')

    def _set_status(self, text, color):
        self.lbl_status.config(text=text, bg=color)

    def _clear_refused_status(self):
        """Put the run status back after a refused or unfinished live change."""
        text = str(self.lbl_status.cget('text'))
        if self.is_running and ("REFUSED" in text or "NOT FINISHED" in text):
            p = self.params
            self._set_status(f"HOLDING AT {p['target']:g} K (HEATER ON)" if self.reached
                             else f"RAMPING TO {p['target']:g} K @ {p['rate']:g} K/min", self.CLR_OK_GREEN)

    def _beep(self):
        try:
            self.root.bell()
        except Exception:
            pass

    def _ask(self, title, text):
        self._cancel_poll()
        try:
            return messagebox.askyesno(title, text)
        finally:
            if self.ls350.is_connected:
                self._schedule_poll(300)

    def _on_closing(self):
        if self.is_running:
            if not self._ask("Exit", "CCR ramp is active. Turn heaters OFF and exit?"):
                return
            ok = self.stop_ramp(reason="Window closed by user", turn_off=True)
            if not ok:
                self._heater_off_unconfirmed = True
                if not messagebox.askyesno(
                    "HEATER OFF NOT CONFIRMED",
                    f"Could NOT confirm the {self.heat_dev} heater(s) are OFF!\n\n"
                    f"Check the {self.heat_dev} front panel and turn heaters OFF manually.\n\n"
                    "Close the window anyway?",
                ):
                    return
        elif getattr(self, '_heater_off_unconfirmed', False):
            ok = self.stop_ramp(reason="Retrying heater-off before exit", turn_off=True)
            if not ok:
                self._heater_off_unconfirmed = True
                if not messagebox.askyesno(
                    "HEATER OFF NOT CONFIRMED",
                    f"Heater-off is STILL not confirmed on the {self.heat_dev}!\n\n"
                    f"Check the {self.heat_dev} front panel and turn heaters OFF manually.\n\n"
                    "Close the window anyway?",
                ):
                    return
        self._cancel_poll()
        set_keep_awake(False)
        safe_shutdown(self.ls350, self.ls340, turn_off_ls350=False, close_sessions=True)
        self.root.destroy()



# ==============================================================================
# PARAMETER API BLOCK  (Issue #53 X; byte-identical in every _CCR module,
# checked by tests/test_parameter_api_ccr.py. Edit all copies together.)
# Experimental, 20 Dec 2026: not yet used on the hardware.
#
# Fills the module's inputs from the command line and, if asked, presses
# Start, exactly as a person would: every value goes into the same Tk widget
# (a field is found by its visible label), the widget's own callbacks run
# (ticking a box, picking from a list, typing in a box), and --start invokes
# the module's own Start button, so the same validation and the same Start
# path run. Without a '--' flag (or -h) on the command line main() never
# calls into this block and the module starts exactly as before; other
# arguments are ignored, as they always were.
#
#   python <module>.py --set "Sample Name=Sample_A" --set "Ramp Rate (K/min)=2" --start
#   python <module>.py --cmd "Sample Name=Sample_A; Ramp Rate (K/min)=2; start"
#   python <module>.py --check [--json] [--set ... | --cmd ...]
#
# Grammar
#   --set "Field=value"   one field; the value may contain ';'. Repeatable.
#   --cmd "A=1; B=2; start"
#                         several fields separated by ';'. The bare word
#                         'start' (any case) is the same as --start.
#   --start               press Start after every field is filled.
#   --check               dry run: build the window hidden, fill it, report
#                         old -> new for each field and any error, then
#                         exit. Never starts and never shows a window.
#                         --list-fields is the same thing.
#   --json                with --check: report as JSON (the PICA Console).
#   -h, --help            this text.
#   Field names are the visible labels, compared without case, extra spaces
#   or a trailing ':'. A field the module keeps in its entries dict goes by
#   that key (its label also works). A tick box is named by its own text and
#   takes on/off, true/false, yes/no or 1/0; an entry right after a tick box
#   with no label of its own is "<box text> value"; a set of round buttons
#   is named by the label before it and takes the text of one button; table
#   cells under column headings are "Row <n> <heading>"; a list with no
#   label goes by the module's name for it ("preset"). A repeated name gets
#   " #2", " #3". --check lists them all.
#   Fields are filled in the order given, so tick a box before filling the
#   entry it enables, and pick a preset before editing the rows it loads. A
#   greyed-out field cannot be set, as in the window. An address list that
#   has not been scanned yet takes any address, as Scan / Identify would.
#
# Errors (unknown argument or field, a value a list or box cannot take, a
# field set twice, a greyed-out field) are printed and logged in the window,
# and nothing is started. A bad argument, name or value is found before
# anything is filled; only a name that a list choice could still create,
# and a greyed-out field, are found on the way, where filling stops.
# ==============================================================================

import sys as _api_sys

API_INPUT_KINDS = {
    'TEntry': 'entry', 'Entry': 'entry', 'TSpinbox': 'entry', 'Spinbox': 'entry',
    'TCombobox': 'list', 'Text': 'text',
    'TCheckbutton': 'box', 'Checkbutton': 'box',
    'TRadiobutton': 'choice', 'Radiobutton': 'choice',
}
API_LABEL_CLASSES = ('TLabel', 'Label')
API_TRUE = ('on', 'true', 'yes', '1')
API_FALSE = ('off', 'false', 'no', '0')
API_APPLY_DELAY_MS = 400
API_HELP_FLAGS = ('-h', '--help')


class ApiError(ValueError):
    """A command-line request the parameter API cannot carry out."""


def api_clean(text):
    """Visible label -> field name: single spaces, no trailing ':'."""
    return " ".join(str(text).split()).rstrip(':').strip()


def api_key(name):
    """Field name -> lookup key (no case, spaces or trailing ':')."""
    return api_clean(name).lower()


def api_split_command(text):
    """'A=1; B=2; start' -> ([('A', '1'), ('B', '2')], True)."""
    pairs, start = [], False
    for part in str(text).split(';'):
        part = part.strip()
        if not part:
            continue
        if '=' not in part:
            if part.lower() == 'start':
                start = True
                continue
            raise ApiError(f"'{part}' is neither 'Field=value' nor 'start'.")
        pairs.append(api_split_pair(part))
    return pairs, start


def api_split_pair(text):
    """'Field=value' -> ('Field', 'value'); the value may contain '='."""
    if '=' not in text:
        raise ApiError(f"'{text}' is not 'Field=value'.")
    name, value = text.split('=', 1)
    if not api_clean(name):
        raise ApiError(f"'{text}' has no field name before '='.")
    return api_clean(name), value.strip()


def api_parse_argv(argv):
    """Command-line words -> {'sets', 'start', 'check', 'json', 'help'}.

    Raises ApiError for anything it does not understand.
    """
    req = {'sets': [], 'start': False, 'check': False, 'json': False, 'help': False}
    words = list(argv)
    i = 0
    while i < len(words):
        word = words[i]
        flag, eq, inline = word.partition('=')
        if flag in ('--set', '--cmd'):
            if eq:
                value = inline
            elif i + 1 < len(words):
                i += 1
                value = words[i]
            else:
                raise ApiError(f"{flag} needs a value, e.g. {flag} \"Sample Name=Sample_A\".")
            if flag == '--set':
                req['sets'].append(api_split_pair(value))
            else:
                pairs, start = api_split_command(value)
                req['sets'].extend(pairs)
                req['start'] = req['start'] or start
        elif word == '--start':
            req['start'] = True
        elif word in ('--check', '--list-fields'):
            req['check'] = True
        elif word == '--json':
            req['json'] = True
        elif word in API_HELP_FLAGS:
            req['help'] = True
        else:
            raise ApiError(f"Unknown argument '{word}'. Use --set, --cmd, --start, --check or --help.")
        i += 1
    seen = set()
    for name, _value in req['sets']:
        if api_key(name) in seen:
            raise ApiError(f"Field '{name}' is set twice.")
        seen.add(api_key(name))
    if req['check'] and req['start']:
        req['start'] = False      # a dry run never starts
    return req


def _api_text(widget):
    try:
        return api_clean(widget.cget('text'))
    except Exception:
        return ""


def api_is_disabled(widget):
    """True when a person could not change the widget (greyed out)."""
    try:
        if widget.instate(['disabled']):
            return True
        return widget.winfo_class() in ('TEntry', 'TSpinbox') and bool(widget.instate(['readonly']))
    except Exception:
        try:
            return str(widget.cget('state')) == 'disabled'
        except Exception:
            return False


def _api_grid_cell(widget):
    """(row, column, columnspan) of a gridded widget, else (-1, -1, 1)."""
    try:
        info = widget.grid_info()
        return (int(info.get('row', -1)), int(info.get('column', -1)),
                int(info.get('columnspan', 1)))
    except Exception:
        return -1, -1, 1


def _api_table_headers(children):
    """Column headings of a grid table: labels in rows above every other cell.

    -> (last heading row, {column: 'heading words'}) or (-1, {}) if none.
    """
    labels, first_cell = [], None
    for w in children:
        try:
            cls = w.winfo_class()
        except Exception:
            continue
        row, col, span = _api_grid_cell(w)
        if row < 0:
            continue
        if cls in API_LABEL_CLASSES:
            if _api_text(w):
                labels.append((row, col, span, _api_text(w)))
        elif first_cell is None or row < first_cell:
            first_cell = row
    heads = [h for h in labels if first_cell is not None and h[0] < first_cell]
    if not heads:
        return -1, {}
    columns = {}
    for row, col, span, text in sorted(heads):
        for c in range(col, col + max(span, 1)):
            columns[c] = f"{columns[c]} {text}" if c in columns else text
    return max(h[0] for h in heads), columns


def _api_attr_name(attr):
    """'geom_mode_cb' -> 'geom mode' (last resort for a field with no label)."""
    for tail in ('_cb', '_combo', '_entry', '_spin', '_text', '_chk'):
        if attr.endswith(tail):
            attr = attr[:-len(tail)]
    return attr.replace('_', ' ').strip()


def api_discover_fields(root, app=None):
    """Every input under root -> ordered list of field dicts.

    A field: {'name', 'aliases', 'kind', 'widget'} plus, for a set of round
    buttons, 'options' ([(text, widget)]). A field the module keeps in its
    own entries dict is named by that key, with the visible label as an
    alias; otherwise the visible label names it (see the block header). A
    field with no label at all takes the module's attribute name, then the
    title of its box. A repeated name gets ' #2', ' #3'.
    """
    fields, groups = [], {}
    own_names, attr_names = {}, {}
    if app is not None:
        for key, w in dict(getattr(app, 'entries', None) or {}).items():
            own_names[str(w)] = api_clean(key)
        for attr, w in list(vars(app).items()):
            if hasattr(w, 'winfo_class') and not attr.startswith('_'):
                attr_names.setdefault(str(w), _api_attr_name(attr))

    def add(name, kind, widget, title="", **extra):
        field = {'name': name, 'aliases': [], 'kind': kind, 'widget': widget}
        own = own_names.get(str(widget))
        if own and kind in ('entry', 'list', 'text'):
            if name and name != title and api_key(name) != api_key(own):
                field['aliases'].append(name)
            field['name'] = own
        elif not name or name == title:
            field['name'] = attr_names.get(str(widget)) or name
        field.update(extra)
        fields.append(field)
        return field

    def walk(parent, prefix, title):
        try:
            children = parent.winfo_children()
        except Exception:
            return
        head_row, headers = _api_table_headers(children)
        caption = ""
        for w in children:
            try:
                cls = w.winfo_class()
            except Exception:
                continue
            if type(w).__name__.startswith('NavigationToolbar'):
                continue                    # matplotlib's own plot buttons
            row, col, _span = _api_grid_cell(w)
            cell = f"Row {row - head_row} {headers[col]}" if headers and row > head_row and col in headers else ""
            if cls in API_LABEL_CLASSES:
                if _api_text(w):
                    caption = _api_text(w)
                continue
            kind = API_INPUT_KINDS.get(cls)
            if kind is None:
                inner = title
                if cls in ('TLabelframe', 'Labelframe'):
                    inner = _api_text(w).lstrip('0123456789. ') or title
                walk(w, cell or prefix, inner)
                continue
            if kind == 'text' and api_is_disabled(w):
                continue                    # a read-only log pane, not an input
            own = _api_text(w) if kind in ('box', 'choice') else ""
            name = cell or (own if kind == 'box' else caption) or title
            if prefix and not cell:
                name = f"{prefix} {name}"
            if kind == 'box':
                add(name, kind, w)
                if own:
                    caption = f"{own} value"
            elif kind == 'choice':
                try:
                    var = str(w.cget('variable'))
                except Exception:
                    var = str(id(w))
                if var not in groups:
                    groups[var] = add(name if caption or cell else "", kind, w, options=[])
                groups[var]['options'].append((own, w))
            else:
                add(name, kind, w, title=title)

    walk(root, "", "")
    for field in fields:
        if field['kind'] == 'choice' and not field['name']:
            field['name'] = " / ".join(t for t, _w in field['options'])
        field['name'] = field['name'] or f"Unnamed {field['kind']}"
    counts = {}
    for field in fields:
        key = api_key(field['name'])
        counts[key] = counts.get(key, 0) + 1
        if counts[key] > 1:
            field['name'] = f"{field['name']} #{counts[key]}"
    return fields


def api_field_value(field):
    """The value a person sees in the field now, as text."""
    w, kind = field['widget'], field['kind']
    try:
        if kind == 'text':
            return w.get('1.0', 'end').strip()
        if kind == 'box':
            return 'on' if w.instate(['selected']) else 'off'
        if kind == 'choice':
            for text, rb in field['options']:
                if rb.instate(['selected']):
                    return text
            return ""
        return str(w.get())
    except Exception:
        return ""


def api_field_choices(field):
    """Allowed values (empty list = free text)."""
    kind, w = field['kind'], field['widget']
    if kind == 'box':
        return ['on', 'off']
    if kind == 'choice':
        return [t for t, _w in field['options']]
    if kind == 'list':
        try:
            values = [str(v) for v in (w.cget('values') or ())]
        except Exception:
            values = []
        try:
            readonly = bool(w.instate(['readonly']))
        except Exception:
            readonly = False
        return values if readonly else []
    return []


def api_find_field(fields, name):
    """Field by name, else by an alias that only one field has."""
    key = api_key(name)
    for field in fields:
        if api_key(field['name']) == key:
            return field
    hits = [f for f in fields if any(api_key(a) == key for a in f.get('aliases', ()))]
    return hits[0] if len(hits) == 1 else None


def api_check_value(field, value):
    """value -> the exact text the widget will take; ApiError if it cannot."""
    kind = field['kind']
    if kind == 'box':
        low = value.strip().lower()
        if low in API_TRUE:
            return 'on'
        if low in API_FALSE:
            return 'off'
        raise ApiError(f"'{field['name']}' is a tick box: use on/off, true/false, yes/no or 1/0, not '{value}'.")
    choices = api_field_choices(field)
    if choices:
        for choice in choices:
            if api_key(choice) == api_key(value):
                return choice
        shown = ", ".join(choices[:12]) + (" ..." if len(choices) > 12 else "")
        raise ApiError(f"'{field['name']}' cannot take '{value}'. Choices: {shown}.")
    return value


def api_unknown_message(fields, name):
    words = [w for w in api_key(name).replace('(', ' ').replace(')', ' ').split() if len(w) > 2]
    near = [f['name'] for f in fields if any(w in api_key(f['name']) for w in words)]
    hint = f" Did you mean: {', '.join(near[:6])}?" if near else " Run with --check to list the fields."
    return f"Unknown field '{name}'.{hint}"


def api_validate(fields, sets):
    """Check names and values before anything is filled -> list of errors.

    A name the window does not have yet is let through only after a list or
    a set of round buttons, which can add fields (a preset with more zone
    rows); it is checked again when its turn comes.
    """
    errors, may_add = [], False
    for name, value in sets:
        field = api_find_field(fields, name)
        if field is None:
            if not may_add:
                errors.append(api_unknown_message(fields, name))
            continue
        may_add = may_add or field['kind'] in ('list', 'choice')
        try:
            api_check_value(field, value)
        except ApiError as e:
            errors.append(str(e))
    return errors


def api_set_field(field, value):
    """Put value into the widget the way a person would. ApiError if greyed out."""
    w, kind = field['widget'], field['kind']
    if kind == 'choice':
        for text, rb in field['options']:
            if text == value:
                if api_is_disabled(rb):
                    raise ApiError(f"'{field['name']}' = '{value}' is greyed out right now.")
                rb.invoke()
                return
        raise ApiError(f"'{field['name']}' has no button '{value}'.")
    if api_is_disabled(w):
        raise ApiError(f"'{field['name']}' is greyed out right now; tick the box that enables it first.")
    if kind == 'box':
        if (value == 'on') != bool(w.instate(['selected'])):
            w.invoke()
    elif kind == 'list':
        w.set(value)
        choices = [str(v) for v in (w.cget('values') or ())]
        if value in choices:
            w.event_generate('<<ComboboxSelected>>')
        else:
            api_fire_binding(w, '<KeyRelease>')
    elif kind == 'text':
        w.delete('1.0', 'end')
        w.insert('1.0', value)
        api_fire_binding(w, '<KeyRelease>')
    else:
        w.delete(0, 'end')
        w.insert(0, value)
        api_fire_binding(w, '<KeyRelease>')


def api_fire_binding(widget, sequence):
    """Run the widget's own handler for a key event, as typing would.

    Tk sends a generated key event to the widget that has the keyboard
    focus, not to the one asked for, so the handler bound on this widget
    is run directly with the event fields Tk would not know ('??').
    """
    try:
        script = widget.bind(sequence)
    except Exception:
        return
    if not script:
        return
    script = script.replace('%#', '0')         # the serial must be a number
    for code in 'bfhkstwxyAEKNTXYD':
        script = script.replace('%' + code, '??')
    script = script.replace('%W', str(widget))
    try:
        widget.tk.eval(script)
    except Exception:
        pass                    # a handler that returned 'break'


def api_say(app, message, error=False, echo=True):
    """Print, and log in the module's own log pane when it has one."""
    if echo:
        try:
            print(message, file=_api_sys.stderr if error else _api_sys.stdout, flush=True)
        except Exception:
            pass
    try:
        app.log(message)
    except Exception:
        pass


def api_apply(app, root, sets, start, echo=True):
    """Fill every field in order, then press Start if asked.

    Returns a report dict: {'sets': [...], 'errors': [...], 'started': bool}.
    Nothing is filled when a name or value is wrong (see api_validate);
    nothing is started when anything went wrong. The fields are looked up
    again before each value, since a value can rebuild part of the window.
    """
    report = {'sets': [], 'errors': [], 'started': False}

    def fail(message, tail):
        report['errors'].append(message)
        api_say(app, f"PARAMETER API ERROR: {message} {tail}", error=True, echo=echo)
        return report

    errors = api_validate(api_discover_fields(root, app), sets)
    if errors:
        for e in errors:
            fail(e, "Nothing was filled or started.")
        return report
    for name, value in sets:
        fields = api_discover_fields(root, app)
        field = api_find_field(fields, name)
        if field is None:
            return fail(api_unknown_message(fields, name), "Filling stopped here; not started.")
        try:
            value = api_check_value(field, value)
            old = api_field_value(field)
            api_set_field(field, value)
        except ApiError as e:
            return fail(str(e), "Filling stopped here; not started.")
        new = api_field_value(field)
        report['sets'].append({'name': field['name'], 'old': old, 'new': new})
        api_say(app, f"PARAMETER API: {field['name']}: '{old}' -> '{new}'", echo=echo)
    if start:
        button = getattr(app, 'start_button', None)
        if button is None or api_is_disabled(button):
            return fail("The Start button is not available right now.", "Not started.")
        api_say(app, "PARAMETER API: pressing Start.", echo=echo)
        cb_errors = []
        had_rce = hasattr(root, 'report_callback_exception')
        prev_rce = getattr(root, 'report_callback_exception', None)

        def _capture_rce(exc, val, tb):
            cb_errors.append(f"{getattr(exc, '__name__', 'Exception')}: {val}")
            if prev_rce is not None:
                prev_rce(exc, val, tb)

        if had_rce:
            root.report_callback_exception = _capture_rce
        try:
            button.invoke()
        except Exception as e:
            cb_errors.append(f"{type(e).__name__}: {e}")
        finally:
            if had_rce:
                root.report_callback_exception = prev_rce
        running_now = bool(getattr(app, 'is_running', False))
        if cb_errors:
            report['started'] = running_now
            tail = "Run appears active despite error; inspect the window." if running_now else "Not started."
            return fail(f"Start raised {cb_errors[0]}", tail)
        report['started'] = running_now
        if not running_now:
            return fail("Start was pressed but the run did not begin.", "Check the window for details.")
        api_say(app, "PARAMETER API: Start accepted (run active).", echo=echo)
    return report


def api_fields_report(fields):
    return [{'name': f['name'], 'aliases': list(f.get('aliases', ())), 'kind': f['kind'],
             'value': api_field_value(f),
             'choices': api_field_choices(f), 'disabled': api_is_disabled(f['widget'])}
            for f in fields]


def api_check(app, root, sets):
    """Dry run in a hidden window: field list before, then a fill without Start."""
    fields = api_fields_report(api_discover_fields(root, app))
    report = api_apply(app, root, sets, start=False, echo=False)
    report['fields'] = fields
    return report


def api_print_check(report, as_json, module_name):
    if as_json:
        import json   # only for --check --json (the PICA Console reads it)
        print(json.dumps(dict(report, module=module_name)), flush=True)
        return
    print(f"{module_name}: {len(report['fields'])} fields")
    for f in report['fields']:
        extra = f"  [{', '.join(f['choices'][:8])}]" if f['choices'] else ""
        grey = "  (greyed out)" if f['disabled'] else ""
        print(f"  {f['name']} = '{f['value']}'{extra}{grey}")
    for s in report['sets']:
        print(f"  would set {s['name']}: '{s['old']}' -> '{s['new']}'")
    for e in report['errors']:
        print(f"  ERROR: {e}")
    print("Check OK: nothing was started." if not report['errors'] else "Check FAILED: nothing was started.")


def api_wants_cli(argv=None):
    """True when main() was given a '--' flag or -h (else: start as before)."""
    words = _api_sys.argv[1:] if argv is None else list(argv)
    return any(str(w).startswith('--') or str(w) == '-h' for w in words)


def api_main(gui_class, argv=None):
    """Entry point used by main() when there are command-line arguments."""
    argv = _api_sys.argv[1:] if argv is None else list(argv)
    module_name = os.path.splitext(os.path.basename(__file__))[0]
    try:
        req = api_parse_argv(argv)
    except ApiError as e:
        print(f"PARAMETER API ERROR: {e} Nothing was started.", file=_api_sys.stderr, flush=True)
        return 2
    if req['help']:
        print(API_BLOCK_HELP, flush=True)
        return 0
    root = tk.Tk()
    if req['check']:
        root.withdraw()
        root.state = lambda *a, **k: 'withdrawn'    # keep the window hidden
        try:
            app = gui_class(root)
            report = api_check(app, root, req['sets'])
        finally:
            try:
                root.destroy()
            except Exception:
                pass
        api_print_check(report, req['json'], module_name)
        return 1 if report['errors'] else 0
    app = gui_class(root)
    outcome = {}

    def _run_api_apply():
        try:
            rep = api_apply(app, root, req['sets'], req['start'])
        except Exception as e:
            import traceback as _api_tb
            rep = {
                'sets': [],
                'errors': [f"{type(e).__name__}: {e}"],
                'started': bool(getattr(app, 'is_running', False)),
            }
            api_say(app, f"PARAMETER API ERROR: {rep['errors'][0]}", error=True)
            try:
                print(_api_tb.format_exc(), file=_api_sys.stderr, flush=True)
            except Exception:
                pass
        outcome['report'] = rep
        status = "FAILED" if rep['errors'] else ("START ACCEPTED" if req['start'] else "FILLED")
        api_say(
            app,
            f"PARAMETER API OUTCOME: {module_name} -> {status} "
            f"(sets={len(rep['sets'])}, started={rep['started']}, errors={len(rep['errors'])})",
            error=bool(rep['errors']),
            echo=True,
        )

    root.after(API_APPLY_DELAY_MS, _run_api_apply)
    root.mainloop()
    rep = outcome.get('report')
    if rep is None:
        print(
            f"PARAMETER API OUTCOME: {module_name} -> FAILED (window closed before the request ran)",
            file=_api_sys.stderr,
            flush=True,
        )
        return 1
    if rep['errors']:
        return 1
    return 0


API_BLOCK_HELP = """PICA parameter API (Issue #53 X, experimental)
  --set "Field=value"      fill one field (repeatable)
  --cmd "A=1; B=2; start"  fill several fields; 'start' presses Start
  --start                  press Start after filling
  --check [--json]         dry run in a hidden window; lists every field
  Field names are the visible labels (no case, trailing ':' optional)."""
# END OF PARAMETER API BLOCK


def main():
    if api_wants_cli():   # parameter API (Issue #53 X); no '--' flag: as before
        raise SystemExit(api_main(CCRTempControlGUI))
    root = tk.Tk()
    CCRTempControlGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
