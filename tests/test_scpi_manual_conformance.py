"""Manual-backed SCPI & instrument command conformance test suite.

Statically extracts every SCPI / instrument command sent over VISA, GPIB, or
serial transport across ``pica/`` — including commands stored in local
variables, module/class constants, lookup tables, ``for`` loops, list
comprehensions, conditional expressions, string concatenations, and helper
wrappers — attributes each call site to its target instrument, and verifies
that every command exists in that instrument's official published manual.

Scope & Known Limits
--------------------
* Scans all instrument modules under ``pica/`` (Keithley, Lake Shore, Cryo-Con,
  Keysight, Novocontrol, SRS SR830, Tektronix AFG3022B, Pfeiffer TPG 361),
  plus top-level ``pica/main_v2.py``, VISA/GPIB utilities under ``pica/utils/``
  (excluding free-form user-typed console text boxes in ``SCPI_Console_GUI.py``
  and ``GPIB_Lifeline_CLI.py``). ``pica/staging/`` is each PC's own git-ignored
  scratch area, so it is not scanned.
* Pure UI/data/metadata modules without instrument I/O (plotters, stitchers,
  ``module_info.py``, ``api_maps/``, ``PPMS/`` offline estimators) are skipped.
* 33 modules also import third-party ``pymeasure`` drivers whose internal SCPI
  strings live inside the installed ``pymeasure`` package rather than ``pica/``;
  those external library internals are outside this static AST audit.

Official Manual Citations
-------------------------
All citations reference official published manuals (manufacturer, title,
document/part number, revision/edition, date, section/table, and printed page
numbers) rather than local filenames.

Explicit Non-Manual Exception Tables
------------------------------------
1. ``K6221_PENDING_BENCH_EXCEPTIONS`` — Keithley 6221 items waiting for a check
   on live hardware. Empty now: the last one, the 2182A passthrough quoting in
   ``IV_K6221_DC_Sweep_GUI.py``, follows the manuals.
   (``SOUR:DELT:PROT``, sent only by the deliberate compliance diagnostic steps
   in ``Diagnostics_K6221_Compliance_GUI.py``, is not in either table. It is
   allowed by ``allowed_diag_k6221_prot`` in
   ``test_command_tables_and_dispatchers_conform_to_manual``.)
2. ``BENCH_QUIRK_AND_DIAGNOSTIC_EXCEPTIONS`` — commands explicitly documented
   in the codebase as either lab-verified firmware quirks absent from the
   printed manual (Cryo-Con 34 ``HEATER:OUTPWR?``), intentional read-only
   ``UNDOC``/syntax diagnostic probes, or Novocontrol Alpha-A commands tagged
   as unverified against the proprietary Alpha-A manual (``ZTSTAT?``, ``MBK``,
   ``ZCONSPL=0``, ``DCV=``, ``DCE=``, ``RSTH``).

Any unresolved instrument I/O call or any command outside the manual grammars
and these two exact, non-stale exception tables fails the test suite.
"""

from __future__ import annotations

import ast
import functools
import glob
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PICA_DIR = os.path.join(REPO_ROOT, "pica")

# ---------------------------------------------------------------------------
# AST extraction configuration (wrappers & receiver filters)
# ---------------------------------------------------------------------------

# Call names whose 1st positional argument (args[0]) is an instrument command
POS0_CALL_NAMES = frozenset({
    "write",
    "query",
    "query_ascii_values",
    "query_floats",
    "ask_block",
    "_write",
    "_query",
    "_send",
    "_cmd",
    "_send_cmd",
    "write_cmd",
    "send_cmd",
    "write_and_check",
    "_write_checked",
    "_query_checked",
    "write_raw",
    "_safe_write",
    "_safe_query",
    "_visa_write",
    "_visa_query",
    "_write_cmd",
    "_query_cmd",
    "_k6221_write",
    "_lakeshore_write",
    "_lakeshore_query",
    "_fields",
    "_exec",
    "_exec_tolerant",
    "_ls_write",
    "_ls_query",
    "_q",
    "_w",
    "query_fn",
    "_ser_write",
    "ser_write",
    "ser_query",
    "_ser_query",
    "query_mnemonic",
    "auto_function",
})

# 2-arg wrapper names where args[0] is an instrument/session and args[1] is the command
POS1_CALL_NAMES = frozenset({
    "_k6221_query",
    "exec_cmd",
    "exec_tolerant",
    "safe_query",
    "_gauge_query",
})

# Receivers that write to files, logs, streams, or UI widgets — never VISA
FILE_RECEIVERS = frozenset({
    "f", "fh", "file", "fp", "out", "outfile", "csv_file", "dat_file",
    "log_file", "log_fh", "handle", "writer", "w", "buf", "sio", "bio",
    "stream", "sys", "sys.stdout", "sys.stderr", "stdout", "stderr", "stdin",
    "proc", "proc.stdin", "txt", "text", "console", "log", "tee", "sf",
    "temp_file", "tmp", "dest", "dst", "orig", "original", "target",
    "real_stdout", "real_stderr", "output_file", "header_file", "meta_file",
    "json_file", "f_out", "f_in", "f_dat", "f_csv", "f_meta", "f_handle",
    "fp_out", "f_log", "log_fp", "data_fp", "csv_fp", "report", "f_rep",
    "os", "diag", "self.diag", "run.diag", "run.main", "run.summary",
    "self.files", "self.file", "self.log_file", "self._log_file",
    "self.data_file", "self.data_file_handle", "self._file", "self._fh",
    "self._csv_file", "self.csv_file", "self._out", "self.out_file",
    "self.fh", "self._csv_fh", "self._dat_fh", "self._data_fh",
    "self.dat_file", "self._meta_fh", "self.meta_file", "self._raw_fh",
    "self.console", "self.text", "self.log_text", "self._console",
    "self._log_fh", "self._log_stream", "self._tee", "self._stdout",
    "self._stderr", "self._orig", "self._stream", "self._orig_stdout",
    "self._orig_stderr", "self.orig_stdout", "self.orig_stderr", "_orig",
    "self._orig_out", "self._orig_err", "self.data_fh", "self.csv_fh",
    "self.raw_file", "self.summary_file", "self._summary_fh", "self._tmp_fh",
    "self._log", "self._err", "self.err_stream", "self.out_stream",
    "self._stdout_orig", "self._stderr_orig", "self.original_stdout",
    "self.original_stderr", "self.stream", "self.target", "self.stdout",
    "self.backup_stdout", "self.backup_stderr", "self.report",
})

# Non-VISA helper methods that happen to share a wrapper name like `_write`
NON_VISA_METHOD_CALLS = frozenset({
    ("CurveViewerGUI", "_export_crv", "_write"),
    ("CurveViewerGUI", "_export_340", "_write"),
    ("CurveViewerGUI", "_export_curve_csv", "_write"),
    ("CurveViewerGUI", "_export_catalogue_csv", "_write"),
    ("CryoconStopTest", "_run", "_write"),
    ("EnduranceWorker", "protocol", "write_raw"),
    ("EnduranceWorker", "pulse_leg", "write_raw"),
    ("EnduranceWorker", "sweep_leg", "write_raw"),
    ("Tee", "write", "write"),
})

# Table-backed dispatchers whose runtime command argument is resolved via
# dedicated table conformance tests (only skipped when unresolved — never
# swallows hardcoded literal calls inside these methods).
VERIFIED_TABLE_DISPATCHERS = frozenset({
    ("pica/keithley/delta_mode/Diagnostics_K6221_Compliance_GUI.py", "ComplianceDiagnosticRunner", "execute_step"),
    # Every command it can send is checked by test_the_cryocon_settings_test_commands_conform
    ("pica/cryocon/Diagnostics_CC34_GUI.py", "CryoconSettingsTest", "_run"),
    ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py", "Cryocon34_Backend", "get_heater_output"),
    ("pica/keysight/Temprature_Scan_Passive_CC34_E4980A_GUI.py", "Cryocon34_Backend", "get_heater_output"),
    ("pica/novocontrol/Temprature_Scan_Passive_CC34_AlphaAN_GUI.py", "Cryocon34_Backend", "get_heater_output"),
    ("pica/lockin/sr830/Comms_SR830_GUI.py", "SR830Backend", "apply_setting"),
    ("pica/lockin/sr830/Comms_SR830_GUI.py", "SR830CommsGUI", "_set_numeric"),
    ("pica/lockin/sr830/Comms_SR830_GUI.py", "SR830CommsGUI", "_set_enum"),
    ("pica/lockin/sr830/Instrument_Control/Comms_SR830_Instrument_Control.py", "SR830Backend", "apply_setting"),
})

# Dynamic placeholder emitted by the AST extractor for runtime values
ARG = r"\{ARG\}"
NUM = rf"(?:[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|{ARG})"
BOOL_SCPI = rf"(?:0|1|ON|OFF|{ARG})"
BOOL_NUM = rf"(?:0|1|{ARG})"
CH_AB = rf"(?:[AB]|{ARG})"
CH_AD = rf"(?:[A-D]|{ARG})"
LOOP_12 = rf"(?:[12]|{ARG})"
LOOP_14 = rf"(?:[1-4]|{ARG})"
CC34_LOOP_PREFIX = r"(?:LOOP\s+[12]|HEATER|AOUT)"
CC34_LOOP1_PREFIX = r"(?:LOOP\s+1|HEATER)"
K2182_SAMP_1_1024 = rf"(?:[1-9]\d{{0,2}}|10[01]\d|102[0-4]|{ARG})"

# ---------------------------------------------------------------------------
# Official Manual Bibliographic Metadata (printed title/copyright details)
# ---------------------------------------------------------------------------

MANUAL_REFERENCES: Dict[str, str] = {
    "LS340": (
        "Lake Shore Cryotronics, Inc., User's Manual: Model 340 Temperature "
        "Controller, P/N 119-011, Rev. 3.3 (May 2009), Sec. 9.3-9.4, pp. 9-21 to 9-44"
    ),
    "LS350": (
        "Lake Shore Cryotronics, Inc., User's Manual: Model 350 Temperature "
        "Controller, P/N 119-057, Rev. 1.6 (25 July 2017), Sec. 6.6.1, pp. 137-159"
    ),
    "CRYOCON34": (
        "Cryogenic Control Systems, Inc., User's Guide: Model 34 Cryogenic "
        "Temperature Controller, Edition 4 (August 2006), Remote Commands, pp. 124-205"
    ),
    "K2400": (
        "Keithley Instruments, Inc., Series 2400 SourceMeter User's Manual, "
        "Doc. 2400S-900-01 Rev. K (September 2011), Sec. 16-18, pp. 16-2, 17-2 to 18-109"
    ),
    "K2182A": (
        "Keithley Instruments, Model 2182/2182A Nanovoltmeter User's Manual, "
        "Doc. 2182A-900-01 Rev. B (May 2017), Sec. 2, 9 & 12-15, pp. 2-20, 9-3, 12-2 to 15-19"
    ),
    "K6221": (
        "Keithley Instruments, Inc., Model 6220 DC Current Source / Model 6221 "
        "AC and DC Current Source Reference Manual, Doc. 622x-901-01 Rev. C "
        "(October 2008), Sec. 3, 5-7, 12, 14, pp. 3-17, 5-15 to 14-18"
    ),
    "K6517B": (
        "Keithley Instruments, LLC, Model 6517B Electrometer Reference Manual, "
        "Doc. 6517B-901-01 Rev. E (August 2022), Sec. 2, 11-12, pp. 2-20, 11-4 to 12-2"
    ),
    "K197A": (
        "Keithley Instruments, Inc., Model 197A Autoranging Microvolt DMM "
        "Instruction Manual (Doc. 197A-901-01) & Models 1973/1972 IEEE-488 "
        "Interface Instruction Manual (Doc. 1973-901-01; DDC letters pending "
        "printed-manual check)"
    ),
    "E4980A": (
        "Keysight Technologies International Japan G.K., Keysight E4980A/AL "
        "Precision LCR Meter User's Guide, Doc. E4980-90230, Edition 16 "
        "(October 2019), Ch. 10 SCPI Command Reference, pp. 319-388"
    ),
    "ALPHA_AN": (
        "Novocontrol Technologies GmbH & Co. KG, Alpha-A High Resolution "
        "Dielectric, Conductivity, Impedance and Gain Phase Modular Measurement "
        "System User's Manual (Issue 9/2010, 182 pp.; proprietary manual not "
        "archived in repository)"
    ),
    "SR830": (
        "Stanford Research Systems, Inc., Model SR830 DSP Lock-In Amplifier "
        "Operating and Service Manual, Rev. 2.5 (October 2011), Ch. 5 Programming, "
        "Sec. 5-4 to 5-20"
    ),
    "AFG3022B": (
        "Tektronix, Inc., AFG3000 Series Arbitrary/Function Generators "
        "Programmer Manual, Doc. 071-1639-03, Ch. 3 Command Descriptions"
    ),
    "TPG361": (
        "Pfeiffer Vacuum GmbH, Operating Instructions: Total Pressure Measuring "
        "and Control Unit TPG 361 / TPG 362 (Doc. BG 5500 BEN) & Communication "
        "Protocol: Mnemonics and Pfeiffer Vacuum Protocol (Doc. BG 5510 BEN)"
    ),
}

# ---------------------------------------------------------------------------
# Per-Instrument IEEE-488.2 Common Subsets (verified per manual!)
# ---------------------------------------------------------------------------

IEEE488_FULL = [
    r"^\*IDN\?$",
    r"^\*RST$",
    r"^\*CLS$",
    r"^\*OPC\?$",
    r"^\*OPC$",
    r"^\*OPT\?$",
    r"^\*STB\?$",
    r"^\*ESR\?$",
    r"^\*WAI$",
    r"^\*TRG$",
]

# Lake Shore 340 (Sec. 9.4, pp. 9-23 to 9-25) & 350 (Sec. 6.6.1, pp. 138-140): no *OPT?, no *TRG
IEEE488_LAKESHORE = [
    r"^\*IDN\?$",
    r"^\*RST$",
    r"^\*CLS$",
    r"^\*OPC\?$",
    r"^\*OPC$",
    r"^\*STB\?$",
    r"^\*ESR\?$",
    r"^\*WAI$",
]

# Cryo-Con Model 34 (pp. 125-127): no *OPT?, no *WAI, no *TRG
IEEE488_CRYOCON34 = [
    r"^\*IDN\?$",
    r"^\*RST$",
    r"^\*CLS$",
    r"^\*OPC\?$",
    r"^\*OPC$",
    r"^\*ESE\??$",
    r"^\*STB\?$",
    r"^\*ESR\?$",
]

# Keithley 2182/2182A (Sec. 12, Table 12-1, p. 12-2): no *OPT?
IEEE488_K2182A = [
    r"^\*IDN\?$",
    r"^\*RST$",
    r"^\*CLS$",
    r"^\*OPC\?$",
    r"^\*OPC$",
    r"^\*STB\?$",
    r"^\*ESR\?$",
    r"^\*WAI$",
    r"^\*TRG$",
]

# SRS SR830 (Ch. 5, Interface & Status Reporting Commands): no *OPC, *OPC?, *WAI, *TRG, *OPT?
IEEE488_SR830 = [
    r"^\*IDN\?$",
    r"^\*RST$",
    r"^\*CLS$",
    rf"^\*ESE(?:\s+{NUM}(?:,{NUM})?|\?(?:\s+[0-7])?)$",
    r"^\*ESR\?(?:\s+[0-7])?$",
    rf"^\*SRE(?:\s+{NUM}(?:,{NUM})?|\?(?:\s+[0-7])?)$",
    r"^\*STB\?(?:\s+[0-7])?$",
    rf"^\*PSC(?:\s+{BOOL_NUM}|\?)$",
]

# Novocontrol Alpha-A documented IEEE-488.2 commands
IEEE488_ALPHA = [
    r"^\*IDN\?$",
    r"^\*RST$",
]

# ---------------------------------------------------------------------------
# Official Manual-Verified SCPI / Command Grammars (per instrument)
# ---------------------------------------------------------------------------

