"""
Stage 6b (low power warning at Start) and Stage 6c (dynamic ramp rate with
temperature) tests for the CCR heating programs.

All instrument replies use real Model 350 / Model 340 lab formats (signs,
leading zeros, CRLF), and the simulated LS350 enforces the lab single-input
rule (OUTMODE on one output clears the other output's input and range).
No real Tk window is opened.
"""

import math
import os
import sys
import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

import parameter_api_test_support as sup
import ccr_dielectric_test_support as _diel_sup
import step_freq_ccr_test_support as _step_sup
import test_ccr_dead_bus_shutdown as _dead_bus

H1_REL = "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"
K2400_REL = "pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py"

KEITHLEY_5 = (
    "pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py",
    "pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py",
    "pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py",
    "pica/keithley/k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py",
    "pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
)

DIEL_TSCAN_2 = (
    "pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py",
)

STEP_SCAN_2 = (
    "pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py",
    "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py",
)

ALL_10_HEATING = (H1_REL,) + KEITHLEY_5 + DIEL_TSCAN_2 + STEP_SCAN_2
DYNAMIC_RATE_8 = (H1_REL,) + KEITHLEY_5 + DIEL_TSCAN_2


class _PopupRecorder:
    def __init__(self, sink):
        self._sink = sink

    def showerror(self, *a, **kw):
        self._sink.append(("error", a, kw))

    def showwarning(self, *a, **kw):
        self._sink.append(("warn", a, kw))

    def showinfo(self, *a, **kw):
        self._sink.append(("info", a, kw))

    def askyesno(self, *a, **kw):
        self._sink.append(("askyesno", a, kw))
        return False


def _apply_lab_outmode_rule(outmodes, ranges, cmd):
    """Lab LS350 rule: assigning input A-D to one output clears the other."""
    head, _, args = cmd.partition(" ")
    if head != "OUTMODE":
        return
    parts = [p.strip() for p in args.split(",")]
    if len(parts) < 4:
        return
    out = int(parts[0])
    mode, inp, pwrup = int(parts[1]), int(parts[2]), int(parts[3])
    if out in (1, 2) and inp > 0:
        other = 2 if out == 1 else 1
        om_o = [p.strip() for p in outmodes[other].split(",")]
        if len(om_o) == 3 and int(om_o[1]) == inp:
            outmodes[other] = f"{om_o[0]},0,{om_o[2]}"
            ranges[other] = 0
    if out in (1, 2):
        outmodes[out] = f"{mode},{inp},{pwrup}"


class LabLS350Sim:
    """Simulated LS350 using real bench reply texts (section 0) and lab rules."""

    def __init__(self, t_seq=None, htrset1="1,2,+0.100,1\r\n", tlimit_a=315):
        self.t_seq = list(t_seq) if t_seq is not None else [10.0, 10.5, 11.0]
        self.t_idx = 0
        self.writes = []
        self.queries = []
        self.outmodes = {1: "0,0,0", 2: "0,0,0", 3: "0,0,0", 4: "0,0,0"}
        self.ranges = {1: 0, 2: 0}
        self.setp = {1: 10.0, 2: 10.0}
        self.ramp = {1: (0, 0.0), 2: (0, 0.0)}
        self.pid = {1: (30.0, 10.0, 0.0), 2: (10.0, 2.0, 0.0)}
        self.mout = {1: 0.0, 2: 0.0}
        self.htr = {1: 10.0, 2: 0.0}
        self.htrset1 = htrset1
        self.tlimit = {"A": int(tlimit_a), "B": 0, "C": 0, "D": 0}
        self.rdgst = "000\r\n"
        self.timeout = 5000
        self.read_termination = "\n"
        self.write_termination = "\n"

    def _cur_t(self):
        if self.t_idx < len(self.t_seq):
            return self.t_seq[self.t_idx]
        return self.t_seq[-1]

    def advance_t(self):
        if self.t_idx + 1 < len(self.t_seq):
            self.t_idx += 1

    def write(self, cmd):
        self.writes.append(cmd)
        head, _, args = cmd.partition(" ")
        parts = [p.strip() for p in args.split(",")] if args else []
        if head == "OUTMODE" and len(parts) >= 4:
            _apply_lab_outmode_rule(self.outmodes, self.ranges, cmd)
        elif head == "RANGE" and len(parts) == 2:
            self.ranges[int(parts[0])] = int(parts[1])
        elif head == "SETP" and len(parts) == 2:
            out = int(parts[0])
            val = float(parts[1])
            # When ramp is OFF, setpoint jumps directly to val; when ON, it ramps
            # from the current setpoint (so SETP? stays at the current setpoint
            # until time advances, matching the real Model 350).
            if self.ramp[out][0] == 0:
                self.setp[out] = val
        elif head == "RAMP" and len(parts) == 3:
            self.ramp[int(parts[0])] = (int(parts[1]), float(parts[2]))
        elif head == "PID" and len(parts) == 4:
            self.pid[int(parts[0])] = (float(parts[1]), float(parts[2]), float(parts[3]))
        elif head == "MOUT" and len(parts) == 2:
            self.mout[int(parts[0])] = float(parts[1])
        elif head == "TLIMIT" and len(parts) == 2:
            self.tlimit[parts[0].upper()] = int(float(parts[1]))

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return "LSCI,MODEL350,LSA2503,1.7\r\n"
        if cmd.startswith("INTYPE?"):
            return "3,1,0,1,1,1\r\n"
        if cmd.startswith("RDGST?"):
            return self.rdgst
        if cmd.startswith("KRDG?"):
            return f"{self._cur_t():+08.3f}\r\n"
        if cmd == "HTRSET? 1":
            return self.htrset1
        if cmd == "HTRSET? 2":
            return "1,0,+1.732,1\r\n"
        if cmd.startswith("OUTMODE? "):
            n = int(cmd.split()[1])
            return f"{self.outmodes[n]}\r\n"
        if cmd.startswith("RANGE? "):
            n = int(cmd.split()[1])
            return f"{self.ranges[n]}\r\n"
        if cmd.startswith("SETP? "):
            n = int(cmd.split()[1])
            return f"{self.setp[n]:+08.3f}\r\n"
        if cmd.startswith("RAMP? "):
            n = int(cmd.split()[1])
            on, rt = self.ramp[n]
            return f"{on},{rt:+06.3f}\r\n"
        if cmd.startswith("HTR? "):
            n = int(cmd.split()[1])
            return f"{self.htr[n]:+06.1f}\r\n"
        if cmd.startswith("MOUT? "):
            n = int(cmd.split()[1])
            return f"{self.mout[n]:+07.2f}\r\n"
        if cmd.startswith("PID? "):
            n = int(cmd.split()[1])
            p, i, d = self.pid[n]
            return f"{p:+07.1f},{i:+07.1f},{d:+06.1f}\r\n"
        if cmd.startswith("HTRST? "):
            return "0\r\n"
        if cmd.startswith("TLIMIT? "):
            ch = cmd.split()[1].upper()
            return f"+{self.tlimit[ch]:04d}\r\n"
        if cmd.startswith("INCRV?"):
            return "21\r\n"
        if cmd.startswith("CRVHDR?"):
            return "CX-1050,X00000,3,+325.000,1\r\n"
        return "0\r\n"

    def clear(self):
        pass

    def close(self):
        pass


class _SimpleRM:
    def __init__(self, dev):
        self._dev = dev

    def open_resource(self, addr):
        return self._dev


# ----------------------------------------------------------------- Stage 6b

