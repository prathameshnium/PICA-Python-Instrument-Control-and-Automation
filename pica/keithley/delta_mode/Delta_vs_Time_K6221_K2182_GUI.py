"""
Module: Delta_vs_Time_K6221_K2182_GUI.py
Purpose: Low-Resistance Delta Mode R vs time (GitHub Issue #53 item V):
         * Keithley 6221 + 2182A in Delta Mode at a FIXED current
           (10 nOhm - 100 MOhm); no temperature control of any kind.
         * Plots R against elapsed time, with an on-screen running average
           over a user-set number of points (display only; the data file
           holds the raw readings).
         * Runs until Stop, or until an optional duration limit.
         * Optional read-only temperature column from a Lake Shore 350
           (KRDG? only, *IDN? checked; never writes a setting).
Version: 1.0 (20 Dec 2026): EXPERIMENTAL / UNTESTED ON HARDWARE. Instrument
         code copied from Delta_RT_K6221_K2182_CCR_Sensing_GUI.py v2.1
         (*IDN? check before any 6221 command, arm/trigger/read sequence,
         SOUR:SWE:ABOR + SOUR:CLE:IMM shutdown only on a verified 6221,
         Windows keep-awake, 3 consecutive Keithley misses end the run).

Built as a 100% standalone PICA module with zero shared-backend imports.

Compliance is sent as `SOUR:CURR:COMP <V>` (6221 manual: 0.1 to 105 V),
before Delta is armed.
"""

import csv              # data-file rows, same writer as the other Delta modules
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
# --- Helpers copied from Delta_RT_K6221_K2182_CCR_Sensing_GUI.py v2.1      ---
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


def validate_keithley_idn(idn: str) -> None:
    """Refuse to send reset/delta commands unless *IDN? identifies a Keithley 6221."""
    up = str(idn or "").upper()
    if "6221" not in up:
        raise RuntimeError(
            f"'{idn}' is not a Keithley Model 6221. "
            "Check that the Keithley and Lake Shore VISA addresses are not swapped."
        )


def validate_delta_params(current_a: float, compliance_v: float) -> None:
    """Validate Keithley 6221 Delta Mode current and compliance limits."""
    check_delta_current(current_a)
    if not math.isfinite(compliance_v) or not (0.1 <= compliance_v <= 105.0):
        raise ValueError(
            f"Compliance voltage must be 0.1-105 V for K6221, got {compliance_v:g} V."
        )


def ascii_label(text) -> str:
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


def _fmt_filter_state(val):
    if val is True:
        return "ON"
    if val is False:
        return "OFF"
    return str(val)


