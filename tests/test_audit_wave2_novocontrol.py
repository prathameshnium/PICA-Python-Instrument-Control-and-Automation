"""Regression tests for Wave 2-C Novocontrol Alpha-AN audit fixes.

Covers:
  - FINAL-C-01: Stabilization-loop SAFETY_KILL_TEMP_K (350 K) checks,
    start-time temperature bounds (0 < start < end < cutoff <= 350 K),
    and L340 consecutive-invalid RDGST? != 0 abort limit (preserving
    test_a_flagged_reading_is_never_the_last_valid_temperature).
  - FINAL-C-04: Confirmed safety-kill tracking and honest banners/logs in
    Temprature_Scan_Passive_CC34_AlphaAN_GUI.py (including close-time STOP
    retry when kill was unconfirmed) and in Active L350/L340 Alpha-AN GUIs.
  - FINAL-C-05: Strict Model 350 *IDN? check and removal of unsafe found[0]
    combobox fallback in Step_Frequency_Scan_AlphaAN_GUI.py.
  - FINAL-C-75 (9-file 3-wire ZG4 consistency): All 9 non-CCR Alpha-AN
    modules log "3 Wire" (not "2 Wire") in '# 4 Wire Front State'.
  - Scroll-bleed protection: TCombobox / TSpinbox <MouseWheel>, <Button-4>,
    <Button-5> class unbind across all 9 owned Alpha-AN modules.
"""

import contextlib
from datetime import datetime
import io
import os
import queue
import sys
import tempfile
import threading
import types
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from alphaan_port_test_support import (  # noqa: E402
    FakeAlpha, FakeLakeshore, connected_backend, load_port,
)


TSCAN_FILES = (
    "Temprature_Scan_AlphaAN_GUI.py",
    "Temprature_Scan_L340_AlphaAN_GUI.py",
    "Temprature_Scan_Passive_AlphaAN_GUI.py",
    "Temprature_Scan_Passive_L340_AlphaAN_GUI.py",
    "Temprature_Scan_Passive_CC34_AlphaAN_GUI.py",
)
STEP_FILES = (
    "Step_Frequency_Scan_AlphaAN_GUI.py",
    "Step_Frequency_Scan_L340_AlphaAN_GUI.py",
)
FSCAN_FILES = (
    "Frequency_Scan_AlphaAN_GUI.py",
    "Frequency_Scan_AlphaAN_32bit_GUI.py",
)
ALL_NINE_FILES = TSCAN_FILES + STEP_FILES + FSCAN_FILES


class _Field:
    def __init__(self, value):
        self.value = value

    def get(self, *_args):
        return self.value


class _NoDialogs:
    def __init__(self, mod):
        self.mod = mod
        self.calls = []

    def __enter__(self):
        self._old = self.mod.messagebox
        calls = self.calls
        self.mod.messagebox = types.SimpleNamespace(
            showerror=lambda *a, **k: calls.append(("showerror", a)),
            showwarning=lambda *a, **k: calls.append(("showwarning", a)),
            showinfo=lambda *a, **k: calls.append(("showinfo", a)),
        )
        return self

    def __exit__(self, *_exc):
        self.mod.messagebox = self._old
        return False


def _make_active_l350_gui(mod, tmp, **overrides):
    fields = {
        "Sample Name": "S", "Start Temp": "100", "End Temp": "300",
        "Rate": "1", "Cutoff": "350", "AC Bias": "1", "MTM": "0.5",
        "Delay": "0", "Thickness": "1", "Geometry": "1",
    }
    fields.update(overrides)
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.logged = []
    gui.log = gui.logged.append
    gui.statuses = []
    gui.lbl_status = types.SimpleNamespace(
        config=lambda **k: gui.statuses.append(k["text"]))
    gui.measurement_thread = None
    gui._parse_frequencies = lambda: [1000.0]
    gui.entries = {k: _Field(v) for k, v in fields.items()}
    gui.wire_combobox = _Field("2")
    gui.lakeshore_cb = _Field("GPIB0::12::INSTR")
    gui.lcr_cb = _Field("GPIB0::10::INSTR")
    gui.geom_mode_var = _Field("area")
    gui.fmt_pica_var = _Field(True)
    gui.fmt_windeta_var = _Field(True)
    gui.file_location_path = tmp
    gui._set_inputs_locked = lambda locked: None
    gui.backend = types.SimpleNamespace(
        initialize_instruments=lambda *a: None,
        close_instruments=lambda: None,
    )
    return gui


