"""
Lake Shore Model 340 siblings of the Model 350 measurement modules.

Every module that drove or read a Lakeshore 350 has an L340 twin (3 Sep 2026).
This suite checks, for each twin, that it exists, compiles, is registered in
the CLI / launcher / v2 catalogue, carries the 340 command forms and none of
the 350-only ones, and that the L350 original was left untouched.
Runnable as plain python too.
"""
import importlib
import os
import py_compile
import re
import subprocess
import sys

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# (L350 original, L340 twin, kind)  paths relative to pica/
PAIRS = [
    ("keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py",
     "keithley/delta_mode/Delta_RT_K6221_K2182_L340_Sensing_GUI.py", "sensing"),
    ("keithley/delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py",
     "keithley/delta_mode/Delta_RT_K6221_K2182_L340_T_Control_GUI.py", "control"),
    ("keithley/k2400/RT_K2400_L350_T_Sensing_GUI.py",
     "keithley/k2400/RT_K2400_L340_T_Sensing_GUI.py", "sensing"),
    ("keithley/k2400/RT_K2400_L350_T_Control_GUI.py",
     "keithley/k2400/RT_K2400_L340_T_Control_GUI.py", "control"),
    ("keithley/k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py",
     "keithley/k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py", "sensing"),
    ("keithley/k2400_2182/RT_K2400_K2182_T_Control_GUI.py",
     "keithley/k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py", "control"),
    ("keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py",
     "keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py", "sensing"),
    ("keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py",
     "keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", "control"),
    ("keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
     "keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py", "control"),
    ("keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Sensing_GUI.py",
     "keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Sensing_GUI.py", "sensing"),
    ("keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py",
     "keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Control_GUI.py", "control"),
    ("lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py",
     "lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py", "sensing"),
    ("lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py",
     "lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py", "control"),
    ("keysight/Temprature_Scan_Passive_E4980A_GUI.py",
     "keysight/Temprature_Scan_Passive_L340_E4980A_GUI.py", "sensing"),
    ("keysight/Temprature_Scan_E4980A_GUI.py",
     "keysight/Temprature_Scan_L340_E4980A_GUI.py", "control"),
    ("keysight/Step_Frequency_Scan_E4980A_GUI.py",
     "keysight/Step_Frequency_Scan_L340_E4980A_GUI.py", "control"),
    ("keysight/PPMS_Sync_Freq_Scan_E4980A_GUI.py",
     "keysight/PPMS_Sync_Freq_Scan_L340_E4980A_GUI.py", "sensing"),
    ("keysight/PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py",
     "keysight/PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI.py", "sensing"),
    ("lakeshore/Sensor_Curve_Viewer_L350_GUI.py",
     "lakeshore/Sensor_Curve_Viewer_L340_GUI.py", "sensing"),
    ("lakeshore/T_Control_L350_Step_GUI.py",
     "lakeshore/T_Control_L340_Step_GUI.py", "control"),
    ("lakeshore/T_Control_L350_Step_GUI_advanced.py",
     "lakeshore/T_Control_L340_Step_GUI_advanced.py", "control"),
    ("lakeshore/T_Sensing_L350_GUI.py",
     "lakeshore/T_Sensing_L340_GUI.py", "sensing"),
    ("lakeshore/T_Control_L350_RangeControl_GUI.py",
     "lakeshore/T_Control_L340_RangeControl_GUI.py", "control"),
    ("lakeshore/T_Control_L350_DirectControl_GUI.py",
     "lakeshore/T_Control_L340_DirectControl_GUI.py", "control"),
]

