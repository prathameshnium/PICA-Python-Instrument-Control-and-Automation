"""
Module: Novocontrol Alpha-AN Frequency Scan (headless)
Purpose: Command-line broadband dielectric frequency scan on a Novocontrol
         Alpha-AN mainframe with a ZG4 sample interface, over direct GPIB.
         Sweeps a WinDETA-style Start/End/Factor logarithmic list (default
         20 Hz x1.4 to 3 MHz) at fixed temperature and writes an 11-column
         WinDETA-compatible file (Tan(Delta) and Phi included).

         Commands are Novocontrol proprietary (not SCPI), taken from the
         Alpha-AN Impedance Analyzer manual.

         SAFETY: this script never uses DC bias -- DCV/DCE are never
         transmitted (the analyzer does have DC bias - see Instrument).
         Completion is SRQ-driven with a mandatory timeout, and
         every exit path drives the generator to a safe state before the VISA
         session is released.

Instrument: the lab system this script was written for, read from
         WinALPHA's auto-detect on 22 Oct 2026:
           Analyzer   Novocontrol ALPHA ("ALPHA, BETA Analyzer"), SN 284
           Interface  ZG4 sample cell interface, SN 284-0
           *IDN?      ALPHA Analyzer, Novocontrol Technologies,
                      6.25_200_40_284_ANB_16012009_G2
           GPIB       address 10 on the BDS PC's NI GPIB card; a Keysight
                      E4991B shares that bus at 17
           DC bias    +/-40 V, 70 mA: ANB = 20 MHz mainframe (AN) with
                      dc bias option B (novocontrol.de/php/ana_alpha_main.php);
                      not measured on this unit. Limits:
                      Alpha-A User's Manual, Issue 7/2019 Rev. 3.5, p. 173

         This script is deliberately self-contained (PICA convention): it
         duplicates the conversion and safety logic from
         Frequency_Scan_AlphaAN_GUI.py rather than importing it.

Example:
    python AlphaAN_FreqScan_Instrument_Control.py \
        --gpib-address GPIB0::10::INSTR --diameter 10.0 --thickness 1.0 \
        --filename sample01 --path ./data
"""

import argparse
import math
import os
import sys
import time
from datetime import datetime

import pyvisa


# --- Safety constants. NEVER raise these to "make it work". -----------------
# Generator span 3 uHz - 20 MHz: Alpha-A User's Manual, Issue 7/2019
# Rev. 3.5, p. 103 and p. 173.
FREQ_HW_MIN, FREQ_HW_MAX = 3e-6, 20e6
# ZG4 AC-voltage ceiling: 3 Vrms up to 4 MHz, 2 Vrms from 4 to 10 MHz (ZG4
# technical data chart - conservative reading), 1 Vrms above 10 MHz.
# Frequency-dependent, so enforced per-point.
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
MTM_MIN_S, MTM_MAX_S = 0.01, 1000.0
STATUS_RESULT_VALID = 2
STATUS_FATAL = frozenset({6})   # signal source disconnected -> abort sweep
STATUS_MEANINGS = {
    0: "Invalid (result buffer empty)",
    1: "Measurement still in progress",
    2: "Result valid",
    3: "Voltage V1 out of range for sample measurement (check ACV/sample)",
    4: "Current out of range for sample measurement (check ACV/sample)",
    5: "Voltage V1 out of range for reference measurement",
    6: "Signal source disconnected during measurement (hardware fault)",
}
ZG4_INTERFACE_CODE = 5          # INTTYP? reports a numeric code, not "ZG4"
SRQ_TIMEOUT_MEASURE_S = 120.0
# VISA timeouts are 32-bit milliseconds, so no wait may pass 4.29e6 s.
SRQ_TIMEOUT_MAX_S = 4.0e6
_REBOOTING_INSTS = set()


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


def _still_resetting(inst):
    """True if *RST was sent on inst and it has not yet rejoined the bus."""
    return inst is not None and id(inst) in _REBOOTING_INSTS

# Every Novocontrol executable command (ACV=, MTM=, GFR=, FRS=, ...) writes
# 'OK' or one of these error codes into the result buffer; the response MUST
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