# Lake Shore Model 340 — User's Manual, P/N 119-011, Rev. 3.3 (May 2009), Sec. 9.4
LS340_PATTERNS = IEEE488_LAKESHORE + [
    rf"^RANGE\s+(?:[0-5]|{ARG})$",                                # Sec. 9.4, p. 9-40 (1 arg ONLY on 340)
    r"^RANGE\?$",                                                 # Sec. 9.4, p. 9-41 (0 args ONLY on 340)
    rf"^RAMP\s+{LOOP_12},{BOOL_NUM},{NUM}$",                      # Sec. 9.4, p. 9-40 (loop 1-2, 0/1)
    rf"^RAMP\?\s+{LOOP_12}$",                                     # Sec. 9.4, p. 9-40
    rf"^RAMPST\?\s+{LOOP_12}$",                                   # Sec. 9.4, p. 9-40
    rf"^SETP\s+{LOOP_12},{NUM}$",                                 # Sec. 9.4, p. 9-42 (loop 1-2)
    rf"^SETP\?\s+{LOOP_12}$",                                     # Sec. 9.4, p. 9-42
    rf"^CSET\s+{LOOP_12},{CH_AB},{NUM},{BOOL_NUM}(?:,{BOOL_NUM})?$",  # Sec. 9.4, p. 9-31
    rf"^CSET\?\s+{LOOP_12}$",                                     # Sec. 9.4, p. 9-31
    rf"^CMODE\s+{LOOP_12},(?:[1-6]|{ARG})$",                      # Sec. 9.4, p. 9-29 (loop 1-2, mode 1-6)
    rf"^CMODE\?\s+{LOOP_12}$",                                    # Sec. 9.4, p. 9-29
    rf"^CDISP\s+{LOOP_12},{NUM},{NUM},{NUM},{NUM}$",              # Sec. 9.4, p. 9-27
    rf"^CDISP\?\s+{LOOP_12}$",                                    # Sec. 9.4, p. 9-27
    rf"^CLIMI\s+{NUM}$",                                          # Sec. 9.4, p. 9-28 (FW >= 01.03.08)
    r"^CLIMI\?$",                                                 # Sec. 9.4, p. 9-28
    rf"^CLIMIT\s+{LOOP_12},{NUM}(?:,{NUM}){{0,4}}$",              # Sec. 9.4, p. 9-28
    rf"^CLIMIT\?\s+{LOOP_12}$",                                   # Sec. 9.4, p. 9-28
    r"^HTR\?$",                                                   # Sec. 9.4, p. 9-33 (0 args on 340)
    r"^HTRST\?$",                                                 # Sec. 9.4, p. 9-33 (0 args on 340)
    rf"^KRDG\?\s+{CH_AD}$",                                       # Sec. 9.4, p. 9-35
    rf"^SRDG\?\s+{CH_AD}$",                                       # Sec. 9.4, p. 9-43
    rf"^RDGST\?\s+{CH_AD}$",                                      # Sec. 9.4, p. 9-41
    rf"^PID\s+{LOOP_12},{NUM},{NUM},{NUM}$",                      # Sec. 9.4, p. 9-40
    rf"^PID\?\s+{LOOP_12}$",                                      # Sec. 9.4, p. 9-40
    rf"^MOUT\s+{LOOP_12},{NUM}$",                                 # Sec. 9.4, p. 9-38
    rf"^MOUT\?\s+{LOOP_12}$",                                     # Sec. 9.4, p. 9-39
    rf"^DISPLAY\s+(?:[0-5]|{ARG})$",                              # Sec. 9.4, p. 9-32
    r"^DISPLAY\?$",                                               # Sec. 9.4, p. 9-32
    rf"^DISPFLD\s+(?:[1-8]|{ARG}),{NUM},{NUM}$",                  # Sec. 9.4, p. 9-32
    rf"^DISPFLD\?\s+(?:[1-8]|{ARG})$",                            # Sec. 9.4, p. 9-32
    rf"^FILTER\s+{CH_AD},{BOOL_NUM},{NUM},{NUM}$",                # Sec. 9.4, p. 9-33
    rf"^FILTER\?\s+{CH_AD}$",                                     # Sec. 9.4, p. 9-33
    rf"^INCRV\s+{CH_AD},{NUM}$",                                  # Sec. 9.4, p. 9-33
    rf"^INCRV\?\s+{CH_AD}$",                                      # Sec. 9.4, p. 9-34
    rf"^INTYPE\s+{CH_AD},{NUM}(?:,{NUM}){{0,4}}$",                # Sec. 9.4, p. 9-34
    rf"^INTYPE\?\s+{CH_AD}$",                                     # Sec. 9.4, p. 9-35
    rf"^CRVDEL\s+{NUM}$",                                         # Sec. 9.4, p. 9-29 (curve 21-60)
    rf"^CRVHDR\s+{NUM},{ARG},{ARG},{NUM},{NUM},{NUM}$",           # Sec. 9.4, p. 9-30
    rf"^CRVHDR\?\s+{NUM}$",                                       # Sec. 9.4, p. 9-30
    rf"^CRVPT\s+{NUM},{NUM},{NUM},{NUM}$",                        # Sec. 9.4, p. 9-30
    rf"^CRVPT\?\s+{NUM},{NUM}$",                                  # Sec. 9.4, p. 9-30
    r"^CRVSAV$",                                                  # Sec. 9.4, p. 9-30 (LS340-only)
    r"^BUSY\?$",                                                  # Sec. 9.4, p. 9-27 (LS340-only)
    rf"^MODE\s+(?:[0-2]|{ARG})$",                                 # Sec. 9.4, p. 9-38 (0=Local,1=Remote,2=Rem+Lock)
    r"^MODE\?$",                                                  # Sec. 9.4, p. 9-38
    rf"^ZONE\s+{LOOP_12},{NUM},{NUM},{NUM},{NUM},{NUM},{NUM},{NUM}$",  # Sec. 9.4, p. 9-43 (8 args on 340)
    rf"^ZONE\?\s+{LOOP_12},{NUM}$",                               # Sec. 9.4, p. 9-43
]

# Lake Shore Model 350 — User's Manual, P/N 119-057, Rev. 1.6 (25 July 2017), Sec. 6.6.1
LS350_PATTERNS = IEEE488_LAKESHORE + [
    rf"^RANGE\s+{LOOP_14},(?:[0-5]|{ARG})$",                      # Sec. 6.6.1, p. 154 (output 1-4, range 0-5)
    rf"^RANGE\?\s+{LOOP_14}$",                                    # Sec. 6.6.1, p. 154 (output 1-4)
    rf"^RAMP\s+{LOOP_14},{BOOL_NUM},{NUM}$",                      # Sec. 6.6.1, p. 154 (0/1 only)
    rf"^RAMP\?\s+{LOOP_14}$",                                     # Sec. 6.6.1, p. 154
    rf"^RAMPST\?\s+{LOOP_14}$",                                   # Sec. 6.6.1, p. 154
    rf"^SETP\s+{LOOP_14},{NUM}$",                                 # Sec. 6.6.1, p. 156
    rf"^SETP\?\s+{LOOP_14}$",                                     # Sec. 6.6.1, p. 156
    rf"^OUTMODE\s+{LOOP_14},(?:[0-5]|{ARG}),(?:[0-4]|{ARG}),{BOOL_NUM}$",  # Sec. 6.6.1, p. 153
    rf"^OUTMODE\?\s+{LOOP_14}$",                                  # Sec. 6.6.1, p. 153
    rf"^HTRSET\s+{LOOP_12},{NUM},{NUM},{NUM},{NUM}$",             # Sec. 6.6.1, p. 146 (output 1-2 ONLY)
    rf"^HTRSET\?\s+{LOOP_12}$",                                   # Sec. 6.6.1, p. 147 (output 1-2 ONLY)
    rf"^HTR\?\s+{LOOP_12}$",                                      # Sec. 6.6.1, p. 146 (output 1-2 ONLY)
    rf"^HTRST\?\s+{LOOP_12}$",                                    # Sec. 6.6.1, p. 147 (output 1-2 ONLY)
    rf"^TLIMIT\s+{CH_AD},{NUM}$",                                 # Sec. 6.6.1, p. 157
    rf"^TLIMIT\?\s+{CH_AD}$",                                     # Sec. 6.6.1, p. 157
    rf"^KRDG\?\s+{CH_AD}$",                                       # Sec. 6.6.1, p. 150
    rf"^SRDG\?\s+{CH_AD}$",                                       # Sec. 6.6.1, p. 156
    rf"^RDGST\?\s+{CH_AD}$",                                      # Sec. 6.6.1, p. 155
    rf"^PID\s+{LOOP_14},{NUM},{NUM},{NUM}$",                      # Sec. 6.6.1, p. 153
    rf"^PID\?\s+{LOOP_14}$",                                      # Sec. 6.6.1, p. 153
    rf"^MOUT\s+{LOOP_14},{NUM}$",                                 # Sec. 6.6.1, p. 151
    rf"^MOUT\?\s+{LOOP_14}$",                                     # Sec. 6.6.1, p. 151
    rf"^DISPFLD\s+(?:[1-8]|{ARG}),{NUM},{NUM}$",                  # Sec. 6.6.1, p. 145
    rf"^DISPFLD\?\s+(?:[1-8]|{ARG})$",                            # Sec. 6.6.1, p. 145
    rf"^DISPLAY\s+{NUM},{NUM},{NUM}$",                            # Sec. 6.6.1, p. 145
    r"^DISPLAY\?$",                                               # Sec. 6.6.1, p. 145
    rf"^FILTER\s+{CH_AD},{BOOL_NUM},{NUM},{NUM}$",                # Sec. 6.6.1, p. 146
    rf"^FILTER\?\s+{CH_AD}$",                                     # Sec. 6.6.1, p. 146
    rf"^INCRV\s+{CH_AD},{NUM}$",                                  # Sec. 6.6.1, p. 147
    rf"^INCRV\?\s+{CH_AD}$",                                      # Sec. 6.6.1, p. 147
    rf"^INNAME\s+{CH_AD},\"{ARG}\"$",                             # Sec. 6.6.1, p. 148
    rf"^INNAME\?\s+{CH_AD}$",                                     # Sec. 6.6.1, p. 148
    rf"^INTYPE\s+{CH_AD},{NUM},{NUM},{NUM},{NUM},{NUM},{NUM}$",   # Sec. 6.6.1, p. 148 (7 args on 350)
    rf"^INTYPE\?\s+{CH_AD}$",                                     # Sec. 6.6.1, p. 149
    rf"^CRVDEL\s+{NUM}$",                                         # Sec. 6.6.1, p. 143
    rf"^CRVHDR\s+{NUM},{ARG},{ARG},{NUM},{NUM},{NUM}$",           # Sec. 6.6.1, p. 143
    rf"^CRVHDR\?\s+{NUM}$",                                       # Sec. 6.6.1, p. 143
    rf"^CRVPT\s+{NUM},{NUM},{NUM},{NUM}$",                        # Sec. 6.6.1, p. 144
    rf"^CRVPT\?\s+{NUM},{NUM}$",                                  # Sec. 6.6.1, p. 144
    rf"^MODE\s+(?:[0-2]|{ARG})$",                                 # Sec. 6.6.1, p. 151
    r"^MODE\?$",                                                  # Sec. 6.6.1, p. 151
    rf"^ZONE\s+{LOOP_14},{NUM},{NUM},{NUM},{NUM},{NUM},{NUM},{NUM},{NUM},{NUM}$",  # Sec. 6.6.1, p. 159 (10 args on 350)
    rf"^ZONE\?\s+{LOOP_14},{NUM}$",                               # Sec. 6.6.1, p. 159
]

# Cryo-Con Model 34 — User's Guide, Edition 4 (August 2006), Remote Commands pp. 124-205
# Note: p. 156 documents HEATER as alias for LOOP 1 and AOUT as alias for LOOP 2.
CC34_SENTYPE_TYPES = (
    "DIODE|R16K10UA|R8K10UA|R6K100UA|R2K100UA|R625R1MA|R312R1MA|SNONE|TC80|TC40"
)
CC34_LOOP_TYPES = "OFF|PID|MAN|TABLE|RAMPP|RAMPT"
CRYOCON34_PATTERNS = IEEE488_CRYOCON34 + [
    r"^STOP$",                                                    # Control Loop Start/Stop, p. 128
    r"^CONTROL\??$",                                              # Control Loop Start/Stop, p. 128
    rf"^INPUT\?\s+(?:CH)?(?:{CH_AD}|[0-3])$",                     # INPUT commands, p. 142 (A-D, CHA-CHD, or 0-3)
    rf"^INPUT\s+{CH_AD}:TEMPER\?$",                               # INPUT commands, p. 143
    rf"^INPUT\s+{CH_AD}:UNITS(?:\s+(?:K|C|F|S|{ARG})|\?)$",       # INPUT commands, p. 143
    rf"^INPUT\s+{CH_AD}:SENIX(?:\s+{NUM}|\?)$",                   # INPUT commands, p. 144
    rf"^INPUT\s+{CH_AD}:NAME(?:\s+\"{ARG}\"|\?)$",                # INPUT commands, p. 145
    rf"^INPUT\s+{CH_AD}:ALARM(?:\?|:FAULT\?|:HIGHEST(?:\s+{NUM}|\?)|:LOWEST(?:\s+{NUM}|\?)|:(?:HIENA|LOENA)(?:\s+(?:YES|NO|{ARG})|\?))$",  # pp. 146-151
    rf"^INPUT\s+{CH_AD}:(?:MINIMUM|MAXIMUM)\?$",                  # INPUT statistics, p. 153
    rf"^INPUT\s+{CH_AD}:(?:VARIANCE|SLOPE)\?$",                   # INPUT statistics, p. 154
    rf"^INPUT\s+{CH_AD}:BIAS\?$",                                 # Remote Command Summary Table 18, p. 200
    rf"^OVERTEMP:ENABLE(?:\s+(?:ON|OFF|YES|NO|{ARG})|\?)$",       # OVERTEMP commands, p. 166
    rf"^OVERTEMP:SOURCE(?:\s+CH{CH_AD}|\?)$",                     # OVERTEMP commands, p. 167
    rf"^OVERTEMP:TEMP(?:\s+{NUM}|\?)$",                           # OVERTEMP commands, p. 167
    rf"^SENTYPE\?\s+{NUM}$",                                      # SENTYPE commands, p. 185
    rf"^SENTYPE\s+{NUM}:NAME(?:\s+\"{ARG}\"|\?)$",                # SENTYPE commands, p. 186
    rf"^SENTYPE\s+{NUM}:TYPE(?:\s+(?:{CC34_SENTYPE_TYPES}|{ARG})|\?)$",  # SENTYPE commands, p. 187
    rf"^SENTYPE\s+{NUM}:MULTIPLY(?:\s+{NUM}|\?)$",                # SENTYPE commands, p. 188
    rf"^CALCUR\?\s+{NUM}$",                                       # CALCUR commands, p. 173
    rf"^PIDTABLE\?\s+{NUM}$",                                     # PIDTABLE commands, p. 174
    rf"^PIDTABLE\s+{NUM}:NENTRY\?$",                              # PIDTABLE commands, p. 177
    r"^RELAYS\?\s+[12]$",                                         # RELAYS commands (Model 34/62), p. 178
    r"^STATS:TIME\?$",                                            # STATS commands, p. 141
    rf"^SYSTEM:LOCKOUT(?:\s+(?:ON|OFF|{ARG})|\?)$",               # SYSTEM commands, p. 129
    r"^SYSTEM:(?:LOOP|REMLED)\?$",                                # SYSTEM commands, p. 130
    rf"^SYSTEM:DISTC(?:\s+{NUM}|\?)$",                            # SYSTEM commands, p. 131
    r"^SYSTEM:CONTRAST\?$",                                       # SYSTEM commands, p. 131
    r"^SYSTEM:ADRS\?$",                                           # SYSTEM commands, p. 132
    r"^SYSTEM:NVSAVE$",                                           # SYSTEM commands, p. 133
    r"^SYSTEM:AMBIENT\?$",                                        # SYSTEM commands, p. 134
    r"^SYSTEM:HTRREAD\?$",                                        # SYSTEM commands, p. 135
    r"^SYSTEM:HTRHST\?$",                                         # SYSTEM commands, p. 136
    r"^SYSTEM:(?:HWREV|NAME)\?$",                                 # SYSTEM commands, p. 137
    r"^SYSTEM:(?:CJTEMP|FWREV|LINEFREQ)\?$",                      # SYSTEM commands, p. 138
    rf"^SYSTEM:DRES(?:\s+(?:FULL|1|2|3|{ARG})|\?)$",              # SYSTEM commands, p. 139
    r"^SYSTEM:ERROR\?$",                                          # Remote Command Summary Table 18, p. 199
    rf"^{CC34_LOOP1_PREFIX}:RANGE(?:\s+(?:50W|25W|5\.0W|5W|2\.5W|0\.5W|0\.3W|0\.25W|0\.05W|0\.03W|0\.025W|HI|MID|LOW|{ARG})|\?)$",  # LOOP 1 ONLY, p. 159
    rf"^{CC34_LOOP1_PREFIX}:LOAD(?:\s+(?:25|50|{ARG})|\?)$",      # LOOP 1 ONLY, p. 163
    rf"^{CC34_LOOP_PREFIX}:SOURCE(?:\s+CH{CH_AD}|\?)$",           # LOOP 1-2, p. 156
    rf"^{CC34_LOOP_PREFIX}:SETPT(?:\s+{NUM}|\?)$",                # LOOP 1-2, p. 157
    rf"^{CC34_LOOP_PREFIX}:TYPE(?:\s+(?:{CC34_LOOP_TYPES}|{ARG})|\?)$",  # LOOP 1-2, p. 158
    rf"^{CC34_LOOP_PREFIX}:RAMP\?$",                              # LOOP 1-2, p. 159
    rf"^{CC34_LOOP_PREFIX}:RATE(?:\s+{NUM}|\?)$",                 # LOOP 1-2, p. 160
    rf"^{CC34_LOOP_PREFIX}:NAME\?$",                              # LOOP 1-2, p. 160
    rf"^{CC34_LOOP_PREFIX}:(?:PGAIN|IGAIN|DGAIN)(?:\s+{NUM}|\?)$",  # LOOP 1-2, pp. 161-162
    rf"^(?:{CC34_LOOP_PREFIX}|LOOP\s+{ARG}):HTRR(?:EAD)?\?$",     # LOOP 1-2, p. 162 (OUTPWR? excluded — not in manual!)
    rf"^{CC34_LOOP_PREFIX}:PMANUAL(?:\s+{NUM}|\?)$",              # LOOP 1-2, p. 164
    rf"^{CC34_LOOP_PREFIX}:TABLEIX\?$",                           # LOOP 1-2, Remote Command Summary p. 202
    rf"^{CC34_LOOP_PREFIX}:AUTOTUNE:(?:STATUS|DELTAP)\?$",        # AUTOTUNE commands, pp. 189-190
]