def configure_delta_filters(
    keithley,
    nvpr,
    *,
    enable_2182_analog_filter=False,
    enable_2182_digital_filter=True,
    enable_6221_avg_filter=False,
    log_fn=None,
    ser_wait_s=0.2,
):
    """Query, log, and reconcile Keithley 2182 (LPAS/DFIL) and 6221 (SENS1:AVER) filters.

    Runs BEFORE SOUR:DELT:ARM. 2182 RS-232 passthrough commands are only sent
    when SOUR:DELT:NVPR? replied 1. Never raises on filter query/write timeout.
    """
    _log = log_fn if callable(log_fn) else print
    results = {
        "k2182_lpas_initial": "unknown",
        "k2182_lpas_final": "unknown",
        "k2182_dfil_initial": "unknown",
        "k2182_dfil_final": "unknown",
        "k6221_aver_initial": "unknown",
        "k6221_aver_final": "unknown",
        "k2182_lpas_requested": bool(enable_2182_analog_filter),
        "k2182_dfil_requested": bool(enable_2182_digital_filter),
        "k6221_aver_requested": bool(enable_6221_avg_filter),
    }

    def _ser_query(payload, max_polls=3):
        keithley.write(f'SYST:COMM:SER:SEND "{payload}"')
        if ser_wait_s:
            time.sleep(ser_wait_s)
        reply = ""
        for attempt in range(max(1, int(max_polls))):
            reply = str(keithley.query("SYST:COMM:SER:ENT?")).strip()
            if reply:
                return reply
            if attempt + 1 < max_polls and ser_wait_s:
                time.sleep(ser_wait_s)
        return reply

    def _ser_write(payload):
        keithley.write(f'SYST:COMM:SER:SEND "{payload}"')
        if ser_wait_s:
            time.sleep(ser_wait_s)

    if nvpr == 1:
        for tag, label, desired, key_prefix in (
            ("LPAS", "K2182 Analog Filter (LPAS)", bool(enable_2182_analog_filter), "k2182_lpas"),
            ("DFIL", "K2182 Digital Filter (DFIL)", bool(enable_2182_digital_filter), "k2182_dfil"),
        ):
            q_cmd = f":SENS:VOLT:CHAN1:{tag}?"
            try:
                raw = _ser_query(q_cmd)
                if not raw:
                    _log(f"WARN: {label} query returned empty reply (serial timeout?); skipping update.")
                    continue
                cur = _parse_filter_bool(raw)
                if cur is None:
                    _log(f"WARN: {label} returned unparseable reply (raw={raw!r}); skipping update.")
                    continue
                results[f"{key_prefix}_initial"] = _fmt_filter_state(cur)
                results[f"{key_prefix}_final"] = _fmt_filter_state(cur)
                _log(f"{label} initial state: {_fmt_filter_state(cur)} (raw={raw!r})")
                if cur != desired:
                    target = _fmt_filter_state(desired)
                    results[f"{key_prefix}_final"] = "unknown"
                    _log(f"{label} changing {_fmt_filter_state(cur)} -> {target}...")
                    _ser_write(f":SENS:VOLT:CHAN1:{tag} {target}")
                    rb_raw = _ser_query(q_cmd)
                    rb_val = _parse_filter_bool(rb_raw)
                    if rb_val is not None:
                        results[f"{key_prefix}_final"] = _fmt_filter_state(rb_val)
                        if rb_val == desired:
                            _log(f"{label} confirmed: {_fmt_filter_state(rb_val)} (raw={rb_raw!r})")
                        else:
                            _log(
                                f"WARN: {label} readback mismatch "
                                f"(requested {target}, read {_fmt_filter_state(rb_val)}, raw={rb_raw!r})."
                            )
                    else:
                        _log(f"WARN: {label} readback empty/unparseable (raw={rb_raw!r}).")
                else:
                    _log(f"{label} already matches requested state ({_fmt_filter_state(desired)}).")
            except Exception as exc:
                _log(f"WARN: {label} check failed ({type(exc).__name__}: {exc}).")
                _drop_late_k6221_reply(keithley)      # Delta is not armed yet
    else:
        _log(
            f"2182 RS-232 link not detected (SOUR:DELT:NVPR? = {nvpr}); "
            "skipping K2182 LPAS/DFIL filter check."
        )
        results["k2182_lpas_initial"] = "skipped"
        results["k2182_lpas_final"] = "skipped"
        results["k2182_dfil_initial"] = "skipped"
        results["k2182_dfil_final"] = "skipped"

    try:
        raw = str(keithley.query("SENS1:AVER:STAT?")).strip()
        if not raw:
            _log("WARN: K6221 Avg Filter (SENS1:AVER) query returned empty reply; skipping update.")
        else:
            cur = _parse_filter_bool(raw)
            if cur is None:
                _log(f"WARN: K6221 Avg Filter (SENS1:AVER) unparseable reply (raw={raw!r}); skipping update.")
            else:
                desired = bool(enable_6221_avg_filter)
                results["k6221_aver_initial"] = _fmt_filter_state(cur)
                results["k6221_aver_final"] = _fmt_filter_state(cur)
                _log(f"K6221 Avg Filter (SENS1:AVER) initial state: {_fmt_filter_state(cur)} (raw={raw!r})")
                if cur != desired:
                    target = _fmt_filter_state(desired)
                    results["k6221_aver_final"] = "unknown"
                    _log(f"K6221 Avg Filter (SENS1:AVER) changing {_fmt_filter_state(cur)} -> {target}...")
                    keithley.write(f"SENS1:AVER:STAT {target}")
                    rb_raw = str(keithley.query("SENS1:AVER:STAT?")).strip()
                    rb_val = _parse_filter_bool(rb_raw)
                    if rb_val is not None:
                        results["k6221_aver_final"] = _fmt_filter_state(rb_val)
                        if rb_val == desired:
                            _log(f"K6221 Avg Filter (SENS1:AVER) confirmed: {_fmt_filter_state(rb_val)} (raw={rb_raw!r})")
                        else:
                            _log(
                                f"WARN: K6221 Avg Filter (SENS1:AVER) readback mismatch "
                                f"(requested {target}, read {_fmt_filter_state(rb_val)}, raw={rb_raw!r})."
                            )
                    else:
                        _log(f"WARN: K6221 Avg Filter (SENS1:AVER) readback empty/unparseable (raw={rb_raw!r}).")
                else:
                    _log(f"K6221 Avg Filter (SENS1:AVER) already matches requested state ({_fmt_filter_state(desired)}).")
    except Exception as exc:
        _log(f"WARN: K6221 Avg Filter (SENS1:AVER) check failed ({type(exc).__name__}: {exc}).")
        _drop_late_k6221_reply(keithley)      # Delta is not armed yet

    return results


def format_filter_header(
    enable_2182_analog_filter=False,
    enable_2182_digital_filter=True,
    enable_6221_avg_filter=False,
    results=None,
):
    """Return an ASCII-safe header summary string for the CSV metadata."""
    if isinstance(results, dict):
        lpas = results.get("k2182_lpas_final", _fmt_filter_state(bool(enable_2182_analog_filter)))
        dfil = results.get("k2182_dfil_final", _fmt_filter_state(bool(enable_2182_digital_filter)))
        aver = results.get("k6221_aver_final", _fmt_filter_state(bool(enable_6221_avg_filter)))
    else:
        lpas = _fmt_filter_state(bool(enable_2182_analog_filter))
        dfil = _fmt_filter_state(bool(enable_2182_digital_filter))
        aver = _fmt_filter_state(bool(enable_6221_avg_filter))
    return f"Filters: 2182_LPAS={lpas}; 2182_DFIL={dfil}; 6221_AVER={aver}"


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


# -----------------------------------------------------------------------------
# K6221 DELTA RECOVERY BLOCK (byte-identical in the 8 Delta Mode GUIs; checked
# by tests/test_delta_k6221_recovery.py, so change it in all of them)
#
# An armed 6221 ignores ordinary commands, *IDN? included. A run that ended on
# a bus error therefore left Delta Mode on, and the next Start failed on its
# first *IDN?. Everything here starts with a Selected Device Clear, which is
# addressed to the 6221 only: no interface clear, no rm.close(), because the
# Lake Shore units share the bus.
# -----------------------------------------------------------------------------

K6221_ON_BANNER = "CRITICAL: K6221 MAY STILL BE ON - PRESS LOCAL->EXIT OR START"
K6221_ON_TITLE = "K6221 MAY STILL BE ON"
K6221_ON_HELP = (
    "K6221 OFF was NOT confirmed: Delta Mode and its current may still be on. "
    "On the 6221 front panel press LOCAL, then EXIT (or OUTPUT OFF), "
    "or click Start to auto-recover (the 6221 is cleared before the new run)."
)
K6221_FATAL_ARM_ERRORS = (-221, -241, 419)
# SOUR:DELT:ARM? while arming, and after an abort: the lab 6221 took 2.4 s to
# answer it then (28 Dec 2026, 6 of 6).
K6221_ARM_TIMEOUT_MS = 5000
# After a failed clear or write the next command waits this long only: a live
# 6221 takes a command within milliseconds, a dead bus takes none.
K6221_DEAD_TIMEOUT_MS = 1000
K6221_BUS_DEAD = "bus dead (no command and no device clear got through)"
_NO_TIMEOUT = object()


