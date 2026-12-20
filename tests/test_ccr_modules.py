"""
Tests for the CCR-only dual-controller modules (Issue #53 E & F):

  pica/lakeshore/T_Control_L350_L340_CCR_GUI.py          (CCR heating)
  pica/lakeshore/T_Sensing_CCR_GUI.py                    (CCR cooling log)
  pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py
  pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py
  pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py
  pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py
  pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py        (dielectric, heating)
  pica/keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py
  pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py
  pica/novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py
  pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py
  pica/keithley/k2400/RT_K2400_CCR_T_Sensing_GUI.py
  pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py
  pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py
  (the dielectric workers are tested in tests/test_temprature_scan_*ccr_*.py, the
  Keithley 2400 workers in tests/test_rt_k2400*_ccr_t_*.py)

PICA scripts are self-contained, so the LS350 + LS340 backend is a CCR
COMMON BLOCK copied into every file listed. The first test keeps the copies
identical; the rest exercise the block (loaded from the heating module)
against fake VISA sessions. No Tk window is created.

Runs under pytest or as plain python: python tests/test_ccr_modules.py
"""

import importlib.util
import math
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

CCR_FILES = (
    "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py",
    "pica/lakeshore/T_Sensing_CCR_GUI.py",
    "pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py",
    "pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py",
    "pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
    "pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py",
    "pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py",
    "pica/keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py",
    "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py",
    "pica/novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py",
    "pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py",
    "pica/keithley/k2400/RT_K2400_CCR_T_Sensing_GUI.py",
    "pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py",
    "pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py",
)
# Dielectric modules reset their ANALYZER (E4980A "*RST; *CLS", Alpha-AN
# "*RST") exactly as the other T-scans do; only their Lake Shore block is
# held to the no-*RST rule.
ANALYZER_RST_FILES = tuple(rel for rel in CCR_FILES
                           if rel.endswith(("_E4980A_GUI.py", "_AlphaAN_GUI.py")))
HEATING_FILES = CCR_FILES[0::2]
PASSIVE_FILES = CCR_FILES[1::2]
START = "# CCR COMMON BLOCK"
END = "# END OF CCR COMMON BLOCK"


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _block(rel):
    text = _read(rel)
    return text[text.index(START):text.index(END) + len(END)]


def _load(rel):
    name = "ccr_under_test_" + os.path.basename(rel)[:-3]
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


M = _load(CCR_FILES[0])


# --------------------------------------------------------------- fakes

class FakeInst:
    """Records writes; answers queries from a dict of state."""

    def __init__(self, idn, state=None, fail_queries=False):
        self.idn = idn
        self.writes = []
        self.state = dict(state or {})
        self.fail_queries = fail_queries
        self.closed = False

    def write(self, cmd):
        self.writes.append(cmd)
        head, _, args = cmd.partition(" ")
        parts = args.split(",")
        if head == "RANGE" and len(parts) == 2:
            self.state[f"RANGE? {parts[0]}"] = parts[1]
        elif head == "RANGE" and len(parts) == 1 and parts[0]:
            self.state["RANGE?"] = parts[0]
        elif head == "OUTMODE":
            self.state[f"OUTMODE? {parts[0]}"] = ",".join(parts[1:])

    def query(self, cmd):
        if cmd == "*IDN?":
            return self.idn
        if self.fail_queries:
            raise RuntimeError("VI_ERROR_TMO (-1073807339): Timeout")
        self.writes.append(cmd)
        return self.state.get(cmd, "0")

    def clear(self):
        pass

    def close(self):
        self.closed = True


class FakeRM:
    def __init__(self, inst):
        self.inst = inst

    def open_resource(self, addr):
        return self.inst


def _ls350(state=None):
    inst = FakeInst("LSCI,MODEL350,1234,1.0", state)
    ctl = M.LS350Control(resource_manager=FakeRM(inst), sleep_fn=lambda s: None)
    ctl.connect("GPIB0::12::INSTR")
    inst.writes.clear()
    return ctl, inst


# --------------------------------------------------------------- copies

def test_common_block_identical_and_ascii():
    ref = _block(CCR_FILES[0])
    assert ref.isascii()
    for rel in CCR_FILES[1:]:
        assert _block(rel) == ref, f"{rel}: CCR COMMON BLOCK drifted"


def test_no_shared_import_and_no_rst():
    for rel in CCR_FILES:
        text = _read(rel)
        assert "ccr_dual_controller" not in text, rel
        if rel in ANALYZER_RST_FILES:
            text = _block(rel)
        assert "'*RST'" not in text and '"*RST"' not in text, rel
    assert not os.path.exists(
        os.path.join(ROOT, "pica", "lakeshore", "ccr_dual_controller.py"))


def test_registered_in_launchers():
    from pica import cli, module_info
    main_text = _read("pica/main.py")
    for rel in CCR_FILES:
        dotted = rel[:-3].replace("/", ".")
        assert dotted in cli.ALL_GUI_MODULES, dotted
        assert rel.split("pica/", 1)[1] in main_text, rel
    for key in ("Lakeshore CCR Temp Control", "Lakeshore CCR Temp Monitor",
                "Delta Mode R-T (CCR)", "Delta Mode R-T (T_Sensing, CCR)",
                "K6517B R-T (CCR)", "K6517B R-T (T_Sensing, CCR)",
                "LCR Temp. Scan (CCR)", "LCR Temp. Scan (T_Sensing, CCR)",
                "Alpha-AN Temp. Scan (CCR)", "Alpha-AN Temp. Scan (T_Sensing, CCR)",
                "K2400 R-T (CCR)", "K2400 R-T (T_Sensing, CCR)",
                "K2400_2182 R-T (CCR)", "K2400_2182 R-T (T_Sensing, CCR)"):
        assert key in module_info.MODULE_INFO, key