# Keithley 2400 Series — User's Manual, Doc. 2400S-900-01 Rev. K (Sept. 2011), Sec. 16-18
K2400_PATTERNS = IEEE488_FULL + [
    r"^:?ABOR(?:t)?$",                                            # Sec. 17 p. 17-5; Sec. 18 Table 18-11 p. 18-24
    r"^:?READ\?$",                                                # Sec. 17 Table 17-1 pp. 17-2, 17-4
    rf"^:?OUTP(?:ut)?(?::STAT(?:e)?)?\s+{BOOL_SCPI}$",            # Sec. 18 Table 18-4 p. 18-9, detail p. 18-55
    r"^:?OUTP(?:ut)?(?::STAT(?:e)?)?\?$",                         # Sec. 18 p. 18-55
    rf"^:?OUTP(?:ut)?:SMOD(?:e)?\s+(?:HIMP(?:edance)?|NORM(?:al)?|ZERO|GUAR(?:d)?|{ARG})$",  # Sec. 18 p. 18-56
    rf"^:?ROUT(?:e)?:TERM(?:inals)?(?:\s+(?:FRON(?:t)?|REAR|{ARG})|\?)$",  # Sec. 18 p. 18-57
    r"^:?SYST(?:em)?:ERR(?:or)?\?$",                              # Sec. 18 p. 18-109
    rf"^:?SYST(?:em)?:RSEN(?:se)?(?:\s+{BOOL_SCPI}|\?)$",         # Sec. 18 p. 18-104
    rf"^:?SYST(?:em)?:AZER(?:o)?:STAT(?:e)?\s+(?:0|1|ON|OFF|ONCE|{ARG})$",  # Sec. 18 p. 18-107
    rf"^:?SYST(?:em)?:BEEP(?:er)?:IMM(?:ediate)?\s+{NUM},{NUM}$", # Sec. 18 p. 18-106
    r"^:?FORM(?:at)?:ELEM(?:ents)?\s+(?:VOLT(?:age)?|CURR(?:ent)?|RES(?:istance)?|TIME|STAT(?:us)?)(?:,(?:VOLT(?:age)?|CURR(?:ent)?|RES(?:istance)?|TIME|STAT(?:us)?))*$",  # Sec. 18 p. 18-49
    rf"^:?SOUR(?:ce)?:FUNC(?:tion)?(?::MODE)?(?:\s+(?:VOLT(?:age)?|CURR(?:ent)?|MEM(?:ory)?|{ARG})|\?)$",  # Sec. 18 p. 18-73
    rf"^:?SOUR(?:ce)?:CLE(?:ar)?:AUTO\s+{BOOL_SCPI}$",            # Sec. 18 p. 18-72
    rf"^:?SOUR(?:ce)?:DEL(?:ay)?\s+{NUM}$",                       # Sec. 18 p. 18-82
    rf"^:?SOUR(?:ce)?:DEL(?:ay)?:AUTO\s+{BOOL_SCPI}$",            # Sec. 18 p. 18-82
    rf"^:?SOUR(?:ce)?:(?:VOLT(?:age)?|CURR(?:ent)?|{ARG}):MODE\s+(?:FIX(?:ed)?|SWE(?:ep)?|LIST|{ARG})$",  # Sec. 18 p. 18-73
    rf"^:?SOUR(?:ce)?:(?:VOLT(?:age)?|CURR(?:ent)?|{ARG})(?::LEV(?:el)?)?(?:\s+{NUM}|\?)$",  # Sec. 18 p. 18-77
    rf"^:?SOUR(?:ce)?:(?:VOLT(?:age)?|CURR(?:ent)?|{ARG}):RANG(?:e)?(?:\s+{NUM}|:AUTO\s+{BOOL_SCPI})$",  # Sec. 18 p. 18-74
    rf"^:?SOUR(?:ce)?:VOLT(?:age)?:PROT(?:ection)?(?::LEV(?:el)?)?\s+{NUM}$",  # Sec. 18 p. 18-79
    rf"^:?SENS(?:e)?:FUNC(?:tion)?:CONC(?:urrent)?\s+{BOOL_SCPI}$",  # Sec. 18 p. 18-58
    rf"^:?SENS(?:e)?:FUNC(?:tion)?\s+[\"\'](?:VOLT(?:age)?(?::DC)?|CURR(?:ent)?(?::DC)?|RES(?:istance)?|{ARG})(?:[\"\'],[\"\'](?:VOLT(?:age)?(?::DC)?|CURR(?:ent)?(?::DC)?|RES(?:istance)?|{ARG}))*[\"\']$",  # Sec. 18 p. 18-59
    rf"^:?SENS(?:e)?:(?:VOLT(?:age)?|CURR(?:ent)?):PROT(?:ection)?(?:\s+{NUM}|\?|:TRIP(?:ped)?\?)$",  # Sec. 18 pp. 18-67 to 18-68
    rf"^:?SENS(?:e)?:(?:VOLT(?:age)?|CURR(?:ent)?|RES(?:istance)?|{ARG}):RANG(?:e)?(?:\s+{NUM}|:AUTO\s+{BOOL_SCPI})$",  # Sec. 18 p. 18-63
    rf"^:?SENS(?:e)?:(?:VOLT(?:age)?|CURR(?:ent)?|RES(?:istance)?|{ARG}):NPLC(?:ycles)?\s+{NUM}$",  # Sec. 18 p. 18-69
    rf"^:?SENS(?:e)?:RES(?:istance)?:MODE(?:\s+(?:MAN(?:ual)?|AUTO|{ARG})|\?)$",  # Sec. 18 p. 18-61
    rf"^:?SENS(?:e)?:AVER(?:age)?:COUN(?:t)?\s+{NUM}$",           # Sec. 18 p. 18-70
    rf"^:?SENS(?:e)?:AVER(?:age)?:STAT(?:e)?\s+{BOOL_SCPI}$",     # Sec. 18 p. 18-71
    rf"^:?SENS(?:e)?:AVER(?:age)?:TCON(?:trol)?\s+(?:MOV(?:ing)?|REP(?:eat)?|{ARG})$",  # Sec. 18 p. 18-70
]

# Keithley 2182/2182A — User's Manual, Doc. 2182A-900-01 Rev. B (May 2017), Sec. 2, 9 & 12-15
K2182A_PATTERNS = IEEE488_K2182A + [
    r"^:?ABOR(?:t)?$",                                            # Sec. 14 Table 14-11 p. 14-13
    r"^:?FETC(?:h)?\?$",                                          # Sec. 13 Table 13-1 pp. 13-2 to 13-3
    r"^:?READ\?$",                                                # Sec. 13 Table 13-1 pp. 13-2 to 13-4
    r"^:?SYST(?:em)?:ERR(?:or)?\?$",                              # Sec. 14 p. 14-12; Sec. 15 p. 15-19
    rf"^:?INIT(?:iate)?:CONT(?:inuous)?\s+{BOOL_SCPI}$",          # Sec. 14 Table 14-11 p. 14-13
    r"^:?FORM(?:at)?:ELEM(?:ents)?\s+(?:READ(?:ing)?|CHAN(?:nel)?|UNIT(?:s)?)(?:,(?:READ(?:ing)?|CHAN(?:nel)?|UNIT(?:s)?))*$",  # Sec. 14 p. 14-5; Sec. 15 p. 15-6
    r"^:?TRAC(?:e)?:CLE(?:ar)?$",                                 # Sec. 14 Table 14-10 p. 14-12
    rf"^:?SAMP(?:le)?:COUN(?:t)?\s+{K2182_SAMP_1_1024}$",         # Sec. 9 Table 9-1 p. 9-3; Sec. 14 p. 14-13 (1-1024)
    rf"^:?TRIG(?:ger)?:COUN(?:t)?\s+(?:{NUM}|INF(?:inity)?)$",    # Sec. 9 Table 9-1 p. 9-3; Sec. 14 p. 14-13
    rf"^:?TRIG(?:ger)?:DEL(?:ay)?\s+{NUM}$",                      # Sec. 14 Table 14-11 p. 14-13
    rf"^:?TRIG(?:ger)?:SOUR(?:ce)?\s+(?:IMM(?:ediate)?|TIM(?:er)?|MAN(?:ual)?|BUS|EXT(?:ernal)?|{ARG})$",  # Sec. 14 p. 14-13
    r"^:?SENS(?:e)?:CHAN(?:nel)?\s+[012]$",                       # Sec. 14 Table 14-7 p. 14-7
    r"^:?SENS(?:e)?:FUNC(?:tion)?\s+'VOLT(?:age)?(?::DC)?'$",     # Sec. 2 p. 2-20; Sec. 14 Table 14-7 p. 14-7
    rf"^:?SENS(?:e)?:VOLT(?:age)?(?::DC)?(?::CHAN(?:nel)?[12])?:RANG(?:e)?:AUTO\s+{BOOL_SCPI}$",  # Sec. 14 pp. 14-7 to 14-8
    rf"^:?SENS(?:e)?:VOLT(?:age)?:CHAN(?:nel)?[12]:DFIL(?:ter)?:TCON(?:trol)?\s+(?:MOV(?:ing)?|REP(?:eat)?|{ARG})$",  # Sec. 14 p. 14-8
    r"^:?SENS(?:e)?:VOLT(?:age)?:CHAN(?:nel)?[12]:DFIL(?:ter)?:WIND(?:ow)?\s+(?:10|[0-9](?:\.\d+)?)$",  # Sec. 3 Table 3-4 p. 3-12 (0 to 10 %)
    rf"^:?SENS(?:e)?:VOLT(?:age)?:CHAN(?:nel)?[12]:(?:LPAS|DFIL)(?::STAT(?:e)?)?(?:\s+{BOOL_SCPI}|\?)$",  # Sec. 14 p. 14-8
]

# Keithley 6220/6221 — Reference Manual, Doc. 622x-901-01 Rev. C (October 2008)
K6221_PATTERNS = IEEE488_FULL + [
    r"^:?STAT(?:us)?:PRES(?:et)?$",                               # Sec. 14 Table 14-7 p. 14-13
    r"^:?STAT(?:us)?:MEAS(?:urement)?:(?:COND(?:ition)?|EVEN(?:t)?)\?$",  # Sec. 14 Table 14-7 p. 14-13
    r"^:?SYST(?:em)?:ERR(?:or)?\?$",                              # Sec. 14 Table 14-8 p. 14-15
    r"^:?INIT(?:iate)?:IMM(?:ediate)?$",                          # Sec. 14 Table 14-10 p. 14-17
    rf"^:?OUTP(?:ut)?(?::STAT(?:e)?)?\s+{BOOL_SCPI}$",            # Sec. 14 Table 14-4 p. 14-6
    r"^:?OUTP(?:ut)?(?::STAT(?:e)?)?\?$",                         # Sec. 14 Table 14-4 p. 14-6
    r"^:?SOUR(?:ce)?:CLE(?:ar)?(?::IMM(?:ediate)?)?$",            # Sec. 3 Table 3-2 p. 3-17; Sec. 14 Table 14-6 p. 14-8
    r"^:?SOUR(?:ce)?:SWE(?:ep)?:ABOR(?:t)?$",                     # Sec. 14 Table 14-6 p. 14-9
    rf"^:?SOUR(?:ce)?:CURR(?:ent)?\s+{NUM}$",                     # Sec. 14 Table 14-6 p. 14-8
    rf"^:?SOUR(?:ce)?:CURR(?:ent)?:RANG(?:e)?(?:\s+{NUM}|:AUTO\s+{BOOL_SCPI})$",  # Sec. 14 Table 14-6 p. 14-8
    rf"^:?SOUR(?:ce)?:CURR(?:ent)?:COMP(?:liance)?(?:\s+{NUM}|\?)$",  # Sec. 14 Table 14-6 p. 14-8
    rf"^:?CURR(?:ent)?:COMP(?:liance)?\s+{NUM}$",                 # Sec. 3 Table 3-2 p. 3-17
    r"^:?SOUR(?:ce)?:DELT(?:a)?:ARM\??$",                         # Sec. 5 Table 5-3 p. 5-31; Sec. 14 p. 14-10
    rf"^:?SOUR(?:ce)?:DELT(?:a)?:HIGH\s+{NUM}$",                  # Sec. 5 Table 5-3 p. 5-31; Sec. 14 p. 14-9
    rf"^:?SOUR(?:ce)?:DELT(?:a)?:LOW\s+{NUM}$",                   # Sec. 5 Table 5-3 p. 5-31; Sec. 14 p. 14-9
    rf"^:?SOUR(?:ce)?:DELT(?:a)?:DEL(?:ay)?\s+{NUM}$",            # Sec. 5 Table 5-3 p. 5-31; Sec. 14 p. 14-9
    rf"^:?SOUR(?:ce)?:DELT(?:a)?:COUN(?:t)?\s+(?:{NUM}|INF(?:inity)?)$",  # Sec. 5 p. 5-31; Sec. 14 p. 14-9
    rf"^:?SOUR(?:ce)?:DELT(?:a)?:(?:CAB(?:ort)?|CSW(?:itch)?)(?:\s+{BOOL_SCPI}|\?)$",  # Sec. 5 p. 5-31; Sec. 14 p. 14-10
    r"^:?SOUR(?:ce)?:DELT(?:a)?:NVPR(?:esent)?\?$",               # Sec. 5 Table 5-3 p. 5-31, p. 5-64; Sec. 14 p. 14-9
    r"^:?SOUR(?:ce)?:WAVE:(?:ABOR|ARM|INIT)$",                    # Sec. 7 pp. 7-22 to 7-24; Sec. 14 p. 14-12
    rf"^:?SOUR(?:ce)?:WAVE:FUNC\s+(?:SIN(?:usoid)?|SQU(?:are)?|RAMP|ARB(?:itrary)?[0-4]|{ARG})$",  # Sec. 14 p. 14-11
    rf"^:?SOUR(?:ce)?:WAVE:(?:FREQ|AMPL|OFFS)\s+{NUM}$",          # Sec. 14 Table 14-6 p. 14-11
    rf"^:?SOUR(?:ce)?:WAVE:DUR(?:ation)?:TIME\s+(?:{NUM}|INF(?:inity)?)$",  # Sec. 14 Table 14-6 p. 14-12
    rf"^:?SOUR(?:ce)?:WAVE:RANG(?:ing)?\s+(?:BEST|FIX(?:ed)?|{ARG})$",  # Sec. 14 Table 14-6 p. 14-12
    rf"^:?SOUR(?:ce)?:WAVE:PMAR(?:k)?\s+{NUM}$",                  # Sec. 14 Table 14-6 p. 14-11
    rf"^:?SOUR(?:ce)?:WAVE:PMAR(?:k)?:STAT(?:e)?\s+{BOOL_SCPI}$", # Sec. 14 Table 14-6 p. 14-11
    rf"^:?SOUR(?:ce)?:WAVE:PMAR(?:k)?:OLIN(?:e)?\s+(?:[1-6]|{ARG})$",  # Sec. 14 Table 14-6 p. 14-11
    rf"^:?SENS(?:e)?1?:AVER(?:age)?:STAT(?:e)?(?:\s+{BOOL_SCPI}|\?)$",  # Sec. 6 Table 6-2 p. 6-8; Sec. 14 p. 14-7
    rf"^:?SENS(?:e)?1?:AVER(?:age)?:TCON(?:trol)?(?:\s+(?:MOV(?:ing)?|REP(?:eat)?|{ARG})|\?)$",  # Sec. 6 Table 6-2 p. 6-8; Sec. 14 p. 14-7
    rf"^:?SENS(?:e)?1?:AVER(?:age)?:(?:COUN(?:t)?|WIND(?:ow)?)(?:\s+{NUM}|\?)$",  # Sec. 6 Table 6-2 p. 6-8; Sec. 14 p. 14-7
    r"^:?SENS(?:e)?1?:DATA:FRES(?:h)?\?$",                        # Sec. 5 p. 5-15; Sec. 14 Table 14-5 p. 14-7
    r"^:?UNIT\s+(?:V|OHMS|W|SIEM(?:ens)?|S)$",                    # Sec. 5 Table 5-1 p. 5-17; Sec. 14 p. 14-18
    r"^:?SYST(?:em)?:COMM(?:unicate)?:SER(?:ial)?:ENT(?:er)?\?$", # Sec. 5 pp. 5-28 to 5-29; Sec. 14 p. 14-14
    r"^:?SYST(?:em)?:COMM(?:unicate)?:SER(?:ial)?:SEND\s+\"[^\"]+\"$",  # Sec. 5 pp. 5-28 to 5-29; double quotes: Sec. 10 Table 10-2 note 7 p. 10-9 (inner validated as K2182A)
]

