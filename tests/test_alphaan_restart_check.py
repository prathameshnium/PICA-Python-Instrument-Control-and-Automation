"""A restarted Alpha-AN must not give "valid" points at 0 V.

Seen on the instrument on 28 Dec 2026: after power-on or *RST the generator is
at ACV=0, a point still ends normally and ZRE? calls it valid (9 of 9), but the
value is noise. BenchAlpha below behaves like that. The real loops of every
Alpha-AN program run on it, on a virtual clock: no hardware, no window, no wait.
"""

import ast
import csv
import math
import os
import queue
import sys
import tempfile
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpha_sim_test_support as sim  # noqa: E402
import ccr_dielectric_test_support as ccr  # noqa: E402
import cv_alphaan_test_support as cvs  # noqa: E402
import step_freq_ccr_test_support as ccr_step  # noqa: E402
from alphaan_port_test_support import NOVO_DIR, load_port  # noqa: E402

CLI = "AlphaAN_FreqScan_Instrument_Control.py"
CV_SCRIPT = "CV_AlphaAN_Simple_Instrument_Control.py"
SCRIPTS = (CLI, CV_SCRIPT)
FSCAN = ("Frequency_Scan_AlphaAN_GUI.py", "Frequency_Scan_AlphaAN_32bit_GUI.py")
HEATING = ("Temprature_Scan_AlphaAN_GUI.py", "Temprature_Scan_L340_AlphaAN_GUI.py")
PASSIVE = ("Temprature_Scan_Passive_AlphaAN_GUI.py", "Temprature_Scan_Passive_L340_AlphaAN_GUI.py",
           "Temprature_Scan_Passive_CC34_AlphaAN_GUI.py")
STEP = ("Step_Frequency_Scan_AlphaAN_GUI.py", "Step_Frequency_Scan_L340_AlphaAN_GUI.py")
CCR = ("Temprature_Scan_CCR_AlphaAN_GUI.py", "Temprature_Scan_Passive_CCR_AlphaAN_GUI.py",
       "Step_Frequency_Scan_CCR_AlphaAN_GUI.py")
CORRECTION = "Correction_OpenShort_AlphaAN_GUI.py"
CV = ("CV_AlphaAN_GUI.py", CV_SCRIPT)
PROGRAMS = FSCAN + HEATING + PASSIVE + STEP + CCR + (CORRECTION,) + CV + (CLI,)
RUNNABLE = FSCAN + HEATING + PASSIVE + STEP + CCR + (CORRECTION, CLI)
IN_PLACE = FSCAN + (CORRECTION, CLI)          # no reconnect: set up again on the open session
SAME_SESSION = IN_PLACE + PASSIVE              # do not open a second session after a restart
ONE_SWEEP = IN_PLACE + STEP + CCR[2:]         # each frequency is measured until it is good

FREQS = [1000.0, 2000.0, 5000.0, 10000.0]
START = {"MODE": "IMP", "ZREFMODE": "-3", "ZLLCOR": "1", "ZSLCAL": "1", "FRS": "2", "DRS": "0 0",
         "ACV": "0.25", "MTM": "2"}
ALPHA = ccr.ANALYZER_ADDR
R_REAL, R_NOISE = 1.0e5, -2.381695e6
_LOADED = {}


def load(name):
    if name not in _LOADED:
        _LOADED[name] = load_port(name, "Instrument_Control" if name in SCRIPTS else "")[0]
    return _LOADED[name]


def path_of(name):
    return os.path.join(NOVO_DIR, "Instrument_Control" if name in SCRIPTS else "", name)


# --- the simulated instrument -------------------------------------------------

class BenchAlpha:
    """The Alpha as it behaved on the bench: one result buffer that every
    command overwrites, "\\r" from an empty one, ACV? with three decimals,
    status 2 at 0 V. restart() is a short power cut that no GPIB error shows."""

    POWER_ON = {"MODE": "IMP", "ACV": "0", "GFR": "710", "MTM": "0.5", "FRS": "2", "DRS": "0 0",
                "DCE": "0", "DCV": "0", "IAC": "0 0", "ZREFMODE": "-3", "ZLLCOR": "1", "ZSLCAL": "1",
                "ZCONSPL": "1"}

    def __init__(self, clock=None):
        self.clock = clock or sim.SimClock()
        self.sent = []                 # every command, in order
        self.points = []               # (frequency, settings) of every answered ZRE?
        self.bias = []                 # (settings DCE, level) after every bias change
        self.spoiled = []              # queries sent while a point was running
        self.zero_after_point = False  # True: ACV? shows 0 after a finished point
        self.status = 2                # what ZRE? says of a finished point
        self.buffer = ""
        self.lost = {}                 # command -> how many answers do not come
        self.damaged = {}              # command -> list of answers to give instead
        self.late = []                 # answers that arrive after the time limit
        self.keeps_late = False        # True: a late answer is read by the next read
        self.hook = None               # hook(command) before the command acts
        self.task = (0, 0)
        self.restarts = 0
        self.srq = False
        self.no_listener_until = 0.0
        self.slow_s, self.ready_at = 0.0, 0.0      # time until an answer is there
        self.tail = "\x00\r"          # how every answer ends
        self.power_on()

    def power_on(self):
        self.set = dict(self.POWER_ON)
        self.buffer, self.srq, self.running, self.task = "", False, False, (0, 0)

    def restart(self, away_s=0.0):
        self.restarts += 1
        self.power_on()
        self.no_listener_until = self.clock.now + away_s

    def at(self, word, n, action):
        """Call action() before the n-th command that starts with word acts."""
        seen, earlier = [0], self.hook

        def hook(cmd):
            if earlier is not None:
                earlier(cmd)
            if cmd.startswith(word):
                seen[0] += 1
                if seen[0] == n:
                    action()
        self.hook = hook
        return self

    def answer(self, cmd):
        if cmd == "*IDN?":
            return "ALPHA Analyzer, Novocontrol Technologies, 6.25_200_40_284"
        if cmd == "INTTYP?":
            return "INTTYP=5 4544"
        if cmd == "MBK":
            self.task = (self.task[0], 1)
            self.running = False
            return "OK"
        if cmd == "ZTSTAT?":
            return f"ZTSTAT={self.task[0]} {self.task[1]}"
        if cmd == "ZRE?":
            if self.task[1] != 3:
                return "ZRE=0.000000e+00 0.000000e+00 0.000000e+00 0 0"
            f, live = float(self.set["GFR"]), float(self.set["ACV"]) > 0
            self.points.append((f, dict(self.set)))
            r, x = (R_REAL, -2.0e6) if live else (R_NOISE, 1.311463e6)
            return f"ZRE={r:.6e} {x:.6e} {f:.6e} {self.status} 1"
        if cmd == "ACV?" and self.zero_after_point and self.task == (1, 3):
            return "ACV=0.000"
        if cmd.endswith("?"):
            value = self.set.get(cmd[:-1])
            if value is None:
                return "UC"
            forms = {"ACV": "{:.3f}", "GFR": "{:.4e}", "MTM": "{:.6e}", "DCV": "{:.4f}"}
            return f"{cmd[:-1]}=" + (forms[cmd[:-1]].format(float(value)) if cmd[:-1] in forms else value)
        name, _, value = cmd.partition("=")
        if name == "DCV" and self.set["DCE"] == "0":
            return "NA"
        self.set[name] = value
        if name == "DCE" and value == "0":
            self.set["DCV"] = "0"
        if name in ("DCE", "DCV"):
            self.bias.append((self.set["DCE"], float(self.set["DCV"])))
        return "OK"


