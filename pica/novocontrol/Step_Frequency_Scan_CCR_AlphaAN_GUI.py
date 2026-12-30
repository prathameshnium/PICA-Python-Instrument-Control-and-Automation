"""
Module: Step_Frequency_Scan_CCR_AlphaAN_GUI.py
Purpose: Temperature-STEPPED dielectric scan on the CCR (GitHub Issue #53 T):
         at each temperature setpoint the sample is stabilised, then a full
         frequency sweep runs.
         * Novocontrol Alpha-AN + ZG4 (frequency list, Zs' / Zs'')
         * Lake Shore Model 350 (sample T, Out 1 default, optional Out 2 -> 1)
         * Lake Shore Model 340 (optional, read only: Sensor A = cold head,
           B = sample stage, written into the main data file)
Status:  EXPERIMENTAL / UNTESTED, like every Alpha-AN
         port: not yet run on the hardware; the zone presets are the
         untested starting points of the other CCR modules.
Version: 1.1.9 (30 Dec 2026): heater settings and every heater change recorded in the metadata file; active PID in the diagnostics file
         1.1.8 (30 Dec 2026): warning when Out 1 is too weak for the target
         1.1.7 (30 Dec 2026): options to keep the heater power at a zone change and to match P and MOUT to the current limit
         1.1.6 (30 Dec 2026): current per heater range shown next to the power; heater facts from the manuals as comments
         1.1.5 (30 Dec 2026): zones can be changed during a run; Start and Stop always in view.
         1.1.4 (30 Dec 2026): Out 1 current limit shown and safely editable in the GUI.
         1.1.3 (30 Dec 2026): Safety Max 315 K and LS350 TLIMIT on by default.
         1.1.2 (30 Dec 2026): default Out 1 only (R5, P 30, I 10, MOUT 10 %);
         old presets kept. Simulated only.
         1.1.1 (30 Dec 2026): handover turns old heater off first, Start
         prepares first heater last, both-outputs checked. Simulated only.
         1.1 (28 Dec 2026): a reconnect to a silent Alpha has short time
         limits, and the safety cutoff and Stop are checked meanwhile; before,
         the heaters could be on for minutes without a check. Simulated Alpha only.
         1.0 (20 Dec 2026): LS340 dropout recovery, A/B + LS340_Dropout
         columns, diagnostics CSV and metadata JSON from the COMMON BLOCK
         (Issue #53 I, L, M) and the parameter API (Issue #53 X).
         Diagnostics CSV keeps the wide pre-port columns (step, target,
         phase, ramp goal / rate, heater watts, Freq / D / status) via the
         COMMON BLOCK extra-columns hook (20 Dec 2026).

Alpha-AN protocol (as Temprature_Scan_CCR_AlphaAN_GUI.py): EOI framing;
every set command acks "OK" and the ack is READ (sent as a query), MST and
*RST excepted; SRQ completion; *RST is followed by the rejoin wait
(RESET_SETTLE_S, then *IDN? retried until RESET_READY_TIMEOUT_S); ZG4 AC
ceiling checked for the whole list at Start; safe state on every exit.
DCV / DCE are never sent. Status 2 = valid; any other status discards the
point; status 6 (signal source disconnected) ends the run.

Lab analyzer (WinALPHA auto-detect, 22 Oct 2026):
  Analyzer   Novocontrol ALPHA, SN 284; ZG4 sample cell interface, SN 284-0
  *IDN?      ALPHA Analyzer, Novocontrol Technologies,
             6.25_200_40_284_ANB_16012009_G2
  Model      ANB = 20 MHz mainframe (AN) with dc bias option B
             (novocontrol.de/php/ana_alpha_main.php)
  DC bias    +/-40 V, 70 mA; not measured on this unit. Limits:
             Alpha-A User's Manual, Issue 7/2019 Rev. 3.5, p. 173

Built as a 100% standalone PICA module with zero shared-backend imports:
the LS350/LS340 backend is the CCR COMMON BLOCK (byte-identical in every
_CCR module, checked by tests/test_ccr_modules.py), the analyzer layer and
the window / instrument box / big-readout selector come from
novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py (v1.4), and the
setpoint logic is embedded from novocontrol/Step_Frequency_Scan_AlphaAN_GUI.py (v1.0-AlphaAN).

Run sequence:
  1. LS350 *IDN? verified, control input must read in kelvin with a valid
     reading; the LS340 is only try_connect()ed (a missing or dropped LS340
     never stops the run: its columns are NaN and LS340_Dropout = 1; the
     COMMON BLOCK recovery (device clear, *CLS, reopen) retries it) and,
     if asked, its heater is verified OFF (RANGE 0). No *RST to any Lake
     Shore.
  2. The Alpha-AN is opened through its adapter: identity checked BEFORE
     any setting is sent, then *RST (wait for the rejoin), MODE=IMP and
     ZREFMODE / ZLLCOR / ZSLCAL / FRS / DRS / ACV / MTM, each ack read.
  3. Files are opened before any heater is enabled, then the CCR COMMON
     BLOCK safe start: heaters off -> OUTMODE -> setpoints pinned at the
     present T -> PID / MOUT / RANGE of the starting zone.
  4. For every setpoint in the list (in the order typed, repeats allowed):
     a. Ramp rate: adaptive (|target - T| x step factor, Min / Max rate,
        first-step factor) or fixed; the low-T cap table always clamps
        every rate sent, including the approach rate.
     b. Two-stage approach: ramp to a pre-target Approach band (K) short of
        the setpoint, then at the slow Approach rate; "Always from below /
        above" makes the slow ramp enter from that side.
     c. Rolling-window stability: over the last Window (s) the LS350 sample
        T stays within +/- Tolerance and |dT/dt| <= Drift. Optional
        timeout (the sweep still runs, flagged in the log and summary).
     d. One full frequency sweep; the setpoint stays pinned.
     Every LS350 reading (stabilising and between sweep points) runs the
     CCR heater logic of T_Control_L350_L340_CCR_GUI.py: Output 1 only by
     default (R5, P 30, I 10, MOUT 10 % for compressor-on heating), or Output 2
     below the crossover with bumpless matched-power handover to Output 1 above
     it (outgoing heater off first) when a dual-heater preset is chosen, plus
     Out 1 auto-upshift, zone changes, MOUT ramp-down, HTRST? polling and the
     safety cutoff.
     A handover or range change restarts the stability window.
  5. Pause pins the setpoint where the ramp has it and stops the stability
     clock (logging goes on); Resume ramps on. Skip ends the current
     stabilisation without a sweep, or ends a running sweep early.
  6. After the last setpoint, on Stop, on an error or at the cutoff, both
     LS350 heaters are switched off and verified; the Alpha-AN is put in its safe
     state and the sessions are closed.

Stabilisation rule (opt-in improvement, off by default): "Also wait for a
steady heater output". The window test above is the step module's rule.
With it ticked, the active LS350 heater output must ALSO be flat over the
same window (|d(heater %)/dt| <= the limit, default 1 %/min). Reason: while
the PID integrator is still settling the control sensor can sit in band
and look flat, yet the heater power is still moving; the weakly coupled
sample (the 14 Dec 2026 cooldown gave tau ~450 s) then drifts on into the
sweep. A flat heater means power in = power out, i.e. the stage is at
steady state, not only the sensor. It costs extra wait, so it is opt-in.

Files (all in the chosen folder, one stamped name per run, never
overwritten; Issue #53 L and M):
  <sample>_<stamp>_CCR_Step.csv               MAIN data file: one row per
      LS350 reading, with T_Sample_LS350_K, the LS340 A / B columns under
      setpoint, phase, Measuring flag and, for rows taken during a sweep,
      Freq_Hz / dT_Read / Cp / D, then the CCR columns of every _CCR module:
      T_ColdHead_LS340A (K), T_SampleStage_LS340B (K), LS340_Dropout. The
      header line says it comes from a CCR module and gives the sensor
      mapping (ccr_header_line of the COMMON BLOCK).
  <sample>_<stamp>_CCR_Step_diagnostics.csv   every controller reading
      (CCRDiagnosticsFile of the COMMON BLOCK, as in the other _CCR
      modules): LS350 T, RDGST, setpoint, both heater outputs and ranges,
      LS340 A / B with RDGST, Cp of sweep rows, zone, handover, dropout
      flag and the events; then this module's extra columns (the COMMON
      BLOCK extra_columns hook): Step, Target_K, Phase, Ramp_Goal_K,
      Ramp_Rate_K_min, Heater1_W, Heater2_W, Freq_Hz, D, Analyzer_Status
      (NaN / blank on rows outside a sweep).
  <sample>_<stamp>_CCR_Step_metadata.json     (CCRRunMetadata) start / end
      time, program and PROGRAM_VERSION, PICA version, all run parameters,
      every *IDN?, the CCR sensor mapping, outcome; written at Start and
      finalised at the end.
  <sample>_<stamp>_CCR_Step_StabSummary.csv   one row per setpoint: rate,
      approach mode, stabilisation time, outcome.
  <sample>_<stamp>_CCR_Step_S<step>_<T>K_FreqScan_pica_format.dat and/or
  ..._FreqScan_windeta_format.txt   one per setpoint, the layouts of
      Step_Frequency_Scan_AlphaAN_GUI.py: PICA (# metadata + 20 columns,
      Frequency = f_actual first, T_set(K) last) and WinDETA Fscan
      (cp1252, CRLF, 11 columns: Freq, Eps', Eps'', Tan(Delta),
      Modulus', Modulus'', Zp', Zp'', Sig', Sig'', Phi).

Changes 22 Dec 2026 (not yet run on hardware):
  * Closing the window waits for the worker's own shutdown (heaters off).
  * The run ends when the LS350 turns an active heater range off by itself
    (TLIMIT, sensor over/under-range, ALL OFF key).
  * A handover during a pause keeps the held setpoint; the cutoff is also
    checked on the reading before each point and inside long delays.
"""

import csv
import ctypes
import math
import os
import queue
import runpy
import sys  # TerminalTee swaps sys.stdout / sys.stderr
import threading
import time
import tkinter as tk
from datetime import datetime
from multiprocessing import Process
from tkinter import Canvas, filedialog, messagebox, scrolledtext, ttk

import matplotlib as mpl
import matplotlib.gridspec as gridspec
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


# ===============================================================================
# BACKEND: NOVOCONTROL ALPHA-AN  (copied from
# novocontrol/Frequency_Scan_AlphaAN_GUI.py - keep the two in step)
# ===============================================================================
#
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


def freq_tag(freq_hz):
    """Frequency label for file names and the plot dropdown.

    int(f) collapsed sub-Hz and fractional frequencies (0.1 and 0.5 Hz both
    became "0"), interleaving two frequencies in one file. Integer
    frequencies keep their old form, so existing file names do not change.
    """
    f = float(freq_hz)
    return str(int(f)) if f.is_integer() else format(f, ".10g")

# After *RST the Alpha drops off the GPIB bus while it reinitializes (no
# listener: every write fails with VI_ERROR_NLISTENERS, NI-488.2's ENOL) and
# only answers again some seconds later. Seen on hardware 22 Oct 2026: a
# fixed 1 s sleep was too short and MODE=IMP failed. Commands are retried on
# "no listeners" and on timeout, until this deadline.
# Through 64-bit Keysight VISA (23 Oct 2026) the first *IDN? after *RST did
# not fail with "no listeners" but hung in viWrite for the whole 60 s session
# timeout (VI_ERROR_TMO). While waiting, each try therefore gets a short
# timeout of its own, and a timed-out try is followed by a device clear.
# On one PC (23 Oct 2026) the Alpha answered 1.4 s after *RST through the
# 32-bit NI-488.2 edition and 4.1 s through 64-bit VISA, so the first try
# waits RESET_SETTLE_S and the deadline is generous.
# A session opened just after a park (*RST) can meet the same wait, so
# connect retries *IDN? the same way for CONNECT_READY_TIMEOUT_S.
RESET_SETTLE_S = 2.0
RESET_READY_TIMEOUT_S = 60.0
RESET_RETRY_INTERVAL_S = 0.5
RESET_POLL_TIMEOUT_MS = 3000
CONNECT_READY_TIMEOUT_S = 15.0


class StopRequested(Exception):
    """Stop was pressed while the instruments were being connected or
    initialised. Raised by the stop-aware waits so the worker unwinds
    before a measurement is started."""

# VISA status codes, as pyvisa reports them in VisaIOError.error_code.
# NLISTENERS: no listener at that address; the write put no byte on the bus,
# so it is the one GPIB error that is always safe to retry.
# NCIC: the board is not Controller-In-Charge - typically left behind by
# WinALPHA / WinDETA; cleared by one Interface Clear on the board.
# TMO: the transfer did not complete in time; part of a command may have
# reached the device, so it is retried only after a device clear.
VI_ERROR_NLISTENERS = -1073807265
VI_ERROR_NCIC = -1073807264
VI_ERROR_TMO = -1073807339

# The Alpha's address on the BDS bus, as WinALPHA's auto-detect reports it
# ("Found device: Address: 10 - IDN string: ALPHA Analyzer, ..."). The
# Keysight E4991B shares that bus at 17.
DEFAULT_ALPHA_PAD = 10

EPS0_SI = 8.8541878128e-12   # F/m  - used for the geometric capacitance C0
EPS0_CM = 8.8541878128e-14   # F/cm - used only so sigma lands in S/cm

# Wire modes exposed by the ZG4 interface.
WIRE_MODES = ("2", "3", "4")


# WinDETA Tscan export: one file per fixed frequency, laid out exactly like
# data_file_for_ref/Sample_Tscan.TXT - title line, geometry line, fixed
# value(s) line, this column header, then T / eps' / eps'' / tan(delta) /
# phi rows. WinDETA writes the temperature in deg C and the file in cp1252
# with CRLF. Tan(Delta) and Phi [Deg] are spelt as in the GUI frequency
# scan's WINDETA_HEADER (user request, 27 Oct 2026). Never add lines to it.
WINDETA_TSCAN_HEADER = (" Temp. [°C]\t Eps'    \t Eps''   \t Tan(Delta)\t"
                        " Phi [Deg]")
KELVIN_OFFSET = 273.15

# Longest accepted 'Delay per Freq'. threading's wait() overflows on inf
# (OverflowError, which the worker would treat as a comm glitch and
# reconnect forever); an hour per point is already far beyond any use.
DELAY_MAX_S = 3600.0

# Characters Windows refuses in a file name (':' would even write the data
# into an NTFS alternate stream of a file named after the part before it).
WINDOWS_ILLEGAL_NAME_CHARS = '<>:"/\\|?*'


def _positive_finite(value):
    return math.isfinite(value) and value > 0


def check_save_target(folder, sample_name, save_windeta):
    """Folder and file-name checks, run at Start before any instrument is
    opened, so a bad name or a vanished folder never costs a RANGE 0 and
    an Alpha *RST (and never leaves half-created files behind)."""
    if not os.path.isdir(folder):
        raise ValueError(f"Destination folder not found: {folder}. "
                         "Browse to it again.")
    bad = sorted({c for c in sample_name
                  if c in WINDOWS_ILLEGAL_NAME_CHARS or ord(c) < 32})
    if bad:
        raise ValueError(f"Sample Name: {' '.join(repr(c) for c in bad)} "
                         "cannot be used in a file name.")
    if sample_name != sample_name.rstrip(" ."):
        raise ValueError("Sample Name: a file name cannot end with a dot "
                         "or a space.")
    if save_windeta:
        try:
            sample_name.encode("cp1252")
        except UnicodeEncodeError:
            raise ValueError(
                "Sample Name: contains a character the WinDETA file "
                "(cp1252) cannot store. Use plain letters, digits, - "
                "and _.") from None


def compute_c0(diameter_mm, thickness_mm):
    """Geometric (empty-cell) capacitance of a round-plate electrode, in F.

    A = pi * (D/2)^2 ;  C0 = eps0 * A / d
    """
    # 'nan <= 0' is False: isfinite keeps NaN/inf out of C0.
    if not (_positive_finite(diameter_mm) and _positive_finite(thickness_mm)):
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
    if not (_positive_finite(area_mm2) and _positive_finite(thickness_mm)):
        raise ValueError("Area and thickness must both be positive.")
    a_m2 = area_mm2 * 1e-6
    t_m = thickness_mm * 1e-3
    return EPS0_SI * a_m2 / t_m


def c0_from_params(params):
    """C0 from the geometry the user chose (validated, positive)."""
    if params["geometry_mode"] == "area":
        return compute_c0_from_area(params["area_mm2"],
                                    params["thickness_mm"])
    return compute_c0(params["diameter_mm"], params["thickness_mm"])


def calculate_eps(f_actual, zr, zi, c0):
    """eps' and eps'' from the series impedance Zs = zr + j*zi, as the
    frequency scan module (and WinDETA) computes them:

        eps* = 1 / (j * w * C0 * Zs)
    """
    omega = 2.0 * math.pi * f_actual
    omega_safe = omega if omega != 0 else 1e-20
    z_mag_sq = zr ** 2 + zi ** 2
    z_mag_sq_safe = z_mag_sq if z_mag_sq != 0 else 1e-20
    c0_safe = c0 if c0 != 0 else 1e-20
    denom = omega_safe * c0_safe * z_mag_sq_safe
    return -zi / denom, zr / denom


def loss_phase_cp_g(zr, zi, f_actual):
    """Loss tangent, phase, Cp and G from Zs = zr + j*zi, exactly as the
    GUI frequency scan computes them: (tan_delta, phi_deg, Cp, G).

        tan(delta) = eps''/eps' = -R/X     (WinDETA 'Tan(Delta)')
        phi        = atan2(X, R) in deg    (phase of Z, negative for a
                                            capacitor)
        Cp = B/w = -X / (w*|Z|^2)          parallel capacitance, F
        G  = R / |Z|^2                     parallel conductance, S

    Only tan_delta and phi go to the WinDETA Tscan file.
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


def windeta_tscan_header_lines(params, freq_hz, when):
    """The three header lines of a WinDETA Tscan export plus its column
    header (Sample_Tscan.TXT). The title is the sample name, dated like
    the frequency scan's WinDETA file. WinDETA records a diameter only, so
    an area is written as the round plate of the same area.
    """
    if params["geometry_mode"] == "area":
        diameter = 2.0 * math.sqrt(params["area_mm2"] / math.pi)
    else:
        diameter = params["diameter_mm"]
    date_str = f"{when.day:2d}.{when.month:02d}.{when.year}"
    time_str = f"{when.hour}:{when.minute:02d}"
    return [
        f"{params['sample_name']}, {date_str}, {time_str}",
        f"Diameter[mm] {diameter:.3e}  "
        f"Thickness[mm] {params['thickness_mm']:.3e}  "
        f"Spacer Capacity[pF] {0.0:.3e}  Spacer Area[mm^2] {0.0:.3e}",
        f"Fixed value(s) :  Freq. [Hz]={freq_hz:.3e}  "
        f"AC Volt  [Vrms]={params['acv']:.3e}",
        WINDETA_TSCAN_HEADER,
    ]


def windeta_tscan_row(temp_k, eps1, eps2, tan_d, phi_deg):
    """One WinDETA Tscan data row: T in deg C, then eps', eps'',
    tan(delta) and phi (deg)."""
    return "\t".join(f"{v:.5e}"
                     for v in (temp_k - KELVIN_OFFSET, eps1, eps2,
                               tan_d, phi_deg))


def dat_metadata_lines(params, c0_farads, freq_hz, when):
    """'#' comment rows for a PICA per-frequency file: what WinDETA keeps
    in its measurement definition (SAMPLE / START CONDITIONS / LIST /
    IMPEDANCE DEVICE sections of mes_def_Tscan.txt), so a file documents
    itself.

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
    wires = f"{params['wire_mode']} Wire"
    return [
        f"# Sample: {params['sample_name']} | "
        f"ACV: {params['acv']} Vrms | MTM: {params['mtm']} s | "
        f"FRS: {params['wire_mode']}-wire | "
        f"Fixed frequency: {freq_tag(freq_hz)} Hz",
        f"# Geometry: {size}, d = {params['thickness_mm']} mm, "
        f"C0 = {c0_farads:.5e} F",
        "# Last REF calibration: not recorded by PICA (Start never "
        "calibrates)",
        f"# Comment    : {params['sample_name']}",
        f"# Date       : {when.strftime('%d.%m.%Y %H:%M:%S')}",
        f"# Evaluation : {evaluation}",
        f"# Size       : {size}",
        f"# Thickness  = {params['thickness_mm']} mm",
        "# C-Spacer   = 0 pF, A-Spacer = 0 mm^2, edge compensation off",
        f"# AcV        = {params['acv']} Vrms (no DC bias)",
        f"# Frequency list : {len(freqs)} pts, {min(freqs):g} - "
        f"{max(freqs):g} Hz",
        f"# Temperature    : {params['temp_program']}",
        f"# Delay per freq : {params['delay']} s",
        f"# Analyzer       : Novocontrol Alpha-AN + ZG4 at "
        f"{params['lcr_visa']}",
        "# Reference Measurement                : Always, 3 auto "
        "capacitors max (ZREFMODE=-3)",
        "# Low capacity open calibration        : Off",
        "# Low impedance load short calibration : On (ZSLCAL=1)",
        "# Low loss reference capacitor corr.   : On (ZLLCOR=1)",
        f"# 4 Wire Front State                   : {wires}",
        "# Driven HI / LO Shield                : Off / Off (DRS=0 0)",
        f"# Integration time                     : {params['mtm']} s (MTM)",
    ]


def validate_output_settings(params):
    """Geometry and output-format checks, run before any instrument opens."""
    # A NaN geometry would make every eps NaN and silently empty every
    # WinDETA file; inf thickness gives C0 = 0 and garbage eps.
    if params["geometry_mode"] == "area":
        if not _positive_finite(params["area_mm2"]):
            raise ValueError("Electrode Area must be a positive number.")
    elif not _positive_finite(params["diameter_mm"]):
        raise ValueError("Electrode Diameter must be a positive number.")
    if not _positive_finite(params["thickness_mm"]):
        raise ValueError("Sample Thickness must be a positive number.")
    if not (params["save_pica"] or params["save_windeta"]):
        raise ValueError(
            "Tick at least one output format (PICA or WinDETA).")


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


def visa_error_code(exc):
    """The VISA status code carried by a pyvisa VisaIOError, else None."""
    code = getattr(exc, "error_code", None)
    return int(code) if code is not None else None


def gpib_board_of(visa_addr):
    """'GPIB0::10::INSTR' -> 0; 'GPIB::10' -> 0; None if not a GPIB address."""
    head = str(visa_addr).strip().upper().split("::", 1)[0]
    if not head.startswith("GPIB"):
        return None
    tail = head[4:]
    return int(tail) if tail.isdigit() else 0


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


def validate_alpha_parameters(frequencies, acv, mtm, wire_mode):
    """Reject anything unsafe BEFORE a single byte reaches the Alpha.

    The ZG4 AC ceiling is frequency-dependent, so the binding limit is the
    lowest ceiling over the whole frequency list. Raises ValueError.
    """
    if not frequencies:
        raise ValueError("Frequency list is empty.")
    for f in frequencies:
        if not (FREQ_HW_MIN <= f <= FREQ_HW_MAX):
            raise ValueError(
                f"Frequency {f} Hz is outside the Alpha-AN range "
                f"{FREQ_HW_MIN:g}-{FREQ_HW_MAX:g} Hz.")
    max_acv = min(acv_ceiling(f) for f in frequencies)
    if not (0.0 < acv <= max_acv):
        raise ValueError(
            f"AC voltage {acv} Vrms outside the 0 < V <= {max_acv} Vrms "
            f"safety limit (frequency-dependent ZG4 ceiling).")
    if not (MTM_MIN_S <= mtm <= MTM_MAX_S):
        raise ValueError(
            f"Integration time {mtm} s outside {MTM_MIN_S}-{MTM_MAX_S} s.")
    if wire_mode not in WIRE_MODES:
        raise ValueError(f"Wire mode must be one of {WIRE_MODES}.")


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
        self.rm = None
        # True between MST/ZRUNCAL and the corresponding SRQ. Tells the
        # shutdown path whether an MBK abort is actually needed.
        self._task_may_be_running = False
        # The GUI's stop_event while a worker connects/initialises: the
        # *RST rejoin and connect retry waits end early when it is set.
        self.stop_event = None
        # True from the *RST write until the Alpha answers *IDN? again. A
        # Stop during that wait leaves it True: the Alpha is then off the
        # bus, and close_instrument sends it nothing (see there).
        self._alpha_rebooting = False
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(f"VISA init failed: {e}")

    # --- connection ---------------------------------------------------

    def connect(self, visa_addr, allow_ifc=False):
        """Open the session and confirm we are talking to an Alpha with ZG4.

        allow_ifc defaults to False in CCR mode because LS350/LS340 share the
        same GPIB bus and asserting Interface Clear (IFC) resets every device
        on the bus. Pass allow_ifc=True only for an explicit pre-run bus
        recovery when no other instruments are active.
        """
        if not self.rm:
            raise ConnectionError("VISA Resource Manager unavailable.")

        inst = self.rm.open_resource(visa_addr)
        inst.timeout = 60000  # 60 s; a long MTM at low frequency is slow
        # The Alpha-AN terminates responses with EOI (plus an EOS byte) and
        # accepts commands on EOI only - it does NOT use a newline terminator.
        inst.read_termination = ""
        inst.write_termination = ""
        inst.send_end = True
        self.instrument = inst
        is_alpha = False

        try:
            try:
                idn = self._query_idn_until_answered(
                    CONNECT_READY_TIMEOUT_S, "while connecting").strip()
            except Exception as exc:
                # A board left not-CIC by another program (WinALPHA /
                # WinDETA) fails every transfer. Never assert IFC unless the
                # caller explicitly opted in (allow_ifc=True), because IFC
                # resets EVERY device on the shared CCR GPIB bus (LS350/LS340).
                if visa_error_code(exc) != VI_ERROR_NCIC:
                    raise
                board = gpib_board_of(visa_addr)
                # INTENDED (user rule, 23 Dec 2026): do not take the bus back automatically.
                # Interface Clear resets the GPIB interface of EVERY instrument on the bus
                # and could cut off a Lake Shore in the middle of a run. If WinDETA or
                # WinALPHA holds the bus, this error is the right outcome: close that
                # program and connect again.
                if not allow_ifc:
                    print(f"  WARN: GPIB board {board} is not "
                          f"Controller-In-Charge (VI_ERROR_NCIC). GPIB "
                          f"Interface Clear (IFC) is suppressed during CCR "
                          f"runs to protect other instruments on the bus "
                          f"(LS350/LS340). Close WinALPHA / WinDETA and any "
                          f"other GPIB program, then retry.")
                    raise ConnectionError(
                        f"GPIB board {board} is not Controller-In-Charge "
                        f"(VI_ERROR_NCIC); Interface Clear (IFC) was "
                        f"suppressed to protect other instruments on the "
                        f"bus (LS350/LS340). Close WinALPHA / WinDETA and "
                        f"any other GPIB program, then try again.") from exc
                print(f"  GPIB board {board} is not Controller-In-Charge "
                      f"(another GPIB program such as WinALPHA may have "
                      f"taken the bus). Reclaiming it with Interface "
                      f"Clear...")
                self.send_interface_clear(board, allow_ifc=True)
                try:
                    idn = self._query_idn_until_answered(
                        CONNECT_READY_TIMEOUT_S, "while connecting").strip()
                except Exception as exc2:
                    if visa_error_code(exc2) == VI_ERROR_NCIC:
                        raise ConnectionError(
                            f"GPIB board {board} is still not "
                            f"Controller-In-Charge after Interface Clear. "
                            f"Close WinALPHA / WinDETA and any other GPIB "
                            f"program, then try again.") from exc2
                    raise
            # The Alpha answered, so it is on the bus (not mid-*RST).
            self._alpha_rebooting = False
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

    def send_interface_clear(self, board, allow_ifc=False):
        """Assert IFC on a GPIB board and make it Controller-In-Charge.

        IFC resets the GPIB interface of EVERY device on the bus (including
        LS350/LS340) and can abort active transfers. In CCR mode it is
        suppressed unless the caller explicitly passes allow_ifc=True (never
        during an active run).
        """
        if not allow_ifc:
            print(f"  WARN: GPIB Interface Clear (IFC) on GPIB{board} is "
                  f"suppressed during CCR runs to protect other instruments "
                  f"on the bus (LS350/LS340).")
            raise ConnectionError(
                f"Interface Clear (IFC) on GPIB{board} is suppressed "
                f"(allow_ifc=False) to protect other instruments on the "
                f"bus (LS350/LS340).")
        if board is None:
            raise ConnectionError(
                "Interface Clear needs a GPIB address (GPIBn::...).")
        intfc = self.rm.open_resource(f"GPIB{board}::INTFC")
        try:
            intfc.send_ifc()
        finally:
            intfc.close()
        print(f"  Interface Clear sent on GPIB{board}.")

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

        While the Alpha reinitializes after *RST it is not a listener. Through
        NI-488.2 every write then fails at once with VI_ERROR_NLISTENERS,
        which put nothing on the bus. Through 64-bit Keysight VISA the write
        hangs until the session timeout instead (VI_ERROR_TMO). Both are
        retried: each try runs on a short timeout, a timed-out try is
        followed by a device clear (after *RST; while
        connecting only once the instrument has said it is the Alpha), and
        the session timeout is restored afterwards. Any other error is
        raised at once.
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
                    # The Alpha ends its ID text with a NUL (lab, 23 Oct and 28 Dec 2026);
                    # Python 3.10 cannot write that to a CSV file.
                    return idn.strip(" \t\r\n\x00\x10")
                except Exception as exc:
                    code = visa_error_code(exc)
                    if code not in (VI_ERROR_NLISTENERS, VI_ERROR_TMO):
                        raise
                    elapsed = time.monotonic() - start
                    kind = ("no listener" if code == VI_ERROR_NLISTENERS
                            else "timeout")
                    print(f"  Waiting for the Alpha {situation}: "
                          f"{elapsed:.1f} s, {kind}.")
                    if code == VI_ERROR_TMO and not getattr(
                            self, "_alpha_rebooting", False):
                        # Connecting: not known to be the Alpha yet, so no
                        # device clear until it has identified itself.
                        clear_due = True
                    elif code == VI_ERROR_TMO:
                        try:
                            inst.clear()
                        except Exception as clear_exc:
                            print(f"  Device clear failed: {clear_exc}")
                    if elapsed >= timeout_s:
                        raise ConnectionError(
                            f"The Alpha did not rejoin the GPIB bus within "
                            f"{timeout_s:.0f} s {situation}. Last error: "
                            f"{exc}") from exc
                self._pause(RESET_RETRY_INTERVAL_S)
        finally:
            try:
                inst.timeout = session_timeout
            except Exception as exc:     # must not hide the real error
                print(f"  Warning: session timeout not restored: {exc}")

    def _pause(self, seconds):
        """Stop-aware sleep for the connect and *RST waits.

        Without a stop_event it is a plain time.sleep. With one it waits on
        the event, which returns the moment Stop sets it, and then raises
        StopRequested so connect / initialise unwind at once. Never used on
        the shutdown path (close_instrument must finish after a Stop).
        """
        event = getattr(self, 'stop_event', None)
        if event is None:
            time.sleep(seconds)
        elif event.wait(seconds):
            raise StopRequested("Stop pressed while waiting for the Alpha.")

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
        # Set before the write: the Alpha may drop off the bus the moment
        # *RST lands. Cleared only once *IDN? is answered again, so a Stop
        # (StopRequested) out of the waits below leaves it True.
        self._alpha_rebooting = True
        try:
            inst.write("*RST")
        except Exception:
            # The *RST never went out: the Alpha is not resetting.
            self._alpha_rebooting = False
            raise
        start = time.monotonic()
        self._pause(RESET_SETTLE_S)
        self._query_idn_until_answered(timeout_s, "after *RST")
        self._alpha_rebooting = False
        print(f"  *RST complete; Alpha answering after "
              f"{time.monotonic() - start:.1f} s.")
        self._pause(1.0)
        self._exec("MODE=IMP")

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
        low-frequency timeout.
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
                if not (isinstance(exc, TimeoutError)
                        or visa_error_code(exc) == VI_ERROR_TMO):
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
            state = self.instrument.query("ZTSTAT?").strip(" \t\r\n\x00\x10")
        except Exception as e:
            state = f"ZTSTAT? failed: {e}"
        return state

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
        if getattr(self, "_alpha_rebooting", False):
            # Off the bus mid-*RST: each command could hang until the 60 s
            # session timeout. *RST already parks the generator.
            return
        if self._task_may_be_running:
            if self._exec_tolerant("MBK"):
                self._task_may_be_running = False
        for cmd in ("ACV=0", "ZCONSPL=0"):
            self._exec_tolerant(cmd)

    def release_for_reconnect(self):
        """Safe-state and drop the session WITHOUT *RST. Never raises.

        Used by the reconnect path: close_instrument()'s *RST takes the
        Alpha off the bus for seconds, and the reconnect would then talk
        to it 0.2 s later. initialize_instrument() sends its own *RST and
        waits for the Alpha to rejoin the bus.
        """
        inst = self.instrument
        if inst is None:
            return
        try:
            self.safe_state()
        except Exception as e:
            print(f"  Warning: safe-state before reconnect failed: {e}")
        try:
            inst.close()
        except Exception as e:
            print(f"  Warning closing VISA session: {e}")
        finally:
            self.instrument = None

    def close_instrument(self):
        """Safe-state, reset, release the session. Never leaves output live.

        If a Stop came during the *RST rejoin wait (_alpha_rebooting still
        True) the Alpha is off the bus: through 64-bit Keysight VISA every
        shutdown command (ACV=0, ZCONSPL=0, *RST, RSTH) would hang until
        the 60 s timeout. Nothing is sent then and only the session is
        closed. That is safe: the fresh *RST leaves the generator off, and
        this module never sends DCV/DCE, so no DC bias can be on.
        """
        print("--- [Backend] Closing Alpha-AN connection. ---")
        if not self.instrument:
            return
        if getattr(self, "_alpha_rebooting", False):
            print("  Alpha still resetting after *RST - closing the session "
                  "without shutdown commands (a fresh *RST leaves the "
                  "generator off)")
            try:
                self.instrument.close()
                print("  Alpha-AN connection closed.")
            except Exception as e:
                print(f"  Warning closing VISA session: {e}")
            finally:
                self.instrument = None
            return
        try:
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