# Keithley 6517B — Reference Manual, Doc. 6517B-901-01 Rev. E (August 2022), Sec. 2, 11-12
K6517B_PATTERNS = IEEE488_FULL + [
    r"^:?STAT(?:us)?:PRES(?:et)?$",                               # Sec. 11, STATus summary, p. 11-20
    r"^:?INIT(?:iate)?$",                                         # Sec. 11, TRIGger summary p. 11-23, detail p. 11-190
    r"^:?READ\?$",                                                # Sec. 11, Signal-oriented commands, p. 11-4
    r"^:?SYST(?:em)?:ERR(?:or)?\?$",                              # Sec. 11, SYSTem summary, p. 11-21
    rf"^:?OUTP(?:ut)?1?(?::STAT(?:e)?)?\s+{BOOL_SCPI}$",          # Sec. 11, p. 11-63 (manual lists :OUTPut1[:STATe])
    r"^:?OUTP(?:ut)?1?(?::STAT(?:e)?)?\?$",                       # Sec. 11, p. 11-63
    rf"^:?SOUR(?:ce)?:VOLT(?:age)?:LEV(?:el)?\s+{NUM}$",          # Sec. 11, p. 11-112
    rf"^:?SOUR(?:ce)?:VOLT(?:age)?:RANG(?:e)?\s+{NUM}$",          # Sec. 11, p. 11-112
    rf"^:?SYST(?:em)?:ZCH(?:eck)?\s+{BOOL_SCPI}$",                # Sec. 11, p. 11-166
    rf"^:?SYST(?:em)?:ZCOR(?:rect)?(?:\s+{BOOL_SCPI}|:ACQ(?:uire)?)$",  # Sec. 11, pp. 11-166 to 11-167
    r"^:?SENS(?:e)?:FUNC(?:tion)?\s+'(?:RES|CURR|VOLT|CHAR)'$",   # Sec. 11, p. 11-95
    rf"^:?SENS(?:e)?:(?:RES|CURR):NPLC(?:ycles)?\s+{NUM}$",       # Sec. 11, pp. 11-13, 11-15
    rf"^:?(?:SENS(?:e)?:)?(?:RES|CURR):RANG(?:e)?:AUTO\s+{BOOL_SCPI}$",  # Sec. 2 p. 2-20; Sec. 11 pp. 11-13, 11-15
]

# Keysight E4980A/AL — User's Guide, Doc. E4980-90230, Edition 16 (October 2019), Ch. 10
E4980A_IMP_TYPES = (
    "CPD|CPQ|CPG|CPRP|CSD|CSQ|CSRS|LPD|LPQ|LPG|LPRP|LPRD|LSD|LSQ|LSRS|LSRD|"
    "RX|ZTD|ZTR|GB|YTD|YTR|VDID"
)
E4980A_DISP_PAGES = (
    "MEAS(?:urement)?|BNUM(?:ber)?|BCO(?:unt)?|LIST|MSET(?:up)?|CSET(?:up)?|"
    "LTAB(?:le)?|LSET(?:up)?|CATA(?:log)?|SYST(?:em)?|SELF|MLAR(?:ge)?|"
    "SCON(?:fig)?|SERV(?:ice)?"
)
E4980A_SPOT_IDX = rf"(?:20[01]|1\d\d|[1-9]\d?|{ARG})"
E4980A_PATTERNS = IEEE488_FULL + [
    r"^:ABOR(?:t)?$",                                             # Ch. 10, p. 325
    r"^:FETC(?:h)?\?$",                                           # Ch. 10, p. 346
    r"^:FETC(?:h)?:SMON(?:itor)?:(?:IAC|IDC|VAC|VDC)\?$",         # Ch. 10, p. 347
    r"^:SYST(?:em)?:ERR(?:or)?\?$",                               # Ch. 10, p. 376
    r"^:SYST(?:em)?:PRES(?:et)?$",                                # Ch. 10, p. 377
    rf"^:AMPL(?:itude)?:ALC(?:\s+{BOOL_SCPI}|\?)$",               # Ch. 10, p. 325
    rf"^:APER(?:ture)?(?:\s+(?:(?:SHOR(?:t)?|MED(?:ium)?|LONG)(?:,{NUM})?|{ARG})|\?)$",  # Ch. 10, pp. 325-326
    rf"^:BIAS:RANG(?:e)?:AUTO(?:\s+{BOOL_SCPI}|\?)$",             # Ch. 10, p. 327
    rf"^:BIAS:STAT(?:e)?(?:\s+{BOOL_SCPI}|\?)$",                  # Ch. 10, p. 328
    rf"^:BIAS:VOLT(?:age)?(?:\s+{NUM}|\?)$",                      # Ch. 10, p. 328
    rf"^:CORR(?:ection)?:LENG(?:th)?(?:\s+(?:[0124]|{ARG})|\?)$", # Ch. 10, p. 335
    rf"^:CORR(?:ection)?:LOAD:STAT(?:e)?(?:\s+{BOOL_SCPI}|\?)$",  # Ch. 10, p. 336
    rf"^:CORR(?:ection)?:LOAD:TYPE(?:\s+(?:{E4980A_IMP_TYPES}|{ARG})|\?)$",  # Ch. 10, p. 336
    rf"^:CORR(?:ection)?:METH(?:od)?(?:\s+(?:SING(?:le)?|MULT(?:i)?|{ARG})|\?)$",  # Ch. 10, p. 337
    r"^:CORR(?:ection)?:(?:OPEN|SHOR(?:t)?)(?::EXEC(?:ute)?)?$",  # Ch. 10, p. 338
    rf"^:CORR(?:ection)?:(?:OPEN|SHOR(?:t)?):STAT(?:e)?(?:\s+{BOOL_SCPI}|\?)$",  # Ch. 10, p. 338
    rf"^:CORR(?:ection)?:SPOT{E4980A_SPOT_IDX}:FREQ(?:uency)?(?:\s+{NUM}|\?)$",  # Ch. 10, p. 339
    rf"^:CORR(?:ection)?:SPOT{E4980A_SPOT_IDX}:(?:OPEN|SHOR(?:t)?)(?::EXEC(?:ute)?)?$",  # Ch. 10, p. 340
    rf"^:CORR(?:ection)?:SPOT{E4980A_SPOT_IDX}:STAT(?:e)?(?:\s+{BOOL_SCPI}|\?)$",  # Ch. 10, p. 340
    rf"^:CORR(?:ection)?:USE:DATA:SING(?:le)?(?:\s+{ARG}|\?)$",   # Ch. 10, p. 342
    rf"^:DISP(?:lay)?:ENAB(?:le)?\s+{BOOL_SCPI}$",                # Ch. 10, p. 343
    rf"^:DISP(?:lay)?:PAGE\s+(?:{E4980A_DISP_PAGES}|{ARG})$",     # Ch. 10, pp. 344-345
    r"^:FORM(?:at)?(?::DATA)?\s+ASC(?:ii)?$",                     # Ch. 10, p. 348
    rf"^:FREQ(?:uency)?\s+{NUM}$",                                # Ch. 10, p. 349
    rf"^:VOLT(?:age)?(?:\s+{NUM}|\?)$",                           # Ch. 10, p. 379
    rf"^:FUNC(?:tion)?:IMP(?:edance)?(?:\s+(?:{E4980A_IMP_TYPES}|{ARG})|\?)$",  # Ch. 10, p. 353
    rf"^:FUNC(?:tion)?:IMP(?:edance)?:RANG(?:e)?:AUTO(?:\s+{BOOL_SCPI}|\?)$",  # Ch. 10, p. 352
    rf"^:FUNC(?:tion)?:SMON(?:itor)?:(?:IAC|IDC)\s+{BOOL_SCPI}$", # Ch. 10, p. 354
    rf"^:FUNC(?:tion)?:SMON(?:itor)?:(?:VAC|VDC)\s+{BOOL_SCPI}$", # Ch. 10, p. 355
    rf"^:INIT(?:iate)?:CONT(?:inuous)?\s+{BOOL_SCPI}$",           # Ch. 10, p. 356
    r"^:TRIG(?:ger)?:IMM(?:ediate)?$",                            # Ch. 10, p. 378
    rf"^:TRIG(?:ger)?:SOUR(?:ce)?\s+(?:INT(?:ernal)?|HOLD|EXT(?:ernal)?|BUS|{ARG})$",  # Ch. 10, p. 378
]

# Novocontrol Alpha-AN — Alpha-A User's Manual (Issue 9/2010, proprietary;
# core measurement & calibration commands). Commands explicitly tagged as
# unverified in source (ZTSTAT?, MBK, ZCONSPL=0, DCV=, DCE=, RSTH) are NOT in
# this grammar; they are tracked separately in BENCH_QUIRK_AND_DIAGNOSTIC_EXCEPTIONS.
ALPHA_AN_PATTERNS = IEEE488_ALPHA + [
    r"^MST$",                                                     # Start impedance measurement
    r"^ZRE\?$",                                                   # Read complex impedance result
    r"^INTTYP\?$",                                                # Query test interface type (ZG4=5)
    r"^MODE=IMP$",                                                # Select impedance measurement mode
    rf"^ACV={NUM}$",                                              # Set generator AC voltage amplitude
    rf"^GFR(?:={NUM}|\?)$",                                       # Generator frequency set / query
    rf"^MTM={NUM}$",                                              # Measurement integration time
    rf"^FRS=(?:[0-3]|{ARG})$",                                    # Front-end 2/4-wire reference switch
    r"^DRS=0\s+0$",                                               # Default DC/AC reference switch
    rf"^ZREFMODE=(?:-[1-9]|{NUM})$",                              # Internal reference capacitor mode
    rf"^ZLLCOR={BOOL_NUM}$",                                      # Low-loss / load correction enable
    rf"^ZSLCAL={BOOL_NUM}$",                                      # Short/load calibration enable
    rf"^ZRUNCAL=(?:REF|REF_INIT|OPEN|SHOR|LOAD|SL_INIT|{ARG})$",  # Calibration sequence command
]

# Stanford Research Systems SR830 — Operating & Service Manual, Rev. 2.5 (Oct. 2011), Ch. 5
SR830_PATTERNS = IEEE488_SR830 + [
    r"^OUTX\s+[01]$",                                             # Ch. 5, Interface, Sec. 5-10
    r"^SNAP\?\s+(?:1[01]|[1-9])(?:,(?:1[01]|[1-9])){1,5}$",       # Ch. 5, Data Transfer, Sec. 5-15 (2-6 params 1-11)
    r"^LIAS\?(?:\s+[0-7])?$",                                     # Ch. 5, Status Reporting, Sec. 5-20
    r"^ERRS\?(?:\s+[0-7])?$",                                     # Ch. 5, Status Reporting, Sec. 5-20
    r"^AGAN$",                                                    # Ch. 5, Auto Functions, Sec. 5-11
    r"^ARSV$",                                                    # Ch. 5, Auto Functions, Sec. 5-11
    r"^APHS$",                                                    # Ch. 5, Auto Functions, Sec. 5-11
    rf"^AOFF\s+(?:[1-3]|{ARG})$",                                 # Ch. 5, Auto Functions, Sec. 5-11 (1=X,2=Y,3=R)
    r"^FMOD(?:\s+[01]|\?)$",                                      # Ch. 5, Reference & Phase, Sec. 5-4 (0=Ext,1=Int)
    rf"^FREQ(?:\s+{NUM}|\?)$",                                    # Ch. 5, Reference & Phase, Sec. 5-4
    rf"^HARM(?:\s+{NUM}|\?)$",                                    # Ch. 5, Reference & Phase, Sec. 5-4 (1-19999)
    rf"^PHAS(?:\s+{NUM}|\?)$",                                    # Ch. 5, Reference & Phase, Sec. 5-4
    r"^RSLP(?:\s+[0-2]|\?)$",                                     # Ch. 5, Reference & Phase, Sec. 5-4 (0-2)
    rf"^SLVL(?:\s+{NUM}|\?)$",                                    # Ch. 5, Reference & Phase, Sec. 5-4 (0.004-5 V)
    r"^ISRC(?:\s+[0-3]|\?)$",                                     # Ch. 5, Input & Filter, Sec. 5-5 (0-3)
    r"^ICPL(?:\s+[01]|\?)$",                                      # Ch. 5, Input & Filter, Sec. 5-5 (0-1)
    r"^IGND(?:\s+[01]|\?)$",                                      # Ch. 5, Input & Filter, Sec. 5-5 (0-1)
    r"^ILIN(?:\s+[0-3]|\?)$",                                     # Ch. 5, Input & Filter, Sec. 5-5 (0-3)
    rf"^SENS(?:\s+(?:2[0-6]|1\d|[0-9]|{ARG})|\?)$",               # Ch. 5, Gain & Time Constant, Sec. 5-6 (0-26)
    r"^RMOD(?:\s+[0-2]|\?)$",                                     # Ch. 5, Gain & Time Constant, Sec. 5-6 (0-2)
    rf"^OFLT(?:\s+(?:1\d|[0-9]|{ARG})|\?)$",                      # Ch. 5, Gain & Time Constant, Sec. 5-6 (0-19)
    r"^OFSL(?:\s+[0-3]|\?)$",                                     # Ch. 5, Gain & Time Constant, Sec. 5-6 (0-3)
    r"^SYNC(?:\s+[01]|\?)$",                                      # Ch. 5, Gain & Time Constant, Sec. 5-6 (0-1)
    rf"^AUXV\s+[1-4],\s*{NUM}$",                                  # Ch. 5, Aux Input/Output, Sec. 5-9
    rf"^OAUX\?\s+(?:[1-4]|{ARG})$",                               # Ch. 5, Aux Input/Output, Sec. 5-9 (1-4)
    rf"^OUTP\?\s+(?:[1-4]|{ARG})$",                               # Ch. 5, Data Transfer, Sec. 5-15 (1-4)
    rf"^OUTR\?\s+(?:[12]|{ARG})$",                                # Ch. 5, Data Transfer, Sec. 5-15 (1-2)
]

# Tektronix AFG3022B — AFG3000 Series Programmer Manual, Doc. 071-1639-03, Ch. 3
AFG_CH = rf"(?:[12]|{ARG})"
AFG_SRC = rf"SOURce{AFG_CH}"
AFG3022B_PATTERNS = IEEE488_FULL + [
    r"^SYSTem:ERRor\?$",                                          # Ch. 3, SYSTem:ERRor[:NEXT]?
    r"^SOURce[12]:PHASe:INITiate$",                               # Ch. 3, [SOURce[1|2]]:PHASe:INITiate
    rf"^OUTPut{AFG_CH}:IMPedance(?:\s+(?:{NUM}|INF(?:inity)?|MIN(?:imum)?|MAX(?:imum)?)|\?)$",
    rf"^OUTPut{AFG_CH}:STATe(?:\s+{BOOL_SCPI}|\?)$",
    rf"^{AFG_SRC}:FREQuency(?::FIXed\s+{NUM}|\?)$",
    rf"^{AFG_SRC}:FUNCtion:RAMP:SYMMetry(?:\s+{NUM}|\?)$",
    rf"^{AFG_SRC}:FUNCtion:SHAPe(?:\s+(?:SIN(?:usoid)?|SQU(?:are)?|PULS(?:e)?|RAMP|PRN(?:oise)?|DC|SINC|GAUS(?:sian)?|LOR(?:entz)?|ERIS(?:e)?|EDEC(?:ay)?|HAV(?:ersine)?|{ARG})|\?)$",
    rf"^{AFG_SRC}:PHASe:ADJust(?:\s+{NUM}(?:DEG|RAD)?|\?)$",
    rf"^{AFG_SRC}:PULSe:DCYCle(?:\s+{NUM}|\?)$",
    rf"^{AFG_SRC}:VOLTage:LEVel:IMMediate:(?:AMPLitude|OFFSet)(?:\s+{NUM}|\?)$",
    rf"^{AFG_SRC}:VOLTage:UNIT(?:\s+(?:VPP|VRMS|DBM|{ARG})|\?)$",
]