class K6221StillOnError(RuntimeError):
    """A verified 6221 still reports Delta Mode armed after the recovery."""


def is_k6221_idn(idn):
    """True for a Keithley 6221 *IDN? reply. The maker and the model field are
    checked: '6221' alone also occurs in a stale reading (+1.662210E-03)."""
    text = str(idn or "").upper().replace(" ", "")
    fields = text.split(",")
    return "KEITHLEY" in text and "6221" in (fields[1] if len(fields) > 1 else text)


def _swap_k6221_timeout(inst, value):
    """Set inst.timeout and return the old value (_NO_TIMEOUT if it has none)."""
    if value is _NO_TIMEOUT:
        return _NO_TIMEOUT
    try:
        old = inst.timeout
        inst.timeout = value
        return old
    except Exception:          # no such attribute, or the session is dead
        return _NO_TIMEOUT


def _k6221_query(inst, command, timeout_ms=3000):
    """One query under its own short timeout; the session timeout is put back."""
    old = _swap_k6221_timeout(inst, timeout_ms)
    try:
        return str(inst.query(command)).strip()
    finally:
        _swap_k6221_timeout(inst, old)


def _clear_k6221(inst):
    """Selected Device Clear, if the session has one. Returns the error or None."""
    clear = getattr(inst, "clear", None)
    if callable(clear):
        try:
            clear()
        except Exception as e:
            return e
    return None


def _drop_late_k6221_reply(inst):
    """Device clear with a short timeout. Never while Delta runs: it ends it."""
    old = _swap_k6221_timeout(inst, K6221_DEAD_TIMEOUT_MS)
    _clear_k6221(inst)
    _swap_k6221_timeout(inst, old)


def refuse_status_number(reply):
    """A Delta reading is '+1.2E-06,+2.1E-01'. A bare '136' or '1' is a late
    answer to a status question and must not be saved as volts."""
    if str(reply).strip().lstrip("+-").isdigit():
        raise ValueError(f"the 6221 sent {str(reply).strip()!r} instead of a reading")


def _read_k6221_errors(inst, max_reads=8):
    """Read SYST:ERR? until code 0. Returns ([(code, reply), ...], exception)."""
    errors = []
    for _ in range(max_reads):
        try:
            raw = _k6221_query(inst, "SYST:ERR?")
        except Exception as e:
            return errors, e
        try:
            code = int(float(raw.split(",")[0]))
        except ValueError:
            break              # not an error-queue reply
        if code == 0:
            break
        errors.append((code, raw))
    return errors, None


def recover_k6221_delta(inst, log_fn=None, timeout_ms=3000, sleep_fn=None):
    """Take a 6221 out of Delta Mode and check it: (ok, problems).

    Device clear, SOUR:SWE:ABOR, SOUR:CLE:IMM, then SOUR:DELT:ARM? and OUTP?
    must both read 0; two attempts. If the clear and both writes fail, the bus
    is dead: the check and the second attempt are left out, as they could only
    time out again. Only for a session that *IDN? has shown to be a 6221, or
    one reopened on that same address in the same run.
    """
    sleep = sleep_fn if callable(sleep_fn) else time.sleep
    problems = []

    def note(text):
        problems.append(text)
        if callable(log_fn):
            log_fn(f"WARN: {text}")

    old_timeout = _swap_k6221_timeout(inst, timeout_ms)
    try:
        for attempt in (1, 2):
            tag = f"K6221 recovery {attempt}/2"
            _swap_k6221_timeout(inst, timeout_ms)
            dead_ms = min(timeout_ms, K6221_DEAD_TIMEOUT_MS)
            error = _clear_k6221(inst)
            if error is None:
                sleep(0.2)
            else:
                note(f"{tag}: device clear failed: {error}")
                _swap_k6221_timeout(inst, dead_ms)
            sent = 0
            for command in ("SOUR:SWE:ABOR", "SOUR:CLE:IMM"):
                try:
                    inst.write(command)
                except Exception as e:
                    note(f"{tag}: {command} failed: {e}")
                    _swap_k6221_timeout(inst, dead_ms)
                else:
                    sent += 1
                    sleep(0.2)
            if error is not None and not sent:
                note(f"{tag}: {K6221_BUS_DEAD}")
                break
            if sent == 2:         # both commands got through
                _swap_k6221_timeout(inst, max(timeout_ms, K6221_ARM_TIMEOUT_MS))
            try:
                armed = str(inst.query("SOUR:DELT:ARM?")).strip()
                output = str(inst.query("OUTP?")).strip()
            except Exception as e:
                note(f"{tag}: OFF check failed: {e}")
                continue
            if _parse_filter_bool(armed) is False and _parse_filter_bool(output) is False:
                return True, problems
            note(f"{tag}: still armed={armed}, output={output}")
    finally:
        _swap_k6221_timeout(inst, old_timeout)
    return False, problems


