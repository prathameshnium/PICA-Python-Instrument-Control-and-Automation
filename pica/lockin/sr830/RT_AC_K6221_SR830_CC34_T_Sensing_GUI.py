"""
===============================================================================
 PROGRAM:      AC R-T (T Sensing, CC34) - Keithley 6221 + SR830 + Cryocon 34
 PURPOSE:      AC resistance against temperature, logged passively while
               something else drives the temperature. Four-probe R(T) at
               one fixed frequency and current amplitude, indexed by the
               Cryo-con 34 reading.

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
               The Cryo-con Model 34 equivalent of the Lakeshore passive
               module: same measurement, different thermometer. The Cryocon is
               treated as READ ONLY -- no *RST, no CONTROL/STOP, no setpoint.

               Three Cryocon-specific things are handled here and are worth
               knowing about. INPUT? answers in the CHANNEL'S OWN display
               units, so the channel is checked for Kelvin at connect time and
               the run refuses to start otherwise. A reply can be a status
               string ('-------' for a sensor fault, '.......' for a reading
               off the calibration curve) or carry a trailing unit character
               ('77.350K'), so replies are parsed rather than handed to
               float(). And the first '*IDN?' of a session has been seen to
               time out on hardware that was working, so it is retried.
 REFERENCES:   SR830 manual ch.5 "Remote Programming"
                 https://www.thinksrs.com/downloads/pdfs/manuals/SR830m.pdf
               Model 6220/6221 Reference Manual, Section 7 "Wave Functions"
               Cryo-con Model 34 User's Guide, "Remote Operation"
 AUTHOR:       Prathamesh Deshmukh
 VERSION:      V: 1.1
               1.1, 25 Sep 2026: hardened for unattended overnight runs, on
               the Temprature_Scan_Passive v1.3 pattern. A comm error no
               longer ends the run: it is logged, every instrument is closed,
               re-opened and set up again from the run's own parameters
               (5 -> 10 -> 30 -> 60 s between tries, for ever, Stop stays
               live), the drive goes back on, Auto Phase / Auto Gain run again
               if they were asked for, and logging resumes into the same file.
               Rows are fsync'd, and buffered in order if the disk will not
               take them. No dialog opens during or after a run -- log, status
               line and a beep. Windows is kept awake while the run lasts,
               and Cryo-con queries are held 0.08 s apart.
===============================================================================
"""

# --- Packages for Front end ---
import tkinter as tk
from tkinter import ttk, Label, filedialog, messagebox, scrolledtext, Canvas
import math
import os
import re
import time
import threading
import queue
# stdlib: Windows keep-awake (SetThreadExecutionState); a no-op elsewhere
import ctypes
# stdlib: a short traceback for every comm error in the run log
import traceback
# stdlib: rows held back, in order, while the disk will not take them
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

# --- winsound for unattended-run alerts (stdlib, Windows only; optional) ---
try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

# --- Packages for Back end ---
try:
    import pyvisa
    PYVISA_AVAILABLE = True
except ImportError:
    pyvisa = None
    PYVISA_AVAILABLE = False

import runpy
from multiprocessing import Process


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

PROGRAM_VERSION = "1.1"  # 25 Sep 2026: unattended-run hardening
MODULE_NAME = "RT_AC_K6221_SR830_CC34_T_Sensing_GUI.py"
PROGRAM_TITLE = "AC R-T (T Sensing, CC34) - Keithley 6221 + SR830 + Cryocon 34"
FILE_SUFFIX = "AC_RT_Sensing_CC34"

# One line for the file header, saying what the run actually was.
MEASUREMENT_DESCRIPTION = (
    "AC R(T), passive: the temperature is driven elsewhere")

# The hint above the drive boxes, and the axis labels the detector
# decides.
DRIVE_HINT = (
    "One frequency and one current amplitude, held for the whole run. "
    "Pick them with the AC I-V and frequency scan modules first.")
VOLTAGE_AXIS_LABEL = "X, in phase"
SUB_AXIS_KEY = "theta"
SUB_AXIS_LABEL = "Theta (deg)"

