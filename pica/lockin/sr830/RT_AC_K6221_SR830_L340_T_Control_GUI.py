"""
===============================================================================
 PROGRAM:      AC R-T (T Control) - Keithley 6221 + SR830 + Lakeshore 340
 MODULE:       RT_AC_K6221_SR830_L340_T_Control_GUI.py
               Port of RT_AC_K6221_SR830_L350_T_Control_GUI.py to the Model 340
               command set. Only the Lake Shore side changed; the 6221
               and SR830 logic is byte-for-byte the L350 module's.

               WHAT IS DIFFERENT FROM THE MODEL 350 VERSION, AND WHY
               -----------------------------------------------------
               * No *RST is ever sent. On a 340 "*RST sets controller
                 parameters to power-up settings" (340 manual, printed
                 9-24): it disables the control loop and resets the
                 setpoint and ramp. Only *CLS is sent, at Start.
               * Control Loop 1 is enabled explicitly at Start with
                 "CSET 1,<input>,1,1" and verified with "CSET? 1"
                 (printed 9-31). A 340 loop is DISABLED from the factory
                 and the heater stays off until CSET turns it on. The
                 loop is put in Manual PID mode with "CMODE 1,1" and
                 verified with "CMODE? 1" (printed 9-29).
               * "CLIMIT? 1" (printed 9-28) is read at connect and at
                 Start: setpoint limit, slope limits, max current code
                 (1 = 0.25 A, 2 = 0.5 A, 3 = 1 A, 4 = 2 A, 5 = user) and
                 max heater range. A start, end or cutoff temperature
                 above the setpoint limit is refused at Start, and so is
                 a heater range above the CLIMIT max range. The 350's
                 HTRSET and TLIMIT do not exist on a 340 and are not
                 sent; the heater resistance / max current live in
                 CLIMIT and CDISP there and are left as set on the
                 front panel.
               * RANGE takes no output number: "RANGE <0-5>" / "RANGE?"
                 (printed 9-40 / 9-41), verified after every write. The
                 350 form "RANGE 1,<n>" is a syntax error on a 340. The
                 Off/Low/Medium/High names keep their 350-era codes
                 (0/2/4/5) and the numeric codes 0-5 are offered too.
               * HTR? takes no argument and reports Loop 1 in percent
                 (printed 9-33). It is shown on the status line during
                 the ramp; the data-file columns are unchanged.
               * The ramp is pinned: "RAMP 1,0,0"; "SETP 1,<T now>";
                 heater range; "RAMP 1,1,<rate>"; "SETP 1,<target>". A
                 340 ramps from the CURRENT SETPOINT, not from the
                 temperature. The rate is validated to 0.1-100 K/min
                 (the 350 file allowed 0.001).
               * HTRST? (heater error: 0 ok, 5 open load, 6 load below
                 10 ohm) is read with every temperature poll and logged
                 once whenever it changes: beep + status line, never a
                 dialog, so an unattended run is not blocked.
               * RDGST? <input> is read with every temperature sample
                 (printed 9-41). A non-zero status (invalid, old,
                 under/over range, units zero/overrange) is logged with
                 the reading, lands in the data row's flags column, and
                 such a sample never drives the stabilisation test, the
                 cutoff test or the end-of-ramp test.
               * Inputs A and B exist on a base Model 340; C and D need
                 the 3462 option card. The combobox offers A/B/C/D,
                 default A, exactly as before.
               * The connection is accepted only if *IDN? contains
                 MODEL340 (the 350 file accepted any LSCI reply). The
                 default address is GPIB1::19::INSTR, the lab's 340
                 since 3 Sep 2026, and a scan pre-selects a "::19::"
                 resource when it finds one. Nothing is auto-picked by
                 any other address.
               * MODE is not sent (the 350 file did not send it either).

               Lake Shore commands used, all from the Model 340 User's
               Manual, Chapter 9: *IDN?, *CLS, CSET / CSET? (9-31),
               CMODE / CMODE? (9-29), CLIMIT? (9-28), RANGE / RANGE?
               (9-40 / 9-41), HTR? (9-33), HTRST?, RAMP, SETP,
               KRDG? <input>, RDGST? <input> (9-41).
 PURPOSE:      AC resistance against temperature, with this module driving
               the Lakeshore 340 ramp. Four-probe R(T) at one fixed
               frequency and current amplitude.

               HOW THE RESISTANCE IS OBTAINED
               ------------------------------
               The 6221 is a true current source, so the current through the
               sample is known from the setting and not from a measurement.
               SOUR:WAVE:AMPL is a PEAK amplitude (6221 manual 7-7) while the
               SR830 reports the RMS amplitude of the fundamental it detects,
               so the two are brought to the same convention before they are
               divided:

                   I_rms = I_peak / sqrt(2)
                   R     = X / I_rms          <- the in-phase, resistive part

               X is the component in phase with the current. The magnitude
               sqrt(X^2+Y^2) is logged beside it because it also carries the
               out-of-phase part and the noise: the two agreeing to within a
               fraction of a percent is the evidence that the phasing is right
               and the contact is ohmic.

               THE TRIGGER LINK CABLE IS NOT OPTIONAL
               --------------------------------------
               A lock-in only measures at the frequency of its reference. The
               6221 does not put out a sine reference, but it does put out a
               1 us TTL phase-marker pulse on the trigger link, once per cycle
               (6221 manual 7-9). That pulse is the reference:

                   6221 TRIGGER LINK (line 3, through a trigger-link to BNC
                   adapter)  ->  SR830 REF IN
                   SR830: FMOD 0 (external), RSLP 1 (TTL rising edge), HARM 1

               Every point reads LIAS? and compares the SR830's FREQ? against
               the frequency programmed into the 6221, so an unplugged
               reference shows up as an error rather than as a plausible
               looking resistance.

               TEMPERATURE
               -----------
               This module DRIVES the temperature. It stabilises at the start
               temperature, arms SETP and RAMP on the Lakeshore 340, opens the
               heater, and logs all the way along the ramp. The heater is put
               back to off when the run ends, is stopped, or throws -- in the
               same thread that opened it, on every exit path. A safety cutoff
               beyond the end temperature stops the run if the ramp overshoots.
 REFERENCES:   SR830 manual ch.5 "Remote Programming"
                 https://www.thinksrs.com/downloads/pdfs/manuals/SR830m.pdf
               Model 6220/6221 Reference Manual, Section 7 "Wave Functions"
               Lake Shore Model 340 User's Manual, ch.9 "Remote Operation"
 AUTHOR:       Prathamesh Deshmukh
 VERSION:      V: 1.0
===============================================================================
"""

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, filedialog, messagebox, scrolledtext, Canvas
import ctypes
import math
import os
import time
import threading
import queue
import traceback
from collections import deque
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


# --- Pillow for Logo Image ---
try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# --- Packages for Back end ---
try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False

import runpy
from multiprocessing import Process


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
    """Execute a script with runpy in its own directory, in a new process."""
    try:
        os.chdir(os.path.dirname(script_path))
        import sys
        sys.argv = [script_path] + list(argv or [])
        runpy.run_path(script_path, run_name="__main__")
    except Exception as e:
        print(f"--- Sub-process Error in {os.path.basename(script_path)} ---")
        print(e)
        print("-------------------------")