def shutdown_k6221_delta(inst, rm=None, visa_addr=None, close_session=True,
                         log_fn=None, timeout_ms=3000, sleep_fn=None):
    """End Delta Mode and close the session: (status, problems). Never raises.

    status is "never_connected", "verified_off" or "not_confirmed". If the
    session is dead and rm / visa_addr are given, the 6221 is reopened on that
    address and tried again; the reopened session is always closed here.
    """
    if inst is None:
        return "never_connected", []
    problems = []

    def attempt(session, wait_ms):
        try:
            ok, found = recover_k6221_delta(session, log_fn, wait_ms, sleep_fn)
        except Exception as e:
            ok, found = False, [f"K6221 recovery failed: {e}"]
        problems.extend(found)
        return ok

    def close(session):
        try:
            session.close()
        except Exception as e:
            problems.append(f"K6221 close failed: {e}")

    ok = attempt(inst, timeout_ms)
    reopen = not ok and rm is not None and bool(visa_addr)
    if close_session or reopen:
        close(inst)
    if reopen:
        try:
            fresh = rm.open_resource(visa_addr)
        except Exception as e:
            problems.append(f"K6221 reopen failed: {e}")
        else:
            ok = attempt(fresh, min(timeout_ms, 1500))
            close(fresh)
    return ("verified_off" if ok else "not_confirmed"), problems


def k6221_bus_dead(status, problems):
    """True if the shutdown ended with a 6221 that took neither an OFF command
    nor a device clear (on the reopened session too, if there was one)."""
    tries = [p for p in problems if p.startswith("K6221 recovery ")]
    return status == "not_confirmed" and bool(tries) and tries[-1].endswith(K6221_BUS_DEAD)


def k6221_shutdown_report(status, problems, others=(), unresolved=(),
                          clean_prefix="", tag="SHUTDOWN WARNINGS"):
    """Console lines for the end of a run. "Shutdown clean" appears only when
    nothing went wrong and the 6221 is verified off (or was never connected).
    unresolved: 6221 problems of an earlier run that were never cleared up."""
    lines = []
    if status == "not_confirmed":
        lines.append(f"CRITICAL: {K6221_ON_HELP} Details: {'; '.join(problems)}")
    elif status == "never_connected" and unresolved:
        lines.append("CRITICAL: the K6221 was not reached in this run, and its last "
                     f"shutdown was not confirmed. {K6221_ON_HELP}")
    rest = list(others) + (list(problems) if status == "verified_off" else [])
    if rest:
        lines.append(f"{tag}: {'; '.join(rest)}")
        if status == "verified_off":
            lines.append("K6221 verified OFF.")
    elif not lines:
        lines.append(f"Shutdown clean: {clean_prefix}" + (
            "K6221 verified OFF, sessions closed." if status == "verified_off"
            else "sessions closed (K6221 was not connected)."))
    return lines


def connect_verified_k6221(rm, visa_addr, work_timeout_ms=25000, probe_timeout_ms=3000,
                           log_fn=None, sleep_fn=None):
    """Open the 6221, check *IDN?, end any Delta run left on it: (inst, idn).

    A silent or garbled *IDN? is retried once after a device clear. Until
    *IDN? names a 6221 nothing is written; a wrong instrument is closed.
    """
    say = log_fn if callable(log_fn) else print
    sleep = sleep_fn if callable(sleep_fn) else time.sleep
    inst = rm.open_resource(visa_addr)
    try:
        inst.timeout = probe_timeout_ms
        idn, error = "", None
        for attempt in (1, 2):
            if attempt == 2:
                say(f"WARN: no 6221 *IDN? at {visa_addr} ({error or repr(idn)}); "
                    "sending a device clear and asking once more.")
                _clear_k6221(inst)
                sleep(0.2)
            try:
                idn, error = str(inst.query("*IDN?")).strip(), None
            except Exception as e:
                idn, error = "", e
            if is_k6221_idn(idn):
                break
        else:
            if error is not None:
                raise RuntimeError(
                    f"No *IDN? reply at {visa_addr} ({error}). If the Keithley 6221 is "
                    "stuck in Delta Mode, press LOCAL, then EXIT (or OUTPUT OFF) on its "
                    "front panel and click Start again.")
            raise RuntimeError(
                f"'{idn}' is not a Keithley Model 6221. Check that the Keithley and "
                "temperature controller VISA addresses are not swapped.")
        ok, problems = recover_k6221_delta(inst, log_fn=say, timeout_ms=probe_timeout_ms,
                                           sleep_fn=sleep)
        if not ok:
            try:
                armed = _parse_filter_bool(inst.query("SOUR:DELT:ARM?"))
            except Exception:
                armed = None
            if armed:
                raise K6221StillOnError(
                    "The Keithley 6221 is still armed in Delta Mode after two recovery "
                    "attempts. Press LOCAL, then EXIT (or OUTPUT OFF) on its front panel "
                    f"and click Start again. ({'; '.join(problems)})")
            say("WARN: the 6221 OFF state was not confirmed before setup; "
                "going on with the reset.")
        inst.timeout = work_timeout_ms
        return inst, idn
    except Exception:
        try:
            inst.close()
        except Exception:
            pass
        raise


def check_delta_current(current_a):
    """Refuse a Delta current the 6221 does not take, and say why."""
    # Keithley 6220/6221 Reference Manual, 622x-901-01 Rev. C (Oct 2008); two
    # independent readings of the manual agreed (26 Dec 2026):
    #   p. 5-24: "I-High can be set from 0 to +105mA and I-Low can be set from 0 to
    #       -105mA." Setting I-High sets I-Low to the same size, negative.
    #   p. 5-31, Table 5-3: SOUR:DELT:HIGH "<NRf> = 0 to 105e-3", default 1e-3 (1 mA).
    #       (Table 14-6, p. 14-9, prints the default as 1e3: a misprint.)
    #   p. 10-17: "An invalid command generates an error and is not executed." So a
    #       refused HIGH should leave the 1 mA of *RST in place (inferred, not
    #       stated outright, not checked on the bench).
    # Only Pulse Delta takes a negative HIGH (p. 5-49, Table 5-4).
    # The 6221 does take 0; it is refused here because R = V/I needs a current.
    if math.isfinite(current_a) and 0 < current_a <= 0.105:
        return
    if math.isfinite(current_a) and current_a < 0:
        raise ValueError(
            f"Apply Current {current_a:g} A is negative, and Delta Mode does not accept "
            "a negative value. Why: the 6221 already switches between +I and -I by "
            f"itself, so enter only the size, {abs(current_a):g} A. It takes 0 to 0.105 A "
            "here; a refused value could leave it at its default of 1 mA, which may "
            "damage the sample.")
    raise ValueError(
        f"Apply Current must be above 0 and at most 0.105 A (105 mA) for K6221 "
        f"Delta Mode, got {current_a:g} A.")