# Launcher keys every twin must be reachable under (pica/main.py SCRIPT_PATHS).
KEYS = {
    "keithley/delta_mode/Delta_RT_K6221_K2182_L340_Sensing_GUI.py": "Delta Mode R-T (T_Sensing, L340)",
    "keithley/delta_mode/Delta_RT_K6221_K2182_L340_T_Control_GUI.py": "Delta Mode R-T (L340)",
    "keithley/k2400/RT_K2400_L340_T_Sensing_GUI.py": "K2400 R-T (T_Sensing, L340)",
    "keithley/k2400/RT_K2400_L340_T_Control_GUI.py": "K2400 R-T (L340)",
    "keithley/k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py": "K2400_2182 R-T (T_Sensing, L340)",
    "keithley/k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py": "K2400_2182 R-T (L340)",
    "keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py": "K6517B R-T (T_Sensing, L340)",
    "keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py": "K6517B R-T (L340)",
    "keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py": "Pyroelectric Current (L340)",
    "keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Sensing_GUI.py": "K197A AC R-T (T_Sensing, L340)",
    "keithley/k6221_k197a/RT_AC_K6221_K197A_L340_T_Control_GUI.py": "K197A AC R-T (L340)",
    "lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py": "SR830 AC R-T (T_Sensing, L340)",
    "lockin/sr830/RT_AC_K6221_SR830_L340_T_Control_GUI.py": "SR830 AC R-T (L340)",
    "keysight/Temprature_Scan_Passive_L340_E4980A_GUI.py": "LCR Temp. Scan (T_Sensing, L340)",
    "keysight/Temprature_Scan_L340_E4980A_GUI.py": "LCR Temp. Scan (T_Control, L340)",
    "keysight/Step_Frequency_Scan_L340_E4980A_GUI.py": "LCR Temp. Step Freq. Scan (T_Control, L340)",
    "keysight/PPMS_Sync_Freq_Scan_L340_E4980A_GUI.py": "PPMS Sync Freq. Scan (L340)",
    "keysight/PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI.py": "PPMS Dielectric Master (L340)",
    "lakeshore/Sensor_Curve_Viewer_L340_GUI.py": "Lakeshore 340 Sensor Curve Viewer",
    "lakeshore/T_Control_L340_Step_GUI.py": "Lakeshore 340 Step Control",
    "lakeshore/T_Control_L340_Step_GUI_advanced.py": "Lakeshore 340 Step Control (Advanced)",
    "lakeshore/T_Sensing_L340_GUI.py": "Lakeshore 340 Temp Monitor",
    "lakeshore/T_Control_L340_RangeControl_GUI.py": "Lakeshore 340 Temp Control",
    "lakeshore/T_Control_L340_DirectControl_GUI.py": "Lakeshore 340 Direct Control",
}

# Model 350 command forms that must not appear in executable code of a 340 file.
FORBIDDEN = [
    re.compile(r"HTR\?\s*[12]\b"),          # HTR? 1
    re.compile(r"RANGE\s+[12]\s*,"),          # RANGE 1,n
    re.compile(r"RANGE\?\s*[12]\b"),         # RANGE? 1
    re.compile(r"HTRST\?\s*[12]\b"),
    re.compile(r"OUTMODE(\?|\s*[0-9{]|\s+[0-9{])"),   # the command, not prose about it
    re.compile(r"TLIMIT(\?|\s*[A-D{]|\s+[A-D{])"),
    re.compile(r"\bDFLD\b"),
    re.compile(r"\bINNAME\b"),
    re.compile(r"\bHTRSET\b"),
    re.compile(r"MODEL\s?350"),
    re.compile(r"""['"]1[25]['"]\s+in\s"""),   # '12' in r / '15' in r address guesses
]

# Triple-quoted strings: module and function docstrings legitimately quote
# the 350 forms they replaced, so they are blanked before the scan.
_TRIPLE_DQ = re.compile('"""[\\s\\S]*?"""')
_TRIPLE_SQ = re.compile("'''[\\s\\S]*?'''")


def _code_lines(source):
    """Executable lines only: docstrings and comment lines are dropped."""
    stripped = _TRIPLE_SQ.sub("''", _TRIPLE_DQ.sub('""', source))
    out = []
    for line in stripped.splitlines():
        if line.strip().startswith("#"):
            out.append("")
            continue
        out.append(line.split("  # ")[0])
    return out


_LAKESHORE_LINE = re.compile(r"(?i)lakeshore|lake_shore|_ls\b|\bls_|\bls\.|l340|\b340\b")


def _pica_path(rel):
    return os.path.join(REPO_ROOT, "pica", rel)


