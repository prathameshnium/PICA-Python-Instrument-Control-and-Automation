"""Regression tests for the 21_12_26 lab-run fixes:

1. LS340 dropout warning dedupe across all 18 CCR modules (no 2,000-line `(3)` flood).
2. Stop-button repeat dedupe, STOPPING... state, and startup cancellation + 5 s ARM? timeout.
3. LS350 analog outputs 3/4: Monitor Out (mode 4) separated from control modes (1,2,3,5),
   edge-triggered console warnings, and non-silent periodic guard error logging.
4. K2182 connect clear-retry, 2 s error-cleanup timeout before clear()/:ABOR, 3-miss tolerance
   in the 5 non-CCR k2400_2182 R-T GUIs, and no *RST sent to live LS350 controllers.
"""

import importlib.util
import math
import os
import queue
import sys
import threading
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import matplotlib  # noqa: E402
matplotlib.use("Agg")

import k2400_ccr_test_support as S  # noqa: E402

K = "pica/keithley/"
CCR_K = [
    K + "delta_mode/Delta_RT_K6221_K2182_CCR_Sensing_GUI.py",
    K + "delta_mode/Delta_RT_K6221_K2182_CCR_T_Control_GUI.py",
    K + "k2400/RT_K2400_CCR_T_Sensing_GUI.py",
    K + "k2400/RT_K2400_CCR_T_Control_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_CCR_T_Sensing_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_CCR_T_Control_GUI.py",
    K + "k6221_2182/RT_K6221_K2182_CCR_T_Sensing_GUI.py",
    K + "k6221_2182/RT_K6221_K2182_CCR_T_Control_GUI.py",
    K + "k6517b/High_Resistance/RT_K6517B_CCR_T_Sensing_GUI.py",
    K + "k6517b/High_Resistance/RT_K6517B_CCR_T_Control_GUI.py",
]
KS = [
    "pica/keysight/" + n for n in (
        "Temprature_Scan_Passive_CCR_E4980A_GUI.py",
        "Temprature_Scan_CCR_E4980A_GUI.py",
        "Step_Frequency_Scan_CCR_E4980A_GUI.py",
    )
]
NV = [
    "pica/novocontrol/" + n for n in (
        "Temprature_Scan_Passive_CCR_AlphaAN_GUI.py",
        "Temprature_Scan_CCR_AlphaAN_GUI.py",
        "Step_Frequency_Scan_CCR_AlphaAN_GUI.py",
    )
]
LK = [
    "pica/lakeshore/T_Sensing_CCR_GUI.py",
    "pica/lakeshore/T_Control_L350_L340_CCR_GUI.py",
]
ALL_CCR = CCR_K + KS + NV + LK
PASSIVE_CCR = [
    r for r in ALL_CCR
    if "Passive_CCR" in r or "CCR_T_Sensing" in r or "CCR_Sensing" in r or r.endswith("T_Sensing_CCR_GUI.py")
]
NON_CCR_K2400_2182_RT = [
    K + f"k2400_2182/RT_K2400_K2182_{suffix}_GUI.py"
    for suffix in ("L350_T_Sensing", "L340_T_Sensing", "CC34_T_Sensing", "L340_T_Control", "T_Control")
]
NO_LS350_RST_MODULES = [
    K + "k2400/RT_K2400_L350_T_Sensing_GUI.py",
    K + "k2400_2182/RT_K2400_K2182_T_Control_GUI.py",
    K + "k2400/RT_K2400_L350_T_Control_GUI.py",
    K + "delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py",
    K + "k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
]


def _load(rel):
    path = os.path.join(REPO_ROOT, rel)
    name = "lab_fix_reg_" + rel.replace("/", "_").replace("\\", "_").replace(".", "_")
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _gui_cls(mod):
    for obj in vars(mod).values():
        if isinstance(obj, type) and any(hasattr(obj, m) for m in ("_run_worker", "_logging_tick", "_experiment_loop")):
            return obj
    raise AssertionError(f"No GUI class found in {mod.__name__}")


# --------------------------------------------------- 1. LS340 log-flood fix