# --------------------------------------------------------------- physics

def test_power_tables_25_ohm():
    assert math.isclose(M.out1_full_power(1, 4), 1.732 ** 2 * 25, rel_tol=1e-9)
    assert math.isclose(M.out2_full_power(25.0), 0.25)
    assert math.isclose(M.out2_full_power(100.0), 1.0)
    assert math.isclose(M.range_power(4, 75.0), 7.5)
    assert M.range_power(0, 75.0) == 0.0


def test_bumpless_helpers():
    assert math.isclose(M.bumpless_p(2.0, 5, 4), 2.0 * 10 ** 0.5)
    # Current display both sides: P scales by sqrt(Pfs_from / Pfs_to)
    assert math.isclose(M.cross_bumpless_p(6.3, 7.5, 0.25), round(6.3 * math.sqrt(30), 3))
    # MOUT seed matches watts and leaves headroom
    w = M.watts_from_output(50.0, 0.25)
    seed = M.mout_seed(w, 7.5)
    assert math.isclose(M.watts_from_output(seed, 7.5), w, rel_tol=1e-3)
    assert M.mout_seed(100.0, 0.25) == M.MOUT_SEED_MAX_PCT


def test_default_preset_uses_cooldown_findings():
    zones = M.CCR_ZONE_PRESETS[M.DEFAULT_CCR_PRESET]["zones"]
    assert [z[0] for z in zones] == [6.0, 18.0, 350.0]
    assert [z[1] for z in zones] == [2, 1, 1]
    assert zones[0][3][:3] == (10.0, 2.0, 0.0)          # Out 2 P=10
    assert zones[1][2][4] == 4 and zones[2][2][4] == 5   # Out 1 R4 then R5
    caps, default = M.parse_rate_table(M.RATE_TABLE_CCR_SLOW)
    assert caps == ((20.0, 0.3), (60.0, 0.5), (100.0, 1.0)) and default == 2.0


# --------------------------------------------------------------- handover

def _state_on_out2():
    st = M.HandoverState()
    st.active_zone, st.active_output = 0, 2
    st.active_range = {1: 0, 2: 5}
    return st


def test_handover_out2_to_out1_at_crossover():
    zones = M.ZONES_CCR_DUAL
    st = _state_on_out2()
    act = M.handover_decision(st, zones, 6.2, 6.5, {1: 0.0, 2: 60.0},
                              out1_full_w=75.0, out2_full_w=0.25, now=0.0)
    assert act["action"] == "handover"
    assert (act["from_output"], act["to_output"], act["range"]) == (2, 1, 4)
    w0 = M.watts_from_output(60.0, 0.25)
    assert math.isclose(act["watts"], w0)
    assert math.isclose(M.watts_from_output(act["mout"], 7.5), w0, rel_tol=1e-3)


def test_dual_zones_use_lab_tested_out1_pid():
    # Out 1 R5 = the Sep 2026 lab-tested CCR setting (P 0.5, I 4); R4 = the
    # same heater power one range down (P x sqrt(10) = 1.6).
    assert M.PID_CCR_LAB_R5 == (0.5, 4.0, 0.0)
    assert M.PID_CCR_LAB_R4 == (1.6, 4.0, 0.0)
    for zones in (M.ZONES_CCR_DUAL, M.ZONES_CCR_DUAL_STAGE):
        assert zones[1][2][:3] == M.PID_CCR_LAB_R4 and zones[1][2][4] == 4
        assert zones[2][2][:3] == M.PID_CCR_LAB_R5 and zones[2][2][4] == 5


def test_heater_resistance_fixed_25_ohm():
    # Both CCR heaters are fixed 25 ohm loads: no resistance field in the GUIs.
    assert M.OUT2_DEFAULT_RESISTANCE == 25.0
    for rel in HEATING_FILES:
        src = _read(rel)
        assert "out2_res_entry" not in src and "htr_res_cb" not in src, rel


def test_auto_handover_flags_mout_for_ramp_down():
    st = _state_on_out2()
    act = M.handover_decision(st, M.ZONES_CCR_DUAL, 6.2, 6.5, {1: 0.0, 2: 60.0},
                              out1_full_w=75.0, out2_full_w=0.25, now=0.0)
    assert act["mout_auto"] is True and act["mout"] > 0


def test_mout_bleed_ramps_seed_linearly_to_zero():
    st = M.HandoverState()
    st.active_mout[1] = 30.0
    M.start_mout_bleed(st, 1, 30.0, now=0.0)
    assert M.mout_bleed_due(st, now=0.0) == []                 # nothing due yet
    assert M.mout_bleed_due(st, now=5.0) == []                 # 0.25 % < 0.5 % step
    assert M.mout_bleed_due(st, now=300.0) == [(1, 15.0)]      # halfway
    st.active_mout[1] = 15.0
    assert M.mout_bleed_due(st, now=301.0) == []
    assert M.mout_bleed_due(st, now=M.MOUT_BLEED_S + 1) == [(1, 0.0)]
    M.stop_mout_bleed(st, 1)
    assert M.mout_bleed_due(st, now=9999.0) == []


def test_mout_bleed_ignores_zero_seed():
    st = M.HandoverState()
    M.start_mout_bleed(st, 2, 0.0, now=0.0)
    assert st.mout_bleed == {} and M.mout_bleed_due(st, now=100.0) == []


def test_heating_modules_run_the_mout_ramp_down():
    for rel in HEATING_FILES:
        src = _read(rel)
        assert "mout_bleed_due(" in src and "start_mout_bleed(" in src, rel


def test_no_handover_inside_out2_zone():
    st = _state_on_out2()
    assert M.handover_decision(st, M.ZONES_CCR_DUAL, 4.5, 5.0, {1: 0.0, 2: 40.0},
                               out1_full_w=75.0, out2_full_w=0.25, now=0.0) is None