class Session:
    """One VISA session to BenchAlpha."""

    def __init__(self, dev):
        self.dev, self.timeout, self.closed = dev, 60000, False
        dev.opened = getattr(dev, "opened", 0) + 1
        self.read_termination = self.write_termination = ""
        self.send_end = True

    def _fail(self, cmd, code=sim.VI_ERROR_TMO):
        self.dev.clock.now += self.timeout / 1000.0 if code == sim.VI_ERROR_TMO else 0.0
        raise sim.SimVisaErr(code, cmd)

    def write(self, cmd):
        dev = self.dev
        assert not self.closed, cmd
        if dev.hook is not None:
            dev.hook(cmd)
        if dev.clock.now < dev.no_listener_until:
            self._fail(cmd, -1073807265)
        dev.sent.append(cmd)
        dev.ready_at = dev.clock.now + dev.slow_s
        if dev.running and cmd != "MBK":
            dev.spoiled.append(cmd)
        if cmd == "*RST":
            dev.power_on()
        elif cmd == "MST":
            dev.running, dev.srq, dev.task, dev.buffer = True, True, (1, 3), "OK"
        elif dev.lost.get(cmd, 0) > 0:
            dev.lost[cmd] -= 1
            dev.buffer = None
            if dev.keeps_late:
                dev.late.append(dev.answer(cmd))
        elif dev.damaged.get(cmd):
            dev.answer(cmd)
            dev.buffer = dev.damaged[cmd].pop(0)
        else:
            dev.buffer = dev.answer(cmd)

    def read(self):
        dev = self.dev
        if dev.clock.now < dev.no_listener_until:
            self._fail("read")                 # nobody talks
        if dev.clock.now < dev.ready_at:
            if dev.ready_at - dev.clock.now > self.timeout / 1000.0:
                self._fail("read")             # the answer comes later
            dev.clock.now = dev.ready_at
        if dev.buffer is None:
            dev.buffer = ""
            self._fail("read")
        if dev.late:
            if dev.buffer:
                dev.late.append(dev.buffer)
            dev.buffer = ""
            return dev.late.pop(0) + dev.tail
        text, dev.buffer = dev.buffer, ""
        if isinstance(text, Exception):
            raise text
        return text + dev.tail if text else "\r"

    def query(self, cmd):
        self.write(cmd)
        return self.read()

    def read_stb(self):
        return 0x41 if self.dev.srq else 0

    def wait_for_srq(self, ms):
        self.dev.clock.now += 0.001
        if self.dev.hook is not None:
            self.dev.hook("<wait>")
        if not self.dev.srq:
            self._fail_after(ms)
        self.dev.running = False

    def _fail_after(self, ms):
        self.dev.clock.now += ms / 1000.0
        raise TimeoutError("no SRQ")

    def clear(self):
        self.dev.sent.append("<clear>")
        self.dev.late.clear()
        self.dev.buffer = ""

    def close(self):
        self.closed = True


class Bus:
    """pyvisa.ResourceManager stand-in; an Interface Clear is a test failure."""

    def __init__(self, dev):
        self.dev = dev

    def open_resource(self, address):
        assert address == ALPHA, address
        return Session(self.dev)


class Thermometer:
    """Any temperature controller: rises 0.01 K at every reading."""

    def __init__(self, clock):
        self.clock, self.t, self.reads, self.instrument, self.calls = clock, 100.0, [], None, []

    def get_temperature(self, *_a):
        self.t = round(self.t + 0.01, 4)
        self.reads.append((self.t, self.clock.now))
        return self.t

    read_temperature_tolerant = get_temperature

    def get_reading_status(self, *_a):
        return (0, "")

    def get_heater_output(self, *_a):
        return 10.0

    def get_heater_status(self, *_a):
        return (0, "No error")

    def set_heater_range(self, *a):
        self.calls.append(a)

    heater_off = set_heater_range

    def get_status(self, *_a):
        return self.get_temperature(), 100.0, 10.0

    last_reading_status, last_heater_status = (0, ""), (0, "No error")

    def check_overtemp(self, t):
        if t >= 340.0:
            self.calls.append("heater off")
        return t >= 340.0

    def reconnect(self):
        return "LSCI"

    def close(self):
        return True


# --- the real loop of each program ----------------------------------------------

class Result:
    """rows: (frequency, R) kept as valid; bad: frequencies flagged; log: text."""

    def __init__(self):
        self.rows, self.bad, self.logs, self.error, self.temps = [], [], [], None, []

    @property
    def log(self):
        return "\n".join(self.logs)


def params(**extra):
    p = {"acv": 0.25, "mtm": 2.0, "wire_mode": "2", "frequencies": list(FREQS), "delay": 0.0,
         "lcr_visa": ALPHA, "lakeshore_visa": "GPIB0::12::INSTR", "geometry_mode": "diameter",
         "diameter_mm": 10.0, "thickness_mm": 1.0, "sample_name": "Sample_A", "comment": "",
         "save_pica": True, "save_windeta": False, "temp_controller": "x", "zero_range": False}
    p.update(extra)
    return p


@pytest.fixture
def bench(monkeypatch, capsys):
    return lambda name: Bench(name, monkeypatch, capsys)


