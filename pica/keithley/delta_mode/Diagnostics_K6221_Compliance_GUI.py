#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Module: Diagnostics_K6221_Compliance_GUI.py
Purpose: Safe, standalone SCPI compliance and filter diagnostic console for the
         Keithley Model 6221 AC/DC Current Source (and linked 2182/2182A).

         Answers bench questions directly on real hardware:
         1. Does the Keithley 6221 accept the undocumented legacy command
            `SOUR:DELT:PROT <V>` (sent by PICA's Delta modules before 23 Dec 2026),
            or does it only accept the manual-documented `SOUR:CURR:COMP <V>`?
         2. Are the Keithley 2182/2182A Analog Filter (`LPAS`) and Digital
            Filter (`DFIL`) RS-232 passthrough commands accepted and echoed?
         3. Is the Keithley 6221 Averaging Filter (`SENS1:AVER:STAT`) accepted
            and echoed (plus read-only TCON / COUN / WIND config)?

         Also lets the operator record whether the 6221 front panel showed
         an error after each command, updating a structured, copy-pasteable
         JSON report live.

MANUAL CONTEXT (Keithley Model 6220/6221 Reference Manual, 622x-901-01 Rev. C):
  - `SOUR:DELT:PROT` does NOT appear anywhere in the manual.
  - Voltage compliance is documented as `[SOURce[1]]:CURRent:COMPliance <NRf>`
    (0.1 to 105 V, default 10 V; query `:COMPliance?`), Table 3-2 (p. 3-17)
    and Table 14-6 (p. 14-8).
  - Under `:DELta`, the documented compliance-related command is
    `:CABort <b>` (Compliance Abort, ON/OFF, default OFF), Table 5-3 (p. 5-31)
    and Table 14-6 (p. 14-9 to 14-10).
  - 6221 RS-232 serial passthrough uses `SYST:COMM:SER:SEND "<cmd>"` and
    `SYST:COMM:SER:ENT?` when `SOUR:DELT:NVPR?` replies `1`.

SAFETY:
  - Output is NEVER turned ON.
  - Every command passes through `assert_safe_command()` before touching VISA.
  - Forbidden commands include `OUTP ON`, `INIT`, `INIT:IMM`, `SOUR:DELT:ARM`,
    `SOUR:SWE:ARM`, `SOUR:PDEL:ARM`, `SOUR:DCON:ARM`, and `*RST`.
  - Allowed writes are strictly limited to `SOUR:DELT:PROT <V>`,
    `SOUR:CURR:COMP <V>` (0.1 to 105 V), `OUTP OFF`,
    `SENS1:AVER:STAT ON|OFF`, and exact allowlisted 2182 filter passthrough
    payloads (`:SENS:VOLT:CHAN1:LPAS?`, `:SENS:VOLT:CHAN1:LPAS ON|OFF`,
    `:SENS:VOLT:CHAN1:DFIL?`, `:SENS:VOLT:CHAN1:DFIL ON|OFF`).
  - Original compliance and filter states read at baseline are restored at
    the end of the run.
  - Existing measurement modules are untouched; this tool is 100% standalone.
"""

import json
import math
import os
import queue
import re
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, scrolledtext, ttk

try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False


# ===============================================================================
# CONSTANTS & SAFETY POLICY
# ===============================================================================

PROGRAM_NAME = "Keithley 6221 Compliance & Filter Diagnostics"
PROGRAM_VERSION = "1.1"

DEFAULT_VISA_TIMEOUT_MS = 5000
DEFAULT_COMMAND_DELAY_S = 0.25
DEFAULT_SER_WAIT_S = 0.20
MAX_ERROR_DRAIN = 50
MIN_COMPLIANCE_V = 0.1
MAX_COMPLIANCE_V = 105.0
COMP_MATCH_TOL_V = 0.05

# Exact set of read-only queries allowed on the bus.
ALLOWED_QUERIES = frozenset({
    "*IDN?",
    "OUTP?",
    "OUTP:STAT?",
    "SOUR:CURR:COMP?",
    "SOUR:DELT:PROT?",
    "SOUR:DELT:ARM?",
    "SOUR:DELT:CAB?",
    "SOUR:DELT:NVPR?",
    "SYST:COMM:SER:ENT?",
    "SENS1:AVER:STAT?",
    "SENS1:AVER:TCON?",
    "SENS1:AVER:COUN?",
    "SENS1:AVER:WIND?",
    ":SYST:ERR?",
    "SYST:ERR?",
})

# Allowed write prefixes for compliance probing (numeric value validated).
_ALLOWED_COMP_WRITE_RE = re.compile(
    r"^(?:SOUR:DELT:PROT|SOUR:CURR:COMP)\s+"
    r"([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)$",
    re.IGNORECASE,
)

# Strict allowlist of 2182/2182A filter commands permitted over 6221 RS-232 passthrough.
ALLOWED_SER_SEND_PAYLOADS = frozenset({
    ":SENS:VOLT:CHAN1:LPAS?",
    ":SENS:VOLT:CHAN1:LPAS ON",
    ":SENS:VOLT:CHAN1:LPAS OFF",
    ":SENS:VOLT:CHAN1:DFIL?",
    ":SENS:VOLT:CHAN1:DFIL ON",
    ":SENS:VOLT:CHAN1:DFIL OFF",
})

_ALLOWED_SER_SEND_RE = re.compile(
    r'^SYST:COMM:SER:SEND\s+"([^"]+)"$',
    re.IGNORECASE,
)

# Exact safe non-parameterized writes allowed.
_ALLOWED_FIXED_WRITES = frozenset({
    "OUTP OFF",
    "OUTP:STAT OFF",
    "SENS1:AVER:STAT ON",
    "SENS1:AVER:STAT OFF",
})

# Defense-in-depth denylist checked before any allowlist match.
FORBIDDEN_COMMAND_PATTERNS = (
    re.compile(r"\bOUTP(?:UT)?(?::STAT(?:E)?)?\s+(?:ON|1)\b", re.IGNORECASE),
    re.compile(r"\bINIT(?::IMM(?:EDIATE)?)?\b", re.IGNORECASE),
    re.compile(r":ARM\b(?!\?)", re.IGNORECASE),
    re.compile(r"\*RST\b", re.IGNORECASE),
    re.compile(r"\bSOUR:CURR(?::LEV(?:EL)?)?(?::IMM(?:EDIATE)?)?(?::AMPL(?:ITUDE)?)?\s+", re.IGNORECASE),
    re.compile(r"\bSOUR:DELT:(?:HIGH|LOW)\s+", re.IGNORECASE),
    re.compile(r"\bCAL:PROT\b", re.IGNORECASE),
)

_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


class UnsafeCommandError(ValueError):
    """Raised when a command violates this diagnostic tool's safety policy."""


def _normalize_command(command: str) -> str:
    return " ".join(str(command or "").strip().split())


def assert_safe_command(command: str, is_query: bool) -> str:
    """Validate that a SCPI command is safe before it reaches the VISA bus.

    Returns the normalized command string, or raises UnsafeCommandError.
    """
    cmd = _normalize_command(command)
    if not cmd:
        raise UnsafeCommandError("Refused empty SCPI command.")
    if ";" in cmd:
        raise UnsafeCommandError(f"Refused compound SCPI command: {cmd!r}")

    for pattern in FORBIDDEN_COMMAND_PATTERNS:
        if pattern.search(cmd):
            raise UnsafeCommandError(
                f"Refused forbidden output/arm/reset command: {cmd!r}"
            )

    if is_query:
        if cmd.upper() not in ALLOWED_QUERIES:
            raise UnsafeCommandError(
                f"Query not in allowed read-only list: {cmd!r}"
            )
        return cmd

    if cmd.upper() in _ALLOWED_FIXED_WRITES:
        return cmd

    ser_match = _ALLOWED_SER_SEND_RE.match(cmd)
    if ser_match:
        payload = _normalize_command(ser_match.group(1)).upper()
        if payload not in ALLOWED_SER_SEND_PAYLOADS:
            raise UnsafeCommandError(
                f"RS-232 passthrough payload not in allowed filter list: {payload!r}"
            )
        return f'SYST:COMM:SER:SEND "{payload}"'

    match = _ALLOWED_COMP_WRITE_RE.match(cmd)
    if match:
        value = float(match.group(1))
        if not math.isfinite(value) or not (MIN_COMPLIANCE_V <= value <= MAX_COMPLIANCE_V):
            raise UnsafeCommandError(
                f"Compliance value {value!r} V out of safe range "
                f"[{MIN_COMPLIANCE_V}, {MAX_COMPLIANCE_V}] V for {cmd!r}."
            )
        return cmd

    raise UnsafeCommandError(f"Write not in allowed safety list: {cmd!r}")


def validate_keithley_6221_idn(idn: str) -> None:
    """Ensure the connected instrument identifies as a Keithley Model 6221."""
    if "6221" not in str(idn or "").upper():
        raise RuntimeError(
            f"Connected instrument '{idn}' does not identify as a Keithley 6221. "
            "Refusing to run compliance write probes."
        )


def parse_float_reply(raw):
    """Extract a float from a SCPI reply, returning None if unparseable."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    try:
        val = float(text)
        return val if math.isfinite(val) else None
    except ValueError:
        match = _NUMBER_RE.match(text)
        if not match:
            return None
        try:
            val = float(match.group(0))
            return val if math.isfinite(val) else None
        except ValueError:
            return None


def format_compliance_value(value: float) -> str:
    """Format a compliance voltage cleanly for SCPI writes."""
    if not math.isfinite(value):
        raise ValueError(f"Non-finite compliance value: {value!r}")
    return f"{value:g}"


def is_no_error_reply(reply: str) -> bool:
    """True if a `:SYST:ERR?` reply indicates an empty error queue."""
    text = str(reply if reply is not None else "").strip()
    if not text:
        return True
    code_part = text.split(",", 1)[0].strip()
    try:
        if int(float(code_part)) == 0:
            return True
    except ValueError:
        pass
    return "no error" in text.lower()


def is_output_on_reply(reply: str) -> bool:
    """True if an `OUTP?` reply indicates output is ON."""
    text = str(reply if reply is not None else "").strip().upper()
    return text in ("1", "ON")


def parse_bool_state(raw):
    """Parse a SCPI boolean reply ('0'/'1'/'OFF'/'ON') -> False/True/None."""
    text = str(raw if raw is not None else "").strip().upper()
    if not text:
        return None
    if text in ("1", "ON", "+1"):
        return True
    if text in ("0", "OFF", "+0"):
        return False
    try:
        num = float(text)
        if num == 1.0:
            return True
        if num == 0.0:
            return False
    except ValueError:
        pass
    return None


def bool_to_scpi(state: bool) -> str:
    return "ON" if state else "OFF"


def build_probe_plan(restore_value=None):
    """Return the ordered list of safe SCPI compliance & filter diagnostic steps."""
    plan = [
        {
            "id": "output_check",
            "label": "Verify output is OFF",
            "action": "query",
            "command": "OUTP?",
            "description": "Confirm current source output is OFF before probing.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "baseline_comp",
            "label": "Read baseline compliance",
            "action": "query",
            "command": "SOUR:CURR:COMP?",
            "description": "Read documented compliance setting to restore afterwards.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "baseline_delt_arm",
            "label": "Query Delta arm state",
            "action": "query",
            "command": "SOUR:DELT:ARM?",
            "description": "Read-only check whether Delta Mode is currently armed.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "baseline_delt_cab",
            "label": "Query Delta compliance abort",
            "action": "query",
            "command": "SOUR:DELT:CAB?",
            "description": "Read-only check of documented SOUR:DELT:CAB? state.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "write_delt_prot_10",
            "label": "Test SOUR:DELT:PROT 10",
            "action": "write",
            "command": "SOUR:DELT:PROT 10",
            "description": "Send legacy undocumented Delta compliance command (10 V).",
            "verify_comp": True,
            "drain_errors": True,
            "expected_v": 10.0,
        },
        {
            "id": "query_delt_prot",
            "label": "Test SOUR:DELT:PROT?",
            "action": "query",
            "command": "SOUR:DELT:PROT?",
            "description": "Check if SOUR:DELT:PROT? is accepted as a query.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "write_curr_comp_10",
            "label": "Test SOUR:CURR:COMP 10",
            "action": "write",
            "command": "SOUR:CURR:COMP 10",
            "description": "Send manual-documented compliance command (10 V).",
            "verify_comp": True,
            "drain_errors": True,
            "expected_v": 10.0,
        },
        {
            "id": "write_curr_comp_5",
            "label": "Test SOUR:CURR:COMP 5",
            "action": "write",
            "command": "SOUR:CURR:COMP 5",
            "description": "Set a distinct compliance value (5 V) to verify write effect.",
            "verify_comp": True,
            "drain_errors": True,
            "expected_v": 5.0,
        },
        {
            "id": "write_delt_prot_7",
            "label": "Test SOUR:DELT:PROT 7 (from 5 V)",
            "action": "write",
            "command": "SOUR:DELT:PROT 7",
            "description": "Send SOUR:DELT:PROT 7 while COMP is 5 V to test if PROT changes COMP.",
            "verify_comp": True,
            "drain_errors": True,
            "expected_v": 7.0,
        },
        {
            "id": "restore_comp",
            "label": "Restore original compliance",
            "action": "write",
            "command": (
                f"SOUR:CURR:COMP {format_compliance_value(restore_value)}"
                if restore_value is not None
                else None
            ),
            "description": "Restore the baseline compliance voltage via SOUR:CURR:COMP.",
            "verify_comp": True,
            "drain_errors": True,
            "expected_v": restore_value,
        },
        # --- Filter validity & round-trip probes (2182 via RS-232 + 6221 direct) ---
        {
            "id": "k2182_nvpr_check",
            "label": "Check 2182 link (NVPR?)",
            "action": "query",
            "command": "SOUR:DELT:NVPR?",
            "description": "Verify whether a 2182/2182A is present on the 6221 RS-232 link.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_lpas_baseline",
            "label": "2182 Analog Filter (LPAS) baseline",
            "action": "ser_query",
            "command": 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS?"',
            "ser_payload": ":SENS:VOLT:CHAN1:LPAS?",
            "description": "Query baseline 2182/2182A analog low-pass filter state.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_lpas_on",
            "label": "2182 Analog Filter (LPAS) -> ON",
            "action": "ser_write",
            "command": 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS ON"',
            "ser_payload": ":SENS:VOLT:CHAN1:LPAS ON",
            "verify_ser_query": ":SENS:VOLT:CHAN1:LPAS?",
            "expected_state": True,
            "description": "Enable 2182 analog filter and read back via RS-232.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_lpas_off",
            "label": "2182 Analog Filter (LPAS) -> OFF",
            "action": "ser_write",
            "command": 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:LPAS OFF"',
            "ser_payload": ":SENS:VOLT:CHAN1:LPAS OFF",
            "verify_ser_query": ":SENS:VOLT:CHAN1:LPAS?",
            "expected_state": False,
            "description": "Disable 2182 analog filter and read back via RS-232.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_lpas_restore",
            "label": "2182 Analog Filter (LPAS) restore",
            "action": "ser_write",
            "command": None,
            "ser_payload": None,
            "verify_ser_query": ":SENS:VOLT:CHAN1:LPAS?",
            "description": "Restore original 2182 analog filter state.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_dfil_baseline",
            "label": "2182 Digital Filter (DFIL) baseline",
            "action": "ser_query",
            "command": 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL?"',
            "ser_payload": ":SENS:VOLT:CHAN1:DFIL?",
            "description": "Query baseline 2182/2182A digital filter state.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_dfil_on",
            "label": "2182 Digital Filter (DFIL) -> ON",
            "action": "ser_write",
            "command": 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL ON"',
            "ser_payload": ":SENS:VOLT:CHAN1:DFIL ON",
            "verify_ser_query": ":SENS:VOLT:CHAN1:DFIL?",
            "expected_state": True,
            "description": "Enable 2182 digital filter and read back via RS-232.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_dfil_off",
            "label": "2182 Digital Filter (DFIL) -> OFF",
            "action": "ser_write",
            "command": 'SYST:COMM:SER:SEND ":SENS:VOLT:CHAN1:DFIL OFF"',
            "ser_payload": ":SENS:VOLT:CHAN1:DFIL OFF",
            "verify_ser_query": ":SENS:VOLT:CHAN1:DFIL?",
            "expected_state": False,
            "description": "Disable 2182 digital filter and read back via RS-232.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k2182_dfil_restore",
            "label": "2182 Digital Filter (DFIL) restore",
            "action": "ser_write",
            "command": None,
            "ser_payload": None,
            "verify_ser_query": ":SENS:VOLT:CHAN1:DFIL?",
            "description": "Restore original 2182 digital filter state.",
            "requires_nvpr": True,
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k6221_aver_baseline",
            "label": "6221 Avg Filter (STAT?) baseline",
            "action": "query",
            "command": "SENS1:AVER:STAT?",
            "description": "Query baseline 6221 averaging filter state.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k6221_aver_tcon",
            "label": "6221 Avg Filter type (TCON?)",
            "action": "query",
            "command": "SENS1:AVER:TCON?",
            "description": "Read-only query of 6221 averaging filter type (MOV/REP).",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k6221_aver_coun",
            "label": "6221 Avg Filter count (COUN?)",
            "action": "query",
            "command": "SENS1:AVER:COUN?",
            "description": "Read-only query of 6221 averaging filter count.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k6221_aver_wind",
            "label": "6221 Avg Filter window (WIND?)",
            "action": "query",
            "command": "SENS1:AVER:WIND?",
            "description": "Read-only query of 6221 averaging filter window (%).",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k6221_aver_on",
            "label": "6221 Avg Filter -> ON",
            "action": "write",
            "command": "SENS1:AVER:STAT ON",
            "verify_query": "SENS1:AVER:STAT?",
            "expected_state": True,
            "description": "Enable 6221 averaging filter and read back.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k6221_aver_off",
            "label": "6221 Avg Filter -> OFF",
            "action": "write",
            "command": "SENS1:AVER:STAT OFF",
            "verify_query": "SENS1:AVER:STAT?",
            "expected_state": False,
            "description": "Disable 6221 averaging filter and read back.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "k6221_aver_restore",
            "label": "6221 Avg Filter restore",
            "action": "write",
            "command": None,
            "verify_query": "SENS1:AVER:STAT?",
            "description": "Restore original 6221 averaging filter state.",
            "verify_comp": False,
            "drain_errors": True,
        },
        {
            "id": "final_output_check",
            "label": "Confirm output stayed OFF",
            "action": "query",
            "command": "OUTP?",
            "description": "Confirm output is still OFF at the end of diagnostics.",
            "verify_comp": False,
            "drain_errors": True,
        },
    ]
    return plan


# ===============================================================================
# SAFE VISA SESSION & DIAGNOSTIC RUNNER (NO TKINTER DEPENDENCIES)
# ===============================================================================

class SafeKeithley6221Session:
    """Thin safety wrapper around a PyVISA resource for the Keithley 6221.

    All writes and queries pass through `assert_safe_command()`. Output-on,
    arm, initiate, and reset commands cannot reach the underlying resource.
    """

    def __init__(self, instrument, command_delay_s=DEFAULT_COMMAND_DELAY_S, ser_wait_s=None):
        self.instrument = instrument
        self.command_delay_s = max(0.0, float(command_delay_s))
        if ser_wait_s is None:
            self.ser_wait_s = DEFAULT_SER_WAIT_S if self.command_delay_s > 0 else 0.0
        else:
            self.ser_wait_s = max(0.0, float(ser_wait_s))
        self.sent_commands = []

    def query(self, command: str) -> str:
        safe_cmd = assert_safe_command(command, is_query=True)
        self.sent_commands.append(("query", safe_cmd))
        reply = self.instrument.query(safe_cmd)
        if self.command_delay_s:
            time.sleep(self.command_delay_s)
        return str(reply).strip()

    def write(self, command: str) -> None:
        safe_cmd = assert_safe_command(command, is_query=False)
        self.sent_commands.append(("write", safe_cmd))
        self.instrument.write(safe_cmd)
        if self.command_delay_s:
            time.sleep(self.command_delay_s)

    def ser_query(self, payload: str, max_polls: int = 3) -> str:
        """Send an allowlisted 2182 query over 6221 RS-232 passthrough and read reply."""
        # Best-effort single drain of any stale buffered RS-232 reply before SEND.
        try:
            self.query("SYST:COMM:SER:ENT?")
        except Exception:
            pass
        cmd = f'SYST:COMM:SER:SEND "{payload}"'
        self.write(cmd)
        if self.ser_wait_s:
            time.sleep(self.ser_wait_s)
        reply = ""
        for attempt in range(max(1, int(max_polls))):
            reply = self.query("SYST:COMM:SER:ENT?")
            if reply:
                return reply
            if attempt + 1 < max_polls and self.ser_wait_s:
                time.sleep(self.ser_wait_s)
        return reply

    def ser_write(self, payload: str) -> None:
        """Send an allowlisted 2182 write over 6221 RS-232 passthrough."""
        cmd = f'SYST:COMM:SER:SEND "{payload}"'
        self.write(cmd)
        if self.ser_wait_s:
            time.sleep(self.ser_wait_s)

    def drain_error_queue(self, max_reads: int = MAX_ERROR_DRAIN):
        """Query `:SYST:ERR?` repeatedly until empty (`0, "No error"`)."""
        errors = []
        for _ in range(max_reads):
            try:
                reply = self.query(":SYST:ERR?")
            except Exception as exc:
                errors.append(f"ERROR_DRAIN_EXCEPTION: {type(exc).__name__}: {exc}")
                break
            if is_no_error_reply(reply):
                break
            errors.append(reply)
        return errors

    def close(self) -> None:
        if self.instrument is not None:
            try:
                self.instrument.close()
            except Exception:
                pass


def compute_summary(steps):
    """Derive a concise machine-readable verdict from recorded step dicts."""
    by_id = {s["id"]: s for s in steps}

    def _no_err(step):
        return (
            step is not None
            and step.get("status") == "OK"
            and len(step.get("syst_errors", [])) == 0
        )

    prot_10 = by_id.get("write_delt_prot_10")
    prot_7 = by_id.get("write_delt_prot_7")
    prot_steps = [s for s in (prot_10, prot_7) if s is not None]
    if not prot_steps:
        delt_prot_accepted = None
    else:
        delt_prot_accepted = all(_no_err(s) for s in prot_steps)

    q_prot = by_id.get("query_delt_prot")
    if q_prot is None:
        delt_prot_query_accepted = None
    else:
        delt_prot_query_accepted = _no_err(q_prot) and bool(q_prot.get("reply"))

    if prot_7 is None or prot_7.get("comp_readback_v") is None:
        delt_prot_changed_comp = None
    else:
        delt_prot_changed_comp = abs(prot_7["comp_readback_v"] - 7.0) <= COMP_MATCH_TOL_V

    comp_10 = by_id.get("write_curr_comp_10")
    comp_5 = by_id.get("write_curr_comp_5")
    comp_steps = [s for s in (comp_10, comp_5) if s is not None]
    if not comp_steps:
        curr_comp_accepted = None
    else:
        curr_comp_accepted = all(_no_err(s) for s in comp_steps)

    if comp_5 is None or comp_5.get("comp_readback_v") is None:
        curr_comp_changed_comp = None
    else:
        curr_comp_changed_comp = abs(comp_5["comp_readback_v"] - 5.0) <= COMP_MATCH_TOL_V

    fp_errors = sum(1 for s in steps if s.get("front_panel_error") is True)

    nvpr_step = by_id.get("k2182_nvpr_check")
    if nvpr_step is None:
        k2182_present = None
    else:
        k2182_present = parse_bool_state(nvpr_step.get("reply")) is True

    def _filter_group_verdict(prefix):
        base = by_id.get(f"{prefix}_baseline")
        on_s = by_id.get(f"{prefix}_on")
        off_s = by_id.get(f"{prefix}_off")
        rest = by_id.get(f"{prefix}_restore")
        group = [s for s in (base, on_s, off_s) if s is not None]
        if not group or all(s.get("status") == "SKIPPED" for s in group):
            return None, None
        base_ok = (
            _no_err(base)
            and parse_bool_state(base.get("reply")) is not None
        )
        on_ok = (
            _no_err(on_s)
            and parse_bool_state(on_s.get("readback_raw")) is True
        )
        off_ok = (
            _no_err(off_s)
            and parse_bool_state(off_s.get("readback_raw")) is False
        )
        supported = base_ok and on_ok and off_ok
        if rest is None or rest.get("status") == "SKIPPED":
            restored = None
        else:
            expected = rest.get("expected_state")
            actual = parse_bool_state(rest.get("readback_raw"))
            restored = _no_err(rest) and (actual == expected if expected is not None else actual is not None)
        return supported, restored

    lpas_supported, lpas_restored = _filter_group_verdict("k2182_lpas")
    dfil_supported, dfil_restored = _filter_group_verdict("k2182_dfil")
    aver_supported, aver_restored = _filter_group_verdict("k6221_aver")

    return {
        "delt_prot_accepted": delt_prot_accepted,
        "delt_prot_query_accepted": delt_prot_query_accepted,
        "delt_prot_changed_comp": delt_prot_changed_comp,
        "curr_comp_accepted": curr_comp_accepted,
        "curr_comp_changed_comp": curr_comp_changed_comp,
        "k2182_present": k2182_present,
        "k2182_lpas_supported": lpas_supported,
        "k2182_lpas_restored": lpas_restored,
        "k2182_dfil_supported": dfil_supported,
        "k2182_dfil_restored": dfil_restored,
        "k6221_aver_supported": aver_supported,
        "k6221_aver_restored": aver_restored,
        "front_panel_errors_reported": fp_errors,
    }


def build_report(
    *,
    visa_address: str,
    idn: str,
    mode: str,
    started_at: str,
    finished_at,
    pre_existing_errors,
    baseline_compliance_v,
    restored_compliance_v,
    output_state_before,
    output_state_after,
    steps,
    aborted: bool = False,
    abort_reason: str = "",
    k2182_present=None,
    baseline_k2182_lpas=None,
    restored_k2182_lpas=None,
    baseline_k2182_dfil=None,
    restored_k2182_dfil=None,
    baseline_k6221_aver=None,
    restored_k6221_aver=None,
    k6221_aver_config=None,
):
    """Assemble the full structured JSON-serializable report dict."""
    return {
        "tool": "Diagnostics_K6221_Compliance_GUI",
        "version": PROGRAM_VERSION,
        "mode": mode,
        "started_at": started_at,
        "finished_at": finished_at,
        "aborted": aborted,
        "abort_reason": abort_reason,
        "visa_address": visa_address,
        "idn": idn,
        "safety": {
            "output_kept_off": not (
                is_output_on_reply(output_state_before)
                or is_output_on_reply(output_state_after)
            ),
            "forbidden_commands_blocked": True,
            "output_state_before": output_state_before,
            "output_state_after": output_state_after,
        },
        "pre_existing_errors_drained": list(pre_existing_errors),
        "baseline_compliance_v": baseline_compliance_v,
        "restored_compliance_v": restored_compliance_v,
        "filters": {
            "k2182_present": k2182_present,
            "k2182_lpas_baseline": baseline_k2182_lpas,
            "k2182_lpas_restored": restored_k2182_lpas,
            "k2182_dfil_baseline": baseline_k2182_dfil,
            "k2182_dfil_restored": restored_k2182_dfil,
            "k6221_aver_baseline": baseline_k6221_aver,
            "k6221_aver_restored": restored_k6221_aver,
            "k6221_aver_config": dict(k6221_aver_config or {}),
        },
        "summary": compute_summary(steps),
        "steps": list(steps),
    }


class ComplianceDiagnosticRunner:
    """Executes the safe Keithley 6221 SCPI compliance probe sequence."""

    def __init__(
        self,
        session: SafeKeithley6221Session,
        visa_address: str = "",
        idn: str = "",
        mode: str = "run_all",
        log_fn=None,
    ):
        self.session = session
        self.visa_address = visa_address
        self.idn = idn
        self.mode = mode
        self.log_fn = log_fn if callable(log_fn) else (lambda _msg: None)

        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.finished_at = None
        self.pre_existing_errors = []
        self.baseline_compliance_v = None
        self.restored_compliance_v = None
        self.output_state_before = None
        self.output_state_after = None
        self.k2182_present = None
        self.baseline_k2182_lpas = None
        self.restored_k2182_lpas = None
        self.baseline_k2182_dfil = None
        self.restored_k2182_dfil = None
        self.baseline_k6221_aver = None
        self.restored_k6221_aver = None
        self.k6221_aver_config = {}
        self.steps = []
        self.aborted = False
        self.abort_reason = ""

    def _make_skipped_record(self, index: int, spec: dict, reason: str, command=None) -> dict:
        record = {
            "index": index,
            "id": spec["id"],
            "label": spec["label"],
            "action": spec["action"],
            "command": command,
            "description": spec["description"],
            "status": "SKIPPED",
            "elapsed_ms": 0.0,
            "reply": reason,
            "comp_readback_raw": None,
            "comp_readback_v": None,
            "readback_raw": None,
            "expected_v": None,
            "expected_state": None,
            "syst_errors": [],
            "front_panel_error": None,
            "front_panel_error_text": "",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        self.steps.append(record)
        self.log_fn(f"[{index:02d}] SKIP  {spec['label']} ({reason})")
        return record

    def drain_initial_errors(self):
        """Drain any pre-existing errors before starting the probe sequence."""
        self.pre_existing_errors = self.session.drain_error_queue()
        if self.pre_existing_errors:
            self.log_fn(
                f"Drained {len(self.pre_existing_errors)} pre-existing error(s): "
                + " | ".join(self.pre_existing_errors)
            )
        else:
            self.log_fn("Initial :SYST:ERR? queue is clean (0, No error).")
        return self.pre_existing_errors

    def execute_step(self, index: int, spec: dict) -> dict:
        """Execute one diagnostic step and return its structured record."""
        step_id = spec["id"]
        command = spec["command"]
        action = spec["action"]
        ser_payload = spec.get("ser_payload")
        expected_state = spec.get("expected_state")

        # Skip 2182 RS-232 passthrough probes cleanly when NVPR? != 1.
        if spec.get("requires_nvpr", False) and self.k2182_present is not True:
            return self._make_skipped_record(
                index,
                spec,
                "2182 not present on 6221 RS-232 link",
                command=None,
            )

        # Never modify a filter whose baseline state could not be read.
        if step_id in ("k2182_lpas_on", "k2182_lpas_off") and self.baseline_k2182_lpas is None:
            return self._make_skipped_record(
                index, spec, "Baseline state unknown; refusing to modify", command=None
            )
        if step_id in ("k2182_dfil_on", "k2182_dfil_off") and self.baseline_k2182_dfil is None:
            return self._make_skipped_record(
                index, spec, "Baseline state unknown; refusing to modify", command=None
            )
        if step_id in ("k6221_aver_on", "k6221_aver_off") and self.baseline_k6221_aver is None:
            return self._make_skipped_record(
                index, spec, "Baseline state unknown; refusing to modify", command=None
            )

        # Resolve dynamic restore commands from measured baselines.
        if step_id == "restore_comp" and command is None:
            if self.baseline_compliance_v is None:
                return self._make_skipped_record(
                    index, spec, "No valid baseline compliance read; skipped restore."
                )
            command = f"SOUR:CURR:COMP {format_compliance_value(self.baseline_compliance_v)}"
        elif step_id == "k2182_lpas_restore" and command is None:
            if self.baseline_k2182_lpas is None:
                return self._make_skipped_record(
                    index, spec, "No valid baseline 2182 LPAS read; skipped restore."
                )
            ser_payload = f":SENS:VOLT:CHAN1:LPAS {bool_to_scpi(self.baseline_k2182_lpas)}"
            command = f'SYST:COMM:SER:SEND "{ser_payload}"'
            expected_state = self.baseline_k2182_lpas
        elif step_id == "k2182_dfil_restore" and command is None:
            if self.baseline_k2182_dfil is None:
                return self._make_skipped_record(
                    index, spec, "No valid baseline 2182 DFIL read; skipped restore."
                )
            ser_payload = f":SENS:VOLT:CHAN1:DFIL {bool_to_scpi(self.baseline_k2182_dfil)}"
            command = f'SYST:COMM:SER:SEND "{ser_payload}"'
            expected_state = self.baseline_k2182_dfil
        elif step_id == "k6221_aver_restore" and command is None:
            if self.baseline_k6221_aver is None:
                return self._make_skipped_record(
                    index, spec, "No valid baseline 6221 AVER read; skipped restore."
                )
            command = f"SENS1:AVER:STAT {bool_to_scpi(self.baseline_k6221_aver)}"
            expected_state = self.baseline_k6221_aver

        t0 = time.monotonic()
        reply = None
        status = "OK"
        comp_raw = None
        comp_v = None
        readback_raw = None
        syst_errors = []

        try:
            if action == "query":
                reply = self.session.query(command)
            elif action == "ser_query":
                reply = self.session.ser_query(ser_payload)
            elif action == "ser_write":
                self.session.ser_write(ser_payload)
                reply = "(serial write sent)"
            else:
                self.session.write(command)
                reply = "(write sent)"
        except Exception as exc:
            status = "ERROR"
            reply = f"{type(exc).__name__}: {exc}"

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)

        # Drain error queue after every command so errors are attributed accurately.
        if spec.get("drain_errors", True):
            syst_errors = self.session.drain_error_queue()

        # Optional compliance read-back verification.
        if spec.get("verify_comp", False):
            try:
                comp_raw = self.session.query("SOUR:CURR:COMP?")
                comp_v = parse_float_reply(comp_raw)
            except Exception as exc:
                comp_raw = f"{type(exc).__name__}: {exc}"
                comp_v = None

        # Optional filter state read-back verification.
        # Drain errors after verification so a rejected readback query never
        # leaks its error into the following diagnostic step.
        if spec.get("verify_ser_query"):
            try:
                readback_raw = self.session.ser_query(spec["verify_ser_query"])
            except Exception as exc:
                readback_raw = f"{type(exc).__name__}: {exc}"
            if spec.get("drain_errors", True):
                self.session.drain_error_queue()
        elif spec.get("verify_query"):
            try:
                readback_raw = self.session.query(spec["verify_query"])
            except Exception as exc:
                readback_raw = f"{type(exc).__name__}: {exc}"
            if spec.get("drain_errors", True):
                self.session.drain_error_queue()

        # Capture key state values.
        if step_id == "output_check" and status == "OK":
            self.output_state_before = reply
        elif step_id == "final_output_check" and status == "OK":
            self.output_state_after = reply
        elif step_id == "baseline_comp" and status == "OK":
            self.baseline_compliance_v = parse_float_reply(reply)
        elif step_id == "restore_comp":
            self.restored_compliance_v = comp_v
        elif step_id == "k2182_nvpr_check" and status == "OK":
            self.k2182_present = parse_bool_state(reply) is True
        elif step_id == "k2182_lpas_baseline" and status == "OK":
            self.baseline_k2182_lpas = parse_bool_state(reply)
        elif step_id == "k2182_lpas_restore":
            self.restored_k2182_lpas = parse_bool_state(readback_raw)
        elif step_id == "k2182_dfil_baseline" and status == "OK":
            self.baseline_k2182_dfil = parse_bool_state(reply)
        elif step_id == "k2182_dfil_restore":
            self.restored_k2182_dfil = parse_bool_state(readback_raw)
        elif step_id == "k6221_aver_baseline" and status == "OK":
            self.baseline_k6221_aver = parse_bool_state(reply)
        elif step_id == "k6221_aver_restore":
            self.restored_k6221_aver = parse_bool_state(readback_raw)
        elif step_id == "k6221_aver_tcon" and status == "OK":
            self.k6221_aver_config["tcon"] = reply
        elif step_id == "k6221_aver_coun" and status == "OK":
            self.k6221_aver_config["coun"] = reply
        elif step_id == "k6221_aver_wind" and status == "OK":
            self.k6221_aver_config["wind"] = reply

        expected_v = (
            self.baseline_compliance_v
            if step_id == "restore_comp"
            else spec.get("expected_v")
        )

        record = {
            "index": index,
            "id": step_id,
            "label": spec["label"],
            "action": action,
            "command": command,
            "description": spec["description"],
            "status": status,
            "elapsed_ms": elapsed_ms,
            "reply": reply,
            "comp_readback_raw": comp_raw,
            "comp_readback_v": comp_v,
            "readback_raw": readback_raw,
            "expected_v": expected_v,
            "expected_state": expected_state,
            "syst_errors": syst_errors,
            "front_panel_error": None,
            "front_panel_error_text": "",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        self.steps.append(record)

        err_summary = " | ".join(syst_errors) if syst_errors else "0 (No error)"
        comp_note = f" | COMP?={comp_raw}" if comp_raw is not None else ""
        rb_note = f" | RB={readback_raw}" if readback_raw is not None else ""
        self.log_fn(
            f"[{index:02d}] {status:<5} {command:<22} -> {reply}{comp_note}{rb_note} "
            f"| SYST:ERR?={err_summary} ({elapsed_ms:.1f} ms)"
        )
        return record

    def to_report(self) -> dict:
        return build_report(
            visa_address=self.visa_address,
            idn=self.idn,
            mode=self.mode,
            started_at=self.started_at,
            finished_at=self.finished_at,
            pre_existing_errors=self.pre_existing_errors,
            baseline_compliance_v=self.baseline_compliance_v,
            restored_compliance_v=self.restored_compliance_v,
            output_state_before=self.output_state_before,
            output_state_after=self.output_state_after,
            steps=self.steps,
            aborted=self.aborted,
            abort_reason=self.abort_reason,
            k2182_present=self.k2182_present,
            baseline_k2182_lpas=self.baseline_k2182_lpas,
            restored_k2182_lpas=self.restored_k2182_lpas,
            baseline_k2182_dfil=self.baseline_k2182_dfil,
            restored_k2182_dfil=self.restored_k2182_dfil,
            baseline_k6221_aver=self.baseline_k6221_aver,
            restored_k6221_aver=self.restored_k6221_aver,
            k6221_aver_config=self.k6221_aver_config,
        )

    def run_all(self, *, stop_event=None, on_step=None, wait_next=None) -> dict:
        """Run the full sequence, optionally pausing between steps.

        Safety guard: refuses to proceed past `output_check` if the output
        is currently ON.
        """
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.finished_at = None
        self.aborted = False
        self.abort_reason = ""
        self.steps = []

        self.drain_initial_errors()

        plan = build_probe_plan(restore_value=None)
        plan_by_id = {s["id"]: s for s in plan}
        total = len(plan)
        output_confirmed_off = False
        modified_groups = set()
        completed_ids = set()

        _write_group = {
            "write_delt_prot_10": "comp",
            "write_curr_comp_10": "comp",
            "write_curr_comp_5": "comp",
            "write_delt_prot_7": "comp",
            "k2182_lpas_on": "lpas",
            "k2182_lpas_off": "lpas",
            "k2182_dfil_on": "dfil",
            "k2182_dfil_off": "dfil",
            "k6221_aver_on": "aver",
            "k6221_aver_off": "aver",
        }

        try:
            for index, spec in enumerate(plan, start=1):
                if stop_event is not None and stop_event.is_set():
                    self.aborted = True
                    self.abort_reason = "Stopped by operator."
                    self.log_fn("-- Stopped by operator --")
                    break

                record = self.execute_step(index, spec)
                completed_ids.add(spec["id"])
                if record.get("status") == "OK" and spec["id"] in _write_group:
                    modified_groups.add(_write_group[spec["id"]])
                if callable(on_step):
                    on_step(record, index, total)

                if spec["id"] == "output_check":
                    if is_output_on_reply(record.get("reply")):
                        self.aborted = True
                        self.abort_reason = (
                            "Instrument output is currently ON (OUTP? returned "
                            f"{record.get('reply')!r}). Turn output OFF on the front "
                            "panel before running compliance write probes."
                        )
                        self.log_fn(f"ABORTED (SAFETY): {self.abort_reason}")
                        break
                    if record.get("status") == "OK":
                        output_confirmed_off = True

                if callable(wait_next) and index < total and record.get("status") != "SKIPPED":
                    should_continue = wait_next(record, index, total)
                    if not should_continue:
                        self.aborted = True
                        self.abort_reason = "Stopped by operator."
                        self.log_fn("-- Stopped by operator --")
                        break
        finally:
            if output_confirmed_off:
                restore_checks = (
                    ("comp", "restore_comp", self.baseline_compliance_v is not None),
                    ("lpas", "k2182_lpas_restore", self.baseline_k2182_lpas is not None),
                    ("dfil", "k2182_dfil_restore", self.baseline_k2182_dfil is not None),
                    ("aver", "k6221_aver_restore", self.baseline_k6221_aver is not None),
                )
                for grp, restore_id, has_baseline in restore_checks:
                    if grp in modified_groups and has_baseline and restore_id not in completed_ids:
                        try:
                            next_index = len(self.steps) + 1
                            self.log_fn(f"Auto-restoring {restore_id} after abort/stop...")
                            rec = self.execute_step(next_index, plan_by_id[restore_id])
                            completed_ids.add(restore_id)
                            if callable(on_step):
                                on_step(rec, next_index, max(total, next_index))
                        except Exception as exc:
                            self.log_fn(f"WARN: Failed to auto-restore {restore_id}: {exc}")

        self.finished_at = datetime.now().isoformat(timespec="seconds")
        return self.to_report()


# ===============================================================================
# TKINTER GUI (MATCHING PICA'S HOUSE THEME & LAYOUT)
# ===============================================================================

class K6221ComplianceDiagnosticsGUI:
    """Standalone Keithley 6221 SCPI compliance diagnostic console."""

    POLL_MS = 60

    # House palette matching Diagnostics_AlphaAN_GUI.py / Diagnostics_CC34_GUI.py
    CLR_BG_DARK = "#B8A392"
    CLR_HEADER = "#E5DCD3"
    CLR_FG_LIGHT = "#2C2825"
    CLR_FRAME_BG = "#E5DCD3"
    CLR_INPUT_BG = "#F4EFEA"
    CLR_TEXT_DARK = "#1A1A1A"
    CLR_ACCENT_GREEN = "#B68B6E"
    CLR_ACCENT_GOLD = "#BA6B5E"
    CLR_CONSOLE_BG = "#F4EFEA"
    CLR_STATUS_OK = "#6B8E4E"
    CLR_STATUS_BAD = "#BA6B5E"

    FONT_BASE = ("Segoe UI", 10)
    FONT_TITLE = ("Segoe UI", 11, "bold")
    FONT_HEADER = ("Segoe UI", 14, "bold")
    FONT_CONSOLE = ("Consolas", 9)

    def __init__(self, root):
        self.root = root
        self.root.title(f"{PROGRAM_NAME} v{PROGRAM_VERSION} (Safe — Output Kept OFF)")
        self.root.geometry("1220x820")
        self.root.minsize(980, 660)
        self.root.configure(bg=self.CLR_BG_DARK)

        self.rm = None
        self.session = None
        self.visa_address = ""
        self.idn = ""

        self.worker = None
        self.msg_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.next_event = threading.Event()
        self.after_id = None
        self.paused_for_next = False
        self.selected_step_index = None
        self._suppress_obs_events = False

        self.report_data = build_report(
            visa_address="",
            idn="",
            mode="step_by_step",
            started_at=datetime.now().isoformat(timespec="seconds"),
            finished_at=None,
            pre_existing_errors=[],
            baseline_compliance_v=None,
            restored_compliance_v=None,
            output_state_before=None,
            output_state_after=None,
            steps=[],
        )
        self.log_lines = []

        self._setup_styles()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

        self._refresh_resources()
        self._append_log(f"{PROGRAM_NAME} v{PROGRAM_VERSION}")
        self._append_log("SAFETY: Output is NEVER turned ON. Only OUTP?, SOUR:CURR:COMP?,")
        self._append_log("SOUR:DELT:ARM?, SOUR:DELT:CAB?, SOUR:DELT:NVPR?, SOUR:DELT:PROT(?),")
        self._append_log("SOUR:CURR:COMP, SENS1:AVER:*, allowlisted 2182 LPAS/DFIL passthrough,")
        self._append_log("and :SYST:ERR? are permitted. Original compliance & filters are restored.")
        self._append_log("Manual note: 6221 Rev. C documents SOUR:CURR:COMP, NOT SOUR:DELT:PROT.")
        self._update_json_preview()

    def _setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=self.CLR_BG_DARK, foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure("TFrame", background=self.CLR_BG_DARK)
        style.configure("Card.TFrame", background=self.CLR_FRAME_BG)
        style.configure("TLabel", background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.configure("Header.TLabel", background=self.CLR_HEADER, foreground=self.CLR_FG_LIGHT)
        style.configure("TRadiobutton", background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT)
        style.configure(
            "TButton",
            font=self.FONT_BASE,
            padding=(10, 6),
            foreground=self.CLR_TEXT_DARK,
            background=self.CLR_HEADER,
            borderwidth=0,
            focusthickness=0,
            focuscolor="none",
        )
        style.map(
            "TButton",
            background=[("active", self.CLR_ACCENT_GOLD), ("hover", self.CLR_ACCENT_GOLD)],
            foreground=[("active", self.CLR_TEXT_DARK), ("hover", self.CLR_TEXT_DARK)],
        )
        style.configure("Primary.TButton", background=self.CLR_ACCENT_GREEN, foreground=self.CLR_TEXT_DARK)
        style.map("Primary.TButton", background=[("active", "#9E765A"), ("hover", "#9E765A")])
        style.configure("Copy.TButton", background=self.CLR_STATUS_OK, foreground="#FFFFFF", font=self.FONT_TITLE)
        style.map("Copy.TButton", background=[("active", "#55723D"), ("hover", "#55723D")])
        style.configure("Stop.TButton", background=self.CLR_ACCENT_GOLD, foreground="#FFFFFF")
        style.map("Stop.TButton", background=[("active", "#9B5448"), ("hover", "#9B5448")])
        style.configure("TLabelframe", background=self.CLR_FRAME_BG, bordercolor=self.CLR_ACCENT_GOLD)
        style.configure("TLabelframe.Label", background=self.CLR_FRAME_BG, foreground=self.CLR_FG_LIGHT, font=self.FONT_TITLE)
        style.configure("Treeview", background=self.CLR_INPUT_BG, fieldbackground=self.CLR_INPUT_BG, foreground=self.CLR_TEXT_DARK, rowheight=23, font=("Consolas", 9))
        style.configure("Treeview.Heading", background=self.CLR_HEADER, foreground=self.CLR_TEXT_DARK, font=("Segoe UI", 9, "bold"))
        style.configure("TProgressbar", background=self.CLR_ACCENT_GREEN, troughcolor=self.CLR_INPUT_BG, bordercolor=self.CLR_ACCENT_GOLD)

    def _build_ui(self):
        # Header bar
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side="top", fill="x")
        ttk.Label(
            header,
            text=f"{PROGRAM_NAME}   v{PROGRAM_VERSION}",
            style="Header.TLabel",
            font=self.FONT_HEADER,
            foreground=self.CLR_ACCENT_GOLD,
        ).pack(side="left", padx=16, pady=8)
        ttk.Label(
            header,
            text="SAFE MODE: OUTPUT KEPT OFF",
            style="Header.TLabel",
            font=self.FONT_TITLE,
            foreground=self.CLR_STATUS_OK,
        ).pack(side="right", padx=16)

        # Connection bar
        conn_frame = ttk.LabelFrame(self.root, text="1. Instrument Connection (Keithley 6221)", padding=(10, 6))
        conn_frame.pack(fill="x", padx=12, pady=(8, 4))

        row1 = ttk.Frame(conn_frame, style="Card.TFrame")
        row1.pack(fill="x")
        ttk.Label(row1, text="VISA Resource:").pack(side="left")
        self.visa_var = tk.StringVar()
        self.visa_combo = ttk.Combobox(row1, textvariable=self.visa_var, width=32, font=self.FONT_CONSOLE)
        self.visa_combo.pack(side="left", padx=6)

        self.refresh_btn = ttk.Button(row1, text="Refresh", command=self._refresh_resources)
        self.refresh_btn.pack(side="left", padx=2)
        self.connect_btn = ttk.Button(row1, text="Connect", style="Primary.TButton", command=self._connect)
        self.connect_btn.pack(side="left", padx=(8, 2))
        self.disconnect_btn = ttk.Button(row1, text="Disconnect", command=self._disconnect, state="disabled")
        self.disconnect_btn.pack(side="left", padx=2)

        self.conn_status_var = tk.StringVar(value="Disconnected")
        self.conn_status_lbl = ttk.Label(row1, textvariable=self.conn_status_var, foreground=self.CLR_STATUS_BAD, font=self.FONT_TITLE)
        self.conn_status_lbl.pack(side="right", padx=6)

        row2 = ttk.Frame(conn_frame, style="Card.TFrame")
        row2.pack(fill="x", pady=(4, 0))
        ttk.Label(row2, text="*IDN?:").pack(side="left")
        self.idn_var = tk.StringVar(value="(not connected)")
        ttk.Label(row2, textvariable=self.idn_var, font=self.FONT_CONSOLE).pack(side="left", padx=6)
        self.outp_var = tk.StringVar(value="OUTP?: unknown")
        self.outp_lbl = ttk.Label(row2, textvariable=self.outp_var, font=self.FONT_CONSOLE)
        self.outp_lbl.pack(side="right", padx=6)

        # Controls bar
        ctrl_frame = ttk.LabelFrame(self.root, text="2. Compliance & Filter Probe Sequence", padding=(10, 6))
        ctrl_frame.pack(fill="x", padx=12, pady=4)

        ctrl_row = ttk.Frame(ctrl_frame, style="Card.TFrame")
        ctrl_row.pack(fill="x")

        self.mode_var = tk.StringVar(value="step_by_step")
        ttk.Label(ctrl_row, text="Mode:").pack(side="left", padx=(0, 4))
        ttk.Radiobutton(
            ctrl_row,
            text="Step-by-Step (pause after each command)",
            variable=self.mode_var,
            value="step_by_step",
        ).pack(side="left", padx=4)
        ttk.Radiobutton(
            ctrl_row,
            text="Run All (annotate per row afterwards)",
            variable=self.mode_var,
            value="run_all",
        ).pack(side="left", padx=4)

        self.stop_btn = ttk.Button(ctrl_row, text="Stop", style="Stop.TButton", command=self._stop_run, state="disabled")
        self.stop_btn.pack(side="right", padx=(4, 0))
        self.next_btn = ttk.Button(ctrl_row, text="Next Step", style="Primary.TButton", command=self._next_step, state="disabled")
        self.next_btn.pack(side="right", padx=4)
        self.run_btn = ttk.Button(ctrl_row, text="Run Diagnostics", style="Primary.TButton", command=self._start_run, state="disabled")
        self.run_btn.pack(side="right", padx=4)

        self.progress = ttk.Progressbar(ctrl_frame, mode="determinate", maximum=len(build_probe_plan()))
        self.progress.pack(fill="x", pady=(6, 0))

        self.banner_var = tk.StringVar(
            value="Connect to a Keithley 6221, confirm output is OFF, then click Run Diagnostics."
        )
        ttk.Label(ctrl_frame, textvariable=self.banner_var, font=self.FONT_BASE).pack(anchor="w", pady=(4, 0))

        # Step table + front-panel observation panel
        mid_frame = ttk.LabelFrame(self.root, text="3. Step Results & Front-Panel Error Check", padding=(8, 6))
        mid_frame.pack(fill="x", padx=12, pady=4)

        columns = ("idx", "label", "command", "reply", "syst_err", "fp_err", "fp_text")
        table_wrap = ttk.Frame(mid_frame, style="Card.TFrame")
        table_wrap.pack(fill="x")
        self.tree = ttk.Treeview(table_wrap, columns=columns, show="headings", height=7, selectmode="browse")
        headings = [
            ("idx", "#", 36),
            ("label", "Step", 210),
            ("command", "Command", 175),
            ("reply", "Reply / COMP?", 210),
            ("syst_err", ":SYST:ERR?", 200),
            ("fp_err", "FP Error?", 85),
            ("fp_text", "FP Error Text", 210),
        ]
        for col, text, width in headings:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w")
        vsb = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="x", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        # Observation editor
        obs_frame = ttk.Frame(mid_frame, style="Card.TFrame")
        obs_frame.pack(fill="x", pady=(6, 0))
        self.obs_step_var = tk.StringVar(value="Selected step: (none)")
        ttk.Label(obs_frame, textvariable=self.obs_step_var, font=self.FONT_TITLE).pack(anchor="w")

        obs_row = ttk.Frame(obs_frame, style="Card.TFrame")
        obs_row.pack(fill="x", pady=(4, 0))
        ttk.Label(obs_row, text="Did 6221 front panel show an error?").pack(side="left", padx=(0, 6))
        self.fp_choice_var = tk.StringVar(value="unchecked")
        for label, val in (("Not Checked", "unchecked"), ("No", "no"), ("Yes", "yes")):
            ttk.Radiobutton(
                obs_row,
                text=label,
                variable=self.fp_choice_var,
                value=val,
                command=self._apply_observation,
            ).pack(side="left", padx=4)

        ttk.Label(obs_row, text="Front-panel error code/text:").pack(side="left", padx=(14, 4))
        self.fp_text_var = tk.StringVar()
        self.fp_text_entry = ttk.Entry(obs_row, textvariable=self.fp_text_var, width=32, font=self.FONT_CONSOLE)
        self.fp_text_entry.pack(side="left", padx=4, fill="x", expand=True)
        self.fp_text_entry.bind("<KeyRelease>", lambda _e: self._apply_observation())

        self.apply_next_btn = ttk.Button(
            obs_row,
            text="Apply & Next Step",
            style="Primary.TButton",
            command=self._apply_and_next,
            state="disabled",
        )
        self.apply_next_btn.pack(side="right", padx=(6, 0))

        # Dual output: Human-readable Console | Copy-pasteable JSON Report
        panes = ttk.PanedWindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=12, pady=(4, 10))

        log_frame = ttk.LabelFrame(panes, text="4A. Human-Readable Console Log", padding=(6, 4))
        log_bar = ttk.Frame(log_frame, style="Card.TFrame")
        log_bar.pack(fill="x", pady=(0, 4))
        ttk.Button(log_bar, text="Copy Log", command=self._copy_log).pack(side="left")
        ttk.Button(log_bar, text="Clear Log", command=self._clear_log).pack(side="left", padx=6)
        self.log_status_var = tk.StringVar(value="")
        ttk.Label(log_bar, textvariable=self.log_status_var, foreground=self.CLR_STATUS_OK).pack(side="right")

        self.console = scrolledtext.ScrolledText(
            log_frame,
            wrap="none",
            font=self.FONT_CONSOLE,
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_TEXT_DARK,
            insertbackground=self.CLR_TEXT_DARK,
            relief="flat",
            highlightthickness=1,
            highlightbackground=self.CLR_ACCENT_GOLD,
        )
        self.console.pack(fill="both", expand=True)
        self.console.config(state="disabled")

        json_frame = ttk.LabelFrame(panes, text="4B. Structured JSON Report (Live)", padding=(6, 4))
        json_bar = ttk.Frame(json_frame, style="Card.TFrame")
        json_bar.pack(fill="x", pady=(0, 4))
        self.copy_json_btn = ttk.Button(json_bar, text="Copy JSON", style="Copy.TButton", command=self._copy_json)
        self.copy_json_btn.pack(side="left")
        self.save_json_btn = ttk.Button(json_bar, text="Save JSON...", command=self._save_json)
        self.save_json_btn.pack(side="left", padx=6)
        self.json_status_var = tk.StringVar(value="")
        ttk.Label(json_bar, textvariable=self.json_status_var, foreground=self.CLR_STATUS_OK, font=self.FONT_TITLE).pack(side="right")

        self.json_view = scrolledtext.ScrolledText(
            json_frame,
            wrap="none",
            font=self.FONT_CONSOLE,
            bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_TEXT_DARK,
            insertbackground=self.CLR_TEXT_DARK,
            relief="flat",
            highlightthickness=1,
            highlightbackground=self.CLR_ACCENT_GOLD,
        )
        self.json_view.pack(fill="both", expand=True)
        self.json_view.config(state="disabled")

        panes.add(log_frame, weight=1)
        panes.add(json_frame, weight=1)

    # -- Logging & JSON rendering -----------------------------------------------

    def _append_log(self, text: str):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {text}"
        self.log_lines.append(line)
        self.console.config(state="normal")
        self.console.insert("end", line + "\n")
        self.console.see("end")
        self.console.config(state="disabled")

    def _clear_log(self):
        self.log_lines.clear()
        self.console.config(state="normal")
        self.console.delete("1.0", "end")
        self.console.config(state="disabled")

    def _copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self.log_lines))
        self.log_status_var.set("Log copied!")
        self.root.after(2000, lambda: self.log_status_var.set(""))

    def _get_json_text(self) -> str:
        return json.dumps(self.report_data, indent=2)

    def _update_json_preview(self):
        text = self._get_json_text()
        self.json_view.config(state="normal")
        self.json_view.delete("1.0", "end")
        self.json_view.insert("1.0", text)
        self.json_view.config(state="disabled")

    def _copy_json(self):
        text = self._get_json_text()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.json_status_var.set("JSON copied to clipboard!")
        self.root.after(2500, lambda: self.json_status_var.set(""))

    def _save_json(self):
        path = filedialog.asksaveasfilename(
            title="Save Keithley 6221 Compliance Diagnostics JSON",
            defaultextension=".json",
            initialfile=datetime.now().strftime("K6221_ComplianceDiag_%Y%m%d_%H%M%S.json"),
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            payload = self._get_json_text()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(payload + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            messagebox.showerror("Save failed", str(exc))
            return
        self.json_status_var.set(f"Saved: {os.path.basename(path)}")
        self._append_log(f"JSON report saved to {path}")

    # -- VISA Connection --------------------------------------------------------

    def _refresh_resources(self):
        if not PYVISA_AVAILABLE:
            self.visa_combo["values"] = []
            self.banner_var.set("pyvisa is not installed. Install pyvisa + NI-VISA to connect.")
            return
        try:
            if self.rm is None:
                self.rm = pyvisa.ResourceManager()
            resources = list(self.rm.list_resources())
            self.visa_combo["values"] = resources
            if resources and not self.visa_var.get():
                # Prefer GPIB resource if present
                gpib = [r for r in resources if "GPIB" in r.upper()]
                self.visa_var.set(gpib[0] if gpib else resources[0])
            self._append_log(f"Found {len(resources)} VISA resource(s): {resources}")
        except Exception as exc:
            self._append_log(f"VISA resource refresh failed: {type(exc).__name__}: {exc}")

    def _connect(self):
        if not PYVISA_AVAILABLE:
            messagebox.showerror("PyVISA missing", "pyvisa is not installed.")
            return
        addr = self.visa_var.get().strip()
        if not addr:
            messagebox.showwarning("No address", "Select or enter a VISA resource address.")
            return

        self._disconnect()
        try:
            if self.rm is None:
                self.rm = pyvisa.ResourceManager()
            inst = self.rm.open_resource(addr)
            inst.timeout = DEFAULT_VISA_TIMEOUT_MS
            safe_session = SafeKeithley6221Session(inst)
            idn = safe_session.query("*IDN?")
            validate_keithley_6221_idn(idn)
            outp = safe_session.query("OUTP?")
            drained = safe_session.drain_error_queue()
        except Exception as exc:
            if "inst" in locals() and inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
            self.conn_status_var.set("Connect failed")
            self.conn_status_lbl.config(foreground=self.CLR_STATUS_BAD)
            self._append_log(f"Connect failed for {addr}: {exc}")
            messagebox.showerror("Connection failed", str(exc))
            return

        self.session = safe_session
        self.visa_address = addr
        self.idn = idn
        self.idn_var.set(idn)
        self.conn_status_var.set("Connected")
        self.conn_status_lbl.config(foreground=self.CLR_STATUS_OK)
        self.connect_btn.config(state="disabled")
        self.disconnect_btn.config(state="normal")
        self.run_btn.config(state="normal")

        out_on = is_output_on_reply(outp)
        self.outp_var.set(f"OUTP?: {outp} ({'ON - TURN OFF!' if out_on else 'OFF - safe'})")
        self.outp_lbl.config(foreground=self.CLR_STATUS_BAD if out_on else self.CLR_STATUS_OK)

        self._append_log(f"Connected to {addr}")
        self._append_log(f"*IDN? -> {idn}")
        self._append_log(f"OUTP? -> {outp}")
        if drained:
            self._append_log(f"Pre-connect :SYST:ERR? drained {len(drained)} error(s): {' | '.join(drained)}")
        else:
            self._append_log("Pre-connect :SYST:ERR? queue is clean (0, No error).")

        if out_on:
            self.banner_var.set("WARNING: Output is ON! Turn it OFF on the 6221 front panel before running.")
        else:
            self.banner_var.set("Ready. Output is OFF. Choose Step-by-Step or Run All and press Run Diagnostics.")

        self.report_data = build_report(
            visa_address=addr,
            idn=idn,
            mode=self.mode_var.get(),
            started_at=datetime.now().isoformat(timespec="seconds"),
            finished_at=None,
            pre_existing_errors=drained,
            baseline_compliance_v=None,
            restored_compliance_v=None,
            output_state_before=outp,
            output_state_after=None,
            steps=[],
        )
        self._update_json_preview()

    def _disconnect(self):
        self._stop_run()
        if self.session is not None:
            self.session.close()
            self.session = None
        self.visa_address = ""
        self.idn = ""
        self.idn_var.set("(not connected)")
        self.outp_var.set("OUTP?: unknown")
        self.outp_lbl.config(foreground=self.CLR_FG_LIGHT)
        self.conn_status_var.set("Disconnected")
        self.conn_status_lbl.config(foreground=self.CLR_STATUS_BAD)
        self.connect_btn.config(state="normal")
        self.disconnect_btn.config(state="disabled")
        self.run_btn.config(state="disabled")
        self.next_btn.config(state="disabled")
        self.apply_next_btn.config(state="disabled")
        self.stop_btn.config(state="disabled")

    # -- Diagnostic Execution ---------------------------------------------------

    def _start_run(self):
        if self.session is None:
            return
        if self.worker is not None and self.worker.is_alive():
            return

        mode = self.mode_var.get()
        self.stop_event.clear()
        self.next_event.clear()
        self.paused_for_next = False
        self.selected_step_index = None
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.progress["value"] = 0

        self.run_btn.config(state="disabled")
        self.disconnect_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.next_btn.config(state="disabled")
        self.apply_next_btn.config(state="disabled")

        self._append_log("-" * 68)
        self._append_log(f"Starting compliance diagnostics ({mode} mode)...")

        runner = ComplianceDiagnosticRunner(
            self.session,
            visa_address=self.visa_address,
            idn=self.idn,
            mode=mode,
            log_fn=lambda msg: self.msg_queue.put(("log", msg)),
        )

        def _work():
            def on_step(record, idx, total):
                self.msg_queue.put(("step", record, idx, total, runner.to_report()))

            def wait_next(record, idx, total):
                if mode != "step_by_step":
                    return True
                self.next_event.clear()
                self.msg_queue.put(("pause", record, idx, total))
                self.next_event.wait()
                return not self.stop_event.is_set()

            try:
                final_report = runner.run_all(
                    stop_event=self.stop_event,
                    on_step=on_step,
                    wait_next=wait_next,
                )
            except Exception as exc:
                runner.aborted = True
                runner.abort_reason = f"{type(exc).__name__}: {exc}"
                final_report = runner.to_report()
                self.msg_queue.put(("log", f"FATAL ERROR: {runner.abort_reason}"))
            self.msg_queue.put(("done", final_report))

        self.worker = threading.Thread(target=_work, daemon=True)
        self.worker.start()
        self.after_id = self.root.after(self.POLL_MS, self._poll_queue)

    def _next_step(self):
        if self.paused_for_next:
            self.paused_for_next = False
            self.next_btn.config(state="disabled")
            self.apply_next_btn.config(state="disabled")
            self.banner_var.set("Running next step...")
            self.next_event.set()

    def _apply_and_next(self):
        self._apply_observation()
        self._next_step()

    def _stop_run(self):
        self.stop_event.set()
        self.next_event.set()
        self.paused_for_next = False
        self.next_btn.config(state="disabled")
        self.apply_next_btn.config(state="disabled")

    def _poll_queue(self):
        self.after_id = None
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self._append_log(msg[1])
                elif kind == "step":
                    _k, record, idx, total, snapshot = msg
                    # Preserve any front-panel annotations already entered on earlier steps.
                    old_notes = {
                        s["index"]: (s["front_panel_error"], s["front_panel_error_text"])
                        for s in self.report_data.get("steps", [])
                    }
                    for s in snapshot["steps"]:
                        if s["index"] in old_notes:
                            s["front_panel_error"], s["front_panel_error_text"] = old_notes[s["index"]]
                    snapshot["summary"] = compute_summary(snapshot["steps"])
                    self.report_data = snapshot
                    self._upsert_tree_row(record)
                    self.progress["maximum"] = total
                    self.progress["value"] = idx
                    self._select_step_row(record["index"])
                    self._update_json_preview()
                elif kind == "pause":
                    _k, record, idx, total = msg
                    self.paused_for_next = True
                    self.next_btn.config(state="normal")
                    self.apply_next_btn.config(state="normal")
                    self.banner_var.set(
                        f"Step {idx}/{total} done ({record['command']}). "
                        "Check 6221 front panel, mark Yes/No + text below, then click Next Step."
                    )
                    self._select_step_row(record["index"])
                    self.fp_text_entry.focus_set()
                elif kind == "done":
                    final_report = msg[1]
                    old_notes = {
                        s["index"]: (s["front_panel_error"], s["front_panel_error_text"])
                        for s in self.report_data.get("steps", [])
                    }
                    for s in final_report["steps"]:
                        if s["index"] in old_notes:
                            s["front_panel_error"], s["front_panel_error_text"] = old_notes[s["index"]]
                    final_report["summary"] = compute_summary(final_report["steps"])
                    self.report_data = final_report
                    self._update_json_preview()
                    self._finish_run(final_report)
                    return
        except queue.Empty:
            pass
        if self.worker is not None and self.worker.is_alive():
            self.after_id = self.root.after(self.POLL_MS, self._poll_queue)

    def _finish_run(self, report):
        self.paused_for_next = False
        self.run_btn.config(state="normal" if self.session is not None else "disabled")
        self.disconnect_btn.config(state="normal" if self.session is not None else "disabled")
        self.stop_btn.config(state="disabled")
        self.next_btn.config(state="disabled")
        self.apply_next_btn.config(state="disabled")

        out_after = report["safety"].get("output_state_after")
        if out_after is not None:
            on = is_output_on_reply(out_after)
            self.outp_var.set(f"OUTP?: {out_after} ({'ON!' if on else 'OFF - safe'})")
            self.outp_lbl.config(foreground=self.CLR_STATUS_BAD if on else self.CLR_STATUS_OK)

        if report.get("aborted"):
            self.banner_var.set(f"Stopped / aborted: {report.get('abort_reason', '')}")
        else:
            s = report["summary"]
            self.banner_var.set(
                f"Done. DELT:PROT={s['delt_prot_accepted']} | CURR:COMP={s['curr_comp_accepted']} | "
                f"2182={s['k2182_present']} LPAS={s['k2182_lpas_supported']} DFIL={s['k2182_dfil_supported']} | "
                f"6221 AVER={s['k6221_aver_supported']}. "
                "Add any remaining front-panel notes, then click Copy JSON."
            )
            self._append_log("Diagnostics complete. Summary: " + json.dumps(s))

    # -- Treeview & Live Front-Panel Observation Editing ------------------------

    @staticmethod
    def _format_fp_flag(val) -> str:
        if val is True:
            return "YES"
        if val is False:
            return "No"
        return "-"

    def _upsert_tree_row(self, record: dict):
        iid = str(record["index"])
        reply_display = str(record.get("reply", ""))
        if record.get("comp_readback_raw") is not None:
            reply_display += f" | COMP?={record['comp_readback_raw']}"
        if record.get("readback_raw") is not None:
            reply_display += f" | RB={record['readback_raw']}"
        err_display = " | ".join(record.get("syst_errors", [])) or "0 (No error)"
        values = (
            record["index"],
            record["label"],
            record["command"] or "(skipped)",
            reply_display,
            err_display,
            self._format_fp_flag(record.get("front_panel_error")),
            record.get("front_panel_error_text", ""),
        )
        if self.tree.exists(iid):
            self.tree.item(iid, values=values)
        else:
            self.tree.insert("", "end", iid=iid, values=values)
        self.tree.see(iid)

    def _select_step_row(self, step_index: int):
        iid = str(step_index)
        if self.tree.exists(iid):
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self._load_observation_for_index(step_index)

    def _on_tree_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        try:
            idx = int(sel[0])
        except ValueError:
            return
        self._load_observation_for_index(idx)

    def _find_step(self, step_index: int):
        for step in self.report_data.get("steps", []):
            if step["index"] == step_index:
                return step
        return None

    def _load_observation_for_index(self, step_index: int):
        step = self._find_step(step_index)
        if step is None:
            return
        self._suppress_obs_events = True
        try:
            self.selected_step_index = step_index
            self.obs_step_var.set(f"Step #{step_index}: {step['label']}  [{step['command']}]")
            fp = step.get("front_panel_error")
            if fp is True:
                self.fp_choice_var.set("yes")
            elif fp is False:
                self.fp_choice_var.set("no")
            else:
                self.fp_choice_var.set("unchecked")
            self.fp_text_var.set(step.get("front_panel_error_text", ""))
        finally:
            self._suppress_obs_events = False

    def _apply_observation(self):
        if self._suppress_obs_events or self.selected_step_index is None:
            return
        step = self._find_step(self.selected_step_index)
        if step is None:
            return
        choice = self.fp_choice_var.get()
        if choice == "yes":
            step["front_panel_error"] = True
        elif choice == "no":
            step["front_panel_error"] = False
        else:
            step["front_panel_error"] = None
        step["front_panel_error_text"] = self.fp_text_var.get().strip()
        self.report_data["summary"] = compute_summary(self.report_data["steps"])
        self._upsert_tree_row(step)
        self._update_json_preview()

    # -- Cleanup ----------------------------------------------------------------

    def _on_closing(self):
        self._stop_run()
        if self.after_id is not None:
            try:
                self.root.after_cancel(self.after_id)
            except Exception:
                pass
            self.after_id = None
        if self.worker is not None and self.worker.is_alive():
            self.worker.join(timeout=2.0)
        if self.session is not None:
            self.session.close()
            self.session = None
        if self.rm is not None:
            try:
                self.rm.close()
            except Exception:
                pass
            self.rm = None
        self.root.destroy()


def main():
    root = tk.Tk()
    K6221ComplianceDiagnosticsGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
