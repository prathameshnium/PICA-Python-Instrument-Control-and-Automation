"""
Module: Delta_RT_K6221_K2182_L340_T_Control_GUI.py
Purpose: Delta-mode R vs T (Keithley 6221/2182) with the temperature ramp
         driven by a Lake Shore Model 340 (heater range 5).
         Port of Delta_RT_K6221_K2182_L350_T_Control_GUI.py to the Model 340
         command set.

What is different from the Model 350 version, and why
-----------------------------------------------------
  * No *RST at connect.  On a 340 "*RST sets controller parameters to
    power-up settings" (340 manual, printed 9-24): it disables the control
    loop and resets setpoint and ramp.  Only *CLS is sent.
  * Control Loop 1 is enabled explicitly with "CSET 1,<input>,1,1" and
    verified with "CSET? 1" (printed 9-31).  A 340 loop is DISABLED from
    the factory and the heater stays off until CSET turns it on.  The 350
    needed nothing here.  The loop is put in Manual PID mode with
    "CMODE 1,1" and verified (printed 9-29).
  * "CLIMIT? 1" is read at start (printed 9-28): setpoint limit, slope
    limits, max current code and max heater range.  A start or end
    temperature above the setpoint limit is refused, and so is the module's
    fixed heater range 5 when the CLIMIT max range is lower.  The 350's
    TLIMIT and HTRSET do not exist on a 340 (heater resistance / max current
    are CLIMIT and CDISP fields there) and are not sent.
  * RANGE takes no output number: "RANGE 5" / "RANGE 0", read back with
    "RANGE?" and verified after every write (printed 9-40 / 9-41).  The 350
    form "RANGE 1,5" is a syntax error on a 340.
  * HTR? takes no argument and reports Loop 1 in percent (printed 9-33).
  * The ramp is pinned: "RAMP 1,0,0"; "SETP 1,<T now>"; "RAMP 1,1,<rate>";
    "SETP 1,<target>".  A 340 ramps from the CURRENT SETPOINT, not from the
    temperature.  Ramp rate is validated to 0.1-100 K/min (spec 1.7.2).
  * HTRST? (heater error, 0 = ok, 5 = open load, 6 = load < 10 ohm) is read
    with every sample and logged once whenever it changes: beep + status
    line, no dialog.
  * RDGST? <input> is read with every sample (printed 9-41).  A non-zero
    status (invalid, old, under/over range, units zero/overrange) is logged
    with the reading and such a sample never drives the stabilisation test
    or the end-of-ramp test.
  * The control input is selectable (A or B on a base Model 340; C and D
    only with the 3462 option card).  The 350 version fixed it to A.
  * Stop, cutoff, completion and runtime errors no longer open a modal
    dialog: a ramp can run unattended, so they log, beep and update the
    status line.  Only a refused Start opens a dialog.
  * The scanner pre-selects the lab's 340 at IEEE address 19 ("::19::")
    instead of the old 350 hint; the *IDN? reply must contain MODEL340.

Commands used (all verified against the Model 340 User's Manual, Chapter 9):
  *IDN?, *CLS, CSET 1,<in>,1,1 / CSET? 1, CMODE 1,1 / CMODE? 1, CLIMIT? 1,
  RAMP 1,<on>,<rate> (0.1-100 K/min), SETP 1,<K>, RANGE <0-5> / RANGE?,
  HTR?, HTRST?, KRDG? <in>, RDGST? <in>
"""

import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, messagebox, scrolledtext, Canvas, filedialog
import math
import os
import sys
import time
import traceback
from datetime import datetime
import csv
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.gridspec as gridspec
import threading
import queue
import matplotlib as mpl
import runpy
from multiprocessing import Process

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
        import sys
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")


