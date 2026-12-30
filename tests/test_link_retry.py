"""LINK-RETRY-1 and HANDOVER-RETRY-1 (23 Dec 2026).

A lost link never ends a run: the 42 non-CCR LS350/LS340 programs share the
LINK RETRY BLOCK, the CCR heating programs have their own loop. Simulated
instruments and a fake clock only; no hardware, no window.
"""
import glob
import importlib.util
import math
import os
import queue
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import test_ccr_dead_bus_shutdown as D  # noqa: E402

START, END = "# === LINK RETRY BLOCK", "# === end of LINK RETRY BLOCK"


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _with_block():
    out = {}
    for path in glob.glob(os.path.join(ROOT, "pica", "**", "*.py"), recursive=True):
        text = _read(path)
        if START in text:
            out[os.path.relpath(path, ROOT).replace("\\", "/")] = text[text.index(START):text.index(END)]
    return out


BLOCKS = _with_block()


def load(rel):
    name = "link_retry_" + os.path.basename(rel)[:-3]
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def ids(rel):
    return os.path.basename(rel)[:-7]


def test_all_copies_of_the_block_are_the_same():
    assert len(BLOCKS) == 42, sorted(BLOCKS)
    assert len(set(BLOCKS.values())) == 1


# ------------------------------------------------------------- the block itself

class VisaIOError(Exception):
    pass


class Clock:
    """Stands in for the time module of a program."""

    def __init__(self):
        self.now, self.sleeps, self.on_sleep = 1000.0, [], None

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.now += seconds
        self.sleeps.append(seconds)
        if self.on_sleep:
            self.on_sleep(self.now)

    def __getattr__(self, name):
        import time
        return getattr(time, name)


