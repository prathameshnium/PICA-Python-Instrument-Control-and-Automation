"""
Module: R_vs_Time_K6221_K2182_GUI.py
Purpose: Non-Delta (separate GPIB) Resistance vs Time measurement using a
         Keithley 6221 DC current source and a Keithley 2182/2182A nanovoltmeter.
         * Fixed DC current via K6221 (NO Delta Mode SOUR:DELT:*, NO RS-232
           passthrough, NO SRQ).
         * Voltage read via K2182/2182A polled :READ? (mean of 2 samples).
         * Live R vs elapsed time plot with configurable running average
           (display only; raw values saved to CSV).
         * Optional read-only temperature column from a Lake Shore 350
           (KRDG? only, *IDN? checked; never writes a setting).
Version: 1.0 (standalone PICA module, zero shared-backend imports).
"""

import csv              # data-file rows
import ctypes           # Windows keep-awake (SetThreadExecutionState)
import math             # isfinite / nan for missed readings
import os               # paths, fsync
import queue            # worker -> GUI messages
import runpy            # plotter / GPIB scanner launch (same as other modules)
import threading        # measurement worker, stop event
import time             # pacing, elapsed time
import tkinter as tk
from collections import deque   # running-average window, pending CSV rows
from datetime import datetime   # timestamps, file name
from multiprocessing import Process  # plotter / GPIB scanner launch
from tkinter import filedialog, messagebox, scrolledtext, ttk

import matplotlib as mpl
import matplotlib.gridspec as gridspec
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure

try:
    import pyvisa
except ImportError:
    pyvisa = None


# -----------------------------------------------------------------------------
# --- Standalone utility helpers                                            ---
# -----------------------------------------------------------------------------

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def set_keep_awake(active: bool) -> None:
    """Prevent Windows from sleeping while a run is active (no-op on POSIX)."""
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



# -------------------------------------------------------------------------------
# --- KEITHLEY 6221 + 2182/2182A HELPERS (DIRECT SEPARATE-GPIB, NON-DELTA)   ---
# -------------------------------------------------------------------------------
# Verified against Untracked_Stuff/Manuals/Keithley_6221_Manual.pdf:
#   - Table 3-2 / Table 14-6: SOUR:CURR, SOUR:CURR:RANG, SOUR:CURR:RANG:AUTO,
#     SOUR:CURR:COMP (0.1 to 105 V), OUTP ON|OFF, SOUR:CLE:IMM.
#     NOTE: K6221 has NO SOUR:FUNC command (current-only source).
#   - Section 11-15 / Table 11-4: STAT:MEAS:COND? bit B3 (value 8) = Compliance
#     (error/status code +114).
# Verified against Untracked_Stuff/Manuals/Keithley_2182A_Manual.pdf (Table 14-7):
#   - :SENS:VOLT:CHAN1:LPAS[?] (analog filter, default OFF)
#   - :SENS:VOLT:CHAN1:DFIL[?] (digital filter, default ON)

K6221_MAX_CURRENT_A = 0.105        # +/-105 mA full scale
K6221_MIN_COMPLIANCE_V = 0.1       # 0.1 V minimum compliance
K6221_MAX_COMPLIANCE_V = 105.0     # 105 V maximum compliance
K6221_COMPLIANCE_BIT = 8           # STAT:MEAS:COND? bit B3 (Comp, status +114)
K6221_ADDRESS_HINT = "::13::"
K2182_ADDRESS_HINT = "::7::"
K2182_OVERFLOW = 9.9e37


def _ascii_safe(text) -> str:
    """Keep headers, CSV cells, and JSON metadata strictly ASCII."""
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


def validate_k6221_idn(idn: str) -> None:
    """Refuse to reset or source current unless *IDN? identifies a Keithley 6221."""
    up = str(idn or "").upper()
    if "6221" not in up:
        raise RuntimeError(
            f"'{idn}' is not a Keithley Model 6221 current source. "
            "Check that the VISA addresses are not swapped."
        )


def validate_k2182_idn(idn: str) -> None:
    """Accept both Keithley Model 2182 and Model 2182A nanovoltmeters."""
    up = str(idn or "").upper().replace(" ", "")
    if "2182" not in up:
        raise RuntimeError(
            f"'{idn}' is not a Keithley 2182/2182A nanovoltmeter. "
            "Check that the VISA addresses are not swapped."
        )


def validate_k6221_current(current_a: float, allow_zero: bool = False) -> None:
    """Validate Keithley 6221 DC current level in amps (+/-105 mA)."""
    val = float(current_a)
    if not math.isfinite(val) or abs(val) > K6221_MAX_CURRENT_A:
        raise ValueError(
            f"Source current must be within +/-{K6221_MAX_CURRENT_A:g} A "
            f"(+/-105 mA) for K6221, got {val:g} A."
        )
    if not allow_zero and val == 0.0:
        raise ValueError(
            f"Source current must be non-zero and within +/-{K6221_MAX_CURRENT_A:g} A "
            f"(+/-105 mA) for K6221."
        )


def validate_k6221_compliance(compliance_v: float) -> None:
    """Validate Keithley 6221 voltage compliance (0.1 to 105 V)."""
    val = float(compliance_v)
    if not math.isfinite(val) or not (K6221_MIN_COMPLIANCE_V <= val <= K6221_MAX_COMPLIANCE_V):
        raise ValueError(
            f"Compliance voltage must be {K6221_MIN_COMPLIANCE_V:g}-"
            f"{K6221_MAX_COMPLIANCE_V:g} V for K6221, got {val:g} V."
        )


def validate_k6221_params(current_ma: float, compliance_v: float) -> None:
    """Validate single-current GUI inputs (current in mA, compliance in V)."""
    validate_k6221_current(float(current_ma) * 1e-3, allow_zero=False)
    validate_k6221_compliance(float(compliance_v))


def ramp_k6221_current(k6221, start_a: float, target_a: float,
                       steps: int = 10, pause: float = 0.05) -> float:
    """Smoothly ramp K6221 DC current from start_a to target_a in steps."""
    s = float(start_a)
    t = float(target_a)
    validate_k6221_current(t, allow_zero=True)
    n = max(1, int(steps))
    if n <= 1 or s == t:
        k6221.write(f"SOUR:CURR {t:.6e}")
        return t
    for idx in range(1, n + 1):
        val = s + (t - s) * (idx / n)
        k6221.write(f"SOUR:CURR {val:.6e}")
        if pause > 0 and idx < n:
            time.sleep(pause)
    return t