def _make_active_l340_gui(mod, tmp, **overrides):
    fields = {
        "Sample Name": "S", "Start Temp": "100", "End Temp": "300",
        "Rate": "1", "Cutoff": "350", "AC Bias": "1", "MTM": "0.5",
        "Delay": "0", "Thickness": "1", "Geometry": "1",
    }
    fields.update(overrides)
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.logged = []
    gui.log = gui.logged.append
    gui.statuses = []
    gui.status_var = types.SimpleNamespace(set=gui.statuses.append)
    gui.measurement_thread = None
    gui._parse_frequencies = lambda: [1000.0]
    gui.entries = {k: _Field(v) for k, v in fields.items()}
    gui.wire_combobox = _Field("2")
    gui.sensor_combobox = _Field("A")
    gui.lakeshore_cb = _Field("GPIB0::19::INSTR")
    gui.lcr_cb = _Field("GPIB0::10::INSTR")
    gui.geom_mode_var = _Field("area")
    gui.fmt_pica_var = _Field(True)
    gui.fmt_windeta_var = _Field(True)
    gui.file_location_path = tmp
    gui._set_run_inputs_state = lambda enabled: None
    gui.backend = types.SimpleNamespace(
        initialize_instruments=lambda *a: None,
        close_instruments=lambda: None,
    )
    return gui


# ===========================================================================
# 1. FINAL-C-01: Active Alpha-AN T-scans (L350 & L340)
# ===========================================================================

@pytest.mark.parametrize("bad_temps", [
    {"Start Temp": "0", "End Temp": "200", "Cutoff": "300"},
    {"Start Temp": "-10", "End Temp": "200", "Cutoff": "300"},
    {"Start Temp": "100", "End Temp": "300", "Cutoff": "351"},
    {"Start Temp": "100", "End Temp": "350", "Cutoff": "360"},
    {"Start Temp": "360", "End Temp": "370", "Cutoff": "380"},
])
def test_final_c01_l350_start_rejects_out_of_range_temperatures(bad_temps):
    mod, _ = load_port("Temprature_Scan_AlphaAN_GUI.py")
    with tempfile.TemporaryDirectory() as tmp:
        gui = _make_active_l350_gui(mod, tmp, **bad_temps)
        with _NoDialogs(mod) as dialogs:
            gui.start_measurement()
        assert len(dialogs.calls) == 1 and dialogs.calls[0][0] == "showerror"
        assert "350" in dialogs.calls[0][1][1]


@pytest.mark.parametrize("bad_temps", [
    {"Start Temp": "0", "End Temp": "200", "Cutoff": "300"},
    {"Start Temp": "-5", "End Temp": "200", "Cutoff": "300"},
    {"Start Temp": "100", "End Temp": "300", "Cutoff": "351"},
    {"Start Temp": "100", "End Temp": "350", "Cutoff": "360"},
    {"Start Temp": "360", "End Temp": "370", "Cutoff": "380"},
])
def test_final_c01_l340_start_rejects_out_of_range_temperatures(bad_temps):
    mod, _ = load_port("Temprature_Scan_L340_AlphaAN_GUI.py")
    with tempfile.TemporaryDirectory() as tmp:
        gui = _make_active_l340_gui(mod, tmp, **bad_temps)
        with _NoDialogs(mod) as dialogs:
            gui.start_measurement()
        assert len(dialogs.calls) == 1 and dialogs.calls[0][0] == "showerror"
        assert "350" in dialogs.calls[0][1][1]


