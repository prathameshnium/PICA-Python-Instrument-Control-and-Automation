"""
Module: Delta_RT_K6221_K2182_CCR_T_Control_GUI.py
Purpose: Low-Resistance Delta Mode R vs. T (CCR Heating) combining:
           * Keithley 6221 + 2182A nanovoltmeter in Delta Mode (10 nOhm - 100 MOhm)
           * Lake Shore Model 350 dual-heater zone control with seamless
             Output 2 (0.25 W, 25 ohm) -> Output 1 (7.5 W / 75 W) handover
           * Lake Shore Model 340 simultaneous passive logging of Sensors A & B
         GitHub Issue #53, Sections E & F.

Architecture & safety:
  * Dedicated I/O worker thread owns all three VISA sessions (K6221, LS350,
    LS340) so blocking SENS:DATA:FRESh? calls never freeze the Tk GUI.
  * Zone and bumpless-handover writes run in the worker BETWEEN delta
    transactions, never during one.  Two readings after any heater/range
    switch are tagged 'post_switch' in the CSV 'Event' column (never deleted).
  * LS350 T is read before and after SENS:DATA:FRESh?; both mean T and
    dT_Read_K are logged.  LS340 A/B is read after the delta reading via
    LS340Reader.read_ab() (never raises).
  * Never sends *RST to LS350 or LS340; never addresses the 2182A on GPIB.
  * Worker finally always executes safe_shutdown(): verified RANGE 1,0
    & 2,0 -> RAMP & MOUT 0 -> K6221 SOUR:SWE:ABOR & SOUR:CLE:IMM -> close.
"""

import csv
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
import matplotlib.gridspec as gridspec
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure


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
# CCR COMMON BLOCK  (dual LS350 + LS340 backend, Issue #53 E & F; copied
# verbatim into the four _CCR modules because PICA scripts are
# self-contained. tests/test_ccr_modules.py asserts the four copies are
# byte-identical: edit all four together.)
# =============================================================================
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
OUT2_MAX_CURRENT = 0.1
OUT2_COMPLIANCE_V = 10.0
OUT2_DEFAULT_RESISTANCE = 25.0      # 0.1^2 * 25 = 0.25 W on range 5

RANGE_STEP_CURRENT = 10 ** 0.5

# Handover & saturation thresholds
OUT2_SAT_HANDOVER_S = 30.0          # auto-handover if Out2 >= 98 % below SP
OUT1_SAT_UPSHIFT_S = 30.0           # auto-upshift Out1 range if < R5 & >= 98 %
SATURATION_WARN_S = 120.0           # warning threshold (matches v9.1)
HANDOVER_HYSTERESIS_K = 0.5         # setpoint-led up & return hysteresis
OUT1_TO_OUT2_POWER_FRAC = 0.6       # return to Out2 only if W1 <= 0.6 * Pfs2
MOUT_SEED_MAX_PCT = 60.0            # leave PID at least 40 % headroom

# Lab GPIB address hints (hints only; *IDN? always decides)
LAKESHORE350_ADDRESS_HINT = "::12::"
LAKESHORE340_ADDRESS_HINT = "::19::"
KEITHLEY6221_ADDRESS_HINT = "::13::"

# Default LS340 channel role labels (editable in UI, written to CSV headers)
DEFAULT_LS340_LABEL_A = "Cold Head"
DEFAULT_LS340_LABEL_B = "Sample Stage"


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
    """Same-output P scaling across decade range steps (identical to v9.1)."""
    step = 10.0 if display_is_power else RANGE_STEP_CURRENT
    return float(p) * step ** (int(from_range) - int(to_range))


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

PID_ULTRA = (0.2, 1.0, 0.0)
PID_SLOW = (0.5, 4.0, 0.0)
PID_MEDIUM = (20.0, 15.0, 0.0)
PID_FAST = (50.0, 20.0, 0.0)