def _utility_path(name):
    """Absolute path to one of the shared utility GUIs beside this package."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    # Two levels up from this module's folder is the pica package root.
    return os.path.join(script_dir, "..", "..", "utils", name)


def launch_plotter_utility():
    """Finds and launches the plotter utility script in a new process."""
    try:
        plotter_path = _utility_path("PlotterUtil_GUI.py")
        if not os.path.exists(plotter_path):
            messagebox.showerror(
                "File Not Found",
                f"Plotter utility not found at expected path:\n{plotter_path}")
            return
        Process(target=run_script_process, args=(plotter_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch Plotter Utility: {e}")


def launch_gpib_scanner():
    """Finds and launches the GPIB scanner utility in a new process."""
    try:
        scanner_path = _utility_path("GPIB_Instrument_Scanner_GUI.py")
        if not os.path.exists(scanner_path):
            messagebox.showerror(
                "File Not Found",
                f"GPIB Scanner not found at expected path:\n{scanner_path}")
            return
        Process(target=run_script_process, args=(scanner_path,)).start()
    except Exception as e:
        messagebox.showerror(
            "Launch Error", f"Failed to launch GPIB Scanner: {e}")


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


def diagnose_connection_failure(what, address, error):
    """A clean diagnosis, not a traceback."""
    return [
        "Could not talk to the %s at '%s'." % (what, address),
        "Details: %s" % error,
        "Check that:",
        "  - the instrument is powered on and the GPIB cable is seated,",
        "  - the address matches the address set on the instrument itself,",
        "  - NI-488.2 / NI-VISA or the Keysight IO Libraries are installed,",
        "  - no other program is currently holding the GPIB board.",
    ]

PROGRAM_VERSION = "1.0"
MODULE_NAME = "RT_AC_K6221_SR830_L340_T_Control_GUI.py"
PROGRAM_TITLE = "AC R-T (T Control) - Keithley 6221 + SR830 + Lakeshore 340"
FILE_SUFFIX = "AC_RT_Control"

# One line for the file header, saying what the run actually was.
MEASUREMENT_DESCRIPTION = (
    "AC R(T) along a Lakeshore 340 ramp driven by this module")

# The hint above the drive boxes, and the axis labels the detector
# decides.
DRIVE_HINT = (
    "One frequency and one current amplitude, held for the whole "
    "ramp. Pick them with the AC I-V and frequency scan modules "
    "first.")
VOLTAGE_AXIS_LABEL = "X, in phase"
SUB_AXIS_KEY = "theta"
SUB_AXIS_LABEL = "Theta (deg)"

INFO_TEXT = (
    "Program: AC R-T, active temperature control\n"
    "Instruments: Keithley 6221 (AC current), SRS SR830\n"
    "  (voltage), Lakeshore 340\n"
    "  (inputs A, B; C, D with the 3462 option card)\n"
    "R = X / I_rms, with I_rms = I_peak / sqrt(2)\n"
    "\n"
    "WIRING\n"
    "  6221 OUTPUT  -> sample current leads (I+, I-)\n"
    "  Voltage probes -> SR830 A and B (differential, A-B)\n"
    "  6221 TRIGGER LINK line 3 -> SR830 REF IN (TTL)\n"
    "The reference cable is not optional: without it the lock-in\n"
    "has nothing to lock to and every reading is meaningless.\n"
    "\n"
    "The heater goes back to off when the run ends, is stopped,\n"
    "or throws.")

CONSOLE_REMINDERS = [
    "Reminder: 6221 TRIGGER LINK line 3 -> SR830 REF IN. Without that "
    "cable the lock-in has no reference and every number is "
    "meaningless."
]


# -----------------------------------------------------------------------------
# --- SR830 LOCK-IN: ENUMERATED CODE TABLES ---
# The SR830 reports and accepts integer codes, not physical values. Index into
# each list with the code to get the value a human should read. A dropdown that
# reads "24" where it should read "300 ms" is how a setting gets logged wrong.
# Every table below is from the SR830 manual ch.5, DETAILED COMMAND LIST.
# -----------------------------------------------------------------------------

# An SR830 answers *IDN? with "Stanford_Research_Systems,SR830,s/n,ver".
SR830_IDN_MARKER = "SR830"


def is_sr830_idn(idn):
    """True if a *IDN? reply came from an SR830 lock-in amplifier."""
    return SR830_IDN_MARKER in str(idn).upper()


# ISRC: A i=0, A-B i=1, I (1 MOhm) i=2, I (100 MOhm) i=3. A four-probe voltage
# measurement uses A-B: the pair of voltage probes drives the differential
# input and the current return does not appear in the reading.
ISRC_LABELS = ["A", "A-B", "I (1 MOhm, 1e6 V/A)", "I (100 MOhm, 1e8 V/A)"]
ISRC_SHORT = ["A", "A-B", "I 1e6", "I 1e8"]
# Voltage-mode resistivity divides voltage (V rms) by I_rms; current-input
# modes (2, 3) output V proportional to current and must not be offered here.
VOLTAGE_ISRC_LABELS = ISRC_LABELS[:2]
VOLTAGE_ISRC_CODES = (0, 1)

ICPL_LABELS = ["AC", "DC"]                       # ICPL: AC i=0, DC i=1
IGND_LABELS = ["Float", "Ground"]                # IGND: Float i=0, Ground i=1
ILIN_LABELS = ["No filters", "Line notch", "2x Line notch", "Both notches"]
SYNC_LABELS = ["Off", "On (below 200 Hz)"]

# SENS table, codes 0-26.
SENS_LABELS = [
    "2 nV/fA", "5 nV/fA", "10 nV/fA", "20 nV/fA", "50 nV/fA", "100 nV/fA",
    "200 nV/fA", "500 nV/fA", "1 uV/pA", "2 uV/pA", "5 uV/pA", "10 uV/pA",
    "20 uV/pA", "50 uV/pA", "100 uV/pA", "200 uV/pA", "500 uV/pA",
    "1 mV/nA", "2 mV/nA", "5 mV/nA", "10 mV/nA", "20 mV/nA", "50 mV/nA",
    "100 mV/nA", "200 mV/nA", "500 mV/nA", "1 V/uA",
]

# The same 27 codes as full scale volts, so a measured X can be compared with
# the range it was taken on and a point above 90% of full scale is flagged
# before it clips.
SENS_VOLTS = [
    2e-9, 5e-9, 10e-9, 20e-9, 50e-9, 100e-9, 200e-9, 500e-9,
    1e-6, 2e-6, 5e-6, 10e-6, 20e-6, 50e-6, 100e-6, 200e-6, 500e-6,
    1e-3, 2e-3, 5e-3, 10e-3, 20e-3, 50e-3, 100e-3, 200e-3, 500e-3, 1.0,
]

# OFLT table, codes 0-19, and the same 20 codes in seconds. The settling wait
# before a point is read is computed from this, not guessed.
OFLT_LABELS = [
    "10 us", "30 us", "100 us", "300 us", "1 ms", "3 ms", "10 ms", "30 ms",
    "100 ms", "300 ms", "1 s", "3 s", "10 s", "30 s", "100 s", "300 s",
    "1 ks", "3 ks", "10 ks", "30 ks",
]
OFLT_SECONDS = [
    10e-6, 30e-6, 100e-6, 300e-6, 1e-3, 3e-3, 10e-3, 30e-3,
    0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0,
    1e3, 3e3, 10e3, 30e3,
]

OFSL_LABELS = ["6 dB/oct", "12 dB/oct", "18 dB/oct", "24 dB/oct"]
OFSL_DB = [6, 12, 18, 24]

# How many time constants to wait for the output to settle, per filter slope.
# A steeper filter is a longer effective settling: SR830 manual ch.3, "the time
# required to reach the final value increases with the filter slope". Five time
# constants on a 6 dB/oct filter reaches ~99%; a 24 dB/oct filter needs roughly
# twice that for the same approach.
SETTLE_TIME_CONSTANTS = [5, 7, 9, 10]

RMOD_LABELS = ["High Reserve", "Normal", "Low Noise"]

# STATUS BYTE DEFINITIONS, LIA STATUS BYTE.
LIA_STATUS_BITS = [
    "INPUT/RESRV overload", "FILTR overload", "OUTPT overload",
    "Reference unlock", "Detection frequency range switched",
    "Time constant changed indirectly", "Data storage triggered", "unused",
]

# The three bits that invalidate a reading outright, and the bit that says the
# lock-in is not locked to the 6221 phase marker at all.
LIA_OVERLOAD_MASK = 0b0000_0111
LIA_UNLOCK_BIT = 3

HARM_MIN, HARM_MAX = 1, 19999
PHAS_MIN, PHAS_MAX = -360.0, 729.99

# The SR830 external reference input covers 0.001 Hz to 102 kHz, which is
# wider than the 6221 wave generator, so in this pairing the 6221 sets the
# usable top end and this limit is never the binding one. It is checked
# anyway, because a limit that is only true today is still worth stating.
DETECTOR_FREQ_MAX = 102000.0
DETECTOR_FREQ_LIMIT_NAME = "SR830 external reference"

# AGAN does nothing when the time constant is above 1 second (SR830 manual
# ch.5, AUTO FUNCTIONS). Sending it there is not an error, it just silently
# does not happen, so this module declines instead of pretending.
AGAN_MAX_OFLT_CODE = 10  # 1 s

# SR830 manual ch.5, Interface Commands (*STB?): bit 1 (IFC) is 1 when no
# command execution (such as AGAN or APHS) is in progress.
STB_IFC_BIT = 1
AUTO_COMMAND_POLL_S = 0.1
AUTO_COMMAND_TIMEOUT_S = 60.0

# The 6221 phase marker is this pairing's reference cable, so the marker is
# switched on at every run.
USE_PHASE_MARKER = True


def settle_seconds(oflt_code, ofsl_code, extra_seconds=0.0,
                   frequency_hz=None, min_cycles=3.0):
    """How long to wait after changing the drive before the point is read.

    When frequency_hz is positive, ensures at least min_cycles AC cycles
    (min_cycles / frequency_hz) in addition to the lock-in filter settle.
    """
    filter_settle = OFLT_SECONDS[oflt_code] * SETTLE_TIME_CONSTANTS[ofsl_code]
    if frequency_hz is not None and frequency_hz > 0:
        cycle_settle = float(min_cycles) / float(frequency_hz)
        wait = max(filter_settle, cycle_settle)
    else:
        wait = filter_settle
    return wait + max(0.0, float(extra_seconds))


def resistance_from_lockin(x_volts, y_volts, current_rms):
    """Return (R_in_phase, R_magnitude, theta_deg) in ohms and degrees.

    X is the component in phase with the reference, so X / I_rms is the
    resistive part. The magnitude also carries the quadrature part and the
    noise, so it is only ever equal to or larger than the in-phase value.
    """
    if current_rms <= 0:
        raise ValueError("The source current must be greater than zero.")
    magnitude = math.hypot(x_volts, y_volts)
    theta = math.degrees(math.atan2(y_volts, x_volts))
    return x_volts / current_rms, magnitude / current_rms, theta


def lockin_health(lia_status, programmed_hz, measured_hz, x_volts, sens_code,
                  frequency_tolerance=0.01, headroom=0.9, y_volts=0.0):
    """Everything that makes a reading untrustworthy, as a list of strings.

    An empty list means the point is good. This is the check that catches a
    trigger link cable that was never plugged in: the SR830 free-runs, LIAS
    reports Reference unlock, and FREQ? disagrees with what the 6221 was told
    to generate.
    """
    problems = []
    if lia_status & LIA_OVERLOAD_MASK:
        problems.extend(
            name for bit, name in enumerate(LIA_STATUS_BITS)
            if bit < 3 and lia_status & (1 << bit))
    if lia_status & (1 << LIA_UNLOCK_BIT):
        problems.append(
            "Reference unlock: the SR830 is not locked to the 6221 phase "
            "marker. Check the trigger link cable into REF IN.")
    if programmed_hz > 0 and measured_hz is not None:
        error = abs(measured_hz - programmed_hz) / programmed_hz
        if error > frequency_tolerance:
            problems.append(
                "Reference frequency mismatch: 6221 set to %.4f Hz, SR830 "
                "sees %.4f Hz." % (programmed_hz, measured_hz))
    full_scale = SENS_VOLTS[sens_code]
    r_volts = math.hypot(x_volts, y_volts)
    if r_volts > headroom * full_scale:
        problems.append(
            "R is %.0f%% of the %s full scale (X=%.3E V, Y=%.3E V): the "
            "sensitivity is too low."
            % (100.0 * r_volts / full_scale, SENS_LABELS[sens_code],
               x_volts, y_volts))
    return problems


class SR830Lockin:
    """The SR830 side: reference configuration and the voltage reading."""

    def __init__(self, visa_address):
        if not PYVISA_AVAILABLE:
            raise RuntimeError("PyVISA is not installed.")
        self.address = visa_address
        rm = pyvisa.ResourceManager()
        self.instrument = rm.open_resource(visa_address)
        self.instrument.read_termination = '\n'
        self.instrument.write_termination = '\n'
        self.instrument.timeout = 10000

        # SR830 manual ch.5, SETUP COMMANDS: the SR830 sends responses to only
        # ONE interface. OUTX 1 selects GPIB, OUTX 0 selects RS232. This has to
        # go out before any query or queries time out on a good connection.
        self.instrument.write('OUTX 1')

        self.idn = self.instrument.query('*IDN?').strip()
        if not is_sr830_idn(self.idn):
            try:
                self.instrument.close()
            finally:
                self.instrument = None
            raise ConnectionError(
                "%s is not an SR830: it identifies itself as '%s'. Refusing "
                "to send lock-in commands. Scan the bus and use the SR830's "
                "actual address." % (visa_address, self.idn))

    def configure_for_external_reference(self, harmonic, phase, isrc, icpl,
                                         ignd, ilin, sync, sens, oflt, ofsl,
                                         rmod):
        """Put the lock-in on the 6221 phase marker and set the front end.

        FMOD 0 selects the external reference and RSLP 1 the TTL rising edge,
        which is what the 1 us phase marker pulse presents (6221 manual 7-9).
        Anything else here and the lock-in is measuring at its own frequency
        while the sample is driven at the 6221's.
        """
        if not HARM_MIN <= harmonic <= HARM_MAX:
            raise ValueError(
                "Harmonic must be between %d and %d." % (HARM_MIN, HARM_MAX))
        if not PHAS_MIN <= phase <= PHAS_MAX:
            raise ValueError(
                "Phase must be between %g and %g degrees."
                % (PHAS_MIN, PHAS_MAX))
        if isinstance(isrc, bool) or isrc not in VOLTAGE_ISRC_CODES:
            raise ValueError(
                "Input configuration ISRC=%r is not a voltage input. This "
                "voltage-mode resistivity module only supports 0 (A) or "
                "1 (A-B)." % (isrc,))
        for command in (
                'FMOD 0',            # external reference
                'RSLP 1',            # TTL rising edge
                'HARM %d' % harmonic,
                'PHAS %.2f' % phase,
                'ISRC %d' % isrc,
                'ICPL %d' % icpl,
                'IGND %d' % ignd,
                'ILIN %d' % ilin,
                'SYNC %d' % sync,
                'RMOD %d' % rmod,
                'OFSL %d' % ofsl,
                'OFLT %d' % oflt,
                'SENS %d' % sens):
            self.instrument.write(command)

    def read_settings(self):
        """Read back the state that goes into the file header."""
        keys = [("fmod", "FMOD?"), ("harm", "HARM?"), ("phas", "PHAS?"),
                ("rslp", "RSLP?"), ("isrc", "ISRC?"), ("icpl", "ICPL?"),
                ("ignd", "IGND?"), ("ilin", "ILIN?"), ("sync", "SYNC?"),
                ("sens", "SENS?"), ("oflt", "OFLT?"), ("ofsl", "OFSL?"),
                ("rmod", "RMOD?")]
        settings = {}
        for key, command in keys:
            reply = self.instrument.query(command).strip()
            settings[key] = float(reply) if key == "phas" else int(float(reply))
        return settings

    def read_reference_frequency(self):
        """FREQ? in external mode returns the frequency the SR830 locked to.

        That makes it an independent witness of the 6221's output: it is read
        over GPIB from the lock-in, but it came in over the trigger link.
        """
        return float(self.instrument.query('FREQ?').strip())

    def snap(self):
        """One SNAP? query for X, Y, R and Theta.

        SR830 manual ch.5, DATA TRANSFER COMMANDS: SNAP? records the requested
        parameters at a single instant. Four separate OUTP? calls would return
        four numbers taken at four different moments, which is exactly the
        error a resistance built out of X and Y must not contain.
        """
        reply = self.instrument.query('SNAP? 1,2,3,4').strip()
        parts = [float(value) for value in reply.split(',')]
        if len(parts) != 4:       # a late or damaged reply: one missed reading
            raise ValueError("SNAP? 1,2,3,4 was answered with %r" % reply)
        return parts[0], parts[1], parts[2], parts[3]

    def drop_late_replies(self):
        """Read until nothing is left. The SR830 keeps its replies until they
        are read (manual p. 5-1), so one that came after its timeout would
        shift every later answer by one question."""
        timeout = self.instrument.timeout
        self.instrument.timeout = 500
        try:
            for _ in range(20):
                self.instrument.read()
        except Exception:
            pass                  # nothing left
        finally:
            self.instrument.timeout = timeout

    def read_lia_status(self):
        """LIAS? clears on read, so one caller only, once per point."""
        return int(float(self.instrument.query('LIAS?').strip()))

    def read_sensitivity(self):
        return int(float(self.instrument.query('SENS?').strip()))

    def read_phase(self):
        """PHAS?: the reference phase in use, in degrees."""
        return float(self.instrument.query('PHAS?').strip())

    def wait_for_command(self, timeout_s=AUTO_COMMAND_TIMEOUT_S,
                         poll_s=AUTO_COMMAND_POLL_S, stop_check=None):
        """Poll status byte bit 1 (IFC) until an auto command finishes.

        Uses IEEE-488 serial poll (read_stb()) per the SR830 manual when the
        VISA resource provides it (falling back to *STB? query otherwise) so
        long AGAN/APHS sweeps do not block or abort on a VISA read timeout.
        Returns True when IFC reports idle, or False if stopped or timed out.
        """
        self.last_auto_timed_out = False
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        if poll_s > 0:
            time.sleep(min(poll_s, max(0.0, deadline - time.monotonic())))
        while True:
            if stop_check is not None and stop_check():
                return False
            try:
                if hasattr(self.instrument, 'read_stb'):
                    stb = int(self.instrument.read_stb())
                else:
                    stb = int(float(self.instrument.query('*STB?').strip()))
            except Exception as exc:
                # Serial poll or *STB? timeout while AGAN/APHS is busy:
                # keep polling until deadline rather than aborting the run.
                visa_err = getattr(getattr(pyvisa, 'errors', None),
                                   'VisaIOError', None)
                is_visa = (visa_err is not None
                           and isinstance(exc, visa_err))
                if not is_visa and 'TMO' not in str(exc).upper() and 'TIMEOUT' not in str(exc).upper():
                    raise
                stb = 0
            if stb & (1 << STB_IFC_BIT):
                return True
            if time.monotonic() >= deadline:
                self.last_auto_timed_out = True
                return False
            time.sleep(min(poll_s, max(0.0, deadline - time.monotonic())))

    def auto_gain(self, wait=True, timeout_s=AUTO_COMMAND_TIMEOUT_S,
                  poll_s=AUTO_COMMAND_POLL_S, stop_check=None):
        """AGAN. Does nothing above a 1 s time constant, so the caller checks.

        When wait is True, polls *STB? bit 1 (IFC) until completion and
        returns the read-back SENS? code (or None if stopped or timed out).
        """
        self.instrument.write('AGAN')
        if not wait:
            return None
        if not self.wait_for_command(
                timeout_s=timeout_s, poll_s=poll_s, stop_check=stop_check):
            return None
        return self.read_sensitivity()

    def auto_phase(self, wait=True, timeout_s=AUTO_COMMAND_TIMEOUT_S,
                   poll_s=AUTO_COMMAND_POLL_S, stop_check=None):
        """APHS: zero the phase against whatever the reference edge is now.

        When wait is True, polls *STB? bit 1 (IFC) until completion and
        returns the read-back PHAS? value in degrees (or None if stopped or
        timed out).
        """
        self.instrument.write('APHS')
        if not wait:
            return None
        if not self.wait_for_command(
                timeout_s=timeout_s, poll_s=poll_s, stop_check=stop_check):
            return None
        return self.read_phase()

    def close(self):
        if self.instrument is not None:
            try:
                self.instrument.close()
            except Exception as exc:
                print("Warning: issue while closing the SR830: %s" % exc)
            finally:
                self.instrument = None


DETECTOR_COLUMNS = ("Frequency locked (Hz),X (V),Y (V),R lockin (V),"
                    "Theta (deg),R in-phase (Ohm),R magnitude (Ohm)")


def detector_row_fields(point):
    """The detector's own columns for one row of the data file."""
    return [
        "%.6f" % point['locked_hz'],
        "%.6E" % point['x'],
        "%.6E" % point['y'],
        "%.6E" % point['r_volts'],
        "%.4f" % point['theta'],
        "%.6E" % point['resistance'],
        "%.6E" % point['magnitude'],
    ]


def detector_header_lines(idn, address, settings):
    """The '#' header lines describing the lock-in, read from the lock-in."""
    ilin = settings["ilin"]
    return [
        "# Lock-in: %s" % idn,
        "# Lock-in VISA address: %s" % address,
        "# Reference: external, TTL rising edge, harmonic %d" % settings["harm"],
        "# Phase offset (deg): %.2f" % settings["phas"],
        "# Input: %s, coupling %s, shield %s"
        % (ISRC_SHORT[settings["isrc"]],
           ICPL_LABELS[settings["icpl"]],
           IGND_LABELS[settings["ignd"]].lower()),
        "# Filters: line %s, 2x line %s, sync %s"
        % ("on" if ilin & 1 else "off",
           "on" if ilin & 2 else "off",
           "on" if settings["sync"] else "off"),
        "# Sensitivity: %s" % SENS_LABELS[settings["sens"]],
        "# Time constant: %s, slope %d dB/oct, reserve %s"
        % (OFLT_LABELS[settings["oflt"]], OFSL_DB[settings["ofsl"]],
           RMOD_LABELS[settings["rmod"]]),
        "# Resistance convention: R = X / I_rms, I_rms = I_peak / sqrt(2)",
    ]

# -----------------------------------------------------------------------------
# --- KEITHLEY 6221 WAVE GENERATOR ---
# 6221 manual Table 7-4 "Waveform function commands", page 7-27.
# -----------------------------------------------------------------------------

# A 6221 answers *IDN? with "KEITHLEY INSTRUMENTS INC.,MODEL 6221,s/n,ver".
# Instruments are identified by that string and never by address: the defaults
# in the address boxes are only starting values, and current-source commands
# must not be written into something that is not a current source.
K6221_IDN_MARKER = "6221"