EPS0_SI = 8.8541878128e-12   # F/m  - geometric capacitance C0
EPS0_CM = 8.8541878128e-14   # F/cm - so sigma lands in S/cm

# The Alpha's address on the BDS bus (WinALPHA auto-detect: "Address: 10").
# The Keysight E4991B shares that bus at 17; address 5 is not the Alpha.
DEFAULT_GPIB_ADDRESS = "GPIB0::10::INSTR"

# After *RST the Alpha drops off the GPIB bus while it reinitializes (no
# listener: every write fails with VI_ERROR_NLISTENERS, NI-488.2's ENOL) and
# only answers again some seconds later. Seen on hardware 22 Oct 2026: a
# fixed 1 s sleep was too short and MODE=IMP failed. Commands are retried on
# "no listeners" and on timeout, until this deadline. Through 64-bit
# Keysight VISA (23 Oct 2026) the first *IDN? after *RST hung for the whole
# session timeout (VI_ERROR_TMO), so each try gets a short timeout and a
# timed-out try is followed by a device clear. On one PC the Alpha
# answered 1.4 s after *RST through NI-488.2 and 4.1 s through 64-bit
# VISA. Same values as the GUI.
RESET_SETTLE_S = 2.0
RESET_READY_TIMEOUT_S = 60.0
RESET_RETRY_INTERVAL_S = 0.5
RESET_POLL_TIMEOUT_MS = 3000
CONNECT_READY_TIMEOUT_S = 15.0
# NLISTENERS: no listener at that address; the write put no byte on the bus,
# so it is the one GPIB error that is always safe to retry.
# TMO: the transfer did not complete in time; part of a command may have
# reached the device, so it is retried only after a device clear.
VI_ERROR_NLISTENERS = -1073807265
VI_ERROR_TMO = -1073807339


def acv_ceiling(freq_hz):
    """ZG4 AC-voltage ceiling (Vrms) at a given frequency."""
    if freq_hz <= ACV_FREQ_MID_HZ:
        return ACV_MAX_LOW_FREQ
    if freq_hz <= ACV_FREQ_BREAK_HZ:
        return ACV_MAX_MID_FREQ
    return ACV_MAX_HIGH_FREQ


def exec_cmd(inst, cmd):
    """Send one executable command and consume its 'OK' acknowledgment.

    Raises RuntimeError on an error-code answer. Never use for MST (which
    leaves no buffered ack) or for queries.
    """
    resp = inst.query(cmd).strip(" \t\r\n\x00\x10")
    if resp != "OK":
        meaning = CMD_ERROR_MEANINGS.get(resp, "unrecognized response")
        raise RuntimeError(
            f"Command {cmd!r} failed: instrument answered {resp!r} "
            f"({meaning})."
        )


def exec_tolerant(inst, cmd):
    """exec_cmd for shutdown paths: never raises, reports success."""
    try:
        resp = inst.query(cmd).strip(" \t\r\n\x00\x10")
    except Exception as e:
        print(f"  Warning: {cmd} failed during shutdown: {e}")
        return False
    if resp != "OK":
        print(f"  Warning: {cmd} answered {resp!r} during shutdown.")
        return False
    return True


def status_message(status):
    """Human-readable meaning of a ZRE? status code."""
    return STATUS_MEANINGS.get(status, f"unknown status {status}")


def parse_inttyp(response):
    """Interface code from an 'INTTYP=<code> <serial>' response (ZG4 = 5)."""
    text = response.strip(" \t\r\n\x00\x10")
    if "=" in text:
        text = text.split("=", 1)[1]
    return int(text.split()[0])

# Zp BEFORE Sig, matching the WinDETA export paired with the mes_def
# (../data_file_for_ref/Fscan_data_Novo_Windeta.dat) and the GUI program.
# Tan(Delta) follows Eps'' and the phase angle closes the row: the same
# 11-column layout as Frequency_Scan_AlphaAN_GUI.py.
WINDETA_HEADER = (
    " Freq. [Hz]\t Eps'    \t Eps''   \t Tan(Delta)\t Modulus'  \t"
    " Modulus''  \t Zp' [Ohms]\t Zp'' [Ohms]\t Sig' [S/cm]\t Sig'' [S/cm]\t"
    " Phi [Deg]"
)

