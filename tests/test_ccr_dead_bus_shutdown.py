"""Shutdown on a dead GPIB bus: how long it takes, what it says, and the one
last-resort Interface Clear (IFC).

A simulated bus with a virtual clock stands in for PyVISA: an exchange that
times out costs the session's timeout. The ten Keithley CCR workers run on it
as they are (the bus dies in the middle of the run); the six LCR modules are
tested on their adapters. No hardware, no Tk window.
"""

import os
import queue
import sys
import threading
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k2400_ccr_test_support as S  # noqa: E402

K = "pica/keithley/"
DELTA = [K + "delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py",
         K + "delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py"]
KEITHLEY = DELTA + [
    K + "k2400/RT_K2400_CCR_T_Sensing_GUI.py",
    K + "k2400/RT_K2400_CCR_T_Control_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py",
    K + "k6221_2182/RT_K6221_K2182_CCR_T_Sensing_GUI.py",
    K + "k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py",
    K + "k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py",
    K + "k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py"]
E4980A = ["pica/keysight/" + n for n in (
    "Temprature_Scan_Passive_CCR_E4980A_GUI.py", "Temprature_Scan_CCR_E4980A_GUI.py",
    "Step_Frequency_Scan_CCR_E4980A_GUI.py")]
ALPHA = ["pica/novocontrol/" + n for n in (
    "Temprature_Scan_Passive_CCR_AlphaAN_GUI.py", "Temprature_Scan_CCR_AlphaAN_GUI.py",
    "Step_Frequency_Scan_CCR_AlphaAN_GUI.py")]
LAKE = ["pica/lakeshore/T_Sensing_CCR_GUI.py", "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py"]

SRC, NANO = "GPIB0::13::INSTR", "GPIB0::7::INSTR"
LS350, LS340 = "GPIB0::12::INSTR", "GPIB0::19::INSTR"


def _ids(rel):
    return os.path.basename(rel)[:-7]


def each(rels):
    return pytest.mark.parametrize("rel", rels, ids=_ids)


# ------------------------------------------------------------------- the bus

class Timeout(Exception):
    def __init__(self, what=""):
        super().__init__(f"VI_ERROR_TMO (-1073807339) {what}")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.now += seconds


class Device:
    """An instrument; its state outlives the sessions."""

    def __init__(self, replies, on=()):
        self.replies, self.on = dict(replies), set(on)
        self.log = []


class Session:
    def __init__(self, bus, addr, dev):
        self.bus, self.addr, self.dev, self.timeout = bus, addr, dev, 2000

    def _io(self, what):
        if self.addr in self.bus.dead:
            self.bus.clock.now += self.timeout / 1000.0
            raise Timeout(what)
        self.dev.log.append(what)

    def clear(self):
        self._io("<clear>")

    def write(self, cmd):
        self._io(cmd)
        up, on, r = cmd.upper(), self.dev.on, self.dev.replies
        if up == "SOUR:DELT:ARM":
            on.update(("armed", "out"))
        elif up == "SOUR:SWE:ABOR":
            on.discard("armed")
        elif up in ("OUTP OFF", "OUTPUT OFF", "SOUR:CLE:IMM", ":BIAS:STAT OFF"):
            on.discard("out")
        elif up in ("OUTP ON", ":OUTP ON", "OUTPUT ON"):
            on.add("out")
        elif up.startswith("RANGE "):
            n, _, code = up[6:].partition(",")
            r[f"RANGE? {n}"] = code
        elif up.startswith("OUTMODE "):
            r["OUTMODE? " + up[8]] = up[10:]
        elif up.startswith("TLIMIT "):
            ch, _, val = up[7:].partition(",")
            r[f"TLIMIT? {ch.strip()}"] = f"+{int(float(val)):04d}\r\n"

    def query(self, cmd):
        self.bus.on_query(self.addr, cmd)
        self._io(cmd)
        up = cmd.upper()
        if up == "SOUR:DELT:ARM?":
            return "1" if "armed" in self.dev.on else "0"
        if up in ("OUTP?", ":OUTP?", ":BIAS:STAT?"):
            return "1" if "out" in self.dev.on else "0"
        return self.dev.replies.get(cmd, "0")

    def read(self):                  # nothing is waiting
        self.bus.clock.now += self.timeout / 1000.0
        raise Timeout("<read>")

    def query_ascii_values(self, cmd):
        self.query(cmd)
        return [1e-3, 1e-3]

    def close(self):
        pass


