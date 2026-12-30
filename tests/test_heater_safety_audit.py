"""Heater safety regressions (audit, 22 Dec 2026).

Legacy LS350 / LS340 T-Control modules: setpoint pinned before the ramp goes
on, heater off first at shutdown, dialogs only after the shutdown, cooling
sweeps, RDGST? guard. CCR modules: address-tint binding, window close, heater
state banner, latched HTRST? and a range that dropped to 0.

No hardware and no Tk window.
"""

import importlib.util
import os
import queue
import re
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k2400_ccr_test_support as S  # noqa: E402

K = "pica/keithley/"
K2400_L350 = K + "k2400/RT_K2400_L350_T_Control_GUI.py"
K2182_L350 = K + "k2400_2182/RT_K2400_K2182_T_Control_GUI.py"
K2400_L340 = K + "k2400/RT_K2400_L340_T_Control_GUI.py"
K2182_L340 = K + "k2400_2182/RT_K2400_K2182_L340_T_Control_GUI.py"
DELTA_L350 = K + "delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py"
K6221_L350 = K + "k6221_2182/RT_K6221_K2182_L350_T_Control_GUI.py"
K6517B_L350 = K + "k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py"
LEGACY = [(K2400_L350, "RT_Backend_Active", "RT_GUI_Active"),
          (K2182_L350, "VT_Backend", "VT_GUI_Active"),
          (K2400_L340, "RT_Backend_Active", "RT_GUI_Active"),
          (K2182_L340, "VT_Backend", "VT_GUI_Active")]
SENSING = [(K + "k2400/RT_K2400_L350_T_Sensing_GUI.py", "RT_GUI_Passive"),
           (K + "k2400/RT_K2400_L340_T_Sensing_GUI.py", "RT_GUI_Passive"),
           (K + "k2400_2182/RT_K2400_K2182_L350_T_Sensing_GUI.py", "VT_GUI_Passive"),
           (K + "k2400_2182/RT_K2400_K2182_L340_T_Sensing_GUI.py", "VT_GUI_Passive")]

CCR_CTRL = [K + "k2400/RT_K2400_CCR_T_Control_GUI.py",
            K + "k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py",
            K + "delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py",
            K + "k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py"]
CCR_CLOSE = CCR_CTRL + [
    K + "k2400/RT_K2400_CCR_T_Sensing_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py",
    K + "delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py",
    K + "k6221_2182/RT_K6221_K2182_CCR_T_Sensing_GUI.py",
    K + "k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
    K + "k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py"]
CCR_TINT = CCR_CLOSE + ["pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"]


def _load(rel):
    name = "heater_audit_" + os.path.basename(rel)[:-3]
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(S.ROOT, rel))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def _method(rel, name):
    m = re.search(rf"    def {name}\(.*?(?=\n    def |\n\n\n|\Z)", S.read_text(rel), re.S)
    assert m, (rel, name)
    return m.group(0)


class Lake:
    """Lake Shore session; fail(cmd) -> True makes that write time out."""

    def __init__(self, log=None, fail=lambda cmd: False, t="300.0"):
        self.log = [] if log is None else log
        self.fail, self.t, self.range = fail, t, "5"

    def write(self, cmd):
        self.log.append(cmd)
        if self.fail(cmd):
            raise RuntimeError("VI_ERROR_TMO")
        if cmd.startswith("RANGE"):
            self.range = cmd[-1]

    def query(self, cmd):
        if cmd.startswith("KRDG?"):
            return self.t
        if cmd.startswith("RANGE?"):
            return self.range
        return "0"

    def clear(self):
        self.log.append("<clear>")

    def close(self):
        self.log.append("<close LS>")


# ------------------------------------------------------- LS350 ramp order

@pytest.mark.parametrize("rel,cls,attr", [
    (K2400_L350, "RT_Backend_Active", "lakeshore"), (K2182_L350, "VT_Backend", "lakeshore"),
    (DELTA_L350, "Active_Delta_Backend", "lakeshore"), (K6221_L350, "VT_Backend", "lakeshore"),
    (K6517B_L350, "Lakeshore350_Backend", "instrument")],
    ids=["k2400", "k2400_2182", "delta", "k6221_2182", "k6517b"])