def launch_plotter_utility():
    """Finds and launches the plotter utility script in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        # Go up 2 levels: delta_mode -> keithley -> pica
        plotter_path = os.path.join(
            script_dir,
            "..", "..", "utils", "PlotterUtil_GUI.py")
        if not os.path.exists(plotter_path):
            messagebox.showerror(
                "File Not Found",
                f"Plotter utility not found at expected path:\n{plotter_path}")
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        # Go up 2 levels: delta_mode -> keithley -> pica
        scanner_path = os.path.join(
            script_dir,
            "..", "..", "utils", "GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found",
                f"GPIB Scanner not found at expected path:\n{scanner_path}")
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror("Launch Error", f"Failed to launch GPIB Scanner: {e}")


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


def resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)


# -------------------------------------------------------------------------------
# --- BACKEND INSTRUMENT CONTROL ---
# -------------------------------------------------------------------------------

# RDGST? bit weights, Model 340 manual printed 9-41.
RDGST_BITS = (
    (1, "invalid reading"),
    (2, "old reading"),
    (16, "temp underrange"),
    (32, "temp overrange"),
    (64, "units zero"),
    (128, "units overrange"),
)


def describe_reading_status(status):
    """Turn an RDGST? integer into readable text ('' when the reading is good)."""
    try:
        status = int(status)
    except (TypeError, ValueError):
        return f"unparseable status '{status}'"
    if status == 0:
        return ""
    names = [name for bit, name in RDGST_BITS if status & bit]
    if not names:
        names = [f"unknown bit(s) {status}"]
    return ", ".join(names)


# The lab's Model 340 was moved to IEEE address 19 on 3 Sep 2026 so that it
# no longer collides with the 350, the Cryocon 34 and the Keithley 6221, which
# all default to 12. A hint only: the IDN check decides.
LAKESHORE340_ADDRESS_HINT = "::19::"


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


# K6221 GUI STATE BLOCK (byte-identical in the 5 non-CCR R-T Delta GUIs; checked
# by tests/test_delta_k6221_recovery.py)


class K6221BackendMixin:
    """6221 session handling of the backend. k6221_status stays
    "not_confirmed" until a later run connects and clears the 6221."""

    k6221_status = "never_connected"
    k6221_problems = ()
    _k6221_addr = None

    def connect_k6221(self, visa_addr, log_fn=None):
        try:
            self.keithley, idn = connect_verified_k6221(self.rm, visa_addr, log_fn=log_fn)
        except K6221StillOnError as e:
            self.k6221_status, self.k6221_problems = "not_confirmed", [str(e)]
            raise
        self._k6221_addr = visa_addr
        self.k6221_status, self.k6221_problems = "connected", ()
        print(f"    Connected to: {idn}")
        return idn

    def shutdown_k6221(self):
        keithley, self.keithley = self.keithley, None
        if keithley is None:
            return
        print("  Ending Delta Mode on the Keithley 6221...")
        self.k6221_status, self.k6221_problems = shutdown_k6221_delta(
            keithley, rm=getattr(self, 'rm', None), visa_addr=self._k6221_addr)
        for line in k6221_shutdown_report(self.k6221_status, self.k6221_problems):
            print(f"  {line}")


class K6221GuiMixin:
    """Red strip over the header while the 6221 is not confirmed off."""

    _k6221_label = None

    def k6221_unconfirmed(self):
        return getattr(self.backend, 'k6221_status', None) == "not_confirmed"

    def show_k6221_state(self):
        """Show or remove the strip. True if the 6221 may still be on."""
        if not self.k6221_unconfirmed():
            if self._k6221_label is not None:
                try:
                    self._k6221_label.place_forget()
                except tk.TclError:
                    pass
            return False
        self.log(f"CRITICAL: {K6221_ON_HELP} "
                 f"Details: {'; '.join(self.backend.k6221_problems)}")
        try:
            if self._k6221_label is None:
                self._k6221_label = tk.Label(
                    self.root, text=K6221_ON_BANNER, bg='#B22222', fg='white',
                    font=('Segoe UI', 14, 'bold'), pady=8)
            self._k6221_label.place(relx=0, rely=0, relwidth=1)
            self._k6221_label.lift()
            self.root.bell()
        except Exception:
            pass               # window already gone; the log line is written
        return True

    def warn_k6221_on_close(self):
        """The user is closing the window: a dialog, because the strip goes too."""
        if self.k6221_unconfirmed():
            messagebox.showwarning(K6221_ON_TITLE, K6221_ON_HELP)
# END OF K6221 GUI STATE BLOCK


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


# === LINK RETRY BLOCK (LINK-RETRY-1, 23 Dec 2026) ============================
# Same text in every program that has it (tests/test_link_retry.py compares the
# copies): edit all of them together.
# A lost link never ends a run. A temperature controller goes on by itself and
# no command reaches it, so giving up would leave a heater on with nobody
# watching. Seconds between tries; the last one repeats until Stop.
LINK_RETRY_S = (1, 2, 5, 10, 30, 60)
LINK_PROBE_TIMEOUT_MS = 2000      # keeps Stop quick while the link is down
_LINK_ERRORS = ("VisaIOError", "InvalidSession", "LinkDown", "K2182ReadError",
                "NoResponseError")
_NUMBER_QUERIES = ("KRDG?", "SRDG?", "RDGST?", "HTR?", "HTRST?", "RANGE?", "SETP?")


class LinkDown(Exception):
    """An instrument did not answer, or not with what was asked for."""


class LinkGap(Exception):
    """The link was lost inside a command sequence that must stay whole."""


def is_link_error(exc):
    """True for a lost or garbled reply. Anything else is a real fault."""
    return exc is not None and (
        isinstance(exc, (OSError, UnicodeError))
        or type(exc).__name__ in _LINK_ERRORS
        or is_link_error(exc.__cause__))


class RetryLink:
    """The controller's VISA session, for the length of a run.

    query() and write() pass straight through. After start(), one that fails
    waits until *IDN? is answered again and is then sent once more (wait=True,
    worker threads), or raises LinkDown so that the caller can come back with
    try_later() (wait=False, the window's own thread). stopped() ends any
    wait. finish() goes back to one plain try: a heater-off at the end of a
    run must fail at once and be reported, not wait.

    gaps counts the outages: a point that spans one is not a point.
    """

    def __init__(self, session, model, log=print):
        self.session, self.model, self.log = session, model, log
        self.address = str(getattr(session, "_resource_name", "") or "")
        self.wait, self.stopped, self.on_back = False, None, None
        self.gaps = self.tries = 0
        self.strict = False           # inside whole(): do not send it again
        self.normal_timeout = getattr(session, "timeout", None)

    def __getattr__(self, name):      # clear(), timeout, read(), ...
        if name in ("session", "stopped"):
            raise AttributeError(name)
        return getattr(self.session, name)

    @property
    def timeout(self):
        return self.session.timeout

    @timeout.setter
    def timeout(self, value):
        self.session.timeout = value

    def start(self, stopped, wait, log=None, on_back=None, address=""):
        self.address = str(address or self.address)
        self.normal_timeout = getattr(self.session, "timeout", None)
        self.wait, self.on_back, self.tries = wait, on_back, 0
        self.log = log or self.log
        self.stopped = stopped

    def finish(self):
        self.stopped = None

    def write(self, command):
        return self._do(self.session_write, command)

    def query(self, command):
        return self._do(self.session_query, command)

    def session_write(self, command):
        return self.session.write(command)

    def session_query(self, command):
        reply = self.session.query(command)
        if self.stopped is not None and command.split(" ")[0] in _NUMBER_QUERIES:
            try:
                float(reply)
            except (TypeError, ValueError):
                raise LinkDown(f"{command} was answered with {reply!r}") from None
        return reply

    def _do(self, send, command):
        while True:
            try:
                return send(command)
            except Exception as exc:
                if self.stopped is None or not is_link_error(exc):
                    raise
                if not self.wait:
                    raise LinkDown(f"{self.model} did not answer {command}: {exc}") from exc
                error = exc
            if not self.wait_back(error):
                raise LinkDown(f"stopped while the {self.model} did not answer") from error
            if self.strict:
                raise LinkGap(command)

    def _pause(self, error):
        """Seconds until the next try; logs the first tries, then every 10th."""
        if self.tries == 0:
            self.gaps += 1
            self.log(f"WARNING: {self.model} not answering ({error}). No data until it is back. "
                     "If its heater is on, it stays on. Trying again until Stop.")
        elif self.tries <= 6 or self.tries % 10 == 0:
            self.log(f"{self.model}: try {self.tries} failed ({error}).")
        pause = LINK_RETRY_S[min(self.tries, len(LINK_RETRY_S) - 1)]
        self.tries += 1
        return pause

    def _answers(self):
        """'' when the right instrument answers *IDN?, else what went wrong."""
        try:
            try:
                idn = self._identify(self.session)
            except Exception:
                if not self.address:
                    raise
                new = pyvisa.ResourceManager().open_resource(self.address)
                for name in ("read_termination", "write_termination"):
                    try:
                        setattr(new, name, getattr(self.session, name))
                    except Exception:
                        pass
                try:
                    idn = self._identify(new)
                except Exception:
                    new.close()
                    raise
                old, self.session = self.session, new
                try:
                    old.close()
                except Exception:
                    pass
        except Exception as exc:
            return str(exc) or type(exc).__name__
        if self.normal_timeout is not None:
            self.session.timeout = self.normal_timeout
        self.log(f"{self.model} answers again after {self.tries} tries ({idn}). The run goes on; "
                 "nothing was switched on again.")
        self.tries = 0
        if self.on_back is not None:
            self.on_back()
        return ""

    def _identify(self, session):
        session.timeout = LINK_PROBE_TIMEOUT_MS
        idn = str(session.query("*IDN?")).strip()
        if self.model.split()[-1] not in idn:
            raise LinkDown(f"*IDN? was answered with {idn!r}")
        return idn

    def wait_back(self, error):
        while True:
            end = time.monotonic() + self._pause(error)
            while time.monotonic() < end:
                if self.stopped is None or self.stopped():
                    return False
                time.sleep(0.1)
            error = self._answers()
            if not error:
                return True

    def try_later(self, error, after, resume, keep_id=None):
        """Window thread: call resume() once the link is back. Nothing blocks
        in between, and nothing is called after Stop."""
        def tick():
            if self.stopped is None or self.stopped():
                return
            problem = self._answers()
            if problem:
                self.try_later(problem, after, resume, keep_id)
            else:
                resume()
        after_id = after(int(self._pause(error) * 1000), tick)
        if keep_id is not None:
            keep_id(after_id)


class MeterRetry:
    """A silent meter gives NaN and is asked less and less often, so that the
    temperature is still logged and the cutoffs still act.

    check() is run once after a gap (of the meter or of the controller) and
    raises if the source is off: a power cut leaves it off, and a reading of
    it would look like a real one. Nothing is switched on again.
    """

    def __init__(self, name, log=print, check=None, idle_s=0.0,
                 after_power_cut="stop and start the run: it is not set up again by itself"):
        self.name, self.log, self.check = name, log, check
        self.idle_s, self.after_power_cut = idle_s, after_power_cut
        self.misses, self.next_try, self.suspect = 0, 0.0, False

    def recheck(self):
        self.suspect = True

    def read(self, ask, lost=float("nan")):
        if time.monotonic() < self.next_try:
            time.sleep(self.idle_s)       # worker threads: no flood of NaN rows
            return lost
        try:
            if (self.misses or self.suspect) and self.check is not None:
                self.check()
            value = ask()
        except Exception as exc:
            if not (is_link_error(exc) or isinstance(exc, ValueError)):
                raise
            self.misses += 1
            if self.misses <= 3 or self.misses % 10 == 0:
                self.log(f"WARNING: {self.name} read miss {self.misses}: {exc}")
            if self.misses == 3:
                self.log(f"{self.name} not answering: temperature is still logged, the measured "
                         f"value as NaN, until it is back or Stop. If it lost its power: {self.after_power_cut}.")
            if self.misses >= 3:
                self.next_try = time.monotonic() + LINK_RETRY_S[
                    min(self.misses - 3, len(LINK_RETRY_S) - 1)]
            return lost
        if self.misses:
            self.log(f"{self.name} answers again after {self.misses} missed reading(s).")
        self.misses, self.next_try, self.suspect = 0, 0.0, False
        return value


def arm_link(session, model, stopped, wait, log, on_back=None, address=""):
    """The session as a RetryLink that waits from now on (None stays None)."""
    if session is None:
        return None
    link = session if isinstance(session, RetryLink) else RetryLink(session, model, log)
    link.start(stopped, wait, log, on_back, address)
    return link


def gaps_of(link):
    return link.gaps if isinstance(link, RetryLink) else 0


def whole(link, send, t_now, read_t):
    """Send a ramp start, send(t_now), as one piece. If the link is lost inside
    it, read T again and start from the beginning: with an old T, or with a
    setpoint that ramped on without a heater, the sample would be heated at
    full power instead of at the ramp rate. Returns the T it started from."""
    if not isinstance(link, RetryLink):
        send(t_now)
        return t_now
    while True:
        gaps, link.strict = link.gaps, True
        try:
            send(t_now)
        except LinkGap:
            pass
        finally:
            link.strict = False
        if link.gaps == gaps:
            return t_now
        t_now = read_t()
        while not (math.isfinite(t_now) and t_now > 0):
            if link.stopped is None or link.stopped():
                raise LinkDown("stopped before the ramp was started")
            time.sleep(2)
            t_now = read_t()


def end_link(link):
    """First step of every shutdown: back to one plain try per command."""
    if isinstance(link, RetryLink):
        link.finish()


def source_is_on(ask, name, command="OUTP?"):
    """Raise LinkDown when the source reports that it is off (reply 0)."""
    if float(ask(command)) == 0:
        raise LinkDown(f"the {name} output is OFF (power cut?); stop and start the run")
# === end of LINK RETRY BLOCK =================================================


class Active_Delta_Backend(K6221BackendMixin):

    MODEL_TOKENS = ("MODEL340", "MODEL 340")
    # HTRST? codes, 340 manual 11.9.
    HEATER_ERRORS = {
        0: "No error",
        1: "Power supply over voltage",
        2: "Power supply under voltage",
        3: "Output DAC error",
        4: "Current limit DAC error",
        5: "OPEN HEATER LOAD",
        6: "Heater load < 10 ohm",
    }
    # CLIMIT <max current> codes, printed 9-28.
    MAX_CURRENT_CODES = {1: "0.25 A", 2: "0.5 A", 3: "1.0 A", 4: "2.0 A",
                         5: "User (CLIMI)"}
    # Heater range names kept from the 350 version, mapped to RANGE <n>.
    RANGE_MAP = {'off': 0, 'low': 2, 'medium': 4, 'high': 5}

    heater_problem = ""          # not empty: heater OFF failed at the last close

    meter = None      # MeterRetry during a run (LINK-RETRY-1)

    def __init__(self):
        self.keithley = None
        self.lakeshore = None
        self.lakeshore_idn = ""
        self.control_input = 'A'
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(
                    f"Could not initialize VISA resource manager. Error: {e}")
                self.rm = None
        else:
            self.rm = None

    # --- Lake Shore 340 low-level helpers ---

    def _ls_write(self, cmd):
        if not self.lakeshore:
            raise ConnectionError("Lakeshore 340 is not connected.")
        self.lakeshore.write(cmd)

    def _ls_query(self, cmd):
        if not self.lakeshore:
            raise ConnectionError("Lakeshore 340 is not connected.")
        return self.lakeshore.query(cmd).strip()

    def is_model_340(self):
        idn = self.lakeshore_idn.upper().replace(' ', '')
        return any(tok.replace(' ', '') in idn for tok in self.MODEL_TOKENS)

    def initialize_instruments(self, keithley_visa, lakeshore_visa,
                               control_input='A', log_fn=None):
        """ Connects to both instruments and enables Loop 1 on the 340.

        Returns the CLIMIT? dict (sp_limit, pos_slope, neg_slope,
        max_current, max_range) so the caller can refuse an out-of-limit
        target before anything heats.
        """
        print("\n--- [Backend] Initializing Instruments ---")
        if not self.rm:
            raise ConnectionError("VISA Resource Manager is not available.")
        # Connect to Keithley
        print(f"  Connecting to Keithley 6221 at {keithley_visa}...")
        self.connect_k6221(keithley_visa, log_fn)
        # Connect to Lakeshore 340 (verify *IDN? before binding self.lakeshore
        # so a swapped address never receives RAMP/RANGE writes on cleanup).
        print(f"  Connecting to Lakeshore 340 at {lakeshore_visa}...")
        dev = self.rm.open_resource(lakeshore_visa)
        try:
            dev.timeout = 10000
            # The 340 answers with <CR><LF> and EOI by default (IEEE command,
            # printed 9-33); '\n' as read terminator works on the lab's 340.
            dev.read_termination = '\n'
            dev.write_termination = '\n'
            self.lakeshore_idn = dev.query('*IDN?').strip()
            print(f"    Connected to: {self.lakeshore_idn}")
            if not self.is_model_340():
                raise RuntimeError(
                    f"'{lakeshore_visa}' answered '{self.lakeshore_idn}', which is "
                    "not a Lake Shore Model 340. Refusing to send 340-only "
                    "commands (CSET, RANGE n) to it. Pick the right address.")
        except Exception:
            try:
                dev.close()
            except Exception:
                pass
            raise
        self.lakeshore = dev
        # No *RST: on a 340 it resets loop, setpoint and ramp (printed 9-24).
        self._ls_write('*CLS')
        time.sleep(0.2)
        limits = self.prepare_loop(control_input)
        print("--- [Backend] Instrument Initialization Complete ---")
        return limits

    def prepare_loop(self, control_input):
        """CSET 1,<input>,1,1 (verified); CMODE 1,1 (verified); ramp off;
        returns CLIMIT? 1 as a dict."""
        control_input = str(control_input).strip().upper()
        self.control_input = control_input
        self._ls_write(f'CSET 1,{control_input},1,1')
        self._ls_write('CMODE 1,1')
        time.sleep(0.2)
        cset = self.get_control_loop()
        if cset['input'].upper() != control_input or not cset['enabled']:
            raise RuntimeError(
                f"CSET 1,{control_input},1,1 did not stick: CSET? 1 reads "
                f"{cset}. Check the front panel (Remote/Local) and retry.")
        cmode = int(float(self._ls_query('CMODE? 1')))
        if cmode != 1:
            raise RuntimeError(f"CMODE 1,1 did not stick: CMODE? 1 = {cmode}.")
        # Ramp off so the stabilisation setpoint takes effect at once; a
        # leftover ramp would make the 340 crawl from its old setpoint.
        self._ls_write('RAMP 1,0,0')
        return self.get_control_limits()

    def get_control_loop(self):
        parts = [p.strip() for p in self._ls_query('CSET? 1').split(',')]
        if len(parts) < 4:
            raise ValueError(f"unexpected CSET? reply '{','.join(parts)}'")
        return {'input': parts[0], 'units': int(float(parts[1])),
                'enabled': int(float(parts[2])), 'powerup': int(float(parts[3]))}

    def get_control_limits(self):
        parts = [p.strip() for p in self._ls_query('CLIMIT? 1').split(',')]
        if len(parts) < 5:
            raise ValueError(f"unexpected CLIMIT? reply '{','.join(parts)}'")
        return {'sp_limit': float(parts[0]), 'pos_slope': float(parts[1]),
                'neg_slope': float(parts[2]), 'max_current': int(float(parts[3])),
                'max_range': int(float(parts[4]))}

    def setup_keithley_delta(
        self,
        current,
        compliance,
        check_filters=False,
        enable_2182_analog_filter=False,
        enable_2182_digital_filter=True,
        enable_6221_avg_filter=False,
        log_fn=None,
    ):
        """ Configures the Keithley for a Delta Mode measurement. """
        if not self.keithley:
            return None
        print("  Configuring Keithley for Delta Mode...")
        filter_results = setup_keithley_delta(
            self.keithley, current, compliance,
            log_fn=log_fn,
            check_filters=check_filters,
            enable_2182_analog_filter=enable_2182_analog_filter,
            enable_2182_digital_filter=enable_2182_digital_filter,
            enable_6221_avg_filter=enable_6221_avg_filter,
        )
        # Delta readings come several times a second. 10 s (25 s before) leaves room
        # for the slowest rate of the 2182, and the cutoff and Stop wait no longer.
        self.keithley.timeout = 10000
        self.last_filter_results = filter_results
        print("  Keithley Armed for Delta Measurement.")
        return filter_results

    # --- NEW HELPER METHODS to support advanced GUI logic ---
    def set_heater_range(self, heater_range):
        """RANGE <0-5>: Loop 1 only, no output number on a 340. Verified.

        Accepts the 350-era names (off/low/medium/high -> 0/2/4/5) or a
        numeric code 0-5.
        """
        if isinstance(heater_range, str) and not heater_range.strip().isdigit():
            range_code = self.RANGE_MAP.get(heater_range.strip().lower())
            if range_code is None:
                raise ValueError("Invalid heater range.")
        else:
            range_code = int(heater_range)
        if not (0 <= range_code <= 5):
            raise ValueError(f"Heater range must be 0-5, got {range_code}")
        self._ls_write(f'RANGE {range_code}')
        time.sleep(0.1)
        back = self.get_heater_range()
        if back != range_code:
            raise RuntimeError(
                f"RANGE {range_code} did not stick: RANGE? = {back}. The CLIMIT "
                "max range may be lower, or the loop is disabled.")

    def get_heater_range(self):
        """RANGE? -> 0 (off) .. 5.  No output argument on a 340."""
        return int(float(self._ls_query('RANGE?')))

    def set_setpoint(self, temperature_k):
        self._ls_write(f'SETP 1,{temperature_k}')

    def setup_ramp(self, rate_k_per_min, ramp_on=True):
        if ramp_on and not (0.1 <= rate_k_per_min <= 100):
            raise ValueError(
                f"Ramp rate must be 0.1-100 K/min on a Model 340, "
                f"got {rate_k_per_min}")
        self._ls_write(
            f'RAMP 1,{1 if ramp_on else 0},{rate_k_per_min if ramp_on else 0}')
        time.sleep(0.5)

    def start_ramp(self, target_k, rate_k_per_min, current_temperature,
                   heater_range='high'):
        """Ramp off, setpoint = now, ramp on + target, then heater range ON.

        The 340 ramps from the current setpoint; pinning it to the present
        temperature BEFORE enabling RANGE 5 avoids driving full power toward
        any stale setpoint. Only the magnitude of the rate is sent (0.1-100 K/min).
        """
        rate = abs(float(rate_k_per_min))
        if not (math.isfinite(rate) and 0.1 <= rate <= 100):
            raise ValueError(
                f"Ramp rate must be 0.1-100 K/min on a Model 340, "
                f"got {rate_k_per_min}")
        t_now = float(current_temperature)
        t_end = float(target_k)
        if not (math.isfinite(t_now) and 0 < t_now < 1500):
            raise RuntimeError(
                f"Cannot start ramp from a reading of {t_now} K.")
        if not math.isfinite(t_end):
            raise ValueError(f"Target temperature must be finite, got {target_k}")
        self._ls_write('RAMP 1,0,0')
        self._ls_write(f'SETP 1,{t_now:.3f}')
        time.sleep(0.2)
        self._ls_write(f'RAMP 1,1,{rate:g}')
        self._ls_write(f'SETP 1,{t_end}')
        self.set_heater_range(heater_range)

    def stop_ramp(self):
        """RAMP off and heater off (RANGE 0). Loop stays enabled."""
        try:
            self._ls_write('RAMP 1,0,0')
        finally:
            self._ls_write('RANGE 0')      # also when the RAMP write failed

    def get_heater_output(self):
        """HTR? -> Loop 1 heater output in percent.  No argument on a 340."""
        return float(self._ls_query('HTR?'))

    def get_heater_status(self):
        """HTRST? -> (code, text); 0 = no error."""
        code = int(float(self._ls_query('HTRST?')))
        return code, self.HEATER_ERRORS.get(code, f"unknown code {code}")

    def get_temperature(self):
        if not self.lakeshore:
            return 0.0
        return float(self._ls_query(f'KRDG? {self.control_input}'))

    def get_reading_status(self):
        """RDGST? <input> -> bit-weighted status (0 = good)."""
        return int(float(self._ls_query(f'RDGST? {self.control_input}')))

    def get_delta_measurement(self):
        if not self.keithley:
            return 0.0
        # No device clear here: it would put the 6221 into idle and end Delta (6221
        # manual p. 8-4). An unread reply is dropped by the 6221 itself (-410).
        raw_data = self.keithley.query('SENSe:DATA:FRESh?')
        refuse_status_number(raw_data)
        voltage = float(raw_data.strip().split(',')[0])
        if not (math.isfinite(voltage) and abs(voltage) < 9.9e37):
            voltage = float('nan')
        if getattr(self, 'limit_watch', None) is not None:
            self.limit_watch.after_reading(self.keithley, voltage)
        return voltage

    def close_instruments(self):
        end_link(self.lakeshore)
        print("--- [Backend] Closing instrument connections. ---")
        # Heater first (RANGE 0 with clear + retry + RANGE? readback,
        # then RAMP 1,0,0); each instrument in its own try block, so a silent
        # Lakeshore never skips ending Delta Mode on the 6221.
        if self.lakeshore:
            self.heater_problem = ""
            heater_off_ok = False
            last_err = ""
            for attempt in range(2):
                try:
                    if attempt:
                        try:
                            self.lakeshore.clear()
                        except Exception:
                            pass
                    print("  SAFETY: RANGE 0 (Lakeshore 340 heater OFF).")
                    self._ls_write('RANGE 0')
                    back = self.get_heater_range()
                    if back == 0:
                        heater_off_ok = True
                        break
                    last_err = f"RANGE? returned {back} (expected 0)"
                except Exception as e:
                    last_err = str(e)
            if not heater_off_ok:
                self.heater_problem = f"RANGE 0 not confirmed: {last_err}"
                print(f"  CRITICAL: heater OFF failed, check the Lakeshore 340: {self.heater_problem}")
            try:
                self._ls_write('RAMP 1,0,0')
            except Exception as e:
                print(f"  WARNING: RAMP 1,0,0 failed during shutdown: {e}")
        self.shutdown_k6221()                       # never raises
        if self.lakeshore:
            try:
                self.lakeshore.close()
                print("  Lakeshore connection closed.")
            except Exception as e:
                print(f"  WARNING: Lakeshore close failed: {e}")
            finally:
                self.lakeshore = None


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------
class Advanced_Delta_GUI(K6221GuiMixin):
    PROGRAM_VERSION = "2.1"
    LOGO_SIZE = 110
    LOGO_FILE_PATH = _pica_logo_path()

    CLR_BG_DARK = '#B8A392'
    CLR_HEADER = '#E5DCD3'
    CLR_FG_LIGHT = '#2C2825'
    CLR_TEXT_DARK = '#1A1A1A'
    CLR_ACCENT_GOLD = '#BA6B5E'
    CLR_ACCENT_GREEN = '#B68B6E'
    CLR_ACCENT_RED = '#BA6B5E'
    CLR_CONSOLE_BG = '#E5DCD3'
    CLR_GRAPH_BG = '#F4EFEA'
    FONT_SIZE_BASE = 11
    FONT_BASE = ('Segoe UI', FONT_SIZE_BASE)
    FONT_SUB_LABEL = ('Segoe UI', FONT_SIZE_BASE - 2)
    FONT_TITLE = ('Segoe UI', FONT_SIZE_BASE + 2, 'bold')
    FONT_CONSOLE = ('Consolas', 10)

    def __init__(self, root):
        self.root = root
        self.root.title("K6221/2182 & L340: Delta Mode R-T (T-Control) - range 5")
        self.root.geometry("1550x950")
        self.root.minsize(1200, 850)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.is_running = False
        self.is_stabilizing = False
        self.start_time = None
        # Plot updates are decoupled from data acquisition: data callbacks
        # only set this flag; _refresh_plot redraws on a fixed cadence.
        # Must be set before create_widgets() — _update_y_scale touches it.
        self._plot_dirty = False
        self.data_file_handle = None
        self.backend = Active_Delta_Backend()
        self.file_location_path = ""
        self.data_storage = {
            'time': [],
            'temperature': [],
            'voltage': [],
            'resistance': []}
        # Explicit master: don't rely on tkinter's implicit default root.
        self.log_scale_var = tk.BooleanVar(master=self.root, value=True)
        self.current_heater_range = 'off'
        self.last_htr_error = 0
        self.limits = None
        self.logo_image = None
        self.visa_queue = queue.Queue()

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel',
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure(
            'TCheckbutton',
            background=self.CLR_GRAPH_BG,
            foreground=self.CLR_TEXT_DARK,
            font=self.FONT_BASE)
        style.map('TCheckbutton', background=[('active', self.CLR_GRAPH_BG)])
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            foreground=self.CLR_ACCENT_GOLD,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor='none')
        style.map(
            'TButton', background=[
                ('active', self.CLR_ACCENT_GOLD), ('hover', self.CLR_ACCENT_GOLD)], foreground=[
                ('active', self.CLR_TEXT_DARK), ('hover', self.CLR_TEXT_DARK)])
        style.configure(
            'Start.TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            background=self.CLR_ACCENT_GREEN,
            foreground=self.CLR_TEXT_DARK)
        style.map(
            'Start.TButton', background=[
                ('active', '#8AB845'), ('hover', '#8AB845')])
        style.configure(
            'Stop.TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            background=self.CLR_ACCENT_RED,
            foreground=self.CLR_FG_LIGHT)
        style.map(
            'Stop.TButton', background=[
                ('active', '#D63C2A'), ('hover', '#D63C2A')])
        mpl.rcParams.update({'font.family': 'Segoe UI',
                             'font.size': self.FONT_SIZE_BASE,
                             'axes.titlesize': self.FONT_SIZE_BASE + 4,
                             'axes.labelsize': self.FONT_SIZE_BASE + 2})

    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    def create_widgets(self):
        self.create_header()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        # pack_propagate(False) makes the requested width stick; weight=0
        # keeps the left panel from being squeezed as the window resizes,
        # while the right (plot) panel absorbs all extra space.
        left_panel_container = ttk.Frame(
            self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)

        # --- Make the left panel scrollable ---
        canvas = Canvas(
            left_panel_container,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            left_panel_container,
            orient="vertical",
            command=canvas.yview)
        # This is the frame that will be scrolled
        scrollable_frame = ttk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        window_id = canvas.create_window(
            (0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        # Keep the inner frame exactly as wide as the canvas viewport, so
        # widgets are never clipped on the right edge (they reflow instead),
        # and remember the frame so the sash logic can measure its true width.
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = scrollable_frame

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)

        # Create the console frame first to initialize the logger, but
        # don't pack it yet.
        console_pane = self.create_console_frame(scrollable_frame)

        self.create_info_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)

        # Pack the console last so it appears at the bottom of the scroll area.
        console_pane.pack(pady=5, padx=10, fill='x')

        self.create_graph_frame(right_panel)

        # sashpos() has no effect until the PanedWindow is actually mapped and
        # laid out — an early call fails SILENTLY. So we (a) wait for the
        # window to be drawn, (b) measure the real required width of the
        # left-panel content instead of guessing, and (c) retry until the
        # sash position verifiably sticks.
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()  # force geometry to be computed

            # Measure the actual content width: inner scrollable frame +
            # vertical scrollbar + a little breathing room. Falls back to
            # LEFT_PANEL_WIDTH if measurement isn't ready yet.
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            if content_w > 1:
                target = content_w + 30  # scrollbar (~15px) + padding
            else:
                target = self.LEFT_PANEL_WIDTH

            self.main_pane.sashpos(0, target)

            # Verify it stuck; if not (widget not mapped yet), retry.
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(100, lambda: self._set_default_sash_position(attempt + 1))

    def create_header(self):
        font_title_italic = (
            'Segoe UI',
            self.FONT_SIZE_BASE + 2,
            'bold italic')
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')

        # --- Plotter Launch Button ---
        plotter_button = ttk.Button(
            header_frame,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)

        Label(
            header_frame,
            text="K6221/2182 & L340: Delta Mode R-T (T-Control) - range 5",
            bg=self.CLR_HEADER,
            fg=self.CLR_ACCENT_GOLD,
            font=font_title_italic).pack(
            side='left',
            padx=20,
            pady=10)

        # --- GPIB Scanner Launch Button ---
        gpib_button = ttk.Button(
            header_frame,
            text="📟",
            command=launch_gpib_scanner,
            width=3)
        gpib_button.pack(side='right', padx=(0, 5), pady=5)
        _vs_icon, _vs_style = '\u26A1', 'TButton'
        try:
            from tkinter import font as _tkfont
            if "Segoe MDL2 Assets" in _tkfont.families():
                ttk.Style().configure('VisaScanner.TButton', font=('Segoe MDL2 Assets', 11))
                _vs_icon, _vs_style = '\uE950', 'VisaScanner.TButton'
        except Exception:
            pass
        self.btn_visa_scanner = ttk.Button(
            header_frame, text=_vs_icon, style=_vs_style,
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'Lakeshore 340'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)
        Label(
            header_frame,
            text=f"Version: {self.PROGRAM_VERSION}",
            bg=self.CLR_HEADER,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_SUB_LABEL).pack(
            side='right',
            padx=20,
            pady=10)

    def create_info_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Information',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=(5, 0), padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)
        logo_canvas = Canvas(
            frame,
            width=self.LOGO_SIZE,
            height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK,
            highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=15, pady=10)
        # Defer logo loading to improve startup time
        self.root.after(50, lambda: self._load_logo(logo_canvas))

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font,
            background=self.CLR_BG_DARK).grid(
            row=0,
            column=1,
            padx=10,
            pady=(
                10,
                0),
            sticky='sw')
        ttk.Label(
            frame,
            text="Mumbai Centre",
            font=institute_font,
            background=self.CLR_BG_DARK).grid(
            row=1,
            column=1,
            padx=10,
            sticky='nw')

        ttk.Separator(
            frame,
            orient='horizontal').grid(
            row=2,
            column=1,
            sticky='ew',
            padx=10,
            pady=8)

        details_text = ("Program Name: Delta Mode R vs. T (T-Control) - range 5\n"
                        "Instruments: Keithley 6221/2182, Lakeshore 340\n"
                        "Measurement Range: 10 nΩ to 100 MΩ\n"
                        "Lakeshore inputs: A, B (C, D with 3462 option card)")
        ttk.Label(
            frame,
            text=details_text,
            justify='left').grid(
            row=3,
            column=0,
            columnspan=2,
            padx=15,
            pady=(
                0,
                10),
            sticky='w')

    def _load_logo(self, canvas):
        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(
                    self.LOGO_FILE_PATH).resize(
                    (self.LOGO_SIZE,
                     self.LOGO_SIZE),
                    Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                canvas.create_image(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    image=self.logo_image)
            except Exception as e:
                self.log(f"ERROR: Failed to load logo. {e}")

    def create_input_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Experiment Parameters',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        frame.pack(pady=5, padx=10, fill='x')
        for i in range(2):
            frame.grid_columnconfigure(i, weight=1)
        self.entries = {}
        pady_val = (5, 5)
        padx_val = 10
        Label(
            frame,
            text="Sample Name:").grid(
            row=0,
            column=0,
            columnspan=2,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.entries["Sample Name"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=1, column=0, columnspan=2, padx=padx_val, pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Start Temp (K):").grid(
            row=2,
            column=0,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.entries["Start Temp"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Start Temp"].grid(
            row=3, column=0, padx=(
                padx_val, 5), pady=(
                0, 5), sticky='ew')

        Label(
            frame,
            text="End Temp (K):").grid(
            row=2,
            column=1,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.entries["End Temp"] = Entry(frame, font=self.FONT_BASE)
        self.entries["End Temp"].grid(
            row=3, column=1, padx=(
                5, padx_val), pady=(
                0, 5), sticky='ew')

        Label(frame, text="Ramp Rate (K/min):").grid(row=4,
                                                     column=0, padx=padx_val, pady=pady_val, sticky='w')
        self.entries["Rate"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Rate"].grid(
            row=5, column=0, padx=(
                padx_val, 5), pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Safety Cutoff (K):").grid(
            row=4,
            column=1,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.entries["Cutoff"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Cutoff"].grid(
            row=5, column=1, padx=(
                5, padx_val), pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Apply Current (A):").grid(
            row=6,
            column=0,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.entries["Apply Current"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Apply Current"].grid(
            row=7, column=0, padx=(
                padx_val, 5), pady=(
                0, 5), sticky='ew')
        self.entries["Apply Current"].insert(0, "1E-6")

        Label(
            frame,
            text="Compliance (V):").grid(
            row=6,
            column=1,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.entries["Compliance"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Compliance"].grid(
            row=7, column=1, padx=(
                5, padx_val), pady=(
                0, 5), sticky='ew')
        self.entries["Compliance"].insert(0, "10")

        Label(
            frame,
            text="Lakeshore VISA:").grid(
            row=8,
            column=0,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.lakeshore_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.lakeshore_cb.grid(
            row=9, column=0, padx=(
                padx_val, 5), pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Keithley VISA:").grid(
            row=8,
            column=1,
            padx=padx_val,
            pady=pady_val,
            sticky='w')
        self.keithley_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_cb.grid(
            row=9, column=1, padx=(
                5, padx_val), pady=(
                0, 10), sticky='ew')

        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self.start_visa_scan)
        self.scan_button.grid(
            row=10,
            column=0,
            columnspan=2,
            padx=padx_val,
            pady=4,
            sticky='ew')

        ttk.Button(
            frame,
            text="Browse Save Location...",
            command=self._browse_file_location).grid(
            row=11,
            column=0,
            columnspan=2,
            padx=padx_val,
            pady=4,
            sticky='ew')

        # Lake Shore 340 control input (A/B; C/D with the 3462 card) and a
        # one-line status so an unattended run shows loop / range / heater
        # error without a dialog.
        ls_frame = ttk.Frame(frame)
        ls_frame.grid(row=12, column=0, columnspan=2, padx=padx_val,
                      pady=(4, 0), sticky='ew')
        ls_frame.grid_columnconfigure(2, weight=1)
        ttk.Label(ls_frame, text="Lakeshore Input:").grid(
            row=0, column=0, sticky='w', padx=(0, 5))
        self.input_var = tk.StringVar(master=self.root, value='A')
        self.input_cb = ttk.Combobox(
            ls_frame, textvariable=self.input_var,
            values=['A', 'B', 'C', 'D'], state='readonly', width=4)
        self.input_cb.grid(row=0, column=1, sticky='w')
        self.ls_status_var = tk.StringVar(
            master=self.root, value="Lakeshore 340: not connected")
        ttk.Label(ls_frame, textvariable=self.ls_status_var,
                  font=self.FONT_SUB_LABEL).grid(
            row=0, column=2, sticky='e', padx=(10, 0))

        flt = ttk.LabelFrame(frame, text="Filter Settings (Checked Pre-Arm)")
        flt.grid(row=13, column=0, columnspan=2, padx=padx_val, pady=(4, 2), sticky='ew')
        self.filter_2182_analog_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_2182_analog_cb = ttk.Checkbutton(
            flt, text="2182 Analog Filter (LPAS)", variable=self.filter_2182_analog_var)
        self.filter_2182_analog_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_2182_analog_cb,
                 "2182/2182A analog low-pass filter (default OFF). ~125 ms/ADC settling penalty and 10 mV range AC attenuation.")
        self.filter_2182_digital_var = tk.BooleanVar(master=self.root, value=True)
        self.filter_2182_digital_cb = ttk.Checkbutton(
            flt, text="2182 Digital Filter (DFIL)", variable=self.filter_2182_digital_var)
        self.filter_2182_digital_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_2182_digital_cb,
                 "2182/2182A digital moving filter (default ON). Smooths voltage noise on channel 1.")
        self.filter_6221_avg_var = tk.BooleanVar(master=self.root, value=False)
        self.filter_6221_avg_cb = ttk.Checkbutton(
            flt, text="6221 Avg Filter (SENS1:AVER)", variable=self.filter_6221_avg_var)
        self.filter_6221_avg_cb.pack(anchor='w', padx=6, pady=1)
        _ToolTip(self.filter_6221_avg_cb,
                 "6221 averaging filter SENS1:AVER:STAT (default OFF). Averages readings on the 6221.")

        self.start_button = ttk.Button(
            frame,
            text="Start Measurement",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=14, column=0, padx=padx_val, pady=(
                10, 10), sticky='ew')

        self.stop_button = ttk.Button(
            frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=14, column=1, padx=padx_val, pady=(
                10, 10), sticky='ew')

    def create_console_frame(self, parent):
        frame = LabelFrame(
            parent,
            text='Console Output',
            relief='groove',
            bg=self.CLR_BG_DARK,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_TITLE)
        self.console_widget = scrolledtext.ScrolledText(
            frame,
            state='disabled',
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT,
            font=self.FONT_CONSOLE,
            wrap='word',
            bd=0)
        self.console_widget.pack(pady=5, padx=5, fill='both', expand=True)
        self.log(
            "Console initialized. Configure parameters and scan for instruments.")
        return frame

    def create_graph_frame(self, parent):
        graph_container = LabelFrame(
            parent,
            text='Live Graphs',
            relief='groove',
            bg=self.CLR_GRAPH_BG,
            fg=self.CLR_BG_DARK,
            font=self.FONT_TITLE)
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)
        # Use a standard tk.Frame and set its background explicitly to match
        # the graph
        top_bar = tk.Frame(graph_container, bg=self.CLR_GRAPH_BG)
        top_bar.pack(side='top', fill='x', pady=(0, 5))
        ttk.Checkbutton(
            top_bar,
            text="Log Resistance Axis",
            variable=self.log_scale_var,
            command=self._update_y_scale).pack(
            side='right',
            padx=5)

        self.figure = Figure(figsize=(8, 8), dpi=100,
                             facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0])
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1])

        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=3, linestyle='-')
        self.ax_main.set_title("Resistance vs. Temperature", fontweight='bold')
        self.ax_main.set_ylabel("Resistance (Ω)")
        self._update_y_scale()
        self.ax_main.grid(True, which="both", linestyle='--', alpha=0.6)

        self.line_sub1, = self.ax_sub1.plot(
            [], [], color=self.CLR_ACCENT_GOLD, marker='.', markersize=3, linestyle='-')
        self.ax_sub1.set_xlabel("Temperature (K)")
        self.ax_sub1.set_ylabel("Voltage (V)")
        self.ax_sub1.grid(True, linestyle='--', alpha=0.6)

        self.line_sub2, = self.ax_sub2.plot(
            [], [], color=self.CLR_ACCENT_GREEN, marker='.', markersize=3, linestyle='-')
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Temperature (K)")
        self.ax_sub2.grid(True, linestyle='--', alpha=0.6)

        self.figure.tight_layout(pad=3.0)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def _update_y_scale(self):
        self.ax_main.set_yscale(
            'log' if self.log_scale_var.get() else 'linear')
        self._plot_dirty = True
        self.canvas.draw_idle()

    def log(self, message):
        ts = datetime.now().strftime("%H:%M:%S")
        if threading.current_thread() is not threading.main_thread():
            root = getattr(self, 'root', None)
            if root is not None:
                try:
                    root.after(0, self._append_log_line, ts, message)
                except (tk.TclError, RuntimeError):
                    pass
            return
        self._append_log_line(ts, message)

    def _append_log_line(self, ts, message):
        try:
            self.console_widget.config(state='normal')
            self.console_widget.insert('end', f"[{ts}] {message}\n")
            self.console_widget.see('end')
            self.console_widget.config(state='disabled')
        except tk.TclError:
            pass

    def start_measurement(self):
        try:
            self.params = {
                'sample_name': self.entries["Sample Name"].get(),
                'start_temp': float(self.entries["Start Temp"].get()),
                'end_temp': float(self.entries["End Temp"].get()),
                'rate': float(self.entries["Rate"].get()),
                'cutoff': float(self.entries["Cutoff"].get()),
                'current': float(self.entries["Apply Current"].get()),
                'compliance': float(self.entries["Compliance"].get()),
                'lakeshore_visa': self.lakeshore_cb.get(),
                'keithley_visa': self.keithley_cb.get(),
                'control_input': self.input_var.get().strip().upper() or 'A'
            }
            if not all(self.params.values()) or not self.file_location_path:
                raise ValueError(
                    "All fields, VISA addresses, and save location are required.")
            for key in ('start_temp', 'end_temp', 'rate', 'cutoff', 'current', 'compliance'):
                if not math.isfinite(self.params[key]):
                    raise ValueError(f"{key} must be a finite number.")
            check_delta_current(self.params['current'])
            if not (0.1 <= self.params['compliance'] <= 105.0):
                raise ValueError(
                    "Compliance must be between 0.1 and 105 V for K6221 Delta Mode.")
            if not (self.params['start_temp'] <
                    self.params['end_temp'] < self.params['cutoff']):
                raise ValueError(
                    "Temperatures must be in order: start < end < cutoff.")
            # Model 340 RAMP accepts 0.1-100 K/min (spec 1.7.2); refuse here
            # rather than after the loop has been enabled.
            if not (0.1 <= self.params['rate'] <= 100):
                raise ValueError(
                    "Ramp rate must be 0.1-100 K/min on a Model 340.")

            # CSET 1,<input>,1,1 / CMODE 1,1 / RAMP 1,0,0 and CLIMIT? 1.
            # An out-of-limit target is refused before anything heats.
            self.last_htr_error = 0
            # Unknown until the first stabilisation poll writes it: the
            # front panel may have left any range on, so the first poll
            # always sends RANGE.
            self.current_heater_range = None
            self.limits = self.backend.initialize_instruments(
                self.params['keithley_visa'],
                self.params['lakeshore_visa'],
                self.params['control_input'],
                log_fn=self.log)
            self.show_k6221_state()     # connected and cleared: strip goes
            limits = self.limits
            max_current = self.backend.MAX_CURRENT_CODES.get(
                limits['max_current'], f"code {limits['max_current']}")
            self.log(
                f"Lakeshore 340 CLIMIT? 1: setpoint limit {limits['sp_limit']:.3f} K, "
                f"slopes +{limits['pos_slope']}/-{limits['neg_slope']}, "
                f"max current {max_current}, max heater range {limits['max_range']}.")
            self.log(
                f"Lakeshore 340 Loop 1 enabled on input {self.params['control_input']} "
                f"(CSET 1,{self.params['control_input']},1,1; CMODE 1,1).")
            for label in ('start_temp', 'end_temp'):
                if self.params[label] > limits['sp_limit']:
                    raise ValueError(
                        f"{self.params[label]:.3f} K is above the Lakeshore 340 "
                        f"setpoint limit of {limits['sp_limit']:.3f} K (CLIMIT? 1). "
                        "Lower the temperatures or raise the limit on the "
                        "front panel.")
            range_code = self.backend.RANGE_MAP['high']
            if range_code > limits['max_range']:
                raise ValueError(
                    f"This module ramps on heater range {range_code}, above "
                    f"the Lakeshore 340 max range {limits['max_range']} "
                    "(CLIMIT? 1). Raise the limit on the front panel.")
            self._set_ls_banner(
                f"Lakeshore 340: connected | loop 1 on "
                f"{self.params['control_input']} | heater off")
            filter_results = self.backend.setup_keithley_delta(
                self.params['current'],
                self.params['compliance'],
                check_filters=True,
                enable_2182_analog_filter=bool(self.filter_2182_analog_var.get()),
                enable_2182_digital_filter=bool(self.filter_2182_digital_var.get()),
                enable_6221_avg_filter=bool(self.filter_6221_avg_var.get()),
                log_fn=self.log,
            )

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_name = f"{self.params['sample_name']}_{ts}_Delta_RT.dat"
            self.data_filepath = os.path.join(
                self.file_location_path, file_name)
            self.data_file_handle = open(self.data_filepath, 'w', newline='', encoding='utf-8')
            writer = csv.writer(self.data_file_handle)
            filter_hdr = format_filter_header(
                enable_2182_analog_filter=bool(self.filter_2182_analog_var.get()),
                enable_2182_digital_filter=bool(self.filter_2182_digital_var.get()),
                enable_6221_avg_filter=bool(self.filter_6221_avg_var.get()),
                results=filter_results,
            )
            writer.writerow(
                [f"# Sample: {self.params['sample_name']}",
                 f"Applied Current: {self.params['current']}A",
                 filter_hdr])
            writer.writerow(["Timestamp",
                             "Elapsed Time (s)",
                             "Temperature (K)",
                             "Heater Output (%)",
                             "Measured Voltage (V)",
                             "Resistance (Ohm)"])
            self.data_file_handle.flush()
            os.fsync(self.data_file_handle.fileno())
            self._invalid_temp_count = 0
            self.log(
                f"Output file created: {os.path.basename(self.data_filepath)}")

            self.is_stabilizing, self.is_running = True, False
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
                _cb = getattr(self, _cb_name, None)
                if _cb is not None:
                    _cb.config(state='disabled')
            for key in self.data_storage:
                self.data_storage[key].clear()
            for line in [self.line_main, self.line_sub1, self.line_sub2]:
                line.set_data([], [])
            self.ax_main.set_title(
                f"R-T Curve: {self.params['sample_name']}",
                fontweight='bold')
            # Single redraw to clear plots and show the new title.
            self._plot_dirty = False
            self.canvas.draw_idle()

            self.log("Starting stabilization process...")
            self._arm_link()
            self._loop_later(1000, self._stabilization_loop)
        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            # A refused Start (limit check, IDN mismatch, ...) may have
            # already enabled Loop 1: RAMP 1,0,0 + RANGE 0 and disconnect.
            if self.backend.lakeshore or self.backend.keithley:
                self.backend.close_instruments()
            self.show_k6221_state()
            if self.data_file_handle:
                self.data_file_handle.close()
                self.data_file_handle = None
            self._set_ls_banner("Lakeshore 340: start refused")
            # The run has not started, so a dialog is allowed here.
            messagebox.showerror("Initialization Error", f"{e}")

    def stop_measurement(self):
        if self.is_running or self.is_stabilizing:
            self.is_running, self.is_stabilizing = False, False
            self._cancel_loop()
            if getattr(self, '_ramp_after_id', None) is not None:
                try:
                    self.root.after_cancel(self._ramp_after_id)
                except Exception:
                    pass
                self._ramp_after_id = None
            self.log("Measurement stopped by user.")
            # close_instruments -> stop_ramp: RAMP 1,0,0 + RANGE 0, exactly
            # where the 350 version sent RANGE 1,0.
            self.backend.close_instruments()
            if self.data_file_handle:
                self.data_file_handle.close()
                self.data_file_handle = None
            self.start_button.config(state='normal')
            self.stop_button.config(state='disabled')
            for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
                _cb = getattr(self, _cb_name, None)
                if _cb is not None:
                    _cb.config(state='normal')
            # Final flush: is_running is already False, so this won't
            # reschedule the timer.
            self._refresh_plot()
            self.canvas.draw_idle()
            # No dialog: the run may be unattended. Console + banner + beep.
            heater_problem = getattr(self.backend, 'heater_problem', "")
            if isinstance(heater_problem, str) and heater_problem:
                self.log("CRITICAL: heater OFF failed, check the Lakeshore 340 "
                         f"front panel: {heater_problem}")
                self._set_ls_banner(
                    "Lakeshore 340: HEATER STATE UNKNOWN, check the front panel")
            else:
                self.log("Measurement stopped and instruments disconnected "
                         "(Lakeshore 340: RAMP 1,0,0, RANGE 0).")
                self._set_ls_banner(
                    "Lakeshore 340: stopped, heater OFF (RANGE 0), disconnected")
            self.show_k6221_state()
            self._beep()

    def _set_ls_banner(self, text):
        try:
            self.ls_status_var.set(text)
        except tk.TclError:
            pass

    def _beep(self):
        try:
            self.root.bell()
        except tk.TclError:
            pass

    def _read_temperature_status(self):
        """KRDG? then RDGST? of the control input, back to back.

        Returns (kelvin, status). A non-zero status is logged with the
        reading; the caller must not use such a sample for the
        stabilisation or end-of-ramp tests.
        """
        temp = self.backend.get_temperature()
        status = self.backend.get_reading_status()
        if status:
            self.log(
                f"Lakeshore 340 RDGST? {self.backend.control_input} = {status} "
                f"({describe_reading_status(status)}) at {temp:.4f} K; "
                "sample not used for the stability / end tests.")
        return temp, status

    def _check_heater_status(self):
        """HTRST? once per poll; a change is logged once (beep + banner).

        No dialog: the run may be unattended.
        """
        code, text = self.backend.get_heater_status()
        if code == self.last_htr_error:
            return
        self.last_htr_error = code
        if code:
            self.log(
                f"!!! Lakeshore 340 HEATER ERROR: HTRST? = {code} ({text}) !!!")
            self._set_ls_banner(
                f"Lakeshore 340 heater error {code}: {text}. "
                "Check the heater leads.")
            self._beep()
        else:
            self.log("Lakeshore 340 heater error cleared (HTRST? = 0).")
            self._set_ls_banner(
                f"Lakeshore 340: loop 1 on {self.backend.control_input} | "
                f"heater {self.current_heater_range or 'unknown'}")

    def _arm_link(self):
        """LINK-RETRY-1: from here on a lost link is waited for until Stop."""
        b = self.backend
        b.meter = MeterRetry("K6221 (Delta)", self.log,
                             check=lambda: source_is_on(b.keithley.query, "K6221", "SOUR:DELT:ARM?"))
        cfg = getattr(self, 'params', None) or {}
        b.limit_watch = K6221LimitWatch(self.log, cfg.get('current'), cfg.get('compliance'))
        if getattr(b, 'lakeshore', None) is not None:
            b.lakeshore = RetryLink(b.lakeshore, "Lake Shore 340", self.log)
            b.lakeshore.start(lambda: not (self.is_running or self.is_stabilizing), wait=False,
                              on_back=b.meter.recheck, address=self.params.get('lakeshore_visa', ''))

    def _loop_later(self, ms, again):
        """The next step of the run. One slot, so never two loops at a time."""
        self._cancel_loop()
        self._loop_after_id = self.root.after(ms, again)

    def _cancel_loop(self):
        after_id, self._loop_after_id = getattr(self, '_loop_after_id', None), None
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass

    def _link_lost(self, error, resume):
        """The controller is silent: try later, then go on with resume()."""
        def keep(after_id):
            self._loop_after_id = after_id
        self.backend.lakeshore.try_later(error, self.root.after, resume, keep)

    def _stabilization_loop(self):
        if not self.is_stabilizing:
            return
        try:
            current_temp, status = self._read_temperature_status()
            self._check_heater_status()
            if status or not math.isfinite(current_temp):
                # Flagged or non-finite reading: do not drive the heater on it.
                self._invalid_temp_count = getattr(self, '_invalid_temp_count', 0) + 1
                self.log(
                    f"WARN: invalid temperature reading during stabilization "
                    f"({self._invalid_temp_count} in a row).")
                # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                # it does not make sense for our setups. A sensor or controller can give bad
                # readings for a while and then recover, and a stop throws away a good run.
                # Bad readings are only logged and flagged. While they last the software
                # cutoff cannot see the temperature, so check the heater if this is logged.
                self._loop_later(2000, self._stabilization_loop)
                return
            self._invalid_temp_count = 0
            if current_temp > self.params['start_temp'] + 0.2:
                self.log(
                    f"Stabilizing (Cooling)... Current: {current_temp:.4f} K > Target: {self.params['start_temp']} K")
                if self.current_heater_range != 'off':
                    self.backend.set_heater_range('off')   # RANGE 0, verified
                    self.current_heater_range = 'off'
            else:
                self.log(
                    f"Stabilizing (Heating)... Current: {current_temp:.4f} K <= Target: {self.params['start_temp']} K")
                # Disarm any leftover ramp and write SETP BEFORE turning heater ON.
                if hasattr(self.backend, '_ls_write') and getattr(self.backend, 'lakeshore', None) is not None:
                    self.backend._ls_write('RAMP 1,0,0')
                self.backend.set_setpoint(self.params['start_temp'])
                if self.current_heater_range != 'high':
                    self.backend.set_heater_range('high')  # RANGE 5, verified
                    self.current_heater_range = 'high'
            self._set_ls_banner(
                f"Lakeshore 340: stabilising at {self.params['start_temp']} K | "
                f"heater {self.current_heater_range}")

            if abs(current_temp - self.params['start_temp']) < 5.0:
                self.log(
                    f"Stabilized at {current_temp:.4f} K. Waiting 5s before starting ramp...")
                # is_stabilizing stays True during the wait, so Stop (and the
                # window close) still act; stop_measurement() cancels the timer.
                self._ramp_after_id = self.root.after(
                    5000, self._start_hardware_ramp)  # Move to next stage
            else:
                self._loop_later(2000, self._stabilization_loop)
        except LinkDown as e:
            self._link_lost(e, self._stabilization_loop)
        except Exception as e:
            self.log(f"ERROR during stabilization: {e}")
            self.stop_measurement()

    def _start_hardware_ramp(self):
        self._ramp_after_id = None
        if not self.is_stabilizing:
            return   # stopped during the 5 s wait
        try:
            # Verify sensor reading is valid before arming ramp, then pin
            # setpoint BEFORE enabling RANGE 5 inside start_ramp().
            present_temp, status = self._read_temperature_status()
            if status or not math.isfinite(present_temp):
                self._invalid_temp_count = getattr(self, '_invalid_temp_count', 0) + 1
                self.log(
                    f"WARN: invalid LS340 reading before ramp start "
                    f"({self._invalid_temp_count} in a row).")
                # No stop on repeated bad readings here either: see the note above.
                self._ramp_after_id = self.root.after(2000, self._start_hardware_ramp)
                return
            self._invalid_temp_count = 0
            self.current_heater_range = 'high'
            self.backend.start_ramp(
                self.params['end_temp'], self.params['rate'], present_temp)
        except LinkDown as e:
            self._link_lost(e, self._start_hardware_ramp)
            return
        except Exception as e:
            self.log(f"ERROR starting the Lakeshore 340 ramp: {e}")
            self.stop_measurement()
            return
        self.is_stabilizing = False
        self.log(
            f"Hardware ramp started from {present_temp:.3f} K (setpoint pinned there first) "
            f"towards {self.params['end_temp']} K at {self.params['rate']} K/min "
            f"(RANGE {self.backend.RANGE_MAP[self.current_heater_range]}).")
        self._set_ls_banner(
            f"Lakeshore 340: ramping to {self.params['end_temp']} K | "
            f"heater {self.current_heater_range}")
        self.is_running = True
        self.start_time = time.time()
        self._loop_later(1000, self._update_measurement_loop)
        # Start the plot refresh timer here (not in start_measurement):
        # _refresh_plot only reschedules while is_running is True.
        self.root.after(250, self._refresh_plot)

    def _update_measurement_loop(self):
        if not self.is_running:
            return
        try:
            temp, status = self._read_temperature_status()
            # The safety cutoff acts on every sample (stopping is the safe direction),
            # and before the 6221 is asked: a silent one takes 10 s to give up.
            if math.isfinite(temp) and temp >= self.params['cutoff']:
                self.log(f"!!! SAFETY CUTOFF REACHED at {temp:.4f} K !!!")
                self.stop_measurement()
                return
            htr = self.backend.get_heater_output()   # HTR?, no argument
            self._check_heater_status()              # HTRST?, logged on change
            meter = getattr(self.backend, 'meter', None)
            voltage = (meter.read(self.backend.get_delta_measurement)
                       if isinstance(meter, MeterRetry) else self.backend.get_delta_measurement())
            res = voltage / \
                self.params['current'] if self.params['current'] != 0 else float('inf')
            elapsed = time.time() - self.start_time

            self.log(
                f"T:{temp:.3f}K | R:{res:.3e}Ω | Htr:{htr:.1f}% ({self.current_heater_range})")
            if self.data_file_handle:
                csv.writer(self.data_file_handle).writerow([
                    datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    f"{elapsed:.2f}", f"{temp:.4f}", f"{htr:.2f}", f"{voltage:.4e}", f"{res:.4e}"])
                self.data_file_handle.flush()
                os.fsync(self.data_file_handle.fileno())

            self.data_storage['time'].append(elapsed)
            self.data_storage['temperature'].append(temp)
            self.data_storage['voltage'].append(voltage)
            self.data_storage['resistance'].append(res)

            self._plot_dirty = True

            if status or not math.isfinite(temp):
                self._invalid_temp_count = getattr(self, '_invalid_temp_count', 0) + 1
            else:
                self._invalid_temp_count = 0

            # The end-of-ramp test needs a valid reading (RDGST? = 0).
            # No stop on repeated bad readings here either: see the note above.
            if status == 0 and math.isfinite(temp) and temp >= self.params['end_temp']:
                self.log("Target temperature reached. Measurement complete.")
                self.stop_measurement()
            else:
                # Slightly less than 1s to prevent drift
                self._loop_later(900, self._update_measurement_loop)
        except LinkDown as e:
            self._link_lost(e, self._update_measurement_loop)
        except Exception:
            self.log(f"RUNTIME ERROR: {traceback.format_exc()}")
            self.stop_measurement()

    def _refresh_plot(self):
        """Redraws the plots at a fixed cadence, independent of data rate.

        A normal (non-blitted) draw is used so that the axes — ticks,
        limits, gridlines and scale — always stay in sync with the data.
        """
        if self._plot_dirty:
            self._plot_dirty = False

            temps = self.data_storage['temperature']
            res = self.data_storage['resistance']
            volts = self.data_storage['voltage']
            t = self.data_storage['time']

            self.line_main.set_data(temps, res)
            self.line_sub1.set_data(temps, volts)
            self.line_sub2.set_data(t, temps)

            # Recompute and apply limits on every axis.
            self._autoscale_axis(self.ax_main, x=temps, y=res,
                                 log_y=self.log_scale_var.get())
            self._autoscale_axis(self.ax_sub1, x=temps, y=volts)
            self._autoscale_axis(self.ax_sub2, x=t, y=temps)

            # Full redraw keeps ticks/labels/gridlines correct and is
            # resize-proof. draw_idle() coalesces redraws efficiently.
            self.canvas.draw_idle()

        if self.is_running:
            self.root.after(250, self._refresh_plot)

    def _autoscale_axis(self, ax, x, y, log_y=False, margin=0.05):
        """Rescale an axis, ignoring non-finite and (for log) non-positive
        values so the axis never collapses or freezes."""
        import math

        xs = [v for v in x if v is not None and math.isfinite(v)]
        if log_y:
            ys = [v for v in y if v is not None and math.isfinite(v) and v > 0]
        else:
            ys = [v for v in y if v is not None and math.isfinite(v)]

        if not xs or not ys:
            return

        xmin, xmax = min(xs), max(xs)
        ymin, ymax = min(ys), max(ys)

        # X padding (linear)
        xpad = (xmax - xmin) * margin or 0.5
        ax.set_xlim(xmin - xpad, xmax + xpad)

        # Y padding
        if log_y:
            # pad multiplicatively in log space
            ax.set_ylim(ymin / (1 + margin), ymax * (1 + margin))
        else:
            ypad = (ymax - ymin) * margin or abs(ymax) * margin or 1e-12
            ax.set_ylim(ymin - ypad, ymax + ypad)

    def start_visa_scan(self):
        """Starts the VISA scan in a separate thread to keep the GUI responsive."""
        self.scan_button.config(state='disabled')
        self.log("Scanning for VISA instruments...")
        threading.Thread(target=self._visa_scan_worker, daemon=True).start()
        self.root.after(100, self._process_visa_queue)

    def _visa_scan_worker(self):
        """Worker function that performs the slow VISA scan."""
        if not pyvisa:
            self.visa_queue.put(RuntimeError("PyVISA is not installed."))
            return
        try:
            rm = pyvisa.ResourceManager()
            resources = rm.list_resources()
            self.visa_queue.put(resources)
        except Exception as e:
            self.visa_queue.put(e)

    def _process_visa_queue(self):
        """Checks the queue for results from the VISA scan worker."""
        try:
            result = self.visa_queue.get_nowait()
            if isinstance(result, Exception):
                self.log(f"ERROR during VISA scan: {result}")
            elif result:
                self.log(f"Found: {result}")
                self.lakeshore_cb['values'] = result
                self.keithley_cb['values'] = result
                # Auto-select common addresses: the lab's 340 sits at 19
                # (never 12 or 15, those are the 350 / CC34 / 6221).
                for res in result:
                    if _is_gpib_address(res, LAKESHORE340_ADDRESS_HINT):
                        self.lakeshore_cb.set(res)
                    if _is_gpib_address(res, "::13::"):
                        self.keithley_cb.set(res)
            else:
                self.log("No VISA instruments found.")

            self.scan_button.config(state='normal')

        except queue.Empty:

            self.root.after(100, self._process_visa_queue)

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location: {path}")

    def _warn_unconfirmed_on_close(self):
        """Warn before destroying the window if heater OFF or K6221 OFF failed."""
        heater_problem = getattr(self.backend, 'heater_problem', "")
        heater_failed = isinstance(heater_problem, str) and bool(heater_problem)
        k6221_failed = self.k6221_unconfirmed()
        if not heater_failed and not k6221_failed:
            return
        titles, texts = [], []
        if heater_failed:
            titles.append("HEATER STATE UNKNOWN - CHECK LAKESHORE 340")
            texts.append(
                "Heater OFF failed on the Lakeshore 340:\n"
                f"{heater_problem}\n\nCheck the Lakeshore 340 front panel now.")
        if k6221_failed:
            titles.append(K6221_ON_TITLE)
            texts.append(K6221_ON_HELP)
        messagebox.showwarning(" / ".join(titles), "\n\n".join(texts))

    def _on_closing(self):
        if self.is_running or self.is_stabilizing:
            if messagebox.askyesno("Exit",
                                   "Measurement running. Stop and exit?"):
                self.stop_measurement()
                self._warn_unconfirmed_on_close()
                self.root.destroy()
        else:
            self._warn_unconfirmed_on_close()
            self.root.destroy()


def main():
    root = tk.Tk()
    Advanced_Delta_GUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()