class Interface:
    def __init__(self, bus, addr):
        self.bus, self.addr = bus, addr

    def send_ifc(self):
        self.bus.ifc.append(self.addr)
        if self.bus.ifc_helps:
            self.bus.dead.clear()

    def close(self):
        self.bus.closed_interfaces.append(self.addr)


class Bus:
    """The resource manager. dead: addresses that take nothing at all."""

    def __init__(self, devices, ifc_helps=False):
        self.clock, self.devices, self.ifc_helps = Clock(), devices, ifc_helps
        self.dead, self.ifc, self.closed_interfaces = set(), [], []
        self.on_query = lambda addr, cmd: None

    def open_resource(self, addr, **_kw):
        if addr.endswith("::INTFC"):
            return Interface(self, addr)
        return Session(self, addr, self.devices[addr])


def ls350_device():
    return Device({"*IDN?": S.LS350_IDN, "KRDG? A": "10.0", "INTYPE? A": "3,1,0,0,1,1",
                   "HTRSET? 1": "1,4,0,1", "HTRSET? 2": "1,4,0,1", "PID? 1": "1.6,4,0",
                   "PID? 2": "10,2,0", "OUTMODE? 3": "0,1,0", "OUTMODE? 4": "0,1,0"})


def ls340_device():
    return Device({"*IDN?": S.LS340_IDN, "KRDG? A": "45.5", "KRDG? B": "47.25"})


SOURCE_IDN = {"delta_mode": "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,A01",
              "k6221_2182": "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,A01",
              "k6517b": "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A01",
              "k2400": S.K2400_IDN, "k2400_2182": S.K2400_IDN}


# --------------------------------------------------------- whole worker runs

class K2400OnBus:
    """PyMeasure's Keithley2400 as far as the CCR modules use it."""

    def __init__(self, bus):
        self.connection = bus.open_resource(SRC)
        self.adapter = types.SimpleNamespace(connection=self.connection, close=lambda: None)
        self.write, self.ask = self.connection.write, self.connection.query

    def __getattr__(self, name):             # every other method: nothing to simulate
        return lambda *a, **k: None

    @property
    def id(self):
        return self.ask("*IDN?")

    @property
    def voltage(self):
        return float(self.ask(":READ?"))

    def enable_source(self):
        self.write("OUTPUT ON")

    def shutdown(self):                      # 0.15: asks first, then ramps, then off
        self.ask(":SOUR:FUNC?")
        self.write("OUTPUT OFF")


class StopOnFakeClock(threading.Event):
    """stop_event whose wait() runs on the fake clock. A passive run keeps
    trying a dead LS350 until Stop, so Stop is pressed at wait number `presses`."""

    def __init__(self, bus, presses=8, on_wait=None):
        super().__init__()
        self.bus, self.presses, self.on_wait, self.waits = bus, presses, on_wait, []

    def wait(self, timeout=None):
        self.bus.clock.sleep(timeout or 0)
        if not self.bus.dead:                # a start-up pause, not a retry
            return self.is_set()
        self.waits.append(timeout)
        if self.on_wait:
            self.on_wait(len(self.waits))
        if len(self.waits) >= self.presses:
            self.set()
        return self.is_set()