def test_stage6b_power_table_interpolation_and_warning_helper():
    mod = sup.load_with_fake_tk(H1_REL)
    # Exact table entries
    assert mod.ccr_estimated_power_need_w(50.0) == pytest.approx(23.0)
    assert mod.ccr_estimated_power_need_w(70.0) == pytest.approx(29.0)
    assert mod.ccr_estimated_power_need_w(100.0) == pytest.approx(37.0)
    assert mod.ccr_estimated_power_need_w(150.0) == pytest.approx(48.0)
    assert mod.ccr_estimated_power_need_w(200.0) == pytest.approx(53.0)
    assert mod.ccr_estimated_power_need_w(300.0) == pytest.approx(59.0)
    # Linear between points
    assert mod.ccr_estimated_power_need_w(60.0) == pytest.approx(26.0)
    assert mod.ccr_estimated_power_need_w(175.0) == pytest.approx(50.5)
    # Above 300 K uses 300 K value
    assert mod.ccr_estimated_power_need_w(310.0) == pytest.approx(59.0)
    assert mod.ccr_estimated_power_need_w(350.0) == pytest.approx(59.0)
    # Below 50 K -> no warning
    assert mod.out1_low_power_warning(25.0, 49.9) is None
    assert mod.out1_low_power_warning(12.5, 40.0) is None
    # Sufficient power -> no warning
    assert mod.out1_low_power_warning(75.0, 310.0) is None
    assert mod.out1_low_power_warning(59.0, 310.0) is None
    assert mod.out1_low_power_warning(25.0, 50.0) is None
    # Insufficient power: 25 W (1 A) at 300 K -> crosses between 50 K (23 W) and 70 K (29 W) at 56.7 K -> 60 K
    w25 = mod.out1_low_power_warning(25.0, 300.0)
    assert w25 is not None
    assert "Out 1 gives at most 25 W." in w25
    assert "near 60 K" in w25
    assert "estimate" in w25.lower()
    # 50 W (1.414 A) at 300 K -> crosses between 150 K (48 W) and 200 K (53 W) at 170 K
    w50 = mod.out1_low_power_warning(50.0, 300.0)
    assert w50 is not None
    assert "Out 1 gives at most 50 W." in w50
    assert "near 170 K" in w50
    assert "estimate" in w50.lower()
    # Below 23 W (e.g. 12.5 W at 0.707 A)
    w12 = mod.out1_low_power_warning(12.5, 100.0)
    assert w12 is not None
    assert "12.5 W" in w12 and "50 K" in w12 and "estimate" in w12.lower()


def _run_6b_start(rel, tmp_path, monkeypatch, htrset1="1,2,+0.100,1\r\n", target=300.0):
    """Start any of the 10 heating programs with a given HTRSET? 1 and target."""
    popups = []
    if rel == H1_REL:
        mod, g, _root = sup.build_gui(rel, "CCRTempControlGUI")
        monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
        sim = LabLS350Sim(t_seq=[10.0, 10.5], htrset1=htrset1, tlimit_a=315)
        g.save_dir = str(tmp_path)
        g.use_ls340_var.set(False)
        g.entries["target"].delete(0, "end")
        g.entries["target"].insert(0, str(target))
        g.entries["max_temp"].delete(0, "end")
        g.entries["max_temp"].insert(0, "315")
        g.ls350.rm = _SimpleRM(sim)
        g.ls350._sleep = lambda s: None
        g.logs, g.status = [], []
        g.log = g.logs.append
        g._set_status = lambda text, color=None: g.status.append(text)
        g._schedule_poll = lambda ms: None
        g.ls350.connect("GPIB0::12::INSTR")
        g.start_ramp()
        started = g.is_running
        if started:
            g.stop_ramp()
        return started, list(sim.writes), g.logs, g.status, popups

    if rel in KEITHLEY_5:
        real_ls350 = _dead_bus.ls350_device
        real_write = _dead_bus.Session.write
        outmodes = {1: "0,0,0", 2: "0,0,0"}
        ranges = {1: 0, 2: 0}

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": htrset1,
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "OUTMODE? 3": "0,0,0\r\n",
                "OUTMODE? 4": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "TLIMIT? A": "+0315\r\n",
                "TLIMIT? B": "+0000\r\n",
                "TLIMIT? C": "+0000\r\n",
                "TLIMIT? D": "+0000\r\n",
                "INCRV? A": "21\r\n",
                "CRVHDR? 21": "CX-1050,X00000,3,+325.000,1\r\n",
            })
            return dev

        def write(self, cmd):
            real_write(self, cmd)
            if self.addr == _dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    _apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"

        with monkeypatch.context() as mp:
            mp.setattr(_dead_bus, "ls350_device", ls350_dev)
            mp.setattr(_dead_bus.Session, "write", write)
            r = _dead_bus.run_worker(
                rel, mp, tmp_path, (), after=1,
                tlimit=True, cutoff=315.0, target_t=target,
                temps=lambda n: 10.0 + 0.5 * n,
            )
        logs = [str(p) for k, p in r.msgs if k == "log"]
        statuses = [str(p[0]) for k, p in r.msgs if k == "status"]
        errors = [str(p) for k, p in r.msgs if k == "error"]
        return (not errors), list(r.ls350.log), logs, statuses, popups

    # Dielectric T-Scan or Step-Frequency-Scan
    mod = _diel_sup.load(rel)
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    is_step = rel in STEP_SCAN_2
    gui_ref = []

    class Diel6BLS350(_step_sup.FollowLS350 if is_step else _diel_sup.FakeLS350):
        def __init__(self):
            if is_step:
                super().__init__(t0=10.0, step=5.0)
            else:
                super().__init__(t0=10.0, goal=target, step=5.0)
            self._polls = 0
            self.state.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": htrset1,
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "OUTMODE? 3": "0,0,0\r\n",
                "OUTMODE? 4": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "TLIMIT? A": "+0315\r\n",
                "TLIMIT? B": "+0000\r\n",
                "TLIMIT? C": "+0000\r\n",
                "TLIMIT? D": "+0000\r\n",
                "INCRV? A": "21\r\n",
                "CRVHDR? 21": "CX-1050,X00000,3,+325.000,1\r\n",
            })

        def query(self, cmd):
            if cmd.startswith("KRDG?"):
                self._polls += 1
                if self._polls >= 6 and gui_ref:
                    gui_ref[0].stop_event.set()
            return super().query(cmd)

    ls350 = Diel6BLS350()
    ls340 = _diel_sup.FakeLS340()
    if is_step:
        cfg = _step_sup.step_cfg(
            mod, (1000.0,), [target], str(tmp_path), soak=0.2, poll=0.01,
            cutoff=315.0, tlimit=True,
        )
        msgs, _g, _fake = _step_sup.run_step(
            mod, ls350, ls340, cfg, before=lambda g: gui_ref.append(g)
        )
    else:
        cfg = _diel_sup.heating_cfg(
            mod, (1000.0,), target=target, folder=str(tmp_path), rate=1.0,
            dwell=0.05, delay=0.01, cutoff=315.0, tlimit=True,
        )
        fake = _diel_sup.fake_adapter_class(mod)
        g = _diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
        gui_ref.append(g)
        try:
            msgs = _diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
    logs = [str(p) for k, p in msgs if k == "log"]
    statuses = [str(p[0]) for k, p in msgs if k == "status"]
    errors = [str(p) for k, p in msgs if k == "error"]
    return (not errors), list(ls350.writes), logs, statuses, popups


