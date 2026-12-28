"""
Module: Delta_RT_K6221_K2182_L340_Sensing_GUI.py
Purpose: Delta-mode R-T (Keithley 6221/2182) with passive temperature
         sensing from a Lake Shore Model 340.
         Port of Delta_RT_K6221_K2182_L350_Sensing_GUI.py to the Model 340
         command set.  The Keithley delta-mode logic is untouched; only the
         Lake Shore side changes.

What is different from the Model 350 version, and why
-----------------------------------------------------
  * *IDN? must contain MODEL340 or Start is refused.  The lab's 340, 350,
    Cryocon 34 and Keithley 6221 have all lived at IEEE address 12 at some
    point; sending RANGE 0 to the wrong box is not acceptable.
  * *CLS only.  Never *RST: on a 340 "*RST sets controller parameters to
    power-up settings" (340 manual, printed 9-24), loop, setpoint and ramp
    included.  A passive monitor has no business doing that.
  * Heater-off at start is a checkbox, ON by default.  When ticked the
    monitor sends "RANGE 0" once and "RANGE?" must read back 0
    (printed 9-40 / 9-41).  RANGE takes no loop argument on a 340; the 350
    form "RANGE 1,0" is a syntax error.  When unticked the heater is left
    exactly as found, which is what the 350 version always did.
  * The heater is never touched at stop or close.
  * The sensor input is selectable (A or B on a base Model 340; C and D
    are only present with the 3462 dual-input option card).  The 350
    version was fixed to input A.
  * RDGST? <input> is read with every sample (printed 9-41).  A non-zero
    status (invalid, old, under/over range, units zero/overrange) is logged
    with the reading and written to the data file, so a 0.000 K row is
    never mistaken for a real reading.
  * The bus scan pre-selects the lab's 340 at IEEE address 19 ("::19::",
    since 3 Sep 2026).  Addresses 12 and 15 are never auto-picked.

Commands used on the Lake Shore (Model 340 User's Manual, Chapter 9):
  *IDN?          LSCI,MODEL340,<serial>,<firmware>
  *CLS           clear status registers
  RANGE 0        heater off (Loop 1), no loop argument   RANGE?  -> n
  KRDG? <input>  kelvin reading
  RDGST? <input> reading status bit weighting

v8.2, 20 Dec 2026 (issue #53 H): pressing Start again after a run no
      longer freezes the live plot. Each Start gets a fresh data queue and
      run id, so the previous worker's end-of-run marker cannot stop the
      new run's queue pump; the plot lines and axes are reset on Start.
"""

import tkinter as tk
from tkinter import ttk, Label, Entry, LabelFrame, messagebox, scrolledtext, Canvas, filedialog
import math
import sys
import os
import time
import traceback
from datetime import datetime
import csv
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import threading
import queue
import matplotlib.gridspec as gridspec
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


# --- Pillow for Logo Image ---
try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# --- Packages for Back end ---
try:
    import pyvisa
except ImportError:
    pyvisa = None

try:
    # Dynamically find the project root and add it to the path
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.abspath(os.path.join(script_dir, os.pardir))
    if project_root not in sys.path:
        sys.path.append(project_root)
except Exception:
    # Path manipulation can fail in some environments (e.g., frozen
    # executables)
    pass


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
    """
    Wrapper function to execute a script using runpy in its own directory.
    This becomes the target for the new, isolated process.
    """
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


