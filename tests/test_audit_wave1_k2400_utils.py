"""Regression tests for Wave 1-D audit fixes across K2400 DirectControl and
PICA utilities:

  - FINAL-B-008: K2400_DirectControl_GUI._output_on() always sets source level
    before enabling output (even when ramp_var is False or level == 0).
  - FINAL-B-020: K2400_DirectControl_GUI._apply_source_level() (and confirmed
    _output_on()) validates operating point / 22 W envelope against active
    hardware compliance rather than unsent compliance_entry text.
  - FINAL-B-021: K2400_DirectControl_GUI switches :SOURce:FUNCtion:MODE CURR
    when entering Manual Ohms from Voltage source mode.
  - K2400_DirectControl_GUI combobox/spinbox <MouseWheel> class binding prevents
    accidental value changes while scrolling the left panel.
  - FINAL-A-003: List_Maker_GUI.apply_pattern() mirrors descending one-sided
    lists smoothly without +/-V_max polarity jumps, and analyze_list() warns on
    large consecutive polarity reversals.
  - FINAL-A-007: PlotterUtil_GUI._match_column() preserves 'Hz' so Freq. [Hz]
    never matches [kHz] or [MHz], while keeping unitless compatibility.
  - FINAL-A-026 (prompt FINAL-A-036): PPMS_SeqVisualizer_GUI executes loop
    bodies in LPT SCANT/SCANH Sweep mode (approach == '2') and updates final
    non-scanned field/temperature state.
  - FINAL-A-015: Memristor_Analysis_GUI takes abs() on |V set trip| histogram,
    guards NaN/Inf in cycle/loop/segment/params/read_curve, and sorts cycles in
    first_failure_cycle().
  - FINAL-A-080: PE_plotter.py guards self.log() before self.console exists and
    flushes buffered startup warnings once self.console is created.
"""

import importlib.util
import math
import os
import sys
import tempfile
from datetime import datetime
from unittest.mock import MagicMock

import numpy as np
import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _load(name, rel_path):
    path = os.path.join(REPO_ROOT, *rel_path.split("/"))
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


k2400 = _load("audit_w1d_k2400", "pica/keithley/k2400/K2400_DirectControl_GUI.py")
list_maker = _load("audit_w1d_list_maker", "pica/utils/List_Maker_GUI.py")
plotter_util = _load("audit_w1d_plotter_util", "pica/utils/PlotterUtil_GUI.py")
ppms_seq = _load("audit_w1d_ppms_seq", "pica/PPMS/PPMS_SeqVisualizer_GUI.py")
mem_analysis = _load("audit_w1d_mem_analysis", "pica/utils/Memristor_Analysis_GUI.py")
pe_plotter = _load("audit_w1d_pe_plotter", "pica/utils/PE_plotter.py")


# ===========================================================================
# Helpers for headless K2400DirectControlGUI testing
# ===========================================================================

IDN_2400 = "KEITHLEY INSTRUMENTS INC.,MODEL 2400,1234567,C32"


class _Var:
    def __init__(self, val):
        self._val = val

    def get(self):
        return self._val

    def set(self, val):
        self._val = val


class _Entry:
    def __init__(self, text=""):
        self._text = str(text)
        self.state = "normal"

    def get(self):
        return self._text

    def set_text(self, text):
        self._text = str(text)

    def configure(self, **kw):
        if "state" in kw:
            self.state = kw["state"]


class _Combo:
    def __init__(self, idx=0):
        self._idx = idx
        self.state = "readonly"

    def current(self, idx=None):
        if idx is not None:
            self._idx = idx
        return self._idx

    def configure(self, **kw):
        if "state" in kw:
            self.state = kw["state"]


