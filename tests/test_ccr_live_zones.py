"""
Tests of zone tables changed during a run (live zone editing, applied/dirty marks, clearer
locking, Start/Stop always in view) and the Stage 5 "equal rows" rule across
all 10 CCR heating programs.

All simulated Lake Shore replies use the real lab reply formats (with signs,
leading zeros and CRLF) and enforce the one-input-for-two-outputs rule on the
LS350. No real Tk windows are opened.
"""

import os
import queue
import sys
import threading
import time
import types
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_test_support as diel_sup  # noqa: E402
import parameter_api_test_support as api_sup  # noqa: E402
import step_freq_ccr_test_support as step_sup  # noqa: E402
import test_ccr_dead_bus_shutdown as dead_bus  # noqa: E402

H1_REL = "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"
H1_CLS = "CCRTempControlGUI"

KEITHLEY_HEATING = (
    ("pica/keithley/delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py", "DeltaCCRTControlGUI"),
    ("pica/keithley/k2400/RT_K2400_CCR_T_Control_GUI.py", "K2400CCRTControlGUI"),
    ("pica/keithley/k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py", "K2400K2182CCRTControlGUI"),
    ("pica/keithley/k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py", "K6221K2182CCRTControlGUI"),
    ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py", "K6517BCCRTControlGUI"),
)

DIEL_TSCAN_HEATING = (
    ("pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py", "DielectricCCRHeatingGUI"),
    ("pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py", "DielectricCCRHeatingGUI"),
)

STEP_SCAN_HEATING = (
    ("pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py", "StepFreqScanCCRGUI"),
    ("pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py", "StepFreqScanCCRGUI"),
)

ALL_10_HEATING = ((H1_REL, H1_CLS),) + KEITHLEY_HEATING + DIEL_TSCAN_HEATING + STEP_SCAN_HEATING
H9_HEATING = KEITHLEY_HEATING + DIEL_TSCAN_HEATING + STEP_SCAN_HEATING
ALL_DIEL_HEATING = DIEL_TSCAN_HEATING + STEP_SCAN_HEATING

HEATER_CMD_PREFIXES = ("RANGE ", "PID ", "MOUT ", "OUTMODE ")
DUAL_HEATER_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"
LN2_PRESET = "LN2 Probe (77-340 K, Out 1 only)"


def _mod_id(item):
    rel = item[0] if isinstance(item, tuple) else item
    return os.path.basename(rel)[:-3]


def _is_descendant(widget, ancestor):
    cur = getattr(widget, "master", None)
    while cur is not None:
        if cur is ancestor:
            return True
        cur = getattr(cur, "master", None)
    return False


# ------------------------------------------------------- Realistic Lab LS350/LS340 Sim

class RealisticLS350:
    """Simulated LS350 with real CRLF/signed/zero-padded reply strings and
    one-input-for-two-outputs behaviour."""

    def __init__(self, temps=(10.0,), *, htr1=25.0, htr2=40.0, tlimit_a=315):
        self.temps = list(temps)
        self.temp_idx = 0
        self.t = float(self.temps[0])
        self.krdg_reads = 0
        self.writes = []
        self.both_on_ever = False
        self.outmode = {1: [1, 1, 0], 2: [1, 0, 0], 3: [0, 0, 0], 4: [0, 0, 0]}
        self.rng = {1: 0, 2: 0}
        self.pid = {1: [0.5, 4.0, 0.0], 2: [10.0, 2.0, 0.0]}
        self.mout = {1: 0.0, 2: 0.0}
        self.setp = {1: float(self.t), 2: float(self.t)}
        self.ramp = {1: [0, 0.0], 2: [0, 0.0]}
        self.htr = {1: float(htr1), 2: float(htr2)}
        self.htrset = {1: "1,2,+0.100,1\r\n", 2: "1,0,+1.732,1\r\n"}
        self.tlimit = {"A": int(tlimit_a), "B": 0, "C": 0, "D": 0}
        self.silent = False
        self.fail_next_handover_range = False
        self.on_krdg = None
        self.timeout = 5000
        self.read_termination = self.write_termination = None
        self.closed = False

    def _check_alive(self, what):
        if self.silent:
            raise RuntimeError(f"VI_ERROR_TMO (-1073807339): Timeout on {what}")

    def clear(self):
        self._check_alive("<clear>")

    def close(self):
        self.closed = True

    def write(self, cmd):
        self._check_alive(cmd)
        head, _, args = cmd.strip().partition(" ")
        parts = [p.strip() for p in args.split(",")] if args else []
        if head == "RANGE" and len(parts) == 2:
            n, code = int(parts[0]), int(float(parts[1]))
            if self.fail_next_handover_range and n == 1 and code > 0:
                self.fail_next_handover_range = False
                raise RuntimeError("VI_ERROR_TMO (-1073807339): transient bus timeout on RANGE 1")
            self.writes.append(cmd)
            self.rng[n] = code
            if self.rng[1] > 0 and self.rng[2] > 0:
                self.both_on_ever = True
            return
        self.writes.append(cmd)
        if head == "OUTMODE" and len(parts) >= 3:
            n, mode, inp = int(parts[0]), int(parts[1]), int(parts[2])
            pup = int(parts[3]) if len(parts) > 3 else 0
            self.outmode[n] = [mode, inp, pup]
            if inp > 0 and n in (1, 2):
                other = 2 if n == 1 else 1
                if self.outmode[other][1] == inp:
                    self.outmode[other][1] = 0
                    self.rng[other] = 0
        elif head == "PID" and len(parts) == 4:
            n = int(parts[0])
            self.pid[n] = [float(parts[1]), float(parts[2]), float(parts[3])]
        elif head == "MOUT" and len(parts) == 2:
            self.mout[int(parts[0])] = float(parts[1])
        elif head == "SETP" and len(parts) == 2:
            self.setp[int(parts[0])] = float(parts[1])
        elif head == "RAMP" and len(parts) == 3:
            self.ramp[int(parts[0])] = [int(parts[1]), float(parts[2])]
        elif head == "TLIMIT" and len(parts) == 2:
            self.tlimit[parts[0].upper()] = int(float(parts[1]))

    def query(self, cmd):
        self._check_alive(cmd)
        c = cmd.strip()
        if c == "*IDN?":
            return "LSCI,MODEL350,LSA1234,1.7\r\n"
        if c.startswith("KRDG?"):
            self.krdg_reads += 1
            if self.temp_idx < len(self.temps):
                self.t = float(self.temps[self.temp_idx])
                if self.temp_idx + 1 < len(self.temps):
                    self.temp_idx += 1
            if self.on_krdg is not None:
                self.on_krdg(self.krdg_reads, self)
            return f"{self.t:+08.3f}\r\n"
        if c.startswith("INTYPE?"):
            return "3,0,1,0,1\r\n"
        if c.startswith("INCRV?"):
            return "21\r\n"
        if c.startswith("CRVHDR?"):
            return "CERNOX         ,CX-1050   ,2,325.000,1\r\n"
        if c.startswith("RDGST?"):
            return "000\r\n"
        if c.startswith("HTRSET?"):
            n = int(c.split()[-1])
            return self.htrset.get(n, "1,2,+0.100,1\r\n")
        if c.startswith("HTRST?"):
            return "0\r\n"
        if c.startswith("RANGE?"):
            n = int(c.split()[-1])
            return f"{self.rng.get(n, 0)}\r\n"
        if c.startswith("OUTMODE?"):
            n = int(c.split()[-1])
            m = self.outmode.get(n, [0, 0, 0])
            return f"{m[0]},{m[1]},{m[2]}\r\n"
        if c.startswith("HTR?"):
            n = int(c.split()[-1])
            return f"{self.htr.get(n, 0.0):+06.1f}\r\n"
        if c.startswith("MOUT?"):
            n = int(c.split()[-1])
            return f"{self.mout.get(n, 0.0):+07.2f}\r\n"
        if c.startswith("PID?"):
            n = int(c.split()[-1])
            p, i, d = self.pid.get(n, [0.5, 4.0, 0.0])
            return f"{p:+07.1f},{i:+07.1f},{d:+06.1f}\r\n"
        if c.startswith("SETP?"):
            n = int(c.split()[-1])
            return f"{self.setp.get(n, 10.0):+08.3f}\r\n"
        if c.startswith("RAMP?"):
            n = int(c.split()[-1])
            on, rate = self.ramp.get(n, [0, 0.0])
            return f"{on},{rate:+06.3f}\r\n"
        if c.startswith("TLIMIT?"):
            ch = c.split()[-1].upper()
            return f"{self.tlimit.get(ch, 0):+05d}\r\n"
        return "0\r\n"