def test_final_c01_l350_stabilization_triggers_safety_kill_at_350k():
    mod, _ = load_port("Temprature_Scan_AlphaAN_GUI.py")
    ls = FakeLakeshore(temps=(352.0,))
    ls.instrument = types.SimpleNamespace(query=lambda _cmd: "0")
    ls.setup_ramp = lambda *a: (_ for _ in ()).throw(
        AssertionError("ramp must never arm after stabilization kill"))
    backend = mod.Combined_Backend()
    backend.lakeshore = ls
    backend.params = {
        "start_temp": 300.0, "end_temp": 320.0, "rate": 1.0,
        "cutoff": 340.0, "delay": 0.0,
    }
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = backend
    gui.is_stabilizing = True
    gui.is_running = False
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.frequencies = [1000.0]

    gui._measurement_worker()

    assert gui.is_stabilizing is False
    assert gui.is_running is False
    assert backend.kill_heater_confirmed is True
    assert ("set_heater_range", (1, "off")) in ls.calls
    assert not any(c == ("set_heater_range", (1, "high")) for c in ls.calls)
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert "CUTOFF" in items


class _FakeL340:
    def __init__(self, temps, rdgst=0):
        self._temps = list(temps)
        self._rdgst = list(rdgst) if isinstance(rdgst, (list, tuple)) else [rdgst]
        self.calls = []

    def get_temperature(self, sensor="A"):
        self.calls.append(("get_temperature", (sensor,)))
        return self._temps.pop(0) if len(self._temps) > 1 else self._temps[0]

    def get_reading_status(self, sensor="A"):
        code = self._rdgst.pop(0) if len(self._rdgst) > 1 else self._rdgst[0]
        return code, ("ok" if code == 0 else "T.OVERR")

    def get_heater_output(self):
        return 0.0

    def get_heater_status(self):
        return 0, "No error"

    def heater_off(self):
        self.calls.append(("heater_off", ()))

    def set_heater_range(self, name):
        self.calls.append(("set_heater_range", (name,)))

    def start_ramp(self, *args):
        self.calls.append(("start_ramp", args))

    def range_code(self, name):
        return {"off": 0, "low": 2, "medium": 4, "high": 5}[name]


def test_final_c01_l340_stabilization_triggers_safety_kill_at_350k():
    mod, _ = load_port("Temprature_Scan_L340_AlphaAN_GUI.py")
    ls = _FakeL340(temps=(355.0,), rdgst=4)  # overtemp even when flagged
    backend = mod.Combined_Backend()
    backend.lakeshore = ls
    backend.params = {
        "start_temp": 300.0, "end_temp": 320.0, "rate": 1.0,
        "cutoff": 340.0, "delay": 0.0, "sensor": "A",
    }
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = backend
    gui.is_stabilizing = True
    gui.is_running = False
    gui._last_htr_error = 0
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.frequencies = [1000.0]

    gui._measurement_worker()

    assert gui.is_stabilizing is False
    assert gui.is_running is False
    assert backend.kill_heater_confirmed is True
    assert ("heater_off", ()) in ls.calls
    assert not any(c[0] == "start_ramp" for c in ls.calls)
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert "CUTOFF" in items


def test_final_c01_l340_bad_readings_never_stop_stabilization():
    mod, _ = load_port("Temprature_Scan_L340_AlphaAN_GUI.py")
    ls = _FakeL340(temps=(120.0,), rdgst=16)
    backend = mod.Combined_Backend()
    backend.lakeshore = ls
    backend.params = {
        "start_temp": 100.0, "end_temp": 300.0, "rate": 1.0,
        "cutoff": 350.0, "delay": 0.0, "sensor": "A",
    }
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = backend
    gui.is_stabilizing = True
    gui.is_running = False
    gui._last_htr_error = 0
    gui.stop_event = threading.Event()
    gui.stop_event.wait = lambda timeout=None: False
    gui.data_queue = queue.Queue()
    gui.frequencies = [1000.0]

    reads = [0]
    read_status = ls.get_reading_status

    def _count(*a):
        reads[0] += 1
        if reads[0] == 50:
            gui.stop_event.set()      # the operator's Stop
        return read_status(*a)

    ls.get_reading_status = _count

    gui._measurement_worker()

    assert reads[0] == 50
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert not [i for i in items if isinstance(i, Exception)]