class _StatefulFakeK2400:
    """Fake K2400 that tracks live source mode, level, and compliance."""

    def __init__(self, idn=IDN_2400, hw_func="CURR", hw_v_comp=1.0,
                 hw_i_comp=0.1, query_comp_ok=True):
        self.idn = idn
        self.hw_func = hw_func
        self.hw_v_comp = hw_v_comp
        self.hw_i_comp = hw_i_comp
        self.query_comp_ok = query_comp_ok
        self.hw_v_level = 5.0  # intentionally stale non-zero initial level
        self.hw_i_level = 0.05
        self.writes = []
        self.queries = []
        self.closed = False

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd.startswith(":SOURce:FUNCtion:MODE "):
            self.hw_func = cmd.split()[-1].strip().upper()
        elif cmd.startswith(":SOURce:VOLT:LEVel "):
            self.hw_v_level = float(cmd.split()[-1])
        elif cmd.startswith(":SOURce:CURR:LEVel "):
            self.hw_i_level = float(cmd.split()[-1])
        elif cmd.startswith(":SENSe:VOLTage:PROTection "):
            self.hw_v_comp = float(cmd.split()[-1])
        elif cmd.startswith(":SENSe:CURRent:PROTection "):
            self.hw_i_comp = float(cmd.split()[-1])

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd == ":OUTPut?":
            return "0"
        if cmd == ":SOURce:FUNCtion:MODE?":
            return self.hw_func
        if cmd == ":SOURce:VOLT:LEVel?":
            return str(self.hw_v_level)
        if cmd == ":SOURce:CURR:LEVel?":
            return str(self.hw_i_level)
        if cmd == ":SENSe:VOLTage:PROTection?":
            if not self.query_comp_ok:
                raise IOError("query unsupported")
            return str(self.hw_v_comp)
        if cmd == ":SENSe:CURRent:PROTection?":
            if not self.query_comp_ok:
                raise IOError("query unsupported")
            return str(self.hw_i_comp)
        if cmd == ":SYSTem:RSENse?":
            return "0"
        if cmd == ":ROUTe:TERMinals?":
            return "FRON"
        raise IOError(f"unexpected query {cmd!r}")

    def close(self):
        self.closed = True


class _FakeRM:
    def __init__(self, inst):
        self.inst = inst

    def open_resource(self, _addr):
        return self.inst


def _headless_k2400_gui(fake):
    gui = object.__new__(k2400.K2400DirectControlGUI)
    gui.backend = k2400.Keithley2400Backend()
    gui.backend.rm = _FakeRM(fake)
    gui.backend.connect("GPIB0::24::INSTR")
    gui.is_connected = True
    gui.output_live = False
    gui.compliance_confirmed = False
    gui._active_compliance = {}
    gui._last_compliance_state = False
    gui._ramping = False
    gui._poll_after_id = None
    gui._blink_after_id = None
    gui._blink_on = False

    gui.source_func_var = _Var("voltage")
    gui.ohms_mode_cb = _Combo(0)
    gui.level_entry = _Entry("0")
    gui.compliance_entry = _Entry("0.05")
    gui.ramp_var = _Var(False)
    gui.poll_var = _Var(False)
    gui.level_label = MagicMock()
    gui.compliance_label = MagicMock()
    gui.output_btn = MagicMock()
    gui.compliance_banner = MagicMock()
    gui.live_indicator = MagicMock()

    gui.logs = []
    gui.warnings = []
    gui.errors = []
    gui.log = gui.logs.append
    gui._warn = lambda title, msg: gui.warnings.append((title, msg))
    gui._error = lambda title, msg: gui.errors.append((title, msg))
    gui._start_blinking = lambda: None
    gui._stop_blinking = lambda: None
    gui._start_polling = lambda: None
    gui._stop_polling = lambda: None
    return gui


# ===========================================================================
# 1. FINAL-B-008: K2400 _output_on() always sets source level before ON
# ===========================================================================

def test_k2400_output_on_always_sets_level_when_ramp_disabled():
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_i_comp=0.05)
    gui = _headless_k2400_gui(fake)
    gui.compliance_confirmed = True
    gui._active_compliance["voltage"] = 0.05
    gui.ramp_var.set(False)
    gui.level_entry.set_text("2.5")

    gui._output_on()

    assert not gui.warnings and not gui.errors
    assert gui.output_live is True
    assert ":SOURce:VOLT:LEVel 2.5" in fake.writes
    assert ":OUTPut ON" in fake.writes
    assert fake.writes.index(":SOURce:VOLT:LEVel 2.5") < fake.writes.index(":OUTPut ON")
    assert fake.hw_v_level == 2.5