class Lake:
    """A 350 or 340 that answers except while the clock is inside an outage."""

    def __init__(self, clock, model="350", temp=lambda t: 100.0):
        self.clock, self.model, self.temp = clock, model, temp
        self.sent, self.ranges, self.outages, self.timeout, self.closed = [], {}, [], 10000, False
        self.after = {}            # nth KRDG? -> outage length

    def _io(self, cmd):
        if any(a <= self.clock.now < b for a, b in self.outages):
            self.clock.now += self.timeout / 1000.0
            raise VisaIOError(f"VI_ERROR_TMO {cmd}")
        self.sent.append(cmd)

    def write(self, cmd):
        self._io(cmd)
        if cmd.startswith("RANGE "):
            n, _, code = cmd[6:].rpartition(",")
            self.ranges[n or "1"] = code

    def query(self, cmd):
        n = sum(c.startswith("KRDG?") for c in self.sent) + 1
        if cmd.startswith("KRDG?") and n in self.after:
            self.outages.append((self.clock.now, self.clock.now + self.after.pop(n)))
        self._io(cmd)
        if cmd == "*IDN?":
            return f"LSCI,MODEL{self.model},1234567,1.0"
        if cmd.startswith("KRDG?"):
            return f"{self.temp(self.clock.now):+.4f}"
        if cmd.startswith("RANGE?"):
            return self.ranges.get(cmd[6:].strip() or "1", "0")
        return "0"

    def clear(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture(params=["pica/lakeshore/T_Sensing_L350_GUI.py"])
def block(request, monkeypatch):
    mod = load(request.param)
    clock = Clock()
    monkeypatch.setattr(mod, "time", clock)
    return types.SimpleNamespace(mod=mod, clock=clock)


def test_waits_grow_and_the_command_is_sent_again(block):
    lake, logs, back = Lake(block.clock), [], []
    link = block.mod.arm_link(lake, "Lake Shore 350", lambda: False, True, logs.append,
                              lambda: back.append(1))
    lake.outages.append((block.clock.now, block.clock.now + 200))
    link.write("SETP 1,50")
    assert lake.sent == ["*IDN?", "SETP 1,50"] and lake.timeout == 10000
    assert back == [1] and link.gaps == 1 and link.tries == 0
    assert "If its heater is on, it stays on" in logs[0] and "answers again" in logs[-1]
    waits = [link_wait for link_wait in _pauses(block, Lake(block.clock), 10)]
    assert waits == [1, 2, 5, 10, 30, 60, 60, 60, 60, 60]


def _pauses(block, lake, n):
    link = block.mod.arm_link(lake, "Lake Shore 350", lambda: False, True, lambda t: None)
    return [link._pause("x") for _ in range(n)]


def test_stop_ends_a_wait_and_an_ended_run_gets_one_try(block):
    lake, stop = Lake(block.clock), []
    lake.outages.append((0, 1e9))
    link = block.mod.arm_link(lake, "Lake Shore 350", lambda: bool(stop), True, lambda t: None)
    block.clock.on_sleep = lambda now: stop.append(1) if now > 1100 else None
    with pytest.raises(block.mod.LinkDown):
        link.query("KRDG? A")
    assert block.clock.now < 1120
    block.mod.end_link(link)
    before = block.clock.now
    with pytest.raises(VisaIOError):        # the heater-off at the end: fails at once
        link.write("RANGE 1,0")
    assert block.clock.now - before <= 10


def test_garbled_and_foreign_replies_are_not_taken(block):
    lake, replies = Lake(block.clock), ["LSCI,MODEL350,1,1", "+77.5"]
    real = lake.query
    lake.query = lambda cmd: replies.pop(0) if cmd == "KRDG? A" and replies else real(cmd)
    link = block.mod.arm_link(lake, "Lake Shore 350", lambda: False, True, lambda t: None)
    assert link.query("KRDG? A") == "+77.5" and link.gaps == 1
    lake.model = "340"
    assert "MODEL340" in link._answers()


def test_a_real_fault_is_not_retried(block):
    lake = Lake(block.clock)
    lake.query = MagicMock(side_effect=RuntimeError("refused"))
    link = block.mod.arm_link(lake, "Lake Shore 350", lambda: False, True, lambda t: None)
    with pytest.raises(RuntimeError):
        link.query("KRDG? A")


def test_a_lost_session_is_opened_again(block, monkeypatch):
    old, new = Lake(block.clock), Lake(block.clock)
    old.outages.append((0, 1e9))
    rm = MagicMock()
    rm.ResourceManager.return_value.open_resource.return_value = new
    monkeypatch.setattr(block.mod, "pyvisa", rm)
    link = block.mod.arm_link(old, "Lake Shore 350", lambda: False, True, lambda t: None,
                              address="GPIB0::12::INSTR")
    assert float(link.query("KRDG? A")) == 100.0
    assert link.session is new and old.closed and new.timeout == 10000


def test_window_thread_never_waits(block):
    lake, calls, resumed, stop = Lake(block.clock), [], [], []
    lake.outages.append((block.clock.now, block.clock.now + 40))
    link = block.mod.arm_link(lake, "Lake Shore 350", lambda: bool(stop), False, lambda t: None)
    with pytest.raises(block.mod.LinkDown) as err:
        link.query("KRDG? A")
    link.try_later(err.value, lambda ms, fn: calls.append((ms, fn)), lambda: resumed.append(1))
    assert not block.clock.sleeps
    pauses = []
    while calls:
        ms, fn = calls.pop()
        pauses.append(ms)
        block.clock.now += ms / 1000
        fn()
    assert pauses == [1000, 2000, 5000, 10000, 30000] and resumed == [1]
    link.try_later("x", lambda ms, fn: calls.append((ms, fn)), lambda: resumed.append(1))
    stop.append(1)
    calls.pop()[1]()
    assert resumed == [1] and not calls


def test_silent_meter_gives_nan_and_is_asked_less_often(block):
    asked, logs = [], []

    def ask():
        asked.append(block.clock.now)
        raise VisaIOError("TMO")
    meter = block.mod.MeterRetry("K2400", logs.append)
    for _ in range(400):
        assert math.isnan(meter.read(ask))
        block.clock.now += 1
    assert len(asked) < 15 and any("temperature is still logged" in t for t in logs)
    block.clock.now += 60
    assert meter.read(lambda: 5.0) == 5.0 and meter.misses == 0


def test_a_source_that_lost_its_power_never_gives_a_reading(block):
    state = {"out": "1"}
    meter = block.mod.MeterRetry(
        "K2182", lambda t: None,
        check=lambda: block.mod.source_is_on(lambda c: state["out"], "K2400"))
    assert meter.read(lambda: 1e-3) == 1e-3
    state["out"] = "0"
    meter.recheck()                          # what a controller gap does
    assert math.isnan(meter.read(lambda: 0.0))
    state["out"] = "1"
    block.clock.now += 100
    assert meter.read(lambda: 2e-3) == 2e-3


# --------------------------------------- programs that measure on the Tk thread

class Root:
    def __init__(self, clock):
        self.clock, self.jobs, self.n = clock, [], 0

    def after(self, ms, fn=None, *a):
        self.n += 1
        self.jobs.append((self.clock.now + ms / 1000, self.n, fn, a))
        return self.n

    def after_cancel(self, job):
        self.jobs = [j for j in self.jobs if j[1] != job]

    def run(self, until):
        while self.jobs and min(self.jobs)[0] <= until:
            job = min(self.jobs, key=lambda j: j[:2])
            self.jobs.remove(job)
            self.clock.now = max(self.clock.now, job[0])
            job[2](*job[3])


TK = [r for r in BLOCKS if any(x in r for x in ("/k2400/", "/k2400_2182/", "/k6221_2182/"))]


@pytest.mark.parametrize("rel", TK, ids=ids)
@pytest.mark.parametrize("dead", ["controller", "meter"])
def test_tk_program_goes_on_after_an_outage(rel, dead, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "messagebox", MagicMock())
    heating = "T_Control" in rel
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    back_cls = next(v for k, v in vars(mod).items() if k.startswith(("RT_Backend", "VT_Backend")))
    gui_cls = next(v for k, v in vars(mod).items() if k.startswith(("RT_GUI", "VT_GUI")))
    b = object.__new__(back_cls)
    b.lakeshore, b.control_input, b.last_compliance_tripped, b.last_current_a = lake, "A", False, 0.0
    meter_dead = []

    def volts(*_a):
        if meter_dead and meter_dead[0] <= clock.now < meter_dead[1]:
            raise VisaIOError("TMO")
        return 1e-3
    b.k2400 = MagicMock(ask=lambda c: "1" if "OUTP" in c else "0")
    type(b.k2400).voltage = property(volts)
    b.k6221 = MagicMock(query=lambda c: "1" if "OUTP" in c else "0")
    b.k2182 = MagicMock()
    b.read_k2182 = volts
    if hasattr(mod, "read_k2182_voltage"):
        monkeypatch.setattr(mod, "read_k2182_voltage", volts)
    g = object.__new__(gui_cls)
    logs, rows = [], []
    root = Root(clock)
    for name in ("canvas", "ax_main", "line_main", "stop_button", "start_button"):
        setattr(g, name, MagicMock())
    g.backend, g.root, g.log = b, root, logs.append
    g._write_row = rows.append
    g._refresh_plot = lambda *a, **k: None
    g.set_ui_state = lambda **k: None
    g._rescue_pending_rows = lambda: None
    g._beep = lambda *a: None
    g.start_time, g._loop_after_id, g.last_htr_error = clock.now, None, 0
    g.data_storage = {'temperature': [], 'voltage': [], 'resistance': []}
    g.params = {'current_ma': 1.0, 'delay_s': 2.0, 'rate': 1.0, 'cutoff': 300.0, 'end_temp': 290.0,
                'start_temp': 100.0, 'ls_visa': "", 'sensor': "A"}
    if heating:
        g.experiment_state = 'ramping'
    else:
        g.is_running = True
    g._arm_link()
    root.after(0, g._experiment_loop)
    root.run(1020)
    n0 = len(rows)
    assert n0 >= 5, logs
    if dead == "controller":
        lake.outages.append((clock.now, clock.now + 600))
    else:
        meter_dead[:] = [clock.now, clock.now + 600]
    root.run(1600)
    during = rows[n0:]
    if dead == "controller":
        assert not during
        assert any("not answering" in t for t in logs)
    else:
        assert len(during) > 100 and all("nan" in str(r) for r in during), during[:3]
    root.run(1800)
    assert len(rows) > n0 + 20 and "nan" not in str(rows[-1]), logs[-5:]
    assert not any(c.startswith("RANGE ") for c in lake.sent)       # heater not touched
    assert not mod.messagebox.showerror.called
    if heating:                                                     # and the end still works
        g.params['end_temp'] = 101.0
        root.run(1900)
        assert g.experiment_state == 'idle' and lake.ranges.get("1") == "0", logs[-5:]


@pytest.mark.parametrize("rel", [r for r in TK if "T_Control" in r], ids=ids)
def test_ramp_start_is_sent_again_whole(rel, monkeypatch):
    """The link dies between two commands of the ramp start: afterwards the
    setpoint is pinned to a fresh T before the ramp and the heater go on."""
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    real, hit = lake.write, []

    def write(cmd):
        if cmd.startswith("RAMP 1,1") and not hit:
            hit.append(1)
            lake.outages.append((clock.now, clock.now + 600))
        real(cmd)
    lake.write = write
    back_cls = next(v for k, v in vars(mod).items() if k.startswith(("RT_Backend", "VT_Backend")))
    gui_cls = next(v for k, v in vars(mod).items() if k.startswith(("RT_GUI", "VT_GUI")))
    b = object.__new__(back_cls)
    b.lakeshore, b.control_input = lake, "A"
    b.k2400 = b.k6221 = b.k2182 = MagicMock()
    g = object.__new__(gui_cls)
    root = Root(clock)
    g.backend, g.root, g.log, g._loop_after_id = b, root, lambda t: None, None
    g.experiment_state = 'ramping_setup'
    g.params = {'end_temp': 290.0, 'rate': 1.0, 'ls_visa': ""}
    g._arm_link()
    root.after(0, g._experiment_loop)
    while g.experiment_state == 'ramping_setup':
        root.run(min(root.jobs)[0])
    sent = [c for c in lake.sent if c.split(" ")[0] in ("RAMP", "SETP", "RANGE")]
    last = sent[len(sent) - 1 - sent[::-1].index("RAMP 1,0,0"):]
    assert [c.split(" ")[0] for c in last] == ["RAMP", "SETP", "RAMP", "SETP", "RANGE"], sent
    assert float(last[1].split(",")[1]) > 109            # T after the outage, not before
    assert not any(c.startswith("RANGE") for c in sent[:-1])


# ------------------------------------- programs that measure on a worker thread

def _drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


class StopEvent:
    """threading.Event on the fake clock."""

    def __init__(self, clock):
        self.clock, self.on = clock, False

    def is_set(self):
        return self.on

    def set(self):
        self.on = True

    def clear(self):
        self.on = False

    def wait(self, timeout=None):
        if not self.on:
            self.clock.sleep(timeout or 0)
        return self.on


MONITORS = [r for r in BLOCKS if "/T_Sensing_L" in r]


@pytest.mark.parametrize("rel", MONITORS, ids=ids)
def test_temp_monitor_logs_until_stop(rel, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: t / 10)
    lake.after[5] = 900
    g = object.__new__(mod.TempMonitorGUI)
    g.backend = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("Lakeshore3")))
    g.backend.instrument = lake
    g._stop_event, g.data_queue, g.root = StopEvent(clock), queue.Queue(), Root(clock)
    g.is_running, g._delay_s, g.start_time = True, 2.0, clock.now
    g.params = {'delay': 2.0, 'sensor': "A"}
    g.log = lambda t: None
    clock.on_sleep = lambda now: setattr(g, "is_running", now < 2200)
    g._measurement_worker()
    out = _drain(g.data_queue)
    assert not [x for x in out if isinstance(x, Exception)]
    out = [x for x in out if not isinstance(x, str)]
    assert len([x for x in out if x[0] > 910]) > 50
    for row in out:                          # each T belongs to its own time
        assert abs(row[1] - (row[0] + 1000) / 10) < 0.5, row


