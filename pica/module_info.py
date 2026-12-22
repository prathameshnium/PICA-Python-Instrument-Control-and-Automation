'''
===============================================================================
 MODULE:       pica/module_info.py

 PURPOSE:      What every launchable PICA program does, in three short lines,
               and a fuzzy search over all of it.

               MODULE_INFO is read by the launcher v2 for two things:

                 * the hover card in Advanced Options -- rest the pointer on
                   a module row and a box says what the program measures,
                   which instruments it talks to and which fields it will ask
                   for, so a newcomer can tell the protocols apart before
                   launching one;
                 * the Ctrl+F search panel, which matches a query
                   against the module names, the catalogue descriptions, the
                   instrument names and these three lines.

               Nothing in here touches Tk or an instrument, so the whole file
               is testable with plain Python.

 WRITING AN ENTRY:
               Keyed by the SCRIPT_PATHS key in pica/main.py. Three lines,
               each a sentence or a short list, each kept short -- the card
               must fit beside the pointer, not replace the manual:
                 'what'        the measurement and the protocol (what moves,
                               what is read, who drives the temperature);
                 'instruments' every instrument the script opens, written out
                               in full ("Keithley 2400", not "K2400") because
                               the card is for someone who has not learned
                               the shorthand yet;
                 'inputs'      the fields the program asks for, in the order
                               its form shows them.
               An optional 'note' carries the one warning worth reading
               before launch (experimental, writes no file, needs a cable).

 AUTHOR:       Prathamesh Deshmukh
 GUIDED BY:    Dr. Sudip Mukherjee
 INSTITUTE:    UGC-DAE Consortium for Scientific Research, Mumbai Centre
===============================================================================
'''
import bisect
import functools
import re

# -----------------------------------------------------------------------------
#  Shared phrases
# -----------------------------------------------------------------------------
# Most measurement modules come in three thermometer editions (Lakeshore 350,
# Lakeshore 340, Cryo-con 34) and two temperature roles (T Control: the module
# drives the controller; T Sensing: it only reads it). The sentences below are
# the pieces those editions share, so the entries say the same thing the same
# way and a correction lands in one place.
_L350 = "Lakeshore 350"
_L340 = "Lakeshore 340"
_CC34 = "Cryo-con 34"

_T_CONTROL = ("The module drives the {t} itself: it ramps from the start to "
              "the end temperature at the rate you set and reads the sample "
              "along the way. The heater is switched off when it finishes "
              "or is stopped.")
_T_SENSING = ("The {t} is only read, never commanded: the PPMS, a dewar "
              "warm-up or any other system drives the temperature and every "
              "point is stamped with the temperature it was taken at.")

_RAMP_INPUTS = ("start and end temperature (K); ramp rate (K/min); safety "
                "cutoff (K)")
_VISA = "VISA addresses (picked from a scan)"


def _t_control(t):
    return _T_CONTROL.format(t=t)


def _t_sensing(t):
    return _T_SENSING.format(t=t)


def _entry(what, instruments, inputs, note=None):
    info = {'what': what, 'instruments': instruments, 'inputs': inputs}
    if note:
        info['note'] = note
    return info


# -----------------------------------------------------------------------------
#  The entries
# -----------------------------------------------------------------------------
MODULE_INFO = {}

# Old SCRIPT_PATHS keys of renamed modules -> their current key. A saved
# recent-modules list, a hover look-up or a launch call that still carries
# the old name resolves through canonical_key(), so a rename never strands
# an entry. The old keys are NOT in SCRIPT_PATHS, so nothing is listed twice.
LEGACY_KEYS = {
    # Dec 2026 (issue #53): a K6221 DC current sweep, not a Delta-mode sweep.
    "Delta Mode I-V Sweep": "K6221 + 2182A DC Sweep I-V",
}


def canonical_key(key):
    """The current SCRIPT_PATHS key for `key` (old names map to new ones)."""
    return LEGACY_KEYS.get(key, key)


def _add(keys, what, instruments, inputs, note=None):
    """Register one entry under one or several SCRIPT_PATHS keys."""
    if isinstance(keys, str):
        keys = [keys]
    for key in keys:
        MODULE_INFO[key] = _entry(what, instruments, inputs, note)


# ---- Delta mode: Keithley 6221 + 2182 --------------------------------------
_DELTA = ("Keithley 6221 (current source), Keithley 2182 (nanovoltmeter, "
          "on the 6221's RS-232 link)")
_DELTA_WHAT = ("Delta mode: the current is reversed at every point and the "
               "two voltage readings are averaged, which cancels thermal "
               "EMFs in the leads and contacts. ")

_add("Delta Mode vs Time",
     "Delta-mode resistance against elapsed time at a fixed current, with an "
     "on-screen running average over a set number of points (display only; "
     "the data file holds the raw readings). Runs until Stop or an optional "
     "duration limit. No temperature control; an optional Lakeshore 350 "
     "temperature column is read only. " + _DELTA_WHAT,
     _DELTA + "; optional Lakeshore 350 (read only)",
     "sample name; apply current (A); compliance (V); read delay (s); "
     "averaging points; duration limit; 6221 GPIB address",
     "Experimental: not yet run on the hardware.")

_add("K6221 + 2182A DC Sweep I-V",
     "I-V sweep at a fixed temperature: the 6221 steps a DC current and the "
     "2182A reads the voltage at each point (single polarity, not Delta "
     "mode; formerly listed as Delta Mode I-V Sweep). "
     "Run it first to check that the contacts are ohmic.",
     _DELTA,
     "sample name; 6221 GPIB address; sweep type (linear, log or custom "
     "list); start and stop current (µA) and number of points, or the list; "
     "step delay and initial settle delay (s); compliance (V)")

for _key, _t in (("Delta Mode R-T", _L350), ("Delta Mode R-T (L340)", _L340)):
    _add(_key,
         "Resistance against temperature. " + _DELTA_WHAT + _t_control(_t),
         _DELTA + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; applied current (A); "
         "compliance (V); " + _VISA +
         ("; Lakeshore input channel" if _t == _L340 else ""))