def setup_k6221(k6221, compliance_v: float, current_range_a=None,
                initial_current_a: float = 0.0, log_fn=None) -> float:
    """Configure verified Keithley 6221 as a standalone DC current source.

    Uses SOUR:CURR:COMP (NOT SOUR:DELT:PROT), SOUR:CURR:RANG or AUTO,
    SOUR:CURR 0, OUTP ON (verified via OUTP? and SYST:ERR?), then ramps
    smoothly to initial_current_a.
    Does NOT send SOUR:FUNC CURR (not supported on K6221).
    """
    _log = log_fn if callable(log_fn) else None
    validate_k6221_compliance(compliance_v)
    validate_k6221_current(initial_current_a, allow_zero=True)
    k6221.timeout = 10000
    k6221.write("*RST")
    try:
        k6221.query("*OPC?")
    except Exception:
        if hasattr(k6221, "clear"):
            try:
                k6221.clear()
            except Exception:
                pass
        time.sleep(0.5)
    k6221.write("*CLS")
    if current_range_a is not None and abs(float(current_range_a)) > 0:
        rng = min(abs(float(current_range_a)), K6221_MAX_CURRENT_A)
        k6221.write(f"SOUR:CURR:RANG {rng:.6e}")
    else:
        k6221.write("SOUR:CURR:RANG:AUTO ON")
    # 0.1 to 105 V, *RST default 10 V: 6220/6221 Reference Manual, 622x-901-01
    # Rev. C, p. 3-17 (Table 3-2) and p. 14-8 (Table 14-6).
    k6221.write(f"SOUR:CURR:COMP {float(compliance_v):g}")
    k6221.write("SOUR:CURR 0")
    k6221.write("OUTP ON")
    # Confirm output actually turned ON (catches open interlock / error +402)
    try:
        outp_raw = str(k6221.query("OUTP?")).strip()
    except Exception as exc:
        raise RuntimeError(f"K6221 OUTP? readback failed after OUTP ON: {exc}") from exc
    outp_on = _parse_filter_bool(outp_raw)
    k6221_errs = []
    for _ in range(10):
        try:
            err = str(k6221.query("SYST:ERR?")).strip()
        except Exception:
            break
        if not err or err.startswith("0") or "no error" in err.lower():
            break
        k6221_errs.append(err)
        if _log is not None:
            _log(f"WARN: K6221 setup error queue: {err}")
    if outp_on is not True:
        err_detail = f" (SYST:ERR?: {'; '.join(k6221_errs)})" if k6221_errs else ""
        raise RuntimeError(
            f"Keithley 6221 output failed to turn ON (OUTP?={outp_raw!r}){err_detail}. "
            "Check the rear-panel interlock and front panel."
        )
    if float(initial_current_a) != 0.0:
        return ramp_k6221_current(k6221, 0.0, float(initial_current_a),
                                  steps=10, pause=0.05)
    return 0.0


def _drop_late_k6221_reply(k6221):
    """Device clear after a missed answer: it changes no setting (6221 manual,
    DCL) and no sweep or Delta runs in this program. The short timeout keeps a
    dead 6221 from holding up each point. Never raises."""
    old = None
    try:
        old, k6221.timeout = k6221.timeout, 1000
        k6221.clear()
        time.sleep(0.2)
    except Exception:
        pass
    finally:
        if old is not None:
            try:
                k6221.timeout = old
            except Exception:
                pass


def k6221_compliance_tripped(k6221):
    """Return True if K6221 Measurement Compliance bit B3 (value 8) is set in
    STAT:MEAS:COND? or STAT:MEAS:EVEN?, False if clear, or None if query failed."""
    if k6221 is None:
        return False
    try:
        cond = int(float(str(k6221.query("STAT:MEAS:COND?")).strip()))
    except Exception:
        _drop_late_k6221_reply(k6221)
        return None
    even = 0
    try:
        even = int(float(str(k6221.query("STAT:MEAS:EVEN?")).strip()))
    except Exception:
        _drop_late_k6221_reply(k6221)
        even = 0
    return bool((cond | even) & K6221_COMPLIANCE_BIT)


def shutdown_k6221(k6221, last_current_a: float = 0.0, close: bool = True):
    """Safely ramp K6221 current to 0, turn output off, clear, and optionally close.

    Never raises; returns a list of any warning strings encountered.
    """
    problems = []
    if k6221 is None:
        return problems
    if float(last_current_a) != 0.0:
        try:
            ramp_k6221_current(k6221, float(last_current_a), 0.0, steps=5, pause=0.02)
        except Exception as e:
            problems.append(f"K6221 ramp to 0 failed: {e}")
    for cmd in ("SOUR:CURR 0", "OUTP OFF", "SOUR:CLE:IMM"):
        try:
            k6221.write(cmd)
        except Exception as e:
            problems.append(f"K6221 {cmd} failed: {e}")
    if close:
        try:
            k6221.close()
        except Exception as e:
            problems.append(f"K6221 close failed: {e}")
    return problems


def _parse_filter_bool(raw):
    """Parse a SCPI boolean reply ('0'/'1'/'OFF'/'ON') -> False/True/None."""
    text = str(raw if raw is not None else "").strip().upper()
    if text in ("1", "ON", "+1"):
        return True
    if text in ("0", "OFF", "+0"):
        return False
    try:
        v = float(text)
        if v == 1.0:
            return True
        if v == 0.0:
            return False
    except ValueError:
        pass
    return None


def _fmt_filter_state(val) -> str:
    if val is True:
        return "ON"
    if val is False:
        return "OFF"
    return str(val)


def configure_k2182_filters(k2182, *, enable_lpas: bool = False,
                            enable_dfil: bool = True, log_fn=None) -> dict:
    """Query, log, and reconcile K2182/2182A LPAS & DFIL directly over GPIB.

    Never raises on filter query/write errors.
    """
    _log = log_fn if callable(log_fn) else print
    results = {
        "k2182_lpas_initial": "unknown",
        "k2182_lpas_final": "unknown",
        "k2182_dfil_initial": "unknown",
        "k2182_dfil_final": "unknown",
        "k2182_lpas_requested": bool(enable_lpas),
        "k2182_dfil_requested": bool(enable_dfil),
    }
    for tag, label, desired, key_prefix in (
        ("LPAS", "K2182/2182A Analog Filter (LPAS)", bool(enable_lpas), "k2182_lpas"),
        ("DFIL", "K2182/2182A Digital Filter (DFIL)", bool(enable_dfil), "k2182_dfil"),
    ):
        q_cmd = f":SENS:VOLT:CHAN1:{tag}?"
        try:
            raw = str(k2182.query(q_cmd)).strip()
            if not raw:
                _log(f"WARN: {label} query returned empty reply; skipping update.")
                continue
            cur = _parse_filter_bool(raw)
            if cur is None:
                _log(f"WARN: {label} unparseable reply (raw={raw!r}); skipping update.")
                continue
            results[f"{key_prefix}_initial"] = _fmt_filter_state(cur)
            results[f"{key_prefix}_final"] = _fmt_filter_state(cur)
            _log(f"{label} initial state: {_fmt_filter_state(cur)} (raw={raw!r})")
            if cur != desired:
                target = _fmt_filter_state(desired)
                _log(f"{label} changing {_fmt_filter_state(cur)} -> {target}...")
                results[f"{key_prefix}_final"] = "unknown"
                k2182.write(f":SENS:VOLT:CHAN1:{tag} {target}")
                rb_raw = str(k2182.query(q_cmd)).strip()
                rb_val = _parse_filter_bool(rb_raw)
                if rb_val is not None:
                    results[f"{key_prefix}_final"] = _fmt_filter_state(rb_val)
                    if rb_val != desired:
                        _log(
                            f"WARN: {label} readback mismatch "
                            f"(requested {target}, read {_fmt_filter_state(rb_val)})."
                        )
                    else:
                        _log(f"{label} confirmed: {_fmt_filter_state(rb_val)} (raw={rb_raw!r})")
                else:
                    _log(f"WARN: {label} readback empty/unparseable (raw={rb_raw!r}).")
            else:
                _log(f"{label} already matches requested state ({_fmt_filter_state(desired)}).")
        except Exception as exc:
            _log(f"WARN: {label} check failed ({type(exc).__name__}: {exc}).")
    return results