class AlphaFatalStatusError(RuntimeError):
    """An Alpha status in STATUS_FATAL (hardware fault). Not a comm glitch:
    the run ends instead of reconnecting."""


# =============================================================================
# DIELECTRIC LAYER: ALPHA-AN ADAPTER, PER-FREQUENCY FILES, PANEL
# (the CCR GUI below talks to the analyzer only through AlphaDielectric)
# =============================================================================

ANALYZER_NAME = "Alpha-AN"
ANALYZER_LONG = "Novocontrol Alpha-AN + ZG4"

DEFAULT_FREQS = (
    "1000, 2000, 3000, 5000, 7000, 10000, 25000, 50000, "
    "70000, 90000, 100000, 120000, 150000, 170000, 200000, "
    "250000, 500000, 1000000, 1500000, 2000000"
)

# Same 19-column header as the other Alpha-AN / E4980A temperature scans.
DATA_HEADER = (
    "Temperature\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\t"
    "theta\tchi\tR(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\t"
    "Cp''\tCs''"
)


def parse_frequency_list(text):
    """Comma-separated Hz list -> sorted unique floats inside the Alpha span."""
    freqs = []
    for tok in str(text).replace("\n", " ").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            f = float(tok)
        except ValueError:
            raise ValueError(f'Frequencies: "{tok}" is not a number.') from None
        if not (FREQ_HW_MIN <= f <= FREQ_HW_MAX):
            raise ValueError(f"Frequency {f:g} Hz outside the Alpha-AN range "
                             f"({FREQ_HW_MIN:g} Hz - {FREQ_HW_MAX:g} Hz).")
        freqs.append(f)
    if not freqs:
        raise ValueError("Frequency list is empty.")
    return sorted(set(freqs))


def calculate_impedance_parameters(f, R, X):
    """The 18 derived columns from series R and X, exactly as the other
    Alpha-AN temperature scans compute them (legacy |Ls|, |Lp| convention).
    Order: Q, D, G, B, Cp, Lp, Cs, Ls, |Z|, theta(rad), chi, Rs,
    theta(deg), Rp, 1/|Z|, omega, Cp'', Cs''."""
    omega = 2 * math.pi * f
    omega_safe = omega if omega != 0 else 1e-20
    Z_mag = math.sqrt(R ** 2 + X ** 2)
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
    Ls = abs(X / omega_safe)
    Lp = abs(-1.0 / (omega_safe * B_safe))
    D = G_safe / B_safe
    D_safe = D if D != 0 else 1e-20
    Q = 1.0 / D_safe
    theta_rad = math.atan2(X, R)
    theta_deg = math.degrees(theta_rad)
    return [Q, D, G, B, Cp, Lp, Cs, Ls, Z_mag, theta_rad, X, R, theta_deg,
            Rp, 1.0 / Z_mag_safe, omega, G / omega_safe, D * Cs]


class DurableFiles:
    """The per-frequency files, opened for each row. No measured row is lost
    when the disk or a file is not available (CCRRowWriter, CCR COMMON BLOCK)."""

    def __init__(self):
        self.fh = CCRRowWriter()

    @staticmethod
    def _bytes(text, encoding, newline):
        """What open() with this encoding and newline would write."""
        eol = os.linesep if newline is None else newline or "\n"
        return text.replace("\n", eol).encode(encoding, "replace")

    def start(self, path, text, encoding='utf-8', newline=None):
        """A new file with this header; the next retry() creates it."""
        self.fh.headers[path] = self._bytes(text, encoding, newline)
        self.fh.write(b"", path)

    def keep_header(self, path):
        """The file holds only its header now: remember it for a RESCUED file."""
        with open(path, "rb") as fh:
            self.fh.headers[path] = fh.read()

    def write(self, path, text, encoding='utf-8', newline=None):
        """Returns a one-off warning string when buffering starts or ends."""
        self.fh.write(self._bytes(text, encoding, newline), path)
        return self.retry()

    def retry(self):
        """Write what is waiting; same warning rule as write()."""
        return self.fh.save()

    def close(self):
        """End of the run. -> where rows went that could not be written."""
        return self.fh.close()


# Per-setpoint sweep files of Step_Frequency_Scan_AlphaAN_GUI.py (copied;
# keep in step). PICA .dat: 20 columns, Frequency = f_actual first.
SWEEP_HEADER = (
    "Frequency\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\ttheta\tchi\t"
    "R(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\tCp''\tCs''\tT_set(K)"
)
# WinDETA Fscan column header. Order and names are FIXED - WinFIT parses it
# positionally (Zp before Sig, Tan(Delta) after Eps'', Phi last).
WINDETA_FSCAN_HEADER = (
    " Freq. [Hz]\t Eps'    \t Eps''   \t Tan(Delta)\t Modulus'  \t"
    " Modulus''  \t Zp' [Ohms]\t Zp'' [Ohms]\t Sig' [S/cm]\t Sig'' [S/cm]\t"
    " Phi [Deg]"
)


def impedance_to_dielectric(zr, zi, f_actual, c0):
    """One complex-impedance point -> (f, eps', eps'', M', M'', Zp', Zp'',
    sig', sig''), exactly as Step_Frequency_Scan_AlphaAN_GUI.py:
    eps' = -X/(w C0 |Z|^2), eps'' = R/(w C0 |Z|^2), M = 1/eps*,
    Zp' = |Z|^2/R, Zp'' = -|Z|^2/X, sig' = w eps0 eps'',
    sig'' = -w eps0 (eps' - 1) (eps0 in F/cm -> S/cm)."""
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
    sig2 = -omega * EPS0_CM * (eps1 - 1.0)
    zr_safe = zr if zr != 0 else 1e-20
    zi_safe = zi if zi != 0 else 1e-20
    zp1 = z_mag_sq / zr_safe
    zp2 = -z_mag_sq / zi_safe
    return (f_actual, eps1, eps2, m1, m2, zp1, zp2, sig1, sig2)


def windeta_fscan_row(row, extra):
    """WinDETA Fscan row (11 values, WINDETA_FSCAN_HEADER order) from
    impedance_to_dielectric's 9-tuple and loss_phase_cp_g's 4-tuple."""
    tan_d, phi_deg, _cp, _g = extra
    return tuple(row[:3]) + (tan_d,) + tuple(row[3:]) + (phi_deg,)


def windeta_fscan_header_lines(params, target_temp, when):
    """The three header lines of the WinDETA frequency-scan export."""
    date_str = f"{when.day:2d}.{when.month:02d}.{when.year}"
    time_str = f"{when.hour}:{when.minute:02d}"
    return [
        f"{params['sample_name']} {target_temp:.2f} K, {date_str}, {time_str}",
        f"Fixed value(s) :  AC Volt  [Vrms]={params['acv']:.4e}",
        WINDETA_FSCAN_HEADER,
    ]


def fscan_dat_metadata_lines(params, c0_farads, target_temp, when):
    """'#' comment rows of a PICA per-setpoint sweep file (ASCII only)."""
    freqs = [float(f) for f in params['frequencies']]
    if params["geometry_mode"] == "area":
        evaluation = "Area electrode"
        size = f"A = {params['area_mm2']} mm^2"
    else:
        evaluation = "Round plate electrode"
        size = f"D = {params['diameter_mm']} mm"
    wires = f"{params['wire_mode']} Wire"
    return [
        f"# Sample: {params['sample_name']} | T_set = {target_temp} K | "
        f"ACV: {params['acv']} Vrms | MTM: {params['mtm']} s | "
        f"Wire: {params['wire_mode']} | Instrument: Alpha-AN + ZG4",
        f"# Geometry: {size}, d = {params['thickness_mm']} mm, C0 = {c0_farads:.5e} F",
        "# Last REF calibration: not recorded by PICA (Start never calibrates)",
        f"# Comment    : {params['sample_name']} {target_temp:.2f} K",
        f"# Date       : {when.strftime('%d.%m.%Y %H:%M:%S')}",
        f"# Evaluation : {evaluation}",
        f"# Size       : {size}",
        f"# Thickness  = {params['thickness_mm']} mm",
        "# C-Spacer   = 0 pF, A-Spacer = 0 mm^2, edge compensation off",
        f"# AcV        = {params['acv']} Vrms (no DC bias)",
        f"# Frequency list : {len(freqs)} pts, {min(freqs):g} - {max(freqs):g} Hz",
        f"# Temperature    : setpoint {target_temp} K, held stable on the "
        "Lakeshore 350 (CCR dual heater) before the sweep",
        f"# Freq delay     : {params['delay']} s",
        f"# Analyzer       : Novocontrol Alpha-AN + ZG4 at {params['lcr_visa']}",
        "# Reference Measurement                : Always, 3 auto capacitors max (ZREFMODE=-3)",
        "# Low capacity open calibration        : Off",
        "# Low impedance load short calibration : On (ZSLCAL=1)",
        "# Low loss reference capacitor corr.   : On (ZLLCOR=1)",
        f"# 4 Wire Front State                   : {wires}",
        "# Driven HI / LO Shield                : Off / Off (DRS=0 0)",
        f"# Integration time                     : {params['mtm']} s (MTM)",
    ]


class _CCRAlphaBackend(AlphaAN_Backend):
    """AlphaAN_Backend with short time limits for a reconnect: a silent Alpha
    must not keep the worker away from Stop or, with the heaters on, from the
    safety cutoff. Kept outside AlphaAN_Backend; both are identical in all
    three CCR programs with the Alpha-AN."""

    CLEANUP_TIMEOUT_MS = 2000        # as AlphaDielectric.close()
    SETUP_TIMEOUT_MS = 5000          # per command, until a reconnect is complete
    SESSION_TIMEOUT_MS = 60000       # as AlphaAN_Backend.connect()
    CUTOFF_CHECK_INTERVAL_S = 3.0

    in_reconnect = False
    late_abort = False               # MBK unanswered and no device clear: its OK may still come
    cutoff_check = None              # called during the waits of a reconnect
    _last_cutoff_check = 0.0

    def abort_and_diagnose(self):
        inst = self.instrument
        cap_timeout(inst, self.CLEANUP_TIMEOUT_MS)
        state = "unavailable"
        try:
            state = super().abort_and_diagnose()
            return state
        finally:
            try:
                if "failed" in state:
                    inst.clear()     # a late answer must not pass for the next one
            except Exception as e:
                self.late_abort = True
                print(f"  Device clear after the abort failed: {e}")
            try:
                inst.timeout = self.SESSION_TIMEOUT_MS
            except Exception:
                pass

    def _query_idn_until_answered(self, timeout_s, situation):
        if self.in_reconnect and not self._alpha_rebooting:
            # New session to the Alpha of this run: drop an answer that is still
            # waiting from the old one, or every later answer is one too old.
            cap_timeout(self.instrument, self.CLEANUP_TIMEOUT_MS)
            try:
                self.instrument.clear()
            except Exception as e:
                print(f"  Device clear before *IDN? failed: {e}")
            self.instrument.timeout = self.SETUP_TIMEOUT_MS
        try:
            return super()._query_idn_until_answered(timeout_s, situation)
        finally:
            if self.in_reconnect:    # it has just restored the long timeout
                cap_timeout(self.instrument, self.SETUP_TIMEOUT_MS)

    def release_for_reconnect(self):
        """Generator off, then a device clear: an answer that came too late
        must not wait for the new session."""
        inst = self.instrument
        if inst is None:
            return
        cap_timeout(inst, self.CLEANUP_TIMEOUT_MS)
        self.safe_state()
        for step in (inst.clear, inst.close):
            try:
                step()
            except Exception as e:
                print(f"  Warning while the old session is dropped: {e}")
        self.instrument = None
        self._task_may_be_running = False      # *RST or a new session follows

    def close_instrument(self):
        if self.in_reconnect:
            cap_timeout(self.instrument, self.CLEANUP_TIMEOUT_MS)
        super().close_instrument()

    def _pause(self, seconds):
        super()._pause(seconds)
        if (self.in_reconnect and self.cutoff_check is not None
                and time.monotonic() - self._last_cutoff_check >= self.CUTOFF_CHECK_INTERVAL_S):
            self.cutoff_check()
            self._last_cutoff_check = time.monotonic()
            super()._pause(0.0)      # Stop pressed during a slow LS350 answer


class AlphaDielectric:
    """The Alpha-AN as the CCR GUIs use it: open, one point, reconnect,
    close, plus the per-frequency PICA (.dat) and WinDETA (.txt) files in
    the layout of Temprature_Scan_Passive_L340_AlphaAN_GUI.py."""

    NAME = ANALYZER_NAME
    ADDRESS_HINT = f"::{DEFAULT_ALPHA_PAD}::"
    OK_STATUS = STATUS_RESULT_VALID
    IDN_KEYS = ("ALPHA", "NOVOCONTROL")

    cutoff_check = None              # set by a worker with heaters while it reconnects

    def __init__(self, stop_event=None):
        self.backend = _CCRAlphaBackend()
        self.backend.stop_event = stop_event
        self.params = {}
        self.idn = ""
        self.c0 = None
        self.pica_paths = {}
        self.windeta_paths = {}
        self.files = DurableFiles()

    # -- identification (read only) --
    @classmethod
    def is_mine(cls, idn):
        up = str(idn).upper()
        return any(k in up for k in cls.IDN_KEYS)

    @staticmethod
    def identify(rm, addresses, timeout_ms=PROBE_IDN_TIMEOUT_MS, allow_ifc=False,
                 priority_hints=None, on_result=None, required_matchers=None):
        """*IDN? with EOI-only framing (the Alpha has no newline terminator;
        the Lakeshores assert EOI on their replies), skipping ASRL, ::INTFC,
        ::BACKPLANE, and secondary GPIB addresses.
        In CCR mode allow_ifc defaults to False so IFC is never asserted on
        the shared GPIB bus (LS350/LS340) unless explicitly requested."""
        out = {}
        cleared = set()
        warned = set()
        ordered = _order_probe_addresses(addresses, priority_hints)
        total = len(ordered)
        matchers = dict(required_matchers or {})
        matched_slots = set()

        def _idn(addr):
            with rm.open_resource(addr) as dev:
                dev.timeout = timeout_ms
                dev.read_termination = ""
                dev.write_termination = ""
                dev.send_end = True
                return dev.query("*IDN?").strip(" \t\r\n\x00\x10")

        for idx, addr in enumerate(ordered, 1):
            reply = "[no reply]"
            try:
                raw = _idn(addr)
                reply = raw if raw else "[no reply]"
            except Exception as e:
                board = gpib_board_of(addr)
                if visa_error_code(e) == VI_ERROR_NCIC and board is not None:
                    if allow_ifc and board not in cleared:
                        cleared.add(board)
                        try:
                            intfc = rm.open_resource(f"GPIB{board}::INTFC")
                            try: intfc.send_ifc()
                            finally: intfc.close()
                            raw = _idn(addr)
                            reply = raw if raw else "[no reply]"
                        except Exception as e2:
                            reply = _no_reply_text(e2)
                    elif not allow_ifc:
                        if board not in warned:
                            warned.add(board)
                            print(f"  WARN: GPIB board {board} is not Controller-In-Charge (VI_ERROR_NCIC); Interface Clear (IFC) is suppressed to protect other instruments on the bus (LS350/LS340).")
                        reply = f"[no reply (GPIB{board} not Controller-In-Charge; IFC suppressed to protect LS350/LS340)]"
                    else:
                        reply = _no_reply_text(e)
                else:
                    reply = _no_reply_text(e)
            out[addr] = reply
            matched_slot = None
            if reply and not reply.startswith("[no reply"):
                for slot, fn in matchers.items():
                    if slot in matched_slots: continue
                    try:
                        if fn(reply):
                            matched_slots.add(slot); matched_slot = slot; break
                    except Exception: continue
            if on_result is not None:
                try: on_result(idx, total, addr, reply, matched_slot)
                except Exception: pass
            if matchers and len(matched_slots) >= len(matchers):
                break
        return out

    @classmethod
    def probe(cls, rm, addr):
        """Read-only check: *IDN? + INTTYP? through connect(), then the
        session is dropped WITHOUT the shutdown sequence (nothing was set)."""
        b = AlphaAN_Backend()
        # Never assert GPIB IFC on the shared CCR bus during probe.
        idn, code = b.connect(addr, allow_ifc=False)
        try:
            b.instrument.close()
        except Exception:
            pass
        b.instrument = None
        return f"{idn.strip()} (ZG4 code {code})"

    # -- run --
    def open(self, params):
        """Validate, connect (*IDN? + ZG4 check), *RST, MODE=IMP, settings."""
        validate_alpha_parameters(params['frequencies'], params['acv'],
                                  params['mtm'], params['wire_mode'])
        self.params = params
        self.c0 = c0_from_params(params)
        # Never assert GPIB IFC on the shared CCR bus (LS350/LS340).
        self._late_answer = True      # until every command was answered
        idn, _code = self.backend.connect(params['lcr_visa'], allow_ifc=False)
        self.backend.initialize_instrument(params)
        self._late_answer = False
        self.idn = idn.strip()
        return self.idn

    def pre_point_wait_s(self):
        return float(self.params.get('delay', 0.0))

    def measure(self, freq):
        """-> (Zs', Zs'', status, f_actual). Status 6 ends the run."""
        if self._link_lost:
            # A reconnect failed part way: the session may answer, but with the
            # settings of a reset Alpha. No point until all are set again.
            raise ConnectionError("the Alpha-AN is not set up again after a lost link")
        try:
            R, X, f_act, status, _ref = self.backend.measure_point(freq)
        except Exception as e:
            if type(e).__name__ != "StopRequested":
                self._late_answer = True
            raise
        if status in STATUS_FATAL:
            raise AlphaFatalStatusError(
                f"Alpha-AN status {status} at {freq:.6g} Hz: "
                f"{status_message(status)}.")
        return R, X, int(status), float(f_act)

    @staticmethod
    def keeps_point(status):
        return status == STATUS_RESULT_VALID

    @staticmethod
    def describe_status(status):
        return f"status {status} ({status_message(status)})"

    def reconnect(self):
        # Never assert GPIB IFC mid-run: it resets EVERY instrument on the
        # bus, including LS350/LS340.
        self._link_lost = True        # until the Alpha is set up again
        backend, check = self.backend, self.cutoff_check
        stop = getattr(backend, "stop_event", None)

        def raise_on_stop():
            if stop is not None and stop.is_set():
                raise StopRequested("Stop pressed during a reconnect.")

        raise_on_stop()
        if backend.instrument is not None:
            backend.release_for_reconnect()
            raise_on_stop()
            if check is not None:
                check()
            raise_on_stop()
        backend.in_reconnect, backend.cutoff_check = True, check
        backend._last_cutoff_check = time.monotonic()
        try:
            backend.connect(self.params['lcr_visa'], allow_ifc=False)
            backend.initialize_instrument(self.params)
        except Exception as e:
            # Stop and the safety cutoff come out of the waits: nothing is unread.
            if not {"StopRequested", "RunGuardError"} & {k.__name__ for k in type(e).__mro__}:
                if getattr(backend, "_alpha_rebooting", False):
                    # Silent after *RST: only closes the session, so that
                    # close() asks the Alpha once more on a new one.
                    backend.close_instrument()
                    backend._alpha_rebooting = False
                else:
                    # Half set up. The answer to the command that failed may
                    # still come: close() must not take it for its ACV=0.
                    backend.release_for_reconnect()
            raise
        finally:
            backend.in_reconnect, backend.cutoff_check = False, None
        backend.instrument.timeout = backend.SESSION_TIMEOUT_MS
        self._link_lost = self._late_answer = backend.late_abort = False

    # A reconnect dropped the session and did not get a new one: the generator
    # may still be on, and close() has no session to switch it off with.
    _link_lost = False
    # A command failed and its answer may still come: close() drops it first,
    # or a late "OK" could pass for the answer to ACV=0.
    _late_answer = False

    def close(self):
        """-> list of shutdown problems (empty = none known).

        A live Alpha acknowledges ACV=0 at once, so it is asked first, with a
        short timeout: close_instrument() alone would wait 60 s per command
        on a dead bus. If ACV=0 cannot be confirmed OK, returns a non-empty
        problem list (never silent []) and sets bus_dead iff clear() also failed
        and nothing was answered."""
        self.bus_dead = False
        inst = self.backend.instrument
        if inst is None and self._link_lost:
            problems = off_on_fresh_session(self.backend.rm, self.off_again(), time.sleep)
            if not problems:
                self._link_lost = False
                return []
            # Opened, but took neither a device clear nor a command.
            self.bus_dead = ("device clear failed" in problems[0]
                             and "OFF read-back failed" in problems[-1])
            return ["Alpha-AN generator OFF (ACV=0) not confirmed after a lost link: "
                    + "; ".join(problems)]
        if inst is not None and not getattr(self.backend, "_alpha_rebooting", False):
            def _is_ok(reply):
                return str(reply).strip(" \t\r\n\x00\x10") == "OK"

            cap_timeout(inst, 2000)
            clear_tried = False
            clear_failed = False

            def _try_clear():
                nonlocal clear_tried, clear_failed
                if clear_tried:
                    return
                clear_tried = True
                cap_timeout(inst, DEAD_BUS_TIMEOUT_MS)
                try:
                    inst.clear()
                except Exception:
                    clear_failed = True

            if self._late_answer or getattr(self.backend, "late_abort", False) is True:
                # Not _try_clear(): that one is still needed if MBK is late too.
                try:
                    inst.clear()
                except Exception:
                    clear_tried = clear_failed = True
                    cap_timeout(inst, DEAD_BUS_TIMEOUT_MS)
            acv_ok = replied = False
            if getattr(self.backend, "_task_may_be_running", False):
                try:
                    inst.query("MBK")
                    replied = True
                except Exception:
                    _try_clear()

            acv_err = None
            for attempt in (1, 2):
                try:
                    rep = inst.query("ACV=0")
                    replied = True
                    if _is_ok(rep) and not clear_failed:
                        acv_ok = True
                        break
                    acv_err = (f"unexpected reply {rep!r}" if not _is_ok(rep)
                               else "the 'OK' may be an old answer")
                except Exception as e:
                    acv_err = e
                if attempt == 1 and not clear_tried:
                    _try_clear()
                else:
                    break

            if not acv_ok:
                self.bus_dead = clear_failed and not replied
                try:
                    inst.close()
                except Exception:
                    pass
                self.backend.instrument = None
                suffix = ", device clear failed" if clear_failed else ""
                return [f"Alpha-AN generator OFF (ACV=0) not confirmed{suffix}: {acv_err}"]
        try:
            self.backend.close_instrument()
        except Exception as e:
            print(f"  Alpha-AN close warning: {e}")
            return [f"Alpha-AN close warning: {e}"]
        self._link_lost = False
        return []

    def off_again(self):
        """Generator off once more, for last_resort_ifc()."""
        def ok(reply):
            return reply.strip(" \t\r\n\x00\x10") == "OK"
        return PrimaryOff(
            self.NAME, self.params.get('lcr_visa', ""), getattr(self, "bus_dead", False),
            checks=(("MBK", lambda _reply: True), ("ACV=0", ok), ("ZCONSPL=0", ok)),
            termination="")

    # -- files --
    def open_files(self, folder, base, freqs, params):
        """<base>-<f>Hz_pica_format.dat and/or <base>-<f>Hz_windeta_format.txt."""
        now = datetime.now()
        self.pica_paths = ({f: os.path.join(folder, f"{base}-{freq_tag(f)}Hz_pica_format.dat")
                            for f in freqs} if params['save_pica'] else {})
        self.windeta_paths = ({f: os.path.join(folder, f"{base}-{freq_tag(f)}Hz_windeta_format.txt")
                               for f in freqs} if params['save_windeta'] else {})
        for f, path in self.pica_paths.items():
            with open(path, 'w', encoding='utf-8') as fh:
                for line in dat_metadata_lines(params, self.c0, f, now):
                    fh.write(ascii_label(line) + "\n")
                fh.write(DATA_HEADER + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        # WinDETA exports are cp1252 + CRLF (the deg C sign is byte 0xB0).
        for f, path in self.windeta_paths.items():
            with open(path, 'w', encoding='cp1252', newline='\r\n') as fh:
                for line in windeta_tscan_header_lines(params, f, now):
                    fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        paths = list(self.pica_paths.values()) + list(self.windeta_paths.values())
        for path in paths:
            self.files.keep_header(path)
        return [os.path.basename(p) for p in paths]

    def write_point(self, f, temp, R, X, status, f_act):
        """PICA row (T + 18 columns, %.6E) and WinDETA row (T in deg C,
        eps', eps'', tan d, phi). Uses f_actual for the conversion."""
        warn = None
        if f in self.pica_paths:
            try:
                calc = calculate_impedance_parameters(f_act, R, X)
            except Exception:
                calc = [float('nan')] * 18
            row = "\t".join("{:.6E}".format(v) for v in [temp] + calc)
            warn = self.files.write(self.pica_paths[f], row + "\n") or warn
        if f in self.windeta_paths:
            eps1, eps2 = calculate_eps(f_act, R, X, self.c0)
            tan_d, phi_deg = loss_phase_cp_g(R, X, f_act)[:2]
            vals = (temp, eps1, eps2, tan_d, phi_deg)
            if all(math.isfinite(v) for v in vals):
                warn = self.files.write(self.windeta_paths[f], windeta_tscan_row(*vals) + "\n",
                                        encoding='cp1252', newline='\r\n') or warn
        return warn

    def flush(self):
        """End of the run. -> a console line or None."""
        return self.files.close()

    # -- per-setpoint sweep files (Step Frequency Scan CCR, Issue #53 T) --
    def open_sweep_files(self, folder, stem, target, params):
        """<stem>_FreqScan_pica_format.dat and/or <stem>_FreqScan_windeta_format.txt
        for one setpoint, as Step_Frequency_Scan_AlphaAN_GUI.py writes them."""
        now = datetime.now()
        self.sweep_paths = {}
        if params['save_pica']:
            path = os.path.join(folder, f"{stem}_FreqScan_pica_format.dat")
            lines = [ascii_label(line) for line in
                     fscan_dat_metadata_lines(params, self.c0, target, now)] + [SWEEP_HEADER]
            self.files.start(path, "\n".join(lines) + "\n")
            self.sweep_paths['pica'] = path
        if params['save_windeta']:
            path = os.path.join(folder, f"{stem}_FreqScan_windeta_format.txt")
            # WinDETA exports are cp1252 with CRLF, on any OS.
            self.files.start(path, "".join(
                line + "\n" for line in windeta_fscan_header_lines(params, target, now)),
                encoding='cp1252', newline='\r\n')
            self.sweep_paths['windeta'] = path
        return [os.path.basename(p) for p in self.sweep_paths.values()]

    def write_sweep_point(self, R, X, status, f_act, t_set):
        """PICA row (f_actual, 18 columns, T_set; %.6E) and WinDETA row (11
        columns, %.5e). Uses f_actual for the conversion."""
        warn = None
        if 'pica' in self.sweep_paths:
            try:
                calc = calculate_impedance_parameters(f_act, R, X)
            except Exception:
                calc = [float('nan')] * 18
            row = "\t".join("{:.6E}".format(v) for v in [f_act] + calc + [t_set])
            warn = self.files.write(self.sweep_paths['pica'], row + "\n") or warn
        if 'windeta' in self.sweep_paths:
            vals = windeta_fscan_row(impedance_to_dielectric(R, X, f_act, self.c0),
                                     loss_phase_cp_g(R, X, f_act))
            if all(math.isfinite(v) for v in vals):
                warn = self.files.write(self.sweep_paths['windeta'],
                                        "\t".join(f"{v:.5e}" for v in vals) + "\n",
                                        encoding='cp1252', newline='\r\n') or warn
        return warn


class AnalyzerPanel:
    """Alpha-AN settings box of the CCR dielectric GUIs."""

    ADAPTER = AlphaDielectric
    ANALYZER_NAME = ANALYZER_NAME
    # Window close waits this long for a worker still inside the Alpha
    # connect + *RST rejoin wait before exiting anyway.
    CLOSE_WAIT_S = 2 * CONNECT_READY_TIMEOUT_S + RESET_READY_TIMEOUT_S + 15.0

    def _create_analyzer_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='2. Sample & Alpha-AN Settings')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure((0, 1), weight=1)

        r0 = ttk.Frame(frame, style='Card.TFrame')
        r0.grid(row=0, column=0, columnspan=2, sticky='ew', padx=8, pady=3)
        ttk.Label(r0, text="Sample Name:").pack(side='left')
        self.entries["Sample Name"] = ttk.Entry(r0, font=self.FONT_BASE)
        self.entries["Sample Name"].insert(0, self.DEFAULT_SAMPLE)
        self.entries["Sample Name"].pack(side='left', fill='x', expand=True, padx=6)

        # MTM 0.5 s matches the lab's WinDETA definition; no DC bias field
        # (DCV / DCE are never sent).
        specs = [
            ("AC Voltage (Vrms)", "1.0", 1, 0),
            ("Integration Time (s)", "0.5", 1, 1),
            ("Delay per Freq (s)", "0", 2, 0),
            ("Thickness (mm)", "1.0", 3, 1),
        ]
        for label, default, row_i, col_i in specs:
            cell = ttk.Frame(frame, style='Card.TFrame')
            cell.grid(row=row_i, column=col_i, sticky='ew', padx=8, pady=2)
            ttk.Label(cell, text=f"{label}:").pack(side='left')
            e = ttk.Entry(cell, width=10, font=self.FONT_BASE, justify='center')
            e.insert(0, default)
            e.pack(side='right')
            self.entries[label] = e
            e.bind('<KeyRelease>', self._update_c0_label)

        cell = ttk.Frame(frame, style='Card.TFrame')
        cell.grid(row=2, column=1, sticky='ew', padx=8, pady=2)
        ttk.Label(cell, text="ZG4 wires:").pack(side='left')
        self.wire_cb = ttk.Combobox(cell, values=list(WIRE_MODES), state='readonly',
                                    font=self.FONT_BASE, width=4)
        self.wire_cb.set("2")
        self.wire_cb.pack(side='right')

        # Geometry: each mode keeps its own value (WinDETA: A in mm^2, D in mm).
        self.geom_mode_var = tk.StringVar(value="area")
        self._geom_values = {"area": "1.0", "diameter": "1.0"}
        cell = ttk.Frame(frame, style='Card.TFrame')
        cell.grid(row=3, column=0, sticky='ew', padx=8, pady=2)
        self.geom_mode_cb = ttk.Combobox(cell, values=["Area (mm2)", "Diameter (mm)"],
                                         state='readonly', font=self.FONT_BASE, width=13)
        self.geom_mode_cb.set("Area (mm2)")
        self.geom_mode_cb.pack(side='left')
        self.geom_mode_cb.bind('<<ComboboxSelected>>', lambda e: self._on_geom_mode_change())
        self.entries["Geometry"] = ttk.Entry(cell, width=8, font=self.FONT_BASE, justify='center')
        self.entries["Geometry"].insert(0, "1.0")
        self.entries["Geometry"].pack(side='right')
        self.entries["Geometry"].bind('<KeyRelease>', self._update_c0_label)

        r4 = ttk.Frame(frame, style='Card.TFrame')
        r4.grid(row=4, column=0, columnspan=2, sticky='ew', padx=8, pady=2)
        self.lbl_c0 = ttk.Label(r4, text="C0 = --", style='Muted.TLabel')
        self.lbl_c0.pack(side='left')
        self.fmt_pica_var = tk.BooleanVar(value=True)
        self.fmt_windeta_var = tk.BooleanVar(value=True)
        self.fmt_pica_chk = ttk.Checkbutton(r4, text="PICA (.dat)", variable=self.fmt_pica_var)
        self.fmt_pica_chk.pack(side='right', padx=(6, 0))
        self.fmt_windeta_chk = ttk.Checkbutton(r4, text="WinDETA (.txt)", variable=self.fmt_windeta_var)
        self.fmt_windeta_chk.pack(side='right', padx=(6, 0))

        ttk.Label(frame, text="Frequencies (Hz, comma-separated):",
                  style='Muted.TLabel').grid(row=5, column=0, columnspan=2, sticky='w', padx=8)
        self.freq_text = tk.Text(frame, font=self.FONT_SMALL, height=3, wrap='word',
                                 bg=self.CLR_CARD_BG, relief='solid', borderwidth=1)
        self.freq_text.insert('1.0', DEFAULT_FREQS)
        self.freq_text.grid(row=6, column=0, columnspan=2, sticky='ew', padx=8, pady=(0, 4))
        self._update_c0_label()

    def _geom_mode(self):
        return "diameter" if self.geom_mode_cb.get().startswith("Diameter") else "area"

    def _on_geom_mode_change(self):
        new_mode = self._geom_mode()
        if new_mode == self.geom_mode_var.get():
            return
        entry = self.entries["Geometry"]
        self._geom_values[self.geom_mode_var.get()] = entry.get()
        entry.delete(0, 'end')
        entry.insert(0, self._geom_values[new_mode])
        self.geom_mode_var.set(new_mode)
        self._update_c0_label()

    def _update_c0_label(self, _event=None):
        try:
            g = float(self.entries["Geometry"].get())
            t = float(self.entries["Thickness (mm)"].get())
            c0 = compute_c0_from_area(g, t) if self._geom_mode() == "area" else compute_c0(g, t)
            self.lbl_c0.config(text=f"C0 = {c0:.4e} F")
        except (ValueError, KeyError, ZeroDivisionError):
            self.lbl_c0.config(text="C0 = -- (check geometry)")

    def _analyzer_widgets(self):
        return [self.wire_cb, self.geom_mode_cb, self.fmt_pica_chk, self.fmt_windeta_chk]

    def _collect_analyzer_params(self):
        """-> params dict for AlphaDielectric (validated before any bus traffic)."""
        def num(key):
            text = self.entries[key].get().strip()
            try:
                v = float(text)
            except ValueError:
                raise ValueError(f'{key}: "{text}" is not a number.') from None
            if not math.isfinite(v):
                raise ValueError(f'{key}: "{text}" is not a finite number.')
            return v

        freqs = parse_frequency_list(self.freq_text.get('1.0', 'end'))
        p = {
            'frequencies': freqs,
            'acv': num("AC Voltage (Vrms)"), 'mtm': num("Integration Time (s)"),
            'delay': num("Delay per Freq (s)"), 'wire_mode': self.wire_cb.get(),
            'geometry_mode': self._geom_mode(), 'thickness_mm': num("Thickness (mm)"),
            'save_pica': self.fmt_pica_var.get(), 'save_windeta': self.fmt_windeta_var.get(),
        }
        if p['geometry_mode'] == "area":
            p['area_mm2'] = num("Geometry")
        else:
            p['diameter_mm'] = num("Geometry")
        if not 0 <= p['delay'] <= DELAY_MAX_S:
            raise ValueError(f"Delay per Freq must be 0-{DELAY_MAX_S:.0f} s.")
        validate_alpha_parameters(freqs, p['acv'], p['mtm'], p['wire_mode'])
        validate_output_settings(p)
        return p

    def _analyzer_summary(self, p):
        geo = (f"A {p['area_mm2']} mm2" if p['geometry_mode'] == "area"
               else f"D {p['diameter_mm']} mm")
        return (f"Alpha-AN: ACV {p['acv']} Vrms, MTM {p['mtm']} s, {p['wire_mode']}-wire, "
                f"{geo}, d {p['thickness_mm']} mm, delay {p['delay']} s (no DC bias)")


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