AC = [r for r in BLOCKS if "RT_AC_" in r]


@pytest.mark.parametrize("rel", AC, ids=ids)
@pytest.mark.parametrize("dead", ["controller", "meter"])
def test_ac_program_goes_on_after_an_outage(rel, dead, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    heating = "T_Control" in rel
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    th_cls = next(v for k, v in vars(mod).items() if k.startswith("Lakeshore3"))
    g = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("ACResistance")))
    th = g.thermometer = object.__new__(th_cls)
    th.instrument, th.channel, th.address, th.output = lake, "A", "", 1
    g.io_lock, g.data_queue, g.stop_requested = threading.RLock(), queue.Queue(), False
    g.source, g.detector, g.start_time = MagicMock(), MagicMock(), clock.now
    g.source.instrument.query = lambda c: "1"
    g.last_htr_error = 0
    g._prepare_instruments = lambda: "file"
    g._apply_drive = lambda *a: None
    g._auto_functions = lambda *a, **k: False
    g._set_keep_awake = lambda on: None
    points, dead_until = [], [0]

    def measure(f, i):
        if clock.now < dead_until[0]:
            raise VisaIOError("TMO")
        return dict(resistance=1.0, magnitude=1.0, voltage=1.0, spread=0.0, count=1, locked_hz=f,
                    x=1.0, y=0.0, r_volts=1.0, theta=0.0, problems=[])
    g._measure_point = measure

    def emit(point, f, ip, ir, temperature):
        points.append((clock.now, temperature, point['resistance']))
        if len(points) == 5:
            if dead == "controller":
                lake.outages.append((clock.now, clock.now + 600))
            else:
                dead_until[0] = clock.now + 600
        if len(points) > 5 and clock.now > 1900:
            g.stop_requested = True
    g._emit_point = emit
    clock.on_sleep = lambda now: setattr(g, "stop_requested", g.stop_requested or now > 4000)
    g.params = {'frequency': 13.0, 'current_peak': 1e-3, 'settle': 0.0, 'temperature': {
        'interval': 2.0, 'stop_low': 1.0, 'stop_high': 390.0, 'start_temp': 100.0, 'end_temp': 390.0,
        'cutoff': 395.0, 'rate': 1.0, 'stabilise_window': 5.0, 'heater_range': "High"},
        'compliance': 1.0}
    if heating:
        if "High" not in mod.HEATER_RANGE_CODES:
            g.params['temperature']['heater_range'] = next(iter(mod.HEATER_RANGE_CODES))
    g._run_worker()
    events = _drain(g.data_queue)
    assert [e for e in events if e[0] == 'done'] and not [e for e in events if e[0] == 'failed'], events[-4:]
    late = [p for p in points if p[0] > 1700]
    assert len(late) > 20 and not math.isnan(late[-1][2])
    for t, temperature, _r in points:
        assert abs(temperature - (100 + (t - 1000) / 60.0)) < 0.3, (t, temperature)
    if dead == "meter":
        assert len([p for p in points if math.isnan(p[2])]) > 50
    if heating:
        assert lake.ranges["1"] == "0"       # off at the end


K65 = [r for r in BLOCKS if "RT_K6517B" in r]


@pytest.mark.parametrize("rel", K65, ids=ids)
@pytest.mark.parametrize("dead", ["controller", "meter", "stop"])
def test_k6517b_program_goes_on_after_an_outage(rel, dead, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    ls = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("Lakeshore3")))
    ls.instrument, ls.control_input = lake, "A"
    b = object.__new__(mod.Combined_Backend)
    b._lock, b.lakeshore = threading.RLock(), ls
    b.params = {'delay': 2.0, 'start_temp': 100.0, 'end_temp': 390.0, 'rate': 1.0, 'cutoff': 395.0,
                'source_voltage': 10.0, 'sensor': "A"}
    dead_until = [0]

    def ohms(_self):
        if clock.now < dead_until[0]:
            raise VisaIOError("TMO")
        return 1e9
    b.keithley = MagicMock(ask=lambda c: "1")
    type(b.keithley).resistance = property(ohms)
    g = object.__new__(mod.Integrated_RT_GUI)
    g.backend, g.data_queue, g.root = b, queue.Queue(), Root(clock)
    g.stop_event, g.start_time = StopEvent(clock), clock.now
    g.is_stabilizing, g.is_running = "T_Control" in rel, "T_Control" not in rel
    g.current_heater_range = "off"
    g._check_heater_status = lambda q: None
    g.log = lambda t: None

    def tick(now):
        if now > 1030 and not lake.outages and not dead_until[0]:
            if dead == "meter":
                dead_until[0] = now + 600
            else:
                lake.outages.append((now, now + 600))
        if now > (1200 if dead == "stop" else 1900):
            g.stop_event.set()
    clock.on_sleep = tick
    g._measurement_worker()
    out = _drain(g.data_queue)
    assert not [x for x in out if isinstance(x, Exception)], out[-3:]
    rows = [x for x in out if isinstance(x, tuple)]
    assert len(rows) >= 5
    if dead != "stop":
        assert not math.isnan(rows[-1][3]) and len(rows) > 60
    if dead == "meter":
        assert len([r for r in rows if math.isnan(r[3])]) > 50


DELTA_S = [r for r in BLOCKS if "Delta_RT" in r and "Sensing" in r]