def format_k2182_filter_header(enable_lpas: bool = False,
                               enable_dfil: bool = True,
                               results=None) -> str:
    """Return ASCII-safe filter summary string for CSV/JSON metadata."""
    if isinstance(results, dict):
        lpas = results.get("k2182_lpas_final", _fmt_filter_state(bool(enable_lpas)))
        dfil = results.get("k2182_dfil_final", _fmt_filter_state(bool(enable_dfil)))
    else:
        lpas = _fmt_filter_state(bool(enable_lpas))
        dfil = _fmt_filter_state(bool(enable_dfil))
    return f"Filters: 2182_LPAS={lpas}; 2182_DFIL={dfil}"


def setup_k2182(k2182, *, enable_lpas: bool = False, enable_dfil: bool = True,
                log_fn=None) -> dict:
    """Configure Keithley 2182/2182A for polled DC voltage readings (no SRQ)."""
    k2182.timeout = 30000  # 30 s (PyVISA takes milliseconds)
    k2182.write("*RST")
    try:
        k2182.query("*OPC?")
    except Exception:
        if hasattr(k2182, "clear"):
            try:
                k2182.clear()
            except Exception:
                pass
        time.sleep(1.0)
    k2182.write("*CLS")
    k2182.write(":INIT:CONT OFF; :ABOR")
    k2182.write(":SENS:FUNC 'VOLT:DC'")
    k2182.write(":SENS:CHAN 1")
    k2182.write(":SENS:VOLT:CHAN1:RANG:AUTO ON")
    k2182.write(":FORM:ELEM READ")
    k2182.write(":TRIG:SOUR IMM")
    k2182.write(":TRIG:COUN 1")
    k2182.write(":TRIG:DEL 0.1")
    k2182.write(":SAMP:COUN 2")
    # 2182 digital filter: 10 NEW conversions per reading, window off.
    # Keithley 2182/2182A User's Manual, 2182A-900-01 Rev. B (May 2017):
    #   p. 3-9: moving filter (the default): "the oldest conversion is discarded,
    #       and the stack is re-averaged"; repeating filter: "the stack is then
    #       cleared". So the moving filter can mix the previous point into the next.
    #   p. 3-9: outside the window "the filter resets". Default window 0.01 % of
    #       range = 1 uV on 10 mV: a smaller step does not reset the moving filter
    #       (smeared), and noise above 1 uV could keep restarting a repeating one.
    #   p. 3-12, Table 3-4: window 0 to 10 %, default 0.01; 0 taken as "NONE".
    # Time: 5 PLC x 20 ms (50 Hz) x 2 (Front Autozero, p. 2-7) = 0.2 s, x 10 =
    # 2 s per reading, so about 4 s per point for 2 readings; hence the 30 s limit.
    k2182.write(":SENS:VOLT:CHAN1:DFIL:TCON REP")
    k2182.write(":SENS:VOLT:CHAN1:DFIL:WIND 0")
    results = configure_k2182_filters(
        k2182, enable_lpas=enable_lpas, enable_dfil=enable_dfil, log_fn=log_fn
    )
    # Best-effort drain and log of K2182/2182A error queue after setup
    _log = log_fn if callable(log_fn) else None
    for _ in range(10):
        try:
            err = str(k2182.query(":SYST:ERR?")).strip()
        except Exception:
            break
        if not err or err.startswith("0") or "no error" in err.lower():
            break
        if _log is not None:
            _log(f"WARN: K2182 setup error queue: {err}")
    return results


def read_k2182_voltage(k2182) -> float:
    """Take 2 immediately-triggered DCV samples via :READ? and return their mean.

    Rejects the whole reading as NaN if any sample is non-finite or overflows
    (abs(v) >= 9.9e37). On VISA error, runs best-effort clear(), :ABOR, and
    :SYST:ERR? with a temporary 2 s timeout (restored in finally).
    """
    try:
        # Clear the buffer, then one :READ?. Keithley 2182/2182A User's Manual,
        # 2182A-900-01 Rev. B (May 2017), p. 13-3/13-4: :READ? = :ABORt, :INITiate,
        # :FETCh?, and with a sample count above 1 it fails (-225) while old readings
        # are still in the buffer. Example program: p. E-7.
        k2182.write(":TRAC:CLE")
        voltages = k2182.query_ascii_values(":READ?")
    except Exception as exc:
        if hasattr(k2182, "clear"):
            try:
                k2182.clear()
            except Exception:
                pass
        try:
            k2182.write(":ABOR")
        except Exception:
            pass
        err_detail = ""
        prev_timeout = getattr(k2182, "timeout", None)
        try:
            if prev_timeout is not None:
                k2182.timeout = 2000
            err_detail = f" (K2182 :SYST:ERR?: {k2182.query(':SYST:ERR?').strip()})"
        except Exception:
            pass
        finally:
            if prev_timeout is not None:
                try:
                    k2182.timeout = prev_timeout
                except Exception:
                    pass
        raise RuntimeError(f"K2182/2182A :READ? failed: {exc}{err_detail}") from exc
    if not voltages:
        return float('nan')
    vals = [float(v) for v in voltages]
    if any((not math.isfinite(v) or abs(v) >= K2182_OVERFLOW) for v in vals):
        return float('nan')
    return sum(vals) / len(vals)



class _ToolTip:
    """Lightweight hover tooltip for Tkinter/ttk widgets."""

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self._tip = None
        self._after_id = None
        widget.bind('<Enter>', self._schedule, add='+')
        widget.bind('<Leave>', self._hide, add='+')
        widget.bind('<ButtonPress>', self._hide, add='+')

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
        if self._tip or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 18
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                tw, text=self.text, justify='left', wraplength=320,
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




class LS350Reader:
    """Read-only Lake Shore 350: *IDN? check on connect, then KRDG? only.

    Read-only LS350 helper;
    this class has no method that writes anything to the instrument."""

    MODEL_TOKENS = ("MODEL350", "MODEL 350")

    def __init__(self, resource_manager):
        self.rm = resource_manager
        self.inst = None
        self.idn = ""

    @property
    def is_connected(self):
        return self.inst is not None

    def connect(self, visa_address, timeout_ms=5000):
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
        flat = idn.upper().replace(" ", "")
        if not any(tok.replace(" ", "") in flat for tok in self.MODEL_TOKENS):
            try:
                inst.close()
            except Exception:
                pass
            raise RuntimeError(
                f"'{idn}' is not a Lake Shore Model 350. "
                "Check that the Keithley and Lake Shore VISA addresses are not swapped."
            )
        self.inst = inst
        self.idn = idn
        return idn

    def get_temperature(self, control_input="A"):
        if self.inst is None:
            raise ConnectionError("Not connected to Lake Shore 350.")
        return float(self.inst.query(f"KRDG? {control_input}").strip())

    def close(self):
        if self.inst is not None:
            try:
                self.inst.close()
            except Exception:
                pass
            self.inst = None


# -----------------------------------------------------------------------------
# --- Running average and duration helpers (new in this module)            ---
# -----------------------------------------------------------------------------

class RunningAverage:
    """Trailing mean of the last `window` readings. NaN readings take a slot
    in the window but are left out of the mean (a missed reading must not
    turn the average into NaN for the next `window` points)."""

    def __init__(self, window):
        self.window = max(1, int(window))
        self._buf = deque(maxlen=self.window)

    def add(self, value):
        self._buf.append(value)
        good = [v for v in self._buf if math.isfinite(v)]
        return sum(good) / len(good) if good else math.nan


def running_average(values, window):
    """The RunningAverage series for a whole list (used when the window
    is changed mid-run, so the on-screen curve is recomputed at once)."""
    ra = RunningAverage(window)
    return [ra.add(v) for v in values]


def parse_window(text):
    """Running-average window in points: an integer >= 1."""
    try:
        n = int(float(str(text).strip()))
    except ValueError:
        raise ValueError(f"Average window must be a whole number of points, got '{text}'.")
    if n < 1:
        raise ValueError(f"Average window must be at least 1 point, got {n}.")
    return n