def test_l350_setpoint_is_pinned_before_the_ramp_goes_on(rel, cls, attr, monkeypatch):
    mod = _load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    be = object.__new__(getattr(mod, cls))
    ls = Lake(t="299.5")
    setattr(be, attr, ls)
    be.start_ramp(100.0, -2.0)                  # cooling: only |rate| is sent
    assert ls.log == ["RAMP 1,0,0", "SETP 1,299.500", "RAMP 1,1,2", "SETP 1,100.0", "RANGE 1,5"]
    for bad_rate in (0, 200):
        with pytest.raises(ValueError):
            be.start_ramp(100.0, bad_rate)
    ls.t, n = "0.000", len(ls.log)
    with pytest.raises(RuntimeError):           # sensor fault: no ramp, no heater
        be.start_ramp(100.0, 2.0)
    assert len(ls.log) == n
    text = S.read_text(rel)
    assert "OUTMODE 1,1,1,0" in text or "OUTMODE {output},1,1,0" in text


# ---------------------------------------------------------- legacy shutdown

def _backend(rel, cls, log, **lake):
    be = object.__new__(getattr(_load(rel), cls))
    be.lakeshore = Lake(log, **lake)
    be.k2400 = types.SimpleNamespace(shutdown=lambda: log.append("<K2400 off>"),
                                     write=lambda c: log.append("K2400 " + c))
    be.k2182 = types.SimpleNamespace(write=lambda c: log.append("K2182 " + c), close=lambda: None)
    be.control_input = "A"
    return be


@pytest.mark.parametrize("rel,cls,_gui", LEGACY)
def test_heater_goes_off_before_the_keithleys(rel, cls, _gui, monkeypatch):
    monkeypatch.setattr(_load(rel).time, "sleep", lambda s: None)
    off = "RANGE 0" if "L340" in rel else "RANGE 1,0"
    log = []
    be = _backend(rel, cls, log)
    be.shutdown()
    assert log[:3] == [off, "RAMP 1,0,0", "<K2400 off>"], log
    assert be.heater_problem == ""

    # a failed RAMP write never skips RANGE 0, nor the Keithley
    log = []
    be = _backend(rel, cls, log, fail=lambda c: c.startswith("RAMP"))
    be.shutdown()
    assert log[0] == off and "<K2400 off>" in log and be.heater_problem == ""

    # one failed RANGE 0 is retried after a device clear
    log, n = [], []
    be = _backend(rel, cls, log, fail=lambda c: c == off and not n and not n.append(1))
    be.shutdown()
    assert log[:3] == [off, "<clear>", off] and be.heater_problem == ""

    # a dead heater line is reported, and the K2400 still goes off
    log = []
    be = _backend(rel, cls, log, fail=lambda c: c == off)
    be.shutdown()
    assert be.heater_problem.startswith("RANGE") and "<K2400 off>" in log


# ---------------------------------------------------------- legacy GUI loop

class StubBackend:
    control_input = "A"
    RAMP_RANGE = 5
    heater_problem = ""

    def __init__(self, order, l340, two):
        self.order, self.l340, self.two = order, l340, two
        self.temp, self.status, self.fail = 300.0, 0, False
        self.last_reading_status, self.last_compliance_tripped = 0, False

    def get_temperature(self):
        return self.temp

    def get_reading_status(self):
        return self.status

    def get_heater_status(self):
        return 0, "ok"

    def get_measurement(self, *_a):
        if self.fail:
            raise RuntimeError("bus dead")
        self.last_reading_status = self.status
        return (self.temp, 1e-3, self.status) if self.l340 else (self.temp, 1e-3)

    def start_ramp(self, *a):
        self.order.append(("ramp",) + a)

    def shutdown(self):
        self.order.append("shutdown")

    def connect(self, *a, **k):
        raise RuntimeError("no such address")