def test_final_c01_l340_bad_readings_never_stop_sweep_or_worker():
    mod, _ = load_port("Temprature_Scan_L340_AlphaAN_GUI.py")
    # 1) Single-point flagged sweep still keeps last_valid_temp = None (no abort)
    combined = mod.Combined_Backend()
    combined.lcr, _ = connected_backend(mod, FakeAlpha())
    combined.lakeshore = _FakeL340(temps=(300.0,), rdgst=4)
    combined.params = {"sensor": "A"}
    cycle = combined.measure_frequency_sweep([1000.0], 0.0)
    assert cycle["last_valid_temp"] is None
    assert cycle["tstatus"] == [(4, "T.OVERR")]

    # 2) A long sweep with only invalid readings still measures every point.
    combined2 = mod.Combined_Backend()
    combined2.lcr, _ = connected_backend(mod, FakeAlpha())
    combined2.lakeshore = _FakeL340(temps=(300.0,), rdgst=4)
    combined2.params = {"sensor": "A"}
    freqs = [1000.0 * (i + 1) for i in range(25)]
    cycle2 = combined2.measure_frequency_sweep(freqs, 0.0)
    assert len(cycle2["points"]) == 25
    assert ("heater_off", ()) not in combined2.lakeshore.calls

    # 3) Invalid 1-point cycles never end _measurement_worker; Stop does.
    ls3 = _FakeL340(temps=(200.0,), rdgst=4)
    backend3 = mod.Combined_Backend()
    backend3.lcr, _ = connected_backend(mod, FakeAlpha())
    backend3.lakeshore = ls3
    backend3.params = {
        "start_temp": 100.0, "end_temp": 300.0, "rate": 1.0,
        "cutoff": 350.0, "delay": 0.0, "sensor": "A",
    }
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = backend3
    gui.is_stabilizing = False
    gui.is_running = True
    gui._last_htr_error = 0
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.frequencies = [1000.0]

    reads = [0]
    read_status = ls3.get_reading_status

    def _count(*a):
        reads[0] += 1
        if reads[0] == 50:
            gui.stop_event.set()      # the operator's Stop
        return read_status(*a)

    ls3.get_reading_status = _count

    gui._measurement_worker()

    assert reads[0] >= 50
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert not [i for i in items if isinstance(i, Exception)]


# ===========================================================================
# 2. FINAL-C-04: Honest safety-kill confirmation & close-time retry
# ===========================================================================

def test_final_c04_passive_cc34_tracks_confirmation_and_retries_on_close():
    mod, _ = load_port("Temprature_Scan_Passive_CC34_AlphaAN_GUI.py")

    class _FlakyCryo:
        def __init__(self, fail_count):
            self.fail_count = fail_count
            self.stop_calls = 0
            self.closed = False

        def stop_control_loops(self):
            self.stop_calls += 1
            if self.stop_calls <= self.fail_count:
                raise OSError("GPIB timeout")

        def close(self):
            self.closed = True

    # Case A: kill succeeds on attempt 2 -> confirmed True, no close retry
    backend = mod.Combined_Backend()
    backend.cryocon = _FlakyCryo(fail_count=1)
    backend.lcr = types.SimpleNamespace(close_instrument=lambda: None)
    out = io.StringIO()
    with patch.object(mod.time, "sleep", lambda s: None), \
            contextlib.redirect_stdout(out):
        assert backend.check_safety_kill(405.0) is True
    assert backend.kill_heater_confirmed is True
    assert "Cryocon STOP sent (loops disengaged, heaters off)." in out.getvalue()
    assert "UNCONFIRMED" not in out.getvalue()
    stops_before_close = backend.cryocon.stop_calls
    backend.close_instruments()
    assert backend.cryocon.stop_calls == stops_before_close
    assert backend.cryocon.closed is True

    # Case B: all 3 kill attempts fail -> kill_heater_confirmed False, CRITICAL logged,
    #         never claims STOP sent, and close_instruments retries STOP!
    backend2 = mod.Combined_Backend()
    backend2.cryocon = _FlakyCryo(fail_count=3)  # fails 3x, 4th (close) succeeds
    backend2.lcr = types.SimpleNamespace(close_instrument=lambda: None)
    out2 = io.StringIO()
    with patch.object(mod.time, "sleep", lambda s: None), \
            contextlib.redirect_stdout(out2):
        assert backend2.check_safety_kill(405.0) is True
    assert backend2.kill_heater_confirmed is False
    assert "CRITICAL: SAFETY KILL UNCONFIRMED" in out2.getvalue()
    assert "TURN OFF HEATER MANUALLY!" in out2.getvalue()
    assert "Cryocon STOP sent (loops disengaged, heaters off)." not in out2.getvalue()

    out_close = io.StringIO()
    with contextlib.redirect_stdout(out_close):
        backend2.close_instruments()
    assert backend2.cryocon.stop_calls == 4
    assert backend2.kill_heater_confirmed is True
    assert backend2.cryocon.closed is True

    # Case C: GUI _handle_kill_event reports UNCONFIRMED when kill_heater_confirmed is False
    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = mod.Combined_Backend()
    gui.backend.kill_heater_confirmed = False
    logs, statuses, stops, beeps = [], [], [], []
    gui.log = logs.append
    gui._update_live_plots = lambda force=False: None
    gui.stop_measurement = lambda from_user=True: stops.append(from_user)
    gui._set_status = lambda text, color=None: statuses.append(text)
    gui._beep = lambda times=1: beeps.append(times)
    gui._handle_kill_event()
    assert stops == [False] and beeps == [5]
    assert any("SAFETY KILL UNCONFIRMED" in m for m in logs)
    assert any("STOP CRYO-CON MANUALLY!" in m for m in logs)
    assert not any("Cryocon STOP sent" in m for m in logs)
    assert "UNCONFIRMED" in statuses[-1]

    # Case D: normal passive close (no kill) writes nothing to Cryocon
    backend3 = mod.Combined_Backend()
    backend3.cryocon = _FlakyCryo(fail_count=0)
    backend3.lcr = types.SimpleNamespace(close_instrument=lambda: None)
    backend3.close_instruments()
    assert backend3.cryocon.stop_calls == 0
    assert backend3.cryocon.closed is True