def test_k2400_output_on_always_sets_zero_level_even_when_ramp_enabled():
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_i_comp=0.05)
    assert fake.hw_v_level == 5.0  # stale non-zero value sitting on hardware
    gui = _headless_k2400_gui(fake)
    gui.compliance_confirmed = True
    gui._active_compliance["voltage"] = 0.05
    gui.ramp_var.set(True)
    gui.level_entry.set_text("0")

    gui._output_on()

    assert not gui.warnings and not gui.errors
    assert gui.output_live is True
    assert ":SOURce:VOLT:LEVel 0" in fake.writes
    assert ":OUTPut ON" in fake.writes
    assert fake.writes.index(":SOURce:VOLT:LEVel 0") < fake.writes.index(":OUTPut ON")
    assert fake.hw_v_level == 0.0


def test_k2400_output_on_ramp_nonzero_still_starts_at_zero_then_ramps():
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_i_comp=0.05)
    gui = _headless_k2400_gui(fake)
    gui.compliance_confirmed = True
    gui._active_compliance["voltage"] = 0.05
    gui.ramp_var.set(True)
    gui.level_entry.set_text("1.0")
    gui.backend.ramp_source_level = lambda fn, target, **kw: (
        gui.backend.set_source_level(fn, target) or target
    )

    gui._output_on()

    assert fake.writes.index(":SOURce:VOLT:LEVel 0") < fake.writes.index(":OUTPut ON")
    assert fake.writes.index(":OUTPut ON") < fake.writes.index(":SOURce:VOLT:LEVel 1")


# ===========================================================================
# 2. FINAL-B-020: K2400 _apply_source_level() checks active hardware compliance
# ===========================================================================

def test_k2400_apply_source_level_validates_against_active_hw_compliance():
    # Hardware actually has 1.05 A compliance; user types unsent 0.05 A in box
    # and asks for 25 V (25 * 0.05 = 1.25 W looks safe, but 25 * 1.05 = 26.25 W > 22 W).
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_i_comp=1.05)
    gui = _headless_k2400_gui(fake)
    gui.backend.limits.unlocked = True
    gui.source_func_var.set("voltage")
    gui.compliance_entry.set_text("0.05")  # UNSENT!
    gui.level_entry.set_text("25")

    gui._apply_source_level()

    assert len(gui.warnings) == 1
    assert "22" in gui.warnings[0][1]
    assert "active hardware compliance" in gui.warnings[0][1].lower()
    assert not any(":LEVel" in w for w in fake.writes), fake.writes


def test_k2400_apply_source_level_falls_back_to_last_sent_compliance_when_query_fails():
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_i_comp=1.05, query_comp_ok=False)
    gui = _headless_k2400_gui(fake)
    gui.backend.limits.unlocked = True
    gui.source_func_var.set("voltage")

    # User explicitly sends 1.05 A compliance at 10 V (10.5 W, valid)
    gui.level_entry.set_text("10")
    gui.compliance_entry.set_text("1.05")
    gui._apply_compliance()
    assert gui._active_compliance["voltage"] == 1.05

    # Now user lowers compliance box to 0.05 WITHOUT clicking Send compliance,
    # and tries to apply 25 V -> must be checked against sent 1.05 A (26.25 W > 22 W).
    gui.compliance_entry.set_text("0.05")
    gui.level_entry.set_text("25")
    gui._apply_source_level()

    assert len(gui.warnings) == 1
    assert not any(":LEVel" in w for w in fake.writes), fake.writes

    # Once user actually sends 0.05 A compliance, 25 V (1.25 W) is allowed.
    gui._apply_compliance()
    gui._apply_source_level()
    assert ":SOURce:VOLT:LEVel 25" in fake.writes