def _gui(rel, cls, tmp_path, monkeypatch, **params):
    mod = _load(rel)
    order = []
    for kind in ("showerror", "showinfo", "showwarning"):
        monkeypatch.setattr(mod.messagebox, kind, lambda *a, _k=kind, **k: order.append(_k))
    gui = object.__new__(getattr(mod, cls))
    gui.root, gui.canvas, gui.ax_main = MagicMock(), MagicMock(), MagicMock()
    gui.logs = []
    gui.log = lambda m: gui.logs.append(str(m))
    gui.set_ui_state = lambda running: None
    gui._refresh_plot = lambda *a, **k: None
    gui.backend = StubBackend(order, "L340" in rel, "2182" in rel)
    gui.experiment_state, gui.is_running = "ramping", True
    gui.last_htr_error, gui.start_time = 0, 0.0
    gui.data_filepath = str(tmp_path / "d.csv")
    gui.data_storage = {'temperature': [], 'voltage': [], 'resistance': []}
    gui.params = dict(current_ma=1.0, delay_s=1.0, rate=2.0, start_temp=300.0, end_temp=310.0,
                      cutoff=320.0, sensor="A", **{})
    gui.params.update(params)
    return gui, order


@pytest.mark.parametrize("rel,_be,cls", LEGACY)
def test_cooling_and_heating_end_conditions(rel, _be, cls, tmp_path, monkeypatch):
    cool = dict(rate=-2.0, start_temp=300.0, end_temp=100.0, cutoff=90.0)
    for params, temp, want in (
            (cool, 250.0, None), (cool, 99.0, "End temperature"), (cool, 89.0, "Safety cutoff"),
            ({}, 305.0, None), ({}, 311.0, "End temperature"), ({}, 320.0, "Safety cutoff")):
        gui, order = _gui(rel, cls, tmp_path, monkeypatch, **params)
        gui.backend.temp = temp
        gui._experiment_loop()
        text = "\n".join(gui.logs)
        if want is None:
            assert "shutdown" not in order, (temp, text)
        else:
            assert order[0] == "shutdown" and want in text, (temp, text)


@pytest.mark.parametrize("rel,_be,cls", LEGACY)
def test_invalid_readings_never_end_the_ramp(rel, _be, cls, tmp_path, monkeypatch):
    gui, order = _gui(rel, cls, tmp_path, monkeypatch)
    gui.backend.temp, gui.backend.status = 400.0, 32      # above the cutoff but invalid
    for _ in range(50):
        gui._experiment_loop()
    assert "shutdown" not in order
    # same rule before the ramp
    gui, order = _gui(rel, cls, tmp_path, monkeypatch)
    gui.experiment_state, gui.backend.status = "stabilizing", 1
    for _ in range(50):
        gui._stabilization_loop()
    assert "shutdown" not in order


@pytest.mark.parametrize("rel,cls", [(r, g) for r, _b, g in LEGACY] + SENSING)
def test_dialogs_open_only_after_the_shutdown(rel, cls, tmp_path, monkeypatch):
    gui, order = _gui(rel, cls, tmp_path, monkeypatch)
    gui.backend.fail = True
    gui._experiment_loop()
    assert order and order[0] == "shutdown", order
    assert len(order) <= 2, f"more than one dialog: {order}"
    # a refused Start as well
    gui, order = _gui(rel, cls, tmp_path, monkeypatch)
    gui._validate_and_get_params = lambda: (_ for _ in ()).throw(ValueError("bad"))
    gui.start_experiment()
    assert order == ["shutdown", "showerror"]


def test_2182_control_files_carry_resistance_and_source(tmp_path, monkeypatch):
    for rel, cls in ((K2182_L350, "VT_GUI_Active"), (K2182_L340, "VT_GUI_Active")):
        src = S.read_text(rel)
        for col in ('"Resistance (Ohm)"', '"Source Current (A)"', '"Compliance"', "# Source current:"):
            assert col in src, (rel, col)
        gui, _ = _gui(rel, cls, tmp_path, monkeypatch)
        gui.data_filepath = str(tmp_path / (os.path.basename(rel) + ".csv"))
        gui.backend.last_compliance_tripped = True
        gui._experiment_loop()
        row = S.read_csv(gui.data_filepath)[0]
        assert [float(v) for v in row[:3]] == [300.0, 1e-3, 1.0]
        assert float(row[4]) == 1e-3 and row[5:] == ["1", "0"]


def test_l340_model_check_no_longer_hides_an_unreachable_line():
    assert "last_compliance_tripped" not in _method(K2400_L340, "is_model_340")
    assert _load(K2400_L340).RT_Backend_Active().last_compliance_tripped is False


# ----------------------------------------------------------- Delta (LS350)