INFO_TEXT = (
    "Program: AC R-T, passive temperature logging\n"
    "Instruments: Keithley 6221 (AC current), SRS SR830\n"
    "  (voltage), Cryo-con 34 (read only)\n"
    "R = X / I_rms, with I_rms = I_peak / sqrt(2)\n"
    "\n"
    "WIRING\n"
    "  6221 OUTPUT  -> sample current leads (I+, I-)\n"
    "  Voltage probes -> SR830 A and B (differential, A-B)\n"
    "  6221 TRIGGER LINK line 3 -> SR830 REF IN (TTL)\n"
    "The reference cable is not optional: without it the lock-in\n"
    "has nothing to lock to and every reading is meaningless.\n"
    "\n"
    "The Cryocon channel must be displaying Kelvin: this module\n"
    "checks it at connect time and never changes it.")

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
        return parts[0], parts[1], parts[2], parts[3]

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

# =============================================================================
# CRYOCON LINK HARDENING  (read-only; inlined so each module stays standalone)
# =============================================================================
#
# Three failures seen on a Cryo-con Model 34 Rev 3.03A, 28 Aug 2026:
#
#   1. The bus scan identified the instrument, and the very next session's
#      '*IDN?' died inside viWrite with VI_ERROR_TMO. Pressing Start again
#      connected normally. A timeout on the WRITE means the instrument stopped
#      accepting bytes for a moment, not that it is absent or at another
#      address, so the cure is to wait and ask again instead of giving up.
#      Handled by CRYOCON_OPEN_SETTLE_S plus the retry loop in
#      open_cryocon_session().
#
#   2. A reading query answered with a Cryo-con status string instead of a
#      number and float() raised, which killed the worker thread. The front
#      panel shows dashes for a sensor fault and dots for a reading that is
#      inside the instrument's range but off the sensor's calibration curve;
#      over the bus those arrive as the literal strings below. A reply can
#      also carry a trailing unit character, as in '77.350K', which float()
#      rejects outright. Handled by parse_cryocon_number(), which names the
#      condition instead of raising a bare ValueError.
#
#   3. The Cryocon was picked by address alone. It is at GPIB0::12 as of
#      29 Aug 2026, and the Lakeshore 350 now sits on GPIB1::12 -- the
#      Cryo-con's own factory address. Selection is by '*IDN?' content, so a
#      re-addressed Cryocon is still found and a stranger on the factory
#      address is not mistaken for one.
#
# Nothing in this block writes to the instrument.

# Lab address hint (not the factory 12), used only as a last-resort hint
# when nothing answers.
# The lab's Cryocon 34 was moved to IEEE address 23 on 3 Sep 2026: 12 is the
# shared factory default of the Cryocon, the Lakeshore 340/350 and the 6221.
# Board-independent hint ("::23::INSTR" matches GPIB0 or GPIB1); *IDN? decides.
CRYOCON_ADDRESS_HINT = "::23::INSTR"
CRYOCON_IDN_MARKERS = ("CRYOCON", "CRYO-CON", "CRYO CON")

CRYOCON_TIMEOUT_MS = 10000          # per-operation VISA timeout
CRYOCON_MIN_GAP_S = 0.08            # minimum gap between consecutive operations
CRYOCON_OPEN_SETTLE_S = 0.30        # pause after open, before the first command
CRYOCON_CONNECT_ATTEMPTS = 3        # tries for the first '*IDN?'
CRYOCON_RETRY_WAIT_S = 1.5          # pause between those tries

CRYOCON_INPUT_CHANNELS = ["A", "B", "C", "D"]

# Literal replies that are status, not data.
CRYOCON_STATUS_STRINGS = {
    '-------': "sensor fault: the sensor is open, disconnected or shorted",
    '.......': ("the reading is within the instrument's range but outside "
                "the sensor's calibration curve"),
    'N/A': "the channel is disabled, or the value does not apply",
    'NACK': "the instrument did not acknowledge the command",
}