class Bench:
    def __init__(self, name, monkeypatch, capsys):
        self.name, self.mod, self.capsys = name, load(name), capsys
        self.dev = BenchAlpha()
        clock = self.dev.clock
        self.stop = sim.ClockStopEvent(clock)
        real = self.mod.time
        monkeypatch.setattr(self.mod, "time", types.SimpleNamespace(
            sleep=clock.sleep, time=clock.time, monotonic=clock.monotonic, perf_counter=clock.time,
            strftime=getattr(real, "strftime", None), localtime=getattr(real, "localtime", None)))
        monkeypatch.setattr(self.mod, "pyvisa", types.SimpleNamespace(ResourceManager=lambda: Bus(self.dev)),
                            raising=False)
        self.monkeypatch = monkeypatch

    def trap(self):
        """Ends an endless loop; run() reports it, also from a worker thread."""
        self.endless = True
        self.stop.set()
        raise sim.SimVisaErr(sim.VI_ERROR_TMO, "endless loop")

    def backend(self, p):
        b = self.mod.AlphaAN_Backend.__new__(self.mod.AlphaAN_Backend)
        b.rm, b.instrument, b.params = Bus(self.dev), Session(self.dev), {}
        b._task_may_be_running = b._alpha_rebooting = False
        b.stop_event = self.stop
        b.initialize_instrument(p)
        self.setup_len = len(self.dev.sent)
        return b

    def run(self, p=None, sweeps=2):
        p = p or params()
        out = Result()
        name = self.name
        try:
            for names, run in ((CCR, self._ccr), (FSCAN, self._fscan), (HEATING, self._heating), (PASSIVE, self._passive),
                               (STEP, self._step), ((CORRECTION,), self._correction), ((CLI,), self._cli)):
                if name in names:
                    run(p, sweeps, out)
        except Exception as exc:  # the program would have ended the run
            out.error = exc
        out.logs.append(self.capsys.readouterr().out)
        assert not getattr(self, "endless", False), "endless loop"
        return out

    def _fscan(self, p, _sweeps, out):
        g = self.mod.AlphaAN_FreqScan_GUI.__new__(self.mod.AlphaAN_FreqScan_GUI)
        g.backend, g.stop_event, g.sweep_delay = self.backend(p), self.stop, 0.0
        g.sweep_frequencies, g.c0_farads, g.data_queue = p["frequencies"], 1e-12, queue.Queue()
        g._sweep_loop()
        while not g.data_queue.empty():
            kind, what = g.data_queue.get()
            if kind == "POINT":
                out.rows.append((what[1][0], what[3][self.r_column()]))
            elif kind == "FLAG":
                out.bad.append(what[1])
            elif kind == "ERROR":
                out.error = what[0]

    def r_column(self):
        marks = self.mod.derived_columns(1000.0, 123.0, -456.0)
        return list(marks).index(123.0)

    def _keep(self, cycle, out):
        for t, f, r, _x, status, _fa in cycle["points"]:
            out.temps.append((t, f, status))
            out.rows.append((f, r)) if status == 2 else out.bad.append(f)

    def _heating(self, p, sweeps, out):
        c = self.mod.Combined_Backend.__new__(self.mod.Combined_Backend)
        c.lakeshore, c.params, c.stop_event, c.lcr = Thermometer(self.dev.clock), p, self.stop, self.backend(p)
        c.arm_link(self.stop, out.logs.append)
        self.thermometer = c.lakeshore
        for _ in range(sweeps):
            if self.stop.is_set():
                break
            self._keep(c.measure_frequency_sweep(p["frequencies"], p["delay"], self.stop), out)

    def _passive(self, p, sweeps, out):
        c = self.mod.Combined_Backend.__new__(self.mod.Combined_Backend)
        c.params, c.stop_event, c.lcr = p, self.stop, self.backend(p)
        c.lakeshore = c.cryocon = self.thermometer = Thermometer(self.dev.clock)
        c._reopen_lakeshore_read_only = lambda: None
        if "CC34" in self.name:
            def initialize(pp, **_k):
                c.lcr.connect(pp["lcr_visa"])
                c.lcr.initialize_instrument(pp)
            c.initialize_instruments = initialize
        g = self.mod.Integrated_CT_GUI.__new__(self.mod.Integrated_CT_GUI)
        g.backend, g.stop_event, g.is_running = c, self.stop, True
        g.frequencies, g.data_queue, full = p["frequencies"], queue.Queue(), [0]
        sweep = c.measure_frequency_sweep

        def counted(*a):
            cycle = sweep(*a)
            full[0] += 1
            g.is_running = full[0] < sweeps
            return cycle
        c.measure_frequency_sweep = counted
        g._kill_check_during_outage = g._kill_check_while_reconnecting = lambda: False
        g._measurement_worker()
        while not g.data_queue.empty():
            m = g.data_queue.get()
            if isinstance(m, str):
                out.logs.append(m)
            elif isinstance(m, Exception):
                out.error = m
            elif m[0] == "CYCLE":
                self._keep(m[1], out)
            elif m[0] == "ERROR":
                out.error = m[1]

    def _ccr(self, p, _sweeps, out):
        mod, dev = self.mod, self.dev
        self.monkeypatch.setattr(mod, "LS_COMMAND_GAP_S", 0.0)      # a real pause between LS340 commands
        dev.tail = "\r"         # csv.writer of Python 3.10 refuses the NUL in *IDN?
        cls, ls350, cfg = {
            CCR[0]: ("DielectricCCRHeatingGUI", ccr.FakeLS350(t0=4.0, goal=10.0, step=0.25),
                     lambda **k: ccr.heating_cfg(mod, p["frequencies"], target=10.0, **k)),
            CCR[1]: ("DielectricCCRSensingGUI", ccr.FakeLS350(t0=300.0, goal=290.0, step=0.25),
                     lambda **k: ccr.cooling_cfg(mod, p["frequencies"], stop_temp=295.0, **k)),
            CCR[2]: (ccr_step.GUI_CLASS, ccr_step.FollowLS350(t0=4.0),
                     lambda **k: ccr_step.step_cfg(mod, p["frequencies"], (5.0,), **k)),
        }[self.name]
        init = mod.AlphaAN_Backend.__init__

        def patched(backend):
            init(backend)
            backend.rm = Bus(dev)
        self.monkeypatch.setattr(mod.AlphaAN_Backend, "__init__", patched)
        query, self.thermometer = ls350.query, Thermometer(dev.clock)

        def asked(cmd):
            if cmd.startswith("KRDG?"):
                self.thermometer.reads.append((0.0, dev.clock.now))
            return query(cmd)
        ls350.query = asked
        g = ccr.make_gui(mod, cls, ls350, ccr.FakeLS340(), mod.AlphaDielectric)
        g.stop_event = self.stop
        with tempfile.TemporaryDirectory() as folder:
            cfg = cfg(folder=folder)
            cfg["params"].update(acv=p["acv"], mtm=p["mtm"], save_windeta=False)
            try:
                msgs = ccr.run_worker(g, cfg)
            finally:
                g._restore()
            out.logs += ccr.logs(msgs)
            out.error = next((RuntimeError(m) for k, m in msgs if k == "error"), None)
            assert any(w == "RANGE 1,0" for w in ls350.writes[-8:]) or self.name == CCR[1]
            for f in os.listdir(folder):
                if "pica" in f:
                    out.rows += self._pica_rows(os.path.join(folder, f))

    @staticmethod
    def _pica_rows(path):
        """(frequency, R) of a PICA file, found by the column names."""
        with open(path, encoding="utf-8") as fh:
            lines = [ln.split("\t") for ln in fh.read().splitlines() if not ln.startswith("#")]
        names = [c.split("(")[0].strip() for c in lines[0]]
        r, w = names.index("R"), [n.lower() for n in names].index("omega")
        return [(round(float(row[w]) / (2 * math.pi)), float(row[r])) for row in lines[1:]]

    def _step(self, p, _sweeps, out):
        g = self.mod.CombinedGUI.__new__(self.mod.CombinedGUI)
        with tempfile.TemporaryDirectory() as folder:
            p["save_dir"] = folder
            g.lcr_params, g.lcr_backend = p, self.backend(p)
            g.c0_farads, g.sweep_frequencies = self.mod.c0_from_params(p), p["frequencies"]
            g.ls_backend, g.is_running, g._paused = Thermometer(self.dev.clock), True, False
            self.thermometer = g.ls_backend
            g.params, g.start_time, g._current_rate = {"max_temp": 330.0, "sensor": "A"}, 0.0, 0.0
            g._last_rdgst = g._last_htr_error = 0
            g._skip_requested, g._worker_phase = False, None
            g.gui_queue, g.cmd_queue = queue.Queue(), queue.Queue()
            g._process_cmd_queue = self.stop.is_set
            with open(os.path.join(folder, "T_log.csv"), "w", newline="") as g.data_file:
                g.csv_writer = csv.writer(g.data_file)
                out.done = g._run_frequency_sweep(150.0, 0, len(p["frequencies"]))
            os.remove(os.path.join(folder, "T_log.csv"))
            while not g.gui_queue.empty():
                m = g.gui_queue.get()
                if m["type"] == "log":
                    out.logs.append(m["text"])
            for f in os.listdir(folder):
                out.rows += self._pica_rows(os.path.join(folder, f))

    def _correction(self, p, _sweeps, out):
        rows = []
        try:
            self.mod.measure_open_cell(self.backend(p), p["frequencies"], None, self.stop, rows)
        except Exception as exc:
            out.error = exc
        for row in rows:
            out.rows.append((row["f"], row["zr"])) if row["status"] == 2 else out.bad.append(row["f"])

    def _cli(self, p, _sweeps, out):
        with tempfile.TemporaryDirectory() as folder:
            self.monkeypatch.setattr(sys, "argv", [
                "cli", "--diameter", "10", "--thickness", "1", "--path", folder, "--delay", "0",
                "--acv", f"{p['acv']}", "--mtm", f"{p['mtm']}"])
            self.monkeypatch.setattr(self.mod, "build_log_frequency_list", lambda *_a: tuple(p["frequencies"]))
            try:
                self.mod.main()
            finally:
                for f in os.listdir(folder):
                    with open(os.path.join(folder, f), encoding="utf-8") as fh:
                        for line in fh.read().splitlines()[3:]:
                            c = [float(v) for v in line.split("\t")]
                            out.rows.append((c[0], R_REAL if c[1] > 0 else R_NOISE))   # eps' sign