class Combined_Backend(K6221BackendMixin):
    """
    A dedicated class to handle backend instrument communication.
    - Keithley 6221 logic is preserved from Delta_Lakeshore_Front_end_V7.py.
    - Lakeshore 340 logic is passive temperature sensing only: *CLS, an
      optional verified RANGE 0 at start, then queries.  Never *RST.
    """

    MODEL_TOKENS = ("MODEL340", "MODEL 340")

    meter = None      # MeterRetry during a run (LINK-RETRY-1)

    def __init__(self):
        self.params = {}
        self.keithley = None
        self.lakeshore = None
        self.lakeshore_idn = ""
        if pyvisa:
            try:
                self.rm = pyvisa.ResourceManager()
            except Exception as e:
                print(
                    f"Could not initialize VISA resource manager. Error: {e}")
                self.rm = None
        else:
            self.rm = None

    def initialize_instruments(self, parameters):
        """Receives all parameters from the GUI and configures the instruments."""
        print("\n--- [Backend] Initializing Instruments ---")
        self.params = parameters
        if not self.rm:
            raise ConnectionError("VISA Resource Manager is not available.")
        try:
            # --- Initialize Keithley 6221 ---
            print("  Connecting to Keithley 6221...")
            self.connect_k6221(self.params['keithley_visa'], self.params.get('log_fn'))
            self.last_filter_results = setup_keithley_delta(
                self.keithley, self.params['apply_current'], self.params['compliance_v'],
                log_fn=self.params.get('log_fn'),
                check_filters=bool(self.params.get('check_filters', False)),
                enable_2182_analog_filter=bool(self.params.get('enable_2182_analog_filter', False)),
                enable_2182_digital_filter=bool(self.params.get('enable_2182_digital_filter', True)),
                enable_6221_avg_filter=bool(self.params.get('enable_6221_avg_filter', False)),
            )
            print("  Keithley 6221/2182 Configured and Armed for Delta Mode.")

            # --- Initialize Lakeshore 340 (Passive Mode) ---
            print("  Connecting to Lakeshore 340 for passive monitoring...")
            dev = self.rm.open_resource(self.params['lakeshore_visa'])
            try:
                dev.timeout = 10000
                # The 340 answers with <CR><LF> and EOI by default (IEEE
                # command, printed 9-33); '\n' as read terminator works on the
                # lab's 340.
                dev.read_termination = '\n'
                dev.write_termination = '\n'
                ls_idn = dev.query('*IDN?').strip()
                print(f"    Connected to: {ls_idn}")
                idn_norm = ls_idn.upper().replace(' ', '')
                if not any(tok.replace(' ', '') in idn_norm for tok in self.MODEL_TOKENS):
                    raise RuntimeError(
                        f"'{self.params['lakeshore_visa']}' answered "
                        f"'{ls_idn}', which is not a Lake Shore "
                        "Model 340. Refusing to send RANGE 0 to an unknown "
                        "instrument. Pick the right address.")
            except Exception:
                try:
                    dev.close()
                except Exception:
                    pass
                raise
            self.lakeshore = dev
            self.lakeshore_idn = ls_idn
            # No *RST: on a 340 that resets loop, setpoint and ramp.
            self.lakeshore.write('*CLS')
            time.sleep(0.2)
            if self.params.get('heater_off', True):
                self.lakeshore.write('RANGE 0')
                time.sleep(0.3)
                rng = self.get_heater_range()
                if rng != 0:
                    raise RuntimeError(
                        f"Sent RANGE 0 but RANGE? reads back {rng}. Heater "
                        "is NOT off. Check the front panel (Remote/Local) "
                        "and try again.")
                print("  Lakeshore 340 heater turned OFF (RANGE 0 sent, RANGE? = 0).")
            else:
                rng = self.get_heater_range()
                print(f"  Lakeshore 340 heater left as found: RANGE? = {rng} "
                      f"({'off' if rng == 0 else 'ON'}).")
            print("  Lakeshore 340 connection is passive from here on: queries only.")

            print("--- [Backend] Instrument Initialization Complete ---")
        except pyvisa.errors.VisaIOError as e:
            print(f"  ERROR: Could not connect/configure an instrument. {e}")
            raise e

    def is_model_340(self):
        idn = self.lakeshore_idn.upper().replace(' ', '')
        return any(tok.replace(' ', '') in idn for tok in self.MODEL_TOKENS)

    def get_heater_range(self):
        """RANGE? -> 0 (off) .. 5.  No output argument on a 340."""
        return int(float(self.lakeshore.query('RANGE?').strip()))

    def _read_voltage(self):
        raw_data = self.keithley.query('SENSe:DATA:FRESh?')
        refuse_status_number(raw_data)
        data_points = raw_data.strip().split(',')
        voltage = float(data_points[0])
        if not (math.isfinite(voltage) and abs(voltage) < 9.9e37):
            voltage = float('nan')
        if getattr(self, 'limit_watch', None) is not None:
            self.limit_watch.after_reading(self.keithley, voltage)
        return voltage

    def get_measurement(self):
        """Performs a single measurement and returns all relevant data."""
        if not self.keithley or not self.lakeshore:
            raise ConnectionError("One or more instruments are not connected.")

        # Get data from Keithley
        voltage = self.meter.read(self._read_voltage) if self.meter else self._read_voltage()

        # Avoid division by zero if current is zero
        if self.params['apply_current'] != 0:
            resistance = voltage / self.params['apply_current']
        else:
            resistance = float('inf')

        # Get data from Lakeshore 340: kelvin reading plus RDGST? status
        # (printed 9-41) so an out-of-range 0.000 K is never taken as real.
        sensor = self.params.get('sensor', 'A')
        temp_str = self.lakeshore.query(f'KRDG? {sensor}').strip()
        temperature = float(temp_str)
        status = int(float(self.lakeshore.query(f'RDGST? {sensor}').strip()))

        return resistance, voltage, temperature, status

    def close_instruments(self):
        """Safely shuts down and disconnects from all instruments."""
        print("--- [Backend] Closing instrument connections. ---")
        self.shutdown_k6221()      # never raises: the other session still closes
        end_link(self.lakeshore)
        if self.lakeshore:
            try:
                # Heater state is not touched at close.
                self.lakeshore.close()
                print("  Lakeshore 340 connection closed (was in passive mode).")
            except pyvisa.errors.VisaIOError:
                pass
            finally:
                self.lakeshore = None