@pytest.mark.parametrize("l350,l340,kind", PAIRS, ids=[p[1] for p in PAIRS])
def test_twin_exists_and_compiles(l350, l340, kind):
    path = _pica_path(l340)
    assert os.path.exists(path), l340
    py_compile.compile(path, doraise=True)


@pytest.mark.parametrize("l350,l340,kind", PAIRS, ids=[p[1] for p in PAIRS])
def test_twin_uses_340_forms_only(l350, l340, kind):
    src = open(_pica_path(l340), encoding="utf-8").read()
    up = src.upper().replace(" ", "")
    assert "MODEL340" in up, "no MODEL340 identity check"
    assert "::19::" in src, "no lab-address hint ::19::"
    for i, line in enumerate(_code_lines(src), start=1):
        for rx in FORBIDDEN:
            assert not rx.search(line), f"{l340}:{i}: 350-only form {rx.pattern!r}: {line.strip()}"
        # *RST is fine for the Keithley / LCR meter, never for the 340 (it
        # resets loop, setpoint and ramp). The Direct Control window keeps a
        # double-confirmed reset button, so it is exempt.
        if "*RST" in line and "DirectControl" not in l340:
            assert not _LAKESHORE_LINE.search(line),                 f"{l340}:{i}: *RST sent to the Lake Shore: {line.strip()}"
    if kind == "control":
        assert re.search(r"CSET\s+(1|{[a-z_]+})\s*,", src), "control twin never enables Loop 1 (CSET)"
        assert re.search(r"CMODE\s+(1|{[a-z_]+})\s*,\s*(1|{[a-z_]+})", src), "control twin never pins Manual PID (CMODE 1,1)"
        assert "CLIMIT?" in src, "control twin never reads the loop limits"


def _in_git_work_tree():
    """True when REPO_ROOT is a git checkout and git is on PATH. An sdist or a
    ZIP download has no .git, so the diff check below has nothing to compare."""
    try:
        out = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"],
                             cwd=REPO_ROOT, capture_output=True, text=True)
    except OSError:
        return False
    return out.returncode == 0 and out.stdout.strip() == "true"