def assert_no_noise(b, out, acv="0.25"):
    """Every point kept as valid was taken with all the Start settings."""
    assert out.error is None, (out.error, out.log)
    assert out.rows and all(r == pytest.approx(R_REAL, rel=1e-4) for _f, r in out.rows), out.rows
    assert not b.dev.spoiled, b.dev.spoiled
    want = dict(START, ACV=acv)
    for f, settings in b.dev.points:
        if float(settings["ACV"]) > 0:
            assert {k: settings[k] for k in want} == want, (f, settings)


def noise_points(b):
    return [f for f, settings in b.dev.points if float(settings["ACV"]) == 0]


# --- restart between two points, and during a point ------------------------------

@pytest.mark.parametrize("name", RUNNABLE)
def test_restart_between_points_saves_no_noise(name, bench):
    b = bench(name)
    b.dev.at("GFR=", 2, b.dev.restart)
    out = b.run()
    assert_no_noise(b, out)
    assert noise_points(b) == [2000.0], "found at the first point after the restart"
    assert "the Alpha has restarted" in out.log
    if name in ONE_SWEEP:
        assert [round(f) for f, _r in out.rows] == [round(f) for f in FREQS]      # none lost, none twice
    assert b.dev.opened == (1 if name in SAME_SESSION else 2) or name in HEATING


@pytest.mark.parametrize("name", RUNNABLE)
def test_restart_before_the_first_point(name, bench):
    b = bench(name)
    b.dev.at("ACV?", 1, b.dev.restart)
    out = b.run()
    assert_no_noise(b, out)
    assert not noise_points(b)


@pytest.mark.parametrize("name", RUNNABLE)
def test_restart_during_a_point_saves_no_noise(name, bench):
    b = bench(name)
    b.dev.at("<wait>", 2, b.dev.restart)
    out = b.run()
    assert_no_noise(b, out)
    assert not noise_points(b)
    if name in ONE_SWEEP:
        assert [round(f) for f, _r in out.rows] == [round(f) for f in FREQS]


@pytest.mark.parametrize("name", RUNNABLE)
def test_restart_between_the_point_and_zre(name, bench):
    b = bench(name)
    b.dev.at("ZRE?", 2, b.dev.restart)
    out = b.run()
    assert_no_noise(b, out)


@pytest.mark.parametrize("name", HEATING + CCR[:2])
def test_continuous_scan_measures_the_lost_frequency_once_more(name, bench):
    b = bench(name)
    b.dev.at("GFR=", 2, b.dev.restart)
    out = b.run(sweeps=1)
    order = [f for f, _s in b.dev.points]
    assert order[:5] == [1000.0, 2000.0, 2000.0, 5000.0, 10000.0]
    if name in HEATING:
        assert [(f, st) for _t, f, st in out.temps] == [
            (1000.0, 2), (2000.0, -1), (2000.0, 2), (5000.0, 2), (10000.0, 2)]