@pytest.mark.parametrize("rel", ALL_CCR, ids=lambda r: os.path.basename(r))
def test_all_18_ccr_modules_only_log_ls340_when_error_count_grows(rel):
    gui = S.gui_part(rel)
    assert "Only a growing count: it stands still between recovery tries." in gui
    assert "not ls340.dropout" in gui or "not self.ls340.dropout" in gui


def test_ls340_long_outage_does_not_flood_delta_ccr(monkeypatch, tmp_path):
    """Simulate a 120-poll LS340 outage during backoff: WARN LS340 (3) must
    appear ONCE (not 118 times), and recovery must appear ONCE on return."""
    rel = CCR_K[0]
    mod = _load(rel)

    now = [1000.0]

    class _Clock:
        def time(self):
            return now[0]

        monotonic = time

        def sleep(self, s):
            now[0] += s

    class _Dev:
        def __init__(self, replies, fail_fn=None):
            self.replies = dict(replies)
            self.fail_fn = fail_fn
            self.timeout = 2000

        def clear(self):
            if self.fail_fn and self.fail_fn("clear"):
                raise TimeoutError("VI_ERROR_TMO")

        def write(self, cmd):
            if self.fail_fn and self.fail_fn(cmd):
                raise TimeoutError("VI_ERROR_TMO")

        def query(self, cmd):
            if self.fail_fn and self.fail_fn(cmd):
                raise TimeoutError("VI_ERROR_TMO")
            return self.replies.get(cmd, "0")

        def close(self):
            pass

    polls = [0]
    ls340_dead = [False]

    def ls340_fail(cmd):
        return ls340_dead[0]

    def ls350_fail(cmd):
        if cmd == "KRDG? A":
            polls[0] += 1
            if polls[0] == 3:
                ls340_dead[0] = True
            elif polls[0] == 125:
                ls340_dead[0] = False
                now[0] += 400.0  # advance past max 300 s backoff so recovery fires
            elif polls[0] >= 132:
                g.stop_event.set()
        return False

    ls350_dev = _Dev(
        {"*IDN?": S.LS350_IDN, "KRDG? A": "50.0", "RDGST? A": "0",
         "INTYPE? A": "3,1,0,0,1,1", "RANGE? 1": "0", "RANGE? 2": "0",
         "OUTMODE? 3": "0,1,0", "OUTMODE? 4": "0,1,0"},
        fail_fn=ls350_fail,
    )
    ls340_dev = _Dev(
        {"*IDN?": S.LS340_IDN, "KRDG? A": "45.0", "KRDG? B": "46.0",
         "RDGST? A": "0", "RDGST? B": "0"},
        fail_fn=ls340_fail,
    )
    k6221_dev = _Dev(
        {"*IDN?": "KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,A01",
         "SOUR:DELT:NVPR?": "1", "SOUR:DELT:ARM?": "1",
         "SENSe:DATA:FRESh?": "+1.0E-03,+1.0E+00",
         "SYST:ERR?": '0,"No error"', "OUTP?": "0"}
    )
    # Track armed state for K6221 setup & shutdown
    armed = [False]
    orig_write = k6221_dev.write
    orig_query = k6221_dev.query

    def k_write(cmd):
        orig_write(cmd)
        if cmd == "SOUR:DELT:ARM":
            armed[0] = True
        elif cmd == "SOUR:SWE:ABOR":
            armed[0] = False

    def k_query(cmd):
        if cmd == "SOUR:DELT:ARM?":
            return "1" if armed[0] else "0"
        return orig_query(cmd)

    k6221_dev.write = k_write
    k6221_dev.query = k_query

    class _RM:
        def open_resource(self, addr):
            return {"GPIB0::12::INSTR": ls350_dev,
                    "GPIB0::19::INSTR": ls340_dev,
                    "GPIB0::13::INSTR": k6221_dev}[addr]

    monkeypatch.setattr(mod, "time", _Clock())
    monkeypatch.setattr(mod, "_pyvisa", types.SimpleNamespace(ResourceManager=lambda: _RM()))
    monkeypatch.setattr(mod, "set_keep_awake", lambda _on: None)

    g = object.__new__(_gui_cls(mod))
    g.stop_event, g.worker_done = threading.Event(), threading.Event()
    g.data_queue = queue.Queue()
    g._heater_problems = []

    cfg = {
        "sample": "S", "current": 1e-6, "compliance": 10.0, "delay": 1.0,
        "window_s": 30.0, "stop_temp": None, "input": "A",
        "k_visa": "GPIB0::13::INSTR", "ls350_visa": "GPIB0::12::INSTR",
        "ls340_visa": "GPIB0::19::INSTR", "label_a": "A", "label_b": "B",
        "guard": mod.GUARD_MODES[0], "filepath": str(tmp_path / "run.csv"),
        "passive_mode": mod.PASSIVE_MODES[0], "check_filters": False,
    }
    g._run_worker(cfg)

    logs = []
    while not g.data_queue.empty():
        kind, payload = g.data_queue.get_nowait()
        if kind == "log":
            logs.append(payload)

    assert sum("WARN LS340 (1):" in m for m in logs) == 1, logs
    assert sum("WARN LS340 (3):" in m for m in logs) == 1, logs
    assert sum("LS340 communications recovered." in m for m in logs) == 1, logs