def test_k2400_output_on_blocks_unsent_compliance_when_already_confirmed():
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_i_comp=1.05)
    gui = _headless_k2400_gui(fake)
    gui.backend.limits.unlocked = True
    gui.compliance_confirmed = True
    gui.source_func_var.set("voltage")
    gui.compliance_entry.set_text("0.05")  # UNSENT!
    gui.level_entry.set_text("25")

    gui._output_on()

    assert gui.output_live is False
    assert len(gui.warnings) == 1
    assert ":OUTPut ON" not in fake.writes


# ===========================================================================
# 3. FINAL-B-021: Voltage -> Resistance (Manual Ohms) sends :SOUR:FUNC:MODE CURR
# ===========================================================================

def test_k2400_voltage_to_manual_ohms_sends_source_func_curr_before_level():
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_v_comp=1.0)
    gui = _headless_k2400_gui(fake)
    gui.source_func_var.set("voltage")
    gui._on_source_function_changed()
    assert fake.hw_func == "VOLT"

    # Switch to Resistance -> Auto Ohms -> Manual Ohms
    gui.source_func_var.set("resistance")
    gui.ohms_mode_cb.current(0)
    gui._on_source_function_changed()
    gui.ohms_mode_cb.current(1)
    gui._apply_ohms_mode()

    assert ":SENSe:RESistance:MODE MANual" in fake.writes
    assert ":SOURce:FUNCtion:MODE CURR" in fake.writes
    assert fake.hw_func == "CURR"

    # Now write a current level -> hardware is already in CURR mode
    gui.level_entry.set_text("0.001")
    gui.compliance_entry.set_text("1")
    gui._apply_compliance()
    gui._apply_source_level()
    assert fake.writes.index(":SOURce:FUNCtion:MODE CURR") < fake.writes.index(":SOURce:CURR:LEVel 0.001")


def test_k2400_direct_voltage_to_manual_ohms_and_preselected_manual_ohms():
    # Path A: ohms_mode_cb already on Manual Ohms when switching from Voltage
    fake = _StatefulFakeK2400(hw_func="VOLT", hw_v_comp=1.0)
    gui = _headless_k2400_gui(fake)
    gui.ohms_mode_cb.current(1)
    gui.source_func_var.set("resistance")
    gui._on_source_function_changed()
    assert ":SOURce:FUNCtion:MODE CURR" in fake.writes
    assert fake.hw_func == "CURR"

    # Path B: connected while hardware still in VOLT and UI already on Manual Ohms
    fake2 = _StatefulFakeK2400(hw_func="VOLT", hw_v_comp=1.0)
    gui2 = _headless_k2400_gui(fake2)
    gui2.source_func_var.set("resistance")
    gui2.ohms_mode_cb.current(1)
    gui2.level_entry.set_text("0.002")
    gui2.compliance_entry.set_text("1")
    gui2._apply_source_level()
    assert fake2.writes.index(":SOURce:FUNCtion:MODE CURR") < fake2.writes.index(":SOURce:CURR:LEVel 0.002")


# ===========================================================================
# 4. K2400 left-panel combobox/spinbox <MouseWheel> guard
# ===========================================================================

def test_k2400_combobox_spinbox_mousewheel_bound_to_scroll_panel():
    src = open(
        os.path.join(REPO_ROOT, "pica", "keithley", "k2400", "K2400_DirectControl_GUI.py"),
        encoding="utf-8",
    ).read()
    assert "for cls in ('TCombobox', 'TSpinbox'):" in src
    assert "self.root.bind_class(cls, '<MouseWheel>', _wheel_scrolls_panel)" in src
    assert "return 'break'" in src