@pytest.mark.parametrize("rel", ALL_10_HEATING, ids=lambda r: os.path.basename(r)[:-7])
def test_stage6b_low_power_warning_all_10_heating(rel, tmp_path, monkeypatch):
    """6b warns in log & status at Start when read-back Out 1 power < need at target,
    never blocks or changes settings; silent when target < 50 K or power >= need."""
    # 1) 1 A (25 W) to 300 K -> warns (~60 K estimate), run starts normally, no HTRSET write
    d1 = tmp_path / "low_25w"
    d1.mkdir()
    started, writes, logs, statuses, popups = _run_6b_start(
        rel, d1, monkeypatch, htrset1="1,2,+0.100,1\r\n", target=300.0
    )
    assert started is True, (rel, logs)
    assert popups == [], (rel, popups)
    assert not any(w.startswith("HTRSET ") for w in writes), (rel, writes)
    assert any("Out 1 gives at most 25 W." in m and "near 60 K" in m and "estimate" in m for m in logs), (rel, logs)
    assert any("Out 1 gives at most 25 W." in s and "near 60 K" in s for s in statuses), (rel, statuses)

    # 2) Target 45 K (< 50 K) -> no low-power warning
    d2 = tmp_path / "below_50k"
    d2.mkdir()
    started2, _w2, logs2, statuses2, _p2 = _run_6b_start(
        rel, d2, monkeypatch, htrset1="1,2,+0.100,1\r\n", target=45.0
    )
    assert started2 is True, (rel, logs2)
    assert not any("Out 1 gives at most" in m for m in logs2), (rel, logs2)
    assert not any("Out 1 gives at most" in s for s in statuses2), (rel, statuses2)

    # 3) 1.732 A (75 W, code 4) to 300 K -> 75 W >= 59 W -> no low-power warning
    d3 = tmp_path / "full_75w"
    d3.mkdir()
    started3, _w3, logs3, statuses3, _p3 = _run_6b_start(
        rel, d3, monkeypatch, htrset1="1,4,+0.100,1\r\n", target=300.0
    )
    assert started3 is True, (rel, logs3)
    assert not any("Out 1 gives at most" in m for m in logs3), (rel, logs3)
    assert not any("Out 1 gives at most" in s for s in statuses3), (rel, statuses3)


def test_stage6b_no_warning_when_ls340_heats(tmp_path, monkeypatch):
    """H1 in LS340 heating mode never emits the LS350 Out 1 low-power warning."""
    mod, g, _root = sup.build_gui(H1_REL, "CCRTempControlGUI")
    popups = []
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))

    class Sim340:
        def __init__(self):
            self.sent = []
            self.rng = 0
            self.cset = "A,1,1,0"
            self.cmode = "1"
            self.timeout = 5000
            self.read_termination = "\n"
            self.write_termination = "\n"

        def write(self, cmd):
            self.sent.append(cmd)
            head, _, args = cmd.partition(" ")
            if head == "RANGE" and args:
                self.rng = int(args.strip().split(",")[-1])
            elif head == "CSET" and args:
                parts = [p.strip() for p in args.split(",")]
                if len(parts) >= 5:
                    self.cset = ",".join(parts[1:5])
            elif head == "CMODE" and args:
                self.cmode = args.strip().split(",")[-1]

        def query(self, cmd):
            if cmd == "*IDN?":
                return "LSCI,MODEL340S,340001,032007\r\n"
            if cmd.startswith("KRDG?"):
                return "+010.000E+0\r\n"
            if cmd.startswith("RDGST?"):
                return "000\r\n"
            if cmd.startswith("INTYPE?"):
                return "1,1,0,0,1\r\n"
            if cmd.startswith("CLIMIT?"):
                return "+350.0,+10.0,+10.0,+010.0,5\r\n"
            if cmd.startswith("CSET?"):
                return f"{self.cset}\r\n"
            if cmd.startswith("CMODE?"):
                return f"{self.cmode}\r\n"
            if cmd.startswith("HTRST?"):
                return "00\r\n"
            if cmd.startswith("RANGE?"):
                return f"{self.rng}\r\n"
            if cmd.startswith("SETP?"):
                return "+010.000\r\n"
            if cmd.startswith("HTR?"):
                return "+000.0\r\n"
            return "0\r\n"

        def clear(self):
            pass

        def close(self):
            pass

    sim340 = Sim340()
    g.save_dir = str(tmp_path)
    g.ctrl_mode_var.set(mod.CTRL_340)
    g._on_ctrl_mode_changed()
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, "300")
    g.ls350.rm = g.ls340.rm = _SimpleRM(sim340)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.ls350.connect("GPIB0::19::INSTR")
    g.start_ramp()
    assert g.is_running, g.logs
    assert popups == []
    assert not any("Out 1 gives at most" in m for m in g.logs), g.logs
    assert not any("Out 1 gives at most" in s for s in g.status), g.status
    g.stop_ramp()


# ----------------------------------------------------------------- Stage 6c

def test_stage6c_dynamic_rate_helper_and_hysteresis():
    mod = sup.load_with_fake_tk(H1_REL)
    caps, default = mod.parse_rate_table("50:1, 65:0.5, else:0.25")
    # Below 50 K: band 0 -> min(asked, 1.0)
    r, b = mod.dynamic_rate_for(2.0, 20.0, caps, default)
    assert (r, b) == (1.0, 0)
    # Asked rate smaller than table rate wins
    r_ask, b_ask = mod.dynamic_rate_for(0.4, 20.0, caps, default)
    assert (r_ask, b_ask) == (0.4, 0)
    # Noise across 50.0 K within 0.5 K hysteresis stays in band 0
    for t_noise in (49.8, 50.0, 50.2, 50.49):
        r, b = mod.dynamic_rate_for(2.0, t_noise, caps, default, cur_idx=b)
        assert (r, b) == (1.0, 0), t_noise
    # Crossing 50.5 K switches to band 1 (0.5 K/min)
    r, b = mod.dynamic_rate_for(2.0, 50.5, caps, default, cur_idx=b)
    assert (r, b) == (0.5, 1)
    # Noise dropping back to 49.51 K stays in band 1 (no chatter)
    for t_noise in (50.4, 50.0, 49.6, 49.51):
        r, b = mod.dynamic_rate_for(2.0, t_noise, caps, default, cur_idx=b)
        assert (r, b) == (0.5, 1), t_noise
    # Crossing down to 49.5 K returns to band 0
    r, b = mod.dynamic_rate_for(2.0, 49.5, caps, default, cur_idx=b)
    assert (r, b) == (1.0, 0)
    # Non-finite temperature keeps current band
    assert mod.select_rate_band(math.nan, caps, cur_idx=1) == 1
    # Rising through second bound 65.5 K -> band 2 (0.25 K/min)
    r, b = mod.dynamic_rate_for(2.0, 51.0, caps, default, cur_idx=0)
    assert (r, b) == (0.5, 1)
    r, b = mod.dynamic_rate_for(2.0, 65.49, caps, default, cur_idx=b)
    assert (r, b) == (0.5, 1)
    r, b = mod.dynamic_rate_for(2.0, 65.5, caps, default, cur_idx=b)
    assert (r, b) == (0.25, 2)


