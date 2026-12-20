"""
Shared fakes for the four CCR dielectric T-scan modules (Issue #53 E & F):

  pica/keysight/Temprature_Scan_CCR_E4980A_GUI.py            (CCR heating)
  pica/keysight/Temprature_Scan_Passive_CCR_E4980A_GUI.py    (CCR cooling)
  pica/novocontrol/Temprature_Scan_CCR_AlphaAN_GUI.py
  pica/novocontrol/Temprature_Scan_Passive_CCR_AlphaAN_GUI.py

A fake LS350 / LS340 pair behind one fake resource manager, a fake
analyzer that subclasses the module's real adapter (so the real
per-frequency file code runs), and a GUI object built WITHOUT Tk so the
worker thread can be run synchronously. No window is ever created.
"""

import importlib.util
import math
import os
import queue
import sys
import tempfile
import threading

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

LS350_ADDR = "GPIB0::12::INSTR"
LS340_ADDR = "GPIB0::19::INSTR"
ANALYZER_ADDR = "GPIB0::10::INSTR"


def load(rel):
    """Import a module file under a private name (once per file)."""
    name = "ccr_diel_under_test_" + os.path.basename(rel)[:-3]
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------- Lake Shores

class FakeLS350:
    """LS350 with a temperature that moves `step` K per KRDG? toward `goal`."""

    def __init__(self, t0, goal, step):
        self.t = float(t0)
        self.goal = float(goal)
        self.step = float(step)
        self.writes = []
        self.state = {
            "INTYPE? A": "3,0,1,0,1", "RDGST? A": "0",
            "HTRSET? 1": "1,2,0.000,1", "HTRSET? 2": "1,0,0.000,1",
            "HTRST? 1": "0", "HTRST? 2": "0",
            "RANGE? 1": "0", "RANGE? 2": "0",
            "OUTMODE? 1": "0,1,0", "OUTMODE? 2": "0,1,0",
            "OUTMODE? 3": "0,1,0", "OUTMODE? 4": "0,1,0",
            "SETP? 1": "0", "SETP? 2": "0", "PID? 1": "0.5,4,0", "PID? 2": "10,2,0",
            "HTR? 1": "40", "HTR? 2": "40", "TLIMIT? A": "0",
        }
        self.closed = False
        self.timeout = 0
        self.read_termination = self.write_termination = None

    def write(self, cmd):
        self.writes.append(cmd)
        head, _, args = cmd.partition(" ")
        parts = args.split(",")
        if head in ("RANGE", "SETP", "MOUT") and len(parts) == 2:
            self.state[f"{head}? {parts[0]}"] = parts[1]
        elif head == "OUTMODE":
            self.state[f"OUTMODE? {parts[0]}"] = ",".join(parts[1:])
        elif head == "PID":
            self.state[f"PID? {parts[0]}"] = ",".join(parts[1:])

    def query(self, cmd):
        if cmd == "*IDN?":
            return "LSCI,MODEL350,FAKE,1.0"
        if cmd.startswith("KRDG?"):
            if self.t < self.goal:
                self.t = min(self.goal, self.t + self.step)
            else:
                self.t = max(self.goal, self.t - self.step)
            return f"{self.t:.4f}"
        return self.state.get(cmd, "0")

    def clear(self):
        pass

    def close(self):
        self.closed = True

    def heater_enabling_writes(self):
        """Anything a passive module must never send."""
        bad = []
        for c in self.writes:
            head, _, args = c.partition(" ")
            parts = args.split(",")
            if head in ("SETP", "PID", "ZONE", "OUTMODE"):
                bad.append(c)
            elif head == "RAMP" and len(parts) > 1 and parts[1] != "0":
                bad.append(c)
            elif head in ("RANGE", "MOUT") and len(parts) == 2 and float(parts[1]) != 0:
                bad.append(c)
        return bad


class FakeLS340:
    def __init__(self, ta=45.5, tb=47.25):
        self.writes = []
        self.state = {"KRDG? A": f"{ta}", "KRDG? B": f"{tb}",
                      "RDGST? A": "0", "RDGST? B": "0", "RANGE?": "0", "HTR?": "0"}
        self.timeout = 0
        self.read_termination = self.write_termination = None

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd.startswith("RANGE "):
            self.state["RANGE?"] = cmd.split()[1]

    def query(self, cmd):
        if cmd == "*IDN?":
            return "LSCI,MODEL340,FAKE,1.0"
        return self.state.get(cmd, "0")

    def clear(self):
        pass

    def close(self):
        pass