def test_delta_l350_idn_overflow_and_stop_during_the_wait(monkeypatch):
    mod = _load(DELTA_L350)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: None)
    be = object.__new__(mod.Active_Delta_Backend)
    be.keithley = be.lakeshore = None
    dev = {"K": MagicMock(), "LS": MagicMock()}
    dev["K"].query.return_value = "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04"
    dev["LS"].query.return_value = "LSCI,MODEL340,1,1"
    be.rm = types.SimpleNamespace(open_resource=dev.__getitem__)
    with pytest.raises(RuntimeError, match="not a Model 350"):
        be.initialize_instruments("K", "LS")
    dev["LS"].write.assert_not_called()
    dev["LS"].close.assert_called_once()
    assert be.lakeshore is None
    for raw, ok in (("9.9e37,1", False), ("-9.91E37", False), ("1.5e-3,2", True)):
        be.keithley.query.return_value = raw
        v = be.get_delta_measurement()
        assert (v == v) is ok

    gui = object.__new__(mod.Advanced_Delta_GUI)
    for name in ("root", "backend", "canvas", "start_button", "stop_button"):
        setattr(gui, name, MagicMock())
    gui.log, gui._refresh_plot, gui.data_file_handle = MagicMock(), lambda: None, None
    gui.params = dict(start_temp=300.0, end_temp=310.0, rate=2.0)
    gui.is_stabilizing, gui.is_running = True, False
    gui.backend.get_temperature.return_value = 300.0
    gui.backend.get_reading_status.return_value = 0
    gui.backend.get_heater_status.return_value = (0, "No error")
    gui.root.after.return_value = "after#7"
    gui._stabilization_loop()
    gui.root.after.assert_called_once_with(5000, gui._start_hardware_ramp)
    gui.stop_measurement()                       # Stop during the 5 s wait
    gui.root.after_cancel.assert_called_once_with("after#7")
    gui.backend.close_instruments.assert_called_once()
    gui._start_hardware_ramp()                   # a timer that fired anyway
    gui.backend.start_ramp.assert_not_called()
    assert gui.is_running is False


# --------------------------------------------------------------------- CCR

@pytest.mark.parametrize("rel", CCR_TINT)
def test_address_tint_reset_is_bound_after_the_boxes_exist(rel):
    init = re.search(r"    def __init__\(self, root\):\n.*?\n    def ", S.read_text(rel), re.S).group(0)
    assert init.count("<<ComboboxSelected>>") == 1
    assert init.index("self.create_widgets()") < init.index("<<ComboboxSelected>>")


def _gui_class(mod, rel):
    name = re.search(r"api_main\((\w+)\)", S.read_text(rel)).group(1)
    return getattr(mod, name)


@pytest.mark.parametrize("rel", CCR_CLOSE)
def test_window_close_waits_and_never_leaves_silently(rel, monkeypatch):
    mod = _load(rel)
    cls = _gui_class(mod, rel)
    assert cls.CLOSE_WAIT_S >= (60 if "Delta" in rel else 35)
    assert "time.monotonic() + 10.0" not in S.read_text(rel)
    asked, warned = [], []
    answers = [False, True]
    monkeypatch.setattr(mod.messagebox, "askyesno",
                        lambda title, *a, **k: (asked.append(title), answers.pop(0))[1])
    monkeypatch.setattr(mod.messagebox, "showwarning", lambda title, *a, **k: warned.append(title))

    def make():
        g = object.__new__(cls)
        g.root, g.logs = MagicMock(), []
        g.log, g._beep = g.logs.append, lambda: None
        g.worker_done, g._heater_problems = threading.Event(), []
        g._close_deadline = 0.0                       # already past
        return g
    g = make()
    g._poll_close_ready()                             # "No": keep waiting
    assert "HEATER STATE UNKNOWN" in asked[0] and "HEATER STATE UNKNOWN" in g.logs[0]
    g.root.destroy.assert_not_called()
    assert g._close_deadline > mod.time.monotonic()
    g._close_deadline = 0.0
    g._poll_close_ready()                             # "Yes": leave, warned once
    g.root.destroy.assert_called_once()
    assert warned == []
    g = make()                                        # finished, heater off not confirmed
    g._heater_problems = ["RANGE 1,0 failed: timeout"]
    g.worker_done.set()
    g._poll_close_ready()
    assert len(warned) == 1
    g.root.destroy.assert_called_once()
    g = make()                                        # finished cleanly: no dialog
    g.worker_done.set()
    g._poll_close_ready()
    assert len(warned) == 1 and len(asked) == 2
    g.root.destroy.assert_called_once()