def test_stage6c_gui_defaults_locking_step_exclusion_and_ls340(tmp_path, monkeypatch):
    """6c tick box is OFF by default in the 8 programs, absent in the 2 step scans,
    enables rate_table_entry when ticked, locks during a run, and is greyed/ignored on LS340."""
    rel_to_cls = dict(sup.CCR_MODULES)
    for rel in DYNAMIC_RATE_8:
        mod, g, root = sup.build_gui(rel, rel_to_cls[rel])
        assert hasattr(g, "dynamic_rate_cb"), rel
        assert g.dynamic_rate_var.get() is False, rel
        assert g.dynamic_rate_cb.cget("text") == "Change the ramp rate with temperature", rel
        # With both boxes OFF, rate_table_entry is disabled
        assert mod.api_is_disabled(g.rate_table_entry), rel
        # Parameter API discovers the new box and --check writes nothing
        fields = {f["name"]: f for f in mod.api_discover_fields(root, g)}
        assert "Change the ramp rate with temperature" in fields, rel
        # Ticking the 6c box enables rate_table_entry even with rate_cap OFF
        g.dynamic_rate_var.set(True)
        g._refresh_states()
        assert not mod.api_is_disabled(g.rate_table_entry), rel
        # Locked during a run
        g.is_running = True
        g._refresh_states()
        assert mod.api_is_disabled(g.dynamic_rate_cb), rel
        assert mod.api_is_disabled(g.rate_table_entry), rel
        g.is_running = False
        g._refresh_states()
        assert not mod.api_is_disabled(g.dynamic_rate_cb), rel

    for rel in STEP_SCAN_2:
        mod, g, root = sup.build_gui(rel, rel_to_cls[rel])
        assert not hasattr(g, "dynamic_rate_cb"), rel
        assert not hasattr(g, "dynamic_rate_var"), rel
        fields = {f["name"]: f for f in mod.api_discover_fields(root, g)}
        assert "Change the ramp rate with temperature" not in fields, rel

    # H1 in LS340 mode: box is greyed out and ignored with a log line if ticked
    mod, g, _root = sup.build_gui(H1_REL, "CCRTempControlGUI")
    popups = []
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    g.dynamic_rate_var.set(True)
    g.ctrl_mode_var.set(mod.CTRL_340)
    g._on_ctrl_mode_changed()
    assert mod.api_is_disabled(g.dynamic_rate_cb)
    assert mod.api_is_disabled(g.rate_table_entry)

    class Sim340:
        def __init__(self):
            self.sent = []
            self.rng = 0
            self.cset = "A,1,1,0"
            self.cmode = "1"
            self.timeout = 5000
            self.read_termination = "\n"
            self.write_termination = "\n"

        def write(self, cmd):
            self.sent.append(cmd)
            head, _, args = cmd.partition(" ")
            if head == "RANGE" and args:
                self.rng = int(args.strip().split(",")[-1])
            elif head == "CSET" and args:
                parts = [p.strip() for p in args.split(",")]
                if len(parts) >= 5:
                    self.cset = ",".join(parts[1:5])
            elif head == "CMODE" and args:
                self.cmode = args.strip().split(",")[-1]

        def query(self, cmd):
            if cmd == "*IDN?":
                return "LSCI,MODEL340S,340001,032007\r\n"
            if cmd.startswith("KRDG?"):
                return "+010.000E+0\r\n"
            if cmd.startswith("RDGST?"):
                return "000\r\n"
            if cmd.startswith("INTYPE?"):
                return "1,1,0,0,1\r\n"
            if cmd.startswith("CLIMIT?"):
                return "+350.0,+10.0,+10.0,+010.0,5\r\n"
            if cmd.startswith("CSET?"):
                return f"{self.cset}\r\n"
            if cmd.startswith("CMODE?"):
                return f"{self.cmode}\r\n"
            if cmd.startswith("HTRST?"):
                return "00\r\n"
            if cmd.startswith("RANGE?"):
                return f"{self.rng}\r\n"
            if cmd.startswith("SETP?"):
                return "+010.000\r\n"
            if cmd.startswith("HTR?"):
                return "+000.0\r\n"
            return "0\r\n"

        def clear(self):
            pass

        def close(self):
            pass

    sim340 = Sim340()
    g.save_dir = str(tmp_path)
    g.ls350.rm = g.ls340.rm = _SimpleRM(sim340)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.ls350.connect("GPIB0::19::INSTR")
    g.start_ramp()
    assert g.is_running, g.logs
    assert g._dyn_rate["enabled"] is False
    assert any("LS350 only; ignored in LS340 mode" in m for m in g.logs), g.logs
    g.stop_ramp()


def _make_h1_for_6c(tmp_path, monkeypatch, sim, *, dynamic_rate=True, rate="1.0",
                    rate_table="30:0.4, 50:0.8, else:1.2", target="120",
                    lag_guard=False, hold=False, preset=None):
    mod, g, _root = sup.build_gui(H1_REL, "CCRTempControlGUI")
    popups = []
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    g.save_dir = str(tmp_path)
    g.use_ls340_var.set(False)
    if preset is not None:
        g.preset_var.set(preset)
        g._on_preset_selected()
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, str(target))
    g.entries["rate"].delete(0, "end")
    g.entries["rate"].insert(0, str(rate))
    g.entries["max_temp"].delete(0, "end")
    g.entries["max_temp"].insert(0, "315")
    g.rate_table_entry.config(state="normal")
    g.rate_table_entry.delete(0, "end")
    g.rate_table_entry.insert(0, rate_table)
    g.rate_cap_var.set(False)
    g.dynamic_rate_var.set(dynamic_rate)
    g.lag_guard_var.set(lag_guard)
    g.hold_var.set(hold)
    g.ls350.rm = _SimpleRM(sim)
    g.ls350._sleep = lambda s: None
    g.logs, g.status = [], []
    g.log = g.logs.append
    g._set_status = lambda text, color=None: g.status.append(text)
    g._schedule_poll = lambda ms: None
    g.ls350.connect("GPIB0::12::INSTR")
    return mod, g, popups


def test_stage6c_h1_two_bounds_no_sp_jump_hysteresis_and_box_off_identical(tmp_path, monkeypatch):
    """H1 ramps across two bounds (30 K and 50 K):
    - starts at min(1.0, 0.4) = 0.4, switches to 0.8 at 30.5 K, to 1.0 (min(1.0, 1.2)) at 50.5 K
    - each switch starts from the live SETP? value (no setpoint jump)
    - noise around 30 K does not chatter
    - with box OFF, commands are byte-identical to a fixed-rate run (no mid-run RAMP writes)."""
    # 1) Dynamic rate ON across two bounds with noise at bound 1 (start at 20 K inside zone 3)
    sim_on = LabLS350Sim(t_seq=[20.0], tlimit_a=315)
    d_on = tmp_path / "on"
    d_on.mkdir()
    _mod, g, popups = _make_h1_for_6c(
        d_on, monkeypatch, sim_on, dynamic_rate=True, rate="1.0",
        rate_table="30:0.4, 50:0.8, else:1.2", target="120",
    )
    g.start_ramp()
    assert g.is_running and popups == []
    assert g.params["rate"] == pytest.approx(0.4)
    assert "RAMP 1,1,0.4" in sim_on.writes
    start_len = len(sim_on.writes)

    # Tick at T=30.3 (within 0.5 K hysteresis): no rate change
    sim_on.t_seq = [30.3]
    sim_on.setp[1] = 31.125
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(0.4)
    assert sim_on.writes[start_len:] == []

    # Tick at T=30.6 (>= 30.5): switches to 0.8 starting from SETP?=31.456
    sim_on.t_seq = [30.6]
    sim_on.setp[1] = 31.456
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(0.8)
    w_first = sim_on.writes[start_len:]
    assert w_first == ["RAMP 1,0,0", "SETP 1,31.456", "RAMP 1,1,0.8", "SETP 1,120.000"], w_first
    assert sim_on.ranges == {1: 5, 2: 0}

    # Noise around 30 K (30.2, 29.7, 30.4): stays at 0.8, zero new writes
    after_first = len(sim_on.writes)
    for t_noise in (30.2, 29.7, 30.4):
        sim_on.t_seq = [t_noise]
        g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(0.8)
    assert sim_on.writes[after_first:] == []

    # Tick at T=50.6 (>= 50.5): table gives 1.2, min(asked=1.0, 1.2) = 1.0, starting from SETP?=52.345
    sim_on.t_seq = [50.6]
    sim_on.setp[1] = 52.345
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(1.0)
    w_second = sim_on.writes[after_first:]
    assert w_second == ["RAMP 1,0,0", "SETP 1,52.345", "RAMP 1,1,1", "SETP 1,120.000"], w_second
    g.stop_ramp()

    # 2) Box OFF: record two runs with same T profile -> byte-identical commands and zero mid-run RAMP writes
    runs = []
    for tag in ("off_a", "off_b"):
        sim_off = LabLS350Sim(t_seq=[20.0], tlimit_a=315)
        d = tmp_path / tag
        d.mkdir()
        _m, go, _p = _make_h1_for_6c(
            d, monkeypatch, sim_off, dynamic_rate=False, rate="1.0",
            rate_table="30:0.4, 50:0.8, else:1.2", target="120",
        )
        go.start_ramp()
        n0 = len(sim_off.writes)
        for t_val, sp_val in ((30.3, 31.125), (30.6, 31.456), (50.6, 52.345)):
            sim_off.t_seq = [t_val]
            sim_off.setp[1] = sp_val
            go._monitoring_tick()
        assert sim_off.writes[n0:] == []
        go.stop_ramp()
        runs.append(list(sim_off.writes))
    assert runs[0] == runs[1]
    assert [w for w in runs[0] if w.startswith("RAMP 1,1,")] == ["RAMP 1,1,1"]