class FakeRM:
    def __init__(self, mapping):
        self.mapping = dict(mapping)

    def open_resource(self, addr):
        if addr not in self.mapping:
            raise RuntimeError("VI_ERROR_RSRC_NFOUND")
        return self.mapping[addr]

    def list_resources(self):
        return tuple(self.mapping)


# --------------------------------------------------------------- analyzer

def fake_adapter_class(mod, script=None):
    """Subclass of the module's real adapter: instrument calls are faked,
    file writing is the module's own. `script` is a list consumed one entry
    per measure(): an Exception instance (raised), a status int, or None
    (normal point)."""
    base = mod.AnalyzerPanel.ADAPTER
    calls = {"open": 0, "reconnect": 0, "close": 0, "measured": []}
    script = list(script or [])

    class FakeAnalyzer(base):
        CALLS = calls

        def __init__(self, stop_event=None):       # no VISA, no backend
            self.params = {}
            self.idn = ""
            self.c0 = None
            self.paths = {}
            self.pica_paths = {}
            self.windeta_paths = {}
            self.files = mod.DurableFiles()

        def open(self, params):
            calls["open"] += 1
            self.params = params
            if hasattr(mod, "c0_from_params"):
                self.c0 = mod.c0_from_params(params)
            self.idn = "FAKE ANALYZER"
            return self.idn

        def pre_point_wait_s(self):
            return 0.0

        def measure(self, freq):
            calls["measured"].append(freq)
            item = script.pop(0) if script else None
            if isinstance(item, BaseException):
                raise item
            status = self.OK_STATUS if item is None else int(item)
            if hasattr(mod, "STATUS_FATAL") and status in mod.STATUS_FATAL:
                raise mod.AlphaFatalStatusError(f"Alpha-AN status {status}")
            omega = 2 * math.pi * freq
            cp = 1e-11
            return 1e6, -1.0 / (omega * cp), status, float(freq)

        def reconnect(self):
            calls["reconnect"] += 1

        def close(self):
            calls["close"] += 1

    return FakeAnalyzer


# --------------------------------------------------------------- GUI object

def make_gui(mod, cls_name, ls350, ls340, adapter_cls):
    """A GUI instance with just the attributes the worker uses (no Tk)."""
    cls = getattr(mod, cls_name)
    g = object.__new__(cls)
    g.stop_event = threading.Event()
    g.cmd_queue = queue.Queue()
    g.data_queue = queue.Queue()
    g.worker_done = threading.Event()
    g.ADAPTER = adapter_cls
    rm = FakeRM({LS350_ADDR: ls350, LS340_ADDR: ls340})
    real = mod.LS350Control

    def ls350_factory(*a, **k):
        return real(resource_manager=rm, sleep_fn=lambda s: None)

    mod.LS350Control = ls350_factory
    mod.LS350Control.SENSOR_TYPES = real.SENSOR_TYPES
    mod.LS350Control.UNITS = real.UNITS
    g._restore = lambda: setattr(mod, "LS350Control", real)
    return g


def analyzer_params(mod, freqs):
    p = {'frequencies': list(freqs), 'delay': 0.0, 'sample_name': "FakeSample",
         'lcr_visa': ANALYZER_ADDR, 'temp_program': "test"}
    if mod.ANALYZER_NAME == "E4980A":
        p.update({'ac_bias': 1.0, 'dc_bias': 0.0, 'aper': "MED", 'cable_len': "1",
                  'alc_enabled': True, 'corr_enabled': False})
    else:
        p.update({'acv': 1.0, 'mtm': 0.5, 'wire_mode': "2", 'geometry_mode': "area",
                  'area_mm2': 10.0, 'thickness_mm': 0.5,
                  'save_pica': True, 'save_windeta': True})
    return p