# Leading signed decimal, with or without an exponent. Used to peel a trailing
# unit character off replies such as '77.350K'.
_CRYOCON_NUMBER_RE = re.compile(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')

# The dash and dot runs are as long as the display resolution setting makes
# them, so they are matched by shape rather than by a fixed seven characters.
_CRYOCON_FAULT_RE = re.compile(r'^-{2,}$')
_CRYOCON_RANGE_RE = re.compile(r'^\.{2,}$')


# A sensor-status reply ('-------' / '.......') is an INVALID READING, not a
# communication error: the instrument answered, the sensor did not, so no
# amount of reconnecting cures it and the comm-retry path must never be
# entered on one. Almost every one of them is transient -- the Model 34 shows
# dashes for a moment while an input range switches -- so the reading is
# retried in place first. Past that the point's temperature becomes NaN: the
# electrical measurement at that point is still good and is still written,
# only the thermometry column is missing, and the run carries on so that a
# sensor which recovers at 3 a.m. resumes logging on its own.
CRYOCON_READ_RETRIES = 3            # extra tries before a point becomes NaN
CRYOCON_READ_RETRY_S = 0.3          # pause between those tries


class CryoconStatusError(ValueError):
    """A query returned a Cryo-con status string where a number was expected."""


def parse_cryocon_number(raw, what, channel=None):
    """Turn a Cryo-con reply into a float, or say precisely why it is not one.

    Handles three things a plain float() call did not: status strings, a
    trailing unit character, and multi-channel replies, which come back as
    fields separated by semicolons.
    """
    text = str(raw).strip()
    where = " on channel %s" % channel if channel else ""
    if ';' in text:
        text = text.split(';')[0].strip()
    if text in CRYOCON_STATUS_STRINGS:
        raise CryoconStatusError(
            "Cryocon %s%s returned '%s': %s."
            % (what, where, text, CRYOCON_STATUS_STRINGS[text]))
    if _CRYOCON_FAULT_RE.match(text):
        raise CryoconStatusError(
            "Cryocon %s%s returned '%s': %s."
            % (what, where, text, CRYOCON_STATUS_STRINGS['-------']))
    if _CRYOCON_RANGE_RE.match(text):
        raise CryoconStatusError(
            "Cryocon %s%s returned '%s': sensor fault, no sensor, or %s."
            % (what, where, text, CRYOCON_STATUS_STRINGS['.......']))
    if not text:
        raise CryoconStatusError(
            "Cryocon %s%s returned an empty reply." % (what, where))
    try:
        return float(text)
    except ValueError:
        pass
    match = _CRYOCON_NUMBER_RE.match(text)
    if match:
        return float(match.group(0))
    raise CryoconStatusError(
        "Cryocon %s%s returned '%s' (sensor fault, no sensor, or reading out "
        "of range)." % (what, where, text))


def is_cryocon_idn(idn):
    """True if a '*IDN?' reply came from a Cryo-con temperature instrument."""
    return any(marker in str(idn).upper() for marker in CRYOCON_IDN_MARKERS)


class _PacedCryoconSession:
    """Holds consecutive Cryo-con queries CRYOCON_MIN_GAP_S apart.

    Rev 3.03A firmware is slow, and back-to-back traffic is what provoked the
    viWrite timeout of 28 Aug 2026. Everything but query() -- timeout,
    close() -- is handed straight to the VISA session underneath. There is
    deliberately no write() here: this module never writes to the Cryo-con.
    """

    def __init__(self, session):
        # Through __dict__, so that __setattr__ below is not triggered.
        self.__dict__['_session'] = session
        self.__dict__['_last_io'] = 0.0

    def query(self, command):
        # CRYOCON_MIN_GAP_S is read here, at call time, not captured.
        gap = CRYOCON_MIN_GAP_S - (time.time() - self._last_io)
        if gap > 0:
            time.sleep(gap)
        try:
            return self._session.query(command)
        finally:
            self.__dict__['_last_io'] = time.time()

    def __getattr__(self, name):
        try:
            session = self.__dict__['_session']
        except KeyError:
            raise AttributeError(name)
        return getattr(session, name)

    def __setattr__(self, name, value):
        setattr(self.__dict__['_session'], name, value)


def open_cryocon_session(visa_address, log=None):
    """Open a Cryo-con session, retrying the first '*IDN?'.

    Returns (instrument, idn), the instrument wrapped so that its queries are
    paced (_PacedCryoconSession). Raises ConnectionError if nothing answers,
    or if what answers is not a Cryo-con.
    """
    if pyvisa is None:
        raise ConnectionError(
            "PyVISA is not available. Install pyvisa and a VISA backend "
            "(NI-VISA or pyvisa-py).")
    say = log if callable(log) else (lambda msg: print(msg))
    rm = pyvisa.ResourceManager()
    last_error = None
    for attempt in range(1, CRYOCON_CONNECT_ATTEMPTS + 1):
        inst = None
        try:
            inst = _PacedCryoconSession(rm.open_resource(visa_address))
            inst.timeout = CRYOCON_TIMEOUT_MS
            # The Cryocon GPIB port frames lines with EOI and no EOS
            # character, so the PyVISA termination defaults are left alone.
            time.sleep(CRYOCON_OPEN_SETTLE_S)
            idn = inst.query('*IDN?').strip()
            if not idn:
                raise ConnectionError(
                    "%s accepted the command but sent no identification."
                    % visa_address)
            if not is_cryocon_idn(idn):
                inst.close()
                raise ConnectionError(
                    "%s is not a Cryo-con: it identifies itself as '%s'. Scan "
                    "the bus and pick the Cryocon's actual address (it does "
                    "not have to be %s)."
                    % (visa_address, idn, CRYOCON_ADDRESS_HINT))
            if attempt > 1:
                say("  Cryocon answered on attempt %d." % attempt)
            return inst, idn
        except ConnectionError:
            # Wrong instrument, or a silent one. Retrying will not change the
            # answer, so let it out immediately.
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
            raise
        except Exception as exc:
            last_error = exc
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
            if attempt < CRYOCON_CONNECT_ATTEMPTS:
                say("  Cryocon did not answer at %s (attempt %d of %d): %s. "
                    "Retrying in %.1f s."
                    % (visa_address, attempt, CRYOCON_CONNECT_ATTEMPTS,
                       type(exc).__name__, CRYOCON_RETRY_WAIT_S))
                time.sleep(CRYOCON_RETRY_WAIT_S)
    raise ConnectionError(
        "No reply from a Cryo-con at %s after %d attempts. Last error: %s. "
        "Check that the instrument is powered, that its SYS menu has RIO-Port "
        "set to GPIB rather than RS-232, and that RIO-Address matches this "
        "VISA address."
        % (visa_address, CRYOCON_CONNECT_ATTEMPTS, last_error))


class Cryocon34Monitor:
    """Read-only thermometry from a Cryo-con Model 34.

    Nothing in this class writes to the instrument: no *RST, no CONTROL/STOP,
    no setpoint. Whatever is driving the temperature keeps driving it.
    """

    def __init__(self, visa_address, channel="A", log=None):
        if channel not in CRYOCON_INPUT_CHANNELS:
            raise ValueError("Unknown Cryocon input channel %r." % (channel,))
        self.address = visa_address
        self.channel = channel
        self.instrument, self.idn = open_cryocon_session(visa_address, log)
        self.verify_units()

    def verify_units(self):
        """Confirm the channel reports Kelvin.

        INPUT? returns the reading in the channel's own display units, so a
        channel left in C or F would silently log wrong numbers. This is a
        query only -- the units are never changed from here.
        """
        units = self.instrument.query(
            'INPUT %s:UNITS?' % self.channel).strip().upper()
        if not units.startswith('K'):
            raise ValueError(
                "Cryocon channel %s is reporting in '%s', not Kelvin. Set "
                "that channel to K on the Cryocon front panel (this program "
                "never writes to it)." % (self.channel, units))
        return units

    def read_temperature(self):
        """INPUT? <channel> -> Kelvin, or NaN on a sensor fault.

        A status reply ('-------' or '.......') is retried in place, because
        dashes during an input range switch clear within a second and must
        not cost a data point. If it still will not read, NaN comes back
        rather than an exception: the resistance measurement at that point
        is still good, the stop-window comparisons are false for NaN so the
        run is never ended by a fault, and logging resumes on its own when
        the sensor does. A genuine comm failure still raises.
        """
        for attempt in range(CRYOCON_READ_RETRIES + 1):
            raw = self.instrument.query('INPUT? %s' % self.channel).strip()
            try:
                return parse_cryocon_number(raw, "temperature", self.channel)
            except CryoconStatusError as exc:
                if attempt < CRYOCON_READ_RETRIES:
                    time.sleep(CRYOCON_READ_RETRY_S)
                    continue
                self._sensor_faults = getattr(self, '_sensor_faults', 0) + 1
                if (self._sensor_faults <= 5
                        or self._sensor_faults % 25 == 0):
                    print("  Sensor fault #%d: temperature logged as NaN, "
                          "run continues. %s" % (self._sensor_faults, exc))
                return float('nan')

    def shutdown(self):
        """Nothing to undo: this module never wrote to the instrument."""

    def close(self):
        if self.instrument is not None:
            try:
                self.instrument.close()
            except Exception as exc:
                print("Warning: issue while closing the Cryocon: %s" % exc)
            finally:
                self.instrument = None


def thermometer_header_lines(thermometer, params):
    return [
        "# Thermometer: %s" % thermometer.idn,
        "# Thermometer VISA address: %s" % thermometer.address,
        "# Cryocon input channel: %s (INPUT?, display units verified as K)"
        % thermometer.channel,
        "# Temperature control: NONE from this module. It only reads.",
        "# Logging interval (s): %.2f" % params['interval'],
        "# Stop window (K): %.3f to %.3f"
        % (params['stop_low'], params['stop_high']),
    ]

THERMOMETER_NAME = "Cryocon 34"
THERMOMETER_CHANNELS = CRYOCON_INPUT_CHANNELS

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

class ACResistanceCC34SensingGUI:
    PROGRAM_VERSION = PROGRAM_VERSION
    MODULE_NAME = MODULE_NAME
    DEFAULT_SOURCE_ADDRESS = "GPIB1::13::INSTR"
    DEFAULT_DETECTOR_ADDRESS = "GPIB1::8::INSTR"
    DEFAULT_THERMOMETER_ADDRESS = "GPIB1::23::INSTR"  # Cryocon, re-addressed 3 Sep 2026
    LOGO_SIZE = 110
    LEFT_PANEL_WIDTH = 560

    # SetThreadExecutionState flags (Windows keep-awake during a run)
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    # Waits before each reconnect attempt after a comm error, escalating and
    # then holding at the last one for as long as the instruments stay away.
    RECONNECT_BACKOFF_S = (5, 10, 30, 60)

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
        self.start_time = None
        self.data_storage = {'x': [], 'y': [], 'sub_x': [], 'sub_y': []}
        self.file_location_path = ""
        self.data_filepath = None
        self.logo_image = None
        self.enum_widgets = {}
        self.entries = {}
        self.params = None

        # Rows that failed to reach disk (network share / disk hiccup);
        # retried before every later write so a point is never dropped.
        self._pending_rows = deque(maxlen=20000)
        self._write_error_logged = False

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
            command=lambda: launch_visa_scanner(needed=('Keithley 6221', 'SR830 Lock-in', 'Cryocon 34'), measurement_active=_is_visa_measurement_active(self)), width=3)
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
        ttk.Label(frame, text="Cryocon 34:").grid(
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
        frame = ttk.LabelFrame(parent, text='Temperature (read only)')
        frame.pack(pady=5, padx=10, fill='x')
        frame.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(
            frame,
            text=("This module never writes to the %s. Drive the temperature "
                  "from the instrument's own front panel, from a PICA "
                  "temperature control module, or from the cryostat, and this "
                  "run simply records what the thermometer says."
                  % THERMOMETER_NAME),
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

        row = self._add_entry(frame, row, 'interval',
                              "Logging interval (s)", "10.0",
                              "measured from the end of a point")
        row = self._add_entry(frame, row, 'stop_low', "Stop below (K)", "1.0")
        row = self._add_entry(frame, row, 'stop_high', "Stop above (K)",
                              "400.0", "the run ends outside this window")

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

    def _set_keep_awake(self, enable):
        """Stop Windows from sleeping mid-run (the display may still sleep).
        Best-effort no-op on other platforms.

        The execution state belongs to the calling thread, so the worker
        sets it as a run starts and clears it in its own finally.
        """
        try:
            flags = self.ES_CONTINUOUS | (
                self.ES_SYSTEM_REQUIRED if enable else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    def _beep(self, times=1):
        """Audible alert, Tk thread only, in place of a dialog.

        A run ends overnight with nobody at the PC, and a messagebox nobody
        is there to click must never sit over it. Beeps in a daemon thread
        so the GUI never blocks; falls back to the Tk bell. winsound only
        imports on Windows, so HAS_WINSOUND is the platform check too.
        """
        if HAS_WINSOUND:
            def _do_beep():
                try:
                    for _ in range(max(1, times)):
                        winsound.Beep(1000, 500)
                        time.sleep(0.2)
                except Exception:
                    pass
            threading.Thread(target=_do_beep, daemon=True).start()
        else:
            try:
                self.root.bell()
            except Exception:
                pass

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
                thermometer = Cryocon34Monitor(
                    addresses[2], channel)
            opened.append(thermometer)
        except Exception as exc:
            fail("Cryocon 34", addresses[2], exc)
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
        self.log("Cryocon 34 connected. -> %s"
                 % self.thermometer.idn)
        summary.append("%s  @  %s  (channel %s)"
                       % (self.thermometer.idn, self.thermometer.address,
                          self.thermometer.channel))
        self.idn_var.set("\n".join(summary))
        self._set_controls_enabled(True)

    def disconnect(self):
        if self.is_running:
            self.stop_run()
        unconfirmed = False
        for name in ('source', 'detector', 'thermometer'):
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

        interval = number('interval', "Logging interval")
        if interval < 0:
            raise ValueError("The logging interval cannot be negative.")
        stop_low = number('stop_low', "Stop below")
        stop_high = number('stop_high', "Stop above")
        if stop_low <= 0 or stop_high <= 0:
            raise ValueError(
                "Stop window temperatures must be greater than 0 K.")
        if stop_low >= stop_high:
            raise ValueError(
                "The stop window is empty: 'stop below' must be less than "
                "'stop above'.")
        temperature_params = {
            'channel': self.channel_cb.get(),
            'interval': interval,
            'stop_low': stop_low,
            'stop_high': stop_high,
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

        self.params = params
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

    def _keep_auto_phase(self):
        """Adopt the phase Auto Phase found as the run's phase, once.

        A reconnect restores the lock-in from the run's stored parameters.
        Without this it would put back the phase typed in the GUI, and Auto
        Phase would then re-zero at whatever the temperature is by then: X
        and Y would step at every recovery although nothing about the
        sample changed. Reading the phase back once, after the Start-time
        Auto Phase has settled, keeps a recovery invisible in the data.
        Auto Gain still reruns after a reconnect; it changes the range,
        not the value.
        """
        detector = self.params['detector']
        if not detector['auto_phase']:
            return
        with self.io_lock:
            phase = self.detector.read_phase()
        detector['phase'] = phase
        detector['auto_phase'] = False
        self.data_queue.put((
            'log', "Auto Phase settled at %.2f deg. A reconnect restores "
                   "this phase rather than zeroing it again." % phase))

    def _configure_instruments(self):
        """Put the SR830 and the 6221 into the run's state.

        The caller holds io_lock. Used at Start and again after every
        reconnect, from the run's stored parameters, so a power-cycled
        instrument comes back set up exactly as it was. Returns the lock-in
        settings the file header records.
        """
        params = self.params
        codes = params['detector']['codes']
        self.detector.configure_for_external_reference(
            params['detector']['harmonic'], params['detector']['phase'],
            codes['isrc'], codes['icpl'], codes['ignd'], codes['ilin'],
            codes['sync'], codes['sens'], codes['oflt'], codes['ofsl'],
            codes['rmod'])
        self.source.prepare(
            params['compliance'], USE_PHASE_MARKER,
            params['pmark_line'], params['pmark_phase'])
        code, text = self.source.read_error()
        settings = self._detector_settings()
        if code:
            self.data_queue.put(
                ('log', "6221 reported error %d: %s" % (code, text)))
        return settings

    def _prepare_instruments(self):
        """Configure everything, open the file, and return its name."""
        with self.io_lock:
            settings = self._configure_instruments()
        return self._open_log_file(settings)

    def _reconnect_instruments(self):
        """Close and re-open all three instruments, and set them up again.

        Worker thread only. A power-cycled 6221 or SR830 has lost its state,
        so each one is opened fresh -- *IDN? checked again, OUTX 1 sent
        again, the Cryocon's channel re-checked for Kelvin -- and configured
        from the run's stored parameters exactly as at Start. No new file is
        opened: the run keeps appending to the one it has. The drive is not
        switched on here; the worker puts it back through _apply_drive with
        the run's frequency and current, settles, and runs the auto
        functions again if they were asked for, exactly as at Start.
        """
        source_address = self.source.address
        detector_address = self.detector.address
        thermometer_address = self.thermometer.address
        channel = self.thermometer.channel
        with self.io_lock:
            for instrument in (self.source, self.detector, self.thermometer):
                try:
                    instrument.close()   # the 6221 drops its output first
                except Exception:
                    pass
            self.source = K6221WaveSource(source_address)
            self.detector = SR830Lockin(detector_address)
            self.thermometer = Cryocon34Monitor(thermometer_address, channel)
            self._configure_instruments()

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

    def _run_worker(self):
        """Hold one drive setpoint and log R against whatever T is doing.

        A comm error never ends the run: it is logged, the instruments are
        re-opened and set up again (_reconnect_with_backoff, which waits for
        ever), the drive goes back on, and logging resumes into the same
        file on the same elapsed-time axis. Only the stop window, Stop, or
        a genuine bug ends it.
        """
        params = self.params
        temperature_params = params['temperature']
        frequency = params['frequency']
        current_peak = params['current_peak']
        current_rms = rms_from_peak(current_peak)
        settling = ("Drive on at %.4f Hz, %.4E A rms. Settling %.2f s."
                    % (frequency, current_rms, params['settle']))
        reason = "Stopped."
        self._set_keep_awake(True)
        try:
            # A failure here ends the attempt: the operator has just pressed
            # Start and is there to read it, and no file exists yet to keep
            # writing to.
            self.data_queue.put(
                ('log', "Output file: %s" % self._prepare_instruments()))

            drive_on = False
            comm_failures = 0
            while not self.stop_requested:
                try:
                    if not drive_on:
                        # At Start, and again after every reconnect, which
                        # leaves each instrument freshly set up and the 6221
                        # off: drive on, settle, auto functions, settle. The
                        # re-initialisation put the lock-in back on the run's
                        # phase and the entered sensitivity, so Auto Gain
                        # runs again if it was asked for. Auto Phase runs
                        # once only: _keep_auto_phase() makes the phase it
                        # found the one every reconnect restores.
                        self._apply_drive(frequency, current_peak)
                        drive_on = True
                        self.data_queue.put(('status', settling))
                        if not self._sleep_interruptibly(params['settle']):
                            break
                        if self._auto_functions(True):
                            if not self._sleep_interruptibly(
                                    params['settle']):
                                break
                            self._keep_auto_phase()
                        if self.stop_requested:
                            break
                    with self.io_lock:
                        temperature = self.thermometer.read_temperature()
                    point = self._measure_point(frequency, current_rms)
                except Exception:
                    # Comm glitch (GPIB/VISA/instrument power blip): never
                    # give up -- log, back off, reconnect, resume. A sensor
                    # fault is not one of these: it arrives as a NaN reading.
                    comm_failures += 1
                    self.data_queue.put((
                        'log', "COMM ERROR (failure #%d): %s"
                        % (comm_failures, traceback.format_exc(limit=3))))
                    self.data_queue.put((
                        'status',
                        "Communication error (failure #%d). Reconnecting to "
                        "the instruments; the run continues. Stop stays "
                        "live." % comm_failures))
                    if not self._reconnect_with_backoff(comm_failures):
                        break           # Stop was pressed during the wait
                    drive_on = False
                    continue
                comm_failures = 0
                self._emit_point(point, frequency, current_peak, current_rms,
                                 temperature)
                self.data_queue.put((
                    'status',
                    "Logging: T = %.3f K, R = %.5G Ohm. Next point in %.1f s."
                    % (temperature, point['resistance'],
                       temperature_params['interval'])))

                # The stop window is the only thing that ends a passive run by
                # itself: this module is not driving the temperature, so there
                # is no end setpoint to arrive at.
                if temperature <= temperature_params['stop_low']:
                    reason = ("Temperature fell to %.3f K, below the %.3f K "
                              "stop." % (temperature,
                                         temperature_params['stop_low']))
                    break
                if temperature >= temperature_params['stop_high']:
                    reason = ("Temperature rose to %.3f K, above the %.3f K "
                              "stop." % (temperature,
                                         temperature_params['stop_high']))
                    break
                if not self._sleep_interruptibly(
                        temperature_params['interval']):
                    break

            # Queued after the shutdown below, which decides what the
            # last line may say about the output.
            end_event = ('done', reason)
        except Exception as exc:
            # Last-resort net for a genuine (non-comm) bug. The traceback is
            # formatted HERE, in the thread where the exception is live.
            self.data_queue.put(
                ('log', "WORKER TRACEBACK:\n%s" % traceback.format_exc()))
            end_event = ('failed', exc)
        finally:
            self._safe_shutdown()
            self.data_queue.put(end_event)
            self._set_keep_awake(False)

    def _reconnect_with_backoff(self, attempt):
        """Worker thread: wait, then close and re-open every instrument,
        escalating the wait between tries (5 -> 10 -> 30 -> 60 s, then 60 s
        for ever). Stop is checked every 0.1 s throughout the wait. Loops
        until reconnected; returns False only if Stop was requested."""
        backoffs = self.RECONNECT_BACKOFF_S
        while not self.stop_requested:
            delay_s = backoffs[min(attempt - 1, len(backoffs) - 1)]
            self.data_queue.put(
                ('log', "Reconnect attempt in %d s (Stop stays live)..."
                 % delay_s))
            if not self._sleep_interruptibly(delay_s):
                return False
            try:
                self._reconnect_instruments()
            except Exception as exc:
                attempt += 1
                self.data_queue.put(('log', "Reconnect failed: %s" % exc))
                continue
            self.data_queue.put(
                ('log', "Reconnected. Drive going back on; logging resumes "
                 "into the same file."))
            return True
        return False

    def _safe_shutdown(self):
        """The current comes off here, in the thread that put it on.

        Every exit path from the worker arrives here: finished, stopped, or
        thrown. The Cryocon is NOT touched here: this module never writes
        to it, so its heater and loops keep whatever state they had.
        """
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
        try:
            with self.io_lock:
                if self.thermometer is not None:
                    self.thermometer.shutdown()
        except Exception as exc:
            self.data_queue.put(
                ('log', "Warning during thermometry shutdown: %s" % exc))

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

    def _process_data_queue(self):
        """Drain the worker's queue on the Tk thread.

        One bad item must never stop the pump: a GUI-side failure is logged
        and the next item is still processed, and the re-scheduling lives in
        a finally. A frozen-looking but live window silently dropping points
        is the worst thing an overnight run can do.
        """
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
                    self._end_of_run(*terminal)
                elif self.is_running:
                    self.root.after(200, self._process_data_queue)
            except tk.TclError:
                pass   # the window is already gone

    def _end_of_run(self, kind, payload):
        """The run is over. Log line, status line and a beep -- never a
        dialog: the run may well have ended at 3 a.m. with nobody there."""
        try:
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
                    self.log("CRITICAL: %s OUTPUT / HEATER STATE UNKNOWN - "
                             "CHECK FRONT PANEL." % message)
                else:
                    self.status_var.set("%s The 6221 output is off." % message)
                    self.log("%s The 6221 output is off." % message)
            # One last try for rows the disk refused during the run.
            self._flush_pending_rows()
            if self._pending_rows:
                self.log("WARNING: %d row(s) still could not be written. "
                         "They are held and retried on the next write."
                         % len(self._pending_rows))
        finally:
            self._finish_run()
            self._beep(times=3 if kind == 'failed' else 1)

    # Safe per-row file writing: open / append / close, plus fsync, so a
    # power cut cannot lose a row the OS was still holding.
    def _durable_write(self, path, text):
        """Append text and force it to the physical disk immediately.

        No encoding is named: the header is written with the platform
        default, and every row goes the same way, byte for byte as before.
        """
        with open(path, 'a') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

    def _write_or_buffer(self, path, text):
        """Write a row durably; on a disk or share hiccup, hold it for the
        next write so a measured point is never silently dropped. While
        rows are pending, new rows join the queue behind them, so the file
        keeps its order."""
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
        """Retry the held rows, oldest first. Stops at the first failure."""
        while self._pending_rows:
            path, text = self._pending_rows[0]
            try:
                self._durable_write(path, text)
            except OSError:
                return   # still failing; keep them, retry next time
            self._pending_rows.popleft()
        if self._write_error_logged:
            self._write_error_logged = False
            self.log("Write path recovered; held rows written.")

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
        # The row goes to disk before anything is drawn, so a GUI-side
        # failure can never cost a data point.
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

        self.readout_vars['resistance'].set("%.5G" % point['resistance'])
        self.readout_vars['voltage'].set("%.4E" % point['x'])
        self.readout_vars['theta'].set("%.3f" % point['theta'])
        self.readout_vars['freq'].set("%.4f" % point['locked_hz'])
        self.readout_vars['temperature'].set(
            "%.3f" % point['temperature'])

        for problem in point['problems']:
            self.log("WARNING: %s" % problem)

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
    ACResistanceCC34SensingGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