def test_out2_saturation_forces_handover_after_30_s():
    st = _state_on_out2()
    args = dict(out1_full_w=75.0, out2_full_w=0.25)
    htr = {1: 0.0, 2: 100.0}
    assert M.handover_decision(st, M.ZONES_CCR_DUAL, 4.0, 5.0, htr, now=0.0, **args) is None
    assert M.handover_decision(st, M.ZONES_CCR_DUAL, 4.0, 5.0, htr, now=29.0, **args) is None
    act = M.handover_decision(st, M.ZONES_CCR_DUAL, 4.0, 5.0, htr, now=31.0, **args)
    assert act["action"] == "handover" and "saturated" in act["reason"]


def test_out1_upshift_when_saturated_below_r5():
    st = M.HandoverState()
    st.active_zone, st.active_output = 1, 1
    st.active_range = {1: 4, 2: 0}
    args = dict(out1_full_w=75.0, out2_full_w=0.25)
    htr = {1: 100.0, 2: 0.0}
    assert M.handover_decision(st, M.ZONES_CCR_DUAL, 10.0, 15.0, htr, now=0.0, **args) is None
    act = M.handover_decision(st, M.ZONES_CCR_DUAL, 10.0, 15.0, htr, now=31.0, **args)
    assert act == {"action": "upshift", "output": 1, "from_range": 4, "to_range": 5,
                   "reason": act["reason"]}


def test_ls350_handover_turns_old_heater_off_before_new_on():
    ctl, inst = _ls350({"OUTMODE? 1": "1,1,0"})
    ctl.handover(2, 1, "A", (6.3, 2.0, 0.0), 30.0, 4, target_k=300.0,
                 rate_k_min=0.3, current_temp=6.0, carry_sp=6.4)
    w = [c for c in inst.writes if not c.endswith("?") and "?" not in c]
    assert "*RST" not in w
    off = w.index("RANGE 2,0")
    on = w.index("RANGE 1,4")
    assert off < on
    assert w.index("PID 1,6.3,2,0") < on and w.index("MOUT 1,30.00") < on
    assert w.index("SETP 1,6.400") < w.index("RAMP 1,1,0.3") < w.index("SETP 1,300.000")
    assert w[-1] == "SETP 2,6.000"          # idle output pinned to T_meas


def test_lower_power_first_ordering():
    ctl, inst = _ls350({"RANGE? 1": "5"})
    ctl.send_output_settings(1, 6.3, 2.0, 0.0, 0.0, 4)
    w = [c for c in inst.writes if "?" not in c]
    assert w[0] == "RANGE 1,4"              # range down before PID / MOUT
    inst.writes.clear()
    inst.state["RANGE? 1"] = "4"
    ctl.send_output_settings(1, 2.0, 2.0, 0.0, 0.0, 5)
    w = [c for c in inst.writes if "?" not in c]
    assert w[-1] == "RANGE 1,5"             # range up only after PID / MOUT


def test_safe_off_both_outputs_even_if_one_fails():
    ctl, inst = _ls350()
    real_write = inst.write

    def flaky(cmd):
        if cmd == "RANGE 1,0":
            raise RuntimeError("bus error")
        real_write(cmd)

    inst.write = flaky
    probs = ctl.safe_off()
    assert any("RANGE 1,0" in p for p in probs)
    assert "RANGE 2,0" in inst.writes and "MOUT 2,0" in inst.writes


def test_connect_rejects_swapped_addresses():
    inst = FakeInst("LSCI,MODEL340,1234,1.0")
    ctl = M.LS350Control(resource_manager=FakeRM(inst), sleep_fn=lambda s: None)
    try:
        ctl.connect("GPIB0::19::INSTR")
    except RuntimeError as e:
        assert "swapped" in str(e)
    else:
        raise AssertionError("LS340 accepted as LS350")
    assert inst.writes == [] and inst.closed


# --------------------------------------------------------------- LS340

def test_ls340_read_ab_and_never_raises():
    inst = FakeInst("LSCI,MODEL340,1,1", {"KRDG? A": "45.5", "KRDG? B": "47.25",
                                           "RDGST? A": "0", "RDGST? B": "16"})
    r = M.LS340Reader(resource_manager=FakeRM(inst), sleep_fn=lambda s: None)
    r.connect("GPIB0::19::INSTR")
    ta, tb, sa, sb = r.read_ab(now=0.0)
    assert (ta, tb, sa, sb) == (45.5, 47.25, "OK", "temp underrange")
    assert all("RANGE" not in c and "SETP" not in c for c in inst.writes)

    # A dead LS340 costs FAIL_LIMIT timeouts, then nothing until the retry.
    inst.fail_queries = True
    for k in range(M.LS340Reader.FAIL_LIMIT):
        ta, tb, sa, sb = r.read_ab(now=float(k))
        assert math.isnan(ta) and sa == "timeout"
    assert not r.is_connected and r.is_requested
    n_queries = len(inst.writes)
    for k in range(5, 30):
        assert r.read_ab(now=float(k))[2] == "no response"
    assert len(inst.writes) == n_queries          # no bus traffic while backing off
    inst.fail_queries = False
    assert r.read_ab(now=40.0)[0] == 45.5          # reconnected by itself
    assert r.is_connected


class DeadRM:
    def open_resource(self, addr):
        raise RuntimeError("VI_ERROR_RSRC_NFOUND")


def test_ls340_missing_at_start_never_raises():
    r = M.LS340Reader(resource_manager=DeadRM())
    err = r.try_connect("GPIB0::19::INSTR")
    assert "RSRC_NFOUND" in err and r.is_requested and not r.is_connected
    ta, tb, sa, sb = r.read_ab()
    assert math.isnan(ta) and math.isnan(tb) and sa == "no response"