def test_lcr_note_ls340_does_not_flood_or_falsely_recover():
    mod = _load(KS[0])
    g = object.__new__(_gui_cls(mod))
    logs = []
    g._put = lambda kind, msg: logs.append(msg) if kind == "log" else None
    state = {}

    ls340 = types.SimpleNamespace(
        is_requested=True, consecutive_errors=1, last_error="TMO",
        dropout=True, pop_events=lambda: [],
    )
    g._note_ls340(ls340, state)
    ls340.consecutive_errors = 3
    for _ in range(50):
        g._note_ls340(ls340, state)
    # Reopen resets consecutive_errors=0 while dropout is still True -> no false recovery
    ls340.consecutive_errors = 0
    g._note_ls340(ls340, state)
    assert "LS340 communications recovered." not in logs
    # Actual good read clears dropout -> recovery logged once
    ls340.dropout = False
    g._note_ls340(ls340, state)
    g._note_ls340(ls340, state)

    assert logs == [
        "WARN LS340 (1): TMO",
        "WARN LS340 (3): TMO",
        "LS340 communications recovered.",
    ]


# ------------------------------------ 2. Stop button & startup cancellation

def test_stop_button_ignores_repeat_clicks_and_shows_stopping():
    mod = _load(CCR_K[0])
    g = object.__new__(_gui_cls(mod))
    g.is_running = True
    g.stop_event = threading.Event()
    g._ui_ready = True
    logs = []
    g.log = logs.append
    g._passive_word = lambda _kind: "Cooling"
    status_cfg = {}
    g.lbl_status = types.SimpleNamespace(config=lambda **kw: status_cfg.update(kw))
    refreshed = []
    g._refresh_states = lambda: refreshed.append(True)

    for _ in range(5):
        g.stop_measurement()

    assert len(logs) == 1 and "Stopping" in logs[0]
    assert status_cfg.get("text") == "STOPPING..."
    assert len(refreshed) == 1


def test_setup_keithley_delta_uses_bounded_arm_timeout_and_honors_stop_event(monkeypatch):
    mod = _load(CCR_K[0])
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    timeouts_seen = []

    class _K6221:
        timeout = 25000

        def write(self, _cmd):
            pass

        def query(self, cmd):
            if cmd == "SOUR:DELT:NVPR?":
                return "1"
            if cmd == "SOUR:DELT:ARM?":
                timeouts_seen.append(self.timeout)
                return "0" if len(timeouts_seen) == 1 else "1"
            if cmd == "SYST:ERR?":
                return '0,"No error"'
            return "0"

        def clear(self):
            pass

    k = _K6221()
    mod.setup_keithley_delta(k, 1e-6, 10.0, log_fn=lambda _m: None)
    assert timeouts_seen[-1] == mod.K6221_ARM_TIMEOUT_MS == 5000
    assert k.timeout == 25000

    # Stop event set before setup aborts before INIT:IMM
    writes = []

    class _K6221Stop(_K6221):
        def write(self, cmd):
            writes.append(cmd)

    ev = threading.Event()
    ev.set()
    mod.setup_keithley_delta(_K6221Stop(), 1e-6, 10.0, log_fn=lambda _m: None, stop_event=ev)
    assert "SOUR:DELT:ARM" not in writes and "INIT:IMM" not in writes