def is_k6221_idn(idn):
    """True if a *IDN? reply came from a Keithley 6221 current source."""
    return K6221_IDN_MARKER in str(idn).upper()


# SOUR:WAVE:FREQuency <NRf>. Section 7-6 "Frequency" gives the usable setting
# range as 1 mHz to 100 kHz.
WAVE_FREQ_MIN, WAVE_FREQ_MAX = 0.001, 100000.0

# SOUR:WAVE:AMPLitude <NRf> = 2e-12 to 0.105 A PEAK. Not RMS: 6221 manual 7-7
# "Amplitude units", remote operations always receive and return peak.
WAVE_AMPL_MIN, WAVE_AMPL_MAX = 2e-12, 0.105

# SOUR:CURR:COMPliance. The 6221 output compliance is 0.1 V to 105 V.
COMPLIANCE_MIN, COMPLIANCE_MAX = 0.1, 105.0

# SOUR:WAVE:PMARk:OLINe <NRf> = 1 to 6, default 3. It may not collide with the
# trigger layer output line (default 2), or the 6221 answers -221 Settings
# Conflict (6221 manual note 7, page 7-29).
PMARK_LINE_MIN, PMARK_LINE_MAX = 1, 6
PMARK_LINE_DEFAULT = 3

# SOUR:WAVE:PMARk <NRf> = 0 to 360 degrees. 0 degrees is the zero crossing of
# the sine (6221 manual 7-9), which is the edge a lock-in wants as a reference.
PMARK_PHASE_DEFAULT = 0.0


def rms_from_peak(peak_amps):
    """The 6221 is programmed in PEAK amps; every voltage here is RMS.

    Dividing an RMS voltage by a peak current is the single easiest way to get
    a resistance that is wrong by exactly sqrt(2) = 1.414, which looks almost
    right and is not. Every division in this module goes through here.
    """
    return peak_amps / math.sqrt(2.0)


def peak_from_rms(rms_amps):
    """Inverse of rms_from_peak, for turning an RMS wish into SOUR:WAVE:AMPL."""
    return rms_amps * math.sqrt(2.0)


def validate_drive(frequency_hz, current_peak_a, compliance_v):
    """Refuse anything the 6221 would clamp or reject, before it is sent."""
    if not WAVE_FREQ_MIN <= frequency_hz <= WAVE_FREQ_MAX:
        raise ValueError(
            "Frequency %g Hz is outside the 6221 wave range %g to %g Hz."
            % (frequency_hz, WAVE_FREQ_MIN, WAVE_FREQ_MAX))
    if frequency_hz > DETECTOR_FREQ_MAX:
        raise ValueError(
            "Frequency %g Hz is above the %s limit of %g Hz."
            % (frequency_hz, DETECTOR_FREQ_LIMIT_NAME, DETECTOR_FREQ_MAX))
    if not WAVE_AMPL_MIN <= current_peak_a <= WAVE_AMPL_MAX:
        raise ValueError(
            "Current amplitude %g A peak is outside the 6221 range %g to "
            "%g A peak." % (current_peak_a, WAVE_AMPL_MIN, WAVE_AMPL_MAX))
    if not COMPLIANCE_MIN <= compliance_v <= COMPLIANCE_MAX:
        raise ValueError(
            "Compliance %g V is outside the 6221 range %g to %g V."
            % (compliance_v, COMPLIANCE_MIN, COMPLIANCE_MAX))


def linear_points(start, stop, count):
    """Evenly spaced values, inclusive of both ends. count == 1 gives [start]."""
    if count < 1:
        raise ValueError("A sweep needs at least one point.")
    if count == 1:
        return [start]
    step = (stop - start) / (count - 1)
    return [start + step * index for index in range(count)]


def log_points(start, stop, count):
    """Logarithmically spaced values. Both ends must be positive."""
    if start <= 0 or stop <= 0:
        raise ValueError("A logarithmic sweep needs positive endpoints.")
    if count < 1:
        raise ValueError("A sweep needs at least one point.")
    if count == 1:
        return [start]
    ratio = math.log10(stop / start) / (count - 1)
    return [start * (10.0 ** (ratio * index)) for index in range(count)]


class K6221WaveSource:
    """The 6221 side: a sine current, with an optional phase marker."""

    def __init__(self, visa_address):
        if not PYVISA_AVAILABLE:
            raise RuntimeError("PyVISA is not installed.")
        self.address = visa_address
        rm = pyvisa.ResourceManager()
        self.instrument = rm.open_resource(visa_address)
        self.instrument.read_termination = '\n'
        self.instrument.write_termination = '\n'
        self.instrument.timeout = 25000
        self.output_on = False

        self.idn = self.instrument.query('*IDN?').strip()
        if not is_k6221_idn(self.idn):
            try:
                self.instrument.close()
            finally:
                self.instrument = None
            raise ConnectionError(
                "%s is not a Keithley 6221: it identifies itself as '%s'. "
                "Refusing to send current source commands. Scan the bus and "
                "use the 6221's actual address." % (visa_address, self.idn))

    def prepare(self, compliance_v, phase_marker, pmark_line, pmark_phase):
        """Reset into a known state and set what does not change per point."""
        self.instrument.write('*RST')
        time.sleep(1.0)
        self.instrument.write('*CLS')
        self.instrument.write('SOUR:CURR:COMP %.4f' % compliance_v)
        self.instrument.write('SOUR:WAVE:FUNC SIN')
        self.instrument.write('SOUR:WAVE:OFFS 0')
        # BEST picks the source range from the amplitude at arm time, so a
        # sweep that spans decades of current does not sit on one coarse range.
        self.instrument.write('SOUR:WAVE:RANG BEST')
        # INFinity: the waveform runs until it is aborted. A time duration
        # would silently switch the current off part way through a settle.
        self.instrument.write('SOUR:WAVE:DUR:TIME INF')
        if phase_marker:
            self.instrument.write('SOUR:WAVE:PMAR:STAT ON')
            self.instrument.write('SOUR:WAVE:PMAR:OLIN %d' % int(pmark_line))
            self.instrument.write('SOUR:WAVE:PMAR %.1f' % pmark_phase)
        else:
            self.instrument.write('SOUR:WAVE:PMAR:STAT OFF')

    def set_drive(self, frequency_hz, current_peak_a):
        """Set frequency and amplitude, then arm and start the waveform.

        6221 manual note 12, page 7-30: error checking happens at ARM, and the
        source is set to zero at that moment. Note 13: the output must be on
        for the waveform to reach the terminals. So the order is abort, set,
        arm, init, and then confirm the output really is on.
        """
        self.abort()
        self.instrument.write('SOUR:WAVE:FREQ %.6f' % frequency_hz)
        self.instrument.write('SOUR:WAVE:AMPL %.9E' % current_peak_a)
        self.instrument.write('SOUR:WAVE:ARM')
        self.instrument.write('SOUR:WAVE:INIT')
        self.output_on = True
        if self.instrument.query('OUTP?').strip().startswith('0'):
            self.instrument.write('OUTP ON')

    def read_error(self):
        """SYST:ERR? -> (code, text). Code 0 means the queue was empty."""
        reply = self.instrument.query('SYST:ERR?').strip()
        head, _, tail = reply.partition(',')
        try:
            code = int(float(head))
        except ValueError:
            return None, reply
        return code, tail.strip().strip('"')

    def abort(self):
        """Stop generating. Safe to call when nothing is running."""
        try:
            self.instrument.write('SOUR:WAVE:ABOR')
        except Exception as exc:
            print("Warning: SOUR:WAVE:ABOR failed: %s" % exc)

    def output_off(self):
        """Current off with OUTP? readback verification. Safe on error/exit."""
        self.output_off_verified = False
        # A hung 6221 must not hold up the end of the run: six calls at the
        # normal 25 s would take 150 s.
        normal_timeout = None
        try:
            normal_timeout = self.instrument.timeout
            self.instrument.timeout = 5000
        except Exception:
            pass      # OUTP OFF is still tried
        try:
            for attempt in range(2):
                if attempt:           # drop a late reply before OUTP? is asked again
                    old = None
                    try:
                        old, self.instrument.timeout = self.instrument.timeout, 1000
                        self.instrument.clear()
                        time.sleep(0.2)
                    except Exception:
                        pass
                    try:
                        if old is not None:
                            self.instrument.timeout = old
                    except Exception:
                        pass
                self.abort()
                try:
                    self.instrument.write('OUTP OFF')
                except Exception as exc:
                    print("Warning: OUTP OFF failed (attempt %d/2): %s"
                          % (attempt + 1, exc))
                try:
                    reply = str(self.instrument.query('OUTP?')).strip().upper()
                    if reply in ('0', 'OFF', '0.0'):
                        self.output_off_verified = True
                        self.output_on = False
                        return True
                    print("Warning: OUTP? readback was %r after OUTP OFF (attempt %d/2)."
                          % (reply, attempt + 1))
                except Exception as exc:
                    print("Warning: OUTP? readback failed (attempt %d/2): %s"
                          % (attempt + 1, exc))
        finally:
            try:
                if normal_timeout is not None:
                    self.instrument.timeout = normal_timeout
            except Exception:
                pass
        self.output_on = False
        return False

    def close(self):
        if self.instrument is not None:
            try:
                self.output_off()
                self.instrument.close()
            except Exception as exc:
                print("Warning: issue while closing the 6221: %s" % exc)
            finally:
                self.instrument = None

# -----------------------------------------------------------------------------
# --- LAKESHORE MODEL 340 THERMOMETRY AND TEMPERATURE CONTROL ---
# A Model 340 answers *IDN? with "LSCI,MODEL340,<serial>,<firmware>". The
# temperature is the axis this whole run is indexed by, so reading it off the
# wrong instrument is worse than not running at all: the connection is
# accepted only when the reply says MODEL340, never because of the address.
#
# The lab's 340 was moved to IEEE address 19 on 3 Sep 2026 so that it no
# longer collides with the 350, the Cryo-con 34 and the Keithley 6221, which
# all default to 12. "::19::" is a hint for the scanner only; the IDN decides.
#
# Port of the Model 350 backend: no *RST (printed 9-24), CSET 1,<in>,1,1 and
# CMODE 1,1 verified at Start (9-31, 9-29), CLIMIT? 1 read and enforced
# (9-28), RANGE <n> / RANGE? with no output number (9-40 / 9-41), HTR? with no
# argument (9-33), the ramp pinned to the present temperature before it is
# armed, HTRST? and RDGST? <in> (9-41) read with every poll.
# -----------------------------------------------------------------------------

LAKESHORE340_ADDRESS_HINT = "::19::"
LAKESHORE340_MODEL_TOKENS = ("MODEL340", "MODEL 340")
# A and B exist on a base Model 340; C and D only with the 3462 option card.
LAKESHORE_INPUT_CHANNELS = ["A", "B", "C", "D"]


def is_model_340_idn(idn):
    """True if a *IDN? reply came from a Lake Shore Model 340."""
    reply = str(idn).upper().replace(' ', '')
    return any(token.replace(' ', '') in reply
               for token in LAKESHORE340_MODEL_TOKENS)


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
        return "unparseable status '%s'" % (status,)
    if status == 0:
        return ""
    names = [name for bit, name in RDGST_BITS if status & bit]
    if not names:
        names = ["unknown bit(s) %d" % status]
    return ", ".join(names)


# RANGE <code>: Loop 1 only, no output number on a 340 (printed 9-40); codes
# run 0 off, 1 (lowest) .. 5 (full). The named ranges keep the map the other
# PICA R-T modules used for the 350's output 1, and the numeric codes are
# offered next to them.
HEATER_RANGE_CODES = {"Off": 0, "Low": 2, "Medium": 4, "High": 5,
                      "0": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5}
HEATER_RANGE_LABELS = ["Off", "Low", "Medium", "High",
                       "0", "1", "2", "3", "4", "5"]


def heater_range_code(label):
    """'High' -> 5, '3' -> 3. Raises ValueError for anything else."""
    key = str(label).strip()
    code = HEATER_RANGE_CODES.get(key.title(), HEATER_RANGE_CODES.get(key))
    if code is None:
        raise ValueError("Unknown heater range %r." % (label,))
    return code