def test_ls340_wrong_model_is_not_retried():
    r = M.LS340Reader(resource_manager=FakeRM(FakeInst("LSCI,MODEL350,1,1")))
    assert "not a Lake Shore Model 340" in r.try_connect("GPIB0::12::INSTR")
    assert not r.is_requested


def test_ls340_log_is_a_separate_flagged_file(tmp_path=None):
    import tempfile
    folder = str(tmp_path) if tmp_path else tempfile.mkdtemp()
    data = os.path.join(folder, "run_20261215_CCR.csv")
    log = M.LS340LogFile()
    path = log.open(data, "", "Cold Head", "Sample Stage")
    assert path == os.path.join(folder, "run_20261215_CCR_LS340.csv")
    assert log.write("2026-12-15 10:00:00", 1.0, 45.5, 47.25, "OK", "OK") is None
    assert log.write("2026-12-15 10:00:02", 3.0, math.nan, math.nan,
                     "timeout", "timeout") is None
    log.close()
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert "not answering at start" in lines[0]
    assert lines[2].split(",") == list(M.LS340LogFile.HEADER)
    assert lines[3].endswith(",OK,OK,")
    assert lines[4].endswith("NaN,NaN,timeout,timeout,FLAG")


def test_sample_files_carry_no_ls340_columns():
    for rel in CCR_FILES:
        gui_part = _read(rel).split(END, 1)[1]
        assert "T_LS340_A_K" not in gui_part and "RDGST_340A" not in gui_part, rel
        assert "LS340LogFile()" in gui_part, rel


def test_ls340_cannot_stop_the_heating_run():
    gui_part = _read(CCR_FILES[0]).split(END, 1)[1]
    assert "LS340 {ch_name} safety cutoff" not in gui_part
    for rel in CCR_FILES:
        gui_part = _read(rel).split(END, 1)[1]
        assert "ls340.connect(" not in gui_part, rel     # only try_connect


def test_ls340_reader_without_session():
    r = M.LS340Reader(resource_manager=FakeRM(None))
    assert r.read_ab()[2] == "disconnected"


# --------------------------------------------------------------- misc

def test_rate_tracker_k_per_min():
    rt = M.RateTracker(window_s=30.0)
    rate = 0.0
    for s in range(0, 61, 2):
        rate = rt.update(float(s), 100.0 - 0.05 * s)   # -3 K/min
    assert math.isclose(rate, -3.0, rel_tol=1e-6)
    assert math.isnan(rt.update(62.0, float("nan")))


def test_ascii_label():
    assert M.ascii_label("R → T, 5 µA, 10 Ω ± 1") == "R -> T, 5 uA, 10 Ohm +/- 1"


def test_keithley_idn_and_delta_param_validation():
    M.validate_keithley_idn("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234,D04")
    for bad in ("LSCI,MODEL350,1,1", "LSCI,MODEL340,1,1", ""):
        try:
            M.validate_keithley_idn(bad)
        except RuntimeError as e:
            assert "6221" in str(e)
        else:
            raise AssertionError(f"Accepted non-6221 IDN: {bad}")
    M.validate_delta_params(1e-6, 10.0)
    M.validate_delta_params(-0.1, 105.0)
    for cur, comp in ((0.0, 10.0), (0.2, 10.0), (1e-6, 0.05), (1e-6, 120.0)):
        try:
            M.validate_delta_params(cur, comp)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Accepted invalid delta params: {(cur, comp)}")


def test_lag_watchdog_pause_and_resume():
    wd_off = M.LagWatchdog(enabled=False)
    assert wd_off.check(10.0, 50.0, 1.0) is None
    wd = M.LagWatchdog(enabled=True, min_lag_k=5.0)
    assert wd.threshold_k(1.0) == 10.0
    assert wd.check(15.0, 20.0, 1.0) is None
    assert wd.check(15.0, 26.0, 1.0) == "pause"
    assert wd.paused
    assert wd.check(18.0, 25.0, 1.0) is None
    assert wd.check(21.0, 25.0, 1.0) == "resume"
    assert not wd.paused


def test_live_zone_reload_switches_outputs_via_handover():
    st = _state_on_out2()
    st.active_zone = None  # simulates live "Apply zone table" reload
    act = M.handover_decision(st, M.ZONES_CCR_DUAL, 10.0, 10.5, {1: 0.0, 2: 50.0},
                              out1_full_w=75.0, out2_full_w=0.25, now=0.0)
    assert act["action"] == "handover"
    assert (act["from_output"], act["to_output"], act["range"]) == (2, 1, 4)


def test_identify_resources_skips_serial_ports():
    opened = []

    class RecordingRM:
        def open_resource(self, addr):
            opened.append(addr)
            return FakeInst(f"LSCI,MODEL350,{addr}")

    ctl = M.LS350Control(resource_manager=RecordingRM(), sleep_fn=lambda s: None)
    replies = ctl.identify_resources(["ASRL1::INSTR", "GPIB0::12::INSTR", "USB0::1::INSTR"])
    assert opened == ["GPIB0::12::INSTR", "USB0::1::INSTR"]
    assert "ASRL1::INSTR" not in replies and len(replies) == 2


def test_pin_setpoints_turns_ramp_off_and_pins():
    ctl, inst = _ls350()
    ctl.pin_setpoints((1, 2), 42.5)
    assert inst.writes == ["RAMP 1,0,0", "SETP 1,42.500", "RAMP 2,0,0", "SETP 2,42.500"]