def run_worker(rel, monkeypatch, folder, dies, ifc_helps=False, after=6, guard="Enforce",
               ls350_at=LS350, on_wait=None, temps=None, **cfg_extra):
    """Run a Keithley CCR worker; at the LS350's KRDG? number `after` the
    addresses in `dies` stop answering for good."""
    mod = S.load(rel)
    no_error = {"*OPC?": "1", "SYST:ERR?": '0,"No error"', ":SYST:ERR?": '0,"No error"'}
    bus = Bus({SRC: Device({"*IDN?": SOURCE_IDN[rel.split("/")[2]], "SOUR:DELT:NVPR?": "1",
                            "SENSe:DATA:FRESh?": "+1.0E-03,+1.0E+00", ":READ?": "+1.000000E-03", **no_error}),
               NANO: Device({"*IDN?": S.K2182_IDN, **no_error}),
               ls350_at: ls350_device(), LS340: ls340_device()}, ifc_helps)
    monkeypatch.setattr(mod, "time", bus.clock)
    monkeypatch.setattr(mod, "_pyvisa", types.SimpleNamespace(ResourceManager=lambda: bus))
    if hasattr(mod, "Keithley2400"):
        monkeypatch.setattr(mod, "Keithley2400", lambda _addr: K2400OnBus(bus))
    ended = []                               # clock when the worker's finally: starts
    monkeypatch.setattr(mod, "set_keep_awake",
                        lambda on: None if on else ended.append(bus.clock.now))
    cls = next(c for c in vars(mod).values() if isinstance(c, type) and hasattr(c, "_run_worker"))
    g = object.__new__(cls)
    g.stop_event = StopOnFakeClock(
        bus, on_wait=on_wait and (lambda n: on_wait(bus, n)))
    g.worker_done = threading.Event()
    g.cmd_queue, g.data_queue = queue.Queue(), queue.Queue()
    g._heater_problems = []
    reads = []

    def on_query(addr, cmd):
        if addr == ls350_at and cmd == "KRDG? A":
            reads.append(1)
            if temps:
                bus.devices[addr].replies[cmd] = f"{temps(len(reads)):.3f}"
            if len(reads) == after:
                bus.dead.update(ls350_at if a == LS350 else a for a in dies)
            if len(reads) == after + 12:     # the run goes on if only the LS340 died
                g.stop_event.set()
    bus.on_query = on_query
    base = types.SimpleNamespace(base_cfg=lambda n, **kw: dict({
        'sample': "S", 'current': 1e-6, 'current_ma': 1e-3, 'compliance': 10.0, 'source_v': 10.0,
        'terminals': "Rear", 'wires': 4, 'sense_mode': "4-Wire", 'delay': 0.2, 'input': "A",
        'k_visa': SRC, 'k2182_visa': NANO, 'ls350_visa': ls350_at, 'ls340_visa': LS340,
        'label_a': "a", 'label_b': "b", 'filepath': str(folder / n)}, **kw))
    if "T_Control" in rel:
        cfg = S.ctrl_cfg(base, mod, "run.csv")
    else:
        cfg = S.sens_cfg(base, mod, "run.csv",
                         guard=next(x for x in mod.GUARD_MODES if x.startswith(guard)))
    cfg.update(cfg_extra)
    g._run_worker(cfg)
    msgs = []
    while not g.data_queue.empty():
        msgs.append(g.data_queue.get_nowait())
    r = types.SimpleNamespace(
        bus=bus, g=g, msgs=msgs, took=bus.clock.now - ended[0],
        log="\n".join(str(p) for k, p in msgs if k in ("log", "error")),
        src=bus.devices[SRC], ls350=bus.devices[ls350_at])
    assert g.worker_done.is_set() and len(reads) >= after, r.log
    return r


ALL_GPIB = (SRC, NANO, LS350, LS340)


@each(KEITHLEY)
def test_dead_bus_gets_one_ifc_and_is_reported_in_time(rel, monkeypatch, tmp_path):
    r = run_worker(rel, monkeypatch, tmp_path, ALL_GPIB)
    assert r.bus.ifc == ["GPIB0::INTFC"] == r.bus.closed_interfaces, r.log
    assert r.took < 25.0, (r.took, r.log)
    assert r.log.count("LAST RESORT") == 1 and "on GPIB0" in r.log
    assert r.log.count("OFF is still NOT confirmed after the interface clear") == 2, r.log
    assert "Shutdown clean" not in r.log and "verified OFF" not in r.log
    assert any(p.startswith(("RANGE", "LS350")) for p in r.g._heater_problems)
    if rel in DELTA:
        assert "CRITICAL: K6221 OFF was NOT confirmed" in r.log and r.g._k6221_problems


@each(KEITHLEY)
def test_ifc_frees_the_bus_and_both_are_confirmed_off(rel, monkeypatch, tmp_path):
    r = run_worker(rel, monkeypatch, tmp_path, ALL_GPIB, ifc_helps=True)
    assert r.bus.ifc == ["GPIB0::INTFC"] and r.took < 25.0
    assert not r.src.on, r.src.log[-6:]                              # current / HV off
    assert r.ls350.replies["RANGE? 1"] == r.ls350.replies["RANGE? 2"] == "0"
    assert r.log.count("OFF confirmed by read-back after the interface clear.") == 2, r.log
    assert "NOT confirmed" not in r.log
    assert not r.g._heater_problems and not getattr(r.g, "_k6221_problems", None)