def setup_keithley_delta(
    keithley,
    current_a,
    compliance_v,
    log_fn=None,
    check_filters=False,
    enable_2182_analog_filter=False,
    enable_2182_digital_filter=True,
    enable_6221_avg_filter=False,
    stop_event=None,
):
    """Arm verified Keithley 6221 + 2182A for Delta Mode without addressing 2182A.

    stop_event (optional): once it is set this returns early, perhaps with the
    6221 armed. The caller checks it next and runs shutdown_k6221_delta().
    """
    check_delta_current(current_a)      # before anything is sent
    say = log_fn if callable(log_fn) else print

    def stopped():
        return stop_event is not None and stop_event.is_set()

    keithley.write("*rst; status:preset; *cls")
    nvpr = None
    for attempt in range(4):
        if attempt:
            time.sleep(0.3)
        if stopped():
            return None
        try:
            nvpr = int(float(_k6221_query(keithley, "SOUR:DELT:NVPR?")))
        except Exception as e:
            say(f"WARN: SOUR:DELT:NVPR? failed: {e}")
            _clear_k6221(keithley)      # a late reply must not answer the next query
        if nvpr == 1:
            break
    else:
        say(f"WARN: SOUR:DELT:NVPR? = {nvpr} after 4 tries "
            "(check the 6221-2182A RS-232 / Trigger Link cables; the 6221 manual "
            "also asks for 2182 firmware A10+ or 2182A firmware C01+).")
    filter_results = None
    if check_filters:
        filter_results = configure_delta_filters(
            keithley,
            nvpr,
            enable_2182_analog_filter=enable_2182_analog_filter,
            enable_2182_digital_filter=enable_2182_digital_filter,
            enable_6221_avg_filter=enable_6221_avg_filter,
            log_fn=log_fn,
        )
    if stopped():
        return filter_results
    # A leftover "1" here would pass for a successful arm further down.
    try:
        armed = _k6221_query(keithley, "SOUR:DELT:ARM?")
    except Exception as e:
        raise RuntimeError(f"Keithley 6221: SOUR:DELT:ARM? failed before arming: {e}")
    if _parse_filter_bool(armed) is not False:
        raise RuntimeError(
            f"Keithley 6221 is not disarmed before setup (SOUR:DELT:ARM? = {armed}). "
            "Press LOCAL, then EXIT on its front panel and click Start again.")
    keithley.write(f"SOUR:DELT:HIGH {current_a}")
    # Voltage compliance (fixed 23 Dec 2026: SOUR:DELT:PROT was sent before).
    # Keithley 6220/6221 Reference Manual, 622x-901-01 Rev. C (Oct 2008):
    #   p. 3-17, Table 3-2: "CURRent:COMPliance <NRf>  Sets voltage compliance
    #       (volts). <NRf> = 0.1 to 105"; p. 14-8, Table 14-6: default 10 V.
    #   p. 5-31, Table 5-3 lists every Delta command: no SOUR:DELT:PROT there,
    #       nor anywhere else in the manual.
    #   p. 5-24: Delta can abort "if the current source goes into compliance",
    #       so the source's own limit is taken to apply in Delta Mode (inferred,
    #       not stated outright; bench check pending).
    # Must stay before SOUR:DELT:ARM.
    keithley.write(f"SOUR:CURR:COMP {compliance_v}")
    errors, failure = _read_k6221_errors(keithley)
    for _code, raw in errors:
        say(f"WARN: K6221 SYST:ERR? before arming: {raw}")
    if any(code == -222 for code, _raw in errors):
        # The current or the compliance was refused: arming now would run the
        # sample at another value than the one asked for.
        raise RuntimeError(
            "Keithley 6221 refused the current or the compliance (-222, out of "
            "range). Delta Mode was not started.")
    if failure is not None:
        say(f"WARN: K6221 SYST:ERR? failed before arming: {failure}")
        _clear_k6221(keithley)
    if stopped():
        return filter_results
    keithley.write("SOUR:DELT:ARM")
    armed = None
    for wait_s in (0.8, 0.5, 0.5, 0.5):
        time.sleep(wait_s)
        if stopped():
            return filter_results
        # No retry on an error: a late reply to this query would be taken for
        # the first Delta reading.
        try:
            armed = _k6221_query(keithley, "SOUR:DELT:ARM?", K6221_ARM_TIMEOUT_MS)
        except Exception as e:
            raise RuntimeError(f"Keithley 6221 did not confirm Delta Mode: {e}")
        if _parse_filter_bool(armed) is True:
            break
    errors, failure = _read_k6221_errors(keithley)
    for _code, raw in errors:
        say(f"WARN: K6221 SYST:ERR? after arming: {raw}")
    if failure is not None:
        say(f"WARN: K6221 SYST:ERR? failed after arming: {failure}")
    text = "; ".join(raw for _code, raw in errors)
    if any(code in K6221_FATAL_ARM_ERRORS for code, _raw in errors):
        recover_k6221_delta(keithley, log_fn=say)
        raise RuntimeError(f"Keithley 6221 refused Delta Mode: {text}")
    if _parse_filter_bool(armed) is not True:
        raise RuntimeError(
            f"Keithley 6221 failed to arm Delta Mode (SOUR:DELT:ARM? = {armed}"
            + (f"; {text})." if text else ")."))
    if stopped():
        return filter_results
    keithley.write("INIT:IMM")
    return filter_results