# HTRST? codes, 340 manual 11.9. Anything but 0 is a heater fault.
HEATER_ERROR_TEXT = {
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

# RAMP 1,<on/off>,<K per minute>. The 340 accepts 0.1 to 100 K/min.
RAMP_RATE_MIN, RAMP_RATE_MAX = 0.1, 100.0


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


class Lakeshore340Controller:
    """Set the temperature on a Lakeshore 340 and read it back.

    This class writes to the instrument, so it owns the undoing: shutdown()
    puts the heater range back to off on every exit path, including the ones
    that arrive by way of an exception. Loop 1 is the only loop used.
    """

    LOOP = 1

    def __init__(self, visa_address, channel="A"):
        if not PYVISA_AVAILABLE:
            raise RuntimeError("PyVISA is not installed.")
        if channel not in LAKESHORE_INPUT_CHANNELS:
            raise ValueError("Unknown Lakeshore input channel %r." % (channel,))
        self.address = visa_address
        self.channel = channel
        self.limits = None
        rm = pyvisa.ResourceManager()
        self.instrument = rm.open_resource(visa_address)
        # The 340 answers with <CR><LF> and EOI by default; '\n' as the read
        # terminator works on the lab's 340.
        self.instrument.read_termination = '\n'
        self.instrument.write_termination = '\n'
        self.instrument.timeout = 10000

        self.idn = self.instrument.query('*IDN?').strip()
        if not is_model_340_idn(self.idn):
            try:
                self.instrument.close()
            finally:
                self.instrument = None
            raise ConnectionError(
                "%s is not a Lake Shore Model 340: it identifies itself as "
                "'%s'. Refusing to send 340-only commands (CSET, RANGE n) "
                "to it. Scan the bus and use the 340's actual address."
                % (visa_address, self.idn))
        # Query only: the limits let Start refuse an out-of-range target
        # before anything heats. Nothing is written until prepare().
        self.limits = self.read_limits()

    # ------------------------------------------------------------ low level
    def _write(self, command):
        if self.instrument is None:
            raise ConnectionError("Lakeshore 340 is not connected.")
        self.instrument.write(command)

    def _query(self, command):
        if self.instrument is None:
            raise ConnectionError("Lakeshore 340 is not connected.")
        return self.instrument.query(command).strip()

    # -------------------------------------------------------------- queries
    def read_limits(self):
        """CLIMIT? 1 -> dict(sp_limit, pos_slope, neg_slope, max_current,
        max_range). Printed 9-28."""
        parts = [p.strip() for p in
                 self._query('CLIMIT? %d' % self.LOOP).split(',')]
        if len(parts) < 5:
            raise ValueError("unexpected CLIMIT? reply '%s'" % ",".join(parts))
        return {'sp_limit': float(parts[0]),
                'pos_slope': float(parts[1]),
                'neg_slope': float(parts[2]),
                'max_current': int(float(parts[3])),
                'max_range': int(float(parts[4]))}

    def read_loop(self):
        """CSET? 1 -> dict(input, units, enabled, powerup). Printed 9-31."""
        parts = [p.strip() for p in
                 self._query('CSET? %d' % self.LOOP).split(',')]
        if len(parts) < 4:
            raise ValueError("unexpected CSET? reply '%s'" % ",".join(parts))
        return {'input': parts[0], 'units': int(float(parts[1])),
                'enabled': int(float(parts[2])),
                'powerup': int(float(parts[3]))}

    def read_temperature(self):
        """KRDG? <channel> -> Kelvin."""
        return float(self._query('KRDG? %s' % self.channel))

    def read_reading_status(self):
        """RDGST? <channel> -> bit-weighted status, 0 = good (printed 9-41)."""
        return int(float(self._query('RDGST? %s' % self.channel)))

    def read_temperature_status(self):
        """(Kelvin, RDGST? status) taken back to back."""
        return self.read_temperature(), self.read_reading_status()

    def read_heater_output(self):
        """HTR? -> Loop 1 heater output in percent. No argument on a 340."""
        return float(self._query('HTR?'))

    def read_heater_status(self):
        """HTRST? -> (code, text); 0 = no error."""
        code = int(float(self._query('HTRST?')))
        return code, HEATER_ERROR_TEXT.get(code, "unknown code %d" % code)

    def read_heater_range(self):
        """RANGE? -> 0 (off) .. 5. No output argument on a 340."""
        return int(float(self._query('RANGE?')))

    def describe_limits(self):
        limits = self.limits or {}
        if not limits:
            return "CLIMIT? not read"
        return ("setpoint limit %.3f K, max current %s, max range %d"
                % (limits['sp_limit'],
                   MAX_CURRENT_CODES.get(limits['max_current'],
                                         "code %d" % limits['max_current']),
                   limits['max_range']))

    def check_limits(self, temperatures, heater_range):
        """Raise ValueError if a target is above the CLIMIT setpoint limit
        or the heater range is above the CLIMIT max range."""
        limits = self.limits
        if not limits:
            return
        for temperature in temperatures:
            if temperature > limits['sp_limit']:
                raise ValueError(
                    "%.3f K is above the Lakeshore 340 setpoint limit of "
                    "%.3f K (CLIMIT? 1). Lower the temperatures or raise the "
                    "limit on the front panel." % (temperature,
                                                   limits['sp_limit']))
        code = heater_range_code(heater_range)
        if code > limits['max_range']:
            raise ValueError(
                "Heater range %s (RANGE %d) is above the Lakeshore 340 max "
                "range %d (CLIMIT? 1). Pick a lower range or raise the limit "
                "on the front panel." % (heater_range, code,
                                         limits['max_range']))

    # ------------------------------------------------------------- control
    def prepare(self):
        """Enable Loop 1 on the chosen input, Manual PID, ramp off, heater off.

        *CLS only, never *RST (printed 9-24). CSET 1,<in>,1,1 and CMODE 1,1
        are each read back and must stick. Returns the CLIMIT? dict.

        The heater is deliberately not switched on here. It comes on in the
        stabilise step, once the run knows which side of the start
        temperature the sample is on.
        """
        self._write('*CLS')
        time.sleep(0.2)
        self._write('CSET %d,%s,1,1' % (self.LOOP, self.channel))
        self._write('CMODE %d,1' % self.LOOP)
        time.sleep(0.2)
        loop = self.read_loop()
        if loop['input'].upper() != self.channel or not loop['enabled']:
            raise RuntimeError(
                "CSET %d,%s,1,1 did not stick: CSET? %d reads %s. Check the "
                "front panel (Remote/Local) and retry."
                % (self.LOOP, self.channel, self.LOOP, loop))
        cmode = int(float(self._query('CMODE? %d' % self.LOOP)))
        if cmode != 1:
            raise RuntimeError(
                "CMODE %d,1 did not stick: CMODE? %d = %d."
                % (self.LOOP, self.LOOP, cmode))
        # Ramp off so the stabilisation setpoint takes effect at once; a
        # leftover ramp would make the 340 crawl from its old setpoint.
        self._write('RAMP %d,0,0' % self.LOOP)
        self.set_heater_range("Off")
        self.limits = self.read_limits()
        return self.limits

    def set_heater_range(self, label):
        """RANGE <0-5>, verified with RANGE?. Names or numeric codes."""
        code = heater_range_code(label)
        self._write('RANGE %d' % code)
        time.sleep(0.1)
        back = self.read_heater_range()
        if back != code:
            raise RuntimeError(
                "RANGE %d did not stick: RANGE? = %d. The CLIMIT max range "
                "may be lower, or Loop 1 is disabled." % (code, back))

    def set_setpoint(self, temperature_k):
        self._write('SETP %d,%.4f' % (self.LOOP, temperature_k))

    def start_ramp(self, end_temp_k, rate_k_per_min, heater_range,
                   current_temperature):
        """Pin the setpoint to the present temperature, then ramp.

        A 340 ramps from the CURRENT SETPOINT, not from the temperature, so
        the order is: RAMP off; SETP <T now>; heater range; RAMP on at the
        rate; SETP <target>. The heater range is set before the ramp is
        armed, with the setpoint already sitting at the sample temperature,
        so the 340 never sees a live heater with the old setpoint in it.
        """
        rate = abs(float(rate_k_per_min))
        if not (math.isfinite(rate) and RAMP_RATE_MIN <= rate <= RAMP_RATE_MAX):
            raise ValueError(
                "Ramp rate must be %g-%g K/min on a Model 340, got %r."
                % (RAMP_RATE_MIN, RAMP_RATE_MAX, rate_k_per_min))
        t_now = float(current_temperature)
        if not (math.isfinite(t_now) and 0.0 < t_now < 1500.0):
            raise RuntimeError(
                "Cannot start ramp from a reading of %r K." % (t_now,))
        self._write('RAMP %d,0,0' % self.LOOP)
        self.set_setpoint(t_now)
        time.sleep(0.2)
        self.set_heater_range(heater_range)
        self._write('RAMP %d,1,%.4f' % (self.LOOP, rate))
        self.set_setpoint(end_temp_k)

    def stop_ramp(self):
        self._write('RAMP %d,0,0' % self.LOOP)

    def shutdown(self, log_fn=None):
        """Heater off (RANGE 0) FIRST with 3x retry + RANGE? readback, then
        disarm ramping (RAMP 1,0,0). Returns True iff RANGE? == 0 confirmed."""
        if self.instrument is None:
            return True
        confirmed = False
        last_err = None
        last_back = None
        for attempt in range(3):
            try:
                self.instrument.write('RANGE 0')
            except Exception as exc:
                last_err = exc
            time.sleep(0.1)
            try:
                last_back = self.read_heater_range()
                if last_back == 0:
                    confirmed = True
                    break
            except Exception as exc:
                last_err = exc
        if not confirmed:
            msg = (
                "CRITICAL: Lakeshore 340 heater OFF (RANGE 0) could not be "
                "confirmed after 3 attempts (last RANGE? = %r, last error = %r). "
                "CHECK FRONT PANEL HEATER IMMEDIATELY!"
                % (last_back, last_err))
            print(msg)
            if log_fn is not None:
                try:
                    log_fn(msg)
                except Exception:
                    pass
        try:
            self.instrument.write('RAMP %d,0,0' % self.LOOP)
        except Exception as exc:
            msg = "Warning: 'RAMP %d,0,0' failed on the Lakeshore 340: %s" % (
                self.LOOP, exc)
            print(msg)
            if log_fn is not None:
                try:
                    log_fn(msg)
                except Exception:
                    pass
        return confirmed

    def close(self):
        if self.instrument is not None:
            try:
                self.shutdown()
                self.instrument.close()
            except Exception as exc:
                print("Warning: issue while closing the Lakeshore 340: %s"
                      % exc)
            finally:
                self.instrument = None


def thermometer_header_lines(thermometer, params):
    return [
        "# Temperature controller: %s" % thermometer.idn,
        "# Controller VISA address: %s" % thermometer.address,
        "# Lakeshore 340 input: %s (KRDG?, Kelvin), control loop 1 "
        "(CSET 1,%s,1,1; CMODE 1,1)"
        % (thermometer.channel, thermometer.channel),
        "# CLIMIT? 1: %s" % thermometer.describe_limits(),
        "# Ramp: %.3f K to %.3f K at %.4f K/min, heater range %s (RANGE %d)"
        % (params['start_temp'], params['end_temp'], params['rate'],
           params['heater_range'],
           heater_range_code(params['heater_range'])),
        "# Safety cutoff (K): %.3f" % params['cutoff'],
        "# Stabilisation window (K): %.3f" % params['stabilise_window'],
        "# Logging interval (s): %.2f" % params['interval'],
    ]

THERMOMETER_NAME = "Lakeshore 340"
THERMOMETER_CHANNELS = LAKESHORE_INPUT_CHANNELS

# -----------------------------------------------------------------------------
# --- SAMPLE GEOMETRY ---
# -----------------------------------------------------------------------------

GEOMETRY_LABELS = [
    "None (report resistance only)",
    "Bar / strip: rho = R x w x t / L",
    "van der Pauw (symmetric): rho = (pi/ln2) x t x R",
]


def resistivity_from_resistance(resistance_ohm, geometry_code,
                                width_m, thickness_m, length_m):
    """Resistivity in ohm metre, or None when no geometry was given.

    Bar / strip is the four-probe case: the current runs along L through the
    cross section w x t and the voltage probes are L apart. The van der Pauw
    form is the symmetric special case, where the correction factor is 1.
    """
    if geometry_code == 0:
        return None
    if geometry_code == 1:
        if width_m <= 0 or thickness_m <= 0 or length_m <= 0:
            raise ValueError(
                "Bar geometry needs a positive width, thickness and length.")
        return resistance_ohm * width_m * thickness_m / length_m
    if geometry_code == 2:
        if thickness_m <= 0:
            raise ValueError("van der Pauw geometry needs a positive thickness.")
        return (math.pi / math.log(2.0)) * thickness_m * resistance_ohm
    raise ValueError("Unknown geometry code %r" % (geometry_code,))


def sheet_resistance(resistivity_ohm_m, thickness_m):
    """Ohm per square, or None when either input is missing."""
    if resistivity_ohm_m is None or thickness_m <= 0:
        return None
    return resistivity_ohm_m / thickness_m

# -----------------------------------------------------------------------------
# --- OUTPUT FILE ---
# One commented header, '#' on every line, then a single comma separated table.
# PlotterUtil_GUI reads this shape directly.
# -----------------------------------------------------------------------------

DATA_COLUMNS = ("Timestamp,Elapsed (s),Temperature (K),Frequency set (Hz),"
                "I peak (A),I rms (A)," + DETECTOR_COLUMNS
                + ",Resistivity (Ohm m),Sheet resistance (Ohm/sq),Flags")


def build_log_header(sample, operator, source, detector, thermometer,
                     detector_settings, params):
    """The commented header. Instrument lines come from the instruments.

    Anything that can be read back from an instrument is read back from it
    rather than copied out of a GUI box: the two can differ, and the
    instrument is the one that is true.
    """
    geometry = params['geometry']
    lines = [
        "# PICA - %s" % PROGRAM_TITLE,
        "# Module: %s, version %s" % (MODULE_NAME, PROGRAM_VERSION),
        "# Sample: %s" % sample,
        "# Operator: %s" % operator,
        "# Current source: %s" % source.idn,
        "# Current source VISA address: %s" % source.address,
    ]
    lines.extend(detector_header_lines(
        detector.idn, detector.address, detector_settings))
    if thermometer is not None:
        lines.extend(thermometer_header_lines(
            thermometer, params['temperature']))
    lines.extend([
        "# Measurement: %s" % MEASUREMENT_DESCRIPTION,
        "# Drive: %s" % params['drive_description'],
        "# Compliance (V): %.3f" % params['compliance'],
        "# Phase marker: %s" % (
            "%.1f deg on trigger link line %d"
            % (params['pmark_phase'], params['pmark_line'])
            if USE_PHASE_MARKER else "off (nothing is locked to it here)"),
        "# Settle before each point (s): %.3f" % params['settle'],
    ])
    if geometry['code'] == 0:
        lines.append("# Geometry: none, resistance only")
    else:
        lines.append("# Geometry: %s" % GEOMETRY_LABELS[geometry['code']])
        lines.append(
            "# Width (m): %.6E, Thickness (m): %.6E, Length (m): %.6E"
            % (geometry['width'], geometry['thickness'], geometry['length']))
    lines.append("# Started: %s" % datetime.now().isoformat(timespec="seconds"))
    lines.append(DATA_COLUMNS)
    lines.append("")
    return "\n".join(lines)

# -----------------------------------------------------------------------------
# --- FRONT END (GUI) ---
# -----------------------------------------------------------------------------

class ACResistanceTControlGUI:
    PROGRAM_VERSION = PROGRAM_VERSION
    MODULE_NAME = MODULE_NAME
    DEFAULT_SOURCE_ADDRESS = "GPIB1::13::INSTR"
    DEFAULT_DETECTOR_ADDRESS = "GPIB1::8::INSTR"
    # The lab's Model 340 since 3 Sep 2026. A scan pre-selects a "::19::"
    # resource; the *IDN? check at connect is what actually decides.
    DEFAULT_THERMOMETER_ADDRESS = "GPIB1::19::INSTR"
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 560

    LOGO_FILE_PATH = _pica_logo_path()

    # --- Modern Dark Theme (PICA Standard) ---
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
    FONT_READOUT = ('Segoe UI', 18, 'bold')
    # Lock-in front end settings, in the order they are laid out.
    LOCKIN_ENUM_ROWS = [
        ("isrc", "Input configuration", VOLTAGE_ISRC_LABELS),
        ("icpl", "Input coupling", ICPL_LABELS),
        ("ignd", "Input shield", IGND_LABELS),
        ("ilin", "Notch filters", ILIN_LABELS),
        ("sync", "Synchronous filter", SYNC_LABELS),
        ("sens", "Sensitivity", SENS_LABELS),
        ("oflt", "Time constant", OFLT_LABELS),
        ("ofsl", "Filter slope", OFSL_LABELS),
        ("rmod", "Dynamic reserve", RMOD_LABELS),
    ]

    # A four-probe measurement on a differential input, AC coupled, floating
    # shield, both line notches in, 300 ms and 24 dB/oct. Conservative and
    # slow rather than fast and clipped.
    LOCKIN_DEFAULTS = {
        "isrc": 1, "icpl": 0, "ignd": 0, "ilin": 3, "sync": 1,
        "sens": 20, "oflt": 9, "ofsl": 3, "rmod": 1,
    }

    def __init__(self, root):
        self.root = root
        self.root.title("PICA " + PROGRAM_TITLE)
        try:
            self.root.state('zoomed')
        except tk.TclError:
            pass
        self.root.configure(bg=self.CLR_BG_DARK)
        self.root.minsize(1250, 850)

        self.source = None
        self.detector = None
        self.thermometer = None
        self.io_lock = threading.Lock()
        self.action_queue = queue.Queue()
        self.data_queue = queue.Queue()
        self.is_running = False
        self.stop_requested = False
        self._worker_thread = None
        self._closing = False
        self._close_deadline = None
        self._pending_rows = deque(maxlen=20000)
        self._write_error_logged = False
        self.start_time = None
        self.data_storage = {'x': [], 'y': [], 'sub_x': [], 'sub_y': []}
        self.file_location_path = ""
        self.data_filepath = None
        self.logo_image = None
        self.enum_widgets = {}
        self.entries = {}
        self.params = None
        # Last HTRST? code seen; a change is logged once (beep + banner).
        self.last_htr_error = 0

        self.setup_styles()
        self.create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self.root.after(150, self._process_action_queue)

    # ------------------------------------------------------------- appearance
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background=self.CLR_BG_DARK)
        style.configure('TPanedWindow', background=self.CLR_BG_DARK)
        style.configure(
            'TLabel', background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.configure(
            'Sub.TLabel', background=self.CLR_BG_DARK,
            foreground=self.CLR_FG_LIGHT, font=self.FONT_SUB_LABEL)
        style.configure(
            'Readout.TLabel', background=self.CLR_GRAPH_BG,
            foreground=self.CLR_ACCENT_GOLD, font=self.FONT_READOUT)
        style.configure(
            'ReadoutName.TLabel', background=self.CLR_GRAPH_BG,
            foreground=self.CLR_FG_LIGHT, font=self.FONT_SUB_LABEL)
        style.configure('TCheckbutton', background=self.CLR_BG_DARK,
                        foreground=self.CLR_FG_LIGHT, font=self.FONT_BASE)
        style.map('TCheckbutton', background=[('active', self.CLR_BG_DARK)])

        style.configure('TEntry', fieldbackground=self.CLR_GRAPH_BG,
                        foreground=self.CLR_TEXT_DARK,
                        insertcolor=self.CLR_TEXT_DARK, borderwidth=0)
        style.configure(
            'TCombobox', fieldbackground=self.CLR_GRAPH_BG,
            foreground=self.CLR_TEXT_DARK, arrowcolor=self.CLR_TEXT_DARK,
            selectbackground=self.CLR_ACCENT_GOLD,
            selectforeground=self.CLR_TEXT_DARK)

        style.configure(
            'TButton', font=self.FONT_BASE, padding=(10, 7),
            foreground=self.CLR_ACCENT_GOLD, background=self.CLR_HEADER,
            borderwidth=0, focusthickness=0, focuscolor='none')
        style.map(
            'TButton',
            background=[('active', self.CLR_ACCENT_GOLD),
                        ('hover', self.CLR_ACCENT_GOLD)],
            foreground=[('active', self.CLR_TEXT_DARK),
                        ('hover', self.CLR_TEXT_DARK)])
        style.configure(
            'Start.TButton', font=self.FONT_BASE, padding=(10, 7),
            background=self.CLR_ACCENT_GREEN, foreground=self.CLR_TEXT_DARK)
        style.configure(
            'Stop.TButton', font=self.FONT_BASE, padding=(10, 7),
            background=self.CLR_ACCENT_RED, foreground=self.CLR_FG_LIGHT)

        style.configure('TLabelframe', background=self.CLR_BG_DARK,
                        bordercolor=self.CLR_HEADER, borderwidth=1)
        style.configure(
            'TLabelframe.Label', background=self.CLR_BG_DARK,
            foreground=self.CLR_ACCENT_GOLD, font=self.FONT_TITLE)

        mpl.rcParams['font.family'] = 'Segoe UI'
        mpl.rcParams['font.size'] = self.FONT_SIZE_BASE
        mpl.rcParams['axes.titlesize'] = self.FONT_SIZE_BASE + 3
        mpl.rcParams['axes.labelsize'] = self.FONT_SIZE_BASE + 1

    # ---------------------------------------------------------------- widgets
    def create_widgets(self):
        self.create_header()
        self.main_pane = ttk.PanedWindow(self.root, orient='horizontal')
        self.main_pane.pack(fill='both', expand=True, padx=10, pady=10)

        left_panel_container = ttk.Frame(
            self.main_pane, width=self.LEFT_PANEL_WIDTH)
        left_panel_container.pack_propagate(False)
        self.main_pane.add(left_panel_container, weight=0)
        right_panel = tk.Frame(self.main_pane, bg=self.CLR_GRAPH_BG)
        self.main_pane.add(right_panel, weight=1)

        # --- Make the left panel scrollable ---
        canvas = Canvas(
            left_panel_container, bg=self.CLR_BG_DARK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(
            left_panel_container, orient="vertical", command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window(
            (0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        self.left_scrollable_frame = scrollable_frame

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.create_info_frame(scrollable_frame)
        self.create_connection_frame(scrollable_frame)
        self.create_drive_frame(scrollable_frame)
        self.create_detector_frame(scrollable_frame)
        self.create_temperature_frame(scrollable_frame)
        self.create_geometry_frame(scrollable_frame)
        self.create_run_frame(scrollable_frame)
        self.create_console_frame(scrollable_frame)

        self.create_readout_frame(right_panel)
        self.create_graph_frame(right_panel)

        self._set_controls_enabled(False)
        self.root.after(50, self._set_default_sash_position)

    def _set_default_sash_position(self, attempt=0):
        try:
            self.root.update_idletasks()
            content_w = self.left_scrollable_frame.winfo_reqwidth()
            target = content_w + 30 if content_w > 1 else self.LEFT_PANEL_WIDTH
            self.main_pane.sashpos(0, target)
            if abs(self.main_pane.sashpos(0) - target) > 5 and attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1))
        except tk.TclError:
            if attempt < 10:
                self.root.after(
                    100, lambda: self._set_default_sash_position(attempt + 1))

    def create_header(self):
        font_title_main = ('Segoe UI', self.FONT_SIZE_BASE + 4, 'bold')
        header_frame = tk.Frame(self.root, bg=self.CLR_HEADER)
        header_frame.pack(side='top', fill='x')

        ttk.Button(
            header_frame, text="\U0001F4C8",
            command=launch_plotter_utility, width=3).pack(
            side='right', padx=10, pady=5)
        ttk.Button(
            header_frame, text="\U0001F4DF",
            command=launch_gpib_scanner, width=3).pack(
            side='right', padx=(0, 5), pady=5)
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
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'SR830 Lock-in', 'Lakeshore 340'), measurement_active=_is_visa_measurement_active(self)), width=3)
        self.btn_visa_scanner.pack(side='right', padx=(0, 5), pady=5)

        Label(header_frame, text=PROGRAM_TITLE, bg=self.CLR_HEADER,
              fg=self.CLR_ACCENT_GOLD, font=font_title_main).pack(
            side='left', padx=20, pady=10)
        Label(header_frame, text="Version: %s" % self.PROGRAM_VERSION,
              bg=self.CLR_HEADER, fg=self.CLR_FG_LIGHT,
              font=self.FONT_BASE).pack(side='right', padx=20, pady=10)

    def create_info_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Information')
        frame.pack(pady=(5, 0), padx=10, fill='x')
        frame.grid_columnconfigure(1, weight=1)

        logo_canvas = Canvas(
            frame, width=self.LOGO_SIZE, height=self.LOGO_SIZE,
            bg=self.CLR_BG_DARK, highlightthickness=0)
        logo_canvas.grid(row=0, column=0, rowspan=3, padx=(15, 10), pady=10)

        if PIL_AVAILABLE and os.path.exists(self.LOGO_FILE_PATH):
            try:
                img = Image.open(self.LOGO_FILE_PATH)
                img.thumbnail((self.LOGO_SIZE, self.LOGO_SIZE),
                              Image.Resampling.LANCZOS)
                self.logo_image = ImageTk.PhotoImage(img)
                logo_canvas.create_image(
                    self.LOGO_SIZE / 2, self.LOGO_SIZE / 2,
                    image=self.logo_image)
            except Exception:
                logo_canvas.create_text(
                    self.LOGO_SIZE / 2, self.LOGO_SIZE / 2,
                    text="LOGO\nERROR", font=self.FONT_BASE,
                    fill=self.CLR_FG_LIGHT, justify='center')
        else:
            logo_canvas.create_text(
                self.LOGO_SIZE / 2, self.LOGO_SIZE / 2,
                text="LOGO\nMISSING", font=self.FONT_BASE,
                fill=self.CLR_FG_LIGHT, justify='center')

        institute_font = ('Segoe UI', self.FONT_SIZE_BASE + 2, 'bold')
        ttk.Label(
            frame, text="UGC-DAE Consortium for Scientific Research",
            font=institute_font).grid(
            row=0, column=1, padx=10, pady=(10, 0), sticky='sw')
        ttk.Label(frame, text="Mumbai Centre", font=institute_font).grid(
            row=1, column=1, padx=10, sticky='nw')
        ttk.Separator(frame, orient='horizontal').grid(
            row=2, column=1, sticky='ew', padx=10, pady=8)

        ttk.Label(frame, text=INFO_TEXT, justify='left',
                  style='Sub.TLabel').grid(
            row=3, column=0, columnspan=2, padx=15, pady=(0, 10), sticky='w')

    def create_connection_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Connection')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(frame, text="Keithley 6221:").grid(
            row=row, column=0, padx=(10, 6), pady=(8, 3), sticky='w')
        self.source_cb = ttk.Combobox(frame, font=self.FONT_BASE)
        self.source_cb.grid(row=row, column=1, padx=(0, 10), pady=(8, 3),
                            sticky='ew')
        self.source_cb.set(self.DEFAULT_SOURCE_ADDRESS)
        row += 1

        ttk.Label(frame, text="SR830 lock-in:").grid(
            row=row, column=0, padx=(10, 6), pady=3, sticky='w')
        self.detector_cb = ttk.Combobox(frame, font=self.FONT_BASE)
        self.detector_cb.grid(row=row, column=1, padx=(0, 10), pady=3,
                              sticky='ew')
        self.detector_cb.set(self.DEFAULT_DETECTOR_ADDRESS)
        row += 1
        ttk.Label(frame, text="Lakeshore 340:").grid(
            row=row, column=0, padx=(10, 6), pady=3, sticky='w')
        self.thermometer_cb = ttk.Combobox(frame, font=self.FONT_BASE)
        self.thermometer_cb.grid(row=row, column=1, padx=(0, 10), pady=3,
                                 sticky='ew')
        self.thermometer_cb.set(self.DEFAULT_THERMOMETER_ADDRESS)
        row += 1

        button_row = ttk.Frame(frame)
        button_row.grid(row=row, column=0, columnspan=2, padx=10, pady=(6, 6),
                        sticky='ew')
        button_row.columnconfigure((0, 1, 2), weight=1)
        ttk.Button(button_row, text="Scan",
                   command=self._scan_for_visa_instruments).grid(
            row=0, column=0, sticky='ew', padx=(0, 4))
        self.connect_button = ttk.Button(
            button_row, text="Connect", command=self.connect,
            style='Start.TButton')
        self.connect_button.grid(row=0, column=1, sticky='ew', padx=4)
        self.disconnect_button = ttk.Button(
            button_row, text="Disconnect", command=self.disconnect,
            style='Stop.TButton', state='disabled')
        self.disconnect_button.grid(row=0, column=2, sticky='ew', padx=(4, 0))
        row += 1

        self.idn_var = tk.StringVar(value="Not connected.")
        ttk.Label(frame, textvariable=self.idn_var, style='Sub.TLabel',
                  wraplength=470, justify='left').grid(
            row=row, column=0, columnspan=2, padx=10, pady=(0, 10), sticky='w')

    def _add_entry(self, frame, row, key, label, default, hint=None):
        ttk.Label(frame, text=label + ":").grid(
            row=row, column=0, padx=(10, 6), pady=3, sticky='w')
        entry = ttk.Entry(frame, font=self.FONT_BASE, width=16)
        entry.grid(row=row, column=1, padx=(0, 10), pady=3, sticky='ew')
        entry.insert(0, default)
        self.entries[key] = entry
        if hint:
            ttk.Label(frame, text=hint, style='Sub.TLabel').grid(
                row=row, column=2, padx=(0, 10), pady=3, sticky='w')
        return row + 1

    def create_drive_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Current Drive (Keithley 6221)')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(
            frame, text=DRIVE_HINT, style='Sub.TLabel', wraplength=470,
            justify='left').grid(
            row=row, column=0, columnspan=3, padx=10, pady=(6, 8), sticky='w')
        row += 1
        row = self._add_entry(frame, row, 'frequency', "Frequency (Hz)",
                              "133.0", "held for the whole run")
        row = self._add_entry(frame, row, 'current_rms', "Current (A rms)",
                              "1e-5", "sent as peak = rms x sqrt(2)")
        row = self._add_entry(frame, row, 'compliance', "Compliance (V)",
                              "10.0", "0.1 to 105 V")
        row = self._add_entry(frame, row, 'pmark_line',
                              "Phase marker line", str(PMARK_LINE_DEFAULT),
                              "trigger link 1-6, not 2")
    def create_detector_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Lock-in Front End (SR830)')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(
            frame,
            text=("Written to the SR830 at the start of a run, together with "
                  "FMOD 0 (external reference) and RSLP 1 (TTL rising edge)."),
            style='Sub.TLabel', wraplength=470, justify='left').grid(
            row=row, column=0, columnspan=3, padx=10, pady=(6, 8), sticky='w')
        row += 1

        for key, label, labels in self.LOCKIN_ENUM_ROWS:
            ttk.Label(frame, text=label + ":").grid(
                row=row, column=0, padx=(10, 6), pady=3, sticky='w')
            combo = ttk.Combobox(
                frame, font=self.FONT_BASE, state='readonly', values=labels)
            combo.grid(row=row, column=1, columnspan=2, padx=(0, 10), pady=3,
                       sticky='ew')
            combo.current(self.LOCKIN_DEFAULTS[key])
            self.enum_widgets[key] = combo
            row += 1

        row = self._add_entry(frame, row, 'harmonic', "Harmonic (n)", "1")
        row = self._add_entry(frame, row, 'phase', "Phase offset (deg)", "0.00")
        row = self._add_entry(frame, row, 'extra_settle',
                              "Extra settle (s)", "0.0",
                              "on top of N x time constant")

        self.auto_gain_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame, text="Auto Gain (AGAN) at each setpoint",
            variable=self.auto_gain_var).grid(
            row=row, column=0, columnspan=3, padx=10, pady=(4, 0), sticky='w')
        row += 1
        self.auto_phase_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame, text="Auto Phase (APHS) once at the first setpoint",
            variable=self.auto_phase_var).grid(
            row=row, column=0, columnspan=3, padx=10, pady=(0, 10), sticky='w')

    def create_temperature_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Temperature Ramp (Lakeshore 340)')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(
            frame,
            text=("The run stabilises at the start temperature, then ramps to "
                  "the end temperature while the AC resistance is logged. The "
                  "heater is put back to off when the run ends, stops or "
                  "throws. Loop 1 is enabled on the chosen input at Start; "
                  "inputs C and D need the 3462 option card."),
            style='Sub.TLabel', wraplength=470, justify='left').grid(
            row=row, column=0, columnspan=3, padx=10, pady=(6, 8), sticky='w')
        row += 1

        ttk.Label(frame, text="Input channel:").grid(
            row=row, column=0, padx=(10, 6), pady=3, sticky='w')
        self.channel_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=THERMOMETER_CHANNELS)
        self.channel_cb.grid(row=row, column=1, columnspan=2, padx=(0, 10),
                             pady=3, sticky='ew')
        self.channel_cb.current(0)
        row += 1

        ttk.Label(frame, text="Heater range (RANGE 0-5):").grid(
            row=row, column=0, padx=(10, 6), pady=3, sticky='w')
        self.heater_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=HEATER_RANGE_LABELS)
        self.heater_cb.grid(row=row, column=1, columnspan=2, padx=(0, 10),
                            pady=3, sticky='ew')
        self.heater_cb.current(3)
        row += 1

        row = self._add_entry(frame, row, 'start_temp', "Start temp (K)",
                              "300.0")
        row = self._add_entry(frame, row, 'end_temp', "End temp (K)", "100.0")
        row = self._add_entry(frame, row, 'rate', "Ramp rate (K/min)", "1.0",
                              "magnitude; direction is start -> end")
        # The default is a cooling ramp, 300 K down to 100 K, so the cutoff
        # sits BELOW the end temperature: it has to be beyond the end in the
        # direction of travel or the run trips before it has finished.
        row = self._add_entry(frame, row, 'cutoff', "Safety cutoff (K)",
                              "90.0", "beyond the end, in the ramp direction")
        row = self._add_entry(frame, row, 'stabilise_window',
                              "Stabilise window (K)", "2.0")
        row = self._add_entry(frame, row, 'interval',
                              "Logging interval (s)", "10.0")

    def create_geometry_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Sample Geometry (optional)')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(frame, text="Geometry:").grid(
            row=row, column=0, padx=(10, 6), pady=(8, 3), sticky='w')
        self.geometry_cb = ttk.Combobox(
            frame, font=self.FONT_BASE, state='readonly',
            values=GEOMETRY_LABELS)
        self.geometry_cb.grid(row=row, column=1, columnspan=2, padx=(0, 10),
                              pady=(8, 3), sticky='ew')
        self.geometry_cb.current(0)
        row += 1

        row = self._add_entry(frame, row, 'width', "Width (mm)", "1.0")
        row = self._add_entry(frame, row, 'thickness', "Thickness (um)",
                              "100.0")
        row = self._add_entry(frame, row, 'length',
                              "Probe separation (mm)", "1.0")
        ttk.Label(
            frame,
            text=("Length is the distance between the two VOLTAGE probes, "
                  "not the length of the sample."),
            style='Sub.TLabel', wraplength=470, justify='left').grid(
            row=row, column=0, columnspan=3, padx=10, pady=(0, 10), sticky='w')

    def create_run_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Run')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(1, weight=1)

        row = 0
        row = self._add_entry(frame, row, 'sample', "Sample name", "")
        row = self._add_entry(frame, row, 'operator', "Operator", "")

        ttk.Button(
            frame, text="Browse Save Location...",
            command=self._browse_file_location).grid(
            row=row, column=0, columnspan=3, padx=10, pady=(3, 6), sticky='ew')
        row += 1

        self.save_path_var = tk.StringVar(value="No save location chosen.")
        ttk.Label(frame, textvariable=self.save_path_var, style='Sub.TLabel',
                  wraplength=470, justify='left').grid(
            row=row, column=0, columnspan=3, padx=10, pady=(0, 6), sticky='w')
        row += 1

        button_row = ttk.Frame(frame)
        button_row.grid(row=row, column=0, columnspan=3, padx=10, pady=(0, 10),
                        sticky='ew')
        button_row.columnconfigure((0, 1), weight=1)
        self.start_button = ttk.Button(
            button_row, text="Start Measurement", command=self.start_run,
            style='Start.TButton', state='disabled')
        self.start_button.grid(row=0, column=0, sticky='ew', padx=(0, 4))
        self.stop_button = ttk.Button(
            button_row, text="Stop and Current Off", command=self.stop_run,
            style='Stop.TButton', state='disabled')
        self.stop_button.grid(row=0, column=1, sticky='ew', padx=(4, 0))

    def create_console_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Console Output')
        frame.pack(pady=5, padx=10, fill='both', expand=True)
        self.console_widget = scrolledtext.ScrolledText(
            frame, state='disabled', height=10, bg=self.CLR_CONSOLE_BG,
            fg=self.CLR_FG_LIGHT, font=self.FONT_CONSOLE, wrap='word',
            bd=0, relief='flat')
        self.console_widget.pack(pady=5, padx=5, fill='both', expand=True)
        self.log("Console initialized. Set the addresses and press Connect.")
        for line in CONSOLE_REMINDERS:
            self.log(line)
        if not PYVISA_AVAILABLE:
            self.log("CRITICAL: PyVISA not found. Install it with "
                     "'pip install pyvisa'.")

    def create_readout_frame(self, parent):
        frame = ttk.LabelFrame(parent, text='Live Readout')
        frame.pack(side='top', fill='x', padx=5, pady=(5, 0))

        numbers = tk.Frame(frame, bg=self.CLR_GRAPH_BG)
        numbers.pack(fill='x', padx=8, pady=8)

        self.readout_vars = {}
        cells = [            ('resistance', 'R in-phase (Ohm)'),
            ('voltage', 'X (V)'),
            ('theta', 'Theta (deg)'),
            ('freq', 'Locked f (Hz)'),
            ('temperature', 'Temperature (K)'),
        ]
        numbers.columnconfigure(tuple(range(len(cells))), weight=1)
        for index, (key, title) in enumerate(cells):
            cell = tk.Frame(numbers, bg=self.CLR_GRAPH_BG)
            cell.grid(row=0, column=index, sticky='ew', padx=6, pady=4)
            ttk.Label(cell, text=title, style='ReadoutName.TLabel').pack()
            var = tk.StringVar(value="--")
            ttk.Label(cell, textvariable=var, style='Readout.TLabel').pack()
            self.readout_vars[key] = var

        self.status_var = tk.StringVar(value="Idle.")
        ttk.Label(frame, textvariable=self.status_var, style='Sub.TLabel',
                  wraplength=900, justify='left').pack(
            fill='x', padx=10, pady=(0, 8))

    def create_graph_frame(self, parent):
        graph_container = ttk.LabelFrame(parent, text='Live Plot')
        graph_container.pack(fill='both', expand=True, padx=5, pady=5)

        self.figure = Figure(figsize=(7, 6), dpi=100,
                             facecolor=self.CLR_GRAPH_BG)
        self.canvas = FigureCanvasTkAgg(self.figure, graph_container)
        self.ax_main = self.figure.add_subplot(2, 1, 1)
        self.ax_sub = self.figure.add_subplot(2, 1, 2)
        self.line_main, = self.ax_main.plot(
            [], [], color=self.CLR_ACCENT_RED, marker='o', markersize=4,
            linestyle='-')
        self.line_sub, = self.ax_sub.plot(
            [], [], color=self.CLR_FG_LIGHT, marker='.', markersize=4,
            linestyle='-')
        self.ax_main.set_title("Resistance vs. temperature",
                               fontweight='bold')
        self.ax_main.set_xlabel("Temperature (K)")
        self.ax_main.set_ylabel("R (Ohm)")
        self.ax_sub.set_title("Temperature vs. time", fontweight='bold')
        self.ax_sub.set_xlabel("Elapsed time (s)")
        self.ax_sub.set_ylabel("Temperature (K)")
        for axis in (self.ax_main, self.ax_sub):
            axis.grid(True, linestyle='--', alpha=0.6)
        self.figure.tight_layout(pad=2.5)
        self.canvas.get_tk_widget().pack(
            fill=tk.BOTH, expand=True, padx=5, pady=5)

    # ---------------------------------------------------------------- logging
    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console_widget.config(state='normal')
        self.console_widget.insert('end', "[%s] %s\n" % (timestamp, message))
        self.console_widget.see('end')
        self.console_widget.config(state='disabled')

    # --------------------------------------------------------- worker plumbing
    def _process_action_queue(self):
        try:
            while True:
                kind, description, payload, callback = \
                    self.action_queue.get_nowait()
                if kind == 'connect_failed':
                    what, address = description
                    for line in diagnose_connection_failure(
                            what, address, payload):
                        self.log(line)
                    self.idn_var.set("Not connected.")
                    self.connect_button.config(state='normal')
                elif kind == 'log':
                    self.log(payload)
                elif kind == 'error':
                    self.log("ERROR (%s): %s" % (description, payload))
                else:
                    if description:
                        self.log(description)
                    if callback is not None:
                        callback(payload)
        except queue.Empty:
            pass
        self.root.after(150, self._process_action_queue)

    def _set_controls_enabled(self, connected):
        state = 'normal' if connected else 'disabled'
        self.start_button.config(state=state)
        self.connect_button.config(state='disabled' if connected else 'normal')
        self.disconnect_button.config(state=state)

    # ------------------------------------------------------------- connection
    def _scan_for_visa_instruments(self):
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA not installed.")
            return
        try:
            rm = pyvisa.ResourceManager()
            self.log("Scanning for VISA instruments...")
            resources = rm.list_resources()
            if resources:
                self.log("Found: %s" % (resources,))
                for combo in self._address_widgets():
                    combo['values'] = resources
                # Pre-select the lab's 340 at IEEE address 19. A hint only:
                # the *IDN? check at connect is what decides.
                preferred = [r for r in resources
                             if _is_gpib_address(r, LAKESHORE340_ADDRESS_HINT)]
                if preferred:
                    self.thermometer_cb.set(preferred[0])
                    self.log("Lakeshore 340 box set to %s (address 19 hint)."
                             % preferred[0])
            else:
                self.log("No VISA instruments found.")
        except Exception as exc:
            self.log("ERROR during VISA scan: %s" % exc)

    def _address_widgets(self):
        widgets = [self.source_cb, self.detector_cb]
        widgets.append(self.thermometer_cb)
        return widgets

    def connect(self):
        if not PYVISA_AVAILABLE:
            self.log("ERROR: PyVISA is not installed, cannot connect.")
            return
        addresses = [combo.get().strip() for combo in self._address_widgets()]
        if not all(addresses):
            self.log("ERROR: every VISA address box has to be filled in.")
            return
        if len(set(addresses)) != len(addresses):
            self.log("ERROR: two instruments were given the same address. "
                     "Each address belongs to exactly one instrument.")
            return

        channel = self.channel_cb.get()
        self.connect_button.config(state='disabled')
        self.log("Connecting to %s ..." % ", ".join(addresses))
        threading.Thread(
            target=self._connect_worker, args=(addresses, channel),
            daemon=True).start()

    def _connect_worker(self, addresses, channel="A"):
        opened = []

        def fail(what, address, exc):
            for instrument in reversed(opened):
                try:
                    instrument.close()
                except Exception:
                    pass
            self.action_queue.put(
                ('connect_failed', (what, address), exc, None))

        try:
            with self.io_lock:
                source = K6221WaveSource(addresses[0])
            opened.append(source)
        except Exception as exc:
            fail("Keithley 6221", addresses[0], exc)
            return

        try:
            with self.io_lock:
                detector = SR830Lockin(addresses[1])
            opened.append(detector)
        except Exception as exc:
            fail("SR830", addresses[1], exc)
            return

        try:
            with self.io_lock:
                thermometer = Lakeshore340Controller(
                    addresses[2], channel)
            opened.append(thermometer)
        except Exception as exc:
            fail("Lakeshore 340", addresses[2], exc)
            return

        self.action_queue.put(
            ('ok', None, (source, detector, thermometer), self._on_connected))

    def _on_connected(self, payload):
        self.source, self.detector, self.thermometer = payload
        self.log("6221 connected.   *IDN? -> %s" % self.source.idn)
        self.log("SR830 connected. -> %s"
                 % self.detector.idn)
        summary = ["%s  @  %s" % (self.source.idn, self.source.address),
                   "%s  @  %s" % (self.detector.idn, self.detector.address)]
        self.log("Lakeshore 340 connected. -> %s"
                 % self.thermometer.idn)
        self.log("Lakeshore 340 CLIMIT? 1: %s."
                 % self.thermometer.describe_limits())
        summary.append("%s  @  %s  (channel %s)"
                       % (self.thermometer.idn, self.thermometer.address,
                          self.thermometer.channel))
        self.idn_var.set("\n".join(summary))
        self._set_controls_enabled(True)

    def disconnect(self):
        if self.is_running:
            self.stop_run()
        unconfirmed = False
        for name in ('thermometer', 'source', 'detector'):
            instrument = getattr(self, name)
            if instrument is None:
                continue
            setattr(self, name, None)
            try:
                with self.io_lock:
                    instrument.close()
                if getattr(instrument, 'output_off_verified', True) is False:
                    unconfirmed = True
            except Exception as exc:
                self.log("Warning during disconnect (%s): %s" % (name, exc))
        self.idn_var.set("Not connected.")
        self._set_controls_enabled(False)
        if unconfirmed:
            self.log("CRITICAL: Disconnected, but the 6221 did not confirm "
                     "that its output is off. CHECK FRONT PANEL.")
        else:
            self.log("Disconnected. The 6221 output was switched off.")

    # ---------------------------------------------------------------- reading
    def _read_parameters(self):
        """Everything the run needs, validated, or a ValueError with a reason."""
        def number(key, label):
            text = self.entries[key].get().strip()
            try:
                value = float(text)
            except ValueError:
                raise ValueError("%s: '%s' is not a number." % (label, text))
            if not math.isfinite(value):
                raise ValueError("%s must be a finite number." % label)
            return value

        compliance = number('compliance', "Compliance")
        pmark_line = PMARK_LINE_DEFAULT
        if USE_PHASE_MARKER:
            pmark_line = int(number('pmark_line', "Phase marker line"))
            if not PMARK_LINE_MIN <= pmark_line <= PMARK_LINE_MAX:
                raise ValueError(
                    "The phase marker line must be between %d and %d."
                    % (PMARK_LINE_MIN, PMARK_LINE_MAX))
            if pmark_line == 2:
                raise ValueError(
                    "Trigger link line 2 is the 6221 trigger layer output "
                    "line. Using it for the phase marker returns -221 "
                    "Settings Conflict.")

        frequency = number('frequency', "Frequency")
        current_rms = number('current_rms', "Current")
        if current_rms <= 0:
            raise ValueError("The current must be greater than zero.")
        current_peak = peak_from_rms(current_rms)
        validate_drive(frequency, current_peak, compliance)
        drive_params = {
            'frequency': frequency,
            'current_peak': current_peak,
            'drive_description': "%.4f Hz, %.4E A rms, held for the whole run"
                                 % (frequency, current_rms),
        }

        harmonic = int(number('harmonic', "Harmonic"))
        phase = number('phase', "Phase offset")
        if not HARM_MIN <= harmonic <= HARM_MAX:
            raise ValueError(
                "Harmonic must be between %d and %d." % (HARM_MIN, HARM_MAX))
        if not PHAS_MIN <= phase <= PHAS_MAX:
            raise ValueError(
                "Phase must be between %g and %g degrees."
                % (PHAS_MIN, PHAS_MAX))
        detector_codes = {key: combo.current()
                          for key, combo in self.enum_widgets.items()}
        if (isinstance(detector_codes['isrc'], bool)
                or detector_codes['isrc'] not in VOLTAGE_ISRC_CODES):
            raise ValueError(
                "Input configuration ISRC=%r is not a voltage input. This "
                "voltage-mode resistivity module only supports 0 (A) or "
                "1 (A-B)." % (detector_codes['isrc'],))
        extra_settle = number('extra_settle', "Extra settle")
        if extra_settle < 0:
            raise ValueError("The extra settle time cannot be negative.")
        settle = settle_seconds(
            detector_codes['oflt'], detector_codes['ofsl'], extra_settle,
            frequency_hz=frequency)
        detector_params = {
            'harmonic': harmonic,
            'phase': phase,
            'codes': detector_codes,
            'auto_gain': self.auto_gain_var.get(),
            'auto_phase': self.auto_phase_var.get(),
        }

        start_temp = number('start_temp', "Start temp")
        end_temp = number('end_temp', "End temp")
        rate = abs(number('rate', "Ramp rate"))
        cutoff = number('cutoff', "Safety cutoff")
        stabilise_window = number('stabilise_window', "Stabilise window")
        interval = number('interval', "Logging interval")
        if start_temp <= 0 or end_temp <= 0 or cutoff <= 0:
            raise ValueError(
                "Start temp, end temp, and safety cutoff must be greater than "
                "0 K.")
        if not RAMP_RATE_MIN <= rate <= RAMP_RATE_MAX:
            raise ValueError(
                "The ramp rate must be between %g and %g K/min."
                % (RAMP_RATE_MIN, RAMP_RATE_MAX))
        if start_temp == end_temp:
            raise ValueError(
                "The start and end temperatures are the same: there is "
                "nothing to ramp.")
        if stabilise_window <= 0:
            raise ValueError("The stabilise window must be positive.")
        if interval < 0:
            raise ValueError("The logging interval cannot be negative.")
        # The cutoff has to be beyond the end temperature in the direction of
        # travel, or the run trips before it has finished.
        if end_temp > start_temp and cutoff <= end_temp:
            raise ValueError(
                "Heating from %g K to %g K: the safety cutoff must be above "
                "the end temperature." % (start_temp, end_temp))
        if end_temp < start_temp and cutoff >= end_temp:
            raise ValueError(
                "Cooling from %g K to %g K: the safety cutoff must be below "
                "the end temperature." % (start_temp, end_temp))
        temperature_params = {
            'channel': self.channel_cb.get(),
            'heater_range': self.heater_cb.get(),
            'start_temp': start_temp,
            'end_temp': end_temp,
            'rate': rate,
            'cutoff': cutoff,
            'stabilise_window': stabilise_window,
            'interval': interval,
        }

        geometry_code = self.geometry_cb.current()
        if geometry_code == 0:
            # No resistivity is asked for, so the dimension boxes are not read
            # at all: a blank one must not stop a resistance-only run.
            geometry = {'code': 0, 'width': 0.0, 'thickness': 0.0,
                        'length': 0.0}
        else:
            geometry = {
                'code': geometry_code,
                # The boxes are in mm and um because that is what a sample is
                # measured in; everything below this line is metres.
                'width': number('width', "Width") * 1e-3,
                'thickness': number('thickness', "Thickness") * 1e-6,
                'length': number('length', "Probe separation") * 1e-3,
            }
            # Fail here rather than on the first point, with the source live.
            resistivity_from_resistance(
                1.0, geometry_code, geometry['width'], geometry['thickness'],
                geometry['length'])

        sample = self.entries['sample'].get().strip()
        if not sample:
            raise ValueError("A sample name is needed for the output file.")
        if not self.file_location_path:
            raise ValueError("Choose a save location first.")

        params = {
            'compliance': compliance,
            'pmark_line': pmark_line,
            'pmark_phase': PMARK_PHASE_DEFAULT,
            'settle': settle,
            'detector': detector_params,
            'geometry': geometry,
            'sample': sample,
            'operator': self.entries['operator'].get().strip(),
        }
        params.update(drive_params)
        params['temperature'] = temperature_params
        return params

    # -------------------------------------------------------------- the run
    def start_run(self):
        if (self.source is None or self.detector is None
                or self.thermometer is None):
            self.log("Not connected. Press Connect first.")
            return
        try:
            params = self._read_parameters()
        except ValueError as exc:
            self.log("Rejected: %s" % exc)
            messagebox.showwarning("Check the settings", str(exc))
            return
        if params['detector']['auto_gain'] and \
                params['detector']['codes']['oflt'] > AGAN_MAX_OFLT_CODE:
            self.log(
                "Auto Gain is switched off for this run: AGAN does nothing "
                "above a 1 s time constant (SR830 manual, AUTO FUNCTIONS).")
            params['detector']['auto_gain'] = False
        if self.thermometer.channel != params['temperature']['channel']:
            message = ("The thermometer was opened on channel %s. Disconnect "
                       "and connect again to read channel %s."
                       % (self.thermometer.channel,
                          params['temperature']['channel']))
            self.log("Rejected: %s" % message)
            messagebox.showwarning("Check the settings", message)
            return
        control = params['temperature']
        try:
            self.thermometer.check_limits(
                (control['start_temp'], control['end_temp'],
                 control['cutoff']), control['heater_range'])
        except ValueError as exc:
            self.log("Rejected: %s" % exc)
            messagebox.showwarning("Check the settings", str(exc))
            return

        self.params = params
        self.last_htr_error = 0
        self.is_running = True
        self.stop_requested = False
        self.start_button.config(state='disabled')
        self.stop_button.config(state='normal')
        self.disconnect_button.config(state='disabled')
        for values in self.data_storage.values():
            values.clear()
        self.line_main.set_data([], [])
        self.line_sub.set_data([], [])
        self.canvas.draw_idle()
        self.start_time = time.time()
        self.status_var.set("Configuring instruments...")
        self.log("Run started. %s" % params['drive_description'])
        self.log("Settling %.3f s at each setpoint." % params['settle'])

        self._worker_thread = threading.Thread(
            target=self._run_worker, daemon=True)
        self._worker_thread.start()
        self.root.after(100, self._process_data_queue)

    def stop_run(self):
        """Ask the worker to stop. The current goes off in the worker thread."""
        if not self.is_running:
            return
        self.stop_requested = True
        self.stop_button.config(state='disabled')
        self.log("Stop requested. Switching the 6221 output off.")

    def _open_log_file(self, detector_settings):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = "%s_%s_%s.dat" % (
            self.params['sample'], stamp, FILE_SUFFIX)
        self.data_filepath = os.path.join(self.file_location_path, filename)
        with open(self.data_filepath, 'w') as handle:
            handle.write(build_log_header(
                self.params['sample'], self.params['operator'],
                self.source, self.detector, self.thermometer,
                detector_settings, self.params))
            handle.flush()
            os.fsync(handle.fileno())
        return filename

    def _detector_settings(self):
        """The lock-in's own state, read back from the lock-in itself."""
        return self.detector.read_settings()

    def _measure_point(self, frequency, current_rms):
        """One reading, converted to a resistance. Called from the worker only.

        The auto functions move the output, so anything that calls them has to
        settle again before it reads: that is the caller's job, not this one's.
        """
        with self.io_lock:
            locked_hz = self.detector.read_reference_frequency()
            x_volts, y_volts, r_volts, theta = self.detector.snap()
            lia = self.detector.read_lia_status()
            sens_code = self.detector.read_sensitivity()
        problems = lockin_health(
            lia, frequency, locked_hz, x_volts, sens_code, y_volts=y_volts)
        resistance, magnitude, _theta_check = resistance_from_lockin(
            x_volts, y_volts, current_rms)
        return {
            'resistance': resistance,
            'magnitude': magnitude,
            'voltage': abs(x_volts),
            'locked_hz': locked_hz,
            'x': x_volts, 'y': y_volts, 'r_volts': r_volts, 'theta': theta,
            'problems': problems,
        }

    def _auto_functions(self, first_point, settle_s=None):
        """AGAN / APHS if they were asked for. True if the output was moved."""
        params = self.params['detector']
        do_phase = bool(params['auto_phase'] and first_point)
        do_gain = bool(params['auto_gain'])
        moved = False
        if do_phase:
            with self.io_lock:
                new_phase = self.detector.auto_phase(stop_check=lambda: getattr(self, 'stop_requested', False))
            moved = True
            if new_phase is not None:
                params['phase'] = new_phase
                self.data_queue.put((
                    'log', "Auto Phase completed: PHAS? = %.2f deg."
                    % new_phase))
                self.data_queue.put(('lockin_state', {'phase': new_phase}))
            elif getattr(self.detector, 'last_auto_timed_out', False):
                self.data_queue.put((
                    'log', "WARNING: SR830 did not report APHS complete "
                           "(*STB? IFC) before timeout."))
            if do_gain:
                wait_s = self.params['settle'] if settle_s is None else settle_s
                if not self._sleep_interruptibly(wait_s):
                    return False
        if do_gain:
            with self.io_lock:
                new_sens = self.detector.auto_gain(stop_check=lambda: getattr(self, 'stop_requested', False))
            moved = True
            if new_sens is not None:
                if 'codes' in params:
                    params['codes']['sens'] = new_sens
                sens_label = (
                    SENS_LABELS[new_sens]
                    if 0 <= new_sens < len(SENS_LABELS)
                    else "code %d" % new_sens)
                self.data_queue.put((
                    'log', "Auto Gain completed: SENS? = %s (code %d)."
                    % (sens_label, new_sens)))
                self.data_queue.put(('lockin_state', {'sens': new_sens}))
            elif getattr(self.detector, 'last_auto_timed_out', False):
                self.data_queue.put((
                    'log', "WARNING: SR830 did not report AGAN complete "
                           "(*STB? IFC) before timeout."))
        return moved

    def _prepare_instruments(self):
        """Configure everything, open the file, and return its name."""
        params = self.params
        with self.io_lock:
            codes = params['detector']['codes']
            self.detector.configure_for_external_reference(
                params['detector']['harmonic'], params['detector']['phase'],
                codes['isrc'], codes['icpl'], codes['ignd'], codes['ilin'],
                codes['sync'], codes['sens'], codes['oflt'], codes['ofsl'],
                codes['rmod'])
            self.thermometer.prepare()
            self.data_queue.put(
                ('log', "Lakeshore 340: loop 1 enabled on input %s "
                 "(CSET/CMODE verified), ramp off, heater off. CLIMIT? 1: %s."
                 % (self.thermometer.channel,
                    self.thermometer.describe_limits())))
            control = params['temperature']
            self.thermometer.check_limits(
                (control['start_temp'], control['end_temp'],
                 control['cutoff']), control['heater_range'])
            self.source.prepare(
                params['compliance'], USE_PHASE_MARKER,
                params['pmark_line'], params['pmark_phase'])
            code, text = self.source.read_error()
            settings = self._detector_settings()
        if code:
            self.data_queue.put(
                ('log', "6221 reported error %d: %s" % (code, text)))
        return self._open_log_file(settings)

    def _apply_drive(self, frequency, current_peak):
        """Set the 6221 going, and refuse to carry on if it complained."""
        with self.io_lock:
            self.source.set_drive(frequency, current_peak)
            code, text = self.source.read_error()
        if code:
            raise RuntimeError(
                "The 6221 refused the setpoint: %d, %s" % (code, text))

    def _emit_point(self, point, frequency, current_peak, current_rms,
                    temperature):
        """Complete a raw detector reading and hand it to the GUI thread."""
        geometry = self.params['geometry']
        resistivity = resistivity_from_resistance(
            point['resistance'], geometry['code'], geometry['width'],
            geometry['thickness'], geometry['length'])
        point.update({
            'elapsed': time.time() - self.start_time,
            'frequency': frequency,
            'current_peak': current_peak,
            'current_rms': current_rms,
            'temperature': temperature,
            'resistivity': resistivity,
            'sheet': sheet_resistance(resistivity, geometry['thickness']),
        })
        self.data_queue.put(('point', point))

    def _arm_link(self):
        """LINK-RETRY-1: from here on a lost link is waited for until Stop."""
        def log(text):
            self.data_queue.put(('log', text))

        def check():
            with self.io_lock:
                self.detector.drop_late_replies()
            source_is_on(self.source.instrument.query, "K6221")
        self.meter = MeterRetry("SR830", log, idle_s=1.0, check=check)
        thermometer = self.thermometer
        if getattr(thermometer, 'instrument', None) is None:
            return None
        thermometer.instrument = arm_link(
            thermometer.instrument, "Lake Shore 340", lambda: self.stop_requested,
            True, log, self.meter.recheck, getattr(thermometer, 'address', ''))
        return thermometer.instrument

    def _measure_or_nan(self, frequency, current_rms):
        """_measure_point(), or a row of NaN while the SR830 is silent, so
        that the temperature is still logged and the cutoffs still act."""
        point = self.meter.read(
            lambda: self._measure_point(frequency, current_rms), lost=None)
        if point is None:
            nan = float('nan')
            point = dict.fromkeys(
                ('resistance', 'magnitude', 'voltage', 'spread', 'locked_hz',
                 'x', 'y', 'r_volts', 'theta'), nan)
            point.update(count=0, problems=["SR830 not answering"])
        return point

    def _run_worker(self):
        """Stabilise, ramp, and log R against T all the way along the ramp."""
        params = self.params
        control = params['temperature']
        frequency = params['frequency']
        current_peak = params['current_peak']
        current_rms = rms_from_peak(current_peak)
        heating = control['end_temp'] > control['start_temp']
        first_point = True
        reason = "Stopped."
        terminal_event = None
        try:
            self._set_keep_awake(True)
            self.data_queue.put(
                ('log', "Output file: %s" % self._prepare_instruments()))
            link = self._arm_link()

            # --- 1. Stabilise at the start temperature -----------------------
            # The heater is only opened once the sample is at or below the
            # start temperature. Above it, the run waits for the cryostat to
            # bring it down: pushing the heater at a sample that is already
            # too hot only makes the wait longer.
            self.data_queue.put((
                'status', "Stabilising at %.3f K." % control['start_temp']))
            invalid_count = 0
            while not self.stop_requested:
                with self.io_lock:
                    temperature, status = \
                        self.thermometer.read_temperature_status()
                    self._check_heater_status()
                temp_invalid = (
                    status != 0
                    or not (math.isfinite(temperature) and temperature > 0.0))
                if temp_invalid:
                    invalid_count += 1
                    self.data_queue.put((
                        'log', "Lakeshore 340 RDGST? %s = %d (%s) at "
                        "%.3f K (%d in a row); sample ignored for stabilisation."
                        % (self.thermometer.channel, status,
                           describe_reading_status(status) or "invalid T",
                           temperature, invalid_count)))
                    # DO NOT stop the run after N bad temperature readings (user rule, 23 Dec 2026):
                    # it does not make sense for our setups. A sensor or controller can give bad
                    # readings for a while and then recover, and a stop throws away a good run.
                    # Bad readings are only logged and flagged. While they last the software
                    # cutoff cannot see the temperature, so check the heater if this is logged.
                    if not self._sleep_interruptibly(
                            max(2.0, control['interval'])):
                        break
                    continue
                invalid_count = 0
                error = temperature - control['start_temp']
                if abs(error) <= control['stabilise_window']:
                    self.data_queue.put((
                        'log', "Stabilised at %.3f K (window %.3f K)."
                        % (temperature, control['stabilise_window'])))
                    break
                with self.io_lock:
                    if error > control['stabilise_window']:
                        self.thermometer.set_heater_range("Off")
                    else:
                        self.thermometer.stop_ramp()
                        self.thermometer.set_setpoint(control['start_temp'])
                        self.thermometer.set_heater_range(
                            control['heater_range'])
                self.data_queue.put((
                    'status',
                    "Stabilising: T = %.3f K, target %.3f K (%s)."
                    % (temperature, control['start_temp'],
                       "cooling, heater off" if error > 0 else "heating")))
                if not self._sleep_interruptibly(
                        max(2.0, control['interval'])):
                    break
            if self.stop_requested:
                terminal_event = ('done', reason)
                return

            # --- 2. Drive on, and settle before the ramp starts --------------
            self._apply_drive(frequency, current_peak)
            self.data_queue.put((
                'status', "Drive on at %.4f Hz, %.4E A rms. Settling %.2f s."
                % (frequency, current_rms, params['settle'])))
            if not self._sleep_interruptibly(params['settle']):
                terminal_event = ('done', reason)
                return
            if self._auto_functions(first_point):
                if not self._sleep_interruptibly(params['settle']):
                    terminal_event = ('done', reason)
                    return
            if self.stop_requested:
                terminal_event = ('done', reason)
                return
            first_point = False

            # --- 3. Ramp, logging as it goes --------------------------------
            pin_temp = None
            pin_invalid = 0
            while not self.stop_requested:
                with self.io_lock:
                    t_read, st_read = \
                        self.thermometer.read_temperature_status()
                if (st_read == 0 and math.isfinite(t_read)
                        and 0.0 < t_read < 1500.0):
                    pin_temp = t_read
                    break
                pin_invalid += 1
                self.data_queue.put((
                    'log', "Lakeshore 340 RDGST? %s = %d (%s) before ramp "
                    "start (%d in a row); waiting for valid reading."
                    % (self.thermometer.channel, st_read,
                       describe_reading_status(st_read) or "invalid T",
                       pin_invalid)))
                # No stop on repeated bad readings here either: see the note above.
                if not self._sleep_interruptibly(1.0):
                    break
            if self.stop_requested or pin_temp is None:
                terminal_event = ('done', reason)
                return
            with self.io_lock:
                pin_temp = whole(
                    link, lambda t_now: self.thermometer.start_ramp(
                    control['end_temp'], control['rate'],
                    control['heater_range'], t_now),
                    pin_temp, lambda: self.thermometer.read_temperature())
            self.data_queue.put((
                'log', "Ramp armed from %.3f K (setpoint pinned there "
                "first): %.3f K at %.4f K/min, heater %s (RANGE %d)."
                % (pin_temp, control['end_temp'], control['rate'],
                   control['heater_range'],
                   heater_range_code(control['heater_range']))))
            self.start_time = time.time()

            invalid_count = 0
            while not self.stop_requested:
                gaps = gaps_of(link)
                with self.io_lock:
                    temperature, status = \
                        self.thermometer.read_temperature_status()
                    heater_percent = self.thermometer.read_heater_output()
                    self._check_heater_status()
                if gaps_of(link) != gaps:
                    continue      # an outage in the middle: read T again
                point = self._measure_or_nan(frequency, current_rms)
                temp_invalid = (
                    status != 0
                    or not (math.isfinite(temperature) and temperature > 0.0))
                if status:
                    point['problems'].append(
                        "Lakeshore 340 RDGST? %s = %d (%s)"
                        % (self.thermometer.channel, status,
                           describe_reading_status(status)))
                elif temp_invalid:
                    point['problems'].append(
                        "Lakeshore 340 invalid temperature reading %r K"
                        % (temperature,))
                self._emit_point(point, frequency, current_peak, current_rms,
                                 temperature)
                self.data_queue.put((
                    'status',
                    "Ramping to %.3f K: T = %.3f K, R = %.5G Ohm, "
                    "heater %.1f %%."
                    % (control['end_temp'], temperature,
                       point['resistance'], heater_percent)))
                if temp_invalid:
                    invalid_count += 1
                    # No stop on repeated bad readings here either: see the note above.
                    if not self._sleep_interruptibly(control['interval']):
                        break
                    continue
                invalid_count = 0

                # The cutoff is checked before the end temperature, because a
                # run that has passed its cutoff is a run whose heater is to
                # be shut regardless of how close to the end it looks.
                if ((heating and temperature >= control['cutoff'])
                        or (not heating and temperature <= control['cutoff'])):
                    reason = ("Safety cutoff reached at %.3f K."
                              % temperature)
                    break
                if ((heating and temperature >= control['end_temp'])
                        or (not heating
                            and temperature <= control['end_temp'])):
                    reason = "End temperature reached at %.3f K." % temperature
                    break
                if not self._sleep_interruptibly(control['interval']):
                    break

            terminal_event = ('done', reason)
        except LinkDown as exc:       # Stop during an outage
            terminal_event = (('done', reason) if self.stop_requested
                              else ('failed', exc))
        except Exception as exc:
            terminal_event = ('failed', exc)
        finally:
            self._safe_shutdown()
            self._set_keep_awake(False)
            self.data_queue.put(terminal_event or ('done', reason))

    def _check_heater_status(self):
        """HTRST? once per poll; a change is logged once (beep + banner).

        Runs in the worker with the io_lock already held. No dialog: the
        run may be unattended.
        """
        code, text = self.thermometer.read_heater_status()
        if code == self.last_htr_error:
            return
        self.last_htr_error = code
        if code:
            self.data_queue.put((
                'log', "!!! Lakeshore 340 HEATER ERROR: HTRST? = %d (%s) !!!"
                % (code, text)))
            self.data_queue.put((
                'status', "Lakeshore 340 heater error %d: %s. Check the "
                "heater leads." % (code, text)))
            self.data_queue.put(('bell', None))
        else:
            self.data_queue.put((
                'log', "Lakeshore 340 heater error cleared (HTRST? = 0)."))

    def _set_keep_awake(self, enable):
        """Prevent Windows sleep during overnight runs; no-op elsewhere."""
        try:
            flags = 0x80000000 | (0x00000001 if enable else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    def _safe_shutdown(self):
        """Heater OFF first (thermal safety), then Keithley 6221 output off.

        Every exit path from the worker arrives here: finished, stopped, or
        thrown. The heater is always turned off BEFORE waiting on the 6221 so
        a slow/hung current source cannot delay heater shutdown.
        """
        self._heater_off_confirmed = True
        end_link(getattr(self.thermometer, 'instrument', None))
        try:
            with self.io_lock:
                if self.thermometer is not None:
                    log_cb = lambda msg: self.data_queue.put(('log', msg))
                    try:
                        ok = self.thermometer.shutdown(log_fn=log_cb)
                    except TypeError:
                        ok = self.thermometer.shutdown()
                    if ok is False:
                        self._heater_off_confirmed = False
                        self.data_queue.put(('bell', None))
        except Exception as exc:
            self._heater_off_confirmed = False
            self.data_queue.put(
                ('log', "Warning during thermometry shutdown: %s" % exc))
            self.data_queue.put(('bell', None))
        self._output_off_confirmed = True
        try:
            with self.io_lock:
                if self.source is not None:
                    if self.source.output_off() is False:
                        self._output_off_confirmed = False
        except Exception as exc:
            self._output_off_confirmed = False
            self.data_queue.put(
                ('log', "Warning: could not switch the 6221 output off: %s"
                 % exc))
        if not self._output_off_confirmed:
            self.data_queue.put((
                'log', "CRITICAL: Keithley 6221 output OFF was NOT confirmed! "
                "OUTPUT / HEATER STATE UNKNOWN - CHECK FRONT PANEL."))

    def _shutdown_unconfirmed(self):
        """True when an instrument did not confirm that it is off."""
        source = getattr(self, 'source', None)
        return (not getattr(self, '_output_off_confirmed', True)
                or not getattr(self, '_heater_off_confirmed', True)
                or getattr(source, 'output_off_verified', True) is False)

    def _sleep_interruptibly(self, seconds):
        """Sleep in slices so Stop does not have to wait out a 10 s settle."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            if self.stop_requested:
                return False
            time.sleep(min(0.1, max(0.0, deadline - time.time())))
        return not self.stop_requested

    def _durable_write(self, path, text):
        with open(path, 'a') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

    def _write_or_buffer(self, path, text):
        if self._pending_rows:
            self._pending_rows.append((path, text))
            return
        try:
            self._durable_write(path, text)
        except OSError as exc:
            self._pending_rows.append((path, text))
            if not self._write_error_logged:
                self._write_error_logged = True
                self.log("WRITE ERROR: %s -- holding rows and retrying "
                         "before every write." % exc)

    def _flush_pending_rows(self):
        while self._pending_rows:
            path, text = self._pending_rows[0]
            try:
                self._durable_write(path, text)
            except OSError:
                return
            self._pending_rows.popleft()
        if self._write_error_logged:
            self._write_error_logged = False
            self.log("Write path recovered; held rows written.")

    def _process_data_queue(self):
        terminal = None
        try:
            while True:
                kind, payload = self.data_queue.get_nowait()
                if kind in ('failed', 'done'):
                    terminal = (kind, payload)
                    break
                try:
                    if kind == 'log':
                        self.log(payload)
                    elif kind == 'status':
                        self.status_var.set(payload)
                    elif kind == 'bell':
                        try:
                            self.root.bell()
                        except tk.TclError:
                            pass
                    elif kind == 'point':
                        self._record_point(payload)
                    elif kind == 'lockin_state':
                        self._update_lockin_ui(payload)
                except Exception:
                    try:
                        self.log("GUI ERROR (non-fatal): %s"
                                 % traceback.format_exc())
                    except Exception:
                        pass
        except queue.Empty:
            pass
        finally:
            try:
                if terminal is not None:
                    kind, payload = terminal
                    if kind == 'failed':
                        self.log("RUNTIME ERROR: %s" % payload)
                        self.status_var.set(
                            "OUTPUT / HEATER STATE UNKNOWN - CHECK FRONT PANEL"
                            if self._shutdown_unconfirmed()
                            else "Stopped on an error. Current is off.")
                    else:
                        message = payload or "Finished."
                        if self._shutdown_unconfirmed():
                            self.status_var.set(
                                "OUTPUT / HEATER STATE UNKNOWN - CHECK FRONT PANEL")
                            self.log("CRITICAL: %s OUTPUT / HEATER STATE "
                                     "UNKNOWN - CHECK FRONT PANEL." % message)
                        else:
                            self.status_var.set(
                                "%s The 6221 output is off." % message)
                            self.log("%s The 6221 output is off." % message)
                    self._flush_pending_rows()
                    self._finish_run()
                elif self.is_running:
                    self.root.after(200, self._process_data_queue)
            except tk.TclError:
                pass

    def _update_lockin_ui(self, state):
        """Reflect read-back auto-function values in the GUI controls."""
        if ('phase' in state and hasattr(self, 'entries')
                and 'phase' in self.entries):
            entry = self.entries['phase']
            entry.delete(0, 'end')
            entry.insert(0, "%.2f" % state['phase'])
        if ('sens' in state and hasattr(self, 'enum_widgets')
                and 'sens' in self.enum_widgets):
            sens = state['sens']
            if 0 <= sens < len(SENS_LABELS):
                self.enum_widgets['sens'].current(sens)

    def _record_point(self, point):
        self.readout_vars['resistance'].set("%.5G" % point['resistance'])
        self.readout_vars['voltage'].set("%.4E" % point['x'])
        self.readout_vars['theta'].set("%.3f" % point['theta'])
        self.readout_vars['freq'].set("%.4f" % point['locked_hz'])
        self.readout_vars['temperature'].set(
            "%.3f" % point['temperature'])

        for problem in point['problems']:
            self.log("WARNING: %s" % problem)

        flags = "; ".join(point['problems']) if point['problems'] else "ok"
        if self.data_filepath:
            fields = [
                datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                "%.3f" % point['elapsed'],
            ]
            fields.append("%.4f" % point['temperature'])
            fields.extend([
                "%.6f" % point['frequency'],
                "%.6E" % point['current_peak'],
                "%.6E" % point['current_rms'],
            ])
            fields.extend(detector_row_fields(point))
            fields.extend([
                "" if point['resistivity'] is None
                else "%.6E" % point['resistivity'],
                "" if point['sheet'] is None else "%.6E" % point['sheet'],
                flags.replace(',', ';'),
            ])
            self._flush_pending_rows()
            self._write_or_buffer(self.data_filepath, ",".join(fields) + "\n")

        self.data_storage['x'].append(point['temperature'])
        self.data_storage['y'].append(point['resistance'])
        self.data_storage['sub_x'].append(point['elapsed'])
        self.data_storage['sub_y'].append(point['temperature'])
        self.line_main.set_data(
            self.data_storage['x'], self.data_storage['y'])
        self.line_sub.set_data(
            self.data_storage['sub_x'], self.data_storage['sub_y'])
        for axis in (self.ax_main, self.ax_sub):
            axis.relim()
            axis.autoscale_view()
        self.canvas.draw_idle()

    def _finish_run(self):
        self.is_running = False
        self.stop_requested = False
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        self.disconnect_button.config(state='normal')

    # ------------------------------------------------------------------ misc
    def _browse_file_location(self):
        path = filedialog.askdirectory()
        if path:
            self.file_location_path = path
            self.save_path_var.set(path)
            self.log("Save location set to: %s" % path)

    def _on_closing(self):
        if getattr(self, '_closing', False):
            return
        worker = getattr(self, '_worker_thread', None)
        worker_alive = worker is not None and worker.is_alive()
        if self.is_running or worker_alive:
            if not messagebox.askyesno(
                    "Exit",
                    "A measurement is running. Stop it, switch the current "
                    "off and exit?"):
                return
            self._closing = True
            self.stop_run()
            self._close_deadline = time.time() + 30.0
            self.root.after(100, self._poll_close_ready)
            return
        self._finish_close()

    def _poll_close_ready(self):
        worker = getattr(self, '_worker_thread', None)
        worker_alive = worker is not None and worker.is_alive()
        if ((self.is_running or worker_alive)
                and time.time() < (self._close_deadline or 0.0)):
            try:
                self.root.after(100, self._poll_close_ready)
            except tk.TclError:
                pass
            return
        self._finish_close()

    def _finish_close(self):
        self._closing = False
        self.disconnect()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main():
    root = tk.Tk()
    ACResistanceTControlGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
