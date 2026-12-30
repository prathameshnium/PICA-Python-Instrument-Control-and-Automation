"""
Shared fakes for the four Keithley 2400 CCR module tests (Issue #53 E & F):

  tests/test_rt_k2400_ccr_t_control.py
  tests/test_rt_k2400_ccr_t_sensing.py
  tests/test_rt_k2400_k2182_ccr_t_control.py
  tests/test_rt_k2400_k2182_ccr_t_sensing.py

The worker of each GUI class is run on the test thread against fake VISA
sessions (LS350, LS340, K2400 via a fake PyMeasure class, K2182A). The GUI
object is made with __new__, so no Tk window is ever created.

This file is not collected by pytest (no test_ prefix).
"""

import csv
import importlib.util
import os
import queue
import sys
import tempfile
import threading
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import matplotlib  # noqa: E402
matplotlib.use("Agg")

END = "# END OF CCR COMMON BLOCK"

K2400_IDN = "KEITHLEY INSTRUMENTS INC.,MODEL 2400,1234567,C32"
K2182_IDN = "KEITHLEY INSTRUMENTS INC.,MODEL 2182A,1234567,C02"
LS350_IDN = "LSCI,MODEL350,LSA0000,1.0"
LS340_IDN = "LSCI,MODEL340,000000,061407"

ADDR_K2400 = "GPIB0::24::INSTR"
ADDR_K2182 = "GPIB0::7::INSTR"
ADDR_LS350 = "GPIB0::12::INSTR"
ADDR_LS340 = "GPIB0::19::INSTR"

# Issue #53 L: LS340 A (cold head), B (sample stage) and the dropout flag
# follow the module's own columns in every CCR data file.
CCR_COLUMNS = ["T_ColdHead_LS340A (K)", "T_SampleStage_LS340B (K)", "LS340_Dropout"]
DATA_COLUMNS_CTRL = [
    "Timestamp", "Elapsed_s", "T_Sample_LS350_K", "dT_Read_K", "RDGST_350", "Setpoint_K",
    "Voltage_V", "Resistance_Ohm", "Current_A",
    "Heater1_pct", "Range1", "Heater2_pct", "Range2", "Zone", "Event",
] + CCR_COLUMNS
DATA_COLUMNS_SENS = [
    "Timestamp", "Elapsed_s", "T_Sample_LS350_K", "dT_Read_K", "RDGST_350",
    "dT_dt_K_min", "Voltage_V", "Resistance_Ohm", "Current_A", "Note",
] + CCR_COLUMNS
EVENT_CTRL = DATA_COLUMNS_CTRL.index("Event")
NOTE_SENS = DATA_COLUMNS_SENS.index("Note")


