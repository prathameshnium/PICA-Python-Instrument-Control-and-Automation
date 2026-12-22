"""Controller / heater selector of T_Control_L350_L340_CCR_GUI.py (v2.4).

LS350 + LS340, LS350 only, LS340 only, against simulated instruments.
The window tests need Tk: python tests/test_t_control_ccr_controller_modes.py
(hidden window), or PICA_REAL_WINDOWS=1 under pytest.
"""
import csv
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
        self.outmode = {1: "0,0,0", 2: "0,0,0"}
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

    root = HiddenTk()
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


def test_window_ls350_modes_and_heater_choice(tmp_path):
    for mode, sims in ((M.CTRL_350, ("350",)), (M.CTRL_BOTH, ("350", "340"))):
        for choice, only in M.HEATERS_350.items():
            made = {f"s{k}": Sim(k) for k in sims}
            g = _gui(tmp_path, mode, **made)
            assert g.use_ls340_var.get() == (mode == M.CTRL_BOTH)
            g.heater_sel_var.set(choice)
            g._on_heater_selected()
            g.start_ramp()
            assert g.is_running and not g.errors, g.errors
            assert g.run_outputs == ((only,) if only else (1, 2))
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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
                fn(d) if fn.__code__.co_argcount else fn()
            print("ok", name)
