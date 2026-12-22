"""Regression tests for Group 5 Audit Fixes: Lake Shore 340/350 & Cryo-Con 34.

Covers verified audit findings:
  - H6-01 & H6-02: T_Control_L350_Simple_Instrument_Control.py (no *RST, no
    hardcoded HTRSET, MODEL350 *IDN?, NaN rejection / bounded abort, safety
    cutoff + timeout in stabilization, verified RANGE 1,0 before RAMP 1,0,0,
    hidden tk.Tk() destroyed)
  - H6-03: T_Control_L340/L350_Step_GUI_advanced.py (math.isfinite guards on
    check_overtemp, soft max_temp, clamp_rate, _validate_and_get_params,
    bounded consecutive invalid/non-finite abort)
  - H6-04: All 4 Step GUIs (RANGE 0 / RANGE 1,0 first with retry + RANGE?
    verify before RAMP 1,0,0, real bool return); RangeControl & CCR
    _on_closing blocking warning when heater-off unconfirmed; T_Sensing_CCR
    Enforce mode RANGE? readback verification
  - H6-06: Worker-join / VISA close races (Sensing, Step, Step_advanced,
    Diagnostics_CC34, CryoconSelfTestWindow, guarded atexit)
  - H6-07, H6-08, N-B-NEW-02: Live update validation + max_temp cutoff +
    no false-success dialog on worker fatal exception in L350/L340 Step GUIs;
    MODEL350 *IDN? verification & RDGST?/HTRST? in L350 Step/Direct/Sensing
  - H6-09: bad readings never stop the RangeControl GUIs
  - H6-10: CryoconWriteGate.is_allowed rejects ';', '\\n', '\\r' chaining
  - H6-11: CSV OSError catch + os.fsync + encoding='utf-8' + finally reschedule
  - H6-12: set_zone / set_input_curve bounds & isfinite, int() ValueError catch,
    positive finite delay check in T_Sensing_{L350,CC34}
  - H6-13: Stop polling BEFORE askyesno in DirectControl _on_closing
  - H6-14: Close VISA handle on *IDN? error, no unattended modal dialogs,
    sample_name sanitization, time.monotonic() in T_Sensing_CC34
"""

import os
import queue
import sys
import threading
import time
from unittest.mock import MagicMock

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pica.lakeshore.Instrument_Control import T_Control_L350_Simple_Instrument_Control as simple350
from pica.lakeshore import T_Control_L350_Step_GUI as l350_step
from pica.lakeshore import T_Control_L340_Step_GUI as l340_step
from pica.lakeshore import T_Control_L350_Step_GUI_advanced as l350_adv
from pica.lakeshore import T_Control_L340_Step_GUI_advanced as l340_adv
from pica.lakeshore import T_Control_L350_RangeControl_GUI as l350_rc
from pica.lakeshore import T_Control_L340_RangeControl_GUI as l340_rc
from pica.lakeshore import T_Control_L350_L340_CCR_GUI as ccr_ctrl
from pica.lakeshore import T_Sensing_CCR_GUI as ccr_sens
from pica.lakeshore import T_Control_L350_DirectControl_GUI as l350_dc
from pica.lakeshore import T_Control_L340_DirectControl_GUI as l340_dc
from pica.lakeshore import T_Sensing_L350_GUI as l350_sens
from pica.lakeshore import T_Sensing_L340_GUI as l340_sens
from pica.cryocon import T_Sensing_CC34_GUI as cc34_sens
from pica.cryocon import Diagnostics_CC34_GUI as cc34_diag
from pica.cryocon import T_Control_CC34_DirectControl_GUI as cc34_dc


class FakeVar:
    def __init__(self, val):
        self._val = val

    def get(self):
        return self._val

    def set(self, val):
        self._val = val


class FakeVisa:
    def __init__(self, idn="LSCI,MODEL350,123,1.0", responses=None, fail_write=None, fail_query=None):
        self.idn = idn
        self.responses = dict(responses or {})
        self.fail_write = fail_write
        self.fail_query = fail_query
        self.writes = []
        self.queries = []
        self.clears = 0
        self.closed = False
        self.range_val = 5
        self.timeout = 10000

    def write(self, cmd):
        self.writes.append(cmd)
        if self.fail_write and self.fail_write(cmd):
            raise OSError(f"write failed: {cmd}")
        if cmd.startswith("RANGE "):
            tail = cmd.split(" ", 1)[1]
            self.range_val = int(tail.split(",")[-1])

    def query(self, cmd):
        self.queries.append(cmd)
        if self.fail_query and self.fail_query(cmd):
            raise OSError(f"query failed: {cmd}")
        if cmd == "*IDN?":
            return self.idn
        if cmd in self.responses:
            val = self.responses[cmd]
            return val() if callable(val) else val
        if cmd.startswith("RANGE?"):
            return str(self.range_val)
        return "0"

    def clear(self):
        self.clears += 1

    def close(self):
        self.closed = True


class FakeRM:
    def __init__(self, inst):
        self.inst = inst

    def open_resource(self, _addr):
        return self.inst


# ===========================================================================
# 1. H6-01 & H6-02: T_Control_L350_Simple_Instrument_Control.py
# ===========================================================================