class K6221LimitWatch:
    """Warns when a Delta run cannot drive its current (open lead, bad contact).

    With an open current lead the 2182 can still show a few microvolts, which
    look like a small resistance. Bit 3 (value 8) of STAT:MEAS:COND? is the
    6221 compliance flag; the lab 6221 answers it while Delta runs (28 Dec
    2026: 136 with open leads). Only one question, now and then: no reading and
    no setting is changed, and nothing here ever raises.
    """
    CHECK_S = 30.0            # normal time between two questions
    CHANGE_S = 5.0            # sooner if the readings start or stop to overflow
    REPEAT_S = 600.0          # the warning comes again while the fault lasts

    def __init__(self, log_fn, current, compliance):
        self.log_fn, self.current, self.compliance = log_fn, current, compliance
        self.state = self._pending = ""       # "", "limit" or "overflow"
        self._asked = self._said = None
        self._overflow = False
        self._no_answer = 0

    def after_reading(self, inst, voltage):
        """Call it after each reading that came; voltage is nan for an overflow."""
        try:
            self._look(inst, voltage != voltage)
        except Exception:
            pass

    def _look(self, inst, overflow):
        now = time.monotonic()
        if self._no_answer >= 2 or not self.current:
            return
        wait = self.CHANGE_S if overflow != self._overflow else self.CHECK_S
        if self._asked is not None and now - self._asked < wait and not self._pending:
            return
        self._asked, self._overflow = now, overflow
        try:
            at_limit = bool(int(_k6221_query(inst, "STAT:MEAS:COND?")) & 8)
        except Exception as e:
            self._pending = ""
            self._no_answer += 1
            if self._no_answer == 2:
                self.log_fn("WARN: the K6221 does not answer STAT:MEAS:COND? "
                            f"({e}); no voltage-limit warnings in this run.")
            return
        self._no_answer = 0
        state = "limit" if at_limit else "overflow" if overflow else ""
        if state and state != self.state and state != self._pending:
            self._pending = state             # look again at the next reading first
            return
        self._pending = ""
        if state and (state != self.state or now - self._said >= self.REPEAT_S):
            self._said = now
            self.log_fn(self._text(state))
        elif self.state and not state:
            self.log_fn("K6221/K2182: the voltage limit / overflow is gone; readings are normal again.")
        self.state = state

    def _text(self, state):
        if state == "overflow":
            return ("WARNING: the 2182 reads an overflow; it is saved as nan. TO FIX: check the "
                    "two voltage leads (V+ and V-) and the cable to the 2182. If they are fine, "
                    "use a smaller current. The run goes on.")
        amps, volts = abs(self.current), self.compliance
        return (f"WARNING: the K6221 is at its voltage limit ({volts:g} V) and cannot drive "
                f"{amps:g} A. The resistance may be false (very small, or nan). TO FIX: 1) check "
                "both current leads (I+ and I-) and the sample contacts; 2) if they are fine, the "
                f"resistance in the current path is about {volts / amps:.3g} ohm or more: use a "
                "smaller current or a higher compliance. The run goes on.")
# END OF K6221 DELTA RECOVERY BLOCK


def read_keithley_delta_voltage(keithley):
    raw = keithley.query("SENSe:DATA:FRESh?").strip()
    refuse_status_number(raw)
    val = float(raw.split(",")[0])
    if not (math.isfinite(val) and abs(val) < 9.9e37):
        return float("nan")
    return val