def parse_duration_min(text):
    """Optional duration limit in minutes. Blank = run until Stop (None)."""
    txt = str(text).strip()
    if not txt:
        return None
    val = float(txt)
    if not math.isfinite(val) or val <= 0:
        raise ValueError(f"Duration must be a number of minutes > 0, or blank, got '{text}'.")
    return val


DATA_COLUMNS = [
    "Timestamp", "Elapsed_s", "Voltage_V", "Resistance_Ohm", "Current_A",
    "T_LS350_K", "Compliance", "Note",
]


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
    """Execute a script with runpy in its own directory (new process)."""
    try:
        os.chdir(os.path.dirname(script_path))
        import sys
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)


def _launch_util(filename, title):
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(script_dir, "..", "..", "utils", filename)
        if not os.path.exists(path):
            messagebox.showerror("File Not Found", f"{title} not found at:\n{path}")
            return
        Process(target=run_script_process, args=(path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch {title}: {e}")


def launch_plotter_utility():
    _launch_util("PlotterUtil_GUI.py", "Plotter Utility")


def launch_gpib_scanner():
    _launch_util("GPIB_Instrument_Scanner_GUI.py", "GPIB Scanner")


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
        scanner_path = os.path.join(script_dir, "..", "..", "utils", "VISA_Instrument_Scanner_GUI.py")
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


# -----------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -----------------------------------------------------------------------------

class RVsTimeK6221K2182GUI:
    """Non-Delta R vs time at a fixed DC current (K6221 + 2182/2182A)."""

    PROGRAM_VERSION = "1.0"
    LEFT_PANEL_WIDTH = 470
    CONSOLE_MAX_LINES = 2000
    MAX_K_MISSES = 3              # from here on asked less and less often
    LINK_RETRY_S = (1, 2, 5, 10, 30, 60)   # seconds; the last one repeats until Stop
    MIN_DELAY_S = 0.2

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_FRAME_BG = '#E5DCD3'
    CLR_CARD_BG = '#F4EFEA'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GREEN = '#5B8C3E'
    CLR_ACCENT_RED = '#BA4F45'
    CLR_ACCENT_GOLD = '#A55346'
    CLR_AVG = '#2D4F8C'
    CLR_RUN_BANNER = '#CFE0F5'
    CLR_DONE = '#9BC25B'
    CLR_CONSOLE_BG = '#EBE3DB'
    CLR_GRAPH_BG = '#F4EFEA'

    FONT_BASE = ('Segoe UI', 11)
    FONT_SMALL = ('Segoe UI', 10)
    FONT_TITLE = ('Segoe UI', 12, 'bold')
    FONT_CONSOLE = ('Consolas', 10)
    FONT_BIG = ('Segoe UI', 20, 'bold')

    def __init__(self, root):
        self.root = root
        self.root.title(f"R vs Time (K6221 + K2182/2182A) v{self.PROGRAM_VERSION}")
        self.root.geometry("1500x900")
        self.root.minsize(1150, 700)
        try:
            self.root.state('zoomed')
        except tk.TclError:
            pass
        self.root.configure(bg=self.CLR_BG_DARK)

        self.is_running = False
        self.save_dir = ""
        self._plot_dirty = False
        self._closing_pending = False
        self._close_deadline = 0.0
        self._terminal_status = None
        self._pump_id = None
        self._plot_id = None

        self.stop_event = threading.Event()
        self.data_queue = queue.Queue()
        self.visa_queue = queue.Queue()
        self.worker_thread = None
        self.worker_done = threading.Event()
        self.worker_done.set()

        self.data_storage = {'time': [], 'voltage': [], 'resistance': [],
                             'temperature': [], 'avg': []}
        self.avg_window = 10
        self._avg = RunningAverage(self.avg_window)
        self.show_avg_var = tk.BooleanVar(master=self.root, value=True)
        self.use_ls350_var = tk.BooleanVar(master=self.root, value=False)
        self.log_scale_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_2182_analog_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_2182_digital_var = tk.BooleanVar(master=self.root, value=True)

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    # ------------------------------------------------------------- layout --
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure('TLabel', background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.configure('TCheckbutton', background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.map('TCheckbutton', background=[('active', self.CLR_FRAME_BG)])
        style.configure('Header.TLabel', background=self.CLR_HEADER)
        style.configure('TButton', font=('Segoe UI', 10, 'bold'), padding=(8, 4),
                        foreground=self.CLR_FG_LIGHT, background=self.CLR_CARD_BG)
        style.map('TButton', background=[('active', self.CLR_ACCENT_GOLD), ('disabled', '#DCD3CA')])
        style.configure('Start.TButton', font=('Segoe UI', 11, 'bold'), padding=(10, 6),
                        background=self.CLR_ACCENT_GREEN, foreground='#FFFFFF')
        style.configure('Stop.TButton', font=('Segoe UI', 11, 'bold'), padding=(10, 6),
                        background=self.CLR_ACCENT_RED, foreground='#FFFFFF')
        style.configure('TLabelframe', background=self.CLR_FRAME_BG)
        style.configure('TLabelframe.Label', background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        mpl.rcParams.update({'font.family': 'Segoe UI', 'font.size': 10.5,
                             'axes.titlesize': 12, 'axes.labelsize': 10.5})

    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side='top', fill='x')
        ttk.Label(header, text="Resistance vs Time: Non-Delta DC (K6221 + K2182/2182A)",
                  style='Header.TLabel', font=('Segoe UI', 14, 'bold'),
                  foreground=self.CLR_ACCENT_GOLD).pack(side='left', padx=14, pady=7)
        ttk.Button(header, text="📈", command=launch_plotter_utility, width=3).pack(
            side='right', padx=(4, 10), pady=5)
        ttk.Button(header, text="📟", command=launch_gpib_scanner, width=3).pack(
            side='right', padx=4, pady=5)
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
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'Keithley 2182', 'Lakeshore 350'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)
        tk.Label(header, text=f"v{self.PROGRAM_VERSION} (experimental)", bg=self.CLR_HEADER,
                 fg=self.CLR_FG_LIGHT, font=self.FONT_SMALL).pack(side='right', padx=10)
        self.lbl_elapsed = tk.Label(header, text="00:00:00", bg=self.CLR_CARD_BG,
                                    fg=self.CLR_FG_LIGHT, font=('Consolas', 11, 'bold'),
                                    padx=8, pady=3)
        self.lbl_elapsed.pack(side='right', padx=6, pady=6)

        self.lbl_status = tk.Label(self.root, text="IDLE", bg=self.CLR_FRAME_BG,
                                   fg=self.CLR_TEXT_DARK, font=('Segoe UI', 11, 'bold'), pady=4)
        self.lbl_status.pack(side='top', fill='x')

        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=8)
        left = ttk.Frame(self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left.pack_propagate(False)
        self.main_pane.add(left, weight=0)
        right = ttk.Frame(self.main_pane)
        self.main_pane.add(right, weight=1)

        self._create_left_panel(left)
        self._create_graph_panel(right)

    def _create_left_panel(self, parent):
        inst = ttk.LabelFrame(parent, text="Instruments")
        inst.pack(fill='x', padx=6, pady=4)
        inst.grid_columnconfigure(1, weight=1)
        ttk.Label(inst, text="Keithley 6221:").grid(row=0, column=0, sticky='w', padx=6, pady=3)
        self.keithley_cb = ttk.Combobox(inst, font=self.FONT_BASE)
        self.keithley_cb.grid(row=0, column=1, sticky='ew', padx=6, pady=3)
        ttk.Label(inst, text="Keithley 2182/2182A:").grid(row=1, column=0, sticky='w', padx=6, pady=3)
        self.k2182_cb = ttk.Combobox(inst, font=self.FONT_BASE)
        self.k2182_cb.grid(row=1, column=1, sticky='ew', padx=6, pady=3)
        ttk.Checkbutton(inst, text="Read T from a Lake Shore 350 (read-only, KRDG?)",
                        variable=self.use_ls350_var).grid(
            row=2, column=0, columnspan=2, sticky='w', padx=6, pady=(6, 2))
        ttk.Label(inst, text="Lake Shore 350:").grid(row=3, column=0, sticky='w', padx=6, pady=3)
        self.ls350_cb = ttk.Combobox(inst, font=self.FONT_BASE)
        self.ls350_cb.grid(row=3, column=1, sticky='ew', padx=6, pady=3)
        ttk.Label(inst, text="LS350 input:").grid(row=4, column=0, sticky='w', padx=6, pady=3)
        self.input_cb = ttk.Combobox(inst, values=("A", "B", "C", "D"), width=4, state='readonly')
        self.input_cb.set("A")
        self.input_cb.grid(row=4, column=1, sticky='w', padx=6, pady=3)
        self.scan_button = ttk.Button(inst, text="Scan for Instruments", command=self.start_visa_scan)
        self.scan_button.grid(row=5, column=0, columnspan=2, sticky='ew', padx=6, pady=4)

        par = ttk.LabelFrame(parent, text="Run Parameters")
        par.pack(fill='x', padx=6, pady=4)
        par.grid_columnconfigure(1, weight=1)
        self.entries = {}
        rows = (
            ("Sample Name", "Sample_A"),
            ("Apply Current (A)", "1E-6"),
            ("Compliance (V)", "10"),
            ("Read Delay (s)", "1"),
            ("Duration (min, opt)", ""),
            ("Average Window (points)", "10"),
        )
        for r, (label, default) in enumerate(rows):
            ttk.Label(par, text=label + ":").grid(row=r, column=0, sticky='w', padx=6, pady=3)
            e = ttk.Entry(par, font=self.FONT_BASE)
            e.insert(0, default)
            e.grid(row=r, column=1, sticky='ew', padx=6, pady=3)
            self.entries[label] = e
        self.entries["Average Window (points)"].bind('<Return>', lambda _e: self._apply_avg_window())
        self.entries["Average Window (points)"].bind('<FocusOut>', lambda _e: self._apply_avg_window())
        ttk.Label(par, text="Blank duration = run until Stop.", font=self.FONT_SMALL).grid(
            row=len(rows), column=0, columnspan=2, sticky='w', padx=6)

        flt = ttk.LabelFrame(par, text="K2182/2182A Filter Settings")
        flt.grid(row=len(rows) + 1, column=0, columnspan=2, sticky='ew', padx=6, pady=(4, 4))
        self.filter_2182_analog_cb = ttk.Checkbutton(
            flt, text="2182 Analog Filter (LPAS)", variable=self.filter_2182_analog_var)
        self.filter_2182_analog_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_2182_analog_cb,
                 "2182/2182A analog low-pass filter (default OFF). ~125 ms/ADC settling penalty and 10 mV range AC attenuation.")
        self.filter_2182_digital_cb = ttk.Checkbutton(
            flt, text="2182 Digital Filter (DFIL)", variable=self.filter_2182_digital_var)
        self.filter_2182_digital_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_2182_digital_cb,
                 "2182/2182A digital moving filter (default ON). Smooths voltage noise on channel 1.")

        ctl = ttk.Frame(parent)
        ctl.pack(fill='x', padx=6, pady=4)
        ctl.grid_columnconfigure((0, 1), weight=1)
        self.file_button = ttk.Button(ctl, text="Browse Save Location...", command=self._browse_save_dir)
        self.file_button.grid(row=0, column=0, columnspan=2, sticky='ew', pady=3)
        self.start_button = ttk.Button(ctl, text="Start", style='Start.TButton',
                                       command=self.start_measurement)
        self.start_button.grid(row=1, column=0, sticky='ew', padx=(0, 3), pady=3)
        self.stop_button = ttk.Button(ctl, text="Stop", style='Stop.TButton',
                                      command=self.stop_measurement, state='disabled')
        self.stop_button.grid(row=1, column=1, sticky='ew', padx=(3, 0), pady=3)

        live = ttk.LabelFrame(parent, text="Live")
        live.pack(fill='x', padx=6, pady=4)
        self.present = {}
        for r, name in enumerate(("R (last)", "R (running avg)", "Voltage", "T (LS350)", "Points")):
            ttk.Label(live, text=name + ":").grid(row=r, column=0, sticky='w', padx=6, pady=1)
            font = self.FONT_BIG if name.startswith("R") else self.FONT_BASE
            lbl = ttk.Label(live, text="--", font=font)
            lbl.grid(row=r, column=1, sticky='w', padx=6, pady=1)
            self.present[name] = lbl

        con = ttk.LabelFrame(parent, text="Console")
        con.pack(fill='both', expand=True, padx=6, pady=4)
        self.console = scrolledtext.ScrolledText(con, state='disabled', bg=self.CLR_CONSOLE_BG,
                                                 fg=self.CLR_FG_LIGHT, font=self.FONT_CONSOLE,
                                                 wrap='word', height=10, bd=0)
        self.console.pack(fill='both', expand=True, padx=4, pady=4)
        self.log("Console ready. Scan for instruments, choose a save location, then Start.")
        self.log("Non-Delta mode: K6221 uses SOUR:CURR:COMP; K2182/2182A uses polled :READ?.")
        if pyvisa is None:
            self.log("CRITICAL: PyVISA not found. Please run 'pip install pyvisa'.")

    def _create_graph_panel(self, parent):
        bar = tk.Frame(parent, bg=self.CLR_GRAPH_BG)
        bar.pack(side='top', fill='x')
        tk.Checkbutton(bar, text="Show running average", variable=self.show_avg_var,
                       bg=self.CLR_GRAPH_BG, command=self._force_plot_refresh).pack(side='left', padx=6)
        tk.Checkbutton(bar, text="Log R axis", variable=self.log_scale_var,
                       bg=self.CLR_GRAPH_BG, command=self._force_plot_refresh).pack(side='left', padx=6)

        self.figure = Figure(figsize=(8, 8), dpi=100, facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, parent)
        self._build_axes()
        toolbar = NavigationToolbar2Tk(self.canvas, parent, pack_toolbar=False)
        toolbar.update()
        toolbar.pack(side='bottom', fill='x')
        self.canvas.get_tk_widget().pack(fill='both', expand=True, padx=4, pady=4)

    def _build_axes(self):
        gs = gridspec.GridSpec(2, 2, figure=self.figure, height_ratios=(2, 1))
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_volt = self.figure.add_subplot(gs[1, 0])
        self.ax_temp = self.figure.add_subplot(gs[1, 1])
        self.line_main, = self.ax_main.plot([], [], color=self.CLR_ACCENT_RED, marker='o',
                                            markersize=3, linestyle='-', linewidth=0.8,
                                            label="R")
        self.line_avg, = self.ax_main.plot([], [], color=self.CLR_AVG, linewidth=2.0,
                                           label="Running avg")
        self.ax_main.set_title("Resistance vs Time", fontweight='bold')
        self.ax_main.set_xlabel("Time (s)")
        self.ax_main.set_ylabel("Resistance (Ohm)")
        self.ax_main.grid(True, linestyle='--', alpha=0.6)
        self.line_volt, = self.ax_volt.plot([], [], color=self.CLR_ACCENT_GOLD, marker='.',
                                            markersize=4, linestyle='-')
        self.ax_volt.set_xlabel("Time (s)")
        self.ax_volt.set_ylabel("Voltage (V)")
        self.ax_volt.grid(True, linestyle='--', alpha=0.6)
        self.line_temp, = self.ax_temp.plot([], [], color=self.CLR_ACCENT_GREEN, marker='.',
                                            markersize=4, linestyle='-')
        self.ax_temp.set_xlabel("Time (s)")
        self.ax_temp.set_ylabel("T LS350 (K)")
        self.ax_temp.grid(True, linestyle='--', alpha=0.6)
        self.figure.tight_layout(pad=2.5)

    # ------------------------------------------------------------ console --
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

    def _set_status(self, text, bg):
        self.lbl_status.config(text=text, bg=bg)

    # ------------------------------------------------------------ run ------
    def _read_config(self):
        """Validate the form and return the worker config (raises ValueError)."""
        sample = self.entries["Sample Name"].get().strip() or "Sample_A"
        current = float(self.entries["Apply Current (A)"].get())
        compliance = float(self.entries["Compliance (V)"].get())
        delay = float(self.entries["Read Delay (s)"].get())
        if not math.isfinite(delay):
            raise ValueError("Read Delay must be a finite number.")
        delay = max(self.MIN_DELAY_S, delay)
        duration_min = parse_duration_min(self.entries["Duration (min, opt)"].get())
        window = parse_window(self.entries["Average Window (points)"].get())
        validate_k6221_current(current, allow_zero=False)
        validate_k6221_compliance(compliance)

        k_visa = self.keithley_cb.get().strip()
        k2182_visa = self.k2182_cb.get().strip()
        use_ls350 = bool(self.use_ls350_var.get())
        ls350_visa = self.ls350_cb.get().strip() if use_ls350 else ""
        if not k_visa or not k2182_visa:
            raise ValueError("Select both Keithley 6221 and Keithley 2182/2182A VISA addresses.")
        if k_visa == k2182_visa:
            raise ValueError("Keithley 6221 and Keithley 2182/2182A VISA addresses must be different.")
        if use_ls350 and not ls350_visa:
            raise ValueError("Select the Lake Shore 350 VISA address, or untick the T read-out.")
        if ls350_visa and ls350_visa in (k_visa, k2182_visa):
            raise ValueError("Keithley and Lake Shore VISA addresses must be different.")

        out_dir = self.save_dir or os.path.join(os.getcwd(), "data")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_sample = "".join(c if c.isalnum() or c in "-_" else "_" for c in sample)
        filepath = os.path.join(out_dir, f"{safe_sample}_{stamp}_R_vs_Time_K6221_K2182.csv")
        return {
            'sample': sample, 'current': current, 'compliance': compliance,
            'delay': delay, 'duration_s': None if duration_min is None else duration_min * 60.0,
            'window': window, 'k_visa': k_visa, 'k2182_visa': k2182_visa, 'ls350_visa': ls350_visa,
            'input': self.input_cb.get() or "A", 'filepath': filepath, 'out_dir': out_dir,
            'check_filters': True,
            'enable_2182_analog_filter': bool(self.filter_2182_analog_var.get()) if hasattr(self, 'filter_2182_analog_var') else False,
            'enable_2182_digital_filter': bool(self.filter_2182_digital_var.get()) if hasattr(self, 'filter_2182_digital_var') else True,
        }

    def start_measurement(self):
        if self.is_running or not self.worker_done.is_set():
            return
        try:
            cfg = self._read_config()
            os.makedirs(cfg['out_dir'], exist_ok=True)
        except Exception as e:
            # Before the run: no dialog anyway, log + banner only.
            self.log(f"ERROR starting R vs Time (K6221 + K2182): {e}")
            self._set_status(f"NOT STARTED: {str(e)[:80]}", self.CLR_ACCENT_RED)
            return

        for lst in self.data_storage.values():
            lst.clear()
        self.avg_window = cfg['window']
        self._avg = RunningAverage(self.avg_window)
        self._clear_plot_for_new_run()
        self.stop_event.clear()
        self.worker_done.clear()
        self.data_queue = queue.Queue()   # issue #53 H: fresh queue per Start
        self.is_running = True
        self._terminal_status = None
        self._set_status("R vs TIME - ACQUIRING", self.CLR_RUN_BANNER)
        self.start_button.config(state='disabled')
        self.stop_button.config(state='normal')
        self._set_controls_enabled(False)

        self.worker_thread = threading.Thread(
            target=self._run_worker, args=(cfg, self.data_queue, self.stop_event), daemon=True)
        self.worker_thread.start()
        self._pump_id = self.root.after(100, self._process_data_queue)
        self._plot_id = self.root.after(250, self._refresh_plot)

    def stop_measurement(self):
        if self.is_running:
            self.log("Stopping R vs Time (K6221 + K2182)...")
            self.stop_event.set()

    def _open_rm(self):
        if pyvisa is None:
            raise ConnectionError("PyVISA is not available.")
        return pyvisa.ResourceManager()

    def _set_controls_enabled(self, enabled: bool):
        entry_state = 'normal' if enabled else 'disabled'
        cb_state = 'readonly' if enabled else 'disabled'
        for w in getattr(self, 'entries', {}).values():
            try:
                w.config(state=entry_state)
            except Exception:
                pass
        for cb in (getattr(self, 'keithley_cb', None),
                   getattr(self, 'k2182_cb', None),
                   getattr(self, 'ls350_cb', None)):
            if cb is not None:
                try:
                    cb.config(state=entry_state)
                except Exception:
                    pass
        if getattr(self, 'input_cb', None) is not None:
            try:
                self.input_cb.config(state=cb_state)
            except Exception:
                pass
        for w in (getattr(self, 'filter_2182_analog_cb', None),
                  getattr(self, 'filter_2182_digital_cb', None)):
            if w is not None:
                try:
                    w.config(state=entry_state)
                except Exception:
                    pass
        if getattr(self, 'scan_button', None) is not None:
            try:
                self.scan_button.config(state=entry_state)
            except Exception:
                pass

    def _run_worker(self, cfg, q, stop_event):
        """Measurement thread. Talks to the GUI only through q."""
        k6221 = None
        k2182 = None
        last_current_a = 0.0
        ls350 = None
        fh = None
        writer = None
        pending_rows = deque(maxlen=500)
        set_keep_awake(True)
        try:
            rm = self._open_rm()

            if cfg['ls350_visa']:
                ls350 = LS350Reader(rm)
                idn350 = ls350.connect(cfg['ls350_visa'], timeout_ms=5000)
                q.put(("log", f"LS350 connected (read-only): {idn350}"))
            else:
                idn350 = "not used"

            k_inst = rm.open_resource(cfg['k_visa'])
            try:
                k_inst.timeout = 10000
                k_idn = k_inst.query("*IDN?").strip()
                validate_k6221_idn(k_idn)
            except Exception:
                try:
                    k_inst.close()
                except Exception:
                    pass
                raise
            k6221 = k_inst
            q.put(("log", f"K6221 connected: {k_idn}"))

            v_inst = rm.open_resource(cfg['k2182_visa'])
            try:
                v_inst.timeout = 15000
                v_idn = v_inst.query("*IDN?").strip()
                validate_k2182_idn(v_idn)
            except Exception:
                try:
                    v_inst.close()
                except Exception:
                    pass
                raise
            k2182 = v_inst
            q.put(("log", f"K2182/2182A connected: {v_idn}"))

            filter_results = setup_k2182(
                k2182,
                enable_lpas=bool(cfg.get('enable_2182_analog_filter', False)),
                enable_dfil=bool(cfg.get('enable_2182_digital_filter', True)),
                log_fn=lambda m: q.put(("log", m)),
            )
            last_current_a = setup_k6221(
                k6221, cfg['compliance'],
                current_range_a=abs(cfg['current']),
                initial_current_a=cfg['current'],
                log_fn=lambda m: q.put(("log", m)),
            )
            q.put(("log", f"K6221 DC source ON at {cfg['current']:.4e} A (Vcomp={cfg['compliance']:g} V)."))

            fh = open(cfg['filepath'], 'w', newline='', encoding='utf-8')
            writer = csv.writer(fh)
            dur = "until Stop" if cfg['duration_s'] is None else f"{cfg['duration_s'] / 60.0:g} min"
            hdr1 = _ascii_safe(
                f"# Sample: {cfg['sample']} | R vs time (non-Delta DC) | I={cfg['current']:.4e} A | "
                f"Vcomp={cfg['compliance']} V | Delay={cfg['delay']:g} s | Duration={dur}")
            filter_hdr = format_k2182_filter_header(
                enable_lpas=bool(cfg.get('enable_2182_analog_filter', False)),
                enable_dfil=bool(cfg.get('enable_2182_digital_filter', True)),
                results=filter_results,
            )
            hdr2 = _ascii_safe(
                f"# K6221: {k_idn} | K2182/2182A: {v_idn} | LS350: {idn350}"
                + (f" (In {cfg['input']}, read-only)" if ls350 is not None else "")
                + f" | {filter_hdr}")
            fh.write(hdr1 + "\n")
            fh.write(hdr2 + "\n")
            writer.writerow(DATA_COLUMNS)
            fh.flush()
            os.fsync(fh.fileno())
            q.put(("log", f"CSV opened: {cfg['filepath']}"))

            t_start = time.time()
            k_misses = 0
            k_next_try = 0.0
            t_misses = 0
            compliance_active = False
            while not stop_event.is_set():
                note = ""
                tripped = False
                if time.monotonic() < k_next_try:
                    voltage, res, note = math.nan, math.nan, "K2182 miss"
                else:
                    try:
                        if k_misses and float(k6221.query("OUTP?")) == 0:
                            raise ConnectionError(
                                "the K6221 source is OFF (power cut?); stop and start the run")
                        voltage = read_k2182_voltage(k2182)
                        res = voltage / cfg['current']
                        tripped = k6221_compliance_tripped(k6221)
                        if tripped is None:
                            note = "compliance_unknown"
                            q.put(("log", "WARN: K6221 compliance status query failed (unknown)."))
                        elif tripped:
                            note = "compliance"
                            if not compliance_active:
                                q.put(("log", "WARNING: K6221 voltage compliance reached (STAT:MEAS:COND? bit 3)."))
                            compliance_active = True
                        else:
                            if compliance_active:
                                q.put(("log", "K6221 voltage compliance cleared."))
                            compliance_active = False
                        if k_misses >= self.MAX_K_MISSES:
                            q.put(("log", f"K2182 answers again after {k_misses} missed readings."))
                            q.put(("alert", ""))
                        k_misses = 0
                    except Exception as ke:
                        k_misses += 1
                        voltage, res = math.nan, math.nan
                        note = "K2182 miss"
                        if k_misses <= self.MAX_K_MISSES or k_misses % 10 == 0:
                            q.put(("log", f"WARN K2182 miss {k_misses}: {ke}"))
                        if k_misses == self.MAX_K_MISSES:
                            q.put(("log", "K2182 NOT ANSWERING: the run goes on and tries again until Stop; "
                                          "the values are NaN meanwhile. If it lost its power, stop and "
                                          "start the run: it is not set up again by itself."))
                            q.put(("alert", "K2182 NOT ANSWERING - TRYING AGAIN"))
                        if k_misses >= self.MAX_K_MISSES:
                            k_next_try = time.monotonic() + self.LINK_RETRY_S[
                                min(k_misses - self.MAX_K_MISSES, len(self.LINK_RETRY_S) - 1)]

                temp = math.nan
                if ls350 is not None:
                    try:
                        temp = ls350.get_temperature(cfg['input'])
                        if t_misses:
                            q.put(("log", "LS350 read-out recovered."))
                        t_misses = 0
                    except Exception as le:
                        t_misses += 1
                        if t_misses in (1, 3) or t_misses % 10 == 0:
                            q.put(("log", f"WARN LS350 read miss ({t_misses}): {le}"))

                elapsed = time.time() - t_start
                stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                pending_rows.append([
                    stamp, f"{elapsed:.2f}",
                    f"{voltage:.6e}" if math.isfinite(voltage) else "NaN",
                    f"{res:.6e}" if math.isfinite(res) else "NaN",
                    f"{cfg['current']:.4e}",
                    f"{temp:.4f}" if math.isfinite(temp) else "NaN",
                    "?" if tripped is None else ("1" if tripped else "0"),
                    _ascii_safe(note),
                ])
                try:
                    while pending_rows:
                        writer.writerow(pending_rows[0])
                        pending_rows.popleft()
                    fh.flush()
                    os.fsync(fh.fileno())
                except Exception as we:
                    q.put(("log", f"WARN CSV write failed (buffering): {we}"))

                q.put(("point", {'time': elapsed, 'voltage': voltage, 'res': res, 'temp': temp}))

                if cfg['duration_s'] is not None and elapsed >= cfg['duration_s']:
                    q.put(("log", f"Duration of {cfg['duration_s'] / 60.0:g} min reached. Complete."))
                    q.put(("status", (f"COMPLETE: {format_elapsed(elapsed)} elapsed", self.CLR_DONE)))
                    break

                deadline = time.monotonic() + cfg['delay']
                while time.monotonic() < deadline and not stop_event.is_set():
                    time.sleep(0.05)

        except Exception as exc:
            q.put(("error", str(exc)))
        finally:
            set_keep_awake(False)
            probs = shutdown_k6221(k6221, last_current_a=last_current_a, close=False)
            if k6221 is not None:
                try:
                    if float(k6221.query("OUTP?")) != 0:
                        probs.append("K6221 OUTPUT IS STILL ON - CHECK FRONT PANEL")
                except Exception as exc:
                    probs.append(f"K6221 OUTPUT OFF NOT CONFIRMED - CHECK FRONT PANEL ({exc})")
                try:
                    k6221.close()
                except Exception:
                    pass
            if k2182 is not None:
                try:
                    k2182.write("*RST")
                    k2182.write(":INIT:CONT ON")
                except Exception:
                    pass
                finally:
                    try:
                        k2182.close()
                    except Exception:
                        pass
                k2182 = None
            if ls350 is not None:
                ls350.close()
            if probs:
                q.put(("log", f"SHUTDOWN WARNINGS: {'; '.join(probs)}"))
            elif k6221 is not None:
                q.put(("log", "Shutdown clean: K6221 ramped to 0 & OFF, sessions closed."))
            if fh is not None:
                try:
                    while pending_rows:
                        writer.writerow(pending_rows.popleft())
                    fh.flush()
                    os.fsync(fh.fileno())
                    fh.close()
                except Exception:
                    pass
            self.worker_done.set()
            q.put(("done", None))

    def _process_data_queue(self):
        self._pump_id = None
        done = False
        q = self.data_queue
        try:
            while True:
                kind, payload = q.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "error":
                    self.log(f"RUNTIME ERROR: {payload}")
                    self._beep()
                    self._terminal_status = (f"ERROR: {payload[:80]}", self.CLR_ACCENT_RED)
                    self._set_status(*self._terminal_status)
                elif kind == "alert":
                    self._set_status(payload or "RUNNING", self.CLR_ACCENT_RED if payload else self.CLR_DONE)
                    if payload:
                        self._beep()
                elif kind == "status":
                    self._terminal_status = payload
                    self._set_status(*payload)
                elif kind == "point":
                    self._handle_point(payload)
                elif kind == "done":
                    done = True
                    break
        except queue.Empty:
            pass

        if done:
            self.is_running = False
            if self._plot_id is not None:
                try:
                    self.root.after_cancel(self._plot_id)
                except Exception:
                    pass
                self._plot_id = None
            self._redraw_plots()
            if self._terminal_status is None:
                self._set_status("STOPPED", self.CLR_FRAME_BG)
            self.start_button.config(state='normal')
            self.stop_button.config(state='disabled')
            self._set_controls_enabled(True)
            if self._closing_pending:
                self.root.destroy()
            return
        self._pump_id = self.root.after(100, self._process_data_queue)

    def _handle_point(self, d):
        avg = self._avg.add(d['res'])
        st = self.data_storage
        st['time'].append(d['time'])
        st['voltage'].append(d['voltage'])
        st['resistance'].append(d['res'])
        st['temperature'].append(d['temp'])
        st['avg'].append(avg)

        def fmt(v, unit, spec=".4e"):
            return f"{v:{spec}} {unit}" if math.isfinite(v) else "NaN"

        self.lbl_elapsed.config(text=format_elapsed(d['time']))
        self.present["R (last)"].config(text=fmt(d['res'], "Ohm"))
        self.present["R (running avg)"].config(text=fmt(avg, "Ohm"))
        self.present["Voltage"].config(text=fmt(d['voltage'], "V", ".3e"))
        self.present["T (LS350)"].config(text=fmt(d['temp'], "K", ".3f"))
        self.present["Points"].config(text=str(len(st['time'])))
        self._plot_dirty = True

    def _apply_avg_window(self):
        """Window change (mid-run allowed): recompute the on-screen average."""
        try:
            n = parse_window(self.entries["Average Window (points)"].get())
        except ValueError as e:
            self.log(f"WARN: {e} Keeping {self.avg_window}.")
            return
        if n == self.avg_window:
            return
        self.avg_window = n
        series = running_average(self.data_storage['resistance'], n)
        self.data_storage['avg'][:] = series
        self._avg = RunningAverage(n)
        for v in self.data_storage['resistance'][-n:]:
            self._avg.add(v)
        self.log(f"Running average window set to {n} points (display only).")
        self._force_plot_refresh()

    # ------------------------------------------------------------ plots ----
    def _force_plot_refresh(self):
        self._plot_dirty = True
        if not self.is_running:
            self._redraw_plots()

    def _redraw_plots(self):
        st = self.data_storage
        t = st['time']
        self.line_main.set_data(t, st['resistance'])
        if self.show_avg_var.get():
            self.line_avg.set_data(t, st['avg'])
            self.line_avg.set_label(f"Running avg ({self.avg_window} pts)")
            self.ax_main.legend(loc='best', fontsize=9)
        else:
            self.line_avg.set_data([], [])
            leg = self.ax_main.get_legend()
            if leg is not None:
                leg.remove()
        self.line_volt.set_data(t, st['voltage'])
        self.line_temp.set_data(t, st['temperature'])
        log_y = bool(self.log_scale_var.get())
        self.ax_main.set_yscale('log' if log_y else 'linear')
        self._autoscale(self.ax_main, t, st['resistance'], log_y=log_y)
        self._autoscale(self.ax_volt, t, st['voltage'])
        self._autoscale(self.ax_temp, t, st['temperature'])
        self.canvas.draw_idle()

    def _clear_plot_for_new_run(self):
        for ln in (self.line_main, self.line_avg, self.line_volt, self.line_temp):
            ln.set_data([], [])
        for ax in (self.ax_main, self.ax_volt, self.ax_temp):
            ax.relim()
            ax.autoscale_view()
        self._plot_dirty = False
        self.canvas.draw_idle()

    def _refresh_plot(self):
        self._plot_id = None
        if self._plot_dirty:
            self._plot_dirty = False
            self._redraw_plots()
        if self.is_running:
            self._plot_id = self.root.after(250, self._refresh_plot)

    @staticmethod
    def _autoscale(ax, x, y, log_y=False, margin=0.05):
        pairs = [(a, b) for a, b in zip(x, y)
                 if math.isfinite(a) and math.isfinite(b) and (not log_y or b > 0)]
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

    # ------------------------------------------------------------ VISA -----
    def start_visa_scan(self):
        self.scan_button.config(state='disabled')
        self.log("Scanning for VISA instruments...")
        threading.Thread(target=self._visa_scan_worker, daemon=True).start()
        self.root.after(100, self._process_visa_queue)

    def _visa_scan_worker(self):
        try:
            self.visa_queue.put(self._open_rm().list_resources())
        except Exception as e:
            self.visa_queue.put(e)

    def _process_visa_queue(self):
        try:
            result = self.visa_queue.get_nowait()
        except queue.Empty:
            self.root.after(100, self._process_visa_queue)
            return
        if isinstance(result, Exception):
            self.log(f"ERROR during VISA scan: {result}")
        elif result:
            self.log(f"Found: {result}")
            self.keithley_cb['values'] = result
            self.k2182_cb['values'] = result
            self.ls350_cb['values'] = result
            for res in result:   # address hints only; *IDN? decides at Start
                if _is_gpib_address(res, K6221_ADDRESS_HINT):
                    self.keithley_cb.set(res)
                if _is_gpib_address(res, K2182_ADDRESS_HINT):
                    self.k2182_cb.set(res)
                if _is_gpib_address(res, "::12::"):
                    self.ls350_cb.set(res)
        else:
            self.log("No VISA instruments found.")
        self.scan_button.config(state='normal')

    def _browse_save_dir(self):
        path = filedialog.askdirectory()
        if path:
            self.save_dir = path
            self.log(f"Save location set to: {path}")

    # ------------------------------------------------------------ close ----
    def _on_closing(self):
        if self.is_running or not self.worker_done.is_set():
            if not messagebox.askyesno("Exit", "Measurement is running. Stop and exit?"):
                return
            self._closing_pending = True
            self._close_deadline = time.monotonic() + 30.0
            self.stop_measurement()
            self.root.after(100, self._poll_close_ready)
        else:
            self.root.destroy()

    def _poll_close_ready(self):
        if self.worker_done.is_set():
            self.root.destroy()
            return
        if time.monotonic() >= self._close_deadline:
            self.log("WARNING: Shutdown did not finish within 30 s; check K6221 front panel.")
            if messagebox.askyesno(
                "Shutdown Timeout",
                "The measurement thread has not finished shutting down after 30 s.\n"
                "Check the Keithley 6221 front panel to confirm OUTPUT is OFF.\n\n"
                "Yes: close anyway. No: keep waiting.",
                icon='warning', default='no'):
                self.root.destroy()
                return
            self._close_deadline = time.monotonic() + 30.0
        self.root.after(100, self._poll_close_ready)


def main():
    root = tk.Tk()
    RVsTimeK6221K2182GUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
