"""
Module: Memristor_Endurance_K2400_GUI.py
Purpose: SET, soaked read, RESET, soaked read, repeated for N cycles on a
         Keithley 2400 (protocol "Memristor measurement modules for PICA"
         v1.1, Section 5).

v1.5 (15 Oct 2026) - PROT / RANG order by direction (fixes +824)
  * set_compliance() sends :SENS:CURR:PROT before :SENS:CURR:RANG when the
    compliance range goes up, and keeps the old RANG-first order (protocol
    A6) when it stays or goes down. The 2400 refuses a measure range above
    the present compliance range (manual p. 18-62, note 3; +824 "Cannot
    exceed compliance range", p. B-7), so the old order drew +824 at
    configure (after *RST the compliance is 105 uA) and on every leg whose
    I cc is above the previous leg's; that RANG command was ignored and
    AUTO ON followed, so the data were not affected. RANG first is still
    needed going down: compliance below 0.1 % of the present range is
    refused (p. 18-68). Same three commands and values; compliance, auto
    range, timing and columns unchanged. Seen in the 14 Oct 2026 runs.
  * The mouse wheel no longer changes a dropdown (Never-exceed V ...)
    under the pointer (common block, all three modules).
v1.4 (12 Oct 2026) - review fixes
  * Summary columns read_cc_LRS and read_cc_HRS: 1 when the soaked read
    after SET / RESET hit I cc (the flag was computed and dropped before).
    A clamped read is logged as a WARNING line and drawn as a hollow
    marker on the R plot.
  * Reconnect after a power cycle (output found off) turns the output on
    at 0 V and ramps to the remembered voltage in Step V steps instead of
    switching it straight on at the old voltage (common block).
  * Closing the window during a run no longer gives the ramp-down 20 s and
    then destroys the window (killing the daemon worker mid-ramp): the
    window stays, greyed, until the worker has reached 0 V and output OFF
    (common block).
  * The analysis Sweep tab treats an endurance raw cycle leg by leg (SET
    and RESET both number their segments 1 and 2; they were merged).
v1.3 (12 Oct 2026) - round 2 (K's ruling of 12 Oct)
  * Data files hold data only: header, column row, data rows to the end of
    the file. RETRY, RECONNECT and END lines go to
    <sample>_<ts>_endurance_log.txt (ISO time and t_s= on every line,
    fsynced per line); the [protocol] block names it as log_file=.
  * Max time (h) removed (entry, max_time_s header key, max_time reason).
    Stop rules: N cycles (max_cycles), Stop button, Stop during a retry
    wait, OVP trip, exception.
  * Stop interrupts the soak; the cycle in progress gets no summary row,
    and its legs are in the raw file only if that cycle is on the raw list.
  * Raw cycles: comma-separated cycle numbers only (default
    1,2,3,4,5,6,7,8,9,10, same cycles as the old 1-10); a range like 1-10
    is refused. The header carries the typed list without spaces.
v1.2 (12 Oct 2026) - UI round 1 (K's ruling of 12 Oct, applied as in Retention)
  * V read: the 1 V cap is gone. Start is refused only above the
    never-exceed value or 210 V; above 1 V, or at half of the smaller
    write voltage or more, a yellow warning is shown and Start stays enabled.
  * Pulse mode greys the sweep-leg fields it ignores (V set max, V reset
    max, Dwell, n confirm); they come back with their values in sweep mode.
  * Long hints wrap under their label. Sequence, timing, columns and
    header keys are unchanged.
v1.1 (11 Oct 2026) - PICA GUI conventions
  * Information frame with the institute logo; plotter and GPIB-scanner
    buttons in the header; Browse... button for the output folder.
  * Electrode, area, thickness, HI-face and Notes entries removed; the
    [sample] header carries the sample name only (put such details in it).
  * Start / Stop / Open analysis moved into the left panel (a short screen
    could push the old bottom bar out of view).
  * File names follow the PICA convention <sample>_<YYYYMMDD_HHMMSS>_<kind>
    .csv; a rerun in the same second gets _1, _2 ... (never overwrites).
  * '# RETRY' / '# RECONNECT' lines keep ' | ' between fields like every
    other header line; one RECONNECT line per recovered gap.
  * Open analysis preloads the _summary file again (filter matched the old
    _summary_<ts> name only).
v1.0 (11 Oct 2026) - first version
  * Sweep mode (staircase legs with compliance handling as in the sweep
    module) and pulse mode (2400 ZERO output-off state + Auto-Off, one
    :READ? per pulse, protocol 5.6). Pulse mode is locked until the
    'LO terminal is earthed' box is ticked and the scope-measured pulse
    width is typed in (manual p. 13-10 shock warning shown verbatim).
  * Separate I cc for SET and RESET; pulse delay and pulse NPLC apply to
    the pulse :READ? only; NPLC returns to 1 for the soaked read.
  * Summary file (one row per cycle) and raw file (I-V legs of the cycles
    in the typed raw list, e.g. '1,2,5,10,20,50,100').
  * Stop rules: N cycles (max_cycles), Stop button (interrupts the soak;
    the cycle in progress gets no summary row), Stop during a retry wait,
    OVP trip, exception.
  * Bus errors: the leg or soaked read is repeated from 0 V on the 1, 2, 5,
    10, 30, 60 s schedule; the cycle is marked retried=1.
  * Measurement only: failure criteria live in the analysis GUI.
"""

import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, filedialog, messagebox, scrolledtext, Canvas
import threading
import queue
import csv
import os
import sys
import math
import time
import traceback
from datetime import datetime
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


# --- winsound for run-end alerts (stdlib, Windows only; optional) ---
try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

# --- Pillow for the institute logo (optional; a placeholder is drawn without it) ---
try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# --- PyVISA for the instrument (raw SCPI, no pymeasure: protocol Section 8) ---
try:
    import pyvisa
except ImportError:
    pyvisa = None

from multiprocessing import Process
import runpy


# ===============================================================================
# COMMON BLOCK  (protocol Section 2; copied verbatim into the three memristor
# measurement modules so that each file stays self-contained, as PICA requires)
# ===============================================================================

PROTOCOL_VERSION = "1.1"

# GPIB scanner address book (pica/utils/GPIB_Instrument_Scanner_GUI.py):
# Keithley 2400 at address 24 on GPIB1, scans of 29 Aug and 21 Oct 2026.
# Its old address 4 is no longer offered.
DEFAULT_GPIB_ADDRESS = "GPIB1::24::INSTR"


def _is_gpib_address(resource, hint):
    """True if resource is on the GPIB primary address named in hint, such
    as "::19::" or "::23::INSTR", on any board. Secondary-address copies
    (board::primary::secondary::INSTR), which a Lakeshore answers on, are
    not a match."""
    want = [part for part in hint.split("::") if part.isdigit()][:1]
    parts = resource.split("::")
    return (len(parts) == 3 and parts[0].upper().startswith("GPIB")
            and parts[1:2] == want)

# Command pacing and settling (protocol 2.2, 2.3; all go into the header).
PACING_S = 0.05            # after every configuration write
RST_SLEEP_S = 1.0          # after *RST / *CLS
SETTLE_S = 2.0             # output on at 0 V before the settle readings
N_SETTLE_READINGS = 3      # open-circuit offset record, phase "settle"
RAMP_STEP_S = 0.02         # per step of the shutdown ramp
LOG_INTERVAL_S = 1.0       # recovery / soak logging interval
RECOVERY_BETWEEN_LEGS_S = 1.0   # endurance: 0 V between a leg and its read
CMD_OVERHEAD_S = 0.010     # per :READ? (spec sheet 7 to 10 ms); time estimate only
TRIP_QUERY_OVERHEAD_S = 0.010   # the :SENS:CURR:PROT:TRIP? round trip
AUTORANGE_EXTRA_PER_10_POINTS = 1.0   # one extra dwell per 10 points (estimate only)
NPLC_DEFAULT = 1.0         # fixed, not on the window (protocol 2.5)
PLC_S = 0.020              # one power-line cycle at 50 Hz
PLOT_MIN_INTERVAL_S = 0.2  # redraw at most 5 times per second
VISA_TIMEOUT_MIN_S = 10.0

# Bus-error retry (protocol 2.8): 1, 2, 5, 10, 30, 60 s then every 60 s forever.
RETRY_SCHEDULE_S = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0)

# Keithley 2400 facts (manual 2400S-900-01 Rev. K).
K2400_OVERFLOW = 9.9e37             # p. 7-6: 9.91E+37 returned for overflow
STAT_COMPLIANCE = 1 << 3            # p. 18-50: bit 3 real compliance (decimal 8)
STAT_OVP = 1 << 4                   # bit 4 over-voltage protection (decimal 16)
STAT_RANGE_COMPLIANCE = 1 << 16     # bit 16 range compliance (decimal 65536)
PROTECTION_CHOICES = ("20", "40", "60", "80", "100", "120", "160", "210")  # p. 3-12; 210 = no clamp
TERMINAL_REAR = "Rear"
TERMINAL_FRONT = "Front"
TERMINAL_OPTIONS = (TERMINAL_REAR, TERMINAL_FRONT)
SENSE_2WIRE = "2-Wire"
SENSE_4WIRE = "4-Wire"
SENSE_OPTIONS = (SENSE_2WIRE, SENSE_4WIRE)
PROTECTION_NONE_VALUE = 210.0       # p. 18-79: 161 to 210 or DEFault means NONE (shown as "210")
PROTECTION_WARN_FRACTION = 0.95     # p. 3-12: "absolute values with 5% tolerance"
SOURCE_RANGES_V = (2.0, 20.0, 200.0)    # lowest range at or above the largest |V|
SOURCE_RANGE_HEADROOM = 1.05        # each source range spans 105 % of nominal
V_SOURCE_MAX_V = 210.0
I_CC_MIN_A = 1e-9                   # p. 6-2: compliance 1 nA to 1.05 A
I_CC_MAX_A = 1.05
K2400_MAX_POWER_W = 22.05           # 21 V * 1.05 A = 210 V * 0.105 A = 22.05 W
K2400_HIGH_I_MAX_VOLTAGE_V = 21.0   # above 21 V, I_cc <= 105 mA; also 2401 / 2400-LV cap
K2400_HIGH_V_MAX_CURRENT_A = 0.105  # 105 mA max on 200 V range
COMPLIANCE_READBACK_TOLERANCE = 0.05    # protocol 2.2 step 4 (A6) said 1 %; widened to 5 % for read-back rounding
COMPLIANCE_AFTER_RST_A = 1.05e-4       # p. 18-12, Table 18-6: :SENS:CURR:PROT after *RST
CONSOLE_MAX_LINES = 3000                # the console keeps only the newest lines (every point is logged)
MEASURE_RANGES_A = (1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1.0)

# Shock warning for the ZERO + Auto-Off pulse trick, manual p. 13-10, verbatim.
LO_EARTH_WARNING = (
    "Hazardous voltages (30V rms) can appear on the selected INPUT/OUTPUT LO "
    "terminal when generating quick, pulsed waveforms using the ZERO, AUTO-OFF "
    "output state. To eliminate this shock hazard, connect the LO terminal to "
    "earth ground.")

# Muted plot colours (no pure red, no yellow).
SEGMENT_COLOURS = ("#4C72B0", "#55A868", "#8172B2", "#937860")
COLOUR_LRS = "#4C72B0"
COLOUR_HRS = "#C44E52"
COLOUR_CONTROL = "#8C8C8C"
COLOUR_VSET = "#4C72B0"
COLOUR_VMEAS = "#DD8452"


class BusError(Exception):
    """Any failure while talking to the instrument (PyVISA error, garbage
    reply, timeout). The worker retries these forever (protocol 2.8)."""


class OvpTrip(Exception):
    """Status bit 4 was set: the instrument clamped below the programmed
    voltage. The whole run stops with reason=ovp_trip (protocol 3.4 item 6)."""


class StopRequested(Exception):
    """Raised inside the worker when Stop is pressed during a retry gap."""


class ConfigMismatch(Exception):
    """The instrument did not accept a configuration value (A5, A6)."""


def ascii_text(text):
    """Header-, console- and file-safe text: arrows, micro, ohm and minus
    signs replaced; everything else outside ASCII becomes '?'. The lab PCs
    run cp1252 and a single non-ASCII character can break file creation."""
    s = str(text)
    for src, dst in (("\u2192", "->"), ("\u00b5", "u"), ("\u03bc", "u"),
                     ("\u03a9", "Ohm"), ("\u2126", "Ohm"), ("\u2212", "-"),
                     ("\u00b1", "+/-"), ("\u00b0", "deg"), ("\u2014", "-"),
                     ("\u2013", "-")):
        s = s.replace(src, dst)
    return s.encode("ascii", "replace").decode("ascii")


def header_line(text):
    """One header line: ASCII, single line; ' | ' between fields is kept."""
    s = ascii_text("" if text is None else text)
    return " ".join(s.replace("\r", " ").replace("\n", " ").split())


def header_value(text):
    """One header value: ASCII, one line, no '|' (the pair separator)."""
    return header_line(text).replace("|", "/")


