"""Controller / heater selector of T_Control_L350_L340_CCR_GUI.py (v2.4).

LS350 + LS340, LS350 only, LS340 only, against simulated instruments.
The window tests need Tk: python tests/test_t_control_ccr_controller_modes.py
(hidden window), or PICA_REAL_WINDOWS=1 under pytest.
"""
import csv
import time
import glob
import importlib.util
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
_spec = importlib.util.spec_from_file_location(
    "ccr_modes_under_test", os.path.join(ROOT, "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

ADDR = {"340": "GPIB0::19::INSTR", "350": "GPIB0::12::INSTR"}


class Sim:
    """A Lake Shore 340 or 350 that rejects the other model's syntax."""

    def __init__(self, model):
        self.model, self.sent, self.fail, self.opens = model, [], 0, 0
        self.temp = {"A": 20.0, "B": 21.0}
        self.r = {1: 0, 2: 0}
        self.reg = {}
        self.outmode = {1: "0,0,0", 2: "0,0,0", 3: "0,0,0", 4: "0,0,0"}
        self.tlimit = {"A": 0, "B": 0, "C": 0, "D": 0}
        self.crvhdr = {21: "CX-1050-CU     ,X12345    ,4,+325.000,1"}
        self.cset, self.cmode, self.climit = "A,1,0,0", "2", "330,0,0,4,5"

    def write(self, cmd):
        if self.fail:
            raise RuntimeError("VI_ERROR_TMO")
        self.sent.append(cmd)
        head, _, a = cmd.partition(" ")
        p = a.split(",")
        assert head != "*RST"
        if head == "RANGE":
            assert len(p) == (1 if self.model == "340" else 2), cmd
            self.r[1 if self.model == "340" else int(p[0])] = int(p[-1])
        elif head in ("SETP", "PID", "MOUT", "RAMP"):
            assert self.model == "350" or p[0] == "1", cmd
            self.reg[f"{head}? {p[0]}"] = ",".join(p[1:])
        elif head == "CSET" and self.model == "340":
            self.cset = ",".join(p[1:]) + ",0"
        elif head == "CMODE" and self.model == "340":
            self.cmode = p[1]
        elif head == "OUTMODE" and self.model == "350":
            self.outmode[int(p[0])] = ",".join(p[1:])
        elif head == "TLIMIT" and self.model == "350":
            self.tlimit[p[0].strip().upper()] = int(float(p[1]))
        else:
            assert cmd == "*CLS", f"{cmd} is not {self.model} syntax"

    def query(self, cmd):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("VI_ERROR_TMO")
        self.sent.append(cmd)
        head, _, a = cmd.partition(" ")
        if cmd == "*IDN?":
            return f"LSCI,MODEL{self.model},1,1"
        if head == "KRDG?":
            return str(self.temp[a])
        if head == "RDGST?":
            return "0"
        if head in ("SETP?", "PID?", "MOUT?"):
            return self.reg.get(cmd, "1,1,0" if head == "PID?" else "0")
        if head == "INCRV?":
            return "21"
        if self.model == "340":
            table = {"RANGE?": str(self.r[1]), "HTR?": "12.5", "HTRST?": "0",
                     "CSET? 1": self.cset, "CMODE? 1": self.cmode,
                     "CLIMIT? 1": self.climit, "CDISP? 1": "1,25,1,0"}
            return "8" if head == "INTYPE?" else table[cmd]
        if head == "RANGE?":
            return str(self.r[int(a)])
        if head == "OUTMODE?":
            return self.outmode[int(a)]
        if head == "TLIMIT?":
            return f"+{self.tlimit.get(a.strip().upper(), 0):04d}"
        if head == "CRVHDR?":
            return self.crvhdr.get(int(a), "               ,          ,0,+000.000,1")
        return {"HTR?": "10", "HTRST?": "0", "INTYPE?": "3,1,0,0,1,1", "HTRSET?": "1,4,0,1"}[head]

    def clear(self):
        pass

    def close(self):
        pass


class RM:
    def __init__(self, **sims):
        self.by_addr = {ADDR[k[1:]]: v for k, v in sims.items()}

    def list_resources(self):
        return tuple(self.by_addr)

    def open_resource(self, addr):
        self.by_addr[addr].opens += 1
        return self.by_addr[addr]


def ctl340(sim):
    c = M.LS340HeaterControl(resource_manager=RM(s340=sim), sleep_fn=lambda s: None)
    c.connect(ADDR["340"])
    return c


def test_ls340_setup_ramp_and_off_use_340_syntax_only():
    sim = Sim("340")
    c = ctl340(sim)
    c.prepare_output(1, "B")
    c.pin_setpoints((1,), 21.0)
    c.send_output_settings(1, 2.0, 2.0, 0.0, 0.0, 5)
    c.start_ramp([1], 50, 1.0, 21.0)
    assert sim.cset.startswith("B,1,1") and sim.cmode == "1" and sim.r[1] == 5
    assert sim.reg["RAMP? 1"] == "1,1" and float(sim.reg["SETP? 1"]) == 50
    assert c.get_heater_range(2) == 0 and c.get_heater_output(2) == 0.0
    assert c.get_heater_setup()["full_w"] == 100.0
    assert c.safe_off(outputs=(1, 2)) == [] and sim.r[1] == 0


def test_ls340_short_dropout_is_bridged_by_reopening():
    sim = Sim("340")
    c = ctl340(sim)
    sim.fail = 2                     # the query and its retry after a device clear
    assert c.get_temperature("A") == 20.0
    assert sim.opens == 2 and len(c.events) == 1


def test_ls340_dead_link_reports_heater_unconfirmed():
    sim = Sim("340")
    c = ctl340(sim)
    sim.fail = 10 ** 6
    ta, tb, sa, _sb = M.LS340SameSessionReader(c).read_ab()
    assert ta != ta and tb != tb and sa == "no response"
    probs = c.safe_off()
    assert probs and not any("LS350" in p for p in probs)


def test_ls340_control_refuses_an_ls350():
    c = M.LS340HeaterControl(resource_manager=RM(s340=Sim("350")), sleep_fn=lambda s: None)
    try:
        c.connect(ADDR["340"])
    except RuntimeError as e:
        assert "not a Lake Shore Model 340" in str(e)
    else:
        raise AssertionError("an LS350 was accepted as an LS340")


# ------------------------------------------------------------- whole window

def _gui(tmp, mode, **sims):
    import tkinter as tk

    class HiddenTk(tk.Tk):
        def state(self, *a):
            return "withdrawn"

    for last in (False, False, True):
        try:
            root = HiddenTk()
            break
        except tk.TclError:          # Tk now and then cannot load its own files on a busy PC
            if last:
                raise
            time.sleep(1.0)
    root.withdraw()
    M.messagebox = type("MB", (), {
        "showerror": staticmethod(lambda t, m: g.errors.append(m)),
        "askyesno": staticmethod(lambda *a: True)})
    g = M.CCRTempControlGUI(root)
    g.errors = []
    g.save_dir = str(tmp)
    rm = RM(**sims)
    g.ls350.rm = g.ls340.rm = rm
    g.ls350._sleep = g.ls340._sleep = lambda s: None
    g.ctrl_mode_var.set(mode)
    g._on_ctrl_mode_changed()
    g._scan_for_visa()
    return g


def _ticks(g, n):
    for _ in range(n):
        g._cancel_poll()
        g._monitoring_tick()


def _finish(g):
    g._cancel_poll()
    g.root.destroy()


def _console(g):
    return g.console.get("1.0", "end")


def test_window_ls340_only_run_with_dropouts(tmp_path):
    sim = Sim("340")
    g = _gui(tmp_path, M.CTRL_340, s340=sim)
    g.input_var.set("B")
    g.start_ramp()
    assert g.is_running and not g.errors, g.errors
    assert sim.cset.startswith("B,1,1") and sim.r[1] == 5
    _ticks(g, 2)
    sim.fail = 2
    _ticks(g, 1)
    assert g.ls350_misses == 0 and "connection recovered" in _console(g)
    sim.fail = 9                      # three whole readings lost, then back
    _ticks(g, 4)
    assert g.is_running and g.ls350_misses == 0
    sim.temp = {"A": 5.0, "B": 5.0}   # zone change below 8 K
    _ticks(g, 1)
    assert sim.r[1] == 4 and "ERROR during" not in _console(g)
    assert g.stop_ramp() and sim.r[1] == 0
    data = [p for p in glob.glob(os.path.join(str(tmp_path), "*.csv")) if "diagnostics" not in p]
    rows = list(csv.reader(open(data[0], encoding="utf-8")))
    head = next(r for r in rows if r[0] == "Timestamp")
    assert "T_Control_LS340B_K" in head and "T_Sample_LS350_K" not in head
    assert all(len(r) == len(head) for r in rows[rows.index(head):])
    meta = json.load(open(glob.glob(os.path.join(str(tmp_path), "*.json"))[0], encoding="utf-8"))
    assert meta["parameters"]["controllers"] == M.CTRL_340
    assert meta["instruments_idn"]["LS350"] is None and "340" in meta["instruments_idn"]["LS340"]
    _finish(g)


def test_window_ls340_dead_link_keeps_retrying_with_longer_waits(tmp_path):
    sim = Sim("340")
    g = _gui(tmp_path, M.CTRL_340, s340=sim)
    g.start_ramp()
    waits, schedule = [], g._schedule_poll
    g._schedule_poll = lambda ms: (waits.append(ms), schedule(ms))
    sim.fail = 10 ** 6
    _ticks(g, 15)
    assert g.is_running and waits == [1000, 2000, 5000, 10000, 20000, 30000] + [60000] * 9
    assert "NOT ANSWERING" in g.lbl_status.cget("text")
    sim.fail = 0
    _ticks(g, 1)
    assert g.is_running and waits[-1] == 1000 and "RAMPING" in g.lbl_status.cget("text")
    assert "recovered after 15 missed" in _console(g)
    sim.fail = 10 ** 6                # Stop on a dead link must not claim the heater is off
    assert not g.stop_ramp() and "NOT CONFIRMED" in g.lbl_status.cget("text")
    sim.fail = 0
    assert g.stop_ramp() and sim.r[1] == 0
    _finish(g)


def test_window_ls340_wording_and_states(tmp_path):
    g = _gui(tmp_path, M.CTRL_BOTH, s350=Sim("350"), s340=Sim("340"))
    texts = [w.cget("text") for w, _a, _b in g._mode_texts]
    g.fixed_heater_var.set(M.FIXED_HEATER_LABELS[3])
    g.input_var.set("C")
    g.ctrl_mode_var.set(M.CTRL_340)
    g._on_ctrl_mode_changed()
    assert g.input_var.get() == "A" and list(g.input_cb["values"]) == ["A", "B"]
    assert g.stop_button.cget("text") == "Stop (Heater Off)" and "LS350" not in g.root.title()
    assert [t.get_text() for t in g.ax_heater.get_legend().get_texts()] == ["Loop 1"]
    for w in (g.htr_edit_cb, g.sensor_edit_cb, g.curve_all_cb, g.ls340_off_cb):
        assert str(w.cget("state")) == "disabled"
    g._finalize_identify({"LS340": "x"}, ["LS340"])
    assert g.lbl_conn.cget("text") == "Identified: LS350 not used | LS340=OK"
    g.ctrl_mode_var.set(M.CTRL_BOTH)
    g._on_ctrl_mode_changed()
    assert [w.cget("text") for w, _a, _b in g._mode_texts] == texts
    assert g.fixed_heater_var.get() == M.FIXED_HEATER_LABELS[3]
    assert len(g.ax_heater.get_legend().get_texts()) == 2 and len(g.input_cb["values"]) == 4
    _finish(g)


def test_window_ls340_limits_and_saturation(tmp_path):
    sim = Sim("340")
    sim.climit = "330,0,0,4,4"
    g = _gui(tmp_path, M.CTRL_340, s340=sim)
    g.start_ramp()
    assert not g.is_running and "maximum range" in g.errors[-1]
    _finish(g)


DUAL_HEATER_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"


def test_window_ls350_modes_and_heater_choice(tmp_path):
    for mode, sims in ((M.CTRL_350, ("350",)), (M.CTRL_BOTH, ("350", "340"))):
        cases = [(c, o, None, (o,) if o else (1,)) for c, o in M.HEATERS_350.items()]   # default preset
        cases.append((list(M.HEATERS_350)[0], 0, DUAL_HEATER_PRESET, (1, 2)))
        for choice, only, preset, outputs in cases:
            made = {f"s{k}": Sim(k) for k in sims}
            g = _gui(tmp_path, mode, **made)
            if preset:
                g.preset_var.set(preset)
                g._on_preset_selected()
            assert g.use_ls340_var.get() == (mode == M.CTRL_BOTH)
            g.heater_sel_var.set(choice)
            g._on_heater_selected()
            g.start_ramp()
            assert g.is_running and not g.errors, g.errors
            assert g.run_outputs == outputs
            _ticks(g, 2)
            r = made["s350"].r
            assert r[2 if only == 2 else 1] > 0 and r[1 if only == 2 else 2] == 0
            if "s340" in made:
                assert not any(c.startswith(("RAMP", "SETP ", "CSET ")) for c in made["s340"].sent)
            assert g.stop_ramp() and r == {1: 0, 2: 0}
            _finish(g)


def test_window_switching_there_and_back(tmp_path):
    g = _gui(tmp_path, M.CTRL_BOTH, s350=Sim("350"), s340=Sim("340"))
    zones, dev = g._collect_zones(), g.ls350
    g.ctrl_mode_var.set(M.CTRL_340)
    g._on_ctrl_mode_changed()
    assert {z[1] for z in g._collect_zones()} == {1}
    assert list(g._identify_matchers_and_hints(True)[1]) == ["LS340"]
    g.ctrl_mode_var.set(M.CTRL_BOTH)
    g._on_ctrl_mode_changed()
    assert g._collect_zones() == zones and g.ls350 is dev
    g.heater_sel_var.set(list(M.HEATERS_350)[1])
    g._on_heater_selected()
    assert {z[1] for z in g._collect_zones()} == {1}
    g.heater_sel_var.set(list(M.HEATERS_350)[0])
    g._on_heater_selected()
    assert g._collect_zones() == zones
    g.use_ls340_var.set(False)
    g._on_use_ls340_changed()
    assert g.ctrl_mode_var.get() == M.CTRL_350
    _finish(g)


# ------------------------------- parameter API (fake Tk, runs in every pytest)

API_340 = [("Controllers", M.CTRL_340), ("LS340 Address", ADDR["340"]), ("LS340 Input", "B"),
           ("PID mode", "Fixed single setting"), ("Out 1", M.PID_CUSTOM), ("P", "5"), ("I", "0.1"),
           ("Rng", "4 - Medium (10 W)"), ("target", "23"), ("rate", "10"), ("max_temp", "30"),
           ("When done", "hold at target")]


def _api_gui():
    import parameter_api_test_support as sup
    rel, cls = sup.CCR_MODULES[0]
    return sup.build_gui(rel, cls)


def test_api_fills_an_ls340_pid_test():
    mod, g, root = _api_gui()
    rep = mod.api_apply(g, root, API_340, start=False, echo=False)
    assert rep["errors"] == [] and len(rep["sets"]) == len(API_340)
    assert g.heat_dev == "LS340" and g.heater_only == 1 and g.input_var.get() == "B"
    assert g._fixed_settings() == {1: (5.0, 0.1, 0.0, 0.0, 4)}


def test_api_picks_one_ls350_heater_and_refuses_a_heater_that_is_not_there():
    mod, g, root = _api_gui()
    rep = mod.api_apply(g, root, [("Controllers", "LS350 only"),
                                  ("Heater", "Out 2 only (sample heater, 0.25 W)")], False, echo=False)
    assert rep["errors"] == [] and {z[1] for z in g._collect_zones()} == {2}
    assert not g.use_ls340_var.get()
    rep = mod.api_apply(g, root, [("Heater", "Out 3")], False, echo=False)
    assert rep["errors"] and g.heater_only == 2


def test_api_field_names_do_not_change_with_the_mode():
    mod, g, root = _api_gui()
    names = {f["name"] for f in mod.api_discover_fields(root, g)}
    assert {"Controllers", "Heater", "PID mode", "LS350 Input"} <= names
    mod.api_apply(g, root, [("Controllers", M.CTRL_340)], False, echo=False)
    new = {f["name"] for f in mod.api_discover_fields(root, g)}
    rows = {n for n in names ^ new if n.startswith("Row ")}       # a preset with fewer zones
    assert (names ^ new) - rows == {"LS350 Input", "LS340 Input"}


def test_ls340_fixed_mode_defaults_and_start_commands_match_before_stage2(tmp_path):
    """Point A: LS340-only Fixed mode keeps the old pre-Stage-2 defaults (P=2, I=2, D=0,
    MOUT=0, R5) and sends the same Start commands (except rate 1 vs 1.5); switching back
    to LS350 restores LS350 defaults only if untouched; user-typed values stay."""
    mod, g, root = _api_gui()
    w1 = g.out_widgets[1]
    assert w1["preset_var"].get() == mod.FIXED_PID_PRESET_350
    assert g._fixed_settings() == {1: (30.0, 10.0, 0.0, 10.0, 5)}

    # Switch to LS340 only -> old LS340 Fixed defaults loaded
    g.ctrl_mode_var.set(mod.CTRL_340)
    g._on_ctrl_mode_changed()
    assert w1["preset_var"].get() == mod.FIXED_PID_PRESET_340
    assert g._fixed_settings() == {1: (2.0, 2.0, 0.0, 0.0, 5)}

    # Start on a simulated LS340 with real wire formatting
    sim = Sim("340")
    orig_q = sim.query

    def lab_q(cmd):
        if cmd.startswith("KRDG?"):
            sim.sent.append(cmd)
            return "+010.000E+0\r\n"
        if cmd == "HTRST?":
            sim.sent.append(cmd)
            return "00\r\n"
        return orig_q(cmd)

    sim.query = lab_q
    g.save_dir = str(tmp_path)
    g.ls350.rm = g.ls340.rm = RM(s340=sim)
    g.ls350._sleep = lambda s: None
    g.logs = []
    g.log = g.logs.append
    g._set_status = lambda *a, **k: None
    g._schedule_poll = lambda ms: None
    g.pid_mode_var.set("fixed")
    g.ls350.connect(ADDR["340"])
    g.start_ramp()
    assert g.is_running, g.logs
    writes = [c for c in sim.sent if "?" not in c]
    assert writes == [
        "RANGE 0",
        "MOUT 1,0.00",
        "CSET 1,A,1,1",
        "CMODE 1,1",
        "RAMP 1,0,0",
        "SETP 1,10.000",
        "PID 1,2,2,0",
        "MOUT 1,0.00",
        "RANGE 5",
        "RAMP 1,0,0",
        "SETP 1,10.000",
        "RAMP 1,1,1",
        "SETP 1,300.000",
    ], writes
    g.stop_ramp()
    g.ls350.close()

    # Untouched LS340 defaults -> switch back to LS350 restores LS350 defaults
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    assert w1["preset_var"].get() == mod.FIXED_PID_PRESET_350
    assert g._fixed_settings() == {1: (30.0, 10.0, 0.0, 10.0, 5)}

    # User-typed MOUT (even typed as 10) stays across LS350 <-> LS340 switches
    w1["mout"].delete(0, "end")
    w1["mout"].insert(0, "7.5")
    mod.api_fire_binding(w1["mout"], "<KeyRelease>")
    g.ctrl_mode_var.set(mod.CTRL_340)
    g._on_ctrl_mode_changed()
    assert g._fixed_settings() == {1: (2.0, 2.0, 0.0, 7.5, 5)}
    g.ctrl_mode_var.set(mod.CTRL_350)
    g._on_ctrl_mode_changed()
    assert g._fixed_settings() == {1: (30.0, 10.0, 0.0, 7.5, 5)}

    # Parameter API sets Controllers first; values set after it are kept
    mod2, g2, root2 = _api_gui()
    rep = mod2.api_apply(
        g2, root2,
        [("Controllers", mod2.CTRL_340), ("PID mode", "Fixed single setting"),
         ("MOUT%", "4.5"), ("Out 1", mod2.PID_CUSTOM), ("P", "6"), ("I", "1.5")],
        start=False, echo=False,
    )
    assert rep["errors"] == [], rep
    assert g2._fixed_settings() == {1: (6.0, 1.5, 0.0, 4.5, 5)}


def _switch(mod, g, mode):
    g.ctrl_mode_var.set(mode)
    g._on_ctrl_mode_changed()


def test_ls350_default_pid_never_reaches_the_ls340_and_choices_come_back():
    """Only the range changed, or the compressor preset picked after other work:
    the LS340 still gets P 2, I 2. A preset the user picked is not converted back."""
    mod, g, _root = _api_gui()
    w1 = g.out_widgets[1]
    w1["range_var"].set("4")                                 # only the range is changed
    _switch(mod, g, mod.CTRL_340)
    assert g._fixed_settings() == {1: (2.0, 2.0, 0.0, 0.0, 4)}
    _switch(mod, g, mod.CTRL_350)
    assert g._fixed_settings() == {1: (30.0, 10.0, 0.0, 10.0, 4)}

    w1["preset_var"].set(mod.FIXED_PID_PRESET_340)           # picked by the user on the LS350
    g._on_fixed_pid_preset(1)
    for mode in (mod.CTRL_340, mod.CTRL_350):
        _switch(mod, g, mode)
        assert w1["preset_var"].get() == mod.FIXED_PID_PRESET_340
        assert g._fixed_settings() == {1: (2.0, 2.0, 0.0, 0.0, 4)}, mode

    w1["preset_var"].set(mod.FIXED_PID_PRESET_350)           # converted, then changed on the LS340
    g._on_fixed_pid_preset(1)
    _switch(mod, g, mod.CTRL_340)
    lab = "CCR lab-tested (P=0.5, I=4, D=0) - Out1 R5"
    w1["preset_var"].set(lab)
    g._on_fixed_pid_preset(1)
    _switch(mod, g, mod.CTRL_350)
    assert w1["preset_var"].get() == lab
    assert g._fixed_settings() == {1: (0.5, 4.0, 0.0, 0.0, 4)}


def test_only_typed_numbers_reach_the_ls340_and_the_way_back_restores():
    mod, g, _root = _api_gui()
    w1 = g.out_widgets[1]
    w1["preset_var"].set(mod.PID_CUSTOM)                     # Custom, but nothing typed
    g._on_fixed_pid_preset(1)
    before = g._fixed_settings()
    assert before == {1: (30.0, 10.0, 0.0, 0.0, 5)}
    _switch(mod, g, mod.CTRL_340)
    assert g._fixed_settings() == {1: (2.0, 2.0, 0.0, 0.0, 5)}
    _switch(mod, g, mod.CTRL_350)
    assert g._fixed_settings() == before and w1["preset_var"].get() == mod.PID_CUSTOM

    mod.api_fire_binding(w1["p"], "<KeyRelease>")            # the same 30 typed by the user
    for mode in (mod.CTRL_340, mod.CTRL_350):
        _switch(mod, g, mode)
        assert g._fixed_settings() == before, mode

    w1["preset_var"].set(mod.FIXED_PID_PRESET_350)           # P 2, I 2 chosen on the LS340 itself
    g._on_fixed_pid_preset(1)
    _switch(mod, g, mod.CTRL_340)
    for name in ("LN2 Slow", mod.FIXED_PID_PRESET_340):
        full = next(n for n in mod.PID_PRESETS if n.startswith(name))
        w1["preset_var"].set(full)
        g._on_fixed_pid_preset(1)
    _switch(mod, g, mod.CTRL_350)
    assert w1["preset_var"].get() == mod.FIXED_PID_PRESET_340
    assert g._fixed_settings() == {1: (2.0, 2.0, 0.0, 0.0, 5)}


def test_mout_box_stays_during_a_run_and_with_select_or_copy():
    from types import SimpleNamespace as Ev
    mod, g, _root = _api_gui()
    w1 = g.out_widgets[1]
    g._on_fixed_mout_edited(1, Ev(keysym="a", state=0x4))
    g._on_fixed_mout_edited(1, Ev(keysym="c", state=0x4 | 0x2))
    for key in ("Return", "Escape", "KP_Enter", "Prior", "Next", "F5", "Tab"):
        g._on_fixed_mout_edited(1, Ev(keysym=key, state=0))
        g._on_fixed_pid_edited(1, Ev(keysym=key, state=0))
    assert w1["pid_typed"] is False
    assert w1["mout_from_program"] is True
    g.is_running = True
    for name in (mod.PID_CUSTOM, "CCR lab-tested (P=0.5, I=4, D=0) - Out1 R5", mod.FIXED_PID_PRESET_350):
        w1["preset_var"].set(name)
        g._on_fixed_pid_preset(1)
        assert w1["mout"].get() == "10", name
    w1["p"].delete(0, "end")
    w1["p"].insert(0, "25")
    g._on_fixed_pid_edited(1, Ev(keysym="5", state=0))
    assert w1["preset_var"].get() == mod.PID_CUSTOM and w1["mout"].get() == "10"
    g.is_running = False
    g._on_fixed_mout_edited(1, Ev(keysym="1", state=0))
    assert w1["mout_from_program"] is False


def test_fixed_pid_preset_mout_handling_and_api():
    """Point B: compressor preset sets program MOUT to 10; every other preset
    and Custom/edited P,I,D set program MOUT to 0; user/API-typed MOUT (even
    typed as 10) is never changed."""
    mod, g, root = _api_gui()
    g.pid_mode_var.set("fixed")
    g._on_mode_changed()
    w1 = g.out_widgets[1]
    assert float(w1["mout"].get()) == 10.0

    # Every old preset by name -> MOUT becomes 0; compressor preset -> MOUT becomes 10
    for name, pid in mod.PID_PRESETS.items():
        if name == mod.FIXED_PID_PRESET_350:
            continue
        w1["preset_var"].set(mod.FIXED_PID_PRESET_350)
        g._on_fixed_pid_preset(1)
        assert float(w1["mout"].get()) == 10.0
        w1["preset_var"].set(name)
        g._on_fixed_pid_preset(1)
        assert g._fixed_settings()[1][:4] == pid + (0.0,), (name, g._fixed_settings())

    # Choosing Custom puts 0 when MOUT was program-filled as 10
    w1["preset_var"].set(mod.FIXED_PID_PRESET_350)
    g._on_fixed_pid_preset(1)
    assert float(w1["mout"].get()) == 10.0
    w1["preset_var"].set(mod.PID_CUSTOM)
    g._on_fixed_pid_preset(1)
    assert float(w1["mout"].get()) == 0.0

    # Direct edit of P/I/D when on compressor preset switches to Custom and clears program MOUT 10 -> 0
    w1["preset_var"].set(mod.FIXED_PID_PRESET_350)
    g._on_fixed_pid_preset(1)
    assert float(w1["mout"].get()) == 10.0
    w1["p"].config(state="normal")
    w1["p"].delete(0, "end")
    w1["p"].insert(0, "12")
    mod.api_fire_binding(w1["p"], "<KeyRelease>")
    assert w1["preset_var"].get() == mod.PID_CUSTOM
    assert float(w1["mout"].get()) == 0.0

    # User-typed MOUT (even typed as 10) is NEVER changed by preset or Custom
    w1["preset_var"].set(mod.FIXED_PID_PRESET_350)
    g._on_fixed_pid_preset(1)
    w1["mout"].delete(0, "end")
    w1["mout"].insert(0, "10")
    mod.api_fire_binding(w1["mout"], "<KeyRelease>")
    w1["preset_var"].set("CCR lab-tested (P=0.5, I=4, D=0) - Out1 R5")
    g._on_fixed_pid_preset(1)
    assert float(w1["mout"].get()) == 10.0
    w1["preset_var"].set(mod.PID_CUSTOM)
    g._on_fixed_pid_preset(1)
    assert float(w1["mout"].get()) == 10.0

    # Parameter API: P and I given without MOUT -> MOUT is 0 (as before Stage 2)
    mod2, g2, root2 = _api_gui()
    rep = mod2.api_apply(
        g2, root2,
        [("PID mode", "Fixed single setting"), ("Out 1", mod2.PID_CUSTOM),
         ("P", "5"), ("I", "0.1")],
        start=False, echo=False,
    )
    assert rep["errors"] == [], rep
    assert g2._fixed_settings() == {1: (5.0, 0.1, 0.0, 0.0, 5)}

    # Parameter API: MOUT typed as 10 then old preset chosen -> MOUT stays 10
    mod3, g3, root3 = _api_gui()
    rep3 = mod3.api_apply(
        g3, root3,
        [("PID mode", "Fixed single setting"), ("MOUT%", "10"),
         ("Out 1", "CCR lab-tested (P=0.5, I=4, D=0) - Out1 R5")],
        start=False, echo=False,
    )
    assert rep3["errors"] == [], rep3
    assert g3._fixed_settings() == {1: (0.5, 4.0, 0.0, 10.0, 5)}


def test_api_accepts_old_out1_heater_and_fixed_output_labels():
    """Point C: Parameter API accepts the exact pre-Stage-2 Out 1 labels."""
    mod, g, root = _api_gui()
    rep = mod.api_apply(
        g, root,
        [("Heater", "Out 1 only (main heater, up to 75 W)")],
        start=False, echo=False,
    )
    assert rep["errors"] == [] and g.heater_only == 1, rep

    mod2, g2, root2 = _api_gui()
    rep2 = mod2.api_apply(
        g2, root2,
        [("PID mode", "Fixed single setting"),
         ("Output", "Output 1 only (main heater, up to 75 W)")],
        start=False, echo=False,
    )
    assert rep2["errors"] == [] and g2._fixed_heater_code() == 1, rep2


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
                fn(d) if fn.__code__.co_argcount else fn()
            print("ok", name)