def base_cfg(mod, freqs, tag, folder=None):
    folder = folder or tempfile.mkdtemp()
    base = f"FakeSample_20261215_120000_{tag}"
    params = analyzer_params(mod, freqs)
    return {
        'sample': "FakeSample", 'params': params, 'freqs': list(freqs),
        'delay_s': 0.0, 'input': "A",
        'a_visa': ANALYZER_ADDR, 'ls350_visa': LS350_ADDR, 'ls340_visa': LS340_ADDR,
        'label_a': "Cold Head", 'label_b': "Sample Stage",
        'out_dir': folder, 'base': base,
        'filepath': os.path.join(folder, f"{base}.csv"),
    }


def heating_cfg(mod, freqs, target=12.0, folder=None, **over):
    cfg = base_cfg(mod, freqs, "CCR_Heat", folder)
    cfg.update({
        'target_t': target, 'rate': 1.0, 'tol': 0.5, 'dwell': 0.0, 'hold': False,
        'cutoff': 355.0, 'ls340_off_start': True, 'tlimit': False, 'lag_guard': False,
        'rate_cap': False, 'rate_table': mod.RATE_TABLE_CCR_SLOW,
        'zones': list(mod.CCR_ZONE_PRESETS[mod.DEFAULT_CCR_PRESET]["zones"]),
        'preset_name': mod.DEFAULT_CCR_PRESET,
    })
    cfg.update(over)
    return cfg


def cooling_cfg(mod, freqs, stop_temp=295.0, folder=None, guard=None):
    cfg = base_cfg(mod, freqs, "CCR_Cool", folder)
    cfg.update({'window_s': 30.0, 'stop_temp': stop_temp,
                'guard': guard or mod.GUARD_MODES[0]})
    return cfg