def test_h6_01_simple350_idn_check_no_rst_and_verified_close(monkeypatch):
    monkeypatch.setattr(simple350.time, "sleep", lambda _s: None)

    # Rejects non-Model350 and closes handle
    wrong = FakeVisa(idn="LSCI,MODEL340,999,1.0")
    with pytest.raises(ConnectionError, match="Model 350"):
        simple350.Lakeshore350("GPIB0::19::INSTR", resource_manager=FakeRM(wrong))
    assert wrong.closed

    # Closes handle if *IDN? raises
    err_dev = FakeVisa(fail_query=lambda c: c == "*IDN?")
    with pytest.raises(OSError):
        simple350.Lakeshore350("GPIB0::12::INSTR", resource_manager=FakeRM(err_dev))
    assert err_dev.closed

    # Valid Model 350: reset_and_clear sends *CLS only (never *RST)
    dev = FakeVisa(idn="LSCI,MODEL350,123,1.0")
    ctl = simple350.Lakeshore350("GPIB0::12::INSTR", resource_manager=FakeRM(dev))
    ctl.reset_and_clear()
    assert dev.writes == ["*CLS"]
    assert "*RST" not in dev.writes

    # close(): RANGE 1,0 first, verified via RANGE? 1, then RAMP 1,0,0
    dev.writes.clear()
    dev.queries.clear()
    assert ctl.close() is True
    assert dev.writes == ["RANGE 1,0", "RAMP 1,0,0"]
    assert "RANGE? 1" in dev.queries
    assert dev.closed

    # Verify _initialize_instrument_and_plot does not send hardcoded HTRSET
    src = open(simple350.__file__, encoding="utf-8").read()
    init_body = src.split("def _initialize_instrument_and_plot", 1)[1].split("\ndef ", 1)[0]
    assert "setup_heater" not in init_body
    assert "HTRSET" not in init_body or "Do NOT overwrite" in init_body


def test_h6_02_simple350_nan_never_stops_cutoff_and_timeout_do(monkeypatch, tmp_path):
    monkeypatch.setattr(simple350.time, "sleep", lambda _s: None)

    class _Done(Exception):
        """Ends the endless loop from the test side."""

    def _temps(n_nan, then):
        seq = [float("nan")] * n_nan + [then]

        def _get(_sensor):
            value = seq.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        return _get

    # NaN never aborts _stabilize_temperature; a good reading then finishes it
    dev = FakeVisa(responses={"KRDG? A": "nan"})
    ctl = simple350.Lakeshore350("GPIB0::12::INSTR", resource_manager=FakeRM(dev))
    ctl.get_temperature = _temps(50, 300.0)
    simple350._stabilize_temperature(ctl, 300.0, safety_cutoff=330.0)
    assert dev.range_val != 0

    # Safety cutoff triggers in _stabilize_temperature
    dev2 = FakeVisa(responses={"KRDG? A": "335.0"})
    ctl2 = simple350.Lakeshore350("GPIB0::12::INSTR", resource_manager=FakeRM(dev2))
    with pytest.raises(RuntimeError, match="SAFETY CUTOFF"):
        simple350._stabilize_temperature(ctl2, 300.0, safety_cutoff=330.0)
    assert dev2.range_val == 0

    # Timeout triggers in _stabilize_temperature
    dev3 = FakeVisa(responses={"KRDG? A": "250.0"})
    ctl3 = simple350.Lakeshore350("GPIB0::12::INSTR", resource_manager=FakeRM(dev3))
    with pytest.raises(TimeoutError, match="timed out"):
        simple350._stabilize_temperature(ctl3, 300.0, safety_cutoff=330.0, timeout_s=-1.0)
    assert dev3.range_val == 0

    # NaN never ends _run_experiment_loop either
    dev4 = FakeVisa(responses={"KRDG? A": "nan", "HTR? 1": "50.0"})
    ctl4 = simple350.Lakeshore350("GPIB0::12::INSTR", resource_manager=FakeRM(dev4))
    ctl4.get_temperature = _temps(50, _Done())
    with pytest.raises(_Done):
        simple350._run_experiment_loop(
            ctl4, time.time(), str(tmp_path / "out.csv"), 330.0, 320.0,
            MagicMock(), MagicMock(), MagicMock(), [], [], 300.0, time.time(),
        )
    assert "RANGE 1,0" not in dev4.writes


def test_h6_14_simple350_destroys_hidden_tk(monkeypatch):
    fake_root = MagicMock()
    monkeypatch.setattr(simple350.tk, "Tk", lambda: fake_root)
    monkeypatch.setattr(simple350.filedialog, "asksaveasfilename", lambda **_k: "")
    assert simple350._get_filename_from_user() is None
    fake_root.destroy.assert_called_once()


# ===========================================================================
# 2. H6-03: NaN & invalid-reading guards in Advanced Step GUIs
# ===========================================================================