def test_stage6c_h1_bad_readings_and_guards_and_retry(tmp_path, monkeypatch):
    """H1 skips rate change on bad T, bad SETP?, failed write, lag pause, hold,
    and unfinished heater change, retrying cleanly on the next valid reading."""
    sim = LabLS350Sim(t_seq=[20.0], tlimit_a=315)
    _mod, g, _pop = _make_h1_for_6c(
        tmp_path, monkeypatch, sim, dynamic_rate=True, rate="1.0",
        rate_table="50:1, 65:0.5, else:0.5", target="120", lag_guard=True, hold=True,
    )
    g.start_ramp()
    assert g.params["rate"] == pytest.approx(1.0)
    n0 = len(sim.writes)

    # 1) Bad T (RDGST != 000): no rate change
    sim.t_seq = [55.0]
    sim.rdgst = "016\r\n"
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(1.0)
    assert sim.writes[n0:] == []
    sim.rdgst = "000\r\n"

    # 2) Lag guard paused: no rate change while paused
    g.lag_watchdog.paused = True
    sim.t_seq = [55.0]
    sim.setp[1] = 66.0  # |SP-T| = 11 > 5 -> stays paused
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(1.0)
    assert sim.writes[n0:] == []
    g.lag_watchdog.paused = False

    # 3) Unfinished heater change (_switch set): no rate change
    g._switch = {"action": "zone", "zone_idx": 1, "zones": g.zones, "rng": {1: 5, 2: 0}}
    orig_exec = g._execute_handover_action
    g._execute_handover_action = lambda *a, **k: "zone_not_finished"
    sim.t_seq = [55.0]
    sim.setp[1] = 56.0
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(1.0)
    assert sim.writes[n0:] == []
    g._switch = None
    g._execute_handover_action = orig_exec

    # 4) Bad SETP? reply (e.g. stray *IDN? text): changes nothing, zero writes
    orig_query = sim.query
    setp_calls = [0]

    def bad_setp_query(cmd):
        if cmd == "SETP? 1":
            setp_calls[0] += 1
            if setp_calls[0] == 2:  # 1st is tick's sp read, 2nd is inside _apply_ramp_rate_change
                return "LSCI,MODEL350,LSA2503,1.7\r\n"
        return orig_query(cmd)

    sim.query = bad_setp_query
    sim.t_seq = [55.0]
    sim.setp[1] = 56.5
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(1.0)
    assert sim.writes[n0:] == []
    assert any("ramp rate change to 0.5 K/min not sent" in m for m in g.logs)
    sim.query = orig_query

    # 5) Next reading succeeds -> applies 0.5 from SETP?=56.5
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(0.5)
    assert sim.writes[n0:] == ["RAMP 1,0,0", "SETP 1,56.500", "RAMP 1,1,0.5", "SETP 1,120.000"]

    # 6) In hold (reached=True): crossing a bound sends nothing
    g.reached = True
    n1 = len(sim.writes)
    sim.t_seq = [40.0]
    sim.setp[1] = 120.0
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(0.5)
    assert sim.writes[n1:] == []
    g.stop_ramp()


def test_stage6c_h1_new_rate_used_by_lag_guard_handover_zone_and_reconnect(tmp_path, monkeypatch):
    """After a dynamic rate change:
    1) LagWatchdog threshold follows NEW rate (no false alarm when rate rises; resumes at NEW rate)
    2) Handover (Out 2 -> Out 1) uses NEW rate and turns Out 2 OFF first
    3) Reconnect keeps NEW rate and subsequent resume uses NEW rate."""
    # Part A: LagWatchdog threshold follows NEW rate (0.5 -> 2.0 K/min, lag 14 K must NOT false-alarm!)
    sim_lag = LabLS350Sim(t_seq=[10.0], tlimit_a=315)
    d_lag = tmp_path / "lag"
    d_lag.mkdir()
    _mod, g, _p = _make_h1_for_6c(
        d_lag, monkeypatch, sim_lag, dynamic_rate=True, rate="2.0",
        rate_table="30:0.5, else:2.0", target="120", lag_guard=True,
    )
    g.start_ramp()
    assert g.params["rate"] == pytest.approx(0.5)
    # Cross 30.5 K -> rate becomes 2.0 K/min (LagWatchdog threshold rises from 5 K to 20 K)
    sim_lag.t_seq = [31.0]
    sim_lag.setp[1] = 32.0
    g._monitoring_tick()
    assert g.params["rate"] == pytest.approx(2.0)
    # Now lag is 14 K (40 vs 54): above old 5 K threshold, below new 20 K threshold -> MUST NOT pause!
    sim_lag.t_seq = [40.0]
    sim_lag.setp[1] = 54.0
    g._monitoring_tick()
    assert g.lag_watchdog.paused is False
    # Lag 25 K (> 20 K) pauses; then lag 8 K (<= 10 K) resumes at NEW rate 2.0 (never 0.5!)
    sim_lag.t_seq = [40.0]
    sim_lag.setp[1] = 65.0
    g._monitoring_tick()
    assert g.lag_watchdog.paused is True
    n_before_resume = len(sim_lag.writes)
    # Simulate link drop + reconnect while paused (keeps NEW rate 2.0)
    g.ls350_misses = 2
    sim_lag.t_seq = [60.0]
    sim_lag.setp[1] = 65.0
    g._monitoring_tick()
    assert g.ls350_misses == 0
    assert g.lag_watchdog.paused is False
    assert g.params["rate"] == pytest.approx(2.0)
    assert "RAMP 1,1,2" in sim_lag.writes[n_before_resume:], sim_lag.writes[n_before_resume:]
    assert "RAMP 1,1,0.5" not in sim_lag.writes[n_before_resume:]
    g.stop_ramp()

    # Part B: Handover (Out 2 -> Out 1) after rate change uses NEW rate & never two heaters on
    sim_ho = LabLS350Sim(t_seq=[4.0], tlimit_a=315)
    d_ho = tmp_path / "handover"
    d_ho.mkdir()
    _m2, g2, _p2 = _make_h1_for_6c(
        d_ho, monkeypatch, sim_ho, dynamic_rate=True, rate="1.0",
        rate_table="5:0.3, else:0.7", target="100",
        preset="CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)",
    )
    g2.start_ramp()
    assert g2.handover_state.active_output == 2
    assert g2.params["rate"] == pytest.approx(0.3)
    # Cross 5.5 K on Out 2 -> dynamic rate changes to 0.7 K/min
    sim_ho.t_seq = [5.6]
    sim_ho.setp[2] = 5.7
    g2._monitoring_tick()
    assert g2.params["rate"] == pytest.approx(0.7)
    assert sim_ho.ranges == {1: 0, 2: 5}
    # Now cross 6.1 K -> handover Out 2 -> Out 1 must use NEW rate 0.7 and turn Out 2 OFF first
    n_ho = len(sim_ho.writes)
    sim_ho.t_seq = [6.2]
    sim_ho.setp[2] = 6.3
    g2._monitoring_tick()
    ho_writes = sim_ho.writes[n_ho:]
    assert g2.handover_state.active_output == 1
    assert sim_ho.ranges == {1: 4, 2: 0}
    assert ho_writes.index("RANGE 2,0") < ho_writes.index("RANGE 1,4"), ho_writes
    assert "RAMP 1,1,0.7" in ho_writes, ho_writes
    assert "RAMP 1,1,0.3" not in ho_writes, ho_writes
    g2.stop_ramp()


