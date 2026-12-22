"""Wave 1-C regression tests for Lake Shore & Cryo-con temperature controllers.

Covers:
  - FINAL-B-003: Setpoint pinning & SCPI command order across all 4 Lake Shore Step GUIs
  - FINAL-B-022: Heater range parsing ('5 (Max)'), range_map alignment, & mid-run persistence
  - FINAL-B-023: Cryo-con curve loader _probe_type() overwrite refusal & baseline-failure abort
  - FINAL-B-032: Hardware Pause/Resume (RAMP 1,0,0 + SETP pin / RAMP 1,1 + SETP target)
  - FINAL-B-033: Passive T_Sensing_* off-thread Tk elimination & worker-join before VISA close
  - FINAL-B-036: Sensor_Curve_Viewer_L350_GUI dynamic Model 340 vs 350 INTYPE? decoding
  - Mousewheel & Combobox scroll-bleed fix across all 3 DirectControl GUIs
"""

import importlib
import os
import queue
import sys
import threading
import time
import types
import tkinter as tk
from unittest.mock import MagicMock

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pica.lakeshore import T_Control_L350_Step_GUI as l350_step
from pica.lakeshore import T_Control_L340_Step_GUI as l340_step
from pica.lakeshore import T_Control_L350_Step_GUI_advanced as l350_adv
from pica.lakeshore import T_Control_L340_Step_GUI_advanced as l340_adv
from pica.lakeshore import T_Control_L340_DirectControl_GUI as l340_direct
from pica.lakeshore import T_Control_L350_DirectControl_GUI as l350_direct
from pica.cryocon import T_Control_CC34_DirectControl_GUI as cc34_direct
from pica.lakeshore import T_Sensing_L350_GUI as l350_sens
from pica.lakeshore import T_Sensing_L340_GUI as l340_sens
from pica.cryocon import T_Sensing_CC34_GUI as cc34_sens
from pica.lakeshore import Sensor_Curve_Viewer_L350_GUI as l350_viewer
from pica.cryocon import Sensor_Curve_Loader_CC34_GUI as cc34_loader


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeLSVisa:
    """Minimal VISA stand-in for Lake Shore 340 / 350 backend tests."""

    def __init__(self, temp=123.456):
        self.writes = []
        self.queries = []
        self.temp = temp
        self.range_val = 0

    def write(self, cmd):
        self.writes.append(cmd)
        if cmd.startswith("RANGE "):
            tail = cmd.split(" ", 1)[1]
            self.range_val = int(tail.split(",")[-1])

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd.startswith("KRDG?"):
            return f"{self.temp:.3f}"
        if cmd.startswith("RANGE?"):
            return str(self.range_val)
        return "0"

    def close(self):
        self.writes.append("<close>")


class FakeVar:
    def __init__(self, value):
        self._v = value

    def get(self):
        return self._v

    def set(self, value):
        self._v = value