def run_worker(g, cfg, timeout=60.0):
    """Run the worker on a thread; return every queued message."""
    t = threading.Thread(target=g._run_worker, args=(cfg,), daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        g.stop_event.set()
        t.join(10)
        raise AssertionError("worker did not finish")
    out = []
    while not g.data_queue.empty():
        out.append(g.data_queue.get_nowait())
    return out


def logs(msgs):
    return [p for k, p in msgs if k in ("log", "error")]


# --------------------------------------------------------------- VISA scan (Issue #53 K)

class FakeCombo:
    """ttk.Combobox stand-in: get/set and the 'values' item."""

    def __init__(self, value=""):
        self.value = value
        self.items = {}

    def get(self):
        return self.value

    def set(self, value):
        self.value = value

    def __setitem__(self, key, val):
        self.items[key] = val

    def __getitem__(self, key):
        return self.items[key]


class FakeLabel:
    def __init__(self):
        self.text = ""

    def config(self, **kw):
        self.text = kw.get("text", self.text)


class FakeIdnInst:
    """Any instrument for *IDN? discovery (plain open/close or `with`)."""

    def __init__(self, idn):
        self.idn = idn
        self.timeout = 0
        self.read_termination = self.write_termination = None

    def query(self, cmd):
        assert cmd == "*IDN?"
        return self.idn

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def fake_pyvisa(idn_by_addr):
    """A pyvisa stand-in whose ResourceManager() serves FakeIdnInst objects."""
    rm = FakeRM({a: FakeIdnInst(i) for a, i in idn_by_addr.items()})

    class _PyVisa:
        @staticmethod
        def ResourceManager():
            return rm
    return _PyVisa


def visa_gui(mod, cls_name):
    """A GUI instance with just the VISA scan/identify attributes (no Tk)."""
    g = object.__new__(getattr(mod, cls_name))
    g.lcr_cb, g.ls350_cb, g.ls340_cb = FakeCombo(), FakeCombo(), FakeCombo()
    g.lbl_conn = FakeLabel()
    g.resource_labels = {}
    g._user_picked = set()
    g._visa_busy = True
    g.visa_queue = queue.Queue()
    g.logged = []
    g.log = g.logged.append
    g._refresh_states = lambda: None
    return g


def user_picks(g, cb, value):
    """What <<ComboboxSelected>> does when the user chooses an entry."""
    cb.set(value)
    g._user_picked.add(cb)


def run_scan(mod, g, idn_by_addr):
    """Scan VISA as the button does: worker (synchronous) then the Tk-side
    queue handler. pyvisa is faked for the duration."""
    real = mod.pyvisa
    mod.pyvisa = fake_pyvisa(idn_by_addr)
    try:
        g._visa_busy = True
        g._visa_scan_worker()
        g._process_visa_queue()
    finally:
        mod.pyvisa = real


def run_identify(mod, g, idn_by_addr):
    real = mod.pyvisa
    mod.pyvisa = fake_pyvisa(idn_by_addr)
    try:
        g._visa_busy = True
        g._visa_identify_worker(list(idn_by_addr))
        g._process_visa_queue()
    finally:
        mod.pyvisa = real


def check_stale_address_cleared(mod, cls_name, analyzer_addr, analyzer_idn):
    """After Scan/Identify no combobox may keep text that is no longer in its
    list: a hand-pick still on the bus stays, anything stale is cleared."""
    full = {analyzer_addr: analyzer_idn,
            "GPIB0::5::INSTR": "LSCI,MODEL350,LSA1,1.0",
            "GPIB0::7::INSTR": "LSCI,MODEL340,340A,1.0"}
    g = visa_gui(mod, cls_name)
    run_identify(mod, g, full)
    assert g._selected_addr(g.ls340_cb) == "GPIB0::7::INSTR"
    pick = next(v for v in g.ls350_cb['values'] if v.startswith("GPIB0::5::"))
    user_picks(g, g.ls350_cb, pick)

    run_identify(mod, g, {a: i for a, i in full.items() if a != "GPIB0::7::INSTR"})
    assert g.ls340_cb.get() == ""                               # LS340 unplugged
    assert g._selected_addr(g.ls350_cb) == "GPIB0::5::INSTR"    # hand-pick kept
    assert g._selected_addr(g.lcr_cb) == analyzer_addr

    run_identify(mod, g, {analyzer_addr: analyzer_idn})         # hand-picked LS350 gone too
    assert g.ls350_cb.get() == "" and g.ls340_cb.get() == ""
    assert g._selected_addr(g.lcr_cb) == analyzer_addr


def run_passive_mode(mod, mode):
    """Passive worker with the Cooling / Natural warming choice -> cfg."""
    fake = fake_adapter_class(mod)
    g = make_gui(mod, "DielectricCCRSensingGUI",
                 FakeLS350(t0=300.0, goal=290.0, step=0.25), FakeLS340(), fake)
    try:
        cfg = cooling_cfg(mod, (1000.0,), stop_temp=299.0)
        cfg['passive_mode'] = mode
        msgs = run_worker(g, cfg)
    finally:
        g._restore()
    assert not [p for k, p in msgs if k == "error"], logs(msgs)
    return cfg


def run_stop_direction(mod, mode, t0, goal, stop_temp, step=0.25):
    """Passive worker with a moving LS350 T -> (point temperatures, log text)."""
    fake = fake_adapter_class(mod)
    g = make_gui(mod, "DielectricCCRSensingGUI",
                 FakeLS350(t0=t0, goal=goal, step=step), FakeLS340(), fake)
    try:
        cfg = cooling_cfg(mod, (1000.0,), stop_temp=stop_temp)
        cfg['passive_mode'] = mode
        msgs = run_worker(g, cfg)
    finally:
        g._restore()
    assert not [p for k, p in msgs if k == "error"], logs(msgs)
    return [p['temp'] for k, p in msgs if k == "point"], "\n".join(logs(msgs))


def check_stop_direction(mod):
    """Cooling stops at T <= stop T (unchanged); Natural warming at T >= stop T,
    never on the first point when the stop T is above the starting T."""
    temps, text = run_stop_direction(mod, "Natural warming", 290.0, 300.0, 292.0)
    assert len(temps) > 2 and temps[0] < 292.0, temps
    assert temps[-1] >= 292.0 - 0.5 and max(temps) < 293.0, temps
    assert "Reached stop temperature >= 292 K" in text, text
    temps, text = run_stop_direction(mod, "Cooling", 300.0, 290.0, 298.0)
    assert len(temps) > 2 and temps[0] > 298.0, temps
    assert temps[-1] <= 298.0 + 0.5 and min(temps) > 297.0, temps
    assert "Reached stop temperature <= 298 K" in text, text
    # no mode in cfg (older callers) -> the cooling rule
    temps, text = run_stop_direction(mod, None, 300.0, 290.0, 298.0)
    assert "Reached stop temperature <= 298 K" in text, text


def read_lines(path, encoding="utf-8"):
    with open(path, encoding=encoding, newline="") as f:
        return f.read().splitlines()


def run_tests(namespace):
    """Plain-python runner: python tests/<file>.py"""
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