for _key, _t in (("Delta Mode R-T (T_Sensing)", _L350),
                 ("Delta Mode R-T (T_Sensing, L340)", _L340),
                 ("Delta Mode R-T (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "Resistance against temperature. " + _DELTA_WHAT + _t_sensing(_t),
         _DELTA + ", " + _t,
         "sample name; applied current (A); compliance (V); " + _VISA +
         ("; sensor input channel" if _t != _L350 else ""))

_add("K6221 Compliance Diagnostics",
     "Safe SCPI bench diagnostic for the Keithley 6221 (and linked 2182 / "
     "2182A): tests SOUR:DELT:PROT vs. SOUR:CURR:COMP compliance commands, "
     "2182 analog/digital filter passthrough, and 6221 averaging filter, "
     "restoring baseline settings afterwards. Output is never turned ON.",
     _DELTA,
     "6221 VISA address; test compliance voltage (V); command delay (s); "
     "front-panel error observations; optional JSON report export",
     "Writes allowlisted compliance and filter commands (never OUTP ON) and "
     "restores baseline; do not run beside an active 6221 experiment.")

# ---- Non-Delta (separate GPIB): Keithley 6221 + 2182 -----------------------
_K6221_2182 = ("Keithley 6221 (current source, GPIB), Keithley 2182 "
               "(nanovoltmeter, GPIB)")
_K6221_2182_WHAT = ("Separate-GPIB DC mode (not Delta mode): the 6221 sources "
                    "DC current and the 2182 reads voltage directly over "
                    "GPIB using polled readings. ")

_add("K6221_2182 I-V",
     "I-V sweep at a fixed temperature: " + _K6221_2182_WHAT +
     "Supports -Max to Max, linear, 0 to Max, loop and custom current lists.",
     _K6221_2182,
     "sample name; sweep type; current range or list; compliance (V); "
     "step delay (s); 6221 and 2182 VISA addresses")

_add("K6221_2182 R vs Time",
     "Resistance against elapsed time at a fixed DC current with an "
     "on-screen running average (display only; raw values saved to CSV). "
     "No temperature control; optional read-only Lakeshore 350 temperature "
     "column. " + _K6221_2182_WHAT,
     _K6221_2182 + "; optional Lakeshore 350 (read only)",
     "sample name; apply current (A); compliance (V); read delay (s); "
     "averaging points; duration limit; 6221 and 2182 VISA addresses")

for _key, _t in (("K6221_2182 R-T", _L350),
                 ("K6221_2182 R-T (L340)", _L340)):
    _add(_key,
         "Resistance against temperature. " + _K6221_2182_WHAT + _t_control(_t),
         _K6221_2182 + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; source current (mA); "
         "compliance (V); logging delay (s); " + _VISA +
         ("; Lakeshore input channel" if _t == _L340 else ""))

for _key, _t in (("K6221_2182 R-T (T_Sensing)", _L350),
                 ("K6221_2182 R-T (T_Sensing, L340)", _L340),
                 ("K6221_2182 R-T (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "Resistance against temperature. " + _K6221_2182_WHAT + _t_sensing(_t),
         _K6221_2182 + ", " + _t,
         "sample name; source current (mA); compliance (V); logging delay "
         "(s); " + _VISA + ("; sensor input channel" if _t != _L350 else ""))

# ---- Keithley 2400 alone ----------------------------------------------------
_K2400 = "Keithley 2400 SourceMeter"
_add("K2400 I-V",
     "I-V sweep at a fixed temperature: the Keithley 2400 sources the current "
     "and measures the voltage in the same instrument (two- or four-wire). "
     "Linear sweeps, hysteresis loops or a custom current list.",
     _K2400,
     "sample name; sweep type; max and step current (µA), or a custom list; "
     "number of loops; compliance (V); delay per point (s); 2400 VISA address")

_add("K2400 Direct Control",
     "Bench workbench, not a scan: hold one operating point on the Keithley "
     "2400, set every source and measure parameter by hand and watch a live "
     "reading.",
     _K2400,
     "VISA address; never-exceed limits (V, A); source mode (current or "
     "voltage) and level; compliance; source and measure ranges; "
     "integration (PLC); source delay; reading count",
     "Writes no data file.")

_add("K2400 Memristor Sweep",
     "Switching I-V sweep of a memristor pellet: the Keithley 2400 sources "
     "the voltage under a current compliance and measures the current. "
     "Bipolar, unipolar or ladder loops; a confirmed compliance trip turns "
     "the sweep around and the rest of the loop is still measured. "
     "Measurement only, no V set / V reset estimation (see Memristor "
     "Analysis).",
     _K2400,
     "sample name and notes (mandatory); shape; V max + and - (V); step (V); "
     "dwell (s); I cc + and - (uA); loops; ladder list; n confirm; "
     "never-exceed voltage; 2400 VISA address",
     "Bus errors are retried forever (1, 2, 5, 10, 30, 60 s, then every "
     "60 s) so overnight runs survive a GPIB hiccup.")

_add("K2400 Memristor Retention",
     "Write one resistive state (SET for LRS, RESET for HRS, or a "
     "sub-threshold control write) and then log the read resistance against "
     "time since the write for hours, under a constant or an intermittent "
     "read bias. Two files per run: the write leg and the read log.",
     _K2400,
     "sample name and notes (mandatory); state; V max write (V); I cc write "
     "(uA); step and dwell; V read (V, 0.1 default, up to 1); t rec, t soak, "
     "t stop (s); read scheme; log or linear spacing; points per decade or "
     "delta t; n avg; companion file; never-exceed voltage; 2400 VISA address",
     "Measurement only: retention criteria live in Memristor Analysis.")

_add("K2400 Memristor Endurance",
     "SET, soaked read, RESET, soaked read, repeated for N cycles, in sweep "
     "mode or with the 2400 ZERO + Auto-Off pulse trick. One summary row per "
     "cycle (R LRS, R HRS, window, trip voltages) and the raw current-voltage "
     "legs of the cycles in a typed list.",
     _K2400,
     "sample name and notes (mandatory); mode; V set and V reset max (V); "
     "step and dwell; I cc SET and RESET (uA); V read (V); t soak (s); N "
     "cycles; max time (h); raw cycle list; pulse amplitudes, pulses per leg, "
     "measured pulse width, pulse delay and NPLC; never-exceed voltage; "
     "2400 VISA address",
     "Pulse mode stays locked until the LO terminal is confirmed earthed "
     "(manual p. 13-10) and the scope-measured pulse width is typed in.")

for _key, _t in (("K2400 R-T", _L350), ("K2400 R-T (L340)", _L340)):
    _add(_key,
         "Resistance against temperature with a single Keithley 2400 sourcing "
         "the current and reading the voltage. " + _t_control(_t),
         _K2400 + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; source current (mA); "
         "compliance (V); logging delay (s); " + _VISA +
         ("; Lakeshore input channel" if _t == _L340 else ""))

for _key, _t in (("K2400 R-T (T_Sensing)", _L350),
                 ("K2400 R-T (T_Sensing, L340)", _L340),
                 ("K2400 R-T (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "Resistance against temperature with a single Keithley 2400 sourcing "
         "the current and reading the voltage. " + _t_sensing(_t),
         _K2400 + ", " + _t,
         "sample name; source current (mA); compliance (V); logging delay "
         "(s); " + _VISA + ("; sensor input channel" if _t != _L350 else ""))

# ---- Keithley 2400 + 2182 ---------------------------------------------------
_K2400_2182 = "Keithley 2400 (current source), Keithley 2182 (nanovoltmeter)"
_add("K2400_2182 I-V",
     "I-V sweep at a fixed temperature in a true four-wire arrangement: the "
     "Keithley 2400 sources the current and the Keithley 2182 reads the "
     "sample voltage with nanovolt resolution.",
     _K2400_2182,
     "sample name; sweep type; start, stop and step current (mA), or a "
     "custom list; number of loops; compliance (V); 2400 and 2182 VISA "
     "addresses")

for _key, _t in (("K2400_2182 R-T", _L350), ("K2400_2182 R-T (L340)", _L340)):
    _add(_key,
         "Resistance against temperature, four-wire, with the Keithley 2182 "
         "reading the voltage for better resolution than the 2400 alone "
         "(small features such as phase transitions). " + _t_control(_t),
         _K2400_2182 + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; source current (mA); "
         "compliance (V); logging delay (s); " + _VISA +
         ("; Lakeshore input channel" if _t == _L340 else ""))

for _key, _t in (("K2400_2182 R-T (T_Sensing)", _L350),
                 ("K2400_2182 R-T (T_Sensing, L340)", _L340),
                 ("K2400_2182 R-T (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "Resistance against temperature, four-wire, with the Keithley 2182 "
         "reading the voltage. " + _t_sensing(_t),
         _K2400_2182 + ", " + _t,
         "sample name; source current (mA); compliance (V); logging delay "
         "(s); " + _VISA + ("; sensor input channel" if _t != _L350 else ""))

# ---- Keithley 6517B electrometer -------------------------------------------
_K6517B = "Keithley 6517B electrometer"
_add("K6517B I-V",
     "I-V sweep of a high-resistance sample at a fixed temperature: a "
     "voltage is applied and the leakage current, down to the pA and fA "
     "range, is read by the electrometer.",
     _K6517B,
     "sample name; sweep type; start and stop voltage (V) and number of "
     "points, or max and step voltage, or a custom list; number of loops; "
     "delay per point (s); 6517B VISA address")

for _key, _t in (("K6517B R-T", _L350), ("K6517B R-T (L340)", _L340)):
    _add(_key,
         "Resistance against temperature for insulators, ceramics and "
         "dielectric films: a fixed voltage is applied and the current is "
         "read after a settling delay. " + _t_control(_t),
         _K6517B + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; source voltage (V); settling "
         "delay (s); " + _VISA +
         ("; Lakeshore input channel" if _t == _L340 else ""))

for _key, _t in (("K6517B R-T (T_Sensing)", _L350),
                 ("K6517B R-T (T_Sensing, L340)", _L340),
                 ("K6517B R-T (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "Resistance against temperature for high-resistance samples: a "
         "fixed voltage is applied and the current is logged. " +
         _t_sensing(_t),
         _K6517B + ", " + _t,
         "sample name; source voltage (V); logging delay (s); " + _VISA +
         ("; sensor input channel" if _t != _L350 else ""))

# ---- Pyroelectric -----------------------------------------------------------
for _key, _t in (("Pyroelectric Current", _L350),
                 ("Pyroelectric Current (L340)", _L340)):
    _add(_key,
         "Pyroelectric / TSDC current: the current a poled sample releases "
         "as it warms, read at zero bias down to the fA range. Integrating "
         "it gives the released charge and the remanent polarisation. " +
         _t_control(_t),
         _K6517B + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; " + _VISA +
         ("; Lakeshore input channel" if _t == _L340 else ""),
         "Pole the sample first with Voltage Polling (Bias). Shielding "
         "matters at these currents.")

_add("K6517B Polling (Bias)",
     "Poling step before a pyroelectric scan: hold a DC voltage on the sample "
     "and watch the leakage current settle against time. No temperature "
     "control.",
     _K6517B,
     "applied voltage (V); 6517B VISA address; Start (voltage on) and Stop "
     "(voltage off)")

# ---- Bench instruments ------------------------------------------------------
_add("K197A Monitor",
     "Passive logging of whatever the Keithley 197A bench multimeter is "
     "reading (DC/AC volts, amps or ohms) against time.",
     "Keithley 197A with its Model 1973A / 1972A IEEE-488 card",
     "sample name; VISA address; function; range")

_add("TPG361 Pressure Log",
     "Pressure against time from the Pfeiffer TPG 361 gauge controller, over "
     "USB (serial) or Ethernet. Not GPIB: the gauge never appears in the "
     "launcher's bus scan.",
     "Pfeiffer TPG 361 SingleGauge",
     "log file name; logging delay (s); gauge address (COM port, IP address "
     "or VISA string); baud rate (serial only)")

# ---- CCR-only dual-controller modules (Lakeshore 350 + Lakeshore 340) ------
_CCR_PAIR = ("Lakeshore 350 (sample sensor, both heater outputs), Lakeshore "
             "340 (sensors A and B, logged only)")
_CCR_PAIR_SHORT = "Lakeshore 350 (both heaters), Lakeshore 340 (A and B logged)"
_CCR_HANDOVER = ("Below the crossover (6 K by default) the small Output 2 "
                 "heater is used; above it the module hands over to Output 1 "
                 "with matched power, so there is no heating spike or dip. "
                 "The zone values are untested starting points. ")
_CCR_PASSIVE = ("Passive CCR cooldown: no heater is used and no setpoint is "
                "sent (apart from the optional heater-off at start). ")

_add("Delta Mode R-T (CCR)",
     "Resistance against temperature on a CCR warming ramp. " + _DELTA_WHAT +
     _CCR_HANDOVER,
     _DELTA + ", " + _CCR_PAIR_SHORT,
     "sample name; apply current (A); compliance (V); target temperature "
     "(K); ramp rate (K/min); safety cutoff (K); read delay (s); zone "
     "preset; " + _VISA + "; Lakeshore 340 channel labels")

_add("Delta Mode R-T (T_Sensing, CCR)",
     "Resistance against temperature during a CCR cooldown. " + _DELTA_WHAT +
     _CCR_PASSIVE,
     _DELTA + ", " + _CCR_PAIR_SHORT,
     "sample name; apply current (A); compliance (V); read delay (s); " +
     _VISA + "; Lakeshore 340 channel labels; heater-off at start")

_add("K6221_2182 R-T (CCR)",
     "Resistance against temperature on a CCR warming ramp. " +
     _K6221_2182_WHAT + _CCR_HANDOVER,
     _K6221_2182 + ", " + _CCR_PAIR_SHORT,
     "sample name; source current (mA); compliance (V); target temperature "
     "(K); ramp rate (K/min); safety cutoff (K); read delay (s); zone "
     "preset; " + _VISA + "; Lakeshore 340 channel labels")

_add("K6221_2182 R-T (T_Sensing, CCR)",
     "Resistance against temperature during a CCR cooldown. " +
     _K6221_2182_WHAT + _CCR_PASSIVE,
     _K6221_2182 + ", " + _CCR_PAIR_SHORT,
     "sample name; source current (mA); compliance (V); read delay (s); " +
     _VISA + "; Lakeshore 340 channel labels; heater-off at start")

_add("K6517B R-T (CCR)",
     "Resistance against temperature for high-resistance samples on a CCR "
     "warming ramp: a fixed voltage is applied and the resistance read by "
     "the electrometer. " + _CCR_HANDOVER,
     _K6517B + ", " + _CCR_PAIR_SHORT,
     "sample name; source voltage (V); target temperature (K); ramp rate "
     "(K/min); safety cutoff (K); read delay (s); zone preset; " + _VISA +
     "; Lakeshore 340 channel labels")

_add("K6517B R-T (T_Sensing, CCR)",
     "Resistance against temperature for high-resistance samples during a "
     "CCR cooldown: a fixed voltage is applied and the resistance read by "
     "the electrometer. " + _CCR_PASSIVE,
     _K6517B + ", " + _CCR_PAIR_SHORT,
     "sample name; source voltage (V); read delay (s); " + _VISA +
     "; Lakeshore 340 channel labels; heater-off at start")

_add("K2400 R-T (CCR)",
     "Resistance against temperature on a CCR warming ramp, with a single "
     "Keithley 2400 sourcing the current and reading the voltage. " +
     _CCR_HANDOVER,
     _K2400 + ", " + _CCR_PAIR_SHORT,
     "sample name; source current (mA); compliance (V); 2400 terminals "
     "(Rear or Front); 2-wire or 4-wire sensing; target temperature (K); "
     "ramp rate (K/min); safety cutoff (K); read delay (s); zone preset; " +
     _VISA + "; Lakeshore 340 channel labels")

_add("K2400 R-T (T_Sensing, CCR)",
     "Resistance against temperature during a CCR cooldown, with a single "
     "Keithley 2400 sourcing the current and reading the voltage. " +
     _CCR_PASSIVE,
     _K2400 + ", " + _CCR_PAIR_SHORT,
     "sample name; source current (mA); compliance (V); 2400 terminals "
     "(Rear or Front); 2-wire or 4-wire sensing; read delay (s); " + _VISA +
     "; Lakeshore 340 channel labels; heater-off at start")

_add("K2400_2182 R-T (CCR)",
     "Resistance against temperature on a CCR warming ramp, four-wire, with "
     "the Keithley 2182 reading the voltage. " + _CCR_HANDOVER,
     _K2400_2182 + ", " + _CCR_PAIR_SHORT,
     "sample name; source current (mA); compliance (V); 2400 terminals "
     "(Rear or Front); target temperature (K); ramp rate (K/min); safety "
     "cutoff (K); read delay (s); zone preset; " + _VISA +
     "; Lakeshore 340 channel labels")

_add("K2400_2182 R-T (T_Sensing, CCR)",
     "Resistance against temperature during a CCR cooldown, four-wire, with "
     "the Keithley 2182 reading the voltage. " + _CCR_PASSIVE,
     _K2400_2182 + ", " + _CCR_PAIR_SHORT,
     "sample name; source current (mA); compliance (V); 2400 terminals "
     "(Rear or Front); read delay (s); " + _VISA +
     "; Lakeshore 340 channel labels; heater-off at start")

_add("AFG3022B Function Generator",
     "Direct control of the Tektronix AFG 3022B waveform generator: set each "
     "channel's waveform, frequency, amplitude and offset and switch the "
     "outputs on or off. A source for another module, not a measurement.",
     "Tektronix AFG 3022B (2 channels, 25 MHz)",
     "VISA address; channel; waveform; frequency (Hz); amplitude and its "
     "unit; offset (V); output load",
     "Writes no data file.")

# ---- Temperature utilities: Lakeshore 350 / 340 ------------------------------
_add("Lakeshore Temp Control",
     "Ramp the Lakeshore 350 to one target temperature at a set rate and log "
     "the temperature on the way. A utility for getting the sample where a "
     "measurement needs it.",
     _L350,
     "target temperature (K); ramp rate (K/min); heater range; logging "
     "delay (s); Lakeshore VISA address")

_add("Lakeshore 340 Temp Control",
     "Ramp the Lakeshore 340 to a target temperature and hold it, with the "
     "heater range chosen by hand or by PID zones. Logs the temperature on "
     "the way.",
     _L340,
     "control input (A/B); target temperature (K); ramp rate (K/min); heater "
     "range; PID zones or manual PID; Lakeshore VISA address")

_add("Lakeshore CCR Temp Control",
     "Ramp the CCR to a target temperature with one or both Lakeshore 350 heater "
     "outputs and log the Lakeshore 340 sensors A and B alongside, or heat with "
     "the Lakeshore 340 alone. " +
     _CCR_HANDOVER,
     _CCR_PAIR,
     "controllers (L350 + L340, L350 only, L340 only); heater output(s); "
     "target temperature (K); ramp rate (K/min); safety maximum (K); done "
     "tolerance and hold time; zone preset or fixed PID; " + _VISA +
     "; Lakeshore 340 channel labels")

_add("Lakeshore CCR Temp Monitor",
     "Log a CCR cooldown against time from the Lakeshore 350 and both "
     "Lakeshore 340 sensors, with a live cooling rate (K/min). " +
     _CCR_PASSIVE,
     _CCR_PAIR,
     "run name; logging delay (s); " + _VISA + "; Lakeshore 340 channel "
     "labels; heater-off at start")

for _key, _t in (("Lakeshore Step Control", _L350),
                 ("Lakeshore 340 Step Control", _L340)):
    _add(_key,
         "Step-wise temperature sequence on the " + _t + ": visits a list of "
         "setpoints in order, declares each stable after a continuous dwell "
         "inside the tolerance band, then moves on. Steps can be added or "
         "removed while it runs.",
         _t,
         "start, end and step (K), or a manual list; order (up / down); "
         "heater range; live PID (preset or by hand); VISA address" +
         ("; control input" if _t == _L340 else ""))

for _key, _t in (("Lakeshore Step Control (Advanced)", _L350),
                 ("Lakeshore 340 Step Control (Advanced)", _L340)):
    _add(_key,
         "The step-wise sequence on the " + _t + " with an adaptive approach "
         "rate, per-setpoint automatic PID, low-temperature rate caps and a "
         "hard safety abort temperature. For unattended runs.",
         _t,
         "start, end and step (K), or a manual list; order; approach mode "
         "(adaptive or fixed rate) and low-T caps; heater range; auto PID "
         "per setpoint; safety abort temperature (K); save directory; VISA "
         "address" + ("; control input" if _t == _L340 else ""))

_add("Lakeshore Direct Control",
     "Front panel of the Lakeshore 350 on screen: setpoint, ramp, heater "
     "range, PID, control input, zone table, input configuration and the "
     "safety temperature limit, each applied as you set it.",
     _L350,
     "VISA address; output and control input; setpoint and ramp; heater "
     "range; PID or preset; input type, units and filter",
     "Changes the instrument as you go. The TLIMIT and *RST controls are "
     "marked as dangerous for a reason.")

_add("Lakeshore 340 Direct Control",
     "Front panel of the Lakeshore 340 on screen: control loop setup, "
     "setpoint, ramp, heater range, PID zones, control limits, display and "
     "input configuration, each applied as you set it.",
     _L340,
     "VISA address; loop, control input and mode; setpoint and ramp; heater "
     "range; zone table; control limits; display fields; input type and "
     "filter",
     "Changes the instrument as you go.")

for _key, _t in (("Lakeshore Temp Monitor", _L350),
                 ("Lakeshore 340 Temp Monitor", _L340)):
    _add(_key,
         "Passive temperature log from the " + _t + " against time. Reads "
         "only; nothing on the controller is changed" +
         (" (apart from the optional heater-off at start)." if _t == _L340
          else "."),
         _t,
         "log file name; logging delay (s); Lakeshore VISA address" +
         ("; sensor input; heater off at start" if _t == _L340 else ""))

_add("Lakeshore Sensor Curve Loader",
     "Load a sensor calibration curve (Cernox, RuOx, diode ...) from a file "
     "into a user curve slot of a Lakeshore 340 or 350, step by step, with a "
     "read-only map of the slots first and an optional assignment to an "
     "input afterwards.",
     "Lakeshore 350 or Lakeshore 340",
     "model; VISA address; curve file; curve name and serial number; data "
     "format; temperature limit and coefficient; target user curve slot; "
     "optional input to put the curve on",
     "Writes to the instrument's curve memory; the erase step is explicit.")

for _key, _t in (("Lakeshore Sensor Curve Viewer", _L350),
                 ("Lakeshore 340 Sensor Curve Viewer", _L340)):
    _add(_key,
         "Browse and export the calibration curves the " + _t + " holds, and "
         "ask which curve each input uses. Read only: the program can send "
         "nothing but queries.",
         _t,
         "VISA address; curve slot to read")

# ---- Temperature utilities: Cryo-con 34 -------------------------------------
_add("Cryocon Direct Control",
     "Front panel of the Cryo-con 34 on screen: control loops, setpoint and "
     "ramp, heater range and load, input units and curves, display options, "
     "the error queue and a read-only self-test, each applied as you set it.",
     _CC34,
     "VISA address; loop, control type and source input; setpoint and ramp; "
     "heater range and load (ohm); input units and curve; display settings",
     "Changes the instrument as you go. Save to flash and reset are "
     "explicit buttons.")

_add("Cryocon Temp Monitor",
     "Passive temperature log from the Cryo-con 34 against time. Reads only.",
     _CC34,
     "log file name; logging delay (s); sensor channel; Cryo-con VISA address")

_add("Cryocon Sensor Curve Loader",
     "Load a sensor calibration curve from a file into a user table of the "
     "Cryo-con 34, step by step, with a read-only map of the sensor tables "
     "first and an optional assignment to an input channel afterwards.",
     _CC34,
     "VISA address; curve file; curve name; curve type and input type; "
     "multiplier and units; target table index; optional input channel",
     "Writes to the instrument's curve memory.")

_add("Cryocon Sensor Curve Viewer",
     "Browse and export the sensor curves the Cryo-con 34 holds, and ask "
     "which curve each input uses. Read only.",
     _CC34,
     "VISA address; table index to read")

# ---- Diagnostics ------------------------------------------------------------
_add("Full System Diagnostics",
     "Guided all-in-one context diagnostic wizard and system health checkup: "
     "runs Python Environment, System and Drivers, Communication Interfaces, "
     "Connected Devices, and the read-only VISA Instrument Scanner step by "
     "step to debug an instrument not detected, then exports one complete "
     "text (.txt) or JSON (.json) troubleshooting report.",
     "none (Steps 1-4 passive; Step 5 read-only VISA bus scan)",
     "per-step section checkboxes; click Run This Step and Next, or Run All Remaining",
     "Steps 1-4 open no instruments or ports. Step 5 skips ASRL and secondary GPIB by default.")

_add("Cryocon Diagnostics",
     "Read-only survey of a Cryo-con 34: asks the instrument what each SCPI "
     "command really does and writes a log. For when a command times out "
     "and the manual does not say why.",
     _CC34,
     "VISA address; whether to include the deeper measurements",
     "Safe to run beside a live experiment; the one writing test is opt-in.")

_add("Python Environment Diagnostics",
     "Checks the Python underneath PICA: interpreter version and 32/64-bit, "
     "every dependency against the minimum the project pins, and whether an "
     "installed pica_suite is shadowing this working tree.",
     "none (touches no instrument)",
     "nothing; press Run")

_add("System and Driver Diagnostics",
     "What this computer has installed for talking to instruments: NI-488.2, "
     "NI-VISA, Keysight IO Libraries, and the bit-ness of each driver DLL.",
     "none (touches no instrument)",
     "which sections to run")

_add("Communication Interface Diagnostics",
     "What is physically there: GPIB cards and USB-GPIB adapters, serial and "
     "USB-serial ports, USB controllers, network interfaces, and the VISA "
     "addresses they add up to. No port is opened and no *IDN? is sent.",
     "none (finds interfaces, identifies nothing)",
     "which sections to run")

_add("Connected Device Diagnostics",
     "For a device that does not show up: whether Windows sees it right now, "
     "whether it has a driver, the Device Manager error code if not, and the "
     "COM port it made. Also lists installed third-party drivers (FTDI, NI, "
     "Keysight) and LAN neighbours already known, and a second run says what "
     "was plugged in or out in between. Nothing is opened or sent.",
     "none (asks Windows; touches no device)",
     "which sections to run; run once before and once after plugging in")

_add("Alpha-AN Diagnostics",
     "One-shot log for the Novocontrol Alpha-AN through VISA: Python and "
     "VISA details, running GPIB programs, the VISA resource list, and "
     "*IDN? / INTTYP? on the analyzer, with the answer in one sentence "
     "above the log. Save Log As... writes it to a file.",
     "Novocontrol Alpha-AN analyser (VISA)",
     "the VISA address (default GPIB0::10::INSTR); close WinALPHA / WinDETA "
     "first",
     "Only asks questions. The *RST timing test is the command-line "
     "Alpha_VISA_Diagnostic_64bit.py --reset-test.")

# ---- Keysight E4980A LCR meter ---------------------------------------------
_LCR = "Keysight E4980A precision LCR meter"
_LCR_COMMON = ("aperture; auto level control (ALC); cable length (m); "
               "LCR VISA address")

_add("LCR C-V Measurement",
     "Capacitance against DC bias at a fixed frequency: ferroelectric "
     "butterfly loops, depletion profiling and tunability. Can cycle "
     "0 → +V → −V → 0.",
     _LCR,
     "sample name; frequency (Hz); AC level (V); DC bias stop and step (V); "
     "cycle mode; delay per step (s); " + _LCR_COMMON)

_add("LCR Open/Short Correction",
     "Guided OPEN / SHORT correction of the E4980A before a dielectric "
     "campaign: run each correction, inspect the result at the verify "
     "frequencies, redo if needed. Not a sample measurement.",
     _LCR,
     "LCR VISA address; test level (Vrms, must match the scans); cable "
     "length (m); verify frequencies (Hz); temperature (K) for the file "
     "name",
     "The full preset erases ALL correction data on the meter.")

_add("LCR Frequency Scan",
     "Frequency sweep at one temperature, recording capacitance, "
     "permittivity, loss and the R-X impedance from 20 Hz to 2 MHz.",
     _LCR,
     "sample name; start and stop frequency (Hz) and points; AC level (V); "
     "DC bias (V); delay per step (s); " + _LCR_COMMON)

for _key, _t in (("LCR Temp. Scan (T_Control)", _L350),
                 ("LCR Temp. Scan (T_Control, L340)", _L340)):
    _add(_key,
         "Dielectric response against temperature at a list of fixed "
         "frequencies, the meter read continuously as the temperature "
         "ramps. " + _t_control(_t),
         _LCR + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; AC and DC bias (V); "
         "frequencies (Hz, comma-separated); delay per frequency (s); live "
         "plot frequency; " + _LCR_COMMON + "; Lakeshore VISA address" +
         ("; Lakeshore input channel" if _t == _L340 else ""))

for _key, _t in (("LCR Temp. Scan (T_Sensing)", _L350),
                 ("LCR Temp. Scan (T_Sensing, L340)", _L340),
                 ("LCR Temp. Scan (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "Dielectric response against temperature at a list of fixed "
         "frequencies while the PPMS or another external ramp warms or cools "
         "the sample. " + _t_sensing(_t),
         _LCR + ", " + _t,
         "sample name; AC and DC bias (V); frequencies (Hz, comma-separated); "
         "delay per frequency (s); live plot frequency; " + _LCR_COMMON +
         "; thermometer VISA address" +
         ("; sensor input channel; heater off at start" if _t != _L350
          else "; heater off at start"),
         ("The hardened edition: reconnects by itself and writes every point "
          "to disk as it goes." if _t == _CC34 else None))

_add("LCR Time Scan (Continuous)",
     "Dielectric response against time: the frequency list is swept over "
     "and over from Start until Stop, every point time-stamped. No "
     "thermometer is read; temperature is matched later from the PPMS log "
     "by time stamp. Writes one file per frequency plus a master file.",
     _LCR,
     "sample name; AC and DC bias (V); delay per frequency (s); "
     + _LCR_COMMON.replace("; LCR VISA address", "") +
     "; frequencies (Hz, used exactly as typed; default 100 Hz to 2 kHz in "
     "100 Hz steps); live plot frequency; LCR VISA address",
     "Reconnects by itself after a VISA error and writes every point to "
     "disk as it goes.")

for _key, _t in (("LCR Temp. Step Freq. Scan (T_Control)", _L350),
                 ("LCR Temp. Step Freq. Scan (T_Control, L340)", _L340)):
    _add(_key,
         "A full frequency sweep at each of a list of temperature setpoints. "
         "The module holds each setpoint on the " + _t + " until it is "
         "stable, sweeps, then moves to the next. Stand-alone, no PPMS.",
         _LCR + ", " + _t,
         "setpoints (start, end, step or a manual list) and order; approach "
         "mode and rate; heater range; auto PID; AC and DC bias (V); "
         "frequency delay (s); max temperature (K); save directory; " +
         _LCR_COMMON + "; Lakeshore VISA address" +
         ("; Lakeshore input channel" if _t == _L340 else ""))

_add("LCR Field Step Freq. Scan (PPMS, manual H)",
     "Magnetic-field-dependent dielectric scan on the PPMS: you set the "
     "temperature and field by hand in MultiVu, pick the field in the list "
     "and press Measure for one E4980A frequency sweep per field, one file "
     "per field. The thermometer, if any, is only read.",
     _LCR + "; optional Lakeshore 350 or Cryo-con 34 (read only)",
     "nominal PPMS temperature (K); the list of fields (Oe) you will visit; "
     + _LCR_COMMON + "; instruments picked from a scan")

for _key, _t in (("PPMS Sync Freq. Scan", _L350),
                 ("PPMS Sync Freq. Scan (L340)", _L340),
                 ("PPMS Sync Freq. Scan (CC34)", _CC34)):
    _add(_key,
         "Frequency sweeps synchronised to a PPMS temperature sequence: the "
         "module watches the " + _t + " for each plateau, detects stability "
         "from the probe thermometer alone, runs a dense 40 Hz – 2 MHz sweep "
         "there, then waits for the next plateau. Never commands the "
         "temperature.",
         _LCR + ", " + _t + " (read only)",
         "setpoint list (start, end, step or manual) and order; initial "
         "wait; base-arm temperature and tolerance; frequency delay (s); "
         "save directory; " + _LCR_COMMON + "; thermometer VISA address and "
         "input channel")

for _key, _t in (("PPMS Dielectric Master", _L350),
                 ("PPMS Dielectric Master (L340)", _L340),
                 ("PPMS Dielectric Master (CC34)", _CC34)):
    _add(_key,
         "Unattended multi-day PPMS campaign in one run: for each field in "
         "the run list, wait for base, then measure a multi-frequency "
         "dielectric cycle continuously while the PPMS warms (Tscan); "
         "finally, temperature-stepped frequency scans (Fscan). Phases are "
         "inferred from the " + _t + " reading alone; the PPMS and the "
         "thermometer are never commanded.",
         _LCR + ", " + _t + " (read only)",
         "run list: field tag (Oe) and cooldown (h:mm) per run; Tscan "
         "frequencies and live-plot frequency; Fscan setpoints (start, end, "
         "step or manual) and tolerance; frequency delay (s); save "
         "directory; " + _LCR_COMMON + "; thermometer VISA address and input "
         "channel; phase-detection thresholds (advanced)",
         "Mirrors the reference MultiVu sequences; run the matching "
         "sequence on the PPMS.")

# ---- Novocontrol Alpha-AN ---------------------------------------------------
for _key, _bits in (("Alpha-AN Freq. Scan", ""),
                    ("Alpha-AN Freq. Scan (32-bit)",
                     " This edition drives the GPIB card through a 32-bit "
                     "Python and needs no VISA.")):
    _add(_key,
         "Broadband dielectric spectroscopy at a fixed temperature: the "
         "Alpha-AN with its ZG4 sample interface sweeps a frequency list and "
         "records impedance, permittivity and loss, exported in a "
         "WinDETA-compatible layout." + _bits,
         "Novocontrol Alpha-AN analyser with ZG4 sample interface",
         "sample name; electrode geometry (area in mm² or diameter in mm) "
         "and thickness (mm); ZG4 wire mode; AC voltage (Vrms); frequency "
         "list (one of two presets, or your own comma-separated list "
         "in Hz); initial delay (s); Alpha-AN GPIB address",
         "Experimental. The launcher probes the Alpha-AN once on startup or "
         "Reload using EOI-only framing (never mid-run); see the Novocontrol "
         "GPIB runbook before the first run.")

# Alpha-AN ports of the E4980A modules: the same temperature side, the
# Alpha-AN in place of the LCR meter. Written 22 Oct 2026, not yet run on
# the hardware.
_ALPHA = "Novocontrol Alpha-AN analyser with ZG4 sample interface"
_ALPHA_COMMON = ("AC voltage (Vrms); integration time (s); ZG4 wire mode; "
                 "Alpha-AN VISA address")
# The Temp. Scan and Step Freq. Scan ports also convert to permittivity
# and can write WinDETA-layout files beside the PICA ones.
_ALPHA_OUTPUTS = ("electrode geometry (area in mm² or diameter in mm) and "
                  "thickness (mm); save as PICA format (.dat) and/or "
                  "WinDETA format (.txt)")
_ALPHA_NOTE = ("Experimental: an Alpha-AN port of the E4980A module, not yet "
               "run on the hardware. DC bias is never applied.")

for _key, _t in (("Alpha-AN Temp. Scan (T_Control)", _L350),
                 ("Alpha-AN Temp. Scan (T_Control, L340)", _L340)):
    _add(_key,
         "Dielectric response against temperature at a list of fixed "
         "frequencies, measured on the Alpha-AN continuously as the "
         "temperature ramps. " + _t_control(_t),
         _ALPHA + ", " + _t,
         "sample name; " + _RAMP_INPUTS + "; frequencies (Hz, "
         "comma-separated); delay per frequency (s); live plot frequency; " +
         _ALPHA_COMMON + "; Lakeshore VISA address; " + _ALPHA_OUTPUTS,
         _ALPHA_NOTE)

for _key, _t in (("Alpha-AN Temp. Scan (T_Sensing)", _L350),
                 ("Alpha-AN Temp. Scan (T_Sensing, L340)", _L340),
                 ("Alpha-AN Temp. Scan (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "Dielectric response against temperature at a list of fixed "
         "frequencies, measured on the Alpha-AN while an external ramp warms "
         "or cools the sample. " + _t_sensing(_t),
         _ALPHA + ", " + _t,
         "sample name; frequencies (Hz, comma-separated); delay per "
         "frequency (s); live plot frequency; " + _ALPHA_COMMON +
         "; thermometer VISA address; heater off at start; " +
         _ALPHA_OUTPUTS,
         _ALPHA_NOTE + " Reconnects by itself and writes every point to "
         "disk as it goes.")

# ---- CCR dielectric T-scans (Lakeshore 350 dual heater + Lakeshore 340) -----
_CCR_DIEL_FILES = ("Writes one file per frequency (the usual T-scan layout), "
                   "a run log with every point (including Lakeshore 340 A/B "
                   "columns), plus <data>_diagnostics.csv and <data>_metadata.json.")
for _key, _an, _common in (("LCR Temp. Scan (CCR)", _LCR, _LCR_COMMON),
                           ("Alpha-AN Temp. Scan (CCR)", _ALPHA, _ALPHA_COMMON)):
    _add(_key,
         "Dielectric response against temperature at a list of fixed "
         "frequencies, swept over and over along a CCR warming ramp. " +
         _CCR_HANDOVER,
         _an + ", " + _CCR_PAIR_SHORT,
         "sample name; frequencies (Hz, comma-separated); delay per "
         "frequency (s); " + _common + "; target temperature (K); ramp rate "
         "(K/min); safety cutoff (K); zone preset; " + _VISA +
         "; Lakeshore 340 channel labels" +
         ("; " + _ALPHA_OUTPUTS if _an == _ALPHA else ""),
         _CCR_DIEL_FILES + (" " + _ALPHA_NOTE if _an == _ALPHA else
                            " Not yet run on the hardware."))
for _key, _an, _common in (("LCR Temp. Scan (T_Sensing, CCR)", _LCR, _LCR_COMMON),
                           ("Alpha-AN Temp. Scan (T_Sensing, CCR)", _ALPHA, _ALPHA_COMMON)):
    _add(_key,
         "Dielectric response against temperature at a list of fixed "
         "frequencies, swept over and over during a CCR cooldown. " +
         _CCR_PASSIVE,
         _an + ", " + _CCR_PAIR_SHORT,
         "sample name; frequencies (Hz, comma-separated); delay per "
         "frequency (s); " + _common + "; stop temperature (K, optional); " +
         _VISA + "; Lakeshore 340 channel labels; heater-off at start" +
         ("; " + _ALPHA_OUTPUTS if _an == _ALPHA else ""),
         _CCR_DIEL_FILES + " Reconnects to the analyzer by itself." +
         (" " + _ALPHA_NOTE if _an == _ALPHA else " Not yet run on the hardware."))

for _key, _an, _common in (("LCR Temp. Step Freq. Scan (CCR)", _LCR, _LCR_COMMON),
                           ("Alpha-AN Temp. Step Freq. Scan (CCR)", _ALPHA, _ALPHA_COMMON)):
    _add(_key,
         "A full frequency sweep at each of a list of temperature setpoints "
         "on the CCR, instead of sweeping continuously along a ramp. " +
         _CCR_HANDOVER,
         _an + ", " + _CCR_PAIR_SHORT,
         "sample name; setpoints (start, end, step or a manual list); "
         "frequency delay (s); " + _common + "; safety cutoff (K); zone "
         "preset; " + _VISA + "; Lakeshore 340 channel labels" +
         ("; " + _ALPHA_OUTPUTS if _an == _ALPHA else ""),
         "Experimental: not yet run on the hardware. " +
         (_ALPHA_NOTE if _an == _ALPHA else ""))

for _key, _t in (("Alpha-AN Temp. Step Freq. Scan (T_Control)", _L350),
                 ("Alpha-AN Temp. Step Freq. Scan (T_Control, L340)", _L340)):
    _add(_key,
         "A full Alpha-AN frequency sweep at each of a list of temperature "
         "setpoints. The module holds each setpoint on the " + _t + " until "
         "it is stable, sweeps, then moves to the next.",
         _ALPHA + ", " + _t,
         "setpoints (start, end, step or a manual list) and order; approach "
         "mode and rate; heater range; auto PID; frequency delay (s); max "
         "temperature (K); save directory; " + _ALPHA_COMMON +
         "; Lakeshore VISA address; " + _ALPHA_OUTPUTS,
         _ALPHA_NOTE)

_add("Alpha-AN C-V Measurement",
     "Capacitance against DC bias at a fixed frequency on the Alpha-AN: "
     "ferroelectric C-V loops, depletion profiling and tunability.",
     _ALPHA,
     "sample name; frequency (Hz); AC voltage (Vrms); DC bias stop and step "
     "(V, at most 20 V); cycle mode; delay per step (s); integration time "
     "(s); ZG4 wire mode; Alpha-AN VISA address",
     "Experimental: an Alpha-AN port of the E4980A C-V module, not yet run "
     "on the hardware. The Alpha-AN's DC bias commands and its maximum bias "
     "are not yet confirmed against the manual.")

_add("Alpha-AN Calibration",
     "Guided calibration of the Alpha-AN before a dielectric campaign: the "
     "REF calibration (sample disconnected), the load-short calibration "
     "with short and 100 Ω standards, and an open-cell measurement saved "
     "for open correction. Not a sample measurement.",
     _ALPHA,
     "Alpha-AN VISA address; which steps to run; AC voltage (Vrms), "
     "integration time (s), wire mode and frequency list for the open "
     "measurement",
     "Experimental, not yet run on the hardware. The load-short commands "
     "come from the open-source JUMP project, not the Alpha manual. A REF "
     "or load-short run overwrites the calibration stored in the analyser.")

# ---- AC transport with the SR830 lock-in -----------------------------------
_SR830_SET = "Keithley 6221 (AC current source), Stanford Research SR830 lock-in"
_SR830_NOTE = ("Experimental. The 6221 must supply the reference to the SR830 "
               "(Trigger Link line 3 to REF IN) or the readings are "
               "meaningless.")
_SR830_FRONT = ("sensitivity and time constant (or auto gain / auto phase); "
                "compliance (V); optional sample geometry; 6221 and SR830 "
                "VISA addresses")

_add("SR830 Lock-in Comms",
     "Direct control of the SR830: sensitivity, time constant, phase and "
     "reference, with X, Y, R and theta shown live. Use it to get the lock-in "
     "locked before a measurement.",
     "Stanford Research SR830 lock-in",
     "SR830 VISA address; poll interval (s); sample and operator for the "
     "log; which traces to show")

_add("SR830 AC Resistivity",
     "Four-probe AC resistance: the 6221 drives a small AC current and the "
     "SR830 reads the in-phase voltage at the drive frequency, rejecting "
     "drift, 1/f noise and mains pickup. Continuous against time, or a "
     "current or frequency sweep, at a fixed temperature.",
     _SR830_SET,
     "sample name; measurement mode; current amplitude (A rms); frequency "
     "(Hz); " + _SR830_FRONT,
     _SR830_NOTE)

_add("SR830 AC I-V",
     "AC current-amplitude sweep at a fixed frequency. A straight line "
     "through the origin means an ohmic contact and shows which current to "
     "use for the temperature scans.",
     _SR830_SET,
     "sample name; start and stop current (A rms) and points; frequency "
     "(Hz); phase offset (deg); " + _SR830_FRONT,
     _SR830_NOTE)

_add("SR830 AC Freq. Scan",
     "Frequency sweep at a fixed AC current. A flat R(f) is a plain "
     "resistance; a roll-off points to cable capacitance or contact "
     "impedance.",
     _SR830_SET,
     "sample name; current amplitude (A rms); start and stop frequency (Hz) "
     "and points (linear or log); " + _SR830_FRONT,
     _SR830_NOTE)

for _key, _t in (("SR830 AC R-T", _L350), ("SR830 AC R-T (L340)", _L340)):
    _add(_key,
         "AC resistance against temperature with the lock-in. " +
         _t_control(_t),
         _SR830_SET + ", " + _t,
         "sample name; current amplitude (A rms); frequency (Hz); " +
         _RAMP_INPUTS + "; input channel; heater range; " + _SR830_FRONT,
         _SR830_NOTE)

for _key, _t in (("SR830 AC R-T (T_Sensing)", _L350),
                 ("SR830 AC R-T (T_Sensing, L340)", _L340),
                 ("SR830 AC R-T (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "AC resistance against temperature with the lock-in. " +
         _t_sensing(_t),
         _SR830_SET + ", " + _t,
         "sample name; current amplitude (A rms); frequency (Hz); input "
         "channel; heater off at start; " + _SR830_FRONT,
         _SR830_NOTE)

# ---- AC transport without a lock-in (Keithley 197A) ------------------------
_K197A_SET = "Keithley 6221 (AC current source), Keithley 197A multimeter on AC volts"
_K197A_NOTE = ("Experimental. No reference and no phase: the result is a "
               "magnitude and an upper bound. Use only when the voltage is "
               "well above the meter's noise floor.")
_K197A_FRONT = ("voltmeter range; compliance (V); optional sample geometry; "
                "6221 and 197A VISA addresses")

_add("K197A AC I-V",
     "AC current-amplitude sweep at a fixed frequency, read as a voltage "
     "magnitude by the 197A. Start at a current that gives a voltage the "
     "meter can resolve.",
     _K197A_SET,
     "sample name; start and stop current (A rms) and points; frequency "
     "(Hz); " + _K197A_FRONT,
     _K197A_NOTE)

_add("K197A AC Freq. Scan",
     "Frequency sweep at a fixed AC current. A roll-off at the top of the "
     "range is usually the meter's own passband, not the sample.",
     _K197A_SET,
     "sample name; current amplitude (A rms); start and stop frequency (Hz) "
     "and points; " + _K197A_FRONT,
     _K197A_NOTE)

for _key, _t in (("K197A AC R-T", _L350), ("K197A AC R-T (L340)", _L340)):
    _add(_key,
         "AC resistance magnitude against temperature without a lock-in. " +
         _t_control(_t),
         _K197A_SET + ", " + _t,
         "sample name; current amplitude (A rms); frequency (Hz); " +
         _RAMP_INPUTS + "; input channel; heater range; " + _K197A_FRONT,
         _K197A_NOTE)

for _key, _t in (("K197A AC R-T (T_Sensing)", _L350),
                 ("K197A AC R-T (T_Sensing, L340)", _L340),
                 ("K197A AC R-T (T_Sensing, CC34)", _CC34)):
    _add(_key,
         "AC resistance magnitude against temperature without a lock-in. " +
         _t_sensing(_t),
         _K197A_SET + ", " + _t,
         "sample name; current amplitude (A rms); frequency (Hz); input "
         "channel; heater off at start; " + _K197A_FRONT,
         _K197A_NOTE)

# ---- Utilities (PICA Utils) ------------------------------------------------
# Not measurements, but they are launchable and people look for them by
# name, so the search box finds them too. Grouped as in Tools > PICA Utils.
UTILITY_TOOLS = [
    # (label, SCRIPT_PATHS key, group)
    ("Plotter Utility", "Plotter Utility", "Plotting"),
    ("PPMS Plotter Utility", "PPMS Plotter Utility", "Plotting"),
    ("P-E Plotter", "PE Plotter", "Plotting"),
    ("Memristor Analysis", "Memristor Analysis", "Plotting"),
    ("Data Stitching", "Data Stitching", "Plotting"),
    ("Sequence Visualizer", "Sequence Visualizer", "PPMS Utilities"),
    ("PPMS Time Estimator", "PPMS Time Estimator", "PPMS Utilities"),
    ("MD Ratio Calculator", "MD Ratio Calculator", "PPMS Utilities"),
    ("GPIB / VISA Scanner", "GPIB Scanner", "Communication"),
    ("GPIB Address Book", "GPIB Address Book", "Communication"),
    ("VISA Instrument Scanner", "VISA Instrument Scanner", "Communication"),
    ("GPIB Scanner (32-bit)", "GPIB Scanner (32-bit)", "Communication"),
    ("SCPI Console", "SCPI Console", "Communication"),
    ("PICA Parameter API Console", "PICA Console", "Communication"),
    ("Quick Calc", "Quick Calc", "Calculators"),
    ("Time Utility", "Time Utility", "Calculators"),
    ("Unit Converter", "Unit Converter", "Calculators"),
    ("Ohm's Law Calculator", "Ohm's Law Calculator", "Calculators"),
    ("List Maker", "List Maker", "Calculators"),
    ("PID Simulator", "PID Simulator", "Calculators"),
    ("Module Workbench", "Module Workbench", "Local Modules"),
]

# ---- Settings dialogs ------------------------------------------------------
# Launcher dialogs that configure PICA rather than run a script. They have no
# SCRIPT_PATHS key, so they are described here, apart from MODULE_INFO, and
# the search index marks them 'setting' so the launcher opens the dialog.
SETTINGS_TOOLS = [
    # (label, settings key)
    ("Pfeiffer TPG 361 — Pressure Gauge Address", "Pressure Gauge Setup"),
]
SETTINGS_INFO = {
    "Pressure Gauge Setup": _entry(
        "Tell PICA where the Pfeiffer TPG 361 is, so the status strip shows "
        "the chamber pressure. Can also forget the gauge again.",
        "Pfeiffer TPG 361 SingleGauge · USB (FTDI COM) or Ethernet",
        "address (COM port, IP address or VISA resource); baud rate",
        "Opens a settings dialog; no measurement is started."),
}

_add("Plotter Utility",
     "Plot any PICA data file (or several) with the X and Y columns chosen "
     "from the header. The quick look at a finished run.",
     "none", "data files; X and Y columns")
_add("PPMS Plotter Utility",
     "Plot Quantum Design PPMS .dat files: M(T), M(H) and dielectric runs, "
     "with moment units and a sample mass for normalisation.",
     "none", "PPMS .dat files; plot mode; X and Y columns; moment units; "
     "sample mass")
_add("PE Plotter",
     "Plot ferroelectric P-E hysteresis loops from exported loop files.",
     "none", "loop files; X and Y columns")
_add("Memristor Analysis",
     "Read-only analysis of the memristor module files: V set / V reset by "
     "rule 1 (first compliance point, else current jump) or rule 2 (largest "
     "|dI/dV|); retention time by a ratio or drift criterion on the common "
     "time window; endurance failure by a window threshold and k-in-a-row; "
     "histogram of trip voltages and a raw-cycle current-voltage viewer. "
     "Results go to an analysis folder; raw files are never written.",
     "none", "sweep, retention and endurance files; rule and its factor and "
     "floor; ratio threshold, drift factor and t ref; window threshold and k")
_add("Sequence Visualizer",
     "Draw a PPMS MultiVu .seq sequence as temperature and field against "
     "time, with an estimate of when each step happens.",
     "none", "a .seq file; start time; initial temperature and field; "
     "per-step time estimates")
_add("PPMS Time Estimator",
     "Estimate how long a PPMS campaign will take: M(T), M(H) loops, a "
     "PPMS-synced dielectric scan or the full master protocol.",
     "none", "the measurement type and its parameters")
_add("MD Ratio Calculator",
     "Magnetodielectric ratio from two dielectric runs at different fields: "
     "loads the data read-only and writes the MD ratio to a new file.",
     "none", "a dielectric data file; frequency; which loss ratio to use")
_add("GPIB Scanner",
     "Scan the VISA / GPIB bus, send *IDN? to every address and list what "
     "answers, with the address guide. Also a place to send SCPI by hand.",
     "every instrument on the bus (read only)", "nothing; press Scan")
_add("GPIB Address Book",
     "Standalone GPIB primary address (0–30) reference map and details table "
     "showing in-use, reserved, free, avoid and never-assign addresses. "
     "Read-only reference; never touches the GPIB bus.",
     "no hardware (read-only reference)", "none; click any address tile to jump to its row")
_add("VISA Instrument Scanner",
     "Standalone read-only VISA / GPIB bus diagnostics scanner with live "
     "row-by-row status, secondary-address filtering, protected-address "
     "awareness, optional needed-instrument highlighting and a read-only "
     "temperature and pressure snapshot. Exports scan logs as JSON or CSV.",
     "every instrument on the bus (read only)",
     "optional skip secondary / ASRL toggles; protected address list; "
     "press Scan")
_add("GPIB Scanner (32-bit)",
     "The bus scanner for a 32-bit NI-488.2 install where VISA cannot load: "
     "drives the GPIB card directly through a 32-bit Python.",
     "every instrument on the bus (read only)", "nothing; press Scan")
_add("SCPI Console",
     "Type SCPI commands at one instrument and read the replies. For "
     "checking a command before it goes into a module.",
     "the one instrument you pick", "instrument address; timeout (ms); "
     "line terminator; the commands you type")
_add("PICA Console",
     "PICA Parameter API Console: paste one Parameter API command for a CCR "
     "or mapped non-CCR module, inspect its fields, see what it will do "
     "(target module, each field's old and new value, fill only or fill and "
     "Start), then launch the module with it. Never talks to an instrument. "
     "Experimental, not yet used in the lab.",
     "none (the console has no instrument code)",
     "a command such as --set \"Sample Name=Sample_A\" --start, or a "
     "module picked from the list")
_add("Data Stitching",
     "Merge columns from several data files on a common key column (time, "
     "temperature, ...), e.g. LS350 resistance files with LS340 temperature "
     "files. Exact, tolerance or opt-in interpolation matching; the output "
     "is always a new file and the sources are never changed. Experimental, "
     "new tool, not yet used on lab data.",
     "none", "the data files; the key column and columns to bring in for "
     "each; matching mode and tolerance")
_add("Quick Calc",
     "A worksheet calculator: each line is typeset as written (fractions, "
     "powers, roots) with its value, as an exact fraction where it is one. "
     "Lines can name values and functions for later lines.",
     "none", "one expression per line, e.g. R = 4.7e3 or f(x) = x^2 + 1")
_add("Time Utility",
     "Add, subtract and convert durations (h:m:s), for planning runs.",
     "none", "hours, minutes, seconds")
_add("Unit Converter",
     "Convert between units of the quantities PICA measures.",
     "none", "category; value; from and to units")
_add("Ohm's Law Calculator",
     "Type any two of voltage, current and resistance and the third is "
     "worked out as you type, with the power V x I. Each has its own unit.",
     "none", "any two of V, I and R; a unit for each")
_add("List Maker",
     "Build a numeric list (linear, log, cycles, turning points) and paste it "
     "into any module's custom list field.",
     "none", "start, stop and point count; cycles; options; or any pasted "
     "list")
_add("PID Simulator",
     "Multi-PID setpoint simulator for cryogenic probes and refrigerators: "
     "compare several P, I, D parameter sets side by side under adjustable "
     "heat load and vacuum level. Pure software simulation; touches no "
     "instrument.",
     "none",
     "PID presets or custom P, I, D values; initial and target temperature "
     "(K); simulation duration; probe thermal load and vacuum level")
_add("Module Workbench",
     "Write, clone and try out local modules in pica/staging: edit, check the "
     "syntax, compare with any file, run with live output, and let a staged "
     "copy stand in for a stock module (override). Stock files never change.",
     "none itself; a staged module you run opens its own",
     "the stock module to clone or a .py file; display name, notes; "
     "override on or off")


# -----------------------------------------------------------------------------
#  Look-up
# -----------------------------------------------------------------------------
def module_info(key, quick_catalog=None):
    """The MODULE_INFO entry for a SCRIPT_PATHS key, or an empty one.

    Never raises: a module that has been added to the catalogue but not yet
    described here still gets a hover card (with blanks) rather than a
    traceback in a Tk callback. Given the launcher's QUICK_CATALOG, a missing
    entry borrows the Quick Select description of the same script instead,
    so the two screens never contradict each other and nothing has to be
    written twice before a new module is at least described.
    """
    key = canonical_key(key)
    info = MODULE_INFO.get(key) or SETTINGS_INFO.get(key)
    if info is not None:
        return dict(info)
    fallback = {'what': "", 'instruments': "", 'inputs': ""}
    for qcat in (quick_catalog or []):
        for mod in qcat['modules']:
            for proto in mod['protocols']:
                if proto['key'] == key:
                    fallback['what'] = proto['desc']
                    fallback['instruments'] = ", ".join(mod['instruments'])
                    return fallback
    return fallback


# -----------------------------------------------------------------------------
#  Display names
# -----------------------------------------------------------------------------
# A catalogue label such as "I-V Sweep" or "R vs. T (T Control)" is clear
# inside its Advanced Options card, which names the instruments above it.
# Out of that context -- in the search results, or a card on its own -- it
# says nothing about which bench it runs on. display_name() puts the
# instruments in front, short but complete:
#
#     I-V Sweep            ->  Keithley 2400 — I-V Sweep
#     R vs. T (T Control)  ->  Keithley 2400 + 2182 — R vs. T (T Control, L350)
#     Temperature Ramp (L350)  ->  Lakeshore 350 — Temperature Ramp
#
# The thermometer is named once: in the label for a measurement module, in
# front for a temperature tool. Derived from the 'instruments' line of each
# MODULE_INFO entry, so a new module gets its name with nothing else to edit.
_THERMOMETERS = ("Lakeshore 350", "Lakeshore 340", "Cryo-con 34")
# How a name gives an instrument: maker and model, no more.
_SHORT_INSTRUMENT_NAMES = [
    ("Keysight E4980A precision LCR meter", "Keysight E4980A"),
    ("Keithley 2400 SourceMeter", "Keithley 2400"),
    ("Keithley 6517B electrometer", "Keithley 6517B"),
    ("Stanford Research SR830 lock-in", "SR830 lock-in"),
    ("Novocontrol Alpha-AN analyser with ZG4 sample interface",
     "Novocontrol Alpha-AN"),
    ("Keithley 197A multimeter on AC volts", "Keithley 197A"),
    ("Keithley 197A with its Model 1973A / 1972A IEEE-488 card",
     "Keithley 197A"),
    ("Pfeiffer TPG 361 SingleGauge", "Pfeiffer TPG 361"),
    ("Lakeshore 350 or Lakeshore 340", "Lakeshore 350 / 340"),
    ("optional Lakeshore 350 or Cryo-con 34", ""),
]
# A thermometer as a module label writes it. Longest first, so
# "L340 / L350" is taken whole rather than as "L340" and a stray "/ L350".
_LABEL_THERMOMETER = r"(L340 / L350|L350|L340|Cryocon 34|Cryo-con 34)"
_PARENS_RE = re.compile(r"\([^)]*\)")
_COMMA_SPLIT_RE = re.compile(r"[,;]")
_LABEL_THERMO_RE = re.compile(_LABEL_THERMOMETER)
_LEAD_THERMO_RE = re.compile(r"^" + _LABEL_THERMOMETER + r"\s+")
_MID_THERMO_RE = re.compile(r"\s*,\s*" + _LABEL_THERMOMETER + r"\b")
_OPEN_THERMO_RE = re.compile(r"\(\s*" + _LABEL_THERMOMETER + r"\s*,\s*")
_PAREN_THERMO_RE = re.compile(r"\s*\(\s*" + _LABEL_THERMOMETER + r"\s*\)")


def instrument_names(key):
    """The instruments a program opens, as short names.

    'Keithley 2400 (current source), Keithley 2182 (nanovoltmeter),
    Lakeshore 350'  ->  ['Keithley 2400 + 2182', 'Lakeshore 350'].
    Empty for a program that touches no instrument.
    """
    text = _PARENS_RE.sub("", MODULE_INFO.get(key, {}).get('instruments', ""))
    for long_name, short_name in _SHORT_INSTRUMENT_NAMES:
        text = text.replace(long_name, short_name)
    parts = [p.strip() for p in _COMMA_SPLIT_RE.split(text) if p.strip()]
    if not parts or parts[0].lower().startswith(("none", "every", "the one")):
        return []
    names, last_maker = [], None
    for part in parts:
        words = part.split()
        maker = words[0] if len(words) > 1 else None
        if maker and maker == last_maker and names:
            names[-1] += " + " + " ".join(words[1:])     # Keithley 6221 + 2182
        else:
            names.append(part)
        last_maker = maker
    return names


def _without_thermometer(label):
    """'Step-wise Control (Basic, L350)' -> 'Step-wise Control (Basic)'.

    Also a leading one: 'Cryocon 34 Diagnostics' -> 'Diagnostics'.
    """
    text = _LEAD_THERMO_RE.sub("", label)
    text = _MID_THERMO_RE.sub("", text)
    text = _OPEN_THERMO_RE.sub("(", text)
    text = _PAREN_THERMO_RE.sub("", text)
    return text.strip()


def display_name(key, label, family=None):
    """A short, complete name for one program: instruments, then label."""
    label = label.rstrip("…").strip()
    names = instrument_names(key)
    measuring = [n for n in names if not n.startswith(_THERMOMETERS)]
    thermometers = [n for n in names if n.startswith(_THERMOMETERS)]
    if measuring:
        shown = label
        # A label that names no thermometer uses the Lakeshore 350; say so.
        if (thermometers and thermometers[0] == "Lakeshore 350"
                and not _LABEL_THERMO_RE.search(shown)):
            if "(T Control)" in shown:
                shown = shown.replace("(T Control)", "(T Control, L350)")
            elif family in ('control', 'sensing', 'master'):
                shown += " (L350)"
        # "Keithley 197A — 197A Reading Monitor": say the model once.
        first, _, rest = shown.partition(" ")
        if rest and any(first in n.split() for n in measuring):
            shown = rest
        return f"{' + '.join(measuring)} — {shown}"
    if thermometers:
        return f"{thermometers[0]} — {_without_thermometer(label)}"
    return label


# -----------------------------------------------------------------------------
#  Fuzzy search
# -----------------------------------------------------------------------------
# A fast, self-contained ranked search engine with no external dependencies:
# an inverted word index + sorted-vocabulary prefix index + SymSpell-style
# Damerau-Levenshtein typo matcher + word-initial acronym matcher, built once
# per index list and cached by identity.
#
# Per query term, alternatives are scored across fields with exactness tiers:
#   * whole-word / phrase in TITLE (display name & label)        -> 120
#   * word-prefix in TITLE                                       -> 105 (75 for 2-char prefix)
#   * whole-word / phrase in NAME (category, key, script)        ->  95
#   * word-prefix in NAME                                        ->  88
#   * mid-word substring in TITLE / NAME (len >= 3, e.g. 2400)   ->  85
#   * squashed match in NAME (e.g. "k2400rt" -> "K2400 R-T")     ->  80
#   * whole-word / prefix in INSTRUMENTS                         ->  78 / 70
#   * whole-word / phrase in full TEXT                           ->  62
#   * word-prefix in full TEXT                                   ->  54
#   * fuzzy edit-distance 1 / 2 in NAME words                    ->  58 / 46
#   * mid-word substring in TEXT (len >= 4 or numeric)           ->  42
#   * fuzzy edit-distance 1 / 2 in TEXT words                    ->  42 / 34
#   * word-initial acronym match in LABEL / DISPLAY NAME         ->  32
#     ("dmrt" finds "Delta Mode R vs. T", without wild scattered-letter noise)
#
# Literal query words slightly outrank direct aliases (0.97x) and clearly
# outrank broader semantic synonyms (0.85x), so "lcr" always puts Keysight
# E4980A modules ahead of Novocontrol Alpha-AN dielectric modules. Multi-word
# queries also earn a contiguous-phrase bonus when the words appear in order.

_NORM_RE = re.compile(r"[^a-z0-9]+")
_WORD_RE = re.compile(r"[a-z0-9]+")
_POPCOUNT = int.bit_count if hasattr(int, "bit_count") else (lambda x: bin(x).count("1"))

# Direct aliases: equivalent rack shorthand, model numbers, and notation.
# Broader synonyms live in _BROAD_ALIASES so literal & direct matches always
# rank above looser conceptual matches.
SEARCH_ALIASES = {
    'lcr': ['e4980a', 'dielectric'],
    'e4980': ['e4980a'],
    'lockin': ['lock-in', 'sr830'],
    'sr830': ['lock-in'],
    'nanovoltmeter': ['2182'],
    'nvm': ['2182', 'nanovoltmeter'],
    'sourcemeter': ['2400'],
    'smu': ['2400', 'sourcemeter'],
    'electrometer': ['6517b'],
    'multimeter': ['197a'],
    'dmm': ['197a'],
    'k2182': ['2182'],
    'k2400': ['2400'],
    'k6221': ['6221'],
    'k6517b': ['6517b'],
    'k6517': ['6517b'],
    'k197a': ['197a'],
    'k197': ['197a'],
    'afg': ['afg3022b'],
    'afg3022': ['afg3022b'],
    'tpg': ['tpg 361'],
    'tpg361': ['tpg 361'],
    'alpha': ['alpha-an'],
    'alphaan': ['alpha-an'],
    'novocontrol': ['alpha-an'],
    'ls350': ['lakeshore 350', 'l350'],
    'ls340': ['lakeshore 340', 'l340'],
    'l350': ['lakeshore 350', 'ls350'],
    'l340': ['lakeshore 340', 'ls340'],
    'cc34': ['cryocon', 'cryo-con'],
    'cryocon': ['cryo-con', 'cc34'],
    'rt': ['r vs t', 'r-t'],
    'iv': ['i-v'],
    'cv': ['c-v'],
    'pe': ['p-e'],
    'mt': ['m t'],
    'mh': ['m h'],
    'rf': ['r f'],
    '4wire': ['four wire', '4probe', 'four probe'],
    '2wire': ['two wire', 'two or four wire'],
    '4probe': ['four probe', '4wire', 'four wire'],
    'temp': ['temperature'],
    'freq': ['frequency'],
    'poling': ['polling'],
    'polling': ['poling'],
    'resistivity': ['resistance'],
    'resistance': ['resistivity'],
    'permittivity': ['dielectric'],
    'capacitance': ['dielectric', 'c-v'],
    'ferroelectric': ['pyroelectric', 'c-v', 'p-e'],
    'tsdc': ['pyrocurrent', 'pyroelectric'],
    'vacuum': ['pressure', 'tpg 361'],
    'gauge': ['tpg 361'],
    'switching': ['memristor'],
    'passive': ['t sensing'],
    'sensing': ['t sensing'],
    'tsensing': ['t sensing', 'reads t only'],
    'control': ['t control'],
    'tcontrol': ['t control', 'controls t'],
    'health': ['diagnostics', 'checkup'],
    'checkup': ['diagnostics', 'health'],
    'selftest': ['diagnostics'],
    'debug': ['diagnostics'],
    'troubleshoot': ['diagnostics'],
}

# Pairs (query_word, normalized_alias) that are broader conceptual expansions
# rather than 1-to-1 shorthands; they score at 0.85x instead of 0.97x.
_BROAD_ALIASES = frozenset({
    ('lcr', 'dielectric'),
    ('capacitance', 'dielectric'),
    ('permittivity', 'dielectric'),
    ('ferroelectric', 'pyroelectric'),
    ('ferroelectric', 'c v'),
    ('ferroelectric', 'p e'),
    ('tsdc', 'pyroelectric'),
    ('resistance', 'resistivity'),
    ('vacuum', 'pressure'),
    ('vacuum', 'tpg 361'),
    ('gauge', 'tpg 361'),
    ('switching', 'memristor'),
})

# Two-letter domain shorthands whose own letters should not prefix-expand into
# unrelated words ("mh" -> "mhz", "pe" -> "per", "iv" -> "ivory").
_EXACT_TWO_LETTER = frozenset({'rt', 'iv', 'cv', 'pe', 'mt', 'mh', 'rf'})

# Query-level notation normalization: turns physics / lab shorthand into clean
# searchable tokens before splitting, so "R vs T", "R(T)", "C(V)", "M(T)",
# "4-wire", "Reads T only", "Controls T" and "Cryo-con" never lose single-char
# letters or numbers.
_PAIR_VS_HYPHEN_RE = re.compile(
    r"(?<![a-z0-9])([a-z])\s*(?:vs\.?|-)\s*([a-z])(?![a-z0-9])"
)
_FUNC_PAIR_RE = re.compile(
    r"(?<![a-z0-9])([a-z])\s*\(\s*([a-z])\s*\)"
)
_WIRE_RE = re.compile(r"(?<![a-z0-9])([234])[\s-]*(wire|probe)s?(?![a-z0-9])")
_READS_T_RE = re.compile(r"\breads?\s+t(?:\s+only)?\b")
_CONTROLS_T_RE = re.compile(r"\bcontrols?\s+t\b")
_T_ROLE_RE = re.compile(r"(?<![a-z0-9])t[\s_-]+(control|sensing)\b")
_SPACE_PAIR_RE = re.compile(
    r"(?<![a-z0-9])(r\s+t|i\s+v|c\s+v|p\s+e|m\s+t|m\s+h)(?![a-z0-9])"
)
_CRYOCON_RE = re.compile(r"\bcryo[\s-]+con\b")


def _clean_lower(text):
    if not text:
        return ""
    if "µ" in text:
        text = text.replace("µ", "u")
    if "μ" in text:
        text = text.replace("μ", "u")
    return text.lower()


def _norm(text):
    """Lower-case ASCII-folded tokens separated by single spaces."""
    if not text:
        return ""
    return _NORM_RE.sub(" ", _clean_lower(text)).strip()


def _squash(text):
    """Letters and digits only: 'K2400 R-T' -> 'k2400rt'."""
    if not text:
        return ""
    return _NORM_RE.sub("", _clean_lower(text))


def _words(text):
    if not text:
        return []
    return [w for w in _WORD_RE.findall(_clean_lower(text)) if len(w) >= 2]


def _is_subsequence(needle, hay):
    it = iter(hay)
    return all(ch in it for ch in needle)


def _matches_initials(query, tokens):
    """True when `query` matches word-initial prefixes across `tokens`.

    Each character of `query` must either start a token (skipping at most one
    short connector token such as 'vs' between matched words) or continue
    consecutively within the currently matched token, and the match must span
    at least two distinct tokens. This lets 'dmrt' match 'Delta Mode R vs T'
    and 'lcrts' match 'LCR Temp Scan' without producing scattered-letter noise
    like 'tpg' matching 'Polling' or 'heating' matching 'CCR Passive'.
    """
    qlen = len(query)
    n = len(tokens)
    if qlen < 3 or n < 2:
        return False
    first = query[0]
    for start in range(n):
        tok0 = tokens[start]
        if not tok0 or tok0[0] != first:
            continue
        # Walk greedily with small recursion over (qi, ti, char_pos, matched_tokens).
        stack = [(1, start, 1, 1)]
        while stack:
            qi, ti, pos, count = stack.pop()
            if qi == qlen:
                if count >= 2:
                    return True
                continue
            ch = query[qi]
            # Option 1: jump to the start of the next token (or skip 1 token).
            for nxt in (ti + 1, ti + 2):
                if nxt < n and tokens[nxt][0] == ch:
                    stack.append((qi + 1, nxt, 1, count + 1))
            # Option 2: continue inside the current token.
            tok = tokens[ti]
            if pos < len(tok) and tok[pos] == ch:
                stack.append((qi + 1, ti, pos + 1, count))
    return False


def _char_mask(word):
    """36-bit presence mask over a-z and 0-9 for fast edit-distance pruning."""
    m = 0
    for ch in word:
        o = ord(ch)
        if 97 <= o <= 122:
            m |= 1 << (o - 97)
        elif 48 <= o <= 57:
            m |= 1 << (o - 22)
    return m


def _osa_distance_le(a, b, max_dist):
    """Optimal String Alignment (Damerau-Levenshtein) distance if <= max_dist,
    else max_dist + 1. Treats adjacent transpositions as cost 1.
    """
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if a == b:
        return 0
    if max_dist == 1:
        # Fast O(L) path without DP table.
        i = 0
        lim = la if la < lb else lb
        while i < lim and a[i] == b[i]:
            i += 1
        if la == lb:
            # 1 substitution or 1 adjacent transposition
            if a[i + 1:] == b[i + 1:]:
                return 1
            if (i + 1 < la and a[i] == b[i + 1] and a[i + 1] == b[i]
                    and a[i + 2:] == b[i + 2:]):
                return 1
            return 2
        if la < lb:
            return 1 if a[i:] == b[i + 1:] else 2
        return 1 if a[i + 1:] == b[i:] else 2

    # Banded DP for max_dist == 2 (width 5 around diagonal).
    inf = max_dist + 1
    prev2 = None
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        ca = a[i - 1]
        curr = [inf] * (lb + 1)
        lo = max(1, i - max_dist)
        hi = min(lb, i + max_dist)
        if i <= max_dist:
            curr[0] = i
        row_min = curr[0]
        for j in range(lo, hi + 1):
            cost = 0 if ca == b[j - 1] else 1
            d = prev[j] + 1
            ins = curr[j - 1] + 1
            sub = prev[j - 1] + cost
            v = d if d < ins else ins
            if sub < v:
                v = sub
            if (prev2 is not None and i > 1 and j > 1
                    and ca == b[j - 2] and a[i - 2] == b[j - 1]):
                t = prev2[j - 2] + 1
                if t < v:
                    v = t
            curr[j] = v
            if v < row_min:
                row_min = v
        if row_min > max_dist:
            return inf
        prev2 = prev
        prev = curr
    return prev[lb] if prev[lb] <= max_dist else inf


def _fuzzy_candidates(word, vocab_set, del1_map, vocab_by_len):
    """Return (dist1_words, dist2_words) from the vocabulary for `word`.

    * Words shorter than 4 chars, containing spaces, or containing digits
      (model numbers like 'l350', '2400', '2wire') are never fuzzy-matched.
    * Words of length 4..5 allow edit distance 1 (including transpositions:
      'rmap'->'ramp', 'setp'->'step', 'tmep'->'temp', 'ferq'->'freq').
    * Words of length >= 6 try distance-1 via O(L) SymSpell lookups first and
      only scan distance-2 when no distance-1 match exists, cutting cold typo
      latency by ~10x while rejecting distant false positives like 'poling' ->
      'profiling' (dist 3).
    """
    wlen = len(word)
    if wlen < 4 or " " in word or not word.isalpha():
        return frozenset(), frozenset()
    d1 = set()
    # 1. Words formed by deleting 1 char from a vocab word == word (vocab has +1 char).
    for cand in del1_map.get(word, ()):
        if cand != word and cand.isalpha():
            d1.add(cand)
    # 2. Delete 1 char from word -> hits exact vocab word (-1 char) or another
    #    1-delete (1 substitution).
    for i in range(wlen):
        sub = word[:i] + word[i + 1:]
        if sub in vocab_set and sub != word and sub.isalpha():
            d1.add(sub)
        for cand in del1_map.get(sub, ()):
            if cand != word and cand not in d1 and cand.isalpha():
                if _osa_distance_le(word, cand, 1) == 1:
                    d1.add(cand)
    # 3. Adjacent transpositions (cost 1).
    for i in range(wlen - 1):
        if word[i] != word[i + 1]:
            swapped = word[:i] + word[i + 1] + word[i] + word[i + 2:]
            if swapped in vocab_set and swapped.isalpha():
                d1.add(swapped)

    if d1 or wlen < 6:
        return frozenset(d1), frozenset()

    d2 = set()
    wmask = _char_mask(word)
    popcount = _POPCOUNT
    for clen in range(max(4, wlen - 2), wlen + 3):
        for cand, cmask in vocab_by_len.get(clen, ()):
            if cand == word:
                continue
            if popcount(wmask & ~cmask) > 2 or popcount(cmask & ~wmask) > 2:
                continue
            dist = _osa_distance_le(word, cand, 2)
            if dist == 2:
                if wlen == 6 and clen < 6:
                    continue
                d2.add(cand)
    return frozenset(), frozenset(d2)


@functools.lru_cache(maxsize=512)
def _fuzzy_set_cached(word, vocabulary, cutoff):
    wlen = len(word)
    max_d = 1 if wlen <= 5 else 2
    wmask = _char_mask(word)
    popcount = _POPCOUNT
    close = set()
    for cand in vocabulary:
        if not cand.isalpha():
            continue
        clen = len(cand)
        if abs(clen - wlen) > max_d:
            continue
        cmask = _char_mask(cand)
        if popcount(wmask & ~cmask) > max_d or popcount(cmask & ~wmask) > max_d:
            continue
        dist = _osa_distance_le(word, cand, max_d)
        if dist <= max_d:
            if max_d == 2 and dist == 2 and wlen == 6 and clen < 6:
                continue
            close.add(cand)
    return frozenset(close)


def _fuzzy_set(word, vocabulary, cutoff=0.8):
    """Every word in `vocabulary` spelt close to `word`.

    Words under four letters, containing digits, or multi-word phrases are left
    to the exact and acronym tiers; a one-letter slip in "rt", "iv", or "l350"
    is a different token, not a typo.
    """
    if len(word) < 4 or " " in word or not word.isalpha():
        return frozenset()
    if isinstance(vocabulary, frozenset):
        return _fuzzy_set_cached(word, vocabulary, cutoff)
    return _fuzzy_set_cached(word, frozenset(vocabulary), cutoff)


class _IndexMeta:
    """Pre-built inverted, prefix, and lazy typo-deletion indices."""

    __slots__ = (
        'length', 'public', 'word_to_title', 'word_to_name', 'word_to_inst',
        'word_to_text', 'sorted_vocab', 'vocab_set', '_del1_map', '_vocab_by_len',
        'title_first_char', 'query_cache', 'substr_cache', 'fuzzy_cache',
    )

    def __init__(self, index):
        self.length = len(index)
        self.public = [
            {k: v for k, v in entry.items() if not k.startswith('_')}
            for entry in index
        ]
        w_title = {}
        w_name = {}
        w_inst = {}
        w_text = {}
        first_char = {}

        for idx, entry in enumerate(index):
            for w in entry['_title_words']:
                w_title.setdefault(w, set()).add(idx)
            for w in entry['_name_words']:
                w_name.setdefault(w, set()).add(idx)
            for w in entry['_inst_words']:
                w_inst.setdefault(w, set()).add(idx)
            for w in entry['_text_words']:
                w_text.setdefault(w, set()).add(idx)
            seen_ch = {tok[0] for tok in entry['_label_tokens'] if tok}
            seen_ch.update(tok[0] for tok in entry['_shown_tokens'] if tok)
            for ch in seen_ch:
                first_char.setdefault(ch, []).append(idx)

        self.word_to_title = {w: frozenset(s) for w, s in w_title.items()}
        self.word_to_name = {w: frozenset(s) for w, s in w_name.items()}
        self.word_to_inst = {w: frozenset(s) for w, s in w_inst.items()}
        self.word_to_text = {w: frozenset(s) for w, s in w_text.items()}
        self.title_first_char = {ch: tuple(lst) for ch, lst in first_char.items()}

        vocab = frozenset(w_text)
        self.vocab_set = vocab
        self.sorted_vocab = tuple(sorted(vocab))
        self._del1_map = None
        self._vocab_by_len = None

        self.query_cache = {}
        self.substr_cache = {}
        self.fuzzy_cache = {}

    def _ensure_fuzzy_tables(self):
        if self._del1_map is not None:
            return
        del1 = {}
        by_len = {}
        for w in self.sorted_vocab:
            wl = len(w)
            if wl < 4 or not w.isalpha():
                continue
            by_len.setdefault(wl, []).append((w, _char_mask(w)))
            for i in range(wl):
                sub = w[:i] + w[i + 1:]
                del1.setdefault(sub, []).append(w)
        self._del1_map = {k: tuple(v) for k, v in del1.items()}
        self._vocab_by_len = {k: tuple(v) for k, v in by_len.items()}

    def prefix_words(self, prefix):
        sv = self.sorted_vocab
        i = bisect.bisect_left(sv, prefix)
        n = len(sv)
        out = []
        while i < n and sv[i].startswith(prefix):
            out.append(sv[i])
            i += 1
        return out

    def substring_words(self, sub):
        cached = self.substr_cache.get(sub)
        if cached is not None:
            return cached
        res = tuple(w for w in self.sorted_vocab if sub in w and not w.startswith(sub))
        if len(self.substr_cache) > 512:
            self.substr_cache.clear()
        self.substr_cache[sub] = res
        return res

    def fuzzy_words(self, word):
        cached = self.fuzzy_cache.get(word)
        if cached is not None:
            return cached
        self._ensure_fuzzy_tables()
        res = _fuzzy_candidates(word, self.vocab_set, self._del1_map, self._vocab_by_len)
        if len(self.fuzzy_cache) > 512:
            self.fuzzy_cache.clear()
        self.fuzzy_cache[word] = res
        return res


_INDEX_META_CACHE = []  # [(index_obj, _IndexMeta), ...], capped at 6


def _meta_for_index(index):
    n = len(index)
    for cached_idx, meta in _INDEX_META_CACHE:
        if cached_idx is index and meta.length == n:
            return meta
    meta = _IndexMeta(index)
    _INDEX_META_CACHE.append((index, meta))
    if len(_INDEX_META_CACHE) > 6:
        _INDEX_META_CACHE.pop(0)
    return meta


def _vocab_for_index(index):
    return _meta_for_index(index).vocab_set


def build_search_index(catalog, quick_catalog, script_paths,
                       utility_tools=None, settings_tools=None):
    """One searchable record per launchable program.

    catalog       -- launcher v2 CATALOG (the Advanced Options cards)
    quick_catalog -- launcher v2 QUICK_CATALOG (carries the plain-language
                     descriptions, which are searched too)
    script_paths  -- PICALauncherApp.SCRIPT_PATHS (key -> file)
    utility_tools -- UTILITY_TOOLS, or None to leave the utilities out
    settings_tools -- SETTINGS_TOOLS, or None to leave the settings dialogs
                     out; their records carry 'setting': True

    Each record: key, label, category, family, instruments, experimental,
    snippet, and the pre-computed lower-case fields the scorer reads.
    """
    # Every description Quick Select has for a script key, so a search for
    # "butterfly" lands on the C-V module even though no card says it.
    quick_text = {}
    for qcat in quick_catalog:
        qcat_name = qcat['category']
        for mod in qcat['modules']:
            mod_name, mod_desc = mod['name'], mod['desc']
            for proto in mod['protocols']:
                quick_text.setdefault(proto['key'], []).extend(
                    (qcat_name, mod_name, mod_desc, proto['label'], proto['desc'])
                )

    index = []
    seen = set()

    def add(label, key, category, family, cat_instruments, group,
            experimental=False, setting=False):
        if key in seen:
            return
        seen.add(key)
        info = MODULE_INFO.get(key) or SETTINGS_INFO.get(key) or {
            'what': "", 'instruments': "", 'inputs': ""
        }
        raw_path = script_paths.get(key, "") or ""
        script = raw_path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] if raw_path else ""
        shown = display_name(key, label, family)
        inst_str = info['instruments'] or cat_instruments

        # Edition metadata (controller shorthand & temperature role) derived
        # without re-parsing instrument_names().
        inames = instrument_names(key)
        ctrl = ""
        for n in inames:
            if n.startswith("Lakeshore 350 + 340"):
                ctrl = 'L350+L340'
                break
            if n.startswith("Lakeshore 350 / 340"):
                ctrl = 'L350/L340'
                break
            if n.startswith("Lakeshore 350"):
                ctrl = 'L350'
                break
            if n.startswith("Lakeshore 340"):
                ctrl = 'L340'
                break
            if n.startswith(("Cryo-con 34", "Cryocon 34")):
                ctrl = 'CC34'
                break
        role_tags = []
        if key in CCR_EDITIONS:
            role_tags.append("CCR")
            variant = CCR_EDITIONS[key][1]
            role_tags.append("ccr " + CCR_VARIANT_WORDS.get(variant, variant))
        elif family in ('sensing', 'control', 'master') and category != "Diagnostic Tools":
            if ctrl or _ROLE_TAG_RE.search(label):
                role_tags.append(MODE_TAGS[family])
        if ctrl:
            role_tags.append(CONTROLLER_TEXT.get(ctrl, ""))
            if "L350" in ctrl:
                role_tags.append("ls350 l350")
            if "L340" in ctrl:
                role_tags.append("ls340 l340")
            if ctrl == "CC34":
                role_tags.append("cc34 cryocon")

        # Normalize each distinct segment once and join, avoiding repeated
        # regex passes over overlapping strings.
        shown_n = _norm(shown)
        label_n = _norm(label)
        title = f"{shown_n} {label_n}".strip()
        extra_name_n = _norm(f"{category} {key} {script}")
        name = f"{title} {extra_name_n}".strip()
        inst = _norm(inst_str)

        extra_text_parts = [group, info['what'], info['inputs'], info.get('note', "")]
        if role_tags:
            extra_text_parts.extend(role_tags)
        q_extra = quick_text.get(key)
        if q_extra:
            extra_text_parts.extend(q_extra)
        if family:
            extra_text_parts.append({'control': "T Control",
                                     'sensing': "T Sensing",
                                     'master': "Master Sequence"}[family])
        if experimental:
            extra_text_parts.append("experimental")
        extra_text_n = _norm(" ".join(extra_text_parts))
        text = " ".join(p for p in (name, inst, extra_text_n) if p)

        label_toks = tuple(label_n.split())
        shown_toks = tuple(shown_n.split())
        title_words = frozenset(w for w in title.split() if len(w) >= 2)
        name_words = title_words | frozenset(w for w in extra_name_n.split() if len(w) >= 2)
        inst_words = frozenset(w for w in inst.split() if len(w) >= 2)
        text_words = name_words | inst_words | frozenset(
            w for w in extra_text_n.split() if len(w) >= 2
        )

        index.append({
            'key': key,
            'label': label,
            'name': shown,
            'category': category,
            'family': family,
            'group': group,
            'instruments': inst_str,
            'experimental': experimental,
            'setting': setting,
            'snippet': info['what'],
            'script': script,
            '_title': title,
            '_title_padded': f" {title} ",
            '_title_words': title_words,
            '_name': name,
            '_name_padded': f" {name} ",
            '_name_squashed': name.replace(" ", ""),
            '_name_words': name_words,
            '_inst': inst,
            '_inst_padded': f" {inst} ",
            '_inst_words': inst_words,
            '_text': text,
            '_text_padded': f" {text} ",
            '_text_words': text_words,
            '_label_squashed': "".join(label_toks),
            '_shown_squashed': "".join(shown_toks),
            '_label_tokens': label_toks,
            '_shown_tokens': shown_toks,
        })

    for cat in catalog:
        cat_name = cat['category']
        cat_inst = cat['instruments']
        cat_exp = bool(cat.get('experimental'))
        for label, key, family in cat['modules']:
            add(label, key, cat_name, family, cat_inst, "Modules", cat_exp)
    for label, key, group in (utility_tools or []):
        add(label, key, "PICA Utils · " + group, None, "", "Utilities")
    for label, key in (settings_tools or []):
        add(label, key, "Settings", None, "", "Settings", setting=True)

    return index


def _preprocess_query(query):
    """Normalize physics & lab shorthand before splitting into search words."""
    q = _clean_lower(query)
    if not q.strip():
        return ""
    q = _PAIR_VS_HYPHEN_RE.sub(r"\1\2", q)
    q = _FUNC_PAIR_RE.sub(r"\1\2", q)
    q = _WIRE_RE.sub(r"\1\2", q)
    q = _READS_T_RE.sub("tsensing", q)
    q = _CONTROLS_T_RE.sub("tcontrol", q)
    q = _T_ROLE_RE.sub(r"t\1", q)
    q = _SPACE_PAIR_RE.sub(lambda m: "".join(m.group(1).split()), q)
    q = _CRYOCON_RE.sub("cryocon", q)
    return q


def _expand_query(query):
    """Query words plus their weighted aliases: [[(alt, weight), ...], ...]."""
    q = _preprocess_query(query)
    if not q:
        return []
    words = _words(q)
    if not words:
        # When every token so far is a single character (e.g. "w", "k 2",
        # "r v", "2 w"), score each as a prefix term so typing never flashes
        # "No module matches that" before the second character lands.
        raw = _WORD_RE.findall(_clean_lower(q))
        if raw:
            return [[(tok, 1.0)] for tok in raw]
        return []
    terms = []
    for word in words:
        alts = [(word, 1.0)]
        seen = {word}
        for alias in SEARCH_ALIASES.get(word, ()):
            normed = _norm(alias)
            if normed and normed not in seen:
                seen.add(normed)
                weight = 0.85 if (word, normed) in _BROAD_ALIASES else 0.97
                alts.append((normed, weight))
        terms.append(alts)
    return terms


def _score_term_candidates(alts, index, meta, allowed=None):
    """Return {entry_idx: best_score} for one query term using inverted indices."""
    scores = {}
    w_title = meta.word_to_title
    w_name = meta.word_to_name
    w_inst = meta.word_to_inst
    w_text = meta.word_to_text

    def bump(idx, val):
        if allowed is not None and idx not in allowed:
            return
        prev = scores.get(idx)
        if prev is None or val > prev:
            scores[idx] = val

    for word, weight in alts:
        if " " in word:
            # Multi-word phrase (e.g. "lakeshore 350", "r vs t", "t control").
            # Intersect posting lists for tokens of length >= 2 to prune fast.
            parts = [p for p in word.split() if len(p) >= 2]
            cands = None
            for p in parts:
                ps = w_text.get(p)
                if not ps:
                    cands = ()
                    break
                cands = ps if cands is None else (cands & ps)
                if not cands:
                    break
            if cands is None:
                cands = allowed if allowed is not None else range(len(index))
            elif allowed is not None:
                cands = cands & allowed
            padded = f" {word} "
            for idx in cands:
                e = index[idx]
                if padded in e['_title_padded']:
                    bump(idx, 120.0 * weight)
                elif padded in e['_name_padded']:
                    bump(idx, 95.0 * weight)
                elif padded in e['_inst_padded']:
                    bump(idx, 78.0 * weight)
                elif padded in e['_text_padded']:
                    bump(idx, 62.0 * weight)
            continue

        wlen = len(word)

        # Single-character prefix term ("w", "2", "k 2", "r v", "2 w"): match
        # word starts in module titles/labels or instrument names, preferring a
        # leading token match. When already narrowed by an earlier term
        # (allowed is not None), also allow body-text word starts at lower
        # weight so mid-typing queries like "2 w" ("2 wire") never flash empty.
        if wlen == 1:
            scan = allowed if allowed is not None else range(len(index))
            for idx in scan:
                e = index[idx]
                shown_toks = e['_shown_tokens']
                label_toks = e['_label_tokens']
                if ((shown_toks and shown_toks[0].startswith(word))
                        or (label_toks and label_toks[0].startswith(word))):
                    bump(idx, 85.0 * weight)
                elif (any(t.startswith(word) for t in shown_toks)
                      or any(t.startswith(word) for t in label_toks)):
                    bump(idx, 70.0 * weight)
                elif any(w.startswith(word) for w in e['_inst_words']):
                    bump(idx, 55.0 * weight)
                elif allowed is not None and any(
                        w.startswith(word) for w in e['_text_words']):
                    bump(idx, 35.0 * weight)
            if not scores:
                for vw in meta.prefix_words(word):
                    for idx in w_text.get(vw, ()):
                        bump(idx, 35.0 * weight)
            continue

        # 1. Exact whole-word hits via O(1) inverted-index lookups.
        exact_hits = w_text.get(word)
        if exact_hits:
            t_set = w_title.get(word, ())
            n_set = w_name.get(word, ())
            i_set = w_inst.get(word, ())
            for idx in exact_hits:
                if allowed is not None and idx not in allowed:
                    continue
                if idx in t_set:
                    bump(idx, 120.0 * weight)
                elif idx in n_set:
                    bump(idx, 95.0 * weight)
                elif idx in i_set:
                    bump(idx, 78.0 * weight)
                else:
                    bump(idx, 62.0 * weight)

        # 2. Word-prefix hits via O(log V) sorted-vocab scan.
        #    Skip prefix expansion for exact 2-letter domain shorthands
        #    ("mh" must not match "mhz", "pe" must not match "per").
        pref_words = () if word in _EXACT_TWO_LETTER else meta.prefix_words(word)
        title_pref_score = (75.0 if wlen == 2 else 105.0) * weight
        name_pref_score = (70.0 if wlen == 2 else 88.0) * weight
        inst_pref_score = (60.0 if wlen == 2 else 70.0) * weight
        text_pref_score = (40.0 if wlen == 2 else 54.0) * weight
        has_prefix_match = bool(exact_hits)
        for vw in pref_words:
            if vw == word:
                continue
            has_prefix_match = True
            t_set = w_title.get(vw, ())
            n_set = w_name.get(vw, ())
            i_set = w_inst.get(vw, ())
            for idx in w_text.get(vw, ()):
                if allowed is not None and idx not in allowed:
                    continue
                if idx in t_set:
                    bump(idx, title_pref_score)
                elif idx in n_set:
                    bump(idx, name_pref_score)
                elif idx in i_set:
                    bump(idx, inst_pref_score)
                elif wlen >= 3 or not word.isalpha():
                    bump(idx, text_pref_score)

        # 3. Mid-word substring hits (e.g. "2400" inside "k2400", "6517" in "k6517b").
        if wlen >= 3:
            allow_text_mid = wlen >= 4 or word.isdigit()
            for vw in meta.substring_words(word):
                t_set = w_title.get(vw, ())
                n_set = w_name.get(vw, ())
                i_set = w_inst.get(vw, ())
                for idx in w_text.get(vw, ()):
                    if allowed is not None and idx not in allowed:
                        continue
                    if idx in t_set or idx in n_set:
                        bump(idx, 85.0 * weight)
                    elif idx in i_set:
                        bump(idx, 68.0 * weight)
                    elif allow_text_mid:
                        bump(idx, 42.0 * weight)

        # 4. Squashed-name match ("k2400rt" -> "K2400 R-T").
        if wlen >= 3:
            scan = allowed if allowed is not None else range(len(index))
            sq_score = 80.0 * weight
            for idx in scan:
                if scores.get(idx, 0.0) < sq_score and word in index[idx]['_name_squashed']:
                    bump(idx, sq_score)

        # 5. Fuzzy typo match (Damerau-Levenshtein dist 1 and dist 2).
        #    Only run when the word is alphabetic and NOT already an exact or
        #    prefix word in the corpus: avoids false typo noise ("step"->"stop",
        #    "poling"->"profiling") and keeps normal typing blazingly fast.
        if wlen >= 4 and word.isalpha() and not has_prefix_match:
            d1_words, d2_words = meta.fuzzy_words(word)
            for vw in d1_words:
                n_set = w_name.get(vw, ())
                for idx in w_text.get(vw, ()):
                    if allowed is not None and idx not in allowed:
                        continue
                    bump(idx, (58.0 if idx in n_set else 42.0) * weight)
            for vw in d2_words:
                n_set = w_name.get(vw, ())
                for idx in w_text.get(vw, ()):
                    if allowed is not None and idx not in allowed:
                        continue
                    bump(idx, (46.0 if idx in n_set else 34.0) * weight)

        # 6. Word-initial acronym match ("dmrt" -> "Delta Mode R vs. T").
        if wlen >= 3:
            ac_score = 32.0 * weight
            for idx in meta.title_first_char.get(word[0], ()):
                if allowed is not None and idx not in allowed:
                    continue
                if scores.get(idx, 0.0) >= ac_score:
                    continue
                e = index[idx]
                if (_matches_initials(word, e['_label_tokens'])
                        or _matches_initials(word, e['_shown_tokens'])):
                    bump(idx, ac_score)

    # Fallback for 2-letter alphabetic prefixes ("wa" -> "warming",
    # "hy" -> "hysteresis", "fe" -> "ferroelectric", "lo" -> "loop"):
    # only runs when higher tiers found nothing, so existing results are
    # never diluted and normal typing never flashes empty on character 2.
    if not scores:
        for word, weight in alts:
            if (len(word) == 2 and word.isalpha()
                    and word not in _EXACT_TWO_LETTER):
                for vw in meta.prefix_words(word):
                    for idx in w_text.get(vw, ()):
                        bump(idx, 35.0 * weight)

    return scores


def search_modules(index, query, limit=12):
    """Rank the index against a free-text query.

    Returns up to `limit` records (copies of the index entries, plus a
    'score'), best first. An empty or whitespace query returns []. Every
    word of the query must match somewhere in a record for it to appear.
    """
    if not query or not query.strip():
        return []
    meta = _meta_for_index(index)
    cache_key = (query, limit)
    cached = meta.query_cache.get(cache_key)
    if cached is not None:
        # Return fresh shallow copies so callers mutating a result cannot
        # poison the cache.
        return [dict(r) for r in cached]

    terms = _expand_query(query)
    if not terms:
        return []

    # Score each term with progressive candidate pruning (AND semantics).
    totals = None
    for alts in terms:
        allowed = set(totals) if totals is not None else None
        term_scores = _score_term_candidates(alts, index, meta, allowed=allowed)
        if not term_scores:
            totals = {}
            break
        if totals is None:
            totals = term_scores
        else:
            totals = {idx: totals[idx] + sc for idx, sc in term_scores.items()}

    if not totals:
        if len(meta.query_cache) > 256:
            meta.query_cache.clear()
        meta.query_cache[cache_key] = ()
        return []

    # Contiguous multi-word phrase bonus when query words appear in order.
    norm_phrase = _norm(query)
    if " " in norm_phrase:
        padded_phrase = f" {norm_phrase} "
        for idx in totals:
            e = index[idx]
            if padded_phrase in e['_title_padded']:
                totals[idx] += 30.0
            elif padded_phrase in e['_name_padded']:
                totals[idx] += 20.0
            elif padded_phrase in e['_text_padded']:
                totals[idx] += 10.0

    # Rank: highest score first; on exact ties prefer non-experimental
    # (proven hardware) modules, then shorter display names, then original
    # catalogue order (keeping primary L350 editions ahead of L340).
    ranked = sorted(
        totals.items(),
        key=lambda kv: (
            -round(kv[1], 4),
            1 if index[kv[0]]['experimental'] else 0,
            len(index[kv[0]]['name']),
            kv[0],
        ),
    )

    out = []
    pub = meta.public
    for idx, total in ranked[:limit]:
        rec = dict(pub[idx])
        rec['score'] = round(total, 2)
        out.append(rec)

    if len(meta.query_cache) > 256:
        meta.query_cache.clear()
    meta.query_cache[cache_key] = tuple(dict(r) for r in out)
    return out


# -----------------------------------------------------------------------------
#  Measurement rows: one line per measurement, one button per edition
# -----------------------------------------------------------------------------
# Advanced Options lists the same measurement up to five times -- once per
# thermometer (Lakeshore 350 / 340, Cryo-con 34) and per temperature role
# (T Control / T Sensing). The browser folds those editions into one row,
# "R vs. T", carrying a tag that says in words what the edition does with the
# temperature and one button per thermometer. Every button looks the same and
# opens its program on a single click; its text names the controller it opens
# with ("LS350"), or says "Open" when there is none to choose.
#
# The thermometer comes from the program's own 'instruments' line
# (instrument_names), not from its label: "Field Step Freq. Scan (PPMS,
# manual H, T Sensing)" names no controller in its label and opens none.

# Edition role -> the tag shown in front of its buttons. Plain words, not a
# colour alone: from across the bench "Reads T only" is readable where a
# pale-sand stripe is not.
MODE_TAGS = {
    'sensing': "Reads T only",
    'control': "Controls T",
    'master': "Master",
    'ccr': "CCR",
}
MODE_ORDER = ('sensing', 'control', 'master', 'ccr', None)

# The CCR programs drive the Lakeshore 350 and 340 TOGETHER (two heaters, two
# sensor pairs), so they are neither a "Reads T only" nor a "Controls T"
# edition of one controller. Each joins the row of the measurement it is a
# CCR edition of, under its own CCR tag, with a button that says which way
# it runs. Listed by script key, not guessed from the label: a new CCR
# program is added here (a test fails until it is).
CCR_EDITIONS = {
    "Delta Mode R-T (CCR)": ("Delta Mode R vs. T", 'heating'),
    "Delta Mode R-T (T_Sensing, CCR)": ("Delta Mode R vs. T", 'passive'),
    "K6221_2182 R-T (CCR)": ("R vs. T", 'heating'),
    "K6221_2182 R-T (T_Sensing, CCR)": ("R vs. T", 'passive'),
    "K6517B R-T (CCR)": ("R vs. T", 'heating'),
    "K6517B R-T (T_Sensing, CCR)": ("R vs. T", 'passive'),
    "K2400 R-T (CCR)": ("R vs. T", 'heating'),
    "K2400 R-T (T_Sensing, CCR)": ("R vs. T", 'passive'),
    "K2400_2182 R-T (CCR)": ("R vs. T", 'heating'),
    "K2400_2182 R-T (T_Sensing, CCR)": ("R vs. T", 'passive'),
    "LCR Temp. Scan (CCR)": ("Dielectric Temp. Scan", 'heating'),
    "LCR Temp. Scan (T_Sensing, CCR)": ("Dielectric Temp. Scan", 'passive'),
    "Alpha-AN Temp. Scan (CCR)": ("Dielectric Temp. Scan", 'heating'),
    "Alpha-AN Temp. Scan (T_Sensing, CCR)": ("Dielectric Temp. Scan", 'passive'),
    "LCR Temp. Step Freq. Scan (CCR)": ("Temp. Step Freq. Scan", 'heating'),
    "Alpha-AN Temp. Step Freq. Scan (CCR)": ("Temp. Step Freq. Scan", 'heating'),
    "Lakeshore CCR Temp Control": ("Temperature Ramp", 'heating'),
    "Lakeshore CCR Temp Monitor": ("Temperature Monitor", 'passive'),
}
# 'passive' = no heater: the same program logs a CCR cooldown or a natural
# warm-up, so it is not called "Cooling" (issue #53). The filter box still
# finds it under "cooling" and "warming" (CCR_VARIANT_WORDS).
CCR_BUTTON_TEXT = {'heating': "Heating ↑", 'passive': "Passive"}
CCR_VARIANT_WORDS = {'heating': "heating", 'passive': "passive cooling warming"}
_VARIANT_ORDER = (None, 'heating', 'passive')

# Controller id -> button text. Two controllers at once (the CCR pair) and
# either-of-two (the curve loader) are editions of their own.
CONTROLLER_TEXT = {
    'L350': "LS350",
    'L340': "LS340",
    'CC34': "CC34",
    'L350+L340': "LS350+340",      # both at once (the CCR pair)
    'L350/L340': "LS350/340",      # either one
}
CONTROLLER_NAMES = {
    'L350': "Lakeshore 350",
    'L340': "Lakeshore 340",
    'CC34': "Cryo-con 34",
    'L350+L340': "Lakeshore 350 + 340",
    'L350/L340': "Lakeshore 350 or 340",
}
CONTROLLER_ORDER = ('L350', 'L340', 'L350+L340', 'L350/L340', 'CC34', None)
# The single controllers the filter chips offer; a pair edition passes the
# filter for either of its two.
FILTER_CONTROLLERS = ('L350', 'L340', 'CC34')

_ROLE_WORDS = re.compile(r"^(T Control|T Sensing)$")
_BRACKET_RE = re.compile(r"^(.*?)\s*\((.*)\)\s*$")
_STRIP_THERMO_RE = re.compile(r"\s*\+?\s*" + _LABEL_THERMOMETER + r"\s*\+?\s*")
_MULTI_SPACE_RE = re.compile(r"\s+")
_ROLE_TAG_RE = re.compile(r"\bT (Control|Sensing)\b")
_MODE_RANK = {m: i for i, m in enumerate(MODE_ORDER)}
_CONTROLLER_RANK = {c: i for i, c in enumerate(CONTROLLER_ORDER)}
_VARIANT_RANK = {v: i for i, v in enumerate(_VARIANT_ORDER)}


def edition_controller(key):
    """The temperature controller a program opens, as a CONTROLLER_TEXT id.

    None for a program that opens no controller.
    """
    for name in instrument_names(key):
        if name.startswith("Lakeshore 350 + 340"):
            return 'L350+L340'
        if name.startswith("Lakeshore 350 / 340"):
            return 'L350/L340'
        if name.startswith("Lakeshore 350"):
            return 'L350'
        if name.startswith("Lakeshore 340"):
            return 'L340'
        if name.startswith(("Cryo-con 34", "Cryocon 34")):
            return 'CC34'
    return None


def measurement_name(label):
    """A label without its edition: 'R vs. T (T Sensing, L340)' -> 'R vs. T'.

    Drops the role words and the thermometer; whatever else the brackets say
    stays ('CCR Heating (L350 dual heater + L340)' -> 'CCR Heating (dual
    heater)').
    """
    label = label.rstrip("…").strip()
    m = _BRACKET_RE.match(label)
    if not m:
        return label
    head, inner = m.group(1), m.group(2)
    keep = []
    for part in (p.strip() for p in inner.split(",")):
        if _ROLE_WORDS.match(part):
            continue
        part = _STRIP_THERMO_RE.sub(" ", part)
        part = _MULTI_SPACE_RE.sub(" ", part).strip(" +,/")
        if part:
            keep.append(part)
    return f"{head} ({', '.join(keep)})" if keep else head


def edition_of(label, key, family, category=""):
    """One launchable program as an edition of a measurement row.

    Returns a dict: label, key, family, 'measurement' (the row it belongs
    to), 'mode' (a MODE_TAGS key or None) and 'controller' (a CONTROLLER_TEXT
    id or None). A program carries a role tag only when it has a temperature
    role -- it opens a controller or says T Control / T Sensing -- so the
    function generator (family 'control') and the read-only diagnostics
    (family 'sensing') carry none.
    """
    controller = edition_controller(key)
    if key in CCR_EDITIONS:
        measurement, variant = CCR_EDITIONS[key]
        return {'label': label, 'key': key, 'family': family,
                'measurement': measurement, 'mode': 'ccr',
                'controller': controller, 'variant': variant}
    has_role = bool(controller) or bool(_ROLE_TAG_RE.search(label))
    mode = family if (has_role and family in ('sensing', 'control', 'master')
                      and category != "Diagnostic Tools") else None
    return {'label': label, 'key': key, 'family': family,
            'measurement': measurement_name(label),
            'mode': mode, 'controller': controller, 'variant': None}


def measurement_rows(category):
    """A CATALOG category as rows: [{'name': ..., 'editions': [...]}, ...].

    Rows keep the catalogue's order (a row sits where its first edition
    was); editions inside a row are ordered by role, then controller.
    Settings rows (category['settings']) come last, one edition each, with
    'setting': True.
    """
    rows, by_name = [], {}
    cat_name = category.get('category', "")
    for label, key, family in category['modules']:
        ed = edition_of(label, key, family, cat_name)
        row = by_name.get(ed['measurement'])
        if row is None:
            row = {'name': ed['measurement'], 'editions': []}
            by_name[ed['measurement']] = row
            rows.append(row)
        row['editions'].append(ed)
    for row in rows:
        row['editions'].sort(key=lambda e: (_MODE_RANK[e['mode']],
                                            _CONTROLLER_RANK[e['controller']],
                                            _VARIANT_RANK[e['variant']]))
    for label, key in category.get('settings', []):
        rows.append({'name': label, 'editions': [
            {'label': label, 'key': key, 'family': None, 'measurement': label,
             'mode': None, 'controller': None, 'variant': None,
             'setting': True}]})
    return rows


def edition_groups(editions):
    """Editions of one row, grouped by role: [(mode, [editions]), ...]."""
    out = []
    for mode in MODE_ORDER:
        eds = [e for e in editions if e['mode'] == mode]
        if eds:
            out.append((mode, eds))
    return out


def edition_button_text(edition):
    """'LS350', 'CC34' ... 'Heating ↑' for a CCR edition, or 'Open' for a
    program with no controller."""
    if edition.get('variant'):
        return CCR_BUTTON_TEXT[edition['variant']]
    return CONTROLLER_TEXT.get(edition['controller'], "Open")


def edition_column(edition):
    """The grid column an edition sits in: (mode, controller, variant)."""
    return (edition['mode'], edition['controller'], edition.get('variant'))


def grid_columns(rows):
    """The (mode, controller, variant) columns a category's grid needs, in
    order.

    Only combinations some edition has: a category with no Cryo-con edition
    gets no Cryo-con column.
    """
    present = {edition_column(e) for r in rows for e in r['editions']}
    order = [(None, None, None)] + [(m, c, v) for m in MODE_ORDER
                                    for c in CONTROLLER_ORDER
                                    for v in _VARIANT_ORDER]
    return [col for col in dict.fromkeys(order) if col in present]


# "I want to measure": the browser's plain-language chips. A category name
# (its start, so the range in brackets does not matter) -> one kind.
MEASURE_KINDS = (
    ('resistance', "Resistance"),
    ('dielectric', "Dielectric"),
    ('pyro', "Pyroelectric"),
    ('temperature', "Temperature only"),
    ('logging', "Logging & sources"),
    ('diagnostics', "Diagnostics"),
)
_KIND_OF_CATEGORY = (
    ("Delta Mode", 'resistance'), ("Ultra-Low Resistance", 'resistance'),
    ("Low Resistance", 'resistance'), ("Mid Resistance", 'resistance'),
    ("High Resistance", 'resistance'), ("Lock-in Amplifier", 'resistance'),
    ("AC Transport", 'resistance'),
    ("Impedance Spectroscopy", 'dielectric'),
    ("Broadband Dielectric", 'dielectric'),
    ("Pyroelectric", 'pyro'),
    ("Temperature Utilities", 'temperature'),
    ("Bench Multimeter", 'logging'), ("Vacuum Gauge", 'logging'),
    ("Signal Generation", 'logging'),
    ("Diagnostic Tools", 'diagnostics'),
)


def measure_kind(category):
    """The MEASURE_KINDS id of a CATALOG category, or None if unlisted."""
    name = category.get('category', "")
    for prefix, kind in _KIND_OF_CATEGORY:
        if name.startswith(prefix):
            return kind
    return None


def edition_text(category, edition):
    """Everything the browser's filter box matches against, lower case."""
    info = MODULE_INFO.get(edition['key'], {})
    ctrl = edition['controller'] or ""
    words = [edition['label'], edition['key'], edition['measurement'],
             category.get('category', ""), category.get('type', ""),
             category.get('instruments', ""), info.get('what', ""),
             MODE_TAGS.get(edition['mode'], ""),
             CONTROLLER_TEXT.get(ctrl, ""), CONTROLLER_NAMES.get(ctrl, ""),
             ("ls350 l350 lakeshore" if "L350" in ctrl else ""),
             ("ls340 l340 lakeshore" if "L340" in ctrl else ""),
             ("cc34 cryocon cryo-con" if ctrl == "CC34" else ""),
             ("ccr closed cycle "
              + CCR_VARIANT_WORDS.get(edition.get('variant'), "")
              if edition['mode'] == 'ccr' else ""),
             ("experimental" if category.get('experimental') else "")]
    return " ".join(words).lower()


def edition_passes(category, edition, words=(), controllers=(), modes=(),
                   no_controller=False, hide_experimental=False, text=None,
                   kinds=(), rig_keys=None):
    """True when an edition passes the browser's filters.

    words: every word must appear in edition_text (AND). controllers: the
    edition must open one of these (a pair edition counts for both of its
    controllers); no_controller adds 'opens none'. modes: MODE_TAGS keys.
    kinds: MEASURE_KINDS ids (the category's kind must be one of them).
    rig_keys: when given, the set of keys that run on the chosen rig.
    An empty controller / mode / kind choice means "any".
    """
    if hide_experimental and category.get('experimental'):
        return False
    if kinds and measure_kind(category) not in kinds:
        return False
    if rig_keys is not None and edition['key'] not in rig_keys:
        return False
    if controllers or no_controller:
        ctrl = edition['controller']
        ok = (no_controller and ctrl is None) or any(
            c in (ctrl or "") for c in controllers)
        if not ok:
            return False
    if modes and edition['mode'] not in modes:
        return False
    if words:
        hay = text if text is not None else edition_text(category, edition)
        if not all(w in hay for w in words):
            return False
    return True