# Pfeiffer Vacuum TPG 361 (SingleGauge) — Doc. BG 5500 BEN & BG 5510 BEN (no '?')
TPG361_PATTERNS = [
    r"^AYT$",                                                     # BG 5510 BEN: Are You There? device ID
    r"^PR1$",                                                     # BG 5510 BEN: Gauge 1 pressure (PR2 is TPG 362 only)
    r"^UNI(?:,[0-5])?$",                                          # BG 5510 BEN: Pressure unit query/set (0..5)
    r"^<ENQ>$",                                                   # BG 5510 BEN: ASCII ENQ (0x05) data enquiry handshake
    r"^<ETX>$",                                                   # BG 5510 BEN: ASCII ETX (0x03) interface reset
]

# Keithley 197A / 1973A IEEE-488 DDC table consistency grammar (UNVERIFIED
# against printed Doc. 1973-901-01): F0-F5 (no F6!), R0-R7, optional X execute
K197A_DDC_PATTERN = re.compile(r"^(?:F[0-5]|R[0-7]|X)+$")
K197A_PATTERNS = [
    r"^(?:F[0-5]|R[0-7]|X)+$",                                    # Strict 1973A DDC strings (no wildcards)
]

INSTRUMENT_GRAMMARS: Dict[str, List[re.Pattern]] = {
    "LS340": [re.compile(p, re.IGNORECASE) for p in LS340_PATTERNS],
    "LS350": [re.compile(p, re.IGNORECASE) for p in LS350_PATTERNS],
    "LS_340_OR_350": [re.compile(p, re.IGNORECASE) for p in (LS340_PATTERNS + LS350_PATTERNS)],
    "LS_OR_CC34": [re.compile(p, re.IGNORECASE) for p in (LS340_PATTERNS + LS350_PATTERNS + CRYOCON34_PATTERNS)],
    "CRYOCON34": [re.compile(p, re.IGNORECASE) for p in CRYOCON34_PATTERNS],
    "K2400": [re.compile(p, re.IGNORECASE) for p in K2400_PATTERNS],
    "K2182A": [re.compile(p, re.IGNORECASE) for p in K2182A_PATTERNS],
    "K6221": [re.compile(p, re.IGNORECASE) for p in K6221_PATTERNS],
    "K6517B": [re.compile(p, re.IGNORECASE) for p in K6517B_PATTERNS],
    "K197A": [re.compile(p, re.IGNORECASE) for p in K197A_PATTERNS],
    "E4980A": [re.compile(p, re.IGNORECASE) for p in E4980A_PATTERNS],
    "ALPHA_AN": [re.compile(p, re.IGNORECASE) for p in ALPHA_AN_PATTERNS],
    "SR830": [re.compile(p, re.IGNORECASE) for p in SR830_PATTERNS],
    "AFG3022B": [re.compile(p, re.IGNORECASE) for p in AFG3022B_PATTERNS],
    "TPG361": [re.compile(p, re.IGNORECASE) for p in TPG361_PATTERNS],
    "GENERIC_VISA": [re.compile(p, re.IGNORECASE) for p in IEEE488_FULL],
}

# ---------------------------------------------------------------------------
# 1. Strictly scoped K6221 pending bench-check exceptions (untouched in pica/)
# ---------------------------------------------------------------------------

K6221_PENDING_BENCH_EXCEPTIONS: Dict[Tuple[str, str], str] = {}

# ---------------------------------------------------------------------------
# 2. Documented lab-firmware quirks, deliberate UNDOC diagnostic probes,
#    and Alpha-AN commands tagged UNVERIFIED against the proprietary manual
# ---------------------------------------------------------------------------