# WinDETA "Measurement Points by Steps", logarithmic division: Start, End
# and Factor in, list out. Same defaults as the GUI Fscan (today's WinDETA
# Fscan list: 20 Hz x1.4 to 3 MHz, 37 points). Override with --start,
# --end and --factor.
START_HZ = 20.0
END_HZ = 3e6
FACTOR = 1.4
# Sanity cap only: at ~1 s per point this is already a 15+ minute sweep.
FREQ_MAX_POINTS = 1000


def build_log_frequency_list(start, end, factor):
    """WinDETA logarithmic value list: start, start*factor, start*factor^2 ...
    while short of End, then End itself as the last point (WinDETA help:
    the multiplier is constant 'except the last point').

    Each point is start*factor^k rounded to 7 significant digits, the
    precision WinDETA stores. start > end gives a descending list (divide
    by factor). Raises ValueError with a readable reason. Copied from
    Frequency_Scan_AlphaAN_GUI.py.
    """
    for name, v in (("Start", start), ("End", end), ("Factor", factor)):
        if not math.isfinite(v):
            raise ValueError(f"{name} is not a finite number.")
    for name, v in (("Start", start), ("End", end)):
        if not (FREQ_HW_MIN <= v <= FREQ_HW_MAX):
            raise ValueError(
                f"{name} {v:g} Hz is outside the Alpha-AN range "
                f"{FREQ_HW_MIN:g} Hz to {FREQ_HW_MAX:g} Hz."
            )
    if factor <= 1.0:
        raise ValueError("Factor must be greater than 1 (e.g. 1.4).")
    if start == end:
        raise ValueError("Start and End are the same frequency.")
    step = factor if end > start else 1.0 / factor
    rising = end > start
    values = []
    k = 0
    while True:
        f = float(f"{start * step ** k:.6e}")
        # Stop once the next point reaches End (1e-9 slack: no duplicate
        # End when the series lands on it exactly, e.g. 20 Hz x10 to 2 MHz).
        if (f >= end * (1 - 1e-9)) if rising else (f <= end * (1 + 1e-9)):
            break
        if values and f == values[-1]:
            raise ValueError(
                f"Factor {factor:g} is too close to 1: points repeat at "
                f"7-digit resolution. Use a larger factor."
            )
        values.append(f)
        k += 1
        if len(values) >= FREQ_MAX_POINTS:
            raise ValueError(
                f"Factor {factor:g} gives more than "
                f"{FREQ_MAX_POINTS} points; use a larger factor."
            )
    values.append(float(end))
    return tuple(values)


# The default sweep, built once from the constants above.
FREQUENCIES_HZ = build_log_frequency_list(START_HZ, END_HZ, FACTOR)
assert all(FREQ_HW_MIN <= f <= FREQ_HW_MAX for f in FREQUENCIES_HZ)


def compute_c0(diameter_mm, thickness_mm):
    """Geometric (empty-cell) capacitance of a round-plate electrode, in F."""
    if not (math.isfinite(diameter_mm) and diameter_mm > 0
            and math.isfinite(thickness_mm) and thickness_mm > 0):
        raise ValueError("Diameter and thickness must both be finite and positive.")
    area = math.pi * ((diameter_mm * 1e-3) / 2.0) ** 2
    return EPS0_SI * area / (thickness_mm * 1e-3)


def parse_zre(response):
    """Parse 'ZRE=Zs' Zs'' freq status ref' into a 5-tuple.

    Responses terminate on EOI plus an EOS byte, so strip trailing
    CR/NUL/DLE that .strip() would miss. A bare 'CR' means Recalibrate.
    """
    text = response.strip(" \t\r\n\x00\x10")
    if "=" in text:
        text = text.split("=", 1)[1]
    fields = text.replace(",", " ").split()
    if fields and fields[0].upper() == "CR":
        raise RuntimeError(
            "Instrument returned 'CR' (Recalibrate): load-short correction "
            "(ZSLCAL=1) is on but no load-short calibration is stored. Run a "
            "load-short calibration, or disable ZSLCAL."
        )
    if len(fields) < 5:
        raise ValueError(f"Malformed ZRE? response: {response!r}")
    return (
        float(fields[0]), float(fields[1]), float(fields[2]),
        int(float(fields[3])), int(float(fields[4])),
    )


