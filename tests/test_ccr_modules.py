"""
Tests for the CCR-only dual-controller modules (Issue #53 E & F):

  pica/lakeshore/T_Control_L350_L340_CCR_GUI.py          (CCR heating)
  pica/lakeshore/T_Sensing_CCR_GUI.py                    (CCR cooling log)
  pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py
  pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py
  pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py
  pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py
  pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py        (dielectric, heating)
  pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py    (step scan, STEP_SCAN_FILES)
  pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py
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
for _path in (os.path.dirname(os.path.abspath(__file__)), ROOT):
    if _path not in sys.path:
        sys.path.insert(0, _path)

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
    "pica/keithley/k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py",
    "pica/keithley/k6221_2182/RT_K6221_K2182_CCR_T_Sensing_GUI.py",
)
# Issue #53 T: CCR step frequency scans. Heating only (no passive twin, so
# they stay out of the heating/passive pairs above) and not yet in the
# launchers. Held to the identical COMMON BLOCK, no shared import, no Lake
# Shore *RST, the MOUT ramp-down, the GUI fixes and the three files of
# Issue #53 I/L/M (COMMON BLOCK helpers, as every module above).
STEP_SCAN_FILES = (
    "pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py",
)
ALL_CCR_FILES = CCR_FILES + STEP_SCAN_FILES
# Dielectric modules reset their ANALYZER (E4980A "*RST; *CLS", Alpha-AN
# "*RST") exactly as the other T-scans do, and K2400+K2182 modules reset
# their Keithley 2182/2182A nanovoltmeter ("*RST" followed by "*OPC?"); only
# their Lake Shore block is held to the no-*RST rule.
ANALYZER_RST_FILES = tuple(
    rel for rel in ALL_CCR_FILES
    if rel.endswith(("_E4980A_GUI.py", "_AlphaAN_GUI.py"))
    or "/k2400_2182/" in rel
    or "/k6221_2182/" in rel
)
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
        self.queries = 0              # every query, answered or not (bus traffic)
        self.clears = 0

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
        self.queries += 1
        if cmd == "*IDN?":
            return self.idn
        if self.fail_queries:
            raise RuntimeError("VI_ERROR_TMO (-1073807339): Timeout")
        self.writes.append(cmd)
        return self.state.get(cmd, "0")

    def clear(self):
        self.clears += 1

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
    for rel in ALL_CCR_FILES[1:]:
        assert _block(rel) == ref, f"{rel}: CCR COMMON BLOCK drifted"


def test_no_shared_import_and_no_rst():
    for rel in ALL_CCR_FILES:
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
                "K2400_2182 R-T (CCR)", "K2400_2182 R-T (T_Sensing, CCR)",
                "K6221_2182 R-T (CCR)", "K6221_2182 R-T (T_Sensing, CCR)"):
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
    assert M.bumpless_p(500.0, 5, 1) == 1000.0            # CCR-1: clamped high
    assert M.bumpless_p(0.2, 1, 5) == 0.1                 # CCR-1: clamped low
    # Current display both sides: P scales by sqrt(Pfs_from / Pfs_to)
    assert math.isclose(M.cross_bumpless_p(6.3, 7.5, 0.25), round(6.3 * math.sqrt(30), 3))
    # MOUT seed matches watts and leaves headroom
    w = M.watts_from_output(50.0, 0.25)
    seed = M.mout_seed(w, 7.5)
    assert math.isclose(M.watts_from_output(seed, 7.5), w, rel_tol=1e-3)
    assert M.mout_seed(100.0, 0.25) == M.MOUT_SEED_MAX_PCT


DUAL_HEATER_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"


def test_default_preset_uses_cooldown_findings():
    zones = M.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"]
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
    for rel in HEATING_FILES + STEP_SCAN_FILES:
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
    for rel in HEATING_FILES + STEP_SCAN_FILES:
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
    # CCR-1: must not mutate forced_range_override before hardware write succeeds
    assert 1 not in st.forced_range_override


def test_out2_latched_off_prevents_return_handover():
    # CCR-5: once Out 2 was latched off after saturation, Case B must not flip back
    st = M.HandoverState()
    st.active_zone, st.active_output = 1, 1
    st.active_range = {1: 4, 2: 0}
    st.out2_latched_off = False
    args = dict(out1_full_w=75.0, out2_full_w=0.25, now=0.0)
    act = M.handover_decision(st, M.ZONES_CCR_DUAL, 4.0, 4.0, {1: 1.0, 2: 0.0}, **args)
    assert act is not None and act["action"] == "handover" and act["to_output"] == 2
    st.out2_latched_off = True
    assert M.handover_decision(st, M.ZONES_CCR_DUAL, 4.0, 4.0, {1: 1.0, 2: 0.0}, **args) is None


def test_ls340_async_recovery_is_non_blocking():
    import threading
    started = threading.Event()
    release = threading.Event()

    class BlockingRM:
        def open_resource(self, addr):
            started.set()
            release.wait(timeout=2.0)
            raise RuntimeError("VI_ERROR_TMO")

    r = M.LS340Reader(resource_manager=BlockingRM(), sleep_fn=lambda s: None, async_recovery=True)
    r.address = "GPIB0::19::INSTR"
    ta, tb, sa, sb = r.read_ab(now=0.0)
    assert math.isnan(ta) and math.isnan(tb) and sa == "recovering" and sb == "recovering"
    assert started.wait(timeout=1.0)
    ta2, _, sa2, _ = r.read_ab(now=0.1)
    assert math.isnan(ta2) and sa2 == "recovering"
    release.set()
    for _ in range(100):
        with r._recover_lock:
            if not r._recovering:
                break
        M.time.sleep(0.01)
    assert r.recoveries == 1
    assert any("could not reopen" in e for e in r.pop_events())


def test_ls340_close_during_async_recovery_never_resurrects_session():
    import threading
    in_connect = threading.Event()
    release = threading.Event()
    closed = []

    class LateInst:
        def __init__(self):
            self.timeout = 0
            self.read_termination = '\n'
            self.write_termination = '\n'

        def clear(self):
            pass

        def write(self, _cmd):
            pass

        def query(self, cmd):
            if cmd == "*IDN?":
                in_connect.set()
                release.wait(timeout=2.0)
                return "LSCI,MODEL340S,123,1.0"
            return "0"

        def close(self):
            closed.append(True)

    class LateRM:
        def open_resource(self, _addr):
            return LateInst()

    r = M.LS340Reader(resource_manager=LateRM(), sleep_fn=lambda s: None, async_recovery=True)
    r.address = "GPIB0::19::INSTR"
    r.read_ab(now=0.0)
    assert in_connect.wait(timeout=1.5)
    # User clicks Disconnect while connect() is still blocked on *IDN?
    r.close()
    release.set()
    for _ in range(100):
        with r._recover_lock:
            if not r._recovering:
                break
        M.time.sleep(0.01)
    assert r.address == ""
    assert r.instrument is None
    assert len(closed) >= 2  # both recover()'s probe session and connect()'s late session closed


def test_apply_zone_table_rejects_unconfigured_outputs_when_running():
    g = object.__new__(M.CCRTempControlGUI)
    g.is_running = True
    g.run_outputs = (1,)
    g.zones = [M.ZONES_CCR_DUAL[1]]
    g.zone_rows = []
    g.handover_state = M.HandoverState()
    g.logged = []
    g.log = g.logged.append
    g._collect_zones = lambda: list(M.ZONES_CCR_DUAL)
    assert g._apply_zone_table() is False
    assert g.zones == [M.ZONES_CCR_DUAL[1]]
    assert any("were not configured at Start" in m for m in g.logged)


def test_passive_enforce_guard_checks_analog_outputs():
    for rel in PASSIVE_FILES:
        gui = _read(rel).split(END, 1)[1]
        idx = gui.index('if mode.startswith("Enforce"):')
        enforce_block = gui[idx:gui.index("\n        else:", idx)]
        assert "check_analog_outputs_active()" in enforce_block, rel


def test_lakeshore_modules_close_identify_rm_and_prefer_340_hint():
    for rel in CCR_FILES[:2]:
        gui = _read(rel).split(END, 1)[1]
        assert "probe.rm.close()" in gui, rel
        assert '_is_gpib_address(addr, LAKESHORE340_ADDRESS_HINT)' in gui, rel
    assert "main CSV + _diagnostics.csv" in _read(CCR_FILES[0])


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


def test_handover_order_in_all_18_ccr_modules():
    """All 18 CCR copies switch the old output off before the first write to
    the new output, and turn the new RANGE on last before pinning idle."""
    assert len(ALL_CCR_FILES) == 18
    for rel in ALL_CCR_FILES:
        mod = _load(rel)
        for f_out, t_out, r_to in ((2, 1, 4), (1, 2, 5)):
            inst = FakeInst(
                "LSCI,MODEL350,1234,1.7",
                {f"RANGE? {f_out}": "5", f"RANGE? {t_out}": "0",
                 f"OUTMODE? {f_out}": "1,1,0", f"OUTMODE? {t_out}": "1,0,0"},
            )
            ctl = mod.LS350Control(resource_manager=FakeRM(inst), sleep_fn=lambda s: None)
            ctl.connect("GPIB0::12::INSTR")
            inst.writes.clear()
            ctl.handover(f_out, t_out, "A", (6.3, 2.0, 0.0), 30.0, r_to,
                         target_k=300.0, rate_k_min=0.3, current_temp=6.0, carry_sp=6.4)
            w = [c for c in inst.writes if "?" not in c]
            assert "*RST" not in w, rel
            first_to = next(
                i for i, c in enumerate(w)
                if " " in c and c.split(" ", 1)[1].startswith(f"{t_out},")
            )
            off = w.index(f"RANGE {f_out},0")
            mout_off = w.index(f"MOUT {f_out},0.00")
            on = w.index(f"RANGE {t_out},{r_to}")
            assert off < mout_off < first_to, (rel, f_out, t_out, w)
            assert on == len(w) - 3, (rel, f_out, t_out, w)
            assert w[-2:] == [f"RAMP {f_out},0,0", f"SETP {f_out},6.000"], (rel, w)


class _LabOutmodeLS350(FakeInst):
    """Fake LS350 matching the 29 Dec 2026 lab behaviour (likely, not proven):
    setting OUTMODE of one output to an input the other output already uses
    clears the other output's input to 0 and sets its RANGE to 0."""

    def __init__(self, active_out, active_range):
        other = 3 - active_out
        super().__init__(
            "LSCI,MODEL350,1234,1.7",
            {
                f"RANGE? {active_out}": str(active_range),
                f"RANGE? {other}": "0",
                f"OUTMODE? {active_out}": "1,1,0",
                f"OUTMODE? {other}": "1,0,0",
            },
        )
        self.both_on = False

    def _check_both(self):
        if int(self.state["RANGE? 1"]) > 0 and int(self.state["RANGE? 2"]) > 0:
            self.both_on = True

    def write(self, cmd):
        super().write(cmd)
        head, _, args = cmd.partition(" ")
        parts = [p.strip() for p in args.split(",")]
        if head == "OUTMODE" and len(parts) >= 4:
            out, inp = int(parts[0]), int(parts[2])
            other = 3 - out
            om = self.state.get(f"OUTMODE? {other}", "0,0,0").split(",")
            if inp != 0 and int(om[1]) == inp:
                self.state[f"OUTMODE? {other}"] = f"{om[0]},0,{om[2]}"
                self.state[f"RANGE? {other}"] = "0"
        self._check_both()