BENCH_QUIRK_AND_DIAGNOSTIC_EXCEPTIONS: Dict[Tuple[str, str], str] = {
    # Cryo-Con 34 Rev. 3.03A undocumented OUTPWR? firmware quirk (lab-confirmed; absent from Ed. 4 manual)
    ("T_Control_CC34_DirectControl_GUI.py", "HEATER:OUTPWR?"): "Lab Rev 3.03A firmware quirk (refuses HTRREAD?, answers HEATER:OUTPWR?)",
    ("T_Control_CC34_DirectControl_GUI.py", "AOUT:OUTPWR?"): "Lab Rev 3.03A firmware quirk (Loop 2 get_output_power/readback)",
    ("T_Control_CC34_DirectControl_GUI.py", "LOOP 1:OUTPWR?"): "Lab Rev 3.03A firmware quirk fallback probe",
    ("T_Control_CC34_DirectControl_GUI.py", "LOOP 2:OUTPWR?"): "Lab Rev 3.03A firmware quirk (Loop 2 get_output_power/readback)",
    ("RT_K6517B_CC34_T_Sensing_GUI.py", "HEATER:OUTPWR?"): "Lab Rev 3.03A firmware quirk (CRYOCON_HEATER_QUERIES)",
    ("RT_K6517B_CC34_T_Sensing_GUI.py", "LOOP {ARG}:OUTPWR?"): "Lab Rev 3.03A firmware quirk (CRYOCON_HEATER_QUERIES)",
    ("Temprature_Scan_Passive_CC34_E4980A_GUI.py", "HEATER:OUTPWR?"): "Lab Rev 3.03A firmware quirk (CRYOCON_HEATER_QUERIES)",
    ("Temprature_Scan_Passive_CC34_E4980A_GUI.py", "LOOP {ARG}:OUTPWR?"): "Lab Rev 3.03A firmware quirk (CRYOCON_HEATER_QUERIES)",
    ("Temprature_Scan_Passive_CC34_AlphaAN_GUI.py", "HEATER:OUTPWR?"): "Lab Rev 3.03A firmware quirk (CRYOCON_HEATER_QUERIES)",
    ("Temprature_Scan_Passive_CC34_AlphaAN_GUI.py", "LOOP {ARG}:OUTPWR?"): "Lab Rev 3.03A firmware quirk (CRYOCON_HEATER_QUERIES)",
    # Cryo-Con 34 deliberate read-only syntax-variation & Model 32 probes
    ("Diagnostics_CC34_GUI.py", "HEATER:OUTPWR?"): "Deliberate read-only firmware survey probe",
    ("Diagnostics_CC34_GUI.py", "INP?A"): "Deliberate read-only syntax-variation probe (CryoconSurvey._syntax)",
    ("Diagnostics_CC34_GUI.py", "INPUT ? A"): "Deliberate read-only syntax-variation probe (CryoconSurvey._syntax)",
    ("Diagnostics_CC34_GUI.py", "INPUT?A"): "Deliberate read-only syntax-variation probe (CryoconSurvey._syntax)",
    ("Sensor_Curve_Loader_CC34_GUI.py", "INPUT {ARG}:ISENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Loader_CC34_GUI.py", "INPUT {ARG}:USENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT A:ISENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT A:USENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT B:ISENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT B:USENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT C:ISENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT C:USENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT D:ISENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    ("Sensor_Curve_Viewer_CC34_GUI.py", "INPUT D:USENIX?"): "Optional Model 32 firmware probe alongside documented SENIX?",
    # Novocontrol Alpha-AN DC bias commands explicitly tagged UNVERIFIED in the two CV modules ONLY
    ("CV_AlphaAN_GUI.py", "DCE=0"): "Tagged UNVERIFIED in CV_AlphaAN_GUI.py (pending manual/bench check)",
    ("CV_AlphaAN_GUI.py", "DCE=1"): "Tagged UNVERIFIED in CV_AlphaAN_GUI.py (pending manual/bench check)",
    ("CV_AlphaAN_GUI.py", "DCV={ARG}"): "Tagged UNVERIFIED in CV_AlphaAN_GUI.py (pending manual/bench check)",
    ("CV_AlphaAN_Simple_Instrument_Control.py", "DCE=0"): "Tagged UNVERIFIED in CV_AlphaAN_Simple_Instrument_Control.py (pending manual/bench check)",
    ("CV_AlphaAN_Simple_Instrument_Control.py", "DCE=1"): "Tagged UNVERIFIED in CV_AlphaAN_Simple_Instrument_Control.py (pending manual/bench check)",
    ("CV_AlphaAN_Simple_Instrument_Control.py", "DCV={ARG}"): "Tagged UNVERIFIED in CV_AlphaAN_Simple_Instrument_Control.py (pending manual/bench check)",
}

# Novocontrol Alpha-AN commands explicitly tagged UNVERIFIED in source
# (Alpha_GPIB_Diagnostic_32bit.py Sec. 7 & safe-park/reset paths across Alpha modules).
# Checked for non-staleness in test_exception_tables_are_exact_and_non_stale().
ALPHA_AN_UNVERIFIED_COMMANDS = frozenset({
    "ZTSTAT?",
    "MBK",
    "ZCONSPL=0",
    "RSTH",
})


# ---------------------------------------------------------------------------
# AST extraction, symbol/table resolution & instrument attribution
# ---------------------------------------------------------------------------

def _recv_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _recv_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _is_file_write(call_name: str, recv: str, cls_name: str, fn_name: str) -> bool:
    if (cls_name, fn_name, call_name) in NON_VISA_METHOD_CALLS:
        return True
    if call_name != "write":
        return False
    rl = recv.lower()
    if recv in FILE_RECEIVERS or rl in FILE_RECEIVERS:
        return True
    return rl.endswith((
        "file", "files", "fh", "fp", "handle", "stream", "log", "writer",
        "stdout", "stderr", "buffer", "buf", "txt", "csv", "dat",
        "tee", "text", "widget", "console", "io", "pipe", "stdin", "diag",
    ))


def _product_join(parts_lists: Sequence[Sequence[str]], cap: int = 64) -> List[str]:
    acc = [""]
    for opts in parts_lists:
        nxt: List[str] = []
        for a in acc:
            for b in opts:
                nxt.append(a + b)
                if len(nxt) >= cap:
                    break
            if len(nxt) >= cap:
                break
        acc = nxt
    return acc


def _collect_strings(obj: Any) -> List[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, list):
        res: List[str] = []
        for x in obj:
            res.extend(_collect_strings(x))
        return res
    if isinstance(obj, dict):
        res = []
        for v in obj.values():
            res.extend(_collect_strings(v))
        return res
    return []


def _format_ctrl_token(val: Any) -> Optional[str]:
    """Map ASCII control bytes/chars used by Pfeiffer TPG 361 to explicit tokens."""
    if val in (b"\x05", "\x05"):
        return "<ENQ>"
    if val in (b"\x03", "\x03"):
        return "<ETX>"
    return None


def _eval_structured(
    node: ast.AST,
    local_env: Dict[str, Any],
    cls_env: Dict[str, Any],
    mod_env: Dict[str, Any],
    depth: int = 0,
) -> Any:
    """Evaluate constants, f-strings, lists, tuples, dicts, and list comps."""
    if depth > 8:
        return None
    if isinstance(node, ast.Constant):
        ctrl = _format_ctrl_token(node.value)
        if ctrl is not None:
            return ctrl
        return node.value if isinstance(node.value, (str, int, float)) else None
    if isinstance(node, ast.JoinedStr):
        res = _resolve_expr(node, local_env, cls_env, mod_env, depth + 1)
        if not res:
            return None
        return res[0] if len(res) == 1 else res
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [_eval_structured(e, local_env, cls_env, mod_env, depth + 1) for e in node.elts]
    if isinstance(node, ast.Dict):
        out: Dict[Any, Any] = {}
        for k, v in zip(node.keys, node.values):
            kv = _eval_structured(k, local_env, cls_env, mod_env, depth + 1) if k is not None else None
            if isinstance(kv, (str, int, float, type(None))):
                out[kv] = _eval_structured(v, local_env, cls_env, mod_env, depth + 1)
        return out
    if isinstance(node, ast.ListComp):
        r = _resolve_expr(node.elt, local_env, cls_env, mod_env, depth + 1)
        return r if r else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_structured(node.left, local_env, cls_env, mod_env, depth + 1)
        right = _eval_structured(node.right, local_env, cls_env, mod_env, depth + 1)
        if isinstance(left, list) and isinstance(right, list):
            return left + right
    if isinstance(node, ast.Name):
        if node.id in local_env:
            return local_env[node.id]
        if node.id in cls_env:
            return cls_env[node.id]
        if node.id in mod_env:
            return mod_env[node.id]
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
        if node.attr in cls_env:
            return cls_env[node.attr]
        if node.attr == "heater_query" and "HEATER_READ_CANDIDATES" in cls_env:
            return cls_env["HEATER_READ_CANDIDATES"]
    if isinstance(node, ast.Subscript):
        container = _eval_structured(node.value, local_env, cls_env, mod_env, depth + 1)
        if container is not None:
            if isinstance(node.slice, ast.Constant) and isinstance(container, dict) and node.slice.value in container:
                return container[node.slice.value]
            if isinstance(container, dict):
                return list(container.values())
            if isinstance(container, list):
                return container
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "list" and node.args:
        return _eval_structured(node.args[0], local_env, cls_env, mod_env, depth + 1)
    return None


def _resolve_expr(
    node: ast.AST,
    local_env: Dict[str, Any],
    cls_env: Dict[str, Any],
    mod_env: Dict[str, Any],
    depth: int = 0,
) -> Optional[List[str]]:
    """Resolve an AST expression to all concrete/templated command strings."""
    if depth > 8:
        return None
    if isinstance(node, ast.Constant):
        ctrl = _format_ctrl_token(node.value)
        if ctrl is not None:
            return [ctrl]
        return [node.value] if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        part_lists: List[List[str]] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                part_lists.append([v.value])
            elif isinstance(v, ast.FormattedValue):
                sub = _resolve_expr(v.value, local_env, cls_env, mod_env, depth + 1)
                if sub and len(sub) <= 16 and all(isinstance(s, str) for s in sub):
                    part_lists.append(sub)
                else:
                    part_lists.append(["{ARG}"])
            else:
                part_lists.append(["{ARG}"])
        return _product_join(part_lists)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve_expr(node.left, local_env, cls_env, mod_env, depth + 1)
        right = _resolve_expr(node.right, local_env, cls_env, mod_env, depth + 1)
        if left and right:
            return _product_join([left, right])
        if left:
            return [x + "{ARG}" for x in left]
        if right:
            return ["{ARG}" + x for x in right]
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        left = _resolve_expr(node.left, local_env, cls_env, mod_env, depth + 1)
        if left:
            return [re.sub(r"%[-+0-9.*]*[sdfegEFGXxo]", "{ARG}", s) for s in left]
        return None
    if isinstance(node, ast.IfExp):
        body = _resolve_expr(node.body, local_env, cls_env, mod_env, depth + 1)
        orelse = _resolve_expr(node.orelse, local_env, cls_env, mod_env, depth + 1)
        if body and orelse:
            return list(dict.fromkeys(body + orelse))
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        attr = node.func.attr
        # Cryo-Con 34 DirectControl helper: self._loop(1) -> LOOP 1 / HEATER, self._loop(loop) -> LOOP 1/2 / HEATER/AOUT
        if attr == "_loop" and isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
            if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == 1:
                return ["LOOP 1", "HEATER"]
            return ["LOOP 1", "LOOP 2", "HEATER", "AOUT"]
        if attr == "format":
            base = _resolve_expr(node.func.value, local_env, cls_env, mod_env, depth + 1)
            if base:
                return [re.sub(r"\{[^}]*\}", "{ARG}", s) for s in base]
        if attr in ("strip", "lstrip", "rstrip", "upper", "lower", "encode"):
            return _resolve_expr(node.func.value, local_env, cls_env, mod_env, depth + 1)
        if attr == "join" and node.args:
            sep = _resolve_expr(node.func.value, local_env, cls_env, mod_env, depth + 1)
            if sep and len(sep) == 1:
                arg0 = node.args[0]
                if isinstance(arg0, (ast.List, ast.Tuple)):
                    items = [
                        _resolve_expr(el, local_env, cls_env, mod_env, depth + 1) or ["{ARG}"]
                        for el in arg0.elts
                    ]
                    if items:
                        seq: List[List[str]] = []
                        for i, it in enumerate(items):
                            if i:
                                seq.append([sep[0]])
                            seq.append(it)
                        return _product_join(seq)
                elif isinstance(arg0, ast.Name) and arg0.id in local_env:
                    vals = _collect_strings(local_env[arg0.id])
                    if vals:
                        return [sep[0].join(vals)]
    if isinstance(node, ast.Name):
        for env in (local_env, cls_env, mod_env):
            if node.id in env:
                vals = _collect_strings(env[node.id])
                if vals:
                    return vals
        return None
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
        if node.attr in cls_env:
            vals = _collect_strings(cls_env[node.attr])
            if vals:
                return vals
        if node.attr == "heater_query" and "HEATER_READ_CANDIDATES" in cls_env:
            vals = _collect_strings(cls_env["HEATER_READ_CANDIDATES"])
            if vals:
                return vals
    if isinstance(node, ast.Subscript):
        container = _eval_structured(node.value, local_env, cls_env, mod_env, depth + 1)
        if container is not None:
            if isinstance(node.slice, ast.Constant) and isinstance(container, dict) and node.slice.value in container:
                vals = _collect_strings(container[node.slice.value])
                return vals if vals else None
            vals = _collect_strings(container)
            return vals if vals else None
    return None


def _classify_instrument(
    rel_path: str,
    cls_name: str,
    func_name: str,
    recv: str,
    call_name: str = "",
) -> str:
    p = rel_path.replace("\\", "/")
    c = cls_name or ""
    r = recv or ""
    rl = r.lower()
    fn = func_name or ""

    # 1. Explicit wrapper / helper call names with unambiguous targets
    if call_name in ("_ser_write", "ser_write", "ser_query", "_ser_query"):
        return "K2182A"
    if call_name == "auto_function":
        return "SR830"
    if call_name == "_gauge_query":
        return "TPG361"
    if call_name in ("_ls_write", "_ls_query"):
        return "LS340" if ("L340" in p or "l340" in p) else "LS350"
    if fn == "open_cryocon_session":
        return "CRYOCON34"
    if fn in ("safe_shutdown", "safe_shutdown_all") and r == "keithley":
        return "K6221"

    # 2. Combined_Backend thermal kill / heater verify / Cryo-Con link
    if c == "Combined_Backend" and (
        fn in ("check_safety_kill", "_verify_heater_range_off")
        or (r == "link" and "CC34" in p)
    ):
        if "CC34" in p:
            return "CRYOCON34"
        if "L340" in p:
            return "LS340"
        return "LS350"

    # 3. Generic VISA bus scans & launcher/utility multi-controller probes
    if fn == "_gauge_query":
        return "TPG361"
    if p in (
        "pica/main_v2.py",
        "pica/utils/VISA_Instrument_Scanner_GUI.py",
    ):
        return "LS_OR_CC34"
    if "/utils/" in p:
        return "GENERIC_VISA"
    if r == "dev" and ("scan" in fn.lower() or "GUI" in c):
        return "GENERIC_VISA"
    if c == "" and r == "inst" and any(k in fn.lower() for k in ("scan", "probe", "idn", "identify")):
        return "GENERIC_VISA"

    # 4. Explicit backend class names for Lake Shore / K197A before generic receivers
    if "LS350" in c or "Lakeshore350" in c:
        return "LS350"
    if "LS340" in c or "Lakeshore340" in c:
        return "LS340"
    if "197A" in c:
        return "K197A"

    # 5. Explicit multi-instrument receiver names
    if "k2182" in rl or r == "v_inst":
        return "K2182A"
    if "k6221" in rl or r in ("k_inst", "self.session", "safe_session"):
        return "K6221"
    if "k2400" in rl:
        return "K2400"
    if "cryocon" in rl:
        return "CRYOCON34"
    if "lakeshore" in rl or "temp_controller" in rl:
        return "LS340" if ("L340" in p or "l340" in p) else "LS350"
    if "alpha" in rl:
        return "ALPHA_AN"

    # 6. Remaining backend / driver class names
    if "Cryocon" in c:
        return "CRYOCON34"
    if "E4980A" in c or c in ("LCR_Backend", "TimeScan_Backend"):
        return "E4980A"
    if "Alpha" in c:
        return "ALPHA_AN"
    if "SR830" in c:
        return "SR830"
    if "K6221" in c:
        return "K6221"
    if "K2400" in c or "Keithley2400" in c or c in ("SweepWorker", "WorkerBase"):
        return "K2400"
    if "Keithley6517B" in c or "K6517B" in c:
        return "K6517B"
    if "AFG3022B" in c:
        return "AFG3022B"
    if "PressureMonitor" in c:
        return "TPG361"
    if "Probe_Thermometer_Backend" in c:
        return "LS_OR_CC34"
    if "Lakeshore" in c or "/lakeshore/" in p:
        if "L340_L350" in p:
            return "LS_340_OR_350"
        if "L340" in p and "L350" not in p:
            return "LS340"
        if "L350" in p and "L340" not in p:
            return "LS350"
        if "CCR" in p:
            return "LS_340_OR_350"
        return "LS350"

    # 7. Directory fallback
    if "/cryocon/" in p:
        return "CRYOCON34"
    if "/k6517b/" in p:
        return "K6517B"
    if "/delta_mode/" in p or "/k6221_2182/" in p or "/k6221_k197a/" in p or "/staging/" in p:
        return "K6221"
    if "/k2400" in p:
        return "K2400"
    if "/k197a/" in p:
        return "K197A"
    if "/keysight/" in p:
        return "E4980A"
    if "/novocontrol/" in p:
        return "ALPHA_AN"
    if "/tektronix/" in p:
        return "AFG3022B"
    if "/pfeiffer/" in p:
        return "TPG361"
    if "/sr830/" in p:
        return "SR830"
    return f"UNKNOWN({p}|{c}|{r})"


def _split_compound_commands(cmd: str, instrument: str = "") -> List[str]:
    """Split semicolon-chained SCPI commands outside quotes.

    For Cryo-Con 34 compound commands (e.g. ``LOOP 1:PGAIN 10;IGAIN 2;DGAIN 3``
    or ``INPUT A:ALARM:HIGHEST 350;LOWEST 10``), subsequent bare tokens inherit
    the preceding subsystem header prefix per the Model 34 User's Guide.
    """
    parts: List[str] = []
    cur: List[str] = []
    in_sq = False
    in_dq = False
    for ch in cmd:
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            cur.append(ch)
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
            cur.append(ch)
        elif ch == ";" and not in_sq and not in_dq:
            tok = "".join(cur).strip()
            if tok:
                parts.append(tok)
            cur = []
        else:
            cur.append(ch)
    tok = "".join(cur).strip()
    if tok:
        parts.append(tok)

    if instrument == "CRYOCON34" and len(parts) > 1:
        expanded: List[str] = []
        prefix = ""
        for p in parts:
            if ":" in p:
                # Keep everything up to the last colon of the header path
                colon_idx = p.rfind(":")
                if colon_idx != -1:
                    # Guard against colon inside quoted string
                    before_space = p.split()[0] if ":" in p.split()[0] else p[:colon_idx + 1]
                    prefix = before_space[: before_space.rfind(":") + 1]
                expanded.append(p)
            elif prefix and not p.startswith("*") and p.upper() not in ("STOP", "CONTROL"):
                expanded.append(prefix + p)
            else:
                expanded.append(p)
        return expanded

    return parts


def _unwrap_k6221_serial_send(cmd: str) -> Optional[str]:
    """Extract the inner 2182A command from ``SYST:COMM:SER:SEND "..."``.

    Single quotes are unwrapped too, so the inner command is still checked;
    K6221_PATTERNS is what rejects them."""
    m = re.match(r"^:?SYST(?:em)?:COMM(?:unicate)?:SER(?:ial)?:SEND\s+(['\"])(.*)\1$", cmd, re.IGNORECASE)
    if not m:
        return None
    inner = m.group(2).strip()
    return None if inner == "{ARG}" else inner


def _matches_instrument(instrument: str, cmd: str) -> bool:
    patterns = INSTRUMENT_GRAMMARS.get(instrument)
    if not patterns:
        return False
    return any(rx.match(cmd) for rx in patterns)


def _iter_scanned_module_paths() -> List[str]:
    """Return all Python modules under pica/ that send instrument commands."""
    extra_included = {
        "pica/main_v2.py",
        "pica/utils/Diagnostics_Comms_Interfaces_GUI.py",
        "pica/utils/GPIB_Address_Book_GUI.py",
        "pica/utils/GPIB_Instrument_Scanner_GUI.py",
        "pica/utils/GPIB_Scanner_32bit_CLI.py",
        "pica/utils/GPIB_Scanner_32bit_GUI.py",
        "pica/utils/GPIB_VISA_InterfaceTest_Simple_Instrument_Control.py",
        "pica/utils/VISA_Instrument_Scanner_GUI.py",
    }
    paths = []
    for path in sorted(glob.glob(os.path.join(PICA_DIR, "**", "*.py"), recursive=True)):
        rel = os.path.relpath(path, REPO_ROOT).replace("\\", "/")
        if os.path.basename(rel) == "__init__.py":
            continue
        if rel in extra_included:
            paths.append(path)
            continue
        if any(seg in rel for seg in ("/utils/", "/PPMS/", "/staging/")) or rel.count("/") == 1:
            continue
        paths.append(path)
    return paths


def _extract_commands_from_source(
    src: str,
    rel: str,
) -> Tuple[List[Tuple[str, int, str, str, str]], List[Tuple[str, int, str, str, str, str]]]:
    """Parse one source file and return (resolved_records, unresolved_calls)."""
    tree = ast.parse(src, filename=rel)
    resolved: List[Tuple[str, int, str, str, str]] = []
    unresolved: List[Tuple[str, int, str, str, str, str]] = []

    mod_env: Dict[str, Any] = {}
    for st in tree.body:
        if isinstance(st, ast.Assign):
            v = _eval_structured(st.value, {}, {}, mod_env)
            if v is not None:
                for t in st.targets:
                    if isinstance(t, ast.Name):
                        mod_env[t.id] = v
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None:
            v = _eval_structured(st.value, {}, {}, mod_env)
            if v is not None:
                mod_env[st.target.id] = v

    def walk_func(fn_node: ast.AST, cls_name: str, cls_env: Dict[str, Any]) -> None:
        assert isinstance(fn_node, (ast.FunctionDef, ast.AsyncFunctionDef))
        params: Set[str] = {
            a.arg for a in fn_node.args.args + fn_node.args.kwonlyargs
            if a.arg not in ("self", "cls")
        }
        if fn_node.args.vararg:
            params.add(fn_node.args.vararg.arg)
        param_aliases: Set[str] = set(params)
        local_env: Dict[str, Any] = {}

        def is_param_derived(node: ast.AST) -> bool:
            if isinstance(node, ast.Name) and node.id in param_aliases:
                return True
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in param_aliases:
                return True
            return False

        def expr_references_param(node: ast.AST) -> bool:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and sub.id in param_aliases:
                    return True
            return False

        def resolve_iter_rows(iter_node: ast.AST) -> Optional[List[Any]]:
            if (
                isinstance(iter_node, ast.Call)
                and isinstance(iter_node.func, ast.Name)
                and iter_node.func.id == "enumerate"
                and iter_node.args
            ):
                inner = resolve_iter_rows(iter_node.args[0])
                return [[i, row] for i, row in enumerate(inner)] if inner is not None else None
            if (
                isinstance(iter_node, ast.Call)
                and isinstance(iter_node.func, ast.Attribute)
                and iter_node.func.attr in ("items", "values", "keys")
            ):
                obj = _eval_structured(iter_node.func.value, local_env, cls_env, mod_env)
                if isinstance(obj, dict):
                    if iter_node.func.attr == "items":
                        return [[k, val] for k, val in obj.items()]
                    if iter_node.func.attr == "values":
                        return list(obj.values())
                    return list(obj.keys())
            obj = _eval_structured(iter_node, local_env, cls_env, mod_env)
            if isinstance(obj, list):
                return obj
            if isinstance(obj, dict):
                return list(obj.keys())
            return None

        def bind_target(tgt: ast.AST, rows: List[Any]) -> None:
            if isinstance(tgt, ast.Name):
                prev = local_env.get(tgt.id, [])
                if not isinstance(prev, list):
                    prev = [prev]
                local_env[tgt.id] = prev + list(rows)
            elif isinstance(tgt, (ast.Tuple, ast.List)):
                for idx, sub in enumerate(tgt.elts):
                    col = [r[idx] for r in rows if isinstance(r, list) and idx < len(r)]
                    if col:
                        bind_target(sub, col)

        def check_call(node: ast.Call) -> None:
            fn = node.func
            call_name = (
                fn.attr if isinstance(fn, ast.Attribute)
                else (fn.id if isinstance(fn, ast.Name) else "")
            )
            cmd_arg: Optional[ast.AST] = None
            recv = ""
            if call_name in POS0_CALL_NAMES and node.args:
                recv = _recv_name(fn.value) if isinstance(fn, ast.Attribute) else ""
                if _is_file_write(call_name, recv, cls_name, fn_node.name):
                    return
                # NI-488.2 2-arg write(handle, cmd) (e.g. gpib.write(ud, "*IDN?"))
                if (
                    call_name == "write"
                    and len(node.args) >= 2
                    and _resolve_expr(node.args[0], local_env, cls_env, mod_env) is None
                    and _resolve_expr(node.args[1], local_env, cls_env, mod_env) is not None
                ):
                    cmd_arg = node.args[1]
                else:
                    cmd_arg = node.args[0]
            elif call_name == "ask" and isinstance(fn, ast.Attribute) and node.args:
                recv = _recv_name(fn.value)
                cmd_arg = node.args[0]
            elif call_name in POS1_CALL_NAMES and len(node.args) >= 2:
                recv = _recv_name(node.args[0])
                cmd_arg = node.args[1]
            elif call_name == "_paced" and len(node.args) >= 2 and isinstance(node.args[0], ast.Attribute):
                if node.args[0].attr in ("write", "query", "query_ascii_values"):
                    recv = _recv_name(node.args[0].value)
                    cmd_arg = node.args[1]
                else:
                    return
            else:
                return

            vals = _resolve_expr(cmd_arg, local_env, cls_env, mod_env)
            if vals:
                inst = _classify_instrument(rel, cls_name, fn_node.name, recv, call_name)
                for raw in vals:
                    s = raw.strip()
                    if (
                        not s
                        or "\n" in s
                        or s.startswith((
                            "#", "---", "===", "Time", "Temp", "Voltage",
                            "Current", "Freq", "Date", "Sample", "Step",
                            "{ARG}\t", "{ARG},",
                        ))
                    ):
                        continue
                    for part in _split_compound_commands(s, inst):
                        resolved.append((rel, node.lineno, fn_node.name, inst, part))
                        if inst == "K6221":
                            inner = _unwrap_k6221_serial_send(part)
                            if inner:
                                for inner_part in _split_compound_commands(inner, "K2182A"):
                                    resolved.append((rel, node.lineno, fn_node.name, "K2182A", inner_part))
            else:
                if is_param_derived(cmd_arg):
                    return
                if (rel, cls_name, fn_node.name) in VERIFIED_TABLE_DISPATCHERS:
                    return
                unresolved.append((
                    rel,
                    node.lineno,
                    cls_name,
                    fn_node.name,
                    f"{recv}.{call_name}" if recv else call_name,
                    ast.unparse(cmd_arg)[:80],
                ))

        def walk_block(stmts: Sequence[ast.stmt]) -> None:
            for st in stmts:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    walk_func(st, cls_name, cls_env)
                    continue
                if isinstance(st, ast.Assign):
                    v = _eval_structured(st.value, local_env, cls_env, mod_env)
                    if v is None:
                        v = _resolve_expr(st.value, local_env, cls_env, mod_env)
                    if v is None and expr_references_param(st.value):
                        for t in st.targets:
                            if isinstance(t, ast.Name):
                                param_aliases.add(t.id)
                    if v is not None:
                        for t in st.targets:
                            if isinstance(t, ast.Name):
                                prev = local_env.get(t.id)
                                if prev is None:
                                    local_env[t.id] = v
                                else:
                                    # Accumulate across if/elif/else branches without dropping earlier values
                                    prev_list = prev if isinstance(prev, list) else [prev]
                                    new_items = v if isinstance(v, list) else [v]
                                    merged = list(prev_list)
                                    for item in new_items:
                                        if item not in merged:
                                            merged.append(item)
                                    local_env[t.id] = merged
                elif isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name):
                    tid = st.target.id
                    rhs_struct = _eval_structured(st.value, local_env, cls_env, mod_env)
                    rhs_strs = _resolve_expr(st.value, local_env, cls_env, mod_env)
                    prev = local_env.get(tid)
                    # String += suffix concatenates; list += [...] extends
                    if isinstance(prev, str) and rhs_strs:
                        local_env[tid] = [prev + r for r in rhs_strs]
                    elif isinstance(prev, list) and prev and all(isinstance(x, str) for x in prev) and rhs_strs and not isinstance(st.value, (ast.List, ast.Tuple)):
                        local_env[tid] = _product_join([prev, rhs_strs])
                    elif rhs_struct is not None:
                        base_list = prev if isinstance(prev, list) else ([] if prev is None else [prev])
                        local_env[tid] = base_list + (rhs_struct if isinstance(rhs_struct, list) else [rhs_struct])
                    elif rhs_strs:
                        base_list = prev if isinstance(prev, list) else ([] if prev is None else [prev])
                        local_env[tid] = base_list + rhs_strs
                elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Call):
                    c = st.value
                    if (
                        isinstance(c.func, ast.Attribute)
                        and c.func.attr == "append"
                        and isinstance(c.func.value, ast.Name)
                        and c.args
                    ):
                        v = _eval_structured(c.args[0], local_env, cls_env, mod_env)
                        if v is None:
                            v = _resolve_expr(c.args[0], local_env, cls_env, mod_env)
                        if v is not None:
                            prev = local_env.get(c.func.value.id, [])
                            if not isinstance(prev, list):
                                prev = [prev]
                            local_env[c.func.value.id] = prev + (v if isinstance(v, list) else [v])
                elif isinstance(st, ast.For):
                    it = st.iter
                    if (
                        isinstance(it, ast.Call)
                        and isinstance(it.func, ast.Name)
                        and it.func.id == "enumerate"
                        and it.args
                    ):
                        it = it.args[0]
                    if is_param_derived(it):
                        for sub in ast.walk(st.target):
                            if isinstance(sub, ast.Name):
                                param_aliases.add(sub.id)
                    else:
                        rows = resolve_iter_rows(st.iter)
                        if rows:
                            bind_target(st.target, rows)

                def visit_exprs(node: ast.AST) -> None:
                    if isinstance(node, ast.Call):
                        check_call(node)
                    for child in ast.iter_child_nodes(node):
                        if not isinstance(child, (ast.stmt, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            visit_exprs(child)

                visit_exprs(st)

                for field in ("body", "orelse", "finalbody"):
                    blk = getattr(st, field, None)
                    if isinstance(blk, list):
                        walk_block(blk)
                if isinstance(st, ast.Try):
                    for h in st.handlers:
                        walk_block(h.body)

        walk_block(fn_node.body)

    for st in tree.body:
        if isinstance(st, ast.ClassDef):
            cls_env: Dict[str, Any] = {}
            for item in st.body:
                if isinstance(item, ast.Assign):
                    v = _eval_structured(item.value, {}, cls_env, mod_env)
                    if v is not None:
                        for t in item.targets:
                            if isinstance(t, ast.Name):
                                cls_env[t.id] = v
            for item in st.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    walk_func(item, st.name, cls_env)
        elif isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            walk_func(st, "", {})

    return resolved, unresolved


@functools.lru_cache(maxsize=1)
def _collect_all_commands() -> Tuple[
    Tuple[Tuple[str, int, str, str, str], ...],
    Tuple[Tuple[str, int, str, str, str, str], ...],
]:
    all_resolved: List[Tuple[str, int, str, str, str]] = []
    all_unresolved: List[Tuple[str, int, str, str, str, str]] = []
    for path in _iter_scanned_module_paths():
        rel = os.path.relpath(path, REPO_ROOT).replace("\\", "/")
        with open(path, encoding="utf-8", errors="replace") as fh:
            src = fh.read()
        res, unres = _extract_commands_from_source(src, rel)
        all_resolved.extend(res)
        all_unresolved.extend(unres)
    return tuple(all_resolved), tuple(all_unresolved)


def _is_allowed_exception(base: str, inst: str, cmd: str) -> bool:
    if (base, cmd) in K6221_PENDING_BENCH_EXCEPTIONS:
        return True
    if (base, cmd) in BENCH_QUIRK_AND_DIAGNOSTIC_EXCEPTIONS:
        return True
    if inst == "ALPHA_AN" and cmd in ALPHA_AN_UNVERIFIED_COMMANDS:
        return True
    return False


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_no_unresolved_scpi_calls():
    """Every instrument I/O call across pica/ must resolve statically (zero silent skips)."""
    records, unresolved = _collect_all_commands()
    assert len(records) > 5000, f"Expected >5000 resolved SCPI call sites, found {len(records)}"
    assert not unresolved, (
        f"Found {len(unresolved)} unresolved instrument I/O call(s):\n  "
        + "\n  ".join(f"{r}:{ln} [{c}.{f}] {call}({expr})" for r, ln, c, f, call, expr in unresolved[:30])
    )


def test_all_pica_scpi_commands_match_instrument_manual():
    """Every resolved SCPI/instrument command in pica/ must exist in its target
    instrument's official manual (or the explicit, non-stale exception tables)."""
    records, _ = _collect_all_commands()
    violations: List[str] = []
    for rel, lineno, _fn_name, inst, cmd in records:
        base = os.path.basename(rel)
        if _is_allowed_exception(base, inst, cmd):
            continue
        if not _matches_instrument(inst, cmd):
            ref = MANUAL_REFERENCES.get(inst, inst)
            violations.append(
                f"{rel}:{lineno} [{inst}] command {cmd!r} not verified in manual ({ref})"
            )

    assert not violations, (
        f"Found {len(violations)} SCPI command(s) not verified in the target "
        f"instrument's official manual:\n  " + "\n  ".join(violations[:40])
    )


def test_exception_tables_are_exact_and_non_stale():
    """Every entry in K6221_PENDING_BENCH_EXCEPTIONS and
    BENCH_QUIRK_AND_DIAGNOSTIC_EXCEPTIONS must match an active site in pica/."""
    records, _ = _collect_all_commands()
    seen_pairs = {(os.path.basename(rel), cmd) for rel, _, _, _, cmd in records}

    stale_k6221 = [pair for pair in K6221_PENDING_BENCH_EXCEPTIONS if pair not in seen_pairs]
    assert not stale_k6221, f"Stale K6221 exceptions (remove from allowlist): {stale_k6221}"

    stale_quirks = [pair for pair in BENCH_QUIRK_AND_DIAGNOSTIC_EXCEPTIONS if pair not in seen_pairs]
    assert not stale_quirks, f"Stale bench/diagnostic exceptions: {stale_quirks}"

    seen_alpha_cmds = {cmd for _, _, _, inst, cmd in records if inst == "ALPHA_AN"}
    stale_alpha = [cmd for cmd in ALPHA_AN_UNVERIFIED_COMMANDS if cmd not in seen_alpha_cmds]
    assert not stale_alpha, f"Stale ALPHA_AN_UNVERIFIED_COMMANDS entries: {stale_alpha}"


def test_the_cryocon_settings_test_commands_conform():
    """CryoconSettingsTest builds its writes from what it read, so the
    extractor cannot see them. Build them and check them here."""
    from pica.cryocon import Diagnostics_CC34_GUI as diag

    found = {"HEATER:PGAIN?": "0.500000", "HEATER:IGAIN?": "1.000000",
             "HEATER:DGAIN?": "1.000000", "HEATER:RATE?": "1.000000",
             "HEATER:SETPT?": "330.000000K", "HEATER:RANGE?": "5.0W",
             "HEATER:PMANUAL?": "100", "HEATER:TYPE?": "RAMPT",
             "AOUT:SETPT?": "100.000000K", "AOUT:TYPE?": "RAMPP"}
    for load in ("50", "25"):
        link = type("Link", (), {"query": lambda self, _c, reply=load: reply})()
        test = diag.CryoconSettingsTest(link, None, None)
        test.before = {probe: ("OK", raw) for probe, raw in found.items()}
        commands = [command for _what, command, _checks in test._cases()]
        assert len(commands) == 9, commands
        for command in commands + test._restore_recipe(test.before):
            assert diag.CryoconWriteGate.is_allowed(command), command
            for part in _split_compound_commands(command, "CRYOCON34"):
                assert _matches_instrument("CRYOCON34", part), (command, part)


def test_command_tables_and_dispatchers_conform_to_manual():
    """Verify every command table feeding the VERIFIED_TABLE_DISPATCHERS and
    parameterized filter helpers (SR830 SETTABLE, K6221 diagnostic test plan,
    CC34 heater query tables, K2182A direct & Delta filter helpers)."""
    # 1. SR830 Comms_SR830 SETTABLE & SETTINGS_QUERIES (GUI + CLI)
    for rel in (
        "pica/lockin/sr830/Comms_SR830_GUI.py",
        "pica/lockin/sr830/Instrument_Control/Comms_SR830_Instrument_Control.py",
    ):
        with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=rel)
        settable_found = False
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SETTABLE" for t in node.targets):
                settable_found = True
                assert isinstance(node.value, ast.Dict)
                for val in node.value.values:
                    assert isinstance(val, ast.Tuple) and isinstance(val.elts[0], ast.Constant)
                    mnem = str(val.elts[0].value)
                    sample = f"{mnem}0" if mnem.endswith(",") else f"{mnem} 1"
                    assert _matches_instrument("SR830", sample), (
                        f"Invalid SR830 SETTABLE mnemonic {mnem!r} in {rel}"
                    )
        assert settable_found, f"SETTABLE table missing in {rel}"

    # 2. Diagnostics_K6221_Compliance_GUI.py build_test_plan() commands
    diag_rel = "pica/keithley/delta_mode/Diagnostics_K6221_Compliance_GUI.py"
    with open(os.path.join(REPO_ROOT, diag_rel), encoding="utf-8") as fh:
        diag_tree = ast.parse(fh.read(), filename=diag_rel)
    allowed_diag_k6221_prot = {"SOUR:DELT:PROT 10", "SOUR:DELT:PROT?", "SOUR:DELT:PROT 7"}
    plan_cmds_checked = 0
    for node in ast.walk(diag_tree):
        if isinstance(node, ast.Dict):
            kv = {}
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    kv[k.value] = v
            for key in ("command", "verify_query"):
                if key in kv and isinstance(kv[key], ast.Constant) and isinstance(kv[key].value, str):
                    cmd = kv[key].value.strip()
                    plan_cmds_checked += 1
                    if cmd in allowed_diag_k6221_prot:
                        continue
                    assert _matches_instrument("K6221", cmd), (
                        f"Unverified K6221 command {cmd!r} in {diag_rel} test plan"
                    )
                    inner = _unwrap_k6221_serial_send(cmd)
                    if inner:
                        for inner_part in _split_compound_commands(inner, "K2182A"):
                            plan_cmds_checked += 1
                            assert _matches_instrument("K2182A", inner_part), (
                                f"Unverified K2182A inner command {inner_part!r} in {diag_rel} test plan"
                            )
            for skey in ("verify_ser_query", "ser_payload"):
                if skey in kv and isinstance(kv[skey], ast.Constant) and isinstance(kv[skey].value, str):
                    scmd = kv[skey].value.strip()
                    plan_cmds_checked += 1
                    assert _matches_instrument("K2182A", scmd), (
                        f"Unverified K2182A {skey} {scmd!r} in {diag_rel} test plan"
                    )
    assert plan_cmds_checked >= 12, f"Expected >=12 commands in K6221 diagnostic plan, got {plan_cmds_checked}"

    # 3. K2182A direct & Delta filter helpers (configure_k2182_filters / configure_delta_filters)
    filter_helpers = 0
    for path in _iter_scanned_module_paths():
        with open(path, encoding="utf-8", errors="replace") as fh:
            src = fh.read()
        if "def configure_k2182_filters(" not in src and "def configure_delta_filters(" not in src:
            continue
        filter_helpers += 1
        tree = ast.parse(src, filename=path)
        tags: List[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in ("configure_k2182_filters", "configure_delta_filters"):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.For) and isinstance(sub.iter, ast.Tuple):
                        for elt in sub.iter.elts:
                            if isinstance(elt, ast.Tuple) and elt.elts and isinstance(elt.elts[0], ast.Constant) and isinstance(elt.elts[0].value, str):
                                tags.append(elt.elts[0].value)
        assert tags, f"No filter tags found in {path}"
        for tag in tags:
            assert _matches_instrument("K2182A", f":SENS:VOLT:CHAN1:{tag}?"), f"Bad K2182A tag {tag!r} in {path}"
            assert _matches_instrument("K2182A", f":SENS:VOLT:CHAN1:{tag} ON"), f"Bad K2182A tag {tag!r} in {path}"
    assert filter_helpers >= 18, f"Expected >=18 K2182A/Delta filter helpers, found {filter_helpers}"

    # 4. Cryo-Con 34 DirectControl HEATER_READ_CANDIDATES (documented + known lab quirk)
    cc34_dc = os.path.join(REPO_ROOT, "pica/cryocon/T_Control_CC34_DirectControl_GUI.py")
    with open(cc34_dc, encoding="utf-8") as fh:
        cc34_src = fh.read()
    m = re.search(r"HEATER_READ_CANDIDATES\s*=\s*\(([^)]+)\)", cc34_src)
    assert m, "HEATER_READ_CANDIDATES missing in T_Control_CC34_DirectControl_GUI.py"
    cands = [tok.strip().strip("'\"") for tok in m.group(1).split(",") if tok.strip()]
    assert cands, "Empty HEATER_READ_CANDIDATES"
    for cand in cands:
        if cand == "OUTPWR?":
            continue  # Explicitly tracked lab Rev 3.03A quirk in BENCH_QUIRK_AND_DIAGNOSTIC_EXCEPTIONS
        assert _matches_instrument("CRYOCON34", f"LOOP 1:{cand}"), f"Invalid Cryo-Con candidate {cand!r}"
        assert _matches_instrument("CRYOCON34", f"HEATER:{cand}"), f"Invalid Cryo-Con candidate {cand!r}"

    # 5. Cryo-Con 34 Diagnostics & DirectControl probe tables (per-file assertions!)
    cc34_probe_specs = (
        ("pica/cryocon/Diagnostics_CC34_GUI.py", "CC34_PROBES", "CC34_CHANNEL_PROBES"),
        ("pica/cryocon/T_Control_CC34_DirectControl_GUI.py", "CC34_SELF_TEST_PROBES", "CC34_SELF_TEST_CHANNEL_PROBES"),
    )
    for rel, main_tbl, ch_tbl in cc34_probe_specs:
        with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as fh:
            ptree = ast.parse(fh.read(), filename=rel)
        file_doc_checked = 0
        file_ch_checked = 0
        for node in ptree.body:
            if not isinstance(node, ast.Assign):
                continue
            for tgt in node.targets:
                if not isinstance(tgt, ast.Name):
                    continue
                if tgt.id == main_tbl:
                    assert isinstance(node.value, (ast.List, ast.Tuple))
                    for elt in node.value.elts:
                        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 3:
                            if all(isinstance(elt.elts[i], ast.Constant) and isinstance(elt.elts[i].value, str) for i in (1, 2)):
                                cmd_s = elt.elts[1].value.strip()
                                tag_s = elt.elts[2].value.strip().upper()
                                if tag_s == "DOC":
                                    file_doc_checked += 1
                                    assert _matches_instrument("CRYOCON34", cmd_s), (
                                        f"DOC-tagged Cryo-Con probe {cmd_s!r} in {rel} ({main_tbl}) failed manual grammar"
                                    )
                elif tgt.id == ch_tbl:
                    assert isinstance(node.value, (ast.List, ast.Tuple))
                    for elt in node.value.elts:
                        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 2:
                            if all(isinstance(elt.elts[i], ast.Constant) and isinstance(elt.elts[i].value, str) for i in (0, 1)):
                                cmd_s = elt.elts[0].value.strip().replace("{ch}", "A")
                                tag_s = elt.elts[1].value.strip().upper()
                                if tag_s == "DOC":
                                    file_ch_checked += 1
                                    assert _matches_instrument("CRYOCON34", cmd_s), (
                                        f"DOC-tagged Cryo-Con channel probe {cmd_s!r} in {rel} ({ch_tbl}) failed manual grammar"
                                    )
        assert file_doc_checked >= 40, f"Expected >=40 DOC probes in {rel}:{main_tbl}, found {file_doc_checked}"
        assert file_ch_checked >= 8, f"Expected >=8 DOC channel probes in {rel}:{ch_tbl}, found {file_ch_checked}"

    # 6. All 18 CCR PrimaryOff safety-shutdown command & readback tables
    primary_off_files = 0
    primary_off_cmds = 0
    for path in _iter_scanned_module_paths():
        rel = os.path.relpath(path, REPO_ROOT).replace("\\", "/")
        with open(path, encoding="utf-8", errors="replace") as fh:
            src = fh.read()
        if "PrimaryOff(" not in src:
            continue
        primary_off_files += 1
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "PrimaryOff"):
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            name_node = node.args[0] if len(node.args) > 0 else kw.get("name")
            cmds_node = node.args[3] if len(node.args) > 3 else kw.get("commands")
            chks_node = node.args[4] if len(node.args) > 4 else kw.get("checks")
            if isinstance(name_node, ast.Constant) and isinstance(name_node.value, str):
                nm = name_node.value.upper()
                if "LS350" in nm:
                    p_inst = "LS350"
                elif "K6221" in nm:
                    p_inst = "K6221"
                elif "K2400" in nm:
                    p_inst = "K2400"
                elif "K6517B" in nm:
                    p_inst = "K6517B"
                elif "E4980" in nm:
                    p_inst = "E4980A"
                elif "ALPHA" in nm:
                    p_inst = "ALPHA_AN"
                else:
                    raise AssertionError(f"Unmapped PrimaryOff name {nm!r} in {rel}")
            else:
                p_inst = "E4980A" if "/keysight/" in rel else ("ALPHA_AN" if "/novocontrol/" in rel else "LS350")
            if isinstance(cmds_node, (ast.Tuple, ast.List)):
                for el in cmds_node.elts:
                    if isinstance(el, ast.Constant) and isinstance(el.value, str):
                        primary_off_cmds += 1
                        if p_inst == "ALPHA_AN" and el.value in ALPHA_AN_UNVERIFIED_COMMANDS:
                            continue
                        assert _matches_instrument(p_inst, el.value), (
                            f"Invalid PrimaryOff command {el.value!r} for {p_inst} in {rel}"
                        )
            if isinstance(chks_node, (ast.Tuple, ast.List)):
                for el in chks_node.elts:
                    if isinstance(el, ast.Tuple) and el.elts and isinstance(el.elts[0], ast.Constant) and isinstance(el.elts[0].value, str):
                        primary_off_cmds += 1
                        if p_inst == "ALPHA_AN" and el.elts[0].value in ALPHA_AN_UNVERIFIED_COMMANDS:
                            continue
                        assert _matches_instrument(p_inst, el.elts[0].value), (
                            f"Invalid PrimaryOff check query {el.elts[0].value!r} for {p_inst} in {rel}"
                        )
    assert primary_off_files >= 16, f"Expected >=16 CCR files with PrimaryOff, found {primary_off_files}"
    assert primary_off_cmds >= 120, f"Expected >=120 PrimaryOff commands/checks, found {primary_off_cmds}"

    # 7. Lake Shore curve loader build_curve_commands (CRVDEL / CRVHDR / CRVPT / CRVSAV)
    loader_rel = "pica/lakeshore/Sensor_Curve_Loader_L340_L350_GUI.py"
    with open(os.path.join(REPO_ROOT, loader_rel), encoding="utf-8") as fh:
        loader_src = fh.read()
    assert "def build_curve_commands(" in loader_src
    for sample_ls340 in ("CRVDEL 21", "CRVHDR 21,{ARG},{ARG},2,325.0,1", "CRVPT 21,1,0.500000,300.000", "CRVSAV"):
        assert _matches_instrument("LS340", sample_ls340)
    for sample_ls350 in ("CRVDEL 21", "CRVHDR 21,{ARG},{ARG},2,325.0,1", "CRVPT 21,1,0.500000,300.000"):
        assert _matches_instrument("LS350", sample_ls350)