@pytest.mark.parametrize("name", HEATING)
def test_temperature_is_read_after_the_set_up_and_the_kill_still_acts(name, bench):
    b = bench(name)
    seen = []
    b.dev.at("GFR=", 2, b.dev.restart).at("MTM=", 2, lambda: seen.append(len(b.thermometer.reads)))
    out = b.run(sweeps=1)
    t_again = out.temps[2][0]
    assert t_again > b.thermometer.reads[seen[0] - 1][0], "T of the repeated point is older than the set-up"
    b = bench(name)
    b.dev.at("GFR=", 2, b.dev.restart).at("MTM=", 2, lambda: setattr(b.thermometer, "t", 500.0))
    b.mod.Combined_Backend._verify_heater_range_off = lambda *_a: True
    out = b.run(sweeps=1)
    assert out.temps[-1][0] >= 400.0 and out.temps[-1][2] == -1 and b.thermometer.calls
    assert len(b.dev.points) == 2, "nothing is measured above the limit"


def restarts_from_the_second_point_on(dev):
    seen = []

    def hook(cmd):
        if cmd.startswith("GFR="):
            seen.append(cmd)
            if len(seen) > 1:
                dev.restart()
    dev.hook = hook


def generator_dead_from_the_second_point_on(dev):
    """ACV= is answered OK and ACV? is right, but every point runs at 0 V."""
    seen = []

    def hook(cmd):
        if cmd == "MST":
            seen.append(cmd)
            if len(seen) > 1:
                dev.set["ACV"] = "0"
    dev.hook = hook


@pytest.mark.parametrize("fault", [restarts_from_the_second_point_on, generator_dead_from_the_second_point_on])
@pytest.mark.parametrize("name", RUNNABLE)
def test_an_alpha_at_0_v_at_every_point_gives_no_value_and_no_endless_loop(name, fault, bench):
    b = bench(name)
    fault(b.dev)
    limit = 1 + 3 * 3 if name not in CCR[:2] else 60       # those run on to their end temperature
    b.dev.at("MST", limit + 1, b.trap)
    out = b.run(sweeps=1)
    assert out.error is None, (out.error, out.log)
    assert [round(f) for f, _r in out.rows] == [1000]
    tried = [f for f, _s in b.dev.points]
    assert set(tried) == set(FREQS) and "Traceback" not in out.log and "WITHOUT this check" not in out.log
    if name in STEP + PASSIVE + CCR[2:]:
        assert all(tried.count(f) == 3 for f in FREQS[1:]) and "iscarded" in out.log or name in PASSIVE
    if name in PASSIVE:
        assert out.bad == FREQS[1:]
    if name in STEP:
        assert out.done == len(FREQS), "discarded points count as done"
    if hasattr(b, "thermometer"):
        times = [t for _k, t in b.thermometer.reads]
        assert max(y - x for x, y in zip(times, times[1:])) <= 20.0, "T is not looked at during the retries"


@pytest.mark.parametrize("name", STEP)
@pytest.mark.parametrize("limit", [335.0, 345.0])
def test_step_scan_cutoffs_act_during_the_retries(name, limit, bench):
    """Max Temp (330 K here) and the 340 K kill, while the Alpha restarts at
    every point and while it does not answer at all."""
    for away in (False, True):
        b = bench(name)
        restarts_from_the_second_point_on(b.dev)

        def hot():
            b.thermometer.t = limit
            if away:
                b.dev.no_listener_until = b.dev.clock.now + 1e6
        b.dev.at("MST", 3, hot)
        out = b.run()
        if limit < 340:
            assert type(out.error).__name__ == "SoftLimitAbort", (away, out.error, out.log)
        else:
            assert out.error is None and b.thermometer.calls == ["heater off"], (away, out.error)
        assert b.dev.sent.count("MST") <= 3 and len([r for r in b.thermometer.reads if r[0] > limit]) == 1


# --- a healthy run, and answers that do not come ------------------------------------

SET_UP = ["*RST", "*IDN?", "MODE=IMP", "INTTYP?", "ZREFMODE=-3", "ZLLCOR=1", "ZSLCAL=1", "FRS=2",
          "DRS=0 0", "ACV=0.25", "MTM=2"]


@pytest.mark.parametrize("name", RUNNABLE)
def test_healthy_run_sends_only_acv_more(name, bench):
    b = bench(name)
    out = b.run()
    assert_no_noise(b, out)
    sent = b.dev.sent[b.dev.sent.index("*RST"):]
    sent = sent[:len(sent) - 1 - sent[::-1].index("ZRE?") + 2]
    set_up = SET_UP if name != CLI else SET_UP[:3] + SET_UP[4:]     # asks INTTYP? only once
    assert sent[:len(set_up)] == set_up
    points = sent[len(set_up):]
    n = points.count("ZRE?")
    # ACV? after every point, and once right before the very first MST
    assert points.count("ACV?") == n + 1 and points[1:3] == ["ACV?", "MST"]
    assert [c for c in points if c != "ACV?"] == [
        c for i in range(n) for c in (f"GFR={FREQS[i % 4]:.6e}", "MST", "ZRE?")]
    assert all(points[i + 1] == "ACV?" for i, c in enumerate(points) if c == "ZRE?")
    assert n >= 4 and not out.bad and "WARNING" not in out.log


@pytest.mark.parametrize("fault", ["silent", "one_lost", "late", "damaged", "one_damaged", "undecodable"])
@pytest.mark.parametrize("name", RUNNABLE)
def test_no_usable_answer_to_acv_is_not_a_restart(name, fault, bench):
    """Every point is kept, no new set-up, and no later answer is shifted."""
    b = bench(name)
    if fault in ("silent", "late"):
        b.dev.lost["ACV?"] = 10 ** 6
    elif fault == "one_lost":
        b.dev.at("ZRE?", 2, lambda: b.dev.lost.update({"ACV?": 1}))
    elif fault == "undecodable":
        b.dev.damaged["ACV?"] = [UnicodeDecodeError("ascii", b"\xff", 0, 1, "bad")]
    else:
        bad = ["", "OK", "ACV=0.2", "ACV=0..225500", "AC", "ACV=nan", "GFR=1.0000e+03", "ACV=-1.000", "=0.000"]
        b.dev.damaged["ACV?"] = bad * 100 if fault == "damaged" else ["AC=0.000"]
    b.dev.keeps_late = fault == "late"
    out = b.run()
    assert_no_noise(b, out)
    assert b.dev.sent.count("*RST") <= 2 and not out.bad           # at Start (and at the end)
    order = [f for f, _s in b.dev.points]
    assert order == [FREQS[i % 4] for i in range(len(order))] and len(order) >= 4
    assert out.log.count("not checked for a restart") == (fault in ("silent", "late", "damaged"))