def test_ls340_log_buffers_transient_disk_errors(tmp_path=None):
    import tempfile
    folder = str(tmp_path) if tmp_path else tempfile.mkdtemp()
    data = os.path.join(folder, "run_buf_CCR.csv")
    log = M.LS340LogFile()
    path = log.open(data, "LSCI,MODEL340,1,1", "Cold Head", "Sample Stage")

    real_writer = log.writer
    fail_once = [True]

    class FlakyWriter:
        def writerow(self, row):
            if fail_once[0]:
                fail_once[0] = False
                raise OSError("disk hiccup")
            real_writer.writerow(row)

    log.writer = FlakyWriter()
    warn = log.write("2026-12-15 10:00:00", 1.0, 10.0, 11.0, "OK", "OK")
    assert warn and "buffering" in warn
    assert log.write("2026-12-15 10:00:02", 3.0, 10.5, 11.5, "OK", "OK") is None
    log.close()
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert len(lines) == 5  # 2 comments + 1 header + 2 buffered/flushed data rows
    assert lines[3].startswith("2026-12-15 10:00:00,1.00,10.0000")
    assert lines[4].startswith("2026-12-15 10:00:02,3.00,10.5000")


def test_passive_modules_never_enable_heaters():
    for rel in PASSIVE_FILES:
        gui_part = _read(rel).split(END, 1)[1]
        for forbidden in ("start_ramp(", "start_ramp_single(", ".handover(", ".set_pid(", ".send_output_settings("):
            assert forbidden not in gui_part, f"{rel} calls {forbidden}"


def test_heating_csv_note_matches_header_width():
    import tempfile
    folder = tempfile.mkdtemp()
    gui_cls = M.CCRTempControlGUI
    dummy = object.__new__(gui_cls)
    dummy.save_dir = folder
    dummy.ls350 = type("S", (), {"idn": "LSCI,MODEL350,1,1"})()
    dummy.ls340 = type("R", (), {"is_requested": False, "idn": ""})()
    dummy.ls340_log = M.LS340LogFile()
    dummy.params = {"target": 300.0, "rate": 1.0, "input": "A", "max_temp": 355.0,
                    "label_a": "Cold Head", "label_b": "Sample Stage"}
    dummy.preset_var = type("V", (), {"get": lambda self: M.DEFAULT_CCR_PRESET})()
    dummy.start_time = 0.0
    dummy._pending_csv_rows = M.deque(maxlen=50)
    dummy.log = lambda msg: None
    dummy.data_file = None
    dummy.csv_writer = None
    dummy._open_data_file()
    dummy._csv_note("test note")
    dummy._close_data_file()
    with open(dummy.data_filepath, encoding="utf-8") as f:
        rows = list(M.csv.reader(f))
    assert len(rows[3]) == 11
    assert len(rows[4]) == 11 and rows[4][-1] == "test note"


# ------------------------------------------- GUI fixes (20 Dec 2026)
# Start clears the plot, Cooling / Natural warming toggle, larger T fonts.
# The GUI classes are made with __new__: no Tk window is ever created.

START_FUNCS = ("start_measurement", "start_ramp", "start_monitoring", "_launch_worker")


def _gui_class(mod):
    for obj in vars(mod).values():
        if isinstance(obj, type) and "_clear_plot_for_new_run" in vars(obj):
            return obj
    raise AssertionError(f"{mod.__name__}: no class defines _clear_plot_for_new_run")


def _method_source(rel, name):
    gui = _read(rel).split(END, 1)[1]
    head = f"\n    def {name}(self"
    if head not in gui:
        return ""
    body = gui[gui.index(head) + 1:]
    nxt = body.find("\n    def ", 1)
    return body if nxt < 0 else body[:nxt]


class _FakeCanvas:
    def __init__(self):
        self.draws = 0

    def draw_idle(self):
        self.draws += 1


def test_start_clears_every_plot_line():
    from matplotlib.figure import Figure
    for rel in CCR_FILES:
        g = object.__new__(_gui_class(_load(rel)))
        g.figure = Figure()
        ax1, ax2 = g.figure.add_subplot(211), g.figure.add_subplot(212)
        g.line_main, = ax1.plot([280.0, 290.0, 300.0], [1.0, 2.0, 3.0])
        g.line_sub2_340a, = ax2.plot([0.0, 10.0], [300.0, 290.0])
        zero = ax2.axhline(0.0)                    # reference line, not run data
        g.canvas = _FakeCanvas()
        g.logged = []
        g.log = g.logged.append
        g._clear_plot_for_new_run()
        for ln in (g.line_main, g.line_sub2_340a):
            assert len(ln.get_xdata()) == 0 and len(ln.get_ydata()) == 0, rel
        assert len(zero.get_xdata()) == 2, rel
        assert g.canvas.draws == 1 and g.logged == [], rel

        # ... and Start calls it once the run buffers have been reset
        src = [s for s in (_method_source(rel, n) for n in START_FUNCS)
               if "self._clear_plot_for_new_run()" in s]
        assert len(src) == 1, rel
        s = src[0]
        reset = s.find("lst.clear()") if "lst.clear()" in s else s.find("_prepare_run_storage(")
        assert 0 <= reset < s.index("self._clear_plot_for_new_run()"), rel
        assert s.index("self._clear_plot_for_new_run()") < max(
            s.find("threading.Thread("), s.find("self._schedule_poll("), s.find("self.ls350.set_heater_range")), rel


def test_clear_plot_failure_never_blocks_start():
    g = object.__new__(_gui_class(_load(CCR_FILES[1])))
    g.logged = []
    g.log = g.logged.append                        # no figure/canvas at all
    g._clear_plot_for_new_run()
    assert g.logged and "could not clear the plot" in g.logged[0]