def _run_6c_h7(rel, tmp_path, monkeypatch, *, dynamic_rate=True,
               rate=1.0, rate_table="30:0.4, 50:0.8, else:1.2", target=120.0,
               lag_guard=False, fail_setp_once=False,
               t_profile=(10.0, 30.3, 30.6, 30.2, 50.6, 51.0)):
    """Run any of the 7 non-H1 dynamic-rate programs (5 Keithley + 2 dielectric T-scans)."""
    popups = []
    if rel in KEITHLEY_5:
        real_ls350 = _dead_bus.ls350_device
        real_write = _dead_bus.Session.write
        real_query = _dead_bus.Session.query
        outmodes = {1: "0,0,0", 2: "0,0,0"}
        ranges = {1: 0, 2: 0}
        setp = {1: 10.0, 2: 10.0}
        ramp_state = {1: (0, 0.0), 2: (0, 0.0)}
        krdg_count = [0]
        bad_setp_left = [1 if fail_setp_once else 0]
        setp_at_hi = [0]
        last_t = [t_profile[0]]

        def cur_t():
            # First two KRDG? calls are Start (t0, t_fresh); then 2 per loop point (t_before, t_after)
            idx = max(0, (krdg_count[0] - 2) // 2)
            return t_profile[min(idx, len(t_profile) - 1)]

        def ls350_dev():
            dev = real_ls350()
            dev.replies.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": "1,4,+0.100,1\r\n",
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "OUTMODE? 3": "0,0,0\r\n",
                "OUTMODE? 4": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "TLIMIT? A": "+0315\r\n",
                "TLIMIT? B": "+0000\r\n",
                "TLIMIT? C": "+0000\r\n",
                "TLIMIT? D": "+0000\r\n",
                "INCRV? A": "21\r\n",
                "CRVHDR? 21": "CX-1050,X00000,3,+325.000,1\r\n",
            })
            return dev

        def write(self, cmd):
            real_write(self, cmd)
            if self.addr == _dead_bus.LS350:
                head, _, args = cmd.partition(" ")
                parts = [p.strip() for p in args.split(",")]
                if head == "OUTMODE" and len(parts) >= 4:
                    _apply_lab_outmode_rule(outmodes, ranges, cmd)
                    for n in (1, 2):
                        self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                        self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
                elif head == "RANGE" and len(parts) == 2:
                    ranges[int(parts[0])] = int(parts[1])
                    self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"
                elif head == "RAMP" and len(parts) == 3:
                    ramp_state[int(parts[0])] = (int(parts[1]), float(parts[2]))
                elif head == "SETP" and len(parts) == 2:
                    out = int(parts[0])
                    if ramp_state[out][0] == 0:
                        setp[out] = float(parts[1])

        def query(self, cmd):
            if self.addr == _dead_bus.LS350:
                if cmd.startswith("KRDG?"):
                    t_val = cur_t()
                    last_t[0] = t_val
                    setp[1] = round(t_val + 1.25, 3)
                    krdg_count[0] += 1
                    self.dev.replies[cmd] = f"{t_val:+08.3f}\r\n"
                    real_query(self, cmd)
                    return f"{t_val:+08.3f}\r\n"
                if cmd == "SETP? 1":
                    if last_t[0] >= 30.5:
                        setp_at_hi[0] += 1
                    if bad_setp_left[0] > 0 and setp_at_hi[0] == 2:
                        bad_setp_left[0] -= 1
                        self.dev.replies[cmd] = "LSCI,MODEL350,LSA2503,1.7\r\n"
                    else:
                        self.dev.replies[cmd] = f"{setp[1]:+08.3f}\r\n"
            return real_query(self, cmd)

        with monkeypatch.context() as mp:
            mp.setattr(_dead_bus, "ls350_device", ls350_dev)
            mp.setattr(_dead_bus.Session, "write", write)
            mp.setattr(_dead_bus.Session, "query", query)
            # _dead_bus stops at read number (after + 12); we want 2 + 2*len(t_profile) reads
            stop_after = max(1, 2 + 2 * len(t_profile) - 12)
            r = _dead_bus.run_worker(
                rel, mp, tmp_path, (), after=stop_after,
                tlimit=True, cutoff=315.0, target_t=target,
                rate=rate, rate_cap=False, dynamic_rate=dynamic_rate,
                rate_table=rate_table, lag_guard=lag_guard,
                temps=lambda n: t_profile[min(max(0, (n - 2) // 2), len(t_profile) - 1)],
            )
        logs = [str(p) for k, p in r.msgs if k == "log"]
        errors = [str(p) for k, p in r.msgs if k == "error"]
        return list(r.ls350.log), logs, errors

    # Dielectric T-Scan (E4980A or AlphaAN)
    mod = _diel_sup.load(rel)
    monkeypatch.setattr(mod, "messagebox", _PopupRecorder(popups))
    gui_ref = []
    krdg_count = [0]
    bad_setp_left = [1 if fail_setp_once else 0]

    class Diel6CLS350(_diel_sup.FakeLS350):
        def __init__(self):
            super().__init__(t0=t_profile[0], goal=target, step=0.0)
            self.ramp_state = {1: (0, 0.0), 2: (0, 0.0)}
            self.cur_sp = {1: t_profile[0], 2: t_profile[0]}
            self.state.update({
                "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
                "HTRSET? 1": "1,4,+0.100,1\r\n",
                "HTRSET? 2": "1,0,+1.732,1\r\n",
                "OUTMODE? 1": "0,0,0\r\n",
                "OUTMODE? 2": "0,0,0\r\n",
                "OUTMODE? 3": "0,0,0\r\n",
                "OUTMODE? 4": "0,0,0\r\n",
                "RANGE? 1": "0\r\n",
                "RANGE? 2": "0\r\n",
                "TLIMIT? A": "+0315\r\n",
                "TLIMIT? B": "+0000\r\n",
                "TLIMIT? C": "+0000\r\n",
                "TLIMIT? D": "+0000\r\n",
                "INCRV? A": "21\r\n",
                "CRVHDR? 21": "CX-1050,X00000,3,+325.000,1\r\n",
            })

        def _cur_t(self):
            # First two KRDG? calls are Start (t0, t_fresh); then 2 per loop point
            idx = max(0, (krdg_count[0] - 2) // 2)
            return t_profile[min(idx, len(t_profile) - 1)]

        def write(self, cmd):
            super().write(cmd)
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "RAMP" and len(parts) == 3:
                self.ramp_state[int(parts[0])] = (int(parts[1]), float(parts[2]))
            elif head == "SETP" and len(parts) == 2:
                out = int(parts[0])
                if self.ramp_state[out][0] == 0:
                    self.cur_sp[out] = float(parts[1])

        def query(self, cmd):
            if cmd.startswith("KRDG?"):
                t_val = self._cur_t()
                self.cur_sp[1] = round(t_val + 1.25, 3)
                krdg_count[0] += 1
                if krdg_count[0] >= 2 + 2 * len(t_profile) and gui_ref:
                    gui_ref[0].stop_event.set()
                return f"{t_val:+08.3f}\r\n"
            if cmd == "SETP? 1":
                if bad_setp_left[0] > 0 and self._cur_t() >= 30.5:
                    bad_setp_left[0] -= 1
                    return "LSCI,MODEL350,LSA2503,1.7\r\n"
                return f"{self.cur_sp[1]:+08.3f}\r\n"
            return super().query(cmd)

    ls350 = Diel6CLS350()
    ls340 = _diel_sup.FakeLS340()
    cfg = _diel_sup.heating_cfg(
        mod, (1000.0,), target=target, folder=str(tmp_path), rate=rate,
        dwell=0.05, delay=0.01, cutoff=315.0, tlimit=True, lag_guard=lag_guard,
    )
    cfg["rate_cap"] = False
    cfg["dynamic_rate"] = dynamic_rate
    cfg["rate_table"] = rate_table
    fake = _diel_sup.fake_adapter_class(mod)
    g = _diel_sup.make_gui(mod, "DielectricCCRHeatingGUI", ls350, ls340, fake)
    gui_ref.append(g)
    try:
        msgs = _diel_sup.run_worker(g, cfg, timeout=60.0)
    finally:
        g._restore()
    logs = [str(p) for k, p in msgs if k == "log"]
    errors = [str(p) for k, p in msgs if k == "error"]
    return list(ls350.writes), logs, errors


@pytest.mark.parametrize("rel", KEITHLEY_5 + DIEL_TSCAN_2, ids=lambda r: os.path.basename(r)[:-7])
def test_stage6c_all_7_workers_two_bounds_no_jump_and_box_off_identical(rel, tmp_path, monkeypatch):
    """All 5 Keithley + 2 dielectric T-scan workers:
    - dynamic_rate=True changes rate across 30 K and 50 K bounds without setpoint jump
    - noise around 30 K (30.6 -> 30.2 -> 30.4) causes only one change to 0.8
    - dynamic_rate=False sends byte-identical commands with zero mid-run RAMP changes."""
    t_prof = (10.0, 30.3, 30.6, 30.2, 30.4, 50.6, 51.0)
    d_on = tmp_path / "on"
    d_on.mkdir()
    writes_on, logs_on, errors_on = _run_6c_h7(
        rel, d_on, monkeypatch, dynamic_rate=True, rate=1.0,
        rate_table="30:0.4, 50:0.8, else:1.2", target=120.0, t_profile=t_prof,
    )
    assert not errors_on, (rel, errors_on, logs_on)
    ramps_on = [w for w in writes_on if w.startswith("RAMP 1,1,")]
    assert ramps_on == ["RAMP 1,1,0.4", "RAMP 1,1,0.8", "RAMP 1,1,1"], (rel, ramps_on, writes_on)
    # Verify setpoint carried from SETP? (T + 1.25 K) before each mid-run rate change
    idx_08 = writes_on.index("RAMP 1,1,0.8")
    assert writes_on[idx_08 - 2:idx_08 + 2] == [
        "RAMP 1,0,0", "SETP 1,31.850", "RAMP 1,1,0.8", "SETP 1,120.000",
    ], (rel, writes_on[idx_08 - 2:idx_08 + 2])
    idx_10 = writes_on.index("RAMP 1,1,1")
    assert writes_on[idx_10 - 2:idx_10 + 2] == [
        "RAMP 1,0,0", "SETP 1,51.850", "RAMP 1,1,1", "SETP 1,120.000",
    ], (rel, writes_on[idx_10 - 2:idx_10 + 2])

    # Box OFF: two runs are byte-identical and send only the single Start ramp at 1.0 K/min
    d_off1, d_off2 = tmp_path / "off1", tmp_path / "off2"
    d_off1.mkdir()
    d_off2.mkdir()
    w_off1, _l1, e1 = _run_6c_h7(rel, d_off1, monkeypatch, dynamic_rate=False, rate=1.0,
                                 rate_table="30:0.4, 50:0.8, else:1.2", target=120.0, t_profile=t_prof)
    w_off2, _l2, e2 = _run_6c_h7(rel, d_off2, monkeypatch, dynamic_rate=False, rate=1.0,
                                 rate_table="30:0.4, 50:0.8, else:1.2", target=120.0, t_profile=t_prof)
    assert not e1 and not e2
    assert w_off1 == w_off2
    assert [w for w in w_off1 if w.startswith("RAMP 1,1,")] == ["RAMP 1,1,1"], (rel, w_off1)


def test_stage6c_k2400_bad_setp_retries_on_next_reading(tmp_path, monkeypatch):
    """K2400 worker: a malformed SETP? reply during _apply_ramp_rate_change sends no
    command and retries cleanly on the next reading."""
    t_prof = (10.0, 30.6, 31.0, 31.5)
    writes, logs, errors = _run_6c_h7(
        K2400_REL, tmp_path, monkeypatch, dynamic_rate=True, rate=1.0,
        rate_table="30:0.4, else:0.8", target=120.0, fail_setp_once=True, t_profile=t_prof,
    )
    assert not errors, (errors, logs)
    assert any("ramp rate change to 0.8 K/min not sent" in m for m in logs), logs
    ramps = [w for w in writes if w.startswith("RAMP 1,1,")]
    assert ramps == ["RAMP 1,1,0.4", "RAMP 1,1,0.8"], (ramps, writes)


def test_stage6c_k2400_worker_lag_guard_follows_new_rate(tmp_path, monkeypatch):
    """K2400 worker: after rate rises 0.5 -> 2.0 K/min, LagWatchdog uses the 20 K
    threshold (no false alarm at 14 K lag) and resumes at 2.0 K/min after a real lag pause."""
    real_ls350 = _dead_bus.ls350_device
    real_write = _dead_bus.Session.write
    real_query = _dead_bus.Session.query
    outmodes = {1: "0,0,0", 2: "0,0,0"}
    ranges = {1: 0, 2: 0}
    # (T, SP) pairs per loop point:
    # 0: T=20, SP=21 (start 0.5)
    # 1: T=31, SP=32 (crosses 30.5 -> rate changes 0.5 -> 2.0)
    # 2: T=40, SP=54 (lag=14 K: > old 5 K, <= new 20 K -> NO pause!)
    # 3: T=40, SP=65 (lag=25 K > 20 K -> pauses)
    # 4: T=58, SP=65 (lag=7 K <= 10 K -> resumes at NEW rate 2.0!)
    seq = [(20.0, 21.0), (31.0, 32.0), (40.0, 54.0), (40.0, 65.0), (58.0, 65.0)]
    krdg_n = [0]

    def ls350_dev():
        dev = real_ls350()
        dev.replies.update({
            "*IDN?": "LSCI,MODEL350,LSA2503,1.7\r\n",
            "HTRSET? 1": "1,4,+0.100,1\r\n",
            "HTRSET? 2": "1,0,+1.732,1\r\n",
            "OUTMODE? 1": "0,0,0\r\n",
            "OUTMODE? 2": "0,0,0\r\n",
            "OUTMODE? 3": "0,0,0\r\n",
            "OUTMODE? 4": "0,0,0\r\n",
            "RANGE? 1": "0\r\n",
            "RANGE? 2": "0\r\n",
            "TLIMIT? A": "+0315\r\n",
            "TLIMIT? B": "+0000\r\n",
            "TLIMIT? C": "+0000\r\n",
            "TLIMIT? D": "+0000\r\n",
            "INCRV? A": "21\r\n",
            "CRVHDR? 21": "CX-1050,X00000,3,+325.000,1\r\n",
        })
        return dev

    def write(self, cmd):
        real_write(self, cmd)
        if self.addr == _dead_bus.LS350:
            head, _, args = cmd.partition(" ")
            parts = [p.strip() for p in args.split(",")]
            if head == "OUTMODE" and len(parts) >= 4:
                _apply_lab_outmode_rule(outmodes, ranges, cmd)
                for n in (1, 2):
                    self.dev.replies[f"OUTMODE? {n}"] = f"{outmodes[n]}\r\n"
                    self.dev.replies[f"RANGE? {n}"] = f"{ranges[n]}\r\n"
            elif head == "RANGE" and len(parts) == 2:
                ranges[int(parts[0])] = int(parts[1])
                self.dev.replies[f"RANGE? {parts[0]}"] = f"{parts[1]}\r\n"

    def query(self, cmd):
        if self.addr == _dead_bus.LS350:
            idx = min(max(0, (krdg_n[0] - 2) // 2), len(seq) - 1)
            if cmd.startswith("KRDG?"):
                t_val = seq[idx][0]
                krdg_n[0] += 1
                self.dev.replies[cmd] = f"{t_val:+08.3f}\r\n"
                real_query(self, cmd)
                return f"{t_val:+08.3f}\r\n"
            if cmd == "SETP? 1":
                idx_sp = min(max(0, (krdg_n[0] - 3) // 2), len(seq) - 1)
                self.dev.replies[cmd] = f"{seq[idx_sp][1]:+08.3f}\r\n"
        return real_query(self, cmd)

    with monkeypatch.context() as mp:
        mp.setattr(_dead_bus, "ls350_device", ls350_dev)
        mp.setattr(_dead_bus.Session, "write", write)
        mp.setattr(_dead_bus.Session, "query", query)
        r = _dead_bus.run_worker(
            K2400_REL, mp, tmp_path, (), after=1,
            tlimit=True, cutoff=315.0, target_t=120.0,
            rate=2.0, rate_cap=False, dynamic_rate=True,
            rate_table="30:0.5, else:2.0", lag_guard=True,
        )
    logs = [str(p) for k, p in r.msgs if k == "log"]
    writes = list(r.ls350.log)
    # Exactly one pause (at lag=25 K, NOT at lag=14 K!) and one resume at NEW rate 2.0
    pauses = [m for m in logs if "LagWatchdog paused ramp" in m]
    assert len(pauses) == 1 and "25.00 K" in pauses[0], pauses
    assert any("LagWatchdog resumed ramp." in m for m in logs), logs
    ramps = [w for w in writes if w.startswith("RAMP 1,1,")]
    assert ramps == ["RAMP 1,1,0.5", "RAMP 1,1,2", "RAMP 1,1,2"], (ramps, writes)



def test_stage6c_h1_unfinished_change_is_finished_below_the_bound(tmp_path, monkeypatch):
    """RAMP 1,0,0 went out, RAMP 1,1 was lost, then T is back below the bound:
    the ramp must be switched on again, or the setpoint stands still for good."""
    sim = LabLS350Sim(t_seq=[20.0], tlimit_a=315)
    _mod, g, _pop = _make_h1_for_6c(tmp_path, monkeypatch, sim, rate="1.0",
                                    rate_table="50:1, else:0.5", target="120", hold=True)
    g.start_ramp()
    real_write = sim.write

    def lossy(cmd):
        if cmd == "RAMP 1,1,0.5":
            raise RuntimeError("VI_ERROR_TMO")
        real_write(cmd)

    sim.write = lossy
    sim.t_seq, sim.setp[1] = [50.6], 50.8
    g._monitoring_tick()
    assert sim.ramp[1][0] == 0
    sim.write = real_write
    n0 = len(sim.writes)
    sim.t_seq = [50.3]                       # inside the hysteresis
    g._monitoring_tick()
    assert sim.writes[n0:] == ["RAMP 1,0,0", "SETP 1,50.800", "RAMP 1,1,1", "SETP 1,120.000"]
    n1 = len(sim.writes)
    g._monitoring_tick()
    assert sim.writes[n1:] == []             # once is enough
    g.stop_ramp()


@pytest.mark.parametrize("rel", KEITHLEY_5 + DIEL_TSCAN_2, ids=lambda r: os.path.basename(r)[:-7])
def test_stage6c_workers_lost_write_and_foreign_setp_reply(rel, tmp_path, monkeypatch):
    """A lost write in the middle of the change is finished at the next reading;
    a number that belongs to another query is never sent as the setpoint."""
    mod_holder = _diel_sup.load(rel) if rel in DIEL_TSCAN_2 else _dead_bus.S.load(rel)
    cls = next(c for c in vars(mod_holder).values()
               if isinstance(c, type) and "_apply_ramp_rate_change" in vars(c))
    seen = {"calls": 0, "unfinished": []}
    real_apply = cls._apply_ramp_rate_change

    def flaky(self, new_rate):
        seen["calls"] += 1
        ls350 = self._rate_ctx["ls350"]
        if seen["calls"] == 1:                    # KRDG? of another program
            real_get, first = ls350.get_setpoint, [True]
            ls350.get_setpoint = lambda n: 297.223 if first and first.pop() else real_get(n)
            done = real_apply(self, new_rate)
            del ls350.get_setpoint
        elif seen["calls"] == 2:                  # RAMP n,0,0 sent, RAMP n,1 lost
            def lost(output, target, rate, start_sp):
                ls350._write(f"RAMP {output},0,0")
                raise RuntimeError("VI_ERROR_TMO")
            ls350.start_ramp_single = lost
            done = real_apply(self, new_rate)
            del ls350.start_ramp_single
        else:
            done = real_apply(self, new_rate)
        seen["unfinished"].append(self._rate_ctx.get("unfinished"))
        return done

    monkeypatch.setattr(cls, "_apply_ramp_rate_change", flaky)
    monkeypatch.setattr(_diel_sup, "load", lambda _r: mod_holder)
    monkeypatch.setattr(_dead_bus.S, "load", lambda _r: mod_holder)
    writes, logs, errors = _run_6c_h7(
        rel, tmp_path, monkeypatch, rate=1.0, rate_table="30:0.4, else:0.8",
        t_profile=(10.0, 30.6, 30.6, 30.3, 30.3, 30.3))
    assert not errors, (errors, logs)
    assert "SETP 1,297.223" not in writes
    assert seen["unfinished"] == [None, True, False], seen
    assert [w for w in writes if w.startswith("RAMP 1,1,")] == ["RAMP 1,1,0.4", "RAMP 1,1,0.4"], writes