@pytest.mark.parametrize("rel", DELTA_S, ids=ids)
@pytest.mark.parametrize("dead", ["controller", "meter"])
def test_delta_sensing_goes_on_after_an_outage(rel, dead, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    b = object.__new__(mod.Combined_Backend)
    b.lakeshore, b.params = lake, {'apply_current': 1e-3, 'sensor': "A"}
    dead_until = [0]

    def ask(cmd):
        if clock.now < dead_until[0]:
            raise VisaIOError("TMO")
        return "1" if "ARM?" in cmd else "1.0E-3,1.0"
    b.keithley = MagicMock(query=ask)
    g = object.__new__(mod.MeasurementAppGUI)
    g.backend, g.data_queue, g.log = b, queue.Queue(), lambda t: None
    g.is_running, g.stop_event, g.start_time, g._run_id = True, StopEvent(clock), clock.now, 1

    def tick(now):
        if now > 1010 and not lake.outages and not dead_until[0]:
            if dead == "meter":
                dead_until[0] = now + 600
            else:
                lake.outages.append((now, now + 600))
        if now > 1800:
            g.stop_event.set()
            g.is_running = False
    clock.on_sleep = tick
    g._measurement_worker(1, g.data_queue)
    out = _drain(g.data_queue)
    assert not [x for x in out if isinstance(x, Exception)], out[-3:]
    rows = [x for x in out if isinstance(x, tuple)]
    assert len(rows) > 100 and not math.isnan(rows[-1][1])
    assert (len([r for r in rows if math.isnan(r[1])]) > 50) == (dead == "meter")


STEPS = [r for r in BLOCKS if "_Step_GUI" in r]


@pytest.mark.parametrize("rel", STEPS, ids=ids)
@pytest.mark.parametrize("stop", [False, True], ids=["back", "stopped"])
def test_step_program_waits_and_turns_the_heater_off_at_stop(rel, stop, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = Lake(clock, "340" if "L340" in rel else "350")
    backend = mod.Lakeshore_Backend()
    msgs = []
    g = object.__new__(next(v for k, v in vars(mod).items()
                            if isinstance(v, type) and hasattr(v, "_hardware_worker_loop")))
    g.backend, g.is_running = backend, True
    g._put_gui_msg = lambda kind, **kw: msgs.append((kind, kw))
    g._close_data_file = g._close_data_files = lambda: None
    g.setpoint_lock, g.setpoint_floats = threading.Lock(), [100.0]
    g.params = {"ls_visa": "", "approach_side": "", "max_temp": 390.0, "adaptive": False, "rate": 1.0,
                "heater_range": "5", "dwell": 10.0, "delay": 1.0, "tol": 0.5, "input": "A"}

    def connect(_addr):
        backend.lakeshore = lake
        lake.outages.append((clock.now, clock.now + 600))
        backend.idn = f"LSCI,MODEL{lake.model},1,1"
        return backend.idn
    backend.connect = connect
    backend.prepare_loop = lambda inp: (
        {"input": inp}, 1, {"sp_limit": 400.0, "max_current": 4, "max_range": 5})
    seen = []

    def ramp(*a, **k):                       # reached only once the link is back
        seen.append(clock.now)
        raise RuntimeError("end of test")
    backend.configure_ramp = g._apply_dynamic_pid = ramp
    if hasattr(mod, "capped_rate"):
        monkeypatch.setattr(mod, "capped_rate", lambda *a: (1.0, ""))
    clock.on_sleep = lambda now: setattr(g, "is_running", not (stop and now > 1100))
    g._hardware_worker_loop()
    done = [kw for k, kw in msgs if k == "worker_done"][0]
    if stop:
        assert not seen and done["had_error"] is False and done["heater_confirmed"] is False
        assert clock.now < 1200
    else:
        assert seen and seen[0] > 1600 and done["heater_confirmed"]
        assert lake.ranges["1"] == "0"


TSCAN = [r for r in BLOCKS if "Temprature_Scan" in r]


@pytest.mark.parametrize("rel", TSCAN, ids=ids)
@pytest.mark.parametrize("dead", ["controller", "meter", "stop"])
def test_heated_tscan_goes_on_after_an_outage(rel, dead, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    alpha = "Alpha" in rel
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    ls = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("Lakeshore3")))
    ls.instrument, ls.control_input = lake, "A"
    b = object.__new__(mod.Combined_Backend)
    b.lakeshore, b.lcr, b.SAFETY_KILL_TEMP_K = ls, MagicMock(), 350.0
    b.params = {'delay': 0.0, 'lcr_visa': "", 'start_temp': 100.0, 'end_temp': 112.0, 'rate': 1.0,
                'cutoff': 340.0, 'sensor': "A"}
    dead_until = [0]

    def measure(f, *_a):
        clock.sleep(0.5)
        if clock.now < dead_until[0]:
            raise VisaIOError("TMO")
        return (1.0, 1.0, f, 2, None) if alpha else (1.0, 1.0, 0)
    b.lcr.measure_point = b.lcr.perform_measurement = measure
    b.lcr.initialize_instrument = lambda p: measure(1.0)

    def idn(_cmd):
        if clock.now < dead_until[0]:
            raise VisaIOError("TMO")
        return "METER"
    monkeypatch.setattr(mod, "pyvisa", MagicMock())
    mod.pyvisa.ResourceManager.return_value.open_resource.return_value.query = idn
    g = object.__new__(mod.Integrated_CT_GUI)
    g.backend, g.data_queue, g.stop_event = b, queue.Queue(), StopEvent(clock)
    g.is_stabilizing, g.is_running, g.frequencies, g.start_time = True, False, [1e3, 1e4], clock.now
    g._check_heater_status = lambda *a: None

    def tick(now):
        if now > 1030 and not lake.outages and not dead_until[0]:
            if dead == "meter":
                dead_until[0] = now + 300
            else:
                lake.outages.append((now, now + 300))
        if now > (1100 if dead == "stop" else 4000):
            g.stop_event.set()
    clock.on_sleep = tick
    g._measurement_worker()
    out = _drain(g.data_queue)
    assert not [x for x in out if isinstance(x, Exception) or (isinstance(x, tuple) and x[0] == 'ERROR')], out[-2:]
    cycles = [x[1] for x in out if isinstance(x, tuple) and x[0] == 'CYCLE']
    assert cycles
    if dead == "stop":
        assert "COMPLETE" not in out and clock.now < 1150
        return
    assert out[-1] == "COMPLETE", out[-3:]
    points = [p for c in cycles for p in c['points']]
    assert not math.isnan(points[-1][2])
    if dead == "meter":
        lost = [p for p in points if math.isnan(p[2])]
        assert lost and all(math.isfinite(p[0]) for p in lost)


PYRO = [r for r in BLOCKS if "Pyroelectric" in r]


@pytest.mark.parametrize("rel", PYRO, ids=ids)
def test_pyro_worker_waits_without_holding_the_window(rel, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "pyvisa", types.SimpleNamespace(
        errors=types.SimpleNamespace(VisaIOError=VisaIOError)))
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    lake.after[5] = 600
    b = object.__new__(mod.PyroelectricBackend)
    b._lock, b.lakeshore, b.control_input = threading.RLock(), lake, "A"
    b.params = {'safety_cutoff': 390.0, 'end_temp': 300.0, 'rate': 1.0}
    b.keithley = MagicMock(current=1e-12)
    g = object.__new__(mod.PyroelectricAppGUI)
    g.backend, g.root, g.log = b, Root(clock), lambda t: None
    g.data_queue, g.stop_event, g.is_running = queue.Queue(), StopEvent(clock), True
    g.experiment_state = 'ramping'
    clock.on_sleep = lambda now: g.stop_event.set() if now > 1900 else None
    g._measurement_worker()
    rows = [x for x in _drain(g.data_queue) if x is not None and not isinstance(x, str)]
    assert not [x for x in rows if isinstance(x, Exception)]
    assert len(rows) > 50 and all(math.isfinite(r[0]) for r in rows)


RANGE = [r for r in BLOCKS if "RangeControl" in r]


@pytest.mark.parametrize("rel", RANGE, ids=ids)
def test_range_control_tries_later_and_keeps_the_heater(rel, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = Lake(clock, "340" if "L340" in rel else "350")
    g = object.__new__(mod.TempControlGUI)
    b = g.backend = object.__new__(next(v for k, v in vars(mod).items() if k.startswith("Lakeshore3")))
    b.lakeshore = lake
    g.root, g.poll_job, g.is_running, g.stable_since = Root(clock), None, True, 5.0
    g.params, g.run_outputs = {'input': "A"}, (1,)
    g._set_status = MagicMock()
    logs = []
    g.log = logs.append
    resumed = []
    g._poll_tick = lambda: resumed.append(clock.now)
    g._arm_link()
    lake.outages.append((clock.now, clock.now + 100))
    g._monitoring_tick()
    g.root.run(1090)
    assert not resumed and g.is_running
    g.root.run(1300)
    assert len(resumed) == 1 and g.stable_since is None
    assert not any(c.startswith("RANGE ") for c in lake.sent)
    assert "NOT ANSWERING" in g._set_status.call_args.args[0]


# ------------------------------------- CCR heating: a command lost at the switch

CTRL = [r for r in D.KEITHLEY if "T_Control" in r]


def _switch_run(rel, monkeypatch, tmp_path, fail_at, long_gap):
    """Run through the 6 K crossover and lose the fail_at-th exchange with the
    LS350 after the handover began (RANGE 2,0 while Out 2 heats)."""
    state = {"n": None, "lost": None, "both": []}
    real = D.Session._io

    def _io(self, what):
        dev = self.dev
        if self.addr == D.LS350:
            on = [n for n in "12" if dev.replies.get(f"RANGE? {n}", "0") not in ("0", "")]
            if len(on) == 2:
                state["both"].append(what)
            if state["n"] is None and what == "RANGE 2,0" and on == ["2"]:
                state["n"] = 0
            if state["n"] is not None and state["lost"] is None:
                state["n"] += 1
                if state["n"] == fail_at:
                    state["lost"] = what
                    if long_gap:
                        self.bus.dead.add(D.LS350)
                        state["back"] = self.bus.clock.now + 100
                    else:
                        if state.get("late"):
                            real(self, what)
                        raise D.Timeout(what)
        return real(self, what)
    monkeypatch.setattr(D.Session, "_io", _io)

    def on_wait(bus, _n):
        if bus.clock.now >= state.get("back", math.inf):
            bus.dead.discard(D.LS350)
    dual = "CCR Dual-Heater (Out 2 < 6 K -> Out 1, starting point)"
    mod = D.S.load(rel)
    r = D.run_worker(rel, monkeypatch, tmp_path, (), after=70, on_wait=on_wait,
                     zones=list(mod.CCR_ZONE_PRESETS[dual]["zones"]),
                     preset_name=dual,
                     temps=lambda n: 4.0 + 0.1 * n)
    return r, state


@pytest.mark.parametrize("rel", CTRL, ids=ids)
@pytest.mark.parametrize("long_gap", [False, True], ids=["one_lost", "link_down_100s"])
def test_lost_command_at_the_heater_switch_is_finished_safely(rel, long_gap, monkeypatch, tmp_path):
    # every command of the switch in one program, every 5th in the others (1 s each)
    for fail_at in range(1, 24, 1 if "Delta" in rel else 5):
        with monkeypatch.context() as mp:
            folder = tmp_path / f"{fail_at}"
            folder.mkdir()
            r, state = _switch_run(rel, mp, folder, fail_at, long_gap)
        where = (fail_at, state["lost"], r.log[-1500:])
        assert state["lost"], where
        assert not [m for m in r.msgs if m[0] == "error"], where
        assert not state["both"], where                          # never both heaters on
        assert "HANDOVER handover_O2_to_O1" in r.log, where
        on1 = [i for i, c in enumerate(r.ls350.log) if c.startswith("RANGE 1,") and c != "RANGE 1,0"]
        off2 = [i for i, c in enumerate(r.ls350.log) if c == "RANGE 2,0"]
        assert on1 and min(i for i in off2 if i > 20) < on1[-1], where
        assert r.ls350.replies["RANGE? 1"] == r.ls350.replies["RANGE? 2"] == "0"      # end: off


@pytest.mark.parametrize("rel", CTRL, ids=ids)
@pytest.mark.parametrize("dies", [(D.SRC,), (D.LS350,)], ids=["meter", "controller"])
def test_ccr_heating_never_gives_up(rel, dies, monkeypatch, tmp_path):
    r = D.run_worker(rel, monkeypatch, tmp_path, dies)
    assert not [m for m in r.msgs if m[0] == "error"], r.log
    if dies == (D.LS350,):
        assert r.g.stop_event.waits == [1, 2, 5, 10, 30, 60, 60, 60]
        assert "ITS HEATER MAY BE ON" in r.log and r.g._heater_problems


# ------------------------- 6517B CCR: the readings come back after a miss

K65_CCR = [r for r in D.KEITHLEY if "RT_K6517B" in r]


def _ohms(folder):
    """The resistance column of a run ("NaN" for a missed reading)."""
    lines = [x for x in _read(folder / "run.csv").splitlines() if x and x[0] not in '#"']
    col = next(i for i, name in enumerate(lines[0].split(",")) if name.startswith("Resistance"))
    return [x.split(",")[col] for x in lines[1:]]


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_reads_again_after_one_missed_reading(rel, monkeypatch, tmp_path):
    """The output check after a miss used .ask(), which a PyVISA session does
    not have: it failed every time and the rest of the run was NaN."""
    real, seen = D.Session.query, []

    def query(self, cmd):
        if cmd == ":READ?":
            seen.append(cmd)
            if len(seen) == 3:
                raise D.Timeout(cmd)
        return real(self, cmd)
    monkeypatch.setattr(D.Session, "query", query)
    r = D.run_worker(rel, monkeypatch, tmp_path, ())
    ohms = _ohms(tmp_path)
    assert ohms.count("NaN") == 1 and ohms[-1] != "NaN", (ohms, r.log)
    assert "no attribute" not in r.log


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_reads_again_after_an_ls350_outage(rel, monkeypatch, tmp_path):
    r = D.run_worker(rel, monkeypatch, tmp_path, (D.LS350,),
                     on_wait=lambda bus, n: bus.dead.clear() if n == 4 else None)
    assert "LS350 answers again after 4 tries" in r.log
    ohms = _ohms(tmp_path)
    assert len(ohms) > 3 and "NaN" not in ohms, (ohms, r.log)


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
@pytest.mark.parametrize("reading", ["+1.000000E-03", "+1.000000E-03OHMS,+0000012.5SECS,+00003RDNG#"],
                         ids=["bare", "with_units"])
def test_k6517b_late_reply_is_never_saved_as_a_resistance(reading, rel, monkeypatch, tmp_path):
    """A reply that comes after its timeout stays in the 6517B until it is read
    or the device is cleared (6517B reference manual, p. 10-3). Left there,
    every answer is one question late and the "1" of :OUTP? is saved as 1 ohm."""
    real_query, real_clear = D.Session.query, D.Session.clear
    late, seen, clears = [], [], []

    def query(self, cmd):
        reply = real_query(self, cmd)
        if self.addr != D.SRC:
            return reply
        late.append(reading if cmd == ":READ?" else reply)
        if cmd == ":READ?":
            seen.append(cmd)
            if len(seen) == 3:
                raise D.Timeout(cmd)
        return late.pop(0)

    def clear(self):
        real_clear(self)
        if self.addr == D.SRC:
            clears.append(1)
            late.clear()
    monkeypatch.setattr(D.Session, "read", lambda self: late.pop(0))
    monkeypatch.setattr(D.Session, "query", query)
    monkeypatch.setattr(D.Session, "clear", clear)
    r = D.run_worker(rel, monkeypatch, tmp_path, ())
    ohms = _ohms(tmp_path)
    good = {float(x) for x in ohms if x != "NaN"}
    assert good == {1e-3}, (good, r.log)          # the simulated 6517B reads 1e-3 only
    # The late reply is read, not cleared: a clear may switch the source off.
    assert not clears and ohms.count("NaN") == 1 and ohms[-1] != "NaN", (ohms, r.log)


class _LateReplies:
    """A 6517B that keeps a reply that came too late until it is read or the
    device is cleared: every later answer is one question late."""

    READING = "+1.000000E-03OHMS,+0000012.5SECS,+00003RDNG#"

    def __init__(self, monkeypatch, times_out, clears_fail=0):
        """times_out(cmd, n): True if the n-th question cmd gets no answer in time."""
        self.asked, self.late, self.clears, self.sent = {}, [], 0, []
        real_query, real_clear = D.Session.query, D.Session.clear

        def query(session, cmd):
            reply = real_query(session, cmd)
            if session.addr != D.SRC:
                return reply
            self.sent.append(cmd)
            n = self.asked[cmd] = self.asked.get(cmd, 0) + 1
            self.late.append(self.READING if cmd == ":READ?" else reply)
            if times_out(cmd, n):
                raise D.Timeout(cmd)
            return self.late.pop(0)

        def clear(session):
            real_clear(session)
            if session.addr == D.SRC:
                self.clears += 1
                if self.clears <= clears_fail:
                    raise D.Timeout("<clear>")
                self.late.clear()
        monkeypatch.setattr(D.Session, "query", query)
        monkeypatch.setattr(D.Session, "clear", clear)
        monkeypatch.setattr(D.Session, "read", lambda session: self.late.pop(0))


def _good(ohms):
    return {float(x) for x in ohms if x != "NaN"}


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_late_reply_of_the_setup_is_not_the_first_resistance(rel, monkeypatch, tmp_path):
    """0,"No error" of a :SYST:ERR? that timed out was saved as 0 ohm."""
    k = _LateReplies(monkeypatch, lambda cmd, n: cmd == ":SYST:ERR?")
    r = D.run_worker(rel, monkeypatch, tmp_path, ())
    ohms = _ohms(tmp_path)
    assert _good(ohms) == {1e-3} and "NaN" not in ohms, (ohms, r.log)
    assert k.clears == 0 and r.g._source_suspect is False


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_normal_run_sends_no_extra_command(rel, monkeypatch, tmp_path):
    k = _LateReplies(monkeypatch, lambda cmd, n: False)
    r = D.run_worker(rel, monkeypatch, tmp_path, ())
    # One :OUTP? after the source went on, one at the end of the run.
    assert k.sent == ["*IDN?"] * 5 + [":SYST:ERR?", ":OUTP?"] + [":READ?"] * k.asked[":READ?"] + [":OUTP?"], k.sent
    assert k.clears == 0 and _good(_ohms(tmp_path)) == {1e-3}, r.log


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_comes_back_after_more_than_three_missed_readings(rel, monkeypatch, tmp_path):
    _LateReplies(monkeypatch, lambda cmd, n: cmd == ":READ?" and 3 <= n <= 7)
    r = D.run_worker(rel, monkeypatch, tmp_path, (), after=120, delay=1.0)
    ohms = _ohms(tmp_path)
    assert "K6517B not answering" in r.log                # past 3 misses: longer waits
    assert _good(ohms) == {1e-3} and ohms.count("NaN") >= 5 and ohms[-1] != "NaN", (ohms, r.log)


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
@pytest.mark.parametrize("clears_fail", [0, 1])
def test_k6517b_late_reply_of_the_output_check_itself(clears_fail, rel, monkeypatch, tmp_path):
    # The first :OUTP? is the one after the source went on.
    _LateReplies(monkeypatch, lambda cmd, n: (cmd, n) in ((":READ?", 3), (":OUTP?", 2)),
                  clears_fail=clears_fail)
    r = D.run_worker(rel, monkeypatch, tmp_path, (), after=60, delay=1.0)
    ohms = _ohms(tmp_path)
    # After a failed clear two old replies wait: a few more misses, never a wrong value.
    assert _good(ohms) == {1e-3} and ohms[-1] != "NaN", (ohms, r.log)
    assert ohms.count("NaN") == 2 or clears_fail, (ohms, r.log)


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_power_cut_during_an_ls350_outage(rel, monkeypatch, tmp_path):
    def on_wait(bus, n):
        if n == 4:
            bus.devices[D.SRC].on.discard("out")          # back too, with its output off
            bus.dead.clear()
    r = D.run_worker(rel, monkeypatch, tmp_path, (D.LS350,), on_wait=on_wait)
    ohms = _ohms(tmp_path)
    first = ohms.index("NaN")
    assert set(ohms[first:]) == {"NaN"} and _good(ohms[:first]) == {1e-3}, (ohms, r.log)
    assert "output is OFF (power cut" in r.log


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
@pytest.mark.parametrize("lost", [":READ?", ":SYST:ERR?"])
def test_k6517b_stop_right_after_a_miss_gives_no_false_off(lost, rel, monkeypatch, tmp_path):
    """The late reply answers the :OUTP? of the shutdown. The output stays on
    here, so the end must not call it off."""
    stop = []

    def times_out(cmd, n):
        if cmd == lost and n == (3 if lost == ":READ?" else 1):
            stop.append(1)
            return True
        return False
    _LateReplies(monkeypatch, times_out)
    real, is_set = D.Session.write, D.StopOnFakeClock.is_set
    monkeypatch.setattr(D.Session, "write", lambda self, cmd: None if (
        self.addr == D.SRC and cmd == "OUTP OFF") else real(self, cmd))
    monkeypatch.setattr(D.StopOnFakeClock, "is_set", lambda self: bool(stop) or is_set(self))
    r = D.run_worker(rel, monkeypatch, tmp_path, (), after=0)
    assert r.src.on and r.g._keithley_problems, r.log
    assert "Shutdown clean" not in r.log


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_dead_meter_costs_one_timeout_between_two_temperatures(rel, monkeypatch, tmp_path):
    """The LS350 is not read while the program waits for the 6517B (25 s). A
    clear and a question that both time out would make it 50 s, heater on."""
    real, times = D.Session.query, []

    def query(self, cmd):
        if self.addr == D.LS350 and cmd == "KRDG? A":
            times.append(self.bus.clock.now)
        return real(self, cmd)
    monkeypatch.setattr(D.Session, "query", query)
    r = D.run_worker(rel, monkeypatch, tmp_path, (D.SRC,))
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert 25.0 <= max(gaps) < 30.0 and sum(g >= 25.0 for g in gaps) >= 3, (gaps, r.log)


@pytest.mark.parametrize("rel", K65_CCR, ids=ids)
def test_k6517b_with_its_output_off_never_gives_a_reading(rel, monkeypatch, tmp_path):
    """Power cut: it answers again, but the source is off."""
    real, seen = D.Session.query, []

    def query(self, cmd):
        if cmd == ":READ?":
            seen.append(cmd)
            if len(seen) == 3:
                self.dev.on.discard("out")
                raise D.Timeout(cmd)
        return real(self, cmd)
    monkeypatch.setattr(D.Session, "query", query)
    r = D.run_worker(rel, monkeypatch, tmp_path, ())
    ohms = _ohms(tmp_path)
    assert "NaN" not in ohms[:2] and set(ohms[2:]) == {"NaN"}, (ohms, r.log)
    assert "output is OFF (power cut" in r.log


# --------------------------------------------- found in review, 23 Dec 2026

@pytest.mark.parametrize("rel", [r for r in BLOCKS if "Delta_RT" in r and "T_Control" in r], ids=ids)
def test_delta_ramp_start_waits_for_the_link(rel, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    lake = Lake(clock, "340" if "L340" in rel else "350", lambda t: 100 + (t - 1000) / 60.0)
    lake.outages.append((clock.now, clock.now + 300))
    g = object.__new__(mod.Advanced_Delta_GUI)
    b = g.backend = object.__new__(mod.Active_Delta_Backend)
    b.lakeshore, b.keithley, b.control_input = lake, MagicMock(), "A"
    logs = []
    g.root, g.log = Root(clock), logs.append
    g.is_stabilizing, g.is_running, g._loop_after_id = True, False, None
    g.params = {'end_temp': 290.0, 'rate': 1.0, 'lakeshore_visa': "", 'cutoff': 300.0}
    g._update_measurement_loop = g._refresh_plot = lambda: None
    g.ls_status_var = MagicMock()
    g._arm_link()
    g._start_hardware_ramp()
    assert g.is_stabilizing and not g.is_running and not any("ramp started" in t for t in logs)
    g.root.run(1500)
    assert g.is_running and any(c.startswith("RAMP 1,1") for c in lake.sent), (logs, lake.sent)


HEATED_WORKERS = K65[:0] + [r for r in K65 if "T_Control" in r] + [r for r in AC if "T_Control" in r] + TSCAN


def test_a_ramp_start_never_uses_an_old_temperature(block):
    """The link dies at every single command of the start; T falls meanwhile."""
    for nth in range(1, 6):
        clock = block.clock
        t0 = clock.now
        lake = Lake(clock, temp=lambda t: 100.0 if t < t0 + 100 else 50.0)
        link = block.mod.arm_link(lake, "Lake Shore 350", lambda: False, True, lambda t: None)
        real, n = lake.write, []

        def write(cmd):
            n.append(cmd)
            if len(n) == nth:
                lake.outages.append((clock.now, clock.now + 600))
            real(cmd)
        lake.write = write

        def start(t):
            for cmd in ("RAMP 1,0,0", f"SETP 1,{t:.1f}", "RAMP 1,1,1", "SETP 1,300", "RANGE 1,5"):
                link.write(cmd)
        got = block.mod.whole(link, start, 100.0, lambda: float(link.query("KRDG? A")))
        writes = [c for c in lake.sent if c[0] == "R" and "?" not in c or c.startswith("SETP 1")]
        assert got == 50.0 and writes[-5:] == [
            "RAMP 1,0,0", "SETP 1,50.0", "RAMP 1,1,1", "SETP 1,300", "RANGE 1,5"], (nth, writes)
        assert writes.count("RANGE 1,5") == 1, (nth, writes)


@pytest.mark.parametrize("rel", sorted(set(HEATED_WORKERS + STEPS)), ids=ids)
def test_every_threaded_ramp_start_is_sent_whole(rel):
    text = _read(os.path.join(ROOT, rel))
    text = text[text.index(END):]
    starts = text.count("params['end_temp'], params['rate'], t_now") + text.count("configure_ramp(") - \
        text.count("def configure_ramp(")
    assert text.count("whole(") >= max(1, starts if "_Step_" in rel else 1), rel


@pytest.mark.parametrize("rel", TSCAN, ids=ids)
def test_a_hung_meter_does_not_hold_up_stop(rel, monkeypatch):
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    b = object.__new__(mod.Combined_Backend)
    b.lcr, b.params, stop = MagicMock(), {'lcr_visa': "x"}, StopEvent(clock)
    b.lakeshore = None
    dead = MagicMock()
    dead.query.side_effect = VisaIOError("TMO")
    monkeypatch.setattr(mod, "pyvisa", MagicMock())
    mod.pyvisa.ResourceManager.return_value.open_resource.return_value = dead
    b.arm_link(stop, lambda t: None)
    with pytest.raises(mod.LinkDown):
        b._restore_meter()
    assert dead.timeout == 2000 and dead.close.called
    assert not b.lcr.initialize_instrument.called and not b.lcr.close_instrument.called
    stop.set()
    dead.query.reset_mock()
    with pytest.raises(mod.LinkDown):
        b._restore_meter()
    assert not dead.query.called


NO_AFTER = PYRO + [r for r in K65 if "Sensing" in r] + MONITORS


@pytest.mark.parametrize("rel", NO_AFTER, ids=ids)
def test_workers_that_stop_waits_for_never_call_tk(rel):
    """root.after() from the worker while Stop waits for it: a deadlock."""
    text = _read(os.path.join(ROOT, rel))
    i = text.index("def _measurement_worker(")
    arm = text.find("def _arm_link(")
    worker = text[min(i, arm) if arm > 0 else i:text.index("def _process_data_queue(", i)]
    code = "\n".join(line.split("#")[0] for line in worker.splitlines())
    assert "root.after(" not in code
    assert "LOG:" in code


STEP_CCR = ["pica/keysight/Step_Frequency_Scan_CCR_E4980A_GUI.py",
            "pica/novocontrol/Step_Frequency_Scan_CCR_AlphaAN_GUI.py"]


@pytest.mark.parametrize("rel", STEP_CCR, ids=ids)
@pytest.mark.parametrize("lost", ["SETP?", "RAMP on", "SETP goal"])
def test_ccr_step_ramp_never_jumps_to_the_goal(rel, lost):
    mod = load(rel)
    g = object.__new__(next(v for v in vars(mod).values() if isinstance(v, type) and "_set_ramp" in vars(v)))
    g.stop_event = threading.Event()
    g._put = lambda *a: None
    g._active_outputs = lambda run: (1,)
    waits, sent, hit = [], [], []
    g._wait_ls350_back = lambda ls, e: waits.append(1) or True

    def maybe(what):
        if what == lost and not hit:
            hit.append(1)
            raise VisaIOError("TMO")

    class LS(mod.LS350Control):
        def __init__(self):
            self._sleep = lambda s: None

        def get_setpoint(self, n):
            maybe("SETP?")
            return 100.0

        def get_temperature(self, inp):
            return 60.0

        def get_reading_status(self, inp):
            return ""

        def _write(self, cmd):
            maybe("RAMP on" if cmd.startswith("RAMP 1,1") else "SETP goal" if cmd == "SETP 1,150.000" else "")
            sent.append(cmd)
    run = types.SimpleNamespace(ls350=LS(), target=150.0, inp="A")
    g._set_ramp(run, 150.0, 1.0)
    assert waits == [1]
    assert sent[-4:] == ["RAMP 1,0,0", "SETP 1,60.000", "RAMP 1,1,1", "SETP 1,150.000"], sent
    ramp = ""
    for cmd in sent:
        ramp = cmd if cmd.startswith("RAMP") else ramp
        assert cmd != "SETP 1,150.000" or ramp == "RAMP 1,1,1", sent


def test_retry_handover_ramps_back_to_a_held_setpoint():
    mod = D.S.load(CTRL[0])
    ls, sent = object.__new__(mod.LS350Control), []
    ls._sleep, ls._write = lambda s: None, sent.append
    ls.get_heater_range = lambda n: 0
    ls.set_heater_range = lambda n, r: sent.append(f"RANGE {n},{r}")
    ls.prepare_output = ls.set_pid = ls.set_mout = lambda *a: None
    ls.retry_handover(2, 1, "A", (1, 1, 0), 0.0, 4, 100.0, 1.0, 50.0, carry_sp=100.0, ramping=False)
    one = [c for c in sent if c.split(" ")[1].startswith("1,")]
    assert one == ["RAMP 1,0,0", "SETP 1,50.000", "RAMP 1,1,1", "SETP 1,100.000", "RANGE 1,4"], sent


# ----------------------------------------- K2400 + LS340/LS350: late 2400 replies

K24_RT = [r for r in TK if "/k2400/" in r]


class _LateK2400:
    """A 2400 (PyMeasure handle) that keeps a reply that came too late until it
    is read or the device is cleared: every later answer is one question late."""

    def __init__(self, times_out=lambda cmd, n: False, clears_fail=0):
        """times_out(cmd, n): True if the n-th question cmd gets no answer in time."""
        self.times_out, self.clears_fail = times_out, clears_fail
        self.asked, self.sent, self.late, self.clears, self.on = {}, [], [], 0, True
        self.adapter = types.SimpleNamespace(connection=types.SimpleNamespace(clear=self._clear))

    def ask(self, cmd):
        self.sent.append(cmd)
        n = self.asked[cmd] = self.asked.get(cmd, 0) + 1
        late = self.times_out(cmd, n)
        self.late.append({":READ?": "+2.500000E-03", "OUTP?": "1" if self.on else "0",
                          ":SENS:VOLT:PROT:TRIP?": "0", ":SOUR:FUNC?": "CURR"}[cmd])
        if late:
            raise VisaIOError(f"VI_ERROR_TMO {cmd}")
        return self.late.pop(0)

    def _clear(self):
        self.clears += 1
        if self.clears <= self.clears_fail:
            raise VisaIOError("VI_ERROR_TMO <clear>")
        self.late.clear()

    @property
    def voltage(self):
        reply = self.ask(":READ?")
        try:
            return float(reply)
        except ValueError:
            return reply                  # as PyMeasure does

    def write(self, cmd):
        self.sent.append(cmd)
        if cmd == "OUTPUT OFF":
            self.on = False

    def shutdown(self):                   # PyMeasure asks for the mode, then ramps to 0
        if self.ask(":SOUR:FUNC?") != "CURR":
            raise KeyError("source mode")
        self.sent.append("ramp to 0, output off")
        self.on = False


def _k2400_run(rel, monkeypatch, k, until=1060):
    """Run the real loop on a fake clock; the rows are [T, V, R, t, tripped, status]."""
    mod, clock = load(rel), Clock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "messagebox", MagicMock())
    heating = "T_Control" in rel
    b = object.__new__(mod.RT_Backend_Active if heating else mod.RT_Backend_Passive)
    b.lakeshore = Lake(clock, "340" if "L340" in rel else "350")
    b.control_input, b.last_compliance_tripped = "A", False
    b.k2400 = k
    g = object.__new__(mod.RT_GUI_Active if heating else mod.RT_GUI_Passive)
    logs, rows, root = [], [], Root(clock)
    g.backend, g.root, g.log, g._write_row = b, root, logs.append, rows.append
    g._refresh_plot = lambda *a, **kw: None
    g.start_time, g._loop_after_id, g.last_htr_error = clock.now, None, 0
    g.data_storage = {'temperature': [], 'voltage': [], 'resistance': []}
    g.params = {'current_ma': 1.0, 'delay_s': 2.0, 'rate': 1.0, 'cutoff': 300.0, 'end_temp': 290.0,
                'start_temp': 100.0, 'ls_visa': "", 'sensor': "A"}
    if heating:
        g.experiment_state = 'ramping'
    else:
        g.is_running = True
    g._arm_link()
    root.after(0, g._experiment_loop)
    root.run(until)
    assert not mod.messagebox.showerror.called, logs
    return types.SimpleNamespace(rows=rows, logs=logs, b=b, volts=[r[1] for r in rows],
                                 tripped={r[4] for r in rows})


def _only_good(r, misses):
    """Every row is the true voltage or NaN, never the answer to another question."""
    assert len(r.rows) > 15, r.logs
    assert set(r.volts) - {"nan"} == {"2.500000e-03"}, (r.volts, r.logs)
    assert r.volts.count("nan") == misses and r.volts[-1] != "nan", (r.volts, r.logs)
    assert r.tripped == {"0"}, r.rows


def test_the_four_k2400_rt_programs_are_checked():
    assert sorted(ids(r) for r in K24_RT) == [
        "RT_K2400_L340_T_Control", "RT_K2400_L340_T_Sensing",
        "RT_K2400_L350_T_Control", "RT_K2400_L350_T_Sensing"]


@pytest.mark.parametrize("rel", K24_RT, ids=ids)
@pytest.mark.parametrize("late,misses", [
    ([(":READ?", 4)], 1),
    ([(":SENS:VOLT:PROT:TRIP?", 4)], 0),
    ([(":READ?", 4), ("OUTP?", 1)], 2),
], ids=["reading", "compliance", "reading, then the output check"])
def test_k2400_late_reply_costs_that_reading_only(late, misses, rel, monkeypatch):
    k = _LateK2400(lambda cmd, n: (cmd, n) in late)
    _only_good(_k2400_run(rel, monkeypatch, k), misses)


@pytest.mark.parametrize("rel", K24_RT, ids=ids)
def test_k2400_late_reply_waits_for_a_clear_that_works(rel, monkeypatch):
    """No question is asked while an old reply may still be waiting."""
    k = _LateK2400(lambda cmd, n: (cmd, n) == (":READ?", 4), clears_fail=2)
    _only_good(_k2400_run(rel, monkeypatch, k), 2)


@pytest.mark.parametrize("rel", K24_RT, ids=ids)
def test_k2400_normal_run_sends_no_extra_command(rel, monkeypatch):
    k = _LateK2400()
    r = _k2400_run(rel, monkeypatch, k)
    _only_good(r, 0)
    assert k.sent == [":READ?", ":SENS:VOLT:PROT:TRIP?"] * len(r.rows) and k.clears == 0


@pytest.mark.parametrize("rel", K24_RT, ids=ids)
def test_k2400_off_after_a_missed_compliance_check_gives_no_reading(rel, monkeypatch):
    """A power cut during the compliance question leaves the output off."""
    def times_out(cmd, n):
        if (cmd, n) == (":SENS:VOLT:PROT:TRIP?", 4):
            k.on = False
            return True
        return False
    k = _LateK2400(times_out)
    r = _k2400_run(rel, monkeypatch, k)
    assert len(r.rows) > 15 and set(r.volts[4:]) == {"nan"}, (r.volts, r.logs)
    assert any("output is OFF" in t for t in r.logs)


@pytest.mark.parametrize("rel", K24_RT, ids=ids)
@pytest.mark.parametrize("cmd", [":READ?", ":SENS:VOLT:PROT:TRIP?"])
def test_k2400_stop_right_after_a_miss_still_ramps_down(cmd, rel, monkeypatch):
    k = _LateK2400(lambda c, n: (c, n) == (cmd, 4))
    r = _k2400_run(rel, monkeypatch, k, until=1006.5)
    assert len(r.rows) == 4, r.rows
    r.b.shutdown()
    assert k.sent[-2:] == ["ramp to 0, output off", "OUTP?"] and not k.on
