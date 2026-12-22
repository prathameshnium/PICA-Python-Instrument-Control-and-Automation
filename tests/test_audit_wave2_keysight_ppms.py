"""Wave 2 regression tests for PPMS (Master/Sync x L350/L340/CC34) and
Field_Step_Freq_Scan_E4980A_GUI.py:

  - FINAL-C-02: LCR_Backend.close_instrument() isolates safe_ramp_dc_bias(0.0),
    fallback ':BIAS:VOLT 0', ':BIAS:STAT OFF', ':DISP:PAGE MEAS', and
    inst.close() into separate try/except steps across all 7 modules so a ramp
    error or :BIAS:VOLT? timeout NEVER skips :BIAS:STAT OFF.
  - FINAL-C-05 (Part A): Tightened Lake Shore Model 350 *IDN? enforcement
    (MODEL350 / MODEL 350) in the 3 LS350 modules, closing and rejecting
    non-350 instruments (e.g., Model 340, Cryo-con 34, E4980A, or serial
    numbers merely containing '350').
  - FINAL-C-05 (Part B): Removal of unsafe found[0] auto-select fallback in
    _scan_for_visa() across all 6 PPMS GUIs and Field_Step_Freq_Scan_E4980A_GUI.
  - Mouse-wheel scroll-bleed guard: TCombobox/TSpinbox <MouseWheel>,
    <Button-4>, <Button-5> unbound on root in all 7 GUIs.
  - Preservation of required L350 rewrite markers (COOL-DUMP-1, ISSUE53-AB).
"""

import importlib.util
import inspect
import os
import sys
from unittest.mock import patch

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
KEYSIGHT_DIR = os.path.join(REPO_ROOT, "pica", "keysight")

ALL_SEVEN_FILES = [
    ("master_ls350", "PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py", "PPMSMasterGUI"),
    ("master_l340", "PPMS_Dielectric_Master_Tscan_Fscan_L340_E4980A_GUI.py", "PPMSMasterGUI"),
    ("master_cc34", "PPMS_Dielectric_Master_Tscan_Fscan_CC34_E4980A_GUI.py", "PPMSMasterGUI"),
    ("sync_ls350", "PPMS_Sync_Freq_Scan_E4980A_GUI.py", "PPMSSyncGUI"),
    ("sync_l340", "PPMS_Sync_Freq_Scan_L340_E4980A_GUI.py", "PPMSSyncGUI"),
    ("sync_cc34", "PPMS_Sync_Freq_Scan_CC34_E4980A_GUI.py", "PPMSSyncGUI"),
    ("field_step", "Field_Step_Freq_Scan_E4980A_GUI.py", "FieldStepFreqScanGUI"),
]

PPMS_SIX_FILES = ALL_SEVEN_FILES[:6]
LS350_THREE_FILES = [
    ALL_SEVEN_FILES[0],
    ALL_SEVEN_FILES[3],
    ALL_SEVEN_FILES[6],
]

_LOADED_MODULES = {}