def test_live_temperature_fonts_are_larger():
    for rel in CCR_FILES:
        cls = _gui_class(_load(rel))
        assert 1.3 <= cls.FONT_T_LIVE[1] / 26 <= 1.5, rel        # was ('Segoe UI', 26, 'bold')
        assert 1.3 <= cls.FONT_T_CARD[1] / 11 <= 1.5, rel        # was ('Segoe UI', 11, 'bold')
        gui = _read(rel).split(END, 1)[1]
        assert "font=self.FONT_T_LIVE" in gui and "('Segoe UI', 26, 'bold')" not in gui, rel
        card = _method_source(rel, "_make_metric_card")
        assert 'self.FONT_T_CARD if title in ("LS340 A", "LS340 B")' in card, rel


def test_passive_mode_toggle_is_locked_while_running():
    for rel in PASSIVE_FILES:
        mod = _load(rel)
        assert mod.PASSIVE_MODES == ("Cooling", "Natural warming"), rel
        assert "tk.StringVar(value=PASSIVE_MODES[0])" in _read(rel), rel     # default Cooling
        states = _method_source(rel, "_refresh_states")
        assert "for rb in self.passive_mode_rbs:" in states, rel


class _DictRM:
    def __init__(self, sessions):
        self.sessions = sessions

    def open_resource(self, addr):
        return self.sessions[addr]


def _passive_keithley_header(rel, setup_name, k_idn, extra_cfg, mode, primary=None):
    """Run a Keithley passive worker up to its file header (Stop is already
    set, so no point is taken) and return the CSV rows. primary = a choice
    of the big-readout selector, set on the GUI before the worker runs."""
    import queue
    import tempfile
    import threading
    import types
    mod = _load(rel)
    g = object.__new__(_gui_class(mod))
    g.stop_event = threading.Event()
    g.stop_event.set()
    g.data_queue = queue.Queue()
    g.cmd_queue = queue.Queue()
    g.worker_done = threading.Event()
    if primary is not None:
        g.primary_sensor_var = _FakeVar(primary)
    ls350 = FakeInst("LSCI,MODEL350,1234,1.0", {"RANGE? 1": "0", "RANGE? 2": "0"})
    rm = _DictRM({"GPIB0::12::INSTR": ls350, "GPIB0::24::INSTR": FakeInst(k_idn)})
    saved = (mod._pyvisa, getattr(mod, setup_name))
    mod._pyvisa = types.SimpleNamespace(ResourceManager=lambda: rm)
    setattr(mod, setup_name, lambda *a, **k: None)
    path = os.path.join(tempfile.mkdtemp(), "run.csv")
    cfg = {'sample': "TestSample", 'delay': 0.2, 'window_s': 30.0, 'stop_temp': None,
           'input': "A", 'k_visa': "GPIB0::24::INSTR", 'ls350_visa': "GPIB0::12::INSTR",
           'ls340_visa': "", 'label_a': "Cold Head", 'label_b': "Sample Stage",
           'guard': mod.GUARD_MODES[0], 'filepath': path, 'passive_mode': mode}
    cfg.update(extra_cfg)
    try:
        g._run_worker(cfg)
    finally:
        mod._pyvisa = saved[0]
        setattr(mod, setup_name, saved[1])
    msgs = []
    while not g.data_queue.empty():
        msgs.append(g.data_queue.get_nowait())
    assert not [p for k, p in msgs if k == "error"], msgs
    with open(path, encoding="utf-8", newline="") as f:
        return list(M.csv.reader(f))


def test_passive_mode_reaches_the_delta_and_k6517b_headers():
    cases = (
        (CCR_FILES[3], "setup_keithley_delta", "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,A01",
         {'current': 1.0e-6, 'compliance': 10.0}),
        (CCR_FILES[5], "setup_keithley_6517b", "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A01",
         {'source_v': 10.0}),
    )
    for rel, setup_name, k_idn, extra in cases:
        for mode in ("Cooling", "Natural warming"):
            rows = _passive_keithley_header(rel, setup_name, k_idn, extra, mode)
            assert rows[0][0].startswith("# Sample:") and "Passive CCR" in rows[0][0], rel
            assert rows[1] == [f"# Passive mode: {mode}"], rel
            assert rows[2][0].startswith("# LS350:"), rel


def test_passive_mode_reaches_the_t_sensing_header():
    import tempfile
    mod = _load(CCR_FILES[1])
    for mode in ("Cooling", "Natural warming"):
        dummy = object.__new__(_gui_class(mod))
        dummy.save_dir = tempfile.mkdtemp()
        dummy.ls350 = type("S", (), {"idn": "LSCI,MODEL350,1,1"})()
        dummy.ls340 = type("R", (), {"is_requested": False, "idn": ""})()
        dummy.ls340_log = mod.LS340LogFile()
        dummy.params = {"name": "TestRun", "input": "A", "guard": mod.GUARD_MODES[0],
                        "label_a": "Cold Head", "label_b": "Sample Stage",
                        "passive_mode": mode}
        dummy.log = lambda msg: None
        dummy._open_data_file()
        dummy.data_file.close()
        with open(dummy.data_filepath, encoding="utf-8", newline="") as f:
            rows = list(M.csv.reader(f))
        assert rows[0][0].startswith("# LS350:")
        assert rows[1] == [f"# Passive mode: {mode}"]
        assert rows[3][0] == "Timestamp"


# ------------------------------------------- Passive wording + primary sensor
# (20 Dec 2026): banner/log text follows the Cooling / Natural warming switch;
# the big T readout can show the LS350 sample, LS340 A or LS340 B (display
# only, Issue #53 N). Classes made with __new__: no Tk window.

class _FakeVar:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class _FakeLabel:
    def __init__(self, text="--", fg="#000000"):
        self.opts = {'text': text, 'fg': fg}

    def config(self, **kw):
        self.opts.update(kw)

    def cget(self, key):
        return self.opts[key]

    @property
    def text(self):
        return self.opts['text']