@each(KEITHLEY)
@pytest.mark.parametrize("dies", [(LS340,), (SRC,), (LS350,), (SRC, LS340), (LS350, LS340)],
                         ids=["LS340", "source", "LS350", "source+LS340", "LS350+LS340"])
def test_no_ifc_unless_both_primary_instruments_are_dead(rel, dies, monkeypatch, tmp_path):
    r = run_worker(rel, monkeypatch, tmp_path, dies)
    assert r.bus.ifc == [] and "LAST RESORT" not in r.log, r.log
    if dies == (LS340,):
        assert not [m for m in r.msgs if m[0] == "error"], r.log
    if SRC not in dies:
        assert not r.src.on                                          # still turned off
    if LS350 not in dies:
        assert r.ls350.replies["RANGE? 1"] == r.ls350.replies["RANGE? 2"] == "0"
        assert not r.g._heater_problems
    else:
        assert r.g._heater_problems


@each(KEITHLEY)
@pytest.mark.parametrize("ls350_at", ["GPIB1::12::INSTR", "TCPIP0::192.168.0.12::INSTR"],
                         ids=["other_board", "not_gpib"])
def test_no_ifc_unless_both_are_on_one_board(rel, ls350_at, monkeypatch, tmp_path):
    r = run_worker(rel, monkeypatch, tmp_path, (SRC, LS350), ls350_at=ls350_at)
    assert r.bus.ifc == [] and r.g._heater_problems


@each([r for r in KEITHLEY if "Sensing" in r])
def test_no_ifc_when_no_heater_command_was_due(rel, monkeypatch, tmp_path):
    # "Warn only": no RANGE 0 is sent at the end, so none can have failed.
    r = run_worker(rel, monkeypatch, tmp_path, ALL_GPIB, guard="Warn")
    assert r.bus.ifc == [] and "Shutdown clean" not in r.log


# ------------------------------- passive: a dead link never ends the run

PASSIVE_KEITHLEY = [r for r in KEITHLEY if "Sensing" in r]


def _rows(folder):
    lines = (folder / "run.csv").read_text(encoding="utf-8").splitlines()
    return [x for x in lines if x[:2] == "20"]


@each(PASSIVE_KEITHLEY)
def test_passive_run_waits_for_the_ls350_and_goes_on(rel, monkeypatch, tmp_path):
    r = run_worker(rel, monkeypatch, tmp_path, (LS350,),
                   on_wait=lambda bus, n: bus.dead.clear() if n == 4 else None)
    assert r.g.stop_event.waits[:4] == [1, 2, 5, 10], r.g.stop_event.waits
    assert "LS350 answers again after 4 tries" in r.log
    assert not [m for m in r.msgs if m[0] == "error"], r.log
    assert not r.g._heater_problems and not r.src.on       # the end still works


@each(PASSIVE_KEITHLEY)
def test_passive_run_retries_a_dead_ls350_until_stop(rel, monkeypatch, tmp_path):
    r = run_worker(rel, monkeypatch, tmp_path, (LS350,))
    assert r.g.stop_event.waits == [1, 2, 5, 10, 30, 60, 60, 60]
    assert not [m for m in r.msgs if m[0] == "error"], r.log


@each(PASSIVE_KEITHLEY)
def test_passive_run_logs_temperature_while_the_meter_is_dead(rel, monkeypatch, tmp_path):
    r = run_worker(rel, monkeypatch, tmp_path, (SRC, NANO))
    assert not [m for m in r.msgs if m[0] == "error"], r.log
    assert "T is still logged" in r.log
    assert len([x for x in _rows(tmp_path) if "NaN" in x]) >= 3
    assert "K2400 output ON" not in r.log.split("T is still logged")[1]   # nothing re-armed


# ------------------------------- heating: handover while the ramp is paused

DUAL_HEATER_PRESET = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"