@pytest.mark.parametrize("slow_s", [0.7, 1.2, 2.2])
@pytest.mark.parametrize("name", RUNNABLE)
def test_a_slow_alpha_is_not_a_lost_one(name, slow_s, bench):
    """Every answer takes longer than the limit of the check: no point is lost."""
    b = bench(name)
    b.dev.slow_s = slow_s
    out = b.run()
    assert_no_noise(b, out)
    order = [f for f, _s in b.dev.points]
    assert order == [FREQS[i % 4] for i in range(len(order))] and len(order) >= 4
    assert not out.bad and "has restarted" not in out.log


@pytest.mark.parametrize("name", ["Frequency_Scan_AlphaAN_GUI.py", "Temprature_Scan_AlphaAN_GUI.py", CCR[0]])
def test_silent_acv_costs_little_time_and_is_used_again_when_it_answers(name, bench):
    b = bench(name)
    seen = []
    b.dev.lost["ACV?"] = 10 ** 6
    b.dev.at("GFR=", 3, lambda: seen.append(b.dev.clock.now))
    b.dev.at("GFR=", 4, lambda: seen.append(b.dev.clock.now))
    b.dev.at("GFR=", 7, lambda: b.dev.lost.clear())
    b.dev.at("GFR=", 8, b.dev.restart)
    out = b.run(params(frequencies=FREQS * 2) if name in FSCAN else None)
    assert_no_noise(b, out)
    assert seen[1] - seen[0] <= 0.6, "one question with a short limit"
    assert out.log.count("gives no usable answer") == 1 and "ACV? is answered again" in out.log
    assert noise_points(b) == [FREQS[3]] and "the Alpha has restarted" in out.log


@pytest.mark.parametrize("name", RUNNABLE)
def test_link_that_breaks_right_after_a_good_point(name, bench):
    """ACV? and *IDN? fail: a program that reconnects measures the point
    again; one that cannot keeps it and says so."""
    b = bench(name)
    dev = b.dev

    def away():
        dev.no_listener_until = dev.clock.now + 2.5
    dev.at("ACV?", 3, away)
    out = b.run()
    if name in IN_PLACE:
        # The next command fails, as it did before this check existed.
        assert [round(f) for f, _r in out.rows] == [1000, 2000]
        assert "The point is kept" in out.log and out.error is not None
    else:
        assert_no_noise(b, out)
        assert "stopped answering right after the point at 2000 Hz" in out.log
        # Heating: the point stays NaN while the link is down, as in any outage.
        assert name in HEATING or [f for f, _s in dev.points].count(2000.0) >= 2


@pytest.mark.parametrize("name", RUNNABLE)
def test_an_alpha_that_shows_0_v_after_every_point_does_not_lose_the_run(name, bench):
    """ACV? after a finished point with a voltage was not yet asked on the
    instrument. If it read 0 there, a good run must still give its points."""
    b = bench(name)
    b.dev.zero_after_point = True
    out = b.run()
    assert_no_noise(b, out)
    assert out.log.count("are used WITHOUT this check") == 1
    assert b.dev.sent.count("*RST") <= 3                 # Start, one set-up more, end
    if name in ONE_SWEEP:
        assert [round(f) for f, _r in out.rows] == [round(f) for f in FREQS]


@pytest.mark.parametrize("status", [3, 4, 5])
@pytest.mark.parametrize("name", FSCAN[:1] + HEATING[:1] + PASSIVE + STEP + CCR)
def test_a_point_out_of_range_also_counts_for_the_safeguard(name, status, bench):
    """ACV? shows 0 after every point, and 1000 Hz always ends out of range."""
    b = bench(name)
    b.dev.zero_after_point = True

    def hook(cmd):
        b.dev.status = status if float(b.dev.set["GFR"]) == 1000.0 else 2
    b.dev.hook = hook
    b.dev.at("MST", 60 if name not in CCR[:2] else 300, b.trap)
    out = b.run(sweeps=1)
    assert_no_noise(b, out)
    assert {round(f) for f, _r in out.rows} == {2000, 5000, 10000}
    assert out.log.count("are used WITHOUT this check") == 1 and b.dev.sent.count("*RST") <= 3


@pytest.mark.parametrize("name", RUNNABLE)
def test_gfr_that_reads_something_else_does_not_lose_the_run(name, bench):
    b = bench(name)
    answer = b.dev.answer
    b.dev.answer = lambda cmd: (f"GFR={1.02 * float(b.dev.set['GFR']):.4e}" if cmd == "GFR?" else answer(cmd))
    b.dev.at("MST", 60 if name not in CCR[:2] else 300, b.trap)
    out = b.run(params(acv=0.0004), sweeps=1)
    assert_no_noise(b, out, acv="0.0004")
    assert {round(f) for f, _r in out.rows} == {1000, 2000, 5000, 10000}
    assert out.log.count("are used WITHOUT this check") == 1 and "GFR? does not show" in out.log
    assert b.dev.sent.count("*RST") <= 3


@pytest.mark.parametrize("acv", [0.25, 0.0004])
@pytest.mark.parametrize("where", ["GFR=", "<wait>", "ZRE?"])
@pytest.mark.parametrize("name", RUNNABLE)
def test_a_power_supply_that_flickers_twice_does_not_switch_the_check_off(name, where, acv, bench):
    """Two real restarts in a row at the very first point, when nothing is
    known yet about ACV? and GFR?, and a third one later."""
    b = bench(name)
    for n in (1, 2, 4):
        b.dev.at(where, n, b.dev.restart)
    out = b.run(params(acv=acv))
    assert "WITHOUT this check" not in out.log
    if acv < 0.002 and where == "GFR=":
        return                                 # restart just before GFR=: said in the log as not visible
    assert_no_noise(b, out, acv=str(acv))
    if name in ONE_SWEEP + PASSIVE:
        assert [round(f) for f, _r in out.rows][:4] == [round(f) for f in FREQS]