@pytest.mark.parametrize("filename", [
    "Temprature_Scan_AlphaAN_GUI.py",
    "Temprature_Scan_L340_AlphaAN_GUI.py",
])
def test_final_c04_active_gui_kill_banner_checks_confirmation(filename):
    mod, _ = load_port(filename)
    backend = mod.Combined_Backend()
    if "L340" in filename:
        backend.lakeshore = types.SimpleNamespace(
            heater_off=lambda: (_ for _ in ()).throw(OSError("bus down")))
    else:
        backend.lakeshore = types.SimpleNamespace(
            set_heater_range=lambda *a: (_ for _ in ()).throw(OSError("bus down")))

    with patch.object(mod.time, "sleep", lambda s: None), \
            contextlib.redirect_stdout(io.StringIO()):
        assert backend.check_safety_kill(360.0) is True
    assert backend.kill_heater_confirmed is False

    gui = mod.Integrated_CT_GUI.__new__(mod.Integrated_CT_GUI)
    gui.backend = backend
    logs, banners, statuses = [], [], []
    gui.log = logs.append
    gui.stop_measurement = lambda from_user=True: None
    gui._update_live_plots = lambda force=False: None
    gui._banner = lambda msg, **k: banners.append(msg)
    gui._set_status = lambda msg, *a, **k: statuses.append(msg)
    gui._handle_cutoff_event()
    assert banners and "HEATER NOT CONFIRMED OFF" in banners[0]
    assert "Heater OFF." not in banners[0]
    if statuses:
        assert "HEATER NOT CONFIRMED OFF" in statuses[-1]


# ===========================================================================
# 3. FINAL-C-05: Step_Frequency_Scan_AlphaAN_GUI.py LS350 IDN & no found[0]
# ===========================================================================