# Approved edits to the L350 originals (31 Oct 2026): redundant imports
# removed, no behaviour change, and a comment left at each spot saying so.
# Each entry lists the exact lines deleted and added; any other change
# still fails the test.
#   T_Control_L350_Step_GUI.py: the module-level `import winsound` block under
#     "# --- Optional Packages ---" was never used, because _beep()._ring()
#     imports winsound itself (Windows only, inside an except Exception).
#   T_Control_L350_DirectControl_GUI.py: the __main__ block re-imported tk
#     and messagebox, both already imported at the top of the file.
# Once these edits are committed, HEAD contains them, the diff below is
# empty again and this table is no longer consulted.
_WORKER_LOG_FIX_QUEUE = {
    "removed": [
        "                    self.log(",
        '                        f"RUNTIME ERROR in worker thread: {traceback.format_exc()}")',
    ],
    "added": [
        "                    # Format the exception the worker sent. format_exc() here only",
        '                    # ever printed "NoneType: None" (fixed 15 Dec 2026).',
        '                    self.log("RUNTIME ERROR in worker thread:\\n" + "".join(',
        "                        traceback.format_exception(",
        "                            type(data), data, data.__traceback__)))",
    ],
}
APPROVED_EDITS = {
    "lakeshore/T_Control_L350_Step_GUI.py": {
        "removed": [
            "try:",
            "    import winsound",
            "except ImportError:",
            "    pass",
            "",
        ],
        "added": [
            "# A module-level `import winsound` (try/except ImportError) was removed from",
            "# here on 31 Oct 2026 as redundant: it was never used, because _beep()._ring()",
            "# imports winsound itself, on Windows only, inside an except Exception.",
        ],
    },
    "lakeshore/T_Control_L350_DirectControl_GUI.py": {
        "removed": [
            "        # Show error in a simple dialog",
            "        import tkinter as tk",
            "        from tkinter import messagebox",
        ],
        "added": [
            "        # Show error in a simple dialog. A duplicate `import tkinter as tk` /",
            "        # `from tkinter import messagebox` was removed from here on 31 Oct 2026",
            "        # as redundant: both are already imported at the top of this file.",
        ],
    },
    # 15 Dec 2026: the worker-error log called traceback.format_exc() outside
    # any except block, so it only ever printed 'NoneType: None' and hid the
    # real fault. It now formats the exception the worker put on the queue.
    "keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py":
        _WORKER_LOG_FIX_QUEUE,
    "lakeshore/T_Sensing_L350_GUI.py": _WORKER_LOG_FIX_QUEUE,
    "keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py": {
        "removed": [
            '        self.log(f"RUNTIME ERROR in worker thread: {traceback.format_exc()}")',
        ],
        "added": [
            "        # Format the exception the worker sent. format_exc() here only",
            '        # ever printed "NoneType: None" (fixed 15 Dec 2026).',
            '        self.log("RUNTIME ERROR in worker thread:\\n" + "".join(',
            "            traceback.format_exception(",
            "                type(exception), exception, exception.__traceback__)))",
        ],
    },
    # 20 Dec 2026: worker traceback captured in worker thread (matching CC34)
    # and NaN temperatures filtered before min/max in _rescale_main_axis.
    "keysight/Temprature_Scan_Passive_E4980A_GUI.py": {
        "removed": [
            "            self.data_queue.put(e)",
            '        self.log(f"RUNTIME ERROR: {traceback.format_exc()}")',
        ],
        "added": [
            "            # The traceback is formatted HERE, in the thread where the",
            "            # exception is live. Formatting it on the GUI thread printed",
            "            # 'NoneType: None' and lost the fault.",
            "            self.data_queue.put(('ERROR', e, traceback.format_exc()))",
            "                    elif isinstance(data, tuple) and data[0] == 'ERROR':",
            "                        _, exc, tb_text = data",
            '                        self.log(f"WORKER TRACEBACK:\\n{tb_text}")',
            "                        terminal = exc",
            "        # NaN temperatures (sensor-fault points) must not reach min/max:",
            "        # a NaN in the first position makes both NaN and the x-axis would",
            "        # never rescale again for the rest of the run.",
            "        temps = [t for t in temps if t == t]",
            "        # The worker's traceback was already logged by the queue pump",
            "        # (it is formatted in the worker thread, where the exception is",
            "        # live); format_exc() here would only print 'NoneType: None'.",
            '        self.log(f"RUNTIME ERROR: {type(exception).__name__}: {exception}")',
        ],
    },
    # 20 Dec 2026: guard end-of-ramp check with RDGST? == 0 to match L340.
    "keithley/delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py": {
        "removed": [
            "            elif temp >= self.params['end_temp']:",
        ],
        "added": [
            "    def get_reading_status(self):",
            '        """RDGST? A -> bit-weighted reading status (0 = good)."""',
            "        if not self.lakeshore:",
            "            return 0",
            "        return int(float(self.lakeshore.query('RDGST? A').strip()))",
            "",
            "            status = self.backend.get_reading_status()",
            "            if status:",
            "                self.log(",
            '                    f"Lakeshore 350 RDGST? A = {status} at {temp:.4f} K; "',
            '                    "sample not used for the end-of-ramp test.")',
            "            # The safety cutoff acts on every sample (stopping is the safe",
            "            # direction); the end-of-ramp test only on a valid one",
            "            # (RDGST? = 0).",
            "            elif status == 0 and temp >= self.params['end_temp']:",
        ],
    },
}