class _AnyCmdDropsOldLS350(FakeInst):
    """Stricter fake: ANY command addressed to new_out switches old_out off."""

    def __init__(self, old_out, old_range):
        new_out = 3 - old_out
        self.old_out, self.new_out = old_out, new_out
        super().__init__(
            "LSCI,MODEL350,1234,1.7",
            {
                f"RANGE? {old_out}": str(old_range),
                f"RANGE? {new_out}": "0",
                f"OUTMODE? {old_out}": "1,1,0",
                f"OUTMODE? {new_out}": "1,1,0",
            },
        )
        self.both_on = False

    def _maybe_drop(self, cmd):
        head, _, args = cmd.partition(" ")
        first = args.split(",", 1)[0].strip()
        if first == str(self.new_out) and head != "*IDN?":
            self.state[f"RANGE? {self.old_out}"] = "0"

    def write(self, cmd):
        self._maybe_drop(cmd)
        super().write(cmd)
        if int(self.state["RANGE? 1"]) > 0 and int(self.state["RANGE? 2"]) > 0:
            self.both_on = True

    def query(self, cmd):
        if cmd != "*IDN?":
            self._maybe_drop(cmd)
        return super().query(cmd)


def _old_handover_order(ctl, from_output, to_output, control_input, pid,
                        mout_to, range_to, target_k, rate_k_min, current_temp, carry_sp):
    """Pre-30-Dec-2026 handover order: configures to_output before RANGE from,0."""
    ctl._write(f"RAMP {to_output},0,0")
    ctl._write(f"SETP {to_output},{carry_sp:.3f}")
    ctl.prepare_output(to_output, control_input)
    ctl.set_pid(to_output, *pid)
    ctl.set_mout(to_output, mout_to)
    ctl._write(f"RAMP {to_output},1,{rate_k_min:g}")
    ctl._write(f"SETP {to_output},{target_k:.3f}")
    ctl.set_heater_range(from_output, 0)
    ctl.set_mout(from_output, 0.0)
    ctl.set_heater_range(to_output, int(range_to))
    ctl.pin_idle(from_output, current_temp, stop_ramp_first=True)


def test_handover_old_order_trips_and_new_order_succeeds_both_directions():
    """Both directions (2->1 and 1->2) against both the lab-like OUTMODE fake
    and the stricter any-command-to-new-output fake."""
    for fake_cls in (_LabOutmodeLS350, _AnyCmdDropsOldLS350):
        for f_out, t_out, r_from, r_to in ((2, 1, 5, 4), (1, 2, 4, 5)):
            # 1. Old order trips TripSafeLS350 when RANGE from,0 runs last
            inst_old = fake_cls(f_out, r_from)
            ctl_old = M.TripSafeLS350(resource_manager=FakeRM(inst_old), sleep_fn=lambda s: None)
            ctl_old.connect("GPIB0::12::INSTR")
            assert ctl_old.get_heater_range(f_out) == r_from
            try:
                _old_handover_order(ctl_old, f_out, t_out, "A", (6.3, 2.0, 0.0),
                                    25.0, r_to, 300.0, 0.5, 6.0, 6.2)
            except M.HeaterTripped as exc:
                assert exc.output == f_out and "gone off by itself" in str(exc)
            else:
                raise AssertionError(f"Old order did not trip on {fake_cls.__name__} {f_out}->{t_out}")
            assert inst_old.state[f"RANGE? {t_out}"] == "0"

            # 2. New order completes cleanly with no trip and never both heaters on
            inst_new = fake_cls(f_out, r_from)
            ctl_new = M.TripSafeLS350(resource_manager=FakeRM(inst_new), sleep_fn=lambda s: None)
            ctl_new.connect("GPIB0::12::INSTR")
            assert ctl_new.get_heater_range(f_out) == r_from
            inst_new.writes.clear()
            ctl_new.handover(f_out, t_out, "A", (6.3, 2.0, 0.0), 25.0, r_to,
                             target_k=300.0, rate_k_min=0.5, current_temp=6.0, carry_sp=6.2)
            assert not inst_new.both_on
            assert inst_new.state[f"RANGE? {f_out}"] == "0"
            assert inst_new.state[f"RANGE? {t_out}"] == str(r_to)
            assert ctl_new.on_range[f_out] == 0 and ctl_new.on_range[t_out] == r_to
            w = [c for c in inst_new.writes if "?" not in c]
            assert w.index(f"SETP {t_out},6.200") < w.index(f"RAMP {t_out},1,0.5") < w.index(f"SETP {t_out},300.000")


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

    assert r.dropout is False

    # Issue #53 I: a dead LS340 gives NaN + dropout; after FAIL_LIMIT failures
    # one recovery runs: device clear -> *CLS -> reopen (*IDN?), never *RST.
    inst.fail_queries = True
    limit = M.LS340Reader.FAIL_LIMIT
    for k in range(limit):
        ta, tb, sa, sb = r.read_ab(now=float(k))
        assert math.isnan(ta) and math.isnan(tb) and sa == "timeout"
        assert r.dropout and r.is_requested
    assert r.recoveries == 1 and inst.clears == 1
    assert inst.writes[-1] == "*CLS"
    events = r.pop_events()
    assert len(events) == 1 and "device clear, *CLS, session reopened" in events[0]
    assert r.pop_events() == []
    # The reopened session still gives no reading: at most FAIL_LIMIT more
    # timeouts, then the session is dropped until the backoff runs out.
    for k in range(limit, 2 * limit):
        assert math.isnan(r.read_ab(now=float(k))[0]) and r.dropout
    assert not r.is_connected and r.is_requested
    n_queries = inst.queries
    for k in range(2 * limit, int(M.LS340Reader.BACKOFF_S) + limit - 1):
        ta, _tb, sa, _sb = r.read_ab(now=float(k))
        assert math.isnan(ta) and sa == "no response" and r.dropout
    assert inst.queries == n_queries                # no bus traffic while backing off
    assert r.recoveries == 1

    inst.fail_queries = False
    assert r.read_ab(now=40.0)[0] == 45.5          # recovered by itself
    assert r.is_connected and r.dropout is False and r.recoveries == 2
    assert inst.clears == 2
    assert r._backoff_s == M.LS340Reader.BACKOFF_S  # backoff reset by a good reading
    assert not any("RST" in c.upper() for c in inst.writes)
    assert all("RANGE" not in c and "SETP" not in c for c in inst.writes)


def test_replies_of_the_lab_lakeshores():
    """Reply forms of 28 Dec 2026, with the CR that a read up to the line feed leaves."""
    ctl, _inst = _ls350({
        "KRDG? A": "+298.779\r", "RDGST? A": "000\r", "RDGST? B": "016\r", "INTYPE? A": "3,1,3,1,1,1\r",
        "INCRV? B": "06\r", "TLIMIT? A": "+0315\r", "PID? 1": "+0000.5,+0004.0,+000.0\r",
        "SETP? 2": "+72.7960\r", "MOUT? 1": "+000.00\r", "HTR? 1": "+000.0\r", "HTRST? 1": "0\r",
        "HTRSET? 1": "1,2,+0.100,1\r", "OUTMODE? 1": "1,1,0\r", "RANGE? 1": "0\r",
        "CRVHDR? 21": "CX-1050-CU-HT-1,X00000    ,4,+325.000,1\r"})
    assert ctl.get_temperature("A") == 298.779 and ctl.get_reading_status("A") == ""
    assert ctl.get_reading_status("B") == "temp underrange"
    assert ctl.get_input_type("A") == dict(sensor=3, autorange=1, range=3, compensation=1, units=1, excitation=1)
    assert ctl.get_input_curve("B") == 6 and ctl.get_tlimit("A") == 315.0
    assert ctl.get_pid(1) == (0.5, 4.0, 0.0) and ctl.get_setpoint(2) == 72.796 and ctl.get_mout(1) == 0
    assert ctl.get_heater_output(1) == 0 and ctl.get_heater_status(1)[0] == 0 and ctl.get_heater_range(1) == 0
    assert ctl.get_output_mode(1)["mode"] == 1 and ctl.get_heater_setup(1)
    assert ctl.read_curve_headers() == {21: dict(name="CX-1050-CU-HT-1", serial="X00000", format=4,
                                                 limit=325.0, coeff=1)}
    inst = FakeInst("LSCI,MODEL340,123456,111196\r", {
        "KRDG? A": "+297.223E+0\r", "KRDG? B": "+0.00000E+0\r", "RDGST? A": "000\r", "RDGST? B": "016\r"})
    r = M.LS340Reader(resource_manager=FakeRM(inst), sleep_fn=lambda s: None)
    r.connect("GPIB0::19::INSTR")
    assert r.read_ab(now=0.0) == (297.223, 0.0, "OK", "temp underrange")


def test_a_name_in_place_of_a_temperature_is_one_missed_reading():
    """29 Dec 2026: a scan in another PICA window asked *IDN? on the same bus, and
    the running measurement got the answer to it as its temperature."""
    ctl, inst = _ls350({"KRDG? A": "LSCI,MODEL350,LSA0000/#######,1.7\r"})
    try:
        ctl.get_temperature("A")
    except ValueError:
        pass                                  # the run loop counts it as a miss
    else:
        raise AssertionError("a name was taken as a temperature")
    inst.state["KRDG? A"] = "+298.820\r"
    assert ctl.get_temperature("A") == 298.82
    inst = FakeInst("LSCI,MODEL340,1,1", {"KRDG? A": "LSCI,MODEL340,123456,111196\r", "KRDG? B": "+297.195E+0\r"})
    r = M.LS340Reader(resource_manager=FakeRM(inst), sleep_fn=lambda s: None)
    r.connect("GPIB0::19::INSTR")
    assert math.isnan(r.read_ab(now=0.0)[0])


def test_ls340_recovery_backs_off_and_never_raises():
    class CountingDeadRM:
        def __init__(self):
            self.opens = 0

        def open_resource(self, addr):
            self.opens += 1
            raise RuntimeError("VI_ERROR_RSRC_NFOUND")

    rm = CountingDeadRM()
    r = M.LS340Reader(resource_manager=rm, sleep_fn=lambda s: None)
    r.address = "GPIB0::19::INSTR"        # asked for, never answered
    tries = []
    for k in range(0, 1200):
        ta, tb, sa, sb = r.read_ab(now=float(k))
        assert math.isnan(ta) and sa == "no response" and r.dropout
        if r.recoveries > len(tries):
            tries.append(k)
    # 30 s doubling up to 300 s: attempts at 0, 30, 90, 210, 450, 750, 1050
    assert tries == [0, 30, 90, 210, 450, 750, 1050], tries
    events = r.pop_events()
    assert len(events) == len(tries) and all("could not reopen" in e for e in events)
    assert all("NaN" in e for e in events)
    assert rm.opens == 2 * len(tries)     # recover() open + connect() open, nothing else

    # No address -> no dropout flag (an LS340 was not asked for)
    r2 = M.LS340Reader(resource_manager=FakeRM(None))
    r2.read_ab()
    assert r2.dropout is False
    assert r2.recover(now=0.0) is False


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