# -------------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -------------------------------------------------------------------------------
class MeasurementAppGUI(K6221GuiMixin):
    """The main GUI application class (Front End)."""
    PROGRAM_VERSION = "8.2"
    LOGO_SIZE = 110
    LOGO_FILE_PATH = _pica_logo_path()

    # --- Theming and Styling ---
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
    STOP_WAIT_S = 60.0

    def __init__(self, root):
        self.root = root
        self.root.title("K6221/2182 & L340: Delta Mode R-T (Passive Sensing)")
        self.root.geometry("1600x950")
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1300, 850)

        self.is_running = False
        self._stopping = False
        self._close_after_stop = False
        self.start_time = None
        self.backend = Combined_Backend()
        self.file_location_path = ""
        self.data_storage = {
            'time': [],
            'voltage': [],
            'resistance': [],
            'temperature': []}
        self.logo_image = None  # Attribute to hold the logo image reference
        self.data_queue = queue.Queue()
        self.stop_event = threading.Event()
        # Plot updates are decoupled from data acquisition: data callbacks
        # only set this flag; _refresh_plot redraws on a fixed cadence.
        self._plot_dirty = False
        self.visa_queue = queue.Queue()
        self.measurement_thread = None

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def setup_styles(self):
        """Configures ttk styles for the modern look."""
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
            background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT,
            font=self.FONT_BASE)
        style.configure(
            'TButton',
            font=self.FONT_BASE,
            padding=(
                10,
                9),
            foreground=self.CLR_TEXT_DARK,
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
        mpl.rcParams['font.family'] = 'Segoe UI'
        mpl.rcParams['font.size'] = self.FONT_SIZE_BASE
        mpl.rcParams['axes.titlesize'] = self.FONT_SIZE_BASE + 4
        mpl.rcParams['axes.labelsize'] = self.FONT_SIZE_BASE + 2

    LEFT_PANEL_WIDTH = 500  # default sash position so the left panel starts fully visible

    def create_widgets(self):
        """Lays out the main frames and populates them with widgets."""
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

        self.create_info_frame(scrollable_frame)
        self.create_input_frame(scrollable_frame)
        console_pane = self.create_console_frame(scrollable_frame)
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
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')
        Label(
            header_frame,
            text="K6221/2182 & L340: Delta Mode R-T (Passive Sensing)",
            bg=self.CLR_HEADER,
            fg=self.CLR_ACCENT_GOLD,
            font=font_title_main).pack(
            side='left',
            padx=20,
            pady=10)

        # --- Plotter Launch Button ---
        plotter_button = ttk.Button(
            header_frame,
            text="📈",
            command=launch_plotter_utility,
            width=3)
        plotter_button.pack(side='right', padx=10, pady=5)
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
            text=f"v{self.PROGRAM_VERSION}",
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
        self.root.after(50, lambda: self._load_logo(logo_canvas))
        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 1, 'bold')
        ttk.Label(
            frame,
            text="UGC-DAE Consortium for Scientific Research",
            font=institute_font).grid(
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
            font=institute_font).grid(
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

        details_text = ("Program Mode: R vs. T (Passive Sensing)\n"
                        "Instruments: Keithley 6221/2182, Lakeshore 340\n"
                        "Lakeshore: queries only, plus optional RANGE 0 at start\n"
                        "Measurement Range: 10 nΩ to 100 MΩ")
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
        """Loads the logo image after the main window is drawn."""
        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                              Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)  # Keep a reference
                canvas.create_image(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    image=self.logo_image)
            except Exception as e:
                self.log(f"ERROR: Failed to load logo. {e}")
                canvas.create_text(
                    self.LOGO_SIZE / 2,
                    self.LOGO_SIZE / 2,
                    text="LOGO\nERROR",
                    font=self.FONT_BASE,
                    fill=self.CLR_FG_LIGHT,
                    justify='center')
        else:
            canvas.create_text(
                self.LOGO_SIZE / 2,
                self.LOGO_SIZE / 2,
                text="LOGO\nMISSING",
                font=self.FONT_BASE,
                fill=self.CLR_FG_LIGHT,
                justify='center')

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

        Label(
            frame,
            text="Sample Name:").grid(
            row=0,
            column=0,
            columnspan=2,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Sample Name"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Sample Name"].grid(
            row=1, column=0, columnspan=2, padx=10, pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Apply Current (A):").grid(
            row=2,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Apply Current"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Apply Current"].grid(
            row=3, column=0, padx=(
                10, 5), pady=(
                0, 5), sticky='ew')
        self.entries["Apply Current"].insert(0, "1E-6")  # Default value

        Label(
            frame,
            text="Compliance Voltage (V):").grid(
            row=2,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.entries["Compliance Voltage"] = Entry(frame, font=self.FONT_BASE)
        self.entries["Compliance Voltage"].grid(
            row=3, column=1, padx=(
                5, 10), pady=(
                0, 5), sticky='ew')
        self.entries["Compliance Voltage"].insert(0, "10")  # Default value

        Label(
            frame,
            text="Keithley 6221 VISA:").grid(
            row=4,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.keithley_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.keithley_cb.grid(
            row=5, column=0, padx=(
                10, 5), pady=(
                0, 10), sticky='ew')

        Label(
            frame,
            text="Lakeshore 340 VISA:").grid(
            row=4,
            column=1,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.lakeshore_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly')
        self.lakeshore_cb.grid(
            row=5, column=1, padx=(
                5, 10), pady=(
                0, 10), sticky='ew')

        # --- Lake Shore 340 sensor input and heater-off option ---
        Label(
            frame,
            text="Lakeshore Sensor Input:").grid(
            row=6,
            column=0,
            padx=10,
            pady=pady_val,
            sticky='w')
        self.sensor_var = tk.StringVar(value='A')
        self.sensor_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            textvariable=self.sensor_var, values=['A', 'B', 'C', 'D'])
        # The mouse wheel would change B to C or D without a click.
        self.sensor_cb.bind('<MouseWheel>', lambda e: 'break')
        self.sensor_cb.grid(
            row=7, column=0, padx=(
                10, 5), pady=(
                0, 10), sticky='ew')
        # Heater-off at start. ON by default: a passive run is normally
        # started on a system that should be drifting freely, and the 340
        # keeps whatever heater range was last set through the keypad.
        self.heater_off_var = tk.BooleanVar(value=True)
        self.heater_off_cb = ttk.Checkbutton(
            frame,
            text="Turn heater OFF at start (RANGE 0)",
            variable=self.heater_off_var)
        self.heater_off_cb.grid(
            row=7, column=1, padx=(
                5, 10), pady=(
                0, 10), sticky='w')

        flt = ttk.LabelFrame(frame, text="Filter Settings (Checked Pre-Arm)")
        flt.grid(row=8, column=0, columnspan=2, padx=10, pady=(2, 4), sticky='ew')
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

        self.scan_button = ttk.Button(
            frame,
            text="Scan for Instruments",
            command=self.start_visa_scan)
        self.scan_button.grid(
            row=9,
            column=0,
            columnspan=2,
            padx=10,
            pady=4,
            sticky='ew')
        self.file_button = ttk.Button(
            frame,
            text="Browse Save Location...",
            command=self._browse_file_location)
        self.file_button.grid(
            row=10,
            column=0,
            columnspan=2,
            padx=10,
            pady=4,
            sticky='ew')
        self.start_button = ttk.Button(
            frame,
            text="Start Measurement",
            command=self.start_measurement,
            style='Start.TButton')
        self.start_button.grid(
            row=11, column=0, padx=(
                10, 5), pady=(
                10, 10), sticky='ew')
        self.stop_button = ttk.Button(
            frame,
            text="Stop",
            command=self.stop_measurement,
            style='Stop.TButton',
            state='disabled')
        self.stop_button.grid(
            row=11, column=1, padx=(
                5, 10), pady=(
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
        if not pyvisa:
            self.log("CRITICAL: PyVISA not found. Please run 'pip install pyvisa'.")
        if not PIL_AVAILABLE:
            self.log(
                "WARNING: Pillow not found. Logo will not display. Run 'pip install Pillow'.")
        if not os.path.exists(self.LOGO_FILE_PATH):
            self.log(
                f"WARNING: '{self.LOGO_FILE_PATH}' not found. Logo cannot be displayed.")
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
        self.figure = Figure(figsize=(8, 8), dpi=100,
                             facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        gs = gridspec.GridSpec(2, 2, figure=self.figure)
        self.ax_main = self.figure.add_subplot(gs[0, :])
        self.ax_sub1 = self.figure.add_subplot(gs[1, 0])
        self.ax_sub2 = self.figure.add_subplot(gs[1, 1])

        # Main Plot: Resistance vs Temperature
        self.line_main, = self.ax_main.plot([], [], color=self.CLR_ACCENT_RED, marker='o',
                                            markersize=3, linestyle='-')
        self.ax_main.set_title("Resistance vs. Temperature", fontweight='bold')
        self.ax_main.set_xlabel("Temperature (K)")
        self.ax_main.set_ylabel("Resistance (Ω)")
        self.ax_main.grid(True, which="both", linestyle='--', alpha=0.6)

        # Sub Plot 1: Voltage vs Temperature
        self.line_sub1, = self.ax_sub1.plot([], [], color=self.CLR_ACCENT_GOLD, marker='.',
                                            markersize=4, linestyle='-')
        self.ax_sub1.set_xlabel("Temperature (K)")
        self.ax_sub1.set_ylabel("Voltage (V)")
        self.ax_sub1.grid(True, linestyle='--', alpha=0.6)

        # Sub Plot 2: Temperature vs Time
        self.line_sub2, = self.ax_sub2.plot([], [], color=self.CLR_ACCENT_GREEN, marker='.',
                                            markersize=4, linestyle='-')
        self.ax_sub2.set_xlabel("Time (s)")
        self.ax_sub2.set_ylabel("Temperature (K)")
        self.ax_sub2.grid(True, linestyle='--', alpha=0.6)

        self.figure.tight_layout(pad=3.0)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        if threading.current_thread() is not threading.main_thread():
            root = getattr(self, 'root', None)
            if root is not None:
                try:
                    root.after(0, self._append_log_line, timestamp, message)
                except (tk.TclError, RuntimeError):
                    pass
            return
        self._append_log_line(timestamp, message)

    def _append_log_line(self, timestamp, message):
        try:
            self.console_widget.config(state='normal')
            self.console_widget.insert('end', f"[{timestamp}] {message}\n")
            self.console_widget.see('end')
            self.console_widget.config(state='disabled')
        except tk.TclError:
            pass

    def start_measurement(self):
        worker = getattr(self, 'measurement_thread', None)
        if getattr(self, '_stopping', False) or (
                worker is not None and worker.is_alive()):
            self.log("Previous run is still shutting down; please wait before starting again.")
            return
        try:
            params = {
                'sample_name': self.entries["Sample Name"].get(),
                'apply_current': float(
                    self.entries["Apply Current"].get()),
                'compliance_v': float(
                    self.entries["Compliance Voltage"].get()),
                'keithley_visa': self.keithley_cb.get(),
                'lakeshore_visa': self.lakeshore_cb.get()}
            if not all(params.values()) or not self.file_location_path:
                raise ValueError(
                    "All fields, VISA addresses, and a save location are required.")
            check_delta_current(params['apply_current'])
            if not (math.isfinite(params['compliance_v']) and 0.1 <= params['compliance_v'] <= 105.0):
                raise ValueError(
                    "Compliance Voltage must be a finite number between 0.1 and 105 V.")
            # Added after the all() check: a False checkbox is a valid value.
            params['sensor'] = self.sensor_var.get()
            params['heater_off'] = bool(self.heater_off_var.get())
            params['check_filters'] = True
            params['enable_2182_analog_filter'] = (
                bool(self.filter_2182_analog_var.get())
                if hasattr(self, 'filter_2182_analog_var') else False
            )
            params['enable_2182_digital_filter'] = (
                bool(self.filter_2182_digital_var.get())
                if hasattr(self, 'filter_2182_digital_var') else True
            )
            params['enable_6221_avg_filter'] = (
                bool(self.filter_6221_avg_var.get())
                if hasattr(self, 'filter_6221_avg_var') else False
            )
            params['log_fn'] = self.log

            self.backend.initialize_instruments(params)
            self.show_k6221_state()     # connected and cleared: strip goes
            self.log(f"Lakeshore 340: {self.backend.lakeshore_idn}")
            if params['heater_off']:
                self.log("Lakeshore 340 heater turned OFF (RANGE 0 sent, RANGE? = 0).")
            else:
                self.log("Lakeshore 340 heater left as found (checkbox off).")
            self.log(
                f"Backend initialized for sample: {params['sample_name']} "
                f"(Lakeshore input {params['sensor']})")

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_name = f"{params['sample_name']}_{ts}_Delta_passive.dat"
            self.data_filepath = os.path.join(
                self.file_location_path, file_name)

            with open(self.data_filepath, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                filter_hdr = format_filter_header(
                    enable_2182_analog_filter=params['enable_2182_analog_filter'],
                    enable_2182_digital_filter=params['enable_2182_digital_filter'],
                    enable_6221_avg_filter=params['enable_6221_avg_filter'],
                    results=getattr(self.backend, 'last_filter_results', None),
                )
                writer.writerow([f"# Sample: {params['sample_name']}",
                                 f"Applied Current: {params['apply_current']:.4e} A",
                                 filter_hdr])
                writer.writerow([f"# Lakeshore 340: {self.backend.lakeshore_idn}",
                                 f"Sensor input: {params['sensor']}",
                                 f"Heater at start: "
                                 f"{'turned off' if params['heater_off'] else 'unchanged'}"])
                writer.writerow(["Timestamp",
                                 "Elapsed Time (s)",
                                 "Temperature (K)",
                                 "Voltage (V)",
                                 "Resistance (Ohm)",
                                 "LS340 Reading Status"])
                f.flush()
                os.fsync(f.fileno())

            self.log(
                f"Output file created: {os.path.basename(self.data_filepath)}")
            # issue #53 H (v8.2): every Start gets a fresh queue and run id.
            # After Stop the previous worker still puts its end-of-run None
            # on the queue, when nothing drains it any more; on the next
            # Start that stale None made _process_data_queue return without
            # rescheduling, so no point of the new run reached the plot.
            # The run id also makes a run-1 worker still in its 1 s sleep
            # exit instead of measuring alongside the new one.
            self._run_id = getattr(self, '_run_id', 0) + 1
            self.data_queue = queue.Queue()
            if getattr(self, 'stop_event', None) is None:
                self.stop_event = threading.Event()
            self.stop_event.clear()
            self.is_running = True
            self.start_time = time.time()
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
                _cb = getattr(self, _cb_name, None)
                if _cb is not None:
                    _cb.config(state='disabled')
            self.sensor_cb.config(state='disabled')
            self.heater_off_cb.config(state='disabled')
            for key in self.data_storage:
                self.data_storage[key].clear()
            for line in [self.line_main, self.line_sub1, self.line_sub2]:
                line.set_data([], [])
            for ax in (self.ax_main, self.ax_sub1, self.ax_sub2):
                ax.relim()
                ax.autoscale_view()
            self.ax_main.set_title(
                f"Sample: {params['sample_name']} | I = {params['apply_current']:.2e} A",
                fontweight='bold')

            self._plot_dirty = False
            self.canvas.draw_idle()

            self.log("Measurement loop started.")

            # Start the worker thread, the queue processor and the plot timer
            self.measurement_thread = threading.Thread(
                target=self._measurement_worker,
                args=(self._run_id, self.data_queue), daemon=True)
            self.measurement_thread.start()
            self.root.after(100, self._process_data_queue)
            self.root.after(250, self._refresh_plot)

        except Exception as e:
            self.log(f"ERROR during startup: {traceback.format_exc()}")
            # Before the dialog, which blocks with the current still on.
            if self.backend:
                self.backend.close_instruments()
                self.show_k6221_state()
            messagebox.showerror(
                "Initialization Error",
                f"Could not start measurement.\n{e}")

    def stop_measurement(self, runtime_error=None):
        if getattr(self, '_stopping', False) or not self.is_running:
            return
        self._stopping = True
        self._pending_runtime_error = runtime_error
        self.is_running = False
        stop_ev = getattr(self, 'stop_event', None)
        if stop_ev is not None:
            stop_ev.set()
        if runtime_error is None:
            self.log("Measurement loop stopped by user.")
        self.stop_button.config(state='disabled')
        # Wait for an in-progress VISA read (up to 25 s) without freezing Tk,
        # so close_instruments() never races an active worker on the same session.
        self._stop_deadline = time.time() + self.STOP_WAIT_S
        self._poll_worker_stopped()

    def _poll_worker_stopped(self):
        worker = getattr(self, 'measurement_thread', None)
        if (
            worker is not None
            and worker.is_alive()
            and time.time() < self._stop_deadline
        ):
            self.root.after(200, self._poll_worker_stopped)
            return
        if worker is not None and worker.is_alive():
            self.log(f"WARNING: worker did not exit in {self.STOP_WAIT_S:g} s; "
                     "marking K6221 state unconfirmed.")
        self._finalize_stop()

    # LOCKED-FILE-1 (23 Dec 2026): a data file that is open in Excel must not
    # end the run. Its rows are held here and written as soon as it is free.
    def _write_row(self, cells):
        """Append one row and any that were held back. None: only retry."""
        rows = self.__dict__.setdefault('_pending_rows', [])
        if cells is not None:
            rows.append(cells)
        try:
            with open(self.data_filepath, 'a', newline='', encoding='utf-8') as f:
                csv.writer(f).writerows(rows)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass      # already written: keeping it would write it twice
        except OSError as e:
            if not getattr(self, '_write_error_logged', False):
                self._write_error_logged = True
                self.log(f"WARN: CSV write failed: {e}. Rows are kept and "
                         "written as soon as the file can be opened.")
            return
        rows.clear()
        if getattr(self, '_write_error_logged', False):
            self._write_error_logged = False
            self.log("Data file can be written again; no rows were lost.")

    def _rescue_pending_rows(self):
        """At Stop: if the file is still locked, keep its rows beside it."""
        if self.__dict__.get('_pending_rows'):
            self._write_row(None)
        rows, self._pending_rows = self.__dict__.get('_pending_rows', []), []
        self._write_error_logged = False
        if not rows:
            return
        stem, ext = os.path.splitext(self.data_filepath)
        rescue = f"{stem}_RESCUED_{datetime.now():%Y%m%d_%H%M%S}{ext}"
        try:
            with open(rescue, 'w', newline='', encoding='utf-8') as f:
                csv.writer(f).writerows(rows)
            self.log(f"WARN: data file still locked. Its last {len(rows)} "
                     f"row(s) are in {os.path.basename(rescue)}.")
        except OSError as e:
            self.log(f"WARN: {len(rows)} row(s) could not be written: {e}")

    def _finalize_stop(self):
        # Final flush: is_running is already False, so this won't
        # reschedule the timer.
        self._refresh_plot()
        self.canvas.draw_idle()
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        for _cb_name in ('filter_2182_analog_cb', 'filter_2182_digital_cb', 'filter_6221_avg_cb'):
            _cb = getattr(self, _cb_name, None)
            if _cb is not None:
                _cb.config(state='normal')
        self.sensor_cb.config(state='readonly')
        self.heater_off_cb.config(state='normal')
        worker = getattr(self, 'measurement_thread', None)
        if worker is not None and worker.is_alive():
            # Do not touch the PyVISA session while the worker is still blocked
            # inside a read; mark the 6221 state unconfirmed instead.
            self.backend.k6221_status = "not_confirmed"
            self.backend.k6221_problems = ["the worker thread is still busy"]
        else:
            self.backend.close_instruments()
        self._rescue_pending_rows()
        self._stopping = False
        runtime_err = getattr(self, '_pending_runtime_error', None)
        self._pending_runtime_error = None
        if getattr(self, '_close_after_stop', False):
            self._close_after_stop = False
            self.show_k6221_state()
            self.warn_k6221_on_close()
            self.root.destroy()
            return
        if self.show_k6221_state():
            msg = (f"A critical error occurred in the measurement thread.\n\n{K6221_ON_HELP}"
                   if runtime_err is not None else K6221_ON_HELP)
            messagebox.showwarning(K6221_ON_TITLE, msg)
        elif runtime_err is not None:
            self.log("Instrument connections closed. "
                     "Lakeshore heater state was not touched at stop.")
            messagebox.showerror(
                "Runtime Error",
                "A critical error occurred in the measurement thread.")
        else:
            self.log("Instrument connections closed. "
                     "Lakeshore heater state was not touched at stop.")
            messagebox.showinfo(
                "Info", "Measurement stopped and instruments disconnected.")

    def _arm_link(self, stop_ev, stopped, q):
        """LINK-RETRY-1: from here on a lost link is waited for until Stop."""
        b = self.backend
        b.meter = MeterRetry("K6221 (Delta)", self.log, idle_s=0.5, check=lambda: source_is_on(
            b.keithley.query, "K6221", "SOUR:DELT:ARM?"))
        cfg = getattr(b, 'params', None) or {}
        b.limit_watch = K6221LimitWatch(self.log, cfg.get('apply_current'), cfg.get('compliance_v'))
        if getattr(b, 'lakeshore', None) is None:
            return None
        b.lakeshore = arm_link(b.lakeshore, "Lake Shore 340", stopped, True, self.log,
                               b.meter.recheck, (getattr(b, 'params', None) or {}).get('lakeshore_visa', ''))
        return b.lakeshore

    def _measurement_worker(self, run_id=None, data_queue=None):
        """Worker thread to perform measurements and put data into a queue.

        run_id / data_queue are the ones of the Start that made this
        thread (issue #53 H): it only ever writes to its own run's queue
        and stops as soon as a newer Start has begun."""
        q = data_queue if data_queue is not None else self.data_queue
        stop_ev = getattr(self, 'stop_event', None)

        def stopped():
            return (not self.is_running or (stop_ev is not None and stop_ev.is_set())
                    or (run_id is not None and run_id != getattr(self, '_run_id', None)))

        link = self._arm_link(stop_ev, stopped, q)
        while self.is_running and (
                run_id is None or run_id == getattr(self, '_run_id', None)):
            try:
                gaps = gaps_of(link)
                res, volt, temp, status = self.backend.get_measurement()
                if gaps_of(link) != gaps:
                    continue      # an outage in the middle: T and R do not belong together
                elapsed = time.time() - self.start_time
                # Put the acquired data into the queue for the main thread
                q.put((res, volt, temp, status, elapsed))
                if stop_ev is not None:
                    if stop_ev.wait(1):
                        break
                else:
                    time.sleep(1)  # Control the measurement frequency
            except LinkDown:
                break             # Stop during an outage
            except Exception as e:
                # If an error occurs, put it in the queue to be handled by the
                # main thread
                q.put(e)
                break
        if not self.is_running:
            # Signal that the thread is done
            q.put(None)

    def _process_data_queue(self):
        """Processes data from the queue. Refactored to reduce complexity."""
        try:
            while not self.data_queue.empty():
                data = self.data_queue.get_nowait()
                if isinstance(data, Exception):
                    # Format the exception the worker sent. format_exc() here only
                    # ever printed "NoneType: None" (fixed 15 Dec 2026).
                    self.log("RUNTIME ERROR in worker thread:\n" + "".join(
                        traceback.format_exception(
                            type(data), data, data.__traceback__)))
                    # Defer the error dialog to _finalize_stop so a Win32 modal
                    # box never freezes root.after() before the 6221 shuts down.
                    self.stop_measurement(runtime_error=data)
                    return  # Stop processing
                if data is None:  # Sentinel value: end of a run
                    # issue #53 H: skip it, never return here -- a return
                    # skipped the reschedule below and froze the pump.
                    continue

                # Unpack and save data
                try:
                    self._handle_new_data_point(data)
                except Exception:
                    # One bad point must not stop the pump: the window would
                    # look alive and save nothing more.
                    self.log("GUI ERROR (non-fatal, run continues): "
                             f"{traceback.format_exc()}")

        except queue.Empty:
            pass

        # Schedule the next check if the measurement is still running
        if self.is_running:
            self.root.after(100, self._process_data_queue)

    def _handle_new_data_point(self, data):
        """Helper: Unpacks, logs, and saves a single data point."""
        res, volt, temp, status, elapsed = data
        status_text = describe_reading_status(status)
        if status_text:
            self.log(f"T: {temp:.3f} K | R: {res:.4e} Ω | V: {volt:.4e} V"
                     f"   [RDGST {status}: {status_text}]")
        else:
            self.log(f"T: {temp:.3f} K | R: {res:.4e} Ω | V: {volt:.4e} V")
        self._write_row([datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                         f"{elapsed:.2f}", f"{temp:.4f}", f"{volt:.6e}", f"{res:.6e}",
                         status])

        self.data_storage['time'].append(elapsed)
        self.data_storage['temperature'].append(temp)
        self.data_storage['voltage'].append(volt)
        self.data_storage['resistance'].append(res)
        self._plot_dirty = True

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
            self._autoscale_axis(self.ax_main, x=temps, y=res)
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
            self.log("ERROR: PyVISA is not installed.")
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
                # Auto-select common addresses. Nothing is probed. The
                # lab's 340 is at address 19 (3 Sep 2026); 12 and 15 are
                # never auto-picked because other instruments live there.
                for res in result:
                    if _is_gpib_address(res, LAKESHORE340_ADDRESS_HINT):
                        self.lakeshore_cb.set(res)
                    if _is_gpib_address(res, "::13::"):
                        self.keithley_cb.set(res)
            else:
                self.log("No VISA instruments found.")

            self.scan_button.config(state='normal')

        except queue.Empty:
            # If the queue is empty, it means the worker is still running.
            self.root.after(100, self._process_visa_queue)

    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.log(f"Save location set to: {path}")

    def _on_closing(self):
        if self.is_running:
            if messagebox.askyesno("Exit",
                                   "Measurement is running. Stop and exit?"):
                self._close_after_stop = True
                self.stop_measurement()
        elif getattr(self, '_stopping', False):
            self._close_after_stop = True
        else:
            self.warn_k6221_on_close()
            self.root.destroy()


def main():
    root = tk.Tk()
    MeasurementAppGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