def test_final_c05_step_fscan_ls350_idn_and_no_found0_fallback():
    mod, _ = load_port("Step_Frequency_Scan_AlphaAN_GUI.py")

    assert mod.is_model_350_idn("LSCI,MODEL350,LSA1234,1.2") is True
    assert mod.is_model_350_idn("Lake Shore, Model 350, 999, 1.0") is True
    assert mod.is_model_350_idn("LSCI,MODEL340,123500,061407") is False
    assert mod.is_model_350_idn("KEITHLEY,MODEL 2400,35012,C30") is False

    class _Dev:
        def __init__(self, idn):
            self._idn = idn

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def query(self, cmd):
            return self._idn

    class _Combo(dict):
        def set(self, val):
            self["selected"] = val

    def _run_scan(idns):
        rm = types.SimpleNamespace(
            list_resources=lambda: tuple(idns),
            open_resource=lambda res: _Dev(idns[res]),
        )
        gui = mod.CombinedGUI.__new__(mod.CombinedGUI)
        gui.ls_backend = types.SimpleNamespace(rm=rm)
        gui.lcr_backend = types.SimpleNamespace(rm=rm)
        gui.ls_cb = _Combo()
        gui.lcr_cb = _Combo()
        gui.logged = []
        gui.log = gui.logged.append
        with patch.object(mod, "PYVISA_AVAILABLE", True):
            gui._scan_for_visa()
        return gui

    # Only a Model 340 (whose serial contains '350') and a Keithley on bus:
    # neither ls_cb nor lcr_cb may silently fall back to found[0]!
    gui = _run_scan({
        "GPIB0::19::INSTR": "LSCI,MODEL340,123500,061407",
        "GPIB0::24::INSTR": "KEITHLEY INSTRUMENTS,MODEL 2400,350,C30",
    })
    assert gui.ls_cb.get("selected") == ""
    assert gui.lcr_cb.get("selected") == ""
    assert any("No Lake Shore Model 350" in m for m in gui.logged)
    assert any("No Novocontrol Alpha-AN" in m for m in gui.logged)

    # Real Model 350 + Alpha-AN are auto-selected properly.
    gui2 = _run_scan({
        "GPIB0::19::INSTR": "LSCI,MODEL340,123500,061407",
        "GPIB0::12::INSTR": "LSCI,MODEL350,LSA1234,1.2",
        "GPIB0::10::INSTR": "ALPHA Analyzer, Novocontrol Technologies, x",
    })
    assert gui2.ls_cb["selected"].startswith("GPIB0::12::INSTR")
    assert gui2.lcr_cb["selected"].startswith("GPIB0::10::INSTR")


# ===========================================================================
# 4. FINAL-C-75: 9-file 3-Wire ZG4 metadata consistency
# ===========================================================================

@pytest.mark.parametrize("filename", ALL_NINE_FILES)
@pytest.mark.parametrize("wire_mode", ["2", "3", "4"])
def test_final_c75_wire_mode_metadata_across_all_nine_files(filename, wire_mode):
    mod, _ = load_port(filename)
    params = {
        "sample_name": "SampleA",
        "acv": 1.0,
        "mtm": 0.5,
        "delay": 0.0,
        "wire_mode": wire_mode,
        "frequencies": [1000.0, 2000.0],
        "lcr_visa": "GPIB0::10::INSTR",
        "visa": "GPIB0::10::INSTR",
        "comment": "test run",
        "geometry_mode": "diameter",
        "diameter_mm": 10.0,
        "thickness_mm": 1.0,
        "temp_program": "Passive",
        "temp_controller": "Lakeshore 350",
        "freq_preset": "Custom list (2 pts)",
    }
    when = datetime(2026, 12, 22, 10, 0, 0)
    c0 = 1e-12
    if filename in TSCAN_FILES:
        lines = mod.dat_metadata_lines(params, c0, 1000.0, when)
    elif filename in STEP_FILES:
        lines = mod.dat_metadata_lines(params, c0, 300.0, [1000.0, 2000.0], when)
    else:
        lines = mod.dat_metadata_lines(params, c0, "not run", when)

    front_lines = [ln for ln in lines if "4 Wire Front State" in ln]
    assert len(front_lines) == 1, (filename, front_lines)
    assert front_lines[0].endswith(f": {wire_mode} Wire"), (
        filename, wire_mode, front_lines[0])


# ===========================================================================
# 5. Scroll-bleed protection: TCombobox & TSpinbox unbind_class in all 9 files
# ===========================================================================

@pytest.mark.parametrize("filename", ALL_NINE_FILES)
def test_tcombobox_and_tspinbox_wheel_unbind_present(filename):
    _, path = load_port(filename)
    src = open(path, encoding="utf-8").read()
    assert "unbind_class" in src, filename
    assert "'TCombobox'" in src and "'TSpinbox'" in src, filename
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        assert seq in src, (filename, seq)