def test_diagnostics_file_replaces_the_ls340_side_log(tmp_path=None):
    # Issue #53 M: <data>_diagnostics.csv (every controller reading, NaN and
    # LS340_Dropout = 1 on a dropout) replaces the old <data>_LS340.csv.
    import tempfile
    folder = str(tmp_path) if tmp_path else tempfile.mkdtemp()
    data = os.path.join(folder, "run_20261215_CCR.csv")
    diag = M.CCRDiagnosticsFile()
    path = diag.open(data, ["LS350: LSCI,MODEL350,1,1", "LS340: not answering"],
                     measured="Resistance (Ohm)")
    assert path == os.path.join(folder, "run_20261215_CCR_diagnostics.csv")
    assert diag.is_open
    assert diag.write({'stamp': "2026-12-15 10:00:00", 'elapsed': 1.0, 't350': 50.0,
                       'st350': "OK", 'sp': 50.0, 'out': 2, 'h1': 0.0, 'r1': 0,
                       'h2': 12.5, 'r2': 3, 'ta': 45.5, 'tb': 47.25, 'sa': "OK",
                       'sb': "OK", 'meas': 10.0, 'zone': "1", 'dropout': False,
                       'event': "handover out2->out1; note"}) is None
    assert diag.write({'stamp': "2026-12-15 10:00:02", 'elapsed': 3.0, 't350': 50.1,
                       'ta': math.nan, 'tb': math.nan, 'sa': "timeout",
                       'sb': "timeout", 'dropout': True}) is None
    diag.close()
    assert not diag.is_open
    assert not os.path.exists(os.path.join(folder, "run_20261215_CCR_LS340.csv"))
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(M.csv.reader(f))
    assert all("".join(r).isascii() for r in rows)
    hdr = diag.header("Resistance (Ohm)")
    h = rows.index(hdr)
    assert h == 3 and all(r[0].startswith("#") for r in rows[:h])
    assert "run_20261215_CCR.csv" in rows[0][0]
    for col in ("T_LS350_K", "Setpoint_K", "Heater1_pct", "Range1", "Heater2_pct",
                "Range2", "T_ColdHead_LS340A (K)", "T_SampleStage_LS340B (K)",
                "Measured Resistance (Ohm)", "Zone", "Handover", "LS340_Dropout"):
        assert col in hdr, col
    good, bad = (dict(zip(hdr, r)) for r in rows[h + 1:])
    assert len(rows) == h + 3
    assert good["T_ColdHead_LS340A (K)"] == "45.5000" and good["LS340_Dropout"] == "0"
    assert good["Handover"] == "handover out2->out1" and good["Active_Output"] == "2"
    assert good["Measured Resistance (Ohm)"] == "1.000000e+01"
    assert bad["T_ColdHead_LS340A (K)"] == "NaN" and bad["T_SampleStage_LS340B (K)"] == "NaN"
    assert bad["LS340_Dropout"] == "1" and bad["RDGST_340A"] == "timeout"
    assert bad["Setpoint_K"] == "NaN" and bad["Zone"] == "" and bad["Handover"] == ""


def test_diagnostics_extra_columns_hook(tmp_path=None):
    # 20 Dec 2026: optional module columns after the fixed COMMON BLOCK ones
    # (user: more forensic data is better). No extras -> unchanged output.
    import tempfile
    folder = str(tmp_path) if tmp_path else tempfile.mkdtemp()
    vals = {'stamp': "2026-12-20 10:00:00", 'elapsed': 1.0, 't350': 50.0, 'sp': 50.0,
            'h1': 10.0, 'r1': 3, 'event': "note"}
    plain = M.CCRDiagnosticsFile()
    fixed = [c for c, _k, _f in M.CCRDiagnosticsFile.FIELDS]
    assert plain.header() == fixed and len(fixed) == 19
    assert plain.row(vals) == plain.row(vals, extra={'X': 1}) == plain.row(vals, extra=[1])
    ex = M.CCRDiagnosticsFile(extra_columns=("Phase", ("Heater1_W", "{:.5g}"),
                                             ("Ramp_Rate_K_min", "{:.4f}"), "Freq_Hz"))
    hdr = ex.header("Cp_F")
    assert hdr[:19] == plain.header("Cp_F")
    assert hdr[19:] == ["Phase", "Heater1_W", "Ramp_Rate_K_min", "Freq_Hz"]
    base = plain.row(vals)
    assert ex.row(vals) == base + ["", "NaN", "NaN", ""]           # all missing
    assert ex.row(vals, extra={'Phase': "STAB", 'Heater1_W': 1.23456789}) == \
        base + ["STAB", "1.2346", "NaN", ""]
    assert ex.row(vals, extra=["MEAS", 0.5]) == base + ["MEAS", "0.5", "NaN", ""]
    assert ex.row(vals, extra={'Heater1_W': math.nan, 'Freq_Hz': "1000"})[-4:] == \
        ["", "NaN", "NaN", "1000"]
    # ASCII-safe header and cells
    odd = M.CCRDiagnosticsFile(extra_columns=("T_\u00b5_\u03a9", "Note"))
    assert all(c.isascii() for c in odd.header())
    assert all(c.isascii() for c in odd.row(vals, extra=["x", "\u2192 done"]))
    # file round trip: header + row widths agree
    path = ex.open(os.path.join(folder, "hook_run.csv"), ["LS350: fake"], measured="Cp_F")
    assert ex.write(vals, extra={'Phase': "MEAS"}) is None
    ex.close()
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(M.csv.reader(f))
    h = rows.index(hdr)
    assert rows[h + 1][19:] == ["MEAS", "NaN", "NaN", ""]
    assert all("".join(r).isascii() for r in rows)


def test_diagnostics_extra_columns_wired():
    # Step scans keep their wide pre-port diagnostics; heating modules add the
    # heater watts they already compute for the plot, plus Stage 4 active PID/MOUT
    # (all from cached/last-sent values: no extra queries).
    pid_cols = ["Active_P", "Active_I", "Active_D", "Active_MOUT_pct"]
    step_cols = ["Step", "Target_K", "Phase", "Ramp_Goal_K", "Ramp_Rate_K_min",
                 "Heater1_W", "Heater2_W", "Freq_Hz", "D", "Analyzer_Status"] + pid_cols
    for rel in STEP_SCAN_FILES:
        gui_part = _read(rel).split(END, 1)[1]
        assert "CCRDiagnosticsFile(extra_columns=STEP_DIAG_EXTRA_COLUMNS)" in gui_part, rel
        assert "active_pid_diag_values(" in gui_part, rel
        mod = _load(rel)
        assert [c for c, _f in mod.STEP_DIAG_EXTRA_COLUMNS] == step_cols, rel
    for rel in ALL_CCR_FILES:
        gui_part = _read(rel).split(END, 1)[1]
        if rel in HEATING_FILES:
            assert "CCRDiagnosticsFile(extra_columns=CCR_DIAG_HEATER_W_COLUMNS)" in gui_part, rel
            assert "active_pid_diag_values(" in gui_part, rel
            mod = _load(rel)
            assert [c for c, _f in mod.CCR_DIAG_HEATER_W_COLUMNS] == ["Heater1_W", "Heater2_W"] + pid_cols, rel
        elif rel in PASSIVE_FILES:
            assert "extra_columns" not in gui_part, rel


def test_t_control_heater_watts_from_cached_htrset():
    dummy = object.__new__(M.CCRTempControlGUI)
    dummy.heater_cfg = {'resistance': 1, 'max_current': 2, 'user_current': 0.0,
                        'display': 1, 'display2': 1}
    w = dummy._heater_watts({1: 100.0, 2: 0.0}, {1: 5, 2: 0})
    assert w is not None and w[0] > 0 and w[1] == 0.0
    dummy.heater_cfg = None                  # never raises
    assert dummy._heater_watts({1: 1.0, 2: 1.0}, {1: 1, 2: 1}) is None


def test_ccr_main_columns_and_header_line():
    # Issue #53 L: physical names, NaN + flag on a dropout, ASCII header line
    assert M.CCR_MAIN_COLUMNS == ("T_ColdHead_LS340A (K)", "T_SampleStage_LS340B (K)",
                                  "LS340_Dropout")
    assert M.ccr_main_values(45.5, 47.25, False) == ["45.5000", "47.2500", "0"]
    assert M.ccr_main_values(math.nan, None, True) == ["NaN", "NaN", "1"]
    line = M.ccr_header_line("/x/T_Control_L350_L340_CCR_GUI.py", "2.2", "/d/run.csv")
    assert line.isascii() and line.startswith("# CCR module: T_Control_L350_L340_CCR_GUI.py v2.2")
    assert "LS340 A = cold head, LS340 B = sample stage" in line
    assert "run_diagnostics.csv" in line and "run_metadata.json" in line
    unused = type("R", (), {"is_requested": False, "is_connected": False, "idn": ""})()
    silent = type("R", (), {"is_requested": True, "is_connected": False, "idn": ""})()
    assert "not used" in M.ls340_header_text(unused)
    assert "LS340_Dropout=1" in M.ls340_header_text(silent)


def test_metadata_json_start_and_finish(tmp_path=None):
    # Issue #53 M: start/end time, program + PICA version, parameters, IDNs,
    # sensor mapping, passive mode; ASCII JSON, NaN -> null, atomic rewrite.
    import json
    import tempfile
    folder = str(tmp_path) if tmp_path else tempfile.mkdtemp()
    data = os.path.join(folder, "run_meta.csv")
    meta = M.CCRRunMetadata()
    assert meta.update(x=1) is None and meta.finish("finished") is None  # not started
    assert meta.start(data, os.path.join(ROOT, CCR_FILES[1]), "2.2",
                      {"sample": "Sample_A", "rate": 1.5, "stop_temp": math.nan,
                       "label": "10 \u03a9"},
                      {"LS350": "LSCI,MODEL350,1,1", "LS340": None},
                      passive_mode="Natural warming") is None
    path = os.path.join(folder, "run_meta_metadata.json")
    assert meta.path == path
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    assert j["end_time"] is None and "running" in j["end_status"]
    assert j["program_file"] == "T_Sensing_CCR_GUI.py" and j["program_version"] == "2.2"
    with open(os.path.join(ROOT, "pica", "__init__.py"), encoding="utf-8") as f:
        assert f'"{j["pica_version"]}"' in f.read() or f"'{j['pica_version']}'" in f.read()
    assert j["parameters"]["stop_temp"] is None and j["parameters"]["rate"] == 1.5
    assert j["instruments_idn"] == {"LS350": "LSCI,MODEL350,1,1", "LS340": None}
    assert j["ccr_sensor_mapping"]["LS340 A"] == "cold head"
    assert j["ccr_sensor_mapping"]["LS340 B"] == "sample stage"
    assert j["passive_mode"] == "Natural warming"
    assert j["files"]["diagnostics"] == "run_meta_diagnostics.csv"
    assert meta.finish("stopped by user", points=12) is None
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    assert raw.isascii() and "NaN" not in raw
    j = json.loads(raw)
    assert j["end_time"] and j["end_status"] == "stopped by user" and j["points"] == 12
    assert not os.path.exists(path + ".tmp")
    assert M.pica_version_from_tree(os.path.join(folder, "x.py")) == ""
    heating = M.CCRRunMetadata()
    heating.start(data, os.path.join(ROOT, CCR_FILES[0]), "2.2", {}, {})
    with open(path, encoding="utf-8") as f:
        assert "passive_mode" not in json.load(f)


def test_every_ccr_module_writes_three_files():
    # Issue #53 L & M, wired into the GUI / worker part of every module
    for rel in ALL_CCR_FILES:
        gui_part = _read(rel).split(END, 1)[1]
        assert "*CCR_MAIN_COLUMNS" in gui_part or "list(CCR_MAIN_COLUMNS)" in gui_part, rel
        for needle in ("ccr_main_values(", "ccr_header_line(",
                       "CCRDiagnosticsFile(", "CCRRunMetadata()", ".finish(",
                       ".pop_events()", "dropout"):
            assert needle in gui_part, f"{rel}: {needle}"
        assert "LS340LogFile" not in gui_part and "_LS340.csv" not in gui_part, rel
        assert "T_LS340_A_K" not in gui_part, rel
        i = gui_part.find("meta.start(")
        assert i >= 0, rel
        call = gui_part[i:gui_part.index(")\n", i)]
        if rel in PASSIVE_FILES:              # heating JSON: checked per worker test
            assert "passive_mode=" in call, rel