@pytest.mark.parametrize("rel", CCR_CTRL)
def test_banner_reports_an_unconfirmed_heater_off(rel):
    mod = _load(rel)
    cls = _gui_class(mod, rel)
    for problems, want in (([], "IDLE / HEATERS OFF"),
                           (["RANGE 1,0 failed: timeout"], "HEATER STATE UNKNOWN - CHECK LS350")):
        g = object.__new__(cls)
        g.data_queue = queue.Queue()
        g.data_queue.put(("status", ("COMPLETE: 300 K REACHED (HEATERS OFF)", "green")))
        g.data_queue.put(("done", None))
        for name in ("root", "lbl_heater_pill", "lbl_status", "log", "_beep",
                     "_redraw_plots", "_refresh_states"):
            setattr(g, name, MagicMock())
        g.is_running, g._closing_pending, g._terminal_status = True, False, None
        g.worker_done, g._heater_problems = threading.Event(), problems
        g._process_data_queue()
        assert g.lbl_heater_pill.config.call_args.kwargs["text"] == want
        shown = g.lbl_status.config.call_args.kwargs["text"]
        assert ("HEATERS OFF" in shown) is (not problems), shown


def test_safe_off_retries_and_reports():
    M = S.load(CCR_CTRL[0])
    fails = {"n": 1}

    class Inst(S.FakeInst):
        def write(self, cmd):
            super().write(cmd)
            if cmd == "RANGE 1,0" and fails["n"] > 0:
                fails["n"] -= 1
                raise RuntimeError("TMO")
    ctl = M.LS350Control(resource_manager=object(), sleep_fn=lambda s: None)
    ctl.lakeshore = Inst(S.LS350_IDN)
    assert ctl.safe_off() == []
    assert ctl.lakeshore.writes[:3] == ["RANGE 1,0", "RANGE 2,0", "RANGE 1,0"]
    fails["n"] = 3        # direct, after the clear, after the (failed) reopen
    probs = ctl.safe_off()
    assert len(probs) == 1 and probs[0].startswith("RANGE 1,0 failed")


def _faulty_run(rel, gui, k2182, on_poll, points=8, **cfg_extra):
    """Run the worker; on_poll(ls350, polls) is called at every RANGE? 1 and
    may change the fake LS350 (trip the heater, change T)."""
    mod = S.load(rel)
    rig = S.Rig(mod, gui, k2182=k2182, points=points)
    orig, polls = rig.ls350.query, {"n": 0}
    t_after_ramp = cfg_extra.pop("t_after_ramp", None)

    def query(cmd):
        if (cmd == "KRDG? A" and t_after_ramp
                and any(w.startswith("RAMP 2,1") for w in rig.ls350.writes)):
            return t_after_ramp
        if cmd == "RANGE? 1":
            polls["n"] += 1
            on_poll(rig.ls350, polls)
        if cmd.startswith("HTRST?") and polls.get("fault") and cmd.endswith("1"):
            return str(polls.pop("fault"))            # cleared by the query, as on the 350
        return orig(cmd)
    rig.ls350.query = query
    if k2182:
        cfg_extra["k2182_visa"] = S.ADDR_K2182
    else:
        cfg_extra.update(sense_mode="4-Wire", wires=4)
    rig.ls350.state["KRDG? A"] = cfg_extra.pop("t_k", "200.0")     # Output 1 zone
    cfg = S.ctrl_cfg(rig, mod, "fault.csv", **cfg_extra)
    msgs = rig.run(cfg)
    rows = S.read_csv(cfg['filepath'])
    events = [r[S.EVENT_CTRL] for r in rows[rows.index(S.DATA_COLUMNS_CTRL) + 1:]]
    return rig, cfg, msgs, events


CCR_K2400 = [(CCR_CTRL[0], "K2400CCRTControlGUI", False),
             (CCR_CTRL[1], "K2400K2182CCRTControlGUI", True)]