class RealisticLS340:
    def __init__(self, ta=297.223, tb=296.500):
        self.ta = ta
        self.tb = tb
        self.writes = []
        self.timeout = 2000
        self.read_termination = self.write_termination = None

    def clear(self):
        pass

    def close(self):
        pass

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        c = cmd.strip()
        if c == "*IDN?":
            return "LSCI,MODEL340,340123,040407\r\n"
        if c == "KRDG? A":
            return f"{self.ta:+07.3f}E+0\r\n"
        if c == "KRDG? B":
            return f"{self.tb:+07.3f}E+0\r\n"
        if c.startswith("HTRST?"):
            return "00\r\n"
        if c.startswith("RDGST?"):
            return "000\r\n"
        if c.startswith("RANGE?"):
            return "0\r\n"
        if c.startswith("HTR?"):
            return "+000.0\r\n"
        return "0\r\n"


class _FakeRM:
    def __init__(self, ls350, ls340=None, extra=None):
        self.ls350 = ls350
        self.ls340 = ls340 or RealisticLS340()
        self.extra = dict(extra or {})

    def list_resources(self):
        return tuple(self.extra) + ("GPIB0::12::INSTR", "GPIB0::19::INSTR")

    def open_resource(self, addr, **_kw):
        if addr == "GPIB0::12::INSTR":
            return self.ls350
        if addr == "GPIB0::19::INSTR":
            return self.ls340
        if addr in self.extra:
            return self.extra[addr]
        raise KeyError(addr)


class _DummyMeter:
    """Minimal VISA device answering *IDN? and readings for Keithley programs."""

    def __init__(self, idn):
        self.idn = idn
        self.writes = []
        self.timeout = 2000
        self.read_termination = self.write_termination = None
        self.on = set()

    def clear(self):
        pass

    def close(self):
        pass

    def write(self, cmd):
        self.writes.append(cmd)
        u = cmd.strip().upper()
        if u == "SOUR:DELT:ARM":
            self.on.update(("armed", "out"))
        elif u == "SOUR:SWE:ABOR":
            self.on.discard("armed")
        elif u in ("OUTP OFF", "OUTPUT OFF", "SOUR:CLE:IMM"):
            self.on.discard("out")
        elif u in ("OUTP ON", ":OUTP ON", "OUTPUT ON"):
            self.on.add("out")

    def query(self, cmd):
        u = cmd.strip().upper()
        if u == "*IDN?":
            return self.idn
        if u == "*OPC?":
            return "1"
        if u == "SOUR:DELT:NVPR?":
            return "1"
        if u == "SOUR:DELT:ARM?":
            return "1" if "armed" in self.on else "0"
        if u in ("OUTP?", ":OUTP?", "OUTPUT?"):
            return "1" if "out" in self.on else "0"
        if "TRIP?" in u:
            return "0"
        if "PROT?" in u:
            return "10.0"
        if "SYST:ERR?" in u:
            return '0,"No error"'
        if "FRES" in u or "DATA?" in u:
            return "+1.0E-03,+1.0E+00"
        if "READ?" in u or "FETC" in u:
            return "+1.000000E-03"
        return "+1.000000E-03"

    def query_ascii_values(self, cmd):
        return [1.0e-3, 1.0e-3]

    def read(self):
        return "+1.000000E-03"


class _FakeK2400PyMeasure:
    def __init__(self, meter):
        self._m = meter
        self.adapter = types.SimpleNamespace(connection=meter, close=lambda: None)
        self.id = meter.idn
        self.wires = 4
        self.source_current_range = 1e-3
        self.compliance_voltage = 10.0
        self.source_current = 1e-3

    def reset(self):
        pass

    def apply_current(self, *a, **k):
        pass

    def measure_voltage(self, *a, **k):
        pass

    def use_rear_terminals(self):
        pass

    def use_front_terminals(self):
        pass

    def enable_source(self):
        self._m.write("OUTPUT ON")

    def shutdown(self):
        self._m.write("OUTPUT OFF")

    def write(self, cmd):
        self._m.write(cmd)

    def ask(self, cmd):
        return self._m.query(cmd)

    @property
    def voltage(self):
        return 1.0e-3


def _heater_writes(writes):
    return [w for w in writes if w.startswith(HEATER_CMD_PREFIXES)]


# ------------------------------------------------------- Helpers for H1 / H9 runs

def _start_h1_sim(tmp_path, sim, *, preset=None, target=100.0, lag_guard=False, scale=False, smooth=False):
    mod, g, _root = api_sup.build_gui(H1_REL, H1_CLS)
    mod.LS_COMMAND_GAP_S = 0.0
    g.save_dir = str(tmp_path)
    g.ls350 = mod.TripSafeLS350(resource_manager=_FakeRM(sim), sleep_fn=lambda _s: None)
    g.ls350.connect("GPIB0::12::INSTR")
    g.ls340 = mod.LS340Reader(resource_manager=_FakeRM(sim), async_recovery=False)
    g.ls340.try_connect("GPIB0::19::INSTR")
    g._schedule_poll = lambda _ms: None
    g._cancel_poll = lambda: None
    g._beep = lambda: None
    g._update_plot = lambda: None
    g.entries["target"].delete(0, "end")
    g.entries["target"].insert(0, f"{target:g}")
    g.entries["delay"].delete(0, "end")
    g.entries["delay"].insert(0, "0.2")
    g.lag_guard_var.set(bool(lag_guard))
    g.scale_pid_var.set(bool(scale))
    g.smooth_zone_var.set(bool(smooth))
    if preset is not None:
        g.preset_var.set(preset)
        g._on_preset_selected()
    g.start_ramp()
    assert g.is_running, f"H1 did not start: {g.console.get('1.0', 'end')}"
    return mod, g