# L350 originals the user asked to have REWRITTEN/EXTENDED (too large for
# a line list). The diff check is skipped for them, but the module must
# carry the marker below, so an edit cannot happen silently.
#   27 Nov 2026: T_Control_L350_RangeControl_GUI.py v8 -> v9 (watts per heater
#     range, LN2 PID presets, zone table, Output 2, MOUT, heater / sensor /
#     display setup), made to match T_Control_L340_RangeControl_GUI.py.
#   05 Dec 2026: PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py v1.5 -> v1.6
#     (COOL-DUMP-1: background dump of cooling/wait-phase LCR data into
#     save_dir/cooling/).
#   14 Dec 2026: RT_K2400_L350_T_{Sensing,Control}_GUI.py and
#     RT_K2400_K2182_{L350_T_Sensing,T_Control}_GUI.py (K2400-TERM-SENSE-1:
#     issue #53 Section C propagation of Rear/Front terminals, 2/4-wire sensing
#     for K2400-only R-T, and K2400 configuration/compliance fixes).
#   25 Dec 2026: RT_K2400_L350_T_{Sensing,Control}_GUI.py again: a late 2400
#     reply no longer shifts every later voltage (_drop_late_reply).
#   26 Dec 2026: RT_K6517B_L350_T_{Sensing,Control}, RT_AC_K6221_SR830_L350_T_{Sensing,
#     Control}, Pyroelectric_K6517B_L350 and Temprature_Scan_E4980A: a late or damaged
#     meter reply is one missed reading and no longer ends the run.
#   26 Dec 2026: the three K6517B L350 programs again ("make sure 6517B modules all
#     are robust"): late reply dropped at Stop, nothing sent to a wrong instrument;
#     pyroelectric: volts never saved as amps, heater off first.
#   25 Dec 2026: the four K2400 L350 programs named above: OUTP? is read back
#     after the shutdown, with a warning if it is not off (SOURCE-OFF-1).
#   19 Dec 2026: PPMS_Sync_Freq_Scan_E4980A_GUI.py v1.8 -> v1.9 (issue #53 A/B
#     defaults: agnostic mode ON, 3 K/min first ramp).
#   20 Dec 2026: Delta_RT_K6221_K2182_L350_Sensing_GUI.py v8.1 -> v8.2
#     (issue #53 H: second Start froze the plot; stale end-of-run None in
#     the data queue stopped the queue pump).
APPROVED_REWRITES = {
    "lakeshore/T_Control_L350_RangeControl_GUI.py":
        "REWRITTEN on 27 Nov 2026 at the user's request",
    "keysight/PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py":
        "COOL-DUMP-1",
    "keithley/k2400/RT_K2400_L350_T_Sensing_GUI.py":
        "K2400-TERM-SENSE-1",
    "keithley/k2400/RT_K2400_L350_T_Control_GUI.py":
        "K2400-TERM-SENSE-1",
    "keithley/k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py":
        "K2400-TERM-SENSE-1",
    "keithley/k2400_2182/RT_K2400_K2182_T_Control_GUI.py":
        "K2400-TERM-SENSE-1",
    # issue #53 A/B defaults
    "keysight/PPMS_Sync_Freq_Scan_E4980A_GUI.py":
        "ISSUE53-AB",
    # issue #53 H: v8.1 -> v8.2, a second Start no longer freezes the
    # live plot (fresh data queue + run id per Start)
    "keithley/delta_mode/Delta_RT_K6221_K2182_L350_Sensing_GUI.py":
        "issue #53 H",
    # issue #53 follow-up (21 Dec 2026): optional 2182 LPAS/DFIL & 6221 AVER
    # pre-arm filter controls & console logging across all 8 Delta Mode GUIs
    "keithley/delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py":
        "configure_delta_filters",
    # Audit fixes (22 Dec 2026): setpoint pinned to T now before the ramp goes
    # on, OUTMODE set, Stop honoured during the 5 s pre-ramp wait.
    "keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py":
        "LS350-RAMP-ORDER",
    # Audit fixes (21 Dec 2026): LS-1 (remove *RST on passive L350 monitor),
    # LS-2 (fix L350 OUTMODE/DISPFLD/INTYPE SCPI syntax), SCI-6 (SR830 R health,
    # voltage-only ISRC, low-frequency cycle settle, APHS/AGAN wait/readback).
    "lakeshore/T_Sensing_L350_GUI.py":
        "self.instrument.write('*CLS')",
    "lakeshore/T_Control_L350_DirectControl_GUI.py":
        "INPUT_NUMBERS",
    "lockin/sr830/RT_AC_K6221_SR830_L350_T_Sensing_GUI.py":
        "VOLTAGE_ISRC_CODES",
    "lockin/sr830/RT_AC_K6221_SR830_L350_T_Control_GUI.py":
        "VOLTAGE_ISRC_CODES",
    # Audit fixes (22 Dec 2026): multi-model safety/ramp/HV/thread/INTYPE fixes
    # requested by the user across K197A L350, K6517B L350, and LakeShore L350.
    "keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Control_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "keithley/k6221_k197a/RT_AC_K6221_K197A_L350_T_Sensing_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "lakeshore/T_Control_L350_Step_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "lakeshore/T_Control_L350_Step_GUI_advanced.py":
        "AUDIT-FIX-2026-12-22",
    "lakeshore/Sensor_Curve_Viewer_L350_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "keysight/Temprature_Scan_E4980A_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "keysight/Temprature_Scan_Passive_E4980A_GUI.py":
        "AUDIT-FIX-2026-12-22",
    "keysight/Step_Frequency_Scan_E4980A_GUI.py":
        "AUDIT-FIX-2026-12-22",
}