@pytest.mark.real_windows
def test_k2400_combobox_mousewheel_does_not_change_value_live():
    import subprocess
    code = (
        "import sys, tkinter as tk; sys.path.insert(0, sys.argv[1]); "
        "from pica.keithley.k2400 import K2400_DirectControl_GUI as m; "
        "root = tk.Tk(); root.withdraw(); "
        "gui = m.K2400DirectControlGUI(root); "
        "assert root.bind_class('TCombobox', '<MouseWheel>'); "
        "assert root.bind_class('TSpinbox', '<MouseWheel>'); "
        "before = gui.ohms_mode_cb.current(); "
        "gui.ohms_mode_cb.event_generate('<MouseWheel>', delta=-120); "
        "root.update_idletasks(); "
        "assert gui.ohms_mode_cb.current() == before; "
        "root.destroy(); print('OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code, REPO_ROOT],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stderr[-2000:]


# ===========================================================================
# 5. FINAL-A-003: List_Maker_GUI hysteresis mirroring & polarity-jump warning
# ===========================================================================

def test_list_maker_hysteresis_descending_one_sided_no_polarity_jump():
    for desc_base, asc_base in (
        ([5.0, 2.5, 0.0], [0.0, 2.5, 5.0]),
        ([-5.0, -2.5, 0.0], [0.0, -2.5, -5.0]),
        ([5.0, 1.0], [1.0, 5.0]),
    ):
        for pat in ("hyst4", "hyst5"):
            for rep in (False, True):
                got_desc = list_maker.apply_pattern(desc_base, pat, cycles=1, repeat_turning_points=rep)
                got_asc = list_maker.apply_pattern(asc_base, pat, cycles=1, repeat_turning_points=rep)
                assert got_desc == got_asc, (desc_base, pat, rep, got_desc, got_asc)
                # Ensure no instantaneous +/-5 -> -/+5 reversal exists
                for a, b in zip(got_desc, got_desc[1:]):
                    assert not (a * b < 0 and abs(b - a) >= 5.0), (a, b, got_desc)


def test_list_maker_analyze_warns_on_large_polarity_reversing_jumps():
    # Destructive +/-5 -> -/+5 reversal
    bad = [0.0, 2.5, 5.0, -5.0, -2.5, 0.0]
    info = list_maker.analyze_list(bad)
    assert info["polarity_jumps"] == [(2, 5.0, -5.0)]
    assert info["warnings"] and "polarity" in info["warnings"][0].lower()

    # Bipolar sawtooth and 2-point flip also trigger warning
    saw = list_maker.apply_pattern([-5.0, -2.5, 0.0, 2.5, 5.0], "sawtooth", cycles=2)
    assert list_maker.analyze_list(saw)["warnings"]
    assert list_maker.analyze_list([-5.0, 5.0])["warnings"]
    assert list_maker.analyze_list([-5.0, -5.0, 5.0, 5.0])["warnings"]

    # Smooth sweeps MUST NOT false-alarm
    smooth_hyst = list_maker.apply_pattern([5.0, 2.5, 0.0], "hyst5", cycles=2)
    assert list_maker.analyze_list(smooth_hyst)["warnings"] == []
    assert list_maker.analyze_list(smooth_hyst)["polarity_jumps"] == []

    even_zero_cross = list_maker.base_list(-5.0, 5.0, "linear", n=10)
    assert list_maker.analyze_list(even_zero_cross)["warnings"] == []

    log_mirror = list_maker.apply_pattern([1.0, 10.0, 100.0], "hyst4", cycles=1)
    assert list_maker.analyze_list(log_mirror)["warnings"] == []


# ===========================================================================
# 6. FINAL-A-007: PlotterUtil_GUI._match_column() preserves Hz vs kHz / MHz
# ===========================================================================

def test_plotter_match_column_preserves_hz_and_rejects_khz_mhz():
    match = plotter_util.PlotterAppGUI._match_column

    # Different frequency units MUST NEVER match
    assert match("Freq. [Hz]", ["Frequency [kHz]"]) is None
    assert match("Freq. [Hz]", ["Freq. [kHz]"]) is None
    assert match("Freq. [Hz]", ["Frequency [MHz]"]) is None
    assert match("Freq. [Hz]", ["Freq. [mHz]"]) is None
    assert match("Frequency [kHz]", ["Freq. [Hz]"]) is None
    assert match("Frequency [MHz]", ["Freq. [Hz]"]) is None

    # Unitless and identical-unit matches remain intact
    assert match("Frequency", ["Freq. [Hz]"]) == "Freq. [Hz]"
    assert match("Freq. [Hz]", ["Frequency"]) == "Frequency"
    assert match("Freq. [Hz]", ["Frequency [Hz]"]) == "Frequency [Hz]"
    assert match("Frequency [kHz]", ["Freq. [kHz]"]) == "Freq. [kHz]"
    assert match("Frequency [Hz]", ["Freq. [Hz]", "Freq. [kHz]"]) == "Freq. [Hz]"
    assert match("Frequency", ["Freq. [Hz]", "Freq. [kHz]"]) is None


# ===========================================================================
# 7. FINAL-A-026 (prompt FINAL-A-036): PPMS_SeqVisualizer LPT Sweep body
# ===========================================================================

def _parse_ppms(path_or_text, is_path=False, init_T=300.0, init_H=0.0):
    if is_path:
        path = path_or_text
        cleanup = False
    else:
        fh = tempfile.NamedTemporaryFile("w", suffix=".seq", delete=False, encoding="utf-8")
        fh.write(path_or_text)
        fh.close()
        path = fh.name
        cleanup = True
    try:
        app = object.__new__(ppms_seq.SeqVisualizerGUI)
        app.filepath = path
        app.init_temp_var = _Var(str(init_T))
        app.init_field_var = _Var(str(init_H))
        app.mh_time_var = _Var("1800")
        app.settle_var = _Var("300")
        app.ac_freq_var = _Var("40")
        app.summary_var = _Var("")
        app.logs = []
        app.log = app.logs.append
        app._parse_sequence(datetime(2026, 1, 5, 9, 30))
        return app.segments
    finally:
        if cleanup:
            os.unlink(path)


def test_ppms_sweep_mode_executes_body_and_tracks_final_field_on_sequence1():
    seq1 = os.path.join(REPO_ROOT, "pica", "PPMS", "data_file_for_ref", "Sequence1.seq")
    if not os.path.exists(seq1):
        pytest.skip(
            "PPMS reference sequences not present (gitignored lab data) - "
            "skipping reference check."
        )
    segs = _parse_ppms(seq1, is_path=True)
    lpt = [s for s in segs if s["cmd"] == "LPT"]
    assert len(lpt) == 1
    scan = lpt[0]
    # Iter 1: 0 + 145 + 60 + 145 = 350 s; iters 2..58: 57 * (60 + 145 + 60 + 145) = 23370 s
    # Total body = 23720 s > ramp_s (280/0.95*60 = 17684.21 s)
    assert abs((scan["t1"] - scan["t0"]) - 23720.0) < 1e-6
    assert scan["T1"] == 310.0
    assert scan["H1"] == 3000.0

    # The FLD FIELD 0.0 50.0 right after LPT must ramp down from 3000 Oe (60 s)
    idx = segs.index(scan)
    post_flds = [s for s in segs[idx + 1:] if s["cmd"] == "FLD"]
    assert post_flds
    assert post_flds[0]["H0"] == 3000.0
    assert post_flds[0]["H1"] == 0.0
    assert abs((post_flds[0]["t1"] - post_flds[0]["t0"]) - 60.0) < 1e-6


def test_ppms_scant_sweep_mode_executes_body_and_tracks_final_field():
    seq = "\n".join([
        "LPT SCANT 50 200 5.0 10 0 2",   # ramp_s = 150/5*60 = 1800 s
        "FLD FIELD 0 50 0 1",            # iter 1: 0 s; iters 2..10: 2000->0 = 40 s
        "WAI WAITFOR 100 0 0 0 0 0",     # 100 s/iter
        "FLD FIELD 2000 50 0 1",         # 0->2000 = 40 s/iter
        "WAI WAITFOR 100 0 0 0 0 0",     # 100 s/iter
        "ENT EOS",
        "FLD FIELD 0 50 2 0",            # post-loop: 2000->0 @ 50 Oe/s = 40 s
    ])
    segs = _parse_ppms(seq, init_T=50.0, init_H=0.0)
    assert len(segs) == 2
    scan, post_fld = segs[0], segs[1]
    # Iter 1: 0 + 100 + 40 + 100 = 240 s; iters 2..10: 9 * (40 + 100 + 40 + 100) = 2520 s
    # Total body = 2760 s > ramp_s (1800 s)
    assert abs((scan["t1"] - scan["t0"]) - 2760.0) < 1e-6
    assert scan["T1"] == 200.0
    assert scan["H1"] == 2000.0
    assert post_fld["cmd"] == "FLD"
    assert post_fld["H0"] == 2000.0 and post_fld["H1"] == 0.0
    assert abs((post_fld["t1"] - post_fld["t0"]) - 40.0) < 1e-6


def test_ppms_scanh_sweep_mode_executes_body_and_tracks_final_temp():
    seq = "\n".join([
        "LPT SCANH 0 1000 100 5 0 2",   # ramp_s = 10 s
        "TMP TEMP 50 10 0",             # iter 1: 300->50 @ 10 K/min = 1500 s; iters 2..5: 0 s
        "WAI WAITFOR 20 0 0 0 0 0",     # 5 * 20 = 100 s
        "ENT EOS",
        "TMP TEMP 300 10 0",            # 50->300 @ 10 K/min = 1500 s
    ])
    segs = _parse_ppms(seq, init_T=300.0, init_H=0.0)
    scan, warm = segs[0], segs[1]
    assert abs((scan["t1"] - scan["t0"]) - 1600.0) < 1e-6
    assert scan["H1"] == 1000.0
    assert scan["T1"] == 50.0
    assert warm["T0"] == 50.0 and warm["T1"] == 300.0
    assert abs((warm["t1"] - warm["t0"]) - 1500.0) < 1e-6


def test_ppms_sweep_mode_empty_body_keeps_ramp_duration():
    seq = "\n".join([
        "LPT SCANT 100 200 10 10 0 2",
        "ENT EOS",
    ])
    segs = _parse_ppms(seq, init_T=100.0, init_H=500.0)
    assert len(segs) == 1
    assert abs((segs[0]["t1"] - segs[0]["t0"]) - 600.0) < 1e-6
    assert segs[0]["T1"] == 200.0 and segs[0]["H1"] == 500.0


# ===========================================================================
# 8. FINAL-A-015: Memristor_Analysis_GUI abs(|V set trip|) and NaN/Inf guards
# ===========================================================================

def test_memristor_vset_histogram_uses_abs_and_ignores_nonfinite():
    from matplotlib.figure import Figure

    tab = mem_analysis.EnduranceTab.__new__(mem_analysis.EnduranceTab)
    tab.files, tab.cycle_rows, tab.results = [], {}, []
    tab.params = {k: _Var(v) for k, v in dict(threshold="10", k="3", raw_cycle="").items()}
    tab.figure = Figure(figsize=(8, 6.5), dpi=100)
    tab.build_axes()
    tab.canvas = MagicMock()

    rows = [
        {"cycle": "1", "R_LRS_ohm": "1e3", "R_HRS_ohm": "1e5", "window": "100",
         "V_set_trip_V": "-3.5", "V_reset_trip_V": "2.0", "retried": "0"},
        {"cycle": "2", "R_LRS_ohm": "1e3", "R_HRS_ohm": "1e5", "window": "100",
         "V_set_trip_V": "-4.0", "V_reset_trip_V": "-2.5", "retried": "0"},
        {"cycle": "3", "R_LRS_ohm": "1e3", "R_HRS_ohm": "1e5", "window": "100",
         "V_set_trip_V": "inf", "V_reset_trip_V": "nan", "retried": "0"},
    ]
    blocks = {"protocol": {"module": "endurance", "mode": "sweep"}}
    cols = list(rows[0].keys())
    tab.files = [("endurance_summary.csv", blocks, cols, rows)]

    tab.compute()

    # All histogram bars must lie at positive |V| >= 0 (never at -3.5 / -4.0)
    xs = [p.get_x() for p in tab.ax_h.patches]
    assert xs and all(x >= 0.0 for x in xs), xs
    assert any(abs(p.get_x() + p.get_width() - 4.0) < 0.25 for p in tab.ax_h.patches)


def test_memristor_nan_cycle_loop_segment_and_unsorted_cycles():
    rows = [
        {"phase": "sweep", "cycle": "", "loop": "nan", "leg": "set", "segment": "nan",
         "V_set_V": 1.0, "V_meas_V": 1.0, "I_A": 1e-6, "compliance_flag": 0},
        {"phase": "sweep", "cycle": "NaN", "loop": "inf", "leg": "set", "segment": "inf",
         "V_set_V": 2.0, "V_meas_V": 2.0, "I_A": 2e-6, "compliance_flag": 0},
        {"phase": "sweep", "cycle": "2", "loop": "2", "leg": "set", "segment": "1",
         "V_set_V": 3.0, "V_meas_V": 3.0, "I_A": 3e-6, "compliance_flag": 1},
    ]
    loops = mem_analysis.sweep_loops(rows, cycle=2)
    assert list(loops) == [2] and len(loops[2][1]) == 1

    all_loops = mem_analysis.sweep_loops(rows)
    assert 1 in all_loops and 0 in all_loops[1]

    segs = mem_analysis.endurance_leg_segments(rows, cycle=2)
    assert len(segs) == 1 and segs[0][0] == "set" and segs[0][1] == 1

    # Unsorted cycles + NaN cycle entry must not crash and must return earliest cycle
    assert mem_analysis.first_failure_cycle(
        [float("nan"), 5, 2, 3, 4, 1],
        [1.0, 5.0, 5.0, 5.0, 50.0, 50.0],
        threshold=10.0,
        k=2,
    ) == 2


def test_memristor_pf_and_read_curve_reject_nonfinite():
    tab = mem_analysis._TabBase.__new__(mem_analysis._TabBase)
    tab.params = {"x": _Var("nan"), "y": _Var("inf")}
    with pytest.raises(ValueError, match="finite"):
        tab.pf("x", "X", 0.0)
    with pytest.raises(ValueError, match="finite"):
        tab.pf("y", "Y", 0.0)

    t, r = mem_analysis.read_curve([
        {"phase": "read", "t_since_write_s": "1.0", "R_ohm": "inf"},
        {"phase": "read", "t_since_write_s": "inf", "R_ohm": "1e4"},
        {"phase": "read", "t_since_write_s": "2.0", "R_ohm": "1e5"},
    ])
    assert list(t) == [2.0] and list(r) == [1e5]


# ===========================================================================
# 9. FINAL-A-080: PE_plotter.py guards self.log() before self.console exists
# ===========================================================================

def test_pe_plotter_log_before_console_buffers_and_flushes():
    app = pe_plotter.PEPlotterAppGUI.__new__(pe_plotter.PEPlotterAppGUI)
    # Calling log() before self.console exists must NOT raise AttributeError
    app.log("Warning: Could not load logo. bad image")
    assert app._pending_logs == ["Warning: Could not load logo. bad image"]

    # Once console is created, a real widget or mock receives flushed logs
    recorded = []

    class _FakeConsole:
        def config(self, **_kw):
            pass

        def insert(self, _where, text):
            recorded.append(text)

        def see(self, _where):
            pass

    app.console = _FakeConsole()
    for msg in list(app._pending_logs):
        app._pending_logs.clear()
        app.log(msg)
    assert len(recorded) == 1 and "Could not load logo" in recorded[0]


@pytest.mark.real_windows
def test_pe_plotter_startup_survives_corrupt_logo(tmp_path):
    import subprocess
    bad_logo = tmp_path / "corrupt.png"
    bad_logo.write_bytes(b"not a valid png")
    code = (
        "import sys, tkinter as tk; sys.path.insert(0, sys.argv[1]); "
        "from pica.utils import PE_plotter as m; "
        "m.PEPlotterAppGUI.LOGO_FILE_PATH = sys.argv[2]; "
        "root = tk.Tk(); root.withdraw(); "
        "app = m.PEPlotterAppGUI(root); "
        "text = app.console.get('1.0', 'end'); "
        "assert (not m.PIL_AVAILABLE) or ('Warning: Could not load logo.' in text); "
        "assert 'Welcome to the PICA PE Hysteresis Plotter Utility.' in text; "
        "root.destroy(); print('OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code, REPO_ROOT, str(bad_logo)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stderr[-2000:]