def fmt_num(value, digits=8):
    """Numbers for the data file. None or NaN is written as an EMPTY field,
    never as 0 (hard rule: never fabricate a value)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return header_value(value)
    if math.isnan(v) or math.isinf(v):
        return ""
    return f"{v:.{digits}e}"


def fmt_cell(value):
    """Any cell: numbers through fmt_num, strings cleaned, None empty."""
    if value is None:
        return ""
    if isinstance(value, str):
        return header_value(value)
    return fmt_num(value)


def source_range_for(vmax_abs):
    """Lowest V-source range (2, 20, 200 V) whose 105 % span holds vmax."""
    v = abs(float(vmax_abs))
    for rng in SOURCE_RANGES_V:
        if v <= rng * SOURCE_RANGE_HEADROOM:
            return rng
    raise ValueError(f"{v:g} V is above the 2400's 210 V source limit.")


def measure_range_for(i_cc):
    """Lowest fixed current measurement range that holds I cc (A6 sequence)."""
    i = abs(float(i_cc))
    for rng in MEASURE_RANGES_A:
        if i <= rng * 1.05:
            return rng
    return MEASURE_RANGES_A[-1]


def parse_protection(choice):
    """'20' ... '210' -> float volts. '210' is the instrument's "no clamp"
    setting (manual p. 18-79); the legacy word 'NONE' is accepted as 210."""
    s = str(choice).strip().upper()
    if s == "NONE":
        return PROTECTION_NONE_VALUE
    try:
        v = float(s)
    except ValueError:
        raise ValueError(f"Never-exceed voltage '{choice}' is not one of "
                         f"{', '.join(PROTECTION_CHOICES)}.")
    if f"{int(v)}" not in PROTECTION_CHOICES:
        raise ValueError(f"Never-exceed voltage must be one of "
                         f"{', '.join(PROTECTION_CHOICES)} (manual p. 3-12).")
    return v


def protection_command_value(protection_v):
    """Value for :SOUR:VOLT:PROT; NONE is sent as 210 (manual p. 18-79)."""
    return PROTECTION_NONE_VALUE if protection_v is None else float(protection_v)


def check_vmax_against_protection(vmax_abs, protection_v, label="V max"):
    """Returns (ok, message). ok False -> refuse Start. ok True with a
    message -> yellow warning (above 95 % of the protection value). label
    names the voltage in the message (V max, V read ...)."""
    v = abs(float(vmax_abs))
    if v > V_SOURCE_MAX_V:
        return False, f"{label} {v:g} V is above the instrument's 210 V limit."
    if protection_v is None:
        return True, ""
    if v > protection_v:
        return False, (f"{label} {v:g} V is above the never-exceed value "
                       f"{protection_v:g} V. Lower {label} or raise the "
                       f"never-exceed value.")
    if v > PROTECTION_WARN_FRACTION * protection_v:
        return True, (f"{label} {v:g} V is within 5 % of the {protection_v:g} V "
                      f"protection; the instrument may clamp from "
                      f"{PROTECTION_WARN_FRACTION * protection_v:g} V.")
    return True, ""


def validate_i_cc(i_cc_a, label="I cc"):
    i = float(i_cc_a)
    if not (math.isfinite(i) and I_CC_MIN_A <= i <= I_CC_MAX_A):
        raise ValueError(f"{label} must be between 1 nA and 1.05 A "
                         f"(manual p. 6-2); got {i:g} A.")
    return i


def is_low_voltage_k2400(idn):
    """True when *IDN? model field identifies a 21 V-max model (2401 or 2400-LV)."""
    parts = str(idn or "").split(",")
    model = (parts[1] if len(parts) > 1 else parts[0]).upper().replace(" ", "")
    return "2401" in model or "2400-LV" in model or "2400LV" in model


def validate_k2400_envelope(voltage_v, i_cc_a, idn="", label="V max"):
    """Enforce the Keithley 2400 22 W power limit, >21 V / >105 mA block,
    and 21 V cap on 2401 / 2400-LV models. Raises ValueError on violation."""
    v = abs(float(voltage_v))
    i = abs(float(i_cc_a))
    if not (math.isfinite(v) and math.isfinite(i)):
        raise ValueError(f"{label} and I cc must be finite numbers.")
    v_cap = K2400_HIGH_I_MAX_VOLTAGE_V if is_low_voltage_k2400(idn) else V_SOURCE_MAX_V
    if v > v_cap:
        if is_low_voltage_k2400(idn):
            raise ValueError(
                f"{label} {v:g} V exceeds the 21 V maximum of a Keithley 2401 / 2400-LV.")
        raise ValueError(f"{label} {v:g} V is above the instrument's 210 V limit.")
    if v > K2400_HIGH_I_MAX_VOLTAGE_V and i > K2400_HIGH_V_MAX_CURRENT_A:
        raise ValueError(
            f"{label} {v:g} V with I cc {i:g} A exceeds the K2400 envelope: "
            f"above {K2400_HIGH_I_MAX_VOLTAGE_V:g} V, compliance cannot exceed "
            f"{K2400_HIGH_V_MAX_CURRENT_A * 1e3:g} mA (22 W limit).")
    if v * i > K2400_MAX_POWER_W:
        raise ValueError(
            f"{label} {v:g} V at I cc {i:g} A ({v * i:.2f} W) exceeds the "
            f"Keithley 2400 22 W power limit ({K2400_MAX_POWER_W:g} W max).")


def validate_k2400_run_envelope(voltages, compliances, idn=""):
    """Enforce the shared fixed source-range rule across the whole run:
    because one :SOUR:VOLT:RANG covers every leg, a 200 V source range
    (any |V| > 21 V) forbids ANY compliance in the run above 105 mA."""
    max_v = max((abs(float(v)) for v in voltages), default=0.0)
    max_i = max((abs(float(i)) for i in compliances), default=0.0)
    if not (math.isfinite(max_v) and math.isfinite(max_i)):
        raise ValueError("Voltage and compliance values must be finite numbers.")
    if source_range_for(max_v) >= 200.0 and max_i > K2400_HIGH_V_MAX_CURRENT_A:
        raise ValueError(
            f"Shared 200 V source range (max |V| = {max_v:g} V) forbids any "
            f"compliance above {K2400_HIGH_V_MAX_CURRENT_A * 1e3:g} mA across the run "
            f"(found I cc = {max_i:g} A; K2400 22 W / range limit).")
    if is_low_voltage_k2400(idn) and max_v > K2400_HIGH_I_MAX_VOLTAGE_V:
        raise ValueError(
            f"Max planned voltage {max_v:g} V exceeds the 21 V maximum of a "
            f"Keithley 2401 / 2400-LV.")


def half_leg(vmax, step):
    """0, step, 2 step ... up to and INCLUDING vmax, exactly. The sign of
    vmax sets the direction, step is a magnitude. When vmax is not a
    multiple of step the final partial step lands on vmax itself."""
    step = abs(float(step))
    target = float(vmax)
    if step <= 0:
        raise ValueError("Step must be greater than zero.")
    if target == 0:
        raise ValueError("V max must not be zero.")
    sign = 1.0 if target > 0 else -1.0
    magnitude = abs(target)
    n_full = int(math.floor(magnitude / step + 1e-9))
    points = [sign * k * step for k in range(n_full + 1)]
    if abs(points[-1]) < magnitude * (1 - 1e-9):
        points.append(target)
    else:
        points[-1] = target
    return points


def return_leg(top_v, step):
    """From top_v back to 0 in steps of |step|, EXCLUDING top_v and
    INCLUDING 0 (the turn voltage is measured once, on the outgoing leg)."""
    step = abs(float(step))
    top = float(top_v)
    if step <= 0:
        raise ValueError("Step must be greater than zero.")
    if top == 0:
        return [0.0]
    sign = 1.0 if top > 0 else -1.0
    magnitude = abs(top)
    points = []
    k = 1
    while magnitude - k * step > 1e-9 * max(1.0, magnitude):
        points.append(sign * (magnitude - k * step))
        k += 1
    points.append(0.0)
    return points


def point_time_s(dwell_s, nplc=NPLC_DEFAULT):
    """Time for one sourced point: dwell + integration + command overhead
    (+ the TRIP? round trip). Estimate only."""
    return float(dwell_s) + nplc * PLC_S + CMD_OVERHEAD_S + TRIP_QUERY_OVERHEAD_S


def sweep_time_estimate_s(n_points, dwell_s, nplc=NPLC_DEFAULT):
    """n points plus one extra dwell per 10 points for autorange repeats."""
    n = int(n_points)
    return n * point_time_s(dwell_s, nplc) + (n // 10) * float(dwell_s) * AUTORANGE_EXTRA_PER_10_POINTS


def format_duration(seconds):
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "--"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min {s:02d} s"
    return f"{s} s"


def decode_status(stat):
    """(compliance_flag, ovp_flag) from the 2400 status word. compliance
    = bit 3 or bit 16 (K's ruling B1)."""
    try:
        bits = int(float(stat))
    except (TypeError, ValueError):
        return 0, 0
    compliance = 1 if (bits & STAT_COMPLIANCE) or (bits & STAT_RANGE_COMPLIANCE) else 0
    ovp = 1 if bits & STAT_OVP else 0
    return compliance, ovp


def parse_read_reply(reply):
    """':READ?' with :FORM:ELEM VOLT,CURR,TIME,STAT -> (v, i, t_instr, stat).
    An overflow element (>= 9.9e37) becomes NaN. Raises BusError on a
    reply that is not four numbers."""
    try:
        parts = [float(p) for p in str(reply).strip().split(",")]
    except ValueError:
        raise BusError(f"unparseable :READ? reply {reply!r}")
    if len(parts) < 4:
        raise BusError(f":READ? returned {len(parts)} elements, expected 4: {reply!r}")
    v, i, t_instr, stat = parts[:4]
    if abs(v) >= K2400_OVERFLOW:
        v = float("nan")
    if abs(i) >= K2400_OVERFLOW:
        i = float("nan")
    return v, i, t_instr, int(stat)


POINT_LOG_KEYS = (("cycle", "C"), ("loop", "L"), ("leg", "leg"), ("segment", "S"), ("phase", "ph"),
                  ("t_s", "t"), ("t_since_write_s", "tsw"), ("V_set_V", "Vset"), ("V_meas_V", "Vmeas"),
                  ("I_A", "I"), ("R_ohm", "R"), ("n_avg", "n"), ("compliance_flag", "cc"), ("event", "ev"))


def point_line(tag, row):
    """Compact one-line console text for a measured point (row dict of any
    module). Empty and None fields are skipped; floats get 4 significant digits."""
    parts = [str(tag)]
    for key, short in POINT_LOG_KEYS:
        if key == "loop" and "cycle" in row:
            continue        # endurance raw rows carry loop = cycle
        if key not in row:
            continue
        val = row[key]
        if val is None or val == "":
            continue
        if isinstance(val, float):
            val = "nan" if math.isnan(val) else f"{val:.4g}"
        parts.append(f"{short}={val}")
    return " ".join(parts)


EVENT_CODES = {"": 0, "trip_first": 1, "trip_unconfirmed": 2, "trip_confirmed": 3,
               "trip_confirmed;turnaround": 4, "ovp": 5}
EVENT_CODE_LEGEND = "0=none 1=trip_first 2=trip_unconfirmed 3=trip_confirmed 4=trip_confirmed+turnaround 5=ovp 9=other"


def event_code(event):
    """Integer for the event_code column: data rows stay all-numeric (no free
    text, no ';') so Origin and the like import them without surprises."""
    return EVENT_CODES.get(event or "", 9)


def resistance_ohm(v_meas, i_a):
    """V / I, or None when I is exactly zero or either value is missing."""
    if v_meas is None or i_a is None:
        return None
    if isinstance(v_meas, float) and math.isnan(v_meas):
        return None
    if isinstance(i_a, float) and math.isnan(i_a):
        return None
    if i_a == 0:
        return None
    return float(v_meas) / float(i_a)


def timestamp_for_name(now=None):
    return (now or datetime.now()).strftime("%Y%m%d_%H%M%S")


def run_file_path(folder, stem, kind, ts):
    """<folder>/<sample>_<YYYYMMDD_HHMMSS>_<kind>.csv, the PICA naming
    (sample, time stamp, measurement kind), so every run gets its own file."""
    return unique_path(os.path.join(folder, f"{stem}_{ts}_{kind}.csv"))


def run_log_path(folder, stem, kind, ts):
    """<folder>/<sample>_<YYYYMMDD_HHMMSS>_<kind>.txt for the run's event log
    (kind ends in _log); same stem, time stamp and unique_path() rule as the
    data files of the run."""
    return unique_path(os.path.join(folder, f"{stem}_{ts}_{kind}.txt"))


def unique_path(path):
    """Never overwrite: if the name is taken (a rerun within the same second)
    append _1, _2, ... before the extension."""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(f"{base}_{n}{ext}"):
        n += 1
    return f"{base}_{n}{ext}"


def iso_now(now=None):
    return (now or datetime.now()).astimezone().isoformat(timespec="seconds")


def safe_stem(text):
    """File-name-safe sample name."""
    s = ascii_text(text).strip()
    keep = []
    for ch in s:
        keep.append(ch if (ch.isalnum() or ch in "-_.") else "_")
    out = "".join(keep).strip("_")
    return out or "sample"


def wait_with_stop(seconds, stop_event, slice_s=0.05, sleep=time.sleep):
    """Sleep in short slices; returns True if stop was requested."""
    end = time.perf_counter() + max(0.0, float(seconds))
    while True:
        if stop_event is not None and stop_event.is_set():
            return True
        remaining = end - time.perf_counter()
        if remaining <= 0:
            return False
        sleep(min(slice_s, remaining))


class TripTracker:
    """Compliance handling on an outgoing segment (protocol 3.4, B3).

    observe(flag) is called with the compliance flag of every point of the
    segment, in order. It returns (event, turnaround):
      event       '' | 'trip_first' | 'trip_unconfirmed' | 'trip_confirmed'
                  | 'trip_confirmed;turnaround'
      turnaround  True exactly once: the segment must turn around AFTER the
                  point just observed.
    After a confirmed trip or a false alarm the tracker is quiet; a false
    alarm re-arms it so a later trip can be confirmed.
    """

    def __init__(self, n_confirm):
        self.n_confirm = max(0, int(n_confirm))
        self.pending = None      # number of confirmation points still to see
        self.confirmed = False
        self.trip_index = None   # index of the first flagged point
        self.n_seen = 0

    def observe(self, flag):
        idx = self.n_seen
        self.n_seen += 1
        flag = 1 if flag else 0
        if self.confirmed:
            return "", False
        if self.pending is None:
            if flag:
                self.trip_index = idx
                if self.n_confirm == 0:
                    self.confirmed = True
                    return "trip_confirmed;turnaround", True
                self.pending = self.n_confirm
                return "trip_first", False
            return "", False
        # inside the confirmation window
        if not flag:
            self.pending = None
            self.trip_index = None
            return "trip_unconfirmed", False
        self.pending -= 1
        if self.pending == 0:
            self.confirmed = True
            return "trip_confirmed;turnaround", True
        return "", False

    def close_segment(self):
        """The segment ended (reached V max) while still confirming. Returns
        the event to append to the LAST point: 'trip_confirmed' when every
        confirmation point so far was flagged, else ''."""
        if self.pending is not None and self.pending < self.n_confirm:
            self.confirmed = True
            return "trip_confirmed"
        return ""


class Reading:
    """One :READ? result plus the trip query (protocol 2.4)."""
    __slots__ = ("v", "i", "t_instr", "stat", "compliance_flag", "ovp_flag",
                 "trip_query")

    def __init__(self, v, i, t_instr, stat, trip_query=None):
        self.v = v
        self.i = i
        self.t_instr = t_instr
        self.stat = stat
        self.compliance_flag, self.ovp_flag = decode_status(stat)
        self.trip_query = trip_query

    @property
    def r_ohm(self):
        return resistance_ohm(self.v, self.i)


# --- K2400 OLD REPLY BLOCK (same in every K2400 program) ---
def drop_k2400_reply(dev):
    """Device clear: throw away a reply that still waits in the 2400.

    The lab 2400 (firmware C20) keeps an unread reply and gives it as the
    answer to the next question, and closing the link does not remove it
    (28 Dec 2026). A device clear does. With the output ON it left the output,
    the current and the compliance as they were (3 of 3). The short timeout
    keeps a dead link from holding up the program. Never raises. True if the
    clear went through: if not, an old reply may still wait."""
    session, old, cleared = None, None, False
    try:
        session = dev.adapter.connection if hasattr(dev, "adapter") else dev
        old = getattr(session, "timeout", None)
        if old is not None:
            session.timeout = 1000
        session.clear()
        cleared = True
        time.sleep(0.2)
    except Exception:
        pass
    if old is not None:
        try:
            session.timeout = old
        except Exception:
            pass
    return cleared


def is_old_k2400_reply(reply):
    """True if this answer to *IDN? is an older reply: a reading, '1' or
    '0,"No error"'. An *IDN? text never starts with a number."""
    return str(reply or "").strip().lstrip("+-")[:1].isdigit()
# --- END OF K2400 OLD REPLY BLOCK ---


def is_k2400_idn(idn):
    """True for a Keithley 24xx *IDN? reply: both the maker and the model must
    match, so another Keithley (2182, 6221) is refused."""
    up = str(idn or "").upper().replace(" ", "")
    return "KEITHLEY" in up and "MODEL24" in up


class K2400Link:
    """Raw SCPI over PyVISA (protocol Section 8: no pymeasure; :READ? is
    the only read command). Every failure is re-raised as BusError so the
    worker can apply the retry rule. The last configuration is remembered
    so reconnect() can re-assert it (protocol 2.8)."""

    def __init__(self, address, timeout_s=VISA_TIMEOUT_MIN_S, sleep=time.sleep):
        self.address = address
        self.timeout_s = float(timeout_s)
        self.sleep = sleep
        self.rm = None
        self.inst = None
        self.idn = ""
        self.config = None          # dict given to configure()
        self.i_cc = None
        self.i_cc_readback = None
        self.compliance_now = COMPLIANCE_AFTER_RST_A   # last compliance sent; picks the PROT/RANG order
        self.source_delay_s = None
        self.nplc = None
        self.smode = "NORM"
        self.clear_auto = False
        self.last_source_v = 0.0
        self.ramp_step_v = 0.1      # set by the worker from shutdown_step_v(); used by reconnect()

    # -- transport ------------------------------------------------------
    def open(self):
        if pyvisa is None:
            raise BusError("PyVISA is not installed.")
        try:
            if self.rm is None:
                self.rm = pyvisa.ResourceManager()
            self.inst = self.rm.open_resource(self.address)
            self.inst.timeout = int(self.timeout_s * 1000)
        except Exception as exc:
            self.inst = None
            raise BusError(f"open {self.address}: {exc}")

    def close(self):
        try:
            if self.inst is not None:
                self.inst.close()
        except Exception:
            pass
        self.inst = None

    def write(self, cmd, pace=True):
        if self.inst is None:
            raise BusError("not connected")
        try:
            self.inst.write(cmd)
        except Exception as exc:
            raise BusError(f"write {cmd!r}: {exc}")
        if pace:
            self.sleep(PACING_S)

    def query(self, cmd):
        if self.inst is None:
            raise BusError("not connected")
        try:
            return str(self.inst.query(cmd)).strip()
        except Exception as exc:
            raise BusError(f"query {cmd!r}: {exc}")

    def identify(self):
        """*IDN?, asked again if an old reply came first. A 2400 is then
        cleared, so that nothing old answers the next question."""
        for _ in range(3):             # no device clear yet: it could be
            idn = self.query("*IDN?")  # another instrument
            if not is_old_k2400_reply(idn):
                break
        if is_k2400_idn(idn):
            drop_k2400_reply(self.inst)
        return idn

    # -- startup (protocol 2.2) -------------------------------------------
    def reset_and_identify(self):
        # Identify first: a wrong instrument must not get the *RST.
        idn = self.identify()
        if not is_k2400_idn(idn):
            if "," in idn and not is_old_k2400_reply(idn):
                self.close()         # another instrument: shutdown() must not write to it
            raise BusError(f"unexpected *IDN? reply {idn!r}")
        self.idn = idn               # only a 2400: the shutdown warnings ask for it
        self.write("*RST", pace=False)
        self.compliance_now = COMPLIANCE_AFTER_RST_A
        self.write("*CLS", pace=False)
        self.sleep(RST_SLEEP_S)
        return self.idn

    def configure(self, source_range_v, protection_v, i_cc, dwell_s,
                  nplc=NPLC_DEFAULT, terminals=TERMINAL_REAR, sense=SENSE_2WIRE):
        """Steps 2 to 5 of the startup sequence. Remembered for reconnect."""
        term_key = str(terminals).strip().lower()
        if term_key == "rear":
            term_cmd = "REAR"
            term_norm = TERMINAL_REAR
        elif term_key == "front":
            term_cmd = "FRON"
            term_norm = TERMINAL_FRONT
        else:
            raise ValueError(f"Unknown terminal selection '{terminals}'. Use 'Rear' or 'Front'.")

        if sense in (2, "2", SENSE_2WIRE) or str(sense).strip().lower() == "2-wire":
            rsen_cmd = "OFF"
            sense_norm = SENSE_2WIRE
        elif sense in (4, "4", SENSE_4WIRE) or str(sense).strip().lower() == "4-wire":
            rsen_cmd = "ON"
            sense_norm = SENSE_4WIRE
        else:
            raise ValueError(f"Unknown sensing mode '{sense}'. Use '2-Wire' or '4-Wire'.")

        self.config = dict(source_range_v=float(source_range_v),
                           protection_v=protection_v, i_cc=float(i_cc),
                           dwell_s=float(dwell_s), nplc=float(nplc),
                           terminals=term_norm, sense=sense_norm)
        # step 2
        self.write(f":ROUT:TERM {term_cmd}")
        self.write(f":SYST:RSEN {rsen_cmd}")
        self.write(":SOUR:FUNC VOLT")
        self.write(":SOUR:VOLT:MODE FIXED")
        self.write(":SENS:FUNC:CONC ON")
        self.write(':SENS:FUNC "VOLT","CURR"')
        self.write(":FORM:ELEM VOLT,CURR,TIME,STAT")
        # step 3
        self.write(f":SOUR:VOLT:RANG {float(source_range_v):g}")
        self.write(f":SOUR:VOLT:PROT {protection_command_value(protection_v):g}")
        # step 4
        self.set_compliance(i_cc)
        self.set_nplc(nplc)
        self.set_source_delay(dwell_s)
        # step 5
        self.set_output_off_mode("NORM")
        self.set_clear_auto(False)

    def set_compliance(self, i_cc):
        """A6 sequence: PROT and the fixed range that holds I cc, in the order
        below, then AUTO ON, then read back PROT? and refuse a mismatch above
        5 %.

        The order of PROT and RANG depends on the direction (15 Oct 2026),
        because the 2400 has two rules and each order breaks one of them:
          * no measure range above the present compliance range (manual
            p. 18-62, note 3), else +824 "Cannot exceed compliance range"
            (p. B-7) and the RANG command is ignored;
          * no compliance below 0.1 % of the present measure range (p. 18-68,
            protocol answer A6), else the PROT command is refused and the
            read-back check stops the run.
        So: compliance range going UP -> PROT first, then RANG (the old
        RANG-first order drew +824 at every start with I cc above 105 uA,
        since *RST leaves 105 uA, and on every increase; harmless, as AUTO
        ON followed, but noisy).
        Same range or going DOWN -> RANG first, then PROT (the A6 order,
        which keeps an I cc below 100 nA possible after *RST).
        Same three commands and values as before; only the order of the
        first two can differ."""
        i_cc = float(i_cc)
        rang_cmd = f":SENS:CURR:RANG {measure_range_for(i_cc):g}"
        prot_cmd = f":SENS:CURR:PROT {i_cc:g}"
        if measure_range_for(i_cc) > measure_range_for(self.compliance_now):
            self.write(prot_cmd)
            self.compliance_now = i_cc
            self.write(rang_cmd)
        else:
            self.write(rang_cmd)
            self.write(prot_cmd)
            self.compliance_now = i_cc
        self.write(":SENS:CURR:RANG:AUTO ON")
        reply = self.query(":SENS:CURR:PROT?")
        try:
            got = float(reply)
        except ValueError:
            raise BusError(f"unparseable :SENS:CURR:PROT? reply {reply!r}")
        if abs(got - i_cc) > COMPLIANCE_READBACK_TOLERANCE * abs(i_cc):
            raise ConfigMismatch(
                f"compliance read-back {got:g} A differs from the requested "
                f"{i_cc:g} A by more than {COMPLIANCE_READBACK_TOLERANCE:.0%}")
        self.i_cc = i_cc
        self.i_cc_readback = got
        self.sleep(PACING_S)

    def set_source_delay(self, seconds):
        self.write(f":SOUR:DEL {float(seconds):g}")
        self.source_delay_s = float(seconds)

    def set_nplc(self, nplc):
        self.write(f":SENS:CURR:NPLC {float(nplc):g}")
        self.nplc = float(nplc)

    def set_output_off_mode(self, mode):
        self.write(f":OUTP:SMOD {mode}")
        self.smode = mode

    def set_clear_auto(self, enabled):
        self.write(f":SOUR:CLE:AUTO {'ON' if enabled else 'OFF'}")
        self.clear_auto = bool(enabled)

    def source(self, volts):
        self.write(f":SOUR:VOLT {float(volts):.6g}", pace=False)
        self.last_source_v = float(volts)

    def output(self, on):
        self.write(f":OUTP {'ON' if on else 'OFF'}")

    def output_is_on(self):
        reply = self.query(":OUTP?")
        return reply.strip().startswith("1")

    def read_point(self, query_trip=True):
        """One :READ? (and the TRIP? query unless query_trip is False, which
        pulse mode uses because the output is already off)."""
        v, i, t_instr, stat = parse_read_reply(self.query(":READ?"))
        trip = None
        if query_trip:
            reply = self.query(":SENS:CURR:PROT:TRIP?")
            trip = 1 if reply.startswith("1") else 0
        return Reading(v, i, t_instr, stat, trip)

    def ramp_to_zero(self, step_v):
        """Shutdown ramp (protocol 2.3 step 1): from the present source value
        to 0 V in steps no larger than step_v, RAMP_STEP_S per step."""
        start = float(self.last_source_v)
        step = abs(float(step_v)) if step_v else 0.1
        if start != 0.0:
            for v in return_leg(start, step):
                self.source(v)
                self.sleep(RAMP_STEP_S)
        self.source(0.0)

    def ramp_to(self, target_v, step_v):
        """From the present source value to target_v in steps no larger
        than step_v, RAMP_STEP_S per step (the reverse of ramp_to_zero)."""
        start = float(self.last_source_v)
        target = float(target_v)
        step = abs(float(step_v)) if step_v else 0.1
        span = target - start
        if span != 0.0:
            n = max(1, int(math.ceil(abs(span) / step - 1e-9)))
            for k in range(1, n):
                self.source(start + span * k / n)
                self.sleep(RAMP_STEP_S)
        self.source(target)

    def reconnect(self):
        """Protocol 2.8: *IDN? must answer, then steps 2 to 5 are re-asserted
        and the output is turned on again. A 2400 that was power-cycled
        during the gap comes back with the output off: it is turned on at
        0 V and ramped to the remembered source value in ramp_step_v steps
        (never switched straight on at the old voltage)."""
        self.close()
        self.open()
        idn = self.identify()
        if not is_k2400_idn(idn):
            raise BusError(f"unexpected *IDN? reply after reconnect {idn!r}")
        self.idn = idn
        if self.config:
            cfg = dict(self.config)
            i_cc = self.i_cc if self.i_cc is not None else cfg["i_cc"]
            delay = self.source_delay_s if self.source_delay_s is not None else cfg["dwell_s"]
            nplc = self.nplc if self.nplc is not None else cfg["nplc"]
            smode, clear_auto = self.smode, self.clear_auto
            self.compliance_now = i_cc      # re-assert in the A6 order (RANG first), as before 15 Oct 2026
            self.configure(cfg["source_range_v"], cfg["protection_v"], i_cc,
                           delay, nplc,
                           terminals=cfg.get("terminals", TERMINAL_REAR),
                           sense=cfg.get("sense", SENSE_2WIRE))
            if smode != "NORM":
                self.set_output_off_mode(smode)
            if clear_auto:
                self.set_clear_auto(True)
        if not self.output_is_on() and not self.clear_auto:
            target = self.last_source_v
            self.source(0.0)
            self.output(True)
            self.ramp_to(target, self.ramp_step_v)


class RunFile:
    """One data file: '#' header blocks, a column row, then one data row per
    point flushed and fsynced immediately, and nothing after the last row,
    so the file imports cleanly. Events (RETRY, RECONNECT, END ...) go to
    the run's RunLog, named by log_file in the [protocol] block. Comma
    separated."""

    def __init__(self, path, module_name, blocks, columns, version="1.0"):
        self.path = path
        self.columns = list(columns)
        self.points = 0
        self.closed = False
        self._fh = open(path, "w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._fh, delimiter=",", lineterminator="\n")
        self._fh.write(f"# PICA memristor {module_name} v{version} | protocol v{PROTOCOL_VERSION}\n")
        for name, pairs in blocks:
            body = " | ".join(f"{k}={header_value(v)}" for k, v in pairs)
            self._fh.write(f"# [{name}] {body}\n")
        self._fh.write("# columns: " + ",".join(self.columns) + "\n")
        self._writer.writerow(self.columns)
        self._flush()

    def _flush(self):
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        except Exception:
            pass

    def write_row(self, values):
        if self.closed:
            return
        self._writer.writerow([fmt_cell(v) for v in values])
        self.points += 1
        self._flush()

    def end_text(self, reason, extra=None):
        """The END line of this file, for the run log (not written here)."""
        line = (f"END reason={header_value(reason)} | points={self.points} | end_time={iso_now()} | "
                f"file={os.path.basename(self.path)}")
        if extra:
            line += " | " + " | ".join(f"{k}={header_value(v)}" for k, v in extra)
        return line

    def close(self):
        if not self.closed:
            try:
                self._flush()
                self._fh.close()
            finally:
                self.closed = True


class RunLog:
    """The run's event log <sample>_<ts>_<kind>_log.txt: one line per event
    (the data files, RETRY, RECONNECT, WRITE_END, END), each starting with
    the ISO time and t_s=, the run time. Flushed and fsynced on every line,
    as the data files are, so a crash leaves the RETRY lines on disk."""

    def __init__(self, path, clock):
        self.path = path
        self.clock = clock          # callable returning the run time in s
        self.closed = False
        self._fh = open(path, "w", newline="", encoding="utf-8")

    def write(self, text):
        if self.closed:
            return
        self._fh.write(f"{iso_now()} | t_s={self.clock():.3f} | {header_line(text)}\n")
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        except Exception:
            pass

    def close(self):
        if not self.closed:
            try:
                self._fh.close()
            finally:
                self.closed = True


class WorkerBase:
    """Owns the instrument from connect to shutdown on every exit path.
    Subclasses implement protocol() and shutdown_step_v(). Messages to the
    GUI go through a queue: ('status', dict), ('row', tag, dict),
    ('log', text), ('done', outcome, reason, shutdown_note)."""

    def __init__(self, params, link, stop_event, out_queue, sleep=time.sleep):
        self.p = params
        self.link = link
        self.stop_event = stop_event
        self.q = out_queue
        self.sleep = sleep
        self.t0 = None
        self.files = []          # RunFile objects of the run (END lines, closed on exit)
        self.run_log = None      # RunLog: RETRY, RECONNECT, WRITE_END and END lines
        self.reason = "completed"
        self.outcome = "finished"
        self.last_compliance_flag = 0
        self.state = "idle"
        self.retry_total = 0     # RETRY lines written so far (endurance marks retried=1)
        self.output_off_sent = False   # shutdown(): the 2400 took :OUTP OFF

    # -- plumbing ---------------------------------------------------------
    def post(self, kind, *payload):
        try:
            self.q.put((kind,) + payload)
        except Exception:
            pass

    def log(self, text):
        self.post("log", ascii_text(text))

    def status(self, **kw):
        if "state" in kw:
            self.state = kw["state"]
        self.post("status", kw)

    def t_s(self):
        return 0.0 if self.t0 is None else time.perf_counter() - self.t0

    def check_stop(self):
        return self.stop_event.is_set()

    def open_run_log(self, log_path, files):
        """Adopt the run's data files and open its event log; the first
        line names every data file of the run."""
        self.files = list(files)
        self.run_log = RunLog(log_path, self.t_s)
        self.status(file=log_path)
        self.log_event("FILES " + " | ".join(f"data_file={os.path.basename(f.path)}" for f in self.files))

    def log_event(self, text):
        """One event line in the run log (dropped before the log exists)."""
        if self.run_log is not None:
            self.run_log.write(text)

    # -- bus-error retry (protocol 2.8) ----------------------------------
    def with_retry(self, fn, what="command"):
        """Run fn(); on BusError retry after 1, 2, 5, 10, 30, 60 s and then
        every 60 s until it succeeds or Stop is pressed. Each attempt is a
        RETRY line in the run log; a recovered gap is exactly one RECONNECT
        line, written when fn() succeeds. Returns fn()'s result."""
        attempt = 0
        gap_start = None
        while True:
            try:
                result = fn()
                if attempt:
                    self.log_event(f"RECONNECT after {time.perf_counter() - gap_start:.1f} s | {what} succeeded on attempt {attempt + 1}")
                    self.status(state="running")
                return result
            except BusError as exc:
                attempt += 1
                self.retry_total += 1
                if gap_start is None:
                    gap_start = time.perf_counter()
                delay = RETRY_SCHEDULE_S[min(attempt - 1, len(RETRY_SCHEDULE_S) - 1)]
                self.log_event(f"RETRY n={attempt} | t_s={self.t_s():.3f} | what={what} | error={header_value(exc)}")
                self.log(f"Bus error ({what}): {exc}. Retry {attempt} in {delay:g} s.")
                self.status(state=f"reconnecting (attempt {attempt}, next try in {delay:g} s)")
                if wait_with_stop(delay, self.stop_event, sleep=self.sleep):
                    raise StopRequested()
                try:
                    self.link.reconnect()   # the RECONNECT line is written once fn() succeeds
                except BusError as exc2:
                    self.log_event(f"RETRY n={attempt} | t_s={self.t_s():.3f} | what=reconnect | error={header_value(exc2)}")
                    continue

    # -- startup (protocol 2.2) -------------------------------------------
    def startup(self, source_range_v, protection_v, i_cc, dwell_s, max_voltage_v=None):
        self.status(state="configuring")
        self.link.open()
        self.link.ramp_step_v = self.shutdown_step_v()
        idn = self.link.reset_and_identify()
        check_v = float(max_voltage_v) if max_voltage_v is not None else float(source_range_v)
        if is_low_voltage_k2400(idn) and check_v > K2400_HIGH_I_MAX_VOLTAGE_V:
            raise ConfigMismatch(
                f"planned voltage {check_v:g} V exceeds the 21 V maximum of "
                f"a Keithley 2401 / 2400-LV ({idn})")
        self.link.configure(
            source_range_v, protection_v, i_cc, dwell_s, NPLC_DEFAULT,
            terminals=self.p.get("terminals", TERMINAL_REAR),
            sense=self.p.get("sense", SENSE_2WIRE))
        self.log_compliance()
        self.link.source(0.0)
        self.link.output(True)
        return idn

    def log_compliance(self):
        """One console line per compliance change: requested vs read back."""
        got = self.link.i_cc_readback
        self.log(f"Compliance set: requested {self.link.i_cc:g} A, instrument reads back "
                 f"{'?' if got is None else f'{got:g}'} A.")

    def settle_readings(self, write_fn):
        """Step 7: 2 s at 0 V, then N readings written as phase 'settle'.
        A +9.91E+37 voltage element means volt sensing is not enabled (A5)."""
        self.status(state="settling")
        if wait_with_stop(SETTLE_S, self.stop_event, sleep=self.sleep):
            return
        for k in range(N_SETTLE_READINGS):
            rd = self.with_retry(lambda: self.link.read_point(True), "settle read")
            if k == 0 and (rd.v is None or (isinstance(rd.v, float) and math.isnan(rd.v))):
                raise ConfigMismatch("volt sense not enabled")
            write_fn(rd)

    # -- shutdown (protocol 2.3) -------------------------------------------
    def shutdown(self, ramp_step_v):
        """Ramp to 0 V, output off, close the link. Never raises. Returns a
        text describing anything that went wrong (empty when clean)."""
        problems = []
        self.output_off_sent = False
        self.status(state="ramping down")
        try:
            if self.link.clear_auto:
                self.link.set_clear_auto(False)
            if self.link.smode != "NORM":
                self.link.set_output_off_mode("NORM")
        except Exception as exc:
            problems.append(f"restore output mode: {exc}")
        try:
            self.link.ramp_to_zero(ramp_step_v)
        except Exception as exc:
            problems.append(f"ramp: {exc}")
        try:
            self.link.output(False)
            self.output_off_sent = True
        except Exception as exc:
            problems.append(f"output off: {exc}")
            # one more attempt with a short timeout (D4)
            try:
                if self.link.inst is not None:
                    self.link.inst.timeout = 2000
                self.link.write(":OUTP OFF", pace=False)
                self.output_off_sent = True
            except Exception as exc2:
                problems.append(f"output off retry: {exc2}")
        try:
            self.link.close()
        except Exception:
            pass
        return "; ".join(problems)

    # -- run skeleton -----------------------------------------------------
    def run(self):
        self.t0 = time.perf_counter()
        shutdown_note = ""
        try:
            self.protocol()
            if self.check_stop() and self.reason == "completed":
                self.reason = "stop_button"
                self.outcome = "stopped"
        except StopRequested:
            self.reason = "stop_button_during_retry"
            self.outcome = "stopped"
        except OvpTrip as exc:
            self.reason = "ovp_trip"
            self.outcome = "error"
            self.log(f"Over-voltage protection tripped: {exc}")
        except ConfigMismatch as exc:
            self.reason = f"exception: {exc}"
            self.outcome = "error"
            self.log(f"Configuration refused: {exc}")
        except Exception as exc:
            self.reason = f"exception: {type(exc).__name__}: {exc}"
            self.outcome = "error"
            self.log("ERROR: " + "".join(traceback.format_exception_only(type(exc), exc)).strip())
        finally:
            shutdown_note = self.shutdown(self.shutdown_step_v())
            extra = [("shutdown", shutdown_note)] if shutdown_note else None
            if shutdown_note and self.link.idn:   # 15 Oct 2026: was in the END line only (skipped if never connected)
                self.log(f"WARNING: shutdown problem ({shutdown_note}). CHECK THAT THE 2400 OUTPUT IS OFF.")
            # 28 Dec 2026: the last message said "Output is OFF" also when :OUTP OFF failed.
            shutdown_problem = shutdown_note if self.link.idn and not self.output_off_sent else ""
            for f in self.files:            # END lines first, then close the data files and the log
                try:
                    self.log_event(f.end_text(self.reason, extra))
                except Exception:
                    pass
            for f in self.files:
                try:
                    f.close()
                except Exception:
                    pass
            if self.run_log is not None:
                try:
                    self.run_log.close()
                except Exception:
                    pass
            state = "done" if self.outcome == "finished" else self.outcome
            if shutdown_problem:
                state = f"{state} - OUTPUT NOT CONFIRMED OFF"
            self.status(state=state)
            self.post("done", self.outcome, self.reason, shutdown_problem)

    def protocol(self):
        raise NotImplementedError

    def shutdown_step_v(self):
        return 0.1


def run_script_process(script_path, argv=None):
    """Target of the 'Open analysis' process: run a script in its own
    directory with the given argv."""
    try:
        os.chdir(os.path.dirname(script_path))
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")


def analysis_script_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "utils", "Memristor_Analysis_GUI.py"))