@pytest.mark.skipif(not _in_git_work_tree(),
                    reason="needs a git checkout (sdist / ZIP has no history)")
@pytest.mark.parametrize("l350,l340,kind", PAIRS, ids=[p[0] for p in PAIRS])
def test_original_350_file_is_untouched(l350, l340, kind):
    if l350 in APPROVED_REWRITES:
        src = open(_pica_path(l350), encoding="utf-8").read()
        assert APPROVED_REWRITES[l350] in src, \
            f"{l350} is an approved rewrite but lacks its marker comment"
        return
    out = subprocess.run(
        ["git", "diff", "-U0", "HEAD", "--", os.path.join("pica", l350)],
        cwd=REPO_ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    if out.stdout.strip() == "":
        return
    lines = out.stdout.splitlines()
    added = [ln[1:].rstrip("\r") for ln in lines
             if ln.startswith("+") and not ln.startswith("+++")]
    removed = [ln[1:].rstrip("\r") for ln in lines
               if ln.startswith("-") and not ln.startswith("---")]
    # Allow pure logo extension rename (UGC_DAE_CSR_NBG.jpeg -> .png, IMG-3)
    # and pure self.canvas.draw() -> self.canvas.draw_idle() swaps.
    if len(added) == len(removed) and all(
        r != a and (
            r.replace("UGC_DAE_CSR_NBG.jpeg", "UGC_DAE_CSR_NBG.png") == a
            or r.replace("self.canvas.draw()", "self.canvas.draw_idle()") == a
        )
        for r, a in zip(removed, added)
    ):
        return
    # Only the approved edits above may differ from HEAD, nothing else.
    approved = APPROVED_EDITS.get(l350, {"removed": [], "added": []})
    assert sorted(removed) == sorted(approved["removed"]) \
        and sorted(added) == sorted(approved["added"]), \
        f"{l350} was modified:\n{out.stdout}"


def test_every_twin_is_registered_in_the_launchers():
    main = importlib.import_module("pica.main")
    paths = main.PICALauncherApp.SCRIPT_PATHS
    v2 = importlib.import_module("pica.main_v2")
    v2_keys = {key for cat in v2.CATALOG for _l, key, _f in cat["modules"]}
    for rel, key in KEYS.items():
        assert key in paths, key
        assert os.path.normpath(paths[key]).endswith(os.path.normpath(rel)), (key, paths[key])
        assert key in v2_keys, f"{key} missing from the v2 catalogue"


def test_cli_lists_the_twins_next_to_their_350_entries():
    cli = importlib.import_module("pica.cli")
    mods = set(cli.ALL_GUI_MODULES)
    for m in list(mods):
        # A module naming both instruments (e.g. Sensor_Curve_Loader_L340_L350)
        # is its own twin; the L350->L340 swap would build a nonsense name.
        if "L350" in m and "L340" not in m \
                and "lakeshore.T_Control_L350_RangeControl" not in m \
                and "DirectControl" not in m and "Step_GUI_advanced" not in m:
            twin = m.replace("L350", "L340")
            assert twin in mods, f"CLI lists {m} but not {twin}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