# ---------------------- 3. Analog Monitor Out, dedupe & guard error logging

@pytest.mark.parametrize("rel", PASSIVE_CCR, ids=lambda r: os.path.basename(r))
def test_analog_outputs_distinguish_monitor_out_and_dedupe_guard(rel):
    mod = _load(rel)

    # Mode 4 = Monitor Out (non-heating); modes 1, 2, 3, 5 = active control/supply
    ls = mod.LS350Control(resource_manager=None, sleep_fn=lambda _s: None)
    modes = {3: {"mode": 4, "input": 1, "powerup": 0}, 4: {"mode": 0, "input": 1, "powerup": 0}}
    ls.get_output_mode = lambda out: modes[out]
    assert ls.check_analog_outputs_active() == []
    assert ls.check_analog_monitor_outputs() == [3]

    modes[3] = {"mode": 1, "input": 1, "powerup": 0}
    modes[4] = {"mode": 5, "input": 1, "powerup": 0}
    assert ls.check_analog_outputs_active() == [3, 4]
    assert ls.check_analog_monitor_outputs() == []

    # Edge-triggered analog warnings & guard errors
    g = object.__new__(_gui_cls(mod))
    logs = []
    if rel in LK:
        g.log = logs.append
    elif rel in KS + NV:
        g._put = lambda kind, msg: logs.append(msg) if kind == "log" else None
    else:
        g.data_queue = queue.Queue()

    def drain():
        if hasattr(g, "data_queue"):
            while not g.data_queue.empty():
                kind, msg = g.data_queue.get_nowait()
                if kind == "log":
                    logs.append(msg)
        out = list(logs)
        logs.clear()
        return out

    # Same active analog set on repeated checks -> logged once on start, silent on repeats
    assert g._guard_lines(["WARN LS350 analog out [3, 4] active"], [3, 4], at_start=True) == [
        "WARN LS350 analog out [3, 4] active"
    ]
    assert g._guard_lines(["WARN LS350 analog out [3, 4] active"], [3, 4], at_start=False) == []
    assert g._guard_lines(["WARN LS350 analog out [3, 4] active"], [3, 4], at_start=False) == []
    # When cleared, reports cleared once
    cleared = g._guard_lines([], [], at_start=False)
    assert len(cleared) == 1 and "none reported active" in cleared[0]
    assert g._guard_lines([], [], at_start=False) == []

    # Guard errors logged once on failure and once on recovery
    g._guard_error = ""
    g._note_guard_error(TimeoutError("tmo"))
    g._note_guard_error(TimeoutError("tmo"))
    g._note_guard_error(None)
    g._note_guard_error(None)
    err_logs = drain()
    assert len(err_logs) == 2
    assert "heater guard check failed" in err_logs[0]
    assert "Heater guard check works again." in err_logs[1]


# ----------- 4. K2182 clear-retry, 2 s cleanup, 3-miss tolerance & no *RST