def gpib_scanner_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "utils", "GPIB_Instrument_Scanner_GUI.py"))


def plotter_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "utils", "PlotterUtil_GUI.py"))


class MemristorGuiBase:
    """PICA standard layout (as IV_K6517B_GUI.py / Delta_RT_*_GUI.py): logo,
    inputs, run buttons and console on the left, Live Graphs on the right. Subclasses provide the module inputs,
    the figure, parameter collection, the worker and the plot update.

    Nothing modal is opened during or after a run (PICA unattended rule):
    completion and errors go to the console, the title banner and a beep.
    Dialogs are used only for pre-run validation and the close question."""

    MODULE_TITLE = "Memristor"
    MODULE_KEY = "sweep"
    PROGRAM_VERSION = "1.1"
    # Palette, fonts and layout identical to the other PICA modules
    # (IV_K6517B_GUI.py / Delta_RT_*_GUI.py).
    CLR_BG_DARK, CLR_HEADER, CLR_FG_LIGHT = '#B8A392', '#E5DCD3', '#2C2825'
    CLR_ACCENT_GREEN, CLR_ACCENT_RED, CLR_ACCENT_GOLD = '#B68B6E', '#BA6B5E', '#BA6B5E'
    CLR_BTN_BG, CLR_BTN_HOVER = '#D6C8BC', '#C8B6A6'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_CONSOLE_BG = '#F4EFEA'
    CLR_GRAPH_BG = '#F4EFEA'
    CLR_BORDER = '#C8B8A8'
    CLR_WARN = '#C9A227'
    FONT_SIZE_BASE = 11
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SUB_LABEL = ('Segoe UI', FONT_SIZE_BASE - 2)
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_HINT = ('Segoe UI', FONT_SIZE_BASE - 2, 'italic')
    FONT_CONSOLE = ('Consolas', 10)
    FONT_STATUS = ('Consolas', FONT_SIZE_BASE - 1)
    LOGO_FILE = _pica_logo_path()
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    def __init__(self, root):
        self.root = root
        self.root.title(f"Keithley 2400 Memristor {self.MODULE_TITLE}")
        try:
            # Fit the screen (a 1366x768 lab laptop must still show everything).
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            self.root.geometry(f"{min(1550, sw - 20)}x{min(900, sh - 90)}+0+0")
            self.root.minsize(1100, 650)
            self.root.configure(bg=self.CLR_BG_DARK)
        except Exception:
            pass
        self.is_running = False
        self.stop_event = threading.Event()
        self.data_queue = queue.Queue()
        self.worker_thread = None
        self._pump_after_id = None
        self._close_after_id = None
        self._last_draw = 0.0
        self._draw_pending = False
        self.file_location_path = os.getcwd()
        self.current_files = []
        self.params = {}
        self.logo_image = None
        self.pre_init_logs = []
        self.run_t0 = None
        self.points_written = 0
        self.estimate_total_s = None
        self.progress_fraction = 0.0
        self.vars = {}
        self.widgets = {}       # input widgets by key, for greying ignored fields
        self.setup_styles()
        self.create_widgets()
        try:
            self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        except Exception:
            pass
        try:
            self.root.after(50, self._update_start_state)
            self.root.after(60, self.refresh_estimate)
        except Exception:
            pass

    # -- styles / skeleton ---------------------------------------------
    def setup_styles(self):
        """ttk styles and Matplotlib defaults, as in the other PICA modules."""
        style = ttk.Style(self.root)
        try:
            style.theme_use('clam')
        except Exception:
            pass
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_BG_DARK, foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('Hint.TLabel', background=self.CLR_BG_DARK, foreground='#5E544C', font=self.FONT_HINT)
        style.configure('TLabelframe', background=self.CLR_BG_DARK, bordercolor=self.CLR_BORDER)
        style.configure('TLabelframe.Label', background=self.CLR_BG_DARK, foreground=self.CLR_FG_LIGHT,
                        font=self.FONT_TITLE)
        style.configure('TButton', font=self.FONT_BASE, padding=(10, 8), foreground=self.CLR_FG_LIGHT,
                        background=self.CLR_BTN_BG, borderwidth=1, bordercolor='#C0B0A0',
                        focusthickness=0, focuscolor='none')
        style.map('TButton', background=[('active', self.CLR_BTN_HOVER), ('hover', self.CLR_BTN_HOVER)],
                  foreground=[('active', self.CLR_TEXT_DARK), ('hover', self.CLR_TEXT_DARK)])
        style.configure('Start.TButton', background=self.CLR_ACCENT_GREEN, foreground=self.CLR_TEXT_DARK,
                        borderwidth=0)
        style.map('Start.TButton', background=[('active', '#A57A5D'), ('hover', '#A57A5D')])
        style.configure('Stop.TButton', background=self.CLR_ACCENT_RED, foreground=self.CLR_FG_LIGHT,
                        borderwidth=0)
        style.map('Stop.TButton', background=[('active', '#A6584B'), ('hover', '#A6584B')])
        style.configure('TCheckbutton', background=self.CLR_BG_DARK, foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TRadiobutton', background=self.CLR_BG_DARK, foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TEntry', fieldbackground=self.CLR_GRAPH_BG, foreground=self.CLR_FG_LIGHT,
                        insertcolor=self.CLR_FG_LIGHT)
        style.configure('TCombobox', font=self.FONT_BASE, fieldbackground=self.CLR_GRAPH_BG,
                        background=self.CLR_BTN_BG, foreground=self.CLR_TEXT_DARK)
        # An active pick-list dropdown looks like an entry (parchment, dark text);
        # only a disabled one is grey with faded text, so greyed means ignored.
        style.map('TCombobox',
                  fieldbackground=[('disabled', '#DCDAD5'), ('readonly', self.CLR_GRAPH_BG)],
                  foreground=[('disabled', '#8C8C8C'), ('readonly', self.CLR_TEXT_DARK)],
                  selectbackground=[('readonly', self.CLR_GRAPH_BG)],
                  selectforeground=[('readonly', self.CLR_TEXT_DARK)])
        mpl.rcParams['font.family'] = 'Segoe UI'
        mpl.rcParams['font.size'] = self.FONT_SIZE_BASE
        mpl.rcParams['axes.titlesize'] = self.FONT_SIZE_BASE + 4
        mpl.rcParams['axes.labelsize'] = self.FONT_SIZE_BASE + 2

    def create_widgets(self):
        """Header on top; left panel (scrollable): Information, Experiment
        Parameters, module inputs, Instrument & Run, Console Output; right
        panel: Live Graphs. Same skeleton as IV_K6517B_GUI.py."""
        self.create_header()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        left_container = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_container.pack_propagate(False)
        self.main_pane.add(left_container, weight=0)

        canvas = Canvas(left_container, bg=self.CLR_BG_DARK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(left_container, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=e.width))
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.left_scrollable_frame = inner

        def _on_mousewheel(event):
            try:
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
            except Exception:
                pass
        canvas.bind_all("<MouseWheel>", _on_mousewheel)
        # The wheel scrolls the panel, never a dropdown: the ttk class binding
        # would change a combobox value under the pointer while scrolling
        # (it once moved Never-exceed V to 210 unnoticed). 15 Oct 2026.
        for cls in ("TCombobox", "TSpinbox"):
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.root.unbind_class(cls, seq)

        right_container = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_container, weight=1)

        # Console and graphs first so that logging and the status strip exist
        # while the input frames are being built; the console is packed last.
        console_pane = self.create_console_frame(inner)
        self.create_graph_frame(right_container)
        self.create_info_frame(inner)
        self.create_sample_frame(inner)
        self.create_module_inputs(inner)
        self.create_run_frame(inner)
        console_pane.pack(pady=5, padx=10, fill='x')
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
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
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')
        ttk.Button(header, text="\U0001F4C8", command=self.launch_plotter, width=3).pack(side='right', padx=10, pady=5)
        ttk.Button(header, text="\U0001F4DF", command=self.launch_gpib_scanner, width=3).pack(side='right', padx=(0, 5), pady=5)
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
            command=lambda: self.launch_visa_scanner(needed=('Keithley 2400',)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)
        Label(header, text=f"Keithley 2400: Memristor {self.MODULE_TITLE}", bg=self.CLR_HEADER,
              fg=self.CLR_ACCENT_GOLD, font=font_title_main).pack(side='left', padx=20, pady=10)
        Label(header, text=f"Version: {self.PROGRAM_VERSION} | protocol v{PROTOCOL_VERSION}", bg=self.CLR_HEADER,
              fg=self.CLR_FG_LIGHT, font=self.FONT_SUB_LABEL).pack(side='right', padx=20, pady=10)

    # -- helpers for input rows (PICA look: label chip above a full-width
    #    entry, two columns per frame; the `row` argument is kept for the
    #    subclasses but placement is automatic) -----------------------------
    def make_frame(self, parent, title):
        frame = LabelFrame(parent, text=title, relief='groove', bg=self.CLR_BG_DARK,
                           fg=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        frame.pack(pady=5, padx=10, fill='x')
        frame.grid_columnconfigure(0, weight=1, uniform='half')
        frame.grid_columnconfigure(1, weight=1, uniform='half')
        frame._slot = 0
        return frame

    def _cell(self, frame, wide=False):
        """Next free cell: (label_row, column, columnspan, padx)."""
        slot = getattr(frame, "_slot", 0)
        if wide and slot % 2:
            slot += 1
        row, col = (slot // 2) * 2, slot % 2
        frame._slot = slot + (2 if wide else 1)
        if wide:
            return row, 0, 2, (10, 10)
        return row, col, 1, ((10, 5) if col == 0 else (5, 10))

    def _chip(self, frame, text, hint, row, col, colspan, padx):
        """Label chip (tk default look, as in the other modules) with an
        optional italic hint to its right."""
        holder = tk.Frame(frame, bg=self.CLR_BG_DARK)
        holder.grid(row=row, column=col, columnspan=colspan, padx=padx, pady=(5, 0), sticky='w')
        chip = Label(holder, text=text, bg=self.CLR_BG_DARK, fg=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        chip.grid(row=0, column=0, sticky='w')
        if hint:
            # A hint too wide for its column wraps under the label (never cut).
            col_w = (self.LEFT_PANEL_WIDTH - 70) // (1 if colspan > 1 else 2)
            note = ttk.Label(holder, text=hint, style='Hint.TLabel')
            if chip.winfo_reqwidth() + 8 + note.winfo_reqwidth() <= col_w:
                note.grid(row=0, column=1, padx=(8, 0), sticky='w')
            else:
                note.configure(wraplength=col_w, justify='left')
                note.grid(row=1, column=0, columnspan=2, sticky='w')
        return holder

    def add_entry(self, parent, row, label, key, default, hint=None, width=14):
        r, c, span, padx = self._cell(parent, wide=width > 14)
        self._chip(parent, label + ":", hint, r, c, span, padx)
        var = tk.StringVar(master=self.root, value=str(default))
        entry = Entry(parent, textvariable=var, font=self.FONT_BASE, bg=self.CLR_GRAPH_BG,
                      fg=self.CLR_FG_LIGHT, insertbackground=self.CLR_FG_LIGHT,
                      relief='flat', highlightthickness=1, highlightbackground=self.CLR_BORDER)
        entry.grid(row=r + 1, column=c, columnspan=span, padx=padx, pady=(0, 5), sticky='ew')
        var.trace_add("write", lambda *a: self.refresh_estimate())
        self.vars[key] = var
        self.widgets[key] = entry
        return var

    def add_combo(self, parent, row, label, key, values, default, hint=None, width=20, command=None):
        r, c, span, padx = self._cell(parent)
        self._chip(parent, label + ":", hint, r, c, span, padx)
        var = tk.StringVar(master=self.root, value=str(default))
        combo = ttk.Combobox(parent, textvariable=var, values=list(values), state='readonly', font=self.FONT_BASE)
        combo.grid(row=r + 1, column=c, columnspan=span, padx=padx, pady=(0, 5), sticky='ew')
        var.trace_add("write", lambda *a: self.refresh_estimate())
        if command is not None:
            combo.bind("<<ComboboxSelected>>", lambda e: command())
        self.vars[key] = var
        self.widgets[key] = combo
        return var

    def add_check(self, parent, row, label, key, default=False, hint=None, command=None):
        r, c, span, padx = self._cell(parent, wide=True)
        var = tk.BooleanVar(master=self.root, value=bool(default))
        cb = ttk.Checkbutton(parent, text=label, variable=var, command=command)
        cb.grid(row=r, column=c, columnspan=span, padx=padx, pady=(6, 2), sticky='w')
        if hint:
            ttk.Label(parent, text=hint, style='Hint.TLabel', wraplength=self.LEFT_PANEL_WIDTH - 100,
                      justify='left').grid(row=r + 1, column=c, columnspan=span,
                                           padx=(padx[0] + 24, padx[1]), pady=(0, 4), sticky='w')
        self.vars[key] = var
        self.widgets[key] = cb
        return var

    def set_field_enabled(self, key, enabled):
        """Grey (disable) a field the current settings ignore. The value is
        kept, so the field comes back with its last value."""
        widget = getattr(self, "widgets", {}).get(key)
        if widget is None:
            return
        if enabled:
            state = 'readonly' if isinstance(widget, ttk.Combobox) else 'normal'
        else:
            state = 'disabled'
        try:
            widget.configure(state=state)
        except Exception:
            pass

    def apply_field_states(self, managed, disabled):
        """Enable every key in managed except those in disabled."""
        for key in managed:
            self.set_field_enabled(key, key not in disabled)

    def add_wide_label(self, parent, text, fg=None, bg=None):
        """Full-width wrapped text (warnings, notices)."""
        r, c, span, padx = self._cell(parent, wide=True)
        lbl = Label(parent, text=text, bg=bg or self.CLR_BG_DARK, fg=fg or self.CLR_FG_LIGHT, font=self.FONT_HINT,
                    wraplength=self.LEFT_PANEL_WIDTH - 60, justify='left', anchor='w')
        lbl.grid(row=r, column=c, columnspan=span, padx=padx, pady=4, sticky='ew')
        return lbl

    def add_wide_button(self, parent, text, command, style=None):
        r, c, span, padx = self._cell(parent, wide=True)
        btn = ttk.Button(parent, text=text, command=command, style=style) if style else \
            ttk.Button(parent, text=text, command=command)
        btn.grid(row=r, column=c, columnspan=span, padx=padx, pady=4, sticky='ew')
        return btn

    def add_file_row(self, parent, button_text, command, initial="none"):
        """Full-width button with a path label under it; returns the label."""
        self.add_wide_button(parent, button_text, command)
        r, c, span, padx = self._cell(parent, wide=True)
        lbl = Label(parent, text=initial, bg=self.CLR_BG_DARK, fg=self.CLR_FG_LIGHT, font=self.FONT_HINT,
                    wraplength=self.LEFT_PANEL_WIDTH - 60, justify='left', anchor='w')
        lbl.grid(row=r, column=c, columnspan=span, padx=padx, pady=(0, 4), sticky='ew')
        return lbl

    def get_str(self, key):
        try:
            return str(self.vars[key].get()).strip()
        except Exception:
            return ""

    def get_float(self, key, label, minimum=None, maximum=None, allow_empty=False):
        text = self.get_str(key)
        if text == "":
            if allow_empty:
                return None
            raise ValueError(f"{label} is empty.")
        try:
            v = float(text)
        except ValueError:
            raise ValueError(f"{label}: '{text}' is not a number.")
        if not math.isfinite(v):
            raise ValueError(f"{label} must be a finite number.")
        if minimum is not None and v < minimum:
            raise ValueError(f"{label} must be at least {minimum:g}.")
        if maximum is not None and v > maximum:
            raise ValueError(f"{label} must be at most {maximum:g}.")
        return v

    def get_int(self, key, label, minimum=None):
        v = self.get_float(key, label, minimum)
        if abs(v - round(v)) > 1e-9:
            raise ValueError(f"{label} must be a whole number.")
        return int(round(v))

    # -- information block (PICA convention: logo + institute + program) ----
    def create_info_frame(self, parent):
        frame = LabelFrame(parent, text='Information', relief='groove', bg=self.CLR_BG_DARK,
                           fg=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        frame.pack(pady=(10, 10), padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)
        logo_canvas = Canvas(frame, width=self.LOGO_SIZE, height=self.LOGO_SIZE, bg=self.CLR_BG_DARK, highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=2, padx=15, pady=15, sticky='n')
        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE):
            try:
                img = Image.open(self.LOGO_FILE)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE), Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(self.LOGO_SIZE / 2, self.LOGO_SIZE / 2, image=self.logo_image)
            except Exception as exc:
                self.log(f"WARNING: Could not process logo file: {exc}")
                logo_canvas.create_text(self.LOGO_SIZE / 2, self.LOGO_SIZE / 2, text="LOGO\nERROR",
                                        font=self.FONT_BASE, fill=self.CLR_FG_LIGHT, justify='center')
        else:
            self.log(f"WARNING: Logo file '{self.LOGO_FILE}' not found or Pillow not installed.")
            logo_canvas.create_text(self.LOGO_SIZE / 2, self.LOGO_SIZE / 2, text="LOGO\nMISSING",
                                    font=self.FONT_BASE, fill=self.CLR_FG_LIGHT, justify='center')
        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 1, 'bold')
        ttk.Label(frame, text="UGC-DAE Consortium for Scientific Research", font=institute_font,
                  background=self.CLR_BG_DARK).grid(row=0, column=1, padx=10, pady=(20, 0), sticky='sw')
        ttk.Label(frame, text="Mumbai Centre", font=institute_font,
                  background=self.CLR_BG_DARK).grid(row=1, column=1, padx=10, sticky='nw')
        ttk.Separator(frame, orient='horizontal').grid(row=2, column=1, sticky='ew', padx=10, pady=8)
        details_text = (f"Program Name: Memristor {self.MODULE_TITLE}\n"
                        "Instrument: Keithley 2400 SourceMeter\n"
                        f"Protocol: Memristor measurement modules v{PROTOCOL_VERSION}")
        ttk.Label(frame, text=details_text, justify='left',
                  background=self.CLR_BG_DARK).grid(row=3, column=0, columnspan=2, padx=20, pady=(0, 10), sticky='w')

    # -- experiment parameters (sample name; protocol 2.1) ------------------
    def create_sample_frame(self, parent):
        frame = self.make_frame(parent, 'Experiment Parameters')
        r, c, span, padx = self._cell(frame, wide=True)
        self._chip(frame, "Sample Name:", "file name stem; add electrode / face / notes to it", r, c, span, padx)
        self.vars["sample_name"] = tk.StringVar(master=self.root, value="")
        Entry(frame, textvariable=self.vars["sample_name"], font=self.FONT_BASE,
              bg=self.CLR_GRAPH_BG, fg=self.CLR_FG_LIGHT, insertbackground=self.CLR_FG_LIGHT,
              relief='flat', highlightthickness=1, highlightbackground=self.CLR_BORDER).grid(
            row=r + 1, column=c, columnspan=span, padx=padx, pady=(0, 10), sticky='ew')
        self.vars["sample_name"].trace_add("write", lambda *a: self._update_start_state())

    def create_run_frame(self, parent):
        """Instrument address, protection, Scan / Browse / Analysis buttons and
        Start / Stop, laid out as in the other PICA modules."""
        frame = self.make_frame(parent, 'Instrument & Run')
        r, c, span, padx = self._cell(frame)
        self._chip(frame, "Keithley 2400 VISA:", None, r, c, span, padx)
        self.vars["visa_address"] = tk.StringVar(master=self.root, value=DEFAULT_GPIB_ADDRESS)
        self.visa_combobox = ttk.Combobox(frame, textvariable=self.vars["visa_address"],
                                          values=[DEFAULT_GPIB_ADDRESS], font=self.FONT_BASE)
        self.visa_combobox.grid(row=r + 1, column=c, columnspan=span, padx=padx, pady=(0, 5), sticky='ew')
        self.add_combo(frame, 0, "Never-exceed V", "protection", PROTECTION_CHOICES, "20", ":SOUR:VOLT:PROT")
        self.add_combo(frame, 0, "Terminals", "terminals", TERMINAL_OPTIONS, TERMINAL_REAR, ":ROUT:TERM")
        self.add_combo(frame, 1, "Sensing", "sense", SENSE_OPTIONS, SENSE_2WIRE, ":SYST:RSEN")
        self.scan_button = self.add_wide_button(frame, "Scan for Instruments", self._scan_for_visa_instruments)
        self.folder_label = self.add_file_row(frame, "Browse Save Location...", self._browse_file_location,
                                              self.file_location_path)
        self.analysis_button = self.add_wide_button(frame, "Open Analysis Utility...", self.open_analysis)
        r, c, span, padx = self._cell(frame, wide=True)
        self.start_button = ttk.Button(frame, text="Start Measurement", style='Start.TButton',
                                       command=self.start_run, state='disabled')
        self.start_button.grid(row=r, column=0, padx=(10, 5), pady=(10, 4), sticky='ew')
        self.stop_button = ttk.Button(frame, text="Stop", style='Stop.TButton', command=self.stop_run, state='disabled')
        self.stop_button.grid(row=r, column=1, padx=(5, 10), pady=(10, 4), sticky='ew')
        self.start_hint = Label(frame, text="Start needs a sample name.", bg=self.CLR_BG_DARK,
                                fg=self.CLR_FG_LIGHT, font=self.FONT_HINT, anchor='w')
        self.start_hint.grid(row=r + 1, column=0, columnspan=2, padx=10, pady=(0, 8), sticky='ew')

    def create_module_inputs(self, parent):
        raise NotImplementedError

    def create_console_frame(self, parent):
        frame = LabelFrame(parent, text='Console Output', relief='groove', bg=self.CLR_BG_DARK,
                           fg=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        self.console = scrolledtext.ScrolledText(frame, height=9, state='disabled', bg=self.CLR_CONSOLE_BG,
                                                 fg=self.CLR_FG_LIGHT, font=self.FONT_CONSOLE, wrap='word', bd=0,
                                                 relief='flat', highlightthickness=1,
                                                 highlightbackground=self.CLR_BORDER)
        self.console.pack(pady=5, padx=5, fill='both', expand=True)
        for line in self.pre_init_logs:
            self.log(line)
        self.pre_init_logs = []
        self.log("Console initialized. Configure parameters and scan for instruments.")
        if pyvisa is None:
            self.log("CRITICAL: PyVISA not found. Please run 'pip install pyvisa'.")
        return frame

    def create_graph_frame(self, parent):
        graph_container = LabelFrame(parent, text='Live Graphs', relief='groove', bg=self.CLR_GRAPH_BG,
                                     fg=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)
        # Constrained layout re-flows the axes on every draw, so the gaps stay
        # tight however the window (and hence the figure) is resized.
        self.figure = Figure(figsize=(8, 8), dpi=100, facecolor=self.CLR_GRAPH_BG, layout='constrained')
        self.build_figure(self.figure)
        # Run status strip under the graphs (state, elapsed, points, file ...),
        # packed before the canvas so the canvas cannot squeeze it out.
        status = tk.Frame(graph_container, bg=self.CLR_GRAPH_BG)
        status.pack(side='bottom', fill='x', padx=10, pady=(0, 6))
        self.status_labels = {}
        for key, text in (("state", "state: idle"), ("elapsed", "elapsed: --"), ("left", "left: --"),
                          ("points", "points: 0"), ("compliance", "compliance: -"), ("file", "file: -")):
            lbl = Label(status, text=text, bg=self.CLR_GRAPH_BG, fg=self.CLR_FG_LIGHT, font=self.FONT_STATUS, anchor='w')
            lbl.pack(side='left', padx=(0, 18))
            self.status_labels[key] = lbl
        self.estimate_label = Label(graph_container, text="estimate: --", bg=self.CLR_GRAPH_BG, fg=self.CLR_FG_LIGHT,
                                    font=self.FONT_STATUS, anchor='w')
        self.estimate_label.pack(side='bottom', fill='x', padx=10)
        self.canvas = FigureCanvasTkAgg(self.figure, master=graph_container)
        self.canvas.get_tk_widget().pack(side='top', fill='both', expand=True, padx=5, pady=5)

    def build_figure(self, fig):
        raise NotImplementedError

    # -- console / banner / beep ----------------------------------------
    def log(self, message):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {ascii_text(message)}"
        try:
            self.console.config(state='normal')
            self.console.insert('end', line + "\n")
            n_lines = int(self.console.index('end-1c').split('.')[0])
            if n_lines > CONSOLE_MAX_LINES:
                self.console.delete('1.0', f"{n_lines - CONSOLE_MAX_LINES + 1}.0")
            self.console.see('end')
            self.console.config(state='disabled')
        except Exception:
            self.pre_init_logs.append(message)
        print(line)

    def _set_banner(self, text):
        try:
            self.root.title(f"Keithley 2400 Memristor {self.MODULE_TITLE} - {ascii_text(text)}")
        except Exception:
            pass

    def _beep(self, times=1):
        if not HAS_WINSOUND:
            return
        try:
            for _ in range(times):
                winsound.Beep(1000, 200)
                time.sleep(0.1)
        except Exception:
            pass

    def set_status(self, key, text):
        try:
            self.status_labels[key].config(text=f"{key}: {text}")
        except Exception:
            pass

    # -- start gating, estimate ----------------------------------------
    def _update_start_state(self):
        try:
            ok = bool(self.get_str("sample_name"))
            if self.is_running:
                self.start_button.config(state='disabled')
            else:
                self.start_button.config(state='normal' if ok else 'disabled')
            self.start_hint.config(text="" if ok else "Start needs a sample name.")
        except Exception:
            pass

    def refresh_estimate(self):
        try:
            est = self.estimate_run_time_s()
            self.estimate_total_s = est
            self.estimate_label.config(text=f"estimate: {format_duration(est)}" if est is not None else "estimate: --")
        except Exception as exc:
            try:
                self.estimate_label.config(text=f"estimate: -- ({ascii_text(exc)})")
            except Exception:
                pass

    def estimate_run_time_s(self):
        return None

    # -- common parameter collection -------------------------------------
    def collect_common_params(self):
        p = {}
        p["sample_name"] = self.get_str("sample_name")
        if not p["sample_name"]:
            raise ValueError("Sample name is mandatory.")
        p["visa_address"] = self.get_str("visa_address") or DEFAULT_GPIB_ADDRESS
        p["protection_v"] = parse_protection(self.get_str("protection"))
        terminals = self.get_str("terminals") or TERMINAL_REAR
        if terminals not in TERMINAL_OPTIONS:
            raise ValueError("Terminals must be Rear or Front.")
        p["terminals"] = terminals
        sense = self.get_str("sense") or SENSE_2WIRE
        if sense not in SENSE_OPTIONS:
            raise ValueError("Sensing must be 2-Wire or 4-Wire.")
        p["sense"] = sense
        p["folder"] = self.file_location_path
        if not p["folder"] or not os.path.isdir(p["folder"]):
            raise ValueError("Choose an existing output folder first.")
        p["stem"] = safe_stem(p["sample_name"])
        return p

    def sample_block(self, p):
        return ("sample", [("name", p["sample_name"])])

    def instrument_block(self, p, idn, source_range_v, i_cc, extra=None):
        pairs = [("idn", idn), ("address", p["visa_address"]), ("source_range_V", f"{source_range_v:g}"),
                 ("meas_range", "AUTO"), ("NPLC", f"{NPLC_DEFAULT:g}"), ("I_cc_A", f"{i_cc:g}")]
        pairs += list(extra or [])
        pairs += [("V_protection_V", f"{protection_command_value(p['protection_v']):g}"),
                  ("terminals", p.get("terminals", TERMINAL_REAR).upper()),
                  ("sense", p.get("sense", SENSE_2WIRE).lower()), ("read_delay_s", "0"),
                  ("pacing_s", f"{PACING_S:g}"), ("rst_sleep_s", f"{RST_SLEEP_S:g}"),
                  ("settle_s", f"{SETTLE_S:g}"), ("n_settle", str(N_SETTLE_READINGS)),
                  ("ramp_step_s", f"{RAMP_STEP_S:g}"), ("compliance_flag", "STAT bit3 or bit16"),
                  ("trip_query", ":SENS:CURR:PROT:TRIP?"), ("event_code", EVENT_CODE_LEGEND)]
        return ("instrument", pairs)

    # -- run control -------------------------------------------------------
    def start_run(self):
        if self.is_running:
            return
        try:
            params = self.collect_params()
        except ValueError as exc:
            messagebox.showerror("Check the inputs", ascii_text(exc))
            return
        warning = params.get("_warning")
        if warning:
            self.log("WARNING: " + warning)
        self.params = params
        self.stop_event.clear()
        self.is_running = True
        self._close_off_note = ""
        self.points_written = 0
        self.current_files = []
        self.run_t0 = time.perf_counter()
        self.start_button.config(state='disabled')
        self.stop_button.config(state='normal')
        self.reset_plot()
        self.set_status("points", "0")
        self.set_status("compliance", "-")
        self._set_banner("RUNNING")
        self.log(f"Start: {self.describe_params(params)}")
        worker = self.make_worker(params)
        self.worker_thread = threading.Thread(target=worker.run, daemon=True)
        self.worker_thread.start()
        self._pump()

    def stop_run(self):
        if self.is_running and not self.stop_event.is_set():
            self.stop_event.set()
            self.log("Stop requested: finishing the point in progress, then ramping down.")
            self.set_status("state", "stopping")

    def make_worker(self, params):
        raise NotImplementedError

    def collect_params(self):
        raise NotImplementedError

    def describe_params(self, params):
        return ", ".join(f"{k}={v}" for k, v in params.items() if not k.startswith("_"))

    def reset_plot(self):
        pass

    def on_row(self, tag, row):
        pass

    def redraw(self):
        pass

    def _pump(self):
        drew = False
        try:
            while True:
                msg = self.data_queue.get_nowait()
                kind = msg[0]
                if kind == "row":
                    _, tag, row = msg
                    self.points_written += 1
                    self.log(point_line(tag, row))
                    self.on_row(tag, row)
                    flag = row.get("compliance_flag")
                    if flag is not None:
                        self.set_status("compliance", str(flag))
                    self._draw_pending = True
                elif kind == "status":
                    for k, v in msg[1].items():
                        if k == "file":
                            self.set_status("file", os.path.basename(str(v)))
                            self.current_files.append(v)
                        elif k == "progress":
                            self.progress_fraction = float(v)
                        elif k == "left_s":
                            self.set_status("left", format_duration(v))
                        else:
                            self.set_status(k, str(v))
                elif kind == "log":
                    self.log(msg[1])
                elif kind == "done":
                    self._finish_run(msg[1], msg[2], msg[3] if len(msg) > 3 else "")
        except queue.Empty:
            pass
        now = time.perf_counter()
        if self._draw_pending and now - self._last_draw >= PLOT_MIN_INTERVAL_S:
            try:
                self.redraw()
                self.canvas.draw_idle()
            except Exception as exc:
                self.log(f"plot error: {exc}")
            self._last_draw = now
            self._draw_pending = False
            drew = True
        if self.is_running:
            self.set_status("points", str(self.points_written))
            if self.run_t0 is not None:
                elapsed = now - self.run_t0
                self.set_status("elapsed", format_duration(elapsed))
                if self.estimate_total_s and self.progress_fraction > 0:
                    self.set_status("left", format_duration(self.estimate_total_s * (1 - self.progress_fraction)))
            self._pump_after_id = self.root.after(100, self._pump)
        elif self._draw_pending and not drew:
            self._pump_after_id = self.root.after(100, self._pump)

    def _finish_run(self, outcome, reason, shutdown_note=""):
        self.is_running = False
        self._close_off_note = shutdown_note   # the run may end while "Stop and exit?" is open
        self.stop_button.config(state='disabled')
        self._update_start_state()
        if shutdown_note:
            off_note = "OUTPUT NOT CONFIRMED OFF - check the 2400 front panel."
            if outcome == "finished":
                msg = f"COMPLETE - {self.points_written} points written ({reason}). {off_note}"
            elif outcome == "stopped":
                msg = f"STOPPED by user after {self.points_written} points ({reason}). {off_note}"
            else:
                msg = f"ABORTED after {self.points_written} points ({reason}). {off_note} See console."
        elif outcome == "finished":
            msg = f"COMPLETE - {self.points_written} points written ({reason})."
        elif outcome == "stopped":
            msg = f"STOPPED by user after {self.points_written} points ({reason}). Output is OFF."
        else:
            msg = f"ABORTED after {self.points_written} points ({reason}). Output is OFF. See console."
        self.log(msg)
        for f in self.current_files:
            self.log(f"File: {f}")
        self.set_status("left", "--")
        banner = msg.split(' - ')[0].split('.')[0]
        if shutdown_note:
            self.set_status("state", f"{'done' if outcome == 'finished' else outcome} - OUTPUT NOT CONFIRMED OFF")
            banner = f"{banner} - OUTPUT NOT CONFIRMED OFF"
        self._set_banner(banner)
        self._beep(2 if (outcome == "finished" and not shutdown_note) else 3)
        try:
            self.redraw()
            self.canvas.draw_idle()
        except Exception:
            pass

    # -- utilities --------------------------------------------------------
    def _scan_for_visa_instruments(self):
        if pyvisa is None:
            self.log("ERROR: PyVISA not found.")
            return
        try:
            rm = pyvisa.ResourceManager()
            resources = list(rm.list_resources())
        except Exception as exc:
            self.log(f"ERROR during scan: {exc}")
            return
        if not resources:
            self.log("No VISA instruments found.")
            return
        self.log(f"Found: {resources}")
        self.visa_combobox['values'] = resources
        pick = next((r for r in resources
                     if _is_gpib_address(r, DEFAULT_GPIB_ADDRESS)), None)
        if pick:
            self.vars["visa_address"].set(pick)
        else:
            self.vars["visa_address"].set(resources[0])

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            try:
                self.folder_label.config(text=path)
            except Exception:
                pass
            self.log(f"Save location set to: {path}")

    def launch_gpib_scanner(self):
        path = gpib_scanner_path()
        if not os.path.exists(path):
            self.log(f"GPIB scanner not found at {path}")
            return
        Process(target=run_script_process, args=(path, [])).start()

    def launch_visa_scanner(self, needed=None):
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
            if any(bool(getattr(self, _a, False)) for _a in ("is_running", "running", "is_stabilizing", "_stopping", "polling_active", "output_live", "busy", "is_calibrating", "is_monitoring")) or (getattr(self, "experiment_state", None) is not None and str(getattr(self, "experiment_state")).strip().lower() not in ("", "idle", "none")):
                argv.append("--measurement-active")
            Process(target=run_script_process, args=(scanner_path, argv)).start()
        except Exception as e:
            messagebox.showerror("Launch Error", f"Failed to launch VISA Instrument Scanner: {e}")

    def launch_plotter(self):
        path = plotter_path()
        if not os.path.exists(path):
            self.log(f"Plotter utility not found at {path}")
            return
        Process(target=run_script_process, args=(path, [])).start()

    def open_analysis(self):
        path = analysis_script_path()
        if not os.path.exists(path):
            self.log(f"Analysis GUI not found at {path}")
            return
        Process(target=run_script_process, args=(path, ["--tab", self.MODULE_KEY])).start()
        self.log("Analysis GUI opened in a separate process (choose files there with Add...).")

    def _on_closing(self):
        """Close the window. During a run the worker is asked to stop and the
        window stays (greyed, with a banner) until the worker has ramped to
        0 V and turned the output off: the worker thread is a daemon, so
        destroying the window early would kill the ramp-down mid-way and
        could leave the output on. Further clicks on close are ignored from the
        question on, so there is one question, one warning and one destroy."""
        if self._closing:
            return
        if self.is_running:
            self._closing = True
            try:
                self._closing = bool(messagebox.askyesno("Exit", "Measurement is running. Stop and exit?"))
            except Exception:
                self._closing = False
                raise
            if not self._closing:
                return
            self.stop_event.set()
            try:
                if self._pump_after_id is not None:
                    self.root.after_cancel(self._pump_after_id)
                    self._pump_after_id = None
            except Exception:
                pass
            t = self.worker_thread
            if t is not None and t.is_alive():
                try:
                    self._set_banner("Stopping: ramping to 0 V and switching the output off. The window closes when done.")
                    self.stop_button.config(state='disabled')
                except Exception:
                    pass
            self._close_when_worker_done()   # also if the run ended while the question was open
            return
        self.root.destroy()

    _closing = False                # the question is open, or the window is about to go
    _close_off_note = ""            # why :OUTP OFF failed in the last run

    def _close_when_worker_done(self):
        """Poll (no join: Tk must keep drawing) until the worker thread has
        ended, then destroy the window. Never gives up: the ramp-down has a
        fixed number of steps and every bus write has a timeout, so it ends."""
        t = self.worker_thread
        alive = t is not None and t.is_alive()   # before the queue is read: nothing is missed
        while True:
            try:
                msg = self.data_queue.get_nowait()
            except queue.Empty:
                break
            try:
                if msg[0] == "log":
                    self.log(msg[1])
                elif msg[0] == "done":
                    self._close_off_note = msg[3] if len(msg) > 3 else ""
            except Exception:
                pass
        if alive:
            self._close_after_id = self.root.after(200, self._close_when_worker_done)
            return
        if self._close_off_note:
            try:
                messagebox.showwarning(
                    "OUTPUT NOT CONFIRMED OFF",
                    "The Keithley 2400 output could not be switched off:\n"
                    f"{self._close_off_note}\n\n"
                    "Check the 2400 front panel and switch the output OFF there.")
            except Exception:
                pass
        self.root.destroy()


# ===============================================================================
# END OF COMMON BLOCK
# ===============================================================================


# ===============================================================================
# ENDURANCE MODULE (protocol Section 5)
# ===============================================================================

MODE_SWEEP = "sweep"
MODE_PULSE = "pulse"
MODES = (MODE_SWEEP, MODE_PULSE)
N_AVG_READ = 3                      # readings per soaked read (protocol 2.4)
V_READ_WARN_V = 1.0                 # above this the read bias stresses the state (warning only)
V_READ_SWITCH_FRACTION = 0.5        # V read at or above this x the smaller write voltage may switch (warning only)
PULSE_IGNORED_FIELDS = ("v_set", "v_reset", "dwell_s", "n_confirm")   # sweep-leg fields, greyed in pulse mode
PULSE_DELAY_DEFAULT_S = 0.001
PULSE_NPLC_DEFAULT = 0.01

SUMMARY_COLUMNS = ("cycle", "t_s", "R_LRS_ohm", "R_HRS_ohm", "window", "V_set_trip_V", "V_reset_trip_V",
                   "n_compliance_set", "n_compliance_reset", "read_cc_LRS", "read_cc_HRS", "raw_saved", "retried")
RAW_COLUMNS = ("cycle", "leg", "t_s", "loop", "segment", "vmax_V", "V_set_V", "V_meas_V", "I_A", "R_ohm",
               "compliance_flag", "trip_query", "status_bits", "event_code", "phase")


RAW_CYCLES_DEFAULT = "1,2,3,4,5,6,7,8,9,10"
RAW_CYCLES_RANGE_ERROR = ("Raw cycles: type cycle numbers separated by commas, e.g. 1,2,5,10 "
                          "(ranges like 1-10 are not accepted).")


def parse_cycle_list(text, n_cycles=None):
    """'1,5,10' -> set of cycle numbers (K's ruling of 12 Oct 2026: a plain
    comma-separated list, spaces allowed, no ranges). Empty means no raw
    cycles. Entries above n_cycles (when given) are kept but harmless."""
    if text is None or not str(text).strip():
        return set()
    out = set()
    for tok in str(text).split(","):
        tok = tok.strip()
        if not tok:
            continue
        if "-" in tok:
            raise ValueError(RAW_CYCLES_RANGE_ERROR)
        try:
            v = int(tok)
        except ValueError:
            raise ValueError(f"Raw cycles: '{tok}' is not a cycle number.")
        if v < 1:
            raise ValueError("Raw cycles: cycle numbers start at 1.")
        out.add(v)
    return out


def raw_cycles_header(text):
    """raw_cycles= header value: the typed list with spaces removed."""
    return "".join(str(text or "").split())


def read_bias_warnings(v_read, write_amplitudes):
    """Warnings (Start stays enabled) for a read bias that may disturb the state."""
    out = []
    if v_read > V_READ_WARN_V:
        out.append("V read above 1 V: the read bias stresses the state for the whole run.")
    smallest = min(abs(v) for v in write_amplitudes)
    if smallest > 0 and v_read >= V_READ_SWITCH_FRACTION * smallest:
        out.append("V read is at least half of the smaller write voltage: the read itself may switch the pellet.")
    return out


def disabled_cycle_fields(mode):
    """Cycle fields the current mode ignores (shown greyed)."""
    return set(PULSE_IGNORED_FIELDS) if mode == MODE_PULSE else set()


def cycle_time_estimate_s(n_points_per_leg, dwell_s, t_soak_s, n_avg=N_AVG_READ, mode=MODE_SWEEP,
                          pulses_per_leg=1, pulse_delay_s=PULSE_DELAY_DEFAULT_S, pulse_nplc=PULSE_NPLC_DEFAULT):
    """Protocol 5.9: 2 legs x points x per-point time + 2 soaks + 2 x 1 s."""
    if mode == MODE_PULSE:
        legs = 2 * pulses_per_leg * (pulse_delay_s + pulse_nplc * PLC_S + CMD_OVERHEAD_S) + 2 * 12 * PACING_S
    else:
        legs = 2 * sweep_time_estimate_s(n_points_per_leg, dwell_s)
    reads = 2 * (t_soak_s + n_avg * point_time_s(0.0))
    return legs + reads + 2 * RECOVERY_BETWEEN_LEGS_S


class EnduranceWorker(WorkerBase):
    """SET, read, RESET, read, N times (protocol Section 5). The retry unit
    is a leg or a soaked read (protocol 2.8): a leg hit by a bus error is
    repeated from 0 V and the cycle is marked retried=1."""

    def shutdown_step_v(self):
        return self.p["step_v"]

    def protocol(self):
        p = self.p
        largest_v = max(p["v_set"], p["v_reset"], p["v_read"])
        validate_k2400_envelope(p["v_set"], p["i_cc_set"], label="V set max")
        validate_k2400_envelope(p["v_reset"], p["i_cc_reset"], label="V reset max")
        validate_k2400_envelope(p["v_read"], max(p["i_cc_set"], p["i_cc_reset"]), label="V read")
        if p["mode"] == MODE_PULSE:
            validate_k2400_envelope(p["pulse_set_v"], p["i_cc_set"], label="Pulse SET")
            validate_k2400_envelope(p["pulse_reset_v"], p["i_cc_reset"], label="Pulse RESET")
            largest_v = max(largest_v, p["pulse_set_v"], p["pulse_reset_v"])
        validate_k2400_run_envelope([largest_v], [p["i_cc_set"], p["i_cc_reset"]])
        source_range = source_range_for(largest_v)
        idn = self.startup(source_range, p["protection_v"], p["i_cc_set"], p["dwell_s"],
                           max_voltage_v=largest_v)
        self.current_i_cc = p["i_cc_set"]

        ts = timestamp_for_name()
        summary_path = run_file_path(p["folder"], p["stem"], "endurance_summary", ts)
        raw_path = run_file_path(p["folder"], p["stem"], "endurance_raw", ts)
        log_path = run_log_path(p["folder"], p["stem"], "endurance_log", ts)
        proto_pairs = [("module", "endurance"), ("mode", p["mode"]), ("Vset_max_V", f"{p['v_set']:g}"),
                       ("Vreset_max_V", f"{p['v_reset']:g}"), ("step_V", f"{p['step_v']:g}"), ("dwell_s", f"{p['dwell_s']:g}"),
                       ("I_cc_set_A", f"{p['i_cc_set']:g}"), ("I_cc_reset_A", f"{p['i_cc_reset']:g}"),
                       ("V_read_V", f"{p['v_read']:g}"), ("t_soak_s", f"{p['t_soak']:g}"), ("n_avg", str(N_AVG_READ)),
                       ("N_cycles", str(p["n_cycles"])),
                       ("recovery_between_legs_s", f"{RECOVERY_BETWEEN_LEGS_S:g}"), ("n_confirm", str(p["n_confirm"])),
                       ("raw_cycles", raw_cycles_header(p["raw_cycles_text"])),
                       ("pulse_set_V", f"{p['pulse_set_v']:g}" if p["mode"] == MODE_PULSE else ""),
                       ("pulse_reset_V", f"{-p['pulse_reset_v']:g}" if p["mode"] == MODE_PULSE else ""),
                       ("pulses_per_leg", str(p["pulses_per_leg"]) if p["mode"] == MODE_PULSE else ""),
                       ("pulse_width_measured_s", f"{p['pulse_width_s']:g}" if p["mode"] == MODE_PULSE else ""),
                       ("pulse_delay_s", f"{p['pulse_delay_s']:g}" if p["mode"] == MODE_PULSE else ""),
                       ("pulse_NPLC", f"{p['pulse_nplc']:g}" if p["mode"] == MODE_PULSE else ""),
                       ("LO_earthed", "yes" if p["lo_earthed"] else ""),
                       ("start_time", iso_now()), ("log_file", os.path.basename(log_path))]
        instr = self.instrument_block(idn, source_range)
        self.summary_file = RunFile(summary_path, "endurance", [p["_sample_block"], instr, ("protocol", proto_pairs)],
                                    SUMMARY_COLUMNS, self.gui_version)
        raw_pairs = [("module", "endurance_raw"), ("summary_file", os.path.basename(summary_path))] + proto_pairs[1:]
        self.raw_file = RunFile(raw_path, "endurance", [p["_sample_block"], instr, ("protocol", raw_pairs)],
                                RAW_COLUMNS, self.gui_version)
        self.open_run_log(log_path, [self.summary_file, self.raw_file])
        self.status(file=summary_path)
        self.status(file=raw_path)

        self.settle_readings(lambda rd: self.write_raw(rd, 0, "", 0, None, 0.0, "", "settle", force=True))
        if self.check_stop():
            return

        self.status(state="running")
        n_leg_points = len(half_leg(p["v_set"], p["step_v"])) + len(return_leg(p["v_set"], p["step_v"]))
        per_cycle = cycle_time_estimate_s(n_leg_points, p["dwell_s"], p["t_soak"], N_AVG_READ, p["mode"],
                                          p["pulses_per_leg"], p["pulse_delay_s"], p["pulse_nplc"])
        for cycle in range(1, p["n_cycles"] + 1):
            if self.check_stop():
                return
            self.run_cycle(cycle)
            if self.check_stop():
                return
            self.status(progress=cycle / p["n_cycles"], left_s=(p["n_cycles"] - cycle) * per_cycle)
        self.reason = "max_cycles"

    # -- helpers ------------------------------------------------------------
    def instrument_block(self, idn, source_range):
        p = self.p
        pairs = [("idn", idn), ("address", p["visa_address"]), ("source_range_V", f"{source_range:g}"),
                 ("meas_range", "AUTO"), ("NPLC", f"{NPLC_DEFAULT:g}"), ("I_cc_A", f"{p['i_cc_set']:g}"),
                 ("I_cc_reset_A", f"{p['i_cc_reset']:g}"),
                 ("V_protection_V", f"{protection_command_value(p['protection_v']):g}"),
                 ("terminals", p.get("terminals", TERMINAL_REAR).upper()),
                 ("sense", p.get("sense", SENSE_2WIRE).lower()), ("read_delay_s", "0"),
                 ("pacing_s", f"{PACING_S:g}"), ("rst_sleep_s", f"{RST_SLEEP_S:g}"), ("settle_s", f"{SETTLE_S:g}"),
                 ("n_settle", str(N_SETTLE_READINGS)), ("ramp_step_s", f"{RAMP_STEP_S:g}"),
                 ("compliance_flag", "STAT bit3 or bit16"), ("trip_query", ":SENS:CURR:PROT:TRIP?"),
                 ("event_code", EVENT_CODE_LEGEND)]
        return ("instrument", pairs)

    def write_raw(self, rd, cycle, leg, segment, vmax, v_set, event, phase, force=False):
        row = {"cycle": cycle, "leg": leg, "t_s": self.t_s(), "loop": cycle, "segment": segment, "vmax_V": vmax,
               "V_set_V": v_set, "V_meas_V": rd.v, "I_A": rd.i, "R_ohm": rd.r_ohm, "compliance_flag": rd.compliance_flag,
               "trip_query": rd.trip_query, "status_bits": rd.stat, "event": event,
               "event_code": event_code(event), "phase": phase}
        if force or cycle in self.p["raw_cycles"]:
            self.raw_file.write_row([row[c] for c in RAW_COLUMNS])
        self.last_compliance_flag = rd.compliance_flag
        self.post("row", "raw", row)
        return row

    def ensure_compliance(self, i_cc):
        if i_cc == self.current_i_cc:
            return
        self.link.set_compliance(i_cc)
        self.log_compliance()
        self.current_i_cc = i_cc

    def point(self, v, query_trip=True):
        """Raw (no retry) source + read; the leg is the retry unit."""
        self.link.source(v)
        rd = self.link.read_point(query_trip)
        if rd.ovp_flag:
            raise OvpTrip(f"status bit 4 set at {v:g} V")
        return rd

    def sweep_leg(self, cycle, leg, vmax_signed, i_cc):
        """One SET or RESET leg in sweep mode. Returns (v_trip, n_compliance)
        or None if Stop interrupted it."""
        self.ensure_compliance(i_cc)
        self.link.set_source_delay(self.p["dwell_s"])
        vmax_abs = abs(vmax_signed)
        tracker = TripTracker(self.p["n_confirm"])
        v_trip = None
        n_comp = 0
        turned_from = None
        out_points = half_leg(vmax_signed, self.p["step_v"])
        for idx, v in enumerate(out_points):
            if self.check_stop():
                return None
            rd = self.point(v)
            n_comp += rd.compliance_flag
            event, turnaround = tracker.observe(rd.compliance_flag)
            if idx == len(out_points) - 1 and not turnaround:
                closing = tracker.close_segment()
                if closing:
                    event = closing
            if "trip_confirmed" in event and v_trip is None:
                v_trip = out_points[tracker.trip_index] if tracker.trip_index is not None else v
            self.write_raw(rd, cycle, leg, 1, vmax_abs, v, event, "sweep")
            if turnaround:
                turned_from = v
                break
        for v in return_leg(turned_from if turned_from is not None else vmax_signed, self.p["step_v"]):
            if self.check_stop():
                return None
            rd = self.point(v)
            n_comp += rd.compliance_flag
            self.write_raw(rd, cycle, leg, 2, vmax_abs, v, "", "sweep")
        return v_trip, n_comp

    def pulse_leg(self, cycle, leg, amplitude_signed, i_cc):
        """One SET or RESET leg as 2400 Auto-Off pulses (protocol 5.6)."""
        p = self.p
        self.ensure_compliance(i_cc)
        self.link.source(0.0)
        self.link.set_output_off_mode("ZERO")
        self.link.output(False)
        self.link.set_clear_auto(True)
        self.link.set_nplc(p["pulse_nplc"])
        self.link.set_source_delay(p["pulse_delay_s"])
        self.link.source(amplitude_signed)
        v_trip = None
        n_comp = 0
        ovp_raised = False
        try:
            for k in range(p["pulses_per_leg"]):
                if self.check_stop():
                    return None
                rd = self.link.read_point(query_trip=False)
                if rd.ovp_flag:
                    ovp_raised = True
                    raise OvpTrip(f"status bit 4 set on pulse {k + 1}")
                n_comp += rd.compliance_flag
                if rd.compliance_flag and v_trip is None:
                    v_trip = amplitude_signed
                self.write_raw(rd, cycle, leg, "", abs(amplitude_signed), amplitude_signed, "", "pulse")
        finally:
            if ovp_raised:
                # Never let a BusError during cleanup swallow OvpTrip, and do
                # NOT re-enable the output after an OVP trip.
                for _step in (
                    lambda: self.link.set_clear_auto(False),
                    lambda: self.link.source(0.0),
                    lambda: self.link.set_output_off_mode("NORM"),
                    lambda: self.link.set_nplc(NPLC_DEFAULT),
                    lambda: self.link.set_source_delay(0.0),
                ):
                    try:
                        _step()
                    except Exception:
                        pass
            else:
                self.link.set_clear_auto(False)
                self.link.source(0.0)
                self.link.set_output_off_mode("NORM")
                self.link.set_nplc(NPLC_DEFAULT)
                self.link.set_source_delay(0.0)
                self.link.output(True)
        return v_trip, n_comp

    def soaked_read(self):
        """V read for t soak, then N_AVG_READ readings; returns (mean R,
        compliance flag) with R None if I is zero, or None on Stop. The
        flag is 1 when any of the readings was clamped by I cc: the read
        then happened at a lower bias than V read and R is not a V read
        value. The whole read is one retry unit."""
        p = self.p
        self.link.set_source_delay(0.0)
        self.link.source(p["v_read"])
        if wait_with_stop(p["t_soak"], self.stop_event, sleep=self.sleep):
            return None
        readings = []
        for _ in range(N_AVG_READ):
            rd = self.link.read_point(True)
            if rd.ovp_flag:
                raise OvpTrip("status bit 4 set during a read")
            readings.append(rd)
        v, i, flag, trip, stat, n = average_endurance_readings(readings)
        self.last_compliance_flag = flag
        return resistance_ohm(v, i), flag

    def run_cycle(self, cycle):
        p = self.p
        retried = 0
        leg_fn = self.pulse_leg if p["mode"] == MODE_PULSE else self.sweep_leg
        set_amp = p["pulse_set_v"] if p["mode"] == MODE_PULSE else p["v_set"]
        reset_amp = p["pulse_reset_v"] if p["mode"] == MODE_PULSE else p["v_reset"]
        results = {}
        for leg, amp, i_cc in (("set", +set_amp, p["i_cc_set"]), ("reset", -reset_amp, p["i_cc_reset"])):
            retries_before = self.retry_total
            res = self.with_retry(lambda: leg_fn(cycle, leg, amp, i_cc), f"{leg} leg cycle {cycle}")
            if self.retry_total != retries_before:
                retried = 1
            if res is None:
                return
            self.with_retry(lambda: self.link.source(0.0), "source 0 V")
            if wait_with_stop(RECOVERY_BETWEEN_LEGS_S, self.stop_event, sleep=self.sleep):
                return
            retries_before = self.retry_total
            read = self.with_retry(self.soaked_read, f"read after {leg} cycle {cycle}")
            if self.retry_total != retries_before:
                retried = 1
            if read is None and self.check_stop():
                return
            r, read_cc = read if read is not None else (None, 0)
            if read_cc:
                self.log(f"WARNING cycle {cycle}: the read after {leg.upper()} hit I cc "
                         f"({i_cc:g} A); R_{'LRS' if leg == 'set' else 'HRS'} was read below V read "
                         f"and is marked read_cc=1 in the summary.")
            results[leg] = (res, r, read_cc)
            self.with_retry(lambda: self.link.source(0.0), "source 0 V")
        (set_res, r_lrs, cc_lrs), (reset_res, r_hrs, cc_hrs) = results["set"], results["reset"]
        window = (r_hrs / r_lrs) if (r_hrs is not None and r_lrs not in (None, 0)) else None
        row = {"cycle": cycle, "t_s": self.t_s(), "R_LRS_ohm": r_lrs, "R_HRS_ohm": r_hrs, "window": window,
               "V_set_trip_V": set_res[0], "V_reset_trip_V": reset_res[0], "n_compliance_set": set_res[1],
               "n_compliance_reset": reset_res[1], "read_cc_LRS": cc_lrs, "read_cc_HRS": cc_hrs,
               "raw_saved": 1 if cycle in p["raw_cycles"] else 0, "retried": retried}
        self.summary_file.write_row([row[c] for c in SUMMARY_COLUMNS])
        self.post("row", "summary", row)


def average_endurance_readings(readings):
    n = len(readings)
    vs = [r.v for r in readings if r.v is not None and not (isinstance(r.v, float) and math.isnan(r.v))]
    is_ = [r.i for r in readings if r.i is not None and not (isinstance(r.i, float) and math.isnan(r.i))]
    v = sum(vs) / len(vs) if vs else None
    i = sum(is_) / len(is_) if is_ else None
    flag = max(r.compliance_flag for r in readings)
    trips = [r.trip_query for r in readings if r.trip_query is not None]
    trip = max(trips) if trips else None
    stat = 0
    for r in readings:
        stat |= int(r.stat)
    return v, i, flag, trip, stat, n


class EnduranceGUI(MemristorGuiBase):
    MODULE_TITLE = "Endurance"
    MODULE_KEY = "endurance"
    PROGRAM_VERSION = "1.5"

    def create_module_inputs(self, parent):
        frame = self.make_frame(parent, 'Cycle')
        r = 0
        self.add_combo(frame, r, "Mode", "mode", MODES, MODE_SWEEP, width=8, command=self._on_mode); r += 1
        self.add_entry(frame, r, "V set max (V)", "v_set", "5", "SET leg, applied positive"); r += 1
        self.add_entry(frame, r, "V reset max (V)", "v_reset", "5", "RESET leg, applied negative"); r += 1
        self.add_entry(frame, r, "Step (V)", "step_v", "0.1"); r += 1
        self.add_entry(frame, r, "Dwell (s)", "dwell_s", "0.1", "sweep legs"); r += 1
        self.add_entry(frame, r, "I cc SET (uA)", "i_cc_set_uA", "10"); r += 1
        self.add_entry(frame, r, "I cc RESET (uA)", "i_cc_reset_uA", "10"); r += 1
        self.add_entry(frame, r, "V read (V)", "v_read", "0.1", "bias used for every read; 0.1 V typical"); r += 1
        self.add_entry(frame, r, "t soak (s)", "t_soak", "60", "before each read"); r += 1
        self.add_entry(frame, r, "N cycles", "n_cycles", "100"); r += 1
        self.add_entry(frame, r, "Raw cycles", "raw_cycles", RAW_CYCLES_DEFAULT,
                       "cycle numbers, comma separated, e.g. 1,2,5,10,20,50,100", width=22); r += 1
        self.add_entry(frame, r, "n confirm", "n_confirm", "3", "points confirming a trip"); r += 1

        self.pulse_frame = self.make_frame(parent, 'Pulse mode (2400 Auto-Off trick)')
        r = 0
        self.add_wide_label(self.pulse_frame, LO_EARTH_WARNING, fg='#3A2A00', bg=self.CLR_WARN)
        self.add_check(self.pulse_frame, r, "LO terminal is earthed (mandatory for pulse mode)", "lo_earthed", False); r += 1
        self.add_entry(self.pulse_frame, r, "Pulse SET (V)", "pulse_set_v", "5"); r += 1
        self.add_entry(self.pulse_frame, r, "Pulse RESET (V)", "pulse_reset_v", "5", "positive number, applied negative"); r += 1
        self.add_entry(self.pulse_frame, r, "Pulses per leg", "pulses_per_leg", "1"); r += 1
        self.add_entry(self.pulse_frame, r, "Pulse width measured (s)", "pulse_width_s", "", "scope value, mandatory"); r += 1
        self.add_entry(self.pulse_frame, r, "Pulse delay (s)", "pulse_delay_s", f"{PULSE_DELAY_DEFAULT_S:g}", "pulse :READ? only"); r += 1
        self.add_entry(self.pulse_frame, r, "Pulse NPLC", "pulse_nplc", f"{PULSE_NPLC_DEFAULT:g}", "pulse :READ? only"); r += 1
        self.warn_label = Label(parent, text="", bg=self.CLR_BG_DARK, fg='#7A3B00', font=self.FONT_HINT,
                                wraplength=self.LEFT_PANEL_WIDTH - 60, justify='left', anchor='w')
        self.warn_label.pack(padx=20, fill='x')
        self._on_mode()

    def _on_mode(self):
        try:
            state = 'normal' if self.get_str("mode") == MODE_PULSE else 'disabled'

            def _walk(widget):
                for child in widget.winfo_children():
                    try:
                        child.configure(state=state)
                    except Exception:
                        pass
                    _walk(child)
            _walk(self.pulse_frame)
        except Exception:
            pass
        self.apply_field_states(PULSE_IGNORED_FIELDS, disabled_cycle_fields(self.get_str("mode")))
        self.refresh_estimate()

    def build_figure(self, fig):
        gs = fig.add_gridspec(2, 2)
        self.ax_r = fig.add_subplot(gs[0, 0])
        self.ax_w = fig.add_subplot(gs[1, 0])
        self.ax_iv = fig.add_subplot(gs[:, 1])
        self.summary_rows = []
        self.raw_rows = {}
        self.pulse_rows = []
        self._style_axes()

    def _style_axes(self):
        self.ax_r.set_title("Resistance vs. Cycle", fontweight='bold')
        self.ax_w.set_title("Window vs. Cycle", fontweight='bold')
        self.ax_iv.set_title("Pulse Current vs. Cycle" if (self.params or {}).get("mode") == MODE_PULSE
                             else "Current vs. Voltage", fontweight='bold')
        self.ax_r.set_xlabel("cycle")
        self.ax_r.set_ylabel("R (ohm)")
        self.ax_r.set_yscale("log")
        self.ax_r.grid(True, alpha=0.3, which='both')
        self.ax_w.set_xlabel("cycle")
        self.ax_w.set_ylabel("window R_HRS / R_LRS")
        self.ax_w.set_yscale("log")
        self.ax_w.grid(True, alpha=0.3, which='both')
        self.ax_iv.grid(True, alpha=0.3)
        if (self.params or {}).get("mode") == MODE_PULSE:
            self.ax_iv.set_xlabel("cycle")
            self.ax_iv.set_ylabel("pulse I (A)")
        else:
            self.ax_iv.set_xlabel("V (V)")
            self.ax_iv.set_ylabel("I (A)")

    def reset_plot(self):
        self.summary_rows = []
        self.raw_rows = {}
        self.pulse_rows = []
        self.redraw()

    def on_row(self, tag, row):
        if tag == "summary":
            self.summary_rows.append(row)
            self._draw_pending = True
        elif tag == "raw" and row.get("phase") == "sweep":
            self.raw_rows.setdefault(int(row["cycle"]), []).append(row)
            self._draw_pending = False   # redraw once per cycle (on the summary row)
        elif tag == "raw" and row.get("phase") == "pulse":
            self.pulse_rows.append(row)
            self._draw_pending = False

    def redraw(self):
        p = self.params or {}
        for ax in (self.ax_r, self.ax_w, self.ax_iv):
            ax.clear()
        self._style_axes()
        if self.summary_rows:
            cyc = [r["cycle"] for r in self.summary_rows]
            lrs = [r["R_LRS_ohm"] if r["R_LRS_ohm"] not in (None, "") else float('nan') for r in self.summary_rows]
            hrs = [r["R_HRS_ohm"] if r["R_HRS_ohm"] not in (None, "") else float('nan') for r in self.summary_rows]
            win = [r["window"] if r["window"] not in (None, "") else float('nan') for r in self.summary_rows]
            self.ax_r.plot(cyc, [abs(x) for x in lrs], 'o-', ms=3, lw=0.8, color=COLOUR_LRS, label="R LRS")
            self.ax_r.plot(cyc, [abs(x) for x in hrs], 's-', ms=3, lw=0.8, color=COLOUR_HRS, label="R HRS")
            for key, flag_key, colour in (("R_LRS_ohm", "read_cc_LRS", COLOUR_LRS), ("R_HRS_ohm", "read_cc_HRS", COLOUR_HRS)):
                clamped = [r for r in self.summary_rows if r.get(flag_key) and r[key] not in (None, "")]
                if clamped:
                    self.ax_r.plot([r["cycle"] for r in clamped], [abs(r[key]) for r in clamped], 'o', ms=7,
                                   mfc='none', color=colour, label="read hit I cc" if key == "R_LRS_ohm" else None)
            self.ax_r.legend(fontsize=8, loc='best')
            self.ax_w.plot(cyc, [abs(x) for x in win], 'o-', ms=3, lw=0.8, color=SEGMENT_COLOURS[2])
        if p.get("mode") == MODE_PULSE:
            if self.pulse_rows:
                for leg, colour in (("set", COLOUR_LRS), ("reset", COLOUR_HRS)):
                    rows = [r for r in self.pulse_rows if r["leg"] == leg]
                    if rows:
                        self.ax_iv.plot([r["cycle"] for r in rows], [r["I_A"] for r in rows], 'o', ms=3, color=colour, label=leg)
                self.ax_iv.legend(fontsize=8, loc='best')
        else:
            cycles = sorted(self.raw_rows)
            n = len(cycles)
            for k, c in enumerate(cycles):
                rows = self.raw_rows[c]
                shade = 0.25 + 0.75 * (k + 1) / max(1, n)
                colour = (0.30 * shade, 0.45 * shade, 0.69 * shade)
                self.ax_iv.plot([r["V_meas_V"] for r in rows], [r["I_A"] for r in rows], '-', lw=0.8, color=colour)
                hollow = [r for r in rows if r["compliance_flag"]]
                if hollow:
                    self.ax_iv.plot([r["V_meas_V"] for r in hollow], [r["I_A"] for r in hollow], 'o', ms=4, mfc='none', color=colour)
            if n:
                self.ax_iv.set_title(f"I-V, cycles {cycles[0]} to {cycles[-1]} (light = early)", fontsize=9)
        if p:
            self.figure.suptitle(ascii_text(
                f"{p['sample_name']} | endurance | {p['mode']} | Vset +{p['v_set']:g} V, Vreset -{p['v_reset']:g} V | "
                f"Icc {p['i_cc_set'] * 1e6:g}/{p['i_cc_reset'] * 1e6:g} uA | V read {p['v_read']:g} V"), fontsize=10)

    def estimate_run_time_s(self):
        mode = self.get_str("mode")
        step = self.get_float("step_v", "Step", 1e-6)
        v_set = self.get_float("v_set", "V set max", 1e-6)
        dwell = self.get_float("dwell_s", "Dwell", 0)
        t_soak = self.get_float("t_soak", "t soak", 0)
        n_cycles = self.get_int("n_cycles", "N cycles", 1)
        n_leg = len(half_leg(v_set, step)) + len(return_leg(v_set, step))
        pulses = self.get_int("pulses_per_leg", "Pulses per leg", 1) if mode == MODE_PULSE else 1
        pdelay = self.get_float("pulse_delay_s", "Pulse delay", 0) if mode == MODE_PULSE else 0
        pnplc = self.get_float("pulse_nplc", "Pulse NPLC", 0.01, 10) if mode == MODE_PULSE else 1
        per_cycle = cycle_time_estimate_s(n_leg, dwell, t_soak, N_AVG_READ, mode, pulses, pdelay, pnplc)
        return RST_SLEEP_S + SETTLE_S + n_cycles * per_cycle

    def collect_params(self):
        p = self.collect_common_params()
        p["mode"] = self.get_str("mode")
        p["v_set"] = self.get_float("v_set", "V set max", 1e-6)
        p["v_reset"] = self.get_float("v_reset", "V reset max", 1e-6)
        p["step_v"] = self.get_float("step_v", "Step", 1e-6)
        p["dwell_s"] = self.get_float("dwell_s", "Dwell", 0)
        p["i_cc_set"] = validate_i_cc(self.get_float("i_cc_set_uA", "I cc SET", 0) / 1e6, "I cc SET")
        p["i_cc_reset"] = validate_i_cc(self.get_float("i_cc_reset_uA", "I cc RESET", 0) / 1e6, "I cc RESET")
        p["v_read"] = self.get_float("v_read", "V read", 1e-6)
        p["t_soak"] = self.get_float("t_soak", "t soak", 0)
        p["n_cycles"] = self.get_int("n_cycles", "N cycles", 1)
        p["raw_cycles_text"] = self.get_str("raw_cycles")
        p["raw_cycles"] = parse_cycle_list(p["raw_cycles_text"])
        p["n_confirm"] = self.get_int("n_confirm", "n confirm", 0)
        p["lo_earthed"] = bool(self.vars["lo_earthed"].get())
        p["pulse_set_v"] = self.get_float("pulse_set_v", "Pulse SET", 1e-6)
        p["pulse_reset_v"] = self.get_float("pulse_reset_v", "Pulse RESET", 1e-6)
        p["pulses_per_leg"] = self.get_int("pulses_per_leg", "Pulses per leg", 1)
        p["pulse_width_s"] = self.get_float("pulse_width_s", "Pulse width measured", 0, allow_empty=True)
        p["pulse_delay_s"] = self.get_float("pulse_delay_s", "Pulse delay", 0)
        p["pulse_nplc"] = self.get_float("pulse_nplc", "Pulse NPLC", 0.01, 10)
        if p["step_v"] > min(p["v_set"], p["v_reset"]):
            raise ValueError("Step is larger than V set max or V reset max.")
        warnings = []
        amplitudes = [p["v_set"], p["v_reset"]]
        if p["mode"] == MODE_PULSE:
            if not p["lo_earthed"]:
                raise ValueError("Pulse mode is locked until the 'LO terminal is earthed' box is ticked "
                                 "(manual p. 13-10 shock warning).")
            if p["pulse_width_s"] is None:
                raise ValueError("Pulse mode needs the scope-measured pulse width (s) before Start.")
            amplitudes += [p["pulse_set_v"], p["pulse_reset_v"]]
        for v in amplitudes:
            ok, msg = check_vmax_against_protection(v, p["protection_v"])
            if not ok:
                raise ValueError(msg)
            if msg:
                warnings.append(msg)
        ok, msg = check_vmax_against_protection(p["v_read"], p["protection_v"], "V read")
        if not ok:
            raise ValueError(msg)
        if msg:
            warnings.append(msg)
        validate_k2400_envelope(p["v_set"], p["i_cc_set"], label="V set max")
        validate_k2400_envelope(p["v_reset"], p["i_cc_reset"], label="V reset max")
        validate_k2400_envelope(p["v_read"], max(p["i_cc_set"], p["i_cc_reset"]), label="V read")
        if p["mode"] == MODE_PULSE:
            validate_k2400_envelope(p["pulse_set_v"], p["i_cc_set"], label="Pulse SET")
            validate_k2400_envelope(p["pulse_reset_v"], p["i_cc_reset"], label="Pulse RESET")
        validate_k2400_run_envelope(amplitudes + [p["v_read"]], [p["i_cc_set"], p["i_cc_reset"]])
        writes = amplitudes[2:] if p["mode"] == MODE_PULSE else amplitudes
        warnings += read_bias_warnings(p["v_read"], writes)
        p["_warning"] = " ".join(warnings)
        p["_sample_block"] = self.sample_block(p)
        try:
            self.warn_label.config(text=p["_warning"])
        except Exception:
            pass
        return p

    def make_worker(self, params):
        timeout = max(VISA_TIMEOUT_MIN_S, 3 * (params["dwell_s"] + NPLC_DEFAULT * PLC_S + 0.5))
        link = K2400Link(params["visa_address"], timeout)
        worker = EnduranceWorker(params, link, self.stop_event, self.data_queue)
        worker.gui_version = self.PROGRAM_VERSION
        return worker

    def describe_params(self, p):
        return (f"{p['sample_name']} | {p['mode']} | Vset +{p['v_set']:g} V Vreset -{p['v_reset']:g} V | step {p['step_v']:g} V "
                f"dwell {p['dwell_s']:g} s | Icc {p['i_cc_set']:g}/{p['i_cc_reset']:g} A | V read {p['v_read']:g} V | "
                f"t soak {p['t_soak']:g} s | N {p['n_cycles']} | raw {p['raw_cycles_text']}")



def main():
    root = tk.Tk()
    EnduranceGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