def impedance_to_dielectric(zr, zi, f_actual, c0):
    """Convert one complex-impedance point to the nine WinDETA quantities.

    Z* = R + jX with R = Zs', X = Zs''.  eps* = eps' - i*eps''.
    Returns (f, eps', eps'', M', M'', Zp', Zp'', sig', sig'').

    The Zp' / Zp'' columns are the PARALLEL-equivalent impedance (1/G, 1/B),
    NOT series R / X -- verified against a WinDETA export to < 1e-5.
    """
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
    # WinDETA's sigma* = i*w*eps0*(eps* - 1): the vacuum displacement is
    # subtracted, so sig'' uses (eps' - 1), NOT eps'. Verified against the
    # reference exports in ../data_file_for_ref (12% off at 10 MHz otherwise).
    sig2 = -omega * EPS0_CM * (eps1 - 1.0)

    # Parallel-equivalent impedance (1/G, 1/B), matching WinDETA.
    zr_safe = zr if zr != 0 else 1e-20
    zi_safe = zi if zi != 0 else 1e-20
    zp1 = z_mag_sq / zr_safe
    zp2 = -z_mag_sq / zi_safe

    return (f_actual, eps1, eps2, m1, m2, zp1, zp2, sig1, sig2)


def loss_phase_cp_g(zr, zi, f_actual):
    """The extra WinDETA columns plus Cp, G: (tan_delta, phi_deg, Cp, G).

        tan(delta) = eps''/eps' = -R/X     (WinDETA 'Tan(Delta)')
        phi        = atan2(X, R) in deg    (phase of Z, negative for a
                                            capacitor)
        Cp = B/w = -X / (w*|Z|^2)          parallel capacitance, F
        G  = R / |Z|^2                     parallel conductance, S

    Geometry-independent. Only tan_delta and phi are written here. Copied
    from Frequency_Scan_AlphaAN_GUI.py.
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


def windeta_row(row, extra):
    """impedance_to_dielectric's 9-tuple + loss_phase_cp_g's 4-tuple -> the
    11 values in WINDETA_HEADER order (Tan(Delta) after Eps'', Phi last).
    Same order as file_rows in Frequency_Scan_AlphaAN_GUI.py."""
    tan_d, phi_deg = extra[0], extra[1]
    return tuple(row[:3]) + (tan_d,) + tuple(row[3:]) + (phi_deg,)


def abort_and_diagnose(inst):
    """MBK first, then ZTSTAT? exactly once.

    ZTSTAT? is a post-fault diagnostic only: the manual warns that querying
    it during a measurement adds bus traffic and degrades point accuracy.
    Calling it here is safe because MBK has already stopped the task.
    """
    try:
        # MBK is an executable command: read its ack, but tolerate a
        # non-OK answer - we are already in a fault path.
        inst.query("MBK")
    except Exception as e:
        return f"MBK failed: {e}"
    try:
        return inst.query("ZTSTAT?").strip(" \t\r\n\x00\x10")
    except Exception as e:
        return f"ZTSTAT? failed: {e}"


def wait_for_srq(inst, timeout_s, context):
    """Block until SRQ, then clear the request. Abort + diagnose on timeout."""
    left = float(timeout_s)
    try:
        # 1 s slices: Python sees Ctrl+C only between two VISA calls, and a
        # point below 1 Hz can last minutes or hours.
        while True:
            step = min(1.0, left)
            try:
                inst.wait_for_srq(max(1, int(step * 1000)))
                break
            except Exception as exc:
                if not (isinstance(exc, TimeoutError)
                        or visa_error_code(exc) == VI_ERROR_TMO):
                    raise
            left -= step
            if left <= 0:
                raise TimeoutError("no SRQ")
    except Exception as exc:
        state = abort_and_diagnose(inst)
        raise TimeoutError(
            f"No SRQ within {timeout_s:.0f} s during {context}. "
            f"Aborted (MBK). ZTSTAT? reports: {state}. Underlying: {exc}"
        )
    stb = inst.read_stb()
    if not stb & 0x01:
        print(f"  WARNING: SRQ during {context} with STB=0x{stb:02X}.")
    return stb


def safe_state(inst):
    """Drive the generator to the defined safe idle state. Never raises.

    MBK (abort) -> ACV=0 (park generator) -> ZCONSPL=0 (current input to
    high impedance).
    """
    if inst is None or _still_resetting(inst):
        return
    for cmd in ("MBK", "ACV=0", "ZCONSPL=0"):
        exec_tolerant(inst, cmd)


def shutdown(inst):
    """Safe-state, reset, release. Never leaves the analyzer driving."""
    if inst is None:
        return
    try:
        if not _still_resetting(inst):
            safe_state(inst)
            try:
                # *RST parks the generator (ACV=0, DCE=0) and PRESERVES the
                # stored calibration tables.
                inst.write("*RST")
                time.sleep(0.2)
            except Exception as e:
                print(f"  Warning: *RST failed ({e}); escalating to RSTH.")
                try:
                    inst.write("RSTH")
                    time.sleep(0.5)
                except Exception as e2:
                    print(f"  Warning: RSTH also failed: {e2}")
    finally:
        _REBOOTING_INSTS.discard(id(inst))
        try:
            inst.close()
            print("  Alpha-AN connection closed.")
        except Exception as e:
            print(f"  Warning closing VISA session: {e}")


def visa_error_code(exc):
    """The VISA status code carried by a pyvisa VisaIOError, else None."""
    code = getattr(exc, "error_code", None)
    return int(code) if code is not None else None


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


def open_alpha(rm, address):
    """Open the session and confirm it is an Alpha with a ZG4.

    Returns (inst, idn, code). Until *IDN? has identified a Novocontrol
    Alpha, a failure releases the session WITHOUT sending a single command:
    a wrong address (e.g. the E4991B at 17) must never receive the Alpha
    shutdown sequence (MBK, ACV=0, ZCONSPL=0, *RST). Only a confirmed Alpha
    that then fails the handshake goes through shutdown().
    """
    inst = rm.open_resource(address)
    try:
        inst.timeout = 60000
        # The Alpha-AN terminates on EOI (plus an EOS byte) and accepts
        # commands on EOI only -- no newline terminator.
        inst.read_termination = ""
        inst.write_termination = ""
        inst.send_end = True
        idn = query_idn_until_answered(
            inst, CONNECT_READY_TIMEOUT_S, "while connecting").strip()
        if not any(k in idn.upper() for k in ("ALPHA", "NOVOCONTROL")):
            raise ConnectionError(
                f"{address} answered {idn!r}, which is not a Novocontrol "
                f"Alpha. Check the address.")
    except Exception:
        try:
            inst.close()
        except Exception:
            pass
        raise

    try:
        # INTTYP? reports a numeric interface code; the ZG4 is code 5.
        code = parse_inttyp(inst.query("INTTYP?"))
        if code != ZG4_INTERFACE_CODE:
            raise ConnectionError(
                f"Expected a ZG4 sample interface (INTTYP code "
                f"{ZG4_INTERFACE_CODE}), got code {code}."
            )
        inst.read_stb()   # clear any stale status on the bus
    except Exception:
        shutdown(inst)
        raise
    return inst, idn, code


def query_idn_until_answered(inst, timeout_s, situation):
    """*IDN?, repeated while the Alpha is away reinitializing.

    Retries VI_ERROR_NLISTENERS (nothing reached the bus) and VI_ERROR_TMO
    (followed by a device clear), each try on a short timeout; the session
    timeout is restored afterwards. Any other error is raised at once.
    Copied from Frequency_Scan_AlphaAN_GUI.py (_query_idn_until_answered).
    """
    start = time.monotonic()
    session_timeout = inst.timeout
    inst.timeout = RESET_POLL_TIMEOUT_MS
    try:
        while True:
            try:
                # The Alpha ends its ID text with a NUL (lab, 23 Oct and 28 Dec 2026);
                # Python 3.10 cannot write that to a CSV file.
                return inst.query("*IDN?").strip(" \t\r\n\x00\x10")
            except Exception as exc:
                code = visa_error_code(exc)
                if code not in (VI_ERROR_NLISTENERS, VI_ERROR_TMO):
                    raise
                elapsed = time.monotonic() - start
                kind = ("no listener" if code == VI_ERROR_NLISTENERS
                        else "timeout")
                print(f"  Waiting for the Alpha {situation}: "
                      f"{elapsed:.1f} s, {kind}.")
                if code == VI_ERROR_TMO:
                    try:
                        inst.clear()
                    except Exception as clear_exc:
                        print(f"  Device clear failed: {clear_exc}")
                if elapsed >= timeout_s:
                    raise ConnectionError(
                        f"The Alpha did not rejoin the GPIB bus within "
                        f"{timeout_s:.0f} s {situation}. Last error: "
                        f"{exc}") from exc
            time.sleep(RESET_RETRY_INTERVAL_S)
    finally:
        inst.timeout = session_timeout


def reset_and_set_impedance_mode(inst, timeout_s=RESET_READY_TIMEOUT_S):
    """*RST, wait until the Alpha answers again, then MODE=IMP.

    *RST leaves no Novocontrol ack. The first *IDN? goes out after
    RESET_SETTLE_S and is repeated until it is answered - the same
    handshake JUMP uses after *RST, including its extra 1 s settle before
    MODE=IMP. Copied from Frequency_Scan_AlphaAN_GUI.py
    (_reset_and_set_impedance_mode).
    """
    _REBOOTING_INSTS.add(id(inst))
    try:
        inst.write("*RST")
    except Exception:
        _REBOOTING_INSTS.discard(id(inst))
        raise
    start = time.monotonic()
    time.sleep(RESET_SETTLE_S)
    query_idn_until_answered(inst, timeout_s, "after *RST")
    _REBOOTING_INSTS.discard(id(inst))
    print(f"*RST complete; Alpha answering after "
          f"{time.monotonic() - start:.1f} s.")
    time.sleep(1.0)
    exec_cmd(inst, "MODE=IMP")


def validate(acv, mtm, wire_mode, diameter, thickness,
             frequencies=FREQUENCIES_HZ):
    """Reject anything unsafe BEFORE a byte reaches the instrument."""
    if not frequencies:
        raise ValueError("Frequency list is empty.")
    for f in frequencies:
        if not (math.isfinite(f) and FREQ_HW_MIN <= f <= FREQ_HW_MAX):
            raise ValueError(f"Frequency {f} Hz outside the Alpha-AN range.")
    max_acv = min(acv_ceiling(f) for f in frequencies)
    if not (math.isfinite(acv) and 0.0 < acv <= max_acv):
        raise ValueError(
            f"AC voltage {acv} Vrms outside 0 < V <= {max_acv} Vrms "
            f"(frequency-dependent ZG4 ceiling)."
        )
    if not (math.isfinite(mtm) and MTM_MIN_S <= mtm <= MTM_MAX_S):
        raise ValueError(
            f"Integration time {mtm} s outside {MTM_MIN_S}-{MTM_MAX_S} s."
        )
    if str(wire_mode) not in ("2", "3", "4"):
        raise ValueError("Wire mode must be 2, 3 or 4.")
    if not (math.isfinite(diameter) and diameter > 0
            and math.isfinite(thickness) and thickness > 0):
        raise ValueError("Diameter and thickness must both be finite and positive.")


def set_up(inst, args, previous=None):
    """*RST and every setting of a scan. Returns the check that each point
    must pass (AlphaRestartCheck)."""
    # *RST preserves the stored calibration tables; it only resets
    # operating parameters. A scan therefore runs on the previous REF
    # calibration, by design. Run REF from the GUI when it is stale.
    # *RST is IEEE-488.2 common: it leaves NO Novocontrol ack, and the
    # Alpha drops off the bus until it has reinitialized.
    reset_and_set_impedance_mode(inst)

    # Settings AFTER the reset: *RST (and ZRUNCAL) reset ACV and MTM.
    # exec_cmd consumes each command's mandatory 'OK' acknowledgment,
    # which also fully synchronizes the bus (no settle sleeps needed).
    # ZREFMODE=-3 = auto reference mode, up to 3 caps (verified).
    exec_cmd(inst, "ZREFMODE=-3")
    exec_cmd(inst, "ZLLCOR=1")
    exec_cmd(inst, "ZSLCAL=1")
    exec_cmd(inst, f"FRS={args.wire_mode}")
    exec_cmd(inst, "DRS=0 0")
    exec_cmd(inst, f"ACV={args.acv:.6g}")
    exec_cmd(inst, f"MTM={args.mtm:.6g}")
    # DCV / DCE are NEVER sent: this script does not use DC bias.
    # "Low capacity open calibration" has no analyzer command - it is a
    # host-software correction (not implemented here), matching the
    # WinDETA mes_def's "Off" by construction.
    return AlphaRestartCheck(args.acv, previous, args)


def measure_point(inst, freq, mtm, check):
    """One point -> (Zs', Zs'', f_actual, status, ref). Raises AlphaRestarted
    or AlphaNotChecked when the point may not be used as it is."""
    check.before_point(inst)
    exec_cmd(inst, f"GFR={freq:.6e}")
    check.before_start(inst, freq)
    inst.read_stb()   # clear stale status before triggering
    # MST: the answer is not read (see CMD_ERROR_MEANINGS);
    # completion is SRQ + ZRE? (Alpha-A manual, p. 88).
    inst.write("MST")
    try:
        wait_for_srq(inst, point_timeout_s(freq, mtm),
                     f"measurement at {freq:.6g} Hz")
    except TimeoutError as exc:
        # After a restart during the point no SRQ ever comes.
        if "MBK failed" not in str(exc):
            check.after_timeout(inst, freq)
        raise
    result = parse_zre(inst.query("ZRE?"))
    check.after_point(inst, freq, result)
    return result


def measure_until_checked(inst, args, freq, check):
    """measure_point, and again after a full set-up if the Alpha has
    restarted: the session still works then. Returns (result, check)."""
    for _ in range(ALPHA_RESTART_TRIES):
        try:
            return measure_point(inst, freq, args.mtm, check), check
        except AlphaNotChecked as exc:
            print(f"  WARNING: {exc} The point is kept.")
            return exc.result, check
        except AlphaRestarted as exc:
            print(f"  WARNING: {exc} All settings are sent again, then the "
                  f"point is measured again.")
        check = set_up(inst, args, check)
    print(f"  WARNING: the Alpha restarted {ALPHA_RESTART_TRIES} times at "
          f"{freq:.6g} Hz; no value for this point.")
    return (float("nan"), float("nan"), freq, 0, 0), check


def main():
    parser = argparse.ArgumentParser(
        description="Novocontrol Alpha-AN broadband frequency scan"
    )
    parser.add_argument("--gpib-address", default=DEFAULT_GPIB_ADDRESS,
                        help="VISA resource string of the Alpha-AN mainframe")
    parser.add_argument("--filename", default="AlphaAN_FreqScan",
                        help="Base name of the output file")
    parser.add_argument("--path", default=".", help="Output directory")
    parser.add_argument("--comment", default="Alpha-AN frequency scan",
                        help="Free text for the WinDETA header line")
    parser.add_argument("--acv", type=float, default=1.0,
                        help="AC voltage in Vrms")
    parser.add_argument("--mtm", type=float, default=0.5,
                        help="Integration time in seconds")
    parser.add_argument("--wire-mode", default="2", choices=["2", "3", "4"],
                        help="ZG4 wire mode (FRS)")
    parser.add_argument("--diameter", type=float, required=True,
                        help="Electrode diameter in mm")
    parser.add_argument("--thickness", type=float, required=True,
                        help="Sample thickness in mm")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="Initial settling delay in seconds")
    parser.add_argument("--start", type=float, default=START_HZ,
                        help="First frequency in Hz (WinDETA Start)")
    parser.add_argument("--end", type=float, default=END_HZ,
                        help="Last frequency in Hz (WinDETA End)")
    parser.add_argument("--factor", type=float, default=FACTOR,
                        help="Multiplier between points (WinDETA Factor)")
    args = parser.parse_args()

    freqs = build_log_frequency_list(args.start, args.end, args.factor)
    validate(args.acv, args.mtm, args.wire_mode, args.diameter,
             args.thickness, freqs)
    if not (math.isfinite(args.delay) and args.delay >= 0):
        raise ValueError(f"Delay must be finite and non-negative (got {args.delay}).")
    print(f"{len(freqs)} points, {freqs[0]:g} Hz - {freqs[-1]:g} Hz "
          f"(x{args.factor:g})")
    c0 = compute_c0(args.diameter, args.thickness)
    print(f"C0 = {c0:.5e} F")

    os.makedirs(args.path, exist_ok=True)
    stamp = datetime.now()
    out_path = os.path.join(
        args.path,
        f"{args.filename}_{stamp.strftime('%Y%m%d_%H%M%S')}_AlphaAN.txt",
    )

    inst = None
    try:
        rm = pyvisa.ResourceManager()
        # open_alpha releases the session itself on any handshake failure
        # (without a command byte unless the Alpha is confirmed), so inst
        # stays None here and the handlers below send nothing.
        inst, idn, code = open_alpha(rm, args.gpib_address)
        print(f"Connected: {idn} | ZG4 interface code {code}")

        check = set_up(inst, args)

        # Date/time matching the WinDETA export style: space-padded day,
        # zero-padded month and minute (e.g. " 9.07.2026, 20:00").
        date_str = f"{stamp.day:2d}.{stamp.month:02d}.{stamp.year}"
        time_str = f"{stamp.hour}:{stamp.minute:02d}"
        # newline="\r\n": WinDETA exports use CRLF on every platform.
        with open(out_path, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write(f"{args.comment}, {date_str}, {time_str}\n")
            fh.write(f"Fixed value(s) :  AC Volt  [Vrms]={args.acv:.4e}\n")
            fh.write(WINDETA_HEADER + "\n")

        if args.delay > 0:
            time.sleep(args.delay)

        n_flagged = 0
        for i, freq in enumerate(freqs, 1):
            (zr, zi, f_actual, status, ref), check = measure_until_checked(
                inst, args, freq, check)

            if status != STATUS_RESULT_VALID:
                if status in STATUS_FATAL:
                    raise RuntimeError(
                        f"f={freq:.6g} Hz: {status_message(status)} "
                        f"(status {status})."
                    )
                n_flagged += 1
                print(f"[{i:3d}/{len(freqs)}] {freq:12.4g} Hz "
                      f"-> {status_message(status)} (status {status}), "
                      f"discarded")
                continue

            # Convert with the ACTUAL frequency the analyzer used.
            row = windeta_row(impedance_to_dielectric(zr, zi, f_actual, c0),
                              loss_phase_cp_g(zr, zi, f_actual))
            with open(out_path, "a", encoding="utf-8", newline="\r\n") as fh:
                fh.write("\t".join(f"{v:.5e}" for v in row) + "\n")
                fh.flush()
                os.fsync(fh.fileno())

            print(f"[{i:3d}/{len(freqs)}] {f_actual:12.4g} Hz "
                  f"| eps' {row[1]:.4e} | eps'' {row[2]:.4e} "
                  f"| tan d {row[3]:.4e}")

        print(f"\nSweep complete. {n_flagged} point(s) discarded.")
        print(f"Data written to: {out_path}")

    except Exception as e:
        # Fail safe on any comms loss or measurement fault: shutdown() in
        # finally drives safe_state(inst), resets, and closes once.
        print(f"\nERROR: {e}", file=sys.stderr)
        raise
    finally:
        shutdown(inst)


if __name__ == "__main__":
    main()