@pytest.mark.parametrize("rel", NON_CCR_K2400_2182_RT, ids=lambda r: os.path.basename(r))
def test_k2182_connect_retry_fast_cleanup_and_3_miss_tolerance(rel, monkeypatch):
    mod = _load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    # open_visa_checked: first *IDN? times out -> clear() -> second *IDN? succeeds
    calls = []

    class _FlakyIDN:
        timeout = None

        def query(self, cmd):
            calls.append(("q", cmd, self.timeout))
            if len([c for c in calls if c[0] == "q"]) == 1:
                raise TimeoutError("VI_ERROR_TMO")
            return S.K2182_IDN

        def clear(self):
            calls.append(("clear", "", self.timeout))

        def close(self):
            calls.append(("close", "", self.timeout))

    flaky = _FlakyIDN()
    rm = types.SimpleNamespace(open_resource=lambda _a: flaky)
    dev, idn = mod.open_visa_checked(rm, "GPIB0::7::INSTR", mod.validate_k2182_idn, 15000)
    assert dev is flaky and "2182" in idn
    assert flaky.timeout == 15000
    assert calls[0][2] == 5000 and calls[1][0] == "clear"

    # Cleanup lowers timeout to 2000 BEFORE clear() and :ABOR, restores 15000 in finally
    be = mod.VT_Backend() if hasattr(mod, "VT_Backend") else mod.VT_Backend_Passive()
    timeouts = []

    class _Dead2182:
        timeout = 15000

        def write(self, cmd):
            if cmd == ":ABOR":
                timeouts.append(("abor", self.timeout))

        def clear(self):
            timeouts.append(("clear", self.timeout))

        def query_ascii_values(self, _cmd):
            raise TimeoutError("VI_ERROR_TMO")

        def query(self, cmd):
            if cmd == ":SYST:ERR?":
                timeouts.append(("err", self.timeout))
                return '0,"No error"'
            return "0"

    be.k2182 = _Dead2182()
    with pytest.raises(mod.K2182ReadError):
        be.read_k2182()
    assert timeouts == [("clear", 2000), ("abor", 2000), ("err", 2000)]
    assert be.k2182.timeout == 15000

    # GUI _measure() tolerates 2 misses (returning NaN voltage) and raises on 3rd
    g = object.__new__(_gui_cls(mod))
    logs = []
    g.log = logs.append
    g._k2182_misses = 0
    calls_m = [0]

    def fake_get_measurement(*_args, voltage=None):
        if voltage is not None:
            return (300.0, voltage)
        calls_m[0] += 1
        if calls_m[0] in (1, 2):
            raise mod.K2182ReadError("glitch")
        if calls_m[0] == 3:
            return (300.0, 1.23e-4)
        raise mod.K2182ReadError("persistent")

    g.backend = types.SimpleNamespace(get_measurement=fake_get_measurement)

    t1, v1 = g._measure()
    t2, v2 = g._measure()
    assert t1 == 300.0 and math.isnan(v1)
    assert t2 == 300.0 and math.isnan(v2)
    assert g._k2182_misses == 2
    # Good read resets consecutive miss count
    t3, v3 = g._measure()
    assert t3 == 300.0 and math.isclose(v3, 1.23e-4) and g._k2182_misses == 0
    # Three consecutive misses raise K2182ReadError
    g._measure()
    g._measure()
    with pytest.raises(mod.K2182ReadError):
        g._measure()
    assert g._k2182_misses == 3


@pytest.mark.parametrize("rel", NO_LS350_RST_MODULES, ids=lambda r: os.path.basename(r))
def test_no_rst_sent_to_live_lakeshore_350(rel):
    text = open(os.path.join(REPO_ROOT, rel), encoding="utf-8").read()
    assert "lakeshore.write('*RST')" not in text
    assert 'lakeshore.write("*RST")' not in text


# ------------------ 5. Neon Reviewer 1 & 2 verification regression tests

@pytest.mark.parametrize("rel", NV, ids=lambda r: os.path.basename(r))
def test_alpha_an_close_never_returns_empty_when_acv_zero_fails_after_clear(rel):
    mod = _load(rel)
    a = object.__new__(mod.AnalyzerPanel.ADAPTER)
    a.params = {"lcr_visa": "GPIB0::10::INSTR"}
    a.backend = object.__new__(mod.AlphaAN_Backend)
    a.backend._task_may_be_running = False
    a.backend._alpha_rebooting = False

    class _ClearWorksAcvFails:
        timeout = 60000
        closed = False

        def clear(self):
            pass

        def query(self, cmd):
            raise TimeoutError(f"TMO on {cmd}")

        def close(self):
            self.closed = True

    inst = _ClearWorksAcvFails()
    a.backend.instrument = inst
    probs = a.close()
    assert probs and "ACV=0" in probs[0]
    assert a.bus_dead is False          # clear() worked -> do not trigger IFC
    assert inst.closed is True and a.backend.instrument is None