def test_ls340_cannot_stop_the_heating_run():
    gui_part = _read(CCR_FILES[0]).split(END, 1)[1]
    assert "LS340 {ch_name} safety cutoff" not in gui_part
    for rel in ALL_CCR_FILES:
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
    M.validate_delta_params(0.105, 105.0)
    for cur, comp in ((0.0, 10.0), (-0.1, 105.0), (-1e-6, 10.0), (0.106, 10.0),
                      (0.2, 10.0), (1e-6, 0.05), (1e-6, 120.0)):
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


def test_identify_resources_fast_streaming_and_early_stop():
    assert M.PROBE_IDN_TIMEOUT_MS == 900
    assert M._is_secondary_gpib("GPIB1::12::0::INSTR") is True
    assert M._is_secondary_gpib("GPIB1::12::30::INSTR") is True
    assert M._is_secondary_gpib("GPIB1::12::5") is True
    assert M._is_secondary_gpib("GPIB0::12::INSTR") is False

    seen = []
    timeouts = []
    streamed = []

    class BusRM:
        def open_resource(self, addr):
            seen.append(addr)
            idn_map = {
                "GPIB0::12::INSTR": "LSCI,MODEL350,123,1.0",
                "GPIB0::19::INSTR": "LSCI,MODEL340,456,1.0",
                "GPIB0::13::INSTR": "KEITHLEY INSTRUMENTS INC.,MODEL 6221,789,D04",
            }

            class _Inst:
                def __init__(self, a):
                    self.a = a
                    self._t = None

                @property
                def timeout(self):
                    return self._t

                @timeout.setter
                def timeout(self, v):
                    self._t = v
                    timeouts.append(v)

                def query(self, cmd):
                    if self.a not in idn_map:
                        raise RuntimeError("VI_ERROR_TMO (-1073807339): Timeout")
                    return idn_map[self.a]

                def close(self):
                    pass

            return _Inst(addr)

    addrs = [
        "ASRL1::INSTR",
        "GPIB0::INTFC",
        "GPIB0::1::BACKPLANE",
        "GPIB1::12::0::INSTR",
        "GPIB1::12::15::INSTR",
        "GPIB1::12::30::INSTR",
        "GPIB1::12::5",
        "GPIB0::9::INSTR",
        "GPIB0::13::INSTR",
        "GPIB0::12::INSTR",
        "GPIB0::19::INSTR",
        "GPIB0::29::INSTR",
    ]
    ctl = M.LS350Control(resource_manager=BusRM(), sleep_fn=lambda s: None)
    replies = ctl.identify_resources(
        addrs,
        priority_hints=["::12::", "::19::", "::13::"],
        on_result=lambda idx, total, addr, rep, slot: streamed.append((idx, total, addr, rep, slot)),
        required_matchers={
            "LS350": lambda r: "MODEL350" in r.upper(),
            "LS340": lambda r: "MODEL340" in r.upper(),
            "K6221": lambda r: "6221" in r.upper(),
        },
    )
    # Priority hints probed in hint-rank order, secondary/ASRL/INTFC/BACKPLANE skipped, and early-stopped before 9 & 29!
    assert seen == ["GPIB0::12::INSTR", "GPIB0::19::INSTR", "GPIB0::13::INSTR"], seen
    assert all(t == 900 for t in timeouts)
    assert len(streamed) == 3 and streamed[0][1] == 5
    assert set(replies.keys()) == set(seen)
    assert {s[4] for s in streamed} == {"K6221", "LS350", "LS340"}

    # Timeout/failure must return neutral '[no reply...]' NEVER containing 'ERROR'
    ctl2 = M.LS350Control(resource_manager=BusRM(), sleep_fn=lambda s: None)
    tmo = ctl2.identify_resources(["GPIB0::9::INSTR", "GPIB0::29::INSTR"])
    for val in tmo.values():
        assert val.startswith("[no reply"), val
        assert "ERROR" not in val.upper(), val


def test_dielectric_secondary_identify_fast_and_no_error():
    diel_files = [rel for rel in ALL_CCR_FILES if rel.endswith(("_E4980A_GUI.py", "_AlphaAN_GUI.py"))]
    assert len(diel_files) == 6
    for rel in diel_files:
        mod = _load(rel)
        cls = _gui_class(mod).ADAPTER
        opened = []
        timeouts = []
        streamed = []

        class _RM:
            def open_resource(self, addr):
                opened.append(addr)

                class _Dev:
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                    @property
                    def timeout(self):
                        return None

                    @timeout.setter
                    def timeout(self, v):
                        timeouts.append(v)

                    def query(self, cmd):
                        if addr == "GPIB0::9::INSTR":
                            raise RuntimeError("VI_ERROR_TMO: Timeout")
                        if addr == "GPIB0::12::INSTR":
                            return "LSCI,MODEL350,1,1"
                        return "LSCI,MODEL340,2,1"

                    def close(self):
                        pass

                return _Dev()

        res = cls.identify(
            _RM(),
            ["ASRL1::INSTR", "GPIB0::INTFC", "GPIB1::12::0::INSTR", "GPIB1::12::5",
             "GPIB0::9::INSTR", "GPIB0::12::INSTR", "GPIB0::19::INSTR", "GPIB0::29::INSTR"],
            priority_hints=["::12::", "::19::"],
            on_result=lambda idx, total, addr, rep, slot: streamed.append((idx, total, addr, rep, slot)),
            required_matchers={
                "LS350": lambda r: "MODEL350" in r.upper(),
                "LS340": lambda r: "MODEL340" in r.upper(),
            },
        )
        assert opened == ["GPIB0::12::INSTR", "GPIB0::19::INSTR"], (rel, opened)
        assert all(t == 900 for t in timeouts), rel
        assert len(streamed) == 2 and res["GPIB0::12::INSTR"].startswith("LSCI,MODEL350")
        tmo = cls.identify(_RM(), ["GPIB0::9::INSTR"])
        assert tmo["GPIB0::9::INSTR"].startswith("[no reply"), (rel, tmo)
        assert "ERROR" not in tmo["GPIB0::9::INSTR"].upper(), (rel, tmo)


def test_all_ccr_have_visa_scanner_button_and_bus_safety():
    assert len(ALL_CCR_FILES) == 18
    for rel in ALL_CCR_FILES:
        text = _read(rel)
        assert "def launch_visa_scanner(" in text, rel
        assert "btn_visa_scanner" in text, rel
        assert "\\uE950" in text, rel
        assert "Open VISA Instrument Scanner (Live Status & Known Instruments)" in text, rel
        assert "'btn_visa_scanner', 'btn_gpib'" in text, rel
        open_src = _method_source(rel, "_on_open_visa_scanner")
        assert "self.is_running" in open_src, rel
        if rel.startswith("pica/lakeshore/"):
            assert "self._idn_busy" in open_src and "self.ls350.is_connected" in open_src, rel
            ref_src = _method_source(rel, "_refresh_states")
            assert "idle and not connected and not self._idn_busy" in ref_src, rel
        else:
            assert "self._visa_busy" in open_src, rel
            ref_src = (_method_source(rel, "_refresh_common_states")
                       or _method_source(rel, "_refresh_states"))
            assert "idle and not self._visa_busy" in ref_src, rel
        # Verify relative path resolves to the real VISA_Instrument_Scanner_GUI.py
        vs_body = text[text.index("def launch_visa_scanner("):]
        m = re.search(r'scanner_path\s*=\s*os\.path\.join\(script_dir,\s*(.+?)\)', vs_body)
        assert m, rel
        parts = re.findall(r'"([^"]+)"', m.group(1))
        assert parts[-1] == "VISA_Instrument_Scanner_GUI.py", (rel, parts)
        resolved = os.path.normpath(os.path.join(ROOT, os.path.dirname(rel), *parts))
        assert os.path.exists(resolved), f"{rel} -> {resolved}"


def test_order_probe_addresses_deduplicates_and_ranks():
    addrs = [
        "ASRL1::INSTR",
        "GPIB0::9::INSTR",
        "GPIB0::19::INSTR",
        "GPIB0::12::INSTR",
        "gpib0::12::instr",
        "GPIB1::12::5::INSTR",
        "GPIB0::13::INSTR",
        "GPIB0::19::INSTR",
        "GPIB0::INTFC",
    ]
    ordered = M._order_probe_addresses(addrs, priority_hints=["::12::", "::13::", "::19::"])
    assert ordered == [
        "GPIB0::12::INSTR",
        "GPIB0::13::INSTR",
        "GPIB0::19::INSTR",
        "GPIB0::9::INSTR",
    ], ordered


def test_keithley_idn_model_field_matching_and_no_serial_false_match():
    assert M._idn_model_field("KEITHLEY INSTRUMENTS INC.,MODEL 2410,4024001,C32") == "MODEL2410"
    assert M._idn_model_field("KEITHLEY,MODEL 2182A,4024001,C01") == "MODEL2182A"
    assert M._idn_model_field("LSCI,MODEL350,6221001,1.0") == "MODEL350"

    cases = (
        ("pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py", "K2400",
         "KEITHLEY INSTRUMENTS INC.,MODEL 2410,1234567,C32",
         "KEITHLEY,MODEL 2182A,4024001,C01"),
        ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py", "K6221",
         "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,D04",
         "LSCI,MODEL350,6221001,1.0"),
        ("pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py", "K2182A",
         "KEITHLEY INSTRUMENTS INC.,MODEL 2182A,1234567,C01",
         "LSCI,MODEL340,2182001,1.0"),
        ("pica/keithley/k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py", "K6221",
         "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1234567,D04",
         "LSCI,MODEL350,6221001,1.0"),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py", "K6517B",
         "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1234567,A13",
         "LSCI,MODEL350,6517001,1.0"),
    )
    for rel, slot, good_idn, spoof_serial_idn in cases:
        mod = _load(rel)
        g = object.__new__(_gui_class(mod))
        all_m, _req_m, _hints = g._identify_matchers_and_hints(True)
        assert all_m[slot](good_idn) is True, (rel, slot, good_idn)
        assert all_m[slot](spoof_serial_idn) is False, (rel, slot, spoof_serial_idn)


def test_second_identify_after_early_stop_finds_newly_enabled_ls340():
    import queue as _q
    rel = "pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py"
    mod = _load(rel)
    g = object.__new__(_gui_class(mod))
    g.visa_queue = _q.Queue()
    g.resource_labels = {}
    g._scanned_resources = []
    g._idn_live_items = []
    g._idn_live_matches = {}
    g._confirmed_slots = set()
    g._addr_slot_widgets = {}
    g.logged = []
    g.log = g.logged.append
    g._refresh_states = lambda: None
    g.is_running = False
    g._visa_busy = False

    class _CB(dict):
        def __init__(self):
            super().__init__(values=[])
            self.val = ""

        def get(self):
            return self.val

        def set(self, v):
            self.val = v

    g.keithley_cb, g.ls350_cb, g.ls340_cb = _CB(), _CB(), _CB()
    bus = {
        "GPIB0::13::INSTR": "KEITHLEY,MODEL 6221,1,D04",
        "GPIB0::12::INSTR": "LSCI,MODEL350,2,1.0",
        "GPIB0::19::INSTR": "LSCI,MODEL340,3,1.0",
        "GPIB0::29::INSTR": "AGILENT,34401A,4,1.0",
    }

    class _RM:
        def list_resources(self):
            return list(bus.keys())

        def open_resource(self, addr):
            return FakeInst(bus[addr])

        def close(self):
            pass

    class _FakeCtl:
        def __init__(self):
            self.rm = _RM()

        def identify_resources(self, addrs, **kw):
            return M.LS350Control(resource_manager=self.rm, sleep_fn=lambda s: None).identify_resources(addrs, **kw)

    orig_ctl = mod.LS350Control
    mod.LS350Control = _FakeCtl
    try:
        # First Identify with LS340 unchecked -> early-stops after K6221 + LS350,
        # and keeps LS340 (::19::) + ::29:: visible as [not probed].
        g._visa_identify_worker(addrs=None, include_ls340=False)
        g._process_visa_queue()
        assert any("::19::" in v and "[not probed]" in v for v in g.ls340_cb["values"])
        assert g._selected_addr(g.ls340_cb) == ""

        # Second Identify with LS340 newly enabled -> refreshes list_resources() and finds LS340!
        g._idn_live_items = []
        g._idn_live_matches = {}
        g._visa_identify_worker(addrs=None, include_ls340=True)
        g._process_visa_queue()
        assert g._selected_addr(g.ls340_cb) == "GPIB0::19::INSTR"
        assert g._confirmed_slots == {"K6221", "LS350", "LS340"}
    finally:
        mod.LS350Control = orig_ctl