def _passive_texts(rel, g):
    """Evaluate every banner / log f-string that uses _passive_word."""
    gui = _read(rel).split(END, 1)[1]
    lits = re.findall(r"""f"[^"\n]*\{self\._passive_word\([^)]*\)\}[^"\n]*\"""", gui)
    assert len(lits) >= 2, rel
    env = {'self': g, 'e': 'boom', 'temp': 120.0, 'stop_t': 100.0}
    return [eval(lit, {}, env) for lit in lits]


def test_passive_banner_and_log_follow_the_mode():
    for rel in PASSIVE_FILES:
        mod = _load(rel)
        g = object.__new__(_gui_class(mod))
        texts = {}
        for mode in mod.PASSIVE_MODES:
            g.passive_mode_var = _FakeVar(mode)
            texts[mode] = _passive_texts(rel, g)
        cool, warm = texts["Cooling"], texts["Natural warming"]
        banner_c = [t for t in cool if t.startswith("PASSIVE ")]
        banner_w = [t for t in warm if t.startswith("PASSIVE ")]
        assert banner_c and all(t.startswith("PASSIVE COOLING ") for t in banner_c), rel
        assert banner_w and all(t.startswith("PASSIVE NATURAL WARMING ") for t in banner_w), rel
        assert not any("COOLING" in t.upper() for t in warm), (rel, warm)
        assert any("natural warming" in t.lower() for t in warm if not t.startswith("PASSIVE")), rel
        assert all(t.isascii() for t in cool + warm), rel
        # before a choice applies the wording is neutral
        gui = _read(rel).split(END, 1)[1]
        ready = re.findall(r'"READY: [^"]*"', gui)
        assert ready and not any("COOLING" in r for r in ready), (rel, ready)
        assert 'text="Start Cooling' not in gui, rel
        # the stop rule itself is untouched
        assert re.search(r"<= (cfg\['stop_temp'\]|stop_t)", gui), rel
        # no switch at all (older callers) -> cooling, as before
        del g.passive_mode_var
        assert g._passive_word('upper') == "COOLING", rel


def _display_gui(rel, primary="LS350 sample"):
    g = object.__new__(_gui_class(_load(rel)))
    g.lbl_current_temp = _FakeLabel("--- K", fg="#BIGFG")
    g.present = {k: _FakeLabel() for k in ("LS340 A", "LS340 B", "Points")}
    g.present_titles = {"LS340 A": _FakeLabel("340A (COLD HEAD)"),
                        "LS340 B": _FakeLabel("340B (SAMPLE STAGE)")}
    g.logged = []
    g.log = g.logged.append
    g.primary_sensor_var = _FakeVar(primary)
    return g


def test_primary_sensor_selector_swaps_display_only():
    for rel in CCR_FILES:
        cls = _gui_class(_load(rel))
        assert cls.PRIMARY_SENSORS == ("LS350 sample", "LS340 A (cold head)",
                                       "LS340 B (sample stage)"), rel
        g = _display_gui(rel)
        g._show_temp('350', 291.234)
        g._show_temp('A', 45.1, "45.10 K")
        g._show_temp('B', 290.5, "290.50 K")
        assert g.lbl_current_temp.text == "291.234 K", rel          # default = LS350
        assert g.present["LS340 A"].text == "45.10 K" and g.present["LS340 B"].text == "290.50 K"

        g.primary_sensor_var.set("LS340 A (cold head)")             # changed mid-run
        g._render_temp_display()
        assert g.lbl_current_temp.text == "45.100 K", rel
        assert g.present["LS340 A"].text == "291.234 K", rel        # LS350 moved into card A
        assert g.present_titles["LS340 A"].text == "LS350 SAMPLE", rel
        assert g.present["LS340 B"].text == "290.50 K", rel
        assert g.present_titles["LS340 B"].text == "340B (SAMPLE STAGE)", rel

        g.primary_sensor_var.set("LS340 B (sample stage)")
        g._show_temp('350', 291.0)                                 # next poll
        assert g.lbl_current_temp.text == "290.500 K", rel
        assert g.present["LS340 A"].text == "45.10 K", rel
        assert g.present_titles["LS340 A"].text == "340A (COLD HEAD)", rel
        assert g.present["LS340 B"].text == "291.000 K", rel
        assert g.present_titles["LS340 B"].text == "LS350 SAMPLE", rel

        g.primary_sensor_var.set("LS350 sample")
        g._render_temp_display()
        assert g.lbl_current_temp.text == "291.000 K", rel
        assert g.lbl_current_temp.cget('fg') == "#BIGFG", rel
        assert g.present["LS340 B"].text == "290.50 K", rel
        assert g.present_titles["LS340 B"].text == "340B (SAMPLE STAGE)", rel
        assert g.logged == [], rel


def test_primary_sensor_nan_or_absent_ls340_shows_dashes():
    for rel in CCR_FILES:
        g = _display_gui(rel, "LS340 A (cold head)")
        g._show_temp('350', 120.0)                     # LS340 never read
        assert g.lbl_current_temp.text == "--", rel
        assert g.present["LS340 A"].text == "120.000 K", rel
        g._show_temp('A', math.nan, "NaN\nOVERRANGE")   # LS340 reads NaN
        assert g.lbl_current_temp.text == "--", rel
        g._show_temp('B', None, "--")                   # LS340 not connected
        g.primary_sensor_var.set("LS340 B (sample stage)")
        g._render_temp_display()
        assert g.lbl_current_temp.text == "--", rel
        assert g.present["LS340 A"].text == "NaN\nOVERRANGE", rel
        assert g.logged == [], rel
        # a broken label never stops the caller
        g.lbl_current_temp = None
        g._show_temp('350', 121.0)
        assert len(g.logged) == 1 and "readout not updated" in g.logged[0], rel