@pytest.mark.parametrize("mod,is_340", [(l350_adv, False), (l340_adv, True)])
def test_h6_03_advanced_nan_guards_and_bad_readings_never_stop(mod, is_340, monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    be = object.__new__(mod.Lakeshore_Backend)
    dev = FakeVisa(idn="LSCI,MODEL340,1,1" if is_340 else "LSCI,MODEL350,1,1")
    be.lakeshore = dev

    # check_overtemp rejects NaN and Inf and kills heater
    for bad in (float("nan"), float("inf"), 340.0):
        dev.range_val = 5
        assert be.check_overtemp(bad) is True
        assert dev.range_val == 0

    # parse_ramp_table rejects NaN/Inf
    for bad_tbl in ("77:nan, else:5", "nan:0.3, else:5", "77:0.3, else:inf"):
        with pytest.raises(ValueError):
            mod.parse_ramp_table(bad_tbl)

    # clamp_rate (L340) rejects NaN/Inf/<=0
    if is_340:
        for bad_rate in (float("nan"), float("inf"), 0.0, -1.0):
            with pytest.raises(ValueError):
                mod.Lakeshore_Backend.clamp_rate(bad_rate)

    # _validate_and_get_params rejects NaN
    gui = object.__new__(mod.TempControlAdvancedGUI)
    gui.entries = {
        k: {"entry": FakeVar("1.0")}
        for k in ("tol", "soak", "drift", "delay", "app_band", "app_rate",
                  "stab_timeout", "step_factor", "first_factor",
                  "min_rate", "max_rate", "rate", "max_temp")
    }
    gui.entries["app_band"]["entry"] = FakeVar("5.0")
    gui.entries["max_temp"]["entry"] = FakeVar("nan")
    gui.heater_range_var = FakeVar("5 (Max)")
    gui.ls_cb = FakeVar("GPIB0::12::INSTR")
    gui.resource_labels = {"GPIB0::12::INSTR": "GPIB0::12::INSTR"}
    gui.input_var = FakeVar("A")
    gui.ramp_mode_var = FakeVar("fixed")
    gui.var_auto_pid = FakeVar(False)
    gui.approach_var = FakeVar("Two-stage (default)")
    gui.ramp_table_var = FakeVar("77:0.3, else:5")
    with pytest.raises(ValueError, match="finite"):
        gui._validate_and_get_params()

    # Repeated RDGST faults are skipped; the run and the heater go on
    gui.backend = be
    gui.gui_queue = queue.Queue()
    gui.params = {"input": "A", "max_temp": 330.0}
    gui.is_running = True
    gui._paused = False
    gui._phase = "PRE_RAMP"
    gui._current_rate = 2.0
    gui._last_htr_error = 0
    gui._consecutive_invalid = 0
    gui.start_time = time.time()
    gui.csv_writer = MagicMock()
    gui.data_file = MagicMock()

    dev.responses["KRDG? A"] = "100.0"
    dev.responses["SRDG? A"] = "1000.0"
    dev.responses["HTR?"] = "10.0"
    dev.responses["HTR? 1"] = "10.0"
    dev.responses["RDGST? A"] = "1"
    dev.responses["HTRST?"] = "0"
    dev.responses["HTRST? 1"] = "0"
    dev.range_val = 5

    for _ in range(50):
        assert gui._read_temp_point(200.0) is None
    assert gui.is_running is True
    assert dev.range_val == 5
    dev.responses["RDGST? A"] = "0"
    assert gui._read_temp_point(200.0) == 100.0
    assert gui._consecutive_invalid == 0


@pytest.mark.parametrize("mod", [l350_adv, l340_adv])
def test_advanced_step_waits_for_a_good_reading_until_stop(mod):
    """The start of a step waits as long as it takes; only Stop ends the wait."""
    gui = object.__new__(mod.TempControlAdvancedGUI)
    gui.params = {"delay": 0.0}
    gui.is_running = True
    gui._stop_event = threading.Event()
    polls = [0]

    def _bad(_target):
        polls[0] += 1
        if polls[0] == 50:
            gui._stop_event.set()

    gui._read_temp_point = _bad
    assert gui._ramp_and_stabilize(200.0, 1.0)[0] == "stopped"
    assert polls[0] == 50


# ===========================================================================
# 3. H6-04: Heater-off order, retry, verify, close warnings, CCR Enforce readback
# ===========================================================================

@pytest.mark.parametrize(
    "mod,is_340",
    [(l350_step, False), (l340_step, True), (l350_adv, False), (l340_adv, True)],
    ids=["l350_step", "l340_step", "l350_adv", "l340_adv"],
)
def test_h6_04_step_guis_stop_ramp_range_first_retry_verify_bool(mod, is_340, monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    off_cmd = "RANGE 0" if is_340 else "RANGE 1,0"
    qry_cmd = "RANGE?" if is_340 else "RANGE? 1"

    # Normal path: RANGE off BEFORE RAMP 1,0,0, verified via RANGE?, returns True
    dev = FakeVisa()
    be = object.__new__(mod.Lakeshore_Backend)
    be.lakeshore = dev
    assert be.stop_ramp() is True
    assert dev.writes == [off_cmd, "RAMP 1,0,0"]
    assert qry_cmd in dev.queries

    # Retry with device clear on transient first failure
    failed_once = {"n": 0}

    def fail_first(cmd):
        if cmd == off_cmd and failed_once["n"] == 0:
            failed_once["n"] += 1
            return True
        return False

    dev2 = FakeVisa(fail_write=fail_first)
    be.lakeshore = dev2
    assert be.stop_ramp() is True
    assert dev2.clears == 1
    assert dev2.writes == [off_cmd, off_cmd, "RAMP 1,0,0"]

    # Unconfirmed readback (still returns 5) -> returns False, still sends RAMP 1,0,0
    dev3 = FakeVisa(responses={qry_cmd: "5"})
    be.lakeshore = dev3
    assert be.stop_ramp() is False
    assert "RAMP 1,0,0" in dev3.writes


@pytest.mark.parametrize(
    "mod,cls_name",
    [
        (l350_rc, "TempControlGUI"),
        (l340_rc, "TempControlGUI"),
        (ccr_ctrl, "CCRTempControlGUI"),
    ],
    ids=["l350_rc", "l340_rc", "ccr_ctrl"],
)
def test_h6_04_rangecontrol_and_ccr_on_closing_warns_when_heater_unconfirmed(mod, cls_name, monkeypatch):
    gui = object.__new__(getattr(mod, cls_name))
    gui.is_running = True
    gui._cancel_poll = MagicMock()
    gui._schedule_poll = MagicMock()
    gui.root = MagicMock()
    gui.backend = MagicMock()
    gui.ls350 = MagicMock()
    gui.ls340 = MagicMock()
    gui.stop_ramp = MagicMock(return_value=False)
    gui._ask = MagicMock(return_value=True)

    prompts = []
    # First askyesno confirms exit, second askyesno ("HEATER OFF NOT CONFIRMED") says No (stay open)
    answers = iter([True, False] if mod is not ccr_ctrl else [False])

    def fake_askyesno(title, msg, **_k):
        prompts.append(title)
        return next(answers)

    monkeypatch.setattr(mod.messagebox, "askyesno", fake_askyesno)
    gui._on_closing()
    assert any("HEATER OFF NOT CONFIRMED" in t for t in prompts), prompts
    gui.root.destroy.assert_not_called()


def test_h6_04_rangecontrol_stop_ramp_verify_and_retry(monkeypatch):
    monkeypatch.setattr(l350_rc.time, "sleep", lambda _s: None)
    monkeypatch.setattr(l340_rc.time, "sleep", lambda _s: None)

    # L350 verify=True detects RANGE? 1 != 0
    dev350 = FakeVisa(responses={"RANGE? 1": "4"})
    b350 = object.__new__(l350_rc.Lakeshore350_Backend)
    b350.lakeshore = dev350
    probs = b350.stop_ramp((1,), verify=True)
    assert probs and "RANGE 1,0 failed" in probs[0]
    assert dev350.clears == 1

    # L340 verify=True detects RANGE? != 0
    dev340 = FakeVisa(responses={"RANGE?": "3"})
    b340 = object.__new__(l340_rc.Lakeshore340_Backend)
    b340.lakeshore = dev340
    probs340 = b340.stop_ramp(verify=True)
    assert probs340 and "RANGE 0 failed" in probs340[0]
    assert dev340.clears == 1


def test_h6_04_ccr_sensing_enforce_verifies_range_readback():
    gui = object.__new__(ccr_sens.CCRTempMonitorGUI)
    gui.guard_var = FakeVar("Enforce (force OFF)")
    gui.ls350 = MagicMock()
    # Out1 stays stuck at R4 even after set_heater_range(1, 0)
    gui.ls350.get_heater_range.side_effect = [4, 0, 4]
    gui.ls350.check_analog_outputs_active.return_value = []
    gui.ls340 = MagicMock(is_connected=False)
    gui._update_heater_indicator = MagicMock()
    gui._note_monitor_outputs = MagicMock()
    gui._guard_lines = MagicMock(return_value=[])
    gui._beep = MagicMock()
    gui.log = MagicMock()

    notes = gui._check_heater_guard(at_start=False)
    assert "STILL ON (R4)" in notes
    gui._update_heater_indicator.assert_called_once_with(4, 0)


# ===========================================================================
# 4. H6-07, H6-08, N-B-NEW-02: Step GUIs live updates, max_temp, IDN, no false success
# ===========================================================================

@pytest.mark.parametrize("mod,is_340", [(l350_step, False), (l340_step, True)])
def test_h6_08_and_nb_new_02_step_live_validation_and_no_false_success(mod, is_340, monkeypatch):
    gui = object.__new__(mod.TempControlGUI)
    # Invalid live updates must raise ValueError
    for bad in (
        {"delay": 0.0},
        {"delay": -1.0},
        {"delay": float("nan")},
        {"dwell": -5.0},
        {"tol": 0.0},
        {"rate": 500.0},
        {"rate": float("nan")},
        {"max_temp": float("nan")},
    ):
        with pytest.raises(ValueError):
            gui._validate_live_updates(bad)

    # Fatal worker exception must NEVER emit sequence_complete (N-B-NEW-02)
    gui.gui_queue = queue.Queue()
    gui.setpoint_lock = threading.Lock()
    gui.setpoint_floats = [300.0]
    gui.current_step_index = 0
    gui.params = {"ls_visa": "GPIB0::12::INSTR", "input": "A", "delay": 0.01,
                  "dwell": 1.0, "tol": 0.5, "rate": 1.0, "heater_range": "5", "max_temp": 340.0}
    gui.is_running = True
    gui.backend = MagicMock()
    gui.backend.connect.side_effect = RuntimeError("hardware failure")
    gui.backend.shutdown.return_value = True
    gui.data_file = None

    gui._hardware_worker_loop()

    msgs = []
    while not gui.gui_queue.empty():
        msgs.append(gui.gui_queue.get_nowait())
    types_sent = [m["type"] for m in msgs]
    assert "sequence_complete" not in types_sent
    assert "sequence_failed" in types_sent
    assert "worker_done" in types_sent


@pytest.mark.parametrize(
    "mod,cls_name",
    [
        (l350_step, "Lakeshore_Backend"),
        (l350_adv, "Lakeshore_Backend"),
        (l350_dc, "Lakeshore350Backend"),
    ],
    ids=["l350_step", "l350_adv", "l350_dc"],
)
def test_h6_07_l350_modules_reject_wrong_idn_and_close_handle(mod, cls_name):
    be = object.__new__(getattr(mod, cls_name))
    wrong = FakeVisa(idn="LSCI,MODEL340,123,1.0")
    be.lakeshore = None
    be.rm = FakeRM(wrong)
    with pytest.raises(RuntimeError, match="Model 350"):
        be.connect("GPIB0::19::INSTR")
    assert wrong.closed
    assert be.lakeshore is None


def test_h6_07_l350_sensing_rejects_wrong_idn_and_closes():
    wrong = FakeVisa(idn="LSCI,MODEL340,123,1.0")
    with pytest.raises(RuntimeError, match="Model 350"):
        l350_sens.Lakeshore350_Backend("GPIB0::19::INSTR", resource_manager=FakeRM(wrong))
    assert wrong.closed


# ===========================================================================
# 5. H6-09, H6-10, H6-12: RangeControl fault abort, WriteGate chaining, DirectControl/Sensing validation
# ===========================================================================

@pytest.mark.parametrize("mod,is_340", [(l350_rc, False), (l340_rc, True)])
def test_h6_09_rangecontrol_never_stops_on_bad_readings(mod, is_340):
    gui = object.__new__(mod.TempControlGUI)
    gui.params = {"input": "A", "max_temp": 340.0, "delay_s": 1.0, "setpoint": 300.0, "tol": 0.5, "dwell": 10.0}
    gui.run_outputs = (1,)
    gui.active_zone = 0
    gui.reached = False
    gui.start_time = time.time()
    gui.last_htr_error = {1: 0, 2: 0} if not is_340 else 0
    gui._consecutive_invalid = 0
    gui.lbl_current_temp = MagicMock()
    gui.present = {"Setpoint": MagicMock(), "Output 1": MagicMock(), "Output 2": MagicMock(),
                   "Heater": MagicMock(), "Zone": MagicMock()}
    gui._heater_text = MagicMock(return_value="0%")
    gui.log = MagicMock()
    gui._beep = MagicMock()
    gui._csv_row = MagicMock()
    gui._csv_note = MagicMock()
    gui._schedule_poll = MagicMock()
    gui.stop_ramp = MagicMock(return_value=True)
    gui.data_storage = {"time": [], "temperature": [], "setpoint": [], "heater": [], "heater1": [], "heater2": []}
    for attr in ("line_temp", "line_setp", "line_heater", "line_heater1", "line_heater2",
                 "ax_temp", "ax_heater", "canvas"):
        setattr(gui, attr, MagicMock())

    b = MagicMock()
    b.get_temperature.return_value = 0.0
    b.get_reading_status.return_value = "invalid reading"
    b.get_setpoint.return_value = 300.0
    b.get_heater_output.return_value = 0.0
    b.get_heater_range.return_value = 4
    b.get_heater_status.return_value = (0, "No error")
    b.get_status.return_value = (0.0, 0.0, 300.0, "invalid reading")
    gui.backend = b

    for _ in range(50):
        gui._monitoring_tick()
    gui.stop_ramp.assert_not_called()
    assert gui._schedule_poll.call_count == 50


def test_h6_10_cryocon_write_gate_rejects_command_chaining():
    gate = cc34_diag.CryoconWriteGate
    assert gate.is_allowed("STOP") is True
    assert gate.is_allowed("HEATER:RANGE MID") is True
    for malicious in (
        "STOP;*RST",
        "HEATER:RANGE LOW;SYSTEM:NVSAVE",
        "STOP\n*RST",
        "STOP\r*RST",
        "HEATER:PMANUAL 0;CONTROL",
    ):
        assert gate.is_allowed(malicious) is False, malicious


def test_h6_12_direct_control_and_sensing_validation(monkeypatch):
    # L350 DirectControl set_zone & set_input_curve bounds + isfinite
    b350 = object.__new__(l350_dc.Lakeshore350Backend)
    b350.lakeshore = FakeVisa()
    for bad_args in (
        (3, 1, 300, 10, 10, 0),            # output out of range
        (1, 11, 300, 10, 10, 0),           # zone out of range
        (1, 1, float("nan"), 10, 10, 0),   # NaN bound
        (1, 1, 300, 10, 10, 0, 150, 5),    # MOUT > 100
        (1, 1, 300, 10, 10, 0, 0, 6),      # range > 5
    ):
        with pytest.raises(ValueError):
            b350.set_zone(*bad_args)
    with pytest.raises(ValueError):
        b350.set_input_curve("A", 60)
    with pytest.raises(ValueError):
        b350.set_input_curve("Z", 1)

    # L340 DirectControl set_zone bounds + isfinite
    b340 = object.__new__(l340_dc.Lakeshore340Backend)
    b340.lakeshore = FakeVisa(idn="LSCI,MODEL340,1,1")
    with pytest.raises(ValueError):
        b340.set_zone(1, 1, float("nan"), 10, 10, 0)
    with pytest.raises(ValueError):
        b340.set_zone(1, 1, 300, 2000, 10, 0)

    # T_Sensing_{L350,CC34} reject negative / zero / NaN delay
    for mod in (l350_sens, cc34_sens):
        monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)
        g = object.__new__(mod.TempMonitorGUI)
        g.log = MagicMock()
        g.backend = None
        g.file_location_path = "/tmp"
        g.lakeshore_cb = FakeVar("GPIB0::12::INSTR")
        g.cryocon_cb = FakeVar("GPIB0::23::INSTR")
        g.channel_cb = FakeVar("A")
        for bad_delay in ("-1", "0", "nan", "inf"):
            g.entries = {"Sample Name": FakeVar("test"), "Delay": FakeVar(bad_delay)}
            g.start_measurement()
            assert g.backend is None


# ===========================================================================
# 6. H6-06, H6-11, H6-13, H6-14: Threading, CSV OSError, Close Polling, Hygiene
# ===========================================================================

def test_h6_06_diagnostics_and_selftest_join_worker_before_teardown():
    # Diagnostics_CC34_GUI._on_closing joins worker before closing link
    events = []
    release = threading.Event()

    def worker_fn():
        release.wait(timeout=1.0)
        events.append("worker_end")

    g = object.__new__(cc34_diag.DiagnosticsGUI)
    g.stop_event = threading.Event()
    g.after_id = None
    g.saved_timeout = None
    g.root = MagicMock()
    g.link = MagicMock()
    g.link.close.side_effect = lambda: events.append("link_close")
    g.worker = threading.Thread(target=worker_fn, daemon=True)
    g.worker.start()
    threading.Timer(0.05, release.set).start()
    g._on_closing()
    assert events == ["worker_end", "link_close"]

    # CryoconSelfTestWindow._close joins worker before resuming parent polling
    events2 = []
    release2 = threading.Event()

    def st_worker():
        release2.wait(timeout=1.0)
        events2.append("st_worker_end")

    w = object.__new__(cc34_dc.CryoconSelfTestWindow)
    w.stop_event = threading.Event()
    w.after_id = None
    w.saved_timeout = None
    w.win = MagicMock()
    w.parent = MagicMock()
    w._resume_parent_polling = lambda: events2.append("resume_poll")
    w.worker = threading.Thread(target=st_worker, daemon=True)
    w.worker.start()
    threading.Timer(0.05, release2.set).start()
    w._close()
    assert events2 == ["st_worker_end", "resume_poll"]


@pytest.mark.parametrize("mod", [l350_sens, l340_sens, cc34_sens], ids=["l350", "l340", "cc34"])
def test_h6_11_sensing_csv_oserror_keeps_queue_pump_alive(mod, monkeypatch):
    g = object.__new__(mod.TempMonitorGUI)
    g.is_running = True
    g.data_queue = queue.Queue()
    g.data_filepath = "/nonexistent_dir_xyz/file.dat"
    g.data_storage = {"time": [], "temperature": []}
    g.temp_label_var = FakeVar("")
    g.sub_status_var = FakeVar("")
    g.sensor_faults = 0
    g.logs = []
    g.log = g.logs.append
    g._refresh_plot = MagicMock()
    g.root = MagicMock()

    if mod is l340_sens:
        g.data_queue.put((1.0, 295.0, 10.0, 0))
    else:
        g.data_queue.put((1.0, 295.0))

    g._process_data_queue()
    assert any("CSV write failed" in m for m in g.logs), g.logs
    g.root.after.assert_called_once_with(200, g._process_data_queue)


@pytest.mark.parametrize("mod", [l350_dc, l340_dc], ids=["l350_dc", "l340_dc"])
def test_h6_13_direct_control_stops_polling_before_close_dialog(mod, monkeypatch):
    order = []
    g = object.__new__(mod.DirectControlGUI)
    g.is_connected = True
    g.polling_active = True
    g._stop_polling = lambda: (order.append("stop_poll"), setattr(g, "polling_active", False))
    g._start_polling = lambda: (order.append("start_poll"), setattr(g, "polling_active", True))
    g.backend = MagicMock()
    g.root = MagicMock()

    monkeypatch.setattr(mod.messagebox, "askyesno", lambda *a, **k: (order.append("dialog"), False)[1])
    g._on_closing()
    assert order == ["stop_poll", "dialog", "start_poll"]
    g.root.destroy.assert_not_called()


def test_h6_06_atexit_always_shuts_down_heater_even_when_worker_alive(monkeypatch):
    """BLOCKER regression guard: _atexit_shutdown must signal stop, join, and
    ALWAYS call backend.shutdown() (sending RANGE 1,0 / RANGE 0) even if the
    daemon worker thread is still alive."""
    for mod, is_340 in ((l350_adv, False), (l340_adv, True)):
        monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
        g = object.__new__(mod.TempControlAdvancedGUI)
        dev = FakeVisa(idn="LSCI,MODEL340,1,1" if is_340 else "LSCI,MODEL350,1,1")
        be = object.__new__(mod.Lakeshore_Backend)
        be.lakeshore = dev
        g.backend = be
        g.is_running = True
        g._stop_event = threading.Event()
        g.cmd_queue = queue.Queue()

        # Simulate a stuck worker thread that never exits before join timeout
        stuck_worker = MagicMock()
        stuck_worker.is_alive.return_value = True
        g.worker_thread = stuck_worker

        g._atexit_shutdown()

        assert g._stop_event.is_set()
        assert g.is_running is False
        stuck_worker.join.assert_called_once()
        expected_off = "RANGE 0" if is_340 else "RANGE 1,0"
        assert expected_off in dev.writes
        assert dev.range_val == 0
        assert dev.closed is True


@pytest.mark.parametrize(
    "mod,is_340",
    [(l350_step, False), (l340_step, True), (l350_adv, False), (l340_adv, True)],
    ids=["l350_step", "l340_step", "l350_adv", "l340_adv"],
)
def test_step_guis_close_anyway_with_live_worker_attempts_last_resort_stop_and_else_branch_checks_heater(
    mod, is_340, monkeypatch
):
    """Items 2 & 4:
    - Clicking 'Close anyway' while worker is stuck attempts last-resort stop_ramp() before destroy.
    - Clicking X after worker already finished still checks heater_off_confirmed and warns/retries.
    - _wait_poll_delay wakes immediately when _stop_event is set.
    """
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    cls_name = "TempControlAdvancedGUI" if hasattr(mod, "TempControlAdvancedGUI") else "TempControlGUI"
    expected_off = "RANGE 0" if is_340 else "RANGE 1,0"

    # (a) Interruptible poll wait wakes immediately on stop
    g = object.__new__(getattr(mod, cls_name))
    g._stop_event = threading.Event()
    threading.Timer(0.05, g._stop_event.set).start()
    t0 = time.monotonic()
    g._wait_poll_delay(30.0)
    assert time.monotonic() - t0 < 2.0

    # (b) 'Close anyway' with live stuck worker calls last-resort backend.stop_ramp()
    dev = FakeVisa(idn="LSCI,MODEL340,1,1" if is_340 else "LSCI,MODEL350,1,1")
    be = object.__new__(mod.Lakeshore_Backend)
    be.lakeshore = dev
    be.heater_off_confirmed = False
    g.backend = be
    g.root = MagicMock()
    g.log = MagicMock()
    g._close_deadline = 0.0  # already timed out
    stuck = MagicMock()
    stuck.is_alive.return_value = True
    g.worker_thread = stuck
    g.measurement_thread = stuck

    monkeypatch.setattr(mod.messagebox, "askyesno", lambda *a, **k: True)
    g._poll_worker_exit_then_destroy()
    assert expected_off in dev.writes
    g.root.destroy.assert_called_once()

    # (c) Worker already finished, heater_off_confirmed is False -> else branch retries & warns
    g2 = object.__new__(getattr(mod, cls_name))
    be2 = object.__new__(mod.Lakeshore_Backend)
    qry = "RANGE?" if is_340 else "RANGE? 1"
    dev2 = FakeVisa(idn="LSCI,MODEL340,1,1" if is_340 else "LSCI,MODEL350,1,1", responses={qry: "5"})
    be2.lakeshore = dev2
    be2.heater_off_confirmed = False
    g2.backend = be2
    g2.is_running = False
    g2.worker_thread = None
    g2.measurement_thread = None
    g2.root = MagicMock()
    asked = []
    monkeypatch.setattr(mod.messagebox, "askyesno", lambda title, *a, **k: (asked.append(title), False)[1])
    g2._on_closing()
    assert expected_off in dev2.writes  # retried before warning
    assert any("HEATER OFF NOT CONFIRMED" in t for t in asked)
    g2.root.destroy.assert_not_called()


@pytest.mark.parametrize(
    "mod,cls_name",
    [
        (l350_rc, "TempControlGUI"),
        (l340_rc, "TempControlGUI"),
        (ccr_ctrl, "CCRTempControlGUI"),
    ],
    ids=["l350_rc", "l340_rc", "ccr_ctrl"],
)
def test_rangecontrol_and_ccr_second_close_still_warns_and_retries_heater_off(mod, cls_name, monkeypatch):
    """Item 3: Clicking X -> 'No' -> clicking X a second time must NOT skip
    the heater-off warning even though is_running became False on the first stop."""
    gui = object.__new__(getattr(mod, cls_name))
    gui.is_running = True
    gui._heater_off_unconfirmed = False
    gui._unconfirmed_outputs = ()
    gui.run_outputs = (1,)
    gui._cancel_poll = MagicMock()
    gui._schedule_poll = MagicMock()
    gui.root = MagicMock()
    gui.backend = MagicMock(is_connected=True)
    gui.backend.stop_ramp.return_value = ["RANGE 1,0 failed: TMO"]
    gui.ls350 = MagicMock(is_connected=True)
    gui.ls350.safe_off.return_value = ["RANGE 1,0 failed: TMO"]
    gui.ls340 = MagicMock(is_connected=False)
    gui.log = MagicMock()
    gui._beep = MagicMock()
    gui._csv_note = MagicMock()
    gui._close_data_file = MagicMock()
    gui._refresh_states = MagicMock()
    gui._set_status = MagicMock()
    gui._update_heater_pill = MagicMock()
    gui.lbl_heater_pill = MagicMock()
    gui.canvas = MagicMock()
    gui._ask = MagicMock(return_value=True)

    prompts = []
    # 1st close: Exit? Yes (non-CCR) -> Unconfirmed? No
    # 2nd close: retries stop_ramp -> Unconfirmed? No
    answers = iter([True, False, False] if mod is not ccr_ctrl else [False, False])
    monkeypatch.setattr(mod.messagebox, "askyesno", lambda title, *a, **k: (prompts.append(title), next(answers))[1])

    gui._on_closing()
    assert gui.is_running is False
    assert gui._heater_off_unconfirmed is True
    gui.root.destroy.assert_not_called()

    # Second click on X must STILL retry & warn, never silently destroy
    gui._on_closing()
    assert sum("HEATER OFF NOT CONFIRMED" in t for t in prompts) == 2, prompts
    gui.root.destroy.assert_not_called()


@pytest.mark.parametrize("mod", [l350_adv, l340_adv], ids=["l350_adv", "l340_adv"])
def test_advanced_step_worker_done_preserves_abort_banner_and_flags_unconfirmed_heater(mod, monkeypatch):
    """Item 4: worker_done must preserve SAFETY ABORT / error banners (never
    overwrite with IDLE) and show red HEATER OFF NOT CONFIRMED when False."""
    shown_info = []
    monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: shown_info.append(a))

    # Case 1: aborted=True, heater_confirmed=True -> keeps abort banner, no IDLE
    g = object.__new__(mod.TempControlAdvancedGUI)
    g.gui_queue = queue.Queue()
    g.worker_thread = None
    g.set_ui_state = MagicMock()
    g._update_status_ui = MagicMock()
    g._beep = MagicMock()
    g.gui_queue.put({"type": "worker_done", "heater_confirmed": True, "had_error": False, "aborted": True, "completed": False})
    g._process_gui_queue()
    g._update_status_ui.assert_not_called()

    # Case 2: heater_confirmed=False -> red HEATER OFF NOT CONFIRMED banner, no success dialog
    g2 = object.__new__(mod.TempControlAdvancedGUI)
    g2.gui_queue = queue.Queue()
    g2.worker_thread = None
    g2.set_ui_state = MagicMock()
    g2._update_status_ui = MagicMock()
    g2._beep = MagicMock()
    g2.gui_queue.put({"type": "worker_done", "heater_confirmed": False, "had_error": False, "aborted": False, "completed": True})
    g2._process_gui_queue()
    assert "HEATER OFF NOT CONFIRMED" in g2._update_status_ui.call_args[0][0]
    g2._beep.assert_called_once()
    assert shown_info == []