@pytest.mark.parametrize("rel", CCR_K[6:8], ids=lambda r: os.path.basename(r))
def test_k6221_k2182_ccr_read_cleanup_and_connect_retry(rel, monkeypatch):
    mod = _load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    timeouts = []

    class _Dead2182:
        timeout = 15000

        def write(self, cmd):
            if cmd == ":ABOR":
                timeouts.append(("abor", self.timeout))
                raise TimeoutError("abor tmo")

        def clear(self):
            timeouts.append(("clear", self.timeout))
            raise TimeoutError("clear tmo")

        def query_ascii_values(self, _cmd):
            raise TimeoutError("read tmo")

        def query(self, cmd):
            timeouts.append(("query", cmd, self.timeout))
            return '0,"No error"'

    d = _Dead2182()
    with pytest.raises(RuntimeError, match="read tmo"):
        mod.read_k2182_voltage(d)
    # Timeout lowered to 2000 BEFORE clear(), drops to 1000 after clear() fails,
    # and :SYST:ERR? is skipped when :ABOR fails; original 15000 restored in finally.
    assert timeouts == [("clear", 2000), ("abor", 1000)]
    assert d.timeout == 15000

    # connect_k2182 retries once after clear() on silent *IDN?, never on wrong IDN
    calls = []

    class _Flaky2182:
        timeout = None

        def query(self, cmd):
            calls.append(("q", cmd, self.timeout))
            if len([c for c in calls if c[0] == "q"]) == 1:
                raise TimeoutError("tmo")
            return S.K2182_IDN

        def clear(self):
            calls.append(("clear", "", self.timeout))

        def close(self):
            calls.append(("close", "", self.timeout))

    flaky = _Flaky2182()
    rm = types.SimpleNamespace(open_resource=lambda _a: flaky)
    dev, idn = mod.connect_k2182(rm, "GPIB0::7::INSTR")
    assert dev is flaky and "2182" in idn and flaky.timeout == 15000
    assert calls[0][2] == 5000 and calls[1][0] == "clear"


@pytest.mark.parametrize("rel", CCR_K[8:10], ids=lambda r: os.path.basename(r))
def test_k6517b_setup_honors_stop_event_without_energizing_hv(rel):
    mod = _load(rel)
    writes = []
    ev = threading.Event()

    class _K6517B:
        def write(self, cmd):
            writes.append(cmd)
            if cmd == ":SYST:ZCH ON":
                ev.set()

        def query(self, _cmd):
            return '0,"No error"'

    sourced = mod.setup_keithley_6517b(_K6517B(), 100.0, stop_event=ev)
    assert sourced is False
    assert "OUTP ON" not in writes
    assert not any(w.startswith(":SOUR:VOLT:LEV") for w in writes)


@pytest.mark.parametrize(
    "rel,check_stab_order",
    [
        (K + "k2400_2182/RT_K2400_K2182_T_Control_GUI.py", True),
        (K + "k2400/RT_K2400_L350_T_Control_GUI.py", True),
        (K + "delta_mode/Delta_RT_K6221_K2182_L350_T_Control_GUI.py", True),
        (K + "k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py", False),
    ],
    ids=lambda x: os.path.basename(x) if isinstance(x, str) else str(x),
)
def test_active_ls350_modules_zero_mout1_and_set_setpoint_before_range_high(rel, check_stab_order):
    text = open(os.path.join(REPO_ROOT, rel), encoding="utf-8").read()
    assert "lakeshore.write('RANGE 1,0')" in text
    assert "lakeshore.write('RAMP 1,0,0')" in text
    assert "lakeshore.write('MOUT 1,0')" in text
    if check_stab_order:
        start = text.index("def _stabilization_loop")
        stab = text[start:text.index("\n    def ", start)]
        sp_idx = stab.index("self.backend.set_setpoint(1,")
        rng_idx = stab.index("self.backend.set_heater_range(1, 'high')")
        assert sp_idx < rng_idx, f"{rel}: set_setpoint must precede set_heater_range(1, 'high')"


def test_open_visa_checked_wrong_instrument_never_calls_clear(monkeypatch):
    mod = _load(K + "k2400_2182/IV_K2400_K2182_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    cleared = []
    closed = []

    class _WrongInst:
        timeout = None

        def query(self, _cmd):
            return S.LS350_IDN

        def clear(self):
            cleared.append(True)

        def close(self):
            closed.append(True)

    rm = types.SimpleNamespace(open_resource=lambda _a: _WrongInst())
    with pytest.raises(RuntimeError, match="Keithley 2182/2182A"):
        mod.open_visa_checked(rm, "GPIB0::12::INSTR", mod.validate_k2182_idn, 15000)
    assert cleared == [] and closed == [True]