class LS350Reader:
    """Read-only Lake Shore 350: *IDN? check on connect, then KRDG? only.

    Connect/IDN logic copied from LS350Control in the CCR Delta module;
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
    "T_LS350_K", "Note",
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

class DeltaVsTimeGUI:
    """Delta Mode R vs time at a fixed current (K6221 + 2182A)."""

    PROGRAM_VERSION = "1.0"
    LEFT_PANEL_WIDTH = 470
    CONSOLE_MAX_LINES = 2000
    # Window close waits this long for the worker: longer than one 25 s Delta
    # read plus the shutdown.
    CLOSE_WAIT_S = 60.0
    _k6221_problems = ()         # not empty: 6221 OFF not confirmed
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
        self.root.title(f"Delta Mode R vs Time (K6221/2182A) v{self.PROGRAM_VERSION}")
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
        self.filter_6221_avg_var = tk.BooleanVar(master=self.root, value=False)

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
        ttk.Label(header, text="Low-Resistance Delta Mode: R vs Time (K6221 + 2182A)",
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
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'Lakeshore 350'), measurement_active=_is_visa_measurement_active(self)), width=3)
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
        ttk.Checkbutton(inst, text="Read T from a Lake Shore 350 (read-only, KRDG?)",
                        variable=self.use_ls350_var).grid(
            row=1, column=0, columnspan=2, sticky='w', padx=6, pady=(6, 2))
        ttk.Label(inst, text="Lake Shore 350:").grid(row=2, column=0, sticky='w', padx=6, pady=3)
        self.ls350_cb = ttk.Combobox(inst, font=self.FONT_BASE)
        self.ls350_cb.grid(row=2, column=1, sticky='ew', padx=6, pady=3)
        ttk.Label(inst, text="LS350 input:").grid(row=3, column=0, sticky='w', padx=6, pady=3)
        self.input_cb = ttk.Combobox(inst, values=("A", "B", "C", "D"), width=4, state='readonly')
        self.input_cb.set("A")
        self.input_cb.grid(row=3, column=1, sticky='w', padx=6, pady=3)
        self.scan_button = ttk.Button(inst, text="Scan for Instruments", command=self.start_visa_scan)
        self.scan_button.grid(row=4, column=0, columnspan=2, sticky='ew', padx=6, pady=4)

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

        flt = ttk.LabelFrame(par, text="Filter Settings (Checked Pre-Arm)")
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
        self.filter_6221_avg_cb = ttk.Checkbutton(
            flt, text="6221 Avg Filter (SENS1:AVER)", variable=self.filter_6221_avg_var)
        self.filter_6221_avg_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_6221_avg_cb,
                 "6221 averaging filter SENS1:AVER:STAT (default OFF). Averages readings on the 6221.")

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
        validate_delta_params(current, compliance)

        k_visa = self.keithley_cb.get().strip()
        use_ls350 = bool(self.use_ls350_var.get())
        ls350_visa = self.ls350_cb.get().strip() if use_ls350 else ""
        if not k_visa:
            raise ValueError("Select the Keithley 6221 VISA address.")
        if use_ls350 and not ls350_visa:
            raise ValueError("Select the Lake Shore 350 VISA address, or untick the T read-out.")
        if ls350_visa and ls350_visa == k_visa:
            raise ValueError("Keithley and Lake Shore VISA addresses must be different.")

        out_dir = self.save_dir or os.path.join(os.getcwd(), "data")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_sample = "".join(c if c.isalnum() or c in "-_" else "_" for c in sample)
        filepath = os.path.join(out_dir, f"{safe_sample}_{stamp}_Delta_vs_Time.csv")
        return {
            'sample': sample, 'current': current, 'compliance': compliance,
            'delay': delay, 'duration_s': None if duration_min is None else duration_min * 60.0,
            'window': window, 'k_visa': k_visa, 'ls350_visa': ls350_visa,
            'input': self.input_cb.get() or "A", 'filepath': filepath, 'out_dir': out_dir,
            'check_filters': True,
            'enable_2182_analog_filter': bool(self.filter_2182_analog_var.get()) if hasattr(self, 'filter_2182_analog_var') else False,
            'enable_2182_digital_filter': bool(self.filter_2182_digital_var.get()) if hasattr(self, 'filter_2182_digital_var') else True,
            'enable_6221_avg_filter': bool(self.filter_6221_avg_var.get()) if hasattr(self, 'filter_6221_avg_var') else False,
        }

    def start_measurement(self):
        if self.is_running or not self.worker_done.is_set():
            return
        try:
            cfg = self._read_config()
            os.makedirs(cfg['out_dir'], exist_ok=True)
        except Exception as e:
            # Before the run: no dialog anyway, log + banner only.
            self.log(f"ERROR starting Delta vs Time: {e}")
            msg = f"NOT STARTED: {str(e)[:80]}"
            if self._k6221_problems:
                msg = f"NOT STARTED: {str(e)[:50]} | {K6221_ON_TITLE}"
            self._set_status(msg, self.CLR_ACCENT_RED)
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
        self._set_status("DELTA vs TIME - ACQUIRING", self.CLR_RUN_BANNER)
        self.start_button.config(state='disabled')
        self.stop_button.config(state='normal', text="Stop")
        for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
            _cb = getattr(self, _cb_name, None)
            if _cb is not None:
                _cb.config(state='disabled')

        self.worker_thread = threading.Thread(
            target=self._run_worker, args=(cfg, self.data_queue, self.stop_event), daemon=True)
        self.worker_thread.start()
        self._pump_id = self.root.after(100, self._process_data_queue)
        self._plot_id = self.root.after(250, self._refresh_plot)

    def stop_measurement(self):
        if self.is_running and not self.stop_event.is_set():
            self.log("Stopping Delta vs Time...")
            self.stop_event.set()
            if hasattr(self, "stop_button"):
                self.stop_button.config(state='disabled', text="STOPPING...")
            if hasattr(self, "lbl_status"):
                self._set_status("STOPPING...", self.CLR_FRAME_BG)

    def _open_rm(self):
        if pyvisa is None:
            raise ConnectionError("PyVISA is not available.")
        return pyvisa.ResourceManager()

    def _run_worker(self, cfg, q, stop_event):
        """Measurement thread. Talks to the GUI only through q."""
        rm = None
        keithley = None
        ls350 = None
        run_error = ""
        k_stuck = False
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

            if stop_event.is_set():
                return
            keithley, k_idn = connect_verified_k6221(
                rm, cfg['k_visa'],
                work_timeout_ms=max(25000, int(cfg['delay'] * 3000)),
                log_fn=lambda m: q.put(("log", m)))
            q.put(("log", f"K6221 connected: {k_idn}"))
            if stop_event.is_set():
                return
            filter_results = setup_keithley_delta(
                keithley, cfg['current'], cfg['compliance'],
                log_fn=lambda m: q.put(("log", m)),
                check_filters=bool(cfg.get('check_filters', False)),
                enable_2182_analog_filter=bool(cfg.get('enable_2182_analog_filter', False)),
                enable_2182_digital_filter=bool(cfg.get('enable_2182_digital_filter', True)),
                enable_6221_avg_filter=bool(cfg.get('enable_6221_avg_filter', False)),
                stop_event=stop_event,
            )
            if stop_event.is_set():
                return
            q.put(("log", "K6221/2182A Delta Mode armed."))

            fh = open(cfg['filepath'], 'w', newline='', encoding='utf-8')
            writer = csv.writer(fh)
            dur = "until Stop" if cfg['duration_s'] is None else f"{cfg['duration_s'] / 60.0:g} min"
            writer.writerow([ascii_label(
                f"# Sample: {cfg['sample']} | Delta vs time | I={cfg['current']:.4e} A | "
                f"Vcomp={cfg['compliance']} V | Delay={cfg['delay']:g} s | Duration={dur}")])
            filter_hdr = format_filter_header(
                enable_2182_analog_filter=bool(cfg.get('enable_2182_analog_filter', False)),
                enable_2182_digital_filter=bool(cfg.get('enable_2182_digital_filter', True)),
                enable_6221_avg_filter=bool(cfg.get('enable_6221_avg_filter', False)),
                results=filter_results,
            )
            writer.writerow([ascii_label(
                f"# K6221: {k_idn} | LS350: {idn350}"
                + (f" (In {cfg['input']}, read-only)" if ls350 is not None else "")
                + f" | {filter_hdr}")])
            writer.writerow(DATA_COLUMNS)
            fh.flush()
            os.fsync(fh.fileno())
            q.put(("log", f"CSV opened: {cfg['filepath']}"))

            t_start = time.time()
            k_misses = 0
            k_next_try = 0.0
            limit_watch = K6221LimitWatch(
                lambda text: q.put(("log", text)), cfg['current'], cfg['compliance'])
            t_misses = 0
            while not stop_event.is_set():
                note = ""
                if time.monotonic() < k_next_try:
                    voltage, res, note = math.nan, math.nan, "K6221 miss"
                else:
                    try:
                        if k_misses and float(keithley.query("SOUR:DELT:ARM?")) == 0:
                            raise ConnectionError(
                                "the K6221 source is OFF (power cut?); stop and start the run")
                        voltage = read_keithley_delta_voltage(keithley)
                        res = voltage / cfg['current']
                        if k_misses >= self.MAX_K_MISSES:
                            q.put(("log", f"K6221 answers again after {k_misses} missed readings."))
                            q.put(("alert", ""))
                        k_misses = 0
                        limit_watch.after_reading(keithley, voltage)
                    except Exception as ke:
                        k_misses += 1
                        voltage, res = math.nan, math.nan
                        note = "K6221 miss"
                        if k_misses <= self.MAX_K_MISSES or k_misses % 10 == 0:
                            q.put(("log", f"WARN K6221 miss {k_misses}: {ke}"))
                        if k_misses == self.MAX_K_MISSES:
                            q.put(("log", "K6221 NOT ANSWERING: the run goes on and tries again until Stop; "
                                          "the values are NaN meanwhile. If it lost its power, stop and "
                                          "start the run: it is not set up again by itself."))
                            q.put(("alert", "K6221 NOT ANSWERING - TRYING AGAIN"))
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
                        # Read-only extra: a miss gives NaN, never ends the run.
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
                    ascii_label(note),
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
            run_error = str(exc)
            k_stuck = isinstance(exc, K6221StillOnError)
            q.put(("error", run_error))
        finally:
            set_keep_awake(False)
            # No-op unless the 6221 was verified.
            k_status, k_probs = shutdown_k6221_delta(
                keithley, rm=rm, visa_addr=cfg['k_visa'])
            if k_stuck:
                k_status, k_probs = "not_confirmed", [run_error]
            if ls350 is not None:
                ls350.close()
            # Read by the GUI thread once worker_done is set. "never_connected"
            # says nothing new, so an earlier unconfirmed state is kept.
            if k_status == "not_confirmed":
                self._k6221_problems = k_probs
            elif k_status == "verified_off":
                self._k6221_problems = []
            for line in k6221_shutdown_report(
                    k_status, k_probs, unresolved=self._k6221_problems):
                q.put(("log", line))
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
            if self._k6221_problems:       # outranks any other end-of-run text
                self._beep()
                self._terminal_status = (K6221_ON_BANNER, self.CLR_ACCENT_RED)
                self._set_status(*self._terminal_status)
            elif self._terminal_status is None:
                self._set_status("STOPPED", self.CLR_FRAME_BG)
            self.start_button.config(state='normal')
            self.stop_button.config(state='disabled', text="Stop")
            for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
                _cb = getattr(self, _cb_name, None)
                if _cb is not None:
                    _cb.config(state='normal')
            if self._closing_pending:
                self._finish_close()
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
            self.ls350_cb['values'] = result
            for res in result:   # address hints only; *IDN? decides at Start
                if _is_gpib_address(res, "::13::"):
                    self.keithley_cb.set(res)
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
            self._close_deadline = time.monotonic() + self.CLOSE_WAIT_S
            self.stop_measurement()
            self.root.after(100, self._poll_close_ready)
        else:
            self._finish_close()

    def _poll_close_ready(self):
        if self.worker_done.is_set():
            self._finish_close()
            return
        if time.monotonic() >= self._close_deadline:
            self.log(f"CRITICAL: {K6221_ON_TITLE}. "
                     "The instrument thread has not finished its shutdown.")
            self._beep()
            leave = messagebox.askyesno(
                K6221_ON_TITLE,
                f"The instrument thread did not finish within {self.CLOSE_WAIT_S:g} s, "
                "so K6221 OFF is NOT confirmed.\n\n"
                "On the K6221 press LOCAL, then EXIT (or OUTPUT OFF).\n\n"
                "Yes: close the window anyway.\nNo: keep waiting for the shutdown.",
                icon='warning', default='no')
            if leave or self.worker_done.is_set():
                self._finish_close(warned=leave)
                return
            self._close_deadline = time.monotonic() + self.CLOSE_WAIT_S
        self.root.after(100, self._poll_close_ready)

    def _finish_close(self, warned=False):
        """Close the window; say so first if the K6221 may still be on."""
        if getattr(self, '_close_done', False):
            return
        self._close_done = True
        if self._k6221_problems and not warned:
            messagebox.showwarning(
                K6221_ON_TITLE, K6221_ON_HELP + "\n\n" + "\n".join(self._k6221_problems))
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main():
    root = tk.Tk()
    DeltaVsTimeGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