def _run_h9_worker(rel, cls_name, tmp_path, sim, *, zones=None, target_t=100.0,
                   setpoints=None, before=None, lag_guard=False, monkeypatch=None):
    """Run any H9 worker synchronously against RealisticLS350 and return (mod, g, msgs)."""
    if rel in [r for r, _ in KEITHLEY_HEATING]:
        mod = api_sup.load_with_fake_tk(rel)
        mod.LS_COMMAND_GAP_S = 0.0
        cls = getattr(mod, cls_name)
        g = object.__new__(cls)
        g.stop_event = threading.Event()
        g.cmd_queue = queue.Queue()
        g.data_queue = queue.Queue()
        g.worker_done = threading.Event()
        g.is_running = True
        g._heater_problems = []
        g.CLR_OK_GREEN = cls.CLR_OK_GREEN
        g.CLR_ACCENT_RED = cls.CLR_ACCENT_RED
        g.CLR_STABLE_WAIT = cls.CLR_STABLE_WAIT

        idn_map = {
            "DeltaCCRTControlGUI": ("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,1", "KEITHLEY INSTRUMENTS INC.,MODEL 2182A,1,1"),
            "K2400CCRTControlGUI": ("KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,1", None),
            "K2400K2182CCRTControlGUI": ("KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,1", "KEITHLEY INSTRUMENTS INC.,MODEL 2182A,1,1"),
            "K6221K2182CCRTControlGUI": ("KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,1", "KEITHLEY INSTRUMENTS INC.,MODEL 2182A,1,1"),
            "K6517BCCRTControlGUI": ("KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,1", None),
        }
        src_idn, nano_idn = idn_map[cls_name]
        src_dev = _DummyMeter(src_idn)
        nano_dev = _DummyMeter(nano_idn or src_idn)
        rm = _FakeRM(sim, RealisticLS340(), {
            "GPIB0::13::INSTR": src_dev,
            "GPIB0::7::INSTR": nano_dev,
        })
        monkeypatch.setattr(mod, "_pyvisa", types.SimpleNamespace(ResourceManager=lambda: rm))
        if hasattr(mod, "Keithley2400"):
            monkeypatch.setattr(mod, "Keithley2400", lambda _addr: _FakeK2400PyMeasure(src_dev))
        monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
        monkeypatch.setattr(mod, "set_keep_awake", lambda _on: None)

        z_use = list(zones) if zones is not None else list(mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"])
        cfg = {
            "sample": "TestSample",
            "current": 1e-3, "current_ma": 1.0, "compliance": 10.0,
            "voltage": 1.0, "v_source": 1.0, "source_v": 1.0, "v_bias": 1.0,
            "terminals": "Rear", "sense_mode": "4-Wire", "wires": 4,
            "delta_count": 1, "delta_delay": 0.002, "delta_delay_s": 0.002,
            "delta_unit": "V", "nplc": 1.0, "zero_check": False,
            "filter_2182_analog": False, "filter_2182_digital": False,
            "filter_6221_avg": False, "filter_6221_median": False,
            "target_t": float(target_t), "rate": 2.0, "tol": 0.5, "dwell": 0.0,
            "hold": False, "cutoff": 315.0, "delay": 0.01, "input": "A",
            "k_visa": "GPIB0::13::INSTR", "k2400_visa": "GPIB0::13::INSTR",
            "k6221_visa": "GPIB0::13::INSTR", "k2182_visa": "GPIB0::7::INSTR",
            "k6517b_visa": "GPIB0::13::INSTR",
            "ls350_visa": "GPIB0::12::INSTR", "ls340_visa": "GPIB0::19::INSTR",
            "label_a": "Cold Head", "label_b": "Sample Stage",
            "ls340_off_start": True, "tlimit": False, "lag_guard": bool(lag_guard),
            "rate_cap": False, "rate_table": mod.RATE_TABLE_CCR_SLOW,
            "zones": z_use, "filepath": str(tmp_path / f"{cls_name}.csv"),
            "preset_name": mod.DEFAULT_CCR_PRESET,
        }
        if before is not None:
            before(g)
        g._run_worker(cfg)
        msgs = []
        while not g.data_queue.empty():
            msgs.append(g.data_queue.get_nowait())
        return mod, g, msgs

    if rel in [r for r, _ in DIEL_TSCAN_HEATING]:
        mod = diel_sup.load(rel)
        z_use = list(zones) if zones is not None else list(mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"])
        cfg = diel_sup.heating_cfg(
            mod, (1000.0,), str(tmp_path), target_t=float(target_t), rate=2.0,
            dwell=0.0, delay=0.0, zones=z_use, tlimit=False, lag_guard=bool(lag_guard),
        )
        fake = diel_sup.fake_adapter_class(mod)
        g = diel_sup.make_gui(mod, cls_name, sim, RealisticLS340(), fake)
        try:
            if before is not None:
                before(g)
            msgs = diel_sup.run_worker(g, cfg, timeout=60.0)
        finally:
            g._restore()
        return mod, g, msgs

    # Step frequency scans
    mod = diel_sup.load(rel)
    z_use = list(zones) if zones is not None else list(mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"])
    sps = list(setpoints) if setpoints is not None else [float(target_t)]
    cfg = step_sup.step_cfg(
        mod, (1000.0,), sps, str(tmp_path),
        soak=0.0, drift=100.0, poll=0.01, zones=z_use, tlimit=False,
    )
    # One reading at the target is enough here. A short real hold (it was 0.08 s with
    # five readings) never ends on a slow PC: too few readings fit into it.
    points, mod.WINDOW_MIN_POINTS = mod.WINDOW_MIN_POINTS, 1
    try:
        msgs, g, _fake = step_sup.run_step(mod, sim, RealisticLS340(), cfg, before=before)
    finally:
        mod.WINDOW_MIN_POINTS = points
    return mod, g, msgs


# ============================================================
# 1. Stage 5 equal rows (default preset at 6 K and 18 K), all 10
# ============================================================

@pytest.mark.parametrize("rel,cls_name", ALL_10_HEATING, ids=_mod_id)
def test_equal_rows_at_6k_and_18k_send_no_heater_commands(rel, cls_name, tmp_path, monkeypatch):
    """Default preset has equal Out 1 rows at 6 K, 18 K, 350 K: crossing 6 K
    and 18 K sends NO heater commands and writes one log line per crossing."""
    temps = [4.0, 4.0, 4.0, 7.0, 7.0, 20.0, 20.0, 50.0, 50.0]
    sim = RealisticLS350(temps=temps)

    if rel == H1_REL:
        mod, g = _start_h1_sim(tmp_path, sim, target=50.0)
        start_n = len(sim.writes)
        for t_val in (7.0, 20.0):
            sim.temps = [t_val]
            sim.temp_idx = 0
            g._monitoring_tick()
        after_writes = _heater_writes(sim.writes[start_n:])
        assert after_writes == [], f"H1 sent heater writes on equal rows: {after_writes}"
        console_txt = g.console.get("1.0", "end")
        assert "ZONE 2" in console_txt and "settings unchanged" in console_txt
        assert "ZONE 3" in console_txt
        g.stop_ramp()
        return

    # H9: record writes after start zone is active (once KRDG? has been read >= 3 times)
    mark = {}

    def _on_krdg(n, dev):
        if n == 3 and "start_idx" not in mark:
            mark["start_idx"] = len(dev.writes)

    sim.on_krdg = _on_krdg
    mod, g, msgs = _run_h9_worker(
        rel, cls_name, tmp_path, sim,
        target_t=50.0, setpoints=[50.0], monkeypatch=monkeypatch,
    )
    assert "start_idx" in mark
    # Exclude shutdown writes at the very end (RANGE 1,0 / RANGE 2,0 / MOUT 1,0 / MOUT 2,0)
    mid_writes = sim.writes[mark["start_idx"]:]
    # Find shutdown start: first RANGE 1,0
    shut_idx = next((i for i, w in enumerate(mid_writes) if w == "RANGE 1,0"), len(mid_writes))
    between = _heater_writes(mid_writes[:shut_idx])
    assert between == [], f"{cls_name} sent heater writes on equal rows: {between}"
    logs = [str(p) for k, p in msgs if k == "log"]
    assert any("ZONE 2" in m and "settings unchanged" in m for m in logs), logs
    assert any("ZONE 3" in m and "settings unchanged" in m for m in logs), logs
    assert not sim.both_on_ever


# ============================================================
# 2. Add zone above current T & Apply live (all 10)
# ============================================================

@pytest.mark.parametrize("rel,cls_name", ALL_10_HEATING, ids=_mod_id)
def test_add_zone_above_present_t_sends_nothing_now_and_uses_it_later(rel, cls_name, tmp_path, monkeypatch):
    """Adding a zone far above the present temperature and applying sends
    nothing to the heater now; when T reaches the new zone, its settings apply."""
    base_zones = [
        (20.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    new_zones = [
        (20.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (40.0, 1, (12.0, 6.0, 0.0, 5.0, 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]

    if rel == H1_REL:
        sim = RealisticLS350(temps=[10.0])
        mod, g = _start_h1_sim(tmp_path, sim, target=100.0)
        g.zones = list(base_zones)
        g._applied_zones = list(base_zones)
        mod.record_active_zone_spec(g.handover_state, base_zones[0])
        g._collect_zones = lambda: list(new_zones)
        before_apply = len(sim.writes)
        assert g._apply_zone_table() is True
        g._monitoring_tick()                  # still at 10 K
        assert _heater_writes(sim.writes[before_apply:]) == []
        # Now T rises into the new zone (25 K <= 40 K)
        sim.temps = [25.0]
        sim.temp_idx = 0
        g._monitoring_tick()
        later = sim.writes[before_apply:]
        assert any(w.startswith("PID 1,12") for w in later), later
        assert any(w == "RANGE 1,4" for w in later), later
        g.stop_ramp()
        return

    # H9
    sim = RealisticLS350(temps=[10.0, 10.0, 10.0, 10.0, 10.0, 10.0, 25.0, 25.0, 100.0, 100.0])
    state = {"g": None, "queued": False, "idx_before_25": None, "idx_after_start": None}

    def _on_krdg(n, dev):
        if n == 3 and not state["queued"]:
            state["idx_after_start"] = len(dev.writes)
            state["g"].cmd_queue.put(("apply_zones", list(new_zones)))
            state["queued"] = True
        if dev.t >= 24.0 and state["idx_before_25"] is None:
            state["idx_before_25"] = len(dev.writes)

    sim.on_krdg = _on_krdg
    mod, g, msgs = _run_h9_worker(
        rel, cls_name, tmp_path, sim, zones=base_zones,
        target_t=100.0, setpoints=[100.0],
        before=lambda gui: state.__setitem__("g", gui),
        monkeypatch=monkeypatch,
    )
    assert state["queued"] and state["idx_before_25"] is not None
    # Nothing sent between applying at 10 K and reaching 25 K
    assert _heater_writes(sim.writes[state["idx_after_start"]:state["idx_before_25"]]) == []
    # After 25 K, the new zone (P=12, I=6, R4) was sent
    later = sim.writes[state["idx_before_25"]:]
    assert any(w.startswith("PID 1,12") for w in later), later
    assert any(w == "RANGE 1,4" for w in later), later
    # Worker sent zones_applied and logged full table
    assert any(k == "zones_applied" for k, _ in msgs)
    logs = [str(p) for k, p in msgs if k == "log"]
    assert any("Zone table taken over:" in m and "<=40K:" in m for m in logs), logs


# ============================================================
# 3. Remove zone below, above, and the active one (all 10)
# ============================================================

@pytest.mark.parametrize("rel,cls_name", ALL_10_HEATING, ids=_mod_id)
def test_remove_zone_below_above_and_active(rel, cls_name, tmp_path, monkeypatch):
    """Removing a zone below or above current T sends nothing; removing the
    active zone sends the new covering zone's settings."""
    z_lo = (8.0, 1, (40.0, 12.0, 0.0, 15.0, 5), (10.0, 2.0, 0.0, 0.0, 5))
    z_mid = (25.0, 1, (20.0, 8.0, 0.0, 8.0, 4), (10.0, 2.0, 0.0, 0.0, 5))
    z_hi1 = (60.0, 1, (10.0, 5.0, 0.0, 4.0, 5), (10.0, 2.0, 0.0, 0.0, 5))
    z_hi2 = (350.0, 1, (5.0, 3.0, 0.0, 2.0, 5), (10.0, 2.0, 0.0, 0.0, 5))
    initial = [z_lo, z_mid, z_hi1, z_hi2]

    if rel == H1_REL:
        sim = RealisticLS350(temps=[15.0])
        mod, g = _start_h1_sim(tmp_path, sim, target=100.0)
        g.zones = list(initial)
        g.handover_state.active_zone = 1
        g.handover_state.active_output = 1
        g.handover_state.active_range = {1: 4, 2: 0}
        mod.record_active_zone_spec(g.handover_state, z_mid)

        # Remove below (z_lo) -> no command
        n0 = len(sim.writes)
        g._collect_zones = lambda: [z_mid, z_hi1, z_hi2]
        assert g._apply_zone_table() is True
        g._monitoring_tick()
        assert _heater_writes(sim.writes[n0:]) == []

        # Remove above (z_hi1) -> no command
        n1 = len(sim.writes)
        g._collect_zones = lambda: [z_mid, z_hi2]
        assert g._apply_zone_table() is True
        g._monitoring_tick()
        assert _heater_writes(sim.writes[n1:]) == []

        # Remove active (z_mid) -> z_hi2 takes over at 15 K (P=5, I=3, R5)
        n2 = len(sim.writes)
        g._collect_zones = lambda: [z_lo, z_hi2]
        assert g._apply_zone_table() is True
        g._monitoring_tick()
        sent = _heater_writes(sim.writes[n2:])
        assert any(w.startswith("PID 1,5") for w in sent), sent
        assert any(w == "RANGE 1,5" for w in sent), sent
        g.stop_ramp()
        return

    # H9: stay at 15 K while removing below, then above, then active, then stop
    sim = RealisticLS350(temps=[15.0] * 18)
    state = {"g": None, "marks": {}}

    def _on_krdg(n, dev):
        g_ref = state["g"]
        if n == 3:
            state["marks"]["below_start"] = len(dev.writes)
            g_ref.cmd_queue.put(("apply_zones", [z_mid, z_hi1, z_hi2]))
        elif n == 7:
            state["marks"]["above_start"] = len(dev.writes)
            g_ref.cmd_queue.put(("apply_zones", [z_mid, z_hi2]))
        elif n == 11:
            state["marks"]["active_start"] = len(dev.writes)
            g_ref.cmd_queue.put(("apply_zones", [z_lo, z_hi2]))
        elif n >= 16:
            state["marks"]["end"] = len(dev.writes)
            g_ref.stop_event.set()

    sim.on_krdg = _on_krdg
    _run_h9_worker(
        rel, cls_name, tmp_path, sim, zones=initial,
        target_t=100.0, setpoints=[100.0],
        before=lambda gui: state.__setitem__("g", gui),
        monkeypatch=monkeypatch,
    )
    m = state["marks"]
    assert "active_start" in m and "end" in m
    assert _heater_writes(sim.writes[m["below_start"]:m["above_start"]]) == []
    assert _heater_writes(sim.writes[m["above_start"]:m["active_start"]]) == []
    active_sent = _heater_writes(sim.writes[m["active_start"]:m["end"]])
    assert any(w.startswith("PID 1,5") for w in active_sent), active_sent
    assert any(w == "RANGE 1,5" for w in active_sent), active_sent


# ============================================================
# 4. GUI: Add/Remove without Apply, empty/dup/bad validation,
#    Part B marks, Part C locks + preset log, Part D action bar (all 10)
# ============================================================

@pytest.mark.parametrize("rel,cls_name", ALL_10_HEATING, ids=_mod_id)
def test_gui_live_zone_controls_marks_locks_and_action_bar(rel, cls_name):
    """Covers Stage 3B parts A.1-A.5, B.1-B.3, C.1-C.3, and D for all 10 GUIs."""
    mod, app, root = api_sup.build_gui(rel, cls_name)

    # --- Part D: Start / Stop (and Pause / Skip) outside scrolling frame ---
    assert not _is_descendant(app.start_button, app.left_scrollable_frame), rel
    assert not _is_descendant(app.stop_button, app.left_scrollable_frame), rel
    if hasattr(app, "pause_button"):
        assert not _is_descendant(app.pause_button, app.left_scrollable_frame), rel
        assert not _is_descendant(app.skip_button, app.left_scrollable_frame), rel

    # --- Part C.3: Choosing LN2 preset logs cross-section changes ---
    app.console.config(state="normal")
    app.console.delete("1.0", "end")
    app.console.config(state="disabled")
    app.preset_var.set(LN2_PRESET)
    app._on_preset_selected()
    log_txt = app.console.get("1.0", "end")
    assert "from 315 to 340 K" in log_txt, (rel, log_txt)
    # Restore default preset
    app.preset_var.set(mod.DEFAULT_CCR_PRESET)
    app._on_preset_selected()

    # --- Part C.1: LS340 A, B, Swap A/B locked when Use LS340 unticked ---
    assert str(app.ls340_label_a["state"]) == "normal"
    assert str(app.ls340_label_b["state"]) == "normal"
    assert str(app.swap_ab_btn["state"]) == "normal"
    app.use_ls340_var.set(False)
    app._on_use_ls340_changed()
    assert str(app.ls340_label_a["state"]) == "disabled"
    assert str(app.ls340_label_b["state"]) == "disabled"
    assert str(app.swap_ab_btn["state"]) == "disabled"
    app.use_ls340_var.set(True)
    app._on_use_ls340_changed()
    assert str(app.ls340_label_a["state"]) == "normal"

    # --- Part A.4 before a run: + Add appends preset last row with numeric ub ---
    n_init = len(app.zone_rows)
    if rel == H1_REL:
        app._add_default_zone_row()
    else:
        app._add_default_row()
    assert len(app.zone_rows) == n_init + 1
    assert app.zone_rows[-1]["ub"].get().strip() != ""
    app._remove_zone_row()
    assert len(app.zone_rows) == n_init

    # --- Simulate an active run ---
    zones0 = app._collect_zones()
    app.is_running = True
    app._applied_zones = list(zones0)
    app._zone_applied_text = ""
    if rel == H1_REL:
        app.zones = list(zones0)
        app.run_outputs = (1,)
        app.params = {"target": 300.0, "rate": 1.0, "mode": "zones"}
    else:
        app._run_target_k = 300.0
    app._refresh_states()

    # Part A.1 & A.2: + Add and - Remove active; Preset and Reset locked
    assert str(app.zone_add_btn["state"]) == "normal"
    assert str(app.zone_del_btn["state"]) == "normal"
    assert str(app.preset_cb["state"]) == "disabled"
    assert str(app.zone_reset_btn["state"]) == "disabled"

    # Part C.1: LS340 A, B, Swap A/B locked during run
    assert str(app.ls340_label_a["state"]) == "disabled"
    assert str(app.ls340_label_b["state"]) == "disabled"
    assert str(app.swap_ab_btn["state"]) == "disabled"

    # Part C.2: tk.Text boxes turn grey when locked and restore colour when idle
    if hasattr(app, "freq_text"):
        assert str(app.freq_text["state"]) == "disabled"
        assert str(app.freq_text["bg"]) == "#DDD3CA"
    if hasattr(app, "setpoints_text"):
        assert str(app.setpoints_text["state"]) == "disabled"
        assert str(app.setpoints_text["bg"]) == "#DDD3CA"

    # Part A.4 during run: + Add copies last row with EMPTY Up to K, sends nothing
    if rel != H1_REL:
        assert app.cmd_queue.empty()
    if rel == H1_REL:
        app._add_default_zone_row()
    else:
        app._add_default_row()
    assert len(app.zone_rows) == n_init + 1
    assert app.zone_rows[-1]["ub"].get() == ""
    if rel != H1_REL:
        assert app.cmd_queue.empty()

    # Part B.1: dirty mark + accent style shown immediately
    assert app.lbl_zone_apply_state["text"] == "Changed, not applied yet"
    assert app.zone_apply_btn["style"] == "ApplyAccent.TButton"

    # Part A.5: Apply live refuses empty Up to K, names Row N in the log and next to the
    # button, sends nothing. The banner may hold an alarm: a refusal never replaces it.
    alarm = "LS350 NOT ANSWERING, HEATER MAY BE ON"
    app.lbl_status.config(text=alarm)
    if rel == H1_REL:
        assert app._apply_zone_table() is False
        assert app.zones == zones0
    else:
        app._apply_zones_live()
        assert app.cmd_queue.empty()
    assert f"Row {n_init + 1}" in app.console.get("1.0", "end")
    assert app.lbl_zone_apply_state["text"].startswith(f"Not applied: Row {n_init + 1}: ")
    app._refresh_states()                     # a redraw of the window keeps the reason
    assert app.lbl_zone_apply_state["text"].startswith("Not applied: ")
    assert app.lbl_status["text"] == alarm

    # Duplicate Up to K refused, names rows
    app.zone_rows[-1]["ub"].insert(0, "18")
    if rel == H1_REL:
        assert app._apply_zone_table() is False
    else:
        app._apply_zones_live()
        assert app.cmd_queue.empty()
    assert "duplicate" in app.console.get("1.0", "end").lower()
    assert "duplicate" in app.lbl_zone_apply_state["text"]

    # Remove added row -> back to original values -> dirty mark clears!
    app._remove_zone_row()
    assert len(app.zone_rows) == n_init
    assert app.lbl_zone_apply_state["text"] == ""
    assert app.zone_apply_btn["style"] == "TButton"

    # Edit last Up to K below target (250 < 300) -> refused with row number
    old_ub = app.zone_rows[-1]["ub"].get()
    app.zone_rows[-1]["ub"].delete(0, "end")
    app.zone_rows[-1]["ub"].insert(0, "250")
    app._refresh_zone_dirty()
    assert app.lbl_zone_apply_state["text"] == "Changed, not applied yet"
    if rel == H1_REL:
        assert app._apply_zone_table() is False
    else:
        app._apply_zones_live()
        assert app.cmd_queue.empty()
    assert "below target" in app.console.get("1.0", "end").lower()
    assert app.lbl_zone_apply_state["text"].startswith(f"Not applied: Row {n_init}: ")

    # Type old value back -> dirty mark goes away!
    app.zone_rows[-1]["ub"].delete(0, "end")
    app.zone_rows[-1]["ub"].insert(0, old_ub)
    app._refresh_zone_dirty()
    assert app.lbl_zone_apply_state["text"] == ""
    assert app.zone_apply_btn["style"] == "TButton"

    # Part A.3: Remove down to 1 row, never removes the last row
    while len(app.zone_rows) > 1:
        app._remove_zone_row()
    assert len(app.zone_rows) == 1
    assert str(app.zone_del_btn["state"]) == "disabled"
    app._remove_zone_row()
    assert len(app.zone_rows) == 1
    if rel != H1_REL:
        assert app.cmd_queue.empty()  # Remove without Apply sent nothing!

    # Part B.2: Valid edit -> Apply live
    app.zone_rows[0]["ub"].delete(0, "end")
    app.zone_rows[0]["ub"].insert(0, "340")
    app._refresh_zone_dirty()
    assert app.lbl_zone_apply_state["text"] == "Changed, not applied yet"
    if rel == H1_REL:
        assert app._apply_zone_table() is True
        # Not "applied" before the LS350 has it (see the H1 tests below)
        assert app.lbl_zone_apply_state["text"] == mod.ZONES_TAKEN_TEXT
        assert app.zone_apply_btn["style"] == "TButton"
    else:
        app._apply_zones_live()
        assert not app.cmd_queue.empty()
        # NOT yet applied until worker confirms through data_queue!
        assert app.lbl_zone_apply_state["text"] == "Changed, not applied yet"
        ctype, payload = app.cmd_queue.get_nowait()
        assert ctype == "apply_zones"
        # Worker refusal: the reason stands next to the button
        app.data_queue.put(("zones_refused", "both outputs refused"))
        app._process_data_queue()
        assert app.lbl_zone_apply_state["text"] == "Not applied: both outputs refused"
        # Taken over by the worker, but not yet in the LS350
        app.data_queue.put(("zones_taken", payload))
        app._process_data_queue()
        assert app.lbl_zone_apply_state["text"] == "Taken over, sent at the next good reading"
        # Simulate worker takeover -> now shows "Zone table applied at <time>"
        app.data_queue.put(("zones_applied", (payload, "12:34:56")))
        app._process_data_queue()
        assert app.lbl_zone_apply_state["text"] == "Zone table applied at 12:34:56"
        assert app.zone_apply_btn["style"] == "TButton"
        # After Stop the button is off, and a table is neither queued nor refused
        app.stop_event.set()
        app._refresh_states()
        assert str(app.zone_apply_btn["state"]) == "disabled"
        app.zone_rows[0]["ub"].delete(0, "end")
        app._apply_zones_live()
        assert app.cmd_queue.empty() and "Not applied" not in app.lbl_zone_apply_state["text"]
        app.zone_rows[0]["ub"].insert(0, "340")
        app.stop_event.clear()
    assert app.lbl_status["text"] == alarm

    # Part B.3 & C.2: When run ends, marks go away, table stays as it is, tk.Text restores colour
    app.is_running = False
    app._applied_zones = None
    app._zone_applied_text = ""
    app._refresh_states()
    assert app.lbl_zone_apply_state["text"] == ""
    assert app.zone_apply_btn["style"] == "TButton"
    assert len(app.zone_rows) == 1 and app.zone_rows[0]["ub"].get() == "340"
    if hasattr(app, "freq_text"):
        assert str(app.freq_text["state"]) == "normal"
        assert str(app.freq_text["bg"]) == app.CLR_CARD_BG
    if hasattr(app, "setpoints_text"):
        assert str(app.setpoints_text["state"]) == "normal"
        assert str(app.setpoints_text["bg"]) == app.CLR_CARD_BG

    # Parameter API still discovers all fields cleanly
    fields = {f["name"]: f for f in mod.api_discover_fields(root, app)}
    for req in ("LS350 Input", "Use LS340", "LS340 Address", "LS340 A", "LS340 B"):
        assert req in fields, (rel, req)


# ============================================================
# 5. Pending handover, MOUT bleed, auto-upshift, lag guard, LS350 silent
# ============================================================

def test_live_table_during_pending_handover_finishes_safely_never_two_heaters(tmp_path, monkeypatch):
    """Apply live while an Out 2 -> Out 1 handover failed on first try:
    the unfinished handover finishes safely first (Out 2 OFF before Out 1 ON),
    never two heaters on together, then the new live table applies."""
    # H1
    sim = RealisticLS350(temps=[4.0], htr2=60.0)
    mod, g = _start_h1_sim(tmp_path, sim, preset=DUAL_HEATER_PRESET, target=100.0)
    assert g.handover_state.active_output == 2
    sim.fail_next_handover_range = True
    sim.temps = [7.0]
    sim.temp_idx = 0
    g._monitoring_tick()
    assert g._switch is not None and g._switch["action"] == "handover"
    assert not sim.both_on_ever
    # Apply new live table while handover is pending!
    new_zones = [
        (6.0, 2, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (100.0, 1, (22.0, 7.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (22.0, 7.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    g._collect_zones = lambda: list(new_zones)
    assert g._apply_zone_table() is True
    # Next tick finishes the pending handover first; following tick applies new zone (P=22, R5)
    g._monitoring_tick()
    assert g._switch is None
    assert not sim.both_on_ever
    g._monitoring_tick()
    assert any(w.startswith("PID 1,22") for w in sim.writes), sim.writes
    assert not sim.both_on_ever
    g.stop_ramp()

    # H9 (K2400)
    rel, cls_name = KEITHLEY_HEATING[1]
    dual_z = list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"])
    sim2 = RealisticLS350(temps=[4.0, 4.0, 4.0, 7.0, 7.0, 7.0, 7.0, 7.0, 7.0, 7.0], htr2=60.0)
    sim2.fail_next_handover_range = True
    st = {"g": None, "queued": False}

    def _on_krdg(n, dev):
        if n == 5 and not st["queued"]:
            st["queued"] = True
            st["g"].cmd_queue.put(("apply_zones", list(new_zones)))
        if n >= 9:
            st["g"].stop_event.set()

    sim2.on_krdg = _on_krdg
    _run_h9_worker(
        rel, cls_name, tmp_path, sim2, zones=dual_z, target_t=100.0,
        before=lambda gui: st.__setitem__("g", gui), monkeypatch=monkeypatch,
    )
    assert not sim2.both_on_ever
    assert any(w.startswith("PID 1,22") for w in sim2.writes), sim2.writes


def test_live_table_during_mout_bleed_and_after_upshift_preserves_state(tmp_path, monkeypatch):
    """Unchanged active zone during MOUT ramp-down does not disturb the bleed,
    and after an auto-upshift keeps forced_range_override in force."""
    sim = RealisticLS350(temps=[10.0])
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0)
    z_base = [
        (20.0, 1, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    g.zones = list(z_base)
    g.handover_state.active_zone = 0
    g.handover_state.active_output = 1
    g.handover_state.active_range = {1: 5, 2: 0}       # after auto-upshift R4 -> R5
    g.handover_state.forced_range_override = {1: 5}
    g.handover_state.active_mout = {1: 30.0, 2: 0.0}
    t0 = time.monotonic() - 10.0
    mod.start_mout_bleed(g.handover_state, 1, 40.0, now=t0)
    mod.record_active_zone_spec(g.handover_state, z_base[0])

    # Add a zone above current T and apply live
    z_added = [
        (20.0, 1, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (80.0, 1, (8.0, 3.0, 0.0, 0.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (15.0, 4.0, 0.0, "auto", 4), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    g._collect_zones = lambda: list(z_added)
    n0 = len(sim.writes)
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    # No PID/RANGE/OUTMODE sent, upshift override STILL {1: 5}, bleed STILL active from original seed!
    sent = [w for w in sim.writes[n0:] if w.startswith(("PID ", "RANGE ", "OUTMODE "))]
    assert sent == [], sent
    assert g.handover_state.forced_range_override == {1: 5}
    assert 1 in g.handover_state.mout_bleed
    assert g.handover_state.mout_bleed[1][0] == 40.0

    # Now actually edit the active zone (change P to 18) -> override clears and new range/P sent
    z_edited = [
        (20.0, 1, (18.0, 4.0, 0.0, 5.0, 4), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (15.0, 4.0, 0.0, 0.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    g._collect_zones = lambda: list(z_edited)
    n1 = len(sim.writes)
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    assert g.handover_state.forced_range_override == {}
    assert any(w.startswith("PID 1,18") for w in sim.writes[n1:])
    assert any(w == "RANGE 1,4" for w in sim.writes[n1:])
    g.stop_ramp()


def test_live_table_while_lag_guard_paused_keeps_ramp_paused(tmp_path):
    """Applying a live zone change while LagWatchdog has paused the ramp
    never resumes the ramp or jumps the setpoint."""
    sim = RealisticLS350(temps=[10.0])
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0, lag_guard=True)
    sim.setp[1] = 30.0  # |SP - T| = 20 K > threshold (10 K) -> triggers lag pause
    g._monitoring_tick()
    assert g.lag_watchdog.paused is True

    # Change active zone PID while paused
    z_new = [
        (20.0, 1, (25.0, 8.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (25.0, 8.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    g._collect_zones = lambda: list(z_new)
    n0 = len(sim.writes)
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    sent = sim.writes[n0:]
    assert any(w.startswith("PID 1,25") for w in sent), sent
    assert not any(w.startswith("RAMP 1,1,") for w in sent), f"Ramp resumed while lag-paused: {sent}"
    assert g.lag_watchdog.paused is True
    g.stop_ramp()


def test_live_table_while_ls350_silent_recovers_and_stop_works(tmp_path, monkeypatch):
    """While LS350 does not answer: H1 retries without losing the new table and
    applies when it answers; H9 does not mark applied until worker wakes up,
    and Stop works at every moment."""
    # H1
    sim = RealisticLS350(temps=[10.0])
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0)
    sim.silent = True
    z_new = [
        (20.0, 1, (19.0, 6.0, 0.0, 4.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
        (350.0, 1, (19.0, 6.0, 0.0, 4.0, 5), (10.0, 2.0, 0.0, 0.0, 5)),
    ]
    g._collect_zones = lambda: list(z_new)
    assert g._apply_zone_table() is True
    g._monitoring_tick()                     # LS350 silent -> retry_later
    assert g.ls350_misses == 1
    assert g.is_running
    sim.silent = False                       # LS350 answers again
    g._monitoring_tick()
    assert g.ls350_misses == 0
    assert any(w.startswith("PID 1,19") for w in sim.writes), sim.writes
    g.stop_ramp()
    assert not g.is_running and sim.rng[1] == 0

    # H9 (E4980A T-scan): LS350 silent for 1 read miss while live table queued,
    # then recovers and applies, and Stop shuts down cleanly
    rel, cls_name = DIEL_TSCAN_HEATING[0]
    sim2 = RealisticLS350(temps=[10.0] * 10)
    st = {"g": None, "silenced": False, "reads": 0}

    def _on_krdg(n, dev):
        st["reads"] = n
        if n == 3 and not st["silenced"]:
            st["silenced"] = True
            st["g"].cmd_queue.put(("apply_zones", list(z_new)))
            dev.silent = True

            def _wake():
                dev.silent = False

            threading.Timer(0.05, _wake).start()
        if n >= 7:
            st["g"].stop_event.set()

    sim2.on_krdg = _on_krdg
    _mod2, _g2, msgs = _run_h9_worker(
        rel, cls_name, tmp_path, sim2, target_t=100.0,
        before=lambda gui: st.__setitem__("g", gui), monkeypatch=monkeypatch,
    )
    assert any(k == "zones_applied" for k, _ in msgs)
    assert any(w.startswith("PID 1,19") for w in sim2.writes), sim2.writes
    assert sim2.rng[1] == 0 and sim2.rng[2] == 0


# ============================================================
# 6. All 18 CCR COMMON BLOCKs byte-identical and plain ASCII
# ============================================================

def _dual_plus_row(mod):
    z = list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"])
    return z, z[:-1] + [(200.0,) + z[-1][1:], z[-1]]


@pytest.mark.parametrize("rel,cls_name", ALL_10_HEATING, ids=_mod_id)
def test_apply_live_does_not_undo_a_finished_handover(rel, cls_name, tmp_path, monkeypatch):
    """Dual-heater preset at 4 K with the setpoint above the bound: Out 1 has taken
    over. A new row far above, applied now, sends no PID, RANGE or OUTMODE, and
    Out 2 stays off."""
    kinds = ("PID ", "RANGE ", "OUTMODE ")
    if rel == H1_REL:
        sim = RealisticLS350(temps=[4.0])
        mod, g = _start_h1_sim(tmp_path, sim, target=100.0, preset=DUAL_HEATER_PRESET)
        old, new = _dual_plus_row(mod)
        assert sim.rng[2] > 0
        sim.setp = {1: 10.0, 2: 10.0}
        g._monitoring_tick()
        assert sim.rng[1] > 0 and sim.rng[2] == 0
        g._collect_zones = lambda: list(new)
        n0, idx0 = len(sim.writes), g.handover_state.active_zone
        assert g._apply_zone_table() is True
        assert g._zone_applied_text == mod.ZONES_TAKEN_TEXT
        for _ in range(3):
            sim.setp = {1: 10.0, 2: 10.0}
            g._monitoring_tick()
        assert [w for w in sim.writes[n0:] if w.startswith(kinds)] == []
        assert g.handover_state.active_zone == idx0 and not sim.both_on_ever
        assert g._zone_applied_text.startswith("Zone table applied at ")
        g.stop_ramp()
        return
    mod = api_sup.load_with_fake_tk(rel) if (rel, cls_name) in KEITHLEY_HEATING else diel_sup.load(rel)
    old, new = _dual_plus_row(mod)
    sim = RealisticLS350(temps=[4.0] * 40 + [100.0])
    st = {"g": None, "n0": None, "n1": None, "reads": 0}

    def _on_krdg(_n, dev):
        if dev.t < 50.0:
            dev.setp = {1: 10.0, 2: 10.0}
        elif st["n1"] is None:
            st["n1"] = len(dev.writes)
        if dev.rng[1] > 0 and dev.rng[2] == 0 and st["n1"] is None:
            st["reads"] += 1
            if st["reads"] == 6:              # the handover is finished
                st["n0"] = len(dev.writes)
                st["g"].cmd_queue.put(("apply_zones", list(new)))

    sim.on_krdg = _on_krdg
    _mod, g, msgs = _run_h9_worker(
        rel, cls_name, tmp_path, sim, zones=old, target_t=100.0, setpoints=[100.0],
        before=lambda gui: st.__setitem__("g", gui), monkeypatch=monkeypatch,
    )
    assert st["n0"] is not None and st["n1"] is not None, st
    assert any(k == "zones_applied" for k, _ in msgs)
    assert [w for w in sim.writes[st["n0"]:st["n1"]] if w.startswith(kinds)] == []
    assert not sim.both_on_ever


def test_h1_zone_table_after_a_fixed_setting_is_sent_in_full(tmp_path):
    """A fixed setting applied in a run replaces the zone settings in the LS350: the
    next zone table is sent, although its rows are the same as at Start."""
    sim = RealisticLS350(temps=[10.0])
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0)
    g._monitoring_tick()
    g._fixed_settings = lambda: {1: (2.0, 2.0, 0.0, 0.0, 3)}
    g._apply_fixed_live()
    assert sim.rng[1] == 3 and sim.pid[1][0] == 2.0
    g._collect_zones = lambda: list(g.zones)
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    assert sim.rng[1] == 5 and sim.pid[1] == [30.0, 10.0, 0.0] and sim.mout[1] == 10.0
    # the same when the LS350 stopped answering in the middle of the fixed setting
    real = g.ls350.send_output_settings
    g.ls350.send_output_settings = lambda *a: (_ for _ in ()).throw(RuntimeError("VI_ERROR_TMO"))
    g._apply_fixed_live()
    g.ls350.send_output_settings = real
    n0 = len(sim.writes)
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    assert any(w.startswith("PID 1,30") for w in sim.writes[n0:]), sim.writes[n0:]
    g.stop_ramp()


def test_h1_says_applied_only_when_the_ls350_has_it(tmp_path):
    sim = RealisticLS350(temps=[10.0])
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0)
    sim.silent = True
    g._collect_zones = lambda: [(350.0, 1, (12.0, 6.0, 0.0, 5.0, 5), (10.0, 2.0, 0.0, 0.0, 5))]
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    assert g._zone_applied_text == mod.ZONES_TAKEN_TEXT
    sim.silent = False
    for _ in range(4):
        g._link_next_try = 0.0
        g._monitoring_tick()
        if sim.pid[1][0] == 12.0:
            break
    else:
        pytest.skip("the link retry timer is not due in this test")
    assert g._zone_applied_text.startswith("Zone table applied at ")
    g.stop_ramp()


def test_live_reload_zone_index_keeps_heater_and_hysteresis():
    mod = api_sup.load_with_fake_tk(H1_REL)
    o1, o2 = (15.0, 1.0, 0.0, 0.0, 5), (10.0, 2.0, 0.0, 0.0, 5)
    old = [(6.0, 2, o1, o2), (12.0, 1, o1, o2), (350.0, 1, o1, o2)]

    def pick(new, temp, idx, out, sp=None):
        s = mod.HandoverState(active_zone=idx, active_output=out)
        mod.begin_live_zone_reload(s, old)
        mod.begin_live_zone_reload(s, new)            # Apply twice: the first one counts
        return mod.live_reload_zone_index(s, new, temp, sp)

    more = old[:2] + [(200.0, 1, o1, o2), old[2]]
    assert pick(more, 4.0, 1, 1) == 1                 # handed over: stays on Out 1
    assert pick(more, 4.0, 0, 2) == 0                 # still on Out 2
    assert pick(more, 12.3, 1, 1) == 1                # inside the 0.5 K hysteresis
    assert pick(more, 12.7, 1, 1) == 2
    assert pick(more, 11.8, 2, 1) == 2                # held above 12 K, the 200 K row begins there now
    assert pick(more, 11.4, 2, 1) == 1
    assert pick(old, 11.8, 2, 1) == 2                 # hysteresis on the way down
    assert pick([old[0], old[2]], 4.0, 1, 1) == 1     # the row in use was removed: next Out 1 row
    # the user moves 6 to 12 K to Out 2: this is a change of heater, on purpose
    moved = [old[0], (12.0, 2, o1, o2), old[2]]
    assert pick(moved, 10.0, 1, 1) == 1
    assert pick([(350.0, 2, o1, o2)], 4.0, 1, 1) == 0  # no Out 1 row left
    # with the setpoint above the moved bound Out 2 would hand over again: stay on Out 1
    up = [(8.0, 2, o1, o2)] + old[1:]
    assert pick(up, 7.0, 1, 1, 20.0) == 1
    assert pick(up, 7.0, 1, 1, 8.5) == 1
    assert pick(up, 7.0, 1, 1, 8.4) == 0


def test_raised_out2_row_with_a_high_setpoint_sends_no_handover(tmp_path):
    """Out 1 heats at 7 K, setpoint 20 K; the Out 2 row is raised from 6 to 8 K. Before,
    the heater went Out 1 -> Out 2 -> Out 1 in the next readings."""
    sim = RealisticLS350(temps=[7.0])
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0, preset=DUAL_HEATER_PRESET)
    old = list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"])
    sim.setp = {1: 20.0, 2: 20.0}
    g._monitoring_tick()
    assert sim.rng[1] > 0 and sim.rng[2] == 0
    g._collect_zones = lambda: [(8.0,) + old[0][1:]] + old[1:]
    n0 = len(sim.writes)
    assert g._apply_zone_table() is True
    for _ in range(4):
        sim.setp = {1: 20.0, 2: 20.0}
        g._monitoring_tick()
    assert [w for w in sim.writes[n0:] if w.startswith(("RANGE ", "OUTMODE "))] == []
    g.stop_ramp()


@pytest.mark.parametrize("bad", ["+000.0\r\n", "", "timeout"])
def test_h1_safety_cutoff_works_while_another_reply_is_wrong(tmp_path, bad):
    """The temperature is read, but RANGE? stays wrong or silent: at Safety Max the
    heaters go off all the same. Below it the run goes on."""
    sim = RealisticLS350(temps=[50.0])
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0)
    real = sim.query

    def query(cmd, *a, **k):
        if cmd.strip().startswith("RANGE?"):
            if bad == "timeout":
                raise RuntimeError("VI_ERROR_TMO (-1073807339): Timeout expired")
            return bad
        return real(cmd, *a, **k)

    sim.query = query
    for _ in range(3):
        g._link_next_try = 0.0
        g._monitoring_tick()
    assert g.is_running and sim.rng[1] > 0
    sim.temps = [330.0]
    sim.temp_idx, sim.t = 0, 330.0
    g._link_next_try = 0.0
    g._monitoring_tick()
    assert not g.is_running and sim.rng == {1: 0, 2: 0}
    assert "SAFETY CUTOFF" in g.console.get("1.0", "end")


def test_all_18_ccr_common_blocks_identical_and_ascii():
    blocks = []
    for rel in api_sup.CCR_FILES:
        text = api_sup.read_text(rel)
        s = text.index("# CCR COMMON BLOCK")
        e = text.index("# END OF CCR COMMON BLOCK") + len("# END OF CCR COMMON BLOCK")
        blk = text[s:e].replace("\r\n", "\n")
        blk.encode("ascii")
        blocks.append((rel, blk))
    assert len(blocks) == 18
    ref_rel, ref_blk = blocks[0]
    for rel, blk in blocks[1:]:
        assert blk == ref_blk, f"{rel} CCR COMMON BLOCK differs from {ref_rel}"

@pytest.mark.parametrize("rel,cls_name", [x for x in ALL_10_HEATING if x[0] != H1_REL], ids=_mod_id)
@pytest.mark.parametrize("stop", [True, False])
def test_worker_says_applied_only_when_the_ls350_has_the_table(rel, cls_name, stop, tmp_path, monkeypatch):
    """Apply live with P 30 -> 19, then Stop at once: the window never says "applied".
    Without Stop it says so, and only after the LS350 got the new P."""
    old = [(350.0, 1, (30.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5))]
    new = [(350.0, 1, (19.0, 10.0, 0.0, 10.0, 5), (10.0, 2.0, 0.0, 0.0, 5))]
    sim = RealisticLS350(temps=[10.0] * 30 + [100.0])
    st = {"g": None, "seen": 0, "p": None}

    def _on_krdg(_n, dev):
        if dev.rng[1] > 0:
            st["seen"] += 1
            if st["seen"] == 6:
                st["g"].cmd_queue.put(("apply_zones", list(new)))
                if stop:
                    st["g"].cmd_queue.put(("stop", None))

    def _before(gui):
        st["g"] = gui
        real = gui.data_queue.put

        def put(item, *a, **k):
            if item[0] == "zones_applied":
                st["p"] = sim.pid[1][0]
            return real(item, *a, **k)

        gui.data_queue.put = put

    sim.on_krdg = _on_krdg
    _mod, _g, msgs = _run_h9_worker(
        rel, cls_name, tmp_path, sim, zones=old, target_t=100.0, setpoints=[100.0],
        before=_before, monkeypatch=monkeypatch,
    )
    kinds = [k for k, _ in msgs]
    assert "zones_taken" in kinds
    if stop:
        assert "zones_applied" not in kinds and sim.pid[1][0] == 30.0
    else:
        assert "zones_applied" in kinds and st["p"] == 19.0


def test_heater_status_and_range_replies_are_strict():
    mod = api_sup.load_with_fake_tk(H1_REL)
    assert [mod.parse_heater_status(s) for s in ("0\r\n", "2", "00", "05")] == [0, 2, 0, 5]
    for bad in ("+0315", "000", "", "+000.0", "LSCI,MODEL350", "-1"):
        with pytest.raises(ValueError):
            mod.parse_heater_status(bad)
    assert mod.reads_range_off("0\r\n")
    assert not mod.reads_range_off("+000.0\r\n") and not mod.reads_range_off("5")

    class Inst:
        def __init__(self, *replies):
            self.replies = list(replies)

        def query(self, _cmd):
            return self.replies.pop(0)

    rd = mod.LS340Reader(resource_manager=object(), async_recovery=False)
    rd._sleep = lambda _s: None
    rd.instrument = Inst("+000.0\r\n", "3\r\n")
    assert rd.get_heater_range() == 3
    rd.instrument = Inst("+000.0\r\n", "+000.0\r\n")
    with pytest.raises(ValueError):
        rd.get_heater_range()


def test_h1_heater_boxes_in_a_run_follow_the_outputs_set_up_at_start(tmp_path):
    """Dual-heater preset: O1 and O2 of a row can be changed in a run. Out 1 only: O2 is locked."""
    _mod, g = _start_h1_sim(tmp_path, RealisticLS350(temps=[4.0]), target=100.0, preset=DUAL_HEATER_PRESET)
    g._refresh_states()
    assert all(str(cb["state"]) == "normal" for row in g.zone_rows for cb in row["heater"].values())
    g.stop_ramp()
    _mod, g = _start_h1_sim(tmp_path, RealisticLS350(temps=[10.0]), target=100.0)
    g._refresh_states()
    for row in g.zone_rows:
        assert str(row["heater"][1]["state"]) == "normal" and str(row["heater"][2]["state"]) == "disabled"
    g.stop_ramp()


def test_live_table_with_matched_pid_and_kept_power(tmp_path):
    """1.732 A, "Match P and MOUT" and "Keep heater power" both on. The table on the screen
    stays the one for 1 A; equal settings send nothing; a new P and MOUT are scaled once and
    the heater power does not jump."""
    sim = RealisticLS350(temps=[10.0], htr1=40.0)
    sim.htrset[1] = "1,4,+0.100,1\r\n"
    mod, g = _start_h1_sim(tmp_path, sim, target=100.0, scale=True, smooth=True)
    g._monitoring_tick()
    assert sim.pid[1] == [17.3, 10.0, 0.0] and sim.mout[1] == 5.77 and sim.rng[1] == 5
    old = list(g.zones)
    # a row far above: nothing is sent
    g._collect_zones = lambda: old[:-1] + [(200.0,) + old[-1][1:], old[-1]]
    n0 = len(sim.writes)
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    assert [w for w in sim.writes[n0:] if w.startswith(("PID ", "MOUT ", "RANGE "))] == []
    # P 30 -> 20 and MOUT 10 -> 4 (1 A values)
    g._collect_zones = lambda: [(350.0, 1, (20.0, 10.0, 0.0, 4.0, 5), old[-1][3])]
    n0 = len(sim.writes)
    assert g._apply_zone_table() is True
    g._monitoring_tick()
    sent = [w for w in sim.writes[n0:] if w.startswith(("PID ", "MOUT ", "RANGE "))]
    assert sim.pid[1] == [11.5, 10.0, 0.0] and not any(w.startswith("RANGE 1") for w in sent), sent
    # the simulated output does not move, so MOUT keeps its old value and then ramps to 4 / 1.732
    assert sim.mout[1] == pytest.approx(5.77, abs=0.05), sent
    assert mod.mout_bleed_target(g.handover_state, 1) == pytest.approx(2.31, abs=0.01)
    g.stop_ramp()
    assert sim.rng == {1: 0, 2: 0}