def test_primary_sensor_never_reaches_logging_or_control():
    names = ("_temp_disp", "primary_sensor_var", "_primary_key", "_render_temp_display")
    display_methods = ("_build_primary_selector", "_primary_key", "_show_temp",
                       "_render_temp_display", "_refresh_channel_titles")
    for rel in CCR_FILES:
        gui = _read(rel).split(END, 1)[1]
        assert "lbl_current_temp.cget('text')" not in gui, rel
        for m in re.finditer(r"\n    def (\w+)\(self", gui):
            if m.group(1) in display_methods:
                continue
            body = _method_source(rel, m.group(1))
            hits = [n for n in names if n in body]
            if m.group(1) == "_update_rate_hint" or "rate_cap_for(" in body:
                # the rate hint reads the stored LS350 value, never the big label
                assert hits in ([], ["_temp_disp"]), (rel, m.group(1), hits)
                assert "['350']" in body or not hits, rel
                continue
            assert not hits, (rel, m.group(1), hits)


def test_primary_sensor_choice_leaves_file_headers_alone():
    cases = (
        (CCR_FILES[3], "setup_keithley_delta", "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,A01",
         {'current': 1.0e-6, 'compliance': 10.0}),
        (CCR_FILES[5], "setup_keithley_6517b", "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A01",
         {'source_v': 10.0}),
    )
    for rel, setup_name, k_idn, extra in cases:
        rows = [_passive_keithley_header(rel, setup_name, k_idn, extra, "Cooling", primary=p)
                for p in (None, "LS340 A (cold head)", "LS340 B (sample stage)")]
        assert rows[0] == rows[1] == rows[2], rel


def test_passive_stop_rule_follows_the_mode():
    """Cooling stops at T <= stop T, Natural warming at T >= stop T; the worker
    takes the mode from cfg (set at Start), never from the Tk variable."""
    for rel in PASSIVE_FILES:
        mod = _load(rel)
        cool, warm = mod.PASSIVE_MODES
        assert mod.passive_stop_reached(100.0, 100.0, cool) and mod.passive_stop_reached(99.0, 100.0, cool)
        assert not mod.passive_stop_reached(101.0, 100.0, cool), rel
        assert mod.passive_stop_reached(100.0, 100.0, warm) and mod.passive_stop_reached(101.0, 100.0, warm)
        assert not mod.passive_stop_reached(99.0, 100.0, warm), rel
        assert mod.passive_stop_reached(99.0, 100.0, None), rel           # no mode -> cooling
        assert (mod.passive_stop_op(cool), mod.passive_stop_op(warm)) == ("<=", ">="), rel
        gui = _read(rel).split(END, 1)[1]
        assert "<= cfg['stop_temp']" not in gui and "temp <= stop_t" not in gui, rel
        assert "Stop at T <=" not in gui and "Auto-stop at T <=" not in gui, rel
        if "T_Sensing_CCR" in rel:
            body = _method_source(rel, "_logging_tick")
            assert "self.params.get('passive_mode', PASSIVE_MODES[0])" in body, rel
            assert "passive_stop_reached(temp, stop_t, mode)" in body, rel
        else:
            assert gui.count('"Stop at T (K, opt)"') == 2, rel             # entry + lookup
            body = _method_source(rel, "_run_worker")
            assert "passive_stop_reached(" in body, rel
            assert "cfg.get('passive_mode', PASSIVE_MODES[0])" in body, rel
            assert "passive_mode_var" not in body, rel
        starts = [_method_source(rel, n) for n in ("start_measurement", "start_monitoring")]
        assert any("'passive_mode': self.passive_mode_var.get()" in s for s in starts), rel


def test_passive_stop_rule_t_sensing_tick():
    """T_Sensing auto-stop on a dummy (no Tk): warming stops at T >= stop T only."""
    mod = _load(CCR_FILES[1])
    for mode, temps, stop_at in (("Natural warming", (290.0, 291.0, 292.0, 293.0), 292.0),
                                 ("Cooling", (300.0, 299.0, 298.0, 297.0), 298.0)):
        g = object.__new__(_gui_class(mod))
        seq = list(temps)
        g.ls350 = type("L", (), {"get_temperature": lambda self, i: seq.pop(0),
                                 "get_reading_status": lambda self, i: ""})()
        g.ls340 = type("R", (), {"is_requested": False, "consecutive_errors": 0,
                                 "read_ab": lambda self: (math.nan, math.nan, "", "")})()
        g.params = {'input': "A", 'delay': 1.0, 'stop_temp': stop_at, 'passive_mode': mode}
        g.start_time = 0.0
        g.poll_count = 1
        g.ls350_misses = 0
        g.lbl_elapsed = _FakeLabel()
        g.rate_tracker = type("T", (), {"update": lambda self, e, t: 0.0})()
        g.csv_writer = None
        g.data_storage = {k: [] for k in ("time", "temp350", "ls340_a", "ls340_b", "dtdt")}
        g.logged = []
        g.log = g.logged.append
        g._show_temp = lambda *a, **k: None
        g._update_tiles = lambda *a, **k: None
        g._update_plot = lambda: None
        g._beep = lambda: None
        stops, polls = [], []
        g.stop_monitoring = lambda reason="", banner_color=None: stops.append(reason)
        g._schedule_poll = polls.append
        for _ in temps:
            if stops:
                break
            g._logging_tick()
        op = ">=" if mode == "Natural warming" else "<="
        assert g.data_storage['temp350'][0] != stop_at, mode       # not the first point
        assert len(g.data_storage['temp350']) == 3, (mode, g.data_storage)
        assert stops == [f"Complete: reached {stop_at:.2f} K {op} {stop_at:g} K"], stops
        assert any(f"{op} {stop_at:g} K. {mode} run complete." in m for m in g.logged), g.logged


if __name__ == "__main__":
    failures = 0
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            try:
                _fn()
                print("PASS", _name)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print("FAIL", _name, "-", exc)
    sys.exit(1 if failures else 0)