def test_user_edit_and_use_ls340_toggle_clear_green_tint():
    for rel in ALL_CCR_FILES:
        text = _read(rel)
        assert "def _on_use_ls340_changed(" in text, rel
        assert "command=self._on_use_ls340_changed" in text, rel
        assert "_reset_addr_tints()" in _method_source(rel, "_on_use_ls340_changed"), rel
        assert "lambda e: self._reset_addr_tints(), add='+'" in text, rel
        assert "use_ls340_cb" in text and "not self._visa_busy" in text or "not self._idn_busy" in text, rel
        # _process_visa_queue / _poll_visa_queue must call _refresh_states inside finally:
        q_fn = _method_source(rel, "_process_visa_queue") or _method_source(rel, "_poll_visa_queue")
        assert "finally:" in q_fn and "self._refresh_states()" in q_fn, rel


def test_all_ccr_have_green_tint_and_missing_warn_and_warn_first_log():
    for rel in ALL_CCR_FILES:
        text = _read(rel)
        assert "#E3F2E8" in text, rel
        assert "ConfirmedAddr.TFrame" in text, rel
        assert "Identify CHECK OK:" in text, rel
        assert "WARN: Required instrument(s) NOT found during Identify:" in text, rel
        log_src = _method_source(rel, "log")
        assert 'if up.startswith("WARN"):' in log_src, rel
        assert log_src.index('if up.startswith("WARN"):') < log_src.index("ERROR"), rel
        assert '"CHECK OK"' in log_src, rel


def test_pin_setpoints_turns_ramp_off_and_pins():
    ctl, inst = _ls350()
    ctl.pin_setpoints((1, 2), 42.5)
    assert inst.writes == ["RAMP 1,0,0", "SETP 1,42.500", "RAMP 2,0,0", "SETP 2,42.500"]


def test_diagnostics_file_buffers_transient_disk_errors(tmp_path=None):
    import tempfile
    folder = str(tmp_path) if tmp_path else tempfile.mkdtemp()
    data = os.path.join(folder, "run_buf_CCR.csv")
    log = M.CCRDiagnosticsFile()
    path = log.open(data, ["LS340: LSCI,MODEL340,1,1"])

    real_writer = log.writer
    fail_once = [True]

    class FlakyWriter:
        def writerow(self, row):
            if fail_once[0]:
                fail_once[0] = False
                raise OSError("disk hiccup")
            real_writer.writerow(row)

    log.writer = FlakyWriter()
    warn = log.write({'stamp': "2026-12-15 10:00:00", 'elapsed': 1.0, 't350': 10.0})
    assert warn and "buffering" in warn
    assert log.write({'stamp': "2026-12-15 10:00:02", 'elapsed': 3.0, 't350': 10.5}) is None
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
    dummy.diag = M.CCRDiagnosticsFile()
    dummy.meta = M.CCRRunMetadata()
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
    hdr = rows[4]
    assert hdr[0] == "Timestamp" and len(hdr) == 14
    assert hdr[-3:] == list(M.CCR_MAIN_COLUMNS)
    assert rows[3][0].startswith("# CCR module: T_Control_L350_L340_CCR_GUI.py")
    assert len(rows[5]) == len(hdr) and rows[5][hdr.index("Note")] == "test note"
    assert os.path.exists(M.CCRDiagnosticsFile.path_for(dummy.data_filepath))
    import json
    with open(M.CCRRunMetadata.path_for(dummy.data_filepath), encoding="utf-8") as f:
        j = json.load(f)
    assert j["end_time"] and j["end_status"] == "finished"
    assert j["parameters"]["preset"] == M.DEFAULT_CCR_PRESET and "passive_mode" not in j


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
    for rel in ALL_CCR_FILES:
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
    for rel in ALL_CCR_FILES:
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
    """Run a Keithley passive worker up to its file header (Stop is set once
    metadata starts, so start-up finishes and no point is taken) and return
    the CSV rows. primary = a choice of the big-readout selector, set on the
    GUI before the worker runs."""
    import queue
    import tempfile
    import threading
    import types
    mod = _load(rel)
    g = object.__new__(_gui_class(mod))
    g.stop_event = threading.Event()
    g.data_queue = queue.Queue()
    g.cmd_queue = queue.Queue()
    g.worker_done = threading.Event()
    if primary is not None:
        g.primary_sensor_var = _FakeVar(primary)
    ls350 = FakeInst("LSCI,MODEL350,1234,1.0", {"RANGE? 1": "0", "RANGE? 2": "0"})
    rm = _DictRM({"GPIB0::12::INSTR": ls350, "GPIB0::24::INSTR": FakeInst(k_idn)})
    orig_meta_start = mod.CCRRunMetadata.start

    def _stop_after_header(self_meta, *a, **k):
        res = orig_meta_start(self_meta, *a, **k)
        g.stop_event.set()
        return res

    saved = (mod._pyvisa, getattr(mod, setup_name), orig_meta_start)
    mod._pyvisa = types.SimpleNamespace(ResourceManager=lambda: rm)
    setattr(mod, setup_name, lambda *a, **k: None)
    mod.CCRRunMetadata.start = _stop_after_header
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
        mod.CCRRunMetadata.start = saved[2]
    msgs = []
    while not g.data_queue.empty():
        msgs.append(g.data_queue.get_nowait())
    assert not [p for k, p in msgs if k == "error"], msgs
    import json
    with open(mod.CCRRunMetadata.path_for(path), encoding="utf-8") as f:
        j = json.load(f)                                          # Issue #53 M
    assert j["passive_mode"] == mode and j["end_time"], rel
    assert os.path.exists(mod.CCRDiagnosticsFile.path_for(path)), rel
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
            assert rows[3][0].startswith("# CCR module:"), rel                # Issue #53 L
            assert "LS340 A = cold head, LS340 B = sample stage" in rows[3][0], rel
            assert rows[4][0] == "Timestamp" and rows[4][-3:] == list(M.CCR_MAIN_COLUMNS), rel


def test_passive_mode_reaches_the_t_sensing_header():
    import tempfile
    mod = _load(CCR_FILES[1])
    for mode in ("Cooling", "Natural warming"):
        dummy = object.__new__(_gui_class(mod))
        dummy.save_dir = tempfile.mkdtemp()
        dummy.ls350 = type("S", (), {"idn": "LSCI,MODEL350,1,1"})()
        dummy.ls340 = type("R", (), {"is_requested": False, "idn": ""})()
        dummy.diag = mod.CCRDiagnosticsFile()
        dummy.meta = mod.CCRRunMetadata()
        dummy.params = {"name": "TestRun", "input": "A", "guard": mod.GUARD_MODES[0],
                        "label_a": "Cold Head", "label_b": "Sample Stage",
                        "passive_mode": mode}
        dummy.log = lambda msg: None
        dummy._open_data_file()
        dummy.data_file.close()
        dummy.diag.close()
        with open(dummy.data_filepath, encoding="utf-8", newline="") as f:
            rows = list(M.csv.reader(f))
        assert rows[0][0].startswith("# LS350:")
        assert rows[1] == [f"# Passive mode: {mode}"]
        assert rows[3][0].startswith("# CCR module: T_Sensing_CCR_GUI.py")
        assert rows[4][0] == "Timestamp" and rows[4][-3:] == list(M.CCR_MAIN_COLUMNS)
        with open(dummy.diag.path, encoding="utf-8", newline="") as f:
            assert [f"# Passive mode: {mode}"] in list(M.csv.reader(f))
        import json
        with open(dummy.meta.path, encoding="utf-8") as f:
            assert json.load(f)["passive_mode"] == mode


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
                       "_render_temp_display", "_refresh_channel_titles",
                           "_name_primary_choices")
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
                                 "read_ab": lambda self: (math.nan, math.nan, "", ""),
                                 "pop_events": lambda self: []})()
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


# ------------------------------------------- shared-block changes, 22 Dec 2026

class OffInst(FakeInst):
    """LS350 whose RANGE n,0 only works once `works()` is True."""

    def __init__(self, works):
        super().__init__("LSCI,MODEL350,1234,1.0", {"RANGE? 1": "5", "RANGE? 2": "3"})
        self.works = works

    def write(self, cmd):
        if cmd.startswith("RANGE ") and not self.works(self):
            self.writes.append(cmd)
            return                                  # sent, but it did not take
        super().write(cmd)


def _off_ctl(*insts):
    """Controller on insts[0]; each reopen gives the next one."""
    queue = list(insts)

    class RM:
        def open_resource(self, addr):
            assert addr == "GPIB0::12::INSTR"
            if not queue:
                raise RuntimeError("VI_ERROR_RSRC_NFOUND")
            return queue.pop(0)

    ctl = M.LS350Control(resource_manager=RM(), sleep_fn=lambda s: None)
    ctl.connect("GPIB0::12::INSTR", timeout_ms=5000)
    return ctl


def test_safe_off_first_round_needs_no_clear_or_reopen():
    inst = OffInst(lambda i: True)
    ctl = _off_ctl(inst)
    assert ctl.safe_off() == []
    assert inst.clears == 0 and [w for w in inst.writes if w.startswith("RANGE ")] == ["RANGE 1,0", "RANGE 2,0"]
    assert inst.timeout == 5000                     # shortened only during safe_off()


def test_safe_off_works_after_device_clear():
    inst = OffInst(lambda i: i.clears > 0)
    assert _off_ctl(inst).safe_off() == []
    assert inst.clears == 1 and not inst.closed
    assert inst.state["RANGE? 1"] == inst.state["RANGE? 2"] == "0"


def test_safe_off_reopens_the_session_as_a_last_resort():
    dead, fresh = OffInst(lambda i: False), OffInst(lambda i: True)
    ctl = _off_ctl(dead, fresh)
    assert ctl.safe_off() == []
    assert dead.closed and ctl.lakeshore is fresh and fresh.timeout == 5000
    assert dead.writes.count("RANGE 1,0") == dead.writes.count("RANGE 2,0") == 2
    assert "RAMP 1,0,0" in fresh.writes and "MOUT 2,0" in fresh.writes


def test_safe_off_reports_a_heater_that_stays_on():
    a, b = OffInst(lambda i: False), OffInst(lambda i: False)
    probs = _off_ctl(a, b).safe_off()
    assert [p.split()[1] for p in probs] == ["1", "2"] and all(p.startswith("RANGE") for p in probs)
    # reopen refused: the old session stays in use and gets the last try
    a = OffInst(lambda i: False)
    ctl = _off_ctl(a)
    assert len(ctl.safe_off()) == 2
    assert ctl.lakeshore is a and not a.closed and a.writes.count("RANGE 1,0") == 3


