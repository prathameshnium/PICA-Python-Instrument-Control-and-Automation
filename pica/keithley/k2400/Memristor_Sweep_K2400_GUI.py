"""
Module: Memristor_Sweep_K2400_GUI.py
Purpose: Switching I-V sweep of a memristor pellet with current compliance
         on a Keithley 2400 (protocol "Memristor measurement modules for
         PICA" v1.1, Section 3, and addendum A1 of 13 Oct 2026).

v1.7 (15 Oct 2026) - greyed fields never read
  * Start checked V max +, V max - and both I cc whatever the shape, so a
    leftover value in a greyed field (e.g. V max - below the step on a
    unipolar + sweep) refused Start. Only the fields the shape uses are
    read now: the side a unipolar shape ignores takes the used side's V
    max and I cc (so a greyed value can no longer raise the source range,
    and unipolar - starts at its own compliance, not the greyed I cc +);
    ladder takes its largest entry as V max and one loop per entry. The
    step-larger-than-V-max refusal stays, on the used values only.
  * The mouse wheel no longer changes a dropdown (Never-exceed V, Shape
    ...) under the pointer (common block, all three modules).
v1.6 (15 Oct 2026) - PROT / RANG order by direction (fixes +824)
  * set_compliance() sends :SENS:CURR:PROT before :SENS:CURR:RANG when the
    compliance range goes up, and keeps the old RANG-first order (protocol
    A6) when it stays or goes down. The 2400 refuses a measure range above
    the present compliance range (manual p. 18-62, note 3; +824 "Cannot
    exceed compliance range", p. B-7), so the old order drew +824 at
    configure (after *RST the compliance is 105 uA) and on a compliance
    increase between the halves (1 mA + / 1 A -); that RANG command was
    ignored and AUTO ON followed, so the data were not affected. RANG
    first is still needed going down: compliance below 0.1 % of the
    present range is refused (p. 18-68). Same three commands and values;
    compliance, auto range, timing and columns unchanged. Seen in the 14
    Oct 2026 runs.
v1.5 (14 Oct 2026) - log instrument errors (K's note "Memristor Sweep
  (K2400): log instrument errors (v1.4 -> v1.5)" of 14 Oct 2026)
  * The 2400 error queue is drained with :SYST:ERR? (manual p. 18-109;
    at most 12 reads, oldest first) while the output is off or the source
    sits at 0 V: after configure (before the output goes on), after each
    compliance change between the halves, and at the end of the run once
    :OUTP OFF succeeded. Each entry is a console line "INSTRUMENT ERROR
    [<stage>]: <reply>" and an INSTR_ERROR event in the run log; an empty
    queue is one "INSTR_ERROR_QUEUE stage=... | empty" event.
    When the 5 % compliance read-back refuses the run, the queue is
    drained first (stage "configure refused" / "... refused") and the
    refusal is raised unchanged.
  * Before connecting, the 200 V source range with an I cc above 105 mA
    is logged as a warning (p. 6-10, 18-62; possible +826); run continues.
  * Log only: the SCPI writes, the data file and every refusal, retry and
    stop rule are unchanged. The queries never go through the retry rule:
    a failed query is one INSTR_ERROR_QUERY_FAILED event and nothing else.
v1.4 (13 Oct 2026) - addendum A1: pause between full loops (K's ruling)
  * New input "Pause between loops (s)", every shape (ladder: between
    entries), default 0 s which reproduces v1.3 exactly. After a loop's
    closing 0 V point the source stays at 0 V with the output on for the
    pause; bare delay, nothing is read or written (K: "bare 0 V time
    delay between the full loops"). No pause after the last loop or after
    a ladder entry that stopped the ladder on a confirmed trip. [protocol]
    gains pause_between_loops_s=; the estimate adds (loops - 1) x pause;
    the status bar shows "pausing (n s left)"; Stop during a pause ends it
    at once; the pause clock runs on PC time across a bus gap. Columns
    unchanged.
v1.3 (12 Oct 2026) - round 2 (K's ruling of 12 Oct)
  * The data file holds data only: header, column row, data rows to the
    end of the file. RETRY, RECONNECT and END lines go to
    <sample>_<ts>_sweep_log.txt (ISO time and t_s= on every line, fsynced
    per line); the [protocol] block names it as log_file=. Sequence,
    timing and columns are unchanged.
v1.2 (12 Oct 2026) - UI round 1 (K's ruling of 12 Oct)
  * Fields the shape ignores are greyed and come back with their values:
    unipolar + greys V max - and I cc -, unipolar - greys V max + and
    I cc +, ladder greys V max +, V max - and Loops, and every shape but
    ladder greys the Ladder list.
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
v1.0 (11 Oct 2026) - first version
  * Shapes: bipolar (+ first / - first), unipolar (+ / -) and ladder; each
    loop starts and ends at 0 V, the turn voltage is measured once and the
    last outgoing point is exactly V max.
  * Compliance handling (protocol 3.4): after the first flagged point on an
    outgoing segment, n confirm further points are taken; when all are
    flagged the segment turns around from the present voltage and the rest
    of the loop is measured. Events: trip_first, trip_unconfirmed,
    trip_confirmed, trip_confirmed;turnaround; the file column event_code
    holds the integer code (0 none, 1 first, 2 unconfirmed, 3 confirmed,
    4 confirmed+turnaround, 5 ovp) so data rows stay numeric.
  * Separate I cc for the positive and the negative half (K's ruling B9).
  * compliance_flag = status bit 3 or 16 of every :READ?; trip_query =
    :SENS:CURR:PROT:TRIP? sent right after the point; status_bits raw.
  * Over-voltage protection (status bit 4) stops the run: reason=ovp_trip.
  * Bus errors (protocol 2.8): the failed point is retried after 1, 2, 5,
    10, 30, 60 s and then every 60 s, forever, with RETRY and RECONNECT
    lines (in the _log file since v1.3); Stop during a gap ends the run
    with reason=stop_button_during_retry.
  * Shutdown on every exit path: ramp to 0 V in steps no larger than the
    sweep step, output off, END line (in the _log file since v1.3),
    session closed.
  * Measurement only: no V set / V reset estimation here (analysis GUI).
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
# SWEEP MODULE (protocol Section 3)
# ===============================================================================

SHAPE_BIPOLAR_PLUS = "bipolar, + first"
SHAPE_BIPOLAR_MINUS = "bipolar, - first"
SHAPE_UNIPOLAR_PLUS = "unipolar +"
SHAPE_UNIPOLAR_MINUS = "unipolar -"
SHAPE_LADDER = "ladder"
SHAPES = (SHAPE_BIPOLAR_PLUS, SHAPE_BIPOLAR_MINUS, SHAPE_UNIPOLAR_PLUS,
          SHAPE_UNIPOLAR_MINUS, SHAPE_LADDER)
SHAPE_KEYS = {SHAPE_BIPOLAR_PLUS: "bipolar_plus_first", SHAPE_BIPOLAR_MINUS: "bipolar_minus_first",
              SHAPE_UNIPOLAR_PLUS: "unipolar_plus", SHAPE_UNIPOLAR_MINUS: "unipolar_minus",
              SHAPE_LADDER: "ladder"}

SHAPE_FIELDS = ("vmax_plus", "vmax_minus", "i_cc_plus_uA", "i_cc_minus_uA", "loops", "ladder")


def disabled_shape_fields(shape):
    """Sweep fields the current shape ignores (shown greyed)."""
    if shape == SHAPE_UNIPOLAR_PLUS:
        return {"vmax_minus", "i_cc_minus_uA", "ladder"}
    if shape == SHAPE_UNIPOLAR_MINUS:
        return {"vmax_plus", "i_cc_plus_uA", "ladder"}
    if shape == SHAPE_LADDER:
        return {"vmax_plus", "vmax_minus", "loops"}
    return {"ladder"}


SWEEP_COLUMNS = ("t_s", "loop", "segment", "vmax_V", "V_set_V", "V_meas_V", "I_A", "R_ohm",
                 "compliance_flag", "trip_query", "status_bits", "event_code", "phase")


def parse_ladder(text):
    """'5, 10, 20' -> [5.0, 10.0, 20.0]; commas, semicolons, spaces or new
    lines separate the entries; every entry must be a positive number."""
    if text is None:
        raise ValueError("Ladder list is empty.")
    tokens = str(text).replace(",", " ").replace(";", " ").split()
    if not tokens:
        raise ValueError("Ladder list is empty. Example: 5, 10, 20")
    values = []
    for tok in tokens:
        try:
            v = float(tok)
        except ValueError:
            raise ValueError(f"Ladder list: '{tok}' is not a number.")
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"Ladder list: '{tok}' must be a positive voltage.")
        values.append(v)
    return values


def build_loop(shape, vmax_plus, vmax_minus, step):
    """One loop as a list of segments (protocol 3.3, B2).

    Each segment is a dict: segment (1..4), sign (+1/-1), outgoing (bool),
    points (list of volts). The turn voltage is measured once and belongs
    to the outgoing segment; the 0 V at the half-loop boundary belongs to
    the return segment that ends there. Every loop starts and ends at 0 V.
    """
    vp = abs(float(vmax_plus))
    vm = abs(float(vmax_minus))

    def out(v):
        return half_leg(v, step)

    def ret(v):
        return return_leg(v, step)

    if shape in (SHAPE_BIPOLAR_PLUS, SHAPE_LADDER):
        return [dict(segment=1, sign=1, outgoing=True, points=out(vp)),
                dict(segment=2, sign=1, outgoing=False, points=ret(vp)),
                dict(segment=3, sign=-1, outgoing=True, points=out(-vm)[1:]),
                dict(segment=4, sign=-1, outgoing=False, points=ret(-vm))]
    if shape == SHAPE_BIPOLAR_MINUS:
        return [dict(segment=1, sign=-1, outgoing=True, points=out(-vm)),
                dict(segment=2, sign=-1, outgoing=False, points=ret(-vm)),
                dict(segment=3, sign=1, outgoing=True, points=out(vp)[1:]),
                dict(segment=4, sign=1, outgoing=False, points=ret(vp))]
    if shape == SHAPE_UNIPOLAR_PLUS:
        return [dict(segment=1, sign=1, outgoing=True, points=out(vp)),
                dict(segment=2, sign=1, outgoing=False, points=ret(vp))]
    if shape == SHAPE_UNIPOLAR_MINUS:
        return [dict(segment=1, sign=-1, outgoing=True, points=out(-vm)),
                dict(segment=2, sign=-1, outgoing=False, points=ret(-vm))]
    raise ValueError(f"Unknown shape '{shape}'.")


def loop_point_count(shape, vmax_plus, vmax_minus, step):
    return sum(len(s["points"]) for s in build_loop(shape, vmax_plus, vmax_minus, step))


def run_plan(shape, vmax_plus, vmax_minus, step, loops, ladder):
    """List of (loop_number, vmax_plus, vmax_minus) for the whole run."""
    if shape == SHAPE_LADDER:
        return [(k + 1, v, v) for k, v in enumerate(ladder)]
    return [(k + 1, vmax_plus, vmax_minus) for k in range(int(loops))]


# Error-queue logging (v1.5; manual 2400S-900-01 Rev. K). Log only.
K2400_ENVELOPE_LOW_I_MAX_A = 0.105   # 100 mA range spans 105 mA (p. 6-10, 18-62)
K2400_ERROR_QUEUE_MAX_READS = 12     # queue holds 10 (p. 18-109), plus overflow margin


def envelope_warning(source_range_v, i_cc_plus, i_cc_minus):
    """Warning text when the 200 V source range meets an I cc above 105 mA
    (measure_range_for() would then ask for the 1 A range, which the
    manual does not allow on that source range); None otherwise."""
    i_max = max(abs(float(i_cc_plus)), abs(float(i_cc_minus)))
    if float(source_range_v) == 200.0 and i_max > K2400_ENVELOPE_LOW_I_MAX_A:
        return (f"200 V source range with I cc {i_max:g} A: above 105 mA the 1 A measure range is not "
                f"allowed on this range (manual p. 6-10, 18-62); the 2400 may report error +826. "
                f"Run continues (the compliance read-back may still refuse it).")
    return None


def parse_error_reply(reply):
    """'+826,"Attempt to exceed power limit"' -> (826, 'Attempt to exceed
    power limit'); '0,"No error"' and '+000,...' give code 0; a reply
    without a leading integer gives (None, reply)."""
    text = str(reply).strip()
    head, _, rest = text.partition(",")
    try:
        code = int(head.strip())
    except ValueError:
        return None, text
    return code, rest.strip().strip('"')


def drain_error_queue(link):
    """:SYST:ERR? (the single-message form, safe on firmware C20) until
    code 0 or an unparseable reply, at most 12 reads. Returns the non-zero
    replies oldest first; an unparseable reply is kept as the last entry
    (so it is logged, not reported as an empty queue). Exceptions
    propagate to the caller."""
    entries = []
    for _ in range(K2400_ERROR_QUEUE_MAX_READS):
        reply = link.query(":SYST:ERR?")
        code, _ = parse_error_reply(reply)
        if code == 0:
            break
        entries.append(reply)
        if code is None:
            break
    return entries


class SweepWorker(WorkerBase):
    """Switching I-V sweep with current compliance (protocol Section 3)."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.pending_events = []    # error-queue lines held until the run log opens

    # -- instrument error queue (v1.5, log only) -----------------------------
    def log_error_queue(self, stage):
        """Drain the 2400 error queue and log it. Never raises and never
        goes through with_retry: a failed query is one log line, with no
        RETRY, no reconnect and no change to retry_total."""
        try:
            self._log_error_queue(stage)
        except Exception:
            pass            # logging must never end the run or break the shutdown

    def _log_error_queue(self, stage):
        events = []
        try:
            entries = drain_error_queue(self.link)
        except Exception as exc:
            self.log(f"Error-queue query failed [{stage}]: {exc}")
            events.append(f"INSTR_ERROR_QUERY_FAILED stage={header_value(stage)} | error={header_value(exc)}")
        else:
            for reply in entries:
                self.log(f"INSTRUMENT ERROR [{stage}]: {reply}")
                events.append(f"INSTR_ERROR stage={header_value(stage)} | reply={header_value(reply)}")
            if not entries:
                events.append(f"INSTR_ERROR_QUEUE stage={header_value(stage)} | empty")
        for text in events:
            try:
                if self.run_log is None:
                    self.pending_events.append(text)    # lost if the run log never opens; the console has it
                else:
                    self.log_event(text)
            except Exception:
                pass                                    # a log write must never end the run or the shutdown

    def startup(self, source_range_v, protection_v, i_cc, dwell_s, max_voltage_v=None):
        """WorkerBase.startup plus the 'after configure' drain while the
        output is still off. Copied here so the common block stays
        byte-identical in the three modules."""
        self.status(state="configuring")
        self.link.open()
        self.link.ramp_step_v = self.shutdown_step_v()
        idn = self.link.reset_and_identify()
        check_v = float(max_voltage_v) if max_voltage_v is not None else float(source_range_v)
        if is_low_voltage_k2400(idn) and check_v > K2400_HIGH_I_MAX_VOLTAGE_V:
            raise ConfigMismatch(
                f"planned voltage {check_v:g} V exceeds the 21 V maximum of "
                f"a Keithley 2401 / 2400-LV ({idn})")
        try:
            self.link.configure(
                source_range_v, protection_v, i_cc, dwell_s, NPLC_DEFAULT,
                terminals=self.p.get("terminals", TERMINAL_REAR),
                sense=self.p.get("sense", SENSE_2WIRE))
        except ConfigMismatch:
            self.log_error_queue("configure refused")     # output still off; the refusal is unchanged
            raise
        self.log_compliance()
        self.log_error_queue("after configure")
        self.link.source(0.0)
        self.link.output(True)
        return idn

    def shutdown(self, ramp_step_v):
        """WorkerBase.shutdown plus the 'end of run, output off' drain,
        sent only when :OUTP OFF succeeded, before the link is closed.
        Copied here for the same reason as startup()."""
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
        output_off = False
        try:
            self.link.output(False)
            output_off = True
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
        if output_off:
            self.log_error_queue("end of run, output off")
        try:
            self.link.close()
        except Exception:
            pass
        return "; ".join(problems)

    def shutdown_step_v(self):
        return self.p["step_v"]

    def protocol(self):
        p = self.p
        plan = run_plan(p["shape"], p["vmax_plus"], p["vmax_minus"], p["step_v"], p["loops"], p["ladder"])
        largest_v = max(max(a, b) for _, a, b in plan)
        source_range = source_range_for(largest_v)
        i_cc_minus_used = p["i_cc_plus"] if p["shape"] == SHAPE_UNIPOLAR_PLUS else p["i_cc_minus"]  # greyed there
        warning = envelope_warning(source_range, p["i_cc_plus"], i_cc_minus_used)
        if warning:
            self.log("WARNING: " + warning)
            self.pending_events.append(f"INSTR_ENVELOPE_WARNING stage=envelope | {header_value(warning)}")
        idn = self.startup(source_range, p["protection_v"], p["i_cc_plus"], p["dwell_s"],
                           max_voltage_v=largest_v)
        self.current_sign = 1
        self.link.i_cc = p["i_cc_plus"]
        pause_s = max(0.0, float(p.get("pause_s", 0.0)))   # addendum A1: between full loops, every shape

        ts = timestamp_for_name()
        path = run_file_path(p["folder"], p["stem"], "sweep", ts)
        log_path = run_log_path(p["folder"], p["stem"], "sweep_log", ts)
        blocks = [p["_sample_block"],
                  self.instrument_block_pairs(idn, source_range),
                  ("protocol", [("module", "sweep"), ("mode", SHAPE_KEYS[p["shape"]]),
                                ("Vmax_plus_V", f"{p['vmax_plus']:g}"), ("Vmax_minus_V", f"{p['vmax_minus']:g}"),
                                ("step_V", f"{p['step_v']:g}"), ("dwell_s", f"{p['dwell_s']:g}"),
                                ("loops", str(p["loops"])),
                                ("ladder_list_V", " ".join(f"{v:g}" for v in p["ladder"]) if p["ladder"] else ""),
                                ("pause_between_loops_s", f"{pause_s:g}"),
                                ("n_confirm", str(p["n_confirm"])), ("start_time", iso_now()),
                                ("log_file", os.path.basename(log_path))])]
        self.file = RunFile(path, "sweep", blocks, SWEEP_COLUMNS, self.gui_version)
        self.open_run_log(log_path, [self.file])
        for text in self.pending_events:    # call sites A and B, in their order
            self.log_event(text)
        self.pending_events = []
        self.status(file=path)

        total_points = sum(loop_point_count(p["shape"], a, b, p["step_v"]) for _, a, b in plan) + N_SETTLE_READINGS
        self.n_done = 0
        self.n_total = max(1, total_points)

        self.settle_readings(lambda rd: self.write_point(rd, 0, 0, None, 0.0, "", "settle"))
        if self.check_stop():
            return

        self.status(state="running")
        for k, (loop_no, vp, vm) in enumerate(plan):
            confirmed_in_loop = self.run_loop(loop_no, p["shape"], vp, vm)
            if self.check_stop():
                return
            if p["shape"] == SHAPE_LADDER and confirmed_in_loop:
                self.log(f"Ladder: confirmed trip in entry {loop_no} ({vp:g} V); later entries skipped.")
                break
            if pause_s > 0 and k < len(plan) - 1:          # A1.2: no pause after the last loop
                self.pause_between_loops(loop_no, pause_s)
                if self.check_stop():
                    return
                self.status(state="running")
        self.reason = "completed"

    # -- helpers ---------------------------------------------------------
    def instrument_block_pairs(self, idn, source_range):
        p = self.p
        pairs = [("idn", idn), ("address", p["visa_address"]), ("source_range_V", f"{source_range:g}"),
                 ("meas_range", "AUTO"), ("NPLC", f"{NPLC_DEFAULT:g}"), ("I_cc_A", f"{p['i_cc_plus']:g}"),
                 ("I_cc_minus_A", f"{p['i_cc_minus']:g}"),
                 ("V_protection_V", f"{protection_command_value(p['protection_v']):g}"),
                 ("terminals", p.get("terminals", TERMINAL_REAR).upper()),
                 ("sense", p.get("sense", SENSE_2WIRE).lower()), ("read_delay_s", f"{p['dwell_s']:g}"),
                 ("pacing_s", f"{PACING_S:g}"), ("rst_sleep_s", f"{RST_SLEEP_S:g}"), ("settle_s", f"{SETTLE_S:g}"),
                 ("n_settle", str(N_SETTLE_READINGS)), ("ramp_step_s", f"{RAMP_STEP_S:g}"),
                 ("compliance_flag", "STAT bit3 or bit16"), ("trip_query", ":SENS:CURR:PROT:TRIP?"),
                 ("event_code", EVENT_CODE_LEGEND)]
        return ("instrument", pairs)

    def write_point(self, rd, loop, segment, vmax, v_set, event, phase):
        row = {"t_s": self.t_s(), "loop": loop, "segment": segment, "vmax_V": vmax, "V_set_V": v_set,
               "V_meas_V": rd.v, "I_A": rd.i, "R_ohm": rd.r_ohm, "compliance_flag": rd.compliance_flag,
               "trip_query": rd.trip_query, "status_bits": rd.stat, "event": event,
               "event_code": event_code(event), "phase": phase}
        self.file.write_row([row[c] for c in SWEEP_COLUMNS])
        self.last_compliance_flag = rd.compliance_flag
        self.post("row", "sweep", row)
        self.n_done += 1
        self.status(progress=min(1.0, self.n_done / self.n_total))
        return row

    def ensure_compliance_for(self, sign):
        if sign == self.current_sign:
            return
        i_cc = self.p["i_cc_plus"] if sign > 0 else self.p["i_cc_minus"]
        try:
            self.with_retry(lambda: self.link.set_compliance(i_cc), f"compliance {i_cc:g} A")
        except ConfigMismatch:
            self.log_error_queue(f"compliance change to {i_cc:g} A refused")   # at 0 V; refusal unchanged
            raise
        self.log_compliance()
        self.log_error_queue(f"after compliance change to {i_cc:g} A")   # the source is at 0 V here
        self.current_sign = sign

    def measure(self, v):
        def op():
            self.link.source(v)
            return self.link.read_point(True)
        rd = self.with_retry(op, f"point {v:g} V")
        if rd.ovp_flag:
            self.write_point(rd, self._loop, self._segment, self._vmax, v, "ovp", "sweep")
            raise OvpTrip(f"status bit 4 set at {v:g} V")
        return rd

    def pause_between_loops(self, loop_no, pause_s):
        """Addendum A1 (K: bare 0 V delay between full loops): the source
        stays at 0 V with the output on for pause_s after loop loop_no;
        nothing is read or written. The clock runs on PC time, so a bus
        gap eats into it."""
        self.with_retry(lambda: self.link.source(0.0), "source 0 V for the pause")
        end = time.perf_counter() + float(pause_s)
        self.log(f"Loop {loop_no} done; pausing {pause_s:g} s at 0 V before the next loop.")
        while True:
            remaining = end - time.perf_counter()
            if remaining <= 0:
                return
            self.status(state=f"pausing ({max(0, int(math.ceil(remaining)))} s left)")
            if wait_with_stop(min(1.0, remaining), self.stop_event, sleep=self.sleep):
                return

    def run_loop(self, loop_no, shape, vp, vm):
        """Returns True if a compliance trip was confirmed in this loop."""
        segments = build_loop(shape, vp, vm, self.p["step_v"])
        confirmed = False
        pending_return_from = None
        for seg in segments:
            if self.check_stop():
                return confirmed
            self.ensure_compliance_for(seg["sign"])
            vmax = vp if seg["sign"] > 0 else vm
            self._loop, self._segment, self._vmax = loop_no, seg["segment"], vmax
            points = seg["points"]
            if not seg["outgoing"] and pending_return_from is not None:
                points = return_leg(pending_return_from, self.p["step_v"])
                pending_return_from = None
            tracker = TripTracker(self.p["n_confirm"]) if seg["outgoing"] else None
            for idx, v in enumerate(points):
                if self.check_stop():
                    return confirmed
                rd = self.measure(v)
                event = ""
                if tracker is not None:
                    event, turnaround = tracker.observe(rd.compliance_flag)
                    if idx == len(points) - 1 and not turnaround:
                        closing = tracker.close_segment()
                        if closing:
                            event = closing
                    if "trip_confirmed" in event:
                        confirmed = True
                    self.write_point(rd, loop_no, seg["segment"], vmax, v, event, "sweep")
                    if turnaround:
                        pending_return_from = v
                        self.log(f"Loop {loop_no} segment {seg['segment']}: compliance confirmed at {v:g} V, turning around.")
                        break
                else:
                    self.write_point(rd, loop_no, seg["segment"], vmax, v, event, "sweep")
        return confirmed


class SweepGUI(MemristorGuiBase):
    MODULE_TITLE = "Sweep"
    MODULE_KEY = "sweep"
    PROGRAM_VERSION = "1.7"

    def create_module_inputs(self, parent):
        frame = self.make_frame(parent, 'Sweep')
        r = 0
        self.add_combo(frame, r, "Shape", "shape", SHAPES, SHAPE_BIPOLAR_PLUS, width=18, command=self._on_shape); r += 1
        self.add_entry(frame, r, "V max + (V)", "vmax_plus", "5", "at or below never-exceed"); r += 1
        self.add_entry(frame, r, "V max - (V)", "vmax_minus", "5", "positive number, applied negative"); r += 1
        self.add_entry(frame, r, "Step (V)", "step_v", "0.1"); r += 1
        self.add_entry(frame, r, "Dwell (s)", "dwell_s", "0.1", ":SOUR:DEL, per point"); r += 1
        self.add_entry(frame, r, "I cc + (uA)", "i_cc_plus_uA", "10", "compliance, positive half"); r += 1
        self.add_entry(frame, r, "I cc - (uA)", "i_cc_minus_uA", "10", "compliance, negative half"); r += 1
        self.add_entry(frame, r, "Loops", "loops", "1", "full loops"); r += 1
        self.add_entry(frame, r, "Ladder list (V)", "ladder", "", "e.g. 5, 10, 20 (ladder shape only)", width=22); r += 1
        self.add_entry(frame, r, "Pause between loops (s)", "pause_s", "0",
                       "bare delay at 0 V, output on, between full loops (ladder: between entries)"); r += 1
        self.add_entry(frame, r, "n confirm", "n_confirm", "3", "points confirming a trip"); r += 1
        self.warn_label = self.add_wide_label(frame, "", fg='#7A3B00')
        self._on_shape()

    def _on_shape(self):
        self.apply_field_states(SHAPE_FIELDS, disabled_shape_fields(self.get_str("shape")))
        self.refresh_estimate()

    def build_figure(self, fig):
        self.ax_lin = fig.add_subplot(1, 2, 1)
        self.ax_log = fig.add_subplot(1, 2, 2)
        self.ax_lin.set_title("I vs. V (Linear)", fontsize=10.5, fontweight='bold', pad=8)
        self.ax_log.set_title("|I| vs. V (Log)", fontsize=10.5, fontweight='bold', pad=8)
        self.ax_lin.set_xlabel("V (V)")
        self.ax_lin.set_ylabel("I (A)")
        self.ax_log.set_xlabel("V (V)")
        self.ax_log.set_ylabel("|I| (A)")
        self.ax_log.set_yscale("log")
        self.ax_lin.grid(True, alpha=0.3)
        self.ax_log.grid(True, alpha=0.3, which='both')
        self.points = []

    def reset_plot(self):
        self.points = []
        self.redraw()

    def on_row(self, tag, row):
        if row.get("phase") != "sweep":
            return
        self.points.append(row)

    def redraw(self):
        from matplotlib.lines import Line2D
        p = self.params or {}
        for ax in (self.ax_lin, self.ax_log):
            ax.clear()
            ax.grid(True, alpha=0.3)
            ax.set_xlabel("V (V)")
        self.ax_lin.set_ylabel("I (A)")
        self.ax_log.set_ylabel("|I| (A)")
        self.ax_log.set_yscale("log")
        self.ax_lin.set_title("I vs. V (Linear)", fontsize=10.5, fontweight='bold', pad=8)
        self.ax_log.set_title("|I| vs. V (Log)", fontsize=10.5, fontweight='bold', pad=8)
        by_ls = {}
        loop_set = set()
        for r in self.points:
            lp = r["loop"]
            loop_set.add(lp)
            by_ls.setdefault((lp, r["segment"]), []).append(r)
        loops = sorted(loop_set)
        nan = float('nan')
        for seg in (1, 2, 3, 4):
            colour = SEGMENT_COLOURS[(seg - 1) % 4]
            lv, li, li_abs = [], [], []
            fv, fi, fi_abs = [], [], []
            hv, hi, hi_abs = [], [], []
            for loop in loops:
                rows = by_ls.get((loop, seg))
                if not rows:
                    continue
                if lv:
                    lv.append(nan)
                    li.append(nan)
                    li_abs.append(nan)
                for r in rows:
                    vv = r["V_meas_V"]
                    ii = r["I_A"]
                    ia = abs(ii) if ii else nan
                    lv.append(vv)
                    li.append(ii)
                    li_abs.append(ia)
                    if r["compliance_flag"]:
                        hv.append(vv)
                        hi.append(ii)
                        hi_abs.append(ia)
                    else:
                        fv.append(vv)
                        fi.append(ii)
                        fi_abs.append(ia)
            if lv:
                self.ax_lin.plot(lv, li, '-', color=colour, lw=1.0)
                self.ax_log.plot(lv, li_abs, '-', color=colour, lw=1.0)
            if fv:
                self.ax_lin.plot(fv, fi, 'o', ms=3, color=colour)
                self.ax_log.plot(fv, fi_abs, 'o', ms=3, color=colour)
            if hv:
                self.ax_lin.plot(hv, hi, 'o', ms=5, mfc='none', color=colour)
                self.ax_log.plot(hv, hi_abs, 'o', ms=5, mfc='none', color=colour)
        if p.get("i_cc_plus"):
            self.ax_lin.axhline(p["i_cc_plus"], ls='--', lw=0.8, color='#777777')
            self.ax_lin.axhline(-p["i_cc_minus"], ls='--', lw=0.8, color='#777777')
            self.ax_log.axhline(p["i_cc_plus"], ls='--', lw=0.8, color='#777777')
            if p["i_cc_minus"] != p["i_cc_plus"]:
                self.ax_log.axhline(p["i_cc_minus"], ls='--', lw=0.8, color='#777777')
        if loops:
            # One more column per 25 loops so many loops never outgrow the
            # axes; 'best' placement is O(lines) per redraw, so pin it once long.
            n = len(loops)
            seg1_colour = SEGMENT_COLOURS[0]
            handles = [
                Line2D([], [], color=seg1_colour, lw=1.0, label=f"loop {loop}")
                for loop in loops if (loop, 1) in by_ls
            ]
            leg = self.ax_lin.legend(handles=handles,
                                     fontsize=8 if n <= 10 else 7,
                                     loc='best' if n <= 10 else 'upper left',
                                     ncol=-(-n // 25), columnspacing=0.8,
                                     handlelength=1.2, handletextpad=0.4,
                                     labelspacing=0.2, borderpad=0.3, framealpha=0.7)
            leg.set_draggable(True)
        if p:
            self.figure.suptitle(ascii_text(
                f"{p['sample_name']} | sweep | {SHAPE_KEYS[p['shape']]} | Vmax +{p['vmax_plus']:g}/-{p['vmax_minus']:g} V | "
                f"Icc {p['i_cc_plus'] * 1e6:g}/{p['i_cc_minus'] * 1e6:g} uA"), fontsize=10)

    def _plan_from_inputs(self):
        shape = self.get_str("shape")
        """Only the fields the shape uses are read (greyed ones never block
        Start); the side a unipolar shape ignores takes the used side's
        value, and ladder takes its largest entry and one loop per entry."""
        step = self.get_float("step_v", "Step", 1e-6)
        if shape == SHAPE_LADDER:
            ladder = parse_ladder(self.get_str("ladder"))
            top = max(ladder) if ladder else step
            return shape, step, top, top, len(ladder), ladder
        vmax_plus = None if shape == SHAPE_UNIPOLAR_MINUS else self.get_float("vmax_plus", "V max +", 1e-6)
        vmax_minus = None if shape == SHAPE_UNIPOLAR_PLUS else self.get_float("vmax_minus", "V max -", 1e-6)
        vmax_plus = vmax_minus if vmax_plus is None else vmax_plus
        vmax_minus = vmax_plus if vmax_minus is None else vmax_minus
        loops = self.get_int("loops", "Loops", 1)
        return shape, step, vmax_plus, vmax_minus, loops, []

    def _pause_from_inputs(self, shape):
        """Addendum A1: bare 0 V pause between full loops, every shape."""
        return self.get_float("pause_s", "Pause between loops", 0)

    def estimate_run_time_s(self):
        shape, step, vp, vm, loops, ladder = self._plan_from_inputs()
        dwell = self.get_float("dwell_s", "Dwell", 0)
        pause_s = self._pause_from_inputs(shape)
        plan = run_plan(shape, vp, vm, step, loops, ladder)
        n = sum(loop_point_count(shape, a, b, step) for _, a, b in plan)
        return sweep_time_estimate_s(n, dwell) + SETTLE_S + RST_SLEEP_S + max(0, len(plan) - 1) * pause_s

    def collect_params(self):
        p = self.collect_common_params()
        shape, step, vp, vm, loops, ladder = self._plan_from_inputs()
        p.update(shape=shape, step_v=step, vmax_plus=vp, vmax_minus=vm, loops=loops, ladder=ladder)
        p["pause_s"] = self._pause_from_inputs(shape)
        p["dwell_s"] = self.get_float("dwell_s", "Dwell", 0)
        # a greyed I cc is not read: the unused side takes the used side's value
        # (unipolar - also starts with its own compliance, not the greyed I cc +)
        if shape != SHAPE_UNIPOLAR_MINUS:
            p["i_cc_plus"] = validate_i_cc(self.get_float("i_cc_plus_uA", "I cc +", 0) / 1e6, "I cc +")
        if shape != SHAPE_UNIPOLAR_PLUS:
            p["i_cc_minus"] = validate_i_cc(self.get_float("i_cc_minus_uA", "I cc -", 0) / 1e6, "I cc -")
        p.setdefault("i_cc_plus", p.get("i_cc_minus"))
        p.setdefault("i_cc_minus", p["i_cc_plus"])
        p["n_confirm"] = self.get_int("n_confirm", "n confirm", 0)
        if shape == SHAPE_LADDER and not ladder:
            raise ValueError("Ladder shape needs a ladder list, e.g. 5, 10, 20.")
        warnings = []
        candidates = ladder if shape == SHAPE_LADDER else [vp, vm]
        for v in candidates:
            if step > v:
                raise ValueError(f"Step {step:g} V is larger than V max {v:g} V.")
            ok, msg = check_vmax_against_protection(v, p["protection_v"])
            if not ok:
                raise ValueError(msg)
            if msg:
                warnings.append(msg)
        if shape == SHAPE_LADDER:
            for v in ladder:
                validate_k2400_envelope(v, p["i_cc_plus"], label="Ladder V max")
                validate_k2400_envelope(v, p["i_cc_minus"], label="Ladder V max")
            validate_k2400_run_envelope(ladder, [p["i_cc_plus"], p["i_cc_minus"]])
        else:
            active_vs, active_is = [], []
            if shape != SHAPE_UNIPOLAR_MINUS:
                validate_k2400_envelope(vp, p["i_cc_plus"], label="V max +")
                active_vs.append(vp)
                active_is.append(p["i_cc_plus"])
            if shape != SHAPE_UNIPOLAR_PLUS:
                validate_k2400_envelope(vm, p["i_cc_minus"], label="V max -")
                active_vs.append(vm)
                active_is.append(p["i_cc_minus"])
            validate_k2400_run_envelope(active_vs, active_is)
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
        worker = SweepWorker(params, link, self.stop_event, self.data_queue)
        worker.gui_version = self.PROGRAM_VERSION
        return worker

    def describe_params(self, p):
        return (f"{p['sample_name']} | {SHAPE_KEYS[p['shape']]} | Vmax +{p['vmax_plus']:g}/-{p['vmax_minus']:g} V | "
                f"step {p['step_v']:g} V | dwell {p['dwell_s']:g} s | Icc {p['i_cc_plus']:g}/{p['i_cc_minus']:g} A | "
                f"loops {p['loops']} | ladder {p['ladder']} | pause {p.get('pause_s', 0):g} s | n_confirm {p['n_confirm']} | "
                f"protection {protection_command_value(p['protection_v']):g} V")


def main():
    root = tk.Tk()
    SweepGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