# =============================================================================
# LAUNCH HELPERS & TOOLTIP
# =============================================================================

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


def fmt_or_nan(value, spec):
    return format(value, spec) if math.isfinite(value) else "NaN"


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


class RunGuardError(RuntimeError):
    """The LS350 side ends the run (never an analyzer miss: no retry)."""


class SafetyCutoffReached(RunGuardError):
    """The LS350 sample T reached the safety cutoff: the run ends, heaters off."""


class DielectricCCRBase(AnalyzerPanel):
    """Window, styles, instrument box, VISA scan / identify / check, plot
    frame and console shared by the CCR heating and cooling GUIs."""

    LEFT_PANEL_WIDTH = 600
    CONSOLE_MAX_LINES = 2000
    MAX_LS350_MISSES = 3
    HEATER_UNKNOWN = "HEATER STATE UNKNOWN: CHECK LS350"
    _heater_problems = ()         # set by the worker when RANGE 0 is not confirmed
    CLOSE_WAIT_TEXT = "CLOSING: WAITING FOR HEATERS OFF"
    FORCE_EXIT_QUESTION = ("The run is still shutting down. If you exit now the LS350 HEATERS "
                           "may stay ON.\n\nExit anyway? Then press ALL OFF on the LS350.")
    WAIT_CHECK_S = 5.0            # cutoff check interval inside a long delay

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_CARD_BG = '#F4EFEA'
    CLR_CONFIRMED_BG = '#E3F2E8'
    VISA_SCANNER_NEEDED = ("Novocontrol Alpha-AN", "Lakeshore 350", "Lakeshore 340")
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
    CLR_COOL_BLUE = '#3F6EA8'
    CLR_COOL_BANNER = '#CFE0F5'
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

    # Filled in by the subclass
    WINDOW_TITLE = ""
    HEADER_TEXT = ""
    HEADER_BADGE = ("", '#666666')
    INFO_LINES = ("", "")
    ACCENT = '#B85A4A'
    DEFAULT_SAMPLE = "CCR_Sample"

    def _init_common(self, root):
        self.root = root
        self.root.title(self.WINDOW_TITLE + " - 64-bit (VISA)")
        self.root.geometry("1580x950")
        self.root.minsize(1220, 740)
        try:
            self.root.state('zoomed')
        except tk.TclError:
            pass
        self.root.configure(bg=self.CLR_BG_DARK)

        self.is_running = False
        self.logo_image = None
        self.save_dir = ""
        self.resource_labels = {}
        self._user_picked = set()     # address comboboxes the user set by hand
        self._visa_busy = False
        self._addr_slot_widgets = {}
        self._confirmed_slots = set()
        self._idn_live_items = []
        self._idn_live_matches = {}
        self._scanned_resources = []
        self._idn_prev_picked = None
        self._plot_dirty = False
        self._closing_pending = False
        self._close_deadline = 0.0
        self._ui_ready = False
        self._applied_zones = None
        self._zone_applied_text = ""
        self._zone_refused = None         # (table as typed, reason)
        self._run_target_k = None
        self._last_zone_max_row = 1
        self.entries = {}
        self.frequencies = []

        self.stop_event = threading.Event()
        self.cmd_queue = queue.Queue()
        self.data_queue = queue.Queue()
        self.visa_queue = queue.Queue()
        self.worker_thread = None
        self.worker_done = threading.Event()
        self.worker_done.set()

        self.series = {}               # time series, one entry per point
        self.per_freq = {}             # f -> {'T': [], 'cp': [], 'd': []}
        self.log_scale_var = tk.BooleanVar(master=self.root, value=False)
        self.show_ls340_plot_var = tk.BooleanVar(master=self.root, value=True)
        self.sub2_mode_var = tk.StringVar(master=self.root, value='temp')
        self.plot_freq_var = tk.StringVar(master=self.root, value="")

    # ------------------------------------------------------- styles & layout

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('Card.TFrame', background=self.CLR_FRAME_BG)
        style.configure('PlotBar.TFrame', background=self.CLR_GRAPH_BG)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.configure('Muted.TLabel', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_MUTED, font=self.FONT_SMALL)
        style.configure('Bold.TLabel', background=self.CLR_FRAME_BG, font=('Segoe UI', 11, 'bold'))
        style.configure('TCheckbutton', background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.map('TCheckbutton', background=[('active', self.CLR_FRAME_BG)],
                  foreground=[('disabled', '#9A8E84')])
        style.configure('TRadiobutton', background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.map('TRadiobutton', background=[('active', self.CLR_FRAME_BG)],
                  foreground=[('disabled', '#9A8E84')])
        style.configure('Plot.TCheckbutton', background=self.CLR_GRAPH_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_SMALL)
        style.map('Plot.TCheckbutton', background=[('active', self.CLR_GRAPH_BG)])
        style.configure('Plot.TRadiobutton', background=self.CLR_GRAPH_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_SMALL)
        style.map('Plot.TRadiobutton', background=[('active', self.CLR_GRAPH_BG)])
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        style.configure('TButton', font=('Segoe UI', 10, 'bold'), padding=(8, 4),
                        foreground=self.CLR_FG_LIGHT, background=self.CLR_CARD_BG,
                        borderwidth=1, bordercolor=self.CLR_CARD_BORDER,
                        focusthickness=0, focuscolor='none')
        style.map('TButton',
                  background=[('active', self.CLR_ACCENT_GOLD), ('hover', '#DFCFC1'),
                              ('disabled', '#DCD3CA')],
                  foreground=[('disabled', '#9A8E84'), ('active', '#FFFFFF'),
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
                        foreground=self.CLR_TEXT_DARK, insertcolor=self.CLR_TEXT_DARK)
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
        mpl.rcParams.update({'font.family': 'Segoe UI', 'font.size': 10.5,
                             'axes.titlesize': 12, 'axes.labelsize': 10.5})

    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER,
                          highlightbackground=self.CLR_CARD_BORDER, highlightthickness=1)
        header.pack(side='top', fill='x')
        ttk.Label(header, text=self.HEADER_TEXT + "   [64-bit edition, VISA]", style='Header.TLabel',
                  font=('Segoe UI', 14, 'bold'),
                  foreground=self.CLR_ACCENT_GOLD).pack(side='left', padx=14, pady=7)
        self.btn_plot = ttk.Button(header, text="📈", command=launch_plotter_utility, width=3)
        self.btn_plot.pack(side='right', padx=(4, 10), pady=5)
        _ToolTip(self.btn_plot, "Open PICA Plotter Utility to inspect saved files.")
        self.btn_gpib = ttk.Button(header, text="📟", command=self._on_open_gpib_scanner, width=3)
        self.btn_gpib.pack(side='right', padx=4, pady=5)
        _ToolTip(self.btn_gpib, "Open GPIB Instrument Scanner to list connected instruments.")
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
        tk.Label(header, text=self.HEADER_BADGE[0], bg=self.HEADER_BADGE[1], fg="#FFFFFF",
                 font=('Segoe UI', 10, 'bold'), padx=8, pady=3).pack(side='right', padx=4, pady=6)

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
                target = min(target, int(window_w * 0.45))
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
        self._create_action_bar(action_bar)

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
        self._create_instruments_panel(frame, 1)
        self._create_analyzer_panel(frame, 2)
        self._create_run_panel(frame, 3)
        self._create_extra_panels(frame, 4)

    def _create_action_bar(self, parent):
        pass

    def _create_extra_panels(self, parent, grid_row):
        pass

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
            logo_path = _pica_logo_path()
            if PIL_AVAILABLE and os.path.exists(logo_path):
                img = Image.open(logo_path).resize((logo_size, logo_size), Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(logo_size / 2, logo_size / 2, image=self.logo_image)
        except Exception:
            pass
        ttk.Label(frame, text="UGC-DAE CSR — Mumbai Centre",
                  style='Bold.TLabel').grid(row=0, column=1, padx=6, pady=(6, 0), sticky='w')
        ttk.Label(frame, text=self.INFO_LINES[0],
                  style='Muted.TLabel').grid(row=1, column=1, padx=6, sticky='w')
        ttk.Label(frame, text=self.INFO_LINES[1],
                  style='Muted.TLabel').grid(row=2, column=1, padx=6, pady=(0, 5), sticky='w')

    def _create_instruments_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text=f'1. Instruments ({self.ANALYZER_NAME} + LS350 + LS340)')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure(0, weight=1)

        r0 = ttk.Frame(frame, style='Card.TFrame')
        r0.grid(row=0, column=0, sticky='ew', padx=8, pady=2)
        lbl_lcr = ttk.Label(r0, text=f"{self.ANALYZER_NAME}:", width=9)
        lbl_lcr.pack(side='left')
        self.lcr_cb = ttk.Combobox(r0, font=self.FONT_BASE, state='readonly', width=30)
        self.lcr_cb.pack(side='left', fill='x', expand=True, padx=4)

        r1 = ttk.Frame(frame, style='Card.TFrame')
        r1.grid(row=1, column=0, sticky='ew', padx=8, pady=2)
        lbl_ls350 = ttk.Label(r1, text="LS350:", width=9)
        lbl_ls350.pack(side='left')
        self.ls350_cb = ttk.Combobox(r1, font=self.FONT_BASE, state='readonly', width=24)
        self.ls350_cb.pack(side='left', fill='x', expand=True, padx=4)
        lbl_ls350_inp = ttk.Label(r1, text="LS350 Input:")
        lbl_ls350_inp.pack(side='left')
        self.input_var = tk.StringVar(value='A')
        self.input_cb = ttk.Combobox(r1, textvariable=self.input_var, font=self.FONT_BASE,
                                     values=['A', 'B', 'C', 'D'], state='readonly', width=3)
        self.input_cb.pack(side='left', padx=2)

        r2 = ttk.Frame(frame, style='Card.TFrame')
        r2.grid(row=2, column=0, sticky='ew', padx=8, pady=2)
        self.use_ls340_var = tk.BooleanVar(value=True)
        self.use_ls340_cb = ttk.Checkbutton(r2, text="Use LS340", variable=self.use_ls340_var,
                                            command=self._on_use_ls340_changed)
        self.use_ls340_cb.pack(side='left')
        lbl_ls340_addr = ttk.Label(r2, text="LS340 Address:")
        lbl_ls340_addr.pack(side='left', padx=(4, 0))
        self.ls340_cb = ttk.Combobox(r2, font=self.FONT_BASE, state='readonly', width=28)
        self.ls340_cb.pack(side='left', fill='x', expand=True, padx=4)
        # <<ComboboxSelected>> fires only on a user choice, never on .set()
        for cb in (self.lcr_cb, self.ls350_cb, self.ls340_cb):
            cb.bind('<<ComboboxSelected>>', lambda e, c=cb: self._user_picked.add(c))
            cb.bind('<<ComboboxSelected>>', lambda e: self._reset_addr_tints(), add='+')

        r3 = ttk.Frame(frame, style='Card.TFrame')
        r3.grid(row=3, column=0, sticky='w', padx=8, pady=2)
        ttk.Label(r3, text="LS340 A:").pack(side='left')
        self.ls340_label_a = self._inline_entry(r3, DEFAULT_LS340_LABEL_A, 11)
        ttk.Label(r3, text="LS340 B:").pack(side='left', padx=(4, 0))
        self.ls340_label_b = self._inline_entry(r3, DEFAULT_LS340_LABEL_B, 14)
        self.ls340_label_a.bind('<KeyRelease>', lambda e: self._refresh_channel_titles())
        self.ls340_label_b.bind('<KeyRelease>', lambda e: self._refresh_channel_titles())
        self.swap_ab_btn = ttk.Button(r3, text="Swap A/B", command=self._swap_ls340_labels)
        self.swap_ab_btn.pack(side='left', padx=4)
        _ToolTip(self.swap_ab_btn, "Swap the LS340 A and B role labels (cards, plot legend, data-file headers).")

        btns = ttk.Frame(frame, style='Card.TFrame')
        btns.grid(row=4, column=0, sticky='ew', padx=6, pady=(3, 3))
        btns.grid_columnconfigure((0, 1, 2), weight=1)
        self.scan_btn = ttk.Button(btns, text="Scan VISA", command=self.start_visa_scan)
        self.scan_btn.grid(row=0, column=0, sticky='ew', padx=2)
        _ToolTip(self.scan_btn, "List available VISA addresses on this PC."
                 if self.ADAPTER.ADDRESS_HINT else
                 f"List VISA addresses and query *IDN? to auto-assign the {self.ANALYZER_NAME}, "
                 "LS350 and LS340 (hand-picked addresses are kept).")
        self.identify_btn = ttk.Button(btns, text="Identify (*IDN?)", command=self.start_visa_identify)
        self.identify_btn.grid(row=0, column=1, sticky='ew', padx=2)
        _ToolTip(self.identify_btn, f"Queries *IDN? and auto-assigns the {self.ANALYZER_NAME}, LS350 and LS340.")
        self.check_btn = ttk.Button(btns, text="Check T & IDN", command=self.start_preflight_check)
        self.check_btn.grid(row=0, column=2, sticky='ew', padx=2)
        _ToolTip(self.check_btn, f"Read-only check: *IDN? on the {self.ANALYZER_NAME}, LS350 and LS340 "
                                 "and the live temperatures. Nothing is set.")

        self.lbl_conn = ttk.Label(
            frame, text="Step 1: 'Identify (*IDN?)' -> Step 2: 'Check T & IDN' -> Step 3: Start.",
            style='Muted.TLabel',
        )
        self.lbl_conn.grid(row=5, column=0, sticky='w', padx=8, pady=(0, 4))
        self._addr_slot_widgets = {
            self.ANALYZER_NAME: (r0, [lbl_lcr], self.lcr_cb, None),
            'LS350': (r1, [lbl_ls350, lbl_ls350_inp], self.ls350_cb, None),
            'LS340': (r2, [lbl_ls340_addr], self.ls340_cb, self.use_ls340_cb),
        }

    def _add_save_row(self, frame, row):
        r = ttk.Frame(frame, style='Card.TFrame')
        r.grid(row=row, column=0, columnspan=2, sticky='ew', padx=8, pady=2)
        ttk.Label(r, text="Save to:", style='Muted.TLabel').pack(side='left')
        self.lbl_save_dir = ttk.Label(r, text="(default: ./data) [+ *_diagnostics.csv, *_metadata.json]", style='Muted.TLabel')
        self.lbl_save_dir.pack(side='left', fill='x', expand=True, padx=6)
        self.open_dir_btn = ttk.Button(r, text="Open", style='Small.TButton', command=self._open_save_dir)
        self.open_dir_btn.pack(side='right', padx=(3, 0))
        _ToolTip(self.open_dir_btn, "Open the save folder in File Explorer.")
        self.browse_btn = ttk.Button(r, text="Browse...", command=self._browse_save_dir)
        self.browse_btn.pack(side='right')
        _ToolTip(self.browse_btn, "Choose where the per-frequency files, the run log and the "
                                  "companion *_diagnostics.csv / *_metadata.json are saved.")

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
            status_frame, text=self.READY_TEXT,
            font=('Segoe UI', 13, 'bold'), bg=self.CLR_FRAME_BG,
            fg=self.CLR_TEXT_DARK, pady=6, padx=10, anchor='w',
        )
        self.lbl_status.grid(row=0, column=0, sticky='ew')
        self.lbl_current_temp = tk.Label(
            status_frame, text="--- K", font=self.FONT_T_LIVE,
            bg=self.CLR_FRAME_BG, fg=self.ACCENT, padx=14,
        )
        self.lbl_current_temp.grid(row=0, column=1, sticky='e')
        self._build_primary_selector(status_frame)

        strip = tk.Frame(panel, bg=self.CLR_BG_DARK)
        strip.grid(row=1, column=0, sticky='ew', pady=(0, 4))
        for col in range(4):
            strip.grid_columnconfigure(col, weight=1, uniform='cards')
        self.present = {}
        self.present_titles = {}
        for key, color, r, c, cspan in self.CARD_DEFS:
            tl, vl = self._make_metric_card(strip, r, c, key, fg=getattr(self, color), columnspan=cspan)
            self.present_titles[key] = tl
            self.present[key] = vl

        graph_container = ttk.LabelFrame(panel, text=self.GRAPH_TITLE)
        graph_container.grid(row=2, column=0, sticky='nsew')

        top_bar = ttk.Frame(graph_container, style='PlotBar.TFrame')
        top_bar.pack(side='top', fill='x', padx=4, pady=(2, 0))
        ttk.Label(top_bar, text="Plot f:", background=self.CLR_GRAPH_BG,
                  font=self.FONT_SMALL).pack(side='left', padx=(4, 2))
        self.plot_freq_cb = ttk.Combobox(top_bar, textvariable=self.plot_freq_var, state='disabled',
                                         font=self.FONT_SMALL, width=10)
        self.plot_freq_cb.pack(side='left', padx=2)
        self.plot_freq_cb.bind('<<ComboboxSelected>>', lambda e: self._force_plot_refresh())
        ttk.Label(top_bar, text="  Bottom-right:", background=self.CLR_GRAPH_BG,
                  font=self.FONT_SMALL).pack(side='left', padx=(4, 2))
        for text, value in self.SUB2_MODES:
            ttk.Radiobutton(top_bar, text=text, value=value, variable=self.sub2_mode_var,
                            style='Plot.TRadiobutton', command=self._force_plot_refresh).pack(side='left', padx=2)
        ttk.Checkbutton(
            top_bar, text="Log Cp", variable=self.log_scale_var,
            style='Plot.TCheckbutton', command=self._update_y_scale,
        ).pack(side='right', padx=5)
        ttk.Checkbutton(
            top_bar, text="Plot LS340 A & B", variable=self.show_ls340_plot_var,
            style='Plot.TCheckbutton', command=self._force_plot_refresh,
        ).pack(side='right', padx=5)

        self.figure = Figure(dpi=100, facecolor=self.CLR_GRAPH_BG, layout='constrained')
        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :], facecolor=self.CLR_AXES_BG)
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0], facecolor=self.CLR_AXES_BG)
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1], facecolor=self.CLR_AXES_BG)
        for ax in (self.ax_main, self.ax_sub1, self.ax_sub2):
            ax.spines['top'].set_visible(False)
            ax.spines['right'].set_visible(False)
            ax.spines['left'].set_color('#9E9185')
            ax.spines['bottom'].set_color('#9E9185')
            ax.grid(True, which="both", linestyle='--', color='#D6CBC0', alpha=0.8)

        self.line_main, = self.ax_main.plot([], [], color=self.ACCENT, marker='o',
                                            markersize=2.5, linewidth=1.2, linestyle='-')
        self.ax_main.set_title("Cp vs. Sample Temperature (LS350)", fontweight='bold')
        self.ax_main.set_ylabel("Cp (F)")
        self._update_y_scale()

        self.line_sub1, = self.ax_sub1.plot([], [], color=self.CLR_ACCENT_GOLD, marker='.',
                                            markersize=2.5, linewidth=1.1, linestyle='-')
        self.ax_sub1.set_xlabel("Temperature (K)")
        self.ax_sub1.set_ylabel("Loss tan d (D)")

        self.line_sub2_350, = self.ax_sub2.plot([], [], color=self.ACCENT, linewidth=1.4, label='LS350')
        self.line_sub2_340a, = self.ax_sub2.plot([], [], color=self.CLR_LS340_A, linewidth=1.2, label='LS340 A')
        self.line_sub2_340b, = self.ax_sub2.plot([], [], color=self.CLR_LS340_B, linewidth=1.2, label='LS340 B')
        self._create_sub2_extra_lines()
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Temp (K)")

        toolbar_frame = tk.Frame(graph_container, bg=self.CLR_GRAPH_BG)
        toolbar_frame.pack(side='bottom', fill='x', padx=4, pady=(0, 2))
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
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
        self.console.grid(row=0, column=0, sticky='nsew', padx=4, pady=4)
        self.console.tag_config('err', foreground='#9E2A2B')
        self.console.tag_config('warn', foreground='#9A5B13')
        self.console.tag_config('event', foreground='#1E558C')
        self.console.tag_config('ok', foreground='#2D6A4F')
        ttk.Button(cframe, text="Clear", style='Small.TButton',
                   command=self._clear_console).grid(row=0, column=1, sticky='ne', padx=(0, 4), pady=4)
        self.log(self.WELCOME_TEXT)

    def _create_sub2_extra_lines(self):
        pass

    # ------------------------------------------------------- small helpers

    @staticmethod
    def _set_state(widget, enabled, readonly_when_on=False):
        try:
            widget.config(state=('readonly' if readonly_when_on else 'normal') if enabled else 'disabled')
        except Exception:
            pass

    def _refresh_common_states(self):
        idle = not self.is_running
        self._set_state(self.lcr_cb, idle, readonly_when_on=True)
        self._set_state(self.ls350_cb, idle, readonly_when_on=True)
        self._set_state(self.ls340_cb, idle and self.use_ls340_var.get(), readonly_when_on=True)
        self._set_state(self.use_ls340_cb, idle and not self._visa_busy)
        ls340_labels_on = idle and self.use_ls340_var.get()
        for w in (self.ls340_label_a, self.ls340_label_b, self.swap_ab_btn):
            self._set_state(w, ls340_labels_on)
        self._set_state(self.input_cb, idle, readonly_when_on=True)
        for b in (self.scan_btn, self.identify_btn, self.check_btn):
            self._set_state(b, idle and not self._visa_busy)
        for b_n in ('btn_visa_scanner', 'btn_gpib'):
            bw = getattr(self, b_n, None)
            if bw is not None:
                self._set_state(bw, idle and not self._visa_busy)
        for e in self.entries.values():
            self._set_state(e, idle)
        for w in self._analyzer_widgets():
            self._set_state(w, idle, readonly_when_on=isinstance(w, ttk.Combobox))
        try:
            self.freq_text.config(
                state='normal' if idle else 'disabled',
                bg=self.CLR_CARD_BG if idle else '#DDD3CA',
                fg=self.CLR_TEXT_DARK if idle else '#8F837A',
            )
        except Exception:
            pass
        self._set_state(self.browse_btn, idle)
        self._set_state(self.start_button, idle and not self._visa_busy)
        stopping = self.is_running and self.stop_event.is_set()
        self._set_state(self.stop_button, self.is_running and not stopping)
        self.stop_button.config(text="STOPPING..." if stopping else "Stop (Heaters Off)")
        self._refresh_channel_titles()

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
        a, b = self.ls340_label_a.get(), self.ls340_label_b.get()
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
        self.present_titles["LS340 A"].config(text=f"340A ({la[:12]})".upper())
        self.present_titles["LS340 B"].config(text=f"340B ({lb[:12]})".upper())
        self._render_temp_display()
        self.line_sub2_340a.set_label(f"340A ({la[:14]})")
        self.line_sub2_340b.set_label(f"340B ({lb[:14]})")
        self._force_plot_refresh()

    def _force_plot_refresh(self):
        self._plot_dirty = True
        if not self.is_running and self._ui_ready:
            self._redraw_plots()

    def _selected_addr(self, cb):
        lbl = cb.get()
        addr = self.resource_labels.get(lbl, lbl)
        return addr.split("  [", 1)[0].strip() if "  [" in str(addr) else str(addr).strip()

    def _picked_addrs(self):
        """Addresses the user chose by hand, read BEFORE a scan relabels."""
        return {cb: self._selected_addr(cb) for cb in self._user_picked}

    def _auto_pick(self, cb, label, prev):
        """Fill an address combobox after a scan (Tk thread). A choice the
        user made by hand is never overwritten while its address is still
        on the bus (it only gets that address's new label); otherwise the
        identified `label` is selected."""
        addr = prev.get(cb)
        if addr:
            for lbl, a in self.resource_labels.items():
                if a == addr:
                    cb.set(lbl)
                    return
            self._user_picked.discard(cb)      # hand-picked device is gone
        if label:
            cb.set(label)
        elif cb.get() not in self.resource_labels:
            cb.set("")                         # stale value, no longer on the bus

    def _update_y_scale(self):
        if not hasattr(self, 'ax_main'):
            return
        self.ax_main.set_yscale('log' if self.log_scale_var.get() else 'linear')
        self._force_plot_refresh()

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

    def _browse_save_dir(self):
        path = filedialog.askdirectory()
        if path:
            self.save_dir = path
            short = path if len(path) <= 40 else "..." + path[-37:]
            self.lbl_save_dir.config(text=short)
            self.log(f"Save directory: {path}")

    def _plot_freq(self):
        """Frequency picked in the plot box (None before the first Start)."""
        label = self.plot_freq_var.get().replace(" Hz", "").strip()
        for f in self.frequencies:
            if freq_tag(f) == label:
                return f
        return self.frequencies[0] if self.frequencies else None

    def _prepare_run_storage(self, freqs, series_keys):
        self.frequencies = list(freqs)
        self.series = {k: [] for k in series_keys}
        self.per_freq = {f: {'T': [], 'cp': [], 'd': []} for f in self.frequencies}
        labels = [f"{freq_tag(f)} Hz" for f in self.frequencies]
        self.plot_freq_cb['values'] = labels
        if self.plot_freq_var.get() not in labels:
            self.plot_freq_var.set(labels[0])
        self.plot_freq_cb.config(state='readonly')

    def _store_point(self, d):
        for k in self.series:
            self.series[k].append(d.get(k, math.nan))
        pf = self.per_freq.get(d['f'])
        if pf is not None:
            pf['T'].append(d['temp'])
            pf['cp'].append(d['cp'])
            pf['d'].append(d['d'])

    def _redraw_dielectric(self):
        f = self._plot_freq()
        pf = self.per_freq.get(f, {'T': [], 'cp': [], 'd': []})
        self.line_main.set_data(pf['T'], pf['cp'])
        self.line_sub1.set_data(pf['T'], pf['d'])
        if f is not None:
            self.ax_main.set_title(f"Cp vs. Sample Temperature (LS350) @ {freq_tag(f)} Hz",
                                   fontweight='bold')
        self._autoscale(self.ax_main, pf['T'], pf['cp'], log_y=self.log_scale_var.get())
        self._autoscale(self.ax_sub1, pf['T'], pf['d'])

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

    def _refresh_plot(self):
        if self._plot_dirty:
            self._plot_dirty = False
            try:
                self._redraw_plots()
            except Exception as e:
                self.log(f"WARN: plot refresh failed ({e}); acquisition continues.")
        if self.is_running:
            self.root.after(1000, self._refresh_plot)

    @staticmethod
    def _autoscale(ax, x, y, log_y=False, margin=0.05):
        pairs = [(a, b) for a, b in zip(x, y)
                 if a is not None and b is not None and math.isfinite(a) and math.isfinite(b)
                 and (not log_y or b > 0)]
        if not pairs:
            return
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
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
        up = str(message).upper()
        tag = None
        if up.startswith("WARN"):
            tag = 'warn'
        elif any(k in up for k in ("ERROR", "CRITICAL", "SAFETY")):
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
        self.console.see('end')
        self.console.config(state='disabled')

    def _beep(self):
        try:
            self.root.bell()
        except Exception:
            pass

    # ------------------------------------------------------- VISA scan / identify / check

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
        if self.is_running or self._visa_busy:
            self.log("WARN: Cannot open VISA Instrument Scanner while a measurement or VISA scan is running.")
            return
        needed = list(self.VISA_SCANNER_NEEDED)
        if hasattr(self, 'use_ls340_var') and not self.use_ls340_var.get():
            needed = [n for n in needed if "340" not in n]
        launch_visa_scanner(needed=needed)

    def _on_open_gpib_scanner(self):
        if self.is_running or self._visa_busy:
            self.log("WARN: Cannot open GPIB Scanner while a measurement or VISA scan is running.")
            return
        launch_gpib_scanner()

    def _addr_slot_cbs(self):
        return {self.ANALYZER_NAME: getattr(self, 'lcr_cb', None), 'LS350': getattr(self, 'ls350_cb', None), 'LS340': getattr(self, 'ls340_cb', None)}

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

    def _on_use_ls340_changed(self):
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
            self.ANALYZER_NAME: self.ADAPTER.is_mine,
            'LS350': lambda r: "MODEL350" in _idn_model_field(r),
            'LS340': lambda r: "MODEL340" in _idn_model_field(r),
        }
        req_matchers = {k: v for k, v in all_matchers.items() if k != 'LS340' or use_340}
        hints = [LAKESHORE350_ADDRESS_HINT]
        if use_340:
            hints.append(LAKESHORE340_ADDRESS_HINT)
        if self.ADAPTER.ADDRESS_HINT:
            hints.append(self.ADAPTER.ADDRESS_HINT)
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
            # Green only where the box holds the address that was identified
            # (a hand-picked address is kept, and may be another device).
            cbs = self._addr_slot_cbs()
            confirmed = set()
            for slot in req_slots:
                cb = cbs.get(slot)
                found = self.resource_labels.get(matches[slot], matches[slot])
                same = cb is not None and self._selected_addr(cb) == found
                self._set_addr_slot_confirmed(slot, same)
                if same:
                    confirmed.add(slot)
                else:
                    self.log(f"WARN: {slot} was identified at {found}, but another address is selected.")
            if hasattr(self, '_confirmed_slots'):
                self._confirmed_slots = confirmed
            if len(confirmed) == len(req_slots):
                self.log(f"Identify CHECK OK: all required instruments confirmed ({', '.join(req_slots)})")
        else:
            self._reset_addr_tints()
            self.log(f"WARN: Required instrument(s) NOT found during Identify: {', '.join(missing)}")
        lbl = getattr(self, 'lbl_conn', None)
        if lbl is not None:
            lbl.config(text=f"Identified: {self.ANALYZER_NAME}={'OK' if matches.get(self.ANALYZER_NAME) else '?'} | "
                            f"LS350={'OK' if matches.get('LS350') else '?'} | LS340={'OK' if matches.get('LS340') else '?'}")

    def start_visa_scan(self):
        if self._visa_busy:
            return
        use_340 = bool(self.use_ls340_var.get()) if hasattr(self, 'use_ls340_var') else True
        prev_picked = self._picked_addrs()
        extra_hints = self._current_addr_hints()
        self._reset_addr_tints()
        self._idn_live_items = []
        self._idn_live_matches = {}
        self._idn_prev_picked = prev_picked
        self._visa_busy = True
        self._refresh_states()
        self.log("Scanning VISA instruments...")
        threading.Thread(target=self._visa_scan_worker, args=(use_340, prev_picked, extra_hints), daemon=True).start()
        self.root.after(100, self._process_visa_queue)

    def _visa_scan_worker(self, include_ls340=True, prev_picked=None, extra_hints=None):
        if not pyvisa:
            self.visa_queue.put(("err", "PyVISA is not installed."))
            return
        try:
            rm = pyvisa.ResourceManager()
            res = list(rm.list_resources())
            if res and not self.ADAPTER.ADDRESS_HINT:
                _all_m, req_matchers, hints = self._identify_matchers_and_hints(include_ls340)
                combined_hints = list(extra_hints or ()) + [h for h in hints if h not in (extra_hints or ())]
                req_slots = list(req_matchers.keys())

                def _on_step(idx, total, addr, reply, matched_slot):
                    self.visa_queue.put(("idn_step", (idx, total, addr, reply, matched_slot)))

                replies = self.ADAPTER.identify(rm, res, priority_hints=combined_hints, on_result=_on_step, required_matchers=req_matchers)
                self.visa_queue.put(("idn_done", (replies, req_slots, res, prev_picked)))
                return
            self.visa_queue.put(("scan", res))
        except Exception as e:
            self.visa_queue.put(("err", str(e)))

    def start_visa_identify(self):
        if self._visa_busy:
            return
        use_340 = bool(self.use_ls340_var.get()) if hasattr(self, 'use_ls340_var') else True
        prev_picked = self._picked_addrs()
        extra_hints = self._current_addr_hints()
        self._reset_addr_tints()
        self._idn_live_items = []
        self._idn_live_matches = {}
        self._idn_prev_picked = prev_picked
        self._visa_busy = True
        self._set_identify_btn_text("Identifying...")
        self._refresh_states()
        self.log("Identifying VISA resources via *IDN? (background, priority-ordered)...")
        threading.Thread(target=self._visa_identify_worker, args=(None, use_340, prev_picked, extra_hints), daemon=True).start()
        self.root.after(60, self._process_visa_queue)

    def _visa_identify_worker(self, addrs=None, include_ls340=True, prev_picked=None, extra_hints=None):
        try:
            if not pyvisa:
                self.visa_queue.put(("err", "PyVISA is not available."))
                return
            rm = pyvisa.ResourceManager()
            if not addrs:
                addrs = list(rm.list_resources())
            else:
                addrs = list(addrs)
            _all_m, req_matchers, hints = self._identify_matchers_and_hints(include_ls340)
            combined_hints = list(extra_hints or ()) + [h for h in hints if h not in (extra_hints or ())]
            req_slots = list(req_matchers.keys())

            def _on_step(idx, total, addr, reply, matched_slot):
                self.visa_queue.put(("idn_step", (idx, total, addr, reply, matched_slot)))

            replies = self.ADAPTER.identify(rm, addrs, priority_hints=combined_hints, on_result=_on_step, required_matchers=req_matchers)
            self.visa_queue.put(("idn_done", (replies, req_slots, addrs, prev_picked)))
        except Exception as e:
            self.visa_queue.put(("err", str(e)))

    def start_preflight_check(self):
        if self._visa_busy or self.is_running:
            return
        a_addr = self._selected_addr(self.lcr_cb)
        l350_addr = self._selected_addr(self.ls350_cb)
        l340_addr = self._selected_addr(self.ls340_cb) if self.use_ls340_var.get() else ""
        inp = self.input_var.get()
        if not a_addr or not l350_addr:
            self.log(f"WARN: Select the {self.ANALYZER_NAME} and LS350 addresses before Check T & IDN.")
            return
        self._visa_busy = True
        self._refresh_states()
        self.log("Running read-only instrument check (*IDN? + live temperatures)...")
        threading.Thread(target=self._preflight_worker,
                         args=(a_addr, l350_addr, l340_addr, inp), daemon=True).start()
        self.root.after(100, self._process_visa_queue)

    def _preflight_worker(self, a_addr, l350_addr, l340_addr, inp):
        ls350 = LS350Control()
        ls340 = LS340Reader(resource_manager=ls350.rm)
        info = {}
        try:
            if ls350.rm is None:
                raise ConnectionError("PyVISA is not available.")
            info['a_idn'] = self.ADAPTER.probe(ls350.rm, a_addr)
            idn350 = ls350.connect(l350_addr, timeout_ms=4000)
            itype = ls350.get_input_type(inp)
            info.update({
                'idn350': idn350, 'temp': ls350.get_temperature(inp), 'sp': ls350.get_setpoint(1),
                'sensor': LS350Control.SENSOR_TYPES.get(itype['sensor'], str(itype['sensor'])),
                'units': LS350Control.UNITS.get(itype['units'], str(itype['units'])),
                'r1': ls350.get_heater_range(1), 'r2': ls350.get_heater_range(2),
            })
            if l340_addr and l340_addr != l350_addr:
                err340 = ls340.try_connect(l340_addr, timeout_ms=2000)
                if err340:
                    info['ls340_err'] = err340
                else:
                    ta, tb, sa, sb = ls340.read_ab()
                    info.update({'idn340': ls340.idn, 'ta': ta, 'tb': tb, 'sa': sa, 'sb': sb})
            self.visa_queue.put(("check", info))
        except Exception as e:
            self.visa_queue.put(("err", f"Check failed: {e}"))
        finally:
            safe_shutdown(ls350=ls350, ls340=ls340, keithley=None,
                          turn_off_ls350=False, turn_off_ls340=False, close_sessions=True)

    def _process_visa_queue(self):
        try:
            self._drain_visa_queue()
        finally:
            self._refresh_states()
            if self._visa_busy:
                self.root.after(60, self._process_visa_queue)

    def _drain_visa_queue(self):
        while True:
            try:
                kind, payload = self.visa_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "idn_step":
                idx, total, addr, rep, matched_slot = payload
                self._set_identify_btn_text(f"Identifying ({idx}/{total})...")
                all_m, _rm, _h = self._identify_matchers_and_hints(True)
                is_no = (not rep) or rep.startswith("[no reply") or rep.startswith("ERROR:")
                lbl = f"{addr}  [no reply]" if is_no else f"{addr}  [{rep[:32]}]"
                self.log(f"  [{idx}/{total}] {addr} -> {rep or '[no reply]'}")
                if idx == 1 or not hasattr(self, '_idn_live_items'):
                    self._idn_live_items = []
                    self._idn_live_matches = {}
                    self.resource_labels = {}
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
                continue
            self._visa_busy = False
            if kind == "err":
                self._set_identify_btn_text("Identify (*IDN?)")
                self.log(f"ERROR: {payload}")
            elif kind == "scan":
                self._reset_addr_tints()
                if payload:
                    self.log(f"Found VISA resources: {payload}")
                    prev = self._picked_addrs()
                    self._scanned_resources = list(payload)
                    self.resource_labels = {r: r for r in payload}
                    for cb in (self.lcr_cb, self.ls350_cb, self.ls340_cb):
                        cb['values'] = payload
                    pa, p350, p340 = None, None, None
                    for r in payload:
                        if self.ADAPTER.ADDRESS_HINT and _is_gpib_address(r, self.ADAPTER.ADDRESS_HINT):
                            pa = r
                        if _is_gpib_address(r, LAKESHORE350_ADDRESS_HINT):
                            p350 = r
                        if _is_gpib_address(r, LAKESHORE340_ADDRESS_HINT):
                            p340 = r
                    self._auto_pick(self.lcr_cb, pa, prev)
                    self._auto_pick(self.ls350_cb, p350, prev)
                    self._auto_pick(self.ls340_cb, p340, prev)
                else:
                    self.log("No VISA instruments found.")
                    prev = self._picked_addrs()
                    self.resource_labels = {}
                    for cb in (self.lcr_cb, self.ls350_cb, self.ls340_cb):
                        cb['values'] = []
                        self._auto_pick(cb, None, prev)       # clears a stale address
            elif kind in ("idn_done", "idn"):
                self._set_identify_btn_text("Identify (*IDN?)")
                use_340 = bool(self.use_ls340_var.get()) if hasattr(self, 'use_ls340_var') else True
                all_m, req_m, _h = self._identify_matchers_and_hints(use_340)
                prev = getattr(self, '_idn_prev_picked', None)
                if prev is None:
                    prev = self._picked_addrs()
                self._idn_prev_picked = None
                scanned = getattr(self, '_scanned_resources', [])
                if kind == "idn_done":
                    if len(payload) == 4:
                        replies, req_slots, scanned, pkt_prev = payload
                        self._scanned_resources = list(scanned)
                        if pkt_prev is not None:
                            prev = pkt_prev
                    elif len(payload) == 3:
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
                    for addr, rep in replies.items():
                        is_no = (not rep) or rep.startswith("[no reply") or rep.startswith("ERROR:")
                        lbl = f"{addr}  [no reply]" if is_no else f"{addr}  [{rep[:32]}]"
                        self.log(f"  {addr} -> {rep or '[no reply]'}")
                        self.resource_labels[lbl] = addr
                        labeled.append(lbl)
                        if not is_no:
                            slot = self._match_idn_slot(rep, all_m)
                            if slot and (not matches.get(slot) or (slot == 'LS340' and _is_gpib_address(addr, LAKESHORE340_ADDRESS_HINT))):
                                matches[slot] = lbl
                else:
                    labeled = list(live_items)
                    self.resource_labels = {lbl: lbl.split("  [", 1)[0] for lbl in labeled}
                labeled = self._append_unprobed_labels(labeled, scanned)
                # Also when nothing was found: a stale address is cleared.
                for cb in (self.lcr_cb, self.ls350_cb, self.ls340_cb):
                    cb['values'] = labeled
                self._auto_pick(self.lcr_cb, matches.get(self.ANALYZER_NAME), prev)
                self._auto_pick(self.ls350_cb, matches.get('LS350'), prev)
                self._auto_pick(self.ls340_cb, matches.get('LS340'), prev)
                self._finalize_identify(matches, req_slots)
            elif kind == "check":
                self._show_temp('350', payload['temp'])
                self._show_check_heaters(payload)
                self.log(
                    f"Check OK — {self.ANALYZER_NAME}: {payload['a_idn'][:40]} | "
                    f"LS350: {payload['temp']:.3f} K ({payload['sensor']}, {payload['units']}, "
                    f"O1=R{payload['r1']}, O2=R{payload['r2']})"
                )
                if 'ta' in payload:
                    self._show_temp('A', payload['ta'], f"{payload['ta']:.2f} K" if math.isfinite(payload['ta']) else payload['sa'])
                    self._show_temp('B', payload['tb'], f"{payload['tb']:.2f} K" if math.isfinite(payload['tb']) else payload['sb'])
                    self.log(f"  LS340: A={payload['ta']:.2f} K ({payload['sa']}), "
                             f"B={payload['tb']:.2f} K ({payload['sb']})")
                elif 'ls340_err' in payload:
                    self.log(f"WARN: LS340 not answering ({payload['ls340_err']}); run can still proceed.")
                self.lbl_conn.config(text=f"Check OK: T={payload['temp']:.2f} K ({payload['sensor']})")

    # ------------------------------------------------------- start helpers

    def _common_start_config(self):
        """Analyzer params + addresses + file names, validated (Tk thread)."""
        sample = self.entries["Sample Name"].get().strip() or self.DEFAULT_SAMPLE
        params = self._collect_analyzer_params()
        a_visa = self._selected_addr(self.lcr_cb)
        ls350_visa = self._selected_addr(self.ls350_cb)
        ls340_visa = self._selected_addr(self.ls340_cb) if self.use_ls340_var.get() else ""
        if not a_visa or not ls350_visa:
            raise ValueError(f"Select both the {self.ANALYZER_NAME} and Lake Shore 350 VISA addresses.")
        if a_visa == ls350_visa or (ls340_visa and ls340_visa in (a_visa, ls350_visa)):
            raise ValueError("VISA addresses must be distinct.")
        out_dir = self.save_dir or os.path.join(os.getcwd(), "data")
        os.makedirs(out_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_sample = "".join(c if (c.isascii() and c.isalnum()) or c in "-_" else "_" for c in sample)
        check_save_target(out_dir, safe_sample, params.get('save_windeta', False))
        base = f"{safe_sample}_{stamp}_{self.FILE_TAG}"
        params.update({'sample_name': safe_sample, 'lcr_visa': a_visa})
        return {
            'sample': sample, 'params': params, 'freqs': params['frequencies'],
            'delay_s': params['delay'], 'input': self.input_var.get(),
            'a_visa': a_visa, 'ls350_visa': ls350_visa, 'ls340_visa': ls340_visa,
            'label_a': self.ls340_label_a.get().strip() or DEFAULT_LS340_LABEL_A,
            'label_b': self.ls340_label_b.get().strip() or DEFAULT_LS340_LABEL_B,
            'out_dir': out_dir, 'base': base,
            'filepath': os.path.join(out_dir, f"{base}.csv"),
        }

    _analyzer_problems = ()       # not empty: generator OFF not confirmed

    def _show_analyzer_alarm(self):
        """End of a run: say it on the banner if the analyzer may still be on
        (a heater alarm there comes first; both are in the console)."""
        if not self._analyzer_problems:
            return
        text = f"{self.ANALYZER_NAME} OUTPUT NOT CONFIRMED OFF: CHECK IT"
        self.log(f"CRITICAL: {text} ({'; '.join(self._analyzer_problems)})")
        self._beep()
        if not getattr(self, '_heater_problems', None):
            self.lbl_status.config(text=text, bg=self.CLR_ACCENT_RED)

    def _launch_worker(self, cfg, series_keys, status_text, status_bg):
        self._prepare_run_storage(cfg['freqs'], series_keys)
        self._clear_plot_for_new_run()
        self.stop_event.clear()
        self._switch = None                   # heater change that lost a command
        self._link_gap = False
        self.worker_done.clear()
        self._heater_problems = []
        for q in (self.cmd_queue, self.data_queue):
            while not q.empty():
                q.get_nowait()
        self.is_running = True
        self.lbl_status.config(text=status_text, bg=status_bg)
        self._refresh_states()
        self._force_plot_refresh()
        self.worker_thread = threading.Thread(target=self._run_worker, args=(cfg,), daemon=True)
        self.worker_thread.start()
        self.root.after(100, self._process_data_queue)
        self.root.after(1000, self._refresh_plot)

    # ------------------------------------------------------- worker helpers

    def _put(self, kind, payload=None):
        self.data_queue.put((kind, payload))

    def _wait_or_stop(self, seconds):
        """Stop-aware sleep on the worker thread; True if Stop was pressed."""
        return self.stop_event.wait(max(0.0, seconds))

    # LINK-RETRY-1 (23 Dec 2026): a link that is down never ends the run. The
    # LS350 goes on by itself and no command reaches it, so giving up would
    # leave its heater on with nobody watching. Seconds between tries; the last
    # one repeats until Stop. TLIMIT is the only protection meanwhile.
    LINK_RETRY_S = (1, 2, 5, 10, 30, 60)
    MAX_SWITCH_REFUSED = 3        # answered, but did not take the settings
    _switch = None                # heater change that lost a command
    _link_gap = False             # True until the first whole reading after a gap
    _link_tries = 0

    def _wait_ls350_back(self, ls350, error):
        """Keep trying to reach the LS350. True: it answers again. False: Stop.

        Nothing is written: a heater that is off stays off. The session is
        replaced only by one that opened (_reopen), never set to None, or the
        heater-off at the end would have nothing to talk to."""
        tries = 0                     # _link_tries: also over gaps without a whole reading
        self._put("log", f"LS350 not answering ({error}). ITS HEATER MAY BE ON. No rows until "
            "it is back; the sample stays energised. Trying again until Stop.")
        self._put("status", ("LS350 NOT ANSWERING - HEATER MAY BE ON", self.CLR_ACCENT_RED))
        while True:
            pause = self.LINK_RETRY_S[min(self._link_tries, len(self.LINK_RETRY_S) - 1)]
            tries += 1
            self._link_tries += 1
            if self.stop_event.wait(pause):
                return False
            try:
                ls350._reopen()
                ls350._set_timeout(2000)      # keep Stop quick while it is down
                idn = ls350._query("*IDN?")
                if not any(t in idn.upper() for t in LS350Control.MODEL_TOKENS):
                    raise RuntimeError(f"'{idn}' is not a Lake Shore Model 350")
                ls350._set_timeout(ls350.timeout_ms)
                self._link_gap = True         # dwell and stability start afresh
                self._put("log", f"LS350 answers again after {tries} tries; the run goes on.")
                self._put("status", ("RUNNING (LS350 LINK IS BACK)", self.CLR_OK_GREEN))
                return True
            except Exception as e:
                if tries <= 6 or tries % 10 == 0:
                    self._put("log", f"WARN LS350 try {tries} failed: {e}")

    def _switch_failed(self, action, error):
        """A handover / zone / range change was not finished. It is kept and
        finished at the next reading (HANDOVER-RETRY-1). A lost link is retried
        until Stop; settings the LS350 refuses end the run at the third try."""
        if isinstance(error, (RuntimeError, ValueError)):
            action["refused"] = action.get("refused", 0) + 1
            if action["refused"] >= self.MAX_SWITCH_REFUSED:
                raise error
        self._put("log", f"WARN heater {action['action']} not finished ({error}); "
            "finishing it at the next reading.")
        return action

    def _read_ls350_t(self, ls350, inp, misses):
        """KRDG?, asked until it answers or Stop. -> (T or None, misses).
        None only at Stop: returning it for a miss made the sweep skip a
        frequency."""
        while not self.stop_event.is_set():
            try:
                return ls350.get_temperature(inp), misses
            except Exception as le:
                misses += 1
                self._put("log", f"WARN LS350 read miss {misses}: {le}")
                if misses >= self.MAX_LS350_MISSES:
                    if not self._wait_ls350_back(ls350, le):
                        break
                    misses = 0
                else:
                    self._wait_or_stop(0.5)
        return None, misses

    def _check_cutoff(self, ls350, inp, t, cutoff):
        """Safety cutoff on a single KRDG?. Raises SafetyCutoffReached. If
        RDGST? cannot be read the temperature is taken as real."""
        if not (math.isfinite(t) and t >= cutoff):
            return
        try:
            bad = ls350.get_reading_status(inp)
        except Exception:
            bad = ""
        if not bad:
            raise SafetyCutoffReached(f"LS350 sample at {t:.3f} K >= {cutoff:g} K.")

    def _wait_watching_cutoff(self, seconds, ls350, inp, cutoff):
        """Per-frequency delay with the heaters on: ends at once on Stop and
        checks the safety cutoff every WAIT_CHECK_S. -> True on Stop."""
        end = time.monotonic() + max(0.0, seconds)
        misses = 0
        while True:
            left = max(0.0, end - time.monotonic())
            if self.stop_event.wait(min(left, self.WAIT_CHECK_S)):
                return True
            if left <= self.WAIT_CHECK_S:
                return False
            try:
                t = ls350.get_temperature(inp)
                misses = 0
            except Exception as e:
                misses += 1
                self._put("log", f"WARN LS350 read miss {misses}/{self.MAX_LS350_MISSES} (delay): {e}")
                if misses >= self.MAX_LS350_MISSES:
                    if not self._wait_ls350_back(ls350, e):
                        return True
                    misses = 0
                continue
            self._check_cutoff(ls350, inp, t, cutoff)

    def _unexpected_range_off(self, ls350, hstate, rng):
        """Outputs this run turned on whose RANGE? now reads 0, confirmed by a
        second read (which also corrects `rng`). The LS350 sets the range to 0
        by itself on TLIMIT, sensor over/under-range, a change of the control
        input or the ALL OFF key (Model 350 manual 4.5.1.5.8 / 4.5.1.5.9)."""
        off = []
        for n in (1, 2):
            if hstate.active_range.get(n, 0) > 0 and rng.get(n) == 0:
                try:
                    rng[n] = ls350.get_heater_range(n)
                except Exception:
                    continue                  # the next reading decides
                if rng[n] == 0:
                    off.append(n)
        return off

    def _log_hardware_tlimit(self, ls350, inp, target_k, cutoff):
        """Read-only TLIMIT? at Start when the TLIMIT box is not ticked."""
        try:
            lim = ls350.get_tlimit(inp)
        except Exception as e:
            self._put("log", f"LS350 TLIMIT {inp} could not be read ({e}); not changed.")
            return float("nan")
        if lim <= 0:
            self._put("log", f"WARN: LS350 TLIMIT {inp} is 0 (off): no hardware temperature limit. "
                             "Only the software safety cutoff protects this run.")
        elif lim > target_k:
            self._put("log", f"LS350 TLIMIT {inp} = {lim:g} K (hardware limit, not changed)"
                      + (f"; it trips before the {cutoff:g} K safety cutoff." if lim < cutoff else "."))
        return lim

    @staticmethod
    def _range_off_text(off, hstate, t, rdgst):
        outs = " and ".join(f"Out {n} (was R{hstate.active_range[n]})" for n in off)
        return (f"LS350 heater went OFF by itself: {outs}, T={t:.3f} K, reading {rdgst or 'OK'}. "
                "Check TLIMIT, the ALL OFF key and the sensor. Run ended, heaters off.")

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

    def _note_ls340(self, ls340, state):
        """Console note on LS340 trouble / recovery (never raises)."""
        for msg in ls340.pop_events():              # LS340 recovery steps
            self._put("log", msg)
        if not ls340.is_requested:
            return
        n, last = ls340.consecutive_errors, state.get('ls340_err', 0)
        if n > last:
            # Only a growing count: it stands still between recovery tries.
            if n in (1, 3) or n % 10 == 0:
                self._put("log", f"WARN LS340 ({n}): {ls340.last_error}")
            state['ls340_err'] = n
        elif n == 0 and last > 0 and not ls340.dropout:
            self._put("log", "LS340 communications recovered.")
            state['ls340_err'] = 0

    def _open_run_files(self, cfg, analyzer, ls340, diag, header_lines, columns,
                        meta=None, idns=None, params=None, passive_mode=None):
        """Per-frequency files, the run log CSV (the CCR main file, with the
        LS340 A/B + dropout columns), the diagnostics CSV and the metadata
        JSON (Issue #53 L & M)."""
        names = analyzer.open_files(cfg['out_dir'], cfg['base'], cfg['freqs'], cfg['params'])
        fh = CCRRowWriter(cfg['filepath'])
        writer = csv.writer(fh)
        for line in header_lines:
            writer.writerow([ascii_label(line)])
        writer.writerow([ascii_label(
            f"# {ls340_header_text(ls340)}"
            + f" | Dielectric data: {len(names)} per-frequency file(s) {cfg['base']}-<f>Hz*"
        )])
        writer.writerow([ccr_header_line(__file__, self.PROGRAM_VERSION, cfg['filepath'])])
        writer.writerow(list(columns) + list(CCR_MAIN_COLUMNS))
        fh.flush()
        self._put("log", f"{len(names)} per-frequency file(s) created in {cfg['out_dir']}")
        self._put("log", f"Run log opened: {cfg['filepath']}")
        try:
            lines = [ln.lstrip("# ") for ln in header_lines]
            lines.append(f"{ls340_header_text(ls340)} | labels A={cfg['label_a']}, B={cfg['label_b']}")
            diag.open(cfg['filepath'], lines, measured="Cp_F")
            self._put("log", f"Diagnostics CSV: {diag.path}")
        except Exception as e:
            self._put("log", f"WARN: could not open the diagnostics file: {e}")
        if meta is not None:
            warn = meta.start(cfg['filepath'], __file__, self.PROGRAM_VERSION,
                              cfg if params is None else params, idns or {},
                              passive_mode=passive_mode)
            self._put("log", f"WARN: {warn}" if warn else f"Metadata JSON: {meta.path}")
        return fh, writer

    def _write_run_rows(self, fh, writer, pending_rows):
        while pending_rows:
            writer.writerow(pending_rows.popleft())
        warn = fh.save()
        if warn:
            self._put("log", f"WARN: {warn}")

    def _close_run_files(self, fh, writer, pending_rows, analyzer, diag, meta=None, status=""):
        # The rows first; the metadata, which may wait for a dead drive, last.
        if fh is not None:
            warn = fh.close()
            if warn:
                self._put("log", f"WARN: {warn}")
        if analyzer is not None:
            try:
                warn = analyzer.flush()
                if warn:
                    self._put("log", f"WARN: {warn}")
            except Exception:
                pass
        warn = diag.close()
        if warn:
            self._put("log", f"WARN: {warn}")
        if meta is not None:
            warn = meta.finish(status or "finished")
            if warn:
                self._put("log", f"WARN: {warn}")

    def _point_values(self, f, R, X, f_act):
        try:
            calc = calculate_impedance_parameters(f_act, R, X)
            return calc[4], calc[1]          # Cp, D
        except Exception:
            return math.nan, math.nan

    def _destroy_window(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass                              # already gone

    def _close_after_run(self):
        """End of a run the user closed: the window goes, unless the heaters or
        the analyzer are not confirmed off - then it stays, so that the alarm is seen."""
        if self._heater_problems or self._analyzer_problems:
            self._closing_pending = False     # the next close leaves at once
            return
        self._destroy_window()

    def _on_closing(self):
        """First close: stop the run and wait for its shutdown. The worker is
        a daemon thread, so destroying the window before it is done would kill
        it before the instruments are made safe; only a second close, with its
        own warning, does that."""
        if not self.is_running and self.worker_done.is_set():
            self._destroy_window()
        elif self._closing_pending:
            if messagebox.askyesno("Force exit", self.FORCE_EXIT_QUESTION, icon='warning', default='no'):
                self._destroy_window()
        elif messagebox.askyesno("Exit", self.CLOSE_QUESTION):
            self._closing_pending = True
            self._close_deadline = time.monotonic() + self.CLOSE_WAIT_S
            self.lbl_status.config(text=self.CLOSE_WAIT_TEXT, bg=self.CLR_STABLE_WAIT)
            self.stop_measurement()
            self.root.after(100, self._poll_close_ready)

    def _poll_close_ready(self):
        if self.worker_done.is_set():
            self._close_after_run()
            return
        if self._close_deadline is not None and time.monotonic() >= self._close_deadline:
            self._close_deadline = None       # say it once
            self.log(f"WARN: still shutting down after {self.CLOSE_WAIT_S:g} s. The window closes "
                     "by itself when it is done; close it again to force an exit.")
        self.lbl_status.config(text=self.CLOSE_WAIT_TEXT, bg=self.CLR_STABLE_WAIT)
        self.root.after(100, self._poll_close_ready)


# =============================================================================
# STEP FREQUENCY SCAN ON THE CCR (Issue #53 T): helpers
# Setpoint list, adaptive rate + low-T caps, two-stage approach and the
# rolling-window stability test, embedded from Step_Frequency_Scan_E4980A_GUI.py
# (v1.7) and rewritten on top of the CCR COMMON BLOCK (rate_cap_for /
# parse_rate_table). Pure functions: tested without hardware.
# =============================================================================

MAX_SETPOINTS = 500
APPROACH_SIDES = ("two-stage", "below", "above")
APPROACH_SIDE_LABELS = {
    "two-stage": "Two-stage (nearest side)",
    "below": "Always from below",
    "above": "Always from above",
}
# Out of a run, a window this long of LS350 readings decides "stable".
WINDOW_MIN_POINTS = 5
# Opt-in rule (see the module docstring): the active heater output must also
# be flat over the window. Default limit in % of the range per minute.
HEATER_DRIFT_DEFAULT = 1.0


def parse_setpoint_list(text, cutoff_k):
    """'10, 20, 30' -> [10.0, 20.0, 30.0] in the order typed (repeats allowed,
    e.g. a hysteresis loop 10, 20, 10). Every value must be > 0 and below the
    safety cutoff."""
    out = []
    for tok in str(text).replace("\n", ",").replace(";", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            v = float(tok)
        except ValueError:
            raise ValueError(f'Setpoints: "{tok}" is not a number.') from None
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"Setpoint {tok} must be a positive number (K).")
        if v >= cutoff_k:
            raise ValueError(f"Setpoint {v:g} K is not below the safety cutoff {cutoff_k:g} K.")
        out.append(v)
    if not out:
        raise ValueError("The setpoint list is empty.")
    if len(out) > MAX_SETPOINTS:
        raise ValueError(f"At most {MAX_SETPOINTS} setpoints per run.")
    return out


def generate_setpoints(start, end, step):
    """Start / End / Step (K) -> inclusive list, either direction."""
    start, end, step = float(start), float(end), abs(float(step))
    if not all(math.isfinite(v) for v in (start, end, step)) or step <= 0:
        raise ValueError("Start, End and Step must be numbers and Step > 0.")
    n = int(math.floor(abs(end - start) / step + 1e-9))
    if n + 1 > MAX_SETPOINTS:
        raise ValueError(f"That gives more than {MAX_SETPOINTS} setpoints.")
    sign = 1.0 if end >= start else -1.0
    pts = [round(start + sign * k * step, 4) for k in range(n + 1)]
    if abs(pts[-1] - end) > 1e-6:
        pts.append(round(end, 4))
    return pts


def compute_step_rate(current_t, target_t, p, is_first_step=False):
    """Adaptive ramp rate for one setpoint (step module ADV-1 / RATE-2):
    proposed = |target - current| x step factor, floored by Min Rate, then
    capped by the low-T table at the coldest temperature crossed and by Max
    Rate; the first setpoint is slowed by the First-step factor.
    Returns (rate K/min, reason for the log)."""
    step = abs(target_t - current_t)
    proposed = step * p["step_factor"]
    coldest = min(current_t, target_t)
    cap = rate_cap_for(coldest, p["caps"], p["default_cap"])
    rate = min(max(proposed, p["min_rate"]), cap, p["max_rate"])
    reason = (f"step {step:.2f} K x {p['step_factor']:g} = {proposed:.2f} K/min, "
              f"low-T cap @ {coldest:.1f} K = {cap:g} K/min")
    if is_first_step and p["first_factor"] != 1.0:
        rate *= p["first_factor"]
        reason += f", first step x{p['first_factor']:g}"
    rate = max(0.001, min(rate, cap, p["max_rate"]))
    return rate, reason + f" -> {rate:.3f} K/min"


def capped_step_rate(requested, current_t, target_t, p, label=""):
    """The low-T table is a global envelope: it clamps every rate sent
    (fixed, adaptive and the slow approach). -> (rate, message or None)."""
    coldest = min(current_t, target_t)
    cap = rate_cap_for(coldest, p["caps"], p["default_cap"])
    if requested > cap:
        return cap, (f"{label} rate {requested:g} K/min capped to {cap:g} K/min "
                     f"by the low-T table @ {coldest:.1f} K")
    return requested, None


def choose_pre_target(temp, target, band, side):
    """Pre-target of the two-stage approach (STB-1 + ADV-2), or None for a
    direct slow approach. 'below' / 'above' force the slow final ramp to
    enter the setpoint from that side."""
    delta = target - temp
    if band <= 0:
        return None
    if side in ("below", "above"):
        on_side = (temp <= target) if side == "below" else (temp >= target)
        if on_side and abs(delta) <= band:
            return None
        return target + (-band if side == "below" else band)
    if abs(delta) > band:
        return target - math.copysign(band, delta)
    return None


def linear_slope_per_min(points):
    """Least-squares slope of [(t_s, y), ...] in y units per minute
    (pure Python: the Alpha-AN edition carries no numpy)."""
    n = len(points)
    if n < 2:
        return 0.0
    t0 = points[0][0]
    xs = [p[0] - t0 for p in points]
    ys = [p[1] for p in points]
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return 0.0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return sxy / sxx * 60.0


def window_stability(window, target, p):
    """Rolling-window stability test (step module STB-2), plus the opt-in
    heater rule. `window` holds (t_s, T_K, heater_pct) tuples.

    Stable when the window spans >= 95 % of Window (s) with at least
    WINDOW_MIN_POINTS readings, max |T - target| <= Tolerance and
    |dT/dt| <= Drift limit; with 'heater_rule' on, |d(heater %)/dt| must
    also be <= Heater drift limit. -> (ok, max_dev, drift, heater_drift)."""
    if len(window) < WINDOW_MIN_POINTS:
        return False, None, None, None
    span = window[-1][0] - window[0][0]
    max_dev = max(abs(w[1] - target) for w in window)
    drift = linear_slope_per_min([(w[0], w[1]) for w in window]) if span > 1e-6 else 0.0
    ok = (span >= 0.95 * p["soak"] and max_dev <= p["tol"] and abs(drift) <= p["drift"])
    hdrift = None
    if p.get("heater_rule"):
        hdrift = linear_slope_per_min([(w[0], w[2]) for w in window]) if span > 1e-6 else 0.0
        ok = ok and abs(hdrift) <= p["heater_drift"]
    return ok, max_dev, drift, hdrift


# Module columns appended to the COMMON BLOCK diagnostics file (user decision
# 20 Dec 2026: keep the wide pre-port diagnostics; more forensic data is
# better). Values come from readings the run already takes: no extra queries.
STEP_DIAG_EXTRA_COLUMNS = (
    ("Step", None), ("Target_K", "{:.4f}"), ("Phase", None),
    ("Ramp_Goal_K", "{:.4f}"), ("Ramp_Rate_K_min", "{:.4f}"),
    ("Heater1_W", "{:.5g}"), ("Heater2_W", "{:.5g}"),
    ("Freq_Hz", None), ("D", "{:.6e}"), ("Analyzer_Status", None),
    *CCR_DIAG_ACTIVE_PID_COLUMNS,
)


class DurableCSV:
    """CSV writer that saves every row and loses none when the disk is not
    available (CCRRowWriter). Used for the main data file and the
    stabilisation summary of this module (the diagnostics CSV is the
    COMMON BLOCK CCRDiagnosticsFile)."""

    def __init__(self):
        self.fh = None
        self.writer = None
        self.path = ""

    def open(self, path, comment_lines, header):
        self.path = path
        self.fh = CCRRowWriter(path)
        self.writer = csv.writer(self.fh)
        for line in comment_lines:
            self.writer.writerow([ascii_label(line)])
        self.writer.writerow([ascii_label(h) for h in header])
        self.fh.flush()
        return path

    def write(self, row):
        """Returns a one-off warning when buffering starts or ends."""
        if self.writer is None:
            return None
        self.writer.writerow(row)
        return self.fh.save()

    def close(self):
        """-> where rows went that could not be written, or None."""
        note = self.fh.close() if self.fh is not None else None
        self.fh = None
        self.writer = None
        return note


class _StepRun:
    """Mutable state of one run, owned by the worker thread."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


# =============================================================================
# GUI: CCR STEP FREQUENCY SCAN
# =============================================================================

class StepFreqScanCCRGUI(DielectricCCRBase):
    """Temperature-stepped dielectric scan on the CCR: at every setpoint the
    LS350 heater control (Out 1 only by default; optional Out 2 -> Out 1
    matched-power handover presets) ramps and stabilises the sample, then one
    full frequency sweep runs on the analyzer."""

    PROGRAM_VERSION = "1.1.9"
    _zones_told = False           # a live zone table waits for the LS350
    FILE_TAG = "CCR_Step"
    DEFAULT_SAMPLE = "CCR_Sample"
    ACCENT = '#B85A4A'
    HEADER_BADGE = ("CCR STEP SCAN", '#7A4996')
    READY_TEXT = "READY: CCR STEP FREQUENCY SCAN"
    GRAPH_TITLE = 'Live Spectrum, Cp at a Chosen f vs. Setpoint, and Temperature / Heater Traces'
    SUB2_MODES = (("T vs t", 'temp'), ("Heaters (%)", 'htr_pct'), ("Heaters (W)", 'htr_w'))
    CLOSE_QUESTION = "A step scan is running. Turn heaters OFF and exit?"
    CARD_DEFS = (
        ("Step", 'CLR_TEXT_DARK', 0, 0, 1),
        ("Setpoint", 'CLR_TEXT_DARK', 0, 1, 1),
        ("Stability", 'CLR_TEXT_DARK', 0, 2, 1),
        ("Sweep / f", 'CLR_TEXT_DARK', 0, 3, 1),
        ("Out 1", 'CLR_OUT1_TERRA', 1, 0, 1),
        ("Out 2", 'CLR_OUT2_BLUE', 1, 1, 1),
        ("LS340 A", 'CLR_LS340_A', 1, 2, 1),
        ("LS340 B", 'CLR_LS340_B', 1, 3, 1),
    )
    SERIES_KEYS = ('time', 'temp', 'sp', 'ta', 'tb', 'h1', 'h2', 'w1', 'w2')
    MAX_ANALYZER_MISSES = 3

    def __init__(self, root):
        self.WINDOW_TITLE = (f"Step Frequency Scan — CCR ({self.ANALYZER_NAME} + "
                             f"LS350 Dual-Heater + LS340) v{self.PROGRAM_VERSION} [experimental]")
        self.HEADER_TEXT = f"Step Frequency Scan — CCR ({self.ANALYZER_NAME} + LS350 + LS340)"
        self.INFO_LINES = (
            f"Frequency sweep at each stable setpoint ({ANALYZER_LONG}) | CCR",
            f"{self.ANALYZER_NAME} + LS350 Dual-Heater + LS340 A/B | experimental, untested",
        )
        self.WELCOME_TEXT = ("CCR Step Frequency Scan ready (experimental: not yet run on the "
                             "hardware). Scan & Identify VISA, Check T & IDN, enter the setpoints, Start.")
        self._init_common(root)
        self.spectrum = {'f': [], 'cp': [], 'd': [], 'target': None, 'done': False}
        self.step_cp = {}
        self.paused = False
        self.setpoints_text = None
        self.setpoint_lines = []
        self.setup_styles()
        self.create_widgets()
        if self._ui_ready:
            self._refresh_power_legend()
            self._on_rate_mode_changed()
            self._refresh_states()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        # Terminal output (print, warnings, tracebacks) also goes to the console.
        install_terminal_log(self)

    # ------------------------------------------------------- left panels

    def _entry_cell(self, frame, label, default, row_i, col_i, width=9):
        cell = ttk.Frame(frame, style='Card.TFrame')
        cell.grid(row=row_i, column=col_i, sticky='ew', padx=8, pady=2)
        ttk.Label(cell, text=f"{label}:").pack(side='left')
        e = ttk.Entry(cell, width=width, font=self.FONT_BASE, justify='center')
        e.insert(0, default)
        e.pack(side='right')
        self.entries[label] = e
        return e

    def _create_run_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='3. Setpoints & Stabilisation')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure((0, 1, 2), weight=1)

        gen = ttk.Frame(frame, style='Card.TFrame')
        gen.grid(row=0, column=0, columnspan=3, sticky='ew', padx=8, pady=2)
        ttk.Label(gen, text="From").pack(side='left')
        self.entries["Gen Start (K)"] = self._inline_entry(gen, "10", 6)
        ttk.Label(gen, text="to").pack(side='left')
        self.entries["Gen End (K)"] = self._inline_entry(gen, "100", 6)
        ttk.Label(gen, text="step").pack(side='left')
        self.entries["Gen Step (K)"] = self._inline_entry(gen, "10", 5)
        ttk.Label(gen, text="K").pack(side='left')
        self.gen_btn = ttk.Button(gen, text="Fill list", style='Small.TButton',
                                  command=self._generate_setpoints)
        self.gen_btn.pack(side='left', padx=6)
        _ToolTip(self.gen_btn, "Replace the setpoint list with From..To in Step K "
                               "(either direction). The list can then be edited by hand.")

        ttk.Label(frame, text="Setpoints (K, in run order, comma-separated; repeats allowed):",
                  style='Muted.TLabel').grid(row=1, column=0, columnspan=3, sticky='w', padx=8)
        self.setpoints_text = tk.Text(frame, font=self.FONT_SMALL, height=2, wrap='word',
                                      bg=self.CLR_CARD_BG, relief='solid', borderwidth=1)
        self.setpoints_text.insert('1.0', "10, 20, 30, 40, 50, 60, 70, 80, 90, 100")
        self.setpoints_text.grid(row=2, column=0, columnspan=3, sticky='ew', padx=8, pady=(0, 3))

        self._entry_cell(frame, "Tolerance (K)", "0.1", 3, 0)
        self._entry_cell(frame, "Window (s)", "120", 3, 1)
        self._entry_cell(frame, "Drift (K/min)", "0.05", 3, 2)
        self._entry_cell(frame, "Timeout (min)", "90", 4, 0)
        self._entry_cell(frame, "Poll (s)", "2", 4, 1)
        _ToolTip(self.entries["Timeout (min)"], "Stabilisation timeout (0 = wait forever). On a timeout "
                                                "the sweep still runs and the log + summary flag it.")

        hr = ttk.Frame(frame, style='Card.TFrame')
        hr.grid(row=5, column=0, columnspan=3, sticky='ew', padx=8, pady=2)
        self.heater_rule_var = tk.BooleanVar(value=False)
        self.heater_rule_cb = ttk.Checkbutton(hr, text="Also wait for a steady heater output, max",
                                              variable=self.heater_rule_var,
                                              command=self._refresh_states)
        self.heater_rule_cb.pack(side='left')
        self.entries["Heater drift (%/min)"] = self._inline_entry(hr, f"{HEATER_DRIFT_DEFAULT:g}", 5)
        ttk.Label(hr, text="%/min").pack(side='left')
        _ToolTip(self.heater_rule_cb,
                 "Optional, off by default. Besides T in band and flat, the active LS350 heater "
                 "output must be flat over the same window. While the PID integrator is still "
                 "settling the sensor can look steady but the heater power keeps changing, so the "
                 "weakly coupled sample keeps drifting into the sweep. A flat heater means the "
                 "stage is at steady state. The window restarts after a handover or range change.")

        self._add_save_row(frame, 6)

    def _create_action_bar(self, parent):
        btns = ttk.Frame(parent, style='Card.TFrame')
        btns.pack(fill='x', padx=6, pady=6)
        btns.grid_columnconfigure((0, 1, 2, 3), weight=1)
        self.start_button = ttk.Button(btns, text="Start Step Scan", style='Start.TButton',
                                       command=self.start_measurement)
        self.start_button.grid(row=0, column=0, sticky='ew', padx=3)
        self.pause_button = ttk.Button(btns, text="Pause", command=self._toggle_pause)
        self.pause_button.grid(row=0, column=1, sticky='ew', padx=3)
        _ToolTip(self.pause_button, "Pause: the setpoint is pinned where it is (ramp held), the "
                                    "stability clock stops; logging goes on. During a sweep the "
                                    "pause takes effect between frequency points.")
        self.skip_button = ttk.Button(btns, text="Skip", command=self._skip_step)
        self.skip_button.grid(row=0, column=2, sticky='ew', padx=3)
        _ToolTip(self.skip_button, "Skip: while stabilising, go to the next setpoint without a sweep; "
                                   "during a sweep, end this sweep early.")
        self.stop_button = ttk.Button(btns, text="Stop (Heaters Off)", style='Stop.TButton',
                                      command=self.stop_measurement)
        self.stop_button.grid(row=0, column=3, sticky='ew', padx=3)

    def _add_save_row(self, frame, row):
        r = ttk.Frame(frame, style='Card.TFrame')
        r.grid(row=row, column=0, columnspan=3, sticky='ew', padx=8, pady=2)
        ttk.Label(r, text="Save to:", style='Muted.TLabel').pack(side='left')
        self.lbl_save_dir = ttk.Label(r, text="(default: ./data)", style='Muted.TLabel')
        self.lbl_save_dir.pack(side='left', fill='x', expand=True, padx=6)
        self.open_dir_btn = ttk.Button(r, text="Open", style='Small.TButton', command=self._open_save_dir)
        self.open_dir_btn.pack(side='right', padx=(3, 0))
        self.browse_btn = ttk.Button(r, text="Browse...", command=self._browse_save_dir)
        self.browse_btn.pack(side='right')
        _ToolTip(self.browse_btn, "Folder for the main data file (with LS340 A/B), the diagnostics "
                                  "CSV, the metadata JSON, the stabilisation summary and one sweep "
                                  "file per setpoint.")

    def _create_extra_panels(self, parent, grid_row):
        self._create_ramp_panel(parent, grid_row)
        self._create_zone_panel(parent, grid_row + 1)

    def _create_ramp_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='4. Ramp, Approach & Safety')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure((0, 1, 2), weight=1)

        rm = ttk.Frame(frame, style='Card.TFrame')
        rm.grid(row=0, column=0, columnspan=3, sticky='ew', padx=8, pady=2)
        ttk.Label(rm, text="Rate:").pack(side='left')
        self.rate_mode_var = tk.StringVar(value="adaptive")
        self.rate_adaptive_rb = ttk.Radiobutton(rm, text="Adaptive", value="adaptive",
                                                variable=self.rate_mode_var,
                                                command=self._on_rate_mode_changed)
        self.rate_adaptive_rb.pack(side='left', padx=4)
        self.rate_fixed_rb = ttk.Radiobutton(rm, text="Fixed", value="fixed",
                                             variable=self.rate_mode_var,
                                             command=self._on_rate_mode_changed)
        self.rate_fixed_rb.pack(side='left', padx=4)
        self.entries["Fixed rate (K/min)"] = self._inline_entry(rm, "1.0", 6)
        ttk.Label(rm, text="K/min").pack(side='left')

        self._entry_cell(frame, "Step factor (1/min)", "0.1", 1, 0, width=6)
        self._entry_cell(frame, "Min rate", "0.1", 1, 1, width=6)
        self._entry_cell(frame, "Max rate", "2.0", 1, 2, width=6)
        self._entry_cell(frame, "First-step x", "0.5", 2, 0, width=6)
        _ToolTip(self.entries["Step factor (1/min)"],
                 "Adaptive rate = |target - T| x factor, floored by Min rate, capped by the low-T "
                 "table and Max rate (K/min). The first setpoint is slowed by First-step x.")

        ct = ttk.Frame(frame, style='Card.TFrame')
        ct.grid(row=3, column=0, columnspan=3, sticky='ew', padx=8, pady=2)
        ttk.Label(ct, text="Low-T caps:").pack(side='left')
        self.rate_table_entry = ttk.Entry(ct, width=28, font=self.FONT_TABLE)
        self.rate_table_entry.insert(0, RATE_TABLE_CCR_SLOW)
        self.rate_table_entry.pack(side='left', fill='x', expand=True, padx=4)
        _ToolTip(self.rate_table_entry, "Always on: clamps every rate sent to the LS350 (adaptive, "
                                        "fixed and approach) at the coldest temperature crossed "
                                        "('below_K:max_rate, ..., else:rate').")

        self._entry_cell(frame, "Approach band (K)", "2", 4, 0, width=6)
        self._entry_cell(frame, "Approach rate", "0.2", 4, 1, width=6)
        sd = ttk.Frame(frame, style='Card.TFrame')
        sd.grid(row=4, column=2, sticky='ew', padx=8, pady=2)
        self.approach_side_cb = ttk.Combobox(sd, values=[APPROACH_SIDE_LABELS[s] for s in APPROACH_SIDES],
                                             state='readonly', font=self.FONT_SMALL, width=22)
        self.approach_side_cb.set(APPROACH_SIDE_LABELS["two-stage"])
        self.approach_side_cb.pack(side='left', fill='x', expand=True)
        _ToolTip(self.approach_side_cb, "Two-stage: ramp at the step rate to Approach band short of "
                                        "the setpoint, then at Approach rate. 'Always from below/"
                                        "above' makes the slow ramp enter from that side "
                                        "(hysteresis-sensitive samples).")

        self._entry_cell(frame, "Safety Cutoff (K)", f"{HARD_TEMP_DEFAULT_K:g}", 5, 0, width=6)
        sf = ttk.Frame(frame, style='Card.TFrame')
        sf.grid(row=5, column=1, columnspan=2, sticky='ew', padx=8, pady=2)
        self.ls340_off_start_var = tk.BooleanVar(value=True)
        self.ls340_off_cb = ttk.Checkbutton(sf, text="Verify LS340 OFF", variable=self.ls340_off_start_var)
        self.ls340_off_cb.pack(side='left')
        _ToolTip(self.ls340_off_cb, "At Start, sends RANGE 0 to the LS340 if its heater is on, so "
                                    "the two controllers never fight.")
        self.tlimit_var = tk.BooleanVar(value=True)
        self.tlimit_cb = ttk.Checkbutton(sf, text="LS350 TLIMIT", variable=self.tlimit_var)
        self.tlimit_cb.pack(side='left', padx=(8, 0))
        _ToolTip(
            self.tlimit_cb,
            "Also writes Safety Max into the LS350 as its own cutoff. "
            "It works without the PC. The program never raises a limit that is already lower.",
        )

    def _create_zone_panel(self, parent, grid_row):
        frame = ttk.LabelFrame(parent, text='5. CCR Heater Zones (Out 1 default, Out 2 -> Out 1 handover optional)')
        frame.grid(row=grid_row, column=0, sticky='new', pady=4, padx=8)
        frame.grid_columnconfigure(0, weight=1)

        pf = ttk.Frame(frame, style='Card.TFrame')
        pf.grid(row=0, column=0, sticky='ew', padx=6, pady=3)
        self.preset_var = tk.StringVar(value=DEFAULT_CCR_PRESET)
        self.preset_cb = ttk.Combobox(pf, textvariable=self.preset_var, state='readonly',
                                      font=self.FONT_BASE, values=list(CCR_ZONE_PRESETS.keys()), width=38)
        self.preset_cb.pack(side='left', fill='x', expand=True)
        self.preset_cb.bind('<<ComboboxSelected>>', lambda e: self._on_preset_selected())

        rd = ttk.Frame(frame, style='Card.TFrame')
        rd.grid(row=1, column=0, sticky='ew', padx=6, pady=(0, 2))
        self.lbl_preset_desc = ttk.Label(rd, text=CCR_ZONE_PRESETS[DEFAULT_CCR_PRESET]["desc"],
                                         style='Muted.TLabel', wraplength=390, justify='left')
        self.lbl_preset_desc.pack(side='left', fill='x', expand=True)

        self.zone_table = ttk.Frame(frame, style='Card.TFrame')
        self.zone_table.grid(row=2, column=0, sticky='ew', padx=6, pady=2)
        for col, text in enumerate(("Up to K", "Htr", "P", "I", "D", "MOUT", "Rng")):
            ttk.Label(self.zone_table, text=text, style='Muted.TLabel').grid(row=0, column=col, padx=2)
        self.zone_rows = []
        for z in CCR_ZONE_PRESETS[DEFAULT_CCR_PRESET]["zones"]:
            self._add_compact_zone_row(z)

        z_ctrl = ttk.Frame(frame, style='Card.TFrame')
        z_ctrl.grid(row=3, column=0, sticky='ew', padx=6, pady=(2, 3))
        zb = ttk.Frame(z_ctrl, style='Card.TFrame')
        zb.pack(fill='x')
        zb.grid_columnconfigure((0, 1, 2), weight=1)
        self.zone_add_btn = ttk.Button(zb, text="+ Add", command=self._add_default_row)
        self.zone_add_btn.grid(row=0, column=0, sticky='ew', padx=2)
        self.zone_del_btn = ttk.Button(zb, text="- Remove", command=self._remove_zone_row)
        self.zone_del_btn.grid(row=0, column=1, sticky='ew', padx=2)
        self.zone_reset_btn = ttk.Button(zb, text="Reset", command=self._on_preset_selected)
        self.zone_reset_btn.grid(row=0, column=2, sticky='ew', padx=2)
        za = ttk.Frame(z_ctrl, style='Card.TFrame')
        za.pack(fill='x', pady=(2, 0))
        self.zone_apply_btn = ttk.Button(za, text="Apply live", command=self._apply_zones_live)
        self.zone_apply_btn.pack(side='left', padx=2)
        self.lbl_zone_apply_state = ttk.Label(za, text="", style='Muted.TLabel',
                                              wraplength=260, justify='left')
        self.lbl_zone_apply_state.pack(side='left', padx=(8, 2))

        self.lbl_power_legend = ttk.Label(
            frame, text="", style='Muted.TLabel', justify='left', wraplength=480,
        )
        self.lbl_power_legend.grid(row=4, column=0, sticky='w', padx=8, pady=(0, 1))
        _ToolTip(self.lbl_power_legend, lambda: format_ls350_range_tooltip(self._out1_htr_cfg))
        self.lbl_zone_status = ttk.Label(frame, text="Active zone: --", style='Bold.TLabel',
                                         foreground=self.CLR_ACCENT_GOLD)
        self.lbl_zone_status.grid(row=5, column=0, sticky='w', padx=8, pady=(0, 2))

        self._out1_htr_cfg = None
        self.lbl_out1_limit = ttk.Label(frame, text=OUT1_LIMIT_NOT_READ, style='Bold.TLabel')
        self.lbl_out1_limit.grid(row=6, column=0, sticky='w', padx=8, pady=(2, 1))

        lim_r1 = ttk.Frame(frame, style='Card.TFrame')
        lim_r1.grid(row=7, column=0, sticky='ew', padx=6, pady=(1, 1))
        self.htr_edit_var = tk.BooleanVar(value=False)
        self.htr_edit_cb = ttk.Checkbutton(
            lim_r1, text="Change Out 1 current limit",
            variable=self.htr_edit_var, command=self._refresh_states,
        )
        self.htr_edit_cb.pack(side='left')
        _ToolTip(self.htr_edit_cb, "When ticked, writes the chosen Out 1 current limit (HTRSET 1) with both heaters off and checks the read-back before heating. When unticked, HTRSET 1 is never written. This limit stays in the LS350 after the run, also for other programs.")
        ttk.Label(lim_r1, text="Max current:").pack(side='left', padx=(8, 2))
        self.htr_cur_var = tk.StringVar(value="1 A")
        self.htr_cur_cb = ttk.Combobox(
            lim_r1, textvariable=self.htr_cur_var, state='readonly',
            font=self.FONT_SMALL, values=list(OUT1_CURRENT_CHOICES), width=8,
        )
        self.htr_cur_cb.pack(side='left', padx=2)
        self.htr_cur_cb.bind('<<ComboboxSelected>>', lambda e: self._refresh_states())

        lim_r2 = ttk.Frame(frame, style='Card.TFrame')
        lim_r2.grid(row=8, column=0, sticky='ew', padx=6, pady=(1, 1))
        ttk.Label(lim_r2, text="User current (A):").pack(side='left')
        self.htr_user_entry = ttk.Entry(lim_r2, width=6, font=self.FONT_SMALL)
        self.htr_user_entry.insert(0, "1.0")
        self.htr_user_entry.pack(side='left', padx=(2, 8))
        self.htr_user_entry.bind('<KeyRelease>', lambda e: self._refresh_htr_limit_preview())
        ttk.Label(lim_r2, text="Heater rated for (W):").pack(side='left')
        self.htr_rated_entry = ttk.Entry(lim_r2, width=6, font=self.FONT_SMALL)
        self.htr_rated_entry.pack(side='left', padx=2)
        self.htr_rated_entry.bind('<KeyRelease>', lambda e: self._refresh_htr_limit_preview())
        _ToolTip(self.htr_rated_entry, "Optional Out 1 heater rating in watts. Checked before connecting when changing the limit, and also checked against the LS350 read-back at Start even with the box off.")

        self.lbl_htr_limit_preview = ttk.Label(frame, text="", style='Muted.TLabel', justify='left')
        self.lbl_htr_limit_preview.grid(row=9, column=0, sticky='w', padx=8, pady=(0, 2))

        opt_r1 = ttk.Frame(frame, style='Card.TFrame')
        opt_r1.grid(row=10, column=0, sticky='ew', padx=6, pady=(1, 1))
        self.smooth_zone_var = tk.BooleanVar(value=False)
        self.smooth_zone_cb = ttk.Checkbutton(
            opt_r1, text="Keep heater power at a zone change",
            variable=self.smooth_zone_var,
        )
        self.smooth_zone_cb.pack(side='left')
        _ToolTip(
            self.smooth_zone_cb,
            "At a zone change on the same output and same range, measure HTR? before and "
            "0.3 s after sending the new PID, shift MOUT to keep the heater power steady, "
            "then ramp MOUT linearly to the new zone's MOUT.",
        )

        opt_r2 = ttk.Frame(frame, style='Card.TFrame')
        opt_r2.grid(row=11, column=0, sticky='ew', padx=6, pady=(1, 4))
        self.scale_pid_var = tk.BooleanVar(value=False)
        self.scale_pid_cb = ttk.Checkbutton(
            opt_r2, text="Match P and MOUT to the current limit",
            variable=self.scale_pid_var,
        )
        self.scale_pid_cb.pack(side='left')
        _ToolTip(
            self.scale_pid_cb,
            "Scale Out 1 P and MOUT from the 1 A table to the current limit L read back "
            "from LS350 HTRSET? 1 (x 1/L for current display, x 1/L^2 for power display). "
            "I, D, and Out 2 are unchanged; the table on screen does not change.",
        )

    # zone table (same as the CCR heating T-scan)
    def _add_compact_zone_row(self, z):
        ub, heater, o1, o2 = z
        r = len(self.zone_rows) + 1
        active = o2 if heater == 2 else o1
        widgets = []
        e_ub = ttk.Entry(self.zone_table, width=6, font=self.FONT_TABLE, justify='center')
        e_ub.insert(0, "" if ub == "" or ub is None else (ub if isinstance(ub, str) else f"{ub:g}"))
        e_ub.grid(row=r, column=0, padx=2, pady=1)
        e_ub.bind('<KeyRelease>', lambda _e: self._refresh_zone_dirty(), add='+')
        e_ub.bind('<FocusOut>', lambda _e: self._refresh_zone_dirty(), add='+')
        widgets.append(e_ub)
        htr_var = tk.StringVar(value="Out 2" if heater == 2 else "Out 1")
        htr_cb = ttk.Combobox(self.zone_table, textvariable=htr_var, values=["Out 1", "Out 2"],
                              state='readonly', font=self.FONT_TABLE, width=5)
        htr_cb.grid(row=r, column=1, padx=2, pady=1)
        htr_cb.bind('<<ComboboxSelected>>', lambda _e: self._refresh_zone_dirty(), add='+')
        try:
            htr_var.trace_add('write', lambda *_a: self._refresh_zone_dirty())
        except Exception:
            pass
        widgets.append(htr_cb)
        cells = {}
        for col, (key, val, width) in enumerate((
            ('p', active[0], 5), ('i', active[1], 4), ('d', active[2], 3), ('mout', active[3], 5),
        ), start=2):
            e = ttk.Entry(self.zone_table, width=width, font=self.FONT_TABLE, justify='center')
            e.insert(0, val if isinstance(val, str) else f"{val:g}")
            e.grid(row=r, column=col, padx=1, pady=1)
            e.bind('<KeyRelease>', lambda _e: self._refresh_zone_dirty(), add='+')
            e.bind('<FocusOut>', lambda _e: self._refresh_zone_dirty(), add='+')
            widgets.append(e)
            cells[key] = e
        rv = tk.StringVar(value=active[4] if isinstance(active[4], str) else str(int(active[4])))
        rcb = ttk.Combobox(self.zone_table, textvariable=rv, values=['5', '4', '3', '2', '1'],
                           state='readonly', font=self.FONT_TABLE, width=2)
        rcb.grid(row=r, column=6, padx=2, pady=1)
        rcb.bind('<<ComboboxSelected>>', lambda _e: self._refresh_zone_dirty(), add='+')
        try:
            rv.trace_add('write', lambda *_a: self._refresh_zone_dirty())
        except Exception:
            pass
        _ToolTip(rcb, lambda: format_ls350_range_tooltip(self._out1_htr_cfg))
        widgets.append(rcb)
        self.zone_rows.append({'ub': e_ub, 'htr_var': htr_var, 'htr_cb': htr_cb,
                               'cells': cells, 'range_var': rv, 'range_cb': rcb, 'widgets': widgets})

    def _add_default_row(self):
        if self.is_running and self.zone_rows:
            last = self.zone_rows[-1]
            heater = 2 if last['htr_var'].get() == "Out 2" else 1
            tup = (
                last['cells']['p'].get(), last['cells']['i'].get(),
                last['cells']['d'].get(), last['cells']['mout'].get(),
                last['range_var'].get(),
            )
            self._add_compact_zone_row(("", heater, tup, tup))
        else:
            self._add_compact_zone_row(CCR_ZONE_PRESETS[self.preset_var.get()]["zones"][-1])
        if self._ui_ready:
            self._refresh_states()

    def _remove_zone_row(self):
        if len(self.zone_rows) <= 1:
            self.log("At least one zone is required.")
            return
        for w in self.zone_rows.pop()['widgets']:
            w.destroy()
        if self._ui_ready:
            self._refresh_states()

    def _on_preset_selected(self):
        preset = CCR_ZONE_PRESETS[self.preset_var.get()]
        old_rt = self.rate_table_entry.get()
        old_cut = self.entries["Safety Cutoff (K)"].get()
        while self.zone_rows:
            for w in self.zone_rows.pop()['widgets']:
                w.destroy()
        for z in preset["zones"]:
            self._add_compact_zone_row(z)
        new_rt = preset["rate_table"]
        new_cut = f"{preset['max_temp']:g}"
        self.rate_table_entry.delete(0, 'end')
        self.rate_table_entry.insert(0, new_rt)
        self.entries["Safety Cutoff (K)"].delete(0, 'end')
        self.entries["Safety Cutoff (K)"].insert(0, new_cut)
        self.lbl_preset_desc.config(text=preset["desc"])
        self.log(f"Preset loaded: {self.preset_var.get()}")
        for note in preset_change_messages(
            old_cut, new_cut, cutoff_label="Safety Cutoff",
            old_rate_table=old_rt, new_rate_table=new_rt, rate_table_label="Low-T caps",
        ):
            self.log(note)
        self._refresh_states()

    def _refresh_power_legend(self):
        self.lbl_power_legend.config(
            text=format_ls350_range_legend(
                self._out1_htr_cfg, ranges=(5, 4), include_out2_note=True
            )
        )

    def _refresh_htr_limit_preview(self):
        self.lbl_htr_limit_preview.config(
            text=format_out1_limit_preview(
                self.htr_edit_var.get(),
                self.htr_cur_var.get(),
                self.htr_user_entry.get(),
                self.htr_rated_entry.get(),
            )
        )

    def _show_out1_limit(self, htr_cfg):
        if htr_cfg is None:
            self._out1_htr_cfg = None
            self.lbl_out1_limit.config(text=OUT1_LIMIT_NOT_READ)
        else:
            self._out1_htr_cfg = dict(htr_cfg)
            read_at = self._out1_htr_cfg.get("read_at") or datetime.now().strftime("%H:%M")
            self.lbl_out1_limit.config(text=format_out1_limit_line(self._out1_htr_cfg, read_at))
        self._refresh_power_legend()

    def _live_target_k(self):
        if getattr(self, '_run_target_k', None) is not None:
            return self._run_target_k
        try:
            cutoff = float(self.entries["Safety Cutoff (K)"].get())
            pts = parse_setpoint_list(self.setpoints_text.get('1.0', 'end'), cutoff)
            return max(pts) if pts else None
        except Exception:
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
            (row['ub'].get(), row['htr_var'].get(), *(c.get() for c in row['cells'].values()),
             row['range_var'].get())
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
        raw_rows = [
            {
                "ub": row['ub'].get(),
                "htr": row['htr_var'].get(),
                "p": row['cells']['p'].get(),
                "i": row['cells']['i'].get(),
                "d": row['cells']['d'].get(),
                "mout": row['cells']['mout'].get(),
                "range": row['range_var'].get(),
            }
            for row in self.zone_rows
        ]
        zones, self._last_zone_max_row = validate_compact_zone_rows(raw_rows)
        return zones

    def _apply_zones_live(self):
        if not self.is_running or self.stop_event.is_set():
            return
        try:
            zones = self._collect_zones()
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
            return
        self.cmd_queue.put(("apply_zones", zones))
        self.log("Queued live zone table update (applied at the next reading).")
        self._refresh_zone_dirty()

    def _create_sub2_extra_lines(self):
        self.line_sub2_h1, = self.ax_sub2.plot([], [], color=self.CLR_OUT1_TERRA, linewidth=1.4, label='Out 1 (Main)')
        self.line_sub2_h2, = self.ax_sub2.plot([], [], color=self.CLR_OUT2_BLUE, linewidth=1.4, label='Out 2 (Sample)')
        self.line_sub2_target, = self.ax_sub2.plot([], [], color=self.CLR_MUTED, linewidth=1.0,
                                                   linestyle='--', label='Setpoint')

    # ------------------------------------------------------- small GUI helpers

    def _generate_setpoints(self):
        try:
            pts = generate_setpoints(self.entries["Gen Start (K)"].get(),
                                     self.entries["Gen End (K)"].get(),
                                     self.entries["Gen Step (K)"].get())
        except ValueError as e:
            self.log(f"ERROR: {e}")
            return
        self.setpoints_text.delete('1.0', 'end')
        self.setpoints_text.insert('1.0', ", ".join(f"{v:g}" for v in pts))
        self.log(f"Setpoint list filled: {len(pts)} setpoints.")

    def _on_rate_mode_changed(self):
        fixed = self.rate_mode_var.get() == "fixed"
        if not self.is_running:
            self._set_state(self.entries["Fixed rate (K/min)"], fixed)
            for key in ("Step factor (1/min)", "Min rate", "Max rate", "First-step x"):
                self._set_state(self.entries[key], not fixed)

    def _refresh_states(self):
        if not self._ui_ready:
            return
        idle = not self.is_running
        for w in (self.tlimit_cb, self.ls340_off_cb, self.rate_adaptive_rb, self.rate_fixed_rb,
                  self.heater_rule_cb, self.gen_btn):
            self._set_state(w, idle)
        self._set_state(self.rate_table_entry, idle)
        self._set_state(self.approach_side_cb, idle, readonly_when_on=True)
        self._set_state(self.preset_cb, idle, readonly_when_on=True)
        self._set_state(self.zone_reset_btn, idle)
        self._set_state(self.zone_add_btn, True)
        self._set_state(self.zone_del_btn, len(self.zone_rows) > 1)
        self._set_state(self.zone_apply_btn, self.is_running and not self.stop_event.is_set())
        self._refresh_zone_dirty()
        edit_htr = self.htr_edit_var.get() and idle
        self._set_state(self.htr_edit_cb, idle)
        self._set_state(self.htr_cur_cb, edit_htr, readonly_when_on=True)
        self._set_state(self.htr_user_entry, edit_htr and self.htr_cur_var.get() == "User")
        self._set_state(self.htr_rated_entry, idle)
        self._set_state(self.smooth_zone_cb, idle)
        self._set_state(self.scale_pid_cb, idle)
        self._refresh_htr_limit_preview()
        self._set_state(self.pause_button, self.is_running)
        self._set_state(self.skip_button, self.is_running)
        try:
            self.setpoints_text.config(
                state='normal' if idle else 'disabled',
                bg=self.CLR_CARD_BG if idle else '#DDD3CA',
                fg=self.CLR_TEXT_DARK if idle else '#8F837A',
            )
        except Exception:
            pass
        self._refresh_common_states()
        if idle:
            self._on_rate_mode_changed()
            self._set_state(self.entries["Heater drift (%/min)"], self.heater_rule_var.get())

    def _show_check_heaters(self, payload):
        self.present["Setpoint"].config(text=f"SP {payload['sp']:.3f} K")

    def _toggle_pause(self):
        if not self.is_running:
            return
        self.cmd_queue.put(("resume" if self.paused else "pause", None))

    def _skip_step(self):
        if self.is_running:
            self.cmd_queue.put(("skip", None))
            self.log("Skip requested.")

    # ------------------------------------------------------- start / stop

    def _collect_step_config(self):
        """Setpoints, stabilisation, rate and safety parameters (validated)."""
        def num(key):
            text = self.entries[key].get().strip()
            try:
                v = float(text)
            except ValueError:
                raise ValueError(f'{key}: "{text}" is not a number.') from None
            if not math.isfinite(v):
                raise ValueError(f'{key}: "{text}" is not a finite number.')
            return v

        cutoff = num("Safety Cutoff (K)")
        setpoints = parse_setpoint_list(self.setpoints_text.get('1.0', 'end'), cutoff)
        side = next((s for s, lbl in APPROACH_SIDE_LABELS.items()
                     if lbl == self.approach_side_cb.get()), "two-stage")
        caps, default_cap = parse_rate_table(self.rate_table_entry.get().strip() or RATE_TABLE_CCR_SLOW)
        step = {
            'setpoints': setpoints, 'cutoff': cutoff,
            'tol': num("Tolerance (K)"), 'soak': num("Window (s)"), 'drift': num("Drift (K/min)"),
            'stab_timeout': num("Timeout (min)"), 'poll': num("Poll (s)"),
            'heater_rule': bool(self.heater_rule_var.get()),
            'heater_drift': num("Heater drift (%/min)"),
            'adaptive': self.rate_mode_var.get() == "adaptive",
            'fixed_rate': num("Fixed rate (K/min)"),
            'step_factor': num("Step factor (1/min)"), 'min_rate': num("Min rate"),
            'max_rate': num("Max rate"), 'first_factor': num("First-step x"),
            'rate_table': self.rate_table_entry.get().strip() or RATE_TABLE_CCR_SLOW,
            'caps': caps, 'default_cap': default_cap,
            'app_band': num("Approach band (K)"), 'app_rate': num("Approach rate"),
            'approach_side': side,
            'ls340_off_start': bool(self.ls340_off_start_var.get()),
            'tlimit': bool(self.tlimit_var.get()),
            'zones': self._collect_zones(), 'preset_name': self.preset_var.get(),
            'smooth_zone': bool(getattr(self, 'smooth_zone_var', None) and self.smooth_zone_var.get()),
            'scale_pid_to_limit': bool(getattr(self, 'scale_pid_var', None) and self.scale_pid_var.get()),
        }
        validate_step_config(step)
        return step

    def start_measurement(self):
        if self.is_running or not self.worker_done.is_set():
            return
        try:
            out1_code, out1_user, out1_rated_w = validate_out1_limit_inputs(
                self.htr_edit_var.get(),
                self.htr_cur_var.get(),
                self.htr_user_entry.get(),
                self.htr_rated_entry.get(),
            )
        except ValueError as e:
            self.log(f"ERROR starting measurement: {e}")
            self._beep()
            self.lbl_status.config(text=f"ERROR: {str(e)[:60]}", bg=self.CLR_ACCENT_RED)
            return
        try:
            cfg = self._common_start_config()
            cfg.update(self._collect_step_config())
            if self.htr_edit_var.get():
                cfg['change_out1_limit'] = True
                cfg['out1_limit_code'] = out1_code
                cfg['out1_user_current'] = out1_user
            if out1_rated_w is not None:
                cfg['out1_rated_w'] = out1_rated_w
            sps = cfg['setpoints']
            cfg['params']['temp_program'] = (
                f"CCR step scan: Lakeshore 350 input {cfg['input']} heater zones, "
                f"{len(sps)} setpoints {sps[0]:g} .. {sps[-1]:g} K, "
                f"preset {cfg['preset_name']}; Lakeshore 340 A/B in the main file")
            self.paused = False
            self._applied_zones = list(cfg['zones'])
            self._zones_told = False         # a live table waits for the LS350
            self._zone_applied_text = ""
            self._run_target_k = max(sps)
            self._launch_worker(cfg, self.SERIES_KEYS,
                                f"RUNNING CCR STEP SCAN: {len(sps)} SETPOINTS", self.CLR_OK_GREEN)
        except Exception as e:
            self.log(f"ERROR starting the step scan: {e}")
            messagebox.showerror("Start Error", str(e))

    def stop_measurement(self):
        if self.is_running and not self.stop_event.is_set():      # one click is enough
            self.log("Stopping the CCR step scan (heaters off after the current reading/point)...")
            self.stop_event.set()
            self.cmd_queue.put(("stop", None))
            self._show_stopping()

    def _show_stopping(self):
        """STOPPING... on the banner, and _refresh_states() greys out the button,
        until the run has ended."""
        if getattr(self, '_ui_ready', False):
            self.lbl_status.config(text="STOPPING...")
            self._refresh_states()

    def _stopped_early(self):
        """Stop pressed during the start-up? Checked between its steps."""
        if not self.stop_event.is_set():
            return False
        self._put("log", "Stopped during the start-up; heaters were never turned on.")
        return True

    def _prepare_run_storage(self, freqs, series_keys):
        super()._prepare_run_storage(freqs, series_keys)
        self.series['target'] = []
        self.spectrum = {'f': [], 'cp': [], 'd': [], 'target': None, 'done': False}
        self.step_cp = {f: {'T': [], 'cp': [], 'd': []} for f in self.frequencies}

    # ------------------------------------------------------- I/O worker thread

    def _note_heater_change(self, what, **values):
        meta = getattr(self, "_run_meta", None)
        if meta is None:
            return
        t0 = getattr(self, "_run_t_start", None)
        elapsed = max(0.0, time.time() - t0) if t0 else 0.0
        warn = record_heater_change(meta, elapsed, what, **values)
        if warn:
            self._put("log", f"WARN: {warn}")

    def _run_worker(self, cfg):
        """Owns the analyzer, LS350 and LS340 sessions for the whole run."""
        ls350 = LS350Control()
        ls340 = LS340Reader(resource_manager=ls350.rm)
        analyzer = None
        main_f, summ_f = DurableCSV(), DurableCSV()
        diag = CCRDiagnosticsFile(extra_columns=STEP_DIAG_EXTRA_COLUMNS)  # Issue #53 M
        meta = CCRRunMetadata()
        idns = {}
        run = None
        set_keep_awake(True)
        outcome = "error"
        try:
            if ls350.rm is None:
                raise ConnectionError("PyVISA is not available.")
            idn350 = ls350.connect(cfg['ls350_visa'], timeout_ms=5000)
            ls350.clear_status()
            idns['LS350'] = idn350
            self._put("log", f"LS350 connected: {idn350}")
            inp = cfg['input']
            itype = ls350.get_input_type(inp)
            if itype['units'] != 1:
                raise RuntimeError(f"LS350 Input {inp} is in {LS350Control.UNITS.get(itype['units'])}, not Kelvin.")
            if itype['sensor'] == 2 and min(cfg['setpoints']) < PT100_MIN_USEFUL_K:
                self._put("log", (f"WARN: Input {inp} is a platinum RTD (PT-100). Below about "
                                  f"{PT100_MIN_USEFUL_K:g} K it barely changes resistance, so "
                                  "setpoints below that cannot be controlled on this sensor."))
            rdgst0 = ls350.get_reading_status(inp)
            if rdgst0:
                raise RuntimeError(f"LS350 Input {inp} reading invalid at start ({rdgst0}).")

            if self._stopped_early():
                outcome = "stopped before the first setpoint"
                return
            if cfg['ls340_visa']:
                err340 = ls340.try_connect(cfg['ls340_visa'], timeout_ms=2000)
                if err340:
                    self._put("log", (f"WARN: LS340 not answering ({err340}). The run goes on; "
                                      "rows get LS340 = NaN, LS340_Dropout = 1; recovery retried "
                                      "(30 s, backing off to 5 min)."))
                else:
                    try:
                        ls340.clear_status()
                        self._put("log", f"LS340 connected (A/B logged): {ls340.idn}")
                        if cfg['ls340_off_start']:
                            rng340 = ls340.get_heater_range()
                            if rng340 != 0:
                                ls340.ensure_heater_off()
                                self._put("log", f"LS340 heater was R{rng340}; forced OFF (RANGE 0).")
                    except Exception as e:
                        self._put("log", f"WARN: LS340 heater check failed ({e}); continuing.")
            idns['LS340'] = (ls340.idn or None) if cfg['ls340_visa'] else "not used"

            if self._stopped_early():
                outcome = "stopped before the first setpoint"
                return
            analyzer = self.ADAPTER(stop_event=self.stop_event)
            a_idn = analyzer.open(cfg['params'])
            idns[self.ANALYZER_NAME] = a_idn
            self._put("log", f"{self.ANALYZER_NAME} connected and configured: {a_idn}")
            self._put("log", self._analyzer_summary(cfg['params']))
            for w in getattr(analyzer, 'open_warnings', ()):
                self._put("log", f"WARN: {w}")
            if self.stop_event.is_set():
                outcome = "stopped before the first setpoint"
                self._put("log", "Stopped before the first setpoint; heaters were never turned on.")
                return

            self._put("out1_limit", None)
            out1_changed = False
            if cfg.get('change_out1_limit'):
                htr_cfg, lim_msg = ls350.apply_out1_limit(
                    cfg['out1_limit_code'], cfg.get('out1_user_current', 0.0)
                )
                out1_changed = bool(getattr(ls350, "last_out1_limit_changed", False))
                self._put("log", lim_msg)
                self._put("out1_limit", dict(htr_cfg, read_at=datetime.now().strftime("%H:%M")))
                if self._stopped_early():
                    outcome = "stopped before the first setpoint"
                    return
            else:
                htr_cfg = ls350.get_heater_setup(1)
                self._put("out1_limit", dict(htr_cfg, read_at=datetime.now().strftime("%H:%M")))
            check_out1_rated_power(htr_cfg, cfg.get('out1_rated_w'))
            try:
                htr2_disp = ls350.get_heater_setup(2)['display']
            except Exception:
                htr2_disp = None
            disp2 = htr2_disp == 2
            disp1 = htr_cfg['display'] == 2
            out1_full_w = out1_full_power(htr_cfg['resistance'], htr_cfg['max_current'], htr_cfg['user_current'])
            scale_on = bool(cfg.get('scale_pid_to_limit'))
            if scale_on:
                for note in out1_scale_start_notes(htr_cfg):
                    self._put("log", note)
            if htr_cfg['resistance'] != 1:
                self._put("log", "WARNING: LS350 Output 1 HTRSET is 50 ohm, but the CCR heaters are 25 ohm. "
                                 "Set HTRSET 1 to 25 ohm on the front panel.")
            scaled_ok = scale_on and out1_limit_scale_factor(htr_cfg) is not None
            for note in out1_start_notes(htr_cfg):
                if not (scaled_ok and note.startswith("The preset PID is meant for 1 A.")):
                    self._put("log", note)
            out2_full_w = out2_full_power(OUT2_DEFAULT_RESISTANCE)
            zones = list(cfg['zones'])
            run_outputs = tuple(sorted({n for z in zones for n in HEATER_OUTPUTS[z[1]]}))
            for n in run_outputs:
                code, msg = ls350.get_heater_status(n)
                if code != 0:
                    raise RuntimeError(f"LS350 Out {n} heater fault HTRST? {code}: {msg}")
            t0 = ls350.get_temperature(inp)
            if t0 >= cfg['cutoff']:
                raise RuntimeError(f"Current temperature {t0:.2f} K is already >= safety cutoff {cfg['cutoff']:g} K.")
            max_target = max(cfg['setpoints'])
            # "From above" goes past the setpoint first: check the highest
            # temperature the run really ramps to.
            highest, t_prev = max_target, t0
            for sp in cfg['setpoints']:
                pre = choose_pre_target(t_prev, sp, cfg['app_band'], cfg['approach_side'])
                if pre is not None and pre < cfg['cutoff']:
                    highest = max(highest, pre)
                t_prev = sp
            if cfg['tlimit']:
                eff_tl, _, tl_msg = ls350.apply_tlimit(inp, cfg['cutoff'])
                self._put("log", tl_msg)
            else:
                eff_tl = self._log_hardware_tlimit(ls350, inp, highest, cfg['cutoff'])
            status_warns = []
            for w in ls350.start_warnings(inp, highest, cfg['cutoff'], tlimit_k=eff_tl):
                self._put("log", f"WARN: {w}")
                if w.startswith(ls350.START_STATUS_WARNING_PREFIXES):
                    status_warns.append(w)
            pw_warn = (out1_low_power_warning(out1_full_w, highest)
                       if 1 in run_outputs and highest > t0 else None)
            if pw_warn:
                self._put("log", f"WARN: {pw_warn}")
                status_warns.append(pw_warn)
            if status_warns:
                self._put("status", (" | ".join(status_warns), self.CLR_STABLE_WAIT))

            # Files before heaters (Issue #53 L + M: main file with LS340 A/B,
            # diagnostics CSV, metadata JSON; plus the stabilisation summary).
            run = _StepRun(
                cfg=cfg, ls350=ls350, ls340=ls340, analyzer=analyzer, inp=inp,
                zones=zones, run_outputs=run_outputs, hstate=HandoverState(),
                out1_full_w=out1_full_w, out2_full_w=out2_full_w, disp1=disp1, disp2=disp2,
                htr_cfg=htr_cfg,
                main=main_f, diag=diag, meta=meta, summary=summ_f, t_start=time.time(),
                ls350_misses=0, ls350_invalid=0, state340={}, last_htr_err={1: 0, 2: 0}, events=[],
                step_idx=0, target=t0, ramp_goal=t0, ramp_rate=1.0, ramping=False, held_sp=None,
                phase="START", paused=False, skip=False, window_reset=False,
                last_status=0.0, n_points=0,
            )
            run.start_warning = " | ".join(status_warns)
            self._open_step_files(run, idns)
            self._run_meta = meta
            self._run_t_start = run.t_start
            hs_warn = meta.update(
                heater_settings=build_heater_settings(
                    preset=cfg['preset_name'],
                    zones=zones,
                    mode="zones",
                    htr_cfg=htr_cfg,
                    out1_limit_changed=out1_changed,
                    rate_asked=cfg['max_rate'] if cfg['adaptive'] else cfg['fixed_rate'],
                    rate_applied=None if cfg['adaptive'] else cfg['fixed_rate'],
                    rate_cap_on=bool(cfg['adaptive']),
                    rate_table=cfg['rate_table'],
                    lag_guard=False,
                    match_pid_to_limit=bool(cfg.get('scale_pid_to_limit')),
                    keep_power_at_zone_change=bool(cfg.get('smooth_zone')),
                    start_record=getattr(ls350, "start_record", None),
                    out2_display=htr2_disp,
                ),
                heater_changes=[],
            )
            if hs_warn:
                self._put("log", f"WARN: {hs_warn}")

            if self._stopped_early():
                outcome = "stopped before the first setpoint"
                return
            # Safe start: heaters OFF -> OUTMODE -> pinned setpoints -> PID/MOUT/RANGE
            for n in (1, 2):
                ls350.set_heater_range(n, 0)
                ls350.set_mout(n, 0.0)
            # Prepare the output that heats first last (30 Dec 2026): on a
            # Model 350 with firmware 1.7, OUTMODE on the same input may clear
            # the other output's input (likely, not proven).
            first = HEATER_OUTPUTS[zones[select_zone(zones, t0)][1]]
            for n in sorted(run_outputs, key=lambda n: n in first):
                ls350.prepare_output(n, inp)
            run.both_allowed = False
            if any(z[1] == 3 for z in zones):
                want = ls350.INPUT_NUMBERS[inp]
                if any(ls350.get_output_mode(n)["input"] != want for n in (1, 2)):
                    raise RuntimeError(
                        f"The LS350 did not let input {inp} control Out 1 and Out 2 together. "
                        "Use one output per zone."
                    )
                run.both_allowed = True
            ls350.pin_setpoints(run_outputs, t0)
            hs = run.hstate
            init_idx = select_zone(zones, t0)
            init_z = zones[init_idx]
            active_outs = HEATER_OUTPUTS[init_z[1]]
            for n in (1, 2):
                if n not in active_outs:
                    ls350.pin_idle(n, t0, stop_ramp_first=True)
            sent_notes = []
            for n in active_outs:
                zcfg = init_z[2] if n == 1 else init_z[3]
                mval = 0.0 if zcfg[3] == MOUT_AUTO else float(zcfg[3])
                p_send, m_send = scale_out1_pid_mout(
                    n, zcfg[0], mval, htr_cfg, enabled=scale_on,
                )
                ls350.send_output_settings(n, p_send, zcfg[1], zcfg[2], m_send, zcfg[4])
                hs.active_range[n] = int(zcfg[4])
                hs.active_mout[n] = m_send
                if scale_on and n == 1 and (p_send, m_send) != (float(zcfg[0]), mval):
                    sent_notes.append(f"Out 1 sent P{p_send:g}/I{zcfg[1]:g}/D{zcfg[2]:g} MOUT={m_send:g}% R{zcfg[4]}")
            hs.active_zone = init_idx
            hs.active_output = active_outs[0] if len(active_outs) == 1 else None
            record_active_zone_spec(hs, init_z)
            self._put("zone", f"Active zone {init_idx + 1} (<= {init_z[0]:g} K)")
            extra_s = ("; " + "; ".join(sent_notes)) if sent_notes else ""
            self._put("log", f"START ZONE {init_idx + 1} at T={t0:.3f} K (setpoint pinned at T).{extra_s}")

            sps = cfg['setpoints']
            for i, target in enumerate(sps):
                if self.stop_event.is_set():
                    break
                run.step_idx = i + 1
                self._put("step", (i + 1, len(sps), target))
                self._put("log", f"--- Step {i + 1}/{len(sps)}: setpoint {target:g} K ---")
                t_begin = datetime.now()
                result, elapsed, rate = self._ramp_and_stabilise(run, target, first=(i == 0))
                self._write_summary(run, target, rate, t_begin, elapsed, result)
                if result == "stopped" or self.stop_event.is_set():
                    break
                if result == "skipped":
                    self._put("log", f"Setpoint {target:g} K skipped: no sweep taken.")
                    continue
                if result == "timeout":
                    self._put("log", f"WARNING: STABILISATION TIMEOUT at {target:g} K after "
                                     f"{elapsed / 60.0:.1f} min; sweeping anyway (unattended-run "
                                     "policy). Check this setpoint!")
                self._sweep(run, target, i + 1)
                if self.stop_event.is_set():
                    break
            if self.stop_event.is_set():
                outcome = "stopped by user"
            else:
                outcome = "complete"
                self._put("log", f"Step scan complete: {len(sps)} setpoints.")
                self._put("status", ("COMPLETE: ALL SETPOINTS DONE (HEATERS OFF)", self.CLR_OK_GREEN))
        except SafetyCutoffReached as exc:
            outcome = f"safety cutoff: {exc}"
            self._put("log", f"SAFETY CUTOFF: {exc} Heaters off.")
            self._put("status", ("SAFETY CUTOFF (HEATERS OFF)", self.CLR_ACCENT_RED))
        except Exception as exc:
            if type(exc).__name__ == "StopRequested":
                outcome = "stopped while connecting"
                self._put("log", "Stopped while connecting; heaters were never turned on.")
            else:
                outcome = f"error: {exc}"
                self._put("error", str(exc))
        finally:
            set_keep_awake(False)
            probs = safe_shutdown(ls350=ls350, ls340=ls340, keithley=None,
                                  turn_off_ls350=True, turn_off_ls340=False, close_sessions=True)
            self._heater_problems = [p for p in probs if p.startswith(("RANGE", "LS350"))]
            if analyzer is not None:
                a_probs = list(analyzer.close() or ())
                a_probs, probs, _sent = last_resort_ifc(
                    ls350, analyzer.off_again(), a_probs, probs,
                    log_fn=lambda m: self._put("log", m))
                if a_probs or getattr(analyzer, 'idn', True):   # never set up: an older alarm stays
                    self._analyzer_problems = list(a_probs)
                self._heater_problems = [p for p in probs if p.startswith(("RANGE", "LS350"))]
                probs = probs + a_probs
                try:
                    warn = analyzer.flush()
                    if warn:
                        self._put("log", f"WARN: {warn}")
                except Exception:
                    pass
            if probs:
                self._put("log", f"CRITICAL SHUTDOWN WARNINGS: {'; '.join(probs)}")
            else:
                self._put("log", f"Shutdown clean: LS350 heaters OFF, {self.ANALYZER_NAME} parked, sessions closed.")
            for f in (main_f, summ_f, diag):
                warn = f.close()
                if warn:
                    self._put("log", f"WARN: {warn}")
            warn = meta.finish(outcome, points_measured=run.n_points if run is not None else 0,
                               shutdown_warnings=probs)
            if warn:
                self._put("log", f"WARN: {warn}")
            self._run_meta = None
            self._run_t_start = None
            self.worker_done.set()
            self._put("done", None)

    # ------------------------------------------------------- worker: files

    def _open_step_files(self, run, idns):
        """Files before heaters, as every _CCR module (Issue #53 L + M): the
        main data file (module columns + CCR_MAIN_COLUMNS, CCR header line),
        <data>_diagnostics.csv and <data>_metadata.json; plus this module's
        stabilisation summary. The sweep files open per setpoint."""
        cfg = run.cfg
        main_path = cfg['filepath']
        summ_path = os.path.join(cfg['out_dir'], f"{cfg['base']}_StabSummary.csv")
        prog = f"{os.path.basename(__file__)} v{self.PROGRAM_VERSION}"
        sps = ", ".join(f"{v:g}" for v in cfg['setpoints'])
        header_lines = [
            f"# PICA CCR module: {prog} (CCR step frequency scan, dual-heater T-control)",
            f"# Sample: {cfg['sample']} | Setpoints (K): {sps}",
            f"# LS350: {idns.get('LS350')} (In {run.inp}) | {ls340_header_text(run.ls340)} | "
            f"{self.ANALYZER_NAME}: {idns.get(self.ANALYZER_NAME)}",
            "# " + self._analyzer_summary(cfg['params']),
            f"# LS340 labels: A = {cfg['label_a']}, B = {cfg['label_b']}",
        ]
        run.main.open(main_path, header_lines + [
            ccr_header_line(__file__, self.PROGRAM_VERSION, main_path),
            f"# Also: {os.path.basename(summ_path)} (stabilisation summary), "
            f"{cfg['base']}_S<step>_<T>K_FreqScan* (one sweep per setpoint)",
        ], ["Timestamp", "Elapsed_s", "Step", "Target_K", "Phase", "T_Sample_LS350_K",
            "Setpoint_K", "Measuring", "Freq_Hz", "dT_Read_K", "Cp_F", "D", "Analyzer_Status",
            *CCR_MAIN_COLUMNS])
        self._put("log", f"Main data file: {main_path}")
        try:
            run.diag.open(main_path, [ln.lstrip("# ") for ln in header_lines], measured="Cp_F")
            self._put("log", f"Diagnostics CSV: {run.diag.path}")
        except Exception as e:
            self._put("log", f"WARN: could not open the diagnostics file: {e}")
        run.summary.open(summ_path, [f"# PICA CCR module: {prog} - stabilisation summary"],
                         ["Step", "Setpoint_K", "Ramp_rate_K_min", "Approach_mode", "Start_time",
                          "End_time", "Stabilisation_s", "Outcome"])
        params = {k: v for k, v in cfg.items()
                  if k not in ('params', 'caps', 'zones', 'default_cap')}
        params['analyzer'] = dict(cfg['params'])
        params['zones'] = [list(z) for z in cfg['zones']]
        warn = run.meta.start(main_path, __file__, self.PROGRAM_VERSION, params, idns, passive_mode=None)
        if not warn:
            files = dict(run.meta.data.get('files', {}))
            files['stabilisation_summary'] = os.path.basename(summ_path)
            files['sweeps'] = f"{cfg['base']}_S<step>_<T>K_FreqScan*"
            warn = run.meta.update(files=files, module_kind="CCR step frequency scan (T-control)")
        self._put("log", f"WARN: {warn}" if warn else f"Metadata JSON: {run.meta.path}")
        self._put("log", f"Stabilisation summary: {os.path.basename(summ_path)}")

    def _write_summary(self, run, target, rate, t_begin, elapsed, outcome):
        side = run.cfg['approach_side']
        warn = run.summary.write([run.step_idx, f"{target:.4f}", f"{rate:.3f}", side,
                                  t_begin.strftime("%Y-%m-%d %H:%M:%S"),
                                  datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                  f"{elapsed:.1f}", outcome])
        if warn:
            self._put("log", f"WARN: {warn}")

    # ------------------------------------------------------- worker: commands

    def _drain_commands(self, run):
        """Stop / pause / resume / skip / live zones. Pause pins the setpoint."""
        if self._zones_told and self._switch is None and run.hstate.active_zone is not None:
            self._zones_told = False      # the LS350 now has the new table
            self._put("zones_applied", (list(run.zones), datetime.now().strftime("%H:%M:%S")))
        while True:
            try:
                ctype, payload = self.cmd_queue.get_nowait()
            except queue.Empty:
                return
            if ctype == "stop":
                self.stop_event.set()
            elif ctype == "skip":
                run.skip = True
                if run.paused:                # else the next setpoint starts "paused"
                    run.paused = False
                    self._put("pause_state", False)
                    self._put("log", "Skip while paused: the pause is cleared.")
            elif ctype == "pause" and run.skip:
                self._put("log", "Pause ignored: a skip is being carried out. Press Pause again.")
            elif ctype == "apply_zones":
                new_zones = list(payload)
                if any(z[1] == 3 for z in new_zones) and not getattr(run, "both_allowed", False):
                    self._put(
                        "log",
                        "WARN: Live zone table refused: both outputs on one input "
                        "were not verified at Start. Keeping the current zone table.",
                    )
                    self._put("zones_refused", "both outputs on one input were not verified at Start.")
                else:
                    begin_live_zone_reload(run.hstate, run.zones)
                    run.zones = new_zones
                    run.run_outputs = tuple(sorted({n for z in run.zones for n in HEATER_OUTPUTS[z[1]]}))
                    self._put("log", "Zone table taken over: " + format_zone_table_text(run.zones))
                    self._put("zones_taken", list(run.zones))
                    self._zones_told = True
                    self._note_heater_change("live_zones", zones=format_zone_rows(run.zones))
                    run.events.append("zone_table_applied")
            elif ctype == "pause" and not run.paused:
                run.paused = True
                self._hold_setpoint(run, True)
                self._put("pause_state", True)
                self._put("log", "PAUSED by user (setpoint held, stability clock stopped).")
            elif ctype == "resume" and run.paused:
                run.paused = False
                self._hold_setpoint(run, False)
                self._put("pause_state", False)
                self._put("log", "RESUMED.")

    def _active_outputs(self, run):
        hs = run.hstate
        if hs.active_output in (1, 2):
            return (hs.active_output,)
        if hs.active_zone is not None and hs.active_zone < len(run.zones):
            return HEATER_OUTPUTS[run.zones[hs.active_zone][1]]
        return run.run_outputs

    def _hold_setpoint(self, run, hold):
        """Pause: pin the active setpoint where the ramp has it. Resume: ramp
        on from there to the current goal at the current rate, also in a sweep
        when the setpoint had not arrived yet (stabilisation timeout)."""
        try:
            outs = self._active_outputs(run)
            sp = run.ls350.get_setpoint(outs[0])
            if hold:
                run.held_sp = sp
                run.ls350.pin_setpoints(outs, sp)
            elif run.ramping or abs(sp - run.ramp_goal) > 0.001:
                run.held_sp = None
                for n in outs:
                    run.ls350.start_ramp_single(n, run.ramp_goal, run.ramp_rate, sp)
            else:
                run.held_sp = None
                run.ls350.pin_setpoints(outs, run.ramp_goal)
        except Exception as e:
            self._put("log", f"WARN: {'pause' if hold else 'resume'} setpoint write failed ({e}).")

    def _set_ramp(self, run, goal, rate):
        """Ramp the active output(s) from the present setpoint to `goal`. If a
        command is lost, the whole start is sent again once the LS350 answers;
        a setpoint that is far from T by then starts at T, never at the goal."""
        run.ramp_goal, run.ramp_rate, run.ramping = float(goal), float(rate), True
        lost = refused = 0
        waiting = False
        while not self.stop_event.is_set():
            outs = self._active_outputs(run)
            try:
                sp = run.ls350.get_setpoint(outs[0])
                if lost:
                    t = run.ls350.get_temperature(run.inp)
                    if run.ls350.get_reading_status(run.inp) or not (math.isfinite(t) and t > 0):
                        if not waiting:
                            waiting = True
                            self._put("log", "The LS350 answers but its reading is not valid: the "
                                             "ramp starts as soon as it is.")
                            self._put("status", ("WAITING FOR A VALID TEMPERATURE", self.CLR_ACCENT_RED))
                        self._wait_or_stop(2.0)       # no valid T yet
                        continue
                    if abs(sp - t) > 2.0:
                        sp = t
                for n in outs:
                    run.ls350.start_ramp_single(n, goal, rate, sp)
                return
            except ValueError:
                refused += 1                          # a bad setting, or one garbled reply
                if refused >= self.MAX_SWITCH_REFUSED:
                    raise
                lost += 1
            except Exception as e:
                lost += 1
                if not self._wait_ls350_back(run.ls350, e):
                    return

    # ------------------------------------------------------- worker: one reading

    def _tick(self, run, point=None):
        """One controller reading: LS350 + LS340, the dual-heater logic, one
        row in the main file and one in the diagnostics file, a 'tpoint' for
        the plot. -> (T, heater % of the active output) or None on a read
        miss. Raises after MAX_LS350_MISSES misses, at the safety cutoff or
        when the LS350 turned an active heater range off by itself."""
        ls350, inp, hs, cfg = run.ls350, run.inp, run.hstate, run.cfg
        t = math.nan
        try:
            t = ls350.get_temperature(inp)
            rdgst = ls350.get_reading_status(inp)
            act = hs.active_output or 1
            sp = ls350.get_setpoint(act)
            htr = {1: ls350.get_heater_output(1), 2: ls350.get_heater_output(2)}
            rng = {1: ls350.get_heater_range(1), 2: ls350.get_heater_range(2)}
            run.ls350_misses = 0
        except Exception as le:
            run.ls350_misses += 1
            self._put("log", f"WARN LS350 read miss {run.ls350_misses}/{self.MAX_LS350_MISSES}: {le}")
            self._check_cutoff(ls350, inp, t, cfg['cutoff'])     # KRDG? itself may have been good
            if run.ls350_misses >= self.MAX_LS350_MISSES:
                self._wait_ls350_back(ls350, le)
                run.ls350_misses = 0
                return None
            self._wait_or_stop(0.5)
            return None
        # DO NOT make an LS340 fault stop this run. Intended (user rule, 23 Dec 2026):
        # the LS340 is only a side log (cold head / sample stage). It sometimes stops
        # answering while the LS350 and the measurement are still fine, and stopping
        # would throw away a good run. Its columns become NaN with the dropout flag
        # and it is retried by itself. Only the LS350 (sample T, heaters) or the
        # measuring instrument may end a run.
        ta, tb, sa, sb = run.ls340.read_ab()
        self._note_ls340(run.ls340, run.state340)
        requested = run.ls340.is_requested
        if not requested:
            sa = sb = "not used"
        events = run.events
        run.events = []
        if hs.post_switch_remaining > 0:
            events.append("post_switch")
            hs.post_switch_remaining -= 1
        for n in run.run_outputs:
            try:
                code, msg = ls350.get_heater_status(n)
                if code != run.last_htr_err.get(n, 0):
                    run.last_htr_err[n] = code
                    if code != 0:
                        self._put("log", f"ERROR LS350 Out {n} HTRST? {code}: {msg}")
                        events.append(f"out{n}_htrst_{code}")
                    else:
                        self._put("log", f"LS350 Out {n} heater fault cleared.")
            except Exception:
                pass
        t_valid = (not rdgst) and math.isfinite(t)
        if self._link_gap:                    # nothing was seen meanwhile
            self._link_gap, self._link_tries = False, 0
            self._link_tries = 0
            run.window_reset = True
            hs.out1_sat_since = hs.out2_sat_since = None
        range_off = [] if self._switch else self._unexpected_range_off(ls350, hs, rng)
        if range_off:
            events.append("heater_range_off_" + "_".join(f"out{n}" for n in range_off))
        if t_valid:
            run.ls350_invalid = 0
        if t_valid and not range_off:
            self._heater_logic(run, t, sp, htr, rng, events)
        elif not t_valid:
            run.ls350_invalid = getattr(run, "ls350_invalid", 0) + 1
            events.append(f"ls350_invalid_{run.ls350_invalid}")
        dropout = run.ls340.dropout            # Issue #53 I: NaN + flag, run goes on
        if dropout:
            events.append("ls340_dropout")

        elapsed = time.time() - run.t_start
        w1 = watts_from_output(htr[1], range_power(rng[1], run.out1_full_w), display_is_power=run.disp1)
        w2 = watts_from_output(htr[2], range_power(rng[2], run.out2_full_w), display_is_power=run.disp2)
        z_num = "" if hs.active_zone is None else str(hs.active_zone + 1)
        stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        phase = "PAUSED" if run.paused else run.phase
        p = point or {}
        # The main file has no RDGST column: an invalid reading is NaN, not 0 K
        # (the diagnostics file keeps the raw value with its status).
        t_ok = t if t_valid else math.nan
        t_main = 0.5 * (p['t_before'] + t_ok) if 't_before' in p else t_ok
        f_txt = freq_tag(p['f']) if 'f' in p else ""
        cp_txt = fmt_or_nan(p['cp'], ".6e") if 'cp' in p else ""
        d_txt = fmt_or_nan(p['d'], ".6e") if 'd' in p else ""
        st_txt = str(p['status']) if 'status' in p else ""
        warn = run.main.write([
            stamp, f"{elapsed:.2f}", run.step_idx, f"{run.target:.4f}", phase,
            fmt_or_nan(t_main, ".4f"), f"{sp:.4f}", 1 if point else 0, f_txt,
            fmt_or_nan(t_ok - p['t_before'], ".4f") if 't_before' in p else "",
            cp_txt, d_txt, st_txt,
            *ccr_main_values(ta, tb, dropout),
        ])
        if warn:
            self._put("log", f"WARN: {warn}")
        warn = run.diag.write({
            'stamp': stamp, 'elapsed': elapsed, 't350': t, 'st350': rdgst or "OK",
            'sp': sp, 'out': hs.active_output or "both",
            'h1': htr[1], 'r1': rng[1], 'h2': htr[2], 'r2': rng[2],
            'ta': ta, 'tb': tb, 'sa': sa, 'sb': sb, 'meas': p.get('cp'),
            'zone': z_num, 'dropout': dropout, 'event': "; ".join(events),
        }, extra={
            'Step': run.step_idx, 'Target_K': run.target, 'Phase': phase,
            'Ramp_Goal_K': run.ramp_goal,
            'Ramp_Rate_K_min': run.ramp_rate if run.ramping else 0.0,
            'Heater1_W': w1, 'Heater2_W': w2, 'Freq_Hz': f_txt,
            'D': p.get('d'), 'Analyzer_Status': st_txt,
            **active_pid_diag_values(ls350, hs, rng=rng),
        })
        if warn:
            self._put("log", f"WARN: {warn}")
        self._put("tpoint", {
            'time': elapsed, 'temp': t, 'sp': sp, 'target': run.target, 'ta': ta, 'tb': tb,
            'sa': sa, 'sb': sb, 'h1': htr[1], 'h2': htr[2], 'rng': rng, 'w1': w1, 'w2': w2,
        })
        if t_valid and t >= cfg['cutoff']:
            raise SafetyCutoffReached(f"LS350 sample at {t:.3f} K >= {cfg['cutoff']:g} K.")
        if range_off:
            raise RuntimeError(self._range_off_text(range_off, hs, t, rdgst))
        # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
        # it does not make sense for our setups. A sensor or controller can give bad
        # readings for a while and then recover, and a stop throws away a good run.
        # Bad readings are only logged and flagged. While they last the software
        # cutoff cannot see the temperature, so check the heater if this is logged.
        if not t_valid and (run.ls350_invalid in (1, 3) or run.ls350_invalid % 10 == 0):
            bad_reason = rdgst or f"non-finite T={t}"
            self._put("log", f"WARN LS350 bad reading, {run.ls350_invalid} in a row: {bad_reason}")
        act_out = hs.active_output or 1
        return t, htr.get(act_out, 0.0), not t_valid

    def _heater_logic(self, run, t_after, sp, htr, rng, event_parts):
        """Dual-heater logic of the CCR heating T-scan, once per reading:
        idle output pinned, MOUT ramp-down, handover / upshift / zone change.
        Any switch restarts the stability window."""
        ls350, inp, hs = run.ls350, run.inp, run.hstate
        if hs.active_output in (1, 2) and self._switch is None:
            idle_out = 2 if hs.active_output == 1 else 1
            if idle_out in run.run_outputs:
                try:
                    ls350.pin_idle(idle_out, t_after, stop_ramp_first=False)
                except Exception:
                    pass
        for n_b, m_b in mout_bleed_due(hs):
            try:
                ls350.set_mout(n_b, m_b)
            except Exception as e:
                self._put("log", f"WARN: MOUT {n_b} ramp-down write failed ({e}); retrying next reading.")
                continue
            hs.active_mout[n_b] = m_b
            if mout_bleed_reached(hs, n_b, m_b):
                end_b = mout_bleed_target(hs, n_b)
                stop_mout_bleed(hs, n_b)
                if end_b <= 0.0:
                    event_parts.append(f"mout{n_b}_ramped_to_0")
                    self._put("log", f"MOUT {n_b} ramped to 0 %: the PID loop now holds the heater on its own.")
                else:
                    event_parts.append(f"mout{n_b}_ramped_to_{end_b:g}")
                    self._put("log", f"MOUT {n_b} ramped to {end_b:g} %.")
        action = self._switch or handover_decision(
            hs, run.zones, t_after, sp, htr,
            out1_full_w=run.out1_full_w, out2_full_w=run.out2_full_w,
            display_is_power=(run.disp1, run.disp2), tol=run.cfg['tol'],
        )
        if action is not None:
            action.setdefault("zones", run.zones)      # the table and ranges it was decided with
            action.setdefault("rng", dict(rng))
            try:
                kind = action["action"]
                changed = True
                scale_on = bool(run.cfg.get('scale_pid_to_limit'))
                htr_cfg = getattr(run, 'htr_cfg', None)
                if kind == "handover":
                    if not self._switch:
                        consume_live_reload_override(hs)
                    f_out, t_out = action["from_output"], action["to_output"]
                    if not action.get("limit_scaled"):
                        p_h, m_h = scale_out1_pid_mout(
                            t_out, action["pid"][0], action["mout"], htr_cfg,
                            enabled=scale_on, scale_mout=(not action.get("mout_auto")),
                        )
                        action["pid"] = (p_h, action["pid"][1], action["pid"][2])
                        action["mout"] = m_h
                        action["limit_scaled"] = True
                    ramping = run.ramping and not run.paused
                    # Paused or in a sweep: the setpoint stays where it is.
                    held = run.held_sp if run.paused and run.held_sp is not None else sp
                    (ls350.retry_handover if self._switch else ls350.handover)(
                        from_output=f_out, to_output=t_out, control_input=inp,
                        pid=action["pid"], mout_to=action["mout"], range_to=action["range"],
                        target_k=run.ramp_goal if ramping else held, rate_k_min=run.ramp_rate,
                        current_temp=t_after, carry_sp=sp, ramping=ramping,
                    )
                    hs.active_zone = action["zone_idx"]
                    hs.active_output = t_out
                    hs.active_range[f_out] = 0
                    hs.active_range[t_out] = action["range"]
                    hs.active_mout[f_out] = 0.0
                    hs.active_mout[t_out] = action["mout"]
                    record_active_zone_spec(hs, action["zones"][action["zone_idx"]])
                    stop_mout_bleed(hs, f_out)
                    if action.get("mout_auto"):
                        start_mout_bleed(hs, t_out, action["mout"])
                    else:
                        stop_mout_bleed(hs, t_out)
                    if f_out == 2 and t_out == 1:
                        hs.out2_latched_off = True
                    hs.post_switch_remaining = 2
                    tag = f"handover_O{f_out}_to_O{t_out}"
                    event_parts.append(tag)
                    self._put("zone", f"Active zone {action['zone_idx'] + 1} (Out {t_out} R{action['range']})")
                    self._put("log", f"HANDOVER {tag} @ {t_after:.3f} K ({action['reason']}), "
                              f"P{action['pid'][0]:g}/I{action['pid'][1]:g}/D{action['pid'][2]:g}, "
                              f"MOUT={action['mout']:g}%"
                              + (f" ramps to 0 over {MOUT_BLEED_S:g} s" if t_out in hs.mout_bleed else ""))
                    self._note_heater_change(
                        "handover", from_output=f_out, to_output=t_out, zone=action["zone_idx"] + 1,
                        range=action["range"], P=action["pid"][0], I=action["pid"][1], D=action["pid"][2],
                        MOUT=action["mout"], reason=action["reason"],
                    )
                elif kind == "upshift":
                    r_old, r_new = action["from_range"], action["to_range"]
                    if "settings" not in action:      # P is scaled once, not again at a retry
                        p_old, i_old, d_old = ls350.get_pid(1)
                        p_new = round(bumpless_p(p_old, r_old, r_new, display_is_power=run.disp1), 2)
                        m_new = rescale_mout(hs.active_mout.get(1, 0.0),
                                             range_power(r_old, run.out1_full_w),
                                             range_power(r_new, run.out1_full_w),
                                             display_is_power=run.disp1)
                        action["settings"] = (p_new, i_old, d_old, m_new)
                    p_new, i_old, d_old, m_new = action["settings"]
                    ls350.send_output_settings(1, p_new, i_old, d_old, m_new, r_new)
                    hs.forced_range_override[1] = r_new
                    hs.active_range[1] = r_new
                    hs.active_mout[1] = m_new
                    if 1 in hs.mout_bleed:
                        end_old = mout_bleed_target(hs, 1)
                        end_new = rescale_mout(
                            end_old,
                            range_power(r_old, run.out1_full_w),
                            range_power(r_new, run.out1_full_w),
                            display_is_power=run.disp1,
                        )
                        start_mout_bleed(hs, 1, m_new, end=end_new)
                    hs.post_switch_remaining = 2
                    tag = f"upshift_R{r_old}_to_R{r_new}"
                    event_parts.append(tag)
                    self._put("log", f"AUTO-UPSHIFT {tag} @ {t_after:.3f} K")
                    self._note_heater_change(
                        "upshift", output=1, from_range=r_old, to_range=r_new,
                        P=p_new, I=i_old, D=d_old, MOUT=m_new, reason=action["reason"],
                    )
                elif kind == "zone":
                    idx = action["zone_idx"]
                    z = action["zones"][idx]
                    a_outs = HEATER_OUTPUTS[z[1]]
                    if not self._switch and zone_settings_unchanged(hs, z, old_zones=action["zones"]):
                        changed = False
                        hs.active_zone = idx
                        hs.active_output = a_outs[0] if len(a_outs) == 1 else None
                        record_active_zone_spec(hs, z)
                        self._put("zone", f"Active zone {idx + 1} (<= {z[0]:g} K)")
                        self._put("log", f"ZONE {idx + 1} @ {t_after:.3f} K: settings unchanged (no command sent).")
                    else:
                        if not self._switch:
                            consume_live_reload_override(hs)
                        for n in (1, 2):
                            if n not in a_outs:
                                ls350.set_heater_range(n, 0)
                                ls350.set_mout(n, 0.0)
                                hs.active_range[n] = 0
                                hs.active_mout[n] = 0.0
                                stop_mout_bleed(hs, n)
                        sent_z = []
                        sent_outs = {}
                        for n in a_outs:
                            zcfg = z[2] if n == 1 else z[3]
                            r_old = action["rng"].get(n, hs.active_range.get(n, zcfg[4]))
                            # kept for a retry: a live zone table clears the override
                            r_new = action.setdefault("zone_range", {}).setdefault(
                                n, max(int(zcfg[4]), hs.forced_range_override.get(n, 0)))
                            fw = run.out1_full_w if n == 1 else run.out2_full_w
                            p_new, m_fixed = self._zone_settings(zcfg, r_new, fw, run.disp1 if n == 1 else run.disp2)
                            p_raw, m_raw_fixed = p_new, m_fixed
                            p_new, m_fixed = scale_out1_pid_mout(
                                n, p_new, m_fixed, htr_cfg, enabled=scale_on,
                            )
                            if zcfg[3] == MOUT_AUTO:
                                m_new = rescale_mout(hs.active_mout.get(n, 0.0),
                                                     range_power(r_old, fw), range_power(r_new, fw),
                                                     display_is_power=(run.disp1 if n == 1 else run.disp2))
                            else:
                                m_new = m_fixed
                            # scaled once per change, not again when it is finished later
                            m_new = action.setdefault("zone_mout", {}).setdefault(n, m_new)
                            ls350.prepare_output(n, inp)
                            if r_old == 0:
                                if run.ramping and not run.paused:
                                    ls350.start_ramp_single(n, run.ramp_goal, run.ramp_rate, sp)
                                else:
                                    ls350.pin_idle(n, sp, stop_ramp_first=True)
                            if run.cfg.get('smooth_zone') and r_old > 0 and r_old == r_new:
                                m_sent, m_end = apply_zone_output_smooth(
                                    ls350, hs, action, n,
                                    p_new, zcfg[1], zcfg[2], m_new, r_new,
                                    zcfg[3] == MOUT_AUTO,
                                    lambda msg: self._put("log", msg),
                                )
                                hs.active_range[n] = r_new
                                hs.active_mout[n] = m_sent
                                start_mout_bleed(hs, n, m_sent, end=m_end)
                            else:
                                ls350.send_output_settings(n, p_new, zcfg[1], zcfg[2], m_new, r_new)
                                hs.active_range[n] = r_new
                                hs.active_mout[n] = m_new
                                m_sent = m_new
                                if zcfg[3] == MOUT_AUTO:
                                    start_mout_bleed(hs, n, m_new)
                                else:
                                    stop_mout_bleed(hs, n)
                            sent_outs[str(n)] = {"P": p_new, "I": zcfg[1], "D": zcfg[2], "MOUT": m_sent, "range": r_new}
                            if scale_on and n == 1 and (p_new, m_fixed) != (p_raw, m_raw_fixed):
                                sent_z.append(f"Out 1 sent P{p_new:g}/I{zcfg[1]:g}/D{zcfg[2]:g} MOUT={m_sent:g}% R{r_new}")
                        hs.active_zone = idx
                        hs.active_output = a_outs[0] if len(a_outs) == 1 else None
                        record_active_zone_spec(hs, z)
                        hs.post_switch_remaining = 2
                        event_parts.append(f"zone_{idx + 1}")
                        self._put("zone", f"Active zone {idx + 1} (<= {z[0]:g} K)")
                        extra_z = ("; " + "; ".join(sent_z)) if sent_z else ""
                        self._put("log", f"ZONE {idx + 1} @ {t_after:.3f} K{extra_z}")
                        self._note_heater_change(
                            "zone", zone=idx + 1, up_to_K=float(z[0]), heater=int(z[1]),
                            outputs=sent_outs, reason=action["reason"],
                        )
                if changed:
                    run.window_reset = True
                if action["zones"] is not run.zones:      # table changed meanwhile
                    begin_live_zone_reload(hs, action["zones"])
                self._switch = None
            except Exception as e:
                self._switch = self._switch_failed(action, e)
                event_parts.append(f"{action['action']}_not_finished")

    # ------------------------------------------------------- worker: ramp + stabilise

    def _ramp_and_stabilise(self, run, target, first=False):
        """Two-stage approach + rolling-window stability (+ opt-in heater
        rule), timeout, pause and skip. -> (outcome, elapsed_s, rate)."""
        cfg = run.cfg
        run.target = target
        run.skip = False
        reading = None
        while reading is None and not self.stop_event.is_set():
            reading = self._tick(run)
            if reading is not None and reading[2]:      # invalid: never plan a ramp on it
                reading = None
                self._wait_or_stop(cfg['poll'])
        if reading is None:
            return "stopped", 0.0, 0.0
        temp = reading[0]
        if cfg['adaptive']:
            rate, reason = compute_step_rate(temp, target, cfg, is_first_step=first)
            self._put("log", f"Adaptive ramp rate: {reason}")
        else:
            rate, msg = capped_step_rate(cfg['fixed_rate'], temp, target, cfg, "Fixed")
            if msg:
                self._put("log", msg)
            self._put("log", f"Fixed ramp rate: {rate:g} K/min.")
        app_rate, msg = capped_step_rate(cfg['app_rate'], temp, target, cfg, "Approach")
        if msg:
            self._put("log", msg)
        pre = choose_pre_target(temp, target, cfg['app_band'], cfg['approach_side'])
        if pre is not None and not (0 < pre < cfg['cutoff']):
            self._put("log", f"WARN: pre-target {pre:.3f} K is not usable; direct slow approach instead.")
            pre = None
        banner = None

        def show(text, colour):
            nonlocal banner
            warning = getattr(run, "start_warning", "") if first else ""
            if warning:                       # stays readable on the way to setpoint 1
                text = f"{text} | {warning}"
            banner = (text, colour)           # shown again after a pause
            self._put("status", banner)

        if pre is not None:
            run.phase = "PRE_RAMP"
            self._set_ramp(run, pre, rate)
            pre_heating = pre > temp
            self._put("log", f"Stage 1: ramp {rate:g} K/min to pre-target {pre:.3f} K "
                             f"({cfg['app_band']:g} K short of {target:g} K).")
            show(f"RAMPING TO {target:g} K (pre-target {pre:.2f} K)", self.CLR_ACCENT_RED)
        else:
            run.phase = "FINAL_APPROACH"
            pre_heating = False
            self._set_ramp(run, target, app_rate)
            self._put("log", f"Within the approach band: slow approach {app_rate:g} K/min to {target:g} K.")
            show(f"APPROACHING {target:g} K", self.CLR_STABLE_WAIT)

        was_paused = False
        window = deque()
        t_begin = time.monotonic()
        paused_s = 0.0
        last = time.monotonic()
        while not self.stop_event.is_set():
            self._drain_commands(run)
            if self.stop_event.is_set():
                break
            if run.skip:
                run.skip = False
                return "skipped", time.monotonic() - t_begin, rate
            now_m = time.monotonic()
            if was_paused and not run.paused:
                was_paused = False
                self._put("status", banner)
            if run.paused:
                was_paused = True
                paused_s += now_m - last
                last = now_m
                window.clear()
                self._tick(run)
                held_sp = getattr(run, "held_sp", None)
                held_sp = target if held_sp is None else held_sp
                self._put("status", (f"PAUSED (holding, setpoint {held_sp:g} K)", self.CLR_ACCENT_GOLD))
                self._wait_or_stop(cfg['poll'])
                continue
            last = now_m
            reading = self._tick(run)
            if reading is not None:
                temp, htr_act, bad = reading
                if run.window_reset:
                    run.window_reset = False
                    window.clear()
                if bad:
                    pass                      # an invalid 0 K would end a cooling pre-ramp
                elif run.phase == "PRE_RAMP":
                    reached = (temp >= pre - cfg['tol']) if pre_heating else (temp <= pre + cfg['tol'])
                    if reached:
                        app_rate, msg = capped_step_rate(cfg['app_rate'], temp, target, cfg, "Approach")
                        if msg:
                            self._put("log", msg)
                        run.phase = "FINAL_APPROACH"
                        self._set_ramp(run, target, app_rate)
                        window.clear()
                        self._put("log", f"Pre-target reached ({temp:.3f} K). Stage 2: slow approach "
                                         f"{app_rate:g} K/min to {target:g} K.")
                        show(f"APPROACHING {target:g} K", self.CLR_STABLE_WAIT)
                else:
                    now_s = time.time()
                    window.append((now_s, temp, htr_act))
                    while window and (now_s - window[0][0]) > cfg['soak']:
                        window.popleft()
                    ok, max_dev, drift, hdrift = window_stability(window, target, cfg)
                    if ok:
                        run.phase = "STABLE"
                        self._put("log", f"STABLE at {target:g} K: max dev {max_dev:.3f} K, drift "
                                         f"{drift:+.4f} K/min" + (f", heater {hdrift:+.2f} %/min"
                                                                  if hdrift is not None else "")
                                  + f" over the last {cfg['soak']:g} s.")
                        self._put("stability", "STABLE")
                        return "stable", time.monotonic() - t_begin, rate
                    if max_dev is not None and now_s - run.last_status > 3.0:
                        run.last_status = now_s
                        run.phase = "STABILISING"
                        txt = f"dev {max_dev:.3f} K | {drift:+.3f} K/min"
                        if hdrift is not None:
                            txt += f" | htr {hdrift:+.2f} %/min"
                        self._put("stability", txt)
                        show(f"STABILISING {target:g} K | {txt}", self.CLR_STABLE_WAIT)
            if cfg['stab_timeout'] > 0 and (time.monotonic() - t_begin - paused_s) > cfg['stab_timeout'] * 60.0:
                return "timeout", time.monotonic() - t_begin, rate
            self._wait_or_stop(cfg['poll'])
        return "stopped", time.monotonic() - t_begin, rate

    # ------------------------------------------------------- worker: one sweep

    LS350_ASK_AGAIN_S = 20.0

    def _recover_after_miss(self, analyzer, ls350, inp, cutoff):
        """Reconnect after every missed point: an Alpha that restarted during a
        point answers the next one, but with 0 V. The heaters are on, so the
        cutoff is checked before, during and after it. -> True on Stop."""
        ask_from = [0.0]              # a dead LS350 costs 15 s per question

        def check():
            if self.stop_event.is_set() or time.monotonic() < ask_from[0]:
                return
            try:
                t = ls350.get_temperature(inp)
            except Exception:         # its own retry is in the run loop
                ask_from[0] = time.monotonic() + self.LS350_ASK_AGAIN_S
                return
            self._check_cutoff(ls350, inp, t, cutoff)

        if self.stop_event.is_set():
            return True
        check()
        analyzer.cutoff_check = check
        try:
            analyzer.reconnect()
            self._put("log", f"{self.ANALYZER_NAME} reconnected.")
        except RunGuardError:
            raise
        except Exception as e:
            if type(e).__name__ == "StopRequested":
                return True
            self._put("log", f"WARN: {self.ANALYZER_NAME} reconnect failed ({e}).")
        finally:
            analyzer.cutoff_check = None
        if self.stop_event.is_set():
            return True
        check()
        return False

    def _sweep(self, run, target, step_no):
        """One full frequency sweep at a stable setpoint. The setpoint stays
        pinned; the heater logic and both log files run once per point."""
        cfg = run.cfg
        analyzer = run.analyzer
        run.phase = "SWEEP"
        run.ramping = False
        names = analyzer.open_sweep_files(cfg['out_dir'], f"{cfg['base']}_S{step_no:02d}_{target:.2f}K",
                                          target, cfg['params'])
        warn = analyzer.files.retry()         # a dead drive must not end the run here
        if warn:
            self._put("log", f"WARN: {warn}")
        self._put("scan_reset", target)
        self._put("status", (f"MEASURING AT {target:g} K", self.CLR_ACCENT_GREEN))
        self._put("log", f"Stable. Sweep at {target:g} K -> {', '.join(names)}")
        misses = 0
        restarts = {}          # idx -> times the Alpha restarted at it
        idx = 0
        was_paused = False
        freqs = cfg['freqs']
        while idx < len(freqs):
            self._drain_commands(run)
            if self.stop_event.is_set():
                break
            if run.skip:
                run.skip = False
                self._put("log", f"Remaining sweep at {target:g} K skipped by user.")
                break
            if run.paused:
                self._tick(run)
                self._put("status", (f"PAUSED (sweep at {target:g} K)", self.CLR_ACCENT_GOLD))
                self._wait_or_stop(cfg['poll'])
                was_paused = True
                continue
            if was_paused:
                was_paused = False
                self._put("status", (f"MEASURING AT {target:g} K", self.CLR_ACCENT_GREEN))
            f = freqs[idx]
            wait_s = analyzer.pre_point_wait_s()
            if wait_s > 0 and self._wait_watching_cutoff(wait_s, run.ls350, run.inp, cfg['cutoff']):
                break
            t_before, run.ls350_misses = self._read_ls350_t(run.ls350, run.inp, run.ls350_misses)
            if t_before is None:
                continue
            self._check_cutoff(run.ls350, run.inp, t_before, cfg['cutoff'])
            try:
                R, X, status, f_act = analyzer.measure(f)
                misses = 0
            except RunGuardError:
                raise
            except Exception as ae:
                if type(ae).__name__ == "StopRequested":
                    break                     # Stop during the delay
                if type(ae).__name__ == "AlphaFatalStatusError":
                    raise
                misses += 1
                self._put("log", f"WARN {self.ANALYZER_NAME} miss {misses}/{self.MAX_ANALYZER_MISSES} "
                                 f"at {freq_tag(f)} Hz: {ae}")
                if misses >= self.MAX_ANALYZER_MISSES:
                    # Holding at the setpoint: T is logged once per try.
                    pause = self.LINK_RETRY_S[min(misses - self.MAX_ANALYZER_MISSES,
                                                  len(self.LINK_RETRY_S) - 1)]
                    self._tick(run)
                    if self._wait_watching_cutoff(pause, run.ls350, run.inp, cfg['cutoff']):
                        break
                if self.stop_event.is_set():
                    break
                if self._recover_after_miss(analyzer, run.ls350, run.inp, cfg['cutoff']):
                    break
                if isinstance(ae, AlphaRestarted):
                    restarts[idx] = restarts.get(idx, 0) + 1
                    if restarts[idx] >= ALPHA_RESTART_TRIES:
                        self._put("log", f"WARNING: the Alpha restarted {ALPHA_RESTART_TRIES} times at "
                                         f"{freq_tag(f)} Hz (point discarded)")
                        misses = 0
                        idx += 1
                        continue
                if not getattr(analyzer, "_link_lost", False):
                    self._put("log", f"Trying {freq_tag(f)} Hz again.")
                continue
            cp, dval = self._point_values(f, R, X, f_act)
            kept = math.isfinite(R) and analyzer.keeps_point(status)
            if kept:
                warn = analyzer.write_sweep_point(R, X, status, f_act, target)
                if warn:
                    self._put("log", f"WARN: {warn}")
            if status != analyzer.OK_STATUS:
                self._put("log", f"WARNING: {freq_tag(f)} Hz {analyzer.describe_status(status)} at "
                                 f"{target:g} K" + ("" if kept else " (point discarded)"))
            reading = self._tick(run, point={'f': f, 'cp': cp, 'd': dval, 'status': status,
                                             't_before': t_before})
            t_mean = t_before if reading is None or reading[2] else 0.5 * (t_before + reading[0])
            if kept:
                run.n_points += 1
                self._put("spoint", {'f': f, 'f_act': f_act, 'cp': cp, 'd': dval, 'temp': t_mean,
                                     'target': target, 'idx': idx + 1, 'n': len(freqs)})
            idx += 1
        run.phase = "HOLD"
        self._put("scan_done", target)
        self._put("log", f"Sweep done at {target:g} K.")

    # ------------------------------------------------------- GUI queue & plot

    def _process_data_queue(self):
        done = False
        final_status = None
        try:
            for _ in range(400):
                if self.data_queue.empty():
                    break
                kind, payload = self.data_queue.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "error":
                    self.log(f"RUNTIME ERROR: {payload}")
                    self._beep()
                    final_status = (f"ERROR: {payload[:60]}", self.CLR_ACCENT_RED)
                    self.lbl_status.config(text=final_status[0], bg=final_status[1])
                elif kind == "zone":
                    self.lbl_zone_status.config(text=payload)
                elif kind == "zones_applied":
                    applied_zones, ts = payload
                    self._applied_zones = list(applied_zones)
                    self._zone_applied_text = f"Zone table applied at {ts}"
                    self._refresh_zone_dirty()
                elif kind == "zones_taken":
                    self._zone_refused = None
                    self._applied_zones = list(payload)
                    self._zone_applied_text = "Taken over, sent at the next good reading"
                    self._refresh_zone_dirty()
                elif kind == "zones_refused":
                    self._zone_refused = (self._zone_raw(), payload)
                    self._refresh_zone_dirty()
                elif kind == "out1_limit":
                    self._show_out1_limit(payload)
                elif kind == "status":
                    self.lbl_status.config(text=payload[0], bg=payload[1])
                    final_status = payload
                elif kind == "step":
                    i, n, target = payload
                    self.present["Step"].config(text=f"{i} / {n}")
                    self.present["Stability"].config(text="--")
                elif kind == "stability":
                    self.present["Stability"].config(text=payload)
                elif kind == "pause_state":
                    self.paused = bool(payload)
                    self.pause_button.config(text="Resume" if self.paused else "Pause")
                elif kind == "tpoint":
                    self._handle_tpoint(payload)
                elif kind == "spoint":
                    self._handle_spoint(payload)
                elif kind == "scan_reset":
                    self.spectrum = {'f': [], 'cp': [], 'd': [], 'target': payload, 'done': False}
                    self._plot_dirty = True
                elif kind == "scan_done":
                    self.spectrum['done'] = True
                    self._plot_dirty = True
                    self._beep()
                elif kind == "done":
                    done = True
        except queue.Empty:
            pass
        except Exception as e:
            self.log(f"GUI ERROR (non-fatal): {e}")

        if done:
            self.is_running = False
            self._applied_zones = None
            self._zone_applied_text = ""
            self._run_target_k = None
            self.paused = False
            try:
                self.pause_button.config(text="Pause")
            except Exception:
                pass
            try:
                self._redraw_plots()
            except Exception as e:            # the rest of the run end must follow
                self.log(f"GUI ERROR (non-fatal): {e}")
            if self._heater_problems:
                self.log(f"CRITICAL: {self.HEATER_UNKNOWN} ({'; '.join(self._heater_problems)})")
                self._beep()
                self.lbl_heater_pill.config(text=self.HEATER_UNKNOWN, bg=self.CLR_ACCENT_RED)
                self.lbl_status.config(text=self.HEATER_UNKNOWN, bg=self.CLR_ACCENT_RED)
            else:
                self.lbl_heater_pill.config(text="IDLE / HEATERS OFF", bg=self.CLR_MUTED)
            if self._heater_problems:
                pass                          # the alarm stays on the banner
            elif final_status is None and not str(self.lbl_status.cget('text')).startswith(("COMPLETE", "SAFETY", "ERROR")):
                self.lbl_status.config(text="RUN FINISHED (HEATERS OFF)", bg=self.CLR_FRAME_BG)
            self._show_analyzer_alarm()
            self._refresh_states()
            if self._closing_pending:
                self._close_after_run()
            return
        if self.is_running or not self.worker_done.is_set():
            self.root.after(100, self._process_data_queue)

    def _handle_tpoint(self, d):
        for k in self.series:
            self.series[k].append(d.get(k, math.nan))
        self.lbl_elapsed.config(text=format_elapsed(d['time']))
        self._show_temp('350', d['temp'])
        self.present["Setpoint"].config(text=f"{d['target']:g} K (SP {d['sp']:.2f})")
        r1, r2 = d['rng'][1], d['rng'][2]
        self.present["Out 1"].config(text=f"{d['h1']:.1f}% R{r1}\n{format_power(d['w1'])}" if r1 else "off")
        self.present["Out 2"].config(text=f"{d['h2']:.1f}% R{r2}\n{format_power(d['w2'])}" if r2 else "off")
        self._show_temp('A', d['ta'], f"{d['ta']:.2f} K" if math.isfinite(d['ta']) else d['sa'])
        self._show_temp('B', d['tb'], f"{d['tb']:.2f} K" if math.isfinite(d['tb']) else d['sb'])
        if r2 > 0 and r1 == 0:
            self.lbl_heater_pill.config(text=f"ACTIVE: OUT 2 R{r2} ({format_power(d['w2'])})", bg=self.CLR_OUT2_BLUE)
        elif r1 > 0 and r2 == 0:
            self.lbl_heater_pill.config(text=f"ACTIVE: OUT 1 R{r1} ({format_power(d['w1'])})", bg=self.CLR_OUT1_TERRA)
        elif r1 > 0 and r2 > 0:
            self.lbl_heater_pill.config(text=f"ACTIVE: BOTH (O1 R{r1} + O2 R{r2})", bg='#7A4996')
        else:
            self.lbl_heater_pill.config(text="RUNNING / HEATERS R0", bg=self.CLR_MUTED)
        self._plot_dirty = True

    def _handle_spoint(self, d):
        sp = self.spectrum
        sp['f'].append(d['f_act'])
        sp['cp'].append(d['cp'])
        sp['d'].append(d['d'])
        pf = self.step_cp.get(d['f'])
        if pf is not None:
            pf['T'].append(d['temp'])
            pf['cp'].append(d['cp'])
            pf['d'].append(d['d'])
        self.present["Sweep / f"].config(text=f"{d['idx']}/{d['n']} @ {freq_tag(d['f'])} Hz")
        self._plot_dirty = True

    def _redraw_dielectric(self):
        """Top: the spectrum of the current (or last) sweep, Cp vs f. Bottom
        left: Cp at the chosen frequency against temperature, one point per
        setpoint."""
        sp = self.spectrum
        self.line_main.set_data(sp['f'], sp['cp'])
        self.ax_main.set_xscale('log')
        if sp['target'] is not None:
            what = "Last sweep" if sp['done'] else "Sweep"
            self.ax_main.set_title(f"{what}: Cp vs. frequency at {sp['target']:g} K", fontweight='bold')
        else:
            self.ax_main.set_title("Cp vs. Frequency (waiting for sweep)", fontweight='bold')
        self.ax_main.set_xlabel("Frequency (Hz)")
        self._autoscale_logx(self.ax_main, sp['f'], sp['cp'], log_y=self.log_scale_var.get())
        f = self._plot_freq()
        pf = self.step_cp.get(f, {'T': [], 'cp': []})
        self.line_sub1.set_data(pf['T'], pf['cp'])
        self.ax_sub1.set_ylabel(f"Cp (F) @ {freq_tag(f)} Hz" if f is not None else "Cp (F)")
        self._autoscale(self.ax_sub1, pf['T'], pf['cp'])

    @staticmethod
    def _autoscale_logx(ax, x, y, log_y=False):
        pairs = [(a, b) for a, b in zip(x, y)
                 if math.isfinite(a) and math.isfinite(b) and a > 0 and (not log_y or b > 0)]
        if not pairs:
            return
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        ax.set_xlim(min(xs) / 1.3, max(xs) * 1.3)
        lo, hi = min(ys), max(ys)
        if log_y:
            ax.set_ylim(lo / 1.05, hi * 1.05)
        else:
            pad = (hi - lo) * 0.05 or abs(hi) * 0.05 or 1e-12
            ax.set_ylim(lo - pad, hi + pad)

    def _redraw_plots(self):
        self._redraw_dielectric()
        s = self.series
        t = s.get('time', [])
        mode = self.sub2_mode_var.get()
        if mode == 'temp':
            self.line_sub2_350.set_data(t, s.get('temp', []))
            self.line_sub2_target.set_data(t, s.get('target', []))
            handles = [self.line_sub2_350, self.line_sub2_target]
            if self.show_ls340_plot_var.get() and self.use_ls340_var.get():
                self.line_sub2_340a.set_data(t, s.get('ta', []))
                self.line_sub2_340b.set_data(t, s.get('tb', []))
                handles += [self.line_sub2_340a, self.line_sub2_340b]
            else:
                self.line_sub2_340a.set_data([], [])
                self.line_sub2_340b.set_data([], [])
            self.line_sub2_h1.set_data([], [])
            self.line_sub2_h2.set_data([], [])
            self.ax_sub2.set_ylabel("Temp (K)")
        else:
            for ln in (self.line_sub2_350, self.line_sub2_340a, self.line_sub2_340b, self.line_sub2_target):
                ln.set_data([], [])
            k1, k2 = ('h1', 'h2') if mode == 'htr_pct' else ('w1', 'w2')
            self.line_sub2_h1.set_data(t, s.get(k1, []))
            self.line_sub2_h2.set_data(t, s.get(k2, []))
            self.ax_sub2.set_ylabel("Heater (%)" if mode == 'htr_pct' else "Heater (W)")
            handles = [self.line_sub2_h1, self.line_sub2_h2]
        self.ax_sub2.legend(handles=handles, loc='best', fontsize=8.5, frameon=True, facecolor=self.CLR_GRAPH_BG)
        self.ax_sub2.relim()
        self.ax_sub2.autoscale_view()
        self.canvas.draw_idle()


def validate_step_config(step):
    """Start-time checks of the step parameters (before any instrument)."""
    if step['tol'] <= 0:
        raise ValueError("Tolerance must be > 0 K.")
    if step['soak'] < 1:
        raise ValueError("Window must be >= 1 s.")
    if step['drift'] <= 0:
        raise ValueError("Drift limit must be > 0 K/min.")
    if step['stab_timeout'] < 0:
        raise ValueError("Timeout must be >= 0 min (0 = no timeout).")
    if not (0.05 <= step['poll'] <= 60):
        raise ValueError("Poll must be 0.05-60 s.")
    if step['soak'] < WINDOW_MIN_POINTS * step['poll']:
        raise ValueError(f"Window must hold at least {WINDOW_MIN_POINTS} readings "
                         f"(Window >= {WINDOW_MIN_POINTS} x Poll).")
    if step['heater_rule'] and step['heater_drift'] <= 0:
        raise ValueError("Heater drift limit must be > 0 %/min.")
    for key, name in (('fixed_rate', "Fixed rate"), ('min_rate', "Min rate"),
                      ('max_rate', "Max rate"), ('app_rate', "Approach rate")):
        if not (0.001 <= step[key] <= 100):
            raise ValueError(f"{name} must be 0.001-100 K/min on a Model 350.")
    if step['min_rate'] > step['max_rate']:
        raise ValueError("Min rate must not exceed Max rate.")
    if step['step_factor'] <= 0 or not (0 < step['first_factor'] <= 1):
        raise ValueError("Step factor must be > 0 and First-step x in (0, 1].")
    if step['app_band'] < 0:
        raise ValueError("Approach band must be >= 0 K.")
    if step['approach_side'] == "above":
        bad = [t for t in step['setpoints'] if t + step['app_band'] >= step['cutoff']]
        if bad:
            raise ValueError(f"'Always from above' needs setpoint + band below the cutoff; "
                             f"{bad[0]:g} K + {step['app_band']:g} K is not.")
    if step['approach_side'] == "below":
        bad = [t for t in step['setpoints'] if t - step['app_band'] <= 0]
        if bad:
            raise ValueError(f"'Always from below' needs setpoint - band above 0 K; "
                             f"{bad[0]:g} K - {step['app_band']:g} K is not. Use a smaller Approach band.")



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
        raise SystemExit(api_main(StepFreqScanCCRGUI))
    root = tk.Tk()
    StepFreqScanCCRGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