def _load_mod(tag, filename):
    if tag not in _LOADED_MODULES:
        path = os.path.join(KEYSIGHT_DIR, filename)
        spec = importlib.util.spec_from_file_location(
            f"_wave2_ppms_test_{tag}", path
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        _LOADED_MODULES[tag] = mod
    return _LOADED_MODULES[tag]


# ===========================================================================
# 1. FINAL-C-02: Isolated LCR_Backend.close_instrument() shutdown steps
# ===========================================================================

class _ScriptedLCRInst:
    def __init__(self, fail_writes=(), fail_close=False):
        self.fail_writes = set(fail_writes)
        self.fail_close = fail_close
        self.writes = []
        self.closed = False

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd in self.fail_writes:
            raise IOError(f"VISA timeout on {cmd}")

    def close(self):
        self.closed = True
        if self.fail_close:
            raise IOError("VISA close error")


@pytest.mark.parametrize(
    "tag,filename,_cls", ALL_SEVEN_FILES, ids=[x[0] for x in ALL_SEVEN_FILES]
)
def test_final_c02_ramp_error_still_sends_bias_zero_and_bias_off(tag, filename, _cls):
    """When safe_ramp_dc_bias(0.0) raises (e.g., :BIAS:VOLT? timeout),
    close_instrument() must fall back to ':BIAS:VOLT 0' AND still send
    ':BIAS:STAT OFF' and ':DISP:PAGE MEAS', then close the session."""
    mod = _load_mod(tag, filename)
    backend = object.__new__(mod.LCR_Backend)
    inst = _ScriptedLCRInst()
    backend.instrument = inst
    backend.has_opt001 = True

    def _boom(_target):
        raise IOError("VI_ERROR_TMO on :BIAS:VOLT?")

    backend.safe_ramp_dc_bias = _boom

    with patch.object(mod.time, "sleep", lambda *_a, **_k: None):
        backend.close_instrument()

    assert ":BIAS:VOLT 0" in inst.writes
    assert ":BIAS:STAT OFF" in inst.writes
    assert ":DISP:PAGE MEAS" in inst.writes
    assert inst.writes.index(":BIAS:VOLT 0") < inst.writes.index(":BIAS:STAT OFF")
    assert inst.closed is True
    assert backend.instrument is None


@pytest.mark.parametrize(
    "tag,filename,_cls", ALL_SEVEN_FILES, ids=[x[0] for x in ALL_SEVEN_FILES]
)
def test_final_c02_both_ramp_and_bias_zero_fail_still_sends_bias_off(tag, filename, _cls):
    """Even if both safe_ramp_dc_bias(0.0) and ':BIAS:VOLT 0' raise,
    ':BIAS:STAT OFF' must STILL be sent and instrument cleared to None."""
    mod = _load_mod(tag, filename)
    backend = object.__new__(mod.LCR_Backend)
    inst = _ScriptedLCRInst(fail_writes={":BIAS:VOLT 0"}, fail_close=True)
    backend.instrument = inst
    backend.has_opt001 = True
    backend.safe_ramp_dc_bias = lambda _t: (_ for _ in ()).throw(RuntimeError("ramp err"))

    with patch.object(mod.time, "sleep", lambda *_a, **_k: None):
        backend.close_instrument()

    assert ":BIAS:VOLT 0" in inst.writes
    assert ":BIAS:STAT OFF" in inst.writes
    assert ":DISP:PAGE MEAS" in inst.writes
    assert inst.closed is True
    assert backend.instrument is None


@pytest.mark.parametrize(
    "tag,filename,_cls", ALL_SEVEN_FILES, ids=[x[0] for x in ALL_SEVEN_FILES]
)
def test_final_c02_non_opt001_bias_zero_error_still_sends_bias_off(tag, filename, _cls):
    """For non-Option-001 units, a ':BIAS:VOLT 0' error must not skip
    ':BIAS:STAT OFF'."""
    mod = _load_mod(tag, filename)
    backend = object.__new__(mod.LCR_Backend)
    inst = _ScriptedLCRInst(fail_writes={":BIAS:VOLT 0"})
    backend.instrument = inst
    backend.has_opt001 = False

    with patch.object(mod.time, "sleep", lambda *_a, **_k: None):
        backend.close_instrument()

    assert inst.writes == [":BIAS:VOLT 0", ":BIAS:STAT OFF", ":DISP:PAGE MEAS"]
    assert inst.closed is True
    assert backend.instrument is None


@pytest.mark.parametrize(
    "tag,filename,_cls", ALL_SEVEN_FILES, ids=[x[0] for x in ALL_SEVEN_FILES]
)
def test_final_c02_successful_ramp_skips_redundant_bias_zero_and_turns_off(tag, filename, _cls):
    """When safe_ramp_dc_bias(0.0) succeeds cleanly, close_instrument() does
    not send a redundant ':BIAS:VOLT 0', still sends ':BIAS:STAT OFF' and
    ':DISP:PAGE MEAS', and closes cleanly."""
    mod = _load_mod(tag, filename)
    backend = object.__new__(mod.LCR_Backend)
    inst = _ScriptedLCRInst()
    backend.instrument = inst
    backend.has_opt001 = True
    ramped_targets = []
    backend.safe_ramp_dc_bias = ramped_targets.append

    with patch.object(mod.time, "sleep", lambda *_a, **_k: None):
        backend.close_instrument()

    assert ramped_targets == [0.0]
    assert ":BIAS:VOLT 0" not in inst.writes
    assert inst.writes == [":BIAS:STAT OFF", ":DISP:PAGE MEAS"]
    assert inst.closed is True
    assert backend.instrument is None


# ===========================================================================
# 2. FINAL-C-05 (Part A): Strict Lake Shore Model 350 *IDN? enforcement
# ===========================================================================

@pytest.mark.parametrize(
    "tag,filename,_cls", LS350_THREE_FILES, ids=[x[0] for x in LS350_THREE_FILES]
)
def test_final_c05_is_lakeshore350_idn_helper(tag, filename, _cls):
    mod = _load_mod(tag, filename)
    for good in (
        "LSCI,MODEL350,LSA2FKB/#######,1.7",
        "Lake Shore Model 350, Rev 1.4",
        "FAKE,MODEL350,SIM,1.0",
        "lsci,model 350,123,1.0",
    ):
        assert mod.is_lakeshore350_idn(good) is True, (tag, good)
    for bad in (
        "LSCI,MODEL340,12345,1.0",
        "LSCI,MODEL336,12345,1.0",
        "Keysight,E4980A,MY1,A.02",
        "Cryocon Model 34, Rev 3.03A",
        "KEITHLEY,2400,SN350123,1.0",
        "",
        None,
    ):
        assert mod.is_lakeshore350_idn(bad) is False, (tag, bad)


class _FakeLSInst:
    def __init__(self, idn):
        self.idn = idn
        self.timeout = None
        self.writes = []
        self.closed = False

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        assert cmd == "*IDN?"
        return self.idn

    def close(self):
        self.closed = True


@pytest.mark.parametrize(
    "tag,filename,_cls",
    [ALL_SEVEN_FILES[0], ALL_SEVEN_FILES[3]],
    ids=["master_ls350", "sync_ls350"],
)
def test_final_c05_ppms_ls350_connect_rejects_non_350_and_closes(tag, filename, _cls):
    mod = _load_mod(tag, filename)

    # Accepts genuine Model 350
    good_inst = _FakeLSInst("LSCI,MODEL350,LSA2FKB,1.7")
    backend = object.__new__(mod.Probe_Thermometer_Backend)
    backend.lakeshore = None
    backend.visa_address = None
    backend.rm = type("_RM", (), {"open_resource": lambda _s, _a: good_inst})()
    assert backend.connect("GPIB1::12::INSTR") == "LSCI,MODEL350,LSA2FKB,1.7"
    assert backend.lakeshore is good_inst
    assert good_inst.closed is False

    # Rejects Model 340, Cryo-con 34, E4980A, and serial-containing-350
    for bad_idn in (
        "LSCI,MODEL340,12345,1.0",
        "Cryocon Model 34, Rev 3.03A",
        "Keysight,E4980A,MY1,A.02",
        "KEITHLEY,2400,SN350123,1.0",
    ):
        bad_inst = _FakeLSInst(bad_idn)
        backend2 = object.__new__(mod.Probe_Thermometer_Backend)
        backend2.lakeshore = None
        backend2.visa_address = None
        backend2.rm = type("_RM", (), {"open_resource": lambda _s, _a: bad_inst})()
        with pytest.raises(ConnectionError, match="Model 350"):
            backend2.connect("GPIB1::12::INSTR")
        assert bad_inst.closed is True, (tag, bad_idn)
        assert backend2.lakeshore is None, (tag, bad_idn)


def test_final_c05_field_step_ls350_init_and_reconnect_reject_non_350():
    mod = _load_mod("field_step", "Field_Step_Freq_Scan_E4980A_GUI.py")

    def _make_fake_pyvisa(inst):
        class _RM:
            def open_resource(self, _addr):
                return inst

        return type("_PyVISA", (), {"ResourceManager": staticmethod(_RM)})

    # Accepts genuine Model 350
    good_inst = _FakeLSInst("LSCI,MODEL350,12345,1.0")
    with patch.object(mod, "pyvisa", _make_fake_pyvisa(good_inst)):
        link = mod.Lakeshore350_Link("GPIB1::12::INSTR", channel="A", log=lambda _m: None)
    assert link.idn == "LSCI,MODEL350,12345,1.0"
    assert link.instrument is good_inst
    assert good_inst.writes == []

    # Rejects Model 340 / Cryo-con / E4980A in __init__
    for bad_idn in (
        "LSCI,MODEL340,12345,1.0",
        "Cryocon Model 34, Rev 3.03A",
        "KEITHLEY,2400,SN350123,1.0",
    ):
        bad_inst = _FakeLSInst(bad_idn)
        with patch.object(mod, "pyvisa", _make_fake_pyvisa(bad_inst)):
            with pytest.raises(ConnectionError, match="Model 350"):
                mod.Lakeshore350_Link("GPIB1::12::INSTR", channel="A", log=lambda _m: None)
        assert bad_inst.closed is True
        assert bad_inst.writes == []

    # Rejects non-350 on reconnect() too
    swap_inst = _FakeLSInst("LSCI,MODEL340,99999,1.0")
    link.rm = type("_RM", (), {"open_resource": lambda _s, _a: swap_inst})()
    with patch.object(mod.time, "sleep", lambda *_a, **_k: None):
        with pytest.raises(ConnectionError, match="Model 350"):
            link.reconnect()
    assert swap_inst.closed is True
    assert link.instrument is None


# ===========================================================================
# 3. FINAL-C-05 (Part B): No unsafe found[0] fallback in _scan_for_visa()
# ===========================================================================

class _FakeCombo:
    def __init__(self, initial=""):
        self._val = initial
        self._store = {"values": ()}

    def __setitem__(self, k, v):
        self._store[k] = v

    def __getitem__(self, k):
        return self._store[k]

    def set(self, v):
        self._val = v

    def get(self):
        return self._val


class _ScanDev:
    def __init__(self, idn):
        self.idn = idn
        self.timeout = None

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def query(self, cmd):
        assert cmd == "*IDN?"
        return self.idn

    def close(self):
        pass


class _ScanRM:
    def __init__(self, mapping):
        self.mapping = dict(mapping)

    def list_resources(self):
        return tuple(self.mapping.keys())

    def open_resource(self, addr):
        return _ScanDev(self.mapping[addr])


@pytest.mark.parametrize(
    "tag,filename,cls_name", PPMS_SIX_FILES, ids=[x[0] for x in PPMS_SIX_FILES]
)
def test_final_c05_ppms_scan_for_visa_never_falls_back_to_found0(tag, filename, cls_name):
    """When neither expected thermometer nor E4980A answers *IDN?, _scan_for_visa()
    must populate the dropdown list but leave both comboboxes empty (''), NEVER
    auto-selecting found[0] (an unrelated GPIB instrument)."""
    mod = _load_mod(tag, filename)
    cls = getattr(mod, cls_name)
    gui = object.__new__(cls)

    # Unrelated instruments: Keithley with '350' in serial + wrong thermometer
    bus_map = {
        "GPIB0::24::INSTR": "KEITHLEY,2400,SN350123,C32",
        "GPIB0::10::INSTR": "SRS,SR830,s/n12345,1.07",
    }
    rm = _ScanRM(bus_map)
    gui.thermo_backend = type("_T", (), {"rm": rm})()
    gui.lcr_backend = type("_L", (), {"rm": rm})()
    gui.ls_cb = _FakeCombo("STALE::ADDR")
    gui.lcr_cb = _FakeCombo("STALE::LCR")
    logs = []
    gui.log = logs.append

    with patch.object(mod, "PYVISA_AVAILABLE", True):
        gui._scan_for_visa()

    assert len(gui.ls_cb["values"]) == 2
    assert len(gui.lcr_cb["values"]) == 2
    assert gui.ls_cb.get() == "", (tag, gui.ls_cb.get())
    assert gui.lcr_cb.get() == "", (tag, gui.lcr_cb.get())
    assert any("unselected" in m.lower() for m in logs), (tag, logs)


def test_final_c05_field_step_scan_visa_never_selects_found0():
    mod = _load_mod("field_step", "Field_Step_Freq_Scan_E4980A_GUI.py")
    gui = object.__new__(mod.FieldStepFreqScanGUI)
    rm = _ScanRM({
        "GPIB0::24::INSTR": "KEITHLEY,2400,SN350123,C32",
        "GPIB1::12::INSTR": "LSCI,MODEL350,LSA2FKB,1.7",
    })
    gui.lcr = type("_L", (), {"rm": rm})()
    logs = []
    posted = []
    gui.log = logs.append
    gui._post = lambda *ev: posted.append(ev)

    with patch.object(mod, "PYVISA_AVAILABLE", True):
        gui._w_scan_visa()

    assert posted and posted[0][0] == "visa_list"
    assert len(posted[0][1]) == 2
    assert posted[0][2] is None  # E4980A not found -> must NOT fall back to found[0]
    assert any("No E4980A" in m for m in logs), logs


# ===========================================================================
# 4. Mouse-wheel scroll-bleed unbind (TCombobox & TSpinbox) across all 7 files
# ===========================================================================

@pytest.mark.parametrize(
    "tag,filename,cls_name", ALL_SEVEN_FILES, ids=[x[0] for x in ALL_SEVEN_FILES]
)
def test_combobox_spinbox_mousewheel_unbind_present(tag, filename, cls_name):
    mod = _load_mod(tag, filename)
    cls = getattr(mod, cls_name)
    method = cls.create_widgets if tag == "field_step" else cls._populate_left
    src = inspect.getsource(method)
    assert "TCombobox" in src and "TSpinbox" in src, tag
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        assert seq in src, (tag, seq)
    assert "unbind_class" in src, tag


# ===========================================================================
# 5. Frozen L350 rewrite markers preserved
# ===========================================================================

def test_frozen_l350_markers_preserved():
    with open(
        os.path.join(KEYSIGHT_DIR, "PPMS_Dielectric_Master_Tscan_Fscan_E4980A_GUI.py"),
        encoding="utf-8",
    ) as fh:
        assert "COOL-DUMP-1" in fh.read()
    with open(
        os.path.join(KEYSIGHT_DIR, "PPMS_Sync_Freq_Scan_E4980A_GUI.py"),
        encoding="utf-8",
    ) as fh:
        assert "ISSUE53-AB" in fh.read()