def test_ls340_and_ls350_dialects_never_cross_contaminate():
    """Lake Shore 340 and 350 have incompatible RANGE/OUTMODE/TLIMIT/CSET/CRVSAV/BUSY syntax."""
    records, _ = _collect_all_commands()
    ls340_cmds = [(rel, ln, cmd) for rel, ln, _, inst, cmd in records if inst == "LS340"]
    ls350_cmds = [(rel, ln, cmd) for rel, ln, _, inst, cmd in records if inst == "LS350"]

    assert ls340_cmds, "No LS340 commands extracted"
    assert ls350_cmds, "No LS350 commands extracted"

    for rel, ln, cmd in ls340_cmds:
        up = cmd.upper()
        assert not re.match(r"^RANGE\s+\d+,", up), f"LS350 2-arg RANGE on LS340: {rel}:{ln} {cmd!r}"
        assert not re.match(r"^RANGE\?\s+\S+", up), f"LS350 1-arg RANGE? on LS340: {rel}:{ln} {cmd!r}"
        assert not up.startswith(("OUTMODE", "HTRSET", "TLIMIT", "INNAME")), (
            f"LS350-only command on LS340: {rel}:{ln} {cmd!r}"
        )

    for rel, ln, cmd in ls350_cmds:
        up = cmd.upper()
        assert not re.match(r"^RANGE\s+\d+$", up), f"LS340 1-arg RANGE on LS350: {rel}:{ln} {cmd!r}"
        assert up != "RANGE?", f"LS340 0-arg RANGE? on LS350: {rel}:{ln} {cmd!r}"
        assert not up.startswith(("CSET", "CMODE", "CLIMIT", "CLIMI", "CDISP", "CRVSAV", "BUSY?")), (
            f"LS340-only command on LS350: {rel}:{ln} {cmd!r}"
        )