def test_nan_inf_rejected_in_l340_direct_control_and_rangecontrol_validate():
    """Item 5: NaN/Inf rejected in L340 DirectControl & L350/L340 RangeControl."""
    b340 = object.__new__(l340_dc.Lakeshore340Backend)
    b340.lakeshore = FakeVisa(idn="LSCI,MODEL340,1,1", responses={"CLIMIT? 1": "325.0,0.0,0.0,3,5"})
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            b340.set_pid(1, bad, 4, 0)
        with pytest.raises(ValueError):
            b340.set_setpoint_immediate(1, bad)
        with pytest.raises(ValueError):
            b340.set_setpoint_with_ramp(1, bad, 2.0)
        with pytest.raises(ValueError):
            b340.set_setpoint_with_ramp(1, 300.0, bad)
        with pytest.raises(ValueError):
            b340.set_control_limits(1, sp_limit=bad)
        with pytest.raises(ValueError):
            b340.set_control_limits(1, pos_slope=bad)

    for mod in (l350_rc, l340_rc):
        g = object.__new__(mod.TempControlGUI)
        g.input_var = FakeVar("A")
        for bad_field in ("target", "rate", "delay", "tol", "dwell", "max_temp"):
            g.entries = {
                "target": FakeVar("300"),
                "rate": FakeVar("2"),
                "delay": FakeVar("1"),
                "tol": FakeVar("0.5"),
                "dwell": FakeVar("10"),
                "max_temp": FakeVar("340"),
            }
            g.entries[bad_field] = FakeVar("nan")
            with pytest.raises(ValueError, match="finite"):
                g._validate_and_get_params()


def test_low_polish_rdgst_query_failure_not_masked_as_zero():
    """Item 6: Failed RDGST? in T_Sensing_L350_GUI must not be masked as 0."""
    assert "failed" in l350_sens.describe_reading_status(-1).lower()
    assert l350_sens.describe_reading_status(0) == ""

    g = object.__new__(l350_sens.TempMonitorGUI)
    g.is_running = True
    g._delay_s = 0.01
    g._stop_event = threading.Event()
    g.data_queue = queue.Queue()
    g.start_time = time.time()

    class BadRdgstBackend:
        def get_temperature(self):
            g.is_running = False
            return 295.0

        def get_reading_status(self):
            raise OSError("timeout")

    g.backend = BadRdgstBackend()
    g._measurement_worker()
    _elapsed, temp, status = g.data_queue.get_nowait()
    assert temp == 295.0
    assert status == -1