def test_a_new_start_checks_again():
    mod = load(FSCAN[0])
    dev = BenchAlpha()
    dev.zero_after_point = True
    b = mod.AlphaAN_Backend.__new__(mod.AlphaAN_Backend)
    b.instrument, b.params, b._task_may_be_running, b.stop_event = Session(dev), {}, False, None
    real, mod.time = mod.time, types.SimpleNamespace(sleep=dev.clock.sleep, monotonic=dev.clock.monotonic)
    try:
        b.initialize_instrument(params())
        assert b.measure_point(1000.0)[3] == 2 and b._restart_check.off
        b.initialize_instrument(b.params)                    # set up again in the same run
        assert b._restart_check.off
        dev.zero_after_point = False
        b.initialize_instrument(params())                    # Start: a new parameter dict
        assert not b._restart_check.off and b.measure_point(1000.0)[0] == R_REAL
        dev.restart()
        assert b.measure_point(2000.0)[0] == R_REAL
    finally:
        mod.time = real


@pytest.mark.parametrize("name", HEATING + FSCAN)
def test_a_timed_out_point_is_not_called_kept(name, bench):
    b = bench(name)

    def restart():
        b.dev.restart()
        b.dev.damaged["ACV?"] = ["ACV="] * 2
    b.dev.at("<wait>", 2, restart)
    out = b.run(sweeps=1)
    assert "The point at 2000 Hz has no result" in out.log
    assert not [ln for ln in out.log.splitlines() if "2000 Hz" in ln and "kept" in ln]


@pytest.mark.parametrize("name", FSCAN + HEATING)
def test_signal_source_fault_still_ends_the_run_without_another_query(name, bench):
    b = bench(name)
    b.dev.status = 6
    out = b.run()
    assert isinstance(out.error, RuntimeError) and "status 6" in str(out.error)
    after = b.dev.sent[b.dev.sent.index("ZRE?") + 1:]
    assert not [c for c in after if c.endswith("?")]


# --- voltages too small for the three decimals of ACV? -------------------------------

@pytest.mark.parametrize("name", RUNNABLE)
def test_small_voltage_gives_no_false_alarm_and_a_restart_is_found_by_the_frequency(name, bench):
    b = bench(name)
    out = b.run(params(acv=0.0004))
    assert_no_noise(b, out, acv="0.0004")
    assert "too small for ACV?" in out.log and "restarted" not in out.log
    assert out.log.count("too small for ACV?") == 1 and b.dev.sent.count("*RST") <= 2
    b = bench(name)
    b.dev.at("<wait>", 2, lambda: b.dev.at("GFR?", 1, b.dev.restart))     # after point 2
    out = b.run(params(acv=0.0004))
    assert_no_noise(b, out, acv="0.0004")
    assert "restarted" in out.log


@pytest.mark.parametrize("name", FSCAN)
def test_points_kept_unchecked_before_a_restart_are_named(name, bench):
    b = bench(name)

    def restart():
        b.dev.restart()
        b.dev.lost["ACV?"] = 2                # both tries at 2000 Hz; 5000 Hz is asked again
    b.dev.at("GFR=", 2, restart)
    out = b.run()
    assert out.error is None and "point at 2000 Hz and the next ones are kept, but not checked" in out.log
    assert "could not be checked may be noise too: 2000 Hz" in out.log
    assert out.rows[2][1] == pytest.approx(R_REAL)


def test_a_small_voltage_without_an_answer_to_gfr_is_said(capsys):
    mod, dev = load(FSCAN[0]), BenchAlpha()
    dev.lost["GFR?"] = 2
    check = mod.AlphaRestartCheck(0.0004)
    check.after_point(Session(dev), 1000.0, (1.0, 1.0, 1000.0, 2, 1))
    assert check.unchecked == [1000.0] and "GFR? gives no usable answer" in capsys.readouterr().out


def test_which_voltages_acv_can_judge():
    """0.002 V reads non-zero whether the Alpha rounds or cuts the decimals."""
    mod = load(FSCAN[0])
    assert mod.ALPHA_ACV_READABLE_V == 0.002
    for text, volts, lost in (("ACV=0.001", 0.0011, False), ("ACV=0.002", 0.002, False),
                              ("ACV=0.000", 0.002, True), ("ACV=2.000", 3.0, False)):
        dev = BenchAlpha()
        dev.damaged["ACV?"] = [text]
        assert mod.AlphaRestartCheck(volts)._restarted(Session(dev), 710.0) is lost, text


# --- Stop --------------------------------------------------------------------------

@pytest.mark.parametrize("name", [n for n in RUNNABLE if n != CLI])
def test_stop_during_the_set_up_after_a_restart(name, bench):
    b = bench(name)
    pressed = []

    def stop():
        pressed.append(b.dev.clock.now)
        b.stop.set()
    b.dev.at("GFR=", 2, lambda: (b.dev.restart(), b.dev.at("*RST", 1, stop)))
    out = b.run()
    assert out.error is None, (out.error, out.log)
    assert pressed and b.dev.clock.now - pressed[0] <= 15.0
    assert len(b.dev.points) == 2, "no point after Stop"
    assert all(r == pytest.approx(R_REAL, rel=1e-4) for _f, r in out.rows)


# --- C-V: the DC bias ----------------------------------------------------------------

def run_cv(b, tmp_path, **extra):
    mod, stop = b.mod, b.stop
    p = mod.validate_params(cvs.base_params(str(tmp_path), v_start=0.0, v_stop=2.0, v_max=2.0, **extra))
    link = mod.AlphaANLink(ALPHA, sleep=b.dev.clock.sleep)
    worker = mod.CVWorker(p, link, stop, queue.Queue(), sleep=b.dev.clock.sleep)
    worker.run()
    rows = []
    for path in worker.files:
        _h, names, data, _t = cvs.read_data_file(path)
        rows += [dict(zip(names, r)) for r in data]
    msgs = []
    while not worker.q.empty():
        msgs.append(worker.q.get())
    with open(worker.log_path, encoding="utf-8") as fh:
        events = fh.read()
    return worker, rows, "\n".join(str(m[1]) for m in msgs if m[0] in ("log", "error")), events


def check_cv(b, worker, rows, restart_at):
    dev, mod = b.dev, b.mod
    assert worker.end_reason == "complete" and worker.bias_confirmed is True
    want = [v for _c, _s, v in worker.p["waveform"]]
    raw = [n for n in rows[0] if n.lower().startswith("v")][0]
    assert [float(r[raw]) for r in rows] == pytest.approx(want)
    good = [s for _f, s in dev.points if float(s["ACV"]) > 0]
    assert [float(s["DCV"]) for s in good] == pytest.approx(want), "a point at the wrong bias"
    assert all(s["DCE"] == "1" for s in good)
    # After the restart: on at 0 V, then the usual steps, never one jump.
    levels = [v for _on, v in dev.bias[restart_at:]]
    assert dev.bias[restart_at:][0] == ("1", 0.0) and levels[1] == 0.0
    steps = [abs(b2 - a2) for a2, b2 in zip(levels, levels[1:])]
    assert max(steps) <= mod.RAMP_STEP_V + 1e-9, levels