@each([r for r in KEITHLEY if "T_Control" in r])
@pytest.mark.parametrize("ticked", [True, False], ids=["lag_guard_on", "lag_guard_off"])
def test_handover_never_jumps_to_the_target(rel, ticked, monkeypatch, tmp_path):
    """The lag guard pauses the ramp, then the zone table changes the heater
    output. The setpoint must stay held; it used to go straight to the target."""
    monkeypatch.setattr(sys.modules[__name__], "ls350_device", _lagging_ls350)
    mod = S.load(rel)
    r = run_worker(rel, monkeypatch, tmp_path, (), after=80, lag_guard=ticked,
                   zones=list(mod.CCR_ZONE_PRESETS[DUAL_HEATER_PRESET]["zones"]),
                   preset_name=DUAL_HEATER_PRESET,
                   temps=lambda n: 4.0 + 0.25 * n)
    sent = r.ls350.log
    assert any(w.startswith("RANGE 1,") and not w.endswith(",0") for w in sent), sent
    ramp, jumps, held = "", [], 0
    for w in sent:
        if w.startswith("RAMP 1,"):
            ramp = w
        elif w == "SETP 1,300.000" and not ramp.startswith("RAMP 1,1,"):
            jumps.append(w)
        elif w == "SETP 1,25.000":
            held += 1
    assert not jumps and held, sent
    assert ("paused ramp" in r.log) == ticked