# ---------------------------------------------------------------------------
# FINAL-B-003: Setpoint pinning & SCPI command order across all 4 Step GUIs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mod,is_340",
    [
        (l350_step, False),
        (l340_step, True),
        (l350_adv, False),
        (l340_adv, True),
    ],
    ids=["l350_step", "l340_step", "l350_adv", "l340_adv"],
)
def test_final_b_003_configure_ramp_order_and_validation(mod, is_340, monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    be = object.__new__(mod.Lakeshore_Backend)
    ls = FakeLSVisa(temp=88.5)
    be.lakeshore = ls

    be.configure_ramp(150.0, 2.5, "4", 88.5)

    expected_range = "RANGE 4" if is_340 else "RANGE 1,4"
    assert ls.writes == [
        "RAMP 1,0,0",
        "SETP 1,88.500",
        expected_range,
        "RAMP 1,1,2.5",
        "SETP 1,150.0",
    ]

    # Invalid rates must raise BEFORE any hardware command (including RANGE) is written.
    bad_rates = [0, -1.0, float("nan"), float("inf")]
    if not is_340:
        bad_rates.append(150.0)
    elif mod is l340_step:
        bad_rates.extend([0.05, 150.0])

    for bad in bad_rates:
        ls.writes.clear()
        with pytest.raises(ValueError):
            be.configure_ramp(150.0, bad, "5 (Max)", 88.5)
        assert ls.writes == [], f"{mod.__name__} wrote {ls.writes} on bad rate {bad!r}"

    # Invalid current_temperature must refuse BEFORE energizing heater.
    for bad_t in (0.0, -5.0, float("nan")):
        ls.writes.clear()
        with pytest.raises(RuntimeError):
            be.configure_ramp(150.0, 2.0, "3", bad_t)
        assert ls.writes == []


@pytest.mark.parametrize("mod", [l350_step, l350_adv], ids=["l350_step", "l350_adv"])
def test_final_b_003_l350_configure_ramp_reads_krdg_when_temp_omitted(mod, monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    be = object.__new__(mod.Lakeshore_Backend)
    ls = FakeLSVisa(temp=77.25)
    be.lakeshore = ls

    be.configure_ramp(200.0, 1.0, "5 (Max)")

    assert ls.queries == ["KRDG? A"]
    assert ls.writes == [
        "RAMP 1,0,0",
        "SETP 1,77.250",
        "RANGE 1,5",
        "RAMP 1,1,1.0",
        "SETP 1,200.0",
    ]


# ---------------------------------------------------------------------------
# FINAL-B-022: Heater range parsing, range_map alignment, & mid-run persistence
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mod,is_340",
    [
        (l350_step, False),
        (l340_step, True),
        (l350_adv, False),
        (l340_adv, True),
    ],
    ids=["l350_step", "l340_step", "l350_adv", "l340_adv"],
)
def test_final_b_022_range_code_and_set_heater_range(mod, is_340, monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    be = object.__new__(mod.Lakeshore_Backend)
    ls = FakeLSVisa()
    be.lakeshore = ls

    cases = [
        ("0 (Off)", 0),
        ("5 (Max)", 5),
        ("3", 3),
        (4, 4),
        ("off", 0),
        ("low", 2),
        ("medium", 4),
        ("high", 5),
        ("High", 5),
    ]
    for raw, expected in cases:
        assert be.range_code(raw) == expected
        ls.writes.clear()
        if is_340:
            be.set_heater_range(raw)
            assert ls.writes == [f"RANGE {expected}"]
        else:
            be.set_heater_range(1, raw)
            assert ls.writes == [f"RANGE 1,{expected}"]

    for bad in ("unknown", "ultra", "6", "-1", 6, -1, True, None, ""):
        ls.writes.clear()
        with pytest.raises(ValueError):
            if is_340:
                be.set_heater_range(bad)
            else:
                be.set_heater_range(1, bad)
        assert ls.writes == [], f"Unexpected write on invalid range {bad!r}: {ls.writes}"


def test_final_b_022_l350_step_on_heater_range_changed_parses_max():
    gui = object.__new__(l350_step.TempControlGUI)
    gui.is_running = True
    gui.heater_range_var = FakeVar("5 (Max)")
    gui.logs = []
    gui.log = gui.logs.append
    gui.live_heater_update = None

    gui._on_heater_range_changed()
    assert gui.live_heater_update == "5"


@pytest.mark.parametrize(
    "mod,cls_name,is_340",
    [
        (l350_adv, "TempControlAdvancedGUI", False),
        (l340_adv, "TempControlAdvancedGUI", True),
    ],
    ids=["l350_adv", "l340_adv"],
)
def test_final_b_022_adv_live_heater_updates_params(mod, cls_name, is_340, monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    gui = object.__new__(getattr(mod, cls_name))
    be = object.__new__(mod.Lakeshore_Backend)
    ls = FakeLSVisa()
    be.lakeshore = ls
    gui.backend = be
    gui.cmd_queue = queue.Queue()
    gui.gui_queue = queue.Queue()
    gui.params = {"heater_range": "5", "input": "A", "adaptive": False}
    gui.climit = {"max_range": 5}
    gui._paused = False
    gui._phase = "PRE_RAMP"
    gui._current_target = 200.0
    gui._current_rate = 2.0
    gui._active_setpoint = 195.0

    # Operator reduces heater range mid-run from 5 -> 2
    gui.cmd_queue.put(("heater", "2"))
    gui._process_cmd_queue()

    assert gui.params["heater_range"] == "2"
    expected_cmd = "RANGE 2" if is_340 else "RANGE 1,2"
    assert ls.writes == [expected_cmd]


def test_final_b_022_base_step_guis_persist_heater_range_in_source():
    for mod in (l350_step, l340_step):
        src = open(mod.__file__, encoding="utf-8").read()
        assert 'self.params["heater_range"] = str(new_code)' in src


# ---------------------------------------------------------------------------
# FINAL-B-032: Hardware Pause/Resume in Advanced Step GUIs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mod,is_340",
    [(l350_adv, False), (l340_adv, True)],
    ids=["l350_adv", "l340_adv"],
)
def test_final_b_032_pause_holds_hardware_and_resume_restores_ramp(mod, is_340, monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    gui = object.__new__(mod.TempControlAdvancedGUI)
    be = object.__new__(mod.Lakeshore_Backend)
    ls = FakeLSVisa(temp=142.375)
    be.lakeshore = ls
    gui.backend = be
    gui.cmd_queue = queue.Queue()
    gui.gui_queue = queue.Queue()
    gui.params = {
        "heater_range": "4",
        "input": "A",
        "adaptive": False,
        "ramp_caps": [],
        "ramp_default_cap": 10.0,
    }
    gui.climit = {"max_range": 5}
    gui._paused = False
    gui._phase = "PRE_RAMP"
    gui._current_target = 250.0
    gui._active_setpoint = 245.0
    gui._current_rate = 3.0

    # Pause must send RAMP 1,0,0 and pin SETP to T_now
    gui.cmd_queue.put(("pause",))
    gui._process_cmd_queue()
    assert gui._paused is True
    assert ls.writes == ["RAMP 1,0,0", "SETP 1,142.375"]

    # Editing rate while paused stores it without sending RAMP 1,1,... early
    ls.writes.clear()
    gui.cmd_queue.put(("params", {"rate": 1.5}))
    gui._process_cmd_queue()
    assert gui._current_rate == 1.5
    assert ls.writes == []

    # Resume re-arms RAMP with stored rate and restores active setpoint
    gui.cmd_queue.put(("resume",))
    gui._process_cmd_queue()
    assert gui._paused is False
    assert ls.writes == ["RAMP 1,1,1.5", "SETP 1,245.0"]


# ---------------------------------------------------------------------------
# FINAL-B-023: Cryo-con Curve Loader _probe_type() safety checks
# ---------------------------------------------------------------------------

def _make_probe_gui(read_slot_fn, allow_overwrite=False):
    gui = object.__new__(cc34_loader.CurveLoaderGUI)
    gui.curve_points = [(4.0, 2.9), (300.0, 1.6)]
    gui.slot_var = FakeVar("16")
    gui.units_var = FakeVar("LOGOHM")
    gui.multiplier_var = FakeVar("-1.0")
    gui.ending_var = FakeVar(next(iter(cc34_loader.LINE_ENDINGS)))
    gui.overwrite_var = FakeVar(allow_overwrite)
    gui._require_connection = lambda: True
    gui._check_target_before_send = lambda _s: 16
    gui.logs = []
    gui.log = gui.logs.append
    gui.posted = []
    gui._post = lambda *args: gui.posted.append(args)

    backend = MagicMock()
    backend.read_slot_curve.side_effect = read_slot_fn
    backend.probe_calcur_type.return_value = [("R8K10UA", "R8K10UA", True, "LOGOHM")]
    gui.backend = backend

    # Run worker job synchronously on the test thread
    gui._run_in_worker = lambda _title, job: job()
    return gui


def test_final_b_023_probe_refuses_occupied_slot_without_overwrite(monkeypatch):
    monkeypatch.setattr(cc34_loader.messagebox, "askyesno", lambda *a, **k: True)
    held_header = {
        "name": "CX1050 LAB",
        "sensor_type": "R8K10UA",
        "multiplier": -1.0,
        "units": "LOGOHM",
    }
    held_points = [(4.0, 2.9), (300.0, 1.6)]
    gui = _make_probe_gui(
        lambda _idx: (held_header, held_points, ""),
        allow_overwrite=False,
    )

    gui._probe_type()

    gui.backend.probe_calcur_type.assert_not_called()
    assert any(p[:3] == ("dialog", "error", "Slot Is Occupied") for p in gui.posted)


def test_final_b_023_probe_aborts_when_pre_probe_baseline_read_fails(monkeypatch):
    monkeypatch.setattr(cc34_loader.messagebox, "askyesno", lambda *a, **k: True)

    def _fail(_idx):
        raise TimeoutError("VI_ERROR_TMO")

    gui = _make_probe_gui(_fail, allow_overwrite=True)

    gui._probe_type()

    gui.backend.probe_calcur_type.assert_not_called()
    assert any(p[:3] == ("dialog", "error", "Pre-Probe Read Failed") for p in gui.posted)


def test_final_b_023_probe_allows_occupied_slot_when_overwrite_permitted(monkeypatch):
    monkeypatch.setattr(cc34_loader.messagebox, "askyesno", lambda *a, **k: True)
    held_header = {
        "name": "CX1050 LAB",
        "sensor_type": "R8K10UA",
        "multiplier": -1.0,
        "units": "LOGOHM",
    }
    held_points = [(4.0, 2.9), (300.0, 1.6)]
    gui = _make_probe_gui(
        lambda _idx: (held_header, held_points, ""),
        allow_overwrite=True,
    )

    gui._probe_type()

    gui.backend.probe_calcur_type.assert_called_once()
    gui.backend.cleanup_probe_slot.assert_called_once()


def test_final_b_023_probe_allows_empty_user_slot_without_overwrite(monkeypatch):
    monkeypatch.setattr(cc34_loader.messagebox, "askyesno", lambda *a, **k: True)
    placeholder = {
        "name": "User Sensor 3",
        "sensor_type": "SiDiode",
        "multiplier": -1.0,
        "units": "Volts",
    }
    gui = _make_probe_gui(
        lambda _idx: (placeholder, [], ""),
        allow_overwrite=False,
    )

    gui._probe_type()

    gui.backend.probe_calcur_type.assert_called_once()


# ---------------------------------------------------------------------------
# FINAL-B-033: Passive T_Sensing_* off-thread Tk elimination & join on stop
# ---------------------------------------------------------------------------

def test_final_b_033_cc34_backend_log_queues_off_thread():
    gui = object.__new__(cc34_sens.TempMonitorGUI)
    gui.data_queue = queue.Queue()
    main_logs = []
    gui.log = main_logs.append

    # Main thread logs directly
    gui._backend_log("from main")
    assert main_logs == ["from main"]
    assert gui.data_queue.empty()

    # Worker thread must NOT call gui.log(); must enqueue "LOG:..."
    t = threading.Thread(target=gui._backend_log, args=("from worker",))
    t.start()
    t.join(timeout=2.0)

    assert main_logs == ["from main"]
    assert gui.data_queue.get_nowait() == "LOG:from worker"


@pytest.mark.parametrize(
    "mod,read_method",
    [
        (cc34_sens, "read_temperature_tolerant"),
        (l350_sens, "get_temperature"),
        (l340_sens, "get_temperature"),
    ],
    ids=["cc34_sens", "l350_sens", "l340_sens"],
)
def test_final_b_033_sensing_worker_no_tk_and_stop_joins_before_close(mod, read_method, monkeypatch):
    if hasattr(mod, "messagebox"):
        monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: None)

    gui = object.__new__(mod.TempMonitorGUI)
    gui.is_running = True
    gui._delay_s = 60.0  # long delay proves stop_event wakes worker promptly
    gui.params = {"delay": 60.0, "sensor": "A"}
    gui._stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.start_time = time.time()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.heater_off_cb = MagicMock()
    gui.sensor_cb = MagicMock()
    gui.log = lambda _m: None

    # Poison entries so any off-thread Tk .get() immediately fails
    poison = MagicMock()
    poison.get.side_effect = AssertionError("Worker must not touch Tk entries!")
    gui.entries = {"Delay": poison}

    events = []
    started = threading.Event()

    class SlowBackend:
        def read_temperature_tolerant(self):
            events.append("read_start")
            started.set()
            time.sleep(0.05)
            events.append("read_end")
            return 295.0

        def get_temperature(self, *_a):
            events.append("read_start")
            started.set()
            time.sleep(0.05)
            events.append("read_end")
            return 295.0

        def get_reading_status(self, *_a):
            return 0

        def get_heater_output(self):
            return 0.0

        def close(self):
            events.append("close")

    gui.backend = SlowBackend()
    gui.measurement_thread = threading.Thread(
        target=gui._measurement_worker, daemon=True
    )
    gui.measurement_thread.start()
    assert started.wait(timeout=2.0)

    t0 = time.monotonic()
    gui.stop_measurement()
    dt = time.monotonic() - t0

    assert dt < 2.0, "stop_measurement hung waiting for sleep instead of waking stop_event"
    assert not gui.measurement_thread.is_alive()
    assert gui.backend is None
    assert events.index("read_end") < events.index("close"), (
        f"VISA closed while worker was still reading: {events}"
    )


# ---------------------------------------------------------------------------
# FINAL-B-036: Sensor_Curve_Viewer_L350_GUI dynamic 340 vs 350 INTYPE? decode
# ---------------------------------------------------------------------------

def test_final_b_036_dynamic_intype_decoding_340_vs_350():
    idn_340 = "LSCI,MODEL340,340219,111196"
    idn_350 = "LSCI,MODEL350,LSA23AR,1.5"

    # Code 2 is GaAlAs Diode (V) on 340, Platinum RTD (ohm) on 350!
    txt_340 = l350_viewer.describe_intype("2,1,1,0,11", idn=idn_340)
    txt_350 = l350_viewer.describe_intype("2,1,5,0,1", idn=idn_350)
    assert "GaAlAs Diode" in txt_340
    assert "coefficient 1" in txt_340
    assert "Platinum RTD" in txt_350
    assert "autorange 1" in txt_350

    assert l350_viewer.type_unit_family_for_idn(2, idn_340) == "V"
    assert l350_viewer.type_unit_family_for_idn(2, idn_350) == "ohm"

    # Code 8 is Cernox (ohm) on 340, unknown on 350
    assert "Cernox" in l350_viewer.describe_intype("8,2,1,6,8", idn=idn_340)
    assert l350_viewer.type_unit_family_for_idn(8, idn_340) == "ohm"
    assert l350_viewer.type_unit_family_for_idn(8, idn_350) is None

    # Backend read_channel_curves uses self.idn dynamically
    class ScriptedLink:
        idn = idn_340

        def ask(self, cmd):
            if cmd.startswith("INCRV?"):
                return "21"
            if cmd == "INTYPE? A":
                return "8,2,1,6,8"
            return "2,1,1,0,11"

    backend = l350_viewer.CurveViewerBackend(log=lambda _m: None)
    backend.link = ScriptedLink()
    channels = backend.read_channel_curves()
    assert "Cernox" in channels["A"]["intype_text"]
    assert "GaAlAs Diode" in channels["B"]["intype_text"]

    # Mismatch warnings use 340 table when connected to a 340:
    # Input B is type 2 (GaAlAs Diode, V) with format 4 (Log Ohm/K, ohm) -> MISMATCH!
    # Input A is type 8 (Cernox, ohm) with format 4 (Log Ohm/K, ohm) -> OK!
    gui = object.__new__(l350_viewer.CurveViewerGUI)
    gui.backend = backend
    gui.channels = channels
    gui.catalogue = [
        {"curve": 21, "name": "CX1050", "format_code": 4, "format_name": "Log Ohm/K"},
    ]
    logs = []
    gui.log = logs.append
    header = {"curve": 21, "format_code": 4, "format_name": "Log Ohm/K"}
    warnings = gui._curve_type_problems(header)
    assert any("Input B" in w and "GaAlAs Diode" in w for w in warnings), warnings
    assert not any("Input A" in w for w in warnings), warnings

    # _check_channel_type also uses the 340 table dynamically
    gui._check_channel_type("B", 21, gui.catalogue[0], channels["B"])
    assert any("WARNING" in line and "GaAlAs Diode" in line for line in logs), logs
    logs.clear()
    gui._check_channel_type("A", 21, gui.catalogue[0], channels["A"])
    assert logs == []


# ---------------------------------------------------------------------------
# Mousewheel & Combobox scroll-bleed fix across all 3 DirectControl GUIs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mod,cls_name",
    [
        (l340_direct, "DirectControlGUI"),
        (l350_direct, "DirectControlGUI"),
        (cc34_direct, "DirectControlGUI"),
    ],
    ids=["l340_direct", "l350_direct", "cc34_direct"],
)
def test_direct_control_mousewheel_dispatcher_and_combobox_unbind(mod, cls_name):
    src = open(mod.__file__, encoding="utf-8").read()
    assert "bind_all('<MouseWheel>'" not in src
    assert "unbind_all('<MouseWheel>'" not in src

    gui = object.__new__(getattr(mod, cls_name))
    root = MagicMock()
    gui.root = root

    gui._install_mousewheel_dispatch()
    for cls in ("TCombobox", "TSpinbox"):
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            root.unbind_class.assert_any_call(cls, seq)
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        root.bind.assert_any_call(seq, gui._dispatch_mousewheel)

    # Build a synthetic widget tree: root -> left_canvas -> combobox_child,
    # root -> left_canvas -> text_child (tk.Text), root -> status_canvas -> status_label
    left_canvas = MagicMock(name="left_canvas")
    status_canvas = MagicMock(name="status_canvas")
    gui._left_canvas = left_canvas
    gui._status_canvas = status_canvas

    class FakeWidget:
        def __init__(self, parent=None):
            self._parent = parent

        def winfo_parent(self):
            return "parent" if self._parent is not None else ""

        def nametowidget(self, _name):
            return self._parent

    class FakeText(tk.Text):
        def __init__(self, parent):
            self._parent = parent

        def winfo_parent(self):
            return "parent"

        def nametowidget(self, _name):
            return self._parent

    combo_child = FakeWidget(parent=left_canvas)
    text_child = FakeText(parent=left_canvas)
    status_child = FakeWidget(parent=status_canvas)
    outside_child = FakeWidget(parent=None)

    # Windows scroll down over combobox inside left panel -> scrolls left_canvas only
    res = gui._dispatch_mousewheel(types.SimpleNamespace(widget=combo_child, delta=-120))
    assert res == "break"
    left_canvas.yview_scroll.assert_called_with(1, "units")
    status_canvas.yview_scroll.assert_not_called()

    # Linux Button-4 scroll up over status panel -> scrolls status_canvas only
    left_canvas.reset_mock()
    res = gui._dispatch_mousewheel(types.SimpleNamespace(widget=status_child, num=4, delta=0))
    assert res == "break"
    status_canvas.yview_scroll.assert_called_with(-1, "units")
    left_canvas.yview_scroll.assert_not_called()

    # Linux Button-5 scroll down over status panel
    status_canvas.reset_mock()
    res = gui._dispatch_mousewheel(types.SimpleNamespace(widget=status_child, num=5, delta=0))
    assert res == "break"
    status_canvas.yview_scroll.assert_called_with(1, "units")

    # Inside console tk.Text -> does NOT scroll outer left_canvas
    left_canvas.reset_mock()
    res = gui._dispatch_mousewheel(types.SimpleNamespace(widget=text_child, delta=-120))
    assert res is None
    left_canvas.yview_scroll.assert_not_called()

    # Outside both canvases -> no-op
    res = gui._dispatch_mousewheel(types.SimpleNamespace(widget=outside_child, delta=120))
    assert res is None
    left_canvas.yview_scroll.assert_not_called()


# ---------------------------------------------------------------------------
# Frozen L350 markers & preserved APPROVED_REWRITES markers
# ---------------------------------------------------------------------------

def test_l350_markers_present():
    for mod in (l350_step, l350_adv, l350_viewer):
        src = open(mod.__file__, encoding="utf-8").read()
        assert "# AUDIT-FIX-2026-12-22" in src, mod.__file__

    assert "self.instrument.write('*CLS')" in open(l350_sens.__file__, encoding="utf-8").read()
    assert "INPUT_NUMBERS" in open(l350_direct.__file__, encoding="utf-8").read()