@pytest.mark.parametrize("name", CV)
@pytest.mark.parametrize("when", ["bias_step", "same_bias", "during", "during_ramp"])
def test_cv_restart_ramps_the_bias_back(name, when, bench, tmp_path):
    b = bench(name)
    marks = []

    def restart():
        marks.append(len(b.dev.bias))
        b.dev.restart()
    word, n = {"bias_step": ("DCV=1.5", 1), "same_bias": ("GFR=", 4), "during": ("<wait>", 5),
               "during_ramp": ("DCV=2", 1)}[when]
    b.dev.at(word, n, restart)
    worker, rows, log, events = run_cv(b, tmp_path)
    assert marks
    check_cv(b, worker, rows, marks[0])
    assert "the Alpha has restarted" in log and "bias is ramped back" in log
    assert events.count("ALPHA_RESTARTED") == 1 and "BUS_ERROR" not in events
    status = [c for c in rows[0] if "status" in c.lower()][0]
    assert {r[status] for r in rows} == {"2"}


@pytest.mark.parametrize("name", CV)
def test_cv_healthy_run_and_silent_acv(name, bench, tmp_path):
    b = bench(name)
    worker, rows, log, _e = run_cv(b, tmp_path)
    n = len(worker.p["waveform"])
    assert worker.end_reason == "complete" and len(rows) == n
    assert b.dev.sent.count("ACV?") == n + 1 and "DCE?" not in b.dev.sent and "GFR?" not in b.dev.sent
    plain = [c for c in b.dev.sent if c != "ACV?"]
    b = bench(name)
    b.dev.lost["ACV?"] = 10 ** 6
    b.dev.keeps_late = True
    worker, rows, log, _e = run_cv(b, tmp_path)
    assert worker.end_reason == "complete" and len(rows) == n and "restarted" not in log
    assert [c for c in b.dev.sent if c != "ACV?"].count("*RST") == plain.count("*RST")
    assert [c for c in b.dev.sent if c.startswith("DC")] == [c for c in plain if c.startswith("DC")]


@pytest.mark.parametrize("name", CV)
def test_cv_link_that_breaks_right_after_a_good_point_keeps_it(name, bench, tmp_path):
    b = bench(name)
    dev = b.dev

    def away():
        dev.no_listener_until = dev.clock.now + 2.5
    dev.at("ACV?", 4, away)                   # once before point 1, then after each
    worker, rows, log, _e = run_cv(b, tmp_path)
    third = rows[2]
    assert "The point is kept" in log and "restarted" not in log
    assert float(third["R_raw"]) == pytest.approx(R_REAL) and float(third["X_raw"]) == pytest.approx(-2.0e6)
    assert float(third["Cp (F)"] if "Cp (F)" in third else third["Cp"]) > 0


@pytest.mark.parametrize("name", CV)
def test_cv_stop_during_the_set_up_leaves_the_bias_off(name, bench, tmp_path):
    b = bench(name)
    pressed = []

    def stop():
        pressed.append(b.dev.clock.now)
        b.stop.set()
    b.dev.at("DCV=1.5", 1, lambda: (b.dev.restart(), b.dev.at("*RST", 1, stop)))
    worker, _rows, log, _e = run_cv(b, tmp_path)
    assert pressed and b.dev.clock.now - pressed[0] <= 5.0
    assert worker.end_reason == "stop_button" and worker.bias_confirmed is True
    assert b.dev.set["DCE"] == "0" and float(b.dev.set["DCV"]) == 0 and float(b.dev.set["ACV"]) == 0


@pytest.mark.parametrize("name", CV)
def test_cv_bias_that_is_still_on_is_ramped_down_before_the_reset(name, bench, tmp_path):
    """0 V AC but DCE? = 1: whatever that is, no jump of the bias."""
    b = bench(name)
    marks = []

    def acv_lost():
        marks.append(len(b.dev.bias))
        b.dev.set["ACV"] = "0"
    b.dev.at("GFR=", 5, acv_lost)
    worker, rows, _log, _e = run_cv(b, tmp_path)
    assert worker.end_reason == "complete" and worker.bias_confirmed is True
    levels = [v for _on, v in b.dev.bias]
    assert max(abs(y - x) for x, y in zip(levels, levels[1:])) <= b.mod.RAMP_STEP_V + 1e-9, levels
    assert ("0", 0.0) in b.dev.bias[marks[0]:-1], "switched off before *RST"


# --- the same text everywhere ----------------------------------------------------------

def block_of(name):
    with open(path_of(name), encoding="utf-8") as fh:
        source = fh.read()
    start, end = "# === ALPHA RESTART CHECK (", "# === end of ALPHA RESTART CHECK ="
    assert source.count(start) == source.count(end) == 1, name
    return source[source.index(start):source.index(end)]


def test_the_check_is_identical_in_all_programs():
    assert len(PROGRAMS) == 16
    first = block_of(PROGRAMS[0])
    assert first.isascii() and "agent" not in first.lower()
    for name in PROGRAMS[1:]:
        assert block_of(name) == first, name


def test_every_program_that_starts_a_point_has_the_check():
    """Alpha_GPIB_Diagnostic_32bit sends its settings right before its one point."""
    found = set()
    for folder in (NOVO_DIR, os.path.join(NOVO_DIR, "Instrument_Control")):
        for f in os.listdir(folder):
            if f.endswith(".py"):
                with open(os.path.join(folder, f), encoding="utf-8") as fh:
                    if 'write("MST")' in fh.read():
                        found.add(f)
    assert found - {"Alpha_GPIB_Diagnostic_32bit.py"} == set(PROGRAMS)


def test_measure_point_is_the_same_in_the_programs_with_a_reconnect():
    texts = set()
    for name in HEATING + PASSIVE + STEP + CCR + CV:
        with open(path_of(name), encoding="utf-8") as fh:
            source = fh.read()
        for cls in ast.parse(source).body:
            if isinstance(cls, ast.ClassDef) and cls.name == "AlphaAN_Backend":
                texts |= {ast.get_source_segment(source, m) for m in cls.body
                          if isinstance(m, ast.FunctionDef) and m.name == "measure_point"}
    assert len(texts) == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