def test_select_zone_hysteresis_is_optional():
    zones = M.ZONES_CCR_DUAL
    b = zones[1][0]
    for t in (b - 0.4, b, b + 0.4, b + 0.6):          # no cur_idx: as before
        assert M.select_zone(zones, t) == (1 if t <= b else 2)
    assert M.select_zone(zones, b + 0.5, cur_idx=1) == 1
    assert M.select_zone(zones, b + 0.51, cur_idx=1) == 2
    assert M.select_zone(zones, b - 0.49, cur_idx=2) == 2
    assert M.select_zone(zones, b - 0.5, cur_idx=2) == 1
    assert M.select_zone(zones, 300.0, cur_idx=0) == len(zones) - 1
    assert M.select_zone(zones, b + 0.1, cur_idx=99) == 2


def test_no_zone_chatter_with_3_mk_noise_on_a_bound():
    o1, o2 = (1.0, 4.0, 0.0, 0.0, 4), (10.0, 2.0, 0.0, 0.0, 5)
    zones = ((8.0, 1, o1, o2), (18.0, 1, o1, o2), (100.0, 1, o1, o2), (355.0, 1, o1, o2))
    kw = dict(out1_full_w=75.0, out2_full_w=0.25, now=0.0)

    def drive(st, temps, sp):
        n = 0
        for t in temps:
            act = M.handover_decision(st, zones, t, sp, {1: 20.0, 2: 0.0}, **kw)
            if act is not None:
                assert act["action"] == "zone"
                st.active_zone = act["zone_idx"]
                n += 1
        return n

    for low, bound in ((0, 8.0), (1, 18.0), (2, 100.0)):
        noise = [bound + (0.003 if k % 2 else -0.003) for k in range(200)]
        for start in (low, low + 1):                   # reached from below, from above
            st = M.HandoverState(active_zone=start, active_output=1, active_range={1: 4, 2: 0})
            assert drive(st, noise, bound) == 0 and st.active_zone == start
        # a real crossing still changes the zone, once each way
        st = M.HandoverState(active_zone=low, active_output=1, active_range={1: 4, 2: 0})
        up = [bound - 1 + 0.05 * k for k in range(41)]
        assert drive(st, up, bound + 1) == 1 and st.active_zone == low + 1
        assert drive(st, up[::-1], bound - 1) == 1 and st.active_zone == low


def test_handover_bound_is_not_moved_by_the_zone_hysteresis():
    st = M.HandoverState(active_zone=0, active_output=2, active_range={1: 0, 2: 5})
    act = M.handover_decision(st, M.ZONES_CCR_DUAL, M.ZONES_CCR_DUAL[0][0], 6.0, {1: 0.0, 2: 40.0},
                              out1_full_w=75.0, out2_full_w=0.25, now=0.0)
    assert act["action"] == "handover" and act["to_output"] == 1


class _Clock:
    """Virtual time for the pacing tests: only sleep() and I/O advance it."""

    def __init__(self, mod):
        self.mod, self.real, self.now, self.naps = mod, mod.time, 1000.0, []

    def __enter__(self):
        self.mod.time = self
        return self

    def __exit__(self, *exc):
        self.mod.time = self.real

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.naps.append(s)
        self.now += s

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_lakeshore_commands_are_paced_50_ms():
    with _Clock(M) as clk:
        i350 = FakeInst("LSCI,MODEL350,1,1", {"KRDG? A": "10"})
        ctl = M.LS350Control(resource_manager=FakeRM(i350), sleep_fn=clk.sleep)
        ctl.connect("GPIB0::12::INSTR")
        assert clk.naps == []                            # nothing before the first command
        ctl.get_temperature("A")
        ctl.set_mout(1, 0.0)
        ctl.get_setpoint(1)
        assert len(clk.naps) == 3 and all(math.isclose(n, 0.05) for n in clk.naps)
        clk.naps.clear()
        clk.now += 0.03                                  # only the rest is waited
        ctl.get_setpoint(1)
        assert len(clk.naps) == 1 and math.isclose(clk.naps[0], 0.02, abs_tol=1e-9)
        clk.naps.clear()
        clk.now += 1.0
        ctl.get_setpoint(1)
        assert clk.naps == []

        i340 = FakeInst("LSCI,MODEL340,1,1", {"KRDG? A": "45", "KRDG? B": "47"})
        rd = M.LS340Reader(resource_manager=FakeRM(i340), sleep_fn=clk.sleep)
        rd.connect("GPIB0::19::INSTR")
        clk.now += 1.0
        assert rd.read_ab()[:2] == (45.0, 47.0)          # 4 queries, 3 gaps
        assert len(clk.naps) == 3 and all(math.isclose(n, 0.05) for n in clk.naps)
        # a query that times out counts as traffic as well
        i340.fail_queries = True
        clk.naps.clear()
        rd.read_ab()
        rd.read_ab()
        assert len(clk.naps) == 2


def test_no_unpaced_lakeshore_io_in_the_common_block():
    import re
    block = _block(CCR_FILES[0])
    body = block[block.index("class LS350Control:"):block.index("# --- SAFE MULTI-INSTRUMENT SHUTDOWN")]
    direct = re.findall(r"(?:lakeshore|instrument|inst)\.(?:query|write|clear)\([^\n]*", body)
    # identify_resources() opens each address for one *IDN? only
    assert all("IDN" in d for d in direct) and len(direct) <= 1, direct