PID_PRESETS = {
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
# In v9.1 compatibility tables MOUT is numeric 0.0; CCR dual-heater tables may
# use numeric MOUT or MOUT_AUTO ('auto') to seed/carry MOUT across handovers.
MOUT_AUTO = "auto"

# Exact v9.1 tables (tested for equality against T_Control_L350_RangeControl_GUI)
ZONES_CCR1 = (
    (CCR1_BOUND_K, 1, PID_CCR1_LOW + (0.0, 4), PID_CCR1_LOW + (0.0, 4)),
    (350.0, 1, PID_CCR1_HIGH + (0.0, 5), PID_CCR1_HIGH + (0.0, 5)),
)

ZONES_LN2 = (
    (100.0, 1, (0.2, 1.0, 0.0, 0.0, 5), (0.2, 1.0, 0.0, 0.0, 5)),
    (340.0, 1, (20.0, 15.0, 0.0, 0.0, 5), (20.0, 15.0, 0.0, 0.0, 5)),
)

# New CCR Dual-Heater presets (Issue #53 E - untested starting points).
# Crossover 6 K and R4 -> R5 at 18 K follow the 14 Dec 2026 cooldown
# analysis; fix the crossover with the Out 2 R5 open-loop reach test
# (equilibrium T_eq, bound = T_eq - 2 K) once a low-T sensor is fitted.
CCR_CROSSOVER_K = 6.0
CCR_R4_R5_BOUND_K = 18.0
ZONES_CCR_DUAL = (
    (CCR_CROSSOVER_K, 2, PID_CCR1_LOW + (0.0, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (CCR_R4_R5_BOUND_K, 1, PID_CCR1_LOW + (MOUT_AUTO, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (350.0, 1, PID_CCR1_HIGH + (MOUT_AUTO, 5), PID_CCR_OUT2_STAGE + (0.0, 5)),
)

ZONES_CCR_DUAL_STAGE = (
    (6.0, 2, PID_CCR1_LOW + (0.0, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (12.0, 1, PID_CCR1_LOW + (MOUT_AUTO, 4), PID_CCR_OUT2_STAGE + (0.0, 5)),
    (350.0, 1, PID_CCR1_HIGH + (MOUT_AUTO, 5), PID_CCR_OUT2_STAGE + (0.0, 5)),
)

CCR_ZONE_PRESETS = {
    "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)": {
        "zones": ZONES_CCR_DUAL,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 355.0,
        "rate_cap_on": False,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": "Untested starting point: Out 2 R5 (0.25 W) below 6 K, bumpless handover to Out 1 R4 (7.5 W) up to 18 K, R5 (75 W) above.",
    },
    "CCR Dual-Heater, Sample Stage (Out 2 < 6 K -> Out 1)": {
        "zones": ZONES_CCR_DUAL_STAGE,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 355.0,
        "rate_cap_on": False,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": "Untested starting point for weakly coupled sample stage: Out 2 R5 below 6 K, handover to Out 1 R4 / R5.",
    },
    "CCR Slow Heating (Dual-Heater + rate limits)": {
        "zones": ZONES_CCR_DUAL,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 355.0,
        "rate_cap_on": True,
        "rate_table": RATE_TABLE_CCR_SLOW,
        "desc": "Slow R(T) warming (0.3 K/min < 20 K, 0.5 < 60 K, 1 < 100 K, 2 K/min above) with dual-heater handover.",
    },
    "CCR 1, Out 1 only (v9.1 default, 1 W cold head)": {
        "zones": ZONES_CCR1,
        "t_min": 4.0,
        "t_max": 350.0,
        "max_temp": 355.0,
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

DEFAULT_CCR_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"
HARD_TEMP_DEFAULT_K = 355.0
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


def select_zone(zones: Sequence[tuple], temperature: float) -> int:
    if not zones:
        raise ValueError("zone table is empty")
    for idx, zone in enumerate(zones):
        if temperature <= zone[0]:
            return idx
    return len(zones) - 1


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
# --- PURE BUMPLESS HANDOVER STATE MACHINE                                  ---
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

    def __post_init__(self):
        if self.active_range is None:
            self.active_range = {1: 0, 2: 0}
        if self.active_mout is None:
            self.active_mout = {1: 0.0, 2: 0.0}
        if self.forced_range_override is None:
            self.forced_range_override = {}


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
      * {'action': 'handover', 'from_output': 2, 'to_output': 1, 'zone_idx': idx,
         'reason': str, 'watts': W0, 'pid': (P, I, D), 'mout': m, 'range': r}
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

    # Initial zone activation
    if state.active_zone is None:
        return {"action": "zone", "zone_idx": desired_idx, "reason": "initial"}

    cur_idx = state.active_zone
    cur_zone = zones[cur_idx]
    cur_outs = HEATER_OUTPUTS[cur_zone[1]]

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
                "range": int(r1),
            }

        # Still inside Output 2 zone (or no Out1 zone exists); check same-output zone change
        if desired_idx != cur_idx and desired_outs == (2,):
            return {"action": "zone", "zone_idx": desired_idx, "reason": f"T={temp:.3f} K"}
        return None

    # --- Case B: Currently running on Output 1 only ---
    if cur_outs == (1,):
        r1 = state.active_range.get(1, cur_zone[2][4])
        h1 = float(htr_pct.get(1, 0.0))

        # Check return to Output 2 (cooling / low-T return) with strict hysteresis + power check
        if desired_outs == (2,):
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
                return {
                    "action": "upshift",
                    "output": 1,
                    "from_range": int(r1),
                    "to_range": min(5, int(r1) + 1),
                    "reason": f"Out1 R{r1} saturated >=98 % for {sat_upshift_s:g} s below SP",
                }
        else:
            state.out1_sat_since = None

        # Standard Output 1 zone transition
        if desired_idx != cur_idx:
            return {"action": "zone", "zone_idx": desired_idx, "reason": f"T={temp:.3f} K"}
        return None

    # --- Case C: Both outputs active simultaneously ---
    if desired_idx != cur_idx:
        return {"action": "zone", "zone_idx": desired_idx, "reason": f"T={temp:.3f} K"}
    return None


# -----------------------------------------------------------------------------
# --- LAKE SHORE 350 CONTROL BACKEND (v9.1 + BUMPLESS HANDOVER)             ---
# -----------------------------------------------------------------------------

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

    def __init__(self, resource_manager=None, sleep_fn: Callable[[float], None] = time.sleep):
        self.lakeshore = None
        self.idn = ""
        self._sleep = sleep_fn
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
            idn = inst.query('*IDN?').strip()
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            raise
        self.lakeshore = inst
        self.idn = idn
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

    def _write(self, cmd: str) -> None:
        if not self.lakeshore:
            raise ConnectionError("Not connected to Lake Shore 350.")
        self.lakeshore.write(cmd)

    def _query(self, cmd: str) -> str:
        if not self.lakeshore:
            raise ConnectionError("Not connected to Lake Shore 350.")
        try:
            return self.lakeshore.query(cmd).strip()
        except Exception:
            # Retry once after clearing bus buffers on transient timeout
            try:
                if hasattr(self.lakeshore, "clear"):
                    self.lakeshore.clear()
            except Exception:
                pass
            return self.lakeshore.query(cmd).strip()

    def _fields(self, cmd: str, n: int) -> List[str]:
        parts = [p.strip() for p in self._query(cmd).split(",")]
        if len(parts) < n:
            raise ValueError(f"unexpected reply to {cmd}: '{','.join(parts)}'")
        return parts

    def clear_status(self) -> None:
        self._write("*CLS")

    def identify_resources(self, addresses: Iterable[str], timeout_ms: int = 2000) -> Dict[str, str]:
        out: Dict[str, str] = {}
        if not self.rm:
            return out
        for addr in addresses:
            try:
                inst = self.rm.open_resource(addr)
                try:
                    inst.timeout = timeout_ms
                    inst.read_termination = '\n'
                    inst.write_termination = '\n'
                    out[addr] = inst.query("*IDN?").strip()
                finally:
                    inst.close()
            except Exception as e:
                out[addr] = f"ERROR: {e}"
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

    def get_pid(self, output: int) -> Tuple[float, float, float]:
        parts = self._fields(f"PID? {output}", 3)
        return float(parts[0]), float(parts[1]), float(parts[2])

    def set_mout(self, output: int, value: float) -> None:
        val = float(value)
        if not 0.0 <= val <= 100.0:
            raise ValueError(f"MOUT must be 0-100 %, got {val:g}")
        self._write(f"MOUT {output},{val:.2f}")

    def get_mout(self, output: int) -> float:
        return float(self._query(f"MOUT? {output}"))

    def set_heater_range(self, output: int, range_code: int) -> None:
        range_code = int(range_code)
        if not (0 <= range_code <= 5):
            raise ValueError(f"Heater range must be 0-5, got {range_code}")
        self._write(f"RANGE {output},{range_code}")
        self._sleep(0.05)
        back = self.get_heater_range(output)
        if back != range_code:
            raise RuntimeError(
                f"RANGE {output},{range_code} did not stick: RANGE? {output} = {back}."
            )

    def get_heater_range(self, output: int) -> int:
        return int(float(self._query(f"RANGE? {output}")))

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

        Exact safety order (outgoing heater OFF before incoming RANGE ON):
          1. RAMP to,0,0 ; SETP to,<carry_sp>
          2. Verify/set OUTMODE to,1,<in>,0
          3. PID to,P,I,D ; MOUT to,<seed>
          4. (if ramping) RAMP to,1,<rate> ; SETP to,<target>   [to still RANGE 0]
          5. RANGE from,0 (verified) ; MOUT from,0              [old heater OFF first]
          6. RANGE to,<range_to> (verified)                     [new heater ON last]
          7. RAMP from,0,0 ; SETP from,<current_temp>           [idle output pinned]
        """
        sp_carry = float(current_temp if carry_sp is None else carry_sp)
        self._write(f"RAMP {to_output},0,0")
        self._write(f"SETP {to_output},{sp_carry:.3f}")
        self.prepare_output(to_output, control_input)
        self.set_pid(to_output, *pid)
        self.set_mout(to_output, mout_to)
        if ramping and rate_k_min > 0:
            self._write(f"RAMP {to_output},1,{float(rate_k_min):g}")
            self._write(f"SETP {to_output},{float(target_k):.3f}")
        else:
            self._write(f"SETP {to_output},{float(target_k):.3f}")

        # Outgoing heater OFF first, then incoming heater ON last
        self.set_heater_range(from_output, 0)
        self.set_mout(from_output, 0.0)
        self.set_heater_range(to_output, int(range_to))
        self.pin_idle(from_output, current_temp, stop_ramp_first=True)

    # -- Heater setup, sensor, display, TLIMIT --

    def get_heater_setup(self, output: int = 1) -> Dict[str, Any]:
        parts = self._fields(f"HTRSET? {output}", 4)
        return {
            "resistance": int(float(parts[0])),
            "max_current": int(float(parts[1])),
            "user_current": float(parts[2]),
            "display": int(float(parts[3])),
        }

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

    def get_tlimit(self, control_input: str) -> float:
        return float(self._query(f"TLIMIT? {control_input}"))

    def set_tlimit(self, control_input: str, limit_k: float) -> float:
        old = self.get_tlimit(control_input)
        self._write(f"TLIMIT {control_input},{float(limit_k):.2f}")
        return old

    # -- Readings --

    def get_temperature(self, control_input: str = "A") -> float:
        return float(self._query(f"KRDG? {control_input}"))

    def get_reading_status_code(self, control_input: str = "A") -> int:
        return int(float(self._query(f"RDGST? {control_input}")))

    def get_reading_status(self, control_input: str = "A") -> str:
        code = self.get_reading_status_code(control_input)
        return ", ".join(n for bit, n in self.RDGST_BITS if code & bit)

    def get_setpoint(self, output: int) -> float:
        return float(self._query(f"SETP? {output}"))

    def get_heater_output(self, output: int) -> float:
        return float(self._query(f"HTR? {output}"))

    def get_heater_status(self, output: int) -> Tuple[int, str]:
        code = int(float(self._query(f"HTRST? {output}")))
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    def check_analog_outputs_active(self) -> List[int]:
        """Return analog outputs (3, 4) currently in a control mode (mode != 0)."""
        active = []
        for out in (3, 4):
            try:
                m = self.get_output_mode(out)
                if m.get("mode", 0) != 0:
                    active.append(out)
            except Exception:
                pass
        return active

    # -- Safe stop & shutdown --

    def safe_off(self, outputs: Sequence[int] = (1, 2), verify: bool = True) -> List[str]:
        """Turn off heaters (RANGE n,0 verified), stop ramps, and clear MOUT n,0.

        Each write runs in its own try block so a failure on one command never
        blocks turning off the other output.  Returns list of problem strings.
        """
        if not self.lakeshore:
            return [f"LS350 not connected: RANGE 0 not sent to {list(outputs)}"]
        problems: List[str] = []
        for n in outputs:
            try:
                self._write(f"RANGE {n},0")
                if verify:
                    self._sleep(0.03)
                    rb = int(float(self.lakeshore.query(f"RANGE? {n}").strip()))
                    if rb != 0:
                        problems.append(f"RANGE? {n} read back {rb} after RANGE {n},0")
            except Exception as e:
                problems.append(f"RANGE {n},0 failed: {e}")
        for n in outputs:
            try:
                self._write(f"RAMP {n},0,0")
            except Exception as e:
                problems.append(f"RAMP {n},0,0 failed: {e}")
        for n in outputs:
            try:
                self._write(f"MOUT {n},0")
            except Exception as e:
                problems.append(f"MOUT {n},0 failed: {e}")
        return problems

    def close(self) -> None:
        if self.lakeshore:
            try:
                self.lakeshore.close()
            except Exception:
                pass
            finally:
                self.lakeshore = None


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
    return ", ".join(names) if names else f"RDGST {val}"


class LS340Reader:
    """Auxiliary dual-sensor (A & B) reader for Lake Shore Model 340.

    The LS340 is a side log: nothing it does may disturb the sample
    measurement. So:
      * Never sends *RST or Model 350 syntax (RANGE 1,0 / HTR? 1).
      * Verifies MODEL340 in *IDN? on connect.
      * try_connect() never raises; a failed connect keeps the address and
        read_ab() retries it every BACKOFF_S seconds.
      * read_ab() NEVER raises: (T_A, T_B, status_A, status_B) with NaN and
        a status text on error. After FAIL_LIMIT consecutive failures the
        session is dropped and reopened at most every BACKOFF_S seconds, so
        a dead LS340 costs one short timeout per BACKOFF_S, not one per point.
      The status texts end up flagged in the separate LS340 log file.
    """

    MODEL_TOKENS = ("MODEL340", "MODEL 340")
    BACKOFF_S = 30.0
    FAIL_LIMIT = 3

    def __init__(self, resource_manager=None, sleep_fn: Callable[[float], None] = time.sleep):
        self.instrument = None
        self.idn = ""
        self.address = ""
        self.timeout_ms = 2000
        self._sleep = sleep_fn
        self.consecutive_errors = 0
        self._next_retry_at = 0.0
        self.last_error = ""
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

    def connect(self, visa_address: str, timeout_ms: int = 2000) -> str:
        if not self.rm:
            raise ConnectionError("PyVISA is not available.")
        self.address = str(visa_address)
        self.timeout_ms = int(timeout_ms)
        inst = self.rm.open_resource(visa_address)
        inst.timeout = timeout_ms
        inst.read_termination = '\n'
        inst.write_termination = '\n'
        try:
            idn = inst.query("*IDN?").strip()
        except Exception:
            try:
                inst.close()
            except Exception:
                pass
            raise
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
            self.instrument.write("*CLS")

    def get_heater_range(self) -> int:
        if not self.instrument:
            raise ConnectionError("Not connected to Lake Shore 340.")
        return int(float(self.instrument.query("RANGE?").strip()))

    def get_heater_output(self) -> float:
        if not self.instrument:
            raise ConnectionError("Not connected to Lake Shore 340.")
        return float(self.instrument.query("HTR?").strip())

    def ensure_heater_off(self) -> int:
        """Send 340-dialect RANGE 0 and verify RANGE? == 0."""
        if not self.instrument:
            raise ConnectionError("Not connected to Lake Shore 340.")
        self.instrument.write("*CLS")
        self._sleep(0.1)
        self.instrument.write("RANGE 0")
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

    def read_ab(self, now: Optional[float] = None) -> Tuple[float, float, str, str]:
        """Read Sensor A & B plus RDGST? A/B.  Never raises."""
        now = time.monotonic() if now is None else float(now)
        if not self.instrument:
            if not self.address:
                return math.nan, math.nan, "disconnected", "disconnected"
            if now < self._next_retry_at:
                return math.nan, math.nan, "no response", "no response"
            try:
                self.connect(self.address, self.timeout_ms)
            except Exception as e:
                self.last_error = str(e)
                self._next_retry_at = now + self.BACKOFF_S
                if isinstance(e, RuntimeError) and "not a Lake Shore Model 340" in str(e):
                    self.address = ""
                return math.nan, math.nan, "no response", "no response"
        try:
            ta = float(self.instrument.query("KRDG? A").strip())
            tb = float(self.instrument.query("KRDG? B").strip())
            sa_code = int(float(self.instrument.query("RDGST? A").strip()))
            sb_code = int(float(self.instrument.query("RDGST? B").strip()))
            self.consecutive_errors = 0
            self.last_error = ""
            return ta, tb, describe_ls340_status(sa_code), describe_ls340_status(sb_code)
        except Exception as e:
            self.consecutive_errors += 1
            self.last_error = str(e)
            if self.consecutive_errors >= self.FAIL_LIMIT:
                self._drop_session()
                self._next_retry_at = now + self.BACKOFF_S
            tag = "timeout" if "TMO" in str(e).upper() else f"err:{type(e).__name__}"
            return math.nan, math.nan, tag, tag

    def close(self) -> None:
        """Close the session and forget the address (no further retries)."""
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

class LS340LogFile:
    """Separate CSV for the Lake Shore 340 sensors A and B.

    The sample data file carries only the sample and LS350 columns. The LS340
    goes to <data file>_LS340.csv with the same Timestamp and Elapsed_s, so
    the two files line up row for row. Opened whenever an LS340 address was
    given, even if it is not answering: a bad or missing LS340 reading is
    written as NaN with Flag = FLAG and its status, and never stops or slows
    the sample measurement. A write failure is reported once.
    """

    HEADER = ("Timestamp", "Elapsed_s", "T_LS340_A_K", "T_LS340_B_K",
              "RDGST_340A", "RDGST_340B", "Flag")

    @staticmethod
    def flag_for(ta: float, tb: float, sa: str, sb: str) -> str:
        ok = (sa == "OK" and sb == "OK"
              and math.isfinite(ta) and math.isfinite(tb))
        return "" if ok else "FLAG"

    def __init__(self):
        self.fh = None
        self.writer = None
        self.path = None
        self._warned = False

    @staticmethod
    def path_for(data_path: str) -> str:
        stem, ext = os.path.splitext(data_path)
        return f"{stem}_LS340{ext or '.csv'}"

    @property
    def is_open(self) -> bool:
        return self.writer is not None

    def open(self, data_path: str, idn: str, label_a: str, label_b: str) -> str:
        self.close()
        self.path = self.path_for(data_path)
        self.fh = open(self.path, 'w', newline='', encoding='utf-8')
        self.writer = csv.writer(self.fh)
        self._warned = False
        self.writer.writerow([ascii_label(
            f"# LS340: {idn or 'not answering at start'} | A={label_a}, B={label_b}"
        )])
        self.writer.writerow([ascii_label(
            f"# Companion to {os.path.basename(data_path)}; rows share Timestamp and Elapsed_s"
        )])
        self.writer.writerow(list(self.HEADER))
        self.fh.flush()
        return self.path

    def write(self, timestamp: str, elapsed: float, ta: float, tb: float,
              sa: str, sb: str) -> Optional[str]:
        """Append one row. Returns a warning text the first time a write fails."""
        if self.writer is None:
            return None
        try:
            self.writer.writerow([
                timestamp, f"{elapsed:.2f}",
                f"{ta:.4f}" if math.isfinite(ta) else "NaN",
                f"{tb:.4f}" if math.isfinite(tb) else "NaN",
                ascii_label(sa), ascii_label(sb),
                self.flag_for(ta, tb, sa, sb),
            ])
            self.fh.flush()
            os.fsync(self.fh.fileno())
            self._warned = False
            return None
        except Exception as e:
            if self._warned:
                return None
            self._warned = True
            return f"LS340 log write failed: {e}"

    def close(self) -> None:
        if self.fh is not None:
            try:
                self.fh.flush()
                self.fh.close()
            except Exception:
                pass
        self.fh = None
        self.writer = None

# END OF CCR COMMON BLOCK


def _is_gpib_address(resource, hint):
    """True if resource is on the GPIB primary address named in hint, such
    as "::19::" or "::23::INSTR", on any board. Secondary-address copies
    (board::primary::secondary::INSTR), which a Lakeshore answers on, are
    not a match."""
    want = [part for part in hint.split("::") if part.isdigit()][:1]
    parts = resource.split("::")
    return (len(parts) == 3 and parts[0].upper().startswith("GPIB")
            and parts[1:2] == want)


def run_script_process(script_path):
    try:
        os.chdir(os.path.dirname(script_path))
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")


def launch_plotter_utility():
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        plotter_path = os.path.join(script_dir, "..", "..", "utils", "PlotterUtil_GUI.py")
        if not os.path.exists(plotter_path):
            messagebox.showerror("File Not Found", f"Plotter utility not found:\n{plotter_path}")
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scanner_path = os.path.join(script_dir, "..", "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror("File Not Found", f"GPIB Scanner not found:\n{scanner_path}")
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch GPIB Scanner: {e}")


def setup_keithley_delta(keithley, current_a, compliance_v, log_fn=None):
    """Arm Keithley 6221 + 2182A for Delta Mode without addressing 2182A on GPIB."""
    keithley.write("*rst; status:preset; *cls")
    try:
        nvpr = int(float(keithley.query("SOUR:DELT:NVPR?").strip()))
        if nvpr != 1 and log_fn:
            log_fn(f"WARN: SOUR:DELT:NVPR? returned {nvpr} (check 6221-2182A RS-232/Trigger link).")
    except Exception:
        pass
    keithley.write(f"SOUR:DELT:HIGH {current_a}")
    keithley.write(f"SOUR:DELT:PROT {compliance_v}")
    keithley.write("SOUR:DELT:ARM")
    time.sleep(0.8)
    try:
        armed = int(float(keithley.query("SOUR:DELT:ARM?").strip()))
        if armed != 1:
            raise RuntimeError(f"Keithley 6221 failed to arm Delta Mode (SOUR:DELT:ARM? = {armed}).")
    except RuntimeError:
        raise
    except Exception:
        pass
    keithley.write("INIT:IMM")


def read_keithley_delta_voltage(keithley):
    raw = keithley.query("SENSe:DATA:FRESh?").strip()
    return float(raw.split(",")[0])


class DeltaCCRTControlGUI:
    """Low-Resistance Delta Mode R-T (CCR Heating, Dual-Heater LS350 + LS340 A/B)."""

    PROGRAM_VERSION = "1.0"
    LEFT_PANEL_WIDTH = 560

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_MUTED = '#6E625A'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#BA6B5E'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_OK_GREEN = '#8AB845'
    CLR_OUT2_BLUE = '#5E7FBA'
    CLR_LS340_A = '#2D6A4F'
    CLR_LS340_B = '#7A4996'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_GRAPH_BG = '#F4EFEA'

    FONT_BASE = ('Segoe UI', 10)
    FONT_SMALL = ('Segoe UI', 9)
    FONT_TABLE = ('Segoe UI', 9)
    FONT_TITLE = ('Segoe UI', 12, 'bold')
    FONT_CONSOLE = ('Consolas', 9)

    def __init__(self, root):
        self.root = root
        self.root.title(
            f"Delta Mode R-T — CCR Heating (K6221/2182 + LS350 Dual-Heater + LS340) v{self.PROGRAM_VERSION}"
        )
        self.root.geometry("1560x940")
        self.root.minsize(1200, 740)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.is_running = False
        self.logo_image = None
        self.save_dir = ""
        self.resource_labels = {}
        self._plot_dirty = False
        self._closing_pending = False
        self._close_deadline = 0.0

        self.stop_event = threading.Event()
        self.cmd_queue = queue.Queue()
        self.data_queue = queue.Queue()
        self.visa_queue = queue.Queue()
        self.worker_thread = None
        self.worker_done = threading.Event()
        self.worker_done.set()

        self.data_storage = {
            'time': [], 'temperature': [], 'setpoint': [],
            'ls340_a': [], 'ls340_b': [],
            'voltage': [], 'resistance': [],
            'heater1': [], 'heater2': [],
        }
        self.log_scale_var = tk.BooleanVar(master=self.root, value=True)
        self.out2_resistance = OUT2_DEFAULT_RESISTANCE
        self._ui_ready = False

        self.setup_styles()
        self.create_widgets()
        if self._ui_ready:
            self._refresh_states()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('Card.TFrame', background=self.CLR_FRAME_BG)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.configure('Muted.TLabel', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_MUTED, font=self.FONT_SMALL)
        style.configure('Bold.TLabel', background=self.CLR_FRAME_BG, font=('Segoe UI', 10, 'bold'))
        style.configure('TCheckbutton', background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        style.configure('TButton', font=self.FONT_BASE, padding=(7, 5),
                        foreground=self.CLR_ACCENT_GOLD, background=self.CLR_HEADER,
                        borderwidth=0, focusthickness=0, focuscolor='none')
        style.map('TButton',
                  background=[('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD)],
                  foreground=[('disabled', '#A89C92'), ('active', self.CLR_TEXT_DARK),
                              ('hover', self.CLR_TEXT_DARK)])
        style.configure('Start.TButton', background=self.CLR_ACCENT_GREEN,
                        foreground=self.CLR_TEXT_DARK)
        style.map('Start.TButton', background=[('active', '#8AB845'), ('hover', '#8AB845')])
        style.configure('Stop.TButton', background=self.CLR_ACCENT_RED, foreground='#FFFFFF')
        style.map('Stop.TButton', background=[('active', '#D63C2A'), ('hover', '#D63C2A')])
        style.configure('TLabelframe', background=self.CLR_FRAME_BG, bordercolor='#BA6B5E')
        style.configure('TLabelframe.Label', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        style.configure('TEntry', fieldbackground=self.CLR_GRAPH_BG,
                        foreground=self.CLR_TEXT_DARK, insertcolor=self.CLR_TEXT_DARK)
        style.configure('TCombobox', fieldbackground=self.CLR_GRAPH_BG,
                        foreground=self.CLR_TEXT_DARK)
        mpl.rcParams.update({'font.family': 'Segoe UI', 'font.size': 10,
                             'axes.titlesize': 12, 'axes.labelsize': 10})

    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        ttk.Label(
            header,
            text="Low Resistance Delta R-T — CCR Heating (K6221/2182 + LS350 + LS340)",
            style='Header.TLabel', font=('Segoe UI', 13, 'bold'),
            foreground=self.CLR_ACCENT_GOLD,
        ).pack(side='left', padx=16, pady=8)
        ttk.Button(header, text="Plot", command=launch_plotter_utility,
                   width=5).pack(side='right', padx=(4, 10), pady=5)
        ttk.Button(header, text="GPIB", command=launch_gpib_scanner,
                   width=5).pack(side='right', padx=4, pady=5)
        tk.Label(
            header, text="LOW-R HEATING", bg=self.CLR_ACCENT_RED, fg="#FFFFFF",
            font=('Segoe UI', 9, 'bold'), padx=8, pady=3,
        ).pack(side='right', padx=6, pady=6)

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
        canvas = tk.Canvas(panel, bg=self.CLR_BG_DARK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(panel, orient='vertical', command=canvas.yview)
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

        canvas.bind('<Enter>', lambda e: canvas.bind_all('<MouseWheel>', _on_mousewheel))
        canvas.bind('<Leave>', lambda e: canvas.unbind_all('<MouseWheel>'))

        frame.grid_columnconfigure(0, weight=1)
        self._create_info_panel(frame, 0)
        self._create_instruments_panel(frame, 1)
        self._create_params_panel(frame, 2)
        self._create_zones_panel(frame, 3)

    def _inline_entry(self, parent, default, width):
        e = ttk.Entry(parent, width=width, font=self.FONT_BASE, justify='center')
        e.insert(0, default)
        e.pack(side='left', padx=3)
        return e

    def _create_info_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='Information')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure(1, weight=1)
        logo_size = 70
        logo_canvas = Canvas(frame, width=logo_size, height=logo_size,
                             bg=self.CLR_FRAME_BG, highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=8, pady=5)
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
            logo_path = os.path.join(script_dir, "..", "..", "assets", "LOGO", "UGC_DAE_CSR_NBG.jpeg")
            if PIL_AVAILABLE and os.path.exists(logo_path):
                img = Image.open(logo_path).resize((logo_size, logo_size), Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(logo_size / 2, logo_size / 2, image=self.logo_image)
        except Exception:
            pass
        ttk.Label(frame, text="UGC-DAE CSR — Mumbai Centre",
                  style='Bold.TLabel').grid(row=0, column=1, padx=6, pady=(6, 0), sticky='w')
        ttk.Label(frame, text="Delta Mode R-T (10 nOhm - 100 MOhm) | CCR Heating",
                  style='Muted.TLabel').grid(row=1, column=1, padx=6, sticky='w')
        ttk.Label(frame, text="K6221/2182 + LS350 Dual-Heater + LS340 A/B | Worker I/O thread",
                  style='Muted.TLabel').grid(row=2, column=1, padx=6, pady=(0, 5), sticky='w')

    def _create_instruments_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='1. Instruments (3 VISA: K6221 + LS350 + LS340)')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure(0, weight=1)

        r0 = ttk.Frame(frame, style='Card.TFrame')
        r0.grid(row=0, column=0, sticky='ew', padx=8, pady=2)
        ttk.Label(r0, text="K6221:", width=9).pack(side='left')
        self.keithley_cb = ttk.Combobox(r0, font=self.FONT_BASE, state='readonly', width=30)
        self.keithley_cb.pack(side='left', fill='x', expand=True, padx=4)

        r1 = ttk.Frame(frame, style='Card.TFrame')
        r1.grid(row=1, column=0, sticky='ew', padx=8, pady=2)
        ttk.Label(r1, text="LS350:", width=9).pack(side='left')
        self.ls350_cb = ttk.Combobox(r1, font=self.FONT_BASE, state='readonly', width=24)
        self.ls350_cb.pack(side='left', fill='x', expand=True, padx=4)
        ttk.Label(r1, text="In:").pack(side='left')
        self.input_var = tk.StringVar(value='A')
        self.input_cb = ttk.Combobox(r1, textvariable=self.input_var,
                                     values=['A', 'B', 'C', 'D'], state='readonly', width=3)
        self.input_cb.pack(side='left', padx=2)

        r2 = ttk.Frame(frame, style='Card.TFrame')
        r2.grid(row=2, column=0, sticky='ew', padx=8, pady=2)
        self.use_ls340_var = tk.BooleanVar(value=True)
        self.use_ls340_cb = ttk.Checkbutton(r2, text="LS340:", variable=self.use_ls340_var,
                                            command=self._refresh_states)
        self.use_ls340_cb.pack(side='left')
        self.ls340_cb = ttk.Combobox(r2, font=self.FONT_BASE, state='readonly', width=28)
        self.ls340_cb.pack(side='left', fill='x', expand=True, padx=4)

        r3 = ttk.Frame(frame, style='Card.TFrame')
        r3.grid(row=3, column=0, sticky='w', padx=8, pady=2)
        ttk.Label(r3, text="A:").pack(side='left')
        self.ls340_label_a = self._inline_entry(r3, DEFAULT_LS340_LABEL_A, 11)
        ttk.Label(r3, text="B:").pack(side='left', padx=(4, 0))
        self.ls340_label_b = self._inline_entry(r3, DEFAULT_LS340_LABEL_B, 11)
        ttk.Button(r3, text="Swap", command=self._swap_ls340_labels).pack(side='left', padx=3)
        self.scan_btn = ttk.Button(r3, text="Scan", command=self.start_visa_scan)
        self.scan_btn.pack(side='left', padx=3)

    def _create_params_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='2. Sample, Delta Mode & Ramp')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure((0, 1), weight=1)
        self.entries = {}

        r0 = ttk.Frame(frame, style='Card.TFrame')
        r0.grid(row=0, column=0, columnspan=2, sticky='ew', padx=8, pady=3)
        ttk.Label(r0, text="Sample Name:").pack(side='left')
        self.entries["Sample Name"] = ttk.Entry(r0, font=self.FONT_BASE)
        self.entries["Sample Name"].insert(0, "CCR_Sample")
        self.entries["Sample Name"].pack(side='left', fill='x', expand=True, padx=6)

        specs = [
            ("Apply Current (A)", "1E-6", 1, 0),
            ("Compliance (V)", "10", 1, 1),
            ("Target Temp (K)", "300", 2, 0),
            ("Ramp Rate (K/min)", "1.0", 2, 1),
            ("Safety Cutoff (K)", "355", 3, 0),
            ("Read Delay (s)", "1.0", 3, 1),
        ]
        for label, default, row_i, col_i in specs:
            cell = ttk.Frame(frame, style='Card.TFrame')
            cell.grid(row=row_i, column=col_i, sticky='ew', padx=8, pady=2)
            ttk.Label(cell, text=f"{label}:").pack(side='left')
            e = ttk.Entry(cell, width=10, font=self.FONT_BASE, justify='center')
            e.insert(0, default)
            e.pack(side='right')
            self.entries[label] = e

        r4 = ttk.Frame(frame, style='Card.TFrame')
        r4.grid(row=4, column=0, columnspan=2, sticky='ew', padx=8, pady=3)
        self.ls340_off_start_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            r4, text="Verify LS340 heater OFF at Start",
            variable=self.ls340_off_start_var,
        ).pack(side='left')
        self.rate_cap_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            r4, text="Slow rate cap", variable=self.rate_cap_var,
        ).pack(side='right')

        r5 = ttk.Frame(frame, style='Card.TFrame')
        r5.grid(row=5, column=0, columnspan=2, sticky='ew', padx=8, pady=3)
        self.browse_btn = ttk.Button(r5, text="Browse Save Folder...", command=self._browse_save_dir)
        self.browse_btn.pack(side='left', fill='x', expand=True)

        btns = ttk.Frame(frame, style='Card.TFrame')
        btns.grid(row=6, column=0, columnspan=2, sticky='ew', padx=6, pady=(4, 6))
        btns.grid_columnconfigure((0, 1), weight=1)
        self.start_button = ttk.Button(btns, text="Start Delta R-T Heating",
                                       style='Start.TButton', command=self.start_measurement)
        self.start_button.grid(row=0, column=0, sticky='ew', padx=4)
        self.stop_button = ttk.Button(btns, text="Stop (Heaters Off)",
                                      style='Stop.TButton', command=self.stop_measurement)
        self.stop_button.grid(row=0, column=1, sticky='ew', padx=4)

    def _create_zones_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='3. CCR Dual-Heater Zones (Out2 -> Out1 Handover)')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure(0, weight=1)

        pf = ttk.Frame(frame, style='Card.TFrame')
        pf.grid(row=0, column=0, sticky='ew', padx=6, pady=3)
        self.preset_var = tk.StringVar(value=DEFAULT_CCR_PRESET)
        self.preset_cb = ttk.Combobox(
            pf, textvariable=self.preset_var, state='readonly',
            values=list(CCR_ZONE_PRESETS.keys()), width=42,
        )
        self.preset_cb.pack(side='left', fill='x', expand=True)
        self.preset_cb.bind('<<ComboboxSelected>>', lambda e: self._on_preset_selected())

        self.zone_table = ttk.Frame(frame, style='Card.TFrame')
        self.zone_table.grid(row=1, column=0, sticky='ew', padx=6, pady=2)
        for col, text in enumerate(("Up to K", "Htr", "P", "I", "D", "MOUT", "Rng")):
            ttk.Label(self.zone_table, text=text, style='Muted.TLabel').grid(row=0, column=col, padx=2)

        self.zone_rows = []
        for z in CCR_ZONE_PRESETS[DEFAULT_CCR_PRESET]["zones"]:
            self._add_compact_zone_row(z)

        zb = ttk.Frame(frame, style='Card.TFrame')
        zb.grid(row=2, column=0, sticky='ew', padx=6, pady=(2, 5))
        zb.grid_columnconfigure((0, 1, 2), weight=1)
        self.zone_add_btn = ttk.Button(zb, text="+ Add", command=self._add_default_row)
        self.zone_add_btn.grid(row=0, column=0, sticky='ew', padx=2)
        self.zone_del_btn = ttk.Button(zb, text="- Remove", command=self._remove_zone_row)
        self.zone_del_btn.grid(row=0, column=1, sticky='ew', padx=2)
        self.zone_apply_btn = ttk.Button(zb, text="Apply live", command=self._apply_zones_live)
        self.zone_apply_btn.grid(row=0, column=2, sticky='ew', padx=2)

    def _add_compact_zone_row(self, z):
        ub, heater, o1, o2 = z
        r = len(self.zone_rows) + 1
        active = o2 if heater == 2 else o1
        widgets = []
        e_ub = ttk.Entry(self.zone_table, width=6, font=self.FONT_TABLE, justify='center')
        e_ub.insert(0, f"{ub:g}")
        e_ub.grid(row=r, column=0, padx=2, pady=1)
        widgets.append(e_ub)

        htr_var = tk.StringVar(value="Out 2" if heater == 2 else "Out 1")
        htr_cb = ttk.Combobox(self.zone_table, textvariable=htr_var, values=["Out 1", "Out 2"],
                              state='readonly', width=5)
        htr_cb.grid(row=r, column=1, padx=2, pady=1)
        widgets.append(htr_cb)

        cells = {}
        for col, (key, val, width) in enumerate((
            ('p', active[0], 5), ('i', active[1], 4), ('d', active[2], 3), ('mout', active[3], 5),
        ), start=2):
            e = ttk.Entry(self.zone_table, width=width, font=self.FONT_TABLE, justify='center')
            e.insert(0, val if isinstance(val, str) else f"{val:g}")
            e.grid(row=r, column=col, padx=1, pady=1)
            widgets.append(e)
            cells[key] = e

        rv = tk.StringVar(value=str(int(active[4])))
        rcb = ttk.Combobox(self.zone_table, textvariable=rv, values=['5', '4', '3', '2', '1'],
                           state='readonly', width=2)
        rcb.grid(row=r, column=6, padx=2, pady=1)
        widgets.append(rcb)

        self.zone_rows.append({
            'ub': e_ub, 'htr_var': htr_var, 'htr_cb': htr_cb,
            'cells': cells, 'range_var': rv, 'range_cb': rcb, 'widgets': widgets,
        })

    def _add_default_row(self):
        preset = CCR_ZONE_PRESETS[self.preset_var.get()]
        self._add_compact_zone_row(preset["zones"][-1])

    def _remove_zone_row(self):
        if len(self.zone_rows) <= 1:
            return
        for w in self.zone_rows.pop()['widgets']:
            w.destroy()

    def _on_preset_selected(self):
        preset = CCR_ZONE_PRESETS[self.preset_var.get()]
        while self.zone_rows:
            for w in self.zone_rows.pop()['widgets']:
                w.destroy()
        for z in preset["zones"]:
            self._add_compact_zone_row(z)
        self.rate_cap_var.set(bool(preset["rate_cap_on"]))
        self.log(f"Preset loaded: {self.preset_var.get()}")

    def _collect_zones(self):
        zones = []
        for row in self.zone_rows:
            ub = float(row['ub'].get())
            heater = 2 if row['htr_var'].get() == "Out 2" else 1
            p = float(row['cells']['p'].get())
            i = float(row['cells']['i'].get())
            d = float(row['cells']['d'].get())
            mout = validate_mout(row['cells']['mout'].get())
            rng = int(row['range_var'].get())
            validate_pid(p, i, d)
            tup = (p, i, d, mout, rng)
            o1 = tup if heater == 1 else (PID_CCR1_LOW + (0.0, 4))
            o2 = tup if heater == 2 else (PID_CCR_OUT2_STAGE + (0.0, 5))
            zones.append((ub, heater, o1, o2))
        zones.sort(key=lambda z: z[0])
        bounds = [z[0] for z in zones]
        if len(set(bounds)) != len(bounds):
            raise ValueError("Two zones share the same 'Up to K' bound.")
        return zones

    def _apply_zones_live(self):
        if not self.is_running:
            return
        try:
            zones = self._collect_zones()
            self.cmd_queue.put(("apply_zones", zones))
            self.log("Queued live zone table update for worker thread.")
        except Exception as e:
            self.log(f"ERROR in zone table: {e}")

    def _populate_right_panel(self, panel):
        panel.grid_rowconfigure(2, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        status_frame = ttk.Frame(panel)
        status_frame.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        status_frame.grid_columnconfigure(0, weight=1)
        self.lbl_status = tk.Label(
            status_frame, text="READY: LOW-RESISTANCE DELTA R-T (CCR HEATING)",
            font=('Segoe UI', 12, 'bold'), bg=self.CLR_FRAME_BG,
            fg=self.CLR_TEXT_DARK, pady=7, padx=10, anchor='w',
        )
        self.lbl_status.grid(row=0, column=0, sticky='ew')
        self.lbl_current_temp = tk.Label(
            status_frame, text="--- K", font=('Segoe UI', 22, 'bold'),
            bg=self.CLR_FRAME_BG, fg=self.CLR_ACCENT_RED, padx=14,
        )
        self.lbl_current_temp.grid(row=0, column=1, sticky='e', padx=(8, 0))

        strip = tk.Frame(panel, bg=self.CLR_FRAME_BG)
        strip.grid(row=1, column=0, sticky='ew', pady=(0, 5))
        self.present = {}
        for col, key in enumerate(("Resistance", "Voltage", "LS340 A", "LS340 B", "Out 1", "Out 2")):
            strip.grid_columnconfigure(col, weight=1)
            tk.Label(strip, text=key, bg=self.CLR_FRAME_BG, fg=self.CLR_MUTED,
                     font=self.FONT_SMALL).grid(row=0, column=col, sticky='w', padx=5, pady=(3, 0))
            vl = tk.Label(strip, text="--", bg=self.CLR_FRAME_BG, fg=self.CLR_TEXT_DARK,
                          font=('Segoe UI', 9, 'bold'), anchor='w')
            vl.grid(row=1, column=col, sticky='w', padx=5, pady=(0, 3))
            self.present[key] = vl

        graph_container = ttk.LabelFrame(panel, text='Live Delta Mode R-T & Dual-Controller Traces')
        graph_container.grid(row=2, column=0, sticky='nsew')
        top_bar = tk.Frame(graph_container, bg=self.CLR_GRAPH_BG)
        top_bar.pack(side='top', fill='x', padx=5, pady=(2, 0))
        ttk.Checkbutton(
            top_bar, text="Log Resistance Axis", variable=self.log_scale_var,
            command=self._update_y_scale,
        ).pack(side='right', padx=5)

        self.figure = Figure(figsize=(8, 6.5), dpi=100, facecolor=self.CLR_GRAPH_BG)
        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0])
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1])

        self.line_main, = self.ax_main.plot([], [], color=self.CLR_ACCENT_RED, marker='o',
                                            markersize=2.5, linestyle='-')
        self.ax_main.set_title("Resistance vs. Sample Temperature (LS350)", fontweight='bold')
        self.ax_main.set_ylabel("Resistance (Ohm)")
        self.ax_main.grid(True, which="both", linestyle='--', alpha=0.6)
        self._update_y_scale()

        self.line_sub1, = self.ax_sub1.plot([], [], color=self.CLR_ACCENT_GOLD, marker='.',
                                            markersize=2.5, linestyle='-')
        self.ax_sub1.set_xlabel("Temperature (K)")
        self.ax_sub1.set_ylabel("Delta Voltage (V)")
        self.ax_sub1.grid(True, linestyle='--', alpha=0.6)

        self.line_sub2_350, = self.ax_sub2.plot([], [], color=self.CLR_ACCENT_RED, label='LS350')
        self.line_sub2_340a, = self.ax_sub2.plot([], [], color=self.CLR_LS340_A, label='LS340 A')
        self.line_sub2_340b, = self.ax_sub2.plot([], [], color=self.CLR_LS340_B, label='LS340 B')
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Temp (K)")
        self.ax_sub2.grid(True, linestyle='--', alpha=0.6)
        self.ax_sub2.legend(loc='best', fontsize=7)
        self.figure.tight_layout(pad=2.0)

        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        self.canvas.get_tk_widget().pack(fill='both', expand=True, padx=4, pady=4)

        cframe = ttk.LabelFrame(panel, text='Console')
        cframe.grid(row=3, column=0, sticky='nsew', pady=(5, 0))
        cframe.grid_columnconfigure(0, weight=1)
        self.console = scrolledtext.ScrolledText(
            cframe, state='disabled', bg=self.CLR_CONSOLE_BG, fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE, wrap='word', borderwidth=0, height=6,
        )
        self.console.grid(row=0, column=0, sticky='nsew', padx=4, pady=4)
        self.log("Delta R-T CCR Heating ready. Scan VISA, select save folder, then Start.")

    @staticmethod
    def _set_state(widget, enabled, readonly_when_on=False):
        try:
            widget.config(state=('readonly' if readonly_when_on else 'normal') if enabled else 'disabled')
        except Exception:
            pass

    def _swap_ls340_labels(self):
        a, b = self.ls340_label_a.get(), self.ls340_label_b.get()
        self.ls340_label_a.delete(0, 'end')
        self.ls340_label_a.insert(0, b)
        self.ls340_label_b.delete(0, 'end')
        self.ls340_label_b.insert(0, a)

    def _refresh_states(self):
        if not self._ui_ready:
            return
        idle = not self.is_running
        self._set_state(self.keithley_cb, idle, readonly_when_on=True)
        self._set_state(self.ls350_cb, idle, readonly_when_on=True)
        self._set_state(self.ls340_cb, idle and self.use_ls340_var.get(), readonly_when_on=True)
        self._set_state(self.use_ls340_cb, idle)
        self._set_state(self.input_cb, idle, readonly_when_on=True)
        self._set_state(self.scan_btn, idle)
        for e in self.entries.values():
            self._set_state(e, idle)
        self._set_state(self.preset_cb, idle, readonly_when_on=True)
        self._set_state(self.zone_add_btn, idle)
        self._set_state(self.zone_del_btn, idle)
        self._set_state(self.zone_apply_btn, self.is_running)
        self._set_state(self.start_button, idle)
        self._set_state(self.stop_button, self.is_running)

    def _update_y_scale(self):
        if not hasattr(self, 'ax_main'):
            return
        self.ax_main.set_yscale('log' if self.log_scale_var.get() else 'linear')
        self._plot_dirty = True
        if hasattr(self, 'canvas'):
            self.canvas.draw_idle()

    def _browse_save_dir(self):
        path = filedialog.askdirectory()
        if path:
            self.save_dir = path
            self.log(f"Save directory: {path}")

    def start_visa_scan(self):
        self.scan_btn.config(state='disabled')
        self.log("Scanning VISA instruments...")
        threading.Thread(target=self._visa_scan_worker, daemon=True).start()
        self.root.after(100, self._process_visa_queue)

    def _visa_scan_worker(self):
        if not pyvisa:
            self.visa_queue.put(RuntimeError("PyVISA is not installed."))
            return
        try:
            rm = pyvisa.ResourceManager()
            self.visa_queue.put(list(rm.list_resources()))
        except Exception as e:
            self.visa_queue.put(e)

    def _process_visa_queue(self):
        try:
            res = self.visa_queue.get_nowait()
            if isinstance(res, Exception):
                self.log(f"VISA scan error: {res}")
            elif res:
                self.log(f"Found: {res}")
                for cb in (self.keithley_cb, self.ls350_cb, self.ls340_cb):
                    cb['values'] = res
                for r in res:
                    if _is_gpib_address(r, "::13::"):
                        self.keithley_cb.set(r)
                    if _is_gpib_address(r, "::12::"):
                        self.ls350_cb.set(r)
                    if _is_gpib_address(r, "::19::"):
                        self.ls340_cb.set(r)
            else:
                self.log("No VISA instruments found.")
            self.scan_btn.config(state='normal')
        except queue.Empty:
            self.root.after(100, self._process_visa_queue)

    # ------------------------------------------------------- start / stop

    def start_measurement(self):
        try:
            sample = self.entries["Sample Name"].get().strip() or "CCR_Sample"
            current = float(self.entries["Apply Current (A)"].get())
            compliance = float(self.entries["Compliance (V)"].get())
            target_t = float(self.entries["Target Temp (K)"].get())
            rate = float(self.entries["Ramp Rate (K/min)"].get())
            cutoff = float(self.entries["Safety Cutoff (K)"].get())
            delay = max(0.2, float(self.entries["Read Delay (s)"].get()))
            k_visa = self.keithley_cb.get()
            ls350_visa = self.ls350_cb.get()
            ls340_visa = self.ls340_cb.get() if self.use_ls340_var.get() else ""

            if not k_visa or not ls350_visa:
                raise ValueError("Select both Keithley 6221 and Lake Shore 350 VISA addresses.")
            if ls340_visa and ls340_visa in (k_visa, ls350_visa):
                raise ValueError("VISA addresses must be distinct.")
            if current == 0:
                raise ValueError("Apply Current must be non-zero.")
            if target_t >= cutoff:
                raise ValueError("Target Temp must be below Safety Cutoff.")

            zones = self._collect_zones()
            out_dir = self.save_dir or os.path.join(os.getcwd(), "data")
            os.makedirs(out_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_sample = "".join(c if c.isalnum() or c in "-_" else "_" for c in sample)
            filepath = os.path.join(out_dir, f"{safe_sample}_{stamp}_Delta_RT_CCR_Heat.csv")

            cfg = {
                'sample': sample, 'current': current, 'compliance': compliance,
                'target_t': target_t, 'rate': rate, 'cutoff': cutoff, 'delay': delay,
                'input': self.input_var.get(), 'k_visa': k_visa,
                'ls350_visa': ls350_visa, 'ls340_visa': ls340_visa,
                'label_a': self.ls340_label_a.get().strip() or DEFAULT_LS340_LABEL_A,
                'label_b': self.ls340_label_b.get().strip() or DEFAULT_LS340_LABEL_B,
                'ls340_off_start': self.ls340_off_start_var.get(),
                'rate_cap': self.rate_cap_var.get(),
                'zones': zones, 'filepath': filepath,
                'preset_name': self.preset_var.get(),
            }

            for lst in self.data_storage.values():
                lst.clear()
            self.stop_event.clear()
            self.worker_done.clear()
            while not self.cmd_queue.empty():
                self.cmd_queue.get_nowait()
            while not self.data_queue.empty():
                self.data_queue.get_nowait()

            self.is_running = True
            self.lbl_status.config(text=f"RUNNING DELTA R-T -> {target_t:g} K", bg=self.CLR_OK_GREEN)
            self._refresh_states()

            self.worker_thread = threading.Thread(
                target=self._run_worker, args=(cfg,), daemon=True
            )
            self.worker_thread.start()
            self.root.after(100, self._process_data_queue)
            self.root.after(250, self._refresh_plot)
        except Exception as e:
            self.log(f"ERROR starting Delta R-T Heating: {e}")
            messagebox.showerror("Start Error", str(e))

    def stop_measurement(self):
        if self.is_running:
            self.log("Stopping Delta R-T CCR Heating (requesting worker shutdown)...")
            self.stop_event.set()
            self.cmd_queue.put(("stop", None))

    # ------------------------------------------------------- I/O worker thread

    def _run_worker(self, cfg):
        """Owns all three VISA sessions (K6221, LS350, LS340) for the entire run."""
        ls350 = LS350Control()
        ls340 = LS340Reader(resource_manager=ls350.rm)
        keithley = None
        fh = None
        log340 = LS340LogFile()
        try:
            if ls350.rm is None:
                raise ConnectionError("PyVISA is not available.")
            idn350 = ls350.connect(cfg['ls350_visa'], timeout_ms=5000)
            ls350.clear_status()
            self.data_queue.put(("log", f"LS350 connected: {idn350}"))

            if cfg['ls340_visa']:
                err340 = ls340.try_connect(cfg['ls340_visa'], timeout_ms=2000)
                if err340:
                    self.data_queue.put(("log", (
                        f"WARN: LS340 not answering ({err340}). The measurement goes on; "
                        "the LS340 log flags the missing readings and it is retried every 30 s.")))
                else:
                    try:
                        ls340.clear_status()
                        self.data_queue.put(("log", f"LS340 connected (A/B log): {ls340.idn}"))
                        if cfg['ls340_off_start']:
                            rng340 = ls340.get_heater_range()
                            if rng340 != 0:
                                ls340.ensure_heater_off()
                                self.data_queue.put(("log", f"LS340 heater was R{rng340}; forced OFF (RANGE 0)."))
                    except Exception as e:
                        self.data_queue.put(("log", f"WARN: LS340 heater check failed ({e}); continuing."))

            keithley = ls350.rm.open_resource(cfg['k_visa'])
            keithley.timeout = max(25000, int(cfg['delay'] * 3000))
            k_idn = keithley.query("*IDN?").strip()
            self.data_queue.put(("log", f"K6221 connected: {k_idn}"))
            setup_keithley_delta(
                keithley, cfg['current'], cfg['compliance'],
                log_fn=lambda m: self.data_queue.put(("log", m)),
            )
            self.data_queue.put(("log", "K6221/2182A Delta Mode armed."))

            # Read LS350 heater config for accurate watt & bumpless scaling
            htr_cfg = ls350.get_heater_setup(1)
            try:
                disp2 = ls350.get_heater_setup(2)['display'] == 2
            except Exception:
                disp2 = False
            disp1 = htr_cfg['display'] == 2
            out1_full_w = out1_full_power(
                htr_cfg['resistance'], htr_cfg['max_current'], htr_cfg['user_current']
            )
            out2_full_w = out2_full_power(self.out2_resistance)

            inp = cfg['input']
            try:
                if (ls350.get_input_type(inp)['sensor'] == 2
                        and cfg['target_t'] < PT100_MIN_USEFUL_K):
                    self.data_queue.put(("log", (
                        f"WARN: Input {inp} is a platinum RTD (PT-100). Below about "
                        f"{PT100_MIN_USEFUL_K:g} K it barely changes resistance, so "
                        "zones below that cannot be controlled on this sensor.")))
            except Exception:
                pass
            t0 = ls350.get_temperature(inp)
            rate = cfg['rate']
            if cfg['rate_cap']:
                caps, def_cap = parse_rate_table(RATE_TABLE_CCR_SLOW)
                cap = rate_cap_for(min(t0, cfg['target_t']), caps, def_cap)
                if rate > cap:
                    self.data_queue.put(("log", f"Rate capped from {rate:g} to {cap:g} K/min."))
                    rate = cap

            zones = list(cfg['zones'])
            run_outputs = tuple(sorted({n for z in zones for n in HEATER_OUTPUTS[z[1]]}))
            for n in run_outputs:
                ls350.prepare_output(n, inp)

            hstate = HandoverState()
            init_idx = select_zone(zones, t0)
            init_z = zones[init_idx]
            active_outs = HEATER_OUTPUTS[init_z[1]]
            for n in (1, 2):
                if n not in active_outs:
                    ls350.set_heater_range(n, 0)
                    ls350.set_mout(n, 0.0)
                    ls350.pin_idle(n, t0, stop_ramp_first=True)
            for n in active_outs:
                zcfg = init_z[2] if n == 1 else init_z[3]
                mval = 0.0 if zcfg[3] == MOUT_AUTO else float(zcfg[3])
                ls350.start_ramp_single(n, cfg['target_t'], rate, t0)
                ls350.send_output_settings(n, zcfg[0], zcfg[1], zcfg[2], mval, zcfg[4])
                hstate.active_range[n] = int(zcfg[4])
                hstate.active_mout[n] = mval
            hstate.active_zone = init_idx
            hstate.active_output = active_outs[0] if len(active_outs) == 1 else None

            fh = open(cfg['filepath'], 'w', newline='', encoding='utf-8')
            writer = csv.writer(fh)
            writer.writerow([ascii_label(
                f"# Sample: {cfg['sample']} | I={cfg['current']:.4e} A | Vcomp={cfg['compliance']} V | "
                f"Preset: {cfg['preset_name']} (untested starting point)"
            )])
            writer.writerow([ascii_label(
                f"# LS350: {idn350} | K6221: {k_idn} | LS340 sensors A/B: "
                + (f"see {os.path.basename(LS340LogFile.path_for(cfg['filepath']))}"
                   if ls340.is_requested else "not used")
            )])
            writer.writerow([
                "Timestamp", "Elapsed_s", "T_Sample_LS350_K", "dT_Read_K", "Setpoint_K",
                "Voltage_V", "Resistance_Ohm", "Current_A",
                "Heater1_pct", "Range1", "Heater2_pct", "Range2", "Zone", "Event",
            ])
            fh.flush()
            self.data_queue.put(("log", f"CSV opened: {cfg['filepath']}"))
            if ls340.is_requested:
                try:
                    path340 = log340.open(cfg['filepath'], ls340.idn,
                                          cfg['label_a'], cfg['label_b'])
                    self.data_queue.put(("log", f"LS340 A/B logging to: {path340}"))
                except Exception as e:
                    self.data_queue.put(("log", f"WARN: could not open the LS340 log file: {e}"))

            t_start = time.time()
            k_misses = 0

            while not self.stop_event.is_set():
                # Drain any pending GUI commands between delta reads
                while not self.cmd_queue.empty():
                    ctype, payload = self.cmd_queue.get_nowait()
                    if ctype == "stop":
                        self.stop_event.set()
                        break
                    if ctype == "apply_zones":
                        zones = list(payload)
                        hstate.active_zone = None
                        self.data_queue.put(("log", "Worker applied updated zone table."))
                if self.stop_event.is_set():
                    break

                # Bracket Delta reading with LS350 T_before & T_after
                t_before = ls350.get_temperature(inp)
                try:
                    voltage = read_keithley_delta_voltage(keithley)
                    res = voltage / cfg['current']
                    k_misses = 0
                except Exception as ke:
                    k_misses += 1
                    voltage, res = math.nan, math.nan
                    self.data_queue.put(("log", f"WARN K6221 miss {k_misses}/3: {ke}"))
                    if k_misses >= 3:
                        raise RuntimeError(f"Keithley 6221 failed 3 consecutive reads: {ke}")

                t_after = ls350.get_temperature(inp)
                t_mean = 0.5 * (t_before + t_after)
                dt_read = t_after - t_before

                active_out = hstate.active_output or 1
                sp = ls350.get_setpoint(active_out)
                htr = {1: ls350.get_heater_output(1), 2: ls350.get_heater_output(2)}
                rng = {1: ls350.get_heater_range(1), 2: ls350.get_heater_range(2)}
                ta, tb, sa, sb = ls340.read_ab()

                # Pin idle output between delta transactions
                if hstate.active_output in (1, 2):
                    idle_out = 2 if hstate.active_output == 1 else 1
                    if idle_out in run_outputs:
                        try:
                            ls350.pin_idle(idle_out, t_after, stop_ramp_first=False)
                        except Exception:
                            pass

                # Zone / handover evaluation between delta transactions
                event_tag = ""
                if hstate.post_switch_remaining > 0:
                    event_tag = "post_switch"
                    hstate.post_switch_remaining -= 1

                action = handover_decision(
                    hstate, zones, t_after, sp, htr,
                    out1_full_w=out1_full_w, out2_full_w=out2_full_w,
                    display_is_power=(disp1, disp2),
                )
                if action is not None:
                    kind = action["action"]
                    if kind == "handover":
                        f_out, t_out = action["from_output"], action["to_output"]
                        ls350.handover(
                            from_output=f_out, to_output=t_out, control_input=inp,
                            pid=action["pid"], mout_to=action["mout"], range_to=action["range"],
                            target_k=cfg['target_t'], rate_k_min=rate,
                            current_temp=t_after, carry_sp=sp, ramping=True,
                        )
                        hstate.active_zone = action["zone_idx"]
                        hstate.active_output = t_out
                        hstate.active_range[f_out] = 0
                        hstate.active_range[t_out] = action["range"]
                        hstate.active_mout[f_out] = 0.0
                        hstate.active_mout[t_out] = action["mout"]
                        hstate.post_switch_remaining = 2
                        event_tag = f"handover_O{f_out}_to_O{t_out}"
                        self.data_queue.put(("log", f"HANDOVER {event_tag} @ {t_after:.3f} K ({action['reason']})"))
                    elif kind == "upshift":
                        r_old, r_new = action["from_range"], action["to_range"]
                        p_old, i_old, d_old = ls350.get_pid(1)
                        p_new = round(bumpless_p(p_old, r_old, r_new, display_is_power=disp1), 2)
                        m_new = rescale_mout(
                            hstate.active_mout.get(1, 0.0),
                            range_power(r_old, out1_full_w),
                            range_power(r_new, out1_full_w),
                            display_is_power=disp1,
                        )
                        ls350.send_output_settings(1, p_new, i_old, d_old, m_new, r_new)
                        hstate.active_range[1] = r_new
                        hstate.active_mout[1] = m_new
                        hstate.post_switch_remaining = 2
                        event_tag = f"upshift_R{r_old}_to_R{r_new}"
                        self.data_queue.put(("log", f"AUTO-UPSHIFT {event_tag} @ {t_after:.3f} K"))
                    elif kind == "zone":
                        idx = action["zone_idx"]
                        z = zones[idx]
                        a_outs = HEATER_OUTPUTS[z[1]]
                        for n in (1, 2):
                            if n not in a_outs:
                                ls350.set_heater_range(n, 0)
                                ls350.set_mout(n, 0.0)
                                hstate.active_range[n] = 0
                                hstate.active_mout[n] = 0.0
                        for n in a_outs:
                            zcfg = z[2] if n == 1 else z[3]
                            r_old = rng.get(n, hstate.active_range.get(n, zcfg[4]))
                            r_new = int(zcfg[4])
                            if zcfg[3] == MOUT_AUTO:
                                fw = out1_full_w if n == 1 else out2_full_w
                                m_new = rescale_mout(
                                    hstate.active_mout.get(n, 0.0),
                                    range_power(r_old, fw),
                                    range_power(r_new, fw),
                                    display_is_power=(disp1 if n == 1 else disp2),
                                )
                            else:
                                m_new = float(zcfg[3])
                            ls350.send_output_settings(n, zcfg[0], zcfg[1], zcfg[2], m_new, r_new)
                            hstate.active_range[n] = r_new
                            hstate.active_mout[n] = m_new
                        hstate.active_zone = idx
                        hstate.active_output = a_outs[0] if len(a_outs) == 1 else None
                        hstate.post_switch_remaining = 2
                        event_tag = f"zone_{idx + 1}"
                        self.data_queue.put(("log", f"ZONE {idx + 1} @ {t_after:.3f} K"))

                elapsed = time.time() - t_start
                z_num = "" if hstate.active_zone is None else str(hstate.active_zone + 1)
                stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                warn = log340.write(stamp, elapsed, ta, tb, sa, sb)
                if warn:
                    self.data_queue.put(("log", f"WARN: {warn}"))
                writer.writerow([
                    stamp,
                    f"{elapsed:.2f}", f"{t_mean:.4f}", f"{dt_read:.4f}", f"{sp:.4f}",
                    f"{voltage:.6e}" if math.isfinite(voltage) else "NaN",
                    f"{res:.6e}" if math.isfinite(res) else "NaN",
                    f"{cfg['current']:.4e}",
                    f"{htr[1]:.2f}", rng[1], f"{htr[2]:.2f}", rng[2], z_num,
                    ascii_label(event_tag),
                ])
                fh.flush()
                os.fsync(fh.fileno())

                self.data_queue.put(("point", {
                    'time': elapsed, 'temp': t_mean, 'sp': sp,
                    'ta': ta, 'tb': tb, 'sa': sa, 'sb': sb,
                    'voltage': voltage, 'res': res, 'htr': htr, 'rng': rng,
                }))

                if t_after >= cfg['cutoff']:
                    self.data_queue.put(("log", f"SAFETY CUTOFF REACHED at {t_after:.3f} K!"))
                    break
                if t_after >= cfg['target_t']:
                    self.data_queue.put(("log", f"Target {cfg['target_t']:g} K reached. Run complete."))
                    break

                # Interruptible delay
                deadline = time.monotonic() + cfg['delay']
                while time.monotonic() < deadline and not self.stop_event.is_set():
                    time.sleep(0.05)

        except Exception as exc:
            self.data_queue.put(("error", str(exc)))
        finally:
            probs = safe_shutdown(
                ls350=ls350, ls340=ls340, keithley=keithley,
                turn_off_ls350=True, turn_off_ls340=False, close_sessions=True,
            )
            if probs:
                self.data_queue.put(("log", f"SHUTDOWN WARNINGS: {'; '.join(probs)}"))
            else:
                self.data_queue.put(("log", "Shutdown clean: LS350 heaters OFF, K6221 cleared, sessions closed."))
            log340.close()
            if fh is not None:
                try:
                    fh.flush()
                    fh.close()
                except Exception:
                    pass
            self.worker_done.set()
            self.data_queue.put(("done", None))

    # ------------------------------------------------------- GUI queue & plot

    def _process_data_queue(self):
        done = False
        try:
            while not self.data_queue.empty():
                kind, payload = self.data_queue.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "error":
                    self.log(f"RUNTIME ERROR: {payload}")
                    self._beep()
                elif kind == "point":
                    self._handle_point(payload)
                elif kind == "done":
                    done = True
        except queue.Empty:
            pass

        if done:
            self.is_running = False
            self._refresh_plot()
            self.lbl_status.config(text="RUN FINISHED (HEATERS OFF)", bg=self.CLR_FRAME_BG)
            self._refresh_states()
            if self._closing_pending:
                self.root.destroy()
            return

        if self.is_running or not self.worker_done.is_set():
            self.root.after(100, self._process_data_queue)

    def _handle_point(self, d):
        self.data_storage['time'].append(d['time'])
        self.data_storage['temperature'].append(d['temp'])
        self.data_storage['setpoint'].append(d['sp'])
        self.data_storage['ls340_a'].append(d['ta'])
        self.data_storage['ls340_b'].append(d['tb'])
        self.data_storage['voltage'].append(d['voltage'])
        self.data_storage['resistance'].append(d['res'])
        self.data_storage['heater1'].append(d['htr'][1])
        self.data_storage['heater2'].append(d['htr'][2])

        self.lbl_current_temp.config(text=f"{d['temp']:.3f} K")
        self.present["Resistance"].config(text=f"{d['res']:.3e} Ohm" if math.isfinite(d['res']) else "NaN")
        self.present["Voltage"].config(text=f"{d['voltage']:.3e} V" if math.isfinite(d['voltage']) else "NaN")
        self.present["LS340 A"].config(text=f"{d['ta']:.2f} K" if math.isfinite(d['ta']) else d['sa'])
        self.present["LS340 B"].config(text=f"{d['tb']:.2f} K" if math.isfinite(d['tb']) else d['sb'])
        self.present["Out 1"].config(text=f"{d['htr'][1]:.1f}% R{d['rng'][1]}")
        self.present["Out 2"].config(text=f"{d['htr'][2]:.1f}% R{d['rng'][2]}")
        self._plot_dirty = True

    def _refresh_plot(self):
        if self._plot_dirty:
            self._plot_dirty = False
            t = self.data_storage['time']
            temps = self.data_storage['temperature']
            res = self.data_storage['resistance']
            volts = self.data_storage['voltage']
            self.line_main.set_data(temps, res)
            self.line_sub1.set_data(temps, volts)
            self.line_sub2_350.set_data(t, temps)
            self.line_sub2_340a.set_data(t, self.data_storage['ls340_a'])
            self.line_sub2_340b.set_data(t, self.data_storage['ls340_b'])
            self._autoscale(self.ax_main, temps, res, log_y=self.log_scale_var.get())
            self._autoscale(self.ax_sub1, temps, volts)
            self.ax_sub2.relim()
            self.ax_sub2.autoscale_view()
            self.canvas.draw_idle()
        if self.is_running:
            self.root.after(250, self._refresh_plot)

    @staticmethod
    def _autoscale(ax, x, y, log_y=False, margin=0.05):
        xs = [v for v in x if v is not None and math.isfinite(v)]
        ys = [v for v in y if v is not None and math.isfinite(v) and (not log_y or v > 0)]
        if not xs or not ys:
            return
        xmin, xmax = min(xs), max(xs)
        ymin, ymax = min(ys), max(ys)
        xpad = (xmax - xmin) * margin or 0.5
        ax.set_xlim(xmin - xpad, xmax + xpad)
        if log_y:
            ax.set_ylim(ymin / (1 + margin), ymax * (1 + margin))
        else:
            ypad = (ymax - ymin) * margin or abs(ymax) * margin or 1e-12
            ax.set_ylim(ymin - ypad, ymax + ypad)

    def log(self, message):
        ts = datetime.now().strftime("%H:%M:%S")
        self.console.config(state='normal')
        self.console.insert('end', f"[{ts}] {message}\n")
        self.console.see('end')
        self.console.config(state='disabled')

    def _beep(self):
        try:
            self.root.bell()
        except Exception:
            pass

    def _on_closing(self):
        if self.is_running or not self.worker_done.is_set():
            if not messagebox.askyesno("Exit", "Measurement is running. Turn heaters OFF and exit?"):
                return
            self._closing_pending = True
            self._close_deadline = time.monotonic() + 10.0
            self.stop_measurement()
            self.root.after(100, self._poll_close_ready)
        else:
            self.root.destroy()

    def _poll_close_ready(self):
        if self.worker_done.is_set() or time.monotonic() >= self._close_deadline:
            self.root.destroy()
        else:
            self.root.after(100, self._poll_close_ready)


def main():
    root = tk.Tk()
    DeltaCCRTControlGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