@pytest.mark.parametrize("rel,gui,k2182", CCR_K2400)
def test_tripped_heater_stops_the_run(rel, gui, k2182):
    def trip(ls, polls):
        if polls["n"] == 12:
            ls.state["RANGE? 1"], polls["fault"] = "0", 1     # open load: range drops to 0
    rig, cfg, msgs, events = _faulty_run(rel, gui, k2182, trip, points=60)
    assert len(events) < 50, "the run went on without heat"
    assert "out1_range0_expected_R5" in events[-1], events[-3:]
    status = [p[0] for k, p in msgs if k == "status"]
    assert "HEATER TRIPPED - RUN STOPPED" in status
    meta = S.read_json(S.companion_paths(S.load(rel), cfg['filepath'])[1])
    assert "heater tripped" in meta["end_status"]
    assert rig.gui._heater_problems == []             # RANGE 0 confirmed at shutdown


@pytest.mark.parametrize("rel,gui,k2182", CCR_K2400)
def test_htrst_fault_stays_latched(rel, gui, k2182):
    def fault_only(ls, polls):
        if polls["n"] == 8:
            polls["fault"] = 1
    _rig, _cfg, msgs, events = _faulty_run(rel, gui, k2182, fault_only, points=10)
    tagged = ["out1_htrst_1" in e for e in events]
    assert any(tagged) and all(tagged[tagged.index(True):]), events
    logs = [str(p) for k, p in msgs if k == "log"]
    assert sum("HTRST? 1" in m for m in logs) == 1 and not any("fault cleared" in m for m in logs)


@pytest.mark.parametrize("rel,gui,k2182", CCR_K2400)
def test_cutoff_skips_the_handover_and_invalid_rows_are_tagged(rel, gui, k2182):
    # Starts in the Output 2 zone (3 K); every reading after the ramp start is
    # 356 K, which without the cutoff rule asks for a handover to Output 1.
    mod = S.load(rel)
    dual = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"
    _rig, _cfg, msgs, events = _faulty_run(
        rel, gui, k2182, lambda ls, polls: None,
        points=40, t_k="3.0", t_after_ramp="356.0",
        zones=list(mod.CCR_ZONE_PRESETS[dual]["zones"]),
        preset_name=dual,
    )
    assert any("SAFETY CUTOFF AT 356" in str(p) for k, p in msgs if k == "status")
    assert not any("handover" in e or "zone_" in e for e in events), events

    def bad(ls, polls):
        if polls["n"] == 8:
            ls.state["RDGST? A"] = "32"
    _rig, _cfg, msgs, events = _faulty_run(rel, gui, k2182, bad, points=60)
    assert [e for e in events if "ls350_invalid" in e][0].endswith("ls350_invalid_1")
    # Bad readings never stop the run: it goes on far past ten, with a warning.
    assert int(events[-1].rsplit("ls350_invalid_", 1)[1].split(";")[0]) > 40
    assert not any("SAFETY CUTOFF" in str(p) for k, p in msgs if k == "status")
    assert any("LS350 bad reading, 10 in a row" in str(p) for k, p in msgs if k == "log")


def test_fault_handling_is_the_same_in_all_four_modules():
    def part(rel):
        t = S.read_text(rel)
        a = t.index("                # HTRST? clears itself when read")
        return t[a:t.index("                    # Pin idle output", a)]
    ref = part(CCR_CTRL[0])
    for rel in CCR_CTRL:
        assert part(rel) == ref, rel
        assert "heater fault cleared" not in S.read_text(rel), rel
        assert 'startswith(("COMPLETE", "SAFETY CUTOFF", "HEATER TRIPPED"))' in S.read_text(rel), rel


def test_delta_setup_logs_the_error_queue():
    mod = _load(CCR_CTRL[2])
    replies = ['-222,"Parameter data out of range"', '0,"No error"']
    k = MagicMock()
    armed = lambda: any(c.args[0] == "SOUR:DELT:ARM" for c in k.write.call_args_list)
    k.query.side_effect = lambda c: (
        replies.pop(0) if "ERR" in c and replies
        else "0" if "ERR" in c or ("ARM?" in c and not armed()) else "1")
    mod.time = types.SimpleNamespace(sleep=lambda s: None)
    logs = []
    try:
        with pytest.raises(RuntimeError, match="-222"):      # refused setting: never armed
            mod.setup_keithley_delta(k, 1e-6, 1.0, log_fn=logs.append)
    finally:
        import time
        mod.time = time
    assert any("-222" in m for m in logs) and replies == []
    assert not armed()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