def test_unconfirmed_heater_off_never_shows_heaters_off():
    """K6517B heating (end of a run) and the T-control window (Stop)."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    import queue
    import threading
    alarm = "HEATER STATE UNKNOWN: CHECK LS350"

    def gui_of(rel):
        mod = _load(rel)
        cls = next(v for v in vars(mod).values() if isinstance(v, type) and v.__module__ == mod.__name__
                   and hasattr(v, "_on_closing"))
        g = object.__new__(cls)
        for name in ("root", "lbl_heater_pill", "lbl_status", "log", "_beep", "_redraw_plots",
                     "_refresh_states", "_cancel_poll", "_close_data_file", "_set_status", "_schedule_poll"):
            setattr(g, name, MagicMock())
        return g

    for problems, want in (([], "IDLE / HEATERS OFF"), (["RANGE? 1 read back 5"], alarm)):
        g = gui_of("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py")
        g.data_queue = queue.Queue()
        g.data_queue.put(("done", None))
        g.is_running, g._closing_pending, g._terminal_status = True, False, None
        g.worker_done, g._heater_problems = threading.Event(), problems
        g._process_data_queue()
        assert g.lbl_heater_pill.config.call_args.kwargs["text"] == want
        assert ("HEATERS OFF" in g.lbl_status.config.call_args.kwargs["text"]) is (not problems)

        g = gui_of("pica/lakeshore/T_Control_L350_L340_CCR_GUI.py")
        g.is_running = False
        g.ls350 = SimpleNamespace(is_connected=True, safe_off=lambda **_k: list(problems))
        g.stop_ramp()
        assert g.lbl_heater_pill.config.call_args.kwargs["text"] == want


def test_stage2_new_default_preset_and_presets_contract():
    assert M.PID_CCR_OUT1_COMPRESSOR == (30.0, 10.0, 0.0)
    z = M.ZONES_CCR_OUT1_COMPRESSOR
    assert [row[0] for row in z] == [6.0, 18.0, 350.0]
    assert [row[1] for row in z] == [1, 1, 1]
    for row in z:
        assert row[2] == (30.0, 10.0, 0.0, 10.0, 5)
        assert isinstance(row[2][3], float) and row[2][3] != M.MOUT_AUTO
        assert row[3] == M.PID_CCR_OUT2_STAGE + (0.0, 5)

    want_name = "CCR Out 1 only, compressor on (R5, P 30, I 10)"
    assert M.DEFAULT_CCR_PRESET == want_name
    assert list(M.CCR_ZONE_PRESETS)[0] == want_name
    p = M.CCR_ZONE_PRESETS[want_name]
    assert p["zones"] == M.ZONES_CCR_OUT1_COMPRESSOR
    assert (p["t_min"], p["t_max"], p["max_temp"]) == (4.0, 350.0, 315.0)
    assert p["rate_cap_on"] is False and p["rate_table"] == M.RATE_TABLE_CCR_SLOW
    desc = p["desc"]
    assert "1 A" in desc and "25 W" in desc and "70" in desc and "90 K" in desc
    assert "MOUT 0" in desc and "3.5 K" in desc and "not yet run" in desc.lower()

    first_pid_name, first_pid_val = next(iter(M.PID_PRESETS.items()))
    assert first_pid_name == "CCR compressor on (P=30, I=10, D=0) - Out1 R5"
    assert first_pid_val == (30.0, 10.0, 0.0)

    # All old presets kept with their names and numbers; dual-heater descs note 3.5 K
    dual_note = "Out 2 (0.25 W) reached only about 3.5 K with the compressor on (29 Dec 2026)."
    for name in (
        "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)",
        "CCR Dual-Heater, Sample Stage (Out 2 < 6 K -> Out 1)",
        "CCR Slow Heating (Dual-Heater + rate limits)",
    ):
        assert name in M.CCR_ZONE_PRESETS
        assert dual_note in M.CCR_ZONE_PRESETS[name]["desc"]
    assert "up to 75 W, depends on the current limit" in M.CCR_ZONE_PRESETS[
        "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"
    ]["desc"]
    assert "CCR 1, Out 1 only (v9.1 default, 1 W cold head)" in M.CCR_ZONE_PRESETS
    assert "LN2 Probe (77-340 K, Out 1 only)" in M.CCR_ZONE_PRESETS
    assert M.FIXED_HEATER_LABELS[1] == "Output 1 only (main heater, up to 75 W)"


def test_stage2_all_10_heating_guis_open_with_new_defaults():
    import parameter_api_test_support as sup
    heating = [
        (rel, cls) for rel, cls in sup.CCR_MODULES
        if "Sensing" not in rel and "Passive" not in rel
    ]
    assert len(heating) == 10
    for rel, cls in heating:
        mod, g, _root = sup.build_gui(rel, cls)
        assert g.preset_var.get() == mod.DEFAULT_CCR_PRESET, rel
        assert g.lbl_preset_desc.cget("text") == mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["desc"], rel
        assert g._collect_zones() == list(mod.ZONES_CCR_OUT1_COMPRESSOR), rel
        if rel.endswith("T_Control_L350_L340_CCR_GUI.py"):
            assert g.entries["rate"].get() == "1"
            w1 = g.out_widgets[1]
            assert w1["preset_var"].get() == "CCR compressor on (P=30, I=10, D=0) - Out1 R5"
            assert (w1["p"].get(), w1["i"].get(), w1["d"].get(), w1["mout"].get()) == ("30", "10", "0", "10")
            assert mod.parse_range(w1["range_var"].get()) == 5
            assert "Out 1 only (main heater, up to 75 W)" in mod.HEATERS_350
        elif "Step_Frequency_Scan" in rel:
            assert g.entries["Fixed rate (K/min)"].get() == "1.0", rel
        else:
            assert g.entries["Ramp Rate (K/min)"].get() == "1.0", rel


def test_stage2b_hard_temp_default_presets_and_passive_unchanged():
    assert M.HARD_TEMP_DEFAULT_K == 315.0
    for name, p in M.CCR_ZONE_PRESETS.items():
        if name.startswith("LN2 "):
            assert p["max_temp"] == 340.0, (name, p["max_temp"])
        else:
            assert p["max_temp"] == 315.0, (name, p["max_temp"])
    # Passive programs do not reference HARD_TEMP_DEFAULT_K or apply_tlimit outside the block
    for rel in CCR_FILES:
        if "Sensing" in rel or "Passive" in rel:
            text = _read(rel)
            after = text[text.index("# END OF CCR COMMON BLOCK"):]
            assert "HARD_TEMP_DEFAULT_K" not in after, rel
            assert "apply_tlimit" not in after, rel
            assert "tlimit_var" not in after, rel


def test_stage2b_apply_tlimit_rules_and_retry():
    class LabTL:
        def __init__(self, initial, sticky=True, glitches=None):
            self.limit = dict(initial)
            self.sticky = sticky
            self.glitches = dict(glitches or {})
            self.writes = []
            self.clears = 0

        def write(self, cmd):
            self.writes.append(cmd)
            if cmd.startswith("TLIMIT ") and self.sticky:
                ch, _, val = cmd[7:].partition(",")
                self.limit[ch.strip().upper()] = int(float(val))

        def query(self, cmd):
            if cmd in self.glitches and self.glitches[cmd]:
                item = self.glitches[cmd].pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            if cmd.startswith("TLIMIT?"):
                ch = cmd.split()[1].strip().upper()
                return f"+{self.limit.get(ch, 0):04d}\r\n"
            raise AssertionError(f"unexpected query: {cmd}")

        def clear(self):
            self.clears += 1

    def mk(inst):
        from unittest.mock import MagicMock
        ctl = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
        ctl.lakeshore = inst
        return ctl

    # 0 (off) -> writes floor(315.9) = 315 and reads back
    dev = LabTL({"A": 0})
    eff, written, msg = mk(dev).apply_tlimit("A", 315.9)
    assert (eff, written) == (315.0, True) and dev.writes == ["TLIMIT A,315"]
    assert "set to 315 K (was 0 K)" in msg

    # 355 -> lowers to 315
    dev = LabTL({"A": 355})
    eff, written, msg = mk(dev).apply_tlimit("A", 315.0)
    assert (eff, written) == (315.0, True) and dev.writes == ["TLIMIT A,315"]
    assert "set to 315 K (was 355 K)" in msg

    # 315 with Safety Max 315 or 350 -> writes nothing, never raises
    for smax in (315.0, 350.0):
        dev = LabTL({"A": 315})
        eff, written, msg = mk(dev).apply_tlimit("A", smax)
        assert (eff, written) == (315.0, False) and dev.writes == []
        assert msg == (
            f"LS350 TLIMIT A stays at 315 K (Safety Max is {smax:g} K). "
            "To raise it, use the front panel or LS350 Direct Control."
        )

    # 100 with Safety Max 315 -> writes nothing
    dev = LabTL({"A": 100})
    eff, written, msg = mk(dev).apply_tlimit("A", 315.0)
    assert (eff, written) == (100.0, False) and dev.writes == []

    # Wrong read-back -> raises RuntimeError
    dev = LabTL({"A": 355}, sticky=False)
    try:
        mk(dev).apply_tlimit("A", 315.0)
    except RuntimeError as exc:
        assert "did not stick" in str(exc) and "355" in str(exc) and "315" in str(exc)
    else:
        raise AssertionError("wrong read-back was accepted")

    # Malformed foreign reply (*IDN?) and transient timeout both clear + retry cleanly
    dev = LabTL(
        {"A": 355},
        glitches={
            "TLIMIT? A": [
                "LSCI,MODEL350,LSA2503,1.7\r\n",
                RuntimeError("VI_ERROR_TMO"),
            ],
        },
    )
    eff, written, _msg = mk(dev).apply_tlimit("A", 315.0)
    assert (eff, written) == (315.0, True) and dev.clears >= 2

    # A late KRDG? reply is not a limit: 355 K must not pass as "297.223 K, lower"
    dev = LabTL({"A": 355}, glitches={"TLIMIT? A": ["+297.223\r\n"]})
    eff, written, _msg = mk(dev).apply_tlimit("A", 315.0)
    assert (eff, written) == (315.0, True) and dev.writes == ["TLIMIT A,315"]
    dev = LabTL({"A": 355}, glitches={"TLIMIT? A": ["+297.223\r\n"] * 2})
    try:
        mk(dev).apply_tlimit("A", 315.0)
    except ValueError as exc:
        assert "297.223" in str(exc) and dev.writes == []
    else:
        raise AssertionError("a temperature was taken as the TLIMIT")

    # Late replies of other queries never pass as "off": 100 K is not raised.
    # HTR?, KRDG? exactly 10 K, HTRST? / RANGE?, RDGST?
    for text in ("+000.0", "+010.000", "0", "000"):
        dev = LabTL({"A": 100}, glitches={"TLIMIT? A": [text + "\r\n"]})
        eff, written, _msg = mk(dev).apply_tlimit("A", 315.0)
        assert (eff, written) == (100.0, False) and dev.writes == [] and dev.clears == 1, text

    # The lab form is taken at once; a short whole number when it comes twice
    for replies, want in ((["+0315"], 315.0), (["+0000"], 0.0), (["315", "315"], 315.0), (["0", "0"], 0.0)):
        dev = LabTL({}, glitches={"TLIMIT? A": [r + "\r\n" for r in replies]})
        assert mk(dev).get_tlimit("A") == want, replies


def test_stage2b_start_warnings_all_checks_and_failed_reads():
    class LabWarn:
        def __init__(self, replies):
            self.replies = dict(replies)
            self.writes = []
            self.clears = 0

        def write(self, cmd):
            self.writes.append(cmd)

        def query(self, cmd):
            val = self.replies[cmd]
            if isinstance(val, list):
                val = val.pop(0)
            if isinstance(val, Exception):
                raise val
            return val

        def clear(self):
            self.clears += 1

    dev = LabWarn({
        "TLIMIT? A": "+0250\r\n",
        "INCRV? A": ["LSCI,MODEL350,LSA2503,1.7\r\n", "21\r\n"],
        "CRVHDR? 21": ["3,1,7,1,1\r\n", "CX-1050-CU     ,X12345    ,4,+325.000,1\r\n"],
        "TLIMIT? B": "+0001\r\n",
        "TLIMIT? C": "+0000\r\n",
        "TLIMIT? D": "+0000\r\n",
        "OUTMODE? 3": "1,1,0\r\n",
        "OUTMODE? 4": "4,2,0\r\n",
    })
    from unittest.mock import MagicMock
    ctl = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl.lakeshore = dev
    warns = ctl.start_warnings("A", target_k=300.0, safety_max_k=330.0)
    assert dev.writes == []
    assert dev.clears >= 2
    assert any(w == "The LS350 will switch the heaters off at 250 K, before the target." for w in warns), warns
    assert any(w == "The sensor curve ends at 325 K." for w in warns), warns
    assert any(w == "Input B has a limit of 1 K: above it the LS350 switches both heaters off." for w in warns), warns
    assert any("analog out [3] active" in w for w in warns), warns
    status_warns = [w for w in warns if w.startswith(ctl.START_STATUS_WARNING_PREFIXES)]
    assert len(status_warns) == 2, status_warns

    # A malformed reply never raises and the remaining checks still run
    dev2 = LabWarn({
        "TLIMIT? A": "+0315\r\n",
        "INCRV? A": "+297.223\r\n",
        "TLIMIT? B": "+0001\r\n",
        "TLIMIT? C": "+0000\r\n",
        "TLIMIT? D": "+0000\r\n",
        "OUTMODE? 3": "0,0,0\r\n",
        "OUTMODE? 4": "0,0,0\r\n",
    })
    ctl2 = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl2.lakeshore = dev2
    warns2 = ctl2.start_warnings("A", target_k=300.0, safety_max_k=315.0, tlimit_k=315.0)
    assert dev2.writes == []
    assert any("could not read sensor curve" in w for w in warns2), warns2
    assert any("Input B has a limit of 1 K" in w for w in warns2), warns2
    assert not any("did not answer" in w for w in warns2), warns2

    # No answer at all: one line, and no further query that would wait again
    for tlimit_k in (315.0, None):
        asked = []

        class Silent(LabWarn):
            def query(self, cmd):
                asked.append(cmd)
                raise RuntimeError("VI_ERROR_TMO")

        ctl3 = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
        ctl3.lakeshore = Silent({})
        warns3 = ctl3.start_warnings("A", target_k=300.0, safety_max_k=315.0, tlimit_k=tlimit_k)
        assert len(warns3) == 1 and "other Start checks skipped" in warns3[0], warns3
        assert len(asked) == 2 and len(set(asked)) == 1, asked

    # A curve without a name still has an upper end; an empty slot has none
    for header, ends in (("               ,X12345    ,4,+325.000,1", True),
                         ("               ,          ,0,+000.000,1", False)):
        ctl4 = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
        ctl4.lakeshore = LabWarn({**dev2.replies, "INCRV? A": "21\r\n", "CRVHDR? 21": header + "\r\n"})
        warns4 = ctl4.start_warnings("A", target_k=300.0, safety_max_k=330.0, tlimit_k=315.0)
        assert ("The sensor curve ends at 325 K." in warns4) is ends, warns4
        assert not any("could not read" in w for w in warns4), warns4


def test_stage3_get_heater_setup_strict_parsing_and_retry():
    """HTRSET? uses strict parsing (_query_parsed/_parse_int_token) with lab \\r\\n replies:
    a foreign reply once is cleared and retried; always foreign or silent raises."""
    class SeqInst:
        def __init__(self, replies):
            self.replies = list(replies)
            self.clears = 0
            self.queries = []

        def query(self, cmd):
            self.queries.append(cmd)
            val = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            if isinstance(val, Exception):
                raise val
            return val

        def write(self, cmd):
            pass

        def clear(self):
            self.clears += 1

    from unittest.mock import MagicMock

    # 1. Lab-formatted reply with \r\n and leading sign
    ctl = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl.lakeshore = SeqInst(["1,2,+0.100,1\r\n"])
    cfg = ctl.get_heater_setup(1)
    assert cfg == {"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1}
    assert ctl.lakeshore.clears == 0

    # 2. Foreign reply once (*IDN? or PID?) -> cleared and retried -> succeeds
    for bad in ("LSCI,MODEL350,LSA2503,1.7\r\n", "+0030.0,+0010.0,+000.0\r\n", "1,2,3,4,5\r\n", "1.0,2,+0.100,1\r\n"):
        ctl2 = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
        ctl2.lakeshore = SeqInst([bad, "1,2,+0.100,1\r\n"])
        cfg2 = ctl2.get_heater_setup(1)
        assert cfg2["max_current"] == 2 and ctl2.lakeshore.clears == 1, (bad, cfg2)

    # 3. Foreign reply always -> raises ValueError
    ctl3 = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl3.lakeshore = SeqInst(["LSCI,MODEL350,LSA2503,1.7\r\n"])
    try:
        ctl3.get_heater_setup(1)
    except ValueError:
        pass
    else:
        raise AssertionError("Always-foreign HTRSET? reply was accepted")

    # 4. Silent HTRSET? -> raises timeout
    ctl4 = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl4.lakeshore = SeqInst([RuntimeError("VI_ERROR_TMO")])
    try:
        ctl4.get_heater_setup(1)
    except RuntimeError as e:
        assert "VI_ERROR_TMO" in str(e)
    else:
        raise AssertionError("Silent HTRSET? did not raise")


def test_stage3_apply_out1_limit_all_cases():
    """Unit tests for LS350Control.apply_out1_limit: normal write, already-set
    no-op, 50 ohm refusal, stuck RANGE refusal, wrong read-back, display kept."""
    from unittest.mock import MagicMock

    class HtrSim:
        def __init__(self, htrset="1,2,+0.100,1", r1=5, r2=0, sticky=True, stuck_r1=False):
            self.htrset = htrset
            self.r = {1: r1, 2: r2}
            self.sticky = sticky
            self.stuck_r1 = stuck_r1
            self.log = []

        def write(self, cmd):
            self.log.append(cmd)
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "RANGE":
                out, val = int(parts[0]), int(parts[1])
                if not (out == 1 and self.stuck_r1):
                    self.r[out] = val
            elif head == "HTRSET" and self.sticky:
                self.htrset = f"{parts[1]},{parts[2]},+{float(parts[3]):.3f},{parts[4]}"

        def query(self, cmd):
            self.log.append(cmd)
            if cmd == "HTRSET? 1":
                return self.htrset + "\r\n"
            if cmd.startswith("RANGE?"):
                return f"{self.r[int(cmd.split()[1])]}\r\n"
            raise AssertionError(cmd)

        def clear(self):
            pass

    # 1. Change 1 A -> 1.414 A (keeping display=2 Power): RANGE 1,0 and 2,0 before HTRSET, sleeps 0.15 s
    sleeps = []
    sim = HtrSim(htrset="1,2,+0.100,2", r1=5, r2=4)
    ctl = M.LS350Control(resource_manager=MagicMock(), sleep_fn=sleeps.append)
    ctl.lakeshore = sim
    back, msg = ctl.apply_out1_limit(3, 0.0)
    assert back == {"resistance": 1, "max_current": 3, "user_current": 0.0, "display": 2}
    assert "HTRSET 1,1,3,0.000,2" in msg
    assert "This limit stays in the LS350 after the run, also for other programs." in msg
    assert 0.15 in sleeps
    w_idx = sim.log.index("HTRSET 1,1,3,0.000,2")
    assert sim.log.index("RANGE 1,0") < w_idx and sim.log.index("RANGE 2,0") < w_idx
    assert sim.r == {1: 0, 2: 0}

    # 2. User 1.2 A
    sim_u = HtrSim(htrset="1,2,+0.100,1", r1=0, r2=0)
    ctl_u = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl_u.lakeshore = sim_u
    back_u, msg_u = ctl_u.apply_out1_limit(0, 1.2)
    assert back_u["max_current"] == 0 and abs(back_u["user_current"] - 1.2) < 1e-6
    assert "HTRSET 1,1,0,1.200,1" in sim_u.log and "36 W" in msg_u

    # 3. Already at wanted limit (preset or User within 0.001 A) -> writes NOTHING
    sim_same = HtrSim(htrset="1,2,+0.100,1", r1=0, r2=0)
    ctl_same = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl_same.lakeshore = sim_same
    back_s, msg_s = ctl_same.apply_out1_limit(2, 0.0)
    assert back_s["max_current"] == 2 and "not written" in msg_s
    assert not any(c.startswith(("HTRSET 1,", "RANGE ")) for c in sim_same.log)

    sim_same_u = HtrSim(htrset="1,0,+1.200,1", r1=0, r2=0)
    ctl_same_u = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl_same_u.lakeshore = sim_same_u
    back_su, msg_su = ctl_same_u.apply_out1_limit(0, 1.2005)
    assert back_su["max_current"] == 0 and "not written" in msg_su
    assert not any(c.startswith("HTRSET 1,") for c in sim_same_u.log)

    # 4. Resistance is 50 ohm (code 2) -> refuses without writing
    sim_50 = HtrSim(htrset="2,2,+0.100,1")
    ctl_50 = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl_50.lakeshore = sim_50
    try:
        ctl_50.apply_out1_limit(3, 0.0)
    except RuntimeError as e:
        assert "50 ohm" in str(e) and "25 ohm" in str(e)
    else:
        raise AssertionError("50 ohm HTRSET was overwritten")
    assert not any(c.startswith("HTRSET 1,") for c in sim_50.log)

    # 5. RANGE 1 does not go to 0 -> refuses without writing HTRSET 1
    sim_stuck = HtrSim(htrset="1,2,+0.100,1", r1=5, stuck_r1=True)
    ctl_stuck = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl_stuck.lakeshore = sim_stuck
    try:
        ctl_stuck.apply_out1_limit(3, 0.0)
    except RuntimeError as e:
        assert "RANGE 1,0 did not stick" in str(e)
    else:
        raise AssertionError("HTRSET written while RANGE 1 != 0")
    assert not any(c.startswith("HTRSET 1,") for c in sim_stuck.log)

    # 6. Wrong read-back -> RuntimeError names both wanted and read-back values + check note
    sim_nostick = HtrSim(htrset="1,2,+0.100,1", sticky=False)
    ctl_ns = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl_ns.lakeshore = sim_nostick
    try:
        ctl_ns.apply_out1_limit(3, 0.0)
    except RuntimeError as e:
        txt = str(e)
        assert "did not stick" in txt and "1.414 A" in txt and "1 A" in txt and "Check it before heating." in txt, txt
    else:
        raise AssertionError("Non-sticky HTRSET did not raise")

    # 7. Write arrives, read-back times out -> clear unconfirmed-limit RuntimeError
    sim_lost_rb = HtrSim(htrset="1,2,+0.100,1")
    orig_q = sim_lost_rb.query
    htr_wrote = [False]
    orig_w = sim_lost_rb.write

    def w_mark(cmd):
        orig_w(cmd)
        if cmd.startswith("HTRSET "):
            htr_wrote[0] = True

    def q_fail_after(cmd):
        if cmd == "HTRSET? 1" and htr_wrote[0]:
            raise RuntimeError("VI_ERROR_TMO")
        return orig_q(cmd)

    sim_lost_rb.write = w_mark
    sim_lost_rb.query = q_fail_after
    ctl_lr = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
    ctl_lr.lakeshore = sim_lost_rb
    try:
        ctl_lr.apply_out1_limit(3, 0.0)
    except RuntimeError as e:
        txt = str(e)
        assert (
            txt.startswith("Out 1 limit not confirmed, may now be 1.414 A (50 W). ")   # fits the 60 character status line
            and "HTRSET 1 was sent, but not read back." in txt
            and "VI_ERROR_TMO" in txt
        ), txt
    else:
        raise AssertionError("Lost read-back after HTRSET write did not raise")


def test_stage3_validate_out1_limit_inputs_and_notes():
    assert M.validate_out1_limit_inputs(False, "1.732 A", "bad", "") == (None, 0.0, None)
    assert M.validate_out1_limit_inputs(False, "1.732 A", "bad", "25") == (None, 0.0, 25.0)
    assert M.validate_out1_limit_inputs(True, "1 A", "", "25") == (2, 0.0, 25.0)
    assert M.validate_out1_limit_inputs(True, "User", "1.2", "36") == (0, 1.2, 36.0)
    for args in (
        (False, "1 A", "", "0"),
        (False, "1 A", "", "-5"),
        (False, "1 A", "", "abc"),
        (True, "User", "0.09", ""),
        (True, "User", "1.733", ""),
        (True, "User", "abc", ""),
        (True, "User", "nan", ""),
        (True, "1 A", "", "0"),
        (True, "1 A", "", "-5"),
        (True, "1 A", "", "abc"),
        (True, "1.414 A", "", "25"),
        (True, "User", "1.01", "25"),
    ):
        try:
            M.validate_out1_limit_inputs(*args)
        except ValueError:
            continue
        raise AssertionError(f"Accepted invalid args: {args}")

    # check_out1_rated_power (protects even with box off)
    M.check_out1_rated_power({"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1}, None)
    M.check_out1_rated_power({"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1}, 25.0)
    try:
        M.check_out1_rated_power({"resistance": 1, "max_current": 3, "user_current": 0.0, "display": 1}, 25.0)
    except RuntimeError as e:
        assert str(e) == "The LS350 limit 1.414 A gives 50 W, above Heater rated for (25 W). Lower the limit first."
    else:
        raise AssertionError("check_out1_rated_power accepted 50 W > 25 W")

    assert M.format_out1_limit_line(None) == "Out 1 limit: not read yet"
    assert M.format_out1_limit_line(
        {"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1}
    ) == "Out 1 limit: 1 A = 25 W on R5 (read from the LS350)"
    assert M.format_out1_limit_line(
        {"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1}, "14:05"
    ) == "Out 1 limit: 1 A = 25 W on R5 (read from the LS350 at 14:05)"
    assert M.format_out1_limit_preview(False, "1.732 A", "1.0", "") == ""
    assert "36 W" in M.format_out1_limit_preview(True, "User", "1.2", "")

    n1 = M.out1_start_notes({"resistance": 1, "max_current": 2, "user_current": 0.1, "display": 1})
    assert n1 == []
    n2 = M.out1_start_notes({"resistance": 1, "max_current": 3, "user_current": 0.0, "display": 2})
    assert len(n2) == 2
    assert "The preset PID is meant for 1 A. At 1.414 A use about P = 21.2, MOUT = 7.1 %." in n2[0]
    assert "This LS350 shows heater output as power: the default P and MOUT were made for current display" in n2[1]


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


def test_a_reply_to_another_question_is_never_heater_off():
    """RANGE? answers with one digit. A late HTR? ("+000.0"), RDGST? ("000") or
    HTRST? of the LS340 ("00") reply must not pass as "range 0 = heater off"."""
    import pytest
    from unittest.mock import MagicMock
    for ok in range(6):
        assert M.parse_heater_range(f"{ok}\r\n") == ok
    for bad in ("+000.0\r\n", "000\r\n", "00", "+0", "0.0", "", "6", "-1", "+0315", "1,2,+0.100,1", "LSCI,MODEL350"):
        with pytest.raises(ValueError):
            M.parse_heater_range(bad)

    class Dev:
        def __init__(self, replies):
            self.replies, self.clears, self.asked = list(replies), 0, []

        def query(self, cmd):
            self.asked.append(cmd)
            return self.replies.pop(0)

        def write(self, cmd):
            self.asked.append(cmd)

        def clear(self):
            self.clears += 1

    def ctl(*replies):
        x = M.LS350Control(resource_manager=MagicMock(), sleep_fn=lambda s: None)
        x.lakeshore = Dev(replies)
        return x

    # one late reply: the bus is cleared once and the range is asked again
    x = ctl("+000.0\r\n", "5\r\n")
    assert x.get_heater_range(1) == 5 and x.lakeshore.clears == 1
    # still wrong: an error, never 0
    with pytest.raises(ValueError):
        ctl("+000.0\r\n", "+000.0\r\n").get_heater_range(1)
    # heater status: "+000.0" is not "0 = no error"
    x = ctl("+000.0\r\n", "1\r\n")
    assert x.get_heater_status(1)[0] == 1
    # switching off: a wrong reply is reported as not confirmed
    x = ctl("+000.0\r\n")
    problem, sent = x._range_off(1, True)
    assert sent and "not a heater range" in problem
    x = ctl("0\r\n")
    assert x._range_off(1, True) == ("", True)


def test_all_18_ccr_programs_read_the_range_strictly():
    rels = [os.path.relpath(os.path.join(d, f), ROOT).replace(os.sep, "/")
            for d, _dirs, fs in os.walk(os.path.join(ROOT, "pica")) for f in fs
            if f.endswith(".py") and "CCR" in f]
    rels = [r for r in rels if "# CCR COMMON BLOCK" in _read(r)]
    assert len(rels) == 18
    for rel in rels:
        text = _read(rel)
        assert 'int(float(self._query("RANGE?' not in text and 'RANGE?").strip()))' not in text, rel
        assert 'RANGE? {output}").strip()))' not in text, rel