@each([r for r in KEITHLEY if "T_Control" in r])
def test_lag_guard_resumes_both_heaters_of_a_zone(rel, monkeypatch, tmp_path):
    monkeypatch.setattr(sys.modules[__name__], "ls350_device", _lagging_ls350)
    mod = S.load(rel)
    zones = [list(z) for z in mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"]]
    both = next(k for k, outs in mod.HEATER_OUTPUTS.items() if set(outs) == {1, 2})
    for z in zones:
        z[1] = both
    r = run_worker(rel, monkeypatch, tmp_path, (), after=80, lag_guard=True,
                   zones=zones, temps=lambda n: 4.0 + 0.25 * n)
    assert "paused ramp" in r.log and "resumed ramp" in r.log, r.log
    for n in (1, 2):
        assert _held_then_resumed(r.ls350.log, n), r.ls350.log


def _held_then_resumed(sent, n):
    """RAMP on, then off, then on again for output n, in this order."""
    states = [w.split(",")[1] for w in sent if w.startswith(f"RAMP {n},")]
    return "101" in "".join(states)


@each([r for r in KEITHLEY if "T_Control" in r])
@pytest.mark.parametrize("lost", ["RAMP 2,0,0", "RAMP 2,1,1"], ids=["pause", "resume"])
def test_a_lost_lag_guard_write_is_sent_again(rel, lost, monkeypatch, tmp_path):
    monkeypatch.setattr(sys.modules[__name__], "ls350_device", _lagging_ls350)
    mod = S.load(rel)
    zones = [list(z) for z in mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"]]
    both = next(k for k, outs in mod.HEATER_OUTPUTS.items() if set(outs) == {1, 2})
    for z in zones:
        z[1] = both
    state, real = {"n": 0}, mod.LS350Control.set_ramp_paused

    def flaky(self, output, paused, *a, **k):
        if output == 2 and paused == lost.endswith("0,0") and not state["n"]:
            state["n"] = 1
            raise IOError("write lost")
        return real(self, output, paused, *a, **k)
    monkeypatch.setattr(mod.LS350Control, "set_ramp_paused", flaky)
    r = run_worker(rel, monkeypatch, tmp_path, (), after=80, lag_guard=True,
                   zones=zones, temps=lambda n: 4.0 + 0.25 * n)
    assert state["n"] and "trying again" in r.log
    assert _held_then_resumed(r.ls350.log, 2), r.ls350.log


def _lagging_ls350(_real=ls350_device):
    dev = _real()
    dev.replies.update({"SETP? 1": "25.000", "SETP? 2": "25.000"})
    return dev


# ----------------------------------------------- K6221 + LS350 without an IFC

def _ls350(mod, bus):
    ls = mod.LS350Control(resource_manager=bus, sleep_fn=bus.clock.sleep)
    ls.connect(LS350, timeout_ms=5000)
    return ls


@each(DELTA)
def test_k6221_and_ls350_off_take_less_than_20_s_on_a_dead_bus(rel, monkeypatch):
    mod = S.load(rel)
    bus = Bus({SRC: Device({}, on=("armed", "out")), LS350: ls350_device()})
    monkeypatch.setattr(mod, "time", bus.clock)
    monkeypatch.setattr(mod, "LS_COMMAND_GAP_S", 0.05)
    ls, k = _ls350(mod, bus), bus.open_resource(SRC)
    bus.dead = {SRC, LS350}
    t0 = bus.clock.now
    status, problems = mod.shutdown_k6221_delta(k, bus, SRC)
    ls_problems = ls.safe_off()
    assert bus.clock.now - t0 < 20.0
    assert status == "not_confirmed" and mod.k6221_bus_dead(status, problems)
    assert mod.k6221_shutdown_report(status, problems)[0].startswith("CRITICAL: K6221 OFF was NOT")
    assert ls.bus_dead is True and bus.ifc == []
    assert {p.split()[1][0] for p in ls_problems if p.startswith("RANGE")} == {"1", "2"}


class DeadSession(Session):
    """This session is lost; the instrument and the bus are fine."""

    def _io(self, what):
        self.bus.clock.now += self.timeout / 1000.0
        raise Timeout(what)


class NoWrites(Session):
    def _io(self, what):
        if what != "<clear>":
            raise Timeout(what)


def test_safe_off_reopens_a_dead_session_on_a_live_bus(monkeypatch):
    mod = S.load(DELTA[0])
    bus = Bus({LS350: ls350_device()})
    monkeypatch.setattr(mod, "time", bus.clock)
    ls, dev = _ls350(mod, bus), bus.devices[LS350]
    dev.replies["RANGE? 1"] = "5"
    ls.lakeshore = DeadSession(bus, LS350, dev)
    assert ls.safe_off() == [] and ls.bus_dead is False
    assert dev.replies["RANGE? 1"] == "0" and "MOUT 2,0" in dev.log


def test_safe_off_is_not_dead_while_a_device_clear_gets_through(monkeypatch):
    mod = S.load(DELTA[0])
    bus = Bus({LS350: ls350_device()})
    monkeypatch.setattr(mod, "time", bus.clock)
    ls = _ls350(mod, bus)
    bus.open_resource = lambda addr: NoWrites(bus, addr, None)
    ls.lakeshore = bus.open_resource(LS350)
    assert len(ls.safe_off()) >= 2 and ls.bus_dead is False


# ---------------------------------------------------------------- LCR meters

def _lcr_shutdown(rel, monkeypatch, dead, ifc_helps=False):
    """The shutdown steps of the LCR workers on the module's real adapter."""
    mod = S.load(rel)
    meter = Device({"MBK": "OK", "ACV=0": "OK", "ZCONSPL=0": "OK"}, on=("out",))
    bus = Bus({SRC: meter, LS350: ls350_device()}, ifc_helps)
    monkeypatch.setattr(mod, "time", bus.clock)
    ls = _ls350(mod, bus)
    a = object.__new__(mod.AnalyzerPanel.ADAPTER)
    a.params = {'lcr_visa': SRC}
    a.backend = object.__new__(getattr(mod, "LCR_Backend", None) or mod.AlphaAN_Backend)
    a.backend.instrument = bus.open_resource(SRC)
    a.backend.instrument.timeout = 60000                             # as during a run
    a.backend.has_opt001 = True
    a.backend._task_may_be_running = a.backend._alpha_rebooting = False
    bus.dead = set(dead)
    t0, logs = bus.clock.now, []
    ls_probs = mod.safe_shutdown(ls350=ls)
    a_probs = list(a.close() or ())
    a_probs, ls_probs, sent = mod.last_resort_ifc(
        ls, a.off_again(), a_probs, ls_probs, log_fn=logs.append)
    return types.SimpleNamespace(bus=bus, meter=meter, a_probs=a_probs, ls_probs=ls_probs,
                                 sent=sent, log="\n".join(logs), took=bus.clock.now - t0)


@each(E4980A + ALPHA)
def test_lcr_meter_and_ls350_dead(rel, monkeypatch):
    r = _lcr_shutdown(rel, monkeypatch, (SRC, LS350))
    assert r.sent and r.bus.ifc == ["GPIB0::INTFC"] and r.took < 25.0, r.took
    assert r.a_probs and r.ls_probs and r.log.count("still NOT confirmed") == 2
    r = _lcr_shutdown(rel, monkeypatch, (SRC, LS350), ifc_helps=True)
    assert r.sent and r.a_probs == r.ls_probs == []
    assert r.log.count("OFF confirmed by read-back") == 2
    assert (":BIAS:STAT OFF" if rel in E4980A else "ACV=0") in r.meter.log


@each(E4980A + ALPHA)
@pytest.mark.parametrize("dead", [(), (SRC,), (LS350,)], ids=["none", "meter", "LS350"])
def test_lcr_meter_or_ls350_alone_gets_no_ifc(rel, dead, monkeypatch):
    r = _lcr_shutdown(rel, monkeypatch, dead)
    assert not r.sent and r.bus.ifc == []
    assert bool(r.ls_probs) is (LS350 in dead) and bool(r.a_probs) is (SRC in dead)
    if SRC not in dead:
        assert (":BIAS:STAT OFF" if rel in E4980A else "ZCONSPL=0") in r.meter.log


@each(E4980A + ALPHA)
def test_lcr_workers_send_it_after_both_shutdowns(rel):
    gui = S.gui_part(rel)
    end = gui[gui.rindex("probs = safe_shutdown("):]
    assert (end.index("analyzer.close()") < end.index("last_resort_ifc(")
            < end.index("SHUTDOWN WARNINGS"))
    assert "ls350, analyzer.off_again()" in end


# ---------------------------------------------------------- the rules in code

@each(KEITHLEY + E4980A + ALPHA + LAKE)
def test_last_resort_ifc_is_one_function_and_never_for_the_ls340(rel):
    import ast
    text, gui = S.read_text(rel), S.gui_part(rel)
    block = text[:text.index(S.END)]
    assert block.count("send_ifc()") == 1
    reader = block[block.index("class LS340Reader"):block.index("def safe_shutdown(")]
    assert "INTFC" not in reader and "last_resort_ifc" not in reader
    # Lake Shore-only modules have one primary instrument: never called there.
    calls = sum(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "last_resort_ifc"
        for n in ast.walk(ast.parse(gui))
    )
    assert calls == (0 if rel in LAKE else 1)


def test_wrong_input_never_raises_and_never_sends():
    mod = S.load(DELTA[0])
    P = mod.PrimaryOff
    ls = types.SimpleNamespace(bus_dead=True, address=LS350, rm=None)
    alive = types.SimpleNamespace(bus_dead=False, address=LS350, rm=None)
    for ls350, source in ((None, P("X", SRC, True)), (ls, None), (ls, P("X", "", True)),
                          (ls, P("X", SRC, False)), (alive, P("X", SRC, True))):
        assert mod.last_resort_ifc(ls350, source, ["a"], ["b"], log_fn=str) == (["a"], ["b"], False)
    logs = []                                    # no VISA at all: said, not raised
    assert mod.last_resort_ifc(ls, P("X", SRC, True), ["a"], ["b"], log_fn=logs.append)[2] is False
    assert "could not be sent" in logs[0]
    assert [mod.gpib_board(a) for a in (
        SRC, "GPIB::10", "gpib2::1::INSTR", "USB0::1::INSTR", "", None)] == [0, 0, 2, None, None, None]


@pytest.mark.parametrize("clear_ok, fails, commands, query, expected", [
    (True, (), ("SOUR:SWE:ABOR", "SOUR:CLE:IMM"), "SOUR:DELT:ARM?", 3500),   # it needs 2.4 s after an abort
    (True, ("SOUR:CLE:IMM",), ("SOUR:SWE:ABOR", "SOUR:CLE:IMM"), "SOUR:DELT:ARM?", 1000),
    (True, ("SOUR:SWE:ABOR", "SOUR:CLE:IMM"), ("SOUR:SWE:ABOR", "SOUR:CLE:IMM"), "SOUR:DELT:ARM?", 1000),
    (True, (), ("OUTP OFF",), "OUTP?", 1500),                 # others: as before, the heaters come next
    (True, ("OUTP OFF",), ("OUTP OFF",), "OUTP?", 1000),
    (False, (), (), "MBK", 1000)])                            # Alpha: the checks switch it off
def test_only_the_delta_question_waits_longer_and_only_if_the_6221_is_alive(
        clear_ok, fails, commands, query, expected):
    mod = S.load(DELTA[0])
    assert mod.DEAD_BUS_TIMEOUT_MS == 1000
    seen = []

    class Inst:
        timeout = 2000

        def clear(self):
            if not clear_ok:
                raise Timeout("clear")

        def write(self, cmd):
            if cmd in fails:
                raise Timeout(cmd)

        def query(self, cmd):
            seen.append(self.timeout)
            return "0"

        def close(self):
            pass
    item = mod.PrimaryOff("X", SRC, True, commands, ((query, lambda r: r == "0"),))
    mod.off_on_fresh_session(types.SimpleNamespace(open_resource=lambda a: Inst()), item, lambda s: None)
    assert seen == [expected]