def read_text(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def gui_part(rel):
    return read_text(rel).split(END, 1)[1]


def load(rel):
    name = "k2400_ccr_under_test_" + os.path.basename(rel)[:-3]
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    if hasattr(mod, "LS_COMMAND_GAP_S"):
        mod.LS_COMMAND_GAP_S = 0.0      # no real 50 ms waits; pacing: test_ccr_modules.py
    return mod


# ------------------------------------------------------------------ fakes

class FakeAdapter:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeK2400:
    """Stands in for pymeasure's Keithley2400 and records the call order."""

    TRACKED = ("wires", "source_current_range", "compliance_voltage", "source_current")

    def __init__(self, address="", idn=K2400_IDN, voltage_value=1.0e-3,
                 fail_shutdown=False, compliance_tripped=False, on_read=None):
        object.__setattr__(self, "address", address)
        object.__setattr__(self, "events", [])
        object.__setattr__(self, "id", idn)
        object.__setattr__(self, "voltage_value", voltage_value)
        object.__setattr__(self, "fail_shutdown", fail_shutdown)
        object.__setattr__(self, "compliance_tripped", compliance_tripped)
        object.__setattr__(self, "on_read", on_read)
        object.__setattr__(self, "adapter", FakeAdapter())
        object.__setattr__(self, "reads", 0)

    def __setattr__(self, name, value):
        if name in self.TRACKED:
            self.events.append(("set", name, value))
        object.__setattr__(self, name, value)

    def _call(self, name):
        self.events.append(("call", name))

    def reset(self):
        self._call("reset")

    def use_rear_terminals(self):
        self._call("use_rear_terminals")

    def use_front_terminals(self):
        self._call("use_front_terminals")

    def apply_current(self):
        self._call("apply_current")

    def measure_voltage(self, *args, **kwargs):
        self._call("measure_voltage")

    def enable_source(self):
        self._call("enable_source")

    def write(self, cmd):
        self.events.append(("write", cmd))

    def ask(self, cmd):
        self.events.append(("ask", cmd))
        if "PROT:TRIP?" in cmd.upper():
            return "1" if self.compliance_tripped else "0"
        return "0"

    def shutdown(self):
        self._call("shutdown")
        if self.fail_shutdown:
            raise RuntimeError("VISA bus error")

    @property
    def voltage(self):
        object.__setattr__(self, "reads", self.reads + 1)
        if self.on_read:
            self.on_read(self.reads)
        return self.voltage_value

    def names(self):
        return [e[1] for e in self.events if e[0] in ("call", "set")]


class FakeInst:
    """Generic VISA session: records writes, answers queries from a dict."""

    def __init__(self, idn, state=None):
        self.idn = idn
        self.writes = []
        self.queries = []
        self.state = dict(state or {})
        self.closed = False
        self.timeout = 2000
        self.read_termination = "\n"
        self.write_termination = "\n"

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
        elif head in ("SETP", "TLIMIT") and len(parts) == 2:
            self.state[f"{head}? {parts[0]}"] = parts[1]

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn
        if cmd.endswith(":DFIL?"):      # 2182A digital filter: ON after *RST
            return self.state.get(cmd, "1")
        return self.state.get(cmd, "0")

    def clear(self):
        pass

    def close(self):
        self.closed = True


class FakeK2182(FakeInst):
    def __init__(self, idn=K2182_IDN, volts=(2.0e-3, 2.0e-3), on_read=None):
        super().__init__(idn)
        self.volts = list(volts)
        self.on_read = on_read
        self.reads = 0

    def assert_trigger(self):
        self.writes.append("<GET>")

    def wait_for_srq(self, timeout=None):
        self.writes.append("<SRQ>")

    def query_ascii_values(self, cmd):
        self.queries.append(cmd)
        self.reads += 1
        if self.on_read:
            self.on_read(self.reads)
        return list(self.volts)


def ls350_fake(t_k=10.0):
    return FakeInst(LS350_IDN, {
        "INTYPE? A": "3,1,0,0,1,1",
        "RDGST? A": "0",
        "KRDG? A": f"{t_k}",
        "HTRSET? 1": "1,4,0,1",
        "HTRSET? 2": "1,4,0,1",
        "HTRST? 1": "0",
        "HTRST? 2": "0",
        "PID? 1": "1.6,4,0",
        "PID? 2": "10,2,0",
        "TLIMIT? A": "0",
    })


def ls340_fake():
    return FakeInst(LS340_IDN, {
        "KRDG? A": "45.5", "KRDG? B": "47.25",
        "RDGST? A": "0", "RDGST? B": "0",
        "RANGE?": "0",
    })


class FlakyLS340(FakeInst):
    """LS340 that stops answering while dead_fn() is True (Issue #53 I).

    While dead every query, write and device clear times out, *IDN? too, as
    a hung unit on the bus does. Records clear() calls in .clears."""

    def __init__(self, dead_fn):
        super().__init__(LS340_IDN, {
            "KRDG? A": "45.5", "KRDG? B": "47.25",
            "RDGST? A": "0", "RDGST? B": "0", "RANGE?": "0",
        })
        self.dead_fn = dead_fn
        self.clears = 0
        self.log = []                 # every bus action, in order

    def _check(self, what):
        self.log.append(what)
        if self.dead_fn():
            raise RuntimeError("VI_ERROR_TMO (-1073807339): Timeout expired")

    def write(self, cmd):
        self._check(cmd)
        super().write(cmd)

    def query(self, cmd):
        self._check(cmd)
        return super().query(cmd)

    def clear(self):
        self._check("<device clear>")
        self.clears += 1


class FakeRM:
    def __init__(self, sessions):
        self.sessions = dict(sessions)
        self.opened = []

    def open_resource(self, addr):
        self.opened.append(addr)
        if addr not in self.sessions:
            raise RuntimeError(f"VI_ERROR_RSRC_NFOUND: {addr}")
        return self.sessions[addr]

    def list_resources(self):
        return tuple(self.sessions)


class Rig:
    """Wires fakes into a loaded module and runs its worker synchronously."""

    def __init__(self, mod, gui_cls_name, k2182=False, points=3,
                 k2400_kwargs=None, k2182_kwargs=None, ls340=True):
        self.mod = mod
        self.gui = object.__new__(getattr(mod, gui_cls_name))
        self.gui.stop_event = threading.Event()
        self.gui.cmd_queue = queue.Queue()
        self.gui.data_queue = queue.Queue()
        self.gui.worker_done = threading.Event()

        def stop_after(n):
            if n >= points:
                self.gui.stop_event.set()

        self.ls350 = ls350_fake()
        self.ls340 = ls340_fake() if ls340 is True or not ls340 else ls340
        sessions = {ADDR_LS350: self.ls350}
        if ls340:
            sessions[ADDR_LS340] = self.ls340
        self.k2182 = None
        kw = dict(k2400_kwargs or {})
        if k2182:
            k2kw = dict(k2182_kwargs or {})
            k2kw.setdefault("on_read", stop_after)
            self.k2182 = FakeK2182(**k2kw)
            sessions[ADDR_K2182] = self.k2182
        else:
            kw.setdefault("on_read", stop_after)
        self.rm = FakeRM(sessions)
        self.k2400_instances = []

        def factory(address):
            dev = FakeK2400(address=address, **kw)
            self.k2400_instances.append(dev)
            return dev

        self._saved = (mod._pyvisa, mod.Keithley2400)
        mod._pyvisa = types.SimpleNamespace(ResourceManager=lambda: self.rm)
        mod.Keithley2400 = factory
        self.folder = tempfile.mkdtemp(prefix="k2400_ccr_")

    @property
    def k2400(self):
        return self.k2400_instances[-1] if self.k2400_instances else None

    def restore(self):
        self.mod._pyvisa, self.mod.Keithley2400 = self._saved

    def run(self, cfg):
        try:
            self.gui._run_worker(cfg)
        finally:
            self.restore()
        msgs = []
        while not self.gui.data_queue.empty():
            msgs.append(self.gui.data_queue.get_nowait())
        return msgs

    def base_cfg(self, name, **extra):
        cfg = {
            'sample': "TestSample", 'current_ma': 1.0, 'current': 1.0e-3,
            'compliance': 10.0, 'terminals': "Rear", 'delay': 0.0,
            'input': "A", 'k_visa': ADDR_K2400, 'ls350_visa': ADDR_LS350,
            'ls340_visa': ADDR_LS340,
            'label_a': "Cold Head", 'label_b': "Sample Stage",
            'filepath': os.path.join(self.folder, name),
        }
        cfg.update(extra)
        return cfg


def ctrl_cfg(rig, mod, name, **extra):
    zones = mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"]
    cfg = rig.base_cfg(name, target_t=300.0, rate=1.0, tol=0.5, dwell=60.0,
                       hold=False, cutoff=355.0, ls340_off_start=True,
                       tlimit=False, lag_guard=False, rate_cap=False,
                       rate_table=mod.RATE_TABLE_CCR_SLOW, zones=zones,
                       preset_name=mod.DEFAULT_CCR_PRESET)
    cfg.update(extra)
    return cfg


def sens_cfg(rig, mod, name, **extra):
    cfg = rig.base_cfg(name, window_s=30.0, stop_temp=None, guard=mod.GUARD_MODES[0])
    cfg.update(extra)
    return cfg


def ramp_ls350(inst, t0, step):
    """Make a fake LS350 read t0, t0 + step, ... on KRDG? A."""
    state = {'t': t0 - step}
    orig = inst.query

    def query(cmd):
        if cmd == "KRDG? A":
            state['t'] += step
            return f"{state['t']:.4f}"
        return orig(cmd)
    inst.query = query


def run_stop_direction(mod, gui, mode, t0, step, stop_temp, k2182=False):
    """Passive worker on a ramping LS350 -> (sample T per CSV row, log text).
    At most 200 points, so a run whose stop rule never fires still ends."""
    rig = Rig(mod, gui, k2182=k2182, points=200)
    ramp_ls350(rig.ls350, t0, step)
    extra = {'k2182_visa': ADDR_K2182} if k2182 else {'sense_mode': "4-Wire", 'wires': 4}
    cfg = sens_cfg(rig, mod, "run_stop_dir.csv", stop_temp=stop_temp, **extra)
    if mode is not None:
        cfg['passive_mode'] = mode
    msgs = rig.run(cfg)
    assert errors(msgs) == [], msgs
    rows = read_csv(cfg['filepath'])
    hdr = next(i for i, r in enumerate(rows) if "T_Sample_LS350_K" in r)
    col = rows[hdr].index("T_Sample_LS350_K")
    temps = [float(r[col]) for r in rows[hdr + 1:]]
    return temps, "\n".join(p for k, p in msgs if k == "log")


def check_stop_direction(mod, gui, k2182=False):
    """Cooling stops at T <= stop T (unchanged); Natural warming at T >= stop T,
    never on the first point when the stop T is above the starting T."""
    temps, text = run_stop_direction(mod, gui, "Natural warming", 10.0, 0.25, 11.0, k2182)
    assert 2 < len(temps) < 200 and temps[0] < 11.0, temps
    assert temps[-1] >= 11.0 - 0.5 and max(temps) < 12.0, temps
    assert "Reached stop temperature >= 11 K" in text, text
    temps, text = run_stop_direction(mod, gui, "Cooling", 10.0, -0.25, 9.0, k2182)
    assert 2 < len(temps) < 200 and temps[0] > 9.0, temps
    assert temps[-1] <= 9.0 + 0.5 and min(temps) > 8.0, temps
    assert "Reached stop temperature <= 9 K" in text, text
    # the old rule would have stopped a warming run on its first point
    temps, text = run_stop_direction(mod, gui, None, 10.0, 0.25, 11.0, k2182)
    assert "Reached stop temperature <= 11 K" in text and len(temps) <= 2, temps

def companion_paths(mod, data_path):
    """(diagnostics CSV, metadata JSON) written next to a CCR data file."""
    return mod.CCRDiagnosticsFile.path_for(data_path), mod.CCRRunMetadata.path_for(data_path)


def read_json(path):
    import json
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def diag_header(mod, measured):
    """Diagnostics header of a module: COMMON BLOCK columns plus the module's
    extra columns (STEP_DIAG_EXTRA_COLUMNS / CCR_DIAG_HEATER_W_COLUMNS)."""
    extra = getattr(mod, "STEP_DIAG_EXTRA_COLUMNS", None) or getattr(mod, "CCR_DIAG_HEATER_W_COLUMNS", ())
    return mod.CCRDiagnosticsFile(extra_columns=extra).header(measured)


def read_raw(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def read_csv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def pica_version_text():
    """pica.__version__ as written in pica/__init__.py (read, not imported)."""
    for line in read_text("pica/__init__.py").splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise AssertionError("no __version__ in pica/__init__.py")


def check_main_header(rows, columns):
    """Issue #53 L: CCR origin + sensor mapping line right above the columns."""
    h = rows.index(columns)
    line = ",".join(rows[h - 1])      # a plain # line, not one quoted cell
    assert line.startswith("# CCR module:"), line
    assert "LS340 A = cold head, LS340 B = sample stage" in line, line
    assert "_diagnostics.csv" in line and "_metadata.json" in line, line
    assert all("".join(r).isascii() for r in rows)
    return h


def check_companions(mod, gui_cls_name, rel, cfg, n_rows, idn_keys, passive_mode=None):
    """Issue #53 M: diagnostics CSV + metadata JSON next to the data file."""
    diag_path, meta_path = companion_paths(mod, cfg['filepath'])
    assert not os.path.exists(os.path.splitext(cfg['filepath'])[0] + "_LS340.csv")
    diag = read_csv(diag_path)
    hdr = diag_header(mod, "Resistance_Ohm")
    h = diag.index(hdr)
    assert all(r[0].startswith("#") for r in diag[:h])
    assert len(diag) - h - 1 == n_rows
    for r in diag[h + 1:]:
        assert len(r) == len(hdr) and r[hdr.index("LS340_Dropout")] in ("0", "1")
    if getattr(mod, "CCR_DIAG_HEATER_W_COLUMNS", None):    # heating: watts + active PID appended
        assert hdr[-6:] == ["Heater1_W", "Heater2_W", "Active_P", "Active_I", "Active_D", "Active_MOUT_pct"]
        w1_i, w2_i = hdr.index("Heater1_W"), hdr.index("Heater2_W")
        assert all(r[w2_i] != "NaN" and float(r[w2_i]) >= 0 and float(r[w1_i]) >= 0
                   for r in diag[h + 1:])
    else:
        assert hdr[-1] == "Event"
    j = read_json(meta_path)
    assert j["program_file"] == os.path.basename(rel)
    assert j["program_version"] == getattr(mod, gui_cls_name).PROGRAM_VERSION
    assert j["pica_version"] == pica_version_text()
    assert j["start_time"] and j["end_time"] and j["end_status"]
    assert j["ccr_sensor_mapping"]["LS340 A"] == "cold head"
    assert j["ccr_sensor_mapping"]["LS340 B"] == "sample stage"
    for key in idn_keys:
        assert j["instruments_idn"][key], key
    assert j["parameters"]["filepath"] == cfg['filepath']
    assert j["parameters"]["sample"] == cfg['sample']
    if passive_mode is None:
        assert "passive_mode" not in j
    else:
        assert j["passive_mode"] == passive_mode
    return diag[h + 1:], j


def dropout_rig(mod, gui_cls_name, k2182=False, points=8, dead=(3, 5)):
    """Rig whose LS340 stops answering for readings dead[0]..dead[1]
    (counted on the sample instrument's reads) and then comes back."""
    holder = {}

    def dead_fn():
        rig = holder.get('rig')
        src = None if rig is None else (rig.k2182 if k2182 else rig.k2400)
        n = 0 if src is None else src.reads
        return dead[0] <= n <= dead[1]

    rig = Rig(mod, gui_cls_name, k2182=k2182, points=points, ls340=FlakyLS340(dead_fn))
    holder['rig'] = rig
    return rig


def run_fast_recovery(mod, rig, cfg):
    """Run with the LS340 recovery backoff set to 0 s (restored after)."""
    saved = mod.LS340Reader.BACKOFF_S
    mod.LS340Reader.BACKOFF_S = 0.0
    try:
        return rig.run(cfg)
    finally:
        mod.LS340Reader.BACKOFF_S = saved


def check_dropout_run(mod, rig, cfg, columns, msgs, points=8, dead=(3, 5)):
    """Issue #53 I: the run goes on, dropout rows are NaN + flagged, logging
    resumes after device clear -> *CLS -> reopen, and *RST is never sent."""
    assert errors(msgs) == [], msgs
    rows = read_csv(cfg['filepath'])
    h = rows.index(columns)
    data = rows[h + 1:]
    assert len(data) == points
    ia, ib, idr = (columns.index(c) for c in CCR_COLUMNS)
    want = ["1" if dead[0] <= k <= dead[1] else "0" for k in range(1, points + 1)]
    assert [r[idr] for r in data] == want
    for r in data:
        if r[idr] == "1":
            assert r[ia] == "NaN" and r[ib] == "NaN"
        else:
            assert float(r[ia]) == 45.5 and float(r[ib]) == 47.25
    log = rig.ls340.log
    assert not any("RST" in c.upper() for c in log), log
    last = len(log) - 1 - log[::-1].index("<device clear>")
    assert log[last + 1] == "*CLS" and log[last + 2] == "*IDN?", log[last:last + 3]
    assert rig.ls340.clears >= 1
    logs = [str(p) for k, p in msgs if k == "log"]
    assert any("LS340 recovery" in p and "could not reopen" in p for p in logs)
    assert any("LS340 recovery" in p and "session reopened" in p for p in logs)
    diag = read_csv(mod.CCRDiagnosticsFile.path_for(cfg['filepath']))
    hdr = diag_header(mod, "Resistance_Ohm")
    drows = diag[diag.index(hdr) + 1:]
    assert [r[hdr.index("LS340_Dropout")] for r in drows] == want
    assert all(r[hdr.index("RDGST_340A")] == "OK" for r, w in zip(drows, want) if w == "0")


def errors(msgs):
    return [p for k, p in msgs if k == "error"]


def run_main(namespace):
    """Plain-python runner shared by the four test files."""
    failures = 0
    for name, fn in sorted(namespace.items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print("FAIL", name, "-", exc)
    return 1 if failures else 0