def test_k197a_unverified_ddc_command_tables_are_internally_consistent():
    """Check K197A DDC command tables across all 9 Keithley 197A modules.

    Note: The 197A/1973A DDC letters are explicitly marked UNVERIFIED in source
    pending inspection of the printed Models 1973/1972 IEEE-488 Interface
    Instruction Manual (Doc. 1973-901-01). This test ensures internal table
    consistency (F0-F5 only — no bogus F6 4-wire ohms, R0-R7 only, execute 'X')
    across nested ``CMD`` dicts and ``K197A_FUNCTION_ACV`` / ``K197A_RANGES`` /
    ``K197A_EXECUTE`` constants.
    """
    k197a_files = sorted(glob.glob(os.path.join(PICA_DIR, "keithley", "**", "*197*.py"), recursive=True))
    assert len(k197a_files) == 9, f"Expected 9 K197A modules, found {len(k197a_files)}"

    def _walk_str_leaves(node: ast.AST) -> List[str]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.Dict):
            out: List[str] = []
            for v in node.values:
                out.extend(_walk_str_leaves(v))
            return out
        if isinstance(node, (ast.List, ast.Tuple)):
            out = []
            for e in node.elts:
                out.extend(_walk_str_leaves(e))
            return out
        return []

    tokens_checked = 0
    for path in k197a_files:
        rel = os.path.relpath(path, REPO_ROOT).replace("\\", "/")
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=rel)
        file_tokens = 0
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id in (
                        "CMD", "K197A_FUNCTION_ACV", "K197A_RANGES", "K197A_EXECUTE",
                    ):
                        for tok in _walk_str_leaves(node.value):
                            file_tokens += 1
                            tokens_checked += 1
                            assert K197A_DDC_PATTERN.match(tok), (
                                f"Invalid K197A DDC token {tok!r} in {rel} ({tgt.id})"
                            )
        assert file_tokens >= 10, f"Expected >=10 K197A DDC tokens in {rel}, found {file_tokens}"
    assert tokens_checked >= 100, f"Expected >=100 total K197A DDC tokens, found {tokens_checked}"


def test_no_local_filenames_in_manual_citations():
    """Citations must use official published manual details, never local filenames."""
    with open(__file__, encoding="utf-8") as fh:
        src = fh.read()
    for forbidden in (".pdf", "Untracked_Stuff", "novocontrol.de"):
        assert forbidden not in src.replace(f'"{forbidden}"', "").replace(f"'{forbidden}'", ""), (
            f"Forbidden local/informal reference {forbidden!r} found in {__file__}"
        )


def test_extractor_catches_planted_hallucinations_across_patterns():
    """Permanent mutation self-test proving the AST extractor + manual validator
    catches hallucinated commands hidden in wrappers, variables, loops, and
    cross-model calls (modeled on independent review mutation probes)."""
    cases = [
        (
            "pica/keysight/Correction_OpenShort_E4980A_GUI.py",
            "class E4980A_CorrectionBackend:\n    def f(self):\n        self._w(':SYST:HALLUCINATED')\n",
            "E4980A",
            ":SYST:HALLUCINATED",
        ),
        (
            "pica/lakeshore/T_Control_L340_RangeControl_GUI.py",
            "class Lakeshore340_Backend:\n    def f(self):\n        cmd = 'CLIMAX 1.5'\n        self.instrument.write(cmd)\n",
            "LS340",
            "CLIMAX 1.5",
        ),
        (
            "pica/lakeshore/T_Control_L350_DirectControl_GUI.py",
            "class Lakeshore350Backend:\n    def f(self):\n        cmd = 'CSET 1,A,1,1'\n        self._write(cmd)\n",
            "LS350",
            "CSET 1,A,1,1",
        ),
        (
            "pica/novocontrol/CV_AlphaAN_GUI.py",
            "class AlphaAN_Backend:\n    def f(self):\n        self._exec('MODE=FAKE')\n",
            "ALPHA_AN",
            "MODE=FAKE",
        ),
        (
            "pica/keithley/delta_mode/Delta_RT_K6221_K2182_CC34_Sensing_GUI.py",
            "def f(keithley):\n    _k6221_query(keithley, 'SOUR:DELT:FAKE?')\n",
            "K6221",
            "SOUR:DELT:FAKE?",
        ),
        (
            "pica/keithley/delta_mode/Delta_RT_K6221_K2182_CC34_Sensing_GUI.py",
            "def f(keithley):\n    _k6221_query(keithley, 'SOUR:DELT:NVP?')\n",
            "K6221",
            "SOUR:DELT:NVP?",
        ),
        (
            "pica/keithley/delta_mode/IV_K6221_DC_Sweep_GUI.py",
            "class Backend_Passthrough:\n    def f(self):\n        self.k6221.write(\"SYST:COMM:SER:SEND '*RST'\")\n",
            "K6221",
            "SYST:COMM:SER:SEND '*RST'",
        ),
        (
            "pica/keithley/delta_mode/IV_K6221_DC_Sweep_GUI.py",
            "class Backend_Passthrough:\n    def f(self):\n        self.k6221.write(\"SYST:COMM:SER:SEND 'FAKE:CMD 1'\")\n",
            "K2182A",
            "FAKE:CMD 1",
        ),
        (
            "pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py",
            "CRYOCON_HEATER_QUERIES = ('HEATER:NONSENSE?',)\nclass Cryocon34_Backend:\n    def f(self):\n        for q in CRYOCON_HEATER_QUERIES:\n            self.instrument.query(q)\n",
            "CRYOCON34",
            "HEATER:NONSENSE?",
        ),
        (
            "pica/lockin/sr830/AC_Resistivity_K6221_SR830_GUI.py",
            "class SR830Lockin:\n    def f(self):\n        for _, c in [('bad', 'FAKECMD?')]:\n            self.instrument.query(c)\n",
            "SR830",
            "FAKECMD?",
        ),
        (
            "pica/lakeshore/T_Control_L340_RangeControl_GUI.py",
            "class Lakeshore340_Backend:\n    def f(self, flag):\n        if flag:\n            cmd = 'HALLUCINATED 1'\n        else:\n            cmd = 'RANGE 0'\n        self.instrument.write(cmd)\n",
            "LS340",
            "HALLUCINATED 1",
        ),
        (
            "pica/main_v2.py",
            "def f(inst):\n    _gauge_query(inst, 'PR2')\n",
            "TPG361",
            "PR2",
        ),
    ]
    for rel, code, expected_inst, planted_cmd in cases:
        recs, unres = _extract_commands_from_source(code, rel)
        assert not unres, f"Mutation case unexpectedly unresolved: {unres}"
        matched = [r for r in recs if r[3] == expected_inst and r[4] == planted_cmd]
        assert matched, f"Extractor failed to extract {planted_cmd!r} as {expected_inst} from {rel}: got {recs}"
        assert not _matches_instrument(expected_inst, planted_cmd), (
            f"Grammar falsely accepted planted hallucination {planted_cmd!r} for {expected_inst}"
        )
    # Also verify K197A DDC regex rejects planted Q9, BOGUS, and bogus 4-wire F6
    for bad_197a in ("Q9", "BOGUS", "F6", "F1R8X"):
        assert not K197A_DDC_PATTERN.match(bad_197a), f"K197A pattern falsely accepted {bad_197a!r}"


@pytest.mark.parametrize(
    "instrument,bad_cmd",
    [
        ("K6221", "SOUR:DELT:PROT 10"),
        ("K6221", "SOUR:DELT:NVP?"),
        ("K6221", "SOUR:FUNC CURR"),
        ("K6221", "SOUR:WAVE:FAKE 1"),
        ("K6221", "SYST:COMM:SER:SEND '*RST'"),
        ("K6221", "SYST:COMM:SER:SEND *RST"),
        ("K6221", 'SYST:COMM:SER:SEND "FUNC "VOLT""'),
        ("E4980A", ":FUNC:SMON:FAKE ON"),
        ("E4980A", ":BIAS:MAGIC 5"),
        ("E4980A", ":DISP:PAGE BOGUS"),
        ("E4980A", ":DISP:PAGE CATAL"),
        ("E4980A", ":TRIG:SOUR BOGUS"),
        ("K6517B", ":SYST:ZCH:FAKE ON"),
        ("K2400", ":SOUR:IMAGINARY 1"),
        ("K2400", ":SENS:RES:PROT 10"),
        ("K2400", ":SENS:CURR:PROT:TRIP 1"),
        ("K2400", ":SOUR:DEL:AUTO 0.5"),
        ("K2182A", "*OPT?"),
        ("K2182A", 'FUNC "VOLT"'),
        ("K2182A", ":SENS:VOLT:CHAN1:BOGUS ON"),
        ("K2182A", ":SAMP:COUN 9999"),
        ("SR830", "FAKECMD?"),
        ("SR830", "OUTR? 3"),
        ("SR830", "*OPC?"),
        ("SR830", "*WAI"),
        ("SR830", "*TRG"),
        ("AFG3022B", "OUTPut1:BOGUS ON"),
        ("AFG3022B", "OUTPut9:STATe ON"),
        ("CRYOCON34", "HEATER:FAKE?"),
        ("CRYOCON34", "HEATER:OUTPWR?"),
        ("CRYOCON34", "LOOP 1:OUTPWR?"),
        ("CRYOCON34", "LOOP 3:SETPT?"),
        ("CRYOCON34", "LOOP 2:RANGE?"),
        ("CRYOCON34", "SENTYPE 0:TYPE BOGUS"),
        ("CRYOCON34", "FOO:BAR"),
        ("CRYOCON34", "*OPT?"),
        ("TPG361", "UNI?"),
        ("TPG361", "PR2"),
        ("ALPHA_AN", "NOTAREALCMD?"),
        ("ALPHA_AN", "MODE=FAKE"),
        ("ALPHA_AN", "*OPT?"),
        ("LS340", "RANGE 1,0"),
        ("LS340", "RANGE? 1"),
        ("LS340", "OUTMODE 1,1,1,0"),
        ("LS340", "HTRSET 1,1,2,0,1"),
        ("LS340", "TLIMIT? A"),
        ("LS340", "SETP 3,300"),
        ("LS340", "CMODE 1,99"),
        ("LS340", "RAMP 1,ON,5"),
        ("LS340", "*OPT?"),
        ("LS350", "RANGE 0"),
        ("LS350", "RANGE 1,9"),
        ("LS350", "RANGE?"),
        ("LS350", "OUTMODE 1,9,9,0"),
        ("LS350", "CSET 1,A,1,1"),
        ("LS350", "CMODE 1,1"),
        ("LS350", "CLIMIT? 1"),
        ("LS350", "CRVSAV"),
        ("LS350", "BUSY?"),
        ("LS350", "HTR? 3"),
        ("LS350", "RAMP 1,ON,5"),
        ("LS350", "*OPT?"),
    ],
)
def test_validator_rejects_hallucinated_and_cross_model_commands(instrument: str, bad_cmd: str):
    """Self-test ensuring strict grammars reject non-existent & cross-model commands."""
    assert not _matches_instrument(instrument, bad_cmd), (
        f"Grammar for {instrument} falsely accepted invalid command {bad_cmd!r}"
    )
